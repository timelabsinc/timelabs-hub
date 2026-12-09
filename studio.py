#!/usr/bin/env python3
"""Labs Studio — build a watch from the component library. Renders /ops/studio.html.

The page is the live stage from the configurator plus the things it never had:
an export, a dial mark, and a record. Part data is injected from the Studio
library tables rather than hardcoded, so a part added through intake shows up
here on the next rebuild.
"""
import html
import json
import os
import sys

sys.path.insert(0, "/root/ops-dashboard")
from hub_shell import HUB_STYLE, hub_header, hub_footer, WHOAMI_JS
import studio_lib

OUT = "/var/www/ops/studio.html"

SLOT_LABEL = {
    "case": "Case", "dial": "Dial", "strap": "Bracelet",
    "hands": "Hands", "secondhand": "Seconds", "bezel": "Bezel",
}

# Ported from the configurator stage so the preview matches the export. The
# compositor holds the same numbers; studio_compose.FAMILIES is the authority
# and this is the browser's copy of it.
STAGE_CSS_VARS = {
    "--dial-scale": "39%", "--hands-scale": "30%", "--second-scale": "35%",
    "--inner-cx": "49%", "--inner-cy": "44.5%",
}


def _library():
    conn = studio_lib.db()
    try:
        studio_lib.init_db(conn)
        fams = studio_lib.families(conn)
        data = {}
        for fam in fams:
            grouped = studio_lib.parts(fam["key"], conn)
            data[fam["key"]] = {
                "label": fam["label"],
                "base_price": fam["base_price"],
                "slots": fam["slots"],
                "steps": fam["steps"],
                "defaults": fam["defaults"],
                "parts": {
                    slot: [
                        {"id": p["id"], "name": p["name"], "price": p["price"],
                         "img": f"cfg-assets/layers/{slot}-{p['id']}.webp",
                         "thumb": (f"cfg-assets/thumbs/{slot}-{p['id']}.webp"
                                   if p["thumb"] else
                                   f"cfg-assets/layers/{slot}-{p['id']}.webp")}
                        for p in grouped.get(slot, [])
                    ]
                    for slot in fam["slots"] if grouped.get(slot)
                },
            }
        recent = conn.execute(
            "SELECT id, title, price_total, preset, size, created_at, spec "
            "FROM studio_renders WHERE kept=1 ORDER BY id DESC LIMIT 12").fetchall()
        return data, [dict(r) for r in recent]
    finally:
        conn.close()


def _recent_html(rows):
    if not rows:
        return ('<p class="empty">Nothing kept yet. Build something and press '
                '<b>Keep this render</b>.</p>')
    out = []
    for r in rows:
        title = html.escape(r["title"] or "Untitled")
        when = html.escape((r["created_at"] or "")[:16])
        out.append(
            f'<a class="rcard" href="/ops/agent/api/studio/render/{r["id"]}" target="_blank" rel="noopener">'
            f'<img loading="lazy" src="/ops/agent/api/studio/render/{r["id"]}?thumb=1" alt="">'
            f'<div class="r-meta"><div class="r-title">{title}</div>'
            f'<div class="r-sub">₹{r["price_total"] or 0:,} · {r["size"]}px · {when}</div>'
            f'</div></a>')
    return f'<div class="rgrid">{"".join(out)}</div>'


