"""Read-only website health check for socialchamp.com (main site and blog).

Opens public pages like a visitor, never logs in, never submits anything.
    python checker/run.py --limit 20
"""
import argparse
import asyncio
import collections
import html
import json
import pathlib
import re
import time
from urllib.parse import urldefrag, urlparse

import requests
from playwright.async_api import async_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent
SECTIONS = {
    "Website": ["https://www.socialchamp.com/sitemap_index.xml"],
    "Blog": ["https://www.socialchamp.com/blog/sitemap_index.xml"],
}
VIEWS = {
    "Desktop": {"viewport": {"width": 1366, "height": 800}},
    "Mobile": {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True},
}
UA = "Mozilla/5.0 (compatible; SocialChampSiteChecker/1.0)"
ORDER = {"Urgent": 0, "Important": 1, "Minor": 2}


def sitemap_urls(url):
    for attempt in range(1, 5):  # a single slow answer must not lose the whole scan
        try:
            response = requests.get(url, headers={"User-Agent": UA}, timeout=60)
            response.raise_for_status()
            break
        except requests.RequestException:
            if attempt == 4:
                raise
            time.sleep(attempt * 10)
    body = response.text
    locs = [html.unescape(x.strip()) for x in re.findall(r"<loc>(.*?)</loc>", body, re.S)]
    if "<sitemapindex" in body:
        return [u for child in locs for u in sitemap_urls(child)]
    return locs


KEY_PAGES = re.compile(r"(\.com/?$|\.com/blog/?$|/pricing/?$|alternative|/features?(/|$)|/integrations?/?$|/demo|/contact)")


