"""Checks that need the whole site or yesterday's scan: what an SEO lead or developer would compare."""
import collections
import datetime as dt
import socket
import ssl
import urllib.robotparser

import requests

HOST = "www.socialchamp.com"


def row(section, url, severity, area, problem, detail=""):
    return {"section": section, "url": url, "view": "Both", "severity": severity, "area": area,
            "problem": problem, "detail": detail}


def duplicates(pages):
    out = []
    for field, label in (("title", "Duplicate title"), ("description", "Duplicate meta description")):
        groups = collections.defaultdict(list)
        for url, p in pages.items():
            if p[field]:
                groups[p[field].strip().lower()].append(url)
        for urls in groups.values():
            if len(urls) > 1:
                for url in urls:
                    other = next(u for u in urls if u != url)
                    out.append(row(pages[url]["section"], url, "Important", "SEO", label, f"same as {other}"))
    return out


def orphans(pages, targets):
    linked = {t.split("?")[0].rstrip("/") for t in targets}
    return [row(p["section"], url, "Important", "SEO", "No other page links here (orphan)")
            for url, p in pages.items() if url.rstrip("/") not in linked]


def thin(pages):
    return [row(p["section"], url, "Minor", "SEO", "Very little content", f"{p['words']} words")
            for url, p in pages.items() if p["section"] == "Blog" and p["words"] < 300]


def changes(pages, before):
    """Compare with the previous scan: sudden changes are how most breakage shows up."""
    out = []
    for url, p in pages.items():
        old = before.get(url)
        if not old:
            continue
        add = lambda severity, problem, detail: out.append(row(p["section"], url, severity, "Change", problem, detail))
        for field, label in (("title", "Title changed"), ("h1", "H1 changed"), ("canonical", "Canonical changed")):
            if old[field] != p[field]:
                add("Urgent" if not p[field] or field == "canonical" else "Important", label,
                    f"was: {old[field] or '(empty)'} / now: {p[field] or '(empty)'}")
        if old["words"] > 100 and p["words"] < old["words"] * 0.7:
            add("Urgent", "Content suddenly much shorter", f"{old['words']} words -> {p['words']}")
        lost = set(filter(None, old["schema"].split(","))) - set(p["schema"].split(","))
        if lost:
            add("Important", "Schema removed", ", ".join(sorted(lost)))
    out += [row(old["section"], url, "Important", "Change", "Page removed from sitemap")
            for url, old in before.items() if url not in pages]
    return out


def site_wide(key_urls):
    """robots.txt, certificate, http redirect and the 404 page."""
    out = []
    home = f"https://{HOST}/"
    bad = lambda problem, detail="", severity="Urgent": out.append(
        row("Website", home, severity, "Developer", problem, detail))
    try:
        robots = requests.get(home + "robots.txt", timeout=30)
        if robots.status_code != 200:
            bad("robots.txt not opening", str(robots.status_code))
        else:
            parser = urllib.robotparser.RobotFileParser()
            parser.parse(robots.text.splitlines())
            blocked = [u for u in key_urls if not parser.can_fetch("Googlebot", u)]
            if blocked:
                bad("robots.txt blocks Google from important pages", ", ".join(blocked[:3]))
        context = ssl.create_default_context()
        with socket.create_connection((HOST, 443), timeout=30) as raw:
            with context.wrap_socket(raw, server_hostname=HOST) as tls:
                expires = dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"]), dt.UTC)
        days = (expires - dt.datetime.now(dt.UTC)).days
        if days < 21:
            bad("SSL certificate expires soon", f"{days} days left")
        plain = requests.get(f"http://{HOST}/", timeout=30, allow_redirects=False)
        if plain.status_code not in (301, 308):
            bad("http does not permanently redirect to https", str(plain.status_code), "Important")
        missing = requests.get(home + "this-page-should-not-exist-check", timeout=30)
        if missing.status_code != 404:
            bad("Missing pages do not return 404", str(missing.status_code), "Important")
    except (requests.RequestException, OSError) as exc:
        bad("Site-wide check failed", type(exc).__name__)
    return out
