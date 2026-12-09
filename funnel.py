#!/usr/bin/env python3
"""Funnel: admin tool. Renders /var/www/ops/funnel.html (10 Dec 2026).

A master sheet for marketing: every step from first sight to an order, by month, week or day, for all traffic, ads
only or organic only, with the platforms' reported orders one tap away from the real ones. The numbers come from
funnel_data.py through GET /ops/agent/api/funnel (admin only). The page itself holds no data.

What is on it, top to bottom:
  filter row     traffic (all, ads, organic), view by (month, week, day), how far back, orders (actual, reported)
  tiles          totals for the chosen stretch, against the stretch before it
  funnel chart   one chart: every step as a line on a stretched scale, with the click and order rates in their own
                 strips underneath, all on one time axis with one crosshair
  master sheet   the same numbers as a table, newest first, with a CSV download
  side by side   overall, ads and organic funnels for the chosen stretch
  reported v actual, where visits come from, whether ads lift organic, Meta's campaign table, how to read it

The page is admin only twice over: access_store.can_open_path fails closed for /ops pages it does not know, and the
API checks the caller itself. Campaign names come from Meta, so they go through esc() before they reach the page.
Charts follow the dataviz rules: no second y axis (rates get their own strips), a legend that also switches lines on
and off, a crosshair tooltip, a table beside the chart, and a palette checked with the validator on both card colours.
"""
import os
import sys

sys.path.insert(0, "/root/ops-dashboard")
from hub_shell import HUB_STYLE, hub_header, hub_footer, WHOAMI_JS

OUT = "/var/www/ops/funnel.html"

CSS = r"""
  :root{--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#008a17;--s7:#6a4ce2;
    --grid:#e9e8e4;--axis:#c4c2bb;--track:#ecebe6;}
  @media (prefers-color-scheme: dark){:root{--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;--s7:#9887ef;
    --grid:#2c2c30;--axis:#47474c;--track:#2a2a2e;}}
  .wrap{max-width:1240px;}
  #out,.fn-sec,.fn-card,.fn-tw,.fn-chart,.fn-three>*{min-width:0;max-width:100%;}
  .fn-bar{position:sticky;top:0;z-index:30;background:var(--bg);display:flex;flex-wrap:wrap;gap:8px 16px;align-items:flex-end;
    padding:8px 0 10px;border-bottom:1px solid var(--border);margin:0 0 10px;}
  @media (max-width:700px){.fn-bar{position:static;}}
  .fn-ctl{display:flex;flex-direction:column;gap:3px;min-width:0;}
  .fn-ctl>span{font-size:11px;font-weight:650;color:var(--muted);}
  .fn-ctl .seg button{white-space:nowrap;}
  .fn-src{font-size:12px;color:var(--muted);margin:0 0 10px;line-height:1.5;}
  .fn-mode{font-size:12.5px;color:var(--body);margin:0 0 12px;}
  .fn-banner{border-radius:var(--r);padding:11px 14px;margin:0 0 10px;font-size:13.5px;line-height:1.45;border:1px solid var(--accent);background:var(--accent-bg);color:var(--ink);}
  .fn-banner.bad{border-color:var(--bad);background:var(--bad-bg);}
  .fn-banner b{display:block;margin-bottom:2px;}
  .fn-kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;}
  @media (min-width:860px){.fn-kpis{grid-template-columns:repeat(4,minmax(0,1fr));}}
  .fn-kpi{background:var(--card);border:1px solid var(--border);border-radius:var(--r);padding:12px 13px;min-width:0;}
  .fn-kpi .l{font-size:12px;color:var(--muted);font-weight:600;}
  .fn-kpi .v{font-size:23px;font-weight:700;letter-spacing:-.02em;color:var(--ink);margin:2px 0 1px;overflow-wrap:anywhere;}
  .fn-kpi .c{font-size:12px;color:var(--body);line-height:1.4;}
  .fn-kpi .d{font-size:12px;font-weight:650;margin-top:2px;}
  .up{color:var(--good);} .down{color:var(--bad);} .flat{color:var(--muted);}
  .fn-split{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;color:var(--body);margin:10px 2px 0;}
  .fn-split b{color:var(--ink);}
  .fn-sec{margin:26px 0 0;}
  .fn-sec>h2{font-size:16px;margin:0 0 4px;letter-spacing:-.01em;}
  .fn-sec>.sub{font-size:12.5px;color:var(--muted);margin:0 0 10px;max-width:860px;line-height:1.5;}
  .fn-card{background:var(--card);border:1px solid var(--border);border-radius:var(--r);padding:14px;}
  .fn-legend{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px;}
  .fn-chip{display:inline-flex;align-items:center;gap:6px;font:inherit;font-size:12.5px;font-weight:600;color:var(--ink);
    background:var(--card);border:1px solid var(--border-2);border-radius:999px;padding:5px 10px;cursor:pointer;}
  .fn-chip i{width:12px;height:3px;border-radius:2px;flex:none;}
  .fn-chip[aria-pressed="false"]{color:var(--muted);border-color:var(--border);background:transparent;}
  .fn-chip[aria-pressed="false"] i{background:var(--border-2) !important;}
  .fn-chart{position:relative;}
  .fn-chart svg{display:block;width:100%;height:auto;touch-action:pan-y;outline:none;overflow:visible;}
  .fn-chart svg:focus-visible{outline:2px solid var(--accent);outline-offset:3px;border-radius:6px;}
  .fn-chart text{font-family:var(--sans);fill:var(--muted);font-size:11px;font-variant-numeric:tabular-nums;}
  .fn-chart .pt{fill:var(--ink);font-size:12px;font-weight:650;}
  .fn-chart .pn{fill:var(--muted);font-weight:400;}
  .fn-chart .el{fill:var(--ink);font-size:11.5px;}
  .fn-chart .gr{stroke:var(--grid);stroke-width:1;}
  .fn-chart .ax,.fn-chart .ch{stroke:var(--axis);stroke-width:1;}
  .fn-chart .ln{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round;}
  .fn-tip{position:absolute;z-index:5;pointer-events:none;background:var(--card);color:var(--body);border:1px solid var(--border-2);
    border-radius:10px;box-shadow:var(--shadow-lg);padding:9px 11px;font-size:12px;line-height:1.55;min-width:180px;}
  .fn-tip .h{display:block;color:var(--ink);font-size:12.5px;font-weight:700;margin-bottom:4px;}
  .fn-tip .r{display:flex;align-items:center;gap:7px;white-space:nowrap;}
  .fn-tip .r b{color:var(--ink);font-variant-numeric:tabular-nums;min-width:62px;text-align:right;}
  .fn-tip .r i{width:10px;height:3px;border-radius:2px;flex:none;}
  .fn-tip hr{border:0;border-top:1px solid var(--border);margin:5px 0;}
  .fn-tools{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;margin:0 0 10px;font-size:13px;color:var(--body);}
  .fn-tools label{display:inline-flex;gap:6px;align-items:center;cursor:pointer;}
  .fn-tw{overflow:auto;max-height:72vh;border:1px solid var(--border);border-radius:var(--r);background:var(--card);-webkit-overflow-scrolling:touch;}
  table.fn-t{border-collapse:separate;border-spacing:0;width:100%;font-size:13px;}
  .fn-t th,.fn-t td{padding:8px 11px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--border);font-variant-numeric:tabular-nums lining-nums;}
  .fn-t th{position:sticky;top:0;z-index:2;background:var(--card-2);color:var(--muted);font-size:11.5px;font-weight:650;vertical-align:bottom;}
  .fn-t th small{display:block;font-weight:500;font-size:10.5px;}
  .fn-t th:first-child,.fn-t td:first-child{position:sticky;left:0;z-index:1;text-align:left;background:var(--card);color:var(--ink);font-weight:600;}
  .fn-t th:first-child{z-index:3;background:var(--card-2);}
  .fn-t tr.tot td,.fn-t tr.tot td:first-child{font-weight:700;color:var(--ink);background:var(--card-2);}
  .fn-t td.txt,.fn-t th.txt{text-align:left;white-space:normal;min-width:150px;}
  .fn-t td small{display:block;font-size:11px;color:var(--muted);font-weight:500;}
  .fn-t .dl{display:block;font-size:11px;font-weight:650;}
  .fn-t .bar{display:inline-block;vertical-align:middle;width:64px;height:6px;border-radius:3px;background:var(--track);margin-left:8px;overflow:hidden;}
  .fn-t .bar i{display:block;height:100%;border-radius:3px;background:var(--s1);}
  .fn-three{display:grid;gap:10px;grid-template-columns:minmax(0,1fr);}
  @media (min-width:900px){.fn-three{grid-template-columns:repeat(3,minmax(0,1fr));}}
  .fn-fun h3{font-size:14.5px;margin:0 0 3px;color:var(--ink);}
  .fn-fun .money{font-size:12.5px;color:var(--body);margin:0 0 8px;line-height:1.5;min-height:38px;}
  .fn-st{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:3px 10px;align-items:baseline;padding:8px 0;border-top:1px solid var(--border);}
  .fn-st .n{font-size:13px;color:var(--body);}
  .fn-st .v{font-size:15.5px;font-weight:700;color:var(--ink);font-variant-numeric:tabular-nums;}
  .fn-st .m{grid-column:1/-1;display:flex;align-items:center;gap:8px;font-size:11.5px;color:var(--muted);}
  .fn-st .m .t{flex:0 0 38%;height:6px;border-radius:3px;background:var(--track);overflow:hidden;}
  .fn-st .m .t i{display:block;height:100%;min-width:2px;border-radius:3px;background:var(--s1);}
  .fn-read{font-size:14px;line-height:1.55;color:var(--ink);margin:0 0 12px;max-width:860px;}
  .fn-notes{font-size:13px;line-height:1.6;color:var(--body);margin:10px 0 0;padding-left:18px;max-width:900px;}
  .fn-notes li{margin:0 0 5px;}
  .fn-empty{padding:36px 14px;text-align:center;color:var(--muted);font-size:14px;}
  .fn-loading{opacity:.55;transition:opacity .15s;}
"""

