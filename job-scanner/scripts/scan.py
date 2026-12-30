#!/usr/bin/env python3
"""Job scanner: checks company job boards (and optional listing feeds) for postings that match settings.json, and
reports the ones that are new since the last run.

Data folder: ~/job-scanner (or --data-dir PATH, or the JOB_SCANNER_DIR environment variable)
  settings.json  what to look for (fields are explained in references/settings.md)
  boards.json    company job boards to scan (find_boards.py adds to it)
  state.json     every matching posting seen so far, so each one is reported once
  report.json    the latest run: new_roles, closed_roles, errors (report.md is the same thing, readable)
  matches.csv    running log of every match, newest at the bottom

After a scan, report.py shows the results a page at a time.
Only the Python 3 standard library is used (Python 3.9 or newer).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import contextlib
import copy
import csv
import datetime as dt
import hashlib
import html
import json
import math
import re
import sys
import threading
import time
import urllib.error
import urllib.parse

from shared import (HIDDEN_FLAG, UserError, data_dir, get, hides_text, load_json, norm_url, one_line, strip_hidden,
                    user_agent, web_url, why_failed, write_atomic, write_json)

WORKERS = 10  # boards read at the same time
WORKDAY_PAGE = 20  # Workday returns at most 20 results per search; one page is read for each search term
EIGHTFOLD_PAGE, EIGHTFOLD_MAX = 10, 50  # Eightfold: pages of 10, at most 50 results for each search term
MAX_SEARCH_TERMS = 6  # search phrases for Workday and Eightfold; each one is another round of requests to every board
EIGHTFOLD_PAUSE = 0.5  # seconds between two requests to one Eightfold board, which takes many requests
WORKDAY_PAUSE = 2  # the same for Workday, counted over every board on one server group (see ServerGroup)
RATE_LIMIT_WAITS = (45, 90)  # seconds to stay quiet after "too many requests" (HTTP 429); used up once per run
REFUSED = (403, 429)  # a board that still answers with these is refusing the scanner: nothing more is asked of it
HTML_LIMIT = 300_000  # characters of a posting's HTML that are read; real postings are a few thousand
PARSE_LIMIT = 100_000  # characters of a posting's text that the pay and requirement patterns read
PRUNE_AFTER_DAYS = 180  # a posting that closed this long ago is forgotten, so state.json doesn't grow for ever
SOURCE_DEADLINE = 600  # seconds one Workday or Eightfold board may take in all; past it the board counts as failed
MAX_AGE_LIMIT = 36500  # the largest max_age_days accepted (100 years)
JOB_TYPES = ("internship", "new_grad", "full_time", "any")
FEED_KINDS = ("internship", "new_grad", "full_time")


def as_list(v):
    return [v] if isinstance(v, str) else list(v or [])


def words_re(words):
    """One pattern for a list of plain words or phrases, matched as whole words, any capitalization."""
    parts = [re.escape(w.strip()) for w in words if isinstance(w, str) and w.strip()]
    return re.compile(r"(?<![a-z])(?:" + "|".join(parts) + r")(?![a-z])", re.I) if parts else None


# ---------- what kind of job a posting is ----------
INTERN_RE = re.compile(r"\bintern(s|ship|ships)?\b|\bco-?op\b|\bapprentice(ship)?\b|\bextern(ship)?\b|"
                       r"\bsummer (analyst|associate)\b|\bstudent (researcher|intern|worker|assistant|trainee|program)\b|"
                       r"\bworking student\b", re.I)
NEWGRAD_RE = re.compile(r"new grad|university grad|recent grad|early[- ]career|entry[- ]level|campus hire|"
                        r"graduate (program|scheme|rotation)|rotational program|\bclass of 20\d\d\b", re.I)
OTHER_TYPE_RE = re.compile(r"\bcontract(or)?\b|\btemporary\b|\btemp\b|part[- ]time|\bhourly\b|\bseasonal\b|\bfreelance\b", re.I)
# a senior title, or a job running an internship program, is not an internship ("Staff Analyst - Condo, Co-op")
SENIOR_RE = re.compile(r"\b(senior|sr|staff|principal|director|head of|vp|vice president|chief)\b", re.I)
NOT_INTERN_RE = re.compile(r"\bintern(ship)?s? (program|recruit|coordinat)|\b(university|campus|early[- ]career) recruit", re.I)


def job_kind(title, ats_type=""):
    """'internship', 'new_grad', 'full_time' or 'other' (contract, part-time, temporary)."""
    title = title or ""
    ats = re.sub(r"[^a-z]", "", (ats_type or "").lower())
    by_title = INTERN_RE.search(title) and not SENIOR_RE.search(title) and not NOT_INTERN_RE.search(title)
    if by_title or ats.startswith("intern"):
        return "internship"
    if NEWGRAD_RE.search(title):
        return "new_grad"
    if OTHER_TYPE_RE.search(title) or ats in ("contract", "contractor", "temporary", "parttime", "temp"):
        return "other"
    return "full_time"


# ---------- which term an internship is for ----------
SEASONS = {"spring": "spring", "summer": "summer", "fall": "fall", "autumn": "fall", "winter": "winter"}
SEASON_RE = re.compile(r"\b(spring|summer|fall|autumn|winter)\b", re.I)
YEAR_RE = re.compile(r"\b(20[2-3]\d)\b|'(\d\d)\b")
_S = r"(?:spring|summer|fall|autumn|winter)"
TERM_GROUP_RE = re.compile(rf"\b({_S}(?:\s*(?:/|&|,|-|and|or)\s*{_S})*)\s*,?\s*(?:(20[2-3]\d)|'(\d\d))\b", re.I)


def term_mentions(text):
    """Every season and every year named in the text, as two sets."""
    seasons = {SEASONS[s.lower()] for s in SEASON_RE.findall(text or "")}
    years = {int(a) if a else 2000 + int(b) for a, b in YEAR_RE.findall(text or "")}
    return seasons, years


def term_pairs(text):
    """Explicit season-and-year mentions: "Fall 2026 / Summer 2027" -> {("fall", 2026), ("summer", 2027)}."""
    out = set()
    for seasons, y4, y2 in TERM_GROUP_RE.findall(text or ""):
        for s in SEASON_RE.findall(seasons):
            out.add((SEASONS[s.lower()], int(y4) if y4 else 2000 + int(y2)))
    return out


def parse_terms(terms):
    """Every (season, year) pair the wanted terms name, sorted so the result never depends on set order:
    ["Summer/Fall 2027"] -> [("fall", 2027), ("summer", 2027)]; "Summer" alone -> ("summer", None)."""
    out = set()
    for t in terms:
        if not t.strip():
            continue
        pairs = term_pairs(t)
        if not pairs:
            seasons, years = term_mentions(t)
            if not seasons and not years:
                raise UserError(f'settings.json: the term {one_line(t, 60)!r} names no season or year (write it like "Summer 2027").')
            pairs = {(s, y) for s in sorted(seasons) or [None] for y in sorted(years) or [None]}
        out |= pairs
    return sorted(out, key=lambda p: (p[1] or 0, p[0] or ""))


# ---------- which students an internship is for ----------
PHD_T_RE = re.compile(r"\bph\.?\s?d\b|\bdoctoral\b|\bpostdoc", re.I)
MASTERS_T_RE = re.compile(r"\bmaster[’']?s\b|\bmba\b|\bgraduate\b|\bgrad (student|intern)", re.I)
NOT_GRAD_LEVEL_RE = re.compile(r"\b(new|recent|college|university|high school) graduates?\b|\bgraduate (program|scheme|rotation)", re.I)
UNDERGRAD_T_RE = re.compile(r"\bundergrad(uate)?s?\b|\bbachelor[’']?s?\b", re.I)


def level_of(word):
    w = (word or "").lower() if isinstance(word, str) else ""
    for key, level in (("undergrad", "bachelors"), ("bachelor", "bachelors"), ("master", "masters"), ("mba", "masters"),
                       ("ph", "phd"), ("doctor", "phd"), ("associate", "associates")):
        if key in w:
            return level
    return None


# ---------- where a job is ----------
WORKPLACE_ONLY_RE = re.compile(r"(in[- ]?office|on[- ]?site|hybrid|remote|flexible|office|multiple locations|various)", re.I)
REMOTE_RE = re.compile(r"\bremote\b|\banywhere\b|\bdistributed\b|work from home|\bwfh\b", re.I)
US_RE = re.compile(r"united states|\bU\.?S\.?A?\b|\bnorth america\b|\bamericas\b|\bn?amer\b|\bnationwide\b", re.I)
STATE_CODE_RE = re.compile(r"(?:,|\s-)\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|"
                           r"NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b")
STATE_NAME_RE = re.compile(
    r"\b(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|"
    r"indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|"
    r"nebraska|nevada|new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|"
    r"pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|"
    r"wisconsin|wyoming|nyc|bay area|silicon valley)\b", re.I)
CANADA_RE = re.compile(r"(?i:\b(canada|ontario|quebec|québec|british columbia|alberta|manitoba|saskatchewan|nova scotia)\b)|"
                       r",\s*(ON|QC|BC|AB|MB|SK|NS)\b")
# "Ontario, CA" is a city in California; "Toronto, Ontario, CA" is not
ONTARIO_CALIFORNIA_RE = re.compile(r"\s*(?i:ontario)\s*,\s*(?:CA\b|(?i:california)\b)")
CANADA_CITY_RE = re.compile(r"\b(toronto|vancouver|montreal|montréal|ottawa|calgary|edmonton|mississauga|kitchener|waterloo)\b", re.I)
NONUS_RE = re.compile(
    r"\b(london|uk|u\.k|united kingdom|england|scotland|edinburgh|manchester|ireland|dublin|germany|berlin|"
    r"munich|hamburg|frankfurt|france|paris|netherlands|amsterdam|belgium|brussels|luxembourg|switzerland|zurich|zürich|geneva|"
    r"austria|vienna|spain|madrid|barcelona|portugal|lisbon|italy|milan|rome|sweden|stockholm|denmark|copenhagen|norway|oslo|"
    r"finland|helsinki|poland|warsaw|krakow|kraków|czech|prague|hungary|budapest|romania|bucharest|bulgaria|sofia|serbia|"
    r"belgrade|croatia|greece|athens|ukraine|kyiv|estonia|tallinn|lithuania|latvia|turkey|istanbul|israel|tel aviv|tbilisi|"
    r"uae|dubai|abu dhabi|saudi|riyadh|qatar|doha|egypt|cairo|nigeria|lagos|kenya|nairobi|south africa|johannesburg|cape town|"
    r"india|bengaluru|bangalore|hyderabad|pune|chennai|mumbai|delhi|noida|gurgaon|gurugram|pakistan|bangladesh|sri lanka|"
    r"singapore|japan|tokyo|osaka|korea|seoul|china|shanghai|beijing|shenzhen|hong kong|taiwan|taipei|vietnam|hanoi|"
    r"ho chi minh|thailand|bangkok|indonesia|jakarta|malaysia|kuala lumpur|philippines|manila|australia|sydney|melbourne|"
    r"brisbane|new zealand|auckland|brazil|sao paulo|são paulo|argentina|buenos aires|colombia|bogota|bogotá|chile|santiago|"
    r"peru|lima|costa rica|uruguay|emea|apac|latam|europe|european union|asia)\b|(?<!new )\bmexico\b", re.I)
# foreign names that are also US towns: with a US state next to them they count as US
AMBIGUOUS_RE = re.compile(r"paris|dublin|manchester|athens|rome|lima|santiago|sofia|geneva|milan|vienna|cairo|berlin|peru|"
                          r"chile|london|melbourne|sydney|hamburg|frankfurt|madrid|lisbon|warsaw|prague|oslo|stockholm|"
                          r"copenhagen|helsinki|belgrade|brussels|manila", re.I)
# the largest US cities and the Bay Area tech towns, which postings often name without a state ("Remote - Seattle");
# only a sign that a list of places includes the US, never a preferred place
US_CITY_RE = re.compile(
    r"\b(new york|los angeles|chicago|houston|phoenix|philadelphia|san antonio|san diego|dallas|fort worth|san jose|"
    r"austin|jacksonville|columbus|charlotte|indianapolis|san francisco|seattle|denver|nashville|el paso|boston|"
    r"portland|las vegas|detroit|memphis|louisville|baltimore|milwaukee|albuquerque|tucson|fresno|sacramento|"
    r"atlanta|miami|raleigh|minneapolis|pittsburgh|salt lake city|brooklyn|manhattan|oakland|palo alto|"
    r"mountain view|menlo park|sunnyvale|santa clara|redwood city|cupertino)\b", re.I)


PIECES_RE = re.compile(r"[|;/]|\s(?:or|and)\s", re.I)  # "Pittsburgh, PA or London, UK" is two places


def is_foreign(part):
    """True when one location clearly isn't in the United States."""
    if US_RE.search(part):
        return False
    if ONTARIO_CALIFORNIA_RE.match(part):
        return False
    if CANADA_RE.search(part):
        return True
    codes = STATE_CODE_RE.findall(part)
    named_state = bool(STATE_NAME_RE.search(part))
    if CANADA_CITY_RE.search(part):
        # "Vancouver, WA" is in the US. "Toronto, CA" is not: after a Canadian city, CA is the country code.
        return not (named_state or any(c != "CA" for c in codes))
    hits = [m.group(0) for m in NONUS_RE.finditer(part)]
    if not hits:
        return False
    return not ((named_state or codes) and all(AMBIGUOUS_RE.fullmatch(h) for h in hits))


