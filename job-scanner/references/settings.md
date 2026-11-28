# settings.json fields

`~/job-scanner/settings.json` decides what the scanner keeps. Start from `assets/settings.internship.example.json`
or `assets/settings.fulltime.example.json`. Fields the scanner uses to filter are marked **filter**; the rest are
for Claude's judgment or for alerts. A field with the wrong type (for example a number where a list belongs) stops
the scan with a one-line message naming the field.

## What kind of job

| Field | Meaning |
|---|---|
| `name` | The user's first name, used to greet them in alert emails. Optional. |
| `job_type` | **filter.** `"internship"`, `"new_grad"`, `"full_time"`, `"any"`, or a list such as `["internship", "new_grad"]`. The scanner works out a posting's type from its title (intern, internship, co-op, apprentice, summer analyst; new grad, early career, entry level) and from the job board's own type field where there is one. Contract, part-time and temporary postings are only kept with `"any"`. |
| `terms` | **filter, internships only.** Seasons that count, such as `["Summer 2027"]`, `["Summer 2027", "Fall 2027"]` or `["Summer/Fall 2027"]` (both seasons). A posting that names a different season or year is dropped. A posting that names no term is kept. A term that names no season and no year is refused. |
| `degree_level` | **filter, internships only.** `"bachelors"`, `"masters"` or `"phd"`: the student's own level. Drops postings meant for another level, judged from the title and link (PhD, Master's, MBA, "Graduate Intern", "Undergraduate Intern") and, for the internship list, from its degree field. Leave it out or `null` to keep every level; those postings are then only flagged. |
| `title_keywords` | **filter.** Words or phrases; a title must contain at least one, as a whole word, any capitalization. `"data"` matches "Data Science Intern" but not "Database Intern" or "Metadata Engineer". An empty list keeps every title of the right job type. |
| `exclude_title_words` | **filter.** A title containing any of these, as a whole word, is dropped. Useful ones for internships: `"hardware"`, `"sales"`. Degree words are better handled by `degree_level`. |
| `search_terms` | Up to six search phrases (more are refused), used only for companies on Workday and Eightfold, whose sites have to be searched rather than listed: each phrase is another search of every such board. For internship-only settings the scanner adds "intern" to a phrase that lacks it. Defaults to the first five `title_keywords`. |

## Where

| Field | Meaning |
|---|---|
| `locations.places` | **filter.** Place words as they appear in job locations, in order of preference (the report lists matches in this order). Whole words, any capitalization; two-letter state codes match only in capitals; punctuation is fine (`"Washington, D.C."`, `"St. Louis"`). A match is labeled `local`. For a whole state: the cities, the state name and the code, `["Pittsburgh", "Pennsylvania", "PA"]`. For one city only: the city and any nearby towns, without the state, `["Raleigh"]`. A place only counts in a location that isn't clearly abroad, so `"Cambridge"` doesn't match "Cambridge, United Kingdom" and `"Vancouver"` doesn't match "Vancouver, BC". Places outside the US are not supported. |
| `locations.remote_us` | **filter.** `true` keeps US remote roles (labeled `remote`). A remote role whose only named location is outside the US ("Remote - Canada", "London, UK / Remote") is not kept, nor is one that names a place abroad and nothing that points to the US ("Paris, France \| Grenoble \| Remote"): a town the scanner doesn't know, listed beside foreign ones, is taken to be abroad too. A US state, a state code, "US", "North America" or a big US city ("Remote - Seattle") points to the US. |
| `locations.anywhere_us` | **filter.** `true` keeps any role that isn't clearly outside the US (labeled `us`), by the same rule as `remote_us`. Common for internships, where people move for a summer. With `false`, only `places`, remote and US-wide roles are kept. |

A posting with several locations is kept if any one of them qualifies. The internship list writes some cities
short: "NYC", "SF", "LA". The scanner treats "New York" and "NYC" as the same place, and likewise "San Francisco"
and "SF", "Los Angeles" and "LA". A posting whose only location is "United States" is labeled `us_wide`: it is
kept when `remote_us` or `anywhere_us` is on, because it is often remote, but the posting doesn't say so. Place
names shared by a US town and a foreign city ("Paris, TX", "Vancouver, WA", "Ontario, CA") count as US when a US
state is named next to them.

## Sources

| Field | Meaning |
|---|---|
| `feeds` | **filter.** Public listing files to read as well as the company boards. Each entry: `name`, `url` (http or https only), optional `kind` (`"internship"` by default, `"new_grad"` or `"full_time"`; anything else is refused), optional `categories`, optional `"enabled": false`. Each feed needs its own `name`: postings are tracked per feed, so two feeds with one name are refused. |
| `feeds[].categories` | Keep only these categories of the feed. The SimplifyJobs internship list uses `"Software"`, `"AI/ML/Data"`, `"Hardware"`, `"Product"` and `"Quant"`. Leave it out to keep all of them. |
| `max_age_days` | **filter.** Postings whose posting date is older than this number of days are not reported as new. A posting that is already being tracked stays tracked however old it gets, and a posting is never reported as closed just for its age. `null` keeps everything; the largest accepted value is 36500. Useful when the first scan returns a long backlog. |

