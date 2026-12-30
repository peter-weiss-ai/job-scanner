"""Each source reader against its saved payload, with the HTTP getter replaced by a stand-in. The getter itself is
tested against a small server on this computer's loopback address (127.0.0.1); nothing goes out to the internet."""
from __future__ import annotations

import http.server
import json
import os
import socket
import threading
import time
import unittest
import urllib.error
from unittest import mock

import helpers
import scan
import shared
from helpers import ASHBY, EF_HOST, GH, LEVER, WD_BASE, WD_HOST, FakeWeb, fixture


def full_time(**over):
    s = {"job_type": "full_time", "title_keywords": ["product analyst", "data analyst"],
         "exclude_title_words": ["manager"], "search_terms": ["product analyst", "data analyst"],
         "locations": {"places": ["Pittsburgh"], "remote_us": True}}
    s.update(over)
    return scan.Scanner(scan.Settings(s), fetch=helpers.sample_web(2))


def by_title(roles):
    return {r["title"]: r for r in roles}


class Greenhouse(unittest.TestCase):
    def test_reads_matching_postings(self):
        web = FakeWeb({GH + "northwindlabs/jobs": fixture("greenhouse.json")})
        roles = by_title(scan.Scanner(full_time().s, fetch=web).greenhouse("Northwind Labs", "northwindlabs"))
        self.assertEqual(set(roles), {"Product Analyst", "Senior Product Analyst"},
                         "Seattle is not wanted, London is abroad, 'manager' is excluded, Database isn't 'data analyst'")
        pa = roles["Product Analyst"]
        self.assertEqual((pa["where"], pa["place"], pa["kind"]), ("local", "Pittsburgh", "full_time"))
        self.assertEqual(pa["pay"], "$115–135k")
        self.assertEqual(pa["posted"], "2027-01-20")
        self.assertEqual(pa["location"], "Pittsburgh, PA | Pittsburgh")
        self.assertIn("3+ years of experience in product analytics", pa["text"])
        self.assertNotIn("<li>", pa["text"], "escaped HTML is turned into plain text")
        self.assertEqual(roles["Senior Product Analyst"]["where"], "remote")
        self.assertEqual(web.calls[0][0], GH + "northwindlabs/jobs?content=true")

    def test_board_name_is_encoded_in_the_address(self):
        web = FakeWeb({GH: {"jobs": []}})
        scan.Scanner(full_time().s, fetch=web).greenhouse("Odd", "odd name/../x")
        self.assertEqual(web.calls[0][0], GH + "odd%20name%2F..%2Fx/jobs?content=true")


class Ashby(unittest.TestCase):
    def test_reads_matching_postings(self):
        web = FakeWeb({ASHBY + "lumenhealth": fixture("ashby.json")})
        roles = by_title(scan.Scanner(full_time().s, fetch=web).ashby("Lumen Health", "lumenhealth"))
        self.assertEqual(set(roles), {"Product Analyst II", "Clinical Data Analyst"},
                         "Boston is not wanted and an unlisted posting is skipped")
        pa = roles["Product Analyst II"]
        self.assertEqual(pa["where"], "remote")
        self.assertEqual(pa["location"], "Remote", "the workplace tag isn't repeated when the place already says it")
        self.assertEqual(pa["pay"], "$95–105k")
        self.assertEqual(pa["posted"], "2027-02-02")
        self.assertIn("Master's degree", roles["Clinical Data Analyst"]["text"])
        self.assertTrue(web.calls[0][0].endswith("?includeCompensation=true"))

    def test_workplace_tag_is_shown_but_not_matched(self):
        payload = {"jobs": [dict(fixture("ashby.json")["jobs"][2], title="Product Analyst")]}
        s = scan.Scanner(scan.Settings({"title_keywords": ["product analyst"],
                                        "locations": {"places": ["Boston"], "remote_us": False}}),
                         fetch=FakeWeb({ASHBY: payload}))
        (r,) = s.ashby("Lumen Health", "lumenhealth")
        self.assertEqual(r["location"], "Boston, MA [Hybrid]")
        self.assertEqual(r["where"], "local")


