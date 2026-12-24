#!/usr/bin/env python3
"""Offline tests for how the monitor gets its listings: eBay's official API, a refused website, the
parked mode between checks, and what Discord hears about it. Run: python tests/test_api.py

A fake eBay (website and API), a fake Discord and a fake clock stand in for the outside world; the
real fetch, scan and main() code runs against them, driven by the real steps of monitor.yml. No
network, no real waiting.
"""
import contextlib
import functools
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ebay_monitor as m

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass
for _k in ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "DISCORD_WEBHOOK_URL", "GITHUB_OUTPUT", "GITHUB_EVENT_NAME",
           "GITHUB_ACTOR", "GITHUB_REPOSITORY"):
    os.environ.pop(_k, None)

_TMPD = tempfile.mkdtemp(prefix="ebay_api_test_")
SECRET = "not-a-real-secret-0123"
fails = []


def check(name, got, want):
    if got != want:
        fails.append(name)
        print(f"  [FAIL] {name}: got={got!r} want={want!r}")
    else:
        print(f"  [pass] {name}")


def ok(name, cond, note=""):
    if not cond:
        fails.append(name)
        print(f"  [FAIL] {name} {note}")
    else:
        print(f"  [pass] {name}")


# --------------------------------------------------------------------------------------------
# The fake outside world
# --------------------------------------------------------------------------------------------
class Clock:
    """One fake 'now' behind time.monotonic, time.sleep and datetime.now."""
    start = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    t = 0.0

    @classmethod
    def now(cls):
        return cls.start + timedelta(seconds=cls.t)

    @classmethod
    def ago(cls, **kw):
        return cls.now() - timedelta(**kw)


class FakeDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(Clock.now().timestamp(), tz)


def _sleep(s):
    Clock.t += max(0.001, s)     # (a real clock moves on by itself: a rounding error can't stop it)


m.datetime = FakeDatetime
m.time.monotonic = lambda: 100000.0 + Clock.t
m.time.sleep = _sleep
m.enable_file_logging = lambda: None
m.BeautifulSoup = functools.lru_cache(maxsize=64)(m.BeautifulSoup)     # the fake pages repeat: parse each once
m.egress_country = lambda *a, **k: "US"


class Resp:
    def __init__(self, code=200, body=None, text=""):
        self.status_code, self.body, self.text = code, body, text

    def json(self):
        if self.body is None:
            raise ValueError("no JSON")
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise m.requests.HTTPError(f"{self.status_code} error")


def I(n):
    return str(286000000000 + n)     # a listing number


def item(n, title, price=100.0, minutes=60 * 24, cur="USD", country="US", opts=("FIXED_PRICE",), **kw):
    """One listing as the API returns it, first listed `minutes` ago."""
    n, at = I(n), Clock.ago(minutes=minutes).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"itemId": f"v1|{n}|0", "legacyItemId": n, "title": title,
            "price": {"value": f"{price:.2f}", "currency": cur}, "buyingOptions": list(opts),
            "itemLocation": {"postalCode": "902**", "country": country}, "condition": "Ungraded",
            "image": {"imageUrl": "https://i.ebayimg.com/images/g/abc/s-l225.jpg"},
            "itemWebUrl": f"https://www.ebay.com/itm/{n}?hash=item1", "itemOriginDate": at, "itemCreationDate": at,
            **kw}


