#!/usr/bin/env python3
"""One-off move of Airtable's money tables into Labs OS (2026-12-10).

After the order list (airtable_import.py), the owner asked for the rest of
the Airtable base "Timelabs.co" to move too, so Airtable can be dropped:

  * Expenses (15 rows) and Transactions (16 rows) are mostly the same spend
    typed twice. Transactions has the real dates and TXN numbers; Expenses
    was dated the day it was typed in (2026-03-14).
  * Partner Balance (6 rows) is an empty dashboard: every figure is 0.

Every row of all three is kept verbatim in `airtable_ledger`, so nothing is
lost. Only these become P&L expenses (`expenses` table, actor
"airtable-import"), by the owner's answers on 2026-12-10:

  * ads and website spend, taken from Transactions (the Expenses copies of
    the same spend are not added again). Two TXN rows with no date are put
    on 2026-03-14, the day the sheet was set up; rows before March 2026 are
    kept but the P&L reports them instead of charging them, like the bills;
  * Mohammad's four "Personal Expense (USD)" rows, which he says were
    business software, under Software & subscriptions.

Not P&L expenses: the watch stock and movement purchases (he confirmed they
were paid to Nancy, whose bills the P&L already counts) and the partner
settlement. They stay in `airtable_ledger` as a record.

    python3 airtable_ledger_import.py            # dry run
    python3 airtable_ledger_import.py --apply    # write (safe to re-run)
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, "/root/ops-dashboard")
import pnl  # noqa: E402

DB = os.environ.get("IMPORT_DB", "/root/ops-dashboard/data/hermes.db")
ACTOR = "airtable-import"
SETUP_DAY = "2026-03-14"

# The rows themselves (amounts, which personal account paid) are private
# money data, so they live in a gitignored file next to the database, not
# in the repository. Each is the Airtable row as read on 2026-12-10, plus
# "pnl_category": the P&L category it counts under, or null for record-only.
ROWS_FILE = os.environ.get("IMPORT_ROWS", "/root/ops-dashboard/data/airtable_ledger_rows.json")
FIELDS = ("airtable_id", "table", "txn_id", "dated", "description", "category",
          "amount_inr", "amount_usd", "paid_from", "person", "pnl_category")


def _load_rows():
    with open(ROWS_FILE) as f:
        return [tuple(r[k] for k in FIELDS) for r in json.load(f)]


WHY = {
    "ads": "counted in the P&L as Ads & marketing",
    "software": "counted in the P&L as Software & subscriptions (owner: business software)",
}

SCHEMA = """CREATE TABLE IF NOT EXISTS airtable_ledger (
    airtable_id TEXT PRIMARY KEY,
    source_table TEXT NOT NULL,
    txn_id TEXT,
    dated TEXT,
    description TEXT,
    category TEXT,
    amount_inr REAL,
    amount_usd REAL,
    paid_from TEXT,
    person TEXT,
    in_pnl TEXT,
    expense_id INTEGER REFERENCES expenses(id),
    imported_at TEXT NOT NULL DEFAULT (datetime('now')))"""


def _why_not(row):
    table, desc = row[1], row[4]
    if table == "Partner Balance":
        return "kept as a record: the Airtable dashboard was empty"
    if desc.startswith("Watch "):
        return "kept as a record: paid to Nancy, whose bills the P&L already counts"
    if desc == "Settlement":
        return "kept as a record: a settlement between partners, not a cost"
    return "kept as a record: the same spend is counted from the Transactions row"


def main():
    ROWS = _load_rows()
    apply = "--apply" in sys.argv
    counted = [r for r in ROWS if r[10]]
    print(f"{len(ROWS)} Airtable rows; {len(counted)} become P&L expenses "
          f"(Rs {sum(r[6] for r in counted):,.2f})")
    for cat in ("ads", "software"):
        rows = [r for r in counted if r[10] == cat]
        print(f"  {cat}: {len(rows)} rows, Rs {sum(r[6] for r in rows):,.2f}")
    if not apply:
        print("dry run: nothing written (add --apply)")
        return
    conn = sqlite3.connect(DB, timeout=30)
    pnl.ensure_schema(conn)
    conn.execute(SCHEMA)
    conn.commit()
    done = {r[0] for r in conn.execute("SELECT airtable_id FROM airtable_ledger")}
    added = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        for r in ROWS:
            if r[0] in done:
                continue
            aid, table, txn, dated, desc, cat, inr, usd, paid_from, person, pnl_cat = r
            expense_id = None
            if pnl_cat:
                day = dated or SETUP_DAY
                note = (f"Airtable {table} {txn}".strip() + f": {desc}, paid from {paid_from}"
                        + (" (no date in Airtable; put on the day the sheet was set up)" if not dated else ""))
                expense_id = conn.execute(
                    "INSERT INTO expenses (spent_on, category, amount_inr, note, actor) "
                    "VALUES (?,?,?,?,?)", (day, pnl_cat, round(inr, 2), note, ACTOR)).lastrowid
            conn.execute(
                "INSERT INTO airtable_ledger (airtable_id, source_table, txn_id, dated, description, "
                "category, amount_inr, amount_usd, paid_from, person, in_pnl, expense_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (aid, table, txn or None, dated, desc, cat or None, inr, usd, paid_from,
                 person or None,
                 (_why_not(r) if not pnl_cat else
                  "in the P&L expense list, but dated before March 2026 when order records "
                  "begin, so reported rather than charged" if (dated or SETUP_DAY) < pnl.RECORDS_BEGIN
                  else WHY[pnl_cat]), expense_id))
            added += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(f"{len(done)} already moved, {added} added")


if __name__ == "__main__":
    main()
