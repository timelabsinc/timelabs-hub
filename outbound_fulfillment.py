"""Outbound parcel and attributable order-cost accounting for Labs OS.

This module deliberately does not reuse ``shipments`` or ``tracking_code``.
Those describe supplier/inbound movement; the tables here describe parcels
leaving TimeLabs for a customer.  Functions accept an existing SQLite
connection so the HTTP service, Sheet reconciler, and tests share one set of
validation and accounting rules.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import os
import re
import sqlite3
import unicodedata


ROUTES = ("network21_surface", "external_pickup")
STATUSES = (
    "draft",
    "ready_to_pack",
    "packed",
    "pickup_scheduled",
    "handed_over",
    "in_transit",
    "delivered",
    "exception",
    "cancelled",
)
COST_TYPES = (
    "ledger_parts",
    "inbound_freight_customs_fx",
    "packaging",
    "payment_fee",
    "refund",
    "other",
)

# Bank-cost-inclusive rate already reviewed for Labs Ledger/supplier bills.
# Keeping it here gives the API and both Sheet views one accounting basis.
REVIEWED_USD_INR = Decimal("100")
REVIEWED_FX_BASIS_LABEL = "USD/INR 100 — LabsOS reviewed bank-cost rate"

MAX_PAISE = 100_000_000_000_00
MAX_LABEL_BYTES = 12 * 1024 * 1024
_LABEL_REL_RE = re.compile(
    r"^[1-9]\d*/shipping-labels/[A-Za-z0-9][A-Za-z0-9._-]{0,159}\.pdf$")


class OutboundError(Exception):
    status = 400


class NotFoundError(OutboundError):
    status = 404


class ConflictError(OutboundError):
    status = 409


class ValidationError(OutboundError):
    status = 400


def _now_sql():
    return "strftime('%Y-%m-%dT%H:%M:%fZ','now')"


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def ensure_schema(conn):
    """Install the additive outbound schema without enrolling old orders.

    The insert trigger is created only after the existing orders have gained
    their nullable tracking columns.  Consequently rows already present stay
    NULL/untracked, while every later insert is enrolled automatically.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        order_cols = _columns(conn, "orders")
        if not order_cols:
            raise RuntimeError("orders table is missing")
        if "outbound_tracking_started_at" not in order_cols:
            conn.execute(
                "ALTER TABLE orders ADD COLUMN outbound_tracking_started_at TEXT")
        if "outbound_costs_finalized_at" not in order_cols:
            conn.execute(
                "ALTER TABLE orders ADD COLUMN outbound_costs_finalized_at TEXT")
        if "shopify_collected_paise" not in order_cols:
            conn.execute(
                "ALTER TABLE orders ADD COLUMN shopify_collected_paise INTEGER")
        if "shopify_cancelled_at" not in order_cols:
            conn.execute(
                "ALTER TABLE orders ADD COLUMN shopify_cancelled_at TEXT")

        conn.execute("""CREATE TABLE IF NOT EXISTS outbound_parcels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            parcel_code TEXT NOT NULL UNIQUE,
            name_tag TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK(status IN ('draft','ready_to_pack','packed',
                    'pickup_scheduled','handed_over','in_transit','delivered',
                    'exception','cancelled')),
            route TEXT NOT NULL
                CHECK(route IN ('network21_surface','external_pickup')),
            carrier TEXT,
            label_local_path TEXT,
            label_filename TEXT,
            label_size_bytes INTEGER,
            label_sha256 TEXT,
            label_uploaded_at TEXT,
            label_uploaded_by TEXT,
            label_drive_id TEXT,
            label_drive_url TEXT,
            tracking_id TEXT,
            partner_cost_paise INTEGER NOT NULL DEFAULT 0
                CHECK(partner_cost_paise >= 0),
            partner_cost_paid_paise INTEGER NOT NULL DEFAULT 0
                CHECK(partner_cost_paid_paise >= 0),
            partner_cost_paid_at TEXT,
            carrier_cost_paise INTEGER NOT NULL DEFAULT 0
                CHECK(carrier_cost_paise >= 0),
            carrier_cost_paid_paise INTEGER NOT NULL DEFAULT 0
                CHECK(carrier_cost_paid_paise >= 0),
            carrier_cost_paid_at TEXT,
            partner_note TEXT,
            sheet_snapshot_status TEXT,
            sheet_snapshot_tracking_id TEXT,
            sheet_snapshot_partner_cost_paise INTEGER,
            sheet_snapshot_partner_note TEXT,
            sheet_synced_at TEXT,
            ready_at TEXT,
            created_at TEXT NOT NULL DEFAULT
                (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT
                (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            created_by TEXT,
            updated_by TEXT,
            revision INTEGER NOT NULL DEFAULT 1
        )""")
        # Be tolerant of an earlier partial staging migration.  These are all
        # additive metadata columns; constrained core columns are in CREATE.
        parcel_columns = {
            "label_filename": "TEXT",
            "label_size_bytes": "INTEGER",
            "label_sha256": "TEXT",
            "label_uploaded_at": "TEXT",
            "label_uploaded_by": "TEXT",
            "label_drive_id": "TEXT",
            "label_drive_url": "TEXT",
            "partner_cost_paid_paise": "INTEGER NOT NULL DEFAULT 0",
            "partner_cost_paid_at": "TEXT",
            "carrier_cost_paise": "INTEGER NOT NULL DEFAULT 0",
            "carrier_cost_paid_paise": "INTEGER NOT NULL DEFAULT 0",
            "carrier_cost_paid_at": "TEXT",
            "sheet_snapshot_status": "TEXT",
            "sheet_snapshot_tracking_id": "TEXT",
            "sheet_snapshot_partner_cost_paise": "INTEGER",
            "sheet_snapshot_partner_note": "TEXT",
            "sheet_synced_at": "TEXT",
            "ready_at": "TEXT",
            "created_by": "TEXT",
            "updated_by": "TEXT",
            "revision": "INTEGER NOT NULL DEFAULT 1",
        }
        have = _columns(conn, "outbound_parcels")
        for name, declaration in parcel_columns.items():
            if name not in have:
                conn.execute(
                    f"ALTER TABLE outbound_parcels ADD COLUMN {name} {declaration}")

        conn.execute("""CREATE TABLE IF NOT EXISTS outbound_parcel_orders (
            parcel_id INTEGER NOT NULL REFERENCES outbound_parcels(id)
                ON DELETE RESTRICT,
            order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
            created_at TEXT NOT NULL DEFAULT
                (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            PRIMARY KEY(parcel_id, order_id)
        )""")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_outbound_parcel_orders_order "
            "ON outbound_parcel_orders(order_id, parcel_id)")
        conn.execute("""CREATE TABLE IF NOT EXISTS order_direct_costs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
            cost_type TEXT NOT NULL CHECK(cost_type IN (
                'ledger_parts','inbound_freight_customs_fx','packaging',
                'payment_fee','refund','other')),
            description TEXT,
            incurred_paise INTEGER NOT NULL DEFAULT 0 CHECK(incurred_paise >= 0),
            paid_paise INTEGER NOT NULL DEFAULT 0 CHECK(paid_paise >= 0),
            created_at TEXT NOT NULL DEFAULT
                (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT
                (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            created_by TEXT,
            updated_by TEXT,
            revision INTEGER NOT NULL DEFAULT 1
        )""")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_order_direct_costs_order "
            "ON order_direct_costs(order_id, id)")
        conn.execute("""CREATE TABLE IF NOT EXISTS outbound_parcel_code_seq (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            next_value INTEGER NOT NULL CHECK(next_value > 0)
        )""")
        conn.execute(
            "INSERT OR IGNORE INTO outbound_parcel_code_seq "
            "(singleton, next_value) VALUES (1, 1)")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS
            trg_orders_outbound_track_new
            AFTER INSERT ON orders
            WHEN NEW.outbound_tracking_started_at IS NULL
            BEGIN
                UPDATE orders
                SET outbound_tracking_started_at =
                    strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE id=NEW.id;
            END
        """)
        conn.execute("DROP TRIGGER IF EXISTS trg_orders_outbound_reopen_profit_basis")
        conn.execute("""CREATE TRIGGER
            trg_orders_outbound_reopen_profit_basis
            AFTER UPDATE OF price_inr, quantity, sale_total_paise,
                supplier_cost, supplier_cost_ccy, financial_status,
                shopify_order_id, shopify_cancelled_at, status, is_stock ON orders
            WHEN OLD.outbound_costs_finalized_at IS NOT NULL AND (
                OLD.price_inr IS NOT NEW.price_inr OR
                OLD.quantity IS NOT NEW.quantity OR
                OLD.sale_total_paise IS NOT NEW.sale_total_paise OR
                OLD.supplier_cost IS NOT NEW.supplier_cost OR
                OLD.supplier_cost_ccy IS NOT NEW.supplier_cost_ccy OR
                OLD.financial_status IS NOT NEW.financial_status OR
                OLD.shopify_order_id IS NOT NEW.shopify_order_id OR
                OLD.shopify_cancelled_at IS NOT NEW.shopify_cancelled_at OR
                OLD.status IS NOT NEW.status OR
                OLD.is_stock IS NOT NEW.is_stock)
            BEGIN
                UPDATE orders SET outbound_costs_finalized_at=NULL
                WHERE id=NEW.id;
                INSERT INTO order_events (order_id,actor,kind,detail)
                VALUES (NEW.id,'system','outbound_finalize',
                    'outbound costs reopened because the profit basis changed');
            END
        """)
        conn.execute("DROP TRIGGER IF EXISTS trg_outbound_parcel_cost_reopen")
        conn.execute("""CREATE TRIGGER
            trg_outbound_parcel_cost_reopen
            AFTER UPDATE OF partner_cost_paise, carrier_cost_paise
                ON outbound_parcels
            WHEN OLD.partner_cost_paise IS NOT NEW.partner_cost_paise OR
                OLD.carrier_cost_paise IS NOT NEW.carrier_cost_paise
            BEGIN
                UPDATE orders SET outbound_costs_finalized_at=NULL
                WHERE id IN (SELECT order_id FROM outbound_parcel_orders
                             WHERE parcel_id=NEW.id);
            END
        """)
        conn.execute("DROP TRIGGER IF EXISTS trg_orders_outbound_sheet_dirty")
        conn.execute("""CREATE TRIGGER trg_orders_outbound_sheet_dirty
            AFTER UPDATE OF order_no, customer_name, customer_phone,
                customer_email, address, city, state, pincode ON orders
            WHEN OLD.order_no IS NOT NEW.order_no OR
                OLD.customer_name IS NOT NEW.customer_name OR
                OLD.customer_phone IS NOT NEW.customer_phone OR
                OLD.customer_email IS NOT NEW.customer_email OR
                OLD.address IS NOT NEW.address OR
                OLD.city IS NOT NEW.city OR
                OLD.state IS NOT NEW.state OR
                OLD.pincode IS NOT NEW.pincode
            BEGIN
                UPDATE outbound_parcels SET sheet_synced_at=NULL,
                    updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
                    updated_by='linked-order-change', revision=revision+1
                WHERE id IN (SELECT parcel_id FROM outbound_parcel_orders
                             WHERE order_id=NEW.id);
            END
        """)
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def parse_paise(value, field, *, default=None):
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is not None:
            return default
        raise ValidationError(f"{field} is required")
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a whole number of paise")
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{field} must be a whole number of paise")
    if not amount.is_finite() or amount != amount.to_integral_value():
        raise ValidationError(f"{field} must be a whole number of paise")
    amount = int(amount)
    if amount < 0 or amount > MAX_PAISE:
        raise ValidationError(f"{field} is outside the allowed range")
    return amount


def _clean_ids(raw_ids):
    if not isinstance(raw_ids, list):
        raise ValidationError("order_ids must be a list")
    ids = []
    for raw in raw_ids:
        if isinstance(raw, bool):
            raise ValidationError("order_ids contains an invalid order")
        try:
            oid = int(raw)
        except (TypeError, ValueError):
            raise ValidationError("order_ids contains an invalid order")
        if oid <= 0:
            raise ValidationError("order_ids contains an invalid order")
        if oid not in ids:
            ids.append(oid)
    if not ids:
        raise ValidationError("link at least one order")
    return sorted(ids)


def _norm_text(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    return re.sub(r"[^\w]+", "", text, flags=re.UNICODE)


def _norm_phone(value):
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-10:] if len(digits) >= 10 else digits


def _destination_key(row):
    return (
        _norm_text(row["customer_name"]),
        _norm_phone(row["customer_phone"]),
        _norm_text(full_address(row)),
        _norm_text(row["pincode"]),
    )


def _row_value(row, key):
    try:
        return row[key]
    except (IndexError, KeyError, TypeError):
        getter = getattr(row, "get", None)
        return getter(key) if getter else None


def _contains_address_component(text, component):
    def words(value):
        normalized = unicodedata.normalize(
            "NFKC", str(value or "")).casefold().strip()
        return " ".join(re.sub(
            r"[^\w]+", " ", normalized, flags=re.UNICODE).split())

    haystack, needle = words(text), words(component)
    return bool(needle and f" {needle} " in f" {haystack} ")


def full_address(row):
    """Build the customer-facing address without silently dropping city/state.

    Older rows sometimes already contain city or state in ``address``.  Keep
    that text intact and append only missing components so the partner sees a
    complete, readable address rather than duplicated locality names.
    """
    address = str(_row_value(row, "address") or "").strip()
    parts = [address] if address else []
    for key in ("city", "state"):
        value = str(_row_value(row, key) or "").strip()
        current = ", ".join(parts)
        if value and not _contains_address_component(current, value):
            parts.append(value)
    return ", ".join(parts)


def _non_sale_reason(row):
    if bool(_row_value(row, "is_stock") or 0):
        return "stock build has no customer sale"
    if (_row_value(row, "shopify_cancelled_at")
            or str(_row_value(row, "status") or "").strip().lower()
            == "cancelled"):
        return "cancelled order has no sale revenue"
    financial = str(
        _row_value(row, "financial_status") or "").strip().lower()
    if financial in ("refunded", "voided"):
        return f"{financial} order has no retained sale revenue"
    return None


def _refund_is_in_revenue_basis(row):
    """Whether another refund cost would subtract the same money twice."""
    financial = str(
        _row_value(row, "financial_status") or "").strip().lower()
    return bool(
        _row_value(row, "sale_total_paise") is not None
        or financial in ("refunded", "voided")
        or _row_value(row, "shopify_cancelled_at")
        or str(_row_value(row, "status") or "").strip().lower() == "cancelled"
        or (_row_value(row, "shopify_order_id")
            and financial == "partially_refunded")
    )


def validate_dispatch_orders(rows, *, require_complete=False):
    """Validate that one parcel maps to one usable customer destination.

    Shared by LabsOS writes and the Sheet exporter so a later order-address
    correction cannot turn an already-linked parcel into a mixed-recipient
    partner row.
    """
    rows = list(rows or [])
    if not rows:
        raise ValidationError("parcel has no linked order")
    if len({_destination_key(row) for row in rows}) != 1:
        raise ValidationError(
            "Orders in one parcel must have the same recipient, phone, address, "
            "and pincode. Create separate parcels for different destinations.")
    emails = {
        str(row["customer_email"] or "").strip().casefold()
        for row in rows if str(row["customer_email"] or "").strip()
    }
    if len(emails) > 1:
        raise ValidationError(
            "Orders in one parcel must not have conflicting customer emails.")
    if require_complete:
        _validate_ready_destination(rows)
    return True


def _orders_for_linking(conn, order_ids):
    marks = ",".join("?" for _ in order_ids)
    rows = conn.execute(
        "SELECT id, order_no, customer_name, customer_phone, customer_email, "
        "address, city, state, pincode "
        f"FROM orders WHERE id IN ({marks}) AND COALESCE(local_hidden,0)=0",
        tuple(order_ids),
    ).fetchall()
    by_id = {int(row["id"]): row for row in rows}
    missing = [oid for oid in order_ids if oid not in by_id]
    if missing:
        raise NotFoundError("one or more linked orders do not exist")
    ordered = [by_id[oid] for oid in order_ids]
    validate_dispatch_orders(ordered)
    return ordered


def _validate_ready_destination(rows):
    labels = (
        ("customer_name", "recipient name"),
        ("customer_phone", "phone"),
        ("address", "full address"),
        ("pincode", "pincode"),
    )
    missing = []
    for key, label in labels:
        if not str(rows[0][key] or "").strip():
            missing.append(label)
    if missing:
        raise ValidationError(
            "Cannot mark ready: missing " + ", ".join(missing) + ".")


def _audit(conn, order_ids, kind, detail, actor):
    # detail intentionally excludes recipient data, name tags and note text.
    for oid in order_ids:
        conn.execute(
            "INSERT INTO order_events (order_id, actor, kind, detail) "
            "VALUES (?,?,?,?)", (oid, actor, kind, str(detail or "")[:400]))


def _enrol(conn, order_ids, *, reopen=False):
    marks = ",".join("?" for _ in order_ids)
    assignments = (
        "outbound_tracking_started_at=COALESCE(outbound_tracking_started_at, "
        + _now_sql() + ")")
    if reopen:
        assignments += ", outbound_costs_finalized_at=NULL"
    conn.execute(
        f"UPDATE orders SET {assignments} WHERE id IN ({marks})", tuple(order_ids))


def _next_code(conn):
    row = conn.execute(
        "SELECT next_value FROM outbound_parcel_code_seq WHERE singleton=1"
    ).fetchone()
    value = int(row[0])
    conn.execute(
        "UPDATE outbound_parcel_code_seq SET next_value=? WHERE singleton=1",
        (value + 1,))
    return f"TL-P{value:06d}"


def create_parcel(conn, *, order_ids, route, actor, name_tag="", status="draft",
                  carrier="", tracking_id="", partner_note=""):
    order_ids = _clean_ids(order_ids)
    route = str(route or "").strip()
    if route not in ROUTES:
        raise ValidationError("route must be network21_surface or external_pickup")
    status = str(status or "draft").strip()
    if status not in ("draft", "ready_to_pack"):
        raise ValidationError("a new parcel can only start draft or ready to pack")
    if status == "ready_to_pack" and route != "network21_surface":
        raise ValidationError(
            "External pickup must start as draft so its label can be uploaded first.")
    conn.execute("BEGIN IMMEDIATE")
    try:
        orders = _orders_for_linking(conn, order_ids)
        tag = str(name_tag or "").strip()[:160]
        if status == "ready_to_pack":
            _validate_ready_destination(orders)
            if not tag:
                raise ValidationError(
                    "Cannot mark ready: a physical name tag is required.")
        code = _next_code(conn)
        cur = conn.execute(
            "INSERT INTO outbound_parcels "
            "(parcel_code,name_tag,status,route,carrier,tracking_id,partner_note,"
            "ready_at,created_by,updated_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (code, tag, status, route, str(carrier or "").strip()[:120] or None,
             str(tracking_id or "").strip()[:160] or None,
             str(partner_note or "").strip()[:1000] or None,
             "__NOW__" if status == "ready_to_pack" else None, actor, actor))
        parcel_id = cur.lastrowid
        if status == "ready_to_pack":
            conn.execute(
                "UPDATE outbound_parcels SET ready_at=" + _now_sql()
                + " WHERE id=?", (parcel_id,))
        conn.executemany(
            "INSERT INTO outbound_parcel_orders (parcel_id,order_id) VALUES (?,?)",
            [(parcel_id, oid) for oid in order_ids])
        _enrol(conn, order_ids, reopen=True)
        _audit(conn, order_ids, "outbound_parcel",
               f"parcel {code} created as {status} ({route})", actor)
        conn.commit()
        return parcel_id
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


STATUS_TRANSITIONS = {
    "draft": {"ready_to_pack", "cancelled"},
    "ready_to_pack": {"packed", "exception", "cancelled"},
    "packed": {"pickup_scheduled", "handed_over", "in_transit", "exception",
               "cancelled"},
    "pickup_scheduled": {"handed_over", "exception", "cancelled"},
    "handed_over": {"in_transit", "exception"},
    "in_transit": {"delivered", "exception"},
    "exception": {"in_transit", "delivered", "cancelled"},
    "delivered": set(),
    "cancelled": set(),
}


def allowed_transitions(status, route):
    allowed = set(STATUS_TRANSITIONS.get(status, set()))
    if status == "packed" and route == "external_pickup":
        allowed.discard("in_transit")
    return [candidate for candidate in STATUSES if candidate in allowed]


def _parcel_order_ids(conn, parcel_id):
    return [int(row[0]) for row in conn.execute(
        "SELECT order_id FROM outbound_parcel_orders WHERE parcel_id=? "
        "ORDER BY order_id", (parcel_id,))]


def _has_valid_label_record(row):
    try:
        size = int(row["label_size_bytes"] or 0)
    except (TypeError, ValueError):
        return False
    return bool(
        _LABEL_REL_RE.fullmatch(str(row["label_local_path"] or ""))
        and 5 < size <= MAX_LABEL_BYTES
        and re.fullmatch(r"[0-9a-fA-F]{64}", str(row["label_sha256"] or "")))


def update_parcel(conn, parcel_id, changes, actor, *, expected_updated_at=None,
                  expected_revision=None, allow_financial=False):
    try:
        parcel_id = int(parcel_id)
    except (TypeError, ValueError):
        raise ValidationError("a parcel id is required")
    allowed = {
        "name_tag", "status", "route", "carrier", "tracking_id", "partner_note",
        "order_ids",
    }
    financial = {
        "partner_cost_paise", "partner_cost_paid_paise",
        "carrier_cost_paise", "carrier_cost_paid_paise",
    }
    unknown = set(changes) - allowed - financial
    if unknown:
        raise ValidationError("unsupported parcel field: " + sorted(unknown)[0])
    if set(changes) & financial and not allow_financial:
        raise ValidationError("admin access is required for parcel costs")

    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT * FROM outbound_parcels WHERE id=?", (parcel_id,)).fetchone()
        if not row:
            raise NotFoundError("no such parcel")
        if expected_updated_at and str(row["updated_at"]) != str(expected_updated_at):
            raise ConflictError("Parcel changed in another view. Refresh and try again.")
        if expected_revision is not None and int(row["revision"]) != int(expected_revision):
            raise ConflictError("Parcel changed in another view. Refresh and try again.")
        old_order_ids = _parcel_order_ids(conn, parcel_id)
        order_ids = (_clean_ids(changes["order_ids"])
                     if "order_ids" in changes else old_order_ids)
        orders = _orders_for_linking(conn, order_ids)
        old_status = str(row["status"])
        new_status = str(changes.get("status", old_status) or "").strip()
        route = str(changes.get("route", row["route"]) or "").strip()
        if route not in ROUTES:
            raise ValidationError("route must be network21_surface or external_pickup")
        if old_status != "draft" and route != row["route"]:
            raise ConflictError("The route can only change while a parcel is draft.")
        if old_status != "draft" and order_ids != old_order_ids:
            raise ConflictError("Linked orders can only change while a parcel is draft.")
        if new_status not in STATUSES:
            raise ValidationError("unrecognised outbound status")
        if (new_status != old_status
                and new_status not in STATUS_TRANSITIONS[old_status]):
            raise ConflictError(
                f"Parcel status cannot move from {old_status} to {new_status}.")
        if (old_status == "packed" and new_status == "in_transit"
                and route != "network21_surface"):
            raise ConflictError(
                "External pickup must be scheduled or handed over before transit.")
        prospective_carrier = str(
            changes.get("carrier", row["carrier"]) or "").strip()
        prospective_name_tag = str(
            changes.get("name_tag", row["name_tag"]) or "").strip()
        if new_status == "ready_to_pack" and old_status != new_status:
            _validate_ready_destination(orders)
            if route == "external_pickup" and not _has_valid_label_record(row):
                raise ValidationError(
                    "External pickup needs an uploaded shipping-label PDF before it "
                    "can be marked ready to pack.")
        if (route == "external_pickup"
                and new_status not in ("draft", "cancelled")
                and not prospective_carrier):
            raise ValidationError(
                "An active external-pickup parcel must keep its carrier.")
        if (new_status not in ("draft", "cancelled")
                and not prospective_name_tag):
            raise ValidationError(
                "An active outbound parcel must keep its physical name tag.")

        fields = {}
        if "name_tag" in changes:
            fields["name_tag"] = prospective_name_tag[:160]
        for key, limit in (("carrier", 120), ("tracking_id", 160),
                           ("partner_note", 1000)):
            if key in changes:
                fields[key] = str(changes[key] or "").strip()[:limit] or None
        if "status" in changes:
            fields["status"] = new_status
        if "route" in changes:
            fields["route"] = route

        # Parse the full prospective financial state before validating it.
        # Iterating the input keys and validating one-by-one made a request
        # that raised incurred and paid together depend on set iteration order.
        parsed_financial = {
            key: parse_paise(changes[key], key, default=0)
            for key in financial if key in changes
        }
        cost_changed = any(
            int(row[key] or 0) != value
            for key, value in parsed_financial.items())
        profit_cost_changed = any(
            key in parsed_financial and int(row[key] or 0) != parsed_financial[key]
            for key in ("partner_cost_paise", "carrier_cost_paise"))
        for base in ("partner", "carrier"):
            incurred_key = f"{base}_cost_paise"
            paid_key = f"{base}_cost_paid_paise"
            prospective_incurred = parsed_financial.get(
                incurred_key, int(row[incurred_key] or 0))
            prospective_paid = parsed_financial.get(
                paid_key, int(row[paid_key] or 0))
            if prospective_paid > prospective_incurred:
                raise ValidationError(f"{base} paid cost cannot exceed incurred cost")
        fields.update(parsed_financial)
        for base in ("partner", "carrier"):
            paid_key = f"{base}_cost_paid_paise"
            if (paid_key in parsed_financial
                    and int(row[paid_key] or 0) != parsed_financial[paid_key]):
                fields[f"{base}_cost_paid_at"] = (
                    None if parsed_financial[paid_key] == 0 else "__NOW__")

        dispatch_visible = {
            "name_tag", "status", "route", "carrier", "tracking_id",
            "partner_cost_paise", "partner_note",
        }
        sheet_dirty = (order_ids != old_order_ids or any(
            key in fields and fields[key] != "__NOW__"
            and row[key] != fields[key] for key in dispatch_visible))
        if sheet_dirty:
            fields["sheet_synced_at"] = None
        # A Save containing unchanged values is a no-op: it neither bumps the
        # optimistic revision nor makes a confirmed Sheet export look stale.
        fields = {
            key: value for key, value in fields.items()
            if value == "__NOW__" or row[key] != value
        }

        if order_ids != old_order_ids:
            conn.execute(
                "DELETE FROM outbound_parcel_orders WHERE parcel_id=?", (parcel_id,))
            conn.executemany(
                "INSERT INTO outbound_parcel_orders (parcel_id,order_id) VALUES (?,?)",
                [(parcel_id, oid) for oid in order_ids])
        if new_status == "ready_to_pack" and old_status != new_status and not row["ready_at"]:
            fields["ready_at"] = "__NOW__"

        if fields or order_ids != old_order_ids:
            sets, values = [], []
            for key, value in fields.items():
                if value == "__NOW__":
                    sets.append(f"{key}={_now_sql()}")
                else:
                    sets.append(f"{key}=?")
                    values.append(value)
            sets.extend([
                f"updated_at={_now_sql()}",
                "updated_by=?",
                "revision=revision+1",
            ])
            values.extend([actor, parcel_id])
            conn.execute(
                "UPDATE outbound_parcels SET " + ",".join(sets) + " WHERE id=?",
                tuple(values))
        affected = sorted(set(old_order_ids) | set(order_ids))
        _enrol(conn, affected, reopen=(profit_cost_changed
                                      or order_ids != old_order_ids))
        if new_status != old_status:
            _audit(conn, order_ids, "outbound_parcel",
                   f"parcel {row['parcel_code']} status {old_status} -> {new_status}",
                   actor)
        elif fields or order_ids != old_order_ids:
            kinds = []
            if cost_changed:
                kinds.append("cost")
            if order_ids != old_order_ids:
                kinds.append("linked orders")
            if "partner_note" in changes:
                kinds.append("partner note")
            _audit(conn, affected, "outbound_parcel",
                   f"parcel {row['parcel_code']} updated"
                   + (": " + ", ".join(kinds) if kinds else ""), actor)
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def upsert_direct_cost(conn, *, order_id, cost_type, description,
                       incurred_paise, paid_paise, actor, cost_id=None,
                       expected_updated_at=None, expected_revision=None):
    try:
        order_id = int(order_id)
    except (TypeError, ValueError):
        raise ValidationError("an order id is required")
    cost_type = str(cost_type or "").strip()
    if cost_type not in COST_TYPES:
        raise ValidationError("unrecognised direct cost type")
    incurred = parse_paise(incurred_paise, "incurred_paise", default=0)
    paid = parse_paise(paid_paise, "paid_paise", default=0)
    if paid > incurred:
        raise ValidationError("paid cost cannot exceed incurred cost")
    description = str(description or "").strip()[:500] or None

    conn.execute("BEGIN IMMEDIATE")
    try:
        order = conn.execute(
            "SELECT id, order_no, shopify_order_id, financial_status, "
            "sale_total_paise, shopify_cancelled_at, status, is_stock "
            "FROM orders WHERE id=? AND COALESCE(local_hidden,0)=0",
            (order_id,)).fetchone()
        if not order:
            raise NotFoundError("no such order")
        # Shopify net payments, explicit final-sale overrides, and non-sale
        # cancellation/refund states already reduce the revenue basis. Charging
        # the same refund again as a direct cost would understate profit twice.
        refund_already_in_revenue = _refund_is_in_revenue_basis(order)
        if cost_type == "refund" and refund_already_in_revenue:
            raise ValidationError(
                "This order's effective final sale value is already the net revenue "
                "basis; record the refund there, not again as a direct cost.")
        profit_cost_changed = True
        if cost_id not in (None, "", 0):
            try:
                cost_id = int(cost_id)
            except (TypeError, ValueError):
                raise ValidationError("invalid direct cost id")
            current = conn.execute(
                "SELECT * FROM order_direct_costs WHERE id=? AND order_id=?",
                (cost_id, order_id)).fetchone()
            if not current:
                raise NotFoundError("no such direct cost")
            if (expected_updated_at
                    and str(current["updated_at"]) != str(expected_updated_at)):
                raise ConflictError(
                    "Cost changed in another view. Refresh and try again.")
            if (expected_revision is not None
                    and int(current["revision"]) != int(expected_revision)):
                raise ConflictError(
                    "Cost changed in another view. Refresh and try again.")
            profit_cost_changed = (
                str(current["cost_type"]) != cost_type
                or int(current["incurred_paise"] or 0) != incurred)
            conn.execute(
                "UPDATE order_direct_costs SET cost_type=?,description=?,"
                "incurred_paise=?,paid_paise=?,updated_at=" + _now_sql()
                + ",updated_by=?,revision=revision+1 WHERE id=?",
                (cost_type, description, incurred, paid, actor, cost_id))
            action = "updated"
        else:
            cur = conn.execute(
                "INSERT INTO order_direct_costs "
                "(order_id,cost_type,description,incurred_paise,paid_paise,"
                "created_by,updated_by) VALUES (?,?,?,?,?,?,?)",
                (order_id, cost_type, description, incurred, paid, actor, actor))
            cost_id = cur.lastrowid
            action = "added"
        _enrol(conn, [order_id], reopen=profit_cost_changed)
        _audit(conn, [order_id], "outbound_cost",
               f"{cost_type} direct cost {action}", actor)
        conn.commit()
        return cost_id
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def _money_to_paise(value, currency, fx_rates):
    if value is None:
        return None, None
    currency = str(currency or "INR").strip().upper()
    if currency == "INR":
        rate = Decimal("1")
    else:
        raw_rate = (fx_rates or {}).get(currency)
        if raw_rate is None:
            return None, f"missing FX rate for {currency} supplier cost"
        try:
            rate = Decimal(str(raw_rate))
        except InvalidOperation:
            return None, f"invalid FX rate for {currency} supplier cost"
        if not rate.is_finite() or rate <= 0:
            return None, f"invalid FX rate for {currency} supplier cost"
    try:
        amount = Decimal(str(value)) * rate * Decimal("100")
    except InvalidOperation:
        return None, "invalid supplier cost"
    if not amount.is_finite() or amount < 0:
        return None, "invalid supplier cost"
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)), None


def money_to_paise(value, currency, fx_rates=None):
    """Public, reviewed conversion used by every operational finance view."""
    rates = {"USD": REVIEWED_USD_INR}
    rates.update(fx_rates or {})
    return _money_to_paise(value, currency, rates)


def _allocated(amount, order_ids, order_id):
    if not order_ids:
        return 0
    base, remainder = divmod(max(0, int(amount or 0)), len(order_ids))
    return base + (1 if order_ids.index(order_id) < remainder else 0)


def allocate_shared_cost(amount_paise, order_ids, order_id):
    """Deterministically split one parcel cost without losing remainder paise."""
    ids = sorted({int(value) for value in order_ids})
    target = int(order_id)
    if target not in ids:
        raise ValidationError("order is not linked to this parcel")
    return _allocated(amount_paise, ids, target)


def _summary_rows(conn, order_id=None, *, fx_rates=None):
    args = []
    where = "WHERE COALESCE(o.local_hidden,0)=0"
    if order_id is not None:
        where += " AND o.id=?"
        args.append(int(order_id))
    else:
        where += " AND o.outbound_tracking_started_at IS NOT NULL"
    rows = conn.execute(
        "SELECT o.id,o.order_no,o.price_inr,o.quantity,o.sale_total_paise,"
        "o.shopify_collected_paise,"
        "o.supplier_cost,o.supplier_cost_ccy,o.bill_id,o.shopify_order_id,"
        "o.financial_status,o.shopify_cancelled_at,o.status,o.is_stock,"
        "o.outbound_tracking_started_at,"
        "o.outbound_costs_finalized_at FROM orders o " + where + " ORDER BY o.id DESC",
        tuple(args)).fetchall()
    if not rows:
        return []
    order_ids = [int(row["id"]) for row in rows]
    marks = ",".join("?" for _ in order_ids)

    receipts = {oid: 0 for oid in order_ids}
    for row in conn.execute(
            "SELECT order_id,COALESCE(SUM(amount_paise),0) AS amount "
            f"FROM order_customer_receipts WHERE order_id IN ({marks}) "
            "GROUP BY order_id", tuple(order_ids)):
        receipts[int(row["order_id"])] = int(row["amount"] or 0)

    direct = {oid: [] for oid in order_ids}
    for row in conn.execute(
            "SELECT id,order_id,cost_type,description,incurred_paise,paid_paise,"
            "created_at,updated_at,revision FROM order_direct_costs "
            f"WHERE order_id IN ({marks}) ORDER BY id", tuple(order_ids)):
        direct[int(row["order_id"])].append(dict(row))

    links_by_order = {oid: [] for oid in order_ids}
    parcel_orders = {}
    parcel_ids = []
    for link in conn.execute(
            "SELECT po.parcel_id,po.order_id FROM outbound_parcel_orders po "
            f"WHERE po.order_id IN ({marks}) ORDER BY po.parcel_id,po.order_id",
            tuple(order_ids)):
        pid, oid = int(link["parcel_id"]), int(link["order_id"])
        links_by_order[oid].append(pid)
        if pid not in parcel_ids:
            parcel_ids.append(pid)
    if parcel_ids:
        pmarks = ",".join("?" for _ in parcel_ids)
        for link in conn.execute(
                "SELECT parcel_id,order_id FROM outbound_parcel_orders "
                f"WHERE parcel_id IN ({pmarks}) ORDER BY parcel_id,order_id",
                tuple(parcel_ids)):
            parcel_orders.setdefault(int(link["parcel_id"]), []).append(
                int(link["order_id"]))
        parcels = {int(row["id"]): dict(row) for row in conn.execute(
            "SELECT id,parcel_code,status,partner_cost_paise,"
            "partner_cost_paid_paise,carrier_cost_paise,carrier_cost_paid_paise "
            f"FROM outbound_parcels WHERE id IN ({pmarks})", tuple(parcel_ids))}
    else:
        parcels = {}

    bill_ids = sorted({int(row["bill_id"]) for row in rows if row["bill_id"]})
    bill_payment_ratios = {}
    if bill_ids:
        bmarks = ",".join("?" for _ in bill_ids)
        bills = {int(row["id"]): row for row in conn.execute(
            "SELECT id,status,total,currency FROM supplier_bills "
            f"WHERE id IN ({bmarks})", tuple(bill_ids))}
        payments = {bid: 0 for bid in bill_ids}
        payments_convertible = {bid: True for bid in bill_ids}
        for payment in conn.execute(
                "SELECT bill_id,amount,currency FROM supplier_payments "
                f"WHERE bill_id IN ({bmarks})", tuple(bill_ids)):
            amount, missing = _money_to_paise(
                payment["amount"], payment["currency"], fx_rates)
            if missing is None:
                payments[int(payment["bill_id"])] += int(amount or 0)
            else:
                payments_convertible[int(payment["bill_id"])] = False
        for bid, bill in bills.items():
            total, missing = _money_to_paise(
                bill["total"], bill["currency"], fx_rates)
            if (missing is not None or bill["status"] != "acknowledged"
                    or not payments_convertible.get(bid, False)):
                continue
            if int(total or 0) == 0:
                bill_payment_ratios[bid] = Decimal("0")
            else:
                bill_payment_ratios[bid] = min(
                    Decimal("1"),
                    Decimal(payments.get(bid, 0)) / Decimal(int(total)))

    output = []
    for row in rows:
        oid = int(row["id"])
        qty = max(1, int(row["quantity"] or 1))
        financial = str(row["financial_status"] or "").strip().lower()
        net_refund_basis = bool(
            row["shopify_order_id"]
            and financial in ("partially_refunded", "refunded"))
        price_revenue = (
            _money_to_paise(row["price_inr"], "INR", {})[0] * qty
            if row["price_inr"] is not None else None)
        # Once Shopify has reconciled a refund, price_inr × quantity is the
        # synced refund-adjusted sale value. A manual sale_total_paise may be
        # older than that refund, so it must not regain precedence and
        # manufacture profit. Fully refunded rows are set to zero below.
        revenue = (price_revenue if net_refund_basis else
                   (int(row["sale_total_paise"])
                    if row["sale_total_paise"] is not None else price_revenue))
        is_stock = bool(row["is_stock"] or 0)
        non_sale_reason = _non_sale_reason(row)
        if is_stock:
            # An unsold stock build is inventory. Treating its placeholder
            # price as revenue would manufacture profit before a customer
            # exists, so keep the profit basis deliberately incomplete.
            revenue = None
        elif non_sale_reason:
            revenue = 0
        is_sale = non_sale_reason is None
        refund_already_in_revenue = _refund_is_in_revenue_basis(row)
        locally_allocated = receipts.get(oid, 0)
        exact_shopify_collection = (
            max(0, int(row["shopify_collected_paise"]))
            if row["shopify_order_id"]
            and row["shopify_collected_paise"] is not None else None)
        # Never infer historical cash from a coarse financial-status label.
        # A NULL exact value means Shopify has not supplied this new field for
        # the row yet; local receipt allocation remains visible separately but
        # cannot prove the customer's complete Shopify payment total.
        if row["shopify_order_id"]:
            collected = exact_shopify_collection
            collection_known = exact_shopify_collection is not None
            collection_source = (
                "shopify_net_payment" if collection_known
                else "shopify_net_payment_missing")
            allocation_pending = (
                locally_allocated != exact_shopify_collection
                if collection_known else None)
        else:
            collected = locally_allocated
            collection_known = True
            collection_source = "local_receipts"
            allocation_pending = False
        missing_basis = []
        if is_stock:
            missing_basis.append(non_sale_reason)
        supplier_unit, missing_fx = _money_to_paise(
            row["supplier_cost"], row["supplier_cost_ccy"] or "INR", fx_rates)
        if row["supplier_cost"] is None:
            supplier_incurred = None
            missing_basis.append("supplier cost is not set")
        elif missing_fx:
            supplier_incurred = None
            missing_basis.append(missing_fx)
        else:
            supplier_incurred = int(supplier_unit or 0) * qty
        payment_ratio = (bill_payment_ratios.get(int(row["bill_id"]))
                         if row["bill_id"] else None)
        supplier_paid_known = bool(
            supplier_incurred == 0 or (
                payment_ratio is not None and supplier_incurred is not None))
        supplier_paid = 0
        if supplier_paid_known and supplier_incurred:
            supplier_paid = min(
                int(supplier_incurred),
                int((Decimal(int(supplier_incurred)) * payment_ratio).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP)))
        # A legacy/manual refund row may predate the guard in
        # upsert_direct_cost. Shopify's refunded orders already use netPayment
        # as revenue, so exclude such rows from profit rather than counting the
        # same refund twice; retain the row and return a visible warning.
        excluded_refunds = [
            cost for cost in direct[oid]
            if refund_already_in_revenue and cost["cost_type"] == "refund"]
        for cost in direct[oid]:
            cost["excluded_from_profit"] = cost in excluded_refunds
        accounting_costs = [cost for cost in direct[oid]
                            if cost not in excluded_refunds]
        direct_incurred = sum(int(cost["incurred_paise"] or 0)
                              for cost in accounting_costs)
        direct_paid = sum(int(cost["paid_paise"] or 0)
                          for cost in accounting_costs)
        outbound_incurred = outbound_paid = 0
        codes, statuses = [], []
        for pid in links_by_order[oid]:
            parcel = parcels.get(pid)
            if not parcel:
                continue
            linked = parcel_orders.get(pid, [])
            incurred = (int(parcel["partner_cost_paise"] or 0)
                        + int(parcel["carrier_cost_paise"] or 0))
            paid = (int(parcel["partner_cost_paid_paise"] or 0)
                    + int(parcel["carrier_cost_paid_paise"] or 0))
            outbound_incurred += _allocated(incurred, linked, oid)
            outbound_paid += _allocated(paid, linked, oid)
            codes.append(parcel["parcel_code"])
            statuses.append(parcel["status"])
        tracked = bool(row["outbound_tracking_started_at"])
        if revenue is None:
            missing_basis.append(
                "Shopify refund-adjusted sale value is not synced"
                if net_refund_basis else "final sale value is not set")
        basis_complete = tracked and revenue is not None and supplier_incurred is not None
        total_incurred = ((supplier_incurred or 0) + direct_incurred
                          + outbound_incurred)
        total_paid = (supplier_paid + direct_paid + outbound_paid
                      if supplier_paid_known else None)
        estimated = (int(revenue) - total_incurred) if basis_complete else None
        final = (estimated if row["outbound_costs_finalized_at"] and basis_complete
                 else None)
        accounting_warnings = []
        if tracked and excluded_refunds:
            accounting_warnings.append(
                "Refund direct cost excluded because Shopify revenue is already "
                "net of refunds.")
        if (tracked and net_refund_basis
                and row["sale_total_paise"] is not None):
            accounting_warnings.append(
                "Manual sale total ignored because Shopify supplied a newer "
                "refund-adjusted sale value.")
        output.append({
            "order_id": oid,
            "order_no": row["order_no"],
            "tracked": tracked,
            "outbound_tracking_started_at": row["outbound_tracking_started_at"],
            "costs_finalized_at": row["outbound_costs_finalized_at"],
            "revenue_paise": int(revenue) if tracked and revenue is not None else None,
            "revenue_basis": (("not_a_sale" if revenue == 0 else "inventory")
                              if non_sale_reason else
                              ("shopify_net_after_refunds" if net_refund_basis
                              else ("sale_total_override"
                                    if row["sale_total_paise"] is not None
                                    else "price_x_quantity"))),
            "is_sale": is_sale,
            "non_sale_reason": non_sale_reason,
            "revenue_is_net_of_shopify_refunds": net_refund_basis,
            "sale_total_override_ignored_for_shopify_refund": bool(
                net_refund_basis and row["sale_total_paise"] is not None),
            "revenue_is_final_refund_basis": refund_already_in_revenue,
            "collected_paise": collected if tracked else None,
            "locally_allocated_paise": locally_allocated if tracked else None,
            "collection_source": collection_source if tracked else None,
            "collection_known": bool(tracked and collection_known),
            "collection_allocation_pending": (
                allocation_pending if tracked else None),
            "due_paise": (max(int(revenue) - collected, 0)
                          if tracked and revenue is not None
                          and collection_known else None),
            "overpaid_paise": (max(collected - int(revenue), 0)
                               if tracked and revenue is not None
                               and collection_known else None),
            "supplier_cost_incurred_paise": (supplier_incurred if tracked else None),
            "supplier_cost_paid_paise": (
                supplier_paid if tracked and supplier_paid_known else None),
            "supplier_cost_paid_known": (supplier_paid_known if tracked else False),
            "supplier_payment_allocation": (
                ("no_supplier_cost" if supplier_incurred == 0
                 else "acknowledged_bill_prorata")
                if supplier_paid_known else "unknown"),
            "supplier_payment_allocation_ratio": (
                round(float(payment_ratio), 6)
                if tracked and payment_ratio is not None else None),
            "direct_cost_incurred_paise": direct_incurred if tracked else None,
            "direct_cost_paid_paise": direct_paid if tracked else None,
            "outbound_cost_incurred_paise": outbound_incurred if tracked else None,
            "outbound_cost_paid_paise": outbound_paid if tracked else None,
            "total_cost_incurred_paise": total_incurred if tracked else None,
            "total_cost_paid_paise": total_paid if tracked else None,
            "total_cost_paid_known": bool(tracked and total_paid is not None),
            "estimated_profit_paise": estimated,
            "final_profit_paise": final,
            "missing_cost_basis": missing_basis if tracked else [],
            "accounting_warnings": accounting_warnings,
            "excluded_refund_cost_paise": (
                sum(int(cost["incurred_paise"] or 0)
                    for cost in excluded_refunds) if tracked else None),
            "parcel_count": len(codes),
            "parcel_codes": codes,
            "parcel_statuses": statuses,
            "direct_costs": direct[oid] if tracked else [],
        })
    return output


def finalize_costs(conn, order_id, finalized, actor, *, fx_rates=None):
    try:
        order_id = int(order_id)
    except (TypeError, ValueError):
        raise ValidationError("an order id is required")
    if not isinstance(finalized, bool):
        raise ValidationError("finalized must be true or false")
    conn.execute("BEGIN IMMEDIATE")
    try:
        order = conn.execute(
            "SELECT id,outbound_tracking_started_at FROM orders "
            "WHERE id=? AND COALESCE(local_hidden,0)=0",
            (order_id,)).fetchone()
        if not order:
            raise NotFoundError("no such order")
        if not order["outbound_tracking_started_at"]:
            raise ValidationError(
                "This historical order is not tracked. Create a parcel or direct "
                "cost before finalizing it.")
        # Read inside the same writer transaction so the completeness check
        # and timestamp cannot race a cost edit.
        summary = _summary_rows(conn, order_id, fx_rates=fx_rates)[0]
        if finalized and summary["estimated_profit_paise"] is None:
            reason = "; ".join(summary["missing_cost_basis"]) or "cost basis incomplete"
            raise ValidationError("Cannot finalize costs: " + reason + ".")
        conn.execute(
            "UPDATE orders SET outbound_costs_finalized_at="
            + (_now_sql() if finalized else "NULL") + " WHERE id=?", (order_id,))
        _audit(conn, [order_id], "outbound_finalize",
               "outbound costs finalized" if finalized else "outbound costs reopened",
               actor)
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def _parcel_dict(row, order_ids, order_nos, *, include_financial=True):
    data = {
        "id": int(row["id"]),
        "parcel_code": row["parcel_code"],
        "name_tag": row["name_tag"],
        "status": row["status"],
        "route": row["route"],
        "carrier": row["carrier"],
        "tracking_id": row["tracking_id"],
        "partner_note": row["partner_note"],
        "ready_at": row["ready_at"],
        "sheet_synced_at": row["sheet_synced_at"],
        "sheet_snapshot_status": row["sheet_snapshot_status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "revision": int(row["revision"] or 1),
        "allowed_statuses": allowed_transitions(row["status"], row["route"]),
        "order_ids": order_ids,
        "order_nos": order_nos,
        "label": {
            "available": bool(row["label_local_path"]),
            "filename": row["label_filename"],
            "size_bytes": row["label_size_bytes"],
            "sha256": row["label_sha256"],
            "uploaded_at": row["label_uploaded_at"],
            "drive_id": row["label_drive_id"],
            "drive_url": row["label_drive_url"],
            "download_url": (f"/ops/agent/api/outbound/label/{row['id']}"
                             if row["label_local_path"] else None),
        },
    }
    if include_financial:
        data.update({
            "partner_cost_paise": int(row["partner_cost_paise"] or 0),
            "partner_cost_paid_paise": int(row["partner_cost_paid_paise"] or 0),
            "partner_cost_paid_at": row["partner_cost_paid_at"],
            "carrier_cost_paise": int(row["carrier_cost_paise"] or 0),
            "carrier_cost_paid_paise": int(row["carrier_cost_paid_paise"] or 0),
            "carrier_cost_paid_at": row["carrier_cost_paid_at"],
        })
    return data


def state(conn, order_id=None, *, include_financial=True, fx_rates=None):
    params = []
    sql = "SELECT DISTINCT p.* FROM outbound_parcels p"
    if order_id is not None:
        try:
            order_id = int(order_id)
        except (TypeError, ValueError):
            raise ValidationError("invalid order id")
        sql += " JOIN outbound_parcel_orders po ON po.parcel_id=p.id WHERE po.order_id=?"
        params.append(order_id)
    sql += " ORDER BY p.id DESC LIMIT 500"
    parcel_rows = conn.execute(sql, tuple(params)).fetchall()
    parcel_ids = [int(row["id"]) for row in parcel_rows]
    links = {pid: [] for pid in parcel_ids}
    order_nos = {}
    if parcel_ids:
        marks = ",".join("?" for _ in parcel_ids)
        for row in conn.execute(
                "SELECT po.parcel_id,po.order_id,o.order_no "
                "FROM outbound_parcel_orders po JOIN orders o ON o.id=po.order_id "
                f"WHERE po.parcel_id IN ({marks}) ORDER BY po.parcel_id,po.order_id",
                tuple(parcel_ids)):
            pid, oid = int(row["parcel_id"]), int(row["order_id"])
            links[pid].append(oid)
            order_nos[(pid, oid)] = row["order_no"]
    parcels = [
        _parcel_dict(
            row, links[int(row["id"])],
            [order_nos[(int(row["id"]), oid)] for oid in links[int(row["id"])]],
            include_financial=include_financial)
        for row in parcel_rows
    ]
    summaries = _summary_rows(conn, order_id, fx_rates=fx_rates)
    if not include_financial:
        keep = {
            "order_id", "order_no", "tracked", "outbound_tracking_started_at",
            "costs_finalized_at", "parcel_count", "parcel_codes", "parcel_statuses",
        }
        summaries = [{key: value for key, value in summary.items() if key in keep}
                     for summary in summaries]
    return {"parcels": parcels, "order_summaries": summaries}


def parcel_badges(conn, order_ids):
    """Cheap, non-financial order-list enrichment (including zero parcels)."""
    ids = [int(oid) for oid in order_ids]
    out = {oid: {"outbound_tracked": False, "parcel_count": 0,
                 "parcel_codes": [], "parcel_statuses": [],
                 "costs_finalized_at": None} for oid in ids}
    if not ids:
        return out
    marks = ",".join("?" for _ in ids)
    for row in conn.execute(
            "SELECT id,outbound_tracking_started_at,outbound_costs_finalized_at "
            f"FROM orders WHERE id IN ({marks})", tuple(ids)):
        item = out[int(row["id"])]
        item["outbound_tracked"] = bool(row["outbound_tracking_started_at"])
        item["costs_finalized_at"] = row["outbound_costs_finalized_at"]
    for row in conn.execute(
            "SELECT po.order_id,p.parcel_code,p.status FROM outbound_parcel_orders po "
            "JOIN outbound_parcels p ON p.id=po.parcel_id "
            f"WHERE po.order_id IN ({marks}) ORDER BY p.id", tuple(ids)):
        item = out[int(row["order_id"])]
        item["parcel_codes"].append(row["parcel_code"])
        item["parcel_statuses"].append(row["status"])
        item["parcel_count"] += 1
    return out


def direct_cost(conn, cost_id):
    row = conn.execute(
        "SELECT id,order_id,cost_type,description,incurred_paise,paid_paise,"
        "created_at,updated_at,revision FROM order_direct_costs WHERE id=?",
        (int(cost_id),)).fetchone()
    if not row:
        raise NotFoundError("no such direct cost")
    return dict(row)


def label_record(conn, parcel_id):
    try:
        parcel_id = int(parcel_id)
    except (TypeError, ValueError):
        raise ValidationError("invalid parcel id")
    row = conn.execute(
        "SELECT id,parcel_code,label_local_path,label_filename,label_size_bytes,"
        "label_sha256 FROM outbound_parcels WHERE id=?", (parcel_id,)).fetchone()
    if not row:
        raise NotFoundError("no such parcel")
    if not row["label_local_path"]:
        raise NotFoundError("this parcel has no shipping label")
    return dict(row)


def safe_label_path(order_photos_root, relative_path):
    """Resolve a DB-owned relative key; callers never accept a client path."""
    relative = str(relative_path or "")
    if not _LABEL_REL_RE.fullmatch(relative):
        raise ValidationError("invalid stored label location")
    root = os.path.realpath(order_photos_root)
    path = os.path.realpath(os.path.join(root, *relative.split("/")))
    if not path.startswith(root + os.sep):
        raise ValidationError("invalid stored label location")
    return path


def make_label_relative_path(order_id, parcel_code, token):
    safe_code = re.sub(r"[^A-Za-z0-9_-]", "-", str(parcel_code))[:80]
    safe_token = re.sub(r"[^A-Fa-f0-9]", "", str(token))[:32]
    return f"{int(order_id)}/shipping-labels/{safe_code}-{safe_token}.pdf"


def record_label(conn, *, parcel_id, relative_path, filename, size_bytes,
                 sha256, actor):
    """Commit label metadata after the caller atomically stored the PDF."""
    parcel_id = int(parcel_id)
    relative_path = str(relative_path or "")
    if not _LABEL_REL_RE.fullmatch(relative_path):
        raise ValidationError("invalid label storage key")
    try:
        size_bytes = int(size_bytes)
    except (TypeError, ValueError):
        raise ValidationError("invalid label size")
    if size_bytes <= 5 or size_bytes > MAX_LABEL_BYTES:
        raise ValidationError("invalid label size")
    sha256 = str(sha256 or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValidationError("invalid label checksum")
    filename = os.path.basename(str(filename or "").replace("\\", "/"))
    filename = re.sub(r"[\x00-\x1f\x7f]", "", filename).strip()[:180]
    if not filename.lower().endswith(".pdf"):
        filename = "shipping-label.pdf"
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT parcel_code,label_local_path FROM outbound_parcels WHERE id=?",
            (parcel_id,)).fetchone()
        if not row:
            raise NotFoundError("no such parcel")
        order_ids = _parcel_order_ids(conn, parcel_id)
        if not order_ids:
            raise ConflictError("parcel has no linked order")
        old_relative = row["label_local_path"]
        conn.execute(
            "UPDATE outbound_parcels SET label_local_path=?,label_filename=?,"
            "label_size_bytes=?,label_sha256=?,label_uploaded_at=" + _now_sql()
            + ",label_uploaded_by=?,sheet_synced_at=NULL,updated_at=" + _now_sql()
            + ",updated_by=?,revision=revision+1 WHERE id=?",
            (relative_path, filename, size_bytes, sha256, actor, actor, parcel_id))
        _enrol(conn, order_ids)
        _audit(conn, order_ids, "outbound_label",
               f"shipping label uploaded for parcel {row['parcel_code']}", actor)
        conn.commit()
        return old_relative
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def label_sha256(data):
    return hashlib.sha256(data).hexdigest()
