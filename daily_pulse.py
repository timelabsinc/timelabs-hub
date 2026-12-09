#!/usr/bin/env python3
"""One WhatsApp message every morning with the numbers that need a decision.

The dashboard answers questions when someone opens it. Nobody opens it at
7am. This pushes the four or five figures that actually drive the day to
where the owner already is, through the same hermes send path the supplier
bills use. Lines with nothing to say are dropped rather than printed as
zeros, so a quiet day is a short message.

Target comes from WHATSAPP_PULSE_TARGET in .env. It points at the owner's DM
for now, deliberately: he judges the content for a few days before the team
group sees it. Promoting it later is one .env edit, not a code change.

Dry by default; --send delivers. Stdlib only, so the system python timer can
run it.
"""
import datetime
import os
import sqlite3
import subprocess
import sys
import time
import zoneinfo

DB = "/root/ops-dashboard/data/hermes.db"
ENV = "/root/ops-dashboard/.env"
IST = zoneinfo.ZoneInfo("Asia/Kolkata")
LIVE = "COALESCE(local_hidden,0)=0"


def rupees(n):
    """Indian grouping: the last three digits, then pairs. Rs 1,84,498."""
    whole = f"{n:.0f}"
    sign, whole = ("-", whole[1:]) if whole.startswith("-") else ("", whole)
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        pairs = []
        while len(head) > 2:
            pairs.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join(([head] if head else []) + pairs + [tail])
    return f"Rs {sign}{whole}"


def pulse_target():
    with open(ENV) as f:
        for line in f:
            if line.startswith("WHATSAPP_PULSE_TARGET="):
                return line.split("=", 1)[1].strip()
    return None


def build_message(conn):
    q = conn.execute
    today = datetime.datetime.now(IST)
    lines = [f"Labs pulse, {today.strftime('%a %d %b')}"]

    n, v = q(f"SELECT COUNT(*), COALESCE(SUM(price_inr*COALESCE(quantity,1)),0) "
             f"FROM orders WHERE {LIVE} "
             "AND date(received_at) = date('now','-1 day')").fetchone()
    n7, v7 = q(f"SELECT COUNT(*), COALESCE(SUM(price_inr*COALESCE(quantity,1)),0) "
               f"FROM orders WHERE {LIVE} "
               "AND received_at >= date('now','-7 day')").fetchone()
    if n:
        lines.append(f"Yesterday {n} order(s), {rupees(v)}. "
                     f"Week: {n7} for {rupees(v7)}.")
    else:
        lines.append(f"No orders yesterday. Week: {n7} for {rupees(v7)}.")

    pipe = dict(q(f"SELECT status, COUNT(*) FROM orders WHERE {LIVE} "
                  "AND status IN ('pending','ordered','shipped','received') "
                  "GROUP BY status").fetchall())
    if pipe:
        parts = [f"{pipe[s]} {s}" for s in
                 ("pending", "ordered", "shipped", "received") if pipe.get(s)]
        lines.append("Builds: " + ", ".join(parts) + ".")

    stuck = q(f"SELECT COUNT(*) FROM orders o WHERE {LIVE} "
              "AND o.supplier_visible=1 "
              "AND o.status IN ('pending','ordered','received') "
              "AND COALESCE((SELECT MAX(created_at) FROM order_events e "
              "    WHERE e.order_id=o.id), o.received_at) "
              "    < datetime('now','-7 day')").fetchone()[0]
    if stuck:
        lines.append(f"{stuck} build(s) have not moved in over a week.")

    unshared = q(f"SELECT COUNT(*) FROM orders WHERE {LIVE} "
                 "AND status='pending' AND supplier_visible=0 "
                 "AND COALESCE(is_stock,0)=0").fetchone()[0]
    if unshared:
        lines.append(f"{unshared} pending order(s) not yet sent to the supplier.")

    owed = q("SELECT COALESCE(SUM(total),0) FROM supplier_bills "
             "WHERE status='acknowledged'").fetchone()[0]
    paid = q("SELECT COALESCE(SUM(amount),0) FROM supplier_payments").fetchone()[0]
    if owed - paid > 0:
        lines.append(f"Owed to supplier: {rupees(owed - paid)}"
                     + (" (no payments logged)." if not paid else "."))
    drafts = q("SELECT COUNT(*), COALESCE(SUM(total),0) FROM supplier_bills "
               "WHERE status='draft'").fetchone()
    if drafts[0]:
        lines.append(f"{drafts[0]} draft bill(s) worth {rupees(drafts[1])} "
                     "waiting to be agreed.")

    # Delivered website orders whose fulfilment never reached Shopify. Counted
    # from the DB alone: an order the write-back handled carries its note event.
    behind = q("SELECT COUNT(*) FROM orders o "
               "WHERE o.shopify_order_id IS NOT NULL AND o.status='delivered' "
               "AND o.shopify_cancelled_at IS NULL "
               "AND NOT EXISTS (SELECT 1 FROM order_events e "
               "    WHERE e.order_id=o.id "
               "    AND e.detail LIKE 'marked fulfilled in Shopify%')").fetchone()[0]
    if behind:
        lines.append(f"{behind} delivered website order(s) still read "
                     "unfulfilled on Shopify.")

    return "\n".join(lines)


def main():
    conn = sqlite3.connect(DB, timeout=10)
    try:
        body = build_message(conn)
    finally:
        conn.close()
    if "--send" not in sys.argv:
        print(body)
        return
    target = pulse_target()
    if not target:
        print("WHATSAPP_PULSE_TARGET is not set in .env; nothing sent.")
        sys.exit(1)
    # The WhatsApp bridge drops its session now and then and answers 503 until
    # it re-pairs itself. Seen live on 2026-08-16: one send delivered, the next
    # failed twenty seconds later. A morning message is not urgent, so wait it
    # out across several minutes rather than failing the run on one blip.
    last = "hermes send failed"
    for attempt in range(5):
        if attempt:
            time.sleep(90)
        result = subprocess.run(
            ["hermes", "send", "--to", target, "--quiet", body],
            capture_output=True, text=True, timeout=120)
        if result.returncode == 0:
            print(f"sent {len(body)} chars to {target}"
                  + (f" after {attempt + 1} attempts" if attempt else ""))
            return
        last = (result.stderr or result.stdout or last)[-300:]
    print(last)
    sys.exit(1)


if __name__ == "__main__":
    main()
