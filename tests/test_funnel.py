#!/usr/bin/env python3
"""Funnel: the rules that decide what counts as ads, as organic and as an order from an ad, the look-back maths, the
"a missing day is not a zero" rule, and the wiring AGENTS.md asks for.

Nothing here touches the network: every source is a stub. The server is read as source, not imported, for the reason
test_board.py gives (importing it runs live schema migrations).
"""
import ast
import datetime
import json
import os
import pathlib
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import funnel
import funnel_data as F


class ChannelRuleTests(unittest.TestCase):
    def test_an_ad_tag_on_the_link_makes_a_visit_paid(self):
        for group, medium in (("Paid Social", "paid_social"), ("Unassigned", "paid"), ("Organic Social", "Paid_Social"),
                              ("Paid Search", "cpc"), ("Cross-network", "(not set)"), ("Display", "banner")):
            with self.subTest(group=group, medium=medium):
                self.assertEqual(F.ga_channel(group, medium), "paid")

    def test_organic_keeps_its_parts_apart(self):
        self.assertEqual(F.ga_channel("Organic Search", "organic"), "search")
        self.assertEqual(F.ga_channel("Organic Social", "referral"), "social")
        self.assertEqual(F.ga_channel("Organic Social", "dm"), "dm")
        self.assertEqual(F.ga_channel("AI Assistant", "ai-assistant"), "ai")
        self.assertEqual(F.ga_channel("Direct", "(none)"), "direct")
        self.assertEqual(F.ga_channel("Referral", "referral"), "other")
        self.assertEqual(F.ga_channel("", ""), "other")

    def test_the_google_filter_is_the_same_rule(self):
        """Segment totals come from _PAID_FILTER and the channel table from ga_channel. They must not drift apart."""
        text = json.dumps(F._PAID_FILTER)
        for medium in F.PAID_MEDIUMS:
            self.assertIn(f'"{medium}"', text)
        for group in F.PAID_GROUPS:
            self.assertIn(f'"{group}"', text)
        self.assertIn('"CONTAINS", "value": "paid"', text)
        self.assertIn('"BEGINS_WITH", "value": "paid"', text)
        self.assertEqual(F._segment_filter("all"), None)
        self.assertEqual(F._segment_filter("organic"), {"notExpression": F._PAID_FILTER})


class OrderTrailTests(unittest.TestCase):
    FASTRR = "timelabsco<>>Fastrr"

    def test_a_paid_medium_on_the_order_is_an_ad_order(self):
        self.assertEqual(F.order_trail(self.FASTRR, "x", {"utm_medium": "paid_social"}, {}), "paid")
        self.assertEqual(F.order_trail(self.FASTRR, "x", {"rzp_3p_utm": "utm_source:fb||utm_medium:paid"}, {}), "paid")
        journey = {"lastVisit": {"utmParameters": {"source": "ig", "medium": "paid_social"}}}
        self.assertEqual(F.order_trail("Online Store", "web", {}, journey), "paid")

    def test_an_ad_id_on_the_landing_link_is_an_ad_order(self):
        attrs = {"landing_page_url": "https://timelabsco.in/products/x?campaign_id=1202&fbclid=abc"}
        self.assertEqual(F.order_trail(self.FASTRR, "x", attrs, {}), "paid")

    def test_a_bare_fbclid_is_not_an_ad(self):
        """Facebook adds fbclid to every link it shows, ad or not, so it proves nothing by itself."""
        attrs = {"landing_page_url": "https://timelabsco.in/products/x?fbclid=abc"}
        self.assertEqual(F.order_trail(self.FASTRR, "x", attrs, {}), "organic")

    def test_draft_orders_are_the_team(self):
        self.assertEqual(F.order_trail("Draft Orders", "shopify_draft_order", {}, {}), "team")

    def test_a_website_order_with_a_plain_trail_is_organic(self):
        self.assertEqual(F.order_trail(self.FASTRR, "x", {"landing_page_url": "https://timelabsco.in/"}, {}), "organic")
        self.assertEqual(F.order_trail(self.FASTRR, "x", {"rzp_3p_utm": "utm_source:google||utm_medium:organic"}, {}),
                         "organic")
        self.assertEqual(F.order_trail("Online Store", "web", {}, {"lastVisit": {"source": "direct"}}), "organic")

    def test_no_trail_is_never_called_organic(self):
        self.assertEqual(F.order_trail(self.FASTRR, "x", {}, {}), "unknown")
        self.assertEqual(F.order_trail(self.FASTRR, "x", None, None), "unknown")


