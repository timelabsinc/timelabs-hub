"""Customer order links: token lifecycle, validation, and what the pages show.

order_link_lib is deliberately importable without agent_chat_server, so these
tests run against a throwaway database and never touch the live one.
"""
import pathlib
import sqlite3
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import order_link_lib


def fresh_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    order_link_lib.ensure_schema(conn)
    return conn


def make_link(conn, **overrides):
    fields = {"product": "SEITONA | Ice Blue", "price_inr": 12800,
              "quantity": 1, "source": "WhatsApp", "created_by": "test"}
    fields.update(overrides)
    return order_link_lib.create_link(conn, **fields)


class LinkLifecycleTests(unittest.TestCase):
    def test_created_link_is_open_and_claimable_exactly_once(self):
        conn = fresh_conn()
        link = make_link(conn)
        self.assertIsNotNone(order_link_lib.open_link(conn, link["token"]))
        self.assertTrue(order_link_lib.claim(conn, link["token"]))
        # The second claim is the double tap; it must lose.
        self.assertFalse(order_link_lib.claim(conn, link["token"]))
        self.assertIsNone(order_link_lib.open_link(conn, link["token"]))

    def test_unknown_and_oversized_tokens_read_as_closed(self):
        conn = fresh_conn()
        self.assertIsNone(order_link_lib.open_link(conn, "nope"))
        self.assertIsNone(order_link_lib.open_link(conn, "x" * 65))
        self.assertIsNone(order_link_lib.open_link(conn, ""))

    def test_expired_link_reads_as_closed(self):
        conn = fresh_conn()
        link = make_link(conn)
        conn.execute("UPDATE order_links SET expires_at='2020-01-01 00:00:00' "
                     "WHERE token=?", (link["token"],))
        self.assertIsNone(order_link_lib.open_link(conn, link["token"]))

    def test_unrecognised_source_falls_back_to_whatsapp(self):
        conn = fresh_conn()
        self.assertEqual(make_link(conn, source="mystery")["source"],
                         "WhatsApp")
        self.assertEqual(make_link(conn, source="Instagram")["source"],
                         "Instagram")

    def test_bad_product_price_and_quantity_are_refused(self):
        conn = fresh_conn()
        for overrides in ({"product": "  "}, {"price_inr": "abc"},
                          {"price_inr": 0}, {"price_inr": -5},
                          {"quantity": 0}, {"quantity": 999}):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    make_link(conn, **overrides)


class SubmissionValidationTests(unittest.TestCase):
    GOOD = {"name": "Kalp Shah", "phone": "+91 90283 00489",
            "address": "12 MG Road, Bengaluru", "pincode": "560001",
            "city": "", "email": ""}

    def test_a_real_submission_passes_and_is_trimmed(self):
        clean = order_link_lib.validate_submission(
            dict(self.GOOD, name="  Kalp Shah  "))
        self.assertEqual(clean["name"], "Kalp Shah")

    def test_each_broken_field_gets_a_readable_refusal(self):
        cases = [({"name": ""}, "name"),
                 ({"phone": "12345"}, "phone"),
                 ({"address": " "}, "address"),
                 ({"pincode": "56000"}, "PIN"),
                 ({"pincode": "056001"}, "PIN"),
                 ({"email": "not-an-email"}, "email")]
        for overrides, expected_word in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError) as caught:
                    order_link_lib.validate_submission(
                        dict(self.GOOD, **overrides))
                self.assertIn(expected_word, str(caught.exception))


class PageRenderingTests(unittest.TestCase):
    def link(self):
        return {"token": "tok123", "product": "SEITONA | Ice Blue",
                "price_inr": 12800.0, "quantity": 2, "source": "WhatsApp"}

    def test_form_page_shows_the_agreed_deal_and_totals_it(self):
        page = order_link_lib.form_page(self.link())
        self.assertIn("SEITONA | Ice Blue", page)
        self.assertIn("Rs 25,600", page)          # 2 x 12,800
        self.assertIn("/o/tok123/submit", page)
        self.assertIn("noindex", page)

    def test_typed_values_survive_a_validation_bounce_escaped(self):
        values = {"name": "<script>alert(1)</script>",
                  "address": "12 & Sons\nLane"}
        page = order_link_lib.form_page(self.link(), values=values,
                                        error="Please check the PIN code.")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("Please check the PIN code.", page)

    def test_product_html_is_escaped(self):
        link = dict(self.link(), product='<img src=x onerror=alert(1)>')
        page = order_link_lib.form_page(link)
        self.assertNotIn("<img src=x", page)

    def test_success_and_closed_pages_read_right(self):
        page = order_link_lib.success_page(97, "Kalp Shah")
        self.assertIn("#97", page)
        self.assertIn("Kalp", page)
        self.assertIn("no longer active", order_link_lib.closed_page())


if __name__ == "__main__":
    unittest.main()
