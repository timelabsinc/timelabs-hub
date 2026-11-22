#!/usr/bin/env python3
"""China supplier orders: the rules, importable by tests.

What this is for: some builds now go to a parts supplier in China instead of
to Hannan's build queue. She is an outside party who works from a sheet (type,
photo, size, details, quantity, price), not from our order form, and a wrong
strap or a movement nobody asked for costs a three-week round trip. So an
order for her is built from fixed choices, cannot be sent with a gap, and is
frozen the moment it goes out.

Design decisions that matter:

* She gets no Labs account. Supplier bills, shipments and arrears are not
  scoped per supplier, so a second supplier login would see Hannan's money.
  She gets one unguessable link instead (/cn/<token>), same trade as /rb/,
  /mt/ and /o/.
* What she sees is built from an allowlist: our order number, the chosen
  details, quantity, photos and the note staff typed for her. Never
  orders.product (customer names live in those titles), never orders.notes,
  never a customer field or a selling price.
* Sending freezes a copy (china_orders.sent_json). Staff keep editing the
  draft lines; she keeps seeing the frozen copy until staff send again, and a
  re-send marks exactly which lines changed. Nothing changes under her
  silently.
* Her typing (price, quantity, note, own rows, photos) is stored beside the
  order in her_json. It never overwrites a line we wrote, and it is treated
  as untrusted text everywhere it is shown.
* Her link never writes the orders table. Staff's Send moves linked orders
  to "ordered"; her "shipped" is recorded on the China order and staff
  confirm it.
* This module stays separate from agent_chat_server for the same reason
  order_link_lib does: importing the server runs live migrations, which a
  unit test must never trigger.
"""
import datetime
import json
import os
import re
import secrets
import shutil
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

ORDER_PHOTOS = "/root/ops-dashboard/data/order-photos"
# Under order-photos on purpose: backup.py archives that whole tree, so line
# photos and her uploads are backed up without a second code path. "china"
# cannot collide with an order's own folder, which is always a number.
PHOTO_ROOT = os.path.join(ORDER_PHOTOS, "china")

MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_LINE_PHOTOS = 6
MAX_HER_LINE_PHOTOS = 6
MAX_HER_PARCEL_PHOTOS = 12
MAX_HER_ROWS = 20
MAX_QTY = 9999
MAX_PRICE = Decimal("999999.99")

LIVE = ("draft", "sent", "shipped", "received")     # everything but cancelled
EDITABLE = ("draft", "sent")                        # staff may still change lines
HER_VISIBLE = ("sent", "shipped", "received", "cancelled")
HER_EDITABLE = ("sent", "shipped")

INC = ["Included", "Not included"]
_WATCH = [["kind", "!=", "Single part"]]
_PART = [["kind", "==", "Single part"]]

# One definition of a line. Both pages draw their controls from this list and
# the server validates against it, so a choice cannot exist in one place and
# not the other. "other" means a typed value is allowed beside the choices.
FIELDS = [
    {"k": "kind", "label": "What we are buying",
     "opts": ["Watch parts", "Complete watch", "Single part"]},
    {"k": "family", "label": "Movement type", "other": True,
     "opts": ["NH35", "NH34 GMT", "NH36", "NH38", "NH70", "VK63", "VK61", "8285"]},
    {"k": "part", "label": "Which part", "other": True, "if": _PART,
     "opts": ["Hands", "Dial", "Strap", "Clasp", "Case", "Bezel", "Crystal", "Movement"]},
    {"k": "partDetail", "label": "Colour and details", "text": True,
     "ph": "for example: rose gold", "if": _PART},
    {"k": "size", "label": "Size", "other": True, "if": _WATCH,
     "opts": ["36mm", "39mm", "40mm", "41mm", "42mm"]},
    {"k": "caseC", "label": "Case colour", "other": True, "if": _WATCH,
     "opts": ["Silver", "Gold", "Rose gold", "Black", "Two-tone"]},
    {"k": "caseFinish", "label": "Case finish", "other": True, "if": _WATCH,
     "opts": ["Plain", "Diamond"]},
    {"k": "strap", "label": "Strap", "other": True, "if": _WATCH,
     "opts": ["Jubilee bracelet", "Oyster bracelet", "Rubber strap",
              "Leather strap", "No strap"]},
    {"k": "strapColour", "label": "Strap colour", "text": True,
     "ph": "for example: black", "if": _WATCH + [["strap", "!=", "No strap"]]},
    {"k": "dial", "label": "Dial", "opts": INC, "lock": True, "if": _WATCH},
    {"k": "dialColour", "label": "Dial colour", "text": True,
     "ph": "for example: orange", "if": _WATCH + [["dial", "==", "Included"]]},
    {"k": "logo", "label": "Logo on dial", "other": True,
     "opts": ["SEIKO", "TL.CO", "No logo"],
     "if": _WATCH + [["dial", "==", "Included"]]},
    {"k": "hands", "label": "Hands", "opts": INC, "lock": True, "if": _WATCH},
    {"k": "handsColour", "label": "Hands colour", "text": True,
     "ph": "for example: silver", "if": _WATCH + [["hands", "==", "Included"]]},
    {"k": "movement", "label": "Movement", "opts": INC, "lock": True, "if": _WATCH},
]
FIELD = {f["k"]: f for f in FIELDS}
LABEL = {f["k"]: f["label"] for f in FIELDS}
LABEL.update({"note": "Note", "qty": "Quantity"})

_PHOTO_RE = re.compile(r"^[LH]\d+-[A-Za-z0-9_-]{6,16}\.(jpg|png|webp)$")
_SPACE = re.compile(r"\s+")


