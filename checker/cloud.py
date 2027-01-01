"""Cloud entry point. The repository is public, so nothing found is ever printed or uploaded.

    python checker/cloud.py scan --shard 0 --shards 8   # check pages, write to the private Sheet
    python checker/cloud.py report --shards 8           # compare with yesterday, update tabs, email
    python checker/cloud.py watch                       # key pages only, email only new problems
"""
import argparse
import asyncio
import collections
import datetime as dt
import html
import json
import os
import smtplib
import sys
from email.message import EmailMessage
from urllib.parse import urlparse

import gspread
from playwright.async_api import async_playwright

import run as checker
import seo

PKT = dt.timezone(dt.timedelta(hours=5))
COLUMNS = ["Priority", "Area", "Problem", "Page", "View", "Detail", "First seen", "New?"]
SERIOUS = ("Urgent", "Important")
RAW = ["Run", "Part", "Kind", "Data"]
PAGE_FIELDS = ["url", "section", "title", "description", "h1", "canonical", "words", "schema"]


def now():
    return dt.datetime.now(PKT).strftime("%Y-%m-%d %H:%M")


def book():
    account = json.loads(os.environ["GOOGLE_SA_JSON"].lstrip("\ufeff"))
    return gspread.service_account_from_dict(account).open_by_key(os.environ["SHEET_ID"])


def tab(sheet, name, header):
    try:
        return sheet.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = sheet.add_worksheet(name, rows=100, cols=len(header))
        ws.update([header], value_input_option="RAW")
        ws.freeze(rows=1)
        return ws


def replace(ws, header, rows):
    ws.clear()
    ws.resize(rows=max(len(rows) + 1, 2), cols=len(header))
    ws.update([header] + rows, value_input_option="RAW")  # RAW: page text can never become a formula


def key(r):
    return f"{r['section']}|{r['url']}|{r['problem']}"


def scan(shard, shards, workers, run_id):
    pages = checker.pick(0, (shard, shards))
    snapshots, targets = {}, set()
    _, rows, _ = asyncio.run(checker.run(pages, workers, snapshots, targets))
    items = [("row", {k: str(v)[:900] for k, v in r.items() if k != "shot"}) for r in checker.merge(rows)]
    items += [("page", {"url": url, **p}) for url, p in snapshots.items()]
    ours = sorted(t for t in targets if "socialchamp.com" in urlparse(t).netloc)
    items += [("links", ours[i:i + 300]) for i in range(0, len(ours), 300)]
    items.append(("done", len(pages)))  # shows this part finished, even when it found nothing
    data = [[run_id, shard, kind, json.dumps(value)] for kind, value in items]
    tab(book(), "Raw", RAW).append_rows(data, value_input_option="RAW")
    print(f"part {shard + 1}/{shards}: {len(pages)} pages checked")


async def screenshots(rows, limit=6):
    """Fresh screenshots for the most serious pages, kept in memory and only emailed."""
    shots, seen = [], set()
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chromium")
        for r in sorted(rows, key=lambda r: checker.ORDER[r["severity"]]):
            if len(shots) >= limit or r["url"] in seen or r["severity"] not in SERIOUS:
                continue
            seen.add(r["url"])
            view = "Mobile" if r["view"] == "Mobile" else "Desktop"
            context = await browser.new_context(**checker.VIEWS[view])
            try:
                page = await context.new_page()
                await page.goto(r["url"], wait_until="load", timeout=45000)
                image = await page.screenshot(type="jpeg", quality=40)
                shots.append((r, view, image))
            except Exception:
                pass
            await context.close()
        await browser.close()
    return shots


