#!/usr/bin/env python3
"""Shared Google Drive + Sheets access layer.

Stdlib-only (urllib) so the agent server on system python can import it
directly, the same constraint shopify_api.py works under.

Rides on the Google OAuth connection Drop already owns: client at
/root/oauth-client.json, refresh token at .gdrive-token.json. Needs the
spreadsheets scope, which /drop/api/gdrive/connect requests as of 2026-07-22 —
a token minted before that predates the scope, so Sheets calls fail until the
owner reconnects Drive once.
"""
import json
import contextlib
import fcntl
import functools
import mimetypes
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

OAUTH_CLIENT = "/root/oauth-client.json"
TOKEN_PATH = "/root/ops-dashboard/.gdrive-token.json"
STATE_PATH = "/root/ops-dashboard/.orders-sheet.json"
MIRROR_STATE_PATH = "/root/ops-dashboard/data/.sheet-mirror-state.json"
GOOGLE_MUTATION_LOCK = "/root/ops-dashboard/data/.google-api-mutation.lock"

ORDER_FOLDER_NAME = "Labs OS Order Photos"
ORDER_SHEET_NAME = "Labs OS — Orders"
# Column A is the stable, staff-facing orders.order_no used by every later
# field update. Internal row ids can diverge after an intentionally removed
# mistake/test row and must never be mirrored as the display order number.
ORDERS_TAB = "Orders"
CUSTOMERS_TAB = "Customers"
# Status and Source sit right after Logged (not buried near the end) because
# those are what a pivot table would filter or group by first.
SHEET_HEADERS = ["Order #", "Logged", "Status", "Source", "Customer", "Phone",
                 "Email", "Address", "City", "State", "Pincode", "Product",
                 "Case style", "Dial colour", "Dial style", "Case colour",
                 "Movement", "Size", "Qty", "Price (INR)", "Line total (INR)",
                 "Notes", "Photos"]


def row_for(headers, data):
    """Map a {header: value} dict onto a plain row in `headers` order.

    Every sheet-writing call site builds a dict and goes through this instead
    of hand-writing a positional list — a positional list silently misaligns
    the instant SHEET_HEADERS gains, loses or reorders a column, and nothing
    would catch it (the row would just land in the wrong cells). Any header
    with no matching key just writes blank, so old and new callers can pass
    a partial dict safely.
    """
    return [data.get(h, "") for h in headers]

# Deliberately does not name one API: this fires for Sheets, Gmail and Calendar
# now, and "permission to write Sheets" sent someone looking in the wrong place
# when it was really the Gmail scope that was missing.
RECONNECT_HINT = ("Google is connected, but without the permission this needs. "
                  "Open Drop, tap the cloud, and reconnect Google to grant it.")

_lock = threading.Lock()
_mutation_thread_lock = threading.RLock()
_mutation_local = threading.local()


class GoogleError(Exception):
    pass