class ChinaError(Exception):
    """A refusal with a sentence a person can act on."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ schema
def ensure_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS china_suppliers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        token TEXT UNIQUE NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        token_reset_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS china_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        supplier_id INTEGER NOT NULL REFERENCES china_suppliers(id),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        created_by TEXT,
        status TEXT NOT NULL DEFAULT 'draft',
        version INTEGER NOT NULL DEFAULT 0,
        sent_at TEXT, sent_by TEXT, sent_json TEXT,
        her_json TEXT, her_updated_at TEXT,
        tracking TEXT, her_shipped_at TEXT,
        shipped_at TEXT, received_at TEXT, cancelled_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS china_lines (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        china_order_id INTEGER NOT NULL REFERENCES china_orders(id),
        position INTEGER NOT NULL DEFAULT 0,
        order_id INTEGER,
        ref TEXT NOT NULL,
        title TEXT,
        spec_json TEXT NOT NULL DEFAULT '{}',
        qty INTEGER NOT NULL DEFAULT 1,
        photos_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now')))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS china_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        china_order_id INTEGER NOT NULL REFERENCES china_orders(id),
        version INTEGER NOT NULL,
        sent_at TEXT NOT NULL DEFAULT (datetime('now')),
        sent_by TEXT, lines_json TEXT NOT NULL, changes_json TEXT NOT NULL)""")
    # Added after the first release; both are additive and nullable.
    for table, column in (("china_lines", "auto_json"),
                          ("china_suppliers", "defaults_json")):
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_china_lines_order "
                 "ON china_lines(china_order_id, position, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_china_lines_source "
                 "ON china_lines(order_id)")


def code(order_id):
    return f"CN-{int(order_id):04d}"


def id_from_code(text):
    m = re.fullmatch(r"CN-(\d{1,9})", str(text or ""))
    return int(m.group(1)) if m else None


# --------------------------------------------------------------- suppliers
def default_supplier(conn):
    """The one China supplier, created with her link on first use."""
    row = conn.execute("SELECT * FROM china_suppliers ORDER BY id LIMIT 1").fetchone()
    if row:
        return dict(row)
    conn.execute("INSERT INTO china_suppliers (name, token) VALUES (?, ?)",
                 ("China supplier", secrets.token_urlsafe(24)))
    conn.commit()
    return dict(conn.execute(
        "SELECT * FROM china_suppliers ORDER BY id LIMIT 1").fetchone())


