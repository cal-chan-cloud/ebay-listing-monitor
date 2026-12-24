#!/usr/bin/env python3
"""Offline tests for how the API mode recognises a card and its grade: eBay's catalogue numbers, slabs whose
title gives no grade, price targets checked against the item details, and what the ping says about it.
Run: python tests/test_api_cards.py   (the fake outside world is tests/fake_ebay.py)
"""
from fake_ebay import *

L = lambda it: m._api_listing(it, "www.ebay.com")
P = m.api_search_params
EP, RAINBOW = "9048921568", "7048929154"
LABEL = "2021 POKEMON SWORD & SHIELD EVOLVING SKIES SECRET FULL ART/RAYQUAZA VMAX PSA 10"   # PSA's label of the 218 and of the 217


# ============================================================================================
print("== searches by catalogue number ==")
keys(True)
check("every listing filed under the card", P("epid:9048921568", params={"LH_BIN": "1"}),
      {"epid": EP, "limit": "200", "sort": "newlyListed", "filter": "buyingOptions:{FIXED_PRICE},itemLocationRegion:NORTH_AMERICA"})
check("...raw copies only", P("epid:9048921568 raw")["filter"].split("NORTH_AMERICA")[1], ",conditionIds:{1000|2000|3000|4000}")
check("...slabs of some grades", [P("epid:1 grade:10|9.5")[k] for k in ("category_ids", "aspect_filter")],
      ["183454", "categoryId:183454,Grade:{10|9.5}"])
check("...one grade bucket", [P(f"epid:1 {g}")["aspect_filter"][18:] for g in ("psa10", "bgs9.5", "cgc10")],
      [f"Professional Grader:{{{GRADERS[c]}}},Grade:{{{g}}}" for c, g in (("PSA", "10"), ("BGS", "9.5"), ("CGC", "10"))])
check("what isn't one is searched as words", [P(q)["q"] for q in ("epid 9048921568", "epid:12 rwa")], ["epid 9048921568", "epid:12 rwa"])
check("its results needn't share a word, so they are never off-topic", m._query_tokens("epid:9048921568 raw"), [])
fresh_db("pages")
new_process()
EB.stock = [item(i, f"Rayquaza number {i}", 1000 + i, minutes=i, epid=EP) for i in range(450)]
_r = m.fetch_listings("www.ebay.com", "epid:" + EP)
check("over 200 listings: page by page", (len(_r), _r.total, EB.searches, [s.get("offset") for s in EB.sent]), (450, 450, 3, [None, "200", "400"]))
check("...and the pass counts them", m.full_pass_searches({"watches": [{"name": "R", "api_queries": ["epid:" + EP, "rayquaza"]}]}), 4)
EB.reset()
_r = m.fetch_listings("www.ebay.com", "epid:" + EP, params={"LH_BIN": "1", "_sop": "15", "_udlo": "1100.00", "_udhi": "1400.00"})
check("a price search takes one page, cheapest first", (len(_r), EB.searches, _r[0]["price_low"]), (200, 1, 1100.0))
_w = {"name": "R", "queries": ["a", "b", "c"], "api_queries": ["epid:1", "d", "e"], "rotate_queries": True}
check("on the API a card's api_queries all run", m.query_window(m.watch_queries(_w), m.watch_max_queries(_w, 2), 5), ["epid:1", "d", "e"])
keys(False)
check("...on the website its queries, two at a time", m.query_window(m.watch_queries(_w), m.watch_max_queries(_w, 2), 0), ["a", "b"])
keys(True)

_w = {"name": "R", "queries": ["rayquaza vmax", "ray vmax 218", "third"], "api_queries": ["epid:5 raw", "epid:5 grade:10|9.5", "epid:" + EP]}
EB.stock = [item(i, "Rayquaza VMAX 218/203", 1000, epid=EP if i < 3 else None) for i in range(6)]


def asked(w=_w):
    EB.reset()
    r = m.fetch_all("www.ebay.com", w, max_queries=m.watch_max_queries(w, 2))
    return [s.get("q") or s["epid"] for s in EB.sent], len(r), sorted(r.q_err)


