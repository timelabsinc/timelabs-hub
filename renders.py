#!/usr/bin/env python3
"""Labs Renders — the render workspace. Writes /ops/renders.html.

A creative tool inside a document-shaped page is a cramped creative tool, so
this takes Command's route: keep the Labs shell and header, then override
`.wrap` to fill the viewport. The image is the hero, not a thumbnail in a
column.

Layout, borrowed where borrowing is sensible:

    rail      Flow's left navigation, collapsible
    canvas    one large preview with a filmstrip under it, and a real drop
              target when empty (MyArchitectAI does that part well)
    panel     the contextual inspector, primary action pinned to the bottom
              so it never scrolls out of reach (Figma)

The nouns are watches, which is the part none of those tools can do: Parts are
components that must stay themselves, Rules are what the project has learned
from the owner's verdicts.
"""
import html
import json
import os
import sys

sys.path.insert(0, "/root/ops-dashboard")
from hub_shell import HUB_STYLE, hub_header, WHOAMI_JS
import studio_lib
import render_engines

OUT = "/var/www/ops/renders.html"

SECTIONS = [
    ("ask", "Make", "Describe a watch and render it"),
    ("media", "Media", "Everything this project has produced"),
    ("parts", "Parts", "The components a render is built from"),
    ("rules", "Rules", "What this project learned from your verdicts"),
    ("engines", "Engines", "Which model runs, and how it is paid for"),
]

ICONS = {
    "ask": '<path d="M12 5v14M5 12h14"/>',
    "media": '<rect x="3" y="4" width="18" height="14" rx="2"/><path d="m3 14 4.5-4 3.5 3 4-5 6 6"/>',
    "parts": '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="2.5"/>',
    "rules": '<path d="M5 4h14v16l-7-3-7 3z"/>',
    "engines": '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1"/>',
    "collapse": '<path d="M15 6l-6 6 6 6"/>',
}