class Lever(unittest.TestCase):
    def test_reads_matching_postings(self):
        web = FakeWeb({LEVER + "quillanalytics": fixture("lever.json")})
        roles = by_title(scan.Scanner(full_time().s, fetch=web).lever("Quill Analytics", "quillanalytics"))
        self.assertEqual(set(roles), {"Product Analyst, Client Insights"}, "a contract role is left out")
        r = roles["Product Analyst, Client Insights"]
        self.assertEqual((r["where"], r["pay"], r["posted"]), ("local", "$105–125k", "2027-02-04"))
        self.assertIn("Travel up to 20%", r["text"])

    def test_a_board_that_is_not_a_list_is_an_error(self):
        s = scan.Scanner(full_time().s, fetch=FakeWeb({LEVER: {"ok": False, "error": "Document not found"}}))
        src, roles, err = s.run_source(("lever", ["Quill Analytics", "quillanalytics"]))
        self.assertEqual((src, roles), ("lever:quillanalytics", []))
        self.assertIn("expected a list", err)


WORKABLE = "https://apply.workable.com/api/v1/widget/accounts/"


class Workable(unittest.TestCase):
    def test_reads_matching_postings_in_one_request(self):
        web = FakeWeb({WORKABLE + "kestrelmaps": fixture("workable.json")})
        roles = by_title(scan.Scanner(full_time().s, fetch=web).workable("Kestrel Maps", "kestrelmaps"))
        self.assertEqual(set(roles), {"Product Analyst", "Data Analyst"}, "the contract role and London are left out")
        pa = roles["Product Analyst"]
        self.assertEqual((pa["where"], pa["place"], pa["kind"]), ("local", "Pittsburgh", "full_time"))
        self.assertEqual((pa["pay"], pa["posted"]), ("$110–130k", "2027-01-25"))
        self.assertEqual(pa["url"], "https://apply.workable.com/kestrelmaps/j/A1B2C3D4E5/")
        self.assertIn("3+ years of experience in product analytics", pa["text"])
        da = roles["Data Analyst"]
        self.assertEqual(da["where"], "remote", "telecommuting given as the text \"True\" still counts")
        self.assertEqual(da["location"], "United States [Remote]")
        self.assertEqual(web.calls, [(WORKABLE + "kestrelmaps?details=true", None, {})])

    def test_a_listing_without_jobs_is_an_error(self):
        s = scan.Scanner(full_time().s, fetch=FakeWeb({WORKABLE: {"error": "Not found"}}))
        src, roles, err = s.run_source(("workable", ["Kestrel Maps", "kestrelmaps"]))
        self.assertEqual((src, roles), ("workable:kestrelmaps", []))
        self.assertIn("expected a list of jobs", err)

    def test_board_name_is_encoded_and_an_odd_shortcode_keeps_the_given_link(self):
        job = dict(fixture("workable.json")["jobs"][0], shortcode="../x")
        web = FakeWeb({WORKABLE: {"jobs": [job]}})
        (r,) = scan.Scanner(full_time().s, fetch=web).workable("Kestrel Maps", "kestrel maps/..")
        self.assertEqual(web.calls[0][0], WORKABLE + "kestrel%20maps%2F..?details=true")
        self.assertEqual(r["url"], "https://apply.workable.com/j/A1B2C3D4E5")


