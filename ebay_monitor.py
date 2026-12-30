#!/usr/bin/env python3
"""
eBay new-listing monitor -> Discord notifications.

Scrapes eBay's "newly listed" search results for one or more watches, classifies
each listing by grade bucket (ungraded / PSA 10 / BGS 10 / BGS 9.5 / other),
and posts a Discord webhook notification for each *new* listing that matches a
watch's wanted grade buckets.

Usage:
    python ebay_monitor.py            # loop forever at config poll interval
    python ebay_monitor.py --once     # single pass then exit (for Task Scheduler / cron)
    python ebay_monitor.py --dry-run  # scan + print matches, send nothing, don't record as seen
    python ebay_monitor.py --notify-existing   # on first run, notify for listings already up
"""

import argparse
import base64
import functools
import html
import json
import os
import random
import re
import sqlite3
import sys
import threading
import time
import unicodedata
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from urllib.parse import quote, urlencode

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

import market

try:
    from urllib3.util.retry import Retry
except Exception:  # very old urllib3 layout
    from requests.packages.urllib3.util.retry import Retry

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
DB_PATH = os.path.join(HERE, "seen.db")
LOG_PATH = os.path.join(HERE, "monitor.log")

# Keep the log from growing without bound: rotate to monitor.log.1 past this size.
LOG_MAX_BYTES = 2 * 1024 * 1024


class _Tee:
    """Write stdout/stderr to both the console and a rolling log file.

    Lets the scheduled task (launched via pythonw with no console) still leave a
    debuggable trail in monitor.log.
    """

    def __init__(self, stream, logfile):
        self.stream = stream
        self.logfile = logfile

    def write(self, data):
        try:
            if self.stream:
                self.stream.write(data)
        except Exception:
            pass
        try:
            self.logfile.write(data)
            self.logfile.flush()
        except Exception:
            pass

    def flush(self):
        for s in (self.stream, self.logfile):
            try:
                if s:
                    s.flush()
            except Exception:
                pass


def _rotate_log_if_large():
    """Single-generation rotation: if monitor.log exceeds LOG_MAX_BYTES, move it
    aside to monitor.log.1 (replacing any previous one) so the active file resets."""
    try:
        if os.path.getsize(LOG_PATH) < LOG_MAX_BYTES:
            return
    except OSError:
        return  # file doesn't exist yet — nothing to rotate
    try:
        os.replace(LOG_PATH, LOG_PATH + ".1")
    except OSError as e:
        print(f"log rotation warning: {e}", file=sys.stderr)


def enable_file_logging():
    try:
        _rotate_log_if_large()
        f = open(LOG_PATH, "a", encoding="utf-8")
        sys.stdout = _Tee(sys.stdout, f)
        sys.stderr = _Tee(sys.stderr, f)
    except Exception as e:
        print(f"could not open log file: {e}", file=sys.stderr)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
    # Chrome client hints + fetch metadata. A request MISSING these reads as a bot to
    # eBay's bot protection, which is quick to soft-block datacenter IPs (CI runners).
    # Sending a real browser's full header set materially lowers the block rate.
    "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
}

# eBay's bot protection 403s a cold request; visiting the homepage first seeds the
# cookies needed for search pages to return 200. We keep one session and re-prime
# it if a search ever comes back forbidden. The lock makes lazy init safe when
# watches are fetched concurrently (many threads may call get_session at once).
_SESSION = None
_SESSION_LOCK = threading.Lock()


