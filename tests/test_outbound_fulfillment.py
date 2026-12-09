#!/usr/bin/env python3
"""Focused regressions for outbound parcels, labels, and order profit."""

import ast
import json
import pathlib
import re
import sqlite3
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import outbound_fulfillment as outbound
import customers as customers_mod
import order_metrics
import shopify_order_sync


class OutboundFixture(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_no INTEGER UNIQUE,
                received_at TEXT DEFAULT (datetime('now')),
                customer_name TEXT,
                customer_phone TEXT,
                customer_email TEXT,
                address TEXT,
                city TEXT,
                state TEXT,
                pincode TEXT,
                source TEXT,
                price_inr REAL,
                quantity INTEGER DEFAULT 1,
                sale_total_paise INTEGER,
                supplier_cost REAL,
                supplier_cost_ccy TEXT DEFAULT 'INR',
                bill_id INTEGER,
                shopify_order_id TEXT,
                shopify_collected_paise INTEGER,
                shopify_cancelled_at TEXT,
                financial_status TEXT,
                status TEXT DEFAULT 'pending',
                is_stock INTEGER DEFAULT 0,
                local_hidden INTEGER DEFAULT 0
            );
            CREATE TABLE order_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                created_at TEXT DEFAULT (datetime('now')),
                actor TEXT,
                kind TEXT NOT NULL,
                detail TEXT
            );
            CREATE TABLE order_customer_receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                amount_paise INTEGER NOT NULL
            );
            CREATE TABLE supplier_bills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT,
                total REAL,
                currency TEXT
            );
            CREATE TABLE supplier_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_id INTEGER,
                amount REAL,
                currency TEXT
            );
        """)
        # This row predates migration and must remain untracked.
        self.old_order = self.add_order(order_no=1)
        outbound.ensure_schema(self.conn)

    def tearDown(self):
        self.conn.close()

    def add_order(self, *, order_no=None, name="Asha", phone="9876543210",
                  address="12 Lake Road, Mumbai", pincode="400001",
                  city="Mumbai", state="Maharashtra",
                  price=2000, quantity=1, supplier_cost=500,
                  supplier_ccy="INR", bill_id=None, shopify_id=None,
                  shopify_collected_paise=None,
                  shopify_cancelled_at=None,
                  financial_status="paid", status="pending", is_stock=0):
        if order_no is None:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(order_no),0)+1 FROM orders").fetchone()
            order_no = int(row[0])
        cur = self.conn.execute(
            "INSERT INTO orders (order_no,customer_name,customer_phone,address,"
            "city,state,pincode,price_inr,quantity,supplier_cost,supplier_cost_ccy,"
            "bill_id,shopify_order_id,shopify_collected_paise,financial_status,"
            "shopify_cancelled_at,status,is_stock) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (order_no, name, phone, address, city, state, pincode, price, quantity,
             supplier_cost, supplier_ccy, bill_id, shopify_id,
             shopify_collected_paise, financial_status, shopify_cancelled_at,
             status, is_stock))
        self.conn.commit()
        return cur.lastrowid

    def create(self, order_ids, route="network21_surface", status="draft"):
        return outbound.create_parcel(
            self.conn, order_ids=order_ids, route=route, status=status,
            actor="admin@example.test", name_tag="BOX-1")

    def summary(self, order_id, rates=None):
        return outbound.state(
            self.conn, order_id, fx_rates=rates or {"USD": 100},
            include_financial=True)["order_summaries"][0]


class EnrollmentAndParcelTests(OutboundFixture):
    def test_existing_rows_stay_untracked_and_new_rows_are_triggered(self):
        old = self.summary(self.old_order)
        self.assertFalse(old["tracked"])
        self.assertIsNone(old["estimated_profit_paise"])
        stored = self.conn.execute(
            "SELECT shopify_collected_paise,shopify_cancelled_at,"
            "outbound_tracking_started_at FROM orders WHERE id=?",
            (self.old_order,)).fetchone()
        self.assertEqual(tuple(stored), (None, None, None))

        new_order = self.add_order()
        self.assertTrue(self.summary(new_order)["tracked"])

        self.create([self.old_order])
        self.assertTrue(self.summary(self.old_order)["tracked"])

    def test_finalize_does_not_enrol_an_untracked_historical_order(self):
        with self.assertRaisesRegex(outbound.ValidationError, "not tracked"):
            outbound.finalize_costs(
                self.conn, self.old_order, True, "admin@example.test",
                fx_rates={"USD": 100})
        self.assertFalse(self.summary(self.old_order)["tracked"])

    def test_many_to_many_links_but_rejects_mixed_destinations(self):
        second = self.add_order(name="Asha", phone="+91 98765 43210",
                                address="12  Lake Road, Mumbai", pincode="400 001")
        parcel_id = self.create([self.old_order, second])
        state = outbound.state(self.conn, self.old_order)
        self.assertEqual(state["parcels"][0]["order_ids"],
                         [self.old_order, second])

        other = self.add_order(name="Ravi", address="99 Other Road")
        with self.assertRaisesRegex(outbound.ValidationError,
                                   "same recipient, phone, address"):
            self.create([self.old_order, other])

    def test_network_parcel_can_be_created_ready_with_complete_destination(self):
        parcel_id = self.create([self.old_order], status="ready_to_pack")
        row = self.conn.execute(
            "SELECT status,ready_at FROM outbound_parcels WHERE id=?",
            (parcel_id,)).fetchone()
        self.assertEqual(row["status"], "ready_to_pack")
        self.assertTrue(row["ready_at"])

    def test_physical_name_tag_is_required_from_ready_onward(self):
        with self.assertRaisesRegex(outbound.ValidationError,
                                   "physical name tag"):
            outbound.create_parcel(
                self.conn, order_ids=[self.old_order],
                route="network21_surface", status="ready_to_pack",
                actor="admin@example.test", name_tag="")

        parcel_id = outbound.create_parcel(
            self.conn, order_ids=[self.old_order], route="network21_surface",
            status="draft", actor="admin@example.test", name_tag="")
        self.assertEqual(self.conn.execute(
            "SELECT name_tag FROM outbound_parcels WHERE id=?", (parcel_id,)
        ).fetchone()[0], "")
        with self.assertRaisesRegex(outbound.ValidationError,
                                   "physical name tag"):
            outbound.update_parcel(
                self.conn, parcel_id, {"status": "ready_to_pack"},
                "admin@example.test")
        outbound.update_parcel(
            self.conn, parcel_id,
            {"status": "ready_to_pack", "name_tag": "ASHA-01"},
            "admin@example.test")
        with self.assertRaisesRegex(outbound.ValidationError,
                                   "physical name tag"):
            outbound.update_parcel(
                self.conn, parcel_id, {"name_tag": ""},
                "admin@example.test")

    def test_ready_requires_complete_destination(self):
        incomplete = self.add_order(
            phone="", address="", city="", state="", pincode="")
        parcel_id = self.create([incomplete])
        with self.assertRaisesRegex(outbound.ValidationError,
                                   "phone, full address, pincode"):
            outbound.update_parcel(
                self.conn, parcel_id, {"status": "ready_to_pack"},
                "admin@example.test")

    def test_full_address_includes_separate_city_and_state_once(self):
        row = self.conn.execute(
            "SELECT * FROM orders WHERE id=?", (self.old_order,)).fetchone()
        self.assertEqual(
            outbound.full_address(row),
            "12 Lake Road, Mumbai, Maharashtra")
        self.assertEqual(
            outbound.full_address({"address": "Delhiwala Road", "city": "Delhi"}),
            "Delhiwala Road, Delhi")
        self.assertEqual(
            outbound.full_address({"address": "12 Lake Road"}),
            "12 Lake Road")
        self.conn.execute(
            "UPDATE orders SET address='12 Lake Road, Mumbai, Maharashtra' "
            "WHERE id=?", (self.old_order,))
        row = self.conn.execute(
            "SELECT * FROM orders WHERE id=?", (self.old_order,)).fetchone()
        self.assertEqual(
            outbound.full_address(row),
            "12 Lake Road, Mumbai, Maharashtra")

    def test_external_pickup_requires_label_and_carrier_before_ready(self):
        parcel_id = self.create([self.old_order], route="external_pickup")
        with self.assertRaisesRegex(outbound.ValidationError, "label PDF"):
            outbound.update_parcel(
                self.conn, parcel_id, {"status": "ready_to_pack", "carrier": "BlueDart"},
                "admin@example.test")
        relative = outbound.make_label_relative_path(
            self.old_order, "TL-P000001", "abcd1234")
        outbound.record_label(
            self.conn, parcel_id=parcel_id, relative_path=relative,
            filename="label.pdf", size_bytes=10, sha256="a" * 64,
            actor="admin@example.test")
        with self.assertRaisesRegex(outbound.ValidationError, "carrier"):
            outbound.update_parcel(
                self.conn, parcel_id, {"status": "ready_to_pack"},
                "admin@example.test")
        outbound.update_parcel(
            self.conn, parcel_id,
            {"status": "ready_to_pack", "carrier": "BlueDart"},
            "admin@example.test")
        self.assertEqual(
            self.conn.execute("SELECT status FROM outbound_parcels WHERE id=?",
                              (parcel_id,)).fetchone()[0],
            "ready_to_pack")

    def test_forward_only_status_and_route_specific_skip(self):
        parcel_id = self.create([self.old_order], status="ready_to_pack")
        outbound.update_parcel(
            self.conn, parcel_id, {"status": "packed"}, "admin@example.test")
        with self.assertRaises(outbound.ConflictError):
            outbound.update_parcel(
                self.conn, parcel_id, {"status": "draft"}, "admin@example.test")
        outbound.update_parcel(
            self.conn, parcel_id, {"status": "in_transit"}, "admin@example.test")
        outbound.update_parcel(
            self.conn, parcel_id, {"status": "delivered"}, "admin@example.test")
        with self.assertRaises(outbound.ConflictError):
            outbound.update_parcel(
                self.conn, parcel_id, {"status": "in_transit"},
                "admin@example.test")

    def test_financial_update_is_order_independent(self):
        parcel_id = self.create([self.old_order])
        outbound.update_parcel(
            self.conn, parcel_id,
            {"partner_cost_paise": 5000, "partner_cost_paid_paise": 5000},
            "admin@example.test", allow_financial=True)
        row = self.conn.execute(
            "SELECT partner_cost_paise,partner_cost_paid_paise,"
            "partner_cost_paid_at FROM outbound_parcels WHERE id=?",
            (parcel_id,)).fetchone()
        self.assertEqual(tuple(row[:2]), (5000, 5000))
        self.assertTrue(row[2])

    def test_label_path_is_private_and_confined_to_order_tree(self):
        parcel_id = self.create([self.old_order])
        relative = outbound.make_label_relative_path(
            self.old_order, "TL-P000001", "abcd1234")
        outbound.record_label(
            self.conn, parcel_id=parcel_id, relative_path=relative,
            filename="private.pdf", size_bytes=10, sha256="a" * 64,
            actor="admin@example.test")
        serialized = json.dumps(outbound.state(self.conn, self.old_order))
        self.assertNotIn("shipping-labels", serialized)
        with tempfile.TemporaryDirectory() as root:
            path = outbound.safe_label_path(root, relative)
            self.assertTrue(path.startswith(str(pathlib.Path(root).resolve())))
            with self.assertRaises(outbound.ValidationError):
                outbound.safe_label_path(root, "../secret.pdf")

    def test_sheet_sync_timestamp_tracks_only_current_dispatch_export(self):
        parcel_id = self.create([self.old_order])
        self.conn.execute(
            "UPDATE outbound_parcels SET sheet_synced_at='2026-08-16T01:00:00Z' "
            "WHERE id=?", (parcel_id,))
        self.conn.commit()
        # Carrier cost/payment are private internal accounting fields.
        outbound.update_parcel(
            self.conn, parcel_id,
            {"carrier_cost_paise": 1000, "carrier_cost_paid_paise": 1000},
            "admin@example.test", allow_financial=True)
        self.assertEqual(self.conn.execute(
            "SELECT sheet_synced_at FROM outbound_parcels WHERE id=?",
            (parcel_id,)).fetchone()[0], "2026-08-16T01:00:00Z")
        outbound.update_parcel(
            self.conn, parcel_id, {"name_tag": "BOX-2"}, "admin@example.test")
        self.assertIsNone(self.conn.execute(
            "SELECT sheet_synced_at FROM outbound_parcels WHERE id=?",
            (parcel_id,)).fetchone()[0])
        self.conn.execute(
            "UPDATE outbound_parcels SET sheet_synced_at='2026-08-16T02:00:00Z' "
            "WHERE id=?", (parcel_id,))
        self.conn.execute(
            "UPDATE orders SET customer_phone='9999999999' WHERE id=?",
            (self.old_order,))
        self.conn.commit()
        self.assertIsNone(self.conn.execute(
            "SELECT sheet_synced_at FROM outbound_parcels WHERE id=?",
            (parcel_id,)).fetchone()[0])


class ProfitTests(OutboundFixture):
    def test_profit_allocates_shared_parcel_and_finalizes_explicitly(self):
        second = self.add_order()
        parcel_id = self.create([self.old_order, second])
        outbound.update_parcel(
            self.conn, parcel_id,
            {"partner_cost_paise": 101, "partner_cost_paid_paise": 51,
             "carrier_cost_paise": 99, "carrier_cost_paid_paise": 49},
            "admin@example.test", allow_financial=True)
        outbound.upsert_direct_cost(
            self.conn, order_id=self.old_order, cost_type="packaging",
            description="box", incurred_paise=100, paid_paise=50,
            actor="admin@example.test")
        self.conn.execute(
            "INSERT INTO order_customer_receipts (order_id,amount_paise) VALUES (?,?)",
            (self.old_order, 100_000))
        self.conn.commit()

        summary = self.summary(self.old_order)
        self.assertEqual(summary["revenue_paise"], 200_000)
        self.assertEqual(summary["supplier_cost_incurred_paise"], 50_000)
        self.assertIsNone(summary["supplier_cost_paid_paise"])
        self.assertFalse(summary["supplier_cost_paid_known"])
        self.assertEqual(summary["outbound_cost_incurred_paise"], 100)
        self.assertEqual(summary["direct_cost_incurred_paise"], 100)
        self.assertEqual(summary["estimated_profit_paise"], 149_800)
        self.assertEqual(summary["collected_paise"], 100_000)
        self.assertEqual(summary["due_paise"], 100_000)
        self.assertIsNone(summary["final_profit_paise"])

        outbound.finalize_costs(
            self.conn, self.old_order, True, "admin@example.test",
            fx_rates={"USD": 100})
        self.assertEqual(self.summary(self.old_order)["final_profit_paise"], 149_800)

    def test_partial_supplier_payment_is_deterministically_prorated(self):
        bill = self.conn.execute(
            "INSERT INTO supplier_bills (status,total,currency) "
            "VALUES ('acknowledged',200,'USD')").lastrowid
        self.conn.execute(
            "INSERT INTO supplier_payments (bill_id,amount,currency) VALUES (?,?,?)",
            (bill, 50, "USD"))
        order_id = self.add_order(supplier_cost=100, supplier_ccy="USD", bill_id=bill)
        summary = self.summary(order_id, {"USD": 100})
        self.assertEqual(summary["supplier_cost_incurred_paise"], 1_000_000)
        self.assertEqual(summary["supplier_cost_paid_paise"], 250_000)
        self.assertTrue(summary["supplier_cost_paid_known"])
        self.assertEqual(summary["supplier_payment_allocation_ratio"], 0.25)

    def test_unknown_supplier_currency_keeps_profit_incomplete(self):
        order_id = self.add_order(supplier_cost=100, supplier_ccy="RMB")
        summary = self.summary(order_id, {"USD": 100})
        self.assertIsNone(summary["supplier_cost_incurred_paise"])
        self.assertIsNone(summary["estimated_profit_paise"])
        self.assertIn("missing FX rate for RMB", " ".join(summary["missing_cost_basis"]))

    def test_shopify_net_refund_cannot_be_counted_twice(self):
        order_id = self.add_order(
            shopify_id="gid://shopify/Order/1",
            financial_status="partially_refunded", price=1500,
            shopify_collected_paise=150_000)
        with self.assertRaisesRegex(outbound.ValidationError,
                                   "effective final sale value"):
            outbound.upsert_direct_cost(
                self.conn, order_id=order_id, cost_type="refund",
                description="Shopify refund", incurred_paise=50_000,
                paid_paise=50_000, actor="admin@example.test")
        summary = self.summary(order_id)
        self.assertTrue(summary["revenue_is_net_of_shopify_refunds"])
        self.assertEqual(summary["revenue_basis"], "shopify_net_after_refunds")
        self.assertEqual(summary["collected_paise"], summary["revenue_paise"])
        self.assertEqual(summary["due_paise"], 0)
        self.assertTrue(summary["collection_allocation_pending"])

        # A row entered before the guard must also not corrupt current profit.
        self.conn.execute(
            "INSERT INTO order_direct_costs "
            "(order_id,cost_type,description,incurred_paise,paid_paise) "
            "VALUES (?,?,?,?,?)", (order_id, "refund", "legacy", 50_000, 50_000))
        self.conn.commit()
        summary = self.summary(order_id)
        self.assertEqual(summary["direct_cost_incurred_paise"], 0)
        self.assertEqual(summary["excluded_refund_cost_paise"], 50_000)
        self.assertTrue(summary["accounting_warnings"])

        manual = self.add_order(financial_status="paid")
        outbound.upsert_direct_cost(
            self.conn, order_id=manual, cost_type="refund",
            description="manual refund", incurred_paise=10_000,
            paid_paise=10_000, actor="admin@example.test")
        self.assertEqual(self.summary(manual)["direct_cost_incurred_paise"], 10_000)

        final_value_order = self.add_order(financial_status="paid")
        self.conn.execute(
            "UPDATE orders SET sale_total_paise=180000 WHERE id=?",
            (final_value_order,))
        self.conn.commit()
        with self.assertRaisesRegex(outbound.ValidationError,
                                   "effective final sale value"):
            outbound.upsert_direct_cost(
                self.conn, order_id=final_value_order, cost_type="refund",
                description="would double count", incurred_paise=20_000,
                paid_paise=20_000, actor="admin@example.test")

    def test_shopify_refund_basis_overrides_stale_manual_sale_total(self):
        partial = self.add_order(
            shopify_id="gid://shopify/Order/stale-partial-refund",
            financial_status="partially_refunded", price=1500,
            shopify_collected_paise=100_000)
        self.conn.execute(
            "UPDATE orders SET sale_total_paise=250000 WHERE id=?", (partial,))
        self.conn.commit()
        summary = self.summary(partial)
        self.assertEqual(summary["revenue_paise"], 150_000)
        self.assertEqual(summary["collected_paise"], 100_000)
        self.assertEqual(summary["due_paise"], 50_000)
        self.assertEqual(summary["estimated_profit_paise"], 100_000)
        self.assertEqual(summary["revenue_basis"], "shopify_net_after_refunds")
        self.assertTrue(
            summary["sale_total_override_ignored_for_shopify_refund"])

        refunded = self.add_order(
            shopify_id="gid://shopify/Order/stale-full-refund",
            financial_status="refunded", price=500,
            shopify_collected_paise=0)
        self.conn.execute(
            "UPDATE orders SET sale_total_paise=250000 WHERE id=?", (refunded,))
        self.conn.commit()
        refunded_summary = self.summary(refunded)
        self.assertEqual(refunded_summary["revenue_paise"], 0)
        self.assertEqual(refunded_summary["estimated_profit_paise"], -50_000)
        self.assertTrue(
            refunded_summary["sale_total_override_ignored_for_shopify_refund"])

    def test_shopify_paid_is_unallocated_not_customer_due(self):
        order_id = self.add_order(
            shopify_id="gid://shopify/Order/2", financial_status="paid", price=2500,
            shopify_collected_paise=250_000)
        summary = self.summary(order_id)
        self.assertEqual(summary["revenue_paise"], 250_000)
        self.assertEqual(summary["collected_paise"], 250_000)
        self.assertEqual(summary["locally_allocated_paise"], 0)
        self.assertEqual(summary["due_paise"], 0)
        self.assertEqual(summary["collection_source"], "shopify_net_payment")
        self.assertTrue(summary["collection_known"])
        self.assertTrue(summary["collection_allocation_pending"])

    def test_legacy_shopify_collection_is_unknown_not_guessed(self):
        order_id = self.add_order(
            shopify_id="gid://shopify/Order/legacy",
            financial_status="paid", price=2500,
            shopify_collected_paise=None)
        self.conn.execute(
            "INSERT INTO order_customer_receipts (order_id,amount_paise) "
            "VALUES (?,?)", (order_id, 75_000))
        self.conn.commit()
        summary = self.summary(order_id)
        self.assertIsNone(summary["collected_paise"])
        self.assertIsNone(summary["due_paise"])
        self.assertIsNone(summary["overpaid_paise"])
        self.assertFalse(summary["collection_known"])
        self.assertEqual(summary["locally_allocated_paise"], 75_000)
        self.assertEqual(
            summary["collection_source"], "shopify_net_payment_missing")
        self.assertIsNone(summary["collection_allocation_pending"])

    def test_shopify_partially_paid_uses_exact_net_payment(self):
        order_id = self.add_order(
            shopify_id="gid://shopify/Order/3",
            financial_status="partially_paid", price=2500,
            shopify_collected_paise=75_000)
        summary = self.summary(order_id)
        self.assertEqual(summary["revenue_paise"], 250_000)
        self.assertEqual(summary["collected_paise"], 75_000)
        self.assertEqual(summary["due_paise"], 175_000)
        self.assertEqual(summary["collection_source"], "shopify_net_payment")
        self.assertTrue(summary["collection_allocation_pending"])
        self.conn.execute(
            "INSERT INTO order_customer_receipts (order_id,amount_paise) "
            "VALUES (?,?)", (order_id, 75_000))
        self.conn.commit()
        self.assertFalse(
            self.summary(order_id)["collection_allocation_pending"])

    def test_cancelled_and_stock_orders_do_not_manufacture_sales(self):
        cancelled = self.add_order(status="cancelled", price=2500)
        cancelled_summary = self.summary(cancelled)
        self.assertFalse(cancelled_summary["is_sale"])
        self.assertEqual(cancelled_summary["revenue_paise"], 0)
        self.assertEqual(cancelled_summary["estimated_profit_paise"], -50_000)

        stock = self.add_order(is_stock=1, price=2500)
        stock_summary = self.summary(stock)
        self.assertFalse(stock_summary["is_sale"])
        self.assertIsNone(stock_summary["revenue_paise"])
        self.assertIsNone(stock_summary["estimated_profit_paise"])
        self.assertIn("stock build", " ".join(stock_summary["missing_cost_basis"]))

    def test_committed_shopify_cancellation_is_not_a_sale(self):
        order_id = self.add_order(
            shopify_id="gid://shopify/Order/cancelled",
            shopify_collected_paise=250_000,
            shopify_cancelled_at="2026-08-16T01:02:03Z",
            status="at_supplier", price=2500)
        summary = self.summary(order_id)
        self.assertFalse(summary["is_sale"])
        self.assertEqual(summary["revenue_paise"], 0)
        self.assertEqual(summary["estimated_profit_paise"], -50_000)
        self.assertEqual(summary["collected_paise"], 250_000)
        self.assertEqual(summary["overpaid_paise"], 250_000)
        self.assertEqual(self.conn.execute(
            f"SELECT COUNT(*) FROM orders WHERE {order_metrics.SALE_ORDER_PREDICATE}"
        ).fetchone()[0], 1)
        customer = customers_mod.upsert_from_order(
            self.conn, dict(self.conn.execute(
                "SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()))
        self.assertEqual(customer["orders_count"], 1)
        self.assertEqual(customer["total_spent"], 2000.0)
        with self.assertRaisesRegex(outbound.ValidationError,
                                   "effective final sale value"):
            outbound.upsert_direct_cost(
                self.conn, order_id=order_id, cost_type="refund",
                description="would double count", incurred_paise=250_000,
                paid_paise=250_000, actor="admin@example.test")

    def test_profit_basis_change_reopens_but_noop_update_does_not(self):
        cost_id = outbound.upsert_direct_cost(
            self.conn, order_id=self.old_order, cost_type="packaging",
            description="box", incurred_paise=100, paid_paise=0,
            actor="admin@example.test")
        outbound.finalize_costs(
            self.conn, self.old_order, True, "admin@example.test",
            fx_rates={"USD": 100})
        finalized = self.conn.execute(
            "SELECT outbound_costs_finalized_at FROM orders WHERE id=?",
            (self.old_order,)).fetchone()[0]
        self.conn.execute(
            "UPDATE orders SET price_inr=price_inr WHERE id=?", (self.old_order,))
        self.conn.commit()
        self.assertEqual(self.conn.execute(
            "SELECT outbound_costs_finalized_at FROM orders WHERE id=?",
            (self.old_order,)).fetchone()[0], finalized)
        outbound.upsert_direct_cost(
            self.conn, order_id=self.old_order, cost_id=cost_id,
            cost_type="packaging", description="box", incurred_paise=100,
            paid_paise=100, actor="admin@example.test")
        self.assertEqual(self.conn.execute(
            "SELECT outbound_costs_finalized_at FROM orders WHERE id=?",
            (self.old_order,)).fetchone()[0], finalized)
        self.conn.execute(
            "UPDATE orders SET price_inr=price_inr+1 WHERE id=?", (self.old_order,))
        self.conn.commit()
        self.assertIsNone(self.conn.execute(
            "SELECT outbound_costs_finalized_at FROM orders WHERE id=?",
            (self.old_order,)).fetchone()[0])

        shopify_order = self.add_order(
            shopify_id="gid://shopify/Order/cancel-after-commit",
            shopify_collected_paise=200_000)
        outbound.finalize_costs(
            self.conn, shopify_order, True, "admin@example.test",
            fx_rates={"USD": 100})
        self.conn.execute(
            "UPDATE orders SET shopify_cancelled_at=? WHERE id=?",
            ("2026-08-16T01:02:03Z", shopify_order))
        self.conn.commit()
        self.assertIsNone(self.conn.execute(
            "SELECT outbound_costs_finalized_at FROM orders WHERE id=?",
            (shopify_order,)).fetchone()[0])


class ShopifySyncValueTests(unittest.TestCase):
    def test_exact_net_payment_uses_decimal_paise_and_missing_stays_unknown(self):
        self.assertEqual(shopify_order_sync._collected_paise({
            "netPaymentSet": {"shopMoney": {"amount": "750.005"}}
        }), 75_001)
        self.assertEqual(shopify_order_sync._collected_paise({
            "netPaymentSet": {"shopMoney": {"amount": "-1.00"}}
        }), 0)
        self.assertIsNone(shopify_order_sync._collected_paise({}))
        self.assertIsNone(shopify_order_sync._collected_paise({
            "netPaymentSet": {"shopMoney": {"amount": "not-money"}}
        }))

    def test_partially_refunded_revenue_keeps_positive_outstanding_balance(self):
        order = {
            "displayFinancialStatus": "PARTIALLY_REFUNDED",
            "netPaymentSet": {"shopMoney": {"amount": "750.00"}},
            "totalOutstandingSet": {"shopMoney": {"amount": "1750.00"}},
            "currentTotalPriceSet": {"shopMoney": {"amount": "2700.00"}},
        }
        self.assertEqual(shopify_order_sync._order_amount(order), 2500.0)
        self.assertEqual(shopify_order_sync._collected_paise(order), 75_000)

    def test_sync_schema_adds_nullable_facts_without_backfilling_old_rows(self):
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute(
                "CREATE TABLE orders (id INTEGER PRIMARY KEY, marker TEXT)")
            conn.execute("INSERT INTO orders (id,marker) VALUES (1,'historical')")
            conn.commit()
            shopify_order_sync._ensure_sync_schema(conn)
            row = conn.execute(
                "SELECT shopify_collected_paise,shopify_cancelled_at "
                "FROM orders WHERE id=1").fetchone()
            self.assertEqual(row, (None, None))
        finally:
            conn.close()


class OrderSqlShapeTests(unittest.TestCase):
    def _bound_sql_calls(self, filename):
        tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or len(node.args) < 2:
                continue
            sql_node, params_node = node.args[:2]
            if not (isinstance(sql_node, ast.Constant)
                    and isinstance(sql_node.value, str)
                    and isinstance(params_node, ast.Tuple)):
                continue
            yield node.lineno, " ".join(sql_node.value.split()), len(params_node.elts)

    def test_order_insert_and_shopify_update_bind_counts_match(self):
        insert_counts = {"shopify_order_sync.py": 0, "agent_chat_server.py": 0}
        update_count = 0
        for filename in insert_counts:
            for lineno, sql, bound_count in self._bound_sql_calls(filename):
                if "INSERT INTO orders (" in sql:
                    match = re.search(
                        r"INSERT INTO orders \((.*?)\) VALUES \((.*?)\)", sql)
                    self.assertIsNotNone(match, (filename, lineno))
                    columns = [value.strip() for value in match.group(1).split(",")]
                    values = [value.strip() for value in match.group(2).split(",")]
                    self.assertEqual(len(columns), len(values), (filename, lineno))
                    self.assertEqual(
                        match.group(2).count("?"), bound_count, (filename, lineno))
                    insert_counts[filename] += 1
                if (filename == "shopify_order_sync.py"
                        and sql.startswith("UPDATE orders SET financial_status=")):
                    self.assertEqual(sql.count("?"), bound_count, (filename, lineno))
                    update_count += 1
        self.assertEqual(insert_counts, {
            "shopify_order_sync.py": 1,
            # /orders/create, /orders/bulk, the public order-link submit, and
            # /supplier/create (2026-09-22) — the Builds page's own "Add build",
            # the only insert reachable by a non-admin account. Its column list
            # names no customer or price field at all, which is the property
            # this count exists to make someone re-check.
            "agent_chat_server.py": 4,
        })
        self.assertEqual(update_count, 1)


class ShopifyCheckoutOptionsTests(unittest.TestCase):
    """Size, bracelet and logo are the build brief; they must read exactly as
    the customer chose them, even after the store renames an option."""

    @staticmethod
    def _variant(*pairs):
        return {"selectedOptions": [{"name": n, "value": v} for n, v in pairs]}

    def _line(self, title, *pairs, **extra):
        item = {"title": "Watch", "currentQuantity": 1, "variantTitle": title,
                "variant": self._variant(*pairs) if pairs else None}
        item.update(extra)
        return item

    def test_options_are_labelled_from_a_matching_variant(self):
        line = self._line("36 / Jubilee / SEIKO Logo", ("Size (mm)", "36"),
                          ("Belt/Strap", "Jubilee"), ("Logo", "SEIKO Logo"))
        self.assertEqual(shopify_order_sync._line_options(line),
                         "36 mm · Jubilee · SEIKO Logo")

    def test_purchase_snapshot_wins_over_a_later_rename(self):
        line = self._line("36 / Jubilee / No Logo", ("Size (mm)", "36"),
                          ("Belt/Strap", "Jubilee"), ("Logo", "TLCO Logo"))
        self.assertEqual(shopify_order_sync._line_options(line),
                         "36 mm · Jubilee · No Logo")

    def test_deleted_or_restructured_variant_never_gets_a_guessed_label(self):
        self.assertEqual(
            shopify_order_sync._line_options(self._line("39 / Presidential")),
            "39 · Presidential")
        self.assertEqual(
            shopify_order_sync._line_options(
                self._line("Steel / 2", ("Material", "Steel"), ("Logo", "SEIKO"))),
            "Steel · 2")

    def test_value_containing_a_slash_stays_whole(self):
        line = self._line("Black / Gold / 40", ("Colour", "Black / Gold"), ("Size", "40"))
        self.assertEqual(shopify_order_sync._line_options(line),
                         "Black / Gold · Size 40")

    def test_default_or_missing_variant_is_empty(self):
        self.assertEqual(shopify_order_sync._line_options(
            self._line("Default Title", ("Title", "Default Title"))), "")
        self.assertEqual(shopify_order_sync._line_options(self._line(None)), "")
        self.assertEqual(shopify_order_sync._checkout_options({}), "")
        self.assertEqual(shopify_order_sync._checkout_options({"lineItems": None}), "")

    def test_order_summary_ignores_removed_lines_and_names_each_of_several(self):
        size36 = self._line("36 / Jubilee", ("Size (mm)", "36"), ("Belt", "Jubilee"))
        size39 = self._line("39 / Jubilee", ("Size (mm)", "39"), ("Belt", "Jubilee"))
        removed = dict(size36, currentQuantity=0)
        self.assertEqual(shopify_order_sync._checkout_options(
            {"lineItems": {"nodes": [removed, size39]}}), "39 mm · Jubilee")
        # a fully cancelled order still says what had been ordered
        self.assertEqual(shopify_order_sync._checkout_options(
            {"lineItems": {"nodes": [removed]}}), "36 mm · Jubilee")
        two = [dict(size36, title="A"), dict(size39, title="B")]
        self.assertEqual(shopify_order_sync._checkout_options(
            {"lineItems": {"nodes": two}}),
            "A: 36 mm · Jubilee + B: 39 mm · Jubilee")

    def test_sync_schema_adds_the_options_column(self):
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO orders (id) VALUES (1)")
            conn.commit()
            shopify_order_sync._ensure_sync_schema(conn)
            self.assertEqual(conn.execute(
                "SELECT shopify_options FROM orders WHERE id=1").fetchone(), (None,))
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