class Workday(unittest.TestCase):
    def test_searches_then_opens_matching_postings(self):
        s = full_time()
        roles = by_title(s.workday("Tidewater Bank", WD_HOST, "tidewaterbank", "TidewaterCareers"))
        self.assertEqual(set(roles), {"Product Analyst, Digital Banking", "Data Analyst"})
        r = roles["Product Analyst, Digital Banking"]
        self.assertEqual((r["where"], r["posted"]), ("local", "2027-02-03"))
        self.assertTrue(r["url"].startswith(f"https://{WD_HOST}/TidewaterCareers/job/"))
        self.assertIn("unable to sponsor", r["text"])
        self.assertEqual(roles["Data Analyst"]["where"], "remote")
        posts = [c for c in s.fetch.calls if c[1] is not None]
        self.assertEqual(len(posts), 2, "one search for each search term")
        self.assertIn(b'"limit": 20', posts[0][1])
        opened = [c[0] for c in s.fetch.calls if "/job/" in c[0]]
        self.assertEqual(len(opened), 2, "each posting is opened once, and a title that can't match isn't opened")

    def test_bad_host_is_refused(self):
        s = full_time()
        src, roles, err = s.run_source(("workday", ["Tidewater Bank", "evil.example/path?", "t", "s"]))
        self.assertEqual(roles, [])
        self.assertIn("not a host name", err)
        self.assertEqual(s.fetch.calls, [])

    def test_a_board_that_takes_too_long_fails_as_a_whole(self):
        ticks = iter(range(0, 10 ** 6, 200))  # each look at the clock is 200 seconds later
        s = scan.Scanner(full_time().s, fetch=helpers.sample_web(2), clock=lambda: next(ticks))
        src, roles, err = s.run_source(("workday", ["Tidewater Bank", WD_HOST, "tidewaterbank", "TidewaterCareers"]))
        self.assertEqual(roles, [], "a board cut off part way would look like closed jobs, so none are kept")
        self.assertEqual(err, "workday:tidewaterbank/TidewaterCareers: timed out")

    def board(self, posting):
        """run_source for the sample Workday board, with each posting fetched through `posting`."""
        web = FakeWeb({WD_BASE + "/jobs": fixture("workday_search.json"), WD_BASE + "/job/": posting})
        sc = scan.Scanner(full_time().s, fetch=web)
        return sc.run_source(("workday", ["Tidewater Bank", WD_HOST, "tidewaterbank", "TidewaterCareers"])), web

    def test_one_posting_that_fails_does_not_sink_the_board(self):
        def flaky(url, data):
            if url.endswith("_R1002"):
                raise helpers.http_error(url, 500)
            return helpers.workday_posting(url, data)
        (src, roles, err), _ = self.board(flaky)
        self.assertEqual([r["title"] for r in roles], ["Product Analyst, Digital Banking"], "the posting that opened is kept")
        self.assertEqual(err, "workday:tidewaterbank/TidewaterCareers: 1 posting(s) couldn't be opened (HTTP 500); "
                              "nothing from this board was closed")

    def test_a_posting_that_is_gone_is_skipped_quietly(self):
        def gone(url, data):
            if url.endswith("_R1002"):
                raise helpers.http_error(url, 404)
            return helpers.workday_posting(url, data)
        (src, roles, err), _ = self.board(gone)
        self.assertEqual(([r["title"] for r in roles], err), (["Product Analyst, Digital Banking"], None))

    def test_a_board_that_refuses_stops_at_once(self):
        for code in scan.REFUSED:
            def refused(url, data):
                raise helpers.http_error(url, code)
            (src, roles, err), web = self.board(refused)
            self.assertEqual((roles, err), ([], f"workday:tidewaterbank/TidewaterCareers: HTTP {code}"), code)
            opened = [c[0] for c in web.calls if "/job/" in c[0]]
            self.assertEqual(len(opened), 1, "no request follows a refusal")

    def test_requests_to_one_board_are_spaced(self):
        slept = []
        web = helpers.sample_web(2)
        sc = scan.Scanner(full_time().s, fetch=web, sleep=slept.append, pause=0.5)
        sc.workday("Tidewater Bank", WD_HOST, "tidewaterbank", "TidewaterCareers")
        self.assertEqual(slept, [0.5] * (len(web.calls) - 1), "a pause before every request but the first")
        slept.clear()
        sc.greenhouse("Northwind Labs", "northwindlabs")
        self.assertEqual(slept, [], "a board read in one request needs no pause")

    def test_the_pause_is_on_for_the_real_network_only(self):
        settings = full_time().s
        real, fake = scan.Scanner(settings), scan.Scanner(settings, fetch=FakeWeb({}))
        self.assertEqual((real.workday_pause, real.eightfold_pause, real.waits),
                         (scan.WORKDAY_PAUSE, scan.EIGHTFOLD_PAUSE, scan.RATE_LIMIT_WAITS))
        self.assertEqual((fake.workday_pause, fake.eightfold_pause, fake.waits), (0, 0, ()))
        self.assertGreaterEqual(scan.WORKDAY_PAUSE, 2)
        self.assertGreaterEqual(scan.EIGHTFOLD_PAUSE, 0.5)