@contextlib.contextmanager
def sheet_mutation_lock():
    """Serialize state + Sheet mutations across every Labs OS process."""
    with _mutation_thread_lock:
        depth = getattr(_mutation_local, "depth", 0)
        if depth:
            _mutation_local.depth = depth + 1
            try:
                yield
            finally:
                _mutation_local.depth -= 1
            return
        os.makedirs(os.path.dirname(GOOGLE_MUTATION_LOCK), mode=0o750,
                    exist_ok=True)
        handle = open(GOOGLE_MUTATION_LOCK, "a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            _mutation_local.depth = 1
            yield
        finally:
            _mutation_local.depth = 0
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()


def _sheet_locked(fn):
    @functools.wraps(fn)
    def locked(*args, **kwargs):
        with sheet_mutation_lock():
            return fn(*args, **kwargs)
    return locked


def _client():
    try:
        d = json.load(open(OAUTH_CLIENT))
        c = d.get("web") or d.get("installed") or {}
        return c.get("client_id"), c.get("client_secret")
    except (OSError, json.JSONDecodeError):
        return None, None


def configured():
    return bool(_client()[0])


def access_token(slot=None):
    """A valid access token from the shared cross-process credential store.

    ``slot`` selects a second, independent connection under the same OAuth
    client (see google_token_store). Default None is the original shared
    credential every existing caller uses.
    """
    import google_token_store
    return google_token_store.access_token(
        f"[google{':' + slot if slot else ''}]", slot=slot)


def connected(slot=None):
    return access_token(slot) is not None


def account_email(access):
    """Whose account this token belongs to. Used to prove the intake is
    pointed at the inbox that actually receives the meeting notes, rather
    than reporting an encouraging zero from the wrong account."""
    try:
        data = _call("https://www.googleapis.com/drive/v3/about?fields=user",
                     access)
        return (data.get("user") or {}).get("emailAddress") or ""
    except GoogleError:
        return ""


def _call(url, access, method="GET", payload=None, retry_server_errors=False):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": f"Bearer {access}"}
    if data:
        headers["Content-Type"] = "application/json"
    for attempt in range(4):
        req = urllib.request.Request(
            url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            try:
                error = json.loads(e.read()).get("error", {})
                msg = str(error.get("message") or "")
                reasons = {
                    str(item.get("reason") or "").lower()
                    for item in error.get("errors") or []
                    if isinstance(item, dict)
                }
            except Exception:
                msg, reasons = "", set()
            low = msg.lower()
            quota_limited = (
                e.code == 429
                or (e.code == 403 and (
                    "rate limit" in low
                    or "quota" in low
                    or bool(reasons & {
                        "ratelimitexceeded", "userratelimitexceeded",
                        "quotaexceeded",
                    })
                ))
            )
            # Quota rejections are not applied by Google, so every method is
            # safe to retry. Server errors are retried only for naturally
            # idempotent requests (or explicit-range batch writes whose retry
            # overwrites the same cells); an ambiguous append must not create
            # a duplicate row.
            transient_server = (
                500 <= e.code < 600
                and (method in ("GET", "PUT", "DELETE")
                     or retry_server_errors)
            )
            if attempt < 3 and (quota_limited or transient_server):
                time.sleep(2 ** attempt)
                continue
            if e.code in (401, 403) and ("insufficient" in low or "scope" in low
                                         or "permission" in low):
                raise GoogleError(RECONNECT_HINT)
            if e.code == 403 and ("has not been used" in msg or "disabled" in msg):
                # Name the API Google actually complained about. This used to
                # always say "Sheets", which sent someone to enable the wrong
                # API when it was really Gmail that was switched off.
                named = re.match(r"\s*([A-Za-z0-9 .]+? API)\b", msg)
                api = named.group(1) if named else "Google API"
                raise GoogleError(f"The {api} isn't switched on for this project "
                                  "yet — enable it in the Google Cloud console, "
                                  "wait a couple of minutes, then try again.")
            raise GoogleError(msg[:180] or f"Google API error {e.code}")
        except urllib.error.URLError as e:
            if attempt < 3 and (
                    method in ("GET", "PUT", "DELETE") or retry_server_errors):
                time.sleep(2 ** attempt)
                continue
            raise GoogleError(str(e))
        except Exception as e:
            raise GoogleError(str(e))


# ------------------------------------------------------------------ state file
def _state():
    try:
        return json.load(open(STATE_PATH))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(st):
    with open(STATE_PATH, "w") as f:
        json.dump(st, f)
    os.chmod(STATE_PATH, 0o600)


def record_mirror_status(ok, detail="", pending=0):
    """Persist whether the DB-to-Sheets mirror needs an operator's attention.

    The Shopify watermark consults the same outcome indirectly: it advances
    only after a successful batch. This file lets healthcheck keep reporting a
    quota/credential outage across process restarts instead of losing the only
    warning in a timer journal.
    """
    old = {}
    try:
        with open(MIRROR_STATE_PATH) as source:
            old = json.load(source)
    except (OSError, json.JSONDecodeError):
        pass
    now = time.time()
    state = {
        "ok": bool(ok),
        "updated": now,
        "pending": max(0, int(pending or 0)),
        "detail": str(detail or "")[:180],
    }
    if not ok:
        state["failed_at"] = old.get("failed_at") or now
    tmp = MIRROR_STATE_PATH + f".{os.getpid()}-{secrets.token_hex(4)}.tmp"
    os.makedirs(os.path.dirname(MIRROR_STATE_PATH), mode=0o750, exist_ok=True)
    with open(tmp, "x") as target:
        json.dump(state, target)
        target.flush()
        os.fsync(target.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, MIRROR_STATE_PATH)
    if ok:
        return old.get("ok") is False
    return old.get("ok") is not False


def sheet_url():
    sid = _state().get("sheet_id")
    return f"https://docs.google.com/spreadsheets/d/{sid}/edit" if sid else None


# ----------------------------------------------------------------------- drive
def _mkfolder(access, name):
    out = _call("https://www.googleapis.com/drive/v3/files?fields=id", access,
                "POST", {"name": name,
                         "mimeType": "application/vnd.google-apps.folder"})
    return out.get("id")


def drive_file(access, file_id, fields="id,name,parents,webViewLink"):
    """Return metadata for one app-created Drive file."""
    wanted = urllib.parse.quote(fields, safe=",")
    return _call(
        "https://www.googleapis.com/drive/v3/files/"
        + urllib.parse.quote(str(file_id), safe="")
        + f"?fields={wanted}", access)


def move_drive_file(access, file_id, folder_id):
    """Move an app-created file into ``folder_id`` without guessing parents."""
    current = drive_file(access, file_id, "id,parents")
    parents = [str(p) for p in current.get("parents") or []]
    if str(folder_id) in parents and len(parents) == 1:
        return current
    query = {"addParents": str(folder_id), "fields": "id,parents"}
    remove = ",".join(p for p in parents if p != str(folder_id))
    if remove:
        query["removeParents"] = remove
    url = ("https://www.googleapis.com/drive/v3/files/"
           + urllib.parse.quote(str(file_id), safe="") + "?"
           + urllib.parse.urlencode(query))
    return _call(url, access, "PATCH", {})


def _permissions(access, file_id):
    url = ("https://www.googleapis.com/drive/v3/files/"
           + urllib.parse.quote(str(file_id), safe="")
           + "/permissions?fields=permissions(id,type,role,emailAddress,"
             "permissionDetails(inherited))")
    return _call(url, access).get("permissions") or []


def ensure_user_permission(access, file_id, email, role):
    """Idempotently give one named Google user an exact non-owner role.

    This never creates an anyone/domain permission. Existing unrelated users
    are deliberately untouched.
    """
    email = str(email or "").strip().lower()
    if not email or role not in ("reader", "commenter", "writer"):
        raise GoogleError("A named user and a safe Drive role are required")
    matching = [
        permission for permission in _permissions(access, file_id)
        if (permission.get("type") == "user"
            and str(permission.get("emailAddress") or "").lower() == email)
    ]
    if any(permission.get("role") == "owner" for permission in matching):
        return {"unchanged": True, "owner": True}

    def inherited(permission):
        return any(
            detail.get("inherited")
            for detail in permission.get("permissionDetails") or [])

    # Only a direct permission satisfies this request. In particular, an old
    # folder-inherited writer on the Dispatch Sheet must not be treated as the
    # required direct writer: share_network_resources intentionally downgrades
    # the folder to reader after establishing the child-file grant.
    direct = next((permission for permission in matching
                   if not inherited(permission)), None)
    if direct and direct.get("role") == role:
        existing = direct
        return {"unchanged": True, "id": existing.get("id")}
    existing = direct
    body = {"role": role, "type": "user", "emailAddress": email}
    if existing and existing.get("id"):
        url = ("https://www.googleapis.com/drive/v3/files/"
               + urllib.parse.quote(str(file_id), safe="") + "/permissions/"
               + urllib.parse.quote(str(existing["id"]), safe=""))
        return _call(url, access, "PATCH", {"role": role})
    url = ("https://www.googleapis.com/drive/v3/files/"
           + urllib.parse.quote(str(file_id), safe="")
           + "/permissions?sendNotificationEmail=true&fields=id,role,emailAddress")
    return _call(url, access, "POST", body)


def require_direct_user_role(access, file_id, email, role):
    """Verify one named user has exactly the expected direct non-owner role.

    A folder-inherited permission on a child Sheet does not satisfy this check,
    and an owner permission is never accepted as a substitute.  Callers use
    this after ``ensure_user_permission`` so manually removed or drifted partner
    ACLs cannot leave sync health green while the queue is unusable or unsafe.
    """
    email = str(email or "").strip().lower()
    if not email or role not in ("reader", "commenter", "writer"):
        raise GoogleError("A named user and an exact Drive role are required")

    def inherited(permission):
        return any(
            detail.get("inherited")
            for detail in permission.get("permissionDetails") or [])

    direct = [
        permission for permission in _permissions(access, file_id)
        if (permission.get("type") == "user"
            and str(permission.get("emailAddress") or "").strip().lower() == email
            and not inherited(permission))
    ]
    if (len(direct) != 1 or direct[0].get("role") != role
            or direct[0].get("role") == "owner"):
        raise GoogleError(
            f"Named collaborator does not have the required direct {role} role")
    return True


def reject_broad_permissions(access, file_id):
    """Fail closed if an app-managed file/folder gained public/domain access."""
    broad = [permission for permission in _permissions(access, file_id)
             if permission.get("type") in ("anyone", "domain")]
    if broad:
        raise GoogleError(
            "App-managed Drive item has a broad sharing permission; remove it "
            "before syncing customer data")
    return True


def reject_unapproved_permissions(access, file_id, allowed_emails,
                                  owner_emails=None):
    """Fail closed on any non-owner collaborator outside a named allowlist."""
    allowed = {str(email or "").strip().lower()
               for email in allowed_emails or () if str(email or "").strip()}
    allowed_owners = {str(email or "").strip().lower()
                      for email in (owner_emails if owner_emails is not None
                                    else allowed_emails or ())
                      if str(email or "").strip()}
    unexpected = []
    for permission in _permissions(access, file_id):
        email = str(permission.get("emailAddress") or "").strip().lower()
        if permission.get("role") == "owner" and email in allowed_owners:
            continue
        if permission.get("type") == "user" and email in allowed:
            continue
        unexpected.append(permission)
    if unexpected:
        raise GoogleError(
            "App-managed Drive item has an unapproved collaborator; review and "
            "remove that permission before syncing customer data")
    return True


def prevent_writer_resharing(access, file_id):
    """Keep a named Sheet writer from granting access to additional people."""
    url = ("https://www.googleapis.com/drive/v3/files/"
           + urllib.parse.quote(str(file_id), safe="")
           + "?fields=id,writersCanShare")
    return _call(url, access, "PATCH", {"writersCanShare": False})


def find_drive_file(access, folder_id, app_property_key, app_property_value):
    """Find one non-trashed app-created file by a private app property."""
    def qpart(value):
        return str(value).replace("\\", "\\\\").replace("'", "\\'")
    query = (f"'{qpart(folder_id)}' in parents and trashed=false and "
             f"appProperties has {{ key='{qpart(app_property_key)}' and "
             f"value='{qpart(app_property_value)}' }}")
    params = urllib.parse.urlencode({
        "q": query,
        "fields": "files(id,name,webViewLink,appProperties)",
        "pageSize": 10,
    })
    out = _call("https://www.googleapis.com/drive/v3/files?" + params, access)
    files = out.get("files") or []
    return files[0] if files else None


def upload_drive_file(access, name, local_path, parent_id, app_properties=None):
    """Multipart upload into a specific private folder and return metadata."""
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    try:
        with open(local_path, "rb") as source:
            data = source.read()
    except OSError as exc:
        raise GoogleError(str(exc))
    meta = {"name": str(name), "parents": [str(parent_id)]}
    if app_properties:
        meta["appProperties"] = {
            str(k): str(v) for k, v in app_properties.items()
        }
    boundary = "labs" + secrets.token_hex(12)
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
        + json.dumps(meta).encode()
        + f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode()
        + data + f"\r\n--{boundary}--\r\n".encode()
    )
    req = urllib.request.Request(
        "https://www.googleapis.com/upload/drive/v3/files"
        "?uploadType=multipart&fields=id,name,webViewLink",
        data=body, method="POST",
        headers={"Authorization": f"Bearer {access}",
                 "Content-Type": f"multipart/related; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            msg = json.loads(exc.read()).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        low = msg.lower()
        if exc.code in (401, 403) and (
                "insufficient" in low or "scope" in low or "permission" in low):
            raise GoogleError(RECONNECT_HINT)
        raise GoogleError(msg[:180] or f"Drive upload error {exc.code}")
    except Exception as exc:
        raise GoogleError(str(exc))


def update_drive_file_content(access, file_id, name, local_path,
                              app_properties=None):
    """Replace an app-created Drive file in place, preserving its stable URL."""
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    try:
        with open(local_path, "rb") as source:
            data = source.read()
    except OSError as exc:
        raise GoogleError(str(exc))
    meta = {"name": str(name)}
    if app_properties:
        meta["appProperties"] = {
            str(k): str(v) for k, v in app_properties.items()
        }
    boundary = "labs" + secrets.token_hex(12)
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
        + json.dumps(meta).encode()
        + f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode()
        + data + f"\r\n--{boundary}--\r\n".encode()
    )
    req = urllib.request.Request(
        "https://www.googleapis.com/upload/drive/v3/files/"
        + urllib.parse.quote(str(file_id), safe="")
        + "?uploadType=multipart&fields=id,name,webViewLink,appProperties",
        data=body, method="PATCH",
        headers={"Authorization": f"Bearer {access}",
                 "Content-Type": f"multipart/related; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            msg = json.loads(exc.read()).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        low = msg.lower()
        if exc.code in (401, 403) and (
                "insufficient" in low or "scope" in low or "permission" in low):
            raise GoogleError(RECONNECT_HINT)
        raise GoogleError(msg[:180] or f"Drive update error {exc.code}")
    except Exception as exc:
        raise GoogleError(str(exc))


@_sheet_locked
def ensure_photo_folder(access):
    """Drive folder for order photos, created once and remembered."""
    with _lock:
        st = _state()
        if st.get("folder_id"):
            return st["folder_id"]
        fid = _mkfolder(access, ORDER_FOLDER_NAME)
        st["folder_id"] = fid
        _save_state(st)
        return fid


def upload_photo(access, name, local_path):
    """Multipart-upload one file into the order-photos folder. Returns a link."""
    parent = ensure_photo_folder(access)
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    try:
        data = open(local_path, "rb").read()
    except OSError as e:
        raise GoogleError(str(e))
    meta = {"name": name, "parents": [parent]}
    boundary = "labs" + secrets.token_hex(12)
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
        + json.dumps(meta).encode()
        + f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode()
        + data + f"\r\n--{boundary}--\r\n".encode()
    )
    req = urllib.request.Request(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id",
        data=body, method="POST",
        headers={"Authorization": f"Bearer {access}",
                 "Content-Type": f"multipart/related; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            fid = json.loads(r.read()).get("id")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        low = msg.lower()
        if e.code in (401, 403) and ("insufficient" in low or "scope" in low
                                     or "permission" in low):
            raise GoogleError(RECONNECT_HINT)
        raise GoogleError(msg[:180] or f"Drive upload error {e.code}")
    except Exception as e:
        raise GoogleError(str(e))
    return f"https://drive.google.com/file/d/{fid}/view"


# ---------------------------------------------------------------------- sheets
def _meta(access, sid):
    return _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}"
                 "?fields=sheets.properties", access)


def _values(access, sid, rng):
    out = _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
                + urllib.parse.quote(rng), access)
    return out.get("values", [])


def _clean(row):
    # Keep money/counts numeric so Sheets can sort, sum and format them. RAW
    # input mode still guarantees a customer string such as "=IMPORTXML(...)"
    # remains literal text rather than becoming a formula.
    return [("" if c is None else c) if isinstance(c, (int, float, bool))
            else ("" if c is None else str(c)) for c in row]


def a1_column(zero_based_index):
    """Convert a zero-based column index to A1 letters (A..Z, AA..)."""
    try:
        n = int(zero_based_index)
    except (TypeError, ValueError):
        raise ValueError("column index must be an integer")
    if n < 0:
        raise ValueError("column index must be non-negative")
    out = ""
    n += 1
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


@_sheet_locked
def ensure_order_sheet(access):
    """The mirror spreadsheet, created once and remembered."""
    with _lock:
        st = _state()
        if st.get("sheet_id"):
            return st["sheet_id"]
        out = _call("https://sheets.googleapis.com/v4/spreadsheets", access, "POST",
                    {"properties": {"title": ORDER_SHEET_NAME},
                     "sheets": [{"properties": {"title": ORDERS_TAB}}]})
        sid = out.get("spreadsheetId")
        if not sid:
            raise GoogleError("Sheets API did not return a spreadsheet id")
        st["sheet_id"] = sid
        _save_state(st)
        return sid


@_sheet_locked
def ensure_tab(access, sid, title, headers, rebuilding=False):
    """Create the tab if missing and keep its header row current.

    Headers are only rewritten while the tab has no data rows — once orders are
    in there, silently reshuffling columns would misalign every existing row.
    """
    props = {s["properties"]["title"]: s["properties"]
             for s in _meta(access, sid).get("sheets", [])}
    if title not in props:
        # a brand-new spreadsheet arrives with a default "Sheet1" — reuse it
        if "Sheet1" in props and len(props) == 1 and not _values(access, sid, "Sheet1!A2:A2"):
            _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
                  access, "POST", {"requests": [{"updateSheetProperties": {
                      "properties": {"sheetId": props["Sheet1"]["sheetId"], "title": title},
                      "fields": "title"}}]})
        else:
            _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
                  access, "POST", {"requests": [{"addSheet": {
                      "properties": {"title": title}}}]})
        props = {s["properties"]["title"]: s["properties"]
                 for s in _meta(access, sid).get("sheets", [])}

    existing = _values(access, sid, f"{title}!A1:ZZ1")
    current = existing[0] if existing else []
    if current != headers:
        has_data = bool(_values(access, sid, f"{title}!A2:A2"))
        if rebuilding:
            # A full DB-authoritative rebuild will clear and replace A1 + all
            # rows while holding the same cross-process lock.
            pass
        elif not has_data or (
                current and current == headers[:len(current)]):
            _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
                  + urllib.parse.quote(f"{title}!A1") + "?valueInputOption=RAW",
                  access, "PUT", {"values": [headers]})
            _freeze_header(access, sid, props[title]["sheetId"])
        else:
            raise GoogleError(
                f"{title} columns differ from Labs OS; run the controlled "
                "DB-to-Sheets rebuild")
    return props[title]["sheetId"]


