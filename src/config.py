import os
import sys
import shutil
import logging
from dotenv import load_dotenv

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
# Runtime data (.env, logs, db, browser profiles) lives at the project root,
# one level above src/, so it stays separate from the source code.
PROJECT_ROOT = os.path.dirname(SRC_DIR)
BASE_DIR = PROJECT_ROOT  # kept as an alias; most of this module's paths are data, not code

# Load environment variables. override=True makes .env the source of truth:
# monitor.py is spawned by the dashboard and inherits the dashboard's
# environment, which holds the values .env had when the DASHBOARD started.
# Without override, a setting saved from the UI afterwards (e.g.
# PARALLEL_CHANNELS) would lose to that stale inherited copy.
load_dotenv(os.path.join(BASE_DIR, '.env'), override=True)

# --- Logging Configuration ---
# Create a specific logger for the application
logger = logging.getLogger('WinStreamingMonitor')
logger.setLevel(logging.INFO)

# File handler for monitor.log (UTF-8 so accents/emojis don't break on Windows)
fh = logging.FileHandler(os.path.join(BASE_DIR, 'monitor.log'), encoding='utf-8')
fh.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))
logger.addHandler(fh)

# Optional: also log to console for user visibility.
# On Windows the default console codec (cp1252) can raise UnicodeEncodeError on
# emojis/accents, so force UTF-8 on the stream when the platform allows it.
try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass
ch = logging.StreamHandler()
ch.setFormatter(logging.Formatter('%(asctime)s - %(message)s', datefmt='%H:%M:%S'))
logger.addHandler(ch)


# --- FFmpeg binary resolution (cross-platform) ---
def _resolve_ffmpeg():
    """
    Locate an ffmpeg executable across OSes without forcing a manual install:
      1. FFMPEG_BINARY env var (explicit override)
      2. ffmpeg found on the system PATH (macOS/Linux/Windows with system install)
      3. The binary bundled with the imageio-ffmpeg package (zero-config fallback)
    Returns the string 'ffmpeg' as a last resort so ffmpeg-python still has a value.
    """
    env_path = os.getenv('FFMPEG_BINARY')
    if env_path and os.path.exists(env_path):
        return env_path

    on_path = shutil.which('ffmpeg')
    if on_path:
        return on_path

    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return 'ffmpeg'


FFMPEG_BIN = _resolve_ffmpeg()


# --- Browser engine ---
# On Windows, Playwright's WebKit build lacks proprietary codecs (H.264/HLS) and
# DRM, so WIN TV streams fail with MEDIA_ERR_SRC_NOT_SUPPORTED. We default to the
# installed Edge/Chrome through Playwright's Chromium channel, which ships those
# codecs + Widevine DRM and plays the streams. macOS/Linux keep WebKit (Safari
# engine) for the original anti-bot stealth. Override with env vars if needed.
_default_engine = 'chromium' if sys.platform.startswith('win') else 'webkit'
BROWSER_ENGINE = os.getenv('BROWSER_ENGINE', _default_engine).lower()
BROWSER_CHANNEL = os.getenv('BROWSER_CHANNEL', 'msedge' if BROWSER_ENGINE == 'chromium' else '')

if BROWSER_ENGINE == 'chromium':
    USER_AGENT = os.getenv(
        'USER_AGENT',
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0'
    )
else:
    USER_AGENT = os.getenv(
        'USER_AGENT',
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 '
        '(KHTML, like Gecko) Version/17.0 Safari/605.1.15'
    )

# --- Credentials ---
WIN_EMAIL = os.getenv('WIN_EMAIL', '')
WIN_PASSWORD = os.getenv('WIN_PASSWORD', '')
WIN_PROFILE = os.getenv('WIN_PROFILE', '')

# --- Telegram ---
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID', '')

# --- Thresholds ---
# MAX_ZAPPING_MS used to be called MAX_BUFFER_MS; the name was misleading (it
# measures channel-switch time, not mid-playback re-buffering). The old key is
# read as a fallback so an existing .env keeps working without losing the
# value the operator already configured.
MAX_ZAPPING_MS = int(os.getenv('MAX_ZAPPING_MS', os.getenv('MAX_BUFFER_MS', 3000)))
MIN_LOUDNESS_LUFS = float(os.getenv('MIN_LOUDNESS_LUFS', -30.0))
BLACK_SCREEN_PERCENTAGE = float(os.getenv('BLACK_SCREEN_PERCENTAGE', 5.0))
# A/V lip-sync drift, ITU-R BT.1359 (audio vs video PTS offset).
AV_SYNC_WARNING_MS = float(os.getenv('AV_SYNC_WARNING_MS', 40.0))
AV_SYNC_CRITICAL_MS = float(os.getenv('AV_SYNC_CRITICAL_MS', 100.0))

# Lowest loudness ever stored; total silence (-inf) is recorded as this value.
SILENCE_LUFS = -70.0

# How many channels the monitor analyzes simultaneously (one Edge tab each).
# Read once at monitor startup: changing it requires restarting the monitor.
PARALLEL_CHANNELS = max(1, int(os.getenv('PARALLEL_CHANNELS', 4)))


def refresh_thresholds():
    """
    Re-read .env and update the threshold globals in place, so a running
    monitor (or the dashboard's alert evaluation) picks up config changes
    saved from the UI without needing a process restart.

    Callers must reference these as attributes (config.MAX_ZAPPING_MS), not
    via 'from config import MAX_ZAPPING_MS', or they keep a stale snapshot.
    """
    global MAX_ZAPPING_MS, MIN_LOUDNESS_LUFS, BLACK_SCREEN_PERCENTAGE
    global AV_SYNC_WARNING_MS, AV_SYNC_CRITICAL_MS
    try:
        load_dotenv(os.path.join(BASE_DIR, '.env'), override=True)
        MAX_ZAPPING_MS = int(float(os.getenv('MAX_ZAPPING_MS', MAX_ZAPPING_MS)))
        MIN_LOUDNESS_LUFS = float(os.getenv('MIN_LOUDNESS_LUFS', MIN_LOUDNESS_LUFS))
        BLACK_SCREEN_PERCENTAGE = float(os.getenv('BLACK_SCREEN_PERCENTAGE', BLACK_SCREEN_PERCENTAGE))
        AV_SYNC_WARNING_MS = float(os.getenv('AV_SYNC_WARNING_MS', AV_SYNC_WARNING_MS))
        AV_SYNC_CRITICAL_MS = float(os.getenv('AV_SYNC_CRITICAL_MS', AV_SYNC_CRITICAL_MS))
    except Exception:
        # A malformed .env must never take the monitor down; keep last good values.
        pass

# --- File Paths ---
CHANNELS_CSV = os.path.join(BASE_DIR, 'canales.csv')
DB_PATH = os.path.join(BASE_DIR, 'metrics.db')
