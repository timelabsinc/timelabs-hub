#!/usr/bin/env python3
"""Private Operations Master and conflict-safe Network 21 Sheet sync.

The existing ``Labs OS — Orders`` workbook has non-admin collaborators and is
therefore intentionally left as the legacy Orders/Customers mirror.  This
module owns two *new*, app-created files:

* ``Labs OS — Operations Master`` — admin-only and DB-authoritative.  Every
  visible legacy order appears as a labelled historical preview, while finance
  and fulfilment fields become authoritative only after explicit cost tracking.
* ``Network 21 Dispatch`` — a deliberately small partner workbook.  Only four
  columns round-trip; every identity/order/label field remains LabsOS-owned.

All Sheets values are written with ``valueInputOption=RAW``.  Partner edits are
compared with the last successfully exported snapshot so an unchanged Sheet
cell never rolls back a newer LabsOS staff edit.
"""
import contextlib
import datetime as dt
import decimal
import fcntl
import json
import os
import re
import secrets
import sqlite3
import urllib.parse
from collections import defaultdict
from zoneinfo import ZoneInfo

import google_api
import outbound_fulfillment


DB = "/root/ops-dashboard/data/hermes.db"
ORDER_PHOTO_ROOT = "/root/ops-dashboard/data/order-photos"
OPERATIONS_STATE_PATH = "/root/ops-dashboard/.operations-master-sheet.json"
NETWORK_STATE_PATH = "/root/ops-dashboard/.network21-sheet.json"
SYNC_LOCK_PATH = "/root/ops-dashboard/data/.network21-sheet-sync.lock"
HEALTH_PATH = "/root/ops-dashboard/data/.network21-sheet-health.json"

OPERATIONS_SHEET_NAME = "Labs OS — Operations Master"
NETWORK_FOLDER_NAME = "Labs OS — Network 21"
NETWORK_SHEET_NAME = "Network 21 Dispatch"
DISPATCH_TAB = "Dispatch Queue"
ADMIN_EMAILS = ("schezan.m@gmail.com", "timelabs.inc@gmail.com")

IST = ZoneInfo("Asia/Kolkata")
SHEET_EPOCH = dt.datetime(1899, 12, 30)

STATUS_LABELS = {
    "ready_to_pack": "Ready to pack",
    "packed": "Packed",
    "pickup_scheduled": "Pickup scheduled",
    "handed_over": "Handed over / picked up",
    "in_transit": "In transit / dispatched",
    "delivered": "Delivered",
    "exception": "Exception",
    "cancelled": "Cancelled",
}
STATUS_IMPORT = {label.casefold(): key for key, label in STATUS_LABELS.items()}
STATUS_IMPORT.update({
    key.casefold(): key for key in STATUS_LABELS
})
# Compatibility only. These are not offered in the dropdown and are always
# normalised to the backend's canonical vocabulary on the next export.
STATUS_IMPORT.update({
    "ready": "ready_to_pack",
    "ready for pickup": "pickup_scheduled",
    "ready_for_pickup": "pickup_scheduled",
    "picked up": "handed_over",
    "picked_up": "handed_over",
    "dispatched": "in_transit",
})

ROUTE_LABELS = {
    "network21_surface": "Network 21 surface shipping",
    "external_pickup": "External pickup — Network 21 packs",
}

DISPATCH_HEADERS = [
    "Parcel ID", "Order #s", "Name Tag", "Name", "Email", "Phone",
    "Full Address", "Pincode", "Fulfilment Route", "Carrier", "Label PDF",
    "Packing/Dispatch Status", "Tracking ID", "Network 21 Cost (INR)",
    "Partner Note", "Last Synced",
]
PARTNER_COLUMNS = {
    "status": "Packing/Dispatch Status",
    "tracking_id": "Tracking ID",
    "partner_cost_paise": "Network 21 Cost (INR)",
    "partner_note": "Partner Note",
}

AIRTABLE_LEDGER_TAB = "Old Airtable Ledger"
AIRTABLE_LEDGER_HEADERS = [
    "Airtable Table", "Txn ID", "Date", "Description", "Category", "Amount (INR)",
    "Amount (USD)", "Paid From", "Person", "In The P&L",
]

ORDERS_MASTER_HEADERS = [
    "Order #", "Logged", "Status", "Source", "Customer", "Phone", "Email",
    "Full Address", "Pincode", "Product", "Qty", "Order Value (INR)",
    "Order Value Basis", "Collected (INR)", "Due (INR)",
    "Customer Payment Completeness",
    "Payment Accounts", "Payment Account Note",
    "Supplier Cost Raw Total",
    "Supplier Cost Currency", "FX Basis", "Supplier Incurred (INR)",
    "Supplier COGS Paid Allocation (INR)",
    "Supplier Payment Allocation Method", "Supplier Payment Allocation Ratio",
    "Direct Cost Incurred (INR)", "Direct Cost Paid (INR)",
    "Allocated Network 21 Cost (INR)", "Allocated Carrier Cost (INR)",
    "Allocated Outbound Cost (INR)", "Estimated Profit (INR)",
    "Final Profit (INR)", "Profit State", "Profit Completeness",
    "Cost Allocation Note", "Cost Tracking Started", "Costs Finalized",
    "Parcel Count", "Parcel Codes", "Parcel Name Tags", "Parcel Statuses",
    "Fulfilment Routes", "Tracking IDs", "Label PDFs",
]
ORDER_ITEMS_HEADERS = [
    "Order #", "Item ID", "Product", "Canonical Product", "Qty",
    "Unit Price (INR)", "Line Total (INR)", "Parcel Codes", "Name Tags",
]
SUPPLIER_SPEND_HEADERS = [
    "Record Type", "Order #", "Product", "Qty", "Supplier Cost Raw Total",
    "Supplier Cost Currency", "FX Basis", "Supplier Incurred (INR)",
    "Supplier COGS Paid Allocation (INR)",
    "Supplier Payment Allocation Method", "Supplier Payment Allocation Ratio",
    "Additional Direct Incurred (INR)", "Additional Direct Paid (INR)",
    "Total Order Cost Incurred (INR)",
    "Total Order Cost Paid / Allocated (INR)", "Bill #", "Bill Status",
    "Bill Total Raw", "Bill Shipping Raw", "Bill Currency",
    "Bill Total (INR)", "Bill Payments (INR)", "Bill Balance (INR)",
    "Bill Payment Completeness", "Tracked / Total Bill Lines", "Bill Scope",
    "Additional Cost Details", "Profit Completeness",
]
SHIPPING_CONTROL_HEADERS = [
    "Parcel ID", "Order #s", "Name Tags", "Name", "Email", "Phone",
    "Full Address", "Pincode", "Fulfilment Route", "Carrier", "Label PDF",
    "Status", "Tracking ID", "Network 21 Cost (INR)",
    "Network 21 Paid (INR)", "Carrier Cost (INR)", "Carrier Paid (INR)",
    "Outbound Cost Total (INR)", "Partner Note", "Ready At", "Updated At",
]
OPERATIONS_CUSTOMERS_HEADERS = [
    "Customer", "Orders Shown", "Order #s", "Tracked Order Value (INR)",
    "Tracked Collected (INR)", "Tracked Due (INR)", "Phone", "Email",
    "Full Address", "Pincode", "First Order Shown", "Last Order Shown",
    "Data Completeness",
]

HISTORICAL_PREVIEW_REASON = (
    "Historical order — payments, supplier spend, shipping costs and profit "
    "intentionally not backfilled")


def _utc_now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _utc_text(value=None):
    return (value or _utc_now()).strftime("%Y-%m-%d %H:%M:%S")


def _sheet_datetime(value=None):
    """Sheets serial for a real date-time displayed in workbook-local IST."""
    local = (value or _utc_now()).astimezone(IST).replace(tzinfo=None)
    delta = local - SHEET_EPOCH
    return delta.days + (delta.seconds + delta.microseconds / 1_000_000) / 86400


