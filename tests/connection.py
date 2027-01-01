"""Can the cloud machine open the site like a visitor? Prints status numbers only."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "checker"))
from playwright.sync_api import sync_playwright

import run as checker

pages = checker.pick(0)
print("pages in sitemaps:", len(pages))
with sync_playwright() as p:
    browser = p.chromium.launch(channel="chromium")
    page = browser.new_page()
    results = [page.goto(url, timeout=45000).status for _, url in pages[::200]]
print("statuses:", sorted(set(results)))
sys.exit(0 if results and set(results) == {200} else 1)
