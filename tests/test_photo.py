#!/usr/bin/env python3
"""Offline tests for the photo check: listings whose title doesn't name the card ("mew psa 10").
Run: python tests/test_photo.py   (the fake outside world is tests/fake_ebay.py)

The first part drives the monitor with a fake photo check. The second one tests photo_check.py itself: how it judges
what was read, and, with the packages in requirements-photo.txt, recognising a drawn card in a drawn photo.
"""
from fake_ebay import *

P = m.api_search_params
MEW = {"name": "Mew ex 232/091", "queries": ["mew ex 232/091"], "match_any": [["mew ex", "232/091"]], "exclude": ["mewtwo", "347/190", "japanese"],
       "grades": ["ungraded", "psa10"], "min_price": 100, "price_band_query": "mew ex 232 psa 10",
       "photo": {"art": "mew232", "number": "232/091"}, "price_alerts": [{"grade": "psa10", "below": 2000, "mention": "42"}]}
RAY = {"name": "Rayquaza 3/17", "queries": ["rayquaza 3/17 pop series"], "match_any": [["rayquaza", "3/17", "pop series"]], "exclude": ["non holo"],
       "grades": ["ungraded"], "photo": {"art": "raypop3", "number": "3/17", "strict": True, "not": ["gold star"]}}
CFG = {"watches": [MEW, RAY], "sweeps": [{"query": "(mew,rayquaza)", "watches": [MEW["name"], RAY["name"]]}], "allowed_regions": ["US", "CA"],
       "target_searches": [{"watches": [MEW["name"]], "card_names": ["Mew ex"]}], "api": {}}
L = lambda title, price=700.0, **kw: m._api_listing(item(1, title, price, **kw), "www.ebay.com")


# ============================================================================================
print("== which listings are worth a look ==")
keys(True)
new_process()
_ask = lambda title, price=700.0, **kw: sorted(n.split()[0] for n in m.photo_candidates(L(title, price, **kw), CFG["watches"]))
for title, want in [
    ("mew psa 10", ["Mew", "Rayquaza"]), ("Pokémon card scarlet & violet 151", ["Mew", "Rayquaza"]),
    ("Mew V 060/159 Crown Zenith", ["Mew", "Rayquaza"]),              # sellers mistype the number...
    ("Mew ex 347/190 Shiny Treasure", ["Mew", "Rayquaza"]),           # ...even one that rules the card out by title
    ("Mewtwo ex card", ["Rayquaza"]), ("Pokemon mew card Japanese", []),
    ("Pokemon card lot of 5", []), ("Mew jumbo card", []), ("Mew ex booster box", []), ("Mew ex gold metal card", []),
    ("Custom Mew ex", []), ("Pokemon holo - pick your card", []), ("Choose your card! Mew", []), ("Mew fan art card", []),
    ("Mew ex proxy", []), ("Mini Mew slab keychain", []), ("Rayquaza holo reprint", []), ("Rayquaza gold star holo", ["Mew"]), ("Rayquaza non holo", ["Mew"])]:
    check(f"{title!r}", _ask(title), want)
check("...a price outside the card's window", _ask("mew psa 10", 60), ["Rayquaza"])
check("...an auction, or several variations", (_ask("mew psa 10", opts=("AUCTION",)), _ask("mew psa 10", itemGroupType="SELLER_DEFINED_VARIATIONS")), ([], []))
_named = lambda title: m.photo_candidates(L(title), [RAY])["Rayquaza 3/17"]["named"]
check("a title with the card's own number says so", [_named(t) for t in ("Rayquaza 003/017", "Rayquaza 3 / 17 2004", "Rayquaza 13/17", "Rayquaza 3/170", "Rayquaza #3")],
      [True, True, False, False, False])
check("...in the usual spellings", [m._title_has_number(t, n) for t, n in (("Azumarill H04/H32", "H4/H32"), ("Slowking h22 aquapolis", "H22/H32"), ("Azumarill H14/H32", "H4/H32"),
                                                                       ("Espeon No. 196", "No.196"), ("Luffy OP05-119", "OP05-119"), ("Mew ex 232/91", "232/091"))],
      [True, True, False, True, True, True])

print("== its searches ==")
_eff = lambda c=CFG: m.effective_config(c)
kinds = lambda c=CFG: [t["kind"] for t in m.scan_tasks(_eff(c)) if t["kind"] in ("photo", "alike")]


def start(off="", cfg=CFG, conn=None):
    Photos.reset(off)
    with contextlib.redirect_stdout(io.StringIO()) as out:
        m.photo_start(_eff(cfg), conn)
    return out.getvalue().strip()


check("without its packages: titles only, and the log says why", (start("ModuleNotFoundError: No module named 'cv2'"), kinds()),
      ("photo check: off (ModuleNotFoundError: No module named 'cv2'); listings are recognised by their titles only", []))
check("on", (start(), kinds()), ("photo check: on, 2 cards", ["photo", "alike"]))
check("...not without cards to look for", (start(cfg={**CFG, "watches": [{k: v for k, v in MEW.items() if k != "photo"}]}), m.PHOTO["check"]), ("", None))
check("...nor switched off in config", start(cfg={**CFG, "api": {"photo_interval_seconds": 0}}), "")
keys(False)
check("...nor on the website, which shows small pictures only", (start(), m.PHOTO["check"]), ("", None))
keys(True)
start()
_new, _alike = (next(t for t in m.scan_tasks(_eff()) if t["kind"] == k) for k in ("photo", "alike"))
check("everything new from $100, whatever its title", P(_new["query"], params={**_new["params"], "_since": "2026-12-24T18:00:00Z"}),
      {"category_ids": "183454", "limit": "200", "sort": "newlyListed", "filter":
       "buyingOptions:{FIXED_PRICE},itemLocationRegion:NORTH_AMERICA,price:[100.00],priceCurrency:USD,itemStartDate:[2026-12-24T18:00:00Z]"})
check("a picture search: slabs of the target's grade, the most alike first", P("alike: Mew", params={**_alike["params"], "_picture": b"x", "_grade": "psa10",
      "_udlo": "800.00", "_udhi": "2000.00"}), {"category_ids": "183454", "aspect_filter": f"categoryId:183454,Professional Grader:{{{GRADERS['PSA']}}},Grade:{{10}}",
      "limit": "60", "filter": "buyingOptions:{FIXED_PRICE},itemLocationRegion:NORTH_AMERICA,price:[800.00..2000.00],priceCurrency:USD"})