check("a catalogue number with nothing under it (any more): the card's words are searched too", asked(),
      (["5", "5", EP, "rayquaza vmax", "ray vmax 218"], 6, []))
check("...and the daily budget counts them", m.full_pass_searches({"watches": [_w]}), 5)
EB.stock.append(item(7, "Rayquaza VMAX PSA 10", 1000, epid="5", slab=("PSA", "10")))
check("...not when one of its searches finds something", asked(), (["5", "5", EP], 4, []))
check("...(and the budget counts them no more)", m.full_pass_searches({"watches": [_w]}), 3)
EB.search_code = 400
check("...nor when eBay just didn't answer", asked()[0], ["5", "5", EP])
EB.search_code = 200

print("== is it the card? ==")
REAL = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
CARD = lambda start: next(w for w in REAL["watches"] if w["name"].startswith(start))


def is_card(start, title, epid=None, price=2000.0, **kw):
    w, x = CARD(start), L(item(1, title, price, **({"epid": epid} if epid else {}), **kw))
    return m.matches_filters(x["title"], w.get("require", []), w.get("exclude"), w.get("match_any")) or m.catalog_match(x, w)


for start, epid, title, want in [       # titles and catalogue numbers of live listings, 2026-12-24
    ("Rayquaza VMAX", EP, LABEL, True),
    ("Rayquaza VMAX", RAINBOW, LABEL, False),
    ("Rayquaza VMAX", None, LABEL, False),
    ("Rayquaza VMAX", EP, "2021 POKEMON SWSH EVOLVING SKIES #217/203 FULL ART SECRET RAYQUAZA VMAX PSA 10", False),
    ("Rayquaza VMAX", EP, "SEQUENTIAL PSA 10 RAYQUAZA VMAX 217 EVOLVING SKIES", False),
    ("Rayquaza VMAX", EP, "Pokemon Evolving Skies Rainbow Rayquaza VMAX PSA 10", False),
    ("Rayquaza VMAX", EP, "2021 FA/RAYQUAZA VMAX #218 PSA 10", True),
    ("Rayquaza VMAX", EP, "Rayquaza VMAX alt art PSA 10 cert #12345678 not the 217/203", True),
    ("Rayquaza VMAX", EP, "Rayquaza V Evolving Skies PSA 10", False),
    ("Rayquaza VMAX", EP, "Rayquaza VMAX Metal Card Collectible", False),
    ("Giratina V Alt", "6056229957", "Pokemon Giratina V # 186 - Lost Origin - Graded PSA 10", True),
    ("Giratina V Alt", "6056229957", "Giratina VSTAR 131/196 Lost Origin PSA 10", False),
    ("Mew ex 232", "22065243991", "PSA 10 Mew ex #232 Paldean Fates SIR", True),
    ("Mew ex 232", "22065243991", "2024 POKEMON PAF EN-PALDEAN FATES SPECIAL ILLUSTRATION RARE MEW EX PSA 10", True),
    ("Mew ex 232", "22065243991", "Mew ex 152/128 SIR - Pokemon 30th Celebration Flawless.", False),
    ("Mew ex 232", "22065243991", "BUBBLE MEWTWO EX CARD * FANTASY ART * MEW FRIENDS Paldean", False),
    ("Mew ex 232", "22065243991", "2026 UNION ARENA SLG SOLO LEVELING #064 CHOI JONG-IN PSA 10", False),
    ("Mewtwo & Mew", "6043384793", "2019 P.M. SM BLACK STAR FA/MEWTWO & MEW GX PROMO-PWR.PRTNRSHP. TINS PSA 10", True),
    ("Mewtwo & Mew", "6043384793", "Pokemon Mewtwo & Mew GX TAG TEAM GX Secret Rare Holo 242/236 Unified Minds", False),
    ("Espeon & Deoxys", "17065736030", "Nintendo Espeon & Deoxys GX TAG TEAM Holo Ultra Rare 72/236 260 HP English", False),
    ("Espeon & Deoxys", "17065736030", "Espeon & Deoxys GX Ultra Rare Holo Good duo, never been used!", True),
    ("Rayquaza 3/17", "2314420714", "2004 Rayquaza #3 Holo POP Series 1 Katsura Tabata Pokemon Near Mint", True),
    ("Rayquaza 3/17", "2314420714", "Pokemon Card Rayquaza Holo #003/017", True),
    ("Espeon 1/75", "9043371068", "Espeon holo #1 Neo Discovery 2001 Pokemon PSA 10", True),
    ("Espeon 1/75", "9043371068", "Espeon Neo Discovery 20/75 non holo", False),
]:
    ok(f"{'yes' if want else 'no ':3} {start} | {title[:84]} | {epid}", is_card(start, title, epid) == want)
