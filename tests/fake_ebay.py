"""The fake outside world of the offline API tests (tests/test_api.py, tests/test_api_cards.py, tests/test_photo.py):
eBay's website and API, the photo check, Discord and a clock. The real fetch, scan and main() code runs against them, driven by the real
steps of monitor.yml. No network, no real waiting.
"""
import base64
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
import types
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ebay_monitor as m
import market

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass
for _k in ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "DISCORD_WEBHOOK_URL", "GITHUB_OUTPUT", "GITHUB_EVENT_NAME",
           "GITHUB_ACTOR", "GITHUB_REPOSITORY", "TCGPL_API_KEY"):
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


m.datetime = market.datetime = FakeDatetime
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


class NoPrices:
    """The market price sources, out of reach (tests/test_market.py has working ones). Never the real ones."""
    RequestException, ConnectionError = m.requests.RequestException, m.requests.ConnectionError

    @staticmethod
    def get(url, **kw):
        raise m.requests.ConnectionError("offline")


market.requests = NoPrices


def I(n):
    return str(286000000000 + n)     # a listing number


def item(n, title, price=100.0, minutes=60 * 24, cur="USD", country="US", opts=("FIXED_PRICE",), slab=None, **kw):
    """One listing as the API returns it, first listed `minutes` ago. `slab`: a graded card, with what its seller
    entered: ("PSA", "10", "certificate number"), or () for nothing. Keys starting with _ are the fake's own
    (_name: the card name in its item details; _condition: an ungraded card's condition there; _looks: what its photo
    shows)."""
    if slab is not None:
        kw = {"condition": "Graded", "conditionId": "2750", "_slab": slab, **kw}
    if kw.get("_looks"):                       # a photo of its own
        kw.setdefault("image", {"imageUrl": f"https://i.ebayimg.com/images/g/{n}/s-l225.jpg"})
    n, at = I(n), Clock.ago(minutes=minutes).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"itemId": f"v1|{n}|0", "legacyItemId": n, "title": title,
            "price": {"value": f"{price:.2f}", "currency": cur}, "buyingOptions": list(opts),
            "itemLocation": {"postalCode": "902**", "country": country}, "condition": "Ungraded", "conditionId": "4000",
            "image": {"imageUrl": "https://i.ebayimg.com/images/g/abc/s-l225.jpg"},
            "itemWebUrl": f"https://www.ebay.com/itm/{n}?hash=item1", "itemOriginDate": at, "itemCreationDate": at,
            **kw}


GRADERS = {"PSA": "Professional Sports Authenticator (PSA)", "BGS": "Beckett Grading Services (BGS)",
           "CGC": "Certified Guaranty Company (CGC)", "TAG": "Technical Authentication & Grading (TAG)"}
ITEM_URL = "https://api.ebay.com/buy/browse/v1/item/"