class Ebay:
    """eBay. `site`: the website answers (True) or refuses everything (False). `stock`: the listings, as
    API items; a search returns those whose title has every query word (an OR group: any of them)."""

    def __init__(self):
        self.site, self.stock, self.quota = False, [], 5000
        self.token_code, self.search_code = 200, 200
        self.reset()

    def reset(self):
        self.web, self.tokens, self.searches, self.quota_reads, self.sent = 0, 0, 0, 0, []
        self.used, self.day = 0, None

    def find(self, q):
        groups = [g.lower().split(",") for g in re.findall(r"\(([^)]*)\)", q)]
        words = re.sub(r"\([^)]*\)", " ", q).lower().split()
        out = []
        for it in self.stock:
            t = it["title"].lower()
            if all(w in t for w in words) and all(any(a.strip() in t for a in g) for g in groups):
                out.append(it)
        return sorted(out, key=lambda it: it["itemCreationDate"], reverse=True)

    # -- the website -------------------------------------------------------------------------
    def web_get(self, url, headers=None, timeout=None):
        self.web += 1
        Clock.t += 0.5
        parts = urlsplit(url)
        if parts.path == "/":
            return Resp(200, text="<html>home</html>")
        if not self.site:
            return Resp(403, text="Access Denied")
        q = parse_qs(parts.query)
        if "LH_Sold" in q:
            return Resp(200, text="<html>" + "x" * 70000 + "sign in to see sold items</html>")

        def listed(it):
            utc = datetime.strptime(it["itemCreationDate"], "%Y-%m-%dT%H:%M:%S.000Z")
            return (utc + m._pacific_utcoffset(utc - timedelta(hours=8))).strftime("%b-%d %H:%M")
        cards = "".join(
            f'<li class="s-card"><a href="https://www.ebay.com/itm/{it["legacyItemId"]}?x=1"><span class="s-card__title">'
            f'{it["title"]}</span></a><span class="s-card__price">${float(it["price"]["value"]):,.2f}</span>'
            f'<span>Located in United States</span><span>{listed(it)}</span></li>' for it in self.find(q["_nkw"][0])[:240])
        return Resp(200, text="<html>" + "x" * 70000 + cards + "</html>")

    # -- the API -----------------------------------------------------------------------------
    def post(self, url, auth=None, data=None, timeout=None):
        assert url == "https://api.ebay.com/identity/v1/oauth2/token", url
        assert auth == ("app-id", SECRET) and data["grant_type"] == "client_credentials", (auth, data)
        self.tokens += 1
        Clock.t += 0.3
        if self.token_code != 200:
            return Resp(self.token_code, {"error": "invalid_client", "error_description": "client authentication failed"})
        return Resp(200, {"access_token": f"token-{self.tokens}", "expires_in": 7200})

    def get(self, url, params=None, headers=None, timeout=None):
        assert headers["Authorization"].startswith("Bearer token-"), headers
        assert headers["X-EBAY-C-MARKETPLACE-ID"] == "EBAY_US", headers
        reset = m._api_next_reset()
        if self.day != reset:
            self.day, self.used = reset, 0
        if "rate_limit" in url:
            self.quota_reads += 1
            at = reset.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            rate = {"count": self.used, "limit": self.quota, "remaining": max(0, self.quota - self.used),
                    "reset": at, "timeWindow": 86400}
            bulk = {"count": 0, "limit": 5000, "remaining": 5000, "reset": at, "timeWindow": 86400}
            return Resp(200, {"rateLimits": [{"apiContext": "buy", "apiName": "browse", "apiVersion": "v1", "resources": [
                {"name": "buy.browse", "rates": [rate]}, {"name": "buy.browse.item.bulk", "rates": [bulk]}]}]})
        assert url == "https://api.ebay.com/buy/browse/v1/item_summary/search", url
        self.searches += 1
        self.sent.append(dict(params, _token=headers["Authorization"]))
        Clock.t += 0.6
        code = self.search_code(self.searches) if callable(self.search_code) else self.search_code
        if code == 200 and self.used >= self.quota:
            code = 429
        if code != 200:
            return Resp(code, {"errors": [{"errorId": {400: 12001, 401: 1001, 403: 1100, 429: 2001}.get(code, 12000),
                                           "message": {403: "Access denied", 429: "Too many requests."}.get(code, "x"),
                                           "longMessage": {403: "Insufficient permissions to fulfill the request.",
                                                           429: "The request limit has been reached for the resource."}
                                           .get(code, "Something failed.")}]})
        self.used += 1
        found = self.find(params["q"])
        if "buyingOptions:{FIXED_PRICE}" in params["filter"]:
            found = [it for it in found if "FIXED_PRICE" in it["buyingOptions"]]
        pr = re.search(r"price:\[([\d.]*)\.\.([\d.]+)\]", params["filter"])
        if pr:
            found = [it for it in found if float(pr.group(1) or 0) <= float(it["price"]["value"]) <= float(pr.group(2))]
        return Resp(200, {"total": len(found), "itemSummaries": found[:int(params["limit"])]} if found else {"total": 0})


EB = Ebay()


class WebSession:
    get = staticmethod(lambda *a, **k: EB.web_get(*a, **k))


m._build_session = lambda: WebSession()
POSTS, CARDS = [], []        # Discord: status notices, listing pings


def _simple(url, title, text, color, mention=None, silent=False):
    POSTS.append({"title": title, "text": text, "mention": mention, "silent": silent, "at": Clock.now()})


def _card(url, name, lst, grade, event="new", mention=None, **kw):
    CARDS.append({"watch": name, "id": lst["item_id"], "event": event, "mention": mention, "price": lst["price_low"]})


_REAL_SIMPLE = m.send_simple_discord
m.send_simple_discord, m.send_discord = _simple, _card


def new_process():
    """Forget everything a new Python process would not know."""
    m.EBAY_BLOCK.update(fails=0, since=None, next_probe=0.0, reason=None, detail="")
    m.API.update(token=None, expires=0.0, limit=5000, used=0, reset=None, pace=1.0, last_full=None, warned=set())
    m._SESSION = None
    m._API_SESSION = EB
    m.TASK_CLOCK.clear()
    m.LAST_SCAN.clear()
    m.PRIO_CLOCK["at"] = m.PASS_STOP["at"] = m.WEBHOOK_DEAD["status"] = None
    m._RATE_FACTOR[0] = 1.0


def keys(on=True):
    for k, v in (("EBAY_CLIENT_ID", "app-id"), ("EBAY_CLIENT_SECRET", SECRET)):
        os.environ[k] = v if on else ""      # an unset GitHub secret arrives as an empty string


_REAL_CONNECT = m.db_connect


def _connect():
    c = _REAL_CONNECT()
    c.execute("PRAGMA synchronous=OFF")
    return c


m.db_connect = _connect


def fresh_db(name):
    m.DB_PATH = os.path.join(_TMPD, name + ".db")
    db = m.db_connect()
    m.meta_set(db, "market_notice", "sent2")       # sold prices unreadable: announced long ago, as in the live one
    m.meta_set(db, "market_circuit", json.dumps({"fails": 3, "until": "2026-11-01T00:00:00+00:00"}))
    return db


