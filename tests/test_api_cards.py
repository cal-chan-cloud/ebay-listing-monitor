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
MOVIE = {"lugia": ("Explosive Birth Lugia", "8074481078"), "mew": ("Tree of Beginning's Mew", "12074464413"), "latias": ("Alto Mare's Latias", "23074486493"),
         "latios": ("Alto Mare's Latios", "15074482825"), "jirachi": ("Seven Nights Jirachi", "10074487399"), "celebi": ("Timeless Celebi", "25074468095"),
         "deoxys": ("Visitor Deoxys", "9074472939"), "237": ("Lugia 237/SM-P", None)}
for card, title, want in [              # the 2007 movie cards (no number on them) and Lugia 237/SM-P: live titles, 2026-12-24
    ("lugia", "EXPLOSIVE BIRTH LUGIA PROMO 10TH MOVIE SET POKEMON JAPANESE", True),
    ("lugia", "2007 EXPLOSIVE BIRTH LUGIA-HOLO PSA 10", True),
    ("lugia", "10th Movie Commemoration Explsv.Brth.Lugia-Hl. 10th Movie Comm. Promo PSA 9", True),
    ("lugia", "NM Lugia 10th Movie Promo", True),
    ("lugia", "Pokemon Explosive Birth Lugia Legendary Birds Phone Card BGS 9.5 GEM MINT", False),
    ("lugia", "1999 Pokemon Phone Card Lugia's Explosive Birth Lugia Pikachu Ash Holo BGS 9 MT", False),
    ("lugia", "Zapdos Lugia's Explosive Birth Movie Pokemon Postcard Post Card 2000 Japanese", False),
    ("lugia", "2022 VSTAR UNIVERSE JAPANESE EXPLOSIVE BIRTH LUGIA 008/172 GEM MCG 10 RARE HOLO", False),
    ("lugia", "Pokemon Mewtwo Lugia Stamp Rally JR Sticker 2007 10th anniversary movie", False),
    ("lugia", "PSA 10 The Pokemon Company Lugia 2000 Movie Promo", False),              # ("10 The" is no "10th")
    ("mew", "2007 POKEMON JPN 10TH MOVIE COMMEMORATION TREE OF BEGINNING'S MEW-HOLO PSA 10", True),
    ("mew", "2007 POKEMON TREE/BGNG'S.MEW-HOLO JAPANESE 10th MOVIE COMM. PROMO PSA 9 MINT", True),
    ("mew", "Mew Of The Beginning Tree Movie 10th Anniversary Premium Seat 10th PSA 6", True),
    ("mew", "TAG 10 RANK 2!! MEW 2007 JAPANESE 10th MOVIE COMMEMORATION PROMO HOLO", True),
    ("mew", "Striking Back Mewtwo 10th Movie Commemoration Set Holo (Japanese) PSA 10", False),
    ("mew", "Rota's Mew 002/020 Holo Movie Commemoration Vs Pack Japanese Pokemon ~ MP", False),
    ("mew", "2006 POKEMON CENTER 10TH ANNIVERSARY PLAYING CARDS RED DECK MEW PSA 10", False),
    ("latias", "2007 Pokemon Japanese Alto Mare's Latias 10th Movie Commemoration Holo PSA 10", True),
    ("latias", "2007 10th Anniversary Japanese Pokemon Latias of the Water City 10th/006 LP", True),
    ("latias", "2002 POKEMON JAPANESE THEATER LIMITED VS #011 ALTO MARE'S LATIAS-HOLO PSA 10", False),
    ("latias", "Alto Mare's Latias 011/018 2002 Pokemon Japanese VS Holo", False),
    ("latias", "Pokemon 2007 Alto Mare's Latias Latios 10th Movie Sequential Japanese PSA 10", False),
    ("latias", "2007 POKEMON JAPANESE DIAMOND & PEARL DAWN DASH 1ST EDITION #438 LATIAS PSA 9", False),
    ("latias", "2003 Movie Commemoration VS Pack: Latias Japanese Pokemon Latias ex 012/019 LP", False),
    ("latios", "LATIOS 2007 POKEMON 10TH MOVIE COMMEMORATION PROMO HOLO PSA 9 Q7498", True),
    ("latios", "Alto Mare's Latios Promo 10th Movie Set Pokemon Japanese Holo LP-MP", True),
    ("latios", "PokePark's Latios 045/PCG-P Alto Mare Gondola Cruise Pokemon CGC 8.5 Nm/Mint+", False),
    ("latios", "2002 POKEMON JAPANESE THEATER LIMITED VS #012 ALTO MARE'S LATIOS-HOLO PSA 9", False),
    ("jirachi", "Seven Nights Jirachi 10th Movie Commemoration Set Holo (Japanese)", True),
    ("jirachi", "2007 HOLO #385 SEVEN NIGHTS JIRACHI CGC 10 PRISTINE", True),
    ("jirachi", "2003 POKEMON JAPANESE MOVIE COMMEMORATION VS PACK FORINA'S JIRACHI-HOLO PSA 10", False),
    ("celebi", "Timeless Celebi Holo 10th Movie Commemoration Set (Japanese) CGC 10 Gem Mint", True),
    ("celebi", "2007 10th Anniversary Japanese Pokemon Celebi 0004 LP", True),
    ("celebi", "2001 POKEMON JAPANESE J PROMO #001 TIMELESS CELEBI PSA 6", False),
    ("celebi", "Pokemon Celebi Timeless Encounter 2002 Movie Pamphlet Book Japanese Movie 4 Rare", False),
    ("deoxys", "2007 PSA 10 GEM MT Deoxys 10th Movie Comm Set Japanese Pokemon Promo", True),
    ("deoxys", "2007 10th Movie Commemoration Promo Visitor's Deoxys Premium Japanese Holofoil", True),
    ("deoxys", "2004 Pokemon Sky Splitting Visitor: Deoxys Movie Card MP RARE", False),
    ("deoxys", "Pokemon Space Center 10th Anniversary Stamped Promo EX Deoxys 91/107", False),
    ("deoxys", "Pokemon Movie Pamphlet Deoxys Visitor Of The Sky Japanese Very Rare 2004", False),
    ("237", "2018 Pokemon Japanese Lugia Promo GX Starter Deck #237/SM-P Holo PSA 10", True),
    ("237", "2018 POKEMON JAPANESE SM PROMO GX STARTER DECK CAMPAIGN #237 LUGIA-HOLO PSA 10", True),
    ("237", "Pokemon PSA 10 Lugia Holo Japanese GX Starter Deck Campaign Sun & Moon Promo", True),
    ("237", "2020 POKEMON JAPANESE PROMO VMAX BATTLE TRIPLE STARTER SET 151 LUGIA-HOLO PSA 10", False),
    ("237", "Pokemon Hitmontop No.237 10 of Diamonds Lugia Silver Deck Playing Card", False),
    ("237", "Pokemon TCG Fan Art Lugia & Ho-Oh GX TAG TEAM 072/SM-P Japanese Promo Holo", False),
]:
    _who = [c for c, (start, _) in MOVIE.items() if is_card(start, title)]
    check(f"{'yes' if want else 'no ':3} {MOVIE[card][0]} | {title[:84]}", _who, [card] if want else [])          # (and no other of the eight)