check("...only for cards with a price target", _alike["watches"], [MEW["name"]])
check("their results needn't share a word", (m._query_tokens("photo: everything new from $100"), m._query_tokens("alike: Mew ex 232/091")), ([], []))

print("== found by the photo ==")
db = fresh_db("photo")


def run(minutes=12, cfg=CFG, **kw):
    """One segment -> its pings [(listing, card, event, mention)], and the log."""
    CARDS.clear()
    _, _, log = segment(cfg, minutes=minutes, **kw)
    return [(int(c["id"]) - 286000000000, c["watch"].split()[0], c["event"], c["mention"]) for c in CARDS], log


notes = lambda: CARDS[-1]["notes"]
Photos.reset()
EB.reset()
OLD = [item(1 + i, "Mew ex 232/091 SIR Paldean Fates", 900 + i, minutes=9000 + i, _looks="mew232") for i in range(4)] + \
      [item(9, "Rayquaza 3/17 POP Series 1", 300, minutes=9000, _looks="raypop3")]
EB.stock = list(OLD)
check("(first run: silent)", run()[0], [])
EB.stock += [item(20, "mew", 700, minutes=1, _looks="mew232"),                                  # a sweep finds it by its name
             item(21, "Pokemon card scarlet & violet 151", 650, minutes=1, _looks="mew232"),    # only the search for everything new does
             item(22, "Mew ex shiny card", 500, minutes=1, _looks="another mew"),
             item(23, "Pokemon card binder find", 400, minutes=1, _looks="a dog"),
             item(24, "mew card", 30, minutes=1, _looks="mew232"),                              # cheaper than anything worth a look
             item(26, "mew", 710, minutes=1, country="GB", _looks="mew232")]                    # not sold from the US or Canada
EB.sent = []
_got, _log = run()
check("titles that don't name the card, found by their photos", sorted(_got), [(20, "Mew", "new", None), (21, "Mew", "new", None)])
_all = [s for s in EB.sent if s.get("category_ids") and "aspect_filter" not in s]
ok("...it asks for what went up since a little before the last look", _all and all("itemStartDate:[" in s["filter"] for s in _all), _all[:2])
_saw = [min(s["_at"] for s in EB.sent if s["_at"] >= c["at"] - timedelta(seconds=60) and ("q" in s) == (c["id"] == I(20)) and "aspect_filter" not in s and "epid" not in s) for c in CARDS]
ok("...a photo that has been looked at isn't kept waiting for the next search", all((c["at"] - s).total_seconds() <= 10 for c, s in zip(CARDS, _saw)), [(c["at"], s) for c, s in zip(CARDS, _saw)])
ok("...the ping says so", "recognised by its photo (number on the card)" in notes() and not CARDS[-1]["unsure"], notes())
ok("...and the log", "[Mew ex 232/091] recognised by photo (number on the card; 99 points, 20 cells): $650.00 Pokemon card scarlet" in _log and "'recognised': 2" in _log)
check("...each photo is looked at once; none under $40, none of a listing its title identifies", sorted(int(i) - 286000000000 for i in Photos.asked if isinstance(i, str)), [20, 21, 22, 23])
Photos.reset()
check("the next segment: said once", run()[0], [])
check("...and no photo again", [i for i in Photos.asked if isinstance(i, str)], [])
check("(kept in the database)", sorted(r[0] for r in db.execute("SELECT item_id FROM photos")), [I(20), I(21)])
next(it for it in EB.stock if it["legacyItemId"] == I(20))["price"]["value"] = "500.00"
check("its price drops: pinged like any other listing of the card", run()[0], [(20, "Mew", "drop", None)])
Photos.reset()
EB.stock.append(item(25, "Pokemon card, great condition", 640, minutes=300, _looks="mew232"))
check("up for 5 hours, since before the last look: not looked at", (run()[0], Photos.asked), ([], []))
Clock.t += 2700                                                                              # (the monitor was off for 45 minutes)
EB.stock.append(item(27, "Pokemon card, holo", 350, minutes=30, _looks="raypop3"))
check("went up while the monitor was off, half an hour ago: pinged", run()[0], [(27, "Rayquaza", "new", None)])

print("== a price target ==")
Photos.answer = {"mew232": {"grade": "psa10", "why": "number on the label"}}
EB.stock.append(item(30, "Graded pokemon card", 1500, minutes=1, slab=("PSA", "10", "12345678"), _looks="mew232"))
check("a slab under the target whose title says nothing: @mention", run()[0], [(30, "Mew", "new", "42")])
ok("...its grade from the label, confirmed by eBay's item details", "by its photo (number on the label)" in notes() and "certificate" in notes().lower()
   and CARDS[-1]["grade"] == "psa10" and not CARDS[-1]["unsure"], CARDS[-1])
EB.stock.append(item(31, "mew psa 10", 1400, minutes=1, _looks="mew232"))
check("...one that eBay has as an ungraded card: with a warning", (run()[0], "The label in the photo says PSA 10, but eBay has it as an ungraded card" in notes(), CARDS[-1]["unsure"]),
      ([(31, "Mew", "new", "42")], True, True))
Photos.answer = {"mew232": {"grade": "psa9"}}
EB.stock.append(item(32, "mew psa 10", 1300, minutes=1, slab=("PSA", "10"), _looks="mew232"))
check("...one whose label reads PSA 9: not a grade this card alerts on", run()[0], [])
Photos.answer = {"mew232": {"sure": False, "why": "artwork and language"}}
EB.stock.append(item(33, "mew psa 10", 1350, minutes=1, slab=("PSA", "10"), _looks="mew232"))
check("its number can't be read: the ping asks to check it", (run()[0], "The small print isn't readable there" in notes(), CARDS[-1]["unsure"]), ([(33, "Mew", "new", "42")], True, True))
EB.stock.append(item(34, "mew psa 10", 500, minutes=1, slab=("PSA", "10"), _looks="mew232"))
check("...and far below the target it is no @mention", run()[0], [(34, "Mew", "new", None)])

