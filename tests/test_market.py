#!/usr/bin/env python3
"""Offline tests for what a listing is compared with (market.py and scan_once's _compare), and for telling
merchandise from cards. Every price here is made up: the real ones may not be passed on.
Run: python tests/test_market.py   (the fake outside world is tests/fake_ebay.py)
"""
from fake_ebay import *

NM, LP, MP, HP = market.CONDITIONS
DAY = lambda ago: Clock.ago(days=ago).strftime("%Y-%m-%d")


def tcg(price, low=None, ago=1, at="T23:08:56.031Z"):
    return {"tcgplayer": {"market": price, "low": low, "last_price_update": DAY(ago) + at}}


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


def q(card, condition=None, grade="ungraded", asks=None, title="", watch=ONE, price=None):
    """The quote for one listing, as (price, kind, note, fair)."""
    market.CARDS.clear()
    market.CARDS[watch["name"]] = {p: market._card(c) for p, c in (card if watch is TWO else {"Holofoil": card}).items()}
    found = market.quote(watch, title, grade, condition, asks, price)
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
check("...and the ping says which, and how old the price is", q(CARD, LP), (400, "tcgplayer", "lightly played, updated Dec 22", True))
check("...by the owner's clock: 3 AM UTC is the evening before", q(prices({NM: tcg(500, at="T03:00:00.000Z")}), NM)[2], "near mint, updated Dec 21")
check("condition not known: the near mint price, never a deal", q(CARD), (500, "tcgplayer", "near mint, updated Dec 22 (this copy's condition isn't known)", False))
check("no price for its condition: a better one's, no deal either", q(prices({NM: tcg(500)}), HP), (500, "tcgplayer", "near mint, updated Dec 22", False))
check("...or a worse one's: a fair comparison", q(prices({LP: tcg(400, ago=5)}), NM), (400, "tcgplayer", "lightly played, updated Dec 18", True))
check("a worse copy is never compared with more than a better one", q(prices({NM: tcg(230), LP: tcg(350)}), LP), (230, "tcgplayer", "near mint, updated Dec 22", True))
check("...a fair comparison, unless its own condition's price can't be right", q(prices({NM: tcg(230), LP: tcg(3500)}), LP, asks={"ungraded": 250}), (230, "tcgplayer", "near mint, updated Dec 22", False))
GAP = prices({NM: tcg(1000), MP: tcg(700), HP: tcg(500)})
check("no price for its condition: a deal only for less than even a worse copy is worth", [q(GAP, LP, price=p) for p in (None, 950, 700, 699, 400)],
      [(1000, "tcgplayer", "near mint, updated Dec 22", False)] * 3 + [(700, "tcgplayer", "moderately played, updated Dec 22", True)] * 2)
check("...whatever a better one costs", [q(prices({NM: tcg(600), MP: tcg(700)}), LP, price=p) for p in (650, 400)], [(600, "tcgplayer", "near mint, updated Dec 22", True)] * 2)
check("...and its condition has to be known", [q(prices({MP: tcg(700)}), c, price=400)[3] for c in (None, NM, LP, HP)], [False, True, True, False])
check("1st Edition and Unlimited apart", [q({"Unlimited Holofoil": CARD, "1st Edition Holofoil": prices({NM: tcg(2000)})}, NM, title=t, watch=TWO)
                                          for t in ("Lugia Holo", "Lugia 1st Edition Holo")],
      [(500, "tcgplayer", "Unlimited, near mint, updated Dec 22", True), (2000, "tcgplayer", "1st Edition, near mint, updated Dec 22", True)])
check("nothing known about the card", (q(prices(), NM), market.quote({"name": "Else"}, "", "ungraded", NM)), (None, None))

