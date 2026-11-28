#!/usr/bin/env python3
"""Send the job scanner's alert: an email to yourself (and a desktop notification on a Mac) listing new matches.

It reads report.json from the last scan.py run and the "alerts" part of settings.json, both in the data folder
(~/job-scanner, or --data-dir PATH, or the JOB_SCANNER_DIR environment variable). Each scan is alerted once, and
a scan counts as alerted only when a message was really delivered. If the email can't be sent, the scan is marked
in alert_state.json, and the next scan carries its postings forward so the next alert includes them.

The picks file for --picks is a JSON list, best first:
  [{"url": "<the posting's link, as report.py printed it>", "why": "one line on why it fits", "fit": 4}]
Only postings from this scan's report are sent: a pick whose link isn't in it (a stale file, a mistyped link) is
dropped and named on stderr.

The mail password is never stored in settings.json. It is looked up in this order:
  1. the JOB_SCANNER_SMTP_PASSWORD environment variable
  2. on a Mac, the Keychain item named "job-scanner-email" whose account is the mail server's name
  3. the file .smtp_password in the data folder (it must be private: chmod 600)
It is only ever sent to a known mail provider's server (KNOWN_SMTP_HOSTS), or to the one other server that the
JOB_SCANNER_SMTP_HOST environment variable names, so an edited settings.json can't send it anywhere else.
Email goes to one address only: alerts.email_to in settings.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import os
import re
import smtplib
import ssl
import subprocess
import sys
import urllib.parse

from shared import (HIDDEN_FLAG, PASSWORD_ENV, PASSWORD_FILE, SMTP_HOST_ENV, UserError, clean_report, data_dir,
                    load_json, norm_url, one_line, web_url, write_json)

KEYCHAIN_ITEM = "job-scanner-email"
DEFAULT_SMTP_HOST = "smtp.gmail.com"
# The mail servers of well-known providers. Any other server must be named in JOB_SCANNER_SMTP_HOST as well as in
# settings.json, so that changing one file can't send the password to a server someone else runs.
KNOWN_SMTP_HOSTS = ("smtp.gmail.com", "smtp-mail.outlook.com", "smtp.office365.com", "smtp.mail.me.com",
                    "smtp.fastmail.com", "smtp.mail.yahoo.com")
MAX_LISTED = 40
SMTP_TIMEOUT = 30  # seconds
LABELS = {"internship": ("internship", "internships"), "new_grad": ("new-grad role", "new-grad roles")}
FOOTER = "Sent by the job scanner on your computer. It never applies to anything for you."
ADDRESS_RE = re.compile(r"[^@\s,;<>\"'()]+@[^@\s,;<>\"'()]+\.[^@\s,;<>\"'()]+")


def check_alerts(alerts):
    """The alerts block of settings.json, checked: a field of the wrong type is a one-line UserError."""
    for key in ("email_to", "email_from", "smtp_host", "smtp_security", "cadence"):
        if alerts.get(key) is not None and not isinstance(alerts[key], str):
            raise UserError(f"alerts.{key} in settings.json must be text. Nothing was sent.")
    port = alerts.get("smtp_port")
    if port is not None and not (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535):
        raise UserError("alerts.smtp_port in settings.json must be a whole number from 1 to 65535. Nothing was sent.")
    sender = (alerts.get("email_from") or "").strip()
    if sender and not ADDRESS_RE.fullmatch(sender):
        raise UserError("alerts.email_from in settings.json must be one email address. Nothing was sent.")
    host = (alerts.get("smtp_host") or "").strip()
    if host and not re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", host):
        raise UserError("alerts.smtp_host in settings.json must be a mail server name such as smtp.gmail.com. "
                        "Nothing was sent.")
    return alerts


def smtp_host(alerts):
    """The mail server to log in to: alerts.smtp_host (default smtp.gmail.com), refused unless it is a known
    provider's server or the one named in JOB_SCANNER_SMTP_HOST. Checked before the password is looked up."""
    host = (alerts.get("smtp_host") or DEFAULT_SMTP_HOST).strip().lower()
    allowed = (os.environ.get(SMTP_HOST_ENV) or "").strip().lower()
    if host not in KNOWN_SMTP_HOSTS and host != allowed:
        raise UserError(f"alerts.smtp_host is {one_line(host, 80)}, which isn't one of the known mail providers "
                        f"({', '.join(KNOWN_SMTP_HOSTS)}). If it really is your mail server, set the {SMTP_HOST_ENV} "
                        "environment variable to that name yourself, in the shell or cron line that starts alert.py. "
                        "Nothing was sent.")
    return host


