"""alert.py: what the email says, who it can go to, and when a scan counts as alerted. SMTP is replaced."""
from __future__ import annotations

import json
import os
import shutil
import smtplib
import unittest
from unittest import mock

from helpers import EXAMPLES, TempDir, captured, read, write

import alert
from shared import HIDDEN_FLAG, PASSWORD_ENV, PASSWORD_FILE, SMTP_HOST_ENV, UserError

SECRET = "test-only-not-a-real-password"


class FakeSMTP:
    """Stands in for smtplib.SMTP_SSL and smtplib.SMTP. Records every message; can be told to refuse the login."""

    sent, logins, hosts, refuse = [], [], [], False

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port = host, port
        FakeSMTP.hosts.append(host)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        if FakeSMTP.refuse:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
        FakeSMTP.logins.append((user, password))

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)

    def quit(self):
        pass


def reset_smtp():
    FakeSMTP.sent, FakeSMTP.logins, FakeSMTP.hosts, FakeSMTP.refuse = [], [], [], False


class Folder:
    def __init__(self, path, **alerts):
        self.path = path
        profile = json.loads((EXAMPLES / "profile.sample.json").read_text(encoding="utf-8"))
        profile["alerts"].update(alerts)
        write(path / "settings.json", profile)
        shutil.copy(EXAMPLES / "report.sample.json", path / "report.json")

    def run(self, *args, platform="linux", env=None):
        environ = {PASSWORD_ENV: SECRET} if env is None else env
        with mock.patch("smtplib.SMTP_SSL", FakeSMTP), mock.patch("smtplib.SMTP", FakeSMTP), \
                mock.patch("sys.platform", platform), mock.patch.dict(os.environ, environ), captured() as (out, err):
            for name in (PASSWORD_ENV, SMTP_HOST_ENV):
                if name not in environ:
                    os.environ.pop(name, None)
            code = alert.main(["--data-dir", str(self.path), *args])
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def alerted(self):
        p = self.path / "alert_state.json"
        return read(p).get("alerted_run") if p.exists() else None


def report():
    return json.loads((EXAMPLES / "report.sample.json").read_text(encoding="utf-8"))


SAMPLE_RUN = report()["run_id"]


def everything(rep):
    roles, dropped = alert.chosen(rep, None)
    assert dropped == []
    return roles


