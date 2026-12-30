"""What a card goes for: the market price a ping compares its listing with.

An ungraded copy is compared with TCGplayer's market price for the same printing and condition; a graded one with the
average of eBay's recent sales in that grade, which also stands in where TCGplayer has no believable price.

A card's "market" in config.json: {"tcgplayer": "3/1396/86903", "printings": {"Unlimited Holofoil": "<id>", ...}}.
With the TCGPL_API_KEY secret both prices come from TCG Price Lookup: TCGplayer's per condition, eBay's sales per
condition and grade. Its terms forbid passing prices on, so they are only kept in memory: seen.db and the run log are
public. Without the key, or while it doesn't answer, tcgcsv.com gives TCGplayer's price per printing, once a day.
"""
import json
import math
import os
import re
import sys
import time
from collections import namedtuple
from datetime import date, datetime, timedelta, timezone

import requests

LOOKUP_URL = "https://api.tcgpricelookup.com/v1/cards/search"
CSV_URL = "https://tcgcsv.com"
AGENT = "card-price-monitor/1.0"
REFRESH_SECONDS = 6 * 3600
RETRY_SECONDS = 20 * 60          # after a failed load
IDS_PER_CALL = 50
SOLD_MAX_DAYS = 90               # an average whose last sale is older than this is no market price
TCG_MAX_DAYS = 30                # ...nor is a TCGplayer price that wasn't confirmed for this long
CSV_MAX_DAYS = 3                 # stored tcgcsv.com prices are still used for this long when it can't be reached

CONDITIONS = ("near_mint", "lightly_played", "moderately_played", "heavily_played")     # best first
GRADES = {"psa10": ("psa", "10"), "psa9": ("psa", "9"), "bgs10": ("bgs", "10"), "bgs9.5": ("bgs", "9.5"),
          "cgc10": ("cgc", "10")}

# Is a price in line with what the card goes for on eBay? Asking prices only give a rough idea: sellers ask more than
# they get, and the cheapest quarter of an old card's copies are worn ones. So: a condition's usual share of that
# quarter's price, and wide limits. Measured on 44 cards and 2,900 live listings (2026-12-26). The average of an ungraded
# card's sales may rest on a single one, hence a lower limit for it: one near mint Rayquaza EX for $670 outvoted
# TCGplayer, and every copy looked like half price (2026-12-30; of 141 prices it changes 3).
ASK_SHARE = {"near_mint": 1.3, "lightly_played": 0.95, "moderately_played": 0.7, "heavily_played": 0.5, "any": 1.2}
FITS_ASKS, FITS_SOLD, FITS_SALES, FITS_GRADED = (0.4, 2.2), (0.4, 1.5), (0.55, 1.8), (0.5, 2.0)

# price, "tcgplayer" or "sold", what the price stands for, and whether it is a fair comparison: `fair` is False when
# only copies in a better condition than this one are worth that much, or this one's condition isn't known.
Quote = namedtuple("Quote", "price kind note fair")

CARDS = {}                       # watch name -> {printing: {"tcg": {condition: price}, "low": .., "day": .., "sold": ..}}
STATE = {"next": 0.0, "source": None, "refused": False}

