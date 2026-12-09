#!/usr/bin/env python3
"""Order form — log an order in seconds. Renders /var/www/ops/order-form.html.

Built around how orders actually arrive: staff copy a labelled block from
WhatsApp/email and paste it in — the parser splits Name/Email/Phone/Address/
Pincode into fields, the server fills city/state from the address and pulls
product attributes (case style, dial colour, movement…) out of the free text,
so the whole record structures itself from one paste.

Four tabs: New order, Orders, Customers, What's selling. hermes.db is the
source of truth; each save mirrors to the Orders and Customers sheet tabs and
pushes photos to Drive.

Notes on two things that are easy to get wrong:
  * Inputs are 16px. Below that, iOS Safari zooms the page on focus and won't
    zoom back out — that's the "page jumps when I tap a field" bug.
  * Clipboard has two halves. The paste EVENT (⌘V) needs no permission and is
    the desktop path; navigator.clipboard.read/readText needs a user gesture
    and a permission grant, and is the only path on a phone with no keyboard.
    Both are wired to the same handlers, and the buttons hide themselves when
    the API isn't available.

CSS and JS live in raw string constants, not the f-string, so regex braces
survive intact.
"""
import json
import os
import sys
import time

sys.path.insert(0, "/root/ops-dashboard")
from hub_shell import (HUB_STYLE, _appnav, hub_header, hub_footer,
                       role_preview_control, WHOAMI_JS)

OUT = "/var/www/ops/order-form.html"

# The order lifecycle lives in one place now (order_stages) so the supplier
# queue, this form, the sheet and the server can't drift apart. STATUSES stays
# importable from here for the handlers that already do `from order_form import
# STATUSES`.
from order_stages import STATUSES, STAGES, LABELS as STAGE_LABELS  # noqa: F401
# Where an order came from. CC is the Culture Circle marketplace (confirmed by
# the owner 2026-08-16 — it is not a person and not chat sales, which matters
# because 12 of 31 live orders carry it). Instagram and WhatsApp were absent
# until 2026-08-16 even though DMs are where most sales actually close, so
# channel reporting could never attribute the channel that mattered.
# agent_chat_server's /orders/meta imports this list; there is no second copy.
DEFAULT_SOURCES = ["Instagram", "WhatsApp", "CC", "TLC", "Offkicks"]

OF_CSS = r"""
  /* currentColor + underline rather than a bordered pill: the toast's own
     background/text invert with theme (dark pill in light mode, light pill
     in dark mode), so any one hardcoded border color would vanish half the
     time. This adapts for free. */
  .toast-act{margin-left:2px;border:none;background:none;color:inherit;font:inherit;
    font-weight:700;font-size:inherit;text-decoration:underline;text-underline-offset:2px;
    cursor:pointer;padding:0;}
  .toast-act:hover{opacity:.8;}
  /* 16px inputs — anything smaller makes iOS Safari zoom on focus */
  .pin{width:100%;font-size:16px;border:1px solid var(--border);border-radius:var(--r-s);
    background:var(--bg);color:var(--ink);padding:11px 13px;font-family:inherit;
    transition:border-color .13s,box-shadow .13s;-webkit-appearance:none;appearance:none;}
  .pin:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-bg);}
  textarea.pin{min-height:64px;resize:vertical;line-height:1.5;}
  /* .pin sets appearance:none, which on a <select> also strips the native
     chevron — Status rendered as a text box you had no reason to think was a
     dropdown. Same inline chevron the status pills already use; a mid grey so
     it reads in both themes. */
  select.pin{padding-right:34px;
    background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23888' stroke-width='2'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E");
    background-repeat:no-repeat;background-position:right 12px center;background-size:12px;}
  input,select,textarea,button{font-size:16px;}

  /* tabs */
  .tabs{display:flex;gap:4px;margin-bottom:16px;overflow-x:auto;-webkit-overflow-scrolling:touch;
    scrollbar-width:none;padding-bottom:2px;}
  .tabs::-webkit-scrollbar{display:none;}
  .tab{flex:none;border:1px solid var(--border);background:var(--card);color:var(--muted);
    border-radius:999px;padding:8px 15px;font-size:13.5px;font-weight:650;cursor:pointer;
    white-space:nowrap;transition:background .13s,color .13s,border-color .13s;}
  .tab.on{background:var(--ink);color:var(--bg);border-color:var(--ink);}
  .pane{display:none;}
  .pane.on{display:block;}

  .of-card{background:var(--card);border:1px solid var(--border);border-radius:var(--r);
    padding:20px;box-shadow:var(--shadow);margin-bottom:16px;}
  @media(max-width:600px){.of-card{padding:15px;}}
  .of-card.pastecard{padding:16px 18px;}
  /* match the card below it on a phone, or the two cards' content edges sit
     3px apart down the whole page */
  @media(max-width:600px){.of-card.pastecard{padding:15px;}}

  /* paste-to-fill */
  .paste-head{display:flex;align-items:center;gap:9px;margin-bottom:10px;flex-wrap:wrap;}
  .paste-head svg{width:17px;height:17px;stroke:var(--accent);fill:none;stroke-width:1.8;
    stroke-linecap:round;stroke-linejoin:round;flex:none;}
  .paste-head b{font-size:14.5px;color:var(--ink);}
  #paste{width:100%;min-height:76px;resize:vertical;font-size:16px;line-height:1.55;
    border:1.5px dashed var(--border-2);border-radius:var(--r-s);background:var(--bg);
    color:var(--ink);padding:12px 14px;font-family:inherit;transition:border-color .15s;}
  #paste:focus{outline:none;border-style:solid;border-color:var(--accent);
    box-shadow:0 0 0 3px var(--accent-bg);}
  .caught{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px;}
  .caught span{font-size:11.5px;font-weight:650;color:var(--good);background:var(--good-bg);
    border-radius:6px;padding:3px 9px;}
  .caught span.miss{color:var(--muted);background:var(--card-2);}

  /* fields */
  .of-field{margin-bottom:15px;}
  .of-field:last-child{margin-bottom:0;}
  .of-field label{display:block;font-size:11.5px;font-weight:650;color:var(--muted);
    text-transform:uppercase;letter-spacing:.04em;margin-bottom:6px;}
  .of-label{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;}
  .of-label>label{margin-bottom:0;}
  .of-field .req{color:var(--accent);}
  .of-row{display:grid;grid-template-columns:1fr 1fr;gap:13px;}
  .of-row3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:13px;}
  @media(max-width:600px){.of-row,.of-row3{grid-template-columns:1fr;gap:0;}
    .of-row>.of-field,.of-row3>.of-field{margin-bottom:15px;}}
  .price-wrap{position:relative;}
  .price-wrap span{position:absolute;left:13px;top:50%;transform:translateY(-50%);
    color:var(--muted);font-size:15px;}
  .price-wrap input{padding-left:28px;}
  .of-sep{height:1px;background:var(--border);margin:19px -20px;}
  @media(max-width:600px){.of-sep{margin:17px -15px;}}
  .of-legend{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;
    letter-spacing:.06em;margin:0 0 13px;}

  /* source chips */
  .srcs{display:flex;flex-wrap:wrap;gap:8px;}
  /* text-transform is declared here on purpose. These chips have always
     rendered uppercase, but only by accident: a dead .src rule in the shared
     ORDERS_CSS was leaking it in. That rule is gone, so the intent has to be
     stated where it belongs or the chips silently become "website". */
  .src{border:1px solid var(--border);background:var(--card);color:var(--ink);
    border-radius:999px;padding:9px 16px;font-size:14px;font-weight:600;cursor:pointer;
    text-transform:uppercase;letter-spacing:.03em;
    transition:background .12s,border-color .12s,color .12s;}
  .src.on{background:var(--accent-bg);border-color:var(--accent);color:var(--accent);}
  .src.add{color:var(--muted);border-style:dashed;}

  /* attribute chips */
  .attrs{display:flex;flex-wrap:wrap;gap:7px;margin-top:9px;min-height:4px;}
  .attr{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:600;
    background:var(--card-2);color:var(--ink);border-radius:7px;padding:5px 9px;}
  .attr i{font-style:normal;color:var(--muted);font-weight:500;}
  .attr button{border:none;background:none;color:var(--muted);cursor:pointer;font-size:14px;
    line-height:1;padding:0 0 0 2px;}
  .attr-hint{font-size:11.5px;color:var(--muted);margin-top:7px;line-height:1.5;}

  /* photos */
  .dz{border:1.5px dashed var(--border-2);border-radius:var(--r-s);padding:18px 14px;
    text-align:center;transition:border-color .15s,background .15s;cursor:pointer;}
  .dz:hover{border-color:var(--accent);}
  .dz.over{border-color:var(--accent);background:var(--accent-bg);border-style:solid;}
  .dz-t{font-size:14px;color:var(--ink);font-weight:600;}
  .dz-s{font-size:12.5px;color:var(--muted);margin-top:4px;line-height:1.55;}
  .dz-btns{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:11px;}
  .kbd{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;
    border:1px solid var(--border-2);border-radius:4px;padding:1px 5px;color:var(--ink);}
  .shots{display:flex;gap:9px;flex-wrap:wrap;margin-bottom:11px;}
  .shots:empty{display:none;}
  .shot{position:relative;width:78px;height:78px;border-radius:10px;overflow:hidden;
    border:1px solid var(--border);background:var(--card-2);}
  .shot img{width:100%;height:100%;object-fit:contain;display:block;}
  .shot.up img{opacity:.45;}
  /* Only while .up (still uploading). drawShots now builds each tile once and
     keeps it, so the spinner element is always in the DOM — without this it
     sat on top of every finished photo forever. */
  .shot .spin{position:absolute;inset:0;display:none;align-items:center;justify-content:center;
    font-size:11px;font-weight:650;color:var(--muted);}
  .shot.up .spin{display:flex;}
  .shot .rm{position:absolute;top:3px;right:3px;width:22px;height:22px;border-radius:50%;
    border:none;background:rgba(0,0,0,.62);color:#fff;font-size:13px;cursor:pointer;
    display:flex;align-items:center;justify-content:center;line-height:1;}
  .shot .primary{position:absolute;left:3px;bottom:3px;background:rgba(0,0,0,.7);color:#fff;
    border-radius:4px;padding:2px 5px;font-size:9px;font-weight:750;}
  input[type=file]{display:none;}

  .btn{font-size:13.5px;font-weight:650;border-radius:var(--r-s);padding:10px 15px;cursor:pointer;
    border:1px solid var(--border);background:var(--card);color:var(--ink);
    display:inline-flex;align-items:center;gap:7px;transition:border-color .12s,transform .1s;}
  .btn:hover{border-color:var(--border-2);}
  .btn:active{transform:scale(.97);}
  .btn svg{width:15px;height:15px;stroke:currentColor;fill:none;stroke-width:1.8;
    stroke-linecap:round;stroke-linejoin:round;}
  .btn.sm{padding:6px 11px;font-size:12.5px;}
  .btn.primary{background:var(--ink);color:var(--bg);border-color:var(--ink);width:100%;
    justify-content:center;padding:15px;font-size:16px;margin-top:2px;}
  .btn.primary[disabled]{opacity:.42;cursor:not-allowed;}
  .supplier-toggle{white-space:nowrap;}
  .china-send{white-space:nowrap;margin-top:4px;}
  a.supplier-toggle{text-decoration:none;display:inline-block;}
  .supplier-toggle.sent{background:var(--good-bg);border-color:transparent;color:var(--good);}
  .supplier-toggle[disabled]{opacity:.7;cursor:default;transform:none;}
  .savehint{text-align:center;font-size:12px;color:var(--muted);margin-top:9px;}
  .warnbox{background:var(--accent-bg);color:var(--accent);border-radius:var(--r-s);
    padding:11px 13px;font-size:13px;line-height:1.55;margin-bottom:14px;}
  .okbox{background:var(--good-bg);color:var(--good);border-radius:var(--r-s);
    padding:11px 13px;font-size:13px;line-height:1.55;margin-bottom:14px;}

  /* lists */
  .sec-head{display:flex;align-items:baseline;gap:10px;margin:0 0 12px;flex-wrap:wrap;}
  .sec-head h2{font-size:15.5px;margin:0;}
  .sec-head .sp{flex:1;}
  .sec-head a{font-size:12.5px;color:var(--accent);}
  /* Adding an order is the one thing people do from the list, so it sits in
     the list's own header. On a phone the count and the sheet link drop to a
     second line (.brk) and the heading and the button keep the first. */
  .newbtn{background:var(--ink);color:var(--bg);border:1px solid var(--ink);
    border-radius:var(--r-s);padding:8px 13px;font:inherit;font-size:13px;font-weight:650;
    white-space:nowrap;cursor:pointer;align-self:center;-webkit-appearance:none;appearance:none;}
  .sec-head .brk{flex-basis:100%;height:0;}
  @media(min-width:900px){
    .sec-head .brk{display:none;}
    .sec-head .newbtn{order:5;}
  }
  .tbl-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;}
  /* Live search over a loaded table. 16px like .pin, for the same iOS reason. */
  .tsearch{width:100%;font-size:16px;border:1px solid var(--border);border-radius:var(--r-s);
    background:var(--bg);color:var(--ink);padding:11px 13px;margin:0 0 12px;
    font-family:inherit;transition:border-color .13s,box-shadow .13s;-webkit-appearance:none;
    appearance:none;}
  .tsearch:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-bg);}
  .tsearch::-webkit-search-cancel-button{-webkit-appearance:none;appearance:none;}
  .tcount{font-size:12px;color:var(--muted);white-space:nowrap;}
  table.dt{width:100%;border-collapse:collapse;font-size:13.5px;min-width:820px;}
  table.dt th{text-align:left;font-size:11px;font-weight:650;color:var(--muted);
    text-transform:uppercase;letter-spacing:.04em;padding:0 10px 9px;white-space:nowrap;}
  table.dt td{padding:11px 10px;border-top:1px solid var(--border);vertical-align:top;}
  .o-strong{font-weight:650;color:var(--ink);}
  .o-sub{font-size:12px;color:var(--muted);line-height:1.45;}
  .o-when{color:var(--muted);font-size:12.5px;white-space:nowrap;}
  .o-num{white-space:nowrap;}
  .pill{display:inline-block;font-size:10.5px;font-weight:650;text-transform:uppercase;
    letter-spacing:.04em;padding:3px 8px;border-radius:6px;color:var(--muted);background:var(--card-2);}
  .pill.pending{color:var(--accent);background:var(--accent-bg);}
  .pill.delivered{color:var(--good);background:var(--good-bg);}
  .pill.cancelled{opacity:.6;}
  .pill.vip{color:var(--accent);background:var(--accent-bg);}
  .pill.paid{color:var(--good);background:var(--good-bg);}
  .pill.partpaid{color:var(--accent);background:var(--accent-bg);}
  /* An order nobody decided on — ours to build, or the supplier's. It reads
     as a normal pending order in a list sorted by date, which is exactly how
     one ends up 42 days old. Amber for the first week, red after. */
  .pill.unrouted{color:var(--accent);background:var(--accent-bg);margin-top:4px;}
  .pill.unrouted.late{color:var(--bad);background:var(--bad-bg);}
  /* Matched to an Instagram chat by chat_sales.py. A name match is a guess
     worth a glance, so it is dashed and carries a question mark. */
  .pill.chat{color:var(--good);background:var(--good-bg);margin-top:4px;}
  .pill.chat.guess{background:transparent;border:1px dashed var(--good);}
  .routechip{border:1px solid var(--bad);background:var(--bad-bg);color:var(--bad);
    font:inherit;font-size:12px;font-weight:650;border-radius:999px;padding:5px 11px;
    cursor:pointer;-webkit-appearance:none;appearance:none;}
  .routechip[aria-pressed="true"]{background:var(--bad);color:var(--bg);border-color:var(--bad);}
  .empty{color:var(--muted);font-size:13.5px;padding:16px 2px;}

  .rowmore{display:none;align-items:center;border:1px solid var(--border);
    background:var(--card);color:var(--muted);font:inherit;font-size:11.5px;
    font-weight:650;border-radius:6px;padding:5px 10px;cursor:pointer;
    -webkit-appearance:none;appearance:none;}
  .rowmore:active{background:var(--card-2);}
  /* the same rows as stacked cards on a phone */
  @media(max-width:720px){
    table.dt{min-width:0;display:block;}
    table.dt thead{display:none;}
    table.dt tbody,table.dt tr,table.dt td{display:block;width:100%;}
    table.dt tr{border:1px solid var(--border);border-radius:var(--r-s);padding:11px 13px;
      margin-bottom:10px;background:var(--bg);}
    table.dt td{border:none;padding:3px 0;}
    table.dt td:before{content:attr(data-l);display:block;font-size:10.5px;font-weight:650;
      color:var(--muted);text-transform:uppercase;letter-spacing:.04em;margin-bottom:1px;}
    table.dt td:empty{display:none;}
    .rowmore{display:inline-flex;}

    /* The reference photo reads as an image, not as a field: put it where the
       eye already looks on a card instead of giving it a labelled block of its
       own, which cost ~110px of every order. */
    table.dt tr{position:relative;padding-right:74px;}
    table.dt td[data-l="Photos"]{position:absolute;top:11px;right:13px;width:52px;padding:0;}
    table.dt td[data-l="Photos"]:before{display:none;}
  }

  /* ---- Orders table ----
     Fourteen columns made this table 1,950px wide inside a 940px card, so the
     customer, the date, the Shopify number and every row action sat off
     screen, and the product name was squeezed into 80px and ran to eleven
     lines. Seven columns now fit the card with no sideways scroll. Email and
     the full address fold behind More; nothing is dropped. Scoped to .ot so
     the Customers table keeps its own layout. */
  .wrap:has(#pane-orders.on){max-width:1280px;}
  .o-id .o-no{font-size:14px;font-weight:700;color:var(--ink);}
  .o-id .o-shop,.o-id .o-date{font-size:11.5px;color:var(--muted);line-height:1.5;white-space:nowrap;}
  .o-id .pill{margin-top:4px;}
  .o-prod{color:var(--ink);line-height:1.42;display:-webkit-box;-webkit-box-orient:vertical;
    -webkit-line-clamp:3;overflow:hidden;}
  /* What the customer picked at checkout (size, bracelet, logo) is the build
     brief, so it reads as content, not as a grey footnote. */
  .o-opts{font-size:12px;font-weight:650;color:var(--ink);margin-top:3px;line-height:1.4;}
  .o-notes{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;
    margin-top:2px;}
  tr.open .o-prod,tr.open .o-notes{display:block;}
  .pill.qty{color:var(--accent);background:var(--accent-bg);margin-top:4px;}
  /* A few hand-logged orders carry a whole sentence in the name field. */
  .ot .o-strong{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;}
  .ot tr.open .o-strong{display:block;}
  .o-more{display:none;margin-top:4px;}
  tr.open .o-more{display:block;}
  /* The order a card on Home sent you to. */
  .ot tr.o-focus{outline:2px solid var(--accent);outline-offset:-2px;}
  .ot tr.o-focus .rowmore,.ot tr.o-focus .rowedit:not([disabled]),.ot tr.o-focus .rowdel:not([disabled]){opacity:1;}
  .o-step{margin-bottom:6px;}
  .o-step:last-child{margin-bottom:0;}
  .o-step .btn.sm{padding:5px 10px;font-size:12px;}
  .ot .paycell,.ot .parcelcell{min-width:0;border-color:transparent;background:none;}
  .ot .paycell:hover,.ot .parcelcell:hover{border-color:var(--border-2);background:var(--card-2);}
  .ptotal{display:block;font-size:14px;font-weight:700;color:var(--ink);}
  .ptotal.none{font-size:12.5px;font-weight:500;color:var(--muted);}
  .pstate{display:block;margin-top:3px;font-size:11.5px;font-weight:650;color:var(--muted);
    line-height:1.35;}
  .pstate.good{color:var(--good);}
  .pstate.warn{color:var(--accent);}
  .paystatic .pill{margin-top:4px;}
  .ot .parcel-codes.hint{display:inline;margin:0 0 0 6px;}
  @media(min-width:900px){
    table.dt.ot{min-width:0;table-layout:fixed;}
    table.dt.ot th,table.dt.ot td{padding-left:8px;padding-right:8px;}
    table.dt.ot td{overflow-wrap:anywhere;}
    .ot col.c-photo{width:66px;}
    .ot col.c-order{width:120px;}
    .ot col.c-cust{width:142px;}
    .ot col.c-pay{width:142px;}
    .ot col.c-prog{width:182px;}
    .ot col.c-act{width:70px;}
    .o-id .o-no,.o-id .o-shop,.o-id .o-date{display:block;}
    .ot .paycell,.ot .parcelcell{width:calc(100% + 14px);margin:-5px -7px;padding:5px 7px;}
    .ot .o-ship{margin-top:8px;}
    .ot .rowacts{flex-direction:column;align-items:flex-start;gap:1px;}
    .ot .rowacts button{height:22px;padding:0 5px;}
    .ot .rowacts .rowdel{width:22px;padding:0;}
    .ot .rowmore{display:inline-flex;border-color:transparent;background:none;padding:0 7px;
      font-size:12px;opacity:.45;transition:opacity .12s,color .12s,border-color .12s;}
    .ot .rowacts .rowmore{padding:0 5px;}
    .ot tr:hover .rowmore{opacity:1;}
    .ot .rowmore:hover{color:var(--accent);border-color:var(--accent);}
  }
  /* Below 900px the columns no longer fit, so each order becomes a card:
     two across on a tablet, one on a phone. */
  @media(max-width:899px){
    table.dt.ot{min-width:0;display:block;}
    table.dt.ot colgroup,table.dt.ot thead{display:none;}
    table.dt.ot tbody,table.dt.ot tr,table.dt.ot td{display:block;width:100%;}
    table.dt.ot tr{border:1px solid var(--border);border-radius:var(--r-s);
      padding:11px 74px 11px 13px;margin-bottom:10px;background:var(--bg);position:relative;}
    table.dt.ot td{border:none;padding:3px 0;}
    table.dt.ot td:before{content:attr(data-l);display:block;font-size:10.5px;font-weight:650;
      color:var(--muted);text-transform:uppercase;letter-spacing:.04em;margin-bottom:1px;}
    table.dt.ot td:empty{display:none;}
    table.dt.ot td[data-l="Photos"]{position:absolute;top:11px;right:13px;width:52px;padding:0;}
    table.dt.ot td[data-l="Photos"]:before,
    table.dt.ot td[data-l="Order"]:before,
    table.dt.ot td[data-l="Progress"]:before{display:none;}
    .o-id .o-no{font-size:15px;}
    .o-id .o-shop{margin-left:7px;}
    .o-id .o-date{display:block;}
    .ot .o-step:before{content:attr(data-k);display:inline-block;width:72px;font-size:10.5px;
      font-weight:650;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;}
    .ot .o-step .parcelcell{display:inline-block;width:auto;vertical-align:top;}
    .ot tr:not(.open) .o-ship{display:none;}
    .ot .paycell{padding:1px 0 3px;}
    .rowmore{display:inline-flex;}
    .ot .rowedit,.ot .rowdel{opacity:1;}
  }
  @media(min-width:760px) and (max-width:899px){
    table.dt.ot tbody{display:grid;grid-template-columns:1fr 1fr;gap:10px;align-items:start;}
    table.dt.ot tr{margin-bottom:0;}
  }

  /* what's selling */
  .kpis{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:16px;}
  @media(max-width:520px){.kpis{grid-template-columns:1fr;}}
  .kpi{background:var(--card);border:1px solid var(--border);border-radius:var(--r);padding:15px 16px;}
  .kpi b{display:block;font-size:23px;font-weight:700;color:var(--ink);letter-spacing:-.02em;}
  .kpi span{font-size:11.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;font-weight:650;}
  .bars{margin-bottom:18px;}
  .bars:last-child{margin-bottom:0;}
  .bars h3{font-size:12.5px;font-weight:650;color:var(--muted);text-transform:uppercase;
    letter-spacing:.05em;margin:0 0 10px;}
  .bar{display:grid;grid-template-columns:130px 1fr 44px;gap:10px;align-items:center;margin-bottom:7px;}
  @media(max-width:520px){.bar{grid-template-columns:96px 1fr 36px;gap:8px;}}
  .bar .nm{font-size:13px;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  .bar .tr{background:var(--card-2);border-radius:5px;height:9px;overflow:hidden;}
  .bar .fl{height:100%;background:var(--accent);border-radius:5px;}
  .bar .vl{font-size:12.5px;color:var(--muted);text-align:right;}

  /* Product combobox — a suggestion overlay, never a locked-in enum.
     .combo-wrap has to hug the input and nothing else: when it was the whole
     .of-field, the list's top:100% measured past the attribute chips and the
     hint paragraph, so suggestions opened ~50px below the field they belonged
     to, floating under the help text. */
  .combo-wrap{position:relative;}
  .combo-list{position:absolute;top:calc(100% + 4px);left:0;right:0;z-index:30;
    background:var(--card);border:1px solid var(--border-2);border-radius:var(--r-s);
    box-shadow:var(--shadow-lg);max-height:230px;overflow-y:auto;padding:5px;}
  .combo-opt{padding:9px 11px;font-size:14px;color:var(--ink);border-radius:6px;
    cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
  .combo-opt.hi{background:var(--accent-bg);color:var(--accent);}

  /* editable status pill */
  select.pill-select{border:none;cursor:pointer;font:inherit;font-size:10.5px;font-weight:650;
    text-transform:uppercase;letter-spacing:.04em;padding:3px 20px 3px 8px;border-radius:6px;
    color:var(--muted);background-color:var(--card-2);-webkit-appearance:none;appearance:none;
    background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23888' stroke-width='2.5'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E");
    background-repeat:no-repeat;background-position:right 5px center;background-size:10px;}
  select.pill-select.pending{color:var(--accent);background-color:var(--accent-bg);}
  select.pill-select.delivered{color:var(--good);background-color:var(--good-bg);}
  select.pill-select.cancelled{opacity:.6;}
  select.pill-select[disabled]{opacity:.5;cursor:wait;}

  /* photo thumbnails — real images now that photos live on our own disk */
  a.thumb{position:relative;display:block;width:52px;height:52px;border-radius:7px;
    overflow:hidden;border:1px solid var(--border);background:var(--card-2);}
  a.thumb img{width:100%;height:100%;object-fit:contain;display:block;}
  /* Builds made without a buyer. The convention already existed by hand, with
     the customer typed as "Self"; this makes it a real field so stock stops
     being counted as sales. */
  .of-label .stocktog{display:inline-flex;}
  .stocktog{font-weight:400;color:var(--muted);font-size:11.5px;
    display:inline-flex;align-items:center;gap:5px;cursor:pointer;}
  .stocktog input{width:14px;height:14px;accent-color:var(--accent);cursor:pointer;}
  .pill.stock{color:var(--accent);background:var(--accent-bg);}
  a.thumb .tn{position:absolute;right:2px;bottom:2px;background:rgba(0,0,0,.68);color:#fff;
    font-size:9.5px;font-weight:700;border-radius:4px;padding:0 4px;}

  /* row actions — quiet until you're on the row, never a primary action */
  .rowacts{display:flex;align-items:center;gap:3px;white-space:nowrap;}
  .rowedit,.rowdel{border:1px solid transparent;background:none;color:var(--muted);border-radius:6px;
    height:28px;line-height:1;cursor:pointer;opacity:.45;
    transition:opacity .12s,color .12s,border-color .12s;}
  .rowedit{padding:0 7px;font-size:12px;font-weight:650;}
  .rowdel{
    width:28px;height:28px;font-size:17px;line-height:1;cursor:pointer;opacity:.45;
    transition:opacity .12s,color .12s,border-color .12s;}
  tr:hover .rowedit,tr:hover .rowdel{opacity:1;}
  .rowedit:hover{color:var(--accent);border-color:var(--accent);}
  .rowdel:hover{color:var(--bad);border-color:var(--bad);}
  .rowedit[disabled],.rowdel[disabled]{opacity:.3;cursor:not-allowed;color:var(--muted);
    border-color:transparent;}
  @media(max-width:720px){ .rowedit,.rowdel{opacity:1;} }

  /* Customer receipts are a separate money flow from Shopify checkout and
     supplier bills.  Keep the summary compact in the table, but make the
     whole cell an obvious admin action rather than a passive status pill. */
  .paycell{display:block;min-width:142px;text-align:left;border:1px solid var(--border);
    background:var(--card);color:var(--ink);border-radius:8px;padding:7px 9px;cursor:pointer;
    font:inherit;line-height:1.25;transition:border-color .13s,background .13s;}
  .paycell:hover{border-color:var(--accent);background:var(--accent-bg);}
  .paycell .pamt{display:block;font-size:12.5px;font-weight:750;color:var(--ink);}
  .paycell .pmeta{display:block;font-size:10.5px;color:var(--muted);margin-top:3px;}
  .paycell .pdue{color:var(--accent);font-weight:700;}
  .paycell .pover{color:var(--bad);font-weight:700;}
  .paycell.unassigned{border-style:dashed;}
  .pay-status{display:inline-block;margin-top:4px;font-size:10px;font-weight:750;
    color:var(--muted);background:var(--card-2);border-radius:999px;padding:2px 6px;}
  .pay-status.paid{color:var(--good);background:var(--good-bg);}
  .pay-status.partpaid{color:var(--accent);background:var(--accent-bg);}

  /* order editor */
  .omodal{position:fixed;inset:0;z-index:120;display:flex;align-items:center;
    justify-content:center;padding:18px;}
  .omodal[hidden]{display:none;}
  .omask{position:absolute;inset:0;background:rgba(0,0,0,.48);backdrop-filter:blur(2px);}
  .odialog{position:relative;width:min(760px,100%);max-height:calc(100vh - 36px);overflow:auto;
    background:var(--card);border:1px solid var(--border);border-radius:var(--r);
    box-shadow:var(--shadow-lg);padding:20px;}
  .oedit-head{display:flex;align-items:flex-start;gap:12px;margin-bottom:18px;}
  .oedit-head h2{font-size:18px;margin:0;color:var(--ink);}
  .oedit-head p{font-size:12.5px;color:var(--muted);margin:4px 0 0;}
  .oedit-head .sp{flex:1;}
  .oedit-close{border:none;background:none;color:var(--muted);font-size:24px;line-height:1;
    cursor:pointer;padding:0 2px;}
  .oedit-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:18px;
    padding-top:16px;border-top:1px solid var(--border);}
  .oedit-actions .btn.primary{width:auto;margin:0;padding:10px 16px;font-size:13.5px;}
  .checkline{display:flex;align-items:center;gap:8px;font-size:13.5px;color:var(--ink);
    cursor:pointer;margin-top:3px;}
  .checkline input{width:16px;height:16px;accent-color:var(--accent);}
  .pay-dialog{width:min(560px,100%);}
  .pay-sale-total{padding:13px 14px;border:1px solid var(--border);background:var(--card-2);
    border-radius:var(--r-s);margin-bottom:12px;}
  .pay-sale-total .of-field{margin:0;}
  .pay-total-help{display:flex;align-items:center;justify-content:space-between;gap:10px;
    margin-top:7px;color:var(--muted);font-size:11.5px;line-height:1.4;}
  .pay-total-reset{border:none;background:none;color:var(--accent);font:inherit;font-weight:700;
    white-space:nowrap;padding:2px 0;cursor:pointer;}
  .pay-stage{border:1px solid var(--border);border-radius:var(--r-s);padding:13px;
    margin-top:10px;background:var(--card);}
  .pay-stage-head{font-size:13px;font-weight:750;color:var(--ink);margin-bottom:9px;}
  .pay-stage .of-row{margin-bottom:0;align-items:flex-end;}
  .pay-stage .of-field{margin-bottom:0;}
  .pay-fill{border:none;background:none;color:var(--accent);font:inherit;font-size:12px;
    font-weight:700;cursor:pointer;padding:6px 0 0;}
  .pay-totals{margin-top:14px;padding:12px 14px;border-radius:var(--r-s);
    background:var(--accent-bg);display:grid;gap:7px;}
  .pay-totals div{display:flex;justify-content:space-between;gap:14px;font-size:12.5px;
    color:var(--muted);}
  .pay-totals b{color:var(--ink);font-variant-numeric:tabular-nums;}
  .pay-totals .due b{color:var(--accent);font-size:15px;}
  .pay-totals .over b{color:var(--bad);}
  .pay-shopify{font-size:11.5px;color:var(--muted);line-height:1.45;margin:10px 2px 0;}

  /* Outbound fulfilment is deliberately separate from the build supplier.
     A watch can be finished while its customer parcel is still a draft, and
     one order may have several manually-created parcels. */
  .parcelcell{display:block;min-width:150px;width:100%;text-align:left;border:1px solid var(--border);
    background:var(--card);color:var(--ink);border-radius:8px;padding:7px 9px;cursor:pointer;
    font:inherit;line-height:1.3;transition:border-color .13s,background .13s;}
  .parcelcell:hover{border-color:var(--accent);background:var(--accent-bg);}
  .parcelcell.loading{color:var(--muted);}
  .parcel-badge{display:inline-block;font-size:10px;font-weight:750;text-transform:uppercase;
    letter-spacing:.04em;border-radius:999px;padding:3px 7px;background:var(--card-2);color:var(--muted);}
  .parcel-badge.live{background:var(--good-bg);color:var(--good);}
  .parcel-badge.multi{background:var(--accent-bg);color:var(--accent);}
  .parcel-codes{display:block;margin-top:4px;font-size:10.5px;color:var(--muted);
    max-width:190px;white-space:normal;overflow-wrap:anywhere;}
  .parcel-statuses{display:block;margin-top:2px;font-size:10.5px;color:var(--muted);}
  .ship-dialog{width:min(980px,100%);}
  .ship-intro{display:flex;align-items:flex-start;gap:12px;padding:13px 14px;
    border:1px solid var(--border);border-radius:var(--r-s);background:var(--card-2);
    margin-bottom:16px;}
  .ship-intro .sp{flex:1;}
  .ship-intro b{display:block;font-size:14px;color:var(--ink);}
  .ship-intro p{font-size:12px;color:var(--muted);line-height:1.5;margin:4px 0 0;}
  .ship-state{display:inline-block;font-size:10.5px;font-weight:750;text-transform:uppercase;
    letter-spacing:.04em;border-radius:999px;padding:4px 8px;background:var(--card);color:var(--muted);
    white-space:nowrap;}
  .ship-state.ready{background:var(--good-bg);color:var(--good);}
  .ship-state.draft{background:var(--accent-bg);color:var(--accent);}
  .ship-section{margin-top:18px;}
  .ship-section-head{display:flex;align-items:center;gap:9px;margin-bottom:10px;flex-wrap:wrap;}
  .ship-section-head h3{font-size:14.5px;color:var(--ink);margin:0;}
  .ship-section-head .sp{flex:1;}
  .ship-section-head .o-sub{margin:0;}
  .ship-untracked{border:1px dashed var(--border-2);border-radius:var(--r-s);padding:11px 13px;
    color:var(--muted);font-size:12.5px;line-height:1.5;margin-bottom:14px;}
  .ship-untracked b{color:var(--ink);}
  .ship-metrics{display:grid;grid-template-columns:repeat(5,minmax(120px,1fr));gap:8px;}
  .ship-metric{border:1px solid var(--border);border-radius:var(--r-s);padding:10px 11px;
    min-width:0;background:var(--card);}
  .ship-metric span{display:block;color:var(--muted);font-size:10.5px;line-height:1.35;
    text-transform:uppercase;letter-spacing:.035em;}
  .ship-metric b{display:block;color:var(--ink);font-size:15px;margin-top:4px;
    font-variant-numeric:tabular-nums;overflow-wrap:anywhere;}
  .ship-metric.profit b{color:var(--good);}
  .ship-metric.profit.loss b{color:var(--bad);}
  .ship-metric.due b{color:var(--accent);}
  .ship-summary-note{grid-column:1/-1;border:1px dashed var(--border-2);border-radius:var(--r-s);
    padding:9px 11px;color:var(--muted);font-size:11.5px;line-height:1.45;background:var(--card-2);}
  .ship-summary-note.bad{border-color:var(--bad);color:var(--bad);}
  .ship-sync{font-size:11.5px;color:var(--muted);line-height:1.45;margin-top:5px;}
  .ship-sync a{color:var(--accent);font-weight:650;}
  .ship-sync.bad{color:var(--bad);}
  .parcel-card,.cost-card,.create-parcel{border:1px solid var(--border);border-radius:var(--r-s);
    background:var(--card);padding:14px;margin-bottom:10px;}
  .parcel-card.exception{border-color:var(--bad);}
  .parcel-head{display:flex;align-items:flex-start;gap:9px;margin-bottom:12px;flex-wrap:wrap;}
  .parcel-head b{font-size:14px;color:var(--ink);}
  .parcel-head .sp{flex:1;}
  .linked-orders{font-size:11.5px;color:var(--muted);line-height:1.45;margin-top:3px;}
  .linked-orders strong{color:var(--ink);}
  .parcel-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:11px;}
  .parcel-grid .of-field{margin:0;}
  .parcel-grid .span2{grid-column:span 2;}
  .parcel-grid .span3{grid-column:1/-1;}
  .parcel-costs{border-top:1px solid var(--border);margin-top:13px;padding-top:13px;}
  .paidline{display:flex;align-items:center;gap:8px;margin-top:7px;flex-wrap:wrap;}
  .paidline label{display:flex;align-items:center;gap:5px;font-size:11.5px;color:var(--muted);
    cursor:pointer;text-transform:none;letter-spacing:0;margin:0;}
  .paidline input[type=checkbox]{width:16px;height:16px;accent-color:var(--accent);}
  .paidline .pin{width:120px;padding:7px 9px;}
  .paid-at{font-size:10.5px;color:var(--muted);}
  .parcel-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:13px;flex-wrap:wrap;}
  .label-line{display:flex;align-items:center;gap:8px;flex-wrap:wrap;}
  .label-line a{font-size:12.5px;color:var(--accent);font-weight:650;}
  .label-name{font-size:11.5px;color:var(--muted);overflow-wrap:anywhere;}
  .cost-card{display:grid;grid-template-columns:1.1fr 1.6fr 1fr 1fr auto;gap:9px;align-items:end;}
  .cost-card .of-field{margin:0;}
  .cost-card .btn{margin-bottom:1px;}
  .create-parcel[hidden]{display:none;}
  .shipping-link{display:flex;align-items:center;gap:12px;padding:12px 13px;
    border:1px solid var(--border);border-radius:var(--r-s);background:var(--card-2);}
  .shipping-link div{flex:1;min-width:0;}
  .shipping-link b{display:block;font-size:13.5px;color:var(--ink);}
  .shipping-link span{display:block;font-size:11.5px;color:var(--muted);margin-top:3px;line-height:1.4;}
  .ship-error{padding:16px;border:1px solid var(--bad);background:var(--bad-bg);color:var(--bad);
    border-radius:var(--r-s);font-size:13px;line-height:1.5;}
  @media(max-width:600px){
    .omodal{padding:0;align-items:flex-end;}
    .odialog{width:100%;max-height:94vh;border-radius:18px 18px 0 0;padding:17px 15px;}
    .ship-intro{display:block;}
    .ship-intro .ship-state{margin-top:9px;}
    .ship-metrics{grid-template-columns:1fr 1fr;}
    .parcel-grid{grid-template-columns:1fr;gap:10px;}
    .parcel-grid .span2,.parcel-grid .span3{grid-column:auto;}
    .cost-card{grid-template-columns:1fr;}
    .shipping-link{align-items:flex-start;flex-direction:column;}
  }

  /* bulk add rows */
  .brow{display:flex;gap:11px;align-items:flex-start;padding:11px;border:1px solid var(--border);
    border-radius:var(--r-s);background:var(--card);margin-bottom:9px;}
  .bthumb{width:64px;height:64px;border-radius:8px;flex:none;overflow:hidden;background:var(--card-2);
    border:1px solid var(--border);position:relative;}
  .bthumb img{width:100%;height:100%;object-fit:contain;display:block;}
  .bthumb .up{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
    font-size:10.5px;font-weight:650;color:var(--muted);background:rgba(0,0,0,.35);}
  .bmid{flex:1;min-width:0;display:flex;flex-direction:column;gap:7px;}
  .bmid input{width:100%;font-size:16px;border:1px solid var(--border);border-radius:var(--r-s);
    background:var(--bg);color:var(--ink);padding:8px 10px;-webkit-appearance:none;appearance:none;}
  .bmid input:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-bg);}
  .bref{max-width:150px;}
  .brm{border:1px solid var(--border);background:none;color:var(--muted);border-radius:6px;
    width:30px;height:30px;font-size:17px;line-height:1;cursor:pointer;flex:none;}
  .brm:hover{border-color:var(--bad);color:var(--bad);}
  .bretry{border:1px solid var(--bad);background:var(--bad-bg);color:var(--bad);
    border-radius:6px;min-height:30px;padding:0 8px;font:inherit;font-size:11px;
    font-weight:700;cursor:pointer;flex:none;}
  .bresult{background:var(--good-bg);color:var(--good);border-radius:var(--r-s);padding:12px 14px;
    font-size:13.5px;line-height:1.55;margin-top:14px;}
  .bresult a{color:var(--accent);font-weight:650;}
  .bresult.warn{background:var(--accent-bg);color:var(--accent);}

  /* what's selling — sortable table */
  .sellhead{display:flex;align-items:baseline;gap:8px;margin:22px 0 10px;}
  .sellhead h3{font-size:12.5px;font-weight:650;color:var(--muted);text-transform:uppercase;
    letter-spacing:.05em;margin:0;}
  table.dt th.sortable{cursor:pointer;user-select:none;}
  table.dt th.sortable:hover{color:var(--ink);}
  table.dt th.sortable .arr{opacity:.4;margin-left:3px;}
  table.dt th.sortable.on .arr{opacity:1;color:var(--accent);}
  .pname{cursor:text;border-bottom:1px dashed var(--border-2);}
  .pname:hover{border-color:var(--accent);}
  .pname input{font:inherit;font-size:13.5px;font-weight:650;color:var(--ink);border:1px solid var(--accent);
    border-radius:5px;padding:3px 6px;width:100%;background:var(--bg);}
  .intake .wrap{max-width:820px;}
"""

