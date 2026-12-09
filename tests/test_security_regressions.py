#!/usr/bin/env python3
"""Small stdlib regressions for security-sensitive pure helpers."""
import ast
import pathlib
import socket
import sys
import unittest
import contextlib
import urllib.error
import urllib.request
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import access_store
import google_api
import hub_shell
from shopify_oauth import canonical_hmac_message


class AccessPathTests(unittest.TestCase):
    def test_decodes_and_normalizes_safe_path(self):
        self.assertEqual(
            access_store.canonical_request_path("/drop/My%20Files/photo.jpg?x=1"),
            "/drop/My Files/photo.jpg",
        )

    def test_rejects_encoded_traversal_and_backslash(self):
        unsafe = (
            "/drop/%2e%2e/ops/index.html",
            "/intake/%2E%2E/ops/ledger.html",
            "/drop/%5c..%5cops/index.html",
            "//drop/files",
            "/drop/%00/file",
            "/drop/%zz/file",
        )
        for path in unsafe:
            with self.subTest(path=path):
                self.assertIsNone(access_store.canonical_request_path(path))

    def test_authorization_never_uses_unsafe_raw_prefix(self):
        with mock.patch.object(access_store, "get_role", return_value="creator"):
            with mock.patch.object(access_store, "can_use", return_value=True):
                self.assertFalse(access_store.can_open_path(
                    "creator@example.com", "/drop/%2e%2e/ops/index.html"))
                self.assertTrue(access_store.can_open_path(
                    "creator@example.com", "/drop/files/reference.jpg"))

    def test_role_path_matrix(self):
        allowed = {
            "admin": {
                "/ops/", "/ops/access.html", "/ops/product-builder.html",
                "/ops/command.html", "/ops/order-form.html", "/ops/ledger.html",
                "/ops/reddit.html", "/ops/tools.html", "/ops/supplier.html",
                "/drop/files/reference.jpg", "/intake/",
            },
            "full": {
                "/ops/", "/ops/command.html", "/ops/order-form.html",
                "/ops/ledger.html", "/ops/reddit.html", "/ops/tools.html",
                "/drop/files/reference.jpg",
            },
            "creator": {
                "/ops/command.html", "/ops/reddit.html", "/ops/tools.html",
                "/drop/files/reference.jpg",
            },
            "orders": {"/ops/order-form.html"},
            "intake": {"/intake/"},
            "supplier": {"/ops/supplier.html"},
        }
        paths = {
            "/ops/", "/ops/access.html", "/ops/product-builder.html",
            "/ops/command.html", "/ops/order-form.html", "/ops/ledger.html",
            "/ops/reddit.html", "/ops/tools.html", "/ops/supplier.html",
            "/drop/files/reference.jpg", "/intake/",
        }
        for role, expected in allowed.items():
            with self.subTest(role=role):
                with mock.patch.object(
                        access_store, "get_role", return_value=role):
                    actual = {
                        path for path in paths
                        if access_store.can_open_path(
                            f"{role}@example.com", path)
                    }
                self.assertEqual(actual, expected)


# --------------------------------------------------------- API guard coverage
# can_open_path above fails closed: an /ops page nobody mapped is admin-only.
# The API has no such default. nginx routes /ops/agent/api/ through
# `auth_request /oauth2/auth`, which only asks "signed in?" — so the role check
# for every endpoint is a hand-written guard at the top of its handler, and
# nothing structural stops a new one from shipping without it. Forgetting it
# was a real hole once (see _has_tool's docstring in agent_chat_server). These
# tests are the enforcement that the request path doesn't provide.

AGENT_SOURCE = ast.parse((ROOT / "agent_chat_server.py").read_text())
AGENT_FUNCS = {n.name: n for n in ast.walk(AGENT_SOURCE)
               if isinstance(n, ast.FunctionDef)}
GUARDS = ("_has_tool", "_supplier_ok", "_admin_email", "ADMIN_EMAILS")

# An address with no record in access.json, so get_role() returns None and
# every guard style — _has_tool, _supplier_ok, the ADMIN_EMAILS checks — must
# refuse it. Not a real domain: .invalid is reserved and never resolves.
ROLELESS = "no-role-probe@example.invalid"