def supplier_by_token(conn, token):
    token = str(token or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", token):
        return None
    row = conn.execute("SELECT * FROM china_suppliers WHERE token=?",
                       (token,)).fetchone()
    return dict(row) if row else None


def reset_token(conn, supplier_id):
    """A new link; the old one stops working at once."""
    token = secrets.token_urlsafe(24)
    conn.execute("UPDATE china_suppliers SET token=?, token_reset_at=datetime('now') "
                 "WHERE id=?", (token, supplier_id))
    conn.commit()
    return token


def rename_supplier(conn, supplier_id, name):
    name = _text(name, 60)
    if not name:
        raise ChinaError("Type a name for the supplier.")
    conn.execute("UPDATE china_suppliers SET name=? WHERE id=?", (name, supplier_id))
    conn.commit()
    return name


def get_defaults(supplier):
    """The usual buy, pre-picked on every new line. Never set means the
    first-release default (parts, dial and hands in, movement out); an
    explicitly emptied choice stays empty."""
    import china_autofill
    raw = supplier.get("defaults_json")
    if raw is None:
        return dict(china_autofill.FIRST_DEFAULTS)
    saved = _json(raw, {})
    return {k: saved[k] for k in china_autofill.DEFAULT_KEYS
            if saved.get(k) in FIELD[k]["opts"]}


def set_defaults(conn, supplier_id, patch):
    import china_autofill
    row = conn.execute("SELECT * FROM china_suppliers WHERE id=?",
                       (supplier_id,)).fetchone()
    current = get_defaults(dict(row))
    for key in china_autofill.DEFAULT_KEYS:
        if key in (patch or {}):
            value = _text(patch[key], 60)
            if value and value not in FIELD[key]["opts"]:
                raise ChinaError(f"{LABEL[key]}: pick one of the choices.")
            current[key] = value
    current = {k: v for k, v in current.items() if v}
    if current.get("kind") == "Complete watch":
        current["dial"] = current["hands"] = current["movement"] = "Included"
    conn.execute("UPDATE china_suppliers SET defaults_json=? WHERE id=?",
                 (json.dumps(current), supplier_id))
    conn.commit()
    return current


# -------------------------------------------------------------- spec rules
def _text(value, limit):
    return _SPACE.sub(" ", str(value if value is not None else "")).strip()[:limit]


def active(field, spec):
    for key, op, want in field.get("if", ()):
        have = spec.get(key) or ""
        if (op == "==" and have != want) or (op == "!=" and have == want):
            return False
    return True


def clean_spec(patch, base=None):
    """`base` with `patch` applied, holding only what a line may hold."""
    spec = {k: v for k, v in (base or {}).items() if k in FIELD or k == "note"}
    if not isinstance(patch, dict):
        raise ChinaError("Bad line details.")
    for key, raw in patch.items():
        if key == "note":
            spec["note"] = _text(raw, 300)
            continue
        field = FIELD.get(key)
        if not field:
            continue
        value = _text(raw, 120 if field.get("text") else 60)
        if value and not field.get("text") and not field.get("other") \
                and value not in field["opts"]:
            raise ChinaError(f"{field['label']}: pick one of the choices.")
        spec[key] = value
    if spec.get("kind") == "Complete watch":
        # A complete watch with no movement is not a complete watch. Forcing
        # these removes the one contradiction the choices could express.
        spec["dial"] = spec["hands"] = spec["movement"] = "Included"
    return {k: v for k, v in spec.items() if v}


def missing(spec, qty=1, photos=1):
    """Labels of everything still needed before this line may be sent."""
    out = [f["label"] for f in FIELDS if active(f, spec) and not spec.get(f["k"])]
    if not 1 <= int(qty or 0) <= MAX_QTY:
        out.append("Quantity")
    if not photos:
        out.append("Photo")
    return out


def _low(text):
    return text[:1].lower() + text[1:]


def type_name(spec):
    family = spec.get("family") or ""
    kind = spec.get("kind")
    if kind == "Complete watch":
        return f"Complete {family} watch".replace("  ", " ")
    if kind == "Single part":
        return f"{family} {_low(spec.get('part') or 'part')}".strip()
    return f"{family} watch parts".strip()


def size_text(spec):
    if spec.get("kind") == "Single part":
        return ("for " + spec["family"]) if spec.get("family") else ""
    return spec.get("size") or ""


def detail_rows(spec):
    """[[label, text, flag]] in the order the sheet prints them.

    flag is "" for a normal value, "not" for something deliberately left out
    (printed as NOT INCLUDED, the thing she most needs to see) and "missing"
    for a gap that still blocks sending.
    """
    def val(key):
        return spec.get(key) or ""

    def row(label, text, gap=False):
        return [label, text if not gap else (text + " MISSING").strip(), "missing" if gap else ""]

    if spec.get("kind") == "Single part":
        return [row("Part", val("part"), not val("part")),
                row("Details", val("partDetail"), not val("partDetail"))]
    rows = []
    finish = val("caseFinish")
    case_text = val("caseC")
    if finish and finish != "Plain":
        case_text = f"{case_text}, {_low(finish)}".strip(", ")
    rows.append(row("Case", case_text, not val("caseC") or not finish))
    strap = val("strap")
    if strap == "No strap":
        rows.append(["Strap", "NOT INCLUDED", "not"])
    else:
        text = f"{val('strapColour')} {_low(strap)}".strip() if strap else ""
        rows.append(row("Strap", text, not strap or not val("strapColour")))
    for key, colour, label in (("dial", "dialColour", "Dial"),
                               ("hands", "handsColour", "Hands")):
        state = val(key)
        if state == "Not included":
            rows.append([label, "NOT INCLUDED", "not"])
            continue
        text, gap = val(colour), not state or not val(colour)
        if key == "dial" and state == "Included":
            logo = val("logo")
            text = ", ".join(x for x in (
                text, "no logo" if logo == "No logo" else (logo + " logo" if logo else "")) if x)
            gap = gap or not logo
        rows.append(row(label, text, gap))
    move = val("movement")
    if move == "Not included":
        rows.append(["Movement", "NOT INCLUDED", "not"])
    else:
        rows.append(row("Movement", move, not move))
    return rows


def _diff(old, new):
    """What changed between two frozen lines, in words she can read."""
    out = []
    for key in [f["k"] for f in FIELDS] + ["note"]:
        a, b = old["spec"].get(key) or "", new["spec"].get(key) or ""
        if a != b:
            out.append(f"{LABEL[key]}: {a or 'none'} → {b or 'none'}")
    if int(old["qty"]) != int(new["qty"]):
        out.append(f"Quantity: {old['qty']} → {new['qty']}")
    if list(old.get("photos") or []) != list(new.get("photos") or []):
        out.append("Photos changed")
    return out


# ----------------------------------------------------------------- photos
def sniff_image(data):
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def photo_dir(order_id):
    return os.path.join(PHOTO_ROOT, str(int(order_id)))


def photo_path(order_id, name):
    """Absolute path for a stored photo name, or None if the name is not one
    this module could have written. The only route from a URL to the disk."""
    if not _PHOTO_RE.fullmatch(str(name or "")):
        return None
    return os.path.join(photo_dir(order_id), name)


def _store_photo(order_id, prefix, data):
    if len(data) > MAX_PHOTO_BYTES:
        raise ChinaError("That photo is too large. Keep it under 8 MB.", 413)
    ext = sniff_image(data)
    if not ext:
        raise ChinaError("Use a JPG, PNG or WebP photo.")
    os.makedirs(photo_dir(order_id), exist_ok=True)
    name = f"{prefix}-{secrets.token_urlsafe(6)}.{ext}"
    with open(os.path.join(photo_dir(order_id), name), "wb") as f:
        f.write(data)
    return name


def _drop_photo(order_id, name):
    path = photo_path(order_id, name)
    if path and os.path.isfile(path):
        os.remove(path)


# ---------------------------------------------------------------- reading
def _order(conn, order_id):
    row = conn.execute("SELECT * FROM china_orders WHERE id=?",
                       (order_id,)).fetchone()
    if not row:
        raise ChinaError("No such China order.", 404)
    return dict(row)


def _lines(conn, order_id):
    out = []
    for row in conn.execute(
            "SELECT * FROM china_lines WHERE china_order_id=? "
            "ORDER BY position, id", (order_id,)):
        out.append(_parsed(row))
    return out


def _parsed(row):
    line = dict(row)
    line["spec"] = _json(line.pop("spec_json"), {})
    line["photos"] = _json(line.pop("photos_json"), [])
    auto = _json(line.pop("auto_json", None), {})
    marks = auto.get("src") if isinstance(auto.get("src"), dict) else {}
    # A mark only means something while its field still holds a value.
    auto["src"] = {k: str(v) for k, v in marks.items()
                   if k in FIELD and line["spec"].get(k)}
    line["auto"] = auto
    return line


def _line(conn, line_id):
    row = conn.execute("SELECT * FROM china_lines WHERE id=?", (line_id,)).fetchone()
    if not row:
        raise ChinaError("No such line.", 404)
    return _parsed(row)


def _json(raw, default):
    try:
        value = json.loads(raw) if raw else default
    except (TypeError, json.JSONDecodeError):
        return default
    return value if isinstance(value, type(default)) else default


def _require(order, statuses, what):
    if order["status"] not in statuses:
        raise ChinaError(f"Order {code(order['id'])} is {order['status']}, "
                         f"so {what}.", 409)


def routed_orders(conn):
    """{orders.id: {code, status}} for every order on a China order that is
    not cancelled. The single answer to "is this order already going to
    China", used by the picker, the Orders page and the Hannan guard."""
    out = {}
    for row in conn.execute(
            "SELECT l.order_id AS oid, c.id AS cid, c.status AS status "
            "FROM china_lines l JOIN china_orders c ON c.id=l.china_order_id "
            "WHERE l.order_id IS NOT NULL AND c.status != 'cancelled'"):
        out[int(row["oid"])] = {"code": code(row["cid"]), "status": row["status"],
                                "id": int(row["cid"])}
    return out


def is_routed(conn, order_id):
    return routed_orders(conn).get(int(order_id))


# ----------------------------------------------------------------- writes
def create_order(conn, supplier_id, actor):
    cur = conn.execute("INSERT INTO china_orders (supplier_id, created_by) "
                       "VALUES (?, ?)", (supplier_id, actor))
    conn.commit()
    return cur.lastrowid


_FAMILY_HINTS = (("nh34", "NH34 GMT"), ("nh35", "NH35"), ("nh36", "NH36"),
                 ("nh38", "NH38"), ("nh70", "NH70"), ("vk63", "VK63"),
                 ("vk61", "VK61"), ("8285", "8285"))


def _prefill(order):
    """A head start from what the order form already knows. Only fields that
    are plain facts about the build; nothing here reads a customer field."""
    spec = {}
    size = _text(order.get("watch_size"), 20).lower().replace(" ", "")
    if re.fullmatch(r"\d{2}(\.\d)?mm", size):
        spec["size"] = size
    movement = _text(order.get("movement"), 40).lower().replace(" ", "").replace("-", "")
    for hint, family in _FAMILY_HINTS:
        if hint in movement:
            spec["family"] = family
            break
    colour = _text(order.get("case_colour"), 40)
    if colour:
        wanted = colour.lower()
        spec["caseC"] = next((o for o in FIELD["caseC"]["opts"] if o.lower() == wanted),
                             colour[:1].upper() + colour[1:])
    dial = _text(order.get("dial_colour"), 60)
    if dial:
        spec["dialColour"] = dial[:1].upper() + dial[1:]
    return spec


def add_order_line(conn, order_id, source_id):
    """Put one of our orders on a China order."""
    order = _order(conn, order_id)
    _require(order, EDITABLE, "no line can be added")
    src = conn.execute("SELECT * FROM orders WHERE id=?", (source_id,)).fetchone()
    src = dict(src) if src else None
    if not src or src.get("local_hidden"):
        raise ChinaError("No such order.", 404)
    label = f"Order #{src['order_no']}" if src.get("order_no") else f"Order {src['id']}"
    if (src.get("status") or "") == "cancelled":
        raise ChinaError(f"{label} is cancelled.", 409)
    if src.get("supplier_visible"):
        raise ChinaError(f"{label} is already with Hannan in Builds. "
                         "Take it back from him before sending it to China.", 409)
    taken = is_routed(conn, source_id)
    if taken:
        raise ChinaError(f"{label} is already on China order {taken['code']}.", 409)
    qty = src.get("quantity") or 1
    position = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM china_lines "
                            "WHERE china_order_id=?", (order_id,)).fetchone()[0]
    import china_autofill
    title = _text(src.get("product"), 200)
    spec, marks, same_as = china_autofill.first_fill(conn, title, src,
                                                     _order_defaults(conn, order))
    auto = {"src": marks, "state": "queued", "at": _now(), "same_as": same_as}
    cur = conn.execute(
        "INSERT INTO china_lines (china_order_id, position, order_id, ref, title, "
        "spec_json, qty, auto_json) VALUES (?,?,?,?,?,?,?,?)",
        (order_id, position, source_id, label, title, json.dumps(spec),
         max(1, min(MAX_QTY, int(qty))), json.dumps(auto)))
    line_id = cur.lastrowid
    names = []
    src_dir = os.path.join(ORDER_PHOTOS, str(int(source_id)))
    for photo in _json(src.get("local_photos"), [])[:4]:
        path = os.path.join(src_dir, os.path.basename(str(photo)))
        try:
            with open(path, "rb") as f:
                data = f.read(MAX_PHOTO_BYTES + 1)
            names.append(_store_photo(order_id, f"L{line_id}", data))
        except (OSError, ChinaError):
            continue        # a photo we cannot copy is simply asked for again
    conn.execute("UPDATE china_lines SET photos_json=? WHERE id=?",
                 (json.dumps(names), line_id))
    conn.commit()
    return line_id


