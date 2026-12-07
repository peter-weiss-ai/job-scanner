#!/usr/bin/env python3
"""Manage boards.json, the list of company job boards the scanner checks.

  find_boards.py 'Company One' 'Company Two'          look up each company's public board and print what it finds
  find_boards.py --add 'Company One' 'Company Two'    look them up and save the ones that are confirmed
  find_boards.py --url 'Company=https://...'          add a board from a link to the company's jobs page
  find_boards.py --add-file PATH                      merge another boards file (for example the starter list)
  find_boards.py --remove 'Company One'               stop scanning a company
  find_boards.py --list                               show what is being scanned

The exit status is 1 when none of the companies or links asked for could be found or added.

Lookups by name try likely board names on Greenhouse, Ashby and Lever. A guessed board is only saved when it is
confirmed to be that company: Greenhouse boards state their company name, and for Ashby and Lever at least one
posting has to mention the company. The board's own name is printed so it can be checked. For a company on
Workable (jobs at apply.workable.com/company), Workday (jobs at company.wd5.myworkdayjobs.com/Site) or Eightfold (a
careers page whose address has ?domain=...), use --url.
An Eightfold link is accepted only when its site is on eightfold.ai or on the company domain it names.

Names and links on a command line go in single quotes, never double quotes: a shell runs $(...) and backticks
inside double quotes before this script sees them.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse

from shared import UserError, data_dir, get, load_json, one_line, user_agent, why_failed, write_json

KINDS = ("greenhouse", "ashby", "lever", "workable", "workday", "eightfold")
FIELDS = {"greenhouse": 2, "ashby": 2, "lever": 2, "workable": 2, "workday": 4, "eightfold": 3}
LOOKUP_KINDS = ("greenhouse", "ashby", "lever")
LOOKUP_TIMEOUT = 20  # seconds for each lookup request
PAUSE = 0.2  # seconds between lookup requests, to go easy on the boards
SUFFIX_RE = re.compile(r"\b(inc|llc|ltd|corp|corporation|company|co|technologies|technology|labs|hq|group|ai|usa)\b")
LOCALE_RE = re.compile(r"[a-z]{2}(-[a-z]{2})?", re.I)  # "en-US", "fr-CA", "es" in a Workday careers link
# A plain DNS name: labels of letters, digits and hyphens, joined by dots. Nothing else is stored as a board's site.
HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+", re.I)
EIGHTFOLD_SITE = ".eightfold.ai"


class Refused(ValueError):
    """A link that looks like a jobs page but is not added. The message says why, in one line."""


def ascii_lower(s):
    """Lower case, with accents taken off letters ("Ünicode" -> "unicode") rather than the letters dropped."""
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()


def norm(s):
    return re.sub(r"[^a-z0-9]", "", ascii_lower(s))


def words(s):
    return re.findall(r"[a-z0-9]+", ascii_lower(s))


def core(name):
    """A company name without suffixes such as Inc, Labs or AI, squashed to letters and digits."""
    return norm(SUFFIX_RE.sub(" ", ascii_lower(name))) or norm(name)


def contains_run(outer, inner):
    """True when the word list `inner` appears in `outer` as consecutive whole words."""
    n = len(inner)
    return n > 0 and any(outer[i:i + n] == inner for i in range(len(outer) - n + 1))


def same_company(asked, board_name):
    """True when a board's own name plausibly is the company asked for: one name's whole words appear, in order,
    in the other ("DoorDash" and "DoorDash USA"), or they differ only by a suffix such as Inc or AI. Words are
    compared whole, so "Block" is not "Blockchain Capital", and "Northwind Labs" is not "Northwind Freight"."""
    a, b = words(asked), words(board_name)
    return bool(a and b) and (contains_run(b, a) or contains_run(a, b) or core(asked) == core(board_name))


def slugs(name):
    """Likely board names for a company name: "Northwind Labs" -> northwindlabs, northwind-labs, northwind, ..."""
    base = " ".join(words(name))
    trimmed = re.sub(r"\s+", " ", SUFFIX_RE.sub(" ", base)).strip()
    out = []
    for b in (base, trimmed):
        if b:  # a name made only of suffixes ("Labs Inc") doesn't turn into bare "hq" or "careers" guesses
            out += [b.replace(" ", ""), b.replace(" ", "-"), b.replace(" ", "") + "hq", b.replace(" ", "") + "careers"]
    return list(dict.fromkeys(s for s in out if s))


def from_url(name, url):
    """A boards.json entry (kind, [fields]) for a link to a company's jobs page, or None if it isn't one we read.
    An Eightfold-style link on a site that doesn't match the company domain it names raises Refused."""
    url = (url or "").strip()
    p = urllib.parse.urlsplit(url if "//" in url else "https://" + url)
    if p.scheme not in ("http", "https"):
        return None
    host = p.netloc.lower().split("@")[-1].split(":")[0]
    host = host[4:] if host.startswith("www.") else host
    parts = [urllib.parse.unquote(x) for x in p.path.split("/") if x]
    query = urllib.parse.parse_qs(p.query)
    if host == "jobs.ashbyhq.com" and parts:
        return "ashby", [name, parts[0]]
    if host == "greenhouse.io" or host.endswith(".greenhouse.io"):
        if len(parts) >= 3 and parts[:2] == ["v1", "boards"]:  # the API address: /v1/boards/<board>/jobs
            return "greenhouse", [name, parts[2]]
        slug = (query.get("for") or [None])[0] or (parts[0] if parts and parts[0] not in ("embed", "v1") else None)
        return ("greenhouse", [name, slug]) if slug else None
    if host == "jobs.lever.co" and parts:
        return "lever", [name, parts[0]]
    if host == "apply.workable.com":
        # /<account>/ or /<account>/j/<code>/; a bare /j/<code> link names no account, so it can't be used
        if len(parts) >= 5 and parts[:4] == ["api", "v1", "widget", "accounts"]:  # the listing's own address
            return "workable", [name, parts[4]]
        return ("workable", [name, parts[0]]) if parts and parts[0].lower() not in ("j", "api") else None
    if host.endswith(".myworkdayjobs.com"):
        if not HOST_RE.fullmatch(host):
            return None
        if len(parts) >= 4 and parts[:2] == ["wday", "cxs"]:  # the site's own API address: /wday/cxs/tenant/site/...
            return "workday", [name, host, parts[2], parts[3]]
        # a careers page: /Site, /en-US/Site or /es/Site, then /job/... for one posting
        site = next((x for x in parts if not LOCALE_RE.fullmatch(x) and x not in ("job", "jobs", "details")), None)
        return ("workday", [name, host, host.split(".")[0], site]) if site else None
    if parts and parts[0] == "careers" and query.get("domain"):
        # Eightfold sites have no address of their own to check against, and the link usually comes from a web
        # search. So the site must be on eightfold.ai, or be the company domain the link names (or a part of it):
        # a look-alike page on someone else's site can't be saved as a company's board.
        domain = query["domain"][0].strip()
        if not (HOST_RE.fullmatch(host) and HOST_RE.fullmatch(domain)):
            raise Refused("the Eightfold link's site or its domain= value isn't a plain site name, so it was NOT added.")
        company = domain.lower()
        if not (host.endswith(EIGHTFOLD_SITE) or host == company or host.endswith("." + company)):
            raise Refused(f"the Eightfold link is on {host}, which is neither on eightfold.ai nor part of {company}, "
                          "the company domain it names, so it was NOT added. Check the link in a browser.")
        return "eightfold", [name, host, domain]
    return None


