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
  Parts          supplier invoices in suppliers.db, at the market rate.
  Bank FX        the same invoices: what was actually debited minus what the
                 goods cost at the market rate. total_inr already contains
                 this, so it is split OUT of parts, never added on top.
  Freight/customs  per-invoice columns in suppliers.db.
  Everything else  typed in by hand (the `expenses` table) — courier, gateway
                 fees, ads, software, salaries. No system records these yet.

Parts are charged to the month the invoice is dated, not the month the watch
sold. A month with a big parts order looks worse than it was and the months
selling that stock look better; the totals column is the fair read.

Stdlib only for compute(): the agent server runs on system python and imports
this module directly.
"""
import datetime
import os
import sqlite3
import sys
import time

sys.path.insert(0, "/root/ops-dashboard")
from fx_apply import DEFAULT_MARKET

DB = "/root/ops-dashboard/data/hermes.db"
SUPPLIERS_DB = "/root/ops-dashboard/data/suppliers.db"
OUT = "/var/www/ops/pnl.html"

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


def _revenue(db_path, months, notes):
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        cols = _cols(conn, "orders")
        if not cols:
            return
        stock = "COALESCE(is_stock,0)" if "is_stock" in cols else "0"
        fin = "LOWER(COALESCE(financial_status,''))" if "financial_status" in cols else "''"
        src = "LOWER(COALESCE(source,''))" if "source" in cols else "''"
        rows = conn.execute(
            f"SELECT substr(received_at,1,7), {src}, price_inr, COALESCE(quantity,1), "
            f"LOWER(COALESCE(status,'')), {fin}, {stock} FROM orders "
            "WHERE received_at IS NOT NULL").fetchall()
    finally:
        conn.close()
    for ym, source, price, qty, status, fin_status, is_stock in rows:
        if not ym or len(ym) != 7 or is_stock:
            continue
        if status == "cancelled" or fin_status in DEAD_FINANCIAL:
            continue
        if price is None:
            # A sale with no price typed in. Counting it as zero would quietly
            # understate the month, so it is reported rather than hidden.
            notes["unpriced_orders"] += 1
            continue
        m = months.setdefault(ym, _blank())
        m["rev_web" if source == "website" else "rev_direct"] += float(price) * (qty or 1)
        m["orders"] += 1


def _sourcing(db_path, months, notes, market):
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        cols = _cols(conn, "invoices")
        if not cols:
            return

        def col(name, default="NULL"):
            return name if name in cols else default
        rows = conn.execute(
            f"SELECT substr(order_date,1,7), UPPER(COALESCE({col('currency', chr(39) + 'USD' + chr(39))},'USD')), "
            f"COALESCE(total,0), {col('total_inr')}, COALESCE({col('freight_inr', '0')},0), "
            f"COALESCE({col('customs_inr', '0')},0) FROM invoices "
            "WHERE order_date IS NOT NULL").fetchall()
    finally:
        conn.close()
    for ym, ccy, total, total_inr, freight, customs in rows:
        if not ym or len(ym) != 7:
            continue
        m = months.setdefault(ym, _blank())
        m["freight"] += float(freight) + float(customs)
        if ccy == "USD":
            goods = float(total) * market
            m["parts"] += goods
            if total_inr is None:
                # fx_apply.py hasn't put an INR figure on this invoice yet, so
                # what the bank took is unknown, not zero.
                notes["invoices_without_inr"] += 1
            else:
                m["bank"] += float(total_inr) - goods
        elif total_inr is not None:
            m["parts"] += float(total_inr)
        elif ccy == "INR":
            m["parts"] += float(total)
        else:
            notes["invoices_without_inr"] += 1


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
    notes = {"unpriced_orders": 0, "invoices_without_inr": 0, "market_rate": market}
    errors = []
    for label, fn in (("orders", lambda: _revenue(db_path, months, notes)),
                      ("invoices", lambda: _sourcing(suppliers_path, months, notes, market))):
        try:
            fn()
        except sqlite3.Error as e:
            errors.append(f"{label}: {e}")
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
                        "gross": round(gross, 2),
                        "exp": {k: round(v, 2) for k, v in m["exp"].items()},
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
  .seg{display:inline-flex;border:1px solid var(--border);border-radius:var(--r-s);overflow:hidden;}
  .seg button{background:var(--card);color:var(--muted);border:0;padding:7px 12px;font-size:13px;cursor:pointer;}
  .seg button.on{background:var(--accent-bg);color:var(--ink);font-weight:650;}
  @media(max-width:760px){.xform{grid-template-columns:1fr 1fr;}.xform .wide{grid-column:1/-1;}
    /* the label column is pinned, so on a phone it must stay narrow enough
       to leave room for at least one month beside it */
    .pnl th:first-child,.pnl td:first-child{white-space:normal;min-width:112px;max-width:112px;font-size:12.5px;}
    .pnl tr.sub td:first-child{padding-left:14px;}}
"""