BODY = r"""
<div class="wrap">
  __HEADER__
  <main>
    <div class="page-head">
      <h1 class="page-title">Funnel</h1>
      <p class="page-sub">Every step from first sight to an order. Ads and organic side by side, and what Meta and Google report next to what the store really got.</p>
    </div>
    <div class="fn-bar" id="bar">
      <div class="fn-ctl"><span>Traffic</span><div class="seg" role="group" aria-label="Traffic" data-k="seg">
        <button type="button" data-v="all">All</button><button type="button" data-v="paid">Ads</button><button type="button" data-v="organic">Organic</button></div></div>
      <div class="fn-ctl"><span>View by</span><div class="seg" role="group" aria-label="View by" data-k="grain">
        <button type="button" data-v="month">Month</button><button type="button" data-v="week">Week</button><button type="button" data-v="day">Day</button></div></div>
      <div class="fn-ctl"><span>Show</span><div class="seg" role="group" aria-label="How far back" data-k="n" id="rangeSeg"></div></div>
      <div class="fn-ctl"><span>Orders</span><div class="seg" role="group" aria-label="Orders" data-k="orders">
        <button type="button" data-v="actual">Actual</button><button type="button" data-v="reported">Reported</button></div></div>
    </div>
    <p class="fn-src" id="src"></p>
    <div id="banners"></div>
    <div id="out"><div class="fn-empty">Loading the numbers.</div></div>
    __FOOTER__
  </main>
</div>
"""

SECTIONS = r"""
<p class="fn-mode" id="mode"></p>
<div class="fn-kpis" id="kpis"></div>
<div class="fn-split" id="split"></div>

<section class="fn-sec">
  <h2>The funnel over time</h2>
  <p class="sub">Every step in one chart. The top panel uses a stretched scale so lakhs of impressions and a handful of orders fit together: each gridline is 10 times the one below it. The strips underneath show the rates. Tap a name to hide or show its line.</p>
  <div class="fn-card">
    <div class="fn-legend" id="legend"></div>
    <div class="fn-chart" id="chart"></div>
  </div>
</section>

<section class="fn-sec">
  <h2>Master sheet</h2>
  <p class="sub" id="sheetSub"></p>
  <div class="fn-tools">
    <label><input type="checkbox" id="delta"> Show the change from the row before</label>
    <button type="button" class="btn" id="csv">Download CSV</button>
  </div>
  <div class="fn-tw"><table class="fn-t" id="sheet"></table></div>
</section>

<section class="fn-sec">
  <h2>Overall, ads and organic side by side</h2>
  <p class="sub" id="funSub"></p>
  <div class="fn-three" id="funnels"></div>
</section>

<section class="fn-sec">
  <h2>Reported against actual</h2>
  <p class="sub">What Meta and Google Analytics say happened, next to what the visit logs and the store show, for the stretch chosen above. Only days both sides have numbers for are counted.</p>
  <div class="fn-tw"><table class="fn-t" id="reality"></table></div>
  <ul class="fn-notes" id="realityNotes"></ul>
</section>

<section class="fn-sec">
  <h2>Where the visits come from</h2>
  <p class="sub">Google Analytics visits for the stretch chosen above, by where the visit started.</p>
  <div class="fn-tw"><table class="fn-t" id="channels"></table></div>
</section>

<section class="fn-sec">
  <h2>Do ads bring organic visits too?</h2>
  <p class="sub">Ads can bring visits that are not labelled as ads: someone sees an ad, then searches the name on Google, or opens the Instagram profile and taps the link there. This looks at the whole sheet, week by week, whatever is chosen above.</p>
  <div class="fn-card">
    <p class="fn-read" id="haloRead"></p>
    <div class="fn-chart" id="haloChart"></div>
  </div>
  <p class="sub" style="margin-top:14px">Days with ads running against days without, inside the same month, so the site's own growth over the year does not blur the picture. Each cell is visits a day: with ads, then without.</p>
  <div class="fn-tw"><table class="fn-t" id="haloTable"></table></div>
  <ul class="fn-notes">
    <li><b>Clean signs:</b> Google search visits and searches for our name. An ad cannot land there by itself, so a rise on ad days points to people who saw an ad and came looking.</li>
    <li><b>Mixed signs:</b> Instagram and social, and Direct. These also hold ad visitors who arrived without an ad tag, for example through the profile link, so a rise there is partly ad traffic under another name.</li>
    <li>This shows what moved together. It is a hint, not proof, and only a few months have both kinds of day.</li>
  </ul>
</section>

<section class="fn-sec">
  <h2>Campaigns, as Meta reports them</h2>
  <p class="sub" id="campSub"></p>
  <div class="fn-tools"><div class="seg" role="group" aria-label="Campaign period" id="campSeg"></div></div>
  <div class="fn-tw"><table class="fn-t" id="camps"></table></div>
</section>

<section class="fn-sec">
  <h2>How to read this page</h2>
  <ul class="fn-notes">
    <li><b>Impressions and clicks</b> exist for two places only: Meta ads and Google search. All traffic adds the two. Instagram posts, Direct and AI assistants have visits but no impression count.</li>
    <li><b>Visits</b> are Google Analytics sessions. <b>Unique visitors</b> are people: one person visiting three times is three visits and one visitor. Visitors are counted fresh for each month, week or stretch, so they do not add up across rows.</li>
    <li><b>Ads</b> means the visit came through an ad link (a paid tag on the link). <b>Organic</b> is every other visit: Google search, Instagram and social, DM bot links, AI assistants, Direct and the rest.</li>
    <li><b>Viewed a watch, Added to cart, Started checkout</b> count visits in which that happened, not taps. Started checkout is counted from 28 Nov 2026, when the Shiprocket checkout began reporting it.</li>
    <li><b>Orders (actual)</b> are Shopify orders, minus cancelled ones. Each is read for its own trail: from an ad link, organic, no trail, or made by the team in Shopify for a chat sale. All = from ads + organic + no trail + made by team.</li>
    <li><b>CVR</b> is website orders divided by visits. Orders made by the team are left out of CVR because they had no website visit, but they are in the order and sales totals.</li>
    <li><b>Orders (reported)</b> are what the platforms claim: Meta's purchases for ads, Google Analytics purchases for the rest.</li>
    <li><b>Ad spend per order</b> on All traffic divides all ad spend by all orders, chat sales included, because message ads end in chat sales.</li>
    <li>A rate is left blank when it would rest on too little to mean anything: under 50 visits, 200 impressions or 5 carts.</li>
    <li>A small "3 of 30 days" under a number in the sheet means the source had numbers for only part of that month or week.</li>
    <li>A dash means no number for that day yet, never zero. Search Console runs two to three days behind. A dashed line end and "to 9 Dec" mark a month or week that is still filling up.</li>
  </ul>
</section>
"""

