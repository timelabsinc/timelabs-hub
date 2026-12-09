#!/usr/bin/env python3
"""Shared store for the Instagram Login connection: token, account, webhook state.

One file, /root/ops-dashboard/data/ig_connection.json (mode 0600, never served), read by
meta_connect_server.py (writes it after Business Login), ig_token_refresh.py (60-day refresh),
ig_avatar_server.py (needs the token) and ig_login_migrate.py (pushes the token into n8n).

The n8n side has exactly one credential every Graph node uses, "Header Auth account"
(id pL9aqJGx6GNsBoIy, header "Authorization: Bearer <token>"). push_token_to_n8n() updates it through
the n8n CLI (`n8n import:credentials` upserts by id and encrypts on the way in), so no token is ever
typed or pasted by a person.
"""
import json
import os
import secrets
import subprocess
import tempfile
import time
from datetime import datetime, timezone, timedelta

BASE = "/root/ops-dashboard"
ENV_PATH = os.path.join(BASE, ".env")
DATA_DIR = os.path.join(BASE, "data")
CONN_PATH = os.path.join(DATA_DIR, "ig_connection.json")
DELETION_PATH = os.path.join(DATA_DIR, "ig_deletion_requests.json")
# Reviewer sandbox: Instagram professional accounts a Meta reviewer connects through /meta-review/.
# Kept apart from the business connection above; no automation ever runs on these.
REVIEW_CONN_PATH = os.path.join(DATA_DIR, "ig_review_connections.json")

N8N_CONTAINER = "n8n-stack-n8n-1"
N8N_DATA_DIR = "/opt/n8n-stack/n8n_data"          # bind-mounted at /home/node/.n8n inside the container
N8N_DATA_DIR_IN_CONTAINER = "/home/node/.n8n"
N8N_CRED_ID = "pL9aqJGx6GNsBoIy"                   # "Header Auth account"
N8N_CRED_NAME = "Header Auth account"

GRAPH_VERSION = "v21.0"
GRAPH = f"https://graph.instagram.com/{GRAPH_VERSION}"
AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
SHORT_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
LONG_TOKEN_URL = "https://graph.instagram.com/access_token"
REFRESH_URL = "https://graph.instagram.com/refresh_access_token"

SCOPES = [
    "instagram_business_basic",
    "instagram_business_manage_messages",
    "instagram_business_manage_comments",
]
# What the automation listens to. messages/comments carry the bot; the rest are receipts and
# reactions AI-1 already understands from the Page-era subscription. Names are the Instagram
# object's own (Meta's error on 2026-09-17 listed them: agent_messages, messages,
# messaging_postbacks, messaging_seen, messaging_handover, messaging_referral, messaging_optins,
# message_reactions, message_edit, ... comments), not the Messenger-style plurals.
WEBHOOK_FIELDS = [
    "messages",
    "messaging_postbacks",
    "messaging_seen",
    "message_reactions",
    "messaging_referral",
    "comments",
]


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def iso_in(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=int(seconds))).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- .env ----

def read_env():
    env = {}
    if not os.path.exists(ENV_PATH):
        return env
    with open(ENV_PATH) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def write_env(updates):
    """Update or append keys, keep everything else byte-for-byte, keep mode 0600."""
    lines = []
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH) as f:
            lines = f.read().splitlines()
    seen = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.startswith("#") else None
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    _atomic_write(ENV_PATH, "\n".join(out) + "\n")


# ---------------------------------------------------------- connection ----

def load_conn():
    try:
        with open(CONN_PATH) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        return {}


def save_conn(conn):
    os.makedirs(DATA_DIR, exist_ok=True)
    _atomic_write(CONN_PATH, json.dumps(conn, indent=2, ensure_ascii=False))


def add_event(conn, kind, detail=""):
    events = conn.setdefault("events", [])
    events.append({"at": now_iso(), "kind": kind, "detail": detail})
    del events[:-30]


def token_value(conn=None):
    conn = conn if conn is not None else load_conn()
    return (conn.get("token") or {}).get("value") or ""


def public_view(conn):
    """Everything except secrets, for status.json and templates."""
    view = json.loads(json.dumps(conn))
    tok = view.get("token") or {}
    tok.pop("value", None)
    view["token"] = tok
    return view


def days_left(conn):
    exp = (conn.get("token") or {}).get("expires_at")
    if not exp:
        return None
    try:
        dt = datetime.fromisoformat(exp)
    except ValueError:
        return None
    return round((dt - datetime.now(timezone.utc)).total_seconds() / 86400, 1)


# ---------------------------------------------------- reviewer sandbox ----

def load_review():
    try:
        with open(REVIEW_CONN_PATH) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_review(items):
    os.makedirs(DATA_DIR, exist_ok=True)
    _atomic_write(REVIEW_CONN_PATH, json.dumps(items, indent=2, ensure_ascii=False))


def ensure_review_credentials():
    """Reviewer login for /meta-review/ (app credentials Meta asks for). Created once, kept in .env."""
    env = read_env()
    updates = {}
    if not env.get("REVIEW_USER"):
        updates["REVIEW_USER"] = "meta-reviewer"
    if not env.get("REVIEW_PASS"):
        updates["REVIEW_PASS"] = secrets.token_urlsafe(15)
    if not env.get("REVIEW_SECRET"):
        updates["REVIEW_SECRET"] = secrets.token_hex(32)
    if updates:
        write_env(updates)
        env.update(updates)
    return env


# ------------------------------------------------------- deletion log ----

def load_deletions():
    try:
        with open(DELETION_PATH) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_deletions(items):
    os.makedirs(DATA_DIR, exist_ok=True)
    _atomic_write(DELETION_PATH, json.dumps(items, indent=2))


def new_confirmation_code():
    return secrets.token_hex(6)


# ---------------------------------------------------------------- n8n ----

def push_token_to_n8n(token, cred_id=N8N_CRED_ID, cred_name=N8N_CRED_NAME):
    """Write the token into n8n's Header Auth credential via the CLI. Returns (ok, message)."""
    if not token:
        return False, "no token to push"
    payload = [{
        "id": cred_id,
        "name": cred_name,
        "type": "httpHeaderAuth",
        "data": {"name": "Authorization", "value": f"Bearer {token}"},
    }]
    fname = f".cred-import-{secrets.token_hex(4)}.json"
    host_path = os.path.join(N8N_DATA_DIR, fname)
    container_path = f"{N8N_DATA_DIR_IN_CONTAINER}/{fname}"
    try:
        fd = os.open(host_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f)
        # the container runs as uid 1000 (node); it must be able to read the file
        os.chown(host_path, 1000, 1000)
        proc = subprocess.run(
            ["docker", "exec", N8N_CONTAINER, "n8n", "import:credentials", f"--input={container_path}"],
            capture_output=True, text=True, timeout=120,
        )
        out = (proc.stdout + proc.stderr).strip()
        # never let a token leak through the CLI echo
        out = out.replace(token, "<token>")
        if proc.returncode != 0:
            return False, f"n8n import:credentials failed ({proc.returncode}): {out[-400:]}"
        return True, out[-300:] or "imported"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"
    finally:
        try:
            os.remove(host_path)
        except FileNotFoundError:
            pass


# -------------------------------------------------------------- utils ----

def _atomic_write(path, text):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


if __name__ == "__main__":
    conn = load_conn()
    view = public_view(conn)
    print(json.dumps({
        "connected": bool(token_value(conn)),
        "account": view.get("account"),
        "token": view.get("token"),
        "days_left": days_left(conn),
        "webhooks": view.get("webhooks"),
        "n8n": view.get("n8n"),
    }, indent=2))