PAGE_JS = r"""
(function(){
  var API='/ops/agent/api', D=null, range=12;
  function $(id){return document.getElementById(id);}
  function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  function inr(n){var v=Math.round(n||0);return (v<0?'−':'')+'₹'+Math.abs(v).toLocaleString('en-IN');}
  function monthLabel(ym){var p=ym.split('-');
    return ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][+p[1]-1]+' '+p[0].slice(2);}
  function sum(ms,f){return ms.reduce(function(a,m){return a+f(m);},0);}
  function pct(a,b){return b?Math.round(a/b*100)+'%':'—';}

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
    var all=D.months, ms=range?all.slice(-range):all, cats=D.categories;
    var warn=[];
    if(D.notes.unpriced_orders) warn.push(D.notes.unpriced_orders+' order(s) have no price and are not in revenue — add the price on the order form.');
    if(D.notes.invoices_without_inr) warn.push(D.notes.invoices_without_inr+' supplier invoice(s) have no rupee amount yet, so their bank cost is missing.');
    if(D.errors&&D.errors.length) warn.push('Some data could not be read: '+D.errors.join('; '));
    $('warn').innerHTML=warn.map(function(w){return '<div class="pnl-warn">'+esc(w)+'</div>';}).join('');

    if(!ms.length){$('kpis').innerHTML='';
      $('stmt').innerHTML='<div class="empty" style="padding:22px">Nothing to report yet — no orders, invoices or expenses.</div>';
      renderExpenses();return;}

    var rev=sum(ms,function(m){return m.revenue;}), gross=sum(ms,function(m){return m.gross;}),
        net=sum(ms,function(m){return m.net;}), cur=all[all.length-1];
    var span=range&&all.length>range?'last '+range+' months':'all '+ms.length+' month(s)';
    $('kpis').innerHTML=[
      ['Revenue',inr(rev),span+' · '+sum(ms,function(m){return m.orders;})+' orders'],
      ['Gross profit',inr(gross),pct(gross,rev)+' of revenue'],
      ['Net profit',inr(net),pct(net,rev)+' of revenue'],
      [monthLabel(cur.month)+' so far',inr(cur.net),'on '+inr(cur.revenue)+' revenue']
    ].map(function(k){return '<div class="kpi"><div class="kpi-top"><span class="label">'+esc(k[0])+
      '</span></div><div class="val num">'+k[1]+'</div><div class="ctx">'+esc(k[2])+'</div></div>';}).join('');

    var h='<table class="pnl"><thead><tr><th></th>'+ms.map(function(m){
      return '<th class="n">'+monthLabel(m.month)+'</th>';}).join('')+'<th class="n sum">Total</th></tr></thead><tbody>';
    h+=row('Revenue',ms,function(m){return m.revenue;},{cls:'tot'});
    h+=row('Website',ms,function(m){return m.rev_web;},{cls:'sub'});
    h+=row('Direct (form, WhatsApp, Instagram)',ms,function(m){return m.rev_direct;},{cls:'sub'});
    h+=row('Parts, at market rate',ms,function(m){return m.parts;},{cost:1});
    h+=row('Freight & customs',ms,function(m){return m.freight;},{cost:1});
    h+=row('Bank FX & transfer',ms,function(m){return m.bank;},{cost:1});
    h+=row('Gross profit',ms,function(m){return m.gross;},{cls:'tot'});
    h+=pctRow('Gross margin',ms,function(m){return m.gross;});
    cats.forEach(function(c){
      h+=row(c.label,ms,function(m){return m.exp[c.key]||0;},{cost:1});});
    h+=row('Net profit',ms,function(m){return m.net;},{cls:'tot'});
    h+=pctRow('Net margin',ms,function(m){return m.net;});
    $('stmt').innerHTML=h+'</tbody></table>';
    var sc=$('stmt');sc.scrollLeft=sc.scrollWidth;
    renderExpenses();
  }

  function renderExpenses(){
    var lab={};D.categories.forEach(function(c){lab[c.key]=c.label;});
    var rows=D.expenses.map(function(e){
      return '<tr><td class="num">'+esc(e.spent_on)+'</td><td>'+esc(lab[e.category]||e.category)+
        '</td><td>'+esc(e.note||'—')+'</td><td class="n num">'+inr(e.amount_inr)+
        '</td><td class="n"><button class="xdel" data-id="'+(+e.id)+'" title="Remove this expense">Remove</button></td></tr>';
    }).join('');
    $('xrows').innerHTML=rows||'<tr><td colspan="5" class="empty">No expenses entered yet.</td></tr>';
  }

  async function call(path,body){
    var res=await fetch(API+path,body?{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body)}:undefined);
    var d=await res.json().catch(function(){return {};});
    if(!res.ok) throw new Error(d.error||('request failed ('+res.status+')'));
    return d;
  }
  async function load(){
    try{D=await call('/pnl');render();}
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
  $('range').addEventListener('click',function(ev){
    var b=ev.target.closest('button');if(!b||!D) return;
    range=+b.dataset.n;
    Array.prototype.forEach.call(this.children,function(c){c.classList.toggle('on',c===b);});
    render();
  });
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
        <div class="seg" id="range"><button data-n="12" class="on">12 months</button><button data-n="0">All time</button></div>
        <span class="refreshed num">figures are live · page built {generated}</span>
      </div>
    </div>
    <div id="warn"></div>
    <section><div class="kpis" id="kpis"></div></section>
    <section><h2>Statement</h2><div class="panel tscroll" id="stmt"><div class="empty" style="padding:22px">Loading…</div></div>
      <p class="pnl-note">Parts are charged to the month the supplier invoice is dated, not the month the watch sold, so read single months with care and trust the Total column. Parts are valued at ₹{DEFAULT_MARKET:.0f}/USD; anything the bank charged above that is the Bank FX line.</p>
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
    <section><h2>Expenses entered</h2><div class="panel tscroll"><table>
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