def clearly_abroad(part):
    """is_foreign(), except when the only clue is a city that shares its name with US towns ("Manchester")."""
    if not is_foreign(part):
        return False
    hits = [m.group(0) for m in NONUS_RE.finditer(part)]
    return not hits or not all(AMBIGUOUS_RE.fullmatch(h) for h in hits)


def names_us(part):
    """True when one location points to the United States: the country, a state or a big US city."""
    return not is_foreign(part) and bool(US_RE.search(part) or STATE_CODE_RE.search(part) or STATE_NAME_RE.search(part)
                                         or US_CITY_RE.search(part))


def abroad(places):
    """True when a posting's places are outside the US: all of them, or at least one clearly is and none points to
    the US. A town the patterns don't know, listed next to Paris and Tel Aviv, is taken to be abroad too."""
    return bool(places) and (all(is_foreign(p) for p in places) or
                             (any(clearly_abroad(p) for p in places) and not any(names_us(p) for p in places)))


class Settings:
    """settings.json, checked and turned into patterns. A value of the wrong type is a UserError, not a traceback."""

    def __init__(self, s):
        if not isinstance(s, dict):
            raise UserError("settings.json must be a JSON object ({...}). See references/settings.md.")
        self.raw = s
        self.types = set(self._words(s, "job_type") or ["full_time"])
        unknown = sorted(self.types - set(JOB_TYPES))
        if unknown:
            raise UserError(f"settings.json: job_type {unknown} isn't one of {', '.join(JOB_TYPES)}.")
        self.title_re = words_re(self._words(s, "title_keywords"))
        self.exclude_re = words_re(self._words(s, "exclude_title_words"))
        self.terms = parse_terms(self._words(s, "terms")) if "internship" in self.types or "any" in self.types else []
        self.degree = level_of(s.get("degree_level"))
        if s.get("degree_level") and not self.degree:
            raise UserError('settings.json: degree_level must be "bachelors", "masters" or "phd" (or null).')
        loc = s.get("locations") or {}
        if not isinstance(loc, dict):
            raise UserError('settings.json: "locations" must be an object with places, remote_us and anywhere_us.')
        self.remote_ok = bool(loc.get("remote_us", True))
        self.anywhere_us = bool(loc.get("anywhere_us", False))
        # places keep the order the user gave, so their first choice is listed first in the report
        self.places = []
        for p in self._words(loc, "places", "locations.places"):
            p = p.strip()
            if not p:
                continue
            # whole words only, written with look-arounds rather than \b so a place ending in a full stop
            # ("Washington, D.C.") still matches
            if len(p) == 2 and p.isalpha():
                # two-letter state codes must match in capitals ("OR", not the "or" inside a sentence)
                pats = [r"(?<!\w)" + re.escape(p.upper()) + r"(?!\w)"]
            else:
                pats = [r"(?i:(?<!\w)" + re.escape(p) + r"(?!\w))"]
            pats += {"new york": [r"\bNYC\b"], "new york city": [r"\bNYC\b"], "nyc": [r"(?i:\bnew york city\b)"],
                     "san francisco": [r"\bSF\b"], "los angeles": [r"(?:^|\|)\s*LA\s*(?:\||$)"]}.get(p.lower(), [])
            self.places.append((p, re.compile("|".join(pats))))
        self.search_terms = self._words(s, "search_terms") or self._words(s, "title_keywords")[:5]
        if len({t.strip().lower() for t in self.search_terms if t.strip()}) > MAX_SEARCH_TERMS:
            raise UserError(f'settings.json: "search_terms" can have at most {MAX_SEARCH_TERMS} phrases, because each '
                            "one is another search of every Workday and Eightfold board. Keep the most important ones.")
        self.max_age = self._number(s, "max_age_days", MAX_AGE_LIMIT)
        self.min_salary = self._number(s, "min_salary")
        self.min_hourly = self._number(s, "min_pay_hourly")
        self.max_years = self._number(s, "max_years_required")
        feeds = s.get("feeds") or []
        if not isinstance(feeds, list) or not all(isinstance(f, dict) for f in feeds):
            raise UserError('settings.json: "feeds" must be a list of objects, each with a "url".')
        self.feeds, seen = [], {}
        for f in feeds:
            if not (f.get("url") and f.get("enabled", True)):
                continue
            if not isinstance(f["url"], str) or not web_url(f["url"]):
                raise UserError(f"settings.json: the feed address {one_line(f['url'], 80)!r} must start with http:// or https://.")
            if f.get("name") is not None and not isinstance(f.get("name"), str):
                raise UserError(f"settings.json: the feed at {one_line(f['url'], 80)} has a \"name\" that isn't text.")
            label = one_line(f.get("name") or f["url"], 80)
            if (f.get("kind") or "internship") not in FEED_KINDS:
                raise UserError(f'settings.json: the feed "{label}" has kind {one_line(f.get("kind"), 40)!r}; '
                                f"use one of {', '.join(FEED_KINDS)}.")
            self._words(f, "categories", f"categories of the feed {label!r}")
            # Postings are tracked per source, so two feeds with one name would close each other's postings.
            sid = source_id("feed", f)
            if sid.lower() in seen:
                raise UserError(f'settings.json: two feeds are both called "{label}". Give each feed its own "name".')
            seen[sid.lower()] = f
            self.feeds.append(f)

    @staticmethod
    def _words(d, key, label=None):
        v = d.get(key)
        if v is None or isinstance(v, str) or (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            return as_list(v)
        raise UserError(f'settings.json: "{label or key}" must be text or a list of text values.')

    @staticmethod
    def _number(d, key, limit=None):
        v = d.get(key)
        if v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v
                         and (limit is None or v <= limit)):
            return v or None
        if limit is not None:
            raise UserError(f'settings.json: "{key}" must be a number up to {limit}, or null.')
        raise UserError(f'settings.json: "{key}" must be a number or null.')

    def fingerprint(self):
        """A short hash of the settings that decide which postings match. When it changes between two runs, postings
        that drop out are not reported as closed: they left because the question changed, not because the job did."""
        keys = ("job_type", "title_keywords", "exclude_title_words", "search_terms", "terms", "degree_level",
                "locations", "max_age_days", "feeds")
        return hashlib.sha1(json.dumps({k: self.raw.get(k) for k in keys}, sort_keys=True).encode()).hexdigest()[:12]

    def wants_kind(self, kind):
        return "any" in self.types or kind in self.types

    def title_ok(self, title):
        title = title or ""
        if self.exclude_re and self.exclude_re.search(title):
            return False
        return not self.title_re or bool(self.title_re.search(title))

    def term_ok(self, text):
        """False only when the text names a term (season and/or year) that isn't one of the wanted ones."""
        if not self.terms:
            return True
        pairs = term_pairs(text)
        if pairs:
            return any((s is None or s == ps) and (y is None or y == py) for ps, py in pairs for s, y in self.terms)
        seasons, years = term_mentions(text)
        if not seasons and not years:
            return True
        return any((s is None or not seasons or s in seasons) and (y is None or not years or y in years) for s, y in self.terms)

    def degree_ok(self, title, url="", degrees=None):
        """False when the posting is for students at a different level than the user's (only if degree_level is set)."""
        if not self.degree:
            return True
        text = f"{title or ''} " + re.sub(r"[-_/+%]+", " ", urllib.parse.urlsplit(url or "").path)
        text = NOT_GRAD_LEVEL_RE.sub(" ", text)  # "recent graduate" isn't "graduate student"
        need = {level for rx, level in ((PHD_T_RE, "phd"), (MASTERS_T_RE, "masters"), (UNDERGRAD_T_RE, "bachelors")) if rx.search(text)}
        if need:
            return self.degree in need
        listed = {level_of(d) for d in degrees or []} - {None}
        return not listed or self.degree in listed

    def locate(self, loc, remote_flag=False):
        """(label, matched place) with label 'local' (one of the listed places), 'remote', 'us_wide' (the whole US,
        no city given), 'us' (elsewhere in the US, when anywhere_us is on) or None (not wanted)."""
        loc = re.sub(r"\[[^\]]*\]", " ", loc or "")
        parts = [p.strip() for p in re.split(r"[|;]", loc) if p.strip()]
        # A listed place counts only in a piece of the location that isn't clearly abroad, so "Cambridge" doesn't
        # pick up "Cambridge, United Kingdom", nor "Vancouver" pick up "Vancouver, BC". The first place wins.
        pieces = [p.strip() for p in PIECES_RE.split(loc) if p.strip()]
        for place, rx in self.places:
            if any(rx.search(p) and not is_foreign(p) for p in pieces):
                return "local", place
        far = abroad([p for p in pieces if not WORKPLACE_ONLY_RE.fullmatch(p)])
        if self.remote_ok and not far and (remote_flag or REMOTE_RE.search(loc)):
            return "remote", ""
        us_wide = bool(parts) and re.fullmatch(r"(united states( of america)?|us|usa|u\.s\.)(\s*\(.*\))?", parts[0], re.I)
        if us_wide and (self.remote_ok or self.anywhere_us):
            return "us_wide", ""  # often remote, but the posting doesn't say so
        if self.anywhere_us and not far:
            return "us", ""
        return None, ""

    def where(self, loc, remote_flag=False):
        return self.locate(loc, remote_flag)[0]


