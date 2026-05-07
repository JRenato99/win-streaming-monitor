import asyncio
from playwright.async_api import async_playwright

async def inspect():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=['--headless=new'])
        page = await browser.new_page()
        await page.goto("https://go.wintv.pe/")
        await page.wait_for_timeout(10000) # wait long enough
        
        # Dump all text content
        content = await page.content()
        with open("login_dom.html", "w", encoding="utf-8") as f:
            f.write(content)
        
        # List all inputs
        inputs = await page.locator("input").all()
        print(f"Found {len(inputs)} input elements in main frame:")
        for idx, inp in enumerate(inputs):
            name = await inp.get_attribute("name")
            type_attr = await inp.get_attribute("type")
            placeholder = await inp.get_attribute("placeholder")
            print(f"  Input {idx}: name={name}, type={type_attr}, placeholder={placeholder}")
            
        # Check iframes
        frames = page.frames
        print(f"Found {len(frames)} frames.")
        for f in frames:
            inputs = await f.locator("input").all()
            for idx, inp in enumerate(inputs):
                name = await inp.get_attribute("name")
                type_attr = await inp.get_attribute("type")
                placeholder = await inp.get_attribute("placeholder")
                print(f"  [Frame {f.name}] Input {idx}: name={name}, type={type_attr}, placeholder={placeholder}")

        await browser.close()

if __name__ == "__main__":
    asyncio.run(inspect())