def file_hash():
    with open(m.DB_PATH, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


LOG = io.StringIO()


def segment(cfg, minutes=105, hand=False):
    """One `python ebay_monitor.py --loop-for-minutes 105 --reroll-exit` step -> (exit code, outputs, log)."""
    new_process()
    out = os.path.join(_TMPD, "github_output")
    open(out, "w").close()
    os.environ.update(GITHUB_OUTPUT=out, DISCORD_WEBHOOK_URL="https://discord.test/wh",
                      GITHUB_REPOSITORY="owner/repo", GITHUB_EVENT_NAME="workflow_dispatch",
                      GITHUB_ACTOR="owner" if hand else "github-actions[bot]")
    m.load_config = lambda: json.loads(json.dumps(cfg))
    argv, sys.argv = sys.argv, ["ebay_monitor.py", "--loop-for-minutes", str(minutes), "--reroll-exit"]
    buf, code = io.StringIO(), 0
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            m.main()
    except SystemExit as e:
        code = e.code or 0
    finally:
        sys.argv = argv
    LOG.write(buf.getvalue())
    with open(out) as f:
        return code, dict(ln.strip().split("=", 1) for ln in f if "=" in ln), buf.getvalue()


def _workflow_steps():
    with open(os.path.join(ROOT, ".github", "workflows", "monitor.yml"), encoding="utf-8") as f:
        text = f.read()
    steps = []
    for block in re.split(r"\n      - name: ", text)[1:]:
        sid, cond = re.search(r"\n        id: (\S+)", block), re.search(r"\n        if: (.+)", block)
        steps.append({"name": block.split("\n", 1)[0].strip(), "id": sid.group(1) if sid else None,
                      "if": cond.group(1).strip() if cond else None, "scan": "python ebay_monitor.py" in block,
                      "text": block})
    return steps


STEPS = _workflow_steps()


def workflow_run(cfg, hand=False, minutes=105):
    """One whole monitor.yml job: its real steps and conditions -> how many successors it queued.
    (`minutes`: shorter segments where the fake website answers, whose pages take time to parse.)"""
    state, queued = {}, 0

    def outcome(s):
        return state.get(s, {}).get("outcome", "")

    def output(s, k):
        return state.get(s, {}).get("outputs", {}).get(k, "")
    for st in STEPS:
        cond = re.sub(r"^\$\{\{\s*|\s*\}\}$", "", st["if"] or "")
        if cond and cond != "always()":
            expr = (cond.replace("!cancelled()", "True").replace("&&", " and ").replace("||", " or "))
            expr = re.sub(r"steps\.(\w+)\.outcome", r"outcome('\1')", expr)
            expr = re.sub(r"steps\.(\w+)\.outputs\.(\w+)", r"output('\1', '\2')", expr)
            if not eval(expr, {"outcome": outcome, "output": output}):
                state[st["id"]] = {"outcome": "skipped"}
                continue
        outputs, good = {}, True
        if st["scan"]:
            code, outputs, _log = segment(cfg, minutes=minutes, hand=hand)
            if code == 75:
                outputs["reroll"], code = "1", 0
            good = code == 0
        elif st["name"].startswith("Queue the next run"):
            queued += 1
            outputs = {"queued": "1"}
        if st["id"]:
            state[st["id"]] = {"outcome": "success" if good else "failure", "outputs": outputs}
    return queued


NOTE = re.compile(r"not-a-real-secret|token-\d|app-id")     # must never reach a log or a notice


# ============================================================================================
print("== a website search as an API request ==")
P = m.api_search_params
check("a grouped sweep: same OR group, Buy It Now only, 200 newest, US + Canada",
      P("(giratina,mew,mewtwo)", params={"_ipg": "240", "LH_BIN": "1"}),
      {"q": "(giratina,mew,mewtwo)", "limit": "200", "sort": "newlyListed",
       "filter": "buyingOptions:{FIXED_PRICE},itemLocationRegion:NORTH_AMERICA"})
check("a price band: cheapest first, between the floor and the target, in USD",
      P("mew ex psa 10", params={"LH_BIN": "1", "_sop": "15", "_udhi": "2300.00", "_udlo": "920.00"}),
      {"q": "mew ex psa 10", "limit": "200", "sort": "price",
       "filter": "buyingOptions:{FIXED_PRICE},itemLocationRegion:NORTH_AMERICA,price:[920.00..2300.00],"
                 "priceCurrency:USD"})
check("a band with no floor", P("q", params={"_udhi": "50.00"})["filter"].split("price:")[1], "[..50.00],priceCurrency:USD")
check("auctions allowed: both formats are asked for (eBay's default leaves auctions out)",
      P("q")["filter"].split(",item")[0], "buyingOptions:{FIXED_PRICE|AUCTION}")
ok("an import-only watch searches worldwide", "itemLocationRegion:WORLDWIDE" in P("q", worldwide=True)["filter"])
_url = m.requests.Request("GET", m.API_SEARCH_URL, params=P("(a,b)", params={"LH_BIN": "1", "_udhi": "5.00"})).prepare().url
check("...and it survives URL encoding", {k: v[0] for k, v in parse_qs(urlsplit(_url).query).items()},
      P("(a,b)", params={"LH_BIN": "1", "_udhi": "5.00"}))

print("== an API listing as the monitor's own ==")
L = lambda it: m._api_listing(it, "www.ebay.com")
_l = L(item(110, "Espeon 1/75 Neo Discovery &amp; Holo PSA 10", 1250.5, minutes=3, opts=("FIXED_PRICE", "BEST_OFFER"),
            shippingOptions=[{"shippingCost": {"value": "4.99", "currency": "USD"}}]))
check("Buy It Now with offers", {k: _l[k] for k in ("item_id", "title", "price_str", "price_low", "currency", "url",
                                                      "image", "shipping", "bids", "format", "location")},
      {"item_id": I(110), "title": "Espeon 1/75 Neo Discovery & Holo PSA 10", "price_str": "$1,250.50",
       "price_low": 1250.5, "currency": "USD", "url": "https://www.ebay.com/itm/" + I(110),
       "image": "https://i.ebayimg.com/images/g/abc/s-l500.jpg", "shipping": "+$4.99 delivery", "bids": None,
       "format": "Buy It Now or Best Offer", "location": "United States"})
ok("listed 3 minutes ago: a new listing", m._just_listed(_l))
_l = L(item(111, "Espeon", 5, opts=("AUCTION",), currentBidPrice={"value": "7.50", "currency": "USD"}, bidCount=1))
check("an auction is recognised as one, at its current bid", (m.is_auction(_l), _l["price_low"], _l["bids"]), (True, 7.5, "1 bid"))
ok("...also with no bids yet, and with Buy It Now next to it",
   m.is_auction(L(item(112, "Espeon", 5, opts=("AUCTION", "FIXED_PRICE")))))
_l = L(item(113, "Espeon", 5, itemGroupType="SELLER_DEFINED_VARIATIONS"))
ok("a price that depends on the variation can't hit a target", m.is_price_range(_l["price_str"]) and _l["price_low"] == 5)
ok("...a plain one can", not m.is_price_range(L(item(114, "Espeon", 5))["price_str"]))
_l = L(item(115, "Espeon", 80, cur="CAD", country="CA"))
check("Canada, in Canadian dollars", (_l["currency"], _l["price_str"], m.canon_region(_l["location"])), ("CAD", "CAD 80.00", "CA"))
ok("a Canadian listing passes the region gate, a Japanese one doesn't",
   m.passes_region(_l["location"], {"US", "CA"}, False)
   and not m.passes_region(L(item(116, "Espeon", country="JP"))["location"], {"US", "CA"}, False))
check("free shipping", L(item(117, "E", shippingOptions=[{"shippingCost": {"value": "0.00", "currency": "USD"}}]))["shipping"],
      "Free delivery")
check("no listing number or no title: skipped", (L({"title": "x"}), L({"legacyItemId": "5"})), (None, None))
check("the listing number is read from the long id too", L({"itemId": "v1|225|0", "title": "x"})["item_id"], "225")
ok("no price: kept, never compared", L({"itemId": "v1|1|0", "title": "x"})["price_low"] is None)

print("== talking to the API ==")
fresh_db("api")
F = lambda q="espeon", **k: m.fetch_listings("www.ebay.com", q, **k)


def quiet(fn, *a, **k):
    """fn's result or exception, with its log lines kept."""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            r = fn(*a, **k)
    except Exception as e:
        r = e
    LOG.write(buf.getvalue())
    return r


def restart(**kw):
    new_process()
    EB.reset()
    EB.token_code, EB.search_code, EB.quota, EB.site = 200, 200, 5000, False
    for k, v in kw.items():
        setattr(EB, k, v)


for a, b, want in (("app-id", "", False), ("", SECRET, False), ("app-id", SECRET, True)):
    os.environ.update(EBAY_CLIENT_ID=a, EBAY_CLIENT_SECRET=b)
    check(f"API mode with {'both keys' if want else 'one key'}", m.api_enabled(), want)
EB.stock = [item(200 + i, f"Espeon 1/75 card {i}") for i in range(3)] + [item(200, "Espeon 1/75 card 0")]
restart()
r = F()
check("listings come back once each, on a real page", ([x["item_id"] for x in r], r.page_ok), ([I(200), I(201), I(202)], True))
F("lugia")
check("one token serves many searches, and the website is never touched", (EB.tokens, EB.searches, EB.web), (1, 2, 0))
Clock.t += 7000
F()
check("...a new one is fetched before it expires (2 h)", EB.tokens, 2)
restart(search_code=lambda n: 401 if n == 1 else 200)
check("a token eBay stopped accepting is replaced at once", (len(F()), EB.tokens, EB.searches), (3, 2, 2))
restart()
ok("sold prices aren't in the public API: skipped without a call", isinstance(quiet(F, sold=True), m.EbayBlocked) and not EB.searches)
restart(search_code=lambda n: 500 if n <= 2 else 200)
check("a server error is retried", (len(quiet(F)), EB.searches), (3, 3))
restart(search_code=500)
ok("...three times, then this search fails", isinstance(quiet(F), m.EbayApiError) and EB.searches == 3)
ok("...without stopping the others", not m.ebay_blocked())
for _i in range(m.BLOCK_AFTER_FAILED_SEARCHES - 1):
    quiet(F)
ok("...until 15 in a row failed: the breaker opens", m.ebay_blocked() and not m.block_parked())
restart(search_code=400)
ok("a search eBay calls malformed fails alone, without a retry",
   isinstance(quiet(F), m.EbayApiError) and EB.searches == 1 and m.EBAY_BLOCK["fails"] == 0)

restart(token_code=401)
ok("rejected keys: no search can run", isinstance(quiet(F), m.EbayBlocked) and m.EBAY_BLOCK["reason"] == "keys")
check("...after 3 tries, so a hiccup doesn't stop the monitor", (EB.tokens, EB.searches), (3, 0))
ok("...the run ends at once (its keys can't change), and later searches cost nothing",
   m.block_parked() and isinstance(quiet(F), m.EbayBlocked) and EB.tokens == 3)
ok("...the notice quotes eBay and says what to do", "HTTP 401 invalid_client client authentication failed" in m.block_notice()[1]
   and "EBAY_CLIENT_SECRET" in m.block_notice()[1])
restart(search_code=403)
quiet(F)
ok("keys without access to the search: named as such, with eBay's words",
   m.EBAY_BLOCK["reason"] == "denied" and "Insufficient permissions" in m.block_notice()[1] and m.block_parked())
def use_up():
    EB.day, EB.used = m._api_next_reset(), EB.quota


restart()
use_up()
quiet(F)
_wait = m.EBAY_BLOCK["next_probe"] - m.time.monotonic()
_reset = (m._api_next_reset() - Clock.now()).total_seconds()
ok("a used-up daily quota waits for the reset, and never parks",
   m.EBAY_BLOCK["reason"] == "quota" and _reset < _wait <= _reset + 61 and not m.block_parked(), (_wait, _reset))
restart(search_code=lambda n: 429 if n == 1 else 200)
check("...429 with calls left (too fast for a moment) is just tried again", (len(quiet(F)), m.ebay_blocked()), (3, False))
restart(search_code=429)
_r = [quiet(F) for _i in range(2)]
ok("...and if it goes on, an ordinary failure: nobody is told the quota is used up",
   all(isinstance(r, m.EbayApiError) for r in _r) and m.EBAY_BLOCK["reason"] is None and EB.searches == 6)
restart()
use_up()
m.API.update(used=5000, reset=m._api_next_reset())
_rq, m._api_read_quota = m._api_read_quota, lambda: None
quiet(F)
m._api_read_quota = _rq
ok("...the monitor's own count decides when eBay's can't be read", m.EBAY_BLOCK["reason"] == "quota")

print("== the daily quota ==")
_winter, _summer = datetime(2026, 12, 23, 18, tzinfo=timezone.utc), datetime(2027, 7, 1, 6, 59, tzinfo=timezone.utc)
check("eBay's day ends at midnight Pacific: 08:00 UTC in winter", m._api_next_reset(_winter), datetime(2026, 12, 24, 8, tzinfo=timezone.utc))
check("...07:00 UTC in summer", m._api_next_reset(_summer), datetime(2027, 7, 1, 7, tzinfo=timezone.utc))
with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
    REAL = json.load(f)
keys()
real = m.effective_config(REAL)
check("API mode replaces the website's back-to-back cadence", (real["poll_interval_seconds"], real["sweep_interval_seconds"]), (6300, 120))
check("...config \"api\" wins, numbers only", [m.effective_config({**REAL, "api": {"sweep_interval_seconds": 60, "poll_interval_seconds": "x",
      "watches": []}})[k] for k in ("sweep_interval_seconds", "poll_interval_seconds")], [60, 6300])
ok("...and it leaves the watches alone", real["watches"] is REAL["watches"])
_long = [q for q in [q for w in REAL["watches"] for q in m.watch_queries(w) + [w.get("price_band_query") or ""]]
         + [s.get("api_query") or s["query"] for s in REAL["sweeps"]] if len(q) > m.API_QUERY_CHARS]
check("no configured search is longer than the API allows", _long, [])
_warn = lambda cfg: quiet(m.validate_config, cfg)
check("the real config has no API warnings", [w for w in _warn(real) if "api" in w.lower()], [])
ok("a too-long search and a typo in \"api\" are reported",
   any("cuts it at 100" in w for w in _warn({**REAL, "sweeps": [{"query": "(" + "a" * 100 + ")", "watches": []}]}))
   and any("unknown key 'sweeps_interval'" in w for w in _warn({**REAL, "api": {"sweeps_interval": 5}})))
os.environ["EBAY_CLIENT_SECRET"] = ""
ok("one key without the other is reported (and the API stays off)",
   any("only EBAY_CLIENT_ID is set" in w for w in _warn(REAL)) and not m.api_enabled())
keys()

# (one watch per grouped search: the same number of searches, a tenth of the matching work)
SLIM = {**REAL, "sweeps": [{**s, "watches": s["watches"][:1]} for s in REAL["sweeps"]]}
check("(the slimmed config makes the same searches)", [len(m.scan_tasks(m.effective_config(c))) for c in (REAL, SLIM)], [9, 9])
for _quota, _name in ((5000, "the default quota"), (2000, "a much smaller quota")):
    fresh_db(f"day{_quota}")
    Clock.start, Clock.t = datetime(2026, 12, 24, 8, 0, 5, tzinfo=timezone.utc), 0.0     # a new quota day
    restart(quota=_quota, stock=[item(1, "One Piece Luffy ST26-005 SP English", 600)])     # (one match: healthy)
    POSTS.clear()
    _peak, _lg, _full = 0, "", 0
    while Clock.now() < datetime(2026, 12, 25, 7, 55, tzinfo=timezone.utc):
        _code, _out, _seg = segment(SLIM, minutes=min(105, (datetime(2026, 12, 25, 7, 55, tzinfo=timezone.utc)
                                                            - Clock.now()).total_seconds() / 60))
        _peak, _lg = max(_peak, EB.used), _lg + _seg
        _full += len(re.findall(r"\(full scan", _seg))
        Clock.t += 60                                                  # the next segment starts
    ok(f"a day of the real config fits {_name} ({_peak:,} of {_quota:,} calls, {_full} full passes)",
       0.70 * _quota < _peak <= 0.96 * _quota and "used up" not in _lg and EB.web == 0 and not POSTS, (_peak, POSTS))
m.API.update(limit=5000, used=0, reset=Clock.now() + timedelta(hours=1))
_n = [m.full_pass_searches(real), round(m.calls_for_full_pass(real, [{"every": 120}, {"every": 1800}, {"every": 0}]))]
check("a full pass needs its own calls and a third of what the fast searches take until the reset", _n[1] - _n[0], round((30 + 2) / 3))
ok("...the log shows the count", re.search(r"API calls today [\d,]+ of 2,000, intervals x\d", _lg))

print("== a long block: said once, parked, and few requests ==")
keys(False)
T = ["espeon neo {}".format(x) for x in ("holo", "1/75", "discovery", "rare", "psa", "english")]
CFG = {"poll_interval_seconds": 0, "min_request_interval_seconds": 5.0, "notify_user": "42", "price_drop_pct": 5,
       "watches": [{"name": n, "queries": [t.replace("espeon", n.lower()) for t in T], "require": [n.lower()],
                    "grades": ["ungraded", "psa10"], "language": "any",
                    "price_alerts": [{"grade": "psa10", "below": 500, "mention": "42"}]} for n in ("Espeon", "Lugia", "Umbreon")],
       "sweeps": [{"query": "(espeon,lugia,umbreon)", "watches": ["Espeon", "Lugia", "Umbreon"]}],
       "sweep_interval_seconds": 30, "price_band_interval_seconds": 600}
WORDS = "{} neo discovery holo 1/75 rare english psa 10"


def stock(first, count, name, minutes, price=900.0):
    return [item(first + i, WORDS.format(name), price + i, minutes=minutes + i) for i in range(count)]


Clock.start, Clock.t = datetime(2026, 11, 9, 20, 0, tzinfo=timezone.utc), 0.0
db = fresh_db("block")
restart(site=True, stock=stock(1000, 20, "Espeon", 500) + stock(2000, 20, "Lugia", 500) + stock(3000, 20, "Umbreon", 500))
POSTS.clear(); CARDS.clear()
segment(CFG, minutes=5)
check("before the block: the site is searched, the first run is silent", (POSTS, CARDS, m.meta_get(db, "health", "ok")), ([], [], "ok"))
EB.stock += [item(1100, WORDS.format("Espeon"), 450, minutes=1)]
segment(CFG, minutes=5)
check("...a new listing under a target pings", [(c["id"], c["mention"]) for c in CARDS], [(I(1100), "42")])
shutil.copy(m.DB_PATH, os.path.join(_TMPD, "today.db"))      # (used again further down)
EB.site = False
EB.web = 0
_t0 = Clock.now()
check("the block starts: the run goes on, checking every 15 min, and queues its successor", workflow_run(CFG), 1)
ok("...one notice, with an @mention", len(POSTS) == 1 and POSTS[0]["mention"] == "42" and not POSTS[0]["silent"]
   and "refusing the monitor's searches" in POSTS[0]["text"] and "#official-ebay-api" in POSTS[0]["text"], POSTS)
check("...carried on by the second segment, not found out afresh", json.loads(m.meta_get(db, "ebay_block"))["parked"], False)
ok("...with few requests", EB.web < 15 * 7 + 16 * 8, EB.web)
_runs = 0
while workflow_run(CFG) and _runs < 10:
    _runs += 1
_h = (Clock.now() - _t0).total_seconds() / 3600
ok(f"after 6 h it parks: the chain ends ({_h:.1f} h after the block began)", _runs < 10 and 6 <= _h <= 8, (_runs, _h))
ok("...saved for the next run and the watchdog", json.loads(m.meta_get(db, "ebay_block"))["parked"] is True)
Clock.t += 4 * 3600
workflow_run(CFG)
_before, EB.web = file_hash(), 0
Clock.t += 1800
code, out, log = segment(CFG)
check("a schedule fire before the next check is due: no request, exit 0, nothing queued",
      (EB.web, code, out.get("parked"), "parked: eBay has refused" in log), (0, 0, "1", True))
check("...and seen.db isn't touched (no commit)", file_hash(), _before)
Clock.t += 3 * 3600
_t = Clock.t
check("a due one: a single search (4 tries), then it ends again", (workflow_run(CFG), EB.web, Clock.t - _t < 120), (0, 8, True))
EB.web, _n = 0, 0
while Clock.now() < _t0 + timedelta(days=4):
    Clock.t += 5.5 * 3600
    _n += 1
    if workflow_run(CFG):
        ok("a parked monitor queued a run", False)
ok(f"four days on: {EB.web} requests in {_n} checks, and no second notice", EB.web == 8 * _n and len(POSTS) == 1, POSTS)
_w = EB.web
Clock.t += 600
segment(CFG, hand=True)
check("Run workflow checks at once", EB.web - _w, 8)

print("== eBay answers again: no flood ==")
CARDS.clear()
EB.site = True
for it in EB.stock[:7]:                                    # known Espeons, cut meanwhile: one to $600, six under the target
    it["price"]["value"] = "600.00" if it["legacyItemId"] == I(1000) else "480.00"
EB.stock += (stock(4000, 40, "Espeon", 300) + stock(5000, 40, "Lugia", 300) + stock(6000, 8, "Lugia", 400, 300.0)
             + stock(8000, 60, "Umbreon", 300, 1500.0)     # Umbreon asks went up: the known ones at $900 look cheap now
             # ...and so do these, which only the grouped search finds
             + [item(9000 + i, "Umbreon promo english psa 10", 900 + i, minutes=300 + i) for i in range(10)])
Clock.t += 4 * 3600
code, out, log = segment(CFG, minutes=5)
ok("one message says it's over, and what was left out",
   len(POSTS) == 2 and POSTS[1]["title"].startswith("✅") and "since Nov 9 were recorded without a ping, except up to 3 per card" in POSTS[1]["text"], POSTS[1:])
check("158 listings went up meanwhile: at most 3 per watch ping, all under a target (new, or known and cut)",
      sorted((c["watch"], c["event"], c["mention"]) for c in CARDS), [("Espeon", "price_alert", "42")] * 3 + [("Lugia", "new", "42")] * 3)
check("...the others are known now", m.db_connect().execute("SELECT COUNT(*) FROM seen WHERE item_id>=?", (I(4000),)).fetchone()[0], 158)
check("...the run goes on as before", (code, out, m.meta_get(db, "health"), m.meta_get(db, "ebay_block"), m.meta_get(db, "block_notice")),
      (0, {}, "ok", "", ""))
CARDS.clear()
EB.stock += [item(7000, WORDS.format("Umbreon"), 950, minutes=1)]
check("...and the chain with it", workflow_run(CFG, minutes=3), 1)
check("a new listing pings again", [(c["id"], c["event"]) for c in CARDS], [(I(7000), "new")])

Clock.t += 86400 * 2                                       # nothing for two days, and a rules edit meanwhile
_edited = json.loads(json.dumps(CFG))
_edited["watches"][2].update(max_price=5000, price_alerts=[{"grade": "psa10", "below": 1000, "mention": "42"}])
EB.stock += stock(9100, 12, "Umbreon", 600, 700.0)
CARDS.clear()
segment(_edited, minutes=5)
ok("a watch edited during the gap: at most 3 pings, all under its new target",
   1 <= len(CARDS) <= 3 and {(c["watch"], c["mention"]) for c in CARDS} == {("Umbreon", "42")}, CARDS)
segment(CFG, minutes=3)

print("== a block that comes and goes doesn't @mention every time ==")
POSTS.clear()
EB.site = False
segment(CFG, minutes=20)
EB.site = True
segment(CFG, minutes=3, hand=True)
EB.site = False
segment(CFG, minutes=20)
check("down, up, down again within a day: one @mention", [(p["title"][:1], p["mention"], p["silent"]) for p in POSTS],
      [("⚠", "42", False), ("✅", None, False), ("⚠", None, True)])

print("== today's outage: announced daily by the old code ==")
m.DB_PATH = os.path.join(_TMPD, "today.db")
db = m.db_connect()
Clock.start, Clock.t = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc), 0.0
for k, v in (("health", "down"), ("health_notice_at", "2026-12-23T10:31:32+00:00")):
    m.meta_set(db, k, v)
