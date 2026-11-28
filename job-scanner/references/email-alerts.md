# Email alerts: one-time setup

The scanner emails the user from a mail account to their own address. It needs an app password for that account,
which the user stores on their computer themselves. Claude never sees it: don't ask for it in the chat, and don't
read it back from where it is stored.

Recommend a separate mail account used only for sending these alerts. An app password signs in to the whole
mailbox, not just to sending, so on a dedicated account it protects nothing else. Say plainly what the storage
options below do and don't do: the Keychain item and the private file keep the password from other accounts on the
computer, not from programs running as the user. What keeps it from going anywhere else is in `alert.py`: it sends
the password only to a known provider's mail server (Gmail, Outlook.com, Office 365, iCloud, Fastmail, Yahoo), or
to one other server the user names themselves in the `JOB_SCANNER_SMTP_HOST` environment variable, and the
Keychain item is stored for one server name.

## Gmail (the default)

1. **Settings.** Ask which address the alerts should go to and which mail service it is on. In
   `~/job-scanner/settings.json` set `alerts.email_to` and `alerts.email_from` to that address. The mail server
   fields are already right for Gmail; for anything else see "Other mail providers" below.
2. **App password.** They open https://myaccount.google.com/apppasswords in their browser (2-Step Verification
   has to be on for the Google account), create an app password named "Job scanner", and keep the 16-letter code
   on screen. An app password lets a program sign in to that account's mail, so it should be treated like a
   password. Deleting it on the same page ends access at any time.
3. **Store it.** On a Mac they run this in Terminal themselves and paste the code each of the two times it asks
   (nothing shows while they type or paste, which is normal):

   ```bash
   security add-generic-password -U -a smtp.gmail.com -s job-scanner-email -w
   ```

   That saves it in the Mac's Keychain under the name `job-scanner-email`, for the server `smtp.gmail.com` only
   (with another provider, put its server name after `-a`). `alert.py` looks the password up for the server in
   `alerts.smtp_host`, so a changed server finds nothing.
4. **Test.** Run `python3 <skill>/scripts/alert.py --check` (logs in, sends nothing), then
   `python3 <skill>/scripts/alert.py --test` (sends a short test email). Ask them to confirm it arrived, and to
   check spam the first time.

To remove it later: `security delete-generic-password -s job-scanner-email -a smtp.gmail.com`, and delete the app
password on the Google page.

## Not on a Mac, or the Keychain can't be read

Store the app password in a private file instead. They run:

```bash
(umask 077 && mkdir -p ~/job-scanner && cat > ~/job-scanner/.smtp_password)
```

then paste the code, press Return, and press Ctrl-D. The parentheses keep the private-file setting (`umask`) to
that one command, so files they create later in the same Terminal window are not affected. `alert.py` refuses to
use the file if other accounts on the computer can read it (fix that with
`chmod 600 ~/job-scanner/.smtp_password`). It looks for the password in this order: the
`JOB_SCANNER_SMTP_PASSWORD` environment variable, the Mac Keychain item, then this file.

## Other mail providers

Set `alerts.smtp_host`, `alerts.smtp_port` and `alerts.smtp_security` (`"ssl"` or `"starttls"`; nothing else is
accepted, so the password always travels encrypted). Outlook.com uses `smtp-mail.outlook.com`, port `587`,
`"starttls"`. Most providers need an app password rather than the normal one, and the Keychain item is stored with
the server's name after `-a`.

A server that isn't one of the known providers (`smtp.gmail.com`, `smtp-mail.outlook.com`, `smtp.office365.com`,
`smtp.mail.me.com`, `smtp.fastmail.com`, `smtp.mail.yahoo.com`) is refused until the user names it in the
`JOB_SCANNER_SMTP_HOST` environment variable as well, for example in the cron line or their shell profile. Leave
that step to them: a value in a second place, set by the person, is what stops an edited `settings.json` from
sending the password to someone else's server.

## Running without Claude (optional)

A scheduled task in the Claude app runs only while the app is open. For alerts regardless, the user can add a cron
line themselves (`crontab -e` in Terminal). This one runs at 7:45am on weekdays. Replace `SKILL` with the full path
of this skill's folder (for an installed skill, `$HOME/.claude/skills/job-scanner`), and `/usr/bin/python3` with
the output of `command -v python3` if that is different:

```
45 7 * * 1-5 (/usr/bin/python3 "SKILL/scripts/scan.py" && /usr/bin/python3 "SKILL/scripts/alert.py") >> "$HOME/job-scanner/cron.log" 2>&1
```

Things to tell them:

- This route emails every posting the filters let through, capped at 40 per email, in the report's order: their
  places first, then remote, then the rest of the US, newest first within each. Nothing judges fit, so tighter
  `title_keywords` and `places` matter more. A posting flagged for hidden characters is still listed, with the
  flag beside it, so the person can judge it.
- Run one scan by hand first, so the backlog isn't emailed.
- A cron job may not be able to read the Mac Keychain. If `cron.log` says "No email password found", use the
  private file method above.
- The computer has to be awake at that time. To stop the alerts, delete the line with `crontab -e`.

## If the email doesn't arrive

- `alert.py --check` fails with an authentication error: the app password is wrong or was revoked. Create a new
  one and store it again (the `-U` in the Keychain command replaces the old one).
- `--check` works but nothing arrives: look in spam, and confirm `alerts.email_to` has no typo.
- "This scan was already alerted": each scan is emailed once. `--force` sends it again.
- "No alert was delivered": there is no email address set and no desktop notification could be shown. The scan
  is not marked as alerted, so running `alert.py` again tries again (until a new scan replaces the report).
- "The email could not be sent": the mail server refused or couldn't be reached. The scan is not marked as
  alerted, and it is noted in `alert_state.json`, so the next scan lists those postings again (flagged "whose
  alert couldn't be sent") and the next alert includes them. Running `alert.py` again before that also works.
