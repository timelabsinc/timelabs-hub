#!/usr/bin/env python3
"""Serves a customer's Instagram profile picture: GET /<instagram-scoped-id>.

The CDN URL Graph returns for profile_pic expires within hours, so the copy
stored on the customer row goes 403 and the dashboard drops to initials. This
asks Graph for a fresh URL on demand, streams the image bytes, and caches them
for six hours. Sits behind nginx /ops/ig-avatar/ (labs-api-gate); never
exposed directly.
"""
import http.server
import threading
import time

import requests

HOST = "127.0.0.1"
PORT = 8904
ENV_PATH = "/root/ops-dashboard/.env"
TTL_OK = 6 * 3600        # a fetched picture
TTL_MISS = 10 * 60       # accounts with no picture, or a Graph error
MAX_ENTRIES = 2000

LOCK = threading.Lock()
CACHE = {}               # igsid -> (expires_at, content_type or None, bytes or None)


def load_env():
    env = {}
    with open(ENV_PATH) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


ENV = load_env()
TOKEN = ENV.get("META_PAGE_TOKEN") or ENV.get("META_ACCESS_TOKEN")
GRAPH = "https://graph.facebook.com/" + ENV.get("META_GRAPH_VERSION", "v21.0")

# Instagram Login (Sept 2026): once the connection screen has stored an Instagram token, profile
# pictures come from graph.instagram.com with it. Without that file the Page-token path above stays.
try:
    import ig_token_store as _store
    _ig_token = _store.token_value()
    if _ig_token:
        TOKEN = _ig_token
        GRAPH = _store.GRAPH
except Exception:  # noqa: BLE001 - the store is optional here
    pass


def fetch(igsid):
    """Returns (content_type, bytes) or (None, None) when there is no picture."""
    r = requests.get(
        f"{GRAPH}/{igsid}",
        params={"fields": "profile_pic", "access_token": TOKEN},
        timeout=10,
    )
    if r.status_code != 200:
        return None, None
    url = r.json().get("profile_pic")
    if not url:
        return None, None
    img = requests.get(url, timeout=10)
    if img.status_code != 200 or not img.content:
        return None, None
    return img.headers.get("Content-Type", "image/jpeg"), img.content


def lookup(igsid):
    now = time.time()
    with LOCK:
        hit = CACHE.get(igsid)
        if hit and hit[0] > now:
            return hit[1], hit[2]
    try:
        ctype, data = fetch(igsid)
    except requests.RequestException:
        ctype, data = None, None
    with LOCK:
        if len(CACHE) >= MAX_ENTRIES:
            CACHE.clear()
        CACHE[igsid] = (now + (TTL_OK if data else TTL_MISS), ctype, data)
    return ctype, data


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        igsid = self.path.split("?", 1)[0].strip("/")
        if not igsid.isdigit() or len(igsid) > 32:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        ctype, data = lookup(igsid)
        if not data:
            self.send_response(404)
            self.send_header("Cache-Control", "private, max-age=600")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=21600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    server = http.server.ThreadingHTTPServer((HOST, PORT), Handler)
    server.serve_forever()