class RateLimits(unittest.TestCase):
    """Boards on one Workday server group are read in turn, and share what a "too many requests" answer costs."""
    BOARD = ["Tidewater Bank", WD_HOST, "tidewaterbank", "TidewaterCareers"]
    NEIGHBOR = ["Fabrikam", "fabrikam.wd5.myworkdayjobs.example", "fabrikam", "Careers"]  # wd5, like Tidewater
    ELSEWHERE = ["Contoso", "contoso.wd1.myworkdayjobs.example", "contoso", "Careers"]

    def scanner(self, refusals, waits=(45, 90)):
        """A scanner whose network answers 429 to the first `refusals` requests on wd5, and its record of sleeps."""
        left, slept = [refusals], []

        def limited(answer):
            def reply(url, data):
                if left[0]:
                    left[0] -= 1
                    raise helpers.http_error(url, 429)
                return answer(url, data) if callable(answer) else answer
            return reply
        web = FakeWeb({WD_BASE + "/jobs": limited(fixture("workday_search.json")),
                       WD_BASE + "/job/": limited(helpers.workday_posting),
                       f"https://{self.NEIGHBOR[1]}/": limited({"jobPostings": []}),
                       f"https://{self.ELSEWHERE[1]}/": {"jobPostings": []}})
        return scan.Scanner(full_time().s, fetch=web, sleep=slept.append, waits=waits), web, slept

    def test_waits_and_asks_again(self):
        sc, web, slept = self.scanner(2)
        src, roles, err = sc.run_source(("workday", self.BOARD))
        self.assertEqual((len(roles), err), (2, None), "the board loads whole once the group answers again")
        self.assertEqual(slept, [45, 90])

    def test_a_group_that_keeps_refusing_is_left_alone(self):
        sc, web, slept = self.scanner(99)
        self.assertEqual(sc.run_source(("workday", self.BOARD))[1:], ([], "workday:tidewaterbank/TidewaterCareers: HTTP 429"))
        self.assertEqual((slept, len(web.calls)), ([45, 90], 3))
        self.assertEqual(sc.run_source(("workday", self.NEIGHBOR))[1:], ([], "workday:fabrikam/Careers: HTTP 429"))
        self.assertEqual((slept, len(web.calls)), ([45, 90], 3), "its neighbor fails without another request or wait")
        self.assertIsNone(sc.run_source(("workday", self.ELSEWHERE))[2], "another group is still read")

    def test_a_refusal_other_than_429_is_not_shared_or_retried(self):
        sc, web, slept = self.scanner(0)
        web.routes[WD_BASE + "/jobs"] = helpers.http_error(WD_BASE, 403)
        self.assertEqual(sc.run_source(("workday", self.BOARD))[2], "workday:tidewaterbank/TidewaterCareers: HTTP 403")
        self.assertEqual((slept, len(web.calls)), ([], 1))
        self.assertIsNone(sc.run_source(("workday", self.NEIGHBOR))[2])

    def test_the_pause_carries_over_to_the_next_board_of_the_group(self):
        sc, web, slept = self.scanner(0)
        sc.workday_pause = 2
        sc.workday(*self.NEIGHBOR)
        first = len(web.calls)
        self.assertEqual(slept, [2] * (first - 1))
        sc.workday(*self.BOARD)
        self.assertEqual(slept, [2] * (len(web.calls) - 1), "only the group's very first request has no pause")
        slept.clear()
        sc.workday(*self.ELSEWHERE)
        self.assertEqual(len(slept), 1, "another group starts afresh: two searches, one pause")

    def test_boards_of_one_group_are_read_one_at_a_time(self):
        guard, reading, overlaps = threading.Lock(), {}, []
        both = threading.Barrier(2)  # met only if one board from each group is being read at the same moment

        def fetch(url, data=None, headers=None, timeout=None):
            group = url.split("/")[2].split(".", 1)[1]
            with guard:
                reading[group] = reading.get(group, 0) + 1
                if reading[group] > 1:
                    overlaps.append(group)
            if "tidewater" in url or "contoso" in url:
                met.append(both.wait(timeout=10))
            time.sleep(0.005)
            with guard:
                reading[group] -= 1
            return {"jobPostings": []}
        met = []
        sc = scan.Scanner(full_time().s, fetch=fetch)
        boards = [self.BOARD, self.ELSEWHERE, self.NEIGHBOR]
        threads = [threading.Thread(target=sc.workday, args=b) for b in boards]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(overlaps, [])
        self.assertEqual(len(met), 4, "different groups are read side by side")

    def test_waiting_for_a_turn_does_not_use_up_a_boards_time(self):
        now = [0.0]
        sc = scan.Scanner(full_time().s, fetch=lambda *a, **k: {"jobPostings": []}, clock=lambda: now[0])
        with sc.turn("wd5.myworkdayjobs.example", 0):
            t = threading.Thread(target=lambda: got.append(sc.run_source(("workday", self.BOARD))))
            got = []
            t.start()
            time.sleep(0.05)
            now[0] = scan.SOURCE_DEADLINE * 2.0
        t.join(20)
        self.assertEqual(got[0][1:], ([], None))