class Probe:
    """What one board returned: status 'ok' (with a job count, which may be 0), 'missing' (HTTP 404) or 'error'."""

    def __init__(self, status, jobs=None, board_name=None, mentions=None, reason=""):
        self.status, self.jobs, self.board_name, self.mentions, self.reason = status, jobs, board_name, mentions, reason

    @property
    def count(self):
        return len(self.jobs or []) if isinstance(self.jobs, list) else int(self.jobs or 0)


class Finder:
    """Looks boards up. `fetch` is the one function that touches the network; tests pass a stand-in."""

    def __init__(self, fetch=None, sleep=time.sleep, pause=PAUSE, out=print):
        self.fetch, self.sleep, self.pause, self.out = fetch or get, sleep, pause, out

    def _get(self, url, **kw):
        if self.pause:
            self.sleep(self.pause)
        return self.fetch(url, timeout=LOOKUP_TIMEOUT, **kw)

    def probe(self, kind, entry, asked=None):
        """Load one board's listing. For Greenhouse also read the board's own company name; for Ashby and Lever count
        the postings that mention `asked`, since those boards don't state a name."""
        q = urllib.parse.quote(urllib.parse.unquote(str(entry[1])), safe="")
        try:
            if kind == "greenhouse":
                d = self._get(f"https://boards-api.greenhouse.io/v1/boards/{q}/jobs")
                jobs = d.get("jobs") if isinstance(d, dict) else None
                if not isinstance(jobs, list):
                    raise ValueError("expected a list of jobs")
                named = next((j.get("company_name") for j in jobs if isinstance(j, dict) and j.get("company_name")), None)
                if not named:
                    info = self._get(f"https://boards-api.greenhouse.io/v1/boards/{q}")
                    named = info.get("name") if isinstance(info, dict) else None
                return Probe("ok", jobs, board_name=one_line(named, 120) or None)
            if kind in ("ashby", "lever"):
                url = (f"https://api.ashbyhq.com/posting-api/job-board/{q}" if kind == "ashby"
                       else f"https://api.lever.co/v0/postings/{q}?mode=json")
                d = self._get(url)
                jobs = d.get("jobs") if kind == "ashby" and isinstance(d, dict) else d
                if not isinstance(jobs, list):
                    raise ValueError("expected a list of postings")
                return Probe("ok", jobs, mentions=self.mentions(jobs, asked) if asked else None)
            if kind == "workable":
                d = self._get(f"https://apply.workable.com/api/v1/widget/accounts/{q}")
                if not isinstance(d, dict) or not isinstance(d.get("jobs"), list):
                    raise ValueError("not a Workable jobs listing")
                return Probe("ok", d["jobs"], board_name=one_line(d.get("name"), 120) or None)
            if kind == "workday":
                _, host, tenant, site = entry
                body = b'{"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""}'
                d = self._get(f"https://{host}/wday/cxs/{urllib.parse.quote(tenant, safe='')}/"
                              f"{urllib.parse.quote(site, safe='')}/jobs", data=body,
                              headers={"Content-Type": "application/json"})
                if not isinstance(d, dict) or "total" not in d:
                    raise ValueError("not a Workday job search")
                return Probe("ok", int(d.get("total") or 0))
            if kind == "eightfold":
                _, host, domain = entry
                d = self._get(f"https://{host}/api/apply/v2/jobs?domain={urllib.parse.quote(domain, safe='')}&start=0&num=1")
                if not isinstance(d, dict) or not isinstance(d.get("positions"), list):
                    raise ValueError("not an Eightfold job search")
                return Probe("ok", int(d.get("count") or 0))
        except urllib.error.HTTPError as e:
            return Probe("missing" if e.code == 404 else "error", reason=why_failed(e))
        except Exception as e:  # noqa: BLE001 - a lookup that fails is reported, never fatal
            return Probe("error", reason=why_failed(e))
        return Probe("error", reason=f"unknown board type {kind}")

    @staticmethod
    def mentions(jobs, asked):
        """How many postings name the company, as a whole word in any capitalization."""
        words = {asked, re.sub(r"(?i)\s+(inc\.?|llc|ai|labs|hq)$", "", asked)}
        rx = re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(w) for w in words if w) + r")(?![A-Za-z0-9])", re.I)
        n = 0
        for j in jobs:
            if isinstance(j, dict):
                text = " ".join(str(j.get(k) or "") for k in ("descriptionPlain", "additionalPlain", "text", "title"))
                n += bool(rx.search(text))
        return n

    def lookup(self, name):
        """(entry to add or None, message) for a company name."""
        found = []
        for slug in slugs(name):
            for kind in LOOKUP_KINDS:
                pr = self.probe(kind, [name, slug], asked=name)
                if pr.status == "ok":
                    found.append((kind, slug, pr))
        if not found:
            return None, (f"{name}: no Greenhouse, Ashby or Lever board found. Open their careers page and pass "
                          "its link with --url.")

        def confirmed(pr):
            return same_company(name, pr.board_name) if pr.board_name else bool(pr.mentions)

        good = [f for f in found if confirmed(f[2]) and (f[2].count or f[2].board_name)]
        if good:
            kind, slug, pr = max(good, key=lambda f: f[2].count)
            if pr.board_name:
                why = f"the board calls itself \"{pr.board_name}\""
            else:
                why = f"{pr.mentions} of {pr.count} postings mention \"{name}\"; the board doesn't state a company name"
            return (kind, [name, slug]), f"{name}: {kind} '{slug}' ({pr.count} open jobs; {why})"
        kind, slug, pr = max(found, key=lambda f: f[2].count)
        if pr.board_name:
            why = f"the board calls itself \"{pr.board_name}\", which doesn't look like the same company"
        elif not pr.count:
            why = "it lists no jobs right now, so it can't be confirmed as theirs"
        else:
            why = f"none of its {pr.count} postings mention \"{name}\""
        return None, (f"{name}: found {kind} '{slug}', but {why}. It was NOT added. If it is theirs, add it with "
                      "--url 'NAME=<link to their jobs page>'.")