class Ebay:
    """eBay. `site`: the website answers (True) or refuses everything (False). `stock`: the listings, as
    API items; a search returns those whose title has every query word (an OR group: any of them; "-word": not
    that one), or those filed under a catalogue number. `on_search`: called before each search."""

    def __init__(self):
        self.site, self.stock, self.quota = False, [], 5000
        self.token_code, self.search_code, self.details_code = 200, 200, 200
        self.on_search = lambda: None
        self.reset()

    def reset(self):
        self.web, self.tokens, self.searches, self.quota_reads, self.sent, self.details = 0, 0, 0, 0, [], []
        self.used, self.day = 0, None
        self.stuck = None                     # (count, reset): what its usage service says instead of today's numbers

    def find(self, q):
        groups = [g.lower().split(",") for g in re.findall(r"\(([^)]*)\)", q)]
        words = re.sub(r"\([^)]*\)", " ", q).lower().split()
        out = []
        for it in self.stock:
            t = it["title"].lower()
            if all((w[1:] not in t) if w[0] == "-" else w in t for w in words) and all(any(a.strip() in t for a in g) for g in groups):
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
    def post(self, url, auth=None, data=None, timeout=None, params=None, headers=None, json=None):
        if url == m.API_PICTURE_URL:           # a search by picture: here one that says what it shows (see Photos)
            return self.get(url, params, headers, timeout, picture=base64.b64decode(json["image"]).decode())
        assert url == "https://api.ebay.com/identity/v1/oauth2/token", url
        assert auth == ("app-id", SECRET) and data["grant_type"] == "client_credentials", (auth, data)
        self.tokens += 1
        Clock.t += 0.3
        if self.token_code != 200:
            return Resp(self.token_code, {"error": "invalid_client", "error_description": "client authentication failed"})
        return Resp(200, {"access_token": f"token-{self.tokens}", "expires_in": 7200})

    def get(self, url, params=None, headers=None, timeout=None, picture=None):
        assert headers["Authorization"].startswith("Bearer token-"), headers
        assert headers["X-EBAY-C-MARKETPLACE-ID"] == "EBAY_US", headers
        reset = m._api_next_reset()
        if self.day != reset:
            self.day, self.used = reset, 0
        if "rate_limit" in url:
            self.quota_reads += 1
            at = reset.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            count, until = self.stuck or (self.used, reset)
            rate = {"count": count, "limit": self.quota, "remaining": max(0, self.quota - count),
                    "reset": until.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "timeWindow": 86400}
            bulk = {"count": 0, "limit": 5000, "remaining": 5000, "reset": at, "timeWindow": 86400}
            return Resp(200, {"rateLimits": [{"apiContext": "buy", "apiName": "browse", "apiVersion": "v1", "resources": [
                {"name": "buy.browse", "rates": [rate]}, {"name": "buy.browse.item.bulk", "rates": [bulk]}]}]})
        if url.startswith(ITEM_URL):
            return self.get_item(unquote(url[len(ITEM_URL):]))
        assert url == "https://api.ebay.com/buy/browse/v1/item_summary/search" + ("_by_image" if picture else ""), url
        self.on_search()
        self.searches += 1
        self.sent.append(dict(params, _token=headers["Authorization"], _at=Clock.now(), **({"_picture": picture} if picture else {})))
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
        names = re.search(r",Card Name:\{([^}]*)\}", params.get("aspect_filter", ""))
        assert ("q" in params) != ("epid" in params) or ((names or params["category_ids"] == "183454") and "epid" not in params), params
        assert len(params.get("q", "")) <= 100, params
        found = [it for it in self.stock if it.get("epid") == params["epid"]] if "epid" in params else self.find(params.get("q", ""))
        if picture:
            found = [it for it in found if it.get("_looks") == picture]
        if names:
            found = [it for it in found if it.get("_name") in names.group(1).split("|")]
        cond = re.search(r"conditionIds:\{([\d|]+)\}", params["filter"])
        if cond:
            found = [it for it in found if it["conditionId"] in cond.group(1).split("|")]
        if "aspect_filter" in params:       # what sellers entered about a slab; only within a category
            assert params["category_ids"] == "183454" and params["aspect_filter"].startswith("categoryId:183454,"), params
            asked = dict(re.findall(r",(Professional Grader|Grade):\{([^}]*)\}", params["aspect_filter"]))
            assert asked and "Grade" in asked, params
            found = [it for it in found if it.get("_slab") and it["_slab"][1] in asked["Grade"].split("|")
                     and GRADERS[it["_slab"][0]] == asked.get("Professional Grader", GRADERS[it["_slab"][0]])]
        if "buyingOptions:{FIXED_PRICE}" in params["filter"]:
            found = [it for it in found if "FIXED_PRICE" in it["buyingOptions"]]
        pr = re.search(r"price:\[([\d.]*)\.\.([\d.]+)\]", params["filter"])
        low = re.search(r"price:\[(\d+\.\d\d)\]", params["filter"])         # ("from $100")
        if low:
            found = [it for it in found if float(it["price"]["value"]) >= float(low.group(1))]
        if pr:
            found = [it for it in found if float(pr.group(1) or 0) <= float(it["price"]["value"]) <= float(pr.group(2))]
        # As eBay's own servers do it: newest first goes by an item's FIRST listing, the date filter by the current one.
        since = re.search(r"itemStartDate:\[([\dT:-]+)Z\]", params["filter"])
        if since:
            found = [it for it in found if it["itemCreationDate"][:19] >= since.group(1)]
        assert ("itemStartDate" in params["filter"]) == bool(since), params["filter"]
        found.sort(**({"key": lambda it: float(it["price"]["value"])} if params.get("sort") == "price"
                      else {"key": lambda it: it["itemOriginDate"], "reverse": True}))
        page = found[int(params.get("offset") or 0):][:int(params["limit"])]
        page = [{k: v for k, v in it.items() if not k.startswith("_")} for it in page]
        return Resp(200, {"total": len(found), **({"itemSummaries": page} if page else {})})

    def get_item(self, item_id):
        self.details.append(item_id.split("|")[1])
        Clock.t += 0.4
        self.used += 1
        if self.details_code != 200:
            return Resp(self.details_code, {"errors": [{"errorId": 12000, "message": "x"}]})
        it = next((it for it in self.stock if it["itemId"] == item_id), None)
        if it is None:
            return Resp(404, {"errors": [{"errorId": 11001, "message": "The specified item Id was not found."}]})
        slab = it.get("_slab") or ()
        names = ("Professional Grader", "Grade", "Certification Number")
        return Resp(200, {**{k: v for k, v in it.items() if not k.startswith("_")},
                          **({"price": {"value": f"{it['_own']:.2f}", "currency": "USD"}} if it.get("_own") else {}), "conditionDescriptors": [
            {"name": n, "values": [{"content": GRADERS.get(v, v)}]} for n, v in zip(names, slab)]
            + ([{"name": "Card Condition", "values": [{"content": it["_condition"]}]}] if it.get("_condition") else []),
            "localizedAspects": [{"type": "STRING", "name": "Card Number", "value": it["_number"]}] if it.get("_number") else [],
            "estimatedAvailabilities": [{"estimatedAvailabilityStatus": "OUT_OF_STOCK" if it.get("_gone") else "IN_STOCK"}]})


