import asyncio
import os
from playwright.async_api import async_playwright

async def main():
    print("=====================================================")
    print("  ABRIENDO NAVEGADOR PARA INICIO DE SESIÓN MANUAL")
    print("=====================================================")
    
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    user_data_dir = os.path.join(BASE_DIR, "playwright_data")
    async with async_playwright() as p:
        context = await p.webkit.launch_persistent_context(
            user_data_dir,
            headless=False,  # MODO VISIBLE
            viewport={'width': 1280, 'height': 720},
            ignore_https_errors=True,
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
        )
        # Ocultar la variable webdriver para evitar detección anti-bot
        await context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        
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
    asyncio.run(main())