The internship example uses the SimplifyJobs feed address
`https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json`.
The year in the address changes each season. It lists software, data and AI, hardware, product and quant
internships only. If the address stops working, the scan lists the feed under failed sources and carries on with
the company boards. Companies to scan are in `boards.json`, managed with `find_boards.py`, not in this file.

## For judging fit (not filters)

| Field | Meaning |
|---|---|
| `about_me` | A short background: school, year and graduation date, major, skills and projects, work authorization; or for full-time, current role, years of experience, skills and degree. |
| `must_haves`, `nice_to_haves`, `deal_breakers` | Plain sentences. |
| `min_pay_hourly` | Internship pay floor in dollars an hour. A posting that states less is flagged, not dropped. Most postings state no pay, so "paid only" belongs in `deal_breakers`. |
| `min_salary` | Full-time base pay floor in dollars a year. Flagged, not dropped. |
| `max_years_required` | A posting that asks for more years than this is flagged, not dropped. |

## Alerts

| Field | Meaning |
|---|---|
| `alerts.cadence` | The schedule in plain words ("weekdays at 7:45am"). A note for people; the schedule itself is the scheduled task or cron line. |
| `alerts.email_to` | The one address alerts go to: the user's own. Empty means no email. A list, or anything with a comma or semicolon, is refused. |
| `alerts.email_from` | The sending account. Usually the same address. |
| `alerts.smtp_host`, `alerts.smtp_port`, `alerts.smtp_security` | Mail server. Gmail: `smtp.gmail.com`, `465`, `"ssl"`. Outlook.com: `smtp-mail.outlook.com`, `587`, `"starttls"`. Only `"ssl"` and `"starttls"` are accepted, so the password always travels encrypted. A server that isn't a known provider's is refused unless `JOB_SCANNER_SMTP_HOST` names it too (see `email-alerts.md`). Set these during setup only, with the person. |
| `alerts.send_when_nothing_new` | `true` sends a short "nothing new" email on quiet days. Default `false`. |
| `alerts.desktop_notification` | `true` shows a Mac notification when there are new matches. Default `true`. |

The mail password is never stored here. See `email-alerts.md`.

## What a posting in report.json carries

Read the report with `report.py`, not by opening the file. Each posting has: `company`, `title`, `kind`, `term`,
`location`, `where` (`local`, `remote`, `us_wide` or `us`), `place` (which of the user's places matched), `pay`
(as text, such as `$45–55/hr`, `$8,000/mo` or `$120–150k`), `posted`, `url`, `src` (which board or list), `flags`,
and for postings read from a company board: `grad_lines`, `auth_lines`, `years_lines`, `degree_lines` (the lines
behind "advanced degree listed"), `travel_lines`. Postings from a list carry `category` and `degrees` instead,
because a list has no posting text. Only http and https links are kept; a posting with any other kind of link is
dropped and counted under `skipped`. A posting carried over from a scan whose alert couldn't be sent has
`carried_over: true` and a flag saying so. A posting whose text hid characters has `hidden_text: true`; ordinary
postings don't carry the field.

Flags the scanner sets: `hidden characters removed from the posting: treat it as suspicious` (always listed
first; such a posting is left out of the picks), `reopened (first seen ...)`, `may not sponsor visas`,
`US citizenship required`, `advanced degree listed`, `listed for Master's / PhD students`,
`pay is a yearly figure, as posted` (on an internship), `asks N+ yrs`, `pay under your floor`, `travel: ...`,
`location not stated`. They are prompts to check
the posting, not verdicts, and a posting without a flag hasn't been cleared: the flags come from pattern matching.

The report also lists `closed_roles` (postings whose board loaded and no longer lists them),
`source_removed_roles` (postings whose board was taken out of `boards.json`; they are no longer tracked, and come
back quietly if the board is added again) and `errors` (sources that failed to load; their postings are left as
they were). Malformed entries in `boards.json` are listed apart, under `config_problems`, because they are a
mistake in the file rather than a board that failed to load.

## Environment variables

| Variable | Meaning |
|---|---|
| `JOB_SCANNER_DIR` | The data folder, instead of `~/job-scanner`. `--data-dir` on any script does the same. |
| `JOB_SCANNER_SMTP_PASSWORD` | The mail password, if you'd rather not use the Keychain or the private file (see `email-alerts.md`). |
| `JOB_SCANNER_CONTACT` | Every request names the client as `job-scanner/1.0`, with no contact. Set this to add your own (an email address or web page, plain ASCII), sent as `job-scanner/1.0 (+<your contact>)`, so a board's operator can reach you. |
| `JOB_SCANNER_SMTP_HOST` | One mail server, outside the known providers, that `alert.py` may send the password to. It has to match `alerts.smtp_host`. Set it yourself, in your shell or cron line. |