check("one filed under the 2007 card without saying so: yes; a 2002 one or a pair misfiled there: no",
      [is_card(MOVIE["latias"][0], t, MOVIE["latias"][1]) for t in ("Alto Mare's Latias Holo Pokemon Japanese CGC 8.5 Nm/Mint+", "Alto Mare's Latias Holofoil [011/018] PSA10",
                                                                  "Alto Mare's Latios & Latias CGC 10 Gem Mint Holo Pair")], [True, False, False])
check("without a catalogue number, 'Alto Mare's Latias' alone could be either", is_card(MOVIE["latias"][0], "Alto Mare's Latias Holo Pokemon Japanese CGC 8.5 Nm/Mint+"), False)
MEGA = {"ray": ("Mega Rayquaza ex", "rayquaza"), "gen": ("Mega Gengar ex", "gengar"), "arc": ("Light Arcanine 12/105", "arcanine"), "059": ("Light Arcanine No.059", "arcanine")}
for card, title in [                    # Mega Rayquaza ex 138/103, Mega Gengar ex 284/217, Light Arcanine 12/105: live titles, 2026-12-25 (None: none of them)
    ("ray", "2026 POKEMON DLR EN-DELTA REIGN #138 MEGA RAYQUAZA EX PSA 10"),
    ("ray", "2026 POKEMON DELTA REIGN SPECIAL ILLUSTRATION RARE MEGA RAYQUAZA EX PSA 10"),          # (no number on this label)
    ("ray", "Pokemon Mega Rayquaza ex Special Illustration Rare SIR Delta Reign"),
    ("ray", "Mega Rayquaza EX 138/103 Double Crisis Secret Rare Full Art Holo 280 HP"),
    ("ray", "Pokemon TCG Mega Rayquaza EX 138/108 XY Evolutions Secret Rare Holo"),                 # (a mistyped total; the photo shows 138/103)
    ("ray", "BGS 10 Pristine - Mega Rayquaza ex 138 SIR Holo - Delta Reign - English"),
    ("gen", "2026 POKEMON ASC EN-ASCENDED HEROES #284 MEGA GENGAR EX PSA 10"),
    ("gen", "2026 POKEMON ASCENDED HEROES SPECIAL ILLUSTRATION RARE MEGA GENGAR EX PSA 10"),
    ("gen", "2026 Pokemon ASC EN #284 Mega Gengar ex Special Illustration Rare"),
    ("gen", "Ascended Heroes Mega Gengar Ex SIR 🔥PACK FRESH🔥"),
    ("gen", "BGS Pristine 10 Mega Gengar ex 284/217"),
    ("arc", "2002 POKEMON NEO DESTINY 1ST EDITION #12 LIGHT ARCANINE-HOLO PSA 10"),
    ("arc", "Light Arcanine 12/105 Neo Destiny Holo Rare Unlimited English 2002 100 HP"),
    ("arc", "Light Arcanine Neo Destiny #012 (2001) Holo NM Pokemon"),
    ("059", "【US Shipping】Light Arcanine No. 059 Holo Neo Destiny Japanese Pokemon Card"),
    ("059", "Japanese Light Arcanine No. 059 Darkness and to Light Holo Rare Pokémon TCG"),
    (None, "MEGA RAYQUAZA EX 084/103 RR DELTA REIGN POKEMON HOLO NEAR MINT"),
    (None, "Pokemon Delta Reign Mega Rayquaza ex 141/103 Gold MHR BGS Pristine 10"),
    (None, "Mega Rayquaza Cap 100/103 Delta Reign 2026 Reverse Holo NM Pokémon TCG"),
    (None, "Rayquaza Graded 4 Card Lot Gold Mega ex 141/103 138/103 30th Holo"),
    (None, "2015 M Blaziken EX 138/XY-P Rayquaza Mega Battle Promo Japanese Pokemon Holo"),
    (None, "Mega Rayquaza ex 138/103 Me06: Delta Reign Extended Art Case"),
    (None, "Mega Gengar ex 269/217 Me: Ascended Heroes PSA 10"),
    (None, "2026 Pokemon - Mega Gengar ex 125/217 Me: Ascended Heroes Holo PSA 10"),
    (None, "Pokemon Pikachu ex #276 Mega Gengar ex #284 Ascended Heroes ENG PSA10"),
    (None, "Mega Gengar ex 284/217 PROXY LOT 9 Cards"),
    (None, "Pokemon Base Set - Arcanine - Uncommon (23/102) - Lightly Played"),
]:
    check(f"{card or 'none':4} | {title[:84]}", [c for c, (start, _) in MEGA.items() if is_card(start, title) and m.passes_language(title, CARD(start).get("language"))],
          [card] if card else [])
