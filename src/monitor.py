import os
import sys
import time
import csv
import json
import re
import shutil
import tempfile
import asyncio
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

# Import local modules
from config import (
    PROJECT_ROOT, WIN_EMAIL, WIN_PASSWORD, WIN_PROFILE, CHANNELS_CSV,
    PARALLEL_CHANNELS, logger
)
# Thresholds are accessed as config.MAX_ZAPPING_MS (attribute style) so that
# config.refresh_thresholds() — called between batches — takes effect live.
import config
from database import insert_metric
from metrics import analyze_black_screen, analyze_loudness, send_telegram_alert, probe_av_sync
from browser import launch_persistent

# Runtime files live at the project root, not next to the source in src/.
BASE_DIR = PROJECT_ROOT
STATUS_FILE = os.path.join(BASE_DIR, 'status.json')

# Live thumbnails for the dashboard's channel viewer (one PNG per slot).
THUMBS_DIR = os.path.join(BASE_DIR, 'thumbnails')
os.makedirs(THUMBS_DIR, exist_ok=True)

# When set (by the dashboard), attach to an already-running, user-logged-in Edge
# via CDP instead of launching our own browser. This is what dodges WIN's anti-bot.
CDP_ENDPOINT = os.getenv('CDP_ENDPOINT')

# Lock file so the dashboard can detect/stop the monitor even across restarts.
PID_FILE = os.path.join(BASE_DIR, 'monitor.pid')

# WIN's backend was measured taking 10-40 s to open a playback session, so
# the old 15 s budget flagged healthy channels as down.
PLAY_TIMEOUT_S = 25

# Stagger between parallel slots starting a channel, so the 4 tabs don't open
# playback sessions against WIN's backend at the same instant.
SLOT_STAGGER_S = 4


def _stream_name(req_url):
    """CDN stream folder for a media URL: .../win/stream/<NAME>/40-hls/... -> NAME."""
    m = re.search(r'/stream/([^/]+)/', req_url)
    return m.group(1) if m else None


def _write_pid_file():
    try:
        with open(PID_FILE, 'w') as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


def _remove_pid_file():
    try:
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
    except Exception:
        pass

# Per-slot state for the parallel monitor. Written whole to status.json on every
# update; the legacy top-level fields are kept so the dashboard stays compatible.
#
# 'thumb_channel' is the channel the on-disk PNG actually shows, which is NOT
# always the channel being tuned: the caption changes the moment we start
# navigating, while the first screenshot only lands seconds later. The dashboard
# compares it against 'channel' and hides the image while they differ, so a
# thumbnail is never labelled with the wrong channel.
_slots = {}

# Sentinel: lets update_status tell "caller passed None" apart from "caller
# said nothing", so a plain status update doesn't wipe the thumbnail binding.
_UNSET = object()


def update_status(channel_name, metrics=None, last_event=None, slot=0,
                  thumb_channel=_UNSET):
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    key = str(slot)
    prev = _slots.get(key, {})
    _slots[key] = {
        'channel': channel_name,
        'state': last_event,
        'metrics': metrics,
        'updated': now,
        # Carry the previous value unless the caller explicitly sets one.
        'thumb_channel': prev.get('thumb_channel') if thumb_channel is _UNSET else thumb_channel,
    }
    _write_status(last_event=last_event, metrics=metrics, fallback_channel=channel_name)


_last_event = None


def _write_status(last_event=_UNSET, metrics=None, fallback_channel=None):
    """Persist the current slot state to status.json for the dashboard."""
    global _last_event
    if last_event is not _UNSET:
        _last_event = last_event
    active = [s['channel'] for s in _slots.values() if s.get('channel')]
    last_metrics = metrics or next(
        (s['metrics'] for s in _slots.values() if s.get('metrics')), None)
    status = {
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
        'current_channel': ' · '.join(active) if active else fallback_channel,
        'last_metrics': last_metrics,
        'last_event': _last_event,
        'parallel': PARALLEL_CHANNELS,
        'slots': _slots,
    }
    try:
        with open(STATUS_FILE, 'w') as f:
            json.dump(status, f)
    except Exception as e:
        logger.error(f"Error updating status file: {e}")


