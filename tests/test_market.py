#!/usr/bin/env python3
"""Offline tests for what a listing is compared with (market.py and scan_once's _compare), and for telling
merchandise from cards. Every price here is made up: the real ones may not be passed on.
Run: python tests/test_market.py   (the fake outside world is tests/fake_ebay.py)
"""
from fake_ebay import *

NM, LP, MP, HP = market.CONDITIONS
DAY = lambda ago: Clock.ago(days=ago).strftime("%Y-%m-%dT00:00:00Z")


def tcg(price, low=None, ago=1):
    return {"tcgplayer": {"market": price, "low": low, "last_price_update": DAY(ago)}}


def sold(month, week=None, last=None, ago=3):
    return {"ebay": {"avg_30d": month, "avg_7d": week, "avg_1d": last, "last_price_update": DAY(ago)}}


def prices(raw=None, **graded):
    """One card as TCG Price Lookup returns its prices. raw: {condition: {...}}, graded: psa10=sold(..)."""
    out = {"raw": raw or {}, "graded": {}}
    for g, v in graded.items():
        grader, grade = market.GRADES[g.replace("_", ".")]
        out["graded"].setdefault(grader, {})[grade] = v
    return out


ONE = {"name": "One", "market": {"tcgplayer": "3/1/10", "printings": {"Holofoil": "one"}}}
TWO = {"name": "Two", "market": {"tcgplayer": "3/2/20", "printings": {"Unlimited Holofoil": "two-u", "1st Edition Holofoil": "two-1"}}}


def q(card, condition=None, grade="ungraded", asks=None, title="", watch=ONE):
    """The quote for one listing, as (price, kind, note, fair)."""
    market.CARDS.clear()
    market.CARDS[watch["name"]] = {p: market._card(c) for p, c in (card if watch is TWO else {"Holofoil": card}).items()}
    found = market.quote(watch, title, grade, condition, asks)
    return found and tuple(found)


# ============================================================================================
print("== an ungraded copy's condition ==")
check("from the title", [market.title_condition(t) for t in ("Lugia 9/111 NM", "Near-Mint Lugia", "Lugia NM/LP", "Lugia Lightly Played", "Lugia Holo", "MINTY Lugia", None)],
      [NM, NM, LP, LP, None, None, None])
check("from eBay's item details", [market.seller_condition(t) for t in ("Near mint or better", "Lightly played (Excellent)", "Moderately played (Very good)",
                                                                        "Heavily played (Poor)", "Ungraded", None)], [NM, LP, MP, HP, None, None])
check("both: the worse one", [market.worse(NM, LP), market.worse(None, HP), market.worse(None, None)], [LP, HP, None])
check("1st Edition only where both were printed", [market.first_edition(w, t) for w in (ONE, TWO) for t in ("Lugia 1st Edition", "Lugia First Ed. holo", "Lugia not 1st edition", "Lugia")],
      [False] * 4 + [True, True, False, False])

print("== ungraded: TCGplayer's price for the same condition ==")
CARD = prices({NM: tcg(500), LP: tcg(400), MP: tcg(300), HP: tcg(200)})
check("each condition its own", [q(CARD, c)[0] for c in market.CONDITIONS], [500, 400, 300, 200])
check("...and the ping says which", q(CARD, LP), (400, "tcgplayer", "lightly played", True))
check("condition not known: the near mint price, never a deal", q(CARD), (500, "tcgplayer", "near mint (this copy's condition isn't known)", False))
check("no price for its condition: a better one's, no deal either", q(prices({NM: tcg(500)}), HP), (500, "tcgplayer", "near mint", False))
check("...or a worse one's: a fair comparison", q(prices({LP: tcg(400)}), NM), (400, "tcgplayer", "lightly played", True))
check("a worse copy is never compared with more than a better one", q(prices({NM: tcg(230), LP: tcg(350)}), LP), (230, "tcgplayer", "near mint", False))
check("1st Edition and Unlimited apart", [q({"Unlimited Holofoil": CARD, "1st Edition Holofoil": prices({NM: tcg(2000)})}, NM, title=t, watch=TWO)
                                          for t in ("Lugia Holo", "Lugia 1st Edition Holo")],
      [(500, "tcgplayer", "Unlimited, near mint", True), (2000, "tcgplayer", "1st Edition, near mint", True)])