def add_stock_line(conn, order_id, title):
    order = _order(conn, order_id)
    _require(order, EDITABLE, "no line can be added")
    title = _text(title, 200)
    if not title:
        raise ChinaError("Give the line a name, for example the model.")
    position = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM china_lines "
                            "WHERE china_order_id=?", (order_id,)).fetchone()[0]
    import china_autofill
    spec, marks, same_as = china_autofill.first_fill(conn, title, None,
                                                     _order_defaults(conn, order))
    auto = {"src": marks, "state": "queued", "at": _now(), "same_as": same_as}
    cur = conn.execute(
        "INSERT INTO china_lines (china_order_id, position, ref, title, spec_json, "
        "auto_json) VALUES (?,?,?,?,?,?)",
        (order_id, position, "Stock", title, json.dumps(spec), json.dumps(auto)))
    conn.commit()
    return cur.lastrowid


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _now():
    return _utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _order_defaults(conn, order):
    row = conn.execute("SELECT * FROM china_suppliers WHERE id=?",
                       (order["supplier_id"],)).fetchone()
    return get_defaults(dict(row)) if row else {}


def update_line(conn, line_id, patch=None, qty=None, title=None, confirm=None):
    """Change a line. Any field a person sets stops being "filled in
    automatically"; `confirm` does the same for fields they looked at and
    left alone ("all", or a list of field keys)."""
    line = _line(conn, line_id)
    _require(_order(conn, line["china_order_id"]), EDITABLE, "its lines are locked")
    spec = clean_spec(patch or {}, line["spec"])
    auto = line["auto"]
    touched = set(patch or {})
    if confirm == "all":
        touched |= set(auto["src"])
    elif confirm:
        touched |= {str(k) for k in confirm}
    auto["src"] = {k: v for k, v in auto["src"].items()
                   if k not in touched and spec.get(k)}
    new_qty = line["qty"]
    if qty is not None:
        try:
            new_qty = int(qty)
        except (TypeError, ValueError):
            raise ChinaError("Quantity must be a whole number.")
        if not 1 <= new_qty <= MAX_QTY:
            raise ChinaError("Quantity must be at least 1.")
    new_title = line["title"] if title is None else (_text(title, 200) or line["title"])
    conn.execute("UPDATE china_lines SET spec_json=?, qty=?, title=?, auto_json=? "
                 "WHERE id=?",
                 (json.dumps(spec), new_qty, new_title, json.dumps(auto), line_id))
    conn.commit()
    return line["china_order_id"]