def password(data, alerts):
    """The mail password from the environment, the Mac Keychain or the private file. Never printed or logged.
    The Keychain item is looked up by the mail server's name, so a different server finds no password there."""
    host = smtp_host(alerts)
    pw = os.environ.get(PASSWORD_ENV)
    if not pw and sys.platform == "darwin":
        try:
            out = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_ITEM, "-a", host, "-w"],
                                 capture_output=True, text=True, timeout=20)
            pw = out.stdout.strip() if out.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            pw = None
    pw_file = data / PASSWORD_FILE
    if not pw and pw_file.exists():
        if os.name == "posix" and pw_file.stat().st_mode & 0o077:
            raise UserError(f"{pw_file} can be read by other accounts on this computer, so it wasn't used. "
                            f"Make it private first: chmod 600 {pw_file}")
        try:
            pw = pw_file.read_text(encoding="utf-8")
        except UnicodeDecodeError:  # the error's own text would quote a byte of the password, so it isn't shown
            raise UserError(f"{pw_file} isn't plain text. Store the password in it again (see "
                            "references/email-alerts.md); nothing was sent.") from None
    pw = (pw or "").strip()
    if "gmail" in host or "google" in host:
        pw = pw.replace(" ", "")  # Google shows app passwords in four groups; the spaces aren't part of it
    return pw


def recipient(alerts):
    """The one address alerts go to. Anything that could be several addresses, or a header trick, is refused."""
    to = alerts.get("email_to")
    to = to.strip() if isinstance(to, str) else ""
    if not ADDRESS_RE.fullmatch(to):
        raise UserError("alerts.email_to in settings.json must be one email address (your own). Nothing was sent.")
    return to


def connect(data, alerts):
    host = smtp_host(alerts)
    security = alerts.get("smtp_security") or "ssl"
    if security not in ("ssl", "starttls"):
        raise UserError('alerts.smtp_security must be "ssl" or "starttls", because the password must travel over '
                        "an encrypted connection. Nothing was sent.")
    port = alerts.get("smtp_port") or (465 if security == "ssl" else 587)
    user = (alerts.get("email_from") or alerts.get("email_to")).strip()
    pw = password(data, alerts)
    if not pw:
        raise UserError("No email password found. Store one first (see references/email-alerts.md); nothing was sent.")
    ctx = ssl.create_default_context()
    if security == "ssl":
        s = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT, context=ctx)
    else:
        s = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
        s.starttls(context=ctx)
    s.login(user, pw)
    return s


def send(data, alerts, subject, text, html_body):
    """Email the alert to the one configured address. Raises UserError or an SMTP/OS error if it could not be sent."""
    from email.message import EmailMessage
    to = recipient(alerts)
    sender = one_line(alerts.get("email_from") or to, 200)
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = one_line(subject, 200), sender, to
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    with connect(data, alerts) as s:
        s.send_message(msg)
    print(f"Email sent to {to}: {one_line(subject, 200)}")


def notify(title, text):
    """A desktop notification on a Mac. Returns True only when the notification command ran and succeeded."""
    if sys.platform != "darwin":
        return False
    script = ["on run argv", "display notification (item 1 of argv) with title (item 2 of argv)", "end run"]
    try:
        out = subprocess.run(["osascript"] + [x for line in script for x in ("-e", line)] + [text, title],
                             capture_output=True, timeout=15)
        return out.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def read_picks(path):
    """The picks file, checked: a JSON list of objects that each carry a "url"."""
    picks = load_json(path)
    if picks is None:
        raise UserError(f"Couldn't find the picks file {path}.")
    shape = 'The picks file must be a JSON list like [{"url": "https://...", "why": "one line", "fit": 4}]'
    if not isinstance(picks, list):
        raise UserError(f"{shape}; {path} holds a {type(picks).__name__} instead. Nothing was sent.")
    for i, p in enumerate(picks, 1):
        if not isinstance(p, dict) or not isinstance(p.get("url"), str):
            raise UserError(f'{shape}; item {i} in {path} has no "url". Nothing was sent.')
    return picks


