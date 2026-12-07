import cv2
import numpy as np
import pyloudnorm as pyln
import soundfile as sf
import requests
import os
import tempfile
import ffmpeg
import av
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, FFMPEG_BIN, SILENCE_LUFS, logger

def analyze_black_screen(image_paths):
    """
    Analyzes a list of image paths and returns the average percentage 
    of black pixels (luminance < 13) across the images.
    Returns None if no images could be processed.
    """
    percentages = []
    
    for path in image_paths:
        try:
            # Read image in grayscale
            img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            
            # Count pixels that are very close to black (luminance < 13, approx 5% of 255)
            # Threshold 13/255 is roughly 5% brightness
            num_black_pixels = np.sum(img < 13)
            total_pixels = img.shape[0] * img.shape[1]
            
            percentage = (num_black_pixels / total_pixels) * 100
            percentages.append(percentage)
            
        except Exception as e:
            logger.error(f"Error processing image {path} for black screen: {e}")
            
    if percentages:
        avg_percentage = sum(percentages) / len(percentages)
        return avg_percentage
    
    return None

def extract_audio_to_wav(input_file, output_wav):
    """
    Uses ffmpeg to extract audio from a video/audio segment to WAV format.
    """
    try:
        (
            ffmpeg
            .input(input_file)
            .output(output_wav, ac=2, ar='48000', format='wav', loglevel='quiet')
            .overwrite_output()
            # cmd=FFMPEG_BIN lets this work on Windows even without ffmpeg on PATH
            # (falls back to the bundled imageio-ffmpeg binary, see config.py).
            .run(cmd=FFMPEG_BIN, capture_stdout=True, capture_stderr=True)
        )
        return True
    except ffmpeg.Error as e:
        logger.error(f"FFmpeg error extracting audio from {input_file}: {e.stderr.decode('utf-8')}")
        return False
    except Exception as e:
        logger.error(f"Error extracting audio: {e}")
        return False

def analyze_loudness(media_path):
    """
    Analyzes the loudness of a media file (audio/video segment) in LUFS.
    """
    if not os.path.exists(media_path):
        return None
        
    temp_wav_path = tempfile.mktemp(suffix=".wav")
    
    try:
        # First, try to extract the audio to a standard WAV format using FFmpeg
        success = extract_audio_to_wav(media_path, temp_wav_path)
        
        if not success or not os.path.exists(temp_wav_path):
            return None
            
        # Read the WAV file using soundfile
        data, rate = sf.read(temp_wav_path)
        
        # Pyloudnorm requires shape (samples, channels)
        if len(data.shape) == 1:
            # Mono to stereo dummy
            data = np.column_stack((data, data))
            
        meter = pyln.Meter(rate) # create BS.1770 meter
        loudness = float(meter.integrated_loudness(data))
        if np.isnan(loudness):
            return None
        # Digital silence measures as -inf, which is not valid JSON and breaks
        # every dashboard endpoint that returns it. Floor it at BS.1770's gate.
        return max(loudness, SILENCE_LUFS)

    except Exception as e:
        logger.error(f"Error analyzing loudness for {media_path}: {e}")
        return None
    finally:
        if os.path.exists(temp_wav_path):
            try:
                os.remove(temp_wav_path)
            except:
                pass

def send_telegram_alert(channel_name, alert_message):
    """
    Sends an alert message via Telegram if tokens are configured.
    """
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logger.info(f"Alert generated for {channel_name} but Telegram is not configured: {alert_message}")
        return False
        
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": f"🚨 *WIN TV Monitor Alert* 🚨\n\n*Canal:* {channel_name}\n*Error:* {alert_message}",
        "parse_mode": "Markdown"
    }
    
    try:
        response = requests.post(url, json=payload, timeout=5)
        response.raise_for_status()
        logger.info(f"Telegram alert sent for {channel_name}")
        return True
    except Exception as e:
        logger.error(f"Failed to send Telegram alert: {e}")
        return False


def probe_av_sync(manifest_url, max_packets=300, timeout_sec=10):
    """
    One-shot lip-sync (audio/video PTS drift) probe against an HLS/DASH
    manifest. Demux-only (no decode), so it works even on DRM-protected
    streams where only the payload is encrypted, not the container timing.

    Returns the median drift in ms (positive = audio ahead of video), or
    None if the probe failed or yielded no usable data. Blocking (network +
    CPU bound); callers on an asyncio loop should run this in an executor.
    """
    if not manifest_url:
        return None

    try:
        container = av.open(manifest_url, timeout=timeout_sec)
    except Exception as e:
        logger.warning(f"probe_av_sync: no se pudo abrir el manifest: {e}")
        return None

    try:
        audio_stream = next((s for s in container.streams if s.type == "audio"), None)
        video_stream = next((s for s in container.streams if s.type == "video"), None)
        if not audio_stream or not video_stream:
            logger.warning("probe_av_sync: faltan pistas de audio o video en el manifest")
            return None

        a_tb = float(audio_stream.time_base)
        v_tb = float(video_stream.time_base)

        last_a = None
        last_v = None
        drifts = []
        count = 0

        for packet in container.demux(audio_stream, video_stream):
            if packet.pts is None:
                continue
            t = packet.pts * (a_tb if packet.stream.type == "audio" else v_tb)
            if packet.stream.type == "audio":
                last_a = t
            else:
                last_v = t
            if last_a is not None and last_v is not None:
                drifts.append((last_a - last_v) * 1000.0)
            count += 1
            if count >= max_packets:
                break

        if not drifts:
            return None

        drifts.sort()
        return drifts[len(drifts) // 2]  # median: robust against per-packet jitter

    except Exception as e:
        logger.warning(f"probe_av_sync: error leyendo el stream: {e}")
        return None
    finally:
        container.close()