OF_JS = r"""
'use strict';
var API='/ops/agent/api';
function $(id){return document.getElementById(id);}
function esc(s){var d=document.createElement('div');d.textContent=s==null?'':s;return d.innerHTML;}
var toastT;
function toast(m,action){
  var t=$('toast');
  if(action){
    t.innerHTML=esc(m)+' <button type="button" class="toast-act">'+esc(action.label)+'</button>';
    t.querySelector('.toast-act').onclick=function(){t.classList.remove('show');action.onClick();};
  }else{
    t.textContent=m;
  }
  t.classList.add('show');
  clearTimeout(toastT);toastT=setTimeout(function(){t.classList.remove('show');},action?7000:3400);
}
async function api(path,opts){
  var res=await fetch(API+path,opts);
  if(res.status===403){
    if(location.pathname.indexOf('/intake/')===0)throw new Error('not available for this account');
    location.href='/oauth2/start?rd=/ops/order-form.html';throw new Error('auth');
  }
  var d=await res.json().catch(function(){return {};});
  if(!res.ok){
    var err=new Error(d.error||'failed');
    err.data=d;   // callers that need more than the message (e.g. a
                  // machine-readable "resettable" flag) read it off here
                  // instead of parsing the English error text.
    throw err;
  }
  return d;
}
function jpost(path,body){return api(path,{method:'POST',
  headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});}

/* ---------------- tabs ---------------- */
var loaded={};
document.querySelectorAll('.tab').forEach(function(t){
  t.onclick=function(){
    document.querySelectorAll('.tab').forEach(function(x){x.classList.remove('on');});
    document.querySelectorAll('.pane').forEach(function(x){x.classList.remove('on');});
    t.classList.add('on');
    var pane=$('pane-'+t.dataset.p);
    pane.classList.add('on');
    if(!loaded[t.dataset.p]){loaded[t.dataset.p]=1;
      if(t.dataset.p==='orders')loadOrders();
      if(t.dataset.p==='customers')loadCustomers();
      if(t.dataset.p==='selling')loadSelling();
      if(t.dataset.p==='bulk')drawBulkSources();
    }
  };
});

/* Search boxes filter what's already loaded, so results land on the keystroke.
   The short debounce is only there to keep the redraw smooth as the book grows;
   Esc clears, the way it does in every other list on this box. */
var _rc=$('oroute');
if(_rc)_rc.onclick=function(){routeOnly=!routeOnly;drawOrders();};
/* Home's "Orders awaiting review" card links here. Landing on a blank New
   order form was the old behaviour and it was useless — arrive on the Orders
   tab with the filter already applied. routeOnly itself is seeded from the
   hash where it is declared, NOT here: this runs above that `var`, so an
   assignment here is overwritten when the declaration's initialiser finally
   executes. Opening the tab is all that belongs at this point in the file. */
if((location.hash||'').toLowerCase()==='#route'){
  var _rt=document.querySelector('.tab[data-p="orders"]');
  if(_rt)_rt.click();
}
[['osearch',function(v){orderQuery=v;drawOrders();}],
 ['csearch',function(v){custQuery=v;drawCustomers();}]].forEach(function(pair){
  var el=$(pair[0]);if(!el)return;
  var t;
  el.addEventListener('input',function(){
    var v=this.value.trim().toLowerCase();
    clearTimeout(t);t=setTimeout(function(){pair[1](v);},140);
  });
  el.addEventListener('keydown',function(e){
    if(e.key==='Escape'&&this.value){e.stopPropagation();this.value='';clearTimeout(t);pair[1]('');}
  });
});

/* ---------------- paste-to-fill ----------------
   Orders arrive as a labelled block. Match a label per line; any line that
   isn't a new label continues the one before it, which is what makes
   multi-line addresses come through whole. */
var FIELD_MAP=[
  ['f-cust',    /^(name|customer|customer\s*name|full\s*name)$/i,                                    'Name'],
  ['f-email',   /^(e-?mail|e-?mail\s*id|mail)$/i,                                                    'Email'],
  ['f-phone',   /^(phone|phone\s*no\.?|phone\s*number|mobile|mobile\s*no\.?|contact|contact\s*no\.?|ph|ph\s*no\.?|whatsapp)$/i, 'Phone'],
  ['f-address', /^(address|addr|shipping\s*address|delivery\s*address|full\s*address)$/i,            'Address'],
  ['f-pincode', /^(pin|pin\s*code|pincode|postal\s*code|zip|zip\s*code)$/i,                          'Pincode'],
  ['f-city',    /^(city|town)$/i,                                                                    'City'],
  ['f-state',   /^(state|province)$/i,                                                               'State'],
  ['f-product', /^(product|item|order|reference|ref|model)$/i,                                       'Product'],
  ['f-qty',     /^(qty|quantity|nos?|pcs)$/i,                                                        'Qty'],
  ['f-price',   /^(price|amount|total|value|cost)$/i,                                                'Price'],
  ['f-notes',   /^(notes?|remarks?|comments?|message)$/i,                                            'Notes']
];

function parseBlock(text){
  var out={}, cur=null;
  text.replace(/\r/g,'').split('\n').forEach(function(raw){
    var line=raw.trim();
    if(!line)return;
    var m=line.match(/^([A-Za-z][A-Za-z .\/_-]{0,28}?)\s*[:–-]\s*(.*)$/);
    var key=null;
    if(m){
      for(var i=0;i<FIELD_MAP.length;i++){
        if(FIELD_MAP[i][1].test(m[1].trim())){key=FIELD_MAP[i][0];break;}
      }
    }
    if(key){cur=key;out[key]=(m[2]||'').trim();}
    else if(cur){out[cur]=(out[cur]?out[cur]+', ':'')+line;}
  });
  /* Loose fallbacks so an unlabelled or differently-labelled block still lands. */
  if(!out['f-email']){var e=text.match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/);if(e)out['f-email']=e[0];}
  if(!out['f-phone']){var p=text.match(/(?:\+?91[\s-]*)?[6-9]\d{9}/);if(p)out['f-phone']=p[0];}
  if(!out['f-pincode']){var z=text.match(/\b[1-9]\d{5}\b/);if(z)out['f-pincode']=z[0];}
  if(out['f-address']&&out['f-pincode']){
    out['f-address']=out['f-address'].replace(new RegExp('[,\\s]*'+out['f-pincode']+'\\b'),'').trim();
  }
  if(out['f-qty'])out['f-qty']=(out['f-qty'].match(/\d+/)||['1'])[0];
  if(out['f-price']){
    var pv=out['f-price']
      .replace(/(?:INR|Rs\.?|₹)/ig,'')
      .replace(/,\s*/g,'')
      .replace(/\s+/g,'')
      .replace(/\/-$/,'');
    out['f-price']=/^\d+(?:\.\d{1,2})?$/.test(pv)?pv:'';
  }
  return out;
}

var pasteFilled={};
function clearPasteFields(){
  Object.keys(pasteFilled).forEach(function(id){
    if($(id)&&$(id).value===pasteFilled[id])$(id).value='';
  });
  pasteFilled={};
  syncProductAttrs();
}
function applyPaste(){
  var text=$('paste').value;
  if(!text.trim()){clearPasteFields();$('caught').innerHTML='';canSave();return;}
  clearPasteFields();
  var got=parseBlock(text), chips='', n=0;
  FIELD_MAP.forEach(function(f){
    var v=got[f[0]];
    if(v){$(f[0]).value=v;pasteFilled[f[0]]=v;n++;chips+='<span>'+esc(f[2])+'</span>';}
  });
  if(!n)chips='<span class="miss">Nothing recognised — type it in below</span>';
  $('caught').innerHTML=chips;
  canSave();
  if(n){toast('Filled '+n+' field'+(n===1?'':'s')+' — check and save');enrich();}
}
$('paste').addEventListener('input',applyPaste);
$('clear-paste').onclick=function(){
  $('paste').value='';clearPasteFields();$('caught').innerHTML='';canSave();
};

/* Read the clipboard on demand — the only way in on a phone, where there's
   no ⌘V. Needs a user gesture, which the click provides. */
$('pull-clip').onclick=async function(){
  try{
    var txt=await navigator.clipboard.readText();
    if(!txt||!txt.trim()){toast('Clipboard is empty');return;}
    $('paste').value=txt;
    applyPaste();
  }catch(e){
    $('paste').focus();
    toast("Couldn't read the clipboard — paste into the box instead");
  }
};
if(!(navigator.clipboard&&navigator.clipboard.readText))$('pull-clip').style.display='none';

/* server fills city/state from the address and attributes from the product,
   so the vocabulary lives in exactly one place */
var enrichT, enrichGen=0, enrichProduct='';
function syncProductAttrs(){
  var prod=$('f-product').value.trim();
  if(prod===enrichProduct)return;
  enrichProduct=prod;
  enrichGen++;                    /* invalidate a parse already in flight */
  attrs={};dropped={};drawAttrs();
}
function enrich(){
  clearTimeout(enrichT);
  syncProductAttrs();
  enrichT=setTimeout(async function(){
    var addr=$('f-address').value.trim(), prod=$('f-product').value.trim();
    if(!addr&&!prod)return;
    var gen=++enrichGen, pin=$('f-pincode').value.trim(), notes=$('f-notes').value.trim();
    try{
      var d=await jpost('/orders/parse',{address:addr,pincode:pin,product:prod,notes:notes});
      if(gen!==enrichGen||addr!==$('f-address').value.trim()||
          pin!==$('f-pincode').value.trim()||prod!==$('f-product').value.trim()||
          notes!==$('f-notes').value.trim())return;
      if(d.city&&!$('f-city').value)$('f-city').value=d.city;
      if(d.state&&!$('f-state').value)$('f-state').value=d.state;
      /* honour chips the user deliberately removed — re-extracting on every
         keystroke would otherwise keep putting them back */
      attrs={};
      var got=d.attributes||{};
      Object.keys(got).forEach(function(k){if(!dropped[k])attrs[k]=got[k];});
      attrLabels=d.labels||attrLabels;drawAttrs();
    }catch(e){}
  },350);
}
$('f-product').addEventListener('input',syncProductAttrs);
['f-address','f-pincode','f-product','f-notes'].forEach(function(id){
  $(id).addEventListener('input',enrich);
});

/* ---------------- attributes ---------------- */
var attrs={}, attrLabels={}, dropped={};
function drawAttrs(){
  var keys=Object.keys(attrs).filter(function(k){return attrs[k];});
  $('attrs').innerHTML=keys.length?keys.map(function(k){
    return '<span class="attr"><i>'+esc(attrLabels[k]||k)+'</i>'+esc(attrs[k])+
      '<button data-k="'+k+'" title="Remove">&times;</button></span>';
  }).join(''):'';
  $('attr-hint').style.display=keys.length?'none':'';
  $('attrs').querySelectorAll('button').forEach(function(b){
    b.onclick=function(){dropped[b.dataset.k]=1;delete attrs[b.dataset.k];drawAttrs();};
  });
}

/* ---------------- product combobox ----------------
   A filter-as-you-type overlay, not a locked-in list — picking a suggestion
   just fills the field, and anything typed that matches nothing is saved
   exactly as typed, same as before this existed. */
var PRODUCTS=[], comboHi=-1, comboItems=[];
function comboFilter(q){
  q=q.trim().toLowerCase();
  if(!q)return [];
  return PRODUCTS.filter(function(p){return p.toLowerCase().indexOf(q)>=0;}).slice(0,8);
}
function comboRender(items){
  comboItems=items;comboHi=-1;
  var list=$('prod-list');
  if(!items.length){list.hidden=true;$('f-product').setAttribute('aria-expanded','false');return;}
  list.innerHTML=items.map(function(p,i){return '<div class="combo-opt" data-i="'+i+'">'+esc(p)+'</div>';}).join('');
  list.hidden=false;
  $('f-product').setAttribute('aria-expanded','true');
  list.querySelectorAll('.combo-opt').forEach(function(el){
    el.onmousedown=function(e){e.preventDefault();comboPick(items[+el.dataset.i]);};
  });
}
function comboHighlight(i){
  comboHi=i;
  $('prod-list').querySelectorAll('.combo-opt').forEach(function(el,j){el.classList.toggle('hi',j===i);});
}
function comboPick(v){
  $('f-product').value=v;
  comboRender([]);
  canSave();enrich();
}
$('f-product').addEventListener('input',function(){comboRender(comboFilter(this.value));});
$('f-product').addEventListener('keydown',function(e){
  if($('prod-list').hidden)return;
  if(e.key==='ArrowDown'){e.preventDefault();comboHighlight(Math.min(comboHi+1,comboItems.length-1));}
  else if(e.key==='ArrowUp'){e.preventDefault();comboHighlight(Math.max(comboHi-1,0));}
  else if(e.key==='Enter'&&comboHi>=0){e.preventDefault();comboPick(comboItems[comboHi]);}
  else if(e.key==='Escape'){comboRender([]);}
});
$('f-product').addEventListener('blur',function(){setTimeout(function(){comboRender([]);},120);});

/* ---------------- source ---------------- */
var source='';
function drawSources(list){
  $('srcs').innerHTML=list.map(function(s){
    return '<button type="button" class="src'+(s===source?' on':'')+'" data-s="'+esc(s)+'">'+esc(s)+'</button>';
  }).join('')+'<button type="button" class="src add" id="src-add">+ New</button>';
  $('srcs').querySelectorAll('.src[data-s]').forEach(function(b){
    b.onclick=function(){source=(source===b.dataset.s)?'':b.dataset.s;drawSources(list);};
  });
  $('src-add').onclick=function(){
    var v=(prompt('Name the new source')||'').trim();
    if(!v)return;
    if(list.indexOf(v)<0)list.push(v);
    source=v;drawSources(list);
  };
}

/* ---------------- photos ----------------
   Three ways in, because all three happen: the paste EVENT (desktop ⌘V, no
   permission needed), the clipboard API behind a button (the phone path), and
   the file picker (which on iPhone offers camera + photo library). */
var shots=[];
/* Updates in place rather than rewriting innerHTML.
   The old version rebuilt every tile on each call — and it's called once per
   file added plus once per upload that finishes — which threw away and
   recreated every <img>. On a phone adding several multi-megabyte photos the
   browser had to re-decode all of them each time, so tiles flickered and
   briefly showed the wrong picture. Keeping each <img> element alive means
   each photo decodes once. */
function drawShots(){
  var host=$('shots');
  var seen={};
  shots.forEach(function(p,idx){
    seen[p.key]=1;
    var el=host.querySelector('[data-shot="'+p.key+'"]');
    if(!el){
      el=document.createElement('div');
      el.className='shot';
      el.setAttribute('data-shot',p.key);
      var img=document.createElement('img');
      img.alt=''; img.src=p.url;
      var spin=document.createElement('span');
      spin.className='spin'; spin.textContent='…';
      var rm=document.createElement('button');
      rm.className='rm'; rm.title='Remove'; rm.innerHTML='&times;';
      rm.onclick=function(ev){
        ev.stopPropagation();
        removeShot(p.key);
      };
      el.appendChild(img); el.appendChild(spin); el.appendChild(rm);
      host.appendChild(el);
    }
    /* only the pending flag changes once a tile exists */
    el.classList.toggle('up',!p.path);
    if(host.children[idx]!==el)host.insertBefore(el,host.children[idx]||null);
  });
  Array.prototype.slice.call(host.children).forEach(function(el){
    if(!seen[el.getAttribute('data-shot')])el.remove();
  });
}
function removeShot(key){
  shots=shots.filter(function(x){
    if(x.key===key&&x.url){ try{URL.revokeObjectURL(x.url);}catch(e){} }
    return x.key!==key;
  });
  drawShots();
}
async function addFiles(files){
  var list=Array.prototype.slice.call(files||[]).filter(function(f){
    return f&&f.type&&f.type.indexOf('image/')===0;});
  if(!list.length)return;
  for(var i=0;i<list.length;i++){
    if(shots.length>=10){toast('10 photos is the limit');break;}
    var f=list[i];
    var rec={key:String(Date.now())+'-'+i+'-'+Math.random().toString(36).slice(2,7),
             url:URL.createObjectURL(f),path:null};
    shots.push(rec);drawShots();
    try{
      var fd=new FormData();
      fd.append('image',f,f.name||('pasted-'+Date.now()+'.png'));
      var d=await api('/upload',{method:'POST',body:fd});
      rec.path=d.path;
    }catch(err){
      shots=shots.filter(function(x){return x.key!==rec.key;});
      toast(err.message);
    }
    drawShots();
  }
}
$('dz').onclick=function(e){if(e.target.id!=='paste-img')$('ph-file').click();};
$('ph-file').onchange=function(){addFiles(this.files);this.value='';};
['dragenter','dragover'].forEach(function(ev){
  $('dz').addEventListener(ev,function(e){e.preventDefault();$('dz').classList.add('over');});});
['dragleave','drop'].forEach(function(ev){
  $('dz').addEventListener(ev,function(e){e.preventDefault();$('dz').classList.remove('over');});});
$('dz').addEventListener('drop',function(e){addFiles(e.dataTransfer&&e.dataTransfer.files);});
document.addEventListener('paste',function(e){
  if(!e.clipboardData)return;
  var f=e.clipboardData.files;
  if(f&&f.length){addFiles(f);e.preventDefault();}
});
/* explicit button: reads image blobs out of the clipboard on a tap */
$('paste-img').onclick=async function(ev){
  ev.stopPropagation();
  try{
    var items=await navigator.clipboard.read();
    var files=[];
    for(var i=0;i<items.length;i++){
      var types=items[i].types.filter(function(t){return t.indexOf('image/')===0;});
      if(types.length){
        var blob=await items[i].getType(types[0]);
        files.push(new File([blob],'pasted-'+Date.now()+'.'+types[0].split('/')[1],{type:types[0]}));
      }
    }
    if(!files.length){toast('No image in the clipboard');return;}
    addFiles(files);
  }catch(e){toast("Couldn't read the clipboard — try ⌘V, or pick the file");}
};
if(!(navigator.clipboard&&navigator.clipboard.read))$('paste-img').style.display='none';

/* ---------------- save ---------------- */
function canSave(){
  /* A stock build has no buyer to name, so the customer field stops being
     required the moment "for stock" is ticked. */
  var stock=$('f-stock').checked;
  $('save').disabled=!((stock||$('f-cust').value.trim())&&$('f-product').value.trim());
}
['f-cust','f-product'].forEach(function(id){$(id).addEventListener('input',canSave);});
$('f-stock').addEventListener('change',function(){
  $('f-cust').placeholder=this.checked?'Self':'';
  canSave();
});

$('save').onclick=async function(){
  if(shots.filter(function(p){return !p.path;}).length){toast('A photo is still uploading — one moment');return;}
  var btn=$('save');btn.disabled=true;var label=btn.textContent;btn.textContent='Saving…';
  try{
    var stock=$('f-stock').checked;
    var body={is_stock:stock?1:0,
      customer_name:$('f-cust').value.trim()||(stock?'Self':''),
      customer_phone:$('f-phone').value.trim(),
      customer_email:$('f-email').value.trim(),address:$('f-address').value.trim(),
      pincode:$('f-pincode').value.trim(),city:$('f-city').value.trim(),
      state:$('f-state').value.trim(),source:source,product:$('f-product').value.trim(),
      quantity:$('f-qty').value||1,price_inr:$('f-price').value,
      notes:$('f-notes').value.trim(),status:$('f-status').value,
      photo_paths:shots.map(function(p){return p.path;})};
    Object.keys(attrs).forEach(function(k){body[k]=attrs[k];});
    var d=await jpost('/orders/create',body);
    var msg='Order #'+(d.order_no||d.id)+' saved';
    if(d.customer&&d.customer.orders>1)msg+=' — '+d.customer.orders+' orders from this customer'+
      (d.customer.tags?' ('+d.customer.tags+')':'');
    $('warn').innerHTML='<div class="okbox">'+esc(msg)+'</div>';
    reset();
    loaded={};                     /* other tabs are stale now */
    if($('pane-orders').classList.contains('on'))loadOrders();
    toast('Order #'+(d.order_no||d.id)+' saved');
    if((d.warnings||[]).length)showWarnings(d.warnings);
  }catch(e){toast(e.message);}
  btn.textContent=label;canSave();canLink();
};
document.addEventListener('keydown',function(e){
  if((e.metaKey||e.ctrlKey)&&e.key==='Enter'&&!$('save').disabled)$('save').click();
});

/* ---------------- customer order link ----------------
   The DM flow in one tap: the agreed product and price become a one-use page
   the customer fills in themselves, so nobody retypes an address out of a
   chat scroll. Product and price are the only requirements; name and address
   are exactly what the customer will supply. */
function canLink(){
  $('mklink').disabled=!($('f-product').value.trim()&&parseFloat($('f-price').value)>0);
}
['f-product','f-price'].forEach(function(id){$(id).addEventListener('input',canLink);});
$('mklink').onclick=async function(){
  var btn=$('mklink');btn.disabled=true;var label=btn.textContent;btn.textContent='Making link…';
  try{
    var d=await jpost('/orders/link/create',{product:$('f-product').value.trim(),
      price:$('f-price').value,qty:$('f-qty').value||1,source:source});
    var digits=($('f-phone').value||'').replace(/\D/g,'');
    if(digits.length===10)digits='91'+digits;
    var text='Here is your order link for the '+d.product+'. Check the details and add your delivery address: '+d.url;
    var wa='https://wa.me/'+(digits.length>=12?digits:'')+'?text='+encodeURIComponent(text);
    $('warn').innerHTML='<div class="okbox">Link ready, one use, valid 7 days, logs under '
      +esc(d.source)+': <a href="'+d.url+'" target="_blank" rel="noopener">'+esc(d.url)+'</a>'
      +' &nbsp;<button class="btn" id="cplink" type="button">Copy</button>'
      +' <a class="btn" href="'+wa+'" target="_blank" rel="noopener">Send on WhatsApp</a></div>';
    $('cplink').onclick=function(){
      navigator.clipboard.writeText(d.url).then(function(){toast('Link copied');},
        function(){toast('Copy failed, use the link text');});
    };
  }catch(e){toast(e.message);}
  btn.textContent=label;canLink();
};

function reset(){
  ['f-cust','f-phone','f-email','f-address','f-pincode','f-city','f-state',
   'f-product','f-price','f-notes','paste'].forEach(function(id){$(id).value='';});
  $('f-qty').value='1';$('f-status').value='pending';
  $('caught').innerHTML='';
  clearTimeout(enrichT);enrichProduct='';enrichGen++;
  attrs={};dropped={};drawAttrs();
  /* release the blob URLs before dropping the records, or a long session of
     logging orders on a phone slowly leaks every photo it ever previewed */
  $('f-stock').checked=false; $('f-cust').placeholder='';
  shots.forEach(function(x){ if(x.url){ try{URL.revokeObjectURL(x.url);}catch(e){} } });
  shots=[];drawShots();
  window.scrollTo({top:0,behavior:'smooth'});
  $('paste').focus();
}
function showWarnings(w){
  $('warn').innerHTML+='<div class="warnbox">'+w.map(esc).join('<br>')+'</div>';
}

/* ---------------- orders ---------------- */
function when(s){return s?String(s).replace('T',' ').slice(0,16):'';}
function money(n){return (n===null||n===undefined||n==='')?'':('₹'+Number(n).toLocaleString('en-IN'));}
/* Photos live on our own disk now and stream through a role-checked endpoint,
   so we can show the actual thumbnail instead of a "View" link off to Drive.
   Drive links stay as the fallback for orders logged before that change. */
function orderPhotoUrl(o,n,thumb){
  return API+'/orders/photo?id='+o.id+'&n='+n+'&v='+encodeURIComponent(o.photo_rev||'none')
    +(thumb?'&t=1':'');
}
function photoCell(o){
  var local=[];
  try{local=o.local_photos?JSON.parse(o.local_photos):[];}catch(e){local=[];}
  if(!Array.isArray(local))local=[];
  if(local.length){
    // The link opens the original in a new tab; the cell itself only ever
    // needs the thumbnail.
    var src=orderPhotoUrl(o,0);
    return '<a class="thumb" href="'+src+'" target="_blank" rel="noopener">'+
      '<img src="'+orderPhotoUrl(o,0,true)+'" alt="Order reference" loading="lazy" decoding="async">'+
      (local.length>1?'<span class="tn">+'+(local.length-1)+'</span>':'')+'</a>';
  }
  var links=[];
  try{links=o.photo_links?JSON.parse(o.photo_links):(o.drive_link?[o.drive_link]:[]);}
  catch(e){links=o.drive_link?[o.drive_link]:[];}
  if(!links.length)return '';
  return '<a href="'+esc(links[0])+'" target="_blank" rel="noopener">View</a>'+
    (links.length>1?'<span class="o-sub"> +'+(links.length-1)+'</span>':'');
}
function specOf(o){
  return ['case_style','dial_colour','dial_style','case_colour','movement','watch_size']
    .map(function(k){return o[k];}).filter(Boolean).join(' · ');
}
/* What the customer picked at checkout, then anything typed on the order. */
function optsOf(o){
  return [String(o.shopify_options||'').trim(),specOf(o)].filter(Boolean).join(' · ');
}
/* Timestamps are stored in UTC and the team works in India, so the raw
   string read five and a half hours early: an order placed at 2 am showed
   under the previous day. */
function whenIST(ts){
  if(!ts)return '';
  var s=String(ts).replace(' ','T');
  var t=Date.parse(/[zZ]$|[+-]\d\d:?\d\d$/.test(s)?s:s+'Z');
  if(isNaN(t))return when(ts);
  var d=new Date(t), zone='Asia/Kolkata';
  var opt={timeZone:zone,day:'numeric',month:'short',hour:'numeric',minute:'2-digit',hour12:true};
  try{
    var year=function(x){return x.toLocaleDateString('en-IN',{timeZone:zone,year:'numeric'});};
    if(year(d)!==year(new Date()))opt.year='numeric';
    return d.toLocaleString('en-IN',opt);
  }catch(e){return when(ts);}
}
/* The storefront checkout fills a missing surname with a full stop. */
function cleanName(n){return String(n||'').replace(/\s+\.$/,'').trim();}
var orderRows={}, CAN_MANAGE_PAYMENTS=false, paymentOpenRevision='';
var CAN_MANAGE_OUTBOUND=false, CAN_MANAGE_COSTS=false;
var outboundSummaryCache={}, outboundCacheAt={}, parcelObserver=null;
var shippingPayload=null, shippingOpenGeneration=0, shippingReturnFocus=null;
var shippingNeedsInitialFocus=false, shippingBaseline=null;
var pendingCreateLabelFile=null, orderEditBaseline='';
var OUTBOUND_STATUSES=['draft','ready_to_pack','packed','pickup_scheduled','handed_over',
  'in_transit','delivered','exception','cancelled'];
var OUTBOUND_ROUTES=['network21_surface','external_pickup'];
var OUTBOUND_TRANSITIONS={
  draft:['ready_to_pack','cancelled'],ready_to_pack:['packed','exception','cancelled'],
  packed:['pickup_scheduled','handed_over','in_transit','exception','cancelled'],
  pickup_scheduled:['handed_over','exception','cancelled'],handed_over:['in_transit','exception'],
  in_transit:['delivered','exception'],exception:['in_transit','delivered','cancelled'],
  delivered:[],cancelled:[]
};
var OUTBOUND_COST_TYPES=['ledger_parts','inbound_freight_customs_fx','packaging',
  'payment_fee','refund','other'];
var paymentOpenCalculatedTotal=null, paymentOpenOriginalTotal=null;
var editPhotos=[], editPhotoRemove=[], editPhotoAdds=[];
var editPhotoContext='order', editUploadsPending=0;
function isPaidOrder(o){return String((o&&o.financial_status)||'').toLowerCase()==='paid';}
/* financial_status='paid' is Shopify's own checkout signal, not a fact about
   our build — a storefront order is typically "paid" within seconds of
   being placed. Locking edit/delete the same way a manually-logged order's
   real payment milestone does meant almost no real website order could ever
   be touched. For a website order, "delete" is a non-destructive hide
   anyway (row/items/history survive, reversible via unhide) — a paid
   order's actual permanent record is Shopify's own, untouched either way.
   Matches the server's identical split in _handle_orders_update and
   _handle_orders_delete. */
function isEditLocked(o){return !(o&&o.shopify_order_id)&&isPaidOrder(o);}
function paymentLabel(o){
  var s=String((o&&o.financial_status)||'').toLowerCase();
  if(s==='paid')return 'Paid';
  if(s==='partially_paid')return 'Part paid';
  if(s==='refunded')return 'Refunded';
  if(s==='partially_refunded')return 'Part refunded';
  if(s==='voided')return 'Voided';
  if(s==='authorized')return 'Authorized';
  if(s==='pending')return 'Pending';
  if(!s)return 'Unpaid';
  return s.replace(/_/g,' ').replace(/(^|\s)\S/g,function(c){return c.toUpperCase();});
}
function paymentClass(o){
  var s=String((o&&o.financial_status)||'').toLowerCase();
  return s==='paid'?'paid':(s==='partially_paid'?'partpaid':'');
}
function receiptOf(o,kind){return ((o&&o.customer_payments)||{})[kind]||{};}
function receiptPaise(o,kind){return Number(receiptOf(o,kind).amount_paise||0);}
function hasCustomerReceipts(o){
  return !!(o&&o.customer_payment_recorded)||receiptPaise(o,'advance')+receiptPaise(o,'balance')>0;
}
function orderCalculatedTotalPaise(o){
  if(!o||o.price_inr===null||o.price_inr===undefined||o.price_inr==='')return null;
  return Math.round(Number(o.price_inr)*Number(o.quantity||1)*100);
}
function orderTotalPaise(o){
  if(o&&o.sale_total_paise!==null&&o.sale_total_paise!==undefined)return Number(o.sale_total_paise);
  return orderCalculatedTotalPaise(o);
}
function paiseMoney(n){return money(Number(n||0)/100);}
function payTotalHtml(o){
  var total=orderTotalPaise(o);
  if(total===null)return '<span class="ptotal none">No price set</span>';
  return '<span class="ptotal">'+esc(paiseMoney(total))+'</span>';
}
/* One line says where the money stands. For a storefront order the paid and
   balance figures are Shopify's own, and say so: Shopify does not know about
   an advance taken on a separate payment link, or cash collected by the
   courier, until someone records it. */
function paymentCell(o){
  var totalHtml=payTotalHtml(o);
  if(!CAN_MANAGE_PAYMENTS){
    return '<div class="paystatic">'+totalHtml+(o.customer_payment_recorded
      ?'<span class="pill partpaid">Payment recorded</span>'
      :'<span class="pill '+paymentClass(o)+'">'+esc(paymentLabel(o))+'</span>')+'</div>';
  }
  var advance=receiptPaise(o,'advance'), balance=receiptPaise(o,'balance');
  var received=advance+balance, total=orderTotalPaise(o);
  var due=total===null?null:Math.max(total-received,0);
  var over=total===null?0:Math.max(received-total,0);
  var accounts=[];
  ['advance','balance'].forEach(function(k){
    var r=receiptOf(o,k);if(r.amount_paise&&r.account&&accounts.indexOf(r.account)<0)accounts.push(r.account);
  });
  var isShopify=!!o.shopify_order_id;
  var checkout=isShopify?String(o.financial_status||'').toLowerCase():'';
  var collected=(o.shopify_collected_paise===null||o.shopify_collected_paise===undefined)
    ?null:Number(o.shopify_collected_paise);
  var state='', tone='', meta='';
  if(received){
    state=paiseMoney(received)+' received';tone=(due||over)?'warn':'good';
    if(over)meta='<span class="pover">'+paiseMoney(over)+' overpaid</span>';
    else if(due)meta='<span class="pdue">'+paiseMoney(due)+
      (checkout==='paid'?' not recorded yet':' due')+'</span>';
  }else if(isShopify){
    var rest=(collected===null||total===null)?0:Math.max(total-collected,0);
    if(checkout==='paid'&&!rest){state='Paid on Shopify';tone='good';}
    else if(checkout==='paid'){
      state=paiseMoney(collected)+' paid on Shopify';tone='warn';
      meta='<span class="pdue">'+paiseMoney(rest)+' not recorded yet</span>';
    }else if(checkout==='partially_paid'){
      state=collected===null?'Part paid on Shopify':paiseMoney(collected)+' paid on Shopify';tone='warn';
      if(rest)meta='<span class="pdue">'+paiseMoney(rest)+' balance on Shopify</span>';
    }else if(checkout==='pending'){state='Unpaid on Shopify';tone='warn';}
    else state=checkout?paymentLabel(o)+' on Shopify':'No payment recorded';
  }else if(due){state=paiseMoney(due)+' due';tone='warn';meta='Add payment';}
  else if(due===0)state='Nothing due';
  else meta='Add payment';
  if(accounts.length)meta+=(meta?' · ':'')+esc(accounts.join(' + '));
  else if(checkout==='paid')meta+=(meta?' · ':'')+'account not set';
  return '<button type="button" class="paycell" data-pay="'+o.id+'">'+totalHtml+
    (state?'<span class="pstate '+tone+'">'+state+'</span>':'')+
    (meta?'<span class="pmeta">'+meta+'</span>':'')+'</button>';
}
function editVal(id,v){$(id).value=(v===null||v===undefined)?'':v;}
function activePhotoOrderId(){return +(editPhotoContext==='manager'?$('pm-id').value:$('e-id').value);}
function activePhotoHost(){return $(editPhotoContext==='manager'?'pm-shots':'e-shots');}
function releaseEditPhotoUrls(){
  editPhotos.forEach(function(p){if(p.url){try{URL.revokeObjectURL(p.url);}catch(e){}}});
}
function loadEditPhotos(o,context){
  releaseEditPhotoUrls();editPhotoContext=context;
  var local=[];try{local=JSON.parse(o.local_photos||'[]');}catch(e){}
  if(!Array.isArray(local))local=[];
  editPhotoRemove=[];editPhotoAdds=[];
  editPhotos=local.map(function(_,i){return {key:'old-'+i,index:i,rev:o.photo_rev};});
  drawEditPhotos();
}
function drawEditPhotos(){
  var id=activePhotoOrderId(), host=activePhotoHost();
  host.innerHTML=editPhotos.map(function(p,i){
    var src=p.url||(API+'/orders/photo?id='+id+'&n='+p.index+'&v='+encodeURIComponent(p.rev||'none'));
    return '<div class="shot"><img src="'+src+'" alt="Order reference">'+
      (i===0?'<span class="primary">Reference</span>':'')+
      '<button class="rm" type="button" data-eprm="'+p.key+
      '" aria-label="Remove photo">&times;</button></div>';
  }).join('');
  host.querySelectorAll('[data-eprm]').forEach(function(b){
    b.onclick=function(){
      var key=b.dataset.eprm, p=editPhotos.filter(function(x){return x.key===key;})[0];
      if(p&&p.index!=null)editPhotoRemove.push(p.index);
      if(p&&p.path)editPhotoAdds=editPhotoAdds.filter(function(x){return x.path!==p.path;});
      if(p&&p.url){try{URL.revokeObjectURL(p.url);}catch(e){}}
      editPhotos=editPhotos.filter(function(x){return x.key!==key;});
      drawEditPhotos();
    };
  });
}
async function addEditPhotos(files){
  editUploadsPending++;
  try{
    for(var i=0;i<files.length&&editPhotos.length<10;i++){
      var f=files[i], fd=new FormData();fd.append('image',f,f.name||('photo-'+Date.now()+'.jpg'));
      var r=await fetch(API+'/upload',{method:'POST',body:fd});
      var d=await r.json();if(!r.ok)throw new Error(d.error||'Upload failed');
      var rec={key:'new-'+Date.now()+'-'+i,path:d.path,url:URL.createObjectURL(f)};
      editPhotoAdds.push(rec);editPhotos.push(rec);drawEditPhotos();
    }
  }finally{
    editUploadsPending--;
  }
}
function openOrderEdit(id){
  var o=orderRows[id];
  if(!o)return;
  if(isEditLocked(o)){toast('Paid orders are locked');return;}
  $('e-id').value=o.id;
  $('e-title').textContent='Edit order #'+orderNo(o);
  editVal('e-cust',o.customer_name);editVal('e-phone',o.customer_phone);
  editVal('e-email',o.customer_email);editVal('e-address',o.address);
  editVal('e-city',o.city);editVal('e-state',o.state);editVal('e-pin',o.pincode);
  editVal('e-source',o.source);editVal('e-product',o.product);
  editVal('e-qty',o.quantity||1);editVal('e-price',o.price_inr);
  editVal('e-notes',o.notes);editVal('e-case',o.case_style);
  editVal('e-dial-colour',o.dial_colour);editVal('e-dial-style',o.dial_style);
  editVal('e-case-colour',o.case_colour);editVal('e-movement',o.movement);
  editVal('e-size',o.watch_size);$('e-stock').checked=!!Number(o.is_stock);
  var outbound=summaryFromOrder(o), parcelCount=outbound&&Number(outbound.parcel_count||0);
  $('e-shipping-summary').textContent=outbound
    ?(parcelCount?parcelCount+' customer parcel'+(parcelCount===1?'':'s')+' · '+
      ((outbound.parcel_codes||[]).join(' · ')||'open details')
      :(outbound.tracked===false?'Not tracked before shipping launch':'No customer parcel yet'))
    :'Open outbound shipping to load parcel details.';
  $('e-open-shipping').dataset.orderId=o.id;
  loadEditPhotos(o,'order');
  orderEditBaseline=orderEditSnapshot();
  $('order-edit').hidden=false;
  document.body.style.overflow='hidden';
  setTimeout(function(){$('e-cust').focus();},0);
}
function orderEditSnapshot(){
  var id=Number($('e-id').value||0);
  return JSON.stringify({
    patch:orderEditPatch(id),remove:editPhotoRemove.slice(),
    adds:editPhotoAdds.map(function(x){return x.path;})
  });
}
function closeOrderEdit(force){
  if(editUploadsPending){toast('Wait for the image upload to finish');return false;}
  if(!force&&orderEditBaseline&&orderEditSnapshot()!==orderEditBaseline&&
      !confirm('Discard the unsaved order changes?'))return false;
  $('order-edit').hidden=true;
  document.body.style.overflow='';
  releaseEditPhotoUrls();editPhotos=[];orderEditBaseline='';
  return true;
}
function openPhotoManager(id){
  var o=orderRows[id];if(!o)return;
  $('pm-id').value=o.id;$('pm-title').textContent='Images · order #'+orderNo(o);
  loadEditPhotos(o,'manager');
  $('photo-edit').hidden=false;document.body.style.overflow='hidden';
}
function closePhotoManager(){
  if(editUploadsPending){toast('Wait for the image upload to finish');return;}
  $('photo-edit').hidden=true;document.body.style.overflow='';
  releaseEditPhotoUrls();editPhotos=[];
}
async function savePhotoManager(){
  if(editUploadsPending){toast('An image is still uploading — one moment');return;}
  var id=+$('pm-id').value, btn=$('pm-save');
  if(!editPhotoRemove.length&&!editPhotoAdds.length){closePhotoManager();return;}
  btn.disabled=true;btn.textContent='Saving…';
  try{
    await jpost('/orders/photos/update',{id:id,remove:editPhotoRemove,
      photo_paths:editPhotoAdds.map(function(x){return x.path;}),
      expected_revision:(orderRows[id]&&orderRows[id].photo_rev)||''});
    closePhotoManager();await loadOrders();toast('Images updated');
  }catch(e){
    if(e.data&&Object.prototype.hasOwnProperty.call(e.data,'photo_rev')){
      closePhotoManager();await loadOrders();
    }
    toast(e.message);
  }
  btn.disabled=false;btn.textContent='Save images';
}
function orderEditPatch(id){
  var o=orderRows[id]||{}, body={id:id};
  [
    ['customer_name','e-cust'],['customer_phone','e-phone'],['customer_email','e-email'],
    ['address','e-address'],['city','e-city'],['state','e-state'],['pincode','e-pin'],
    ['source','e-source'],['product','e-product'],['notes','e-notes'],
    ['case_style','e-case'],['dial_colour','e-dial-colour'],['dial_style','e-dial-style'],
    ['case_colour','e-case-colour'],['movement','e-movement'],['watch_size','e-size']
  ].forEach(function(pair){
    var value=$(pair[1]).value.trim();
    if(value!==String(o[pair[0]]==null?'':o[pair[0]]).trim())body[pair[0]]=value;
  });
  var qty=Number($('e-qty').value||1);
  if(qty!==Number(o.quantity||1))body.quantity=$('e-qty').value;
  var priceRaw=$('e-price').value.trim(), price=priceRaw===''?null:Number(priceRaw);
  var oldPrice=(o.price_inr===null||o.price_inr===undefined||o.price_inr==='')?null:Number(o.price_inr);
  if(price!==oldPrice)body.price_inr=priceRaw;
  var stock=$('e-stock').checked;
  if(stock!==!!Number(o.is_stock))body.is_stock=stock;
  return body;
}
async function saveOrderEdit(){
  var id=+$('e-id').value, btn=$('e-save');
  if(editUploadsPending){toast('An image is still uploading — one moment');return;}
  if(!$('e-product').value.trim()){toast('A product is needed');$('e-product').focus();return;}
  var body=orderEditPatch(id);
  btn.disabled=true;btn.textContent='Saving…';
  try{
    var d=Object.keys(body).length>1?await jpost('/orders/update',body):{warnings:[]};
    if(editPhotoRemove.length||editPhotoAdds.length){
      await jpost('/orders/photos/update',{id:id,remove:editPhotoRemove,
        photo_paths:editPhotoAdds.map(function(x){return x.path;}),
        expected_revision:(orderRows[id]&&orderRows[id].photo_rev)||''});
    }
    closeOrderEdit(true);
    await loadOrders();
    loaded.customers=false;loaded.selling=false;
    toast('Order updated'+((d.warnings||[]).length?' · '+d.warnings[0]:''));
  }catch(e){
    if(e.data&&Object.prototype.hasOwnProperty.call(e.data,'photo_rev')){
      closeOrderEdit(true);await loadOrders();
    }
    toast(e.message);
  }
  btn.disabled=false;btn.textContent='Save changes';
}
function paymentInputPaise(id){
  var raw=$(id).value.trim();if(!raw)return 0;
  var n=Number(raw);return Number.isFinite(n)&&n>=0?Math.round(n*100):NaN;
}
function paymentValue(paise){
  if(!paise)return '';
  return (Number(paise)/100).toFixed(2).replace(/\.00$/,'');
}
function totalPaymentValue(paise){
  if(paise===null||paise===undefined)return '';
  return (Number(paise)/100).toFixed(2).replace(/\.00$/,'');
}
function optionalPaymentInputPaise(id){
  var raw=$(id).value.trim();if(!raw)return null;
  var n=Number(raw);return Number.isFinite(n)&&n>=0?Math.round(n*100):NaN;
}
function syncPaymentTotalHelp(){
  var entered=optionalPaymentInputPaise('p-total'), calculated=paymentOpenCalculatedTotal;
  if(calculated===null){
    $('p-total-help').textContent='Final selling amount for this order';
    $('p-total-reset').hidden=true;return;
  }
  $('p-total-help').textContent='Calculated from order price × quantity: '+paiseMoney(calculated);
  $('p-total-reset').hidden=Number.isFinite(entered)&&entered===calculated;
}
function syncPaymentPreview(){
  var total=optionalPaymentInputPaise('p-total');
  var hasTotal=total!==null&&Number.isFinite(total);
  var advance=paymentInputPaise('p-advance'), balance=paymentInputPaise('p-balance');
  var received=(Number.isFinite(advance)?advance:0)+(Number.isFinite(balance)?balance:0);
  $('p-received').textContent=paiseMoney(received);
  var due=hasTotal?Math.max(total-received,0):0, over=hasTotal?Math.max(received-total,0):0;
  $('p-due-row').hidden=!hasTotal||!!over;
  $('p-over-row').hidden=!over;
  $('p-due').textContent=paiseMoney(due);
  $('p-over').textContent=paiseMoney(over);
}
function openPayment(id){
  if(!CAN_MANAGE_PAYMENTS){toast('Admin access is required');return;}
  var o=orderRows[id];if(!o)return;
  /* Capture exactly the version used to populate these inputs. A list fetch
     that began just before the modal opened may finish while staff are
     typing; taking the token from orderRows again at Save would then attach
     the newer token to older form values and defeat the server-side lock. */
  paymentOpenRevision=o.customer_payment_rev||'';
  var advance=receiptOf(o,'advance'), balance=receiptOf(o,'balance'), total=orderTotalPaise(o);
  paymentOpenCalculatedTotal=orderCalculatedTotalPaise(o);
  paymentOpenOriginalTotal=total;
  $('p-id').value=o.id;$('p-title').textContent='Payment · order #'+orderNo(o);
  $('p-total').value=totalPaymentValue(total);
  $('p-advance').value=paymentValue(advance.amount_paise);
  $('p-advance-account').value=advance.account||'';
  $('p-balance').value=paymentValue(balance.amount_paise);
  $('p-balance-account').value=balance.account||'';
  var fs=String(o.financial_status||'').trim(), isShopify=!!o.shopify_order_id;
  $('p-due-label').textContent=isShopify?'Unallocated to account':'Balance due';
  $('p-shopify').textContent=isShopify&&fs
    ?'Shopify checkout status: '+paymentLabel(o)+'. Account allocation is recorded separately here.'
    :'No Shopify checkout status. This is the local customer receipt record.';
  syncPaymentTotalHelp();syncPaymentPreview();
  $('payment-edit').hidden=false;document.body.style.overflow='hidden';
  setTimeout(function(){$('p-total').focus();},0);
}
function closePayment(){
  $('payment-edit').hidden=true;document.body.style.overflow='';
  paymentOpenRevision='';paymentOpenCalculatedTotal=null;paymentOpenOriginalTotal=null;
}
async function savePayment(){
  var id=+$('p-id').value, total=optionalPaymentInputPaise('p-total');
  var advance=paymentInputPaise('p-advance');
  var balance=paymentInputPaise('p-balance'), btn=$('p-save');
  if(total!==null&&!Number.isFinite(total)){
    toast('Enter a valid total sale amount');return;
  }
  if(total===null&&paymentOpenOriginalTotal!==null){
    toast('Enter the total sale amount or use the calculated total');return;
  }
  if(!Number.isFinite(advance)||!Number.isFinite(balance)){
    toast('Enter valid payment amounts');return;
  }
  if(advance&&!$('p-advance-account').value){toast('Select the advance account');return;}
  if(balance&&!$('p-balance-account').value){toast('Select the remaining payment account');return;}
  btn.disabled=true;btn.textContent='Saving…';
  try{
    var d=await jpost('/orders/customer-payment',{
      id:id,sale_total_amount:$('p-total').value.trim(),
      advance_amount:$('p-advance').value||0,
      advance_account:$('p-advance-account').value,
      balance_amount:$('p-balance').value||0,
      balance_account:$('p-balance-account').value,
      expected_revision:paymentOpenRevision
    });
    closePayment();await loadOrders();
    toast('Payment updated'+((d.warnings||[]).length?' · '+d.warnings[0]:''));
  }catch(e){
    if(e.data&&e.data.payment_rev){closePayment();await loadOrders();}
    toast(e.message);
  }
  btn.disabled=false;btn.textContent='Save payment';
}

/* ---------------- outbound shipping and order economics ----------------
   These records describe the customer parcel, never the supplier's inbound
   build shipment. Operational parcel fields are available to the Orders role;
   direct costs and profit are only rendered after the API confirms admin cost
   access. Receiving-account details are intentionally absent here. */
function enumValues(list,fallback){
  if(!Array.isArray(list)||!list.length)return fallback.slice();
  return list.map(function(x){return typeof x==='string'?x:(x&&x.value);}).filter(Boolean);
}
function enumLabel(v){
  var labels={
    network21_surface:'Network 21 surface',external_pickup:'External carrier pickup',
    ready_to_pack:'Ready to pack',pickup_scheduled:'Pickup scheduled',handed_over:'Handed over',
    in_transit:'In transit',ledger_parts:'Ledger parts',
    inbound_freight_customs_fx:'Inbound freight, customs & FX',payment_fee:'Payment fee'
  };
  if(labels[v])return labels[v];
  return String(v||'').replace(/_/g,' ').replace(/(^|\s)\S/g,function(c){return c.toUpperCase();});
}
function optionList(values,current){
  return values.map(function(v){return '<option value="'+esc(v)+'"'+(v===current?' selected':'')+'>'+esc(enumLabel(v))+'</option>';}).join('');
}
function paiseFieldValue(v){
  if(v===null||v===undefined||v==='')return '';
  return (Number(v)/100).toFixed(2).replace(/\.00$/,'');
}
function readPaiseInput(id){
  var raw=$(id).value.trim();if(!raw)return 0;
  var n=Number(raw);return Number.isFinite(n)&&n>=0?Math.round(n*100):NaN;
}
function orderNoForId(id){
  var o=orderRows[Number(id)];return o?String(orderNo(o)):String(id);
}
function parseLinkedOrders(raw){
  var out=[],invalid=[];
  String(raw||'').split(/[\s,]+/).forEach(function(part){
    var rawToken=part.trim();if(!rawToken)return;
    var id=0,internal=rawToken.match(/^id:([1-9]\d*)$/i);
    if(internal){
      id=Number(internal[1]);
    }else{
      var token=rawToken.replace(/^#/,'');
      Object.keys(orderRows).some(function(k){
        var o=orderRows[k];
        if(String(orderNo(o))===token){id=Number(o.id);return true;}
        return false;
      });
    }
    if(id&&out.indexOf(id)<0)out.push(id);else if(!id)invalid.push(rawToken);
  });
  return {ids:out,invalid:invalid};
}
function summaryFromOrder(o){
  if(!o)return null;
  if(o.outbound_summary)return o.outbound_summary;
  if(Object.prototype.hasOwnProperty.call(o,'parcel_count')||
      Object.prototype.hasOwnProperty.call(o,'outbound_tracked')){
    return {
      order_id:o.id,order_no:orderNo(o),tracked:Object.prototype.hasOwnProperty.call(o,'outbound_tracked')?!!o.outbound_tracked:!!o.tracked,
      parcel_count:Number(o.parcel_count||0),parcel_codes:o.parcel_codes||[],
      parcel_statuses:o.parcel_statuses||[]
    };
  }
  return outboundSummaryCache[o.id]||null;
}
function shippingCellInner(summary){
  if(!summary)return '<span class="parcel-badge">Shipping</span><span class="parcel-codes">Open or scroll here to load</span>';
  var count=Number(summary.parcel_count||0),codes=summary.parcel_codes||[],statuses=summary.parcel_statuses||[];
  if(!Array.isArray(codes))codes=String(codes||'').split(',').filter(Boolean);
  if(!Array.isArray(statuses))statuses=String(statuses||'').split(',').filter(Boolean);
  if(summary.tracked===false&&!count){
    return '<span class="parcel-badge">Not tracked</span><span class="parcel-codes">Not tracked before shipping launch</span>';
  }
  if(!count)return '<span class="parcel-badge">No parcel</span><span class="parcel-codes hint">Add shipment</span>';
  var live=statuses.some(function(s){return ['draft','cancelled','delivered'].indexOf(s)<0;});
  return '<span class="parcel-badge '+(count>1?'multi':(live?'live':''))+'">'+count+' parcel'+(count===1?'':'s')+'</span>'+
    '<span class="parcel-codes">'+esc(codes.length?codes.join(' · '):'Parcel details')+'</span>'+
    (statuses.length?'<span class="parcel-statuses">'+esc(statuses.map(enumLabel).join(' · '))+'</span>':'');
}
function shippingAccessibleName(summary,o){
  var base='Outbound shipping for order '+orderNo(o);
  if(!summary)return base+': details not loaded';
  var count=Number(summary.parcel_count||0);
  if(summary.tracked===false&&!count)return base+': not tracked before shipping launch';
  if(!count)return base+': no customer parcels';
  var codes=Array.isArray(summary.parcel_codes)?summary.parcel_codes:[];
  var statuses=Array.isArray(summary.parcel_statuses)?summary.parcel_statuses:[];
  return base+': '+count+' parcel'+(count===1?'':'s')+
    (codes.length?', '+codes.join(', '):'')+
    (statuses.length?', '+statuses.map(enumLabel).join(', '):'');
}
function shippingCell(o){
  var summary=summaryFromOrder(o);
  return '<button type="button" class="parcelcell'+(summary?'':' loading')+'" data-ship="'+o.id+'" aria-label="'+esc(shippingAccessibleName(summary,o))+'">'+shippingCellInner(summary)+'</button>';
}
function cacheOutboundPayload(d){
  (d.order_summaries||[]).forEach(function(s){
    outboundSummaryCache[s.order_id]=s;outboundCacheAt[s.order_id]=Date.now();
  });
}
async function hydrateShippingBadge(button){
  var id=Number(button.dataset.ship);if(!id||button.dataset.loading==='1')return;
  if(outboundSummaryCache[id]&&Date.now()-(outboundCacheAt[id]||0)<120000){
    button.innerHTML=shippingCellInner(outboundSummaryCache[id]);button.classList.remove('loading');return;
  }
  button.dataset.loading='1';
  try{
    var d=await api('/outbound/parcels?order_id='+encodeURIComponent(id));
    cacheOutboundPayload(d);
    var s=outboundSummaryCache[id];
    if(button.isConnected){button.innerHTML=shippingCellInner(s);button.setAttribute('aria-label',shippingAccessibleName(s,orderRows[id]||{id:id}));button.classList.remove('loading');}
  }catch(e){
    if(button.isConnected){button.innerHTML='<span class="parcel-badge">Shipping</span><span class="parcel-codes">Open details</span>';button.classList.remove('loading');}
  }
  delete button.dataset.loading;
}
function observeShippingBadges(){
  if(parcelObserver)parcelObserver.disconnect();
  var cells=Array.prototype.slice.call($('list').querySelectorAll('[data-ship]'));
  if(!('IntersectionObserver' in window)){cells.slice(0,20).forEach(hydrateShippingBadge);return;}
  parcelObserver=new IntersectionObserver(function(entries){
    entries.forEach(function(entry){if(entry.isIntersecting){parcelObserver.unobserve(entry.target);hydrateShippingBadge(entry.target);}});
  },{rootMargin:'300px 0px'});
  cells.forEach(function(c){parcelObserver.observe(c);});
}
function currentShippingOrderId(){return Number($('ship-order-id').value||0);}
function shippingFormState(){
  var state={__create_open:!$('create-parcel').hidden};
  $('ship-workspace').querySelectorAll('input[id],select[id],textarea[id]').forEach(function(el){
    if(el.type==='file'||el.id==='ship-order-id')return;
    state[el.id]=(el.type==='checkbox'||el.type==='radio')?!!el.checked:String(el.value||'');
  });
  return state;
}
function shippingUnsavedPatch(excludedPrefixes){
  var current=shippingFormState(),baseline=shippingBaseline||{},patch={};
  excludedPrefixes=excludedPrefixes||[];
  Object.keys(current).forEach(function(key){
    var excluded=excludedPrefixes.some(function(prefix){
      return key.indexOf(prefix)===0||(prefix==='pc-'&&key.indexOf('__create_')===0);
    });
    if(!excluded&&JSON.stringify(current[key])!==JSON.stringify(baseline[key]))patch[key]=current[key];
  });
  if(pendingCreateLabelFile&&excludedPrefixes.indexOf('pc-')<0){
    patch.__create_label_file=pendingCreateLabelFile;
  }
  return patch;
}
function restoreShippingPatch(patch){
  patch=patch||{};
  Object.keys(patch).forEach(function(key){
    if(key==='__create_open'){$('create-parcel').hidden=!patch[key];return;}
    if(key==='__create_label_file'){
      pendingCreateLabelFile=patch[key];
      $('pc-label-name').textContent=pendingCreateLabelFile.name||'Selected PDF';
      return;
    }
    var el=$(key);if(!el)return;
    if(el.type==='checkbox'||el.type==='radio')el.checked=!!patch[key];else el.value=patch[key];
  });
  $('ship-parcels').querySelectorAll('select[id$="-route"]').forEach(function(route){
    var hint=$(route.id.replace(/-route$/,'-label-hint'));
    if(hint)hint.textContent=parcelLabelHint(route.value);
  });
  if(typeof syncCreateLabelHint==='function')syncCreateLabelHint();
}
function shippingHasUnsavedChanges(){
  return Object.keys(shippingUnsavedPatch([])).length>0;
}
function setShipActionError(message){
  var box=$('ship-action-error');box.textContent=message||'';box.hidden=!message;
  if(message)setTimeout(function(){box.scrollIntoView({behavior:'smooth',block:'nearest'});},0);
}
function openShipping(id){
  var o=orderRows[id];if(!o)return;
  shippingReturnFocus=document.querySelector('[data-ship="'+id+'"]')||document.activeElement;
  shippingNeedsInitialFocus=true;
  $('ship-order-id').value=id;$('ship-title').textContent='Shipping & costs · order #'+orderNo(o);
  $('ship-edit').hidden=false;document.body.style.overflow='hidden';
  $('ship-content').innerHTML='<div class="empty">Loading outbound shipping…</div>';
  $('ship-workspace').hidden=true;
  $('create-parcel').hidden=true;setShipActionError('');
  pendingCreateLabelFile=null;shippingBaseline=shippingFormState();
  loadShipping(id,true);
}
function closeShipping(force){
  if(!force&&shippingHasUnsavedChanges()&&!confirm(
      'Discard unsaved shipping, tracking, note, or cost changes?'))return false;
  shippingOpenGeneration++;
  $('ship-edit').hidden=true;document.body.style.overflow='';shippingPayload=null;setShipActionError('');
  pendingCreateLabelFile=null;shippingBaseline=null;
  var target=shippingReturnFocus;shippingReturnFocus=null;
  if(target&&target.isConnected)setTimeout(function(){target.focus();},0);
  return true;
}
async function loadShipping(id,resetCreate,restorePatch,excludedPrefixes){
  var generation=++shippingOpenGeneration;
  try{
    var d=await api('/outbound/parcels?order_id='+encodeURIComponent(id));
    if(generation!==shippingOpenGeneration||currentShippingOrderId()!==id)return;
    shippingPayload=d;cacheOutboundPayload(d);
    CAN_MANAGE_OUTBOUND=d.can_manage_outbound!==false;
    CAN_MANAGE_COSTS=!!d.can_manage_costs&&CAN_MANAGE_PAYMENTS;
    OUTBOUND_STATUSES=enumValues(d.statuses,OUTBOUND_STATUSES);
    OUTBOUND_ROUTES=enumValues(d.routes,OUTBOUND_ROUTES);
    OUTBOUND_COST_TYPES=enumValues(d.cost_types,OUTBOUND_COST_TYPES);
    if(d.status_transitions&&typeof d.status_transitions==='object')OUTBOUND_TRANSITIONS=d.status_transitions;
    var latePatch=shippingUnsavedPatch(excludedPrefixes||[]);
    Object.keys(latePatch).forEach(function(key){restorePatch=restorePatch||{};restorePatch[key]=latePatch[key];});
    drawShipping(resetCreate,restorePatch);
  }catch(e){
    if(generation!==shippingOpenGeneration)return;
    $('ship-workspace').hidden=true;
    $('ship-content').innerHTML='<div class="ship-error">'+esc(e.message)+'<div style="margin-top:10px"><button type="button" class="btn sm" id="ship-retry">Retry</button></div></div>';
    $('ship-retry').onclick=function(){
      var patch=shippingUnsavedPatch([]);loadShipping(id,false,patch,[]);
    };
    setTimeout(function(){$('ship-retry').focus();},0);
  }
}
function currentOrderSummary(){
  var id=currentShippingOrderId(), summaries=(shippingPayload&&shippingPayload.order_summaries)||[];
  return summaries.filter(function(s){return Number(s.order_id)===id;})[0]||outboundSummaryCache[id]||null;
}
function metric(label,value,cls,emptyText){
  var shown=(value===null||value===undefined||value==='')?(emptyText||'—'):paiseMoney(Number(value));
  return '<div class="ship-metric '+(cls||'')+'"><span>'+esc(label)+'</span><b>'+esc(shown)+'</b></div>';
}
function profitTone(value){
  return 'profit'+(value!==null&&value!==undefined&&Number(value)<0?' loss':'');
}
function drawSummary(summary){
  var host=$('ship-summary');
  if(!CAN_MANAGE_COSTS){host.hidden=true;host.innerHTML='';return;}
  var supplierPaidLabel='Supplier paid · allocated';
  var supplierPaidContext='';
  if(summary&&summary.supplier_cost_paid_known){
    if(summary.supplier_payment_allocation==='acknowledged_bill_prorata'&&
       summary.supplier_payment_allocation_ratio!==null&&
       summary.supplier_payment_allocation_ratio!==undefined){
      supplierPaidContext='<div class="ship-summary-note">Supplier paid is a COGS allocation based on '+
        esc((Number(summary.supplier_payment_allocation_ratio)*100).toFixed(1).replace(/\.0$/,''))+ '% of the linked bill being paid; it is not a line-specific cash receipt.</div>';
    }else if(summary.supplier_payment_allocation==='no_supplier_cost'){
      supplierPaidContext='<div class="ship-summary-note">No supplier watch cost is recorded for this order.</div>';
    }
  }
  var accountingWarnings=(summary&&summary.accounting_warnings)||[];
  var collectionUnknown=!!(summary&&summary.tracked&&summary.collection_known===false);
  host.hidden=false;
  host.innerHTML=metric('Order value',summary&&summary.revenue_paise)+
    metric('Amount collected',summary&&summary.collected_paise,'',
      collectionUnknown?'Unknown · not backfilled':'—')+
    metric('Balance due',summary&&summary.due_paise,'due',
      collectionUnknown?'Unknown · not backfilled':'—')+
    metric('Supplier · incurred',summary&&summary.supplier_cost_incurred_paise)+
    metric(supplierPaidLabel,summary&&summary.supplier_cost_paid_paise,'',
      summary&&summary.supplier_cost_paid_known===false?'Unknown · no settled bill allocation':'—')+
    metric('Additional direct costs',summary&&summary.direct_cost_incurred_paise)+
    metric('Additional costs · paid',summary&&summary.direct_cost_paid_paise)+
    metric('Outbound shipping',summary&&summary.outbound_cost_incurred_paise)+
    metric('Outbound shipping · paid',summary&&summary.outbound_cost_paid_paise)+
    metric('Total direct cost',summary&&summary.total_cost_incurred_paise)+
    metric('Total cost · paid',summary&&summary.total_cost_paid_paise,'',
      summary&&summary.total_cost_paid_known===false?'Unknown · supplier payment allocation missing':'—')+
    metric('Estimated profit',summary&&summary.estimated_profit_paise,profitTone(summary&&summary.estimated_profit_paise))+
    metric('Final profit',summary&&summary.final_profit_paise,profitTone(summary&&summary.final_profit_paise))+
    (collectionUnknown
      ?'<div class="ship-summary-note">Customer payment is unknown for this older Shopify order. Labs OS will not guess it from a Paid label; exact net payment appears after Shopify supplies the new field.</div>'
      :'')+
    supplierPaidContext+
    (accountingWarnings.length
      ?'<div class="ship-summary-note bad"><b>Accounting warning:</b> '+esc(accountingWarnings.join(' '))+'</div>'
      :'')+
    ((summary&&summary.missing_cost_basis||[]).length
      ?'<div class="ship-summary-note bad"><b>Profit incomplete:</b> '+esc(summary.missing_cost_basis.join('; '))+'</div>'
      :'<div class="ship-summary-note">Profit is estimated until you mark all attributable costs complete.</div>');
}
function parcelReady(p){return !!p.ready_at||['draft','cancelled'].indexOf(p.status)<0;}
function drawReadyPanel(parcels){
  var terminal=parcels.filter(function(p){return ['delivered','cancelled'].indexOf(p.status)>=0;});
  var active=parcels.filter(function(p){return parcelReady(p)&&['delivered','cancelled'].indexOf(p.status)<0;});
  var drafts=parcels.filter(function(p){return p.status==='draft';});
  var state=$('ship-ready-state'),button=$('ship-ready-action');
  if(active.length){
    state.textContent=active.length+' ready / active';state.className='ship-state ready';
    button.textContent='Review parcels';button.disabled=false;
    button.onclick=function(){$('ship-parcels-section').scrollIntoView({behavior:'smooth',block:'start'});};
  }else if(drafts.length===1&&CAN_MANAGE_OUTBOUND){
    state.textContent='Draft';state.className='ship-state draft';button.textContent='Mark ready';button.disabled=false;
    button.onclick=function(){
      var status=$('sp-'+drafts[0].id+'-status');if(status)status.value='ready_to_pack';
      saveParcel(drafts[0].id);
    };
  }else if(drafts.length>1){
    state.textContent=drafts.length+' drafts';state.className='ship-state draft';button.textContent='Review each parcel';button.disabled=false;
    button.onclick=function(){$('ship-parcels-section').scrollIntoView({behavior:'smooth',block:'start'});};
  }else if(terminal.length){
    state.textContent=terminal.length+' completed';state.className='ship-state';button.textContent='Create another parcel';button.disabled=!CAN_MANAGE_OUTBOUND;
    button.onclick=function(){showCreateParcel(false);};
  }else{
    state.textContent='No parcel';state.className='ship-state';button.textContent='Create ready parcel';button.disabled=!CAN_MANAGE_OUTBOUND;
    button.onclick=function(){showCreateParcel(true);};
  }
}
function labelLine(p){
  var label=p.label||{};
  if(!label.available)return '<span class="label-name">No shipping-label PDF uploaded</span>';
  var href=label.download_url||API+'/outbound/label/'+p.id;
  return '<a href="'+esc(href)+'" target="_blank" rel="noopener">Open label PDF ↗</a>'+
    '<span class="label-name">'+esc(label.filename||'Shipping label')+'</span>';
}
function labelControls(p){
  return labelLine(p)+'<button type="button" class="btn sm" data-pick-label="'+p.id+'">'+
    (((p.label||{}).available?'Replace PDF':'Upload PDF'))+'</button><input type="file" id="sp-'+p.id+'-label" data-label-file="'+p.id+'" accept="application/pdf,.pdf">';
}
function parcelSheetState(p){
  return parcelReady(p)
    ?(p.sheet_synced_at?'Sent to Network 21 Sheet · '+when(p.sheet_synced_at):'Queued for Network 21 Sheet sync')
    :'Not in the Network 21 Sheet yet';
}
function parcelStatusNeedsLabel(status){return ['draft','cancelled'].indexOf(status)<0;}
function parcelLabelHint(route){
  return route==='external_pickup'
    ?'External pickup requires the carrier label PDF before Ready to pack.'
    :'Label PDF is optional for Network 21 surface shipping.';
}
function paidControls(prefix,kind,incurred,paid,paidAt){
  var full=Number(incurred||0)>0&&Number(paid||0)>=Number(incurred||0);
  return '<div class="of-field"><label for="'+prefix+'-'+kind+'-paid">Paid amount</label>'+
    '<div class="price-wrap"><span>&#8377;</span><input id="'+prefix+'-'+kind+'-paid" class="pin" type="number" min="0" step="0.01" value="'+esc(paiseFieldValue(paid))+'"></div>'+
    '<div class="paidline"><label><input type="checkbox" data-full-paid="'+kind+'" data-prefix="'+prefix+'"'+(full?' checked':'')+'> Paid in full</label>'+
    (paidAt?'<span class="paid-at">Recorded '+esc(when(paidAt))+'</span>':'')+'</div></div>';
}
function parcelStatusChoices(p){
  var next=Array.isArray(p.allowed_statuses)?p.allowed_statuses:
    (Array.isArray(OUTBOUND_TRANSITIONS[p.status])?OUTBOUND_TRANSITIONS[p.status]:[]);
  if(p.route==='external_pickup'&&p.status==='packed')next=next.filter(function(s){return s!=='in_transit';});
  return [p.status].concat(next.filter(function(s){return s!==p.status;}));
}
function parcelCard(p){
  var prefix='sp-'+p.id,orderIds=(p.order_ids||[]).map(function(id){return 'id:'+id;}).join(', '),orderNos=p.order_nos||[];
  var linked=orderNos.length?orderNos.map(function(n){return '#'+n;}).join(' · '):(p.order_ids||[]).map(function(id){return '#'+orderNoForId(id);}).join(' · ');
  var sheetState=parcelSheetState(p);
  var costs=CAN_MANAGE_COSTS?'<div class="parcel-costs"><div class="of-legend">Shipping costs</div><div class="parcel-grid">'+
    '<div class="of-field"><label for="'+prefix+'-partner-cost">Network 21 packing / surface cost</label><div class="price-wrap"><span>&#8377;</span><input id="'+prefix+'-partner-cost" class="pin" type="number" min="0" step="0.01" value="'+esc(paiseFieldValue(p.partner_cost_paise))+'"></div></div>'+
    paidControls(prefix,'partner',p.partner_cost_paise,p.partner_cost_paid_paise,p.partner_cost_paid_at)+
    '<div class="of-field"><label for="'+prefix+'-carrier-cost">External carrier / label cost</label><div class="price-wrap"><span>&#8377;</span><input id="'+prefix+'-carrier-cost" class="pin" type="number" min="0" step="0.01" value="'+esc(paiseFieldValue(p.carrier_cost_paise))+'"></div></div>'+
    paidControls(prefix,'carrier',p.carrier_cost_paise,p.carrier_cost_paid_paise,p.carrier_cost_paid_at)+
    '<div class="of-field span3"><div class="o-sub">External pickup can include both a Network 21 packaging fee and the carrier or label cost. Profit includes both.</div></div>'+
    '</div></div>':'';
  return '<article class="parcel-card '+(p.status==='exception'?'exception':'')+'" data-parcel-card="'+p.id+'">'+
    '<div class="parcel-head"><div><b>'+esc(p.parcel_code||('Parcel '+p.id))+'</b><div class="linked-orders"><strong>Linked orders:</strong> '+esc(linked||'None')+'</div><div class="linked-orders" data-parcel-sync="'+p.id+'">'+esc(sheetState)+'</div></div><span class="sp"></span><span class="pill '+stClass(p.status)+'">'+esc(enumLabel(p.status))+'</span></div>'+
    '<div class="parcel-grid">'+
      '<div class="of-field"><label for="'+prefix+'-orders">Linked orders (#number or id:123)</label><input id="'+prefix+'-orders" class="pin" value="'+esc(orderIds)+'"'+(p.status!=='draft'?' disabled':'')+'></div>'+
      '<div class="of-field"><label for="'+prefix+'-tag">Physical name tag</label><input id="'+prefix+'-tag" class="pin" value="'+esc(p.name_tag||'')+'"></div>'+
      '<div class="of-field"><label for="'+prefix+'-status">Parcel status</label><select id="'+prefix+'-status" class="pin"'+(parcelStatusChoices(p).length===1?' disabled':'')+'>'+optionList(parcelStatusChoices(p),p.status)+'</select></div>'+
      '<div class="of-field"><label for="'+prefix+'-route">Route</label><select id="'+prefix+'-route" class="pin"'+(p.status!=='draft'?' disabled':'')+'>'+optionList(OUTBOUND_ROUTES,p.route)+'</select></div>'+
      '<div class="of-field"><label for="'+prefix+'-carrier">Carrier</label><input id="'+prefix+'-carrier" class="pin" value="'+esc(p.carrier||'')+'" placeholder="e.g. Delhivery"></div>'+
      '<div class="of-field"><label for="'+prefix+'-tracking">Tracking ID</label><input id="'+prefix+'-tracking" class="pin" value="'+esc(p.tracking_id||'')+'"></div>'+
      '<div class="of-field span3"><label for="'+prefix+'-note">Partner note</label><textarea id="'+prefix+'-note" class="pin">'+esc(p.partner_note||'')+'</textarea></div>'+
      '<div class="of-field span3"><label>Shipping-label PDF</label><div class="label-line">'+labelControls(p)+'</div><div class="attr-hint" id="'+prefix+'-label-hint">'+esc(parcelLabelHint(p.route))+'</div></div>'+
    '</div>'+costs+
    '<div class="parcel-actions"><button type="button" class="btn primary" data-save-parcel="'+p.id+'" style="width:auto;margin:0;padding:10px 15px;font-size:13.5px"'+(CAN_MANAGE_OUTBOUND?'':' disabled')+'>Save parcel</button></div></article>';
}
function drawParcels(parcels){
  $('ship-parcels').innerHTML=parcels.length?parcels.map(parcelCard).join(''):'<div class="empty">No customer parcels yet. Create one when this order is ready to leave.</div>';
  $('ship-parcel-count').textContent=parcels.length+' parcel'+(parcels.length===1?'':'s');
  $('ship-new-parcel').hidden=!CAN_MANAGE_OUTBOUND;
  wireParcelCards();
}
function directCostCard(c){
  var prefix='dc-'+c.id;
  return '<div class="cost-card" data-cost-card="'+c.id+'">'+
    '<div class="of-field"><label for="'+prefix+'-type">Cost type</label><select id="'+prefix+'-type" class="pin">'+optionList(OUTBOUND_COST_TYPES,c.cost_type)+'</select></div>'+
    '<div class="of-field"><label for="'+prefix+'-desc">Description</label><input id="'+prefix+'-desc" class="pin" value="'+esc(c.description||'')+'"></div>'+
    '<div class="of-field"><label for="'+prefix+'-incurred">Incurred</label><div class="price-wrap"><span>&#8377;</span><input id="'+prefix+'-incurred" class="pin" type="number" min="0" step="0.01" value="'+esc(paiseFieldValue(c.incurred_paise))+'"></div></div>'+
    '<div class="of-field"><label for="'+prefix+'-paid">Paid</label><div class="price-wrap"><span>&#8377;</span><input id="'+prefix+'-paid" class="pin" type="number" min="0" step="0.01" value="'+esc(paiseFieldValue(c.paid_paise))+'"></div>'+
      (c.excluded_from_profit?'<div class="attr-hint" style="color:var(--bad)">Excluded from profit because Shopify revenue is already net of this refund.</div>':'')+'</div>'+
    '<button type="button" class="btn sm" data-save-cost="'+c.id+'">Save</button></div>';
}
function drawDirectCosts(summary){
  var section=$('ship-costs-section');section.hidden=!CAN_MANAGE_COSTS;
  if(!CAN_MANAGE_COSTS)return;
  var costs=(summary&&summary.direct_costs)||[];
  $('ship-cost-list').innerHTML=costs.length?costs.map(directCostCard).join(''):'<div class="empty">No additional direct costs recorded.</div>';
  $('new-cost-type').innerHTML=optionList(OUTBOUND_COST_TYPES,$('new-cost-type').value||OUTBOUND_COST_TYPES[0]);
  var finalized=!!(summary&&summary.costs_finalized_at),btn=$('finalize-costs');
  btn.textContent=finalized?'Reopen costs':'Mark costs complete';btn.dataset.finalized=finalized?'1':'0';
  var missing=(summary&&summary.missing_cost_basis)||[];
  btn.disabled=!finalized&&(!(summary&&summary.tracked)||missing.length>0||summary.estimated_profit_paise===null||summary.estimated_profit_paise===undefined);
  btn.title=btn.disabled?(missing.length?'Cannot finalize: '+missing.join('; '):'Add a parcel or direct cost before finalizing'):'';
  $('costs-finalized-note').textContent=finalized?'Completed '+when(summary.costs_finalized_at):'Estimated until all direct costs are complete';
  $('ship-cost-list').querySelectorAll('[data-save-cost]').forEach(function(b){b.onclick=function(){saveDirectCost(Number(b.dataset.saveCost));};});
}
function drawNetwork21Sync(){
  var host=$('ship-sync'),sync=(shippingPayload&&shippingPayload.network21_sync)||{};
  var url=/^https:\/\/docs\.google\.com\/spreadsheets\//.test(String(sync.sheet_url||''))?sync.sheet_url:'';
  var link=url?' <a href="'+esc(url)+'" target="_blank" rel="noopener">Open Network 21 Sheet ↗</a>':'';
  host.className='ship-sync'+(sync.ok===false?' bad':'');
  if(!sync.configured){host.innerHTML='Network 21 Sheet is not configured yet.';return;}
  if(!sync.partner_configured){host.innerHTML='Private Sheet ready; partner Google email still needs to be shared.'+link;return;}
  if(sync.ok===true){host.innerHTML='Sheet sync healthy'+(sync.last_attempt_at?' · '+esc(when(sync.last_attempt_at)):'')+'.'+link;return;}
  if(sync.ok===false){host.innerHTML='Sheet sync needs attention'+(sync.detail?': '+esc(sync.detail):'.')+link;return;}
  host.innerHTML='Network 21 Sheet configured; first sync pending.'+link;
}
function drawShipping(resetCreate,restorePatch){
  var summary=currentOrderSummary(),parcels=(shippingPayload&&shippingPayload.parcels)||[];
  $('ship-content').innerHTML='';
  $('ship-workspace').hidden=false;
  $('ship-untracked').hidden=!(summary&&summary.tracked===false);
  drawNetwork21Sync();drawSummary(summary);drawReadyPanel(parcels);drawParcels(parcels);drawDirectCosts(summary);
  $('create-parcel').hidden=true;resetCreateParcel();
  shippingBaseline=shippingFormState();restoreShippingPatch(restorePatch);
  if(shippingNeedsInitialFocus){shippingNeedsInitialFocus=false;setTimeout(function(){$('ship-close').focus();},0);}
}
function resetCreateParcel(){
  var id=currentShippingOrderId(),o=orderRows[id];
  $('pc-orders').value='id:'+id;
  $('pc-tag').value=o?String(o.customer_name||('Order '+orderNo(o))):'';
  $('pc-route').innerHTML=optionList(OUTBOUND_ROUTES,'network21_surface');
  $('pc-status').innerHTML=optionList(['draft','ready_to_pack'],'draft');
  ['pc-carrier','pc-tracking','pc-note','pc-partner-cost','pc-partner-paid','pc-carrier-cost','pc-carrier-paid'].forEach(function(k){$(k).value='';});
  $('pc-partner-full').checked=false;$('pc-carrier-full').checked=false;
  $('pc-label').value='';$('pc-label-name').textContent='No PDF selected';
  pendingCreateLabelFile=null;
  $('pc-private').hidden=!CAN_MANAGE_COSTS;
  if(typeof syncCreateLabelHint==='function')syncCreateLabelHint();
}
function showCreateParcel(ready){
  resetCreateParcel();$('create-parcel').hidden=false;
  $('pc-status').value=ready?'ready_to_pack':'draft';
  $('create-parcel').scrollIntoView({behavior:'smooth',block:'nearest'});
  setTimeout(function(){$('pc-tag').focus();},0);
}
function parcelById(id){return ((shippingPayload&&shippingPayload.parcels)||[]).filter(function(p){return Number(p.id)===Number(id);})[0];}
function syncFullPaid(prefix,kind,checked){
  var cost=$(prefix+'-'+kind+'-cost'),paid=$(prefix+'-'+kind+'-paid');
  if(!cost||!paid)return;paid.value=checked?cost.value:'';
}
function wireParcelCards(){
  $('ship-parcels').querySelectorAll('[data-save-parcel]').forEach(function(b){b.onclick=function(){saveParcel(Number(b.dataset.saveParcel));};});
  $('ship-parcels').querySelectorAll('[data-pick-label]').forEach(function(b){b.onclick=function(){$('sp-'+b.dataset.pickLabel+'-label').click();};});
  $('ship-parcels').querySelectorAll('[data-label-file]').forEach(function(inp){
    inp.onchange=function(){var f=inp.files&&inp.files[0];if(f)uploadParcelLabel(Number(inp.dataset.labelFile),f);inp.value='';};
  });
  $('ship-parcels').querySelectorAll('[data-full-paid]').forEach(function(ch){
    ch.onchange=function(){syncFullPaid(ch.dataset.prefix,ch.dataset.fullPaid,ch.checked);};
  });
  ((shippingPayload&&shippingPayload.parcels)||[]).forEach(function(p){
    var route=$('sp-'+p.id+'-route');if(route)route.onchange=function(){$('sp-'+p.id+'-label-hint').textContent=parcelLabelHint(route.value);};
  });
}
function validCostPair(incurred,paid,label){
  if(!Number.isFinite(incurred)||!Number.isFinite(paid)){setShipActionError('Enter valid '+label+' amounts.');return false;}
  if(paid>incurred){setShipActionError(label+' paid cannot exceed the incurred cost.');return false;}
  return true;
}
async function saveParcel(id){
  var p=parcelById(id),prefix='sp-'+id,parsed=parseLinkedOrders($(prefix+'-orders').value),ids=parsed.ids;
  setShipActionError('');
  if(parsed.invalid.length){setShipActionError('Unknown order reference: '+parsed.invalid.join(', ')+'. Use #order-number or id:123.');return;}
  if(!ids.length){setShipActionError('Link at least one Labs order.');return;}
  if(!$(prefix+'-tag').value.trim()){setShipActionError('Add the physical name tag used on the parcel.');return;}
  if($(prefix+'-route').value==='external_pickup'&&parcelStatusNeedsLabel($(prefix+'-status').value)&&!$(prefix+'-carrier').value.trim()){
    setShipActionError('Name the external carrier before moving this parcel to '+enumLabel($(prefix+'-status').value)+'.');$(prefix+'-carrier').focus();return;
  }
  if($(prefix+'-route').value==='external_pickup'&&parcelStatusNeedsLabel($(prefix+'-status').value)&&!(p.label&&p.label.available)){
    setShipActionError('Upload the external carrier label PDF before moving this parcel to '+enumLabel($(prefix+'-status').value)+'.');return;
  }
  var body={id:id,expected_updated_at:p&&p.updated_at,order_ids:ids,
    name_tag:$(prefix+'-tag').value.trim(),route:$(prefix+'-route').value,
    status:$(prefix+'-status').value,carrier:$(prefix+'-carrier').value.trim(),
    tracking_id:$(prefix+'-tracking').value.trim(),partner_note:$(prefix+'-note').value.trim()};
  if(CAN_MANAGE_COSTS){
    var pi=readPaiseInput(prefix+'-partner-cost'),pp=readPaiseInput(prefix+'-partner-paid');
    var ci=readPaiseInput(prefix+'-carrier-cost'),cp=readPaiseInput(prefix+'-carrier-paid');
    if(!validCostPair(pi,pp,'Network 21 cost')||!validCostPair(ci,cp,'Carrier cost'))return;
    body.partner_cost_paise=pi;body.partner_cost_paid_paise=pp;
    body.carrier_cost_paise=ci;body.carrier_cost_paid_paise=cp;
  }
  var btn=$('ship-parcels').querySelector('[data-save-parcel="'+id+'"]');btn.disabled=true;btn.textContent='Saving…';
  try{
    await jpost('/outbound/parcel/update',body);
    var queued=p&&p.status==='draft'&&body.status==='ready_to_pack';
    await refreshShippingAndOrders(
      queued?'Ready — queued for Network 21 Sheet sync':'Parcel updated',
      ['sp-'+id+'-']);
  }catch(e){setShipActionError(e.message);toast(e.message);btn.disabled=false;btn.textContent='Save parcel';}
}
async function uploadParcelLabel(id,file){
  setShipActionError('');
  if(!file||(!/\.pdf$/i.test(file.name)&&file.type!=='application/pdf')){setShipActionError('Shipping labels must be PDF files.');return;}
  var fd=new FormData();fd.append('parcel_id',String(id));fd.append('label',file,file.name);
  try{
    var d=await api('/outbound/label/upload',{method:'POST',body:fd}),updated=d.parcel;
    if(updated&&shippingPayload){
      shippingPayload.parcels=(shippingPayload.parcels||[]).map(function(p){return Number(p.id)===id?updated:p;});
      var card=$('ship-parcels').querySelector('[data-parcel-card="'+id+'"]');
      if(card){
        var line=card.querySelector('.label-line');if(line)line.innerHTML=labelControls(updated);
        var sync=card.querySelector('[data-parcel-sync="'+id+'"]');if(sync)sync.textContent=parcelSheetState(updated);
        wireParcelCards();
      }
    }
    toast('Shipping-label PDF uploaded');
  }catch(e){setShipActionError(e.message);toast(e.message);}
}
async function createParcel(){
  var parsed=parseLinkedOrders($('pc-orders').value),ids=parsed.ids;setShipActionError('');
  if(parsed.invalid.length){setShipActionError('Unknown order reference: '+parsed.invalid.join(', ')+'. Use #order-number or id:123.');$('pc-orders').focus();return;}
  if(!ids.length){setShipActionError('Link at least one Labs order.');$('pc-orders').focus();return;}
  if(!$('pc-tag').value.trim()){setShipActionError('Add the physical name tag sent with the parcel.');$('pc-tag').focus();return;}
  var body={order_ids:ids,name_tag:$('pc-tag').value.trim(),route:$('pc-route').value,
    status:$('pc-status').value,carrier:$('pc-carrier').value.trim(),tracking_id:$('pc-tracking').value.trim(),partner_note:$('pc-note').value.trim()};
  if(body.route==='external_pickup'&&parcelStatusNeedsLabel(body.status)&&!body.carrier){setShipActionError('Name the external carrier before creating this parcel as '+enumLabel(body.status)+'.');$('pc-carrier').focus();return;}
  var pi=0,pp=0,ci=0,cp=0;
  if(CAN_MANAGE_COSTS){
    pi=readPaiseInput('pc-partner-cost');pp=readPaiseInput('pc-partner-paid');
    ci=readPaiseInput('pc-carrier-cost');cp=readPaiseInput('pc-carrier-paid');
    if(!validCostPair(pi,pp,'Network 21 cost')||!validCostPair(ci,cp,'Carrier cost'))return;
  }
  var btn=$('pc-create'),file=pendingCreateLabelFile||($('pc-label').files&&$('pc-label').files[0]);
  if(body.route==='external_pickup'&&parcelStatusNeedsLabel(body.status)&&!file){
    setShipActionError('Choose the external carrier label PDF before creating this parcel as '+enumLabel(body.status)+'.');$('pc-label').focus();return;
  }
  var desiredStatus=body.status;
  body.status='draft';
  btn.disabled=true;btn.textContent='Creating…';
  var createdId=0;
  try{
    var d=await jpost('/outbound/parcel/create',body),parcel=d.parcel;createdId=parcel.id;
    if(CAN_MANAGE_COSTS&&(pi||pp||ci||cp)){
      parcel=(await jpost('/outbound/parcel/update',{id:parcel.id,expected_updated_at:parcel.updated_at,
        partner_cost_paise:pi,partner_cost_paid_paise:pp,carrier_cost_paise:ci,carrier_cost_paid_paise:cp})).parcel;
    }
    if(file){
      if(!/\.pdf$/i.test(file.name)&&file.type!=='application/pdf')throw new Error('Parcel was created, but the selected label was not a PDF.');
      var fd=new FormData();fd.append('parcel_id',String(parcel.id));fd.append('label',file,file.name);
      await api('/outbound/label/upload',{method:'POST',body:fd});
    }
    if(desiredStatus!=='draft'){
      await jpost('/outbound/parcel/update',{id:parcel.id,status:desiredStatus});
    }
    $('create-parcel').hidden=true;await refreshShippingAndOrders(
      desiredStatus==='ready_to_pack'?'Ready — queued for Network 21 Sheet sync':'Parcel created',
      ['pc-']);
  }catch(e){
    var message=(createdId?'Parcel '+createdId+' was created, but the remaining update failed: ':'')+e.message;
    setShipActionError(message);toast(message);
    if(createdId)await refreshShippingAndOrders('', ['pc-']);
  }
  btn.disabled=false;btn.textContent='Create parcel';
}
function directCostBody(id){
  var prefix=id?('dc-'+id):'new-cost',incurred=readPaiseInput(prefix+'-incurred'),paid=readPaiseInput(prefix+'-paid');
  if(!validCostPair(incurred,paid,'Direct cost'))return null;
  var body={order_id:currentShippingOrderId(),cost_type:$(prefix+'-type').value,
    description:$(prefix+'-desc').value.trim(),incurred_paise:incurred,paid_paise:paid};
  if(id){
    var c=((currentOrderSummary()&&currentOrderSummary().direct_costs)||[]).filter(function(x){return Number(x.id)===id;})[0];
    body.id=id;body.expected_updated_at=c&&c.updated_at;
  }
  return body;
}
async function saveDirectCost(id){
  setShipActionError('');var body=directCostBody(id);if(!body)return;
  try{await jpost('/outbound/direct-cost',body);await refreshShippingAndOrders('Direct cost updated',['dc-'+id+'-']);}
  catch(e){setShipActionError(e.message);toast(e.message);}
}
async function addDirectCost(){
  setShipActionError('');var body=directCostBody(0);if(!body)return;
  if(!body.incurred_paise){setShipActionError('Enter the incurred direct cost.');return;}
  try{
    await jpost('/outbound/direct-cost',body);
    ['new-cost-desc','new-cost-incurred','new-cost-paid'].forEach(function(k){$(k).value='';});
    await refreshShippingAndOrders('Direct cost added',['new-cost-']);
  }catch(e){setShipActionError(e.message);toast(e.message);}
}
async function toggleCostsFinalized(){
  var btn=$('finalize-costs'),finalized=btn.dataset.finalized!=='1';setShipActionError('');
  btn.disabled=true;
  try{
    await jpost('/outbound/costs-finalize',{order_id:currentShippingOrderId(),finalized:finalized});
    await refreshShippingAndOrders(finalized?'Costs marked complete':'Costs reopened',[]);
  }catch(e){setShipActionError(e.message);toast(e.message);btn.disabled=false;}
}
async function refreshShippingAndOrders(message,excludedPrefixes){
  var id=currentShippingOrderId();delete outboundSummaryCache[id];delete outboundCacheAt[id];
  var patch=shippingUnsavedPatch(excludedPrefixes||[]);
  await loadShipping(id,false,patch,excludedPrefixes||[]);await loadOrders();if(message)toast(message);
}
function stClass(s){return String(s||'').replace(/[^a-z]/gi,'');}
var ordersLoading=false, ordersReloadQueued=false;
/* ---------------- live search over the loaded orders ----------------
   One rule, so it stays predictable: every word you type has to turn up
   somewhere in the order. Everything the row shows is flattened into a
   single string — number, customer, phone, email, address, product, spec,
   notes, source, parcel codes — so half a name, a pincode or the tail of a
   tracking number all reach the same order. That string is kept twice, the
   second time with punctuation squeezed out, which is what makes
   "98765 43210" and "9876543210" the same search. */
var ALL_ORDERS=[], ORDER_CAP=0, orderQuery='',
    routeOnly=(location.hash||'').toLowerCase()==='#route';
/* "Needs routing" = logged, still pending, never sent to the supplier, and not
   a stock build — i.e. nobody has decided yet whether we build it in-house or
   hand it over. Nothing in a date-sorted table distinguishes one of these from
   an order taken this morning, which is how four of them reached 23-42 days
   old before anyone noticed. */
function needsRouting(o){
  return String(o.status||'')==='pending'&&!Number(o.supplier_visible)&&!Number(o.is_stock)&&!CHINA[o.id];
}
/* Orders that sit on a China order: {order id: {code,status}}. An order goes
   to one maker, so a row listed here shows its China order instead of the
   Hannan button, and the server refuses the Hannan route for it as well. */
var CHINA={};
async function sendToChina(id){
  var d=await api('/china/list');
  var draft=(d.orders||[]).filter(function(o){return o.status==='draft';})[0], r, code;
  if(draft){r=await jpost('/china/line/add',{id:draft.id,order_ids:[id]});code=draft.code;}
  else{r=await jpost('/china/create',{order_ids:[id]});code='CN-'+('000'+r.id).slice(-4);}
  if(r.skipped&&r.skipped.length)throw new Error(r.skipped[0]);
  return code;
}
function daysOld(ts){
  if(!ts)return 0;
  var t=Date.parse(String(ts).replace(' ','T'));
  return isNaN(t)?0:Math.max(0,Math.floor((Date.now()-t)/86400000));
}
function routeFlag(o){
  if(!needsRouting(o))return '';
  var d=daysOld(o.received_at);
  return '<div><span class="pill unrouted'+(d>=7?' late':'')+'">not routed'+
    (d?' \u00b7 '+d+'d':'')+'</span></div>';
}
function hayOf(obj,parts){
  if(obj.__hay!=null)return obj.__hay;
  var hay=parts.filter(Boolean).join(' ').toLowerCase();
  obj.__hay=hay+' '+hay.replace(/[^a-z0-9]+/g,'');
  return obj.__hay;
}
function hayHas(hay,q){
  return q.split(/\s+/).every(function(w){return hay.indexOf(w)>=0;});
}
function matchesOrder(o){
  if(routeOnly&&!needsRouting(o))return false;
  return !orderQuery||hayHas(hayOf(o,['#'+orderNo(o),o.ref_code,o.customer_name,
    o.customer_phone,o.customer_email,o.address,o.city,o.state,o.pincode,o.product,
    optsOf(o),o.notes,o.source,o.shopify_name,o.shopify_order_id?'website':'',
    stLabel(o.status),(o.parcel_codes||[]).join(' ')]),orderQuery);
}
/* "7 of 68" while filtering, "68 orders" when not. The cap is only ever
   mentioned when it actually bit — search can't reach past what loaded. */
function setCount(el,shown,total,cap,noun){
  if(!el)return;
  el.textContent=!total?''
    :(shown===total?total+' '+noun+(total===1?'':'s'):shown+' of '+total)
     +(cap?' · latest '+cap+' only':'');
}
/* A Home order card links here as #order-<id>. Open that card, mark it, and
   put its action buttons (Edit among them) on screen, above the bottom bar. */
var FOCUS_ID=0;
function focusOrder(id){
  var tr=$('list').querySelector('tr[data-oid="'+id+'"]');
  if(!tr){toast('That order is not in this list');return;}
  FOCUS_ID=id;
  tr.classList.add('o-focus');
  var more=tr.querySelector('[data-more]');
  if(more&&!tr.classList.contains('open'))more.click();
  window.scrollTo(0,Math.max(0,tr.getBoundingClientRect().top+window.pageYOffset-12));
  var acts=tr.querySelector('.rowacts'), nav=document.querySelector('.appnav');
  if(!acts)return;
  var floor=window.innerHeight, nr=nav?nav.getBoundingClientRect():null;
  if(nr&&getComputedStyle(nav).position==='fixed'&&nr.top>floor/2)floor=nr.top;
  var over=acts.getBoundingClientRect().bottom+12-floor;
  if(over>0)window.scrollBy(0,over);
}
async function loadOrders(){
  if(ordersLoading){ordersReloadQueued=true;return;}
  ordersLoading=true;
  try{
    var d=await api('/orders/list');
    try{CHINA=(await api('/china/routed')).routed||{};}catch(eChina){CHINA={};}
    if(d.sheet_url){var a=$('sheet-link');a.href=d.sheet_url;a.style.display='';}
    CAN_MANAGE_PAYMENTS=!!d.can_manage_payments;
    ALL_ORDERS=d.orders||[];
    ORDER_CAP=(d.limit&&ALL_ORDERS.length>=d.limit)?d.limit:0;
    orderRows={};ALL_ORDERS.forEach(function(o){orderRows[o.id]=o;});
    drawOrders();
  }catch(e){$('list').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}
  finally{
    ordersLoading=false;
    if(ordersReloadQueued){ordersReloadQueued=false;loadOrders();}
  }
}
/* Redrawing reads orderQuery, so a background refresh keeps the filter the
   person is looking at instead of dumping them back to the whole list. */
function drawOrders(){
    var rows=ALL_ORDERS.filter(matchesOrder);
    /* The list redraws every 30 seconds. A card someone opened stays open
       through that, or the order they are reading would shut by itself. */
    var wasOpen={};
    $('list').querySelectorAll('tr.open[data-oid]').forEach(function(r){wasOpen[r.dataset.oid]=1;});
    setCount($('ocount'),rows.length,ALL_ORDERS.length,ORDER_CAP,'order');
    var unrouted=ALL_ORDERS.filter(needsRouting), chip=$('oroute');
    if(chip){
      chip.hidden=!unrouted.length&&!routeOnly;
      var oldest=unrouted.reduce(function(m,o){return Math.max(m,daysOld(o.received_at));},0);
      chip.textContent='Needs routing \u00b7 '+unrouted.length+(oldest?' \u00b7 oldest '+oldest+'d':'');
      chip.setAttribute('aria-pressed',routeOnly?'true':'false');
    }
    if(!ALL_ORDERS.length){$('list').innerHTML='<div class="empty">No orders yet — the first one you save shows up here.</div>';return;}
    if(!rows.length){$('list').innerHTML='<div class="empty">No order matches “'+esc(orderQuery)+'” — try a shorter piece of the name, or the phone number.</div>';return;}
    $('list').innerHTML='<table class="dt ot"><colgroup><col class="c-photo"><col class="c-order"><col>'+
      '<col class="c-cust"><col class="c-pay"><col class="c-prog"><col class="c-act"></colgroup><thead><tr>'+
      '<th></th><th>Order</th><th>Product</th><th>Customer</th><th>Payment</th><th>Progress</th>'+
      '<th></th></tr></thead><tbody>'+
      rows.map(function(o){
        var st=String(o.status||'pending'), spec=optsOf(o), sent=!!Number(o.supplier_visible);
        var cancelled=st==='cancelled', effectiveSent=sent&&!cancelled;
        var canRemove=effectiveSent&&st==='pending'&&!o.shipment_id&&!o.bill_id;
        var editLocked=isEditLocked(o);   // same paid-unless-website rule the server applies to both edit and delete
        var receiptLocked=hasCustomerReceipts(o)&&!o.shopify_order_id;
        var qty=Number(o.quantity||1), place=[o.city,o.pincode].filter(Boolean).join(' ');
        var street=[String(o.address||'').replace(/[\s,]+$/,''),o.state].filter(Boolean).join(', ');
        var isOpen=!!wasOpen[o.id], isFocus=FOCUS_ID===o.id;
        return '<tr data-oid="'+o.id+'"'+(o.shopify_order_id?' data-shopify="1"':'')+
          (isOpen||isFocus?' class="'+(isOpen?'open':'')+(isFocus?' o-focus':'')+'"':'')+'>'+
          '<td data-l="Photos">'+photoCell(o)+'</td>'+
          '<td data-l="Order" class="o-id"><span class="o-no">#'+orderNo(o)+'</span>'+
            (o.shopify_name?'<span class="o-shop" title="Shopify order number">Shopify '+esc(o.shopify_name)+'</span>':'')+
            '<span class="o-date" title="'+esc(when(o.received_at))+' UTC">'+esc(whenIST(o.received_at))+'</span>'+
            (o.ref_code?'<div class="o-sub">was '+esc(o.ref_code)+'</div>':'')+
            (o.source&&!o.shopify_name?'<div><span class="pill">'+esc(o.source)+'</span></div>':'')+
            (o.from_chat?'<div><span class="pill chat'+(o.from_chat.by==='name'?' guess':'')+'" title="'+
              esc((o.from_chat.by==='name'?'Matched to an Instagram chat by name':'Matched to an Instagram chat by phone')+
              (o.from_chat.ig?' (@'+o.from_chat.ig+')':''))+'">From chat'+(o.from_chat.by==='name'?'?':'')+'</span></div>':'')+
            routeFlag(o)+'</td>'+
          '<td data-l="Product"><div class="o-prod">'+esc(o.product||'')+'</div>'+
            (qty>1?'<span class="pill qty">Qty '+qty+'</span>':'')+
            (spec?'<div class="o-opts">'+esc(spec)+'</div>':'')+
            (o.notes?'<div class="o-sub o-notes">'+esc(o.notes)+'</div>':'')+'</td>'+
          '<td data-l="Customer"><div class="o-strong">'+esc(cleanName(o.customer_name))+
            (o.is_stock?' <span class="pill stock">stock</span>':'')+'</div>'+
            (o.customer_phone?'<div class="o-sub">'+esc(o.customer_phone)+'</div>':'')+
            (place?'<div class="o-sub">'+esc(place)+'</div>':'')+
            (o.customer_email||street?'<div class="o-sub o-more">'+esc(o.customer_email||'')+
              (o.customer_email&&street?'<br>':'')+esc(street)+'</div>':'')+'</td>'+
          '<td data-l="Payment">'+paymentCell(o)+'</td>'+
          '<td data-l="Progress">'+
            '<div class="o-step" data-k="Status"><select class="pill-select '+stClass(st)+'" aria-label="Status for order '+esc(orderNo(o))+'" data-id="'+o.id+'" data-was="'+esc(st)+'">'+
            STATUSES_LIST.map(function(s){return '<option value="'+esc(s)+'"'+(s===st?' selected':'')+'>'+esc(stLabel(s))+'</option>';}).join('')+
            '</select></div>'+
            '<div class="o-step" data-k="Supplier">'+(CHINA[o.id]&&!sent
            ?'<a class="btn sm supplier-toggle sent" href="/ops/china.html#'+esc(CHINA[o.id].code)+'" title="Open the China order">China '+esc(CHINA[o.id].code)+'</a>'
            :'<button class="btn sm supplier-toggle'+(effectiveSent?' sent':'')+
            '" data-supplier="'+o.id+'" data-on="'+(sent?'1':'0')+'"'+
            (cancelled?' disabled title="Cancelled orders stay out of the supplier queue"':
             (sent&&!canRemove?' disabled title="Already in progress, shipped, or billed"':''))+'>'+
            (cancelled?'Not sent':(sent?'With Hannan':'Send to Hannan'))+'</button>'+
            (!sent&&!cancelled&&st==='pending'?' <button class="btn sm china-send" data-china="'+o.id+'" title="Add this order to a China order">Send to China</button>':''))+'</div>'+
            '<div class="o-step o-ship" data-k="Shipping">'+shippingCell(o)+'</div></td>'+
          '<td data-l="Actions"><div class="rowacts">'+
            '<button class="rowmore" data-more="'+o.id+'" aria-expanded="'+(isOpen?'true':'false')+'">'+
              (isOpen?'Less':'More')+'</button>'+
            '<button class="rowedit" data-photo-manage="'+o.id+'" title="Manage order images">Images</button>'+
            '<button class="rowedit" data-edit="'+o.id+'"'+
              (editLocked?' disabled title="Paid orders are locked"':' title="Edit order #'+orderNo(o)+'"')+
              '>Edit</button>'+
            '<button class="rowdel" data-del="'+o.id+'" data-no="'+orderNo(o)+'"'+
              (editLocked||receiptLocked?' disabled title="Orders with recorded payment cannot be deleted" aria-label="Orders with recorded payment cannot be deleted"':
                (o.shopify_order_id
                  ?' title="Remove order #'+orderNo(o)+'" aria-label="Remove order '+orderNo(o)+'"'
                  :' title="Delete order #'+orderNo(o)+'" aria-label="Delete order '+orderNo(o)+'"'))+
              '>&times;</button></div></td>'+
        '</tr>';
      }).join('')+'</tbody></table>';
    $('list').querySelectorAll('.rowedit').forEach(function(b){
      if(b.dataset.edit)b.onclick=function(){if(!b.disabled)openOrderEdit(+b.dataset.edit);};
    });
    $('list').querySelectorAll('[data-more]').forEach(function(b){
      b.onclick=function(){
        var open=b.closest('tr').classList.toggle('open');
        b.textContent=open?'Less':'More';
        b.setAttribute('aria-expanded',open?'true':'false');
      };
    });
    $('list').querySelectorAll('[data-photo-manage]').forEach(function(b){
      b.onclick=function(){openPhotoManager(+b.dataset.photoManage);};
    });
    $('list').querySelectorAll('[data-pay]').forEach(function(b){
      b.onclick=function(){openPayment(+b.dataset.pay);};
    });
    $('list').querySelectorAll('[data-ship]').forEach(function(b){
      b.onclick=function(){openShipping(+b.dataset.ship);};
    });
    observeShippingBadges();
    $('list').querySelectorAll('.rowdel').forEach(function(b){
      b.onclick=async function(){
        if(b.disabled)return;
        var id=b.dataset.del, no=b.dataset.no||id;
        var row=b.closest('tr');
        var who=row.querySelector('.o-strong');
        var fromWebsite=row.dataset.shopify==='1';
        var msg=fromWebsite
          ? 'Remove order #'+no+(who?' ('+who.textContent+')':'')+' from Labs OS?\n\n'+
            'Its Shopify order is untouched — this only removes it from here, and you '+
            'can undo it right after.'
          : 'Delete order #'+no+(who?' ('+who.textContent+')':'')+
            '?\n\nThis removes the order, its photos and its history for good, '+
            'and updates that customer\'s totals. It can\'t be undone.';
        if(!confirm(msg))return;
        b.disabled=true;
        try{
          var d=await jpost('/orders/delete',{id:+id});
          row.style.transition='opacity .18s';row.style.opacity='0';
          setTimeout(function(){row.remove();},180);
          loaded={};
          if(d.hidden){
            toast('Order #'+no+' removed from Labs OS',{label:'Undo',onClick:async function(){
              try{await jpost('/orders/unhide',{id:+id});loaded={};loadOrders();toast('Order #'+no+' restored');}
              catch(e){toast(e.message);}
            }});
          }else{
            toast('Order #'+no+' deleted'+
              (d.customer_orders_left===0?' — that customer had no other orders, so they were removed too':''));
          }
        }catch(e){b.disabled=false;toast(e.message);}
      };
    });
    $('list').querySelectorAll('.pill-select').forEach(function(sel){
      sel.onchange=async function(){
        var id=sel.dataset.id, was=sel.dataset.was, next=sel.value;
        sel.disabled=true;
        try{
          await jpost('/orders/update',{id:+id,status:next});
          sel.className='pill-select '+stClass(next);
          sel.dataset.was=next;
          toast('Order → '+stLabel(next));
          await loadOrders();
        }catch(e){
          // A committed build refuses to move backward by default — that's
          // the point. resettable:true means nothing financial (shipment,
          // bill) is attached, so an explicit, confirmed override is safe;
          // resettable is absent/false for anything sturdier, and this just
          // reports the refusal like normal.
          if(e.data&&e.data.resettable&&confirm(
              e.message+'\n\nForce it to "'+stLabel(next)+'" anyway? This is logged on '+
              'the order\'s timeline as a manual reset.')){
            try{
              await jpost('/orders/update',{id:+id,status:next,force_status:true});
              sel.className='pill-select '+stClass(next);
              sel.dataset.was=next;
              toast('Order reset → '+stLabel(next));
              await loadOrders();
              sel.disabled=false;
              return;
            }catch(e2){sel.value=was;toast(e2.message);sel.disabled=false;return;}
          }
          sel.value=was;toast(e.message);
        }
        sel.disabled=false;
      };
    });
    $('list').querySelectorAll('.china-send').forEach(function(b){
      b.onclick=async function(){
        b.disabled=true;
        try{
          var code=await sendToChina(+b.dataset.china);
          toast('Added to China order '+code+'. Open it to fill in the details and send.');
          await loadOrders();
        }catch(e){b.disabled=false;toast(e.message);}
      };
    });
    $('list').querySelectorAll('button.supplier-toggle').forEach(function(b){
      b.onclick=async function(){
        var id=+b.dataset.supplier, sent=b.dataset.on==='1', next=sent?0:1;
        if(sent&&!confirm('Take this pending order back from Hannan?'))return;
        b.disabled=true;
        try{
          await jpost('/orders/update',{id:id,supplier_visible:next});
          toast(next?'Order sent to Hannan':'Order taken back from Hannan');
          await loadOrders();
        }catch(e){b.disabled=false;toast(e.message);}
      };
    });
}

/* ---------------- customers ---------------- */
var ALL_CUSTOMERS=[], custQuery='';
function matchesCust(c){
  return !custQuery||hayHas(hayOf(c,[c.name,c.phone,c.email,c.city,c.state,
    c.pincode,c.tags]),custQuery);
}
async function loadCustomers(){
  try{
    var d=await api('/customers/list');
    ALL_CUSTOMERS=d.customers||[];
    drawCustomers();
  }catch(e){$('clist').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}
}
function drawCustomers(){
    var rows=ALL_CUSTOMERS.filter(matchesCust);
    setCount($('ccount'),rows.length,ALL_CUSTOMERS.length,0,'customer');
    if(!ALL_CUSTOMERS.length){$('clist').innerHTML='<div class="empty">No customers yet — they build up as you log orders.</div>';return;}
    if(!rows.length){$('clist').innerHTML='<div class="empty">No customer matches “'+esc(custQuery)+'”.</div>';return;}
    $('clist').innerHTML='<table class="dt"><thead><tr>'+
      '<th>Customer</th><th>Where</th><th>Orders</th><th>Spent</th><th>Avg</th>'+
      '<th>First</th><th>Last</th><th>Tags</th></tr></thead><tbody>'+
      rows.map(function(c){
        return '<tr>'+
          '<td data-l="Customer"><div class="o-strong">'+esc(c.name||'')+'</div>'+
            (c.phone?'<div class="o-sub">'+esc(c.phone)+'</div>':'')+
            (c.email?'<div class="o-sub">'+esc(c.email)+'</div>':'')+'</td>'+
          '<td data-l="Where"><div class="o-sub">'+esc([c.city,c.state].filter(Boolean).join(', '))+
            (c.pincode?' '+esc(c.pincode):'')+'</div></td>'+
          '<td data-l="Orders" class="o-num">'+(c.orders_count||0)+'</td>'+
          '<td data-l="Spent" class="o-num o-strong">'+esc(money(c.total_spent))+'</td>'+
          '<td data-l="Avg" class="o-num">'+esc(money(c.avg_order_value))+'</td>'+
          '<td data-l="First order" class="o-when">'+esc(when(c.first_order_at))+'</td>'+
          '<td data-l="Last order" class="o-when">'+esc(when(c.last_order_at))+'</td>'+
          '<td data-l="Tags">'+(c.tags?c.tags.split(',').map(function(t){
            t=t.trim();return t?'<span class="pill '+(t==='VIP'?'vip':'')+'">'+esc(t)+'</span> ':'';
          }).join(''):'')+'</td>'+
        '</tr>';
      }).join('')+'</tbody></table>';
}

/* ---------------- what's selling ---------------- */
function barBlock(title,rows){
  if(!rows||!rows.length)return '';
  var max=Math.max.apply(null,rows.map(function(r){return r.units;}));
  return '<div class="bars"><h3>'+esc(title)+'</h3>'+rows.map(function(r){
    return '<div class="bar"><span class="nm">'+esc(r.name)+'</span>'+
      '<span class="tr"><span class="fl" style="width:'+Math.max(4,Math.round(r.units/max*100))+'%"></span></span>'+
      '<span class="vl">'+r.units+'</span></div>';
  }).join('')+'</div>';
}
var sellData=[], sellSort={key:'units',dir:-1};
var SELL_COLS=[
  {key:'name',label:'Product'},{key:'units',label:'Units'},
  {key:'orders',label:'Orders'},{key:'revenue',label:'Revenue'},
  {key:'last_sold',label:'Last sold'}
];
function sellSorted(){
  var k=sellSort.key,dir=sellSort.dir;
  return sellData.slice().sort(function(a,b){
    var av=a[k]||(k==='name'||k==='last_sold'?'':0), bv=b[k]||(k==='name'||k==='last_sold'?'':0);
    if(k==='name'||k==='last_sold')return dir*String(av).localeCompare(String(bv));
    return dir*(av-bv);
  });
}
function renderProductsTable(){
  var box=$('prod-table');
  if(!sellData.length){
    box.innerHTML='<div class="empty">No orders yet. This fills in from the storefront and the order form together.</div>';
    return;
  }
  var rows=sellSorted();
  box.innerHTML='<div class="tbl-wrap"><table class="dt"><thead><tr>'+
    SELL_COLS.map(function(c){
      var on=c.key===sellSort.key, arr=on?(sellSort.dir===1?'&#8593;':'&#8595;'):'&#8597;';
      return '<th class="sortable'+(on?' on':'')+'" data-k="'+c.key+'">'+esc(c.label)+' <span class="arr">'+arr+'</span></th>';
    }).join('')+'</tr></thead><tbody>'+
    rows.map(function(r){
      return '<tr>'+
        '<td data-l="Product"><span class="pname" data-name="'+esc(r.name)+'" title="Click to rename">'+esc(r.name)+'</span></td>'+
        '<td data-l="Units" class="o-num">'+(r.units||0)+'</td>'+
        '<td data-l="Orders" class="o-num">'+(r.orders||0)+'</td>'+
        '<td data-l="Revenue" class="o-num">'+esc(money(r.revenue||0))+'</td>'+
        '<td data-l="Last sold" class="o-when">'+esc(when(r.last_sold))+'</td>'+
      '</tr>';
    }).join('')+'</tbody></table></div>';
  box.querySelectorAll('th.sortable').forEach(function(th){
    th.onclick=function(){
      var k=th.dataset.k;
      if(sellSort.key===k)sellSort.dir=-sellSort.dir; else sellSort={key:k,dir:(k==='name'?1:-1)};
      renderProductsTable();
    };
  });
  box.querySelectorAll('.pname').forEach(function(el){
    el.onclick=function(){
      var old=el.dataset.name;
      el.innerHTML='<input type="text" aria-label="Rename product '+esc(old)+'" value="'+esc(old)+'">';
      var inp=el.querySelector('input');inp.focus();inp.select();
      var done=false;
      function commit(){
        if(done)return;done=true;
        var val=inp.value.trim();
        if(!val||val===old){renderProductsTable();return;}
        jpost('/orders/items/relabel',{old:old,new:val}).then(function(r){
          toast('Renamed — '+r.updated+' line item'+(r.updated!==1?'s':'')+' updated');
          loadSelling();
        }).catch(function(e){toast(e.message);renderProductsTable();});
      }
      inp.addEventListener('blur',commit);
      inp.addEventListener('keydown',function(e){
        if(e.key==='Enter')commit();
        else if(e.key==='Escape'){done=true;renderProductsTable();}
      });
    };
  });
}
async function loadSelling(){
  try{
    var d=await api('/orders/meta');
    var t=d.totals||{}, ch=d.channels||{};
    var mix=(ch.website!=null)?' <small style="opacity:.6;font-weight:400">('+(ch.website||0)+' web · '+(ch.logged||0)+' logged)</small>':'';
    $('kpis').innerHTML=
      '<div class="kpi"><span>Orders</span><b>'+(t.orders||0)+'</b>'+mix+'</div>'+
      '<div class="kpi"><span>Revenue</span><b>'+esc(money(t.revenue||0))+'</b></div>'+
      '<div class="kpi"><span>Customers</span><b>'+(t.customers||0)+'</b></div>';
    sellData=d.top_products||[];
    var top6=sellData.slice(0,6).map(function(p){return {name:p.name,units:p.units};});
    var s=d.selling||{};
    var attrHtml=barBlock('Case style · logged orders',s.case_style)+
             barBlock('Dial colour · logged orders',s.dial_colour)+
             barBlock('Dial style · logged orders',s.dial_style)+
             barBlock('Movement · logged orders',s.movement);
    $('selling').innerHTML=(top6.length?barBlock('Top movers',top6):'')+
      '<div class="sellhead"><h3>Every product &middot; click a name to rename it, click a column to sort</h3></div>'+
      '<div id="prod-table"></div>'+attrHtml;
    renderProductsTable();
  }catch(e){$('selling').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}
}

/* ---------------- bulk add ----------------
   Backfill: one screenshot -> one build. Each photo uploads to the same temp
   store a single order uses; the order number from the WhatsApp caption is
   typed per row (captions don't travel with saved images), then the whole
   batch is created at once. Rows survive a failed upload so nothing typed is
   lost. */
var bulkRows=[], bulkSrc='';
/* Incremental, for the same reason as drawShots — but it matters more here,
   because this list takes 60 photos and every redraw used to destroy the
   order-number inputs too. Anyone typing a reference while an upload
   finished lost what they were typing and their cursor with it. Rows are
   built once and only their pending flag changes afterwards. */
function bulkDraw(){
  var box=$('bulk-rows');
  var seen={};
  bulkRows.forEach(function(r,idx){
    seen[r.key]=1;
    var el=box.querySelector('[data-k="'+r.key+'"]');
    if(!el){
      el=document.createElement('div');
      el.className='brow';
      el.setAttribute('data-k',r.key);
      el.innerHTML='<div class="bthumb"><img alt=""><span class="up">…</span></div>'+
        '<div class="bmid">'+
          '<input class="bref" data-f="ref" aria-label="Order number" placeholder="Order # (from the caption)" inputmode="numeric">'+
          '<input data-f="product" aria-label="Product" placeholder="Product (optional — photo is the spec)">'+
        '</div>'+
        '<button type="button" class="bretry" hidden>Retry</button>'+
        '<button class="brm" title="Remove" aria-label="Remove">&times;</button>';
      el.querySelector('img').src=r.url;
      el.querySelectorAll('input').forEach(function(inp){
        inp.value=r[inp.dataset.f]||'';
        inp.oninput=function(){ r[inp.dataset.f]=inp.value; };
      });
      el.querySelector('.brm').onclick=function(){
        bulkRows=bulkRows.filter(function(x){
          if(x.key===r.key&&x.url){ try{URL.revokeObjectURL(x.url);}catch(e){} }
          return x.key!==r.key;
        });
        bulkDraw();
      };
      el.querySelector('.bretry').onclick=function(){retryBulk(r);};
      box.appendChild(el);
    }
    var up=el.querySelector('.bthumb .up'), retry=el.querySelector('.bretry');
    up.style.display=r.path?'none':'';
    up.textContent=r.error?'Failed':'…';
    retry.hidden=!r.error;
    if(box.children[idx]!==el)box.insertBefore(el,box.children[idx]||null);
  });
  Array.prototype.slice.call(box.children).forEach(function(el){
    if(!seen[el.getAttribute('data-k')])el.remove();
  });
  $('bulk-actions').style.display=bulkRows.length?'':'none';
  var pend=bulkRows.filter(function(r){return !r.path;}).length;
  $('bulk-save').disabled=pend>0;
  $('bulk-save').innerHTML = pend>0
    ? 'Uploading '+pend+'…'
    : 'Add '+bulkRows.length+' build'+(bulkRows.length===1?'':'s');
}
async function uploadBulk(rec){
  rec.error='';bulkDraw();
  try{
    var fd=new FormData(); fd.append('image',rec.file,rec.file.name||('shot-'+Date.now()+'.jpg'));
    var d=await api('/upload',{method:'POST',body:fd});
    rec.path=d.path;
  }catch(err){
    rec.path=null;rec.error=err.message||'Upload failed';
    toast(rec.error);
  }
  bulkDraw();
}
function retryBulk(rec){if(rec.file)uploadBulk(rec);}
async function bulkAddFiles(files){
  var list=Array.prototype.slice.call(files||[]).filter(function(f){
    return f&&f.type&&f.type.indexOf('image/')===0;});
  for(var i=0;i<list.length;i++){
    if(bulkRows.length>=60){toast('60 at a time is the limit');break;}
    var f=list[i];
    var rec={key:String(Date.now())+'-'+i+'-'+Math.random().toString(36).slice(2,7),
             url:URL.createObjectURL(f),file:f,path:null,error:'',ref:'',product:''};
    bulkRows.push(rec);bulkDraw();
    await uploadBulk(rec);
  }
}
function drawBulkSources(){
  var list=(window.__sources||[]).slice();
  var host=$('bulk-srcs');
  host.innerHTML=list.map(function(s){
    return '<button type="button" class="src'+(s===bulkSrc?' on':'')+'" data-s="'+esc(s)+'">'+esc(s)+'</button>';
  }).join('');
  host.querySelectorAll('.src[data-s]').forEach(function(b){
    b.onclick=function(){ bulkSrc=(bulkSrc===b.dataset.s)?'':b.dataset.s; drawBulkSources(); };
  });
}
$('bulk-dz').onclick=function(){ $('bulk-file').click(); };
$('bulk-file').onchange=function(){ bulkAddFiles(this.files); this.value=''; };
['dragenter','dragover'].forEach(function(ev){
  $('bulk-dz').addEventListener(ev,function(e){e.preventDefault();$('bulk-dz').classList.add('over');});});
['dragleave','drop'].forEach(function(ev){
  $('bulk-dz').addEventListener(ev,function(e){e.preventDefault();$('bulk-dz').classList.remove('over');});});
$('bulk-dz').addEventListener('drop',function(e){ bulkAddFiles(e.dataTransfer&&e.dataTransfer.files); });
$('bulk-save').onclick=async function(){
  if(!bulkRows.length)return;
  if(bulkRows.filter(function(r){return !r.path;}).length){toast('A photo is still uploading');return;}
  var btn=$('bulk-save'); btn.disabled=true;
  var items=bulkRows.map(function(r){
    return {photo_path:r.path,ref_code:(r.ref||'').trim(),product:(r.product||'').trim()};
  });
  try{
    var d=await jpost('/orders/bulk',{source:bulkSrc,items:items});
    var n=(d.created||[]).length, bad=(d.failed||[]).length;
    $('bulk-result').innerHTML='<div class="bresult'+(bad?' warn':'')+'">'+
      '<b>'+n+' order'+(n===1?'':'s')+' logged.</b> Review them in Orders, then '+
      'send the chosen builds to the supplier.'+
      (bad?' '+bad+' row'+(bad===1?'':'s')+' couldn\'t be added.':'')+'</div>';
    var failures={};
    (d.failed||[]).forEach(function(f){failures[f.i]=f.error||'Could not add this row';});
    var keep=[];
    bulkRows.forEach(function(x,i){
      if(failures[i]!=null){
        x.path=null;x.error=failures[i];keep.push(x);
      }else if(x.url){try{URL.revokeObjectURL(x.url);}catch(e){}}
    });
    bulkRows=keep;bulkDraw();
    loaded={};
    toast(n+' order'+(n===1?'':'s')+' logged');
  }catch(e){ toast(e.message); }
  bulkDraw();
};

/* ---------------- boot ---------------- */
var STATUSES_LIST=Array.prototype.map.call($('f-status').options,function(o){return o.value;});
/* key -> label, read off the same <select> the server rendered, so the Orders
   tab shows "Ordered to supplier" while still sending the "ordered" key. */
var STAGE_LABELS={};
Array.prototype.forEach.call($('f-status').options,function(o){STAGE_LABELS[o.value]=o.textContent;});
function stLabel(s){return STAGE_LABELS[s]||s;}
function orderNo(o){return o.order_no||o.id;}
$('e-cancel').onclick=closeOrderEdit;
$('e-close').onclick=closeOrderEdit;
$('e-save').onclick=saveOrderEdit;
$('e-open-shipping').onclick=function(){
  var id=Number(this.dataset.orderId||$('e-id').value);
  if(closeOrderEdit())openShipping(id);
};
$('e-add-photo').onclick=function(){$('e-photo-input').click();};
$('e-photo-input').onchange=function(){
  editPhotoContext='order';
  addEditPhotos(Array.from(this.files||[])).catch(function(e){toast(e.message);});
  this.value='';
};
$('order-edit').querySelector('.omask').onclick=closeOrderEdit;
$('pm-cancel').onclick=closePhotoManager;
$('pm-close').onclick=closePhotoManager;
$('pm-save').onclick=savePhotoManager;
$('pm-add-photo').onclick=function(){$('pm-photo-input').click();};
$('pm-photo-input').onchange=function(){
  editPhotoContext='manager';
  addEditPhotos(Array.from(this.files||[])).catch(function(e){toast(e.message);});
  this.value='';
};
$('photo-edit').querySelector('.omask').onclick=closePhotoManager;
$('p-cancel').onclick=closePayment;
$('p-close').onclick=closePayment;
$('p-save').onclick=savePayment;
$('payment-edit').querySelector('.omask').onclick=closePayment;
$('p-total').oninput=function(){syncPaymentTotalHelp();syncPaymentPreview();};
['p-advance','p-balance'].forEach(function(id){$(id).oninput=syncPaymentPreview;});
$('p-total-reset').onclick=function(){
  if(paymentOpenCalculatedTotal===null)return;
  $('p-total').value=totalPaymentValue(paymentOpenCalculatedTotal);
  syncPaymentTotalHelp();syncPaymentPreview();$('p-total').focus();
};
$('p-fill').onclick=function(){
  var total=optionalPaymentInputPaise('p-total');
  if(total===null||!Number.isFinite(total)){toast('Enter the total sale amount first');return;}
  var advance=paymentInputPaise('p-advance');if(!Number.isFinite(advance))advance=0;
  $('p-balance').value=paymentValue(Math.max(total-advance,0));
  syncPaymentPreview();$('p-balance-account').focus();
};
$('ship-close').onclick=closeShipping;
$('ship-done').onclick=closeShipping;
$('ship-edit').querySelector('.omask').onclick=closeShipping;
$('ship-new-parcel').onclick=function(){showCreateParcel(false);};
$('pc-close').onclick=function(){resetCreateParcel();$('create-parcel').hidden=true;};
$('pc-cancel').onclick=function(){resetCreateParcel();$('create-parcel').hidden=true;};
$('pc-create').onclick=createParcel;
$('pc-pick-label').onclick=function(){$('pc-label').click();};
$('pc-label').onchange=function(){
  var f=this.files&&this.files[0];pendingCreateLabelFile=f||null;
  $('pc-label-name').textContent=f?f.name:'No PDF selected';
};
function syncCreateLabelHint(){
  var external=$('pc-route').value==='external_pickup';
  var active=parcelStatusNeedsLabel($('pc-status').value);
  $('pc-label-hint').textContent=external
    ?(active?'Required for an active external pickup parcel.':'Can be added later, before this external pickup parcel is marked Ready to pack.')
    :'Optional for Network 21 surface shipping.';
  $('pc-carrier').placeholder=external
    ?(active?'Required before ready':'Can be added before ready')
    :'Optional carrier note';
}
$('pc-route').onchange=syncCreateLabelHint;
$('pc-status').onchange=syncCreateLabelHint;
$('pc-partner-full').onchange=function(){syncFullPaid('pc','partner',this.checked);};
$('pc-carrier-full').onchange=function(){syncFullPaid('pc','carrier',this.checked);};
$('add-direct-cost').onclick=addDirectCost;
$('finalize-costs').onclick=toggleCostsFinalized;
document.addEventListener('keydown',function(e){
  if(e.key==='Escape'&&!$('order-edit').hidden)closeOrderEdit();
  if(e.key==='Escape'&&!$('photo-edit').hidden)closePhotoManager();
  if(e.key==='Escape'&&!$('payment-edit').hidden)closePayment();
  if(e.key==='Escape'&&!$('ship-edit').hidden)closeShipping();
  if(e.key==='Tab'&&!$('ship-edit').hidden){
    var focusable=Array.prototype.slice.call($('ship-edit').querySelectorAll(
      'button:not([disabled]),a[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled])'))
      .filter(function(el){return el.offsetParent!==null;});
    if(focusable.length){
      var first=focusable[0],last=focusable[focusable.length-1];
      if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}
      else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
      else if(focusable.indexOf(document.activeElement)<0){e.preventDefault();first.focus();}
    }
  }
});
(async function(){
  drawShots();drawAttrs();
  try{
    var m=await api('/orders/meta');
    window.__sources=m.sources||[];
    drawSources(m.sources||[]);
    attrLabels=(m.vocab&&m.vocab.labels)||{};
  }catch(e){window.__sources=[];drawSources([]);}
  /* Bulk add draws its chips once, when its tab is first opened. Opening it
     before this fetch landed left "Where did these come from?" sitting over
     an empty row for the rest of the session — redraw now that we have them. */
  drawBulkSources();
  try{
    var pd=await api('/orders/products');
    PRODUCTS=pd.products||[];
  }catch(e){}
})();
/* Keep supplier status and image changes visible without a manual reload,
   but never rebuild the table underneath an open editor. */
function refreshOrdersIfVisible(){
  if(!document.hidden&&$('pane-orders').classList.contains('on')&&
      $('order-edit').hidden&&$('photo-edit').hidden&&$('payment-edit').hidden&&$('ship-edit').hidden)loadOrders();
}
document.addEventListener('visibilitychange',refreshOrdersIfVisible);
setInterval(refreshOrdersIfVisible,30000);
/* The Orders list is what this page opens on, so it loads on arrival and not
   on the first tab click. A link can still ask for another tab by name:
   #new opens the blank form, which is where every "Log an order" link points.
   Intake has no tabs, so none of this runs there. */
var _nb=$('onew');
if(_nb)_nb.onclick=function(){
  var t=document.querySelector('.tab[data-p="new"]');
  if(t){t.click();window.scrollTo(0,0);}
};
(function(){
  var h=(location.hash||'').toLowerCase().slice(1);
  var t=/^(new|bulk|customers|selling)$/.test(h)
    ?document.querySelector('.tab[data-p="'+h+'"]'):null;
  if(t){t.click();return;}
  if(document.querySelector('.tab.on[data-p="orders"]')&&!loaded.orders){
    /* #order-<id> is what an order card on Home links to. */
    var m=/^order-([0-9]+)$/.exec(h);
    loaded.orders=1;
    loadOrders().then(function(){if(m)focusOrder(+m[1]);});
  }
})();
"""


