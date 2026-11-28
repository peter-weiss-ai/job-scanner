"""Shared test helpers: where the scripts are, the saved payloads, and a stand-in for the network.

No test touches the network: every fetch goes to FakeWeb, which serves the synthetic payloads in the
fixture_*.json files next to this one and fails loudly on any address it doesn't know. All companies, people and
links in the fixtures are fictional.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import io
import json
import shutil
import sys
import tempfile
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "job-scanner" / "scripts"
FIXTURES = Path(__file__).resolve().parent  # tests/fixture_<name>
EXAMPLES = ROOT / "examples"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import scan  # noqa: E402  (the scripts folder is put on the path just above)


def fixture(name):
    return json.loads((FIXTURES / f"fixture_{name}").read_text(encoding="utf-8"))


def http_error(url, code):
    return urllib.error.HTTPError(url, code, "test error", {}, io.BytesIO(b""))


class FakeWeb:
    """Serves payloads by address prefix (the longest matching prefix wins). A value can be a payload, an exception
    to raise, or a function of (url, data) returning a payload. Every call is recorded."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []
        self.unknown = []

    def __call__(self, url, data=None, headers=None, timeout=None):
        self.calls.append((url, data, dict(headers or {})))
        hits = [p for p in self.routes if url.startswith(p)]
        if not hits:
            self.unknown.append(url)
            raise urllib.error.URLError(f"no fixture for {url}")
        value = self.routes[max(hits, key=len)]
        if isinstance(value, BaseException):
            raise value
        if callable(value):
            return copy.deepcopy(value(url, data))
        return copy.deepcopy(value)


class TempDir:
    """A throwaway data folder."""

    def __enter__(self):
        self.path = Path(tempfile.mkdtemp(prefix="job-scanner-test-"))
        return self.path

    def __exit__(self, *exc):
        shutil.rmtree(self.path, ignore_errors=True)
        return False


def write(path, obj):
    Path(path).write_text(json.dumps(obj, indent=1) + "\n", encoding="utf-8")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


@contextlib.contextmanager
def captured():
    """Collects what a script prints to stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


# ---------- the synthetic sample: seven fictional companies, two scans a week apart ----------
GH = "https://boards-api.greenhouse.io/v1/boards/"
ASHBY = "https://api.ashbyhq.com/posting-api/job-board/"
LEVER = "https://api.lever.co/v0/postings/"
WD_HOST = "tidewaterbank.wd5.myworkdayjobs.example"
WD_BASE = f"https://{WD_HOST}/wday/cxs/tidewaterbank/TidewaterCareers"
EF_HOST = "careers.harborrobotics.example"

SAMPLE_BOARDS = {
    "greenhouse": [["Northwind Labs", "northwindlabs"], ["Parcelry", "parcelry"]],
    "ashby": [["Lumen Health", "lumenhealth"], ["Staylist", "staylist"]],
    "lever": [["Quill Analytics", "quillanalytics"]],
    "workday": [["Tidewater Bank", WD_HOST, "tidewaterbank", "TidewaterCareers"]],
    "eightfold": [["Harbor Robotics", EF_HOST, "harborrobotics.example"]],
}
RUN_1 = dt.datetime(2027, 2, 1, 13, 30, 0)
RUN_2 = dt.datetime(2027, 2, 8, 13, 30, 0)

PARCELRY = {"jobs": [{"id": 4300001, "title": "Product Analyst", "location": {"name": "Remote (US)"}, "offices": [],
                      "absolute_url": "https://careers.parcelry.example/jobs/4300001",
                      "first_published": "2027-01-12T09:00:00+00:00", "content": ""}]}
STAYLIST = {"apiVersion": "1", "jobs": [
    {"id": "00000000-0000-4000-8000-000000000301", "title": "Senior Software Engineer", "location": "Pittsburgh, PA",
     "secondaryLocations": [], "workplaceType": "OnSite", "employmentType": "FullTime", "isListed": True,
     "jobUrl": "https://jobs.staylist.example/00000000-0000-4000-8000-000000000301",
     "publishedAt": "2027-01-28T15:00:00.000+00:00", "descriptionPlain": "Staylist is a fictional company.",
     "compensation": {}}]}
GONE_GREENHOUSE = {"id": 4100009, "title": "Product Analyst, Payments", "location": {"name": "Pittsburgh, PA"}, "offices": [],
                   "absolute_url": "https://careers.northwindlabs.example/jobs/4100009",
                   "first_published": "2027-01-15T09:00:00+00:00", "company_name": "Northwind Labs", "content": ""}
GONE_LEVER = {"id": "00000000-0000-4000-8000-000000000203", "text": "Lead Data Analyst",
              "categories": {"location": "Remote", "allLocations": ["Remote"], "commitment": "Full-time"},
              "workplaceType": "remote", "hostedUrl": "https://jobs.quillanalytics.example/00000000-0000-4000-8000-000000000203",
              "createdAt": 1800835200000, "descriptionPlain": "Quill Analytics is a fictional company.", "lists": [],
              "additionalPlain": ""}


def workday_posting(url, data):
    return fixture("workday_postings.json")[url.split("/TidewaterCareers", 1)[1]]


def eightfold_job(url, data):
    return fixture("eightfold_jobs.json")[url.split("/api/apply/v2/jobs/", 1)[1].split("?", 1)[0]]


def sample_web(run):
    """The fake network for scan 1 (a week earlier) or scan 2 (the one shown in examples/)."""
    gh, ashby, lever, wd = fixture("greenhouse.json"), fixture("ashby.json"), fixture("lever.json"), fixture("workday_search.json")
    parcelry = PARCELRY
    if run == 1:
        gh["jobs"] = [j for j in gh["jobs"] if j["id"] != 4100002] + [GONE_GREENHOUSE]
        ashby["jobs"] = [j for j in ashby["jobs"] if j["title"] not in ("Product Analyst II", "Clinical Data Analyst")]
        lever = [j for j in lever if j["text"] != "Product Analyst, Client Insights"] + [GONE_LEVER]
        wd["jobPostings"] = [p for p in wd["jobPostings"] if not p["externalPath"].endswith("_R1001")]
    else:
        parcelry = http_error(GH + "parcelry/jobs?content=true", 503)
    return FakeWeb({
        GH + "northwindlabs/jobs": gh,
        GH + "parcelry/jobs": parcelry,
        ASHBY + "lumenhealth": ashby,
        ASHBY + "staylist": STAYLIST,
        LEVER + "quillanalytics": lever,
        WD_BASE + "/jobs": wd,
        WD_BASE + "/job/": workday_posting,
        f"https://{EF_HOST}/api/apply/v2/jobs?": fixture("eightfold_search.json"),
        f"https://{EF_HOST}/api/apply/v2/jobs/": eightfold_job,
    })


def sample_profile():
    return read(EXAMPLES / "profile.sample.json")


def sample_scans():
    """Scan 1 records what is open (baseline); scan 2, a week later, is the report in examples/.
    Returns (report, markdown lines, state) for scan 2."""
    settings = scan.Settings(sample_profile())
    _, _, state = scan.scan(settings, SAMPLE_BOARDS, {"roles": {}}, RUN_1, baseline=True, fetch=sample_web(1))
    return scan.scan(settings, SAMPLE_BOARDS, state, RUN_2, fetch=sample_web(2))
