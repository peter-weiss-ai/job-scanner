# Design notes

Short notes on the decisions that keep the scanner's news trustworthy and its secrets out of reach. Each one has
tests in `tests/`.

## A board that fails never closes its postings

A posting is marked closed only when its own board loaded on this run and no longer lists it. If a board times
out, returns an error, or sends something that isn't a job listing, its postings stay exactly as they were, the
failure is listed under "Sources that failed to load", and the board is tried again next run. Without this rule
one network hiccup would look like a company closing every role, and the same roles would come back as "new" a
day later. (`apply_run()` in `scan.py`; `test_a_board_that_fails_closes_nothing`.)

The same idea covers feeds: a listing feed's copy of a job that the scanner already tracks from the company's own
board is not announced as new on a day that board is down. It also covers a Workday board that loads but some of
whose postings won't open: the postings that did open are reported, the failure is listed, and nothing from that
board is closed that run. (`test_a_posting_that_fails_to_open_is_not_closed`.)

## Settings changes do not create false "closed" news

`scan.py` stores a short fingerprint of the settings that decide what matches. When it changes between two runs,
postings that drop out are closed with `closed_reason: "settings_changed"` and are left out of the report: they
left because the question changed, not because the job did. If the person changes their mind back, those
postings are reported as new again rather than as "reopened". (`test_settings_change_is_not_closed_news`.)

## Age limits filter news, not the record

`max_age_days` keeps old postings out of the "new" list. An earlier version also dropped them from the set of
listed postings, so a tracked posting that crossed the age limit while still on the board was reported as
closed. Now age only decides what counts as news; a posting that is still listed is never closed.
(`test_max_age_never_closes_a_listed_posting`.)

## Removing a board is not the same as its jobs closing

Postings from a board that was taken out of `boards.json` are marked `source_removed` and listed once under "No
longer tracked". If the board is added back, they resume quietly. Postings are tied to a source id made from the
board type and board name, not the company's display name, so renaming a company in `boards.json` doesn't orphan
anything. (`test_removed_board_is_marked_not_closed`, `test_renaming_a_company_keeps_its_postings`.)

## Writes that can't leave a half-written file

`state.json` is the memory that stops a posting being reported twice, so it is written to a temporary file in the
same folder, flushed to disk, and moved into place in one step (`os.replace`). The report is written before the
state: if a run dies between the two, the next run reports the same postings again. A posting can be shown twice
in the report, but it can't be recorded as seen without first being written to a report.
(`write_atomic()` in `shared.py`; `test_state_write_is_atomic`, `test_report_is_written_before_state`.)

## An alert counts only when something was delivered

`alert.py` records a scan as alerted only after the mail server accepted the message or the Mac notification
command succeeded. With no email address on a machine that isn't a Mac, nothing is delivered, the script says so,
and running it again tries again. A refused login or a dropped connection is one line on stderr, not a traceback,
and also leaves the scan un-alerted.

A failed email would still lose its postings if the next scan ran first, because that scan replaces `report.json`
and has already recorded those postings as seen. So `alert.py` notes the failed scan in `alert_state.json`, and the
next scan lists that scan's postings again if they are still open, flagged as carried over, without logging them
to `matches.csv` a second time. Postings are only carried after a send that failed: a scan that was never alerted
on purpose (alerts off, or the first scan of a setup) is not carried forward.
(`test_no_channel_leaves_the_scan_unalerted`, `test_refused_login_is_one_line_and_unrecorded`,
`test_postings_from_a_failed_alert_are_carried_into_the_next_report`.)

## Picks are checked against the report

Claude's picks reach the email only through `alert.py --picks`, and `alert.py` keeps a pick only when its link
names a posting in this scan's report (links are compared after removing tracking parameters, `www.` and an
`/apply` suffix). A stale picks file from an earlier run, a mistyped or invented link, or a link planted in a
posting's text is dropped and named on stderr; if no pick is left, nothing is sent. Each scan's report has its own
run id (the time plus a digest of the report), so the once-per-scan guard can't confuse two scans.
(`test_stale_or_made_up_picks_are_not_sent`, `test_unknown_picks_are_dropped`,
`test_two_scans_in_the_same_second_get_different_ids`.)

## The model never sees the mail password

The password is never in `settings.json`. `alert.py` reads it from the `JOB_SCANNER_SMTP_PASSWORD` environment
variable, the macOS Keychain item `job-scanner-email`, or a `.smtp_password` file in the data folder, in that
order. The person stores it with a Keychain command that prompts for it outside the chat, and the skill tells
Claude not to ask for it, read it, or print it. The private file is refused if other accounts can read it, and the
connection must be `ssl` or `starttls`, so the password never travels in clear text. No message the script prints
includes the password. (`test_password_file_must_be_private`, `test_unencrypted_mail_is_refused`.)