# ---------- boards.json ----------
def valid_entry(kind, e):
    return isinstance(e, list) and len(e) == FIELDS[kind] and all(isinstance(x, str) and x.strip() for x in e)


def board_key(kind, e):
    """What makes two entries the same board: the type and the board fields, not the display name."""
    return (kind,) + tuple(urllib.parse.unquote(x).strip().lower() for x in e[1:])


def load_boards(path):
    boards = load_json(path, {})
    if not isinstance(boards, dict):
        raise UserError(f"{path} must be a JSON object such as {{\"greenhouse\": [[\"Company\", \"board-name\"]]}}.")
    for kind in KINDS:
        if not isinstance(boards.get(kind, []), list):
            raise UserError(f"{path}: \"{kind}\" must be a list.")
    return boards


def add(boards, kind, entry):
    """Add an entry unless that board is already listed. True when it was added."""
    lst = boards.setdefault(kind, [])
    key = board_key(kind, entry)
    if any(valid_entry(kind, x) and board_key(kind, x) == key for x in lst):
        return False
    lst.append(list(entry))
    return True


def listed(boards, name):
    key = norm(name)
    for kind in KINDS:
        for e in boards.get(kind) or []:
            if valid_entry(kind, e) and norm(e[0]) == key:
                return f"{kind}: {one_line('/'.join(e[1:]), 200)}"
    return None