db.execute("DELETE FROM meta WHERE key IN ('last_answer_at', 'resume_mark', 'ebay_block', 'block_notice')")
db.execute("UPDATE pings SET ts='2026-11-09T21:25:38+00:00'")
db.commit()
restart()
POSTS.clear()
code, out, log = segment(CFG)
ok("one last message, silent: since when, why, and what brings alerts back",
   len(POSTS) == 1 and POSTS[0]["silent"] and POSTS[0]["mention"] is None and "since Nov 9" in POSTS[0]["text"]
   and "The daily reminder stops here" in POSTS[0]["text"] and "https://github.com/owner/repo#official-ebay-api" in POSTS[0]["text"], POSTS)
check("...parked right away (it has lasted six weeks), exit 0", (out.get("parked"), code), ("1", 0))
_st = json.loads(m.meta_get(db, "ebay_block"))
check("...dated to when eBay last answered", _st["since"], "2026-11-09T21:25:38+00:00")
for _i in range(12):
    Clock.t += 6 * 3600
    workflow_run(CFG)
check("...and nothing more for three days", len(POSTS), 1)

print("== API keys are added ==")
CARDS.clear(); POSTS.clear()
keys()
EB.web, EB.token_code = 0, 401
Clock.t += 600                                              # not due for the website: doesn't matter
code, out, log = segment(CFG, hand=True)
ok("wrong keys: said at once, with an @mention, and the run ends", len(POSTS) == 1 and POSTS[0]["mention"] == "42"
   and "rejected the API keys" in POSTS[0]["text"] and out.get("parked") == "1" and code == 0, POSTS)