class FetchOrdersTests(unittest.TestCase):
    def _run(self, nodes):
        fake = types.SimpleNamespace(admin_graphql=lambda q, v=None: {"orders": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}})
        with mock.patch.dict(sys.modules, {"shopify_api": fake}):
            return F.fetch_orders("2026-12-01", "2026-12-09")

    def _node(self, created, **kw):
        node = {"createdAt": created, "cancelledAt": None, "test": False, "sourceName": "x",
                "app": {"name": "timelabsco<>>Fastrr"}, "totalPriceSet": {"shopMoney": {"amount": "21000.0"}},
                "customAttributes": [], "customerJourneySummary": None}
        node.update(kw)
        return node

    def test_only_day_trail_and_value_leave_the_function(self):
        attrs = [{"key": "ipv4_address", "value": "203.0.113.9"}, {"key": "user_agent", "value": "Mozilla/5.0 probe"},
                 {"key": "landing_page_url", "value": "https://timelabsco.in/products/x?ad_id=77"}]
        got = self._run([self._node("2026-12-05T06:00:00Z", customAttributes=attrs)])
        self.assertEqual(got["orders"], [["2026-12-05", "paid", 21000.0]])
        text = json.dumps(got)
        for leak in ("203.0.113.9", "Mozilla", "landing", "ad_id"):
            self.assertNotIn(leak, text)

    def test_days_are_india_days(self):
        got = self._run([self._node("2026-12-08T19:00:00Z")])          # 00:30 on 9 Dec in India
        self.assertEqual(got["orders"][0][0], "2026-12-09")

    def test_cancelled_test_and_out_of_range_orders_are_left_out(self):
        got = self._run([self._node("2026-12-05T06:00:00Z", cancelledAt="2026-12-06T06:00:00Z"),
                         self._node("2026-12-05T06:00:00Z", test=True),
                         self._node("2026-11-30T12:00:00Z"),            # the day before the window
                         self._node("2026-12-09T20:00:00Z")])           # already 10 Dec in India
        self.assertEqual(got["orders"], [])


class LookBackTests(unittest.TestCase):
    LAST = datetime.date(2026, 12, 9)

    def test_the_sheet_starts_on_a_month_boundary(self):
        self.assertEqual(F.first_day_for(self.LAST), datetime.date(2026, 5, 1))
        later = F.first_day_for(datetime.date(2028, 3, 20))
        self.assertEqual(later, datetime.date(2027, 3, 1))              # never more than MAX_MONTHS months

    def test_each_look_back_starts_on_its_own_boundary(self):
        got = {r["key"]: r["from"] for r in F.range_list(datetime.date(2026, 5, 1), self.LAST)}
        self.assertEqual(got["month_3"], "2026-10-01")
        self.assertEqual(got["month_0"], "2026-05-01")
        self.assertEqual(got["week_8"], "2026-10-19")                   # a Monday, eight ISO weeks including this one
        self.assertEqual(datetime.date.fromisoformat(got["week_26"]).weekday(), 0)
        self.assertEqual(got["day_30"], "2026-11-10")

    def test_a_look_back_never_reaches_before_the_sheet(self):
        got = {r["key"]: r["from"] for r in F.range_list(datetime.date(2026, 11, 1), self.LAST)}
        self.assertEqual(got["week_26"], "2026-11-01")
        self.assertEqual(got["day_90"], "2026-11-01")

    def test_week_and_month_keys_match_google_analytics(self):
        self.assertEqual(F.week_key(self.LAST), "202650")
        self.assertEqual(F.week_key(datetime.date(2027, 1, 1)), "202653")   # ISO year, not calendar year
        self.assertEqual(F.month_key(self.LAST), "202612")


def _stub_sources(today):
    """Three tiny sources for 1 May 2026 to the day before `today`."""
    last = today - datetime.timedelta(days=1)

    def ga(first, through):
        seg = {s: {through: {"users": 8, "visits": 10, "views": 6, "carts": 2, "checkouts": 1, "ga_orders": 1,
                             "ga_sales": 100.0},
                   "2026-11-20": {"users": 4, "visits": 5, "views": 3, "carts": 1, "checkouts": 9}}
               for s in F.SEGMENTS}
        return {"seg": seg, "chan": {through: {"search": {"visits": 7, "carts": 1}}},
                "users": {"week": {}, "month": {"202612": {"all": 8}}, "range": {}}, "from": first, "through": through}

    def gsc(first, through):
        behind = (last - datetime.timedelta(days=2)).isoformat()
        return {"days": {behind: [5, 100, 2, 10]}, "from": first, "through": behind}

    def orders(first, through):
        return {"orders": [[through, "paid", 21000.0], [through, "team", 4000.0], [through, "organic", 500.0]],
                "from": first, "through": through}
    return {"ga": ga, "gsc": gsc, "orders": orders}


