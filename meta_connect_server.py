#!/usr/bin/env python3
"""Connect Instagram: the one screen where an administrator authorises this app for @timelabsco.

Instagram API with Instagram Login (Business Login for Instagram):
  /start     302 to instagram.com/oauth/authorize with the three scopes
  /callback  code -> short-lived token -> 60-day token -> /me -> /me/subscribed_apps -> /me/media,
             then renders one "Connected" page that shows every step's result
  /          status page (account, permissions, webhook fields, recent posts, token health)
  /setup     Instagram app ID + secret (kept in /root/ops-dashboard/.env), plus the URLs Meta asks for
  /recheck   live re-read of /me, /me/subscribed_apps, /me/media
  /push-n8n  copy the token into n8n's "Header Auth account" credential (used at cutover)

Public, called by Meta, verified by signed_request: /deauthorize, /data-deletion, /deletion-status.

Served at https://ops.timelabsco.in/ops/meta-connect/ behind the Labs OS gate; nginx strips the prefix.
Listens on 127.0.0.1:8906. Tokens and secrets are never rendered, logged or returned as JSON.
"""
import base64
import hashlib
import hmac
import html
import http.server
import json
import secrets
import threading
import time
import urllib.parse
from datetime import datetime, timezone

import requests

import ig_token_store as store

HOST, PORT = "127.0.0.1", 8906
PUBLIC_BASE = "https://ops.timelabsco.in/ops/meta-connect"
REDIRECT_URI = f"{PUBLIC_BASE}/callback"
WEBHOOK_CALLBACK = "https://ops.timelabsco.in/n8n/webhook/timelabsco/instagram-dm-v2"
DASHBOARD_URL = "/ops/dashboard/"
# Reviewer portal: public path (nginx strips /meta-review -> /review), own username/password login.
# Meta's App Review instructions ask for "your app credentials so that the reviewer can connect their
# Instagram professional account to your app" and to show that account's profile information.
REVIEW_BASE = "https://ops.timelabsco.in/meta-review"
REVIEW_BROWSER_PREFIX = "/meta-review"
REVIEW_SESSION_TTL = 24 * 3600
STATE_TTL = 600

STATES = {}            # oauth state -> (created_at, kind) with kind in {"admin", "review"}
STATES_LOCK = threading.Lock()
LOGIN_ATTEMPTS = {}    # ip -> [timestamps]; 10 per 10 minutes
HTTP = requests.Session()
HTTP.headers["User-Agent"] = "timelabs-meta-connect/1.0"


# ----------------------------------------------------------------- Graph ----

class GraphError(Exception):
    pass


def graph_get(path, token, **params):
    r = HTTP.get(f"{store.GRAPH}/{path.lstrip('/')}", params=params,
                 headers={"Authorization": f"Bearer {token}"}, timeout=25)
    return _graph_result(r)


def graph_post(path, token, **params):
    r = HTTP.post(f"{store.GRAPH}/{path.lstrip('/')}", params=params,
                  headers={"Authorization": f"Bearer {token}"}, timeout=25)
    return _graph_result(r)


def _graph_result(r):
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:300]}
    if r.status_code >= 400 or (isinstance(body, dict) and body.get("error")):
        err = body.get("error", body) if isinstance(body, dict) else body
        raise GraphError(f"HTTP {r.status_code}: {json.dumps(err)[:400]}")
    return body


def exchange_code(code, env):
    """Authorization code -> short-lived token -> long-lived (60 day) token."""
    r = HTTP.post(store.SHORT_TOKEN_URL, data={
        "client_id": env["IG_APP_ID"],
        "client_secret": env["IG_APP_SECRET"],
        "grant_type": "authorization_code",
        "redirect_uri": REDIRECT_URI,
        "code": code,
    }, timeout=25)
    short = _graph_result(r)
    if isinstance(short, dict) and "data" in short:           # older response shape
        short = short["data"][0]
    r = HTTP.get(store.LONG_TOKEN_URL, params={
        "grant_type": "ig_exchange_token",
        "client_secret": env["IG_APP_SECRET"],
        "access_token": short["access_token"],
    }, timeout=25)
    long_ = _graph_result(r)
    perms = short.get("permissions") or []
    if isinstance(perms, str):
        perms = [p for p in perms.split(",") if p]
    return long_["access_token"], int(long_.get("expires_in", 60 * 86400)), short.get("user_id"), perms


def read_account(token):
    return graph_get("me", token,
                     fields="id,user_id,username,name,profile_picture_url,account_type,followers_count,media_count")


def subscribe_webhooks(token):
    """Subscribe the account to our webhook fields. Returns (subscribed_fields, {field: error}).

    One POST with every field first; if Meta rejects the batch (one unknown field name is enough),
    fall back to one POST per field so messages and comments still land and the odd one is reported.
    """
    errors = {}
    try:
        graph_post("me/subscribed_apps", token, subscribed_fields=",".join(store.WEBHOOK_FIELDS))
    except GraphError as e:
        print(f"subscribed_apps batch rejected: {str(e)[:220]}", flush=True)
        # subscribed_fields REPLACES the set on every call, so probe one by one, then post the
        # accepted ones together at the end.
        accepted = []
        for f in store.WEBHOOK_FIELDS:
            try:
                graph_post("me/subscribed_apps", token, subscribed_fields=f)
                accepted.append(f)
            except GraphError as e2:
                errors[f] = str(e2)[:200]
                print(f"subscribed_apps field {f} rejected: {str(e2)[:200]}", flush=True)
        if accepted:
            graph_post("me/subscribed_apps", token, subscribed_fields=",".join(accepted))
    fields = read_subscribed(token)
    return fields, errors