def chosen(report, picks):
    """(postings to list, links of picks that were dropped). Without picks, every new posting. With picks, only the
    picks that are postings in this scan's report, in the given order, each with its 'why' and 'fit'. A pick that
    isn't in the report (a stale picks file, a mistyped or made-up link) is dropped, never sent."""
    new = [r for r in report.get("new_roles") or [] if isinstance(r, dict)]
    if picks is None:
        return [dict(r) for r in new], []
    by_key = {}
    for r in new:
        if web_url(r.get("url")):
            by_key.setdefault(norm_url(r["url"]), r)
    out, dropped, used = [], [], set()
    for p in picks:
        key = norm_url(p["url"]) if web_url(p["url"]) else None
        if key is None or key not in by_key:
            dropped.append(one_line(p["url"], 120))
            continue
        if key in used:
            continue
        used.add(key)
        r = dict(by_key[key])
        fit = p.get("fit")
        r.update(why=one_line(p.get("why") or "", 300), fit=fit if isinstance(fit, int) and not isinstance(fit, bool) and 1 <= fit <= 5 else None)
        out.append(r)
    return out, dropped


def without_suspicious(roles):
    """(roles to send, ones left out) for Claude's picks: a posting the scan flagged for hidden characters is never
    sent as a pick, whatever the picks file says. SKILL.md asks Claude to mention it to the person instead."""
    def suspicious(r):
        return bool(r.get("hidden_text")) or HIDDEN_FLAG in (r.get("flags") or [])
    return [r for r in roles if not suspicious(r)], [r for r in roles if suspicious(r)]


def detail(r):
    bits = [r.get("location") or "", r.get("term") or "", r.get("pay") or "", f"posted {r['posted']}" if r.get("posted") else "",
            f"fit {r['fit']}/5" if r.get("fit") else ""]
    return one_line(" · ".join(b for b in bits if b), 400)


def compose(report, roles, note, name, picked=False):
    """(subject, plain text, HTML) for the alert. Everything that came from a job board is escaped in the HTML, kept
    on one line, and linked only when the link is a plain http or https address."""
    name, note = one_line(name or "", 60), one_line(note or "", 500)
    new = [r for r in report.get("new_roles") or [] if isinstance(r, dict)]
    kinds = {r.get("kind") for r in roles} or {r.get("kind") for r in new}
    one, many = LABELS.get(next(iter(kinds)), ("job", "jobs")) if len(kinds) == 1 else ("job", "jobs")
    n, found = len(roles), len(new)
    lead = ", ".join(dict.fromkeys(one_line(r.get("company") or "", 60) for r in roles[:3] if r.get("company")))
    what = f"{n} {'pick' if n == 1 else 'picks'} from {found} new {one if found == 1 else many}" if picked and found > n \
        else f"{n} new {one if n == 1 else many}"
    subject = f"[Job scanner] {what}" + (f": {lead}" + (" and more" if n > 3 else "") if lead else "") if n \
        else f"[Job scanner] {found} new {one if found == 1 else many}, none a good fit" if found \
        else "[Job scanner] Nothing new today"
    subject = one_line(subject, 200)  # a line break in a company name must not break, or add, a mail header
    when = one_line(str(report.get("date") or dt.date.today().isoformat()), 20)
    best = "This one looks like the best fit." if n == 1 else f"These {n} look like the best fits."
    opening = (f"{found} new {one if found == 1 else many} matched your settings in the {when} scan. {best}"
               if picked and found > n else f"{n} new {one if n == 1 else many} matched your settings in the {when} scan.")
    if not n:
        opening = (f"{found} new {one if found == 1 else many} matched your settings in the {when} scan; none looked like "
                   "a good fit." if found else f"No new matches in the {when} scan.")
    closed = [r for r in report.get("closed_roles") or [] if isinstance(r, dict)]
    errors = [str(e) for e in report.get("errors") or []]
    problems = len(report.get("config_problems") or [])
    skipped = (f"boards.json has {problems} malformed entr{'y' if problems == 1 else 'ies'} that "
               f"{'was' if problems == 1 else 'were'} skipped (report.py --sources lists them).") if problems else ""
    shown, extra = roles[:MAX_LISTED], max(0, n - MAX_LISTED)
    gone = one_line("; ".join(f"{r.get('company')} – {r.get('title')}" for r in closed[:15]), 1500)
    failed = one_line(", ".join(e.split(": ")[0].split(":", 1)[-1] for e in errors[:5]), 400) + (" and others" if len(errors) > 5 else "")

    text = [f"Hi {name}," if name else "Hi,", ""]
    if note:
        text += [note, ""]
    text += [opening, ""]
    for i, r in enumerate(shown, 1):
        flags = one_line("; ".join(str(f) for f in r.get("flags") or []), 400)
        text += [f"{i}. {one_line(r.get('company') or '', 120)} – {one_line(r.get('title') or '', 200)}",
                 f"   {detail(r)}" if detail(r) else None,
                 f"   Why: {r['why']}" if r.get("why") else None,
                 f"   Check: {flags}" if flags else None,
                 f"   {web_url(r.get('url')) or '(no usable link)'}", ""]
    if extra:
        text += [f"...and {extra} more in matches.csv in your job-scanner folder.", ""]
    if closed:
        text += [f"No longer posted ({len(closed)}): {gone}", ""]
    if errors:
        text += [f"Didn't load this time, will be tried again next run: {failed}.", ""]
    if skipped:
        text += [skipped, ""]
    text += [FOOTER]
    text = "\n".join(t for t in text if t is not None)

    e = html.escape
    rows = []
    for r in shown:
        flags = one_line("; ".join(str(f) for f in r.get("flags") or []), 400)
        label = f'<b>{e(one_line(r.get("company") or "", 120))}</b> – {e(one_line(r.get("title") or "", 200))}'
        link = web_url(r.get("url"))
        # the link's site is shown beside it, because the email arrives from the person's own address and the
        # link text is the posting's title, which anyone who writes a posting chooses
        host = urllib.parse.urlsplit(link).hostname if link else ""
        shown_link = f'<a href="{e(link, quote=True)}">{label}</a>' + (f' <span style="color:#777">({e(host)})</span>' if host else "")
        rows.append('<li style="margin:0 0 14px">' + (shown_link if link else label)
                    + (f'<br><span style="color:#555">{e(detail(r))}</span>' if detail(r) else "")
                    + (f'<br>Why: {e(r["why"])}' if r.get("why") else "")
                    + (f'<br><span style="color:#8a4b00">Check: {e(flags)}</span>' if flags else "") + "</li>")
    body = [f"<p>{e('Hi ' + name + ',' if name else 'Hi,')}</p>"]
    if note:
        body.append(f"<p>{e(note)}</p>")
    body.append(f"<p>{e(opening)}</p>")
    if rows:
        body.append("<ol>" + "".join(rows) + "</ol>")
    if extra:
        body.append(f"<p>...and {extra} more in matches.csv in your job-scanner folder.</p>")
    if closed:
        body.append(f"<p>No longer posted ({len(closed)}): {e(gone)}</p>")
    if errors:
        body.append(f"<p>Didn't load this time, will be tried again next run: {e(failed)}.</p>")
    if skipped:
        body.append(f"<p>{e(skipped)}</p>")
    body.append(f'<p style="color:#777;font-size:12px">{e(FOOTER)}</p>')
    return subject, text, '<div style="font-family:-apple-system,Segoe UI,Arial,sans-serif;font-size:15px;line-height:1.45">' + "".join(body) + "</div>"