class AssembleTests(unittest.TestCase):
    TODAY = datetime.date(2026, 12, 10)

    def _meta_file(self, folder):
        path = os.path.join(folder, "meta_ads.json")
        with open(path, "w") as f:
            json.dump({"as_of": "2026-12-05", "pulled_at": "2026-12-06T00:00:00Z", "source": "snapshot", "daily": [
                {"day": "2026-12-01", "spend": 100, "impressions": 1000, "link_clicks": 30, "purchases": 1},
                {"day": "2026-12-05", "spend": 50, "impressions": 400, "link_clicks": 9}],
                "campaigns": {"last_7d": [], "lifetime": []}}, f)
        return path

    def _build(self, **kw):
        with tempfile.TemporaryDirectory() as folder:
            return F.build_data(fetchers=_stub_sources(self.TODAY), today=self.TODAY,
                                meta_path=self._meta_file(folder), **kw)["payload"]

    def test_a_day_a_source_cannot_speak_for_is_null_not_zero(self):
        p = self._build()
        at = {d: i for i, d in enumerate(p["days"])}
        self.assertEqual(p["last_day"], "2026-12-09")
        # Search Console is two days behind: the newest two days are unknown
        self.assertIsNone(p["gsc"]["clicks"][at["2026-12-09"]])
        self.assertIsNone(p["gsc"]["clicks"][at["2026-12-08"]])
        self.assertEqual(p["gsc"]["clicks"][at["2026-12-07"]], 5)
        self.assertEqual(p["gsc"]["brand_clicks"][at["2026-12-07"]], 2)
        # after the Meta snapshot ends, ad numbers are unknown
        self.assertIsNone(p["meta"]["spend"][at["2026-12-06"]])
        self.assertEqual(p["meta"]["spend"][at["2026-12-05"]], 50)
        # inside the snapshot, a day with no row is a day the ads did not run
        self.assertEqual(p["meta"]["spend"][at["2026-12-03"]], 0)
        self.assertEqual(p["meta"]["impr"][at["2026-12-01"]], 1000)
        # a day with no visits is a real zero for Google Analytics, and so is a day with no orders
        self.assertEqual(p["seg"]["all"]["visits"][at["2026-12-02"]], 0)
        self.assertEqual(p["orders"]["paid"]["n"][at["2026-12-02"]], 0)

    def test_checkout_is_not_counted_before_it_was_tracked(self):
        p = self._build()
        at = {d: i for i, d in enumerate(p["days"])}
        self.assertIsNone(p["seg"]["all"]["checkouts"][at["2026-11-20"]])      # the stub has 9 there
        self.assertEqual(p["seg"]["all"]["carts"][at["2026-11-20"]], 1)
        self.assertEqual(p["seg"]["all"]["checkouts"][at["2026-12-09"]], 1)

    def test_orders_keep_their_trails(self):
        p = self._build()
        last = len(p["days"]) - 1
        self.assertEqual([p["orders"][t]["n"][last] for t in F.TRAILS], [1, 1, 0, 1])
        self.assertEqual(p["orders"]["team"]["v"][last], 4000.0)
        self.assertEqual(sorted(p["orders"]), sorted(F.TRAILS))

    def test_only_the_three_campaign_windows_are_passed_on(self):
        self.assertEqual(list(self._build()["campaigns"]), ["last_7d"])

    def test_a_failing_source_keeps_its_last_good_answer(self):
        with tempfile.TemporaryDirectory() as folder:
            meta = self._meta_file(folder)
            good = F.build_data(fetchers=_stub_sources(self.TODAY), today=self.TODAY, meta_path=meta)

            def boom(first, through):
                raise RuntimeError("503 backend error")
            broken = dict(_stub_sources(self.TODAY), ga=boom)
            again = F.build_data(previous=good, fetchers=broken, today=self.TODAY, meta_path=meta)["payload"]
        self.assertFalse(again["sources"]["ga"]["ok"])
        self.assertIn("503", again["sources"]["ga"]["error"])
        self.assertEqual(again["sources"]["ga"]["through"], "2026-12-09")
        self.assertEqual(again["seg"]["all"]["visits"][-1], 10)                 # yesterday's number survives
        self.assertTrue(again["sources"]["orders"]["ok"])

    def test_no_meta_file_is_reported_and_blank(self):
        p = F.build_data(fetchers=_stub_sources(self.TODAY), today=self.TODAY,
                         meta_path="/nonexistent/meta_ads.json")["payload"]
        self.assertFalse(p["sources"]["meta"]["ok"])
        self.assertTrue(all(v is None for v in p["meta"]["spend"]))
        self.assertIsNone(p["campaigns"])