def read_subscribed(token):
    back = graph_get("me/subscribed_apps", token)
    fields = []
    for item in back.get("data", []):
        fields.extend(item.get("subscribed_fields") or [])
    return sorted(set(fields))


def read_media(token, limit=6):
    body = graph_get("me/media", token, limit=limit,
                     fields="id,caption,media_type,media_product_type,thumbnail_url,media_url,permalink,timestamp")
    out = []
    for m in body.get("data", []):
        out.append({
            "id": m.get("id"),
            "caption": (m.get("caption") or "")[:90],
            "media_type": m.get("media_type"),
            "media_product_type": m.get("media_product_type"),
            "thumb": m.get("thumbnail_url") or m.get("media_url"),
            "permalink": m.get("permalink"),
            "timestamp": m.get("timestamp"),
        })
    return out


# --------------------------------------------------------------- signed ----

def parse_signed_request(signed, secret):
    """Meta's signed_request: base64url(sig).base64url(json). Returns payload dict or None."""
    try:
        sig_b64, payload_b64 = signed.split(".", 1)
        sig = _b64url(sig_b64)
        payload_raw = _b64url(payload_b64)
        expected = hmac.new(secret.encode(), payload_b64.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            return None
        return json.loads(payload_raw)
    except Exception:  # noqa: BLE001
        return None


def _b64url(s):
    s += "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s)


# ------------------------------------------------------------------ html ----

CSS = """
:root{--bg:#f8f8f7;--card:#fff;--border:#e8e7e3;--ink:#191918;--body:#3f3f3c;--muted:#84837d;
--accent:#996c1f;--accent-ink:#7a5416;--accent-bg:rgba(153,108,31,.08);--good:#188351;--good-bg:rgba(24,131,81,.09);
--bad:#cc3f2f;--bad-bg:rgba(204,63,47,.08);--sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Inter","Helvetica Neue",Arial,sans-serif;
--mono:ui-monospace,"SF Mono","Cascadia Code",Consolas,monospace;--r:12px;--r-s:8px;--shadow:0 1px 2px rgba(25,25,24,.04)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--body);font:15px/1.5 var(--sans)}
a{color:var(--accent-ink)}.wrap{max-width:820px;margin:0 auto;padding:28px 20px 60px}
.top{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:22px}
.top a.back{font-size:14px;text-decoration:none}
h1{font-size:26px;margin:0 0 4px;color:var(--ink);letter-spacing:-.01em}.sub{color:var(--muted);margin:0 0 22px}
.card{background:var(--card);border:1px solid var(--border);border-radius:var(--r);padding:20px 22px;margin-bottom:16px;box-shadow:var(--shadow)}
.card h2{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:0 0 14px;font-weight:600}
.row{display:flex;gap:18px;align-items:center;flex-wrap:wrap}.avatar{width:72px;height:72px;border-radius:50%;object-fit:cover;border:1px solid var(--border);background:#eee}
.name{font-size:20px;color:var(--ink);font-weight:600;margin:0}.handle{color:var(--muted);margin:0}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:6px 18px;margin:0}.kv dt{color:var(--muted)}.kv dd{margin:0;color:var(--ink)}
.chips{display:flex;flex-wrap:wrap;gap:8px}.chip{border:1px solid var(--border);border-radius:999px;padding:5px 12px;font-family:var(--mono);font-size:13px;background:#fafaf9}
.chip.ok{border-color:rgba(24,131,81,.35);background:var(--good-bg);color:var(--good)}
.btn{display:inline-block;border:1px solid var(--accent);background:var(--accent);color:#fff;border-radius:var(--r-s);padding:11px 18px;font-weight:600;text-decoration:none;font-size:15px;cursor:pointer;font-family:inherit}
.btn.secondary{background:#fff;color:var(--accent-ink)}.btn.big{padding:14px 24px;font-size:17px}
.btn:disabled{opacity:.5;cursor:default}
.banner{border-radius:var(--r);padding:16px 18px;margin-bottom:16px;border:1px solid}
.banner.good{background:var(--good-bg);border-color:rgba(24,131,81,.3);color:#0f5c38}.banner.bad{background:var(--bad-bg);border-color:rgba(204,63,47,.3);color:#8f2a1f}
.banner ul{margin:8px 0 0;padding-left:20px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:10px}
.grid a{display:block;aspect-ratio:1;border-radius:var(--r-s);overflow:hidden;border:1px solid var(--border);background:#eee}
.grid img{width:100%;height:100%;object-fit:cover;display:block}
.actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}form.inline{display:inline}
label{display:block;font-weight:600;color:var(--ink);margin:14px 0 6px}input[type=text],input[type=password]{width:100%;padding:10px 12px;border:1px solid var(--border);border-radius:var(--r-s);font:inherit;font-family:var(--mono)}
code,.mono{font-family:var(--mono);font-size:13px}.copy{background:#fafaf9;border:1px solid var(--border);border-radius:var(--r-s);padding:8px 10px;word-break:break-all;margin:6px 0 10px}
.muted{color:var(--muted)}.small{font-size:13px}.step{display:flex;gap:10px;align-items:flex-start;margin:6px 0}.step b{color:var(--ink)}
.ok{color:var(--good);font-weight:700}.err{color:var(--bad);font-weight:700}
"""


def page(title, body, back=True, nav_html=None):
    nav = nav_html if nav_html is not None else (f'<a class="back" href="{DASHBOARD_URL}">← Back to dashboard</a>' if back else "")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)} · Labs OS</title>
