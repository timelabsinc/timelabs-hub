#!/usr/bin/env python3
"""P&L — the monthly profit and loss statement. Renders /var/www/ops/pnl.html.

Ledger answers "what did sourcing cost"; the order form answers "what sold".
Nothing put the two side by side, so "did we make money in July" had no answer.

The numbers are NOT baked into the page. The generated HTML is an empty shell
that asks the API (GET /pnl, gated on the Ledger role) for them, for two
reasons: a static page under /ops/ is readable by any signed-in role, and an
expense typed into the form has to show up without waiting for a rebuild.

Where each line comes from:
  Revenue        orders in hermes.db — every channel already lands there (the
                 Shopify sync inserts storefront orders, UNIQUE on the Shopify
                 id), so "website + direct" needs no de-duplication here.
                 Stock builds, cancelled orders and refunded/voided storefront
                 orders are left out.
  Cost of sales  each order's own supplier_cost where the build supplier
                 entered one, in the month the watch sold; plus every China
                 supplier bill in the Ledger, in the month of the bill. The
                 two never overlap: the build supplier charges less for a
                 watch whose parts were already paid for in China. An order
                 he has not billed yet takes his average (see _cost_orders).
  Bank FX        the gap between the market rate and what a dollar really
                 cost, split OUT of the cost rather than added on top.
  Everything else  typed in by hand (the `expenses` table) — courier, gateway
                 fees, ads, software, salaries. No system records these yet.
  GST            a switch on the page; figures are GST-inclusive until it is
                 flipped, then GST comes off at the bottom.

Stdlib only for compute(): the agent server runs on system python and imports
this module directly.
"""
import datetime
import os
import sqlite3
import sys
import time

sys.path.insert(0, "/root/ops-dashboard")
from fx_apply import DEFAULT_EFFECTIVE, DEFAULT_MARKET

DB = "/root/ops-dashboard/data/hermes.db"
SUPPLIERS_DB = "/root/ops-dashboard/data/suppliers.db"
OUT = "/var/www/ops/pnl.html"
# The orders kept in Airtable before Labs OS existed (Mar-May 2026), saved here
# without names, phones or addresses. Refreshed by hand from Airtable.
AIRTABLE_ORDERS = "/root/ops-dashboard/data/airtable_orders.json"
# Sales records start with order 1001 on 6 Mar 2026. Supplier bills dated
# earlier paid for watches whose sales are not recorded, so neither side of
# anything before this month is counted.
RECORDS_BEGIN = "2026-03"

# (key, label, group). "selling" costs scale with orders and sit above the
# contribution line; "opex" is what the business costs to run regardless.
CATEGORIES = [
    ("shipping", "Shipping to customers", "selling"),
    ("gateway", "Payment gateway fees", "selling"),
    ("packaging", "Packaging", "selling"),
    ("ads", "Ads & marketing", "opex"),
    ("software", "Software & subscriptions", "opex"),
    ("salaries", "Salaries & contractors", "opex"),
    ("other", "Other", "opex"),
]
CATEGORY_KEYS = {c[0] for c in CATEGORIES}

# What a dollar actually costs once the bank has taken its cut; the same
# figure the supplier queue and Ledger use.
USD_INR = DEFAULT_EFFECTIVE
# Prices are quoted GST-inclusive. The statement is built on what the customer
# paid; the page can take the GST out at the end.
GST_RATE = 18.0

# Storefront orders whose money went back; they are not revenue.
DEAD_FINANCIAL = ("refunded", "voided")


def ensure_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        spent_on TEXT NOT NULL,
        category TEXT NOT NULL,
        amount_inr REAL NOT NULL,
        note TEXT,
        actor TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now')))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_spent ON expenses(spent_on)")
    conn.commit()


def _cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _blank():
    return {"rev_web": 0.0, "rev_direct": 0.0, "orders": 0,
            "parts": 0.0, "freight": 0.0, "bank": 0.0,
            "est": 0.0, "est_orders": 0, "bills": 0.0, "received": 0.0, "ch": {},
            "exp": {k: 0.0 for k, _, _ in CATEGORIES}}