ok("a page with several cards to pick from: no", not is_card("Rayquaza VMAX", "Rayquaza VMAX pick your card", EP, itemGroupType="SELLER_DEFINED_VARIATIONS"))
check("a $10 sticker filed as the Lugia: no, a real one: yes",
      [is_card("Lugia 9/111", t, "21043375737", p) for t, p in (("Pokemon Lugia credit card cover", 10.0), ("Lugia Holographic 1st Edition", 800.0))], [False, True])
check("no catalogue number in the settings: the title decides alone", m.catalog_match(L(item(1, LABEL, epid=EP)), {"name": "x", "require": ["a"]}), False)

print("== which grade? ==")
db = fresh_db("grades")
new_process()
EB.reset()
EB.stock = [item(20, "Rayquaza VMAX 218/203 holo", slab=("PSA", "10", "109329353")), item(21, "Rayquaza VMAX 218/203 PSA 9", slab=("PSA", "10", "1")),
            item(22, "Rayquaza VMAX 218/203 holo", slab=("TAG", "9")), item(23, "Graded 2021 Rayquaza VMAX", slab=("BGS", "9.5")),
            item(24, "Rayquaza VMAX 218/203"), item(25, "Rayquaza VMAX PSA 8", slab=("PSA", "8")), item(26, "Rayquaza VMAX holo", slab=()),
            item(27, "Rayquaza VMAX PSA 10?", slab=("PSA", "9")), item(28, "Rayquaza VMAX NM-MT 8 PSA91664282", slab=("PSA", "8")),
            item(29, "Rayquaza VMAX holo", slab=("CGC", "10"), _gone=True)]
_by = {it["legacyItemId"]: L(it) for it in EB.stock}
G = lambda n, **k: m.listing_grade(_by[I(n)], db, **k)
check("a slab whose title gives no grade: the item details do", G(20), ("psa10", "details"))
check("...asked once, then kept", (G(20), EB.details), (("psa10", "details"), [I(20)]))
check("a grade in the title counts, whatever the details say (they are typed in by hand)", (G(21), len(EB.details)), (("psa9", "title"), 1))
check("another grader or grade", (G(22), G(23), G(28)), (("other_graded", "details"), ("bgs9.5", "details"), ("other_graded", "details")))
check("a raw card, and a title that names a grade we don't track: nothing to ask", (G(24), G(25), len(EB.details)),
      (("ungraded", "title"), ("other_graded", "title"), 4))
check("graded, but the seller entered nothing: not a raw card", G(26), ("other_graded", "details"))
check("'PSA 10?' on a slab: the details settle it", G(27), ("psa9", "details"))
check("sold meanwhile: not known", G(29), (None, "details"))
EB.stock.append(item(30, "Rayquaza VMAX holo", slab=("PSA", "10")))
_by[I(30)], EB.details_code = L(EB.stock[-1]), 500
check("eBay doesn't answer: not known yet", G(30), (None, "details"))
EB.details_code, _n = 200, len(EB.details)
check("...asked again later; and not at all when it may not", (G(30, ask=False), len(EB.details) - _n, G(30)), ((None, "details"), 0, ("psa10", "details")))
for i in range(60, 72):
    EB.stock.append(item(i, "Rayquaza VMAX holo", slab=("PSA", "10")))
    _by[I(i)] = L(EB.stock[-1])