print("== what the photo says about a listing found by its title ==")
Photos.reset()
Photos.answer = {"mew232": {"grade": "psa10"}}
_slab = dict(slab=("PSA", "10", "12345678"), _name="Mew ex")
EB.stock.append(item(40, "Mew ex 232/091 PSA 10", 1700, minutes=1, _looks="mew232", **_slab))
check("under the target: the photo confirms it", (run()[0], "The photo shows this card, PSA 10 on the label" in notes(), CARDS[-1]["unsure"]), ([(40, "Mew", "new", "42")], True, False))
EB.stock.append(item(41, "Mew ex 232/091 PSA 10", 1600, minutes=1, _looks="a sticker", **_slab))
check("...or doubts it, but pings all the same", (run()[0], "isn't recognised in the photo" in notes(), CARDS[-1]["unsure"]), ([(41, "Mew", "new", "42")], True, True))
Photos.answer = {}
EB.stock += [item(42, "Mew ex 232/091", 800, minutes=1, _looks="mew232")]
Photos.asked.clear()
check("any other listing: nothing if it fits", (run()[0], "photo" in notes()), ([(42, "Mew", "new", None)], False))
check("...and one look at its photo is enough", [i for i in Photos.asked if i == I(42)], [])
EB.stock += [item(43, "Mew ex 232/091", 810, minutes=1, _looks="a sticker")]
check("...a warning if it doesn't", (run()[0], "isn't recognised in the photo" in notes()), ([(43, "Mew", "new", None)], True))
Photos.answer = {"mew232": {"grade": "psa10"}}
EB.stock += [item(45, "Mew ex 232/091 holo", 820, minutes=1, _looks="mew232")]
check("...or if it shows a slab that is sold as an ungraded card", (run()[0], "The label in the photo reads PSA 10" in notes()), ([(45, "Mew", "new", None)], True))
_say = lambda grade="psa10", **a: m.photo_notes({"watch": "Mew", "sure": True, "other": False, "why": "number on the card", "grade": None, **a}, grade)
check("another print", _say(watch=None, other=True, why="the label says JPN"), ("⚠️ **The photo seems to show another card or print** (the label says JPN): check it", True))
check("another grade", _say(grade="psa10", **{}) and m.photo_notes({"watch": "Mew", "sure": True, "other": False, "why": "", "grade": "psa9"}, "psa10"),
      ("⚠️ **The label in the photo reads PSA 9**: check it", True))
check("nothing to say: unreadable, not loaded, or not looked at", [_say(watch=None), _say(sure=False), m.photo_notes({"error": "x"}, "psa10"), m.photo_notes(None, "psa10")], [(None, False)] * 4)
Photos.reachable = False
EB.stock += [item(44, "Mew ex 232/091 PSA 10", 1650, minutes=1, _looks="mew232", **_slab)]
_got, _log = run()
check("the photo can't be loaded: the ping doesn't wait for it", (_got, "photo" in notes()), ([(44, "Mew", "new", "42")], False))
ok("...and the log counts it", "'before a ping: photo not loaded': 1" in _log and "(median 1.0 s)" in _log, _log[-300:])

print("== eBay's picture search ==")
Photos.reset()
Photos.answer = {"mew232": {"grade": "psa10", "why": "number on the label"}}
_far = item(50, "Pokemon slab from my collection", 2600, minutes=60 * 24 * 30, slab=("PSA", "10"), _looks="mew232")
EB.stock.append(_far)
EB.sent = []
check("an old listing without the card's name, above the target: nothing", run(minutes=70)[0], [])
_pics = [s for s in EB.sent if s.get("_picture")]
ok("...it runs every 30 minutes, with the photo of a real copy", 2 <= len(_pics) <= 3 and {s["_picture"] for s in _pics} == {"mew232"}
   and all("price:[800.00..2000.00]" in s["filter"] and "Grade:{10}" in s["aspect_filter"] for s in _pics), _pics)
_far["price"]["value"] = "1800.00"
_got, _log = run(minutes=70)
check("its price is cut under the target: found, with an @mention", (_got, "recognised by its photo" in notes()), ([(50, "Mew", "new", "42")], True))
check("...once", run(minutes=70)[0], [])
_far["price"]["value"] = "2600.00"
run(minutes=70)
_plain = {**CFG, "target_searches": []}
EB.sent = []
run(minutes=40, cfg=_plain)
check("no photo of a real copy yet: no picture search", [s for s in EB.sent if s.get("_picture")], [])

print("== when something is wrong ==")
Photos.reset()
EB.stock = OLD + [item(100 + i, "Pokemon card", 200 + i, minutes=1, _looks="mew232") for i in range(12)]
_got, _log = run()
check("a picture that fits too much: six pings an hour, the rest is recorded silently", (len(_got), "over 6 listings recognised by photo within an hour" in _log,
      db.execute("SELECT COUNT(*) FROM seen WHERE CAST(item_id AS INTEGER) BETWEEN ? AND ?", (int(I(100)), int(I(111)))).fetchone()[0]), (6, True, 12))
Photos.reset()
Photos.reachable = False
POSTS.clear()
EB.stock = OLD + [item(200 + i, "Pokemon card", 200 + i, minutes=1, _looks="a dog") for i in range(40)]
_t, _got = Clock.t, run(minutes=60)
check("eBay's photos can't be loaded: said once, without a notification", [(p["title"], p["silent"], p["mention"]) for p in POSTS], [("ℹ️ Photo check", True, None)])
ok("...it stops trying in this segment", "photo check off" in _got[1] and len([i for i in Photos.asked if isinstance(i, str)]) == 40 and Photos.closed == 1, (len(Photos.asked), Photos.closed))
ok("...and the monitor goes on", 3500 < Clock.t - _t < 3700 and _got[0] == [], Clock.t - _t)
EB.stock.append(item(250, "Mew ex 232/091", 820, minutes=1, _looks="mew232"))
check("...as before", run()[0], [(250, "Mew", "new", None)])
Clock.t += 3600
EB.stock = OLD + [item(300 + i, "Pokemon card", 200 + i, minutes=1, _looks="a dog") for i in range(40)]
run()
check("...the next segment tries again, and says nothing new", len(POSTS), 1)
Photos.reset()
EB.stock = list(OLD)
_passes = run(minutes=60)[1].count("scanned")
ok(f"an hour without news: no busy loop ({_passes} passes)", _passes < 130, _passes)
_was = m.photo_candidates
m.photo_candidates = lambda *a: 1 / 0
EB.stock.append(item(400, "Mew ex 232/091", 790, minutes=1, _looks="mew232"))
check("a bug in it doesn't stop the pings", [g for g in run()[0] if g[0] == 400], [(400, "Mew", "new", None)])
m.photo_candidates = _was

