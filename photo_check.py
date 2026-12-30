"""Recognise a watched card in a listing's photo, for listings whose title doesn't name it ("mew psa 10").

1. Is the card's artwork in the photo? Features (SIFT) of the picture part of the card, stored as numbers in
   photo_refs.npz (made by tools/photo_refs.py), have to agree on one placement of the card in the photo and to
   cover most of the picture.
2. Which print is it? Other languages and reprints carry the same artwork, so the slab's label (right above the
   card) or the bottom of a raw card is read (RapidOCR): the card number, the language and, on a slab, the grade.

Everything runs on this machine; nothing but eBay's picture itself is loaded. Optional: without the packages in
requirements-photo.txt the monitor works as before, only without photos (see why_off). Nothing here raises for a
picture that can't be loaded or read: the answer then says so.
"""

import os
import re
import threading
import time
import unicodedata
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import requests

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")       # (numpy's:) several photos at a time, one core each
try:
    import cv2
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR
except Exception as _e:              # not installed, or a system library is missing
    cv2 = None
    _MISSING = f"{type(_e).__name__}: {_e}"
else:
    _MISSING = ""

HERE = os.path.dirname(os.path.abspath(__file__))
REFS_PATH = os.path.join(HERE, "photo_refs.npz")

LOOK_SIZE = 640          # pixels of the photo's longer side for step 1 (eBay serves this size)
READ_SIZE = 1600         # ...and for step 2: the small print
FEATURES = 2500          # features taken from a photo
GRID = (6, 4)            # the artwork is divided into 6 x 4 cells to see how much of it was found
MIN_POINTS, MIN_CELLS = 12, 7         # the artwork may be there: the text decides (measured, see README "Photo check")
SURE_POINTS, SURE_CELLS = 30, 10      # ...beyond doubt: enough when the number can't be read
MIN_CARD = 0.2           # the card's height as a share of the photo's: smaller = a binder page or a pile
YELLOW, COLOURS = 0.3, 28     # a foil border: less yellow than this, and hues spread wider than this
GOLD, PATTERN = 0.4, 0.55     # a gold-coloured copy: more golden than this, and colours that follow the real card's less than this
PHOTO_HOST = re.compile(r"https://i\.ebayimg\.com/", re.IGNORECASE)

_SESSION = requests.Session()
_SESSION.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=8))
_LOCAL = threading.local()


def why_off(path=REFS_PATH):
    """"" when photos can be checked, else what is missing."""
    return _MISSING or ("" if os.path.exists(path) else f"{os.path.basename(path)} is missing")


# --- step 1: the artwork ------------------------------------------------------------------------------------------

def _sift(n=FEATURES):
    made = _LOCAL.__dict__.setdefault("sift", {})
    if n not in made:
        cv2.setNumThreads(1)
        made[n] = cv2.SIFT_create(nfeatures=n)
    return made[n]


def _root(desc):
    """RootSIFT: compares better than the plain features."""
    desc = desc.astype(np.float32)
    return np.sqrt(desc / (desc.sum(axis=1, keepdims=True) + 1e-7))