check("nothing known about the card", (q(prices(), NM), market.quote({"name": "Else"}, "", "ungraded", NM)), (None, None))

print("== ...unless that price can't be right ==")
STALE = {NM: {**tcg(100), **sold(450)}, LP: tcg(400)}
check("far under eBay's sales, and worse copies cost more: the worse condition's price", q(prices(STALE), NM), (400, "tcgplayer", "lightly played", True))
check("...but not if copies are on offer for that little", q(prices({**STALE, NM: {**tcg(100, low=95), **sold(450)}}), NM)[0], 100)
check("...while one hopeful seller proves nothing", q(prices({NM: {**tcg(3000, low=2900), **sold(1000)}}), NM)[:2], (1000, "sold"))
check("far over eBay's sales, or under: eBay's sales", [q(prices({NM: {**tcg(p), **sold(1000)}}), NM) for p in (3000, 400)],
      [(1000, "sold", "near mint, average of sales up to Dec 20", True)] * 2)
check("in line with one of the two averages is enough", q(prices({NM: {**tcg(250), **sold(200, 120)}}), NM)[:2], (250, "tcgplayer"))
check("far from what others ask", (q(prices({NM: tcg(500)}), NM, asks={"ungraded": 100}), q(prices({NM: tcg(500)}), NM, asks={"~ungraded": 400})[0]), (None, 500))
check("no TCGplayer price: eBay's sales", q(prices({LP: sold(90, 80)}), LP), (80, "sold", "lightly played, average of sales up to Dec 20", True))
check("...not from three months ago, nor a TCGplayer price nobody confirms any more", (q(prices({NM: sold(90, ago=95)}), NM), q(prices({NM: tcg(90, ago=40)}), NM)), (None, None))

print("== graded: eBay's recent sales in that grade ==")
SLAB = prices({NM: tcg(500)}, psa10=sold(2000, 1800, 2500), bgs9_5=sold(900), cgc10=sold(None, None, 950))
check("the lower of the month's and the week's average", q(SLAB, grade="psa10"), (1800, "sold", "average of sales up to Dec 20", True))
check("...each grade its own", [q(SLAB, grade=g)[0] for g in ("bgs9.5", "cgc10")], [900, 950])
check("one odd sale: the average that fits what others ask", q(SLAB, grade="psa10", asks={"psa10": 3700})[0], 2000)
check("none fits, none known", (q(SLAB, grade="psa10", asks={"psa10": 9000}), q(SLAB, grade="bgs10")), (None, None))
check("a PSA 10 that costs less than a raw copy is a mistake", q(prices({NM: tcg(500)}, psa10=sold(200)), grade="psa10"), None)

print("== loading the prices ==")


class Web:
    """TCG Price Lookup and tcgcsv.com."""
    RequestException, HTTPError, ConnectionError = m.requests.RequestException, m.requests.HTTPError, m.requests.ConnectionError
    cards = {"one": prices({NM: tcg(500)}), "two-u": CARD, "two-1": prices({NM: tcg(2000)})}
    csv = {"3/1": [(10, "Holofoil", 510), (10, "Normal", 5), (11, "Holofoil", 6)],
           "3/2": [(20, "Unlimited Holofoil", 520), (20, "1st Edition Holofoil", 2020)]}
    day, lookup_code, csv_code, calls = "2026-12-22", 200, 200, []

    @classmethod
    def get(cls, url, timeout=None, headers=None, params=None):
        cls.calls.append(url.split("//")[1].split("/", 1)[1] if "tcgcsv" in url else "lookup")
        if url == market.LOOKUP_URL:
            assert headers["X-API-Key"] == "price-key", headers
            ids = params["ids"].split(",")
            assert len(ids) <= 50, len(ids)
            r = Resp(cls.lookup_code, {"data": [{"id": i, "prices": cls.cards[i]} for i in ids if i in cls.cards]})
        else:
            group = re.fullmatch(r"https://tcgcsv\.com/tcgplayer/(\d+/\d+)/prices", url)
            r = Resp(cls.csv_code, {"results": [{"productId": p, "subTypeName": s, "marketPrice": x} for p, s, x in cls.csv[group.group(1)]]} if group else None,
                     text=cls.day + "T20:05:00+0000")
        r.headers = {}
        r.raise_for_status = lambda: (_ for _ in ()).throw(cls.HTTPError(f"{r.status_code}", response=r)) if r.status_code >= 400 else None
        return r