def build():
    generated = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    status_opts = "".join(
        f'<option value="{k}">{STAGE_LABELS.get(k, k)}</option>' for k in STATUSES)
    header = hub_header("orders")
    tabs = """<div class="tabs">
      <button class="tab on" data-p="orders">Orders</button>
      <button class="tab" data-p="new">New order</button>
      <button class="tab" data-p="bulk">Bulk add</button>
      <button class="tab" data-p="customers">Customers</button>
      <button class="tab" data-p="selling">What's selling</button>
    </div>"""
    doc = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><title>Order form — Labs OS</title>
<style>{HUB_STYLE}{OF_CSS}</style></head>
<body>
<div class="wrap">
  {header}
  <main>
    <div class="page-head">
      <h1 class="page-title">Orders</h1>
      <p class="page-sub">Every order lands here first. Review it, then send only the orders that need building to the supplier.</p>
    </div>

    {tabs}

    <section class="pane" id="pane-new">
      <div class="of-card pastecard">
        <div class="paste-head">
          <svg viewBox="0 0 24 24"><rect x="8" y="3" width="8" height="4" rx="1"/><path d="M16 5h2a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h2"/><path d="M9 13h6M9 17h4"/></svg>
          <b>Paste customer details</b>
          <span style="flex:1"></span>
          <button class="btn sm" id="pull-clip"><svg viewBox="0 0 24 24"><path d="M8 5H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/><path d="M14 4h7v7"/><path d="M10 14L20 4"/></svg>Paste from clipboard</button>
          <button class="btn sm" id="clear-paste">Clear</button>
        </div>
        <textarea id="paste" aria-label="Paste customer details" placeholder="Name: Anurag Mavi&#10;Email: name@example.com&#10;Phone no: 98765 43210&#10;Address: Village Morna, Sector 168&#10;            Gautam Buddha Nagar&#10;            Uttar Pradesh&#10;Pincode: 201301"></textarea>
        <div class="caught" id="caught"></div>
      </div>

      <div class="of-card">
        <div id="warn"></div>
        <div class="of-legend">Reference photos</div>
        <div class="of-field">
          <div class="shots" id="shots"></div>
          <div class="dz" id="dz">
            <div class="dz-t">Add photos</div>
            <div class="dz-s">Tap to use the camera roll &middot; drag them here &middot; or press <span class="kbd">&#8984;V</span></div>
            <div class="dz-btns"><button type="button" class="btn sm" id="paste-img"><svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="12" cy="12" r="3"/></svg>Paste image from clipboard</button></div>
          </div>
          <input type="file" id="ph-file" accept="image/jpeg,image/png,image/webp" aria-label="Add reference photos" multiple>
        </div>

        <div class="of-sep"></div>
        <div class="of-legend">Customer</div>
        <div class="of-row">
          <div class="of-field"><div class="of-label"><label for="f-cust">Name <span class="req">*</span></label>
            <label class="stocktog" for="f-stock"><input type="checkbox" id="f-stock">for stock</label></div>
            <input id="f-cust" class="pin" autocomplete="off"></div>
          <div class="of-field"><label for="f-phone">Phone</label>
            <input id="f-phone" class="pin" inputmode="tel" autocomplete="off"></div>
        </div>
        <div class="of-field"><label for="f-email">Email</label>
          <input id="f-email" class="pin" inputmode="email" autocomplete="off"></div>
        <div class="of-field"><label for="f-address">Address</label>
          <textarea id="f-address" class="pin"></textarea></div>
        <div class="of-row3">
          <div class="of-field"><label for="f-city">City</label>
            <input id="f-city" class="pin" autocomplete="off"></div>
          <div class="of-field"><label for="f-state">State</label>
            <input id="f-state" class="pin" autocomplete="off"></div>
          <div class="of-field"><label for="f-pincode">Pincode</label>
            <input id="f-pincode" class="pin" inputmode="numeric" autocomplete="off"></div>
        </div>

        <div class="of-sep"></div>
        <div class="of-legend">Order</div>
        <div class="of-field"><label>Where did it come from?</label>
          <div class="srcs" id="srcs"></div></div>
        <div class="of-field"><label for="f-product">Product <span class="req">*</span></label>
          <div class="combo-wrap">
            <input id="f-product" class="pin" placeholder="e.g. datejust arabic light blue dial 36mm NH35" autocomplete="off" role="combobox" aria-autocomplete="list" aria-controls="prod-list" aria-expanded="false">
            <div class="combo-list" id="prod-list" hidden></div>
          </div>
          <div class="attrs" id="attrs"></div>
          <div class="attr-hint" id="attr-hint">Case style, dial colour, movement and size are picked out of what you type — they drive the What's selling tab. Start typing to see what's sold before.</div></div>
        <div class="of-row3">
          <div class="of-field"><label for="f-qty">Qty</label>
            <input id="f-qty" class="pin" type="number" min="1" step="1" value="1"></div>
          <div class="of-field"><label for="f-price">Price</label>
            <div class="price-wrap"><span>&#8377;</span><input id="f-price" class="pin" type="number" step="0.01" min="0" placeholder="0.00"></div></div>
          <div class="of-field"><label for="f-status">Status</label>
            <select id="f-status" class="pin">{status_opts}</select></div>
        </div>
        <div class="of-field"><label for="f-notes">Notes</label>
          <textarea id="f-notes" class="pin" placeholder="Sizing, deadline, anything to remember…"></textarea></div>

        <button class="btn primary" id="save" disabled>Save order</button>
        <button class="btn" id="mklink" disabled>Customer link</button>
        <div class="savehint">or press <span class="kbd">&#8984;</span> + <span class="kbd">Enter</span>
          &nbsp;&middot;&nbsp; Customer link sends a one-use page where the buyer
          fills their own address and the order logs itself</div>
      </div>
    </section>

    <section class="pane" id="pane-bulk">
      <div class="of-card">
        <div class="of-legend">Backfill orders from photos</div>
        <p class="o-sub" style="margin:0 0 13px;line-height:1.5">Drop a batch of watch
          screenshots — each becomes an order in the log. Add the original order number
          per photo, review the batch in Orders, then send only the chosen builds to the
          supplier. No customer or price is required at this stage.</p>
        <div class="dz" id="bulk-dz">
          <div class="dz-t">Add screenshots</div>
          <div class="dz-s">Tap to pick from your photos &middot; or drag them here</div>
        </div>
        <input type="file" id="bulk-file" accept="image/jpeg,image/png,image/webp" aria-label="Add order screenshots" multiple>
        <div id="bulk-rows" style="margin-top:14px"></div>
        <div id="bulk-actions" style="display:none;margin-top:6px">
          <div class="of-field"><label>Where did these come from?</label>
            <div class="srcs" id="bulk-srcs"></div></div>
          <button class="btn primary" id="bulk-save">Add builds</button>
          <div class="savehint">Photos upload as you add them; nothing is saved until you tap the button.</div>
        </div>
        <div id="bulk-result"></div>
      </div>
    </section>

    <section class="pane on" id="pane-orders">
      <div class="of-card">
        <div class="sec-head"><h2>Recent orders</h2><span class="sp"></span>
          <button class="newbtn" id="onew" type="button">+ New order</button>
          <span class="brk"></span>
          <button class="routechip" id="oroute" hidden aria-pressed="false"></button>
          <span class="tcount" id="ocount"></span>
          <a id="sheet-link" href="#" target="_blank" rel="noopener" style="display:none">Open the sheet &#8599;</a></div>
        <input id="osearch" class="tsearch" type="search" autocomplete="off" spellcheck="false"
               placeholder="Search name, phone, city, product, order #" aria-label="Search orders"
               aria-controls="list">
        <div class="tbl-wrap"><div id="list"><div class="empty">Loading…</div></div></div>
      </div>
    </section>

    <section class="pane" id="pane-customers">
      <div class="of-card">
        <div class="sec-head"><h2>Customers</h2><span class="sp"></span>
          <span class="tcount" id="ccount"></span>
          <span class="o-sub">Built from your orders &middot; repeat and VIP tag themselves</span></div>
        <input id="csearch" class="tsearch" type="search" autocomplete="off" spellcheck="false"
               placeholder="Search name, phone, email, city, tag" aria-label="Search customers"
               aria-controls="clist">
        <div class="tbl-wrap"><div id="clist"><div class="empty">Loading…</div></div></div>
      </div>
    </section>

    <section class="pane" id="pane-selling">
      <div class="kpis" id="kpis"></div>
      <div class="of-card"><div id="selling"><div class="empty">Loading…</div></div></div>
    </section>

    {hub_footer()}
  </main>