def _freeze_header(access, sid, tab_id):
    try:
        _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
              access, "POST", {"requests": [
                  {"updateSheetProperties": {
                      "properties": {"sheetId": tab_id,
                                     "gridProperties": {"frozenRowCount": 1}},
                      "fields": "gridProperties.frozenRowCount"}},
                  {"repeatCell": {
                      "range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
                      "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                      "fields": "userEnteredFormat.textFormat.bold"}}]})
    except GoogleError:
        pass   # cosmetic only


@_sheet_locked
def append_order_row(access, row):
    sid = ensure_order_sheet(access)
    ensure_tab(access, sid, ORDERS_TAB, SHEET_HEADERS)
    _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
          + urllib.parse.quote(f"{ORDERS_TAB}!A:A") + ":append"
          "?valueInputOption=RAW&insertDataOption=INSERT_ROWS",
          access, "POST", {"values": [_clean(row)]})
    return sid


@_sheet_locked
def upsert_order_row(access, order_no, row):
    """Update an order's complete mirror row or append it when absent."""
    sid = ensure_order_sheet(access)
    ensure_tab(access, sid, ORDERS_TAB, SHEET_HEADERS)
    key = str(order_no)
    col = _values(access, sid, f"{ORDERS_TAB}!A:A")
    at = None
    for i, existing in enumerate(col):
        if existing and str(existing[0]).strip() == key:
            at = i + 1
            break
    if at:
        _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
              + urllib.parse.quote(f"{ORDERS_TAB}!A{at}")
              + "?valueInputOption=RAW",
              access, "PUT", {"values": [_clean(row)]})
    else:
        _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
              + urllib.parse.quote(f"{ORDERS_TAB}!A:A") + ":append"
              "?valueInputOption=RAW&insertDataOption=INSERT_ROWS",
              access, "POST", {"values": [_clean(row)]})
    return sid


@_sheet_locked
def upsert_customer_row(access, headers, row):
    """Update the customer's existing row (matched on the id in column A) or
    append a new one — so the Customers tab stays one row per person."""
    sid = ensure_order_sheet(access)
    ensure_tab(access, sid, CUSTOMERS_TAB, headers)
    key = str(row[0])
    col = _values(access, sid, f"{CUSTOMERS_TAB}!A:A")
    at = None
    for i, r in enumerate(col):
        if r and str(r[0]).strip() == key:
            at = i + 1     # 1-based, header included
            break
    if at:
        _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
              + urllib.parse.quote(f"{CUSTOMERS_TAB}!A{at}")
              + "?valueInputOption=RAW",
              access, "PUT", {"values": [_clean(row)]})
    else:
        _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
              + urllib.parse.quote(f"{CUSTOMERS_TAB}!A:A") + ":append"
              "?valueInputOption=RAW&insertDataOption=INSERT_ROWS",
              access, "POST", {"values": [_clean(row)]})
    return sid