check("the Portuguese Mega Gengar carries the English number: dropped by its language",
      m.passes_language("2026 POKEMON PORTUGUESE ASC PT-ASCENDED HEROES #284 MEGA GENGAR EX PSA 9", CARD("Mega Gengar ex")["language"]), False)
check("filed under a Mega card without its number: only with another hint in the title (older Mega cards get misfiled there)",
      [is_card(c, t, e) for c, e, t in (("Mega Rayquaza ex", "23106566944", "Mega Rayquaza EX From Delta Reign"), ("Mega Rayquaza ex", "23106566944", "Pokémon MEGA RAYQUAZA EX Graded 10 English 2026 Delta Reign"),
                                        ("Mega Gengar ex", "3090778833", "💎MT 10 ASC Gengar SIR ENGL. Guard Included!"), ("Mega Rayquaza ex", "23106566944", "Mega Rayquaza EX pokemon cards"),
                                        ("Mega Gengar ex", "3090778833", "Mega Gengar"), ("Mega Gengar ex", "3090778833", "Mega Gengar ex 125/217 Ascended Heroes"))], [True, True, True, False, False, False])
_swept = {n: (s.get("api_query") or s["query"]).strip("()").split(",") for s in REAL["sweeps"] for n in s["watches"]}
check("every card is in a group search, and the eight are asked for by name", ([w["name"] for w in REAL["watches"] if w["name"] not in _swept],
      [c for c, (start, _) in MOVIE.items() if ("lugia" if c == "237" else c) not in _swept[CARD(start)["name"]]]), ([], []))
check("...so are the Mega Rayquaza, the Mega Gengar and the Light Arcanine", [c for c, (start, word) in MEGA.items() if word not in _swept[CARD(start)["name"]]], [])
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
m.API["used"], m.API["reset"] = 4901, m._api_next_reset()
EB.stock.append(item(31, "Rayquaza VMAX holo", slab=("PSA", "10")))
_by[I(31)], _n = L(EB.stock[-1]), len(EB.details)
check("the day's very last calls aren't spent on item details", (G(31), len(EB.details) - _n), ((None, "details"), 0))
m.API["used"] = 4760
check("...but those are still read when the searches have used up theirs", (m.api_calls_left() < 0, G(31), len(EB.details) - _n), (True, ("psa10", "details"), 1))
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
            + [item(140, "Rayquaza VMAX 218/203 Evolving Skies", 625, minutes=9000, epid=EP)]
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
ok("...or that it's gone", "gone already" in _c[I(210)]["notes"] and [i for i, c in _c.items() if c["gone"]] == [I(210)], _c[I(210)])
ok("...and just the certificate when they agree", "⚠️" not in _c[I(209)]["notes"] and "23456789" in _c[I(209)]["notes"] and not _c[I(209)]["unsure"], _c[I(209)])
_c = day(*[item(250 + i, "Rayquaza VMAX 218/203 PSA 10", 1400 + i, minutes=2, slab=("PSA", "10"), _own=own) for i, own in enumerate((1450, 1500, None, 1380, 1404.5))])
check("eBay's search lags behind the listing itself: its own price counts; no @mention if that isn't under the target",
      sorted((i, c["mention"], c["price"], "search still shows $1,40" in c["notes"]) for i, c in _c.items()),
      [(I(250), "42", 1450.0, True), (I(252), "42", 1402.0, False), (I(253), "42", 1380.0, True), (I(254), "42", 1404.5, False)])
check("...nor a record of it", db.execute("SELECT COUNT(*) FROM seen WHERE item_id=?", (I(251),)).fetchone()[0], 0)
_it = next(it for it in EB.stock if it["legacyItemId"] == I(251))
del _it["_own"]
_it["price"]["value"] = "1500.00"
check("...until the search has caught up: an ordinary new listing", [(i, c["mention"], c["price"]) for i, c in day().items()], [(I(251), None, 1500.0)])
_c = day(item(215, "Rayquaza VMAX 218/203 Holo", 599, minutes=2, slab=("PSA", "10")), item(216, "Rayquaza VMAX 218/203 Holo", 600, minutes=2, slab=("PSA", "10")),
         item(217, "Rayquaza VMAX 218/203 PSA 10", 400, minutes=2, slab=("PSA", "10")))
check("far under the target (below 40% of it) only a grade in the title counts", sorted((i, c["event"], c["mention"]) for i, c in _c.items()),
      [(I(215), "new", None), (I(216), "new", "42"), (I(217), "new", "42")])
