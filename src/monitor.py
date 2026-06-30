import os
import sys
import time
import csv
import json
import tempfile
import asyncio
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

# Import local modules
from config import (
    PROJECT_ROOT, WIN_EMAIL, WIN_PASSWORD, WIN_PROFILE, CHANNELS_CSV,
    MAX_BUFFER_MS, MIN_LOUDNESS_LUFS, BLACK_SCREEN_PERCENTAGE, logger
)
from database import insert_metric
from metrics import analyze_black_screen, analyze_loudness, send_telegram_alert
from browser import launch_persistent

# Runtime files live at the project root, not next to the source in src/.
BASE_DIR = PROJECT_ROOT
STATUS_FILE = os.path.join(BASE_DIR, 'status.json')

# When set (by the dashboard), attach to an already-running, user-logged-in Edge
# via CDP instead of launching our own browser. This is what dodges WIN's anti-bot.
CDP_ENDPOINT = os.getenv('CDP_ENDPOINT')

# Lock file so the dashboard can detect/stop the monitor even across restarts.
PID_FILE = os.path.join(BASE_DIR, 'monitor.pid')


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

def update_status(channel_name, metrics=None, last_event=None):
    status = {
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
        'current_channel': channel_name,
        'last_metrics': metrics,
        'last_event': last_event
    }
    try:
        with open(STATUS_FILE, 'w') as f:
            json.dump(status, f)
    except Exception as e:
        logger.error(f"Error updating status file: {e}")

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

async def monitor_channel(page, channel):
    name = channel['name']
    url = channel['url']
    logger.info(f"--- Monitoring Channel: {name} ---")
    
    metrics = {
        'channel': name,
        'buffer_ms': None,
        'black_screen_percentage': None,
        'loudness_lufs': None,
        'resolution_width': None,
        'resolution_height': None
    }
    
    # Setup network interception to catch audio segments for loudness
    # We will look for .ts or .m4s or .aac segments
    media_segment_url = None
    media_segment_body = None
    
    async def handle_response(response):
        nonlocal media_segment_url, media_segment_body
        # Only capture if we haven't already and the response is successful
        if media_segment_body is None and response.status == 200:
            req_url = response.url
            ctype = response.headers.get("content-type", "")
            if "video" in ctype or "audio" in ctype or req_url.endswith('.ts') or req_url.endswith('.m4s') or '/segment' in req_url:
                try:
                    media_segment_url = req_url
                    media_segment_body = await response.body()
                except Exception:
                    pass

    page.on("response", handle_response)
    
    try:
        # Check if we are at the login page (session lost)
        username_input = page.locator('input[name="username"]').first
        if await username_input.is_visible():
            if CDP_ENDPOINT:
                # Attached to the user's real Edge: don't automate the login
                # (that's what triggers the anti-bot). Ask the user to log in.
                logger.warning(f"[{name}] Sesión no iniciada. Inicia sesión en la ventana de Edge.")
                update_status(name, last_event="Inicia sesión en la ventana de Edge")
                await page.wait_for_timeout(5000)
                return
            logger.warning(f"[{name}] Detected login page instead of channel. Attempting re-login...")
            await perform_login(page)
            
        # Measure Buffer/Zapping Time
        start_time = time.time()
        
        # Navigation for SPA (Single Page Application)
        # If we are already on the home page, just changing the hash might be faster
        current_url = page.url
        if "go.wintv.pe/home" in current_url and "#" in url:
            new_hash = url.split("#")[-1]
            logger.info(f"[{name}] Changing hash to #{new_hash}")
            await page.evaluate(f"window.location.hash = '{new_hash}'")
        else:
            await page.goto(url, wait_until='domcontentloaded')
        
        # Wait a bit for the SPA to react to the hash change
        await page.wait_for_timeout(3000)
        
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
        
        video_result = await page.evaluate(buffer_script)
        elapsed_ms = (time.time() - start_time) * 1000
        
        if video_result.get('playing'):
            metrics['buffer_ms'] = round(elapsed_ms, 2)
            metrics['resolution_width'] = video_result.get('width')
            metrics['resolution_height'] = video_result.get('height')
            logger.info(f"[{name}] Playing event triggered in {metrics['buffer_ms']}ms. Res: {metrics['resolution_width']}x{metrics['resolution_height']}")
        else:
            metrics['buffer_ms'] = 20000 # Max timeout
            logger.warning(f"[{name}] Video did not play within timeout.")
            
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
                await page.screenshot(path=path)
                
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
    
    # Check Thresholds and Alert
    alerts = []
    if metrics['buffer_ms'] and metrics['buffer_ms'] > MAX_BUFFER_MS:
        alerts.append(f"Buffer alto: {metrics['buffer_ms']}ms (Umbral: {MAX_BUFFER_MS}ms)")
        
    if metrics['loudness_lufs'] and metrics['loudness_lufs'] < MIN_LOUDNESS_LUFS:
         alerts.append(f"Volumen bajo: {metrics['loudness_lufs']} LUFS (Umbral: {MIN_LOUDNESS_LUFS} LUFS)")
         
    if metrics['black_screen_percentage'] and metrics['black_screen_percentage'] > (100 - BLACK_SCREEN_PERCENTAGE):
         # If dark pixels are > 95% (assuming BLACK_SCREEN_PERCENTAGE = 5 means max 5% bright pixels)
         # Wait, in metrics.py we calculate % of BLACK pixels.
         # If BLACK_SCREEN_PERCENTAGE config is "if black pixels > X%", let's check it.
         # Actually the user said: "si la luminancia promedio es < 5%, marcar como pantalla negra". 
         # In metrics.py we calculated percentage of black pixels. If black pixels are > 95%, it's a black screen.
         if metrics['black_screen_percentage'] > 95.0:
            alerts.append(f"Pantalla negra detectada ({metrics['black_screen_percentage']}% píxeles oscuros)")
            
    if alerts:
        alert_msg = "\n".join(alerts)
        logger.warning(f"[{name}] Alerts triggered:\n{alert_msg}")
        send_telegram_alert(name, alert_msg)
        update_status(name, metrics=metrics, last_event="ALERTA GENERADA")
    else:
        update_status(name, metrics=metrics, last_event="Monitoreo completado OK")
        
    # Wait total 30s per channel roughly (already waited ~11s during screenshots and buffer)
    await page.wait_for_timeout(15000)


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
                        page = context.pages[0] if context.pages else await context.new_page()

                        for channel in channels:
                            update_status(channel['name'], last_event="Navegando al canal...")
                            await monitor_channel(page, channel)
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

                    # Infinite Zapping Loop
                    for channel in channels:
                        update_status(channel['name'], last_event="Navegando al canal...")
                        await monitor_channel(page, channel)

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
