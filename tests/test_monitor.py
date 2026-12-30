#!/usr/bin/env python3
"""Offline regression tests for ebay_monitor (no network). Run: python tests/test_monitor.py

Covers grade classification, language, card/lot/auction/region filters, price
parsing, config validation, and the end-to-end new-listing + price-drop logic in
scan_once (with fetch/Discord mocked and a temp DB).
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ebay_monitor as m

# Real fetch_all captured before any test mocks m.fetch_all (it calls the module-global
# fetch_listings by name, so patching m.fetch_listings still applies to this reference).
_REAL_FETCH_ALL = m.fetch_all
_REAL_SEND_DISCORD = m.send_discord
# Other real functions later tests need after earlier sections mocked them.
_REAL = {k: getattr(m, k) for k in ("fetch_all", "fetch_listings", "fetch_sold_sales", "get_market_prices",
                                    "active_asking_reference", "send_discord", "send_simple_discord",
                                    "get_session")}

# Emojis appear in some log lines. Production wraps stdout in _Tee (which swallows
# console-encoding errors) and CI is UTF-8; a bare Windows console (cp1252) is not,
# so make this harness tolerate un-encodable chars the same way.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

# Private temp dir per run: fixed %TEMP% DB names collided when two suites ran at once.
_TMPD = tempfile.mkdtemp(prefix="ebay_test_")

fails = []


def check(name, got, want):
    if got != want:
        fails.append(name)
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")
    else:
        print(f"  [pass] {name}")


def ok(name, cond):
    check(name, bool(cond), True)


# --------------------------------------------------------------------------
print("== classify_grade ==")
# BGS/Beckett grade word BEFORE the number ("BGS Gem Mint 9.5", "BGS Pristine 10",
# "Beckett Black Label 10") must still bucket as bgs9.5/bgs10 (audit fix).
check("BGS Gem Mint 9.5", m.classify_grade("Charizard BGS Gem Mint 9.5"), "bgs9.5")
check("BGS Pristine 10", m.classify_grade("Charizard BGS Pristine 10"), "bgs10")
check("Beckett Black Label 10", m.classify_grade("Espeon Beckett Black Label 10"), "bgs10")
check("BGS GEM MT 9.5", m.classify_grade("Lugia BGS GEM MT 9.5"), "bgs9.5")
check("the grade for a part of the card isn't the slab's", [m.classify_grade(t) for t in (          # (pinged as a BGS 10, 2026-12-28)
    "Mega Gengar ex SIR 284/217 BGS 9 MINT Beckett 10 Surface", "Mega Gengar BGS 9.5 Beckett 10 Surface", "Mega Gengar BGS 10 Pristine 9.5 centering")],
      ["other_graded", "bgs9.5", "bgs10"])
check("what it might get if graded isn't its grade", [m.classify_grade(t) for t in (                 # (pinged as a PSA 10, 2026-12-28)
    "Blastoise & Piplup GX Alt Full Art 215/236 if graded 100% PSA 10-9", "Mew ex 232/091 NM if it is graded PSA 10", "Mew ex 232/091 PSA 10-9",
    "Lugia PSA 10 - 9/111 Neo Genesis", "Lugia PSA 10-9/111", "Mew ex PSA 10 - 9 pop report", "Mew ex PSA 10, graded 2024")],
      ["ungraded", "ungraded", "ungraded", "psa10", "psa10", "psa10", "psa10"])
check("Beckett Graded 10 lot stays other", m.classify_grade("Beckett Graded 10 Cards Lot"), "other_graded")
check("PSA 10", m.classify_grade("PSA 10 Luffy ST26-005"), "psa10")
check("PSA 100 not PSA10", m.classify_grade("Lot of PSA 100 Luffy"), "other_graded")
check("BGS 9.5", m.classify_grade("Luffy BGS 9.5"), "bgs9.5")
check("BGS 10 not 9.5", m.classify_grade("Luffy BGS 10 Pristine"), "bgs10")
check("Beckett 9.5", m.classify_grade("Luffy Beckett 9.5"), "bgs9.5")
check("PSA 9 -> its own psa9 bucket", m.classify_grade("Luffy PSA 9"), "psa9")
check("PSA 8 -> other", m.classify_grade("Luffy PSA 8"), "other_graded")
check("POT PSA 9-10 range = raw pitch", m.classify_grade("Slowpoke & Psyduck GX 218/236 Full Art Holo POT PSA 9-10"), "ungraded")
check("potential PSA 9/10 = raw pitch", m.classify_grade("Charizard raw potential PSA 9/10"), "ungraded")
check("CGC 10", m.classify_grade("Luffy CGC 10"), "cgc10")
check("CGC 10 Gem Mint", m.classify_grade("Zapdos ex 202/165 CGC 10 Gem Mint"), "cgc10")
check("CGC 10 Pristine", m.classify_grade("Charizard CGC 10 Pristine"), "cgc10")
check("CGC Pristine 10", m.classify_grade("Charizard CGC Pristine 10"), "cgc10")
check("CGC-10 hyphen", m.classify_grade("Luffy CGC-10"), "cgc10")
check("CGC10 no space", m.classify_grade("Luffy CGC10"), "cgc10")
check("CGC 9.5 stays other", m.classify_grade("Luffy CGC 9.5"), "other_graded")
check("CGC 10th anniversary not cgc10", m.classify_grade("Pokemon CGC 10th Anniversary Promo"), "other_graded")
check("ready for CGC -> raw", m.classify_grade("Mew 232/091 NM ready for CGC grading"), "ungraded")
check("raw", m.classify_grade("Luffy ST26-005 SP Foil English"), "ungraded")
check("ACE 10 slab -> other", m.classify_grade("O-Nami ACE 10 OP06-101"), "other_graded")
check("TAG 10 slab -> other", m.classify_grade("Chopper TAG 10 ST01-006"), "other_graded")
check("ARS 10 slab -> other", m.classify_grade("Luffy ARS 10 ST26-005"), "other_graded")
check("Ace character raw", m.classify_grade("Portgas D. Ace OP01-002 NM"), "ungraded")
check("with tag raw", m.classify_grade("Nami OP06-101 mint with tag"), "ungraded")
check("PSA-10 hyphen", m.classify_grade("Luffy ST26-005 PSA-10 Gem"), "psa10")
check("PSA10 no space", m.classify_grade("Luffy ST26-005 PSA10"), "psa10")
check("BGS-9.5 hyphen", m.classify_grade("Luffy BGS-9.5"), "bgs9.5")
check("BGS10 no space", m.classify_grade("Luffy BGS10 Pristine"), "bgs10")
# GLUED mid-grade slabs (grader fused to a single/half digit, no space) must bucket
# as other_graded, not leak into ungraded. Regression: a bare \b after the company
# name failed here because "A9" has no letter/digit boundary.
check("PSA9 glued -> psa9 (a slab, not raw)", m.classify_grade("Lugia ex 031/PLAY PSA9"), "psa9")
# 2026-10-18 corpus review: a PSA-10 comparison on another grader's slab is not a PSA 10
check("'CGC 10 PRISTINE (PSA 10+)' -> cgc10, not psa10",
      m.classify_grade("Pokemon Slowking 2003 Aquapolis H22/H32 Holo CGC 10 PRISTINE (PSA 10+) Pop 2"), "cgc10")
check("'BGS 9.5 (PSA 10 equivalent)' -> bgs9.5", m.classify_grade("Mew ex 232/091 BGS 9.5 (PSA 10 equivalent)"), "bgs9.5")
check("raw 'looks like a PSA 10' -> ungraded", m.classify_grade("Mew ex 232/091 NM looks like a PSA 10"), "ungraded")
check("'(PSA 10)' alone stays a PSA 10", m.classify_grade("Mew ex 232/091 Paldean Fates (PSA 10)"), "psa10")
# 2026-11-06 probe: a $3,000 BGS 9.5 titled with a bare "(Psa 10)" read as a PSA 10 under target
check("'BGS 9.5 ... (Psa 10)' -> bgs9.5 (a claim about the BGS slab)",
      m.classify_grade("Espeon & Deoxys GX BGS 9.5 Tag Team Power Collection #SM240 (Psa 10)"), "bgs9.5")
check("'CGC 10 (=PSA 10)' -> cgc10", m.classify_grade("Luffy ST26-005 CGC 10 (=PSA 10)"), "cgc10")
check("'CGC Pristine (PSA 10)' -> cgc10", m.classify_grade("Mew ex 232/091 CGC Pristine (PSA 10)"), "cgc10")
check("'TAG 10 (PSA 10)' -> other_graded", m.classify_grade("Giratina V 186/196 TAG 10 (PSA 10)"), "other_graded")
check("'Tag Team ... (PSA 10)' stays a PSA 10 (TAG with no grade isn't a grader)",
      m.classify_grade("Espeon & Deoxys GX Tag Team SM240 2020 (PSA 10)"), "psa10")
# 2026-11-07 probe: CGC 10s pitched for a PSA crossover at $550-595 read as PSA 10s
check("'CGC 10 ... PSA 10 XOVER' -> cgc10",
      m.classify_grade("CGC 10 Tyranitar V 155/163 Pokemon Battle Styles 2021 CGC 10 PSA 10 XOVER"), "cgc10")
check("'BGS 9.5 ... crossover to PSA 10' -> bgs9.5",
      m.classify_grade("Charizard 100/97 BGS 9.5 Gem Mint crossover to PSA 10"), "bgs9.5")
check("a plain PSA 10 stays a PSA 10", m.classify_grade("Tyranitar V 155/163 Alt Art PSA 10 Gem Mint"), "psa10")
check("'PSA 10 crossover' with no other grade stays a PSA 10",
      m.classify_grade("Tyranitar V 155/163 PSA 10 crossover"), "psa10")
# 2026-11-07 matching review: every PSA-10 aside on another grader's slab, raw pitches, and the
# real '$2,500 BGS 9.5 ... PSA 10' Mewtwo & Mew listing (it would have fired the < $1,500 target)
for _t, _g in (("Pokemon BGS 9.5 Mewtwo & Mew GX #SM191 Tag Team Ton Promo 2019 PSA 10", "bgs9.5"),
               ("Espeon & Deoxys GX BGS 9.5 Tag Team Power Collection #SM240 (PSA 10 Gem Mint)", "bgs9.5"),
               ("Espeon & Deoxys GX SM240 Black Star Promo BGS 9.5 = PSA 10", "bgs9.5"),
               ("Espeon & Deoxys GX SM240 Black Star Promo BGS 9.5 [PSA 10]", "bgs9.5"),
               ("Mew ex 232/091 Paldean Fates SIR CGC 10 Pristine = PSA 10", "cgc10"),
               ("Giratina V 186/196 Lost Origin Alt Art CGC 10 Gem Mint - PSA 10 Quality", "cgc10"),
               ("Mew ex 232/091 Paldean Fates SIR Raw - Could Grade PSA 10", "ungraded"),
               ("Mewtwo & Mew GX SM191 Promo Raw PSA 10 Centering", "ungraded"),
               ("Rayquaza VMAX 218/203 Alt Art Evolving Skies Raw NM - PSA 10 Quality", "ungraded"),
               ("Mew ex 232/091 Great Candidate for PSA 10", "ungraded"),
               ("Mew ex 232/091 Paldean Fates should grade a PSA 10", "ungraded"),
               ("Mew ex 232/091 Paldean Fates SIR (No PSA 10)", "ungraded"),
               ("Mew ex 232/091 Paldean Fates SIR PSA 10 Gem Mint", "psa10"),
               ("Mew ex PSA 10 - Ready To Ship", "psa10"),
               ("Charizard CGC 10 Pristine not PSA 10", "cgc10")):
    check(f"grade: {_t[:60]}", m.classify_grade(_t), _g)
check("'PSA 10 + free toploader' stays a PSA 10", m.classify_grade("Giratina V 186/196 PSA 10 + Free Toploader"), "psa10")
check("number-less 'CGC Pristine' -> cgc10",
      m.classify_grade("Pokemon Mew ex 232/091 SV Paldean Fates SIR Full Art Holo CGC Pristine 2024 EN"), "cgc10")
check("'CGC Pristine 10 candidate' stays raw", m.classify_grade("Mew ex 232/091 CGC Pristine 10 candidate"), "ungraded")
check("AGS slab -> other_graded (not raw)", m.classify_grade("2003 POKEMON HOUNDOOM H11 AQUAPOLIS HOLO AGS MINT 9"), "other_graded")
check("OCE slab -> other_graded", m.classify_grade("Espeon 1/75 Neo Discovery OCE GEM MINT 9"), "other_graded")
check("PSA8 glued -> other", m.classify_grade("Charizard Base Set PSA8"), "other_graded")
check("BGS9 glued -> other", m.classify_grade("Lugia BGS9"), "other_graded")
check("CGC9 glued -> other", m.classify_grade("Lugia CGC9"), "other_graded")
check("SGC9 glued -> other", m.classify_grade("Lugia SGC9"), "other_graded")
check("PSA9.5 glued -> other", m.classify_grade("Lugia PSA9.5"), "other_graded")
# grade words between "PSA" and "10" must still bucket as psa10 (common on slabs)
check("PSA GEM MT 10", m.classify_grade("Charizard PSA GEM MT 10 020/073"), "psa10")
check("PSA Grade 10", m.classify_grade("Celebi V 245/264 PSA Grade 10"), "psa10")
check("PSA GEM MINT 10", m.classify_grade("Mew ex 232/091 PSA GEM MINT 10"), "psa10")
check("PSA Graded 10 lot stays other", m.classify_grade("PSA Graded 10 Cards Lot"), "other_graded")
# aspirational grading on RAW cards must stay ungraded (not read as graded)
check("ready for PSA -> raw", m.classify_grade("Charizard 020/073 NM Ready for PSA Grading"), "ungraded")
check("perfect for PSA -> raw", m.classify_grade("Luffy OP05-119 Mint Perfect for PSA"), "ungraded")
check("send in for BGS -> raw", m.classify_grade("Rayquaza V 194/203 prime to send in for BGS"), "ungraded")

print("== language ==")
check("japanese word", m.title_language("Luffy ST26-005 Japanese"), "japanese")
check("cjk", m.title_language("ルフィ ST26-005"), "cjk")
check("unknown", m.title_language("Luffy ST26-005 Foil"), "unknown")
ok("en keeps unknown", m.passes_language("Luffy ST26-005 Foil", "english"))
_la = "2026 POKEMON LATIN AMERICAN ASC LA-ASCENDED HEROES #284 MEGA GENGAR EX PSA 10"      # (Spanish; pinged 2026-12-26)
ok("PSA's 'Latin American' print isn't the English card", not m.passes_language(_la, "english") and m.passes_language(_la, "any"))
ok("...the same label for the English print is", m.passes_language("2026 POKEMON ASC EN-ASCENDED HEROES #284 MEGA GENGAR EX PSA 10", "english"))
ok("...nor are the Indonesian and Thai ones", not any(m.passes_language(t, "english") for t in (
    "Mewtwo & Mew GX SM191 TAG TEAM Promo Holo 270 HP English Pokémon TCG Indonesian!", "2024 Pokemon SV4a Indonesia Mew EX PSA 10", "2023 POKEMON THAI SV2A #205 MEW EX PSA 10")))
ok("en drops japanese", not m.passes_language("Luffy Japanese", "english"))
ok("any keeps japanese", m.passes_language("Luffy Japanese", "any"))
# enumerated/negated language run must NOT flip an English card to a foreign language
check("english NOT jp+cn -> english", m.title_language("Luffy OP05-119 English NOT Japanese Chinese"), "english")
check("english NOT jp/kr -> english", m.title_language("Charizard English NOT Japanese/Korean"), "english")
check("not from japan -> english", m.title_language("Charizard English not from Japan"), "english")
ok("enumerated negation passes english", m.passes_language("Luffy English NOT Japanese Chinese", "english"))
ok("real japanese still dropped", not m.passes_language("Luffy from Japan", "english"))
check("korean hangul -> cjk", m.title_language("루피 카드 OP05-119"), "cjk")
# negated foreign mentions ("English NOT Japanese") must not flip an English card
check("English NOT Japanese", m.title_language("Luffy OP05-119 English NOT Japanese"), "english")
check("not a Japan import", m.title_language("Luffy OP05-119 not a Japan import English"), "english")
ok("en keeps 'not japanese'", m.passes_language("Luffy OP05-119 English NOT Japanese", "english"))
# a determiner between "not" and the language word ("not THE/this/any Japanese") must also
# be stripped so a genuinely-English listing isn't dropped (audit fix).
ok("en keeps 'not the japanese'", m.passes_language("Luffy English not the Japanese version", "english"))
ok("en keeps 'not this japanese'", m.passes_language("Espeon 1/75 Neo Discovery not this Japanese", "english"))
ok("en keeps 'not any japanese'", m.passes_language("Psyduck #20 not any Japanese reprint", "english"))
# ...but a NON-determiner word between "not" and the language word must NOT over-strip:
# a real foreign card is still dropped.
ok("drops 'not the cheap japanese'", not m.passes_language("Charizard not the cheap Japanese knockoff", "english"))
ok("drops bare japanese", not m.passes_language("Mew ex 347/190 Japanese SAR", "english"))
ok("bare japanese still dropped", not m.passes_language("Luffy OP05-119 Japanese", "english"))
# European-language prints share the collector number, so an 'english' watch must DROP
# them (added when Aquapolis turned out NOT to be English-only). Whole-word markers +
# only the safe short abbreviations (ita/ital/deu), never fr/de/it/es.
check("italiano -> eu", m.title_language("Umbreon H29/H32 Aquapolis Italiano"), "eu")
check("deutsch -> eu", m.title_language("Umbreon H29/H32 Aquapolis Deutsch"), "eu")
check("ITA abbrev -> eu", m.title_language("Azumarill H4/H32 Aquapolis Holo ITA WOTC"), "eu")
ok("en drops eu (italian)", not m.passes_language("Umbreon H29/H32 Aquapolis Italian", "english"))
ok("en drops eu (francais)", not m.passes_language("Charizard 100/97 EX Dragon francais", "english"))
ok("any keeps eu", m.passes_language("Umbreon H29 Aquapolis Italiano", "any"))
# safety: 'ita' inside a word (digital) must NOT flag; 'FR'=Fair grade must NOT flag French
check("digital not eu (word boundary)", m.title_language("Pokemon Digital Umbreon H29 Aquapolis"), "unknown")
check("FR=Fair not eu", m.title_language("Charizard 100/97 EX Dragon FR condition"), "unknown")
ok("en keeps 'English NOT German'", m.passes_language("Umbreon H29 Aquapolis English NOT German", "english"))

print("== matches_filters / require / aliases / match_any ==")
ok("require hit (punct-insensitive)", m.matches_filters("Luffy OP05 119 Manga", ["op05-119"], []))
ok("require miss", not m.matches_filters("Luffy OP05-060", ["op05-119"], []))
ok("AND both", m.matches_filters("Sanji OP10-005 Flagship", ["op10-005", "flagship"], []))
ok("AND one missing", not m.matches_filters("Sanji OP10-005 Royal Blood", ["op10-005", "flagship"], []))
ok("alias OR hit", m.matches_filters("O-Nami OP06-101 OP07 Alt", ["op06-101", ["500 years", "op07"]], []))
ok("alias OR miss", not m.matches_filters("O-Nami OP06-101 Wings", ["op06-101", ["500 years", "op07"]], []))
ok("default excludes proxy", not m.matches_filters("Luffy OP05-119 Proxy", ["op05-119"], []))
ok("per-watch exclude", not m.matches_filters("Luffy OP05-119 bundle", ["op05-119"], ["bundle"]))
MA = [["op15-086", ["alt art"]], [["nami"], ["alt art"], ["kami island"], ["sr"]]]
ok("match_any via number", m.matches_filters("Nami OP15-086 Alt Art SR", None, [], MA))
ok("match_any via name fallback", m.matches_filters("Nami Alt Art SR Kami Island", None, [], MA))
ok("match_any base excluded", not m.matches_filters("Nami OP15-086 Foil Kami Island", None, [], MA))

print("== is_lot ==")
ok("multi-number lot", m.is_lot("Luffy OP12-015 + ST26-005 + OP02-062 Set"))
ok("single card not lot", not m.is_lot("Bandai OP15 Luffy ST26-005 SP 2026"))
# Pokemon same-set multi-number lot (two numbers sharing a set total)
ok("pokemon two-number lot", m.is_lot("Mew ex 232/091 + 216/091 two-card lot"))
ok("pokemon single not lot", not m.is_lot("Mew ex 232/091 Paldean Fates SIR"))
ok("pop-report ratio not lot", not m.is_lot("Mew ex 232/091 PSA 10 POP 12/500"))
# a single card naming a sibling number in a comparison is NOT a lot
ok("sibling comparison not lot", not m.is_lot("Rayquaza V 194/203 not the VMAX 218/203"))
ok("paren sibling not lot", not m.is_lot("Giratina V 186/196 (not 130/196 regular)"))
ok("real 2-number lot still lot", m.is_lot("Mew ex 232/091 + 216/091 two-card lot"))

print("== is_bulk_or_sealed (word-boundary; no substring misfire) ==")
ok("booster box", m.is_bulk_or_sealed("Celebi V 245/264 Fusion Strike Booster Box Sealed"))
ok("ETB", m.is_bulk_or_sealed("Giratina V 186/196 Lost Origin Elite Trainer Box ETB"))
ok("bulk lot", m.is_bulk_or_sealed("Mew ex 232/091 Bulk Lot 50 Cards"))
ok("cards collection", m.is_bulk_or_sealed("Fusion Strike 245 Cards Collection Celebi V"))
ok("bare word lot", m.is_bulk_or_sealed("Giratina V 186/196 + Palkia lot"))
ok("Holo TCG single (not sealed)", not m.is_bulk_or_sealed("Giratina V 186/196 Lost Origin Holo TCG"))
ok("Holo Trading Card single", not m.is_bulk_or_sealed("Celebi V 245/264 Fusion Strike Holo Trading Card"))
ok("etb substring not misfire", not m.is_bulk_or_sealed("Pokemon trumpetbandit Celebi V 245/264"))
ok("plain single not sealed", not m.is_bulk_or_sealed("Mew ex 232/091 Paldean Fates SIR NM"))
ok("'not a lot' single not sealed", not m.is_bulk_or_sealed("Luffy OP05-119 SEC single card not a lot"))
ok("real bare-word lot still caught", m.is_bulk_or_sealed("Giratina V 186/196 + Palkia lot"))
# PLURAL sealed/bulk terms must also be caught (the trailing \b previously let plurals slip; audit fix)
ok("booster boxes plural", m.is_bulk_or_sealed("Lost Origin Booster Boxes chase Giratina V 186/196"))
ok("booster packs plural", m.is_bulk_or_sealed("Neo Genesis Booster Packs Lugia 9/111"))
ok("bundles plural", m.is_bulk_or_sealed("Evolving Skies Bundles Rayquaza V 194/203"))
ok("card lots plural", m.is_bulk_or_sealed("Psyduck #20 WOTC Black Star Card Lots"))
ok("playsets plural", m.is_bulk_or_sealed("Espeon 1/75 Neo Discovery Playsets"))
ok("plural 'not a lot' guard still holds", not m.is_bulk_or_sealed("Lugia 9/111 Neo Genesis single not a lot"))

print("== extended-art-case merch exclude ==")
ok("extended artwork case excluded",
   not m.matches_filters("Pokemon Mew EX SIR Paldean Fates 232/091 Extended Artwork Case", ["mew ex"], []))
ok("extended art case excluded",
   not m.matches_filters("Celebi V 245/264 Fusion Strike Extended Art Case Display", ["celebi v"], []))
ok("real card not excluded by art-case term",
   m.matches_filters("Mew ex 232/091 Paldean Fates SIR NM", ["mew ex"], []))
# session-added merch/proxy excludes (DEFAULT_EXCLUDE) — dropped everywhere
ok("fan art excluded",
   not m.matches_filters("Squirtle 007/018 McDonald's Fan Art Card", ["squirtle"], []))
ok("custom art excluded",
   not m.matches_filters("Squirtle 007/018 Custom Art Card", ["squirtle"], []))
ok("hand painted excluded",
   not m.matches_filters("Lugia 9/111 Hand Painted Neo Genesis", ["lugia"], []))
ok("acrylic card-case merch excluded",
   not m.matches_filters("Luffy OP05-119 Acrylic Card Case Display", ["op05-119"], []))
ok("playmat merch excluded",
   not m.matches_filters("Charizard 100/97 EX Dragon Playmat", ["charizard"], []))
# ...but a real card 'in a case' / a 'customs' mention must NOT be excluded (no adjacent merch phrase)
ok("card in hard case not excluded",
   m.matches_filters("Charizard 4/102 Base Set in hard case NM", ["charizard"], []))
ok("customs fee not excluded",
   m.matches_filters("Squirtle 007/018 McDonald's buyer pays customs fees", ["squirtle"], []))

print("== is_auction ==")
ok("auction with bids", m.is_auction({"bids": "5 bids", "format": None}))
ok("zero bids still auction", m.is_auction({"bids": "0 bids", "format": None}))
ok("BIN not auction", not m.is_auction({"bids": None, "format": "Buy It Now"}))

print("== region ==")
check("US", m.canon_region("United States"), "US")
check("CA", m.canon_region("Canada"), "CA")
check("other", m.canon_region("Japan"), "OTHER")
check("none", m.canon_region(None), None)
ok("US passes", m.passes_region("United States", {"US", "CA"}, False))
ok("Japan fails", not m.passes_region("Japan", {"US", "CA"}, False))
ok("unknown strict fails", not m.passes_region(None, {"US", "CA"}, False))
ok("unknown lenient passes", m.passes_region(None, {"US", "CA"}, True))

print("== parse_price / currency / price_ok / clean_title ==")
check("price simple", m.parse_price("$949.99")[1], 949.99)
check("price thousands", m.parse_price("$2,600.00")[1], 2600.0)
check("price range low", m.parse_price("$10.00 to $20.00")[1], 10.0)
check("currency plain USD", m.parse_price("$949.99")[2], "USD")
check("currency US $", m.parse_price("US $949.99")[2], "USD")
check("currency CAD C $", m.parse_price("C $80.00")[2], "CAD")
check("currency GBP", m.parse_price("£75.00")[2], "GBP")
check("currency EUR", m.parse_price("€90.00")[2], "EUR")
check("currency AUD", m.parse_price("AU $120.00")[2], "AUD")
check("currency JPY yen", m.detect_currency("¥893,534"), "JPY")
check("currency JPY code", m.detect_currency("JPY 749,136"), "JPY")
check("currency KRW won", m.detect_currency("₩120,000"), "KRW")
# other dollar-family currencies must NOT be swallowed by the bare-$ USD catch-all (audit fix)
check("currency HKD", m.detect_currency("HK $95.00"), "HKD")
check("currency SGD", m.detect_currency("S$ 80.00"), "SGD")
check("currency NZD", m.detect_currency("NZ $120.00"), "NZD")
check("currency TWD", m.detect_currency("NT$ 990"), "TWD")
check("currency MXN", m.detect_currency("MX$ 1,500.00"), "MXN")
check("currency BRL", m.detect_currency("R$ 50,00"), "BRL")
check("US $ still USD (not SGD)", m.detect_currency("US $95.00"), "USD")
check("bare $ still USD", m.detect_currency("$95.00"), "USD")
check("currency none", m.parse_price("90.00")[2], None)
ok("active search forces North-America-located items", "LH_PrefLoc=3" in m.build_search_url("www.ebay.com", "x"))
ok("sold search not US-forced", "LH_PrefLoc" not in m.build_search_url("www.ebay.com", "x", sold=True))
check("CAD number still parsed", m.parse_price("C $80.00")[1], 80.0)
ok("min floor", not m.price_ok(50.0, {"min_price": 100}))
ok("none passes", m.price_ok(None, {"min_price": 100}))
check("clean title", m.clean_title("Luffy ST26-005 Opens in a new window or tab"), "Luffy ST26-005")

print("== validate_config ==")
warns = m.validate_config({"watches": [
    {"name": "ok", "queries": ["x"], "require": ["op01-001"], "grades": ["psa10"]},
    {"name": "bad", "grades": ["psa11"], "allowed_regions": ["Mars"]},
]})
ok("flags missing queries", any("no 'queries'" in w for w in warns))
ok("flags match-all", any("match EVERY" in w for w in warns))
ok("flags bad grade", any("unknown grade" in w for w in warns))
ok("flags bad region", any("unrecognized region" in w for w in warns))
# non-numeric reference_override is surfaced up front (companion to the runtime guard; audit fix)
_row = m.validate_config({"watches": [{"name": "R", "queries": ["x"], "require": ["a"],
    "grades": ["ungraded"], "reference_override": {"ungraded": "$75"}}]})
ok("flags bad reference_override", any("reference_override" in w and "numeric" in w for w in _row))
# scan-aggressiveness guard (encodes the eBay rate-block lesson: bursts/volume block)
_aggro = m.validate_config({
    "poll_interval_seconds": 60, "priority_interval_seconds": 30,
    "scan_workers": 4, "min_request_interval_seconds": 0,
    "watches": [{"name": f"w{i}", "queries": ["a", "b", "c", "d"], "require": ["x"],
                 "grades": ["ungraded"], "price_alerts": [{"below": 1, "mention": "1"}]} for i in range(20)],
})
ok("flags high scan rate", any("req/min" in w for w in _aggro))
ok("flags request bursts", any("BURSTS" in w for w in _aggro))
_safe = m.validate_config({
    "poll_interval_seconds": 300, "priority_interval_seconds": 120,
    "scan_workers": 1, "max_queries_per_watch": 2, "min_request_interval_seconds": 2.0,
    "watches": [{"name": f"w{i}", "queries": ["a", "b"], "require": ["x"], "grades": ["ungraded"]} for i in range(32)],
})
ok("safe cadence -> no rate/burst warning", not any(("req/min" in w or "BURSTS" in w) for w in _safe))
_tight = m.validate_config({
    "poll_interval_seconds": 30, "priority_interval_seconds": 60,
    "scan_workers": 1, "max_queries_per_watch": 2, "min_request_interval_seconds": 2.0,
    "watches": [{"name": f"w{i}", "queries": ["a", "b"], "require": ["x"], "grades": ["ungraded"],
                 **({"price_alerts": [{"below": 1, "mention": "1"}]} if i < 6 else {})} for i in range(34)],
})
ok("back-to-back passes behind a 2s throttle -> no rate warning (the throttle caps it)",
   not any("req/min" in w for w in _tight))
_fast = m.validate_config({
    "poll_interval_seconds": 30, "priority_interval_seconds": 60,
    "scan_workers": 1, "max_queries_per_watch": 2, "min_request_interval_seconds": 1.0,
    "watches": [{"name": f"w{i}", "queries": ["a", "b"], "require": ["x"], "grades": ["ungraded"]} for i in range(34)],
})
ok("...but a 1s throttle with that cadence warns", any("req/min" in w for w in _fast))

print("== discord sender (author cap + transient-error retry) ==")
_cap = []
_real_post = m._post_webhook
m._post_webhook = lambda url, payload, **k: _cap.append(payload)
_L = {"item_id": "1", "title": "T", "url": "http://x", "price_str": "$1", "price_low": 1.0,
      "shipping": None, "condition": None, "location": None, "image": None}
m.send_discord("http://wh", "W" * 300, _L, "psa10")   # 300-char watch name
ok("author.name capped <=256", len(_cap[0]["embeds"][0]["author"]["name"]) <= 256)
m._post_webhook = _real_post
# _post_webhook retries transient 5xx / connection errors (not just 429), then succeeds
class _Resp:
    def __init__(s, code): s.status_code = code; s.headers = {}
    def json(s): return {}
    def raise_for_status(s):
        if s.status_code >= 400: raise Exception(f"HTTP {s.status_code}")
_saved_post, _saved_sleep = m.requests.post, m.time.sleep
m.time.sleep = lambda *a, **k: None
_seq = [_Resp(500), _Resp(503), _Resp(200)]; _n = {"i": 0}
def _fp(url, **k):
    r = _seq[_n["i"]]; _n["i"] += 1; return r
m.requests.post = _fp
m._post_webhook("http://wh", {"x": 1})
ok("webhook retries 5xx then succeeds", _n["i"] == 3)
_n2 = {"i": 0}
def _fp_conn(url, **k):
    _n2["i"] += 1
    if _n2["i"] == 1:
        raise m.requests.exceptions.ConnectionError("reset")
    return _Resp(200)
m.requests.post = _fp_conn
m._post_webhook("http://wh", {"x": 1})
ok("webhook retries a connection error", _n2["i"] == 2)
_n3 = {"i": 0}
m.requests.post = lambda url, **k: (_n3.__setitem__("i", _n3["i"] + 1), _Resp(500))[1]
try:
    m._post_webhook("http://wh", {"x": 1}); _persistent_raised = False
except Exception:
    _persistent_raised = True
ok("webhook still raises on persistent 5xx (fail-visible)", _persistent_raised and _n3["i"] == 4)
m.requests.post = lambda url, **k: _Resp(404)
try:
    m._post_webhook("http://wh", {"x": 1})
except Exception:
    pass
check("a 404 'Unknown Webhook' marks the webhook dead", m.WEBHOOK_DEAD["status"], 404)
m.WEBHOOK_DEAD["status"] = None
# 2026-11-07 review: a READ timeout means the POST went out and Discord usually posted it;
# re-sending made one listing many identical pings (4 per call, then again every pass).
_n4 = {"i": 0}
def _fp_slow(url, **k):
    _n4["i"] += 1
    raise m.requests.exceptions.ReadTimeout("read timed out")
m.requests.post = _fp_slow
try:
    m._post_webhook("http://wh", {"x": 1}); _rt_raised = False
except Exception:
    _rt_raised = True
ok("a read timeout is counted as delivered: one POST, no re-send, no error", _n4["i"] == 1 and not _rt_raised)
m.requests.post, m.time.sleep = _saved_post, _saved_sleep

# --------------------------------------------------------------------------
print("== scan_once: new-listing + dedup + price-drop (mocked) ==")

def L(item_id, price_str, price_low, title="Luffy OP05-119 Manga English", currency="USD"):
    return {"item_id": item_id, "title": title, "price_str": price_str, "price_low": price_low,
            "currency": currency,
            "url": f"https://www.ebay.com/itm/{item_id}", "image": None, "condition": None,
            "shipping": None, "bids": None, "format": None, "location": "United States"}

WATCH = {"name": "W", "require": ["op05-119"], "grades": ["ungraded"], "language": "english"}
CFG = {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
       "price_drop_pct": 5, "price_drop_min": 1, "watches": [WATCH]}

tmp = os.path.join(_TMPD, "ebay_test_monitor.db")
if os.path.exists(tmp):
    os.remove(tmp)
m.DB_PATH = tmp
conn = m.db_connect()
sends = []
m.send_discord = lambda url, name, lst, grade, event="new", old_price_str=None, drop_pct=None, \
    market_price=None, **kw: \
    sends.append((event, lst["item_id"], old_price_str, lst["price_str"], drop_pct))
health = []
m.send_simple_discord = lambda url, title, text, color, **k: health.append((title, text))

def run(fixtures, **kw):
    m.fetch_listings = lambda d, q, **k: list(fixtures)
    m.fetch_all = lambda d, w, **k: list(fixtures)
    sends.clear()
    m.scan_once(CFG, conn, **kw)
    return list(sends)

ok("seed silent", run([L("1", "$100.00", 100.0)]) == [])
ok("new listing alerts", run([L("1", "$100.00", 100.0), L("2", "$50.00", 50.0)]) == [("new", "2", None, "$50.00", None)])
ok("no duplicate", run([L("1", "$100.00", 100.0), L("2", "$50.00", 50.0)]) == [])
s = run([L("1", "$90.00", 90.0), L("2", "$50.00", 50.0)])
ok("price drop alert 10%", s == [("drop", "1", "$100.00", "$90.00", 10)])
ok("no re-drop when stable", run([L("1", "$90.00", 90.0), L("2", "$50.00", 50.0)]) == [])
ok("increase no alert", run([L("1", "$200.00", 200.0), L("2", "$50.00", 50.0)]) == [])
jp = L("7", "$10.00", 10.0); jp["location"] = "Japan"
res = run([jp, L("1", "$200.00", 200.0)])   # jp excluded (region); item 1 seen -> no alert
ok("japan listing excluded in scan", not any(r[1] == "7" for r in res))

# scan_once returns the number of alerts fired this pass (informational; CI persists
# seen.db after each loop segment, see .github/persist.sh).
def run_ret(fixtures, **kw):
    m.fetch_listings = lambda d, q, **k: list(fixtures)
    m.fetch_all = lambda d, w, **k: list(fixtures)
    sends.clear()
    r = m.scan_once(CFG, conn, **kw)
    return r, list(sends)
rc, s1 = run_ret([L("retnew", "$40.00", 40.0)])         # brand-new item -> 1 alert
ok("scan_once returns alert count", rc == len(s1) == 1)
rc2, s2 = run_ret([L("retnew", "$40.00", 40.0)])        # now seen -> 0 alerts
ok("returns 0 when nothing new", rc2 == 0 and s2 == [])

print("== health check + prune ==")
m.meta_set(conn, "health", "ok"); health.clear()
run([])                                   # 0 scraped across all watches -> down (scrape broken)
ok("health down on 0 scraped", any("scraped across" in txt for _, txt in health))
health.clear()
run([L("1", "$200.00", 200.0)])           # scraping + matching back -> recovered
ok("health recovered alerted", any("recover" in t.lower() for t, _ in health))
health.clear()
# 0 matched is debounced: a single quiet pass must NOT alert; only a sustained
# streak (default 3 scans) does — that's a real filter/layout break, not quiet inventory.
run([L("z", "$10.00", 10.0, "Unrelated Card XYZ")])
ok("single 0-matched pass does not alert", not any("0 matched" in txt for _, txt in health))
run([L("z", "$10.00", 10.0, "Unrelated Card XYZ")])
ok("second 0-matched pass still quiet", not any("0 matched" in txt for _, txt in health))
run([L("z", "$10.00", 10.0, "Unrelated Card XYZ")])   # 3rd consecutive -> down
ok("health down after sustained 0 matched", any("0 matched" in txt for _, txt in health))
health.clear()
run([L("1", "$200.00", 200.0)])                       # match returns -> streak resets, recovered
ok("recovered after match returns", any("recover" in t.lower() for t, _ in health))
# 2026-11-07 review: a 0-scraped DOWN, then a pass that scraped but matched NOTHING, announced
# "recovered" (its streak restarted at 1) and flapped back DOWN two passes later.
health.clear()
run([])                                               # 0 scraped -> down
run([L("z", "$10.00", 10.0, "Unrelated Card XYZ")])   # scraped, 0 matched
ok("a 0-matched pass after a 0-scraped DOWN is not a recovery", not any("recover" in t.lower() for t, _ in health)
   and m.meta_get(conn, "health") == "down")
run([L("1", "$200.00", 200.0)])
ok("...the next pass that matches is", any("recover" in t.lower() for t, _ in health))
# 2026-11-09: when eBay refuses every search, the notice says so (not "maybe a layout change"),
# and says it once (2026-12-23: six weeks of daily @mentions about the same block).
health.clear()
m.EBAY_BLOCK.update(fails=15, since=m.datetime.now(m.timezone.utc), next_probe=m.time.monotonic() + 900)
run([])
ok("a DOWN while eBay refuses every search names the block", any("refusing the monitor's searches" in txt
                                                                 for _, txt in health))
health.clear()
m.meta_set(conn, "health_notice_at", (m.datetime.now(m.timezone.utc) - m.timedelta(hours=25)).isoformat())
run([])
ok("...once: still on a day later, it isn't announced again", health == [])
m.EBAY_BLOCK.update(fails=0, since=None, next_probe=0.0)
# Any other DOWN is announced again a day after its last notice, but one recorded before the
# reminder timestamps existed isn't re-announced at once.
m.meta_set(conn, "health_notice_at", "")
run([])
ok("a DOWN without a notice timestamp (recorded by older code) is not re-announced at once", health == [])
m.meta_set(conn, "health_notice_at", (m.datetime.now(m.timezone.utc) - m.timedelta(hours=25)).isoformat())
run([])
ok("...but one still down a day after its last notice is announced again ('Still down since')",
   any("Still down since" in txt for _, txt in health))
# the live DOWN of 2026-11-09 was recorded by older code: no health_down_at to quote
health.clear()
conn.execute("DELETE FROM meta WHERE key='health_down_at'")
m.meta_set(conn, "health_notice_at", (m.datetime.now(m.timezone.utc) - m.timedelta(hours=25)).isoformat())
run([])
ok("...and one with no recorded start time still says it's still down",
   any(txt.startswith("Still down (for over a day).") for _, txt in health))
run([L("1", "$200.00", 200.0)])

stale = (m.datetime.now(m.timezone.utc) - m.timedelta(days=40)).date().isoformat()
conn.execute("INSERT OR REPLACE INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen) "
             "VALUES(?,?,?,?,?,?,?)", ("W", "999", "ungraded", "t", 10.0, "$10", stale))
conn.commit()
before = conn.execute("SELECT COUNT(*) FROM seen WHERE item_id='999'").fetchone()[0]
m.prune_seen(conn, 30)
after = conn.execute("SELECT COUNT(*) FROM seen WHERE item_id='999'").fetchone()[0]
ok("prune removes stale row", before == 1 and after == 0)
fresh = conn.execute("SELECT COUNT(*) FROM seen WHERE item_id='1'").fetchone()[0]
ok("prune keeps fresh row", fresh == 1)

print("== market price + below-market ==")
check("median", m._median([3, 1, 2]), 2)
check("median even", m._median([1, 2, 3, 4]), 2.5)
check("sold date parse", m._parse_sold_date("Sold Jul 19, 2026"), "2026-07-19")
# Year rollover: a yearless "Sold <far-future-month> <day>" must roll back a year
# rather than land in the future. Pick the month 6 months ahead of 'today'.
_future_mo = (m.datetime.now(m.timezone.utc).month % 12) + 6
_future_mo = _future_mo if _future_mo <= 12 else _future_mo - 12
_mon = ["jan","feb","mar","apr","may","jun","jul","aug","sep","oct","nov","dec"][_future_mo - 1]
_parsed_year = int(m._parse_sold_date(f"Sold {_mon.capitalize()} 15")[:4])
ok("yearless future month rolls back a year", _parsed_year <= m.datetime.now(m.timezone.utc).year)
check("median recent price (trimmed)",
      m.median_recent_price([("2026-07-01", 100.0, "ungraded"),
                             ("2026-07-02", 110.0, "ungraded"),
                             ("2026-07-03", 5.0, "ungraded"),   # junk low, trimmed
                             ("2026-07-04", 90.0, "ungraded")], "ungraded"), 100.0)
check("median recent price ignores other buckets",
      m.median_recent_price([("2026-07-01", 500.0, "psa10")], "ungraded"), None)

MKT = {"v": 100.0}
m.get_market_prices = lambda conn_, domain, watch, grades, **k: {"ungraded": MKT["v"]}
run([L("b2", "$98.00", 98.0)])            # market 100 -> 98 not below (needs <95); seeds below_alerted=0
MKT["v"] = 120.0                          # market rises -> 98 now below 120*0.95=114
# 2026-12-25: market prices move for a whole card at once, and nothing about the listing changed
ok("a reference that moves under an unchanged listing is no news",
   not any(r[0] == "below_market" for r in run([L("b2", "$98.00", 98.0)])))
MKT["v"] = 101.0                          # 98 not below (needs <95.95)...
s = run([L("b2", "$95.50", 95.5)])        # ...until its own price is cut (by 2.6%: too little for a "price drop" ping)
ok("below-market crossing pings", any(r[0] == "below_market" and r[1] == "b2" for r in s))
ok("below-market not repeated", not any(r[0] == "below_market" for r in run([L("b2", "$95.50", 95.5)])))
below_flag = conn.execute("SELECT below_alerted FROM seen WHERE item_id='b2'").fetchone()[0]
ok("below_alerted persisted", below_flag == 1)
# STICKY: the asking reference jitters (and is None on thin scans). Once alerted, an
# item must NOT re-fire below-market when the reference dips "not below" then returns.
MKT["v"] = 100.0                            # 98 no longer below (needs <95) -> would clear the flag
ok("no ping on jitter to not-below", not any(r[0] == "below_market" for r in run([L("b2", "$98.00", 98.0)])))
MKT["v"] = None                            # reference unavailable this scan (too few comps)
ok("no ping when reference missing", not any(r[0] == "below_market" for r in run([L("b2", "$98.00", 98.0)])))
MKT["v"] = 101.0                           # reference returns; the same small cut again
ok("no DUPLICATE below-market on re-cross", not any(r[0] == "below_market" for r in run([L("b2", "$95.50", 95.5)])))
ok("below_alerted stays sticky", conn.execute("SELECT below_alerted FROM seen WHERE item_id='b2'").fetchone()[0] == 1)
# A price DROP must not clear the sticky below flag either (even if the post-drop price
# isn't below a jittery/low reference this pass) -- otherwise a later below re-fires.
MKT["v"] = 94.0                             # $90 is NOT below 94 (needs < 89.3), so 'below' is False
sdrop = run([L("b2", "$90.00", 90.0)])     # 98 -> 90 drop fires
ok("price drop fires on b2", any(r[0] == "drop" and r[1] == "b2" for r in sdrop))
ok("drop keeps sticky below flag", conn.execute("SELECT below_alerted FROM seen WHERE item_id='b2'").fetchone()[0] == 1)
MKT["v"] = 100.0

# A CAD-priced listing must NOT be compared against the USD market median (that
# manufactured fake deals). It still alerts as new, but never below-market.
MKT["v"] = 100.0
cad = L("cad1", "C $60.00", 60.0, currency="CAD")   # 60 < 95 in raw number, but CAD
scad = run([cad])                                    # first pass: watch W already seeded -> new alert
ok("CAD listing alerts as new", any(r[1] == "cad1" for r in scad))
cad_below = conn.execute("SELECT below_alerted FROM seen WHERE item_id='cad1'").fetchone()[0]
ok("CAD not flagged below USD market", cad_below == 0)

print("== reference_override pins the below-market reference ==")
# Pin ungraded ref to 75: below-market fires only in [75*floor, 75*(1-below_pct)) = [37.5, 67.5).
OW = {"name": "OV", "require": ["op05-119"], "grades": ["ungraded"], "language": "english",
      "reference_override": {"ungraded": 75}}
OCFG = {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com", "watches": [OW]}
m.get_market_prices = lambda conn_, d, w, g, **k: {"ungraded": None}    # no sold; override drives it
conn.execute("INSERT OR IGNORE INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen) "
             "VALUES('OV','ovseed','ungraded','t',999,'$999','2026-07-01')"); conn.commit()
m.fetch_all = lambda d, w, **k: [L("ovhi", "$70.00", 70.0), L("ovlo", "$60.00", 60.0)]
sends.clear(); m.scan_once(OCFG, conn)
ok("override: $60 flagged below pinned $75 ref",
   conn.execute("SELECT below_alerted FROM seen WHERE item_id='ovlo'").fetchone()[0] == 1)
ok("override: $70 NOT below (>= $67.50)",
   conn.execute("SELECT below_alerted FROM seen WHERE item_id='ovhi'").fetchone()[0] == 0)

print("== per-grade market (graded slab priced against its own bucket) ==")
# A PSA 10 listing is flagged below-market only against the PSA 10 sold median,
# and is unaffected by the ungraded median.
GWATCH = {"name": "G", "require": ["op05-119"], "grades": ["ungraded", "psa10"], "language": "english"}
GCFG = {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
        "price_drop_pct": 5, "price_drop_min": 1, "watches": [GWATCH]}
m.get_market_prices = lambda conn_, domain, watch, grades, **k: {"ungraded": 100.0, "psa10": 1000.0}
# Pre-seed watch G so it isn't in silent first-run mode -> new listings alert.
conn.execute("INSERT OR IGNORE INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen) "
             "VALUES('G','seed0','psa10','t',999,'$999','2026-07-01')")
conn.commit()
def grun(fixtures):
    m.fetch_all = lambda d, w, **k: list(fixtures)
    sends.clear(); m.scan_once(GCFG, conn, **{}); return list(sends)
psa = L("g1", "$800.00", 800.0, "PSA 10 Luffy OP05-119 Manga English")     # 800 < 1000*0.95 -> below
raw = L("g2", "$800.00", 800.0, "Luffy OP05-119 Manga English")           # 800 > 100 ungraded -> not below
s = grun([psa, raw])
ok("psa10 slab alerts as new", any(r[0] == "new" and r[1] == "g1" for r in s))
ok("raw alerts as new", any(r[0] == "new" and r[1] == "g2" for r in s))
g1_below = conn.execute("SELECT below_alerted FROM seen WHERE item_id='g1'").fetchone()[0]
g2_below = conn.execute("SELECT below_alerted FROM seen WHERE item_id='g2'").fetchone()[0]
ok("psa10 slab below its own bucket", g1_below == 1)      # priced vs psa10 median (1000)
ok("raw not below (own bucket 100)", g2_below == 0)       # NOT dragged below by psa10 median

print("== market-prices cache (None not cached, real cached, shared fetch) ==")
import importlib
importlib.reload(m)          # restore real market functions (monkeypatched above)
fetch_calls = {"n": 0}
def _fake_sold(domain, watch):
    fetch_calls["n"] += 1
    if fetch_calls["n"] == 1:
        return []                                    # too few comps -> None everywhere
    return [(f"2026-07-{i:02d}", 42.0, "ungraded") for i in range(1, 6)]
m.fetch_sold_sales = _fake_sold
m.meta_set(conn, "market_circuit", '{"fails": 0, "until": null}')
mw = {"name": "MKTcache", "require": ["op05-119"], "grades": ["ungraded"]}
r1 = m.get_market_prices(conn, "www.ebay.com", mw, ["ungraded"])   # no comps -> None
ok("unpriceable bucket returns None", r1["ungraded"] is None)
_cached = m.meta_get(conn, "market:MKTcache:ungraded")
ok("None is negative-cached", _cached is not None and json.loads(_cached)["price"] is None)
r2 = m.get_market_prices(conn, "www.ebay.com", mw, ["ungraded"])   # inside negative TTL
ok("negative cache avoids refetch every scan", fetch_calls["n"] == 1 and r2["ungraded"] is None)
# Expire the negative entry -> it retries and now finds real comps.
_old = (m.datetime.now(m.timezone.utc) - m.timedelta(hours=m.MARKET_NONE_CACHE_HOURS + 1)).isoformat()
m.meta_set(conn, "market:MKTcache:ungraded", json.dumps({"price": None, "ts": _old}))
r3 = m.get_market_prices(conn, "www.ebay.com", mw, ["ungraded"])
ok("negative cache expires and recomputes", r3["ungraded"] == 42.0 and fetch_calls["n"] == 2)
r4 = m.get_market_prices(conn, "www.ebay.com", mw, ["ungraded"])   # served from cache
ok("real market served from cache", r4["ungraded"] == 42.0 and fetch_calls["n"] == 2)
ok("other_graded never priced",
   m.get_market_prices(conn, "www.ebay.com", mw, ["other_graded"]) == {})

print("== one-time below-flag baseline (no alert storm on first reference) ==")
# Simulate the real deploy: existing rows stored with below_alerted=0 while no
# reference existed. The first scan that HAS a reference must baseline silently.
_real_gmp, _real_send = m.get_market_prices, m.send_discord   # restored after this block
m.send_discord = lambda url, name, lst, grade, event="new", old_price_str=None, \
    drop_pct=None, market_price=None, **kw: \
    sends.append((event, lst["item_id"], old_price_str, lst["price_str"], drop_pct))
m.meta_set(conn, "ask_baseline_done", "")
conn.execute("DELETE FROM seen WHERE watch='BL'")
for i, p in enumerate([50.0, 55.0, 60.0]):
    conn.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,below_alerted) "
                 "VALUES('BL',?,'ungraded','t',?,?, '2026-07-01',0)", (f"bl{i}", p, f"${p}"))
conn.commit()
BLW = {"name": "BL", "require": ["op05-119"], "grades": ["ungraded"], "language": "english"}
BLCFG = {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
         "watches": [BLW]}
m.get_market_prices = lambda conn_, domain, watch, grades, **k: {"ungraded": 100.0}
blf = [L(f"bl{i}", f"${p}", p) for i, p in enumerate([50.0, 55.0, 60.0])]
m.fetch_all = lambda d, w, **k: list(blf)
sends.clear(); m.scan_once(BLCFG, conn)
ok("no below-market storm on first reference",
   not any(r[0] == "below_market" for r in sends))
flags = [r[0] for r in conn.execute("SELECT below_alerted FROM seen WHERE watch='BL'")]
ok("below flags baselined instead", all(f == 1 for f in flags))
ok("baseline marked done", m.meta_get(conn, "ask_baseline_done") == m.ASK_BASELINE_VERSION)
# A genuine later crossing still alerts (from $96 to $94: a cut too small to register as a price DROP,
# which would short-circuit the below check).
conn.execute("UPDATE seen SET below_alerted=0, price=96 WHERE watch='BL' AND item_id='bl0'")
conn.commit()
blf[0] = L("bl0", "$94.00", 94.0)
sends.clear(); m.scan_once(BLCFG, conn)
ok("real crossing still alerts after baseline",
   any(r[0] == "below_market" and r[1] == "bl0" for r in sends))
m.get_market_prices, m.send_discord = _real_gmp, _real_send   # don't leak into later tests

print("== active-asking reference (fallback when sold data is gated) ==")
check("percentile p25", m._percentile([10, 20, 30, 40, 50], 25), 20.0)
check("percentile p50", m._percentile([10, 20, 30, 40, 50], 50), 30.0)
check("percentile single", m._percentile([7], 25), 7)
check("percentile empty", m._percentile([], 25), None)

AW = {"name": "AR", "require": ["op05-119"], "grades": ["ungraded"], "language": "english"}
def AL(i, price, title="Luffy OP05-119 Manga English", **kw):
    d = L(str(i), f"${price}", float(price), title)
    d.update(kw)
    return d
# 8 raw asks: 100..170 -> p25 = 117.5 (interpolated)
asks = [AL(i, p) for i, p in enumerate([100, 110, 120, 130, 140, 150, 160, 170])]
ref = m.active_asking_reference(asks, AW, {"ungraded"})
check("asking p25 reference", ref.get("ungraded"), 117.5)
ok("too few asks -> no reference",
   m.active_asking_reference(asks[:4], AW, {"ungraded"}) == {})
# auctions must not drag the reference down
withauc = asks + [AL(99, 5, bids="3 bids")]
check("auctions excluded from reference",
      m.active_asking_reference(withauc, AW, {"ungraded"}).get("ungraded"), 117.5)
# non-USD must not pollute a USD reference
withcad = asks + [AL(98, 5, currency="CAD")]
check("non-USD excluded from reference",
      m.active_asking_reference(withcad, AW, {"ungraded"}).get("ungraded"), 117.5)
# graded listings land in their own bucket, not the raw one
mixed = asks + [AL(200 + i, p, "PSA 10 Luffy OP05-119 Manga English")
                for i, p in enumerate([500, 520, 540, 560, 580, 600, 620, 640])]
mref = m.active_asking_reference(mixed, AW, {"ungraded", "psa10"})
ok("per-grade asking buckets stay separate",
   mref.get("ungraded") == 117.5 and mref.get("psa10") == 535.0)
# A card number covering both a cheap base printing and an expensive SP: without a
# price window the p25 lands in the junk cluster; min_price isolates the real card.
bimodal = [AL(300 + i, p) for i, p in enumerate([3, 4, 5, 6, 7, 8, 9, 10])] + \
          [AL(400 + i, p) for i, p in enumerate([300, 320, 340, 360, 380, 400, 420, 440])]
check("bimodal without window picks junk cluster",
      m.active_asking_reference(bimodal, AW, {"ungraded"}).get("ungraded"), 6.75)
AW_MIN = dict(AW, min_price=100)
check("min_price isolates the real comparables",
      m.active_asking_reference(bimodal, AW_MIN, {"ungraded"}).get("ungraded"), 335.0)

print("== market circuit breaker (sold data blocked) ==")
# eBay requires sign-in for sold listings, so the fetch returns []. Retrying that
# every scan risks getting the whole session challenged, which would break the
# active-listing scrape. After N failed rounds the breaker parks sold lookups.
m.meta_set(conn, "market_circuit", '{"fails": 0, "until": null}')
blocked = {"n": 0}
def _blocked_sold(domain, watch):
    blocked["n"] += 1
    return []                                   # challenge/sign-in page -> no sales
m.fetch_sold_sales = _blocked_sold
cw = {"name": "CB", "require": ["x"], "grades": ["ungraded"]}
for i in range(m.MARKET_FAIL_THRESHOLD):
    m.meta_set(conn, f"market:CB:ungraded", "")   # force a cache miss each round
    m.get_market_prices(conn, "www.ebay.com", cw, ["ungraded"])
ok("breaker attempted up to threshold", blocked["n"] == m.MARKET_FAIL_THRESHOLD)
is_open, _st = m._market_circuit_open(conn, m.datetime.now(m.timezone.utc))
ok("breaker opens after threshold", is_open)
before_n = blocked["n"]
m.meta_set(conn, f"market:CB:ungraded", "")       # cache miss, but breaker is open
res = m.get_market_prices(conn, "www.ebay.com", cw, ["ungraded"])
ok("open breaker skips the network entirely", blocked["n"] == before_n)
ok("open breaker reports no market price", res["ungraded"] is None)

# When the cooldown LAPSES the fail counter must reset — else the next single failure
# re-trips the breaker (the N-consecutive guard would only work once). (audit fix)
_past = (m.datetime.now(m.timezone.utc) - m.timedelta(hours=1)).isoformat()
m.meta_set(conn, "market_circuit", '{"fails": %d, "until": "%s"}' % (m.MARKET_FAIL_THRESHOLD, _past))
_lapsed_open, _lapsed_st = m._market_circuit_open(conn, m.datetime.now(m.timezone.utc))
ok("lapsed cooldown -> not open", not _lapsed_open)
ok("lapsed cooldown -> fails reset to 0", int(_lapsed_st.get("fails", 0)) == 0)
m._market_record_result(conn, _lapsed_st, False, m.datetime.now(m.timezone.utc))
_reopen, _ = m._market_circuit_open(conn, m.datetime.now(m.timezone.utc))
ok("single failure after lapse does NOT immediately re-open", not _reopen)

# A successful round resets the breaker.
m.meta_set(conn, "market_circuit", '{"fails": 0, "until": null}')
m.fetch_sold_sales = lambda d, w: [(f"2026-07-{i:02d}", 42.0, "ungraded") for i in range(1, 6)]
m.meta_set(conn, f"market:CB:ungraded", "")
m.get_market_prices(conn, "www.ebay.com", cw, ["ungraded"])
still_open, st2 = m._market_circuit_open(conn, m.datetime.now(m.timezone.utc))
ok("success resets breaker", (not still_open) and int(st2.get("fails", 0)) == 0)

# Negative results are cached briefly (not refetched every scan).
m.fetch_sold_sales = _blocked_sold
m.meta_set(conn, "market_circuit", '{"fails": 0, "until": null}')
m.meta_set(conn, f"market:CB:ungraded", "")
m.get_market_prices(conn, "www.ebay.com", cw, ["ungraded"])
n_after_first = blocked["n"]
m.get_market_prices(conn, "www.ebay.com", cw, ["ungraded"])   # within negative TTL
ok("None result negative-cached (no immediate refetch)", blocked["n"] == n_after_first)

print("== log rotation ==")
import tempfile as _tf
_logdir = _tf.mkdtemp()
m.LOG_PATH = os.path.join(_logdir, "monitor.log")
m.LOG_MAX_BYTES = 100
with open(m.LOG_PATH, "w", encoding="utf-8") as _f:
    _f.write("x" * 250)                                    # over the cap
m._rotate_log_if_large()
ok("large log rotated to .1", os.path.exists(m.LOG_PATH + ".1")
   and not os.path.exists(m.LOG_PATH))
with open(m.LOG_PATH, "w", encoding="utf-8") as _f:
    _f.write("small")                                      # under the cap
m._rotate_log_if_large()
ok("small log not rotated", os.path.exists(m.LOG_PATH))

print("== fetch_all_watches (parallel fetch: mapping + error isolation) ==")
_saved_fetch_all = m.fetch_all
_wl = [{"name": f"W{i}", "queries": ["q"]} for i in range(6)]
m.fetch_all = lambda d, w, **k: [{"item_id": w["name"] + "-1"}]
_res = m.fetch_all_watches("www.ebay.com", _wl, workers=4)
ok("all watches fetched", len(_res) == 6)
ok("per-watch mapping preserved", all(_res[i][0]["item_id"] == f"W{i}-1" for i in range(6)))
ok("workers=1 fallback", len(m.fetch_all_watches("www.ebay.com", _wl, workers=1)) == 6)
ok("empty watches -> empty", m.fetch_all_watches("www.ebay.com", [], workers=4) == {})
def _flaky(d, w, **k):
    if w["name"] == "W2":
        raise RuntimeError("boom")
    return [{"item_id": w["name"]}]
m.fetch_all = _flaky
_r = m.fetch_all_watches("www.ebay.com", _wl, workers=4)
ok("failed watch isolated to []", _r[2] == [] and _r[0] and _r[1])
m.fetch_all = _saved_fetch_all

print("== build_search_url (worldwide vs US-only + CJK query) ==")
_u_us = m.build_search_url("www.ebay.com", "espeon 196")
ok("US/CA search forces LH_PrefLoc=3 (North America)", "LH_PrefLoc=3" in _u_us)
_u_ww = m.build_search_url("www.ebay.com", "espeon 196", worldwide=True)
ok("worldwide search omits LH_PrefLoc", "LH_PrefLoc" not in _u_ww)
_u_cjk = m.build_search_url("www.ebay.com", "宝可梦 月亮伊布 cbb2c-06 15/15", worldwide=True)
ok("CJK query URL-encodes without error", _u_cjk.startswith("https://www.ebay.com/sch/") and "%" in _u_cjk)
# fetch_all passes worldwide=True iff the watch sets all_regions
_seen_ww = {}
def _cap_fl(d, q, sold=False, worldwide=False, **k):
    _seen_ww["v"] = worldwide
    return []
_saved_fl = m.fetch_listings
m.fetch_listings = _cap_fl
_REAL_FETCH_ALL("www.ebay.com", {"name": "w", "queries": ["q"], "all_regions": True})
ok("all_regions watch -> worldwide fetch", _seen_ww.get("v") is True)
_seen_ww.clear()
_REAL_FETCH_ALL("www.ebay.com", {"name": "w", "queries": ["q"]})
ok("normal watch -> US-only fetch", _seen_ww.get("v") is False)
m.fetch_listings = _saved_fl

print("== max_queries cap (rate-limit safety) ==")
_qcalls = []
def _cap_q(d, q, sold=False, worldwide=False, **k):
    _qcalls.append(q)
    return []
_saved_fl3 = m.fetch_listings
m.fetch_listings = _cap_q
_REAL_FETCH_ALL("www.ebay.com", {"name": "w", "queries": ["a", "b", "c", "d"]}, max_queries=2)
ok("max_queries caps to 2", len(_qcalls) == 2)
_qcalls.clear()
_REAL_FETCH_ALL("www.ebay.com", {"name": "w", "queries": ["a", "b", "c", "d"]})
ok("no cap -> all 4 queries", len(_qcalls) == 4)
m.fetch_listings = _saved_fl3

print("== request throttle (anti-burst spacing) ==")
import time as _time
_saved_mri = m._MIN_REQUEST_INTERVAL
m._MIN_REQUEST_INTERVAL = 0.2
m._LAST_REQUEST_AT[0] = 0.0
m._throttle_request()          # first call primes the clock (no wait)
_t0 = _time.time()
m._throttle_request()          # second must wait ~one interval
ok("throttle enforces >= interval between requests", (_time.time() - _t0) >= 0.18)
m._MIN_REQUEST_INTERVAL = _saved_mri
m._LAST_REQUEST_AT[0] = 0.0

print("== price_alerts (@mention on an absolute price target) ==")
# --- pure helpers ---
_par = m.parse_price_alerts({"price_alerts": [
    {"grade": "PSA 10", "below": "2700", "mention": 209187722575872000},
    {"below": 50},                 # any-grade, mention omitted
    {"grade": "psa10"},            # no 'below' -> dropped
    "junk",                        # not a dict -> dropped
]})
ok("parse: valid rules kept", len(_par) == 2)
ok("parse: grade normalized", _par[0]["grade"] == "psa10")
ok("parse: below -> float", _par[0]["below"] == 2700.0)
ok("parse: mention -> str", _par[0]["mention"] == "209187722575872000")
ok("parse: any-grade/no-mention", _par[1]["grade"] is None and _par[1]["mention"] is None)
ok("hit: psa10 below fires", m.price_alert_hit(_par, "psa10", 2650.0)["mention"] == "209187722575872000")
ok("hit: at threshold no", m.price_alert_hit(_par, "psa10", 2700.0) is None)
ok("hit: wrong grade no", m.price_alert_hit(_par, "bgs10", 100.0) is None)     # 100<2700 but rule is psa10; any-rule is <50
ok("hit: any-grade fires", m.price_alert_hit(_par, "bgs10", 40.0)["grade"] is None)
ok("hit: price None no", m.price_alert_hit(_par, "psa10", None) is None)
# "PSA 10 at $500 or below" (2026-11-07): at_or_below is inclusive, below stays strict
_pai = m.parse_price_alerts({"price_alerts": [{"grade": "psa10", "at_or_below": "500", "mention": "1"}]})
ok("parse: at_or_below -> inclusive rule at 500", _pai == [{"grade": "psa10", "below": 500.0, "mention": "1",
                                                             "inclusive": True}])
ok("parse: a 'below' rule is not inclusive", _par[0]["inclusive"] is False)
ok("hit: at_or_below fires AT the price", m.price_alert_hit(_pai, "psa10", 500.0) is not None)
ok("hit: ...and under it, not a cent over", m.price_alert_hit(_pai, "psa10", 499.99) is not None
   and m.price_alert_hit(_pai, "psa10", 500.01) is None)
_vi = m.validate_config({"watches": [{"name": "X", "queries": ["q"], "require": ["a"], "grades": ["psa10"],
                                      "min_price": 500, "price_alerts": [
                                          {"grade": "psa10", "at_or_below": 500, "mention": "1"}]}]})
check("validate: at_or_below is a valid threshold (and at == min_price can fire)", _vi, [])
_vi2 = m.validate_config({"watches": [{"name": "X", "queries": ["q"], "require": ["a"], "grades": ["psa10"],
                                       "price_alerts": [{"grade": "psa10", "at_or_below": "x", "below": 5,
                                                         "mention": "1"}]}]})
ok("validate: both keys / bad at_or_below are warned", any("both" in w for w in _vi2)
   and any("invalid numeric" in w for w in _vi2))
_tgt_msgs = []
_sv_pw = m._post_webhook
m._post_webhook = lambda url, payload, attempts=4: (_tgt_msgs.append(payload), True)[1]
m.send_discord("https://discord.com/api/webhooks/1/x", "Tyranitar V 155/163",
               {"title": "Tyranitar V 155/163 PSA 10", "price_str": "$500.00", "price_low": 500.0,
                "url": "https://www.ebay.com/itm/1", "item_id": "1"}, "psa10",
               event="new", mention="1", alert_threshold=500.0)
m._post_webhook = _sv_pw
_tj = json.dumps(_tgt_msgs, ensure_ascii=False)
ok("discord: a listing AT an at_or_below target reads 'at your $500.00 target' (not '$0 under')",
   "at your $500.00 target" in _tj and "$0 (" not in _tj)

# --- validate_config warnings ---
_vw = m.validate_config({"watches": [{"name": "X", "queries": ["q"], "require": ["a"],
    "grades": ["psa10"], "price_alerts": [
        {"grade": "psa10", "below": 2700, "mention": "1"},   # ok
        {"grade": "bgs9.5", "below": 10, "mention": "1"},    # grade not in this watch's grades
        {"below": "notnum", "mention": "1"},                 # bad 'below'
        {"grade": "psa10", "below": 5}]}]})                  # missing mention
ok("validate: grade-not-in-watch", any("never fire" in w for w in _vw))
ok("validate: bad below", any("invalid numeric" in w for w in _vw))
ok("validate: missing mention", any("without an @ping" in w for w in _vw))

# --- scan_once integration ---
_MENT = "209187722575872000"
_paw = {"name": "PA", "require": ["232/091"], "grades": ["ungraded", "psa10"], "language": "any",
        "allow_unknown_region": True,
        "price_alerts": [{"grade": "psa10", "below": 2700, "mention": _MENT}]}
_PACFG = {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
          "allow_unknown_region": True, "watches": [_paw]}
_padb = os.path.join(_TMPD, "ebay_test_pa.db")
if os.path.exists(_padb):
    os.remove(_padb)
m.DB_PATH = _padb
paconn = m.db_connect()
m.meta_set(paconn, "ask_baseline_done", m.ASK_BASELINE_VERSION)
m.meta_set(paconn, "pa_baseline_done", "1")
_sv_gmp, _sv_aar, _sv_send = m.get_market_prices, m.active_asking_reference, m.send_discord
m.get_market_prices = lambda *a, **k: {}
m.active_asking_reference = lambda *a, **k: {}
_sa = []
m.send_discord = lambda url, name, lst, grade, event="new", old_price_str=None, drop_pct=None, \
    market_price=None, market_kind="sold", is_deal=None, mention=None, alert_threshold=None: \
    _sa.append({"event": event, "id": lst["item_id"], "mention": mention})

def _PL(item_id, price_low, grade_prefix="PSA 10 ", currency="USD"):
    return {"item_id": item_id, "title": f"{grade_prefix}Pokemon Mew ex 232/091 Paldean Fates SIR",
            "price_str": f"${price_low:,.2f}", "price_low": price_low, "currency": currency,
            "url": f"https://www.ebay.com/itm/{item_id}", "image": None, "condition": None,
            "shipping": None, "bids": None, "format": None, "location": "United States"}

def _parun(fixtures):
    m.fetch_all = lambda d, w, **k: list(fixtures)
    _sa.clear(); m.scan_once(_PACFG, paconn); return list(_sa)

def _seed_pa(item_id, price, grade="psa10", pa=0):
    paconn.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,"
                   "below_alerted,price_alerted) VALUES('PA',?,?,?,?,?,?,0,?)",
                   (item_id, grade, "2026-01-01T00:00:00", price, f"${price}", "2026-01-01", pa))
    paconn.commit()

_seed_pa("decoy", 9999)                       # so the watch isn't on its silent first run
ok("pa: new below-target pings once", [x for x in _parun([_PL("n1", 2650)]) if x["id"] == "n1"]
   == [{"event": "new", "id": "n1", "mention": _MENT}])
ok("pa: no re-ping while below", _parun([_PL("n1", 2650)]) == [])
ok("pa: above-target new no ping",
   [x for x in _parun([_PL("hi", 3200)]) if x["id"] == "hi"][0]["mention"] is None)

_seed_pa("x1", 2800)                          # existing, above target
_xr = [x for x in _parun([_PL("x1", 2650)]) if x["id"] == "x1"]   # drops below (also a >5% drop)
ok("pa: crossing is ONE message", len(_xr) == 1)
ok("pa: crossing is price_alert (drop folded)", _xr and _xr[0]["event"] == "price_alert")
ok("pa: crossing pings", _xr and _xr[0]["mention"] == _MENT)
ok("pa: crossing baselines stored price",
   paconn.execute("SELECT price FROM seen WHERE item_id='x1'").fetchone()[0] == 2650)
ok("pa: no re-ping stays below", [x for x in _parun([_PL("x1", 2640)]) if x["id"] == "x1"] == [])
_parun([_PL("x1", 2750)])                     # 1.9% above target: inside the 3% band -> still armed off
ok("pa: a rise within 3% of the target doesn't re-arm (exchange-rate drift can't re-fire)",
   paconn.execute("SELECT price_alerted FROM seen WHERE item_id='x1'").fetchone()[0] == 1)
_parun([_PL("x1", 2800)])                     # 3.7% above target -> re-arm
ok("pa: re-armed on rise",
   paconn.execute("SELECT price_alerted FROM seen WHERE item_id='x1'").fetchone()[0] == 0)
ok("pa: re-pings second crossing",
   [x for x in _parun([_PL("x1", 2650)]) if x["id"] == "x1"][0]["mention"] == _MENT)
ok("pa: non-USD below no ping",
   [x for x in _parun([_PL("gbp", 2000, currency="GBP")]) if x["id"] == "gbp"][0]["mention"] is None)
ok("pa: wrong grade no ping",
   [x for x in _parun([_PL("ung", 50, grade_prefix="")]) if x["id"] == "ung"][0]["mention"] is None)

# baseline suppresses the first-scan flood but records flags
_padb2 = os.path.join(_TMPD, "ebay_test_pa2.db")
if os.path.exists(_padb2):
    os.remove(_padb2)
m.DB_PATH = _padb2
paconn2 = m.db_connect()
m.meta_set(paconn2, "ask_baseline_done", m.ASK_BASELINE_VERSION)   # pa_baseline_done deliberately unset
paconn2.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,"
                "below_alerted,price_alerted) VALUES('PA','b1','psa10','2026-01-01T00:00:00',"
                "2600,'$2600','2026-01-01',0,0)")
paconn2.commit()
m.fetch_all = lambda d, w, **k: [_PL("b1", 2600)]
_sa.clear(); m.scan_once(_PACFG, paconn2)
ok("pa: baseline suppresses first-scan @mention", _sa == [])
ok("pa: baseline records the flag",
   paconn2.execute("SELECT price_alerted FROM seen WHERE item_id='b1'").fetchone()[0] == 1)
ok("pa: baseline marks done", m.meta_get(paconn2, "pa_baseline_done") == "1")

# all_regions bypasses the US/CA region gate (for import-only foreign cards)
def _mk_arcfg(allregions):
    w = {"name": "ARw", "require": ["232/091"], "grades": ["ungraded", "psa10"], "language": "any"}
    if allregions:
        w["all_regions"] = True
    return {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com", "watches": [w]}
_ardb = os.path.join(_TMPD, "ebay_test_ar.db")
def _ar_run(cfg, fixtures):
    if os.path.exists(_ardb):
        os.remove(_ardb)
    m.DB_PATH = _ardb
    c = m.db_connect()
    c.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,"
              "below_alerted,price_alerted) VALUES('ARw','dec','psa10','2026-01-01T00:00:00',"
              "999,'$999','2026-01-01',0,0)")   # decoy so the watch isn't on its silent first run
    c.commit()
    m.fetch_all = lambda d, w, **k: list(fixtures)
    _sa.clear(); m.scan_once(cfg, c); c.close(); return list(_sa)
_jp = _PL("jp1", 3000); _jp["location"] = "Japan"
ok("all_regions off -> Japan filtered", _ar_run(_mk_arcfg(False), [_jp]) == [])
_jp2 = _PL("jp1", 3000); _jp2["location"] = "Japan"
ok("all_regions on -> Japan alerts",
   [x for x in _ar_run(_mk_arcfg(True), [_jp2]) if x["id"] == "jp1"] != [])

# cgc10 grade + one-time silent baseline (seed pre-existing CGC 10 without alerting)
_cdb = os.path.join(_TMPD, "ebay_test_cgc.db")
if os.path.exists(_cdb):
    os.remove(_cdb)
m.DB_PATH = _cdb
cconn = m.db_connect()
m.meta_set(cconn, "ask_baseline_done", m.ASK_BASELINE_VERSION)     # isolate the cgc10 baseline under test
_ccfg = {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
         "watches": [{"name": "CG", "require": ["232/091"], "language": "any",
                      "grades": ["ungraded", "psa10", "cgc10"], "allow_unknown_region": True}]}
def _cg(item_id, title):
    return {"item_id": item_id, "title": title, "price_str": "$500.00", "price_low": 500.0,
            "currency": "USD", "url": f"https://ebay.com/itm/{item_id}", "image": None,
            "condition": None, "shipping": None, "bids": None, "format": None, "location": "USA"}
def _cg_run(fixtures):
    m.fetch_all = lambda d, w, **k: list(fixtures)
    _sa.clear(); m.scan_once(_ccfg, cconn); return list(_sa)
cconn.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,"
              "below_alerted,price_alerted) VALUES('CG','dec','psa10','2026-01-01T00:00:00',9,'$9','2026-01-01',0,0)")
cconn.commit()   # decoy so the watch is past its silent first-run seed
# scan 1 (baseline active): pre-existing CGC 10 is seeded silently; psa10 still alerts
_r1 = _cg_run([_cg("c1", "Mew ex 232/091 CGC 10 Gem Mint"), _cg("p1", "Mew ex 232/091 PSA 10")])
ok("cgc10 baseline: pre-existing CGC 10 not alerted", [x for x in _r1 if x["id"] == "c1"] == [])
ok("cgc10 baseline: psa10 still alerts (cgc10-only baseline)", any(x["id"] == "p1" for x in _r1))
ok("cgc10 baseline: seeded as cgc10",
   cconn.execute("SELECT grade FROM seen WHERE item_id='c1'").fetchone()[0] == "cgc10")
ok("cgc10 baseline: flag set", m.meta_get(cconn, "cgc10_baseline_done") == "1")
# scan 2 (baseline done): a genuinely new CGC 10 listing now alerts
_r2 = _cg_run([_cg("c1", "Mew ex 232/091 CGC 10 Gem Mint"), _cg("c2", "Mew ex 232/091 CGC 10 Pristine")])
ok("cgc10 post-baseline: new CGC 10 alerts", any(x["id"] == "c2" for x in _r2))
ok("cgc10 post-baseline: baselined CGC 10 not re-alerted", [x for x in _r2 if x["id"] == "c1"] == [])

# sealed_product: reject dash-code singles, keep the sealed box, don't false-reject ship dates
_sdb = os.path.join(_TMPD, "ebay_test_sealed.db")
if os.path.exists(_sdb):
    os.remove(_sdb)
m.DB_PATH = _sdb
sconn = m.db_connect()
m.meta_set(sconn, "ask_baseline_done", m.ASK_BASELINE_VERSION); m.meta_set(sconn, "cgc10_baseline_done", "1")
_scfg = {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
         "watches": [{"name": "SEAL", "require": ["one piece", "3rd anniv", "set"], "exclude": ["campaign"],
                      "sealed_product": True, "grades": ["ungraded"], "language": "english", "min_price": 500}]}
def _sl(item_id, title, price):
    return {"item_id": item_id, "title": title, "price_str": f"${price}", "price_low": float(price),
            "currency": "USD", "url": f"https://ebay.com/itm/{item_id}", "image": None, "condition": None,
            "shipping": None, "bids": None, "format": None, "location": "USA"}
sconn.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,below_alerted,"
              "price_alerted) VALUES('SEAL','dec','ungraded','2026-01-01T00:00:00',9,'$9','2026-01-01',0,0)")
sconn.commit()   # decoy so the watch is past its silent first run
m.fetch_all = lambda d, w, **k: [
    _sl("box1", "ONE PIECE CARD GAME English Version 3rd Anniversary Set BANDAI Sealed", 1000),
    _sl("box2", "One Piece Card Game 3rd Anniversary Set English In Hand Ships 8/10", 950),
    _sl("single", "Sabo OP13-120 Promo English Version 3rd Anniversary Set One Piece", 250),
    _sl("promo", "Luffy ST01-012 3rd Anniversary Winner Promo Prize Set One Piece English", 800),
    _sl("cheap", "One Piece 3rd Anniversary Set English Alt art", 160),
    _sl("camp", "One Piece 3rd Anniversary Campaign Promo Card Collection Set English", 40)]
_sa.clear(); m.scan_once(_scfg, sconn); _sids = {x["id"] for x in _sa}
ok("sealed: sealed box alerts", "box1" in _sids)
ok("sealed: box with ship-date 8/10 alerts (date != card number)", "box2" in _sids)
ok("sealed: dash-code single (OP13-120) rejected", "single" not in _sids)
ok("sealed: dash-code promo (ST01-012) rejected", "promo" not in _sids)
ok("sealed: under-min_price single rejected", "cheap" not in _sids)
ok("sealed: campaign promo collection rejected", "camp" not in _sids)

m.get_market_prices, m.active_asking_reference, m.send_discord = _sv_gmp, _sv_aar, _sv_send

# a non-numeric reference_override must NOT crash the scan (it wedges this + all later
# watches in the CI loop). The runtime guard skips it and keeps scanning. (audit fix)
_rodb = os.path.join(_TMPD, "ebay_test_ro.db")
if os.path.exists(_rodb):
    os.remove(_rodb)
m.DB_PATH = _rodb
_roconn = m.db_connect()
m.meta_set(_roconn, "ask_baseline_done", m.ASK_BASELINE_VERSION)
_ro_g, _ro_a, _ro_s = m.get_market_prices, m.active_asking_reference, m.send_discord
m.get_market_prices = lambda *a, **k: {}
m.active_asking_reference = lambda *a, **k: {}
_ro_sent = []
m.send_discord = lambda url, name, lst, grade, **k: _ro_sent.append(lst["item_id"])
m.fetch_all = lambda d, w, **k: [{"item_id": "r1", "title": "Mew ex 232/091 PSA 10",
    "price_str": "$50", "price_low": 50.0, "currency": "USD", "url": "http://x", "image": None,
    "condition": None, "shipping": None, "bids": None, "format": None, "location": "USA"}]
_ro_cfg = {"discord_webhook_url": "https://x", "ebay_domain": "www.ebay.com", "watches": [{
    "name": "RO", "require": ["232/091"], "grades": ["ungraded", "psa10"], "language": "any",
    "allow_unknown_region": True, "reference_override": {"ungraded": "oops"}}]}
_roconn.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,"
                "below_alerted,price_alerted) VALUES('RO','dec','psa10','2026-01-01T00:00:00',9,'$9','2026-01-01',0,0)")
_roconn.commit()   # decoy so it isn't a silent first run
try:
    m.scan_once(_ro_cfg, _roconn)
    ok("scan_once survives a bad reference_override", True)
    ok("...and still alerts the new listing", "r1" in _ro_sent)
except Exception as _roe:
    ok(f"scan_once survives a bad reference_override (raised {_roe!r})", False)
m.get_market_prices, m.active_asking_reference, m.send_discord = _ro_g, _ro_a, _ro_s

print("== priority fast-tier (full_scan=False) ==")
ok("priority_watches picks price_alert + explicit-priority watches",
   [w["name"] for w in m.priority_watches({"watches": [
       {"name": "A", "price_alerts": [{"below": 1}]}, {"name": "B"}, {"name": "C", "priority": True}]})] == ["A", "C"])
ok("priority_watches empty when none", m.priority_watches({"watches": [{"name": "B"}]}) == [])
_pdb = os.path.join(_TMPD, "ebay_test_prio.db")
if os.path.exists(_pdb):
    os.remove(_pdb)
m.DB_PATH = _pdb
_pconn = m.db_connect()
m.meta_set(_pconn, "ask_baseline_done", m.ASK_BASELINE_VERSION)
m.meta_set(_pconn, "cgc10_baseline_done", "1")
m.meta_set(_pconn, "health", "ok")
_pg, _pa2, _ps2, _pss = m.get_market_prices, m.active_asking_reference, m.send_discord, m.send_simple_discord
m.get_market_prices = lambda *a, **k: {}
m.active_asking_reference = lambda *a, **k: {}
m.send_simple_discord = lambda *a, **k: None   # health-down path -> don't hit the network
_psent = []
m.send_discord = lambda url, name, lst, grade, **k: _psent.append(lst["item_id"])
_pconn.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,"
               "below_alerted,price_alerted) VALUES('PR','dec','psa10','2026-01-01T00:00:00',9,'$9','2026-01-01',0,0)")
_pconn.commit()   # decoy so it isn't a silent first run
_pcfg = {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com", "watches": [{
    "name": "PR", "require": ["232/091"], "grades": ["ungraded", "psa10"], "language": "any",
    "allow_unknown_region": True}]}
m.fetch_all = lambda d, w, **k: [{"item_id": "p1", "title": "Mew ex 232/091 PSA 10", "price_str": "$50",
    "price_low": 50.0, "currency": "USD", "url": "http://x", "image": None, "condition": None,
    "shipping": None, "bids": None, "format": None, "location": "USA"}]
m.scan_once(_pcfg, _pconn, full_scan=False)
ok("priority sub-scan still alerts a new listing", "p1" in _psent)
m.fetch_all = lambda d, w, **k: []          # a 0-scraped priority sub-scan must NOT flip health
m.scan_once(_pcfg, _pconn, full_scan=False)
ok("priority sub-scan skips the health check (no false down)", m.meta_get(_pconn, "health") == "ok")
m.scan_once(_pcfg, _pconn, full_scan=True)   # ...but a full 0-scraped scan does flag it
ok("full scan still runs the health check", m.meta_get(_pconn, "health") == "down")
m.get_market_prices, m.active_asking_reference, m.send_discord, m.send_simple_discord = _pg, _pa2, _ps2, _pss

# ==========================================================================
# 2026-09 deep-review fixes
# ==========================================================================
print("== grading-candidate / negated grades are not slabs ==")
for _t in ("Mew ex 232/091 Paldean Fates SIR NM PSA 10 Potential", "Mew ex 232/091 Pack Fresh - PSA 10 Candidate?",
           "Mew ex 232/091 SIR Raw Mint could be a PSA 10", "Gengar 94/102 POTENTIAL for PSA 10",
           "Mew ex 232/091 SIR raw psa 10?", "Charizard CGC 10 potential"):
    check(f"candidate -> ungraded: {_t[-24:]}", m.classify_grade(_t), "ungraded")
check("negated grade keeps real slab (cgc10)", m.classify_grade("Charizard CGC 10 Pristine not PSA 10"), "cgc10")
check("CGC 9.5 not PSA 10 -> other_graded", m.classify_grade("Charizard CGC 9.5 not PSA 10"), "other_graded")
for _t in ("Mew ex PSA 10 - Ready To Ship", "Mew ex PSA 10 (Possible Pop Increase)", "Awakened Potential PSA 10",
           "Prizm Auto PSA 10 Potential Penmanship", "Mew ex 232/091 PSA 10 GEM MINT"):
    check(f"real slab stays psa10: {_t[-26:]}", m.classify_grade(_t), "psa10")

print("== unnamed / unknown-grader slabs ==")
for _t in ("Monkey D. Luffy ST26-005 SP Foil Graded 2026", "Espeon Crossing the Ruins Holo PRISTINE 10 GOLD LABEL",
           "Lugia 9/111 Neo Genesis Holo TAG Graded NM/MT", "Espeon 1/75 wotc OCE - PRISTINE 10",
           "Light Arcanine 059 Ace Graded Mint 9"):
    check(f"unnamed slab -> other_graded: {_t[-26:]}", m.classify_grade(_t), "other_graded")
for _t in ("Charizard Gem Mint 10 Candidate", "Charizard Un-Graded raw", "Charizard Never been graded",
           "Charizard Ungraded NM", "Charizard Pre-Graded", "Lightly played not graded"):
    check(f"raw stays ungraded: {_t[-22:]}", m.classify_grade(_t), "ungraded")
check("BGS 10 Black Label stays bgs10", m.classify_grade("Charizard BGS 10 Black Label"), "bgs10")

print("== quantity multiples ==")
for _t in ("Rayquaza 3/17 Holo Pokemon POP Series 1 X6",
           "PSA 10 Luffy Gold Silver OP05-119 Manga Alt Art Parallel One Piece Set of 3",
           "4x Ho-Oh ex Lugia ex Promo Pokemon Card Play Set", "Mew ex 232/091 x2 NM"):
    ok(f"multiple flagged: {_t[-28:]}", m.is_bulk_or_sealed(_t))
for _t in ("Charizard X 25/108", "M Charizard EX X 13/106", "One Piece 3rd Anniversary Set English",
           "Rayquaza 3/17 Holo POP Series 1"):
    ok(f"single not flagged: {_t[-28:]}", not m.is_bulk_or_sealed(_t))

print("== merch / toy / fan-made excludes ==")
_DALLAS = ["luffy", "one piece day", "dallas"]
_ANNIV = ["one piece", ["3rd anniv", "third anniv"], "set"]
for _t, _req in (("Rayquaza V Alt Art Evolving Skies 194/203 Pokemon TCG Card Novelty Keychain", ["rayquaza", "194/203"]),
                 ("The Pokemon Company Mew ex 232/091 Special Illustration Rare (Keychain)", ["232/091"]),
                 ("Mew ex 232/091 Paldean Fates Card Blanket 50x60", ["232/091"]),
                 ("Mew ex 232/091 *Fantasy Art* Card", ["232/091"]),
                 ("Slowking H22/H32 Aquapolis Pokemon Hand Drawn DIY", ["slowking", "h22"]),
                 ("Tamashi Logotype Luffy Figure One Piece Day Dallas 2025 Exclusive", _DALLAS),
                 ("One Piece Day Dallas 2025 Luffy Key Chain", _DALLAS),
                 ("One Piece Card Game 3rd Anniversary Set Tamashii Logotype Luffy Figure", _ANNIV),
                 ("LUFFY's ONE PIECE Card Game -LOGOTYPE- Figure 3rd Anniversary Set Tamashii Nations", _ANNIV)):
    ok(f"merch rejected: {_t[:40]}", not m.matches_filters(_t, _req, []))
ok("genuine Dallas single still matches",
   m.matches_filters("Monkey.D.Luffy (One Piece Day Dallas 2025) ST10-006 One Piece Card", _DALLAS, []))
ok("genuine sealed 3rd Anniversary set still matches",
   m.matches_filters("ONE PIECE CARD GAME English Version 3rd Anniversary Set BANDAI IN HAND NEW", _ANNIV, []))

print("== played / damaged copies ==")
for _t in ("Lugia 9/111 Neo Genesis Holo DMG", "Umbreon H29/H32 Aquapolis Holo HP", "Espeon (LP/MP)",
           "Rayquaza 3/17 Pokemon TCG POP Series 1 HP", "Giratina (10) Reverse Holo Rare Platinum 10/127 HP",
           "Charizard 100/97 Heavily Played", "Lugia Holo creased"):
    ok(f"played: {_t[-30:]}", m.is_played(_t))
for _t in ("Espeon 1/75 Neo Discovery Holo Rare 80 HP English", "Charizard ex HP 170", "Charizard 310HP",
           "Lugia 9/111 No damage near mint", "Lugia 9/111 Holo NM"):
    ok(f"not played: {_t[-30:]}", not m.is_played(_t))
_pa_w = {"name": "PLY", "require": ["lugia"], "grades": ["ungraded"]}
_pa_pool = [dict(L(f"pl{i}", "$50.00", 50.0, title="Lugia 9/111 Holo HP")) for i in range(8)] + \
           [dict(L(f"nm{i}", f"${100 + i}", 100.0 + i, title="Lugia 9/111 Holo NM")) for i in range(8)]
ok("played copies excluded from the raw asking reference",
   m.active_asking_reference(_pa_pool, _pa_w, {"ungraded"}).get("ungraded", 0) >= 100)

print("== currency catch-all ==")
check("currency CHF other", m.detect_currency("CHF 2,500.00"), "OTHER")
check("currency trailing kr other", m.detect_currency("500 kr"), "OTHER")
check("currency peso symbol other", m.detect_currency("₱5,000.00"), "OTHER")
check("currency bare number stays None", m.detect_currency("90.00"), None)
check("currency $ still USD", m.detect_currency("$1,234.00 to $2,000.00"), "USD")

print("== sold probe: 1 query, 1 attempt, full scans only ==")
_sv_fa = m.fetch_all
_sold_kw = {}
m.fetch_all = lambda d, w, **k: (_sold_kw.update(k), [])[1]
_REAL["fetch_sold_sales"]("www.ebay.com", {"name": "w", "queries": ["a", "b", "c"]})
ok("sold probe max_queries=1", _sold_kw.get("max_queries") == 1)
ok("sold probe max_attempts=1 (no re-primes on the sign-in wall)", _sold_kw.get("max_attempts") == 1)
m.fetch_all = _sv_fa
_gdb = os.path.join(_TMPD, "ebay_test_gmp.db")
m.DB_PATH = _gdb
_gconn = m.db_connect()
_sv_fss = m.fetch_sold_sales
_fss_calls = []
m.fetch_sold_sales = lambda d, w, **k: (_fss_calls.append(w["name"]), [])[1]
_gm = _REAL["get_market_prices"](_gconn, "www.ebay.com", {"name": "G"}, {"psa10"}, allow_fetch=False)
ok("priority pass (allow_fetch=False) never probes sold", _fss_calls == [] and _gm == {"psa10": None})
_REAL["get_market_prices"](_gconn, "www.ebay.com", {"name": "G"}, {"psa10"})
ok("full pass still probes sold", _fss_calls == ["G"])
m.fetch_sold_sales = _sv_fss

print("== prime_session is throttled ==")
_sv_thr = m._throttle_request
_thr_n = []
m._throttle_request = lambda: _thr_n.append(1)
class _FakeS:
    def get(self, *a, **k):
        return None
m.prime_session("www.ebay.com", _FakeS())
ok("prime_session goes through the global throttle", _thr_n == [1])
m._throttle_request = _sv_thr

print("== query_window (rotation) ==")
_Q = ["A", "B", "C", "D"]
check("fixed window (not opted in)", m.query_window(_Q, 2, None), ["A", "B"])
check("rot 0", m.query_window(_Q, 2, 0), ["A", "B"])
check("rot 1", m.query_window(_Q, 2, 1), ["A", "C"])
check("rot 2", m.query_window(_Q, 2, 2), ["A", "D"])
check("rot 3 wraps", m.query_window(_Q, 2, 3), ["A", "B"])
check("under the cap -> all", m.query_window(["A", "B"], 2, 5), ["A", "B"])
check("no cap -> all", m.query_window(_Q, None, 1), _Q)

# ---- shared scan_once harness for the integration tests below ----
_sv = {k: getattr(m, k) for k in ("fetch_all", "fetch_listings", "get_market_prices", "active_asking_reference",
                                   "send_discord", "send_simple_discord", "get_session")}
_sv_sleep = m.time.sleep
m.time.sleep = lambda s: None          # fetch_all jitter / webhook pacing: no real waits in tests
_X = []                                # (event, item_id, kwargs)
_N = []                                # simple (health/notice) messages
m.send_discord = lambda url, name, lst, grade, **k: _X.append((k.get("event", "new"), lst["item_id"], k))
m.send_simple_discord = lambda url, title, text, color, **k: _N.append((title, text))
m.get_market_prices = lambda *a, **k: {}
m.active_asking_reference = lambda *a, **k: {}

def _db(tag):
    p = os.path.join(_TMPD, f"ebay_test_{tag}.db")
    if os.path.exists(p):
        os.remove(p)
    m.DB_PATH = p
    c = m.db_connect()
    m.meta_set(c, "ask_baseline_done", m.ASK_BASELINE_VERSION)
    for _k in ("pa_baseline_done", "cgc10_baseline_done"):
        m.meta_set(c, _k, "1")
    m.meta_set(c, "health", "ok")
    return c

def _decoy(c, watch):
    c.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,below_alerted,price_alerted)"
              " VALUES(?,'decoy','psa10','2026-01-01T00:00:00',9,'$9',?,0,0)",
              (watch, m.datetime.now(m.timezone.utc).date().isoformat()))
    c.commit()

def _scan(cfg, c, fixtures=None, **kw):
    if fixtures is not None:
        m.fetch_all = lambda d, w, **k: [dict(x) for x in fixtures.get(w["name"], [])]
    _X.clear(); _N.clear()
    m.scan_once(cfg, c, **kw)
    return list(_X)

def _cfg(*watches, **top):
    return {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
            "min_request_interval_seconds": 0, "watches": list(watches), **top}

print("== one bad watch doesn't blind the rest (+ notice, baselines held) ==")
_bc = _db("badwatch")
m.meta_set(_bc, "pa_baseline_done", "")
_bad = {"name": "BAD", "require": ["op05-119"], "grades": ["ungraded"], "min_price": "500",
        "price_alerts": [{"grade": "ungraded", "below": 100, "mention": "1"}]}
_good = {"name": "GOOD", "require": ["op05-119"], "grades": ["ungraded"]}
_bcfg = _cfg(_bad, _good)
for _w in ("BAD", "GOOD"):
    _decoy(_bc, _w)
_r = _scan(_bcfg, _bc, {"BAD": [L("b1", "$50.00", 50.0)], "GOOD": [L("g1", "$50.00", 50.0)]})
ok("good watch after a bad one still alerts", any(x[1] == "g1" for x in _r))
ok("watch error notice sent", any("Watch error" in t for t, _ in _N))
ok("pa_baseline NOT retired while a watch errors", m.meta_get(_bc, "pa_baseline_done") != "1")
_scan(_bcfg, _bc)
ok("watch error notice not repeated", not any("Watch error" in t for t, _ in _N))
_bad["min_price"] = 500
_scan(_bcfg, _bc)
ok("errors-cleared notice once fixed", any("cleared" in t for t, _ in _N))
ok("pa_baseline retired once every watch ran", m.meta_get(_bc, "pa_baseline_done") == "1")

print("== first real listing of a quiet watch alerts (seeded flag) ==")
_qc = _db("quiet")
_qw = {"name": "RARE", "require": ["020/141"], "grades": ["psa10"], "language": "any",
       "price_alerts": [{"grade": "psa10", "below": 2700, "mention": "U"}]}
_qcfg = _cfg(_qw)
_noise = [L("z1", "$5.00", 5.0, title="Some other card 1/2")]
for _i in range(3):
    _scan(_qcfg, _qc, {"RARE": _noise})        # results, but nothing matches
_r = _scan(_qcfg, _qc, {"RARE": _noise + [L("r1", "$2,400.00", 2400.0, title="Morty Ninetales 020/141 PSA 10")]})
ok("first real listing after noise-only scans alerts with the @mention",
   [(x[1], x[2].get("mention")) for x in _r] == [("r1", "U")])
_bl = _db("blocked")
_scan(_cfg(dict(_qw)), _bl, {"RARE": []})       # blocked first scan (0 results)
ok("a blocked first scan doesn't use up the silent seed", m.meta_get(_bl, "seeded:RARE") != "1")

print("== price-target edits re-baseline from stored prices (no ping flood) ==")
_pc = _db("pasig")
_pw = {"name": "MEW", "require": ["232/091"], "grades": ["psa10"], "language": "any"}
_pcfg = _cfg(_pw)
_old = [_PL("p0", 2400), _PL("p1", 2500), _PL("p2", 2600), _PL("p3", 3100)]
_scan(_pcfg, _pc, {"MEW": _old})               # silent first-run seed, no rules yet
_pw["price_alerts"] = [{"grade": "psa10", "below": 2700, "mention": "U"}]
ok("adding a target doesn't ping listings already under it", _scan(_pcfg, _pc, {"MEW": _old}) == [])
_pw["price_alerts"] = [{"grade": "psa10", "below": 3200, "mention": "U"}]
ok("raising a target doesn't ping either", _scan(_pcfg, _pc, {"MEW": _old}) == [])
_r = _scan(_pcfg, _pc, {"MEW": _old + [_PL("fresh", 2900)]})
ok("a brand-new under-target listing still pings", [(x[1], x[2].get("mention")) for x in _r] == [("fresh", "U")])
_pc.execute("UPDATE seen SET price=3300, last_price=3300 WHERE item_id='p3'"); _pc.commit()
_pw["price_alerts"] = [{"grade": "psa10", "below": 3250, "mention": "U"}]   # edit + real crossing, same pass
_r = _scan(_pcfg, _pc, {"MEW": [_PL("p3", 3150)]})
ok("a real crossing in the edit pass still pings once",
   [(x[0], x[1], x[2].get("mention")) for x in _r] == [("price_alert", "p3", "U")])

print("== one-time re-baselines hold until every query has run under them (state review 2026-10-18) ==")
def _fa_spec(spec, tick=None):
    """fetch_all fake: spec = {query: [listings], or None = that query was blocked (403)}."""
    def fa(d, w, **k):
        if tick is not None:
            tick[0] += 40.0
        out, q_ok, q_err = {}, set(), set()
        for q in m.query_window(m.watch_queries(w), m.watch_max_queries(w, k.get("max_queries")), k.get("rot")):
            if spec.get(q, []) is None:
                q_err.add(q)
                continue
            q_ok.add(q)
            for x in spec.get(q, []):
                out.setdefault(x["item_id"], dict(x)).setdefault("_q", set()).add(q)
        r = m._Results(out.values())
        r.page_ok, r.q_ok, r.q_err = True, frozenset(q_ok), frozenset(q_err)
        return r
    return fa
def _scan_spec(cfg, c, spec, **kw):
    m.fetch_all = _fa_spec(spec)
    _X.clear(); _N.clear()
    m.scan_once(cfg, c, **kw)
    return [(x[0], x[1]) for x in _X]
print("== a pass whose reference queries 403 keeps the last good asking reference (2026-11-07) ==")
_sv_aar = m.active_asking_reference
m.active_asking_reference = lambda pool, w, wanted, **k: {"ungraded": 100.0} if pool else {}
_rc = _db("askref403")
_rw = {"name": "AR", "queries": ["pin", "t1", "t2"], "rotate_queries": True, "require": ["op05-119"],
       "grades": ["ungraded"]}
_rcfg = _cfg(_rw, max_queries_per_watch=2)
_scan_spec(_rcfg, _rc, {"pin": [L("p1", "$100.00", 100.0)], "t1": [L("t1", "$120.00", 120.0)],
                        "t2": [L("t2", "$130.00", 130.0)]})
ok("a full pass stores its asking reference for sweeps", json.loads(m.meta_get(_rc, "ask_ref:AR")) == {"ungraded": 100.0})
_scan_spec(_rcfg, _rc, {"pin": None, "t1": [L("t1", "$120.00", 120.0)], "t2": [L("t2", "$130.00", 130.0)]})
ok("...a pass whose pinned (reference) query was blocked keeps it (it used to store {}, so sweeps "
   "pinged a deal as plain 'new' and the next pass pinged 'below market' again)",
   json.loads(m.meta_get(_rc, "ask_ref:AR")) == {"ungraded": 100.0})
_scan_spec(_rcfg, _rc, {"pin": [], "t1": [], "t2": []})
ok("...but a real, empty reference page does clear it (nothing comparable is listed)",
   json.loads(m.meta_get(_rc, "ask_ref:AR")) == {})
m.active_asking_reference = _sv_aar

_ec = _db("edit403")
_ew = {"name": "E", "queries": ["qa", "qb"], "require": ["op05-119"], "grades": ["ungraded"], "min_price": 100}
_ecfg = _cfg(_ew)
_A1, _B1, _B2 = L("a1", "$150.00", 150.0), L("b1", "$200.00", 200.0), L("b2", "$50.00", 50.0)
_scan_spec(_ecfg, _ec, {"qa": [_A1], "qb": [_B1, _B2]})       # first run: silent seed
ok("steady state: no alerts", _scan_spec(_ecfg, _ec, {"qa": [_A1], "qb": [_B1, _B2]}) == [])
_sig0 = m.meta_get(_ec, "flt_sig:E")
_ew["min_price"] = None                                       # rules edit: the $50 b2 now matches
ok("rules-edit pass with one query blocked: silent", _scan_spec(_ecfg, _ec, {"qa": [_A1], "qb": None}) == [])
ok("...and the edit isn't marked done (that query's backlog wasn't seen)", m.meta_get(_ec, "flt_sig:E") == _sig0)
ok("the query back: its already-listed backlog is seeded, not pinged",
   _scan_spec(_ecfg, _ec, {"qa": [_A1], "qb": [_B1, _B2]}) == [])
ok("...the edit is done", m.meta_get(_ec, "flt_sig:E") != _sig0)
ok("...and a genuinely new listing afterwards pings",
   _scan_spec(_ecfg, _ec, {"qa": [_A1], "qb": [_B1, _B2, L("n1", "$60.00", 60.0)]}) == [("new", "n1")])
_kc = _db("editstuck")
_kw = {"name": "K", "queries": ["qa", "qb"], "require": ["op05-119"], "grades": ["ungraded"], "min_price": 100}
_kcfg = _cfg(_kw)
_scan_spec(_kcfg, _kc, {"qa": [_A1], "qb": [_B1]})
_ksig = m.meta_get(_kc, "flt_sig:K")
_kw["min_price"] = None
for _i in range(m.BL_MAX_BLOCKED - 1):
    _scan_spec(_kcfg, _kc, {"qa": [_A1], "qb": None})
ok("a query failing pass after pass holds the re-baseline open ...", m.meta_get(_kc, "flt_sig:K") == _ksig)
_scan_spec(_kcfg, _kc, {"qa": [_A1], "qb": None})
ok(f"...for at most {m.BL_MAX_BLOCKED} passes (else the watch would stay blind)", m.meta_get(_kc, "flt_sig:K") != _ksig)
ok("then new listings ping again", _scan_spec(_kcfg, _kc, {"qa": [_A1, L("n3", "$80.00", 80.0)], "qb": None})
   == [("new", "n3")])
ok("...while the failed query's own backlog still seeds silently when it comes back",
   _scan_spec(_kcfg, _kc, {"qa": [_A1, L("n3", "$80.00", 80.0)], "qb": [_B1, _B2]}) == [])
_rc = _db("editrot")
_rw = {"name": "R", "queries": ["q0", "t1", "t2"], "rotate_queries": True, "require": ["op05-119"],
       "grades": ["ungraded"]}
_rcfg = _cfg(_rw, max_queries_per_watch=2)
_rspec = {"q0": [_A1], "t1": [_B1], "t2": [L("p9", "$900.00", 900.0, title="Luffy OP05-119 Manga English PSA 9")]}
for _i in range(4):
    _scan_spec(_rcfg, _rc, _rspec)                            # seed + every tail's first run
_rw["grades"] = ["ungraded", "psa9"]                          # rules edit: the old PSA 9 now matches
ok("rotating watch: a rules edit seeds each tail's backlog on that tail's first run",
   [_scan_spec(_rcfg, _rc, _rspec) for _i in range(4)] == [[], [], [], []])
ok("...then new listings ping again",
   _scan_spec(_rcfg, _rc, {**_rspec, "q0": [_A1, L("n2", "$70.00", 70.0)]}) == [("new", "n2")])

print("== priority rounds in one full pass all credit their fresh queries ==")
_uc = _db("qdoneunion")
m.meta_set(_uc, "query_rot_prio", "2")
m.meta_set(_uc, "qdone:PQ", json.dumps(["q0", "t1", "t2"]))
m.meta_set(_uc, "seeded:PQ", "1")
_pq = {"name": "PQ", "queries": ["q0", "t1", "t2", "t3", "t4"], "rotate_queries": True,
       "require": ["op05-119"], "grades": ["ungraded"], "priority": True}
_ucfg = _cfg(_pq, *[{"name": f"RQ{i}", "require": ["op05-119"], "grades": ["ungraded"]} for i in range(2)],
             max_queries_per_watch=2, priority_interval_seconds=60, scan_workers=1)
_tick = [0.0]
_sv_mono_u = m.time.monotonic
m.time.monotonic = lambda: _tick[0]
m.PRIO_CLOCK["at"] = None
m.fetch_all = _fa_spec({"q0": [_A1]}, tick=_tick)
_X.clear()
m.scan_once(_ucfg, _uc)
m.time.monotonic = _sv_mono_u
m.PRIO_CLOCK["at"] = None
check("two rounds (tails t3 then t4) are both credited", sorted(set(json.loads(m.meta_get(_uc, "qdone:PQ"))) & {"t3", "t4"}),
      ["t3", "t4"])

print("== a HEALTH DOWN notice that fails to send is retried next pass ==")
_hc = _db("healthsend")
_hcfg = _cfg({"name": "H", "require": ["op05-119"], "grades": ["ungraded"]},
             {"name": "H2", "require": ["op05-119"], "grades": ["ungraded"]})
_sv_ssd = m.send_simple_discord
def _boom_notice(*a, **k):
    raise RuntimeError("discord down")
m.send_simple_discord = _boom_notice
_scan(_hcfg, _hc, {"H": [], "H2": []})                      # nothing scraped -> unhealthy
ok("a failed DOWN notice leaves health 'ok' (so it is re-sent)", m.meta_get(_hc, "health") == "ok")
m.send_simple_discord = _sv_ssd
_scan(_hcfg, _hc, {"H": [], "H2": []})
ok("...and the next pass sends it", any("health" in t.lower() for t, _ in _N) and m.meta_get(_hc, "health") == "down")

print("== raising a target uses the last OBSERVED price, not the drop reference ==")
_lc = _db("lastprice")
_lw = {"name": "LP", "require": ["232/091"], "grades": ["psa10"], "language": "any",
       "price_alerts": [{"grade": "psa10", "below": 2700, "mention": "U"}]}
_lcfg = _cfg(_lw)
_scan(_lcfg, _lc, {"LP": [_PL("lp1", 3000)]})               # seeded at $3,000
ok("a 3% cut alone pings nothing", _scan(_lcfg, _lc, {"LP": [_PL("lp1", 2900)]}) == [])
_lw["price_alerts"] = [{"grade": "psa10", "below": 3000, "mention": "U"}]
ok("raising the target over a listing already cut under it doesn't ping",
   _scan(_lcfg, _lc, {"LP": [_PL("lp1", 2900)]}) == [])
_scan(_cfg({"name": "GU", "require": ["232/091"], "grades": ["ungraded", "psa10"], "language": "any"}), _lc,
      {"GU": [_PL("gu1", 500, grade_prefix="")]})
_scan(_cfg({"name": "GU", "require": ["232/091"], "grades": ["ungraded", "psa10"], "language": "any"}), _lc,
      {"GU": [_PL("gu1", 500, grade_prefix="PSA 10 ")]})
check("a title edited to PSA 10 updates the stored grade",
      _lc.execute("SELECT grade FROM seen WHERE item_id='gu1'").fetchone()[0], "psa10")

print("== the fresh-query guard records a below flag even at an unchanged price ==")
_gc = _db("guardflag")
_gw = {"name": "S", "queries": ["qa", "qb"], "require": ["op05-119"], "grades": ["ungraded"]}
_scan_spec(_cfg(_gw), _gc, {"qa": [L("a0", "$150.00", 150.0)], "qb": [L("o1", "$85.00", 85.0)]})   # seed
_sv_aar = m.active_asking_reference
m.active_asking_reference = lambda *a, **k: {"ungraded": 100.0}
_gw["queries"] = ["qa", "qc"]                               # qb replaced: o1 now seen only via a fresh query
ok("first sighting via the fresh query: silent", _scan_spec(_cfg(_gw), _gc,
   {"qa": [L("a0", "$150.00", 150.0)], "qc": [L("o1", "$85.00", 85.0)]}) == [])
ok("...and no 'below' ping on the next pass either", _scan_spec(_cfg(_gw), _gc,
   {"qa": [L("a0", "$150.00", 150.0)], "qc": [L("o1", "$85.00", 85.0)]}) == [])
m.active_asking_reference = _sv_aar

print("== listing times, Buy-It-Now-only searches, sweep config checks ==")
_now_lt = m.datetime(2026, 10, 19, 0, 58, tzinfo=m.timezone.utc)                  # 17:58 PDT
check("eBay's 'Oct-18 17:57' (Pacific) -> UTC", m._parse_listed_at("Located in United States | Oct-18 17:57 |", _now_lt),
      m.datetime(2026, 10, 19, 0, 57, tzinfo=m.timezone.utc))
check("...no year shown: a December stamp seen in January is last year",
      m._parse_listed_at("Dec-31 23:10", m.datetime(2027, 1, 1, 9, 0, tzinfo=m.timezone.utc)),
      m.datetime(2027, 1, 1, 7, 10, tzinfo=m.timezone.utc))
check("...no stamp -> None", m._parse_listed_at("Located in United States"), None)
check("OR groups count each alternative as a relevance token",
      m._query_tokens("aquapolis (houndoom,slowking)"), ["aquapolis", "houndoom", "slowking"])
_bin_calls = []
_sv_fl_bin = m.fetch_listings
m.fetch_listings = lambda d, q, **k: (_bin_calls.append(k.get("params")), m._Results())[1]
_REAL_FETCH_ALL("www.ebay.com", {"name": "w", "queries": ["a"]}, bin_only=True)
_REAL_FETCH_ALL("www.ebay.com", {"name": "w", "queries": ["a"]}, bin_only=True, sold=True)
_REAL_FETCH_ALL("www.ebay.com", {"name": "w", "queries": ["a"]})
check("Buy It Now only for active searches of auction-less watches (never for sold comps)",
      _bin_calls, [{"LH_BIN": "1"}, None, None])
m.fetch_listings = _sv_fl_bin
_cap_lt = []
_sv_pw_lt = m._post_webhook
m._post_webhook = lambda url, payload, **k: _cap_lt.append(payload)
_REAL_SEND_DISCORD("https://x", "W", {**L("lt1", "$5.00", 5.0), "listed_at": _now_lt}, "ungraded")
m._post_webhook = _sv_pw_lt
check("the embed shows when it was listed (Discord relative time)",
      [f["value"] for f in _cap_lt[0]["embeds"][0]["fields"] if f["name"] == "Listed"], [f"<t:{int(_now_lt.timestamp())}:R>"])
_vw = m.validate_config({"watches": [{"name": "A", "queries": ["a"], "require": ["x"], "grades": ["ungraded"]}],
                         "sweeps": [{"query": "x (a,b", "watches": ["A", "Z"]}, {"watches": ["A"]}]})
ok("sweep config checks: unbalanced parentheses, unknown watch, missing query",
   any("unbalanced" in w for w in _vw) and any("unknown watch 'Z'" in w for w in _vw)
   and any("non-empty 'query'" in w for w in _vw))

print("== ping format: targets, stale listings, too-cheap warning, embed details ==")
_cap_pf = []
_sv_pw_pf = m._post_webhook
m._post_webhook = lambda url, payload, **k: _cap_pf.append(payload)
_pf_l = {**L("pf1", "$2,450.00", 2450.0, title="PSA 10 Mew ex 232/091 Paldean Fates"),
         "shipping": "+$5.99 delivery", "format": "Buy It Now or Best Offer", "image": "https://i/x.jpg",
         "listed_at": m.datetime.now(m.timezone.utc) - m.timedelta(minutes=3)}
_REAL_SEND_DISCORD("https://x", "Mew ex 232/091 SIR (Paldean Fates)", _pf_l, "psa10", mention="U", alert_threshold=2700)
_pf = _cap_pf[-1]
ok("a NEW listing under target uses the target format (not a plain 🆕)",
   _pf["embeds"][0]["author"]["name"].startswith("🔔  Price target hit (new listing)"))
check("...and the push text leads with what decides it",
      _pf["content"], "<@U> 🔔 $2,450.00 +$5.99 ship · PSA 10 · $250 (9.3%) under your $2,700.00 target"
                      " · Best Offer · listed 3 min ago · Mew ex 232/091 SIR")
ok("...with the big picture", _pf["embeds"][0].get("image") == {"url": "https://i/x.jpg"})
check("...and the all-in total", [f["value"] for f in _pf["embeds"][0]["fields"] if f["name"] == "Total with shipping"],
      ["$2,455.99"])
ok("...US location isn't repeated on every ping", not any(f["name"] == "Location" for f in _pf["embeds"][0]["fields"]))
_REAL_SEND_DISCORD("https://x", "Mew ex 232/091 SIR (Paldean Fates)", dict(_pf_l, price_str="$2,600.00", price_low=2600.0),
                   "psa10", event="price_alert", old_price_str="$2,900.00", mention="U", alert_threshold=2700)
ok("a cut under target says what it was cut from",
   "(cut from $2,900.00)" in _cap_pf[-1]["embeds"][0]["author"]["name"])
_REAL_SEND_DISCORD("https://x", "Azumarill H4/H32 — Aquapolis", {**L("pf2", "$900.00", 900.0, title="Azumarill H4 NM"),
                   "listed_at": m.datetime.now(m.timezone.utc) - m.timedelta(days=54), "location": "Canada"}, "ungraded")
_pf2 = _cap_pf[-1]["embeds"][0]
ok("a 'new' match listed 54 days ago is labelled an older listing, not 'newly listed'",
   _pf2["author"]["name"].startswith("📜  Newly matched (listed 54 d ago)"))
ok("...a non-US location is shown", any(f["value"] == "📍 Canada" for f in _pf2["fields"]))
ok("...and the title's condition", any(f["name"] == "Condition (title)" and f["value"] == "NM" for f in _pf2["fields"]))
_REAL_SEND_DISCORD("https://x", "W", L("pf3", "$40.00", 40.0), "ungraded", market_price=200.0, market_kind="ask")
ok("a listing at <=50% of the reference carries a scam/mislabel warning",
   "⚠️ **Unusually cheap** (20% of asking)" in _cap_pf[-1]["embeds"][0]["description"])
_REAL["send_simple_discord"]("https://x", "⚠️ eBay monitor health", "down", 1, mention="U")
ok("health notices @mention the owner", _cap_pf[-1].get("content", "").startswith("<@U>")
   and _cap_pf[-1].get("allowed_mentions") == {"users": ["U"]})
m._post_webhook = _sv_pw_pf
print("== an under-target listing surfaced by a rules edit pings (labelled), capped ==")
_kc2 = _db("backlogtarget")
_kw2 = {"name": "KT", "require": ["232/091"], "grades": ["psa10"], "language": "any", "min_price": 2600,
        "price_alerts": [{"grade": "psa10", "below": 2700, "mention": "U"}]}
_scan(_cfg(_kw2), _kc2, {"KT": [_PL("kt0", 3000)]})                 # seeded first run
_kw2["min_price"] = 300                                             # rules edit: cheaper copies now match
_r = _scan(_cfg(_kw2), _kc2, {"KT": [_PL("kt0", 3000)] + [_PL(f"kt{i}", 2000 + i) for i in range(1, 6)]})
check("the edit pass pings up to 3 under-target backlog listings with the @mention, seeds the rest",
      sorted((x[1], x[2].get("mention")) for x in _r), [("kt1", "U"), ("kt2", "U"), ("kt3", "U")])

print("== grouped sweeps + price bands (fast tasks) ==")
_SW_PAGES, _fl_calls, _fa_calls = {}, [], []
_sv_tasks = (m.fetch_listings, m.fetch_all, m.active_asking_reference)
def _fl_fake(domain, q, max_attempts=4, sold=False, worldwide=False, params=None):
    _fl_calls.append((q, dict(params or {})))
    r = m._Results(dict(x) for x in _SW_PAGES.get(q, []))
    r.page_ok = True
    return r
def _fa_fake(fixtures):
    def fa(d, w, **k):
        _fa_calls.append(w["name"])
        r = m._Results(dict(x, _q={"own"}) for x in fixtures.get(w["name"], []))
        r.page_ok, r.q_ok = True, frozenset({"own"})
        return r
    return fa
def _tscan(cfg, c, fixtures=None, **kw):
    m.fetch_listings = _fl_fake
    m.fetch_all = _fa_fake(fixtures or {})
    _X.clear(); _N.clear(); _fl_calls.clear(); _fa_calls.clear()
    m.scan_once(cfg, c, **kw)
    return [(x[0], x[1], x[2].get("mention")) for x in _X]
_SQ = "luffy (op05-119,st26-005)"
_swa = {"name": "SA", "queries": ["own"], "require": ["op05-119"], "grades": ["ungraded"]}
_swb = {"name": "SB", "queries": ["own"], "require": ["st26-005"], "grades": ["ungraded"]}
_tcfg = _cfg(_swa, _swb, sweeps=[{"query": _SQ, "watches": ["SA", "SB", "NOPE"]}], sweep_interval_seconds=60)
_tsk = m.scan_tasks(_tcfg)
check("a sweep task covers the known watches, 240 per page, Buy It Now only",
      [(t["kind"], t["watches"], t["params"]) for t in _tsk], [("sweep", ["SA", "SB"], {"_ipg": "240", "LH_BIN": "1"})])
_tc = _db("sweeps")
m.TASK_CLOCK.clear()
_SW_PAGES[_SQ] = [L("old1", "$50.00", 50.0, title="Luffy OP05-119 Manga English")]
_scan_fx = {"SA": [L("a1", "$40.00", 40.0, title="Luffy OP05-119 Manga English")],
            "SB": [L("b1", "$30.00", 30.0, title="Luffy ST26-005 SP")]}
ok("first full pass: the sweep runs too, everything seeds silently", _tscan(_tcfg, _tc, _scan_fx) == [])
ok("...the sweep ran before the watches' own searches", _fl_calls and _fl_calls[0][0] == _SQ)
_SW_PAGES[_SQ] = [L("old1", "$50.00", 50.0, title="Luffy OP05-119 Manga English"),
                  L("new1", "$55.00", 55.0, title="Luffy OP05-119 Manga English"),
                  L("new2", "$65.00", 65.0, title="Luffy ST26-005 SP")]
ok("a sweep that isn't due doesn't run", (_tscan(_tcfg, _tc, _scan_fx, full_scan=False, tasks_only=True), _fl_calls)
   == ([], []))
m.TASK_CLOCK.clear()
_r = _tscan(_tcfg, _tc, _scan_fx, full_scan=False, tasks_only=True)
check("a due sweep pings each new listing for the watch it matches", sorted(_r), [("new", "new1", None), ("new", "new2", None)])
ok("...and a tasks-only scan runs no per-watch searches", _fa_calls == [])
# a failed sweep retries soon instead of losing a whole cycle
_sv_fl_fail = m.fetch_listings
m.fetch_listings = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("403 after 4 attempts"))
m.TASK_CLOCK.clear()
m.scan_once(_tcfg, _tc, full_scan=False, tasks_only=True)
_tnow = m.time.monotonic()
ok("a failed sweep is due again after SWEEP_RETRY_SECONDS, not its 60 s interval",
   not m.task_due(_tsk[0], _tnow + m.SWEEP_RETRY_SECONDS - 3) and m.task_due(_tsk[0], _tnow + m.SWEEP_RETRY_SECONDS + 1))
m.fetch_listings = _fl_fake
m.TASK_CLOCK.clear()
_tscan(_tcfg, _tc, _scan_fx, full_scan=False, tasks_only=True)
_tnow = m.time.monotonic()
ok("...a successful one waits its interval", not m.task_due(_tsk[0], _tnow + 30) and m.task_due(_tsk[0], _tnow + 61))
m.fetch_listings = _sv_fl_fail
# a pending rules edit is only completed by the watch's own queries, never by a sweep
_swa["min_price"] = 45
_sig_a = m.meta_get(_tc, "flt_sig:SA")
m.TASK_CLOCK.clear()
_tscan(_tcfg, _tc, _scan_fx, full_scan=False, tasks_only=True)
ok("a sweep never completes a pending re-baseline", m.meta_get(_tc, "flt_sig:SA") == _sig_a)
_tscan(_tcfg, _tc, _scan_fx)
ok("...the watch's own pass does", m.meta_get(_tc, "flt_sig:SA") != _sig_a)
# below-asking in a sweep uses the reference the watch's own pass stored
m.active_asking_reference = lambda *a, **k: {"ungraded": 100.0}
_tscan(_tcfg, _tc, _scan_fx)
check("the full pass stores its asking reference", json.loads(m.meta_get(_tc, "ask_ref:SA")), {"ungraded": 100.0})
m.active_asking_reference = lambda *a, **k: {}
m.TASK_CLOCK.clear()
ok("after SA's rules edit the sweep's first run re-seeds SA's listings (no pings for them)",
   [x for x in _tscan(_tcfg, _tc, _scan_fx, full_scan=False, tasks_only=True) if x[1] in ("old1", "new1")] == [])
_SW_PAGES[_SQ] = [L("cheap1", "$80.00", 80.0, title="Luffy OP05-119 Manga English")]
m.TASK_CLOCK.clear()
_tscan(_tcfg, _tc, _scan_fx, full_scan=False, tasks_only=True)
ok("...and a sweep flags a deal against it (not against its own pool)",
   [x[2].get("is_deal") for x in _X if x[1] == "cheap1"] == [True])

_bw = {"name": "BW", "queries": ["own"], "require": ["232/091"], "grades": ["ungraded", "psa10"], "language": "any",
       "min_price": 300, "price_band_query": "mew ex 232/091 psa 10",
       "price_alerts": [{"grade": "psa10", "below": 2700, "mention": "U"}]}
_bcfg = _cfg(_bw, price_band_interval_seconds=180)
_btsk = m.scan_tasks(_bcfg)
check("a price band per target: Buy It Now, floor = max(min_price, 40% of target), cheapest first",
      [(t["kind"], t["query"], t["params"]) for t in _btsk],
      [("band", "mew ex 232/091 psa 10", {"LH_BIN": "1", "_sop": "15", "_ipg": "240", "_udhi": "2700.00",
                                          "_udlo": "1080.00"})])
_bc = _db("bands")
_bkey = _btsk[0]["key"]
m.TASK_CLOCK.clear()
m.TASK_CLOCK[_bkey] = m.time.monotonic()            # not due during the seeding pass
_tscan(_bcfg, _bc, {"BW": [_PL("hi1", 3000)]})
_SW_PAGES["mew ex 232/091 psa 10"] = [_PL("old_under", 2500), _PL("raw_in_band", 1500, grade_prefix=""),
                                      _PL("hi1", 3000), _PL("hi2", 2800)]
m.TASK_CLOCK.clear()
# 2026-11-07 review: a NEW (or raised/added) target's band @mentioned every never-seen listing
# already under it. Its first run is now a silent baseline, like any never-run query.
check("a new target's band seeds what already sits under it on its first run (no @mention flood)",
      _tscan(_bcfg, _bc, full_scan=False, tasks_only=True), [])
_SW_PAGES["mew ex 232/091 psa 10"] = [_PL("old_under", 2500), _PL("raw_in_band", 1500, grade_prefix=""),
                                      _PL("new_under", 2450), _PL("hi1", 3000), _PL("hi2", 2800)]
m.TASK_CLOCK.clear()
check("...after which it pings an under-target PSA 10 the monitor never saw, with the @mention",
      _tscan(_bcfg, _bc, full_scan=False, tasks_only=True), [("new", "new_under", "U")])
ok("...a raw copy inside the band is not this rule's business (no 'new' ping)",
   _bc.execute("SELECT COUNT(*) FROM seen WHERE item_id='raw_in_band'").fetchone()[0] == 0)
m.TASK_CLOCK.clear()
ok("...and nothing re-pings next time", _tscan(_bcfg, _bc, full_scan=False, tasks_only=True) == [])
_SW_PAGES["mew ex 232/091 psa 10"] = [_PL("hi1", 2600)]  # the old $3,000 listing cut under target
m.TASK_CLOCK.clear()
check("a known listing cut under target pings once (price_alert)", _tscan(_bcfg, _bc, full_scan=False, tasks_only=True),
      [("price_alert", "hi1", "U")])
check("every ping is logged with its kind and source (own search / sweep / band)",
      [tuple(r) for r in _bc.execute("SELECT item_id, kind, via FROM pings ORDER BY rowid")],
      [("new_under", "target_new", "band"), ("hi1", "target_cut", "band")])
check("...and the sweep pings, with eBay's listing time when the page shows one",
      [tuple(r) for r in _tc.execute("SELECT item_id, kind, via FROM pings ORDER BY rowid")][:2],
      [("new1", "new", "sweep"), ("new2", "new", "sweep")])

print("== 2026-11-07 state review: first passes, bands, currencies, backlog cap ==")
_nw = {"name": "NW", "queries": ["own"], "require": ["232/091"], "grades": ["ungraded", "psa10"], "language": "any",
       "min_price": 300, "price_band_query": "nw band",
       "price_alerts": [{"grade": "psa10", "below": 2300, "mention": "U"}]}
_nwcfg = _cfg(_nw, sweeps=[{"query": "nw sweep", "watches": ["NW"]}], sweep_interval_seconds=60,
              price_band_interval_seconds=180)
_nwc = _db("newwatch")
m.TASK_CLOCK.clear()
_SW_PAGES["nw sweep"] = [_PL("sw1", 2600)]
_SW_PAGES["nw band"] = [_PL("u1", 1900), _PL("u2", 2000), _PL("u3", 2150)]
ok("a new price-target watch's whole first pass is silent: its sweep stored a row first, then the "
   "band used to @mention every listing already under target", _tscan(_nwcfg, _nwc, {"NW": [_PL("own1", 2100)]}) == [])
_SW_PAGES["nw band"] = [_PL("u1", 1900), _PL("u2", 2000), _PL("u3", 2150), _PL("u4", 2200)]
m.TASK_CLOCK.clear()
check("...and a listing that turns up under target afterwards pings with the @mention",
      _tscan(_nwcfg, _nwc, {"NW": [_PL("own1", 2100)]}), [("new", "u4", "U")])

_mg = _db("bandmig")
_mgw = {"name": "MG", "queries": ["own"], "require": ["232/091"], "grades": ["psa10"], "language": "any",
        "min_price": 300, "price_band_query": "mg band",
        "price_alerts": [{"grade": "psa10", "below": 2300, "mention": "U"}]}
_mgcfg = _cfg(_mgw, price_band_interval_seconds=180)
m.meta_set(_mg, "seeded:MG", "1")
m.meta_set(_mg, "pa_sig:MG", m.price_alert_sig(m.parse_price_alerts(_mgw)))
m.meta_set(_mg, "qdone:MG", json.dumps(["own"]))
_SW_PAGES["mg band"] = [_PL("m1", 2000)]
m.TASK_CLOCK.clear()
check("upgrading: the band of a rule that was already running is credited at once (it keeps pinging)",
      [x for x in _tscan(_mgcfg, _mg, {"MG": []}) if x[1] == "m1"], [("new", "m1", "U")])

_cu = _db("curr")
_cuw = {"name": "CU", "queries": ["own"], "require": ["232/091"], "grades": ["psa10"], "language": "any",
        "price_alerts": [{"grade": "psa10", "below": 2300, "mention": "U"}]}
_cucfg = _cfg(_cuw)
_scan(_cucfg, _cu, {"CU": [_PL("seed", 3000)]})                                   # silent first run
_r1 = _scan(_cucfg, _cu, {"CU": [_PL("seed", 3000), _PL("c1", 2200)]})           # under target: ping
_scan(_cucfg, _cu, {"CU": [_PL("seed", 3000), _PL("c1", 3036, currency="CAD")]})  # one CAD rendering
_r3 = _scan(_cucfg, _cu, {"CU": [_PL("seed", 3000), _PL("c1", 2200)]})           # USD again, same price
ok("a sighting priced in another currency doesn't re-arm a target that already pinged (no 2nd @mention)",
   [x[1] for x in _r1] == ["c1"] and _r3 == [])

_bk = _db("backlogcap")
_bkw = {"name": "BK", "queries": ["own"], "require": ["232/091"], "grades": ["psa10"], "language": "any",
        "min_price": 2000, "price_alerts": [{"grade": "psa10", "below": 2300, "mention": "U"}]}
_bkcfg = _cfg(_bkw, sweeps=[{"query": "bk sweep", "watches": ["BK"]}], sweep_interval_seconds=60)
m.TASK_CLOCK.clear()
_SW_PAGES["bk sweep"] = [_PL("b0", 2500)]
_tscan(_bkcfg, _bk, {"BK": [_PL("b0", 2500)]})                                   # silent first run
_bkw["min_price"] = 1000                                # a rules edit: cheaper listings newly match
_SW_PAGES["bk sweep"] = [_PL("b0", 2500)] + [_PL(f"s{i}", 1500 + i) for i in range(4)]
m.TASK_CLOCK.clear()
_r = _tscan(_bkcfg, _bk, {"BK": [_PL("b0", 2500)] + [_PL(f"o{i}", 1600 + i) for i in range(4)]})
check("a rules edit pings at most 3 under-target backlog listings per PASS (sweep + own query together)",
      len([x for x in _r if x[2] == "U"]), 3)
# --- architecture review: quiet sweeps, freshness gate, bands, flood breaker, full-pass share
_qc3 = _db("quietsweep")
_qw3 = {"name": "Q3", "queries": ["own"], "require": ["h29"], "grades": ["ungraded"]}
_qcfg3 = _cfg(_qw3, sweeps=[{"query": "(umbreon,espeon)", "watches": ["Q3"]}])
_SW_PAGES["(umbreon,espeon)"] = [L(f"oth{i}", "$5.00", 5.0, title=f"Espeon promo card {i}") for i in range(10)]
m.TASK_CLOCK.clear()
_tscan(_qcfg3, _qc3, {"Q3": [L("own1", "$900.00", 900.0, title="Umbreon H29 Aquapolis")]})   # seeds; sweep page: 0 matches
m.TASK_CLOCK.clear()
_tscan(_qcfg3, _qc3, {}, full_scan=False, tasks_only=True)        # a quiet tasks-only sweep (0 matches)
_SW_PAGES["(umbreon,espeon)"] += [L("h29new", "$950.00", 950.0, title="Umbreon H29 Aquapolis Holo")]
m.TASK_CLOCK.clear()
check("a quiet group's sweep is credited on page evidence: its next new listing pings",
      _tscan(_qcfg3, _qc3, {}, full_scan=False, tasks_only=True), [("new", "h29new", None)])
_fc = _db("freshgate")
_fw = {"name": "FG", "queries": ["own"], "require": ["op05-119"], "grades": ["ungraded"], "min_price": 100}
_scan_spec(_cfg(_fw), _fc, {"own": [L("f0", "$150.00", 150.0)]})            # seeded
_fw["min_price"] = 10                                                       # rules edit: cheaper copies match
_now_f = m.datetime.now(m.timezone.utc)
_r = _scan_spec(_cfg(_fw), _fc, {"own": [L("f0", "$150.00", 150.0),
                                         {**L("fresh", "$50.00", 50.0), "listed_at": _now_f - m.timedelta(minutes=4)},
                                         {**L("old", "$40.00", 40.0), "listed_at": _now_f - m.timedelta(days=3)},
                                         {**L("future", "$45.00", 45.0), "listed_at": _now_f + m.timedelta(hours=7)}]})
check("re-baseline: a listing eBay says went live 4 min ago still pings; 3-day-old and bogus-future seed",
      _r, [("new", "fresh")])
# bands only ever raise the target alert
_SW_PAGES["mew ex 232/091 psa 10"] = [_PL("hi1", 2300)]               # already alerted at 2600; cut 11.5% more
m.TASK_CLOCK.clear()
ok("a band sighting of an already-alerted listing raises no drop / below ping",
   _tscan(_bcfg, _bc, full_scan=False, tasks_only=True) == [])
# flood breaker
_fl3c = _db("floodcap")
_fl3w = {"name": "FL", "queries": ["own"], "require": ["op05-119"], "grades": ["ungraded"]}
_fl3cfg = _cfg(_fl3w, sweeps=[{"query": "luffy (x)", "watches": ["FL"]}])
_SW_PAGES["luffy (x)"] = [L("s0", "$50.00", 50.0)]
m.TASK_CLOCK.clear()
_tscan(_fl3cfg, _fl3c, {"FL": [L("s0", "$50.00", 50.0)]})
_SW_PAGES["luffy (x)"] = [L("s0", "$50.00", 50.0)] + [L(f"burst{i}", "$60.00", 60.0) for i in range(12)]
m.TASK_CLOCK.clear()
_r = _tscan(_fl3cfg, _fl3c, full_scan=False, tasks_only=True)
check("one sweep page pings at most 8 new listings for a watch (the rest seed silently)", len(_r), 8)
ok("...and the rest are recorded, not lost to a re-ping later",
   _fl3c.execute("SELECT COUNT(*) FROM seen WHERE item_id LIKE 'burst%'").fetchone()[0] == 12)
# a padded OR page (mostly near-miss titles) is still a real page; window-edge old listings seed
_pdc = _db("padding")
_pdw = {"name": "PD", "queries": ["own"], "require": ["op05-119"], "grades": ["ungraded"]}
_pdcfg = _cfg(_pdw, sweeps=[{"query": "(luffy,op05,st26)", "watches": ["PD"]}])
_SW_PAGES["(luffy,op05,st26)"] = [L("pd0", "$50.00", 50.0)] + [L(f"pad{i}", "$9.00", 9.0, title=f"Zoro promo card {i}")
                                                               for i in range(19)]
m.TASK_CLOCK.clear()
_tscan(_pdcfg, _pdc, {"PD": [L("pd0", "$50.00", 50.0)]})
_now_p = m.datetime.now(m.timezone.utc)
_SW_PAGES["(luffy,op05,st26)"] += [{**L("pdnew", "$60.00", 60.0), "listed_at": _now_p - m.timedelta(minutes=2)},
                                   {**L("pdedge", "$70.00", 70.0), "listed_at": _now_p - m.timedelta(days=9)}]
m.TASK_CLOCK.clear()
check("a padded sweep page (5% on-topic) is processed; a 9-day-old listing that slid into its window seeds silently",
      _tscan(_pdcfg, _pdc, full_scan=False, tasks_only=True), [("new", "pdnew", None)])
# the full pass keeps >= 1 slot in 5 however many tasks are due
_shc = _db("share")
_shw = [{"name": f"W{i}", "queries": ["own"], "require": ["op05-119"], "grades": ["ungraded"]} for i in range(3)]
_shcfg = _cfg(*_shw, sweeps=[{"query": f"g{i} (a,b)", "watches": ["W0"]} for i in range(10)])
_order_sh = []
_sv_fl_sh = m.fetch_listings
m.TASK_CLOCK.clear()
m.fetch_all = lambda d, w, **k: (_order_sh.append(w["name"]), m._Results())[1]
def _fl_sh(domain, q, **k):
    _order_sh.append("T")
    m.TASK_CLOCK.clear()                         # every task is due again at once
    r = m._Results(); r.page_ok = True
    return r
m.fetch_listings = _fl_sh
m.scan_once(_shcfg, _shc)
m.fetch_listings = _sv_fl_sh
_gaps_sh, _run_sh = [], 0
for _e in _order_sh:
    if _e == "T":
        _run_sh += 1
    else:
        _gaps_sh.append(_run_sh); _run_sh = 0
check("between two watches of a full pass at most 4 tasks run (all 10 still run at the start)",
      _gaps_sh, [10, 4, 4])
m.fetch_listings, m.fetch_all, m.active_asking_reference = _sv_tasks
m.TASK_CLOCK.clear()

print("== prune tombstones: a resurfacing listing is restored, not re-alerted ==")
_tc = _db("tomb")
_tw = {"name": "GIR", "require": ["186/196"], "grades": ["psa10"], "language": "any",
       "price_alerts": [{"grade": "psa10", "below": 3200, "mention": "U"}]}
_tcfg = _cfg(_tw, prune_days=30)
_GL = lambda i, p: {**_PL(i, p), "title": "PSA 10 Giratina V Alt Art 186/196 Lost Origin"}
_scan(_tcfg, _tc, {"GIR": [_GL("old", 3500), _GL("same", 3400), _GL("keep", 3600)]})
_40d = (m.datetime.now(m.timezone.utc) - m.timedelta(days=40)).date().isoformat()   # > prune_days, < tombstone expiry
_tc.execute("UPDATE seen SET last_seen=? WHERE item_id IN ('old','same')", (_40d,)); _tc.commit()
_scan(_tcfg, _tc, {"GIR": [_GL("keep", 3600)]})                     # prunes old + same into gone
ok("pruned rows are tombstoned", _tc.execute("SELECT COUNT(*) FROM gone").fetchone()[0] == 2)
ok("resurfacing at the same price: no 'new' alert",
   _scan(_tcfg, _tc, {"GIR": [_GL("keep", 3600), _GL("same", 3400)]}) == [])
_r = _scan(_tcfg, _tc, {"GIR": [_GL("keep", 3600), _GL("same", 3400), _GL("old", 3000)]})
ok("resurfacing under target: one price_alert @mention",
   [(x[0], x[1], x[2].get("mention")) for x in _r] == [("price_alert", "old", "U")])
_ic = _db("idle")
_iw = {"name": "IDLE", "require": ["999/999"], "grades": ["psa10"]}
_decoy(_ic, "IDLE")
_ic.execute("UPDATE seen SET last_seen='2026-01-01'"); _ic.commit()
_scan(_cfg(_iw, prune_days=30), _ic, {"IDLE": []})
ok("a watch that matched nothing keeps its rows (outage can't erase dedup)",
   _ic.execute("SELECT COUNT(*) FROM seen WHERE watch='IDLE'").fetchone()[0] == 1)

print("== reprice below min_price of a known copy alerts as a drop ==")
_mc = _db("minp")
_mw = {"name": "ST26", "require": ["st26-005"], "grades": ["ungraded"], "min_price": 300}
_mcfg = _cfg(_mw)
_decoy(_mc, "ST26")
_ML = lambda p: L("s1", f"${p:.2f}", float(p), title="Luffy ST26-005 SP English")
_scan(_mcfg, _mc, {"ST26": [_ML(350)]})
_r = _scan(_mcfg, _mc, {"ST26": [_ML(250)]})
ok("markdown below the floor alerts as a drop", [(x[0], x[1]) for x in _r] == [("drop", "s1")])
ok("a NEW listing below the floor is still filtered",
   _scan(_mcfg, _mc, {"ST26": [_ML(250), L("s2", "$200.00", 200.0, title="Luffy ST26-005 SP English")]}) == [])

print("== a lower floor for copies that say they're the dear printing (min_price_named, 2026-12-25) ==")
_nw = {"name": "NAMED", "require": ["st26-005"], "grades": ["ungraded", "psa10"], "language": "english", "min_price": 300,
       "min_price_named": {"price": 120, "title": ["sp", "kami", "op15"]},
       "catalog": {"epids": ["77"], "title": ["luffy"], "number": "5"}}
_NL = lambda i, p, t, **k: {**L(i, f"${p:.2f}", float(p), title=t), **k}
check("the lower floor is for a title with one of the words, whole, or the card's own catalogue number",
      [m.price_floor(_nw, _NL("x", 1, t, **k)) for t, k in (
          ("Monkey D. Luffy (SP) ST26-005 Foil", {}), ("Luffy ST26-005 Adventure on Kami\u2019s Island", {}),
          ("Luffy ST26-005 OP15-EB04 Foil", {}), ("Monkey D. Luffy ST26-005 PSA 10", {"epid": "77"}),
          ("Luffy ST26-005 Starter Deck PSA 10", {}), ("Luffy ST26-005 SPARKLING clean", {}),
          ("Monkey D. Luffy ST26-005 PSA 10", {"epid": "78"}))], [120, 120, 120, 120, 300, 300, 300])
check("without a listing: the lowest price any copy may have; a watch without the setting keeps its one floor",
      (m.price_floor(_nw), m.price_floor({"min_price": 300}), m.price_floor({}),
       m.band_floor(_nw, {"below": 200}), m.band_floor(_nw, {"below": 500}), m.band_floor({"min_price": 300}, {"below": 500})),
      (120, 300, None, 120.0, 200.0, 300.0))
_nc = _db("named")
_decoy(_nc, "NAMED")
_nup = [_NL("sp0", 400, "Luffy ST26-005 SP Foil"), _NL("sp1", 260, "Luffy ST26-005 SP English"),
        _NL("base1", 180, "Luffy ST26-005 Starter Deck PSA 10")]
_scan(_cfg({k: v for k, v in _nw.items() if k != "min_price_named"}), _nc, {"NAMED": _nup})
ok("turning the setting on records the copies already up without a ping", _scan(_cfg(_nw), _nc, {"NAMED": _nup}) == [])
_r = _scan(_cfg(_nw), _nc, {"NAMED": _nup + [
    _NL("sp2", 250, "Monkey D. Luffy ST26-005 SP OP15 English"), _NL("base2", 150, "SIGNED Monkey.D.Luffy (ST26-005) Starter Deck"),
    _NL("base3", 149, "Monkey.D.Luffy ST26-005 PURPLE/BLACK SR PSA 10"), _NL("sp3", 110, "Luffy ST26-005 SP English")]})
check("a new SP copy under min_price pings; a signed or graded base card, and anything under the lower floor, don't",
      [(x[0], x[1]) for x in _r], [("new", "sp2")])
check("a price cut of an SP copy already up pings, also to just under the lower floor",
      [(x[0], x[1]) for x in _scan(_cfg(_nw), _nc, {"NAMED": [_nup[0], _NL("sp1", 200, "Luffy ST26-005 SP English"), _nup[2],
                                                              _NL("sp2", 100, "Monkey D. Luffy ST26-005 SP OP15 English")]})],
      [("drop", "sp1"), ("drop", "sp2")])
check("base cards don't pull the asking price down",
      _REAL["active_asking_reference"]([_NL(f"b{i}", 150, "Luffy ST26-005 Starter Deck PSA 10") for i in range(9)]
                                       + [_NL(f"s{i}", 280, "Luffy ST26-005 SP PSA 10") for i in range(9)], _nw, {"psa10"}), {"psa10": 280.0})

print("== asking reference uses only the alertable region; played copies aren't deals ==")
m.active_asking_reference = _REAL["active_asking_reference"]
_rc = _db("region")
_rw = {"name": "REF", "require": ["st10-006"], "grades": ["ungraded"], "language": "any"}
_decoy(_rc, "REF")
_jp = [{**L(f"j{i}", "$300.00", 300.0, title="Luffy ST10-006 Dallas"), "location": "Japan"} for i in range(10)]
_us = [L(f"u{i}", f"${550 + 10 * i}.00", 550.0 + 10 * i, title="Luffy ST10-006 Dallas") for i in range(8)]
_scan(_cfg(_rw), _rc, {"REF": _jp + _us})      # all seen now
_r = _scan(_cfg(_rw), _rc, {"REF": _jp + _us + [L("deal", "$450.00", 450.0, title="Luffy ST10-006 Dallas")]})
_d = [x for x in _r if x[1] == "deal"]
_want = round(m._percentile([550.0 + 10 * i for i in range(8)] + [450.0], 25), 2)   # the new ask is in the pool too
ok("reference = US/CA asks only (overseas item-only asks ignored)", _d and _d[0][2].get("market_price") == _want)
ok("...so a real US deal is flagged", _d and _d[0][2].get("is_deal") is True)
_r = _scan(_cfg(dict(_rw, reference_override={"ungraded": 100})), _rc,
           {"REF": [L("hp1", "$60.00", 60.0, title="Luffy ST10-006 Dallas HP"),
                    L("nm1", "$60.00", 60.0, title="Luffy ST10-006 Dallas NM")]})
ok("a played (HP) raw copy doesn't alert at all (owner's choice 2026-10-18)", [x for x in _r if x[1] == "hp1"] == [])
ok("clean copy at the same price is a deal", [x[2].get("is_deal") for x in _r if x[1] == "nm1"] == [True])
_r = _scan(_cfg(dict(_rw, name="REF2", reference_override={"ungraded": 100}, exclude_played=False)), _rc,
           {"REF2": [L("hp2", "$60.00", 60.0, title="Luffy ST10-006 Dallas HP")]})
_r = _scan(_cfg(dict(_rw, name="REF2", reference_override={"ungraded": 100}, exclude_played=False)), _rc,
           {"REF2": [L("hp2", "$60.00", 60.0, title="Luffy ST10-006 Dallas HP"),
                     L("hp3", "$60.00", 60.0, title="Luffy ST10-006 Dallas Moderately Played")]})
ok("...a watch can opt back in: then it alerts, but is never tagged a deal",
   [(x[1], x[2].get("is_deal")) for x in _r] == [("hp3", False)])
_r = _scan(_cfg(dict(_rw, name="REF3", grades=["psa10"])), _rc,
           {"REF3": [L("s1", "$900.00", 900.0, title="Luffy ST10-006 Dallas PSA 10 damaged case")]})
_r = _scan(_cfg(dict(_rw, name="REF3", grades=["psa10"])), _rc,
           {"REF3": [L("s1", "$900.00", 900.0, title="Luffy ST10-006 Dallas PSA 10 damaged case"),
                     L("s2", "$950.00", 950.0, title="Luffy ST10-006 Dallas PSA 10 cracked case damaged")]})
ok("slabs aren't gated on condition words (they describe the case)", [x[1] for x in _r] == ["s2"])
m.active_asking_reference = lambda *a, **k: {}

print("== query rotation + per-query silent baseline ==")
m.fetch_all = _REAL["fetch_all"]
_rotc = _db("rot")
_ROTP = {"A": [], "B": [], "C": []}
m.fetch_listings = lambda d, q, **k: [dict(x) for x in _ROTP.get(q, [])]
_rotw = {"name": "ROT", "queries": ["A", "B", "C"], "rotate_queries": True, "require": ["232/091"],
         "grades": ["psa10"], "language": "any"}
_rotcfg = _cfg(_rotw, max_queries_per_watch=2)
_decoy(_rotc, "ROT")                                          # existing watch -> migration: A,B already ran
_ROTP["A"] = [_PL("a1", 3000)]
_ROTP["B"] = [_PL("b1", 3000)]
_ROTP["C"] = [_PL("c_old1", 3000), _PL("c_old2", 3100)]       # C's backlog: never fetched before
m.meta_set(_rotc, "query_rot", "0")
ok("rot 0 [A,B]: legacy window, existing listings are new", sorted(x[1] for x in _scan(_rotcfg, _rotc)) == ["a1", "b1"])
ok("rot 1 [A,C]: C's first run seeds its backlog silently", _scan(_rotcfg, _rotc) == [])
_ROTP["B"].append(_PL("b2", 3000))
ok("rot 2 [A,B]: new on B alerts", [x[1] for x in _scan(_rotcfg, _rotc)] == ["b2"])
_ROTP["C"].append(_PL("c_new", 3000))
ok("rot 3 [A,C]: genuinely new on C now alerts", [x[1] for x in _scan(_rotcfg, _rotc)] == ["c_new"])
_rot2 = _db("rot2")
_rw2 = dict(_rotw, name="ROT2")
_decoy(_rot2, "ROT2")
_ROTP.update({"A": [], "B": [], "C": []})
m.meta_set(_rot2, "query_rot", "1")
_scan(_cfg(_rw2, max_queries_per_watch=2), _rot2)              # C's first run is BLOCKED ([])
_ROTP["C"] = [_PL("cb1", 3000), _PL("cb2", 3000)]
m.meta_set(_rot2, "query_rot", "1")
ok("a blocked first run keeps the query fresh (backlog still seeds silently)",
   _scan(_cfg(_rw2, max_queries_per_watch=2), _rot2) == [])
_fx = _db("fixed")
_fw = {"name": "FIX", "queries": ["A", "B", "C"], "require": ["232/091"], "grades": ["psa10"], "language": "any"}
_decoy(_fx, "FIX")
_ROTP.update({"A": [], "B": [], "C": [_PL("never", 3000)]})
for _i in range(3):
    _scan(_cfg(_fw, max_queries_per_watch=2), _fx)
ok("a watch without rotate_queries keeps the fixed window (C never searched)",
   _fx.execute("SELECT COUNT(*) FROM seen WHERE item_id='never'").fetchone()[0] == 0)
_ROTP.update({"A": [_PL("x_new", 3000)], "B": []})
_fw2 = dict(_fw, queries=["C", "A", "B"])                       # config reorder promotes C
ok("reordering queries seeds the promoted query's backlog, alerts only the truly new",
   [x[1] for x in _scan(_cfg(_fw2, max_queries_per_watch=2), _fx)] == ["x_new"])

_ne = _db("notify")
_ROTP.update({"A": [_PL("ne1", 3000)], "B": [_PL("ne2", 3000)], "C": []})
ok("--notify-existing still alerts a brand-new watch's existing listings",
   sorted(x[1] for x in _scan(_cfg(dict(_fw, name="NE"), max_queries_per_watch=2), _ne, notify_existing=True))
   == ["ne1", "ne2"])
_ROTP["A"].append(_PL("ne3", 3000))
ok("...and its next genuinely new listing alerts too",
   [x[1] for x in _scan(_cfg(dict(_fw, name="NE"), max_queries_per_watch=2), _ne)] == ["ne3"])

print("== off-query (soft-block) pages -> HEALTH DOWN on the first scan ==")
m.fetch_all = _REAL["fetch_all"]
m.fetch_listings = _REAL["fetch_listings"]
def _junk_page():
    lis = "".join(f'<li class="s-card"><a href="https://www.ebay.com/itm/{900000000000 + i}">'
                  f'<span class="s-card__title">Plants vs Zombies comic book issue {i}</span></a>'
                  f'<span class="s-card__price">$5.00</span><span>Located in United States</span></li>'
                  for i in range(20))
    return "<html><body><ul>" + lis + "</ul>" + ("x" * 70000) + "</body></html>"
class _JunkResp:
    status_code = 200
    text = _junk_page()
class _JunkSession:
    def get(self, *a, **k):
        return _JunkResp()
m.get_session = lambda d: _JunkSession()
_hc = _db("degraded")
_hws = [{"name": f"H{i}", "queries": [q], "require": [q.split()[0]], "grades": ["ungraded"]}
        for i, q in enumerate(["giratina 186/196", "rayquaza 194/203", "espeon 196", "lugia 9/111"])]
for _w in _hws:
    _decoy(_hc, _w["name"])
m.meta_set(_hc, "qdone:H0", "[]")        # H0's query has never run (not the migrated legacy window)
_scan(_cfg(*_hws), _hc)
ok("all-off-query scan -> HEALTH DOWN immediately", m.meta_get(_hc, "health") == "down")
ok("...and names the soft-block, not the filters", any("unrelated" in t for _, t in _N))
ok("off-query pages don't mark a query as run", m.meta_get(_hc, "qdone:H0") == "[]")

print("== validate_config catches silent misconfigurations ==")
_vw = lambda **k: {"scan_workers": 1, "watches": [{"name": "V", "queries": ["q"], "require": ["x"], "grades": ["ungraded"], **k}]}
_vc = lambda **k: " | ".join(m.validate_config(_vw(**k)))
ok("unknown language warned", "NO language filter" in _vc(language="englsh"))
ok("trailing-space language warned", "NO language filter" in _vc(language="English "))
ok("CJK-only require clause warned", "normalizes to ''" in _vc(require=["ゼニガメ"]))
ok("typo'd key warned", "unknown key 'exlude'" in _vc(exlude=["x"]))
ok("string min_price warned", "must be a number" in _vc(min_price="500"))
ok("exclude that kills the require warned", "contains an exclude term" in _vc(require=["dark dragonair"], exclude=["dark"]))
ok("price target under min_price warned",
   "can never fire" in _vc(min_price=500, price_alerts=[{"grade": "ungraded", "below": 400, "mention": "1"}]))
_nmd = {"price": 120, "title": ["sp"]}
ok("a malformed min_price_named is warned about", all("'min_price_named' must be" in _vc(**k) for k in (
    {"min_price": 300, "min_price_named": 120}, {"min_price": 300, "min_price_named": {"price": "120", "title": ["sp"]}},
    {"min_price": 300, "min_price_named": {"price": 120}}, {"min_price": 300, "min_price_named": {"price": 120, "title": "sp"}},
    {"min_price_named": _nmd})))
check("...a good one isn't, and a target between the two floors can fire",
      _vc(min_price=300, min_price_named=_nmd, price_alerts=[{"grade": "ungraded", "below": 200, "mention": "1"}]), "")
ok("missing name warned", any("missing 'name'" in w for w in m.validate_config(
    {"watches": [{"queries": ["q"], "require": ["x"], "grades": ["ungraded"]}]})))
ok("bad top-level number warned", any("top-level" in w for w in m.validate_config(
    {"scan_workers": 1, "price_drop_pct": "5%", "watches": [{"name": "V", "queries": ["q"], "require": ["x"], "grades": ["ungraded"]}]})))
ok("clean watch -> no warnings", m.validate_config(_vw()) == [])

for _k, _v in _sv.items():
    setattr(m, _k, _v)
m.time.sleep = _sv_sleep

print("== watchdog: cancelled/queued runs can't mask a crash or a stall ==")
import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("watchdog", os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), ".github", "watchdog.py"))
_wd = _ilu.module_from_spec(_spec); _spec.loader.exec_module(_wd)
_wd_real_discord = _wd.discord
import io as _io_mod
_wd.DB = os.path.join(_TMPD, "no_such.db")
_wd_msgs, _wd_mention, _wd_disp = [], [], []
_wd.discord = lambda msg, mention=True: (_wd_msgs.append(msg), _wd_mention.append(mention), True)[2]   # delivered
_wd.failed_steps = lambda rid: None      # unknown unless a test says otherwise
_wd.dispatch_monitor = lambda: (_wd_disp.append(1), True)[1]
def _ago(h):
    return (m.datetime.now(m.timezone.utc) - m.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
def _wdrun(runs):
    _wd.recent_runs = lambda: runs
    _wd_msgs.clear(); _wd_mention.clear(); _wd_disp.clear(); _wd.main(); return " ".join(_wd_msgs)
ok("failure behind a newer cancelled run is caught", "FAILED" in _wdrun([
    {"createdAt": _ago(0.1), "startedAt": _ago(0.1), "status": "queued", "conclusion": ""},
    {"createdAt": _ago(0.5), "startedAt": _ago(0.5), "status": "completed", "conclusion": "cancelled"},
    {"createdAt": _ago(1.0), "startedAt": _ago(1.0), "status": "completed", "conclusion": "failure"}]))
ok("a queued run that never starts doesn't count as alive", "No monitor run has been active" in _wdrun([
    {"createdAt": _ago(0.2), "startedAt": _ago(0.2), "status": "queued", "conclusion": ""},
    {"createdAt": _ago(8), "startedAt": _ago(8), "status": "completed", "conclusion": "success"}]))
ok("a long in-progress run is not stale", _wdrun([
    {"createdAt": _ago(5.5), "startedAt": _ago(5.5), "status": "in_progress", "conclusion": ""}]) == "")
ok("a run that waited in the queue then ran is judged by when it ENDED (no false stale)", _wdrun([
    {"createdAt": _ago(7), "startedAt": _ago(7), "updatedAt": _ago(0.1), "status": "completed",
     "conclusion": "success"}]) == "")
_TO_H = _wd.TIMEOUT_MINUTES / 60.0      # the job timeout, in hours (300 min since 2026-11-07)
ok("a job that hit timeout-minutes (reported 'cancelled') is flagged as hung", "job timeout" in _wdrun([
    {"createdAt": _ago(_TO_H + 1.0), "startedAt": _ago(_TO_H + 1.0), "updatedAt": _ago(0.8), "status": "completed",
     "conclusion": "cancelled"}]))
ok("healthy -> no alert", _wdrun([
    {"createdAt": _ago(0.3), "startedAt": _ago(0.3), "status": "in_progress", "conclusion": ""},
    {"createdAt": _ago(4), "startedAt": _ago(4), "status": "completed", "conclusion": "success"}]) == "")
_wd.job_minutes = lambda rid: 100.0      # it waited ~3h in the queue, then ran 100 min
ok("a long-QUEUED run cancelled by hand is not called a timeout", "job timeout" not in _wdrun([
    {"databaseId": 7, "createdAt": _ago(5), "startedAt": _ago(5), "updatedAt": _ago(0.8), "status": "completed",
     "conclusion": "cancelled"},
    {"createdAt": _ago(6), "startedAt": _ago(6), "updatedAt": _ago(4.5), "status": "completed", "conclusion": "success"}]))
_wd.job_minutes = lambda rid: _wd.TIMEOUT_MINUTES + 1.0
ok("...while one whose job really ran the whole timeout is", "job timeout" in _wdrun([
    {"databaseId": 7, "createdAt": _ago(_TO_H + 1.0), "startedAt": _ago(_TO_H + 1.0), "updatedAt": _ago(0.8),
     "status": "completed", "conclusion": "cancelled"}]))
_wd.discord = lambda msg, mention=True: False          # webhook deleted / Discord down
try:
    _wdrun([{"createdAt": _ago(1.0), "startedAt": _ago(1.0), "updatedAt": _ago(0.5), "status": "completed",
             "conclusion": "failure"}])
    _wd_code = 0
except SystemExit as e:
    _wd_code = e.code
check("an alert that can't be delivered fails the watchdog run (GitHub emails the owner)", _wd_code, 1)
_wd.discord = lambda msg, mention=True: (_wd_msgs.append(msg), _wd_mention.append(mention), True)[2]

print("== watchdog: Discord delivery + restarting a dropped requeue chain (2026-11-05) ==")
_sv_urlopen, _wd_req = _wd.urllib.request.urlopen, []
_sv_hook = os.environ.get("DISCORD_WEBHOOK_URL")
os.environ["DISCORD_WEBHOOK_URL"] = "https://discord.com/api/webhooks/1/test"
_wd.urllib.request.urlopen = lambda req, timeout=None: _wd_req.append(req)
ok("the alert is sent with a named User-Agent (Discord's Cloudflare 403s 'Python-urllib')",
   _wd_real_discord("x") is True
   and (_wd_req[-1].get_header("User-agent") or "").startswith("ebay-listing-monitor-watchdog"))
def _raise_1010(req, timeout=None):
    raise _wd.urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, _io_mod.BytesIO(b"error code: 1010"))
_wd.urllib.request.urlopen = _raise_1010
ok("...and a rejected send reports failure (the run then fails, so GitHub emails the owner)",
   _wd_real_discord("x") is False)
_wd.urllib.request.urlopen = _sv_urlopen
if _sv_hook is None:
    os.environ.pop("DISCORD_WEBHOOK_URL", None)
else:
    os.environ["DISCORD_WEBHOOK_URL"] = _sv_hook
_wd.failed_steps = lambda rid: ["Queue the next run"]
_r = _wdrun([{"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.5),
              "status": "completed", "conclusion": "failure"}])
ok("a run that failed only at 'Queue the next run' is a dropped chain, not a crash",
   "refused to queue" in _r and "crashing" not in _r)
ok("...the watchdog queues a new run and says so, without an @mention", _wd_disp == [1] and "Restarted" in _r
   and _wd_mention == [False])
ok("...but not when a run is already running again", _wdrun([
    {"createdAt": _ago(0.3), "startedAt": _ago(0.3), "status": "in_progress", "conclusion": ""},
    {"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.5),
     "status": "completed", "conclusion": "failure"}]) == "" and _wd_disp == [])
_wd.failed_steps = lambda rid: ["Run monitor (segment 2, ~105 min)"]
_r = _wdrun([{"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.5),
              "status": "completed", "conclusion": "failure"}])
ok("a crash while scanning is reported with its step, not restarted at once",
   "crashing (failed step: Run monitor (segment 2" in _r and _wd_disp == [] and _wd_mention == [True])
_r = _wdrun([{"databaseId": 9, "createdAt": _ago(10), "startedAt": _ago(10), "updatedAt": _ago(6),
              "status": "completed", "conclusion": "failure"}])
ok("...but after STALE_HOURS with nothing running it gets another try", _wd_disp == [1] and "another try" in _r)
_wd.failed_steps = lambda rid: None
_r = _wdrun([{"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.4),
              "status": "completed", "conclusion": "success"}])
ok("a successful run with no successor 24 min later: restarted", _wd_disp == [1] and "no next run was queued" in _r)
ok("...not while its successor may still be on its way (5 min)", _wdrun([
    {"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.08),
     "status": "completed", "conclusion": "success"}]) == "" and _wd_disp == [])
ok("...nor when one is queued behind the concurrency group", _wdrun([
    {"createdAt": _ago(0.3), "startedAt": _ago(0.3), "status": "pending", "conclusion": ""},
    {"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.4),
     "status": "completed", "conclusion": "success"}]) == "" and _wd_disp == [])
_wd.dispatch_monitor = lambda: (_wd_disp.append(1), False)[1]
_r = _wdrun([{"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.4),
              "status": "completed", "conclusion": "success"}])
ok("a restart GitHub refuses is an alert WITH the @mention", "Couldn't queue a new run" in _r and _wd_mention == [True])
_wd.dispatch_monitor = lambda: (_wd_disp.append(1), True)[1]
os.environ["WATCHDOG_TEST"] = "1"
try:
    _wdrun([])
    _wd_code = None
except SystemExit as e:
    _wd_code = e.code
os.environ.pop("WATCHDOG_TEST", None)
ok("a manual test_alert run only sends a test message (no @mention) and exits 0",
   _wd_code == 0 and "Test message" in " ".join(_wd_msgs) and _wd_mention == [False])
# 2026-11-07 review: disabling monitor.yml (the documented way to STOP the monitor) kept the
# watchdog alerting with @mentions every few hours; a git outage at the persist was a "crash".
_sv_wfs = _wd.workflow_state
_wd.workflow_state = lambda: "disabled_manually"
ok("a disabled monitor workflow (stopped on purpose) is neither alerted nor restarted", _wdrun([
    {"databaseId": 9, "createdAt": _ago(30), "startedAt": _ago(30), "updatedAt": _ago(29),
     "status": "completed", "conclusion": "success"}]) == "" and _wd_disp == [])
_wd.workflow_state = lambda: "disabled_inactivity"
ok("...but GitHub's own inactivity disable is reported", "inactivity" in _wdrun([
    {"createdAt": _ago(0.3), "startedAt": _ago(0.3), "status": "in_progress", "conclusion": ""}]))
_wd.workflow_state = lambda: "active"
_wd.failed_steps = lambda rid: ["Persist seen listings (segment 1)"]
_r = _wdrun([{"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.5),
              "status": "completed", "conclusion": "failure"}])
ok("a run that failed only at its persist step is restarted at once (not 'crashing', no 5 h wait)",
   _wd_disp == [1] and "crashing" not in _r and "may not have been saved" in _r)
_wd.failed_steps = lambda rid: None
# 2026-11-09: a committed health DOWN is the running monitor's to report (it re-sends it daily);
# the watchdog repeated it 3.5 h after the monitor's own notice. Raised only with no run alive.
import sqlite3 as _sq3
_hdb = os.path.join(_TMPD, "wd_health.db")
_hc = _sq3.connect(_hdb)
_hc.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
_hc.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)",
                [("health", "down"), ("health_down_at", "2026-11-10T00:10:23+00:00")])
_hc.commit(); _hc.close()
_sv_wd_db, _wd.DB = _wd.DB, _hdb
ok("a committed health DOWN isn't repeated while a monitor run is active", _wdrun([
    {"createdAt": _ago(0.3), "startedAt": _ago(0.3), "status": "in_progress", "conclusion": ""}]) == "")
ok("...but is raised (with its start time) when no monitor run is alive", "since 2026-11-10 00:10" in _wdrun([
    {"databaseId": 9, "createdAt": _ago(4), "startedAt": _ago(4), "updatedAt": _ago(0.1),
     "status": "completed", "conclusion": "success"}]))
_wd.DB = _sv_wd_db
_wd.workflow_state = _sv_wfs

# ==========================================================================
# Runner geography (HEALTH DOWN from a mexicocentral runner) + critic fixes
# ==========================================================================
_sv2 = {k: getattr(m, k) for k in ("fetch_all", "get_market_prices", "active_asking_reference",
                                    "send_discord", "send_simple_discord")}
_sv2_sleep = m.time.sleep
m.time.sleep = lambda s: None
_X2, _N2 = [], []
m.send_discord = lambda url, name, lst, grade, **k: _X2.append((k.get("event", "new"), lst["item_id"], k))
m.send_simple_discord = lambda url, title, text, color, **k: _N2.append((title, text))
m.get_market_prices = lambda *a, **k: {}
m.active_asking_reference = lambda *a, **k: {}

def _db2(tag, ask="2"):
    p = os.path.join(_TMPD, f"ebay_test2_{tag}.db")
    if os.path.exists(p):
        os.remove(p)
    m.DB_PATH = p
    c = m.db_connect()
    m.meta_set(c, "ask_baseline_done", ask)
    m.meta_set(c, "pa_baseline_done", "1"); m.meta_set(c, "cgc10_baseline_done", "1")
    m.meta_set(c, "health", "ok")
    return c

def _scan2(cfg, c, fixtures, **kw):
    m.fetch_all = lambda d, w, **k: [dict(x) for x in fixtures.get(w["name"], [])]
    _X2.clear(); _N2.clear()
    m.scan_once(cfg, c, **kw)
    return list(_X2)

def _cfg2(*watches, **top):
    return {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
            "min_request_interval_seconds": 0, "watches": list(watches), **top}

print("== a persistently failing watch can't hold the ask re-baseline open for everyone ==")
_ac = _db2("askbl", ask="1")                     # production state before the v2 bump
_abad = {"name": "BAD", "require": ["op05-119"], "grades": ["ungraded"], "min_price": "50"}
_agood = {"name": "GOOD", "require": ["op05-119"], "grades": ["ungraded"],
          "reference_override": {"ungraded": 90}}
_acfg = _cfg2(_abad, _agood)
_afx = {"BAD": [L("b1", "$60.00", 60.0)], "GOOD": [L("g1", "$85.00", 85.0)]}
_scan2(_acfg, _ac, _afx)                          # BAD raises; GOOD seeds g1 (85 vs 90: not a deal) + baselines
ok("the bad watch really errors", any("Watch error" in t for t, _ in _N2))
_afx["GOOD"] = [L("g1", "$80.90", 80.9)]           # cut by 4.8% (no "drop"): now under 90 - 10% = a real crossing
_r = _scan2(_acfg, _ac, _afx)
ok("healthy watch still gets below-market pings while another watch errors",
   [(x[0], x[1]) for x in _r] == [("below_market", "g1")])
ok("global ask baseline stays pending while the bad watch errors", m.meta_get(_ac, "ask_baseline_done") == "1")
ok("...but GOOD's own baseline is done", m.meta_get(_ac, "ask_bl:GOOD") == m.ASK_BASELINE_VERSION)

print("== changing a watch's matching rules seeds the newly matching backlog silently ==")
_fc = _db2("fltsig")
_fw = {"name": "FLT", "require": ["op05-119"], "grades": ["ungraded"]}
_fcfg = _cfg2(_fw)
_decoy_t = L("d0", "$10.00", 10.0)
_scan2(_fcfg, _fc, {"FLT": [_decoy_t]})                           # first run: seeds, records the signature
_old_backlog = L("bk1", "$60.00", 60.0, title="Monkey D Luffy #119 Awakening of the New Era Manga")
ok("a listing the old rules don't match is not alerted", _scan2(_fcfg, _fc, {"FLT": [_decoy_t, _old_backlog]}) == [])
_fw.pop("require"); _fw["match_any"] = [["op05-119"], ["luffy", "119", "awakening of the new era"]]
ok("broadened rules: the already-listed backlog is seeded silently",
   _scan2(_fcfg, _fc, {"FLT": [_decoy_t, _old_backlog]}) == [])
_new_one = L("nw1", "$70.00", 70.0, title="Luffy 119 Awakening of the New Era Manga Alt Art")
ok("...and the next genuinely new listing alerts",
   [x[1] for x in _scan2(_fcfg, _fc, {"FLT": [_decoy_t, _old_backlog, _new_one]})] == ["nw1"])
_mc2 = _db2("fltmig")
_mw2 = {"name": "MIG", "require": ["op05-119"], "grades": ["ungraded"]}
_mc2.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,below_alerted,price_alerted)"
             " VALUES('MIG','old','ungraded','2026-01-01T00:00:00',9,'$9','2026-09-01',0,0)"); _mc2.commit()
ok("first deploy (no stored signature) just records it: new listings still alert",
   [x[1] for x in _scan2(_cfg2(_mw2), _mc2, {"MIG": [L("m1", "$50.00", 50.0)]})] == ["m1"])

print("== a zero-match scan says WHY (runner geography vs filters) ==")
_gc = _db2("geo")
_gws = [{"name": f"G{i}", "require": ["op05-119"], "grades": ["ungraded"]} for i in range(3)]
_mx = {f"G{i}": [{**L(f"x{i}{j}", "MXN $1,000.00", 1000.0), "location": "Mexico", "currency": "MXN"}
                 for j in range(5)] for i in range(3)}
for _i in range(3):
    _scan2(_cfg2(*_gws), _gc, _mx)
_down = [t for tt, t in _N2 if "health" in tt.lower()]
ok("HEALTH DOWN after 3 zero-match scans", m.meta_get(_gc, "health") == "down" and _down)
ok("...and the alert names the region gate + the foreign locations/currency",
   _down and "region:OTHER 15" in _down[0] and "Mexico" in _down[0] and "MXN" in _down[0])
ok("LAST_SCAN marks the full scan broken", m.LAST_SCAN.get("broken") is True)
_scan2(_cfg2(*_gws), _gc, {"G0": [L("ok1", "$50.00", 50.0)]})
ok("a matching scan clears the broken verdict", m.LAST_SCAN.get("broken") is False)

print("== runner egress check ==")
class _TR:
    def __init__(self, t): self.text = t
_sv_get = m.requests.get
m.requests.get = lambda *a, **k: _TR("fl=1\nip=1.2.3.4\nloc=MX\ntls=TLSv1.3\n")
check("egress country parsed from Cloudflare trace", m.egress_country(), "MX")
def _boom(*a, **k):
    raise m.requests.ConnectionError("offline")
m.requests.get = _boom
check("egress check failure -> unknown (never blocks scanning)", m.egress_country(), None)
m.requests.get = _sv_get

print("== CI loop rerolls onto a fresh runner (bounded) ==")
_sv_main = {k: getattr(m, k) for k in ("load_config", "enable_file_logging", "validate_config",
                                        "egress_country", "scan_once")}
_sv_mono, _sv_argv = m.time.monotonic, sys.argv
_clock = [1000.0]
m.time.monotonic = lambda: _clock[0]
m.time.sleep = lambda s: _clock.__setitem__(0, _clock[0] + s)
m.enable_file_logging = lambda: None
m.validate_config = lambda cfg: []
m.load_config = lambda: {"poll_interval_seconds": 300, "priority_interval_seconds": 120,
                         "discord_webhook_url": "https://discord.test/wh", "watches": [
    {"name": "P", "require": ["x"], "grades": ["ungraded"], "priority": True}]}
_rdb = os.path.join(_TMPD, "ebay_test_reroll.db")
if os.path.exists(_rdb):
    os.remove(_rdb)
m.DB_PATH = _rdb
_scans = []
def _fake_scan(cfg, conn, broken=False, **k):
    _scans.append(k.get("full_scan", True))
    _clock[0] += 60
    if k.get("full_scan", True):
        m.LAST_SCAN.update(broken=_BROKEN[0], scraped=100, matched=0 if _BROKEN[0] else 5, diag="d")
    return 0
_BROKEN = [False]
m.scan_once = _fake_scan
def _run_main(egress):
    m.egress_country = lambda: egress
    sys.argv = ["ebay_monitor.py", "--loop-for-minutes", "30", "--reroll-exit"]
    _scans.clear()
    try:
        m.main()
        return 0
    except SystemExit as e:
        return e.code
def _streak():
    _c = m.db_connect()
    return json.loads(m.meta_get(_c, "reroll_state", "") or "{}").get("streak", 0)
check("non-US egress -> exit 75 before scanning", (_run_main("MX"), len(_scans)), (75, 0))
check("...and the reroll is recorded", _streak(), 1)
_run_main("MX"); _run_main("MX")
check("budget exhausted after 3 rerolls -> scans anyway (no endless requeue)", (_run_main("MX"), _scans[:1]), (0, [True]))
_BROKEN[0] = False
_run_main("US")
check("a healthy full scan resets the reroll budget", _streak(), 0)
_BROKEN[0] = True
_code = _run_main("US")
check("US egress but 2 consecutive broken full scans -> exit 75", (_code, _scans.count(True)), (75, 2))
_BROKEN[0] = False
check("unknown egress (check failed) scans normally", _run_main(None), 0)
for _k, _v in _sv_main.items():
    setattr(m, _k, _v)
m.time.monotonic, sys.argv = _sv_mono, _sv_argv
m.time.sleep = lambda s: None

print("== CI loop: crashing scans are reported, and fail the run ==")
_sv_crash = {k: getattr(m, k) for k in ("load_config", "enable_file_logging", "validate_config",
                                         "egress_country", "scan_once", "send_simple_discord")}
_sv_mono_c, _sv_argv_c, _sv_sleep_c = m.time.monotonic, sys.argv, m.time.sleep
_cclock = [5000.0]
m.time.monotonic = lambda: _cclock[0]
m.time.sleep = lambda s: _cclock.__setitem__(0, _cclock[0] + s)
m.enable_file_logging = lambda: None
m.validate_config = lambda cfg: []
m.egress_country = lambda: "US"
m.load_config = lambda: {"poll_interval_seconds": 60, "discord_webhook_url": "https://discord.test/wh",
                         "watches": [{"name": "R", "require": ["x"], "grades": ["ungraded"]}]}
_crash_notes = []
m.send_simple_discord = lambda url, title, text, color, **k: _crash_notes.append(title)
def _crash_scan(cfg, conn, **k):
    _cclock[0] += 60
    raise ValueError("could not convert string to float: '5%'")
m.scan_once = _crash_scan
sys.argv = ["ebay_monitor.py", "--loop-for-minutes", "10"]
try:
    m.main()
    _crash_code = 0
except SystemExit as e:
    _crash_code = e.code
check("every full pass raising -> the run exits 1 (not green + requeued)", _crash_code, 1)
check("...after ONE 'scans failing' notice", _crash_notes, ["⚠️ eBay monitor: scans failing"])
def _dead_scan(cfg, conn, **k):
    _cclock[0] += 60
    m.WEBHOOK_DEAD["status"] = 404
m.scan_once = _dead_scan
try:
    m.main()
    _dead_code = 0
except SystemExit as e:
    _dead_code = e.code
check("Discord rejecting the webhook stops the loop with exit 1", _dead_code, 1)
m.WEBHOOK_DEAD["status"] = None
# 2026-11-07 review: with poll_interval_seconds 0 a pass that raises AT ONCE re-ran back to back
# (tens of thousands of failed passes a second); it must back off.
m.load_config = lambda: {"poll_interval_seconds": 0, "discord_webhook_url": "https://discord.test/wh",
                         "watches": [{"name": "R", "require": ["x"], "grades": ["ungraded"]}]}
_fast_fails = [0]
def _instant_crash(cfg, conn, **k):        # raises without the clock moving
    _fast_fails[0] += 1
    if _fast_fails[0] > 1000:
        raise SystemExit(99)               # the old tight loop: stop the test instead of hanging
    raise ValueError("could not convert string to float: '5%'")
m.scan_once = _instant_crash
try:
    m.main()
    _ff_code = 0
except SystemExit as e:
    _ff_code = e.code
ok("an instantly-failing pass backs off (a handful of tries in 10 min, not a spin)",
   _ff_code == 1 and _fast_fails[0] <= 12)
# no webhook in CI: every alert would be recorded as sent and nobody told -> refuse to scan
_sv_env_hook = os.environ.pop("DISCORD_WEBHOOK_URL", None)
m.load_config = lambda: {"poll_interval_seconds": 60, "discord_webhook_url": "",
                         "watches": [{"name": "R", "require": ["x"], "grades": ["ungraded"]}]}
_nohook_scans = []
m.scan_once = lambda cfg, conn, **k: _nohook_scans.append(1)
try:
    m.main()
    _nh_code = 0
except SystemExit as e:
    _nh_code = e.code
if _sv_env_hook is not None:
    os.environ["DISCORD_WEBHOOK_URL"] = _sv_env_hook
check("no webhook configured in CI -> exit 1 before scanning", (_nh_code, len(_nohook_scans)), (1, 0))
# 2026-11-09: while eBay refuses every search the loop runs one probe pass every 15 min (it would
# otherwise spin through passes whose searches are all skipped) and never rerolls (a fresh runner
# doesn't help: eBay refused the monitor from GitHub and from a home connection alike)
m.load_config = lambda: {"poll_interval_seconds": 0, "discord_webhook_url": "https://discord.test/wh",
                         "watches": [{"name": "R", "require": ["x"], "grades": ["ungraded"]}]}
_p11 = []
def _blocked_scan(cfg, conn, **k):
    _p11.append(round(_cclock[0]))
    _cclock[0] += 5
    m.EBAY_BLOCK.update(since=m.datetime.now(m.timezone.utc), next_probe=_cclock[0] + m.BLOCK_PROBE_SECONDS)
    m.LAST_SCAN.update(broken=True, blocked=True, scraped=0, matched=0, errored=False)
    return 0
m.scan_once = _blocked_scan
m.egress_country = lambda: "US"
sys.argv = ["ebay_monitor.py", "--loop-for-minutes", "60", "--reroll-exit"]
try:
    m.main()
    _b11_code = 0
except SystemExit as e:
    _b11_code = e.code
check("blocked: one probe pass per 15 min (4 in an hour, not hundreds) and no reroll (exit 0, not 75)",
      (len(_p11), _b11_code), (4, 0))
m.EBAY_BLOCK.update(fails=0, since=None, next_probe=0.0)
sys.argv = ["ebay_monitor.py", "--loop-for-minutes", "10"]
for _k, _v in _sv_crash.items():
    setattr(m, _k, _v)
m.time.monotonic, sys.argv, m.time.sleep = _sv_mono_c, _sv_argv_c, _sv_sleep_c

print("== CI loop runs due sweeps between full passes ==")
_sv_tl = {k: getattr(m, k) for k in ("load_config", "enable_file_logging", "validate_config",
                                      "egress_country", "scan_once")}
_sv_mono_t, _sv_argv_t, _sv_sleep_t = m.time.monotonic, sys.argv, m.time.sleep
_tclock, _tlog = [2000.0], []
m.time.monotonic = lambda: _tclock[0]
m.time.sleep = lambda s: _tclock.__setitem__(0, _tclock[0] + s)
m.enable_file_logging = lambda: None
m.validate_config = lambda cfg: []
m.egress_country = lambda: "US"
_tl_cfg = {"poll_interval_seconds": 300, "sweep_interval_seconds": 60,
           "discord_webhook_url": "https://discord.test/wh", "watches": [
    {"name": "A", "require": ["x"], "grades": ["ungraded"]}],
    "sweeps": [{"query": "x (a,b)", "watches": ["A"]}]}
m.load_config = lambda: json.loads(json.dumps(_tl_cfg))
def _tl_scan(cfg, conn, **k):
    kind = "tasks" if k.get("tasks_only") else ("full" if k.get("full_scan", True) else "prio")
    _tlog.append((kind, round(_tclock[0] - 2000)))
    _tclock[0] += 100 if kind == "full" else 5
    for t in m.scan_tasks(cfg):
        m.TASK_CLOCK[t["key"]] = _tclock[0]      # a full pass runs its due tasks inside too
    return 0
m.scan_once = _tl_scan
sys.argv = ["ebay_monitor.py", "--loop-for-minutes", "20"]
m.main()
check("sweeps run every ~60 s between full passes (which come every pass + 300 s)", _tlog[:8],
      [("full", 0), ("tasks", 160), ("tasks", 225), ("tasks", 290), ("tasks", 355), ("full", 400),
       ("tasks", 560), ("tasks", 625)])
for _k, _v in _sv_tl.items():
    setattr(m, _k, _v)
m.time.monotonic, sys.argv, m.time.sleep = _sv_mono_t, _sv_argv_t, _sv_sleep_t
m.TASK_CLOCK.clear()

print("== CI loop sleeps only until the next pass is due (no fixed tick) ==")
_sv_loop = {k: getattr(m, k) for k in ("load_config", "enable_file_logging", "validate_config",
                                        "egress_country", "scan_once")}
_sv_mono, _sv_argv, _sv_sleep = m.time.monotonic, sys.argv, m.time.sleep
_clock = [1000.0]
_sleeps, _log = [], []
m.time.monotonic = lambda: _clock[0]
def _sl(s):
    _sleeps.append(round(s, 1))
    _clock[0] += s
m.time.sleep = _sl
m.enable_file_logging = lambda: None
m.validate_config = lambda cfg: []
m.egress_country = lambda: "US"
m.load_config = lambda: {"poll_interval_seconds": 30, "priority_interval_seconds": 60,
                         "discord_webhook_url": "https://discord.test/wh", "watches": [
    {"name": "P", "require": ["x"], "grades": ["ungraded"], "priority": True},
    {"name": "R", "require": ["x"], "grades": ["ungraded"]}]}
def _fake_scan2(cfg, conn, **k):
    full = k.get("full_scan", True)
    _log.append(("full" if full else "prio", _clock[0]))
    _clock[0] += 200 if full else 20
    if full:
        m.PRIO_CLOCK["at"] = _clock[0] - 50     # its last priority round ended 50s before the pass
    return 0
m.scan_once = _fake_scan2
sys.argv = ["ebay_monitor.py", "--loop-for-minutes", "12"]
m.main()
check("passes run back to back, a priority pass in each gap",
      _log, [("full", 1000), ("prio", 1210), ("full", 1230), ("prio", 1440), ("full", 1460), ("prio", 1670)])
check("...sleeping only until each is due", _sleeps, [10.0, 0.0, 10.0, 0.0, 10.0])
for _k, _v in _sv_loop.items():
    setattr(m, _k, _v)
m.time.monotonic, sys.argv, m.time.sleep = _sv_mono, _sv_argv, _sv_sleep
m.PRIO_CLOCK["at"] = None

print("== market notice tells the truth (deals fall back to asking prices) ==")
_nc = _db2("notice")
m.meta_set(_nc, "market_circuit", json.dumps({"fails": 3, "until": (m.datetime.now(m.timezone.utc)
                                                                     + m.timedelta(hours=5)).isoformat()}))
m.meta_set(_nc, "market_notice", "sent")         # a user who already got the old wording
_nw = {"name": "N", "require": ["op05-119"], "grades": ["ungraded"]}
_scan2(_cfg2(_nw), _nc, {"N": [L("n1", "$50.00", 50.0)]})
ok("old 'paused' notice is corrected once", [t for t, _ in _N2 if "Sold comps" in t] == ["ℹ️ Sold comps unavailable — deals use asking prices"])
_scan2(_cfg2(_nw), _nc, {"N": [L("n1", "$50.00", 50.0)]})
ok("...and not repeated", not any("Sold comps" in t for t, _ in _N2))
# 2026-11-07 review: a cooldown that merely LAPSED (no sold fetch succeeded) was announced as
# "readable again", and the next pass re-sent "unavailable".
m.meta_set(_nc, "market_circuit", json.dumps({"fails": 3, "until": (m.datetime.now(m.timezone.utc)
                                                                     - m.timedelta(minutes=1)).isoformat()}))
_scan2(_cfg2(_nw), _nc, {"N": [L("n1", "$50.00", 50.0)]})
ok("a lapsed sold cooldown with no successful fetch is not announced as recovered",
   not any("readable again" in t for t, _ in _N2))
m.meta_set(_nc, "market_circuit", json.dumps({"fails": 0, "until": None}))   # a sold fetch worked
_scan2(_cfg2(_nw), _nc, {"N": [L("n1", "$50.00", 50.0)]})
ok("...a real successful fetch is", any("readable again" in t for t, _ in _N2))

for _k, _v in _sv2.items():
    setattr(m, _k, _v)
m.time.sleep = _sv2_sleep

# ==========================================================================
# Diff-review fixes: blind scans can't use up one-time baselines, etc.
# ==========================================================================
print("== gold labels / raw wordings / plush ==")
check("BGS Gold Pristine 10 -> bgs10", m.classify_grade("Luffy ST26-005 SP OP15 BGS Gold Pristine 10"), "bgs10")
check("BGS Gold Label 9.5 -> bgs9.5", m.classify_grade("Luffy ST26-005 SP BGS Gold Label 9.5"), "bgs9.5")
check("CGC Gold Label Pristine 10 -> cgc10", m.classify_grade("Mew ex CGC Gold Label Pristine 10"), "cgc10")
check("BGS Gold Label 10 candidate -> ungraded", m.classify_grade("Mew ex raw BGS Gold Label 10 candidate"), "ungraded")
check("Gold Star BGS 9 stays other_graded", m.classify_grade("Rayquaza Gold Star BGS 9"), "other_graded")
for _t in ("Giratina V 186/196 NM Non Graded", "Charizard Not Yet Graded", "Charizard Pre Graded",
           "Worth Getting Graded", "Charizard Not Professionally Graded", "Mew ex Raw Gem Mint 10/10",
           "Giratina Holo Rare Gem Mint 10/127", "Charizard Gem Mint 10 centering"):
    check(f"raw wording stays ungraded: {_t[-26:]}", m.classify_grade(_t), "ungraded")
check("'Professionally Graded 9 Mint' is still a slab", m.classify_grade("Charizard Professionally Graded 9 Mint"),
      "other_graded")
ok("'plus hard case' is not a plush", m.matches_filters(
    "Rayquaza V Alt Art 194/203 Evolving Skies NM - penny sleeve plus hard case", ["rayquaza", "194/203"], []))
ok("a plush toy is excluded", not m.matches_filters("Mew ex 232/091 Plush toy", ["232/091"], []))
ok("a plushie is excluded", not m.matches_filters("Mew 232/091 plushie", ["232/091"], []))

print("== 2026-11-07 matching review ==")
_vmax = [["rayquaza", "vmax", "218/203"]]
ok("'... Not the VMAX 218/203' on a Rayquaza V is not the VMAX", not m.matches_filters(
    "Rayquaza V Alt Art 194/203 Evolving Skies PSA 10 - Not the VMAX 218/203", [], [], _vmax))
ok("...while the V's own number still matches the V", m.matches_filters(
    "Rayquaza V Alt Art 194/203 Evolving Skies PSA 10 - Not the VMAX 218/203", [], [], [["rayquaza", "194/203"]]))
ok("'(Not SM240 Promo)' is not the SM240", not m.matches_filters(
    "Espeon & Deoxys GX 72/236 Unified Minds PSA 10 (Not SM240 Promo)", [], [], [["espeon", "sm240"]]))
ok("'VS 091/141' is the Pokemon VS set, not 'versus' (30 of 30 real titles)", m.matches_filters(
    "Pokemon Karen's Umbreon Holo Vs 091/141 1st Edition Japanese PSA 10", ["091/141"], []))
ok("'English NOT Japanese ... 232/091' keeps its number", m.matches_filters(
    "English NOT Japanese Mew ex 232/091 Paldean Fates SIR", ["232/091"], []))
ok("'English NOT German' isn't dropped by a 'german' exclude", m.matches_filters(
    "Espeon 1/75 Neo Discovery Holo Rare English NOT German", ["espeon", "1/75"], ["german"]))
ok("...a German print still is", not m.matches_filters("Espeon 1/75 Neo Discovery Holo German", ["espeon", "1/75"], ["german"]))
ok("a bare-string 'require' is ONE clause, not its letters", not m.matches_filters(
    "Pikachu 160/159 Crown Zenith 2010 promo", "op01-001", []) and m.matches_filters("Luffy OP01-001 Leader", "op01-001", []))
ok("accents fold: 'Française' meets a 'francais' exclude", not m.matches_filters(
    "Mew ex 232/091 Destinées de Paldea PSA 10 Version Française", ["232/091"], ["francais"]))
check("'NOT ENGLISH' is a foreign print", m.title_language("Rayquaza VMAX 218/203 Alt Art PSA 10 *NOT ENGLISH*"), "foreign")
check("'Non-English Print' too", m.title_language("Mew ex 232/091 Paldean Fates SIR PSA 10 Non-English Print"), "foreign")
check("'Version Française' is an EU print", m.title_language("Mew ex 232/091 PSA 10 Version Française"), "eu")
check("'English NOT Japanese' stays English", m.title_language("Mew ex 232/091 English NOT Japanese"), "english")
ok("a fake that says so is excluded everywhere (replica / fan made / custom slab)", not any(
    m.matches_filters(t, ["105/086"], []) for t in ("Oshawott 105/086 IR PSA 10 Replica Slab",
                                                     "Oshawott 105/086 IR Fan Made PSA 10", "Oshawott 105/086 Custom Slab")))
ok("...but 'No Customs Fees' is not a fake", m.matches_filters("Oshawott 105/086 IR NM No Customs Fees", ["105/086"], []))
ok("a price RANGE ('$0.99 to $899.99') is never a target price", m.is_price_range("$0.99 to $899.99")
   and not m.is_price_range("$899.99"))
check("parse_price: a comma before the first digit doesn't raise", m.parse_price("See price, $12.99")[1], 12.99)
_feb = m._parse_listed_at("Feb-29 10:00", now=m.datetime(2025, 3, 1, tzinfo=m.timezone.utc))
ok("'Feb-29' seen in a non-leap year is last leap year's (not None)", _feb is not None and _feb.year == 2024)
_tw = {"name": "TY", "queries": ["q"], "require": ["x"], "grades": ["psa10"], "min_price": "$300",
       "price_alerts": [{"grade": "psa10", "below": 500, "mention": "1"}]}
ok("a typo'd min_price ('$300') skips that watch's price band instead of crashing every scan",
   [t["kind"] for t in m.scan_tasks({"price_band_interval_seconds": 600, "watches": [_tw]})] == [])
_vs = m.validate_config({"watches": [{"name": "S", "queries": ["q"], "require": "op01-001", "grades": ["ungraded"]},
                                     {"name": "S2", "queries": ["q"], "match_any": ["lugia", "neo genesis"],
                                      "grades": ["ungraded"], "price_band_floor": "1,000"}]})
ok("validate_config flags a string 'require', string signatures and a non-numeric price_band_floor",
   any("'require' is a string" in w for w in _vs) and any("'match_any' must be a list" in w for w in _vs)
   and any("price_band_floor" in w for w in _vs))
ok("MATCHER_VERSION is part of every watch's rules signature (a matcher code change re-baselines)",
   bool(m.MATCHER_VERSION))

_sv3 = {k: getattr(m, k) for k in ("fetch_all", "fetch_listings", "get_market_prices", "active_asking_reference",
                                    "send_discord", "send_simple_discord", "get_session")}
_sv3_sleep = m.time.sleep
m.time.sleep = lambda s: None
_X3, _N3 = [], []
m.send_discord = lambda url, name, lst, grade, **k: _X3.append((k.get("event", "new"), lst["item_id"], k))
m.send_simple_discord = lambda url, title, text, color, **k: _N3.append((title, text))
m.get_market_prices = lambda *a, **k: {}
m.active_asking_reference = lambda *a, **k: {}

def _db3(tag, **meta):
    p = os.path.join(_TMPD, f"ebay_test3_{tag}.db")
    if os.path.exists(p):
        os.remove(p)
    m.DB_PATH = p
    c = m.db_connect()
    base = {"ask_baseline_done": m.ASK_BASELINE_VERSION, "pa_baseline_done": "1", "cgc10_baseline_done": "1",
            "health": "ok"}
    base.update(meta)
    for k, v in base.items():
        m.meta_set(c, k, v)
    return c

def _scan3(cfg, c, fixtures, **kw):
    m.fetch_all = lambda d, w, **k: [dict(x) for x in fixtures.get(w["name"], [])]
    _X3.clear(); _N3.clear()
    m.scan_once(cfg, c, **kw)
    return list(_X3)

def _cfg3(*watches, **top):
    return {"discord_webhook_url": "https://discord.test/wh", "ebay_domain": "www.ebay.com",
            "min_request_interval_seconds": 0, "watches": list(watches), **top}

def _mxify(lsts):
    return [{**x, "location": "Mexico"} for x in lsts]

print("== a blind (foreign-runner) scan can't use up one-time baselines ==")
_W1 = {"name": "NEWW", "require": ["op05-119"], "grades": ["ungraded"]}
_W2 = {"name": "OTHER", "require": ["st26-005"], "grades": ["ungraded"]}
_backlog = [L(f"b{i}", "$50.00", 50.0) for i in range(6)]
_other = [L(f"o{i}", "$60.00", 60.0, title="Luffy ST26-005 SP") for i in range(3)]
_bc3 = _db3("blindseed")
_scan3(_cfg3(_W1, _W2), _bc3, {"NEWW": _mxify(_backlog), "OTHER": _mxify(_other)})   # blind first scan
ok("blind first scan leaves a new watch's first-run seed pending", m.meta_get(_bc3, "seeded:NEWW") != "1")
ok("...so the first healthy scan seeds its backlog silently (no flood)",
   _scan3(_cfg3(_W1, _W2), _bc3, {"NEWW": _backlog, "OTHER": _other}) == [])
ok("...and later genuinely new listings alert",
   [x[1] for x in _scan3(_cfg3(_W1, _W2), _bc3, {"NEWW": _backlog + [L("nn", "$55.00", 55.0)], "OTHER": _other})] == ["nn"])

def _seen_row(c, watch, iid, price, grade="ungraded"):
    c.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,below_alerted,price_alerted)"
              " VALUES(?,?,?,'2026-01-01T00:00:00',?,?,?,0,0)",
              (watch, iid, grade, price, f"${price}", m.datetime.now(m.timezone.utc).date().isoformat()))
    c.commit()

_ab3 = _db3("blindask", ask_baseline_done="1")      # a DB that predates the v2 re-baseline
_A1 = {"name": "A1", "require": ["op05-119"], "grades": ["ungraded"], "reference_override": {"ungraded": 100}}
_A2 = {"name": "A2", "require": ["st26-005"], "grades": ["ungraded"]}
_seen_row(_ab3, "A1", "a1", 85.0)                   # 85 vs ref 100: a v2 "below asking" on an OLD listing
for _o in _other:
    _seen_row(_ab3, "A2", _o["item_id"], 60.0)
_afx3 = {"A1": [L("a1", "$85.00", 85.0)], "A2": _other}
_scan3(_cfg3(_A1, _A2), _ab3, {"A1": _mxify(_afx3["A1"]), "A2": _mxify(_other)})   # blind first deploy scan
ok("a blind scan doesn't retire the ask re-baseline", m.meta_get(_ab3, "ask_baseline_done") == "1")
ok("...so the first healthy scan records old crossings silently (no below-market flood)",
   _scan3(_cfg3(_A1, _A2), _ab3, _afx3) == [])
ok("...and then the global baseline retires", m.meta_get(_ab3, "ask_baseline_done") == m.ASK_BASELINE_VERSION)

print("== the ask re-baseline can't retire while one watch saw nothing ==")
_ae3 = _db3("askempty", ask_baseline_done="1")
_E1 = {"name": "E1", "require": ["op05-119"], "grades": ["ungraded"], "reference_override": {"ungraded": 90}}
_E2 = {"name": "E2", "require": ["st26-005"], "grades": ["ungraded"], "reference_override": {"ungraded": 70}}
_seen_row(_ae3, "E1", "e1", 85.0)
_seen_row(_ae3, "E2", "e2", 60.0)
_scan3(_cfg3(_E1, _E2), _ae3, {"E1": [L("e1", "$85.00", 85.0)], "E2": []})    # E2's searches came back empty
ok("global stays pending while E2 is unbaselined", m.meta_get(_ae3, "ask_baseline_done") == "1")
_E2["reference_override"] = {"ungraded": 100}
ok("E2's first real pass baselines silently (its old $60 under the new $100 ref doesn't ping)",
   _scan3(_cfg3(_E1, _E2), _ae3, {"E1": [L("e1", "$85.00", 85.0)],
                                   "E2": [L("e2", "$60.00", 60.0, title="Luffy ST26-005 SP")]}) == [])

print("== a top-level matching edit is a rules edit too (flt_sig uses effective values) ==")
_tl = _db3("toplevel")
_TW = {"name": "TL", "require": ["op05-119"], "grades": ["ungraded"]}
_auc = [{**L(f"au{i}", "$40.00", 40.0), "bids": "3 bids"} for i in range(4)]
_scan3(_cfg3(_TW), _tl, {"TL": [L("t0", "$50.00", 50.0)] + _auc})
_scan3(_cfg3(_TW), _tl, {"TL": [L("t0", "$50.00", 50.0)] + _auc})
ok("turning on top-level include_auctions seeds the auction backlog silently",
   _scan3(_cfg3(_TW, include_auctions=True), _tl, {"TL": [L("t0", "$50.00", 50.0)] + _auc}) == [])

print("== an empty-but-real fresh page marks its query as run ==")
m.fetch_all = _REAL["fetch_all"]
_PAGES = {}
def _fl_pages(d, q, **k):
    r = m._Results([dict(x) for x in _PAGES.get(q, [])])
    r.page_ok = q in _PAGES
    return r
m.fetch_listings = _fl_pages
_ec = _db3("emptyq")
_EQ = {"name": "EQ", "queries": ["A", "B", "C"], "rotate_queries": True, "require": ["232/091"],
       "grades": ["psa10"], "language": "any"}
_decoy(_ec, "EQ")
_PAGES.update({"A": [_PL("x1", 3000)], "B": [], "C": []})       # C is a real results page with 0 items
m.meta_set(_ec, "query_rot", "1")
_X3.clear(); m.scan_once(_cfg3(_EQ, max_queries_per_watch=2), _ec)       # window [A, C]
ok("C recorded as run although it returned nothing", "C" in json.loads(m.meta_get(_ec, "qdone:EQ") or "[]"))
_PAGES["C"] = [_PL("c_first", 3000)]
m.meta_set(_ec, "query_rot", "1")
_X3.clear(); m.scan_once(_cfg3(_EQ, max_queries_per_watch=2), _ec)
ok("...so the first listing C finds alerts (not silently seeded)", "c_first" in [x[1] for x in _X3])
_PAGES.clear(); _PAGES.update({"A": [], "C": []})               # EVERY page blank: layout break
_eb = _db3("emptyall")
_decoy(_eb, "EQ")
m.meta_set(_eb, "query_rot", "1")
_X3.clear(); m.scan_once(_cfg3(_EQ, max_queries_per_watch=2), _eb)
ok("a fetch where every page is blank credits no query", "C" not in json.loads(m.meta_get(_eb, "qdone:EQ") or "[]"))
m.fetch_listings = _sv3["fetch_listings"]

print("== an all-watches-errored scan blames the config, not eBay ==")
_ec2 = _db3("allerr")
_bw = [{"name": f"BW{i}", "require": ["op05-119"], "grades": ["ungraded"], "price_drop_pct": "5%"} for i in range(2)]
_scan3(_cfg3(*_bw), _ec2, {"BW0": [L("z", "$5.00", 5.0)], "BW1": [L("y", "$5.00", 5.0)]})
ok("not judged a broken (reroll-worthy) scan", m.LAST_SCAN.get("broken") is False and m.LAST_SCAN.get("errored"))
ok("no HEALTH DOWN blaming eBay", m.meta_get(_ec2, "health") == "ok" and not any("health" in t.lower() for t, _ in _N3))
ok("the watch-error notice still goes out", any("Watch error" in t for t, _ in _N3))

print("== validate_config never raises on malformed values ==")
for _bad in ({"exclude": 5}, {"match_any": True}, {"queries": 5}, {"grades": [10]},
             {"price_alerts": [{"below": 500, "grade": 10}]}, {"allowed_regions": [1]}):
    try:
        _w = m.validate_config({"scan_workers": 1, "max_queries_per_watch": 2, "watches": [
            {"name": "V", "queries": ["q"], "require": ["x"], "grades": ["ungraded"], **_bad}]})
        ok(f"no crash on {_bad}", True)
    except Exception as _e:
        ok(f"no crash on {_bad} (raised {_e!r})", False)
ok("rotate_queries with a cap of 1 is flagged", any("rotate_queries needs" in w for w in m.validate_config(
    {"scan_workers": 1, "max_queries_per_watch": 1, "watches": [
        {"name": "R", "queries": ["a", "b"], "require": ["x"], "grades": ["ungraded"], "rotate_queries": True}]})))
ok("a non-object watch is reported as ignored", any("ignored" in w for w in m.validate_config(
    {"scan_workers": 1, "watches": ["oops", {"name": "V", "queries": ["q"], "require": ["x"], "grades": ["ungraded"]}]})))

print("== tombstoned rows follow a price-target edit ==")
_tg = _db3("tombpa")
_tg.execute("INSERT INTO gone(watch,item_id,grade,first_seen,price,price_str,last_seen,below_alerted,price_alerted)"
            " VALUES('TP','g1','psa10','2026-01-01',3000,'$3,000','2026-08-01',0,0)"); _tg.commit()
_decoy(_tg, "TP")
_TPW = {"name": "TP", "require": ["232/091"], "grades": ["psa10"], "language": "any",
        "price_alerts": [{"grade": "psa10", "below": 3200, "mention": "U"}]}
_scan3(_cfg3(_TPW), _tg, {"TP": [_PL("other", 5000)]})
ok("a gone row under the new target is flagged, so it can't ping on resurfacing",
   _tg.execute("SELECT price_alerted FROM gone WHERE item_id='g1'").fetchone()[0] == 1)

for _k, _v in _sv3.items():
    setattr(m, _k, _v)
m.time.sleep = _sv3_sleep

print("== an old listing first re-seen via a never-run query: no stale drop, target still pings ==")
_sv4 = {k: getattr(m, k) for k in ("fetch_all", "fetch_listings", "get_market_prices", "active_asking_reference",
                                    "send_discord", "send_simple_discord")}
_sv4_sleep = m.time.sleep
m.time.sleep = lambda s: None
_X4 = []
m.send_discord = lambda url, name, lst, grade, **k: _X4.append((k.get("event", "new"), lst["item_id"], k.get("mention")))
m.send_simple_discord = lambda *a, **k: None
m.get_market_prices = lambda *a, **k: {}
m.active_asking_reference = lambda *a, **k: {}
m.fetch_all = _REAL["fetch_all"]
_P4 = {}
m.fetch_listings = lambda d, q, **k: [dict(x) for x in _P4.get(q, [])]
_f4 = os.path.join(_TMPD, "ebay_test4_stale.db")
if os.path.exists(_f4):
    os.remove(_f4)
m.DB_PATH = _f4
_c4 = m.db_connect()
for _k, _v in (("ask_baseline_done", m.ASK_BASELINE_VERSION), ("pa_baseline_done", "1"),
               ("cgc10_baseline_done", "1"), ("health", "ok")):
    m.meta_set(_c4, _k, _v)
_W4 = {"name": "ST", "queries": ["A", "B", "C"], "rotate_queries": True, "require": ["232/091"],
       "grades": ["psa10"], "language": "any", "price_alerts": [{"grade": "psa10", "below": 2700, "mention": "U"}]}
for _iid, _pr in (("oldc", 3500.0), ("oldt", 3000.0)):
    _c4.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,below_alerted,price_alerted)"
                " VALUES('ST',?,'psa10','2026-08-01T00:00:00',?,?,?,0,0)",
                (_iid, _pr, f"${_pr}", m.datetime.now(m.timezone.utc).date().isoformat()))
_c4.commit()
_P4.update({"A": [_PL("a1", 3100)], "B": [], "C": [_PL("oldc", 2900), _PL("oldt", 2500)]})
m.meta_set(_c4, "query_rot", "1")                               # window [A, C]; C never ran
m.scan_once({"discord_webhook_url": "https://x", "ebay_domain": "www.ebay.com", "min_request_interval_seconds": 0,
             "max_queries_per_watch": 2, "watches": [_W4]}, _c4)
_ev4 = {(e, i) for e, i, _ in _X4}
ok("a 17% cut seen for the first time via a fresh query sends no stale 'drop'", ("drop", "oldc") not in _ev4)
ok("...its stored price is re-baselined", _c4.execute("SELECT price FROM seen WHERE item_id='oldc'").fetchone()[0] == 2900)
ok("...but a listing now under the price target still @mentions", ("price_alert", "oldt") in _ev4)
for _k, _v in _sv4.items():
    setattr(m, _k, _v)
m.time.sleep = _sv4_sleep

print("== PSA 9 bucket (opt-in per watch) ==")
for _t, _want in (("2001 POKEMON NEO DISCOVERY 1ST EDITION #1 ESPEON-HOLO PSA 9 SWIRL", "psa9"),
                  ("2001 PSA MINT 9 - Pokemon Neo Discovery 1/75 Espeon Holo Card", "psa9"),
                  ("Espeon 1/75 Holo PSA 9 MINT not PSA 10", "psa9"),
                  ("Espeon 1/75 Neo Discovery PSA 9 (OC)", "other_graded"),
                  ("Espeon 1/75 Neo Discovery PSA 9 MK", "other_graded"),
                  ("Espeon PSA 9.5", "other_graded"),
                  ("Espeon 1/75 raw PSA 9 potential", "ungraded"),
                  ("Espeon 1/75 could be a PSA 9", "ungraded"),
                  ("Espeon 1/75 PSA 9?", "ungraded"),
                  ("Espeon BGS 9.5 not PSA 9", "bgs9.5"),
                  ("Espeon CGC 9 Mint", "other_graded")):
    check(f"psa9 bucket: {_t[-34:]}", m.classify_grade(_t), _want)
ok("psa9 is a valid configurable grade", not any("unknown grade" in w for w in m.validate_config(
    {"scan_workers": 1, "watches": [{"name": "V", "queries": ["q"], "require": ["x"], "grades": ["psa9"]}]})))
ok("a watch without psa9 still rejects PSA 9 slabs",
   m.classify_grade("Mew ex 232/091 PSA 9") not in {"ungraded", "psa10", "bgs10", "bgs9.5", "cgc10"})

print("== per-watch max_queries ==")
_mq_calls = []
_sv5 = (m.fetch_listings, m.fetch_all, m.time.sleep)
m.fetch_all = _REAL["fetch_all"]
m.fetch_listings = lambda d, q, **k: (_mq_calls.append(q), [])[1]
m.time.sleep = lambda s: None
m.fetch_all_watches("www.ebay.com", [{"name": "W3", "queries": ["a", "b", "c", "d"], "max_queries": 3},
                                     {"name": "W2", "queries": ["e", "f", "g"]}], workers=1, max_queries=2)
check("a watch's max_queries overrides the global cap", _mq_calls, ["a", "b", "c", "e", "f"])
m.fetch_listings, m.fetch_all, m.time.sleep = _sv5
ok("a bad max_queries is flagged", any("max_queries" in w for w in m.validate_config(
    {"scan_workers": 1, "watches": [{"name": "V", "queries": ["q"], "require": ["x"], "grades": ["ungraded"],
                                     "max_queries": "3"}]})))
ok("max_queries is a known watch key", not any("unknown key" in w for w in m.validate_config(
    {"scan_workers": 1, "watches": [{"name": "V", "queries": ["q"], "require": ["x"], "grades": ["ungraded"],
                                     "max_queries": 3}]})))

# ==========================================================================
# Latency: alert per watch as it is fetched, priority rounds inside full passes,
# 403 retried once, adaptive pace
# ==========================================================================
print("== streaming: a watch's alert goes out before the next watch is fetched ==")
_sv7 = {k: getattr(m, k) for k in ("fetch_all", "get_market_prices", "active_asking_reference",
                                    "send_discord", "send_simple_discord")}
_sv7_sleep = m.time.sleep
m.time.sleep = lambda s: None
_events = []
m.get_market_prices = lambda *a, **k: {}
m.active_asking_reference = lambda *a, **k: {}
m.send_simple_discord = lambda *a, **k: None
m.send_discord = lambda url, name, lst, grade, **k: _events.append(("send", name, lst["item_id"]))
def _fa7(d, w, **k):
    _events.append(("fetch", w["name"], k.get("rot")))
    return [L(f"{w['name']}-new", "$50.00", 50.0)]
m.fetch_all = _fa7
_s7 = os.path.join(_TMPD, "ebay_test7_stream.db")
if os.path.exists(_s7):
    os.remove(_s7)
m.DB_PATH = _s7
_c7 = m.db_connect()
for _k, _v in (("ask_baseline_done", m.ASK_BASELINE_VERSION), ("pa_baseline_done", "1"),
               ("cgc10_baseline_done", "1"), ("health", "ok")):
    m.meta_set(_c7, _k, _v)
_W7 = [{"name": n, "require": ["op05-119"], "grades": ["ungraded"]} for n in ("A", "B", "C")]
for _w in _W7:
    _c7.execute("INSERT INTO seen(watch,item_id,grade,first_seen,price,price_str,last_seen,below_alerted,price_alerted)"
                " VALUES(?,'decoy','ungraded','2026-01-01T00:00:00',9,'$9','2026-10-01',0,0)", (_w["name"],))
_c7.commit()
m.scan_once({"discord_webhook_url": "https://x", "ebay_domain": "www.ebay.com", "min_request_interval_seconds": 0,
             "scan_workers": 1, "watches": _W7}, _c7)
_order = [(e[0], e[1]) for e in _events]
check("fetch A, alert A, fetch B, alert B, ...", _order,
      [("fetch", "A"), ("send", "A"), ("fetch", "B"), ("send", "B"), ("fetch", "C"), ("send", "C")])

print("== priority rounds inside a full pass ==")
_events.clear()
_s8 = os.path.join(_TMPD, "ebay_test8_prio.db")
if os.path.exists(_s8):
    os.remove(_s8)
m.DB_PATH = _s8
_c8 = m.db_connect()
for _k, _v in (("ask_baseline_done", m.ASK_BASELINE_VERSION), ("pa_baseline_done", "1"),
               ("cgc10_baseline_done", "1"), ("health", "ok"), ("query_rot_prio", "5"), ("query_rot", "9")):
    m.meta_set(_c8, _k, _v)
_P8 = {"name": "P", "require": ["op05-119"], "grades": ["ungraded"], "priority": True}
_R8 = [{"name": f"R{i}", "require": ["op05-119"], "grades": ["ungraded"]} for i in range(3)]
_clock8 = [0.0]
_sv_mono8 = m.time.monotonic
m.time.monotonic = lambda: _clock8[0]
m.PRIO_CLOCK["at"] = None
def _fa8(d, w, **k):
    _events.append(("fetch", w["name"], k.get("rot")))
    _clock8[0] += 40.0               # each watch's searches take 40 "seconds"
    return []
m.fetch_all = _fa8
m.scan_once({"discord_webhook_url": "https://x", "ebay_domain": "www.ebay.com", "min_request_interval_seconds": 0,
             "scan_workers": 1, "priority_interval_seconds": 60, "watches": [_R8[0], _P8, _R8[1], _R8[2]]}, _c8)
m.time.monotonic = _sv_mono8
_names8 = [e[1] for e in _events]
check("priority watch scanned first, then every >=60s, never in the regular slot", _names8,
      ["P", "R0", "R1", "P", "R2"])
check("priority rounds use the priority rotation counter", [e[2] for e in _events if e[1] == "P"], [None, None])
check("...which advances by the number of rounds", m.meta_get(_c8, "query_rot_prio"), "7")
check("the full-pass counter advances by one", m.meta_get(_c8, "query_rot"), "10")
_events.clear()
m.scan_once({"discord_webhook_url": "https://x", "ebay_domain": "www.ebay.com", "min_request_interval_seconds": 0,
             "scan_workers": 1, "priority_interval_seconds": 60, "watches": [_P8]}, _c8, full_scan=False)
check("a priority-only pass has no extra rounds", [e[1] for e in _events], ["P"])
_events.clear()
m.time.monotonic = lambda: _clock8[0]
m.PRIO_CLOCK["at"] = _clock8[0] - 30          # a priority pass finished 30s ago
m.scan_once({"discord_webhook_url": "https://x", "ebay_domain": "www.ebay.com", "min_request_interval_seconds": 0,
             "scan_workers": 1, "priority_interval_seconds": 60, "watches": [_R8[0], _P8, _R8[1], _R8[2]]}, _c8)
check("a full pass right after a priority pass skips the opening round", [e[1] for e in _events],
      ["R0", "P", "R1", "R2", "P"])
check("...and rounds keep the shared priority clock", m.PRIO_CLOCK["at"], _clock8[0])
_events.clear()
m.PRIO_CLOCK["at"] = None
m.scan_once({"discord_webhook_url": "https://x", "ebay_domain": "www.ebay.com", "min_request_interval_seconds": 0,
             "scan_workers": 2, "priority_interval_seconds": 60, "watches": [_R8[0], _P8]}, _c8)
check("parallel workers: no rounds, the regular slot sets the priority clock", m.PRIO_CLOCK["at"], _clock8[0])
m.time.monotonic = _sv_mono8
m.PRIO_CLOCK["at"] = None

print("== a 403 / soft-block is re-primed and retried (4 attempts), with no extra sleeps ==")
_sv9 = (m.get_session, m.prime_session, m._throttle_request, m.time.sleep)
class _R9:
    def __init__(self, code, text):
        self.status_code, self.text = code, text
    def raise_for_status(self):
        if self.status_code >= 400:
            raise m.requests.HTTPError(f"{self.status_code}")
_gets9, _primes9, _sleeps9 = [], [], []
class _S9:
    def __init__(self, resps):
        self.resps = list(resps)
    def get(self, *a, **k):
        _gets9.append(1)
        return self.resps.pop(0) if len(self.resps) > 1 else self.resps[0]
m.prime_session = lambda *a, **k: _primes9.append(1)
m._throttle_request = lambda: None
m.time.sleep = lambda s: _sleeps9.append(s)
m.get_session = lambda d: _S9([_R9(403, "Access Denied")])
with m._FETCH_STATS_LOCK:
    m._FETCH_STATS.clear()
try:
    m.fetch_listings("www.ebay.com", "q")
    ok("a persistent 403 raises", False)
except m.requests.HTTPError:
    ok("a persistent 403 raises", True)
check("...after 4 attempts, re-priming between them, no sleeps", (len(_gets9), len(_primes9), _sleeps9), (4, 3, []))
check("403s are counted", (m._FETCH_STATS["http403"], m._FETCH_STATS["failed"]), (4, 1))
_gets9.clear(); _primes9.clear()
_page9 = '<html>' + 'x' * 70000 + '<li class="s-card"><a href="https://www.ebay.com/itm/123456789012">'          '<span class="s-card__title">Luffy OP05-119 alt art</span></a><span class="s-card__price">$50.00</span></li></html>'
_sess9 = _S9([_R9(403, "Access Denied"), _R9(200, _page9)])
m.get_session = lambda d: _sess9
_r9 = m.fetch_listings("www.ebay.com", "luffy op05-119")
check("a 403 then a real page -> parsed, counted as recovered", (len(_r9), len(_gets9), m._FETCH_STATS["retry_ok"]), (1, 2, 1))
_page9b = _page9.replace('<span class="s-card__price">$50.00</span>',
                         '<span class="s-card__price">$50.00</span><span>or Best Offer</span>')
m.get_session = lambda d: _S9([_R9(200, _page9b)])
check("s-card buying format read from the card text", m.fetch_listings("www.ebay.com", "luffy op05-119")[0]["format"],
      "Buy It Now or Best Offer")
with m._FETCH_STATS_LOCK:
    m._FETCH_STATS.clear()
m.get_session = lambda d: _S9([_R9(403, "Access Denied")])
try:
    m.fetch_listings("www.ebay.com", "q", sold=True)
except m.requests.HTTPError:
    pass
check("sold-comps probes stay out of the pass stats", dict(m._FETCH_STATS), {})
_gets9.clear()
m.get_session = lambda d: _S9([_R9(200, "<html>Pardon Our Interruption</html>")])
check("a persistent soft-block page returns [] ...", list(m.fetch_listings("www.ebay.com", "q")), [])
check("...after the full 4 attempts", len(_gets9), 4)

print("== eBay block breaker: stop hammering when EVERY search is refused (2026-11-09) ==")
_sv10_mono = m.time.monotonic
m.EBAY_BLOCK.update(fails=0, since=None, next_probe=0.0)
_clk10 = [50000.0]
m.time.monotonic = lambda: _clk10[0]
m.get_session = lambda d: _S9([_R9(403, "Access Denied")])
for _i in range(m.BLOCK_AFTER_FAILED_SEARCHES - 1):
    try:
        m.fetch_listings("www.ebay.com", f"q{_i}")
    except m.requests.HTTPError:
        pass
ok("one refusal short of the threshold: still scanning", not m.ebay_blocked())
try:
    m.fetch_listings("www.ebay.com", "q-last")
except m.requests.HTTPError:
    pass
ok(f"{m.BLOCK_AFTER_FAILED_SEARCHES} searches refused in a row (every attempt) trip the breaker", m.ebay_blocked())
_n10 = len(_gets9)
try:
    m.fetch_listings("www.ebay.com", "next"); _skip10 = False
except m.EbayBlocked:
    _skip10 = True
ok("...after which a search is skipped without sending any request", _skip10 and len(_gets9) == _n10)
_clk10[0] += m.BLOCK_PROBE_SECONDS + 1
try:
    m.fetch_listings("www.ebay.com", "q", sold=True); _sold10 = False
except m.EbayBlocked:
    _sold10 = True
ok("...sold lookups are skipped while it is open", _sold10 and len(_gets9) == _n10)
try:
    m.fetch_listings("www.ebay.com", "probe")
except m.requests.HTTPError:
    pass
# (the probe keeps the normal retries: ~45% of first attempts draw a random 403 even when eBay
# is fine, so a one-try probe would miss a recovery about half the time)
check("...a due probe isn't used up by a sold lookup: ONE search goes out, with the normal 4 tries",
      len(_gets9) - _n10, 4)
ok("...a refused probe keeps it paused", m.ebay_blocked())
_n10 = len(_gets9)
try:
    m.fetch_listings("www.ebay.com", "next2"); _skip10 = False
except m.EbayBlocked:
    _skip10 = True
ok("...until the next probe is due", _skip10 and len(_gets9) == _n10)
_clk10[0] += m.BLOCK_PROBE_SECONDS + 1
m.get_session = lambda d: _S9([_R9(403, "Access Denied"), _R9(200, _page9)])
_r10 = m.fetch_listings("www.ebay.com", "luffy op05-119")
ok("...and the first answered probe (a random 403, then a page) resumes scanning",
   not m.ebay_blocked() and len(_r10) == 1)
m.EBAY_BLOCK.update(fails=0, since=None, next_probe=0.0)
m.get_session = lambda d: _S9([_R9(403, "Access Denied")])
for _i in range(m.BLOCK_AFTER_FAILED_SEARCHES + 5):
    try:
        m.fetch_listings("www.ebay.com", "q", sold=True)
    except m.requests.HTTPError:
        pass
ok("sold lookups (which need a sign-in anyway) never trip it", not m.ebay_blocked())
m.EBAY_BLOCK.update(fails=0, since=None, next_probe=0.0)
m.time.monotonic = _sv10_mono
m.get_session, m.prime_session, m._throttle_request, m.time.sleep = _sv9

print("== adaptive pace ==")
m._RATE_FACTOR[0] = 1.0
check("403s that the retries cleared don't slow anything down",
      m.adapt_pace({"searches": 60, "http403": 40, "retry_ok": 37, "failed": 3}), (1.0, 1.0))
check("more than 20% of searches failing after retries slows down 1.5x",
      m.adapt_pace({"searches": 60, "http403": 90, "failed": 13}), (1.0, 1.5))
check("...capped at 2x", [m.adapt_pace({"searches": 10, "softblock": 30, "failed": 5})[1] for _ in range(4)][-1], 2.0)
check("a tiny pass can't trip it", m.adapt_pace({"searches": 4, "failed": 4})[1], 2.0)
check("between 10% and 20% failed: hold", m.adapt_pace({"searches": 60, "failed": 9})[1], 2.0)
check("10% or less failed: ease back 15%", round(m.adapt_pace({"searches": 60, "failed": 6})[1], 3), 1.7)
for _ in range(20):
    m.adapt_pace({"searches": 60})
check("...and it settles back at the configured pace", m._RATE_FACTOR[0], 1.0)

for _k, _v in _sv7.items():
    setattr(m, _k, _v)
m.time.sleep = _sv7_sleep

print("\n==== RESULT ====")
if fails:
    print("FAILURES:", fails)
    sys.exit(1)
print("ALL PASSED")