def forget():
    market.CARDS.clear()
    market.STATE.update(next=0.0, source=None, refused=False)
    Web.calls.clear()


def load(later=0, key="price-key", watches=(ONE, TWO)):
    """market.refresh, `later` seconds on -> its line for the log (without the prices' source line if none was due)."""
    os.environ["TCGPL_API_KEY"] = key
    Clock.t += later
    return market.refresh(watches, load=KEPT.get, save=KEPT.__setitem__)


KEPT, market.requests = {}, Web
forget()
check("with a key: one call for all cards", (load(), Web.calls), ("market prices from TCG Price Lookup: 2 of 2 cards", ["lookup"]))
check("...whose prices are kept nowhere but in memory", (KEPT, market.quote(TWO, "1st edition", "ungraded", NM).price), ({}, 2000))
check("again after six hours, not before", (load(3600), load(5 * 3600 + 1), Web.calls), (None, "market prices from TCG Price Lookup: 2 of 2 cards", ["lookup"] * 2))
Web.lookup_code = 503
check("later it doesn't answer: the last prices stay, and it is asked again in 20 minutes",
      (load(6 * 3600 + 1), len(market.CARDS), load(600), load(601) is None, market.STATE["refused"]),
      ("TCG Price Lookup not read (HTTPError 503); keeping those of the last load (TCG Price Lookup)", 2, None, False, False))
forget()
Web.lookup_code = 401
check("a refused key: TCGplayer's prices from tcgcsv.com", (load(), market.STATE["refused"], market.STATE["source"]),
      ("TCG Price Lookup not read (HTTPError 401); market prices from tcgcsv.com: 2 of 2 cards", True, "tcgcsv.com"))
check("...whose price stands for no condition: a deal only for a near mint copy",
      [tuple(market.quote(w, t, "ungraded", c)) for w, t, c in ((ONE, "", NM), (ONE, "", LP), (TWO, "1st edition", NM), (TWO, "", None))],
      [(510, "tcgplayer", "not split by condition", True), (510, "tcgplayer", "not split by condition", False),
       (2020, "tcgplayer", "1st Edition, not split by condition", True), (520, "tcgplayer", "Unlimited, not split by condition", False)])
check("...and that knows no graded ones", market.quote(ONE, "", "psa10"), None)
check("the key works again: back within 20 minutes", (setattr(Web, "lookup_code", 200), load(1201), market.STATE["refused"])[1:],
      ("market prices from TCG Price Lookup: 2 of 2 cards", False))
forget(); KEPT.clear()
check("without a key", (load(key=""), Web.calls, json.loads(KEPT["tcgplayer_prices"])),
      ("market prices from tcgcsv.com: 2 of 2 cards", ["last-updated.txt", "tcgplayer/3/1/prices", "tcgplayer/3/2/prices"],
       {"day": "2026-12-22", "prices": {"10/Holofoil": 510, "20/1st Edition Holofoil": 2020, "20/Unlimited Holofoil": 520}}))