print("== a card added while the monitor runs ==")
db = fresh_db("photo_added")
Photos.reset()
EB.stock = OLD + [item(500, "Pokemon card from 2003", 170, minutes=9000, _looks="slowh22")]
_got = run()[0]
_slow = {"name": "Slowking H22/H32", "queries": ["slowking h22"], "match_any": [["slowking", "h22"]], "grades": ["ungraded"], "photo": {"art": "slowh22", "number": "H22/H32"}}
_more = {**CFG, "watches": CFG["watches"] + [_slow], "sweeps": [{"query": "(mew,rayquaza,slowking)", "watches": [MEW["name"], RAY["name"], _slow["name"]]}]}
check("(first run, then the card joins: silent)", (_got, run(cfg=_more)[0], m.meta_get(db, f"seeded:{_slow['name']}")), ([], [], None))
EB.stock.append(item(501, "Pokemon card Aquapolis", 175, minutes=1, _looks="slowh22"))
check("only its photo gives its first new listing away: pinged, hours before the card's first full pass", run(cfg=_more)[0], [(501, "Slowking", "new", None)])

print("== a mistyped number, and a dear printing with a floor of its own ==")
db = fresh_db("photo_floor")
Photos.reset()
_mew = {**MEW, "catalog": {"epids": [7], "title": ["mew ex"], "number": "232"}}
_luffy = {"name": "Luffy ST26-005 SP", "queries": ["luffy st26-005"], "match_any": [["luffy", "st26-005"]], "grades": ["ungraded"], "min_price": 300,
          "min_price_named": {"price": 120, "title": ["sp"]}, "photo": {"art": "luffy26p1", "number": "ST26-005"}}
_two = {**CFG, "watches": [_mew, _luffy], "sweeps": [{"query": "(mew,luffy)", "watches": [_mew["name"], _luffy["name"]]}], "target_searches": []}
EB.stock = OLD[:4] + [item(600, "Luffy ST26-005 SP", 330, minutes=9000, _looks="luffy26p1")]
check("(first run: silent)", run(cfg=_two)[0], [])
EB.stock += [item(601, "Mew ex 205/165 full art", 700, minutes=1, _looks="mew232"),             # the photo shows the 232/091
             item(602, "Mew ex 205/165 full art", 710, minutes=1, _looks="another mew"),        # it is what it says
             item(603, "Luffy ST26-005 One Piece", 150, minutes=1, _looks="luffy26p1"),         # the SP, whatever the title leaves open
             item(604, "Luffy ST26-005 One Piece", 160, minutes=1, _looks="the base card"),     # (its signed or graded copies cost as much)
             item(605, "Luffy ST26-005 SP One Piece", 170, minutes=1, _looks="luffy26p1"),
             item(606, "Luffy One Piece card", 60, minutes=1, _looks="luffy26p1")]              # less than any copy of it may cost
_got, _log = run(cfg=_two)
check("a title with another card's number, a $150 copy that doesn't say which printing it is: by their photos", sorted(_got),
      [(601, "Mew", "new", None), (603, "Luffy", "new", None), (605, "Luffy", "new", None)])
_said = {int(c["id"]) - 286000000000: "recognised by its photo" in c["notes"] for c in CARDS}
check("...which the ping says", _said, {601: True, 603: True, 605: False})
check("...once", run(cfg=_two)[0], [])
_settles = lambda title, price, w=_luffy, **kw: m.title_settles(L(title, price, **kw), w)
check("a title that says it all leaves nothing to a photo, but for a price of the dear printing only",
      [_settles("Luffy ST26-005", 330), _settles("Luffy ST26-005", 60), _settles("Luffy ST26-005 SP", 150), _settles("Luffy ST26-005", 150), _settles("Luffy OP05-119", 330),
       _settles("Mew ex 232/091", 700, _mew), _settles("mew psa 10", 700, _mew), _settles("Mew ex 232/091 no. 205/165", 700, _mew), _settles("Mew ex SIR", 700, _mew, epid=7)],
      [True, True, True, False, False, True, False, True, True])
Photos.reset()
_apart = {**_two, "sweeps": [{"query": "(mew,luffy)", "watches": [_mew["name"]]}]}                # (the Luffy isn't in this group)
EB.stock.append(item(607, "Luffy ST26-005 SP", 340, minutes=1, _looks="luffy26p1"))
check("a listing that names another watched card: left to that card's own searches, no photo", (run(cfg=_apart)[0], [i for i in Photos.asked if i == I(607)]),
      ([(607, "Luffy", "new", None)], []))
db.execute("INSERT OR REPLACE INTO photos VALUES (?,?,?,?,?,?)", (I(607), _luffy["name"], None, 1, "number on the card", m.datetime.now(timezone.utc).isoformat()))
db.commit()
next(it for it in EB.stock if it["legacyItemId"] == I(607))["price"]["value"] = "110.00"
check("...and marked down below what any copy may cost: a price drop, nothing about its photo", (run(cfg=_two)[0], "photo" in notes()), ([(607, "Luffy", "drop", None)], False))

print("== settings ==")
_warn = lambda photo: [w for w in quiet_warnings({**CFG, "watches": [{**MEW, "photo": photo}]}) if "photo" in w]
with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
    REAL = json.load(f)
check("the real config: no warnings, and every card has photo settings", ([w for w in quiet_warnings(REAL) if "photo" in w], len(m.photo_cards(REAL["watches"])) == len(REAL["watches"])), ([], True))
check("typos are reported", [len(_warn(p)) for p in ({"art": "mew232", "number": "232/091"}, {"art": "mew233", "number": "232/091"}, {"art": "mew232"}, {"art": "mew232", "number": 232},
                                                      {"art": "mew232", "number": "232/091", "language": "jp"}, {"art": "mew232", "number": "232/091", "stict": True})], [0, 1, 1, 1, 1, 1])