def _bind_thumb(slot, channel_name):
    """Record that slot's on-disk thumbnail now shows channel_name, and publish it."""
    _slots.setdefault(str(slot), {})['thumb_channel'] = channel_name
    _write_status()


def drop_thumb(slot):
    """
    Discard this slot's thumbnail so the viewer stops showing the previous
    channel's frame while the next one is still tuning.
    """
    try:
        path = os.path.join(THUMBS_DIR, f'slot_{slot}.png')
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass
    key = str(slot)
    if key in _slots and _slots[key].get('thumb_channel') is not None:
        _slots[key]['thumb_channel'] = None
        _write_status()


async def snap_thumb(page, slot, channel_name):
    """
    Save a live screenshot of this slot's video for the dashboard viewer, and
    record which channel it belongs to. Written to a temp file first and swapped
    in, so the dashboard never serves a half-written PNG.

    On failure the stale image is dropped rather than left in place: showing
    nothing is correct, showing the previous channel under a new caption is not.
    Never raises — a screenshot problem must not abort the measurement.
    """
    path = os.path.join(THUMBS_DIR, f'slot_{slot}.png')
    tmp = path + '.tmp'
    try:
        try:
            await page.locator('video').first.screenshot(path=tmp, timeout=3000)
        except Exception:
            await page.screenshot(path=tmp, timeout=5000)
        os.replace(tmp, path)
        _bind_thumb(slot, channel_name)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        drop_thumb(slot)