_c = day(*[item(240 + i, "Rayquaza VMAX 218/203 PSA 10", 1210 + i, minutes=2, slab=("PSA", "10"), _number=n) for i, n in enumerate(("217/203", "218/203", "#218", "2021", "218"))])
check("a warning when the details name another card number than 218", [(n - 240, "card number 217/203" in _c[I(n)]["notes"], _c[I(n)]["unsure"]) for n in range(240, 245)],
      [(0, True, True)] + [(i, False, False) for i in range(1, 5)])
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

_db_day = db
_c = day(item(230, "Rayquaza VMAX 218/203 PSA 10?", 1400, minutes=5000, slab=("BGS", "10")), minutes=16, cfg={**CFG, "sweeps": []})
check("...never pinging a slab that turns out to have another grade", (_c, EB.details), ({}, [I(230)]))
_c = day(item(231, "Rayquaza VMAX 218/203 Holo", 1600, minutes=2, slab=("PSA", "10")))
_it = EB.stock[-1]
_it["price"]["value"], _it["_slab"] = "1490.00", ("PSA", "9")      # the seller corrects the grade and cuts the price
check("a slab the seller has corrected to PSA 9 meanwhile: no @mention, and it isn't followed as a PSA 10 any more",
      ([c["grade"] for c in _c.values()], day(minutes=16), db.execute("SELECT grade FROM details WHERE item_id=?", (I(231),)).fetchone()),
      (["psa10"], {}, ("psa9",)))

print("== target searches: several cards at once, every minute ==")
_stock_day = EB.stock
RAY, TYRA = CFG["watches"][0], {"name": "Tyra", "queries": ["tyranitar v 155/163"], "match_any": [["tyranitar", "155/163"]], "grades": ["ungraded", "psa10", "psa9"],
                                "min_price": 100, "price_band_query": "tyranitar v 155 psa 10",
                                "price_alerts": [{"grade": "psa10", "at_or_below": 500, "mention": "42"}]}
TS = {"watches": ["Ray", "Tyra"], "card_names": ["Rayquaza VMAX", "Tyranitar V"], "words": "(218,155,secret) -japanese"}
TCFG = {**CFG, "watches": [RAY, TYRA], "sweeps": [{"query": "(rayquaza,tyranitar)", "watches": ["Ray", "Tyra"]}], "target_searches": [TS]}
_t = next(t for t in m.scan_tasks(m.effective_config(TCFG)) if t["kind"] == "target")
_p = P(_t["query"], params=_t["params"])
check("the request: card names and grade from the item details, title words, from the lowest floor to the highest target", _p,
      {"q": "(218,155,secret) -japanese", "limit": "200", "sort": "price", "category_ids": "183454",
       "aspect_filter": f"categoryId:183454,Professional Grader:{{{GRADERS['PSA']}}},Grade:{{10}},Card Name:{{Rayquaza VMAX|Tyranitar V}}",
       "filter": "buyingOptions:{FIXED_PRICE},itemLocationRegion:NORTH_AMERICA,price:[200.00..1500.00],priceCurrency:USD"})
check("...without words, and up to a higher price", (lambda t: ("q" in P(t["query"], params=t["params"]), t["params"]["_udhi"], t["high"]))(
      m.target_task({**TS, "words": None, "max_price": 2600}, {"Ray": RAY, "Tyra": TYRA}, 60.0)), (False, "2600.00", 2600))
check("its results needn't share a word", m._query_tokens(_t["query"]), [])
check("a card without a target for that grade isn't in it", [m.target_task({**TS, **k}, {"Ray": RAY, "Tyra": {**TYRA, "price_alerts": []}}, 60.0) and "Ray"
      for k in ({}, {"grade": "bgs10"}, {"card_names": []})], ["Ray", None, None])
_c = m.effective_config(TCFG)
_every = lambda: {(t["kind"], t["watches"][0]): m.task_every(t) for t in m.scan_tasks(_c)}
new_process()
check("how often: targets every minute, group searches every 3, a covered card's own price search every 90", _every(),
      {("target", "Ray"): 60, ("sweep", "Ray"): 180, ("band", "Ray"): 5400, ("band", "Tyra"): 5400})
m.API["uncovered"] = {"Tyra"}
check("...every 10 minutes if the target search has lost the card", _every()[("band", "Tyra")], 600)
new_process()
_other = {**_c, "target_searches": [{**TS, "watches": ["Ray"]}]}
check("...or if none covers it", [m.task_every(t) for t in m.scan_tasks(_other) if t["kind"] == "band"], [5400, 600])
keys(False)
check("on the website there are none", [t["kind"] for t in m.scan_tasks({**TCFG, "sweep_interval_seconds": 30, "price_band_interval_seconds": 600})], ["sweep", "band", "band"])
keys(True)

Clock.start, Clock.t = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc), 0.0
db = fresh_db("targets")
EB.reset()
RN, TN = {"slab": ("PSA", "10"), "_name": "Rayquaza VMAX"}, {"slab": ("PSA", "10"), "_name": "Tyranitar V"}
EB.stock = ([item(500 + i, "Rayquaza VMAX 218/203 PSA 10", 1510 + 10 * i, minutes=9000 + i, epid=EP, **RN) for i in range(8)]
            + [item(520 + i, "Tyranitar V 155/163 PSA 10", 600 + 10 * i, minutes=9000 + i, **TN) for i in range(8)]
            + [item(540, "Tyranitar V 155/163 PSA 9", 300, minutes=9000, slab=("PSA", "9"), _name="Tyranitar V"),
               item(508, "Rayquaza VMAX 218/203 PSA 10", 2000, minutes=9000, epid=EP, **RN)])