# ---------- reading a posting ----------
# Pay patterns are anchored and bounded (a figure starts where no digit or comma comes before it, and has at most
# two groups of thousands), so a posting full of digits and commas takes linear time, not hours.
MONEY_RE = re.compile(r"\$\s?(\d{2,3}(?:,\d{3}){1,2}|\d{2,3}(?:\.\d+)?\s?[kK])(?!,?\d)|(?<![\d,])(\d{2,3}(?:,\d{3}){1,2})(?:\.\d+)?\s?USD")
SMALL_MONEY_RE = re.compile(r"\$\s?(\d{1,2},\d{3}|\d{2,3}(?:\.\d{1,2})?)(?![\d,kK])")
YRS_RE = re.compile(r"(\d{1,2})\s?\+?\s?(?:-|–|to)?\s?(\d{1,2})?\s?\+?\s?years?", re.I)  # \s?, not \s*: five open runs backtrack for minutes
ADV_RE = re.compile(r"ph\.?\s?d|master'?s|\bm\.?s\.?\b|\bmba\b|advanced degree|graduate degree", re.I)
EQUIV_RE = re.compile(r"bachelor|\bb\.?s\.?\b|\bb\.?a\.?\b|undergraduate|equivalent|or relevant experience", re.I)
TRAVEL_RE = re.compile(r"(\d{1,2})\s?(?:-|–|to)?\s?(\d{1,2})?\s?%[^.\n]{0,40}(?:travel|on-?site)|travel[^.\n]{0,40}?(\d{1,2})\s?%", re.I)
GRAD_RE = re.compile(r"graduat|class of 20\d\d|expected (grad|degree)|currently (enrolled|pursuing)|pursuing an? |enrolled in|"
                     r"rising (sophomore|junior|senior)|penultimate|return(ing)? to school|"
                     r"(freshman|sophomore|junior|senior) (year|standing)", re.I)
AUTH_RE = re.compile(r"sponsor|work authori[sz]ation|authori[sz]ed to work|\bvisa\b|\bcpt\b|\bopt\b|u\.?s\.? citizen|security clearance", re.I)
NO_SPONSOR_RE = re.compile(r"\b(not|unable|cannot|can't|won't|don't|doesn't|without|no)\b[^.\n]{0,60}sponsor", re.I)
CITIZEN_RE = re.compile(r"u\.?s\.? citizen(ship)?[^.\n]{0,30}(required|only|must)|must be an? u\.?s\.? citizen|u\.?s\.? persons? only", re.I)


