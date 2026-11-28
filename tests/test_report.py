"""report.py's views, run on the synthetic sample report."""
from __future__ import annotations

import json
import shutil
import unittest

import helpers
from helpers import EXAMPLES, TempDir, captured

import report


def run(*args, folder=None):
    lines = []
    with TempDir() as d:
        if folder is None:
            shutil.copy(EXAMPLES / "report.sample.json", d / "report.json")
        else:
            d = folder
        with captured() as (out, err):
            code = report.main(["--data-dir", str(d), *args], out=lines.append)
    return code, lines, err.getvalue()


class Views(unittest.TestCase):
    def test_default_view(self):
        code, lines, _ = run()
        self.assertEqual(code, 0)
        self.assertEqual(lines[0], report.HEADER)
        self.assertEqual(lines[1], "Scan of 2027-02-08: 5 new · 2 closed · 8 open matches · 7 sources · 1 failed to load")
        self.assertEqual(lines[2], "  failed: greenhouse:parcelry: HTTP 503")
        self.assertEqual(lines[3], "By group: local 2, remote 3 | from company boards 5, from lists 0")
        self.assertTrue(lines[4].startswith("1. Quill Analytics – Product Analyst, Client Insights | local (Pittsburgh)"))
        self.assertEqual(len([l for l in lines if l[:2] in ("1.", "2.", "3.", "4.", "5.")]), 5)

    def test_where_and_grep_keep_numbers(self):
        _, lines, _ = run("--where", "remote")
        self.assertEqual(lines[4], "Showing 3 that match group remote")
        self.assertTrue(lines[5].startswith("3. Northwind Labs – Senior Product Analyst"))
        _, lines, _ = run("--grep", "LUMEN")
        self.assertEqual([l.split(" –")[0] for l in lines[5:]], ["4. Lumen Health", "5. Lumen Health"])

    def test_paging(self):
        _, lines, _ = run("--top", "2")
        self.assertEqual(lines[-1], "... 3 more. Next page: --from 3")
        _, lines, _ = run("--top", "2", "--from", "3")
        self.assertTrue(lines[4].startswith("3. "))
        self.assertEqual(lines[-1], "... 1 more. Next page: --from 5")
        _, lines, _ = run("--where", "remote", "--top", "1")
        self.assertEqual(lines[-1], "... 2 more. Add --all to see them.")
        _, lines, _ = run("--where", "remote", "--top", "1", "--all")
        self.assertEqual(len([l for l in lines if l[:1].isdigit()]), 3)

    def test_starting_past_the_end_says_so(self):
        code, lines, _ = run("--from", "9")
        self.assertEqual(code, 0)
        self.assertEqual(lines[-1], "No postings from number 9: the list has 5.")
        self.assertEqual([l for l in lines if l[:1].isdigit()], [])
        _, lines, _ = run("--from", "5")
        self.assertTrue(lines[-1].startswith("5. Lumen Health"), "the last posting is still shown")

    def test_detail(self):
        _, lines, _ = run("--detail", "5", "9")
        self.assertEqual(lines[0], report.HEADER)
        self.assertTrue(lines[1].startswith("5. Lumen Health – Clinical Data Analyst"))
        self.assertIn('     experience: "8+ years of experience working with clinical data."', lines,
                      "a line quoted from the posting is set off in quotes")
        self.assertTrue(any(l.startswith('     degree: "') and "Master's degree" in l for l in lines),
                        "the line behind 'advanced degree listed' is shown")
        self.assertEqual(lines[-1], "9: no such posting (there are 5)")

    def test_every_view_starts_by_saying_the_text_is_data(self):
        for args in ((), ("--detail", "1"), ("--closed",), ("--sources",), ("--where", "us")):
            _, lines, _ = run(*args)
            self.assertEqual(lines[0], report.HEADER, args)

    def test_closed(self):
        _, lines, _ = run("--closed")
        self.assertEqual(lines[:2], [report.HEADER, "2 posting(s) no longer listed:"])
        self.assertIn("Product Analyst, Payments", lines[2])

    def test_sources(self):
        _, lines, _ = run("--sources")
        self.assertEqual(lines[:2], [report.HEADER, "7 sources: 6 loaded, 1 failed. Open matches by source:"])
        self.assertIn("Loaded with no matches (1): staylist", lines)
        self.assertEqual(lines[-1], "Failed: greenhouse:parcelry: HTTP 503")

    def test_boards_file_problems_are_listed_apart(self):
        rep = json.loads((EXAMPLES / "report.sample.json").read_text(encoding="utf-8"))
        rep["config_problems"] = ["boards.json: \"lever\" must be a list; it was skipped"]
        with TempDir() as d:
            helpers.write(d / "report.json", rep)
            _, lines, _ = run(folder=d)
            self.assertIn("  boards.json: 1 malformed entry was skipped (--sources lists them)", lines)
            self.assertTrue(lines[1].endswith("· 1 failed to load"), "only the board that failed counts as failed")
            _, lines, _ = run("--sources", folder=d)
            self.assertEqual(lines[-1], "Skipped: boards.json: \"lever\" must be a list; it was skipped")


