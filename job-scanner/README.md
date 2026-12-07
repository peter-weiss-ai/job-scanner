# Job scanner: a Claude skill

Tell Claude what kind of job or internship you want once. On the schedule you pick, it checks company job boards
for new postings, keeps the ones that fit you, and tells you about them in Claude, by desktop notification, and by
email if you want. It never applies to anything or contacts anyone for you.

## Install (about 5 minutes)

You need Claude Code: either the Code tab in the Claude desktop app or `claude` in a terminal, and Python 3.9 or
newer. Macs have `python3`; if Terminal says it is missing, macOS offers to install it.

1. Read `SKILL.md` first. It is the set of instructions your Claude Code will follow, with your permissions, so it
   is worth knowing what it asks for (it runs the scripts in `scripts/`, reads job boards and careers pages, and
   emails only your own address).
2. Put this `job-scanner` folder in `~/.claude/skills/`, so you end up with
   `~/.claude/skills/job-scanner/SKILL.md`. In Terminal, from the folder that contains `job-scanner`:

   ```bash
   mkdir -p ~/.claude/skills && cp -R job-scanner ~/.claude/skills/
   ```

3. Open Claude Code (start a new session so it sees the skill) and say: **"Set up my job scanner."**

Claude asks what you're looking for, builds the list of companies to watch, runs a first scan and shows you the
best matches.

To update later, get the new version and read what changed in this folder (for example with `git diff` in the
repository) before copying it over the installed skill. Your settings and history are in `~/job-scanner/`, so
replacing the skill folder doesn't touch them.

## Tuning it for internships

During setup, say you want internships and Claude asks for the rest. These are the settings that matter most:

- **Term:** for example "Summer 2027". Postings for other seasons are dropped.
- **Your level:** undergraduate, master's or PhD. Internships meant for another level are dropped.
- **Your graduation date:** many postings state a graduation window, and Claude checks it against yours for the
  postings it recommends.
- **Field:** a few broad words such as "data", "software", "marketing" or "finance".
- **Where:** "anywhere in the US", a few cities, remote, or a mix. List places in order of preference and the
  results come back in that order.
- **Visa sponsorship:** say if you need it, and Claude flags postings that don't offer it.
- **Rule-outs:** for example PhD-only roles or unpaid roles.

For software, data, AI, hardware, product and quant internships it can also read a public internship list kept
on GitHub (the SimplifyJobs list), which adds postings beyond the companies you name. For other fields the
coverage comes from the companies on your list, so give Claude plenty of them.

The first scan shows the whole backlog, often hundreds of postings. Claude shows you the best 15 to 20 and saves
the rest in `~/job-scanner/matches.csv`, which opens in Excel, Numbers or Google Sheets.

## How often it runs, and how you hear about it

At the end of setup Claude asks how often to check and how to tell you. You can change either at any time:

- "Check every weekday at 7:45am." (A good default for internships: postings fill fast.)
- "Switch my job scan to Fridays only."
- "Email me the new matches." Claude walks you through a one-time email setup: you create a Gmail app password
  and store it on your own computer. You never paste it into the chat.
- "Stop emailing me, just show me in Claude."
- "Pause my job scan."

Scheduled runs need your computer awake and the Claude app open. If you want the email even when Claude is
closed, ask Claude for "the option that runs without Claude".

## Everyday use

- "Run my job scan": check now.
- "Also look for product internships, and drop anything outside Pittsburgh": change what it looks for.
- "Add these companies to my scan: ...": watch more companies.
- "What closed since last week?"

## Good to know

- Your settings and history stay on your computer, in `~/job-scanner/`. Alert emails go only to your own address.
- It reads company job boards hosted on Greenhouse, Ashby, Lever, Workable, Workday and Eightfold. A company that
  runs its own careers site can't be scanned, and Claude tells you when one of yours is in that group.
- The starter list in this package has about 60 well-known employers from nine sectors, for tech, data and AI
  roles. It's optional; Claude offers it during setup if it fits your field.
- Large employers on Workday and Eightfold are searched, not listed in full, so only the first results for each
  search phrase are read (20 per phrase on Workday, 50 on Eightfold).