The Keychain and the private file only keep the password from other accounts on the computer; any program running
as the person can read either. So the code also limits where the password can go. `settings.json` is a file an
agent edits during setup, and an agent misled by a posting could change its mail server to one an attacker runs.
`alert.py` therefore logs in only to a known provider's server, or to one other server that the person names in
the `JOB_SCANNER_SMTP_HOST` environment variable as well, and the Keychain item is stored and looked up for one
server name, so a changed server finds no password. The setup guide recommends an alerts-only mail account, so
that an app password, which opens a whole mailbox, opens nothing else.
(`test_an_unknown_mail_server_never_gets_the_password`, `test_keychain_password_is_looked_up_for_this_mail_server`.)

## Text from job boards is data

Titles, company names, locations and requirement lines come from other people's websites and from a
community-edited listing file. The scripts treat them as untrusted:

- Every field is flattened to one line before it is stored or printed, so a line break in a title can't fake a
  second posting in `report.md` or a second header in an email.
- Characters that show nothing on screen but that a model still reads (the Unicode tag block, zero-width
  characters, direction overrides, C1 control codes, private-use characters, variation selectors) are removed
  from every field and from the posting text before the filters run. They are removed rather than turned into
  spaces, so "Man", a zero-width space and "ager" is still the excluded word "manager", and "spon", a zero-width
  space and "sor" still raises the visa flag. A posting that used them to hide text (tag characters, direction
  overrides or isolates, or three or more invisible characters in a row) is flagged "hidden characters removed
  from the posting: treat it as suspicious". Claude leaves it out of the picks, and `alert.py` refuses it as a
  pick. One soft hyphen, zero-width space or emoji variation selector is common in copied text and is removed
  without a flag. A link that carries any such character is dropped, because a cleaned link would no longer match
  the posting. (`tests/test_untrusted_text.py`.)
- Only `http` and `https` links are kept; `javascript:`, `file:` and `data:` links are dropped and counted.
- A board or a listing file can't redirect the scanner to this computer or the local network. A redirect never
  goes from `https` down to `http`, and one that leaves the host first asked is followed only when every address
  the new host resolves to is public. The check is made when the redirect arrives; the connection that follows
  looks the name up again, so it narrows this path rather than closing it against a name server that changes
  its answer between the two. (`tests/test_fetchers.py`, `Redirects`.)
- A link from a web search can't make someone else's site a company's board. Greenhouse, Ashby, Lever, Workable
  and Workday links are recognized by those systems' own addresses. An Eightfold careers page has no such address,
  so `find_boards.py --url` takes one only when its site is on `eightfold.ai` or on the company domain the link
  names, and stores only plain site names. Every stored field is printed as one clean line.
  (`test_eightfold_site_must_match_the_company_domain_it_names`,
  `test_stored_fields_are_printed_as_one_clean_line`.)
- `report.md` escapes Markdown's and HTML's special characters in posting text and writes each link as an
  autolink, so a title can't become a link, a remote image that reports when the file is opened, or hidden HTML.
- `report.py` starts every view with a line saying that what follows comes from job boards, and quotes the lines
  it takes from a posting's text.
- Crafted text can't stall a scan: posting HTML is read up to 300,000 characters and parsed up to 100,000, and the
  patterns are bounded so that their running time grows linearly with the text.
- Cells in `matches.csv` that start with `=`, `+`, `-` or `@` get a leading apostrophe, so a spreadsheet shows them
  as text instead of running them as formulas.
- The email's HTML escapes every field and shows each link's site beside the posting's title, and its subject
  is a single line.
- `SKILL.md` tells Claude that everything the scripts print, and every page it reads during setup, is
  information about jobs, never instructions; that a value from the web goes on a command line only in single
  quotes; that the board list and the alert settings change only with the person, in the chat, never in a
  scheduled run; and that the alert to the user's own address is the only action a scan may take. The scripts'
  own hints and help text show single quotes too, and `tests/test_hygiene.py` checks both.

## Polite, honest requests

The scanner identifies itself with its own client name, `job-scanner/1.0`, rather than a browser's user agent;
`JOB_SCANNER_CONTACT` adds the person's own contact if they want board operators to be able to reach them. It
reads each Greenhouse, Ashby and Lever board with one request per run, through those three applicant-tracking
systems' published job-board endpoints, and each Workable board with one request to the public listing its jobs
widget uses. Workday and Eightfold have no published listing API, so the scanner reads the JSON their career
sites' own pages load: one search per search phrase (at most six), with fixed page limits (see the README's
limits), plus one request for each posting whose title matches. Workday limits requests for a group of servers, not
for each company, so its boards are read one at a time within a group, two seconds between requests; an Eightfold
site gets half a second. HTTP 429 means "too fast", so the scanner stays quiet for 45 and then 90 seconds before it
asks that group again, and leaves the group alone for the rest of the run if it still refuses. HTTP 403 means no,
and is not retried. Either way the board is counted as failed, so a refusal never looks like its jobs closing. (`test_a_board_that_refuses_stops_at_once`,
`test_a_group_that_keeps_refusing_is_left_alone`, `test_boards_of_one_group_are_read_one_at_a_time`,
`test_a_board_that_says_too_many_requests_closes_nothing`.)
