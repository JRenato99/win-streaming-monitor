import asyncio
import os
import sys
from playwright.async_api import async_playwright
from browser import launch_persistent

async def main():
    print("=====================================================")
    print("  ABRIENDO NAVEGADOR PARA INICIO DE SESIÓN MANUAL")
    print("=====================================================")

    async with async_playwright() as p:
        # Visible window; engine chosen in config/browser.py (Edge/Chrome on Windows).
        context = await launch_persistent(
            p, headless=False, viewport={'width': 1280, 'height': 720}
        )

        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://go.wintv.pe/")
        
        print("\n*** INSTRUCCIONES ***")
        print("1. En la ventana que se acaba de abrir, inicia sesión normalmente.")
        print("2. Pasa cualquier CAPTCHA si te lo pide.")
        print("3. Selecciona tu perfil.")
        print("4. Una vez que veas la lista de canales o un video reproduciendo, CIERRA EL NAVEGADOR.")
        print("\nEsperando a que cierres la ventana...")
        
        # Esperar hasta que el usuario cierre todas las páginas
        try:
            while len(context.pages) > 0:
                await asyncio.sleep(1)
        except Exception:
            pass
            
        print("\n¡Navegador cerrado! Tu sesión ha sido guardada.")
        print("Ahora puedes iniciar: python monitor.py")

if __name__ == "__main__":
    # Windows needs the Proactor loop for Playwright's browser subprocess.
    # The policy API is deprecated in 3.14+, so silence that warning.
    if sys.platform.startswith("win"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass
    asyncio.run(main())
