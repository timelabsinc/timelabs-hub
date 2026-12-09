#!/usr/bin/env python3
"""Daily keeper of the Instagram Login token (runs from ops-ig-token-refresh.timer).

Instagram tokens live 60 days and can be refreshed once they are 24h old. Every run:
  1. GET /me with the stored token: proves it still works, records last_check_at/ok.
  2. If the token is older than 20 days (or has under 30 days left), GET /refresh_access_token.
     The doc does not say whether the string changes, so we compare: if it did, the n8n credential
     is updated through ig_token_store.push_token_to_n8n() and the avatar proxy restarted.
  3. Re-reads /me/subscribed_apps so the connection page shows the truth.
State lives in data/ig_connection.json; the connection screen shows every result. Exit code 1 on
failure so `systemctl status` and the Labs healthcheck can see it.
"""
import subprocess
import sys
from datetime import datetime, timezone

import requests

import ig_token_store as store

REFRESH_AFTER_DAYS = 20
REFRESH_WHEN_LEFT_DAYS = 30


def graph_get(path, token, **params):
    r = requests.get(f"{store.GRAPH}/{path}", params=params,
                     headers={"Authorization": f"Bearer {token}"}, timeout=25)
    body = r.json() if r.content else {}
    if r.status_code >= 400 or body.get("error"):
        raise RuntimeError(f"HTTP {r.status_code} {str(body.get('error', body))[:300]}")
    return body


def age_days(iso):
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 86400
    except (TypeError, ValueError):
        return 0


def main():
    conn = store.load_conn()
    token = store.token_value(conn)
    if not token:
        print("no Instagram token stored; nothing to do")
        return 0
    tok = conn.setdefault("token", {})
    ok = True

    # 1. health
    try:
        me = graph_get("me", token, fields="id,username")
        tok["last_check_at"] = store.now_iso()
        tok["last_check_ok"] = True
        print(f"token OK for @{me.get('username')}")
    except Exception as e:  # noqa: BLE001
        tok["last_check_at"] = store.now_iso()
        tok["last_check_ok"] = False
        store.add_event(conn, "check_failed", str(e)[:200])
        store.save_conn(conn)
        print(f"token check FAILED: {e}")
        return 1

    # 2. refresh when due
    issued_ref = tok.get("last_refresh_at") or tok.get("issued_at")
    left = store.days_left(conn) or 0
    if age_days(issued_ref) >= REFRESH_AFTER_DAYS or left <= REFRESH_WHEN_LEFT_DAYS:
        try:
            r = requests.get(store.REFRESH_URL, params={"grant_type": "ig_refresh_token", "access_token": token}, timeout=25)
            body = r.json()
            if r.status_code >= 400 or body.get("error"):
                raise RuntimeError(str(body.get("error", body))[:300])
            new_token = body["access_token"]
            tok["expires_at"] = store.iso_in(body.get("expires_in", 60 * 86400))
            tok["last_refresh_at"] = store.now_iso()
            changed = new_token != token
            tok["value"] = new_token
            store.add_event(conn, "refreshed", "new token string" if changed else "same token, expiry extended")
            print(f"refreshed; token string {'CHANGED' if changed else 'unchanged'}; valid until {tok['expires_at']}")
            if changed:
                pushed, msg = store.push_token_to_n8n(new_token)
                conn.setdefault("n8n", {})["result"] = msg
                if pushed:
                    conn["n8n"]["pushed_at"] = store.now_iso()
                    subprocess.run(["systemctl", "restart", "ops-ig-avatar.service"], capture_output=True)
                else:
                    ok = False
                store.add_event(conn, "n8n_push", "ok (refresh)" if pushed else msg)
                print(f"n8n credential update: {'ok' if pushed else 'FAILED ' + msg}")
            token = new_token
        except Exception as e:  # noqa: BLE001
            ok = False
            store.add_event(conn, "refresh_failed", str(e)[:200])
            print(f"refresh FAILED: {e}")

    # 3. webhook truth
    try:
        back = graph_get("me/subscribed_apps", token)
        fields = sorted({f for item in back.get("data", []) for f in (item.get("subscribed_fields") or [])})
        conn["webhooks"] = {"requested": store.WEBHOOK_FIELDS, "subscribed": fields, "checked_at": store.now_iso()}
        missing = [f for f in store.WEBHOOK_FIELDS if f not in fields]
        if missing:
            print(f"webhook fields missing: {missing}")
    except Exception as e:  # noqa: BLE001
        print(f"subscribed_apps read failed: {e}")

    store.save_conn(conn)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