<style>{CSS}</style></head><body><div class="wrap">
<div class="top"><div><h1>{html.escape(title)}</h1></div>{nav}</div>
{body}
</div></body></html>"""


def esc(v):
    return html.escape("" if v is None else str(v))


def fmt_dt(iso):
    if not iso:
        return "—"
    try:
        dt = datetime.fromisoformat(iso).astimezone()
        return dt.strftime("%d %b %Y, %H:%M")
    except ValueError:
        return iso


def render_status(conn, env, banner_html=""):
    configured = bool(env.get("IG_APP_ID") and env.get("IG_APP_SECRET"))
    connected = bool(store.token_value(conn))
    acct = conn.get("account") or {}
    parts = [banner_html]

    if not configured:
        parts.append("""<div class="card"><h2>Step 1 of 3 · App credentials</h2>
<p>This screen needs the <b>Instagram app ID</b> and <b>Instagram app secret</b> from the Meta App Dashboard
(Instagram → API setup with Instagram business login).</p>
<div class="actions"><a class="btn" href="setup">Enter app credentials</a></div></div>""")
        return page("Instagram connection", "".join(parts))

    if not connected:
        parts.append(f"""<div class="card"><h2>Step 2 of 3 · Authorise the app</h2>
<p>Click the button, log in to Instagram as the business account, and approve the three permissions
this app asks for. Nothing is stored until Instagram sends you back here.</p>
<div class="actions"><a class="btn big" href="start">Connect Instagram</a>
<a class="btn secondary" href="setup">App credentials</a></div>
<p class="small muted" style="margin-top:14px">Permissions requested: {" · ".join(f"<code>{s}</code>" for s in store.SCOPES)}</p></div>""")
        return page("Instagram connection", "".join(parts))

    tok = conn.get("token") or {}
    left = store.days_left(conn)
    left_txt = "—" if left is None else (f"{left:.0f} days" if left > 1 else "expiring")
    left_cls = "ok" if (left or 0) > 7 else "err"
    # show the three we ask for; the product may return extra scopes it is configured with
    granted_all = conn.get("permissions_granted") or store.SCOPES
    granted = [s for s in store.SCOPES if s in granted_all] or granted_all
    wh = conn.get("webhooks") or {}
    subscribed = set(wh.get("subscribed") or [])
    media = conn.get("media") or []
    n8n = conn.get("n8n") or {}

    parts.append(f"""<div class="card"><h2>Connected Instagram account</h2>
<div class="row"><img class="avatar" src="{esc(acct.get('profile_picture_url'))}" alt="">
<div><p class="name">{esc(acct.get('name') or acct.get('username'))}</p><p class="handle">@{esc(acct.get('username'))} · {esc(acct.get('account_type') or 'professional account')}</p></div></div>
<dl class="kv" style="margin-top:16px">
<dt>Instagram account ID</dt><dd class="mono">{esc(acct.get('user_id') or '—')}</dd>
<dt>App-scoped user ID</dt><dd class="mono">{esc(acct.get('id'))}</dd>
<dt>Followers · posts</dt><dd>{esc(acct.get('followers_count'))} · {esc(acct.get('media_count'))}</dd>
<dt>Connected</dt><dd>{esc(fmt_dt(conn.get('connected_at')))}{(' by ' + esc(conn.get('connected_by'))) if conn.get('connected_by') else ''}</dd>
<dt>Last live check</dt><dd>{esc(fmt_dt(tok.get('last_check_at')))} · <span class="{'ok' if tok.get('last_check_ok') else 'err'}">{'OK' if tok.get('last_check_ok') else 'failed'}</span></dd>
</dl>
<div class="actions">
<form class="inline" method="post" action="recheck"><button class="btn secondary" type="submit">Re-check connection</button></form>
<a class="btn secondary" href="start">Reconnect</a>
</div></div>""")

    parts.append(f"""<div class="card"><h2>Permissions granted to this app</h2>
<div class="chips">{"".join(f'<span class="chip ok">✓ {esc(p)}</span>' for p in granted)}</div>
<p class="small muted" style="margin:12px 0 0">instagram_business_basic reads the account and its posts · instagram_business_manage_messages
receives and answers Direct messages · instagram_business_manage_comments reads and replies to comments on our posts.</p></div>""")

    parts.append(f"""<div class="card"><h2>Webhook subscription</h2>
<p class="small">Instagram delivers events for this account to <code>{esc(WEBHOOK_CALLBACK)}</code>.</p>
<div class="chips">{"".join(f'<span class="chip {"ok" if f in subscribed else ""}">{"✓ " if f in subscribed else "· "}{esc(f)}</span>' for f in store.WEBHOOK_FIELDS)}</div>
<p class="small muted" style="margin:10px 0 0">Checked {esc(fmt_dt(wh.get('checked_at')))}</p></div>""")

    if media:
        cells = "".join(
            f'<a href="{esc(m.get("permalink"))}" target="_blank" rel="noopener" title="{esc(m.get("caption"))}">'
            f'<img src="{esc(m.get("thumb"))}" alt="{esc(m.get("caption"))}"></a>' for m in media)
        parts.append(f"""<div class="card"><h2>Recent posts, read from the account</h2><div class="grid">{cells}</div>
<p class="small muted" style="margin:10px 0 0">These are matched to products so a comment or message about a reel gets the right watch.</p></div>""")

    parts.append(f"""<div class="card"><h2>Access token</h2>
