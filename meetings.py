#!/usr/bin/env python3
"""Meetings — what was said, what it means, and what is owed.

Renders two surfaces from the same data:

  * ``/ops/meetings.html`` — the staff page, role-gated like every other tool.
  * ``/mt/<token>``        — a read-only board for the dev and the outside AI
                             agent, on a revocable token, no login. Also served
                             as ``.json`` and ``.md`` at the same token so an
                             agent can consume it without scraping HTML.

The share surface deliberately carries no customer identity: it exists to tell
people outside the company what needs building, and nothing in an action item
requires a customer's name to be useful. Meeting bodies stay off it too — raw
notes contain whatever anyone happened to say, which is not something to hand
out on an unauthenticated URL.
"""
import datetime as dt
import html
import json
import os
import secrets
import sys

sys.path.insert(0, "/root/ops-dashboard")
import meeting_lib
from hub_shell import HUB_STYLE, hub_header, hub_footer, WHOAMI_JS

OUT = "/var/www/ops/meetings.html"
HEALTH_PATH = "/root/ops-dashboard/data/.meeting-intake-health.json"

BAND_LABEL = {"urgent": "Urgent", "high": "High", "medium": "Medium", "low": "Low"}
BAND_ORDER = ["urgent", "high", "medium", "low"]


# ------------------------------------------------------------------ data
def board_data(conn, limit=200):
    """Everything both surfaces render. One query set, one shape, no drift."""
    def rows(sql, args=()):
        return [dict(r) for r in conn.execute(sql, args).fetchall()]

    open_items = rows(
        "SELECT i.*, m.title AS meeting_title, m.started_at AS meeting_at"
        " FROM meeting_items i LEFT JOIN meetings m ON m.id = i.meeting_id"
        " WHERE i.status IN ('open','in_progress')"
        " ORDER BY i.score DESC, i.first_seen ASC LIMIT ?", (limit,))
    built = rows(
        "SELECT i.*, m.title AS meeting_title FROM meeting_items i"
        " LEFT JOIN meetings m ON m.id = i.meeting_id"
        " WHERE i.status='already_built' ORDER BY i.updated_at DESC LIMIT 40")
    done = rows(
        "SELECT i.*, m.title AS meeting_title FROM meeting_items i"
        " LEFT JOIN meetings m ON m.id = i.meeting_id"
        " WHERE i.status='done' ORDER BY i.updated_at DESC LIMIT 25")
    gaps = rows(
        "SELECT * FROM meeting_coverage WHERE status='missing'"
        " ORDER BY started_at DESC LIMIT 25")
    meetings = rows(
        "SELECT m.*, (SELECT GROUP_CONCAT(s.source) FROM meeting_sources s"
        "   WHERE s.meeting_id = m.id) AS sources,"
        " (SELECT COUNT(*) FROM meeting_items i WHERE i.meeting_id = m.id) AS items"
        " FROM meetings m ORDER BY m.started_at DESC LIMIT 15")

    try:
        with open(HEALTH_PATH) as f:
            health = json.load(f)
    except (OSError, json.JSONDecodeError):
        health = {"ok": False, "detail": "intake has not run yet", "counts": {}}

    for i in open_items:
        i["owner_label"] = (meeting_lib.person_label(i["owner"])
                            if i["owner"] else "")
        i["category_label"] = meeting_lib.CATEGORY_LABELS.get(
            i["category"], i["category"] or "")
    return {"open": open_items, "already_built": built, "done": done,
            "unrecorded": gaps, "meetings": meetings, "health": health,
            "generated_at": dt.datetime.now(dt.timezone.utc)
                              .strftime("%Y-%m-%d %H:%M UTC")}