def pick(limit, shard=(0, 1), key_only=False):
    pages = []
    for section, maps in SECTIONS.items():
        urls = list(dict.fromkeys(u for m in maps for u in sitemap_urls(m)))
        if limit:  # test run: key pages first, then an even spread over the rest
            half = limit // len(SECTIONS)
            key = [u for u in urls if re.search(r"/(pricing|alternatives?)/?$|\.com/?$|\.com/blog/?$", u)][:3]
            rest = [u for u in urls if u not in key]
            step = max(1, len(rest) // max(1, half - len(key)))
            urls = (key + rest[::step])[:half]
        if key_only:
            urls = [u for u in urls if KEY_PAGES.search(u)][:60]
        pages += [(section, u) for u in urls]
    return pages[shard[0]::shard[1]]


async def check_view(browser, url, view):
    context = await browser.new_context(user_agent=None, **VIEWS[view])
    page = await context.new_page()
    errors, failed = [], []
    page.on("pageerror", lambda e: errors.append(str(e).split("\n")[0][:160]))
    page.on("response", lambda r: failed.append((r.status, r.url, r.request.resource_type))
            if r.status >= 400 else None)
    out = {"view": view, "errors": errors, "failed": failed}
    try:
        start = time.time()
        response = await page.goto(url, wait_until="load", timeout=45000)
        out.update(status=response.status, final=page.url, seconds=round(time.time() - start, 1))
        # Scroll so lazy images and sections load.
        await page.evaluate("""async () => {
            for (let y = 0; y < Math.min(document.body.scrollHeight, 40000); y += 700) {
                window.scrollTo(0, y); await new Promise(r => setTimeout(r, 80)); }
            window.scrollTo(0, 0); }""")
        try:
            await page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:
            pass
        out.update(await page.evaluate((ROOT / "checker" / "collect.js").read_text(encoding="utf-8")))
        await page.add_script_tag(path=str(ROOT / "vendor" / "axe.min.js"))
        out["axe"] = await page.evaluate("""async () => (await axe.run(document, {
            runOnly: ['wcag2a', 'wcag2aa'], resultTypes: ['violations']})).violations
            .filter(v => v.impact === 'critical' || v.impact === 'serious')
            .map(v => ({id: v.id, help: v.help, count: v.nodes.length}))""")
        out["_page"] = (context, page)
    except Exception as exc:
        out["load_error"] = str(exc).split("\n")[0][:200]
        await context.close()
    return out


def findings(url, view, d):
    article = "/blog/" in url and not url.rstrip("/").endswith("/blog")
    """Turn one page view into (severity, area, problem, detail) rows."""
    f = []
    add = lambda *row: f.append(row)
    if d.get("load_error"):
        add("Urgent", "Developer", "Page did not load", d["load_error"])
        return f
    if d["status"] >= 400:
        add("Urgent", "Developer", f"Page returns error {d['status']}", "")
        return f
    if urldefrag(d["final"])[0].rstrip("/") != url.rstrip("/"):
        add("Important", "SEO", "Sitemap URL redirects", d["final"])
    if d["textLength"] < 300:
        add("Urgent", "Developer", "Page is almost empty", f"{d['textLength']} characters")
    for x in d["leftovers"]:
        add("Urgent", "Developer", x["label"], x["found"])
    if d["scrollWidth"] > d["viewportWidth"] + 2 and d["wide"]:
        add("Important", "Design", "Page scrolls sideways", "; ".join(d["wide"][:3]))
    for t in d["tables"]:
        for key, sev, label in (("empty", "Urgent", "Table is empty"), ("overflow", "Important", "Table goes off screen"),
                                ("ragged", "Important", "Table rows have different column counts"),
                                ("emptyHeader", "Important", "Table heading cell is empty"),
                                ("noHeader", "Minor", "Table has no heading row")):
            if t[key]:
                add(sev, "Design", label, f"table {t['n']}: {t['sample']}")
    for tag in ("h2", "h3", "h4", "li"):
        groups = {k: [t for t in v if not re.match(r"(?i)\s*(tl;?dr|short summary|quick summary)", t)]
                  for k, v in d["sizes"][tag].items()}
        groups = {k: v for k, v in groups.items() if v} if article else {}
        if len(groups) > 1:
            main = max(groups, key=lambda k: len(groups[k]))
            odd = {k: v for k, v in groups.items() if abs(int(k) - int(main)) >= 3 and len(v) <= len(groups[main]) / 2}
            if odd:
                add("Minor", "Design", f"{tag.upper()} font size not uniform",
                    "; ".join(f"{k}px (normal {main}px): {v[0]}" for k, v in list(odd.items())[:3]))
    h2, h3 = d["sizes"]["h2"], d["sizes"]["h3"]
    if h2 and h3 and max(map(int, h3)) > max(map(int, h2)):
        add("Important", "Design", "H3 is bigger than H2", f"H3 {max(map(int, h3))}px, H2 {max(map(int, h2))}px")
    if d["brokenImages"]:
        add("Urgent", "Developer", "Broken image", "; ".join(d["brokenImages"][:3]))
    for status, src, kind in dict.fromkeys(d["failed"]):
        if kind in ("stylesheet", "script", "font") and urlparse(src).netloc.endswith("socialchamp.com"):
            add("Urgent", "Developer", f"Missing {kind} file ({status})", src)
    if d["errors"]:
        add("Important", "Developer", "JavaScript error", "; ".join(list(dict.fromkeys(d["errors"]))[:3]))
    if d["deadButtons"]:
        add("Important", "Design", "Button with no link", "; ".join(d["deadButtons"]))
    if view == "Desktop":  # SEO facts are the same on both views
        if "noindex" in d["robots"].lower():
            add("Urgent", "SEO", "Page is set to noindex but is in the sitemap", d["robots"])
        if not d["title"]:
            add("Urgent", "SEO", "Title missing", "")
        elif len(d["title"]) > 65:
            add("Minor", "SEO", "Title too long", f"{len(d['title'])} characters")
        if not d["description"]:
            add("Important", "SEO", "Meta description missing", "")
        if len(d["h1"]) != 1:
            add("Important", "SEO", "H1 missing" if not d["h1"] else "More than one H1", " | ".join(d["h1"])[:160])
        if not d["canonical"]:
            add("Important", "SEO", "Canonical missing", "")
        elif d["canonical"].rstrip("/") != url.rstrip("/"):
            add("Important", "SEO", "Canonical points to another URL", d["canonical"])
        if d["badSchema"]:
            add("Important", "SEO", "Broken schema (JSON-LD)", "; ".join(d["badSchema"]))
        if d["emptyHeadings"]:
            add("Minor", "SEO", "Empty heading", f"{d['emptyHeadings']}")
        if d["noAlt"]:
            add("Minor", "SEO", "Images without alt text", f"{d['noAlt']}")
        if d["seconds"] > 15:
            add("Important", "Developer", "Page is very slow", f"{d['seconds']} seconds")
    for v in d.get("axe", []):
        add("Minor", "Accessibility", v["help"], f"{v['count']} places ({v['id']})")
    return f


def link_status(url):
    try:
        with requests.get(url, headers={"User-Agent": UA}, timeout=25, stream=True, allow_redirects=True) as r:
            # A different address after following redirects means the link should be updated.
            if r.status_code == 200 and r.history and r.url.rstrip("/") != url.rstrip("/"):
                return "redirect " + r.url
            return r.status_code
    except requests.exceptions.SSLError:
        return "security certificate error"
    except requests.RequestException as exc:
        return type(exc).__name__


async def run(pages, workers, snapshots=None, targets=None):
    started = time.time()
    shots = ROOT / "out" / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    rows, linked = [], collections.defaultdict(set)
    gate = asyncio.Semaphore(workers)

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chromium")

        async def one(i, section, url):
            async with gate:
                for view in VIEWS:
                    d = await check_view(browser, url, view)
                    found = findings(url, view, d)
                    if found and found[0][2].startswith(("Page did not load", "Page returns error")):
                        # Confirm before raising an alarm.
                        await asyncio.sleep(5)
                        if "_page" in d:
                            await d.pop("_page")[0].close()
                        d = await check_view(browser, url, view)
                        found = findings(url, view, d)
                    if snapshots is not None and view == "Desktop" and "title" in d:
                        snapshots[url] = {"section": section, "title": d["title"], "description": d["description"],
                                          "h1": " | ".join(d["h1"])[:200], "canonical": d["canonical"],
                                          "words": d["words"], "schema": ",".join(d["schemaTypes"])}
                    for link in d.get("links", []):
                        linked[urldefrag(link)[0]].add(url)
                    shot = ""
                    if "_page" in d:
                        context, page = d.pop("_page")
                        if any(r[0] != "Minor" for r in found):
                            shot = f"shots/{i:05d}-{view.lower()}.jpg"
                            try:
                                await page.screenshot(path=str(ROOT / "out" / shot), full_page=True,
                                                      type="jpeg", quality=45, timeout=20000)
                            except Exception:
                                shot = ""
                        await context.close()
                    rows.extend({"section": section, "url": url, "view": view, "severity": s, "area": a,
                                 "problem": pr, "detail": de, "shot": shot} for s, a, pr, de in found)
                print(f"{i + 1}/{len(pages)} done", flush=True)

        await asyncio.gather(*(one(i, s, u) for i, (s, u) in enumerate(pages)))
        await browser.close()

    sections = {u: s for s, u in pages}
    if targets is not None:
        targets.update(u for u, sources in linked.items() if sources - {u})
    print(f"checking {len(linked)} links", flush=True)
    link_gate = asyncio.Semaphore(8)

    async def link(url):
        async with link_gate:
            return url, await asyncio.to_thread(link_status, url)

    for url, status in await asyncio.gather(*(link(u) for u in linked)):
        # Other sites often block bots (403/429/999); only clear failures count for them.
        ours = urlparse(url).netloc.endswith("socialchamp.com")
        if ours and str(status).startswith("redirect "):
            for source in sorted(linked[url])[:5]:
                rows.append({"section": sections[source], "url": source, "view": "Both", "severity": "Minor",
                             "area": "SEO", "problem": "Internal link goes through a redirect",
                             "detail": f"{url} -> {status[9:]}", "shot": ""})
            continue
        dead = status in (404, 410) or (ours and (not isinstance(status, int) or status >= 400))
        if dead:
            for source in sorted(linked[url])[:5]:
                rows.append({"section": sections[source], "url": source, "view": "Both",
                             "severity": "Urgent" if ours else "Important", "area": "SEO",
                             "problem": "Broken link", "detail": f"{url} ({status})", "shot": ""})
    return pages, rows, round(time.time() - started)


def merge(rows):
    # Same problem on desktop and mobile becomes one line.
    merged = {}
    for r in rows:
        key = (r["section"], r["url"], r["problem"], r["detail"])
        if key in merged:
            if merged[key]["view"] != r["view"]:
                merged[key]["view"] = "Both"
        else:
            merged[key] = dict(r)
    return sorted(merged.values(), key=lambda r: (r["section"], ORDER[r["severity"]], r["problem"], r["url"]))


def report(pages, rows, seconds):
    rows = merge(rows)
    (ROOT / "out" / "results.json").write_text(
        json.dumps({"pages": pages, "seconds": seconds, "rows": rows}, indent=1), encoding="utf-8")
    e = html.escape
    parts = ["<!doctype html><meta charset=utf-8><title>Site check</title><style>body{font:14px system-ui;margin:24px}"
             "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:6px;vertical-align:top;"
             "word-break:break-word}.Urgent{background:#ffe0e0}.Important{background:#fff3d6}</style>",
             f"<h1>Site check: {len(pages)} pages, {len(rows)} findings, {seconds} seconds</h1>"]
    for section in SECTIONS:
        mine = [r for r in rows if r["section"] == section]
        parts.append(f"<h2>{section} ({len(mine)})</h2><table><tr><th>Priority<th>Area<th>Problem<th>Page<th>View<th>Detail<th>Screenshot")
        for r in mine:
            shot = f"<a href='{r['shot']}'>open</a>" if r["shot"] else ""
            parts.append(f"<tr class={r['severity']}><td>{r['severity']}<td>{r['area']}<td>{e(r['problem'])}"
                         f"<td><a href='{e(r['url'])}'>{e(urlparse(r['url']).path or '/')}</a><td>{r['view']}"
                         f"<td>{e(str(r['detail']))}<td>{shot}")
        parts.append("</table>")
    (ROOT / "out" / "report.html").write_text("".join(parts), encoding="utf-8")
    print(f"\n{len(pages)} pages in {seconds}s, {len(rows)} findings")
    for (sev, problem), n in sorted(collections.Counter((r["severity"], r["problem"]) for r in rows).items(),
                                    key=lambda x: (ORDER[x[0][0]], -x[1])):
        print(f"{sev:9} {n:4}  {problem}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="0 = every page in the sitemaps")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    report(*asyncio.run(run(pick(args.limit), args.workers)))