print("== ...unless that price can't be right ==")
STALE = {NM: {**tcg(100), **sold(450)}, LP: tcg(400)}
check("far under eBay's sales, and worse copies cost more: the worse condition's price", q(prices(STALE), NM), (400, "tcgplayer", "lightly played, updated Dec 22", True))
check("...but not if copies are on offer for that little", q(prices({**STALE, NM: {**tcg(100, low=95), **sold(450)}}), NM)[0], 100)
check("...while one hopeful seller proves nothing", q(prices({NM: {**tcg(3000, low=2900), **sold(1000)}}), NM)[:2], (1000, "sold"))
check("far over eBay's sales, or under: eBay's sales", [q(prices({NM: {**tcg(p), **sold(1000)}}), NM) for p in (3000, 400)],
      [(1000, "sold", "near mint, average of sales up to Dec 20", True)] * 2)
_ray = prices({NM: {**tcg(219), **sold(1610, 670, 670)}, MP: tcg(338)})
check("one dear sale doesn't outvote TCGplayer and what others ask", (q(_ray, NM, asks={"ungraded": 300})[:2], q(prices({NM: sold(670)}), NM, asks={"ungraded": 300})), ((338, "tcgplayer"), None))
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
      [(510, "tcgplayer", "not split by condition, updated Dec 22", True), (510, "tcgplayer", "not split by condition, updated Dec 22", False),
       (2020, "tcgplayer", "1st Edition, not split by condition, updated Dec 22", True), (520, "tcgplayer", "Unlimited, not split by condition, updated Dec 22", False)])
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
    m.meta_set(db, "api_usage", json.dumps({**json.loads(m.meta_get(db, "api_usage") or "{}"), "last_full": None}))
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
check("a near mint copy", _r.get(200), ("⚪ $400.00 · Ungraded / Raw · 🔥 26% below market", "TCGplayer market price: $543  (-26%)\nUnlimited, near mint, updated Dec 22", "NM"))
check("no condition in the title: as the seller entered it", _r.get(201), ("⚪ $401.00 · Ungraded / Raw · 🔥 7% below market", "TCGplayer market price: $432  (-7%)\nUnlimited, lightly played, updated Dec 22", "Lightly played"))
check("...a heavily played one is no deal at the same price", _r.get(202), ("⚪ $402.00 · Ungraded / Raw", "TCGplayer market price: $235  (+71%)\nUnlimited, heavily played, updated Dec 22", "Heavily played"))
check("...nor one whose seller doesn't say", _r.get(203), ("⚪ $403.00 · Ungraded / Raw", "TCGplayer market price: $543  (-26%)\nUnlimited, near mint, updated Dec 22 (this copy's condition isn't known)", None))
check("a 1st Edition", _r.get(204), ("⚪ $1,500.00 · Ungraded / Raw · 🔥 25% below market", "TCGplayer market price: $2,000  (-25%)\n1st Edition, near mint, updated Dec 22", "NM"))
check("a PSA 10: eBay's recent sales", _r.get(205), ("🔴 $1,788.88 · PSA 10 · 🔥 10% below market", "eBay recent sales: $1,988  (-10%)\naverage of sales up to Dec 20", None))
check("only the ones that needed it were looked up", sorted(EB.details), [I(201), I(202), I(203)])
check("the next run: nothing new to say", (day(), EB.details), ({}, []))
EB.details_code = 500
_r = day(item(210, "Lugia holo", 300, minutes=2, _condition="Near mint or better"))
check("the details can't be read: the ping comes anyway, without a verdict", _r, {210: ("⚪ $300.00 · Ungraded / Raw", "TCGplayer market price: $543  (-45%)\nUnlimited, near mint, updated Dec 22 (this copy's condition isn't known)", None)})
EB.details_code = 200