EB.details_code, _n = 503, len(EB.details)
_g = [G(i)[0] for i in range(60, 72)]
check("item details down: after 5 failures in a row it stops asking", (set(_g), len(EB.details) - _n), ({None}, 5))
EB.details_code = 200
_a = G(60)[0]
Clock.t += m.API_DETAILS_PAUSE + 1
check("...for 10 minutes", (_a, G(60)[0], len(EB.details) - _n), (None, "psa10", 6))
_r = m.active_asking_reference([L(item(i, "Rayquaza VMAX 218/203", 1000)) for i in range(40, 48)]
                               + [{**L(item(i, "Rayquaza VMAX 218/203", 100, slab=("PSA", "10"))), "item_id": I(i)} for i in range(50, 60)],
                               {"name": "R", "require": ["218/203"]}, {"ungraded"}, grade_of=lambda x: m.listing_grade(x, db, ask=False)[0])
check("slabs don't lower the raw asking price", _r, {"ungraded": 1000.0})
m.API["used"], m.API["reset"] = 4700, m._api_next_reset()
EB.stock.append(item(31, "Rayquaza VMAX holo", slab=("PSA", "10")))
_by[I(31)], _n = L(EB.stock[-1]), len(EB.details)
check("the day's last calls are kept for searches", (G(31), len(EB.details) - _n), ((None, "details"), 0))
m.API["used"] = 0

print("== a day with the card ==")
CFG = {"poll_interval_seconds": 0, "notify_user": "42", "price_drop_pct": 5,
       "watches": [{"name": "Ray", "queries": ["rayquaza vmax 218/203"], "api_queries": ["rayquaza vmax 218/203", "epid:" + EP],
                    "match_any": [["rayquaza", "218/203"]], "exclude": ["proxy"], "grades": ["ungraded", "psa10", "bgs10"], "min_price": 300,
                    "catalog": {"epids": [EP], "title": ["rayquaza", "vmax"], "number": "218", "not": ["217"]},
                    "price_band_query": "rayquaza vmax psa 10",
                    "price_alerts": [{"grade": "psa10", "below": 1500, "mention": "42"}]}],
       "sweeps": [{"query": "(rayquaza,giratina)", "watches": ["Ray"]}]}
Clock.start, Clock.t = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc), 0.0
db = fresh_db("day")
EB.reset()
EB.stock = ([item(100 + i, "Rayquaza VMAX 218/203 Evolving Skies", 1100 + i, minutes=3000 + i, epid=EP) for i in range(30)]
            + [item(140, "Rayquaza VMAX 218/203 Evolving Skies", 525, minutes=9000, epid=EP)]
            + [item(150 + i, "2021 Secret Full Art/Rayquaza VMAX PSA 10", 2000 + i, minutes=5000 + i, epid=EP, slab=("PSA", "10")) for i in range(5)])
CARDS.clear(); POSTS.clear()
segment(CFG, minutes=5)
check("first run: silent, and everything the title rules or the catalogue number recognise is known",
      (CARDS, db.execute("SELECT grade, COUNT(*) FROM seen GROUP BY grade ORDER BY grade").fetchall()), ([], [("psa10", 5), ("ungraded", 31)]))


def day(*new, minutes=6, cfg=CFG):
    """New listings, then one short segment -> its pings by listing."""
    CARDS.clear()
    EB.details.clear()
    EB.stock += new
    code, out, log = segment(cfg, minutes=minutes)
    assert code == 0 and "error" not in log.lower(), log[-1500:]
    return {c["id"]: c for c in CARDS}


_c = day(item(200, LABEL, 1400, minutes=2, epid=EP, slab=("PSA", "10", "109329353")))
ok("PSA's own label, under the target: an @mention that says why to check", _c.get(I(200), {}).get("mention") == "42" and _c[I(200)]["unsure"]
   and "catalogue number" in _c[I(200)]["notes"] and "[109329353](https://www.psacard.com/cert/109329353)" in _c[I(200)]["notes"], _c)