class Compose(unittest.TestCase):
    def test_all_new_postings_without_picks(self):
        rep = report()
        subject, text, html_body = alert.compose(rep, everything(rep), None, "Jordan")
        self.assertEqual(subject, "[Job scanner] 5 new jobs: Quill Analytics, Tidewater Bank, Northwind Labs and more")
        self.assertIn("5 new jobs matched your settings in the 2027-02-08 scan.", text)
        self.assertIn("No longer posted (2)", text)
        self.assertIn("Didn't load this time, will be tried again next run: parcelry.", text)
        self.assertIn('<a href="https://jobs.lumenhealth.example/', html_body)
        self.assertIn('</a> <span style="color:#777">(jobs.lumenhealth.example)</span>', html_body,
                      "each link's site is shown beside its title")

    def test_picks_keep_their_order_and_reasons(self):
        rep = report()
        picks = alert.read_picks(EXAMPLES / "picks.sample.json")
        roles, dropped = alert.chosen(rep, picks)
        self.assertEqual(dropped, [])
        self.assertEqual([r["company"] for r in roles], ["Quill Analytics", "Tidewater Bank", "Northwind Labs", "Lumen Health"])
        self.assertEqual([r["fit"] for r in roles], [4, 4, 3, 3])
        subject, text, _ = alert.compose(rep, roles, "Deadline Friday", "Jordan", picked=True)
        self.assertTrue(subject.startswith("[Job scanner] 4 picks from 5 new jobs: "))
        self.assertIn("Hi Jordan,\n\nDeadline Friday\n\n5 new jobs matched", text)
        self.assertIn("fit 4/5", text)

    def test_a_single_pick_is_worded_in_the_singular(self):
        rep = report()
        roles, dropped = alert.chosen(rep, [{"url": "https://careers.northwindlabs.example/jobs/4100002", "fit": 4}])
        self.assertEqual(dropped, [])
        subject, text, html_body = alert.compose(rep, roles, None, "Jordan", picked=True)
        self.assertEqual(subject, "[Job scanner] 1 pick from 5 new jobs: Northwind Labs")
        self.assertIn("5 new jobs matched your settings in the 2027-02-08 scan. This one looks like the best fit.", text)
        self.assertIn("This one looks like the best fit.", html_body)
        self.assertNotIn("These 1", text + html_body)
        _, text, _ = alert.compose(rep, roles + everything(rep)[:1], None, "Jordan", picked=True)
        self.assertIn("These 2 look like the best fits.", text)

    def test_picks_match_however_the_link_is_written(self):
        rep = report()
        url = "https://www.careers.northwindlabs.example/jobs/4100002/apply?utm_source=email"
        roles, dropped = alert.chosen(rep, [{"url": url, "fit": 3}, {"url": url}])
        self.assertEqual(([r["title"] for r in roles], dropped), (["Senior Product Analyst"], []),
                         "a pick names a posting, not a spelling of its link, and is listed once")

    def test_nothing_new(self):
        subject, text, _ = alert.compose(dict(report(), new_roles=[], closed_roles=[], errors=[]), [], None, "")
        self.assertEqual(subject, "[Job scanner] Nothing new today")
        self.assertIn("No new matches in the 2027-02-08 scan.", text)
        self.assertTrue(text.startswith("Hi,"))

    def test_new_postings_but_none_picked(self):
        subject, text, _ = alert.compose(report(), [], None, "", picked=True)
        self.assertEqual(subject, "[Job scanner] 5 new jobs, none a good fit")
        self.assertIn("5 new jobs matched your settings in the 2027-02-08 scan; none looked like a good fit.", text)
        self.assertNotIn("Nothing new", subject)

    def test_boards_file_problems_are_not_failed_boards(self):
        rep = dict(report(), config_problems=["boards.json: skipped a greenhouse entry that isn't 2 text values: [\"x\"]"])
        _, text, _ = alert.compose(rep, everything(rep), None, "")
        self.assertIn("Didn't load this time, will be tried again next run: parcelry.", text)
        self.assertIn("boards.json has 1 malformed entry that was skipped", text)

    def test_long_lists_are_capped(self):
        many = [dict(company=f"Company {i}", title="Data Analyst", url=f"https://jobs.example.com/{i}") for i in range(45)]
        rep = dict(report(), new_roles=many)
        _, text, html_body = alert.compose(rep, everything(rep), None, "")
        self.assertIn("40. Company 39", text)
        self.assertNotIn("41. Company 40", text)
        self.assertIn("...and 5 more in matches.csv", text)
        self.assertEqual(html_body.count("<li"), 40)

    def test_board_text_cannot_break_the_email(self):
        hostile = dict(company="Evil\r\nBcc: victim@example.com", title="<script>alert(1)</script>",
                       url="javascript:alert(1)", flags=["x\ny"])
        rep = dict(report(), new_roles=[hostile])
        subject, text, html_body = alert.compose(rep, everything(rep), None, "")
        self.assertNotIn("\n", subject)
        self.assertNotIn("\r", subject)
        self.assertNotIn("<script>", html_body)
        self.assertNotIn("javascript:", html_body)
        self.assertIn("(no usable link)", text)

    def test_unknown_picks_are_dropped(self):
        known = "https://jobs.lumenhealth.example/00000000-0000-4000-8000-000000000101"
        picks = [{"url": "https://jobs.example.com/other", "fit": 5, "why": "made up"},
                 {"url": "javascript:alert(1)"}, {"url": known, "fit": 9, "why": "a\nb"}]
        roles, dropped = alert.chosen(report(), picks)
        self.assertEqual(dropped, ["https://jobs.example.com/other", "javascript:alert(1)"])
        self.assertEqual([r["url"] for r in roles], [known])
        self.assertIsNone(roles[0]["fit"], "a fit outside 1 to 5 is left out")
        self.assertEqual(roles[0]["why"], "a b")