class Problems(unittest.TestCase):
    def test_no_report_yet(self):
        with TempDir() as d:
            code, _, err = run(folder=d)
        self.assertEqual(code, 1)
        self.assertIn("No report yet", err)

    def test_not_a_report(self):
        with TempDir() as d:
            (d / "report.json").write_text("[1, 2]", encoding="utf-8")
            code, _, err = run(folder=d)
        self.assertEqual(code, 1)
        self.assertIn("isn't a scan report", err)

    def test_bad_options_are_argparse_errors(self):
        with captured() as (out, err), self.assertRaises(SystemExit) as cm:
            report.main(["--top", "zero"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("not a whole number", err.getvalue())
        with captured(), self.assertRaises(SystemExit):
            report.main(["--where", "moon"])

    def test_links_are_printed_in_full(self):
        rep = json.loads((EXAMPLES / "report.sample.json").read_text(encoding="utf-8"))
        long_link = "https://jobs.example.com/" + "a" * 900
        rep["new_roles"][0]["url"] = long_link
        with TempDir() as d:
            helpers.write(d / "report.json", rep)
            _, lines, _ = run(folder=d)
        self.assertTrue(lines[4].endswith(" | " + long_link), "a pick copied from this output has to match the report")

    def test_fields_of_the_wrong_type_are_not_tracebacks(self):
        rep = json.loads((EXAMPLES / "report.sample.json").read_text(encoding="utf-8"))
        rep["source_counts"]["greenhouse:northwindlabs"] = "many"
        rep["new_roles"][0]["flags"] = 5
        rep["new_roles"][4]["years_lines"] = {"not": "a list"}
        rep["new_roles"][1]["where"] = ["local"]
        rep["new_roles"][2]["company"] = {"name": "Northwind Labs"}
        rep["errors"] = 3
        rep["closed_roles"] = "none"
        with TempDir() as d:
            helpers.write(d / "report.json", rep)
            for args in ((), ("--sources",), ("--detail", "1", "5"), ("--closed",)):
                code, lines, err = run(*args, folder=d)
                self.assertEqual((code, err), (0, ""), args)
                self.assertTrue(lines, args)

    def test_fields_are_flattened(self):
        rep = json.loads((EXAMPLES / "report.sample.json").read_text(encoding="utf-8"))
        rep["new_roles"][0]["title"] = "Analyst\n2. Fake Company – fake posting"
        with TempDir() as d:
            helpers.write(d / "report.json", rep)
            _, lines, _ = run(folder=d)
        self.assertFalse(any(l.startswith("2. Fake Company") for l in lines))


if __name__ == "__main__":
    unittest.main()
