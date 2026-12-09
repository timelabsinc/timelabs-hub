#!/usr/bin/env python3
"""Funnel data: the numbers behind /ops/funnel.html (10 Dec 2026).

One sheet for the whole path from first sight to an order, with ads and organic traffic kept apart at every step
and the platforms' own claims kept beside what really happened:

  seen       Meta ad impressions (ads), Google search impressions (organic)
  clicked    Meta link clicks (ads), Google search clicks (organic)
  visited    Google Analytics sessions and unique visitors, by where the visit came from
  viewed     sessions that opened a watch page (view_item)
  carted     sessions that added to cart (add_to_cart)
  checkout   sessions that opened the checkout (begin_checkout, counted from 28 Nov 2026)
  ordered    Shopify orders, each one read for its own trail (ad tags, landing page, journey)

Why three sources and not one: Google Analytics knows where a visit came from but sees only part of the orders,
because Shiprocket's checkout window creates orders through the API. Shopify knows every order but nothing about
ads. Meta knows the ads but counts purchases its own way. So each step is read from the source that can see it,
and the reported numbers (Meta's purchases, Google's purchases) travel alongside so the page can show the gap.

The numbers are worked out here and kept in data/funnel/cache.json. The API (GET /funnel in agent_chat_server.py,
admin only) only ever reads that file, so a slow Google or Shopify call can never hang a page load. A stale file is
refreshed in the background. If one source fails, its last good answer is kept and the page says so.

Meta ads: Labs OS has no token with ads permission (the two Meta tokens in .env are Page tokens for the DM bot and
must not be touched). Until there is one, ad numbers come from data/funnel/meta_ads.json, a snapshot loaded by a
Claude session through its Meta Ads connector. Days after the snapshot are sent as null, never as zero.

Only standard library imports: agent_chat_server.py runs on system Python.
Nothing personal is kept. An order is reduced to its day, its value and one of four trails.
"""
import datetime
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "/root/ops-dashboard"
DATA_DIR = os.path.join(BASE, "data", "funnel")
CACHE = os.path.join(DATA_DIR, "cache.json")
META_FILE = os.path.join(DATA_DIR, "meta_ads.json")
GA_CRED = "/opt/analytics-mcp/credentials.json"
GSC_CRED = "/opt/gsc-mcp/credentials.json"
GA_PROPERTY = "532259097"
GSC_SITE = "sc-domain:timelabsco.in"

HISTORY_FROM = "2026-05-01"   # the first full month Google Analytics has (its first visit is 9 Apr 2026)
MAX_MONTHS = 13               # the sheet never reaches further back than this many months
CACHE_MAX_AGE = 3600          # seconds before a background refresh is started
CHECKOUT_FROM = "2026-11-28"  # Shiprocket's checkout began reporting begin_checkout to Google Analytics this day
BRAND_SEARCH = "time ?lab"    # a Google search that names us (timelabs, time labs, timelab co)
GA_ROW_LIMIT = 100000
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

SEGMENTS = ("all", "paid", "organic")
CHANNELS = ("paid", "search", "social", "dm", "ai", "direct", "other")
STEPS = ("visits", "views", "carts", "checkouts")
GA_EVENTS = {"view_item": "views", "add_to_cart": "carts", "begin_checkout": "checkouts"}
PAID_MEDIUMS = ("banner", "cpa", "cpc", "cpm", "cpv", "display", "ppc")
PAID_GROUPS = ("display", "cross-network")
AD_PARAMS = ("campaign_id", "adset_id", "ad_id", "gclid", "gbraid", "wbraid")
TRAILS = ("paid", "organic", "unknown", "team")
# How far back each view can look, counted in its own buckets. 0 means everything the sheet holds.
RANGES = {"month": (3, 6, 0), "week": (8, 13, 26), "day": (14, 30, 90)}
META_KEYS = {"impr": "impressions", "clicks": "link_clicks", "lpv": "lpv", "spend": "spend", "atc": "add_to_cart",
             "checkouts": "checkouts", "purchases": "purchases", "value": "purchase_value", "chats": "chats",
             "follows": "ig_follows"}


# ----------------------------------------------------------------- small helpers