_FIRST_ED = re.compile(r"(?<!not )(?<!non )(?<!non-)\b(?:1st|first)[\s-]*ed(?:ition|n)?\b", re.IGNORECASE)
_LIGHTLY = re.compile(r"\b(?:LP|light(?:ly)?[\s-]*play(?:ed)?|excellent)\b", re.IGNORECASE)
_NEAR_MINT = re.compile(r"\b(?:NM|near[\s-]*mint|mint)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Which price a listing needs
# ---------------------------------------------------------------------------

def title_condition(title):
    """The condition an ungraded copy's title claims, the worse one if it names two ("NM/LP"); None if it names none.
    (Copies called played or damaged never get here: the monitor leaves them out.)"""
    return ("lightly_played" if _LIGHTLY.search(title or "") else "near_mint" if _NEAR_MINT.search(title or "") else None)


def seller_condition(text):
    """eBay's own "Card Condition" of an ungraded copy, e.g. "Lightly played (Excellent)", as one of CONDITIONS."""
    return next((c for c in CONDITIONS if c.replace("_", " ") in (text or "").lower()), None)


def worse(*conditions):
    """The worst of the given ones (None: not known), None if none is known."""
    return max((c for c in conditions if c), key=CONDITIONS.index, default=None)


def well_formed(entry):
    """Is this a "market" entry that prices can be looked up with?"""
    return (isinstance(entry, dict) and bool(re.fullmatch(r"\d+/\d+/\d+", str(entry.get("tcgplayer"))))
            and isinstance(entry.get("printings"), dict) and bool(entry["printings"])
            and all(isinstance(i, str) and i for i in entry["printings"].values()))


def _printings(watch):
    m = watch.get("market")
    p = m.get("printings") if isinstance(m, dict) else None
    return p if isinstance(p, dict) else {}


def two_printings(watch):
    """Was this card printed as 1st Edition and as Unlimited (each with its own price)?"""
    return len(_printings(watch)) > 1 and any(p.startswith("1st") for p in _printings(watch))


def first_edition(watch, title):
    return two_printings(watch) and bool(_FIRST_ED.search(title or ""))


def printing(watch, title):
    first = first_edition(watch, title)
    return next((p for p in _printings(watch) if p.startswith("1st") == first), next(iter(_printings(watch)), None))


# ---------------------------------------------------------------------------
# The price to compare with
# ---------------------------------------------------------------------------

def _within(price, proof, limits):
    return proof is None or limits[0] <= price / proof <= limits[1]


def _averages(card, what, proof, limits):
    """The averages of eBay's sales in a grade or condition over the last month and the last week, leaving out what
    can't be right: one odd sale can double either."""
    month, week, last, _ = card["sold"].get(what) or (None, None, None, None)
    return ([a for a in (month, week) if a and _within(a, proof, limits)]
            or [a for a in (last,) if a and _within(a, proof, limits)])


def _sales(card, what, proof, limits):
    """(price, day of the last sale) from eBay's recent sales, or None. The lower average counts: the month's lags
    behind a falling price, and a deal shouldn't hang on one good sale."""
    fit = _averages(card, what, proof, limits)
    return (min(fit), card["sold"][what][-1]) if fit else None


def _asked(condition, ask):
    return ask and ask * ASK_SHARE[condition]


def _tcgplayer(card, condition, ask):
    """(TCGplayer's market price, the condition it is for) for a copy in `condition`, or None if it has none that can
    be right. In a condition that hardly ever sells, TCGplayer keeps an old price for months: then a worse condition
    costs more there, and the one closer to eBay's prices counts (unless copies are on offer for that little)."""
    own = card["tcg"].get(condition)
    if not own:
        return None
    proofs = _averages(card, condition, _asked(condition, ask), FITS_SOLD) if condition != "any" else []
    limits = FITS_SALES if proofs else FITS_ASKS
    proofs = proofs or [p for p in [_asked(condition, ask)] if p]
    if not proofs:
        return own, condition
    choices, low = [(own, condition)], card["low"].get(condition)
    if low and 0.5 * own <= low <= 1.3 * own:                  # copies are on offer at about that price:
        if own <= max(proofs):
            return own, condition                              # nobody has to pay more
    elif condition != "any":
        choices += [(card["tcg"][c], c) for c in CONDITIONS[CONDITIONS.index(condition) + 1:]
                    if card["tcg"].get(c, 0) > 1.25 * own]
    _, best, proof = min(((abs(math.log(x[0] / p)), x, p) for x in choices for p in proofs), key=lambda x: x[0])
    return best if _within(best[0], proof, limits) else None


def _dated(kind, day):
    """How recent a price is, for the ping: ["updated Dec 29"], or [] if that isn't known."""
    return [f"{'average of sales up to' if kind == 'sold' else 'updated'} {day:%b} {day.day}"] if day else []


def _raw(card, condition, ask):
    """(price, kind, the condition it is for, its day) for ungraded copies in one condition, or None."""
    found = _tcgplayer(card, condition, ask)
    if found:
        return found[0], "tcgplayer", found[1], card.get("day", {}).get(found[1])
    sales = _sales(card, condition, _asked(condition, ask), FITS_SOLD)
    return sales and (sales[0], "sold", condition, sales[1])


def quote(watch, title, grade, condition=None, asks=None, price=None):
    """What this listing is compared with (a Quote), or None: no market price that can be right.

    condition: an ungraded copy's, if known. asks: what other sellers ask, {"ungraded": 449.0, "1st ungraded": ...}
    (a "~" before a name: only a few listings). It is only used to tell a wrong or outdated price from a real one.
    price: what this one costs."""
    card = (CARDS.get(watch.get("name")) or {}).get(printing(watch, title))
    if not card:
        return None
    asks, first = asks or {}, first_edition(watch, title)
    name = ("1st " if first else "") + grade
    ask = asks.get(name) or asks.get("~" + name)
    if grade != "ungraded":
        found = _sales(card, grade, ask, FITS_GRADED)
        raw = card["tcg"].get("near_mint")
        if not found or (not ask and raw and found[0] < 0.6 * raw):      # a top grade for less than a raw copy
            return None
        return Quote(found[0], "sold", ", ".join(_dated("sold", found[1])), True)
    edition = [] if not two_printings(watch) else ["1st Edition" if first else "Unlimited"]
    if "any" in card["tcg"]:                                             # tcgcsv.com: one price per printing
        found = _tcgplayer(card, "any", ask)
        return found and Quote(found[0], "tcgplayer", ", ".join(edition + ["not split by condition"] + _dated("tcgplayer", card.get("day", {}).get("any"))),
                               condition == "near_mint")
    at, found = CONDITIONS.index(condition or "near_mint"), [_raw(card, c, ask) for c in CONDITIONS]
    better, worse = [x for x in found[at::-1] if x], [x for x in found[at:] if x]           # (its own condition: in both)
    # A worse copy isn't worth more than a better one: where the prices say so, the higher one is the older one.
    best = min(better, key=lambda x: x[0]) if better else worse[0] if worse else None
    if not best:
        return None
    # Its own condition has no price, but it costs less than even a worse copy is worth: that is the one to compare with.
    if worse and price is not None and price < worse[0][0] < best[0]:
        best = worse[0]
    value, kind, of, day = best
    note = edition + [of.replace("_", " ")] + _dated(kind, day)
    return Quote(value, kind, ", ".join(note) + ("" if condition else " (this copy's condition isn't known)"),
                 condition is not None and any(x[0] >= value for x in worse))


# ---------------------------------------------------------------------------
# Loading the prices
# ---------------------------------------------------------------------------

def _day(text):
    """The day a price is from. A time is in UTC: the day it was on the US West Coast, where the owner reads it."""
    try:
        return date.fromisoformat(str(text)) if len(str(text)) <= 10 else (datetime.fromisoformat(str(text)[:19]) - timedelta(hours=8)).date()
    except ValueError:
        return None


def _recent(day, days):
    return day is not None and datetime.now(timezone.utc).date() - day <= timedelta(days=days)


def _sold(node):
    """One of TCG Price Lookup's eBay entries -> (30, 7 and 1 day average, day of the last sale), None if too old."""
    day = _day((node or {}).get("last_price_update"))
    found = [float(node[k]) if node.get(k) else None for k in ("avg_30d", "avg_7d", "avg_1d")] if _recent(day, SOLD_MAX_DAYS) else []
    return (*found, day) if any(found) else None


def _card(prices):
    raw, graded = prices.get("raw") or {}, prices.get("graded") or {}
    tcg = {c: (raw.get(c) or {}).get("tcgplayer") or {} for c in CONDITIONS}
    tcg = {c: t for c, t in tcg.items() if t.get("market") and _recent(_day(t.get("last_price_update")), TCG_MAX_DAYS)}
    sold = {c: _sold((raw.get(c) or {}).get("ebay")) for c in CONDITIONS}
    sold.update({g: _sold(((graded.get(a) or {}).get(b) or {}).get("ebay")) for g, (a, b) in GRADES.items()})
    return {"tcg": {c: float(t["market"]) for c, t in tcg.items()}, "low": {c: t.get("low") for c, t in tcg.items()},
            "day": {c: _day(t["last_price_update"]) for c, t in tcg.items()}, "sold": {k: v for k, v in sold.items() if v}}


def _get(url, tries=3, **kw):
    for left in range(tries - 1, -1, -1):
        r = requests.get(url, timeout=20, **kw)
        if r.status_code in (429, 500, 502, 503, 504) and left:
            try:
                wait = float(r.headers.get("retry-after") or 1)
            except ValueError:
                wait = 1.0
            time.sleep(min(10.0, max(1.0, wait)))
            continue
        r.raise_for_status()
        return r


def _from_lookup(cards, key):
    """Every card in one or two calls to TCG Price Lookup."""
    ids = [i for m in cards.values() for i in m["printings"].values() if i]
    found = {}
    for n in range(0, len(ids), IDS_PER_CALL):
        r = _get(LOOKUP_URL, headers={"X-API-Key": key, "User-Agent": AGENT},
                 params={"ids": ",".join(ids[n:n + IDS_PER_CALL]), "limit": 100})
        found.update({c["id"]: c.get("prices") or {} for c in r.json()["data"]})
    out = {name: {p: _card(found[i]) for p, i in m["printings"].items() if i in found} for name, m in cards.items()}
    if not any(out.values()):
        raise ValueError("no card found")
    return out


def _from_csv(cards, load, save):
    """TCGplayer's market price per printing, from tcgcsv.com's daily copy. The day's prices are kept in seen.db."""
    want = {f"{m['tcgplayer'].rpartition('/')[2]}/{p}" for m in cards.values() for p in m["printings"]}
    try:
        kept = json.loads(load("tcgplayer_prices") or "{}")
    except ValueError:
        kept = {}
    try:
        day = _get(CSV_URL + "/last-updated.txt", headers={"User-Agent": AGENT}).text.strip()[:10]
        if kept.get("day") != day or want - set(kept.get("prices") or {}):
            prices = dict.fromkeys(want)
            for group in sorted({m["tcgplayer"].rpartition("/")[0] for m in cards.values()}):
                for x in _get(f"{CSV_URL}/tcgplayer/{group}/prices", headers={"User-Agent": AGENT}).json()["results"]:
                    k = f"{x.get('productId')}/{x.get('subTypeName')}"
                    if k in prices:
                        prices[k] = x.get("marketPrice")
                time.sleep(0.2)
            kept = {"day": day, "prices": prices}
            save("tcgplayer_prices", json.dumps(kept, sort_keys=True))
    except (requests.RequestException, ValueError, KeyError, TypeError):
        if not _recent(_day(kept.get("day")), CSV_MAX_DAYS):
            raise
    prices = kept["prices"]
    return {name: {p: {"tcg": {"any": float(v)}, "low": {}, "day": {"any": _day(kept["day"])}, "sold": {}} for p in m["printings"]
                   for v in [prices.get(f"{m['tcgplayer'].rpartition('/')[2]}/{p}")] if v} for name, m in cards.items()}


def refresh(watches, load=lambda k: None, save=lambda k, v: None):
    """Get the prices if they are due -> a line for the log, or None. Never raises: what was known stays in use.
    load/save: the monitor's key-value store (only ever given tcgcsv.com's prices)."""
    if time.monotonic() < STATE["next"]:
        return None
    cards = {w["name"]: w["market"] for w in watches if isinstance(w, dict) and w.get("name") and well_formed(w.get("market"))}
    if not cards:
        return None
    key, said = os.environ.get("TCGPL_API_KEY", "").strip(), []
    STATE["refused"] = False
    sources = ([("TCG Price Lookup", lambda: _from_lookup(cards, key))] if key else []) + [
        ("tcgcsv.com", lambda: _from_csv(cards, load, save))]
    for source, get in sources:
        if source == "tcgcsv.com" and STATE["source"] == "TCG Price Lookup":
            break                                  # the fuller prices of the last load are better than fresh poor ones
        try:
            found = get()
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            STATE["refused"] |= source != "tcgcsv.com" and code in (401, 403)
            said.append(f"{source} not read ({type(e).__name__}{f' {code}' if code else ''})")
            continue
        CARDS.clear()
        CARDS.update(found)
        STATE.update(source=source, next=time.monotonic() + (REFRESH_SECONDS if source == sources[0][0] else RETRY_SECONDS))
        said.append(f"market prices from {source}: {sum(1 for c in found.values() if c)} of {len(cards)} cards")
        return "; ".join(said)
    STATE["next"] = time.monotonic() + RETRY_SECONDS
    return "; ".join(said) + (f"; keeping those of the last load ({STATE['source']})" if CARDS else "; comparing with asking prices")


if __name__ == "__main__":       # python market.py: what the monitor would compare with (prints prices, so only at home)
    sys.stdout.reconfigure(encoding="utf-8")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), encoding="utf-8") as fh:
        config = json.load(fh)["watches"]
    print(refresh(config))
    for w in config:
        for title in ["", "1st edition"][:1 + two_printings(w)]:
            print(w["name"][:58], title)
            for g, cond in [("ungraded", c) for c in CONDITIONS[:3]] + [(g, None) for g in w["grades"] if g != "ungraded"]:
                q = quote(w, title, g, cond)
                print(f"    {(cond or g):18}", f"${q.price:,.0f} {q.kind}, {q.note}" if q else "-")