TCFG["target_searches"] = [{**TS, "max_price": 2600}]
CARDS.clear()
segment(TCFG, minutes=5)
check("first run: silent, all recorded", (CARDS, db.execute("SELECT COUNT(*) FROM seen").fetchone()[0]), ([], 18))


def cut(n, price, minutes=7, after=150, cfg=TCFG, **change):
    """A price cut `after` seconds into a segment -> (event, mention) and the seconds until the ping, by the way it came."""
    it, at = next(it for it in EB.stock if it["legacyItemId"] == I(n)), Clock.t + after

    def now():
        if Clock.t >= at:
            it["price"]["value"] = f"{price:.2f}"
            it.update(change)
    CARDS.clear()
    EB.on_search = now
    try:
        segment(cfg, minutes=minutes)
    finally:
        EB.on_search = lambda: None
    row = db.execute("SELECT via, ts FROM pings WHERE item_id=? ORDER BY ts DESC LIMIT 1", (I(n),)).fetchone() or (None, None)
    wait = (datetime.fromisoformat(row[1]) - Clock.start).total_seconds() - at if row[1] else None
    return [(c["event"], c["mention"], c["price"]) for c in CARDS if c["id"] == I(n)], row[0], wait


_e, _via, _wait = cut(500, 1450)
ok(f"a price cut under the target: an @mention {_wait:.0f} s later", _e == [("price_alert", "42", 1450.0)] and _via == "target" and _wait <= 70, (_e, _via, _wait))
_e, _via, _wait = cut(521, 500)
ok(f"...for each card at its own target ({_wait:.0f} s)", _e == [("price_alert", "42", 500.0)] and _via == "target" and _wait <= 70, (_e, _via, _wait))
_e, _via, _wait = cut(508, 1800)
ok("...one that stays above it is an ordinary price drop, just as fast", _e == [("drop", None, 1800.0)] and _via == "target" and _wait <= 70, (_e, _via, _wait))
check("...said once", day(cfg=TCFG), {})
_it = next(it for it in EB.stock if it["legacyItemId"] == I(503))
_it["price"]["value"], _it["_own"] = "1450.00", 1600
CARDS.clear(); EB.details.clear()
segment(TCFG, minutes=35)
check("under the target in the search only: looked up every 15 minutes, not every minute, and no @mention", (EB.details.count(I(503)), [c for c in CARDS if c["id"] == I(503)]), (3, []))
_it["_own"] = 1440
check("...once it really is, an @mention at its own price", [(c["event"], c["mention"], c["price"]) for i, c in day(cfg=TCFG).items() if i == I(503)], [("price_alert", "42", 1440.0)])
_words, EB.sent = "rayquaza vmax psa 10", []
segment({**TCFG, "sweeps": []}, minutes=185)
_own = [s for s in EB.sent if s["sort"] == "price" and "Card Name" not in s.get("aspect_filter", "") and "tyranitar" not in s.get("q", "")]
check("a covered card's own price search: every 90 minutes, always by its words (the target search has the item details already)", [s.get("q") for s in _own], [_words] * 3)
_was, _t = EB.stock, next(t for t in m.scan_tasks(m.effective_config(TCFG)) if t["kind"] == "target")
EB.stock, EB.sent = [item(1000 + i, "Rayquaza VMAX 218/203 PSA 10", 1510 + i, **RN) for i in range(430)], []
check("over 200 in its window: the next pages too", (len(m.fetch_listings("www.ebay.com", _t["query"], params=_t["params"])), [s.get("offset") for s in EB.sent], m.API["pages"][_t["query"]]),
      (430, [None, "200", "400"], 3))
EB.stock = _was


def appears(*new, after=200, minutes=8, cfg=TCFG):
    """Listings that go up `after` seconds into a segment -> {number: (event, mention, via, seconds until the ping)}."""
    at = Clock.t + after

    def now():
        while new_ and Clock.t >= at:
            EB.stock.append(item(*new_[0][:2], **{**new_[0][2], "minutes": 0}))
            new_.pop(0)
    new_ = list(new)
    CARDS.clear()
    EB.on_search = now
    try:
        segment(cfg, minutes=minutes)
    finally:
        EB.on_search = lambda: None
    return {int(c["id"]) - int(I(0)): (c["event"], c["mention"], *db.execute("SELECT via FROM pings WHERE item_id=?", (c["id"],)).fetchone(),
            round((datetime.fromisoformat(db.execute("SELECT ts FROM pings WHERE item_id=?", (c["id"],)).fetchone()[0]) - Clock.start).total_seconds() - at)) for c in CARDS}


_r = appears((550, "Rayquaza VMAX 218/203 PSA 10", {"price": 1400, **RN}), (551, "Tyranitar V 155/163 PSA 10", {"price": 700, **TN}))
ok(f"new listings: under the target an @mention, above it a plain ping, both within a minute {[v[3] for v in _r.values()]}",
   {k: v[:3] for k, v in _r.items()} == {550: ("new", "42", "target"), 551: ("new", None, "target")} and all(v[3] <= 70 for v in _r.values()), _r)
_r = appears((552, "Rayquaza VMAX 218/203 PSA 10", {"price": 1300, "slab": ("PSA", "10")}))
ok("one without a card name in its details: the group search finds it, within 3 minutes", _r.get(552, ())[:3] == ("new", "42", "sweep") and _r[552][3] <= 190, _r)

