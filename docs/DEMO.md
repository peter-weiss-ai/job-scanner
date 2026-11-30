# Demo

One scan on sample data: a request turned into settings, new postings logged to a sheet, and Claude's fit scores for
them. The person and the seven companies are the made-up ones the tests use.
[make_demo_images.py](make_demo_images.py) draws each image from the files in [examples/](../examples/), and a test
fails if an image no longer matches them.

## 1. Describe the search

![settings.json: the roles, places, pay floor, background, must-haves and deal-breakers of a fictional product analyst](images/settings.svg)

The person says what they want in plain language, and Claude Code writes the settings and the schedule. No config
file to edit.

## 2. Scan the boards and keep a record

![matches.csv opened as a sheet: one row per new match with company, title, where, pay, flags and link](images/sheet.svg)

`scan.py` reads the companies' public job boards, filters new postings in code (job type, title, place), flags the
lines that decide fit (years asked, pay, sponsorship, travel, an advanced degree), and adds each match to
`matches.csv`, a running log that opens as a spreadsheet. Postings that close or reopen are tracked too.

## 3. Let Claude judge the fit

![picks.json: four postings with a fit score of 3 or 4 out of 5 and a one-line reason each](images/picks.svg)

Claude reads each new posting against the person's settings and the [scoring rubric](scoring-rubric.md), scores it
from 1 to 5 with one line on why, and the picks scoring 3 and up go out in a single email to the person's own
address. It never applies to anything or contacts anyone.

## Run it yourself

The README's [Quick start](../README.md#quick-start) runs the same flow on the sample data, with nothing sent.