def _build_session():
    """A requests.Session that auto-retries transient NETWORK failures (connection resets,
    read timeouts) with a short backoff. HTTP statuses are not retried here: these retries
    bypass the request throttle (a 5xx storm became 28 requests per search) and honour any
    Retry-After (which could stall a pass for hours). A 429/5xx/403 or a 'Pardon Our
    Interruption' page is retried by fetch_listings instead, throttled, re-priming cookies."""
    session = requests.Session()
    session.headers.update(HEADERS)
    retry = Retry(
        total=3,
        connect=2,
        read=1,
        status=0,
        backoff_factor=1.0,                 # 0s, 1s between retries
        allowed_methods=frozenset(["GET"]),
        raise_on_status=False,
        respect_retry_after_header=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def get_session(domain: str):
    global _SESSION
    if _SESSION is None:
        with _SESSION_LOCK:                 # double-checked: build + prime exactly once
            if _SESSION is None:
                s = _build_session()
                prime_session(domain, s)    # prime BEFORE publishing, so concurrent
                _SESSION = s                # workers never see a cookie-less session
    return _SESSION


def prime_session(domain: str, session=None):
    s = session if session is not None else _SESSION
    try:
        _throttle_request()  # the homepage hit counts toward eBay's burst detection too
        s.get(f"https://{domain}/", timeout=25)
    except Exception as e:
        print(f"session prime warning: {e}", file=sys.stderr)


# eBay rate-blocks on request BURSTS, not just average rate: in testing a sustained
# SEQUENTIAL ~27 req/min held fine, but the monitor's concurrent full-scan bursts
# (dozens of requests in ~1 min) tripped the block even at a much lower average.
# So enforce a global minimum spacing between eBay requests -> every scan becomes a
# smooth stream instead of a burst. Overridable via config "min_request_interval_seconds".
_MIN_REQUEST_INTERVAL = 2.0
# Adaptive pace multiplier (>= 1): raised when a pass's searches keep failing after their
# retries, decayed back toward 1 after passes where they don't. See adapt_pace().
_RATE_FACTOR = [1.0]
_MAX_RATE_FACTOR = 2.0
_LAST_REQUEST_AT = [0.0]
_THROTTLE_LOCK = threading.Lock()
# Per-pass eBay request outcomes (searches / ok / http403 / softblock / retry_ok / failed):
# reported after every pass and used by adapt_pace().
_FETCH_STATS = Counter()
_FETCH_STATS_LOCK = threading.Lock()


def _fstat(key, n=1):
    with _FETCH_STATS_LOCK:
        _FETCH_STATS[key] += n


def _throttle_request():
    with _THROTTLE_LOCK:
        interval = _MIN_REQUEST_INTERVAL * _RATE_FACTOR[0]
        # A little jitter (up to 20% of the interval) keeps the cadence from looking machine-
        # regular; it replaces the fixed extra pauses that used to come on top of the throttle.
        target = interval + random.uniform(0, 0.2 * interval) if interval > 0 else 0.0
        # monotonic: a wall-clock step can't stretch the wait (and it never exceeds one interval)
        wait = min(target, target - (time.monotonic() - _LAST_REQUEST_AT[0]))
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST_AT[0] = time.monotonic()


def adapt_pace(stats):
    """Adjust the request pace from one pass's outcomes -> (old_factor, new_factor).

    The signal is searches that FAILED after every retry, not 403s: from CI runners ~40-50% of
    first attempts draw a 403 at 2s and at 3s spacing alike, and the re-prime retry clears
    nearly all of them (~3-7% fail in the end), so slowing down on 403s only cost time. When
    more than 20% of a pass's searches fail anyway, slow every request down 1.5x (capped at
    _MAX_RATE_FACTOR); at 10% or less, ease back 15% toward the configured pace."""
    old = _RATE_FACTOR[0]
    searches = stats.get("searches", 0)
    failed = stats.get("failed", 0)
    if searches >= 5 and failed > 0.20 * searches:
        _RATE_FACTOR[0] = min(old * 1.5, _MAX_RATE_FACTOR)
    elif searches and failed <= 0.10 * searches:
        _RATE_FACTOR[0] = max(1.0, old * 0.85)
    return old, _RATE_FACTOR[0]

# ---------------------------------------------------------------------------
# Grade classification
# ---------------------------------------------------------------------------

# Unambiguous grader tokens — their mere presence means the card is slabbed.
GRADING_COMPANIES = [
    "PSA", "BGS", "BECKETT", "CGC", "SGC", "GMA", "HGA", "KSA", "AGS", "OCE"
]

# Buckets we can detect. Order matters: check specific grades first.
# The separator class allows the common "PSA-10" / "BGS-9.5" / "PSA10" spellings
# (not just "PSA 10"), which would otherwise fall through to other_graded.
_SEP = r"[\s\-.]*"
# Sellers put grade words between "PSA" and "10" ("PSA GEM MT 10", "PSA Grade 10").
# Allow those so such slabs classify as psa10, not other_graded. "GRADE" (not "GRADED")
# keeps "PSA Graded 10 Cards Lot" out of the psa10 bucket.
_PSA_LABEL = r"(?:(?:GEM|MINT|MT|GM|GRADE)" + _SEP + r")*"
_PSA10 = re.compile(r"\bPSA" + _SEP + _PSA_LABEL + r"10\b")
# Beckett puts its grade word BEFORE the number too ("BGS Gem Mint 9.5", "BGS Pristine 10",
# "Beckett Black Label 10"), so allow the same bounded grade-word run PSA/CGC do. Only grade
# WORDS (not "GRADE"/"GRADED") so "Beckett Graded 10 Cards Lot" stays other_graded.
_BGS_LABEL = r"(?:(?:GEM|MINT|MT|GM|PRISTINE|PERFECT|BLACK|GOLD|LABEL)" + _SEP + r")*"
_BGS95 = re.compile(r"\b(?:BGS|BECKETT)" + _SEP + _BGS_LABEL + r"9\.5\b")
_BGS10 = re.compile(r"\b(?:BGS|BECKETT)" + _SEP + _BGS_LABEL + r"10\b")
_BGS_LOWER = re.compile(r"\b(?:BGS|BECKETT)" + _SEP + _BGS_LABEL + r"(?:[1-8](?:\.5)?|9)\b(?![./]\d)")   # "BGS 9 MINT Beckett 10 Surface"
# CGC 10 comes in two tiers — "CGC 10 Gem Mint" and the all-10-subgrades "CGC 10
# Pristine" (also "Perfect") — both are grade-10 slabs, so bucket either as cgc10.
# (Beckett and CGC print "Gold Label" / "Black Label" on their top grades.)
# The label class only spans grade WORDS, so "CGC 9.5" still falls through to
# other_graded, and "CGC 10th"/"CGC 100" won't match (\b10\b needs a boundary).
_CGC_LABEL = r"(?:(?:GEM|MINT|MT|GM|PRISTINE|PERFECT|GOLD|LABEL)" + _SEP + r")*"
_CGC10 = re.compile(r"\bCGC" + _SEP + _CGC_LABEL + r"10\b")
# "is this graded at all?" — an unambiguous company token anywhere in the title.
# Trailing (?=\d|\b) — not a bare \b — so a grade digit GLUED to the company
# ("PSA9", "BGS9", "CGC9") still counts as a slab. A plain \b fails there because
# "A9" has no word boundary between letter and digit, silently leaking glued
# mid-grade slabs into 'ungraded'. (PSA10 is caught earlier by _PSA10; the "10"
# grades never reach here. ACE/TAG/ARS stay in _GRADED_NUM, which needs a digit.)
_GRADED_HINT = re.compile(
    r"\b(?:" + "|".join(GRADING_COMPANIES) + r")(?=\d|\b)", re.IGNORECASE
)
# ACE, TAG and ARS are real third-party graders but collide with the character
# "Ace", the word "tag", and common letters, so only count them as graders when
# immediately followed by a grade number ("ACE 10", "TAG 9.5", "ARS 10"). Bare
# "Portgas D. Ace" / "with tag" stay ungraded.
_GRADED_NUM = re.compile(r"\b(?:ACE|TAG|ARS)\s*(?:10|\d(?:\.\d)?)\b", re.IGNORECASE)
# Aspirational phrasing on RAW cards ("ready for PSA grading", "perfect for BGS") names
# a grader as a selling point, not the slab. Strip the grader in that context so the
# card stays 'ungraded' instead of being read as graded (and dropped from raw watches).
_ASPIRE_GRADE = re.compile(
    r"\b(?:ready|perfect|great|prepped|prime)\s+(?:for|to)\s+"
    r"(?:get\s+|be\s+|send\s+(?:in\s+|off\s+)?(?:for\s+|to\s+)?|have\s+|grade\s+|grading\s+)?"
    r"(?:" + "|".join(GRADING_COMPANIES) + r")\b",
    re.IGNORECASE,
)
# A grade-10 token as the three 10-buckets spell it (same grade words as _PSA_LABEL/_CGC_LABEL).
_G10 = r"(?:PSA|BGS|BECKETT|CGC)" + _SEP + r"(?:(?:GEM|MINT|MT|GM|GRADE|PRISTINE|BLACK|GOLD|LABEL)" + _SEP + r")*10"
# Raw cards pitched as grading candidates ("PSA 10 potential", "PSA 10?", "could be a PSA 10")
# or negated grades ("CGC 9.5 not PSA 10") are not 10 slabs: strip them before bucketing, or a
# raw copy fires a false "PSA 10 under target" @mention. Suffix words are limited to ones a real
# slab title doesn't use after its grade ("PSA 10 Ready to Ship" / "Quality Slab" / "Possible
# Pop" stay slabs); sports "Potential Penmanship/Materials/Signatures" inserts are exempt. A bare
# leading "potential PSA 10" is left alone: card names ("Awakened/Hidden Potential") collide.
_CANDIDATE_10 = re.compile(
    r"\b(?:" + _G10 + r"|GEM" + _SEP + r"MI?N?T" + _SEP + r"10)"
    r"(?:\s*\?|\s*[-:(]?\s*(?:candidate|contender|potential|prospect|worthy|hopeful)\b"
    r"(?!\s+(?:penmanship|materials?|signatures?)\b))"
    r"|\b(?:potential\s+for|possible|future|could\s+be|should\s+be|would\s+be|will\s+be|likely|easy|sure|not|no)"
    r"\s+(?:an?\s+)?" + _G10 + r"\b"
    # reversed / verb pitches (2026-11-07 review): "candidate for a PSA 10", "worthy of PSA 10",
    # "could grade PSA 10", "going for PSA 10"
    r"|\b(?:candidate|contender|worthy|prospect)\s+(?:for|of)\s+(?:an?\s+)?" + _G10 + r"\b"
    r"|\b(?:could|should|would|will|might|may)\s+(?:easily\s+)?grade\s+(?:an?\s+|as\s+(?:an?\s+)?|at\s+(?:an?\s+)?)?"
    + _G10 + r"\b"
    r"|\b(?:going|aiming|shooting)\s+for\s+(?:an?\s+)?" + _G10 + r"\b"
    # "if graded 100% PSA 10-9" (2026-12-28: a raw $245 card read as a PSA 10); "PSA 10 - 9/111" is a Lugia slab
    r"|\bif\s+(?:\w+\s+){0,2}?grade[ds]?\b[^,;|]{0,16}?\b" + _G10 + r"\b"
    r"|\bPSA" + _SEP + r"10[-/]9\b(?!\s*/?\s*\d)",
    re.IGNORECASE)
# A title that calls the card raw is never a slab, whatever grade it name-drops ("Raw - Could Grade
# PSA 10", "Raw PSA 10 Centering"): read as a PSA 10 it fires a false target @mention, and every
# target watch's raw price sits under its PSA 10 target. (0 of 7,852 real titles saying raw/ungraded
# were slabs, 2026-11-07.)
_RAW_WORD = re.compile(r"\b(?:raw|ungraded|un-graded|not\s+graded|non[-\s]?graded)\b", re.IGNORECASE)
# A slab whose grader is unnamed or not in our list ("Foil Graded", "PRISTINE 10 GOLD LABEL",
# "OCE - PRISTINE 10", "Ace Graded Mint 9"). Runs only after the psa10/bgs/cgc10 checks.
# Raw phrasings stay ungraded: "Un-/Non-/Pre-/Self-graded" (hyphenated or spaced), "never
# been / not (yet|professionally) / to be / getting graded", "graded?", and "Gem Mint 10
# candidate/potential/condition/centering" or a raw self-rating "Gem Mint 10/10".
_UNNAMED_SLAB = re.compile(
    r"(?<![\w-])(?<!\bto be )(?<!\bnot )(?<!\bnever )(?<!\bbeen )(?<!\bget )(?<!\bbe )"
    r"(?<!\bhand )(?<!\bself )(?<!\bnon )(?<!\bpre )(?<!\byet )(?<!\bgetting )"
    r"(?<!\bnot professionally )graded\b(?!\s*\?)"
    r"|\b(?:pristine|gem\s*mi?n?t)\s*10\b(?!\s*(?:candidate|potential|cond|quality|centering|\?|/))"
    r"|\b(?:gold|black)\s+label\b(?!\s*(?:candidate|potential))",
    re.IGNORECASE)


# PSA 9 (MINT): its own bucket, so a watch can opt in with "psa9" (watches that don't
# list it reject it exactly as they rejected 'other_graded'). Qualified slabs ("PSA 9 OC",
# "PSA 9 (MK)": off-center/marks/stain/print defect/out of focus/miscut, worth far less)
# and "PSA 9-10" / "9/10" / "9.5" forms stay other_graded.
_PSA9 = re.compile(r"\bPSA" + _SEP + _PSA_LABEL + r"9\b(?![.\-/]\d)(?!\s*\(?\s*(?:OC|ST|PD|OF|MK|MC)\b)")
_P9 = r"PSA" + _SEP + r"(?:(?:GEM|MINT|MT|GM|GRADE)" + _SEP + r")*9"
# Raw cards pitched as PSA 9 candidates ("PSA 9 potential", "PSA 9?", "could be a PSA 9").
_CANDIDATE_9 = re.compile(
    r"\b" + _P9 + r"\b(?:\s*\?|\s*[-:(]?\s*(?:candidate|contender|potential|prospect|worthy|hopeful)\b)"
    r"|\b(?:potential\s+for|possible|future|could\s+be|should\s+be|would\s+be|will\s+be|likely|easy|sure)"
    r"\s+(?:an?\s+)?" + _P9 + r"\b(?![.\-/]\d)"
    # "PSA 9-10" / "POT PSA 9/10" is a RANGE, never a real grade: a raw card pitched for grading.
    r"|\b(?:pot(?:ential)?\.?\s+)?PSA" + _SEP + r"9\s*[-/]\s*10\b",
    re.IGNORECASE)


# A PSA-10 *comparison* on another grader's slab ("CGC 10 PRISTINE (PSA 10+)", "BGS 9.5 (PSA 10
# equivalent)", "looks like a PSA 10") is not a PSA grade: strip it before bucketing. Only the
# "+" form counts ("(PSA 10)" alone is how some sellers write a real PSA 10), and it must be glued
# to the 10, so "PSA 10 + free toploader" stays a PSA 10.
_PSA_CMP = re.compile(
    r"\(\s*PSA" + _SEP + r"10\s*\+\s*\)"
    r"|\bPSA" + _SEP + r"10\+"
    r"|\bPSA" + _SEP + r"10\s+equiv\w*\b"
    r"|\b(?:like|equivalent\s+to)\s+(?:an?\s+)?PSA" + _SEP + r"10\b",
    re.IGNORECASE)
# ...and ANY "PSA 10" mention next to ANOTHER grader's grade is the same claim about that slab:
# "Espeon & Deoxys GX BGS 9.5 Tag Team Power Collection #SM240 (Psa 10)" (a $3,000 BGS 9.5 seen
# 2026-11-06), "CGC 10 Tyranitar V 155/163 ... CGC 10 PSA 10 XOVER" (CGC 10s at $550-595),
# "Pokemon BGS 9.5 Mewtwo & Mew GX #SM191 Tag Team Ton Promo 2019 PSA 10" ($2,500, 2026-11-07),
# "CGC 10 (=PSA 10)", "BGS 9.5 (PSA 10 Gem Mint)", "CGC 10 - PSA 10 Quality". Read as a PSA 10 it
# would fire a false "PSA 10 under target" @mention. The trailing run stops at another grader's
# name so it can't swallow the real grade. Without another grade, "(PSA 10)" stays a PSA 10.
_PSA10_PAREN = re.compile(
    r"[(\[]?\s*[=~/]?\s*\bPSA" + _SEP + _PSA_LABEL + r"10\b"
    r"(?:(?!\b(?:BGS|BECKETT|CGC|SGC|TAG|ACE|ARS|GMA|HGA|KSA|AGS|OCE)\b)[^)\]]){0,24}[)\]]?",
    re.IGNORECASE)
_OTHER_GRADE = re.compile(
    r"\b(?:BGS|BECKETT|CGC|SGC|ACE|TAG|ARS|GMA|HGA|KSA|AGS|OCE)" + _SEP
    + r"(?:(?:GEM|MINT|MT|GM|PRISTINE|PERFECT|BLACK|GOLD|LABEL)" + _SEP + r")*(?:10|\d(?:\.\d)?)\b"
    r"|\bCGC" + _SEP + r"PRISTINE\b",
    re.IGNORECASE)
# CGC's only "Pristine" grade is 10, so a number-less "CGC Pristine" is a CGC 10 slab.
_CGC_PRISTINE = re.compile(r"\bCGC" + _SEP + r"PRISTINE\b(?!\s*(?:candidate|potential|\?))", re.IGNORECASE)


def classify_grade(title: str) -> str:
    """Return a bucket key: 'psa10', 'bgs10', 'bgs9.5', 'cgc10', 'psa9', 'other_graded', or 'ungraded'."""
    raw = bool(_RAW_WORD.search(title or ""))
    title = _PSA_CMP.sub(" ", title)
    if _PSA10_PAREN.search(title) and _OTHER_GRADE.search(_PSA10_PAREN.sub(" ", title)):
        title = _PSA10_PAREN.sub(" ", title)
    title = _ASPIRE_GRADE.sub(" ", title)
    title = _CANDIDATE_10.sub(" ", title)
    title = _CANDIDATE_9.sub(" ", title)
    t = title.upper()
    if _PSA10.search(t):
        return "ungraded" if raw else "psa10"
    if _BGS95.search(t):
        return "ungraded" if raw else "bgs9.5"
    if _BGS10.search(t):
        return "ungraded" if raw else "other_graded" if _BGS_LOWER.search(t) else "bgs10"
    if _CGC10.search(t) or _CGC_PRISTINE.search(t):
        return "ungraded" if raw else "cgc10"
    if _PSA9.search(t):
        return "ungraded" if raw else "psa9"
    if _GRADED_HINT.search(title) or _GRADED_NUM.search(title) or _UNNAMED_SLAB.search(title):
        return "other_graded"
    return "ungraded"


# Any grader with a number ("PSA 8", "TAG 9.5"): the title itself says which grade the slab has.
_ANY_GRADE = re.compile(r"\bPSA" + _SEP + _PSA_LABEL + r"\d{1,2}(?:\.5)?\b|" + _OTHER_GRADE.pattern, re.IGNORECASE)


# ---------------------------------------------------------------------------
# Language detection (English-only by default)
# ---------------------------------------------------------------------------

# CJK / full-width chars incl. Hangul -> definitely a Japanese/Chinese/Korean listing.
_CJK = re.compile(r"[　-〿぀-ヿ㐀-䶿一-鿿ᄀ-ᇿ㄰-㆏가-힯＀-￯]")
_LANG_JP = re.compile(r"\b(japanese|japan|jpn|jp)\b", re.IGNORECASE)
_LANG_CN = re.compile(r"\b(chinese|china|chn|cn)\b", re.IGNORECASE)
_LANG_KR = re.compile(r"\b(korean|korea|kor)\b", re.IGNORECASE)
_LANG_EN = re.compile(r"\b(english|eng)\b", re.IGNORECASE)
# European-language prints: WOTC and modern sets were printed in DE/FR/IT/ES/PT/NL, all
# SHARING the English collector number — so an 'english' watch must DROP them (they are a
# different physical card). Full language words + ONLY the safe short abbreviations
# 'ita'/'ital'/'deu'. Deliberately NOT 'fr'/'de'/'it'/'es' — those collide with English
# words and with the 'FR' = Fair condition-grade abbreviation (would drop real English cards).
# "Latin American" is PSA's label for the Spanish print sold there ("POKEMON LATIN AMERICAN ASC", 2026-12-26).
# Indonesian and Thai prints: Latin and Thai letters, numbers of their own or the English ones (2026-12-30).
_LANG_EU = re.compile(
    r"\b(?:german|deutsch(?:e[rsn]?)?|french|fran[cç]ais(?:e|es)?|italian[oa]?|italien(?:ne)?|"
    r"spanish|espa[nñ]ol(?:a|as|es)?|portuguese|portugu[eê]s|dutch|nederlands|"
    r"allemand|spagnolo|tedesco|ita|ital|deu|latin[-\s]?american?|latam|indonesian?|bahasa|thai(?:land)?)\b",
    re.IGNORECASE,
)
# "NOT ENGLISH" / "Non-English Print" names a foreign print without naming the language
# (2026-11-07 review: it read as English, since only the English marker matched).
_NOT_EN = re.compile(r"\b(?:not|non)[-\s]?(?:english|eng)\b", re.IGNORECASE)
# Sellers of English cards often write "English NOT Japanese" / "not a Japan import" /
# "not the Japanese version"; the bare foreign word would otherwise flip the listing to
# that language and get it dropped by an English-only watch. Strip negated mentions before
# detecting. The optional filler allows ONE determiner/"from" between "not" and the language
# word ("not the/this/that/these/those/any/a/an Japanese", "not from Japan"); a single token
# keeps it from over-stripping "not the cheap Japanese knockoff" (an intervening non-language
# word blocks the match). The trailing group extends the strip across an ENUMERATED run
# ("not Japanese Chinese", "not Japanese/Korean") so a trailing language can't survive.
_NEG_LW = r"(?:japanese|japan|jpn|jp|chinese|china|chn|cn|korean|korea|kor|german|deutsch|french|francais|italian|italiano|spanish|espanol|portuguese|portugues|dutch|nederlands|ita|ital|deu)"
_NEG_LANG = re.compile(
    r"\bno[tn]\s+(?:(?:an?|the|this|that|these|those|any)\s+|from\s+)?" + _NEG_LW
    + r"(?:\s*(?:[/,&]|or|nor|and)?\s*" + _NEG_LW + r")*\b"
    r"|\bnon[-\s]?(?:japanese|japan|chinese|china|korean|korea)\b",
    re.IGNORECASE,
)


def title_language(title: str) -> str:
    """Best-effort language of a listing from its title.

    Returns 'english', 'japanese', 'chinese', 'korean', 'cjk' (foreign but
    unspecified), or 'unknown' (no language marker at all).
    """
    title = _NEG_LANG.sub(" ", title or "")
    # Explicit word markers win over raw script detection (a listing can contain
    # CJK but explicitly say "Japanese").
    if _LANG_CN.search(title):
        return "chinese"
    if _LANG_JP.search(title):
        return "japanese"
    if _LANG_KR.search(title):
        return "korean"
    if _CJK.search(title):
        return "cjk"
    if _LANG_EU.search(title):
        return "eu"
    if _NOT_EN.search(title):
        return "foreign"
    if _LANG_EN.search(title):
        return "english"
    return "unknown"


def passes_language(title: str, want: str) -> bool:
    """Does this listing match the watch's desired language?

    'english' (default): keep English + unmarked listings; drop anything flagged
    Japanese/Chinese/Korean/CJK. 'any': keep everything.
    """
    want = (want or "english").lower()
    if want == "any":
        return True
    lang = title_language(title)
    if want == "english":
        return lang in ("english", "unknown")
    if want == "japanese":
        return lang in ("japanese", "cjk")
    if want == "chinese":
        return lang in ("chinese", "cjk")
    if want == "korean":
        return lang in ("korean", "cjk")
    return True


# ---------------------------------------------------------------------------
# Title matching: card-number verification + junk/fake exclusion
# ---------------------------------------------------------------------------

# eBay fuzzy-matches card numbers, so a watch should list the exact identifier(s)
# in "require" (ALL must appear). These are dropped everywhere by default — they're
# proxies / replicas, not real singles.
# "extended art"/"extended artwork" cases are acrylic display-case MERCH printed with
# the card's art, not the card itself — drop them ("extendedart" is collision-free).
DEFAULT_EXCLUDE = ["proxy", "orica", "oricard", "custommade", "handmade", "metalcard",
                   "sealedbooster", "extended art", "custom art", "hand painted", "fan art",
                   # display/merch, not the single card: acrylic "card case" / "display case"
                   # products printed with the card art, and playmats. ("card in case" is NOT
                   # matched — the merch says "card case"/"case display" as adjacent tokens.)
                   "card case", "case display", "display case", "playmat",
                   # novelty merch / fan-made fakes seen passing as raw singles ('$6 Mew ex
                   # 232/091 SIR (Keychain)', '...Card Blanket 50x60', '*Fantasy Art*',
                   # 'Hand Drawn DIY'); _norm makes 'keychain' cover 'key chain' too.
                   "keychain", "blanket", "fantasy art", "hand drawn", "novelty",
                   # figures / toys that reuse the card or set name ('Tamashi Logotype Luffy
                   # Figure ... 3rd Anniversary Set'). 'tamashi' also covers 'tamashii'. NOT
                   # 'toy' (it would hit 'Toys R Us' promos). These are global with no per-watch
                   # opt-out: a watch for a figure-bundled promo card can't use these words.
                   "figure", "figurine", "figuarts", "tamashi", "logotype", "statue",
                   "nendoroid", "funko", "acrylic stand",
                   # fakes that say so (2026-11-07 review): a "$15 ... PSA 10 Replica Slab" or a
                   # "Fan Made ... Custom Slab" fired PSA 10 targets. Not bare "custom": "No Customs Fees".
                   "replica", "fan made", "fanmade", "custom slab", "custom label"]
# Whole words only: as a normalized substring 'plush' hits "plus hard case". Coins since 2026-12-25 (a "Lugia ... Metal
# Flip Coin Neo Genesis" pinged as the card; a "coin error" is a real misprint), a sticker from a Sticker Collection
# box is a real card, and "gold metal" is a novelty copy.
_MERCH_RE = re.compile(r"\b(?:plush(?:y|ies?)?|coins?(?!\s+error)|stickers?(?!\s+collection)|poster\s+print|"
                       r"gold\s+metal|metal\s+gold)\b", re.IGNORECASE)
# An ungraded copy whose title says this is most likely a gold-coloured or fan-made one, number and all: it still pings,
# but isn't @mentioned as a deal. (Of 2,108 titles of ungraded watched cards: three, all of them such copies, 2026-12-30.)
_COPY_RE = re.compile(r"\b(?:gold(?!\s*(?:star|label|,|&|and\b|silver))|metal|unofficial|customi[sz]ed|custom\s+(?:card|holo|foil)|"
                      r"re-?print(?:s|ed)?)\b", re.IGNORECASE)


@functools.lru_cache(maxsize=65536)
def _norm(s: str) -> str:
    """Lowercase and strip non-alphanumerics so 'OP05-119' == 'op05 119' == 'op05119'. Accents and
    full-width forms fold to plain letters first ('Pokémon' -> 'pokemon', 'Française' ->
    'francaise', '０９１／１４１' -> '091141'); they used to be dropped outright ('pokmon', so a
    'francais' exclude could never catch 'Française')."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", s.lower())


# Normalize the constant exclude list once, not per-listing.
_DEFAULT_EXCLUDE_NORM = [_norm(t) for t in DEFAULT_EXCLUDE if _norm(t)]


# A title with 2+ *distinct* card numbers (e.g. "OP12-015 + ST26-005 + OP02-062")
# is a multi-card lot/bundle, not the single card a watch is tracking. We require
# the dash form (OP06-101) — real lots use it, and it avoids false hits on set
# code + year adjacency like "OP15 2026".
_CARDNUM_RE = re.compile(r"\b[a-z]{2,4}\d{1,2}-\d{2,4}\b", re.IGNORECASE)
# Pokemon-style collector numbers (e.g. "232/091"). Two DIFFERENT numbers sharing the
# same set total (denominator) is a same-set multi-card lot ("232/091 + 216/091").
_PKMN_NUM_RE = re.compile(r"\b(\d{1,3})/(\d{2,3})\b")
# A sibling number named in a comparison/negation ("... not the VMAX 218/203",
# "not 130/196", "vs 85/124") is disambiguation on a SINGLE card, not a lot. Strip it
# before counting so number-identified watches aren't dropped by is_lot.
_CMP_NUM_RE = re.compile(
    r"\b(?:not|no|vs\.?|versus|rather than|instead of|isn'?t|aren'?t)\b"
    r"(?:\s+\w+){0,3}?\s+\d{1,3}/\d{2,3}\b",
    re.IGNORECASE,
)


def is_lot(title: str) -> bool:
    """True if the title references two or more different card numbers (One Piece
    dash codes, or two Pokemon numbers sharing a set total)."""
    nums = {m.lower() for m in _CARDNUM_RE.findall(title)}
    if len(nums) >= 2:
        return True
    title = _CMP_NUM_RE.sub(" ", title)   # drop "not the <sibling>/<denom>" comparisons
    by_denom = {}
    for num, den in _PKMN_NUM_RE.findall(title):
        by_denom.setdefault(den, set()).add(num)
    return any(len(v) >= 2 for v in by_denom.values())


# Sealed product and bulk/quantity listings that mention the target card otherwise
# pass the require filter (is_lot only catches multi-*number* titles). Match these on
# the RAW title with WORD BOUNDARIES — a normalized-substring test would misfire
# ("holotcg" contains "lot", "trumpetbandit" contains "etb"). One central gate means
# watches no longer each re-list these terms.
_BULK_SEALED_RE = re.compile(
    r"\b(?:"
    r"booster box(?:es)?|booster bundles?|booster packs?|"
    r"elite trainer box(?:es)?|elite trainer|etb|"
    r"premium collection|ultra premium collection|collection box(?:es)?|"
    r"build ?(?:&|and) ?battle|"
    r"master set|complete set|master collection|cards? collections?|"
    r"bulk|play ?sets?|(?:lot|set|pack) of (?:two|three|four|five|six|\d+)|"
    r"lot of \d+|\d+ ?cards? lots?|cards? lots?|(?<!not a )lots?|"
    r"bundles?|jumbos?|oversized"
    r")\b"
    # quantity multiples: "Series 1 X6", "x2" (not "Charizard X 25/108" / "EX X 13/106")
    r"|(?<![\w/.\-])x\s?[2-9]\d?(?![\w/.\-])",
    re.IGNORECASE,
)


def is_bulk_or_sealed(title: str) -> bool:
    """True if the title is sealed product or a bulk/quantity lot (not a single card)."""
    return bool(_BULK_SEALED_RE.search(title or ""))


# Pokemon hit points are always a multiple of 10 ("80 HP", "HP 120", "310HP"); a card/set
# number before HP ("10/127 HP", "POP Series 1 HP") is a condition grade, so keep those.
_HITPOINTS_RE = re.compile(r"(?<![/\d])\b[1-9]\d?0\s*hp\b|\bhp\s*[1-9]\d?0\b", re.IGNORECASE)
_PLAYED_RE = re.compile(
    r"(?<!no )(?<!non-)\b(?:damaged?(?![\s-]*free)|dmg|heavily[\s-]*played|heavy[\s-]*play(?:ed)?|"
    r"moderately[\s-]*played|poor(?:\s+condition)?|creas(?:e[ds]?|ing)|water[\s-]*damage|hp|mp|"
    # a bare "Played" condition (2026-10-18: "Holo Played", "DOUBLE HOLO ERROR Played"), but
    # never Lightly Played (LP), which still alerts, or "never/not played"
    r"(?<!lightly )(?<!lightly-)(?<!light )(?<!light-)(?<!never )(?<!not )played)\b",
    re.IGNORECASE)


def is_played(title):
    """Seller-declared played/damaged condition (MP/HP/DMG/creased/Played...), hit points excluded.

    A played or damaged raw copy never alerts (owner's choice, 2026-10-18; a watch can opt back in
    with "exclude_played": false) and is kept out of the raw asking reference. Lightly Played
    (LP) is not "played" here."""
    return bool(_PLAYED_RE.search(_HITPOINTS_RE.sub(" ", title or "")))


# "not the VMAX 218/203", "(Not SM240 Promo)", "non holo 20/75": a number or promo code named to rule
# a sibling OUT. Up to two words between, each starting with a letter; never "not Japanese/..."
# (a language aside, handled by the language gate), and never "vs": Pokemon VS is a set name
# ("Karen's Umbreon Holo VS 091/141" is 30 of 30 real "vs + number" titles, 2026-11-07).
_NEG_ID_RE = re.compile(
    r"\b(?:not|non|rather\s+than|instead\s+of|isn'?t|aren'?t)\b"
    r"(?!\s+(?:an?\s+|the\s+|from\s+)?" + _NEG_LW + r"\b)"
    r"(?:\s+[a-z][\w'-]*){0,2}?\s+#?(?:\d{1,3}/\d{2,3}|[a-z]{1,4}-?\d{2,4})\b",
    re.IGNORECASE)


def _require_ok(nt: str, require) -> bool:
    """AND of clauses; each clause is a string (must be present) or a list of
    alternatives (at least one must be present)."""
    if isinstance(require, str):
        require = [require]     # a bare string is ONE clause (iterating it split it into letters)
    for clause in (require or []):
        if isinstance(clause, (list, tuple)):
            if not any(_norm(alt) in nt for alt in clause if _norm(alt)):
                return False
        elif _norm(clause) not in nt:
            return False
    return True


def matches_filters(title: str, require, exclude, match_any=None) -> bool:
    """True if the title matches the card and hits no 'exclude' term.

    Excludes are always applied. The card is identified by either:
      - a single `require` signature (AND of clauses, each clause str or alias-list), or
      - `match_any`: a list of signatures — match if ANY one fully matches. This is
        how a name-based fallback works, e.g. one signature keyed on the card number
        and another on character-name + descriptors for listings that omit the number.
    """
    nt = _norm(title)
    for t in _DEFAULT_EXCLUDE_NORM:
        if t in nt:
            return False
    if _MERCH_RE.search(title or ""):
        return False
    # Per-watch excludes judge the title without negated language words: "English NOT German"
    # is not a German print, but a 'german' exclude used to drop it.
    ex_nt = _norm(_NEG_LANG.sub(" ", title or "")) if exclude else nt
    for term in (exclude or []):
        t = _norm(term)
        if t and t in ex_nt:
            return False
    # The card's identity is matched without numbers named only to rule them out ("Rayquaza V
    # 194/203 ... Not the VMAX 218/203" is not the VMAX; "(Not SM240 Promo)").
    id_nt = _norm(_NEG_ID_RE.sub(" ", title or ""))
    if match_any:
        if isinstance(match_any, str):
            match_any = [match_any]
        return any(_require_ok(id_nt, sig) for sig in match_any)
    return _require_ok(id_nt, require)


# The numbers a title gives as a card's own: "218/203", "#218", "SM191", "003/017" (never a cert number).
_OWN_NUM_RE = re.compile(r"(?<![\d.$,])(\d{1,3})\s*/\s*\d{2,3}(?!\d)|#\s*(?:sm\s*)?0*(\d{1,3})(?![\d.,]\d|\d)|\bsm\s?-?(\d{2,3})\b",
                         re.IGNORECASE)


_SET_NUM_RE = re.compile(r"(?<![\d.$,/])(\d{1,3})\s?/\s?(\d{2,3})(?![\d/])")


def names_other_card(title, watch) -> bool:
    """Does the title give a card number, but not this card's? "Lugia 20/64 Neo Genesis" has every word the Lugia 9/111 is
    recognised by. (Only for a watch with a "catalog" "number"; "9/10" is a rating, so the set must have 15 or more.)"""
    cat = watch.get("catalog")
    own = str(cat.get("number") or "") if isinstance(cat, dict) else ""
    numbers = {int(a) for a, b in _SET_NUM_RE.findall(_NEG_ID_RE.sub(" ", title or "")) if int(b) >= 15}
    return bool(own.isdigit() and numbers and int(own) not in numbers)


def catalog_match(listing, watch) -> bool:
    """Is a listing whose title the watch's rules don't recognise its card all the same, going by eBay's
    catalogue number (API searches only)? PSA's own label for the Rayquaza VMAX 218 is "... SECRET FULL
    ART/RAYQUAZA VMAX", word for word that of the rainbow 217: only the catalogue number tells them apart.

    config "catalog": {"epids": [numbers], "title": [words the title must have], "number": "218", and
    optionally "not": [words that rule it out], "min_price": n}. Sellers misfile cards too, so the title
    must have the card's name, none of the watch's excludes, and no other card number than its own."""
    cat = watch.get("catalog")
    if (not isinstance(cat, dict) or not cat.get("title") or not listing.get("epid")
            or listing["epid"] not in {str(e) for e in cat.get("epids") or ()}
            or is_price_range(listing.get("price_str"))):            # a "pick your card" page
        return False
    if not matches_filters(listing["title"], cat["title"], watch.get("exclude")):
        return False
    title = _NEG_ID_RE.sub(" ", listing["title"])
    if any(re.search(rf"\b{re.escape(str(t))}\b", title, re.IGNORECASE) for t in cat.get("not") or ()):
        return False
    numbers = {int(next(g for g in found if g)) for found in _OWN_NUM_RE.findall(title)}
    if numbers and cat.get("number") and int(cat["number"]) not in numbers:
        return False
    return listing.get("price_low") is None or listing["price_low"] >= (cat.get("min_price") or 0)


# ---------------------------------------------------------------------------
# Seller/item region (from the listing's "Located in <country>")
# ---------------------------------------------------------------------------

def canon_region(text: str):
    """Normalize a location string to 'US', 'CA', 'OTHER', or None (unknown)."""
    low = (text or "").strip().lower()
    if not low:
        return None
    if re.search(r"\bunited states\b", low) or low in {"us", "usa", "u.s.", "u.s.a."}:
        return "US"
    if re.search(r"\bcanada\b", low) or low == "ca":
        return "CA"
    return "OTHER"


def passes_region(location, allowed, allow_unknown):
    """True if the listing's location is in `allowed` (a set of canonical codes).
    Unknown locations pass only when allow_unknown is True."""
    reg = canon_region(location)
    if reg is None:
        return allow_unknown
    return reg in allowed


GRADE_LABELS = {
    "psa10": "PSA 10",
    "bgs10": "BGS 10",
    "bgs9.5": "BGS 9.5",
    "cgc10": "CGC 10",
    "psa9": "PSA 9",
    "other_graded": "Graded (other)",
    "ungraded": "Ungraded / Raw",
}

GRADE_COLORS = {
    "psa10": 0xD32F2F,      # red
    "bgs10": 0x1565C0,      # blue
    "bgs9.5": 0x00897B,     # teal
    "cgc10": 0xEF6C00,      # orange
    "psa9": 0xE57373,       # light red
    "other_graded": 0x8E24AA,  # purple
    "ungraded": 0x616161,   # grey
}

GRADE_EMOJI = {
    "psa10": "🔴",
    "bgs10": "🔵",
    "bgs9.5": "🟢",
    "cgc10": "🟠",
    "psa9": "🟥",
    "other_graded": "🟣",
    "ungraded": "⚪",
}

GRADE_COMPANY = {
    "psa10": "PSA",
    "bgs10": "BGS (Beckett)",
    "bgs9.5": "BGS (Beckett)",
    "cgc10": "CGC",
    "psa9": "PSA",
    "other_graded": "Graded",
    "ungraded": "Raw / Ungraded",
}

# ---------------------------------------------------------------------------
# eBay scraping
# ---------------------------------------------------------------------------

ITEM_ID_RE = re.compile(r"/itm/(?:[^/]+/)?(\d{9,})")

# eBay appends accessibility/boilerplate noise to the scraped title text.
_TITLE_NOISE = re.compile(r"\s*Opens in a new window or tab\s*", re.IGNORECASE)


def clean_title(title: str) -> str:
    """Strip eBay boilerplate ('New Listing', 'Opens in a new window or tab') and
    collapse whitespace to a single clean line."""
    title = re.sub(r"^\s*New Listing\s*", "", title, flags=re.IGNORECASE)
    title = _TITLE_NOISE.sub(" ", title)
    return re.sub(r"\s+", " ", title).strip()


def _cell_text(li, selector):
    """Collapsed text of the first element matching selector inside li, or None."""
    e = li.select_one(selector)
    if not e:
        return None
    val = " ".join(e.get_text(" ", strip=True).split())
    return val or None


# eBay's item-location filter for active searches (3 = North America, 1 = US only). Part of every
# watch's rules signature (as is Buy-It-Now-only, LH_BIN=1, for watches that skip auctions):
# changing it changes which listings a search returns, so the watches re-baseline silently
# instead of pinging the older listings it newly surfaces as "new".
SEARCH_PREFLOC = "3"


def build_search_url(domain: str, query: str, sold: bool = False, worldwide: bool = False,
                     params=None) -> str:
    """`params` adds or overrides URL parameters (e.g. LH_BIN=1 Buy It Now only, _ipg page
    size, _udlo/_udhi price band)."""
    extra, params = params, {"_nkw": query, "_ipg": "60"}
    if sold:
        # completed + sold listings = real recent sales (for market-price estimation).
        params.update({"LH_Sold": "1", "LH_Complete": "1", "_sop": "13"})
    else:
        params["_sop"] = "10"     # newest first
        if not worldwide:
            # Force North-America-located items (LH_PrefLoc=3; 1 = US only). eBay geo-
            # localizes results by the caller's IP, and cloud runners can get a Japan-only,
            # yen-priced result set (breaking the region filter -> 0 matched, and price
            # parsing -> garbage); this surfaces North American listings regardless of runner
            # geo. US-only (=1) kept Canadian sellers out of the main results (they showed only
            # in the international block eBay appends), although CA is an allowed region.
            params["LH_PrefLoc"] = SEARCH_PREFLOC
        # worldwide=True (an `all_regions` watch for an import-only card): OMIT the
        # location filter so eBay returns items from ALL locations. Default (no
        # LH_PrefLoc) is a strict superset of US-only, so this can only add listings.
    params.update(extra or {})
    return f"https://{domain}/sch/i.html?" + urlencode(params)


_MONTHS = {mo: i for i, mo in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


_LISTED_RE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-(\d{1,2}) (\d{1,2}):(\d{2})\b")


def _pacific_utcoffset(local):
    """UTC offset of US Pacific time at a naive local datetime (DST: 2nd Sun Mar - 1st Sun Nov)."""
    mar1, nov1 = datetime(local.year, 3, 1), datetime(local.year, 11, 1)
    start = mar1 + timedelta(days=(6 - mar1.weekday()) % 7 + 7, hours=2)
    end = nov1 + timedelta(days=(6 - nov1.weekday()) % 7, hours=2)
    return timedelta(hours=-7) if start <= local < end else timedelta(hours=-8)


def _parse_listed_at(li_text, now=None):
    """When the listing went live, from the 'Oct-18 17:57' stamp eBay shows on newest-first
    results (US Pacific time, no year) -> aware UTC datetime, or None."""
    mt = _LISTED_RE.search(li_text or "")
    if not mt:
        return None
    now = now or datetime.now(timezone.utc)
    mo, day, hh, mi = _MONTHS[mt.group(1).lower()], int(mt.group(2)), int(mt.group(3)), int(mt.group(4))
    for year in (now.year, now.year - 1):   # no year shown: the latest one not in the future
        try:
            local = datetime(year, mo, day, hh, mi)
        except ValueError:
            continue    # 'Feb-29' in a non-leap year: it can only be an earlier year's stamp
        utc = (local - _pacific_utcoffset(local)).replace(tzinfo=timezone.utc)
        if utc <= now + timedelta(days=1):
            return utc
    return None


def _parse_sold_date(li_text):
    """Extract 'Sold <Mon> <D>[, <YYYY>]' -> ISO date string, or None."""
    mt = re.search(r"\bSold\s+([A-Za-z]{3})\s+(\d{1,2})(?:,?\s*(\d{4}))?", li_text, re.IGNORECASE)
    if not mt:
        return None
    mo = _MONTHS.get(mt.group(1).lower())
    if not mo:
        return None
    day = int(mt.group(2))
    if mt.group(3):
        year = int(mt.group(3))
    else:
        # eBay omits the year for recent sales. Default to this year, but if that
        # lands in the future (e.g. "Sold Dec 30" seen in January), it's last year.
        now = datetime.now(timezone.utc)
        year = now.year
        try:
            if datetime(year, mo, day, tzinfo=timezone.utc) > now + timedelta(days=2):
                year -= 1
        except ValueError:
            pass
    try:
        return f"{year:04d}-{mo:02d}-{day:02d}"
    except Exception:
        return None


# eBay.com shows most prices in USD, but Canadian sellers render as "C $12.00" and
# other regions in their own currency. We must NOT treat "C $80" (CAD) as 80 USD
# when comparing to a USD sold-median — that manufactures fake "below market" deals.
# Order matters: the more specific "C $" / "AU $" are tested before a bare "$".
_CURRENCY_PATTERNS = [
    ("CAD", re.compile(r"\bC\s*\$|\bCA\s*\$|\bCAD\b", re.IGNORECASE)),
    ("AUD", re.compile(r"\bAU\s*\$|\bAUD\b", re.IGNORECASE)),
    # Other dollar-family currencies overseas sellers render (mostly on all_regions/
    # worldwide watches). Prefix-qualified so they're recognised as their OWN code before
    # the bare "$" USD catch-all — otherwise "HK $95"/"NT$990"/"R$50" all read as 95/990/50
    # USD and pollute the (USD) references / fake below-market + price-target alerts. The
    # multi-letter prefixes precede the single-letter S$ (SGD) / R$ (BRL) so they win.
    ("HKD", re.compile(r"\bHK\s*\$|\bHKD\b", re.IGNORECASE)),
    ("NZD", re.compile(r"\bNZ\s*\$|\bNZD\b", re.IGNORECASE)),
    ("TWD", re.compile(r"\bNT\s*\$|\bTWD\b", re.IGNORECASE)),
    ("MXN", re.compile(r"\bMX\s*\$|\bMXN\b", re.IGNORECASE)),
    ("SGD", re.compile(r"\bS\s*\$|\bSGD\b", re.IGNORECASE)),
    ("BRL", re.compile(r"\bR\s*\$|\bBRL\b", re.IGNORECASE)),
    ("GBP", re.compile(r"£|\bGBP\b")),
    ("EUR", re.compile(r"€|\bEUR\b")),
    # Yen (¥ / 円) and Won (₩): eBay can serve these to non-US-geo callers. If not
    # detected, "¥893,534" parses as $893,534 and poisons the USD references.
    ("JPY", re.compile(r"¥|円|\bJPY\b")),
    ("KRW", re.compile(r"₩|\bKRW\b")),
    ("USD", re.compile(r"\bUS\s*\$|\bUSD\b|\$")),
    # Any other currency marker (CHF, PHP, RM, Rp, ₱, ₹, "500 kr", "zł") is still NOT USD:
    # a bare number stays None (ebay.com-unmarked = USD), anything else is excluded from
    # the USD references and price targets instead of being read as dollars.
    ("OTHER", re.compile(r"[^\d\s.,]")),
]


def detect_currency(text: str):
    """Best-effort ISO currency code for a price string, or None if no marker."""
    for code, pat in _CURRENCY_PATTERNS:
        if pat.search(text or ""):
            return code
    return None


def parse_price(text: str):
    """Return (display_string, low_float_or_None, currency_or_None)."""
    text = " ".join(text.split())
    currency = detect_currency(text)
    # Starts at a DIGIT: '[\d,]+' matched a lone comma ("See price, $12.99") and float(',') raised,
    # which lost the whole results page.
    m = re.search(r"\d[\d,]*(?:\.\d+)?", text.replace("$", ""))
    try:
        low = float(m.group(0).replace(",", "")) if m else None
    except ValueError:
        low = None
    return text, low, currency


# A multi-variation listing's shown price is a RANGE ("$0.99 to $899.99"); its low end is some other
# variation's price, so it is never compared with a price target (a "You Pick" page naming the
# card would have @mentioned at $0.99).
_PRICE_RANGE = re.compile(r"\d\s*to\s*\D{0,4}\d", re.IGNORECASE)


MULTI_OPTION = "(multiple options)"   # how a multi-variation listing's price is marked in API mode


def is_price_range(price_str) -> bool:
    return bool(_PRICE_RANGE.search(price_str or "")) or MULTI_OPTION in (price_str or "")


def _fmt_price(v):
    return f"${v:,.2f}" if v is not None else "N/A"


def _looks_blocked(text: str) -> bool:
    """eBay's soft block ('Pardon Our Interruption') returns HTTP 200 with no
    listings — detect it so we can re-prime and retry instead of reporting 0."""
    low = text.lower()
    if any(sig in low for sig in (
        "pardon our interruption", "checking your browser", "please verify you are a human",
        "access to this page has been denied", "unusual traffic", "are you a robot",
        "px-captcha", "/px/captcha", "captcha-delivery",
    )):
        return True
    # No listing containers AND suspiciously short -> not a real results page.
    return "s-item__link" not in text and "s-card" not in text and len(text) < 60000


_RELEVANCE_STOP = frozenset(_norm(w) for w in (
    "pokemon card cards holo rare japanese english the and one piece game promo series art alt "
    "full set tcg psa cgc bgs edition 1st sealed version bandai foil reverse alternate illustration "
    "special secret deck pack vs sp sec sir ex gift unlimited new mint gem graded vintage japan "
    "wotc black star league sv swsh for with").split())


def _query_tokens(query):
    """Distinctive query words to look for in result titles (normalised like _norm).
    Non-ASCII (CJK) words are skipped — eBay US often ignores them, so their absence
    from titles proves nothing — as are stop-words, bare years and <3-char fragments.
    eBay OR groups "(a,b,c)" count each alternative (a title needs any one token).
    A search by catalogue number, item details or photo has none: its results needn't share any word."""
    if is_epid_query(query) or (query or "").startswith((_DETAILS_LABEL, "photo:", "alike:")):
        return []
    out = []
    for raw in re.split(r"[\s(),]+", (query or "").lower()):
        if not raw.isascii():
            continue
        n = _norm(raw)
        if not n or n in _RELEVANCE_STOP or re.fullmatch(r"(?:19|20)\d\d", n):
            continue
        if len(n) >= 4 or (len(n) >= 3 and re.search(r"\d", n)):
            out.append(n)
    return out


# Degraded/soft-block pages still carry s-card items (generic, unrelated listings), so
# _looks_blocked() passes them and they were counted as "scraped" (production: "1654
# listings scraped but 0 matched"). Real pages: >=40% of titles carry a distinctive query
# token (corpus of 129 real queries: min 0.40 even truncated to 10 items, median 1.00);
# a generic page scores <=0.05. 0.2 sits in the gap on both sides.
_RELEVANCE_MIN_ITEMS = 8
_RELEVANCE_MIN_FRAC = 0.2


def _irrelevant_page(query, listings, min_frac=_RELEVANCE_MIN_FRAC):
    toks = _query_tokens(query)
    if not toks or len(listings) < _RELEVANCE_MIN_ITEMS:
        return False
    hits = sum(1 for x in listings if any(t in _norm(x["title"]) for t in toks))
    return hits < min_frac * len(listings)


# Health diagnosis ONLY — listings are never dropped on this signal: eBay pads thin real
# result sets with off-query items, so a sparse genuine page can score low too. A scan in
# which EVERY judgeable page was off-query (and nothing matched) is a soft-block.
_PAGE_STATS = {"pages": 0, "irrelevant": 0}
_PAGE_STATS_LOCK = threading.Lock()


# BeautifulSoup backend for search pages (~2 MB each).
_HTML_PARSER = "html.parser"


class _Results(list):
    """A list of listings that also says what was actually fetched: page_ok (fetch_listings:
    a real results page was parsed, possibly empty; a persisted soft-block gives a plain [])
    and q_ok (fetch_all: the queries whose page was real AND on-topic)."""
    page_ok = False
    q_ok = frozenset()
    q_err = frozenset()      # fetch_all: queries whose fetch raised or returned no real page
    total = 0                # API: how many listings match the search in all


# Block breaker (2026-11-09): from ~21:30 UTC eBay's bot protection (Akamai) refused EVERY search
# from the monitor, on GitHub runners and from a home connection alike (the homepage still loaded
# at first; by ~03:50 UTC it was refused too). The monitor kept its full pace through it: ~1,000
# refused requests per full pass, then 4 sweeps every ~90 s, each tried 4 times. Once this many searches IN A ROW fail every attempt,
# eBay is blocking the monitor rather than throttling single requests (normally ~45% of first
# attempts draw a 403 and ~97% succeed within 4): searches pause, one probe goes out every
# BLOCK_PROBE_SECONDS, and the first answered search resumes scanning.
# That block was still on six weeks later, with every segment tripping the breaker afresh and
# probing on: ~2,000 refused requests a day from a runner kept busy around the clock. So the
# state is saved in seen.db (meta ebay_block: a new segment carries on from it), and a refusal
# that has lasted BLOCK_PARK_HOURS PARKS the monitor: the run ends instead of idling (step output
# parked=1: the workflow queues no successor) and GitHub's schedule starts the next check. It
# fires every 3-8 h, sometimes less often (measured 2026-12), so nearly every fire is a check.
BLOCK_AFTER_FAILED_SEARCHES = 15
BLOCK_PROBE_SECONDS = 900
BLOCK_PARK_HOURS = 6
BLOCK_PARKED_PROBE_HOURS = 3
HEALTH_REMIND_HOURS = 24   # a health DOWN still unresolved this long after its last notice is re-sent
# reason: None = refused (or failing) on every try; the API adds 'keys' / 'denied' / 'quota'.
EBAY_BLOCK = {"fails": 0, "since": None, "next_probe": 0.0, "reason": None, "detail": ""}
_BLOCK_LOCK = threading.Lock()


class EbayBlocked(Exception):
    """Raised instead of requesting eBay while the block breaker is open (EBAY_BLOCK)."""


def ebay_blocked() -> bool:
    return EBAY_BLOCK["since"] is not None


def _long_block() -> bool:
    return ebay_blocked() and datetime.now(timezone.utc) - EBAY_BLOCK["since"] >= timedelta(hours=BLOCK_PARK_HOURS)


def block_parked() -> bool:
    """Should the run end instead of waiting for eBay? Yes after BLOCK_PARK_HOURS of refusals, and
    at once when the API turned the keys down: a run's secrets are fixed when it is queued, so only
    a later run can bring better ones. (A used-up daily API quota never parks: it ends at a known time.)"""
    if not ebay_blocked() or EBAY_BLOCK.get("reason") == "quota":
        return False
    return EBAY_BLOCK.get("reason") in ("keys", "denied") or _long_block()


def block_probe_seconds() -> float:
    return BLOCK_PARKED_PROBE_HOURS * 3600.0 if _long_block() else float(BLOCK_PROBE_SECONDS)


def _block_gate(sold=False):
    """Raise EbayBlocked while the breaker is open, except for the one search whose turn it is to
    probe. The probe keeps the normal retries: ~45% of first attempts from a runner draw a random
    403 even when eBay is fine, so a single try would miss a recovery about half the time. Sold
    lookups (which need a sign-in anyway) are skipped and never take the probe slot; they never
    count toward tripping or clearing the breaker either."""
    if not ebay_blocked():
        return
    if sold:
        raise EbayBlocked("eBay is refusing the monitor's searches (sold lookup skipped)")
    with _BLOCK_LOCK:
        every = block_probe_seconds()
        if time.monotonic() < EBAY_BLOCK["next_probe"]:
            raise EbayBlocked(f"eBay is refusing the monitor's searches (paused; probing every {every / 60:.0f} min)")
        EBAY_BLOCK["next_probe"] = time.monotonic() + every


def _block_note(answered: bool, reason=None, detail="", retry_in=None):
    """Record one search's outcome (all attempts refused, or answered) for the block breaker.
    `reason` (API only) = why no search can work for now, so the breaker opens at once rather than
    after BLOCK_AFTER_FAILED_SEARCHES; `retry_in` = seconds until trying again makes sense."""
    with _BLOCK_LOCK:
        if answered:
            if EBAY_BLOCK["since"] is not None:
                print(f"eBay is answering searches again (refused since {EBAY_BLOCK['since']:%Y-%m-%d %H:%M} "
                      "UTC): scanning resumes.")
            EBAY_BLOCK.update(fails=0, since=None, reason=None, detail="")
            return
        EBAY_BLOCK["fails"] += 1
        opened = EBAY_BLOCK["since"] is None
        if opened and not reason and EBAY_BLOCK["fails"] < BLOCK_AFTER_FAILED_SEARCHES:
            return
        if opened:
            EBAY_BLOCK["since"] = datetime.now(timezone.utc)
        EBAY_BLOCK.update(reason=reason, detail=detail)
        if opened or retry_in is not None:
            EBAY_BLOCK["next_probe"] = time.monotonic() + (retry_in if retry_in is not None else block_probe_seconds())
        if opened:
            why = (f"eBay's API: {detail or reason}" if reason
                   else f"eBay refused {EBAY_BLOCK['fails']} searches in a row (every attempt)")
            wait = EBAY_BLOCK["next_probe"] - time.monotonic()
            print(f"{why}: pausing searches, next try in {wait / 60:.0f} min.", file=sys.stderr)


def _parse_utc(text):
    """An ISO timestamp ('2026-12-23T14:26:08.000Z' too) -> aware UTC datetime, or None."""
    try:
        at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def last_answer_at(conn):
    """When a scan last got listings out of eBay (older databases: the last ping), or None."""
    row = conn.execute("SELECT MAX(ts) FROM pings").fetchone()
    return _parse_utc(meta_get(conn, "last_answer_at") or (row[0] if row else None) or "")


def _saved_block(conn):
    try:
        st = json.loads(meta_get(conn, "ebay_block") or "{}")
    except ValueError:
        st = {}
    return st if isinstance(st, dict) else {}


def save_block(conn):
    """Keep the breaker's state in seen.db for the next segment / run (and the watchdog, which must
    not treat a parked monitor as a stopped one). Cleared once eBay answers."""
    if not ebay_blocked():
        if meta_get(conn, "ebay_block"):
            meta_set(conn, "ebay_block", "")
        return
    if (not _saved_block(conn).get("since") and not api_enabled() and meta_get(conn, "health", "ok") == "down"):
        # First trip under this code during an outage already announced: it began when eBay last answered.
        began = last_answer_at(conn)
        if began and began < EBAY_BLOCK["since"]:
            EBAY_BLOCK["since"] = began
            EBAY_BLOCK["next_probe"] = time.monotonic() + block_probe_seconds()
    wait = max(0.0, EBAY_BLOCK["next_probe"] - time.monotonic())
    meta_set(conn, "ebay_block", json.dumps({
        "source": search_source(), "since": EBAY_BLOCK["since"].isoformat(timespec="seconds"),
        "next_probe_at": (datetime.now(timezone.utc) + timedelta(seconds=wait)).isoformat(timespec="seconds"),
        "reason": EBAY_BLOCK.get("reason"), "detail": EBAY_BLOCK.get("detail") or "", "parked": block_parked()}))


def restore_block(conn, probe_now=False):
    """Carry on from the breaker state the last segment saved, instead of having eBay refuse another
    15 searches first. A state saved for the other source (API keys were added or removed since)
    doesn't apply. probe_now: a person started this run, so check at once."""
    st = _saved_block(conn)
    since = _parse_utc(st.get("since") or "")
    if not since or st.get("source") != search_source():
        return
    due = _parse_utc(st.get("next_probe_at") or "")
    wait = (due - datetime.now(timezone.utc)).total_seconds() if due and not probe_now else 0.0
    EBAY_BLOCK.update(fails=BLOCK_AFTER_FAILED_SEARCHES, since=since, reason=st.get("reason"),
                      detail=st.get("detail") or "", next_probe=time.monotonic() + max(0.0, wait))
    print(f"searches paused since {since:%Y-%m-%d %H:%M} UTC ({EBAY_BLOCK['detail'] or 'eBay refuses them'}); "
          + (f"next check in {wait / 60:.0f} min." if wait > 0 else "checking whether eBay answers now."))


# ---------------------------------------------------------------------------
# eBay's official Browse API (replaces the website searches once API keys are set)
# ---------------------------------------------------------------------------
# The supported way to search eBay from a program (item_summary/search, contract v1.20.4): free
# developer keys, 5,000 searches a day by default, up to 200 results each, exact listing times.
# With EBAY_CLIENT_ID and EBAY_CLIENT_SECRET both set (GitHub secrets in the cloud deploy), every
# search goes through it, the website is never requested, and config "api" replaces the website
# cadence, which was built around retried 403s rather than a daily quota.
API_ROOT = "https://api.ebay.com"
API_TOKEN_URL = API_ROOT + "/identity/v1/oauth2/token"
API_SEARCH_URL = API_ROOT + "/buy/browse/v1/item_summary/search"
API_PICTURE_URL = API_SEARCH_URL + "_by_image"       # what looks like a given picture, most alike first
API_ITEM_URL = API_ROOT + "/buy/browse/v1/item/"
API_LIMITS_URL = API_ROOT + "/developer/analytics/v1_beta/rate_limit/"
API_SCOPE = "https://api.ebay.com/oauth/api_scope"
API_PAGE = 200             # the most one search returns (it costs one call at any size)
API_QUERY_CHARS = 100      # eBay silently cuts a longer query
API_BUDGET_SHARE = 0.95    # of the daily quota: the rest covers retries and runs started by hand
API_PAGES = 3              # pages of 200 a catalogue-number search may take in a full pass
API_WINDOW = 1800          # seconds back a sweep asks for (see sweep_window)
API_LAG = 600              # ...of which this much covers eBay's delay: a new listing shows up in its search
                           # after 3.7 min (median; 5.5 at most, 121 listings timed on 2026-12-24)
API_DETAILS_RESERVE = 100  # no item details are looked up with fewer of eBay's daily calls left. (The searches stop at
                           # API_BUDGET_SHARE of them: what is looked up before a ping can use the rest. Until
                           # 2026-12-30 it couldn't, and before the reset new listings came without their condition.)
API_DETAILS_PAUSE = 600    # seconds without item details after 5 lookups in a row got no answer
API_MAX_PACE = 50.0
API_COVERED_BAND = 5400    # seconds between a card's own price searches while a target search covers its target
API_COVER_MIN = 5          # a full pass checks the target searches on cards with this many listings in their window
API_TARGET_HOLD = 900      # seconds before a listing is looked up again whose own price wasn't under the target after all
API_TARGET_FAILS = 5       # a target search refused this many times in a row, while eBay answers others, isn't relied on
# Settings for API mode; config "api" overrides them. In the quiet hours (US Pacific) every interval is
# quiet_slowdown times longer: 9% of the matching listings went up in those 7 hours (1,995 timed, Oct 19 - Nov 9),
# so a call is worth more in the other 17. A day's use, counted in 20.5 full-speed hours: 2 target searches x 60 an
# hour + 3 sweeps x 20 + ~82 calls x ~8 full passes in all + ~80 own price searches + 123 looks at everything new and
# ~40 picture searches (photo_tasks) = ~4,600 calls, plus a few dozen item details.
API_DEFAULTS = {"poll_interval_seconds": 9000, "priority_interval_seconds": 0, "target_interval_seconds": 60,
                "sweep_interval_seconds": 180, "sweep_priority_interval_seconds": 180,
                "price_band_interval_seconds": 600, "photo_interval_seconds": 600, "photo_min_price": 100,
                "alike_interval_seconds": 1800, "quiet_from_hour": 22, "quiet_to_hour": 5, "quiet_slowdown": 2,
                "min_request_interval_seconds": 0.5, "scan_workers": 1, "daily_calls": 5000}
# used / limit / reset: today's quota. pace (>= 1): how far the intervals are stretched to make it
# last. last_full: when a full pass last finished (kept across segments: each costs ~90 calls).
API = {"token": None, "expires": 0.0, "limit": API_DEFAULTS["daily_calls"], "used": 0, "reset": None,
       "pace": 1.0, "last_full": None, "warned": set(), "pages": {}, "extra": {}, "details_fails": 0,
       "details_from": 0.0, "quiet": (0, 0, 1.0), "uncovered": set()}
_API_SESSION = None
_COUNTRIES = {"US": "United States", "CA": "Canada", "MX": "Mexico", "JP": "Japan", "GB": "United Kingdom",
              "AU": "Australia", "DE": "Germany", "FR": "France", "IT": "Italy", "ES": "Spain", "KR": "South Korea",
              "CN": "China", "HK": "Hong Kong", "TW": "Taiwan", "SG": "Singapore"}


class EbayApiError(Exception):
    """One API search failed (server error, bad request); the others may still work."""


class _ApiRefused(Exception):
    """The API turned us down for a reason that holds for every search (see _block_note)."""

    def __init__(self, reason, detail="", retry_in=None):
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail, self.retry_in = reason, detail, retry_in


def api_keys():
    """(client id, client secret) from the environment, or None unless both are set."""
    cid, secret = (os.environ.get(k, "").strip() for k in ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"))
    return (cid, secret) if cid and secret else None


def api_enabled() -> bool:
    return api_keys() is not None


def search_source() -> str:
    return "api" if api_enabled() else "web"


def effective_config(cfg):
    """The settings in force: in API mode, API_DEFAULTS and config "api" replace the website cadence."""
    if not api_enabled():
        return cfg
    own = cfg.get("api") if isinstance(cfg.get("api"), dict) else {}
    return {**cfg, **API_DEFAULTS, **{k: v for k, v in own.items() if k in API_DEFAULTS and not _bad_number(v)}}


def _api_session():
    # Its own plain session: none of the website session's headers or cookies belong here.
    global _API_SESSION
    if _API_SESSION is None:
        _API_SESSION = requests.Session()
    return _API_SESSION


def _api_error(resp):
    """eBay's own id and message for a failed call (never anything we sent), for logs and notices."""
    try:
        d = resp.json()
    except ValueError:
        return ""
    if not isinstance(d, dict):
        return ""
    e = (d.get("errors") or [{}])[0]
    bits = (e.get("errorId") or d.get("error"), e.get("longMessage") or e.get("message") or d.get("error_description"))
    return " ".join(str(b) for b in bits if b)[:200]


def _api_token():
    """The application token (client-credentials grant, valid 2 h), minted when needed."""
    if API["token"] and time.monotonic() < API["expires"]:
        return API["token"]
    r = _api_session().post(API_TOKEN_URL, auth=api_keys(), timeout=20,
                            data={"grant_type": "client_credentials", "scope": API_SCOPE})
    if r.status_code in (400, 401, 403):
        raise _ApiRefused("keys", f"HTTP {r.status_code} {_api_error(r)}".strip())
    r.raise_for_status()
    d = r.json()
    API.update(token=d["access_token"], expires=time.monotonic() + max(60, int(d.get("expires_in") or 7200) - 300))
    return API["token"]


def _api_get(url, params, timeout=25, picture=None):
    """One authorised GET, or a POST with a picture (bytes) to search by. A token eBay stopped accepting is replaced once."""
    for attempt in (1, 2):
        headers = {"Authorization": f"Bearer {_api_token()}", "Accept": "application/json",
                   "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
                   "X-EBAY-C-ENDUSERCTX": "contextualLocation=country%3DUS"}   # prices/shipping for a US buyer
        if picture is None:
            r = _api_session().get(url, params=params, timeout=timeout, headers=headers)
        else:
            r = _api_session().post(url, params=params, timeout=timeout, headers=headers,
                                    json={"image": base64.b64encode(picture).decode()})
        if r.status_code != 401 or attempt == 2:
            return r
        API["token"] = None


def _pacific(now=None):
    """US Pacific wall time (naive)."""
    utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
    return utc + _pacific_utcoffset(utc - timedelta(hours=8))


def _api_next_reset(now=None):
    """The next midnight US Pacific, when eBay's daily call counts start over (aware UTC)."""
    local = _pacific(now)
    midnight = datetime(local.year, local.month, local.day) + timedelta(days=1)
    return (midnight - _pacific_utcoffset(midnight)).replace(tzinfo=timezone.utc)


def api_slowdown(now=None):
    """How much further apart the searches are right now: 1.0, or quiet_slowdown in the quiet hours."""
    start, end, factor = API["quiet"]
    if not api_enabled() or start == end:
        return 1.0
    hour = _pacific(now).hour
    return factor if (start <= hour < end if start < end else hour >= start or hour < end) else 1.0


def full_speed_seconds(start, end):
    """The time from `start` to `end` in seconds at full speed (an hour of quiet counts for less)."""
    total, at = 0.0, start
    while at < end:
        step = min(end, at.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
        total += (step - at).total_seconds() / api_slowdown(at)
        at = step
    return total


def _api_read_quota():
    """(limit, remaining, reset) of today's search quota from eBay's Analytics API, or None."""
    r = _api_get(API_LIMITS_URL, {"api_context": "buy", "api_name": "browse"}, timeout=20)
    if r.status_code != 200:
        return None
    best = None
    for api in r.json().get("rateLimits") or []:
        for res in api.get("resources") or []:
            if "bulk" in (res.get("name") or "").lower():
                continue                      # getItems has a daily quota of its own
            for rate in res.get("rates") or []:
                if int(rate.get("timeWindow") or 0) < 86400 or not int(rate.get("limit") or 0):
                    continue
                at = _parse_utc(rate.get("reset") or "")
                if at and at <= datetime.now(timezone.utc):
                    continue                  # a day that is over: these numbers can hang for hours (2026-12-30)
                row = (int(rate["limit"]), int(rate.get("remaining") or 0), at)
                if best is None or row[1] < best[1]:
                    best = row
    return best


def api_sync_quota(conn, cfg):
    """Start a segment from today's real quota: eBay's own numbers, or (when they can't be read) the
    configured limit and the count the last scan saved."""
    limit, used, reset = int(cfg.get("daily_calls") or API_DEFAULTS["daily_calls"]), 0, _api_next_reset()
    try:
        saved = json.loads(meta_get(conn, "api_usage") or "{}")
        API["last_full"] = _parse_utc(saved.get("last_full") or "")
        if _parse_utc(saved.get("reset") or "") == reset:
            used = int(saved.get("used") or 0)
    except (ValueError, TypeError, AttributeError):
        pass
    try:
        quota = _api_read_quota()
    except (_ApiRefused, requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
        quota = None                          # the first search reports what is wrong
        print(f"could not read the API quota ({type(e).__name__}); assuming {limit:,} calls a day.", file=sys.stderr)
    if quota:
        limit, used, reset = quota[0], max(used, quota[0] - quota[1]), quota[2] or reset
    API.update(limit=limit, used=used, reset=reset)
    print(f"searching through eBay's official API: {used:,} of {limit:,} calls used today "
          f"(resets {reset:%Y-%m-%d %H:%M} UTC).")


def _api_spend():
    now = datetime.now(timezone.utc)
    if API["reset"] is None or now >= API["reset"]:
        API.update(used=0, reset=_api_next_reset(now))
    API["used"] += 1


def full_pass_searches(cfg):
    """Searches one full pass makes (every watch's own window, plus the word searches that had to make up
    for a lost catalogue number last time)."""
    cap, watches = cfg.get("max_queries_per_watch"), [w for w in cfg.get("watches") or [] if isinstance(w, dict)]
    return (sum(API["pages"].get(q, 1) for w in watches for q in query_window(watch_queries(w), watch_max_queries(w, cap), 0))
            + sum(API["extra"].get(w.get("name"), 0) for w in watches))


def api_calls_left(share=API_BUDGET_SHARE):
    """Calls the monitor may still spend before the quota resets: its searches, or with `share` 1 anything."""
    if API["reset"] is not None and datetime.now(timezone.utc) >= API["reset"]:
        return API["limit"] * share
    return API["limit"] * share - API["used"]


def calls_for_full_pass(cfg, tasks):
    """Calls that must be left today for a full pass to start: its own, plus enough for the fast searches to go
    on until the quota resets, at a third of their pace at worst."""
    now = datetime.now(timezone.utc)
    reset = API["reset"] if API["reset"] and API["reset"] > now else _api_next_reset(now)
    return full_pass_searches(cfg) + fast_calls_per_second(tasks) * full_speed_seconds(now, reset) / 3


def base_every(t):
    """A fast search's interval before today's pace and the time of day. A card's own price search is only the
    backstop while a target search covers the card (see check_cover in scan_once)."""
    if t.get("covered") and t["watches"][0] not in API["uncovered"]:
        return max(t["every"], API_COVERED_BAND)
    return t["every"]


def fast_calls_per_second(tasks):
    """What the fast searches take at full speed."""
    return sum(API["pages"].get(t.get("query"), 1) / base_every(t) for t in tasks if t["every"] > 0)


def set_api_pace(cfg, tasks=None):
    """Stretch the configured intervals (never shorten them) so the calls left today last until the
    quota resets, instead of the monitor going dark in the evening."""
    if not api_enabled():
        API["pace"] = 1.0
        return
    API["quiet"] = (int(cfg.get("quiet_from_hour") or 0), int(cfg.get("quiet_to_hour") or 0),
                    max(1.0, float(cfg.get("quiet_slowdown") or 1)))
    tasks = tasks or scan_tasks(cfg)
    now = datetime.now(timezone.utc)
    reset = API["reset"] if API["reset"] and API["reset"] > now else _api_next_reset(now)
    per_second = (fast_calls_per_second(tasks)
                  + full_pass_searches(cfg) / max(60.0, float(cfg.get("poll_interval_seconds") or 0)))
    left = api_calls_left()
    need = per_second * full_speed_seconds(now, reset)
    API["pace"] = min(API_MAX_PACE, max(1.0, need / left)) if left > 0 else API_MAX_PACE


# A search by eBay's catalogue number instead of by words, API only: "epid:9048921568" finds every listing
# its seller filed under that card, whatever the title says. Optionally only raw copies ("epid:N raw"), only
# slabs of some grades ("epid:N grade:10|9.5") or one grade bucket ("epid:N psa10").
_EPID_QUERY = re.compile(r"epid:(\d+)(?:\s+(raw|grade:\d+(?:\.\d)?(?:\|\d+(?:\.\d)?)*|psa10|psa9|bgs10|bgs9\.5|cgc10))?",
                         re.IGNORECASE)
_CARD_SINGLES = "183454"    # eBay's category for single trading cards: grade filters work within a category
_GRADERS = {"psa": "Professional Sports Authenticator (PSA)", "bgs": "Beckett Grading Services (BGS)",
            "cgc": "Certified Guaranty Company (CGC)"}


# A target search ("target_searches"): several cards at once, by the card names in eBay's item details, one grade
# and a price window. eBay's catalogue fills the name in for every listing filed under a card, most other sellers
# pick it from a list. Its label, "details:<names> <grade>", is no search text: see params _names, _grade, _words.
_DETAILS_LABEL = "details:"
_DETAILS_GRADES = ("psa10", "psa9", "bgs10", "bgs9.5", "cgc10")


def is_epid_query(query) -> bool:
    return bool(_EPID_QUERY.fullmatch((query or "").strip()))


def api_search_params(query, worldwide=False, params=None):
    """A website search (build_search_url's parameters) as Browse API parameters. Same query
    syntax: words are ANDed, "(a,b,c)" is an OR group. Or a catalogue-number search (_EPID_QUERY)."""
    p = params or {}
    # Without this filter eBay returns fixed-price listings only.
    filters = ["buyingOptions:{FIXED_PRICE}" if p.get("LH_BIN") == "1" else "buyingOptions:{FIXED_PRICE|AUCTION}",
               "itemLocationRegion:" + ("WORLDWIDE" if worldwide else "NORTH_AMERICA")]
    lo, hi = p.get("_udlo"), p.get("_udhi")
    if lo or hi:
        filters += [f"price:[{lo or ''}{'..' + hi if hi else ''}]", "priceCurrency:USD"]
    if p.get("_since"):
        filters.append(f"itemStartDate:[{p['_since']}]")
    epid = _EPID_QUERY.fullmatch((query or "").strip())
    if p.get("_any"):                          # every single card there is, whatever its title (see photo_tasks)
        want, only = {"category_ids": _CARD_SINGLES}, p.get("_grade") or ""
    elif p.get("_names"):
        want, only = ({"q": p["_words"][:API_QUERY_CHARS]} if p.get("_words") else {}), p["_grade"]
    else:
        want = {"epid": epid.group(1)} if epid else {"q": query[:API_QUERY_CHARS]}
        only = (epid.group(2) or "").lower() if epid else ""
    if only == "raw":
        filters.append("conditionIds:{1000|2000|3000|4000}")      # everything but 2750, "Graded"
    elif only:
        grader = _GRADERS.get(only[:3])
        want.update(category_ids=_CARD_SINGLES, aspect_filter=f"categoryId:{_CARD_SINGLES}," + (
            f"Professional Grader:{{{grader}}},Grade:{{{only[3:]}}}" if grader else f"Grade:{{{only[6:]}}}")
            + (f",Card Name:{{{p['_names']}}}" if p.get("_names") else ""))
    want.update(limit=str(p.get("_limit") or API_PAGE), filter=",".join(filters))
    if not p.get("_picture"):                  # (a picture search: the most similar first)
        want["sort"] = "price" if p.get("_sop") == "15" else "newlyListed"
    return want


# What merchandise with a card's name on it is filed under. A listing that is also in a category for cards stays, and so
# does one in any other category: sellers misfile real cards, and a missed card is worse than a ping too many.
_CARD_CATEGORIES = {"183454", "183455", "183459", "183050", "183051", "261328"}
_NOT_CARDS = {
    "183460",       # CCG Supplies & Accessories: coins, sleeves, binders, deck boxes
    "183436", "183056",             # storage and display supplies, non-sport card supplies
    "262344",       # non-sport stickers
    "550", "11700", "11450",        # art, home & garden, clothing
    "246", "436", "183446", "263076"}               # action figures, stuffed animals, building toys, collectible figures


def is_merchandise(it) -> bool:
    """Does eBay file this ItemSummary as something else than a trading card?"""
    filed = {str(c.get("categoryId")) for c in it.get("categories") or ()} | set(map(str, it.get("leafCategoryIds") or ()))
    return bool(filed & _NOT_CARDS) and not filed & _CARD_CATEGORIES


def _api_listing(it, domain):
    """One ItemSummary as the dict the website parser returns, or None if it can't be used."""
    if is_merchandise(it):
        return None
    parts = str(it.get("itemId") or "").split("|")       # "v1|<listing number>|<variation>"
    item_id = str(it.get("legacyItemId") or (parts[1] if len(parts) > 1 else ""))
    title = clean_title(html.unescape(it.get("title") or ""))
    if not item_id.isdigit() or not title:
        return None
    options = set(it.get("buyingOptions") or ())
    # An auction that can also be bought at once counts as a Buy It Now, at that price ("price"; the bid is
    # apart). eBay drops the Buy It Now at the first bid, and the listing is an auction like any other then.
    auction = "AUCTION" in options and "FIXED_PRICE" not in options

    def amount(money):
        try:
            return float((money or {}).get("value")), (money or {}).get("currency") or "USD"
        except (TypeError, ValueError):
            return None, None
    price, currency = amount((it.get("currentBidPrice") if auction else None) or it.get("price"))
    price_str = "N/A" if price is None else f"${price:,.2f}" if currency == "USD" else f"{currency} {price:,.2f}"
    if price is not None and (it.get("itemGroupType") or it.get("itemGroupHref")):
        price_str += f" {MULTI_OPTION}"        # another variation's price, maybe: never a target hit
    bids = None
    if auction:
        n = int(it.get("bidCount") or 0)
        bids = f"{n} bid" + ("" if n == 1 else "s")
    ship = [c for c, cur in (amount(o.get("shippingCost")) for o in it.get("shippingOptions") or ()) if cur == "USD"]
    pics = [it.get("image") or {}] + list(it.get("thumbnailImages") or ())
    image = next((x["imageUrl"] for x in pics if str(x.get("imageUrl") or "").startswith("http")), None)
    country = (it.get("itemLocation") or {}).get("country")
    seller = it.get("seller") or {}
    try:                                       # shown in the ping, never stored
        feedback = (int(seller["feedbackScore"]), float(seller["feedbackPercentage"]))
    except (KeyError, TypeError, ValueError):
        feedback = None
    return {
        "api_id": str(it.get("itemId") or ""),
        "epid": str(it.get("epid") or "") or None,                 # the catalogue number its seller filed it under
        "slab": it.get("conditionId") == "2750" if it.get("conditionId") else None,      # eBay's "Graded"
        "feedback": feedback,
        "item_id": item_id,
        "title": title,
        "price_str": price_str,
        "price_low": price,
        "currency": currency,
        "url": f"https://{domain}/itm/{item_id}",
        "image": re.sub(r"s-l\d+", "s-l500", image) if image else None,
        "condition": it.get("condition"),
        "shipping": None if not ship else "Free delivery" if min(ship) == 0 else f"+${min(ship):,.2f} delivery",
        "bids": bids,
        "format": (None if "FIXED_PRICE" not in options
                   else "Buy It Now, also an auction" if "AUCTION" in options
                   else "Buy It Now or Best Offer" if "BEST_OFFER" in options else "Buy It Now"),
        "location": _COUNTRIES.get(country, country),
        "sold_date": None,
        # when THIS listing went up (itemOriginDate stays at the first listing when an item is relisted)
        "listed_at": _parse_utc(it.get("itemCreationDate") or it.get("itemOriginDate") or ""),
    }


def _api_listings(domain, query, sold=False, worldwide=False, params=None, max_attempts=3):
    """fetch_listings through the Browse API. A catalogue-number search returns every listing under the
    number and a target search every one in its window (up to API_PAGES pages), a price search and a search by
    words the first 200."""
    if sold:
        raise EbayBlocked("eBay's public API has no sold prices (sold lookup skipped)")
    want = api_search_params(query, worldwide=worldwide, params=params)
    data = _api_answer(query, want, max_attempts, picture=(params or {}).get("_picture"))
    rows, total = list(data.get("itemSummaries") or ()), int(data.get("total") or 0)
    if ("epid" in want and want.get("sort") != "price") or (params or {}).get("_names"):
        pages = 1
        while pages < API_PAGES and total > pages * API_PAGE:
            rows += _api_answer(query, {**want, "offset": str(pages * API_PAGE)}, max_attempts).get("itemSummaries") or ()
            pages += 1
        API["pages"][query] = pages
    found = {}
    for it in rows:
        lst = _api_listing(it, domain)
        if lst:
            found.setdefault(lst["item_id"], lst)
    out = _page_results(query, list(found.values()))
    out.total = total
    return out


def _api_answer(query, want, max_attempts, picture=None):
    """One search call's answer (JSON), with its retries, its share of the quota and the block breaker."""
    _block_gate()
    _fstat("searches")
    for attempt in range(1, max_attempts + 1):
        _throttle_request()
        try:
            _api_spend()
            r = _api_get(API_SEARCH_URL if picture is None else API_PICTURE_URL, want, picture=picture)
            if r.status_code == 200:
                data = r.json()
                break
            detail = f"HTTP {r.status_code} {_api_error(r)}".strip()
            if r.status_code == 429:
                quota = _api_read_quota()
                if (quota[1] if quota else API["limit"] - API["used"]) <= 0:     # today's calls are used up
                    wait = ((quota[2] if quota and quota[2] else _api_next_reset()) - datetime.now(timezone.utc))
                    raise _ApiRefused("quota", detail, retry_in=max(120.0, wait.total_seconds() + 60))
            if r.status_code in (401, 403):
                raise _ApiRefused("denied", detail)
            err = EbayApiError(detail)
            if r.status_code < 500 and r.status_code != 429:   # this search is malformed; the others are
                # fine. (A 429 with calls left = too fast for a moment: tried again below.)
                _fstat("failed")
                raise err
        except _ApiRefused as e:
            if e.reason != "quota" and attempt < max_attempts:   # a hiccup must not stop the monitor
                time.sleep(2 ** attempt)
                continue
            _fstat("failed")
            _block_note(False, reason=e.reason, detail=e.detail, retry_in=e.retry_in)
            raise EbayBlocked(str(e)) from None
        except (requests.RequestException, ValueError, KeyError) as e:   # network, or a garbled answer
            err = EbayApiError(f"{type(e).__name__}: {str(e)[:150]}")
        if attempt == max_attempts:
            _fstat("failed")
            _block_note(answered=False)
            raise err
        time.sleep(2 ** attempt)
    _fstat("retry_ok" if attempt > 1 else "ok")
    _block_note(answered=True)
    for w in data.get("warnings") or ():       # e.g. a filter eBay ignored: say so, once
        note = f"{w.get('errorId')} {w.get('message') or w.get('longMessage') or ''}".strip()
        if note not in API["warned"]:
            API["warned"].add(note)
            print(f"eBay API warning on {query[:48]!r}: {note[:200]}", file=sys.stderr)
    return data


def _details_grade(details):
    """(grade bucket, "TAG 9") from the grader and grade a seller entered, (None, "") if they entered none."""
    got = {c.get("name"): str(((c.get("values") or [{}])[0] or {}).get("content") or "").strip()
           for c in details.get("conditionDescriptors") or () if isinstance(c, dict)}
    grader, grade = got.get("Professional Grader") or "", got.get("Grade") or ""
    if not grader and not grade:
        return None, ""
    short = re.search(r"\(([^()]+)\)$", grader)       # "Professional Sports Authenticator (PSA)"
    name = f"{short.group(1) if short else grader} {grade}".strip()
    bucket = name.lower().replace(" ", "")
    return (bucket if bucket in ("psa10", "psa9", "bgs10", "bgs9.5", "cgc10") else "other_graded"), name[:40]


def api_details(lst):
    """What eBay's search leaves out about one listing (one call) -> {"grade": bucket or None, "name": "PSA 10",
    "cert": certification number, "number": card number, "price": in USD, "condition": an ungraded card's, "gone": sold
    or ended}, or None if it couldn't be read just now. Sellers type grade and numbers in themselves: usually right, not proof. Price and
    stock are ahead of the search, which takes minutes to learn of a change (and new listings are in stock: 24 of 24)."""
    if (not api_enabled() or ebay_blocked() or api_calls_left(1) < API_DETAILS_RESERVE
            or time.monotonic() < API["details_from"]):
        return None
    found = _read_details(lst)
    API["details_fails"] = 0 if found else API["details_fails"] + 1
    if API["details_fails"] >= 5:              # they must not hold up the searches
        API.update(details_fails=0, details_from=time.monotonic() + API_DETAILS_PAUSE)
    return found


def _read_details(lst):
    """One item lookup of api_details, None if it failed."""
    _throttle_request()
    try:
        _api_spend()
        r = _api_get(API_ITEM_URL + quote(lst.get("api_id") or f"v1|{lst['item_id']}|0", safe=""), {}, timeout=15)
        if r.status_code == 404:
            return {"grade": None, "name": "", "cert": None, "number": None, "price": None, "condition": None, "gone": True}
        if r.status_code != 200:
            return None
        d = r.json()
        grade, name = _details_grade(d)
        said = {c.get("name"): str(((c.get("values") or [{}])[0] or {}).get("content") or "").strip()
                for c in d.get("conditionDescriptors") or ()}
        cert = said.get("Certification Number") or ""
        stock = [a.get("estimatedAvailabilityStatus") for a in d.get("estimatedAvailabilities") or ()]
        number = next((str(a.get("value") or "").strip() for a in d.get("localizedAspects") or () if a.get("name") == "Card Number"), "")
        price = d.get("price") or {}
        return {"grade": grade, "name": name, "gone": bool(stock) and all(s == "OUT_OF_STOCK" for s in stock),
                "price": float(price["value"]) if price.get("currency") == "USD" and price.get("value") else None,
                "condition": said.get("Card Condition") or None,
                "cert": cert if re.fullmatch(r"[A-Za-z0-9-]{4,20}", cert) else None,
                "number": number if re.fullmatch(r"[\w #/.-]{1,20}", number) else None}
    except (_ApiRefused, requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"item details of {lst.get('item_id')} not read: {type(e).__name__}", file=sys.stderr)
        return None


def _page_results(query, listings, sold=False):
    """One answered search's listings as _Results, counted for the off-query (soft-block) diagnosis."""
    if not sold and _query_tokens(query) and len(listings) >= _RELEVANCE_MIN_ITEMS:
        bad = _irrelevant_page(query, listings)
        with _PAGE_STATS_LOCK:
            _PAGE_STATS["pages"] += 1
            _PAGE_STATS["irrelevant"] += bad
    out = _Results(listings)
    out.page_ok = True
    return out


def fetch_listings(domain: str, query: str, max_attempts: int = 4, sold: bool = False,
                   worldwide: bool = False, params=None):
    """Return a list of dicts: {item_id, title, price_str, price_low, url, ...}, from eBay's
    official API when its keys are set (api_enabled), else from the website.

    Website: retries through eBay's 403 and 'Pardon Our Interruption' soft-block pages,
    re-priming cookies between attempts. sold=True fetches completed sales.
    worldwide=True drops the US-only location filter (for import-only-card watches).
    params adds URL parameters (see build_search_url).
    """
    if api_enabled():
        return _api_listings(domain, query, sold=sold, worldwide=worldwide, params=params)
    url = build_search_url(domain, query, sold=sold, worldwide=worldwide, params=params)
    _block_gate(sold)
    session = get_session(domain)

    html_text = None
    # Referer = the eBay homepage: a search request looks like a click FROM the home
    # page (which the session already primed), not a cold direct hit -> less bot-like.
    ref = {"Referer": f"https://{domain}/"}
    if not sold:
        _fstat("searches")
    for attempt in range(1, max_attempts + 1):
        _throttle_request()  # global spacing between eBay requests (anti-burst)
        resp = session.get(url, headers=ref, timeout=25)
        is_403 = resp.status_code == 403
        if is_403 or _looks_blocked(resp.text):
            if not sold:
                _fstat("http403" if is_403 else "softblock")
            # From GitHub runners ~40-50% of eBay searches draw a 403, at random (2s or 3s
            # spacing, requests or a Chrome-TLS client alike). Measured in CI (tools/http_ab.py,
            # retry mode): re-priming the homepage and retrying succeeds ~70% of the time
            # (~97% within 4 attempts), and a fresh session is far worse (mostly blocked). The
            # throttle already spaces each attempt, so no extra sleep (it only cost time).
            if attempt < max_attempts:
                prime_session(domain)
                continue
            if not sold:
                _fstat("failed")
                _block_note(answered=False)
            resp.raise_for_status()  # give a real error if it was a 403
            print(f"warning: eBay soft-block persisted after {attempt} attempts", file=sys.stderr)
            return []
        if not sold:
            _fstat("retry_ok" if attempt > 1 else "ok")
            _block_note(answered=True)
        html_text = resp.text
        break

    soup = BeautifulSoup(html_text, _HTML_PARSER)

    listings = []
    seen_ids = set()
    for li in soup.select("li.s-item, li.s-card"):
        link_el = li.select_one("a.s-item__link") or li.select_one("a[href*='/itm/']")
        if not link_el or not link_el.get("href"):
            continue
        href = link_el["href"].split("?")[0]
        id_match = ITEM_ID_RE.search(href)
        if not id_match:
            continue
        item_id = id_match.group(1)
        if item_id in seen_ids:
            continue

        title_el = (
            li.select_one(".s-card__title")
            or li.select_one(".s-item__title")
            or link_el
        )
        title = html.unescape(title_el.get_text(" ", strip=True)) if title_el else ""
        title = clean_title(title)
        # eBay injects a placeholder "Shop on eBay" card — skip it.
        if not title or title.lower() == "shop on ebay":
            continue

        li_text = li.get_text(" ", strip=True)

        price_el = li.select_one(".s-card__price") or li.select_one(".s-item__price")
        if price_el:
            price_str, price_low, currency = parse_price(price_el.get_text(" ", strip=True))
        else:
            # fallback: first amount in the card text — survives price-class renames.
            # Keep any leading currency marker (C $, US $, £, €, ¥, ₩) so detect_currency
            # still flags non-USD — otherwise a yen/won price would slip past the USD guard.
            fm = re.search(r"(?:C\s*|US\s*|AU\s*)?[$£€¥₩][\d,]+(?:\.\d{2})?", li_text)
            price_str, price_low, currency = parse_price(fm.group(0)) if fm else ("N/A", None, None)

        img_el = li.select_one("img")
        image = None
        if img_el:
            # prefer the real lazy-loaded URL; skip 1x2 spacer/data: placeholders.
            src = img_el.get("data-src") or img_el.get("src") or ""
            if src.startswith("http"):
                # bump eBay's tiny grid thumbnail (s-l140/225) up to a crisp 500px.
                image = re.sub(r"s-l\d+", "s-l500", src)

        # Bid count identifies auctions. eBay keeps renaming the CSS class
        # (.s-item__bids -> .s-card__attribute-row/.su-styled-text), so detect it
        # from the card's text instead — durable across layout changes.
        bm = re.search(r"\b(\d[\d,]*)\s+bids?\b", li_text, re.IGNORECASE)
        bids = bm.group(0) if bm else None

        # Item location, e.g. "Located in United States" -> "United States".
        location = None
        loc_node = li.find(string=re.compile(r"Located in\s+\S", re.IGNORECASE))
        if loc_node:
            location = re.sub(r"^.*?Located in\s+", "", loc_node.strip(), flags=re.IGNORECASE).strip()

        condition = (_cell_text(li, ".s-item__subtitle") or _cell_text(li, ".SECONDARY_INFO")
                     or _cell_text(li, ".s-card__subtitle"))
        # Shipping: read from card text (durable) with a legacy-selector fallback.
        sm = re.search(r"(Free (?:delivery|shipping|postage)|\+?\s*\$[\d,.]+\s*(?:delivery|shipping|postage))",
                       li_text, re.IGNORECASE)
        shipping = (" ".join(sm.group(0).split()) if sm
                    else _cell_text(li, ".s-item__shipping") or _cell_text(li, ".s-item__logisticsCost"))
        fmt = _cell_text(li, ".s-item__purchase-options-with-icon")
        if not fmt:   # s-card layout: no class for it, so read the card text
            if re.search(r"\bor Best Offer\b", li_text, re.IGNORECASE):
                fmt = "Buy It Now or Best Offer"
            elif re.search(r"\bBuy It Now\b", li_text, re.IGNORECASE):
                fmt = "Buy It Now"

        seen_ids.add(item_id)
        listings.append({
            "item_id": item_id,
            "title": title,
            "price_str": price_str,
            "price_low": price_low,
            "currency": currency,
            "url": f"https://{domain}/itm/{item_id}",
            "image": image,
            "condition": condition,
            "shipping": shipping,
            "bids": bids,
            "format": fmt,
            "location": location,
            "sold_date": _parse_sold_date(li_text) if sold else None,
            "listed_at": None if sold else _parse_listed_at(li_text),
        })
    return _page_results(query, listings, sold)


def watch_queries(watch):
    """A watch's search phrasings: "queries" (list) or the single legacy "query". On eBay's API its
    "api_queries" instead, when it has them: few enough to run them all in every pass."""
    if api_enabled() and isinstance(watch.get("api_queries"), list) and watch["api_queries"]:
        return list(watch["api_queries"])
    return watch.get("queries") or ([watch["query"]] if watch.get("query") else [])


def watch_max_queries(watch, default):
    """A watch's own "max_queries" (int >= 1) overrides the global max_queries_per_watch.
    (Its "api_queries" all run.)"""
    if (isinstance(watch, dict) and api_enabled() and isinstance(watch.get("api_queries"), list)
            and watch["api_queries"]):
        return len(watch["api_queries"])
    v = watch.get("max_queries") if isinstance(watch, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else default


def query_window(queries, max_queries=None, rot=0):
    """The queries one scan runs. With a cap, keep the first (max_queries-1) PINNED (the
    strongest phrasings) and ROTATE the last slot through the rest, so every query runs
    once per cycle at an unchanged per-scan request count (rot = scan counter).
    rot=None (a watch without "rotate_queries") is the legacy fixed window queries[:cap]."""
    queries = list(queries or [])
    if not max_queries or len(queries) <= int(max_queries):
        return queries
    if rot is None:
        return queries[:int(max_queries)]
    k = max(0, int(max_queries) - 1)
    rest = queries[k:]
    return queries[:k] + [rest[int(rot) % len(rest)]]


def fetch_all(domain: str, watch: dict, delay: float = 0.0, sold: bool = False, max_queries=None,
              rot=None, max_attempts: int = 4, bin_only: bool = False):
    """Fetch a watch across all its search phrasings and merge+dedupe by item id.

    A watch may set "queries" (a list) to search several wordings; falls back to
    the single "query". Broader/alternate searches surface differently-worded
    listings of the same card, which the require/grade filters then keep precise.
    sold=True fetches completed sales instead of active listings.

    Each listing is tagged with the queries that returned it ("_q"), and the result's
    q_ok holds the queries whose results page was real and on-topic (even if empty) —
    scan_once uses both for the per-query silent baseline (a query's first run seeds its
    backlog instead of alerting).
    """
    queries = query_window(watch_queries(watch), max_queries, rot)  # cap request volume per scan
    worldwide = bool(watch.get("all_regions"))
    merged = {}
    q_ok, q_empty, q_err = set(), set(), set()

    def run(q):
        try:
            res = fetch_listings(domain, q, max_attempts=max_attempts, sold=sold, worldwide=worldwide,
                                 params={"LH_BIN": "1"} if (bin_only and not sold) else None)
            if getattr(res, "page_ok", False) and (sold or not _irrelevant_page(q, res)):
                (q_ok if res else q_empty).add(q)
            elif not getattr(res, "page_ok", False):
                q_err.add(q)                       # blocked: this query's results weren't seen
            for lst in res:
                merged.setdefault(lst["item_id"], lst).setdefault("_q", set()).add(q)
        except EbayBlocked:
            q_err.add(q)                           # skipped while eBay refuses every search (quietly)
        except Exception as e:
            q_err.add(q)
            print(f"[{watch.get('name','?')}] query {q!r} error: {e}", file=sys.stderr)

    for i, q in enumerate(queries):
        if i and delay:
            time.sleep(delay)   # optional extra gap; the global throttle already spaces + jitters
        run(q)
    # A catalogue number with nothing under it any more: nothing for sale, or eBay renumbered the card.
    # Its word searches make up for it, or the card's older listings would quietly drop out of sight.
    def numbers(qs):
        return {q.split()[0].lower() for q in qs if is_epid_query(q)}
    lost = numbers(queries) - numbers(q_ok | q_err)
    words = [q for q in watch.get("queries") or [watch.get("query")] if q and q not in queries][:2] if lost else []
    API["extra"][watch.get("name")] = len(words)
    if lost:
        print(f"[{watch.get('name','?')}] nothing under {', '.join(sorted(lost))}: searching by words too")
        for q in words:
            run(q)
    out = _Results(merged.values())
    out.q_err = frozenset(q_err)
    # An EMPTY page only counts when another page of this fetch parsed items: a site-wide
    # blank page (layout change, unrecognised interstitial) must not mark queries as run.
    out.q_ok = frozenset(q_ok | (q_empty if merged else set()))
    return out


def fetch_all_watches(domain: str, watches, workers: int = 3, max_queries=None, rot=0,
                      include_auctions=False):
    """Fetch every watch's active listings CONCURRENTLY -> {index: listings}.

    Network fetch is the scan's bottleneck (dozens of sequential HTTP round-trips);
    fetching watches in parallel cuts the wall-clock roughly `workers`-fold. Only the
    pure fetch is parallel — the caller still does all DB writes and Discord sends
    sequentially in the main thread, so there is no shared-state hazard. The session
    is primed once (thread-safe) and shared; per-query retry/re-prime is unchanged.
    """
    results = {}
    watches = list(watches or [])
    if not watches:
        return results
    workers = max(1, min(int(workers), len(watches)))

    def _one(item):
        i, watch = item
        if workers > 1:
            time.sleep(random.uniform(0, 0.8))  # stagger workers so N searches don't burst at once
        try:
            return i, fetch_all(domain, watch, max_queries=watch_max_queries(watch, max_queries),
                                rot=rot if watch.get("rotate_queries") else None,
                                bin_only=not watch.get("allow_auctions", include_auctions))
        except Exception as e:
            print(f"[{watch.get('name', '?')}] fetch error: {e}", file=sys.stderr)
            return i, []

    if workers == 1:
        for item in enumerate(watches):
            i, lst = _one(item)
            results[i] = lst
        return results
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, lst in ex.map(_one, list(enumerate(watches))):
            results[i] = lst
    return results


def _median(values):
    vals = sorted(values)
    n = len(vals)
    if not n:
        return None
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2


# Grade buckets we can put a market price on. Each is a homogeneous, comparable
# sold population, so a median means something. 'other_graded' is deliberately
# excluded — it mixes companies and grades (PSA 9, CGC 10, SGC 8, …), so a single
# median across it would be meaningless.
MARKET_GRADES = ("ungraded", "psa10", "bgs10", "bgs9.5", "cgc10", "psa9")


def fetch_sold_sales(domain, watch, max_queries=1):
    """Real recent sold/completed sales for the card, as (sold_date, price, grade).

    Fetched once per watch and filtered by the watch's own require/lot/language
    rules; the grade bucket is attached so callers can price each bucket separately.
    The sold search is sign-in gated, so it's PROBED with one phrasing and one attempt
    (no re-primes): retrying a sign-in wall isn't transient, it's a request burst that
    risks soft-blocking the active scrape (was up to ~105 requests per daily round).
    """
    require = watch.get("require", [])
    exclude = watch.get("exclude", [])
    match_any = watch.get("match_any")
    lang = watch.get("language", "english")
    allow_lots = watch.get("allow_lots", False)
    sales = []
    for x in fetch_all(domain, watch, sold=True, max_queries=max_queries, max_attempts=1):
        if x["price_low"] is None or not x.get("sold_date"):
            continue
        # Keep the median in one currency: USD (or an unmarked price, which on
        # ebay.com is USD). A CAD/GBP/EUR sale would skew the USD comparison.
        if x.get("currency") not in (None, "USD"):
            continue
        if (is_lot(x["title"]) or is_bulk_or_sealed(x["title"])) and not allow_lots:
            continue
        if not matches_filters(x["title"], require, exclude, match_any):
            continue
        if not passes_language(x["title"], lang):
            continue
        sales.append((x["sold_date"], x["price_low"], classify_grade(x["title"])))
    return sales


def median_recent_price(sales, grade, recent_n=15, min_sales=3):
    """Trimmed median of the most-recent sales in one grade bucket, or None.

    Rejects outliers (damaged/wrong-condition junk lows and mislabeled highs) by
    keeping only sales within [0.4x, 2.5x] of the rough median before averaging.
    """
    rows = [(d, p) for (d, p, g) in sales if g == grade]
    if len(rows) < min_sales:
        return None
    rows.sort(reverse=True)                       # most-recent sold first
    recent = [p for _, p in rows[:recent_n]]
    rough = _median(recent)
    core = [p for p in recent if rough and 0.4 * rough <= p <= 2.5 * rough]
    if len(core) < min_sales:
        core = recent                             # too aggressive — fall back
    return round(_median(core), 2)


def _percentile(values, pct):
    """Linear-interpolated percentile of `values` (pct is 0-100), or None if empty."""
    vals = sorted(values)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    k = (len(vals) - 1) * (pct / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(vals) - 1)
    if lo == hi:
        return vals[lo]
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


def active_asking_reference(listings, watch, wanted, pct=25, min_listings=8, grade_of=None):
    """Per-grade reference price from the ACTIVE listings we already scraped. (`grade_of(listing)` ->
    its grade bucket, or None to leave it out; default: what the title says.)

    Sold comps are gated behind eBay sign-in, so this is the fallback signal. It
    costs zero extra requests — it reuses the listings this scan already fetched.

    Asking prices skew optimistic (sellers list high and sit), so the reference is
    a LOW percentile (default 25th) rather than the median: a listing has to be
    cheaper than most of what's currently listed to look like a deal. Auctions are
    excluded, since a mid-auction bid isn't an asking price and would drag it down.

    The watch's min_price/max_price window also defines the comparable set. Some
    card numbers cover both a cheap base card and an expensive SP/alt-art printing;
    without a window the percentile lands in the cheap cluster and the reference is
    meaningless (e.g. a $4 reference for a card whose SP sells in the hundreds).
    """
    require = watch.get("require", [])
    exclude = watch.get("exclude", [])
    match_any = watch.get("match_any")
    lang = watch.get("language", "english")
    allow_lots = watch.get("allow_lots", False)
    buckets = {}
    for x in listings:
        if x.get("price_low") is None:
            continue
        if x.get("currency") not in (None, "USD"):
            continue                                  # keep the reference single-currency
        if not price_ok(x["price_low"], watch, x):
            continue                                  # respect the watch's price window
        if is_auction(x):
            continue
        if (is_lot(x["title"]) or is_bulk_or_sealed(x["title"])) and not allow_lots:
            continue
        if (names_other_card(x["title"], watch)
                or not matches_filters(x["title"], require, exclude, match_any) and not catalog_match(x, watch)):
            continue
        if not passes_language(x["title"], lang):
            continue
        g = grade_of(x) if grade_of else classify_grade(x["title"])
        if g not in MARKET_GRADES or g not in wanted:
            continue
        if g == "ungraded" and is_played(x["title"]):
            continue                                  # played copies aren't comparable asks
        buckets.setdefault(g, []).append(x["price_low"])
    out = {}
    for g, vals in buckets.items():
        if len(vals) >= min_listings:                 # too few asks -> no reference
            out[g] = round(_percentile(vals, pct), 2)
    return out


# eBay requires sign-in for sold/completed searches, so an unauthenticated sold
# fetch usually comes back as a challenge/sign-in page with 0 listings. Retrying
# that every scan is not just wasted work — hammering it gets the whole session
# challenged, which would break the *active* listing scrape that does work. So
# repeated failures trip a circuit breaker that parks sold fetching for a while.
MARKET_FAIL_THRESHOLD = 3          # consecutive failed rounds before opening
MARKET_COOLDOWN_HOURS = 24         # how long to stop trying once open
MARKET_NONE_CACHE_HOURS = 1        # re-check an unpriceable bucket hourly, not every scan


def _market_circuit_open(conn, now):
    """(is_open, state_dict) — True while the sold-fetch cooldown is still active."""
    try:
        state = json.loads(meta_get(conn, "market_circuit", "") or "{}")
    except Exception:
        state = {}
    until = state.get("until")
    if until:
        try:
            if now < datetime.fromisoformat(until):
                return True, state
        except Exception:
            pass
        # Cooldown lapsed (or unparseable) -> start fresh. If we returned the stale
        # {"fails": N>=threshold} here, the very next failure would re-trip the breaker
        # immediately, so the N-consecutive-failures guard would only ever work once.
        return False, {"fails": 0, "until": None}
    return False, state


def _market_recovered(conn):
    """True only once a sold fetch has really SUCCEEDED (it stores fails=0). A cooldown that
    merely lapsed leaves the old failure count (or a fresh failed probe's 1), and announcing
    'sold comps readable again' then was false: the next pass re-sent 'unavailable'."""
    try:
        state = json.loads(meta_get(conn, "market_circuit", "") or "{}")
    except Exception:
        return False
    return int(state.get("fails", 0) or 0) == 0 and not state.get("until")


def _market_record_result(conn, state, ok, now):
    """Track consecutive sold-fetch failures; open the breaker past the threshold."""
    if ok:
        meta_set(conn, "market_circuit", json.dumps({"fails": 0, "until": None}))
        return
    fails = int(state.get("fails", 0)) + 1
    until = None
    if fails >= MARKET_FAIL_THRESHOLD:
        until = (now + timedelta(hours=MARKET_COOLDOWN_HOURS)).isoformat()
        print(f"market pricing unavailable ({fails} consecutive failed sold fetches) — "
              f"pausing sold lookups for {MARKET_COOLDOWN_HOURS}h. Deal alerts fall back to "
              "active asking prices until this recovers.", file=sys.stderr)
    meta_set(conn, "market_circuit", json.dumps({"fails": fails, "until": until}))


def get_market_prices(conn, domain, watch, grades, cache_hours=6, allow_write=True,
                      allow_fetch=True):
    """Cached recent-sold median price per grade bucket -> {grade: price_or_None}.

    Only the priceable buckets in `grades` (MARKET_GRADES) are computed. Results
    are cached ~cache_hours in the meta table under 'market:<watch>:<grade>'; the
    watch's sold listings are fetched at most once per call (shared across every
    bucket that needs refreshing). An unpriceable bucket is negative-cached for a
    shorter window so it retries periodically rather than on every single scan.
    allow_fetch=False (priority fast-tier passes) serves only the cache: sold probes run
    on full scans, so they never stall the price-target tier.
    """
    name = watch["name"]
    priceable = [g for g in grades if g in MARKET_GRADES]
    now = datetime.now(timezone.utc)
    out = {}
    missing = []
    for g in priceable:
        raw = meta_get(conn, f"market:{name}:{g}")
        if raw:
            try:
                data = json.loads(raw)
                age = (now - datetime.fromisoformat(data["ts"])).total_seconds()
                ttl = cache_hours if data.get("price") is not None else MARKET_NONE_CACHE_HOURS
                if age < ttl * 3600:
                    out[g] = data["price"]
                    continue
            except Exception:
                pass
        missing.append(g)

    if missing:
        is_open, state = _market_circuit_open(conn, now)
        if is_open or not allow_fetch:
            # Sold lookups are parked (or deferred to a full scan) — don't touch eBay,
            # just report "no market".
            for g in missing:
                out[g] = None
            return out
        try:
            sales = fetch_sold_sales(domain, watch)   # one fetch for all buckets
        except Exception as e:
            print(f"[{name}] market price error: {e}", file=sys.stderr)
            sales = None
        # An empty result means the sold page was a challenge/sign-in wall (or the
        # card genuinely has no comps) — either way it's a failed round.
        if allow_write:
            _market_record_result(conn, state, bool(sales), now)
        for g in missing:
            price = median_recent_price(sales, g) if sales else None
            out[g] = price
            if allow_write:
                meta_set(conn, f"market:{name}:{g}",
                         json.dumps({"price": price, "ts": now.isoformat()}))
    return out


# ---------------------------------------------------------------------------
# Seen-listing store
# ---------------------------------------------------------------------------

def db_connect():
    # timeout lets a run wait out a lock instead of erroring if a manual run
    # overlaps the scheduled one.
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS seen ("
        "  watch TEXT, item_id TEXT, grade TEXT, first_seen TEXT,"
        "  price REAL, price_str TEXT, last_seen TEXT, below_alerted INTEGER DEFAULT 0,"
        "  price_alerted INTEGER DEFAULT 0,"
        "  PRIMARY KEY (watch, item_id))"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    # Migrate older DBs that predate later columns.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(seen)")}
    if "price" not in cols:
        conn.execute("ALTER TABLE seen ADD COLUMN price REAL")
    if "price_str" not in cols:
        conn.execute("ALTER TABLE seen ADD COLUMN price_str TEXT")
    if "last_seen" not in cols:
        conn.execute("ALTER TABLE seen ADD COLUMN last_seen TEXT")
    if "below_alerted" not in cols:
        conn.execute("ALTER TABLE seen ADD COLUMN below_alerted INTEGER DEFAULT 0")
    if "price_alerted" not in cols:
        conn.execute("ALTER TABLE seen ADD COLUMN price_alerted INTEGER DEFAULT 0")
    if "last_price" not in cols:   # last OBSERVED price (NULL -> fall back to price)
        conn.execute("ALTER TABLE seen ADD COLUMN last_price REAL")
    # Baseline last_seen (to first_seen's date) so pruning has a reference.
    conn.execute("UPDATE seen SET last_seen=substr(first_seen,1,10) WHERE last_seen IS NULL")
    # Tombstones: pruned rows are MOVED here (not deleted), so a still-live listing that went
    # unobserved past prune_days (e.g. only a rarely-run query returns it) is restored with
    # its price/flags when it resurfaces instead of re-alerting as "new".
    conn.execute(
        "CREATE TABLE IF NOT EXISTS gone ("
        "  watch TEXT, item_id TEXT, grade TEXT, first_seen TEXT,"
        "  price REAL, price_str TEXT, last_seen TEXT, below_alerted INTEGER DEFAULT 0,"
        "  price_alerted INTEGER DEFAULT 0,"
        "  PRIMARY KEY (watch, item_id))"
    )
    # Every ping sent (kind: new / target_new / target_cut / drop / below; via: own / sweep /
    # band) with eBay's listing time and the listed->pinged delay: ping volume and latency over
    # time can be read from the committed seen.db.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS pings ("
        "  ts TEXT, watch TEXT, item_id TEXT, kind TEXT, grade TEXT, price REAL,"
        "  listed_at TEXT, latency_s REAL, via TEXT)"
    )
    # Grades read from eBay's item details, for slabs whose title gives none (see listing_grade).
    conn.execute("CREATE TABLE IF NOT EXISTS details (item_id TEXT PRIMARY KEY, grade TEXT, name TEXT, ts TEXT)")
    # Listings recognised by their photo, their title doesn't name the card (sure: its number was read in the photo).
    conn.execute("CREATE TABLE IF NOT EXISTS photos (item_id TEXT, watch TEXT, grade TEXT, sure INTEGER, why TEXT, ts TEXT, "
                 "PRIMARY KEY (item_id, watch))")
    conn.commit()
    return conn


def listing_grade(listing, conn, ask=True, save=True):
    """(grade bucket, where it comes from: "title" or "details"). About 1 matching listing in 20 is a slab
    whose title gives no grade: eBay's own "Graded" mark says so, and the item details say which grade
    (one call, kept in seen.db; `ask` False: only if already known). Bucket None: not known yet.
    Where the title gives a grade, the title counts."""
    grade = classify_grade(listing["title"])
    if not listing.get("slab") or not (grade == "ungraded"
                                       or (grade == "other_graded" and not _ANY_GRADE.search(listing["title"]))):
        return grade, "title"
    row = conn.execute("SELECT grade FROM details WHERE item_id=?", (listing["item_id"],)).fetchone()
    if row:
        return row[0], "details"
    found = listing.get("_details") or (api_details(listing) if ask else None)
    if found:
        listing["_details"] = found            # (asked once per pass at most)
    if not found or found["gone"]:
        return None, "details"
    if save:
        save_details(conn, listing["item_id"], found)
    return found["grade"] or "other_graded", "details"


def save_details(conn, item_id, found):
    conn.execute("INSERT OR REPLACE INTO details (item_id, grade, name, ts) VALUES (?,?,?,?)",
                 (item_id, found["grade"] or "other_graded", found["name"], datetime.now(timezone.utc).isoformat()))
    conn.commit()


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def meta_set(conn, key, value):
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    conn.commit()


_SEEN_COLS = ("watch, item_id, grade, first_seen, price, price_str, last_seen, "
              "below_alerted, price_alerted")


def restore_gone(conn, watch, item_ids):
    """Move pruned (tombstoned) rows for these resurfaced items back into seen."""
    ids = list(item_ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        conn.execute(f"INSERT OR IGNORE INTO seen ({_SEEN_COLS}) SELECT {_SEEN_COLS} FROM gone "
                     f"WHERE watch=? AND item_id IN ({q})", [watch, *chunk])
        conn.execute(f"DELETE FROM gone WHERE watch=? AND item_id IN ({q})", [watch, *chunk])
    conn.commit()


def prune_seen(conn, days, keep_watches=()):
    """Tombstone seen rows not observed in `days` days (sold/ended listings).

    Rows of `keep_watches` (watches that matched nothing this scan: blocked, broken or
    just quiet) are kept, so an outage can't erase a watch's dedup memory. Tombstones
    older than 6x `days` are dropped for good.
    """
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=days)).date().isoformat()
    keep = list(keep_watches or ())
    cond = "last_seen IS NOT NULL AND last_seen < ?"
    args = [cutoff]
    if keep:
        cond += " AND watch NOT IN (%s)" % ",".join("?" * len(keep))
        args += keep
    conn.execute("DELETE FROM gone WHERE last_seen < ?",
                 ((now - timedelta(days=6 * days)).date().isoformat(),))
    conn.execute("DELETE FROM pings WHERE ts < ?", ((now - timedelta(days=6 * days)).isoformat(),))
    # read again after a while, in case the seller corrected them
    conn.execute("DELETE FROM details WHERE ts < ?", ((now - timedelta(days=2 * days)).isoformat(),))
    conn.execute("DELETE FROM photos WHERE ts < ?", ((now - timedelta(days=6 * days)).isoformat(),))
    conn.execute(f"INSERT OR REPLACE INTO gone ({_SEEN_COLS}) SELECT {_SEEN_COLS} FROM seen "
                 f"WHERE {cond}", args)
    cur = conn.execute(f"DELETE FROM seen WHERE {cond}", args)
    conn.commit()
    return cur.rowcount


def mark_seen(conn, watch, item_id, grade, price=None, price_str=None, below_alerted=0,
              price_alerted=0):
    now = datetime.now(timezone.utc)
    conn.execute(
        "INSERT OR IGNORE INTO seen (watch, item_id, grade, first_seen, price, price_str, last_seen, "
        "below_alerted, price_alerted) VALUES (?,?,?,?,?,?,?,?,?)",
        (watch, item_id, grade, now.isoformat(), price, price_str, now.date().isoformat(),
         below_alerted, price_alerted),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Discord
# ---------------------------------------------------------------------------

# Set when Discord rejects the webhook URL itself (401/404: deleted, rotated or mistyped). No
# alert can be delivered any more, so the CI loop stops with an error instead of scanning on.
WEBHOOK_DEAD = {"status": None}


def _post_webhook(webhook_url, payload, attempts=4):
    """POST to Discord, backing off on 429 (whose body may be HTML), Discord 5xx, and
    transient connection errors — so a one-off blip doesn't drop a health/market notice
    (listing alerts already retry next scan, but the plain notices are fire-and-forget)."""
    resp = None
    for i in range(attempts):
        last = i == attempts - 1
        try:
            resp = requests.post(webhook_url, json=payload, timeout=20)
        except requests.exceptions.ReadTimeout:
            # The request went out but Discord didn't answer in time: it has usually posted the
            # message anyway. Re-sending turned one listing into many identical pings (each retry
            # here, then every pass while the listing stayed unseen), so count it as delivered.
            print("Discord didn't answer within 20 s; treating the message as delivered (not re-sending).",
                  file=sys.stderr)
            return
        except requests.RequestException:
            if last:
                raise
            time.sleep(min(2 ** i, 30) + 0.5)
            continue
        if resp.status_code == 429:
            retry = None
            try:
                retry = float(resp.json().get("retry_after", 0))
            except Exception:
                pass
            if not retry:
                try:
                    retry = float(resp.headers.get("Retry-After", 1))
                except Exception:
                    retry = 1.0
            time.sleep(min(retry, 30) + 0.5)
            continue
        if 500 <= resp.status_code < 600 and not last:
            time.sleep(min(2 ** i, 30) + 0.5)   # transient Discord server error -> back off
            continue
        if resp.status_code in (401, 404):
            WEBHOOK_DEAD["status"] = resp.status_code
        resp.raise_for_status()
        return
    if resp is not None:
        resp.raise_for_status()


def send_simple_discord(webhook_url, title, text, color, mention=None, silent=False):
    """Post a plain (non-listing) embed, e.g. a health/status alert. `mention` (a Discord
    user id) pings that user — for the notices that need action, not the all-clears.
    `silent` posts it without any notification (Discord's SUPPRESS_NOTIFICATIONS flag)."""
    payload = {"embeds": [{"title": title, "description": text, "color": color,
                           "timestamp": datetime.now(timezone.utc).isoformat()}]}
    if mention:
        payload["content"] = f"<@{mention}> {title}"
        payload["allowed_mentions"] = {"users": [str(mention)]}
    if silent:
        payload["flags"] = 4096
    _post_webhook(webhook_url, payload)


def is_auction(listing):
    """True if the listing is an auction (eBay shows a bid count on auctions only)."""
    bids = listing.get("bids") or ""
    fmt = listing.get("format") or ""
    return "bid" in bids.lower() or "bid" in fmt.lower()


def _listing_type(listing):
    """Human-readable buying format, e.g. 'Auction · 5 bids' or 'Buy It Now · Best Offer'."""
    bids = listing.get("bids")
    fmt = (listing.get("format") or "").lower()
    if bids:
        return f"🔨 Auction · {bids}"
    if "also an auction" in fmt:
        return "🏷️ Buy It Now (until the first bid)"     # eBay then takes the Buy It Now away
    if "best offer" in fmt:
        return "🏷️ Buy It Now · or Best Offer"
    if "buy it now" in fmt or "buy-it-now" in fmt:
        return "🏷️ Buy It Now"
    if listing.get("format"):
        return listing["format"]
    return None


def _short_name(watch_name):
    """'Mew ex 232/091 SIR (Paldean Fates)' -> 'Mew ex 232/091 SIR' (a push shows ~60 chars)."""
    return re.split(r" \(| — ", watch_name or "", maxsplit=1)[0].strip() or watch_name


def _ship_cost(shipping):
    """'+$5.99 delivery' -> 5.99, 'Free delivery' -> 0.0, unknown -> None."""
    if not shipping:
        return None
    if re.search(r"\bfree\b", shipping, re.IGNORECASE):
        return 0.0
    mt = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", shipping)
    return float(mt.group(1).replace(",", "")) if mt else None


def _age_text(listed_at, now=None):
    secs = ((now or datetime.now(timezone.utc)) - listed_at).total_seconds()
    if secs < 90:
        return "just listed"
    if secs < 3600:
        return f"listed {secs / 60:.0f} min ago"
    if secs < 2 * 86400:
        return f"listed {secs / 3600:.0f} h ago"
    return f"listed {secs / 86400:.0f} d ago"


# Condition as the seller states it in the title (eBay's own field is a generic "Pre-Owned" /
# "New (Other)", or seller promo text on grouped results). Played/damaged raw copies never alert.
_TITLE_CONDITION = re.compile(r"\b(NM[-/ ]?MT|NM\+?|near[\s-]*mint\+?|LP\+?|lightly[\s-]*played|mint)\b",
                              re.IGNORECASE)
STALE_LISTING_HOURS = 6     # a "new" match listed longer ago than this is labelled an older listing
JUST_LISTED_MINUTES = 20    # ...and one listed more recently is genuinely new, whatever query found it
SELLER_WARN_PRICE = 100     # a ping warns about a seller with little or poor feedback from this price up (a deal always)
TASK_NEW_CAP = 8            # new-listing pings per watch from one sweep page before the rest seed silently
DEAL_CAP = 8                # @mentions for copies far under market per watch in 24 hours: more than that is a wrong price
SWEEP_RETRY_SECONDS = 10    # a failed sweep is due again this soon, not a whole interval later


def _just_listed(listing, now=None):
    """eBay says it went live within the last JUST_LISTED_MINUTES (and not in the future: a
    clock or timezone slip makes ages negative, which must never count as fresh)."""
    la = listing.get("listed_at")
    if not isinstance(la, datetime):
        return False
    age = ((now or datetime.now(timezone.utc)) - la).total_seconds()
    return -300 <= age <= JUST_LISTED_MINUTES * 60


def details_notes(found, grade, named=True, number=None, says="The title says"):
    """Lines for a ping with an @mention from eBay's item details `found` (see api_details; None = not read)
    -> (lines, doubtful). `named`: the title itself gives the grade (or the label in the photo: `says`); `number`:
    the card's own, "218"."""
    if not found:
        return [], not named
    label, lines, doubt = GRADE_LABELS.get(grade, grade), [], not named
    if found["gone"]:
        lines.append("⚠️ **Probably gone already**: eBay shows none left")
    elif grade == "ungraded":
        pass                                   # (one that eBay has as graded has its grade from the details)
    elif named and found["grade"] is None:
        lines.append(f"⚠️ **{says} {label}, but eBay has it as an ungraded card**: check the photo")
        doubt = True
    elif named and found["grade"] != grade:
        lines.append(f"⚠️ **{says} {label}, eBay's item details say {found['name']}**: check the photo")
        doubt = True
    theirs = re.findall(r"(?<!\d)\d{1,3}(?!\d)", found.get("number") or "")          # ("218/203", "SM191"; not "2021")
    if theirs and str(number or "").isdigit() and int(number) not in map(int, theirs):
        lines.append(f"⚠️ **eBay's item details say card number {found['number']}**: check the photo")
        doubt = True
    if found["cert"]:
        link = (f"[{found['cert']}](https://www.psacard.com/cert/{found['cert']})"
                if found["name"].startswith("PSA") and found["cert"].isdigit() else found["cert"])
        lines.append(f"Certificate {link} (entered by the seller)")
    return lines, doubt


def send_discord(webhook_url, watch_name, listing, grade,
                 event="new", old_price_str=None, drop_pct=None, market_price=None,
                 market_kind="sold", is_deal=None, mention=None, alert_threshold=None):
    """One listing ping. The push text (message content, what a phone notification shows)
    leads with what decides a buy: price + shipping, grade, how far under target/reference,
    Best Offer, how long ago it was listed. A price-target hit always uses the 🔔 format,
    whether the listing is new or was cut under the target; a `mention` without a target is a
    copy far under its market price and uses the 🔥 format, new or cut."""
    label = GRADE_LABELS.get(grade, grade)
    # Be explicit about what the comparison is against: a market price (whose, and of copies in which condition:
    # "_ref_note"), a manually set reference, or just what comparable listings are currently ASKING (weakest).
    ref_word, ref_field, ref_note = {
        "tcgplayer": ("market", "TCGplayer market price", listing.get("_ref_note")),
        "sold": ("market", "eBay recent sales", listing.get("_ref_note")),
        "manual": ("reference", "Reference (set)", None),
    }.get(market_kind, ("asking", "Asking prices (no sales data)", "three in four sellers ask more"))
    emoji = GRADE_EMOJI.get(grade, "•")
    company = GRADE_COMPANY.get(grade, "—")
    price = listing.get("price_str") or "N/A"
    url = listing["url"]
    shipping = listing.get("shipping")
    cur_low = listing.get("price_low")
    short = _short_name(watch_name)
    ship = _ship_cost(shipping)
    ship_bit = "" if ship is None else (" free ship" if ship == 0 else f" +${ship:,.2f} ship")
    offer = "best offer" in (listing.get("format") or "").lower()
    listed_at = listing.get("listed_at") if isinstance(listing.get("listed_at"), datetime) else None
    age = _age_text(listed_at) if listed_at else None
    stale = bool(listed_at and event == "new"
                 and (datetime.now(timezone.utc) - listed_at).total_seconds() > STALE_LISTING_HOURS * 3600)
    target = alert_threshold is not None and event in ("new", "price_alert")
    deal = bool(mention) and not target
    score, positive = listing.get("feedback") or (None, None)      # the seller's, from the API (never stored)

    # Price comparison (market_price: see _reference in scan_once).
    vs_pct = round((cur_low - market_price) / market_price * 100) if (market_price and cur_low is not None) else None
    # The "below" badge/styling must reflect the caller's actual deal decision (which
    # honors below_floor + below_ask_pct), not a naive cur < reference — otherwise a
    # listing a hair under the reference gets a misleading "🔥 below" badge. Fall back
    # to the naive test only when the caller doesn't pass one (e.g. status embeds).
    if is_deal is None:
        below = bool(market_price and cur_low is not None and cur_low < market_price)
    else:
        below = bool(is_deal)
    tail = (" · Best Offer" if offer else "") + (f" · {age}" if age else "") + f" · {short}"

    if target:
        color = 0xE74C3C  # red — a watched price target was hit
        under = (alert_threshold - cur_low) if cur_low is not None else None
        at_target = under is not None and abs(under) < 0.005     # an at_or_below rule's exact price
        under_bit = (f"at your {_fmt_price(alert_threshold)} target" if at_target
                     else f"${under:,.0f} ({under / alert_threshold * 100:.1f}%) under your {_fmt_price(alert_threshold)} target"
                     if under is not None else f"below your {_fmt_price(alert_threshold)} target")
        how = (f"cut from {old_price_str}" if (event == "price_alert" and old_price_str)
               else "older listing, newly found" if stale
               else "found by the price-band search" if (listing.get("_via") == "band" and not listed_at)
               else "new listing")
        author = f"🔔  Price target hit ({how}) · {watch_name}"
        foot = "eBay · price target"
        content = (f"🔔 {price}{ship_bit} · {label} · "
                   + ("PROBABLY GONE · " if listing.get("_gone") else "")
                   + ("CHECK THE PHOTO · " if listing.get("_unsure") else "") + under_bit + tail)
        headline = f"## {price}" + (f"  ·  _{shipping}_" if shipping else "") + "\n" if price != "N/A" else ""
    elif event == "below_market" or deal:
        color = 0xF39C12  # amber "deal"
        far = f"{abs(vs_pct)}% below {ref_word}" if vs_pct is not None else f"below {ref_word}"
        how = {"new": "older listing, newly found" if stale else "new listing", "drop": f"cut from {old_price_str}"}.get(event)
        author = f"🔥  {far[0].upper() + far[1:]}{f' ({how})' if how else ''} · {watch_name}"
        foot = f"eBay · below {ref_word}"
        content = (f"🔥 {price}{ship_bit} · {far} · {label}" + (f" · was {old_price_str}" if event == "drop" else "")
                   + (" · NEW SELLER" if deal and score is not None and score < 10 else "") + tail)
        headline = f"## {price}" + (f"  ·  _{shipping}_" if shipping else "") + "\n" if price != "N/A" else ""
    elif event == "drop":
        color = 0x2E7D32
        author = f"📉  Price drop · {watch_name}"
        foot = "eBay · price drop"
        content = (f"📉 {price}{ship_bit} · was {old_price_str}" + (f" (−{drop_pct}%)" if drop_pct else "")
                   + f" · {label}" + (" · CHECK THE PHOTO" if listing.get("_odd") else "") + tail)
        pct_bit = f"  ·  **−{drop_pct}% off**" if drop_pct else ""
        headline = f"## {price}   ~~{old_price_str}~~{pct_bit}\n" if price != "N/A" else ""
    else:
        color = 0xF39C12 if below else GRADE_COLORS.get(grade, 0x2F3136)
        author = (f"📜  Newly matched ({age}) · {watch_name}" if stale else f"🆕  {watch_name}")
        foot = "eBay · newly matched (older listing)" if stale else "eBay · newly listed"
        content = (f"{emoji} {price}{ship_bit} · {label}" + (" · CHECK THE PHOTO" if listing.get("_odd") else "")
                   + (f" · 🔥 {abs(vs_pct)}% below {ref_word}" if (below and vs_pct is not None)
                      else (f" · 🔥 below {ref_word}" if below else "")) + tail)
        price_bit = f"## {price}" + (f"  ·  _{shipping}_" if shipping else "")
        headline = f"{price_bit}\n" if price != "N/A" else ""

    deal_line = ""
    if below and not target:
        deal_line = (f"🔥 **{abs(vs_pct)}% below {ref_word}**\n" if vs_pct is not None
                     else f"🔥 **below {ref_word}**\n")
    target_line = ""
    if target:
        target_line = (f"🎯 **at your {_fmt_price(alert_threshold)} target**\n"
                       if (cur_low is not None and abs(alert_threshold - cur_low) < 0.005)
                       else f"🎯 **${alert_threshold - cur_low:,.0f} under your {_fmt_price(alert_threshold)} target**\n"
                       if cur_low is not None else f"🎯 **below your {_fmt_price(alert_threshold)} target**\n")
    # Way under the reference is more often a fake, a mislabel or a scam than a steal.
    warn_line = ("⚠️ **Unusually cheap** ({:.0f}% of {}) — check the photos, title and seller first\n"
                 .format(cur_low / market_price * 100, ref_word)
                 if (market_price and cur_low is not None and cur_low <= 0.5 * market_price) else "")
    if score is not None and cur_low is not None and (cur_low >= SELLER_WARN_PRICE or deal):
        if score < 10:
            warn_line += f"⚠️ **Seller with almost no history** (feedback score {score})\n"
        elif positive == 0:                 # (of the last 12 months' ratings; a score of 253 can't be all bad)
            warn_line += f"⚠️ **Seller without a rating in the last 12 months** (feedback score {score:,})\n"
        elif positive < 95:
            warn_line += f"⚠️ **Seller with only {positive:g}% positive feedback**\n"
    notes = "".join(f"{n}\n" for n in listing.get("_notes") or ())

    description = (
        f"{headline}"
        f"{target_line}"
        f"{deal_line}"
        f"{warn_line}"
        f"{emoji} **{label}**" + (f"  ·  {company}" if grade != "ungraded" else "") + "\n"
        f"{notes}\n"
        f"**[View listing on eBay  ↗]({url})**"
    )

    # Secondary details, only shown when they add something.
    fields = []
    ltype = _listing_type(listing)
    if ltype:
        fields.append({"name": "Format", "value": ltype[:80], "inline": True})
    if cur_low is not None and ship:
        fields.append({"name": "Total with shipping", "value": _fmt_price(cur_low + ship), "inline": True})
    cond = _TITLE_CONDITION.search(listing.get("title") or "") if grade == "ungraded" else None
    if cond:
        fields.append({"name": "Condition (title)", "value": cond.group(0)[:40], "inline": True})
    elif listing.get("_condition"):         # as the seller entered it in eBay's item details
        fields.append({"name": "Condition", "value": listing["_condition"].replace("_", " ").capitalize(), "inline": True})
    if listing.get("location") and canon_region(listing["location"]) != "US":
        fields.append({"name": "Location", "value": f"📍 {listing['location'][:78]}", "inline": True})
    if score is not None:
        fields.append({"name": "Seller feedback", "value": f"{score:,}" + (f" ({positive:g}% positive)" if positive else ""), "inline": True})
    if listed_at:   # Discord renders <t:..:R> as "3 minutes ago" in the reader's own time
        fields.append({"name": "Listed", "value": f"<t:{int(listed_at.timestamp())}:R>", "inline": True})
    if market_price:
        mv = (f"${market_price:,.0f}" + (f"  ({vs_pct:+d}%)" if vs_pct is not None else "")
              + (f"\n{ref_note[:200]}" if ref_note else ""))
        fields.append({"name": ref_field, "value": mv, "inline": True})

    embed = {
        "author": {"name": author[:256]},   # Discord rejects the whole webhook past 256
        "title": listing["title"][:250],
        "url": url,
        "color": color,
        "description": description,
        "fields": fields,
        "footer": {"text": f"{foot} · #{listing.get('item_id', '')}"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if listing.get("image"):
        if mention:
            embed["image"] = {"url": listing["image"]}       # big picture: the ping that matters
        else:
            embed["thumbnail"] = {"url": listing["image"]}

    payload = {
        "content": content[:1900],
        "embeds": [embed],
    }
    # An @mention only pings if it's in the top-level content AND allowed_mentions
    # permits that user; webhooks otherwise suppress mentions.
    if mention:
        payload["content"] = f"<@{mention}> {payload['content']}"
        payload["allowed_mentions"] = {"users": [str(mention)]}
    _post_webhook(webhook_url, payload)


# ---------------------------------------------------------------------------
# Main scan
# ---------------------------------------------------------------------------

def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def price_floor(watch, listing=None):
    """From which price a listing counts as this watch's card: config "min_price", which keeps a cheap base card with
    the same number out. A copy that says it's the dear printing may cost less: "min_price_named": {"price": 120,
    "title": ["sp", "special", ...]} is the floor for one whose title has one of these (whole) words, or that eBay's
    catalogue number identifies. Without a listing: the lowest price any copy may have."""
    floor, named = watch.get("min_price"), watch.get("min_price_named")
    if floor is None or not isinstance(named, dict) or named.get("price") is None or _bad_number(named["price"]):
        return floor
    if (listing is None or catalog_match(listing, watch)
            or any(re.search(rf"\b{re.escape(str(t))}\b", listing["title"], re.IGNORECASE) for t in named.get("title") or ())):
        return min(floor, named["price"])
    return floor


def price_ok(price_low, watch, listing=None):
    lo, hi = price_floor(watch, listing), watch.get("max_price")
    if price_low is None:
        return True  # can't tell (e.g. auction range) -> don't filter out
    if lo is not None and price_low < lo:
        return False
    if hi is not None and price_low > hi:
        return False
    return True


def parse_price_alerts(watch):
    """Normalize a watch's optional `price_alerts` into a list of rules.

    Each config rule is {"grade": <bucket or omitted for any>, "below": <price>,
    "mention": <Discord USER id, optional>}. (Only user mentions are wired — a role id
    would need the <@&id> form; see send_discord.) A rule fires (and @mentions) when a
    matched listing of that grade is priced strictly BELOW `below`, or — written as
    "at_or_below": <price> instead ("PSA 10 at $500 or below") — at that price or less.
    Returns a list of {"grade", "below", "mention", "inclusive"} with grade normalized (or
    None = any; "below" holds the threshold either way). Malformed rules (no numeric
    threshold) are dropped silently so one typo can't break the scan.
    """
    out = []
    for r in (watch.get("price_alerts") or []):
        if not isinstance(r, dict):
            continue
        inclusive = r.get("at_or_below") is not None
        try:
            below = float(r.get("at_or_below") if inclusive else r.get("below"))
        except (TypeError, ValueError):
            continue
        g = r.get("grade")
        gk = g.lower().replace(" ", "") if isinstance(g, str) and g.strip() else None
        mention = r.get("mention")
        mention = str(mention).strip() if mention not in (None, "") else None
        out.append({"grade": gk, "below": below, "mention": mention, "inclusive": inclusive})
    return out


def under_target(rule, price):
    """Is `price` under the rule's threshold: strictly below it, or at it for an at_or_below rule?"""
    return price is not None and (price <= rule["below"] if rule.get("inclusive") else price < rule["below"])


def price_alert_sig(rules):
    """A watch's price rules as stored in meta pa_sig:<watch> (a change re-syncs its flags). An
    inclusive at_or_below rule adds a marker, so existing 'below' rules keep their old signature."""
    return json.dumps(sorted([r["grade"] or "*", r["below"]] + (["<="] if r.get("inclusive") else [])
                             for r in rules))


def price_alert_hit(rules, grade, price):
    """Return the first price_alert rule matched by (grade, price), or None.

    A rule matches when its grade is None (any) or equals `grade`, AND `price` is
    known and under the rule's threshold (see under_target).
    """
    if price is None:
        return None
    for r in rules:
        if (r["grade"] is None or r["grade"] == grade) and under_target(r, price):
            return r
    return None


def priority_watches(cfg):
    """Watches for the fast-poll tier: those with a price-target @mention (`price_alerts`)
    or an explicit `"priority": true`. Empty -> no fast tier. Concentrating the extra
    scraping on just these keeps under-target deals detected sooner without ~doubling the
    whole scrape rate (and its eBay soft-block risk)."""
    return [w for w in cfg.get("watches", []) if w.get("priority") or w.get("price_alerts")]


# Whole-scan outcome of the most recent FULL scan_once (read by the CI loop in main) and
# this machine's public egress country (set by main when --reroll-exit is used).
LAST_SCAN = {}
EGRESS = {"country": None}
# When the priority (price-target) watches were last scanned (time.monotonic(): a priority-only
# pass or a priority round inside a full pass), so neither runs again before it is due.
PRIO_CLOCK = {"at": None}
# When each fast task (sweep / price band, keyed like scan_tasks()) last ran (time.monotonic()).
TASK_CLOCK = {}
# API mode, per sweep (same keys): {"window": seconds its date filter reaches back, "ok_at": its last good run}.
SWEEP_STATE = {}
# API mode, per price band: how often it ran, to take turns between its searches (see scan_tasks).
BAND_TURNS = Counter()
# API mode, per price-target watch: the listings of its grade that the target search returned last time.
# And per target search: how often in a row eBay refused it while answering others.
TARGET_SEEN = {}
TARGET_FAILS = Counter()
# API mode, per listing: until when (time.monotonic()) it isn't pinged, because its own price isn't what the search says.
TARGET_HOLD = {}
# The photo check (see photo_start). "check": the photo_check.PhotoCheck at work, None = off. "asked": listing -> when its
# photo was looked at, "open": those being looked at now -> (listing, the task that found it), "failed": listing -> how
# often its photo couldn't be loaded, "misses": photos in a row that couldn't. "samples": price-target card -> address
# of a photo known to show it, "tried": listings asked for as a sample. "pinged": card -> when, for PHOTO_NEW_CAP.
# "last": when the photo search last ran (UTC; kept in the database), "from": listings up since before then are done.
PHOTO = {"check": None, "asked": {}, "open": {}, "failed": Counter(), "misses": 0, "samples": {}, "tried": set(),
         "pinged": {}, "last": None, "from": None, "stats": Counter()}
PHOTO_ASK_FROM = 40          # dollars: cheaper listings that only a group search turned up aren't looked at
PHOTO_MISSES = 30            # this many photos in a row not loaded: eBay's pictures can't be reached from here
PHOTO_NEW_CAP = 6            # new listings an hour that a card may announce by photo alone; the rest are recorded silently
PHOTO_WAIT = 6.0             # seconds a price-target ping waits for a look at the photo
# CI hard stop for a pass (time.monotonic()), set by main's loop: past it a pass starts no further
# watch or task. The loop only starts a full pass that the previous pass's duration says fits, so
# a pass slower than that one (a 403 storm, a slower pace) could otherwise overrun the workflow
# step's timeout-minutes, which fails the step and drops the requeue chain.
PASS_STOP = {"at": None}
PASS_OVERRUN_SECONDS = 600   # how far past the loop's own deadline a started pass may run


def scan_tasks(cfg):
    """The fast searches interleaved with full passes, most urgent first.

    * target searches (config "target_searches", API only): several price-target watches in one search by the
      details eBay has of an item (target_task), every target_interval_seconds.
    * sweeps (config "sweeps"): one eBay OR search, newest first, up to 240 results, covering
      several watches at once ("aquapolis (houndoom,slowking,azumarill,umbreon)"); every
      covered watch runs its own gates on the results. A sweep covering a price-target watch
      runs every sweep_priority_interval_seconds, the rest every sweep_interval_seconds.
    * price bands: per price_alerts rule, the watch's price_band_query (default: its first
      query), Buy It Now only, priced between price_band_floor (default: the larger of
      min_price and 40% of the target) and the target, cheapest first. Newest-first searches
      never see an OLD listing whose price was cut under target; this does. Every
      price_band_interval_seconds; only listings that hit the rule are processed. (Once an hour is
      enough for a watch that a target search covers: see base_every.)
    """
    every = float(cfg.get("sweep_interval_seconds", 60) or 0)
    every_p = float(cfg.get("sweep_priority_interval_seconds", every) or 0)
    every_b = float(cfg.get("price_band_interval_seconds", 0) or 0)
    wmap = {w.get("name"): w for w in (cfg.get("watches") or []) if isinstance(w, dict)}
    auctions = bool(cfg.get("include_auctions", False))
    tasks, covered = [], set()
    every_t = float(cfg.get("target_interval_seconds", 0) or 0)
    if api_enabled() and every_t > 0 and isinstance(cfg.get("target_searches"), list):
        for search in cfg["target_searches"]:
            t = target_task(search, wmap, every_t) if isinstance(search, dict) else None
            if t:
                tasks.append(t)
                covered.update((n, rule) for n in t["watches"] for rule in t["rules"][n])
    for sw in cfg.get("sweeps") or []:
        if not isinstance(sw, dict) or not isinstance(sw.get("query"), str) or not sw["query"].strip():
            continue
        names = [n for n in (sw.get("watches") or []) if n in wmap]
        prio = any(wmap[n].get("price_alerts") or wmap[n].get("priority") for n in names)
        iv = every_p if prio else every
        if not names or iv <= 0:
            continue
        try:
            per_page = int(sw.get("per_page", 240))
        except (TypeError, ValueError):
            per_page = 240
        params = {"_ipg": str(max(60, min(240, per_page)))}
        if not any(wmap[n].get("allow_auctions", auctions) for n in names):
            params["LH_BIN"] = "1"      # nothing here alerts on auctions: don't spend slots on them
        tasks.append({"key": "sweep:" + sw["query"], "kind": "sweep", "every": iv, "rank": 0 if prio else 2,
                      "query": sw["query"], "watches": names, "params": params,
                      "api_query": sw.get("api_query") or sw["query"]})   # the API's own wording, if set
    if every_b > 0:
        for name, w in wmap.items():
            q = w.get("price_band_query") or (watch_queries(w) or [None])[0]
            for rule in (parse_price_alerts(w) if q else []):
                try:
                    floor = band_floor(w, rule)
                except (TypeError, ValueError):   # a typo ("$300") must not stop every scan
                    print(f"[{name}] min_price / price_band_floor isn't a number: no price band for this "
                          "watch until it's fixed.", file=sys.stderr)
                    continue
                params = {"LH_BIN": "1", "_sop": "15", "_ipg": "240", "_udhi": f"{rule['below']:.2f}"}
                if floor > 0:
                    params["_udlo"] = f"{floor:.2f}"
                # On the API the runs alternate between those words and the card's catalogue number(s) with the
                # grade eBay has in the item details: each finds slabs the other can't see.
                cat = w.get("catalog") if isinstance(w.get("catalog"), dict) else {}
                only = f" {rule['grade']}" if rule.get("grade") in _DETAILS_GRADES else ""
                tasks.append({"key": f"band:{name}:{rule_token(rule)}", "kind": "band",
                              "every": every_b, "rank": 1, "query": q, "watches": [name], "params": params,
                              "api_queries": [q] + [f"epid:{e}{only}" for e in cat.get("epids") or ()], "rule": rule,
                              "covered": (name, rule_token(rule)) in covered})
    return sorted(tasks + photo_tasks(cfg, wmap), key=lambda t: t["rank"])


def photo_cards(watches):
    """{watch name: what the photo check needs to know of its card} (config "photo": {"art": key(s) in photo_refs.npz,
    "number": as printed on the card, "language": if it isn't the watch's own, "strict": the number must be readable})."""
    out = {}
    for w in watches or ():
        p = w.get("photo") if isinstance(w, dict) else None
        if isinstance(p, dict) and p.get("art") and p.get("number"):
            lang = p.get("language") or w.get("language") or "english"
            out[w.get("name")] = {**p, "language": "english" if lang == "any" else lang}
    return out


def photo_start(cfg, conn=None):
    """Switch the photo check on for this process, if it can work: it needs eBay's API (whose listings carry a full-size
    photo), a card with "photo" settings and the packages in requirements-photo.txt."""
    now = datetime.now(timezone.utc)
    last = _parse_utc((meta_get(conn, "photo_last") if conn else None) or "")
    PHOTO.update(check=None, asked={}, open={}, failed=Counter(), misses=0, samples={}, tried=set(), pinged={}, last=last,
                 stats=Counter())
    PHOTO["from"] = max(now - timedelta(hours=STALE_LISTING_HOURS), last - timedelta(seconds=API_LAG) if last else now - timedelta(
        hours=STALE_LISTING_HOURS))
    if not api_enabled() or not photo_cards(cfg.get("watches")) or not cfg.get("photo_interval_seconds"):
        return
    try:
        import photo_check
        why = photo_check.why_off()
        if not why:
            PHOTO["check"] = photo_check.PhotoCheck()
    except Exception as e:                     # whatever is wrong with it, the searches go on
        why = f"{type(e).__name__}: {e}"
    print(f"photo check: off ({why[:200]}); listings are recognised by their titles only" if why else
          f"photo check: on, {len(photo_cards(cfg['watches']))} cards")


# On a listing whose photo shows the card's artwork: signs that it isn't the card itself. (Lots, sealed boxes and
# jumbo cards: see is_bulk_or_sealed.)
_PHOTO_NOT = re.compile(r"\b(metal|gold\s?(?:foil|plated|metal)|custom\w*|stickers?|posters?|canvas|art\s?prints?|reprints?|"
                        r"cho(?:ose|ice)|pick\s?(?:your|a)|you\s?pick|coins?|magnets?|sleeves?|digital|online code|code card|"
                        r"fan[\s-]?(?:art|made)|blankets?|keychains?|mini)\b",
                        re.IGNORECASE)


def _title_has_number(title, number):
    """Does a title give this card number, in any of the usual spellings ("3/17", "003/017", "H4", "H04/H32")?"""
    def loose(part):
        letters, digits = re.fullmatch(r"(\D*)(\d*).*", part.strip()).groups()
        return re.escape(letters) + (rf"0*{int(digits)}(?!\d)" if digits else "")
    parts = [loose(p) for p in re.sub(r"^No\.?\s*", "", number).split("/")]
    if number[:1].isalpha():                   # "H22" says it all, "3" doesn't
        parts = parts[:1]
    return bool(re.search(r"(?<![A-Za-z0-9])" + r"\s*/\s*".join(parts), title, re.IGNORECASE))


def photo_candidates(listing, watches):
    """{watch: settings} of the cards that a listing no title rule recognised may still be, by its photo. A title that
    rules a card out does so here too, unless it only gives another number: sellers mistype those. (Settings: "not" =
    words that rule it out here only; "named" is added when the title gives the card's own number.)"""
    title, price = listing["title"], listing.get("price_low")
    if (not listing.get("image") or price is None or is_auction(listing) or is_price_range(listing.get("price_str"))
            or is_lot(title) or is_bulk_or_sealed(title) or _PHOTO_NOT.search(title)):
        return {}
    out, cards = {}, photo_cards(watches)
    for w in watches:
        name = w.get("name")
        words = [x for x in w.get("exclude") or () if not re.search(r"\d", str(x))]
        if (name in cards and price_ok(price, w) and passes_language(title, w.get("language", "english"))
                and matches_filters(title, [], words)
                and not any(re.search(rf"\b{re.escape(str(x))}\b", title, re.IGNORECASE) for x in cards[name].get("not") or ())):
            out[name] = {**cards[name], "named": _title_has_number(title, cards[name]["number"])}
    return out


def title_settles(listing, watch):
    """Does the title (or eBay's catalogue number) say that a listing is this watch's card, so that its photo has nothing
    to add? Not at a price that only the dear printing may have: there the photo tells which one it is (price_floor)."""
    title, price = listing["title"], listing.get("price_low")
    if names_other_card(title, watch) or not (
            matches_filters(title, watch.get("require", []), watch.get("exclude", []), watch.get("match_any")) or catalog_match(listing, watch)):
        return False
    return price_ok(price, watch, listing) or not price_ok(price, watch)


def photo_tasks(cfg, wmap):
    """The searches that only the photo check makes worthwhile.

    * photo: everything new among eBay's single trading cards from photo_min_price up, whatever the title says: some 380
      listings an hour (2026-12-24), so one search every photo_interval_seconds sees them all.
    * alike: eBay's own picture search, with the photo of a real copy: slabs of a price target's grade between its price
      floor and the target that look like it. The other searches only see a listing without the card's name while it
      is new; this one also finds it when its price is cut. One card per run, in turn."""
    cards = photo_cards(cfg.get("watches"))
    if not PHOTO["check"] or not cards:
        return []
    out, low = [], float(cfg.get("photo_min_price") or 0)
    every, every_a = (float(cfg.get(k) or 0) for k in ("photo_interval_seconds", "alike_interval_seconds"))
    if every > 0:
        out.append({"key": "photo", "kind": "photo", "every": every, "rank": 1, "watches": list(cards),
                    "query": f"photo: everything new from {_fmt_price(low)}", "params": {"LH_BIN": "1", "_udlo": f"{low:.2f}", "_any": True}})
    rules = [(n, r) for n in cards for r in parse_price_alerts(wmap[n]) if r["grade"] in _DETAILS_GRADES]
    if every_a > 0 and rules:
        out.append({"key": "alike", "kind": "alike", "every": every_a, "rank": 3, "rules": rules, "query": "alike:",
                    "watches": sorted({n for n, _ in rules}), "params": {"LH_BIN": "1", "_any": True, "_limit": 60}})
    return out


def photo_notes(ans, grade):
    """What the photo of a listing that its title already identifies says -> (line for the ping or None, doubtful)."""
    if not ans or ans.get("error"):
        return None, False
    if not ans["watch"]:
        if not ans["other"]:
            return None, False                 # the artwork is there, but the text can't be read
        if ans["why"] == "other artwork":
            return "⚠️ **The card isn't recognised in the photo**: have a look at it", True
        return f"⚠️ **The photo seems to show another card or print** ({ans['why']}): check it", True
    if ans["grade"] and ans["grade"] != grade:
        return f"⚠️ **The label in the photo reads {GRADE_LABELS.get(ans['grade'], ans['grade'])}**: check it", True
    if ans["sure"]:
        return "📷 The photo shows this card" + (f", {GRADE_LABELS.get(grade, grade)} on the label" if ans["grade"] else ""), False
    return None, False


def rule_token(rule):
    """A price target as text, "psa10:1500"."""
    return f"{rule.get('grade') or '*'}:{rule['below']:g}"


def band_floor(watch, rule):
    """From which price a price search looks: below it a "PSA 10" is another card, or none at all."""
    floor = watch.get("price_band_floor")
    return float(floor if floor is not None else max(float(price_floor(watch) or 0), 0.4 * rule["below"]))


def target_task(search, wmap, every):
    """One entry of config "target_searches" as a fast task, None if no watch in it has a target for its grade.

    {"watches": [...], "card_names": ["Rayquaza VMAX", ...], "words": "(218,186,...) -japanese", "max_price": 3300,
    "grade": "psa10"}: every Buy It Now listing of that grade whose item details carry one of the card names, whose
    title fits the words (optional: they keep other cards of the same name out) and that costs between the lowest
    price floor of its watches and max_price (or their highest target, if that is more). Two of these see 230 of
    the 232 real PSA 10s of six cards in their price ranges (2026-12-24), new ones and price cuts alike, for a third
    of the calls that one price search per card takes."""
    grade = str(search.get("grade") or "psa10").lower().replace(" ", "")
    given = {k: search[k] if isinstance(search.get(k), list) else [] for k in ("watches", "card_names")}
    names = [n.strip() for n in given["card_names"] if isinstance(n, str) and n.strip()]
    rules, lows, highs = {}, [], []
    for name in (n for n in given["watches"] if isinstance(n, str)):
        for rule in parse_price_alerts(wmap.get(name) or {}):
            try:
                low = band_floor(wmap[name], rule)
            except (TypeError, ValueError):      # (said by the watch's own price search)
                continue
            if rule["grade"] == grade:
                rules.setdefault(name, []).append(rule_token(rule))
                lows.append(low)
                highs.append(rule["below"])
    if not rules or not names or grade not in _DETAILS_GRADES:
        return None
    if not _bad_number(search.get("max_price")):
        highs.append(search.get("max_price") or 0)
    label = f"{_DETAILS_LABEL}{'|'.join(names)} {grade}"
    return {"key": "target:" + label, "kind": "target", "every": every, "rank": -1, "query": label,
            "watches": list(rules), "rules": rules, "grade": grade, "low": min(lows), "high": max(highs),
            "params": {"LH_BIN": "1", "_sop": "15", "_udlo": f"{min(lows):.2f}", "_udhi": f"{max(highs):.2f}",
                       "_names": "|".join(names), "_grade": grade,
                       "_words": search["words"] if isinstance(search.get("words"), str) else None}}


def task_token(t, name):
    """What a watch's first run of a fast search is remembered under (meta qdone): a group search by its words, a
    price search by its rule (a new or raised target's first look must not ping everything that is up already)."""
    if t["kind"] == "target":
        return "target:" + ",".join(t["rules"][name])
    return t["query"] if t["kind"] == "sweep" else t["key"]


def task_every(t):
    """A task's interval in force (API mode stretches it when today's calls run short, and in the quiet hours)."""
    return base_every(t) * API["pace"] * api_slowdown()


def sweep_window(t):
    """API mode: how many seconds back a sweep's date filter reaches, or None for a plain newest-first search.

    The API's "newly listed" order goes by the day an item was FIRST listed, so a relisted card sits far down,
    past the 200 results a search returns; its date filter goes by the current listing. Timed on 2026-12-24
    (121 new listings in 25 min): the dated search showed all of them, the plain one missed the 19 relisted
    ones and found nothing extra. Plain are only a process's first run of a sweep (which seeds a new sweep's
    backlog too) and one after a gap longer than the window covers."""
    st = SWEEP_STATE.get(t["key"])
    if not st:
        return None
    back = max(st["window"], 2 * task_every(t) + API_LAG)
    return back if time.monotonic() - st["ok_at"] <= back - API_LAG else None


def sweep_answered(t, back, total):
    """Remember a sweep's good run. A window holding more listings than one search returns shrinks, a quiet
    one grows back."""
    st = SWEEP_STATE.setdefault(t["key"], {"window": float(API_WINDOW)})
    st["ok_at"] = time.monotonic()
    if back and total > 0.9 * API_PAGE:
        st["window"] = 0.7 * back * API_PAGE / total
    elif back and total < 0.5 * API_PAGE:
        st["window"] = min(float(API_WINDOW), 1.5 * st["window"])


def task_due(t, now=None):
    last = TASK_CLOCK.get(t["key"])
    return last is None or (now if now is not None else time.monotonic()) - last >= task_every(t)


def scan_diagnosis(gate_rej, locs, curs):
    """One-line 'why did nothing match' summary: rejections per gate + where eBay says
    the items are + price currencies. Mostly-'region' rejections with foreign locations
    or currencies = eBay served this runner a non-US-buyer page (runner geo), while
    mostly-'title filters' = off-topic/degraded pages (soft-block) or a broken require."""
    def top(c, n=4):
        return ", ".join(f"{k} {v}" for k, v in c.most_common(n)) or "none"
    return (f"rejected by {top(gate_rej)}; item locations: {top(locs, 3)}; "
            f"currencies: {top(curs, 3)}")


# Passes a pending one-time baseline may be blocked by a failed query before it completes anyway.
BL_MAX_BLOCKED = 3

# Bump when the CODE that decides a match changes in a way that can newly match listings that are
# already up (grade buckets, title normalisation, the lot/sealed/played/language gates). It is part
# of every watch's rules signature, so each watch re-baselines silently (as after a config rules
# edit) instead of pinging old listings as new. Code changes used to slip past flt_sig entirely.
MATCHER_VERSION = "2026-12-24"

# After a gap this long without any listings from eBay (a block, a stopped monitor), whatever was
# posted meanwhile is a backlog, not news: ~150 pings a day x the length of the gap, all at once.
RESUME_GAP_HOURS = 24


def resume_mark(conn, now=None):
    """The end of the last period eBay answered in, once followed by a gap over RESUME_GAP_HOURS
    ('' if there never was one). Part of every watch's rules signature, so a new mark makes each
    watch record that backlog silently, exactly as after a rules edit: a listing posted minutes
    ago still pings, and so do up to 3 per watch that sit under a price target (new ones and
    known ones cut meanwhile alike)."""
    last = last_answer_at(conn)
    if last and (now or datetime.now(timezone.utc)) - last > timedelta(hours=RESUME_GAP_HOURS):
        mark = last.isoformat(timespec="seconds")
        if meta_get(conn, "resume_mark") != mark:
            meta_set(conn, "resume_mark", mark)
    return meta_get(conn, "resume_mark", "") or ""


# Bump when the asking/sold REFERENCE definition changes (v2: played copies excluded, pool
# limited to the alertable region): the next full scan re-baselines already-seen listings'
# below-flags silently, so a shifted reference can't ping a batch of old listings at once.
# (v3, 2026-12-24: slabs whose title gives no grade no longer count as raw copies, and each watch's
# API searches cover nearly all of its listings instead of about half.)
ASK_BASELINE_VERSION = "3"


def _sig_marks(sig):
    """The sig_marks inside a stored rules signature (see scan_once), {} if it has none."""
    try:
        return next((x for x in json.loads(sig) if isinstance(x, dict)), {})
    except (TypeError, ValueError):
        return {}


def block_notice(final=False):
    """(title, text) of the Discord notice about the open breaker. `final`: the last message about
    an outage that was already announced."""
    reason, detail = EBAY_BLOCK.get("reason"), EBAY_BLOCK.get("detail") or "no details given"
    repo = os.environ.get("GITHUB_REPOSITORY")
    guide = f"https://github.com/{repo}#official-ebay-api" if repo else 'README, "Official eBay API"'
    title = "⚠️ eBay monitor health"
    if reason == "keys":
        return title, (f"eBay rejected the API keys ({detail}), so no search can run and no alerts can fire. Check the "
                       "EBAY_CLIENT_ID and EBAY_CLIENT_SECRET secrets: they must be the Production App ID and Cert "
                       f"ID of an active keyset. Then start a run by hand and it tries again at once. Steps: {guide}")
    if reason == "denied":
        return title, (f"eBay accepted the API keys but refused the search ({detail}), so no alerts can fire. The "
                       "keyset may not be allowed to use the Browse API yet; eBay's developer support can say what "
                       f"it needs. The monitor tries again a few times a day. Steps: {guide}")
    if api_enabled():
        return title, (f"eBay's API failed {EBAY_BLOCK['fails']} searches in a row on every try, so no alerts can "
                       "fire. The monitor keeps checking and posts here once when it works again.")
    if final:
        since = EBAY_BLOCK["since"]
        return "⏸️ eBay monitor paused", (
            f"eBay has refused every search since {since:%b} {since.day}. That is its bot protection, not a fault in "
            "the monitor, and no alerts can fire until it ends. The daily reminder stops here: the monitor checks a "
            f"few times a day and posts once when eBay answers again.\n\nTo get alerts back sooner, add free eBay "
            f"API keys: {guide}")
    return title, (f"eBay is refusing the monitor's searches: {EBAY_BLOCK['fails']} in a row were refused on every try "
                   "(HTTP 403 or a bot-check page). That is eBay's bot protection, not a page-layout change, so no "
                   f"alerts can fire until it ends. The monitor checks every {BLOCK_PROBE_SECONDS // 60} min for "
                   f"{BLOCK_PARK_HOURS} h, then a few times a day, and posts here once when eBay answers again. The "
                   f"lasting fix is eBay's official API: {guide}")


def announce_block(conn, cfg, webhook):
    """Tell Discord, once, that eBay refuses every search. Nothing in the monitor can end that, so it
    isn't repeated daily like another DOWN (six weeks of @mentions said nothing new): the next message
    is the recovery. Said again only when the reason changes, e.g. from the website's bot protection
    to rejected API keys. An outage already announced as something else, or by code that still
    repeated it, gets one last silent message."""
    reason = EBAY_BLOCK.get("reason")
    if reason == "quota":
        _notify_quota(conn, webhook)
        return
    kind = search_source() + (f":{reason}" if reason else "")
    down = meta_get(conn, "health", "ok") == "down"
    if down and meta_get(conn, "block_notice") == kind:
        return
    now = datetime.now(timezone.utc)
    if down:
        loud = api_enabled()
    else:       # eBay answering one search and refusing the next must not @mention every time
        last = _parse_utc(meta_get(conn, "health_notice_at") or "")
        loud = reason is not None or not last or now - last >= timedelta(hours=HEALTH_REMIND_HOURS)
    title, msg = block_notice(final=down)
    print(f"HEALTH DOWN ({kind}{'' if loud else ', silent notice'}): {msg}", file=sys.stderr)
    if webhook and not webhook.startswith("PASTE_"):
        try:
            send_simple_discord(webhook, title, msg, 0xB71C1C if loud else 0x607D8B,
                                mention=cfg.get("notify_user") if loud else None, silent=not loud)
        except Exception as e:
            print(f"health alert error: {e}", file=sys.stderr)
            return                       # nothing recorded: the next pass says it
    if not down:
        meta_set(conn, "health", "down")
        meta_set(conn, "health_down_at", now.isoformat(timespec="seconds"))
    meta_set(conn, "health_notice_at", now.isoformat(timespec="seconds"))
    meta_set(conn, "block_notice", kind)


def _refresh_market(conn, watches, webhook, save=True):
    """Load the market prices if they are due (see market.py). seen.db gets no price of TCG Price Lookup's, only where
    the prices come from ("market_status"); if it refuses the key, one silent notice."""
    said = market.refresh(watches, load=lambda k: meta_get(conn, k),
                          save=lambda k, v: meta_set(conn, k, v) if save else None)
    if not said:
        return
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {said}")
    if not save:
        return
    meta_set(conn, "market_status", json.dumps({"source": market.STATE["source"], "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                                "cards": sum(1 for c in market.CARDS.values() if c)}))
    refused = "1" if market.STATE["refused"] else ""
    if refused and meta_get(conn, "market_refused") != "1" and webhook and not webhook.startswith("PASTE_"):
        try:
            send_simple_discord(webhook, "ℹ️ Market prices", "TCG Price Lookup refuses the monitor's key. Until it works again, "
                                "ungraded cards are compared with TCGplayer's price from tcgcsv.com, whatever their condition, and "
                                "graded cards with what other sellers ask.", 0xF39C12, silent=True)
        except Exception as e:
            print(f"market price notice error: {e}", file=sys.stderr)
            return
    if refused != (meta_get(conn, "market_refused") or ""):
        meta_set(conn, "market_refused", refused)


def scan_once(cfg, conn, dry_run=False, notify_existing=False, reseed=False, full_scan=True,
              tasks_only=False):
    # Prefer the env var (used by the cloud/GitHub Actions deploy so the webhook
    # stays out of the public repo); fall back to config.json for local runs.
    webhook = os.environ.get("DISCORD_WEBHOOK_URL") or cfg.get("discord_webhook_url", "")
    domain = cfg.get("ebay_domain", "www.ebay.com")
    global _MIN_REQUEST_INTERVAL
    _MIN_REQUEST_INTERVAL = float(cfg.get("min_request_interval_seconds", 2.0))
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # A price drop alerts when the price falls at least this % AND this many $
    # below the last-recorded price (per-watch overridable).
    cfg_drop_pct = float(cfg.get("price_drop_pct", 5))
    cfg_drop_min = float(cfg.get("price_drop_min", 1))
    # A listing is a "below market" deal when its price is at least this % below its market price (see
    # market.py), but NOT below `below_market_floor` x market (those are damaged/base/mislabeled junk).
    cfg_below_pct = float(cfg.get("below_market_pct", 5))
    cfg_below_floor = float(cfg.get("below_market_floor", 0.5))
    # From this % under its market price on, a ping @mentions the owner (0: never). Not under what others ask.
    cfg_deal_pct = float(cfg.get("mention_below_market_pct") or 0)
    # Asking-price fallback (for a card or grade without a market price). Asks skew high,
    # so we reference a low percentile of active listings and demand a wider gap
    # than we would against a market price before calling something a deal.
    cfg_ask_pct = float(cfg.get("ask_percentile", 25))
    cfg_ask_min = int(cfg.get("ask_min_listings", 8))
    cfg_below_ask_pct = float(cfg.get("below_ask_pct", 10))
    # Only alert for listings located in these regions (default US + Canada).
    cfg_regions = {canon_region(x) for x in cfg.get("allowed_regions", ["US", "CA"])}
    cfg_regions.discard(None)
    cfg_allow_unknown_region = bool(cfg.get("allow_unknown_region", False))
    prune_days = int(cfg.get("prune_days", 30))
    # What the rules signature carries besides the rules: a long gap, and where the listings come
    # from (the API's results aren't the website's). Either one changing is a silent re-baseline.
    sig_marks = {}
    if not dry_run:
        if resume_mark(conn):
            sig_marks["resume"] = resume_mark(conn)
        if api_enabled():
            sig_marks["source"] = "api"
    # One-time migration: every existing row was stored with below_alerted=0 back when
    # no price reference existed. The moment a reference becomes available, hundreds of
    # already-seen listings would cross "below" at once and flood Discord. On the first
    # such scan we baseline those flags silently instead of alerting.
    ask_baseline = ((not dry_run) and (not reseed)
                    and meta_get(conn, "ask_baseline_done") != ASK_BASELINE_VERSION)
    if ask_baseline:
        print(f"[{ts}] first scan with a price reference — baselining below-flags silently "
              "(no below-market alerts this pass).")
    # Same anti-flood guard for price-target @mentions: the first scan after any watch
    # gains `price_alerts` records the already-below listings silently instead of firing
    # an @mention for every listing already under target on the site.
    pa_baseline = ((not dry_run) and (not reseed)
                   and any(w.get("price_alerts") for w in cfg.get("watches", []))
                   and meta_get(conn, "pa_baseline_done") != "1")
    if pa_baseline:
        print(f"[{ts}] first scan with price_alerts — baselining price-target flags silently "
              "(no @mention alerts this pass).")
    # Same guard for the CGC 10 grade: it was added to the grade set after these watches
    # were already tracking others, so every CGC 10 listing already on the site would
    # otherwise fire a "new listing" alert at once. On the first scan after it's added,
    # seed existing CGC 10 matches silently; genuinely new CGC 10 listings alert normally.
    cgc10_baseline = ((not dry_run) and (not reseed)
                      and meta_get(conn, "cgc10_baseline_done") != "1")
    if cgc10_baseline:
        print(f"[{ts}] first scan tracking CGC 10 — seeding existing CGC 10 listings silently "
              "(no new-listing alerts for them this pass).")
    total_scraped = 0
    total_matched = 0
    total_alerts = 0        # new + drop + below pings this scan
    watch_errors = []       # watches whose processing raised this pass (skipped, reported)
    idle_watches = []       # watches that matched nothing this pass (their rows aren't pruned)
    pending_bl = []         # (meta key, value, usable) one-time per-watch baselines (see below)
    pass_qdone = {}         # watch -> queries credited by an earlier priority round of THIS pass
    # Watches that started this pass on their silent first run: they stay silent for the whole
    # pass. (The first run used to end at the first sweep that stored a row, so the band and
    # own-query runs right after it @mentioned listings that had sat under target for weeks.)
    pass_seeding = set()
    pass_backlog = Counter()   # under-target backlog pings per watch this pass (capped at 3)
    pass_resumed = set()       # watches that recorded a long gap's backlog this pass
    gate_rej = Counter()    # per-gate rejection counts (diagnostics)
    scan_locs = Counter()   # raw "Located in" values seen this pass
    scan_curs = Counter()   # price currencies seen this pass

    # Fetch every watch's active listings up front, in parallel (the scan's slow part
    # is HTTP, not compute). Processing below stays sequential in this thread.
    watches = cfg.get("watches", [])
    if full_scan or tasks_only:              # (a priority pass's cfg holds only some of the watches)
        _refresh_market(conn, watches, webhook, save=not dry_run)
    max_q = cfg.get("max_queries_per_watch")
    # Query-rotation counter (watches with "rotate_queries"). SEPARATE per tier: a shared
    # one would advance by (1 + #priority passes) between full scans and, for a 4-query
    # watch (3 tail queries), land on the SAME tail query every full scan forever.
    rot_key = "query_rot" if full_scan else "query_rot_prio"
    try:
        rot = int(meta_get(conn, rot_key) or 0)
    except ValueError:
        rot = 0
    with _PAGE_STATS_LOCK:
        _PAGE_STATS["pages"] = _PAGE_STATS["irrelevant"] = 0
    with _FETCH_STATS_LOCK:
        _FETCH_STATS.clear()
    workers = int(cfg.get("scan_workers", 1))
    # Sequential mode (the default): fetch ONE watch, alert on it, move on, so a new listing is
    # pinged seconds after its search returns instead of after every watch has been fetched (a
    # full pass takes minutes). Parallel workers keep the fetch-everything-first path.
    stream = workers <= 1
    fetched = {} if stream else fetch_all_watches(domain, watches, workers=workers,
                                                  max_queries=max_q, rot=rot,
                                                  include_auctions=cfg.get("include_auctions", False))
    # Price-target (priority) watches inside a FULL pass are scanned in rounds every
    # priority_interval_seconds while the pass runs (and only that way), so a long full pass
    # can't starve them. They rotate their queries on the priority counter.
    prio_every = float(cfg.get("priority_interval_seconds", 0) or 0) if (full_scan and stream) else 0.0
    prio_list = priority_watches(cfg) if prio_every > 0 else []
    prio_ids = {id(w) for w in prio_list}
    prio_index = {id(w): i for i, w in enumerate(watches)}
    try:
        prot = int(meta_get(conn, "query_rot_prio") or 0) if prio_list else 0
    except ValueError:
        prot = 0
    prio_rounds = 0
    last_round = PRIO_CLOCK["at"]
    # Fast tasks (grouped sweeps, price bands): interleaved with this pass's watches, or the
    # whole job of a tasks_only scan between passes. They need the per-watch path, so not in
    # parallel-fetch mode.
    # (Not in a priority-only pass: its cfg holds only some watches, so a sweep would run for
    # part of its group and then count as done for all of it.)
    tasks = scan_tasks(cfg) if (stream and not dry_run and not reseed and (full_scan or tasks_only)) else []
    by_name = {w.get("name"): (i, w) for i, w in enumerate(watches) if isinstance(w, dict)}
    task_runs = Counter()
    empty_sweeps = set()    # sweeps whose page was real but held no listing at all
    covers = {n: t for t in tasks if t["kind"] == "target" for n in t["watches"]}
    cover_own = {}          # what this pass's own searches found of what the target searches should see
    if covers:
        try:
            API["uncovered"] = set(json.loads(meta_get(conn, "target_uncovered") or "[]")) & set(covers)
        except (ValueError, TypeError):
            API["uncovered"] = set()
    set_api_pace(cfg, tasks)
    pass_latency = []       # seconds from eBay's listing time to our ping, per new-listing alert

    def _fetch(watch, wrot):
        try:
            return fetch_all(domain, watch, max_queries=watch_max_queries(watch, max_q),
                             rot=wrot if watch.get("rotate_queries") else None,
                             bin_only=not watch.get("allow_auctions", cfg.get("include_auctions", False)))
        except Exception as e:
            print(f"[{watch.get('name', '?')}] fetch error: {e}", file=sys.stderr)
            return []

    def _scan_watch(wi, watch, listings, wrot, task=None):
        """Alert/dedup pass for one watch -> (scraped, matched, alerts). Runs inside a
        per-watch try in the loop below, so one bad watch can't blind the rest + health.
        `wrot` is the query-rotation counter its listings were fetched with. `task` = the
        sweep / price band (scan_tasks) the listings came from: they alert like any others,
        but never complete a one-time baseline, and below-asking uses the reference this
        watch's own last pass stored (a sweep/band pool is not its comparable set)."""
        name = watch["name"]
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")   # this watch's time (a pass spans minutes)
        wanted = set(g.lower() for g in watch.get("grades", []))
        # normalise "bgs9.5" vs "bgs 9.5"
        wanted = {g.replace(" ", "") for g in wanted}

        # The one-time ask re-baseline is tracked PER WATCH: a persistently erroring watch
        # holds the global flag open, and must not keep silencing every other watch's
        # below-market crossings for as long as its error lasts.
        ask_key = f"ask_bl:{name}"
        ask_bl = ask_baseline and meta_get(conn, ask_key) != ASK_BASELINE_VERSION
        # Same per-watch tracking for the price-target and CGC 10 one-time baselines.
        pa_bl = pa_baseline and meta_get(conn, f"pa_bl:{name}") != "1"
        cgc_bl = cgc10_baseline and meta_get(conn, f"cgc10_bl:{name}") != "1"

        # Pruned rows of listings that resurfaced come back with their price/flags intact.
        if not dry_run and listings:
            restore_gone(conn, name, {l["item_id"] for l in listings})
        # Load this watch's seen items in ONE query (also serves as the dedup set).
        # seen_prices = {item_id: (price, price_str, below_alerted)}; pa_flags kept as a
        # parallel {item_id: price_alerted} dict (separate shape drives the price-target
        # @mention dedup: ping once per crossing below target, not every scan while under it).
        _rows = conn.execute(
            "SELECT item_id, price, price_str, below_alerted, price_alerted, grade, last_price FROM seen WHERE watch=?",
            (name,)).fetchall()
        seen_prices = {r[0]: (r[1], r[2], r[3]) for r in _rows}
        pa_flags = {r[0]: (r[4] or 0) for r in _rows}
        by_photo_before = {r[0]: {"watch": name, "grade": r[1], "sure": bool(r[2]), "why": r[3]} for r in conn.execute(
            "SELECT item_id, grade, sure, why FROM photos WHERE watch=?", (name,))}
        price_alerts = parse_price_alerts(watch)
        # Price targets added/changed since this watch's last scan: re-baseline its
        # already-seen flags from the STORED prices, so an edit can't @mention every
        # listing already sitting under the new target (only true crossings ping).
        pa_key = f"pa_sig:{name}"
        pa_sig = price_alert_sig(price_alerts)
        seen_grade = {r[0]: r[5] for r in _rows}   # stored bucket (kept current below)
        seen_last = {r[0]: r[6] for r in _rows}    # last OBSERVED price
        if not dry_run and meta_get(conn, pa_key) != pa_sig:
            # Re-baseline from the last OBSERVED price, not the drop reference
            # (`price` ignores rises and sub-price_drop_pct cuts, so it can sit above a listing
            # that has long been under the new target).
            _sync = [(1 if price_alert_hit(price_alerts, r[5], r[6] if r[6] is not None else r[1]) else 0,
                      name, r[0]) for r in _rows if r[1] is not None]
            conn.executemany("UPDATE seen SET price_alerted=? WHERE watch=? AND item_id=?", _sync)
            pa_flags.update({iid: f for (f, _n, iid) in _sync})
            # tombstoned rows too, so one that resurfaces carries the new target's flag
            conn.executemany("UPDATE gone SET price_alerted=? WHERE watch=? AND item_id=?", [
                (1 if price_alert_hit(price_alerts, g, pr) else 0, name, iid)
                for iid, pr, g in conn.execute("SELECT item_id, price, grade FROM gone WHERE watch=?",
                                               (name,)).fetchall() if pr is not None])
            meta_set(conn, pa_key, pa_sig)   # commits

        # Seed silently (mark matches seen, no alerts) on a watch's first run, or
        # whenever --reseed is used (e.g. after broadening filters, to avoid a flood
        # of alerts for listings that were already up but newly match). "First run" is
        # a per-watch flag, NOT "no seen rows": a rare card with no live listings (or all
        # rows pruned after a quiet month) must still alert its first real listing. For a group,
        # price or target search it is over once that search has run for the watch, found or not: a
        # card added in mid-day waits up to 5 hours for its first full pass, and its first new
        # listing in that time is news.
        seed_key = f"seeded:{name}"
        _qd_raw = meta_get(conn, f"qdone:{name}")
        ran_before = task is not None and task_token(task, name) in json.loads(_qd_raw or "[]")
        seeded_before = ((bool(seen_prices) or meta_get(conn, seed_key) == "1" or ran_before)
                         and name not in pass_seeding)
        seeding = reseed or (not seeded_before and not notify_existing and not dry_run)
        if seeding and not reseed:
            pass_seeding.add(name)
        # Per-query silent baseline: a query this watch has never run (a rotated-in tail
        # query, or a newly added/edited phrasing) surfaces OLD listings the watch never
        # saw. Listings found ONLY by such fresh queries are seeded silently, not alerted.
        _wq = watch_queries(watch)
        rotating = bool(watch.get("rotate_queries"))
        wmax_q = watch_max_queries(watch, max_q)
        if task is None:
            _window = query_window(_wq, wmax_q, wrot if rotating else None)
        else:   # a sweep is one more "query" of the watch (its first run seeds); so is each price
            # band, keyed by its rule ("band:<watch>:<grade>:<target>"): a new, raised or added
            # target's band would otherwise @mention every never-seen listing already under it.
            _window = [task_token(task, name)]
        if _qd_raw:
            q_done = set(json.loads(_qd_raw))
        elif seeded_before:   # migration: an existing watch already ran the legacy window
            q_done = set(_wq[:int(wmax_q)] if wmax_q else _wq)
        else:                 # brand-new watch: only what its seeding pass actually runs
            q_done = set()
        q_done |= pass_qdone.get(name, set())   # credits from earlier rounds of this pass
        fresh_q = set(_window) - q_done
        # --notify-existing on a watch's first run means "alert what's already up", so
        # don't seed its (necessarily fresh) queries' results silently.
        seed_q = set() if (notify_existing and not seeded_before) else fresh_q
        matched_q = set()     # queries that produced a matched listing this pass
        cover = covers.get(name) if task is None or task["kind"] == "target" else None
        in_cover = set()      # its listings of the target's grade, in the target search's price window
        matched = new_count = drop_count = below_count = pa_count = 0

        def _log_ping(kind, lst, grade):
            la = lst.get("listed_at") if isinstance(lst.get("listed_at"), datetime) else None
            now_ = datetime.now(timezone.utc)
            conn.execute("INSERT INTO pings (ts, watch, item_id, kind, grade, price, listed_at, latency_s, via) "
                         "VALUES (?,?,?,?,?,?,?,?,?)",
                         (now_.isoformat(timespec="seconds"), name, lst["item_id"], kind, grade, lst.get("price_low"),
                          la.isoformat() if la else None, (now_ - la).total_seconds() if la else None,
                          task["kind"] if task else "own"))

        def _target_rule(grade, price, unsure):
            """The price target this listing hits. If only eBay's catalogue number says which card it is, or only the
            item details say which grade, it counts from 40% of the target up (like the price bands): far below that,
            another card under the wrong number or title is likelier."""
            rule = price_alert_hit(price_alerts, grade, price)
            return None if (rule and unsure and price < 0.4 * rule["below"]) else rule

        def _photo_line(lst, grade):
            """What the photo of a listing about to be pinged shows (photo_notes; the answer itself is kept in "_shown");
            one recognised by its photo was looked at."""
            card, lst["_shown"] = photo_cards([watch]), lst.get("_photo")
            if not PHOTO["check"] or not card or not lst.get("image") or lst.get("_photo"):
                return None, False
            ans = lst["_shown"] = PHOTO["check"].now(lst["image"], card, lst.get("slab"), PHOTO_WAIT)
            PHOTO["stats"]["before a ping" + (f": {ans['error']}" if ans.get("error") else "")] += 1
            return photo_notes(ans, grade)

        def _check(lst, grade, grade_from, rule=None):
            """Right before an @mention: compare the listing with eBay's item details (one call) and its photo, take over
            the price and condition the details give and add the certificate number or a warning. `rule`: the price
            target it hits. False (no ping, and nothing recorded): that price isn't under the target, or the title gives
            no grade and the details, read again, no longer give this one."""
            if rule and time.monotonic() < TARGET_HOLD.get(lst["item_id"], 0.0):
                return False
            found = lst.pop("_details", None) or api_details(lst)
            if found and grade == "ungraded":
                lst["_condition"] = market.seller_condition(found.get("condition"))
            if rule and found and grade_from == "details" and found["grade"] and found["grade"] != grade:
                save_details(conn, lst["item_id"], found)
                return False
            own, searched = (found or {}).get("price"), lst["price_str"]
            if own is not None and lst["price_low"] is not None and abs(own - lst["price_low"]) >= 0.005:
                if rule and not under_target(rule, own):
                    print(f"[{ts}] [{name}] {searched} in the search, but {_fmt_price(own)} on the listing itself: "
                          f"no @mention. {lst['url']}")
                    TARGET_HOLD[lst["item_id"]] = time.monotonic() + API_TARGET_HOLD
                    return False
                if abs(own - lst["price_low"]) >= 0.01 * own:          # (less: another exchange rate)
                    lst["_notes"] = lst.get("_notes", []) + [f"ℹ️ eBay's search still shows {searched}"]
                lst["price_low"], lst["price_str"] = own, _fmt_price(own)
            cat = watch.get("catalog")
            number = cat.get("number") if isinstance(cat, dict) else None
            lines, doubt = details_notes(found, grade, grade_from in ("title", "photo"), number, "The title says" if grade_from == "title"
                                         else "The label in the photo says") if api_enabled() else ([], False)
            line, odd = _photo_line(lst, grade)
            lines, doubt = lines + ([line] if line else []), doubt or odd
            lst["_notes"], lst["_unsure"], lst["_odd"] = lst.get("_notes", []) + lines, lst.get("_unsure") or doubt, odd
            lst["_gone"] = bool(found and found["gone"])
            return True
        lang_pref = watch.get("language", "english")
        require = watch.get("require", [])
        exclude = watch.get("exclude", [])
        match_any = watch.get("match_any")
        allow_lots = watch.get("allow_lots", False)
        allow_auctions = watch.get("allow_auctions", cfg.get("include_auctions", False))
        # Sealed-product watch (e.g. a boxed anniversary SET): the box itself carries no
        # single-card number, so a title bearing one (OP13-120, ST01-012, …) is a single
        # pulled from the set, not the sealed product — reject those. Uses the dash-code
        # form only (One Piece style); the Pokemon "232/091" slash form is skipped because
        # it false-matches shipping dates like "8/10". The is_lot/is_bulk_or_sealed gates
        # stay active (they reject lots/bundles/playsets while the plain "Set" passes).
        sealed_product = bool(watch.get("sealed_product"))
        exclude_played = bool(watch.get("exclude_played", cfg.get("exclude_played", True)))
        drop_pct = float(watch.get("price_drop_pct", cfg_drop_pct))
        drop_min = float(watch.get("price_drop_min", cfg_drop_min))
        if "allowed_regions" in watch:
            regions = {canon_region(x) for x in watch["allowed_regions"]}
            regions.discard(None)
        else:
            regions = cfg_regions
        allow_unknown_region = bool(watch.get("allow_unknown_region", cfg_allow_unknown_region))
        # Import-only cards (Japanese/Chinese exclusives) are mostly sold by overseas
        # sellers, so a US/CA region gate would hide nearly every listing. `all_regions`
        # bypasses the region filter entirely for such a watch (canon_region only knows
        # US/CA/OTHER, so there's no cleaner "worldwide" allow-list to express).
        all_regions = bool(watch.get("all_regions", cfg.get("all_regions", False)))
        # Matching rules changed since this watch's last scan (require/match_any/exclude/
        # grades/price window, and the EFFECTIVE region/auction settings, top-level
        # defaults included): listings that NEWLY match were already up, so seed them
        # silently this pass instead of alerting a backlog (what --reseed did, per watch).
        flt_key = f"flt_sig:{name}"
        flt_sig = json.dumps([watch.get(k) for k in (
            "require", "match_any", "exclude", "grades", "language", "min_price", "max_price",
            "sealed_product", "allow_lots")] + [bool(allow_auctions), sorted(regions),
                                                allow_unknown_region, all_regions,
                                                None if all_regions else SEARCH_PREFLOC,
                                                # Buy-It-Now-only searches return other listings
                                                "bin" if not allow_auctions else "all"]
            # opting played copies back in makes old ones match: re-baseline (absent = default)
            + ([] if exclude_played else ["keep_played"])
            # ...and so does a matcher CODE change (MATCHER_VERSION)
            + [MATCHER_VERSION]
            # (a string: _sig_marks takes a signature's first object for the marks)
            + (["catalog " + json.dumps(watch["catalog"], sort_keys=True, default=str)] if watch.get("catalog") else [])
            + (["min_price_named " + json.dumps(watch["min_price_named"], sort_keys=True, default=str)]
               if watch.get("min_price_named") else [])
            + ([sig_marks] if sig_marks else []),
            sort_keys=True, default=str)
        _flt_prev = meta_get(conn, flt_key)
        filters_changed = _flt_prev is not None and _flt_prev != flt_sig
        # The sig_marks differ: this watch resumes after a long gap / through the API.
        resumed = filters_changed and _sig_marks(_flt_prev) != sig_marks
        if resumed and listings:
            pass_resumed.add(name)
        # A one-time re-baseline (rules edit / ask-ref version / CGC) is only complete once
        # EVERY query has run under it, and one pass sees only its window (rotation) minus failed
        # queries. Re-open the per-query baseline: each query's next real run seeds its own backlog.
        if not dry_run and (filters_changed or ask_bl or cgc_bl):
            q_done = set(pass_qdone.get(name, ()))
            fresh_q = set(_window) - q_done
            seed_q = set() if (notify_existing and not seeded_before) else fresh_q
            _qd_raw = _qd_raw or "[]"           # don't let the migration snapshot below undo the reset
        below_pct = float(watch.get("below_market_pct", cfg_below_pct))
        below_floor = float(watch.get("below_market_floor", cfg_below_floor))
        below_ask_pct = float(watch.get("below_ask_pct", cfg_below_ask_pct))
        deal_pct = float(watch.get("mention_below_market_pct", cfg_deal_pct) or 0)
        # What a listing's price is compared with (see _reference below). The website's sold prices are
        # gated by an eBay sign-in; what the listings this scan already pulled ASK is the last resort and
        # is labelled as such everywhere (alerts say "below asking", not "below market").
        market_prices = get_market_prices(conn, domain, watch, wanted, allow_write=not dry_run,
                                          allow_fetch=full_scan and task is None and not api_enabled())
        # The asking reference's comparable set = listings that could themselves alert:
        # eBay appends an international-sellers block after the LH_PrefLoc US results, and
        # those item-only asks (region-gated out below) dragged the p25 down or fabricated
        # it. A rotating watch also pins it to its fixed queries so the reference doesn't
        # jump every scan as the tail query changes (below_alerted is sticky).
        _pin = set(_wq[:max(1, int(wmax_q) - 1)]) if (rotating and wmax_q and len(_wq) > int(wmax_q)) else None
        ref_pool = [x for x in listings
                    if (all_regions or passes_region(x.get("location"), regions, allow_unknown_region))
                    and (_pin is None or not x.get("_q") or (x["_q"] & _pin))]
        def _stored_ask_ref():
            try:
                return {g: float(v) for g, v in json.loads(meta_get(conn, f"ask_ref:{name}") or "{}").items()
                        if v is not None}
            except (ValueError, TypeError, AttributeError):
                return {}
        if task is None:
            # (Slabs with no grade in the title are looked up here already: left out of a first pass, they
            # shifted the reference in the second one and old listings pinged as "below asking".)
            def _asks(pool, enough):
                return active_asking_reference(pool, watch, wanted, pct=cfg_ask_pct, min_listings=enough,
                                               grade_of=lambda x: listing_grade(x, conn, save=not dry_run)[0])
            # A card printed as 1st Edition and as Unlimited has two of everything ("1st ungraded"). Under "~ungraded":
            # what only a few listings ask, no reference, but enough to tell a wrong market price from a right one.
            asking_ref = {}
            for pre in ("", "1st ")[:1 + market.two_printings(watch)]:
                pool = ref_pool if not market.two_printings(watch) else [
                    x for x in ref_pool if market.first_edition(watch, x["title"]) == bool(pre)]
                asking_ref.update({pre + g: v for g, v in _asks(pool, cfg_ask_min).items()})
                if watch.get("market"):
                    asking_ref.update({"~" + pre + g: v for g, v in _asks(pool, 3).items() if pre + g not in asking_ref})
            # The reference comes from the pinned queries (the whole window for a fixed watch). When
            # one of them failed this pass (a 403 that outlasted every retry, ~5% of searches) the
            # pool was partial or empty, and storing that wiped the reference this watch's sweeps
            # and bands use until the next pass: a deal a sweep found meanwhile got a plain "new"
            # ping, then a second "below market" ping minutes later (2026-11-07: Oshawott $62 vs
            # $75, 2 min apart; 25 such pairs in 3 weeks). Keep the last good reference instead.
            _ref_q = _pin if _pin is not None else set(_window)
            if _ref_q and _ref_q <= set(getattr(listings, "q_ok", ()) or ()):
                _ar = json.dumps(asking_ref, sort_keys=True)
                if not dry_run and meta_get(conn, f"ask_ref:{name}") != _ar:
                    meta_set(conn, f"ask_ref:{name}", _ar)   # for this watch's sweeps / price bands
            else:
                asking_ref = _stored_ask_ref() or asking_ref
        else:
            asking_ref = _stored_ask_ref()
        # Per-watch manual override: pin the reference for a grade to a fixed value (e.g. {"ungraded": 75}).
        # Takes precedence over everything else; shown as "Reference (set)".
        by_hand = {}
        for g, val in (watch.get("reference_override") or {}).items():
            gk = g.lower().replace(" ", "")
            if val is None or gk not in wanted:
                continue
            try:
                by_hand[gk] = float(val)             # tolerate a config typo ("$75", "n/a")
            except (TypeError, ValueError):          # rather than wedge this + all later watches
                print(f"[{ts}] [{name}] bad reference_override {g!r}={val!r} — ignored.", file=sys.stderr)

        def _reference(lst, grade):
            """What this listing's price is compared with (a market.Quote), or None. Best first: a price set by hand, the
            market price (TCGplayer's for ungraded copies, eBay's recent sales for graded ones: market.py), the
            website's sold prices, what other sellers ask. All of it in USD: any other price is compared with nothing."""
            lst["_claim"] = False
            if lst.get("currency") not in (None, "USD"):
                return None
            if grade in by_hand:
                return market.Quote(by_hand[grade], "manual", "", True)
            condition = market.worse(market.title_condition(lst["title"]), lst.get("_condition"))
            found = market.quote(watch, lst["title"], grade, condition, asking_ref, lst["price_low"])
            # A "1st Edition" for no more than a near mint Unlimited copy is one: none of the four seen had the stamp (2026-12-30).
            if found and grade == "ungraded" and lst["price_low"] is not None and market.first_edition(watch, lst["title"]):
                plain = market.quote(watch, "", grade, market.CONDITIONS[0], asking_ref)
                if plain and lst["price_low"] <= plain.price:
                    lst["_claim"], found = True, market.quote(watch, "", grade, condition, asking_ref, lst["price_low"])
            if found or market_prices.get(grade) is not None:
                return found or market.Quote(market_prices[grade], "sold", "", True)
            ask = asking_ref.get(("1st " if market.first_edition(watch, lst["title"]) else "") + grade)
            return market.Quote(ask, "ask", "", True) if ask is not None else None

        def _under(ref, price):
            """Is this far enough below the reference to say so? What others ask needs a wider gap than a market price."""
            pct = below_pct if ref.kind in ("tcgplayer", "sold") else below_ask_pct
            return ref.price * below_floor <= price < ref.price * (1 - pct / 100)

        def _unread(lst, grade):
            """An ungraded copy whose condition only eBay's item details can tell, and they weren't read yet?"""
            return bool(grade == "ungraded" and watch.get("market") and grade not in by_hand and api_enabled()
                        and "_condition" not in lst and not market.title_condition(lst["title"]))

        def _compare(lst, grade, ask=False):
            """-> (reference or None, is it a deal?). `ask`, right before a ping: the condition of an ungraded copy whose
            title doesn't give it is read from eBay's item details (one call). Not known, or worse than the copies the
            price is for: no deal, however low it is."""
            if ask and _unread(lst, grade):
                found = lst["_details"] = lst.get("_details") or api_details(lst)
                if found:
                    lst["_condition"] = market.seller_condition(found.get("condition"))
            ref = _reference(lst, grade)
            lst["_ref_note"] = ref.note if ref else ""
            price = lst["price_low"]
            # (The API prices a listing with several options at whichever one fits the search, so the same listing
            # "costs" $2 in one search and $6 in the next: no basis for a deal. Nor is a played copy one.)
            fair = bool(ref and ref.fair and price is not None and MULTI_OPTION not in (lst["price_str"] or "")
                        and not (grade == "ungraded" and is_played(lst["title"])))
            lst["_deal"] = fair and _far_under(ref, price) and not is_auction(lst)
            return ref, fair and _under(ref, price)

        def _far_under(ref, price):
            """Is it far enough under a market price to @mention the owner? In whole percent, as the ping shows it."""
            return bool(deal_pct > 0 and ref and ref.kind != "ask" and price is not None
                        and round((price - ref.price) / ref.price * 100) <= -deal_pct)

        def _ready(lst, grade, grade_from, new=False):
            """Right before a ping without a price target -> (reference or None, is it a deal?, whom to @mention or None).
            A copy that far under its market price @mentions the owner, unless eBay's item details or the photo say it is
            something else. What rests on eBay's own data only (which card, which grade), and any price under half of
            market, which is more often another card than a steal, needs a photo in which the card's number (on a slab:
            the grade, too) can be read."""
            ref, below = _compare(lst, grade, ask=True)
            if lst["_deal"]:
                _check(lst, grade, grade_from)
                ref, below = _compare(lst, grade)          # (its price and condition are now its details')
            elif new:
                line, odd = _photo_line(lst, grade)
                lst["_notes"] += [line] if odd else []
            if lst["_claim"]:
                lst["_notes"].append("🔎 The title says 1st Edition, the price doesn't (compared with an Unlimited copy): look for the stamp")
            if not lst["_deal"]:
                return ref, below, None
            shown = lst.get("_shown") or {}
            read = bool(shown.get("sure")) and (grade == "ungraded" or shown.get("grade") == grade)
            day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
            no = ("it is probably gone" if lst["_gone"] else
                  "its title reads like a gold or fan-made copy" if grade == "ungraded" and _COPY_RE.search(lst["title"]) else
                  "the photo seems to show something else" if lst["_odd"] else
                  "the photo doesn't confirm it" if not read and (lst["_unsure"] or lst["price_low"] < ref.price * below_floor) else
                  f"already {DEAL_CAP} for this card in 24 hours" if conn.execute(
                      "SELECT COUNT(*) FROM pings WHERE watch=? AND kind LIKE 'deal%' AND ts>=?", (name, day_ago)).fetchone()[0] >= DEAL_CAP
                  else "")
            if no:
                lst["_notes"].append(f"ℹ️ No @mention: {no}")
            elif grade == "ungraded" and market.first_edition(watch, lst["title"]) and not lst["_claim"]:
                lst["_notes"].append("🔎 The title says 1st Edition: look for the stamp on the card")
            return ref, below, None if no else cfg.get("notify_user") or None
        to_seed = []          # brand-new items to bulk-insert
        price_updates = []    # (price, price_str, item_id) baselines / post-drop
        refresh_ids = []      # seen items observed this scan (refresh last_seen)
        now_iso = datetime.now(timezone.utc).isoformat()
        today = now_iso[:10]

        for lst in listings:
            # Diagnostics for a "scraped but 0 matched" scan: which gate rejects what,
            # and where eBay says the items are (a non-US runner gets a local-buyer page).
            scan_locs[(lst.get("location") or "(none)")[:30]] += 1
            scan_curs[lst.get("currency") or "(none)"] += 1
            if (is_lot(lst["title"]) or is_bulk_or_sealed(lst["title"])) and not allow_lots:
                gate_rej["lot/sealed"] += 1
                continue
            if sealed_product and _CARDNUM_RE.search(lst["title"]):
                gate_rej["single-in-sealed"] += 1
                continue  # a single-card number -> a single from the set, not the sealed box
            if is_auction(lst) and not allow_auctions:
                gate_rej["auction"] += 1
                continue
            if not all_regions and not passes_region(lst.get("location"), regions, allow_unknown_region):
                gate_rej["region:" + (canon_region(lst.get("location")) or "unknown")] += 1
                continue
            by_number, photo = False, None
            seen_in_photo = (lst["_photo"] if (lst.get("_photo") or {}).get("watch") == name else by_photo_before.get(lst["item_id"]))
            other = names_other_card(lst["title"], watch)
            named = not other and matches_filters(lst["title"], require, exclude, match_any)
            if not named:
                by_number = not other and catalog_match(lst, watch)
                if not by_number:
                    photo = seen_in_photo
                    if not photo or name not in photo_candidates(lst, [watch]):
                        gate_rej["another card's number" if other else "title filters"] += 1
                        continue
            elif seen_in_photo and price_ok(lst["price_low"], watch) and not price_ok(lst["price_low"], watch, lst):
                photo = seen_in_photo                 # it shows the dear printing, whatever the title leaves open (price_floor)
            fits = price_ok(lst["price_low"], watch, None if photo else lst)
            # Its photo has nothing to add (see _ask_photo), unless the price is that of the dear printing only.
            lst["_known"] = lst.get("_known") or fits or not price_ok(lst["price_low"], watch)
            # A slab whose title gives no grade: item details are only read for one that passes the other gates.
            ask = passes_language(lst["title"], lang_pref) and fits
            grade, grade_from = ((photo["grade"], "photo") if photo and photo.get("grade")
                                 else listing_grade(lst, conn, ask=ask, save=not dry_run))
            if grade is None:
                if ask:
                    gate_rej["grade not known yet"] += 1
                    continue                          # not recorded: the next pass asks again
                grade, grade_from = classify_grade(lst["title"]), "title"
            if grade not in wanted:
                gate_rej["grade"] += 1
                continue
            # Raw only: on a slab, condition words describe the case, not the graded card.
            if exclude_played and grade == "ungraded" and is_played(lst["title"]):
                gate_rej["played/damaged"] += 1
                continue
            if not passes_language(lst["title"], lang_pref):
                gate_rej["language"] += 1
                continue
            if not fits:
                # A listing already stored at an in-window price is a known-good copy of
                # the card: let a markdown to >= half the floor through as a price drop.
                lo = price_floor(watch, None if photo else lst)
                prev = seen_prices.get(lst["item_id"], (None,))[0]
                p = lst["price_low"]
                if not (lo is not None and prev is not None and prev >= lo
                        and p is not None and 0.5 * lo <= p < lo):
                    gate_rej["price window"] += 1
                    continue
            if task is not None and task["kind"] in ("band", "alike") and grade != (task["rule"].get("grade") or grade):
                gate_rej["grade"] += 1
                continue          # its title gives no grade, and its details another one than the target's
            lst["_notes"] = (["📇 The title doesn't give the card's number: matched by eBay's catalogue number"]
                             if by_number else []) + (["🔎 The title doesn't give the grade: this is what eBay's "
                                                       "item details say"] if grade_from == "details" else [])
            lst["_unsure"] = by_number or grade_from == "details" or bool(photo and not photo["sure"])
            lst["_odd"] = lst["_gone"] = False         # (a group search hands the same listing to several watches)
            if photo:
                lst["_notes"].insert(0, "📷 The title doesn't " + ("say which printing this is" if named else "name this card")
                                     + ": recognised by its photo" + (
                    f" ({photo['why']})" if photo["sure"] else ". **The small print isn't readable there: check it**"))
            matched += 1
            if cover and grade == cover["grade"] and cover["low"] <= (lst["price_low"] or 0) <= cover["high"]:
                in_cover.add(lst["item_id"])
            matched_q.update(lst.get("_q") or ())

            item_id = lst["item_id"]
            cur = lst["price_low"]
            cur_str = lst["price_str"]
            # (An API listing with several options costs what the one that fits the search does: no basis for a drop.)
            options = MULTI_OPTION in (cur_str or "")
            ref, below = _compare(lst, grade)
            # Price targets are absolute USD thresholds, but price_low is in the
            # listing's own currency. Only compare USD (or currency-unknown, treated as
            # USD like below-market) listings, so a £2,000 / ¥2,000 listing can't
            # false-trigger a "below $2,700" @mention. price_alert_hit(None) -> no hit.
            pa_cur = cur if (lst.get("currency") in (None, "USD") and not is_price_range(cur_str)) else None

            # ---- already-seen listing: watch for a price drop / below-market ----
            if item_id in seen_prices:
                ref_price, ref_str, ref_below = seen_prices[item_id]
                if dry_run:
                    if (ref_price is not None and cur is not None and not options
                            and cur <= ref_price * (1 - drop_pct / 100)
                            and (ref_price - cur) >= drop_min):
                        pct = round((ref_price - cur) / ref_price * 100)
                        print(f"[DRY][DROP] [{name}] {ref_str or _fmt_price(ref_price)} -> {cur_str} ({pct}%)  {lst['url']}")
                    if below and not ref_below:
                        print(f"[DRY][BELOW] [{name}] {cur_str}  {lst['url']}")
                    _par = price_alert_hit(price_alerts, grade, pa_cur)
                    if _par and not pa_flags.get(item_id, 0):
                        print(f"[DRY][TARGET] [{name}] {cur_str} < {_fmt_price(_par['below'])}  {lst['url']}")
                    continue
                refresh_ids.append(item_id)   # observed today -> keep alive from pruning
                # An old listing whose real grade is only read now because the rules changed is recorded like
                # any other backlog. (Known "raw" copies are PSA 9s and 10s since item details are read.)
                regraded = filters_changed and seen_grade.get(item_id) not in (None, grade)
                if seen_grade.get(item_id) != grade:   # keep the stored bucket current (title edits)
                    conn.execute("UPDATE seen SET grade=? WHERE watch=? AND item_id=?", (grade, name, item_id))
                    seen_grade[item_id] = grade
                if cur is not None and seen_last.get(item_id) != cur:   # last observed price
                    conn.execute("UPDATE seen SET last_price=? WHERE watch=? AND item_id=?", (cur, name, item_id))
                    seen_last[item_id] = cur
                if ref_price is None or seeding:
                    # baseline the price (migration / reseed) — never alert. Preserve a
                    # prior below-market flag (sticky): a jittery/absent reference this
                    # pass must not clear it and re-fire a below-market ping later.
                    if cur is not None:
                        nb = 1 if (below or ref_below) else 0
                        price_updates.append((cur, cur_str, nb, item_id))
                        seen_prices[item_id] = (cur, cur_str, nb)
                    continue
                if cur is None:
                    continue
                # (0) price target crossed? An absolute per-grade threshold with an
                # @mention (e.g. "PSA 10 below $2,700"). A crossing is the HEADLINE alert
                # for this listing this pass: we send the 🔔 ping, baseline the stored
                # price + below flag (so the same reprice can't also fire a redundant 📉
                # drop / 🔥 below-market message now or next scan), then continue. The flag
                # re-arms only when the price later rises back above target — safe to clear
                # because the threshold is fixed (unlike the jittery below-market ref).
                pa_rule = _target_rule(grade, pa_cur, lst["_unsure"])
                prior_pa = pa_flags.get(item_id, 0)
                # A sighting priced in another currency can't be compared (pa_cur None): keep the
                # flag as it was. Clearing it re-armed the target, so the next USD sighting of the
                # same, unchanged price @mentioned again.
                new_pa = (1 if pa_rule else 0) if pa_cur is not None else prior_pa
                pa_cross = bool(pa_rule and not prior_pa and not pa_bl and not regraded)
                if pa_cross and resumed and pass_backlog[name] >= 3:
                    pa_cross = False       # cut during a long gap, past the cap: just record it (below)
                if pa_cross and not _check(lst, grade, grade_from, pa_rule):
                    continue               # its details give another grade or price: the next pass takes it up
                if pa_cross:
                    ref, below = _compare(lst, grade)      # (its price and condition are now its details')
                    thr = pa_rule["below"]
                    sent_ok = True
                    if not webhook or webhook.startswith("PASTE_"):
                        print(f"[{ts}] [{name}] PRICE TARGET {cur_str} < {_fmt_price(thr)} "
                              f"{lst['url']} (no webhook)")
                    else:
                        try:
                            send_discord(webhook, name, lst, grade, event="price_alert",
                                         old_price_str=ref_str if (ref_price and cur < ref_price) else None,
                                         market_price=ref and ref.price, market_kind=ref.kind if ref else "sold", is_deal=below,
                                         mention=pa_rule.get("mention"), alert_threshold=thr)
                        except Exception as e:
                            print(f"[{ts}] [{name}] discord error: {e}", file=sys.stderr)
                            sent_ok = False
                        else:
                            print(f"[{ts}] [{name}] price target: {cur_str} < {_fmt_price(thr)} {lst['url']}")
                            pa_count += 1
                            pass_backlog[name] += resumed
                            _log_ping("target_cut", lst, grade)
                    if not sent_ok:
                        continue   # retry next pass; persist nothing
                    nb = 1 if (below or ref_below) else 0
                    conn.execute("UPDATE seen SET price=?, price_str=?, last_seen=?, below_alerted=?, "
                                 "price_alerted=1 WHERE watch=? AND item_id=?",
                                 (cur, cur_str, today, nb, name, item_id))
                    conn.commit()
                    seen_prices[item_id] = (cur, cur_str, nb)
                    pa_flags[item_id] = 1
                    time.sleep(0.25)
                    continue
                # Not a crossing: keep the flag in sync so it re-arms once the price rises
                # back above target (and silently records state on the pa_baseline pass) —
                # 3% above it, so a converted (CAD) price drifting with the exchange rate
                # around the target can't re-fire the @mention.
                if prior_pa and not new_pa and pa_cur is not None and price_alert_hit(
                        price_alerts, grade, pa_cur / 1.03):
                    new_pa = 1
                if new_pa != prior_pa:
                    conn.execute("UPDATE seen SET price_alerted=? WHERE watch=? AND item_id=?",
                                 (new_pa, name, item_id))
                    conn.commit()
                    pa_flags[item_id] = new_pa
                # A price band sees the cheapest listings in no particular order: it may only
                # raise the price-target alert above (drops / below-asking are the watch's own).
                if task is not None and task["kind"] in ("band", "alike"):
                    continue
                # First sighting through a query this watch has never run (a rotated-in tail
                # query, a reordered/new phrasing): the price moved while the listing was out
                # of view. Re-baseline it silently instead of a burst of stale drop / below-
                # market pings (a price-TARGET crossing, handled above, still pings).
                # (After a long gap the below flag is set whatever the reference says: it is as
                # old as the gap until this watch's own searches have run.)
                if seed_q and lst.get("_q") and lst["_q"] <= seed_q:
                    nb = 1 if (below or ref_below or resumed) else 0
                    if cur != ref_price or nb != (ref_below or 0):   # record the below flag
                        price_updates.append((cur, cur_str, nb, item_id))   # flag silently even when
                        seen_prices[item_id] = (cur, cur_str, nb)           # the price is unchanged
                    continue
                # (1) price drop?
                if not options and cur <= ref_price * (1 - drop_pct / 100) and (ref_price - cur) >= drop_min:
                    if time.monotonic() < TARGET_HOLD.get(item_id, 0.0):
                        continue
                    old_str = ref_str or _fmt_price(ref_price)
                    ref, below, whom = _ready(lst, grade, grade_from)
                    if lst["price_low"] > ref_price * (1 - drop_pct / 100):       # raised again: the search doesn't know yet
                        TARGET_HOLD[item_id] = time.monotonic() + API_TARGET_HOLD
                        continue
                    cur, cur_str = min((lst["price_low"], lst["price_str"]), (cur, cur_str))
                    pct = round((ref_price - cur) / ref_price * 100)
                    if not webhook or webhook.startswith("PASTE_"):
                        print(f"[{ts}] [{name}] PRICE DROP {old_str} -> {cur_str} {lst['url']} (no webhook)")
                    else:
                        try:
                            send_discord(webhook, name, lst, grade, event="drop",
                                         old_price_str=old_str, drop_pct=pct, market_price=ref and ref.price,
                                         market_kind=ref.kind if ref else "sold", is_deal=below, mention=whom)
                        except Exception as e:
                            print(f"[{ts}] [{name}] discord error: {e}", file=sys.stderr)
                            continue  # keep old ref; retry next pass
                        # Print AFTER the try: a logging/console-encoding error here
                        # must not look like a send failure and undo a delivered alert.
                        print(f"[{ts}] [{name}] price drop: {old_str} -> {cur_str} ({pct}%){' 📣deal' if whom else ''} {lst['url']}")
                        _log_ping("deal_drop" if whom else "drop", lst, grade)
                    # Preserve a prior below-market flag (sticky): a drop must never
                    # clear it (that would let a jittery reference re-fire below-market).
                    nb = 1 if (below or ref_below or whom) else 0
                    conn.execute("UPDATE seen SET price=?, price_str=?, last_seen=?, below_alerted=? "
                                 "WHERE watch=? AND item_id=?",
                                 (cur, cur_str, today, nb, name, item_id))
                    conn.commit()
                    seen_prices[item_id] = (cur, cur_str, nb)
                    drop_count += 1
                    time.sleep(0.25)
                    continue
                # (2) newly below market (no drop this pass)?
                near = not ref_below and ref and not options and _under(ref, cur)       # (whatever its condition)
                crossed = not options and _far_under(ref, cur) and not _far_under(ref, ref_price)
                if near and (ask_bl or resumed):
                    # First scan with a reference available (or with a current one, after a long gap) — record the
                    # state, don't alert. Genuine future crossings still fire normally.
                    conn.execute("UPDATE seen SET below_alerted=1, last_seen=? WHERE watch=? AND item_id=?",
                                 (today, name, item_id))
                    conn.commit()
                    seen_prices[item_id] = (ref_price, ref_str, 1)
                # Only its own price cut makes an old listing news. A reference that moves under an unchanged price
                # doesn't (most of these pings until 2026-12-25), and market prices move for a whole card at once.
                elif cur < ref_price and (crossed or (near and not _under(ref, ref_price))):
                    ref, below, whom = _ready(lst, grade, grade_from)
                    if _unread(lst, grade):
                        continue               # its condition couldn't be read just now: the next pass asks again
                    below = below and not ref_below or bool(whom)           # (one ping for below market, one for far below)
                    if below and (not webhook or webhook.startswith("PASTE_")):
                        print(f"[{ts}] [{name}] BELOW MARKET {cur_str} {lst['url']} (no webhook)")
                    elif below:
                        try:
                            send_discord(webhook, name, lst, grade, event="below_market",
                                         market_price=ref.price, market_kind=ref.kind, is_deal=below, mention=whom)
                        except Exception as e:
                            print(f"[{ts}] [{name}] discord error: {e}", file=sys.stderr)
                            continue
                        print(f"[{ts}] [{name}] below market: {lst['price_str']}{' 📣deal' if whom else ''} {lst['url']}")
                        _log_ping("deal_below" if whom else "below", lst, grade)
                    # (No deal for a copy in its condition: settled too, or every pass would look it up again.)
                    if crossed:                                             # (once: drops count from this price on)
                        ref_price, ref_str = min((lst["price_low"], lst["price_str"]), (cur, cur_str))
                    conn.execute("UPDATE seen SET below_alerted=1, last_seen=?, price=?, price_str=? WHERE watch=? AND item_id=?",
                                 (today, ref_price, ref_str, name, item_id))
                    conn.commit()
                    seen_prices[item_id] = (ref_price, ref_str, 1)
                    if below:
                        below_count += 1
                        time.sleep(0.25)
                # NOTE: below_alerted is STICKY — we deliberately do NOT clear it when an item goes
                # "not below" again: a reference that jitters would re-fire the same ping. One deal
                # ping per item is enough; a real later price cut is still caught by the drop alert.
                continue

            # ---- brand-new listing ----
            seen_prices[item_id] = (cur, cur_str, 1 if below else 0)
            # Does this new listing already sit below a price target? If so it gets the
            # @mention folded into its "new listing" alert (one message, not a separate
            # ping) and is recorded as already-alerted so it won't re-ping later. During
            # the pa_baseline pass we still record the flag but suppress the @mention.
            pa_rule = _target_rule(grade, pa_cur, lst["_unsure"])
            pa_hit = 1 if pa_rule else 0
            pa_mention = pa_rule.get("mention") if (pa_rule and not pa_bl) else None
            pa_thr = pa_rule["below"] if (pa_rule and not pa_bl) else None
            if dry_run:
                tag = ("  🔥BELOW-MKT" if below else "") + (f"  🎯<{_fmt_price(pa_rule['below'])}" if pa_rule else "")
                print(f"[DRY] [{name}] {GRADE_LABELS[grade]:16} {cur_str:>12}{tag}  {lst['title'][:64]}  {lst['url']}")
                new_count += 1
                continue
            # A target search looks at the whole price window every minute: a never-seen listing in it that is neither
            # under the target nor new is left to the watch's own searches (which ping it as an older listing).
            if (task is not None and task["kind"] in ("target", "alike") and not pa_rule and not seeding
                    and not _just_listed(lst)):
                seen_prices.pop(item_id, None)
                continue
            backlog = ((cgc_bl and grade == "cgc10") or filters_changed
                       or (seed_q and lst.get("_q") and lst["_q"] <= seed_q))
            # eBay's own listing time settles "backlog or new?": listed minutes ago = new, so a
            # fresh query / rules edit / new sweep doesn't swallow a genuinely new listing.
            if backlog and not seeding and _just_listed(lst):
                backlog = False
            # A sweep's 240 newest results reach back hours to weeks: a never-seen listing eBay
            # says went live over STALE_LISTING_HOURS ago slid in at the bottom (another one
            # ended); it isn't new. Seed it silently, unless it is under a price target.
            if (task is not None and task["kind"] in ("sweep", "photo") and not backlog and not seeding
                    and not pa_mention and isinstance(lst.get("listed_at"), datetime)
                    and (datetime.now(timezone.utc) - lst["listed_at"]).total_seconds()
                    > STALE_LISTING_HOURS * 3600):
                backlog = True
            # Flood breaker: one sweep page never pings more than TASK_NEW_CAP new listings
            # for a watch (a mis-composed group); the rest seed silently. Targets are exempt.
            if (task is not None and not seeding and not backlog and not pa_mention
                    and new_count >= TASK_NEW_CAP):
                if new_count == TASK_NEW_CAP:
                    print(f"[{ts}] [{name}] via {task['kind']}: over {TASK_NEW_CAP} new listings on one page — "
                          "seeding the rest silently (check the sweep's group)", file=sys.stderr)
                    new_count += 1
                backlog = True
            # The same for listings only their photos gave away: a picture that fits too much must not flood.
            if photo and not seeding and not backlog and not pa_mention:
                recent = PHOTO["pinged"][name] = [t for t in PHOTO["pinged"].get(name, []) if time.monotonic() - t < 3600]
                if len(recent) >= PHOTO_NEW_CAP:
                    print(f"[{ts}] [{name}] over {PHOTO_NEW_CAP} listings recognised by photo within an hour: "
                          f"recorded silently: {lst['url']}", file=sys.stderr)
                    backlog = True
                else:
                    recent.append(time.monotonic())
            # ...but a backlog listing UNDER a price target is exactly what the target is for:
            # ping it (labelled as an older listing) rather than record it as already alerted.
            # Capped, so a reworked rule can't flood. (A watch's very first run stays silent.)
            # (Per PASS, not per run: a sweep, a band and the own queries each surfacing 3 used to
            # give 9. Never for a band's own first run: its whole page is under target by design,
            # and the owner knows that market. After a long gap they don't, so there a band counts.)
            if (backlog and pa_mention and not seeding and pass_backlog[name] < 3
                    and (resumed or not (task is not None and task["kind"] == "band"))):
                backlog = False
                pass_backlog[name] += 1
            if seeding or backlog:
                # Normal first-run seeding, OR the one-time silent seed of CGC 10 listings
                # that were already up when the grade was added (avoids an alert storm), OR
                # a backlog listing that only matches because the watch's rules just changed,
                # OR one surfaced only by a query this watch has never run.
                to_seed.append((name, item_id, grade, now_iso, cur, cur_str, today,
                                1 if (below or resumed) else 0, pa_hit))
                continue
            if pa_mention and not _check(lst, grade, grade_from, pa_rule):
                seen_prices.pop(item_id, None)
                continue
            ref, below, whom = ((*_compare(lst, grade, ask=True), pa_mention) if pa_mention
                                else _ready(lst, grade, grade_from, new=True))
            deal = bool(whom and not pa_mention)
            below = below or deal
            cur, cur_str = min((lst["price_low"], lst["price_str"]), (cur, cur_str))       # (cut since the search saw it?)
            seen_prices[item_id] = (cur, cur_str, 1 if below else 0)
            if not webhook or webhook.startswith("PASTE_"):
                print(f"[{ts}] [{name}] NEW {GRADE_LABELS[grade]} {cur_str}"
                      f"{' BELOW-MKT' if below else ''}{' TARGET' if pa_mention else ''} "
                      f"{lst['url']} (no webhook configured — not sent)")
            else:
                try:
                    send_discord(webhook, name, lst, grade, market_price=ref and ref.price,
                                 market_kind=ref.kind if ref else "sold", is_deal=below, mention=whom, alert_threshold=pa_thr)
                except Exception as e:
                    print(f"[{ts}] [{name}] discord error: {e}", file=sys.stderr)
                    seen_prices.pop(item_id, None)  # don't mark seen so we retry next pass
                    continue
                _lag = ""
                if lst.get("listed_at"):
                    _secs = (datetime.now(timezone.utc) - lst["listed_at"]).total_seconds()
                    if -300 < _secs < 7 * 86400:   # a clock/timezone slip must not skew the stats
                        if _secs < STALE_LISTING_HOURS * 3600:   # an older listing newly found isn't ping lag
                            pass_latency.append(max(0.0, _secs))
                        _lag = f" (listed {max(0.0, _secs) / 60:.1f} min ago)"
                print(f"[{ts}] [{name}] notified: {GRADE_LABELS[grade]} {cur_str}"
                      f"{' 🔥below-market' if below else ''}{' 🎯target' if pa_mention else ''}{' 📣deal' if deal else ''}{_lag} {lst['url']}")
                _log_ping("target_new" if pa_mention else "deal_new" if deal else "new", lst, grade)
            mark_seen(conn, name, item_id, grade, cur, cur_str, below_alerted=1 if below else 0,
                      price_alerted=pa_hit)
            if pa_mention:
                pa_count += 1
            new_count += 1
            time.sleep(0.25)  # be gentle with the webhook

        # Batch DB writes: bulk-insert new seeds, bulk-update changed prices,
        # and refresh last_seen (only rewrites rows whose date actually changed,
        # so this churns the DB at most once per day).
        if to_seed:
            conn.executemany(
                "INSERT OR IGNORE INTO seen (watch, item_id, grade, first_seen, price, price_str, last_seen, "
                "below_alerted, price_alerted) VALUES (?,?,?,?,?,?,?,?,?)", to_seed)
        if price_updates:
            conn.executemany(
                "UPDATE seen SET price=?, price_str=?, below_alerted=? WHERE watch=? AND item_id=?",
                [(p, s, b, name, i) for (p, s, b, i) in price_updates])
        if refresh_ids:
            conn.executemany(
                "UPDATE seen SET last_seen=? WHERE watch=? AND item_id=? "
                "AND (last_seen IS NULL OR last_seen<>?)",
                [(today, name, i, today) for i in refresh_ids])
        if to_seed or price_updates or refresh_ids:
            conn.commit()
        if cover:
            (cover_own if task is None else TARGET_SEEN)[name] = in_cover
        # One-time per-watch markers (first-run seed, rules-edit seed, query baselines, the
        # ask/price-target/CGC 10 baselines) are only used up by a pass that could really
        # see this watch's market: some listing passed the region gate (or matched). A page
        # eBay localized for a foreign runner, or one whose "Located in" text vanished,
        # matches nothing and must not consume them, or the next healthy scan floods. They
        # are queued here and applied after the loop, and not at all if the whole scan was
        # blind (see below). A watch that raised never gets here, so it stays pending.
        region_ok = all_regions or any(
            passes_region(x.get("location"), regions, allow_unknown_region) for x in listings)
        usable = bool(listings) and (bool(matched) or region_ok)
        # A pass in which one of this watch's window queries FAILED (403 / soft-block)
        # never saw that query's backlog -> it must not retire a one-time baseline.
        complete = task is None and not (set(_window) & set(getattr(listings, "q_err", ())))
        # ...but not forever: while a baseline is pending the watch seeds every new listing
        # silently, so a query that fails pass after pass would leave it blind. After
        # BL_MAX_BLOCKED blocked passes it completes anyway; the failed query isn't credited
        # in qdone, so its own backlog still seeds silently on its first good run.
        _bl_wait_key = f"bl_wait:{name}"
        if task is None and not dry_run and listings and (ask_bl or pa_bl or cgc_bl or _flt_prev != flt_sig):
            if complete:
                if meta_get(conn, _bl_wait_key):
                    meta_set(conn, _bl_wait_key, "")
            else:
                _waits = int(meta_get(conn, _bl_wait_key) or 0) + 1
                complete = _waits >= BL_MAX_BLOCKED
                meta_set(conn, _bl_wait_key, "" if complete else str(_waits))
        if not dry_run and listings and complete:
            if ask_bl:
                pending_bl.append((ask_key, ASK_BASELINE_VERSION, usable))
            if pa_bl:
                pending_bl.append((f"pa_bl:{name}", "1", usable))
            if cgc_bl:
                pending_bl.append((f"cgc10_bl:{name}", "1", usable))
            if _flt_prev != flt_sig:
                pending_bl.append((flt_key, flt_sig, usable))
        if task is None and not dry_run and listings:
            if meta_get(conn, seed_key) != "1":
                pending_bl.append((seed_key, "1", usable))
        # A query counts as run once its results page was real and on-topic (even if empty),
        # or it produced a match; a soft-blocked/degraded first run stays fresh, so its real
        # backlog still seeds silently later.
        _ran = set(getattr(listings, "q_ok", ())) | matched_q
        if not dry_run and not _qd_raw:
            meta_set(conn, f"qdone:{name}", json.dumps(sorted(q_done)))   # migration snapshot
        if not dry_run and (fresh_q & _ran):
            pass_qdone[name] = q_done | (fresh_q & _ran)       # union across priority rounds
            if task is not None and getattr(listings, "na_ok", False):
                # A sweep's page was real, on-topic and North American: credit it now. Waiting
                # for the scan to match something would keep a quiet group's sweep "fresh"
                # (seeding every new listing silently) for as long as its cards are quiet.
                meta_set(conn, f"qdone:{name}", json.dumps(sorted(pass_qdone[name])))
            else:
                pending_bl.append((f"qdone:{name}", json.dumps(sorted(pass_qdone[name])),
                                   usable or not listings))

        if task is not None:
            if new_count or drop_count or below_count or pa_count:   # sweeps run every minute: quiet
                print(f"[{ts}] [{name}] via {task['kind']} {task['query'][:48]!r}: {new_count} new, "
                      f"{drop_count} drop(s), {below_count} below-market, {pa_count} price-target.")
        elif seeding:
            print(f"[{ts}] [{name}] first run: seeded {len(to_seed)} existing matched listing(s) as seen (no alerts).")
        else:
            # (Only what sellers ask: the log is public, and the market prices aren't ours to pass on.)
            priced = [f"{g} ${asking_ref[g]:,.0f}" for g in MARKET_GRADES if asking_ref.get(g)]
            mtxt = f", asking {', '.join(priced)}" if priced else ""
            patxt = f", {pa_count} price-target" if pa_count else ""
            print(f"[{ts}] [{name}] {len(listings)} scraped, {matched} matched, "
                  f"{new_count} new, {drop_count} drop(s), {below_count} below-market{patxt}{mtxt}.")
        return len(listings), matched, new_count + drop_count + below_count + pa_count

    def _run(wi, watch, listings, wrot, task=None):
        nonlocal total_scraped, total_matched, total_alerts
        try:
            n_scraped, n_matched, n_alerts = _scan_watch(wi, watch, listings, wrot, task)
        except Exception as e:   # one bad watch must not blind every later watch + health
            try:
                conn.rollback()   # alerts already sent were committed per item; this only
            except Exception:     # drops the failing watch's batched seed/price writes
                pass
            wname = watch.get("name") if isinstance(watch, dict) else None
            watch_errors.append(str(wname or f"watch #{wi}"))
            print(f"[{ts}] [{wname or wi}] watch error (skipped this pass): {e!r}", file=sys.stderr)
            return
        total_scraped += n_scraped
        total_matched += n_matched
        total_alerts += n_alerts
        if not n_matched and task is None:
            idle_watches.append(watch["name"])

    def _ask_photo(lst, task):
        """No title rule knows this listing: have its photo looked at, once, if it may be one of the cards."""
        item, up = lst["item_id"], lst.get("listed_at")
        if task["kind"] != "alike" and isinstance(up, datetime) and up < PHOTO["from"]:
            return                                     # an earlier segment did, or it is no news any more
        if (lst.get("_known") or item in PHOTO["asked"] or item in PHOTO["open"] or PHOTO["failed"][item] >= 3
                or not all_regions_ok(lst) or (lst.get("price_low") or 0) < PHOTO_ASK_FROM
                or conn.execute("SELECT 1 FROM photos WHERE item_id=?", (item,)).fetchone()):
            return
        if any(title_settles(lst, w) for w in watches):
            return                                     # a card that this search isn't for: its own searches see it
        cards = photo_candidates(lst, watches)
        if cards:
            PHOTO["open"][item] = (lst, task)
            PHOTO["check"].ask(item, lst["image"], cards, lst.get("slab"))

    def all_regions_ok(lst):
        return bool(cfg.get("all_regions")) or passes_region(lst.get("location"), cfg_regions, cfg_allow_unknown_region)

    def _photo_answers():
        """The photos looked at since the last call: a recognised card goes through its watch's other rules now."""
        for item, ans in PHOTO["check"].answers():
            if isinstance(item, tuple):                # (see _find_samples)
                name, url = item
                if ans.get("watch") == name and ans["sure"] and ans["grade"]:
                    PHOTO["samples"][name] = url
                continue
            lst, task = PHOTO["open"].pop(item)
            if ans.get("error"):
                PHOTO["failed"][item] += 1             # (asked again when a search returns it again)
                PHOTO["misses"] += 1
                PHOTO["stats"]["not loaded"] += 1
                if PHOTO["misses"] >= PHOTO_MISSES:
                    _photo_off(ans["error"])
                    return
                continue
            PHOTO["asked"][item], PHOTO["misses"] = time.monotonic(), 0
            PHOTO["stats"]["looked at"] += 1
            wi, w = by_name.get(ans["watch"], (None, None))
            if w is None:
                continue
            PHOTO["stats"]["recognised"] += 1
            print(f"[{ts}] [{ans['watch']}] recognised by photo ({ans['why']}; {ans['points']} points, {ans['cells']} cells): "
                  f"{lst['price_str']} {lst['title'][:80]} {lst['url']}")
            conn.execute("INSERT OR REPLACE INTO photos (item_id, watch, grade, sure, why, ts) VALUES (?,?,?,?,?,?)",
                         (item, ans["watch"], ans["grade"], int(ans["sure"]), ans["why"], datetime.now(timezone.utc).isoformat()))
            conn.commit()
            lst["_photo"], lst["_via"], lst["_q"] = ans, task["kind"], set()      # (no search's "first run": never silent)
            _run(wi, w, _Results([lst]), rot, task=task if task["kind"] == "alike" else {
                "key": "photo", "kind": "photo", "query": "photo", "watches": [ans["watch"]]})
        if len(PHOTO["asked"]) > 20000:                # (days of listings: forget the oldest half)
            for item in sorted(PHOTO["asked"], key=PHOTO["asked"].get)[:10000]:
                del PHOTO["asked"][item]

    def _photo_off(why):
        """eBay's pictures can't be loaded from here: titles only, until the next segment tries again. Said once a week."""
        PHOTO["check"].close()
        PHOTO["check"] = None
        tasks[:] = [t for t in tasks if t["kind"] not in ("photo", "alike")]
        msg = (f"The last {PHOTO['misses']} listing photos couldn't be loaded ({why}), so listings are recognised by their "
               "titles only for now. Everything else works as usual, and the monitor keeps trying.")
        print(f"[{ts}] photo check off: {msg}", file=sys.stderr)
        last = _parse_utc(meta_get(conn, "photo_notice") or "")
        if last and datetime.now(timezone.utc) - last < timedelta(days=7):
            return
        if webhook and not webhook.startswith("PASTE_"):
            try:
                send_simple_discord(webhook, "ℹ️ Photo check", msg, 0xF39C12, silent=True)
            except Exception as e:
                print(f"photo check notice error: {e}", file=sys.stderr)
                return
        meta_set(conn, "photo_notice", datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def _find_samples(t, listings):
        """The picture search needs a photo that shows the real card: have one of the target search's slabs looked at."""
        cards = photo_cards(watches)
        for name in t["watches"]:
            if name not in cards or name in PHOTO["samples"]:
                continue
            for x in listings:
                key = (name, x.get("image"))
                if x["item_id"] in TARGET_SEEN.get(name, ()) and x.get("image") and key not in PHOTO["tried"]:
                    PHOTO["tried"].add(key)
                    PHOTO["check"].ask(key, x["image"], {name: cards[name]}, True)
                    break

    def _alike_turn(t):
        """The picture search of the next price target whose card there is a photo of, None if there is none yet."""
        turn = int(meta_get(conn, "alike_turn") or 0)
        for i in range(len(t["rules"])):
            name, rule = t["rules"][(turn + i) % len(t["rules"])]
            picture = PHOTO["check"].picture(PHOTO["samples"][name]) if name in PHOTO["samples"] else None
            if picture:
                meta_set(conn, "alike_turn", str((turn + i + 1) % len(t["rules"])))
                return {**t, "rule": rule, "watches": [name], "query": f"{t['query']} {_short_name(name)}", "params": {
                    **t["params"], "_picture": picture, "_grade": rule["grade"],
                    "_udlo": f"{band_floor(by_name[name][1], rule):.2f}", "_udhi": f"{rule['below']:.2f}"}}
        return None

    def _band_hit(t, x):
        rule, p = t["rule"], x.get("price_low")
        return (under_target(rule, p) and x.get("currency") in (None, "USD") and not is_price_range(x.get("price_str"))
                # (None: a slab whose title gives no grade. Its details are read once it passes the other gates.)
                and (not rule.get("grade") or listing_grade(x, conn, ask=False)[0] in (rule["grade"], None)))

    def _run_task(t):
        TASK_CLOCK[t["key"]] = time.monotonic()
        task_runs[t["kind"]] += 1
        try:
            query, params, back = t["query"], t["params"], None
            if api_enabled() and t["kind"] == "sweep":
                query, back = t.get("api_query", query), sweep_window(t)
                if back:                       # only what went up lately, relisted cards included
                    since = datetime.now(timezone.utc) - timedelta(seconds=back)
                    params = {**params, "_since": since.strftime("%Y-%m-%dT%H:%M:%SZ")}
            elif api_enabled() and t.get("api_queries"):
                turns = t["api_queries"]
                if base_every(t) > t["every"]:         # covered: the catalogue number adds nothing, the words might
                    turns = turns[:1]
                query = turns[BAND_TURNS[t["key"]] % len(turns)]
                BAND_TURNS[t["key"]] += 1
            elif t["kind"] == "photo":         # what went up since the last look (eBay shows it minutes later)
                asked_at = datetime.now(timezone.utc)
                since = max(PHOTO["last"] or PHOTO["from"], asked_at - timedelta(hours=1)) - timedelta(seconds=API_LAG)
                params = {**params, "_since": since.strftime("%Y-%m-%dT%H:%M:%SZ")}
            elif t["kind"] == "alike":
                found = _alike_turn(t)
                if not found:                  # no photo to search with yet: soon
                    task_runs["alike"] -= 1
                    TASK_CLOCK[t["key"]] = time.monotonic() - max(0.0, task_every(t) - 120.0)
                    return
                t, query, params = found, found["query"], found["params"]
            res = fetch_listings(domain, query, params=params)
            # eBay pads thin results with "fewer words" near-misses, so a real sweep / band page
            # can be mostly padding: only a page with (almost) nothing on-topic is a soft-block.
            ok = bool(getattr(res, "page_ok", False)) and not _irrelevant_page(query, res, min_frac=0.05)
            if ok and t["kind"] == "photo":
                PHOTO["last"] = asked_at
                meta_set(conn, "photo_last", asked_at.isoformat(timespec="seconds"))
            if ok and t["kind"] == "sweep":
                sweep_answered(t, back, getattr(res, "total", 0))
                if not res and not back:
                    empty_sweeps.add(query)    # hundreds of listings match each: its wording isn't understood
        except EbayBlocked:
            res, ok = [], False                    # skipped while eBay refuses every search (quietly)
        except Exception as e:
            print(f"[{t['kind']} {t['query'][:48]!r}] fetch error: {e}", file=sys.stderr)
            res, ok = [], False
        if ok:
            listings = _Results(x for x in res if t["kind"] not in ("band", "alike") or _band_hit(t, x))
            listings.page_ok = True
            # A geo-shifted page (non-US runner) must not count as this sweep's first run.
            listings.na_ok = bool(res) and sum(canon_region(x.get("location")) in ("US", "CA")
                                               for x in res) >= 0.5 * len(res)
            for wname in t["watches"]:
                wi, w = by_name.get(wname, (None, None))
                if w is not None:
                    qtok = task_token(t, wname)
                    for x in listings:
                        x["_q"], x["_via"] = {qtok}, t["kind"]
                    listings.q_ok = frozenset({qtok})
                    _run(wi, w, listings, rot, task=t)
            if PHOTO["check"] and t["kind"] in ("sweep", "photo", "alike"):
                for x in listings:
                    _ask_photo(x, t)
            if PHOTO["check"] and t["kind"] == "target":
                _find_samples(t, listings)
            if t["kind"] == "target":
                TARGET_FAILS[t["key"]] = 0
                if not res:
                    _set_uncovered(set(t["watches"]), "returned nothing at all")
        else:
            task_runs[t["kind"] + "_failed"] += 1
            if t["kind"] == "target":
                for wname in t["watches"]:
                    TARGET_SEEN.pop(wname, None)       # (nothing to compare the next full pass with)
                TARGET_FAILS[t["key"]] += EBAY_BLOCK["fails"] < API_TARGET_FAILS       # (else eBay answers nobody)
                if TARGET_FAILS[t["key"]] >= API_TARGET_FAILS:
                    _set_uncovered(set(t["watches"]), "gets no answer from eBay")
        # The interval counts from the end. A sweep whose search failed (the 403s outlasted every
        # retry: ~7% of searches) is due again SWEEP_RETRY_SECONDS later instead: waiting a whole
        # interval held that group's new listings back by another cycle (~45 s). (Not in API mode:
        # a failure there is no coin flip, and every try costs one of the day's calls.)
        retry = not ok and t["kind"] == "sweep" and not api_enabled()
        TASK_CLOCK[t["key"]] = time.monotonic() - (max(0.0, t["every"] - SWEEP_RETRY_SECONDS) if retry else 0.0)

    def _set_uncovered(names, why):
        """These watches' target search doesn't do its job (any more): their own price searches are back to every
        price_band_interval_seconds. Said once per watch, without a notification."""
        fresh = sorted(names - API["uncovered"])
        if not fresh:
            return
        API["uncovered"] |= names
        meta_set(conn, "target_uncovered", json.dumps(sorted(API["uncovered"])))
        msg = (f"The search that checks prices every minute {why}, for: {', '.join(map(_short_name, fresh))}. Price cuts "
               f"under your target are still found, within about {float(cfg.get('price_band_interval_seconds') or 600) / 60:.0f} "
               "minutes instead of 1, and new listings as usual. (eBay may have renamed the card in its item details: see "
               "\"target_searches\" in config.json.)")
        print(f"[{ts}] {msg}", file=sys.stderr)
        if webhook and not webhook.startswith("PASTE_"):
            try:
                send_simple_discord(webhook, "ℹ️ Fast price search", msg, 0xF39C12, silent=True)
            except Exception as e:
                print(f"price search notice error: {e}", file=sys.stderr)

    def _check_cover():
        """After a full pass: do the target searches still see what the watches' own searches found?"""
        lost, seen, found = set(), 0, 0
        for name, own in cover_own.items():
            if name not in TARGET_SEEN or len(own) < API_COVER_MIN:
                continue                       # not run yet, or too few listings to tell
            got = len(own & TARGET_SEEN[name])
            seen, found = seen + got, found + len(own)
            if got < 0.6 * len(own):
                lost.add(name)
            elif name in API["uncovered"]:
                API["uncovered"].discard(name)
                meta_set(conn, "target_uncovered", json.dumps(sorted(API["uncovered"])))
                print(f"[{ts}] [{name}] the target search covers it again.")
        if found:
            print(f"[{ts}] target searches: they saw {seen} of the {found} listings the full pass found in their price range.")
        if lost:
            _set_uncovered(lost, "misses many of the listings it should see")

    def _run_due_tasks(limit=None):
        """Run due tasks, most urgent first. `limit` caps the searches between two watches of a
        full pass, so the pass keeps >= 1 slot in 5 however slow the pace gets (priority sweeps
        come first, so they keep their cadence; the rest wait for the next gap)."""
        n = 0
        if PHOTO["check"] and tasks:
            _photo_answers()
        for t in list(tasks):
            if (limit is not None and n >= limit) or _past_stop():
                break
            if task_due(t):
                _run_task(t)
                n += 1

    def _past_stop():
        return PASS_STOP["at"] is not None and time.monotonic() >= PASS_STOP["at"]

    def _prio_round():
        nonlocal prio_rounds, last_round
        r = prot + prio_rounds
        for pw in prio_list:
            _run(prio_index[id(pw)], pw, _fetch(pw, r), r)
        prio_rounds += 1
        last_round = PRIO_CLOCK["at"] = time.monotonic()

    def _prio_due():
        return bool(prio_list) and (last_round is None or time.monotonic() - last_round >= prio_every)

    # One-time (2026-11-07): price bands gained a first-run baseline keyed by rule. The bands of
    # rules that were already running are credited as run, so the deploy itself seeds nothing;
    # an edited or new rule's band (its pa_sig differs) still gets its silent first run.
    if tasks and not dry_run and meta_get(conn, "band_bl_v") != "1":
        _by = {w.get("name"): w for w in watches if isinstance(w, dict)}
        for t in tasks:
            bname = t["watches"][0] if t["kind"] == "band" else None
            bw = _by.get(bname)
            if (bw is None or meta_get(conn, f"seeded:{bname}") != "1"
                    or meta_get(conn, f"pa_sig:{bname}") != price_alert_sig(parse_price_alerts(bw))):
                continue
            try:
                _qd = set(json.loads(meta_get(conn, f"qdone:{bname}") or "[]"))
            except (ValueError, TypeError):
                _qd = set()
            if t["key"] not in _qd:
                meta_set(conn, f"qdone:{bname}", json.dumps(sorted(_qd | {t["key"]})))
        meta_set(conn, "band_bl_v", "1")
    if tasks:
        _run_due_tasks()
    if tasks_only:
        pass                  # between passes: just the due sweeps / bands
    else:
        if _prio_due():           # first, unless a priority pass just ran
            _prio_round()
        for wi, watch in enumerate(watches):
            if _past_stop():
                print(f"[{ts}] pass stopped early: this segment's time is up ({len(watches) - wi} "
                      "watch(es) wait for the next run).", file=sys.stderr)
                break
            if id(watch) in prio_ids:
                continue          # covered by the priority rounds / passes
            _run(wi, watch, _fetch(watch, rot) if stream else fetched.get(wi, []), rot)
            if tasks:
                _run_due_tasks(limit=4)
            if _prio_due():
                _prio_round()
        if cover_own and not _past_stop():
            _check_cover()
        if not prio_list and any(isinstance(w, dict) and (w.get("priority") or w.get("price_alerts"))
                                 for w in watches):
            PRIO_CLOCK["at"] = time.monotonic()   # no rounds: they were scanned in their own slots

    # A soft-block can also serve normal-looking result pages full of UNRELATED items
    # (they parse as "scraped"). If every judgeable page this scan was off-query and
    # nothing matched, that's the scraper being blocked — say so on THIS scan instead
    # of waiting zero_match_alert_scans and blaming the filters.
    degraded = (total_matched == 0 and _PAGE_STATS["pages"] >= 4
                and _PAGE_STATS["irrelevant"] == _PAGE_STATS["pages"])
    if not dry_run:
        if not tasks_only:
            meta_set(conn, rot_key, str(rot + 1))
        if prio_rounds:
            meta_set(conn, "query_rot_prio", str(prot + prio_rounds))
        # Apply the queued one-time markers: always on a scan that matched something. A
        # multi-watch scan that matched NOTHING is blind (foreign runner, lost "Located in",
        # layout change, soft-block) and applies none; a single-watch config can be
        # legitimately quiet, so there a usable pass that wasn't a soft-block still counts.
        for key, value, usable in pending_bl:
            if total_matched > 0 or (len(watches) < 2 and usable and not degraded):
                meta_set(conn, key, value)
    if not dry_run:
        save_block(conn)
        if api_enabled() and API["reset"]:
            if full_scan and not ebay_blocked():
                API["last_full"] = datetime.now(timezone.utc)
            meta_set(conn, "api_usage", json.dumps({
                "reset": API["reset"].isoformat(), "used": API["used"], "limit": API["limit"],
                "last_full": API["last_full"].isoformat(timespec="seconds") if API["last_full"] else None}))
        _answered = datetime.now(timezone.utc)
        _prev_answer = last_answer_at(conn)
        if total_scraped and (not _prev_answer or _answered - _prev_answer > timedelta(minutes=10)
                              or not meta_get(conn, "last_answer_at")):
            meta_set(conn, "last_answer_at", _answered.isoformat(timespec="seconds"))
        if ebay_blocked() and not reseed:
            announce_block(conn, cfg, webhook)
    if empty_sweeps:
        print(f"[{ts}] group search(es) that returned nothing at all: {sorted(empty_sweeps)}", file=sys.stderr)
    with _FETCH_STATS_LOCK:
        fstats = dict(_FETCH_STATS)
    # The pace reacts to whole passes (a tasks-only scan is 1-3 searches: too small a sample).
    old_pace, new_pace = adapt_pace(fstats) if (fstats.get("searches") and not tasks_only) else (None, None)
    if fstats.get("searches") and (not tasks_only or fstats.get("failed") or total_alerts):
        lat = sorted(pass_latency)
        print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] eBay ({'tasks' if tasks_only else 'full' if full_scan else 'priority'}"
              f" scan from {ts[11:]}): {fstats.get('searches', 0)} searches, {fstats.get('http403', 0)} x 403, "
              f"{fstats.get('softblock', 0)} soft-block page(s), {fstats.get('retry_ok', 0)} recovered on "
              f"retry, {fstats.get('failed', 0)} failed"
              + (f"; prio rounds {prio_rounds}" if prio_rounds else "")
              + (f"; sweeps {task_runs['sweep']}"
                 + (f" ({task_runs['sweep_failed']} failed)" if task_runs['sweep_failed'] else "")
                 + f", price bands {task_runs['band']}"
                 + (f" ({task_runs['band_failed']} failed)" if task_runs['band_failed'] else "")
                 + (f", target searches {task_runs['target']}" if task_runs['target'] else "")
                 + (f", photo searches {task_runs['photo'] + task_runs['alike']}" if task_runs['photo'] + task_runs['alike'] > 0 else "")
                 + (f" ({task_runs['target_failed']} failed)" if task_runs['target_failed'] else "")
                 if task_runs else "")
              + (f"; listed->pinged median {lat[len(lat) // 2] / 60:.1f} min, max {lat[-1] / 60:.1f} min "
                 f"over {len(lat)} alert(s)" if lat else "")
              + (f"; request pace x{new_pace:.2f} (was x{old_pace:.2f})" if new_pace != old_pace else "")
              + (f"; API calls today {API['used']:,} of {API['limit']:,}"
                 + (f", intervals x{API['pace']:.1f} to make them last" if API["pace"] > 1.05 else "")
                 if api_enabled() else ""))
    if not full_scan:
        # Priority sub-scan (fast tier): the per-listing alerts + dedup writes above already
        # happened; skip the WHOLE-scan housekeeping (baseline retirement / prune / market
        # notice / health), which needs the full watch set and runs on the next full scan.
        return total_alerts

    # A watch that raised was skipped: say so once in Discord (and once when it clears),
    # since stderr in CI is invisible and the scan otherwise looks healthy.
    if not dry_run and not reseed:
        errkey = ", ".join(sorted(set(watch_errors)))
        if errkey != meta_get(conn, "watch_error_notice", ""):
            _sent = True
            if webhook and not webhook.startswith("PASTE_"):
                try:
                    if errkey:
                        send_simple_discord(webhook, "⚠️ Watch error",
                                            f"Skipped (config/processing error, see log): {errkey}", 0xB71C1C,
                                            mention=cfg.get("notify_user"))
                    else:
                        send_simple_discord(webhook, "✅ Watch errors cleared",
                                            "All watches scanning again.", 0x2E7D32)
                except Exception as e:
                    _sent = False   # record it only once delivered: the next pass re-sends it
                    print(f"watch error notice failed: {e}", file=sys.stderr)
            if _sent:
                meta_set(conn, "watch_error_notice", errkey)

    # --- after all watches: prune stale rows + health check on the whole scan ---
    # A global one-time baseline is retired only once EVERY relevant watch has recorded its
    # own per-watch key: an errored, empty or blind watch was never baselined, and would
    # flood once it recovers if the global flag had already moved on.
    def _all_have(prefix, value, ws):
        return all(meta_get(conn, f"{prefix}{w.get('name')}") == value for w in ws)
    if ask_baseline and not watch_errors and _all_have("ask_bl:", ASK_BASELINE_VERSION, watches):
        meta_set(conn, "ask_baseline_done", ASK_BASELINE_VERSION)
    if pa_baseline and not watch_errors and _all_have(
            "pa_bl:", "1", [w for w in watches if w.get("price_alerts")]):
        meta_set(conn, "pa_baseline_done", "1")
    if cgc10_baseline and not watch_errors and _all_have("cgc10_bl:", "1", watches):
        meta_set(conn, "cgc10_baseline_done", "1")

    if not dry_run:
        pruned = prune_seen(conn, prune_days, keep_watches=idle_watches + watch_errors)
        if pruned:
            print(f"[{ts}] pruned {pruned} stale seen row(s) not seen in > {prune_days}d.")

    # Below-market alerts depend on sold-listing data. If that's parked, say so once
    # rather than letting the feature look like it's working while silently off.
    if not dry_run and not reseed:
        mkt_open, _state = _market_circuit_open(conn, datetime.now(timezone.utc))
        notice = meta_get(conn, "market_notice", "")
        # "sent2": the corrected wording. The old notice ("sent") claimed 🔥 alerts were
        # paused, but they keep firing against ASKING prices, so it is re-sent once.
        if mkt_open and notice != "sent2":
            meta_set(conn, "market_notice", "sent2")
            msg = ("eBay now requires sign-in for sold/completed listings, so recent-SOLD market "
                   "prices can't be read. 🔥 deal alerts now compare against current ASKING prices "
                   "(labelled 'below asking') until sold data is readable again. New-listing, "
                   "price-drop and price-target alerts are unaffected.")
            print(f"[{ts}] MARKET PRICING UNAVAILABLE: {msg}", file=sys.stderr)
            if webhook and not webhook.startswith("PASTE_"):
                try:
                    send_simple_discord(webhook, "ℹ️ Sold comps unavailable — deals use asking prices",
                                        msg, 0xF39C12)
                except Exception as e:
                    print(f"market notice error: {e}", file=sys.stderr)
        elif not mkt_open and notice and _market_recovered(conn):
            meta_set(conn, "market_notice", "")
            print(f"[{ts}] market pricing recovered.")
            if webhook and not webhook.startswith("PASTE_"):
                try:
                    send_simple_discord(webhook, "✅ Sold comps readable again",
                                        "Sold-listing comps are readable again; deal alerts use recent "
                                        "sales.", 0x2E7D32)
                except Exception as e:
                    print(f"market notice error: {e}", file=sys.stderr)

    # Every watch raised (config/code error): that is not eBay's doing — the watch-error
    # notice reports it, so don't blame eBay in the health check or spend CI rerolls on it.
    # (sets: priority rounds can log the same bad watch once per round)
    all_errored = bool(watches) and len(set(watch_errors)) >= len({w.get("name") for w in watches})
    diag = (scan_diagnosis(gate_rej, scan_locs, scan_curs)
            if (watches and not total_matched and not all_errored) else "")
    if diag:
        print(f"[{ts}] 0 matched this scan — {diag}", file=sys.stderr)
    # Whole-scan verdict for the loop (main): a broken FULL scan on CI usually means this
    # runner's IP is geo-localized outside the US or being blocked -> try a fresh runner.
    LAST_SCAN.update(broken=bool(watches) and not all_errored and (total_scraped == 0 or total_matched == 0),
                     errored=all_errored, scraped=total_scraped, matched=total_matched, diag=diag,
                     # eBay refusing every search is not this runner's geo: a fresh runner doesn't help
                     # (2026-11-09: refused from GitHub and from a home connection alike), so no reroll
                     blocked=ebay_blocked())

    # (While eBay refuses every search, announce_block has said what there is to say.)
    if not dry_run and not reseed and not all_errored and not ebay_blocked():
        watches = cfg.get("watches", [])
        # Two distinct failure modes:
        #  - scrape_broken: 0 listings scraped at all -> eBay is blocking us or the
        #    page layout changed. This is unambiguous, so alert immediately.
        #  - match_broken: listings scraped but 0 matched any watch. A single such
        #    pass is normal during quiet periods (no live matches != scraper down),
        #    so only treat it as a failure after N consecutive zero-match scans.
        scrape_broken = bool(watches) and (total_scraped == 0 or degraded)
        match_broken = bool(watches) and total_scraped > 0 and total_matched == 0 and not degraded
        zero_match_scans = int(cfg.get("zero_match_alert_scans", 3))
        streak = int(meta_get(conn, "zero_match_streak", "0") or "0")
        if match_broken:
            streak += 1
        elif not scrape_broken:
            streak = 0
        # scrape_broken: leave streak unchanged (a transient 0-scraped pass must
        # NOT wipe match-failure evidence; health stays latched via scrape_broken)
        meta_set(conn, "zero_match_streak", streak)

        healthy = not (scrape_broken or (match_broken and streak >= zero_match_scans))
        prev = meta_get(conn, "health", "ok")
        _now = datetime.now(timezone.utc)
        try:
            _last_notice = datetime.fromisoformat(meta_get(conn, "health_notice_at", "") or "")
        except ValueError:
            _last_notice = None
        if prev == "down" and _last_notice is None:
            # a DOWN recorded before these timestamps existed: start the reminder clock now
            # rather than re-announcing it at once
            _last_notice = _now
            meta_set(conn, "health_notice_at", _now.isoformat(timespec="seconds"))
        # Still down a day after the last notice: say so again, since the first notice has long
        # scrolled away. The watchdog no longer repeats it while the monitor runs.
        remind = (not healthy and prev == "down"
                  and (_now - _last_notice).total_seconds() >= HEALTH_REMIND_HOURS * 3600)
        if not healthy and (prev == "ok" or remind):
            if scrape_broken and total_scraped:
                msg = (f"eBay served unrelated/degraded results pages for all {_PAGE_STATS['pages']} "
                       f"searches ({total_scraped} off-query listings) — the scraper is likely being "
                       "soft-blocked (not a filter problem).")
            elif scrape_broken and api_enabled():
                msg = (f"eBay's API returned no listings for any of the {len(watches)} watch(es): searches are "
                       "failing or their parameters are no longer accepted (see the log).")
            elif scrape_broken:
                msg = (f"0 listings scraped across all {len(watches)} watch(es) — eBay may be blocking "
                       "the scraper or changed its page layout.")
            else:
                msg = (f"{total_scraped} listings scraped but 0 matched any watch across "
                       f"{streak} consecutive scans — a filter, the region filter, or an eBay "
                       "layout change likely broke matching.")
            if diag:
                msg += f" Diagnosis: {diag}."
            if EGRESS.get("country"):
                msg += f" Runner egress country: {EGRESS['country']}."
            msg += " No alerts will fire until this recovers."
            if remind:
                # (a DOWN recorded by older code has no start time: it is at least a day old)
                _since = meta_get(conn, "health_down_at", "")
                msg = (f"Still down since {_since[:16].replace('T', ' ')} UTC. " if _since
                       else "Still down (for over a day). ") + msg
            print(f"[{ts}] HEALTH DOWN{' (reminder)' if remind else ''}: {msg}", file=sys.stderr)
            _notified = True
            if webhook and not webhook.startswith("PASTE_"):
                try:
                    send_simple_discord(webhook, "⚠️ eBay monitor health", msg, 0xB71C1C,
                                        mention=cfg.get("notify_user"))
                except Exception as e:
                    _notified = False   # stay 'ok' so the next pass re-sends the notice
                    print(f"health alert error: {e}", file=sys.stderr)
            if _notified:
                if prev == "ok":
                    meta_set(conn, "health", "down")
                    meta_set(conn, "health_down_at", _now.isoformat(timespec="seconds"))
                meta_set(conn, "health_notice_at", _now.isoformat(timespec="seconds"))
        elif healthy and prev == "down" and total_matched > 0:
            # (a pass that scraped listings but matched nothing is not a recovery: after a
            # 0-scraped DOWN its streak restarts at 1, which read as healthy and flapped the
            # notices: "recovered", then DOWN again two passes later with a second @mention)
            meta_set(conn, "health", "ok")
            if meta_get(conn, "block_notice"):
                meta_set(conn, "block_notice", "")
            back = ("Searches run through eBay's official API now: alerts are back on." if api_enabled()
                    else "Scraping is working again — alerts resume.")
            gap = _parse_utc(sig_marks.get("resume") or "")
            if pass_resumed and gap:
                back += (f" Listings posted since {gap:%b} {gap.day} were recorded without a ping, except up to 3 "
                         "per card under a price target.")
            if empty_sweeps:
                back += (f" {len(empty_sweeps)} of the fast group searches returned nothing, so their cards are only "
                         "checked by the slower full passes (see the log).")
            print(f"[{ts}] HEALTH RECOVERED. {back}")
            if webhook and not webhook.startswith("PASTE_"):
                try:
                    send_simple_discord(webhook, "✅ eBay monitor recovered", back, 0x2E7D32)
                except Exception as e:
                    print(f"health alert error: {e}", file=sys.stderr)

    return total_alerts


def _notify_quota(conn, webhook):
    """Say (silently, once per quota day) that today's API calls are used up."""
    day = _api_next_reset().isoformat()
    if meta_get(conn, "api_quota_notice") == day:
        return
    msg = (f"Today's eBay API calls are used up ({EBAY_BLOCK.get('detail') or 'quota reached'}). Searches resume at "
           "midnight Pacific; new listings posted until then are picked up afterwards.")
    print(msg, file=sys.stderr)
    if webhook and not webhook.startswith("PASTE_"):
        try:
            send_simple_discord(webhook, "ℹ️ eBay API quota used up", msg, 0xF39C12, silent=True)
        except Exception as e:
            print(f"quota notice error: {e}", file=sys.stderr)
            return
    meta_set(conn, "api_quota_notice", day)


# Keys the code reads from a watch ('_'-prefixed keys are free-form notes).
_WATCH_KEYS = {"name", "query", "queries", "require", "match_any", "exclude", "grades", "language",
               "min_price", "max_price", "price_alerts", "priority", "sealed_product", "allow_lots",
               "allow_auctions", "allowed_regions", "allow_unknown_region", "all_regions",
               "price_drop_pct", "price_drop_min", "below_market_pct", "below_market_floor",
               "below_ask_pct", "reference_override", "rotate_queries", "max_queries", "exclude_played",
               "price_band_query", "price_band_floor", "api_queries", "catalog", "market", "min_price_named", "photo",
               "mention_below_market_pct"}
_WATCH_LANGS = {"english", "any", "japanese", "chinese", "korean"}
# Numeric settings: a string here ("500", "5%") raises mid-scan.
_NUMERIC_KEYS = ("min_price", "max_price", "price_drop_pct", "price_drop_min", "below_market_pct",
                 "below_market_floor", "below_ask_pct", "mention_below_market_pct")


def _bad_number(v):
    return v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)))


def validate_config(cfg):
    """Print warnings for likely-misconfigured watches. Returns the warning list."""
    warnings = []
    watches = cfg.get("watches", [])
    if not watches:
        warnings.append("no watches configured")
    valid_grades = set(GRADE_LABELS)
    for k in _NUMERIC_KEYS + ("ask_percentile", "ask_min_listings"):
        if _bad_number(cfg.get(k)):
            warnings.append(f"top-level '{k}'={cfg.get(k)!r} must be a number (every scan will fail)")
    if not cfg.get("notify_user") and any(x.get("mention_below_market_pct") for x in [cfg, *watches] if isinstance(x, dict)):
        warnings.append("'mention_below_market_pct' is set, but 'notify_user' isn't: nobody is @mentioned")
    for i, w in enumerate(watches):
        if not isinstance(w, dict):
            warnings.append(f"watch #{i}: must be an object (it is ignored)")
            continue
        tag = w.get("name") or f"watch #{i}"
        try:
            _validate_watch(w, tag, valid_grades, warnings)
        except Exception as e:   # a malformed value must not stop the monitor from starting
            warnings.append(f"{tag}: malformed value ({e!r}) — this watch will likely be skipped")
    _validate_top(cfg, watches, warnings)
    for wmsg in warnings:
        print(f"config warning: {wmsg}", file=sys.stderr)
    return warnings


def _validate_watch(w, tag, valid_grades, warnings):
    if not isinstance(w.get("name"), str) or not w["name"].strip():
        warnings.append(f"{tag}: missing 'name' (watch is skipped every scan)")
    for k in _NUMERIC_KEYS:
        if _bad_number(w.get(k)):
            warnings.append(f"{tag}: '{k}'={w.get(k)!r} must be a number (watch is skipped every scan)")
    if "max_queries" in w and watch_max_queries(w, None) is None:
        warnings.append(f"{tag}: 'max_queries'={w.get('max_queries')!r} must be a whole number >= 1 (ignored)")
    for k in w:
        if not k.startswith("_") and k not in _WATCH_KEYS:
            warnings.append(f"{tag}: unknown key {k!r} is ignored (typo?)")
    lang = w.get("language") or "english"
    # Validate exactly what passes_language sees (.lower() only): an unrecognised value
    # falls through to "keep everything", silently switching the language filter OFF.
    if not isinstance(lang, str) or lang.lower() not in _WATCH_LANGS:
        warnings.append(f"{tag}: language {lang!r} not one of {sorted(_WATCH_LANGS)} — "
                        "treated as 'any' (NO language filter)")
    excl = [t for t in (_norm(e) for e in (w.get("exclude") or []) if isinstance(e, str)) if t]
    excl += _DEFAULT_EXCLUDE_NORM
    for sig in (w.get("match_any") or ([w["require"]] if w.get("require") else [])):
        for cl in (sig if isinstance(sig, (list, tuple)) else []):
            alts = [a for a in (cl if isinstance(cl, (list, tuple)) else [cl]) if isinstance(a, str)]
            live = [_norm(a) for a in alts if _norm(a)]
            if not live:
                # Matching is ASCII-normalised, so a CJK-only clause normalises to ''.
                warnings.append(f"{tag}: clause {cl!r} normalizes to '' (non-ASCII?) — " + (
                    "this signature can never match" if isinstance(cl, (list, tuple))
                    else "the clause is a no-op (matches every title)"))
            elif all(any(e in a for e in excl) for a in live):
                warnings.append(f"{tag}: clause {cl!r} contains an exclude term — this signature can never match")
    if isinstance(w.get("require"), str):
        warnings.append(f"{tag}: 'require' is a string; write it as a list ([{w['require']!r}])")
    _ma = w.get("match_any")
    if _ma is not None and (not isinstance(_ma, (list, tuple)) or any(not isinstance(s, (list, tuple)) for s in _ma)):
        warnings.append(f"{tag}: 'match_any' must be a list of signatures (each a list); a bare string "
                        "signature matches on that one term alone")
    if _bad_number(w.get("price_band_floor")):
        warnings.append(f"{tag}: 'price_band_floor'={w.get('price_band_floor')!r} must be a number "
                        "(the watch gets no price band)")
    named = w.get("min_price_named")
    if named is not None and (not isinstance(named, dict) or named.get("price") is None or _bad_number(named["price"])
                              or not isinstance(named.get("title"), list) or not named["title"]
                              or any(not isinstance(t, str) or not t.strip() for t in named["title"])
                              or w.get("min_price") is None):
        warnings.append(f"{tag}: 'min_price_named' must be {{\"price\": n, \"title\": [words]}} next to a 'min_price' "
                        "(a copy whose title has one of the words may cost less than 'min_price')")
    if not (w.get("queries") or w.get("query")):
        warnings.append(f"{tag}: no 'queries'/'query' to search")
    if not w.get("require") and not w.get("match_any"):
        warnings.append(f"{tag}: no 'require'/'match_any' — would match EVERY search result")
    if not w.get("grades"):
        warnings.append(f"{tag}: no 'grades' — nothing will match")
    for g in w.get("grades", []):
        if g.lower().replace(" ", "") not in valid_grades:
            warnings.append(f"{tag}: unknown grade {g!r}")
    ro = w.get("reference_override")
    if ro is not None:
        if not isinstance(ro, dict):
            warnings.append(f"{tag}: 'reference_override' must be an object")
        else:
            for g, val in ro.items():
                try:
                    float(val)
                except (TypeError, ValueError):
                    warnings.append(f"{tag}: reference_override[{g!r}]={val!r} is not numeric")
    pa = w.get("price_alerts")
    if pa is not None:
        watch_grades = {g.lower().replace(" ", "") for g in w.get("grades", [])}
        if not isinstance(pa, list):
            warnings.append(f"{tag}: 'price_alerts' must be a list")
        else:
            for j, r in enumerate(pa):
                rt = f"{tag}: price_alerts[{j}]"
                if not isinstance(r, dict):
                    warnings.append(f"{rt}: must be an object"); continue
                key = "at_or_below" if r.get("at_or_below") is not None else "below"
                if key == "at_or_below" and r.get("below") is not None:
                    warnings.append(f"{rt}: has both 'below' and 'at_or_below' — 'at_or_below' is used")
                try:
                    float(r.get(key))
                except (TypeError, ValueError):
                    warnings.append(f"{rt}: missing/invalid numeric 'below' (or 'at_or_below')")
                rg = r.get("grade")
                if rg is not None:
                    rgk = rg.lower().replace(" ", "")
                    if rgk not in valid_grades:
                        warnings.append(f"{rt}: unknown grade {rg!r}")
                    elif watch_grades and rgk not in watch_grades:
                        warnings.append(f"{rt}: grade {rg!r} not in this watch's grades (rule can never fire)")
                if not r.get("mention"):
                    warnings.append(f"{rt}: no 'mention' — will alert without an @ping")
                try:
                    lo = price_floor(w)
                    thr = float(r.get(key))
                    if lo is not None and (thr < float(lo) or (key == "below" and thr <= float(lo))):
                        warnings.append(f"{rt}: {key}={r.get(key)} {'<' if key == 'at_or_below' else '<='} "
                                        f"min_price={lo} — can never fire")
                except (TypeError, ValueError):
                    pass
    for r in w.get("allowed_regions", []):
        if canon_region(r) in (None, "OTHER"):
            warnings.append(f"{tag}: unrecognized region {r!r} (use US/CA)")
    aq = w.get("api_queries")
    if aq is not None and (not isinstance(aq, list) or not aq or any(not isinstance(q, str) or not q.strip() for q in aq)):
        warnings.append(f"{tag}: 'api_queries' must be a list of searches")
    for q in (aq if isinstance(aq, list) else []) + (w.get("queries") or []):
        if isinstance(q, str) and q.lower().startswith("epid:") and not (q in (aq or []) and is_epid_query(q)):
            warnings.append(f"{tag}: {q!r}: a catalogue-number search belongs in 'api_queries' and is written "
                            "'epid:123', 'epid:123 raw' or 'epid:123 grade:10|9.5'")
    cat = w.get("catalog")
    if cat is not None:
        good = isinstance(cat, dict)
        if not good or not cat.get("epids") or any(not str(e).isdigit() for e in cat["epids"]) or isinstance(cat["epids"], str):
            warnings.append(f"{tag}: 'catalog' needs \"epids\", a list of eBay catalogue numbers")
        if not good or not isinstance(cat.get("title"), list) or not cat["title"]:
            warnings.append(f"{tag}: 'catalog' needs \"title\", the words a title must still have (it is ignored without)")
        if good and cat.get("number") is not None and not str(cat["number"]).isdigit():
            warnings.append(f"{tag}: 'catalog' \"number\"={cat['number']!r} must be the card's own number, digits only")
        if good and (_bad_number(cat.get("min_price")) or not isinstance(cat.get("not", []), list)):
            warnings.append(f"{tag}: 'catalog' \"min_price\" must be a number and \"not\" a list")
        for k in cat if good else ():
            if k not in ("epids", "title", "number", "not", "min_price") and not k.startswith("_"):
                warnings.append(f"{tag}: 'catalog': unknown key {k!r} is ignored (typo?)")
    if w.get("market") is not None and not market.well_formed(w["market"]):
        warnings.append(f"{tag}: 'market' must be {{\"tcgplayer\": \"category/group/product\", \"printings\": {{\"Holofoil\": "
                        "\"<TCG Price Lookup id>\"}} (without it, prices are compared with what others ask)")


def _validate_api(cfg, watches, warnings):
    """Settings and searches for eBay's official API (used once its keys are set)."""
    own = cfg.get("api")
    if own is not None and not isinstance(own, dict):
        warnings.append("top-level 'api' must be an object (it is ignored)")
        own = None
    for k, v in (own or {}).items():
        if k.startswith("_"):
            continue
        if k not in API_DEFAULTS:
            warnings.append(f"api: unknown key {k!r} is ignored (typo?)")
        elif _bad_number(v) or v is None or v < 0:
            warnings.append(f"api: '{k}'={v!r} must be a number >= 0")
        elif k in ("quiet_from_hour", "quiet_to_hour") and v not in range(24):
            warnings.append(f"api: '{k}'={v!r} must be a full hour from 0 to 23 (US Pacific)")
    given = [k for k in ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET") if os.environ.get(k, "").strip()]
    if len(given) == 1:
        warnings.append(f"only {given[0]} is set: eBay's API needs both keys, so it stays off")
    searches = [(w.get("name"), q) for w in watches for q in (w.get("api_queries") or watch_queries(w))]
    searches += [(w.get("name"), w["price_band_query"]) for w in watches if w.get("price_band_query")]
    searches += [(f"sweep #{i}", sw.get("api_query") or sw.get("query")) for i, sw in enumerate(cfg.get("sweeps") or [])
                 if isinstance(sw, dict)]
    for tag, q in searches:
        if isinstance(q, str) and len(q) > API_QUERY_CHARS:
            warnings.append(f"{tag}: search {q[:40]!r}... is {len(q)} characters; eBay's API cuts it at {API_QUERY_CHARS}")


def _validate_photos(watches, warnings):
    """A card's "photo" settings: with a typo there, only its titles would be recognised."""
    given = [(w.get("name"), w["photo"]) for w in watches if "photo" in w]
    try:                                       # (the pictures' names can be read without the packages)
        with zipfile.ZipFile(os.path.join(HERE, "photo_refs.npz")) as z:
            known = {n.split("/")[0] for n in z.namelist()}
    except (OSError, zipfile.BadZipFile):
        known = set()
        if given:
            warnings.append("photo_refs.npz can't be read: listings are recognised by their titles only")
    for tag, p in given:
        if not isinstance(p, dict) or not p.get("art") or not isinstance(p.get("number"), str):
            warnings.append(f"{tag}: 'photo' needs \"art\" (from photo_refs.npz) and \"number\" (as printed on the card, in quotes)")
            continue
        for key in p["art"] if isinstance(p["art"], list) else [p["art"]]:
            if known and key not in known:
                warnings.append(f"{tag}: 'photo': no artwork {key!r} in photo_refs.npz (see tools/photo_refs.py)")
        if p.get("language", "english") not in ("english", "japanese"):
            warnings.append(f"{tag}: 'photo': language {p['language']!r} must be english or japanese")
        for k in p:
            if k not in ("art", "number", "language", "strict", "unique", "label", "border", "not") and not k.startswith("_"):
                warnings.append(f"{tag}: 'photo': unknown key {k!r} is ignored (typo?)")


def _validate_target_searches(cfg, watches, warnings):
    """"target_searches": a typo would leave a price target to the slow searches without a word."""
    searches = cfg.get("target_searches")
    if searches is None:
        return
    if not isinstance(searches, list):
        warnings.append("top-level 'target_searches' must be a list (it is ignored)")
        return
    wmap, covered = {w.get("name"): w for w in watches}, set()
    for i, search in enumerate(searches):
        tag = f"target search #{i}"
        if not isinstance(search, dict):
            warnings.append(f"{tag}: must be an object (it is ignored)")
            continue
        names, words = search.get("card_names"), search.get("words")
        if not isinstance(names, list) or not names or any(not isinstance(n, str) or not n.strip() or re.search(r"[{}|,]", n) for n in names):
            warnings.append(f"{tag}: needs \"card_names\", a list of card names as eBay's item details have them (without {{ }} | ,)")
        if words is not None and (not isinstance(words, str) or len(words) > API_QUERY_CHARS or words.count("(") != words.count(")")):
            warnings.append(f"{tag}: 'words'={words!r} must be search words, at most {API_QUERY_CHARS} characters, parentheses paired")
        if _bad_number(search.get("max_price")):
            warnings.append(f"{tag}: 'max_price'={search['max_price']!r} must be a number (it is ignored)")
        for k in search:
            if k not in ("watches", "card_names", "words", "max_price", "grade") and not k.startswith("_"):
                warnings.append(f"{tag}: unknown key {k!r} is ignored (typo?)")
        task = target_task(search, wmap, 60.0)
        if not isinstance(search.get("watches"), list):
            warnings.append(f"{tag}: needs \"watches\", a list of watch names")
        for n in search["watches"] if isinstance(search.get("watches"), list) else ():
            if not isinstance(n, str) or n not in wmap:
                warnings.append(f"{tag}: unknown watch {n!r} (typo? it is not covered)")
            elif not task or n not in task["watches"]:
                warnings.append(f"{tag}: {n!r} has no price target for {search.get('grade') or 'psa10'} (it is not covered)")
        covered |= set(task["watches"]) if task else set()
    slow = [w.get("name") for w in watches if parse_price_alerts(w) and w.get("name") not in covered]
    if slow:
        print(f"config info: {len(slow)} price target(s) in no target search (price cuts are looked for every "
              f"{float(cfg.get('price_band_interval_seconds') or 0) / 60:.0f} min), e.g. {slow[0]!r}")


def _validate_top(cfg, watches, warnings):
    """Whole-config checks (never raises: they only produce warnings)."""
    watches = [w for w in watches if isinstance(w, dict)]
    try:
        _validate_api(cfg, watches, warnings)
        _validate_target_searches(cfg, watches, warnings)
        _validate_photos(watches, warnings)
        mq = cfg.get("max_queries_per_watch")
        if mq and not _bad_number(mq) and int(mq) < 2:
            for w in watches:
                if w.get("rotate_queries"):
                    warnings.append(f"{w.get('name')}: rotate_queries needs max_queries_per_watch >= 2 "
                                    "(queries[0] is pinned and the asking reference is computed from it)")
        if mq and not _bad_number(mq):
            # Informational (a deliberate rate cap, not a mistake): fixed-window watches never
            # search queries[cap:]; "rotate_queries" cycles them through the last slot instead.
            dead = [w.get("name") or f"#{i}" for i, w in enumerate(watches) if isinstance(w, dict)
                    and not w.get("rotate_queries") and isinstance(watch_queries(w), (list, tuple))
                    and len(watch_queries(w)) > watch_max_queries(w, int(mq))]
            if dead:
                print(f"config info: {len(dead)} fixed-window watch(es) have more queries than "
                      f"max_queries_per_watch={mq}; their queries[{mq}:] are never searched "
                      f"(e.g. {dead[0]!r}). Set \"rotate_queries\": true to cycle them.")
        for r in cfg.get("allowed_regions", []):
            if canon_region(r) in (None, "OTHER"):
                warnings.append(f"top-level allowed_regions: unrecognized region {r!r}")
        # Grouped sweeps: each must name real watches (a typo silently drops coverage).
        names = {w.get("name") for w in watches}
        covered = set()
        sweeps = cfg.get("sweeps") or []
        if not isinstance(sweeps, list):
            warnings.append("top-level 'sweeps' must be a list (it is ignored)")
            sweeps = []
        for i, sw in enumerate(sweeps):
            tag = f"sweep #{i}"
            if not isinstance(sw, dict) or not isinstance(sw.get("query"), str) or not sw["query"].strip():
                warnings.append(f"{tag}: needs a non-empty 'query' (it is ignored)")
                continue
            if _bad_number(sw.get("per_page")):
                warnings.append(f"{tag}: per_page={sw.get('per_page')!r} must be a number")
            if sw["query"].count("(") != sw["query"].count(")"):
                warnings.append(f"{tag} {sw['query']!r}: unbalanced parentheses")
            for grp in re.findall(r"\(([^()]*)\)", sw["query"]):
                if len([a for a in grp.split(",") if a.strip()]) > 10:   # measured: 10 ok, 12 -> 0 results
                    warnings.append(f"{tag} {sw['query']!r}: more than 10 OR alternatives in one group "
                                    "(eBay then returns no results) — split it")
            for n in sw.get("watches") or []:
                if n in names:
                    covered.add(n)
                else:
                    warnings.append(f"{tag} {sw['query']!r}: unknown watch {n!r} (typo? it is not covered)")
        if sweeps:
            uncovered = [w.get("name") for w in watches if w.get("name") not in covered]
            if uncovered:
                print(f"config info: {len(uncovered)} watch(es) in no sweep (checked only by full passes), "
                      f"e.g. {uncovered[0]!r}")
        for k in ("sweep_interval_seconds", "sweep_priority_interval_seconds", "price_band_interval_seconds"):
            if _bad_number(cfg.get(k)):
                warnings.append(f"top-level '{k}'={cfg.get(k)!r} must be a number")
        # Scan-aggressiveness guard. eBay rate-blocks on request BURSTS/volume: a sustained,
        # smoothly-spaced ~27 req/min tested safe, but ~38/min — and concurrent bursts even at a
        # lower average — got the CI runner soft-blocked (0 matches -> HEALTH DOWN). Warn before
        # that state can be silently re-introduced by cranking the cadence or concurrency.
        try:
            effq = int(cfg.get("max_queries_per_watch") or max(
                (len(w.get("queries") or ([w["query"]] if w.get("query") else [])) for w in watches),
                default=1))
            poll = float(cfg.get("poll_interval_seconds", 300)) or 300
            prio = float(cfg.get("priority_interval_seconds", 120)) or 120
            npri = sum(1 for w in watches if w.get("price_alerts") or w.get("priority"))
            avg_rate = len(watches) * effq * 60.0 / poll + npri * effq * 60.0 / prio
            workers = int(cfg.get("scan_workers", 1))
            min_int = float(cfg.get("min_request_interval_seconds", 0) or 0)
            if min_int > 0:   # the global throttle caps the real rate however short the
                # intervals are: one request per min_int seconds (+10% average jitter)
                avg_rate = min(avg_rate, 60.0 / (min_int * 1.1))
            if avg_rate > 30:
                warnings.append(f"scan rate ~{avg_rate:.0f} req/min may trip eBay's rate block "
                                "(sustained ~27/min tested safe) — raise poll/priority interval or lower max_queries_per_watch")
            if workers > 1 and min_int < 1.0:
                warnings.append(f"scan_workers={workers} with min_request_interval_seconds={min_int} allows request BURSTS "
                                "(these block eBay even at low average rate) — set scan_workers:1 or min_request_interval_seconds>=1.5")
        except Exception:
            pass
    except Exception as e:
        warnings.append(f"config check error ({e!r})")


# --- CI runner geography / block rerolls -------------------------------------------------
# eBay localizes results by the viewer's IP. GitHub sometimes places the hosted runner outside
# the US (seen: Azure 'mexicocentral'), and eBay then serves a local-buyer page (different
# items, no US "Located in") -> the US/CA region gate matches NOTHING for the whole job
# ("N scraped but 0 matched" health alerts; every US-region runner was fine). A job can't
# change its IP, but a NEW job usually lands on a different runner, so with --reroll-exit the
# loop exits with EXIT_REROLL and the workflow requeues itself. A persisted budget stops an
# endless requeue loop when the cause is NOT the runner (eBay outage, layout change).
EXIT_REROLL = 75
MAX_REROLLS = 3                    # consecutive rerolls before giving up on rerolling
REROLL_RESET_HOURS = 6             # a reroll older than this no longer counts
BROKEN_FULL_SCANS_TO_REROLL = 2    # consecutive broken full scans on one runner


def _notify_scans_failing(cfg, err):
    """One Discord notice that scans keep raising (stderr in CI is invisible)."""
    webhook = os.environ.get("DISCORD_WEBHOOK_URL") or cfg.get("discord_webhook_url", "")
    if not webhook or webhook.startswith("PASTE_"):
        return
    try:
        send_simple_discord(webhook, "⚠️ eBay monitor: scans failing",
                            f"Scans keep failing ({err!r}), so alerts can't fire until this is fixed. "
                            "See the GitHub Actions log.", 0xB71C1C, mention=cfg.get("notify_user"))
    except Exception as e:
        print(f"scan-failure notice failed: {e}", file=sys.stderr)


def egress_country(timeout=8):
    """ISO country code of this machine's public egress IP (Cloudflare's trace), or None."""
    try:
        r = requests.get("https://www.cloudflare.com/cdn-cgi/trace", timeout=timeout)
        mm = re.search(r"^loc=([A-Z]{2})\s*$", r.text or "", re.MULTILINE)
        return mm.group(1) if mm else None
    except Exception as e:
        print(f"egress country check failed (continuing): {e}", file=sys.stderr)
        return None


def _reroll_state(conn):
    try:
        st = json.loads(meta_get(conn, "reroll_state", "") or "{}")
    except Exception:
        st = {}
    try:
        if st.get("last") and datetime.now(timezone.utc) - datetime.fromisoformat(st["last"]) \
                > timedelta(hours=REROLL_RESET_HOURS):
            st = {}
    except Exception:
        st = {}
    return st


def request_reroll(conn, reason):
    """Record a reroll and return True if the budget allows one (caller then exits 75)."""
    st = _reroll_state(conn)
    streak = int(st.get("streak", 0))
    if streak >= MAX_REROLLS:
        print(f"reroll wanted ({reason}) but {streak} consecutive rerolls already — continuing on "
              "this runner (the cause is probably not the runner).", file=sys.stderr)
        return False
    meta_set(conn, "reroll_state", json.dumps({
        "streak": streak + 1, "last": datetime.now(timezone.utc).isoformat(), "reason": reason}))
    print(f"REROLL {streak + 1}/{MAX_REROLLS}: {reason} — exiting so the workflow requeues on a "
          "fresh runner.", file=sys.stderr)
    return True


def clear_reroll(conn):
    if _reroll_state(conn).get("streak"):
        meta_set(conn, "reroll_state", json.dumps({}))


def _workflow_output(name, value):
    """Set an output of the running GitHub Actions step (nothing outside Actions)."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{name}={value}\n")
        except OSError as e:
            print(f"could not set the step output {name}: {e}", file=sys.stderr)


def _started_by_hand():
    """Did a person press "Run workflow"? (The monitor's own requeue runs as github-actions[bot].)"""
    return (os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and not os.environ.get("GITHUB_ACTOR", "").endswith("[bot]"))


def main():
    ap = argparse.ArgumentParser(description="eBay -> Discord new listing monitor")
    ap.add_argument("--once", action="store_true", help="single pass then exit")
    ap.add_argument("--dry-run", action="store_true", help="scan + print, send nothing, record nothing")
    ap.add_argument("--notify-existing", action="store_true",
                    help="on a watch's first run, alert for listings already up (default: seed silently)")
    ap.add_argument("--reseed", action="store_true",
                    help="mark all current matches as seen without alerting (run after broadening "
                         "filters/queries so already-listed items don't flood you)")
    ap.add_argument("--loop-for-minutes", type=float, default=None, metavar="N",
                    help="scan repeatedly for N minutes then exit. Lets one scheduled CI run "
                         "cover many scans, since GitHub delays '*/5' cron triggers to ~90min apart.")
    ap.add_argument("--reroll-exit", action="store_true",
                    help=f"CI: with --loop-for-minutes, exit with code {EXIT_REROLL} (the workflow then "
                         "requeues on a fresh runner) when this runner's egress country is not in "
                         "config 'egress_countries' (default [\"US\"]) or full scans keep coming back broken.")
    args = ap.parse_args()

    enable_file_logging()
    cfg = effective_config(load_config())
    try:
        validate_config(cfg)
    except Exception as e:   # validation is advisory; never let it stop the monitor
        print(f"config validation error (continuing): {e!r}", file=sys.stderr)
    # A non-object entry (e.g. a mis-pasted string) would crash every scan: ignore it.
    cfg["watches"] = [w for w in (cfg.get("watches") or []) if isinstance(w, dict)]
    conn = db_connect()
    if api_enabled():
        api_sync_quota(conn, cfg)

    if args.once or args.dry_run or args.reseed:
        scan_once(cfg, conn, dry_run=args.dry_run,
                  notify_existing=args.notify_existing, reseed=args.reseed)
        return

    interval = poll = int(cfg.get("poll_interval_seconds", 300))
    # Fast tier: between full scans, rescan just the priority (price-target) watches every
    # `priority_interval_seconds` so under-target deals ping sooner. 0/absent disables it.
    prio_interval = int(cfg.get("priority_interval_seconds", 0) or 0)
    prio = priority_watches(cfg) if prio_interval > 0 else []
    prio_cfg = {**cfg, "watches": prio} if prio else None

    if args.loop_for_minutes is not None:
        # Bounded loop for scheduled/CI use: keep scanning until the budget is spent,
        # then exit cleanly so the caller can persist state. Always runs at least one
        # full pass, and never starts a FULL pass it can't finish inside the window.
        # A block outlasts a segment: start from what the last one found. The runner's country only
        # matters for a search that goes out now, and not to the API.
        restore_block(conn, probe_now=_started_by_hand())
        reroll_exit = args.reroll_exit and not api_enabled()
        if reroll_exit and not (ebay_blocked() and time.monotonic() < EBAY_BLOCK["next_probe"]):
            allowed = {str(c).upper() for c in (cfg.get("egress_countries") or ["US"])}
            EGRESS["country"] = egress_country()
            print(f"runner egress country: {EGRESS['country'] or 'unknown'} (allowed: {sorted(allowed)})")
            if EGRESS["country"] and EGRESS["country"] not in allowed and request_reroll(
                    conn, f"runner egress is {EGRESS['country']}, eBay would serve a non-US-buyer page"):
                sys.exit(EXIT_REROLL)
        # No webhook in CI (a deleted/renamed/emptied secret): every alert would be printed and
        # recorded as sent, the run would stay green and requeue, and nobody would ever be told.
        _hook = os.environ.get("DISCORD_WEBHOOK_URL") or cfg.get("discord_webhook_url", "")
        if not _hook or _hook.startswith("PASTE_"):
            print("No Discord webhook configured (DISCORD_WEBHOOK_URL is empty): alerts would be recorded "
                  "as sent without being delivered. Set the secret; not scanning.", file=sys.stderr)
            sys.exit(1)
        deadline = time.monotonic() + args.loop_for_minutes * 60
        PASS_STOP["at"] = deadline + PASS_OVERRUN_SECONDS
        last_full = None
        last_full_dur = prio_dur = 0.0
        if (api_enabled() and API["last_full"] and not _started_by_hand()
                and meta_get(conn, "health", "ok") == "ok"):      # (a DOWN: look at once if it's over)
            last_full = time.monotonic() - max(0.0, (datetime.now(timezone.utc) - API["last_full"]).total_seconds())

        def full_pass_room():
            """Seconds a full pass needs before the segment ends (the API's interval is far longer)."""
            return max(600.0 if api_enabled() else interval, last_full_dur)
        PRIO_CLOCK["at"] = None
        TASK_CLOCK.clear()
        SWEEP_STATE.clear()
        BAND_TURNS.clear()
        TARGET_SEEN.clear()
        TARGET_FAILS.clear()
        TARGET_HOLD.clear()
        photo_start(cfg, conn)
        full_starts = []
        full_passes = prio_passes = task_scans = clean_fulls = fail_streak = 0
        bad_fulls = 0
        reroll = False
        while True:
            now = time.monotonic()
            # eBay is refusing every search: nothing can run until the next probe is due. (Without
            # this the loop would spin through passes whose searches are all skipped.)
            if ebay_blocked() and now < EBAY_BLOCK["next_probe"]:
                if block_parked() or deadline - EBAY_BLOCK["next_probe"] < 15.0:
                    if EBAY_BLOCK.get("reason") == "quota":   # it ends at a known time: sit the
                        time.sleep(max(0.0, deadline - now))   # segment out, not in empty requeues
                    break
                time.sleep(EBAY_BLOCK["next_probe"] - now)
                continue
            task_list = scan_tasks(cfg)   # sweeps / price bands...: run inside full passes, and between them
            set_api_pace(cfg, task_list)
            interval = poll * API["pace"] * api_slowdown()
            due_full = last_full is None or (now - last_full) >= interval
            # Only start a full pass that can finish inside the window: the last pass's real
            # duration (minutes, with the priority rounds inside it) can exceed the interval.
            can_full = last_full is None or (deadline - now) >= full_pass_room()
            if due_full and can_full and api_enabled() and api_calls_left() < calls_for_full_pass(cfg, task_list):
                print("too few API calls left today for a full pass: only the fast searches run.", file=sys.stderr)
                last_full, due_full = now, False
            due_prio = bool(prio_cfg) and (PRIO_CLOCK["at"] is None or now - PRIO_CLOCK["at"] >= prio_interval)
            due_task = any(task_due(t, now) for t in task_list) or bool(PHOTO["check"] and PHOTO["check"].ready())
            try:
                if due_full and can_full:
                    full_starts.append(now)
                    LAST_SCAN.clear()
                    try:
                        scan_once(cfg, conn, notify_existing=args.notify_existing)
                    finally:   # a FAILED full pass still waits the full interval (else a
                               # persistent error re-runs the whole scrape back to back)
                        last_full = time.monotonic(); full_passes += 1
                        last_full_dur = last_full - now
                    clean_fulls += 1
                    if (reroll_exit and LAST_SCAN and not LAST_SCAN.get("errored")
                            and not LAST_SCAN.get("blocked")):
                        if LAST_SCAN.get("broken"):
                            bad_fulls += 1
                            if bad_fulls >= BROKEN_FULL_SCANS_TO_REROLL and request_reroll(
                                    conn, f"{bad_fulls} consecutive broken full scans on this runner "
                                          f"({LAST_SCAN.get('scraped')} scraped, 0 matched; "
                                          f"{LAST_SCAN.get('diag') or 'no diagnosis'})"):
                                reroll = True
                        else:
                            bad_fulls = 0
                            clear_reroll(conn)
                elif due_prio:
                    try:
                        scan_once(prio_cfg, conn, notify_existing=args.notify_existing, full_scan=False)
                    finally:   # a failed priority pass waits its interval too (no tight retry loop)
                        PRIO_CLOCK["at"] = time.monotonic(); prio_passes += 1
                        prio_dur = PRIO_CLOCK["at"] - now
                elif due_task:   # each task stamps TASK_CLOCK as it starts: no tight retry loop
                    task_scans += 1
                    scan_once(cfg, conn, notify_existing=args.notify_existing, full_scan=False, tasks_only=True)
                fail_streak = 0
            except Exception as e:
                # A pass that raises skips its own health check, so say so once it isn't a one-off.
                fail_streak += 1
                print(f"scan error: {e!r}", file=sys.stderr)
                if fail_streak == 2:
                    _notify_scans_failing(cfg, e)
                # A pass that raises at once (a bad top-level config value, a DB error) must not
                # spin: with poll_interval_seconds 0 it re-ran back to back, tens of thousands of
                # failed passes a second (GBs of 'scan error' lines per segment). Back off, longer
                # each time in a row.
                backoff = min(300.0, 15.0 * fail_streak)
                if deadline - time.monotonic() <= backoff:
                    break
                time.sleep(backoff)
            if reroll or WEBHOOK_DEAD["status"]:
                break
            # Sleep only until the next pass is due. No fixed tick: the request throttle already
            # paces eBay, so idle time between passes would only add alert latency.
            now = time.monotonic()
            wake = []
            if last_full is not None:
                at = max(now, last_full + interval)
                if deadline - at >= full_pass_room():
                    wake.append(at)
            if prio_cfg:
                at = max(now, (PRIO_CLOCK["at"] or now) + prio_interval)
                if deadline - at >= max(prio_dur, 30.0):
                    wake.append(at)
            for t in task_list:
                at = max(now, (TASK_CLOCK.get(t["key"]) or now) + task_every(t))
                if deadline - at >= 15.0:
                    wake.append(at)
            if not wake:
                break             # nothing more fits in this window
            if PHOTO["check"]:
                PHOTO["check"].wait(min(wake) - now)      # (a photo that has been looked at isn't kept waiting)
            else:
                time.sleep(min(wake) - now)
        PASS_STOP["at"] = None
        if PHOTO["check"] or PHOTO["stats"]:
            print(f"photo check: {dict(PHOTO['stats'])}" + (f" ({PHOTO['check'].speed()})" if PHOTO["check"] else ""))
            if PHOTO["check"]:
                PHOTO["check"].close()
        print(f"loop finished: {full_passes + prio_passes + task_scans} pass(es) ({full_passes} full, "
              f"{prio_passes} priority, {task_scans} sweep/band-only) over {args.loop_for_minutes:g} min.")
        if len(full_starts) > 1:
            gaps = [b - a for a, b in zip(full_starts, full_starts[1:])]
            print(f"effective full-pass cadence: ~{sum(gaps) / len(gaps):.0f}s start-to-start "
                  f"(a full pass's duration + poll_interval_seconds={poll}, which counts from its END)")
        if reroll:
            sys.exit(EXIT_REROLL)
        if block_parked():
            _workflow_output("parked", "1")     # monitor.yml: no segment 2, no successor
            wait = (EBAY_BLOCK["next_probe"] - time.monotonic()) / 3600
            print(f"parked: eBay has refused every search since {EBAY_BLOCK['since']:%Y-%m-%d}. The first run that "
                  f"starts more than {max(0.0, wait):.1f} h from now checks again.")
        # Fail the run (so it isn't requeued and the watchdog / GitHub report it) when nothing
        # can alert: Discord rejects the webhook, or every full pass raised.
        if WEBHOOK_DEAD["status"]:
            print(f"Discord rejected the webhook (HTTP {WEBHOOK_DEAD['status']}): no alert can be "
                  "delivered. Fix the DISCORD_WEBHOOK_URL secret.", file=sys.stderr)
            sys.exit(1)
        if full_passes and not clean_fulls:
            print(f"all {full_passes} full pass(es) raised (see 'scan error' above).", file=sys.stderr)
            sys.exit(1)
        return

    print(f"Starting eBay monitor. Interval={interval}s. Watches={[w.get('name') for w in cfg['watches']]}")
    while True:
        try:
            scan_once(cfg, conn, notify_existing=args.notify_existing)
        except Exception as e:
            print(f"scan error: {e}", file=sys.stderr)
            time.sleep(max(interval, 30))   # never retry a failing pass back to back
            continue
        time.sleep(interval)


if __name__ == "__main__":
    main()
