"""The files in examples/ are real output: rebuilt here from the synthetic fixtures and compared byte for byte.

If the scanner's output changes on purpose, rebuild them with:  python3 tests/test_examples.py --write
"""
from __future__ import annotations

import json
import shutil
import sys
import unittest

import helpers
from helpers import EXAMPLES, TempDir, captured

import alert


def sample_files():
    """{file name: text} for the scan report, its Markdown, and the dry-run alert built from them."""
    report, md, _ = helpers.sample_scans()
    files = {"report.sample.json": json.dumps(report, indent=1, ensure_ascii=False) + "\n",
             "report.sample.md": "\n".join(md) + "\n"}
    with TempDir() as d:
        shutil.copy(EXAMPLES / "profile.sample.json", d / "settings.json")
        (d / "report.json").write_text(files["report.sample.json"], encoding="utf-8")
        with captured() as (out, err):
            code = alert.main(["--data-dir", str(d), "--dry-run", "--picks", str(EXAMPLES / "picks.sample.json")])
        if code != 0:
            raise AssertionError(err.getvalue())
        files["alert-email.sample.txt"] = out.getvalue()
    return files


class Examples(unittest.TestCase):
    def test_examples_are_real_output(self):
        for name, text in sample_files().items():
            with self.subTest(name):
                self.assertEqual((EXAMPLES / name).read_text(encoding="utf-8"), text,
                                 f"examples/{name} is stale: run python3 tests/test_examples.py --write")

    def test_sample_shows_each_kind_of_news(self):
        report = json.loads((EXAMPLES / "report.sample.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report["new_roles"]), 5)
        self.assertEqual(len(report["closed_roles"]), 2)
        self.assertEqual(report["errors"], ["greenhouse:parcelry: HTTP 503"])
        self.assertTrue(any(r["flags"] for r in report["new_roles"]))
        self.assertIn("greenhouse:parcelry", report["source_counts"], "the failed board's posting is still open")

    def test_sample_alert_lists_the_picks_in_order(self):
        text = (EXAMPLES / "alert-email.sample.txt").read_text(encoding="utf-8")
        self.assertIn("Subject: [Job scanner] 4 picks from 5 new jobs: Quill Analytics, Tidewater Bank, Northwind Labs and more", text)
        self.assertIn("(dry run: nothing sent", text)
        self.assertLess(text.index("Quill Analytics –"), text.index("Lumen Health –"))

    def test_demo_images_are_current(self):
        sys.path.insert(0, str(EXAMPLES.parent / "docs"))
        import make_demo_images
        with captured() as (out, err):
            rc = make_demo_images.main(["--check"])
        self.assertEqual(rc, 0, "run python3 docs/make_demo_images.py")


if __name__ == "__main__":
    if "--write" in sys.argv:
        for name, text in sample_files().items():
            (EXAMPLES / name).write_text(text, encoding="utf-8")
            print(f"wrote examples/{name}")
    else:
        unittest.main()
