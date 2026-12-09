"""Prefilled customer order links: the core logic, importable by tests.

The flow this enables: a DM sale is agreed in chat, staff taps "Customer
link" in the order form, sends the URL over WhatsApp, and the customer types
their own name and address into a page that already shows the watch and the
agreed price. The order logs itself with the right channel tag. Today that
same order is retyped by hand from a chat scroll, which is why address
fields sit empty on a third of DM orders.

Design decisions that matter:

* The token IS the authorization, exactly like Drop's /s/ and the board's
  /rb/ links. 128 bits from token_urlsafe, single use, seven day expiry.
* The customer can change nothing that was agreed. Product, price, quantity
  and channel come from the link row at submit time; the form fields for
  them are display only and the submit handler never reads them.
* Single use is enforced by an atomic open->used flip inside the same
  BEGIN IMMEDIATE that inserts the order, so a double tap cannot log the
  order twice.
* This module stays separate from agent_chat_server for the same reason
  board_lib and meeting_lib do: importing the server module runs live DB
  migrations, which a unit test must never trigger.
"""
import datetime
import html
import re
import secrets

from order_form import DEFAULT_SOURCES

LINK_TTL_DAYS = 7
MAX_PRICE = 100_000_000
MAX_QTY = 50

_PIN_RE = re.compile(r"^[1-9]\d{5}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def ensure_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS order_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token TEXT UNIQUE NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        created_by TEXT,
        product TEXT NOT NULL,
        price_inr REAL NOT NULL,
        quantity INTEGER NOT NULL DEFAULT 1,
        source TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        expires_at TEXT NOT NULL,
        used_at TEXT,
        order_id INTEGER)""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_order_links_token ON order_links(token)")


def new_token():
    return secrets.token_urlsafe(16)


def create_link(conn, *, product, price_inr, quantity, source, created_by):
    """Validate and insert one link. Raises ValueError with a staff-readable
    message; the admin UI shows it as-is."""
    product = str(product or "").strip()[:200]
    if not product:
        raise ValueError("the link needs a product")
    try:
        price = float(price_inr)
    except (TypeError, ValueError):
        raise ValueError("the price is not a number")
    if not (0 < price <= MAX_PRICE):
        raise ValueError("price is outside the allowed range")
    if quantity in (None, ""):
        quantity = 1
    try:
        # Not `quantity or 1`: that would silently turn an explicit 0 into 1
        # instead of refusing it.
        qty = int(quantity)
    except (TypeError, ValueError):
        raise ValueError("quantity is not a number")
    if not (1 <= qty <= MAX_QTY):
        raise ValueError(f"quantity must be 1 to {MAX_QTY}")
    source = str(source or "").strip()
    if source not in DEFAULT_SOURCES:
        # WhatsApp is where these links are sent, so it is the sane default.
        source = "WhatsApp"
    token = new_token()
    expires = (datetime.datetime.utcnow()
               + datetime.timedelta(days=LINK_TTL_DAYS)).strftime(
                   "%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO order_links (token, created_by, product, price_inr, "
        "quantity, source, expires_at) VALUES (?,?,?,?,?,?,?)",
        (token, created_by, product, price, qty, source, expires))
    return {"token": token, "product": product, "price_inr": price,
            "quantity": qty, "source": source, "expires_at": expires}


def open_link(conn, token):
    """The link row, but only while it can still take an order."""
    if not token or len(token) > 64:
        return None
    row = conn.execute(
        "SELECT * FROM order_links WHERE token=?", (token,)).fetchone()
    if not row or row["status"] != "open":
        return None
    now = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    if row["expires_at"] and row["expires_at"] < now:
        return None
    return row


def claim(conn, token):
    """Atomically flip open->used. Caller holds BEGIN IMMEDIATE. Returns
    True only for the one request that won."""
    cur = conn.execute(
        "UPDATE order_links SET status='used', used_at=CURRENT_TIMESTAMP "
        "WHERE token=? AND status='open'", (token,))
    return cur.rowcount == 1


def validate_submission(p):
    """Clean the customer's fields, or raise ValueError with a message the
    customer themselves will read on the form."""
    name = str(p.get("name") or "").strip()[:80]
    phone = str(p.get("phone") or "").strip()[:25]
    address = str(p.get("address") or "").strip()[:400]
    pincode = str(p.get("pincode") or "").strip()[:10]
    city = str(p.get("city") or "").strip()[:80]
    email = str(p.get("email") or "").strip()[:120]
    if not name:
        raise ValueError("Please add your name.")
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 10:
        raise ValueError("Please add a phone number with at least 10 digits.")
    if not address:
        raise ValueError("Please add your delivery address.")
    if not _PIN_RE.match(pincode):
        raise ValueError("Please check the PIN code. It should be 6 digits.")
    if email and not _EMAIL_RE.match(email):
        raise ValueError("Please check the email address.")
    return {"name": name, "phone": phone, "address": address,
            "pincode": pincode, "city": city, "email": email}


# ------------------------------------------------------------- customer pages
# Small, self contained, phone first. Deliberately NOT hub_shell: that is the
# internal chrome with the staff assistant baked in, and this page is seen by
# customers on the public internet.