class Eightfold(unittest.TestCase):
    def test_searches_pages_and_reads_descriptions(self):
        s = full_time()
        roles = s.eightfold("Harbor Robotics", EF_HOST, "harborrobotics.example")
        self.assertEqual([r["title"] for r in roles], ["Product Analyst, Fleet Data"], "Monterrey is abroad")
        r = roles[0]
        self.assertEqual((r["where"], r["posted"], r["url"]), ("local", "2027-01-12", f"https://{EF_HOST}/careers/job/501"))
        self.assertIn("2+ years", r["text"])
        searches = [c[0] for c in s.fetch.calls if "/jobs?" in c[0]]
        self.assertEqual(len(searches), 2, "one short page per search term, then it stops")
        self.assertIn("num=10", searches[0])

    def test_a_refused_description_stops_the_board(self):
        web = FakeWeb({f"https://{EF_HOST}/api/apply/v2/jobs?": fixture("eightfold_search.json"),
                       f"https://{EF_HOST}/api/apply/v2/jobs/": helpers.http_error("https://x.example", 429)})
        src, roles, err = scan.Scanner(full_time().s, fetch=web).run_source(
            ("eightfold", ["Harbor Robotics", EF_HOST, "harborrobotics.example"]))
        self.assertEqual((roles, err), ([], f"eightfold:{EF_HOST}: HTTP 429"))
        self.assertEqual(len([c for c in web.calls if "/jobs/" in c[0]]), 1, "no request follows a refusal")

    def test_paging_stops_at_the_cap(self):
        page = {"positions": [{"id": i, "name": "Data Analyst", "locations": ["Remote"]} for i in range(10)]}
        web = FakeWeb({f"https://{EF_HOST}/api/apply/v2/jobs?": page,
                       f"https://{EF_HOST}/api/apply/v2/jobs/": {"job_description": ""}})
        sc = scan.Scanner(scan.Settings({"search_terms": ["data analyst"], "title_keywords": ["data analyst"]}), fetch=web)
        sc.eightfold("Harbor Robotics", EF_HOST, "harborrobotics.example")
        searches = [c[0] for c in web.calls if "/jobs?" in c[0]]
        self.assertEqual(len(searches), scan.EIGHTFOLD_MAX // scan.EIGHTFOLD_PAGE)


class Feed(unittest.TestCase):
    def internship(self):
        return scan.Settings({"job_type": "internship", "terms": ["Summer 2027"], "degree_level": "bachelors",
                              "title_keywords": ["data", "machine learning", "software"],
                              "locations": {"places": ["Pittsburgh"], "remote_us": True, "anywhere_us": True},
                              "feeds": [{"name": "Test list", "url": "https://lists.example/listings.json",
                                         "categories": ["AI/ML/Data", "Software"]}]})

    def test_reads_listing_file(self):
        s = self.internship()
        web = FakeWeb({"https://lists.example/": fixture("feed_listings.json")})
        roles = scan.Scanner(s, fetch=web).feed(s.feeds[0])
        titles = sorted((r["company"], r["title"]) for r in roles)
        self.assertEqual(titles, [("Harbor Robotics", "Software Engineering Intern"),
                                  ("Northwind Labs", "Data Science Intern, Summer 2027"),
                                  ("Parcelry", "Data Intern")],
                         "foreign, wrong-term, wrong-degree, inactive and other-category entries are dropped")
        nw = next(r for r in roles if r["company"] == "Northwind Labs")
        self.assertEqual((nw["kind"], nw["where"], nw["term"], nw["posted"]), ("internship", "local", "Summer 2027", "2027-01-25"))
        self.assertTrue(nw["no_sponsorship"])
        self.assertEqual(nw["degrees"], ["Bachelor's", "Master's"])
        self.assertEqual(web.calls[0][0], "https://lists.example/listings.json")

    def test_feed_that_is_not_a_list(self):
        s = self.internship()
        src, roles, err = scan.Scanner(s, fetch=FakeWeb({"https://lists.example/": {"oops": 1}})).run_source(("feed", s.feeds[0]))
        self.assertEqual(src, "feed:Test list")
        self.assertIn("expected a list", err)


class Getter(unittest.TestCase):
    def test_honest_user_agent_with_no_contact_by_default(self):
        self.assertEqual(shared.USER_AGENT, "job-scanner/1.0", "no link or name unless the person adds their own")
        self.assertNotIn("Mozilla", shared.HEADERS["User-Agent"])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(shared.CONTACT_ENV, None)
            self.assertEqual(shared.user_agent(), "job-scanner/1.0")

    def test_own_contact_can_be_added_but_the_name_stays(self):
        with mock.patch.dict(os.environ, {shared.CONTACT_ENV: "jobs@example.com"}):
            self.assertEqual(shared.user_agent(), "job-scanner/1.0 (+jobs@example.com)")
        for empty in ("", "   "):
            with mock.patch.dict(os.environ, {shared.CONTACT_ENV: empty}):
                self.assertEqual(shared.user_agent(), "job-scanner/1.0")
        with mock.patch.dict(os.environ, {shared.CONTACT_ENV: "caf\u00e9"}), self.assertRaises(shared.UserError):
            shared.user_agent()

    def test_a_bad_contact_is_one_error_before_any_request(self):
        web = helpers.sample_web(2)
        with helpers.TempDir() as d, mock.patch.dict(os.environ, {shared.CONTACT_ENV: "caf\u00e9"}):
            helpers.write(d / "settings.json", helpers.sample_profile())
            helpers.write(d / "boards.json", helpers.SAMPLE_BOARDS)
            with helpers.captured() as (out, err):
                code = scan.main(["--data-dir", str(d)], fetch=web, now=helpers.RUN_2)
        self.assertEqual(code, 1)
        self.assertIn("JOB_SCANNER_CONTACT environment variable must be plain ASCII", err.getvalue())
        self.assertEqual(web.calls, [], "nothing was fetched")

    def test_only_http_addresses_are_fetched(self):
        for bad in ("file:///etc/hosts", "ftp://example.com/x", "javascript:alert(1)", ""):
            with self.assertRaises(ValueError):
                shared.get(bad)

    def test_redirects_to_other_schemes_are_refused(self):
        import urllib.request
        handler = shared._WebRedirectsOnly()
        req = urllib.request.Request("https://example.com/a")
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {}, "file:///etc/hosts")
        self.assertIsNotNone(handler.redirect_request(req, None, 302, "Found", {}, "https://example.com/b"))

    def test_why_failed(self):
        self.assertEqual(shared.why_failed(helpers.http_error("https://x.example", 404)), "HTTP 404")
        self.assertEqual(shared.why_failed(urllib.error.URLError("no route")), "network error (no route)")
        self.assertEqual(shared.why_failed(TimeoutError()), "timed out")
        self.assertTrue(shared.why_failed(ValueError("bad\njson")).startswith("unreadable response (bad json"))