def text_of(h):
    """Plain text from a posting's HTML, with a line break where a list item, paragraph or heading starts. Only the
    first HTML_LIMIT characters are read, and a tag can't contain "<", so text full of unclosed tags stays fast."""
    h = html.unescape(html.unescape(h[:HTML_LIMIT] if isinstance(h, str) else ""))
    h = re.sub(r"<\s*(li|p|br|div|h\d)[^<>]*>", "\n", h, flags=re.I)
    return re.sub(r"[ \t]+", " ", re.sub(r"<[^<>]*>", " ", h))


def pay_info(text, small_first=False):
    """(low, high, unit) with unit 'year', 'hour' or 'month'; (None, None, None) when no pay is stated.
    small_first is for internships: an hourly or monthly figure wins over a yearly one found in the same text."""
    text = text[:PARSE_LIMIT] if isinstance(text, str) else ""
    vals = []
    for a, b in MONEY_RE.findall(text):
        m = (a or b).replace(",", "").replace(" ", "")
        v = float(m[:-1]) * 1000 if m[-1] in "kK" else float(m)
        if 25000 <= v <= 2000000:
            vals.append(v)
    if vals and not small_first:
        return min(vals), max(vals), "year"
    hourly, monthly = [], []
    for m in SMALL_MONEY_RE.finditer(text):
        v = float(m.group(1).replace(",", ""))
        around = text[max(0, m.start() - 60):m.end() + 40].lower()
        if 10 <= v <= 250 and re.search(r"hour|/\s?hr\b|\bhr\b", around):
            hourly.append(v)
        elif 1000 <= v <= 20000 and re.search(r"month|/\s?mo\b", around):
            monthly.append(v)
    if hourly:
        return min(hourly), max(hourly), "hour"
    if monthly:
        return min(monthly), max(monthly), "month"
    if vals:
        return min(vals), max(vals), "year"
    return None, None, None


def pay_text(lo, hi, unit):
    if not lo:
        return ""
    if unit == "hour":
        return f"${lo:g}/hr" if lo == hi else f"${lo:g}–{hi:g}/hr"
    if unit == "month":
        return f"${lo:,.0f}/mo" if lo == hi else f"${lo:,.0f}–{hi:,.0f}/mo"
    return f"${lo / 1000:.0f}k" if lo == hi else f"${lo / 1000:.0f}–{hi / 1000:.0f}k"


def requirements(txt):
    """The lines of a posting that decide fit, found by pattern: years of experience (required, not preferred),
    whether an advanced degree is required, travel, graduation window and work authorization."""
    txt = txt[:PARSE_LIMIT] if isinstance(txt, str) else ""
    txt = re.sub(r"\bU\.S\.(A\.)?", "US", txt)  # so "U.S. citizen" isn't cut in two at the full stop
    txt = re.sub(r"\b(e\.g|i\.e|etc|incl|approx)\.", r"\1", txt)  # nor a sentence at "e.g."
    lines = [one_line(l, 2000) for l in re.split(r"\n|(?<=[.!?])\s", txt)]
    lines = [l for l in lines if l]
    yrs = [l for l in lines if YRS_RE.search(l) and re.search(r"experience|industry|professional|working", l, re.I)
           and not re.search(r"prefer|nice to have|a plus|bonus", l, re.I)]
    nums = [int(a) for l in yrs for a, b in YRS_RE.findall(l) if a and int(a) <= 25]
    deg = [l for l in lines if ADV_RE.search(l) and re.search(r"degree|ph\.?d|master|mba", l, re.I)]
    adv_required = bool(deg) and not any(EQUIV_RE.search(l) for l in deg + yrs) and not any(re.search(r"prefer|plus", l, re.I) for l in deg)
    auth = sorted((l for l in lines if AUTH_RE.search(l)), key=lambda l: "sponsor" not in l.lower())  # sponsorship lines first
    visa = [l for l in auth if "export" not in l.lower()]  # "sponsorship for an export license" is about something else
    return dict(min_years=min(nums) if nums else None, adv_degree_required=adv_required,
                degree_lines=[l[:200] for l in deg[:2]],
                years_lines=[l[:200] for l in yrs[:2]],
                travel_lines=[l[:160] for l in lines if TRAVEL_RE.search(l)][:2],
                grad_lines=[l[:220] for l in lines if GRAD_RE.search(l)][:3],
                auth_lines=[l[:220] for l in auth][:2],
                no_sponsorship=any(NO_SPONSOR_RE.search(l) for l in visa),
                citizenship_required=any(CITIZEN_RE.search(l) for l in visa))


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def job_id(company, url):
    """An id for the posting behind a link, so a board's copy and a feed's copy of one job can be told to be the same."""
    p = urllib.parse.urlsplit(url or "")
    m = UUID_RE.search(p.path)
    if m:
        return m.group(0).lower()
    host = p.netloc.lower().rsplit("@", 1)[-1].split(":")[0]
    if host == "workable.com" or host.endswith(".workable.com"):
        # a Workable shortcode names one posting across all of Workable: /j/<code> and /<account>/j/<code>/ match
        wk = re.search(r"/j/([0-9A-Za-z]{6,})(?:/|$)", p.path)
        if wk:
            return "workable:" + wk.group(1).upper()
    gh = urllib.parse.parse_qs(p.query).get("gh_jid") or re.findall(r"/jobs/(\d{6,})(?:/|$)", p.path)
    return f"{norm(company)}:{gh[0]}" if gh else None


def day(v):
    """A posting date in any of the forms the boards use -> 'YYYY-MM-DD' (or '')."""
    try:
        if isinstance(v, bool):
            return ""
        if isinstance(v, (int, float)):
            return dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, dt.timezone.utc).date().isoformat()
        return dt.date.fromisoformat(str(v)[:10]).isoformat() if v else ""
    except (ValueError, OverflowError, OSError):
        return ""


def csv_safe(v):
    """A spreadsheet treats a cell that starts with =, +, - or @ as a formula. Job titles and company names come from
    other people's sites, so such a cell gets a leading apostrophe and is shown as the text it is."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def q(part):
    """Percent-encodes a board or site name for use inside a URL path. A name stored already encoded is decoded
    first, so it is never encoded twice."""
    return urllib.parse.quote(urllib.parse.unquote(str(part)), safe="")


def check_host(host):
    if not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", host):
        raise ValueError(f"not a host name: {one_line(str(host), 60)!r}")
    return host.lower()


# ---------- the sources ----------
BOARD_FIELDS = {"greenhouse": 2, "ashby": 2, "lever": 2, "workable": 2, "workday": 4, "eightfold": 3}


def source_id(kind, entry):
    """The name a source goes by in state.json and the report: its kind and its board name, never the display name,
    so renaming a company in boards.json doesn't orphan its postings."""
    if kind == "feed":
        return "feed:" + one_line(entry.get("name") or entry["url"], 120)
    if kind == "workday":
        return f"workday:{entry[2]}/{entry[3]}"
    return f"{kind}:{entry[1]}"


def is_feed(src):
    return (src or "").startswith("feed:")


def board_specs(boards):
    """([(kind, entry)], [problem lines]) from boards.json. A malformed entry is reported and skipped, not fatal."""
    if not isinstance(boards, dict):
        raise UserError("boards.json must be a JSON object such as {\"greenhouse\": [[\"Company\", \"board-name\"]]}.")
    specs, problems, seen = [], [], set()
    for kind, n in BOARD_FIELDS.items():
        entries = boards.get(kind) or []
        if not isinstance(entries, list):
            problems.append(f"boards.json: \"{kind}\" must be a list; it was skipped")
            continue
        for e in entries:
            if not (isinstance(e, list) and len(e) == n and all(isinstance(x, str) and x.strip() for x in e)):
                problems.append(f"boards.json: skipped a {kind} entry that isn't {n} text values: {one_line(json.dumps(e), 80)}")
                continue
            sid = source_id(kind, e)
            if sid not in seen:
                seen.add(sid)
                specs.append((kind, e))
    return specs, problems


