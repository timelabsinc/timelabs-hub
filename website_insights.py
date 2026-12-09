#!/usr/bin/env python3
"""Website insights: admin tool. Renders /var/www/ops/insights.html (3 Dec 2026, website roadmap Part 3).

Totals across every visit to timelabsco.in, never one visit at a time: where people come from, where they drop off
on the way to an order, which watches are looked at and which are bought, and a short list of what to fix first.
The numbers are worked out every 15 minutes by tl-pulse-rollup (rollup.mjs + insights-lib.mjs in
/root/timelabs-analytics/pulse) and read here from /ops/visits-api/insights, behind the same admin-only page gate as
the visits page.

Plenty of what is shown was typed or chosen by website visitors (search words, campaign names in links, landing
addresses, button labels, error messages), so every value goes through esc() or textContent before it reaches the page.
Charts follow the dataviz rules: one hue per chart (the Labs OS gold, a darker step in dark mode, both checked with the
palette validator), thin bars with a rounded data end, hover and focus tooltips, and a table beside every chart.
"""
import sys

sys.path.insert(0, "/root/ops-dashboard")
from hub_shell import HUB_STYLE, hub_header, hub_footer, WHOAMI_JS

OUT = "/var/www/ops/insights.html"

CSS = r"""
  :root{--mark:#996c1f;--mark-2:#c9a95c;--track:#ecebe6;--ghost:#bdbbb3;}
  @media (prefers-color-scheme: dark){:root{--mark:#c29338;--mark-2:#7d6330;--track:#2a2a2e;--ghost:#4a4a4f;}}
  .wi-ctrl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:4px 0 12px;}
  .wi-tabs{display:grid;grid-template-columns:repeat(5,auto);gap:3px;background:var(--card-2);border:1px solid var(--border);border-radius:11px;padding:3px;min-width:0;max-width:100%;}
  .wi-tabs button{font:inherit;font-size:13px;font-weight:650;border:0;background:transparent;color:var(--body);padding:7px 11px;border-radius:8px;cursor:pointer;white-space:nowrap;}
  @media (max-width:520px){.wi-tabs{grid-template-columns:repeat(5,1fr);width:100%;} .wi-tabs button{font-size:12px;padding:7px 2px;}}
  /* nothing may widen the page: wide tables scroll inside their own box */
  #out,.wi-sec,.wi-two>*,.wi-tw,.wi-card{min-width:0;max-width:100%;}
  .wi-tabs button[aria-pressed="true"]{background:var(--card);color:var(--ink);box-shadow:var(--shadow);}
  .wi-sample{display:flex;gap:6px;align-items:center;font-size:13px;color:var(--body);margin-left:auto;}
  .wi-note{font-size:12.5px;color:var(--muted);margin:0 0 12px;}
  .wi-banner{border-radius:var(--r);padding:12px 14px;margin:0 0 12px;font-size:13.5px;line-height:1.45;border:1px solid var(--border);background:var(--card);}
  .wi-banner b{display:block;margin-bottom:2px;}
  .wi-banner.sample{border-color:var(--accent);background:var(--accent-bg);}
  .wi-banner.bad{border-color:var(--bad);background:var(--bad-bg);}
  .wi-sec{margin:22px 0 0;}
  .wi-sec>h2{font-size:16px;margin:0 0 4px;letter-spacing:-.01em;}
  .wi-sec>.sub{font-size:12.5px;color:var(--muted);margin:0 0 10px;}
  .wi-card{background:var(--card);border:1px solid var(--border);border-radius:var(--r);padding:14px;}
  .wi-short{font-size:14.5px;line-height:1.55;color:var(--ink);}
  .wi-short p{margin:0 0 6px;} .wi-short p:last-child{margin:0;}
  .wi-kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;}
  @media (min-width:860px){.wi-kpis{grid-template-columns:repeat(4,minmax(0,1fr));}}
  .wi-kpi{background:var(--card);border:1px solid var(--border);border-radius:var(--r);padding:12px;}
  .wi-kpi .l{font-size:12px;color:var(--muted);font-weight:600;}
  .wi-kpi .v{font-size:24px;font-weight:700;letter-spacing:-.02em;color:var(--ink);margin:2px 0;}
  .wi-kpi .c{font-size:12px;color:var(--body);}
  .wi-kpi .d{font-size:12px;font-weight:650;}
  .wi-kpi .d.up{color:var(--good);} .wi-kpi .d.down{color:var(--bad);} .wi-kpi .d.flat{color:var(--muted);}
  .wi-kpi svg{display:block;width:100%;height:26px;margin-top:6px;color:var(--mark);}
  .wi-fis{display:grid;gap:10px;}
  .wi-fi{background:var(--card);border:1px solid var(--border);border-left:4px solid var(--ghost);border-radius:var(--r);padding:13px 14px;}
  .wi-fi.fix{border-left-color:var(--bad);} .wi-fi.watch{border-left-color:var(--accent);} .wi-fi.idea{border-left-color:var(--good);}
  .wi-fi .top{display:flex;gap:8px;align-items:center;font-size:11.5px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);}
  .wi-fi .kind{color:var(--ink);}
  .wi-fi h3{font-size:15px;line-height:1.35;margin:5px 0 4px;color:var(--ink);}
  .wi-fi p{font-size:13.5px;line-height:1.5;margin:4px 0;color:var(--body);}
  .wi-fi ul{margin:6px 0;padding-left:18px;font-size:13px;color:var(--body);}
  .wi-fi li{margin:2px 0;overflow-wrap:anywhere;}
  .wi-fi .size{font-weight:650;color:var(--ink);}
  .wi-fi .ex a{font-size:12.5px;margin-right:8px;}
  .wi-bars{display:grid;gap:7px;}
  .wi-bar{display:grid;grid-template-columns:minmax(0,1fr);gap:3px;outline:none;}
  .wi-bar .lab{display:flex;justify-content:space-between;gap:8px;font-size:13px;color:var(--body);}
  .wi-bar .lab b{color:var(--ink);font-weight:650;font-variant-numeric:tabular-nums;}
  .wi-bar .trk{height:14px;}
  .wi-bar .fill{height:14px;background:var(--mark);border-radius:0 4px 4px 0;min-width:2px;}
  .wi-bar.ghost .fill{background:var(--ghost);} .wi-bar.ghost .lab{color:var(--muted);}
  .wi-bar:hover .fill,.wi-bar:focus .fill{filter:brightness(1.12);}
  @media (min-width:700px){.wi-bar{grid-template-columns:230px minmax(0,1fr);align-items:center;} .wi-bar .lab{display:contents;} .wi-bar .lab span{grid-column:1;} .wi-bar .lab b{display:none;} .wi-bar .trk{display:flex;align-items:center;gap:8px;} .wi-bar .trk::after{content:attr(data-v);font-size:12.5px;color:var(--ink);font-weight:650;font-variant-numeric:tabular-nums;white-space:nowrap;}}
  .wi-two{display:grid;gap:10px;}
  @media (min-width:860px){.wi-two{grid-template-columns:1fr 1fr;}}
  .wi-cols{display:flex;align-items:flex-end;gap:2px;height:92px;border-bottom:1px solid var(--border-2);padding-top:6px;}
  .wi-cols .col{flex:1;display:flex;align-items:flex-end;height:100%;outline:none;cursor:default;}
  .wi-cols .col i{display:block;width:100%;max-width:24px;margin:0 auto;background:var(--mark);border-radius:4px 4px 0 0;min-height:0;}
  .wi-cols .col:hover i,.wi-cols .col:focus i{filter:brightness(1.15);}
  .wi-axis{display:flex;justify-content:space-between;font-size:11px;color:var(--muted);margin-top:3px;font-variant-numeric:tabular-nums;}
  .wi-chart h3{font-size:13px;margin:0 0 2px;color:var(--ink);} .wi-chart .peak{font-size:11.5px;color:var(--muted);margin:0 0 4px;}
  .wi-tw{overflow-x:auto;border:1px solid var(--border);border-radius:var(--r);background:var(--card);}
  table.wi-t{border-collapse:collapse;width:100%;font-size:12.5px;}
  .wi-t th,.wi-t td{padding:7px 9px;border-bottom:1px solid var(--border);text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums;}
  .wi-t th:first-child,.wi-t td:first-child{text-align:left;white-space:normal;min-width:150px;max-width:280px;overflow-wrap:anywhere;position:sticky;left:0;background:var(--card);}
  .wi-t th{font-size:11.5px;color:var(--muted);font-weight:650;background:var(--card-2)!important;cursor:pointer;user-select:none;white-space:normal;vertical-align:bottom;line-height:1.3;}
  .wi-t th[aria-sort]::after{content:" \2193";} .wi-t th[aria-sort="ascending"]::after{content:" \2191";}
  .wi-t tr:last-child td{border-bottom:0;}
  .wi-t th.tx,.wi-t td.tx{text-align:left;white-space:normal;min-width:120px;}
  @media (min-width:860px){.wi-t th:first-child,.wi-t td:first-child{min-width:230px;}}
  .wi-t td small{color:var(--muted);}
  .wi-t .flag{display:inline-block;font-size:10.5px;font-weight:700;padding:1px 6px;border-radius:999px;background:var(--bad-bg);color:var(--bad);margin-left:4px;}
  .wi-t .flag.good{background:var(--good-bg);color:var(--good);}
  .wi-meter{display:inline-block;vertical-align:middle;width:54px;height:6px;border-radius:3px;background:var(--track);margin-left:6px;overflow:hidden;}
  .wi-meter i{display:block;height:6px;background:var(--mark);border-radius:3px;}
  .wi-more{font:inherit;font-size:12.5px;font-weight:650;margin-top:8px;padding:7px 12px;border-radius:9px;border:1px solid var(--border);background:var(--card);color:var(--ink);cursor:pointer;}
  .wi-empty{font-size:13px;color:var(--muted);padding:6px 0;}
  .wi-card.wi-empty{padding:12px 14px;}
  .wi-health{display:grid;gap:4px;font-size:13px;color:var(--body);}
  .wi-health b{color:var(--ink);}
  #wiTip{position:fixed;z-index:60;pointer-events:none;background:var(--ink);color:var(--card);font-size:12px;line-height:1.35;padding:6px 9px;border-radius:7px;max-width:260px;opacity:0;transition:opacity .08s;}
  #wiTip b{font-size:13px;}
  .wi-loading{opacity:.55;transition:opacity .15s;}
"""

