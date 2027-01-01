"""Offline test of the report step with a fake Sheet and no email."""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "checker"))
import cloud
import gspread


class Tab:
    def __init__(self): self.rows = []
    def update(self, rows, **_): self.rows = [list(map(str, r)) for r in rows]
    def append_rows(self, rows, **_): self.rows += [list(map(str, r)) for r in rows]
    def append_row(self, row, **_): self.append_rows([row])
    def get_all_values(self): return self.rows
    def clear(self): self.rows = []
    def resize(self, **_): pass
    def freeze(self, **_): pass


class Book(dict):
    def worksheet(self, name):
        if name not in self:
            raise gspread.WorksheetNotFound(name)
        return self[name]
    def add_worksheet(self, name, **_):
        self[name] = Tab()
        return self[name]


def test_report_marks_only_new_problems_and_flags_missing_parts(monkeypatch):
    sheet, sent = Book(), []
    os.environ["SHEET_ID"] = "x"
    monkeypatch.setattr(cloud, "book", lambda: sheet)
    monkeypatch.setattr(cloud, "send", lambda subject, body, shots: sent.append((subject, body)))

    async def no_shots(rows, limit=6):
        return []
    monkeypatch.setattr(cloud, "screenshots", no_shots)
    monkeypatch.setattr(cloud.seo, "site_wide", lambda urls: [])
    item = lambda run, kind, value: [run, 0, kind, json.dumps(value)]
    row = lambda run, url: item(run, "row", cloud.seo.row("Blog", url, "Urgent", "SEO", "Broken link", "x (404)"))
    page = lambda run, title: item(run, "page", {"url": "https://a/1", "section": "Blog", "title": title,
                                                 "description": "", "h1": "h", "canonical": "c", "words": 900,
                                                 "schema": ""})
    links = lambda run: item(run, "links", ["https://a/1"])
    cloud.tab(sheet, "Raw", cloud.RAW).append_rows(
        [row("1", "https://a/1"), page("1", "Old"), links("1"), item("1", "done", 10)])
    cloud.report(1, "1")
    cloud.tab(sheet, "Raw", cloud.RAW).append_rows(
        [row("2", "https://a/1"), row("2", "https://a/2"), page("2", "New"), item("2", "done", 10)])
    cloud.report(2, "2")
    assert "0 new" in sent[0][0] and "2 new" in sent[1][0]
    assert "did not finish" in sent[1][1]
    found = {(r[2], r[3]): r[7] for r in sheet["Blog"].rows[1:]}
    assert found[("Broken link", "https://a/2")] == "NEW" and found[("Broken link", "https://a/1")] == ""
    assert found[("Title changed", "https://a/1")] == "NEW"