_c = day(item(201, LABEL.replace("PSA 10", "217 PSA 10"), 300, minutes=2, epid=EP, slab=("PSA", "10")),
         item(202, LABEL, 301, minutes=2, epid=RAINBOW, slab=("PSA", "10")))
check("the rainbow 217 never pings, misfiled or not", _c, {})
_c = day(item(203, LABEL, 310, minutes=2, epid=EP, slab=("PSA", "10")))
check("a $310 'PSA 10' only the catalogue number vouches for: a plain ping", [(c["event"], c["mention"]) for c in _c.values()], [("new", None)])
_c = day(item(204, "Rayquaza VMAX 218/203 Holo", 1000, minutes=2, slab=("PSA", "9")), item(205, "Rayquaza VMAX 218/203 Holo", 1001, minutes=2, slab=("PSA", "10", "77")),
         item(206, "Rayquaza VMAX 218/203 Holo", 1002, minutes=2))
check("no grade in the title: a PSA 9 stays quiet, a PSA 10 @mentions, a raw copy pings as raw",
      sorted((i, c["grade"], c["mention"]) for i, c in _c.items()), [(I(205), "psa10", "42"), (I(206), "ungraded", None)])
ok("...the ping says where the grade comes from", "item details" in _c[I(205)]["notes"] and _c[I(205)]["unsure"] and not _c[I(206)]["notes"])
check("...and each slab was looked up once", sorted(EB.details), [I(204), I(205)])
check("the next run: nothing new to say", day(), {})
_c = day(item(207, "Rayquaza VMAX 218/203 PSA 10", 1200, minutes=2, slab=("PSA", "9", "12345678")), item(208, "Rayquaza VMAX 218/203 PSA 10", 1201, minutes=2),
         item(209, "Rayquaza VMAX 218/203 PSA 10", 1202, minutes=2, slab=("PSA", "10", "23456789")), item(210, "Rayquaza VMAX 218/203 PSA 10", 1203, minutes=2, slab=("PSA", "10"), _gone=True))
check("a PSA 10 by its title always @mentions", [c["mention"] for c in _c.values()], ["42"] * 4)
ok("...with a warning when the details say PSA 9", "eBay's item details say PSA 9" in _c[I(207)]["notes"] and _c[I(207)]["unsure"], _c[I(207)])
ok("...or that the card is ungraded", "ungraded card" in _c[I(208)]["notes"] and _c[I(208)]["unsure"], _c[I(208)])
ok("...or that it's gone", "gone already" in _c[I(210)]["notes"], _c[I(210)])
ok("...and just the certificate when they agree", "⚠️" not in _c[I(209)]["notes"] and "23456789" in _c[I(209)]["notes"] and not _c[I(209)]["unsure"], _c[I(209)])
EB.details_code = 500
_c = day(item(211, "Rayquaza VMAX 218/203 Holo", 1300, minutes=2, slab=("PSA", "10")), item(212, "Rayquaza VMAX 218/203 PSA 10", 1301, minutes=2))
check("details can't be read: a titled PSA 10 pings anyway, an unknown slab waits", list(_c), [I(212)])
EB.details_code = 200
check("...until they can", [(i, c["mention"]) for i, c in day().items()], [(I(211), "42")])
_c = day(item(213, "Rayquaza VMAX 218/203 PSA 10", 1350, minutes=2, opts=("AUCTION", "FIXED_PRICE"), currentBidPrice={"value": "5.00", "currency": "USD"}),
         item(214, "Rayquaza VMAX 218/203 PSA 10", 9999, minutes=2, opts=("AUCTION",), currentBidPrice={"value": "5.00", "currency": "USD"}))
check("an auction with Buy It Now pings at that price, a plain auction doesn't", [(i, c["price"]) for i, c in _c.items()], [(I(213), 1350.0)])

print("== a price cut under the target ==")
_it = next(it for it in EB.stock if it["legacyItemId"] == I(150))
_it["title"], _it["price"]["value"] = "2021 Secret Full Art/Rayquaza VMAX", "1450.00"        # (the grade left the title too)
EB.sent.clear()
_c = day(minutes=16)
check("found by a price search through the catalogue number and the grade", [(i, c["event"], c["mention"], c["grade"]) for i, c in _c.items()],
      [(I(150), "price_alert", "42", "psa10")])
