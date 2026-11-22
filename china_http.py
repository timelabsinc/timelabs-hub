#!/usr/bin/env python3
"""China supplier orders: the HTTP layer.

agent_chat_server keeps four thin methods that check the caller and hand the
request here. Two surfaces:

  /china/...        staff, behind the Labs login. The server method has
                    already required the "orders" tool before calling in.
  /cn/<token>/...   the supplier's own page. No login: the token is the whole
                    authorization, nginx blanks X-User-Email on the location,
                    and nothing here reads an identity header.

The server passes in its own db(), order_event() and hub_event() rather than
this module importing the server, which would run its migrations on import.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import urllib.parse

import china_autofill
import china_lib
import china_pages
from china_lib import ChinaError

PUBLIC_BASE = "https://ops.timelabsco.in/cn/"
EXPORT_PY = "/root/ops-dashboard/venv-imaging/bin/python"
EXPORT_SCRIPT = "/root/ops-dashboard/china_export.py"
EXPORT_CACHE = "/root/ops-dashboard/data/china-exports"
EXPORT_KEEP = 80
# The supplier's link can ask for exports with no login, and each one starts a
# process. Two at a time, and identical requests are served from the cache.
EXPORT_SLOTS = threading.BoundedSemaphore(2)
MIME = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pdf": "application/pdf", "png": "image/png",
        "jpg": "image/jpeg", "webp": "image/webp"}
# One line is read at a time: each read is a store lookup plus a vision-model
# run, and a ten-line order must not start ten of them at once.
AUTOFILL_SLOT = threading.BoundedSemaphore(1)
CODEX_BIN = "/usr/local/bin/codex"
VISION_TIMEOUT = 90
_SCHEMA_LOCK = threading.Lock()
_schema_ready = False


# ------------------------------------------------------------------ helpers
def _conn(db):
    global _schema_ready
    conn = db()
    if not _schema_ready:
        with _SCHEMA_LOCK:
            if not _schema_ready:
                china_lib.ensure_schema(conn)
                conn.commit()
                _schema_ready = True
    return conn


def _params(query):
    return {k: v[0] for k, v in urllib.parse.parse_qs(query or "").items()}


def _body(h, limit):
    length = int(h.headers.get("Content-Length", 0) or 0)
    if length > limit:
        raise ChinaError("That is too large to send.", 413)
    return h.rfile.read(length) if length else b""


def _json_body(h):
    try:
        data = json.loads(_body(h, 256 * 1024).decode() or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ChinaError("Bad request.")
    if not isinstance(data, dict):
        raise ChinaError("Bad request.")
    return data


def _int(value, what="id"):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ChinaError(f"Missing {what}.")


def _send_bytes(h, data, ctype, filename=None, cache="no-store"):
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(data)))
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Cache-Control", cache)
    if filename:
        h.send_header("Content-Disposition", f'attachment; filename="{filename}"')
    h.end_headers()
    h.wfile.write(data)


def _send_photo(h, order_id, name):
    path = china_lib.photo_path(order_id, name)
    if not path or not os.path.isfile(path):
        h._json(404, {"error": "not found"})
        return
    with open(path, "rb") as f:
        data = f.read()
    # Names are random and never reused, so a photo can be cached for good.
    _send_bytes(h, data, MIME[name.rsplit(".", 1)[1]],
                cache="private, max-age=31536000, immutable")


def _export(order, view, prices, fmt):
    """Path of the finished file for this exact sheet. Built once per content:
    the cache key is the sheet itself, so an unchanged order costs nothing."""
    if fmt not in ("xlsx", "pdf", "png"):
        raise ChinaError("Unknown file type.", 404)
    model = china_lib.sheet(order, view, prices=prices)
    model["photo_dir"] = china_lib.photo_dir(order["id"])
    blob = json.dumps(model, sort_keys=True)
    key = hashlib.sha256((fmt + blob).encode()).hexdigest()[:32]
    os.makedirs(EXPORT_CACHE, exist_ok=True)
    out = os.path.join(EXPORT_CACHE, f"{key}.{fmt}")
    if os.path.isfile(out):
        return out, model
    if not EXPORT_SLOTS.acquire(timeout=25):
        raise ChinaError("Busy making another file. Try again in a moment.", 429)
    try:
        with tempfile.TemporaryDirectory(dir=EXPORT_CACHE) as tmp:
            src = os.path.join(tmp, "sheet.json")
            dst = os.path.join(tmp, f"out.{fmt}")
            with open(src, "w") as f:
                f.write(blob)
            done = subprocess.run([EXPORT_PY, EXPORT_SCRIPT, src, dst, fmt],
                                  capture_output=True, text=True, timeout=90)
            if done.returncode != 0 or not os.path.isfile(dst):
                print(f"[china] export failed: {done.stderr[-400:]}", flush=True)
                raise ChinaError("The file could not be made. Try again.", 500)
            os.replace(dst, out)
    except subprocess.TimeoutExpired:
        raise ChinaError("The file took too long to make. Try again.", 504)
    finally:
        EXPORT_SLOTS.release()
    files = sorted((os.path.join(EXPORT_CACHE, n) for n in os.listdir(EXPORT_CACHE)
                    if os.path.isfile(os.path.join(EXPORT_CACHE, n))),
                   key=os.path.getmtime)
    for stale in files[:-EXPORT_KEEP]:
        try:
            os.remove(stale)
        except OSError:
            pass
    return out, model


def _send_export(h, order, view, prices, fmt):
    path, model = _export(order, view, prices, fmt)
    with open(path, "rb") as f:
        data = f.read()
    tail = "-sheet" if view == "her" else ""
    _send_bytes(h, data, MIME[fmt], f"{model['code']}-v{model['version']}{tail}.{fmt}")


def _fail(h, error):
    h._json(error.status, {"error": str(error)})


# ----------------------------------------------------------------- autofill
def _read_photo(order_id, photos):
    """What a vision model reads off a line's first two photos, or {}.

    Uses the Codex CLI with the photo attached (`-i`), because that is the
    one route on this box where the model is certain to receive the pixels.
    The Hermes one-shot "vision" toolset was tried first and failed in the
    worst way: with no working image tool it answered anyway, inventing a
    silver strap for a watch on black rubber. An attached image cannot be
    skipped like that.

    The run is boxed in: a throwaway directory holding only copies of the
    photos, a read-only sandbox, and the reply read from a file as text to
    parse, never as something to act on.
    """
    paths = [p for p in (china_lib.photo_path(order_id, n) for n in photos[:2])
             if p and os.path.isfile(p)]
    if not paths or not os.path.isfile(CODEX_BIN):
        return {}
    work = tempfile.mkdtemp(prefix="china-photo-")
    try:
        # Same isolation Command's /vision uses: nothing kept, no user
        # config, no rules, read-only.
        cmd = [CODEX_BIN, "exec", "--skip-git-repo-check", "--ephemeral",
               "--ignore-user-config", "--ignore-rules", "-C", work,
               "--sandbox", "read-only", "-c", "model_reasoning_effort=low",
               "-o", os.path.join(work, "answer.txt")]
        for i, path in enumerate(paths):
            copy = os.path.join(work, f"photo{i}{os.path.splitext(path)[1]}")
            shutil.copyfile(path, copy)
            cmd += ["-i", copy]
        # The prompt goes in on stdin: -i takes several values, so a prompt
        # placed after it would be read as one more image path.
        done = subprocess.run(cmd, input=china_autofill.vision_prompt(len(paths)),
                              capture_output=True, text=True, timeout=VISION_TIMEOUT)
        answer = ""
        if os.path.isfile(os.path.join(work, "answer.txt")):
            with open(os.path.join(work, "answer.txt")) as f:
                answer = f.read()
        if done.returncode != 0 or not answer.strip():
            print(f"[china] photo read failed: {done.stderr[-300:]}", flush=True)
            return {}
        return china_autofill.parse_vision(answer)
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"[china] photo read failed: {e}", flush=True)
        return {}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _autofill_one(conn, line_id):
    line = china_lib._line(conn, line_id)
    if china_lib.autofill_merge(conn, line_id, state="running") is None:
        return                                  # order is no longer editable
    notes = []
    product, options = None, []
    source = None
    if line.get("order_id"):
        row = conn.execute("SELECT * FROM orders WHERE id=?",
                           (line["order_id"],)).fetchone()
        source = dict(row) if row else None
    # The instant sources again (order form, earlier China order, product name,
    # usual buy). A new line already has them; a line made before automatic
    # filling existed, or one whose values were cleared, gets them here.
    order = china_lib._order(conn, line["china_order_id"])
    base, base_src, same_as = china_autofill.first_fill(
        conn, line["title"], source, china_lib._order_defaults(conn, order),
        before_id=line["id"])

    def instant(spec, src):
        for key, value in base.items():
            china_autofill.apply(spec, src, {key: value}, base_src.get(key, "assumed"))
        return china_lib.clean_spec(spec), src

    china_lib.autofill_merge(conn, line_id, fill=instant)
    try:
        import shopify_api
        if shopify_api.configured():
            product, options = china_autofill.lookup(source, line["title"],
                                                     shopify_api.admin_graphql)
    except Exception as e:
        print(f"[china] listing lookup failed for line {line_id}: {e}", flush=True)
        notes.append("The store listing could not be read.")
    if not product and not notes:
        notes.append("No store listing has this exact name.")
    # First the fast, exact sources, so the page shows them while the photo
    # is still being read.
    spec = china_lib.autofill_merge(
        conn, line_id,
        fill=lambda s, m: china_autofill.second_fill(s, m, product, options, final=False))
    seen = {}
    if spec is not None and line["photos"] and any(
            not spec.get(k) for k in china_autofill.VISUAL
            if china_lib.active(china_lib.FIELD[k], spec)):
        seen = _read_photo(line["china_order_id"], line["photos"])
        if not seen:
            notes.append("The photo could not be read.")
    elif not line["photos"]:
        notes.append("Add a photo and the colours are read from it.")
    spec = china_lib.autofill_merge(
        conn, line_id,
        fill=lambda s, m: china_autofill.second_fill(s, m, product, options, seen))
    open_now = [china_lib.LABEL[k] for k in ("size", "strap", "logo", "caseC")
                if k in china_autofill.open_choices(product, options)
                and spec is not None and not spec.get(k)]
    if open_now:
        notes.insert(0, "The store sells this watch with a choice of "
                     + ", ".join(x.lower() for x in open_now)
                     + " and this order has no checkout choice, so pick "
                     + ("it" if len(open_now) == 1 else "them") + " yourself.")
    china_lib.autofill_merge(conn, line_id, state="done", note=" ".join(notes))


def _autofill(db, line_ids):
    """Fill lines in from the store listing and the photo, off the request."""
    line_ids = [int(i) for i in line_ids if i]
    if not line_ids:
        return

    def work():
        with AUTOFILL_SLOT:
            for line_id in line_ids:
                conn = _conn(db)
                try:
                    _autofill_one(conn, line_id)
                except Exception as e:
                    print(f"[china] autofill failed for line {line_id}: {e}", flush=True)
                    try:
                        china_lib.autofill_merge(
                            conn, line_id, state="failed",
                            note="The details could not be filled in automatically.")
                    except Exception:
                        pass
                finally:
                    conn.close()

    threading.Thread(target=work, daemon=True).start()


# -------------------------------------------------------------------- staff
def _link(supplier):
    return PUBLIC_BASE + supplier["token"]


def staff_get(h, path, query, *, db, admin):
    p = _params(query)
    conn = _conn(db)
    try:
        if path == "/china/list":
            supplier = china_lib.default_supplier(conn)
            # Her link shows her prices and lets its holder edit her sheet, so
            # it is handed to admins only, like every other supplier-cost figure.
            h._json(200, {"orders": china_lib.list_orders(conn),
                          "link": _link(supplier) if admin else "",
                          "supplier": supplier["name"], "fields": china_lib.FIELDS,
                          "defaults": china_lib.get_defaults(supplier),
                          "admin": bool(admin)})
        elif path == "/china/order":
            h._json(200, china_lib.staff_order(conn, _int(p.get("id")), admin=admin))
        elif path == "/china/candidates":
            h._json(200, {"orders": china_lib.candidates(conn)})
        elif path == "/china/routed":
            h._json(200, {"routed": {str(k): v for k, v in
                                     china_lib.routed_orders(conn).items()}})
        elif path == "/china/photo":
            _send_photo(h, _int(p.get("order")), p.get("name"))
        elif path == "/china/export":
            order = china_lib._order(conn, _int(p.get("id")))
            if not order["version"]:
                raise ChinaError("Send the order first.", 409)
            view = "her" if p.get("view") == "her" else "sent"
            _send_export(h, order, view, bool(admin), p.get("fmt"))
        else:
            h._json(404, {"error": "not found"})
    except ChinaError as e:
        _fail(h, e)
    finally:
        conn.close()


def _move_orders(conn, ids, frm, to, why, actor, order_event):
    """Move our own orders with a China order, never past where staff put
    them: only a row still in one of `frm` moves. The timeline entry uses the
    same "old -> new" wording /orders/update writes, so the order's history
    reads the same whichever page moved it. Returns [(order_no, to)]."""
    moved = []
    for oid in ids:
        row = conn.execute(
            "SELECT status, order_no FROM orders WHERE id=? "
            "AND COALESCE(supplier_visible,0)=0", (oid,)).fetchone()
        if not row or row["status"] not in frm:
            continue
        conn.execute("UPDATE orders SET status=? WHERE id=?", (to, oid))
        order_event(conn, oid, "status", f"{row['status']} -> {to} ({why})", actor)
        if row["order_no"] is not None:
            moved.append((row["order_no"], to))
    return moved


def _mirror(moved):
    """Best-effort Status update in the legacy Orders sheet, off the request
    thread. The local database is authoritative, exactly as in /orders/update,
    which does this same write inline for a single order."""
    if not moved:
        return

    def run():
        try:
            import google_api
            import order_stages
            access = google_api.access_token()
            if not access:
                return
            for order_no, status in moved:
                google_api.update_order_field(access, order_no, "Status",
                                              order_stages.label(status))
        except Exception as e:
            print(f"[china] sheet mirror skipped: {e}", flush=True)

    threading.Thread(target=run, daemon=True).start()


def staff_post(h, path, query, *, db, actor, admin, order_event, hub_event):
    conn = _conn(db)
    try:
        if path == "/china/line/photo":
            line = _int(_params(query).get("line"), "line")
            data = _body(h, china_lib.MAX_PHOTO_BYTES)
            first = not china_lib._line(conn, line)["photos"]
            oid = china_lib.add_line_photo(conn, line, data)
            if first:               # a line's first photo: read the colours off it
                china_lib.autofill_merge(conn, line, state="queued")
                _autofill(db, [line])
            h._json(200, china_lib.staff_order(conn, oid, admin=admin))
            return
        p = _json_body(h)
        if path == "/china/create":
            supplier = china_lib.default_supplier(conn)
            oid = china_lib.create_order(conn, supplier["id"], actor)
            skipped, new = [], []
            for source in (p.get("order_ids") or [])[:60]:
                try:
                    new.append(china_lib.add_order_line(conn, oid, _int(source)))
                except ChinaError as e:
                    skipped.append(str(e))
            _autofill(db, new)
            hub_event("china_order_created", f"{china_lib.code(oid)} started", actor,
                      app="orders")
            h._json(200, {"id": oid, "skipped": skipped})
        elif path == "/china/line/add":
            oid, skipped, new = _int(p.get("id")), [], []
            if p.get("title") is not None:
                new.append(china_lib.add_stock_line(conn, oid, p.get("title")))
            for source in (p.get("order_ids") or [])[:60]:
                try:
                    new.append(china_lib.add_order_line(conn, oid, _int(source)))
                except ChinaError as e:
                    skipped.append(str(e))
            _autofill(db, new)
            out = china_lib.staff_order(conn, oid, admin=admin)
            out["skipped"] = skipped
            h._json(200, out)
        elif path == "/china/line/update":
            spec = p.get("spec") if isinstance(p.get("spec"), dict) else {}
            confirm = p.get("confirm")
            if confirm != "all":
                confirm = [str(k) for k in confirm][:30] if isinstance(confirm, list) else None
            oid = china_lib.update_line(conn, _int(p.get("line"), "line"), spec,
                                        qty=p.get("qty"), title=p.get("title"),
                                        confirm=confirm)
            h._json(200, china_lib.staff_order(conn, oid, admin=admin))
        elif path == "/china/line/autofill":
            # "Read again": drop what the photo and plain inference supplied,
            # keep everything a person or an exact source set, and re-read.
            line = _int(p.get("line"), "line")
            oid = china_lib._line(conn, line)["china_order_id"]
            if china_lib.autofill_merge(conn, line, state="queued", note="",
                                        reset=("photo", "assumed")) is None:
                raise ChinaError("This order's lines are locked.", 409)
            _autofill(db, [line])
            h._json(200, china_lib.staff_order(conn, oid, admin=admin))
        elif path == "/china/defaults":
            supplier = china_lib.default_supplier(conn)
            h._json(200, {"defaults": china_lib.set_defaults(conn, supplier["id"], p)})
        elif path == "/china/line/remove":
            oid = china_lib.remove_line(conn, _int(p.get("line"), "line"))
            h._json(200, china_lib.staff_order(conn, oid, admin=admin))
        elif path == "/china/line/photo/remove":
            oid = china_lib.remove_line_photo(conn, _int(p.get("line"), "line"),
                                              str(p.get("name") or ""))
            h._json(200, china_lib.staff_order(conn, oid, admin=admin))
        elif path == "/china/send":
            oid = _int(p.get("id"))
            out = china_lib.send(conn, oid, actor)      # leaves the transaction open
            code = out["code"]
            moved = _move_orders(conn, out["linked"], ("pending",), "ordered",
                                 f"China order {code}", actor, order_event)
            moved += _move_orders(conn, out["unlinked"], ("ordered",), "pending",
                                  f"taken off China order {code}", actor, order_event)
            conn.commit()
            _mirror(moved)
            hub_event("china_order_sent",
                      f"{code} version {out['version']} sent to the China supplier",
                      actor, app="orders")
            h._json(200, china_lib.staff_order(conn, oid, admin=admin))
        elif path == "/china/status":
            oid, target = _int(p.get("id")), str(p.get("to") or "")
            conn.execute("BEGIN IMMEDIATE")
            try:
                out = china_lib.set_status(conn, oid, target)
                code = out["code"]
                if target == "shipped":
                    moved = _move_orders(conn, out["linked"], ("ordered",), "shipped",
                                         f"China order {code}", actor, order_event)
                elif target == "received":
                    moved = _move_orders(conn, out["linked"], ("ordered", "shipped"),
                                         "received", f"China order {code}", actor,
                                         order_event)
                else:
                    moved = _move_orders(conn, out["linked"], ("ordered",), "pending",
                                         f"China order {code} cancelled", actor,
                                         order_event)
                conn.commit()
                _mirror(moved)
            except Exception:
                conn.rollback()
                raise
            hub_event("china_order_status", f"{code} marked {target}", actor, app="orders")
            h._json(200, china_lib.staff_order(conn, oid, admin=admin))
        elif path == "/china/delete":
            china_lib.delete_draft(conn, _int(p.get("id")))
            h._json(200, {"ok": True})
        elif path == "/china/link/reset":
            if not admin:
                raise ChinaError("Only an admin can replace the supplier's link.", 403)
            supplier = china_lib.default_supplier(conn)
            token = china_lib.reset_token(conn, supplier["id"])
            hub_event("china_link_reset", "China supplier link replaced", actor,
                      app="orders")
            h._json(200, {"link": PUBLIC_BASE + token})
        elif path == "/china/supplier/rename":
            supplier = china_lib.default_supplier(conn)
            h._json(200, {"supplier": china_lib.rename_supplier(
                conn, supplier["id"], p.get("name"))})
        else:
            h._json(404, {"error": "not found"})
    except ChinaError as e:
        _fail(h, e)
    finally:
        conn.close()


# ------------------------------------------------------------------- public
def _public_parts(path):
    parts = [x for x in path.split("/") if x]      # ["cn", token, ...]
    return (parts[1] if len(parts) > 1 else ""), parts[2:]


def public_get(h, path, query, *, db):
    token, rest = _public_parts(path)
    conn = _conn(db)
    try:
        supplier = china_lib.supplier_by_token(conn, token)
        if not supplier:
            if rest:
                h._json(404, {"error": "This link is not active."})
            else:
                h._send_document(404, china_pages.closed_page())
            return
        if not rest:
            h._send_document(200, china_pages.public_page())
        elif rest == ["data"]:
            h._json(200, {"supplier": supplier["name"],
                          "orders": china_lib.public_orders(conn, supplier["id"])})
        elif len(rest) == 3 and rest[0] == "photo":
            order = china_lib.owned_order(conn, supplier["id"], rest[1])
            if not order or rest[2] not in china_lib.public_photo_names(order):
                h._json(404, {"error": "not found"})
                return
            _send_photo(h, order["id"], rest[2])
        elif len(rest) == 2 and rest[0] == "export" and "." in rest[1]:
            order_code, fmt = rest[1].rsplit(".", 1)
            order = china_lib.owned_order(conn, supplier["id"], order_code)
            if not order:
                h._json(404, {"error": "not found"})
                return
            _send_export(h, order, "her", True, fmt)
        else:
            h._json(404, {"error": "not found"})
    except ChinaError as e:
        _fail(h, e)
    finally:
        conn.close()


def public_post(h, path, query, *, db, hub_event):
    token, rest = _public_parts(path)
    conn = _conn(db)
    try:
        supplier = china_lib.supplier_by_token(conn, token)
        if not supplier:
            h._json(404, {"error": "This link is not active."})
            return
        if rest == ["photo"]:
            p = _params(query)
            data = _body(h, china_lib.MAX_PHOTO_BYTES)
            order = china_lib.owned_order(conn, supplier["id"], p.get("code"))
            if not order:
                raise ChinaError("No such order.", 404)
            line = p.get("line") or "0"
            china_lib.add_her_photo(conn, order["id"],
                                    _int(line, "line") if line != "0" else None, data)
        else:
            p = _json_body(h)
            order = china_lib.owned_order(conn, supplier["id"], p.get("code"))
            if not order:
                raise ChinaError("No such order.", 404)
            if rest == ["save"]:
                china_lib.save_her(conn, order["id"], p.get("her"))
            elif rest == ["photo", "remove"]:
                china_lib.remove_her_photo(conn, order["id"], str(p.get("name") or ""))
            elif rest == ["shipped"]:
                china_lib.her_shipped(conn, order["id"], p.get("tracking"))
                hub_event("china_shipped_reported",
                          f"{china_lib.code(order['id'])}: the supplier says it has shipped",
                          "china-supplier", app="orders")
            else:
                h._json(404, {"error": "not found"})
                return
        fresh = china_lib.owned_order(conn, supplier["id"], china_lib.code(order["id"]))
        h._json(200, {"order": china_lib.sheet(fresh, "her")})
    except ChinaError as e:
        _fail(h, e)
    finally:
        conn.close()