</div>

<div id="order-edit" class="omodal" hidden>
  <div class="omask"></div>
  <section class="odialog" role="dialog" aria-modal="true" aria-labelledby="e-title">
    <div class="oedit-head">
      <div><h2 id="e-title">Edit order</h2>
        <p>Payment locks these details only when the order is marked Paid.</p></div>
      <span class="sp"></span>
      <button class="oedit-close" id="e-close" aria-label="Close">&times;</button>
    </div>
    <input type="hidden" id="e-id">
    <div class="of-legend">Customer</div>
    <div class="of-row">
      <div class="of-field"><label for="e-cust">Name</label><input id="e-cust" class="pin"></div>
      <div class="of-field"><label for="e-phone">Phone</label><input id="e-phone" class="pin" inputmode="tel"></div>
    </div>
    <div class="of-field"><label for="e-email">Email</label><input id="e-email" class="pin" inputmode="email"></div>
    <div class="of-field"><label for="e-address">Address</label><textarea id="e-address" class="pin"></textarea></div>
    <div class="of-row3">
      <div class="of-field"><label for="e-city">City</label><input id="e-city" class="pin"></div>
      <div class="of-field"><label for="e-state">State</label><input id="e-state" class="pin"></div>
      <div class="of-field"><label for="e-pin">Pincode</label><input id="e-pin" class="pin" inputmode="numeric"></div>
    </div>
    <div class="of-sep"></div>
    <div class="of-legend">Order</div>
    <div class="of-row">
      <div class="of-field"><label for="e-source">Source</label><input id="e-source" class="pin"></div>
      <div class="of-field"><label for="e-product">Product <span class="req">*</span></label>
        <input id="e-product" class="pin"></div>
    </div>
    <div class="of-row3">
      <div class="of-field"><label for="e-qty">Qty</label>
        <input id="e-qty" class="pin" type="number" min="1" max="1000" step="1"></div>
      <div class="of-field"><label for="e-price">Price</label>
        <div class="price-wrap"><span>&#8377;</span>
          <input id="e-price" class="pin" type="number" min="0" step="0.01"></div></div>
      <div class="of-field"><label>Stock build</label>
        <label class="checkline" for="e-stock"><input id="e-stock" type="checkbox">Made for stock</label></div>
    </div>
    <div class="of-field"><label for="e-notes">Notes</label><textarea id="e-notes" class="pin"></textarea></div>
    <div class="of-field"><label>Reference images</label>
      <div class="shots" id="e-shots"></div>
      <button class="btn" type="button" id="e-add-photo">+ Add image</button>
      <input id="e-photo-input" type="file" accept="image/jpeg,image/png,image/webp" aria-label="Add reference images" multiple>
    </div>
    <div class="of-sep"></div>
    <div class="of-legend">Build details</div>
    <div class="of-row3">
      <div class="of-field"><label for="e-case">Case style</label><input id="e-case" class="pin"></div>
      <div class="of-field"><label for="e-dial-colour">Dial colour</label><input id="e-dial-colour" class="pin"></div>
      <div class="of-field"><label for="e-dial-style">Dial style</label><input id="e-dial-style" class="pin"></div>
      <div class="of-field"><label for="e-case-colour">Case colour</label><input id="e-case-colour" class="pin"></div>
      <div class="of-field"><label for="e-movement">Movement</label><input id="e-movement" class="pin"></div>
      <div class="of-field"><label for="e-size">Size</label><input id="e-size" class="pin"></div>
    </div>
    <div class="of-sep"></div>
    <div class="of-legend">Outbound shipping</div>
    <div class="shipping-link">
      <div><b>Ready for shipping partner</b>
        <span id="e-shipping-summary">Customer parcels are separate from the build-supplier stage.</span></div>
      <button type="button" class="btn" id="e-open-shipping">Manage parcels &amp; costs</button>
    </div>
    <div class="oedit-actions">
      <button class="btn" id="e-cancel">Cancel</button>
      <button class="btn primary" id="e-save">Save changes</button>
    </div>
  </section>