_bands = [s.get("q") or s["aspect_filter"][18:22] for s in EB.sent if s["sort"] == "price"]
check("the price searches take turns: words, catalogue number", _bands[:2], ["rayquaza vmax psa 10", "Prof"])

_c = day(item(230, "Rayquaza VMAX 218/203 PSA 10?", 1400, minutes=5000, slab=("BGS", "10")), minutes=16, cfg={**CFG, "sweeps": []})
check("...never pinging a slab that turns out to have another grade", (_c, EB.details), ({}, [I(230)]))
_c = day(item(231, "Rayquaza VMAX 218/203 Holo", 1600, minutes=2, slab=("PSA", "10")))
_it = EB.stock[-1]
_it["price"]["value"], _it["_slab"] = "1490.00", ("PSA", "9")      # the seller corrects the grade and cuts the price
check("a slab the seller has corrected to PSA 9 meanwhile: no @mention, and it isn't followed as a PSA 10 any more",
      ([c["grade"] for c in _c.values()], day(minutes=16), db.execute("SELECT grade FROM details WHERE item_id=?", (I(231),)).fetchone()),
      (["psa10"], {}, ("psa9",)))

print("== when the rules change ==")
_it = next(it for it in EB.stock if it["legacyItemId"] == I(140))
_it.update(conditionId="2750", condition="Graded", _slab=("PSA", "10", "140978564"))        # known since the first run as a $525 raw copy
m.MATCHER_VERSION += "-next"
_c = day(item(220, "Rayquaza VMAX 218/203", 1105, minutes=2))
check("an old 'raw' copy turns out to be a slab: recorded quietly; the new listing pings", list(_c), [I(220)])
check("...with its grade and the target marked as seen", db.execute("SELECT grade, price_alerted FROM seen WHERE item_id=?", (I(140),)).fetchone(), ("psa10", 1))
check("...also in the runs after", day(), {})

print("== the typical price ==")
db = fresh_db("reference")
EB.reset()
EB.stock = ([item(400 + i, "Rayquaza VMAX 218/203 PSA 10", 2000 + 10 * i, minutes=3000 + i, epid=EP, slab=("PSA", "10")) for i in range(8)]
            + [item(420 + i, "Rayquaza VMAX 218/203 holo", 3000 + i, minutes=4000 + i, epid=EP, slab=("PSA", "10")) for i in range(8)]
            + [item(430, "Rayquaza VMAX 218/203 holo", 3100, minutes=4100, epid=EP, slab=("PSA", "10"), _gone=True)])
segment({**CFG, "sweeps": []}, minutes=5)          # (a group search would have looked them up just before)
check("slabs whose title gives no grade count from the first pass on (or old listings would slip under it in the second)",
      json.loads(m.meta_get(db, "ask_ref:Ray")), {"psa10": 2037.5})
check("...looked up once each, the one sold meanwhile too", sorted(EB.details), [I(420 + i) for i in range(8)] + [I(430)])

print("== the group searches' date window ==")
new_process()
_t = {"key": "sweep:x", "kind": "sweep", "every": 120.0}
_win = [m.sweep_window(_t)]
m.sweep_answered(_t, None, 200)
_win.append(m.sweep_window(_t))
m.sweep_answered(_t, 1800, 400)
_win.append(round(m.sweep_window(_t)))
m.sweep_answered(_t, 630, 400)
_win.append(round(m.sweep_window(_t)))
for _ in range(9):
    m.sweep_answered(_t, 840, 10)
_win.append(m.sweep_window(_t))
check("first a plain search; 30 min; less when over 200 fit; never under two rounds and eBay's delay; back to 30 min", _win, [None, 1800.0, 840, 840, 1800.0])
Clock.t += 1201
check("after a gap the window doesn't cover: a plain search", m.sweep_window(_t), None)
m.sweep_answered(_t, None, 200)
m.API["pace"] = 10.0
check("a stretched interval stretches the window", m.sweep_window(_t), 3000.0)
m.API["pace"] = 1.0