def autofill_merge(conn, line_id, fill=None, state=None, note=None, reset=()):
    """The background filler's only way to write a line. `fill(spec, src)`
    runs against the line as it is at this instant, inside a write lock, so
    a choice a person made while the photo was being read is never lost.
    `reset` drops values that came from the named sources before filling."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        line = _line(conn, line_id)
        if _order(conn, line["china_order_id"])["status"] not in EDITABLE:
            conn.rollback()
            return None
        spec, auto = dict(line["spec"]), dict(line["auto"])
        src = dict(auto.get("src") or {})
        for key in [k for k, v in src.items() if v in reset]:
            spec.pop(key, None)
            src.pop(key, None)
        if fill:
            spec, src = fill(spec, src)
        auto["src"] = src
        if state is not None:
            auto["state"], auto["at"] = state, _now()
        if note is not None:
            auto["note"] = _text(note, 200)
        conn.execute("UPDATE china_lines SET spec_json=?, auto_json=? WHERE id=?",
                     (json.dumps(spec), json.dumps(auto), line_id))
        conn.commit()
        return spec
    except Exception:
        conn.rollback()
        raise


def auto_state(auto):
    """queued/running/done/failed, with a job nobody is running any more
    (the server restarted mid-read) reported as finished rather than
    spinning on the page for ever."""
    state = auto.get("state") or ""
    if state in ("queued", "running"):
        try:
            at = datetime.datetime.strptime(auto.get("at") or "", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return "done"
        if (_utcnow() - at).total_seconds() > 420:
            return "done"
    return state


def remove_line(conn, line_id):
    line = _line(conn, line_id)
    order = _order(conn, line["china_order_id"])
    _require(order, EDITABLE, "its lines are locked")
    sent = {p for l in _json(order["sent_json"], []) for p in l.get("photos") or []}
    conn.execute("DELETE FROM china_lines WHERE id=?", (line_id,))
    conn.commit()
    for name in line["photos"]:
        if name not in sent:        # she may still be looking at a sent photo
            _drop_photo(order["id"], name)
    return order["id"]


def add_line_photo(conn, line_id, data):
    line = _line(conn, line_id)
    _require(_order(conn, line["china_order_id"]), EDITABLE, "its lines are locked")
    if len(line["photos"]) >= MAX_LINE_PHOTOS:
        raise ChinaError(f"A line holds up to {MAX_LINE_PHOTOS} photos.", 409)
    name = _store_photo(line["china_order_id"], f"L{line_id}", data)
    conn.execute("UPDATE china_lines SET photos_json=? WHERE id=?",
                 (json.dumps(line["photos"] + [name]), line_id))
    conn.commit()
    return line["china_order_id"]


def remove_line_photo(conn, line_id, name):
    line = _line(conn, line_id)
    order = _order(conn, line["china_order_id"])
    _require(order, EDITABLE, "its lines are locked")
    if name not in line["photos"]:
        raise ChinaError("No such photo.", 404)
    conn.execute("UPDATE china_lines SET photos_json=? WHERE id=?",
                 (json.dumps([p for p in line["photos"] if p != name]), line_id))
    conn.commit()
    sent = {p for l in _json(order["sent_json"], []) for p in l.get("photos") or []}
    if name not in sent:
        _drop_photo(order["id"], name)
    return order["id"]


def _frozen(line):
    return {"id": line["id"], "ref": line["ref"], "order_id": line.get("order_id"),
            "spec": dict(line["spec"]), "qty": int(line["qty"]),
            "photos": list(line["photos"])}


def pending_changes(order, lines):
    """What a re-send would tell her, before anyone presses Send."""
    prev = {l["id"]: l for l in _json(order["sent_json"], [])}
    if not prev:
        return []
    out = []
    for pos, line in enumerate(lines, 1):
        old = prev.get(line["id"])
        if old is None:
            out.append({"line": line["id"], "text": f"Line {pos} is new"})
            continue
        for text in _diff(old, _frozen(line)):
            out.append({"line": line["id"], "text": f"Line {pos}: {text}"})
    here = {line["id"] for line in lines}
    for old in prev.values():
        if old["id"] not in here:
            out.append({"line": None,
                        "text": f"Removed: {type_name(old['spec'])} ({old['ref']})"})
    return out


def send(conn, order_id, actor):
    """Freeze the draft as the next version. Returns what the caller needs to
    move our own orders: which became linked and which were taken off."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        order = _order(conn, order_id)
        _require(order, EDITABLE, "it cannot be sent again")
        lines = _lines(conn, order_id)
        if not lines:
            raise ChinaError("Add at least one line first.")
        bad = [str(i) for i, l in enumerate(lines, 1)
               if missing(l["spec"], l["qty"], len(l["photos"]))]
        if bad:
            raise ChinaError("Line " + ", ".join(bad) + " still needs details.", 409)
        prev = {l["id"]: l for l in _json(order["sent_json"], [])}
        version = int(order["version"]) + 1
        frozen, changes = [], []
        for pos, line in enumerate(lines, 1):
            entry = _frozen(line)
            old = prev.get(line["id"])
            if old is None:
                entry["added"] = version
                if prev:
                    changes.append(f"Line {pos} added: {type_name(entry['spec'])}")
            else:
                entry["added"] = old.get("added", 1)
                words = _diff(old, entry)
                if words:
                    entry["change"] = {"v": version, "d": words}
                    changes.append(f"Line {pos}: " + "; ".join(words))
                elif old.get("change"):
                    entry["change"] = old["change"]
            frozen.append(entry)
        here = {l["id"] for l in lines}
        gone = [old for old in prev.values() if old["id"] not in here]
        for old in gone:
            changes.append(f"Removed: {type_name(old['spec'])} ({old['ref']})")
        if prev and not changes:
            raise ChinaError(f"Nothing has changed since version {order['version']}.", 409)
        conn.execute(
            "UPDATE china_orders SET version=?, sent_json=?, sent_at=datetime('now'), "
            "sent_by=?, status='sent' WHERE id=?",
            (version, json.dumps(frozen), actor, order_id))
        conn.execute(
            "INSERT INTO china_versions (china_order_id, version, sent_by, lines_json, "
            "changes_json) VALUES (?,?,?,?,?)",
            (order_id, version, actor, json.dumps(frozen), json.dumps(changes)))
        linked = sorted({l["order_id"] for l in frozen if l.get("order_id")})
        unlinked = sorted({l["order_id"] for l in gone if l.get("order_id")} - set(linked))
        result = {"version": version, "changes": changes, "linked": linked,
                  "unlinked": unlinked, "first": not prev, "code": code(order_id)}
        return result
    except Exception:
        conn.rollback()
        raise