def _month_range(first, last):
    y, m = int(first[:4]), int(first[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= last:
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def _sold_orders(db_path, notes):
    """Orders that count as sales, by the same rule as Home and Orders
    (order_metrics: no cancelled, Shopify-cancelled, refunded/voided, stock
    or hidden orders), valued at the order's own sale total where staff set
    one, else price x quantity. Each carries what has been received for it:
    what Shopify collected plus the payments entered on the order."""
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        cols = _cols(conn, "orders")
        if not cols:
            return []

        def col(name, default):
            return name if name in cols else default
        has_receipts = bool(_cols(conn, "order_customer_receipts"))
        receipts = ("(SELECT COALESCE(SUM(amount_paise),0) FROM order_customer_receipts r "
                    "WHERE r.order_id=orders.id)") if has_receipts else "0"
        rows = conn.execute(
            f"SELECT received_at, LOWER(COALESCE({col('source', chr(39) * 2)},'')), price_inr, "
            f"COALESCE(quantity,1), LOWER(COALESCE(status,'')), "
            f"LOWER(COALESCE({col('financial_status', chr(39) * 2)},'')), "
            f"COALESCE({col('is_stock', '0')},0), {col('supplier_cost', 'NULL')}, "
            f"UPPER(COALESCE({col('supplier_cost_ccy', 'NULL')},'USD')), "
            f"COALESCE({col('local_hidden', '0')},0), "
            f"NULLIF(TRIM(COALESCE({col('shopify_cancelled_at', 'NULL')},'')),''), "
            f"{col('sale_total_paise', 'NULL')}, COALESCE({col('shopify_collected_paise', '0')},0), "
            f"{receipts} FROM orders WHERE received_at IS NOT NULL").fetchall()
    finally:
        conn.close()
    sold = []
    for (when, source, price, qty, status, fin_status, is_stock, cost, ccy,
         hidden, shop_cancelled, sale_total, collected, entered) in rows:
        if len(when or "") < 7:
            continue
        if (is_stock or hidden or shop_cancelled or status == "cancelled"
                or fin_status in DEAD_FINANCIAL):
            continue
        qty = max(int(qty or 1), 1)
        if sale_total is not None:
            revenue = sale_total / 100.0
        elif price is not None:
            revenue = float(price) * qty
        else:
            # A sale with no price typed in. Counting it as zero would quietly
            # understate the month, so it is reported rather than hidden.
            notes["unpriced_orders"] += 1
            continue
        sold.append({"when": when, "ym": when[:7], "web": source == "website", "src": source.strip(),
                     "revenue": revenue, "qty": qty, "maker": "",
                     "received": (collected + entered) / 100.0,
                     "cost": None if cost is None else float(cost), "ccy": ccy})
    return sold


def _airtable_orders(notes, path=AIRTABLE_ORDERS):
    """The Airtable order list as sales. Disputed orders are left out;
    archived ones are delivered orders that were tidied away, so they count.
    An order with no date of its own is put on the day it was entered, which
    matched the order date for every dated row (owner's go-ahead 2026-12-09)."""
    import json
    try:
        with open(path) as f:
            snap = json.load(f)
    except FileNotFoundError:
        return []
    notes["airtable_pulled_at"] = snap.get("pulled_at")
    sold = []
    for o in snap.get("orders", []):
        when = str(o.get("date") or "")
        if len(when) < 7 or o.get("status", "").lower() == "disputed":
            continue
        if when[:7] < RECORDS_BEGIN:
            notes["airtable_before_records"] += 1
            continue
        if not o.get("price_inr"):
            notes["airtable_unpriced"] += 1
            continue
        src = (o.get("source") or "").split(",")[0].strip().lower()
        sold.append({"when": when, "ym": when[:7], "web": False, "src": src,
                     "revenue": float(o["price_inr"]), "qty": 1,
                     "received": float(o.get("received_inr") or 0),
                     "maker": (o.get("maker") or "").strip().lower(),
                     "cost": None, "ccy": "INR"})
    notes["airtable_orders"] = len(sold)
    return sold


def _invoices(db_path, months, notes, market, first_ym):
    """Put the supplier invoices in suppliers.db into the months.

    Invoices written by an acknowledged build-supplier bill are already
    carried by their orders' own costs, so only their freight is taken (it
    lives on the bill, not the build). Every other invoice is a China
    supplier bill and is counted whole in the month it is dated: goods under
    parts, the bill's own shipping plus any freight and customs under freight,
    and what the bank took above the market rate under bank. Bills dated
    before the first recorded sale bought watches whose sales are not in this
    system, so they are reported, not charged."""
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        cols = _cols(conn, "invoices")
        if not cols:
            return

        def col(name, default="NULL"):
            return name if name in cols else default
        rows = conn.execute(
            f"SELECT substr(order_date,1,7), UPPER(COALESCE({col('currency')},'USD')), "
            f"COALESCE(total,0), {col('total_inr')}, COALESCE({col('freight_inr')},0), "
            f"COALESCE({col('customs_inr')},0), COALESCE({col('parsed_by')},''), "
            f"COALESCE({col('shipping_cost')},0), {col('exchange_rate')} FROM invoices").fetchall()
    finally:
        conn.close()
    for ym, ccy, total, total_inr, freight, customs, parsed_by, ship, rate in rows:
        dated = bool(ym) and len(ym) == 7
        if parsed_by == "supplier-queue":
            if ship and dated:
                rate = rate or (USD_INR if ccy == "USD" else 1.0)
                months.setdefault(ym, _blank())["freight"] += float(ship) * float(rate)
            continue
        total, ship = float(total), float(ship)
        bank = 0.0
        if ccy == "USD":
            goods, ship_inr = total * market, ship * market
            if total_inr is None:
                # fx_apply.py hasn't put an INR figure on this invoice yet, so
                # what the bank took is unknown, not zero.
                notes["invoices_without_inr"] += 1
            else:
                bank = float(total_inr) - goods
        elif total_inr is not None:
            goods = float(total_inr)
            ship_inr = goods * ship / total if total else 0.0
        elif ccy == "INR":
            goods, ship_inr = total, ship
        else:
            notes["invoices_without_inr"] += 1
            continue
        landing = float(freight) + float(customs)
        cost = goods + bank + landing
        if not dated or first_ym is None or ym < first_ym:
            notes["bills_before_records"] = round(notes.get("bills_before_records", 0) + cost, 2)
            continue
        m = months.setdefault(ym, _blank())
        m["parts"] += goods - ship_inr
        m["freight"] += ship_inr + landing
        m["bank"] += bank
        m["bills"] += cost


def _cost_orders(sold, months, notes, market):
    """Put the build supplier's cost on every sale. He assembles every watch
    and bills per build; when the owner has already paid the China supplier
    for the parts he charges less, so his bills and hers add up and never
    overlap (the owner, 2026-12-09). So:

      the order's own supplier cost, where he has entered one;
      nothing, for an Airtable order the China supplier (Nancy) made — her
        bills are counted whole in their months;
      otherwise the average of the builds that do have a cost, standing in
        for the bill he has not written yet. Working out a true cost per
        watch is not practical (the owner's call)."""
    known = [(o["cost"] * (USD_INR if o["ccy"] == "USD" else 1.0)) / o["qty"]
             for o in sold if o["cost"] is not None]
    avg_new = sum(known) / len(known) if known else None
    notes["avg_new_unit"] = round(avg_new, 2) if avg_new is not None else None
    notes["made_by_nancy"] = 0

    for o in sold:
        m = months.setdefault(o["ym"], _blank())
        # The same figures again per sales channel (the order's `source`), so
        # the page can filter by channel. Only what belongs to an order is
        # split; supplier bills and typed expenses are per month.
        c = m["ch"].setdefault(o["src"], {"orders": 0, "revenue": 0.0, "parts": 0.0,
                                          "freight": 0.0, "bank": 0.0, "received": 0.0,
                                          "est": 0.0, "est_orders": 0})

        def add(key, amount):
            m[key] += amount
            c[key] += amount
        m["rev_web" if o["web"] else "rev_direct"] += o["revenue"]
        c["revenue"] += o["revenue"]
        add("orders", 1)
        # Money that came in for this sale, booked in the month it sold (no
        # payment dates are recorded for Shopify or Airtable payments).
        add("received", o.get("received", 0.0))
        if o["cost"] is not None:
            if o["ccy"] == "USD":
                add("parts", o["cost"] * market)
                add("bank", o["cost"] * (USD_INR - market))
            else:
                add("parts", o["cost"])
        elif o["maker"] == "nancy":
            notes["made_by_nancy"] += 1
        elif avg_new is not None:
            est = avg_new * o["qty"]
            add("parts", est)
            add("est", est)
            add("est_orders", 1)
        else:
            notes["uncosted_orders"] += 1


def _expenses(db_path, months):
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        if not _cols(conn, "expenses"):
            return []
        rows = [dict(r) for r in conn.execute(
            "SELECT id, spent_on, category, amount_inr, note, actor FROM expenses "
            "ORDER BY spent_on DESC, id DESC")]
    finally:
        conn.close()
    for r in rows:
        ym = (r["spent_on"] or "")[:7]
        if len(ym) != 7:
            continue
        key = r["category"] if r["category"] in CATEGORY_KEYS else "other"
        months.setdefault(ym, _blank())["exp"][key] += float(r["amount_inr"] or 0)
    return rows


def compute(db_path=DB, suppliers_path=SUPPLIERS_DB, market=DEFAULT_MARKET, today=None):
    """The whole statement as plain data: one entry per month, oldest first,
    with no gaps, from the first month anything happened through this month."""
    months = {}
    notes = {"unpriced_orders": 0, "invoices_without_inr": 0, "uncosted_orders": 0,
             "airtable_unpriced": 0, "airtable_before_records": 0,
             "market_rate": market, "gst_rate": GST_RATE}
    errors = []
    sold = []
    try:
        sold = _sold_orders(db_path, notes)
    except sqlite3.Error as e:
        errors.append(f"orders: {e}")
    try:
        sold += _airtable_orders(notes)
    except (OSError, ValueError, KeyError, TypeError) as e:
        errors.append(f"airtable orders: {e}")
    first_ym = min([o["ym"] for o in sold] + [RECORDS_BEGIN])
    notes["first_month"] = first_ym
    try:
        _invoices(suppliers_path, months, notes, market, first_ym)
    except sqlite3.Error as e:
        errors.append(f"invoices: {e}")
    _cost_orders(sold, months, notes, market)
    expenses = []
    try:
        expenses = _expenses(db_path, months)
    except sqlite3.Error as e:
        errors.append(f"expenses: {e}")

    this_month = (today or datetime.date.today()).strftime("%Y-%m")
    out = []
    if months:
        for ym in _month_range(min(months), max(max(months), this_month)):
            m = months.get(ym) or _blank()
            revenue = m["rev_web"] + m["rev_direct"]
            cogs = m["parts"] + m["freight"] + m["bank"]
            selling = sum(m["exp"][k] for k, _, g in CATEGORIES if g == "selling")
            opex = sum(m["exp"][k] for k, _, g in CATEGORIES if g == "opex")
            gross = revenue - cogs
            out.append({"month": ym, "orders": m["orders"],
                        "rev_web": round(m["rev_web"], 2), "rev_direct": round(m["rev_direct"], 2),
                        "revenue": round(revenue, 2),
                        "parts": round(m["parts"], 2), "freight": round(m["freight"], 2),
                        "bank": round(m["bank"], 2), "cogs": round(cogs, 2),
                        "est": round(m["est"], 2), "est_orders": m["est_orders"],
                        "bills": round(m["bills"], 2), "received": round(m["received"], 2),
                        "gross": round(gross, 2),
                        "exp": {k: round(v, 2) for k, v in m["exp"].items()},
                        "ch": {src: {k: round(v, 2) for k, v in c.items()}
                               for src, c in m["ch"].items()},
                        "selling": round(selling, 2), "opex": round(opex, 2),
                        "net": round(gross - selling - opex, 2)})
    return {"months": out, "expenses": expenses[:200], "notes": notes, "errors": errors,
            "categories": [{"key": k, "label": l, "group": g} for k, l, g in CATEGORIES]}


def clean_expense(p):
    """Validate one expense from the form. Returns (row, None) or (None, why)."""
    spent_on = str(p.get("spent_on", "")).strip()[:10]
    try:
        datetime.date.fromisoformat(spent_on)
    except ValueError:
        return None, "pick the date it was spent"
    category = str(p.get("category", "")).strip().lower()
    if category not in CATEGORY_KEYS:
        return None, "pick a category"
    try:
        amount = float(p.get("amount_inr"))
    except (TypeError, ValueError):
        return None, "an amount in rupees is needed"
    if not 0 < amount < 1e9:
        return None, "amount should be a positive number of rupees"
    return {"spent_on": spent_on, "category": category, "amount_inr": round(amount, 2),
            "note": str(p.get("note", "")).strip()[:300]}, None


PAGE_CSS = """
  .pnl td,.pnl th{white-space:nowrap;}
  .pnl th:first-child,.pnl td:first-child{position:sticky;left:0;background:var(--card);z-index:1;
    box-shadow:-24px 0 0 var(--card);}  /* hides months scrolling through the panel's padding */
  .pnl tr.sub td{color:var(--muted);font-size:13px;}
  .pnl tr.sub td:first-child{padding-left:26px;}
  .pnl tr.tot td{font-weight:700;border-top:1px solid var(--border-2);}
  .pnl tr.pct td{color:var(--muted);font-size:12.5px;}
  .pnl td.neg{color:var(--bad);}
  .pnl td.sum,.pnl th.sum{border-left:1px solid var(--border-2);font-weight:650;}
  .pnl-note{color:var(--muted);font-size:13px;line-height:1.5;margin:10px 2px 0;}
  .pnl-warn{background:var(--accent-bg);color:var(--ink);border-radius:var(--r-s);padding:10px 13px;
    font-size:13.5px;margin-bottom:12px;}
  .xform{display:grid;grid-template-columns:150px 1fr 140px 2fr auto;gap:10px;padding:14px;align-items:end;}
  .xform label{display:flex;flex-direction:column;gap:5px;font-size:12px;color:var(--muted);font-weight:600;}
  .xform input,.xform select{font-size:14px;border:1px solid var(--border);border-radius:var(--r-s);
    background:var(--card);color:var(--ink);padding:9px 11px;min-width:0;width:100%;}
  .xform input:focus,.xform select:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-bg);}
  .xdel{background:none;border:0;color:var(--muted);cursor:pointer;font-size:13px;padding:4px 6px;}
  .xdel:hover{color:var(--bad);}
  .gsttog{display:inline-flex;align-items:center;gap:7px;font-size:13px;color:var(--body);cursor:pointer;}
  .gsttog input{accent-color:var(--accent);width:16px;height:16px;}
  .seg{display:inline-flex;border:1px solid var(--border);border-radius:var(--r-s);overflow-x:auto;max-width:100%;}
  .seg button{background:var(--card);color:var(--muted);border:0;padding:7px 12px;font-size:13px;cursor:pointer;
    white-space:nowrap;flex:none;}
  .pnl-bar{display:flex;flex-wrap:wrap;align-items:center;gap:10px 14px;margin-top:10px;}
  .pnl-pick,.pnl-custom label{display:inline-flex;align-items:center;gap:7px;font-size:13px;color:var(--body);}
  .pnl-custom{display:inline-flex;flex-wrap:wrap;gap:8px 12px;}
  .pnl-custom[hidden],.pnl-pick[hidden]{display:none;}
  .pnl-pick select,.pnl-custom input{font-size:13px;border:1px solid var(--border);border-radius:var(--r-s);
    background:var(--card);color:var(--ink);padding:6px 9px;}
  .seg button.on{background:var(--accent-bg);color:var(--ink);font-weight:650;}
  @media(max-width:760px){.xform{grid-template-columns:1fr 1fr;}.xform .wide{grid-column:1/-1;}
    /* the label column is pinned, so on a phone it must stay narrow enough
       to leave room for at least one month beside it */
    .pnl th:first-child,.pnl td:first-child{white-space:normal;min-width:112px;max-width:112px;font-size:12.5px;}
    .pnl tr.sub td:first-child{padding-left:14px;}}
"""

PAGE_JS = r"""
(function(){
  var API='/ops/agent/api', D=null, gst=false;
  // What the page is showing: period, custom from/to, grouping, channel, expense category.
  var V={p:'12',from:'',to:'',g:'m',ch:'',xc:''};
  try{gst=localStorage.getItem('pnl-gst')==='1';
    var saved=JSON.parse(localStorage.getItem('pnl-view')||'{}');
    Object.keys(V).forEach(function(k){if(typeof saved[k]==='string') V[k]=saved[k];});}catch(e){}
  function keep(){try{localStorage.setItem('pnl-view',JSON.stringify(V));}catch(e){}}
  function $(id){return document.getElementById(id);}
  function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  function inr(n){var v=Math.round(n||0);return (v<0?'−':'')+'₹'+Math.abs(v).toLocaleString('en-IN');}
  var MON=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
  function monthLabel(ym){var p=ym.split('-');return MON[+p[1]-1]+' '+p[0].slice(2);}
  function sum(ms,f){return ms.reduce(function(a,m){return a+f(m);},0);}
  function pct(a,b){return b?Math.round(a/b*100)+'%':'—';}

  // ---- which months, seen through which channel, added up into which columns
  function picked(all){
    if(!all.length||V.p==='all') return all;
    var last=all[all.length-1].month;
    if(V.p==='fy'){var y=+last.slice(0,4), start=(+last.slice(5,7)>=4?y:y-1)+'-04';
      return all.filter(function(m){return m.month>=start;});}
    if(V.p==='custom'){var a=V.from||all[0].month, b=V.to||last;
      if(a>b){var t=a;a=b;b=t;}
      return all.filter(function(m){return m.month>=a&&m.month<=b;});}
    return all.slice(-(+V.p||12));
  }
  var PER_ORDER=['orders','revenue','parts','freight','bank','est','est_orders','received'];
  function view(m){
    if(!V.ch) return m;
    var o={month:m.month,rev_web:0,rev_direct:0,selling:0,opex:0,exp:{}};
    PER_ORDER.forEach(function(f){o[f]=0;});
    Object.keys(m.ch||{}).forEach(function(k){
      if(V.ch==='direct'?k==='website':('s:'+k)!==V.ch) return;
      PER_ORDER.forEach(function(f){o[f]+=m.ch[k][f]||0;});});
    o.cogs=o.parts+o.freight+o.bank;o.gross=o.revenue-o.cogs;o.net=o.gross;
    return o;
  }
  var NUM=['orders','rev_web','rev_direct','revenue','parts','freight','bank','cogs','est','est_orders','bills','received','gross','selling','opex','net'];
  function bucketOf(ym){
    var y=+ym.slice(0,4), mo=+ym.slice(5,7);
    if(V.g==='q'){var q=Math.floor((mo-1)/3);
      return {k:y+'q'+q,label:MON[q*3]+'–'+MON[q*3+2]+' '+String(y).slice(2)};}
    if(V.g==='y'){var fy=mo>=4?y:y-1;
      return {k:'fy'+fy,label:'FY '+String(fy).slice(2)+'-'+String(fy+1).slice(2)};}
    return {k:ym,label:monthLabel(ym)};
  }
  function grouped(ms){
    var out=[],by={};
    ms.forEach(function(m){
      var b=bucketOf(m.month), o=by[b.k];
      if(!o){o=by[b.k]={label:b.label,exp:{}};NUM.forEach(function(f){o[f]=0;});out.push(o);}
      NUM.forEach(function(f){o[f]+=m[f]||0;});
      Object.keys(m.exp||{}).forEach(function(c){o.exp[c]=(o.exp[c]||0)+m.exp[c];});});
    return out;
  }
  function chanName(k){return k==='website'?'Website':k==='cc'?'CC':(k?k.charAt(0).toUpperCase()+k.slice(1):'No source set');}

  function row(label,ms,f,opt){
    opt=opt||{};
    var cells=ms.map(function(m){var v=f(m);
      return '<td class="n num'+(v<0?' neg':'')+'">'+(opt.cost&&!v?'—':inr(opt.cost?-v:v))+'</td>';}).join('');
    var t=sum(ms,f);
    return '<tr class="'+(opt.cls||'')+'"><td>'+esc(label)+'</td>'+cells+
      '<td class="n num sum'+(t<0?' neg':'')+'">'+(opt.cost&&!t?'—':inr(opt.cost?-t:t))+'</td></tr>';
  }
  function pctRow(label,ms,f){
    return '<tr class="pct"><td>'+esc(label)+'</td>'+ms.map(function(m){
      return '<td class="n num">'+pct(f(m),m.revenue)+'</td>';}).join('')+
      '<td class="n num sum">'+pct(sum(ms,f),sum(ms,function(m){return m.revenue;}))+'</td></tr>';
  }

  function render(){
    var all=D.months, sel=picked(all), ms=grouped(sel.map(view)), cats=D.categories, chan=!!V.ch;
    var warn=[];
    if(D.notes.airtable_unpriced) warn.push(D.notes.airtable_unpriced+' Airtable order(s) have no selling price and are not in revenue.');
    if(D.notes.airtable_before_records) warn.push(D.notes.airtable_before_records+' Airtable order(s) entered before '+monthLabel(D.notes.first_month)+' are left out, like the supplier bills from then.');
    if(D.notes.unpriced_orders) warn.push(D.notes.unpriced_orders+' order(s) have no price and are not in revenue — add the price on the order form.');
    if(D.notes.invoices_without_inr) warn.push(D.notes.invoices_without_inr+' supplier invoice(s) have no rupee amount yet, so their bank cost is missing.');
    if(D.notes.uncosted_orders) warn.push(D.notes.uncosted_orders+' order(s) carry no cost at all — there is no supplier cost and nothing to average from yet.');
    if(D.notes.bills_before_records) warn.push(inr(D.notes.bills_before_records)+' of China supplier bills dated before '+(D.notes.first_month?monthLabel(D.notes.first_month):'the first sale')+' is not in this statement: order records only begin then, so the sales those bills paid for are not here either.');
    if(D.errors&&D.errors.length) warn.push('Some data could not be read: '+D.errors.join('; '));
    $('warn').innerHTML=warn.map(function(w){return '<div class="pnl-warn">'+esc(w)+'</div>';}).join('');
    $('chnote').textContent=chan?'Showing one channel. China supplier bills, freight and the expenses you type in are recorded per month, not per order, so this view leaves them out.':'';

    if(!ms.length){$('kpis').innerHTML='';$('basis').textContent='';
      $('stmt').innerHTML='<div class="empty" style="padding:22px">'+(all.length?'No months in this range — widen the dates.':'Nothing to report yet — no orders, invoices or expenses.')+'</div>';
      renderExpenses();return;}

    var gf=gst&&!chan?D.notes.gst_rate/(100+D.notes.gst_rate):0;
    function gstOf(m){return m.revenue*gf;}
    function netOf(m){return m.net-gstOf(m);}
    function exGst(m){return m.revenue-gstOf(m);}
    var rev=sum(ms,function(m){return m.revenue;}), gross=sum(ms,function(m){return m.gross;}),
        net=sum(ms,netOf), orders=sum(ms,function(m){return m.orders;});
    var first=sel[0].month, lastSel=sel[sel.length-1].month;
    var span=(first===lastSel?monthLabel(first):monthLabel(first)+' – '+monthLabel(lastSel));
    var cur=view(sel[sel.length-1]), isNow=lastSel===all[all.length-1].month;
    var got=sum(ms,function(m){return m.received||0;});
    var cards=[['Revenue',inr(rev),span+' · '+orders+' orders · '+inr(got)+' received']];
    if(chan) cards.push(['Builds & parts',inr(sum(ms,function(m){return m.cogs;})),pct(sum(ms,function(m){return m.cogs;}),rev)+' of revenue'],
      ['Profit before freight & expenses',inr(gross),pct(gross,rev)+' of revenue']);
    else cards.push(['Gross profit',inr(gross),pct(gross,rev)+' of revenue'],
      [gst?'Net profit after GST':'Net profit',inr(net),pct(net,sum(ms,exGst))+' of revenue'+(gst?' ex GST':'')]);
    cards.push(isNow&&sel.length>1?[monthLabel(lastSel)+' so far',inr(netOf(cur)),'on '+inr(cur.revenue)+' revenue']
      :['Average order',inr(orders?rev/orders:0),orders+' orders in this range']);
    $('kpis').innerHTML=cards.map(function(k){return '<div class="kpi"><div class="kpi-top"><span class="label">'+esc(k[0])+
      '</span></div><div class="val num">'+k[1]+'</div><div class="ctx">'+esc(k[2])+'</div></div>';}).join('');

    var h='<table class="pnl"><thead><tr><th></th>'+ms.map(function(m){
      return '<th class="n">'+esc(m.label)+'</th>';}).join('')+'<th class="n sum">Total</th></tr></thead><tbody>';
    h+=row('Revenue',ms,function(m){return m.revenue;},{cls:'tot'});
    if(!chan){
      h+=row('Website',ms,function(m){return m.rev_web;},{cls:'sub'});
      h+=row('Direct (form, WhatsApp, Instagram, Airtable list)',ms,function(m){return m.rev_direct;},{cls:'sub'});
    }
    h+=row('Money received so far',ms,function(m){return m.received||0;},{cls:'sub'});
    h+=row('Not yet received or not recorded',ms,function(m){return m.revenue-(m.received||0);},{cls:'sub'});
    h+='<tr class="pct"><td>Orders</td>'+ms.map(function(m){return '<td class="n num">'+m.orders+'</td>';}).join('')+
      '<td class="n num sum">'+orders+'</td></tr>';
    h+=row('Builds & parts',ms,function(m){return m.parts;},{cost:1});
    if(!chan||sum(ms,function(m){return m.freight;}))
      h+=row('Freight & customs',ms,function(m){return m.freight;},{cost:1});
    if(!chan||sum(ms,function(m){return m.bank;}))
      h+=row('Bank FX & transfer',ms,function(m){return m.bank;},{cost:1});
    if(!chan&&sum(ms,function(m){return m.bills;}))
      h+=row('of the cost lines above, from China supplier bills',ms,function(m){return m.bills;},{cost:1,cls:'sub'});
    if(sum(ms,function(m){return m.est;}))
      h+=row('of the cost lines above, estimated from an average',ms,function(m){return m.est;},{cost:1,cls:'sub'});
    h+=row(chan?'Profit before freight & expenses':'Gross profit',ms,function(m){return m.gross;},{cls:'tot'});
    h+=pctRow(chan?'Margin':'Gross margin',ms,function(m){return m.gross;});
    if(!chan){
      cats.forEach(function(c){
        h+=row(c.label,ms,function(m){return m.exp[c.key]||0;},{cost:1});});
      h+=row('Net profit',ms,function(m){return m.net;},{cls:'tot'});
      h+=pctRow('Net margin',ms,function(m){return m.net;});
      if(gst){
        h+=row('GST inside sales ('+D.notes.gst_rate+'%)',ms,gstOf,{cost:1});
        h+=row('Net profit after GST',ms,netOf,{cls:'tot'});
        h+='<tr class="pct"><td>Net margin, ex GST</td>'+ms.map(function(m){
          return '<td class="n num">'+pct(netOf(m),exGst(m))+'</td>';}).join('')+
          '<td class="n num sum">'+pct(net,sum(ms,exGst))+'</td></tr>';
      }
    }
    $('stmt').innerHTML=h+'</tbody></table>';
    var n=D.notes, est=sum(ms,function(m){return m.est_orders;}), basis=[];
    if(est) basis.push(est+' of the '+orders+' order(s) shown have no build bill yet, so they use '+inr(n.avg_new_unit)+' a watch, the average of the builds already billed. The real figure replaces it when the bill is entered.');
    if(n.airtable_orders) basis.push(n.airtable_orders+' sale(s) from March to May 2026 come from the Airtable order list (copied '+(n.airtable_pulled_at||'')+'); '+(n.made_by_nancy||0)+' of them were made by Nancy, so her bills are their cost and no average is added.');
    basis.push('Money received counts what Shopify collected, the payments entered on an order in Labs OS, and the advance and balance written in the Airtable list, each in the month the order was placed. Cash on delivery paid to the courier and payments never entered do not show, so "not yet received" also holds money that came in but was not recorded.');
    $('basis').textContent=basis.join(' ');
    var sc=$('stmt');sc.scrollLeft=sc.scrollWidth;
    renderExpenses();
  }

  function renderExpenses(){
    var lab={};D.categories.forEach(function(c){lab[c.key]=c.label;});
    var sel=picked(D.months), a=sel.length?sel[0].month:'', b=sel.length?sel[sel.length-1].month:'';
    var list=D.expenses.filter(function(e){var ym=String(e.spent_on||'').slice(0,7);
      return (!V.xc||e.category===V.xc)&&a&&ym>=a&&ym<=b;});
    var rows=list.map(function(e){
      return '<tr><td class="num">'+esc(e.spent_on)+'</td><td>'+esc(lab[e.category]||e.category)+
        '</td><td>'+esc(e.note||'—')+'</td><td class="n num">'+inr(e.amount_inr)+
        '</td><td class="n"><button class="xdel" data-id="'+(+e.id)+'" title="Remove this expense">Remove</button></td></tr>';
    }).join('');
    $('xrows').innerHTML=rows||'<tr><td colspan="5" class="empty">'+(D.expenses.length?'No expenses match these filters.':'No expenses entered yet.')+'</td></tr>';
    $('xcount').textContent=D.expenses.length?list.length+' of '+D.expenses.length+' shown · '+
      inr(sum(list,function(e){return +e.amount_inr||0;}))+(D.expenses.length>=200?' · only the latest 200 are listed here':''):'';
  }

  // ---- controls
  function setOn(id,attr,val){Array.prototype.forEach.call($(id).children,function(c){
    c.classList.toggle('on',c.getAttribute(attr)===val);});}
  function fillChannels(){
    var seen={};D.months.forEach(function(m){Object.keys(m.ch||{}).forEach(function(k){seen[k]=1;});});
    var keys=Object.keys(seen).sort();
    // An older server answer has no channel split; then there is nothing to offer.
    if(!keys.length){$('chanwrap').hidden=true;V.ch='';return;}
    var opts=[['','All channels']];
    if(seen.website) opts.push(['s:website','Website']);
    if(keys.some(function(k){return k!=='website';})) opts.push(['direct','Direct (everything else)']);
    keys.forEach(function(k){if(k!=='website') opts.push(['s:'+k,'· '+chanName(k)]);});
    if(!opts.some(function(o){return o[0]===V.ch;})) V.ch='';
    $('chan').innerHTML=opts.map(function(o){return '<option value="'+esc(o[0])+'">'+esc(o[1])+'</option>';}).join('');
    $('chanwrap').hidden=false;
  }
  function sync(){
    setOn('range','data-p',V.p);setOn('group','data-g',V.g);
    $('custom').hidden=V.p!=='custom';
    if(D&&D.months.length){
      var lo=D.months[0].month, hi=D.months[D.months.length-1].month;
      $('from').min=$('to').min=lo;$('from').max=$('to').max=hi;
      $('from').value=V.from||lo;$('to').value=V.to||hi;
    }
    $('chan').value=V.ch;$('xf-cat').value=V.xc;
    $('gstwrap').style.opacity=V.ch?'.45':'';
    keep();
    if(D) render();
  }

  async function call(path,body){
    var res=await fetch(API+path,body?{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body)}:undefined);
    var d=await res.json().catch(function(){return {};});
    if(!res.ok) throw new Error(d.error||('request failed ('+res.status+')'));
    return d;
  }
  async function load(){
    try{D=await call('/pnl');fillChannels();sync();}
    catch(e){$('kpis').innerHTML='';
      $('stmt').innerHTML='<div class="empty" style="padding:22px">'+esc(e.message)+'</div>';}
  }

  $('x-date').value=new Date(Date.now()-new Date().getTimezoneOffset()*60000).toISOString().slice(0,10);
  $('xform').addEventListener('submit',async function(ev){
    ev.preventDefault();
    var b=$('x-save');b.disabled=true;$('x-msg').textContent='';
    try{
      D=await call('/pnl/expense/save',{spent_on:$('x-date').value,category:$('x-cat').value,
        amount_inr:$('x-amt').value,note:$('x-note').value});
      $('x-amt').value='';$('x-note').value='';render();
    }catch(e){$('x-msg').textContent=e.message;}
    b.disabled=false;
  });
  $('xrows').addEventListener('click',async function(ev){
    var b=ev.target.closest('.xdel');if(!b) return;
    if(!confirm('Remove this expense from the P&L?')) return;
    try{D=await call('/pnl/expense/delete',{id:+b.dataset.id});render();}
    catch(e){alert(e.message);}
  });
  $('gst').checked=gst;
  $('gst').addEventListener('change',function(){gst=this.checked;
    try{localStorage.setItem('pnl-gst',gst?'1':'0');}catch(e){}
    if(D) render();});
  $('range').addEventListener('click',function(ev){
    var b=ev.target.closest('button');if(!b) return;V.p=b.getAttribute('data-p');sync();});
  $('group').addEventListener('click',function(ev){
    var b=ev.target.closest('button');if(!b) return;V.g=b.getAttribute('data-g');sync();});
  $('from').addEventListener('change',function(){V.from=this.value;V.p='custom';sync();});
  $('to').addEventListener('change',function(){V.to=this.value;V.p='custom';sync();});
  $('chan').addEventListener('change',function(){V.ch=this.value;sync();});
  $('xf-cat').addEventListener('change',function(){V.xc=this.value;sync();});
  sync();
  load();
})();
"""


def build():
    import html
    from hub_shell import HUB_STYLE, hub_header, hub_footer, WHOAMI_JS

    opts = "".join(f'<option value="{k}">{html.escape(l)}</option>' for k, l, _ in CATEGORIES)
    generated = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    doc = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><title>P&amp;L — Labs OS</title>
<style>{HUB_STYLE}{PAGE_CSS}</style></head>
<body>
<div class="wrap">
  {hub_header("pnl")}
  <main>
    <div class="page-head">
      <h1 class="page-title">P&amp;L</h1>
      <p class="page-sub">What came in, what it cost, and what was left — month by month.</p>
      <div class="head-controls">
        <div class="seg" id="range"><button data-p="1">This month</button><button data-p="3">3 months</button><button data-p="6">6 months</button><button data-p="12" class="on">12 months</button><button data-p="fy">This financial year</button><button data-p="all">All time</button><button data-p="custom">Custom</button></div>
        <span class="pnl-custom" id="custom" hidden><label>From <input type="month" id="from"></label><label>To <input type="month" id="to"></label></span>
      </div>
      <div class="pnl-bar">
        <div class="seg" id="group"><button data-g="m" class="on">By month</button><button data-g="q">By quarter</button><button data-g="y">By year</button></div>
        <label class="pnl-pick" id="chanwrap" hidden>Channel <select id="chan"></select></label>
        <label class="gsttog" id="gstwrap"><input type="checkbox" id="gst"> Take out GST ({GST_RATE:.0f}%)</label>
        <span class="refreshed num">figures are live · page built {generated}</span>
      </div>
    </div>
    <div id="warn"></div>
    <section><div class="kpis" id="kpis"></div></section>
    <section><h2>Statement</h2><div class="panel tscroll" id="stmt"><div class="empty" style="padding:22px">Loading…</div></div>
      <p class="pnl-note" id="chnote"></p>
      <p class="pnl-note" id="basis"></p>
      <p class="pnl-note">A build carries its supplier bill in the month the watch sold. A China supplier bill is counted whole in the month it is dated, whether those watches have sold yet or not. A cost in dollars is valued at ₹{DEFAULT_MARKET:.0f}/USD, and what the bank charged above that (up to ₹{USD_INR:.0f}) is the Bank FX line. The GST switch treats every sale as GST-inclusive.</p>
    </section>
    <section><h2>Add an expense</h2>
      <form class="panel xform" id="xform">
        <label>Date<input type="date" id="x-date" required></label>
        <label>Category<select id="x-cat">{opts}</select></label>
        <label>Amount (₹)<input type="number" id="x-amt" min="1" step="0.01" inputmode="decimal" required></label>
        <label class="wide">Note<input type="text" id="x-note" maxlength="300" placeholder="e.g. Delhivery July invoice"></label>
        <button class="btn" id="x-save" type="submit">Add</button>
      </form>
      <p class="pnl-note" id="x-msg" role="status" aria-live="polite"></p>
    </section>
    <section><h2>Expenses entered</h2>
      <div class="pnl-bar" style="margin:0 0 10px"><label class="pnl-pick">Category <select id="xf-cat"><option value="">All categories</option>{opts}</select></label>
        <span class="pnl-note" id="xcount" style="margin:0"></span></div>
      <div class="panel tscroll"><table>
      <thead><tr><th>Date</th><th>Category</th><th>Note</th><th class="n">Amount</th><th></th></tr></thead>
      <tbody id="xrows"></tbody></table></div></section>
    {hub_footer()}
  </main>
</div>
<script>{PAGE_JS}</script>
<script>{WHOAMI_JS}</script>
</body></html>"""
    tmp = OUT + ".tmp"
    with open(tmp, "w") as f:
        f.write(doc)
    os.replace(tmp, OUT)
    os.system(f"chown www-data:www-data {OUT}")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    build()