@_sheet_locked
def batch_upsert_mirror(access, order_rows, customer_headers=None,
                        customer_rows=None):
    """Upsert many complete order/customer rows with bounded API calls.

    ``order_rows`` is ``[(order_no, row), ...]``. Customer ids come from
    column A of each customer row. Each key column is read once, then every
    destination is an explicit row in one idempotent values.batchUpdate.
    This avoids both per-order read quota exhaustion and ambiguous append
    retries that could duplicate data.
    """
    order_rows = list(order_rows or [])
    customer_rows = list(customer_rows or [])
    if not order_rows and not customer_rows:
        return {"orders": 0, "customers": 0}

    sid = ensure_order_sheet(access)
    if order_rows:
        ensure_tab(access, sid, ORDERS_TAB, SHEET_HEADERS)
    if customer_rows:
        if not customer_headers:
            raise GoogleError("Customer headers are required for mirror updates")
        ensure_tab(access, sid, CUSTOMERS_TAB, customer_headers)

    data = []

    def add_tab_rows(tab, rows):
        existing = _values(access, sid, f"{tab}!A:A")
        positions = {}
        for index, cells in enumerate(existing, 1):
            if cells and str(cells[0]).strip():
                positions.setdefault(str(cells[0]).strip(), index)
        pending = {}
        for key, row in rows:
            key = str(key or "").strip()
            if not key:
                raise GoogleError(f"{tab} mirror row has no stable key")
            pending[key] = row
        next_row = max(2, len(existing) + 1)
        for key, row in pending.items():
            at = positions.get(key)
            if at is None:
                at = next_row
                next_row += 1
                positions[key] = at
            data.append({
                "range": f"{tab}!A{at}",
                "majorDimension": "ROWS",
                "values": [_clean(row)],
            })
        return len(pending)

    order_count = add_tab_rows(ORDERS_TAB, order_rows) if order_rows else 0
    customer_pairs = [
        (row[0] if row else "", row) for row in customer_rows
    ]
    customer_count = (
        add_tab_rows(CUSTOMERS_TAB, customer_pairs) if customer_pairs else 0
    )
    if data:
        _call(
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values:batchUpdate",
            access, "POST", {"valueInputOption": "RAW", "data": data},
            retry_server_errors=True)
    return {"orders": order_count, "customers": customer_count}


