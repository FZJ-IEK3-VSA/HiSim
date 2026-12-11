import sys, json
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.firefox.launch(); page = b.new_page(viewport={"width": 1240, "height": 900})
    page.goto("file://" + sys.argv[1])
    boxes = page.evaluate("Array.from(document.querySelectorAll('.diagram')).map(d => {const r = d.getBoundingClientRect(); return [r.top + window.scrollY, r.height]})")
    print(json.dumps(boxes)); b.close()