class PartialBoard(Exception):
    """A board that loaded, but some of whose postings couldn't be opened. Its postings that did load are reported,
    and nothing from it is closed this run, because a posting that failed to open isn't a posting that closed."""

    def __init__(self, roles, failed, reason):
        super().__init__(f"{failed} posting(s) couldn't be opened ({reason}); nothing from this board was closed")
        self.roles = roles


class ServerGroup:
    """The servers that count requests together. Workday counts them for a whole group (wd1, wd5, ...), not for each
    company, so ten boards read side by side look like one client asking ten times too fast. The boards of one group
    are therefore read one after another, and share one pause and one set of waits."""

    def __init__(self, waits):
        self.lock = threading.Lock()
        self.asked = False  # whether a request has been sent this run
        self.waits = list(waits)
        self.refused = False  # still refusing after the waits: not asked again this run


class Scanner:
    """Reads the sources and keeps the postings that pass the settings' filters. `fetch` is the one function that
    touches the network (shared.get); tests pass a stand-in that serves saved payloads, and with a stand-in there is
    no pause between requests, and no wait after a refusal, unless the test asks for one."""

    def __init__(self, settings, fetch=None, clock=time.monotonic, sleep=time.sleep, pause=None, waits=None):
        self.s = settings
        self.fetch = fetch or get
        self.clock = clock
        self.sleep = sleep
        self.workday_pause = (WORKDAY_PAUSE if fetch is None else 0) if pause is None else pause
        self.eightfold_pause = (EIGHTFOLD_PAUSE if fetch is None else 0) if pause is None else pause
        self.waits = (RATE_LIMIT_WAITS if fetch is None else ()) if waits is None else waits
        self.groups, self.groups_lock = {}, threading.Lock()

    @contextlib.contextmanager
    def turn(self, key, pause):
        """Waits until no other board of the server group `key` is being read, then gives a fetch for this one. It
        pauses between requests. After an HTTP 429 it stays quiet for the group's next wait and asks again; once the
        waits are used up, the refusal stands for every board in the group for the rest of the run."""
        with self.groups_lock:
            group = self.groups.setdefault(key, ServerGroup(self.waits))

        def fetch(url, **kw):
            while True:
                if group.refused:
                    raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
                if group.asked and pause:
                    self.sleep(pause)
                group.asked = True
                try:
                    return self.fetch(url, **kw)
                except urllib.error.HTTPError as e:
                    if e.code != 429:
                        raise
                    if not group.waits:
                        group.refused = True
                        raise
                self.sleep(group.waits.pop(0))

        with group.lock:
            yield fetch

    def deadline(self):
        """A check to call between requests to one board. Past SOURCE_DEADLINE it raises, so the board counts as
        failed for this run (its postings are left alone) rather than as loaded with only part of its jobs."""
        end = self.clock() + SOURCE_DEADLINE

        def check():
            if self.clock() > end:
                raise TimeoutError(f"the board took longer than {SOURCE_DEADLINE} seconds")
        return check

    def consider(self, company, title, location, url, ats_type="", remote_flag=False, term_text=None, kind=None, degrees=None):
        """The shared filter: job type, title words, term and location. Returns a role dict to fill in, or None.
        Hidden characters are noted first and then removed, so the filters see the text a person would see."""
        s = self.s
        hidden = any(hides_text(x) for x in (company, title, location, term_text))
        company, title, location = one_line(company, 120), one_line(title, 200), one_line(location, 600)
        kind = kind or job_kind(title, ats_type)
        if not s.wants_kind(kind) or not s.title_ok(title):
            return None
        term_src = one_line(term_text, 200) if term_text is not None else title
        if kind == "internship" and not (s.term_ok(term_src) and s.degree_ok(title, url, degrees)):
            return None
        w, place = s.locate(location, remote_flag)
        if not w:
            return None
        seasons, years = term_mentions(term_src) if kind == "internship" else (set(), set())
        term = " ".join([" / ".join(sorted(x.title() for x in seasons)), " / ".join(str(y) for y in sorted(years))]).strip()
        role = dict(company=company, title=title, kind=kind, term=term, location=location, where=w, place=place,
                    url=url if isinstance(url, str) else "")
        if hidden:
            role["hidden_text"] = True  # stored only when true, so ordinary postings carry no extra field
        return role

    @staticmethod
    def finish(role, text="", pay=None, posted="", pay_source=None):
        """pay is a ready (low, high, unit); pay_source is the part of the posting to read pay from (default: all of it).
        The posting text loses its hidden characters here, before any pattern reads it."""
        text = text[:HTML_LIMIT] if isinstance(text, str) else ""
        pay_source = pay_source if isinstance(pay_source, str) else None
        if hides_text(text) or hides_text(pay_source):
            role["hidden_text"] = True
        text, pay_source = strip_hidden(text), strip_hidden(pay_source)
        lo, hi, unit = pay if pay else pay_info(pay_source or text, small_first=role["kind"] == "internship")
        role.update(pay_min=lo, pay_max=hi, pay_unit=unit, pay=pay_text(lo, hi, unit), posted=day(posted), text=text or "")
        return role

    # Each fetcher returns a list of role dicts. Greenhouse, Ashby and Lever publish these endpoints for exactly
    # this use, and Workable's is the public one behind its embeddable jobs widget; Workday and Eightfold are the
    # career sites' own JSON endpoints and are not documented.
    def greenhouse(self, name, slug):
        out = []
        for j in self.fetch(f"https://boards-api.greenhouse.io/v1/boards/{q(slug)}/jobs?content=true").get("jobs") or []:
            loc = " | ".join(dict.fromkeys(x for x in [(j.get("location") or {}).get("name", "")] +
                                           [o.get("name", "") for o in j.get("offices") or []] if x))
            r = self.consider(name, j.get("title"), loc, j.get("absolute_url", ""))
            if not r:
                continue
            body = text_of(j.get("content"))
            low = body.lower()
            i = max(low.find("range"), low.find("per hour"), low.find("hourly"))
            seg = body[max(0, i - 1500):] if i >= 0 else body
            out.append(self.finish(r, body, None, j.get("first_published") or j.get("updated_at"), pay_source=seg))
        return out

    def ashby(self, name, slug):
        out = []
        for j in self.fetch(f"https://api.ashbyhq.com/posting-api/job-board/{q(slug)}?includeCompensation=true").get("jobs") or []:
            if j.get("isListed") is False:
                continue
            locs = " | ".join(dict.fromkeys(x for x in [j.get("location") or ""] +
                                            [x.get("location") or "" for x in j.get("secondaryLocations") or []] if x))
            wp = j.get("workplaceType") if isinstance(j.get("workplaceType"), str) else ""
            # Ashby's isRemote flag is unreliable, so only the workplace type and the location text count as "remote".
            # The workplace type is shown in brackets after the place ("Boston, MA [Hybrid]"); locate() ignores it.
            tag = f" [{wp}]" if wp and wp.lower() not in locs.lower() else ""
            r = self.consider(name, j.get("title"), locs + tag, j.get("jobUrl", ""),
                              ats_type=j.get("employmentType") or "", remote_flag=(wp == "Remote"))
            if not r:
                continue
            body = j.get("descriptionPlain") or text_of(j.get("descriptionHtml"))
            comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
            out.append(self.finish(r, body, None, j.get("publishedAt"), pay_source=comp))
        return out

    def lever(self, name, slug):
        out = []
        postings = self.fetch(f"https://api.lever.co/v0/postings/{q(slug)}?mode=json")
        if not isinstance(postings, list):
            raise ValueError("expected a list of postings")
        for j in postings:
            cat = j.get("categories") or {}
            loc = " | ".join(dict.fromkeys(x for x in [cat.get("location") or ""] + (cat.get("allLocations") or []) if x))
            r = self.consider(name, j.get("text"), loc, j.get("hostedUrl", ""), ats_type=cat.get("commitment") or "",
                              remote_flag=(j.get("workplaceType") == "remote"))
            if not r:
                continue
            lists = "\n".join((x.get("text") or "") + "\n" + text_of(x.get("content")) for x in j.get("lists") or [])
            body = (j.get("descriptionPlain") or "") + "\n" + lists + "\n" + (j.get("additionalPlain") or "")
            sr = j.get("salaryRange") or {}
            pay = None
            if sr.get("min"):
                iv = sr.get("interval") or ""
                pay = (sr["min"], sr.get("max") or sr["min"], "hour" if "hour" in iv else "month" if "month" in iv else "year")
            out.append(self.finish(r, body, pay, j.get("createdAt")))
        return out

    def workable(self, name, slug):
        # One request: with details=true the widget listing carries each posting's description, so pay is read from
        # that text. Workable's per-posting endpoint would add structured salary fields, at one request per posting.
        out = []
        d = self.fetch(f"https://apply.workable.com/api/v1/widget/accounts/{q(slug)}?details=true")
        if not isinstance(d, dict) or not isinstance(d.get("jobs"), list):
            raise ValueError("expected a list of jobs")
        for j in d["jobs"]:
            if not isinstance(j, dict):
                continue
            places = [", ".join(str(x).strip() for x in (l.get("city"), l.get("region") or l.get("state"), l.get("country"))
                                if isinstance(x, str) and x.strip())
                      for l in j.get("locations") or [] if isinstance(l, dict) and not l.get("hidden")]
            top = ", ".join(str(j.get(k)).strip() for k in ("city", "state", "country") if isinstance(j.get(k), str) and j.get(k).strip())
            loc = " | ".join(dict.fromkeys(x for x in places + [top] if x))
            # telecommuting arrives as true/false, and in some accounts as the text "True"/"False"
            remote = str(j.get("telecommuting")).strip().lower() == "true"
            tag = " [Remote]" if remote and "remote" not in loc.lower() else ""
            code = j.get("shortcode") if isinstance(j.get("shortcode"), str) else ""
            url = (f"https://apply.workable.com/{q(slug)}/j/{q(code)}/" if re.fullmatch(r"[A-Za-z0-9]+", code)
                   else j.get("url") or "")
            r = self.consider(name, j.get("title"), loc + tag, url, ats_type=j.get("employment_type") or "",
                              remote_flag=remote)
            if not r:
                continue
            out.append(self.finish(r, text_of(j.get("description")), None, j.get("published_on") or j.get("created_at")))
        return out

    def search_queries(self):
        qs = self.s.search_terms or [""]
        if self.s.types == {"internship"}:
            qs = [x if re.search(r"intern|co-?op", x, re.I) else f"{x} intern".strip() for x in qs]
        return list(dict.fromkeys(qs))

    def workday(self, name, host, tenant, site):
        host = check_host(host)
        with self.turn(host.split(".", 1)[-1].lower(), self.workday_pause) as fetch:  # acme.wd5.example -> wd5.example
            return self.read_workday(name, host, tenant, site, fetch)

    def read_workday(self, name, host, tenant, site, fetch):
        base = f"https://{host}/wday/cxs/{q(tenant)}/{q(site)}"
        out, seen, check = [], set(), self.deadline()  # the clock starts at this board's turn, not in the queue
        failed, reason = 0, ""
        for query in self.search_queries():
            check()
            body = json.dumps({"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": 0, "searchText": query}).encode()
            d = fetch(f"{base}/jobs", data=body, headers={"Content-Type": "application/json"})
            for p in d.get("jobPostings") or []:
                path = p.get("externalPath")
                if not isinstance(path, str) or not path.startswith("/") or path in seen:
                    continue
                seen.add(path)
                title = p.get("title") or ""
                clean = one_line(title, 200)  # consider() gets the raw title, so it can see any hidden characters
                if not self.s.wants_kind(job_kind(clean)) or not self.s.title_ok(clean):
                    continue
                check()
                try:
                    info = fetch(base + path)["jobPostingInfo"]
                except urllib.error.HTTPError as e:
                    if e.code in REFUSED:
                        raise  # the site is refusing the scanner: stop now, and the board counts as failed this run
                    if e.code not in (404, 410):  # anything but "gone" may be a posting that is still open
                        failed, reason = failed + 1, why_failed(e)
                    continue
                except (OSError, KeyError, TypeError, AttributeError, ValueError) as e:  # a dropped connection, a bad posting
                    failed, reason = failed + 1, why_failed(e)
                    continue
                locs = " | ".join(x for x in [info.get("location") or ""] + (info.get("additionalLocations") or []) if x)
                r = self.consider(name, title, locs, f"https://{host}/{q(site)}{path}", ats_type=info.get("timeType") or "",
                                  remote_flag=(info.get("remoteType") == "Remote"))
                if r:
                    out.append(self.finish(r, text_of(info.get("jobDescription")), None, info.get("startDate")))
        if failed:
            raise PartialBoard(out, failed, reason)
        return out

    def eightfold(self, name, host, domain):
        host = check_host(host)
        with self.turn(host.lower(), self.eightfold_pause) as fetch:
            return self.read_eightfold(name, host, domain, fetch)

    def read_eightfold(self, name, host, domain, fetch):
        out, seen, check = [], set(), self.deadline()
        for query in self.search_queries():
            for start in range(0, EIGHTFOLD_MAX, EIGHTFOLD_PAGE):
                check()
                d = fetch(f"https://{host}/api/apply/v2/jobs?domain={q(domain)}&query={urllib.parse.quote(query)}"
                          f"&location=United%20States&start={start}&num={EIGHTFOLD_PAGE}")
                ps = d.get("positions") or []
                for p in ps:
                    pid = p.get("id")
                    if pid is None or pid in seen:
                        continue
                    seen.add(pid)
                    places = [x for x in p.get("locations") or [p.get("location")] if isinstance(x, str)]
                    r = self.consider(name, p.get("name"), " | ".join(places), f"https://{host}/careers/job/{q(pid)}",
                                      remote_flag=(p.get("work_location_option") == "remote"))
                    if not r:
                        continue
                    check()
                    try:
                        txt = text_of(fetch(f"https://{host}/api/apply/v2/jobs/{q(pid)}?domain={q(domain)}").get("job_description"))
                    except urllib.error.HTTPError as e:
                        if e.code in REFUSED:
                            raise  # the site is refusing the scanner: stop now, and the board counts as failed
                        txt = ""  # keep the posting; its requirement lines just stay empty
                    except Exception:  # noqa: BLE001 - as above: the posting is kept without its text
                        txt = ""
                    out.append(self.finish(r, txt, None, p.get("t_create")))
                if len(ps) < EIGHTFOLD_PAGE:
                    break
        return out

    def feed(self, cfg):
        """A public listings file in the format the SimplifyJobs internship lists publish (a JSON array of postings)."""
        out, cats = [], {c.lower() for c in as_list(cfg.get("categories"))}
        kind = cfg.get("kind") or "internship"
        listings = self.fetch(cfg["url"], timeout=120)
        if not isinstance(listings, list):
            raise ValueError("expected a list of postings")
        for x in listings:
            if not isinstance(x, dict) or not x.get("active", True) or not x.get("is_visible", True):
                continue
            category = x.get("category") if isinstance(x.get("category"), str) else ""
            if cats and one_line(category, 40).lower() not in cats:
                continue
            terms = [t for t in as_list(x.get("terms") or x.get("season")) if isinstance(t, str) and t and t != "N/A"]
            raw_degrees = [d for d in as_list(x.get("degrees")) if isinstance(d, str)]
            degrees = [one_line(d, 40) for d in raw_degrees]
            places = " | ".join(p for p in as_list(x.get("locations")) if isinstance(p, str))
            r = self.consider(x.get("company_name") or "", x.get("title") or "", places,
                              x.get("url") or "", kind=kind, term_text=" / ".join(terms) if terms else None, degrees=degrees)
            if not r:
                continue
            r = self.finish(r, "", (None, None, None), x.get("date_posted"))
            if terms:
                r["term"] = one_line(" / ".join(terms), 80)
            sp = x.get("sponsorship") if isinstance(x.get("sponsorship"), str) else ""
            if any(hides_text(v) for v in raw_degrees + [category, sp]):
                r["hidden_text"] = True
            sp = one_line(sp, 300).lower()
            r.update(category=one_line(category, 40), degrees=degrees,
                     no_sponsorship="not offer" in sp, citizenship_required="citizenship" in sp)
            out.append(r)
        return out

    def run_source(self, spec):
        """(source id, roles, error line or None). Any failure is caught here, so one bad board can't stop the scan. A
        board that loaded only in part returns its roles and an error line, so it is reported but closes nothing."""
        kind, entry = spec
        src = source_id(kind, entry)
        try:
            roles = self.feed(entry) if kind == "feed" else getattr(self, kind)(*entry)
            err = None
        except PartialBoard as e:  # its postings that loaded are kept; with an error, the board closes nothing
            roles, err = e.roles, f"{src}: {e}"
        except Exception as e:  # noqa: BLE001 - reported in the run's errors, and the source's jobs are left alone
            return src, [], f"{src}: {why_failed(e)}"
        for r in roles:
            r["src"] = src
        return src, roles, err

    def flags(self, r):
        """Things to check on a posting. They are prompts found by pattern, not verdicts."""
        s, f = self.s, []
        if r.get("hidden_text"):
            f.append(HIDDEN_FLAG)  # first, so it is the first thing read about the posting
        if r.get("reopened"):
            f.append(f"reopened (first seen {r.get('first_seen')})")
        if r.get("no_sponsorship"):
            f.append("may not sponsor visas")
        if r.get("citizenship_required"):
            f.append("US citizenship required")
        if s.max_years and r.get("min_years") and r["min_years"] > s.max_years:
            f.append(f"asks {r['min_years']}+ yrs")
        if r.get("adv_degree_required"):
            f.append("advanced degree listed")
        higher = [d for d in r.get("degrees") or [] if re.search(r"master|ph\.?d|mba|doctor", d, re.I)]
        if higher and not any("bachelor" in d.lower() for d in r["degrees"]):
            f.append("listed for " + " / ".join(higher) + " students")
        if r["kind"] != "internship" and r.get("travel_lines"):
            f.append("travel: " + r["travel_lines"][0][:80])
        if r["kind"] == "internship" and r.get("pay_unit") == "year":
            f.append("pay is a yearly figure, as posted")
        if r.get("pay_max"):
            if r.get("pay_unit") == "year" and s.min_salary and r["pay_max"] < s.min_salary:
                f.append("pay under your floor")
            if r.get("pay_unit") == "hour" and s.min_hourly and r["pay_max"] < s.min_hourly:
                f.append("pay under your floor")
        if not (r.get("location") or "").strip():
            f.append("location not stated")
        return f


