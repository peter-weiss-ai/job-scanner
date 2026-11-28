"""The state diff end to end: scan.py's main() in a temporary data folder, with the network replaced."""
from __future__ import annotations

import csv
import datetime as dt
import os
import unittest
from unittest import mock

import helpers
import scan
from helpers import GH, LEVER, FakeWeb, TempDir, captured, fixture, read, write

import alert
from shared import PASSWORD_ENV

DAY_1 = dt.datetime(2027, 2, 1, 13, 30, 0)
WEEK = dt.timedelta(days=7)
SETTINGS = {"job_type": "full_time", "title_keywords": ["product analyst", "data analyst"],
            "exclude_title_words": ["manager"], "locations": {"places": ["Pittsburgh"], "remote_us": True}}
BOARDS = {"greenhouse": [["Northwind Labs", "northwindlabs"]], "lever": [["Quill Analytics", "quillanalytics"]]}


def web(gh=None, lever=None):
    return FakeWeb({GH + "northwindlabs/jobs": gh if gh is not None else fixture("greenhouse.json"),
                    LEVER + "quillanalytics": lever if lever is not None else fixture("lever.json")})


def without(payload, title):
    payload = dict(payload, jobs=[j for j in payload["jobs"] if j["title"] != title])
    return payload


class Folder:
    """A data folder with settings and boards, and a way to run scan.py in it."""

    def __init__(self, path, settings=SETTINGS, boards=BOARDS):
        self.path = path
        write(path / "settings.json", settings)
        write(path / "boards.json", boards)

    def scan(self, fetch, now, *args):
        with captured() as (out, err):
            code = scan.main(["--data-dir", str(self.path), *args], fetch=fetch, now=now)
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def report(self):
        return read(self.path / "report.json")

    def state(self):
        return read(self.path / "state.json")["roles"]


def titles(rows):
    return sorted(r["title"] for r in rows)