def board_text(kind, e):
    """A board's own fields as they are printed: one clean line, whatever a link or a hand-edited file held."""
    return one_line(e[1] if kind in LOOKUP_KINDS else "/".join(e[1:]), 200)


def describe(kind, e):
    return f"{one_line(e[0], 120)}  ({kind}: {board_text(kind, e)})"


def build_parser():
    p = argparse.ArgumentParser(
        prog="find_boards.py", description="Manage boards.json, the list of company job boards scan.py checks.",
        epilog="Name lookups find Greenhouse, Ashby and Lever boards. Use --url for Workable, Workday and Eightfold sites.")
    p.add_argument("names", nargs="*", help="company names to look up, or with --url, items like 'Company=https://...'")
    p.add_argument("--data-dir", metavar="PATH", help="data folder (default: $JOB_SCANNER_DIR, else ~/job-scanner)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--add", action="store_true", help="save the boards that a name lookup confirms")
    mode.add_argument("--url", action="store_true", help="add boards from links: 'Company=https://...'")
    mode.add_argument("--remove", action="store_true", help="stop scanning the named companies")
    mode.add_argument("--list", action="store_true", help="show the boards being scanned")
    p.add_argument("--add-file", metavar="PATH", help="merge another boards file, such as assets/starter_boards_tech.json")
    return p