<dl class="kv">
<dt>Issued</dt><dd>{esc(fmt_dt(tok.get('issued_at')))}</dd>
<dt>Valid until</dt><dd>{esc(fmt_dt(tok.get('expires_at')))} · <span class="{left_cls}">{left_txt}</span></dd>
<dt>Last refresh</dt><dd>{esc(fmt_dt(tok.get('last_refresh_at')))}</dd>
<dt>Automation (n8n)</dt><dd>{('updated ' + esc(fmt_dt(n8n.get('pushed_at')))) if n8n.get('pushed_at') else 'not yet activated'}</dd>
</dl>
<div class="actions"><form class="inline" method="post" action="push-n8n"><button class="btn secondary" type="submit">Activate in automation</button></form></div>
<p class="small muted" style="margin-top:10px">Instagram tokens last 60 days; a scheduled job refreshes this one every 20 days and this page shows the result.</p>
</div>
<p class="small muted"><a href="setup">App credentials</a></p>""")
    return page("Instagram connection", "".join(parts))


# ------------------------------------------------------ reviewer portal ----

def review_nav(logged_in):
    return (f'<a class="back" href="{REVIEW_BROWSER_PREFIX}/logout">Log out</a>' if logged_in else "")


def sign_session(secret, expires):
    mac = hmac.new(secret.encode(), str(expires).encode(), hashlib.sha256).hexdigest()
    return f"{expires}.{mac}"


def session_valid(cookie_header, secret):
    if not cookie_header or not secret:
        return False
    for part in cookie_header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == "mr_session" and "." in v:
            exp, mac = v.split(".", 1)
            try:
                if int(exp) < time.time():
                    return False
            except ValueError:
                return False
            return hmac.compare_digest(sign_session(secret, exp), v)
    return False


def login_allowed(ip):
    now = time.time()
    hits = [t for t in LOGIN_ATTEMPTS.get(ip, []) if now - t < 600]
    LOGIN_ATTEMPTS[ip] = hits
    return len(hits) < 10


def render_review_login(error=""):
    err = f'<div class="banner bad">{esc(error)}</div>' if error else ""
    return page("Timelabs Co APPs · Reviewer access", f"""{err}
<div class="card"><h2>Sign in with the app credentials from the App Review submission</h2>
<form method="post" action="{REVIEW_BROWSER_PREFIX}/login">
<label for="u">Username</label><input type="text" id="u" name="username" autocomplete="username" required>
<label for="p">Password</label><input type="password" id="p" name="password" autocomplete="current-password" required>
<div class="actions"><button class="btn" type="submit">Sign in</button></div>
</form>
<p class="small muted" style="margin-top:14px">This page is for Meta App Review. It lets a reviewer connect their own Instagram
professional account and see the profile information this app reads. Automated replies run on our business account
@timelabs.co only.</p></div>""", nav_html="")


def render_review_home(items, banner_html=""):
    cards = []
    for it in items:
        a = it.get("account") or {}
        media = it.get("media") or []
        cells = "".join(
            f'<a href="{esc(m.get("permalink"))}" target="_blank" rel="noopener" title="{esc(m.get("caption"))}">'
            f'<img src="{esc(m.get("thumb"))}" alt="{esc(m.get("caption"))}"></a>' for m in media)
        cards.append(f"""<div class="card"><h2>Connected Instagram professional account</h2>
<div class="row"><img class="avatar" src="{esc(a.get('profile_picture_url'))}" alt="">
<div><p class="name">{esc(a.get('name') or a.get('username'))}</p><p class="handle">@{esc(a.get('username'))} · {esc(a.get('account_type') or 'professional account')}</p></div></div>
<dl class="kv" style="margin-top:16px">
<dt>Username</dt><dd>@{esc(a.get('username'))}</dd>
<dt>Name</dt><dd>{esc(a.get('name') or '—')}</dd>
<dt>Instagram account ID</dt><dd class="mono">{esc(a.get('user_id') or a.get('id'))}</dd>
<dt>Account type</dt><dd>{esc(a.get('account_type') or '—')}</dd>
<dt>Followers · posts</dt><dd>{esc(a.get('followers_count'))} · {esc(a.get('media_count'))}</dd>
<dt>Connected</dt><dd>{esc(fmt_dt(it.get('connected_at')))}</dd>
</dl>
<div class="chips" style="margin-top:12px">{"".join(f'<span class="chip ok">✓ {esc(p)}</span>' for p in (it.get('permissions_granted') or store.SCOPES))}</div>
{('<h2 style="margin-top:18px">Recent posts read from this account</h2><div class="grid">' + cells + '</div>') if cells else ''}
<div class="actions"><form class="inline" method="post" action="{REVIEW_BROWSER_PREFIX}/disconnect"><input type="hidden" name="id" value="{esc(a.get('id'))}"><button class="btn secondary" type="submit">Disconnect this account</button></form></div>
</div>""")
    # The business account this app serves, read live earlier with instagram_business_basic. Shown so a
    # reviewer sees the profile fields the app displays even before connecting an account of their own.
    biz = store.public_view(store.load_conn())
    ba = biz.get("account") or {}
    bmedia = biz.get("media") or []
    bcells = "".join(
        f'<a href="{esc(m.get("permalink"))}" target="_blank" rel="noopener" title="{esc(m.get("caption"))}">'
        f'<img src="{esc(m.get("thumb"))}" alt="{esc(m.get("caption"))}"></a>' for m in bmedia)
    business_card = f"""<div class="card"><h2>The Instagram professional account this app serves (read with instagram_business_basic)</h2>
