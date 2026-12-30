# Architecture

The project splits the work in two. Python scripts do everything that has a right answer: fetching listings,
filtering, parsing requirement lines, remembering what was already reported, and sending the alert. Claude does
the part that needs judgment: turning a person's description into settings, reading the new postings against
their background, scoring fit and writing a short summary. The skill file (`job-scanner/SKILL.md`) is the contract
between the two.

## Data flow

```mermaid
flowchart LR
    trigger["Scheduled task or a chat request"] --> claude["Claude, following SKILL.md"]
    settings[("settings.json")] --> scan
    boards[("boards.json")] --> scan
    claude -- runs --> scan["scan.py"]
    scan -- "GET or POST, JSON only" --> sources["Greenhouse, Ashby, Lever, Workable,<br/>Workday, Eightfold, listing feeds"]
    scan <--> state[("state.json")]
    scan --> out[("report.json, report.md,<br/>matches.csv")]
    claude -- runs --> report["report.py"]
    out --> report
    report -- "one line per posting" --> claude
    claude -- "scores fit 1 to 5, writes" --> picks[("picks.json")]
    picks --> alert["alert.py"]
    out --> alert
    alert -- "SMTP over TLS, one address" --> inbox["The user's inbox"]
    alert -- "on a Mac" --> notice["Desktop notification"]
```

All data files live in the user's data folder (`~/job-scanner/` by default), never in the skill folder, so the
skill can be replaced without touching anyone's history.

## What the code does and what the model judges

| Step | Done by | Why there |
|---|---|---|
| Fetch every board and feed, ten at a time | `scan.py` | Deterministic, and the same every run |
| Decide job type, title match, term, degree level, location | `scan.py` | Rules that can be tested; a model would be slower and less consistent |
| Pull pay, years of experience, degree, travel, graduation and visa lines out of the posting text | `scan.py` | Regular patterns; the lines are kept so the judgment step can read the evidence |
| Remember what was reported and what closed | `scan.py` and `state.json` | Must survive between runs and never depend on a model's memory |
| Read the new postings a page at a time | `report.py` | Keeps a thousand-posting backlog out of the model's context |
| Judge fit against the person's background, score 1 to 5, explain in one line | Claude | Needs reading comprehension and the person's own priorities |
| Decide what needs the person's input | Claude | A judgment call, written into the run summary |
| Send the alert to one address, listing only postings from this scan's report | `alert.py` | The only outward action, kept in code with fixed limits |

Flags such as "asks 8+ yrs" or "may not sponsor visas" come from pattern matching. They are prompts for the
judgment step, not verdicts, and the rubric in [scoring-rubric.md](scoring-rubric.md) says how to use them.

## The life of a posting in state.json

```mermaid
stateDiagram-v2
    [*] --> open: first match (reported as new)
    open --> open: still listed (last_seen moves)
    open --> closed: its board loaded and no longer lists it
    open --> closed_quietly: stopped matching after a settings change
    open --> source_removed: its board was taken out of boards.json
    open --> merged: a feed copy was replaced by the company's own posting
    closed --> open: listed again (reported once more, marked reopened)
    closed_quietly --> open: matches again (reported as new)
    source_removed --> open: the board is added back (quietly)
    merged --> open: the feed still lists it after the board copy closed (reported as new)
    closed --> [*]: forgotten after 180 days
    closed_quietly --> [*]: forgotten after 180 days
    merged --> [*]: forgotten after 180 days
    source_removed --> [*]: forgotten after 180 days
```

A posting whose board failed to load on a run is left exactly as it was. If an alert couldn't be sent,
`alert.py` notes that scan in `alert_state.json`, and the next scan lists its postings that are still open again,
marked `carried_over`, so the next alert includes them; nothing in `state.json` changes for that. In `state.json` a
quietly closed posting has `status: "closed"` with `closed_reason: "settings_changed"`; a normal close has
`closed_reason: "not_listed"`. Postings are keyed by their link with tracking parameters, `www.` and any `/apply`
suffix removed, so the same job linked two ways is one posting.

## Endpoints

| System | Request | Status |
|---|---|---|
| Greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true` | Official, public Job Board API |
| Ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true` | Official, public posting API |
| Lever | `GET https://api.lever.co/v0/postings/{board}?mode=json` | Official, public postings API |
| Workable | `GET https://apply.workable.com/api/v1/widget/accounts/{account}?details=true` | The public listing behind Workable's embeddable jobs widget, one request per board |
| Workday | `POST https://{host}/wday/cxs/{tenant}/{site}/jobs` (a search), then `GET` of each matching posting | The JSON the career site's own pages load; Workday doesn't publish it as an API |
| Eightfold | `GET https://{host}/api/apply/v2/jobs?domain=...&query=...` (a search), then `GET` of each matching posting | The JSON the career site's own pages load; Eightfold doesn't publish it as an API |
| Listing feed | `GET` of a JSON array, such as the SimplifyJobs internship list on `raw.githubusercontent.com` | A public file kept by a community project |

Every request carries the client name `job-scanner/1.0` (the `JOB_SCANNER_CONTACT` environment variable adds the
person's own contact; nothing else is sent), has a timeout for each network read (60 seconds for a board, 120 for
a listing feed, 20 for a `find_boards.py` lookup) and a 300-second limit on a whole response, checked between
reads, accepts only `http` and `https`, and refuses responses over 100 MB. A redirect is followed only to `http`
or `https`, never from `https` down to `http`, and to a host other than the one first asked only when every
address that host resolves to is public (not loopback, private, link-local, reserved or multicast), so a board
can't send the scanner to this computer or the local network.

A Workday or Eightfold board takes many requests, so they are spaced out, and the search phrases are capped at
six. Workday counts requests for a whole server group (`wd1`, `wd5` and so on), not for each company, so the
boards of one group are read one after another with two seconds between requests, while other groups and systems
are read alongside. An Eightfold site is a group of its own, with half a second between requests. After an HTTP
429 ("too many requests") the whole group stays quiet for 45 seconds, then for 90 after a second one; a third
ends it for that run, and the group's remaining boards are not asked. A board counts as failed for the run if its
group ends that way, if it answers a request with HTTP 403 (the scanner stops there and then), or if it takes
more than 600 seconds from its turn, so it is never treated as loaded with only part of its jobs. When a Workday
posting can't be opened for another reason, the board's other postings are still reported, but nothing from that
board is closed that run. `find_boards.py` uses the same three official endpoints to look a company up by name,
with a short pause between requests.

## Files

| File | Role |
|---|---|
| `job-scanner/scripts/scan.py` | Settings checks, the five board readers and the feed reader, filters, requirement parsing, the state diff, report and CSV |
| `job-scanner/scripts/report.py` | Paged views of `report.json`: counts, groups, text search, details, closed postings, sources |
| `job-scanner/scripts/alert.py` | The email and Mac notification, the once-per-scan guard, the mail-server check and password lookup |
| `job-scanner/scripts/find_boards.py` | Edits `boards.json`: name lookup with confirmation, links, merge, remove, list |
| `job-scanner/scripts/shared.py` | The HTTP getter, atomic writes, JSON loading with one-line errors, link and text cleaning, hidden-character removal |
| `job-scanner/SKILL.md` | What Claude does in setup, in a run, and the ground rules |