# ---------- from this run's postings to what changed ----------
def dedupe(roles, known):
    """Each job once. Company boards come first, so a posting that is also on a listing feed keeps the company's own
    link. Returns (listed, superseded, bad_links): `listed` maps a posting's key to its role; `superseded` maps a feed
    copy's key to the board copy that replaces it; `bad_links` counts postings dropped for a link that isn't http(s)."""
    listed, superseded, bad_links = {}, {}, 0
    by_job, by_id, feed_listings = {}, {}, set()
    # Postings already tracked from a company board count too, so on a day that board fails to load, the feed's copy
    # of the same job isn't announced as new.
    for key, r in known.items():
        if r.get("status") == "open" and not is_feed(r.get("src")):
            by_job.setdefault((norm(r.get("company")), norm(r.get("title"))), key)
            jid = job_id(r.get("company"), r.get("url"))
            if jid:
                by_id.setdefault(jid, key)
    for r in sorted(roles, key=lambda r: is_feed(r["src"])):
        url = web_url(r.get("url"))
        if not url:
            bad_links += 1
            continue
        key, job, jid = norm_url(url), (norm(r["company"]), norm(r["title"])), job_id(r["company"], url)
        if key in listed:
            continue
        if is_feed(r["src"]):
            twin = by_job.get(job) or (by_id.get(jid) if jid else None)
            if twin:
                if twin != key:
                    superseded[key] = twin
                continue
            listing = job + (norm(r["location"]),)
            if listing in feed_listings:
                continue
            feed_listings.add(listing)
        else:
            by_job.setdefault(job, key)
            if jid:
                by_id.setdefault(jid, key)
        listed[key] = r
    return listed, superseded, bad_links