m.meta_set(db, "api_usage", json.dumps({**json.loads(m.meta_get(db, "api_usage")), "last_full": Clock.now().isoformat()}))      # (no full pass for a while)
EB.stock += [item(560, "Rayquaza VMAX 218/203 PSA 10", 1900, minutes=60 * 24 * 9, **RN)]                    # known to no search so far
_rows = lambda n: db.execute("SELECT COUNT(*) FROM seen WHERE item_id=?", (I(n),)).fetchone()[0]
_c = day(minutes=2, cfg={**TCFG, "sweeps": []})
_n = (list(_c), _rows(560))
m.meta_set(db, "api_usage", json.dumps({**json.loads(m.meta_get(db, "api_usage")), "last_full": None}))
check("an older listing above the target isn't its business: the card's own searches ping it as one", (_n, list(day(minutes=3, cfg={**TCFG, "sweeps": []}))), (([], 0), [I(560)]))
_c = day(item(561, "Rayquaza VMAX 218/203 PSA 10", 1350, minutes=60 * 24 * 9, **RN), minutes=2, cfg={**TCFG, "sweeps": []})
check("...under the target it is", [(i, c["mention"]) for i, c in _c.items()], [(I(561), "42")])

_raised = json.loads(json.dumps(TCFG))
_raised["watches"][0]["price_alerts"][0]["below"] = 2000
EB.stock += [item(570 + i, "Rayquaza VMAX 218/203 PSA 10", 1960 + i, minutes=60 * 24 * 9, **RN) for i in range(5)]
_c = day(minutes=3, cfg=_raised)
check("a raised target: what the monitor knew stays quiet, of older listings it never saw three ping at most", [(i, c["mention"]) for i, c in _c.items()],
      [(I(570 + i), "42") for i in range(3)])
check("...that's it", day(minutes=5, cfg=_raised), {})

print("== does the target search still find the cards? ==")
POSTS.clear()
code, out, _log = segment(TCFG, minutes=5)
_full = re.search(r"they saw (\d+) of the (\d+) listings", LOG.getvalue()[-200000:])
ok("every full pass compares it with the cards' own searches", bool(_full) and int(_full[1]) >= 0.9 * int(_full[2]) > 9, _full and _full[0])
for it in EB.stock:
    if it.get("_name") == "Tyranitar V":
        it["_name"] = "Tyranitar V (Alternate)"            # eBay renames the card
_force = lambda: m.meta_set(db, "api_usage", json.dumps({**json.loads(m.meta_get(db, "api_usage")), "last_full": None}))
_force()
_n = len(EB.sent)
code, out, _log = segment(TCFG, minutes=25)
check("one card gets lost: a silent note names it", [(p["title"], p["silent"], p["mention"], "for: Tyra." in p["text"]) for p in POSTS], [("ℹ️ Fast price search", True, None, True)])
_own = [s for s in EB.sent[_n:] if s.get("q") == "tyranitar v 155 psa 10"]
ok(f"...and its own price search is back to every 10 minutes ({len(_own)} in 25)", len(_own) == 3 and len([s for s in EB.sent[_n:] if s.get("q") == "rayquaza vmax psa 10"]) == 1)
_n = len(EB.sent)
segment(TCFG, minutes=25)
check("...in the next runs too, without another note", (len([s for s in EB.sent[_n:] if s.get("q") == "tyranitar v 155 psa 10"]), len(POSTS)), (3, 1))
for it in EB.stock:
    if it.get("_name") == "Tyranitar V (Alternate)":
        it["_name"] = "Tyranitar V"
_force()
segment(TCFG, minutes=5)
check("...until a full pass sees that it's back", m.meta_get(db, "target_uncovered"), "[]")
POSTS.clear()
_was, EB.stock = EB.stock, [{k: v for k, v in it.items() if k != "_name"} for it in EB.stock]
segment(TCFG, minutes=5)
check("a target search that returns nothing at all is noticed at once", [("returned nothing" in p["text"], "Ray, Tyra" in p["text"]) for p in POSTS], [(True, True)])
EB.stock = _was
_force()
segment(TCFG, minutes=5)
check("...and when it's back", (m.meta_get(db, "target_uncovered"), len(POSTS)), ("[]", 1))

POSTS.clear()
_mine = lambda sent: [s for s in sent if "Card Name" in s.get("aspect_filter", "")]
_n = len(EB.sent)
EB.search_code = lambda n: 400 if _mine(EB.sent[-1:]) and len(_mine(EB.sent[_n:])) % 5 else 200
segment(TCFG, minutes=16)
check("a target search refused four times in a row, then answered, and again: nothing to say", ([p["title"] for p in POSTS], m.meta_get(db, "target_uncovered")), ([], "[]"))
_n = len(EB.sent)
EB.search_code = lambda n: 400 if len(_mine(EB.sent[_n:])) > 2 and _mine(EB.sent[-1:]) else 200
_force()
code, out, _log = segment({**TCFG, "api": {"poll_interval_seconds": 900}}, minutes=35)
check("refused from the third time on while eBay answers the others: said once, silently", [(p["title"], p["silent"], "gets no answer" in p["text"], "Ray, Tyra" in p["text"]) for p in POSTS],
      [("ℹ️ Fast price search", True, True, True)])
check("...what it saw before doesn't count in the full passes after", (len(re.findall(r"\(full scan", _log)), m.meta_get(db, "target_uncovered")), (2, '["Ray", "Tyra"]'))
_own = [s["_at"] for s in EB.sent[_n:] if s["sort"] == "price" and not _mine([s])]
ok(f"...the cards' own price searches are back to every 10 minutes ({len(_own)} in 35)", code == 0 and 7 <= len(_own) <= 9, _own)
_n = len(EB.sent)
EB.search_code = 200
_force()
segment(TCFG, minutes=5)
check("...until it answers again", (m.meta_get(db, "target_uncovered"), len(POSTS)), ("[]", 1))
POSTS.clear()
EB.search_code = 500
segment(TCFG, minutes=30)
check("eBay answers nobody: that's the outage notice's business", ([p["title"] for p in POSTS if p["title"] == "ℹ️ Fast price search"], m.meta_get(db, "target_uncovered")), ([], "[]"))
EB.search_code = 200