Clock.t += 3600
check("...once: the next runs try again quietly, queue nothing", (workflow_run(CFG), len(POSTS), EB.tokens > 3), (0, 1, True))
EB.token_code = 200
EB.stock = stock(4000, 150, "Espeon", 300) + stock(5000, 150, "Lugia", 300) + stock(6000, 8, "Lugia", 400, 300.0) \
    + [item(7100, WORDS.format("Umbreon"), 950, minutes=2)]
code, out, log = segment(CFG, hand=True)
ok("right keys: alerts are back, through the API", len(POSTS) == 2 and "official API now" in POSTS[1]["text"]
   and "since Nov 9 were recorded" in POSTS[1]["text"] and code == 0 and not out, POSTS[1:])
check("...no flood: 3 under a target, and the one listed 2 minutes ago", sorted((c["watch"], c["mention"]) for c in CARDS),
      [("Lugia", "42")] * 3 + [("Umbreon", None)])
check("...and the website was left alone throughout", EB.web, 0)
CARDS.clear()
EB.stock += [item(7200, WORDS.format("Espeon"), 480, minutes=1), item(7201, WORDS.format("Espeon"), 470, minutes=1,
                                                                         itemGroupType="SELLER_DEFINED_VARIATIONS")]
check("the chain runs on", workflow_run(CFG), 1)
check("...a listing under a target @mentions, one with several variations just pings",
      sorted((c["id"], c["mention"]) for c in CARDS), [(I(7200), "42"), (I(7201), None)])