<div class="row"><img class="avatar" src="{esc(ba.get('profile_picture_url'))}" alt="">
<div><p class="name">{esc(ba.get('name') or ba.get('username'))}</p><p class="handle">@{esc(ba.get('username'))} · {esc(ba.get('account_type') or 'professional account')}</p></div></div>
<dl class="kv" style="margin-top:16px">
<dt>Username</dt><dd>@{esc(ba.get('username'))}</dd>
<dt>Instagram account ID</dt><dd class="mono">{esc(ba.get('user_id') or ba.get('id'))}</dd>
<dt>Followers · posts</dt><dd>{esc(ba.get('followers_count'))} · {esc(ba.get('media_count'))}</dd>
<dt>Connected by our administrator</dt><dd>{esc(fmt_dt(biz.get('connected_at')))}</dd>
</dl>
{('<h2 style="margin-top:18px">Recent posts read from this account</h2><div class="grid">' + bcells + '</div>') if bcells else ''}
<p class="small muted" style="margin-top:10px">Automated replies to messages and comments run on this account only. Post with automation:
<a href="https://www.instagram.com/reel/DdH5wnVI1ZK/" target="_blank" rel="noopener">instagram.com/reel/DdH5wnVI1ZK</a>, keyword "COD".</p>
</div>""" if ba else ""
    intro = business_card + f"""<div class="card"><h2>Connect your own Instagram professional account</h2>
<p>Timelabs Co APPs is a single-tenant tool for our own account, @timelabs.co. Use the button to connect your Instagram
professional account with Instagram Login and approve the three permissions. The app then reads and shows the account's
profile information and recent posts here (instagram_business_basic). Nothing is posted, messaged or subscribed for accounts
connected on this page.</p>
<div class="actions"><a class="btn big" href="{REVIEW_BROWSER_PREFIX}/start">Connect your Instagram professional account</a></div>
<p class="small muted" style="margin-top:14px">Permissions requested: {" · ".join(f"<code>{s}</code>" for s in store.SCOPES)}</p></div>"""
    return page("Timelabs Co APPs · Reviewer access", banner_html + intro + "".join(cards), nav_html=review_nav(True))


def render_setup(env, saved=False):
    verify = env.get("META_VERIFY_TOKEN", "")
    banner = '<div class="banner good">Saved.</div>' if saved else ""
    review_card = f"""<div class="card"><h2>Reviewer login (App Review "test credentials" field)</h2>
<p class="small">Meta's reviewer signs in here, connects their own Instagram professional account and sees its profile
information. Paste these three lines into the test credentials field of the submission. No Instagram credentials are needed.</p>
<div class="small muted">URL</div><div class="copy mono">{REVIEW_BASE}/</div>
<div class="small muted">Username</div><div class="copy mono">{esc(env.get('REVIEW_USER',''))}</div>
<div class="small muted">Password</div><div class="copy mono">{esc(env.get('REVIEW_PASS',''))}</div>
<form class="inline" method="post" action="setup/review-reset"><button class="btn secondary" type="submit">Generate a new password</button></form>
</div>"""
    return page("App credentials", f"""{banner}{review_card}