print("== the quiet hours ==")
new_process()
m.set_api_pace(m.effective_config(REAL))
_at = lambda h, month=12: m.api_slowdown(datetime(2026, month, 24, h, 30, tzinfo=timezone.utc))
check("10 PM to 5 AM Pacific, winter and summer", ([h for h in range(24) if _at(h) == 2], [h for h in range(24) if _at(h, 7) == 2]), (list(range(6, 13)), list(range(5, 12))))
_from = datetime(2026, 12, 24, 5, 30, tzinfo=timezone.utc)
check("they count half", (m.full_speed_seconds(_from, _from + timedelta(hours=2)), m.full_speed_seconds(_from, _from)), (1800 + 5400 / 2, 0.0))
check("no quiet hours set: always full speed", (m.set_api_pace({**m.effective_config(REAL), "quiet_from_hour": 0, "quiet_to_hour": 0}), _at(8))[1], 1.0)
_t = [{"every": 60.0, "query": "x"}]
m.API["pages"]["x"] = 2
check("a search that needs two pages counts twice", m.fast_calls_per_second(_t), 2 / 60)

print("== when the rules change ==")
db = _db_day                                                  # (back to the day with the card)
m.DB_PATH = os.path.join(_TMPD, "day.db")
EB.stock = _stock_day
_it = next(it for it in EB.stock if it["legacyItemId"] == I(140))
_it.update(conditionId="2750", condition="Graded", _slab=("PSA", "10", "140978564"))        # known since the first run as a $625 raw copy
m.MATCHER_VERSION += "-next"
_c = day(item(220, "Rayquaza VMAX 218/203", 1105, minutes=2))
check("an old 'raw' copy turns out to be a slab: recorded quietly; the new listing pings", list(_c), [I(220)])
check("...with its grade and the target marked as seen", db.execute("SELECT grade, price_alerted FROM seen WHERE item_id=?", (I(140),)).fetchone(), ("psa10", 1))
check("...also in the runs after", day(), {})

print("== a card added while the monitor runs ==")
db = fresh_db("added")
EB.reset()
EB.stock = ([item(600 + i, "Rayquaza VMAX 217/203 rainbow", 200, minutes=60 + i) for i in range(200)]
            + [item(800, "Rayquaza VMAX 218/203", 1100, minutes=8000), item(801, "Timeless Celebi 10th Movie holo", 30, minutes=9000)])
_ray = {**CFG, "poll_interval_seconds": 9000, "sweeps": [{"query": "(rayquaza,celebi)", "watches": ["Ray"]}]}
_both = {**_ray, "sweeps": [{"query": "(rayquaza,celebi)", "watches": ["Ray", "Celebi"]}],
         "watches": CFG["watches"] + [{"name": "Celebi", "queries": ["celebi 10th movie"], "match_any": [["celebi", "10th movie"]], "grades": ["ungraded"]}]}
check("before: the full pass, without the card", (day(cfg=_ray), m.meta_get(db, "seeded:Ray")), ({}, "1"))
_n = lambda: db.execute("SELECT COUNT(*) FROM seen WHERE watch='Celebi'").fetchone()[0]
check("the card joins, hours before the next full pass: its group search's page has nothing of it",
      (day(cfg=_both), _n(), m.meta_get(db, "seeded:Celebi")), ({}, 0, None))
check("the first new listing pings all the same", [(i, c["event"]) for i, c in day(item(802, "Timeless Celebi 10th Movie", 31, minutes=2), cfg=_both).items()], [(I(802), "new")])
Clock.t += 2 * 9000
check("its first full pass records silently what has been up for long", (day(minutes=15, cfg=_both), _n(), m.meta_get(db, "seeded:Celebi")), ({}, 2, "1"))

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


def ping(price=1400.0, feedback=(484, 100.0), notes=(), unsure=False, gone=False, **kw):
    x = {**L(item(300, LABEL, price, minutes=3)), "feedback": feedback, "_notes": list(notes), "_unsure": unsure, "_gone": gone}
    _REAL_CARD("https://discord.test/wh", "Rayquaza VMAX Alt Art 218/203 (Evolving Skies)", x, "psa10", **kw)
    e = _sent[-1]["embeds"][0]
    return _sent[-1]["content"], e["description"], {f["name"]: f["value"] for f in e["fields"]}