# ------------------------------------------------------------------ tokens
def share_token(conn, label="Team board"):
    """The live share token, minted once and reused until revoked."""
    row = conn.execute(
        "SELECT token FROM meeting_share WHERE revoked_at IS NULL"
        " ORDER BY created_at DESC LIMIT 1").fetchone()
    if row:
        return row["token"]
    token = secrets.token_urlsafe(24)
    conn.execute("INSERT INTO meeting_share (token, label, created_at)"
                 " VALUES (?,?,?)",
                 (token, label, dt.datetime.now(dt.timezone.utc)
                  .strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    return token


def token_valid(conn, token):
    if not token or len(token) < 16:
        return False
    return bool(conn.execute(
        "SELECT 1 FROM meeting_share WHERE token=? AND revoked_at IS NULL",
        (token,)).fetchone())


# ------------------------------------------------------------------ render
def _esc(v):
    return html.escape(str(v or ""))


def _item_card(item, public=False):
    band = item.get("band") or "low"
    bits = []
    if item.get("repeat_count", 1) > 1:
        bits.append(f'<span class="mt-tag mt-rep">raised '
                    f'{int(item["repeat_count"])}&times;</span>')
    if item.get("category_label"):
        bits.append(f'<span class="mt-tag">{_esc(item["category_label"])}</span>')
    if item.get("owner_label"):
        bits.append(f'<span class="mt-tag mt-own">{_esc(item["owner_label"])}</span>')
    elif not public:
        bits.append('<span class="mt-tag mt-none">unassigned</span>')
    if item.get("blocked"):
        bits.append('<span class="mt-tag mt-blk">blocked</span>')

    warn = ""
    if item.get("built_note"):
        warn = (f'<p class="mt-warn">{_esc(item["built_note"])}</p>')
    detail = f'<p class="mt-detail">{_esc(item["detail"])}</p>' if item.get("detail") else ""
    quote = ""
    if item.get("evidence") and not public:
        quote = f'<blockquote class="mt-quote">{_esc(item["evidence"])}</blockquote>'
    src = ""
    if item.get("meeting_title"):
        src = (f'<p class="mt-src">from {_esc(item["meeting_title"])}'
               f'{" &middot; " + _esc((item.get("meeting_at") or "")[:10]) if item.get("meeting_at") else ""}</p>')
    return (f'<article class="mt-card mt-{band}" data-id="{item.get("id","")}">'
            f'<div class="mt-band">{BAND_LABEL.get(band, band)}</div>'
            f'<h3>{_esc(item["title"])}</h3>{detail}{warn}'
            f'<div class="mt-tags">{"".join(bits)}</div>{quote}{src}</article>')


def _sections(data, public=False):
    out = []
    gaps = data["unrecorded"]
    if gaps:
        rows = "".join(
            f'<li><b>{_esc(g["title"])}</b> &middot; {_esc((g["started_at"] or "")[:16])}'
            f' &middot; {int(g["attendee_count"] or 0)} attendees</li>'
            for g in gaps)
        out.append(
            '<section class="mt-alert"><h2>Meetings with no notes '
            f'({len(gaps)})</h2><p>These were on the calendar and finished, but '
            'no recorder produced notes. Either nobody recorded them, or the '
            f'recorder failed.</p><ul>{rows}</ul></section>')

    by_band = {b: [] for b in BAND_ORDER}
    for item in data["open"]:
        by_band.get(item.get("band") or "low", by_band["low"]).append(item)
    for band in BAND_ORDER:
        items = by_band[band]
        if not items:
            continue
        cards = "".join(_item_card(i, public) for i in items)
        out.append(f'<section class="mt-sec"><h2>{BAND_LABEL[band]} '
                   f'<span class="mt-count">{len(items)}</span></h2>'
                   f'<div class="mt-grid">{cards}</div></section>')

    if data["already_built"]:
        cards = "".join(
            f'<article class="mt-card mt-built"><h3>{_esc(i["title"])}</h3>'
            f'<p class="mt-warn">{_esc(i["built_note"])}</p></article>'
            for i in data["already_built"])
        out.append('<section class="mt-sec"><h2>Already built '
                   f'<span class="mt-count">{len(data["already_built"])}</span></h2>'
                   '<p class="mt-note">Raised in a meeting, but the feature '
                   'already exists. Listed so nobody starts it again.</p>'
                   f'<div class="mt-grid">{cards}</div></section>')

    if not data["open"] and not gaps:
        out.append('<section class="mt-sec"><p class="mt-note">Nothing open. '
                   'Either the intake has not run yet, or everything raised so '
                   'far is closed.</p></section>')
    return "".join(out)


CSS = """
.mt-sec{margin:0 0 28px}
.mt-sec h2{font-size:15px;letter-spacing:.02em;text-transform:uppercase;
  color:var(--muted);margin:0 0 12px;display:flex;align-items:center;gap:8px}
.mt-count{background:var(--chip);border-radius:99px;padding:1px 8px;font-size:12px}
.mt-grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(310px,1fr))}
.mt-card{background:var(--card);border:1px solid var(--line);border-radius:12px;
  padding:14px 16px;position:relative}
.mt-card h3{margin:0 0 6px;font-size:15px;line-height:1.35;font-weight:600}
.mt-detail{margin:0 0 8px;font-size:13px;color:var(--muted);line-height:1.45}
.mt-band{position:absolute;top:0;left:0;width:3px;height:100%;border-radius:12px 0 0 12px;
  font-size:0;overflow:hidden}
.mt-urgent .mt-band{background:#c2410c}.mt-high .mt-band{background:#b45309}
.mt-medium .mt-band{background:#996c1f}.mt-low .mt-band{background:var(--line)}
.mt-tags{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 0}
.mt-tag{font-size:11px;padding:2px 8px;border-radius:99px;background:var(--chip);
  color:var(--muted);white-space:nowrap}
.mt-rep{background:#fde68a;color:#7c2d12}.mt-blk{background:#fecaca;color:#7f1d1d}
.mt-own{background:#dbeafe;color:#1e3a5f}.mt-none{border:1px dashed var(--line);background:none}
.mt-warn{margin:8px 0 0;font-size:12px;line-height:1.45;padding:8px 10px;
  border-radius:8px;background:#fef3c7;color:#78350f}
.mt-quote{margin:10px 0 0;padding:0 0 0 10px;border-left:2px solid var(--line);
  font-size:12px;color:var(--muted);font-style:italic;line-height:1.45}
.mt-src{margin:8px 0 0;font-size:11px;color:var(--muted)}
.mt-built{opacity:.72}.mt-built h3{text-decoration:line-through;text-decoration-thickness:1px}
.mt-alert{border:1px solid #f59e0b;background:#fffbeb;border-radius:12px;
  padding:14px 16px;margin:0 0 24px}
.mt-alert h2{color:#78350f;margin:0 0 6px;font-size:15px;text-transform:none}
.mt-alert p{margin:0 0 8px;font-size:13px;color:#78350f}
.mt-alert ul{margin:0;padding-left:18px;font-size:13px;color:#78350f}
.mt-note{font-size:13px;color:var(--muted);margin:0 0 12px}
.mt-meta{display:flex;flex-wrap:wrap;gap:14px;font-size:12px;color:var(--muted);
  margin:0 0 22px;padding:10px 14px;background:var(--card);border:1px solid var(--line);
  border-radius:10px}
.mt-bad{color:#b91c1c}
@media (prefers-color-scheme:dark){
  .mt-warn{background:#3b2f14;color:#fde68a}
  .mt-alert{background:#2a2113;border-color:#a16207}
  .mt-alert h2,.mt-alert p,.mt-alert ul{color:#fde68a}
  .mt-rep{background:#78350f;color:#fde68a}.mt-blk{background:#7f1d1d;color:#fecaca}
  .mt-own{background:#1e3a5f;color:#dbeafe}
}
@media (max-width:640px){.mt-grid{grid-template-columns:1fr}}
"""


def _meta_bar(data):
    h = data["health"]
    counts = h.get("counts") or {}
    ok = h.get("ok")
    state = ("intake healthy" if ok else f"intake problem: {_esc(h.get('detail'))}")
    cls = "" if ok else ' class="mt-bad"'
    # A blind source is louder than a count. An empty board because nothing was
    # said and an empty board because the reader is broken look identical
    # otherwise, and only one of them is fine.
    broken = ""
    if h.get("source_errors"):
        rows = "".join(f"<li>{_esc(e)}</li>" for e in h["source_errors"])
        fix = ""
        if not h.get("dedicated_connection"):
            fix = ('<p><a class="btn primary" '
                   'href="/drop/api/gdrive/connect?purpose=meetings">'
                   'Connect the meetings account</a></p>'
                   '<p>Sign in as the account that receives the meeting notes. '
                   'This is a separate connection, so it will not disturb the '
                   'Drive and Sheets connection the order tools already use.</p>')
        broken = ('<section class="mt-alert"><h2>A source is not being read</h2>'
                  '<p>Meetings arriving through it are invisible to this board '
                  f'until it is fixed.</p><ul>{rows}</ul>{fix}</section>')
    account = ""
    if h.get("account"):
        which = "dedicated" if h.get("dedicated_connection") else "shared"
        account = f'<span>reading {_esc(h["account"])} ({which})</span>'
    return (broken + f'<div class="mt-meta"><span{cls}>{state}</span>{account}'
            f'<span>{counts.get("meetings", 0)} meetings read</span>'
            f'<span>{counts.get("open_items", 0)} open items</span>'
            f'<span>{counts.get("already_built", 0)} already built</span>'
            f'<span>{counts.get("unrecorded", 0)} unrecorded</span>'
            f'<span>updated {_esc(data["generated_at"])}</span></div>')


def render_share_html(data, label="Timelabs — what needs doing"):
    """The public board. Self-contained, no scripts, no API calls, no PII."""
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><meta name="robots" content="noindex,nofollow">
<title>{_esc(label)}</title>
<style>{HUB_STYLE}{CSS}
.mt-pub{{max-width:1080px;margin:0 auto;padding:28px 20px 60px}}
.mt-pub h1{{font-size:24px;margin:0 0 4px}}
.mt-pub .sub{{color:var(--muted);font-size:14px;margin:0 0 20px}}
</style></head>
<body><div class="mt-pub">
<h1>{_esc(label)}</h1>
<p class="sub">Read-only. Generated from meeting notes by Labs OS &middot;
{_esc(data['generated_at'])}</p>
{_meta_bar(data)}
{_sections(data, public=True)}
<p class="mt-note">Machine-readable: add <code>.json</code> or <code>.md</code>
to this URL.</p>
</div></body></html>"""


def render_share_markdown(data, label="Timelabs — what needs doing"):
    """Same board as Markdown, for the outside agent to read directly."""
    lines = [f"# {label}", "", f"_Generated {data['generated_at']} by Labs OS._", ""]
    if data["unrecorded"]:
        lines += [f"## Meetings with no notes ({len(data['unrecorded'])})", ""]
        for g in data["unrecorded"]:
            lines.append(f"- **{g['title']}** — {(g['started_at'] or '')[:16]}, "
                         f"{int(g['attendee_count'] or 0)} attendees")
        lines.append("")
    by_band = {b: [] for b in BAND_ORDER}
    for item in data["open"]:
        by_band.get(item.get("band") or "low", by_band["low"]).append(item)
    for band in BAND_ORDER:
        if not by_band[band]:
            continue
        lines += [f"## {BAND_LABEL[band]} ({len(by_band[band])})", ""]
        for i in by_band[band]:
            tags = []
            if i.get("repeat_count", 1) > 1:
                tags.append(f"raised {int(i['repeat_count'])}x")
            if i.get("category_label"):
                tags.append(i["category_label"])
            if i.get("owner_label"):
                tags.append(i["owner_label"])
            if i.get("blocked"):
                tags.append("blocked")
            suffix = f"  _({', '.join(tags)})_" if tags else ""
            lines.append(f"- **{i['title']}**{suffix}")
            if i.get("detail"):
                lines.append(f"  - {i['detail']}")
            if i.get("built_note"):
                lines.append(f"  - ⚠ {i['built_note']}")
        lines.append("")
    if data["already_built"]:
        lines += [f"## Already built ({len(data['already_built'])})", "",
                  "_Raised in a meeting, but the feature already exists._", ""]
        for i in data["already_built"]:
            lines.append(f"- ~~{i['title']}~~ — {i.get('built_note') or ''}")
        lines.append("")
    return "\n".join(lines)


def render_share_json(data):
    """Stable machine shape. Deliberately a subset: no evidence quotes, no
    meeting bodies, no customer-identifying fields ever reach this."""
    def item(i):
        return {
            "id": i.get("id"), "title": i.get("title"),
            "detail": i.get("detail") or "", "category": i.get("category"),
            "owner": i.get("owner_label") or None,
            "priority": i.get("band"), "score": i.get("score"),
            "repeat_count": i.get("repeat_count"),
            "blocked": bool(i.get("blocked")),
            "possible_duplicate": i.get("built_note") or None,
            "first_raised": (i.get("first_seen") or "")[:10],
        }
    return {
        "generated_at": data["generated_at"],
        "open_items": [item(i) for i in data["open"]],
        "already_built": [{"title": i["title"], "covered_by": i.get("built_note")}
                          for i in data["already_built"]],
        "unrecorded_meetings": [
            {"title": g["title"], "started_at": g["started_at"],
             "attendees": g["attendee_count"]} for g in data["unrecorded"]],
        "health": data["health"],
    }


# ------------------------------------------------------------------ staff page
def build():
    """Write the role-gated staff page. Data loads from the API at view time."""
    doc = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><title>Meetings — Labs OS</title>
<style>{HUB_STYLE}{CSS}</style></head>
<body>
<div class="wrap">
  {hub_header("meetings")}
  <main>
    <div class="page-head">
      <h1 class="page-title">Meetings</h1>
      <p class="page-sub">Every recorded meeting, read and turned into ranked
      items. Nothing here was typed by hand.</p>
    </div>
    <div class="bd-toolbar" style="display:flex;gap:8px;flex-wrap:wrap;margin:0 0 18px">
      <button type="button" class="btn" id="mt-refresh">Refresh now</button>
      <button type="button" class="btn" id="mt-share">Copy share link</button>
      <span style="flex:1"></span>
      <label style="font-size:13px;color:var(--muted);display:flex;align-items:center;gap:6px">
        <input type="checkbox" id="mt-showdone"> Show closed</label>
    </div>
    <div id="mt-body"><p class="mt-note">Loading…</p></div>
  </main>
  {hub_footer()}
</div>
<div id="toast" class="toast" role="status" aria-live="polite"></div>
<script>{WHOAMI_JS}</script>
<script>
const API='/ops/agent/api/meetings';
function toast(m){{const t=document.getElementById('toast');if(!t)return;
  t.textContent=m;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2600);}}
async function load(){{
  const el=document.getElementById('mt-body');
  try{{
    const r=await fetch(API+'/board',{{credentials:'same-origin'}});
    if(!r.ok)throw new Error('HTTP '+r.status);
    const d=await r.json();
    el.innerHTML=d.html||'<p class="mt-note">Nothing yet.</p>';
    document.querySelectorAll('.mt-card[data-id]').forEach(c=>{{
      c.addEventListener('dblclick',()=>setStatus(c.dataset.id,'done'));
    }});
  }}catch(e){{el.innerHTML='<p class="mt-note mt-bad">Could not load: '+e.message+'</p>';}}
}}
async function setStatus(id,status){{
  const r=await fetch(API+'/item/status',{{method:'POST',credentials:'same-origin',
    headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{id:+id,status}})}});
  if(r.ok){{toast('Marked '+status);load();}}else{{toast('Could not update');}}
}}
document.getElementById('mt-refresh').addEventListener('click',async()=>{{
  toast('Reading new meetings…');
  await fetch(API+'/sync',{{method:'POST',credentials:'same-origin'}});
  load();
}});
document.getElementById('mt-share').addEventListener('click',async()=>{{
  const r=await fetch(API+'/share',{{credentials:'same-origin'}});
  if(!r.ok){{toast('Could not get link');return;}}
  const d=await r.json();
  try{{await navigator.clipboard.writeText(d.url);toast('Share link copied');}}
  catch(e){{prompt('Share link',d.url);}}
}});
load();
</script>
</body></html>"""
    tmp = OUT + ".tmp"
    with open(tmp, "w") as f:
        f.write(doc)
    os.replace(tmp, OUT)
    try:
        os.chmod(OUT, 0o644)
    except OSError:
        pass
    os.system(f"chown www-data:www-data {OUT}")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    build()