EB = Ebay()


class Photos:
    """The photo check (photo_check.py) without its packages or any picture. `off`: why it can't work ("" = it can). A
    listing's photo shows what its "_looks" says: a card's photo "art", or anything else; `answer`: more about it."""
    off, reachable, answer, asked, looked, closed = "not in this test", True, {}, [], [], 0

    @classmethod
    def reset(cls, off=""):
        cls.off, cls.reachable, cls.answer, cls.asked, cls.looked, cls.closed = off, True, {}, [], [], 0

    @classmethod
    def see(cls, url, cards):
        if not cls.reachable:
            return {"error": "photo not loaded"}
        shows = next((it.get("_looks") for it in EB.stock if it["image"]["imageUrl"].split("/s-l")[0] == url.split("/s-l")[0]), None)
        name = next((n for n, c in cards.items() if c["art"] == shows), None)
        if name is None:
            return {"watch": None, "sure": False, "other": True, "why": "other artwork"}
        return {"watch": name, "sure": True, "other": False, "why": "number on the card", "grade": None, "points": 99, "cells": 20,
                **cls.answer.get(shows, {})}


class FakePhotoCheck:
    def __init__(self):
        self.done = []

    def ask(self, item, url, cards, graded=None):
        Photos.asked.append(item)
        self.done.append((item, Photos.see(url, cards)))

    def answers(self):
        out, self.done = self.done, []
        return out

    def ready(self):
        return bool(self.done)

    def wait(self, seconds):
        _sleep(min(seconds, 1.0) if self.done else seconds)

    def now(self, url, cards, graded=None, seconds=6.0):
        Photos.looked.append(url)
        Clock.t += 2
        return Photos.see(url, cards)

    def picture(self, url):
        return next((it["_looks"].encode() for it in EB.stock if it["image"]["imageUrl"].split("/s-l")[0] == url.split("/s-l")[0]), None)

    def speed(self):
        return "median 1.0 s"

    def close(self):
        Photos.closed += 1


sys.modules["photo_check"] = types.SimpleNamespace(why_off=lambda: Photos.off, PhotoCheck=FakePhotoCheck)


class WebSession:
    get = staticmethod(lambda *a, **k: EB.web_get(*a, **k))


m._build_session = lambda: WebSession()
POSTS, CARDS = [], []        # Discord: status notices, listing pings


def _simple(url, title, text, color, mention=None, silent=False):
    POSTS.append({"title": title, "text": text, "mention": mention, "silent": silent, "at": Clock.now()})


def _card(url, name, lst, grade, event="new", mention=None, **kw):
    CARDS.append({"watch": name, "id": lst["item_id"], "event": event, "mention": mention, "price": lst["price_low"],
                  "grade": grade, "notes": "\n".join(lst.get("_notes") or ()), "unsure": bool(lst.get("_unsure")), "gone": bool(lst.get("_gone")),
                  "at": Clock.now()})


_REAL_SIMPLE = m.send_simple_discord
_REAL_CARD = m.send_discord
m.send_simple_discord, m.send_discord = _simple, _card


def new_process():
    """Forget everything a new Python process would not know."""
    m.EBAY_BLOCK.update(fails=0, since=None, next_probe=0.0, reason=None, detail="")
    m.API.update(token=None, expires=0.0, limit=5000, used=0, reset=None, pace=1.0, last_full=None, warned=set(), pages={}, extra={},
                 details_fails=0, details_from=0.0, quiet=(0, 0, 1.0), uncovered=set())
    m._SESSION = None
    m._API_SESSION = EB
    m.TASK_CLOCK.clear()
    m.SWEEP_STATE.clear()
    m.BAND_TURNS.clear()
    m.TARGET_SEEN.clear()
    m.TARGET_FAILS.clear()
    m.TARGET_HOLD.clear()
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


def quiet_warnings(cfg):
    """validate_config's warnings, without printing them."""
    with contextlib.redirect_stdout(LOG), contextlib.redirect_stderr(LOG):
        return m.validate_config(json.loads(json.dumps(cfg)))


def finish():
    """Clean up, print the result and set the exit code."""
    shutil.rmtree(_TMPD, ignore_errors=True)
    print("\n==== RESULT ====")
    print("FAILURES:" if fails else "ALL PASSED", fails or "")
    sys.exit(1 if fails else 0)


__all__ = [_n for _n in list(globals()) if not _n.startswith("__")]