forget()
check("...the next run the same day downloads nothing again", (load(key=""), Web.calls), ("market prices from tcgcsv.com: 2 of 2 cards", ["last-updated.txt"]))
forget()
Web.csv_code = 500
check("...nor does it need tcgcsv.com at all", load(key=""), "market prices from tcgcsv.com: 2 of 2 cards")
forget()
KEPT["tcgplayer_prices"] = KEPT["tcgplayer_prices"].replace("2026-12-22", "2026-12-01")
check("...but not with prices from weeks ago", (load(key=""), market.CARDS), ("tcgcsv.com not read (HTTPError 500); comparing with asking prices", {}))
forget()
check("no card with a price entry: nothing is loaded", (load(watches=[{"name": "x"}, {"name": "y", "market": "Holofoil"}, None]), Web.calls), (None, []))
Web.csv_code = 200
MANY = [{"name": f"c{i}", "market": {"tcgplayer": f"3/1/{i}", "printings": {"Holofoil": f"id{i}"}}} for i in range(60)] + [ONE]
check("over 50 cards take two calls; one it doesn't know is no error", (load(watches=MANY), Web.calls), ("market prices from TCG Price Lookup: 1 of 61 cards", ["lookup"] * 2))
check("a config entry that can't work is pointed out", [any("'market' must be" in w for w in quiet_warnings({"watches": [{**ONE, "queries": ["a"], "require": ["a"], "grades": ["psa10"], "market": e}]}))
      for e in (ONE["market"], {"tcgplayer": "3/1", "printings": {"Holofoil": "x"}}, {"tcgplayer": "3/1/2"}, {"tcgplayer": "3/1/2", "printings": {"Holofoil": None}}, "3/1/2")],
      [False, True, True, True, True])
REAL = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
check("every card in config.json has one", [w["name"] for w in REAL["watches"] if not market.well_formed(w.get("market"))], [])

print("== merchandise is no card ==")
CAT = lambda *ids: {"leafCategoryIds": list(ids[:1]), "categories": [{"categoryId": i, "categoryName": "x"} for i in ids + ("220", "2536")]}
COIN = "2001 Pokemon Lugia Wizards Of The Coast Metal Flip Coin Neo Genesis TCG Vintage"
LUGIA = next(w for w in REAL["watches"] if w["name"].startswith("Lugia 9/111"))
counts = lambda title, w=LUGIA: m.matches_filters(title, w.get("require", []), w.get("exclude"), w.get("match_any")) and not m.names_other_card(title, w)
seen_as = lambda title, *cats: bool(m._api_listing(item(1, title, **(CAT(*cats) if cats else {})), "www.ebay.com"))
check("eBay files it under coins", (seen_as(COIN, "261039", "183460"), seen_as("Lugia Neo Genesis Holo", "261039", "183460")), (False, False))
check("...a card under cards, under both, or somewhere odd", [seen_as("Lugia Neo Genesis Holo", *c) for c in (("183454",), ("183460", "183454"), ("88433",), ())], [True] * 4)
for title, want in [(COIN, False), ("Pokemon Lugia Neo Genesis Sticker", False), ("Lugia Neo Genesis Poster Print", False), ("Lugia Neo Genesis Gold Metal", False),
                    ("Lugia Neo Genesis plush", False), ("Lugia 20/64 Neo Genesis 1st Edition Non Holo", False), ("Lugia Neo Genesis Holo", True), ("Lugia Neo Genesis Holo 9/111 Coin Error", True),
                    ("Lugia Neo Genesis Holo 009/111", True), ("Lugia Neo Genesis Holo not 20/64", True), ("Lugia Neo Genesis holo rate 9/10 condition", True),
                    ("Lugia Neo Genesis Holo Sticker Collection stamp", True)]:
    ok(f"{'yes' if want else 'no ':3} Lugia 9/111 | {title}", counts(title) == want)

# ============================================================================================
print("== whole passes: what the pings say ==")
SENT = []
m._post_webhook = lambda url, payload, **kw: SENT.append(payload)
m.send_discord = _REAL_CARD
CFG = {"poll_interval_seconds": 0, "min_request_interval_seconds": 0, "allowed_regions": ["US", "CA"], "api": {},
       "watches": [{"name": "Two", "queries": ["lugia"], "require": ["lugia"], "exclude": [], "grades": ["ungraded", "psa10"], "market": TWO["market"]}]}