def build():
    library, recent = _library()
    families = sorted(library.keys())
    first = families[0] if families else ""
    part_count = sum(len(s) for f in library.values() for s in f["parts"].values())
    combos = 1
    if first:
        for slot_parts in library[first]["parts"].values():
            combos *= max(len(slot_parts), 1)

    stage_vars = " ".join(f"{k}:{v};" for k, v in STAGE_CSS_VARS.items())
    slot_labels = json.dumps(SLOT_LABEL)
    lib_json = json.dumps(library, separators=(",", ":"))

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><title>Studio — Labs OS</title>
<style>{HUB_STYLE}
  .stwrap{{display:grid;grid-template-columns:minmax(0,1fr);gap:18px;}}
  @media(min-width:900px){{.stwrap{{grid-template-columns:minmax(0,460px) minmax(0,1fr);align-items:start;}}}}
  .stagecol{{position:sticky;top:12px;}}
  .stage{{position:relative;margin:0 auto;width:100%;max-width:440px;aspect-ratio:1;
    background:radial-gradient(circle at 50% 42%,#ffffff 0%,#f1ede4 78%);
    border-radius:20px;box-shadow:var(--shadow);overflow:hidden;{stage_vars}}}
  .stage::before{{content:"";position:absolute;left:24%;right:24%;bottom:5%;height:4.5%;
    background:radial-gradient(closest-side,rgba(28,26,23,.22),transparent);filter:blur(3px);}}
  .stage img{{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;}}
  .stage img[data-layer="dial"]{{width:var(--dial-scale);height:var(--dial-scale);inset:auto;
    left:var(--inner-cx);top:var(--inner-cy);transform:translate(-50%,-50%);}}
  .stage img[data-layer="hands"]{{width:var(--hands-scale);height:var(--hands-scale);inset:auto;
    left:var(--inner-cx);top:var(--inner-cy);transform:translate(-51%,-68%);}}
  .stage img[data-layer="secondhand"]{{width:var(--second-scale);height:var(--second-scale);inset:auto;
    left:var(--inner-cx);top:var(--inner-cy);transform:translate(-57%,-43%);}}
  .stage .markzone{{position:absolute;pointer-events:none;object-fit:contain;}}
  .stbar{{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:12px;}}
  .sttotal{{font-family:var(--mono);font-size:13px;color:var(--muted);margin-right:auto;}}
  .sttotal b{{color:var(--ink);font-size:15px;}}
  .slot{{margin-bottom:18px;}}
  .slot h3{{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);
    margin:0 0 8px;font-weight:650;}}
  .opts{{display:grid;grid-template-columns:repeat(auto-fill,minmax(78px,1fr));gap:8px;}}
  .opt{{position:relative;border:1px solid var(--border);border-radius:10px;background:var(--card);
    padding:5px;cursor:pointer;text-align:center;overflow:hidden;}}
  .opt img{{width:100%;aspect-ratio:1;object-fit:contain;display:block;}}
  .opt span{{display:block;font-size:10.5px;line-height:1.25;color:var(--muted);margin-top:3px;
    overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}}
  .opt[aria-pressed="true"]{{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent);}}
  .opt[aria-pressed="true"] span{{color:var(--ink);font-weight:600;}}
  .note{{background:var(--accent-bg);border-radius:var(--r);padding:11px 14px;font-size:13px;
    color:var(--ink);margin-bottom:16px;}}
  .rgrid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px;}}
  .rcard{{border:1px solid var(--border);border-radius:var(--r);background:var(--card);overflow:hidden;
    box-shadow:var(--shadow);text-decoration:none;}}
  .rcard img{{width:100%;aspect-ratio:1;object-fit:contain;background:#fff;display:block;}}
  .r-meta{{padding:9px 11px;}}
  .r-title{{font-size:12.5px;font-weight:620;color:var(--ink);line-height:1.3;}}
  .r-sub{{font-size:11px;color:var(--muted);font-family:var(--mono);margin-top:3px;}}
  .markrow{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:13px;}}
  .markrow input[type=file]{{font-size:12.5px;max-width:100%;}}
  .stmsg{{font-size:12.5px;color:var(--muted);min-height:1.2em;}}
  .stmsg.bad{{color:var(--bad);}}
  .stmsg.ok{{color:var(--good);}}
</style></head>
<body>
<div class="wrap">
  {hub_header("tools")}
  <main>
    <div class="page-head">
      <h1 class="page-title">Studio</h1>
      <p class="page-sub">Build a watch from the parts library and export it.
        {part_count} parts, {combos:,} combinations, nothing generated and nothing charged.</p>
    </div>
    <div class="note">Everything here is a <b>render</b>, not a photograph. Exports are labelled
      as such and can go to a supplier or a Shopify draft, never straight onto a live product.</div>
    <div class="stwrap">
      <div class="stagecol">
        <div class="stage" id="stage" aria-label="Live preview of the build"></div>
        <div class="stbar">
          <span class="sttotal">Est. <b id="sttotal">—</b></span>
          <button class="btn" id="btn-export">Export PNG</button>
          <button class="btn primary" id="btn-keep">Keep this render</button>
        </div>
        <p class="stmsg" id="stmsg"></p>
        <div class="slot" style="margin-top:14px">
          <h3>Dial mark</h3>
          <div class="markrow">
            <input type="file" id="markfile" accept="image/png,image/webp,image/svg+xml">
            <button class="btn" id="btn-clearmark">None</button>
          </div>
          <p class="stmsg">Placed at 12 o'clock, capped at 7 × 3.5 mm on a 28.5 mm dial, the
            limit the dial brief sets for pad printing.</p>
        </div>
      </div>
      <div id="slots"></div>
    </div>
    <section style="margin-top:26px"><h2>Kept renders</h2>{_recent_html(recent)}</section>
    {hub_footer()}
  </main>
</div>
<script>{WHOAMI_JS}</script>
<script>
var API = '/ops/agent/api';
var LIB = {lib_json};
var SLOT_LABEL = {slot_labels};
var FAMILY = {json.dumps(first)};
var sel = {{}}, markFile = null;

function fam(){{ return LIB[FAMILY]; }}

function renderSlots(){{
  var f = fam(), host = document.getElementById('slots');
  if(!f){{ host.innerHTML = '<p class="empty">No families in the library yet.</p>'; return; }}
  var out = '';
  (f.steps||f.slots).forEach(function(slot){{
    var items = (f.parts[slot]||[]);
    if(!items.length) return;
    out += '<div class="slot"><h3>' + (SLOT_LABEL[slot]||slot) + '</h3><div class="opts">';
    items.forEach(function(p){{
      var on = sel[slot] === p.id;
      out += '<button class="opt" type="button" aria-pressed="' + (on?'true':'false') +
             '" data-slot="' + slot + '" data-id="' + p.id + '" title="' + p.name + '">' +
             '<img loading="lazy" src="/ops/' + p.thumb + '" alt=""><span>' + p.name + '</span></button>';
    }});
    out += '</div></div>';
  }});
  host.innerHTML = out;
  host.querySelectorAll('.opt').forEach(function(b){{
    b.addEventListener('click', function(){{
      sel[b.dataset.slot] = b.dataset.id; draw(); renderSlots();
    }});
  }});
}}

function draw(){{
  var f = fam(), stage = document.getElementById('stage');
  if(!f) return;
  var html = '';
  f.slots.forEach(function(slot){{
    var id = sel[slot]; if(!id) return;
    var p = (f.parts[slot]||[]).filter(function(x){{return x.id===id;}})[0];
    if(p) html += '<img data-layer="' + slot + '" src="/ops/' + p.img + '" alt="">';
  }});
  stage.innerHTML = html;
  if(markFile){{
    // Same geometry the compositor uses: the mark is capped to the printable
    // zone, expressed as a fraction of the dial rather than of the stage.
    var dial = 0.39, mmPerDial = 28.5, wmm = 7.0, hmm = 3.5;
    var img = document.createElement('img');
    img.className = 'markzone'; img.src = markFile;
    img.style.width = (dial * wmm / mmPerDial * 100) + '%';
    img.style.height = (dial * hmm / mmPerDial * 100) + '%';
    img.style.left = 'var(--inner-cx)';
    img.style.top = 'calc(var(--inner-cy) - ' + (dial*50) + '% + ' + (dial*26) + '%)';
    img.style.transform = 'translateX(-50%)';
    stage.appendChild(img);
  }}
  var total = f.base_price;
  f.slots.forEach(function(slot){{
    var id = sel[slot]; if(!id) return;
    var p = (f.parts[slot]||[]).filter(function(x){{return x.id===id;}})[0];
    if(p) total += p.price;
  }});
  document.getElementById('sttotal').textContent = '₹' + total.toLocaleString('en-IN');
}}

function msg(text, kind){{
  var el = document.getElementById('stmsg');
  el.textContent = text || ''; el.className = 'stmsg' + (kind ? ' ' + kind : '');
}}

function currentSpec(){{
  var spec = {{family: FAMILY}};
  fam().slots.forEach(function(slot){{ if(sel[slot]) spec[slot] = sel[slot]; }});
  return spec;
}}

function post(url, body){{
  return fetch(url, {{method:'POST', headers:{{'Content-Type':'application/json'}},
                     body: JSON.stringify(body)}})
    .then(function(r){{ return r.json().then(function(j){{
      if(!r.ok || j.error) throw new Error(j.error || ('HTTP ' + r.status)); return j; }}); }});
}}

document.getElementById('btn-export').addEventListener('click', function(){{
  msg('Rendering…');
  post(API + '/studio/render', {{spec: currentSpec(), preset: 'product', keep: false,
                               logo: markFile}})
    .then(function(j){{ msg('Done.', 'ok'); window.open(j.url, '_blank', 'noopener'); }})
    .catch(function(e){{ msg(e.message, 'bad'); }});
}});

document.getElementById('btn-keep').addEventListener('click', function(){{
  msg('Rendering and keeping…');
  post(API + '/studio/render', {{spec: currentSpec(), preset: 'product', keep: true,
                               logo: markFile}})
    .then(function(j){{ msg('Kept as #' + j.id + '.', 'ok');
                        setTimeout(function(){{ location.reload(); }}, 700); }})
    .catch(function(e){{ msg(e.message, 'bad'); }});
}});

document.getElementById('markfile').addEventListener('change', function(ev){{
  var file = ev.target.files && ev.target.files[0];
  if(!file) return;
  if(file.size > 4*1024*1024){{ msg('That mark is over 4 MB.', 'bad'); ev.target.value=''; return; }}
  var reader = new FileReader();
  reader.onload = function(){{ markFile = reader.result; draw(); msg('Mark loaded.', 'ok'); }};
  reader.readAsDataURL(file);
}});

document.getElementById('btn-clearmark').addEventListener('click', function(){{
  markFile = null; document.getElementById('markfile').value = ''; draw(); msg('');
}});

(function init(){{
  var f = fam();
  if(f) sel = Object.assign({{}}, f.defaults);
  renderSlots(); draw();
}})();
</script>
</body></html>"""

    tmp = OUT + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(doc)
    os.replace(tmp, OUT)
    os.system(f"chown www-data:www-data {OUT}")
    print(f"wrote {OUT} ({part_count} parts, {combos:,} combinations, "
          f"{len(recent)} kept renders)")


if __name__ == "__main__":
    build()