</div>

<div id="photo-edit" class="omodal" hidden>
  <div class="omask"></div>
  <section class="odialog pay-dialog" role="dialog" aria-modal="true" aria-labelledby="pm-title">
    <div class="oedit-head">
      <div><h2 id="pm-title">Order images</h2>
        <p>The first image is the supplier reference. Changes appear in the supplier queue automatically.</p></div>
      <span class="sp"></span>
      <button class="oedit-close" id="pm-close" aria-label="Close">&times;</button>
    </div>
    <input type="hidden" id="pm-id">
    <div class="of-field"><label>Reference images</label>
      <div class="shots" id="pm-shots"></div>
      <button class="btn" type="button" id="pm-add-photo">+ Add image</button>
      <input id="pm-photo-input" type="file" accept="image/jpeg,image/png,image/webp"
        aria-label="Add reference images" multiple>
    </div>
    <div class="oedit-actions">
      <button class="btn" id="pm-cancel">Cancel</button>
      <button class="btn primary" id="pm-save">Save images</button>
    </div>
  </section>
</div>

<div id="payment-edit" class="omodal" hidden>
  <div class="omask"></div>
  <section class="odialog pay-dialog" role="dialog" aria-modal="true" aria-labelledby="p-title">
    <div class="oedit-head">
      <div><h2 id="p-title">Payment</h2>
        <p>Record customer money received. Supplier bills remain separate.</p></div>
      <span class="sp"></span>
      <button class="oedit-close" id="p-close" aria-label="Close">&times;</button>
    </div>
    <input type="hidden" id="p-id">
    <div class="pay-sale-total">
      <div class="of-field"><label for="p-total">Total sale amount</label>
        <div class="price-wrap"><span>&#8377;</span>
          <input id="p-total" class="pin" type="number" min="0" step="0.01"
            inputmode="decimal" placeholder="0.00"></div>
        <div class="pay-total-help"><span id="p-total-help">Final selling amount for this order</span>
          <button type="button" class="pay-total-reset" id="p-total-reset" hidden>Use calculated total</button></div>
      </div>
    </div>
    <div class="pay-stage">
      <div class="pay-stage-head">Advance received</div>
      <div class="of-row">
        <div class="of-field"><label for="p-advance">Amount</label>
          <div class="price-wrap"><span>&#8377;</span>
            <input id="p-advance" class="pin" type="number" min="0" step="0.01"></div></div>
        <div class="of-field"><label for="p-advance-account">Received in account</label>
          <select id="p-advance-account" class="pin">
            <option value="">Select account</option><option>SM</option><option>MK</option>
            <option>TL</option><option>TM</option>
          </select></div>
      </div>
    </div>
    <div class="pay-stage">
      <div class="pay-stage-head">Remaining payment received</div>
      <div class="of-row">
        <div class="of-field"><label for="p-balance">Amount</label>
          <div class="price-wrap"><span>&#8377;</span>
            <input id="p-balance" class="pin" type="number" min="0" step="0.01"></div></div>
        <div class="of-field"><label for="p-balance-account">Received in account</label>
          <select id="p-balance-account" class="pin">
            <option value="">Select account</option><option>SM</option><option>MK</option>
            <option>TL</option><option>TM</option>
          </select></div>
      </div>
      <button type="button" class="pay-fill" id="p-fill">Fill remaining amount</button>
    </div>
    <div class="pay-totals" aria-live="polite">
      <div><span>Total received</span><b id="p-received">&#8377;0</b></div>
      <div class="due" id="p-due-row"><span id="p-due-label">Balance due</span><b id="p-due">&#8377;0</b></div>
      <div class="over" id="p-over-row" hidden><span>Overpaid</span><b id="p-over">&#8377;0</b></div>
    </div>
    <p class="pay-shopify" id="p-shopify"></p>
    <div class="oedit-actions">
      <button class="btn" id="p-cancel">Cancel</button>
      <button class="btn primary" id="p-save">Save payment</button>
    </div>
  </section>