def send(subject, body, shots):
    address = os.environ["REPORT_EMAIL"]
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = address, address, subject
    message.set_content("Open this email in HTML view.")
    for i, (r, view, _) in enumerate(shots):
        body += (f"<h3>{html.escape(r['problem'])} ({view})</h3><p>{html.escape(r['url'])}</p>"
                 f"<img src='cid:shot{i}' style='max-width:600px;border:1px solid #ccc'>")
    message.add_alternative(body, subtype="html")
    for i, (_, _, image) in enumerate(shots):
        message.get_payload()[1].add_related(image, "image", "jpeg", cid=f"<shot{i}>")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
        smtp.login(address, os.environ["GMAIL_APP_PASSWORD"].replace(" ", ""))
        smtp.send_message(message)


def grouped(rows, limit=25):
    """One line per problem, however many pages have it."""
    groups = collections.defaultdict(list)
    for r in rows:
        groups[(checker.ORDER[r["severity"]], r["severity"], r["section"], r["problem"])].append(r)
    if not groups:
        return "<p>None.</p>"
    items = []
    for (_, severity, section, problem), found in sorted(groups.items())[:limit]:
        examples = "".join(f"<br><a href='{html.escape(r['url'])}'>{html.escape(urlparse(r['url']).path)}</a> "
                           f"<small>{html.escape(str(r['detail'])[:160])}</small>" for r in found[:3])
        items.append(f"<li><b>{severity}</b> [{section}] {html.escape(problem)}: {len(found)} page(s){examples}</li>")
    more = f"<li>+{len(groups) - limit} more in the Sheet</li>" if len(groups) > limit else ""
    return "<ul>" + "".join(items) + more + "</ul>"


def known(sheet):
    ws = tab(sheet, "Known", ["Key", "First seen"])
    return ws, {row[0]: row[1] for row in ws.get_all_values()[1:] if len(row) > 1}


def report(shards, run_id):
    sheet = book()
    rows, snapshots, targets, done = [], {}, set(), {}
    snapshots_kept = {}
    for run, part, kind, data in (r[:4] for r in tab(sheet, "Raw", RAW).get_all_values()[1:] if len(r) >= 4):
        if run != run_id:
            continue
        value = json.loads(data)
        if kind == "row":
            rows.append(value)
        elif kind == "page":
            snapshots[value.pop("url")] = value
        elif kind == "links":
            targets.update(value)
        else:
            done[part] = value
    pages, missing = sum(done.values()), shards - len(done)
    ws_pages = tab(sheet, "Pages", PAGE_FIELDS)
    before_pages = {}
    for cells in ws_pages.get_all_values()[1:]:
        old = dict(zip(PAGE_FIELDS, cells + [""] * len(PAGE_FIELDS)))
        old["words"] = int(old["words"] or 0)
        before_pages[old.pop("url")] = old
    # A page that did not open today is reported as such, not as changed or removed.
    failed = {r["url"] for r in rows if r["problem"].startswith(("Page did not load", "Page returns error"))}
    for url in failed:
        snapshots.pop(url, None)
        if url in before_pages:
            snapshots_kept[url] = before_pages.pop(url)
    rows += seo.duplicates(snapshots) + seo.thin(snapshots)
    rows += seo.site_wide([u for u in snapshots if checker.KEY_PAGES.search(u)])
    if not missing:  # with a part missing, pages would look orphaned or removed when they are not
        rows += seo.orphans(snapshots, targets) + seo.changes(snapshots, before_pages)
    else:
        rows += seo.changes(snapshots, {u: p for u, p in before_pages.items() if u in snapshots})
    ws_known, before = known(sheet)
    first_ever = not before
    for r in rows:
        r["first"] = before.get(key(r)) or now()
        r["new"] = not first_ever and key(r) not in before
    for section in checker.SECTIONS:
        mine = sorted((r for r in rows if r["section"] == section),
                      key=lambda r: (not r["new"], checker.ORDER[r["severity"]], r["problem"], r["url"]))
        replace(tab(sheet, section, COLUMNS), COLUMNS,
                [[r["severity"], r["area"], r["problem"], r["url"], r["view"], r["detail"], r["first"],
                  "NEW" if r["new"] else ""] for r in mine])
    # If a part failed, keep yesterday's memory for its pages so they do not come back as "new".
    remember = dict(before) if missing else {}
    remember.update({key(r): r["first"] for r in rows})
    replace(ws_known, ["Key", "First seen"], [list(x) for x in remember.items()])
    count = collections.Counter(r["severity"] for r in rows)
    new = [r for r in rows if r["new"]]
    tab(sheet, "History", ["Date", "Pages", "Urgent", "Important", "Minor", "New", "Failed parts"]).append_row(
        [now(), pages, count["Urgent"], count["Important"], count["Minor"], len(new), missing],
        value_input_option="RAW")
    # A page that failed today keeps its old snapshot, so tomorrow still has something to compare with.
    keep = {**before_pages, **snapshots} if missing else {u: snapshots.get(u, before_pages.get(u)) for u in snapshots}
    keep.update(snapshots_kept)
    replace(ws_pages, PAGE_FIELDS, [[u] + [p[f] for f in PAGE_FIELDS[1:]] for u, p in keep.items()])
    link = f"<p><a href='https://docs.google.com/spreadsheets/d/{os.environ['SHEET_ID']}/edit'>Open Google Sheet</a></p>"
    body = (link + f"<p>Pages checked: <b>{pages}</b><br>Urgent: <b>{count['Urgent']}</b><br>Important: "
            f"<b>{count['Important']}</b><br>Minor: <b>{count['Minor']}</b><br>New since last scan: <b>{len(new)}</b></p>")
    if missing:
        body += f"<p><b>Warning: {missing} of {shards} parts did not finish, so some pages were not checked.</b></p>"
    body += "<h2>New problems</h2>" + ("<p>First scan: everything is listed below.</p>" if first_ever else grouped(new))
    body += "<h2>Urgent and important</h2>" + grouped([r for r in rows if r["severity"] in SERIOUS]) + link
    send(f"Website check {now()[:10]}: {count['Urgent']} urgent, {len(new)} new", body,
         asyncio.run(screenshots(new or rows)))
    # Yesterday's raw rows are no longer needed.
    replace(tab(sheet, "Raw", RAW), RAW, [])
    print(f"report sent ({pages} pages, {missing} parts missing)")