class Lifecycle(unittest.TestCase):
    def test_first_run_then_nothing_new(self):
        with TempDir() as d:
            f = Folder(d)
            self.assertEqual(f.scan(web(), DAY_1), 0)
            rep = f.report()
            self.assertEqual(titles(rep["new_roles"]), ["Product Analyst", "Product Analyst, Client Insights",
                                                        "Senior Product Analyst"])
            self.assertEqual(rep["open_matching_roles"], 3)
            self.assertIn("new: 3", f.out)
            self.assertTrue((d / "report.md").exists())
            with open(d / "matches.csv", newline="", encoding="utf-8") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(rows[0], scan.CSV_HEADER)
            self.assertEqual(len(rows), 4)
            self.assertEqual(f.scan(web(), DAY_1 + WEEK), 0)
            rep = f.report()
            self.assertEqual((rep["new_roles"], rep["closed_roles"]), ([], []))
            self.assertEqual(rep["open_matching_roles"], 3)
            self.assertTrue(all(r["last_seen"] == "2027-02-08" and r["first_seen"] == "2027-02-01"
                                for r in f.state().values()))

    def test_closed_then_reopened(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            f.scan(web(gh=without(fixture("greenhouse.json"), "Senior Product Analyst")), DAY_1 + WEEK)
            rep = f.report()
            self.assertEqual(titles(rep["closed_roles"]), ["Senior Product Analyst"])
            key = "https://careers.northwindlabs.example/jobs/4100002"
            self.assertEqual((f.state()[key]["status"], f.state()[key]["closed_reason"]), ("closed", "not_listed"))
            f.scan(web(), DAY_1 + 2 * WEEK)
            rep = f.report()
            self.assertEqual(titles(rep["new_roles"]), ["Senior Product Analyst"])
            again = rep["new_roles"][0]
            self.assertTrue(again["reopened"])
            self.assertEqual(again["first_seen"], "2027-02-01")
            self.assertIn("reopened (first seen 2027-02-01)", again["flags"])
            self.assertEqual(f.state()[key]["status"], "open")

    def test_a_board_that_fails_closes_nothing(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            down = web(gh=helpers.http_error(GH + "northwindlabs/jobs", 503))
            self.assertEqual(f.scan(down, DAY_1 + WEEK), 0)
            rep = f.report()
            self.assertEqual(rep["closed_roles"], [])
            self.assertEqual(rep["errors"], ["greenhouse:northwindlabs: HTTP 503"])
            self.assertEqual(rep["open_matching_roles"], 3)
            self.assertTrue(all(r["status"] == "open" for r in f.state().values()))

    def test_settings_change_is_not_closed_news(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            write(d / "settings.json", dict(SETTINGS, exclude_title_words=["manager", "senior"]))
            f.scan(web(), DAY_1 + WEEK)
            rep = f.report()
            self.assertTrue(rep["settings_changed"])
            self.assertEqual(rep["closed_roles"], [])
            gone = [r for r in f.state().values() if r["status"] == "closed"]
            self.assertEqual([(r["title"], r["closed_reason"]) for r in gone], [("Senior Product Analyst", "settings_changed")])
            write(d / "settings.json", SETTINGS)
            f.scan(web(), DAY_1 + 2 * WEEK)
            back = f.report()["new_roles"]
            self.assertEqual(titles(back), ["Senior Product Analyst"])
            self.assertNotIn("reopened", back[0], "a posting dropped by a settings change isn't 'reopened'")

    def test_max_age_never_closes_a_listed_posting(self):
        with TempDir() as d:
            f = Folder(d, settings=dict(SETTINGS, max_age_days=30))
            f.scan(web(), DAY_1)
            self.assertEqual(len(f.report()["new_roles"]), 3)
            # Two months on, every posting is older than 30 days but still listed: none may be reported closed.
            f.scan(web(), DAY_1 + 9 * WEEK)
            rep = f.report()
            self.assertEqual((rep["new_roles"], rep["closed_roles"]), ([], []))
            self.assertEqual(rep["open_matching_roles"], 3)
            self.assertTrue(all(r["status"] == "open" for r in f.state().values()))

    def test_max_age_skips_old_postings_as_news(self):
        with TempDir() as d:
            f = Folder(d, settings=dict(SETTINGS, max_age_days=10))
            f.scan(web(), DAY_1)
            rep = f.report()
            self.assertEqual(titles(rep["new_roles"]), ["Product Analyst, Client Insights", "Senior Product Analyst"])
            self.assertEqual(rep["skipped"]["older_than_max_age_days"], 1)

    def test_baseline_records_without_reporting(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1, "--baseline")
            self.assertEqual(f.report()["new_roles"], [])
            self.assertTrue(f.report()["baseline"])
            self.assertEqual(len(f.state()), 3)
            self.assertFalse((d / "matches.csv").exists())
            f.scan(web(), DAY_1 + WEEK)
            self.assertEqual(f.report()["new_roles"], [])

    def test_dry_run_writes_nothing(self):
        with TempDir() as d:
            f = Folder(d)
            before = sorted(os.listdir(d))
            self.assertEqual(f.scan(web(), DAY_1, "--dry-run"), 0)
            self.assertEqual(sorted(os.listdir(d)), before)
            self.assertIn("## New", f.out)
            self.assertIn("Senior Product Analyst", f.out)

    def test_removed_board_is_marked_not_closed(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            write(d / "boards.json", {"greenhouse": BOARDS["greenhouse"]})
            f.scan(web(), DAY_1 + WEEK)
            rep = f.report()
            self.assertEqual(rep["closed_roles"], [])
            self.assertEqual([r["title"] for r in rep["source_removed_roles"]], ["Product Analyst, Client Insights"])
            self.assertIn("No longer tracked", (d / "report.md").read_text(encoding="utf-8"))
            key = "https://jobs.quillanalytics.example/00000000-0000-4000-8000-000000000201"
            self.assertEqual(f.state()[key]["status"], "source_removed")
            write(d / "boards.json", BOARDS)
            f.scan(web(), DAY_1 + 2 * WEEK)
            self.assertEqual(f.report()["new_roles"], [], "a board added back resumes quietly")
            self.assertEqual(f.state()[key]["status"], "open")

    def test_renaming_a_company_keeps_its_postings(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            write(d / "boards.json", dict(BOARDS, greenhouse=[["Northwind", "northwindlabs"]]))
            f.scan(web(), DAY_1 + WEEK)
            rep = f.report()
            self.assertEqual((rep["new_roles"], rep["closed_roles"], rep["source_removed_roles"]), ([], [], []))

    def test_old_closed_postings_are_forgotten(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            f.scan(web(gh=without(fixture("greenhouse.json"), "Senior Product Analyst")), DAY_1 + WEEK)
            self.assertEqual(len(f.state()), 3)
            f.scan(web(gh=without(fixture("greenhouse.json"), "Senior Product Analyst")), DAY_1 + 30 * WEEK)
            self.assertEqual(len(f.state()), 2)


class RefusingBoards(unittest.TestCase):
    """A Workday board whose postings won't open on a later run must not look like every one of its jobs closing."""

    BOARDS = {"workday": helpers.SAMPLE_BOARDS["workday"]}

    def second_run(self, posting):
        with TempDir() as d:
            f = Folder(d, settings=dict(helpers.sample_profile(), max_age_days=None), boards=self.BOARDS)
            self.assertEqual(f.scan(helpers.sample_web(2), DAY_1), 0)
            self.assertEqual(len(f.report()["new_roles"]), 2)
            web = FakeWeb({helpers.WD_BASE + "/jobs": fixture("workday_search.json"), helpers.WD_BASE + "/job/": posting})
            self.assertEqual(f.scan(web, DAY_1 + WEEK), 0)
            return f.report(), f.state(), web

    def test_a_board_that_says_too_many_requests_closes_nothing(self):
        def refused(url, data):
            raise helpers.http_error(url, 429)
        rep, state, web = self.second_run(refused)
        self.assertEqual(rep["closed_roles"], [])
        self.assertEqual(rep["errors"], ["workday:tidewaterbank/TidewaterCareers: HTTP 429"])
        self.assertTrue(all(r["status"] == "open" for r in state.values()))
        self.assertEqual(len([c for c in web.calls if "/job/" in c[0]]), 1, "it stopped at the first refusal")

    def test_a_posting_that_fails_to_open_is_not_closed(self):
        def flaky(url, data):
            if url.endswith("_R1002"):
                raise helpers.http_error(url, 502)
            return helpers.workday_posting(url, data)
        rep, state, _ = self.second_run(flaky)
        self.assertEqual(rep["closed_roles"], [])
        self.assertEqual(rep["errors"], ["workday:tidewaterbank/TidewaterCareers: 1 posting(s) couldn't be opened "
                                         "(HTTP 502); nothing from this board was closed"])
        self.assertTrue(all(r["status"] == "open" for r in state.values()))


class RunIds(unittest.TestCase):
    def test_two_scans_in_the_same_second_get_different_ids(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            first = f.report()["run_id"]
            f.scan(web(), DAY_1)
            second = f.report()["run_id"]
        self.assertTrue(first.startswith("2027-02-01T13:30:00-"))
        self.assertNotEqual(first, second)

    def test_the_same_scan_gets_the_same_id(self):
        settings = scan.Settings(SETTINGS)
        a = scan.scan(settings, BOARDS, {"roles": {}}, DAY_1, fetch=web())[0]["run_id"]
        b = scan.scan(settings, BOARDS, {"roles": {}}, DAY_1, fetch=web())[0]["run_id"]
        self.assertEqual(a, b, "the id is the time plus a digest of the report, so sample output is reproducible")


class Down:
    """A mail server that can't be reached."""

    def __init__(self, *args, **kwargs):
        raise OSError(101, "Network is unreachable")


class UnsentAlerts(unittest.TestCase):
    """An alert that can't be sent must not lose its postings when the next scan replaces report.json."""

    def alert(self, d, smtp):
        with mock.patch("smtplib.SMTP_SSL", smtp), mock.patch("sys.platform", "linux"), \
                mock.patch.dict(os.environ, {PASSWORD_ENV: "test-only"}), captured() as (out, err):
            return alert.main(["--data-dir", str(d)])

    def test_postings_from_a_failed_alert_are_carried_into_the_next_report(self):
        sent = []

        class Up:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def login(self, user, password):
                pass

            def send_message(self, msg):
                sent.append(msg.get_body(("plain",)).get_content())

        with TempDir() as d:
            f = Folder(d, settings=dict(SETTINGS, alerts={"email_to": "jordan@example.com", "desktop_notification": False}))
            f.scan(web(), DAY_1)
            first = f.report()
            self.assertEqual(len(first["new_roles"]), 3)
            self.assertEqual(self.alert(d, Down), 1)
            # A week later one more posting is open and one of the unsent ones has closed.
            gh = without(fixture("greenhouse.json"), "Senior Product Analyst")
            gh["jobs"].append(dict(helpers.GONE_GREENHOUSE, title="Data Analyst, Growth", location={"name": "Remote"}))
            f.scan(web(gh=gh), DAY_1 + WEEK)
            rep = f.report()
            carried = [r for r in rep["new_roles"] if r.get("carried_over")]
            self.assertEqual(titles(carried), ["Product Analyst", "Product Analyst, Client Insights"],
                             "the unsent postings that are still open come along; the closed one doesn't")
            self.assertEqual(rep["carried_over"], 2)
            self.assertIn("from the 2027-02-01 scan, whose alert couldn't be sent", carried[0]["flags"])
            self.assertEqual(titles(r for r in rep["new_roles"] if not r.get("carried_over")), ["Data Analyst, Growth"])
            with open(d / "matches.csv", newline="", encoding="utf-8") as fh:
                self.assertEqual(len(list(csv.reader(fh))), 1 + 3 + 1, "carried postings aren't logged twice")
            self.assertEqual(self.alert(d, Up), 0)
            self.assertIn("Product Analyst, Client Insights", sent[0])
            self.assertIn("Data Analyst, Growth", sent[0])
            # Once an alert has gone out, nothing more is carried.
            f.scan(web(gh=gh), DAY_1 + 2 * WEEK)
            self.assertEqual(f.report()["new_roles"], [])

    def test_nothing_is_carried_when_no_alert_failed(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            f.scan(web(), DAY_1 + WEEK)
            self.assertEqual((f.report()["new_roles"], f.report()["carried_over"]), ([], 0),
                             "a scan that was never alerted (alerts off, first scan of a setup) isn't carried")


class BoardsAndFeeds(unittest.TestCase):
    INTERNSHIP = {"job_type": "internship", "terms": ["Summer 2027"], "degree_level": "bachelors",
                  "title_keywords": ["data", "software"],
                  "locations": {"places": ["Pittsburgh"], "remote_us": True, "anywhere_us": True},
                  "feeds": [{"name": "Test list", "url": "https://lists.example/listings.json",
                             "categories": ["AI/ML/Data", "Software"]}]}

    def web(self, gh=None, feed=None):
        return FakeWeb({GH + "northwindlabs/jobs": gh if gh is not None else fixture("greenhouse.json"),
                        "https://lists.example/": feed if feed is not None else fixture("feed_listings.json")})

    def test_board_copy_wins_and_bad_links_are_dropped(self):
        with TempDir() as d:
            f = Folder(d, settings=self.INTERNSHIP, boards={"greenhouse": BOARDS["greenhouse"]})
            f.scan(self.web(), DAY_1)
            rep = f.report()
            new = {(r["company"], r["title"]): r for r in rep["new_roles"]}
            self.assertEqual(sorted(new), [("Harbor Robotics", "Software Engineering Intern"),
                                           ("Northwind Labs", "Data Science Intern, Summer 2027")])
            self.assertEqual(new[("Northwind Labs", "Data Science Intern, Summer 2027")]["src"], "greenhouse:northwindlabs",
                             "the company's own posting is kept, not the list's copy")
            self.assertEqual(rep["skipped"]["link_not_http"], 1)
            board_copy = new[("Northwind Labs", "Data Science Intern, Summer 2027")]
            self.assertTrue(board_copy["no_sponsorship"])
            self.assertEqual(board_copy["pay"], "$42–48/hr")
            self.assertEqual(len(board_copy["grad_lines"]), 1)

    def test_feed_copy_hands_over_to_the_board_copy(self):
        with TempDir() as d:
            f = Folder(d, settings=self.INTERNSHIP, boards={"greenhouse": BOARDS["greenhouse"]})
            empty_board = {"jobs": []}
            f.scan(self.web(gh=empty_board), DAY_1)
            self.assertIn(("Northwind Labs", "Data Science Intern, Summer 2027"),
                          [(r["company"], r["title"]) for r in f.report()["new_roles"]])
            f.scan(self.web(), DAY_1 + WEEK)
            rep = f.report()
            self.assertEqual(rep["new_roles"], [], "the same job showing up on the company board isn't news")
            self.assertEqual(rep["closed_roles"], [], "nor is the list copy 'closing'")
            board_key = "https://careers.northwindlabs.example/jobs/4100006"
            self.assertEqual(f.state()[board_key]["first_seen"], "2027-02-01")
            merged = [r for r in f.state().values() if r["status"] == "merged"]
            self.assertEqual([r["merged_into"] for r in merged], [board_key])

    def test_two_feeds_with_one_name_are_refused(self):
        feeds = [{"name": "List", "url": "https://a.example/l.json"}, {"name": "list", "url": "https://b.example/l.json"}]
        with TempDir() as d:
            f = Folder(d, settings=dict(self.INTERNSHIP, feeds=feeds), boards={})
            self.assertEqual(f.scan(self.web(), DAY_1), 1)
            self.assertIn('two feeds are both called "list"', f.err)

    def test_feed_copy_is_not_new_while_its_board_is_down(self):
        with TempDir() as d:
            f = Folder(d, settings=self.INTERNSHIP, boards={"greenhouse": BOARDS["greenhouse"]})
            f.scan(self.web(), DAY_1)
            f.scan(self.web(gh=helpers.http_error(GH, 502)), DAY_1 + WEEK)
            self.assertEqual(f.report()["new_roles"], [])


class Robustness(unittest.TestCase):
    def test_missing_settings(self):
        with TempDir() as d:
            with captured() as (out, err):
                code = scan.main(["--data-dir", str(d)], fetch=web(), now=DAY_1)
            self.assertEqual(code, 1)
            self.assertIn("No settings.json", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

    def test_broken_files_are_one_line_errors(self):
        with TempDir() as d:
            f = Folder(d)
            (d / "state.json").write_text("{not json", encoding="utf-8")
            self.assertEqual(f.scan(web(), DAY_1), 1)
            self.assertIn("state.json isn't valid JSON", f.err)
            (d / "state.json").unlink()
            write(d / "settings.json", {"title_keywords": 7})
            self.assertEqual(f.scan(web(), DAY_1), 1)
            self.assertIn('"title_keywords" must be text or a list', f.err)

    def test_nothing_to_scan(self):
        with TempDir() as d:
            f = Folder(d, boards={})
            self.assertEqual(f.scan(web(), DAY_1), 1)
            self.assertIn("Nothing to scan", f.err)

    def test_malformed_board_entries_are_reported_and_skipped(self):
        with TempDir() as d:
            f = Folder(d, boards={"greenhouse": [["Northwind Labs", "northwindlabs"], ["no slug"], "text"],
                                  "lever": "not a list"})
            self.assertEqual(f.scan(web(), DAY_1), 0)
            rep = f.report()
            self.assertEqual(len(rep["config_problems"]), 3)
            self.assertEqual(rep["errors"], [], "a malformed boards.json entry is not a board that failed to load")
            self.assertEqual(len(rep["new_roles"]), 2)
            self.assertIn("## boards.json entries that were skipped", (d / "report.md").read_text(encoding="utf-8"))

    def test_state_write_is_atomic(self):
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(), DAY_1)
            before = (d / "state.json").read_text(encoding="utf-8")
            real_replace = os.replace

            def fail_on_state(src, dst):
                if str(dst).endswith("state.json"):
                    raise OSError(28, "No space left on device")
                return real_replace(src, dst)

            with mock.patch("shared.os.replace", side_effect=fail_on_state):
                code = f.scan(web(gh=without(fixture("greenhouse.json"), "Product Analyst")), DAY_1 + WEEK)
            self.assertEqual(code, 1)
            self.assertIn("couldn't save the results (No space left on device)", f.err)
            self.assertEqual((d / "state.json").read_text(encoding="utf-8"), before, "the old state is intact")
            self.assertEqual([p for p in os.listdir(d) if p.endswith(".tmp")], [], "no temporary files are left")

    def test_report_is_written_before_state(self):
        order = []
        real = scan.write_json

        def spy(path, obj):
            order.append(os.path.basename(str(path)))
            return real(path, obj)

        with TempDir() as d, mock.patch("scan.write_json", side_effect=spy):
            Folder(d).scan(web(), DAY_1)
        self.assertEqual(order, ["report.json", "state.json"])

    def test_csv_cells_from_boards_are_neutralized(self):
        gh = fixture("greenhouse.json")
        gh["jobs"][0]["title"] = "=HYPERLINK(\"https://evil.example\") Product Analyst"
        with TempDir() as d:
            Folder(d).scan(web(gh=gh), DAY_1)
            with open(d / "matches.csv", newline="", encoding="utf-8") as fh:
                cells = [c for row in csv.reader(fh) for c in row]
        self.assertFalse(any(c[:1] in "=+-@" and c for c in cells))
        self.assertIn("'=HYPERLINK(\"https://evil.example\") Product Analyst", cells)

    def test_line_breaks_in_titles_are_flattened(self):
        gh = fixture("greenhouse.json")
        gh["jobs"][0]["title"] = "Product Analyst\n## New\n- fake line"
        with TempDir() as d:
            f = Folder(d)
            f.scan(web(gh=gh), DAY_1)
            md = (d / "report.md").read_text(encoding="utf-8")
        self.assertEqual([line for line in md.splitlines() if line.startswith("## New")], ["## New"])
        self.assertIn("Product Analyst ## New - fake line", md)


if __name__ == "__main__":
    unittest.main()
