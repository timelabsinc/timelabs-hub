#!/usr/bin/env python3
"""Colourways: the HTTP layer.

agent_chat_server keeps two thin methods that check the caller has the
"colourways" tool and hand the request here, the same split china_http uses.
Making pictures needs the tool; putting a listing on the store needs an admin,
checked again here because it is the one action that changes the live shop.
"""
import json
import os
import re
import threading
import urllib.parse

import colourways_lib as L
from colourways_lib import ColourwayError

BODY_LIMIT = 24 * 1024 * 1024        # two photos as data URIs, resized in the browser
_RECOVERED = False
_RECOVER_LOCK = threading.Lock()


def _recover_once():
    """Rows left 'working' by a restart can never finish: close them once."""
    global _RECOVERED
    if _RECOVERED:
        return
    with _RECOVER_LOCK:
        if not _RECOVERED:
            L.recover_stuck()
            _RECOVERED = True


def _params(query):
    return {k: v[0] for k, v in urllib.parse.parse_qs(query or "").items()}


def _body(h):
    length = int(h.headers.get("Content-Length", 0) or 0)
    if length > BODY_LIMIT:
        raise ColourwayError("Those photos are too large to send.", 413)
    try:
        data = json.loads(h.rfile.read(length).decode() or "{}") if length else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ColourwayError("Bad request.")
    if not isinstance(data, dict):
        raise ColourwayError("Bad request.")
    return data


def _send_file(h, path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        h._json(404, {"error": "not found"})
        return
    h.send_response(200)
    h.send_header("Content-Type", "image/jpeg")
    h.send_header("Content-Length", str(len(data)))
    h.send_header("X-Content-Type-Options", "nosniff")
    # Addresses carry ?v=<mtime>, so a changed picture is a new address.
    h.send_header("Cache-Control", "private, max-age=86400")
    h.end_headers()
    h.wfile.write(data)


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ColourwayError("Missing id.")


def get(h, path, query, admin):
    _recover_once()
    try:
        p = _params(query)
        if path == "/colourways/state":
            h._json(200, {"jobs": L.recent_jobs(), "sheet": L.last_sheet(),
                          "engines": L.engine_state(), "admin": bool(admin)})
            return
        if path == "/colourways/catalogue":
            h._json(200, {"watches": L.catalogue(refresh=p.get("refresh") == "1")})
            return
        if path == "/colourways/job":
            job = L.job_public(L.job_row(_int(p.get("id"))))
            if not job:
                raise ColourwayError("That one is gone.", 404)
            h._json(200, {"job": job})
            return
        m = re.match(r"^/colourways/file/(\d+)/([a-z-]+\.jpg)$", path)
        if m and m.group(2) in L.JOB_FILES:
            _send_file(h, os.path.join(L.job_dir(m.group(1)), m.group(2)))
            return
        m = re.match(r"^/colourways/sheet/(\d+)/(sheet|dial-\d{1,2})\.jpg$", path)
        if m:
            _send_file(h, os.path.join(L.sheet_dir(m.group(1)), m.group(2) + ".jpg"))
            return
        h._json(404, {"error": "not found"})
    except ColourwayError as exc:
        h._json(exc.status, {"error": str(exc)})


def post(h, path, actor, admin, hub_event=None):
    _recover_once()
    try:
        data = _body(h)
        if path == "/colourways/sheet":
            h._json(200, {"sheet": L.add_sheet(data.get("image"), actor)})
            return
        if path == "/colourways/sheet/tap":
            sheet, n = L.tap_sheet(_int(data.get("sheet_id")), data.get("fx"), data.get("fy"))
            h._json(200, {"sheet": sheet, "n": n})
            return
        if path == "/colourways/make":
            # several watches x several dials: one job each, queued
            ids = L.start_batch(data, actor) if "bases" in data else [L.start_job(data, actor)]
            jobs = [L.job_public(L.job_row(i)) for i in ids]
            h._json(200, {"job": jobs[0], "jobs": jobs})
            return
        if path == "/colourways/retry":
            note = data.get("note") if "note" in data else None
            jid = L.retry_job(_int(data.get("id")), note, actor)
            h._json(200, {"job": L.job_public(L.job_row(jid))})
            return
        if path == "/colourways/plan":
            h._json(200, {"plan": L.plan(_int(data.get("id")), data)})
            return
        if path == "/colourways/discard":
            L.discard(_int(data.get("id")))
            h._json(200, {"ok": True})
            return
        if path == "/colourways/publish":
            if not admin:
                raise ColourwayError("Only an admin can put a listing on the store.", 403)
            job = L.publish(_int(data.get("id")), data, actor, hub_event=hub_event)
            h._json(200, {"job": job})
            return
        h._json(404, {"error": "not found"})
    except ColourwayError as exc:
        h._json(exc.status, {"error": str(exc)})