def _load_state(path):
    try:
        with open(path) as source:
            value = json.load(source)
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(path, value):
    parent = os.path.dirname(path)
    os.makedirs(parent, mode=0o750, exist_ok=True)
    tmp = path + f".{os.getpid()}-{secrets.token_hex(4)}.tmp"
    with open(tmp, "x") as target:
        json.dump(value, target, sort_keys=True)
        target.flush()
        os.fsync(target.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


@contextlib.contextmanager
def sync_lock():
    """Only one timer/manual Network 21 sync may compare snapshots at once."""
    os.makedirs(os.path.dirname(SYNC_LOCK_PATH), mode=0o750, exist_ok=True)
    handle = open(SYNC_LOCK_PATH, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def record_health(ok, detail="", **counts):
    previous = _load_state(HEALTH_PATH)
    now = _utc_text()
    state = {
        "ok": bool(ok),
        "updated_at": now,
        "detail": str(detail or "")[:300],
        "counts": {str(k): int(v) for k, v in counts.items()},
    }
    if not ok:
        state["failed_at"] = previous.get("failed_at") or now
    _save_state(HEALTH_PATH, state)


def operations_url():
    sid = _load_state(OPERATIONS_STATE_PATH).get("sheet_id")
    return f"https://docs.google.com/spreadsheets/d/{sid}/edit" if sid else None


def dispatch_url():
    sid = _load_state(NETWORK_STATE_PATH).get("sheet_id")
    return f"https://docs.google.com/spreadsheets/d/{sid}/edit" if sid else None


def sync_status():
    """Non-PII status payload a guarded LabsOS API/UI may expose to staff."""
    network = _load_state(NETWORK_STATE_PATH)
    health = _load_state(HEALTH_PATH)
    return {
        "configured": bool(network.get("sheet_id") and network.get("folder_id")),
        "partner_configured": bool(network.get("partner_email")),
        "sheet_url": dispatch_url(),
        "operations_master_url": operations_url(),
        "ok": health.get("ok"),
        "last_attempt_at": health.get("updated_at"),
        "failed_at": health.get("failed_at"),
        "detail": health.get("detail") or "",
        "counts": health.get("counts") or {},
    }


def _set_spreadsheet_locale(access, sid):
    google_api._call(
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
        access, "POST", {"requests": [{"updateSpreadsheetProperties": {
            "properties": {"locale": "en_GB", "timeZone": "Asia/Kolkata"},
            "fields": "locale,timeZone",
        }}]}, retry_server_errors=True)


def _create_sheet(access, title, first_tab):
    out = google_api._call(
        "https://sheets.googleapis.com/v4/spreadsheets", access, "POST", {
            "properties": {
                "title": title, "locale": "en_GB", "timeZone": "Asia/Kolkata",
            },
            "sheets": [{"properties": {"title": first_tab}}],
        })
    sid = out.get("spreadsheetId")
    if not sid:
        raise google_api.GoogleError("Sheets API did not return a spreadsheet id")
    return sid


def ensure_operations_sheet(access):
    # orders_resync and the Network 21 timer can both reach this initializer.
    # Use the shared Google mutation lock so first-run creation cannot produce
    # two private Operations workbooks and race the state-file write.
    with google_api.sheet_mutation_lock():
        state = _load_state(OPERATIONS_STATE_PATH)
        sid = state.get("sheet_id")
        if not sid:
            sid = _create_sheet(access, OPERATIONS_SHEET_NAME, "Orders Master")
            state["sheet_id"] = sid
            _save_state(OPERATIONS_STATE_PATH, state)
        _set_spreadsheet_locale(access, sid)
        google_api.reject_unapproved_permissions(
            access, sid, ADMIN_EMAILS, owner_emails=ADMIN_EMAILS)
        google_api.prevent_writer_resharing(access, sid)
        for email in ADMIN_EMAILS:
            google_api.ensure_user_permission(access, sid, email, "writer")
        return sid


def _ensure_partner_acl(access, sheet_id, folder_id, email):
    """Repair the exact configured partner roles after strict protection."""
    google_api.ensure_user_permission(access, sheet_id, email, "writer")
    google_api.ensure_user_permission(access, folder_id, email, "reader")
    google_api.require_direct_user_role(access, sheet_id, email, "writer")
    google_api.require_direct_user_role(access, folder_id, email, "reader")


def ensure_network_resources(access, allowed_partner_email=None):
    """Create the private folder/workbook only; sharing is a separate action."""
    with google_api.sheet_mutation_lock():
        state = _load_state(NETWORK_STATE_PATH)
        folder_id = state.get("folder_id")
        if not folder_id:
            folder_id = google_api._mkfolder(access, NETWORK_FOLDER_NAME)
            if not folder_id:
                raise google_api.GoogleError("Drive API did not return a folder id")
            state["folder_id"] = folder_id
            _save_state(NETWORK_STATE_PATH, state)
        sid = state.get("sheet_id")
        if not sid:
            sid = _create_sheet(access, NETWORK_SHEET_NAME, DISPATCH_TAB)
            state["sheet_id"] = sid
            _save_state(NETWORK_STATE_PATH, state)
        # Sheets API creation starts in My Drive. Moving it makes the deliberately
        # reader-only folder permission cover the workbook and every label PDF.
        google_api.move_drive_file(access, sid, folder_id)
        _set_spreadsheet_locale(access, sid)
        allowed = set(ADMIN_EMAILS)
        if state.get("partner_email"):
            allowed.add(str(state["partner_email"]).strip().lower())
        if allowed_partner_email:
            allowed.add(str(allowed_partner_email).strip().lower())
        google_api.reject_unapproved_permissions(
            access, folder_id, allowed, owner_emails=ADMIN_EMAILS)
        google_api.reject_unapproved_permissions(
            access, sid, allowed, owner_emails=ADMIN_EMAILS)
        google_api.prevent_writer_resharing(access, sid)
        google_api.ensure_tab(access, sid, DISPATCH_TAB, DISPATCH_HEADERS)
        require_strict = bool(state.get("partner_email") or allowed_partner_email)
        try:
            protection = _format_dispatch_tab(
                access, sid, require_strict=require_strict)
        except Exception:
            # A partner writer must never remain active without strict derived-
            # column protection. Best-effort downgrade retains queue/label read
            # access while health asks an admin to repair protection.
            if state.get("partner_email"):
                try:
                    google_api.ensure_user_permission(
                        access, sid, state["partner_email"], "reader")
                except Exception:
                    pass
            raise
        if state.get("partner_email"):
            _ensure_partner_acl(
                access, sid, folder_id,
                str(state["partner_email"]).strip().lower())
        return {"folder_id": folder_id, "sheet_id": sid,
                "protection": protection}


def share_network_resources(access, partner_email):
    email = str(partner_email or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError("--partner-email is required for --share")
    current = _load_state(NETWORK_STATE_PATH).get("partner_email")
    if current and str(current).strip().lower() != email:
        raise google_api.GoogleError(
            "A different Network 21 partner is already configured. Revoke its "
            "named permissions explicitly before rotating the partner.")
    ids = ensure_network_resources(access, allowed_partner_email=email)
    if (ids.get("protection") or {}).get("mode") != "strict":
        raise google_api.GoogleError(
            "Dispatch Queue could not enforce protected columns; partner access "
            "was not granted")
    verified = _format_dispatch_tab(
        access, ids["sheet_id"], require_strict=True)
    if verified.get("mode") != "strict":
        raise google_api.GoogleError(
            "Dispatch Queue protection could not be verified; partner access was "
            "not granted")
    # Reader on the folder: labels can be opened but not replaced or deleted.
    # Writer only on the Sheet: the protected range narrows that further to
    # the four partner-owned columns.
    _ensure_partner_acl(access, ids["sheet_id"], ids["folder_id"], email)
    state = _load_state(NETWORK_STATE_PATH)
    state["partner_email"] = email
    state["shared_at"] = _utc_text()
    _save_state(NETWORK_STATE_PATH, state)
    ids["protection"] = verified
    return ids


def _format_dispatch_tab(access, sid, require_strict=False):
    meta = google_api._call(
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}"
        "?fields=sheets(properties,basicFilter,"
        "protectedRanges(protectedRangeId,description,range,warningOnly,"
        "unprotectedRanges))",
        access)
    sheet = next((s for s in meta.get("sheets") or []
                  if s.get("properties", {}).get("title") == DISPATCH_TAB), None)
    if not sheet:
        raise google_api.GoogleError("Dispatch Queue tab is missing")
    props = sheet["properties"]
    tab_id = props["sheetId"]
    row_count = max(2, int(props.get("gridProperties", {}).get("rowCount") or 1000))
    requests = [
        {"updateSheetProperties": {"properties": {
            "sheetId": tab_id,
            "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": 1},
        }, "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}},
        {"repeatCell": {"range": {
            "sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1,
            "startColumnIndex": 0, "endColumnIndex": len(DISPATCH_HEADERS),
        }, "cell": {"userEnteredFormat": {
            "backgroundColor": {"red": 0.90, "green": 0.90, "blue": 0.90},
            "textFormat": {"bold": True, "foregroundColor": {
                "red": 0.10, "green": 0.10, "blue": 0.10}},
            "wrapStrategy": "WRAP",
        }}, "fields": "userEnteredFormat(backgroundColor,textFormat,wrapStrategy)"}},
    ]
    if not sheet.get("basicFilter"):
        requests.append({"setBasicFilter": {"filter": {"range": {
            "sheetId": tab_id, "startRowIndex": 0,
            "startColumnIndex": 0, "endColumnIndex": len(DISPATCH_HEADERS),
        }}}})
    widths = [110, 120, 120, 160, 190, 125, 300, 90,
              170, 135, 190, 175, 165, 145, 240, 155]
    for index, width in enumerate(widths):
        requests.append({"updateDimensionProperties": {"range": {
            "sheetId": tab_id, "dimension": "COLUMNS",
            "startIndex": index, "endIndex": index + 1,
        }, "properties": {"pixelSize": width}, "fields": "pixelSize"}})
    status_col = DISPATCH_HEADERS.index(PARTNER_COLUMNS["status"])
    cost_col = DISPATCH_HEADERS.index(PARTNER_COLUMNS["partner_cost_paise"])
    tracking_col = DISPATCH_HEADERS.index(PARTNER_COLUMNS["tracking_id"])
    synced_col = DISPATCH_HEADERS.index("Last Synced")
    requests.extend([
        {"setDataValidation": {"range": {
            "sheetId": tab_id, "startRowIndex": 1, "endRowIndex": row_count,
            "startColumnIndex": status_col, "endColumnIndex": status_col + 1,
        }, "rule": {"condition": {"type": "ONE_OF_LIST", "values": [
            {"userEnteredValue": STATUS_LABELS[key]} for key in STATUS_LABELS
        ]}, "strict": True, "showCustomUi": True}}},
        {"repeatCell": {"range": {
            "sheetId": tab_id, "startRowIndex": 1,
            "startColumnIndex": cost_col, "endColumnIndex": cost_col + 1,
        }, "cell": {"userEnteredFormat": {"numberFormat": {
            "type": "CURRENCY", "pattern": "₹#,##0.00",
        }}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {
            "sheetId": tab_id, "startRowIndex": 1,
            "startColumnIndex": synced_col, "endColumnIndex": synced_col + 1,
        }, "cell": {"userEnteredFormat": {"numberFormat": {
            "type": "DATE_TIME", "pattern": "dd/mm/yyyy hh:mm:ss",
        }}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {
            "sheetId": tab_id, "startRowIndex": 1,
            "startColumnIndex": tracking_col, "endColumnIndex": tracking_col + 1,
        }, "cell": {"userEnteredFormat": {"numberFormat": {
            "type": "TEXT", "pattern": "@",
        }}}, "fields": "userEnteredFormat.numberFormat"}},
    ])
    existing = next((p for p in sheet.get("protectedRanges") or []
                     if p.get("description") == "Labs OS managed dispatch columns"), None)
    unprotected = []
    for header in PARTNER_COLUMNS.values():
        col = DISPATCH_HEADERS.index(header)
        unprotected.append({
            "sheetId": tab_id, "startRowIndex": 1,
            "startColumnIndex": col, "endColumnIndex": col + 1,
        })
    protected = {
        "description": "Labs OS managed dispatch columns",
        "range": {"sheetId": tab_id},
        "warningOnly": False,
        "unprotectedRanges": unprotected,
    }
    if existing:
        protected["protectedRangeId"] = existing["protectedRangeId"]
        requests.append({"updateProtectedRange": {
            "protectedRange": protected,
            "fields": "description,range,warningOnly,unprotectedRanges",
        }})
    else:
        requests.append({"addProtectedRange": {"protectedRange": protected}})
    try:
        google_api._call(
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
            access, "POST", {"requests": requests}, retry_server_errors=True)
        return {"mode": "strict", "detail": "Labs OS columns are protected"}
    except google_api.GoogleError as exc:
        def signature(value):
            return (
                value.get("sheetId"), value.get("startRowIndex"),
                value.get("endRowIndex"), value.get("startColumnIndex"),
                value.get("endColumnIndex"),
            )

        existing_is_exact_strict = bool(
            existing and not existing.get("warningOnly")
            and signature(existing.get("range") or {}) == signature({
                "sheetId": tab_id})
            and {signature(value)
                 for value in existing.get("unprotectedRanges") or []}
            == {signature(value) for value in unprotected})
        if existing_is_exact_strict:
            # Sheets batchUpdate is atomic: the failed refresh did not alter the
            # existing strict range. Never replace it with warning-only merely
            # because formatting/validation hit a transient error.
            return {
                "mode": "strict",
                "detail": "Existing strict protection retained",
                "warning": (
                    "Strict protection remains active, but Google rejected a "
                    "formatting/validation refresh: " + str(exc)[:120]),
            }
        if require_strict:
            raise google_api.GoogleError(
                "Strict Dispatch Queue protection could not be enforced; "
                "partner writer access is disabled") from exc
        # A still-private workbook may stay warning-only for staff inspection.
        # Never mutate an existing protected range downward.
        non_protection = requests[:-1]
        fallback_requests = list(non_protection)
        if not existing:
            warning = dict(protected)
            warning["warningOnly"] = True
            warning["unprotectedRanges"] = []
            fallback_requests.append(
                {"addProtectedRange": {"protectedRange": warning}})
        google_api._call(
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
            access, "POST", {"requests": fallback_requests},
            retry_server_errors=True)
        return {
            "mode": "warning_only",
            "detail": ("Google could not enforce protected columns; Labs OS will "
                       "overwrite derived cells on each sync: " + str(exc)[:120]),
        }


def _columns(conn, table):
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _require_schema(conn):
    required = {
        "orders": {"id", "order_no", "outbound_tracking_started_at",
                   "outbound_costs_finalized_at"},
        "outbound_parcels": {
            "id", "parcel_code", "name_tag", "status", "route", "carrier",
            "label_local_path", "label_sha256", "label_drive_id", "label_drive_url",
            "tracking_id",
            "partner_cost_paise", "carrier_cost_paise", "partner_note",
            "sheet_snapshot_status", "sheet_snapshot_tracking_id",
            "sheet_snapshot_partner_cost_paise", "sheet_snapshot_partner_note",
            "sheet_synced_at", "ready_at", "revision", "updated_at", "updated_by",
        },
        "outbound_parcel_orders": {"parcel_id", "order_id"},
        "order_direct_costs": {
            "order_id", "cost_type", "description", "incurred_paise", "paid_paise",
        },
    }
    missing = []
    for table, wanted in required.items():
        have = _columns(conn, table)
        if not have:
            missing.append(table)
            continue
        absent = sorted(wanted - have)
        if absent:
            missing.append(f"{table}({','.join(absent)})")
    if missing:
        raise RuntimeError("shipping schema is incomplete: " + "; ".join(missing))


def _connect(db_path=DB):
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _money_rupees(paise):
    return None if paise is None else int(paise) / 100.0


def _distinct_join(values, sep=" | "):
    out = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return sep.join(out)


def _route_label(value):
    text = str(value or "").strip()
    return ROUTE_LABELS.get(text, text.replace("_", " ").strip().title())


def _status_label(value):
    text = str(value or "").strip()
    return STATUS_LABELS.get(text, text.replace("_", " ").strip().title())


def _supplier_payment_method(value):
    return {
        "acknowledged_bill_prorata": (
            "Acknowledged bill payments prorated by bill paid / bill total"),
        "no_supplier_cost": "No supplier COGS to allocate",
        "unknown": "Unknown — no acknowledged bill/payment basis",
    }.get(str(value or ""), str(value or "").replace("_", " ").title())


def _parcel_context(conn, ready_only=False):
    where = "WHERE p.ready_at IS NOT NULL" if ready_only else ""
    parcels = [dict(row) for row in conn.execute(
        f"SELECT p.* FROM outbound_parcels p {where} ORDER BY p.id")]
    by_id = {row["id"]: row for row in parcels}
    order_links = defaultdict(list)
    parcel_links = defaultdict(list)
    if not by_id:
        return parcels, order_links, parcel_links
    marks = ",".join("?" for _ in by_id)
    for link in conn.execute(
            "SELECT po.parcel_id, o.* FROM outbound_parcel_orders po "
            "JOIN orders o ON o.id=po.order_id "
            f"WHERE po.parcel_id IN ({marks}) ORDER BY po.parcel_id, o.id",
            tuple(by_id)):
        order = dict(link)
        pid = order.pop("parcel_id")
        parcel_links[pid].append(order)
        order_links[order["id"]].append(by_id[pid])
    return parcels, order_links, parcel_links


def _order_summaries(conn):
    """Join visible order context onto canonical tracked profit summaries.

    ``outbound_fulfillment.state`` is the single accounting engine: its FX,
    refund basis, exact paise allocation, supplier-payment proration and final
    profit therefore match the LabsOS API byte-for-byte.  Orders that predate
    outbound tracking are included only as an identity/item/value preview; no
    payment, supplier-spend, shipping-cost or profit fact is inferred for them.
    """
    _require_schema(conn)
    orders = [dict(row) for row in conn.execute(
        "SELECT * FROM orders WHERE COALESCE(local_hidden,0)=0 ORDER BY id")]
    if not orders:
        return [], _parcel_context(conn)[0]
    ids = [order["id"] for order in orders]
    marks = ",".join("?" for _ in ids)
    items = defaultdict(list)
    for row in conn.execute(
            f"SELECT * FROM order_items WHERE order_id IN ({marks}) ORDER BY id", ids):
        items[row["order_id"]].append(dict(row))
    all_parcels, parcel_by_order, orders_by_parcel = _parcel_context(conn)
    canonical = {
        row["order_id"]: row for row in outbound_fulfillment.state(
            conn, include_financial=True,
            fx_rates={"USD": outbound_fulfillment.REVIEWED_USD_INR}
        )["order_summaries"]
    }
    bills = ({row["id"]: dict(row) for row in conn.execute("SELECT * FROM supplier_bills")}
             if _columns(conn, "supplier_bills") else {})
    summaries = []
    for order in orders:
        order_id = order["id"]
        tracked = order_id in canonical
        if not tracked:
            qty = max(1, int(order.get("quantity") or 1))
            sale = order.get("sale_total_paise")
            order_value_basis = (
                "Existing recorded order total" if sale is not None else
                ("Legacy price × qty" if order.get("price_inr") is not None
                 else "Missing in Labs OS — Orders"))
            if sale is None and order.get("price_inr") is not None:
                unit_paise, problem = outbound_fulfillment.money_to_paise(
                    order.get("price_inr"), "INR", {})
                sale = None if problem else int(unit_paise or 0) * qty
            summaries.append({
                "tracked": False,
                "order": order,
                "items": items.get(order_id, []),
                "direct": [],
                "parcels": [],
                "sale": sale,
                "order_value_basis": order_value_basis,
                "collected": None,
                "due": None,
                "collection_known": False,
                "collection_source": "historical_preview",
                "supplier": {
                    "raw": None,
                    "currency": "",
                    "fx_basis": "Historical preview — supplier spend not backfilled",
                    "incurred_paise": None,
                    "paid_paise": None,
                    "payment_method": "historical_preview",
                    "payment_ratio": None,
                    "bill": None,
                },
                "direct_incurred": None,
                "direct_paid": None,
                "partner_alloc": None,
                "carrier_alloc": None,
                "outbound": None,
                "profit": None,
                "final_profit": None,
                "tracking_started_at": None,
                "costs_finalized_at": None,
                "profit_state": "Historical preview",
                "reasons": [HISTORICAL_PREVIEW_REASON],
                "allocation_note": (
                    "Previewed from Labs OS — Orders; not enrolled in live cost tracking"),
            })
            continue
        official = canonical[order_id]
        direct_rows = official["direct_costs"]
        raw = (None if order.get("supplier_cost") is None else
               float(order["supplier_cost"]) * max(1, int(order.get("quantity") or 1)))
        currency = str(order.get("supplier_cost_ccy") or "INR").upper()
        supplier = {
            "raw": raw,
            "currency": currency,
            "fx_basis": (
                "INR native" if currency == "INR" else
                (outbound_fulfillment.REVIEWED_FX_BASIS_LABEL
                 if currency == "USD" else f"No reviewed {currency}/INR rate")),
            "incurred_paise": official["supplier_cost_incurred_paise"],
            "paid_paise": (official["supplier_cost_paid_paise"]
                            if official["supplier_cost_paid_known"] else None),
            "payment_method": official["supplier_payment_allocation"],
            "payment_ratio": official["supplier_payment_allocation_ratio"],
            "bill": bills.get(order.get("bill_id")),
        }
        linked = parcel_by_order.get(order_id, [])
        partner_alloc = 0
        carrier_alloc = 0
        allocation_notes = []
        for parcel in linked:
            linked_ids = [linked_order["id"]
                          for linked_order in orders_by_parcel.get(parcel["id"], [])]
            count = len(linked_ids) or 1
            partner_alloc += outbound_fulfillment.allocate_shared_cost(
                parcel.get("partner_cost_paise"), linked_ids, order_id)
            carrier_alloc += outbound_fulfillment.allocate_shared_cost(
                parcel.get("carrier_cost_paise"), linked_ids, order_id)
            if count > 1:
                allocation_notes.append(
                    f"{parcel['parcel_code']}: outbound cost split evenly across {count} orders")
        outbound = official["outbound_cost_incurred_paise"]
        # A mismatch here would mean the Sheet's partner/carrier split drifted
        # from the canonical allocator. Fail closed instead of publishing a
        # profit whose component columns do not add up.
        if partner_alloc + carrier_alloc != outbound:
            raise RuntimeError(f"outbound allocation mismatch for order {order_id}")
        profit = official["estimated_profit_paise"]
        state = ("Incomplete" if profit is None else
                 ("Final" if official["final_profit_paise"] is not None else "Estimated"))
        summaries.append({
            "tracked": True,
            "order": order, "items": items.get(order_id, []), "direct": direct_rows,
            "parcels": linked, "sale": official["revenue_paise"],
            "order_value_basis": "Canonical tracked revenue",
            "collected": official["collected_paise"], "due": official["due_paise"],
            "collection_known": official["collection_known"],
            "collection_source": official["collection_source"],
            "supplier": supplier,
            "direct_incurred": official["direct_cost_incurred_paise"],
            "direct_paid": official["direct_cost_paid_paise"],
            "partner_alloc": partner_alloc,
            "carrier_alloc": carrier_alloc, "outbound": outbound, "profit": profit,
            "final_profit": official["final_profit_paise"],
            "tracking_started_at": official["outbound_tracking_started_at"],
            "costs_finalized_at": official["costs_finalized_at"],
            "profit_state": state, "reasons": list(official["missing_cost_basis"]),
            "allocation_note": "; ".join(allocation_notes),
        })
    return summaries, all_parcels


def _operation_rows(conn):
    summaries, parcels = _order_summaries(conn)
    # Which account each customer payment went to (SM/MK/TL/TM). Orders
    # moved over from Airtable whose account was never written were filed
    # under TL by the owner's choice (2026-12-09) and say so in the note.
    accounts = defaultdict(list)
    if _columns(conn, "order_customer_receipts"):
        for row in conn.execute(
                "SELECT order_id, kind, account_code FROM order_customer_receipts "
                "ORDER BY order_id, kind"):
            accounts[row["order_id"]].append(f"{row['kind'].title()}: {row['account_code']}")
    unsure = {}
    if _columns(conn, "airtable_imports"):
        for row in conn.execute(
                "SELECT order_id, account_unsure FROM airtable_imports "
                "WHERE COALESCE(account_unsure,'')<>''"):
            kinds = " and ".join(row["account_unsure"].split(","))
            unsure[row["order_id"]] = (
                f"Not sure: the {kinds} account was not recorded in Airtable, filed under TL")
    orders_rows = []
    item_rows = []
    supplier_rows = []
    by_order_no = {}
    for summary in summaries:
        order = summary["order"]
        onum = order.get("order_no") or order["id"]
        by_order_no[order["id"]] = onum
        ps = summary["parcels"]
        supplier = summary["supplier"]
        profit = summary["profit"]
        rows = {
            "Order #": str(onum),
            "Logged": (order.get("received_at") or "")[:16],
            "Status": str(order.get("status") or "").replace("_", " ").title(),
            "Source": order.get("source") or "",
            "Customer": order.get("customer_name") or "",
            "Phone": str(order.get("customer_phone") or ""),
            "Email": order.get("customer_email") or "",
            "Full Address": outbound_fulfillment.full_address(order),
            "Pincode": str(order.get("pincode") or ""),
            "Product": order.get("product") or "",
            "Qty": max(1, int(order.get("quantity") or 1)),
            "Order Value (INR)": _money_rupees(summary["sale"]),
            "Order Value Basis": summary["order_value_basis"],
            "Collected (INR)": _money_rupees(summary["collected"]),
            "Due (INR)": _money_rupees(summary["due"]),
            "Customer Payment Completeness": (
                "Historical preview — payment not backfilled"
                if not summary["tracked"] else
                ("Complete" if summary["collection_known"] else
                 "Unknown — exact Shopify net payment not backfilled")),
            "Payment Accounts": "; ".join(accounts.get(order["id"], [])),
            "Payment Account Note": unsure.get(order["id"], ""),
            "Supplier Cost Raw Total": supplier["raw"],
            "Supplier Cost Currency": supplier["currency"],
            "FX Basis": supplier["fx_basis"],
            "Supplier Incurred (INR)": _money_rupees(supplier["incurred_paise"]),
            "Supplier COGS Paid Allocation (INR)": _money_rupees(
                supplier["paid_paise"]),
            "Supplier Payment Allocation Method": _supplier_payment_method(
                supplier["payment_method"]),
            "Supplier Payment Allocation Ratio": supplier["payment_ratio"],
            "Direct Cost Incurred (INR)": _money_rupees(summary["direct_incurred"]),
            "Direct Cost Paid (INR)": _money_rupees(summary["direct_paid"]),
            "Allocated Network 21 Cost (INR)": _money_rupees(summary["partner_alloc"]),
            "Allocated Carrier Cost (INR)": _money_rupees(summary["carrier_alloc"]),
            "Allocated Outbound Cost (INR)": _money_rupees(summary["outbound"]),
            "Estimated Profit (INR)": _money_rupees(profit) if profit is not None else None,
            "Final Profit (INR)": _money_rupees(summary["final_profit"]),
            "Profit State": summary["profit_state"],
            "Profit Completeness": "; ".join(summary["reasons"]) or "Complete",
            "Cost Allocation Note": summary["allocation_note"],
            "Cost Tracking Started": summary["tracking_started_at"] or "",
            "Costs Finalized": summary["costs_finalized_at"] or "",
            "Parcel Count": len(ps),
            "Parcel Codes": _distinct_join(p.get("parcel_code") for p in ps),
            "Parcel Name Tags": _distinct_join(p.get("name_tag") for p in ps),
            "Parcel Statuses": _distinct_join(_status_label(p.get("status")) for p in ps),
            "Fulfilment Routes": _distinct_join(_route_label(p.get("route")) for p in ps),
            "Tracking IDs": _distinct_join(p.get("tracking_id") for p in ps),
            "Label PDFs": _distinct_join(
                (p.get("label_drive_url") for p in ps), sep="\n"),
        }
        orders_rows.append(google_api.row_for(ORDERS_MASTER_HEADERS, rows))
        parcel_codes = rows["Parcel Codes"]
        name_tags = rows["Parcel Name Tags"]
        for item in summary["items"]:
            item_rows.append(google_api.row_for(ORDER_ITEMS_HEADERS, {
                "Order #": str(onum), "Item ID": str(item.get("id") or ""),
                "Product": item.get("product") or "",
                "Canonical Product": item.get("canonical_product") or "",
                "Qty": max(1, int(item.get("quantity") or 1)),
                "Unit Price (INR)": item.get("price_inr"),
                "Line Total (INR)": item.get("line_total"),
                "Parcel Codes": parcel_codes, "Name Tags": name_tags,
            }))
        if not summary["tracked"]:
            continue
        direct_parts = []
        for direct in summary["direct"]:
            excluded = (
                " — EXCLUDED FROM PROFIT (Shopify revenue already net)"
                if direct.get("excluded_from_profit") else "")
            direct_parts.append(
                f"{direct.get('cost_type')}: "
                f"{direct.get('description') or 'direct cost'} "
                f"(incurred ₹{int(direct.get('incurred_paise') or 0) / 100:,.2f}; "
                f"paid ₹{int(direct.get('paid_paise') or 0) / 100:,.2f})"
                f"{excluded}")
        direct_detail = "; ".join(direct_parts)
        total_incurred = (None if supplier["incurred_paise"] is None else
                          supplier["incurred_paise"] + summary["direct_incurred"])
        total_paid = (None if supplier["paid_paise"] is None else
                      supplier["paid_paise"] + summary["direct_paid"])
        bill = supplier["bill"] or {}
        supplier_rows.append(google_api.row_for(SUPPLIER_SPEND_HEADERS, {
            "Record Type": "Order COGS", "Order #": str(onum),
            "Product": order.get("product") or "",
            "Qty": max(1, int(order.get("quantity") or 1)),
            "Supplier Cost Raw Total": supplier["raw"],
            "Supplier Cost Currency": supplier["currency"],
            "FX Basis": supplier["fx_basis"],
            "Supplier Incurred (INR)": _money_rupees(supplier["incurred_paise"]),
            "Supplier COGS Paid Allocation (INR)": _money_rupees(
                supplier["paid_paise"]),
            "Supplier Payment Allocation Method": _supplier_payment_method(
                supplier["payment_method"]),
            "Supplier Payment Allocation Ratio": supplier["payment_ratio"],
            "Additional Direct Incurred (INR)": _money_rupees(summary["direct_incurred"]),
            "Additional Direct Paid (INR)": _money_rupees(summary["direct_paid"]),
            "Total Order Cost Incurred (INR)": _money_rupees(total_incurred),
            "Total Order Cost Paid / Allocated (INR)": _money_rupees(total_paid),
            "Bill #": bill.get("bill_no") or "", "Bill Status": bill.get("status") or "",
            "Additional Cost Details": direct_detail,
            "Profit Completeness": "; ".join(summary["reasons"]) or "Complete",
        }))
    # One separate row per bill linked to at least one tracked order.  Keeping
    # bill cash on its own typed row prevents double-counting it as order COGS.
    # Monetary bill totals are exposed only when every recorded bill line is in
    # tracked scope; mixed or unverifiable bills retain identity/counts but keep
    # cash blank so historical spend is not silently pulled into the preview.
    tracked_ids = {
        summary["order"]["id"] for summary in summaries if summary["tracked"]
    }
    bill_orders = defaultdict(list)
    for summary in summaries:
        if not summary["tracked"]:
            continue
        bill_id = summary["order"].get("bill_id")
        if bill_id:
            bill_orders[int(bill_id)].append(summary["order"]["id"])
    if bill_orders and _columns(conn, "supplier_bills"):
        bill_ids = sorted(bill_orders)
        marks = ",".join("?" for _ in bill_ids)
        tracked_bills = [dict(row) for row in conn.execute(
            f"SELECT * FROM supplier_bills WHERE id IN ({marks}) ORDER BY id",
            tuple(bill_ids))]
        payments = defaultdict(list)
        if {"bill_id", "amount", "currency"}.issubset(
                _columns(conn, "supplier_payments")):
            for row in conn.execute(
                    "SELECT bill_id,amount,currency FROM supplier_payments "
                    f"WHERE bill_id IN ({marks}) ORDER BY id", tuple(bill_ids)):
                payments[int(row["bill_id"])].append(dict(row))
        order_ref_counts = defaultdict(lambda: [0, 0])
        for row in conn.execute(
                "SELECT id,bill_id FROM orders "
                f"WHERE bill_id IN ({marks})", tuple(bill_ids)):
            counts = order_ref_counts[int(row["bill_id"])]
            counts[1] += 1
            if row["id"] in tracked_ids:
                counts[0] += 1
        line_counts = defaultdict(lambda: [0, 0])
        if {"bill_id", "order_id"}.issubset(_columns(conn, "supplier_bill_items")):
            for row in conn.execute(
                    "SELECT bill_id,order_id FROM supplier_bill_items "
                    f"WHERE bill_id IN ({marks})", tuple(bill_ids)):
                counts = line_counts[int(row["bill_id"])]
                counts[1] += 1
                if row["order_id"] in tracked_ids:
                    counts[0] += 1
        for bill in tracked_bills:
            bill_id = int(bill["id"])
            currency = str(bill.get("currency") or "INR").upper()
            total_paise, total_problem = outbound_fulfillment.money_to_paise(
                bill.get("total"), currency)
            payment_paise = 0
            payment_problems = []
            for payment in payments.get(bill_id, []):
                converted, problem = outbound_fulfillment.money_to_paise(
                    payment.get("amount"), payment.get("currency") or "INR")
                if problem:
                    payment_problems.append(problem)
                else:
                    payment_paise += int(converted or 0)
            payment_known = not payment_problems
            balance_paise = (total_paise - payment_paise
                             if total_paise is not None and payment_known else None)
            problems = ([total_problem] if total_problem else []) + payment_problems
            if str(bill.get("status") or "") != "acknowledged":
                problems.append("Draft bill — not used for order paid allocation")
            tracked_lines, total_lines = line_counts[bill_id]
            tracked_refs, total_refs = order_ref_counts[bill_id]
            linked_count = len(set(bill_orders[bill_id]))
            fully_tracked_scope = bool(
                total_lines and tracked_lines == total_lines
                and total_refs and tracked_refs == total_refs)
            line_scope = (f"{tracked_lines} / {total_lines}" if total_lines else
                          f"{linked_count} tracked order(s); line table unavailable")
            if not fully_tracked_scope:
                problems.append(
                    "Bill cash hidden — not every bill line is confirmed in live "
                    "cost tracking")
            supplier_rows.append(google_api.row_for(SUPPLIER_SPEND_HEADERS, {
                "Record Type": (
                    "Tracked bill total" if fully_tracked_scope else
                    "Mixed / unverified bill (values hidden)"),
                "Bill #": bill.get("bill_no") or str(bill_id),
                "Bill Status": bill.get("status") or "",
                "Bill Total Raw": (bill.get("total")
                                   if fully_tracked_scope else None),
                "Bill Shipping Raw": (bill.get("shipping_cost")
                                      if fully_tracked_scope else None),
                "Bill Currency": currency,
                "Bill Total (INR)": (_money_rupees(total_paise)
                                     if fully_tracked_scope else None),
                "Bill Payments (INR)": (
                    _money_rupees(payment_paise)
                    if fully_tracked_scope and payment_known else None),
                "Bill Balance (INR)": (
                    _money_rupees(balance_paise)
                    if fully_tracked_scope else None),
                "Bill Payment Completeness": "; ".join(dict.fromkeys(problems))
                                             or "Complete",
                "Tracked / Total Bill Lines": line_scope,
                "Bill Scope": (
                    (f"Full bill linked to {linked_count} tracked order(s); includes "
                     "shipping and bill-level charges. Do not add this row to Order COGS.")
                    if fully_tracked_scope else
                    "Mixed historical/tracked or unverified bill; monetary totals "
                    "withheld from Operations Master."),
            }))
    parcel_rows = []
    _, _, orders_by_parcel = _parcel_context(conn)
    for parcel in parcels:
        linked = [order for order in orders_by_parcel.get(parcel["id"], [])
                  if order["id"] in tracked_ids]
        if not linked:
            continue
        parcel_rows.append(google_api.row_for(SHIPPING_CONTROL_HEADERS, {
            "Parcel ID": str(parcel.get("parcel_code") or ""),
            "Order #s": _distinct_join(by_order_no[o["id"]] for o in linked),
            "Name Tags": parcel.get("name_tag") or "",
            "Name": _distinct_join(o.get("customer_name") for o in linked),
            "Email": _distinct_join(o.get("customer_email") for o in linked),
            "Phone": _distinct_join(str(o.get("customer_phone") or "") for o in linked),
            "Full Address": _distinct_join(
                outbound_fulfillment.full_address(o) for o in linked),
            "Pincode": _distinct_join(str(o.get("pincode") or "") for o in linked),
            "Fulfilment Route": _route_label(parcel.get("route")),
            "Carrier": parcel.get("carrier") or "", "Label PDF": parcel.get("label_drive_url") or "",
            "Status": _status_label(parcel.get("status")),
            "Tracking ID": str(parcel.get("tracking_id") or ""),
            "Network 21 Cost (INR)": _money_rupees(parcel.get("partner_cost_paise")),
            "Network 21 Paid (INR)": _money_rupees(parcel.get("partner_cost_paid_paise")),
            "Carrier Cost (INR)": _money_rupees(parcel.get("carrier_cost_paise")),
            "Carrier Paid (INR)": _money_rupees(parcel.get("carrier_cost_paid_paise")),
            "Outbound Cost Total (INR)": _money_rupees(
                int(parcel.get("partner_cost_paise") or 0)
                + int(parcel.get("carrier_cost_paise") or 0)),
            "Partner Note": parcel.get("partner_note") or "",
            "Ready At": parcel.get("ready_at") or "",
            "Updated At": parcel.get("updated_at") or "",
        }))
    customer_groups = {}
    import customers as customers_mod
    for summary in summaries:
        order = summary["order"]
        if (int(order.get("is_stock") or 0)
                or not any(str(order.get(key) or "").strip() for key in (
                    "customer_phone", "customer_email", "customer_name"))):
            # Tracked stock builds may appear in Supplier Spend, but stock is
            # never a customer person/group.
            # Do not collapse anonymous stock into one phantom customer through
            # customers.key_for('', '', '').
            continue
        key = customers_mod.key_for(order.get("customer_phone"),
                                    order.get("customer_email"),
                                    order.get("customer_name"))
        group = customer_groups.setdefault(key, {
            "orders": [], "value": 0, "collected": 0, "due": 0,
            "value_known": True, "collected_known": True, "due_known": True,
            "tracked": 0, "historical": 0,
            "first": None, "last": None, "latest": order,
        })
        group["orders"].append(str(order.get("order_no") or order["id"]))
        if not summary["tracked"]:
            group["historical"] += 1
        else:
            group["tracked"] += 1
            group["value"] += int(summary["sale"] or 0)
            group["collected"] += int(summary["collected"] or 0)
            group["due"] += int(summary["due"] or 0)
            group["value_known"] = (
                group["value_known"] and summary["sale"] is not None)
            group["collected_known"] = (
                group["collected_known"] and summary["collection_known"])
            group["due_known"] = (
                group["due_known"] and summary["due"] is not None)
        logged = order.get("received_at") or ""
        group["first"] = min(x for x in (group["first"], logged) if x) if (group["first"] or logged) else ""
        group["last"] = max(group["last"] or "", logged)
        if logged >= (group["latest"].get("received_at") or ""):
            group["latest"] = order
    customer_rows = []
    for group in customer_groups.values():
        latest = group["latest"]
        completeness = []
        if group["historical"]:
            completeness.append(
                f"{group['historical']} historical order(s) shown from Labs OS — "
                "Orders; payments, costs and profit not backfilled")
        if not group["tracked"]:
            completeness.append(
                "tracked financial columns blank — no orders enrolled in live "
                "cost tracking")
        else:
            if group["historical"]:
                completeness.append(
                    f"tracked financial columns cover {group['tracked']} tracked "
                    "order(s) only")
            if not group["value_known"]:
                completeness.append("one or more tracked order values is missing")
            if not group["collected_known"]:
                completeness.append(
                    "one or more exact tracked customer collections is unknown")
            if not group["due_known"]:
                completeness.append(
                    "one or more tracked customer balances due is unknown")
        customer_rows.append(google_api.row_for(OPERATIONS_CUSTOMERS_HEADERS, {
            "Customer": latest.get("customer_name") or "",
            "Orders Shown": len(group["orders"]), "Order #s": ", ".join(group["orders"]),
            "Tracked Order Value (INR)": (
                _money_rupees(group["value"])
                if group["tracked"] and group["value_known"] else None),
            "Tracked Collected (INR)": (
                _money_rupees(group["collected"])
                if group["tracked"] and group["collected_known"] else None),
            "Tracked Due (INR)": (
                _money_rupees(group["due"])
                if group["tracked"] and group["due_known"] else None),
            "Phone": str(latest.get("customer_phone") or ""),
            "Email": latest.get("customer_email") or "",
            "Full Address": outbound_fulfillment.full_address(latest),
            "Pincode": str(latest.get("pincode") or ""),
            "First Order Shown": (group["first"] or "")[:16],
            "Last Order Shown": (group["last"] or "")[:16],
            "Data Completeness": "; ".join(completeness) or "Complete",
        }))
    tabs = {
        "Orders Master": (ORDERS_MASTER_HEADERS, orders_rows),
        "Order Items": (ORDER_ITEMS_HEADERS, item_rows),
        "Supplier Spend": (SUPPLIER_SPEND_HEADERS, supplier_rows),
        "Shipping Control": (SHIPPING_CONTROL_HEADERS, parcel_rows),
        "Customers": (OPERATIONS_CUSTOMERS_HEADERS, customer_rows),
    }
    # Airtable's Expenses / Transactions / Partner Balance, moved in on
    # 2026-12-10 (airtable_ledger_import.py). A fixed record, so Airtable can
    # go; the rows counted in the P&L also sit in `expenses`.
    if _columns(conn, "airtable_ledger"):
        tabs[AIRTABLE_LEDGER_TAB] = (AIRTABLE_LEDGER_HEADERS, [
            google_api.row_for(AIRTABLE_LEDGER_HEADERS, {
                "Airtable Table": r["source_table"], "Txn ID": r["txn_id"] or "",
                "Date": r["dated"] or "", "Description": r["description"] or "",
                "Category": r["category"] or "", "Amount (INR)": r["amount_inr"],
                "Amount (USD)": r["amount_usd"], "Paid From": r["paid_from"] or "",
                "Person": r["person"] or "", "In The P&L": r["in_pnl"] or ""})
            for r in conn.execute(
                "SELECT * FROM airtable_ledger ORDER BY source_table DESC, "
                "COALESCE(dated,'9999'), txn_id")])
    return tabs


def _replace_managed_tab(access, sid, title, headers, rows, currency_headers=()):
    tab_id = google_api.ensure_tab(access, sid, title, headers, rebuilding=True)
    existing = google_api._values(access, sid, f"{title}!A1:ZZ100000")
    new_values = [headers] + [google_api._clean(row) for row in rows]
    # Write the complete replacement first. If Google is transiently down, the
    # last usable workbook remains intact; stale tail cells are cleared only
    # after the new canonical rectangle has landed successfully.
    google_api._call(
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
        + urllib.parse.quote(f"{title}!A1") + "?valueInputOption=RAW",
        access, "PUT", {"values": new_values},
        retry_server_errors=True)
    old_rows = len(existing)
    old_cols = max((len(row) for row in existing), default=0)
    new_rows = len(new_values)
    new_cols = len(headers)
    stale_ranges = []
    if old_rows > new_rows:
        last = google_api.a1_column(max(old_cols, new_cols) - 1)
        stale_ranges.append(f"{title}!A{new_rows + 1}:{last}{old_rows}")
    if old_cols > new_cols:
        first = google_api.a1_column(new_cols)
        last = google_api.a1_column(old_cols - 1)
        stale_ranges.append(f"{title}!{first}1:{last}{max(old_rows, new_rows)}")
    if stale_ranges:
        google_api._call(
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values:batchClear",
            access, "POST", {"ranges": stale_ranges}, retry_server_errors=True)
    google_api._format_tab(access, sid, tab_id, headers,
                           currency_cols=currency_headers)
    requests = [{"repeatCell": {"range": {
        "sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1,
        "startColumnIndex": 0, "endColumnIndex": len(headers),
    }, "cell": {"userEnteredFormat": {
        "backgroundColor": {"red": 0.90, "green": 0.90, "blue": 0.90},
        "wrapStrategy": "WRAP",
    }}, "fields": "userEnteredFormat(backgroundColor,wrapStrategy)"}}]
    wide_tokens = ("address", "details", "completeness", "allocation note",
                   "label pdf", "product", "method", "scope")
    for index, header in enumerate(headers):
        low = header.lower()
        width = (280 if any(token in low for token in wide_tokens) else
                 (190 if "email" in low or "tracking" in low else 125))
        requests.append({"updateDimensionProperties": {"range": {
            "sheetId": tab_id, "dimension": "COLUMNS",
            "startIndex": index, "endIndex": index + 1,
        }, "properties": {"pixelSize": width}, "fields": "pixelSize"}})
    google_api._call(
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
        access, "POST", {"requests": requests}, retry_server_errors=True)


def sync_operations_master(access, db_path=DB):
    """Rebuild the private workbook from visible orders and tracked finance."""
    conn = _connect(db_path)
    try:
        tabs = _operation_rows(conn)
    finally:
        conn.close()
    sid = ensure_operations_sheet(access)
    currencies = {
        "Orders Master": tuple(h for h in ORDERS_MASTER_HEADERS if "(INR)" in h),
        "Order Items": ("Unit Price (INR)", "Line Total (INR)"),
        "Supplier Spend": tuple(h for h in SUPPLIER_SPEND_HEADERS if "(INR)" in h),
        "Shipping Control": tuple(h for h in SHIPPING_CONTROL_HEADERS if "(INR)" in h),
        "Customers": tuple(
            h for h in OPERATIONS_CUSTOMERS_HEADERS if "(INR)" in h),
        AIRTABLE_LEDGER_TAB: ("Amount (INR)",),
    }
    with google_api.sheet_mutation_lock():
        for title, (headers, rows) in tabs.items():
            _replace_managed_tab(access, sid, title, headers, rows, currencies[title])
    return {"sheet_id": sid, "tabs": {k: len(v[1]) for k, v in tabs.items()}}


def _safe_label_path(value):
    if not value:
        return None
    raw = str(value)
    if "\\" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise ValueError("label path may not contain traversal components")
    # Backend keys are relative to ORDER_PHOTO_ROOT, for example
    # ``61/shipping-labels/TL-P000061-token.pdf``.
    candidate = raw if os.path.isabs(raw) else os.path.join(ORDER_PHOTO_ROOT, raw)
    absolute = os.path.abspath(candidate)
    real = os.path.realpath(candidate)
    root_absolute = os.path.abspath(ORDER_PHOTO_ROOT)
    root = os.path.realpath(root_absolute)
    try:
        inside = os.path.commonpath((real, root)) == root
    except ValueError:
        inside = False
    relative = os.path.relpath(absolute, root_absolute) if inside else ".."
    parts = relative.split(os.sep) if inside else []
    expected_real = os.path.abspath(os.path.join(root, relative))
    if (root != root_absolute or not inside or relative == ".."
            or relative.startswith(".." + os.sep)
            or real != expected_real or "shipping-labels" not in parts
            or not real.lower().endswith(".pdf") or not os.path.isfile(real)):
        raise ValueError("label path is not a regular backed-up shipping-label PDF")
    probe = root_absolute
    for part in parts:
        probe = os.path.join(probe, part)
        if os.path.islink(probe):
            raise ValueError("label path may not contain symlinks")
    return real


def _label_filename(parcel_code):
    code = str(parcel_code or "").strip()
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", code).strip("._")
    if not safe:
        raise ValueError("parcel code cannot form a safe PDF filename")
    return safe + ".pdf"


def upload_pending_labels(access, conn, folder_id, dry_run=False):
    uploaded = 0
    failures = []
    raced = []
    rows = [dict(row) for row in conn.execute(
        "SELECT * FROM outbound_parcels WHERE ready_at IS NOT NULL "
        "AND status != 'draft' AND label_local_path IS NOT NULL "
        "AND TRIM(label_local_path) != '' "
        "AND (sheet_synced_at IS NULL OR label_drive_id IS NULL "
        "OR label_drive_url IS NULL) ORDER BY id")]
    for parcel in rows:
        code = str(parcel.get("parcel_code") or "")
        try:
            local_path = _safe_label_path(parcel.get("label_local_path"))
            filename = _label_filename(code)
            if dry_run:
                continue
            current_hash = str(parcel.get("label_sha256") or "").lower()
            properties = {
                "labs_parcel_code": code,
                "labs_label_sha256": current_hash,
            }
            file_meta = None
            if parcel.get("label_drive_id"):
                try:
                    file_meta = google_api.drive_file(
                        access, parcel["label_drive_id"],
                        "id,name,parents,webViewLink,appProperties")
                    if str(folder_id) not in {
                            str(parent) for parent in file_meta.get("parents") or []}:
                        file_meta = None
                except google_api.GoogleError:
                    # It may have been removed from Drive. The app-property
                    # lookup recovers an earlier successful upload whose DB
                    # save was interrupted, without creating a duplicate.
                    file_meta = None
            if not file_meta:
                file_meta = google_api.find_drive_file(
                    access, folder_id, "labs_parcel_code", code)
            drive_mutated = False
            if not file_meta:
                file_meta = google_api.upload_drive_file(
                    access, filename, local_path, folder_id, properties)
                drive_mutated = True
            elif str((file_meta.get("appProperties") or {}).get(
                    "labs_label_sha256") or "").lower() != current_hash:
                file_meta = google_api.update_drive_file_content(
                    access, file_meta["id"], filename, local_path, properties)
                drive_mutated = True
            fid = file_meta.get("id")
            if not fid:
                raise google_api.GoogleError("Drive upload returned no file id")
            url = file_meta.get("webViewLink") or f"https://drive.google.com/file/d/{fid}/view"
            fresh = conn.execute(
                "SELECT revision,label_local_path,label_sha256 "
                "FROM outbound_parcels WHERE id=?", (parcel["id"],)).fetchone()
            if (not fresh or int(fresh["revision"] or 0) != int(parcel["revision"] or 0)
                    or fresh["label_local_path"] != parcel.get("label_local_path")
                    or fresh["label_sha256"] != parcel.get("label_sha256")):
                raced.append(code)
                raise RuntimeError(
                    "label changed during Drive upload; retry required")
            link_changed = (str(parcel.get("label_drive_id") or "") != str(fid)
                            or str(parcel.get("label_drive_url") or "") != str(url))
            if drive_mutated or link_changed:
                # The dispatch-visible Label PDF cell is queued until the
                # canonical row write succeeds; export_dispatch sets the
                # confirmation timestamp afterward.
                changed = conn.execute(
                    "UPDATE outbound_parcels SET label_drive_id=?, label_drive_url=?, "
                    "sheet_synced_at=NULL, "
                    "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'), "
                    "updated_by='network21-sheet', revision=revision+1 "
                    "WHERE id=? AND revision=? AND label_local_path IS ? "
                    "AND label_sha256 IS ?",
                    (fid, url, parcel["id"], parcel["revision"],
                     parcel.get("label_local_path"), parcel.get("label_sha256"))).rowcount
                if changed != 1:
                    conn.rollback()
                    raced.append(code)
                    raise RuntimeError(
                        "label changed while saving Drive link; retry required")
                conn.commit()
                uploaded += 1
        except Exception as exc:
            if conn.in_transaction:
                conn.rollback()
            failures.append({"parcel": code, "error": str(exc)[:160]})
    return {"uploaded": uploaded, "failures": failures,
            "raced": list(dict.fromkeys(raced))}


def _dispatch_values(access, sid):
    rng = urllib.parse.quote(f"{DISPATCH_TAB}!A1:P10000")
    url = (f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{rng}"
           "?valueRenderOption=UNFORMATTED_VALUE&dateTimeRenderOption=FORMATTED_STRING")
    return google_api._call(url, access).get("values") or []


def _parse_status(value):
    text = str(value or "").strip()
    status = STATUS_IMPORT.get(text.casefold())
    if not status:
        raise ValueError("status is not in the approved dropdown")
    return status


def _parse_text(value, limit, field):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if "\x00" in text or len(text) > limit:
        raise ValueError(f"{field} is invalid or too long")
    return text


def _parse_cost_paise(value):
    if value is None or str(value).strip() == "":
        return 0
    text = str(value).strip().replace("₹", "").replace(",", "")
    try:
        amount = decimal.Decimal(text)
    except decimal.InvalidOperation:
        raise ValueError("Network 21 cost must be a number")
    if not amount.is_finite() or amount < 0 or amount > decimal.Decimal("1000000000"):
        raise ValueError("Network 21 cost is outside the allowed range")
    return int((amount * 100).quantize(decimal.Decimal("1"),
                                       rounding=decimal.ROUND_HALF_UP))


def _normal_partner_row(row):
    padded = list(row) + [""] * (len(DISPATCH_HEADERS) - len(row))
    return {
        "status": _parse_status(padded[DISPATCH_HEADERS.index(PARTNER_COLUMNS["status"])]),
        "tracking_id": _parse_text(
            padded[DISPATCH_HEADERS.index(PARTNER_COLUMNS["tracking_id"])], 160,
            "tracking ID"),
        "partner_cost_paise": _parse_cost_paise(
            padded[DISPATCH_HEADERS.index(PARTNER_COLUMNS["partner_cost_paise"])]),
        "partner_note": _parse_text(
            padded[DISPATCH_HEADERS.index(PARTNER_COLUMNS["partner_note"])], 1000,
            "partner note"),
    }


def import_partner_edits(conn, values, dry_run=False):
    """Apply valid, non-conflicting edits from known unique parcel rows only."""
    result = {"updated": 0, "unknown_rows": [], "duplicate_parcels": [],
              "invalid": [], "conflicts": []}
    if not values:
        return result
    if list(values[0]) != DISPATCH_HEADERS:
        raise google_api.GoogleError("Dispatch Queue headers changed; no partner edits imported")
    parcels = {str(row["parcel_code"]): dict(row) for row in conn.execute(
        "SELECT * FROM outbound_parcels WHERE ready_at IS NOT NULL")}
    occurrences = defaultdict(list)
    for row_number, row in enumerate(values[1:], 2):
        code = str(row[0] if row else "").strip()
        if code:
            occurrences[code].append((row_number, row))
    duplicates = {code for code, rows in occurrences.items() if len(rows) > 1}
    result["duplicate_parcels"] = sorted(code for code in duplicates if code in parcels)
    for code, entries in occurrences.items():
        row_number, row = entries[0]
        if code in duplicates:
            if code not in parcels:
                result["unknown_rows"].extend(number for number, _ in entries)
            continue
        parcel = parcels.get(code)
        if not parcel:
            result["unknown_rows"].append(row_number)
            continue
        try:
            sheet = _normal_partner_row(row)
        except ValueError as exc:
            result["invalid"].append({"parcel": code, "field": str(exc)[:120]})
            continue
        snapshots = {
            "status": parcel.get("sheet_snapshot_status"),
            "tracking_id": parcel.get("sheet_snapshot_tracking_id"),
            "partner_cost_paise": parcel.get("sheet_snapshot_partner_cost_paise"),
            "partner_note": parcel.get("sheet_snapshot_partner_note"),
        }
        current = {key: parcel.get(key) for key in PARTNER_COLUMNS}
        conflicts = [key for key in PARTNER_COLUMNS
                     if sheet[key] != snapshots[key]
                     and current[key] != snapshots[key]
                     and sheet[key] != current[key]]
        if conflicts:
            result["conflicts"].append({"parcel": code, "fields": conflicts})
            continue
        changed = [key for key in PARTNER_COLUMNS
                   if sheet[key] != snapshots[key] and sheet[key] != current[key]]
        if not changed:
            continue
        if dry_run:
            result["updated"] += 1
            continue
        try:
            # The same mutation path as LabsOS enforces monotonic status,
            # paid<=incurred, optimistic revision, audit events and reopening
            # a finalized order when its cost changes.
            outbound_fulfillment.update_parcel(
                conn, parcel["id"], {key: sheet[key] for key in changed},
                "network21-sheet", expected_revision=parcel.get("revision"),
                allow_financial=True)
        except outbound_fulfillment.OutboundError as exc:
            result["invalid"].append({"parcel": code, "field": str(exc)[:120]})
            continue
        result["updated"] += 1
    return result


def _merge_import_results(first, second):
    first["updated"] += int(second.get("updated") or 0)
    for key in ("unknown_rows", "duplicate_parcels"):
        first[key] = list(dict.fromkeys(
            list(first.get(key) or []) + list(second.get(key) or [])))
    for key in ("invalid", "conflicts"):
        seen = {json.dumps(item, sort_keys=True) for item in first.get(key) or []}
        for item in second.get(key) or []:
            packed = json.dumps(item, sort_keys=True)
            if packed not in seen:
                first.setdefault(key, []).append(item)
                seen.add(packed)
    return first


def _ready_dispatch_rows(conn, synced_at):
    parcels, _, orders_by_parcel = _parcel_context(conn, ready_only=True)
    rows = []
    skipped = []
    for parcel in parcels:
        code = str(parcel.get("parcel_code") or "").strip()
        linked = orders_by_parcel.get(parcel["id"], [])
        if not code or not linked or parcel.get("status") == "draft":
            skipped.append({"parcel": code or f"db:{parcel['id']}",
                            "reason": "parcel is not export-ready"})
            continue
        if not str(parcel.get("name_tag") or "").strip():
            skipped.append({"parcel": code, "kind": "identity",
                            "reason": "active parcel has no physical name tag"})
            continue
        status = parcel.get("status")
        if status not in STATUS_LABELS:
            skipped.append({"parcel": code, "reason": "invalid parcel status"})
            continue
        if (parcel.get("label_local_path")
                and not parcel.get("label_drive_url")):
            skipped.append({"parcel": code, "kind": "label",
                            "reason": "updated label is pending Drive upload"})
            continue
        try:
            outbound_fulfillment.validate_dispatch_orders(
                linked, require_complete=True)
            destination_valid = True
        except outbound_fulfillment.OutboundError:
            destination_valid = False
        emails = {
            str(order.get("customer_email") or "").strip().casefold()
            for order in linked if str(order.get("customer_email") or "").strip()
        }
        if not destination_valid or len(emails) > 1:
            skipped.append({
                "parcel": code,
                "reason": "linked orders no longer have one complete destination",
            })
            continue
        order_nos = [str(o.get("order_no") or o["id"]) for o in linked]
        data = {
            "Parcel ID": code,
            "Order #s": _distinct_join(order_nos),
            "Name Tag": parcel.get("name_tag") or "",
            "Name": _distinct_join(o.get("customer_name") for o in linked),
            "Email": _distinct_join(o.get("customer_email") for o in linked),
            "Phone": _distinct_join(str(o.get("customer_phone") or "") for o in linked),
            "Full Address": _distinct_join(
                outbound_fulfillment.full_address(o) for o in linked),
            "Pincode": _distinct_join(str(o.get("pincode") or "") for o in linked),
            "Fulfilment Route": _route_label(parcel.get("route")),
            "Carrier": parcel.get("carrier") or "",
            "Label PDF": parcel.get("label_drive_url") or "",
            "Packing/Dispatch Status": STATUS_LABELS[status],
            "Tracking ID": str(parcel.get("tracking_id") or ""),
            "Network 21 Cost (INR)": _money_rupees(parcel.get("partner_cost_paise")),
            "Partner Note": parcel.get("partner_note") or "",
            "Last Synced": _sheet_datetime(synced_at),
        }
        rows.append({"parcel": parcel, "row": google_api.row_for(DISPATCH_HEADERS, data)})
    return rows, skipped


def _snapshot_exported(conn, exported, synced_text):
    conn.execute("BEGIN IMMEDIATE")
    raced = []
    for item in exported:
        parcel = item["parcel"]
        changed = conn.execute(
            "UPDATE outbound_parcels SET sheet_snapshot_status=?, "
            "sheet_snapshot_tracking_id=?, sheet_snapshot_partner_cost_paise=?, "
            "sheet_snapshot_partner_note=?, sheet_synced_at=? "
            "WHERE id=? AND revision=?",
            (parcel.get("status"), parcel.get("tracking_id"),
             parcel.get("partner_cost_paise"), parcel.get("partner_note"),
             synced_text, parcel["id"], parcel.get("revision"))).rowcount
        if changed != 1:
            raced.append(str(parcel.get("parcel_code") or parcel["id"]))
    conn.commit()
    return raced


def _mark_sheet_unsynced(conn, codes):
    codes = sorted({str(code) for code in codes if code})
    if not codes:
        return
    marks = ",".join("?" for _ in codes)
    conn.execute(
        f"UPDATE outbound_parcels SET sheet_synced_at=NULL "
        f"WHERE parcel_code IN ({marks})", tuple(codes))
    conn.commit()


def _mark_sheet_quarantined(conn, codes):
    """Record our Exception safety cell so it is never re-imported as an edit."""
    codes = sorted({str(code) for code in codes if code})
    if not codes:
        return
    marks = ",".join("?" for _ in codes)
    conn.execute(
        f"UPDATE outbound_parcels SET sheet_synced_at=NULL,"
        f"sheet_snapshot_status='exception' WHERE parcel_code IN ({marks})",
        tuple(codes))
    conn.commit()


def export_dispatch(access, sid, conn, existing_values, exclude_codes=(),
                    preserve_partner_codes=()):
    now = _utc_now()
    synced_text = _utc_text(now)
    rows, skipped = _ready_dispatch_rows(conn, now)
    excluded = {str(code) for code in exclude_codes if code}
    preserve = {str(code) for code in preserve_partner_codes if code}
    canonical_codes = {str(item["parcel"]["parcel_code"]) for item in rows}
    rows_by_code = {
        str(item["parcel"]["parcel_code"]): item for item in rows
    }
    occurrences = defaultdict(list)
    for row_number, row in enumerate(existing_values[1:], 2):
        code = str(row[0] if row else "").strip()
        if code:
            occurrences[code].append(row_number)
    duplicate = {code for code, positions in occurrences.items() if len(positions) > 1}
    label_pending_codes = {
        str(item.get("parcel") or "") for item in skipped
        if item.get("kind") == "label"
        and str(item.get("parcel") or "") in occurrences
    }
    skipped_codes = {
        str(item.get("parcel") or "") for item in skipped
        if item.get("kind") != "label"
        and str(item.get("parcel") or "") in occurrences}

    # A two-sided/invalid partner edit must remain visible for human review.
    # Refresh only LabsOS-owned columns A:K and blank the confirmation time;
    # never overwrite the four partner-owned cells L:O in that same sync.
    safety_payload = []
    preserved = []
    for code in sorted((preserve & canonical_codes) - duplicate - excluded):
        positions = occurrences.get(code) or []
        if not positions:
            continue
        row_number = positions[0]
        canonical = rows_by_code[code]["row"]
        safety_payload.extend([
            {"range": f"{DISPATCH_TAB}!A{row_number}:K{row_number}",
             "majorDimension": "ROWS",
             "values": [google_api._clean(canonical[:11])]},
            {"range": f"{DISPATCH_TAB}!P{row_number}:P{row_number}",
             "majorDimension": "ROWS",
             "values": [["BLOCKED — partner edit needs LabsOS review"]]},
        ])
        preserved.append(code)

    # A formerly valid row whose linked destination is now invalid is more
    # dangerous than a missing row: the partner could ship using stale PII.
    # Quarantine every existing copy without exposing the conflicting address
    # or touching tracking/cost/note, then restore the canonical row once LabsOS
    # data is valid again. Known duplicate IDs are quarantined for the same
    # fail-safe reason.
    quarantined = []
    quarantine_codes = skipped_codes | (duplicate & (canonical_codes | skipped_codes))
    for code in sorted(quarantine_codes):
        for row_number in occurrences.get(code) or []:
            safety_payload.extend([
                {"range": f"{DISPATCH_TAB}!D{row_number}:H{row_number}",
                 "majorDimension": "ROWS",
                 "values": [["", "", "",
                             "DO NOT SHIP — destination needs LabsOS review", ""]]},
                {"range": f"{DISPATCH_TAB}!K{row_number}:L{row_number}",
                 "majorDimension": "ROWS", "values": [["", "Exception"]]},
                {"range": f"{DISPATCH_TAB}!P{row_number}:P{row_number}",
                 "majorDimension": "ROWS",
                 "values": [["BLOCKED — do not ship"]]},
            ])
        quarantined.append(code)
    label_quarantined = []
    for code in sorted((excluded | label_pending_codes) & set(occurrences)):
        if code in quarantine_codes:
            continue
        for row_number in occurrences[code]:
            safety_payload.extend([
                {"range": f"{DISPATCH_TAB}!K{row_number}:L{row_number}",
                 "majorDimension": "ROWS",
                 "values": [["DO NOT SHIP — updated label pending", "Exception"]]},
                {"range": f"{DISPATCH_TAB}!P{row_number}:P{row_number}",
                 "majorDimension": "ROWS",
                 "values": [["BLOCKED — updated label pending"]]},
            ])
        label_quarantined.append(code)
    _mark_sheet_unsynced(conn, set(preserved))
    _mark_sheet_quarantined(
        conn, set(quarantined) | set(label_quarantined)
        | (duplicate & canonical_codes))
    if safety_payload:
        google_api._call(
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values:batchUpdate",
            access, "POST", {"valueInputOption": "RAW", "data": safety_payload},
            retry_server_errors=True)

    next_row = max(2, len(existing_values) + 1)
    planned = []
    for item in rows:
        code = str(item["parcel"]["parcel_code"])
        if code in excluded or code in preserve:
            continue
        if code in duplicate:
            continue
        positions = occurrences.get(code)
        at = positions[0] if positions else next_row
        if not positions:
            next_row += 1
        planned.append((at, item))
    exported = 0
    raced = []
    for offset in range(0, len(planned), 200):
        chunk = planned[offset:offset + 200]
        payload = [{
            "range": f"{DISPATCH_TAB}!A{row_number}:P{row_number}",
            "majorDimension": "ROWS",
            "values": [google_api._clean(item["row"])],
        } for row_number, item in chunk]
        if not payload:
            continue
        google_api._call(
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values:batchUpdate",
            access, "POST", {"valueInputOption": "RAW", "data": payload},
            retry_server_errors=True)
        raced.extend(_snapshot_exported(
            conn, [item for _, item in chunk], synced_text))
        exported += len(chunk)
    return {"exported": exported,
            "duplicate_parcels": sorted(duplicate & canonical_codes),
            "skipped": skipped, "raced": raced,
            "preserved_partner_edits": preserved,
            "quarantined": quarantined,
            "label_quarantined": label_quarantined,
            "label_blocked": sorted(excluded)}


def sync_network21(access, db_path=DB, dry_run=False):
    """Import partner edits first, then upload labels and in-place export."""
    state = _load_state(NETWORK_STATE_PATH)
    if dry_run:
        if not state.get("sheet_id") or not state.get("folder_id"):
            raise RuntimeError("Network 21 resources do not exist; run --ensure first")
        ids = {"sheet_id": state["sheet_id"], "folder_id": state["folder_id"]}
    else:
        ids = ensure_network_resources(access)
    conn = _connect(db_path)
    try:
        _require_schema(conn)
        values = _dispatch_values(access, ids["sheet_id"])
        imported = import_partner_edits(conn, values, dry_run=dry_run)
        labels = upload_pending_labels(
            access, conn, ids["folder_id"], dry_run=dry_run)
        if dry_run:
            exported_rows, skipped = _ready_dispatch_rows(conn, _utc_now())
            exported = {"exported": len(exported_rows), "duplicate_parcels": [],
                        "skipped": skipped}
        else:
            # Re-read immediately before export. If the partner edited while
            # labels were uploading, import that late edit instead of
            # overwriting it with the earlier snapshot.
            latest_values = _dispatch_values(access, ids["sheet_id"])
            if latest_values != values:
                imported = _merge_import_results(
                    imported, import_partner_edits(conn, latest_values))
            values = latest_values
            preserve_codes = {
                item.get("parcel") for key in ("invalid", "conflicts")
                for item in imported.get(key) or [] if item.get("parcel")
            }
            exported = export_dispatch(
                access, ids["sheet_id"], conn, values,
                exclude_codes={item.get("parcel") for item in labels["failures"]},
                preserve_partner_codes=preserve_codes)
            # ensure_network_resources already formatted and verified protection
            # before any customer data was touched. Do not run a second mutable
            # formatting pass after export.
            protection = ids.get("protection") or {
                "mode": "unknown", "detail": "protection state was not returned"}
    finally:
        conn.close()
    if dry_run:
        protection = {"mode": "not_checked",
                      "detail": "dry run made no formatting or protection changes"}
    warnings = []
    if protection.get("mode") == "warning_only":
        warnings.append(protection["detail"])
    if protection.get("warning"):
        warnings.append(protection["warning"])
    return {"sheet_id": ids["sheet_id"], "import": imported,
            "labels": labels, "export": exported, "protection": protection,
            "warnings": warnings, "dry_run": bool(dry_run)}
