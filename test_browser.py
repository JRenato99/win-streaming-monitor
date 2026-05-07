import asyncio
from playwright.async_api import async_playwright
import os

async def test_launch():
    print("Starting Playwright launch test...")
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=['--headless=new', '--no-sandbox'])
            page = await browser.new_page()
            
            print("Navigating to https://go.wintv.pe/ ...")
            await page.goto("https://go.wintv.pe/", timeout=30000)
            
            title = await page.title()
            print(f"Page title: {title}")
            
            # Take a screenshot to verify rendering
            screenshot_path = "test_screenshot.png"
            await page.screenshot(path=screenshot_path)
            print(f"Screenshot saved to {screenshot_path}")
            
            await browser.close()
            return True
    except Exception as e:
        print(f"Playwright test FAILED: {e}")
        return False

if __name__ == "__main__":
    asyncio.run(test_launch())