# Routes reachable without a Labs role, each for a stated reason. Anything not
# on this list has to refuse a roleless caller.
UNGATED = {
    "/rb": "public share links — the token is the auth, and nginx blanks "
           "X-User-Email on this location",
    "/mt": "public read-only meetings board for the dev and the outside build "
           "agent — the token is the auth, nginx blanks X-User-Email on this "
           "location, and the payload carries no customer identity and no raw "
           "meeting text",
    "/o": "public customer order links — the single-use token is the auth, "
          "nginx blanks X-User-Email on this location, and the page only ever "
          "shows what staff deliberately put into the link (product, quantity, "
          "price), never data belonging to any other order or person",
    "/o/": "the same public surface's submit POST (/o/<token>/submit): the "
           "atomic open->used claim inside the insert transaction is the "
           "authorization, and the customer's own fields are the only thing "
           "it will write",
    "/cn": "the China supplier's own page — the token is the auth, nginx blanks "
           "X-User-Email on this location, and every response is built from "
           "china_lib's allowlist (order number, chosen details, quantity, "
           "photos), never a customer field, a product title or a selling price",
    "/cn/": "the same surface's writes (/cn/<token>/save, /photo, /shipped): "
            "the token is checked on every request, her text is reduced to "
            "bounded plain values, uploads must be real images, and nothing "
            "here writes the orders table",
    "/access/gate": "the gate itself; it validates the oauth2-proxy cookie "
                    "rather than a role it hasn't looked up yet",
    "/access/home": "redirects a caller to their own landing page",
    "/access/me": "returns only the caller's own role; view_as is honoured "
                  "only when the caller is actually an admin",
    "/whoami": "returns only the caller's own address",
    "/shopify/callback": "OAuth callback, authenticated by its own state record",
}


def _compared_path(test):
    """The literal request path an `if` in the router branches on, or None."""
    if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
            and test.left.id == "path" and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)
            and isinstance(test.comparators[0], ast.Constant)):
        return test.comparators[0].value
    if (isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute)
            and test.func.attr == "startswith"
            and isinstance(test.func.value, ast.Name)
            and test.func.value.id == "path" and test.args
            and isinstance(test.args[0], ast.Constant)):
        return test.args[0].value
    if isinstance(test, ast.BoolOp):     # `path == "/rb" or path.startswith("/rb/")`
        for value in test.values:
            found = _compared_path(value)
            if found is not None:
                return found
    return None


def _dispatched_handler(body):
    """The `self._handle_*` this branch calls, if it delegates to one."""
    for node in ast.walk(ast.Module(body=list(body), type_ignores=[])):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "self"
                and node.func.attr.startswith("_handle")):
            return node.func.attr
    return None


def routes(dispatcher):
    """[(path, handler)] read out of the real router in dispatch order.

    Parsed rather than listed by hand, so a newly added endpoint is covered the
    moment it exists instead of whenever someone remembers to update a fixture.
    """
    found = []
    for node in ast.walk(AGENT_FUNCS[dispatcher]):
        if isinstance(node, ast.If):
            path = _compared_path(node.test)
            if path is not None:
                found.append((path, _dispatched_handler(node.body)))
    return found


def agent_is_running():
    with contextlib.closing(socket.socket()) as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", 8901)) == 0


def probe_status(path):
    """GET one endpoint as a roleless caller; the HTTP status it answers with.

    Talks to the loopback port directly, which is where nginx delivers requests
    after oauth2-proxy has authenticated them — so this asks exactly what the
    server does on its own, with no page gate in front of it.
    """
    request = urllib.request.Request(
        f"http://127.0.0.1:8901{path}", headers={"X-User-Email": ROLELESS})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as refused:
        # HTTPError is itself an open response; closing it keeps a 39-endpoint
        # sweep from leaving that many sockets to the garbage collector.
        with contextlib.closing(refused):
            return refused.code


class ApiGuardCoverageTests(unittest.TestCase):
    def test_exemptions_all_name_a_real_route(self):
        """A renamed or deleted endpoint must not leave a live exemption behind
        that silently starts covering some other path."""
        declared = {path for path, _ in routes("do_GET") + routes("do_POST")}
        self.assertEqual(set(UNGATED) - declared, set())

    def test_every_get_endpoint_refuses_a_roleless_caller(self):
        if not agent_is_running():
            self.skipTest("ops-agent-chat is not listening on 8901")
        for path, _ in routes("do_GET"):
            if path in UNGATED:
                continue
            with self.subTest(path=path):
                status = probe_status(path)
                self.assertIn(status, (401, 403),
                              f"GET {path} answered {status} to an account with "
                              f"no role — it needs a guard from {GUARDS}")

    def test_every_post_endpoint_calls_a_role_guard(self):
        """Static, unlike the GET probe above: firing these for real would mean
        POSTing to production to find out. It is the weaker check — it proves a
        guard is called, not that the call is correct — but the failure it
        catches is the one that actually happens, a handler written with no
        guard at all.
        """
        for path, handler in routes("do_POST"):
            if path in UNGATED:
                continue
            with self.subTest(path=path):
                self.assertIsNotNone(
                    handler, f"POST {path} dispatches to no _handle_* method; "
                             "this test can no longer see what guards it")
                function = AGENT_FUNCS.get(handler)
                self.assertIsNotNone(
                    function, f"POST {path} dispatches to {handler}, which "
                              "does not exist")
                referenced = {node.attr for node in ast.walk(function)
                              if isinstance(node, ast.Attribute)}
                referenced |= {node.id for node in ast.walk(function)
                               if isinstance(node, ast.Name)}
                self.assertTrue(
                    referenced & set(GUARDS),
                    f"POST {path} -> {handler}() calls none of {GUARDS}, so "
                    "every signed-in account can reach it, supplier and intake "
                    "included")


