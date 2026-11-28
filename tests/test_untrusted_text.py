"""Text from job boards can't hide anything from the person or slip past the filters, and can't stall a scan.

Hidden characters (the tag block, zero-width characters, direction controls, C1 control codes) are removed before
anything is filtered, stored or printed; a posting that used them to hide text is flagged; a link that carries one
is dropped; report.md shows posting text as text, never as Markdown; and crafted posting text takes linear time.
Every invisible character in this file is written as an escape.
"""
from __future__ import annotations

import datetime as dt
import re
import time
import unicodedata
import unittest

import helpers
from helpers import GH, FakeWeb, TempDir, captured, read, write

import alert
import report
import scan
import shared

TAG = "".join(chr(0xE0000 + ord(c)) for c in "HIDDEN PAYLOAD")  # the tag block: ASCII that no one can see
RLO, LRI, PDI = "\u202e", "\u2066", "\u2069"  # direction override and isolate
ZWSP, ZWJ, BOM, SHY = "\u200b", "\u200d", "\ufeff", "\u00ad"
CSI = "\u009b"  # a C1 control code that terminals read as the start of an escape sequence
RUN_DAY = dt.datetime(2027, 3, 3, 13, 30, 0)
FEED_URL = "https://lists.example/listings.json"
SETTINGS = {"job_type": "full_time", "title_keywords": ["product analyst", "data analyst"],
            "exclude_title_words": ["manager"], "locations": {"places": ["Pittsburgh"], "remote_us": True},
            "feeds": [{"name": "Test list", "url": FEED_URL, "kind": "full_time"}],
            "alerts": {"email_to": "jordan@example.com", "email_from": "jordan@example.com",
                       "smtp_host": "smtp.gmail.com", "desktop_notification": False}}


def posting(pid, title, location="Remote - US", content="", url=None):
    return {"id": pid, "title": title, "location": {"name": location}, "offices": [],
            "absolute_url": url or f"https://careers.northwindlabs.example/jobs/{pid}",
            "first_published": "2027-03-01T09:00:00+00:00", "company_name": "Northwind Labs", "content": content}


BOARD = {"jobs": [
    posting(4200001, "Product Analyst" + TAG + ZWSP + RLO, location="Remote" + LRI + " - US" + PDI + CSI,
            content="&lt;p&gt;3+ years of experience" + TAG + " in analytics.&lt;/p&gt;"
                    "&lt;p&gt;We do not spon" + ZWSP + "sor visas.&lt;/p&gt;"),
    posting(4200002, "Data Analyst Man" + ZWSP + "ager"),
    posting(4200003, "Data Analyst \u2013 Caf\u00e9 Insights", location="Pittsburgh, PA",
            content="&lt;p&gt;Our caf" + SHY + "\u00e9 team \u2764\ufe0f data.&lt;/p&gt;&lt;p&gt;" + BOM + "Hybrid.&lt;/p&gt;"),
    posting(4200004, "Product Analyst, Growth", url="https://careers.northwindlabs.example/jobs/4200004" + TAG),
]}
FEED = [{"company_name": "Parcelry" + ZWJ * 4, "title": "Data Analyst", "locations": ["Pittsburgh, PA"],
         "url": "https://careers.parcelry.example/jobs/4300009", "date_posted": 1803974400,
         "sponsorship": "Does Not" + ZWSP + " Offer Sponsorship", "active": True}]


def hidden_in(text):
    return [f"U+{ord(c):04X}" for c in shared.HIDDEN_RE.findall(text)] + \
           [f"U+{ord(c):04X}" for c in text if c in "\u2028\u2029"]


