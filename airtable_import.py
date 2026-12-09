#!/usr/bin/env python3
"""One-off import of the Airtable order list into Labs OS (2026-12-09).

Before Labs OS, orders were kept in the Airtable base "Timelabs.co", table
"Order list" (Mar-May 2026, plus a few from late 2025). The owner asked for
them to live in Labs OS so every order is in one place and the Orders and
Operations Master sheets carry them; Airtable is then no longer needed for
orders. His choices (2026-12-09):

  * every imported order is Delivered, except Disputed ones, which come in
    as Cancelled (kept for the record, not counted as sales);
  * advance and balance become customer payments; "Schezan personal" and
    "Cash: SM" go to SM, "Mohammad personal" and "Cash: MK" to MK, "Company
    current account" to TL, and a payment with no account written goes to TL
    and is flagged "not sure" (shown in the Operations Master);
  * the orders count as tracked, so their collected and due show in the
    Operations Master (the insert trigger enrols them as for any new order).

Never sent to a supplier (supplier_visible=0), never a stock build. Each row
is recorded in `airtable_imports` with who made the watch, so the P&L can
tell an order Nancy made (her bills are its cost) from one that still needs
the build average, and so running this twice imports nothing twice.

Input is the JSON the Airtable connector returns for the table (all fields):
    python3 airtable_import.py /path/to/records.json            # dry run
    python3 airtable_import.py /path/to/records.json --apply    # write
Photos are downloaded from the (short-lived) Airtable attachment URLs into
data/order-photos/<order id>/, so run --apply soon after exporting.
"""
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import urllib.request

sys.path.insert(0, "/root/ops-dashboard")
import order_numbers  # noqa: E402

# Overridable so the import can be rehearsed on a copy first.
DB = os.environ.get("IMPORT_DB", "/root/ops-dashboard/data/hermes.db")
ORDER_PHOTOS = os.environ.get("IMPORT_PHOTOS", "/root/ops-dashboard/data/order-photos")
ACTOR = "airtable-import"

# Airtable field ids (table tbls82gjxuW8n0Fcn)
NAME, ORDER_NO, INSTAGRAM, PHONE = ("fldZKukilnbVST72i", "fldySvbQ4LMPTfTW2",
                                    "fldFhXo3IQpgj3vQk", "fldHsf2NA85prgvoV")
SOURCE, STATUS, SETTLED, VENDOR = ("fldsFOPUfdNlydRJr", "fldgYJM0PCFZYmyKk",
                                   "fldGWrd2KdRzpjkHe", "fldvdBmdzoWCpC09H")
DETAILS, ATTACHMENTS, PRICE = "fld7tWXbDcrX2q5gN", "fldNeTgoiyXrUovSF", "fldCYJHNmPvW5dwch"
ADVANCE, BALANCE = "fldtGxNBStu1jf4WZ", "fldEnVzm3gEy9V8mf"
ADVANCE_TO, BALANCE_TO = "flddw4lAwK1UHzqN4", "fldVZMagi9m3lnh3H"
ORDER_DATE, ADDRESS, ARCHIVE = "fldu5CUsb0WVJYESP", "fldMOLLbLEIM6L4jZ", "fld0ejySe5eF3q0NW"

ACCOUNTS = {"schezan personal": "SM", "cash: sm": "SM",
            "mohammad personal": "MK", "cash: mk": "MK",
            "company current account": "TL"}
SOURCES = {"cc": "CC", "direct": "Direct", "off-kicks": "Off-Kicks"}
PHOTO_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}

SCHEMA = """CREATE TABLE IF NOT EXISTS airtable_imports (
    airtable_id TEXT PRIMARY KEY,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    airtable_order_no TEXT,
    maker TEXT,
    account_unsure TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now')))"""


def _name(value):
    return (value.get("name") if isinstance(value, dict) else value) or ""


def _clean(text):
    # Pasted phone numbers carry invisible left-to-right marks.
    return re.sub(r"[‪-‮‎‏]", "", str(text or "")).strip()


def _details_text(markdown):
    text = re.sub(r"[*_`#>]+", "", str(markdown or ""))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


TAGS = re.compile(r"^\s*(?:(?:COD|P-?P|PP)\s*\|?\s*(?:PAYMENT AFTER DELIVERY)?\s*[|,]?|"
                  r"CC-POST PAID:|\d+\\?\.\s|Watch \d+:)\s*", re.I)