def set_status(conn, order_id, target):
    """Staff's own stage moves. Returns the linked order ids to move with it."""
    order = _order(conn, order_id)
    allowed = {"shipped": ("sent",), "received": ("sent", "shipped"),
               "cancelled": ("draft", "sent", "shipped")}
    if target not in allowed:
        raise ChinaError("Unknown stage.")
    _require(order, allowed[target], f"it cannot be marked {target}")
    stamp = {"shipped": "shipped_at", "received": "received_at",
             "cancelled": "cancelled_at"}[target]
    conn.execute(f"UPDATE china_orders SET status=?, {stamp}=datetime('now') WHERE id=?",
                 (target, order_id))
    linked = sorted({l["order_id"] for l in _json(order["sent_json"], [])
                     if l.get("order_id")})
    return {"code": code(order_id), "from": order["status"], "linked": linked}


def delete_draft(conn, order_id):
    order = _order(conn, order_id)
    if order["status"] != "draft" or order["version"]:
        raise ChinaError("Only an order that was never sent can be deleted. "
                         "Cancel it instead.", 409)
    conn.execute("DELETE FROM china_lines WHERE china_order_id=?", (order_id,))
    conn.execute("DELETE FROM china_orders WHERE id=?", (order_id,))
    conn.commit()
    shutil.rmtree(photo_dir(order_id), ignore_errors=True)


