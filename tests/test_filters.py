"""The pure functions that decide what a posting is and whether it matches: no files, no network."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

import helpers  # noqa: F401  (puts the scripts folder on the import path)
import scan
from shared import UserError


def settings(**over):
    base = {"job_type": "full_time", "title_keywords": ["data"], "locations": {"places": [], "remote_us": True}}
    base.update(over)
    return scan.Settings(base)


class JobKind(unittest.TestCase):
    def test_internship_titles(self):
        for title in ("Data Science Intern", "Software Engineering Internship, Summer 2027", "Co-op: Analytics",
                      "Summer Analyst - Investment Banking", "Student Researcher, ML", "Working Student (Data)"):
            self.assertEqual(scan.job_kind(title), "internship", title)

    def test_senior_or_program_titles_are_not_internships(self):
        self.assertEqual(scan.job_kind("Senior Analyst - Condo, Co-op"), "full_time")
        self.assertEqual(scan.job_kind("Internship Program Coordinator"), "full_time")
        self.assertEqual(scan.job_kind("Campus Recruiting Lead, Interns"), "full_time")

    def test_new_grad_contract_and_full_time(self):
        self.assertEqual(scan.job_kind("Software Engineer, New Grad 2027"), "new_grad")
        self.assertEqual(scan.job_kind("Entry-Level Data Analyst"), "new_grad")
        self.assertEqual(scan.job_kind("Data Analyst (Contract)"), "other")
        self.assertEqual(scan.job_kind("Part-time Tutor"), "other")
        self.assertEqual(scan.job_kind("Product Analyst"), "full_time")

    def test_board_employment_type(self):
        self.assertEqual(scan.job_kind("Analytics Associate", "Intern"), "internship")
        self.assertEqual(scan.job_kind("Analytics Associate", "Contract"), "other")
        self.assertEqual(scan.job_kind("Analytics Associate", "Part-Time"), "other")
        self.assertEqual(scan.job_kind("Analytics Associate", "FullTime"), "full_time")
        self.assertEqual(scan.job_kind(None), "full_time")


class TitleWords(unittest.TestCase):
    def test_whole_words_only(self):
        s = settings(title_keywords=["data"])
        self.assertTrue(s.title_ok("Data Science Intern"))
        self.assertTrue(s.title_ok("Senior Data/ML Engineer"))
        self.assertFalse(s.title_ok("Database Administrator"))
        self.assertFalse(s.title_ok("Metadata Engineer"))

    def test_phrases_and_capitalization(self):
        s = settings(title_keywords=["product analyst", "machine learning"])
        self.assertTrue(s.title_ok("SENIOR PRODUCT ANALYST"))
        self.assertTrue(s.title_ok("Machine Learning Engineer"))
        self.assertFalse(s.title_ok("Product Analytics Lead"))

    def test_exclude_words_win(self):
        s = settings(title_keywords=["analyst"], exclude_title_words=["manager", "sales"])
        self.assertTrue(s.title_ok("Data Analyst"))
        self.assertFalse(s.title_ok("Analyst Manager"))
        self.assertFalse(s.title_ok("Sales Analyst"))
        self.assertTrue(s.title_ok("Salesforce Analyst"), "an exclude word also matches whole words only")

    def test_empty_keywords_keep_every_title(self):
        s = settings(title_keywords=[])
        self.assertTrue(s.title_ok("Anything at all"))

    def test_regex_characters_are_plain_text(self):
        s = settings(title_keywords=["c++", "r&d"])
        self.assertTrue(s.title_ok("C++ Developer"))
        self.assertTrue(s.title_ok("R&D Analyst"))


class Terms(unittest.TestCase):
    def test_term_pairs(self):
        self.assertEqual(scan.term_pairs("Intern, Fall 2026 / Summer 2027"), {("fall", 2026), ("summer", 2027)})
        self.assertEqual(scan.term_pairs("Summer/Fall 2027"), {("summer", 2027), ("fall", 2027)})
        self.assertEqual(scan.term_pairs("Summer '27 Intern"), {("summer", 2027)})
        self.assertEqual(scan.term_pairs("Data Intern"), set())

    def test_term_ok(self):
        s = settings(job_type="internship", terms=["Summer 2027"])
        self.assertTrue(s.term_ok("Data Intern, Summer 2027"))
        self.assertTrue(s.term_ok("Fall 2026 / Summer 2027 Co-op"))
        self.assertFalse(s.term_ok("Data Intern, Fall 2026"))
        self.assertFalse(s.term_ok("Data Intern, Summer 2026"))
        self.assertTrue(s.term_ok("Data Intern 2027"), "a year alone that fits is kept")
        self.assertFalse(s.term_ok("Data Intern 2026"))
        self.assertTrue(s.term_ok("Summer Data Intern"), "a season alone that fits is kept")
        self.assertTrue(s.term_ok("Data Intern"), "a posting that names no term is kept")
        self.assertTrue(s.term_ok("Summer '27 Data Intern"))

    def test_a_wanted_term_can_name_two_seasons(self):
        for wanted in ("Summer/Fall 2027", "Summer or Fall 2027", "Summer & Fall 2027"):
            s = settings(job_type="internship", terms=[wanted])
            self.assertEqual(s.terms, [("fall", 2027), ("summer", 2027)], wanted)
            self.assertTrue(s.term_ok("Data Intern, Summer 2027"), wanted)
            self.assertTrue(s.term_ok("Data Intern, Fall 2027"), wanted)
            self.assertFalse(s.term_ok("Data Intern, Spring 2027"), wanted)
        self.assertEqual(settings(job_type="internship", terms=["Summer", "2028"]).terms, [("summer", None), (None, 2028)])

    def test_parsed_terms_do_not_depend_on_hash_order(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import scan; "
                "print(scan.parse_terms(['Winter/Spring/Summer/Fall 2027', 'Fall 2026']))")
        seen = set()
        for seed in ("1", "2", "3", "4", "5"):
            out = subprocess.run([sys.executable, "-c", code, str(helpers.SCRIPTS)], capture_output=True, text=True,
                                 env=dict(os.environ, PYTHONHASHSEED=seed), timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            seen.add(out.stdout)
        self.assertEqual(len(seen), 1, seen)

    def test_a_term_that_names_nothing_is_refused(self):
        with self.assertRaises(UserError):
            settings(job_type="internship", terms=["as soon as possible"])

    def test_terms_ignored_for_full_time(self):
        s = settings(job_type="full_time", terms=["Summer 2027"])
        self.assertTrue(s.term_ok("Data Analyst, Fall 2026 start"))


class DegreeLevel(unittest.TestCase):
    def test_title_decides(self):
        s = settings(job_type="internship", degree_level="bachelors")
        self.assertFalse(s.degree_ok("PhD Research Intern"))
        self.assertFalse(s.degree_ok("Master's Data Science Intern"))
        self.assertFalse(s.degree_ok("Graduate Intern, Analytics"))
        self.assertTrue(s.degree_ok("Undergraduate Data Intern"))
        self.assertTrue(s.degree_ok("Data Intern"))

    def test_recent_graduate_is_not_graduate_student(self):
        s = settings(job_type="internship", degree_level="bachelors")
        self.assertTrue(s.degree_ok("Intern for recent graduates"))
        self.assertTrue(s.degree_ok("Graduate Program Intern"))

    def test_link_path_counts(self):
        s = settings(job_type="internship", degree_level="bachelors")
        self.assertFalse(s.degree_ok("Research Intern", "https://jobs.example.com/phd-research-intern"))

    def test_feed_degree_list(self):
        s = settings(job_type="internship", degree_level="masters")
        self.assertTrue(s.degree_ok("Data Intern", degrees=["Bachelor's", "Master's"]))
        self.assertFalse(s.degree_ok("Data Intern", degrees=["PhD"]))
        self.assertTrue(s.degree_ok("Data Intern", degrees=[]))

    def test_no_level_keeps_everything(self):
        self.assertTrue(settings(job_type="internship").degree_ok("PhD Research Intern"))


class Locations(unittest.TestCase):
    def test_places_in_order_and_state_codes_in_capitals(self):
        s = settings(locations={"places": ["Pittsburgh", "PA"], "remote_us": False})
        self.assertEqual(s.locate("Pittsburgh, PA"), ("local", "Pittsburgh"))
        self.assertEqual(s.locate("Philadelphia, PA"), ("local", "PA"))
        self.assertEqual(s.locate("Seattle, WA"), (None, ""))
        s2 = settings(locations={"places": ["OR"], "remote_us": False})
        self.assertEqual(s2.where("Seattle or Bellevue"), None, "a lower-case 'or' is not Oregon")
        self.assertEqual(s2.where("Portland, OR"), "local")

    def test_a_listed_place_abroad_is_not_local(self):
        s = settings(locations={"places": ["Cambridge", "Vancouver", "Athens"], "remote_us": False, "anywhere_us": True})
        self.assertEqual(s.locate("Cambridge, MA"), ("local", "Cambridge"))
        self.assertEqual(s.locate("Cambridge, United Kingdom"), (None, ""))
        self.assertEqual(s.locate("Vancouver, BC, Canada"), (None, ""))
        self.assertEqual(s.locate("Vancouver, WA"), ("local", "Vancouver"))
        self.assertEqual(s.locate("Athens, Greece"), (None, ""))
        self.assertEqual(s.locate("Athens, GA"), ("local", "Athens"))
        self.assertEqual(s.locate("London, UK | Cambridge, MA"), ("local", "Cambridge"))

    def test_mixed_location_text(self):
        s = settings(locations={"places": ["New York", "Pittsburgh"], "remote_us": False})
        self.assertEqual(s.locate("New York, NY or Remote (Canada)"), ("local", "New York"))
        self.assertEqual(s.locate("Pittsburgh, PA / London, UK"), ("local", "Pittsburgh"))

    def test_places_ending_in_punctuation(self):
        s = settings(locations={"places": ["Washington, D.C.", "St. Louis"], "remote_us": False})
        self.assertEqual(s.locate("Washington, D.C."), ("local", "Washington, D.C."))
        self.assertEqual(s.locate("Remote | Washington, D.C. | Seattle, WA"), ("local", "Washington, D.C."))
        self.assertEqual(s.locate("St. Louis, MO"), ("local", "St. Louis"))
        self.assertEqual(s.locate("East St. Louisville"), (None, ""))

    def test_city_aliases(self):
        s = settings(locations={"places": ["New York", "San Francisco"], "remote_us": False})
        self.assertEqual(s.locate("NYC"), ("local", "New York"))
        self.assertEqual(s.locate("SF | Seattle, WA"), ("local", "San Francisco"))

    def test_remote(self):
        s = settings(locations={"places": [], "remote_us": True})
        self.assertEqual(s.where("Remote"), "remote")
        self.assertEqual(s.where("Remote - US"), "remote")
        self.assertEqual(s.where("Seattle, WA", remote_flag=True), "remote")
        self.assertEqual(s.where("Anywhere in the United States"), "remote")
        self.assertEqual(s.where("Remote - Canada"), None)
        self.assertEqual(s.where("London, UK | Remote"), None)
        self.assertEqual(s.where("Remote | London, UK | Pittsburgh, PA"), "remote", "one US place is enough")
        self.assertEqual(s.where("Remote [Hybrid]"), "remote")

    def test_unknown_towns_next_to_foreign_places_are_abroad(self):
        s = settings(locations={"places": [], "remote_us": True})
        for loc in ("Paris, France | Grenoble | Lisbon | Montpellier | Tel Aviv | Remote",
                    "Sydney, Australia | AU - NSW - Remote", "Distributed | Toronto, ON", "Remote, KSA; Remote, UAE",
                    "Halifax, Nova Scotia, Canada | CA - QC - Remote", "Germany | Stuttgart | Cologne | Remote"):
            self.assertIsNone(s.where(loc), loc)
        for loc in ("Remote - Canada | Remote - Seattle", "Remote - NAMER and LatAm", "Remote - London, UK or Pittsburgh, PA",
                    "Paris, France | Remote - United States", "Nashua | Concord | Manchester | Remote",
                    "Remote | Grenoble"):
            self.assertEqual(s.where(loc), "remote", loc)

    def test_abroad_helpers(self):
        self.assertTrue(scan.clearly_abroad("Paris, France"))
        self.assertTrue(scan.clearly_abroad("Toronto, ON"))
        self.assertFalse(scan.clearly_abroad("Manchester"), "also a US town")
        self.assertFalse(scan.clearly_abroad("Paris, TX"))
        self.assertTrue(scan.names_us("Remote - Seattle"))
        self.assertTrue(scan.names_us("Boston, MA"))
        self.assertFalse(scan.names_us("San Jose, Costa Rica"))
        self.assertFalse(scan.names_us("Grenoble"))
        self.assertTrue(scan.abroad(["Paris, France", "Grenoble"]))
        self.assertFalse(scan.abroad(["Paris, France", "Grenoble", "Boston"]))
        self.assertFalse(scan.abroad(["Manchester", "Nashua"]))
        self.assertFalse(scan.abroad([]))

    def test_us_wide(self):
        s = settings(locations={"places": [], "remote_us": True})
        self.assertEqual(s.where("United States"), "us_wide")
        self.assertEqual(s.where("USA"), "us_wide")
        self.assertEqual(settings(locations={"places": [], "remote_us": False}).where("United States"), None)

    def test_anywhere_us_and_foreign_traps(self):
        s = settings(locations={"places": [], "remote_us": False, "anywhere_us": True})
        for loc in ("Seattle, WA", "Vancouver, WA", "Paris, TX", "Albuquerque, New Mexico", "Ontario, CA",
                    "Ontario, California", "Athens, GA", "Cambridge, MA"):
            self.assertEqual(s.where(loc), "us", loc)
        for loc in ("Toronto, Ontario, CA", "Ontario, Canada", "Vancouver, BC", "Vancouver, British Columbia",
                    "Toronto, CA", "Mexico City, Mexico", "Berlin, Germany", "Bengaluru", "Paris, France", "EMEA"):
            self.assertIsNone(s.where(loc), loc)
        for loc in ("Montreal, Quebec, Canada | Cary", "London, England, United Kingdom | Bellevue"):
            self.assertIsNone(s.where(loc), f"{loc}: an unknown office name next to a foreign city")
        self.assertEqual(s.where("Toronto or Seattle"), "us")

    def test_is_foreign(self):
        self.assertFalse(scan.is_foreign("Ontario, CA"))
        self.assertTrue(scan.is_foreign("Toronto, Ontario, CA"))
        self.assertFalse(scan.is_foreign("Ontario, CA, United States"))
        self.assertFalse(scan.is_foreign("New Mexico"))
        self.assertTrue(scan.is_foreign("Mexico"))
        self.assertFalse(scan.is_foreign("Dublin, OH"))
        self.assertTrue(scan.is_foreign("Dublin, Ireland"))


class Pay(unittest.TestCase):
    def test_yearly_ranges(self):
        self.assertEqual(scan.pay_info("The range is $115,000 - $135,000 a year."), (115000.0, 135000.0, "year"))
        self.assertEqual(scan.pay_info("$95K – $105K • Offers Equity"), (95000.0, 105000.0, "year"))
        self.assertEqual(scan.pay_info("Base pay 120,000 USD to 150,000 USD"), (120000.0, 150000.0, "year"))
        self.assertEqual(scan.pay_text(115000, 135000, "year"), "$115–135k")
        self.assertEqual(scan.pay_text(120000, 120000, "year"), "$120k")

    def test_hourly_and_monthly_for_internships(self):
        self.assertEqual(scan.pay_info("Pay: $42 - $48 per hour.", small_first=True), (42.0, 48.0, "hour"))
        self.assertEqual(scan.pay_info("A stipend of $8,000 per month.", small_first=True), (8000.0, 8000.0, "month"))
        self.assertEqual(scan.pay_text(42, 48, "hour"), "$42–48/hr")
        self.assertEqual(scan.pay_text(8000, 8000, "month"), "$8,000/mo")
        text = "Interns earn $45/hr (about $93,600 a year)."
        self.assertEqual(scan.pay_info(text, small_first=True)[2], "hour")
        self.assertEqual(scan.pay_info(text)[2], "year")

    def test_no_pay(self):
        self.assertEqual(scan.pay_info("Competitive pay and a $500 home-office budget."), (None, None, None))
        self.assertEqual(scan.pay_info(""), (None, None, None))
        self.assertEqual(scan.pay_text(None, None, None), "")


class Requirements(unittest.TestCase):
    def test_years_ignore_preferred_lines(self):
        r = scan.requirements("You have 5+ years of experience in analytics.\n"
                              "Preferred: 10+ years of experience leading teams.")
        self.assertEqual(r["min_years"], 5)
        self.assertEqual(len(r["years_lines"]), 1)

    def test_year_ranges(self):
        self.assertEqual(scan.requirements("3-5 years of professional experience with SQL.")["min_years"], 3)
        self.assertIsNone(scan.requirements("We have been in business for 12 years.")["min_years"])

    def test_advanced_degree_required_or_equivalent(self):
        r = scan.requirements("A Master's degree in statistics is required.")
        self.assertTrue(r["adv_degree_required"])
        self.assertEqual(r["degree_lines"], ["A Master's degree in statistics is required."], "the evidence is kept")
        self.assertFalse(scan.requirements("A Master's degree or equivalent experience.")["adv_degree_required"])
        self.assertFalse(scan.requirements("Bachelor's degree required; a PhD is a plus.")["adv_degree_required"])
        self.assertFalse(scan.requirements("Master's degree preferred.")["adv_degree_required"])

    def test_travel(self):
        r = scan.requirements("Travel up to 30% to client sites.\nWe offer a 401(k).")
        self.assertEqual(r["travel_lines"], ["Travel up to 30% to client sites."])
        self.assertEqual(scan.requirements("No travel.")["travel_lines"], [])

    def test_sponsorship_and_citizenship(self):
        r = scan.requirements("We are unable to sponsor work visas for this role.")
        self.assertTrue(r["no_sponsorship"])
        self.assertFalse(r["citizenship_required"])
        r = scan.requirements("Must be a U.S. citizen. This role requires a security clearance.")
        self.assertTrue(r["citizenship_required"])
        self.assertEqual(r["auth_lines"][0], "Must be a US citizen.")
        self.assertFalse(scan.requirements("We sponsor visas.")["no_sponsorship"])
        self.assertFalse(scan.requirements("Experience with export license sponsorship is not required.")["no_sponsorship"])

    def test_graduation_lines(self):
        r = scan.requirements("Currently pursuing a bachelor's degree, graduating between December 2027 and June 2028.")
        self.assertEqual(len(r["grad_lines"]), 1)

    def test_lines_are_single_lines(self):
        r = scan.requirements("5+ years of experience\x0b with\x1b[31m data.")
        self.assertNotIn("\x1b", r["years_lines"][0])


class Links(unittest.TestCase):
    def test_norm_url(self):
        self.assertEqual(scan.norm_url("https://WWW.Example.com/jobs/123/?utm_source=x&gh_src=y&team=data"),
                         "https://example.com/jobs/123?team=data")
        self.assertEqual(scan.norm_url("https://jobs.example.com/acme/abc/apply"), "https://jobs.example.com/acme/abc")
        self.assertEqual(scan.norm_url("https://jobs.example.com/a#section"), "https://jobs.example.com/a")
        self.assertEqual(scan.norm_url("https://www2.example.com/a"), "https://www2.example.com/a")

    def test_job_id(self):
        uuid = "00000000-0000-4000-8000-000000000101"
        self.assertEqual(scan.job_id("Lumen Health", f"https://jobs.example.com/lumen/{uuid.upper()}"), uuid)
        self.assertEqual(scan.job_id("Northwind Labs", "https://example.com/careers?gh_jid=4100006"), "northwindlabs:4100006")
        self.assertEqual(scan.job_id("Northwind Labs", "https://example.com/northwind/jobs/4100006"), "northwindlabs:4100006")
        self.assertIsNone(scan.job_id("Contoso", "https://contoso.example/jobs/ml-intern"))
        self.assertEqual(scan.job_id("Kestrel Maps", "https://apply.workable.com/kestrelmaps/j/a1b2c3d4e5/"),
                         "workable:A1B2C3D4E5")
        self.assertEqual(scan.job_id("Kestrel", "https://apply.workable.com/j/A1B2C3D4E5"), "workable:A1B2C3D4E5",
                         "a feed's short link and the board's link are the same posting")
        self.assertIsNone(scan.job_id("Contoso", "https://contoso.example/j/A1B2C3D4E5"), "only on Workable's own site")

    def test_web_url_only_http(self):
        from shared import web_url
        self.assertEqual(web_url(" https://example.com/a "), "https://example.com/a")
        for bad in ("javascript:alert(1)", "file:///tmp/x", "data:text/html,hi", "mailto:a@example.com",
                    "https://", "//example.com/a", "https://example.com/a b", 'https://example.com/"x', None, 42):
            self.assertEqual(web_url(bad), "", bad)

    def test_csv_cells_cannot_become_formulas(self):
        self.assertEqual(scan.csv_safe("=HYPERLINK(\"http://x\")"), "'=HYPERLINK(\"http://x\")")
        for lead in "+-@":
            self.assertEqual(scan.csv_safe(lead + "1"), "'" + lead + "1")
        self.assertEqual(scan.csv_safe("Product Analyst"), "Product Analyst")
        self.assertEqual(scan.csv_safe(None), "")

    def test_day(self):
        self.assertEqual(scan.day("2027-02-03T09:00:00+01:00"), "2027-02-03")
        self.assertEqual(scan.day(1801699200000), "2027-02-04")
        self.assertEqual(scan.day(1801699200), "2027-02-04")
        self.assertEqual(scan.day("Posted Today"), "")
        self.assertEqual(scan.day(True), "")
        self.assertEqual(scan.day(None), "")


class SettingsChecks(unittest.TestCase):
    def test_wrong_types_are_user_errors(self):
        for bad in ([], {"job_type": "everything"}, {"title_keywords": 5}, {"locations": ["Pittsburgh"]},
                    {"locations": {"places": "Pittsburgh"}, "min_salary": "lots"}, {"degree_level": "college"},
                    {"feeds": [{"url": "file:///etc/hosts"}]}, {"feeds": {"url": "https://example.com"}},
                    {"max_years_required": True}, {"max_age_days": 1000000}, {"max_age_days": 1e12},
                    {"max_age_days": float("inf")}, {"min_salary": float("nan")}, {"min_salary": -1},
                    {"feeds": [{"url": "https://example.com/l.json", "kind": "intern"}]},
                    {"feeds": [{"url": "https://example.com/l.json", "name": 5}]},
                    {"feeds": [{"url": "https://example.com/l.json", "categories": 5}]},
                    {"feeds": [{"url": "https://a.example/l.json"}, {"url": "https://a.example/l.json"}]}):
            with self.assertRaises(UserError, msg=repr(bad)):
                scan.Settings(bad)

    def test_search_phrases_are_capped(self):
        six = ["a", "b", "c", "d", "e", "f"]
        self.assertEqual(scan.Settings({"search_terms": six}).search_terms, six)
        with self.assertRaises(UserError) as cm:
            scan.Settings({"search_terms": six + ["g"]})
        self.assertIn('"search_terms" can have at most 6 phrases', str(cm.exception))
        many = scan.Settings({"title_keywords": ["k%d" % i for i in range(9)]})
        self.assertEqual(len(many.search_terms), 5, "the default takes the first five title keywords")

    def test_limits_are_named_in_the_message(self):
        with self.assertRaises(UserError) as cm:
            scan.Settings({"max_age_days": 1000000})
        self.assertIn('"max_age_days" must be a number up to 36500', str(cm.exception))
        self.assertEqual(scan.Settings({"max_age_days": 36500}).max_age, 36500)
        with self.assertRaises(UserError) as cm:
            scan.Settings({"feeds": [{"name": "Grad list", "url": "https://example.com/l.json", "kind": "fulltime"}]})
        self.assertIn('the feed "Grad list" has kind \'fulltime\'', str(cm.exception))

    def test_defaults(self):
        s = scan.Settings({})
        self.assertEqual(s.types, {"full_time"})
        self.assertTrue(s.remote_ok)
        self.assertFalse(s.anywhere_us)
        self.assertEqual(s.places, [])
        self.assertIsNone(s.max_age)

    def test_fingerprint_follows_filters_not_notes(self):
        a = scan.Settings({"title_keywords": ["data"], "about_me": "one"})
        b = scan.Settings({"title_keywords": ["data"], "about_me": "two"})
        c = scan.Settings({"title_keywords": ["data", "analytics"]})
        self.assertEqual(a.fingerprint(), b.fingerprint())
        self.assertNotEqual(a.fingerprint(), c.fingerprint())

    def test_search_queries_add_intern(self):
        s = scan.Scanner(scan.Settings({"job_type": "internship", "search_terms": ["data science", "co-op analytics"]}))
        self.assertEqual(s.search_queries(), ["data science intern", "co-op analytics"])
        s = scan.Scanner(scan.Settings({"title_keywords": ["a", "b", "c", "d", "e", "f"]}))
        self.assertEqual(s.search_queries(), ["a", "b", "c", "d", "e"])


if __name__ == "__main__":
    unittest.main()