MEMO = re.compile(r"delivery time|order value|^ship to|^usa order|^sourcex|^sx\d+$|^\d+ watches$", re.I)


def _title(details):
    for line in details.splitlines():
        line = TAGS.sub("", TAGS.sub("", line)).strip(" |,-")
        if line and not MEMO.search(line):
            return line[:140]
    return "Watch (Airtable order)"


def plan(records):
    rows = []
    for r in records:
        f = r["cellValuesByFieldId"]
        details = _details_text(f.get(DETAILS))
        status_in = _name(f.get(STATUS)).strip()
        disputed = status_in.lower() == "disputed"
        date = f.get(ORDER_DATE)
        when = f"{date} 12:00:00" if date else r["createdTime"][:19].replace("T", " ")
        address = _clean(f.get(ADDRESS))
        pins = re.findall(r"(?<!\d)\d{6}(?!\d)", address)
        src = _name((f.get(SOURCE) or [""])[0]).strip()
        maker = _name(f.get(VENDOR)).strip()
        receipts, unsure = [], []
        for kind, amount_f, account_f in (("advance", ADVANCE, ADVANCE_TO),
                                          ("balance", BALANCE, BALANCE_TO)):
            amount = f.get(amount_f)
            if not isinstance(amount, (int, float)) or amount <= 0:
                continue
            account = ACCOUNTS.get(_name(f.get(account_f)).strip().lower())
            if not account:
                account = "TL"
                unsure.append(kind)
            receipts.append((kind, int(round(amount * 100)), account))
        product = _title(details)
        # orders.notes reaches the shared Orders sheet and non-admin roles, so
        # money facts (settled, which account) stay out of it; the account
        # flag lives in airtable_imports.account_unsure for the admin sheet.
        note_bits = [f"Imported from Airtable on 2026-12-09 (record {r['id']}"
                     + (f", Airtable order {f.get(ORDER_NO)}" if f.get(ORDER_NO) else "") + ")."]
        if maker:
            note_bits.append(f"Made by: {maker}.")
        if status_in:
            note_bits.append(f"Airtable status: {status_in}"
                             + (" (archived)" if f.get(ARCHIVE) else "") + ".")
        if not date:
            note_bits.append("No order date in Airtable; logged on the day it was entered.")
        if _clean(f.get(INSTAGRAM)):
            note_bits.append(f"Instagram: {_clean(f.get(INSTAGRAM))}")
        if details:
            note_bits.append("Order details: " + details.replace("\n", " · "))
        photos = [a for a in (f.get(ATTACHMENTS) or []) if a.get("type") in PHOTO_TYPES]
        rows.append({
            "airtable_id": r["id"], "airtable_order_no": f.get(ORDER_NO),
            "received_at": when, "customer_name": _clean(f.get(NAME)) or None,
            "customer_phone": _clean(f.get(PHONE)) or None, "address": address or None,
            "pincode": pins[-1] if pins else None,
            "source": SOURCES.get(src.lower(), src),
            "product": product, "price_inr": f.get(PRICE) if isinstance(f.get(PRICE), (int, float)) else None,
            "notes": " ".join(note_bits), "status": "cancelled" if disputed else "delivered",
            "maker": maker, "receipts": receipts, "unsure": ",".join(unsure),
            "photos": photos, "skipped_files": len(f.get(ATTACHMENTS) or []) - len(photos)})
    # Order numbers are handed out in this order, so they run by date.
    rows.sort(key=lambda row: (row["received_at"], row["airtable_id"]))
    return rows


def _download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "labs-os-import"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "xb") as out:
        out.write(resp.read())