Clock.start, Clock.t = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc), 0.0
Web.cards = {"two-u": prices({NM: tcg(543.21), LP: tcg(432.1), HP: tcg(234.56)}, psa10=sold(2100, 1987.65)), "two-1": prices({NM: tcg(2000)})}
keys(True)
os.environ["TCGPL_API_KEY"] = "price-key"
db = fresh_db("market")
EB.reset()
EB.stock = [item(100 + i, "Lugia holo", 400 + 10 * i, minutes=3000 + i) for i in range(10)] + [item(120 + i, "Lugia holo NM", 590 + i, minutes=5000 + i) for i in range(3)]
forget()
LOGS = [segment(CFG, minutes=3)[2]]
check("first run: silent", SENT, [])


def day(*new, minutes=4, cfg=CFG):
    """New listings, then one full pass -> {listing: (first words of the push text, what it was compared with, its condition)}"""
    forget(); SENT.clear(); EB.details.clear()
    m.meta_set(db, "api_usage", json.dumps({**json.loads(m.meta_get(db, "api_usage")), "last_full": None}))
    EB.stock += new
    code, out, log = segment(cfg, minutes=minutes)
    LOGS.append(log)
    assert code == 0 and "error" not in log.replace("HTTPError", "").lower(), log[-1500:]
    out = {}
    for p in SENT:
        e = p["embeds"][0]
        f = {x["name"]: x["value"] for x in e["fields"]}
        out[int(e["url"].rsplit("/", 1)[1]) - 286000000000] = (
            p["content"].split(" · Two")[0].split(" · listed")[0].split(" · just")[0],
            next((f"{n}: {v}" for n, v in f.items() if "$" in v and n != "Total with shipping"), None), f.get("Condition") or f.get("Condition (title)"))
    return out


_r = day(item(200, "Lugia holo NM", 400, minutes=2), item(201, "Lugia holo", 401, minutes=2, _condition="Lightly played (Excellent)"),
         item(202, "Lugia holo", 402, minutes=2, _condition="Heavily played (Poor)"), item(203, "Lugia holo", 403, minutes=2),
         item(204, "Lugia holo NM 1st Edition", 1500, minutes=2), item(205, "Lugia holo PSA 10", 1788.88, minutes=2, slab=("PSA", "10")))
check("a near mint copy", _r.get(200), ("⚪ $400.00 · Ungraded / Raw · 🔥 26% below market", "TCGplayer market price: $543  (-26%)\nUnlimited, near mint", "NM"))
check("no condition in the title: as the seller entered it", _r.get(201), ("⚪ $401.00 · Ungraded / Raw · 🔥 7% below market", "TCGplayer market price: $432  (-7%)\nUnlimited, lightly played", "Lightly played"))
check("...a heavily played one is no deal at the same price", _r.get(202), ("⚪ $402.00 · Ungraded / Raw", "TCGplayer market price: $235  (+71%)\nUnlimited, heavily played", "Heavily played"))
check("...nor one whose seller doesn't say", _r.get(203), ("⚪ $403.00 · Ungraded / Raw", "TCGplayer market price: $543  (-26%)\nUnlimited, near mint (this copy's condition isn't known)", None))
check("a 1st Edition", _r.get(204), ("⚪ $1,500.00 · Ungraded / Raw · 🔥 25% below market", "TCGplayer market price: $2,000  (-25%)\n1st Edition, near mint", "NM"))
check("a PSA 10: eBay's recent sales", _r.get(205), ("🔴 $1,788.88 · PSA 10 · 🔥 10% below market", "eBay recent sales: $1,988  (-10%)\naverage of sales up to Dec 20", None))
check("only the ones that needed it were looked up", sorted(EB.details), [I(201), I(202), I(203)])
check("the next run: nothing new to say", (day(), EB.details), ({}, []))
EB.details_code = 500
_r = day(item(210, "Lugia holo", 300, minutes=2, _condition="Near mint or better"))
check("the details can't be read: the ping comes anyway, without a verdict", _r, {210: ("⚪ $300.00 · Ungraded / Raw", "TCGplayer market price: $543  (-45%)\nUnlimited, near mint (this copy's condition isn't known)", None)})
EB.details_code = 200