def apply_run(state, listed, superseded, ok, configured, scanner, today, baseline=False):
    """Update `state` in place from one run's postings and return (new, closed, source_removed, too_old).

    The life of a posting in state.json:
      new            first time it matches: stored with status "open" and reported once
      open           still listed on a later run: only last_seen moves
      closed         its source loaded and no longer lists it (closed_reason "not_listed"), or it stopped matching
                     after a settings change (closed_reason "settings_changed", which is not reported as news)
      reopened       listed again after closing: reported once more, marked reopened, first_seen kept
      source_removed its board or feed was taken out of the configuration; it comes back quietly if the board does
    A posting whose source failed to load this run is left exactly as it was.
    """
    s = scanner.s
    known = state.setdefault("roles", {})
    settings_changed = bool(state.get("settings")) and state["settings"] != s.fingerprint()
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=s.max_age)).isoformat() if s.max_age else None

    carried = {}  # a tracked feed posting that now has a company-board copy hands its history to that copy
    for feed_key, board_key in superseded.items():
        old = known.get(feed_key)
        if old and old.get("status") == "open":
            if known.get(board_key, {}).get("status") != "open":
                carried[board_key] = old.get("first_seen") or today
            old.update(status="merged", merged_into=board_key, closed_on=today)

    new, too_old = [], 0
    for key, r in listed.items():
        prev = known.get(key)
        if prev and prev.get("status") in ("open", "source_removed"):
            prev.update(status="open", last_seen=today, src=r["src"])
            prev.pop("source_removed_on", None)
            continue
        if cutoff and r.get("posted") and r["posted"] < cutoff and key not in carried:
            too_old += 1  # too old to be news, and not something already being tracked
            continue
        text = r.pop("text", "")
        if text:
            r.update(requirements(text))
        r.update(first_seen=today, last_seen=today, status="open")
        if key in carried:
            r["first_seen"] = carried[key]
            r["flags"] = scanner.flags(r)
            known[key] = r
            continue
        if prev and prev.get("status") == "closed" and prev.get("closed_reason") != "settings_changed":
            r.update(reopened=True, reopened_on=today, first_seen=prev.get("first_seen") or today)
        r["flags"] = scanner.flags(r)
        known[key] = r
        if not baseline:
            new.append(r)

    closed, removed = [], []
    for key, r in known.items():
        if r.get("status") != "open" or key in listed:
            continue
        src = r.get("src")
        if src not in configured:
            r.update(status="source_removed", source_removed_on=today)
            removed.append(r)
        elif src in ok:
            # Only a source that loaded can close a posting. A board error must not look like every job closing, and
            # a posting that is still listed but older than max_age_days is in `listed`, so it never gets here.
            r.update(status="closed", closed_on=today, closed_reason="settings_changed" if settings_changed else "not_listed")
            if not settings_changed:
                closed.append(r)

    limit = (dt.date.fromisoformat(today) - dt.timedelta(days=PRUNE_AFTER_DAYS)).isoformat()
    for key in [k for k, r in known.items() if r.get("status") in ("closed", "merged", "source_removed")
                and (r.get("closed_on") or r.get("source_removed_on") or today) < limit]:
        del known[key]
    return new, closed, removed, too_old


MD_SPECIAL_RE = re.compile(r"([\\`*_\[\]<>~&])")


def md(s):
    """Job-board text for report.md with Markdown's and HTML's special characters escaped, so a title can't turn into
    a link, a remote image (which tells its server the file was opened), hidden HTML or emphasis in a viewer."""
    return MD_SPECIAL_RE.sub(r"\\\1", one_line(s, None))


def md_link(url):
    """A posting's link as a Markdown autolink: shown as written and never read as Markdown. Every stored link has
    passed web_url(), so it holds no space, quote or angle bracket that could end the autolink early."""
    return f"<{url}>" if web_url(url) else "(no usable link)"


def summary_line(r):
    bits = [r["where"] + (f" ({r['place']})" if r.get("place") else ""), r.get("location") or "", r.get("term") or "",
            r.get("pay") or "pay not stated",
            f"posted {r['posted']}" if r.get("posted") else "", "; ".join(r.get("flags") or [])]
    return f"- **{md(r['company'])}** – {md(r['title'])} · " + " · ".join(md(b) for b in bits if b) + f" · {md_link(r['url'])}"