JS = r"""
(function () {
'use strict';
const API = '/ops/agent/api/funnel';
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const SECTIONS = __SECTIONS__;
const S = {seg: 'all', grain: 'month', n: 0, orders: 'actual', delta: false, off: {views: true}, camp: 'last_30d'};
const DEFAULT_N = {month: 0, week: 13, day: 30};
const SEG_NAME = {all: 'All traffic', paid: 'Ads', organic: 'Organic'};
let D = null, polls = 0, sheetRows = null;

// ---------- numbers as text
const nf = v => v == null ? '-' : Math.round(v).toLocaleString('en-IN');
const inr = v => v == null ? '-' : '₹' + Math.round(v).toLocaleString('en-IN');
const inr1 = v => v == null ? '-' : '₹' + (v < 100 ? v.toFixed(1) : Math.round(v).toLocaleString('en-IN'));
const pc = v => { if (v == null) return '-'; const p = v * 100; return (p >= 10 ? p.toFixed(0) : p >= 1 ? p.toFixed(1) : p.toFixed(2)) + '%'; };
const xr = v => v == null ? '-' : v.toFixed(v >= 10 ? 0 : 1) + 'x';
const short = v => v >= 1e7 ? trim(v / 1e7) + 'Cr' : v >= 1e5 ? trim(v / 1e5) + 'L' : v >= 1e3 ? trim(v / 1e3) + 'k' : String(Math.round(v));
function trim(v) { return (Math.round(v * 10) / 10).toString(); }
const dayLabel = d => +d.slice(8) + ' ' + MON[+d.slice(5, 7) - 1];

// ---------- series maths. null means "no number for that day", and it never counts as zero
function add(a, b) { return a.map((v, i) => (v == null || b[i] == null) ? null : v + b[i]); }
function sum(a, i0, i1) { if (!a) return null; let t = 0, n = 0; for (let i = i0; i <= i1; i++) if (a[i] != null) { t += a[i]; n++; } return n ? t : null; }
// a rate over a stretch uses only the days both of its halves have, so a source that stops early cannot bend it
// `min` is the least the bottom half must add up to: 1 order on 2 visits is not a 50% rate worth drawing
function ratio(a, b, i0, i1, min) { if (!a || !b) return null; let x = 0, y = 0; for (let i = i0; i <= i1; i++) if (a[i] != null && b[i] != null) { x += a[i]; y += b[i]; } return y > 0 && y >= (min || 0) ? x / y : null; }
function gaps(a, i0, i1) { let n = 0; for (let i = i0; i <= i1; i++) if (a[i] == null) n++; return n; }
const plus = (a, b) => (a == null && b == null) ? null : (a || 0) + (b || 0);
function pair(a, b, i0, i1) { let x = 0, y = 0, n = 0; for (let i = i0; i <= i1; i++) if (a[i] != null && b[i] != null) { x += a[i]; y += b[i]; n++; } return n ? [x, y] : [null, null]; }

function isoWeek(s) {
  const d = new Date(s + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + 3 - ((d.getUTCDay() + 6) % 7));
  const y = d.getUTCFullYear(), w1 = new Date(Date.UTC(y, 0, 4));
  const wk = 1 + Math.round(((d - w1) / 864e5 - 3 + ((w1.getUTCDay() + 6) % 7)) / 7);
  return '' + y + (wk < 10 ? '0' : '') + wk;
}
function stillOpen(grain, last) {
  const d = new Date(last + 'T00:00:00Z');
  if (grain === 'week') return d.getUTCDay() !== 0;
  if (grain === 'month') { const t = new Date(d); t.setUTCDate(d.getUTCDate() + 1); return t.getUTCMonth() === d.getUTCMonth(); }
  return false;
}
function buckets(grain, from) {
  const out = []; let cur = null;
  D.days.forEach((d, i) => {
    if (d < from) return;
    const k = grain === 'day' ? d : grain === 'month' ? d.slice(0, 4) + d.slice(5, 7) : isoWeek(d);
    if (!cur || cur.key !== k) { cur = {key: k, i0: i, first: d}; out.push(cur); }
    cur.i1 = i; cur.last = d;
  });
  out.forEach((b, j) => {
    b.open = j === out.length - 1 && stillOpen(grain, b.last);
    const to = b.open ? ' (to ' + dayLabel(b.last) + ')' : '';
    if (grain === 'day') { b.label = dayLabel(b.first); b.long = b.label + ' ' + b.first.slice(0, 4); }
    else if (grain === 'week') { b.label = dayLabel(b.first); b.long = 'Week of ' + b.label + to; }
    else { b.label = MON[+b.key.slice(4) - 1]; b.long = b.label + ' ' + b.key.slice(0, 4) + to; }
  });
  return out;
}
function usersFor(grain, b, seg) {
  if (grain === 'day') return D.seg[seg].users[b.i0];
  const u = (D.users[grain][b.key] || {})[seg];
  return u != null ? u : (sum(D.seg[seg].visits, b.i0, b.i1) === 0 ? 0 : null);
}

// ---------- the daily series for one traffic choice
function daily(seg, mode) {
  const m = D.meta, g = D.gsc, o = D.orders, s = D.seg[seg], ads = seg !== 'organic', se = seg !== 'paid';
  const x = {visits: s.visits, views: s.views, carts: s.carts, checkouts: s.checkouts,
    adImpr: ads ? m.impr : null, adClicks: ads ? m.clicks : null, spend: ads ? m.spend : null, chats: ads ? m.chats : null,
    seImpr: se ? g.impr : null, seClicks: se ? g.clicks : null};
  // On All traffic these two are the ad count plus the search count, each added up over its own days (see measure).
  // Adding them day by day would throw away the ad numbers for every day Search Console has not reported yet.
  x.both = seg === 'all';
  x.impr = x.both ? null : ads ? m.impr : g.impr;
  x.clicks = x.both ? null : ads ? m.clicks : g.clicks;
  if (mode === 'reported') {
    x.orders = seg === 'paid' ? m.purchases : s.ga_orders; x.webOrders = x.orders;
    x.sales = seg === 'paid' ? m.value : s.ga_sales;
  } else if (seg === 'all') {
    x.webOrders = add(add(o.paid.n, o.organic.n), o.unknown.n);
    x.orders = add(x.webOrders, o.team.n);
    x.sales = add(add(add(o.paid.v, o.organic.v), o.unknown.v), o.team.v);
    x.fromAds = o.paid.n; x.fromOrganic = o.organic.n; x.noTrail = o.unknown.n; x.team = o.team.n;
  } else { x.orders = o[seg].n; x.webOrders = x.orders; x.sales = o[seg].v; }
  return x;
}
const SUMS = ['spend', 'impr', 'clicks', 'adImpr', 'adClicks', 'seImpr', 'seClicks', 'visits', 'views', 'carts', 'checkouts', 'orders', 'webOrders', 'sales', 'fromAds', 'fromOrganic', 'noTrail', 'team', 'chats'];
function measure(x, i0, i1, users) {
  const r = {users: users, part: {}};
  SUMS.forEach(k => { r[k] = sum(x[k], i0, i1); r.part[k] = x[k] ? gaps(x[k], i0, i1) : 0; });
  if (x.both) { r.impr = plus(r.adImpr, r.seImpr); r.clicks = plus(r.adClicks, r.seClicks); }
  const q = (a, b, min) => ratio(x[a], x[b], i0, i1, min);
  r.adCtr = q('adClicks', 'adImpr', 200); r.seCtr = q('seClicks', 'seImpr', 200);
  r.viewRate = q('views', 'visits', 50); r.cartRate = q('carts', 'visits', 50); r.cartOfViews = q('carts', 'views', 50);
  r.checkoutRate = q('checkouts', 'carts', 5); r.orderOfCarts = q('webOrders', 'carts', 5); r.cvr = q('webOrders', 'visits', 50);
  r.clickVisit = q('visits', 'adClicks', 50); r.cpc = q('spend', 'adClicks'); r.cpv = q('spend', 'visits');
  r.cpo = q('spend', 'orders'); r.roas = q('sales', 'spend'); r.aov = q('sales', 'orders');
  return r;
}
function currentRange() { return D.ranges.find(r => r.grain === S.grain && r.n === S.n) || D.ranges.find(r => r.grain === S.grain); }
function rangeName(r) { return r.n === 0 ? 'Everything' : r.n + ' ' + r.grain + 's'; }

// ---------- what each column is called and how it reads
function colName(k, seg) {
  const n = {spend: 'Ad spend', impr: seg === 'paid' ? 'Ad impressions' : seg === 'organic' ? 'Search impressions' : 'Impressions',
    clicks: seg === 'paid' ? 'Link clicks' : seg === 'organic' ? 'Search clicks' : 'Clicks', adCtr: seg === 'paid' ? 'CTR' : 'Ad CTR',
    seCtr: seg === 'organic' ? 'CTR' : 'Search CTR', cpc: 'Cost per click', visits: 'Visits', users: 'Unique visitors', views: 'Viewed a watch',
    carts: 'Added to cart', cartRate: 'Cart rate', checkouts: 'Started checkout', orders: 'Orders', cvr: 'CVR', fromAds: 'From ads',
    fromOrganic: 'Organic', noTrail: 'No trail', team: 'Made by team', sales: 'Sales', cpo: seg === 'all' ? 'Ad spend per order' : 'Cost per order',
    roas: seg === 'all' ? 'Sales per rupee of ads' : 'ROAS', chats: 'Chats started'};
  return n[k];
}
const FMT = {spend: inr, impr: nf, clicks: nf, adCtr: pc, seCtr: pc, cpc: inr1, visits: nf, users: nf, views: nf, carts: nf, cartRate: pc,
  checkouts: nf, orders: nf, cvr: pc, fromAds: nf, fromOrganic: nf, noTrail: nf, team: nf, sales: inr, cpo: inr, roas: xr, chats: nf};
const SENSE = {cpc: -1, cpo: -1, spend: 0};      // is a rise good (1, the default), bad (-1) or neither (0)
const SHEET = {
  all: ['spend', 'impr', 'clicks', 'adCtr', 'seCtr', 'visits', 'users', 'views', 'carts', 'cartRate', 'checkouts', 'orders', 'cvr', 'fromAds', 'fromOrganic', 'noTrail', 'team', 'sales', 'cpo', 'roas'],
  paid: ['spend', 'impr', 'clicks', 'adCtr', 'cpc', 'visits', 'users', 'views', 'carts', 'cartRate', 'checkouts', 'orders', 'cvr', 'sales', 'cpo', 'roas', 'chats'],
  organic: ['impr', 'clicks', 'seCtr', 'visits', 'users', 'views', 'carts', 'cartRate', 'checkouts', 'orders', 'cvr', 'sales']};
function change(cur, prev) { return (cur == null || prev == null || !(prev > 0)) ? null : (cur - prev) / prev; }
function changeHtml(k, cur, prev, tag) {
  const c = change(cur, prev); if (c == null) return '';
  const sense = SENSE[k] == null ? 1 : SENSE[k], flat = Math.abs(c) < 0.005;
  const cls = flat || sense === 0 ? 'flat' : (c > 0) === (sense > 0) ? 'up' : 'down';
  const text = c >= 9 ? Math.round(c + 1) + 'x' : (c > 0 ? '+' : '') + Math.round(c * 100) + '%';
  return '<' + tag + ' class="' + (tag === 'span' ? 'dl ' : 'd ') + cls + '">' + text + '</' + tag + '>';
}

// ---------- tiles
const TILES = {
  all: [['spend', 'Ad spend', t => 'Meta ads'], ['impr', 'Times seen', t => 'ads ' + nf(t.adImpr) + ', Google search ' + nf(t.seImpr)],
    ['visits', 'Visits', t => pc(t.viewRate) + ' opened a watch'], ['users', 'Unique visitors', t => 'people, not visits'],
    ['carts', 'Added to cart', t => pc(t.cartRate) + ' of visits'], ['orders', 'Orders', t => 'CVR ' + pc(t.cvr) + (t.team ? ', ' + nf(t.team) + ' made by team' : '')],
    ['sales', 'Sales', t => 'average order ' + inr(t.aov)], ['cpo', 'Ad spend per order', t => 'all ad spend over all orders']],
  paid: [['spend', 'Ad spend', t => inr1(t.cpc) + ' a click'], ['impr', 'Ad impressions', t => 'CTR ' + pc(t.adCtr)],
    ['clicks', 'Link clicks', t => pc(t.clickVisit) + ' became a visit'], ['visits', 'Visits from ads', t => inr1(t.cpv) + ' a visit'],
    ['users', 'Unique visitors', t => 'people, not visits'], ['carts', 'Added to cart', t => pc(t.cartRate) + ' of visits'],
    ['orders', 'Orders from ads', t => 'CVR ' + pc(t.cvr) + ', ' + inr(t.cpo) + ' each'], ['roas', 'Return on ad spend', t => inr(t.sales) + ' sales']],
  organic: [['impr', 'Search impressions', t => 'Google search only'], ['clicks', 'Search clicks', t => 'CTR ' + pc(t.seCtr)],
    ['visits', 'Organic visits', t => pc(t.viewRate) + ' opened a watch'], ['users', 'Unique visitors', t => 'people, not visits'],
    ['carts', 'Added to cart', t => pc(t.cartRate) + ' of visits'], ['orders', 'Organic orders', t => 'CVR ' + pc(t.cvr)],
    ['sales', 'Sales', t => 'average order ' + inr(t.aov)], ['cvr', 'Visits that ordered', t => 'website orders over visits']]};
function drawTiles(t, prev, rg) {
  $('kpis').innerHTML = TILES[S.seg].map(([k, label, ctx]) => {
    const d = prev && k !== 'users' ? changeHtml(k, t[k], prev[k], 'div') : '';
    return '<div class="fn-kpi"><div class="l">' + esc(label) + '</div><div class="v">' + FMT[k](t[k]) + '</div><div class="c">' + esc(ctx(t)) + '</div>' +
      (d ? d.replace('</div>', ' <span class="flat" style="font-weight:500">on the ' + (rg.n ? rg.n + ' ' + rg.grain + 's' : 'stretch') + ' before</span></div>') : '') + '</div>';
  }).join('');
  const sp = $('split');
  if (S.seg === 'all' && S.orders === 'actual') {
    sp.hidden = false;
    sp.innerHTML = '<span>Orders by trail:</span><span><b>' + nf(t.fromAds) + '</b> from ads</span><span><b>' + nf(t.fromOrganic) + '</b> organic</span><span><b>' +
      nf(t.noTrail) + '</b> no trail</span><span><b>' + nf(t.team) + '</b> made by team</span>';
  } else sp.hidden = true;
}

// ---------- the chart: stacked panels on one time axis, one crosshair
function niceMax(m) { if (!(m > 0)) return 1; const p = Math.pow(10, Math.floor(Math.log10(m))), f = m / p; return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p; }
function scaleFor(p, h) {
  let max = 0; p.series.forEach(s => s.v.forEach(v => { if (v != null && v > max) max = v; }));
  if (p.log) {
    const top = Math.log10(1 + Math.max(max, 9) * 1.25);
    return {y: v => h - (Math.log10(1 + v) / top) * h, ticks: [0, 10, 100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8].filter(t => Math.log10(1 + t) <= top)};
  }
  const nice = niceMax(max);
  return {y: v => h - (v / nice) * h, ticks: h < 90 ? [0, nice] : [0, nice / 2, nice]};
}
function drawChart(host, cfg) {
  host._cfg = cfg;
  const W = Math.max(300, Math.floor(host.clientWidth || 300)), wide = W >= 720 && cfg.endLabels;
  const ML = 44, MR = wide ? 128 : 12, n = cfg.labels.length, pw = W - ML - MR, band = pw / Math.max(n, 1);
  const X = i => ML + band * (i + 0.5);
  const parts = [], geo = []; let y = 0;
  cfg.panes.forEach(p => {
    const h = W < 560 ? Math.round(p.h * 0.86) : p.h, top = y + 22, sc = scaleFor(p, h);
    parts.push('<text class="pt" x="0" y="' + (y + 12) + '">' + esc(p.title) + (p.note && W >= 620 ? '<tspan class="pn">  ' + esc(p.note) + '</tspan>' : '') + '</text>');
    sc.ticks.forEach(t => {
      const ty = (top + sc.y(t)).toFixed(1);
      parts.push('<line class="' + (t === 0 ? 'ax' : 'gr') + '" x1="' + ML + '" x2="' + (ML + pw) + '" y1="' + ty + '" y2="' + ty + '"/>' +
        '<text x="' + (ML - 6) + '" y="' + (+ty + 3.5) + '" text-anchor="end">' + esc(p.tick(t)) + '</text>');
    });
    const ends = [];
    p.series.forEach(s => {
      const pts = s.v.map((v, i) => v == null ? null : [X(i), top + sc.y(v)]);
      if (p.bar) {
        const bw = Math.max(2, Math.min(26, band * 0.62));
        pts.forEach(pt => {
          if (!pt) return; const x0 = pt[0] - bw / 2, base = top + h, r = Math.min(4, bw / 2, base - pt[1]);
          if (base - pt[1] < 0.5) return;
          parts.push('<path fill="var(' + s.color + ')" d="M' + x0.toFixed(1) + ',' + base + 'V' + (pt[1] + r).toFixed(1) + 'Q' + x0.toFixed(1) + ',' + pt[1].toFixed(1) + ' ' + (x0 + r).toFixed(1) + ',' + pt[1].toFixed(1) +
            'H' + (x0 + bw - r).toFixed(1) + 'Q' + (x0 + bw).toFixed(1) + ',' + pt[1].toFixed(1) + ' ' + (x0 + bw).toFixed(1) + ',' + (pt[1] + r).toFixed(1) + 'V' + base + 'Z"/>');
        });
        return;
      }
      // unbroken runs of days with a number; the newest point is drawn dashed and hollow while its month or week is still open
      let run = [];
      const flush = () => {
        if (!run.length) return;
        const openEnd = cfg.open && run[run.length - 1].i === n - 1;
        const solid = openEnd ? run.slice(0, -1) : run;
        if (solid.length > 1) parts.push('<path class="ln" stroke="var(' + s.color + ')" d="M' + solid.map(q => q.p[0].toFixed(1) + ',' + q.p[1].toFixed(1)).join('L') + '"/>');
        else if (solid.length === 1 && !(openEnd && run.length > 1)) parts.push('<circle r="2.5" fill="var(' + s.color + ')" cx="' + solid[0].p[0].toFixed(1) + '" cy="' + solid[0].p[1].toFixed(1) + '"/>');
        if (openEnd) {
          const a = run[run.length - 2], b = run[run.length - 1];
          if (a) parts.push('<path class="ln" stroke-dasharray="2 5" stroke="var(' + s.color + ')" d="M' + a.p[0].toFixed(1) + ',' + a.p[1].toFixed(1) + 'L' + b.p[0].toFixed(1) + ',' + b.p[1].toFixed(1) + '"/>');
          parts.push('<circle r="3.5" fill="var(--card)" stroke="var(' + s.color + ')" stroke-width="2" cx="' + b.p[0].toFixed(1) + '" cy="' + b.p[1].toFixed(1) + '"/>');
        }
        run = [];
      };
      pts.forEach((pt, i) => { if (pt) run.push({i: i, p: pt}); else flush(); });
      const lastPt = run.length ? run[run.length - 1].p : null; flush();
      if (wide && p.endLabels && lastPt) ends.push({y: lastPt[1], s: s});
    });
    if (ends.length) {
      ends.sort((a, b) => a.y - b.y);
      for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
      const over = Math.max(0, ends[ends.length - 1].y - (top + h)); ends.forEach(e => { e.y -= over; });
      ends.forEach(e => parts.push('<circle r="3" fill="var(' + e.s.color + ')" cx="' + (ML + pw + 9) + '" cy="' + e.y.toFixed(1) + '"/><text class="el" x="' + (ML + pw + 17) + '" y="' + (e.y + 4).toFixed(1) + '">' + esc(e.s.label) + '</text>'));
    }
    geo.push({p: p, top: top, h: h, sc: sc});
    y = top + h + 16;
  });
  const every = Math.max(1, Math.ceil(n / Math.max(1, Math.floor(pw / 56))));
  cfg.labels.forEach((l, i) => { if ((n - 1 - i) % every === 0) parts.push('<text x="' + X(i).toFixed(1) + '" y="' + (y + 2) + '" text-anchor="middle">' + esc(l) + '</text>'); });
  const H = y + 10, plotTop = geo[0].top, plotBottom = geo[geo.length - 1].top + geo[geo.length - 1].h;
  host.innerHTML = '<svg viewBox="0 0 ' + W + ' ' + H + '" width="' + W + '" height="' + H + '" tabindex="0" role="img" aria-label="' + esc(cfg.aria) + '">' + parts.join('') +
    '<line class="ch" x1="0" x2="0" y1="' + plotTop + '" y2="' + plotBottom + '" visibility="hidden"/><g class="hv"></g>' +
    '<rect x="' + ML + '" y="' + plotTop + '" width="' + pw + '" height="' + (plotBottom - plotTop) + '" fill="transparent"/></svg><div class="fn-tip" hidden></div>';
  const svg = host.querySelector('svg'), cross = svg.querySelector('.ch'), hv = svg.querySelector('.hv'), tip = host.querySelector('.fn-tip');
  let at = -1;
  function show(i) {
    if (i < 0 || i >= n) return hide();
    at = i; const x = X(i);
    cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
    let dots = '';
    while (tip.firstChild) tip.removeChild(tip.firstChild);
    const head = document.createElement('span'); head.className = 'h'; head.textContent = cfg.long[i]; tip.appendChild(head);
    geo.forEach((g, gi) => {
      if (gi) tip.appendChild(document.createElement('hr'));
      g.p.series.forEach(s => {
        const v = s.v[i];
        if (v != null && !g.p.bar) dots += '<circle r="4" fill="var(' + s.color + ')" stroke="var(--card)" stroke-width="2" cx="' + x.toFixed(1) + '" cy="' + (g.top + g.sc.y(v)).toFixed(1) + '"/>';
        const row = document.createElement('div'); row.className = 'r';
        const b = document.createElement('b'); b.textContent = g.p.fmt(v);
        const sw = document.createElement('i'); sw.style.background = 'var(' + s.color + ')';
        const name = document.createElement('span'); name.textContent = s.label;
        row.appendChild(b); row.appendChild(sw); row.appendChild(name); tip.appendChild(row);
      });
    });
    hv.innerHTML = dots; tip.hidden = false;
    const scale = svg.getBoundingClientRect().width / W, px = x * scale, tw = tip.offsetWidth;
    tip.style.left = Math.max(0, Math.min(host.clientWidth - tw, px + 14 + tw > host.clientWidth ? px - tw - 14 : px + 14)) + 'px';
    tip.style.top = Math.max(0, plotTop * scale) + 'px';
  }
  function hide() { at = -1; cross.setAttribute('visibility', 'hidden'); hv.innerHTML = ''; tip.hidden = true; }
  function fromEvent(e) { const r = svg.getBoundingClientRect(); return Math.max(0, Math.min(n - 1, Math.floor(((e.clientX - r.left) * (W / r.width) - ML) / band))); }
  svg.addEventListener('pointermove', e => show(fromEvent(e)));
  svg.addEventListener('pointerdown', e => show(fromEvent(e)));
  svg.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') hide(); });
  svg.addEventListener('blur', hide);
  svg.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft') { show(Math.max(0, (at < 0 ? n : at) - 1)); e.preventDefault(); }
    else if (e.key === 'ArrowRight') { show(Math.min(n - 1, at + 1)); e.preventDefault(); }
    else if (e.key === 'Escape') hide();
  });
}
const VOL = [['impr', '--s1'], ['clicks', '--s2'], ['visits', '--s3'], ['users', '--s4'], ['views', '--s5'], ['carts', '--s6'], ['orders', '--s7']];
const RATES = {all: ['adCtr', 'seCtr', 'cartRate', 'cvr'], paid: ['adCtr', 'cartRate', 'cvr'], organic: ['seCtr', 'cartRate', 'cvr']};
const RATE_NAME = {adCtr: 'Ad click rate (CTR)', seCtr: 'Google search click rate (CTR)', cartRate: 'Visits that added to cart', cvr: 'Visits that ordered (CVR)'};
function drawFunnelChart(bs, rows) {
  $('legend').innerHTML = VOL.map(([k, c]) => '<button type="button" class="fn-chip" data-k="' + k + '" aria-pressed="' + (S.off[k] ? 'false' : 'true') + '"><i style="background:var(' + c + ')"></i>' + esc(colName(k, S.seg)) + '</button>').join('');
  const on = VOL.filter(([k]) => !S.off[k]);
  const panes = [];
  if (on.length) panes.push({title: 'Funnel steps', note: 'stretched scale, each gridline is 10 times the one below', h: 250, log: true, endLabels: true, fmt: nf, tick: short,
    series: on.map(([k, c]) => ({label: colName(k, S.seg), color: c, v: rows.map(r => r[k])}))});
  RATES[S.seg].forEach(k => panes.push({title: RATE_NAME[k], h: 62, fmt: pc, tick: v => v === 0 ? '0' : pc(v),
    series: [{label: RATE_NAME[k], color: '--ink', v: rows.map(r => r[k])}]}));
  drawChart($('chart'), {labels: bs.map(b => b.label), long: bs.map(b => b.long), open: bs[bs.length - 1].open, endLabels: true, panes: panes,
    aria: 'Funnel steps and rates for ' + SEG_NAME[S.seg] + ' by ' + S.grain + '. The master sheet below holds the same numbers.'});
}

// ---------- master sheet
function drawSheet(bs, rows, total) {
  const cols = SHEET[S.seg].filter(k => S.orders === 'actual' || ['fromAds', 'fromOrganic', 'noTrail', 'team'].indexOf(k) < 0);
  const head = '<tr><th>' + (S.grain === 'month' ? 'Month' : S.grain === 'week' ? 'Week of' : 'Day') + '</th>' + cols.map(k => '<th>' + esc(colName(k, S.seg)) + '</th>').join('') + '</tr>';
  // a total that rests on only some of its days says so: checkout before it was tracked, Search Console's lag, the end of the Meta snapshot
  const some = (k, r, n) => (n > 1 && r[k] != null && r.part[k]) ? '<small>' + (n - r.part[k]) + ' of ' + n + ' days</small>' : '';
  const cell = (k, r, prev, b) => '<td>' + FMT[k](r[k]) + some(k, r, b.i1 - b.i0 + 1) + (S.delta && prev && !b.open ? changeHtml(k, r[k], prev[k], 'span') : '') + '</td>';
  const all = bs[bs.length - 1].i1 - bs[0].i0 + 1;
  let body = '<tr class="tot"><td>Whole stretch</td>' + cols.map(k => '<td>' + FMT[k](total[k]) + some(k, total, all) + '</td>').join('') + '</tr>';
  for (let i = bs.length - 1; i >= 0; i--) body += '<tr><td>' + esc(bs[i].long) + '</td>' + cols.map(k => cell(k, rows[i], rows[i - 1], bs[i])).join('') + '</tr>';
  $('sheet').innerHTML = '<thead>' + head + '</thead><tbody>' + body + '</tbody>';
  $('sheetSub').textContent = 'The same numbers as the chart, one row for each ' + S.grain + ', newest first. ' + SEG_NAME[S.seg] + ', ' +
    (S.orders === 'actual' ? 'actual orders.' : 'reported orders.') + ' Scroll sideways for more columns.';
  sheetRows = {cols: cols, bs: bs, rows: rows, total: total};
}
function downloadCsv() {
  if (!sheetRows) return;
  const rate = k => FMT[k] === pc, q = s => '"' + String(s).replace(/"/g, '""') + '"';
  const val = (k, r) => r[k] == null ? '' : rate(k) ? (r[k] * 100).toFixed(3) : (Math.round(r[k] * 100) / 100);
  const lines = [['Period'].concat(sheetRows.cols.map(k => colName(k, S.seg) + (rate(k) ? ' (%)' : ''))).map(q).join(',')];
  for (let i = sheetRows.bs.length - 1; i >= 0; i--) lines.push([q(sheetRows.bs[i].long)].concat(sheetRows.cols.map(k => val(k, sheetRows.rows[i]))).join(','));
  lines.push([q('Whole stretch')].concat(sheetRows.cols.map(k => val(k, sheetRows.total))).join(','));
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([lines.join('\n') + '\n'], {type: 'text/csv'}));
  a.download = 'timelabs-funnel-' + S.seg + '-' + S.grain + '-' + S.orders + '-' + D.last_day + '.csv';
  document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

// ---------- overall, ads and organic side by side
function drawFunnels(rg, i0, i1) {
  const sinceCheckout = D.days[i0] < D.checkout_from ? ' (since ' + dayLabel(D.checkout_from) + ')' : '';
  $('funSub').textContent = 'For ' + (rg.n ? 'the last ' + rg.n + ' ' + rg.grain + 's' : 'everything on the sheet') + ', ' + (S.orders === 'actual' ? 'actual orders' : 'reported orders') +
    '. Each bar is the share that made it from the step named beside it.';
  $('funnels').innerHTML = ['all', 'paid', 'organic'].map(seg => {
    const t = measure(daily(seg, S.orders), i0, i1, (D.users.range[rg.key] || {})[seg]);
    const money = seg === 'all' ? 'Ad spend ' + inr(t.spend) + '. ' + inr(t.cpo) + ' of ads for each order, chat sales included. Sales ' + inr(t.sales) + '.'
      : seg === 'paid' ? 'Spend ' + inr(t.spend) + '. ' + inr1(t.cpc) + ' a click, ' + inr1(t.cpv) + ' a visit, ' + inr(t.cpo) + ' an order. Sales ' + inr(t.sales) + ', ROAS ' + xr(t.roas) + '.'
      : 'No ad spend. Sales ' + inr(t.sales) + ', average order ' + inr(t.aov) + '.';
    const steps = [
      ['Seen', t.impr, null, seg === 'all' ? 'ads ' + nf(t.adImpr) + ', Google search ' + nf(t.seImpr) : seg === 'paid' ? 'ad impressions' : 'Google search impressions'],
      ['Clicked', t.clicks, seg === 'paid' ? t.adCtr : seg === 'organic' ? t.seCtr : null, seg === 'all' ? 'ad CTR ' + pc(t.adCtr) + ', search CTR ' + pc(t.seCtr) : 'of those who saw it'],
      ['Visits', t.visits, seg === 'paid' ? t.clickVisit : null, seg === 'paid' ? 'of link clicks' : seg === 'organic' ? 'search is one part: also Instagram, Direct and more' : 'from every source'],
      ['Unique visitors', t.users, t.users != null && t.visits ? t.users / t.visits : null, 'people behind those visits'],
      ['Viewed a watch', t.views, t.viewRate, 'of visits'],
      ['Added to cart', t.carts, t.cartOfViews, 'of visits that viewed a watch'],
      ['Started checkout' + sinceCheckout, t.checkouts, t.checkoutRate, 'of carts'],
      ['Orders', t.webOrders, t.orderOfCarts, 'of carts' + (seg === 'all' && t.team ? ', plus ' + nf(t.team) + ' made by the team' : '')]];
    return '<div class="fn-card fn-fun"><h3>' + SEG_NAME[seg] + '</h3><p class="money">' + esc(money) + '</p>' + steps.map(([name, v, rate, note]) =>
      '<div class="fn-st"><span class="n">' + esc(name) + '</span><span class="v">' + nf(v) + '</span><div class="m">' +
      (rate != null ? '<span class="t"><i style="width:' + Math.min(100, rate * 100).toFixed(1) + '%"></i></span><span><b style="color:var(--ink)">' + pc(rate) + '</b> ' + esc(note) + '</span>' : '<span>' + esc(note) + '</span>') +
      '</div></div>').join('') + '</div>';
  }).join('');
}

// ---------- reported against actual
function drawReality(i0, i1) {
  const m = D.meta, o = D.orders, p = D.seg.paid, a = D.seg.all;
  const web = {n: add(add(o.paid.n, o.organic.n), o.unknown.n), v: add(add(o.paid.v, o.organic.v), o.unknown.v)};
  const rows = [
    ['Website visits from ads', 'Meta landing page views', 'Google Analytics ad visits', pair(m.lpv, p.visits, i0, i1), nf],
    ['Add to cart from ads', 'Meta', 'Google Analytics, ad visits that carted', pair(m.atc, p.carts, i0, i1), nf],
    ['Checkouts started from ads', 'Meta', 'Google Analytics, from ' + dayLabel(D.checkout_from), pair(m.checkouts, p.checkouts, i0, i1), nf],
    ['Orders from ads', 'Meta purchases', 'Shopify orders placed from an ad link', pair(m.purchases, o.paid.n, i0, i1), nf],
    ['Sales from ads', 'Meta purchase value', 'Value of those Shopify orders', pair(m.value, o.paid.v, i0, i1), inr],
    ['Return on ad spend', 'Meta value over spend', 'Shopify ad order value over spend', [ratio(m.value, m.spend, i0, i1), ratio(o.paid.v, m.spend, i0, i1)], xr],
    ['Cost per order from ads', 'Spend over Meta purchases', 'Spend over Shopify ad orders', [ratio(m.spend, m.purchases, i0, i1), ratio(m.spend, o.paid.n, i0, i1)], inr],
    ['All website orders', 'Google Analytics purchases', 'Shopify orders placed on the website', pair(a.ga_orders, web.n, i0, i1), nf],
    ['All website sales', 'Google Analytics revenue', 'Value of those Shopify orders', pair(a.ga_sales, web.v, i0, i1), inr]];
  $('reality').innerHTML = '<thead><tr><th>What</th><th>Reported</th><th class="txt">Who reports it</th><th>Actual</th><th class="txt">Where actual comes from</th><th>Reported minus actual</th></tr></thead><tbody>' +
    rows.map(([what, by, from, v, f]) => {
      const gap = v[0] != null && v[1] != null ? v[0] - v[1] : null, rel = gap != null && v[1] > 0 ? gap / v[1] : null;
      return '<tr><td>' + esc(what) + '</td><td>' + f(v[0]) + '</td><td class="txt">' + esc(by) + '</td><td>' + f(v[1]) + '</td><td class="txt">' + esc(from) + '</td><td>' +
        (gap == null ? '-' : (gap > 0 ? '+' : gap < 0 ? '-' : '') + f(Math.abs(gap)).replace('-', '') + (rel != null ? ' <small>' + (rel > 0 ? '+' : '') + Math.round(rel * 100) + '%</small>' : '')) + '</td></tr>';
    }).join('') + '</tbody>';
  // months in which Meta sent people to the site but Google Analytics saw almost none of them as ad visits
  const blind = buckets('month', D.first_day).filter(b => { const v = pair(m.lpv, p.visits, b.i0, b.i1); return v[0] > 200 && v[1] < v[0] * 0.5; });
  const notes = [
    'Meta also counts a buyer who clicked an ad up to 7 days earlier, or saw one the day before, and then came back on their own. Here an order counts as from ads only when the visit that placed it came through an ad link.',
    'Before ' + dayLabel(D.checkout_from) + ', orders placed in the Shiprocket checkout window did not reach Meta or Google Analytics, so both counted fewer orders than the store had. Since then some orders have reached Meta more than once.',
    'Single days can differ because Meta and the store do not always file an order under the same day. Weeks and months are safe to compare.'];
  if (blind.length) notes.unshift('In ' + blind.map(b => b.label).join(', ') + ' Meta counted ' + nf(blind.reduce((t, b) => t + sum(m.lpv, b.i0, b.i1), 0)) + ' landing page views but Google Analytics saw only ' +
    nf(blind.reduce((t, b) => t + sum(p.visits, b.i0, b.i1), 0)) + ' ad visits. Those ad links carried no tags, so their visits sit inside the organic numbers for those months.');
  $('realityNotes').innerHTML = notes.map(t => '<li>' + esc(t) + '</li>').join('');
}

// ---------- where the visits come from
const CHANNELS = [['paid', 'Ads'], ['search', 'Google search'], ['social', 'Instagram and social'], ['dm', 'DM bot links'], ['ai', 'AI assistants'], ['direct', 'Direct'], ['other', 'Everything else']];
function drawChannels(i0, i1) {
  const rows = CHANNELS.map(([k, name]) => { const c = D.chan[k]; return {name: name, visits: sum(c.visits, i0, i1), views: sum(c.views, i0, i1), carts: sum(c.carts, i0, i1),
    checkouts: sum(c.checkouts, i0, i1), cartRate: ratio(c.carts, c.visits, i0, i1, 50), viewRate: ratio(c.views, c.visits, i0, i1, 50)}; });
  const total = rows.reduce((t, r) => t + (r.visits || 0), 0);
  $('channels').innerHTML = '<thead><tr><th>Source</th><th>Visits</th><th>Share of visits</th><th>Viewed a watch</th><th>View rate</th><th>Added to cart</th><th>Cart rate</th><th>Started checkout</th></tr></thead><tbody>' +
    rows.map(r => '<tr><td>' + esc(r.name) + '</td><td>' + nf(r.visits) + '</td><td>' + (total ? pc((r.visits || 0) / total) + '<span class="bar"><i style="width:' + (100 * (r.visits || 0) / total).toFixed(1) + '%"></i></span>' : '-') + '</td><td>' +
      nf(r.views) + '</td><td>' + pc(r.viewRate) + '</td><td>' + nf(r.carts) + '</td><td>' + pc(r.cartRate) + '</td><td>' + nf(r.checkouts) + '</td></tr>').join('') + '</tbody>';
}

// ---------- do ads bring organic visits too
function drawHalo() {
  const m = D.meta, ch = D.chan, g = D.gsc, bs = buckets('week', D.first_day);
  const MEAS = [['Google search visits', ch.search.visits, '--s3'], ['Searches for our name, clicks', g.brand_clicks, '--s1'],
    ['Instagram and social visits (mixed)', ch.social.visits, '--s5'], ['Direct visits (mixed)', ch.direct.visits, '--s4']];
  drawChart($('haloChart'), {labels: bs.map(b => b.label), long: bs.map(b => b.long), open: bs[bs.length - 1].open,
    aria: 'Meta ad spend each week above four organic measures on the same weeks. The table below compares days with and without ads.',
    panes: [{title: 'Meta ad spend each week', h: 96, bar: true, fmt: inr, tick: v => v === 0 ? '0' : '₹' + short(v), series: [{label: 'Ad spend', color: '--s2', v: bs.map(b => sum(m.spend, b.i0, b.i1))}]}]
      .concat(MEAS.map(([name, a, c]) => ({title: name + ' each week', h: 66, fmt: nf, tick: short, series: [{label: name, color: c, v: bs.map(b => sum(a, b.i0, b.i1))}]})))});
  const months = [], wins = MEAS.map(() => 0);
  buckets('month', D.first_day).forEach(b => {
    const on = [], off = [];
    for (let i = b.i0; i <= b.i1; i++) if (m.spend[i] != null && ch.search.visits[i] != null) (m.spend[i] > 0 ? on : off).push(i);
    if (on.length < 5 || off.length < 5) return;
    const avg = (a, idx) => { let t = 0, n = 0; idx.forEach(i => { if (a[i] != null) { t += a[i]; n++; } }); return n >= 3 ? t / n : null; };
    const cells = MEAS.map(([, a], j) => { const x = avg(a, on), y = avg(a, off); if (x != null && y != null && x > y) wins[j]++; return [x, y]; });
    months.push({b: b, on: on.length, off: off.length, cells: cells});
  });
  const one = v => v == null ? '-' : v >= 20 ? Math.round(v).toLocaleString('en-IN') : v.toFixed(1);
  $('haloTable').innerHTML = '<thead><tr><th>Month</th><th>Days with ads</th><th>Days without</th>' + MEAS.map(([name]) => '<th>' + esc(name) + '<small>a day: with ads, without</small></th>').join('') + '</tr></thead><tbody>' +
    (months.length ? months.map(r => '<tr><td>' + esc(r.b.long) + '</td><td>' + r.on + '</td><td>' + r.off + '</td>' + r.cells.map(c => '<td>' + one(c[0]) + ' <small style="display:inline">with</small>, ' + one(c[1]) + ' <small style="display:inline">without</small></td>').join('') + '</tr>').join('')
      : '<tr><td colspan="7">No month on the sheet has at least five days with ads and five without.</td></tr>') + '</tbody>';
  $('haloRead').textContent = months.length ? 'In ' + wins[0] + ' of ' + months.length + ' months that had both kinds of day, Google search visits were higher on days with ads. Searches for our name were higher in ' + wins[1] +
    ' of ' + months.length + '. Instagram and social visits were higher in ' + wins[2] + ', Direct in ' + wins[3] + '.' : 'Not enough months with both kinds of day to compare yet.';
}

// ---------- campaigns
const GOAL = {OUTCOME_SALES: 'Sales', OUTCOME_TRAFFIC: 'Traffic', OUTCOME_ENGAGEMENT: 'Engagement', OUTCOME_LEADS: 'Leads', OUTCOME_AWARENESS: 'Awareness', OUTCOME_APP_PROMOTION: 'App'};
function drawCampaigns() {
  const c = D.campaigns || {}, keys = ['last_7d', 'last_30d', 'last_90d'].filter(k => c[k]);
  if (!keys.length) { $('campSeg').innerHTML = ''; $('camps').innerHTML = '<tbody><tr><td>No campaign numbers on the server yet.</td></tr></tbody>'; $('campSub').textContent = ''; return; }
  if (keys.indexOf(S.camp) < 0) S.camp = keys[0];
  $('campSeg').innerHTML = keys.map(k => '<button type="button" data-v="' + k + '" class="' + (k === S.camp ? 'active' : '') + '" aria-pressed="' + (k === S.camp) + '">' + k.replace('last_', '').replace('d', ' days') + '</button>').join('');
  const to = D.sources.meta.through;
  $('campSub').textContent = 'Every number in this table is Meta\'s own count, for the days up to ' + (to ? dayLabel(to) : 'the last snapshot') + '. Purchases here are what Meta credits to the campaign, not Shopify orders.';
  const rows = c[S.camp].slice().sort((a, b) => b.spend - a.spend);
  $('camps').innerHTML = '<thead><tr><th>Campaign</th><th>Goal</th><th>Spend</th><th>Impressions</th><th>Link clicks</th><th>CTR</th><th>Landing views</th><th>Add to cart</th><th>Checkouts</th><th>Purchases</th><th>Purchase value</th><th>ROAS</th><th>Chats</th><th>Follows</th></tr></thead><tbody>' +
    rows.map(r => '<tr><td class="txt">' + esc(r.name) + '</td><td>' + esc(GOAL[r.objective] || r.objective || '-') + '</td><td>' + inr(r.spend) + '</td><td>' + nf(r.impressions) + '</td><td>' + nf(r.link_clicks) + '</td><td>' +
      pc(r.impressions ? r.link_clicks / r.impressions : null) + '</td><td>' + nf(r.lpv) + '</td><td>' + nf(r.add_to_cart) + '</td><td>' + nf(r.checkouts) + '</td><td>' + nf(r.purchases) + '</td><td>' + inr(r.purchase_value) + '</td><td>' +
      xr(r.spend ? r.purchase_value / r.spend : null) + '</td><td>' + nf(r.chats) + '</td><td>' + nf(r.ig_follows) + '</td></tr>').join('') + '</tbody>';
}

// ---------- the page
function drawSources() {
  const s = D.sources, name = {ga: 'Google Analytics', gsc: 'Search Console', orders: 'Shopify orders', meta: 'Meta ads'};
  $('src').textContent = Object.keys(name).map(k => name[k] + (s[k] && s[k].through ? ' to ' + dayLabel(s[k].through) : ' not loaded') + (k === 'meta' && s.meta.mode === 'snapshot' ? ' (snapshot)' : '')).join('  ·  ') +
    '  ·  worked out ' + new Date(D.built_at).toLocaleString('en-IN', {day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit'});
  const out = [];
  Object.keys(name).forEach(k => { if (s[k] && !s[k].ok && k !== 'meta') out.push('<div class="fn-banner bad"><b>' + name[k] + ' did not answer the last refresh.</b>Showing the last numbers it gave' + (s[k].through ? ', up to ' + dayLabel(s[k].through) : '') + '.</div>'); });
  if (!s.meta.ok) out.push('<div class="fn-banner bad"><b>No Meta ads numbers on the server.</b>Spend, ad impressions and link clicks are blank.</div>');
  else if (s.meta.through < D.last_day) out.push('<div class="fn-banner"><b>Meta ads numbers stop at ' + dayLabel(s.meta.through) + '.</b>Labs OS has no Meta login with ads permission yet, so ad spend, impressions and clicks come from a saved snapshot. Days after it are blank, not zero, and rates leave those days out.</div>');
  $('banners').innerHTML = out.join('');
}
function setButtons() {
  const ranges = D.ranges.filter(r => r.grain === S.grain);
  $('rangeSeg').innerHTML = ranges.map(r => '<button type="button" data-v="' + r.n + '">' + rangeName(r) + '</button>').join('');
  document.querySelectorAll('#bar .seg').forEach(seg => { const k = seg.dataset.k; seg.querySelectorAll('button').forEach(b => { const on = String(S[k]) === b.dataset.v; b.classList.toggle('active', on); b.setAttribute('aria-pressed', on); }); });
}
function render() {
  if (!$('kpis')) $('out').innerHTML = SECTIONS;
  if (!D.ranges.some(r => r.grain === S.grain && r.n === S.n)) S.n = DEFAULT_N[S.grain];
  setButtons(); drawSources();
  const rg = currentRange(), x = daily(S.seg, S.orders), bs = buckets(S.grain, rg.from);
  const i0 = bs[0].i0, i1 = bs[bs.length - 1].i1, len = i1 - i0 + 1;
  const rows = bs.map(b => measure(x, b.i0, b.i1, usersFor(S.grain, b, S.seg)));
  const total = measure(x, i0, i1, (D.users.range[rg.key] || {})[S.seg]);
  const prev = i0 - len >= 0 ? measure(x, i0 - len, i0 - 1, null) : null;
  $('mode').textContent = SEG_NAME[S.seg] + ', ' + dayLabel(D.days[i0]) + ' to ' + dayLabel(D.days[i1]) + ' ' + D.days[i1].slice(0, 4) + '. ' + (S.orders === 'actual'
    ? 'Orders are real Shopify orders, minus cancelled ones.' : 'Orders are what the platforms claim: ' + (S.seg === 'paid' ? 'Meta\'s purchase count.' : 'Google Analytics purchases' + (S.seg === 'all' ? ', which miss chat sales.' : '.')));
  drawTiles(total, prev, rg); drawFunnelChart(bs, rows); $('delta').checked = S.delta; drawSheet(bs, rows, total);
  drawFunnels(rg, i0, i1); drawReality(i0, i1); drawChannels(i0, i1); drawHalo(); drawCampaigns();
  $('out').classList.remove('fn-loading');
  const h = 'seg=' + S.seg + '&grain=' + S.grain + '&n=' + S.n + '&orders=' + S.orders;
  if (location.hash.slice(1) !== h) history.replaceState(null, '', '#' + h);
}
function readHash() {
  location.hash.slice(1).split('&').forEach(kv => { const p = kv.split('=');
    if (p[0] === 'seg' && SEG_NAME[p[1]]) S.seg = p[1];
    if (p[0] === 'grain' && DEFAULT_N[p[1]] != null) S.grain = p[1];
    if (p[0] === 'n' && /^\d+$/.test(p[1])) S.n = +p[1];
    if (p[0] === 'orders' && (p[1] === 'actual' || p[1] === 'reported')) S.orders = p[1]; });
}
function fail(title, text) { $('out').innerHTML = '<div class="fn-empty"><b>' + esc(title) + '</b><br>' + esc(text) + '</div>'; }
function load() {
  if (D) $('out').classList.add('fn-loading');
  fetch(API, {credentials: 'same-origin'}).then(r => {
    if (r.status === 401 || r.status === 403) throw new Error('admin');
    if (!r.ok) throw new Error('status ' + r.status);
    return r.json();
  }).then(p => {
    if (p.empty) { fail('Working out the numbers for the first time.', 'This takes about 20 seconds. The page will fill in by itself.'); if (polls++ < 12) setTimeout(load, 8000); return; }
    const fresh = !D || D.built_at !== p.built_at; D = p;
    if (fresh) render(); else $('out').classList.remove('fn-loading');
    if (p.refreshing && polls++ < 6) setTimeout(load, 20000);
  }).catch(e => {
    $('out').classList.remove('fn-loading');
    if (e.message === 'admin') fail('This page is for admins.', 'Your account cannot open the funnel numbers.');
    else if (e.message === 'status 404') fail('Not switched on yet.', 'Labs OS needs one restart of its chat service before this page can load its numbers.');
    else if (!D) fail('The numbers did not load.', 'Reload the page to try again.');
  });
}
document.addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b || !D) return;
  const seg = b.closest('#bar .seg');
  if (seg) { const k = seg.dataset.k; S[k] = k === 'n' ? +b.dataset.v : b.dataset.v; if (k === 'grain') S.n = DEFAULT_N[S.grain]; render(); return; }
  if (b.classList.contains('fn-chip')) { S.off[b.dataset.k] = !S.off[b.dataset.k]; render(); return; }
  if (b.closest('#campSeg')) { S.camp = b.dataset.v; drawCampaigns(); return; }
  if (b.id === 'csv') downloadCsv();
});
document.addEventListener('change', e => { if (e.target.id === 'delta' && D) { S.delta = e.target.checked; render(); } });
let timer = null;
window.addEventListener('resize', () => { clearTimeout(timer); timer = setTimeout(() => { document.querySelectorAll('.fn-chart').forEach(h => { if (h._cfg) drawChart(h, h._cfg); }); }, 120); });
window.addEventListener('hashchange', () => { if (D) { readHash(); render(); } });
readHash();
load();
})();
"""


def build(out=None):
    out = out or OUT
    js = JS.replace("__SECTIONS__", __import__("json").dumps(SECTIONS).replace("</", "<\\/"))
    doc = ("<!doctype html>\n<html lang=\"en\"><head>\n"
           "<meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">\n"
           "<meta name=\"color-scheme\" content=\"light dark\"><title>Funnel · Labs OS</title>\n"
           "<style>" + HUB_STYLE + CSS + "</style></head>\n<body>"
           + BODY.replace("__HEADER__", hub_header("tools")).replace("__FOOTER__", hub_footer())
           + "<script>" + WHOAMI_JS + "</script>\n<script>" + js + "</script>\n</body></html>\n")
    tmp = out + ".tmp"
    with open(tmp, "w") as f:
        f.write(doc)
    os.replace(tmp, out)
    if out == OUT:
        os.system(f"chown www-data:www-data {OUT}")
    print("wrote", out)


if __name__ == "__main__":
    build()
