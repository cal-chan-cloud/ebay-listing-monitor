# eBay → Discord New Listing Monitor

Watches eBay for matching cards and posts a Discord notification when:
- a **new listing** appears (price, link, grade + grading company),
- a tracked listing's **price drops** (green "📉 price drop" alert showing old → new), and
- a **listing is below market** (🔥 in the alert). An ungraded card is compared with **TCGplayer's market
  price** for the same printing and condition, a graded one with **eBay's recent sales** in the same grade.
  Alerts show that price and the listing's % vs market. Where neither is known, the comparison is with typical
  **asking** prices, and the alert says "below asking". See
  [Market price & below-market deals](#market-price--below-market-deals).

A listing **20% or more below market** @mentions you, whatever the card ([rules](#an-mention-from-20-below-market)),
and so does one under a card's own price target (`price_alerts`).

A listing whose title doesn't name the card ("mew psa 10") is recognised by its **photo**: see
[Photo check](#photo-check).

**Auction (bid) listings are excluded** by default — only fixed-price / Buy-It-Now
listings are tracked (set `include_auctions: true`, or per-watch `allow_auctions`,
to include them).

**Only US + Canada sellers** are notified by default (from each listing's "Located
in" country). Change with the top-level `allowed_regions` (e.g. `["US"]` or add
more), or per-watch `allowed_regions`. Listings whose location can't be read are
skipped unless `allow_unknown_region: true`.

The monitor is TCG-agnostic (grade detection, currency, and matching all work for any
card game). Currently watching (English unless noted; grades: ungraded / PSA 10 / BGS 10 / BGS 9.5 / CGC 10):

**One Piece:**
- **Luffy ST26-005 SP** — SP only: a copy that says it's the SP counts from $120, any other from $300 (the cheap base card has the same number, and its slabs and signed copies ask up to $180)
- **Luffy ST10-006 One Piece Day Dallas Promo** — the 2025 Dallas event exclusive (not the starter-deck ST10-006)

**Pokémon** (`language: any` — see note):
- **Giratina V 186/196** — Lost Origin alternate full art (not the regular V or any VSTAR; English; $300 floor; @mention when a PSA 10 lists under $2,500)
- **Mew ex 232/091** — Paldean Fates "Bubble Mew" Special Illustration Rare (not the 216/091 Shiny; English; $300 floor; @mention when a PSA 10 lists under $2,000)
- **Mewtwo & Mew GX SM191** — Sun & Moon Black Star Promo TAG TEAM full art (English; not the Unified Minds 71/222/236 versions; $75 floor; @mention when a PSA 10 lists under $900)
- **Espeon & Deoxys GX SM240** — Sun & Moon Black Star Promo TAG TEAM special full art from the 2020 TAG TEAM Powers Collection (English; keyed on `espeon` + `SM240`, or `espeon` + `deoxys` + Black Star/BSP for number-less titles; not the Unified Minds 72/236, Japanese Tag All Stars 176/177/212, Japanese/Indonesian SM Promo #175, Jumbo, sealed boxes or Umbreon & Darkrai SM241 pairs; $40 floor; @mention when a PSA 10 lists under $3,300)
- **Tyranitar V 155/163** — Battle Styles alternate full art (English; keyed on `155/163`, PSA's label form "Battle Styles #155 Full Art/Tyranitar V", or "Tyranitar V" + alt art; not the 154/163 regular full art, 97/163, SWSH109 promo, or the same art's Japanese/Thai 077/070, S-Chinese 143/125 and Korean prints; $100 floor; @mention when a PSA 10 lists **at $500 or below**)
- **Slowpoke & Psyduck GX 218/236** — Unified Minds TAG TEAM alternate full art (English; not the 35/217/239 versions; $100 floor)
- **Blastoise & Piplup GX 215/236** — Cosmic Eclipse TAG TEAM alternate full art (English; not the 38/214/253 versions; $150 floor)
- **Magikarp & Wailord GX 161/181** — Team Up TAG TEAM alternate full art (English; not the 160/181 full art, 183/181 rainbow, Japanese Tag Bolt or Chinese 161/150; $200 floor)
- **Rayquaza V 194/203** — Evolving Skies alternate full art (not the VMAX alt art 218/203)
- **Rayquaza VMAX 218/203** — Evolving Skies alternate art secret rare (English; $300 floor; @mention when a PSA 10 lists under $1,500)
- **Rayquaza 3/17** — POP Series 1 (2004) Cosmos Holo Rare (holo only; non-holo excluded; also the zero-padded `003/017` spelling)
- **Rayquaza EX 123/124** — Dragons Exalted (2012) Full Art Ultra Rare (not the regular 85/124)
- **Rayquaza 144/BW-P Nobunaga's Ambition Promo** — **Japanese** 2012 "Pokémon + Nobunaga's Ambition" DS bonus, the black/shiny Rayquaza (keyed on `rayquaza` + `144/BW-P` or the game name, plus PSA's label wording "Black & White Promo #144 Rayquaza-Holo"; not the Rayquaza-EX `145/BW-P`, game-code event distributions or DS game bundles; $40 floor)
- **Espeon No.196** — **Japanese** Neo Discovery ("Crossing the Ruins") Holo Rare (not Neo Destiny "Dark Espeon" No.196, nor the non-holo Premium File promo)
- **Espeon 1/75** — **English** Neo Discovery (2001 WOTC) Holo Rare (the English counterpart of No.196; German/French/Italian prints share 1/75 and are excluded) — **also tracks PSA 9** (this watch only)
- **Karen's Umbreon 091/141** — 2001 **Japanese** Pokémon Card VS, Holo (1st Ed / Unlimited; not the 232/091 Mew or the adjacent Karen's siblings)
- **Growlithe #058 Vending Series 3** — **Japanese** 1998 Vending Machine promo, glossy (keyed on `growlithe` + `vending` + Series 3; the `58` is just Growlithe's Pokédex number)
- **Squirtle 007/018 McDonald's Promo** — **Japanese** 2002 McDonald's "Minimum Pack" e-Series Holo (keyed on `squirtle` + the full `007/018`, since bare `007` is Squirtle's Pokédex number and collides with modern cards like `007/165`)
- **Wartortle No.008 Squirtle Deck** — **Japanese** 1999 Intro Pack "Squirtle Deck"; tracks **both** Wartortle variants (#3/#10) via `wartortle` + the deck-name gate (excludes `007`: no Squirtle+Wartortle combo listings)
- **Lugia 9/111 Neo Genesis** — **English** 2000 WOTC Holo Rare (the set's chase card; keyed on `lugia` + `neo genesis`, since `9/111`→`9111` collides with every `X9/111` card and is redundant)
- **Lugia ex 031/PLAY** — **Japanese** 2006 "Players" club 4th-season subscription promo (the *ex*-mechanic Lugia; keyed on `031/PLAY` + Players-Club/4th-Season phrases, never bare `031` or `ex`; excludes the stray-`031` Lugia confusables — Unseen Forces `105/115`, Silver Tempest `186/195`, etc.)
- **Light Arcanine No.059 Neo Destiny** — **Japanese** 2001 Holo Rare (keyed on the contiguous `light arcanine` + `059`; bare `light` would collide with "lightly played", and `059` selects the Japanese print over the English `12/105`)
- **Houndoom H11/H32 Aquapolis** — **English** 2003 WOTC e-Card Holo Rare (set name `aquapolis` is **required**: Houndoom is *also* `H11/H32` in Skyridge, so `houndoom`+`h11` alone would false-match it; excludes novelty `sticker` items)
- **Slowking H22/H32 Aquapolis** — **English** 2003 WOTC e-Card Holo Rare (`slowking`+`aquapolis`+`h22`; set name required for the shared e-Card `H`-numbering, `sticker` excluded)
- **Azumarill H4/H32 Aquapolis** — **English** 2003 WOTC e-Card Holo Rare (`azumarill`+`aquapolis`+`h4`; `h4` matches only `H4`, never `H14`/`H24`; `sticker` excluded)
- **Umbreon H29/H32 Aquapolis** — **English** 2003 WOTC e-Card Holo Rare (`umbreon`+`aquapolis`+`h29`; set name required for the shared e-Card `H`-numbering; distinct from the Karen's Umbreon VS watch)
- **Shining Gyarados 65/64 Neo Revelation** — **English** 2001 WOTC Secret Rare Holo (`shining gyarados` + `65/64`/`neo revelation`; EU-language prints excluded)
- **Dark Dragonair 38/110 Legendary Collection** — **English** 2002 **reverse holo** (`dark dragonair`+`38/110`+`reverse`; the regular non-reverse version is deliberately excluded per request)
- **Morty's Ninetales 020/141 Pokemon VS** — **Japanese** 2001 gym-leader set (`morty`+`ninetales`; unique name, no number needed)
- **Articuno Holo #144 Red/Green Gift Set** — **Japanese** 1998 Quick Starter Gift Set (`articuno` + the gift-set name, since bare `144` is just Articuno's Pokédex number)
- **Seven cards of the 2007 10th Movie Commemoration Set** — **Japanese** holos without a collector number (only a small "10th" film-strip symbol), so they are matched by the card's name plus its nickname or "10th movie" (and by eBay's catalogue number when a title says neither):
  - **Explosive Birth Lugia** (not the 1999 film's phone cards and postcards)
  - **Tree of Beginning's Mew** (not Striking Back Mewtwo from the same set, nor Rota's Mew `002/020`)
  - **Alto Mare's Latias** and **Alto Mare's Latios** (not the 2002 Theater Limited VS Pack cards of the same names, `011/018` and `012/018`; listings of both together are skipped)
  - **Seven Nights Jirachi** (not Forina's Jirachi `004/019`)
  - **Timeless Celebi** (not the 2001 CoroCoro jumbo `001/J`)
  - **Visitor Deoxys** (not the 2004 Sky-Splitting Deoxys)
- **Lugia 237/SM-P** — **Japanese** 2018 GX Starter Deck campaign promo (a plain Lugia, whatever the "GX" on PSA's label suggests; keyed on `lugia` + `237/SM-P` / `#237`, or the campaign's name)
- **Mega Rayquaza ex 138/103** — Delta Reign (2026) Special Illustration Rare (English; not the double rare 084/103, the gold 141/103 or Mega Rayquaza Cap 100/103; $100 floor)
- **Mega Gengar ex 284/217** — Ascended Heroes (2026) Special Illustration Rare (English; not the 125/217 or 269/217 versions; $250 floor)
- **Light Arcanine 12/105 Neo Destiny** — **English** 2002 Holo Rare, 1st Edition and Unlimited (the English counterpart of No.059; keyed on `light arcanine` + `12/105` or the set's name)

> Vintage grade note: for the older Rayquaza cards (3/17, 123/124), graded copies are
> commonly **PSA 8/9**, which the house grade buckets treat as "other" and don't alert
> on — these track raw + PSA 10 / BGS 10 / BGS 9.5 / CGC 10 only.

> Language note: English Pokémon watches use `language: english`. A Pokémon card's English
> and Japanese prints have different collector numbers, but its **German/French/Italian/
> Spanish/Portuguese** prints share the English number (German PSA 10 Mew ex 232/091s were
> alerting as the English card), so the number alone doesn't gate language. "English **NOT
> Japanese**" titles still pass: negated language words are stripped before detection.
> Japanese-only cards use `language: any` (their titles often say "Japanese").
>
> Grade note: these watches track raw + PSA 10 / BGS 10 / BGS 9.5 / CGC 10. Other slab
> grades (PSA 9, BGS 9, CGC 9.5, SGC, …) bucket as "other" and don't alert.

## ☁️ Cloud deployment (primary — runs even when your PC is off)

This monitor runs in the cloud on **GitHub Actions**, so it works 24/7 regardless
of whether any local machine is on:

- **Repo:** https://github.com/cal-chan-cloud/ebay-listing-monitor (public)
- **Schedule / cadence:** `.github/workflows/monitor.yml` is triggered by cron, but
  GitHub throttles scheduled cron hard (fires land every ~2-7 h, not the 5 min requested).
  So each job **loops in two ~105-minute segments** (`--loop-for-minutes 105`, `seen.db`
  committed after each) and, when it finishes normally, **queues its own successor**
  (`gh workflow run`), so coverage is continuous (before that, the monitor sat idle ~20% of
  the time, with gaps up to 6 h). The cron stays as a backup; a cancelled or crashed job
  doesn't requeue. Passes run **back to back**: `poll_interval_seconds` (0) is the pause
  after a full pass ends, and the loop only ever sleeps until the next pass is due. Scans
  are serial (`scan_workers`: 1) behind a 2 s global request throttle
  (`min_request_interval_seconds`, +0-20% jitter), and each watch alerts as soon as its own
  searches return. From a GitHub runner ~40-50% of searches draw a 403 that the retry
  clears, so a search costs ~4-6 s (~12 searches/min from one IP); the grouped sweeps below take
  ~9 of those, and full passes the rest; each pass logs its eBay outcomes and each loop its
  measured cadence. A pushed
  config/code change goes live at the next segment boundary. For true near-zero delay, run
  the loop on an always-on host instead (see "Local setup").
- **Sweeps (near-instant pings):** every watch is also covered by a grouped **sweep** — ONE
  eBay OR search such as `(espeon,lugia,umbreon)`, newest first, 240 results, Buy It Now only —
  whose results go through each covered watch's own rules (config `sweeps`). Sweeps holding a
  price-target watch run every `sweep_priority_interval_seconds`, the rest every
  `sweep_interval_seconds` (both 30), interleaved with the full passes and between them; a
  sweep's 240 newest results span 40 minutes to weeks (measured), so nothing new falls out of
  the window between two sweeps. A sweep that fails (the 403s outlast every retry) runs again
  10 s later instead of a whole interval later. Fewer, larger groups (4, of up to 9 OR terms)
  keep every group at its interval within the request budget (~5 sweeps a minute alongside
  the full passes). Group terms are names every genuine title carries (eBay matches
  OR terms against title words literally, and returns NOTHING past ~10 alternatives in a
  group). A sweep counts as one more query of each covered watch: its first run seeds
  silently (credited on page evidence, so a quiet group's sweep isn't "fresh" forever), it
  never completes a one-time baseline, and below-asking uses the reference the watch's own
  last pass stored. eBay's listing time decides "new or backlog": a listing that went live
  under 20 minutes ago pings even on a fresh query or right after a rules change, while a
  sweep result listed over 6 hours ago slid in at the bottom of the window (another listing
  ended) and seeds silently unless it is under a price target. One sweep page pings at most 8
  new listings per watch (flood breaker). Each alert logs (and the embed shows) how long ago
  eBay says the listing went live; pass summaries report the median listed→pinged delay, and
  every ping is recorded in the `pings` table of `seen.db`.
  How fast can a ping be? eBay itself only shows a new listing in search **~3.2 minutes**
  after it goes live (measured 2026-10-21 with `tools/fresh_probe.py`, `corpus.yml
  ab_mode=fresh`: the same for every URL variant — eBay's no-cache flag, a cache-busting
  parameter, a 60-result page, a category firehose — and the RSS feed is gone), and the
  listing time it shows is rounded down to the minute (~30 s). So a ping lands ~4 minutes
  after the time eBay shows; the monitor's own share is the ~30 s wait for the next sweep.
- **Price bands:** per `price_alerts` rule, a Buy-It-Now search of the watch's
  `price_band_query` priced between the floor (`price_band_floor`, default the larger of
  `min_price` and 40% of the target) and the target, 240 results, every
  `price_band_interval_seconds` (600). Newest-first searches never see an OLD listing whose
  price was cut under target; a band does (the cut pings once, as a 🔔 price-target alert).
  Band pages come back unsorted and padded with other grades, so only listings that hit the
  rule are processed and a band only ever raises target pings (never new/drop/below-asking).
  On the API a band takes turns between that word search and the card's catalogue number, which finds
  the slabs whose title words don't fit; a card in a target search needs its own band only every 90 min
  (see [Official eBay API](#official-ebay-api)).
- **Full passes** of every watch's own queries (`max_queries_per_watch`) run back to back
  (`poll_interval_seconds` 0) in the remaining request budget (~15-20 min per pass), with at
  most 4 sweep/band searches between two watches so a slowed pace can't starve them: asking
  references, price drops on the newest results, health checks, and titles the sweep terms
  miss. The older per-watch priority rounds (`priority_interval_seconds`) are off (`0`) now
  that sweeps cover those watches every 30 s.
  (Note: truly-underpriced cards can still sell within seconds to snipers — this catches the
  1-3-min deals, not the sub-minute ones, which only an instant-buy bot could win.)
- **Played / damaged copies don't ping:** a raw listing whose title says Damaged/DMG, Heavily
  or Moderately Played (HP/MP), Played, Poor or creased never alerts (`"exclude_played": false`
  on a watch opts back in). Lightly Played (LP) still alerts; on slabs, condition words describe
  the case and are ignored.
- **Runner geography:** eBay localizes search results by the visitor's IP, and GitHub
  sometimes places the hosted runner outside the US (seen: Azure `mexicocentral`). eBay
  then serves a local-buyer page and the US/CA region gate matches nothing for that whole
  job (the "N listings scraped but 0 matched" health alert; every US-region runner is fine).
  So each segment runs with `--reroll-exit`: the monitor first asks Cloudflare's
  `/cdn-cgi/trace` which country its egress IP is in, and if it isn't in `egress_countries`
  (default `["US"]`), or two consecutive full scans come back broken, it exits with code 75
  and the job requeues itself (`gh workflow run`), so the next run lands on a different
  runner. At most 3 consecutive rerolls (budget resets after a healthy scan or 6h), so an
  eBay outage or layout change can't cause an endless requeue loop. A zero-match scan
  also logs, and puts in the health alert, which gate rejected the listings and where eBay
  said they were located.
- **Pings:** every ping's push text leads with price + shipping, grade, how far under the
  target/reference, Best Offer and how long ago eBay says it was listed (the embed shows
  "Listed 3 minutes ago"); a "new" match listed over 6 h ago is labelled "📜 Newly matched
  (listed N d ago)"; a listing at ≤50% of its reference carries a ⚠️ "unusually cheap" line;
  the embed adds the total with shipping and the condition the title states, and shows the
  location only when it isn't the US. Notices that need action (HEALTH DOWN, scans failing,
  watch error, watchdog alerts) @mention `notify_user`; all-clears stay silent.
- **Webhook:** stored as the encrypted GitHub Actions secret `DISCORD_WEBHOOK_URL`
  — it is **not** in the public code (`config.json`'s `discord_webhook_url` is left
  blank; the script reads the env var first).
- **State:** `seen.db` lives in the repo. When a run finds new listings it commits
  the updated `seen.db` back, so no listing is ever alerted twice.

Manage it:
```
gh workflow run monitor.yml -R cal-chan-cloud/ebay-listing-monitor     # queue a run (waits behind a
                                                                       # running job, up to ~3.6 h;
                                                                       # cancel that job to start now)
gh run list -R cal-chan-cloud/ebay-listing-monitor                     # recent runs
gh secret set DISCORD_WEBHOOK_URL -R cal-chan-cloud/ebay-listing-monitor --body "<url>"
```

**To add/change cards:** edit `config.json` and push (`git push`), or just ask.
The change takes effect on the next scheduled run.

### Official eBay API

Since 2026-11-09 eBay's bot protection has refused every search the monitor makes on the website.
eBay's **Browse API** is the supported way to search from a program: free keys, and the monitor
switches to it by itself as soon as both keys exist. It has run on the API since 2026-12-24.

1. Register at [developer.ebay.com](https://developer.ebay.com/) (free; eBay asks for a business
   email address and takes about a business day to approve).
2. On its **Application Keys** page, create a **Production** keyset. (Not a Sandbox one: those keys
   contain `SBX`, only reach eBay's test site, and live eBay rejects them.) eBay keeps it disabled until
   you answer its *marketplace account deletion* question (the **Notifications** link next to the
   keyset): either subscribe, or turn on *Exempted from Marketplace Account Deletion* and give a reason.
   To answer it: the monitor stores listing numbers, prices, grades and dates in `seen.db`, and nothing
   about sellers or buyers. The keys worked within minutes of that.
3. Add the two values as repository secrets (each command asks for the value; never commit them):
   ```
   gh secret set EBAY_CLIENT_ID     -R cal-chan-cloud/ebay-listing-monitor   # App ID (Client ID)
   gh secret set EBAY_CLIENT_SECRET -R cal-chan-cloud/ebay-listing-monitor   # Cert ID (Client Secret)
   ```
4. Start a run: Actions → eBay Listing Monitor → **Run workflow**. A few minutes later Discord
   shows either "✅ eBay monitor recovered" or what eBay objected to. If it shows nothing, the
   first lines of the run's log say what is missing (e.g. only one of the two secrets is set). For
   the raw results of every search, run "Build review corpus (manual)": it uses the API too.

What changes with the API:

- **Cadence** follows the daily quota (5,000 searches by default, resets at midnight Pacific): target
  searches every minute, sweeps every 3 min, a full pass every ~2.5 h (~2 h without the
  [photo check](#photo-check)), and from 10 PM to 5 AM Pacific all of them half as often (only 9% of the
  matching listings went up in those hours). That is about 4,700 searches a day. The intervals stretch by themselves when the calls left today run short, and the log
  shows the count. A top-level `"api"` object in `config.json` overrides `target_interval_seconds`,
  `sweep_interval_seconds`, `sweep_priority_interval_seconds`, `price_band_interval_seconds`,
  `poll_interval_seconds`, `photo_interval_seconds`, `photo_min_price`, `alike_interval_seconds`,
  `quiet_from_hour`, `quiet_to_hour` and `quiet_slowdown`. The real quota is read
  from eBay; `daily_calls` only matters if that fails.
- **Target searches** (config `target_searches`) are the fast lane of the cards with a price target. One
  search covers several of them, by the card names in eBay's item details plus the grade:
  ```json
  {"watches": ["Rayquaza VMAX Alt Art 218/203 (Evolving Skies)", "Giratina V Alt Art 186/196 (Lost Origin)"],
   "card_names": ["Rayquaza VMAX", "Giratina V"], "words": "(218,186,secret,lost,alt) -japanese", "max_price": 3300}
  ```
  It returns every slab of that grade (`grade`, default `psa10`) from the lowest price floor of its cards up
  to `max_price` or their highest target, cheapest first, so new listings, price cuts and relisted cards all
  show up within a minute of eBay showing them. `words` (optional, at most 100 characters) keeps other cards
  of the same name out: 200 results fit one call. Measured 2026-12-24: two searches see 230 of the 232 real
  PSA 10s of the six cards in their price ranges. **After giving another card a price target, add it to one**
  (its name as in the item details of its listings), or its price cuts are only looked for every 10 min.
  Every full pass compares what they see with the cards' own searches. If one misses over 40% of a card's
  listings, returns nothing or is refused, that card's own price search goes from every 90 min back to every
  10 min by itself, and a silent "Fast price search" notice says so.
- **How fast can a ping be?** A new listing or price takes ~3.5 min to appear in eBay's own search (median;
  4 to 5.5 at most). Six ways to ask, polled side by side for ten minutes on 2026-12-24 (title words, item
  details, the Canadian and UK sites, ...), all got it at the same time, and eBay tells nobody about
  other sellers' listings as they happen. A listing under a target therefore pings ~4 min after it goes up,
  half a minute of which is the monitor's.
- **Results** are the same kind of listings (Buy It Now, US and Canada, newest first), with exact
  listing times. A price that depends on the chosen variation is marked "(multiple options)" and
  never counts as under a price target, a price drop or below market, because eBay shows the price of
  whichever option fits the search. The API has no sold prices: those come from `market.py` (below).
- **Relisted cards**: the API's newest-first order goes by the day an item was *first* listed, so a
  relisted card (1 in 6 new listings) can sit past the 200 results a sweep gets. A sweep therefore asks
  only for what went up in the last 30 min, which goes by the current listing; just the first run of a
  process, or one after a gap, takes the plain newest 200.
- **Catalogue numbers**: most listings carry eBay's catalogue number (EPID) of their card. Each card's
  `api_queries` search by it, so a full pass sees ~98% of the matching listings (the word searches saw 56%,
  and 23% never): that is where price drops on older listings come from. See
  [Adding more items](#adding-more-items).
- **Merchandise**: what eBay files under supplies, coins, stickers, art, toys or clothing, and nowhere under cards, is
  ignored (on 2026-12-25 a "Lugia ... Metal Flip Coin Neo Genesis" pinged as the card).
- **Grades**: eBay marks graded cards as such. When a slab's title doesn't say the grade (about 1 in 20),
  the monitor asks once for the item's details and uses the grade given there, instead of taking the slab
  for a raw card. The title wins when it states a grade. Sellers fill those details in themselves, so a
  grade that comes only from there says so in the ping ("check the photo") and never @mentions below 40% of
  the target (a $850 "SM240" turned out to be the regular #72 of the same Pokémon).
- **Checked before an @mention**: a price-target hit is looked up once more right before it is sent. The
  listing itself is ahead of eBay's search, so its own price counts: if that isn't under the target (any
  more), there is no @mention, and it is looked up again after 15 min if the search still shows the old one.
  The ping links PSA's page for the certificate number, warns when title and details disagree on the grade
  or the details name another card number, and says "PROBABLY GONE" when none is left. A listing far below market
  is looked up the same way, and what speaks against it costs it the @mention
  ([rules](#an-mention-from-20-below-market)).
- **Seller feedback** (score and percentage, no name) is shown in the ping, with a warning under 10
  ratings or 95% on anything from $100. It is only shown, never stored.
- **Auctions with Buy It Now** count as Buy It Now at that price, labelled "until the first bid".
- **First run**: listings that went up while the monitor was blind are recorded silently, except
  ones posted minutes ago and up to 3 per watch that sit under a price target.
- **Access**: eBay's documentation calls production use of its Buy APIs partner-only, but a personal
  Production keyset can search (confirmed 2026-12-24, 5,000 searches a day). If eBay ever refuses, the
  Discord notice quotes its message.

### Photo check

Some sellers don't name the card: "mew psa 10" for the Mew ex 232/091, "Pokémon card scarlet & violet 151".
No title rule can catch those without catching every other Mew. So the monitor also looks at the listing's
first photo (`photo_check.py`), in two steps:

1. **Is the card's artwork in it?** The details of the picture are compared with those of every watched
   card. They have to agree on one placement of the card and to cover most of the artwork.
2. **Which print is it?** Other languages and reprints share an artwork, so the slab's label or the bottom
   of a raw card is read: card number, language and, on a label, the grade.

An ungraded card that has the right shapes but is **gold all over** is a copy (of ten cheap "Magikarp & Wailord 161/181"
on 2026-12-30, seven were, most with that number on them and no word of it in the title). It is told by its colours: more
than 40% golden, and not in the pattern of the real card's. In 1,662 photos of all 43 cards that found the ten such
copies and nothing else.

All of it runs on the machine the monitor runs on; the photos come from eBay's picture server, which needs
none of the daily searches. `photo_refs.npz` holds numbers that describe each artwork, no pictures. Of a
listing, only its number, the card, the grade and what decided it are kept (`seen.db`, table `photos`).

**What it does**

- **Finds listings whose title doesn't name the card**: each one that a search returned and no title rule
  recognised, if it is a single card from $40 up and nothing in the title, price or location rules the card
  out (another card *number* does not: sellers mistype those). A photo with two different watched cards is a
  set, not a card. A recognised one goes through all the card's other rules and pings like any listing, plus
  "📷 The title doesn't name this card: recognised by its photo" ("...say which printing this is" for a card
  with a `min_price_named` that costs less than its `min_price`). When the small print can't be read, the
  ping says so and never @mentions below 40% of a target. More than 6 an hour of one card are recorded
  silently.
- **Checks the photo before a ping** that a title set off. A price-target ping says "📷 The photo shows this
  card", and any ping warns when the photo shows another card, another language or a slab with another
  grade. No ping is held back because of a photo (it waits 6 s for it at most), but a listing far below market
  comes without the @mention then.

**Where such listings come from** (besides the group searches): a *photo search* for everything new among
eBay's single cards from $100 up (`photo_min_price`), whatever the title says, every 10 min; and a *picture
search*, eBay's own search by photo, for slabs that look like a card with a price target and cost less than
it, one card every 30 min in turn. The second also finds old listings whose price was cut. Both together
take ~160 of the 5,000 searches a day, which is why full passes went from every 2 h to every 2.5 h.

**What it can't see**: a listing without the card's name that costs under $100, unless a group search
returns it; one that was up before the check first ran, unless its price falls under a target; a card that
isn't in the first photo, or fills less than a fifth of its height.

**Measured** on 2026-12-24 with the photos of ~1,500 live listings (44 cards): about 96% of the listings
whose title names the card are recognised (the rest: glare, sleeves, tape, tiny or several cards), and every
photo that was taken for one of the cards did show it. It also found some 45 copies for sale whose title no
rule could recognise, from a $2,899 PSA 10 Giratina V to a $98 Rayquaza 3/17, and several listings whose
photo shows a different card than the title. A look takes 1 to 3 s on an ordinary PC, one core.
On 2026-12-26 the same for the three newest cards, with 1,250 more photos: 318 of 327 Mega Rayquaza 138/103,
400 of 413 Mega Gengar 284/217 and 123 of 126 Light Arcanine 12/105 are recognised. The missing ones are mostly
listings whose photo shows something else (a Japanese or Spanish copy, a sticker pack, the card's back).
None of those photos was taken for a wrong card, except the English card on metal cards, keychains, posters and
two Portuguese slabs, which their titles rule out (and the label's "PT" now does, too).

**When it can't work** the monitor goes on with titles only: without the packages in
`requirements-photo.txt` (the log says "photo check: off" and why), or when 30 photos in a row can't be
loaded (a silent notice, once a week; the next segment tries again). `"api": {"photo_interval_seconds": 0}`
in `config.json` switches it off.

**To add a card**: get a clean scan of it, cut at its edges, then

```
pip install --no-deps -r requirements-photo.txt
python tools/photo_refs.py zoro001 zoro.png --box full        # full-art card; see --help for the others
```

and give the watch its `photo` settings (below). Without them the card is watched by title only.

> Notes: The local Windows Task Scheduler job has been **disabled** to avoid
> duplicate alerts (cloud is now the single source). GitHub disables scheduled
> workflows after 60 days of *zero* repo activity — the periodic `seen.db` commits
> on new listings keep it alive; if listings ever go quiet that long, click
> **Run workflow** once (or push any commit) to re-arm it.

## Local setup (optional / fallback)

## Setup

1. Install dependencies (already present on this machine):
   ```
   pip install -r requirements.txt
   ```

2. Create a Discord webhook:
   - In Discord: pick the channel → **Edit Channel** (gear) → **Integrations** →
     **Webhooks** → **New Webhook** → **Copy Webhook URL**.

3. Paste that URL into `config.json` → `discord_webhook_url`
   (replace `PASTE_YOUR_DISCORD_WEBHOOK_URL_HERE`).

## Run

```
python ebay_monitor.py            # run forever, a full scan every poll_interval_seconds (no priority tier)
python ebay_monitor.py --once     # one pass then exit  (use with Windows Task Scheduler)
python ebay_monitor.py --dry-run  # scan + print matches, send nothing, record nothing
```

**First run behavior:** the *first* time a watch runs it silently records all
current listings as "seen" so you don't get flooded — you'll only be alerted on
listings posted *after* that. To instead alert on everything already up, run once
with `--notify-existing`.

### Windows Task Scheduler (installed but DISABLED)

> ⚠️ This local task is currently **Disabled** because the cloud deployment above
> is now the primary runner. Running both would send duplicate Discord alerts.
> Re-enable with `Enable-ScheduledTask "eBay Luffy Monitor"` **only if** you also
> disable the GitHub Actions schedule. If you re-enable it, set the webhook via a
> Windows env var (`setx DISCORD_WEBHOOK_URL "<url>"`) since it's no longer in
> `config.json`.

A scheduled task named **"eBay Luffy Monitor"** is installed. It runs
`pythonw.exe ebay_monitor.py --once` **every 5 minutes** while you are logged in,
using the real Python install (`...\Programs\Python\Python311\pythonw.exe`) so no
console window pops up. It's configured to **catch up on missed runs** after the
PC wakes/turns on and to **wake the PC from sleep** to run.

> **About "even when the computer is off":** no local scheduled task can run while
> the PC is fully powered **off** — Windows isn't running to launch anything. This
> task covers the next best thing: it runs whenever the PC is on, wakes it from
> **sleep/hibernate**, and catches up after it powers back on. For true 24/7
> coverage (including while your PC is off) the monitor needs to live on an
> always-on host — a cheap cloud VM, a Raspberry Pi, or a service like Render.
> The script runs unchanged there; ask and I'll set that up.

Manage the task:

```powershell
Get-ScheduledTaskInfo "eBay Luffy Monitor"     # last run time + result (0x0 = OK) + next run
Start-ScheduledTask     "eBay Luffy Monitor"   # run right now
Disable-ScheduledTask   "eBay Luffy Monitor"   # pause
Enable-ScheduledTask    "eBay Luffy Monitor"   # resume
Unregister-ScheduledTask "eBay Luffy Monitor" -Confirm:$false   # remove
```

Activity is also logged to `monitor.log` in this folder.

To make it run **whether or not you're logged in**, re-register the task with a
stored password (`-LogonType Password`); that requires your Windows account
password, so it wasn't done automatically.

## Adding more items

Add entries to the `watches` array in `config.json`:

```json
{
  "name": "Zoro OP01-001",
  "query": "zoro op01-001 alt art",
  "require": ["op01-001"],
  "grades": ["ungraded", "psa10", "bgs10", "bgs9.5"],
  "language": "english",
  "min_price": null,
  "max_price": null
}
```

- `queries` — a **list** of search phrasings, merged/deduped. Only the first
  `max_queries_per_watch` (2) are searched per scan (a request-rate cap), so put the
  strongest phrasings first. Broader/alternate wordings surface differently-titled
  listings of the same card; the require/grade filters keep them precise. (`query`, a
  single string, still works.) A query the watch has never run before (newly added,
  edited, or reordered into the window) seeds its existing listings silently on its
  first run, so query edits don't flood you with already-listed items.
- `rotate_queries` — set `true` to keep `queries[0]` pinned and **rotate** the last
  window slot through the remaining phrasings (one per scan), so every phrasing is
  searched once per cycle at the same request count. Useful for high-value watches whose
  tail phrasings find listings the first two miss (e.g. PSA-slab wording). Needs
  `max_queries_per_watch` >= 2 (the asking-price reference is computed from `queries[0]`).
  The one-time silent baselines (first-run seed, per-query seed, the seed after a rules
  edit) are only used up by a scan that could actually see the market: a scan that
  matched nothing across all watches (foreign runner, soft-block, layout break) leaves
  them pending, so the next healthy scan still seeds instead of flooding.
- `api_queries` — the searches of a full pass on eBay's official API; **all** of them run every pass, and
  `queries` is then only used on the website. Besides plain words, a search can be a catalogue number:
  `epid:9048921568` (everything sellers filed under that card, whatever the title says, up to 600
  listings), `epid:N raw` (raw copies only), `epid:N grade:10|9.5` (slabs of these grades) or `epid:N psa10`
  (also `psa9`, `bgs10`, `bgs9.5`, `cgc10`). The number is the last part of a card's `ebay.com/p/<number>`
  page. New searches seed silently on their first run, like any other. A number with nothing under it
  (nothing for sale, or eBay renumbered the card) is made up for by the card's first two `queries`.
- `catalog` — the catalogue numbers under which a listing **is** this card even when its title rules don't
  match, e.g. a slab whose label leaves out the card number:
  ```json
  "catalog": {"epids": ["9048921568"], "title": ["rayquaza", "vmax"], "number": "218", "not": ["217", "rainbow"]}
  ```
  `title`: words the title must still have (same format as `require`); `number`: the card's own number (a
  title with another card number never counts); optional `not` (extra words that rule a listing out) and
  `min_price`. Excludes, grades, language, price and region rules all still apply. Sellers misuse some
  numbers for other cards, so check a number's listings before adding it, and leave the bad ones out.
- `photo` — how to recognise the card in a listing's [photo](#photo-check):
  ```json
  "photo": {"art": "zoro001", "number": "OP01-001"}
  ```
  `art`: its key in `photo_refs.npz` (a list, if several artworks count); `number`: as printed on the card
  (`"232/091"`, `"SM191"`, `"No.196"`). Optional: `language` (`"english"` or `"japanese"`; default: the watch's own),
  `label` (other numbers a slab's label may give), `strict: true` (another print in that language has the same
  artwork, so the number must be readable), `unique: true` (no other print at all has it: no number needed),
  `border: "foil"` (a reverse holo whose regular print has a yellow border), `not` (words in a title that rule it out
  here only).
- `match_any` — **name-fallback / multi-signature matching.** A list of signatures;
  a listing matches if it satisfies ANY one. Each signature is a require-list (same
  format as `require`). Use one signature keyed on the card number and another on
  character-name + descriptors, so you also catch listings that number the card
  differently (e.g. O-Nami as OP06-101 *or* OP07-101) or omit the number entirely:
  ```json
  "match_any": [
    [["op06-101", "op07-101"], ["500 years", "op07"]],
    [["nami", "o-nami"], ["500 years", "op07"], ["sp", "alt art"]]
  ]
  ```
  When `match_any` is set it replaces `require`. `exclude`, lot-detection, grade and
  language filters still apply.
- `query` — what gets typed into eBay search. Keep it fairly broad; eBay
  fuzzy-matches, so use `require` to pin the exact card.
- `require` — **list of terms that must ALL appear in the title** (case- and
  punctuation-insensitive, so `op05-119` = `OP05 119` = `op05119`). This is what
  stops eBay's fuzzy search from alerting you about the wrong card. Add the
  distinguishing words too, e.g. `["op10-005", "flagship"]` to get only the
  Flagship promo and not the same-numbered base card.
- `exclude` — optional extra terms to reject. Proxies/replicas
  (`proxy`, `orica`, `custom`, `handmade`, …) and **extended-art display cases**
  (merch, not the card) are already excluded globally. Sealed product and bulk/quantity
  lots (booster box, ETB, "N cards lot", "lot of N", jumbo, …) are also detected
  centrally (`is_bulk_or_sealed`, word-boundary matched on the raw title so it can't
  misfire on things like "Holo TCG"), so watches don't need to list those per-card.
- `grades` — any of: `ungraded`, `psa10`, `bgs10`, `bgs9.5`, `cgc10`. (More can be
  added in `classify_grade()` — e.g. `psa9`, `sgc10`.)
- `language` — `english` (default), `japanese`, `chinese`, `korean`, or `any`.
- `min_price` / `max_price` — optional numeric filters (use `null` to disable).
- `min_price_named` — `{"price": 120, "title": ["sp", "special"]}`: a lower `min_price` for
  copies that say they're the dear printing (one of these words in the title, or the
  card's own `catalog` number), for a card number shared with a cheap base card.
- `allow_auctions` — set `true` to include auction listings for this watch
  (default: auctions excluded). Global default: `include_auctions` (top level).
- `allow_lots` — set `true` to include multi-card lots for this watch.
- `sealed_product` — set `true` for a **sealed boxed product** (e.g. an anniversary
  set). Rejects any listing carrying a single-card number (`OP13-120`, `ST01-012`, …),
  since those are singles pulled from the set, not the box. Pair with `grades:
  ["ungraded"]` (boxes aren't graded) and usually a `min_price` to cut cheap
  singles/accessories. The lot/sealed gates stay on (a plain "Set" passes; lots and
  bundles are still rejected).
- `allowed_regions` — per-watch region allow-list (canonical `US` / `CA`);
  overrides the top-level default `["US", "CA"]`.
- `all_regions` — set `true` to alert on sellers **anywhere** (bypasses the region
  gate entirely). Use for import-only cards (Japanese/Chinese exclusives) that are
  mostly sold overseas, where a US/CA filter would hide nearly every listing.
- `price_drop_pct` / `price_drop_min` — per-watch override of the drop thresholds.
- `priority` — set `true` to put this watch on the **fast-poll tier** (see
  `priority_interval_seconds` under "Fast tier" above). Watches with `price_alerts` are automatically on it,
  so under-target deals are detected/pinged sooner without speeding up every watch.
- `price_alerts` — per-watch list of **absolute price targets that @mention someone
  on Discord**. Each rule is `{"grade": <bucket, optional>, "below": <USD>, "mention":
  "<discord id>"}` and fires when a matched listing of that grade is priced strictly
  **below** the threshold (USD only — foreign-currency listings are never compared).
  Write `"at_or_below": <USD>` instead of `"below"` for an inclusive target ("$500 or
  below": a $500.00 listing fires too, and the ping reads "at your $500.00 target").
  Example — ping a user when a PSA 10 lists under $2,300:
  ```json
  "price_alerts": [
    {"grade": "psa10", "below": 2300, "mention": "209187722575872000"}
  ]
  ```
  A crossing is the *headline* alert for that listing (one message, not a duplicate
  drop/below-market ping); it pings **once per crossing** and re-arms only after the
  price rises back more than 3% above target (so a Canadian listing's exchange-rate drift
  can't re-fire it). Omit `grade` to alert on any grade. Adding or changing a rule
  re-baselines that watch's already-seen listings from their last observed prices, so an
  edit never @mentions listings that were already sitting under the new target. Every
  target hit — a brand-new listing under target, an old one cut under it, or an older
  listing a rules change newly matches (up to 3 per watch per pass) — uses the 🔔 format:
  the push text reads like `🔔 $2,050.00 +$5.99 ship · PSA 10 · $250 (10.9%) under your
  $2,300.00 target · Best Offer · listed 3 min ago · Mew ex 232/091 SIR`, with a large
  picture. `price_band_query` / `price_band_floor` tune the price-band search (see above). On eBay's API
  also add the watch to a [target search](#official-ebay-api), which looks every minute.
  `mention` goes in the message content with `allowed_mentions`, so it actually pings;
  use a Discord **user** id (right-click → Copy User ID with Developer Mode on).

## Reliability & maintenance

- **Health check** — if a whole scan scrapes 0 listings across every watch, or eBay
  serves only unrelated/off-query result pages (a soft-block), or 3 consecutive scans
  match nothing, you get a Discord ⚠️ alert (repeated once a day while it lasts, except for
  eBay refusing every search: see the block breaker below) and a ✅ when it recovers. This
  is what stops a broken scraper from failing silently.
- **Watch isolation** — a watch whose config/processing raises is skipped for that pass
  (the other watches and the health check still run) and a one-time ⚠️ "Watch error"
  notice names it; one-time baselines wait until every watch has run.
- **Failures end the run as failed** — a whole pass that raises skips its own health check,
  so after two in a row a ⚠️ "scans failing" notice goes out, and a segment in which every
  full pass raised exits 1 (no green run, no self-requeue). Discord rejecting the webhook
  (401/404: deleted or rotated) also stops the run with exit 1, since nothing can alert. The
  watchdog fails its own scheduled run when it can't deliver an alert, so GitHub's
  failed-workflow email still reaches you.
- **Silent re-baselines that hold** — after a rules edit (require/match_any/exclude/grades/
  language/price window/regions, or the search location filter) a watch's already-listed
  backlog that newly matches is seeded silently, and every query of the watch re-seeds its
  own backlog on its first run under the new rules (so a rotating tail query or a 403'd
  query can't surface it as "new" later). A pass with a failed query doesn't complete the
  baseline (at most 3 such passes, so a query that keeps failing can't leave the watch blind).
- **Auto-pruning** — each listing's `last_seen` date is tracked; rows not seen in
  `prune_days` (default 30) move to a `gone` tombstone table (kept 6x `prune_days`), so
  `seen.db` stays small while a listing that resurfaces is restored with its price and
  flags instead of re-alerting as new. A watch that matched nothing in a scan keeps its
  rows (an eBay outage can't erase its memory). (`last_seen` only rewrites once/day, so
  it doesn't spam commits.)
- **Config validation** — `config.json` is checked on startup; warnings print for
  empty `queries`, a match-everything watch (no `require`/`match_any`), unknown
  grades/keys/languages, non-numeric prices, CJK-only require clauses (matching is
  ASCII-normalised, so they match everything), excludes that make a watch unmatchable,
  price targets below `min_price`, or bad region codes.
- **Tests + CI** — `tests/test_monitor.py` (grade/lot/region/price-drop/validation/health),
  `tests/test_api.py` (eBay API, block, parking, notices), `tests/test_api_cards.py` (catalogue
  numbers, slab grades, target searches, sweeps, price bands) and `tests/test_market.py` (market prices,
  merchandise) run offline; `.github/workflows/tests.yml` runs all four on every push.
- **Scraper resilience** — bids, location, and price are read by text pattern with
  CSS-class fallbacks, so eBay's frequent layout renames are less likely to break it.
- **Transient-error retries** — the HTTP session auto-retries connection resets and
  read timeouts, so a brief network blip doesn't drop a query for the pass. HTTP statuses
  (403 / 429 / 5xx and "Pardon Our Interruption" pages) are retried by `fetch_listings`
  instead: up to 4 attempts, each behind the global throttle, re-priming the homepage
  cookies in between (measured in CI: ~70% of retries after a re-prime succeed, ~97% of
  searches within 4 attempts; a fresh session per retry was far worse).
- **Adaptive pace** — if more than 20% of a pass's searches still fail after every retry,
  the request spacing slows 1.5x (up to 2x), easing back after passes with 10% or fewer.
  Plain 403s don't count: they hit ~40-50% of first attempts at 2 s and 3 s spacing alike.
- **Currency-aware pricing** — Canadian sellers on `ebay.com` show `C $` (CAD) and
  other regions show `£`/`€`; the scraper detects the currency so a CAD/GBP/EUR
  listing is never compared against a USD market price (which would fake "below
  market" deals).
- **Grade-spelling tolerance** — `PSA-10`, `PSA10`, `BGS-9.5` (not just `PSA 10`)
  all classify correctly instead of falling through to "graded (other)". A PSA 10
  *comparison* on another grader's slab (`CGC 10 PRISTINE (PSA 10+)`, `BGS 9.5 (PSA 10
  equivalent)`, a crossover pitch like `CGC 10 ... PSA 10 XOVER`, or any `PSA 10` mention
  next to a BGS/CGC/TAG grade, e.g. `BGS 9.5 ... PSA 10`) is read as that slab's grade, and a
  title that calls the card **raw** is never a slab (`Raw - Could Grade PSA 10`), so neither
  can fire a PSA 10 price target. A multi-variation listing's price **range** (`$0.99 to
  $899.99`) is never compared with a target.
- **Health-check debounce** — a single quiet pass where nothing matches no longer
  trips a false ⚠️ alert; the "0 matched" alarm only fires after several consecutive
  zero-match scans (`zero_match_alert_scans`, default 3). A true "0 scraped"
  (scraper blocked / layout change) still alerts immediately.
- **Log rotation** — `monitor.log` is capped (~2 MB); once it exceeds that it's
  rotated to `monitor.log.1` on the next start, so it can't grow without bound.
- **Outage-proof CI chain (2026-11-07 review)** — a failed segment-1 persist (a GitHub git
  outage) no longer skips segment 2 and the requeue: seen.db stays on the runner and segment
  2's persist commits it; `persist.sh` retries ~8 min, first stopping any orphaned monitor
  process and letting SQLite roll back a half-written transaction. A pass that raises at once
  backs off (15 s, 30 s, ... up to 5 min) instead of spinning; a pass still running 10 min past
  the segment's end starts no further watch (the step's 120-min timeout would fail the job);
  an empty `DISCORD_WEBHOOK_URL` in CI exits 1 before scanning instead of quietly recording
  every alert as sent. A Discord *read* timeout counts as delivered (re-sending made one
  listing many identical pings). The watchdog stays quiet while monitor.yml is disabled
  (the way to stop the monitor) and restarts a run that failed only at a non-scan step.
- **Alert-state guards** — a full pass whose reference-defining search failed keeps the last
  good asking reference (storing an empty one made sweeps ping a deal as plain "new" and the
  next pass ping "below market" again); a new watch stays silent for its whole first pass
  (sweep, band and own searches); each price band has its own first-run baseline keyed by
  its rule, so a new or edited target never @mentions listings already under it; a sighting
  in another currency can't re-arm a target; at most 3 under-target backlog pings per watch
  per pass. `MATCHER_VERSION` is part of every watch's rules signature: bump it when a
  matcher code change can newly match listings that are already up. A price it is compared with
  that moves is no news: a listing that's already up pings again only when its own price is cut.
- **eBay block breaker (2026-11-09)** — when 15 searches in a row are refused on every try
  (eBay's Akamai bot protection refused the monitor's searches from GitHub runners and from a
  home connection alike), the monitor stops searching: one probe search every 15 min (with
  the normal retries), sold lookups skipped, no runner rerolls (a fresh runner doesn't help),
  and scanning resumes by itself at the first answered search. The state is saved in `seen.db`
  (meta `ebay_block`), so the next segment carries on from it instead of being refused afresh.
  The monitor does not try to get around the block (no proxies, TLS impersonation or headless
  browser); the supported way back is the [official API](#official-ebay-api).
- **Parked (2026-12-23)** — after 6 h of refusals the monitor stops running around the clock: the
  run ends, nothing is queued, and GitHub's schedule starts the next check (a ~1-min run every 3-8
  hours; the watchdog queues one if none has started for 6 h). The first answered search brings
  the normal chain back. **Run workflow** checks at once. Rejected API keys park it right away.
- **One notice per block** — eBay refusing every search is announced once, with an @mention, and
  then only when it ends: six weeks of daily "Still down" @mentions about the same block said
  nothing new. It is said again only if the reason changes (e.g. rejected API keys). Any other DOWN
  is still re-sent daily, and the watchdog doesn't repeat either one.
- **Silent catch-up after a gap** — when eBay hasn't answered for over 24 h, each watch's first
  searches afterwards record what went up meanwhile without pinging, exactly like a rules edit;
  a listing posted minutes ago and up to 3 per watch under a price target still ping.

## Market price & below-market deals

`market.py` decides what a listing is compared with:

1. **Ungraded: TCGplayer's market price** for the same printing (1st Edition and Unlimited apart) and the same
   condition. The condition comes from the title; if it says none, the seller's own entry in eBay's item details is
   read right before a ping (one API call). A copy whose condition isn't known, or whose price is only known for
   better copies, is never called a deal, and the alert says so.
2. **Graded: the average of eBay's recent sales** in the same grade (the lower one of the last month's and the last
   week's, and only if the last sale is at most 90 days old). It also stands in for an ungraded card where TCGplayer
   has no price, or one that can't be right: for a condition that hardly ever sells it can be months old. "Can't be
   right" means far away from what the card sells and is offered for on eBay (the limits are at the top of `market.py`).
3. **What other sellers ask** (a low percentile of the listings each pass finds anyway), for a card or grade without
   either. A weaker signal, so it takes a wider gap, and the alert says "below asking" and *no sales data*.

Where the prices come from: with the repo secret `TCGPL_API_KEY`, from
[TCG Price Lookup](https://tcgpricelookup.com/) (TCGplayer per condition, eBay sales per grade; one call every 6 h).
Its terms don't allow passing prices on, so they are only kept in memory and shown in the alerts: `seen.db` and the
run log, both public here, never contain them (`market_status` in `seen.db` says which source is in use). Without the
key, or while it is refused (one silent notice), [tcgcsv.com](https://tcgcsv.com/)'s daily copy gives TCGplayer's price
per printing, whatever the condition, so only near mint copies can be deals, and graded cards are compared with what
others ask. eBay itself shows no sold prices: not through its API, and on the website not without signing in.

Each watch says where to look, in its `"market"` entry:
`{"tcgplayer": "<category>/<group>/<product>", "printings": {"Holofoil": "<TCG Price Lookup card id>"}}`. The first
three numbers and the printing's name are TCGplayer's (as on tcgcsv.com), and a card printed as 1st Edition and as
Unlimited has one id for each. Without the entry a watch is compared with asking prices. `python market.py`, at home
with the key in the environment, prints what every card is compared with.

- A listing priced between `below_market_floor` (default **0.5×** market — anything
  cheaper is treated as damaged/mislabeled junk, not a deal) and
  `1 − below_market_pct` (default **5%** below) is flagged a **🔥 below-market deal**.
- New below-market listings are flagged inline. One that is already up pings once when a cut of its own price, too
  small for a price-drop alert, takes it below market; never because the market price moved.

Tune in `config.json`: `below_market_pct`, `below_market_floor` (both per-watch overridable).

### An @mention from 20% below market

`mention_below_market_pct` (20; 0 = off; per-watch overridable) @mentions `notify_user` for every new listing and
every price cut that far under the market price of its printing, condition or grade: "🔥 $400.00 · 26% below market ·
Ungraded / Raw · ...". The percentage is the rounded one that the ping shows. The `price_alerts` work as before, next
to it. A listing that far under is looked up on eBay and in its photo first. It still pings, but without the @mention
and with the reason, when

- the photo shows another card, another language or another grade;
- nothing is left of it, or the title of an ungraded copy reads like a gold-coloured or fan-made one (the photo check
  finds the gold ones whose title doesn't);
- the photo doesn't confirm it (number or label not readable) **and** it costs under half of market
  (`below_market_floor`), or only eBay's own data say which card or grade it is, or they contradict the title. Of 95
  such listings looked at on 2026-12-30, those under half of market were nearly all other cards, except where the
  photo showed the right number;
- the card has had 8 of them within 24 hours: then it is more likely the market price that is wrong.

Never @mentioned: a copy whose condition isn't known, one that is only cheap for a better condition (a lightly played
copy counts when it is far under the lightly played price, or, without one, the moderately played price), one that is
only compared with asking prices, and a listing that was already up when the market price rose. A "1st Edition" that
costs no more than a near mint Unlimited copy is compared with the Unlimited price, and the ping says to look for the
stamp: none of the four such listings seen had one. A price cut is said once. A seller with under 10 ratings is marked "NEW SELLER". Price cuts of cards without a price target are only seen
by the full passes, so they can take up to 2.5 h (5 h at night).

**Asking-price fallback settings:**
- `ask_percentile` (default `25`) — which percentile of active asking prices is the
  reference. Lower = stricter (fewer, better deals).
- `ask_min_listings` (default `8`) — minimum comparable active listings in a grade
  bucket before a reference is computed at all, so a thin market can't fake a "deal".
- `below_ask_pct` (default `10`, per-watch overridable) — how far under the asking
  reference a listing must be. Wider than for a market price because asks are noisier.
- `reference_override` (per-watch) — pin the reference for a grade to a fixed value,
  e.g. `"reference_override": {"ungraded": 75}`, when the computed one
  runs high and pings too much. Takes precedence over all others and shows as
  **Reference (set)** in the alert. Below-market then fires only for prices in
  `[value × below_market_floor, value × (1 − below_ask_pct))` (so at $75 with the
  defaults, ~$37.50–$67.50).

## Price-drop alerts

Every scan records each tracked listing's price. When a listing's price falls at
least **`price_drop_pct`** (top-level, default **5%**) **and** at least
**`price_drop_min`** (default **$1**) below its last-recorded price, you get a
green **📉 price drop** alert (old → new, % off). The reference then resets to the
new price, so small wiggles don't spam you and only further drops re-alert. Price
rises never alert (so excluded-by-default auctions wouldn't trigger it anyway).

### Language filtering

By default a watch is **English only**: listings whose titles are flagged
Japanese/Chinese/Korean (the words "Japanese", "Jp", "Chinese", CJK characters,
etc.) are dropped. To monitor a card in Japanese instead, set that watch's
`"language": "japanese"`.

> Note: listings with **no** language marker at all are kept (so genuine English
> listings that simply don't say "English" aren't missed). This can occasionally
> let through an unmarked import — tell me if you'd prefer strict "must say
> English" matching instead.

## How grading is detected

The listing title is scanned:
- `PSA 10` → PSA 10
- `BGS 9.5` / `Beckett 9.5` → BGS 9.5
- `BGS 10` / `Beckett 10` → BGS 10
- `CGC 10` (incl. `CGC 10 Gem Mint` / `CGC 10 Pristine`) → CGC 10
- any other grading company/number (PSA 9, CGC 9.5, SGC, …) → *ignored* (not in your buckets)
- no grading company mentioned → Ungraded / Raw

Detection relies on sellers writing the grade in the title (standard practice for
slabs). On eBay's official API a slab whose title gives no grade is looked up in the item's
details instead (once; the answer is kept in `seen.db`). `seen.db` (SQLite, auto-created) tracks
which listings have already been alerted so you never get a duplicate.

## Notes

- eBay bot-protection 403s a cold request, so the script first visits the eBay
  homepage to seed cookies, then re-primes automatically if a 403 appears later. From
  GitHub runners the 403s are frequent and random (~40-50% of first attempts, regardless of
  query, of 2 s vs 3 s spacing, and of a Chrome-TLS client vs `requests`; measured with
  `tools/http_ab.py` via the manual corpus workflow).
- Searches use eBay's North America location filter (`LH_PrefLoc=3`): US-only (`=1`) kept
  Canadian sellers out of the main results although CA is an allowed region.
- eBay's OR syntax (`(houndoom,slowking,azumarill,umbreon) aquapolis`) returns one newest-
  first page covering several cards (measured: 10/10 of each card's newest listings for 3
  of 4 test groups). It isn't used yet; it is the route to sub-minute coverage of every
  watch from one IP (see `tools/http_ab.py`, group mode).
- eBay did hard-block the scraping (2026-11-09): the way back is the
  [official API](#official-ebay-api). `fetch_listings()` picks the source; everything after it
  (matching, dedup, alerts) is the same for both.