def scan(settings, boards, state, now, baseline=False, fetch=None, unsent=None):
    """One whole scan with no file access: returns (report, markdown lines, new state). `state` is not modified.

    `unsent` is (posting keys, scan date) from the previous report when its alert could not be sent: those postings,
    if still open, are listed again with this run's new ones (marked carried_over), so the next alert includes them."""
    today = now.date().isoformat()
    scanner = Scanner(settings, fetch)
    specs, problems = board_specs(boards)
    errors = []
    specs += [("feed", f) for f in settings.feeds]
    if not specs:
        raise UserError("Nothing to scan: boards.json has no boards and no feeds are set. "
                        "Add companies with find_boards.py --add 'Company'.")
    roles, ok = [], set()
    with cf.ThreadPoolExecutor(max(1, min(WORKERS, len(specs)))) as ex:
        for src, rs, err in ex.map(scanner.run_source, specs):
            roles.extend(rs)
            if err:
                errors.append(err)
            else:
                ok.add(src)

    state = copy.deepcopy(state)
    roles_in_state = state.get("roles") if isinstance(state.get("roles"), dict) else {}
    state["roles"] = {k: v for k, v in roles_in_state.items() if isinstance(v, dict)}
    settings_changed = bool(state.get("settings")) and state["settings"] != settings.fingerprint()
    listed, superseded, bad_links = dedupe(roles, state["roles"])
    configured = {source_id(k, e) for k, e in specs}
    new, closed, removed, too_old = apply_run(state, listed, superseded, ok, configured, scanner, today, baseline)
    carried = 0
    if unsent and not baseline:
        keys, since = unsent
        fresh = {norm_url(r["url"]) for r in new}
        for key in dict.fromkeys(keys):
            r = state["roles"].get(key)
            if r and r.get("status") == "open" and key not in fresh:
                note = f"from the {one_line(since, 10)} scan, whose alert couldn't be sent"
                new.append(dict(r, carried_over=True, flags=[note] + [f for f in r.get("flags") or [] if f != note]))
                fresh.add(key)
                carried += 1

    # the user's own places first, then remote, then elsewhere in the US; newest first within each
    rank = {"local": 0, "remote": 1, "us_wide": 2, "us": 3}
    order = {p.lower(): i for i, (p, _) in enumerate(settings.places)}
    new.sort(key=lambda r: (r.get("posted") or "", r["company"]), reverse=True)
    new.sort(key=lambda r: (rank.get(r["where"], 4), order.get((r.get("place") or "").lower(), 0)))
    open_roles = [r for r in state["roles"].values() if r.get("status") == "open"]
    counts = {}
    for r in open_roles:
        counts[r["src"]] = counts.get(r["src"], 0) + 1

    brief = [dict(company=r.get("company"), title=r.get("title"), url=r.get("url"), src=r.get("src")) for r in removed]
    report = dict(date=today, baseline=baseline, job_type=sorted(settings.types),
                  sources_scanned=len(specs), sources_ok=sorted(ok), errors=errors, config_problems=problems,
                  open_matching_roles=len(open_roles), settings_changed=settings_changed,
                  source_counts=dict(sorted(counts.items())),
                  skipped=dict(older_than_max_age_days=too_old, link_not_http=bad_links), carried_over=carried,
                  new_roles=new, closed_roles=closed, source_removed_roles=brief)
    # The run id is the time plus a digest of the report, so two scans can't share one (same second, or the hour
    # that repeats when clocks go back) unless their reports are identical, and the sample output stays reproducible.
    digest = hashlib.sha1(json.dumps(report, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:8]
    report = dict(run_id=f"{now.isoformat(timespec='seconds')}-{digest}", **report)
    carried_note = f" (including {carried} carried over from an alert that couldn't be sent)" if carried else ""
    lines = [f"# Job scan {today}",
             f"Sources scanned: {len(specs)} · open matches: {len(open_roles)} · new: {len(new)}{carried_note} · "
             f"closed: {len(closed)} · errors: {len(errors)}",
             "", "## New"] + [summary_line(r) for r in new]
    lines += ["", "## No longer posted"] + [f"- **{md(r['company'])}** – {md(r['title'])} · first seen "
                                            f"{md(r.get('first_seen'))} · {md_link(r['url'])}" for r in closed]
    if removed:
        lines += ["", "## No longer tracked (their board was removed from the scan)"] + [
            f"- **{md(r['company'])}** – {md(r['title'])} · {md_link(r['url'])}" for r in brief]
    if errors:
        lines += ["", "## Sources that failed to load (their jobs are left as they were)"] + [f"- {md(e)}" for e in errors]
    if problems:
        lines += ["", "## boards.json entries that were skipped"] + [f"- {md(e)}" for e in problems]
    state.update(last_run=today, settings=settings.fingerprint())
    return report, lines, state


CSV_HEADER = ["found", "posted", "company", "title", "type", "term", "where", "location", "pay", "flags", "link"]


def append_matches(path, new, today):
    """Add this run's new postings to the running log, oldest first so the newest ends up at the bottom."""
    fresh = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if fresh:
            w.writerow(CSV_HEADER)
        for r in reversed(new):
            row = [today, r.get("posted", ""), r["company"], r["title"], r["kind"], r.get("term", ""), r["where"],
                   r.get("location", ""), r.get("pay", ""), "; ".join(r.get("flags") or []), r["url"]]
            w.writerow([csv_safe(c) for c in row])


def build_parser():
    p = argparse.ArgumentParser(
        prog="scan.py", description="Scan the job boards in boards.json (and any feeds in settings.json) and report "
        "the postings that match settings.json and are new since the last run.",
        epilog="After a scan, report.py shows the results a page at a time. Nothing is ever applied to or sent by this script.")
    p.add_argument("--data-dir", metavar="PATH", help="data folder (default: $JOB_SCANNER_DIR, else ~/job-scanner)")
    p.add_argument("--baseline", action="store_true", help="record everything open now without reporting it as new")
    p.add_argument("--dry-run", action="store_true", help="scan and print the report without saving anything")
    return p


def main(argv=None, fetch=None, now=None):
    args = build_parser().parse_args(argv)
    try:
        return run(args, fetch, now or dt.datetime.now())
    except UserError as e:
        print(f"scan.py: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("scan.py: interrupted.", file=sys.stderr)
        return 130
    except OSError as e:  # the data folder can't be written: disk full, permissions
        print(f"scan.py: couldn't save the results ({e.strerror or e}). Files that were not rewritten keep their "
              "previous contents, so the next scan reports these postings again.", file=sys.stderr)
        return 1


def unsent(data):
    """(posting keys, scan date) for the previous report when alert.py tried to send it and failed (it records that
    run in alert_state.json as failed_run), else None. A broken or missing file just means nothing to carry."""
    try:
        old = load_json(data / "report.json")
        sent = load_json(data / "alert_state.json", {})
    except UserError:
        return None
    if not (isinstance(old, dict) and isinstance(sent, dict)):
        return None
    run_id = old.get("run_id")
    if not run_id or sent.get("failed_run") != run_id or sent.get("alerted_run") == run_id:
        return None
    roles = old.get("new_roles") if isinstance(old.get("new_roles"), list) else []
    keys = [norm_url(r["url"]) for r in roles if isinstance(r, dict) and web_url(r.get("url"))]
    return (keys, str(old.get("date") or "")) if keys else None


def run(args, fetch, now):
    user_agent()  # a bad JOB_SCANNER_CONTACT is one clear error here, not a failure on every board
    data = data_dir(args.data_dir)
    raw = load_json(data / "settings.json")
    if raw is None:
        raise UserError(f"No settings.json in {data}. Run the skill's setup first (say: set up my job scanner), "
                        "or copy one of the examples in assets/ there and edit it.")
    settings = Settings(raw)
    boards = load_json(data / "boards.json", {})
    state = load_json(data / "state.json", {"roles": {}})
    if not isinstance(state, dict):
        raise UserError(f"{data / 'state.json'} isn't a scanner state file. Move it aside to start over.")

    report, lines, state = scan(settings, boards, state, now, baseline=args.baseline, fetch=fetch, unsent=unsent(data))
    if args.dry_run:
        print("\n".join(lines))
        return 0
    # The report is written before the state. If the run dies in between, the next scan reports these postings again,
    # which is the safe way round: a posting can be shown twice but can't be recorded as seen without being shown.
    write_json(data / "report.json", report)
    write_atomic(data / "report.md", "\n".join(lines) + "\n")
    write_json(data / "state.json", state)
    found = [r for r in report["new_roles"] if not r.get("carried_over")]  # carried ones are in the log already
    if found:
        try:
            append_matches(data / "matches.csv", found, report["date"])
        except OSError as e:
            print(f"scan.py: couldn't add to matches.csv ({e.strerror or e}); the report itself is complete.", file=sys.stderr)
    print("\n".join(lines[:2]))
    print(f"Report: {data / 'report.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