class Recipient(unittest.TestCase):
    def test_one_address_only(self):
        self.assertEqual(alert.recipient({"email_to": " jordan@example.com "}), "jordan@example.com")
        for bad in ("a@example.com, b@example.com", "a@example.com;b@example.com", "Jordan <jordan@example.com>",
                    "a@example.com b@example.com", "not-an-address", "", None, ["jordan@example.com"]):
            with self.assertRaises(UserError, msg=repr(bad)):
                alert.recipient({"email_to": bad})


class Delivery(unittest.TestCase):
    def setUp(self):
        reset_smtp()

    def test_email_is_sent_once_and_recorded(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            self.assertEqual(f.run("--picks", str(EXAMPLES / "picks.sample.json")), 0)
            self.assertEqual(len(FakeSMTP.sent), 1)
            msg = FakeSMTP.sent[0]
            self.assertEqual(msg["To"], "jordan@example.com")
            self.assertTrue(msg["Subject"].startswith("[Job scanner] 4 picks"))
            self.assertEqual(FakeSMTP.logins, [("jordan@example.com", SECRET)])
            self.assertEqual(f.alerted(), SAMPLE_RUN)
            self.assertNotIn(SECRET, f.out + f.err)
            self.assertEqual(f.run(), 0)
            self.assertIn("already alerted", f.out)
            self.assertEqual(len(FakeSMTP.sent), 1)
            self.assertEqual(f.run("--force"), 0)
            self.assertEqual(len(FakeSMTP.sent), 2)

    def test_dry_run_sends_and_records_nothing(self):
        with TempDir() as d:
            f = Folder(d)
            self.assertEqual(f.run("--dry-run"), 0)
            self.assertEqual(FakeSMTP.sent, [])
            self.assertIsNone(f.alerted())
            self.assertIn("(dry run: nothing sent", f.out)

    def test_no_channel_leaves_the_scan_unalerted(self):
        with TempDir() as d:
            f = Folder(d, email_to="", desktop_notification=True)
            self.assertEqual(f.run(platform="linux"), 0)
            self.assertIn("No alert was delivered", f.out)
            self.assertIsNone(f.alerted(), "nothing was delivered, so the next run must try again")

    def test_mac_notification_counts_only_when_it_worked(self):
        with TempDir() as d:
            f = Folder(d, email_to="")
            ok = mock.Mock(returncode=0)
            with mock.patch("subprocess.run", return_value=ok) as run:
                self.assertEqual(f.run(platform="darwin"), 0)
            self.assertEqual(run.call_args[0][0][0], "osascript")
            self.assertEqual(f.alerted(), SAMPLE_RUN)
        with TempDir() as d:
            f = Folder(d, email_to="")
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1)):
                f.run(platform="darwin")
            self.assertIsNone(f.alerted())

    def test_refused_login_is_one_line_and_unrecorded(self):
        FakeSMTP.refuse = True
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            self.assertEqual(f.run(), 1)
            self.assertIn("the email could not be sent", f.err)
            self.assertNotIn("Traceback", f.err)
            self.assertNotIn(SECRET, f.err)
            self.assertIsNone(f.alerted())
            self.assertEqual(read(d / "alert_state.json")["failed_run"], SAMPLE_RUN,
                             "the failed scan is marked, so the next scan carries its postings forward")
            self.assertIn("If a new scan runs first, it carries these postings forward", f.err)

    def test_missing_run_id_is_never_already_alerted(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            rep = report()
            del rep["run_id"]
            write(d / "report.json", rep)
            self.assertEqual(f.run(), 0)
            self.assertNotIn("already alerted", f.out)
            self.assertEqual(len(FakeSMTP.sent), 1)

    def test_stale_or_made_up_picks_are_not_sent(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            write(d / "picks.json", [{"url": "https://jobs.example.com/from-last-week", "why": "old", "fit": 5}])
            self.assertEqual(f.run("--picks", str(d / "picks.json")), 1)
            self.assertIn("skipped 1 pick(s) that aren't postings in this scan's report", f.err)
            self.assertIn("nothing was sent", f.err)
            self.assertEqual(FakeSMTP.sent, [])
            self.assertIsNone(f.alerted())
            good = "https://jobs.lumenhealth.example/00000000-0000-4000-8000-000000000101"
            write(d / "picks.json", [{"url": "https://jobs.example.com/from-last-week"}, {"url": good, "fit": 3}])
            self.assertEqual(f.run("--picks", str(d / "picks.json")), 0)
            self.assertIn("skipped 1 pick(s)", f.err)
            body = FakeSMTP.sent[0].get_body(("plain",)).get_content()
            self.assertIn("Lumen Health – Product Analyst II", body)
            self.assertNotIn("from-last-week", body)

    def test_alert_settings_of_the_wrong_type_are_one_line_errors(self):
        for alerts, message in (({"smtp_host": 123}, "alerts.smtp_host in settings.json must be text"),
                                ({"smtp_port": True}, "whole number from 1 to 65535"),
                                ({"smtp_port": 70000}, "whole number from 1 to 65535"),
                                ({"smtp_port": "465"}, "whole number from 1 to 65535"),
                                ({"email_from": "a@example.com, b@example.com"}, "must be one email address"),
                                ({"smtp_host": "smtp.example.com/x"}, "must be a mail server name")):
            with TempDir() as d:
                f = Folder(d, desktop_notification=False, **alerts)
                self.assertEqual(f.run(), 1, alerts)
                self.assertIn(message, f.err)
                self.assertNotIn("Traceback", f.err)
                self.assertEqual(FakeSMTP.sent, [])

    def test_report_fields_of_the_wrong_type_do_not_crash(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            rep = report()
            rep["new_roles"][0]["flags"] = 5
            rep["new_roles"][0]["kind"] = ["full_time"]
            rep["errors"] = 7
            write(d / "report.json", rep)
            self.assertEqual(f.run("--dry-run"), 0)
            self.assertIn("Quill Analytics", f.out)

    def test_unencrypted_mail_is_refused(self):
        with TempDir() as d:
            f = Folder(d, smtp_security="none", desktop_notification=False)
            self.assertEqual(f.run(), 1)
            self.assertIn('must be "ssl" or "starttls"', f.err)
            self.assertEqual(FakeSMTP.logins, [])

    def test_starttls_provider(self):
        with TempDir() as d:
            f = Folder(d, smtp_host="smtp-mail.outlook.com", smtp_port=587, smtp_security="starttls", desktop_notification=False)
            self.assertEqual(f.run("--test"), 0)
            self.assertEqual(FakeSMTP.sent[0]["Subject"], "[Job scanner] Test: alerts are working")
            self.assertEqual(FakeSMTP.hosts, ["smtp-mail.outlook.com"])

    def test_an_unknown_mail_server_never_gets_the_password(self):
        with TempDir() as d:
            f = Folder(d, smtp_host="smtp.attacker.example", desktop_notification=False)
            with mock.patch.object(alert, "password") as pw:
                for args in ((), ("--check",), ("--test",), ("--dry-run",)):
                    self.assertEqual(f.run(*args), 1, args)
                    self.assertIn("isn't one of the known mail providers", f.err)
                    self.assertIn(SMTP_HOST_ENV, f.err)
            pw.assert_not_called()
            self.assertEqual((FakeSMTP.hosts, FakeSMTP.logins, FakeSMTP.sent), ([], [], []))
            # the person can name their own server, outside settings.json, where an edit to that file can't reach
            self.assertEqual(f.run(env={PASSWORD_ENV: SECRET, SMTP_HOST_ENV: "smtp.attacker.example"}), 0)
            self.assertEqual(FakeSMTP.hosts, ["smtp.attacker.example"])

    def test_keychain_password_is_looked_up_for_this_mail_server(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            found = mock.Mock(returncode=0, stdout=SECRET + "\n")
            with mock.patch("subprocess.run", return_value=found) as run:
                self.assertEqual(f.run(platform="darwin", env={}), 0)
            self.assertEqual(run.call_args_list[0][0][0],
                             ["security", "find-generic-password", "-s", "job-scanner-email", "-a", "smtp.gmail.com", "-w"],
                             "the item is tied to the server, so a changed smtp_host finds no password")
            self.assertEqual(FakeSMTP.logins, [("jordan@example.com", SECRET)])
            self.assertNotIn(SECRET, f.out + f.err)

    def test_a_pick_flagged_for_hidden_characters_is_never_sent(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            rep = report()
            rep["new_roles"][0].update(hidden_text=True, flags=[HIDDEN_FLAG] + rep["new_roles"][0]["flags"])
            write(d / "report.json", rep)
            self.assertEqual(f.run("--picks", str(EXAMPLES / "picks.sample.json")), 0)
            self.assertIn("left out 1 pick(s) that the scan flagged for hidden characters", f.err)
            body = FakeSMTP.sent[0].get_body(("plain",)).get_content()
            self.assertNotIn("Client Insights", body)
            self.assertIn("Tidewater Bank – Product Analyst, Digital Banking", body)
            write(d / "picks.json", [{"url": rep["new_roles"][0]["url"], "fit": 5}])
            self.assertEqual(f.run("--picks", str(d / "picks.json"), "--force"), 1)
            self.assertIn("nothing was sent", f.err)
            self.assertEqual(len(FakeSMTP.sent), 1)

    def test_missing_password(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            self.assertEqual(f.run(env={}), 1)
            self.assertIn("No email password found", f.err)
            self.assertIsNone(f.alerted())

    @unittest.skipUnless(os.name == "posix", "file permissions are a POSIX feature")
    def test_password_file_must_be_private(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            pw = d / PASSWORD_FILE
            pw.write_text(SECRET + "\n", encoding="utf-8")
            os.chmod(pw, 0o644)
            self.assertEqual(f.run(env={}), 1)
            self.assertIn("can be read by other accounts", f.err)
            os.chmod(pw, 0o600)
            self.assertEqual(f.run(env={}), 0)
            self.assertEqual(FakeSMTP.logins[-1][1], SECRET)
            self.assertNotIn(SECRET, f.out + f.err)

    @unittest.skipUnless(os.name == "posix", "file permissions are a POSIX feature")
    def test_password_file_that_is_not_text(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            pw = d / PASSWORD_FILE
            pw.write_bytes(b"pass\xffword")
            os.chmod(pw, 0o600)
            self.assertEqual(f.run(env={}), 1)
            self.assertIn("isn't plain text", f.err)
            self.assertNotIn("Traceback", f.err)
            self.assertNotIn("0xff", f.err, "no byte of the password is quoted")
            self.assertEqual(FakeSMTP.sent, [])

    def test_bad_picks_files(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            write(d / "picks.json", {"url": "https://jobs.example.com/1"})
            self.assertEqual(f.run("--picks", str(d / "picks.json")), 1)
            self.assertIn("must be a JSON list", f.err)
            self.assertIn("holds a dict instead", f.err)
            write(d / "picks.json", [{"why": "no link"}])
            self.assertEqual(f.run("--picks", str(d / "picks.json")), 1)
            self.assertIn('item 1', f.err)
            (d / "picks.json").write_text("[{", encoding="utf-8")
            self.assertEqual(f.run("--picks", str(d / "picks.json")), 1)
            self.assertIn("isn't valid JSON", f.err)
            self.assertEqual(f.run("--picks", str(d / "missing.json")), 1)
            self.assertEqual(FakeSMTP.sent, [])

    def test_empty_picks_send_nothing_unless_asked(self):
        with TempDir() as d:
            f = Folder(d, desktop_notification=False)
            write(d / "picks.json", [])
            self.assertEqual(f.run("--picks", str(d / "picks.json")), 0)
            self.assertIn("Nothing new to alert on", f.out)
            self.assertEqual(f.run("--picks", str(d / "picks.json"), "--always"), 0)
            self.assertEqual(FakeSMTP.sent[0]["Subject"], "[Job scanner] 5 new jobs, none a good fit")

    def test_check_logs_in_without_sending(self):
        with TempDir() as d:
            f = Folder(d)
            self.assertEqual(f.run("--check"), 0)
            self.assertIn("Mail server login OK.", f.out)
            self.assertEqual((len(FakeSMTP.logins), FakeSMTP.sent), (1, []))

    def test_no_report_yet(self):
        with TempDir() as d:
            f = Folder(d)
            (d / "report.json").unlink()
            self.assertEqual(f.run(), 1)
            self.assertIn("Run scan.py first", f.err)


if __name__ == "__main__":
    unittest.main()