@_sheet_locked
def update_order_field(access, order_no, header, value):
    """Patch one column of one order's row in the Orders tab, matched on the
    Order # in column A. Best-effort: an order that never reached the sheet
    (bulk/WhatsApp/Shopify rows often haven't) simply isn't found and nothing
    happens — a stage change must never fail because the mirror is behind.
    """
    sid = _state().get("sheet_id")
    if not sid or header not in SHEET_HEADERS:
        return False
    col = _values(access, sid, f"{ORDERS_TAB}!A:A")
    key = str(order_no)
    at = None
    for i, r in enumerate(col):
        if r and str(r[0]).strip() == key:
            at = i + 1
            break
    if not at:
        return False
    a1col = a1_column(SHEET_HEADERS.index(header))
    _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
          + urllib.parse.quote(f"{ORDERS_TAB}!{a1col}{at}")
          + "?valueInputOption=RAW",
          access, "PUT", {"values": [[value]]})
    return True


# ------------------------------------------------------------- sheet reshape
BACKUP_DIR = "/root/ops-dashboard/.sheet-backups"


def _tab_id(access, sid, title):
    for s in _meta(access, sid).get("sheets", []):
        if s["properties"]["title"] == title:
            return s["properties"]["sheetId"]
    return None


def _format_tab(access, sid, tab_id, headers, currency_cols=(), date_cols=()):
    """Freeze the header (+ first column), bold the header, add a filter over
    the whole range, and typed number formats — cosmetic only, so a failure
    here never loses data that's already been written."""
    if tab_id is None:
        return
    reqs = [
        {"updateSheetProperties": {"properties": {"sheetId": tab_id, "gridProperties": {
            "frozenRowCount": 1, "frozenColumnCount": 1}},
            "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}},
        {"repeatCell": {"range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
            "fields": "userEnteredFormat.textFormat.bold"}},
        {"setBasicFilter": {"filter": {"range": {"sheetId": tab_id, "startRowIndex": 0,
            "endColumnIndex": len(headers)}}}},
    ]
    for name in currency_cols:
        if name not in headers:
            continue
        c = headers.index(name)
        reqs.append({"repeatCell": {"range": {"sheetId": tab_id, "startColumnIndex": c,
            "endColumnIndex": c + 1, "startRowIndex": 1},
            "cell": {"userEnteredFormat": {"numberFormat": {"type": "CURRENCY",
                     "pattern": "₹#,##0.00"}}},
            "fields": "userEnteredFormat.numberFormat"}})
    for name in date_cols:
        if name not in headers:
            continue
        c = headers.index(name)
        reqs.append({"repeatCell": {"range": {"sheetId": tab_id, "startColumnIndex": c,
            "endColumnIndex": c + 1, "startRowIndex": 1},
            "cell": {"userEnteredFormat": {"numberFormat": {"type": "DATE_TIME",
                     "pattern": "yyyy-mm-dd hh:mm"}}},
            "fields": "userEnteredFormat.numberFormat"}})
    try:
        _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate", access,
              "POST", {"requests": reqs})
    except GoogleError as e:
        print(f"[sheets] formatting skipped: {e}", flush=True)


def _reshape_tab(access, sid, title, new_headers, id_aliases=None):
    """Remap every existing row from whatever headers the tab currently has
    onto new_headers, matched by NAME not position — the only safe way to
    reorder/add columns on a tab that already has real rows in it (a plain
    header rewrite would leave the data misaligned under the new labels,
    which is exactly the corruption ensure_tab() already refuses to risk).

    Backs up the pre-reshape values to a local JSON file first, on top of
    whatever version history Sheets itself keeps, and is a no-op (besides
    formatting) if the tab already has the current headers — safe to call on
    every deploy, not just once.
    """
    tab_id = _tab_id(access, sid, title)
    values = _values(access, sid, f"{title}!A1:ZZ100000")
    if not values:
        ensure_tab(access, sid, title, new_headers)
        return 0
    old_headers, old_rows = values[0], values[1:]
    if old_headers == new_headers:
        return len(old_rows)

    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = int(time.time())
    with open(f"{BACKUP_DIR}/{title.lower()}-{stamp}.json", "w") as f:
        json.dump({"headers": old_headers, "rows": old_rows}, f)

    remapped = []
    for row in old_rows:
        d = {old_headers[i]: (row[i] if i < len(row) else "")
             for i in range(len(old_headers))}
        for old_name, new_name in (id_aliases or {}).items():
            if old_name in d and not d.get(new_name):
                d[new_name] = d[old_name]
        remapped.append(row_for(new_headers, d))

    _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
          + urllib.parse.quote(f"{title}!A1:ZZ100000") + ":clear", access, "POST", {})
    _call(f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/"
          + urllib.parse.quote(f"{title}!A1") + "?valueInputOption=RAW",
          access, "PUT", {"values": [new_headers] + remapped})
    return len(remapped)