_t, _d, _f = ping(mention="42", alert_threshold=1500.0)
check("a target ping's first line", _t.split(" · ")[:3], ["<@42> 🔔 $1,400.00", "PSA 10", "$100 (6.7%) under your $1,500.00 target"])
check("the seller's feedback is a field, without a warning", (_f["Seller feedback"], "⚠️" in _d), ("484 (100% positive)", False))
_t, _d, _f = ping(mention="42", alert_threshold=1500.0, notes=["📇 note one", "Certificate [1](https://x)"], unsure=True)
ok("a doubtful one says so on the phone too", "PSA 10 · CHECK THE PHOTO · $100" in _t and "📇 note one\nCertificate [1](https://x)\n\n**[View" in _d, (_t, _d))
ok("...and one that is probably gone", "PSA 10 · PROBABLY GONE · $100" in ping(mention="42", alert_threshold=1500.0, gone=True)[0])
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
m.set_api_pace(_c)
_from = datetime(2026, 12, 24, 8, tzinfo=timezone.utc)
_secs = m.full_speed_seconds(_from, _from + timedelta(days=1))
_day = _secs * (m.fast_calls_per_second(m.scan_tasks(_c)) + (m.full_pass_searches(_c) + 5) / _c["poll_interval_seconds"])
ok(f"a day costs about {_day:,.0f} of 5,000 calls", _day < 0.95 * 5000)
_tt = [t for t in m.scan_tasks(_c) if t["kind"] == "target"]
check("every price target is in a target search, which looks from its card's price floor to past the target",
      (sorted(n for t in _tt for n in t["watches"]), [(w["name"], r["below"]) for t in _tt for w in REAL["watches"] if w["name"] in t["watches"]
       for r in m.parse_price_alerts(w) if not t["low"] <= m.band_floor(w, r) < r["below"] <= t["high"]]),
      (sorted(w["name"] for w in REAL["watches"] if w.get("price_alerts")), []))
for _w, _name, _title, _want in [       # card names and titles of live listings, 2026-12-24
    ("Rayquaza VMAX", "Rayquaza VMAX", LABEL, True), ("Rayquaza VMAX", "Rayquaza VMAX", "PSA 10 Rayquaza VMAX - 218/203 - Evolving Skies - Pokemon", True),
    ("Rayquaza VMAX", "Rayquaza VMAX", "2021 POKEMON SWORD & SHIELD EVOLVING SKIES #111 FULL ART/RAYQUAZA VMAX PSA 10", False),
    ("Giratina V", "Giratina V", "POKEMON LOST ORIGIN GIRATINA V ALT ART #186 - ENGLISH - PSA 10", True),
    ("Giratina V", "Giratina V", "2022 Pokemon Japanese Giratina V Lost Abyss 111/100 PSA 10", False),
    ("Mew ex", "Mew Ex", "PSA 10 GEM MINT Pokemon Mew ex Paldean Fates Special Illustration Rare 232/091", True),
    ("Tyranitar V", "Tyranitar V", "PSA 10 Tyranitar V - 155/163 - Battle Styles - Pokemon", True),
    ("Mewtwo & Mew", "Mewtwo & Mew GX", "2019 POKEMON SUN & MOON BLACK STAR PROMOS #SM191 FULL ART/MEWTWO & MEW GX PSA 10", True),
    ("Mewtwo & Mew", "Mewtwo & Mew GX", "2019 POKEMON JAPANESE SM-P PROMO MEWTWO & MEW GX SPECIAL JUMBO PIKACHU PSA 10", False),
    ("Espeon & Deoxys", "Espeon & Deoxys GX", "2020 POKEMON SUN & MOON BLACK STAR PROMOS #SM240 ESPEON & DEOXYS GX PSA 10", True)]:
    _t = next(t for t in _tt if any(n.startswith(_w) for n in t["watches"]))
    EB.stock = [item(1, _title, (_t["low"] + _t["high"]) / 2, slab=("PSA", "10"), _name=_name)]
    check(f"...{'finds' if _want else 'skips'} {_title[:80]}", len(m.fetch_listings("www.ebay.com", _t["query"], params=_t["params"])), int(_want))
ok("every price target has a price search by catalogue number too",
   all(len(t["api_queries"]) == 2 and t["api_queries"][1].endswith(" psa10") for t in m.scan_tasks(_c) if t["kind"] == "band"))
_bad = json.loads(json.dumps(REAL))
_bad.update(target_searches=[{"watches": ["Nobody", REAL["watches"][-1]["name"]], "card_names": ["A|B"], "words": "(a,b", "max_price": "9", "grades": "psa10"}, 5, {}], api={"quiet_from_hour": 25})
_bad["watches"][0].update(api_queries="epid:1", catalog={"epids": "12", "number": "x", "nto": []})
_bad["watches"][1]["queries"].append("epid:5")
_bad["watches"][2]["api_queries"] = ["epid:5 rwa"]
check("mistakes in them are named", [any(k in w for w in quiet_warnings(_bad)) for k in
      ("'api_queries' must be a list", "needs \"epids\"", "needs \"title\"", "digits only", "unknown key 'nto'", "'epid:5'", "'epid:5 rwa'",
       "target search #0: needs \"card_names\"", "'words'='(a,b'", "'max_price'='9'", "unknown key 'grades'", "unknown watch 'Nobody'", "has no price target",
       "target search #1: must be an object", "target search #2: needs", "'quiet_from_hour'=25")], [True] * 16)
_ts = REAL["target_searches"][0]
check("...a list of nonsense, or none, stops nothing", [len(m.scan_tasks(m.effective_config({**REAL, "target_searches": x})))
      for x in ([5, {}, None, {**_ts, "watches": 7}, {**_ts, "watches": _ts["watches"][0]}, {**_ts, "card_names": "Mew"}], "x", 7, None)], [9] * 4)
check("...words that are none are left out", P("details:x psa10", params=m.target_task({**_ts, "words": 7}, {w["name"]: w for w in REAL["watches"]}, 60.0)["params"]).get("q"), None)
ok("...and named", sum("needs \"watches\"" in w for w in quiet_warnings({**REAL, "target_searches": [{**_ts, "watches": 7}, {**_ts, "watches": [["x"]]}]})) == 1)
ok("the keys and tokens never reached a log", not NOTE.search(LOG.getvalue()))

finish()
