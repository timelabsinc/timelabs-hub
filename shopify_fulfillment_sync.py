#!/usr/bin/env python3
"""Push Labs OS delivery state back to Shopify, so admin stops lying.

The order sync is one-way (Shopify -> SQL), which leaves every order Labs OS
ships and delivers reading UNFULFILLED in Shopify admin forever. The business
briefing called that a fulfilment-hygiene problem and it was right: the DB is
correct and Shopify is the stale mirror. The token has carried
write_fulfillments since the 2026-07-21 scope widening, so this was never
blocked, just never written.

The rule is deliberately narrow: an order is pushed only when Labs OS says
``delivered``. Not ``shipped`` — in this codebase shipped means shipped from
China to us, which is nobody's definition of fulfilled. Tracking numbers are
NOT sent: ``orders.tracking_code`` is the inbound consignment reference, and
outbound tracking lives in ``outbound_parcels``, which can be wired in once
that flow carries real orders.

Dry-run by default. ``--live`` performs the writes, with customer notification
emails off — Shopify catching up on paperwork is not news the customer needs.
"""
import argparse
import json
import sqlite3
import sys

sys.path.insert(0, "/root/ops-dashboard")
import shopify_api

DB = "/root/ops-dashboard/data/hermes.db"

FULFILLMENT_ORDERS_QUERY = """
query($id: ID!) {
  order(id: $id) {
    name
    displayFulfillmentStatus
    fulfillmentOrders(first: 10) {
      nodes { id status requestStatus }
    }
  }
}
"""

CREATE_MUTATION = """
mutation($fulfillment: FulfillmentV2Input!) {
  fulfillmentCreateV2(fulfillment: $fulfillment) {
    fulfillment { id status }
    userErrors { field message }
  }
}
"""

# Fulfillment orders in these states still accept a fulfillment.
FULFILLABLE = {"OPEN", "IN_PROGRESS", "SCHEDULED"}


def candidates(conn):
    """Delivered Shopify-linked orders, cancelled ones excluded."""
    return conn.execute(
        "SELECT id, order_no, shopify_order_id, shopify_name, "
        "  COALESCE(local_hidden,0) AS archived "
        "FROM orders WHERE shopify_order_id IS NOT NULL "
        "  AND status='delivered' AND shopify_cancelled_at IS NULL "
        "ORDER BY id").fetchall()


def plan(conn):
    """What a live run would do, decided per order against live Shopify."""
    actions = []
    for row in candidates(conn):
        remote = shopify_api.admin_graphql(
            FULFILLMENT_ORDERS_QUERY, {"id": row["shopify_order_id"]})["order"]
        if remote is None:
            actions.append({"order_no": row["order_no"], "act": "skip",
                            "why": "order no longer exists in Shopify"})
            continue
        if remote["displayFulfillmentStatus"] == "FULFILLED":
            actions.append({"order_no": row["order_no"], "act": "skip",
                            "why": "already fulfilled"})
            continue
        open_fos = [n["id"] for n in remote["fulfillmentOrders"]["nodes"]
                    if n["status"] in FULFILLABLE]
        if not open_fos:
            actions.append({"order_no": row["order_no"], "act": "skip",
                            "why": "no open fulfillment order"})
            continue
        actions.append({
            "order_no": row["order_no"], "act": "fulfill",
            "shopify": remote["name"], "archived": bool(row["archived"]),
            "order_id": row["id"], "fulfillment_orders": open_fos,
        })
    return actions


def execute(conn, actions, actor="fulfillment-sync"):
    done, failed = 0, 0
    for action in actions:
        if action["act"] != "fulfill":
            continue
        try:
            for fo_id in action["fulfillment_orders"]:
                result = shopify_api.admin_graphql(CREATE_MUTATION, {
                    "fulfillment": {
                        "lineItemsByFulfillmentOrder": [
                            {"fulfillmentOrderId": fo_id}],
                        "notifyCustomer": False,
                    }})["fulfillmentCreateV2"]
                if result["userErrors"]:
                    raise RuntimeError("; ".join(
                        e["message"] for e in result["userErrors"]))
            conn.execute(
                "INSERT INTO order_events (order_id, actor, kind, detail) "
                "VALUES (?,?,?,?)",
                (action["order_id"], actor, "note",
                 f"marked fulfilled in Shopify ({action['shopify']})"))
            conn.commit()
            done += 1
            action["result"] = "fulfilled"
        except Exception as exc:  # keep going; one bad order isn't a run failure
            failed += 1
            action["result"] = f"failed: {exc}"
    if done:
        conn.execute(
            "INSERT INTO hub_events (app, kind, actor, detail) VALUES (?,?,?,?)",
            ("orders", "shopify_fulfillment_sync", actor,
             f"Marked {done} delivered order(s) fulfilled in Shopify"))
        conn.commit()
    return done, failed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true",
                        help="perform the Shopify writes (default: dry-run)")
    args = parser.parse_args()
    conn = sqlite3.connect(DB, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        actions = plan(conn)
        if args.live:
            done, failed = execute(conn, actions)
            print(json.dumps({"mode": "live", "fulfilled": done,
                              "failed": failed, "actions": actions}, indent=2))
        else:
            print(json.dumps({"mode": "dry-run",
                              "would_fulfill": sum(
                                  1 for a in actions if a["act"] == "fulfill"),
                              "actions": actions}, indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