<div class="card"><h2>From Meta App Dashboard → Instagram → API setup with Instagram business login</h2>
<form method="post" action="setup">
<label for="id">Instagram app ID</label><input type="text" id="id" name="ig_app_id" value="{esc(env.get('IG_APP_ID',''))}" autocomplete="off" required>
<label for="secret">Instagram app secret {('<span class="muted small">(saved; leave blank to keep)</span>' if env.get('IG_APP_SECRET') else '')}</label>
<input type="password" id="secret" name="ig_app_secret" autocomplete="off" {'placeholder="••••••••••••"' if env.get('IG_APP_SECRET') else 'required'}>
<div class="actions"><button class="btn" type="submit">Save</button><a class="btn secondary" href="./">Back</a></div>
</form></div>
<div class="card"><h2>Paste these into Meta's "Business login settings"</h2>
<div class="small muted">OAuth redirect URI</div><div class="copy mono">{REDIRECT_URI}</div>
<div class="small muted">Deauthorize callback URL</div><div class="copy mono">{PUBLIC_BASE}/deauthorize</div>
<div class="small muted">Data deletion request URL</div><div class="copy mono">{PUBLIC_BASE}/data-deletion</div>
</div>
<div class="card"><h2>Paste these into Meta's "Configure webhooks"</h2>
<div class="small muted">Callback URL</div><div class="copy mono">{WEBHOOK_CALLBACK}</div>
<div class="small muted">Webhook verify token</div><div class="copy mono">{esc(verify) or '<span class="err">missing: META_VERIFY_TOKEN not in .env</span>'}</div>
<div class="small muted">Fields to subscribe</div><div class="copy mono">{", ".join(store.WEBHOOK_FIELDS)}</div>
</div>""")


# --------------------------------------------------------------- handler ----

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "meta-connect/1.0"

    # ---- plumbing
    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _form(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode() if n else ""
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    def _who(self):
        return self.headers.get("X-Labs-Email", "")

    def log_message(self, fmt, *args):
        # default logger prints the request line including ?code=...; strip queries
        try:
            line = args[0].split("?")[0] if args else ""
            print(f"{self.address_string()} {line} {' '.join(str(a) for a in args[1:])}", flush=True)
        except Exception:  # noqa: BLE001
            pass

    # ---- GET
    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        path = u.path.rstrip("/") or "/"
        env = store.read_env()
        if path == "/review" or path.startswith("/review/"):
            return self.review_get(path, q, env)
        if path == "/":
            banner = ""
            if q.get("saved"):
                banner = '<div class="banner good">App credentials saved.</div>'
            if q.get("pushed") == "ok":
                banner = '<div class="banner good">The automation now uses this token.</div>'
            elif q.get("pushed") == "fail":
                banner = f'<div class="banner bad">Could not update the automation credential: {esc(q.get("msg",""))}</div>'
            if q.get("rechecked"):
                banner = '<div class="banner good">Live check completed.</div>'
            return self._send(200, render_status(store.load_conn(), env, banner))
        if path == "/setup":
            return self._send(200, render_setup(env, saved=bool(q.get("saved"))))
        if path == "/start":
            return self.start_login(env)
        if path == "/callback":
            return self.callback(q, env)
        if path == "/status.json":
            conn = store.load_conn()
            view = store.public_view(conn)
            return self._send(200, json.dumps({
                "configured": bool(env.get("IG_APP_ID") and env.get("IG_APP_SECRET")),
                "connected": bool(store.token_value(conn)),
                "account": view.get("account"),
                "token": view.get("token"),
                "days_left": store.days_left(conn),
                "webhooks": view.get("webhooks"),
                "n8n": view.get("n8n"),
            }), "application/json")
        if path == "/deletion-status":
            return self.deletion_status(q)
        if path == "/healthz":
            return self._send(200, "ok", "text/plain")
        return self._send(404, page("Not found", '<div class="card">No such page.</div>'))

    # ---- POST
    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
        env = store.read_env()
        if path.startswith("/review/"):
            return self.review_post(path, env)
        if path == "/setup/review-reset":
            store.write_env({"REVIEW_PASS": secrets.token_urlsafe(15)})
            print(f"reviewer password regenerated by {self._who() or 'unknown'}", flush=True)
            return self._redirect("../setup?saved=1")
        if path == "/setup":
            f = self._form()
            updates = {"IG_APP_ID": f.get("ig_app_id", "").strip()}
            if f.get("ig_app_secret", "").strip():
                updates["IG_APP_SECRET"] = f["ig_app_secret"].strip()
            if not updates["IG_APP_ID"]:
                return self._send(400, render_setup(env))
            store.write_env(updates)
            print(f"setup saved by {self._who() or 'unknown'}", flush=True)
            return self._redirect("./?saved=1")
        if path == "/recheck":
            return self.recheck()
        if path == "/push-n8n":
            conn = store.load_conn()
            ok, msg = store.push_token_to_n8n(store.token_value(conn))
            conn.setdefault("n8n", {})
            conn["n8n"]["result"] = msg
            if ok:
                conn["n8n"]["pushed_at"] = store.now_iso()
            store.add_event(conn, "n8n_push", "ok" if ok else msg)
            store.save_conn(conn)
            return self._redirect("./?pushed=ok" if ok else "./?pushed=fail&msg=" + urllib.parse.quote(msg[:120]))
        if path == "/deauthorize":
            return self.deauthorize(env)
        if path == "/data-deletion":
            return self.data_deletion(env)
        return self._send(404, "not found", "text/plain")

    # ---- reviewer portal
    def _review_authed(self, env):
        return session_valid(self.headers.get("Cookie", ""), env.get("REVIEW_SECRET", ""))

    def review_get(self, path, q, env):
        env = store.ensure_review_credentials()
        authed = self._review_authed(env)
        if path in ("/review", "/review/login"):
            if authed:
                return self._redirect(f"{REVIEW_BROWSER_PREFIX}/home")
            return self._send(200, render_review_login())
        if path == "/review/logout":
            self.send_response(303)
            self.send_header("Location", f"{REVIEW_BROWSER_PREFIX}/")
            self.send_header("Set-Cookie", "mr_session=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if not authed:
            return self._redirect(f"{REVIEW_BROWSER_PREFIX}/")
        if path == "/review/home":
            banner = ""
            if q.get("connected"):
                banner = ('<div class="banner good"><b>Instagram account connected.</b> Its profile information and recent '
                          'posts were read with instagram_business_basic and are shown below.</div>')
            if q.get("error"):
                banner = f'<div class="banner bad">{esc(q.get("error"))}</div>'
            return self._send(200, render_review_home(store.load_review(), banner))
        if path == "/review/start":
            return self.start_login(env, kind="review")
        return self._send(404, page("Not found", '<div class="card">No such page.</div>', nav_html=""))

    def review_post(self, path, env):
        env = store.ensure_review_credentials()
        if path == "/review/login":
            ip = self.headers.get("X-Real-IP") or self.client_address[0]
            if not login_allowed(ip):
                return self._send(429, render_review_login("Too many attempts. Try again in ten minutes."))
            LOGIN_ATTEMPTS.setdefault(ip, []).append(time.time())
            f = self._form()
            ok_user = hmac.compare_digest(f.get("username", ""), env.get("REVIEW_USER", ""))
            ok_pass = hmac.compare_digest(f.get("password", ""), env.get("REVIEW_PASS", ""))
            if not (ok_user and ok_pass):
                print(f"reviewer login failed from {ip}", flush=True)
                return self._send(401, render_review_login("Wrong username or password."))
            expires = int(time.time()) + REVIEW_SESSION_TTL
            self.send_response(303)
            self.send_header("Location", f"{REVIEW_BROWSER_PREFIX}/home")
            self.send_header("Set-Cookie", f"mr_session={sign_session(env['REVIEW_SECRET'], expires)}; Path=/; "
                                           f"Max-Age={REVIEW_SESSION_TTL}; Secure; HttpOnly; SameSite=Lax")
            self.send_header("Content-Length", "0")
            self.end_headers()
            print(f"reviewer login ok from {ip}", flush=True)
            return None
        if not self._review_authed(env):
            return self._redirect(f"{REVIEW_BROWSER_PREFIX}/")
        if path == "/review/disconnect":
            f = self._form()
            items = [it for it in store.load_review() if str((it.get("account") or {}).get("id")) != f.get("id", "")]
            store.save_review(items)
            return self._redirect(f"{REVIEW_BROWSER_PREFIX}/home")
        return self._send(404, "not found", "text/plain")

    # ---- flows
    def start_login(self, env, kind="admin"):
        if not (env.get("IG_APP_ID") and env.get("IG_APP_SECRET")):
            return self._redirect("setup" if kind == "admin" else f"{REVIEW_BROWSER_PREFIX}/home?error=app+credentials+missing")
        state = secrets.token_urlsafe(24)
        now = time.time()
        with STATES_LOCK:
            for k, v in list(STATES.items()):
                if now - v[0] > STATE_TTL:
                    STATES.pop(k, None)
            STATES[state] = (now, kind)
        url = store.AUTHORIZE_URL + "?" + urllib.parse.urlencode({
            "client_id": env["IG_APP_ID"],
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "scope": ",".join(store.SCOPES),
            "state": state,
            "enable_fb_login": "0",
            "force_reauth": "true",
        })
        return self._redirect(url)

    def callback(self, q, env):
        if q.get("error"):
            body = (f'<div class="banner bad">Instagram returned <b>{esc(q.get("error"))}</b>: '
                    f'{esc(q.get("error_description") or q.get("error_reason") or "")}</div>'
                    '<div class="actions"><a class="btn" href="./">Back</a></div>')
            return self._send(400, page("Connection not completed", body))
        state = q.get("state", "")
        with STATES_LOCK:
            entry = STATES.pop(state, None)
        if not entry or time.time() - entry[0] > STATE_TTL:
            return self._send(400, page("Connection not completed",
                                        '<div class="banner bad">This login link has expired or was not started from this page. '
                                        'Start again from the connection screen.</div><div class="actions"><a class="btn" href="./">Back</a></div>'))
        code = (q.get("code") or "").replace("#_", "")
        if entry[1] == "review":
            return self.review_callback(code, env)
        steps = []
        # Steps 1 and 2 are the login itself; if they fail there is nothing to keep.
        try:
            token, expires_in, app_user_id, perms = exchange_code(code, env)
            steps.append(("Logged in and authorised", "a 60-day access token was issued to this app"))
            acct = read_account(token)
            steps.append((f"Account confirmed: @{acct.get('username')}", f"Instagram account ID {acct.get('user_id') or acct.get('id')}"))
        except (GraphError, requests.RequestException, KeyError) as e:
            done = "".join(f'<li>{esc(a)} <span class="muted">· {esc(b)}</span></li>' for a, b in steps)
            body = (f'<div class="banner bad"><b>Stopped at step {len(steps) + 1}.</b> {esc(str(e))}<ul>{done}</ul></div>'
                    '<div class="actions"><a class="btn" href="start">Try again</a><a class="btn secondary" href="./">Back</a></div>')
            print(f"callback failed at step {len(steps) + 1}: {type(e).__name__}: {str(e)[:220]}", flush=True)
            return self._send(502, page("Connection not completed", body))

        # Steps 3 and 4 are best effort: the connection is kept even if one of them complains,
        # and the page says exactly what did not work so it can be fixed and re-checked.
        warnings = []
        subscribed, sub_errors = [], {}
        try:
            subscribed, sub_errors = subscribe_webhooks(token)
            if subscribed:
                steps.append(("Webhook subscription active", ", ".join(subscribed)))
            for f, err in sub_errors.items():
                warnings.append(f"Webhook field '{f}' was not accepted: {err}")
            if not subscribed and not sub_errors:
                warnings.append("Webhook subscription returned no fields; check the webhook configuration in the App Dashboard.")
        except (GraphError, requests.RequestException) as e:
            warnings.append(f"Webhook subscription could not be read: {str(e)[:200]}")
            print(f"subscribed_apps read failed: {str(e)[:220]}", flush=True)
        media = []
        try:
            media = read_media(token)
            steps.append((f"{len(media)} recent posts read", "shown below"))
        except (GraphError, requests.RequestException) as e:
            warnings.append(f"Recent posts could not be read: {str(e)[:200]}")
            print(f"media read failed: {str(e)[:220]}", flush=True)

        conn = store.load_conn()
        # A reconnect on an already-activated connection hands the new token to the automation at once,
        # so the bot never keeps running on a token the admin has just replaced.
        was_active = bool((conn.get("n8n") or {}).get("pushed_at"))
        conn.update({
            "app": {"instagram_app_id": env["IG_APP_ID"]},
            "connected_at": store.now_iso(),
            "connected_by": self._who(),
            "account": {
                "id": acct.get("id"), "user_id": acct.get("user_id") or app_user_id,
                "username": acct.get("username"), "name": acct.get("name"),
                "profile_picture_url": acct.get("profile_picture_url"),
                "account_type": acct.get("account_type"),
                "followers_count": acct.get("followers_count"), "media_count": acct.get("media_count"),
            },
            "permissions_granted": perms or store.SCOPES,
            "token": {
                "value": token, "type": "bearer",
                "issued_at": store.now_iso(), "expires_at": store.iso_in(expires_in),
                "last_refresh_at": None, "last_check_at": store.now_iso(), "last_check_ok": True,
            },
            "webhooks": {"requested": store.WEBHOOK_FIELDS, "subscribed": subscribed, "errors": sub_errors,
                         "checked_at": store.now_iso()},
            "media": media,
            "revoked_at": None,
        })
        store.add_event(conn, "connected", f"@{acct.get('username')} by {self._who() or 'admin'}")
        if was_active:
            pushed, msg = store.push_token_to_n8n(token)
            conn.setdefault("n8n", {})["result"] = msg
            if pushed:
                conn["n8n"]["pushed_at"] = store.now_iso()
                steps.append(("Automation updated", "the message and comment workflows now use this token"))
            else:
                warnings.append(f"Automation credential not updated: {msg}")
            store.add_event(conn, "n8n_push", "ok (reconnect)" if pushed else msg)
        for w in warnings:
            store.add_event(conn, "warning", w[:200])
        store.save_conn(conn)
        print(f"connected @{acct.get('username')} by {self._who() or 'unknown'}; warnings={len(warnings)}", flush=True)
        done = "".join(f'<li><b>{esc(a)}</b> <span class="muted">· {esc(b)}</span></li>' for a, b in steps)
        banner = f'<div class="banner good"><b>Instagram connected.</b><ul>{done}</ul></div>'
        if warnings:
            banner += ('<div class="banner bad"><b>Needs attention</b><ul>'
                       + "".join(f"<li>{esc(w)}</li>" for w in warnings) + "</ul></div>")
        return self._send(200, render_status(conn, env, banner))

    def review_callback(self, code, env):
        """Reviewer sandbox: read the account and its media, store, show. No webhook subscription, no automation."""
        try:
            token, expires_in, app_user_id, perms = exchange_code(code, env)
            acct = read_account(token)
            media = []
            try:
                media = read_media(token)
            except (GraphError, requests.RequestException) as e:
                print(f"review media read failed: {str(e)[:200]}", flush=True)
        except (GraphError, requests.RequestException, KeyError) as e:
            print(f"review callback failed: {type(e).__name__}: {str(e)[:220]}", flush=True)
            return self._redirect(f"{REVIEW_BROWSER_PREFIX}/home?error=" + urllib.parse.quote(f"Instagram did not complete the connection: {str(e)[:160]}"))
        items = [it for it in store.load_review() if str((it.get("account") or {}).get("id")) != str(acct.get("id"))]
        items.append({
            "connected_at": store.now_iso(),
            "account": {k: acct.get(k) for k in ("id", "user_id", "username", "name", "profile_picture_url",
                                                 "account_type", "followers_count", "media_count")},
            "permissions_granted": perms or store.SCOPES,
            "media": media,
            "token": {"value": token, "expires_at": store.iso_in(expires_in)},
        })
        store.save_review(items[-10:])
        print(f"reviewer connected @{acct.get('username')}", flush=True)
        return self._redirect(f"{REVIEW_BROWSER_PREFIX}/home?connected=1")

    def recheck(self):
        conn = store.load_conn()
        token = store.token_value(conn)
        if not token:
            return self._redirect("./")
        try:
            acct = read_account(token)
            conn["account"].update({k: acct.get(k) for k in
                                    ("username", "name", "profile_picture_url", "followers_count", "media_count", "account_type")})
            # re-assert the subscription too, so a field that was fixed in the dashboard gets picked up
            fields, sub_errors = subscribe_webhooks(token)
            conn["webhooks"] = {"requested": store.WEBHOOK_FIELDS, "subscribed": fields, "errors": sub_errors,
                                "checked_at": store.now_iso()}
            conn["media"] = read_media(token)
            conn["token"]["last_check_at"] = store.now_iso()
            conn["token"]["last_check_ok"] = True
            store.add_event(conn, "recheck", "ok")
        except (GraphError, requests.RequestException) as e:
            conn["token"]["last_check_at"] = store.now_iso()
            conn["token"]["last_check_ok"] = False
            store.add_event(conn, "recheck", str(e)[:200])
        store.save_conn(conn)
        return self._redirect("./?rechecked=1")

    # ---- Meta callbacks (public)
    def deauthorize(self, env):
        f = self._form()
        payload = parse_signed_request(f.get("signed_request", ""), env.get("IG_APP_SECRET", ""))
        if payload is None:
            return self._send(400, "bad signature", "text/plain")
        conn = store.load_conn()
        uid = str(payload.get("user_id", ""))
        store.add_event(conn, "deauthorized", f"user {uid}")
        if uid and uid == str((conn.get("account") or {}).get("user_id")):
            conn["revoked_at"] = store.now_iso()
            conn["token"] = {**(conn.get("token") or {}), "value": ""}
        store.save_conn(conn)
        print(f"deauthorize received for user {uid}", flush=True)
        return self._send(200, "ok", "text/plain")

    def data_deletion(self, env):
        f = self._form()
        payload = parse_signed_request(f.get("signed_request", ""), env.get("IG_APP_SECRET", ""))
        if payload is None:
            return self._send(400, "bad signature", "text/plain")
        uid = str(payload.get("user_id", ""))
        code = store.new_confirmation_code()
        items = store.load_deletions()
        items.append({"code": code, "user_id": uid, "at": store.now_iso(), "status": "completed"})
        store.save_deletions(items[-200:])
        conn = store.load_conn()
        if uid and uid == str((conn.get("account") or {}).get("user_id")):
            # the only data we hold about the authorising user is the connection itself
            store.save_conn({"events": [{"at": store.now_iso(), "kind": "deleted", "detail": f"user {uid}"}]})
        print(f"data deletion request for user {uid} -> {code}", flush=True)
        return self._send(200, json.dumps({
            "url": f"{PUBLIC_BASE}/deletion-status?code={code}",
            "confirmation_code": code,
        }), "application/json")

    def deletion_status(self, q):
        code = q.get("code", "")
        item = next((i for i in store.load_deletions() if i.get("code") == code), None)
        if not item:
            return self._send(404, page("Deletion request", '<div class="card">No request with this code.</div>', back=False))
        body = (f'<div class="card"><h2>Data deletion request</h2><dl class="kv"><dt>Confirmation code</dt><dd class="mono">{esc(code)}</dd>'
                f'<dt>Received</dt><dd>{esc(fmt_dt(item.get("at")))}</dd><dt>Status</dt><dd class="ok">{esc(item.get("status"))}</dd></dl>'
                '<p class="small muted">All data this app held about the requesting account has been removed.</p></div>')
        return self._send(200, page("Deletion request", body, back=False))


def main():
    store.ensure_review_credentials()
    server = http.server.ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"meta-connect listening on {HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