def build_parser():
    p = argparse.ArgumentParser(
        prog="alert.py", description="Email yourself (and show a Mac desktop notification for) the new matches from "
        "the last scan. Each scan is alerted once. Email goes only to alerts.email_to in settings.json.",
        epilog=f"The mail password is read from the {PASSWORD_ENV} environment variable, the Mac Keychain "
        f"item \"{KEYCHAIN_ITEM}\" for the mail server, or the private file {PASSWORD_FILE} in the data folder. It is "
        f"never printed, and it is only sent to a known provider's server or the one named in {SMTP_HOST_ENV}.")
    p.add_argument("--data-dir", metavar="PATH", help="data folder (default: $JOB_SCANNER_DIR, else ~/job-scanner)")
    p.add_argument("--picks", metavar="FILE", help="alert only on the postings in this JSON list, in that order")
    p.add_argument("--note", metavar="TEXT", help="one line to put at the top of the email")
    p.add_argument("--dry-run", action="store_true", help="print the email instead of sending it")
    p.add_argument("--test", action="store_true", help="send a short test email, to check the email setup")
    p.add_argument("--check", action="store_true", help="log in to the mail server without sending anything")
    p.add_argument("--always", action="store_true", help="send even when there is nothing new")
    p.add_argument("--force", action="store_true", help="send even if this scan was already alerted")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except UserError as e:
        print(f"alert.py: {e}", file=sys.stderr)
        return 1
    except (smtplib.SMTPException, OSError) as e:
        # the mail server refused, or the network is down: say so in one line and leave the scan un-alerted
        why = one_line(str(e), 200) or type(e).__name__
        if args.check or args.test:
            print(f"alert.py: couldn't reach or log in to the mail server ({why}).", file=sys.stderr)
        else:
            print(f"alert.py: the email could not be sent ({why}). The scan was not marked as alerted: run alert.py "
                  "again to retry. If a new scan runs first, it carries these postings forward, so the next alert "
                  "still includes them.", file=sys.stderr)
        return 1