</div>

<div id="ship-edit" class="omodal" hidden>
  <div class="omask"></div>
  <section class="odialog ship-dialog" role="dialog" aria-modal="true" aria-labelledby="ship-title">
    <div class="oedit-head">
      <div><h2 id="ship-title">Shipping &amp; costs</h2>
        <p>Customer delivery is separate from the watch build and its supplier shipment.</p></div>
      <span class="sp"></span>
      <button class="oedit-close" id="ship-close" aria-label="Close">&times;</button>
    </div>
    <input type="hidden" id="ship-order-id">
    <div id="ship-action-error" class="ship-error" role="alert" hidden></div>
    <div id="ship-content"><div class="empty">Loading outbound shipping…</div></div>
    <div id="ship-workspace" hidden>
      <div class="ship-intro">
        <div><b>Ready for shipping partner</b>
          <p>Use this only after the watch is ready to leave. “Ready to pack” queues the parcel for the partner Sheet; it does not change the build-supplier stage.</p>
          <div class="ship-sync" id="ship-sync">Checking Network 21 Sheet sync…</div></div>
        <span class="sp"></span>
        <span class="ship-state" id="ship-ready-state">No parcel</span>
        <button type="button" class="btn sm" id="ship-ready-action">Create ready parcel</button>
      </div>
      <div class="ship-untracked" id="ship-untracked" hidden>
        <b>Not tracked before shipping launch.</b> Historical numbers are intentionally blank. Tracking starts only when a new parcel or direct cost is added.
      </div>
      <div class="ship-metrics" id="ship-summary" hidden></div>

      <section class="ship-section" id="ship-parcels-section">
        <div class="ship-section-head"><h3>Customer parcels</h3><span class="o-sub" id="ship-parcel-count">0 parcels</span><span class="sp"></span>
          <button type="button" class="btn sm" id="ship-new-parcel">+ New parcel</button></div>
        <div id="ship-parcels"></div>
        <div class="create-parcel" id="create-parcel" hidden>
          <div class="parcel-head"><div><b>Create parcel</b>
            <div class="linked-orders">Multiple parcels for one order are added manually. A parcel may link several orders only when they share the same delivery destination.</div></div><span class="sp"></span>
            <button type="button" class="oedit-close" id="pc-close" aria-label="Close new parcel">&times;</button></div>
          <div class="parcel-grid">
            <div class="of-field"><label for="pc-orders">Linked orders (#number or id:123)</label>
              <input id="pc-orders" class="pin" placeholder="#1042, #1043 or id:123">
              <div class="attr-hint">All linked orders must have the same customer delivery destination. Mixed destinations will be rejected.</div></div>
            <div class="of-field"><label for="pc-tag">Physical name tag</label><input id="pc-tag" class="pin" placeholder="Customer or parcel name tag"></div>
            <div class="of-field"><label for="pc-status">Parcel status</label><select id="pc-status" class="pin"></select></div>
            <div class="of-field"><label for="pc-route">Route</label><select id="pc-route" class="pin"></select></div>
            <div class="of-field"><label for="pc-carrier">Carrier</label><input id="pc-carrier" class="pin" placeholder="Required for external pickup"></div>
            <div class="of-field"><label for="pc-tracking">Tracking ID</label><input id="pc-tracking" class="pin"></div>
            <div class="of-field span3"><label for="pc-note">Partner note</label><textarea id="pc-note" class="pin" placeholder="Packing or exception note"></textarea></div>
            <div class="of-field span3"><label for="pc-label">Shipping-label PDF</label>
              <div class="label-line"><button type="button" class="btn sm" id="pc-pick-label">Choose PDF</button><span class="label-name" id="pc-label-name">No PDF selected</span>
                <input id="pc-label" type="file" accept="application/pdf,.pdf"></div>
              <div class="attr-hint" id="pc-label-hint">Optional for Network 21 surface. External carrier pickup requires its label PDF before Ready to pack.</div></div>
          </div>
          <div class="parcel-costs" id="pc-private" hidden>
            <div class="of-legend">Shipping costs</div>
            <div class="parcel-grid">
              <div class="of-field"><label for="pc-partner-cost">Network 21 packing / surface cost</label><div class="price-wrap"><span>&#8377;</span><input id="pc-partner-cost" class="pin" type="number" min="0" step="0.01"></div></div>
              <div class="of-field"><label for="pc-partner-paid">Network 21 amount paid</label><div class="price-wrap"><span>&#8377;</span><input id="pc-partner-paid" class="pin" type="number" min="0" step="0.01"></div><div class="paidline"><label><input id="pc-partner-full" type="checkbox"> Paid in full</label></div></div>
              <div class="of-field"><label for="pc-carrier-cost">External carrier / label cost</label><div class="price-wrap"><span>&#8377;</span><input id="pc-carrier-cost" class="pin" type="number" min="0" step="0.01"></div></div>
              <div class="of-field"><label for="pc-carrier-paid">Carrier amount paid</label><div class="price-wrap"><span>&#8377;</span><input id="pc-carrier-paid" class="pin" type="number" min="0" step="0.01"></div><div class="paidline"><label><input id="pc-carrier-full" type="checkbox"> Paid in full</label></div></div>
              <div class="of-field span3"><div class="o-sub">External pickup can include both Network 21 packaging and external carrier costs. Both count toward profit.</div></div>
            </div>
          </div>
          <div class="parcel-actions"><button type="button" class="btn" id="pc-cancel">Cancel</button><button type="button" class="btn primary" id="pc-create" style="width:auto;margin:0;padding:10px 15px;font-size:13.5px">Create parcel</button></div>
        </div>
      </section>

      <section class="ship-section" id="ship-costs-section" hidden>
        <div class="ship-section-head"><h3>Additional direct costs</h3><span class="o-sub" id="costs-finalized-note">Estimated until complete</span><span class="sp"></span>
          <button type="button" class="btn sm" id="finalize-costs">Mark costs complete</button></div>
        <div id="ship-cost-list"></div>
        <div class="cost-card">
          <div class="of-field"><label for="new-cost-type">Cost type</label><select id="new-cost-type" class="pin"></select></div>
          <div class="of-field"><label for="new-cost-desc">Description</label><input id="new-cost-desc" class="pin" placeholder="Optional detail"></div>
          <div class="of-field"><label for="new-cost-incurred">Incurred</label><div class="price-wrap"><span>&#8377;</span><input id="new-cost-incurred" class="pin" type="number" min="0" step="0.01"></div></div>
          <div class="of-field"><label for="new-cost-paid">Paid</label><div class="price-wrap"><span>&#8377;</span><input id="new-cost-paid" class="pin" type="number" min="0" step="0.01"></div></div>
          <button type="button" class="btn sm" id="add-direct-cost">Add cost</button>
        </div>
      </section>
      <div class="oedit-actions"><button type="button" class="btn" id="ship-done">Done</button></div>
    </div>
  </section>
</div>

<div id="toast" class="toast" role="status" aria-live="polite"></div>
<script>{OF_JS}
{WHOAMI_JS}
</script>
</body></html>"""
    intake_header = (
        '<header style="display:flex;align-items:center;justify-content:space-between;'
        'padding:16px 0;border-bottom:1px solid var(--border);margin-bottom:18px">'
        '<b>Labs OS</b><div style="display:flex;align-items:center;gap:8px">'
        + role_preview_control()
        + '<span style="font-size:13px;color:var(--muted)">Order intake</span></div>'
        '</header>')
    intake_doc = doc.replace(
        "<body>", '<body class="intake" data-no-assist>', 1)
    intake_doc = intake_doc.replace(header, intake_header, 1).replace(tabs, "", 1)
    # The staff page opens on the Orders list. Intake has no tabs and no list:
    # the form is the only thing that role may see, so it has to be the pane
    # that is showing. If the markup ever stops matching, fail the build
    # rather than publish an intake page that opens on an empty order list.
    for shown, hidden in (('<section class="pane on" id="pane-orders">',
                           '<section class="pane" id="pane-orders">'),
                          ('<section class="pane" id="pane-new">',
                           '<section class="pane on" id="pane-new">')):
        if intake_doc.count(shown) != 1:
            raise RuntimeError("order form markup changed; intake page not rebuilt")
        intake_doc = intake_doc.replace(shown, hidden, 1)
    intake_doc = intake_doc.replace(
        "Every order lands here first. Review it, then send only the orders that need building to the supplier.",
        "Log a new order. Existing orders and business totals stay private.", 1)
    # Intake is only ever the form, so it keeps the form's name.
    intake_doc = intake_doc.replace(
        '<h1 class="page-title">Orders</h1>', '<h1 class="page-title">Order form</h1>', 1)

    outputs = ((OUT, doc), ("/var/www/intake/index.html", intake_doc))
    for out, body in outputs:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        tmp = out + ".tmp"
        with open(tmp, "w") as f:
            f.write(body)
        os.replace(tmp, out)
        os.system(f"chown www-data:www-data {out}")
        print(f"wrote {out}")


if __name__ == "__main__":
    build()