print("== the ping as Discord gets it ==")
_sent, _real_post = [], m.requests.post
m.requests.post = lambda url, json=None, timeout=None, **k: _sent.append(json) or Resp(204)


def ping(price=1400.0, feedback=(484, 100.0), notes=(), unsure=False, **kw):
    x = {**L(item(300, LABEL, price, minutes=3)), "feedback": feedback, "_notes": list(notes), "_unsure": unsure}
    _REAL_CARD("https://discord.test/wh", "Rayquaza VMAX Alt Art 218/203 (Evolving Skies)", x, "psa10", **kw)
    e = _sent[-1]["embeds"][0]
    return _sent[-1]["content"], e["description"], {f["name"]: f["value"] for f in e["fields"]}


_t, _d, _f = ping(mention="42", alert_threshold=1500.0)
check("a target ping's first line", _t.split(" · ")[:3], ["<@42> 🔔 $1,400.00", "PSA 10", "$100 (6.7%) under your $1,500.00 target"])
check("the seller's feedback is a field, without a warning", (_f["Seller feedback"], "⚠️" in _d), ("484 (100% positive)", False))
_t, _d, _f = ping(mention="42", alert_threshold=1500.0, notes=["📇 note one", "Certificate [1](https://x)"], unsure=True)
ok("a doubtful one says so on the phone too", "PSA 10 · CHECK THE PHOTO · $100" in _t and "📇 note one\nCertificate [1](https://x)\n\n**[View" in _d, (_t, _d))
ok("almost no history: a warning", "almost no history** (feedback score 3)" in ping(feedback=(3, 100.0))[1])
ok("...not on a $40 card", "⚠️" not in ping(price=40.0, feedback=(0, 0.0))[1])
ok("poor feedback: a warning", "only 91.5% positive" in ping(feedback=(2210, 91.5))[1])
_t, _d, _f = ping(feedback=None)
ok("no feedback in eBay's answer: nothing said", "Seller feedback" not in _f and "⚠️" not in _d)
m.requests.post = _real_post
check("feedback as eBay sends it", L(item(301, "x", seller={"username": "u", "feedbackPercentage": "99.8", "feedbackScore": 1234}))["feedback"], (1234, 99.8))
ok("no seller's name is kept", not any("username" in json.dumps(r, default=str) for r in [L(item(302, "x", seller={"username": "u"}))])
   and not {"seller", "username"} & {c[1] for t in ("seen", "gone", "pings", "details") for c in db.execute(f"PRAGMA table_info({t})")})

print("== the real settings ==")
new_process()
EB.quota = 5000
_c = m.effective_config(REAL)
check("no warnings", quiet_warnings(REAL), [])
_day = sum(86400 / t["every"] for t in m.scan_tasks(_c)) + (m.full_pass_searches(_c) + 5) * 86400 / _c["poll_interval_seconds"]
ok(f"a day costs about {_day:,.0f} of 5,000 calls", _day < 0.93 * 5000)
ok("every price target has a price search by catalogue number too",
   all(len(t["api_queries"]) == 2 and t["api_queries"][1].endswith(" psa10") for t in m.scan_tasks(_c) if t["kind"] == "band"))
_bad = json.loads(json.dumps(REAL))
_bad["watches"][0].update(api_queries="epid:1", catalog={"epids": "12", "number": "x", "nto": []})
_bad["watches"][1]["queries"].append("epid:5")
_bad["watches"][2]["api_queries"] = ["epid:5 rwa"]
check("mistakes in them are named", [any(k in w for w in quiet_warnings(_bad)) for k in
      ("'api_queries' must be a list", "needs \"epids\"", "needs \"title\"", "digits only", "unknown key 'nto'", "'epid:5'", "'epid:5 rwa'")], [True] * 7)
ok("the keys and tokens never reached a log", not NOTE.search(LOG.getvalue()))

finish()