# ============================================================================================
# photo_check.py itself
# ============================================================================================
_spec = importlib.util.spec_from_file_location("real_photo_check", os.path.join(ROOT, "photo_check.py"))
pc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pc)

print("== the number on the card, as the reader sees it ==")
for number, lines, want in [      # read in photos of live listings, 2026-12-24
    ("232/091", ["weakness", "232/091"], True), ("232/091", ["232681"], True), ("232/091", ["347/190SAR"], False), ("232/091", ["Genome Hacking 220"], None),
    ("186/196", ["186/19"], True), ("186/196", ["186/096"], True), ("186/196", ["111/100SR"], False),
    ("218/203", ["208/203"], True), ("194/203", ["Q0194/203"], True), ("161/181", ["161/150"], False),
    ("H11/H32", ["2002Pokemon/Nintendo", "HI1/H32*"], True), ("H11/H32", ["H11H32", "11111111"], True), ("H11/H32", ["15/147", "111111111"], False),
    ("H4/H32", ["HAH36"], True), ("H4/H32", ["HAN32"], True), ("H4/H32", ["4/147"], False), ("H22/H32", ["H2132"], True), ("H29/H32", ["41/147*"], False),
    ("3/17", ["ULO-E76-725", "3/17#"], True), ("3/17", ["3/174"], True), ("3/17", ["3717"], True), ("3/17", ["3/17.01"], True), ("3/17", ["2006Pokemon/Nintendo", "30"], None),
    ("9/111", ["9/111*"], True), ("1/75", ["1/75★"], True), ("65/64", ["65/64★"], True), ("38/110", ["33/82"], False),
    ("No.196", ["No.196"], True), ("No.196", ["LV.45 #196"], None), ("No.059", ["No059"], True), ("SM191", ["SM191"], True), ("SM191", ["SM240"], None),
    ("218/236", ["217/236"], False), ("218/236", ["2177236"], False), ("215/236", ["214/236"], False),           # (their regular full arts, 2026-12-28)
    ("218/236", ["2l8/236"], True), ("218/236", ["2187236"], True), ("218/236", ["216/236"], True), ("218/236", ["217/236", "218/236"], True),
    ("OP05-119", ["Monkey.D.Luffy", "OP05-119"], True), ("ST10-006", ["ST10-006SR", "2"], True), ("144/BW-P", ["144/BW-p"], True), ("031/PLAY", ["031/PLAY"], True)]:
    check(f"{number}: {lines[-1]!r}", pc.number_on_card(number, lines), want)

print("== a slab's label ==")
CARD_EN, CARD_JP = {"number": "161/181"}, {"number": "No.007", "label": ["16", "18"], "language": "japanese"}
for card, label, want in [
    (CARD_EN, ["2019 POKEMON SUN & MOON", "#161", "FA/MAGIKARP & WAILORD GX", "GEM MT", "10"], (True, "number on the label")),
    (CARD_EN, ["2023 POKEMON CSM2a CS", "#161", "MAGIKARP&WAILORD GX", "MINT", "9"], (False, "the label says CS")),
    (CARD_EN, ["CGC", "Magikarp & Wailord GX", "Pokemon(2019)", "TeamUp-161/181"], (True, "number on the label")),
    (CARD_EN, ["2018 P.M. JPN. SUN & MOON", "#161"], (False, "the label says JPN")),
    (CARD_EN, ["2019 POKEMON SUN & MOON", "#160"], (False, "the label says #160")),
    ({"number": "284/217"}, ["2025 POKEMON ASC", "LATIN AMERICAN", "#284", "MEGA GENGAR ex", "GEM MT", "10"], (False, "the label says LATIN AM")),
    ({"number": "284/217"}, ["2026POKEMONASCPT", "#284", "MEGA GENGARex", "NM-MT", "8", "PSA"], (False, "the label says PT")),
    ({"number": "284/217"}, ["2026POKEMONASCEN", "#284", "MEGA GENGARex", "GEMMT", "10"], (True, "number on the label")),
    ({"number": "284/217"}, ["TAG", "MEGA GENGAR EX", "10", "ASCENDED HERO", "4/217"], (None, "nothing readable")),       # (glare on the rest)
    ({"number": "284/217"}, ["TAG", "MEGA GENGAR EX", "10", "ASCENDED HEROES#125/217"], (False, "the label says #125")),
    (CARD_EN, ["CGC", "Magikarp & Wailord GX", "6165#16223"], (None, "nothing readable")),               # (part of the certificate number)
    (CARD_JP, ["1999POKEMON JAPANESE", "#16", "SQUIRTLE", "SQUIRTLEDECK"], (True, "number on the label")),
    (CARD_JP, ["1999POKEMON JAPANESE", "#63", "SQUIRTLE"], (False, "the label says #63")),
    ({"number": "SM240"}, ["2020 POKEMON SM BLACK STAR", "#SM240"], (True, "number on the label")),
    ({"number": "218/236"}, ["2019SUN&MOON", "PRISTINE", "218/236ALTERNATEART"], (True, "number on the label")),
    ({"number": "ST26-005"}, ["CGC", "Adventure on KAMl's Island-ST26-005"], (True, "number on the label")),
    ({"number": "H4/H32"}, ["2003 POKEMON AQUAPOLIS", "#H4", "AZUMARILL-HOLO"], (True, "number on the label")),
    ({"number": "H11/H32"}, ["2003 POKEMON AQUAPOLIS", "#15", "HOUNDOOM"], (False, "the label says #15")),
    ({"number": "H4/H32"}, ["2003 POKEMON AQUAPOLIS", "#4", "AZUMARILL", "MINT", "9"], (False, "the label says #4")),       # (the 4/147, no holo)
    ({"number": "105/115"}, ["2005 POKEMON EX UNSEEN FORCES", "#105"], (True, "number on the label")),
    ({"number": "237/SM-P", "language": "japanese"}, ["Pokemon(2018)Japanese", "Sun&MoonPromos-237/SM-P", "6165#16223"], (True, "number on the label")),
    ({"number": "237/SM-P", "language": "japanese"}, ["Pokemon (2018) Japanese", "Sun & Moon Promos - 238/SM-P"], (False, "the label says #238/SM-P")),
    ({"number": "237/SM-P", "language": "japanese"}, ["2018 POKEMON JAPANESE SM-P", "#237", "LUGIA-HOLO"], (True, "number on the label")),
    ({"number": "031/PLAY", "language": "japanese"}, ["Pokemon (2006) Japanese", "Play Promos - 031/PLAY"], (True, "number on the label")),
    ({"number": "OP05-119"}, ["2023 ONE PIECE", "#OP05-119", "GEM MT"], (True, "number on the label"))]:
    check(f"{card['number']}: {label}", pc.judge(card, label, None), want)
