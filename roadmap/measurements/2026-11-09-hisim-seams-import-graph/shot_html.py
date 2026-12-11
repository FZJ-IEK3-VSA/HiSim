import sys
from playwright.sync_api import sync_playwright
src, out = sys.argv[1], sys.argv[2]
with sync_playwright() as p:
    b = p.firefox.launch(); page = b.new_page(viewport={"width": 1240, "height": 900})
    page.goto("file://" + src); page.screenshot(path=out, full_page=True, timeout=180_000)
    print(page.evaluate("document.body.scrollHeight")); b.close()