def watch(workers):
    sheet = book()
    _, rows, _ = asyncio.run(checker.run(checker.pick(0, key_only=True), workers))
    ws = tab(sheet, "Alerts", ["Key", "First seen", "Priority", "Problem", "Page", "Detail"])
    open_alerts = {r[0]: r[1] for r in ws.get_all_values()[1:] if r}
    _, daily = known(sheet)
    rows = [r for r in checker.merge(rows) if r["severity"] in SERIOUS]
    new = [r for r in rows if key(r) not in open_alerts and key(r) not in daily]
    replace(ws, ["Key", "First seen", "Priority", "Problem", "Page", "Detail"],
            [[key(r), open_alerts.get(key(r)) or now(), r["severity"], r["problem"], r["url"], str(r["detail"])[:900]]
             for r in rows])
    if new:
        send(f"Website alert: {len(new)} new problem(s) on key pages", grouped(new),
             asyncio.run(screenshots(new)))
    print("key pages checked")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["scan", "report", "watch"])
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=8)
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    missing = [n for n in ("GOOGLE_SA_JSON", "SHEET_ID", "REPORT_EMAIL", "GMAIL_APP_PASSWORD") if not os.environ.get(n)]
    if missing:
        sys.exit("Missing secrets: " + ", ".join(missing))
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    try:
        if args.command == "scan":
            scan(args.shard, args.shards, args.workers, run_id)
        elif args.command == "report":
            report(args.shards, run_id)
        else:
            watch(args.workers)
    except Exception as exc:  # the message could contain private data; print the type only
        sys.exit(f"{args.command} failed: {type(exc).__name__}")
