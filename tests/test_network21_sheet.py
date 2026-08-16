#!/usr/bin/env python3
"""Focused regressions for the Network 21 / Operations Master boundary."""
import contextlib
import hashlib
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import google_api
import network21_sheet
import network21_sync
import outbound_fulfillment


def database():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_no INTEGER, received_at TEXT DEFAULT '2026-08-16T10:00:00Z',
            customer_name TEXT, customer_phone TEXT, customer_email TEXT,
            address TEXT, pincode TEXT, city TEXT, state TEXT,
            source TEXT DEFAULT 'test', product TEXT DEFAULT 'Watch',
            quantity INTEGER DEFAULT 1, price_inr REAL,
            sale_total_paise INTEGER, supplier_cost REAL,
            supplier_cost_ccy TEXT DEFAULT 'INR', bill_id INTEGER,
            shopify_order_id TEXT, shopify_collected_paise INTEGER,
            financial_status TEXT,
            status TEXT DEFAULT 'pending', is_stock INTEGER DEFAULT 0,
            local_hidden INTEGER DEFAULT 0
        );
        CREATE TABLE order_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
            created_at TEXT DEFAULT (datetime('now')), actor TEXT,
            kind TEXT NOT NULL, detail TEXT
        );
        CREATE TABLE order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
            product TEXT NOT NULL, canonical_product TEXT, quantity INTEGER,
            price_inr REAL, line_total REAL, updated_at TEXT
        );
        CREATE TABLE order_customer_receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
            kind TEXT, amount_paise INTEGER, account_code TEXT
        );
        CREATE TABLE supplier_bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT, bill_no TEXT, status TEXT,
            currency TEXT, subtotal REAL DEFAULT 0,
            shipping_cost REAL DEFAULT 0, total REAL
        );
        CREATE TABLE supplier_bill_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT, bill_id INTEGER,
            order_id INTEGER, description TEXT, ref_code TEXT,
            quantity INTEGER DEFAULT 1, cost REAL DEFAULT 0
        );
        CREATE TABLE supplier_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, bill_id INTEGER,
            amount REAL, currency TEXT
        );
    """)
    conn.commit()
    outbound_fulfillment.ensure_schema(conn)
    return conn


def insert_order(conn, number=1, supplier_cost=1000, supplier_ccy="INR"):
    cur = conn.execute(
        "INSERT INTO orders (order_no,customer_name,customer_phone,customer_email,"
        "address,city,state,pincode,product,quantity,price_inr,supplier_cost,"
        "supplier_cost_ccy) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (number, "Test Customer", "0123456789", "test@example.invalid",
         "1 Test Road", "Test City", "Test State", "001234", "Test Watch", 1, 10000,
         supplier_cost, supplier_ccy))
    oid = cur.lastrowid
    conn.execute(
        "INSERT INTO order_items (order_id,product,quantity,price_inr,line_total) "
        "VALUES (?,?,?,?,?)", (oid, "Test Watch", 1, 10000, 10000))
    conn.commit()
    return oid


def ready_parcel(conn, order_ids, cost=1000):
    pid = outbound_fulfillment.create_parcel(
        conn, order_ids=order_ids, route="network21_surface",
        actor="tester", status="ready_to_pack", name_tag="TAG")
    conn.execute(
        "UPDATE outbound_parcels SET partner_cost_paise=?,"
        "sheet_snapshot_status=status,"
        "sheet_snapshot_tracking_id=tracking_id,"
        "sheet_snapshot_partner_cost_paise=?,"
        "sheet_snapshot_partner_note=partner_note WHERE id=?",
        (cost, cost, pid))
    conn.commit()
    return pid


def dispatch_row(parcel_code, status="Ready to pack", tracking="",
                 cost=10.0, note=""):
    values = {header: "" for header in network21_sheet.DISPATCH_HEADERS}
    values.update({
        "Parcel ID": parcel_code,
        "Packing/Dispatch Status": status,
        "Tracking ID": tracking,
        "Network 21 Cost (INR)": cost,
        "Partner Note": note,
    })
    return google_api.row_for(network21_sheet.DISPATCH_HEADERS, values)


class GoogleHelperTests(unittest.TestCase):
    def test_a1_columns_continue_past_z(self):
        self.assertEqual(google_api.a1_column(0), "A")
        self.assertEqual(google_api.a1_column(25), "Z")
        self.assertEqual(google_api.a1_column(26), "AA")
        self.assertEqual(google_api.a1_column(701), "ZZ")

    def test_raw_clean_keeps_numeric_values_but_never_coerces_strings(self):
        self.assertEqual(
            google_api._clean([12, 4.5, "=IMPORTXML('x')", None]),
            [12, 4.5, "=IMPORTXML('x')", ""],
        )

    def test_inherited_writer_does_not_replace_direct_sheet_permission(self):
        inherited = [{
            "id": "inherited-writer", "type": "user", "role": "writer",
            "emailAddress": "partner@example.com",
            "permissionDetails": [{"inherited": True}],
        }]
        with mock.patch.object(google_api, "_permissions", return_value=inherited):
            with mock.patch.object(google_api, "_call", return_value={
                    "id": "direct-writer", "role": "writer",
            }) as call:
                google_api.ensure_user_permission(
                    "token", "sheet", "partner@example.com", "writer")
        self.assertIn("/files/sheet/permissions?", call.call_args.args[0])
        self.assertEqual(call.call_args.args[2], "POST")
        self.assertEqual(call.call_args.args[3], {
            "role": "writer", "type": "user",
            "emailAddress": "partner@example.com",
        })

    def test_exact_partner_role_rejects_owner_or_role_drift(self):
        with mock.patch.object(google_api, "_permissions", return_value=[{
                "id": "partner", "type": "user", "role": "owner",
                "emailAddress": "partner@example.com",
        }]):
            with self.assertRaisesRegex(google_api.GoogleError, "direct writer"):
                google_api.require_direct_user_role(
                    "token", "sheet", "partner@example.com", "writer")
        with mock.patch.object(google_api, "_permissions", return_value=[{
                "id": "partner", "type": "user", "role": "writer",
                "emailAddress": "partner@example.com",
        }]):
            with self.assertRaisesRegex(google_api.GoogleError, "direct reader"):
                google_api.require_direct_user_role(
                    "token", "folder", "partner@example.com", "reader")

    def test_broad_drive_permission_fails_closed(self):
        with mock.patch.object(google_api, "_permissions", return_value=[
                {"id": "public", "type": "anyone", "role": "reader"}]):
            with self.assertRaisesRegex(google_api.GoogleError, "broad sharing"):
                google_api.reject_broad_permissions("token", "sheet")

    def test_unexpected_named_collaborator_fails_closed(self):
        with mock.patch.object(google_api, "_permissions", return_value=[
                {"id": "owner", "type": "user", "role": "owner",
                 "emailAddress": "owner@example.com"},
                {"id": "stale", "type": "user", "role": "writer",
                 "emailAddress": "old-partner@example.com"}]):
            with self.assertRaisesRegex(
                    google_api.GoogleError, "unapproved collaborator"):
                google_api.reject_unapproved_permissions(
                    "token", "sheet", {"owner@example.com", "partner@example.com"},
                    owner_emails={"owner@example.com"})

    def test_unreviewed_oauth_owner_fails_closed(self):
        with mock.patch.object(google_api, "_permissions", return_value=[
                {"id": "owner", "type": "user", "role": "owner",
                 "emailAddress": "personal@example.com"}]):
            with self.assertRaisesRegex(
                    google_api.GoogleError, "unapproved collaborator"):
                google_api.reject_unapproved_permissions(
                    "token", "sheet", {"schezan.m@gmail.com"},
                    owner_emails={"schezan.m@gmail.com"})

    def test_writer_resharing_is_disabled(self):
        with mock.patch.object(google_api, "_call", return_value={}) as call:
            google_api.prevent_writer_resharing("token", "sheet")
        self.assertEqual(call.call_args.args[2], "PATCH")
        self.assertEqual(call.call_args.args[3], {"writersCanShare": False})


class SharingTests(unittest.TestCase):
    def test_partner_gets_sheet_writer_and_folder_reader_only(self):
        saved = []
        with mock.patch.object(
                network21_sheet, "ensure_network_resources",
                return_value={"sheet_id": "sheet", "folder_id": "folder",
                              "protection": {"mode": "strict"}}):
            with mock.patch.object(
                    google_api, "ensure_user_permission") as permission:
                with mock.patch.object(google_api, "require_direct_user_role") as exact:
                    with mock.patch.object(
                            network21_sheet, "_load_state", return_value={}):
                        with mock.patch.object(
                                network21_sheet, "_save_state",
                                side_effect=lambda _path, value: saved.append(value)):
                            with mock.patch.object(
                                    network21_sheet, "_format_dispatch_tab",
                                    return_value={"mode": "strict"}):
                                network21_sheet.share_network_resources(
                                    "token", "PARTNER@example.com")
        self.assertEqual(permission.call_args_list, [
            mock.call("token", "sheet", "partner@example.com", "writer"),
            mock.call("token", "folder", "partner@example.com", "reader"),
        ])
        self.assertEqual(exact.call_args_list, [
            mock.call("token", "sheet", "partner@example.com", "writer"),
            mock.call("token", "folder", "partner@example.com", "reader"),
        ])
        self.assertEqual(saved[-1]["partner_email"], "partner@example.com")

    def test_partner_share_stops_before_acl_when_protection_is_not_strict(self):
        with mock.patch.object(
                network21_sheet, "ensure_network_resources", return_value={
                    "sheet_id": "sheet", "folder_id": "folder",
                    "protection": {"mode": "warning_only"},
                }):
            with mock.patch.object(network21_sheet, "_ensure_partner_acl") as share:
                with self.assertRaisesRegex(google_api.GoogleError, "not granted"):
                    network21_sheet.share_network_resources(
                        "token", "partner@example.com")
        share.assert_not_called()

    def test_operations_master_ensures_only_reviewed_admins(self):
        with mock.patch.object(google_api, "sheet_mutation_lock",
                               return_value=contextlib.nullcontext()):
            with mock.patch.object(
                    network21_sheet, "_load_state", return_value={"sheet_id": "ops"}):
                with mock.patch.object(network21_sheet, "_set_spreadsheet_locale"):
                    with mock.patch.object(
                            google_api, "reject_unapproved_permissions"):
                        with mock.patch.object(google_api, "prevent_writer_resharing"):
                            with mock.patch.object(
                                    google_api, "ensure_user_permission") as permission:
                                self.assertEqual(
                                    network21_sheet.ensure_operations_sheet("token"), "ops")
        self.assertEqual(permission.call_args_list, [
            mock.call("token", "ops", "schezan.m@gmail.com", "writer"),
            mock.call("token", "ops", "timelabs.inc@gmail.com", "writer"),
        ])


class OperationsWriteTests(unittest.TestCase):
    def test_managed_tab_writes_new_rectangle_before_clearing_stale_tail(self):
        existing = [["old-a", "old-b", "old-c"], [1, 2, 3], [4, 5, 6]]
        with mock.patch.object(google_api, "ensure_tab", return_value=7):
            with mock.patch.object(google_api, "_values", return_value=existing):
                with mock.patch.object(google_api, "_format_tab"):
                    with mock.patch.object(google_api, "_call", return_value={}) as call:
                        network21_sheet._replace_managed_tab(
                            "token", "sheet", "Managed", ["A", "B"], [[10, 20]])
        api_calls = call.call_args_list
        self.assertIn("Managed%21A1?valueInputOption=RAW", api_calls[0].args[0])
        self.assertEqual(api_calls[0].args[2], "PUT")
        self.assertIn("values:batchClear", api_calls[1].args[0])
        self.assertEqual(api_calls[1].args[3]["ranges"], [
            "Managed!A3:C3", "Managed!C1:C3",
        ])
        self.assertFalse(any(":clear" in item.args[0] for item in api_calls))


class DispatchFormattingTests(unittest.TestCase):
    @staticmethod
    def metadata(protected=None):
        sheet = {
            "properties": {
                "title": network21_sheet.DISPATCH_TAB,
                "sheetId": 7,
                "gridProperties": {"rowCount": 1000},
            },
        }
        if protected is not None:
            sheet["protectedRanges"] = [protected]
        return {"sheets": [sheet]}

    @staticmethod
    def strict_protection():
        unprotected = []
        for header in network21_sheet.PARTNER_COLUMNS.values():
            column = network21_sheet.DISPATCH_HEADERS.index(header)
            unprotected.append({
                "sheetId": 7, "startRowIndex": 1,
                "startColumnIndex": column, "endColumnIndex": column + 1,
            })
        return {
            "protectedRangeId": 9,
            "description": "Labs OS managed dispatch columns",
            "range": {"sheetId": 7},
            "warningOnly": False,
            "unprotectedRanges": unprotected,
        }

    def test_failed_format_refresh_retains_existing_strict_protection(self):
        with mock.patch.object(
                google_api, "_call", side_effect=[
                    self.metadata(self.strict_protection()),
                    google_api.GoogleError("transient formatting failure"),
                ]) as call:
            result = network21_sheet._format_dispatch_tab(
                "token", "sheet", require_strict=True)
        self.assertEqual(result["mode"], "strict")
        self.assertIn("remains active", result["warning"])
        self.assertEqual(call.call_count, 2)
        attempted = call.call_args_list[1].args[3]["requests"]
        self.assertFalse(any(
            request.get("updateProtectedRange", {}).get(
                "protectedRange", {}).get("warningOnly")
            for request in attempted))

    def test_tracking_id_data_cells_are_forced_to_text(self):
        with mock.patch.object(
                google_api, "_call",
                side_effect=[self.metadata(), {}]) as call:
            result = network21_sheet._format_dispatch_tab("token", "sheet")
        self.assertEqual(result["mode"], "strict")
        requests = call.call_args_list[1].args[3]["requests"]
        tracking_column = network21_sheet.DISPATCH_HEADERS.index("Tracking ID")
        text_formats = [
            request["repeatCell"] for request in requests
            if request.get("repeatCell", {}).get("range", {}).get(
                "startColumnIndex") == tracking_column
            and request.get("repeatCell", {}).get("cell", {}).get(
                "userEnteredFormat", {}).get("numberFormat", {}).get("type") == "TEXT"
        ]
        self.assertEqual(len(text_formats), 1)


class PartnerImportTests(unittest.TestCase):
    def setUp(self):
        self.conn = database()
        self.order_id = insert_order(self.conn)
        self.parcel_id = ready_parcel(self.conn, [self.order_id])
        self.code = self.conn.execute(
            "SELECT parcel_code FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0]

    def tearDown(self):
        self.conn.close()

    def values(self, row):
        return [network21_sheet.DISPATCH_HEADERS, row]

    def test_valid_partner_edit_uses_canonical_transition_and_audit(self):
        result = network21_sheet.import_partner_edits(
            self.conn, self.values(dispatch_row(
                self.code, "Packed", "TRACK-123", 15.25, "packed safely")))
        parcel = dict(self.conn.execute(
            "SELECT * FROM outbound_parcels WHERE id=?", (self.parcel_id,)).fetchone())
        self.assertEqual(result["updated"], 1)
        self.assertEqual(parcel["status"], "packed")
        self.assertEqual(parcel["tracking_id"], "TRACK-123")
        self.assertEqual(parcel["partner_cost_paise"], 1525)
        event = self.conn.execute(
            "SELECT actor,detail FROM order_events WHERE order_id=? ORDER BY id DESC",
            (self.order_id,)).fetchone()
        self.assertEqual(event["actor"], "network21-sheet")
        self.assertNotIn("TRACK-123", event["detail"])
        self.assertNotIn("packed safely", event["detail"])

    def test_unchanged_sheet_snapshot_never_rolls_back_newer_labs_edit(self):
        self.conn.execute(
            "UPDATE outbound_parcels SET tracking_id='NEW',"
            "sheet_snapshot_tracking_id='OLD' WHERE id=?", (self.parcel_id,))
        self.conn.commit()
        result = network21_sheet.import_partner_edits(
            self.conn, self.values(dispatch_row(self.code, tracking="OLD")))
        tracking = self.conn.execute(
            "SELECT tracking_id FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0]
        self.assertEqual(result["updated"], 0)
        self.assertEqual(tracking, "NEW")

    def test_two_sided_edit_conflicts_and_preserves_labs_value(self):
        self.conn.execute(
            "UPDATE outbound_parcels SET tracking_id='LABS',"
            "sheet_snapshot_tracking_id='OLD' WHERE id=?", (self.parcel_id,))
        self.conn.commit()
        result = network21_sheet.import_partner_edits(
            self.conn, self.values(dispatch_row(self.code, tracking="PARTNER")))
        self.assertEqual(result["conflicts"][0]["fields"], ["tracking_id"])
        self.assertEqual(self.conn.execute(
            "SELECT tracking_id FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0], "LABS")

    def test_backward_status_and_cost_below_paid_fail_validation(self):
        outbound_fulfillment.update_parcel(
            self.conn, self.parcel_id, {"status": "packed"}, "tester")
        row = self.conn.execute(
            "SELECT revision FROM outbound_parcels WHERE id=?", (self.parcel_id,)).fetchone()
        self.conn.execute(
            "UPDATE outbound_parcels SET partner_cost_paise=2000,"
            "partner_cost_paid_paise=1500,sheet_snapshot_status='packed',"
            "sheet_snapshot_partner_cost_paise=2000 WHERE id=?", (self.parcel_id,))
        self.conn.commit()
        backward = network21_sheet.import_partner_edits(
            self.conn, self.values(dispatch_row(self.code, "Ready to pack", cost=20)))
        self.assertTrue(backward["invalid"])
        low_cost = network21_sheet.import_partner_edits(
            self.conn, self.values(dispatch_row(self.code, "Packed", cost=5)))
        self.assertTrue(low_cost["invalid"])
        parcel = self.conn.execute(
            "SELECT status,partner_cost_paise FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()
        self.assertEqual(tuple(parcel), ("packed", 2000))


class CanonicalFinanceTests(unittest.TestCase):
    def test_historical_visible_order_is_previewed_without_finance_backfill(self):
        conn = database()
        try:
            oid = insert_order(conn, number=72, supplier_cost=1606)
            bill = conn.execute(
                "INSERT INTO supplier_bills "
                "(bill_no,status,currency,subtotal,shipping_cost,total) "
                "VALUES ('TLB-HISTORY','acknowledged','INR',1606,203,1809)"
            ).lastrowid
            conn.execute(
                "UPDATE orders SET bill_id=?,outbound_tracking_started_at=NULL "
                "WHERE id=?", (bill, oid))
            conn.commit()

            tabs = network21_sheet._operation_rows(conn)
            order_headers, order_rows = tabs["Orders Master"]
            order = dict(zip(order_headers, order_rows[0]))
            customer_headers, customer_rows = tabs["Customers"]
            customer = dict(zip(customer_headers, customer_rows[0]))

            self.assertEqual(len(order_rows), 1)
            self.assertEqual(len(tabs["Order Items"][1]), 1)
            self.assertEqual(tabs["Supplier Spend"][1], [])
            self.assertEqual(tabs["Shipping Control"][1], [])
            self.assertEqual(order["Order Value (INR)"], 10000)
            self.assertEqual(order["Order Value Basis"], "Legacy price × qty")
            self.assertIsNone(order["Collected (INR)"])
            self.assertIsNone(order["Due (INR)"])
            self.assertIsNone(order["Supplier Cost Raw Total"])
            self.assertIsNone(order["Supplier Incurred (INR)"])
            self.assertIsNone(order["Estimated Profit (INR)"])
            self.assertEqual(order["Profit State"], "Historical preview")
            self.assertIn("intentionally not backfilled", order["Profit Completeness"])
            self.assertEqual(order["Cost Tracking Started"], "")
            self.assertEqual(customer["Orders Shown"], 1)
            self.assertIsNone(customer["Tracked Order Value (INR)"])
            self.assertIsNone(customer["Tracked Collected (INR)"])
            self.assertIsNone(customer["Tracked Due (INR)"])
            self.assertIn("historical order", customer["Data Completeness"])
            self.assertIn("no orders enrolled", customer["Data Completeness"])
            self.assertIsNone(conn.execute(
                "SELECT outbound_tracking_started_at FROM orders WHERE id=?",
                (oid,)).fetchone()[0])
        finally:
            conn.close()

    def test_locally_hidden_historical_order_stays_out_of_preview(self):
        conn = database()
        try:
            oid = insert_order(conn)
            conn.execute(
                "UPDATE orders SET local_hidden=1,outbound_tracking_started_at=NULL "
                "WHERE id=?", (oid,))
            conn.commit()
            tabs = network21_sheet._operation_rows(conn)
            self.assertEqual(tabs["Orders Master"][1], [])
            self.assertEqual(tabs["Order Items"][1], [])
            self.assertEqual(tabs["Customers"][1], [])
        finally:
            conn.close()

    def test_mixed_preview_keeps_spend_and_shipping_tracked_only(self):
        conn = database()
        try:
            historical = insert_order(conn, number=72)
            conn.execute(
                "UPDATE orders SET outbound_tracking_started_at=NULL WHERE id=?",
                (historical,))
            tracked = insert_order(conn, number=73)
            ready_parcel(conn, [tracked])
            conn.commit()

            tabs = network21_sheet._operation_rows(conn)
            self.assertEqual(len(tabs["Orders Master"][1]), 2)
            self.assertEqual(len(tabs["Order Items"][1]), 2)
            supplier_headers, supplier_rows = tabs["Supplier Spend"]
            supplier_orders = {
                dict(zip(supplier_headers, row))["Order #"] for row in supplier_rows
                if dict(zip(supplier_headers, row))["Record Type"] == "Order COGS"
            }
            self.assertEqual(supplier_orders, {"73"})
            shipping_headers, shipping_rows = tabs["Shipping Control"]
            self.assertEqual(len(shipping_rows), 1)
            self.assertEqual(
                dict(zip(shipping_headers, shipping_rows[0]))["Order #s"], "73")
            customer_headers, customer_rows = tabs["Customers"]
            customer = dict(zip(customer_headers, customer_rows[0]))
            self.assertEqual(customer["Orders Shown"], 2)
            self.assertEqual(customer["Tracked Order Value (INR)"], 10000)
            self.assertEqual(customer["Tracked Collected (INR)"], 0)
            self.assertEqual(customer["Tracked Due (INR)"], 10000)
            self.assertIn(
                "financial columns cover 1 tracked order",
                customer["Data Completeness"])
        finally:
            conn.close()

    def test_mixed_scope_bill_keeps_historical_cash_out_of_supplier_spend(self):
        conn = database()
        try:
            tracked = insert_order(conn, number=73)
            historical = insert_order(conn, number=72)
            conn.execute(
                "UPDATE orders SET outbound_tracking_started_at=NULL WHERE id=?",
                (historical,))
            bill = conn.execute(
                "INSERT INTO supplier_bills "
                "(bill_no,status,currency,subtotal,shipping_cost,total) "
                "VALUES ('TLB-MIXED','acknowledged','INR',2000,100,2100)"
            ).lastrowid
            conn.execute(
                "UPDATE orders SET bill_id=? WHERE id IN (?,?)",
                (bill, tracked, historical))
            conn.executemany(
                "INSERT INTO supplier_bill_items "
                "(bill_id,order_id,description,quantity,cost) VALUES (?,?,?,?,?)",
                [(bill, tracked, "tracked", 1, 1000),
                 (bill, historical, "historical", 1, 1000)])
            conn.execute(
                "INSERT INTO supplier_payments (bill_id,amount,currency) "
                "VALUES (?,?,?)", (bill, 2100, "INR"))
            conn.commit()

            headers, rows = network21_sheet._operation_rows(conn)["Supplier Spend"]
            bill_row = next(
                dict(zip(headers, row)) for row in rows
                if dict(zip(headers, row))["Bill #"] == "TLB-MIXED"
                and dict(zip(headers, row))["Record Type"] != "Order COGS")
            self.assertEqual(
                bill_row["Record Type"],
                "Mixed / unverified bill (values hidden)")
            self.assertEqual(bill_row["Tracked / Total Bill Lines"], "1 / 2")
            for field in (
                    "Bill Total Raw", "Bill Shipping Raw", "Bill Total (INR)",
                    "Bill Payments (INR)", "Bill Balance (INR)"):
                self.assertIsNone(bill_row[field])
            self.assertIn("withheld", bill_row["Bill Scope"])
        finally:
            conn.close()

    def test_bill_reference_without_line_still_masks_historical_cash(self):
        conn = database()
        try:
            tracked = insert_order(conn, number=73)
            historical = insert_order(conn, number=72)
            conn.execute(
                "UPDATE orders SET outbound_tracking_started_at=NULL WHERE id=?",
                (historical,))
            bill = conn.execute(
                "INSERT INTO supplier_bills "
                "(bill_no,status,currency,subtotal,shipping_cost,total) "
                "VALUES ('TLB-BROKEN','acknowledged','INR',1000,100,1100)"
            ).lastrowid
            conn.execute(
                "UPDATE orders SET bill_id=? WHERE id IN (?,?)",
                (bill, tracked, historical))
            # Simulate an old/manual inconsistency: only the tracked order has a
            # line even though both order rows point at the bill.
            conn.execute(
                "INSERT INTO supplier_bill_items "
                "(bill_id,order_id,description,quantity,cost) VALUES (?,?,?,?,?)",
                (bill, tracked, "tracked", 1, 1000))
            conn.commit()

            headers, rows = network21_sheet._operation_rows(conn)["Supplier Spend"]
            bill_row = next(
                dict(zip(headers, row)) for row in rows
                if dict(zip(headers, row))["Bill #"] == "TLB-BROKEN"
                and dict(zip(headers, row))["Record Type"] != "Order COGS")
            self.assertEqual(
                bill_row["Record Type"],
                "Mixed / unverified bill (values hidden)")
            self.assertIsNone(bill_row["Bill Total (INR)"])
            self.assertIn("withheld", bill_row["Bill Scope"])
        finally:
            conn.close()

    def test_operations_summary_matches_backend_fx_profit_and_allocation(self):
        conn = database()
        try:
            first = insert_order(conn, 1, supplier_cost=10, supplier_ccy="USD")
            second = insert_order(conn, 2, supplier_cost=10, supplier_ccy="USD")
            pid = ready_parcel(conn, [first, second], cost=1)
            conn.execute(
                "UPDATE outbound_parcels SET carrier_cost_paise=2 WHERE id=?", (pid,))
            conn.commit()
            outbound_fulfillment.upsert_direct_cost(
                conn, order_id=first, cost_type="packaging", description="box",
                incurred_paise=101, paid_paise=50, actor="tester")
            backend = {row["order_id"]: row for row in outbound_fulfillment.state(
                conn, include_financial=True, fx_rates={"USD": 100}
            )["order_summaries"]}
            sheets, _ = network21_sheet._order_summaries(conn)
            sheet = {row["order"]["id"]: row for row in sheets}
            for oid in (first, second):
                self.assertEqual(sheet[oid]["supplier"]["incurred_paise"],
                                 backend[oid]["supplier_cost_incurred_paise"])
                self.assertEqual(sheet[oid]["outbound"],
                                 backend[oid]["outbound_cost_incurred_paise"])
                self.assertEqual(sheet[oid]["profit"],
                                 backend[oid]["estimated_profit_paise"])
            self.assertEqual(sheet[first]["partner_alloc"], 1)
            self.assertEqual(sheet[second]["partner_alloc"], 0)
            self.assertEqual(sheet[first]["supplier"]["fx_basis"],
                             outbound_fulfillment.REVIEWED_FX_BASIS_LABEL)
        finally:
            conn.close()

    def test_supplier_spend_separates_prorated_cogs_from_full_bill_cash(self):
        conn = database()
        try:
            oid = insert_order(conn, supplier_cost=1606)
            bill = conn.execute(
                "INSERT INTO supplier_bills "
                "(bill_no,status,currency,subtotal,shipping_cost,total) "
                "VALUES ('TLB-TEST','acknowledged','INR',1606,203,1809)"
            ).lastrowid
            conn.execute("UPDATE orders SET bill_id=? WHERE id=?", (bill, oid))
            conn.execute(
                "INSERT INTO supplier_bill_items "
                "(bill_id,order_id,description,quantity,cost) VALUES (?,?,?,?,?)",
                (bill, oid, "Watch", 1, 1606))
            conn.execute(
                "INSERT INTO supplier_payments (bill_id,amount,currency) "
                "VALUES (?,?,?)", (bill, 900, "INR"))
            conn.commit()
            ready_parcel(conn, [oid])
            headers, rows = network21_sheet._operation_rows(conn)[
                "Supplier Spend"]
            records = [dict(zip(headers, row)) for row in rows]
            order_row = next(row for row in records
                             if row["Record Type"] == "Order COGS")
            bill_row = next(row for row in records
                            if row["Record Type"] == "Tracked bill total")
            canonical = outbound_fulfillment.state(
                conn, include_financial=True)["order_summaries"][0]
            self.assertEqual(
                order_row["Supplier COGS Paid Allocation (INR)"],
                canonical["supplier_cost_paid_paise"] / 100)
            self.assertIn("prorated", order_row[
                "Supplier Payment Allocation Method"])
            self.assertEqual(
                order_row["Supplier Payment Allocation Ratio"],
                canonical["supplier_payment_allocation_ratio"])
            self.assertEqual(bill_row["Bill Total (INR)"], 1809)
            self.assertEqual(bill_row["Bill Shipping Raw"], 203)
            self.assertEqual(bill_row["Bill Payments (INR)"], 900)
            self.assertEqual(bill_row["Bill Balance (INR)"], 909)
            self.assertIn("Do not add", bill_row["Bill Scope"])
        finally:
            conn.close()

    def test_stock_build_remains_in_orders_but_not_phantom_customer(self):
        conn = database()
        try:
            oid = insert_order(conn)
            conn.execute(
                "UPDATE orders SET is_stock=1,customer_name=NULL,"
                "customer_phone=NULL,customer_email=NULL WHERE id=?", (oid,))
            conn.commit()
            outbound_fulfillment.upsert_direct_cost(
                conn, order_id=oid, cost_type="packaging", description="stock box",
                incurred_paise=100, paid_paise=0, actor="tester")
            tabs = network21_sheet._operation_rows(conn)
            self.assertEqual(len(tabs["Orders Master"][1]), 1)
            self.assertEqual(tabs["Customers"][1], [])
        finally:
            conn.close()

    def test_unknown_shopify_collection_stays_blank_and_explained(self):
        conn = database()
        try:
            oid = insert_order(conn)
            conn.execute(
                "UPDATE orders SET shopify_order_id='gid://shopify/Order/old',"
                "shopify_collected_paise=NULL,financial_status='paid' WHERE id=?",
                (oid,))
            conn.commit()
            ready_parcel(conn, [oid])
            tabs = network21_sheet._operation_rows(conn)
            order_headers, order_rows = tabs["Orders Master"]
            order = dict(zip(order_headers, order_rows[0]))
            customer_headers, customer_rows = tabs["Customers"]
            customer = dict(zip(customer_headers, customer_rows[0]))
            self.assertIsNone(order["Collected (INR)"])
            self.assertIsNone(order["Due (INR)"])
            self.assertEqual(
                order["Customer Payment Completeness"],
                "Unknown — exact Shopify net payment not backfilled")
            self.assertIsNone(customer["Tracked Collected (INR)"])
            self.assertIsNone(customer["Tracked Due (INR)"])
            self.assertIn("customer collections", customer["Data Completeness"])
            self.assertIn("balances due", customer["Data Completeness"])
        finally:
            conn.close()

    def test_excluded_refund_is_labelled_in_supplier_cost_details(self):
        conn = database()
        try:
            oid = insert_order(conn)
            conn.execute(
                "UPDATE orders SET shopify_order_id='gid://shopify/Order/refund',"
                "shopify_collected_paise=900000,financial_status='partially_refunded' "
                "WHERE id=?", (oid,))
            conn.execute(
                "INSERT INTO order_direct_costs "
                "(order_id,cost_type,description,incurred_paise,paid_paise) "
                "VALUES (?,?,?,?,?)", (oid, "refund", "legacy refund", 100000, 100000))
            conn.commit()
            ready_parcel(conn, [oid])
            headers, rows = network21_sheet._operation_rows(conn)["Supplier Spend"]
            order_row = next(
                dict(zip(headers, row)) for row in rows
                if dict(zip(headers, row))["Record Type"] == "Order COGS")
            self.assertIn(
                "EXCLUDED FROM PROFIT (Shopify revenue already net)",
                order_row["Additional Cost Details"])
            self.assertEqual(order_row["Additional Direct Incurred (INR)"], 0)
        finally:
            conn.close()


class InPlaceExportTests(unittest.TestCase):
    def setUp(self):
        self.conn = database()
        self.order_id = insert_order(self.conn)
        self.parcel_id = ready_parcel(self.conn, [self.order_id])
        self.code = self.conn.execute(
            "SELECT parcel_code FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0]

    def tearDown(self):
        self.conn.close()

    def test_missing_known_row_is_readded_without_clearing_unknown_row(self):
        existing = [network21_sheet.DISPATCH_HEADERS,
                    dispatch_row("PARTNER-ADDED", note="must remain")]
        with mock.patch.object(google_api, "_call", return_value={}) as call:
            result = network21_sheet.export_dispatch(
                "token", "sheet", self.conn, existing)
        self.assertEqual(result["exported"], 1)
        payload = call.call_args.args[3]
        self.assertEqual(payload["valueInputOption"], "RAW")
        self.assertEqual(payload["data"][0]["range"], "Dispatch Queue!A3:P3")
        self.assertNotIn(":clear", call.call_args.args[0])
        self.assertIsNotNone(self.conn.execute(
            "SELECT sheet_synced_at FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0])

    def test_concurrent_labs_edit_prevents_false_export_confirmation(self):
        existing = [network21_sheet.DISPATCH_HEADERS]

        def raced(*_args, **_kwargs):
            self.conn.execute(
                "UPDATE outbound_parcels SET tracking_id='NEWER',"
                "revision=revision+1,sheet_synced_at=NULL WHERE id=?",
                (self.parcel_id,))
            self.conn.commit()
            return {}

        with mock.patch.object(google_api, "_call", side_effect=raced):
            result = network21_sheet.export_dispatch(
                "token", "sheet", self.conn, existing)
        self.assertEqual(result["raced"], [self.code])
        self.assertIsNone(self.conn.execute(
            "SELECT sheet_synced_at FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0])

    def test_label_failure_blocks_row_export_and_confirmation(self):
        with mock.patch.object(google_api, "_call") as call:
            result = network21_sheet.export_dispatch(
                "token", "sheet", self.conn,
                [network21_sheet.DISPATCH_HEADERS], exclude_codes={self.code})
        call.assert_not_called()
        self.assertEqual(result["label_blocked"], [self.code])
        self.assertIsNone(self.conn.execute(
            "SELECT sheet_synced_at FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0])

    def test_replacement_label_failure_quarantines_existing_old_link(self):
        self.conn.execute(
            "UPDATE outbound_parcels SET sheet_synced_at='old' WHERE id=?",
            (self.parcel_id,))
        self.conn.commit()
        existing = [network21_sheet.DISPATCH_HEADERS, dispatch_row(self.code)]
        with mock.patch.object(google_api, "_call", return_value={}) as call:
            result = network21_sheet.export_dispatch(
                "token", "sheet", self.conn, existing,
                exclude_codes={self.code})
        self.assertEqual(result["label_quarantined"], [self.code])
        payload = call.call_args.args[3]["data"]
        by_range = {item["range"]: item["values"][0] for item in payload}
        self.assertEqual(by_range["Dispatch Queue!K2:L2"], [
            "DO NOT SHIP — updated label pending", "Exception"])
        self.assertEqual(by_range["Dispatch Queue!P2:P2"], [
            "BLOCKED — updated label pending"])
        quarantine = dispatch_row(self.code, status="Exception")
        imported = network21_sheet.import_partner_edits(
            self.conn, [network21_sheet.DISPATCH_HEADERS, quarantine])
        self.assertEqual(imported["updated"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT status FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0], "ready_to_pack")
        self.assertIsNone(self.conn.execute(
            "SELECT sheet_synced_at FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0])

    def test_diverged_multi_order_destination_is_not_exported(self):
        second = insert_order(self.conn, 2)
        pid = ready_parcel(self.conn, [self.order_id, second])
        code = self.conn.execute(
            "SELECT parcel_code FROM outbound_parcels WHERE id=?", (pid,)).fetchone()[0]
        self.conn.execute(
            "UPDATE orders SET address='Different destination' WHERE id=?", (second,))
        self.conn.commit()
        rows, skipped = network21_sheet._ready_dispatch_rows(
            self.conn, network21_sheet._utc_now())
        self.assertNotIn(code, [item["parcel"]["parcel_code"] for item in rows])
        self.assertIn(code, [item["parcel"] for item in skipped])

    def test_complete_export_address_includes_city_and_state_once(self):
        rows, skipped = network21_sheet._ready_dispatch_rows(
            self.conn, network21_sheet._utc_now())
        self.assertFalse(skipped)
        exported = dict(zip(network21_sheet.DISPATCH_HEADERS, rows[0]["row"]))
        self.assertEqual(
            exported["Full Address"], "1 Test Road, Test City, Test State")

    def test_invalid_existing_destination_is_quarantined_not_left_stale(self):
        self.conn.execute(
            "UPDATE orders SET customer_phone=NULL WHERE id=?", (self.order_id,))
        self.conn.execute(
            "UPDATE outbound_parcels SET sheet_synced_at='old' WHERE id=?",
            (self.parcel_id,))
        self.conn.commit()
        existing = [network21_sheet.DISPATCH_HEADERS, dispatch_row(self.code)]
        with mock.patch.object(google_api, "_call", return_value={}) as call:
            result = network21_sheet.export_dispatch(
                "token", "sheet", self.conn, existing)
        self.assertEqual(result["quarantined"], [self.code])
        payload = call.call_args.args[3]["data"]
        by_range = {item["range"]: item["values"][0] for item in payload}
        self.assertEqual(by_range["Dispatch Queue!D2:H2"], [
            "", "", "", "DO NOT SHIP — destination needs LabsOS review", ""])
        self.assertEqual(by_range["Dispatch Queue!K2:L2"], ["", "Exception"])
        self.assertEqual(by_range["Dispatch Queue!P2:P2"], [
            "BLOCKED — do not ship"])
        self.assertIsNone(self.conn.execute(
            "SELECT sheet_synced_at FROM outbound_parcels WHERE id=?",
            (self.parcel_id,)).fetchone()[0])

    def test_sync_preserves_two_sided_partner_conflict(self):
        self.conn.execute(
            "UPDATE outbound_parcels SET tracking_id='LABS',"
            "sheet_snapshot_tracking_id='OLD',sheet_synced_at='old' WHERE id=?",
            (self.parcel_id,))
        self.conn.commit()
        values = [network21_sheet.DISPATCH_HEADERS,
                  dispatch_row(self.code, tracking="PARTNER")]
        temp = tempfile.TemporaryDirectory()
        try:
            path = os.path.join(temp.name, "hermes.db")
            disk = sqlite3.connect(path)
            self.conn.backup(disk)
            disk.close()
            with mock.patch.object(
                    network21_sheet, "ensure_network_resources", return_value={
                        "sheet_id": "sheet", "folder_id": "folder",
                        "protection": {"mode": "strict"},
                    }):
                with mock.patch.object(
                        network21_sheet, "_dispatch_values", return_value=values):
                    with mock.patch.object(
                            network21_sheet, "upload_pending_labels", return_value={
                                "uploaded": 0, "failures": [],
                            }):
                        with mock.patch.object(
                                network21_sheet, "_format_dispatch_tab",
                                return_value={"mode": "strict", "detail": "protected"}):
                            with mock.patch.object(
                                    google_api, "_call", return_value={}) as call:
                                result = network21_sheet.sync_network21(
                                    "token", path)
            self.assertEqual(result["import"]["conflicts"][0]["parcel"], self.code)
            self.assertEqual(result["export"]["preserved_partner_edits"], [self.code])
            payload = call.call_args.args[3]["data"]
            self.assertEqual(
                [item["range"] for item in payload],
                ["Dispatch Queue!A2:K2", "Dispatch Queue!P2:P2"])
            check = sqlite3.connect(path)
            try:
                saved = check.execute(
                    "SELECT tracking_id,sheet_synced_at FROM outbound_parcels WHERE id=?",
                    (self.parcel_id,)).fetchone()
            finally:
                check.close()
            self.assertEqual(saved[0], "LABS")
            self.assertIsNone(saved[1])
        finally:
            temp.cleanup()

    def test_race_is_counted_as_health_issue(self):
        self.assertEqual(network21_sync._issues({
            "export": {"raced": [self.code]}
        }), 1)

    def test_warning_only_protection_is_counted_as_health_issue(self):
        self.assertEqual(network21_sync._issues({
            "warnings": ["derived columns are warning-only"]
        }), 1)


class LabelUploadTests(unittest.TestCase):
    def test_draft_label_is_never_uploaded_to_partner_readable_folder(self):
        conn = database()
        try:
            oid = insert_order(conn)
            pid = outbound_fulfillment.create_parcel(
                conn, order_ids=[oid], route="external_pickup", actor="tester")
            conn.execute(
                "UPDATE outbound_parcels SET label_local_path=?,label_sha256=? "
                "WHERE id=?",
                (f"{oid}/shipping-labels/private.pdf", "a" * 64, pid))
            conn.commit()
            with mock.patch.object(google_api, "upload_drive_file") as upload:
                result = network21_sheet.upload_pending_labels(
                    "token", conn, "partner-readable-folder")
            upload.assert_not_called()
            self.assertEqual(result, {
                "uploaded": 0, "failures": [], "raced": []})
        finally:
            conn.close()

    def test_replacement_updates_same_drive_file_when_hash_changes(self):
        conn = database()
        temp = tempfile.TemporaryDirectory()
        try:
            oid = insert_order(conn)
            pid = ready_parcel(conn, [oid])
            code = conn.execute(
                "SELECT parcel_code FROM outbound_parcels WHERE id=?", (pid,)).fetchone()[0]
            folder = pathlib.Path(temp.name) / str(oid) / "shipping-labels"
            folder.mkdir(parents=True)
            path = folder / f"{code}-token.pdf"
            first = b"%PDF-first"
            path.write_bytes(first)
            first_hash = hashlib.sha256(first).hexdigest()
            relative = f"{oid}/shipping-labels/{path.name}"
            conn.execute(
                "UPDATE outbound_parcels SET label_local_path=?,label_sha256=? WHERE id=?",
                (relative, first_hash, pid))
            conn.commit()
            real_root = os.path.realpath(temp.name)
            with mock.patch.object(network21_sheet, "ORDER_PHOTO_ROOT", real_root):
                with mock.patch.object(google_api, "find_drive_file", return_value=None):
                    with mock.patch.object(google_api, "upload_drive_file", return_value={
                            "id": "drive-1", "webViewLink": "https://drive/drive-1",
                            "appProperties": {"labs_label_sha256": first_hash}}):
                        first_result = network21_sheet.upload_pending_labels(
                            "token", conn, "folder")
            self.assertEqual(first_result["uploaded"], 1)
            second = b"%PDF-second"
            path.write_bytes(second)
            second_hash = hashlib.sha256(second).hexdigest()
            conn.execute(
                "UPDATE outbound_parcels SET label_sha256=?,"
                "sheet_synced_at=NULL WHERE id=?",
                (second_hash, pid))
            conn.commit()
            old_meta = {"id": "drive-1", "parents": ["folder"],
                        "webViewLink": "https://drive/drive-1",
                        "appProperties": {"labs_label_sha256": first_hash}}
            with mock.patch.object(network21_sheet, "ORDER_PHOTO_ROOT", real_root):
                with mock.patch.object(google_api, "drive_file", return_value=old_meta):
                    with mock.patch.object(
                            google_api, "update_drive_file_content",
                            return_value={"id": "drive-1",
                                          "webViewLink": "https://drive/drive-1",
                                          "appProperties": {
                                              "labs_label_sha256": second_hash}}) as update:
                        second_result = network21_sheet.upload_pending_labels(
                            "token", conn, "folder")
            self.assertEqual(second_result["uploaded"], 1)
            self.assertEqual(update.call_args.args[1], "drive-1")
            saved = conn.execute(
                "SELECT label_drive_id,sheet_synced_at FROM outbound_parcels WHERE id=?",
                (pid,)).fetchone()
            self.assertEqual(saved["label_drive_id"], "drive-1")
            self.assertIsNone(saved["sheet_synced_at"])
        finally:
            conn.close()
            temp.cleanup()

    def test_label_replacement_race_never_confirms_stale_drive_content(self):
        conn = database()
        temp = tempfile.TemporaryDirectory()
        try:
            oid = insert_order(conn)
            pid = ready_parcel(conn, [oid])
            parcel = conn.execute(
                "SELECT parcel_code,revision FROM outbound_parcels WHERE id=?",
                (pid,)).fetchone()
            folder = pathlib.Path(temp.name) / str(oid) / "shipping-labels"
            folder.mkdir(parents=True)
            path_a = folder / "label-a.pdf"
            path_b = folder / "label-b.pdf"
            data_a = b"%PDF-label-a"
            data_b = b"%PDF-label-b"
            path_a.write_bytes(data_a)
            path_b.write_bytes(data_b)
            hash_a = hashlib.sha256(data_a).hexdigest()
            hash_b = hashlib.sha256(data_b).hexdigest()
            relative_a = f"{oid}/shipping-labels/{path_a.name}"
            relative_b = f"{oid}/shipping-labels/{path_b.name}"
            conn.execute(
                "UPDATE outbound_parcels SET label_local_path=?,label_sha256=? "
                "WHERE id=?", (relative_a, hash_a, pid))
            conn.commit()

            def replace_while_uploading(*_args, **_kwargs):
                conn.execute(
                    "UPDATE outbound_parcels SET label_local_path=?,label_sha256=?,"
                    "revision=revision+1,sheet_synced_at=NULL WHERE id=?",
                    (relative_b, hash_b, pid))
                conn.commit()
                return {
                    "id": "drive-a", "webViewLink": "https://drive/drive-a",
                    "appProperties": {"labs_label_sha256": hash_a},
                }

            with mock.patch.object(
                    network21_sheet, "ORDER_PHOTO_ROOT",
                    os.path.realpath(temp.name)):
                with mock.patch.object(google_api, "find_drive_file", return_value=None):
                    with mock.patch.object(
                            google_api, "upload_drive_file",
                            side_effect=replace_while_uploading):
                        result = network21_sheet.upload_pending_labels(
                            "token", conn, "folder")
            self.assertEqual(result["uploaded"], 0)
            self.assertEqual(result["raced"], [parcel["parcel_code"]])
            self.assertEqual(result["failures"][0]["parcel"], parcel["parcel_code"])
            saved = conn.execute(
                "SELECT label_local_path,label_sha256,label_drive_id,"
                "sheet_synced_at,revision FROM outbound_parcels WHERE id=?",
                (pid,)).fetchone()
            self.assertEqual(saved["label_local_path"], relative_b)
            self.assertEqual(saved["label_sha256"], hash_b)
            self.assertIsNone(saved["label_drive_id"])
            self.assertIsNone(saved["sheet_synced_at"])
            self.assertGreater(saved["revision"], parcel["revision"])
        finally:
            conn.close()
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