def main(argv=None, fetch=None, sleep=time.sleep, out=print):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (args.names or args.add_file or args.list):
        parser.print_help()
        return 0
    try:
        return run(args, Finder(fetch, sleep=sleep, out=out), out)
    except UserError as e:
        print(f"find_boards.py: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("find_boards.py: interrupted; boards.json was not changed.", file=sys.stderr)
        return 130
    except OSError as e:  # the data folder can't be written
        print(f"find_boards.py: couldn't save boards.json ({e.strerror or e}); it was left as it was.", file=sys.stderr)
        return 1


def run(args, finder, out):
    if args.names and not args.remove:
        user_agent()  # a bad JOB_SCANNER_CONTACT is one clear error here, not a failed lookup for every name
    path = data_dir(args.data_dir) / "boards.json"
    boards = load_boards(path)
    changed = False
    asked = usable = 0  # companies or links asked for, and how many of them were found (or were already listed)

    if args.list:
        total = 0
        for kind in KINDS:
            for e in boards.get(kind) or []:
                if valid_entry(kind, e):
                    out(describe(kind, e))
                    total += 1
        out(f"{total} board(s) in {path}")
        return 0

    if args.add_file:
        extra = load_json(args.add_file)
        if extra is None:
            raise UserError(f"Couldn't find {args.add_file}. Check the path (the starter list is in the skill's assets/ folder).")
        if not isinstance(extra, dict):
            raise UserError(f"Couldn't use {args.add_file}: it must be a boards file (a JSON object of board lists).")
        added = skipped = 0
        for kind in KINDS:
            entries = extra.get(kind) if isinstance(extra.get(kind), list) else []
            for e in entries:
                if not valid_entry(kind, e):
                    skipped += 1
                elif add(boards, kind, e):
                    added += 1
        out(f"Added {added} board(s) from the file" + (f"; skipped {skipped} malformed entr{'y' if skipped == 1 else 'ies'}" if skipped else "") + ".")
        changed = added > 0

    if args.remove:
        gone = {norm(n) for n in args.names}
        removed = 0
        for kind in KINDS:
            entries = boards.get(kind) or []
            keep = [e for e in entries if not (valid_entry(kind, e) and norm(e[0]) in gone)]
            removed += len(entries) - len(keep)
            if len(keep) != len(entries):
                boards[kind] = keep
        out(f"Removed {removed} board(s)." if removed else "No board with that name. Use --list to see the names.")
        changed = changed or removed > 0
    elif args.url:
        for item in args.names:
            asked += 1
            name, _, url = item.partition("=")
            name, url = one_line(name, 120), url.strip()
            try:
                hit = from_url(name, url) if name and url else None
            except Refused as e:
                out(f"{name}: {e}")
                continue
            except ValueError:  # a link urllib can't take apart
                hit = None
            if not hit:
                out(f"{one_line(item, 200)}: not a Greenhouse, Ashby, Lever, Workable, Workday or Eightfold jobs link "
                    "(write it as 'Company=https://...')")
                continue
            kind, entry = hit
            pr = finder.probe(kind, entry, asked=name)
            if pr.status == "missing":
                out(f"{name}: no {kind} board at that link (HTTP 404), so it was NOT added. Check the link in a browser.")
                continue
            if pr.status == "error":
                out(f"{name}: the {kind} board couldn't be checked ({pr.reason}), so it was NOT added. Try again later.")
                continue
            fresh = add(boards, kind, entry)
            usable += 1
            named = f"; the board calls itself \"{pr.board_name}\"" if pr.board_name else ""
            out(f"{name}: {kind} {one_line('/'.join(entry[1:]), 200)} ({pr.count} open jobs{named})"
                + ("" if fresh else " (already listed)"))
            changed = changed or fresh
    elif args.names:
        found = []
        for name in args.names:
            name = one_line(name, 120)
            if not name:
                continue
            asked += 1
            already = listed(boards, name)
            if already:
                out(f"{name}: already on the list ({already})")
                usable += 1
                continue
            hit, message = finder.lookup(name)
            out(message)
            if hit:
                found.append(hit)
                usable += 1
        if args.add:
            for kind, entry in found:
                changed = add(boards, kind, entry) or changed
        elif found:
            out("Nothing was saved. Add --add to save the boards confirmed above.")

    if changed:
        write_json(path, boards)
        out(f"Saved. {sum(len(boards.get(k) or []) for k in KINDS)} board(s) in {path}")
    return 1 if asked and not usable else 0


if __name__ == "__main__":
    sys.exit(main())