POSTS.clear()
EB.search_code = 403
Clock.t += 86400
segment(CFG, minutes=30)
ok("access withdrawn later: found by a fast search or a full pass, said at once", len(POSTS) == 1 and "refused the search" in POSTS[0]["text"])
EB.search_code = 200
Clock.t += 3600
segment(CFG, minutes=10)
check("...and it comes back by itself", (len(POSTS), POSTS[-1]["title"][:1]), (2, "✅"))
POSTS.clear()
use_up()
code, out, log = segment(CFG)
ok("a used-up quota: one silent note, the chain stays", len(POSTS) == 1 and POSTS[0]["silent"] and "API calls are used up" in POSTS[0]["text"]
   and not out and code == 0, POSTS)
_left = Clock.t
segment(CFG)
ok("...the next segment waits it out instead of spinning", Clock.t - _left > 100 * 60 and len(POSTS) == 1)
keys(False)

print("== notices as Discord gets them ==")
m.send_simple_discord = _REAL_SIMPLE
_sent = []
_real_post = m.requests.post
m.requests.post = lambda url, json=None, timeout=None, **k: _sent.append(json) or Resp(204)
m.send_simple_discord("https://discord.test/wh", "t", "x", 1, silent=True)
m.send_simple_discord("https://discord.test/wh", "t", "x", 1, mention="42")
check("silent: Discord's no-notification flag; an @mention: a real one", [(p.get("flags"), p.get("content")) for p in _sent],
      [(4096, None), (None, _sent[1].get("content"))])