@_sheet_locked
def migrate_orders_tab(access):
    """Reorder/reformat the Orders tab into the current SHEET_HEADERS. Safe
    to run any time, including on a tab that predates this shipping."""
    sid = ensure_order_sheet(access)
    n = _reshape_tab(access, sid, ORDERS_TAB, SHEET_HEADERS,
                     id_aliases={"Order ID": "Order #"})
    _format_tab(access, sid, _tab_id(access, sid, ORDERS_TAB), SHEET_HEADERS,
               currency_cols=("Price (INR)", "Line total (INR)"), date_cols=("Logged",))
    return {"rows": n}


@_sheet_locked
def migrate_customers_tab(access):
    """Reorder/reformat the Customers tab into customers.HEADERS."""
    import customers as customers_mod
    sid = ensure_order_sheet(access)
    n = _reshape_tab(access, sid, CUSTOMERS_TAB, customers_mod.HEADERS)
    _format_tab(access, sid, _tab_id(access, sid, CUSTOMERS_TAB), customers_mod.HEADERS,
               currency_cols=("Total spent", "Avg order value"),
               date_cols=("First order", "Last order"))
    return {"rows": n}


# ------------------------------------------------- meeting intake (read-only)
# Gmail, Calendar and Drive document export, added 2026-08-16 for the meeting
# intake pipeline. All three are strictly read-only: this layer never sends
# mail, never writes a calendar event and never edits a document. The scopes
# below were added to /drop/api/gdrive/connect in the same pass, so a token
# minted before that predates them and these calls raise the reconnect hint
# rather than failing obscurely — the same trap the spreadsheets scope set in
# 2026-07-22.
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR_API = "https://www.googleapis.com/calendar/v3"