check("the grade: only what is beyond doubt", [pc.label_grade(x) for x in (["GEM MT", "10", "PSA"], ["GEM MT", "10"], ["MINT", "9", "PSA"], ["NM-MT", "8", "PSA"], ["SGC", "GEM MT", "10"], ["GEM MINT", "10"], ["10"], ["PSA"])],
      ["psa10", "psa10", "psa9", "other_graded", None, None, None, None])
for label, want in [            # read on real slabs, 2026-12-30
    (["2019POKEMONSM BLACK STAR", "#SM191", "FA/MEWTWO&MEW GX", "MINT", "TEAM UP", "9", "PA"], "psa9"),
    (["CGC", "CERTIFIED GUARANTY COMPANY", "Mega Gengar ex", "GEMMINT", "Pokemon (2026)", "10", "Ascended Heroes-284/217", "6245383006"], "cgc10"),
    (["CGC", "CERTIFIED GUARANTY COMPANY", "Azumarill", "MINT", "Pokémon (2003)", "9", "Aquapolis - H4/H32", "Holo"], "other_graded"),
    (["CGCUNIVERSAL GRADE", "Timeless Celebi", "Gem Mint", "Pokemon(2007)Japanese", "9.5", "Holo", "Centering", "Surface", "Corners", "Edges", "9.5", "10"], "other_graded"),
    (["CGC UNIVERSAL GRADE", "Espeon", "Ex/NM", "Pokemon(2001)", "Holo", "Surface", "Corners", "Edges", "Centering", "6.5", "8.5"], None),       # (only the parts' grades)
    (["B", "2026MEGA EVOLUTION", "9.5", "DELTAREIGN", "CENTERING9", "CORNERS 10", "GEMMINT", "BECKETT", "EDGES", "9.5", "SURFACE", "9.5"], "bgs9.5"),
    (["2026MEGA EVOLUTION", "9", "ASCENDED HEROES", "#284 MEGA GENGAR EX SIR", "CENTERING 8.5 CORNERS 9.5", "MINT", "EDGES", "9.5SURFACE 10"], "other_graded"),
    (["B", "2007POKEMON PROMOS", "10", "TIMELESSCELEBI", "PRISTINE", "CENTERING 9.5", "CORNERS", "10", "BECKETT?"], "bgs10")]:
    check(f"...{want}: {' '.join(label)[:60]}", pc.label_grade(label), want)

print("== the language it is printed in ==")
check("by its words", [pc.language(x) for x in (["weakness", "resistance", "retreat"], ["Schwäche", "Resistenz", "Rückzug"], ["NIV.45", "Faiblesse", "Retraite"], ["弱点", "抵抗力", "相手のポケモン"], ["抵抗力", "+20"], ["弱点", "+20"], ["180", "HP"])],
      ["english", "german", "french", "asian", "asian", None, None])
_judge = lambda foot, **card: pc.judge({"number": "9/111", **card}, None, foot)
check("another language with the same number: another card", _judge(["Schwäche", "Resistenz", "9/111"]), (False, "printed in German"))
check("...a Japanese copy of an English card", _judge(["弱点", "抵抗力", "にげる", "9/111"]), (False, "printed in Japanese, Chinese or Korean"))
check("...and the other way round", _judge(["weakness", "No.196"], number="No.196", language="japanese"), (False, "printed in English"))
check("only the language", _judge(["weakness"]), (None, "language only"))
check("nothing", _judge([]), (None, "nothing readable"))

if pc.why_off():
    print(f"\n(recognising a picture isn't tested: {pc.why_off()})")
    if os.environ.get("CI"):
        fails.append("the photo check's packages are missing on GitHub")