def run(args):
    data = data_dir(args.data_dir)
    settings = load_json(data / "settings.json")
    if not isinstance(settings, dict):
        raise UserError(f"No usable settings.json in {data}. Run the skill's setup first.")
    alerts = check_alerts(settings.get("alerts") if isinstance(settings.get("alerts"), dict) else {})
    name = (settings.get("name") or "").split(" ")[0] if isinstance(settings.get("name"), str) else ""

    if args.check:
        recipient(alerts)
        connect(data, alerts).quit()
        print("Mail server login OK.")
        return 0
    if args.test:
        subject = "[Job scanner] Test: alerts are working"
        text = "This is a test from the job scanner on your computer. New matches will arrive like this."
        if args.dry_run:
            print(f"Subject: {subject}\n\n{text}")
        else:
            send(data, alerts, subject, text, f"<p>{html.escape(text)}</p>")
        return 0

    report = load_json(data / "report.json")
    if not isinstance(report, dict):
        raise UserError(f"No usable report.json in {data}. Run scan.py first.")
    report = clean_report(report)
    run_id = report.get("run_id") if isinstance(report.get("run_id"), str) and report.get("run_id") else None
    state = load_json(data / "alert_state.json", {})
    state = state if isinstance(state, dict) else {}
    if run_id and state.get("alerted_run") == run_id and not args.force and not args.dry_run:
        print("This scan was already alerted. Use --force to send it again.")
        return 0
    picks = read_picks(args.picks) if args.picks else None
    roles, dropped = chosen(report, picks)
    if dropped:
        print(f"alert.py: skipped {len(dropped)} pick(s) that aren't postings in this scan's report: "
              + one_line(", ".join(dropped[:5]), 600) + (" and others" if len(dropped) > 5 else ""), file=sys.stderr)
    if picks is not None:
        roles, flagged = without_suspicious(roles)
        if flagged:
            print(f"alert.py: left out {len(flagged)} pick(s) that the scan flagged for hidden characters (treat them "
                  "as suspicious): " + one_line(", ".join(str(r.get("url")) for r in flagged[:5]), 600), file=sys.stderr)
    if picks and not roles and not args.always:
        raise UserError(f"None of the picks in {args.picks} can be sent (each is missing from this scan's report or "
                        "was flagged for hidden characters), so nothing was sent. Write the picks again from "
                        "report.py's output (use --always to send a 'nothing worth sending' email instead).")
    if not roles and not (alerts.get("send_when_nothing_new") or args.always):
        print("Nothing new to alert on.")
        return 0
    subject, text, html_body = compose(report, roles, args.note, name, picked=picks is not None)
    wants_email = bool(alerts.get("email_to"))
    wants_note = bool(alerts.get("desktop_notification", True)) and bool(roles)
    if args.dry_run:
        to = recipient(alerts) if wants_email else "(no email address set, so no email would be sent)"
        if wants_email:
            smtp_host(alerts)  # a mail server the real send would refuse is an error here too
        print(f"To: {to}\nFrom: {alerts.get('email_from') or alerts.get('email_to') or ''}\nSubject: {subject}\n"
              f"(dry run: nothing sent; desktop notification setting: {'on' if wants_note else 'off'}, Mac only)\n\n{text}")
        return 0

    emailed = shown = False
    if wants_email:
        try:
            send(data, alerts, subject, text, html_body)
        except (UserError, smtplib.SMTPException, OSError):
            # Email was wanted and didn't go (no password, a refused login, no network). Leave the scan un-alerted,
            # and mark it so the next scan carries these postings forward.
            if run_id:
                state["failed_run"] = run_id
                try:
                    write_json(data / "alert_state.json", state)
                except OSError:
                    pass
            raise
        emailed = True
    if wants_note:
        shown = notify("Job scanner", subject.replace("[Job scanner] ", ""))
    if not (emailed or shown):
        print("No alert was delivered: alerts.email_to is empty and no desktop notification could be shown "
              "(they are off, or this isn't a Mac). The scan is not marked as alerted.")
        return 0
    if run_id:
        state["alerted_run"] = run_id
        state.pop("failed_run", None)
        write_json(data / "alert_state.json", state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