print("== listings that are already up ==")
_by = lambda n: next(it for it in EB.stock if it["legacyItemId"] == I(n))
Web.cards["two-u"] = prices({NM: tcg(700), LP: tcg(650), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
check("the market price rises above unchanged listings: silence", (day(), EB.details), ({}, []))
Web.cards["two-u"] = prices({NM: tcg(543.21), LP: tcg(432.1), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
_by(109)["price"]["value"], _by(109)["_condition"] = "420.00", "Near mint or better"
_by(108)["price"]["value"], _by(108)["_condition"] = "420.00", "Heavily played (Poor)"
_r = day()
check("price drops are compared the same way", _r, {109: ("📉 $420.00 · was $490.00 (−14%) · Ungraded / Raw", "TCGplayer market price: $543  (-23%)\nUnlimited, near mint", "Near mint"),
                                                    108: ("📉 $420.00 · was $480.00 (−12%) · Ungraded / Raw", "TCGplayer market price: $235  (+79%)\nUnlimited, heavily played", "Heavily played")})
EB.stock += [item(130, "Lugia holo", 520, minutes=2, _condition="Near mint or better"), item(131, "Lugia holo", 520, minutes=2, _condition="Heavily played (Poor)")]
day()
_by(130)["price"]["value"] = _by(131)["price"]["value"] = "512.00"
EB.details_code = 500
check("a small cut takes two under the near mint price; their condition can't be read just now", day(), {})
EB.details_code = 200
check("...then it can: only the near mint one is a deal", day(), {130: ("🔥 $512.00 · 6% below market · Ungraded / Raw", "TCGplayer market price: $543  (-6%)\nUnlimited, near mint", "Near mint")})
check("...said once, and neither is looked up again", (day(), EB.details), ({}, []))

EB.stock += [item(140 + i, "Lugia holo", 520, minutes=2, _condition="Near mint or better") for i in range(2)]
day()
_by(140)["price"]["value"] = "512.00"
m.meta_set(db, "last_answer_at", (Clock.now() - timedelta(hours=30)).isoformat())
check("after a long gap a small cut is recorded quietly, and isn't news in the next pass either", (day(), day(), EB.details), ({}, {}, []))

print("== no market price ==")
Web.lookup_code, Web.csv_code = 401, 500
db.execute("DELETE FROM meta WHERE key='tcgplayer_prices'"); db.commit()
POSTS.clear()
_r = day(item(220, "Lugia holo NM", 300, minutes=2))
check("what others ask, and the ping says so", [(a.split(" · ")[-1], b.split("(")[0], b.split("\n")[1]) for a, b, _ in _r.values()],
      [("🔥 25% below asking", "Asking prices ", "three in four sellers ask more")])
check("a refused key: one silent notice", ([(p["title"], p["silent"], p["mention"]) for p in POSTS], (day(), len(POSTS))[1]), ([("ℹ️ Market prices", True, None)], 1))
Web.lookup_code = 200
day(); Web.lookup_code = 401; day()
check("...and another one only after it has worked again", len(POSTS), 2)
Web.lookup_code = 200

print("== seen.db and the log are public ==")
day()
_dump = "\n".join(db.iterdump())
_secret = re.compile(r"543\.?2?1?\b|432\.1|234\.56|235\b|1,?987|1,?988|2100|price-key")
check("no price of TCG Price Lookup's in seen.db, nor the key", _secret.findall(_dump), [])
check("...nor in the log", _secret.findall("".join(LOGS)), [])
check("where they come from is", json.loads(m.meta_get(db, "market_status"))["source"], "TCG Price Lookup")
check("the log's prices are what sellers ask", re.findall(r", asking (\S+ \S+)", LOGS[1])[:1], ["ungraded $403."])

finish()