def gmail_search(access, query, limit=25):
    """Message ids matching a Gmail search query, newest first."""
    url = f"{GMAIL_API}/messages?" + urllib.parse.urlencode({
        "q": query, "maxResults": max(1, min(int(limit), 100)),
    })
    data = _call(url, access)
    return [m.get("id") for m in (data.get("messages") or []) if m.get("id")]


def _gmail_body(payload):
    """Depth-first walk for the best text part of a MIME tree.

    Prefers text/plain. Falls back to text/html with tags stripped, because
    tl;dv sends multipart where the plain part is occasionally just a link.
    """
    import base64
    import html as html_mod

    def decode(part):
        raw = (part.get("body") or {}).get("data")
        if not raw:
            return ""
        try:
            return base64.urlsafe_b64decode(raw + "==").decode("utf-8", "replace")
        except Exception:
            return ""

    plain, rich = [], []
    stack = [payload or {}]
    while stack:
        part = stack.pop()
        mime = part.get("mimeType") or ""
        if mime == "text/plain":
            plain.append(decode(part))
        elif mime == "text/html":
            rich.append(decode(part))
        stack.extend(part.get("parts") or [])
    text = "\n".join(t for t in plain if t).strip()
    if not text and rich:
        stripped = re.sub(r"(?is)<(script|style).*?</\1>", " ", "\n".join(rich))
        stripped = re.sub(r"(?s)<[^>]+>", " ", stripped)
        text = html_mod.unescape(re.sub(r"[ \t]{2,}", " ", stripped)).strip()
    return text