# ------------------------------------------------------------- her typing
def _price(value):
    text = _text(value, 16).replace(",", "")
    if not text:
        return ""
    try:
        number = Decimal(text)
    except InvalidOperation:
        return ""
    if not number.is_finite() or number < 0 or number > MAX_PRICE:
        return ""
    return str(number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _her_qty(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= MAX_QTY else None


def her_doc(order):
    """Her stored typing, reduced to the shape and the lines that exist."""
    raw = _json(order.get("her_json"), {})
    ids = {str(l["id"]) for l in _json(order.get("sent_json"), [])}
    lines = {}
    for key, value in (raw.get("lines") or {}).items():
        if key in ids and isinstance(value, dict):
            lines[key] = {
                "price": _price(value.get("price")),
                "qty": _her_qty(value.get("qty")),
                "note": _text(value.get("note"), 300),
                "photos": [p for p in value.get("photos") or []
                           if _PHOTO_RE.fullmatch(str(p))][:MAX_HER_LINE_PHOTOS]}
    rows = []
    for value in (raw.get("rows") or [])[:MAX_HER_ROWS]:
        if isinstance(value, dict):
            rows.append({"type": _text(value.get("type"), 60),
                         "details": _text(value.get("details"), 200),
                         "qty": _her_qty(value.get("qty")),
                         "price": _price(value.get("price"))})
    photos = [p for p in raw.get("photos") or []
              if _PHOTO_RE.fullmatch(str(p))][:MAX_HER_PARCEL_PHOTOS]
    return {"lines": lines, "rows": rows, "photos": photos}


def _save_her(conn, order_id, doc):
    conn.execute("UPDATE china_orders SET her_json=?, her_updated_at=datetime('now') "
                 "WHERE id=?", (json.dumps(doc), order_id))
    conn.commit()


def save_her(conn, order_id, payload):
    """Store what she typed. Photo lists are never taken from the request:
    they change only through the upload and remove calls below."""
    order = _order(conn, order_id)
    _require(order, HER_EDITABLE, "it can no longer be edited")
    if not isinstance(payload, dict):
        raise ChinaError("Bad request.")
    stored = her_doc(order)
    incoming = her_doc({"her_json": json.dumps(payload),
                        "sent_json": order["sent_json"]})
    for key, value in incoming["lines"].items():
        value["photos"] = stored["lines"].get(key, {}).get("photos", [])
    for key, value in stored["lines"].items():
        incoming["lines"].setdefault(key, value)
    incoming["photos"] = stored["photos"]
    _save_her(conn, order_id, incoming)
    return incoming


def add_her_photo(conn, order_id, line_id, data):
    order = _order(conn, order_id)
    _require(order, HER_EDITABLE, "it can no longer be edited")
    doc = her_doc(order)
    if line_id:
        key = str(int(line_id))
        if key not in {str(l["id"]) for l in _json(order["sent_json"], [])}:
            raise ChinaError("No such line.", 404)
        entry = doc["lines"].setdefault(
            key, {"price": "", "qty": None, "note": "", "photos": []})
        if len(entry["photos"]) >= MAX_HER_LINE_PHOTOS:
            raise ChinaError(f"A line holds up to {MAX_HER_LINE_PHOTOS} photos.", 409)
        entry["photos"].append(_store_photo(order_id, f"H{key}", data))
    else:
        if len(doc["photos"]) >= MAX_HER_PARCEL_PHOTOS:
            raise ChinaError(f"Up to {MAX_HER_PARCEL_PHOTOS} parcel photos.", 409)
        doc["photos"].append(_store_photo(order_id, "H0", data))
    _save_her(conn, order_id, doc)


def remove_her_photo(conn, order_id, name):
    order = _order(conn, order_id)
    _require(order, HER_EDITABLE, "it can no longer be edited")
    doc = her_doc(order)
    found = name in doc["photos"]
    doc["photos"] = [p for p in doc["photos"] if p != name]
    for entry in doc["lines"].values():
        found = found or name in entry["photos"]
        entry["photos"] = [p for p in entry["photos"] if p != name]
    if not found:           # only ever her own uploads, never one of ours
        raise ChinaError("No such photo.", 404)
    _save_her(conn, order_id, doc)
    _drop_photo(order_id, name)


def her_shipped(conn, order_id, tracking):
    """She says it has shipped. Recorded here only; staff confirm it."""
    order = _order(conn, order_id)
    _require(order, HER_EDITABLE, "it can no longer be edited")
    tracking = _text(tracking, 80)
    if not tracking:
        raise ChinaError("Type the tracking number first.")
    conn.execute("UPDATE china_orders SET tracking=?, her_shipped_at=datetime('now') "
                 "WHERE id=?", (tracking, order_id))
    conn.commit()


# ------------------------------------------------------------------ views
def _money(value):
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _day(stamp):
    try:
        return datetime.datetime.strptime(stamp[:10], "%Y-%m-%d").strftime("%-d %b %Y")
    except (TypeError, ValueError):
        return ""


def _shown_line(no, line):
    """A line as the sheet shows it. The allowlist: nothing outside this
    dict ever leaves for her link or an export."""
    spec = line["spec"]
    return {"id": line["id"], "no": no, "ref": line["ref"],
            "type": type_name(spec), "size": size_text(spec),
            "rows": detail_rows(spec), "note": spec.get("note") or "",
            "qty": int(line["qty"]), "photos": list(line.get("photos") or []),
            "change": line.get("change"), "added": line.get("added")}


def sheet(order, view="sent", prices=True):
    """The order as a sheet. view "sent" is exactly what we sent; "her" adds
    what she typed. prices=False blanks her money for staff who may not see
    supplier cost."""
    sent = _json(order.get("sent_json"), [])
    doc = her_doc(order) if view == "her" else {"lines": {}, "rows": [], "photos": []}
    lines, total, pieces, her_pieces, priced = [], Decimal(0), 0, 0, False
    for no, raw in enumerate(sent, 1):
        line = _shown_line(no, raw)
        pieces += line["qty"]
        if view == "her":
            mine = doc["lines"].get(str(raw["id"]), {})
            qty = mine.get("qty")
            qty = line["qty"] if qty is None else qty
            price = mine.get("price") or ""
            line.update({"her_qty": qty, "her_note": mine.get("note") or "",
                         "her_photos": mine.get("photos") or [],
                         "price": price if prices else "", "total": ""})
            her_pieces += qty
            if price and Decimal(price) > 0:
                priced = True
                amount = Decimal(price) * qty
                total += amount
                if prices:
                    line["total"] = _money(amount)
        lines.append(line)
    extra = []
    for offset, row in enumerate(doc["rows"], 1):
        if not (row["type"] or row["details"] or row["price"]):
            continue
        qty = row["qty"]
        amount = Decimal(row["price"]) * (qty or 1) if row["price"] else None
        if amount:
            priced = True
            total += amount
        her_pieces += qty or 0
        extra.append({"no": len(sent) + offset, "type": row["type"],
                      "details": row["details"], "qty": qty,
                      "price": row["price"] if prices else "",
                      "total": _money(amount) if amount and prices else ""})
    return {
        "code": code(order["id"]), "status": order["status"],
        "version": int(order["version"] or 0), "date": _day(order.get("sent_at")),
        "view": view, "lines": lines, "extra": extra, "pieces": pieces,
        "her_pieces": her_pieces if view == "her" else pieces,
        "cost": _money(total) if priced and prices else "",
        "priced": priced, "parcel_photos": doc["photos"],
        "tracking": order.get("tracking") or "",
        "her_shipped": _day(order.get("her_shipped_at")),
        "editable": order["status"] in HER_EDITABLE,
    }


def her_changes(order):
    """What she did to the sheet, in sentences, for the staff page."""
    sent = _json(order.get("sent_json"), [])
    doc = her_doc(order)
    out = []
    for no, line in enumerate(sent, 1):
        mine = doc["lines"].get(str(line["id"]))
        if not mine:
            continue
        if mine["qty"] is not None and mine["qty"] != int(line["qty"]):
            out.append(f"Line {no}: quantity {line['qty']} → {mine['qty']}")
        if mine["note"]:
            out.append(f"Line {no} note: {mine['note']}")
        if mine["photos"]:
            n = len(mine["photos"])
            out.append(f"Line {no}: {n} photo{'s' if n != 1 else ''} added")
    for row in doc["rows"]:
        words = ", ".join(x for x in (row["type"], row["details"]) if x)
        if words:
            out.append(f"Row she added: {words}")
    return out


def staff_order(conn, order_id, admin=False):
    """Everything the staff page draws for one China order."""
    order = _order(conn, order_id)
    lines = _lines(conn, order_id)
    changed = {c["line"] for c in pending_changes(order, lines)}
    draft, bad = [], []
    for no, line in enumerate(lines, 1):
        gaps = missing(line["spec"], line["qty"], len(line["photos"]))
        if gaps:
            bad.append(no)
        spec = line["spec"]
        summary = [type_name(spec)]
        if spec.get("kind") == "Single part":
            summary.append(spec.get("partDetail") or "")
        else:
            summary += [spec.get("size") or "", spec.get("caseC") or "",
                        spec.get("strap") or ""]
        import china_autofill
        marks = {k: china_autofill.SOURCE_LABEL.get(v, "filled in automatically")
                 for k, v in line["auto"]["src"].items()
                 if active(FIELD[k], spec)}
        draft.append({
            "id": line["id"], "no": no, "ref": line["ref"], "title": line["title"] or "",
            "order_id": line["order_id"], "spec": spec, "qty": line["qty"],
            "photos": line["photos"], "missing": gaps,
            "summary": " · ".join(x for x in summary if x),
            "changed": bool(order["version"]) and line["id"] in changed,
            "auto": marks, "unchecked": len(marks),
            "auto_state": auto_state(line["auto"]),
            "auto_note": line["auto"].get("note") or "",
            "same_as": line["auto"].get("same_as") or ""})
    pending = [c["text"] for c in pending_changes(order, lines)]
    version = int(order["version"] or 0)
    doc = her_doc(order)
    touched = bool(doc["rows"] or doc["photos"] or any(
        v["price"] or v["note"] or v["photos"] or v["qty"] is not None
        for v in doc["lines"].values()))
    return {
        "id": order["id"], "code": code(order["id"]), "status": order["status"],
        "version": version, "sent": _day(order.get("sent_at")),
        "created": _day(order.get("created_at")),
        "editable": order["status"] in EDITABLE,
        "lines": draft, "bad": bad, "pending": pending,
        "unchecked": sum(l["unchecked"] for l in draft) if order["status"] in EDITABLE else 0,
        "filling": order["status"] in EDITABLE and any(
            l["auto_state"] in ("queued", "running") for l in draft),
        "pieces": sum(int(l["qty"]) for l in lines),
        "can_send": bool(draft) and not bad and order["status"] in EDITABLE
                    and (not version or bool(pending)),
        "sheet": sheet(order, "sent") if version else None,
        "her": sheet(order, "her", prices=admin) if version and touched else None,
        "her_changes": her_changes(order) if version else [],
        "her_updated": _day(order.get("her_updated_at")),
        "tracking": order.get("tracking") or "",
        "her_shipped": _day(order.get("her_shipped_at")),
        "admin": bool(admin),
    }


def list_orders(conn):
    out = []
    for row in conn.execute("SELECT * FROM china_orders ORDER BY id DESC LIMIT 200"):
        order = dict(row)
        lines = _lines(conn, order["id"])
        out.append({
            "id": order["id"], "code": code(order["id"]), "status": order["status"],
            "version": int(order["version"] or 0), "lines": len(lines),
            "pieces": sum(int(l["qty"]) for l in lines),
            "created": _day(order.get("created_at")), "sent": _day(order.get("sent_at")),
            "tracking": order.get("tracking") or "",
            "her_shipped": bool(order.get("her_shipped_at")) and order["status"] == "sent",
            "unsent": bool(order["version"]) and order["status"] in EDITABLE
                      and bool(pending_changes(order, lines)),
            "thumb": next((l["photos"][0] for l in lines if l["photos"]), ""),
        })
    return out


def candidates(conn):
    """Our orders that could go on a China order: not cancelled, not hidden,
    not with Hannan, not already routed, and not already finished."""
    taken = routed_orders(conn)
    out = []
    for row in conn.execute(
            "SELECT id, order_no, product, quantity, status, local_photos, received_at "
            "FROM orders WHERE COALESCE(local_hidden,0)=0 "
            "AND COALESCE(supplier_visible,0)=0 AND status='pending' "
            "ORDER BY id DESC LIMIT 300"):
        if int(row["id"]) in taken:
            continue
        out.append({"id": row["id"], "order_no": row["order_no"],
                    "product": row["product"] or "", "qty": row["quantity"] or 1,
                    "photo": bool(_json(row["local_photos"], []))})
    return out


def public_orders(conn, supplier_id):
    """Everything her page shows: every order ever sent to her, newest first."""
    out = []
    for row in conn.execute(
            "SELECT * FROM china_orders WHERE supplier_id=? AND version > 0 "
            "ORDER BY id DESC LIMIT 100", (supplier_id,)):
        order = dict(row)
        if order["status"] in HER_VISIBLE:
            out.append(sheet(order, "her"))
    return out


def public_photo_names(order):
    """Every photo name her link may fetch for this order."""
    names = {p for l in _json(order.get("sent_json"), []) for p in l.get("photos") or []}
    doc = her_doc(order)
    names.update(doc["photos"])
    for entry in doc["lines"].values():
        names.update(entry["photos"])
    return names


def owned_order(conn, supplier_id, order_code):
    """The order behind a code on her link, or None. Unknown, unsent and
    someone else's are the same answer on purpose."""
    order_id = id_from_code(order_code)
    if order_id is None:
        return None
    row = conn.execute("SELECT * FROM china_orders WHERE id=? AND supplier_id=? "
                       "AND version > 0", (order_id, supplier_id)).fetchone()
    return dict(row) if row and row["status"] in HER_VISIBLE else None