class CacheTests(unittest.TestCase):
    def test_the_api_read_never_fetches(self):
        """cached() must return at once: it starts a background refresh and hands back what is on disk."""
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(F, "CACHE", os.path.join(folder, "cache.json")), \
                mock.patch.object(F, "_refresh_in_background", return_value=True) as kick, \
                mock.patch.object(F, "build_data", side_effect=AssertionError("fetched inside the request")):
            self.assertEqual(F.cached(), (None, True))
            self.assertEqual(kick.call_count, 1)
            today = F.ist_today().isoformat()
            with open(F.CACHE, "w") as f:
                json.dump({"payload": {"v": 2, "today": today, "days": []}, "raw": {}}, f)
            payload, refreshing = F.cached()
            self.assertEqual(payload["today"], today)
            self.assertFalse(refreshing)
            self.assertEqual(kick.call_count, 1)
            with open(F.CACHE, "w") as f:                                    # built for an earlier day
                json.dump({"payload": {"v": 2, "today": "2026-01-01", "days": []}, "raw": {}}, f)
            payload, refreshing = F.cached()
            self.assertEqual(payload["today"], "2026-01-01")
            self.assertTrue(refreshing)
            with open(F.CACHE, "w") as f:                                    # an older payload shape is not served
                json.dump({"payload": {"v": 1, "today": today}, "raw": {}}, f)
            self.assertEqual(F.cached(), (None, True))

    def test_refresh_writes_a_private_file_in_one_move(self):
        today = datetime.date(2026, 12, 10)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "nested", "cache.json")
            payload = F.refresh(path=path, fetchers=_stub_sources(today), today=today, meta_path="/nonexistent")
            with open(path) as f:
                self.assertEqual(json.load(f)["payload"]["built_at"], payload["built_at"])
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(os.listdir(os.path.dirname(path)), ["cache.json"])


class WiringTests(unittest.TestCase):
    def test_the_data_module_runs_on_system_python(self):
        """agent_chat_server imports funnel_data, so it may use the standard library only."""
        tree = ast.parse((ROOT / "funnel_data.py").read_text())
        top = {a.name.split(".")[0] for n in tree.body if isinstance(n, ast.Import) for a in n.names}
        top |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom)}
        self.assertEqual(top - {"datetime", "json", "os", "sys", "threading", "time", "urllib"}, set())

    def test_the_generator_is_registered_in_both_places(self):
        self.assertRegex((ROOT / "generate.py").read_text(), r'generators = \([^)]*"funnel"')
        self.assertIn('"/ops/funnel.html", "admin")', (ROOT / "tools.py").read_text())

    def test_the_endpoint_checks_for_an_admin_before_anything_else(self):
        tree = ast.parse((ROOT / "agent_chat_server.py").read_text())
        handler = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_handle_funnel")
        body = handler.body[1:] if ast.get_docstring(handler) else handler.body
        guard = body[0]
        self.assertIsInstance(guard, ast.If)
        self.assertIn("_admin_email", ast.dump(guard.test))
        self.assertIsInstance(guard.body[-1], ast.Return)
        self.assertIn("403", ast.dump(guard.body[0]))
        self.assertIn('if path == "/funnel":', (ROOT / "agent_chat_server.py").read_text())

    def test_the_page_is_admin_only_at_the_gate(self):
        import access_store
        with mock.patch.object(access_store, "get_role", return_value="full"):
            self.assertFalse(access_store.can_open_path("someone@example.invalid", "/ops/funnel.html"))

    def test_the_page_builds_and_follows_the_writing_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            out = os.path.join(folder, "funnel.html")
            funnel.build(out)
            with open(out) as f:
                page = f.read()
        self.assertIn("/ops/agent/api/funnel", page)
        self.assertIn('id="rangeSeg"', page)
        own = funnel.CSS + funnel.BODY + funnel.SECTIONS + funnel.JS
        self.assertIsNone(re.search("[–—‘’“”]", own),
                          "no long dashes or curly quotes in the page's own words")
        # campaign names come from Meta: they must reach the page through esc()
        self.assertIn("esc(r.name)", funnel.JS)


if __name__ == "__main__":
    unittest.main()