STYLE = """
  /* Full viewport, the same escape hatch Command uses to stop being a page. */
  .wrap{max-width:none;width:100%;height:100vh;height:100dvh;margin:0;padding:0;
    display:flex;flex-direction:column;overflow:hidden;}
  .wrap > header.topbar{flex:none;}
  .shell{flex:1;display:flex;min-height:0;}

  .rail{flex:none;width:188px;border-right:1px solid var(--border);background:var(--card);
    display:flex;flex-direction:column;padding:10px 9px;gap:2px;transition:width .16s ease;}
  .rail.mini{width:58px;}
  .rail.mini .railitem span{display:none;}
  .rail.mini .railitem{justify-content:center;padding:10px 0;}
  .railitem{display:flex;align-items:center;gap:10px;padding:9px 11px;border-radius:9px;
    border:1px solid transparent;background:none;cursor:pointer;color:var(--muted);
    font:inherit;font-size:13.5px;font-weight:560;text-align:left;white-space:nowrap;}
  .railitem:hover{background:var(--card-2);color:var(--ink);}
  .railitem[aria-pressed="true"]{background:var(--accent-bg);color:var(--ink);font-weight:650;}
  .rail-ic{width:18px;height:18px;flex:none;fill:none;stroke:currentColor;stroke-width:1.7;
    stroke-linecap:round;stroke-linejoin:round;}
  .railfoot{margin-top:auto;}

  .canvas{flex:1;min-width:0;display:flex;flex-direction:column;background:var(--bg);}
  .cvhead{flex:none;display:flex;align-items:center;gap:12px;padding:11px 20px;
    border-bottom:1px solid var(--border);background:var(--card);}
  .cvhead h2{margin:0;font-size:16px;font-weight:650;line-height:1.2;}
  .cvhead p{margin:2px 0 0;font-size:12.5px;color:var(--muted);}
  .cvhead .sp{flex:1;}
  .cvbody{flex:1;min-height:0;overflow:auto;padding:20px;}
  .cvbody.stagey{display:flex;flex-direction:column;padding:0;overflow:hidden;}

  .hero{flex:1;min-height:0;display:flex;align-items:center;justify-content:center;padding:22px;}
  .hero img{max-width:100%;max-height:100%;object-fit:contain;border-radius:12px;background:#fff;
    box-shadow:0 2px 6px rgba(28,26,23,.06),0 18px 50px rgba(28,26,23,.10);}
  .drop{width:min(560px,92%);border:2px dashed var(--border);border-radius:16px;
    padding:44px 30px;text-align:center;color:var(--muted);background:var(--card);
    transition:border-color .15s ease,background .15s ease;}
  .drop.hot{border-color:var(--accent);background:var(--accent-bg);}
  .drop h3{margin:0 0 7px;font-size:16.5px;color:var(--ink);font-weight:650;}
  .drop p{margin:0 0 15px;font-size:13px;line-height:1.55;}
  .herobar{flex:none;display:flex;align-items:center;gap:9px;padding:10px 20px;
    border-top:1px solid var(--border);background:var(--card);flex-wrap:wrap;}
  .heroname{font-size:13px;color:var(--ink);font-weight:600;min-width:0;max-width:44%;
    overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  .herometa{font-size:11.5px;font-family:var(--mono);color:var(--muted);}

  .strip{flex:none;display:flex;gap:9px;padding:11px 20px;overflow-x:auto;
    border-top:1px solid var(--border);background:var(--card);}
  .strip::-webkit-scrollbar{height:7px;}
  .strip::-webkit-scrollbar-thumb{background:var(--border);border-radius:4px;}
  .frame{flex:none;width:94px;border:1px solid var(--border);border-radius:9px;
    background:var(--card);overflow:hidden;cursor:pointer;padding:0;font:inherit;}
  .frame img{width:100%;aspect-ratio:1;object-fit:contain;background:#fff;display:block;}
  .frame[aria-pressed="true"]{border-color:var(--accent);box-shadow:0 0 0 2px var(--accent-bg);}
  .fcap{font-size:10px;padding:4px 6px;color:var(--muted);overflow:hidden;
    text-overflow:ellipsis;white-space:nowrap;}

  .panel{flex:none;width:374px;border-left:1px solid var(--border);background:var(--card);
    display:flex;flex-direction:column;min-height:0;transition:width .16s ease;}
  .panel.mini{width:0;overflow:hidden;border-left:none;}
  .pbody{flex:1;min-height:0;overflow:auto;padding:16px 18px;}
  .pfoot{flex:none;border-top:1px solid var(--border);padding:12px 18px;}
  .pgroup{margin-bottom:18px;}
  .pgroup h3{font-size:11.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);
    margin:0 0 8px;font-weight:650;}

  textarea,input[type=text],input[type=password],select{width:100%;font:inherit;font-size:14.5px;
    padding:9px 11px;border:1px solid var(--border);border-radius:9px;background:var(--bg);
    color:var(--ink);}
  textarea{min-height:94px;resize:vertical;line-height:1.5;}
  .row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:9px;}
  .hint{font-size:12px;color:var(--muted);line-height:1.5;margin-top:7px;}
  .msg{font-size:12.5px;color:var(--muted);min-height:1.2em;margin-top:8px;line-height:1.45;}
  .msg.bad{color:var(--bad);} .msg.ok{color:var(--good);}
  .big{width:100%;justify-content:center;font-size:15px;padding:11px 16px;}

  .chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;}
  .chips button{font-size:12px;padding:5px 11px;border-radius:15px;border:1px solid var(--border);
    background:var(--bg);color:var(--muted);cursor:pointer;font-family:inherit;}
  .chips button:hover{color:var(--ink);border-color:var(--accent);background:var(--accent-bg);}

  .refcard{display:flex;align-items:center;gap:9px;border:1px solid var(--border);
    border-radius:10px;padding:7px 9px;background:var(--bg);font-size:12.5px;margin-top:9px;}
  .refcard img{width:40px;height:40px;object-fit:contain;background:#fff;border-radius:6px;flex:none;}
  .refcard span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}

  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(172px,1fr));gap:13px;}
  .tile{border:1px solid var(--border);border-radius:12px;background:var(--card);overflow:hidden;
    cursor:pointer;text-align:left;padding:0;font:inherit;width:100%;
    transition:border-color .12s ease,transform .12s ease;}
  .tile:hover{border-color:var(--accent);transform:translateY(-1px);}
  .tile img{width:100%;aspect-ratio:1;object-fit:contain;background:#fff;display:block;}
  .tile-m{padding:9px 11px;}
  .tile-t{font-size:12.5px;font-weight:600;color:var(--ink);line-height:1.35;
    display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;}
  .tile-s{font-size:10.5px;font-family:var(--mono);color:var(--muted);margin-top:4px;}
  .tile[aria-pressed="true"]{border-color:var(--accent);box-shadow:0 0 0 2px var(--accent-bg);}

  .chip{font-size:10px;font-weight:650;text-transform:uppercase;letter-spacing:.04em;
    padding:2px 7px;border-radius:5px;}
  .chip.kept{color:var(--good);background:var(--good-bg);}
  .chip.rejected{color:var(--muted);background:var(--card-2);}
  .chip.learned{color:var(--accent);background:var(--accent-bg);}
  .chip.owner{color:var(--ink);background:var(--card-2);}

  .card{border:1px solid var(--border);border-radius:12px;background:var(--card);
    padding:13px 15px;margin-bottom:10px;}
  .card.off{opacity:.5;}
  .card.on{border-left:3px solid var(--good);}
  .card.idle{border-left:3px solid var(--border);}
  .card-h{display:flex;align-items:baseline;justify-content:space-between;gap:10px;}
  .card-t{font-size:13.5px;font-weight:650;color:var(--ink);}
  .card-c{font-size:11.5px;font-family:var(--mono);color:var(--accent);white-space:nowrap;}
  .card-s{font-size:12.5px;color:var(--muted);margin-top:5px;line-height:1.45;}

  .ghost{color:var(--muted);font-size:13px;text-align:center;padding:40px 20px;line-height:1.6;}
  .secgrid{max-width:960px;}

  @media(max-width:1100px){ .panel{width:324px;} }
  @media(max-width:860px){
    .wrap{height:auto;overflow:visible;}
    .shell{flex-direction:column;}
    .rail{width:100%;flex-direction:row;overflow-x:auto;border-right:none;
      border-bottom:1px solid var(--border);}
    .rail.mini{width:100%;}
    .rail.mini .railitem span{display:inline;}
    .rail.mini .railitem{padding:9px 11px;justify-content:flex-start;}
    .railfoot{display:none;}
    .panel{width:100%;border-left:none;border-top:1px solid var(--border);}
    .panel.mini{width:100%;height:0;}
    .hero{min-height:46vh;}
    .cvbody.stagey{overflow:visible;}
  }
"""


