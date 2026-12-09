#!/usr/bin/env python3
"""Website visits: admin tool. Renders /var/www/ops/visits.html (3 Dec 2026, website roadmap Part 2).

One visit to timelabsco.in at a time, start to finish: where it came from, every page, tap, photo, scroll depth,
cart add and Shiprocket popup step, and how much data the visit made. Reads tl-pulse's read API through
/ops/visits-api/, which nginx puts behind the per-path page gate (admin only, fails closed).

Everything shown comes from website visitors, so every value is escaped before it reaches the page: a tap label is
whatever text was on the button, and a crafted one must not run as HTML here.
"""
import os
import sys

sys.path.insert(0, "/root/ops-dashboard")
from hub_shell import HUB_STYLE, hub_header, hub_footer, WHOAMI_JS

OUT = "/var/www/ops/visits.html"
MONTHLY_VISITS = 14400   # human sessions, 2 Nov to 2 Dec 2026 (baseline-2026-12-02.md)


def build():
    doc = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><title>Website visits · Labs OS</title>
<style>{HUB_STYLE}
  .wv-find{{display:flex;gap:8px;flex-wrap:wrap;margin:4px 0 14px;}}
  .wv-find input{{flex:1;min-width:180px;font:inherit;font-size:14px;padding:10px 12px;border:1px solid var(--border);border-radius:10px;background:var(--card);color:var(--ink);}}
  .wv-find button,.wv-btn{{font:inherit;font-size:13.5px;font-weight:650;padding:10px 14px;border-radius:10px;border:1px solid var(--border);background:var(--card);color:var(--ink);cursor:pointer;}}
  .wv-find button.primary{{background:var(--accent);border-color:var(--accent);color:#fff;}}
  .wv-hint{{font-size:12.5px;color:var(--muted);margin:-6px 0 16px;line-height:1.5;}}
  .wv-hint code{{font-size:12px;}}
  .wv-stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:18px;}}
  .wv-stat{{border:1px solid var(--border);border-radius:var(--r);background:var(--card);padding:11px 13px;}}
  .wv-stat b{{display:block;font-size:20px;font-variant-numeric:tabular-nums;letter-spacing:-.01em;}}
  .wv-stat span{{font-size:12px;color:var(--muted);}}
  .wv-bar{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:6px 0 8px;}}
  .wv-bar h2{{font-size:15px;margin:0;flex:1;}}
  .wv-bar label{{font-size:12.5px;color:var(--muted);display:inline-flex;gap:6px;align-items:center;cursor:pointer;}}
  .wv-list{{border:1px solid var(--border);border-radius:var(--r);background:var(--card);overflow:hidden;box-shadow:var(--shadow);}}
  .wv-row{{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 12px;padding:10px 13px;border-bottom:1px solid var(--border);cursor:pointer;}}
  .wv-row:last-child{{border-bottom:none;}} .wv-row:hover{{background:var(--card-2);}}
  .wv-row .l1{{font-size:13.5px;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}}
  .wv-row .l2{{font-size:12px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}}
  .wv-row .r{{font-size:12px;color:var(--muted);text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap;}}
  .tag{{display:inline-block;font-size:10px;font-weight:700;letter-spacing:.03em;text-transform:uppercase;padding:2px 6px;border-radius:5px;margin-left:4px;vertical-align:1px;background:var(--card-2);color:var(--muted);}}
  .tag.test{{background:#e8f0ff;color:#2450a8;}} .tag.buy{{background:#fdf1dc;color:#8a5a00;}} .tag.order{{background:#e3f4e8;color:#1d6b3a;}} .tag.bot{{background:#f6e6e6;color:#8a2a2a;}}
  @media (prefers-color-scheme:dark){{.tag.test{{background:#1d2a44;color:#9fbaf0;}}.tag.buy{{background:#3a2c10;color:#f0c674;}}.tag.order{{background:#16301f;color:#8fd6a6;}}.tag.bot{{background:#3a1c1c;color:#f0a0a0;}}}}
  .wv-empty{{padding:22px;text-align:center;color:var(--muted);font-size:13.5px;}}
  .wv-detail{{display:none;margin-top:4px;}} .wv-detail.on{{display:block;}}
  .wv-back{{margin-bottom:12px;}}
  .wv-sum{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px 16px;border:1px solid var(--border);border-radius:var(--r);background:var(--card);padding:13px 14px;margin-bottom:12px;}}
  .wv-sum div{{min-width:0;}} .wv-sum span{{display:block;font-size:11.5px;color:var(--muted);}} .wv-sum b{{font-size:13.5px;font-weight:600;overflow-wrap:anywhere;}}
  .wv-data{{border:1px solid var(--border);border-radius:var(--r);background:var(--card-2);padding:12px 14px;font-size:13px;line-height:1.55;margin-bottom:14px;}}
  .wv-data b{{font-variant-numeric:tabular-nums;}}
  .wv-live{{font-size:12px;color:var(--muted);margin-left:8px;}}
  .wv-others{{font-size:13px;margin:-4px 0 10px;}}
  .wv-others:empty{{display:none;}}
  .wv-others a{{color:var(--accent,#8a5a14);font-weight:600;}}
  .wv-tl{{list-style:none;margin:0;padding:0;border:1px solid var(--border);border-radius:var(--r);background:var(--card);overflow:hidden;}}
  .wv-tl li{{display:grid;grid-template-columns:52px 26px minmax(0,1fr);gap:8px;padding:8px 12px;border-bottom:1px solid var(--border);font-size:13px;align-items:baseline;}}
  .wv-tl li:last-child{{border-bottom:none;}}
  .wv-tl .t{{color:var(--muted);font-variant-numeric:tabular-nums;font-size:12px;}}
  .wv-tl .pg{{font-size:10.5px;font-weight:700;color:var(--muted);text-align:center;border:1px solid var(--border);border-radius:5px;padding:1px 0;}}
  .wv-tl .w{{overflow-wrap:anywhere;}} .wv-tl .w small{{color:var(--muted);}}
  .wv-tl li.k-page{{background:var(--card-2);}} .wv-tl li.k-page .w{{font-weight:600;}}
  .wv-tl li.k-key .w{{font-weight:650;color:var(--accent);}}
  .wv-tl li.k-faint .w{{color:var(--muted);}}
  .wv-tl li.k-err .w{{color:#b42318;}}
  .wv-raw{{font-size:12px;color:var(--muted);margin-top:10px;}}
  .wv-raw pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:11.5px;background:var(--card-2);border-radius:8px;padding:10px;max-height:420px;overflow:auto;}}
</style></head>
<body>
<div class="wrap">
  {hub_header("tools")}
  <main>
    <div class="page-head">
      <h1 class="page-title">Website visits</h1>
      <p class="page-sub">One visit to timelabsco.in at a time: where it came from, every page, tap, photo and scroll, cart adds and the checkout popup. For totals across all visits, open <a href="/ops/insights.html">Website insights</a>.</p>
    </div>
    <form class="wv-find" id="find">
      <input id="q" placeholder="Test code (for example SCH-01) or visit id" autocomplete="off" autocapitalize="characters" spellcheck="false">
      <button class="primary" type="submit">Find visit</button>
    </form>
    <p class="wv-hint">Make a test link by adding <code>?tl_test=YOURCODE</code> to any timelabsco.in address. Everything done in that visit appears here within about 10 seconds.</p>
    <div class="wv-stats" id="stats"></div>

    <section id="listView">
      <div class="wv-bar">
        <h2>Latest visits</h2>
        <label><input type="checkbox" id="optTests" checked> tests</label>
        <label><input type="checkbox" id="optPreviews" checked> draft-theme previews</label>
        <label><input type="checkbox" id="optBots"> robots</label>
      </div>
      <div class="wv-list" id="list"><div class="wv-empty">Loading…</div></div>
    </section>

    <section class="wv-detail" id="detail">
      <button class="wv-btn wv-back" id="back" type="button">&larr; All visits</button>
      <div class="wv-bar"><h2 id="dTitle">Visit</h2><span class="wv-live" id="dLive"></span></div>
      <div class="wv-others" id="dOthers"></div>
      <div class="wv-sum" id="dSum"></div>
      <div class="wv-data" id="dData"></div>
      <ol class="wv-tl" id="dTl"></ol>
      <details class="wv-raw"><summary>Raw events (exactly what is stored)</summary><pre id="dRaw"></pre></details>
    </section>
    {hub_footer()}
  </main>
</div>
<div id="toast" class="toast" role="status" aria-live="polite"></div>
<script>
'use strict';
var API = '/ops/visits-api';
var MONTHLY = {MONTHLY_VISITS};
var liveTimer = 0, current = '';

function esc(s) {{
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {{
    return {{'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}}[c];
  }});
}}
function getJSON(path) {{
  return fetch(API + path, {{credentials: 'same-origin', cache: 'no-store'}}).then(function (r) {{
    if (r.status === 404) return null;
    var ct = r.headers.get('content-type') || '';
    if (!r.ok || ct.indexOf('json') < 0) throw new Error(r.status === 200 ? 'Signed out? Reload the page.' : 'HTTP ' + r.status);
    return r.json();
  }});
}}
function n(x) {{ return Number(x || 0).toLocaleString('en-IN'); }}
function kb(b) {{ b = Number(b || 0); return b < 1024 ? b + ' B' : b < 1048576 ? (b / 1024).toFixed(1) + ' KB' : (b / 1048576).toFixed(1) + ' MB'; }}
function dur(ms) {{
  ms = Math.max(0, Number(ms || 0)); var s = Math.round(ms / 1000);
  if (s < 60) return s + ' s';
  var m = Math.floor(s / 60); s = s % 60;
  if (m < 60) return m + ' min ' + (s ? s + ' s' : '');
  return Math.floor(m / 60) + ' h ' + (m % 60) + ' min';
}}
function ago(ts) {{
  var s = Math.round((Date.now() - ts) / 1000);
  if (s < 60) return s + ' s ago'; if (s < 3600) return Math.round(s / 60) + ' min ago';
  if (s < 86400) return Math.round(s / 3600) + ' h ago';
  return new Date(ts).toLocaleDateString('en-IN', {{day: 'numeric', month: 'short'}});
}}
function clock(ts) {{ return new Date(ts).toLocaleTimeString('en-IN', {{hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'Asia/Kolkata'}}); }}
function source(s) {{
  if (s.tls) return 'Instagram DM link';
  if (s.utm_source) return s.utm_source + (s.utm_medium ? ' / ' + s.utm_medium : '') + (s.utm_campaign ? ' · ' + s.utm_campaign : '');
  if (s.ad_click) return 'ad click (' + s.ad_click + ')';
  if (s.referrer) return s.referrer;
  return 'direct or unknown';
}}
function device(s) {{
  return [s.device, s.os, s.in_app ? s.in_app + ' in-app browser' : s.browser].filter(Boolean).join(' · ');
}}

function renderStats(st) {{
  var perVisit = st.all.sessions ? st.all.events / st.all.sessions : 0;
  var storedPerVisit = perVisit * st.stored_bytes_per_event;
  var html = [
    ['Visits, last 24 h', n(st.last_24h.sessions - st.last_24h.bots)],
    ['Visits, last 7 days', n(st.last_7d.sessions - st.last_7d.bots)],
    ['Events stored', n(st.event_rows)],
    ['Average visit', perVisit ? Math.round(perVisit) + ' events, ' + kb(storedPerVisit) : '–'],
    ['Database', kb(st.db_bytes) + ' of ' + kb(st.max_db_bytes)],
  ].map(function (x) {{ return '<div class="wv-stat"><b>' + esc(x[1]) + '</b><span>' + esc(x[0]) + '</span></div>'; }}).join('');
  document.getElementById('stats').innerHTML = html;
}}

function rowHTML(s) {{
  var tags = '';
  if (s.test) tags += '<span class="tag test">test ' + esc(s.test) + '</span>';
  if (s.is_preview) tags += '<span class="tag">draft theme</span>';
  if (s.is_bot) tags += '<span class="tag bot">robot</span>';
  if (s.cart_adds) tags += '<span class="tag buy">cart ' + esc(s.cart_adds) + '</span>';
  if (s.buy_now) tags += '<span class="tag buy">buy now</span>';
  if (s.order_no) tags += '<span class="tag order">order ' + esc(s.order_no) + '</span>';
  return '<div class="wv-row" data-sid="' + esc(s.sid) + '">' +
    '<div class="l1">' + esc((s.landing || s.last_path || '/').split('?')[0]) + tags + '</div>' +
    '<div class="r">' + esc(ago(s.last_at)) + '</div>' +
    '<div class="l2">' + esc(source(s)) + ' · ' + esc(device(s)) + '</div>' +
    '<div class="r">' + esc(n(s.pages)) + ' pages · ' + esc(n(s.taps)) + ' taps · ' + esc(dur(s.last_at - s.started_at)) + '</div>' +
    '</div>';
}}
function loadList() {{
  var qs = '?limit=80&tests=' + (optTests.checked ? 1 : 0) + '&previews=' + (optPreviews.checked ? 1 : 0) + '&bots=' + (optBots.checked ? 1 : 0);
  getJSON('/recent' + qs).then(function (d) {{
    var list = document.getElementById('list');
    if (!d || !d.sessions.length) {{ list.innerHTML = '<div class="wv-empty">No visits yet.</div>'; return; }}
    list.innerHTML = d.sessions.map(rowHTML).join('');
  }}).catch(function (e) {{ document.getElementById('list').innerHTML = '<div class="wv-empty">' + esc(e.message) + '</div>'; }});
  getJSON('/stats').then(function (d) {{ if (d) renderStats(d); }}).catch(function () {{}});
}}

var TAP = {{
  buy_now: 'BUY NOW (Shiprocket)', shopify_buy_now: '"Buy it now" (Shopify checkout)', emi: 'Buy on EMI (pay later)',
  add_to_cart: 'Add to cart', checkout: 'Checkout', whatsapp: 'WhatsApp', whatsapp_group: 'WhatsApp group',
  size_guide: 'Size guide', photo_thumb: 'a photo thumbnail', photo_arrow: 'a photo arrow', voice_review: 'a voice review',
  reviews_link: 'the reviews link', reviews_more: 'more reviews', order_timeline: 'Order process & timeline',
  faq: 'a question', copy_code: 'Copy code', variant: 'an option', quantity: 'quantity', call: 'Call', email: 'Email',
  menu: 'the menu', search: 'Search', cart_icon: 'the cart', quick_add: 'quick add', product_link: 'a watch',
  collection_link: 'a collection link', outbound: 'a link to another site', other: ''
}};
var KEY_TAPS = {{buy_now: 1, shopify_buy_now: 1, emi: 1, add_to_cart: 1, checkout: 1, whatsapp: 1, size_guide: 1, call: 1}};
var POPUP = {{
  'init-checkout': 'opened', 'hide-pre-loader': 'loaded', 'mount-otpLess': 'mobile number step shown',
  'otp-read-start': 'waiting for the OTP', 'otp-read-stop': 'OTP step done', 'headless-close': 'closed by the visitor',
  'headless-payment-close': 'payment window closed', 'headless-payment-hide': 'payment window hidden',
  'headless-redirect-post': 'ORDER PLACED', 'upi': 'UPI chosen', 'cod': 'cash on delivery chosen',
  'cash-on-delivery': 'cash on delivery chosen', 'cod-upi': 'part COD chosen',
  'razorpay-standard-checkout': 'card / netbanking (Razorpay) opened', 'cashfree-standard-checkout': 'Cashfree payment opened',
  'open-true-caller': 'Truecaller login offered'
}};
// Shiprocket's own plumbing between its popup and the page: kept, shown faded.
var POPUP_INFRA = {{
  'headless-storage': 1, 'set-cookie': 1, 'set-analytics-cookie': 1, 'stop-checkout-button-loader': 1, 'GET_LOGIN_URI': 1,
  'shiprocket-checkout-listener': 1, 'shiprocket-checkout-custom-listener': 1, 'fetch-collection-id': 1, 'time-calculate': 1,
  'get-uuid-usid-parent': 1, 'Webengage': 1, 'Moengage': 1, 'Wigzo': 1, 'send-collect-events': 1, 'ga-session-id-parent': 1,
  'sync-shopify-cart-token-request': 1, 'gtm-events': 1, 'reload-iframe': 1, 'hide-pre-loader-prefetch': 1
}};
var GA = {{
  begin_checkout: 'checkout started', add_shipping_info: 'address entered', add_payment_info: 'payment method chosen',
  purchase: 'PAID', login: 'mobile number verified', sign_up: 'mobile number verified'
}};
function popupStep(d) {{
  if (d.tr === 'headless-redirect-post') return {{t: 'ORDER PLACED' + (d.on ? ' #' + String(d.on).replace(/^#/, '') : ''), key: 1}};
  if (d.ev && GA[d.ev]) return {{t: GA[d.ev], key: d.ev === 'purchase' ? 1 : 0}};
  if (POPUP[d.tr]) return {{t: POPUP[d.tr], key: 0}};
  if (d.ev && /SR$/.test(d.ev)) return {{t: d.ev.replace(/SR$/, '').replace(/_/g, ' ').toLowerCase() + ' (Shiprocket event)', faint: /initiat/i.test(d.ev)}};
  if (POPUP_INFRA[d.tr]) return {{t: 'background message: ' + d.tr + (d.ev ? ' / ' + d.ev : ''), faint: 1}};
  return {{t: d.tr + (d.ev ? ' / ' + d.ev : '')}};
}}
var PAGE_TYPE = {{index: 'home', product: 'watch page', collection: 'collection', cart: 'cart', search: 'search', page: 'page', blog: 'blog', article: 'article', '404': 'page not found'}};

function words(e, s) {{
  var d = e.data || {{}}, cls = '', w;
  switch (e.name) {{
    case 'start':
      w = 'Visit started · from ' + esc(source(s)) + (d.n > 1 ? ' · returning visitor (visit ' + esc(d.n) + ')' : ' · first visit');
      break;
    case 'page':
      cls = 'k-page';
      var type = PAGE_TYPE[(d.t || '').split('.')[0]] || d.t || 'page';
      w = 'Opened ' + esc(d.ti || d.p) + ' <small>(' + esc(type) + (d.nav === 'back_forward' || d.nav === 'bfcache' ? ', back button' : d.nav === 'reload' ? ', reload' : '') + ')</small><br><small>' + esc(d.p || '') + '</small>';
      break;
    case 'tap':
      var what = TAP[d.k];
      if (KEY_TAPS[d.k]) cls = 'k-key';
      w = 'Tapped ' + (what ? esc(what) : '') + (d.x && (!what || ['buy_now','add_to_cart','emi','checkout'].indexOf(d.k) < 0) ? ' "' + esc(d.x) + '"' : '') +
        (d.ix ? ' <small>(card ' + esc(d.ix) + ' in the grid)</small>' : '') +
        (d.ph ? ' <small>for ' + esc(d.ph) + '</small>' : '') +
        (d.h ? '<br><small>to ' + esc(d.h) + '</small>' : '') + (d.sec ? ' <small>· ' + esc(d.sec) + '</small>' : '');
      break;
    case 'scroll': w = 'Scrolled to ' + esc(d.d) + '% of the page'; cls = 'k-faint'; break;
    case 'seen': w = 'Buy buttons came into view' + (d.ms != null ? ' after ' + esc(dur(d.ms)) : '') + (d.bn ? ' (BUY NOW shown)' : ' <small>(no BUY NOW on the page, only Add to cart)</small>'); break;
    case 'photo': w = 'Viewed photo ' + esc(d.i) + (d.n ? ' of ' + esc(d.n) : '') + ' <small>(' + esc(d.tr === 'drag' ? 'swipe' : d.tr || 'tap') + ')</small>'; break;
    case 'variant': w = 'Chose ' + esc(d.o || 'option') + ': ' + esc(d.v); break;
    case 'cart': w = 'Added to cart'; cls = 'k-key'; break;
    case 'cart_error': w = 'Cart error' + (d.m ? ': ' + esc(d.m) : ''); cls = 'k-err'; break;
    case 'popup':
      var ps = popupStep(d);
      // Shiprocket's own message name next to the plain-words label, so a guessed label can be checked.
      var raw = String(d.tr || '') + (d.ev ? ' / ' + d.ev : '');
      w = 'Checkout popup: ' + esc(ps.t) + (raw && ps.t.indexOf(String(d.tr)) < 0 ? ' <small>sent as ' + esc(raw) + '</small>' : '');
      cls = ps.key ? 'k-key' : ps.faint ? 'k-faint' : '';
      break;
    case 'hide': w = (d.x ? 'Left the page' : 'Switched away (app, tab or closed)') + ' · ' + esc(dur(d.vis)) + ' on the page, ' + esc(dur(d.act)) + ' active, scrolled ' + esc(d.sc || 0) + '%, ' + esc(d.tp || 0) + ' taps'; cls = 'k-faint'; break;
    case 'show': w = 'Came back to the page'; cls = 'k-faint'; break;
    case 'ping': w = 'Still on the page · ' + esc(dur(d.vis)) + ' so far, ' + esc(dur(d.act)) + ' active'; cls = 'k-faint'; break;
    case 'error': w = 'Script error: ' + esc(d.m) + (d.f ? ' <small>(' + esc(d.f) + (d.ln ? ':' + esc(d.ln) : '') + ')</small>' : ''); cls = 'k-err'; break;
    case 'form': w = 'Sent a form ' + esc(d.ft || d.a || ''); break;
    case 'clarity': w = d.ok ? 'Clarity recording started' : d.skip ? 'Clarity not started on this page (its address carried personal details)' : 'Clarity did not load (blocked?)'; cls = 'k-faint'; break;
    default: w = esc(e.name);
  }}
  return {{w: w, cls: cls}};
}}

function popupPath(ev) {{
  var out = [];
  ev.forEach(function (e) {{
    if (e.name !== 'popup' || !e.data) return;
    var ps = popupStep(e.data);
    if (ps.faint || /^background/.test(ps.t)) return;
    if (out[out.length - 1] !== ps.t) out.push(ps.t);
  }});
  return out.join(' → ');
}}
function renderDetail(d) {{
  var s = d.session, ev = d.events, t0 = s.started_at;
  document.getElementById('dTitle').textContent = (s.test ? 'Test ' + s.test : 'Visit') + ' · ' + new Date(t0).toLocaleString('en-IN', {{dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata'}});
  var hides = ev.filter(function (e) {{ return e.name === 'hide' || e.name === 'ping'; }});
  var act = 0, vis = 0, byPage = {{}};
  ev.forEach(function (e) {{ if ((e.name === 'hide' || e.name === 'ping') && e.data) byPage[e.pv] = e.data; }});
  Object.keys(byPage).forEach(function (k) {{ act += byPage[k].act || 0; vis += byPage[k].vis || 0; }});
  var maxSc = 0; ev.forEach(function (e) {{ if (e.name === 'scroll' && e.data && e.data.d > maxSc) maxSc = e.data.d; }});
  var photos = ev.filter(function (e) {{ return e.name === 'photo'; }}).length;
  var sum = [
    ['Came from', source(s)], ['Landed on', s.landing || '/'], ['Device', device(s)],
    ['Screen', s.viewport || '–'], ['Visit length', dur(s.last_at - s.started_at)],
    ['Time looking at pages', vis ? dur(vis) + ' (' + dur(act) + ' active)' : '–'],
    ['Pages · taps', n(s.pages) + ' · ' + n(s.taps)], ['Deepest scroll', maxSc ? maxSc + '%' : '–'],
    ['Photos viewed', photos], ['Cart adds · BUY NOW taps', n(s.cart_adds) + ' · ' + n(s.buy_now)],
    ['Checkout popup', popupPath(ev) || 'not opened'],
    ['Language · time zone', [s.lang, s.tz].filter(Boolean).join(' · ') || '–'],
  ];
  document.getElementById('dSum').innerHTML = sum.map(function (x) {{ return '<div><span>' + esc(x[0]) + '</span><b>' + esc(x[1]) + '</b></div>'; }}).join('');
  var stored = ev.length * (d.stored_bytes_per_event || 0);
  document.getElementById('dData').innerHTML =
    'This visit made <b>' + n(ev.length) + ' events</b>: <b>' + kb(s.bytes) + '</b> sent from the phone, about <b>' + kb(stored) + '</b> stored. ' +
    'If all <b>' + n(MONTHLY) + '</b> visits a month (last 30 days) did this much: <b>' + n(ev.length * MONTHLY) + ' events</b>, about <b>' + kb(stored * MONTHLY) + '</b> stored a month. Events are kept 120 days.';
  document.getElementById('dTl').innerHTML = ev.map(function (e) {{
    var x = words(e, s), rel = Math.round((e.ts - t0) / 1000);
    var t = Math.floor(rel / 60) + ':' + String(rel % 60).padStart(2, '0');
    return '<li class="' + x.cls + '"><span class="t" title="' + esc(clock(e.ts)) + ' IST">+' + esc(t) + '</span><span class="pg" title="page ' + esc(e.pv) + '">' + esc(e.pv || '·') + '</span><span class="w">' + x.w + '</span></li>';
  }}).join('') || '<li><span></span><span></span><span class="w">No events yet.</span></li>';
  document.getElementById('dRaw').textContent = JSON.stringify(d, null, 1);
  var oth = document.getElementById('dOthers');
  if (!s.test) oth.innerHTML = '';
  else getJSON('/find?test=' + encodeURIComponent(s.test)).then(function (f) {{
    if (current !== s.sid) return;
    var others = ((f && f.sessions) || []).filter(function (x) {{ return x.sid !== s.sid; }});
    oth.innerHTML = others.length ? 'Also with test ' + esc(s.test) + ': ' + others.map(function (o) {{
      return '<a href="#v=' + esc(o.sid) + '">' + esc(clock(o.started_at)) + ' · ' + esc([o.device, o.in_app || o.browser].filter(Boolean).join(' · ')) + '</a>';
    }}).join(', ') : '';
  }}).catch(function () {{}});
  var fresh = Date.now() - s.last_at < 120000;
  document.getElementById('dLive').textContent = fresh ? 'live · updates every 4 s' : 'last activity ' + ago(s.last_at);
  clearTimeout(liveTimer);
  if (fresh) liveTimer = setTimeout(function () {{ openVisit(current, true); }}, 4000);
}}

function openVisit(sid, quiet) {{
  current = sid;
  getJSON('/session?sid=' + encodeURIComponent(sid)).then(function (d) {{
    if (current !== sid) return;
    if (!d) {{ toast('No visit with that id yet.'); return; }}
    document.getElementById('listView').style.display = 'none';
    document.getElementById('stats').style.display = 'none';
    document.getElementById('detail').classList.add('on');
    if (!quiet) {{ history.replaceState(null, '', '#v=' + sid); window.scrollTo(0, 0); }}
    renderDetail(d);
  }}).catch(function (e) {{ toast(e.message); }});
}}
function findTest(code, quiet) {{
  getJSON('/find?test=' + encodeURIComponent(code)).then(function (d) {{
    if (!d || !d.sessions.length) {{
      if (!quiet) toast('No visit with test code ' + code + ' yet. Open the test link first, then try again.');
      document.getElementById('list').innerHTML = '<div class="wv-empty">Waiting for test ' + esc(code) + '… (checks every 4 s)</div>';
      clearTimeout(liveTimer); liveTimer = setTimeout(function () {{ findTest(code, true); }}, 4000);
      return;
    }}
    // Newest first; any other visit with the same code (the link opened in a second browser) is listed on the visit page.
    openVisit(d.sessions[0].sid);
  }}).catch(function (e) {{ toast(e.message); }});
}}
function showList() {{
  current = ''; clearTimeout(liveTimer);
  document.getElementById('detail').classList.remove('on');
  document.getElementById('listView').style.display = '';
  document.getElementById('stats').style.display = '';
  history.replaceState(null, '', location.pathname);
  loadList();
}}
function toast(m) {{
  var t = document.getElementById('toast'); t.textContent = m; t.classList.add('show');
  clearTimeout(t._h); t._h = setTimeout(function () {{ t.classList.remove('show'); }}, 4200);
}}

var optTests = document.getElementById('optTests'), optPreviews = document.getElementById('optPreviews'), optBots = document.getElementById('optBots');
[optTests, optPreviews, optBots].forEach(function (c) {{ c.addEventListener('change', loadList); }});
document.getElementById('list').addEventListener('click', function (e) {{
  var r = e.target.closest('.wv-row'); if (r) openVisit(r.getAttribute('data-sid'));
}});
document.getElementById('back').addEventListener('click', showList);
document.getElementById('find').addEventListener('submit', function (e) {{
  e.preventDefault();
  var v = document.getElementById('q').value.trim();
  if (!v) return;
  if (/^[A-Za-z0-9]{{16}}$/.test(v) && /[a-z]/.test(v) && /[A-Z]/.test(v)) openVisit(v); else findTest(v.replace(/[^A-Za-z0-9-]/g, ''));
}});
window.addEventListener('hashchange', route);
route();
function route() {{
  var h = location.hash.slice(1), m;
  if ((m = h.match(/^v=([A-Za-z0-9_-]{{8,32}})$/))) openVisit(m[1]);
  else if ((m = h.match(/^t=([A-Za-z0-9-]{{1,24}})$/))) {{ document.getElementById('q').value = m[1]; findTest(m[1], true); }}
  else loadList();
  if (!h || !/^v=/.test(h)) getJSON('/stats').then(function (d) {{ if (d) renderStats(d); }}).catch(function () {{}});
}}
</script>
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