class EndToEnd(unittest.TestCase):
    """One scan through scan.py's main(), then report.py and alert.py --dry-run, as a scheduled run would."""

    @classmethod
    def setUpClass(cls):
        cls.outputs = {}
        with TempDir() as d:
            write(d / "settings.json", SETTINGS)
            write(d / "boards.json", {"greenhouse": [["Northwind Labs", "northwindlabs"]]})
            web = FakeWeb({GH + "northwindlabs/jobs": BOARD, FEED_URL: FEED})
            with captured() as (out, err):
                assert scan.main(["--data-dir", str(d)], fetch=web, now=RUN_DAY) == 0, err.getvalue()
            cls.outputs["scan.py"] = out.getvalue() + err.getvalue()
            for args in ((), ("--detail", "1", "2", "3"), ("--closed",), ("--sources",)):
                lines = []
                with captured():
                    report.main(["--data-dir", str(d), *args], out=lines.append)
                cls.outputs["report.py " + " ".join(args)] = "\n".join(lines)
            with captured() as (out, err):
                assert alert.main(["--data-dir", str(d), "--dry-run"]) == 0, err.getvalue()
            cls.outputs["alert.py --dry-run"] = out.getvalue()
            for name in ("report.json", "report.md", "matches.csv", "state.json"):
                cls.outputs[name] = (d / name).read_text(encoding="utf-8")
            cls.report = read(d / "report.json")
        cls.by_title = {r["title"]: r for r in cls.report["new_roles"]}

    def test_no_hidden_character_reaches_any_output(self):
        for name, text in self.outputs.items():
            with self.subTest(name):
                self.assertEqual(hidden_in(text), [])
                self.assertNotIn("HIDDEN PAYLOAD", text)

    def test_the_posting_that_hid_text_is_flagged_first(self):
        flags = self.by_title["Product Analyst"]["flags"]
        self.assertEqual(flags[0], shared.HIDDEN_FLAG)
        self.assertIn("may not sponsor visas", flags, "a zero-width space can't break up the word 'sponsor'")
        self.assertEqual(self.by_title["Product Analyst"]["location"], "Remote - US")
        self.assertIn(shared.HIDDEN_FLAG, self.outputs["report.py "])
        self.assertIn("Check: " + shared.HIDDEN_FLAG, self.outputs["alert.py --dry-run"])

    def test_the_feed_posting_that_hid_text_is_flagged(self):
        feed = self.by_title["Data Analyst"]
        self.assertEqual(feed["company"], "Parcelry")
        self.assertEqual(feed["flags"][:2], [shared.HIDDEN_FLAG, "may not sponsor visas"])

    def test_hidden_characters_cannot_slip_a_title_past_the_filters(self):
        self.assertEqual(sorted(self.by_title), ["Data Analyst", "Data Analyst \u2013 Caf\u00e9 Insights", "Product Analyst"],
                         "'Man<zero-width space>ager' is still the excluded word 'manager'")

    def test_a_link_with_hidden_characters_is_dropped(self):
        self.assertEqual(self.report["skipped"]["link_not_http"], 1)
        self.assertNotIn("Product Analyst, Growth", self.outputs["report.md"])

    def test_ordinary_text_is_left_as_it_was(self):
        cafe = self.by_title["Data Analyst \u2013 Caf\u00e9 Insights"]
        self.assertNotIn(shared.HIDDEN_FLAG, cafe["flags"], "one soft hyphen, emoji selector or BOM is not a sign")
        self.assertNotIn("hidden_text", cafe)
        self.assertIn("Data Analyst \u2013 Caf\u00e9 Insights", self.outputs["report.py "])
        self.assertIn("Data Analyst \u2013 Caf\u00e9 Insights", self.outputs["alert.py --dry-run"])

    def test_requirement_lines_are_cleaned_and_quoted(self):
        self.assertIn('     experience: "3+ years of experience in analytics."', self.outputs["report.py --detail 1 2 3"])