def load_channels():
    channels = []
    if not os.path.exists(CHANNELS_CSV):
        logger.error(f"Channels file not found: {CHANNELS_CSV}")
        return channels
        
    try:
        with open(CHANNELS_CSV, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                deep_link = row.get('Dirección Completa (Deep Link)')
                name = row.get('Canal')
                if deep_link and name:
                    channels.append({
                        'name': name,
                        'url': deep_link
                    })
        logger.info(f"Loaded {len(channels)} channels from CSV.")
    except Exception as e:
        logger.error(f"Error reading {CHANNELS_CSV}: {e}")
        
    return channels

async def perform_login(page):
    logger.info("Performing login...")
    try:
        await page.goto("https://go.wintv.pe/")
        
        # Wait for the page to load
        await page.wait_for_timeout(5000)
        
        # Check if the profile is already selected or visible
        profile_elem = page.get_by_text(WIN_PROFILE, exact=False).first
        if await profile_elem.is_visible():
            logger.info("Profile selection visible. Clicking...")
            await profile_elem.click()
            await page.wait_for_timeout(5000)
            return True
            
        # Use locator with auto-wait instead of immediate check
        try:
            logger.info("Waiting for credentials inputs...")
            username_input = page.locator('input[name="username"]').first
            await username_input.wait_for(state="visible", timeout=15000)
            
            logger.info("Entering credentials...")
            await username_input.press_sequentially(WIN_EMAIL, delay=100)
            await page.wait_for_timeout(1000)
            
            password_input = page.locator('input[name="password"]').first
            await password_input.press_sequentially(WIN_PASSWORD, delay=100)
            
            logger.info("Esperando 15 segundos por el CAPTCHA (Cloudflare Turnstile)...")
            await page.wait_for_timeout(15000)
                
            # Click submit button
            btn = page.get_by_text("Conectar", exact=True).first
            try:
                await btn.wait_for(state="visible", timeout=3000)
            except:
                btn = page.locator('button[type="submit"]').first
            
            await btn.click()
            logger.info("Clicked login button. Waiting for response...")
            await page.wait_for_timeout(8000)
        except Exception as e:
            logger.error(f"Could not find or fill login fields: {e}")
            

            # Profile Selection after login
            logger.info(f"Looking for profile: {WIN_PROFILE}")
            profile_elem = page.get_by_text(WIN_PROFILE, exact=False).first
            try:
                await profile_elem.wait_for(timeout=10000)
                await profile_elem.click()
                logger.info("Profile selected.")
                await page.wait_for_timeout(5000)
            except PlaywrightTimeoutError:
                logger.warning(f"Profile {WIN_PROFILE} not found after login. Might be a single-profile account.")
                
            return True
        else:
            logger.info("Neither login fields nor profile found. Assuming already logged in.")
            return True
            
    except Exception as e:
        logger.error(f"Error during login: {e}")
        # Save error screenshot
        try:
            await page.screenshot(path=os.path.join(BASE_DIR, "debug_login_error.png"))
        except:
            pass
        return False

async def monitor_channel(page, channel, slot=0):
    name = channel['name']
    url = channel['url']
    logger.info(f"--- Monitoring Channel: {name} (slot {slot}) ---")

    # The previous channel's frame is still on disk; drop it now so the viewer
    # never shows it under this channel's name.
    drop_thumb(slot)
    
    metrics = {
        'channel': name,
        'zapping_ms': None,
        'black_screen_percentage': None,
        'loudness_lufs': None,
        'resolution_width': None,
        'resolution_height': None,
        'av_drift_ms': None
    }

    # --- Network interception --------------------------------------------------
    media_segment_url = None
    media_segment_body = None
    # HLS/DASH manifest URL, needed for the A/V lip-sync probe (PyAV reads the
    # manifest, not a single downloaded segment).
    manifest_url = None
    first_segment = asyncio.Event()

    async def handle_response(response):
        nonlocal media_segment_url, media_segment_body, manifest_url
        req_url = response.url
        # Only CDN stream traffic (.../win/stream/<NAME>/...) feeds the metrics.
        if _stream_name(req_url) is None:
            return
        ctype = response.headers.get("content-type", "")
        if manifest_url is None and (req_url.endswith('.m3u8') or req_url.endswith('.mpd') or 'mpegurl' in ctype):
            manifest_url = req_url
        if response.status == 200 and ("video" in ctype or "audio" in ctype or req_url.endswith('.ts')
                                       or req_url.endswith('.m4s') or '/segment' in req_url):
            first_segment.set()
            # Only capture the first one for the loudness analysis.
            if media_segment_body is None:
                try:
                    media_segment_url = req_url
                    media_segment_body = await response.body()
                except Exception:
                    pass

    try:
        # --- Tuning --------------------------------------------------------------
        # Always a full load of the channel's deep link, through about:blank.
        #
        # WIN is an SPA and zaps by changing location.hash, but a hash set from
        # script updates the URL while the OLD player keeps streaming. Verified
        # in production: a tab on #Rumba_TV was downloading E_Sport_Go, so
        # metrics were stored under the wrong channel and zapping read a fake
        # ~3000 ms (the old video was already 'playing'). A hash-first attempt
        # with network confirmation failed 5/5 times, so it was dropped.
        #
        # about:blank destroys the old document and its player; the listener is
        # attached only afterwards, so no stale segment can be captured. (A
        # page.goto() to a URL differing only in the hash would be a
        # same-document navigation and not reload anything.)
        try:
            await page.goto('about:blank', wait_until='commit', timeout=10000)
        except Exception:
            pass
        page.on("response", handle_response)

        start_time = time.time()
        await page.goto(url, wait_until='domcontentloaded', timeout=30000)

        # Wait for the target's first media segment before checking playback,
        # so 'playing' can't be satisfied by a leftover video element.
        try:
            await asyncio.wait_for(first_segment.wait(), timeout=PLAY_TIMEOUT_S)
        except asyncio.TimeoutError:
            pass

        # Inject script to find video and ensure it plays
        buffer_script = """
            async () => {
                const findVideo = () => {
                    // Look in main document and all iframes
                    const allVideos = Array.from(document.querySelectorAll('video'));
                    const frames = Array.from(document.querySelectorAll('iframe'));
                    frames.forEach(f => {
                        try {
                            if (f.contentDocument) {
                                allVideos.push(...f.contentDocument.querySelectorAll('video'));
                            }
                        } catch (e) {}
                    });
                    return allVideos[0]; // Return the first one found
                };

                return new Promise((resolve) => {
                    let attempts = 0;
                    const checkVideo = () => {
                        const video = findVideo();
                        if (video) {
                            // Try to unmute and play if paused
                            video.muted = true; 
                            video.play().catch(() => {});
                            
                            if (video.readyState >= 3) {
                                resolve({width: video.videoWidth, height: video.videoHeight, playing: true});
                            } else {
                                video.addEventListener('playing', () => {
                                    resolve({width: video.videoWidth, height: video.videoHeight, playing: true});
                                }, {once: true});
                            }
                        } else if (attempts < 20) {
                            attempts++;
                            setTimeout(checkVideo, 500);
                        } else {
                            resolve({width: null, height: null, playing: false, no_video: true});
                        }
                    };
                    checkVideo();
                    setTimeout(() => resolve({width: null, height: null, playing: false, timeout: true}), 15000);
                });
            }
        """
        
        if first_segment.is_set():
            video_result = await page.evaluate(buffer_script)
        else:
            # The target stream never delivered a segment: whatever the <video>
            # element shows is not this channel, so don't let it count as playing.
            video_result = {'playing': False, 'no_segment': True}
        elapsed_ms = (time.time() - start_time) * 1000
        
        if video_result.get('playing'):
            metrics['zapping_ms'] = round(elapsed_ms, 2)
            metrics['resolution_width'] = video_result.get('width')
            metrics['resolution_height'] = video_result.get('height')
            logger.info(f"[{name}] Playing event triggered in {metrics['zapping_ms']}ms. Res: {metrics['resolution_width']}x{metrics['resolution_height']}")
        else:
            # No playback: the usual reason is an expired session. Checked only
            # here so the login probe never adds time to a normal zapping.
            if await page.locator('input[name="username"]').first.is_visible():
                if CDP_ENDPOINT:
                    # Attached to the user's real Edge: don't automate the login
                    # (that's what triggers the anti-bot). Ask the user to log in.
                    logger.warning(f"[{name}] Sesión no iniciada. Inicia sesión en la ventana de Edge.")
                    update_status(name, last_event="Inicia sesión en la ventana de Edge", slot=slot)
                    await page.wait_for_timeout(5000)
                    return
                logger.warning(f"[{name}] Detected login page instead of channel. Attempting re-login...")
                await perform_login(page)
            metrics['zapping_ms'] = PLAY_TIMEOUT_S * 1000  # sentinel: did not play
            logger.warning(f"[{name}] Video did not play within timeout.")

        # Log which stream the player really fetched, so a channel/stream
        # mismatch like the old hash-navigation bug is visible in the log.
        stream = _stream_name(manifest_url) if manifest_url else None
        if stream:
            logger.info(f"[{name}] Stream servido: {stream}")
        else:
            logger.warning(f"[{name}] No se identificó el stream del canal.")

        # First live thumbnail as soon as we know the playback state.
        await snap_thumb(page, slot, name)
        update_status(name, last_event="Analizando...", slot=slot)

        # Let the video play for a few seconds to stabilize and collect network segments
        await page.wait_for_timeout(5000)

        # Take 3 screenshots for Black Screen analysis
        screenshot_paths = []
        for i in range(3):
            fd, path = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            # Try to screenshot just the video element if possible, else full page
            try:
                video_locator = page.locator('video').first
                await video_locator.screenshot(path=path, timeout=5000)
            except Exception:
                # Bounded: a busy page otherwise blocks here for Playwright's
                # 30 s default and aborts the whole channel measurement.
                try:
                    await page.screenshot(path=path, timeout=8000)
                except Exception:
                    pass

            # Reuse the analysis screenshot as the live thumbnail (free refresh).
            try:
                shutil.copyfile(path, os.path.join(THUMBS_DIR, f'slot_{slot}.png'))
                _bind_thumb(slot, name)
            except Exception:
                pass

            screenshot_paths.append(path)
            await page.wait_for_timeout(2000) # Wait 2 seconds between screenshots
            
        metrics['black_screen_percentage'] = analyze_black_screen(screenshot_paths)
        if metrics['black_screen_percentage'] is not None:
            metrics['black_screen_percentage'] = round(metrics['black_screen_percentage'], 2)
            logger.info(f"[{name}] Black screen percentage: {metrics['black_screen_percentage']}%")
            
        # Clean up screenshots
        for p in screenshot_paths:
            if os.path.exists(p):
                os.remove(p)
                
        # Analyze Loudness
        if media_segment_body:
            fd, temp_media = tempfile.mkstemp(suffix=".ts") # Use .ts as generic
            os.close(fd)
            with open(temp_media, 'wb') as f:
                f.write(media_segment_body)
                
            loudness = analyze_loudness(temp_media)
            if loudness is not None:
                metrics['loudness_lufs'] = round(loudness, 2)
                logger.info(f"[{name}] Loudness: {metrics['loudness_lufs']} LUFS")
                
            if os.path.exists(temp_media):
                os.remove(temp_media)
        else:
            logger.warning(f"[{name}] No media segments captured for loudness analysis.")

        # Analyze A/V lip-sync drift (demux-only, blocking network I/O -> executor)
        if manifest_url:
            loop = asyncio.get_running_loop()
            drift = await loop.run_in_executor(None, probe_av_sync, manifest_url)
            if drift is not None:
                metrics['av_drift_ms'] = round(drift, 1)
                logger.info(f"[{name}] A/V drift: {metrics['av_drift_ms']} ms")
        else:
            logger.warning(f"[{name}] No se capturo el manifest URL, se omite el chequeo de lip-sync.")

    except Exception as e:
        logger.error(f"[{name}] Error monitoring channel: {e}")
        
    # Save a debug screenshot of the last state
    try:
        await page.screenshot(path=os.path.join(BASE_DIR, "debug_last_page.png"))
    except:
        pass
        
    # Remove listener
    page.remove_listener("response", handle_response)
    
    # Save metrics to DB
    insert_metric(metrics)
    
    # Check Thresholds and Alert. Thresholds are read as config attributes so
    # that refresh_thresholds() (run between batches) applies without restart.
    # 'is not None' (not truthiness) so a legitimate 0.0 is still evaluated.
    alerts = []
    if metrics['zapping_ms'] is not None and metrics['zapping_ms'] > config.MAX_ZAPPING_MS:
        alerts.append(f"Zapping alto: {metrics['zapping_ms']}ms (Umbral: {config.MAX_ZAPPING_MS}ms)")

    if metrics['loudness_lufs'] is not None and metrics['loudness_lufs'] < config.MIN_LOUDNESS_LUFS:
         alerts.append(f"Volumen bajo: {metrics['loudness_lufs']} LUFS (Umbral: {config.MIN_LOUDNESS_LUFS} LUFS)")

    if metrics['black_screen_percentage'] is not None and \
            metrics['black_screen_percentage'] > (100 - config.BLACK_SCREEN_PERCENTAGE):
         alerts.append(f"Pantalla negra detectada ({metrics['black_screen_percentage']}% píxeles oscuros)")

    if metrics['av_drift_ms'] is not None and abs(metrics['av_drift_ms']) > config.AV_SYNC_WARNING_MS:
        severity = "critico" if abs(metrics['av_drift_ms']) >= config.AV_SYNC_CRITICAL_MS else "warning"
        alerts.append(f"Desincronizacion audio/video ({severity}): {metrics['av_drift_ms']:+.0f}ms (Umbral: {config.AV_SYNC_WARNING_MS:.0f}ms)")

    if alerts:
        alert_msg = "\n".join(alerts)
        logger.warning(f"[{name}] Alerts triggered:\n{alert_msg}")
        send_telegram_alert(name, alert_msg)
        update_status(name, metrics=metrics, last_event="ALERTA GENERADA", slot=slot)
    else:
        update_status(name, metrics=metrics, last_event="Monitoreo completado OK", slot=slot)

    # Dwell ~15s more per channel (total ~30s), refreshing the live thumbnail
    # every 3s so the dashboard viewer looks alive.
    for _ in range(5):
        await page.wait_for_timeout(3000)
        await snap_thumb(page, slot, name)


async def _prepare_pages(context):
    """
    Build the pool of tabs for parallel monitoring. Reuses tabs already open
    in the context (including ones left behind by a previous run, since tabs
    created over CDP survive the disconnect) before opening new ones, so
    restarts don't accumulate tabs in the user's Edge.
    """
    pages = [pg for pg in context.pages]
    while len(pages) < PARALLEL_CHANNELS:
        pages.append(await context.new_page())
    return pages[:PARALLEL_CHANNELS]


async def _heal_pages(context, pages):
    """
    Replace tabs the user (or a crash) closed. Without this, one closed tab
    makes its slot fail forever while the other slots keep working — which
    looks exactly like a frozen thumbnail on the dashboard.
    """
    for i, pg in enumerate(pages):
        if pg.is_closed():
            logger.warning(f"Slot {i}: la pestaña se cerró, abriendo una nueva.")
            try:
                pages[i] = await context.new_page()
                drop_thumb(i)
            except Exception as e:
                logger.error(f"Slot {i}: no se pudo reabrir la pestaña: {e}")
    return pages


async def run_cycle(context, pages, channels):
    """One full pass over the channel list, PARALLEL_CHANNELS at a time."""
    n = len(pages)
    for i in range(0, len(channels), n):
        batch = channels[i:i + n]
        # Pick up threshold changes saved from the dashboard mid-run.
        config.refresh_thresholds()
        pages = await _heal_pages(context, pages)
        for j, channel in enumerate(batch):
            update_status(channel['name'], last_event="Navegando al canal...",
                          slot=j, thumb_channel=None)
        async def _staggered(j):
            # Slot j starts j*SLOT_STAGGER_S later. Per-channel analysis time is
            # unchanged; only the playback-session openings are spread out.
            if j:
                await asyncio.sleep(j * SLOT_STAGGER_S)
            return await monitor_channel(pages[j], batch[j], slot=j)

        results = await asyncio.gather(
            *(_staggered(j) for j in range(len(batch))),
            return_exceptions=True,
        )
        for j, (channel, res) in enumerate(zip(batch, results)):
            if isinstance(res, Exception):
                logger.error(f"[{channel['name']}] Slot {j} crashed: {res}")
                drop_thumb(j)
                update_status(channel['name'], last_event=f"Error: {res}",
                              slot=j, thumb_channel=None)


async def main_loop():
    channels = load_channels()
    if not channels:
        logger.error("No channels to monitor. Exiting.")
        return

    while True:
        try:
            async with async_playwright() as p:
                if CDP_ENDPOINT:
                    # --- Attach to the user's real, logged-in Edge (anti-bot safe) ---
                    logger.info(f"Conectando al navegador existente vía CDP ({CDP_ENDPOINT})...")
                    update_status("Conectando", last_event="Enganchando navegador (CDP)...")
                    browser = await p.chromium.connect_over_cdp(CDP_ENDPOINT)
                    try:
                        context = browser.contexts[0] if browser.contexts else await browser.new_context()
                        pages = await _prepare_pages(context)
                        logger.info(f"Monitoreo en paralelo: {len(pages)} pestañas simultáneas sobre {len(channels)} canales.")
                        await run_cycle(context, pages, channels)
                    finally:
                        # Closes only the CDP connection; the user's Edge stays open.
                        await browser.close()
                else:
                    # --- Standalone mode: launch our own persistent browser ---
                    logger.info("Starting Playwright session with Persistent Context...")
                    context = await launch_persistent(
                        p, headless=False, viewport={'width': 1920, 'height': 1080}
                    )
                    page = context.pages[0] if context.pages else await context.new_page()

                    update_status("Login", last_event="Verificando sesión...")
                    logged_in = await perform_login(page)
                    if not logged_in:
                        logger.error("Failed to login/verify session. Retrying in 30 seconds...")
                        await context.close()
                        await asyncio.sleep(30)
                        continue

                    # The logged-in session is shared context-wide, so extra tabs
                    # inherit it and the batch can run in parallel here too.
                    pages = await _prepare_pages(context)
                    logger.info(f"Monitoreo en paralelo: {len(pages)} pestañas simultáneas sobre {len(channels)} canales.")
                    await run_cycle(context, pages, channels)

                    await context.close()

        except Exception as e:
            logger.error(f"Global browser crash/error: {e}")
            logger.info("Restarting browser session in 10 seconds...")
            await asyncio.sleep(10)

if __name__ == "__main__":
    # On Windows, Playwright needs the Proactor event loop to spawn the browser
    # subprocess. It is the default since Python 3.8, but we set it explicitly so
    # the monitor is robust regardless of how it is launched. The policy API is
    # deprecated in 3.14+, so we silence that warning (the call still works).
    if sys.platform.startswith("win"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass

    import atexit
    _write_pid_file()
    atexit.register(_remove_pid_file)

    logger.info("Starting WIN TV Synthetic Monitor 24/7...")
    try:
        asyncio.run(main_loop())
    except KeyboardInterrupt:
        logger.info("Monitor manually stopped.")
    except Exception as e:
        logger.critical(f"Fatal error in main loop: {e}")
    finally:
        _remove_pid_file()
