"""Draw the demo images in docs/images/ from the repository's example files. Standard library only.

    python3 docs/make_demo_images.py           # rewrite the images
    python3 docs/make_demo_images.py --check   # exit 1 if any image is out of date

- settings.svg: what the fictional person asked for (examples/profile.sample.json)
- sheet.svg:    matches.csv as a spreadsheet shows it, written by scan.py's own append_matches from the sample
                report's new postings (examples/report.sample.json)
- picks.svg:    Claude's fit scores and reasons (examples/picks.sample.json), joined to the postings by link
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "images"
sys.path.insert(0, str(ROOT / "job-scanner" / "scripts"))
import scan  # noqa: E402

FONT = "-apple-system, Segoe UI, Helvetica, Arial, sans-serif"
INK, MUTED, LINE, BG, HEAD = "#1f2328", "#59636e", "#d0d7de", "#ffffff", "#f6f8fa"
GREEN, AMBER = "#1a7f37", "#9a6700"
WIDTH = 1000


def load(name):
    return json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))


def clip(text, n):
    text = str(text)
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def wrap(text, n):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > n:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    return lines + ([cur] if cur else [])


def t(x, y, s, size=13, fill=INK, weight="400", anchor="start"):
    return '<text x="{:.1f}" y="{:.1f}" font-size="{}" font-weight="{}" fill="{}" text-anchor="{}">{}</text>'.format(
        x, y, size, weight, fill, anchor, escape(str(s)))


def frame(height, body, label, width=WIDTH):
    return "\n".join(['<svg xmlns="http://www.w3.org/2000/svg" width="{0}" height="{1}" viewBox="0 0 {0} {1}" '
                      'font-family="{2}" role="img" aria-label="{3}">'.format(width, height, FONT, escape(label)),
                      '<rect width="100%" height="100%" rx="10" fill="{}" stroke="{}"/>'.format(BG, LINE)] + body + ["</svg>"]) + "\n"


def settings_svg():
    p = load("profile.sample.json")
    loc = p["locations"]
    where = " or ".join((["Remote (US)"] if loc.get("remote_us") else []) + loc.get("places", []))
    rows = [("Looking for", ", ".join(p["title_keywords"])),
            ("Where", where),
            ("Pay floor", "${:,}".format(p["min_salary"])),
            ("Most years asked", "{} at most".format(p["max_years_required"])),
            ("About me", p["about_me"]),
            ("Must-haves", p["must_haves"]),
            ("Deal-breakers", p["deal_breakers"]),
            ("Alerts", "{}, by email to the person's own address".format(p["alerts"]["cadence"]))]
    body = [t(28, 38, "settings.json", 15, INK, "600"),
            t(140, 38, "written by Claude Code from a short setup conversation", 13, MUTED)]
    y = 72
    for k, v in rows:
        lines = wrap(v, 104)
        body.append(t(28, y, k, 13, MUTED, "600"))
        for i, line in enumerate(lines):
            body.append(t(190, y + i * 20, line, 13))
        y += 20 * len(lines) + 12
    return frame(y + 8, body, "The fictional person's search settings")


def matches_rows():
    report = load("report.sample.json")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "matches.csv"
        scan.append_matches(path, report["new_roles"], report["date"])
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.reader(f))


def sheet_svg():
    rows = matches_rows()
    header, data = rows[0], rows[1:]
    show = [("found", 92), ("company", 128), ("title", 238), ("where", 70), ("pay", 92), ("flags", 196), ("link", 150)]
    idx = {name: header.index(name) for name, _ in show}
    letters = {name: chr(ord("A") + header.index(name)) for name, _ in show}
    x0, rowh, num = 24, 30, 34
    top = 56
    body = [t(24, 34, "matches.csv", 15, INK, "600"),
            t(122, 34, "opened as a sheet: one row per new match, newest at the bottom ({} of its {} columns)".format(
                len(show), len(header)), 13, MUTED)]
    total_w = num + sum(w for _, w in show)
    # column letters and row numbers, like a spreadsheet
    body.append('<rect x="{}" y="{}" width="{}" height="{}" fill="{}" stroke="{}"/>'.format(
        x0, top, total_w, rowh * (len(data) + 2), BG, LINE))
    body.append('<rect x="{}" y="{}" width="{}" height="{}" fill="{}"/>'.format(x0, top, total_w, rowh, HEAD))
    body.append('<rect x="{}" y="{}" width="{}" height="{}" fill="{}"/>'.format(x0, top, num, rowh * (len(data) + 2), HEAD))
    x = x0 + num
    for name, w in show:
        body.append(t(x + w / 2, top + 20, letters[name], 12, MUTED, "600", "middle"))
        body.append('<line x1="{0}" y1="{1}" x2="{0}" y2="{2}" stroke="{3}"/>'.format(x, top, top + rowh * (len(data) + 2), LINE))
        x += w
    for r in range(len(data) + 2):
        y = top + rowh * r
        body.append('<line x1="{}" y1="{}" x2="{}" y2="{}" stroke="{}"/>'.format(x0, y, x0 + total_w, y, LINE))
        if r:
            body.append(t(x0 + num / 2, y + 20, r, 12, MUTED, "400", "middle"))
    # header row and data
    for r, row in enumerate([header] + data, start=1):
        y = top + rowh * r + 20
        x = x0 + num
        for name, w in show:
            val = row[idx[name]]
            if r > 1 and name == "link":
                val = urlsplit(val).hostname or val
            body.append(t(x + 8, y, clip(val, int(w / 7.2)), 13, INK, "600" if r == 1 else "400"))
            x += w
    height = top + rowh * (len(data) + 2) + 22
    return frame(height, body, "matches.csv opened as a sheet", 2 * x0 + total_w)


def picks_svg():
    report = load("report.sample.json")
    by_url = {r["url"]: r for r in report["new_roles"]}
    picks = load("picks.sample.json")
    body = [t(28, 38, "picks.json", 15, INK, "600"),
            t(108, 38, "Claude's fit score from 1 to 5, with one line on why; 3 and up are emailed", 13, MUTED)]
    y = 70
    for p in picks:
        role = by_url[p["url"]]
        color = GREEN if p["fit"] >= 4 else AMBER
        body.append('<rect x="28" y="{}" width="48" height="26" rx="13" fill="{}"/>'.format(y - 18, color))
        body.append(t(52, y, "{}/5".format(p["fit"]), 13, "#ffffff", "700", "middle"))
        body.append(t(92, y, "{} · {}".format(role["company"], role["title"]), 14, INK, "600"))
        meta = " · ".join(x for x in [role.get("location", ""), role.get("pay", "") or "pay not stated"] if x)
        body.append(t(92, y + 20, meta, 12, MUTED))
        for i, line in enumerate(wrap(p["why"], 124)):
            body.append(t(92, y + 42 + i * 19, line, 13))
        y += 42 + 19 * len(wrap(p["why"], 124)) + 22
    return frame(y - 4, body, "Claude's picks with fit scores and reasons")


IMAGES = {"settings.svg": settings_svg, "sheet.svg": sheet_svg, "picks.svg": picks_svg}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if any image is out of date")
    a = ap.parse_args(argv)
    stale = []
    for name, make in IMAGES.items():
        text, path = make(), OUT / name
        if a.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            OUT.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print("wrote", path.relative_to(ROOT))
    if stale:
        print("out of date: " + ", ".join(stale) + " (run python3 docs/make_demo_images.py)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
