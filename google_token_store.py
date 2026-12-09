#!/usr/bin/env python3
"""Atomic, cross-process access to the shared Google OAuth credential.

Drop, Sheets/order mirroring, the Shopify order sync, and nightly backup all
use the same refresh token.  Refreshing independently lets two processes
overwrite one another or truncate the only credential during an in-place
write, so every reader/refresher/writer goes through this small stdlib module.
"""
import fcntl
import json
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request

TOKEN_PATH = "/root/ops-dashboard/.gdrive-token.json"
OAUTH_CLIENT = "/root/oauth-client.json"
LOCK_PATH = "/root/ops-dashboard/data/.gdrive-token.lock"

# A "slot" is a second, independent Google connection under the same OAuth
# client. Added 2026-08-16 because the meeting notes live in the business
# account's inbox while every existing sheet was created by the app under the
# personal account — and `drive.file` only grants access to files the app
# created *under that account*, so re-pointing the one shared token at the
# business account would have silently orphaned the Operations Master and
# Network 21 sheets. Two slots, two accounts, nothing else changes.
# slot=None is the original shared credential and behaves exactly as before.
_SLOT_RE = r"[a-z0-9_]{1,24}"


def _paths(slot=None):
    if not slot:
        return TOKEN_PATH, LOCK_PATH
    if not re.fullmatch(_SLOT_RE, str(slot)):
        raise ValueError("bad token slot")
    return (f"/root/ops-dashboard/.gdrive-token-{slot}.json",
            f"/root/ops-dashboard/data/.gdrive-token-{slot}.lock")


def _client():
    try:
        with open(OAUTH_CLIENT) as f:
            raw = json.load(f)
        client = raw.get("web") or raw.get("installed") or {}
        return client.get("client_id"), client.get("client_secret")
    except (OSError, json.JSONDecodeError, AttributeError):
        return None, None


def _read_unlocked(token_path=TOKEN_PATH):
    try:
        with open(token_path) as f:
            token = json.load(f)
        return token if isinstance(token, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_unlocked(token, token_path=TOKEN_PATH):
    directory = os.path.dirname(token_path)
    fd, tmp = tempfile.mkstemp(
        prefix=".gdrive-token.", suffix=".tmp", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(token, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, token_path)
        os.chmod(token_path, 0o600)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def write_token(token, slot=None):
    """Atomically replace a token after an explicit OAuth callback."""
    if not isinstance(token, dict):
        raise ValueError("Google token must be an object")
    token_path, lock_path = _paths(slot)
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    with open(lock_path, "a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        _write_unlocked(token, token_path)


def access_token(log_prefix="[google]", slot=None):
    """Return a valid access token, refreshing exactly once across processes."""
    token_path, lock_path = _paths(slot)
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    with open(lock_path, "a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        token = _read_unlocked(token_path)
        if not token:
            return None
        if token.get("exp", 0) > time.time() + 60:
            return token.get("access_token")
        client_id, client_secret = _client()
        if not client_id or not client_secret or not token.get("refresh_token"):
            return None
        body = urllib.parse.urlencode({
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": token["refresh_token"],
            "grant_type": "refresh_token",
        }).encode()
        request = urllib.request.Request(
            "https://oauth2.googleapis.com/token", data=body)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                fresh = json.loads(response.read())
            access = fresh.get("access_token")
            if not access:
                raise ValueError("refresh response had no access token")
            token["access_token"] = access
            token["exp"] = time.time() + fresh.get("expires_in", 3500)
            _write_unlocked(token, token_path)
            return access
        except Exception as exc:
            # Never include token/client material in logs.
            print(f"{log_prefix} refresh failed: {exc}", flush=True)
            return None
