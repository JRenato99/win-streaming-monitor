"""
Centralized Playwright browser launcher.

Both monitor.py and manual_login.py use this so the engine choice (Edge/Chrome
via Chromium channel on Windows, WebKit elsewhere) lives in one place. See
config.BROWSER_ENGINE / BROWSER_CHANNEL / USER_AGENT.
"""
import os
from config import PROJECT_ROOT, BROWSER_ENGINE, BROWSER_CHANNEL, USER_AGENT, logger

# Browser profile lives at the project root (alongside edge_profile/), not in src/.
USER_DATA_DIR = os.path.join(PROJECT_ROOT, "playwright_data")

# Hide the navigator.webdriver flag to reduce anti-bot detection.
STEALTH_SCRIPT = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"


async def launch_persistent(p, headless=False, viewport=None):
    """
    Launch a persistent browser context (keeps the login session in
    playwright_data/) using the configured engine. Returns the context.
    """
    viewport = viewport or {'width': 1920, 'height': 1080}
    common = dict(
        user_data_dir=USER_DATA_DIR,
        headless=headless,
        viewport=viewport,
        ignore_https_errors=True,
        user_agent=USER_AGENT,
    )

    if BROWSER_ENGINE == 'chromium':
        kwargs = dict(common)
        if BROWSER_CHANNEL:
            kwargs['channel'] = BROWSER_CHANNEL  # 'msedge' or 'chrome' -> real browser w/ codecs + DRM
        # Allow autoplay so streams start without a user gesture. We avoid
        # --disable-blink-features here because Edge shows a "security risk"
        # banner for it; navigator.webdriver is already hidden via STEALTH_SCRIPT.
        kwargs['args'] = ['--autoplay-policy=no-user-gesture-required']
        kwargs['ignore_default_args'] = ['--enable-automation']
        # Run sandboxed so Edge doesn't show the "--no-sandbox / security risk" banner.
        kwargs['chromium_sandbox'] = True
        logger.info(f"Launching Chromium (channel={BROWSER_CHANNEL or 'default'})...")
        context = await p.chromium.launch_persistent_context(**kwargs)
    else:
        logger.info("Launching WebKit...")
        context = await p.webkit.launch_persistent_context(**common)

    await context.add_init_script(STEALTH_SCRIPT)
    return context