_PAGE_CSS = """
  *{box-sizing:border-box;margin:0}
  body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,
    sans-serif;background:#f6f4ef;color:#17150f;line-height:1.5;
    -webkit-font-smoothing:antialiased}
  .wrap{max-width:430px;margin:0 auto;padding:20px 16px 48px}
  .brand{font-size:13px;letter-spacing:.14em;text-transform:uppercase;
    color:#996c1f;font-weight:700;margin:8px 0 18px}
  .card{background:#fff;border:1px solid #e6e1d5;border-radius:14px;
    padding:18px;margin-bottom:14px}
  h1{font-size:20px;letter-spacing:-.01em;margin-bottom:4px}
  .sub{color:#6b6558;font-size:14px}
  .item{display:flex;justify-content:space-between;gap:12px;padding:10px 0;
    border-bottom:1px solid #efece4;font-size:15px}
  .item:last-child{border-bottom:0}
  .item b{font-variant-numeric:tabular-nums;white-space:nowrap}
  label{display:block;font-size:13px;color:#6b6558;margin:14px 0 5px}
  input,textarea{width:100%;font-size:16px;font-family:inherit;color:#17150f;
    background:#fff;border:1px solid #d9d3c4;border-radius:9px;
    padding:12px 13px}
  input:focus,textarea:focus{outline:2px solid #c69a45;border-color:#c69a45}
  textarea{min-height:84px;resize:vertical}
  button{width:100%;margin-top:20px;background:#17150f;color:#fff;border:0;
    border-radius:10px;padding:15px;font-size:16px;font-weight:600;
    font-family:inherit;cursor:pointer}
  button:active{opacity:.85}
  .err{background:#fbeeea;border:1px solid #e0b3a6;color:#7c2d18;
    border-radius:9px;padding:11px 13px;font-size:14px;margin-top:14px;
    display:none}
  .fine{color:#8b8376;font-size:12.5px;margin-top:14px;text-align:center}
"""


def _page(title, body):
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<meta name='robots' content='noindex'>"
            f"<title>{html.escape(title)}</title>"
            f"<style>{_PAGE_CSS}</style></head><body>"
            f"<div class='wrap'><div class='brand'>Timelabs Co</div>{body}"
            "</div></body></html>")


def form_page(link, values=None, error=""):
    """The customer form. A failed validation re-renders it with the error
    inline and every typed value kept, so nobody retypes an address on a
    phone. Plain form post on purpose: it works with JavaScript off, and the
    atomic claim already makes a double tap harmless."""
    v = values or {}

    def val(key):
        return html.escape(str(v.get(key) or ""), quote=True)

    total = link["price_inr"] * link["quantity"]
    qty = (f"{link['quantity']} pcs" if link["quantity"] > 1 else "1 pc")
    err_html = (f"<div class='err' style='display:block'>{html.escape(error)}"
                "</div>" if error else "")
    body = f"""
<div class='card'>
  <h1>Confirm your order</h1>
  <p class='sub'>Check the details, add your address, done.</p>
  <div style='margin-top:12px'>
    <div class='item'><span>{html.escape(link['product'])}</span><b>{qty}</b></div>
    <div class='item'><span>Total</span><b>Rs {total:,.0f}</b></div>
  </div>
</div>
<div class='card'>
  <form method='post' action='/o/{html.escape(link['token'])}/submit'>
    <label for='name'>Full name</label>
    <input id='name' name='name' required maxlength='80' autocomplete='name'
      value='{val("name")}'>
    <label for='phone'>Phone (WhatsApp)</label>
    <input id='phone' name='phone' required maxlength='25' inputmode='tel'
      autocomplete='tel' value='{val("phone")}'>
    <label for='address'>Delivery address</label>
    <textarea id='address' name='address' required maxlength='400'
      autocomplete='street-address'>{html.escape(str(v.get("address") or ""))}</textarea>
    <label for='pincode'>PIN code</label>
    <input id='pincode' name='pincode' required maxlength='10'
      inputmode='numeric' autocomplete='postal-code' value='{val("pincode")}'>
    <label for='city'>City (optional)</label>
    <input id='city' name='city' maxlength='80' autocomplete='address-level2'
      value='{val("city")}'>
    <label for='email'>Email (optional)</label>
    <input id='email' name='email' maxlength='120' inputmode='email'
      autocomplete='email' value='{val("email")}'>
    {err_html}
    <button type='submit'>Confirm order</button>
  </form>
  <p class='fine'>Payment stays as agreed on chat. Nothing is charged here.</p>
</div>"""
    return _page("Confirm your order", body)


def success_page(order_no, name):
    first = html.escape((name or "").split(" ")[0] or "there")
    body = f"""
<div class='card'>
  <h1>Order received</h1>
  <p class='sub' style='margin-top:6px'>Thanks {first}. Your order number is
  <b>#{int(order_no)}</b>. We will message you on WhatsApp to confirm the
  build and delivery.</p>
</div>"""
    return _page("Order received", body)


def closed_page():
    body = """
<div class='card'>
  <h1>This link is no longer active</h1>
  <p class='sub' style='margin-top:6px'>It may have been used already or it
  has expired. Message us on WhatsApp and we will send a fresh one.</p>
</div>"""
    return _page("Link not active", body)