def lookup(table):
    """A stand-in for socket.getaddrinfo that answers from a table of made-up names, so no test asks a real
    name server. A name that isn't in the table can't be found."""
    def getaddrinfo(host, port, *args, **kwargs):
        if host not in table:
            raise socket.gaierror(socket.EAI_NONAME, "no such name in this test")
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0))
                for a in table[host]]
    return getaddrinfo


PUBLIC = "192.88.99.1"  # a public address by the rules, in a block that is no longer handed out
INTERNAL = ("127.0.0.1", "127.8.9.10", "10.0.0.5", "172.16.0.1", "192.168.1.10", "169.254.169.254", "100.64.0.1",
            "0.0.0.0", "224.0.0.1", "240.0.0.1", "::1", "fe80::1", "fe80::1%en0", "fc00::1", "ff02::1",
            "::ffff:127.0.0.1", "::ffff:10.0.0.5")


class Redirects(unittest.TestCase):
    """Which redirects the getter follows. Names are looked up in a table, never on the network."""

    def problem(self, start, target, table=None, origin=None):
        import urllib.request
        req = urllib.request.Request(start, origin_req_host=origin)
        with mock.patch.object(shared.socket, "getaddrinfo", side_effect=lookup(table or {})) as asked:
            return shared.redirect_problem(req, target), asked

    def test_addresses_that_are_not_public(self):
        for address in INTERNAL:
            self.assertTrue(shared.internal_address(address), address)
        for address in (PUBLIC, "::ffff:" + PUBLIC):
            self.assertFalse(shared.internal_address(address), address)
        self.assertTrue(shared.internal_address("not an address"))

    def test_https_never_drops_to_http(self):
        problem, asked = self.problem("https://jobs.example.com/a", "http://jobs.example.com/b")
        self.assertEqual(problem, "redirect from https to http refused")
        asked.assert_not_called()
        problem, _ = self.problem("https://jobs.example.com/a", "http://other.example.org/b", {"other.example.org": [PUBLIC]})
        self.assertEqual(problem, "redirect from https to http refused")
        self.assertIsNone(self.problem("http://jobs.example.com/a", "https://jobs.example.com/b")[0], "up to https is fine")

    def test_the_same_host_is_followed_without_a_lookup(self):
        for start, target in (("https://jobs.example.com/a", "https://jobs.example.com/b?page=2"),
                              ("https://jobs.example.com/a", "https://JOBS.example.com:8443/b"),
                              ("http://127.0.0.1:8001/a", "http://127.0.0.1:8002/b"),
                              ("http://[::1]:8001/a", "http://[::1]:8002/b")):
            problem, asked = self.problem(start, target)
            self.assertIsNone(problem, target)
            asked.assert_not_called()

    def test_another_host_must_resolve_to_public_addresses_only(self):
        start = "https://jobs.example.com/a"
        problem, asked = self.problem(start, "https://cdn.example.org/b", {"cdn.example.org": [PUBLIC]})
        self.assertIsNone(problem)
        self.assertEqual(asked.call_args[0][0], "cdn.example.org")
        for address in INTERNAL:
            problem, _ = self.problem(start, "https://inside.example.org/b", {"inside.example.org": [address]})
            self.assertEqual(problem, "redirect to a private or local address refused", address)
        problem, _ = self.problem(start, "https://mixed.example.org/b", {"mixed.example.org": [PUBLIC, "10.0.0.5"]})
        self.assertEqual(problem, "redirect to a private or local address refused", "one internal address is enough")

    def test_an_address_written_in_the_link_is_checked_too(self):
        start = "http://jobs.example.com/a"
        for target in ("http://127.0.0.1:8770/api/run", "http://10.0.0.5/admin", "http://169.254.169.254/latest/",
                       "http://[::1]:8770/x", "http://[fc00::1]/x"):
            import urllib.request
            req = urllib.request.Request(start)
            self.assertEqual(shared.redirect_problem(req, target), "redirect to a private or local address refused",
                             target)  # a written address needs no name server, so the real lookup is used

    def test_a_host_that_cannot_be_looked_up_is_refused(self):
        problem, _ = self.problem("https://jobs.example.com/a", "https://nowhere.example.org/b")
        self.assertEqual(problem, "redirect to a host that could not be looked up refused")

    def test_a_chain_is_measured_against_the_first_host(self):
        # urllib builds the request for each further hop with the first request's host as origin_req_host
        hop = "https://cdn.example.org/b"
        self.assertIsNone(self.problem(hop, "https://jobs.example.com/c", origin="jobs.example.com")[0], "back home")
        problem, _ = self.problem(hop, "https://inside.example.org/c", {"inside.example.org": ["192.168.1.10"]},
                                  origin="jobs.example.com")
        self.assertEqual(problem, "redirect to a private or local address refused")

    def test_the_handler_refuses_what_the_rules_refuse(self):
        import urllib.request
        handler = shared._WebRedirectsOnly()
        req = urllib.request.Request("https://jobs.example.com/a")
        for target in ("http://jobs.example.com/b", "https://10.0.0.5/b"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                handler.redirect_request(req, None, 302, "Found", {}, target)
            self.assertEqual(shared.why_failed(cm.exception), "HTTP 302")


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, code=200):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/ok":
            self.reply(json.dumps({"jobs": [], "ua": self.headers.get("User-Agent")}).encode())
        elif self.path == "/to-ok":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.end_headers()
        elif self.path == "/to-file":
            self.send_response(302)
            self.send_header("Location", "file:///etc/hosts")
            self.end_headers()
        elif self.path == "/to-other-port":  # the same host on another port: still the host that was asked
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/ok")
            self.end_headers()
        elif self.path == "/to-other-name":  # this server again, but reached under another host name
            self.send_response(302)
            self.send_header("Location", f"http://inside.example.org:{self.server.server_address[1]}/ok")
            self.end_headers()
        elif self.path == "/html":
            self.reply(b"<html>Please enable JavaScript</html>")
        elif self.path == "/bom":
            self.reply(b'\xef\xbb\xbf{"jobs": [1]}')
        elif self.path == "/big":
            self.reply(b'{"jobs": "' + b"x" * 5000 + b'"}')
        elif self.path == "/slow":
            time.sleep(1.5)
            self.reply(b"{}")
        elif self.path == "/drip":
            self.send_response(200)
            self.end_headers()
            for _ in range(20):  # a byte every 0.15 seconds: no single read waits long, but the whole thing does
                try:
                    self.wfile.write(b" ")
                    self.wfile.flush()
                except OSError:  # the client gave up, as it should
                    return
                time.sleep(0.15)
            self.wfile.write(b"{}")
        elif self.path == "/missing":
            self.reply(b"{}", code=404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.reply(json.dumps({"got": body.decode(), "type": self.headers.get("Content-Type")}).encode())


class GetterOverLoopback(unittest.TestCase):
    """shared.get() end to end, against a server on 127.0.0.1 started for this test only."""

    @classmethod
    def setUpClass(cls):
        try:
            cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        except OSError as e:  # a sandbox that forbids even loopback sockets
            raise unittest.SkipTest(f"can't open a loopback socket here: {e}")
        cls.env = mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"})  # never through a proxy
        cls.env.start()
        cls.server.daemon_threads = True
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.env.stop()

    def test_json_and_client_name(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(shared.CONTACT_ENV, None)
            self.assertEqual(shared.get(self.base + "/ok"), {"jobs": [], "ua": shared.USER_AGENT})

    def test_post_body_and_headers(self):
        got = shared.get(self.base + "/post", data=b'{"limit": 1}', headers={"Content-Type": "application/json"})
        self.assertEqual(got, {"got": '{"limit": 1}', "type": "application/json"})

    def test_redirects(self):
        self.assertEqual(shared.get(self.base + "/to-ok")["jobs"], [])
        with self.assertRaises(urllib.error.HTTPError) as cm:
            shared.get(self.base + "/to-file")
        self.assertEqual(shared.why_failed(cm.exception), "HTTP 302")
        self.assertEqual(shared.get(self.base + "/to-other-port")["jobs"], [])

    def test_a_redirect_to_another_host_on_this_computer_is_not_followed(self):
        # inside.example.org "resolves" to this computer; the getter must refuse before it connects there
        real = socket.getaddrinfo
        asked = []

        def getaddrinfo(host, *args, **kwargs):
            if host == "inside.example.org":
                asked.append(host)
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
            return real(host, *args, **kwargs)
        with mock.patch.object(socket, "getaddrinfo", side_effect=getaddrinfo):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                shared.get(self.base + "/to-other-name")
        self.assertEqual(shared.why_failed(cm.exception), "HTTP 302")
        self.assertEqual(asked, ["inside.example.org"], "looked up once for the check, never connected to")

    def test_errors_are_one_line_reasons(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            shared.get(self.base + "/missing")
        self.assertEqual(shared.why_failed(cm.exception), "HTTP 404")
        with self.assertRaises(ValueError) as cm:
            shared.get(self.base + "/html")
        self.assertTrue(shared.why_failed(cm.exception).startswith("unreadable response"))

    def test_byte_order_mark_is_accepted(self):
        self.assertEqual(shared.get(self.base + "/bom"), {"jobs": [1]})

    def test_size_cap(self):
        with mock.patch.object(shared, "MAX_RESPONSE_BYTES", 1000), self.assertRaises(ValueError) as cm:
            shared.get(self.base + "/big")
        self.assertIn("larger than", str(cm.exception))

    def test_read_timeout(self):
        with self.assertRaises(Exception) as cm:
            shared.get(self.base + "/slow", timeout=0.3)
        self.assertEqual(shared.why_failed(cm.exception), "timed out")

    def test_whole_response_deadline(self):
        start = time.monotonic()
        with mock.patch.object(shared, "REQUEST_DEADLINE", 0.5), self.assertRaises(TimeoutError) as cm:
            shared.get(self.base + "/drip", timeout=5)
        self.assertEqual(shared.why_failed(cm.exception), "timed out")
        # the deadline stops the read part-way: the server would have taken 3 seconds to finish
        self.assertLess(time.monotonic() - start, 2.0)


if __name__ == "__main__":
    unittest.main()