BODY = r"""
<div class="wrap">
  __HEADER__
  <main>
    <div class="page-head">
      <h1 class="page-title">Website insights</h1>
      <p class="page-sub">Totals across every visit to timelabsco.in: where people come from, where they drop off, which watches they look at and buy, and what to fix first. To follow one visit from start to finish, open <a href="/ops/visits.html">Website visits</a>.</p>
    </div>
    <div class="wi-ctrl">
      <div class="wi-tabs" role="group" aria-label="Period" id="tabs">
        <button type="button" data-r="today">Today</button><button type="button" data-r="yesterday">Yesterday</button>
        <button type="button" data-r="7d">7 days</button><button type="button" data-r="30d">30 days</button><button type="button" data-r="90d">90 days</button>
      </div>
      <label class="wi-sample"><input type="checkbox" id="sample"> Sample data</label>
    </div>
    <p class="wi-note" id="rangeNote"></p>
    <div id="banners"></div>
    <div id="out"><div class="wi-empty">Loading…</div></div>
    __FOOTER__
  </main>
</div>
<div id="wiTip" role="tooltip"></div>
"""

JS = r"""
(function () {
'use strict';
var API = '/ops/visits-api/';
var RANGE_TXT = { today: 'today so far', yesterday: 'yesterday', '7d': 'in the last 7 days', '30d': 'in the last 30 days', '90d': 'in the last 90 days' };
var PREV_TXT = { yesterday: 'the day before', '7d': 'the 7 days before', '30d': 'the 30 days before', '90d': 'the 90 days before' };
var KIND = { fix: 'Fix', watch: 'Keep an eye on', idea: 'Idea', info: 'Good to know' };
var SURE = { clear: 'Clear signal', early: 'Early: small numbers' };
var TPL = { product: 'Watch page', collection: 'Collection', index: 'Home', search: 'Search', cart: 'Cart', page: 'Page', 'list-collections': 'All collections', blog: 'Blog', article: 'Article', account: 'Account', other: 'Other' };
var TAP = { buy_now: 'BUY NOW', shopify_buy_now: 'Shopify buy button', emi: 'EMI', add_to_cart: 'Add to cart', checkout: 'Checkout (cart)', whatsapp_group: 'WhatsApp community',
  whatsapp: 'WhatsApp chat', size_guide: 'Size guide', photo_thumb: 'Photo thumbnail', photo_arrow: 'Photo arrow', voice_review: 'Voice review', reviews_link: 'Reviews link',
  reviews_more: 'More reviews', order_timeline: 'Order timeline', menu: 'Menu', faq: 'FAQ', copy_code: 'Copy code', variant: 'Option (size, strap...)', quantity: 'Quantity',
  call: 'Call', email: 'Email', search: 'Search', cart_icon: 'Cart icon', quick_add: 'Quick add (card)', product_link: 'Watch card', collection_link: 'Collection link', outbound: 'Link to another site' };
var state = { range: '7d', sample: false, data: null, picked: false };

function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
function cnt(k, one, many) { return n(k) + ' ' + (k === 1 ? one : many); }
function n(x) { return Number(x || 0).toLocaleString('en-IN'); }
function p1(x) { return (Math.round(Number(x || 0) * 10) / 10).toLocaleString('en-IN') + '%'; }
function share(a, b) { return b ? 100 * a / b : 0; }
function secs(s) { s = Math.round(s || 0); return s < 60 ? s + ' s' : Math.floor(s / 60) + ' min ' + (s % 60) + ' s'; }
function ago(ms) { if (!ms) return 'never'; var m = Math.round((Date.now() - ms) / 60000); return m < 1 ? 'just now' : m < 60 ? m + ' min ago' : m < 1440 ? Math.round(m / 60) + ' h ago' : Math.round(m / 1440) + ' days ago'; }
function istTime(ms) { return new Date(ms).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }); }
function day(d) { return new Date(d + 'T00:00:00Z').toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' }); }
function srcName(k, d) { var r = (d.segments.src || []).find(function (x) { return x.key === k; }); return r ? r.label : k; }

/* ---------- loading ---------- */
function readHash() {
  var h = location.hash.slice(1), m = h.match(/(?:^|&)r=(today|yesterday|7d|30d|90d)/);
  if (m) { state.range = m[1]; state.picked = true; }
  state.sample = /(?:^|&)s=1/.test(h);
}
function writeHash() { history.replaceState(null, '', '#r=' + state.range + (state.sample ? '&s=1' : '')); }
function load(auto) {
  document.getElementById('sample').checked = state.sample;
  Array.prototype.forEach.call(document.querySelectorAll('#tabs button'), function (b) { b.setAttribute('aria-pressed', b.getAttribute('data-r') === state.range ? 'true' : 'false'); });
  var out = document.getElementById('out');
  out.classList.add('wi-loading');
  fetch(API + 'insights?range=' + state.range + (state.sample ? '&sample=1' : ''), { credentials: 'same-origin', cache: 'no-store' })
    .then(function (r) { if (r.status === 404) return null; if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function (d) {
      out.classList.remove('wi-loading');
      if (!d) { notReady(); return; }
      // first visit to the page: if the chosen period has no visits yet, fall back to today
      if (auto && !state.picked && !d.totals.visits && state.range !== 'today' && !state.sample) { state.range = 'today'; writeHash(); load(false); return; }
      state.data = d; render(d);
    })
    .catch(function (e) { out.classList.remove('wi-loading'); out.innerHTML = '<div class="wi-banner bad"><b>Could not load the totals</b>' + esc(e.message) + '. Reload the page; if it stays, the visit log service may be down.</div>'; });
}
function notReady() {
  document.getElementById('banners').innerHTML = '';
  document.getElementById('rangeNote').textContent = '';
  document.getElementById('out').innerHTML = '<div class="wi-banner"><b>No totals yet</b>' + (state.sample
    ? 'The sample data has not been made on this server.'
    : 'The update job has not run yet. It runs every 15 minutes. Tick Sample data to see how this page reads.') + '</div>';
}

/* ---------- the page ---------- */
function render(d) {
  var t = d.totals, b = [];
  if (d.sample) b.push('<div class="wi-banner sample"><b>Sample data</b>Made-up visits and made-up watch names, so you can see how this page reads. None of it is your shop.</div>');
  else if (!d.health.first_real_day) b.push('<div class="wi-banner"><b>Not collecting yet</b>The visit log is not on the live site yet, so there is nothing to add up. Tick Sample data to see how this page will look.</div>');
  if (!d.sample && d.health.no_visits_alert) b.push('<div class="wi-banner bad"><b>No visits recorded for over 3 hours</b>Last real visit ' + esc(ago(d.health.last_real_at)) + '. The visit log may have stopped on the site. Labs OS mails you once when this happens.</div>');
  if (!d.sample && d.health.mail && d.health.mail.error) b.push('<div class="wi-banner bad"><b>The Monday report and alerts cannot be mailed</b>' + esc(d.health.mail.error) + (d.health.mail.since ? ', since ' + esc(istTime(d.health.mail.since)) : '') + '. It needs a new Gmail app password: ask Claude how to put it in. Everything on this page still updates.</div>');
  if (!d.sample && Date.now() - d.generated_at > 60 * 60000) b.push('<div class="wi-banner bad"><b>These totals are ' + esc(ago(d.generated_at)) + ' old</b>The update job normally runs every 15 minutes.</div>');
  document.getElementById('banners').innerHTML = b.join('');
  var R = d.range;
  document.getElementById('rangeNote').textContent = (R.from === R.to ? day(R.from) : day(R.from) + ' to ' + day(R.to)) + ', India time' +
    (R.partial && R.firstDay ? '. Collecting since ' + day(R.firstDay) + ', so ' + R.daysWithData + ' of ' + R.days + ' days have data.' : '.') +
    ' Updated ' + istTime(d.generated_at) + '.';
  var html = [];
  // a period that ends before the log started: one plain note instead of a page of zeros
  if (!d.sample && R.firstDay && R.to < R.firstDay) {
    var next = new Date(Date.parse(R.firstDay + 'T00:00:00Z') + 86400000).toISOString().slice(0, 10);
    html.push(sec('Nothing here yet', '', '<div class="wi-card wi-short"><p>This period ends before the visit log started on ' + esc(day(R.firstDay)) +
      ', so there is nothing to add up. From ' + esc(day(next)) + ' it fills in one day at a time.</p>' +
      '<p><button class="wi-more" data-go="today">Open Today</button> <button class="wi-more" data-go="sample">See it with sample data</button></p></div>'));
    html.push(sec('Data health', '', health(d)));
    var o1 = document.getElementById('out');
    o1.innerHTML = html.join('');
    Array.prototype.forEach.call(o1.querySelectorAll('[data-go]'), function (b) {
      b.addEventListener('click', function () {
        if (b.getAttribute('data-go') === 'today') state.range = 'today'; else state.sample = true;
        state.picked = true; writeHash(); load(false);
      });
    });
    return;
  }
  html.push(sec('In short', '', '<div class="wi-card wi-short">' + inShort(d) + '</div>'));
  html.push('<div class="wi-sec"><div class="wi-kpis">' + kpis(d) + '</div></div>');
  html.push(sec('What to fix first', 'Ranked by what each could be worth. Every suggestion waits for your yes; nothing changes on the site by itself.', findings(d)));
  html.push(sec('Where people drop off', 'Every visit on its way to an order. Each step shows how many of the people at the step before got there.', funnel(d)));
  html.push(sec('Watches', 'Every watch someone opened or bought in this period. Tap a column to sort. Orders (Labs OS) are website orders that included the watch.', watches(d)));
  html.push(sec('Where visitors come from', 'From the tags on the link they arrived by. Orders are website orders carrying that source\'s tags (Shiprocket stores them on the order).', sources(d)));
  html.push(sec('Pages', '"Left at once" means they left from the first page without tapping anything.', pages(d)));
  html.push(sec('When', 'India time.', when(d)));
  html.push(sec('Taps', 'Named buttons and links, by the kind of page they were on.', taps(d)));
  html.push(sec('Searches on the site', 'What people typed into the search box, and whether they then opened a watch.', searches(d)));
  html.push(sec('Problems', 'BUY NOW taps that opened nothing, and errors on the page.', problems(d)));
  html.push(sec('Checkout window steps (Shiprocket)', 'Every message Shiprocket\'s window sent, and the step it was read as. Shows whether the step names are read correctly.', steps(d)));
  html.push(sec('Data health', '', health(d)));
  var out = document.getElementById('out');
  out.innerHTML = html.join('');
  wireTables(out);
}
function sec(title, sub, body) { return '<section class="wi-sec"><h2>' + esc(title) + '</h2>' + (sub ? '<p class="sub">' + esc(sub) + '</p>' : '') + body + '</section>'; }

function inShort(d) {
  var t = d.totals, s = [], rt = RANGE_TXT[d.range.name];
  if (!t.visits) return '<p>No visits ' + esc(rt) + ' yet.</p>';
  s.push('<p><b>' + cnt(t.visits, 'visit', 'visits') + '</b>' + (t.visitors ? ' from ' + cnt(t.visitors, 'person', 'people') : '') + ' ' + esc(rt) + '. ' +
    p1(t.cartRate) + ' added a watch to the cart (' + n(t.cart) + ') and ' + n(t.opened) + ' opened the checkout.</p>');
  s.push('<p>' + (t.ordersShop ? '<b>' + n(t.ordersShop) + ' website order' + (t.ordersShop === 1 ? '' : 's') + '</b> in Labs OS, so one order for every ' + n(t.visitsPerOrder) + ' visits.'
    : 'No website orders in Labs OS in this period.') + (t.orderLog !== t.ordersShop ? ' The visit log itself saw ' + n(t.orderLog) + ' order' + (t.orderLog === 1 ? '' : 's') + ' through the BUY NOW window.' : '') + '</p>');
  var top = (d.segments.src || [])[0];
  if (top) s.push('<p>Most visits came from ' + esc(top.label) + ' (' + p1(top.share) + '). ' + p1(t.quickRate) + ' of all visits left at once.</p>');
  var f = (d.findings || [])[0];
  if (f) s.push('<p>First thing to look at: <b>' + esc(f.title) + '</b>.</p>');
  return s.join('');
}

function spark(vals) {
  if (!vals || vals.length < 2) return '';
  var hi = Math.max.apply(null, vals) || 1, w = 100, h = 26, pts = vals.map(function (v, i) { return (2 + i * (w - 4) / (vals.length - 1)).toFixed(1) + ',' + (h - 3 - (v / hi) * (h - 6)).toFixed(1); });
  var last = pts[pts.length - 1].split(',');
  return '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" aria-hidden="true"><polyline points="' + pts.join(' ') + '" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/><circle cx="' + last[0] + '" cy="' + last[1] + '" r="2.5" fill="currentColor"/></svg>';
}
function delta(now, before, isRate) {
  if (before == null || !isFinite(before)) return '';
  var diff = isRate ? now - before : (before ? 100 * (now - before) / before : null);
  if (diff == null) return '';
  var cls = Math.abs(diff) < (isRate ? 0.05 : 0.5) ? 'flat' : diff > 0 ? 'up' : 'down';
  var vs = esc(PREV_TXT[state.range] || 'before');
  if (cls === 'flat') return '<div class="d flat">Same as ' + vs + '</div>';
  var arrow = diff > 0 ? '▲' : '▼';
  return '<div class="d ' + cls + '">' + arrow + ' ' + (isRate ? Math.abs(Math.round(diff * 10) / 10) + ' points' : Math.abs(Math.round(diff)) + '%') + ' <span style="font-weight:500;color:var(--muted)">vs ' + vs + '</span></div>';
}
function kpis(d) {
  var t = d.totals, p = d.prev ? d.prev.totals : null, series = d.daily || [];
  var show = series.length > 1;
  function tile(label, value, ctx, del, vals) {
    return '<div class="wi-kpi"><div class="l">' + esc(label) + '</div><div class="v">' + value + '</div><div class="c">' + ctx + '</div>' + (del || '') + (show ? spark(vals) : '') + '</div>';
  }
  return tile('Visits', n(t.visits), t.visitors ? cnt(t.visitors, 'person', 'people') : '&nbsp;', p ? delta(t.visits, p.visits) : '', series.map(function (x) { return x.v; })) +
    tile('Added to cart', p1(t.cartRate), cnt(t.cart, 'visit', 'visits'), p ? delta(t.cartRate, p.cartRate, true) : '', series.map(function (x) { return x.c; })) +
    tile('Checkout opened', n(t.opened), p1(share(t.opened, t.visits)) + ' of visits', p ? delta(t.opened, p.opened) : '', series.map(function (x) { return x.o; })) +
    tile('Website orders', n(t.ordersShop), t.ordersShop ? '1 per ' + n(t.visitsPerOrder) + ' visits (Labs OS)' : 'Labs OS', p ? delta(t.ordersShop, p.ordersShop) : '', series.map(function (x) { return x.ordersShop; }));
}

function findings(d) {
  var list = d.findings || [];
  if (!list.length) return '<div class="wi-card wi-empty">Nothing stands out yet. Rules only speak once there are enough visits to be sure: usually a few days of real traffic.</div>';
  return '<div class="wi-fis">' + list.map(function (f) {
    var nums = (f.numbers || []).map(function (x) { return '<li>' + esc(x[0]) + ': <b>' + esc(typeof x[1] === 'number' ? n(x[1]) : x[1]) + '</b></li>'; }).join('');
    var size = '';
    if (f.size && (f.size.orders >= 0.5 || f.size.carts >= 1)) {
      var bits = [];
      if (f.size.carts >= 1) bits.push(n(f.size.carts) + ' more cart adds');
      if (f.size.orders >= 0.5) bits.push((f.size.orders < 1.5 ? 'about 1 more order' : 'about ' + n(Math.round(f.size.orders)) + ' more orders'));
      size = '<p class="size">Worth ' + esc(bits.join(' and ')) + ' a month' + (f.sizeNote ? ', ' + esc(f.sizeNote) : '') + '. A rough estimate.</p>';
    }
    var ex = [];
    (f.exampleKeys || []).forEach(function (k) { (d.examples[k] || []).forEach(function (sid) { if (ex.length < 5 && ex.indexOf(sid) < 0) ex.push(sid); }); });
    var exHtml = ex.length ? '<p class="ex">Example visits: ' + ex.map(function (sid, i) { return '<a href="/ops/visits.html#v=' + encodeURIComponent(sid) + '" target="_blank" rel="noopener">visit ' + (i + 1) + '</a>'; }).join('') + '</p>' : '';
    return '<article class="wi-fi ' + esc(f.kind) + '"><div class="top"><span class="kind">' + esc(KIND[f.kind] || f.kind) + '</span><span>' + esc(SURE[f.sure] || '') + '</span></div>' +
      '<h3>' + esc(f.title) + '</h3><p>' + esc(f.why) + '</p>' + (nums ? '<ul>' + nums + '</ul>' : '') + size +
      '<p><b>Suggested:</b> ' + esc(f.action) + '</p>' + exHtml + '</article>';
  }).join('') + '</div>';
}

function bars(rows) {
  // rows: [{ label, n, base, tip, ghost }]; bar length = n / base, base = the first row (whole chart, one scale)
  var top = rows.length ? rows[0].n || 1 : 1;
  return '<div class="wi-bars">' + rows.map(function (r) {
    var w = Math.max(0, Math.min(100, share(r.n, top)));
    var v = r.ghost ? 'not seen yet' : n(r.n) + (r.pct != null ? ' · ' + p1(r.pct) : '');
    return '<div class="wi-bar' + (r.ghost ? ' ghost' : '') + '" tabindex="0" data-tip="' + esc(r.tip) + '"><div class="lab"><span>' + esc(r.label) + '</span><b>' + esc(v) + '</b></div>' +
      '<div class="trk" data-v="' + esc(v) + '"><div class="fill" style="width:' + (r.ghost ? 0 : w.toFixed(2)) + '%"></div></div></div>';
  }).join('') + '</div>';
}
function funnel(d) {
  var f = {}; d.funnel.forEach(function (x) { f[x.key] = x; });
  if (!f.v || !f.v.n) return '<div class="wi-card wi-empty">No visits in this period.</div>';
  var seen = {}; (d.steps || []).forEach(function (s) { seen[s.stage] = 1; });
  var outer = ['v', 'w', 's', 't', 'c'].map(function (k, i, a) {
    var x = f[k], prev = i ? f[a[i - 1]].n : null;
    return { label: x.label, n: x.n, pct: i ? share(x.n, prev) : null, tip: x.label + ': ' + n(x.n) + (i ? ' (' + p1(share(x.n, prev)) + ' of the step before, ' + p1(share(x.n, f.v.n)) + ' of all visits)' : '') };
  });
  var stageOf = { o: 'Checkout opened', p: 'Phone number screen', vf: 'Phone verified', a: 'Address', pay: 'Payment', ord: 'Order placed' };
  var inner = [], last = null;
  ['o', 'p', 'vf', 'a', 'pay', 'ord'].forEach(function (k) {
    var x = f[k], ghost = k !== 'o' && !seen[stageOf[k]];
    inner.push({ label: x.label, n: x.n, ghost: ghost, pct: last != null && !ghost ? share(x.n, last) : null,
      tip: ghost ? x.label + ': Shiprocket has not sent a message we recognise for this step yet. People past it are counted at the next step.' : x.label + ': ' + n(x.n) + (last != null ? ' (' + p1(share(x.n, last)) + ' of the step before)' : '') });
    if (!ghost) last = x.n;
  });
  return '<div class="wi-two"><div class="wi-card wi-chart"><h3>From visit to cart</h3><p class="peak">Bars measured against all visits</p>' + bars(outer) + '</div>' +
    '<div class="wi-card wi-chart"><h3>Inside the checkout window</h3><p class="peak">Bars measured against checkouts opened</p>' + (f.o.n ? bars(inner) : '<div class="wi-empty">Nobody opened the checkout in this period.</div>') + '</div></div>';
}

/* tables: data-sort on each th; rows sorted in place */
function table(cols, rows, limit, id) {
  // cols: [{ key, label, num, fmt(row) }]
  if (!rows.length) return '<div class="wi-card wi-empty">Nothing in this period.</div>';
  var head = '<tr>' + cols.map(function (c, i) { return '<th data-i="' + i + '"' + (c.num ? ' data-num="1"' : '') + (c.tx ? ' class="tx"' : '') + ' title="Sort">' + esc(c.label) + '</th>'; }).join('') + '</tr>';
  var body = rows.map(function (r, ri) {
    return '<tr' + (limit && ri >= limit ? ' hidden data-more="1"' : '') + '>' + cols.map(function (c) {
      var raw = c.sortv ? c.sortv(r) : r[c.key];
      return '<td' + (c.tx ? ' class="tx"' : '') + ' data-s="' + esc(raw == null ? '' : raw) + '">' + (c.fmt ? c.fmt(r) : esc(r[c.key])) + '</td>';
    }).join('') + '</tr>';
  }).join('');
  var more = limit && rows.length > limit ? '<button class="wi-more" type="button" data-more-for="' + id + '">Show all ' + rows.length + '</button>' : '';
  return '<div class="wi-tw"><table class="wi-t" id="' + id + '"><thead>' + head + '</thead><tbody>' + body + '</tbody></table></div>' + more;
}
function wireTables(root) {
  Array.prototype.forEach.call(root.querySelectorAll('table.wi-t th'), function (th) {
    th.addEventListener('click', function () {
      var tb = th.closest('table'), i = +th.getAttribute('data-i'), num = th.hasAttribute('data-num');
      var asc = th.getAttribute('aria-sort') === 'descending';
      Array.prototype.forEach.call(tb.querySelectorAll('th'), function (x) { x.removeAttribute('aria-sort'); });
      th.setAttribute('aria-sort', asc ? 'ascending' : 'descending');
      var rows = Array.prototype.slice.call(tb.tBodies[0].rows);
      rows.sort(function (a, b) {
        var x = a.cells[i].getAttribute('data-s'), y = b.cells[i].getAttribute('data-s');
        var c = num ? (parseFloat(x) || 0) - (parseFloat(y) || 0) : x.localeCompare(y);
        return asc ? c : -c;
      });
      rows.forEach(function (r) { tb.tBodies[0].appendChild(r); r.hidden = false; });
      var btn = root.querySelector('[data-more-for="' + tb.id + '"]'); if (btn) btn.remove();
    });
  });
  Array.prototype.forEach.call(root.querySelectorAll('[data-more-for]'), function (b) {
    b.addEventListener('click', function () { Array.prototype.forEach.call(document.getElementById(b.getAttribute('data-more-for')).querySelectorAll('tr[data-more]'), function (r) { r.hidden = false; }); b.remove(); });
  });
}
function meter(v, max) { return '<span class="wi-meter" aria-hidden="true"><i style="width:' + Math.min(100, share(v, max || 1)).toFixed(1) + '%"></i></span>'; }

function watches(d) {
  var site = d.siteWatchCartRate;
  var flagged = {};
  (d.findings || []).forEach(function (f) {
    if (f.id === 'weak_watches') f.numbers.forEach(function (x) { flagged[x[0]] = 'weak'; });
    if (f.id === 'hidden_gems') f.numbers.forEach(function (x) { flagged[x[0]] = 'gem'; });
  });
  var rows = (d.watches || []).filter(function (w) { return w.v || w.ordersShop; });
  return '<p class="wi-note">Across all watch pages, ' + p1(site) + ' of visitors added the watch to cart.</p>' + table([
    { key: 'title', label: 'Watch', fmt: function (w) { return esc(w.title) + (flagged[w.title] === 'weak' ? '<span class="flag">rarely added</span>' : flagged[w.title] === 'gem' ? '<span class="flag good">added often</span>' : '') + '<br><small>' + esc(w.h) + '</small>'; } },
    { key: 'v', label: 'Visits', num: 1, fmt: function (w) { return n(w.v); } },
    { key: 'avgSec', label: 'Time on page', num: 1, fmt: function (w) { return w.v ? secs(w.avgSec) : ''; } },
    { key: 'photos3', label: '3+ photos', num: 1, fmt: function (w) { return w.v ? p1(w.photos3) : ''; } },
    { key: 'phoneSeen', label: 'Reached buttons (phone)', num: 1, fmt: function (w) { return w.v ? p1(w.phoneSeen) : ''; } },
    { key: 'c', label: 'Added to cart', num: 1, fmt: function (w) { return n(w.c) + (w.v ? ' <small>' + p1(w.cartRate) + '</small>' : ''); }, sortv: function (w) { return w.cartRate; } },
    { key: 'o', label: 'Checkout opened', num: 1, fmt: function (w) { return n(w.o); } },
    { key: 'ordersShop', label: 'Orders (Labs OS)', num: 1, fmt: function (w) { return n(w.ordersShop); } },
    { key: 'sizeg', label: 'Size guide', num: 1, fmt: function (w) { return n(w.sizeg); } },
  ], rows, 25, 'tWatches');
}

function sources(d) {
  var max = Math.max.apply(null, (d.segments.src || []).map(function (s) { return s.v; }).concat([1]));
  var common = [
    { key: 'v', label: 'Visits', num: 1, fmt: function (s) { return n(s.v) + meter(s.v, max); } },
    { key: 'share', label: 'Share', num: 1, fmt: function (s) { return p1(s.share); } },
    { key: 'quickRate', label: 'Left at once', num: 1, fmt: function (s) { return p1(s.quickRate); } },
    { key: 'cartRate', label: 'Added to cart', num: 1, fmt: function (s) { return p1(s.cartRate) + ' <small>' + n(s.c) + '</small>'; } },
    { key: 'o', label: 'Checkout opened', num: 1, fmt: function (s) { return n(s.o); } },
  ];
  var withOrders = common.concat([{ key: 'ordersShop', label: 'Orders (Labs OS)', num: 1, fmt: function (s) { return n(s.ordersShop); } }]);
  var lab = [{ key: 'label', label: 'Source', fmt: function (s) { return esc(s.label); } }];
  var out = table(lab.concat(withOrders), d.segments.src || [], 0, 'tSrc');
  out += '<div style="margin-top:10px">' + table([{ key: 'label', label: 'Device', fmt: function (s) { return esc(s.label); } }].concat(withOrders), d.segments.dev || [], 0, 'tDev') + '</div>' +
    '<div style="margin-top:10px">' + table([{ key: 'label', label: 'Browser', fmt: function (s) { return esc(s.label); } }].concat(withOrders), d.segments.app || [], 0, 'tApp') + '</div>';
  if ((d.segments.camp || []).length) out += '<p class="wi-note" style="margin-top:12px">Meta ad campaigns (utm_campaign on the ad link):</p>' + table([{ key: 'label', label: 'Campaign', fmt: function (s) { return esc(s.label); } }].concat(common), d.segments.camp, 10, 'tCamp');
  if ((d.segments.srcd || []).length) out += '<p class="wi-note" style="margin-top:12px">In more detail (ad placement, referring site):</p>' + table([{ key: 'label', label: 'Source and detail', fmt: function (s) { return esc(s.label); } }].concat(common), d.segments.srcd, 10, 'tSrcd');
  out += '<p class="wi-note" style="margin-top:8px">Visits from returning browsers: ' + esc(((d.segments.ret || []).find(function (x) { return x.key === 'Returning'; }) || { share: 0 }).share) + '%.</p>';
  return out;
}

function pages(d) {
  var land = table([
    { key: 'path', label: 'Landing page', fmt: function (r) { return esc(r.path) + '<br><small>' + esc(TPL[r.tpl] || r.tpl) + '</small>'; } },
    { key: 'v', label: 'Visits', num: 1, fmt: function (r) { return n(r.v); } },
    { key: 'quickRate', label: 'Left at once', num: 1, fmt: function (r) { return p1(r.quickRate); } },
    { key: 'watchRate', label: 'Opened a watch', num: 1, fmt: function (r) { return p1(r.watchRate); } },
    { key: 'cartRate', label: 'Added to cart', num: 1, fmt: function (r) { return p1(r.cartRate); } },
  ], d.landing || [], 12, 'tLand');
  var exits = table([
    { key: 'path', label: 'Last page seen', fmt: function (r) { return esc(r.path) + '<br><small>' + esc(TPL[r.tpl] || r.tpl) + '</small>'; } },
    { key: 'exits', label: 'Visits ended here', num: 1, fmt: function (r) { return n(r.exits); } },
    { key: 'exitRate', label: 'Of visits that saw it', num: 1, fmt: function (r) { return p1(r.exitRate); } },
    { key: 'avgSec', label: 'Time on page', num: 1, fmt: function (r) { return secs(r.avgSec); } },
  ], d.exits || [], 12, 'tExit');
  return '<div class="wi-two"><div>' + land + '</div><div>' + exits + '</div></div>';
}

function cols(vals, labels, tipFn, title, peakTxt) {
  var hi = Math.max.apply(null, vals.concat([0]));
  var bars = vals.map(function (v, i) {
    var h = hi ? Math.max(v ? 2 : 0, 100 * v / hi) : 0;
    return '<div class="col" tabindex="0" data-tip="' + esc(tipFn(i, v)) + '"><i style="height:' + h.toFixed(1) + '%"></i></div>';
  }).join('');
  return '<div class="wi-card wi-chart"><h3>' + esc(title) + '</h3><p class="peak">' + esc(peakTxt(hi)) + '</p><div class="wi-cols">' + bars + '</div>' +
    '<div class="wi-axis"><span>' + esc(labels[0]) + '</span><span>' + esc(labels[1]) + '</span><span>' + esc(labels[2]) + '</span></div></div>';
}
function when(d) {
  var H = d.hours || [], out = [];
  var hl = ['00:00', '12:00', '23:00'];
  out.push(cols(H.map(function (h) { return h.v; }), hl, function (i, v) { return String(i).padStart(2, '0') + ':00 to ' + String((i + 1) % 24).padStart(2, '0') + ':00: ' + cnt(v, 'visit', 'visits'); }, 'Visits by hour', function (hi) { return 'Busiest hour: ' + n(hi) + ' visits'; }));
  out.push(cols(H.map(function (h) { return h.c; }), hl, function (i, v) { return String(i).padStart(2, '0') + ':00 to ' + String((i + 1) % 24).padStart(2, '0') + ':00: ' + n(v) + ' cart adds'; }, 'Cart adds by hour', function (hi) { return 'Most in one hour: ' + n(hi); }));
  var D = d.daily || [];
  if (D.length > 1) {
    var dl = [day(D[0].day), D.length > 2 ? day(D[Math.floor(D.length / 2)].day) : '', day(D[D.length - 1].day)];
    out.push(cols(D.map(function (x) { return x.v; }), dl, function (i, v) { return day(D[i].day) + ': ' + cnt(v, 'visit', 'visits'); }, 'Visits per day', function (hi) { return 'Highest: ' + n(hi); }));
    out.push(cols(D.map(function (x) { return x.c; }), dl, function (i, v) { return day(D[i].day) + ': ' + n(v) + ' cart adds, ' + n(D[i].o) + ' checkouts opened'; }, 'Cart adds per day', function (hi) { return 'Highest: ' + n(hi); }));
    out.push(cols(D.map(function (x) { return x.ordersShop; }), dl, function (i, v) { return day(D[i].day) + ': ' + n(v) + ' website orders (Labs OS)'; }, 'Website orders per day (Labs OS)', function (hi) { return 'Highest: ' + n(hi); }));
  }
  var table1 = table([{ key: 'h', label: 'Hour', fmt: function (r) { return String(r.h).padStart(2, '0') + ':00'; }, sortv: function (r) { return String(r.h).padStart(2, '0'); } },
    { key: 'v', label: 'Visits', num: 1, fmt: function (r) { return n(r.v); } }, { key: 'c', label: 'Cart adds', num: 1, fmt: function (r) { return n(r.c); } },
    { key: 'o', label: 'Checkouts', num: 1, fmt: function (r) { return n(r.o); } }, { key: 'ordersShop', label: 'Orders (Labs OS)', num: 1, fmt: function (r) { return n(r.ordersShop); } }], H, 0, 'tHours');
  return '<div class="wi-two">' + out.join('') + '</div><details style="margin-top:10px"><summary class="wi-note" style="cursor:pointer">The same as a table</summary>' + table1 + '</details>';
}

function taps(d) {
  var rows = (d.taps || []).filter(function (t) { return t.k !== 'other'; }).map(function (t) { return { what: TAP[t.k] || t.k, where: TPL[t.tpl] || t.tpl, n: t.n }; });
  var out = table([{ key: 'what', label: 'Button', fmt: function (r) { return esc(r.what); } }, { key: 'where', label: 'On', tx: 1, fmt: function (r) { return esc(r.where); } }, { key: 'n', label: 'Taps', num: 1, fmt: function (r) { return n(r.n); } }], rows, 12, 'tTaps');
  var cards = (d.cards || []).map(function (c) { return { where: TPL[c.tpl] || c.tpl, pos: 'Cards ' + c.k, n: c.n }; });
  if (cards.length) out += '<p class="wi-note" style="margin-top:12px">Which watch card people tap, by its place in the grid:</p>' + table([{ key: 'pos', label: 'Position', fmt: function (r) { return esc(r.pos); } }, { key: 'where', label: 'On', tx: 1, fmt: function (r) { return esc(r.where); } }, { key: 'n', label: 'Taps', num: 1, fmt: function (r) { return n(r.n); } }], cards, 10, 'tCards');
  var other = (d.other || []).map(function (o) { return { label: o.k, where: TPL[o.tpl] || o.tpl, n: o.n }; });
  if (other.length) out += '<p class="wi-note" style="margin-top:12px">Other things people tapped (the text on them):</p>' + table([{ key: 'label', label: 'Text', fmt: function (r) { return esc(r.label); } }, { key: 'where', label: 'On', tx: 1, fmt: function (r) { return esc(r.where); } }, { key: 'n', label: 'Taps', num: 1, fmt: function (r) { return n(r.n); } }], other, 10, 'tOther');
  return out;
}

function searches(d) {
  return table([{ key: 'q', label: 'Searched for', fmt: function (r) { return '"' + esc(r.q) + '"'; } }, { key: 'v', label: 'Visits', num: 1, fmt: function (r) { return n(r.v); } },
    { key: 'found', label: 'Then opened a watch', num: 1, fmt: function (r) { return n(r.found) + (r.v ? ' <small>' + p1(share(r.found, r.v)) + '</small>' : '') + (r.v >= 3 && !r.found ? '<span class="flag">nothing found</span>' : ''); } }], d.search || [], 12, 'tSearch');
}

function problems(d) {
  var x = d.dead || {}, s = [];
  s.push('<div class="wi-card wi-health"><div>BUY NOW taps: <b>' + n(x.bn) + '</b>. Opened nothing within 15 seconds: <b>' + n(x.taps) + '</b>' + (x.bn ? ' (' + p1(share(x.taps, x.bn)) + ')' : '') + '.</div>' +
    '<div>Phone visits to a watch page that reached the BUY NOW and Add to cart buttons: <b>' + p1(d.seenPhone.rate) + '</b> of ' + n(d.seenPhone.pages) + (d.seenPhone.avgSec ? ', after ' + secs(d.seenPhone.avgSec) + ' on average' : '') + '.</div></div>');
  s.push('<div style="margin-top:10px">' + table([{ key: 'm', label: 'Error message', fmt: function (r) { return esc(r.m) + (r.noise ? ' <small>(everyday noise: ad blockers, dropped connections)</small>' : ''); } },
    { key: 'v', label: 'Visits', num: 1, fmt: function (r) { return n(r.v); } }, { key: 'withCart', label: 'Still added to cart', num: 1, fmt: function (r) { return n(r.withCart); } }], d.errors || [], 10, 'tErr') + '</div>');
  return s.join('');
}

function steps(d) {
  return table([{ key: 'name', label: 'Message from the window', fmt: function (r) { return esc(r.name); } }, { key: 'stage', label: 'Read as', tx: 1, fmt: function (r) { return esc(r.stage); } },
    { key: 'v', label: 'Visits', num: 1, fmt: function (r) { return n(r.v); } }], d.steps || [], 15, 'tSteps');
}

function health(d) {
  var h = d.health, ex = d.totals.excluded || {}, feed = h.feed || {};
  return '<div class="wi-card wi-health">' +
    '<div>Last real visit: <b>' + esc(h.last_real_at ? istTime(h.last_real_at) + ' (' + ago(h.last_real_at) + ')' : 'none yet') + '</b>. Visits started in the last 3 hours: <b>' + n(h.visits_last_3h) + '</b>.</div>' +
    '<div>Collecting since: <b>' + esc(h.first_real_day ? day(h.first_real_day) : 'not yet live') + '</b>. Totals updated ' + esc(istTime(d.generated_at)) + ', every 15 minutes.</div>' +
    '<div>Left out of every total in this period: <b>' + n(ex.bot) + '</b> robots, <b>' + n(ex.test) + '</b> test visits, <b>' + n(ex.preview) + '</b> draft-theme previews' + (ex.nopage ? ', <b>' + n(ex.nopage) + '</b> visits with no page recorded' : '') + '.</div>' +
    '<div>Labs OS orders: ' + (feed.ok ? '<b>' + n(feed.orders) + '</b> website orders in the feed, updated ' + esc(ago(feed.generated_at)) + (feed.error ? '. ' + esc(feed.error) : '') : '<b>not available</b>') +
    '. Orders matched to a visit in this period: <b>' + n(d.orders.matched) + '</b> of ' + n(d.orders.count) + ' (' + n(d.orders.byNumber) + ' by order number, the rest by time).</div>' +
    '<div>Mails (Monday report, no-visits alert): <b>' + (!h.mail ? 'not checked yet' : h.mail.error ? 'not going out' : 'working') + '</b>' + (h.mail && h.mail.error ? ': ' + esc(h.mail.error) : h.mail && h.mail.checked ? ', last checked ' + esc(ago(h.mail.checked)) : '') + '.</div>' +
    '<div>Visit log size: <b>' + (h.db_bytes / 1048576).toFixed(1) + ' MB</b>. Visits summarised in the last update: ' + n(h.summarized) + (h.broken ? ', ' + n(h.broken) + ' skipped' : '') + ', in ' + n(h.rollup_ms) + ' ms.</div>' +
    '</div>';
}

/* ---------- tooltips: hover and keyboard focus, text only ---------- */
var tip = document.getElementById('wiTip'), tipFor = null;
function showTip(el, x, y) {
  var t = el.getAttribute('data-tip'); if (!t) return;
  tip.textContent = t; tip.style.opacity = '1';
  var r = tip.getBoundingClientRect(), W = window.innerWidth;
  tip.style.left = Math.max(6, Math.min(W - r.width - 6, x - r.width / 2)) + 'px';
  tip.style.top = Math.max(6, y - r.height - 12) + 'px';
}
document.addEventListener('pointermove', function (e) {
  var el = e.target.closest && e.target.closest('[data-tip]');
  if (el) { tipFor = el; showTip(el, e.clientX, e.clientY); } else if (tipFor) { tipFor = null; tip.style.opacity = '0'; }
});
document.addEventListener('focusin', function (e) { var el = e.target.closest && e.target.closest('[data-tip]'); if (el) { var r = el.getBoundingClientRect(); showTip(el, r.left + r.width / 2, r.top); } });
document.addEventListener('focusout', function () { tip.style.opacity = '0'; });

/* ---------- controls ---------- */
document.getElementById('tabs').addEventListener('click', function (e) {
  var b = e.target.closest('button'); if (!b) return;
  state.range = b.getAttribute('data-r'); state.picked = true; writeHash(); load(false);
});
document.getElementById('sample').addEventListener('change', function (e) { state.sample = e.target.checked; writeHash(); load(false); });
readHash();
load(true);
setInterval(function () { if (document.visibilityState === 'visible') load(false); }, 5 * 60000);
})();
"""


def build():
    doc = ("<!doctype html>\n<html lang=\"en\"><head>\n"
           "<meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">\n"
           "<meta name=\"color-scheme\" content=\"light dark\"><title>Website insights · Labs OS</title>\n"
           "<style>" + HUB_STYLE + CSS + "</style></head>\n<body>"
           + BODY.replace("__HEADER__", hub_header("tools")).replace("__FOOTER__", hub_footer())
           + "<script>" + WHOAMI_JS + "</script>\n<script>" + JS + "</script>\n</body></html>\n")
    tmp = OUT + ".tmp"
    with open(tmp, "w") as f:
        f.write(doc)
    import os
    os.replace(tmp, OUT)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