ok("...", "<@42>" in (_sent[1].get("content") or ""))
m.requests.post = _real_post


def _down(*a, **k):
    raise m.requests.ConnectionError("discord is down")


db = fresh_db("undelivered")
new_process()
m.EBAY_BLOCK.update(fails=15, since=FakeDatetime.now(timezone.utc))
m.send_simple_discord = _down
quiet(m.announce_block, db, CFG, "https://discord.test/wh")
m.send_simple_discord = _simple
POSTS.clear()
quiet(m.announce_block, db, CFG, "https://discord.test/wh")
quiet(m.announce_block, db, CFG, "https://discord.test/wh")
check("a notice Discord didn't take is sent on the next pass, once", len(POSTS), 1)

print("== the watchdog and a parked monitor ==")
_spec = importlib.util.spec_from_file_location("watchdog", os.path.join(ROOT, ".github", "watchdog.py"))
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)
wd.DB = m.DB_PATH = os.path.join(_TMPD, "wd.db")
wd.REPO = "owner/repo"
_iso = lambda h: (datetime.now(timezone.utc) - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
wd.workflow_state = lambda: "active"
wd.failed_steps = lambda rid: ["Run monitor (segment 1, ~105 min)"]
db = m.db_connect()
m.meta_set(db, "health", "down")
WD, DISP = [], []
wd.discord = lambda msg, mention=True: WD.append((msg, mention)) or True


def watch(parked, idle_h, conclusion="success", status="completed", dispatch=True, runs=True):
    WD.clear(); DISP.clear()
    m.meta_set(db, "ebay_block", json.dumps({"since": "x", "parked": parked}) if parked is not None else "")
    wd.dispatch_monitor = lambda: DISP.append(1) or dispatch
    wd.recent_runs = lambda: ([{"databaseId": 1, "createdAt": _iso(idle_h + 1), "updatedAt": _iso(idle_h), "status": status,
                                "conclusion": conclusion}] if runs else None)
    wd.seen_db_commit_age_hours = lambda: idle_h
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        wd.main()
    return len(WD), len(DISP)


check("parked, idle for 5.5 h: nothing to report, nothing to start", watch(True, 5.5), (0, 0))
check("parked, no check for 7 h: one is queued, quietly", watch(True, 7), (0, 1))
check("...if that fails, it says so", watch(True, 7, dispatch=False), (1, 1))
check("a crash is reported even then", watch(True, 1, conclusion="failure")[0], 1)
check("GitHub's API down, parked: 12 h without a commit is normal, 31 h isn't", (watch(True, 12, runs=False)[0], watch(True, 31, runs=False)[0]), (0, 1))
check("not parked: a dropped chain is restarted as before", (watch(False, 1), watch(None, 1)), ((1, 1), (1, 1)))
db.close()
wd.DB = os.path.join(_TMPD, "missing.db")
ok("no database: not parked, and none is created", not wd.monitor_parked() and not os.path.exists(wd.DB))

print("== the corpus tool goes through the API too ==")
_spec = importlib.util.spec_from_file_location("corpus", os.path.join(ROOT, "tools", "corpus.py"))
corpus = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(corpus)
keys()
restart(stock=[item(1, "Mew ex 232/091 PSA 10", 1500), item(2, "Mew ex 232/091 PSA 10", 2500)])
os.environ["CORPUS_QUERIES"] = "mew ex 232/091|_sop=15&_udhi=2300&LH_BIN=1;mew"
_out, sys.argv = os.path.join(_TMPD, "corpus.json"), ["corpus.py", os.path.join(_TMPD, "corpus.json")]
quiet(corpus.main)
os.environ.pop("CORPUS_QUERIES")
with open(_out, encoding="utf-8") as f:
    check("...its price limits included, without touching the website", ([len(c["items"]) for c in json.load(f)["corpus"]], EB.web), ([1, 2], 0))
keys(False)

print("== the workflow ==")
_scan = [s for s in STEPS if s["scan"]]
check("both segments get the API secrets", [all(f"{k}: ${{{{ secrets.{k} }}}}" in s["text"] for k in ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"))
                                             for s in _scan], [True, True])
ok("the keys and tokens never reached a log or a notice", not NOTE.search(LOG.getvalue()) and not any(NOTE.search(p["text"]) for p in POSTS),
   NOTE.findall(LOG.getvalue())[:3])
ok("nothing was sent to the website in API mode, nothing to the API without keys", all(s["_token"] for s in EB.sent))

print("\n==== RESULT ====")
if fails:
    print("FAILURES:", fails)
    sys.exit(1)
print("ALL PASSED")