def apply(rows):
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute(SCHEMA)
    conn.commit()
    done = {r[0] for r in conn.execute("SELECT airtable_id FROM airtable_imports")}
    todo = [row for row in rows if row["airtable_id"] not in done]
    print(f"{len(done)} already imported, {len(todo)} to import")
    # Photos first, into a staging folder, so the database transaction never
    # waits on the network and a failed download leaves nothing half-made.
    staging = tempfile.mkdtemp(prefix="airtable-photos-", dir=os.path.dirname(ORDER_PHOTOS))
    created = []
    try:
        for i, row in enumerate(todo):
            row["staged"] = []
            if "--no-photos" in sys.argv:
                continue
            for n, att in enumerate(row["photos"], 1):
                path = os.path.join(staging, f"{i}-{n}{PHOTO_TYPES[att['type']]}")
                _download(att["url"], path)
                row["staged"].append(path)
            print(f"photos {i + 1}/{len(todo)}", end="\r", flush=True)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    try:
        conn.execute("BEGIN IMMEDIATE")
        for row in todo:
            order_no = order_numbers.next_number(conn)
            cur = conn.execute(
                "INSERT INTO orders (received_at, customer_name, customer_phone, address, pincode, "
                "source, product, price_inr, quantity, notes, status, has_image, is_stock, "
                "order_no, supplier_visible) VALUES (?,?,?,?,?,?,?,?,1,?,?,?,0,?,0)",
                (row["received_at"], row["customer_name"], row["customer_phone"], row["address"],
                 row["pincode"], row["source"], row["product"], row["price_inr"], row["notes"],
                 row["status"], 1 if row["staged"] else 0, order_no))
            oid = cur.lastrowid
            conn.execute("INSERT INTO order_items (order_id, product, quantity, price_inr, line_total) "
                         "VALUES (?,?,1,?,?)", (oid, row["product"], row["price_inr"], row["price_inr"] or 0))
            for kind, paise, account in row["receipts"]:
                conn.execute("INSERT INTO order_customer_receipts (order_id, kind, amount_paise, "
                             "account_code, created_by, updated_by) VALUES (?,?,?,?,?,?)",
                             (oid, kind, paise, account, ACTOR, ACTOR))
            conn.execute("INSERT INTO order_events (order_id, actor, kind, detail) VALUES (?,?,?,?)",
                         (oid, ACTOR, "created",
                          f"imported from Airtable ({row['airtable_id']}) as {row['status']}"))
            conn.execute("INSERT INTO airtable_imports (airtable_id, order_id, airtable_order_no, "
                         "maker, account_unsure) VALUES (?,?,?,?,?)",
                         (row["airtable_id"], oid, row["airtable_order_no"], row["maker"] or None,
                          row["unsure"] or None))
            created.append((oid, order_no, row))
        conn.commit()
    except Exception:
        conn.rollback()
        shutil.rmtree(staging, ignore_errors=True)
        raise
    # The orders are committed; move each order's photos into its own folder.
    for oid, _no, row in created:
        if not row["staged"]:
            continue
        dest = os.path.join(ORDER_PHOTOS, str(oid))
        os.makedirs(dest, exist_ok=True)
        names = []
        for n, path in enumerate(row["staged"], 1):
            name = f"{n}{os.path.splitext(path)[1]}"
            os.replace(path, os.path.join(dest, name))
            names.append(name)
        conn.execute("UPDATE orders SET local_photos=? WHERE id=?", (json.dumps(names), oid))
    conn.commit()
    os.rmdir(staging)
    # Customer roll-ups recompute from the orders, one customer at a time.
    import customers as customers_mod
    for oid, _no, row in created:
        if row["customer_name"] or row["customer_phone"]:
            customers_mod.upsert_from_order(conn, {
                "customer_name": row["customer_name"], "customer_phone": row["customer_phone"],
                "address": row["address"], "pincode": row["pincode"], "source": row["source"]})
    conn.close()
    nos = [no for _oid, no, _row in created]
    print(f"imported {len(created)} orders as #{min(nos)}-#{max(nos)}" if nos else "nothing new")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    records = json.load(open(sys.argv[1]))["records"]
    rows = plan(records)
    by_status = {}
    for row in rows:
        by_status[row["status"]] = by_status.get(row["status"], 0) + 1
    print(f"{len(rows)} Airtable orders: {by_status}")
    print(f"payments: {sum(len(r['receipts']) for r in rows)} "
          f"(Rs {sum(p for r in rows for _k, p, _a in r['receipts']) / 100:,.0f}), "
          f"{sum(1 for r in rows if r['unsure'])} orders with an account not recorded")
    print(f"photos: {sum(len(r['photos']) for r in rows)} to download, "
          f"{sum(r['skipped_files'] for r in rows)} non-photo files left in Airtable")
    print(f"no price: {sum(1 for r in rows if r['price_inr'] is None)}, "
          f"no name or phone: {sum(1 for r in rows if not (r['customer_name'] or r['customer_phone']))}")
    if "--apply" in sys.argv:
        apply(rows)
    else:
        print("dry run: nothing written (add --apply to import)")


if __name__ == "__main__":
    main()