class CommandSurfaceTests(unittest.TestCase):
    def test_shared_assistant_only_launches_role_checked_command(self):
        self.assertIn("/ops/agent/api/access/me", hub_shell.ASSIST_JS)
        self.assertIn("new URL('/ops/command.html'", hub_shell.ASSIST_JS)
        self.assertIn("u.searchParams.set('session',sid)", hub_shell.ASSIST_JS)
        self.assertNotIn("/send", hub_shell.ASSIST_JS)
        self.assertNotIn("/history", hub_shell.ASSIST_JS)
        self.assertNotIn("labsAskPanel", hub_shell.ASSIST_JS)


class ShopifyHmacTests(unittest.TestCase):
    def test_whatwg_form_encoding_vector(self):
        params = {
            "hmac": "excluded",
            "signature": "also excluded",
            "shop": "snow ☃ + plus",
            "state": "*~%",
        }
        self.assertEqual(
            canonical_hmac_message(params),
            "shop=snow%20%E2%98%83%20%2B%20plus&state=*%7E%25",
        )


class GoogleMirrorBatchTests(unittest.TestCase):
    def test_incompatible_live_headers_fail_instead_of_misaligning_rows(self):
        def values(_access, _sid, rng):
            if rng == "Customers!A1:ZZ1":
                return [["Customer ID", "Name", "Phone", "Tags"]]
            if rng == "Customers!A2:A2":
                return [["7"]]
            raise AssertionError(rng)

        meta = {"sheets": [{"properties": {
            "title": "Customers", "sheetId": 2,
        }}]}
        with mock.patch.object(
                google_api, "sheet_mutation_lock",
                return_value=contextlib.nullcontext()):
            with mock.patch.object(google_api, "_meta", return_value=meta):
                with mock.patch.object(google_api, "_values", side_effect=values):
                    with mock.patch.object(google_api, "_call") as call:
                        with self.assertRaises(google_api.GoogleError):
                            google_api.ensure_tab(
                                "token", "sid", "Customers",
                                ["Customer ID", "Name", "Tags", "Phone"])
        call.assert_not_called()

    def test_reads_each_key_column_once_and_writes_one_raw_batch(self):
        order_rows = [
            ("61", ["61", "old"]),
            ("62", ["62", "first"]),
            ("62", ["62", "latest"]),
        ]
        customer_rows = [["7", "Existing"], ["8", "New"]]

        def values(_access, _sid, rng):
            if rng == "Orders!A:A":
                return [["Order #"], ["61"]]
            if rng == "Customers!A:A":
                return [["Customer ID"], ["7"]]
            raise AssertionError(rng)

        with mock.patch.object(google_api, "ensure_order_sheet", return_value="sid"):
            with mock.patch.object(google_api, "ensure_tab"):
                with mock.patch.object(
                        google_api, "sheet_mutation_lock",
                        return_value=contextlib.nullcontext()):
                    with mock.patch.object(
                            google_api, "_values", side_effect=values) as reads:
                        with mock.patch.object(google_api, "_call") as call:
                            result = google_api.batch_upsert_mirror(
                                "token", order_rows, ["Customer ID", "Name"],
                                customer_rows)

        self.assertEqual(result, {"orders": 2, "customers": 2})
        self.assertEqual(reads.call_count, 2)
        self.assertEqual(call.call_count, 1)
        args, kwargs = call.call_args
        self.assertTrue(args[0].endswith("/values:batchUpdate"))
        self.assertEqual(args[3]["valueInputOption"], "RAW")
        self.assertTrue(kwargs["retry_server_errors"])
        data = {item["range"]: item["values"][0] for item in args[3]["data"]}
        self.assertEqual(data["Orders!A2"], ["61", "old"])
        self.assertEqual(data["Orders!A3"], ["62", "latest"])
        self.assertEqual(data["Customers!A2"], ["7", "Existing"])
        self.assertEqual(data["Customers!A3"], ["8", "New"])


if __name__ == "__main__":
    unittest.main()
