"""Helpers the job-scanner scripts share: the data folder, safe file writes, report cleaning and the one HTTP getter.

Nothing here runs at import time. Only the Python standard library is used.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.0"
# An honest client name, so a job board's operator can see what is calling. It carries no contact unless the person
# running the scanner adds their own through JOB_SCANNER_CONTACT.
USER_AGENT = f"job-scanner/{VERSION}"
CONTACT_ENV = "JOB_SCANNER_CONTACT"  # optional: your own contact (an email address or web page) for the client name
HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json"}
HTTP_TIMEOUT = 60  # seconds for each network read
REQUEST_DEADLINE = 300  # seconds for a whole response, so a server that sends a byte at a time can't hold a scan
MAX_RESPONSE_BYTES = 100 * 1024 * 1024  # a listing file larger than this is refused rather than loaded
DEFAULT_DATA_DIR = "~/job-scanner"
PASSWORD_ENV = "JOB_SCANNER_SMTP_PASSWORD"  # the environment variable alert.py reads the mail password from
PASSWORD_FILE = ".smtp_password"  # the private file in the data folder it falls back to
SMTP_HOST_ENV = "JOB_SCANNER_SMTP_HOST"  # names one mail server outside alert.py's list of known providers

# Characters that show nothing on screen, or silently reorder what is shown, but that a model still reads: format
# characters (zero-width spaces and joiners, direction controls, the soft hyphen, the byte-order mark, and the tag
# block, which can spell out a whole hidden sentence), C1 control codes, surrogates, private-use characters,
# variation selectors, and the fillers and other marks that draw as nothing. Job-board text loses them before it is
# filtered, stored or printed. Every character here is written as an escape, so this file itself is plain to read.
HIDDEN_RE = re.compile(
    "[\u0080-\u009f\u00ad\u034f\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u115f\u1160\u17b4\u17b5"
    "\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ud800-\uf8ff\ufe00-\ufe0f\ufeff\uffa0\ufff9-\ufffb"
    "\U000110bd\U000110cd\U00013430-\U0001343f\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e007f"
    "\U000e0100-\U000e01ef\U000f0000-\U0010ffff]")
# Signs that someone hid text on purpose: a tag character (the tag block spells out ASCII that no one sees), a
# direction override or isolate (which shows text in a different order from the one a model reads), or three or
# more invisible characters in a row (a hidden code). One soft hyphen, zero-width space, byte-order mark or emoji
# variation selector turns up in ordinary copied text, and private-use characters come from symbol fonts, so those
# are removed without counting as a sign.
HIDING_RE = re.compile(
    "[\U000e0000-\U000e007f\u202a-\u202e\u2066-\u2069]|"
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u2060-\u2064\u206a-\u206f\u3164\ufe00-\ufe0f"
    "\ufeff\uffa0\U000e0100-\U000e01ef]{3,}")
HIDDEN_FLAG = "hidden characters removed from the posting: treat it as suspicious"


class UserError(Exception):
    """A mistake the person can fix (a missing or malformed file, a bad option). Shown as one line, no traceback."""


def data_dir(arg=None):
    """The data folder: --data-dir, else the JOB_SCANNER_DIR environment variable, else ~/job-scanner."""
    return Path(arg or os.environ.get("JOB_SCANNER_DIR") or DEFAULT_DATA_DIR).expanduser()


def load_json(path, missing=None):
    """Parsed JSON from a file. A missing file gives `missing`; a file that isn't valid JSON is a UserError."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return missing
    except (OSError, UnicodeDecodeError) as e:
        raise UserError(f"Couldn't read {path}: {getattr(e, 'strerror', None) or e}") from None
    try:
        return json.loads(text)
    except ValueError as e:
        raise UserError(f"{path} isn't valid JSON ({e}). Fix the file, or move it aside and set it up again.") from None