def build():
    conn = studio_lib.db()
    try:
        studio_lib.init_db(conn)
        studio_lib.init_projects(conn)
        studio_lib.init_generations(conn)
        studio_lib.init_media(conn)
    finally:
        conn.close()

    rail = "".join(
        '<button class="railitem" type="button" data-section="{k}" '
        'aria-pressed="{p}" title="{t}">'
        '<svg viewBox="0 0 24 24" class="rail-ic">{i}</svg>'
        '<span>{l}</span></button>'.format(
            k=key, p="true" if key == "ask" else "false",
            t=html.escape(blurb), i=ICONS[key], l=html.escape(label))
        for key, label, blurb in SECTIONS)

    js_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "renders_app.js")
    with open(js_path) as fh:
        app_js = fh.read()

    config = json.dumps({
        "sections": [{"key": k, "title": l, "blurb": b} for k, l, b in SECTIONS],
        "maxBatch": studio_lib.MAX_BATCH,
    })

    doc = (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">'
        '<title>Renders — Labs OS</title>\n<style>'
        + HUB_STYLE + STYLE +
        '</style></head>\n<body>\n<div class="wrap" data-no-assist>'
        + hub_header("tools") +
        '<div class="shell">'
        '<nav class="rail" id="rail">' + rail +
        '<div class="railfoot">'
        '<button class="railitem" type="button" id="btn-rail" title="Collapse">'
        '<svg viewBox="0 0 24 24" class="rail-ic">' + ICONS["collapse"] + '</svg>'
        '<span>Collapse</span></button></div></nav>'
        '<section class="canvas">'
        '<div class="cvhead"><div><h2 id="cvtitle">Make</h2>'
        '<p id="cvblurb">Describe a watch and render it</p></div>'
        '<div class="sp"></div><div id="cvactions"></div></div>'
        '<div class="cvbody" id="cvbody"></div></section>'
        '<aside class="panel" id="panel">'
        '<div class="pbody" id="pbody"></div>'
        '<div class="pfoot" id="pfoot"></div></aside>'
        '</div></div>\n'
        '<script>' + WHOAMI_JS + '</script>\n'
        '<script>var CONFIG = ' + config + ';</script>\n'
        '<script>' + app_js + '</script>\n'
        '</body></html>\n')

    tmp = OUT + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(doc)
    os.replace(tmp, OUT)
    os.system("chown www-data:www-data " + OUT)
    ready = [k for k, v in render_engines.available().items() if v.get("ready")]
    print("wrote {} ({} bytes, engines ready: {})".format(
        OUT, len(doc), ", ".join(ready) or "none"))


if __name__ == "__main__":
    build()