def gmail_message(access, msg_id):
    """One message as {id, subject, from, date, text}. Never marks it read."""
    url = f"{GMAIL_API}/messages/{urllib.parse.quote(str(msg_id))}?format=full"
    data = _call(url, access)
    headers = {
        (h.get("name") or "").lower(): h.get("value") or ""
        for h in ((data.get("payload") or {}).get("headers") or [])
    }
    return {
        "id": data.get("id"),
        "thread_id": data.get("threadId"),
        "subject": headers.get("subject", ""),
        "from": headers.get("from", ""),
        "date": headers.get("date", ""),
        "internal_ms": int(data.get("internalDate") or 0),
        "text": _gmail_body(data.get("payload")),
    }


def calendar_events(access, time_min, time_max, calendar_id="primary"):
    """Events in a window, singly-expanded. Read-only; used as the coverage
    baseline for 'did every meeting actually get recorded'."""
    url = f"{CALENDAR_API}/calendars/{urllib.parse.quote(calendar_id)}/events?" + \
        urllib.parse.urlencode({
            "timeMin": time_min, "timeMax": time_max,
            "singleEvents": "true", "orderBy": "startTime", "maxResults": 250,
        })
    data = _call(url, access)
    out = []
    for ev in data.get("items") or []:
        start = (ev.get("start") or {}).get("dateTime")
        end = (ev.get("end") or {}).get("dateTime")
        if not start:
            continue  # all-day entries are not meetings
        out.append({
            "event_id": ev.get("id"),
            "title": ev.get("summary") or "",
            "start": start,
            "end": end,
            "cancelled": (ev.get("status") == "cancelled"),
            "attendee_count": len(ev.get("attendees") or []),
            "conference_link": (ev.get("hangoutLink")
                                or ((ev.get("conferenceData") or {}).get("conferenceId"))
                                or ""),
        })
    return out


def drive_search(access, query, limit=25,
                 fields="id,name,mimeType,createdTime,modifiedTime,webViewLink"):
    """Generic Drive query. ``query`` is raw Drive query syntax."""
    url = "https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode({
        "q": query,
        "pageSize": max(1, min(int(limit), 100)),
        "orderBy": "modifiedTime desc",
        "fields": f"files({fields})",
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    })
    return (_call(url, access).get("files") or [])


def export_doc_text(access, file_id, max_chars=120_000):
    """Plain text of a Google Doc. Returns '' when the export is not text."""
    url = (f"https://www.googleapis.com/drive/v3/files/"
           f"{urllib.parse.quote(str(file_id))}/export?mimeType=text/plain")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {access}"})
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            return r.read().decode("utf-8", "replace")[:max_chars]
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise GoogleError(RECONNECT_HINT)
        raise GoogleError(f"Drive export failed ({e.code})")
    except Exception as e:
        raise GoogleError(str(e))