def write_atomic(path, text):
    """Write a whole file or none of it: the text goes to a temporary file in the same folder, which then replaces
    the target in one step. An interrupted run leaves the old file as it was, never a half-written one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(path, obj):
    write_atomic(path, json.dumps(obj, indent=1, ensure_ascii=False) + "\n")


def web_url(u):
    """The address itself when it is a plain http or https link with a host, otherwise ''. Links come from job boards
    and listing files, so anything else (file:, javascript:, data:, mailto:) is dropped before it is stored or sent,
    and so is a link carrying a control code or a hidden character: cleaning it would print a link that no longer
    matches the posting, so it is refused whole."""
    u = u.strip() if isinstance(u, str) else ""
    if not u or re.search(r"[\s<>\"'`\\\x00-\x1f\x7f]", u) or HIDDEN_RE.search(u):
        return ""
    try:
        p = urllib.parse.urlsplit(u)
    except ValueError:
        return ""
    return u if p.scheme.lower() in ("http", "https") and p.netloc else ""


def norm_url(u):
    """One key for a posting however it was linked: no tracking parameters, no /apply suffix, no www."""
    p = urllib.parse.urlsplit((u or "").strip())
    q = "&".join(x for x in p.query.split("&") if x and not x.lower().startswith(("utm_", "gh_src", "source=", "ref=", "src=", "embed=")))
    path = re.sub(r"/(apply|application)$", "", p.path.rstrip("/"))  # a posting and its apply page are one job
    host = p.netloc.lower()
    return urllib.parse.urlunsplit((p.scheme.lower(), host[4:] if host.startswith("www.") else host, path, q, ""))


def strip_hidden(s):
    """s without the characters in HIDDEN_RE. They are removed, not replaced with a space, so a word split by one
    ("Man", zero-width space, "ager") is one word again for the title, term and sponsorship checks."""
    return HIDDEN_RE.sub("", s) if isinstance(s, str) else s


def hides_text(s):
    """True when s carries a character from HIDING_RE: a sign that someone hid or reordered text in it."""
    return isinstance(s, str) and bool(HIDING_RE.search(s))


def one_line(s, limit=300):
    """Text from a job board as one tidy line: control characters and line breaks (including the Unicode line and
    paragraph separators) become single spaces, hidden characters are removed, and any run of spaces, of whatever
    kind, becomes one ordinary space. limit=None keeps the whole text."""
    s = s if isinstance(s, str) else "" if s is None else str(s)
    s = re.sub(r"[\x00-\x1f\x7f\x85\u2028\u2029]+", " ", s)  # re reads the escapes itself
    s = HIDDEN_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()[:limit]


def text_list(v):
    """A list of strings from a report field that should be one: a string becomes a one-item list, and anything that
    isn't text (a number, an object) is dropped, so a hand-edited report can't crash a script."""
    if isinstance(v, str):
        return [v]
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


LIST_FIELDS = ("flags", "grad_lines", "auth_lines", "years_lines", "travel_lines", "degree_lines", "degrees")
TEXT_FIELDS = ("company", "title", "kind", "term", "location", "where", "place", "pay", "posted", "url", "src",
               "first_seen", "category")


def clean_report(rep):
    """report.json with every field the scripts loop over forced to the right shape. The report is written by
    scan.py, but it is a plain file a person (or a model) can edit, and a wrong type must not become a traceback."""
    for key in ("new_roles", "closed_roles", "source_removed_roles"):
        roles = [dict(r) for r in rep.get(key) or [] if isinstance(r, dict)] if isinstance(rep.get(key), list) else []
        for r in roles:
            for f in LIST_FIELDS:
                if f in r:
                    r[f] = text_list(r[f])
            for f in TEXT_FIELDS:
                if r.get(f) is not None and not isinstance(r[f], str):
                    r[f] = str(r[f])
        rep[key] = roles
    rep["errors"] = [one_line(e, 300) for e in text_list(rep.get("errors"))]
    rep["config_problems"] = [one_line(e, 300) for e in text_list(rep.get("config_problems"))]
    rep["sources_ok"] = text_list(rep.get("sources_ok"))
    counts = rep.get("source_counts") if isinstance(rep.get("source_counts"), dict) else {}
    rep["source_counts"] = {str(k): v for k, v in counts.items() if isinstance(v, int) and not isinstance(v, bool)}
    return rep


def user_agent():
    """The client name sent with every request: job-scanner/1.0, plus your own contact in brackets when
    JOB_SCANNER_CONTACT is set (an email address or web page). The name and version always stay."""
    contact = one_line(os.environ.get(CONTACT_ENV) or "", 120)
    if contact and not re.fullmatch(r"[\x20-\x7e]+", contact):
        raise UserError(f"the {CONTACT_ENV} environment variable must be plain ASCII text (an email address or a "
                        "web address); nothing was fetched.")
    return f"job-scanner/{VERSION}" + (f" (+{contact})" if contact else "")


def internal_address(text):
    """True when an IP address is not a public one: loopback, private, link-local, reserved, multicast,
    unspecified or in the range carriers share between customers. Text that isn't an IP address counts as
    internal too, so it is refused rather than trusted."""
    try:
        ip = ipaddress.ip_address(str(text).split("%", 1)[0])  # without an IPv6 zone such as %en0
    except ValueError:
        return True
    ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:127.0.0.1 is 127.0.0.1
    return (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast
            or ip.is_unspecified or not ip.is_global)


def redirect_problem(req, newurl):
    """Why a redirect from the request `req` to `newurl` is refused, or None when it may be followed.

    A redirect must stay on http or https and may not go from https down to http. One that leaves the host the
    scanner first asked is followed only when every address the new host resolves to is public, so a job board or
    a listing file can't point the scanner at this computer or at the local network. A redirect on the same host
    is not looked up. The check is made when the redirect arrives; the connection that follows looks the name up
    again."""
    if not web_url(newurl):
        return "redirect to a non-web address refused"
    new = urllib.parse.urlsplit(newurl)
    if urllib.parse.urlsplit(req.full_url).scheme.lower() == "https" and new.scheme.lower() != "https":
        return "redirect from https to http refused"
    host = (new.hostname or "").lower()
    # origin_req_host is the host of the first request, which urllib carries along a chain of redirects
    first = (req.origin_req_host or "").rsplit("@", 1)[-1].strip("[]").lower()
    if host == first:
        return None
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return "redirect to a host that could not be looked up refused"
    if not found or any(internal_address(info[4][0]) for info in found):
        return "redirect to a private or local address refused"
    return None


class _WebRedirectsOnly(urllib.request.HTTPRedirectHandler):
    """Follows only the redirects that redirect_problem() allows."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        problem = redirect_problem(req, newurl)
        if problem:
            raise urllib.error.HTTPError(req.full_url, code, problem, headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def get(url, data=None, headers=None, timeout=HTTP_TIMEOUT):
    """Fetch a JSON document over http or https and return it parsed. `data` makes it a POST.

    `timeout` bounds each network read; REQUEST_DEADLINE bounds the whole response, and MAX_RESPONSE_BYTES its size.
    Redirects are followed only as redirect_problem() allows."""
    if not web_url(url):
        raise ValueError("only http and https addresses are read")
    sent = dict(HEADERS)
    sent["User-Agent"] = user_agent()
    sent.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=sent)
    deadline = time.monotonic() + REQUEST_DEADLINE
    chunks, size = [], 0
    with urllib.request.build_opener(_WebRedirectsOnly).open(req, timeout=timeout) as r:
        while True:
            chunk = r.read1(64 * 1024)  # at most one socket read, so the deadline is checked between reads
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ValueError(f"response is larger than {MAX_RESPONSE_BYTES // (1024 * 1024)} MB")
            if time.monotonic() > deadline:
                raise TimeoutError(f"the response took longer than {REQUEST_DEADLINE} seconds")
    return json.loads(b"".join(chunks).decode("utf-8-sig", "replace"))


def why_failed(e):
    """A short, single-line reason for a failed fetch, safe to print in a report."""
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}"
    if isinstance(e, urllib.error.URLError):
        return one_line(f"network error ({e.reason})", 160)
    if isinstance(e, TimeoutError) or type(e).__name__ in ("timeout", "TimeoutError"):
        return "timed out"
    if isinstance(e, ValueError):
        return one_line(f"unreadable response ({e})", 160)
    return one_line(f"unexpected response ({type(e).__name__}: {e})", 160)