print("== listings that are already up ==")
_by = lambda n: next(it for it in EB.stock if it["legacyItemId"] == I(n))
Web.cards["two-u"] = prices({NM: tcg(700), LP: tcg(650), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
check("the market price rises above unchanged listings: silence", (day(), EB.details), ({}, []))
Web.cards["two-u"] = prices({NM: tcg(543.21), LP: tcg(432.1), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
_by(109)["price"]["value"], _by(109)["_condition"] = "420.00", "Near mint or better"
_by(108)["price"]["value"], _by(108)["_condition"] = "420.00", "Heavily played (Poor)"
_r = day()
check("price drops are compared the same way", _r, {109: ("📉 $420.00 · was $490.00 (−14%) · Ungraded / Raw", "TCGplayer market price: $543  (-23%)\nUnlimited, near mint, updated Dec 22", "Near mint"),
                                                    108: ("📉 $420.00 · was $480.00 (−12%) · Ungraded / Raw", "TCGplayer market price: $235  (+79%)\nUnlimited, heavily played, updated Dec 22", "Heavily played")})
EB.stock += [item(130, "Lugia holo", 520, minutes=2, _condition="Near mint or better"), item(131, "Lugia holo", 520, minutes=2, _condition="Heavily played (Poor)")]
day()
_by(130)["price"]["value"] = _by(131)["price"]["value"] = "512.00"
EB.details_code = 500
check("a small cut takes two under the near mint price; their condition can't be read just now", day(), {})
EB.details_code = 200
check("...then it can: only the near mint one is a deal", day(), {130: ("🔥 $512.00 · 6% below market · Ungraded / Raw", "TCGplayer market price: $543  (-6%)\nUnlimited, near mint, updated Dec 22", "Near mint")})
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

# ============================================================================================
print("== far under market: an @mention ==")
Web.csv_code, CLOSED = 200, db
LUGIA9 = {**CFG["watches"][0], "require": ["lugia holo"], "photo": {"art": "lugia9", "number": "9/111"}, "catalog": {"epids": [9], "title": ["lugia"], "number": "9"}}
FAR = {**CFG, "mention_below_market_pct": 20, "notify_user": "77", "watches": [LUGIA9]}
Web.cards["two-u"] = prices({NM: tcg(543.21), LP: tcg(432.1), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
lugia = lambda n, title, price, minutes=2, **kw: item(n, title, price, minutes=minutes, **{"_looks": "lugia9", **kw})


def far(*new, answer=None, cfg=FAR, keep=False):
    """day(), with photos that show the card (`answer`: what else they say) -> {listing: first words of the push text}. SAID: the pings themselves."""
    Photos.reset()
    Photos.answer = {"lugia9": answer or {}}
    if not keep:
        db.execute("DELETE FROM pings"); db.commit()                       # (a card gets only so many @mentions a day)
    out = day(*new, cfg=cfg)
    SAID.clear()
    SAID.update({int(p["embeds"][0]["url"].rsplit("/", 1)[1]) - 286000000000: {**p, **p["embeds"][0]} for p in SENT})
    return {n: x[0] for n, x in out.items()}


SAID, NOT_READ = {}, {"watch": None, "sure": False, "why": "nothing readable"}
why_not = lambda n: next(iter(re.findall(r"No @mention: (.*)", SAID[n]["description"])), None)
db = fresh_db("far")
EB.reset()
EB.stock = [lugia(300 + i, "Lugia holo", 440 + i, minutes=3000 + i) for i in range(12)]
check("first run: silent, whatever is far under market already", far(lugia(320, "Lugia holo NM", 300, minutes=3000)), {})
_r = far(lugia(330, "Lugia holo NM", 400), lugia(331, "Lugia holo NM", 437), lugia(332, "Lugia holo NM", 438), lugia(333, "Lugia holo", 345, _condition="Lightly played (Excellent)"),
         lugia(334, "Lugia holo", 344, _condition="Heavily played (Poor)"), lugia(335, "Lugia holo NM 1st Edition", 1500), lugia(336, "Lugia holo NM", 200),
         lugia(337, "Lugia holo NM", 410, seller={"username": "u", "feedbackScore": 3, "feedbackPercentage": "100.0"}))
check("20% or more under its market price, as the ping shows it", (_r.get(330), _r.get(331)),
      ("<@77> 🔥 $400.00 · 26% below market · Ungraded / Raw", "<@77> 🔥 $437.00 · 20% below market · Ungraded / Raw"))
check("...19% isn't", _r.get(332), "⚪ $438.00 · Ungraded / Raw · 🔥 19% below market")
check("...that of its own condition", (_r.get(333), _r.get(334)), ("<@77> 🔥 $345.00 · 20% below market · Ungraded / Raw", "⚪ $344.00 · Ungraded / Raw"))
check("...and printing; the stamp is worth a look", (_r.get(335), "look for the stamp" in SAID[335]["description"], "look for the stamp" in SAID[330]["description"]),
      ("<@77> 🔥 $1,500.00 · 25% below market · Ungraded / Raw", True, False))
check("...under half of it, if its photo shows the card", (_r.get(336), "Unusually cheap" in SAID[336]["description"]), ("<@77> 🔥 $200.00 · 63% below market · Ungraded / Raw", True))
check("a new seller: the push text says so", (_r.get(337), "almost no history" in SAID[337]["description"]), ("<@77> 🔥 $410.00 · 25% below market · Ungraded / Raw · NEW SELLER", True))
check("the @mention reaches the phone, with a big picture", ([SAID[n].get("allowed_mentions") for n in (330, 332)], ["image" in SAID[n] for n in (330, 332)]), ([{"users": ["77"]}, None], [True, False]))
check("...and says what it is", (SAID[330]["author"]["name"], "26% below market" in SAID[330]["description"]), ("🔥  26% below market (new listing) · Two", True))
check("each is compared with its item details once", [n for n, k in Counter(EB.details).items() if k > 1], [])
check("the ping log tells them apart", dict(db.execute("SELECT kind, COUNT(*) FROM pings GROUP BY kind").fetchall()), {"deal_new": 6, "new": 2})
check("the next run: nothing new to say", (far(), EB.details), ({}, []))

_r = far(lugia(340, "Lugia holo NM", 401, _looks="another lugia"), lugia(341, "Lugia holo NM", 402, _gone=True), lugia(342, "Lugia holo NM", 403, _own=520),
         lugia(343, "Lugia holo NM", 404, _condition="Heavily played (Poor)"), lugia(344, "Lugia holo NM gold", 405), lugia(345, "Lugia holo NM", 406, _number="10/111"))
check("the photo shows another card: a ping without it, which says why", (_r.get(340), why_not(340)),
      ("⚪ $401.00 · Ungraded / Raw · CHECK THE PHOTO · 🔥 26% below market", "the photo seems to show something else"))
check("...a listing that is gone", (_r.get(341), why_not(341)), ("⚪ $402.00 · Ungraded / Raw · 🔥 26% below market", "it is probably gone"))
check("...one whose own price is higher than the search's", (_r.get(342), why_not(342), "still shows $403.00" in SAID[342]["description"]), ("⚪ $520.00 · Ungraded / Raw", None, True))
check("...one in worse condition than its title says", (_r.get(343), why_not(343)), ("⚪ $404.00 · Ungraded / Raw", None))
check("...a gold copy", (_r.get(344), why_not(344)), ("⚪ $405.00 · Ungraded / Raw · 🔥 25% below market", "its title reads like a gold or fan-made copy"))
check("...but not a mistyped number that the photo sets right", (_r.get(345), "say card number 10/111" in SAID[345]["description"]), ("<@77> 🔥 $406.00 · 25% below market · Ungraded / Raw", True))
_r = far(lugia(350, "Lugia holo NM", 400), lugia(351, "Lugia holo NM", 200), lugia(352, "Lugia holo NM", 401, _number="10/111"), lugia(353, "Lugia rare card NM", 402, epid="9"), answer=NOT_READ)
check("the photo can't be read: enough for a title that says it all", _r.get(350), "<@77> 🔥 $400.00 · 26% below market · Ungraded / Raw")
check("...not under half of market, nor against eBay's details, nor for a card only eBay's catalogue names", ([_r.get(n) for n in (351, 352, 353)], {why_not(n) for n in (351, 352, 353)}),
      (["⚪ $200.00 · Ungraded / Raw", "⚪ $401.00 · Ungraded / Raw · 🔥 26% below market", "⚪ $402.00 · Ungraded / Raw · 🔥 26% below market"], {"the photo doesn't confirm it"}))
check("...if it can be read, that last one is a deal", far(lugia(354, "Lugia rare card NM", 403, epid="9")), {354: "<@77> 🔥 $403.00 · 26% below market · Ungraded / Raw"})

_r = far(lugia(355, "Lugia holo NM 1st Edition", 500), lugia(356, "Lugia holo NM 1st Edition", 400), lugia(357, "Lugia holo NM 1st Edition", 1100),
         lugia(358, "Lugia holo NM", 401, seller={"username": "u", "feedbackScore": 253, "feedbackPercentage": "0.0"}))
check("a 1st Edition for the price of an Unlimited copy is compared as one", [_r.get(n) for n in (355, 356, 357)],
      ["⚪ $500.00 · Ungraded / Raw · 🔥 8% below market", "<@77> 🔥 $400.00 · 26% below market · Ungraded / Raw", "<@77> 🔥 $1,100.00 · 45% below market · Ungraded / Raw"])
check("...and the ping says so", [(SAID[n]["description"].count("the price doesn't"), SAID[n]["description"].count("look for the stamp"), next(f["value"] for f in SAID[n]["fields"] if "market" in f["name"]).split("\n")[1][:9])
                                  for n in (355, 356, 357)], [(1, 1, "Unlimited"), (1, 1, "Unlimited"), (0, 1, "1st Editi")])
check("a seller nobody has rated in the last year: 0% doesn't mean only bad ratings", (_r.get(358), "without a rating in the last 12 months" in SAID[358]["description"], next(f["value"] for f in SAID[358]["fields"] if "feedback" in f["name"])),
      ("<@77> 🔥 $401.00 · 26% below market · Ungraded / Raw", True, "253"))

Web.cards["two-u"] = prices({NM: tcg(543.21), LP: tcg(600), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
_r = far(lugia(397, "Lugia holo", 405, _condition="Lightly played (Excellent)"), lugia(398, "Lugia holo LP", 440))
check("near mint copies cost less than lightly played ones: a lightly played one far under both is a deal", _r, {397: "<@77> 🔥 $405.00 · 25% below market · Ungraded / Raw", 398: "⚪ $440.00 · Ungraded / Raw · 🔥 19% below market"})
Web.cards["two-u"] = prices({NM: tcg(543.21), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
_r = far(lugia(399, "Lugia holo LP", 180), lugia(400, "Lugia holo LP", 250))
check("no lightly played price: one far under what a heavily played one costs", (_r, next(f["value"] for f in SAID[399]["fields"] if "market" in f["name"])),
      ({399: "<@77> 🔥 $180.00 · 23% below market · Ungraded / Raw", 400: "⚪ $250.00 · Ungraded / Raw"}, "$235  (-23%)\nUnlimited, heavily played, updated Dec 22"))
Web.cards["two-u"] = prices({NM: tcg(543.21), LP: tcg(432.1), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
far()

_slab = dict(slab=("PSA", "10", "12345678"))
_r = far(lugia(360, "Lugia holo PSA 10", 1500, **_slab), lugia(361, "Lugia holo PSA 10", 1510), lugia(362, "Lugia holo graded", 1520, **_slab), lugia(363, "Lugia holo PSA 10", 1600, **_slab),
         answer={"grade": "psa10"})
check("a slab: 20% under eBay's recent sales of its grade", [_r.get(n) for n in (360, 363)], ["<@77> 🔥 $1,500.00 · 25% below market · PSA 10", "<@77> 🔥 $1,600.00 · 20% below market · PSA 10"])
check("...whose label confirms what the title or eBay's details leave open", [_r.get(n) for n in (361, 362)], ["<@77> 🔥 $1,510.00 · 24% below market · PSA 10", "<@77> 🔥 $1,520.00 · 24% below market · PSA 10"])
_r = far(lugia(364, "Lugia holo PSA 10", 1500, **_slab), lugia(365, "Lugia holo graded", 1510, **_slab), lugia(366, "Lugia holo PSA 10", 900, **_slab))
check("...can't be read: the title's word is enough, eBay's alone isn't, nor is it under half of market", ([_r.get(n) for n in (364, 365, 366)], why_not(365), why_not(366)),
      (["<@77> 🔥 $1,500.00 · 25% below market · PSA 10", "🔴 $1,510.00 · PSA 10 · 🔥 24% below market", "🔴 $900.00 · PSA 10"], "the photo doesn't confirm it", "the photo doesn't confirm it"))
check("...reads PSA 9", (far(lugia(367, "Lugia holo PSA 10", 1400, **_slab), answer={"grade": "psa9"}), why_not(367)),
      ({367: "🔴 $1,400.00 · PSA 10 · CHECK THE PHOTO · 🔥 30% below market"}, "the photo seems to show something else"))

print("== ...when a price is cut ==")
EB.stock += [lugia(370 + i, "Lugia holo", 500, _condition=c) for i, c in enumerate(["Near mint or better"] * 4 + ["Heavily played (Poor)"])]
far()
for n, price in ((370, "420.00"), (371, "440.00"), (372, "420.00"), (373, "440.00"), (374, "420.00")):
    _by(n)["price"]["value"] = price
_by(372)["_own"] = 500
_r = far()
check("by a lot: with what it was", (_r.get(370), SAID[370]["author"]["name"]), ("<@77> 🔥 $420.00 · 23% below market · Ungraded / Raw · was $500.00", "🔥  23% below market (cut from $500.00) · Two"))
check("...not far enough, or a worn copy: a price drop like any other", (_r.get(371), _r.get(374)), ("📉 $440.00 · was $500.00 (−12%) · Ungraded / Raw", "📉 $420.00 · was $500.00 (−16%) · Ungraded / Raw"))
check("...raised again before the search knows it: nothing to say, looked up once", (_r.get(372), EB.details.count(I(372))), (None, 1))
_by(372)["price"]["value"], _ = "500.00", _by(372).pop("_own")
for n in (371, 373, 374):
    _by(n)["price"]["value"] = str(float(_by(n)["price"]["value"]) - 6)                        # (-19% to -20% of the near mint price; the worn one's is far over its own)
check("by a little, but past the line", far(), {n: "<@77> 🔥 $434.00 · 20% below market · Ungraded / Raw" for n in (371, 373)})
check("...said once, and nothing is looked up again", (far(), EB.details), ({}, []))
_by(371)["price"]["value"] = "430.00"
check("...another small cut below it is no news", (far(), EB.details), ({}, []))
Web.cards["two-u"] = prices({NM: tcg(600), LP: tcg(480), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))
check("the market price rises: that is no price cut", (far(), EB.details), ({}, []))
Web.cards["two-u"] = prices({NM: tcg(543.21), LP: tcg(432.1), HP: tcg(234.56)}, psa10=sold(2100, 1987.65))

print("== ...and its limits ==")
_r = [far(*[lugia(380 + 5 * k + i, "Lugia holo NM", 400 + i) for i in range(5)], keep=bool(k)) for k in range(2)]
check("more than eight a day for one card: a wrong price is likelier", ([sum("<@77>" in x for x in r.values()) for r in _r], [len(r) for r in _r], sorted({why_not(n) for n in _r[1]} - {None})),
      ([5, 3], [5, 5], ["already 8 for this card in 24 hours"]))
Clock.t += 86400
check("...the next day counts anew", far(lugia(391, "Lugia holo NM", 399), keep=True), {391: "<@77> 🔥 $399.00 · 27% below market · Ungraded / Raw"})
_goal = {**FAR, "watches": [{**LUGIA9, "price_alerts": [{"grade": "psa10", "below": 1600, "mention": "42"}]}]}
far(cfg=_goal)
check("a price target keeps its own @mention", far(lugia(392, "Lugia holo PSA 10", 1500, **_slab), cfg=_goal)[392], "<@42> 🔔 $1,500.00 · PSA 10 · $100 (6.2%) under your $1,600.00 target")
_off = {**FAR, "watches": [{**LUGIA9, "mention_below_market_pct": 0}]}
check("a card may have its own limit, or none", (far(lugia(393, "Lugia holo NM", 401), cfg=_off), far(lugia(394, "Lugia holo NM", 350), cfg={**FAR, "watches": [{**LUGIA9, "mention_below_market_pct": 40}]})),
      ({393: "⚪ $401.00 · Ungraded / Raw · 🔥 26% below market"}, {394: "⚪ $350.00 · Ungraded / Raw · 🔥 36% below market"}))
_both = {**FAR, "watches": [LUGIA9, {**LUGIA9, "name": "Two too", "photo": None}], "sweeps": [{"query": "(lugia,holo)", "watches": ["Two", "Two too"]}]}
far(cfg=_both)
_r = [(p["content"].split(" · ")[0], "doesn't confirm it" in p["embeds"][0]["description"]) for p in (far(lugia(395, "Lugia holo NM", 210), cfg=_both), list(SENT))[1]]
check("what a photo proves for one card proves nothing for another", sorted(_r), [("<@77> 🔥 $210.00", False), ("⚪ $210.00", True)])
Web.lookup_code = Web.csv_code = 500
db.execute("DELETE FROM meta WHERE key='tcgplayer_prices'"); db.commit()
check("no market price, only what others ask: never", [x.split(" · ", 1)[1][-24:] for x in far(lugia(396, "Lugia holo NM", 200)).values()], ["Ungraded / Raw"])
Web.lookup_code = Web.csv_code = 200
check("nobody to @mention: said at the start", [w for w in quiet_warnings({**FAR, "notify_user": ""}) if "mention_below" in w], ["'mention_below_market_pct' is set, but 'notify_user' isn't: nobody is @mentioned"])
check("the real config: on for every card, and somebody to @mention", (REAL["mention_below_market_pct"], bool(REAL["notify_user"]), [w["name"] for w in REAL["watches"] if "mention_below_market_pct" in w]), (20, True, []))

print("== seen.db and the log are public ==")
day()
_dump = "\n".join([*CLOSED.iterdump(), *db.iterdump()])
# (Whole numbers only: a ping's delay of "126.941235" seconds isn't the $235.)
_secret = re.compile(r"(?<![\d.])(?:543(?:\.21?)?|432(?:\.10?)?|234\.56|235(?:\.00?)?|1,?987(?:\.65)?|1,?988(?:\.00?)?"
                     r"|2,?100(?:\.00?)?)(?!\.?\d)|price-key")
check("(looks for these prices however they are written, and not for digits inside other numbers)",
      [bool(_secret.search(t)) for t in ("$543.21", '{"nm": 432.1}', "[234.56, 1]", "$235.", "$1,988.00", "1987.65,", "a price-key",
                                         "126.941235", "286000000235", "20:13:42.002350+00:00", "2350", "432.15")],
      [True] * 7 + [False] * 5)
check("no price of TCG Price Lookup's in seen.db, nor the key", _secret.findall(_dump), [])
check("...nor in the log", _secret.findall("".join(LOGS)), [])
check("where they come from is", json.loads(m.meta_get(db, "market_status"))["source"], "TCG Price Lookup")
check("the log's prices are what sellers ask", re.findall(r", asking (\S+ \S+)", LOGS[1])[:1], ["ungraded $403."])

finish()