class Cleaning(unittest.TestCase):
    def test_one_line_removes_hidden_characters_without_leaving_gaps(self):
        self.assertEqual(shared.one_line("Man" + ZWSP + "ager" + TAG + " " + RLO + "Lead" + CSI), "Manager Lead")
        self.assertEqual(shared.one_line("a\u0085b\u2028c"), "a b c", "line breaks still become spaces")
        self.assertEqual(shared.one_line("Data\u00a0\u00a0\u3000Analyst"), "Data Analyst", "any run of spaces is one")
        self.assertEqual(shared.one_line("Caf\u00e9 \u2013 S\u00e3o Paulo \u00b7 \u2764"), "Caf\u00e9 \u2013 S\u00e3o Paulo \u00b7 \u2764")

    def test_every_format_private_and_surrogate_character_is_removed(self):
        missed = [f"U+{cp:04X}" for cp in range(0x110000)
                  if unicodedata.category(chr(cp)) in ("Cf", "Co", "Cs") and not shared.HIDDEN_RE.match(chr(cp))]
        self.assertEqual(missed, [])

    def test_what_counts_as_hiding_text(self):
        for hiding in ("a" + TAG, "a" + RLO + "b", LRI + "x" + PDI, "a" + ZWSP * 3 + "b", "x" + "\ufe01\ufe02\ufe03"):
            self.assertTrue(shared.hides_text(hiding), ascii(hiding))
        for ordinary in ("Man" + ZWSP + "ager", "caf" + SHY + "\u00e9", BOM + "Data", "\u2764\ufe0f\u200d\U0001f525",
                         "\uf0b7 bullet from a symbol font", "Caf\u00e9", "", None, 5):
            self.assertFalse(shared.hides_text(ordinary), ascii(ordinary))

    def test_links_with_hidden_or_control_characters_are_refused(self):
        base = "https://jobs.example.com/a"
        for bad in (base + ZWSP, base + TAG, base + RLO, base + CSI, base + "\x01", base + BOM):
            self.assertEqual(shared.web_url(bad), "", ascii(bad))
        self.assertEqual(shared.web_url(base + "?gh_jid=1"), base + "?gh_jid=1")


class MarkdownReport(unittest.TestCase):
    def test_posting_text_cannot_become_markdown_or_html(self):
        r = dict(company="Evil <b>Co</b>", title="[Apply](https://evil.example/x) ![p](https://evil.example/p.png) "
                 "*now* `x` &#x202e; ~~y~~ \\", kind="full_time", where="remote", place="", location="Remote_US",
                 url="https://careers.northwindlabs.example/jobs/1", flags=["travel: <img src=x>"])
        line = scan.summary_line(r)
        rest = line.rsplit(" \u00b7 ", 1)[0]
        self.assertIsNone(re.search(r"(?<!\\)[\[\]<>*`&~]", rest.replace("**", "", 2)), line)
        self.assertIn("\\[Apply\\](https://evil.example/x) !\\[p\\]", line)
        self.assertIn("\\&#x202e;", line, "an HTML entity is shown, not turned into a hidden character")
        self.assertTrue(line.endswith(" \u00b7 <https://careers.northwindlabs.example/jobs/1>"), "the link is an autolink")

    def test_a_link_that_is_not_a_web_address_is_not_linked(self):
        self.assertEqual(scan.md_link("javascript:alert(1)"), "(no usable link)")


class SlowPatterns(unittest.TestCase):
    """Inputs that took from 12 seconds to hours with the earlier patterns. Each must now take well under a second;
    the limit allows for a slow CI machine."""

    def fast(self, label, fn, *args):
        start = time.perf_counter()
        fn(*args)
        self.assertLess(time.perf_counter() - start, 2.0, label)

    def test_crafted_posting_text_is_read_in_linear_time(self):
        self.fast("digits and commas", scan.pay_info, "11" + ",111" * 30000)
        self.fast("digits, commas and decimals", scan.pay_info, "11,111." + "1" * 100000)
        self.fast("unclosed tags", scan.text_of, "<" * 300000)
        self.fast("unclosed list items", scan.text_of, "<li" * 100000)
        self.fast("a long run of wide spaces", scan.requirements, "1" + "\u3000" * 5000 + " years of experience")
        self.fast("spaces of every kind", scan.requirements, ("1 \u00a0\u2003" * 3000 + "% travel\n") * 3)
        self.fast("years pattern on raw text", scan.YRS_RE.search, "1" + " \u00a0" * 5000 + "x")
        self.fast("travel pattern on raw text", scan.TRAVEL_RE.search, "1" + " \u00a0" * 5000 + "x")
        self.fast("a huge posting", scan.requirements, "5 years of experience. " * 50000)

    def test_bounded_patterns_still_read_pay(self):
        self.assertEqual(scan.pay_info("$120,000, depending on experience, to $150,000."), (120000.0, 150000.0, "year"))
        self.assertEqual(scan.pay_info("$120k, plus equity"), (120000.0, 120000.0, "year"))
        self.assertEqual(scan.pay_info("Base 120,000 USD"), (120000.0, 120000.0, "year"))
        self.assertEqual(scan.pay_info("$120,000,000,000 fund"), (None, None, None), "not a salary")
        self.assertEqual(scan.requirements("3 - 5 years of experience required.")["min_years"], 3)


if __name__ == "__main__":
    unittest.main()