else:
    print("== recognising a drawn card ==")
    import random
    import threading
    cv2, np = pc.cv2, pc.np
    from PIL import Image, ImageDraw, ImageFont
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    sys.modules["photo_check"], _fake = pc, sys.modules["photo_check"]
    import photo_refs
    sys.modules["photo_check"] = _fake
    W, H = 600, 838

    def card(seed, foot, border=(40, 200, 235)):
        """A card with an artwork of its own (shapes) and the small print `foot`."""
        r, img = random.Random(seed), np.full((H, W, 3), 235, np.uint8)
        img[:] = border
        cv2.rectangle(img, (24, 24), (W - 24, H - 24), (225, 232, 238), -1)
        cv2.rectangle(img, (30, 90), (W - 30, 470), (r.randrange(256), r.randrange(256), r.randrange(256)), -1)
        for _ in range(170):
            c, x, y = tuple(r.randrange(256) for _ in range(3)), r.randrange(40, W - 40), r.randrange(100, 460)
            if r.random() < .5:
                cv2.circle(img, (x, y), r.randrange(5, 26), c, r.choice((-1, 2)))
            else:
                cv2.rectangle(img, (x, y), (min(W - 32, x + r.randrange(8, 50)), min(468, y + r.randrange(8, 50))), c, r.choice((-1, 2)))
        return text(img, [(40, 690 + 44 * i, 26, line) for i, line in enumerate(foot)])

    def text(img, lines):
        im = Image.fromarray(img[:, :, ::-1].copy())
        d = ImageDraw.Draw(im)
        for x, y, size, line in lines:
            d.text((x, y), line, fill=(20, 20, 20), font=ImageFont.load_default(size))
        return np.array(im)[:, :, ::-1].copy()

    def photo(img, corners=((330, 420), (1010, 380), (1080, 1330), (300, 1370)), label=None, size=(1600, 1300)):
        """The card lying in a photo, in a slab with this label."""
        out = np.random.default_rng(5).integers(90, 130, (*size, 3), np.uint8)
        whole = img
        top = 0
        if label is not None:
            top = 330
            whole = np.full((H + top, W, 3), 210, np.uint8)
            whole[top:] = img
            whole = text(whole, [(20, 20 + 62 * i, 34, line) for i, line in enumerate(label)])
        h, w = whole.shape[:2]
        c = np.float32(corners)
        up = [(c[0][0] - (c[3][0] - c[0][0]) * top / H, c[0][1] - (c[3][1] - c[0][1]) * top / H), (c[1][0] - (c[2][0] - c[1][0]) * top / H, c[1][1] - (c[2][1] - c[1][1]) * top / H)]
        M = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), np.float32([up[0], up[1], c[2], c[3]]))
        mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), M, (size[1], size[0]))
        out[mask > 0] = cv2.warpPerspective(whole, M, (size[1], size[0]))[mask > 0]
        return out

    EN = ["weakness   resistance   retreat", "your opponent takes 2 Prize cards", "232/091"]
    real, twin = card(1, EN), card(1, ["weakness   resistance   retreat", "your opponent takes 2 Prize cards", "347/190"])
    other = card(2, EN)
    refs_file = os.path.join(_TMPD, "refs.npz")
    np.savez_compressed(refs_file, **{f"{k}/{n}": v for k, img in (("one", real), ("two", other)) for n, v in photo_refs.describe(img, photo_refs.BOXES["full"]).items()})
    refs = pc.load_refs(refs_file)
    check("the artwork is stored as numbers", sorted(refs), ["one", "two"])
    ok("...no picture in the file", set(refs["one"]) == {"points", "desc", "size", "box", "tint"} and refs["one"]["desc"].shape[1] == 128 and refs["one"]["tint"].shape == (8, 6, 2))
    PICS, CARDS2 = {}, {"One 232/091": {"art": "one", "number": "232/091", "language": "english"}}
    _fetch = pc.fetch
    pc.fetch = lambda url, size: None if url not in PICS else (lambda im, f: cv2.resize(im, None, fx=f, fy=f, interpolation=cv2.INTER_AREA) if f < 1 else im)(PICS[url], size / max(PICS[url].shape[:2]))
    see = lambda img, cards=CARDS2, graded=False: (PICS.update(x=img), pc.look("x", cards, refs, graded))[1]
    r = see(photo(real))
    check("a card in a photo, at an angle", (r["watch"], r["sure"], r["why"]), ("One 232/091", True, "number on the card"))
    r = see(photo(twin))
    check("the same artwork with another number: another print", (r["watch"], r["other"], r["why"]), (None, True, "another number on the card"))
    r = see(photo(other))
    check("another artwork", (r["watch"], r["other"], r["why"]), (None, True, "other artwork"))
    _side = lambda *cards: photo(np.hstack(cards), ((60, 400), (1240, 400), (1240, 1224), (60, 1224)))
    _two = {**CARDS2, "Two 9/99": {"art": "two", "number": "9/99", "language": "english"}}
    check("two watched cards in one photo: a set or a pair, whose price is neither's", [see(_side(real, other), c)["why"] for c in (_two, CARDS2)], ["several cards", "number on the card"])
    check("...but not one next to a card that nobody watches", see(_side(real, card(3, EN)), _two)["watch"], "One 232/091")
    r = see(photo(card(1, ["", "", ""])))
    check("no text to read: the artwork alone isn't enough", (r["watch"], r["other"], r["why"]), (None, False, "nothing readable"))
    r = see(photo(card(1, EN[:2])))
    check("...with the language it is", (r["watch"], r["sure"], r["why"]), ("One 232/091", False, "artwork and language"))
    _strict = {"One 232/091": {**CARDS2["One 232/091"], "strict": True}}
    check("...not if other cards of that language share the artwork", see(photo(card(1, EN[:2])), _strict)["watch"], None)
    check("...unless the title gives the number", see(photo(card(1, EN[:2])), {"One 232/091": {**_strict["One 232/091"], "named": True}})["watch"], "One 232/091")
    _unique = {"One 232/091": {**CARDS2["One 232/091"], "unique": True}}
    check("...and for an artwork that no other print has, that is certain", [(r["watch"], r["sure"], r["why"]) for r in (see(photo(card(1, EN[:2])), _unique),)],
          [("One 232/091", True, "artwork and language")])
    r = see(photo(card(1, ["", "", ""])), _unique)
    check("...nothing to read: probably", (r["watch"], r["sure"], r["why"]), ("One 232/091", False, "artwork only"))
    check("...but not in another language", see(photo(card(1, ["Schwäche   Resistenz   Rückzug", "Gegner   Schaden"])), _unique)["why"], "printed in German")
    r = see(photo(real, ((400, 700), (900, 690), (920, 1390), (390, 1400)), ["2007 POKEMON JAPANESE", "LUGIA-HOLO        GEM MT", "10th MOVIE            10"]),
            {"One": {"art": "one", "number": "No.249", "language": "japanese", "unique": True}}, True)
    check("...a slab's label may say it: the card's own text isn't read then", (r["watch"], r["sure"], r["why"], r["foot"], r["grade"]), ("One", True, "artwork and language", None, "psa10"))
    SLAB = ["2024 POKEMON PAF EN   #232", "MEW ex            GEM MT", "SPECIAL ART RARE      10", "PSA        90554101"]
    LOW = ((400, 700), (900, 690), (920, 1390), (390, 1400))
    r = see(photo(real, LOW, SLAB), graded=True)
    check("a slab: number and grade from its label", (r["watch"], r["why"], r["grade"]), ("One 232/091", "number on the label", "psa10"))
    r = see(photo(real, LOW, SLAB), graded=False)
    check("...also one sold as an ungraded card", (r["watch"], r["grade"]), ("One 232/091", "psa10"))
    r = see(photo(real, LOW, ["2024 POKEMON JAPANESE   #232", "MEW ex            GEM MT", "10          PSA"]), graded=True)
    check("...a Japanese one", (r["watch"], r["why"]), (None, "the label says JAPAN"))
    r = see(photo(real, ((60, 60), (240, 60), (240, 310), (60, 310))))
    check("too small in the photo (a binder page)", r["watch"], None)
    check("mirrored: not a card", see(photo(real)[:, ::-1].copy())["why"], "other artwork")
    _foil = {"One 232/091": {**CARDS2["One 232/091"], "border": "foil"}}
    glitter = card(1, EN)
    _m = np.zeros((H, W), bool); _m[:] = True; _m[24:-24, 24:-24] = False
    glitter[_m] = np.random.default_rng(3).integers(0, 255, (int(_m.sum()), 3))
    check("a foil border and a yellow one", [(see(photo(x), _foil)["watch"], see(photo(x), _foil)["why"]) for x in (glitter, real)],
          [("One 232/091", "foil border"), (None, "yellow border: the regular print")])
    check("...in odd light: can't tell", see(photo(card(1, EN, border=(90, 160, 60))), _foil)["why"], "border unclear")
    gilt = (cv2.cvtColor(real, cv2.COLOR_BGR2GRAY)[..., None] * np.float32([.35, .8, 1])).astype(np.uint8)       # (gold, with the same shapes and text)
    warm = (real * np.float32([.55, .85, 1])).astype(np.uint8)
    r = see(photo(gilt))
    check("a gold-coloured copy, with the right number on it", (r["watch"], r["sure"], r["other"], r["why"]), (None, False, True, "a gold-coloured copy"))
    check("...the real card in the light of a lamp isn't one", (see(photo(warm))["watch"], see(photo(warm))["sure"]), ("One 232/091", True))
    check("...nor is a slab", see(photo(gilt, LOW, SLAB), graded=True)["watch"], "One 232/091")
    _refs, refs = refs, {"one": {**refs["one"], "tint": pc.tint(gilt)}}
    check("...nor a card that is golden itself", see(photo(gilt))["watch"], "One 232/091")
    refs = {"one": {**_refs["one"], "tint": None}}
    check("...and without its colours on file it can't be told", see(photo(gilt))["watch"], "One 232/091")
    refs = _refs
    check("a photo that can't be loaded", pc.look("nowhere", CARDS2, refs, False), {"error": "photo not loaded"})
    pc.fetch = _fetch
    check("only eBay's own pictures are loaded", (pc.load("https://example.com/s-l1600.jpg", 640), pc.load(None, 640), pc.load("https://i.ebayimg.com.example.com/s-l1600.jpg", 640)), (None, None, None))

    print("== in the background ==")
    _look, _gate = pc.look, threading.Event()

    def slow(url, cards, refs, graded=None):
        if url == "slow":
            _gate.wait(20)
        if url == "bad":
            raise ValueError("odd picture")
        return {"watch": None, "why": url}
    pc.look = slow
    c = pc.PhotoCheck(refs={}, workers=1)
    import time as _time
    _clock = _time.perf_counter
    c.ask("a", "slow", {})
    c.ask("a", "slow", {})
    c.ask("b", "bad", {})
    check("nothing is ready while it works", (c.ready(), c.answers()), (False, []))
    _t0 = _clock()
    check("one asked for at once doesn't wait behind the others", (c.now("quick", {})["why"], _clock() - _t0 < 5), ("quick", True))
    _gate.set()
    while len(c._running) and not all(f.done() for f in c._running.values()):
        threading.Event().wait(0.01)
    ok("waiting ends as soon as one is done", c.ready() and (lambda t: (c.wait(30), _clock() - t < 5)[1])(_clock()))
    check("the answers, each once; an odd picture is an error", (c.answers(), c.answers()), ([("a", {"watch": None, "why": "slow"}), ("b", {"error": "ValueError: odd picture"})], []))
    _gate.clear()
    _t0 = _clock()
    check("...too slow: the ping goes out without it", (c.now("slow", {}, seconds=0.2), _clock() - _t0 < 5), ({"error": "took too long"}, True))
    _gate.set()
    ok("how long they took, for the log", re.fullmatch(r"median \d+\.\d s, at most \d+\.\d s; before a ping 0\.\d s, at most \d+\.\d s", c.speed()), c.speed())
    c.close()
    check("(nothing looked at yet: nothing to say)", pc.PhotoCheck(refs={}).speed(), "")
    pc.look = _look

    print("== the real cards ==")
    refs = pc.load_refs()
    missing = [a for w in REAL["watches"] for a in pc._list(w["photo"]["art"]) if a not in refs]
    check("every artwork named in config.json is there", missing, [])
    check("...with the card's colours", [k for k, r in refs.items() if r["tint"] is None or r["tint"].shape != (8, 6, 2) or r["tint"].std() < 3], [])
    ok("...with enough detail to recognise it", all(len(r["points"]) >= 250 and len(r["points"]) == len(r["desc"]) for r in refs.values()), {k: len(r["points"]) for k, r in refs.items() if len(r["points"]) < 250})
    _own = {k: pc.place(r, (r["points"], r["desc"]), r["size"]) for k, r in refs.items()}
    ok("...each recognises itself", all(p and p["points"] >= 250 and p["cells"] >= 18 for p in _own.values()), {k: p and (p["points"], p["cells"]) for k, p in _own.items() if not p or p["points"] < 250 or p["cells"] < 18})
    _some = refs["mew232"]
    _part = lambda keep, move=lambda x, y: (x, y): pc.place(_some, (np.float32([move(x, y) for (x, y), k in zip(_some["points"], keep) if k]), _some["desc"][keep]), _some["size"])
    _corner = (_some["points"][:, 0] < _some["size"][1] / 3) & (_some["points"][:, 1] < _some["size"][0] / 3)
    check("...but not by a corner of it, nor by its mirror image", (_part(_corner)["points"] < 60 or pc.there(_part(_corner)), _part(_corner | True, lambda x, y: (_some["size"][1] - x, y))), (False, None))
    _e = np.eye(4, dtype=np.float32)
    check("...and what fits two places counts for none", [x.tolist() for x in pc.alike(_e[:2], _e[[0, 0, 1, 2]])], [[1], [2]])
    _teams = [set(pc._list(w["photo"]["art"])) for w in REAL["watches"]]       # (the prints and reprints of one card)
    _mixed = {(a, b): (p["points"], p["cells"]) for a in refs for b in refs if a != b and not any({a, b} <= t for t in _teams)
              for p in [pc.place(refs[a], (refs[b]["points"], refs[b]["desc"]), refs[b]["size"])] if p and p["points"] >= pc.SURE_POINTS and p["cells"] >= pc.SURE_CELLS}
    check("...and none passes for another card without its number", _mixed, {})

finish()