def _post(url, body, headers=None, form=False, timeout=60):
    data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
    h = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        # Google's error body names the problem and never echoes the token
        raise RuntimeError(f"{e.code} {e.read().decode(errors='replace')[:200]}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"could not reach {urllib.parse.urlsplit(url).netloc}: {e.reason}")


def _google_token(cred_path):
    """Access token from the read-only refresh token the Google MCP servers already use. Read in place, never copied."""
    with open(cred_path) as f:
        c = json.load(f)
    d = _post("https://oauth2.googleapis.com/token", {
        "client_id": c["client_id"], "client_secret": c["client_secret"],
        "refresh_token": c["refresh_token"], "grant_type": "refresh_token"}, form=True, timeout=30)
    return d["access_token"]


def _now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ist_today(now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return now.astimezone(IST).date()


def _month_back(day, months):
    """The first day of the month `months` before the month `day` is in."""
    y, m = day.year, day.month - months
    while m < 1:
        y, m = y - 1, m + 12
    return datetime.date(y, m, 1)


def first_day_for(last_day):
    """Where the sheet starts: a month boundary, so every month and its unique-visitor count is a whole one."""
    return max(datetime.date.fromisoformat(HISTORY_FROM), _month_back(last_day, MAX_MONTHS - 1))


def day_list(first_day, last_day):
    n = (last_day - first_day).days + 1
    return [(first_day + datetime.timedelta(days=i)).isoformat() for i in range(n)]


def week_key(day):
    """Google Analytics' isoYearIsoWeek for a date: weeks run Monday to Sunday."""
    iso = day.isocalendar()
    return f"{iso[0]}{iso[1]:02d}"


def month_key(day):
    return f"{day.year}{day.month:02d}"


def range_list(first_day, last_day):
    """Every look-back the page offers, with the day it starts on. The page slices by these, it never works out its own."""
    out = []
    for grain, sizes in RANGES.items():
        for n in sizes:
            if n == 0:
                start = first_day
            elif grain == "month":
                start = _month_back(last_day, n - 1)
            elif grain == "week":
                monday = last_day - datetime.timedelta(days=last_day.weekday())
                start = monday - datetime.timedelta(weeks=n - 1)
            else:
                start = last_day - datetime.timedelta(days=n - 1)
            start = max(start, first_day)
            out.append({"key": f"{grain}_{n}", "grain": grain, "n": n, "from": start.isoformat()})
    return out


# ----------------------------------------------------------------- Google Analytics

def ga_channel(group, medium):
    """Which channel a Google Analytics session belongs to.

    "paid" is anything that arrived through an ad: a paid medium on the link, or one of Google's paid channel
    groups. The medium is checked first because it is ours (we write the utm tags), while the group is Google's
    guess. Everything else is organic, kept in six parts so Direct and the DM bot's links stay visible on their own.
    _PAID_FILTER below is the same rule written as a Google Analytics filter. Keep the two in step.
    """
    g = (group or "").strip().lower()
    m = (medium or "").strip().lower()
    if "paid" in m or m in PAID_MEDIUMS or g.startswith("paid") or g in PAID_GROUPS:
        return "paid"
    if m == "dm":
        return "dm"
    if g == "organic search":
        return "search"
    if g in ("organic social", "organic video"):
        return "social"
    if g == "ai assistant" or "ai-assistant" in m:
        return "ai"
    if g == "direct":
        return "direct"
    return "other"


def _f(field, **kind):
    return {"filter": dict(fieldName=field, **kind)}


_PAID_FILTER = {"orGroup": {"expressions": [
    _f("sessionMedium", stringFilter={"matchType": "CONTAINS", "value": "paid", "caseSensitive": False}),
    _f("sessionMedium", inListFilter={"values": list(PAID_MEDIUMS), "caseSensitive": False}),
    _f("sessionDefaultChannelGroup", stringFilter={"matchType": "BEGINS_WITH", "value": "paid", "caseSensitive": False}),
    _f("sessionDefaultChannelGroup", inListFilter={"values": list(PAID_GROUPS), "caseSensitive": False}),
]}}
_EVENT_FILTER = _f("eventName", inListFilter={"values": sorted(GA_EVENTS)})


def _segment_filter(segment, extra=None):
    parts = []
    if segment == "paid":
        parts.append(_PAID_FILTER)
    elif segment == "organic":
        parts.append({"notExpression": _PAID_FILTER})
    if extra:
        parts.append(extra)
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else {"andGroup": {"expressions": parts}}


def _ga_batch(token, reports):
    """Run reports five at a time (Google's limit for one call). One list of rows per report, in the order asked."""
    url = f"https://analyticsdata.googleapis.com/v1beta/properties/{GA_PROPERTY}:batchRunReports"
    out = []
    for i in range(0, len(reports), 5):
        chunk = [dict(r, limit=GA_ROW_LIMIT) for r in reports[i:i + 5]]
        got = _post(url, {"requests": chunk}, {"Authorization": "Bearer " + token}).get("reports", [])
        if len(got) != len(chunk):
            raise RuntimeError("Google Analytics answered fewer reports than were asked for")
        for rep in got:
            if int(rep.get("rowCount", 0) or 0) > GA_ROW_LIMIT:
                raise RuntimeError("Google Analytics has more rows than one page holds")
            out.append([[x.get("value", "") for x in r.get("dimensionValues", [])]
                        + [x.get("value", "0") for x in r.get("metricValues", [])] for r in rep.get("rows", [])])
    return out


def _n(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _iso(ga_date):
    return f"{ga_date[:4]}-{ga_date[4:6]}-{ga_date[6:8]}"


def fetch_ga(first_day, last_day, ranges):
    """Everything the page needs from Google Analytics, in one round of batched reports.

    Each traffic segment (all, ads, organic) is asked for on its own, with the segment as a filter, so its visits,
    unique visitors and steps all come from the same question and a row can never show more visitors than visits.
    Steps are sessions in which the event happened, not event counts: one visitor tapping Add to cart three times
    is still one visit that carted. Unique visitors cannot be added up across days, so they are asked for once per
    day, per week, per month and per look-back.
    """
    token = _google_token(GA_CRED)
    span = [{"startDate": first_day, "endDate": last_day}]
    date = [{"name": "date"}]
    asks = []

    def ask(tag, body, flt):
        if flt:
            body["dimensionFilter"] = flt
        asks.append((tag, body))

    for seg in SEGMENTS:
        ask(("day", seg), {"dateRanges": span, "dimensions": date, "metrics": [
            {"name": "totalUsers"}, {"name": "sessions"}, {"name": "ecommercePurchases"}, {"name": "purchaseRevenue"}]},
            _segment_filter(seg))
        ask(("event", seg), {"dateRanges": span, "dimensions": date + [{"name": "eventName"}],
                             "metrics": [{"name": "sessions"}]}, _segment_filter(seg, _EVENT_FILTER))
        ask(("week", seg), {"dateRanges": span, "dimensions": [{"name": "isoYearIsoWeek"}],
                            "metrics": [{"name": "totalUsers"}]}, _segment_filter(seg))
        ask(("month", seg), {"dateRanges": span, "dimensions": [{"name": "yearMonth"}],
                             "metrics": [{"name": "totalUsers"}]}, _segment_filter(seg))
        for i in range(0, len(ranges), 4):        # Google takes four date ranges in one report
            part = ranges[i:i + 4]
            ask(("range", seg, [r["key"] for r in part]), {
                "dateRanges": [{"startDate": r["from"], "endDate": last_day, "name": r["key"]} for r in part],
                "metrics": [{"name": "totalUsers"}]}, _segment_filter(seg))
    by_channel = date + [{"name": "sessionDefaultChannelGroup"}, {"name": "sessionMedium"}]
    ask(("chan",), {"dateRanges": span, "dimensions": by_channel, "metrics": [{"name": "sessions"}]}, None)
    ask(("chan_event",), {"dateRanges": span, "dimensions": by_channel + [{"name": "eventName"}],
                          "metrics": [{"name": "sessions"}]}, _EVENT_FILTER)

    answers = _ga_batch(token, [body for _, body in asks])
    seg_days = {s: {} for s in SEGMENTS}
    users = {"week": {}, "month": {}, "range": {}}
    chan = {}
    for (tag, _), rows in zip(asks, answers):
        kind = tag[0]
        if kind == "day":
            for d, u, s, p, rev in rows:
                slot = seg_days[tag[1]].setdefault(_iso(d), {})
                slot.update(users=int(_n(u)), visits=int(_n(s)), ga_orders=int(_n(p)), ga_sales=round(_n(rev), 2))
        elif kind == "event":
            for d, event, s in rows:
                if event in GA_EVENTS:
                    seg_days[tag[1]].setdefault(_iso(d), {})[GA_EVENTS[event]] = int(_n(s))
        elif kind in ("week", "month"):
            for key, u in rows:
                users[kind].setdefault(key, {})[tag[1]] = int(_n(u))
        elif kind == "range":
            keys = tag[2]
            for row in rows:
                key = row[0] if len(row) > 1 else keys[0]     # one date range comes back without its name
                users["range"].setdefault(key, {})[tag[1]] = int(_n(row[-1]))
        elif kind == "chan":
            for d, group, medium, s in rows:
                slot = chan.setdefault(_iso(d), {}).setdefault(ga_channel(group, medium), {})
                slot["visits"] = slot.get("visits", 0) + int(_n(s))
        elif kind == "chan_event":
            for d, group, medium, event, s in rows:
                if event in GA_EVENTS:
                    slot = chan.setdefault(_iso(d), {}).setdefault(ga_channel(group, medium), {})
                    slot[GA_EVENTS[event]] = slot.get(GA_EVENTS[event], 0) + int(_n(s))
    seen = sorted(d for d, v in seg_days["all"].items() if v.get("visits"))
    return {"seg": seg_days, "chan": chan, "users": users, "from": seen[0] if seen else None, "through": last_day}


# ----------------------------------------------------------------- Search Console

def fetch_gsc(first_day, last_day):
    """{day: [clicks, impressions, brand clicks, brand impressions]} for Google web search.

    Brand rows are searches that name us. They are the cleanest sign of people who went looking for Timelabs after
    seeing it somewhere else. Search Console runs two to three days behind.
    """
    token = _google_token(GSC_CRED)
    url = ("https://www.googleapis.com/webmasters/v3/sites/" + urllib.parse.quote(GSC_SITE, safe="")
           + "/searchAnalytics/query")
    head = {"Authorization": "Bearer " + token}
    base = {"startDate": first_day, "endDate": last_day, "dimensions": ["date"], "rowLimit": 5000}
    brand = dict(base, dimensionFilterGroups=[{"filters": [
        {"dimension": "query", "operator": "includingRegex", "expression": BRAND_SEARCH}]}])
    days = {}
    for r in _post(url, base, head).get("rows", []):
        days[r["keys"][0]] = [int(r.get("clicks", 0)), int(r.get("impressions", 0)), 0, 0]
    for r in _post(url, brand, head).get("rows", []):
        if r["keys"][0] in days:
            days[r["keys"][0]][2:] = [int(r.get("clicks", 0)), int(r.get("impressions", 0))]
    return {"days": days, "from": min(days) if days else None, "through": max(days) if days else None}


# ----------------------------------------------------------------- Shopify orders

ORDERS_QUERY = """query($q: String!, $after: String) {
  orders(first: 100, after: $after, query: $q, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      createdAt cancelledAt test sourceName app { name }
      totalPriceSet { shopMoney { amount } }
      customAttributes { key value }
      customerJourneySummary { lastVisit { source utmParameters { source medium } } }
    }
  }
}"""


def order_trail(app_name, source_name, attrs, journey):
    """One of four trails for an order: paid, organic, team or unknown.

    paid     the visit that placed the order came from an ad: a paid utm_medium (ours are "paid" and "paid_social"),
             or an ad id on the landing link. A bare fbclid is NOT enough: Facebook adds it to every link it shows,
             ad or not.
    team     a draft order, made by hand in Shopify admin for a chat or WhatsApp sale. It had no website visit.
    organic  a website order with a trail that is not an ad: an untagged landing page, a non-ad utm_source, or a
             journey Shopify recorded.
    unknown  a website order with no trail at all. Never counted as organic.
    """
    attrs = attrs or {}
    lv = ((journey or {}).get("lastVisit") or {})
    utm = lv.get("utmParameters") or {}
    mediums = [attrs.get("utm_medium") or "", utm.get("medium") or ""]
    rzp = attrs.get("rzp_3p_utm") or ""            # Razorpay's copy: "utm_source:google||utm_medium:organic"
    for part in rzp.split("||"):
        k, _, v = part.partition(":")
        if k.strip() == "utm_medium":
            mediums.append(v)
    landing = attrs.get("landing_page_url") or ""
    try:
        lq = urllib.parse.parse_qs(urllib.parse.urlsplit(landing).query)
    except ValueError:
        lq = {}
    mediums += lq.get("utm_medium", [])
    for m in mediums:
        m = m.strip().lower()
        if m and ("paid" in m or m in PAID_MEDIUMS):
            return "paid"
    if any(p in lq for p in AD_PARAMS):
        return "paid"
    if (app_name or "") == "Draft Orders" or (source_name or "") == "shopify_draft_order":
        return "team"
    if landing or attrs.get("utm_source") or rzp or utm.get("source") or lv.get("source"):
        return "organic"
    return "unknown"


def fetch_orders(first_day, last_day):
    """[[day, trail, value]] for every order placed from first_day to last_day (India time) that still stands.

    Test and cancelled orders are left out. The order's attributes also hold the buyer's IP address and browser:
    they are read here to find the trail and dropped, never stored.
    """
    sys.path.insert(0, BASE)
    import shopify_api
    start = (datetime.date.fromisoformat(first_day) - datetime.timedelta(days=1)).isoformat()
    rows, after = [], None
    while True:
        d = shopify_api.admin_graphql(ORDERS_QUERY, {"q": "created_at:>=" + start, "after": after})["orders"]
        for o in d["nodes"]:
            if o.get("test") or o.get("cancelledAt"):
                continue
            created = datetime.datetime.fromisoformat(o["createdAt"].replace("Z", "+00:00")).astimezone(IST)
            day = created.date().isoformat()
            if day < first_day or day > last_day:
                continue
            attrs = {a["key"]: a.get("value") or "" for a in (o.get("customAttributes") or [])}
            trail = order_trail((o.get("app") or {}).get("name"), o.get("sourceName"), attrs,
                                o.get("customerJourneySummary") or {})
            value = float(((o.get("totalPriceSet") or {}).get("shopMoney") or {}).get("amount") or 0)
            rows.append([day, trail, round(value, 2)])
        if not d["pageInfo"]["hasNextPage"]:
            return {"orders": rows, "from": first_day, "through": last_day}
        after = d["pageInfo"]["endCursor"]


# ----------------------------------------------------------------- Meta ads (snapshot)

def load_meta(path=None):
    """The Meta ads snapshot, or None. See the module note for why this is a file and not a live call."""
    try:
        with open(path or META_FILE) as f:
            m = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(m, dict) or not isinstance(m.get("daily"), list) or not m.get("as_of"):
        return None
    return m


# ----------------------------------------------------------------- putting it together

def assemble(days, ranges, raw):
    """The page's payload from the raw blocks. A day a source cannot speak for is null, so a gap never reads as zero."""
    ga, gsc, orders, meta = raw.get("ga"), raw.get("gsc"), raw.get("orders"), raw.get("meta")
    blank = [None] * len(days)

    def covered(block, d):
        return bool(block) and (block.get("from") or "9") <= d <= (block.get("through") or "")

    def ga_series(pick, key):
        if not ga:
            return list(blank)
        out = []
        for d in days:
            if not covered(ga, d) or (key == "checkouts" and d < CHECKOUT_FROM):
                out.append(None)
            else:
                out.append((pick(d) or {}).get(key, 0))
        return out

    segs = {}
    for seg in SEGMENTS:
        rows = (ga or {}).get("seg", {}).get(seg, {})
        segs[seg] = {k: ga_series(rows.get, k)
                     for k in ("visits", "users", "views", "carts", "checkouts", "ga_orders", "ga_sales")}
    chan = {}
    for c in CHANNELS:
        chan[c] = {k: ga_series(lambda d, c=c: ((ga or {}).get("chan", {}).get(d) or {}).get(c), k) for k in STEPS}

    meta_days = {r["day"]: r for r in (meta or {}).get("daily", []) if isinstance(r, dict) and r.get("day")}
    meta_block = {"from": min(meta_days) if meta_days else None, "through": (meta or {}).get("as_of")}
    # inside the snapshot, a day with no row is a day the ads did not run: a real zero
    meta_out = {k: [((meta_days.get(d) or {}).get(src, 0) if covered(meta_block, d) and meta_days else None)
                    for d in days] for k, src in META_KEYS.items()}

    gsc_days = (gsc or {}).get("days") or {}
    gsc_out = {k: [((gsc_days.get(d) or [0, 0, 0, 0])[i] if covered(gsc, d) and gsc_days else None) for d in days]
               for i, k in enumerate(("clicks", "impr", "brand_clicks", "brand_impr"))}

    order_out = {}
    for trail in TRAILS:
        n, v = {}, {}
        for day, t, value in (orders or {}).get("orders", []):
            if t == trail:
                n[day] = n.get(day, 0) + 1
                v[day] = v.get(day, 0) + value
        order_out[trail] = {"n": [(n.get(d, 0) if covered(orders, d) else None) for d in days],
                            "v": [(round(v.get(d, 0), 2) if covered(orders, d) else None) for d in days]}

    campaigns = None
    if meta and isinstance(meta.get("campaigns"), dict):
        campaigns = {k: v for k, v in meta["campaigns"].items() if k in ("last_7d", "last_30d", "last_90d")}
    return {"days": days, "first_day": days[0], "last_day": days[-1], "checkout_from": CHECKOUT_FROM,
            "ranges": ranges, "seg": segs, "chan": chan, "meta": meta_out, "gsc": gsc_out, "orders": order_out,
            "users": (ga or {}).get("users") or {"week": {}, "month": {}, "range": {}}, "campaigns": campaigns}


def default_fetchers(ranges):
    return {"ga": lambda a, b: fetch_ga(a, b, ranges), "gsc": fetch_gsc, "orders": fetch_orders}


def build_data(previous=None, fetchers=None, today=None, meta_path=None):
    """Fetch every source and assemble the payload. A source that fails keeps its last good block from `previous`."""
    today = today or ist_today()
    last = today - datetime.timedelta(days=1)          # the sheet ends yesterday: today is still filling up
    first = first_day_for(last)
    days = day_list(first, last)
    ranges = range_list(first, last)
    old_raw = (previous or {}).get("raw") or {}
    raw, sources = {}, {}
    for name, fn in (fetchers or default_fetchers(ranges)).items():
        try:
            block = fn(days[0], days[-1])
            block["fetched_at"] = _now_iso()
            raw[name] = block
            sources[name] = {"ok": True}
        except Exception as e:                           # one broken source must not blank the others
            raw[name] = old_raw.get(name)
            sources[name] = {"ok": False, "error": str(e)[:160]}
        kept = raw[name] or {}
        sources[name].update(through=kept.get("through"), fetched_at=kept.get("fetched_at"))
    meta = load_meta(meta_path)
    raw["meta"] = meta
    sources["meta"] = ({"ok": True, "mode": meta.get("source") or "snapshot", "through": meta.get("as_of"),
                        "fetched_at": meta.get("pulled_at")} if meta
                       else {"ok": False, "error": "no Meta ads data on the server", "through": None,
                             "fetched_at": None})
    payload = assemble(days, ranges, raw)
    payload.update({"v": 2, "built_at": _now_iso(), "today": today.isoformat(), "sources": sources})
    return {"payload": payload, "raw": {k: v for k, v in raw.items() if k != "meta"}}


# ----------------------------------------------------------------- cache

_refresh_lock = threading.Lock()


def _read_cache_file(path=None):
    try:
        with open(path or CACHE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def refresh(path=None, **kw):
    """Rebuild the cache file. Returns the payload. Atomic: readers see the old file or the new one, never half."""
    path = path or CACHE
    built = build_data(previous=_read_cache_file(path), **kw)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(built, f, separators=(",", ":"))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return built["payload"]


def _refresh_in_background():
    """Start one refresh, unless one is already running. True if a refresh is under way either way."""
    if not _refresh_lock.acquire(blocking=False):
        return True

    def run():
        try:
            refresh()
        except Exception as e:
            print(f"[funnel] refresh failed: {e}", file=sys.stderr)
        finally:
            _refresh_lock.release()
    threading.Thread(target=run, name="funnel-refresh", daemon=True).start()
    return True


def cached():
    """What the API serves: (the last built payload or None, whether a refresh is under way).

    Never fetches inside the request. If the file is missing, older than CACHE_MAX_AGE, or was built for an earlier
    day, a background refresh starts and this call still returns at once with what is on disk.
    """
    c = _read_cache_file()
    payload = (c or {}).get("payload")
    stale = True
    if payload and payload.get("v") == 2:
        try:
            age = time.time() - os.path.getmtime(CACHE)
        except OSError:
            age = CACHE_MAX_AGE + 1
        stale = age > CACHE_MAX_AGE or payload.get("today") != ist_today().isoformat()
    else:
        payload = None
    return payload, (_refresh_in_background() if stale else False)


if __name__ == "__main__":
    p = refresh()
    print("built", p["built_at"], "days", p["first_day"], "to", p["last_day"])
    for name, s in p["sources"].items():
        print(f"  {name:7} ok={s['ok']} through={s.get('through')} {s.get('error') or ''}")
