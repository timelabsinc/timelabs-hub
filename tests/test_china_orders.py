"""China supplier orders: the rules that keep a wrong build from shipping
and keep customer details off the supplier's link."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

import china_autofill
import china_lib

JPG = b"\xff\xd8\xff\xe0" + b"0" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64

FULL = {"kind": "Watch parts", "family": "NH35", "size": "39mm", "caseC": "Silver",
        "caseFinish": "Plain", "strap": "Jubilee bracelet", "strapColour": "Silver",
        "dial": "Included", "dialColour": "White", "logo": "SEIKO",
        "hands": "Included", "handsColour": "Silver", "movement": "Not included"}


class ChinaCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._roots = (china_lib.ORDER_PHOTOS, china_lib.PHOTO_ROOT)
        china_lib.ORDER_PHOTOS = os.path.join(self.tmp, "order-photos")
        china_lib.PHOTO_ROOT = os.path.join(china_lib.ORDER_PHOTOS, "china")
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE orders (id INTEGER PRIMARY KEY, order_no INTEGER, product TEXT, "
            "quantity INTEGER, status TEXT, supplier_visible INTEGER, local_hidden INTEGER, "
            "local_photos TEXT, notes TEXT, customer_name TEXT, customer_phone TEXT, "
            "address TEXT, price_inr REAL, case_colour TEXT, dial_colour TEXT, "
            "movement TEXT, watch_size TEXT, received_at TEXT)")
        china_lib.ensure_schema(self.conn)
        self.supplier = china_lib.default_supplier(self.conn)

    def tearDown(self):
        self.conn.close()
        china_lib.ORDER_PHOTOS, china_lib.PHOTO_ROOT = self._roots
        shutil.rmtree(self.tmp, ignore_errors=True)

    def our_order(self, oid=7, **over):
        row = {"id": oid, "order_no": 190 + oid, "product": "SEIJUST (Sachi Anand) advance 4K",
               "quantity": 1, "status": "pending", "supplier_visible": 0, "local_hidden": 0,
               "local_photos": json.dumps(["1.jpg"]), "notes": "call 9820012345 before 6",
               "customer_name": "Sachi Anand", "customer_phone": "9820012345",
               "address": "14 Carter Road, Mumbai", "price_inr": 21000,
               "watch_size": "39 mm", "movement": "NH-35", "case_colour": "silver",
               "dial_colour": "white"}
        row.update(over)
        cols = ",".join(row)
        self.conn.execute(f"INSERT INTO orders ({cols}) VALUES ({','.join('?' * len(row))})",
                          list(row.values()))
        self.conn.commit()
        folder = os.path.join(china_lib.ORDER_PHOTOS, str(oid))
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "1.jpg"), "wb") as f:
            f.write(JPG)
        return oid

    def ready_order(self):
        """A China order with one complete line taken from our order 7."""
        cid = china_lib.create_order(self.conn, self.supplier["id"], "staff")
        line = china_lib.add_order_line(self.conn, cid, self.our_order())
        china_lib.update_line(self.conn, line, FULL)
        return cid, line

    def send(self, cid):
        out = china_lib.send(self.conn, cid, "staff")
        self.conn.commit()
        return out

    def order(self, cid):
        return dict(self.conn.execute("SELECT * FROM china_orders WHERE id=?",
                                      (cid,)).fetchone())


class SpecRuleTests(ChinaCase):
    def test_a_line_with_a_gap_cannot_be_sent(self):
        cid, line = self.ready_order()
        china_lib.update_line(self.conn, line, {"dialColour": ""})
        with self.assertRaises(china_lib.ChinaError) as refused:
            china_lib.send(self.conn, cid, "staff")
        self.assertIn("Line 1", str(refused.exception))
        self.assertEqual(self.order(cid)["version"], 0)

    def test_a_line_with_no_photo_cannot_be_sent(self):
        cid = china_lib.create_order(self.conn, self.supplier["id"], "staff")
        line = china_lib.add_stock_line(self.conn, cid, "Stardust stock")
        china_lib.update_line(self.conn, line, FULL, qty=5)
        with self.assertRaises(china_lib.ChinaError):
            china_lib.send(self.conn, cid, "staff")
        china_lib.add_line_photo(self.conn, line, PNG)
        self.assertEqual(self.send(cid)["version"], 1)

    def test_complete_watch_always_includes_dial_hands_movement(self):
        spec = china_lib.clean_spec({"kind": "Complete watch", "movement": "Not included",
                                     "dial": "Not included"})
        self.assertEqual((spec["dial"], spec["hands"], spec["movement"]),
                         ("Included",) * 3)

    def test_fixed_choices_reject_anything_else(self):
        with self.assertRaises(china_lib.ChinaError):
            china_lib.clean_spec({"movement": "Maybe"})
        self.assertEqual(china_lib.clean_spec({"size": "34mm"})["size"], "34mm")

    def test_left_out_parts_are_flagged_not_dropped(self):
        rows = {r[0]: r for r in china_lib.detail_rows(FULL)}
        self.assertEqual(rows["Movement"][1:], ["NOT INCLUDED", "not"])
        self.assertEqual(rows["Strap"][1], "Silver jubilee bracelet")
        self.assertEqual(rows["Dial"][1], "White, SEIKO logo")

    def test_single_part_needs_only_its_own_fields(self):
        spec = {"kind": "Single part", "family": "8285", "part": "Hands",
                "partDetail": "Rose gold"}
        self.assertEqual(china_lib.missing(spec), [])
        self.assertEqual(china_lib.type_name(spec), "8285 hands")
        self.assertEqual(china_lib.size_text(spec), "for 8285")

    def test_a_new_line_starts_from_the_order_form_and_the_usual_buy(self):
        cid, line = self.ready_order()
        fresh = china_lib._line(self.conn, china_lib.add_order_line(
            self.conn, cid, self.our_order(8)))
        self.assertEqual(fresh["spec"], {
            "size": "39mm", "family": "NH35", "caseC": "Silver", "dialColour": "White",
            "kind": "Watch parts", "dial": "Included", "hands": "Included",
            "movement": "Not included"})
        self.assertEqual(fresh["auto"]["src"]["size"], "order")
        self.assertEqual(fresh["auto"]["src"]["movement"], "default")


class RoutingTests(ChinaCase):
    def test_an_order_with_hannan_cannot_go_to_china(self):
        cid = china_lib.create_order(self.conn, self.supplier["id"], "staff")
        with self.assertRaises(china_lib.ChinaError) as refused:
            china_lib.add_order_line(self.conn, cid, self.our_order(supplier_visible=1))
        self.assertIn("Hannan", str(refused.exception))

    def test_an_order_goes_on_one_china_order_only(self):
        cid, _ = self.ready_order()
        other = china_lib.create_order(self.conn, self.supplier["id"], "staff")
        with self.assertRaises(china_lib.ChinaError):
            china_lib.add_order_line(self.conn, other, 7)
        self.assertEqual(china_lib.is_routed(self.conn, 7)["code"], china_lib.code(cid))

    def test_cancelling_frees_the_order(self):
        cid, _ = self.ready_order()
        self.send(cid)
        china_lib.set_status(self.conn, cid, "cancelled")
        self.conn.commit()
        self.assertIsNone(china_lib.is_routed(self.conn, 7))

    def test_send_reports_linked_and_unlinked_orders(self):
        cid, line = self.ready_order()
        self.assertEqual(self.send(cid)["linked"], [7])
        second = china_lib.add_order_line(self.conn, cid, self.our_order(9))
        china_lib.update_line(self.conn, second, FULL)
        china_lib.remove_line(self.conn, line)
        out = self.send(cid)
        self.assertEqual((out["linked"], out["unlinked"]), ([9], [7]))


class VersionTests(ChinaCase):
    def test_she_keeps_the_sent_copy_until_we_send_again(self):
        cid, line = self.ready_order()
        self.send(cid)
        china_lib.update_line(self.conn, line, {"strap": "Oyster bracelet"})
        shown = china_lib.sheet(self.order(cid), "her")["lines"][0]
        self.assertIn("jubilee", json.dumps(shown["rows"]))
        self.assertEqual(china_lib.staff_order(self.conn, cid)["pending"],
                         ["Line 1: Strap: Jubilee bracelet → Oyster bracelet"])

    def test_a_resend_marks_exactly_what_changed(self):
        cid, line = self.ready_order()
        self.send(cid)
        china_lib.update_line(self.conn, line, {"strap": "Oyster bracelet"}, qty=3)
        out = self.send(cid)
        self.assertEqual(out["version"], 2)
        shown = china_lib.sheet(self.order(cid), "her")["lines"][0]
        self.assertEqual(shown["change"], {"v": 2, "d": [
            "Strap: Jubilee bracelet → Oyster bracelet", "Quantity: 1 → 3"]})

    def test_resend_with_no_change_is_refused(self):
        cid, _ = self.ready_order()
        self.send(cid)
        with self.assertRaises(china_lib.ChinaError):
            china_lib.send(self.conn, cid, "staff")
        self.assertEqual(self.order(cid)["version"], 1)

    def test_lines_lock_once_shipped(self):
        cid, line = self.ready_order()
        self.send(cid)
        china_lib.set_status(self.conn, cid, "shipped")
        self.conn.commit()
        with self.assertRaises(china_lib.ChinaError):
            china_lib.update_line(self.conn, line, {"strap": "Oyster bracelet"})

    def test_only_a_never_sent_order_can_be_deleted(self):
        cid, _ = self.ready_order()
        self.send(cid)
        with self.assertRaises(china_lib.ChinaError):
            china_lib.delete_draft(self.conn, cid)


class PrivacyTests(ChinaCase):
    """Customer names sit inside orders.product on real rows, so the title is
    as private as the phone number."""

    def test_nothing_about_the_customer_reaches_her_link(self):
        cid, line = self.ready_order()
        self.send(cid)
        payload = json.dumps(china_lib.public_orders(self.conn, self.supplier["id"]))
        frozen = self.order(cid)["sent_json"]
        for secret in ("Sachi", "Anand", "9820012345", "Carter", "21000", "advance",
                       "call "):
            self.assertNotIn(secret, payload)
            self.assertNotIn(secret, frozen)
        self.assertIn("Order #197", payload)

    def test_public_line_carries_only_the_allowlist(self):
        cid, _ = self.ready_order()
        self.send(cid)
        line = china_lib.public_orders(self.conn, self.supplier["id"])[0]["lines"][0]
        self.assertEqual(set(line), {
            "id", "no", "ref", "type", "size", "rows", "note", "qty", "photos",
            "change", "added", "her_qty", "her_note", "her_photos", "price", "total"})

    def test_drafts_and_other_suppliers_are_invisible(self):
        cid, _ = self.ready_order()
        self.assertEqual(china_lib.public_orders(self.conn, self.supplier["id"]), [])
        self.assertIsNone(china_lib.owned_order(self.conn, self.supplier["id"],
                                                china_lib.code(cid)))
        self.send(cid)
        self.assertIsNone(china_lib.owned_order(self.conn, self.supplier["id"] + 1,
                                                china_lib.code(cid)))
        self.assertIsNotNone(china_lib.owned_order(self.conn, self.supplier["id"],
                                                   china_lib.code(cid)))

    def test_a_reset_link_stops_the_old_one(self):
        old = self.supplier["token"]
        new = china_lib.reset_token(self.conn, self.supplier["id"])
        self.assertIsNone(china_lib.supplier_by_token(self.conn, old))
        self.assertEqual(china_lib.supplier_by_token(self.conn, new)["id"],
                         self.supplier["id"])
        self.assertIsNone(china_lib.supplier_by_token(self.conn, "../../etc/passwd"))

    def test_non_admin_staff_do_not_see_her_prices(self):
        cid, line = self.ready_order()
        self.send(cid)
        china_lib.save_her(self.conn, cid, {"lines": {str(line): {"price": "46.5"}}})
        seen = china_lib.staff_order(self.conn, cid, admin=False)["her"]
        self.assertEqual((seen["lines"][0]["price"], seen["cost"]), ("", ""))
        seen = china_lib.staff_order(self.conn, cid, admin=True)["her"]
        self.assertEqual((seen["lines"][0]["price"], seen["cost"]), ("46.50", "46.50"))


class HerEditTests(ChinaCase):
    def test_her_typing_is_reduced_to_safe_values(self):
        cid, line = self.ready_order()
        self.send(cid)
        doc = china_lib.save_her(self.conn, cid, {
            "lines": {str(line): {"price": "46.555", "qty": "4", "note": " out\nof  stock ",
                                  "photos": ["../../../etc/passwd", "L1-abcdef12.jpg"]},
                      "999": {"price": "1"}},
            "rows": [{"type": "=HYPERLINK(1)", "details": "x" * 500, "price": "-3"}] * 40,
            "photos": ["H0-zzzzzzzz.jpg"]})
        mine = doc["lines"][str(line)]
        self.assertEqual((mine["price"], mine["qty"], mine["note"], mine["photos"]),
                         ("46.56", 4, "out of stock", []))
        self.assertNotIn("999", doc["lines"])
        self.assertEqual(len(doc["rows"]), china_lib.MAX_HER_ROWS)
        self.assertEqual((doc["rows"][0]["price"], len(doc["rows"][0]["details"])), ("", 200))
        self.assertEqual(doc["photos"], [])

    def test_her_quantity_never_overwrites_ours(self):
        cid, line = self.ready_order()
        self.send(cid)
        china_lib.save_her(self.conn, cid, {"lines": {str(line): {"qty": 0, "price": "10"}}})
        shown = china_lib.sheet(self.order(cid), "her")
        self.assertEqual((shown["lines"][0]["qty"], shown["lines"][0]["her_qty"]), (1, 0))
        self.assertEqual(china_lib._line(self.conn, line)["qty"], 1)
        self.assertEqual(china_lib.her_changes(self.order(cid)),
                         ["Line 1: quantity 1 → 0"])

    def test_totals_use_her_quantity_and_her_rows(self):
        cid, line = self.ready_order()
        self.send(cid)
        china_lib.save_her(self.conn, cid, {
            "lines": {str(line): {"price": "140", "qty": 4}},
            "rows": [{"type": "Shipping", "details": "DHL", "price": "35"}]})
        shown = china_lib.sheet(self.order(cid), "her")
        self.assertEqual((shown["cost"], shown["her_pieces"], shown["pieces"]),
                         ("595.00", 4, 1))

    def test_her_photos_are_hers_to_remove_and_ours_are_not(self):
        cid, line = self.ready_order()
        self.send(cid)
        china_lib.add_her_photo(self.conn, cid, line, JPG)
        order = self.order(cid)
        mine = china_lib.her_doc(order)["lines"][str(line)]["photos"][0]
        ours = china_lib._line(self.conn, line)["photos"][0]
        self.assertEqual(china_lib.public_photo_names(order), {mine, ours})
        with self.assertRaises(china_lib.ChinaError):
            china_lib.remove_her_photo(self.conn, cid, ours)
        china_lib.remove_her_photo(self.conn, cid, mine)
        self.assertFalse(os.path.exists(china_lib.photo_path(cid, mine)))
        self.assertTrue(os.path.exists(china_lib.photo_path(cid, ours)))

    def test_uploads_must_be_real_images(self):
        cid, line = self.ready_order()
        self.send(cid)
        with self.assertRaises(china_lib.ChinaError):
            china_lib.add_her_photo(self.conn, cid, line, b"<svg onload=alert(1)>")
        self.assertIsNone(china_lib.photo_path(cid, "../../hermes.db"))

    def test_she_cannot_edit_a_draft_or_a_received_order(self):
        cid, line = self.ready_order()
        with self.assertRaises(china_lib.ChinaError):
            china_lib.save_her(self.conn, cid, {})
        self.send(cid)
        china_lib.set_status(self.conn, cid, "received")
        self.conn.commit()
        with self.assertRaises(china_lib.ChinaError):
            china_lib.save_her(self.conn, cid, {})

    def test_her_shipped_mark_leaves_our_stage_alone(self):
        cid, _ = self.ready_order()
        self.send(cid)
        china_lib.her_shipped(self.conn, cid, " DHL 4455 ")
        order = self.order(cid)
        self.assertEqual((order["status"], order["tracking"]), ("sent", "DHL 4455"))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM orders WHERE id=7").fetchone()[0], "pending")


LISTING = {
    "title": "SEIJUST | Galaxy Burst Dial (Stardust)",
    "tags": ["colour-black", "line-seijust", "strap-jubilee", "strap-steel", "style-galaxy"],
    "descriptionHtml": (
        "<p>Bring the cosmos to your wrist.</p><ul>"
        "<li><b>Dial:</b> Galaxy Burst (Stardust) — deep blue &amp; purple</li>"
        "<li><b>Case &amp; bracelet:</b> 904L stainless steel</li>"
        "<li><b>Movement:</b> Seiko NH35 automatic</li>"
        "<li><b>Case diameter:</b> 36mm / 39mm (select your size)</li>"
        "<li><b>Thickness:</b> 12.9mm</li></ul>")}
OLD_LISTING = {
    "title": "GMTIKO | Bruce Wayne", "tags": ["colour-black", "strap-steel"],
    "descriptionHtml": (
        "<p>featuring the Seiko NH34 automatic movement. A 40 mm watch with the next "
        "features: Diameter: 40mm (excluding the crown) Movement: Seiko NH34 automatic "
        "movement Thickness: 12mm Case: 904L stainless steel Bezel: Ceramic</p>")}
CHOICE = [{"name": "Size (mm)", "value": "36"}, {"name": "Belt/Strap", "value": "Oyster"},
          {"name": "Logo", "value": "TLCO Logo"}]


class AutofillTests(ChinaCase):
    def test_listing_is_read_in_both_description_styles(self):
        new = china_autofill.from_listing(LISTING)
        self.assertEqual(new, {"family": "NH35", "strap": "Jubilee bracelet",
                               "dialColour": "Galaxy Burst (Stardust), deep blue & purple"})
        old = china_autofill.from_listing(OLD_LISTING)
        self.assertEqual(old, {"family": "NH34 GMT", "size": "40mm", "dialColour": "Black"})
        self.assertTrue(china_autofill.steel_listing(OLD_LISTING))

    def test_two_sizes_on_a_listing_are_not_guessed_between(self):
        self.assertNotIn("size", china_autofill.from_listing(LISTING))

    def test_the_customers_choice_is_read_exactly(self):
        self.assertEqual(china_autofill.from_choice(CHOICE), {
            "size": "36mm", "strap": "Oyster bracelet", "logo": "TL.CO"})
        self.assertEqual(china_autofill.from_choice(
            [{"name": "Color", "value": "Two Tone Rose Gold"},
             {"name": "Title", "value": "Default Title"}]),
            {"caseC": "Two-tone rose gold"})

    def test_sources_fill_in_order_of_trust_and_say_who_filled(self):
        spec, src, _ = china_autofill.first_fill(
            self.conn, LISTING["title"], None, china_autofill.FIRST_DEFAULTS)
        spec, src = china_autofill.second_fill(
            spec, src, LISTING, CHOICE,
            {"strap": "Jubilee bracelet", "caseC": "Gold", "handsColour": "Silver",
             "logo": "SEIKO", "strapColour": "Silver"})
        self.assertEqual(china_lib.missing(spec), [])
        self.assertEqual((spec["strap"], src["strap"]), ("Oyster bracelet", "choice"))
        self.assertEqual((spec["logo"], src["logo"]), ("TL.CO", "choice"))
        self.assertEqual((spec["size"], src["size"]), ("36mm", "choice"))
        self.assertEqual((spec["family"], src["family"]), ("NH35", "listing"))
        self.assertEqual((spec["caseC"], src["caseC"]), ("Gold", "photo"))
        self.assertEqual((spec["caseFinish"], src["caseFinish"]), ("Plain", "assumed"))
        self.assertEqual(src["movement"], "default")

    def test_the_customers_choice_beats_an_automatic_guess_only(self):
        spec, src = china_autofill.second_fill(
            {"strap": "Jubilee bracelet", "logo": "SEIKO"}, {"strap": "title"},
            options=CHOICE, final=False)
        self.assertEqual(spec["strap"], "Oyster bracelet")      # a guess: replaced
        self.assertEqual(spec["logo"], "SEIKO")                 # a person's: kept
        self.assertNotIn("logo", src)

    def test_plain_steel_is_assumed_only_when_the_listing_says_so(self):
        spec, src = china_autofill.second_fill({}, {}, OLD_LISTING)
        self.assertEqual((spec["caseC"], src["caseC"]), ("Silver", "assumed"))
        gold = dict(OLD_LISTING, tags=["style-gold-tone"])
        self.assertNotIn("caseC", china_autofill.second_fill({}, {}, gold)[0])

    def test_vision_reply_is_parsed_strictly(self):
        reply = ('Here you go:\n{"case_colour": "silver", "case_finish": "Plain", '
                 '"strap_type": "Mesh bracelet", "strap_colour": "silver", '
                 '"dial_colour": "black with <b>gold</b> markers", "dial_logo": "Seiko", '
                 '"hands_colour": "", "extra": {"x": 1}}')
        self.assertEqual(china_autofill.parse_vision(reply), {
            "caseC": "Silver", "caseFinish": "Plain", "strap": "Mesh bracelet",
            "strapColour": "Silver", "logo": "SEIKO"})      # the marked-up colour is dropped
        self.assertEqual(china_autofill.parse_vision("I cannot see the image."), {})
        self.assertNotIn("logo", china_autofill.parse_vision('{"dial_logo": "No logo"}'))
        self.assertEqual(china_autofill.parse_vision('{"case_colour": ["x"]}'), {})

    def test_what_the_buyer_must_choose_is_never_guessed(self):
        """A WhatsApp order logged under the store's product name: the listing
        sells two sizes, three straps and two logos, and nobody chose. The
        default photo shows SEIKO on a jubilee, an earlier customer took
        TL.CO, and none of that is this buyer's answer."""
        product = dict(LISTING, options=[
            {"name": "Size (mm)", "values": ["36", "39"]},
            {"name": "Belt/Strap", "values": ["Jubilee", "Oyster", "Presidential"]},
            {"name": "Logo", "values": ["SEIKO Logo", "TLCO Logo"]}])
        photo = {"logo": "SEIKO", "strap": "Jubilee bracelet", "strapColour": "Silver",
                 "caseC": "Silver", "handsColour": "Silver"}
        spec, src = china_autofill.second_fill(
            {"logo": "TL.CO", "size": "36mm", "strap": "Jubilee bracelet"},
            {"logo": "history", "size": "history", "strap": "title"},
            product, [], photo)
        for key in ("size", "strap", "logo", "strapColour"):
            self.assertNotIn(key, spec)
        self.assertEqual(sorted(china_lib.missing(spec)),
                         sorted(["What we are buying", "Size", "Strap", "Strap colour",
                                 "Dial", "Hands", "Movement"]))
        self.assertIn("Logo on dial", china_lib.missing(dict(spec, dial="Included")))
        self.assertEqual((spec["caseC"], spec["family"]), ("Silver", "NH35"))
        # the same listing with the buyer's own choice is filled as before
        spec, src = china_autofill.second_fill({}, {}, product, CHOICE, photo)
        self.assertEqual((spec["size"], spec["strap"], spec["logo"]),
                         ("36mm", "Oyster bracelet", "TL.CO"))
        # and a size the order form already holds, or a person picked, stays
        spec, src = china_autofill.second_fill(
            {"size": "39mm", "logo": "SEIKO"}, {"size": "order"}, product, [], photo)
        self.assertEqual((spec["size"], spec["logo"]), ("39mm", "SEIKO"))

    def test_a_persons_pick_is_never_overwritten_by_the_background_fill(self):
        cid = china_lib.create_order(self.conn, self.supplier["id"], "staff")
        line = china_lib.add_order_line(self.conn, cid, self.our_order())
        china_lib.update_line(self.conn, line, {"strap": "Leather strap", "caseC": "Black"})
        china_lib.autofill_merge(
            self.conn, line, state="done",
            fill=lambda s, m: china_autofill.second_fill(
                s, m, LISTING, CHOICE, {"caseC": "Gold", "strapColour": "Brown"}))
        got = china_lib._line(self.conn, line)
        self.assertEqual((got["spec"]["strap"], got["spec"]["caseC"]),
                         ("Leather strap", "Black"))
        self.assertEqual(got["spec"]["strapColour"], "Brown")
        self.assertNotIn("strap", got["auto"]["src"])
        self.assertEqual(got["auto"]["src"]["strapColour"], "photo")

    def test_touching_or_confirming_a_detail_clears_its_mark(self):
        cid = china_lib.create_order(self.conn, self.supplier["id"], "staff")
        line = china_lib.add_order_line(self.conn, cid, self.our_order())
        view = china_lib.staff_order(self.conn, cid)["lines"][0]
        self.assertEqual(view["auto"]["movement"], "your default")
        self.assertEqual(view["unchecked"], 8)
        china_lib.update_line(self.conn, line, {"movement": "Not included"})
        china_lib.update_line(self.conn, line, confirm=["size"])
        view = china_lib.staff_order(self.conn, cid)["lines"][0]
        self.assertNotIn("movement", view["auto"])
        self.assertNotIn("size", view["auto"])
        china_lib.update_line(self.conn, line, confirm="all")
        self.assertEqual(china_lib.staff_order(self.conn, cid)["unchecked"], 0)

    def test_the_same_watch_reuses_the_last_sent_details(self):
        cid, line = self.ready_order()
        self.send(cid)
        other = china_lib.create_order(self.conn, self.supplier["id"], "staff")
        again = china_lib._line(self.conn, china_lib.add_order_line(
            self.conn, other, self.our_order(9, watch_size="", movement="",
                                             case_colour="", dial_colour="")))
        self.assertEqual(china_lib.missing(again["spec"], 1, 1), [])
        self.assertEqual(again["auto"]["src"]["strap"], "history")
        self.assertEqual(again["auto"]["same_as"], china_lib.code(cid))

    def test_marks_and_sources_never_reach_her(self):
        cid = china_lib.create_order(self.conn, self.supplier["id"], "staff")
        line = china_lib.add_order_line(self.conn, cid, self.our_order())
        china_lib.update_line(self.conn, line, FULL)
        china_lib.autofill_merge(self.conn, line, state="done", note="photo unreadable",
                                 fill=lambda s, m: (s, dict(m, logo="photo")))
        self.send(cid)
        blob = json.dumps(china_lib.public_orders(self.conn, self.supplier["id"])) \
            + self.order(cid)["sent_json"]
        for word in ("photo unreadable", "auto", "history", "assumed", "src"):
            self.assertNotIn(word, blob)

    def test_the_usual_buy_can_be_changed_or_emptied(self):
        sid = self.supplier["id"]
        self.assertEqual(china_lib.get_defaults(self.supplier)["movement"], "Not included")
        china_lib.set_defaults(self.conn, sid, {"movement": "Included"})
        row = dict(self.conn.execute("SELECT * FROM china_suppliers").fetchone())
        self.assertEqual(china_lib.get_defaults(row)["movement"], "Included")
        china_lib.set_defaults(self.conn, sid, {"movement": "", "kind": ""})
        row = dict(self.conn.execute("SELECT * FROM china_suppliers").fetchone())
        self.assertEqual(china_lib.get_defaults(row), {"dial": "Included", "hands": "Included"})
        with self.assertRaises(china_lib.ChinaError):
            china_lib.set_defaults(self.conn, sid, {"movement": "Sometimes"})

    def test_a_stalled_read_stops_showing_as_running(self):
        self.assertEqual(china_lib.auto_state({"state": "running",
                                               "at": "2020-01-01 00:00:00"}), "done")
        self.assertEqual(china_lib.auto_state({"state": "running",
                                               "at": china_lib._now()}), "running")


if __name__ == "__main__":
    unittest.main()