def features(img, longest=LOOK_SIZE, n=FEATURES):
    """(positions in the photo's own pixels, descriptors) or None for a picture without detail."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    f = longest / max(gray.shape[:2])
    if f < 1:
        gray = cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    points, desc = _sift(n).detectAndCompute(gray, None)
    if desc is None or len(points) < 8:
        return None
    return np.float32([p.pt for p in points]) / min(f, 1.0), _root(desc)


def load_refs(path=REFS_PATH):
    """{key: {"points", "desc", "size": (height, width), "box": the artwork's place, in card widths / heights, "tint":
    the whole card's colours (see tint) or None}}"""
    out = {}
    with np.load(path) as z:
        for key in sorted({n.split("/")[0] for n in z.files}):
            h, w = (int(x) for x in z[f"{key}/size"])
            out[key] = {"points": z[f"{key}/points"].astype(np.float32), "desc": _root(z[f"{key}/desc"]),
                        "size": (h, w), "box": tuple(float(x) for x in z[f"{key}/box"]),
                        "tint": z[f"{key}/tint"].astype(np.float32) if f"{key}/tint" in z.files else None}
    return out


def alike(a, b):
    """The features of `a` that clearly have one counterpart in `b` (nearer than 0.8 of the distance to the second
    nearest) -> (their positions in a, the counterparts' in b). Their length is 1, so a product gives all distances:
    squared, 2 - 2 x."""
    near, rows = a @ b.T, np.arange(len(a))
    best = near.argmax(axis=1)
    first = near[rows, best]
    near[rows, best] = -1.0
    clear = np.nonzero(1.0 - first < 0.64 * (1.0 - near.max(axis=1)))[0]
    return clear, best[clear]


def place(ref, feats, shape):
    """Where the card lies in the photo: {"points": features that agree, "cells": of the artwork found, "H": card ->
    photo, "height": the card's height as a share of the photo's}, or None when the artwork isn't there."""
    if feats is None:
        return None
    ours, theirs = alike(ref["desc"], feats[1])
    if len(ours) < 8:
        return None
    a, b = ref["points"][ours], feats[0][theirs]
    H, ok = cv2.findHomography(a, b, cv2.RANSAC, max(shape[:2]) * 0.0095)
    if H is None:
        return None
    ok = ok.ravel().astype(bool)
    h, w = ref["size"]
    x0, y0, x1, y1 = ref["box"]
    cells = {(int((x / w - x0) / (x1 - x0) * GRID[0]), int((y / h - y0) / (y1 - y0) * GRID[1])) for x, y in a[ok]}
    c = cv2.perspectiveTransform(np.float32([[[0, 0], [w, 0], [w, h], [0, h]]]), H)[0]
    sides = [float(np.linalg.norm(c[i] - c[(i + 1) % 4])) for i in range(4)]
    long_, wide = (sides[1] + sides[3]) / 2, (sides[0] + sides[2]) / 2
    if not cv2.isContourConvex(c.reshape(-1, 1, 2)) or cv2.contourArea(c, oriented=True) <= 0 or not 0.45 < wide / max(long_, 1.0) < 1.1:
        return None                                    # folded, mirrored or squashed: no card lies like that
    return {"points": int(ok.sum()), "cells": len(cells), "H": H, "height": long_ / max(shape[:2])}


def there(p):
    return bool(p) and p["points"] >= MIN_POINTS and p["cells"] >= MIN_CELLS and p["height"] >= MIN_CARD


def apart(ref, p, other, q):
    """Do two artworks lie in different places of the photo (more than half a card from each other)?"""
    (x, y), (u, v) = (cv2.perspectiveTransform(np.float32([[[r["size"][1] / 2, r["size"][0] / 2]]]), f["H"])[0][0] for r, f in ((ref, p), (other, q)))
    side = np.linalg.norm(np.subtract(*cv2.perspectiveTransform(np.float32([[[0, 0], [0, ref["size"][0]]]]), p["H"])[0]))      # its height
    return bool(np.hypot(x - u, y - v) > side / 2)


# --- step 2: the small print --------------------------------------------------------------------------------------

def _reader():
    if not hasattr(_LOCAL, "ocr"):       # (line by line: in a batch, every line is padded to the longest one's width)
        _LOCAL.ocr = RapidOCR(intra_op_num_threads=getattr(_LOCAL, "threads", 1), inter_op_num_threads=1,
                              det_limit_type="max", det_limit_side_len=960, rec_batch_num=1)
    return _LOCAL.ocr


def read_part(img, H, size, box, width):
    """The lines of text in one part of the photo: `box` (left, top, right, bottom) in card widths / heights, seen
    straight on. The slab's label lies above the card: negative heights."""
    h, w = size
    x0, y0, x1, y1 = box[0] * w, box[1] * h, box[2] * w, box[3] * h
    f = width / (x1 - x0)
    to_part = np.array([[f, 0, -x0 * f], [0, f, -y0 * f], [0, 0, 1.0]]) @ np.linalg.inv(H)
    part = cv2.warpPerspective(img, to_part, (int(width), int((y1 - y0) * f)), flags=cv2.INTER_CUBIC,
                               borderValue=(255, 255, 255))
    found, _ = _reader()(part, use_cls=False)
    return [str(t[1]).strip() for t in found or [] if str(t[1]).strip()]


def straight(img, H, size, wide, high):
    """The card cut out of the photo, seen straight on."""
    h, w = size
    return cv2.warpPerspective(img, np.diag([wide / w, high / h, 1.0]) @ np.linalg.inv(H), (wide, high), flags=cv2.INTER_AREA)


def tint(card):
    """The colours of a whole card (without its brightness: Lab's a and b) in 8 rows of 6 cells."""
    card = cv2.resize(card, (150, 210), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(cv2.resize(card.astype(np.float32) / 255, (6, 8), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2LAB)[:, :, 1:]


def golden(img, H, ref):
    """Is this a gold-coloured copy? They are sold as the real card, some with its number on them, and the artwork's
    shapes are the same. Mostly golden AND not in the pattern of the real card's colours: of 1,662 photos of all 43 cards
    these were the ten such copies and nothing else (2026-12-30). One alone isn't enough: some real cards are golden, and
    glare or coloured light changes the pattern."""
    if ref.get("tint") is None:
        return False
    card = straight(img, H, ref["size"], 150, 210)
    hue, colour, light = cv2.cvtColor(card, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(int).T
    if ((hue >= 12) & (hue <= 34) & (colour >= 70) & (light >= 60)).mean() < GOLD:
        return False
    a, b = (x.reshape(-1, 2) - x.reshape(-1, 2).mean(axis=0) for x in (tint(card), ref["tint"]))
    return bool((a * b).sum() < PATTERN * np.sqrt((a ** 2).sum() * (b ** 2).sum()))


def foil_border(img, H, size):
    """Is the card's border foil (a reverse holo of 2002) instead of yellow? None: neither, in odd light."""
    wide, high = 300, int(300 * size[0] / size[1])
    card = straight(img, H, size, wide, high)
    border = np.zeros((high, wide), bool)
    border[5:-5, 5:-5] = True
    border[12:-12, 12:-12] = False
    hue, colour, light = cv2.cvtColor(card, cv2.COLOR_BGR2HSV)[border].astype(int).T
    if ((hue >= 18) & (hue <= 34) & (colour >= 90) & (light >= 80)).mean() >= YELLOW:
        return False
    return True if hue.std() >= COLOURS else None


LABEL, FOOT, LOWER = (-.12, -.45, 1.12, -.03), (0, .78, 1, 1.01), (0, .54, 1, 1.01)

_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿]")
_LABEL_LANG = re.compile(r"(JPN|JAPAN|KOREA|\bKOR\b|KOR\.|CHINA|CHINESE|INDONES|\bTHAI|GERMAN|FRENCH|ITALIAN|SPANISH|LATIN\W{0,2}AM|PORTUG|DUTCH)", re.IGNORECASE)
_LABEL_CODE = re.compile(r"^\D{0,2}(?:19|20)\d\d\s*P[O0]KEM[O0]N(?:\b.*(?:\s|(?<=[a-z0-9]))|\s?[A-Z0-9]{3}\s?)"      # "2026 POKEMON ASC PT",
                         r"(DE|FR|IT|ES|PT|CS|CT|IN|TH|KR|JP)$")                                              # also run together
_LABEL_NUM = re.compile(r"#\W?([A-Z0]{2,4}\d\d-\d{3}|[A-Z]{0,4}\d{1,3})(?!\d)|(?<![\w/])(H?\d{1,3}/H?\d{2,3}|\d{1,3}/(?:[A-Z]{1,3}-P|PLAY))(?![\d/])|"
                        r"\b([A-Z]{2,3}\d\d-\d{3})(?!\d)", re.IGNORECASE)
_SLAB = re.compile(r"PSA|CGC|BECKETT|BGS|SGC|\bTAG\b|GEM\s*M(?:IN)?T|NM-?\s*MT|\bMINT\b", re.IGNORECASE)
_TOKEN = re.compile(r"N[o0]\.\s?\d+|[A-Za-z0-9|!-]+(?:\s*[/\\]\s*[A-Za-z0-9|!-]+)*")
_LIKE = str.maketrans("OQDIL|!ZASGB", "000111124568")      # what the reader mixes up
_WORDS = {      # card words without accents and spaces; the reader runs words together
    "english": ("weakness", "eakness", "retreat", "opponent", "knockedout", "yourturn", "yourhand", "damage", "discard",
                "flipacoin", "prizecard", "thisattack", "yourdeck", "yourpokemon", "defending", "attachedto", "anyorder",
                "weight", "energyfrom", "vrule", "exrule", "strawhat", "yourleader", "yourlife", "character"),
    "german": ("schwache", "ruckzug", "gegner", "schaden", "resistenz", "karten", "munze", "ablage"),
    "french": ("faiblesse", "retraite", "adversaire", "degats", "defausse", "votre", "piece"),
    "italian": ("debolezza", "ritirata", "avversari", "danni", "scarta", "moneta"),
    "spanish": ("debilidad", "retirada", "turival", "terival", "moneda", "descarta"),
    "portuguese": ("fraqueza", "recuo", "oponente", "descarte", "moeda"),
    "indonesian": ("kelemahan", "mundur", "lawan", "kartu")}


def _plain(text):
    text = unicodedata.normalize("NFKD", text)
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in text if not unicodedata.combining(c)).lower())


def _code(text):
    """A number without what the reader mixes up: "HI1/H32*" and "H11/H32" are the same."""
    return re.sub(r"[^A-Z0-9]", "", text.upper().translate(_LIKE))


def _apart(a, b):
    """In how many characters two short texts differ (Levenshtein)."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row, last = [i], row
        for j, y in enumerate(b, 1):
            row.append(min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (x != y)))
    return row[-1]


def number_on_card(printed, lines):
    """Do the lines read at the bottom of a card give this number ("232/091", "SM191", "H11/H32", "No.196", "OP05-119",
    "031/PLAY")? True (a character or two misread is all right, unless that makes it the number of the card before or
    after it in the set: 217/236 is the regular print of 218/236), False: they give another one, None: can't tell."""
    first, _, rest = (_code(x) for x in printed.partition("/"))
    want, other = first + rest, None
    beside = {str(int(first) + d).zfill(len(first)) for d in (-1, 1)} if first.isdigit() and rest.isdigit() else set()
    beside = {n + between + rest for n in beside for between in ("", "1", "7")}           # (a "/" may be read as 1 or 7)
    slack = 0 if len(want) < 5 else 1 if len(want) == 5 else 2
    for token in (t for line in lines for t in _TOKEN.findall(line)):
        parts = re.split(r"\s*[/\\]\s*", token)
        code = _code(token)
        if len(parts) == 2 and rest.isdigit():         # "347/190SAR": the rarity isn't part of the number
            parts[1] = re.sub(r"(?<=\d)[A-Z]+$", "", parts[1])
            token = "/".join(parts)
        if code in beside or _code(token) in beside:
            other = token
            continue
        if len(parts) == 2 and rest and all(1 <= len(_code(x)) <= 4 for x in parts):
            a, b = _apart(_code(parts[0]), first), _apart(_code(parts[1]), rest)
            if a + b <= 1:
                return True
            if max(a, b) >= 2 and re.fullmatch(r"\d{1,3}\W?/\W?\d{2,3}", token) and int(_code(parts[1])) >= 15:
                other = token
        elif _apart(code, want) <= slack or (rest and code in (first + "1" + rest, first + "7" + rest)):
            return True
    return None if other is None else False


def number_on_label(card, lines):
    """The same for a slab's label, which is easy to read: "#232", "#H4", "232/091". `card` "label": other numbers
    graders give this card (its place in a deck)."""
    want = set()
    for n in _list(card["number"]) + _list(card.get("label") or []):
        first = str(n).partition("/")[0]
        tail = re.search(r"\d+$", first) if not re.match(r"H\d", first) else None       # ("#4" is the other Azumarill, not H4)
        want |= {_code(str(n)), _code(first)} | ({str(int(tail.group()))} if tail else set())
    given = [next(filter(None, m.groups())) for m in _LABEL_NUM.finditer(" | ".join(lines))]
    if any(_code(g) in want or re.sub(r"^0+(?=.)", "", _code(g)) in want for g in given):
        return True, given[0]
    whole = [str(n) for n in _list(card["number"])]
    given = [g for g in given if not ("/" in g and any(n.endswith(g) for n in whole))]      # "4/217" of 284/217: glare hid the rest
    return (False, given[0]) if given else (None, "")


def language(lines):
    """The language a card is printed in, going by its words: "english", ..., "asian", or None (too little read)."""
    text = _plain(" ".join(lines))
    asian = sum(len(_CJK.findall(line)) for line in lines if len(_CJK.findall(line)) >= 3)
    if any("抵抗力" in line for line in lines):          # "resistance", on every Japanese card
        asian = max(asian, 6)
    hits = {lang: sum(w in text for w in words) for lang, words in _WORDS.items()}
    best = max(hits, key=hits.get)
    if asian >= 6 and asian > 4 * hits["english"]:
        return "asian"
    return best if hits[best] >= (1 if best == "english" else 2) or (hits[best] and not hits["english"]) else None


_PARTS = re.compile(r"CENTER|CORNER|SURFACE|\bEDGE", re.IGNORECASE)          # Beckett's and CGC's grades for parts of the card


def label_grade(lines):
    """The grade bucket a slab's label shows, None if it can't be told: the first line that is only a number, above the
    grades for the card's parts. (Of 939 real labels it read 853, each with the right number: 2026-12-30.)"""
    text = " | ".join(lines).upper()
    if re.search(r"SGC|\bTAG\b|\bACE\b|ARS\b", text):
        return None
    parts = next((i for i, x in enumerate(lines) if _PARTS.search(x)), None)
    who = "cgc" if "CGC" in text else "bgs" if parts is not None or re.search(r"BECKETT|BGS", text) else "psa"
    grade = next((x.strip() for x in lines[:parts] if re.fullmatch(r"10|[1-9](?:\.5)?", x.strip())), None)
    if who != "psa":
        return None if not grade else who + grade if who + grade in ("bgs10", "bgs9.5", "cgc10") else "other_graded"
    if not grade:
        joined = re.search(r"(?:GEM\s*MT|MINT|NM-?\s*MT|\bEX\b|\bNM\b)\W{0,3}(10|[1-9](?:\.5)?)\b", text)
        grade = joined and joined.group(1)
    if not grade or (grade == "10" and not re.search(r"GEM\s*MT", text)):          # PSA's wording for its 10
        return None
    return {"10": "psa10", "9": "psa9"}.get(grade, "other_graded")


def judge(card, label, foot):
    """Is it this print? `card`: {"number": as printed, "language": "english" / "japanese"}; `label` / `foot`: the lines
    read on the slab's label and at the bottom of the card (None: not read). -> (True, False or None = can't tell,
    what decided it)"""
    want = card.get("language") or "english"
    lang = None
    if label:
        codes = [m.group(1) for m in (_LABEL_LANG.search(x) or _LABEL_CODE.search(x.strip()) for x in label) if m]
        japanese = any(re.match(r"JP|JAP", c, re.IGNORECASE) for c in codes)
        if codes and not (want == "japanese" and japanese):
            return False, f"the label says {codes[0]}"
        ok, given = number_on_label(card, label)
        if ok is not None:
            return ok, "number on the label" if ok else f"the label says #{given}"
        lang = "asian" if codes else None
    lang = language(foot or ()) or lang
    if lang and lang != ("asian" if want == "japanese" else want):
        return False, "printed in " + {"asian": "Japanese, Chinese or Korean"}.get(lang, lang.title())
    seen = [number_on_card(n, foot or ()) for n in _list(card["number"])]
    if True in seen:
        return True, "number on the card"
    if False in seen:
        return False, "another number on the card"
    return None, "language only" if lang else "nothing readable"


def _list(v):
    return list(v) if isinstance(v, (list, tuple)) else [v]


# --- the whole look at one photo ----------------------------------------------------------------------------------

def load(url, size):
    """The photo's file in one of eBay's sizes, or None."""
    if not PHOTO_HOST.match(url or ""):
        return None
    for attempt in (1, 2):
        try:
            r = _SESSION.get(re.sub(r"s-l\d+", f"s-l{size}", url), timeout=10)
            if r.status_code == 200:
                return r.content
            if r.status_code < 500:
                return None
        except requests.RequestException:
            pass
        if attempt == 1:
            time.sleep(1)
    return None


def fetch(url, size):
    """The photo as pixels, or None."""
    data = load(url, size)
    try:
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    except cv2.error:
        return None


def look(url, cards, refs, graded=None):
    """Which of `cards` ({watch name: its "photo" settings}) does the photo show? {"watch": name or None, "sure": the
    number was read, "other": it is clearly something else, "grade": bucket read from the label or None, "why": ...} or
    {"error": ...} if the photo couldn't be loaded. `graded`: eBay has it as a slab.

    Settings of a card: "art": key(s) in photo_refs.npz, "number", "language", "label" (see judge); "strict": another
    card of that language has the same artwork, so the number must be read, unless the title gives it ("named");
    "unique": no other print at all has it, so its language is enough; "border": "foil": the regular print has the same
    artwork and number, but a yellow border."""
    small = fetch(url, LOOK_SIZE)
    if small is None:
        return {"error": "photo not loaded"}
    feats, found = features(small), {}
    for key in {k: 0 for c in cards.values() for k in _list(c["art"]) if k in refs}:
        p = place(refs[key], feats, small.shape)
        if there(p):
            found[key] = p
    if not found:
        return {"watch": None, "why": "other artwork", "other": True}
    art = max(found, key=lambda k: found[k]["points"])
    # several cards may carry this artwork (an English and a Japanese print): the text says which
    same = [n for n, c in cards.items() if art in _list(c["art"])]
    family = {k for n in same for k in _list(cards[n]["art"])}
    if any(apart(refs[art], found[art], refs[k], p) for k, p in found.items() if k not in family):
        return {"watch": None, "why": "several cards", "other": True}          # a set or a pair: its price is no card's
    large = fetch(url, READ_SIZE)
    if large is None:
        return {"error": "photo not loaded"}
    p = place(refs[art], features(large, 1000, 4000), large.shape)
    if not there(p):
        p = {**found[art], "H": np.diag([large.shape[1] / small.shape[1], large.shape[0] / small.shape[0], 1.0]) @ found[art]["H"]}
    size = refs[art]["size"]
    out = {"watch": None, "sure": False, "points": p["points"], "cells": p["cells"], "grade": None, "art": art}
    # A slab has its label above the card. (A slab sold as an ungraded card has one, too: what stands there then only
    # counts if it is a label.)
    x, y = cv2.perspectiveTransform(np.float32([[[size[1] / 2, -.24 * size[0]]]]), p["H"])[0][0]
    label = read_part(large, p["H"], size, LABEL, 1000) if graded or (0 < x < large.shape[1] and 0 < y < large.shape[0]) else None
    if label and not graded and not _SLAB.search(" ".join(label)):
        label = None
    if not label and golden(small, found[art]["H"], refs[art]):
        return {**out, "other": True, "why": "a gold-coloured copy"}
    foot, strong = None, p["points"] >= SURE_POINTS and p["cells"] >= SURE_CELLS
    for name in same:
        card = cards[name]
        if card.get("border") == "foil":           # its regular print has the same number, but a yellow border
            ok = foil_border(large, p["H"], size)
            why = {True: "foil border", False: "yellow border: the regular print", None: "border unclear"}[ok]
        else:
            ok, why = judge(card, label, foot)
            if ok is None and foot is None and not (card.get("unique") and strong and why == "language only"):
                foot = read_part(large, p["H"], size, FOOT, 1300)
                ok, why = judge(card, label, foot)
            if ok is None and why == "nothing readable":
                foot = (foot or []) + read_part(large, p["H"], size, LOWER, 1000)
                ok, why = judge(card, label, foot)
            if ok is None and why == "language only" and strong and (card.get("named") or not card.get("strict")):
                ok, why = True if card.get("unique") else "likely", "artwork and language"
            if ok is None and card.get("unique") and strong:
                ok, why = "likely", "artwork only"
        ans = {**out, "watch": name if ok else None, "sure": ok is True, "other": ok is False, "why": why, "label": label, "foot": foot,
               "grade": label_grade(label) if ok and label else None}
        if "why" not in out or (ans["watch"] and (not out["watch"] or ans["sure"] > out["sure"])):
            out = ans
    return out


class PhotoCheck:
    """Looks at photos in the background, a few at a time, so that no search waits for them."""

    def __init__(self, refs=None, workers=3):
        self.refs = refs if refs is not None else load_refs()
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="photo")
        # the look right before a ping: never behind a queue, and with several cores for the text
        self._first = ThreadPoolExecutor(max_workers=1, thread_name_prefix="photo-now", initializer=setattr,
                                         initargs=(_LOCAL, "threads", min(4, os.cpu_count() or 1)))
        self._running = {}
        self._done = threading.Condition()
        self.took = {"photo": deque(maxlen=1000), "photo-now": deque(maxlen=1000)}     # seconds per look, for the log
        if cv2:
            self._first.submit(_reader)          # (loads its model now, not at the first ping)

    def ask(self, item, url, cards, graded=None):
        """Queue one photo (an item is only looked at once at a time)."""
        if item in self._running:
            return
        f = self._pool.submit(self._look, url, cards, graded)
        self._running[item] = f
        f.add_done_callback(self._ring)

    def _look(self, url, cards, graded):
        start = time.perf_counter()
        try:
            return look(url, cards, self.refs, graded)
        except Exception as e:               # one odd picture must not end the checks
            return {"error": f"{type(e).__name__}: {str(e)[:120]}"}
        finally:
            self.took[threading.current_thread().name.rpartition("_")[0]].append(time.perf_counter() - start)

    def speed(self):
        """How long the looks took: "median 1.4 s, at most 5.2 s; before a ping 1.1 s, at most 2.0 s"."""
        return "; ".join(f"{words}{sorted(t)[len(t) // 2]:.1f} s, at most {max(t):.1f} s"
                         for words, t in (("median ", self.took["photo"]), ("before a ping ", self.took["photo-now"])) if t)

    def _ring(self, _):
        with self._done:
            self._done.notify_all()

    def answers(self):
        """[(item, answer)] of the photos finished since the last call."""
        ready = [i for i, f in self._running.items() if f.done()]
        return [(i, self._running.pop(i).result()) for i in ready]

    def ready(self):
        """Is there an answer to collect?"""
        return any(f.done() for f in self._running.values())

    def wait(self, seconds):
        """Sleep, but no longer than until a photo is done."""
        with self._done:
            if not self.ready():
                self._done.wait(max(0.0, seconds))

    def now(self, url, cards, graded=None, seconds=6.0):
        """One photo at once (right before a ping): its answer, or {"error"} after `seconds`."""
        f = self._first.submit(self._look, url, cards, graded)
        try:
            return f.result(timeout=seconds)
        except Exception:
            f.cancel()
            return {"error": "took too long"}

    @staticmethod
    def picture(url):
        """The photo itself (JPEG), to search eBay for its like; None if it can't be loaded."""
        return load(url, 800)

    def close(self):
        for pool in (self._pool, self._first):
            pool.shutdown(wait=False, cancel_futures=True)
