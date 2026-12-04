#!/usr/bin/env python3
"""Colourways: records, the picture job and the Shopify listing.

One job is one new colourway of a watch we already sell:

  a base     a listing on the store, or a photo uploaded here
  a look     a dial picked out of a dial-sheet photo, or a reference watch
  a picture  the base photo with that look applied (colourways_img.py)
  a listing  a copy of the base listing with the colour words changed

A dial from a dial sheet is put on in code (colourways_swap.py, no image
model, a few seconds); a reference watch still needs an image engine. Several
watches times several dials make one picture each: every picture is its own
job, queued, and one worker makes them in turn.

Imported by agent_chat_server, which runs on system Python: stdlib only here.
Anything that needs Pillow goes through colourways_img.py as a subprocess.

Nothing in this file writes to the store except publish(), and publish() is
only ever reached from the admin-only endpoint behind the Publish button.
"""
import base64
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

BASE = "/root/ops-dashboard"
DB = os.path.join(BASE, "data", "hermes.db")
ROOT = os.path.join(BASE, "data", "colourways")
IMAGING_PY = os.path.join(BASE, "venv-imaging", "bin", "python")
IMG_SCRIPT = os.path.join(BASE, "colourways_img.py")

# Finished pictures are filed in Drop so they stay in the media library, and
# Shopify fetches them from a Drop share link that is removed straight after.
DROP_ROOT = "/srv/timelabs-drop"
DROP_DIR = "Colourways"
DROP_SHARES = os.path.join(DROP_ROOT, ".shares")
PUBLIC_BASE = "https://ops.timelabsco.in"
STORE_URL = "https://timelabsco.in"

MAX_UPLOAD = 9 * 1024 * 1024
JOB_FILES = {"base.jpg", "look.jpg", "result.jpg", "thumb.jpg",
             "base-tlco.jpg", "result-tlco.jpg", "thumb-tlco.jpg"}

# The free engine: a public Space that edits with more than one input image.
# It answers without a key for a few pictures a day and for many more with a
# free Hugging Face token (HF_TOKEN, set under Renders > Engines).
KLEIN_HOST = "https://prithivmlmods-flux-2-klein-edit-ultra-fast.hf.space"
KLEIN_LABEL = "FLUX.2 Klein"

JOB_SLOT = threading.BoundedSemaphore(1)     # held by the one worker
MAX_BATCH = 24                                # pictures asked for at once
PUBLISH_LOCK = threading.Lock()
_SCHEMA_LOCK = threading.Lock()
_schema_ready = False
_CATALOGUE = {"at": 0.0, "rows": []}
_CATALOGUE_LOCK = threading.Lock()
CATALOGUE_TTL = 600


class ColourwayError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ storage
def db():
    global _schema_ready
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    if not _schema_ready:
        with _SCHEMA_LOCK:
            if not _schema_ready:
                ensure_schema(conn)
                conn.commit()
                _schema_ready = True
    return conn


def ensure_schema(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS colourway_sheets ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  created_by TEXT,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')),"
        "  width INTEGER, height INTEGER,"
        "  dials TEXT NOT NULL DEFAULT '[]')")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS colourways ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  created_by TEXT,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')),"
        "  mode TEXT NOT NULL,"               # dial | look
        "  colour TEXT, note TEXT,"
        "  base_kind TEXT NOT NULL,"          # product | upload
        "  base_product_id TEXT, base_title TEXT,"
        "  copy_product_id TEXT, copy_title TEXT,"   # the listing a publish copies
        "  status TEXT NOT NULL DEFAULT 'working',"  # working | made | failed | published
        "  step TEXT, error TEXT, engine TEXT, info TEXT,"
        "  has_tlco INTEGER NOT NULL DEFAULT 0, tlco_error TEXT,"
        "  product_id TEXT, product_handle TEXT, product_status TEXT,"
        "  published_at TEXT, publish_log TEXT)")


def job_dir(job_id):
    return os.path.join(ROOT, "jobs", str(int(job_id)))


def sheet_dir(sheet_id):
    return os.path.join(ROOT, "sheets", str(int(sheet_id)))


def _update(job_id, **fields):
    if not fields:
        return
    conn = db()
    try:
        cols = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE colourways SET {cols} WHERE id=?",
                     (*fields.values(), int(job_id)))
        conn.commit()
    finally:
        conn.close()


def job_row(job_id):
    conn = db()
    try:
        row = conn.execute("SELECT * FROM colourways WHERE id=?",
                           (int(job_id),)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def _stamp(job_id, name):
    """A cache-buster for a job image: its modified time, or None if absent."""
    path = os.path.join(job_dir(job_id), name)
    try:
        return int(os.path.getmtime(path))
    except OSError:
        return None


def job_public(row):
    """A job as the page needs it. No file paths leave the server."""
    if not row:
        return None
    jid = row["id"]
    files = {}
    for key, name in (("base", "base.jpg"), ("look", "look.jpg"),
                      ("result", "result.jpg"), ("thumb", "thumb.jpg"),
                      ("result_tlco", "result-tlco.jpg"),
                      ("thumb_tlco", "thumb-tlco.jpg")):
        stamp = _stamp(jid, name)
        if stamp:
            files[key] = f"/ops/agent/api/colourways/file/{jid}/{name}?v={stamp}"
    out = {k: row.get(k) for k in (
        "id", "created_at", "mode", "colour", "note", "base_kind", "base_title",
        "copy_product_id", "copy_title", "status", "step", "error", "engine",
        "has_tlco", "tlco_error", "product_handle", "product_status",
        "published_at")}
    out["files"] = files
    out["maker"] = "code" if os.path.exists(os.path.join(job_dir(jid), "dial.json")) else "engine"
    try:
        out["info"] = json.loads(row.get("info") or "{}")
    except json.JSONDecodeError:
        out["info"] = {}
    if row.get("product_handle"):
        out["store_url"] = f"{STORE_URL}/products/{row['product_handle']}"
    if row.get("product_id"):
        out["admin_url"] = _admin_url(row["product_id"])
        try:
            out["publish_error"] = json.loads(row.get("publish_log") or "{}").get("error")
        except json.JSONDecodeError:
            out["publish_error"] = None
    return out


def recent_jobs(limit=60):
    conn = db()
    try:
        rows = conn.execute(
            "SELECT * FROM colourways ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    finally:
        conn.close()
    return [job_public(dict(r)) for r in rows]


def sheet_public(row):
    if not row:
        return None
    sid = row["id"]
    try:
        dials = json.loads(row["dials"] or "[]")
    except json.JSONDecodeError:
        dials = []
    for d in dials:
        d["url"] = f"/ops/agent/api/colourways/sheet/{sid}/{d['file']}"
    return {"id": sid, "created_at": row["created_at"],
            "width": row["width"], "height": row["height"],
            "url": f"/ops/agent/api/colourways/sheet/{sid}/sheet.jpg",
            "dials": dials}


def last_sheet():
    conn = db()
    try:
        row = conn.execute(
            "SELECT * FROM colourway_sheets ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    return sheet_public(dict(row)) if row else None


def sheet_row(sheet_id):
    conn = db()
    try:
        row = conn.execute("SELECT * FROM colourway_sheets WHERE id=?",
                           (int(sheet_id),)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


# ----------------------------------------------------------------- pictures
def _img(*args, timeout=180, soft=False):
    """Run one colourways_img.py command and return its JSON answer. With
    soft, an answer that is only an error comes back to the caller, which
    knows what that error means; otherwise it is a picture that would not open."""
    try:
        proc = subprocess.run([IMAGING_PY, IMG_SCRIPT, *map(str, args)],
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ColourwayError("The picture step took too long. Try again.", 504)
    try:
        data = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        raise ColourwayError("The picture step failed. Try again.", 500)
    if proc.returncode != 0 or (not soft and isinstance(data, dict) and data.get("error")
                                and len(data) == 1):
        raise ColourwayError("That picture could not be read. Try another photo.")
    return data


def _decode_upload(data_uri):
    m = re.match(r"^data:image/(png|jpeg|jpg|webp);base64,(.+)$", str(data_uri or ""), re.S)
    if not m:
        raise ColourwayError("The photo must be a PNG, JPEG or WebP.")
    try:
        raw = base64.b64decode(m.group(2), validate=True)
    except Exception:
        raise ColourwayError("That photo could not be read.")
    if not raw or len(raw) > MAX_UPLOAD:
        raise ColourwayError("That photo is empty or over 9 MB.")
    return raw


def _save_upload(data_uri, dest):
    """Write an uploaded photo as an upright, sensibly sized JPEG at dest."""
    raw = _decode_upload(data_uri)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".upload"
    with open(tmp, "wb") as fh:
        fh.write(raw)
    try:
        _img("tidy", tmp, dest, timeout=60)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _fetch(url, dest):
    """Download one of the store's own photos. The address always comes from
    Shopify's answer, never from the browser, and only its CDN is accepted."""
    parsed = urllib.parse.urlparse(str(url or ""))
    if parsed.scheme != "https" or parsed.hostname != "cdn.shopify.com":
        raise ColourwayError("That photo is not on the store.")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".download"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "labs-os/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as fh:
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > 30 * 1024 * 1024:
                    raise ColourwayError("That store photo is too large.")
                fh.write(chunk)
        _img("tidy", tmp, dest, timeout=60)
    except OSError as exc:
        raise ColourwayError(f"Could not fetch the store photo: {exc}", 502)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def add_sheet(data_uri, actor):
    """Store a dial-sheet photo and find the dials on it."""
    conn = db()
    try:
        cur = conn.execute("INSERT INTO colourway_sheets (created_by) VALUES (?)", (actor,))
        conn.commit()
        sid = cur.lastrowid
    finally:
        conn.close()
    folder = sheet_dir(sid)
    try:
        _save_upload(data_uri, os.path.join(folder, "sheet.jpg"))
        found = _img("dials", os.path.join(folder, "sheet.jpg"), folder)
    except ColourwayError:
        conn = db()
        try:
            conn.execute("DELETE FROM colourway_sheets WHERE id=?", (sid,))
            conn.commit()
        finally:
            conn.close()
        shutil.rmtree(folder, ignore_errors=True)
        raise
    conn = db()
    try:
        conn.execute("UPDATE colourway_sheets SET width=?, height=?, dials=? WHERE id=?",
                     (found.get("w"), found.get("h"),
                      json.dumps(found.get("dials") or []), sid))
        conn.commit()
    finally:
        conn.close()
    return sheet_public(sheet_row(sid))


def tap_sheet(sheet_id, fx, fy):
    """Add the dial under a tapped point to a sheet's list."""
    row = sheet_row(sheet_id)
    if not row:
        raise ColourwayError("That dial photo is gone. Upload it again.", 404)
    try:
        fx, fy = float(fx), float(fy)
    except (TypeError, ValueError):
        raise ColourwayError("Tap on a dial in the photo.")
    if not (0 <= fx <= 1 and 0 <= fy <= 1):
        raise ColourwayError("Tap on a dial in the photo.")
    dials = json.loads(row["dials"] or "[]")
    for d in dials:                       # already known: just pick it
        if (fx - d["fx"]) ** 2 + ((fy - d["fy"]) * row["height"] / row["width"]) ** 2 <= d["fr"] ** 2:
            return sheet_public(row), d["n"]
    n = 1 + max([d["n"] for d in dials] or [0])
    folder = sheet_dir(sheet_id)
    found = _img("tap", os.path.join(folder, "sheet.jpg"), fx, fy, folder, n, soft=True)
    if not found.get("dial"):
        raise ColourwayError("Could not find a dial there. Tap the middle of the dial.")
    dials.append(found["dial"])
    conn = db()
    try:
        conn.execute("UPDATE colourway_sheets SET dials=? WHERE id=?",
                     (json.dumps(dials), int(sheet_id)))
        conn.commit()
    finally:
        conn.close()
    return sheet_public(sheet_row(sheet_id)), n


# ------------------------------------------------------------------ engines
def _engine_modules():
    import render_engines
    return render_engines


def _klein(prompt, images, out_path):
    """One edit on the free Space. Images go in as data URIs, in order."""
    eng = _engine_modules()
    uris = []
    for path in images:
        with open(path, "rb") as fh:
            uris.append("data:image/jpeg;base64," + base64.b64encode(fh.read()).decode())
    payload = json.dumps({"data": [json.dumps(uris), prompt,
                                   secrets.randbelow(2 ** 31 - 1), False,
                                   1024, 1024, 4, 1.0]}).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "labs-os/1.0"}
    token = eng._env("HF_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = KLEIN_HOST + "/gradio_api/call/edit_image"
    started = time.time()
    try:
        req = urllib.request.Request(url, data=payload, headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            event_id = json.loads(resp.read().decode()).get("event_id")
    except urllib.error.HTTPError as exc:
        raise eng.EngineError(f"{KLEIN_LABEL} refused the request ({exc.code})")
    except (OSError, json.JSONDecodeError) as exc:
        raise eng.EngineError(f"could not reach {KLEIN_LABEL}: {exc}")
    if not event_id:
        raise eng.EngineError(f"{KLEIN_LABEL} did not start the job")
    body = event = None
    try:
        req = urllib.request.Request(f"{url}/{event_id}", headers=headers)
        with urllib.request.urlopen(req, timeout=420) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("event:"):
                    event = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and event in ("complete", "error"):
                    body = line.split(":", 1)[1].strip()
                    break
    except OSError as exc:
        raise eng.EngineError(f"lost the connection to {KLEIN_LABEL}: {exc}")
    if event == "error":
        raise eng.EngineError(eng._hf_error_text(body, KLEIN_LABEL))
    if event != "complete" or not body:
        raise eng.EngineError(f"{KLEIN_LABEL} closed without returning an image")

    def find(o):
        if isinstance(o, str) and o.startswith("data:image"):
            return o
        if isinstance(o, dict):
            o = list(o.values())
        if isinstance(o, list):
            for v in o:
                got = find(v)
                if got:
                    return got
        return None

    try:
        image = find(json.loads(body))
        blob = base64.b64decode(image.split(",", 1)[1]) if image else b""
    except (json.JSONDecodeError, ValueError, IndexError):
        blob = b""
    if not blob:
        raise eng.EngineError(f"{KLEIN_LABEL} returned no image")
    tmp = out_path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(blob)
    os.replace(tmp, out_path)
    eng._validate_image(out_path, KLEIN_LABEL)
    return {"path": out_path, "engine": "hf_space", "model": KLEIN_LABEL,
            "seconds": round(time.time() - started, 1)}


def engine_help(problems):
    """Turn raw engine errors into one sentence a person can act on."""
    text = " | ".join(problems).lower()
    billing = "billing" in text
    quota = "quota" in text
    if billing and quota:
        return ("No picture engine is switched on. Google Cloud billing is off for the "
                "project the Google engine uses, and the free engine has used up today's "
                "no-key allowance. Fix either one: turn billing back on in Google Cloud, "
                "or add a free Hugging Face token under Renders, Engines.")
    if quota:
        return ("The free picture engine has used up its allowance for now. Add a free "
                "Hugging Face token under Renders, Engines, or try again later.")
    if billing:
        return ("Google Cloud billing is off for the project the Google picture engine "
                "uses, and the free engine did not answer. Turn billing back on, or try again.")
    return "The picture engine did not answer. Try again in a minute."


# When Google answers "billing is off", asking again on every picture only adds
# a slow failure in front of the free engine. Remember it for half an hour.
_VERTEX_DOWN = {"until": 0.0}


def _vertex_usable(eng):
    return eng.vertex_available() and time.time() >= _VERTEX_DOWN["until"]


def make_image(prompt, images, out_path):
    """Generate with the best engine that answers: Google first, then the free one."""
    eng = _engine_modules()
    problems = []
    if _vertex_usable(eng):
        try:
            return eng.generate_vertex(prompt, images, out_path=out_path)
        except eng.EngineError as exc:
            problems.append(str(exc))
            if "billing" in str(exc).lower() or " 403" in str(exc):
                _VERTEX_DOWN["until"] = time.time() + 1800
    elif eng.vertex_available():
        problems.append("billing is off for the Google project")
    try:
        return _klein(prompt, images, out_path)
    except eng.EngineError as exc:
        problems.append(str(exc))
    raise ColourwayError(engine_help(problems), 502)


def engine_state():
    eng = _engine_modules()
    return {"google": bool(_vertex_usable(eng)),
            "free_token": bool(eng._env("HF_TOKEN"))}


# ------------------------------------------------------------------ prompts
def dial_prompt(colour, note=""):
    named = f"The new dial is {colour.lower()}: " if colour else ""
    reads = (f"The finished dial must read clearly as {colour.lower()}, lit as a clean "
             "studio product photo. " if colour else
             "Light the new dial as a clean studio product photo. ")
    return (
        "Image 1 is a studio product photo of a wristwatch. Image 2 is a loose watch "
        "dial on its own.\n"
        "Edit image 1 so the watch wears the dial from image 2. " + named +
        "change only the dial surface inside the bezel so its colour, shading and "
        "engraved pattern match image 2.\n"
        "Keep everything else in image 1 exactly as it is: the same hands at the same "
        "time, the same hour markers, the same logo and dial text in the same places, "
        "the same date window, the same bezel, case, crown and bracelet, the same plain "
        "background and watermark, the same camera angle, framing and lighting.\n"
        + reads + "Do not add, remove or change any text. Return one image."
        + _note(note))


def look_prompt(colour, note=""):
    named = f" The new dial is {colour.lower()}." if colour else ""
    return (
        "Image 1 is our studio product photo of a wristwatch. Image 2 is a reference "
        "photo of a different watch.\n"
        "Redraw the watch in image 1 in the colourway of image 2: match the dial colour, "
        "the bezel colour and the metal colour of the case and bracelet to image 2."
        + named + "\n"
        "Keep image 1's own watch and its photo: the same case shape, bezel shape, hands, "
        "hour markers and bracelet style, and the same camera angle, framing, plain "
        "background, watermark and studio lighting.\n"
        "Keep the brand name and all dial text exactly as they are in image 1. Do not "
        "copy any logo, crown, brand name or wording from image 2. Return one image."
        + _note(note))


def _note(note):
    note = re.sub(r"\s+", " ", str(note or "")).strip()[:300]
    return f"\nOne more instruction from the owner: {note}" if note else ""


# ------------------------------------------------------------------ colours
# A plain colour word -> the store's Shop-by-look tag. Longest names first, so
# "ice blue" is not read as "blue".
COLOUR_TAGS = [
    ("ice blue", "colour-ice-blue"), ("tiffany", "colour-ice-blue"),
    ("turquoise", "colour-ice-blue"), ("chocolate", "colour-brown"),
    ("burgundy", "colour-red"), ("maroon", "colour-red"),
    ("sky blue", "colour-ice-blue"), ("navy", "colour-blue"),
    ("olive", "colour-green"), ("salmon", "colour-pink"),
    ("purple", "colour-pink"), ("violet", "colour-pink"),
    ("silver", "colour-white"), ("black", "colour-black"),
    ("brown", "colour-brown"), ("green", "colour-green"),
    ("white", "colour-white"), ("blue", "colour-blue"),
    ("pink", "colour-pink"), ("red", "colour-red"),
]
# The Shop-by-look collection each colour tag puts a watch in, as the site names it.
LOOK_LABELS = {
    "colour-black": "Black dials", "colour-blue": "Blue dials",
    "colour-ice-blue": "Ice blue and turquoise dials", "colour-green": "Green dials",
    "colour-white": "White and silver dials", "colour-brown": "Brown and chocolate dials",
    "colour-red": "Red and burgundy dials", "colour-pink": "Pink and purple dials",
}
COLOUR_WORDS = [
    "ice blue", "navy blue", "royal blue", "sky blue", "olive green", "rose gold",
    "champagne", "turquoise", "chocolate", "burgundy", "tiffany", "salmon",
    "purple", "violet", "silver", "orange", "yellow", "maroon", "black",
    "brown", "green", "white", "olive", "blue", "pink", "grey", "gray", "gold",
    "navy", "red",
]
# Which measured colours count as "it came out the colour that was asked for".
COLOUR_KIN = [
    {"black", "grey"}, {"white", "silver", "champagne", "grey"},
    {"blue", "turquoise"}, {"green", "turquoise"}, {"red", "brown", "orange", "pink"},
    {"purple", "pink", "blue"}, {"yellow", "champagne", "orange", "brown"},
]
COLOUR_ALIAS = {"violet": "purple", "burgundy": "red", "maroon": "red",
                "chocolate": "brown", "tiffany": "turquoise", "ice blue": "turquoise",
                "navy": "blue", "gray": "grey", "olive": "green", "salmon": "pink",
                "gold": "yellow", "rose gold": "pink"}


def colour_tag(colour):
    name = str(colour or "").lower()
    for word, tag in COLOUR_TAGS:
        if re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", name):
            return tag
    return None


def _plain_colour(colour):
    name = str(colour or "").lower().strip()
    for word in sorted(COLOUR_ALIAS, key=len, reverse=True):
        if word in name:
            return COLOUR_ALIAS[word]
    for word in ("turquoise", "champagne", "purple", "silver", "orange", "yellow",
                 "black", "brown", "green", "white", "blue", "pink", "grey", "red"):
        if word in name:
            return word
    return None


def colour_matches(asked, measured):
    """False only when the picture clearly came out a different colour."""
    a, m = _plain_colour(asked), _plain_colour(measured)
    if not a or not m:
        return True
    return a == m or any(a in kin and m in kin for kin in COLOUR_KIN)


def colour_words_in(text):
    """Colour words that appear in a piece of text, in the order they appear."""
    low = re.sub(r"<[^>]+>", " ", str(text or "")).lower()
    found = []
    for word in COLOUR_WORDS:
        for m in re.finditer(r"(?<![a-z-])" + re.escape(word) + r"(?![a-z])", low):
            found.append((m.start(), word))
    found.sort()
    out, covered = [], []
    for pos, word in found:
        if any(s <= pos < e for s, e in covered):
            continue                       # "blue" inside an "ice blue" already taken
        covered.append((pos, pos + len(word)))
        if word not in out:
            out.append(word)
    return out


def _match_case(seen, new):
    if seen.isupper() and len(seen) > 1:
        return new.upper()
    if seen[:1].isupper():
        return " ".join(w[:1].upper() + w[1:] for w in new.split())
    return new.lower()


def _swap_plain(text, pairs, mark=False):
    for old, new in pairs:
        old, new = str(old or "").strip(), str(new or "").strip()
        if not old or not new or old.lower() == new.lower():
            continue
        body = r"[\s-]+".join(re.escape(w) for w in old.split())
        pat = re.compile(r"(?<![\w-])(?:(an?)(\s+))?(" + body + r")(?!\w)", re.I)

        def rep(m, new=new):
            art, gap, seen = m.group(1), m.group(2), m.group(3)
            word = _match_case(seen, new)
            if mark:
                word = "\x02" + word + "\x03"
            if not art:
                return word
            want = "an" if new[:1].lower() in "aeiou" else "a"
            return (want.capitalize() if art[:1].isupper() else want) + gap + word

        text = pat.sub(rep, text)
    return text


def swap_words(text, pairs, is_html=False, mark=False):
    """Replace whole colour words, keeping each one's capitals. In HTML only
    the words people read are touched, never a tag or an attribute. With mark,
    each replaced word is wrapped in <mark> so a preview can show what changed.

    One pass over the original text per pair would let a later pair rewrite an
    earlier pair's output (blue->green then green->red). Replaced words are
    fenced with control characters until every pair has run."""
    text = str(text or "")
    parts = re.split(r"(<[^>]+>)", text) if is_html else [text]
    out = []
    for part in parts:
        if is_html and part.startswith("<"):
            out.append(part)
            continue
        done = _fenced_swap(part, pairs)
        if mark:
            done = done.replace("\x02", "<mark>").replace("\x03", "</mark>")
        else:
            done = done.replace("\x02", "").replace("\x03", "")
        out.append(done)
    return "".join(out)


def _fenced_swap(text, pairs):
    """Run every pair, never touching a word an earlier pair already wrote."""
    for pair in pairs:
        pieces = re.split("(\x02[^\x03]*\x03)", text)
        text = "".join(piece if piece.startswith("\x02")
                       else _swap_plain(piece, [pair], mark=True)
                       for piece in pieces)
    return text


def preview_html(html_text):
    """A description made safe to show inside the tool: no scripts, no frames,
    no inline handlers. The store's own text is trusted, this is belt and braces."""
    out = re.sub(r"(?is)<(script|style|iframe|object|embed|form)\b.*?</\1\s*>", "", html_text or "")
    out = re.sub(r"(?is)<(script|style|iframe|object|embed|form|link|meta)\b[^>]*>", "", out)
    out = re.sub(r"(?i)\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", out)
    return re.sub(r"(?i)(href|src)\s*=\s*([\"']?)\s*javascript:", r"\1=\2#", out)


def _slug(text):
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9]+", "-", str(text or "").lower())).strip("-")


def swap_handle(handle, pairs):
    out = str(handle or "")
    for old, new in pairs:
        o, n = _slug(old), _slug(new)
        if o and n and o != n:
            out = re.sub(r"(?<![a-z0-9])" + re.escape(o) + r"(?![a-z0-9])", n, out)
    return out


def plan_tags(base_tags, colour):
    """(tags for the copy, dropped, added). Earned labels and in-hand stock
    belong to the original watch, so they are not carried over."""
    keep, dropped = [], []
    new_colour = colour_tag(colour)
    for tag in base_tags or []:
        low = tag.lower()
        if low.startswith("badge-") or low in ("ready-to-ship", "new-launch"):
            dropped.append(tag)
        elif low.startswith("colour-") and new_colour and low != new_colour:
            dropped.append(tag)
        else:
            keep.append(tag)
    added = []
    if new_colour and new_colour not in [t.lower() for t in keep]:
        keep.append(new_colour)
        added.append(new_colour)
    return keep, dropped, added


# ------------------------------------------------------------------ Shopify
def _shopify():
    import shopify_api
    if not shopify_api.configured():
        raise ColourwayError("Shopify is not connected. Open Tools and connect it.", 503)
    return shopify_api


def _gql(query, variables=None):
    api = _shopify()
    try:
        return api.admin_graphql(query, variables or {})
    except api.ShopifyError as exc:
        raise ColourwayError(f"Shopify said: {exc}", 502)


def _admin_url(product_id):
    try:
        import shopify_api
        shop, _ = shopify_api.credentials()
    except Exception:
        shop = ""
    return f"https://{shop}/admin/products/{str(product_id).split('/')[-1]}" if shop else ""


def _sized(url, width):
    if not url:
        return ""
    return url + ("&" if "?" in url else "?") + f"width={int(width)}"


def catalogue(refresh=False):
    """Every active watch on the store, for the picker. Cached for ten minutes."""
    with _CATALOGUE_LOCK:
        if not refresh and _CATALOGUE["rows"] and time.time() - _CATALOGUE["at"] < CATALOGUE_TTL:
            return _CATALOGUE["rows"]
    q = """query($c: String) {
      products(first: 250, after: $c, sortKey: TITLE, query: "status:active -tag:mod-parts") {
        pageInfo { hasNextPage endCursor }
        nodes { id title handle productType
                featuredMedia { preview { image { url } } }
                priceRangeV2 { minVariantPrice { amount } } }
      }
    }"""
    rows, cursor = [], None
    for _ in range(8):
        page = _gql(q, {"c": cursor})["products"]
        for p in page["nodes"]:
            image = (((p.get("featuredMedia") or {}).get("preview") or {}).get("image") or {}).get("url")
            if not image:
                continue
            try:
                price = int(float(p["priceRangeV2"]["minVariantPrice"]["amount"]))
            except (KeyError, TypeError, ValueError):
                price = None
            rows.append({"id": p["id"], "title": p["title"], "handle": p["handle"],
                         "type": p.get("productType") or "", "price": price,
                         "thumb": _sized(image, 360)})
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    with _CATALOGUE_LOCK:
        _CATALOGUE.update(at=time.time(), rows=rows)
    return rows


PRODUCT_Q = """query($id: ID!) {
  product(id: $id) {
    id title handle status descriptionHtml tags productType vendor
    seo { title description }
    media(first: 30) { nodes { id status mediaContentType
                               ... on MediaImage { image { url width height } } } }
    variants(first: 100) { nodes {
        id title price inventoryQuantity inventoryPolicy
        selectedOptions { name value }
        inventoryItem { id tracked }
        media(first: 3) { nodes { id ... on MediaImage { image { url } } } } } }
    resourcePublicationsV2(first: 25) { nodes { isPublished publication { id name } } }
  }
}"""


def product(product_id):
    if not re.match(r"^gid://shopify/Product/\d+$", str(product_id or "")):
        raise ColourwayError("Pick a watch from the list.")
    data = _gql(PRODUCT_Q, {"id": product_id})["product"]
    if not data:
        raise ColourwayError("That watch is no longer on the store.", 404)
    return data


def _is_tlco(variant):
    return any(re.search(r"\bTL\.?\s?CO\b", o.get("value") or "", re.I)
               for o in variant.get("selectedOptions") or [])


def product_photos(p):
    """The base listing's photos by the job each one does."""
    images = [m for m in p["media"]["nodes"]
              if m.get("mediaContentType") == "IMAGE" and (m.get("image") or {}).get("url")]
    hero = images[0] if images else None
    used, tlco = set(), None
    for v in p["variants"]["nodes"]:
        for m in (v.get("media") or {}).get("nodes") or []:
            used.add(m["id"])
            if _is_tlco(v) and hero and m["id"] != hero["id"] and (m.get("image") or {}).get("url"):
                tlco = tlco or m
    gallery = [m for m in images[1:] if m["id"] not in used]
    return {"hero": hero, "tlco": tlco, "gallery": gallery}


# --------------------------------------------------------------------- jobs
def _clean_colour(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()[:40]


def _dial_choice(choice):
    """A {sheet_id, n, colour} from the page: the sheet's record of that dial
    and where its files are."""
    row = sheet_row(choice.get("sheet_id") or 0) if choice.get("sheet_id") else None
    dial = None
    if row:
        dial = next((d for d in json.loads(row["dials"] or "[]")
                     if str(d["n"]) == str(choice.get("n"))), None)
    if not dial:
        raise ColourwayError("Pick a dial first.")
    return row, dial


def _remember_colour(sheet_id, n, colour):
    """A colour name typed for a dial is kept on the sheet for next time."""
    conn = db()
    try:
        row = conn.execute("SELECT dials FROM colourway_sheets WHERE id=?", (int(sheet_id),)).fetchone()
        if not row:
            return
        dials = json.loads(row["dials"] or "[]")
        for d in dials:
            if str(d["n"]) == str(n) and colour and d.get("colour") != colour:
                d["colour"] = colour
                conn.execute("UPDATE colourway_sheets SET dials=? WHERE id=?",
                             (json.dumps(dials), int(sheet_id)))
                conn.commit()
    finally:
        conn.close()


def start_job(spec, actor):
    """One picture: a batch of one. Kept for the page's older single form."""
    look = spec.get("look") or {}
    batch = {"mode": spec.get("mode"), "note": spec.get("note"), "colour": spec.get("colour"),
             "bases": [spec.get("base") or {}], "copy_from": spec.get("copy_from")}
    if batch["mode"] == "look":
        batch["look"] = look
    else:
        batch["dials"] = [{"sheet_id": look.get("sheet_id"), "n": look.get("n"),
                           "colour": spec.get("colour")}]
    return start_batch(batch, actor)[0]


def start_batch(spec, actor):
    """Record one job per watch and dial, save each one's inputs, and queue
    them. Returns the new job ids, first made first. Every check runs before
    anything is written, so a bad request leaves nothing half-made."""
    mode = "look" if spec.get("mode") == "look" else "dial"
    note = re.sub(r"\s+", " ", str(spec.get("note") or "")).strip()[:300]
    bases = [b for b in (spec.get("bases") or []) if isinstance(b, dict)]
    if not bases or not all(b.get("product_id") or b.get("upload") for b in bases):
        raise ColourwayError("Pick a watch first.")
    if mode == "dial":
        looks = []
        for choice in [c for c in (spec.get("dials") or []) if isinstance(c, dict)]:
            row, dial = _dial_choice(choice)
            looks.append({"sheet": row, "dial": dial,
                          "colour": _clean_colour(choice.get("colour")) or dial.get("colour") or ""})
        if not looks:
            raise ColourwayError("Pick a dial first.")
    else:
        if not (spec.get("look") or {}).get("upload"):
            raise ColourwayError("Add a reference photo first.")
        looks = [{"upload": spec["look"]["upload"], "colour": _clean_colour(spec.get("colour"))}]
    total = len(bases) * len(looks)
    if total > MAX_BATCH:
        raise ColourwayError(f"That is {total} pictures. Make up to {MAX_BATCH} at a time.")
    copy_product = product(spec["copy_from"]) if spec.get("copy_from") else None

    # Each watch's photos once, into a staging folder; each job gets a copy.
    stage = os.path.join(ROOT, "staging", secrets.token_hex(6))
    os.makedirs(stage, exist_ok=True)
    try:
        staged = []
        for i, b in enumerate(bases):
            folder = os.path.join(stage, str(i))
            os.makedirs(folder, exist_ok=True)
            entry = {"folder": folder, "product": None, "tlco": False}
            if b.get("product_id"):
                p = product(b["product_id"])
                photos = product_photos(p)
                if not photos["hero"]:
                    raise ColourwayError(f"{p['title']} has no photo on the store.")
                _fetch(photos["hero"]["image"]["url"], os.path.join(folder, "base.jpg"))
                if photos["tlco"]:
                    try:
                        _fetch(photos["tlco"]["image"]["url"], os.path.join(folder, "base-tlco.jpg"))
                        entry["tlco"] = True
                    except ColourwayError:
                        pass
                entry["product"] = p
            else:
                _save_upload(b["upload"], os.path.join(folder, "base.jpg"))
            staged.append(entry)
        if mode == "look":
            _save_upload(looks[0]["upload"], os.path.join(stage, "look.jpg"))

        ids = []
        for entry in staged:
            base_product = entry["product"]
            source = copy_product or base_product
            for lk in looks:
                conn = db()
                try:
                    cur = conn.execute(
                        "INSERT INTO colourways (created_by, mode, colour, note, base_kind, "
                        "base_product_id, base_title, copy_product_id, copy_title, status, step, "
                        "has_tlco) VALUES (?,?,?,?,?,?,?,?,?,'queued','Waiting its turn',?)",
                        (actor, mode, lk["colour"], note, "product" if base_product else "upload",
                         (base_product or {}).get("id"),
                         (base_product or {}).get("title") or "Uploaded photo",
                         (source or {}).get("id"), (source or {}).get("title"),
                         1 if entry["tlco"] else 0))
                    conn.commit()
                    jid = cur.lastrowid
                finally:
                    conn.close()
                folder = job_dir(jid)
                os.makedirs(folder, exist_ok=True)
                for name in ("base.jpg", "base-tlco.jpg"):
                    src = os.path.join(entry["folder"], name)
                    if os.path.exists(src):
                        shutil.copyfile(src, os.path.join(folder, name))
                if mode == "dial":
                    sheet, dial = lk["sheet"], lk["dial"]
                    shutil.copyfile(os.path.join(sheet_dir(sheet["id"]), dial["file"]),
                                    os.path.join(folder, "look.jpg"))
                    shutil.copyfile(os.path.join(sheet_dir(sheet["id"]), "sheet.jpg"),
                                    os.path.join(folder, "sheet.jpg"))
                    with open(os.path.join(folder, "dial.json"), "w") as fh:
                        json.dump({"sheet_id": sheet["id"], **dial}, fh)
                else:
                    shutil.copyfile(os.path.join(stage, "look.jpg"), os.path.join(folder, "look.jpg"))
                ids.append(jid)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    if mode == "dial":
        for lk in looks:
            _remember_colour(lk["sheet"]["id"], lk["dial"]["n"], lk["colour"])
    _kick()
    return ids


# ------------------------------------------------------------------- queue
def _claim_next():
    """The oldest queued job, marked working in the same statement so two
    workers could never take the same one."""
    conn = db()
    try:
        row = conn.execute("SELECT id FROM colourways WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None
        cur = conn.execute("UPDATE colourways SET status='working', step='Starting' "
                           "WHERE id=? AND status='queued'", (row["id"],))
        conn.commit()
        return row["id"] if cur.rowcount == 1 else _claim_next()
    finally:
        conn.close()


def _has_queued():
    conn = db()
    try:
        return conn.execute("SELECT 1 FROM colourways WHERE status='queued' LIMIT 1").fetchone() is not None
    finally:
        conn.close()


def _kick():
    """Start the worker unless it is already running."""
    if JOB_SLOT.acquire(blocking=False):
        threading.Thread(target=_worker, daemon=True).start()


def _worker():
    try:
        while True:
            jid = _claim_next()
            if jid is None:
                break
            _run_job(jid)
    finally:
        JOB_SLOT.release()
        # a job queued between the last look and the release still gets made
        if _has_queued():
            _kick()


def _find_old_dial(job_id):
    """A dial-photo job made before the code swap kept only the dial's crop.
    That crop is a byte copy of the sheet's, so the sheet and dial are found
    again by comparing bytes, and the job can be made in code."""
    folder = job_dir(job_id)
    try:
        with open(os.path.join(folder, "look.jpg"), "rb") as fh:
            crop = fh.read()
    except OSError:
        return False
    conn = db()
    try:
        sheets = conn.execute("SELECT id, dials FROM colourway_sheets ORDER BY id DESC").fetchall()
    finally:
        conn.close()
    for sh in sheets:
        for d in json.loads(sh["dials"] or "[]"):
            try:
                with open(os.path.join(sheet_dir(sh["id"]), d["file"]), "rb") as fh:
                    if fh.read() != crop:
                        continue
            except OSError:
                continue
            shutil.copyfile(os.path.join(sheet_dir(sh["id"]), "sheet.jpg"),
                            os.path.join(folder, "sheet.jpg"))
            with open(os.path.join(folder, "dial.json"), "w") as fh:
                json.dump({"sheet_id": sh["id"], **d}, fh)
            return True
    return False


def retry_job(job_id, note, actor):
    """Make the picture again from the same inputs, optionally with a new note."""
    row = job_row(job_id)
    if not row:
        raise ColourwayError("That one is gone.", 404)
    if row["status"] == "published":
        raise ColourwayError("That one is already on the store.")
    if row.get("product_id"):
        raise ColourwayError("A copy of this one is already in Shopify. Open it there.")
    if row["status"] in ("working", "queued"):
        raise ColourwayError("It is still being made.", 409)
    if not os.path.exists(os.path.join(job_dir(job_id), "base.jpg")):
        raise ColourwayError("Its photos are gone. Start a new one.", 404)
    # Dial pictures are made in code only. One made before that, whose loose
    # dial cannot be found again, is refused here and left as it was, rather
    # than sent to an image engine.
    if row["mode"] == "dial" and not os.path.exists(os.path.join(job_dir(job_id), "dial.json")):
        if not _find_old_dial(job_id):
            raise ColourwayError("This one was made before dial pictures moved into code, and the dial "
                                 "photo it came from is no longer here. Pick the watch and the dial "
                                 "again above to make it in code.", 409)
    fields = {"status": "queued", "step": "Waiting its turn", "error": None, "tlco_error": None}
    if note is not None:
        fields["note"] = re.sub(r"\s+", " ", str(note)).strip()[:300]
    _update(job_id, **fields)
    _kick()
    return int(job_id)


def _code_picture(job, base_name, result_name, thumb_name, step):
    """The dial swap in code: deterministic, so there is nothing to retry. A
    photo it cannot do comes back as a plain reason, not a picture."""
    folder = job_dir(job["id"])
    _update(job["id"], step=step)
    with open(os.path.join(folder, "dial.json")) as fh:
        dial = json.load(fh)
    info = _img("swap", os.path.join(folder, base_name), os.path.join(folder, "sheet.jpg"),
                json.dumps({k: dial[k] for k in ("fx", "fy", "fr")}),
                os.path.join(folder, result_name), timeout=180, soft=True)
    if not info.get("ok"):
        raise ColourwayError(info.get("why") or info.get("error") or "The swap did not work on this photo.", 422)
    _img("thumb", os.path.join(folder, result_name), os.path.join(folder, thumb_name), 720, timeout=60)
    return info, "code"


def _one_picture(job, base_name, result_name, thumb_name, step):
    """Base photo in, finished photo out. Tries again when the engine's answer
    cannot be used: the watch moved, nothing changed, or the colour is wrong."""
    folder = job_dir(job["id"])
    base = os.path.join(folder, base_name)
    shown = os.path.join(folder, "shown-" + base_name)
    answer = os.path.join(folder, "answer-" + base_name.rsplit(".", 1)[0] + ".png")
    prep = _img("prep", base, job["mode"], shown)
    prompt = (dial_prompt if job["mode"] == "dial" else look_prompt)(
        job["colour"] or "", job["note"] or "")
    last_why, engine = "", ""
    for attempt in range(3):
        _update(job["id"], step=step if attempt == 0 else f"{step} (try {attempt + 1})")
        made = make_image(prompt, [shown, os.path.join(folder, "look.jpg")], answer)
        engine = made.get("model") or made.get("engine") or ""
        info = _img("finish", base, json.dumps(prep["frame"]), answer, job["mode"],
                    os.path.join(folder, result_name))
        if not info.get("ok"):
            last_why = info.get("why") or "unusable"
            continue
        if (job["mode"] == "dial" and job["colour"]
                and not colour_matches(job["colour"], info.get("colour"))
                and attempt < 2):
            last_why = "colour"
            continue
        _img("thumb", os.path.join(folder, result_name),
             os.path.join(folder, thumb_name), 720, timeout=60)
        info["head"] = bool(prep.get("head"))
        info["tries"] = attempt + 1
        return info, engine
    reasons = {
        "moved": "The engine kept moving the watch in the frame, so the new dial could "
                 "not be fitted into the original photo.",
        "same": "The engine kept returning the photo unchanged.",
        "everything": "The engine redrew the whole watch instead of only the dial.",
        "colour": "The dial kept coming out the wrong colour.",
    }
    raise ColourwayError(reasons.get(last_why, "The picture did not come out usable.")
                         + " Try again, or add a short note saying what to fix.", 502)


def _run_job(job_id):
    """Make one job's picture (and its TLCO logo twin). Never raises: a job
    that cannot be made ends as failed with the reason on it."""
    try:
        job = job_row(job_id)
        if not job:
            return
        code = job["mode"] == "dial" and os.path.exists(os.path.join(job_dir(job_id), "dial.json"))
        maker = _code_picture if code else _one_picture
        try:
            info, engine = maker(job, "base.jpg", "result.jpg", "thumb.jpg", "Making the picture")
        except ColourwayError as exc:
            _update(job_id, status="failed", step=None, error=str(exc))
            return
        fields = {"engine": engine, "info": json.dumps(info)}
        if not job["colour"] and info.get("colour"):
            fields["colour"] = info["colour"]
        _update(job_id, **fields)
        if job["has_tlco"]:
            try:
                maker(job, "base-tlco.jpg", "result-tlco.jpg", "thumb-tlco.jpg",
                      "Making the TLCO logo picture")
            except ColourwayError as exc:
                _update(job_id, tlco_error=str(exc))
        _update(job_id, status="made", step=None, error=None)
    except Exception as exc:                      # never leave a job spinning
        traceback.print_exc()
        _update(job_id, status="failed", step=None,
                error=f"Something went wrong while making the picture ({type(exc).__name__}).")


def discard(job_id):
    """Remove a picture that will not be used. A published one stays: it is
    the record of what went on the store."""
    row = job_row(job_id)
    if not row:
        return
    if row["status"] == "published" or row.get("product_id"):
        raise ColourwayError("That one is on the store, so it is kept.")
    if row["status"] == "working":
        raise ColourwayError("It is still being made.", 409)
    conn = db()
    try:
        # in one statement, so the worker cannot take it in between
        cur = conn.execute("DELETE FROM colourways WHERE id=? AND status IN ('queued','made','failed') "
                           "AND product_id IS NULL", (int(job_id),))
        conn.commit()
    finally:
        conn.close()
    if cur.rowcount != 1:
        raise ColourwayError("It is being made right now. Delete it when it is done.", 409)
    shutil.rmtree(job_dir(job_id), ignore_errors=True)


def recover_stuck():
    """A restart mid-job leaves a row saying 'working' for ever. A code swap
    goes back in the queue (it costs nothing to make again); an engine picture
    waits for Try again, so a restart never spends an engine call by itself.
    Then the worker starts for anything still queued."""
    conn = db()
    try:
        for row in conn.execute("SELECT id FROM colourways WHERE status='working'").fetchall():
            if os.path.exists(os.path.join(job_dir(row["id"]), "dial.json")):
                conn.execute("UPDATE colourways SET status='queued', step='Waiting its turn' "
                             "WHERE id=?", (row["id"],))
            else:
                conn.execute("UPDATE colourways SET status='failed', step=NULL, error='The server "
                             "restarted while this was being made. Press Try again.' WHERE id=?",
                             (row["id"],))
        conn.commit()
    finally:
        conn.close()
    _kick()


# ------------------------------------------------------------------ listing
def default_pairs(job, source):
    """The first guess at which words to change: the old dial colour to the new."""
    new = (job.get("colour") or "").strip()
    if not new:
        return []
    words = colour_words_in(source["title"])
    if not words:
        tag = next((t for t in source.get("tags") or [] if t.lower().startswith("colour-")), "")
        words = [tag[7:].replace("-", " ")] if tag else []
    if not words:
        words = colour_words_in(source.get("descriptionHtml"))[:1]
    old = words[0] if words else ""
    if not old or old.lower() == new.lower():
        return []
    return [[old.title(), new]]


def _clean_pairs(pairs):
    out = []
    for pair in pairs or []:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        old = re.sub(r"\s+", " ", str(pair[0] or "")).strip()[:40]
        new = re.sub(r"\s+", " ", str(pair[1] or "")).strip()[:40]
        if old and new and old.lower() != new.lower() and re.match(r"^[\w .&'/+-]+$", old + new):
            out.append([old, new])
    return out[:8]


def _handle_taken(handle, title):
    q = """query($q: String!) { products(first: 5, query: $q) { nodes { id title handle status } } }"""
    hits = _gql(q, {"q": f"handle:{handle}"})["products"]["nodes"]
    hit = next((p for p in hits if p["handle"] == handle), None)
    if hit:
        return hit
    safe = title.replace("\\", " ").replace('"', " ")
    hits = _gql(q, {"q": f'title:"{safe}"'})["products"]["nodes"]
    return next((p for p in hits if p["title"].strip().lower() == title.strip().lower()), None)


def plan(job_id, fields):
    """Everything publish() would do, worked out and returned, nothing written."""
    job = job_row(job_id)
    if not job:
        raise ColourwayError("That one is gone.", 404)
    if job["status"] not in ("made", "published"):
        raise ColourwayError("Make the picture first.")
    source_id = fields.get("copy_from") or job["copy_product_id"]
    if not source_id:
        raise ColourwayError("Pick the listing to copy the description from.")
    source = product(source_id)
    pairs = _clean_pairs(fields["pairs"]) if "pairs" in fields else default_pairs(job, source)
    colour = (job.get("colour") or "").strip()

    title = re.sub(r"\s+", " ", str(fields.get("title") or "")).strip()[:120]
    if not title:
        title = swap_words(source["title"], pairs)
        if title == source["title"] and colour:
            title = f"{source['title']} {colour.title()}"
    handle = swap_handle(source["handle"], pairs)
    if handle == source["handle"]:
        handle = _slug(title)
    description = swap_words(source.get("descriptionHtml") or "", pairs, is_html=True)
    seo = source.get("seo") or {}
    seo_title = swap_words(seo.get("title") or "", pairs)
    seo_description = swap_words(seo.get("description") or "", pairs)
    tags, dropped, added = plan_tags(source.get("tags") or [], colour)

    variants = source["variants"]["nodes"]
    prices = sorted({int(float(v["price"])) for v in variants if v.get("price")})
    photos = product_photos(source)
    folder = job_dir(job_id)
    has_tlco_photo = os.path.exists(os.path.join(folder, "result-tlco.jpg"))
    tlco_variants = [v for v in variants if _is_tlco(v)]

    problems, notes = [], []
    if title.strip().lower() == source["title"].strip().lower():
        problems.append("Give it a new name. It has the same name as the watch being copied.")
    taken = _handle_taken(handle, title) if not problems else None
    if taken and taken["id"] != job.get("product_id"):
        problems.append(f"There is already a listing called “{taken['title']}”. "
                        "Change the name.")
    if description == (source.get("descriptionHtml") or "") and pairs:
        notes.append("None of those words appear in the description, so it is copied as it is.")
    if not pairs:
        notes.append("No words are being changed. The description is copied as it is.")
    if tlco_variants and not has_tlco_photo:
        notes.append("No TLCO logo picture was made, so the TLCO Logo choice will show the main photo.")
    earned = [t for t in dropped if not t.lower().startswith("colour-")]
    if earned:
        notes.append("Not copied, because they belong to the original watch: "
                      + ", ".join(earned) + ".")
    if job["mode"] == "look":
        notes.append("Read the dial in the picture before publishing: it must carry our own name, "
                     "not the reference's.")
    rise = _price_rise_note(source["id"])
    if rise:
        notes.append(rise)
    published_on = [n["publication"]["name"] for n in source["resourcePublicationsV2"]["nodes"]
                    if n.get("isPublished")]
    return {
        "ok": not problems, "problems": problems, "notes": notes,
        "source": {"id": source["id"], "title": source["title"], "handle": source["handle"]},
        "title": title, "handle": handle, "url": f"{STORE_URL}/products/{handle}",
        "pairs": pairs, "colour": colour,
        "description_html": description,
        "description_changed": description != (source.get("descriptionHtml") or ""),
        "seo_title": seo_title, "seo_description": seo_description,
        "tags": tags, "tags_dropped": dropped, "tags_added": added,
        "look_label": LOOK_LABELS.get(colour_tag(colour) or "", ""),
        "variants": len(variants), "prices": prices,
        "options": _option_summary(variants),
        "preview_html": preview_html(swap_words(source.get("descriptionHtml") or "", pairs,
                                                is_html=True, mark=True)),
        "words": colour_words_in(source["title"] + " " + (source.get("descriptionHtml") or "")),
        "photos": 1 + (1 if has_tlco_photo and tlco_variants else 0) + len(photos["gallery"]),
        "gallery": len(photos["gallery"]),
        "sales_channels": published_on,
    }


# The one-off price rise on Saturday 5 December 2026 (tl-price-rise.timer)
# changes listed variants of 27 watches by id. A copy made before it starts at
# the old price and is not on that list, so the publish sheet says so. After
# the rise this finds nothing and says nothing.
PRICE_RISE_FILE = "/root/scratch/price-timer/price-list.json"
PRICE_RISE_AT = 1796495340          # 2026-12-05 23:59 IST


def _price_rise_note(source_id):
    if time.time() >= PRICE_RISE_AT:
        return None
    try:
        with open(PRICE_RISE_FILE) as fh:
            rows = [r for r in json.load(fh) if r.get("product_id") == source_id]
        old = sorted({int(float(r["old_price"])) for r in rows})
        new = sorted({int(float(r["new_price"])) for r in rows})
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not rows:
        return None
    rupees = lambda xs: " / ".join(f"₹{x:,}" for x in xs)
    return (f"The original's price goes up on Saturday 5 December at 23:59, from {rupees(old)} "
            f"to {rupees(new)}. This copy is not part of that change: it starts at "
            f"{rupees(old)} and stays there until you change it in Shopify.")


def _option_summary(variants):
    seen = {}
    for v in variants:
        for o in v.get("selectedOptions") or []:
            vals = seen.setdefault(o["name"], [])
            if o["value"] not in vals:
                vals.append(o["value"])
    return [f"{name}: {', '.join(vals)}" for name, vals in seen.items()
            if not (name == "Title" and vals == ["Default Title"])]


def _share(rel):
    """A public Drop link for one file, so Shopify can fetch it. Returns
    (token, url). The token file is ours to remove once Shopify has the photo."""
    os.makedirs(DROP_SHARES, exist_ok=True)
    token = secrets.token_urlsafe(16)
    with open(os.path.join(DROP_SHARES, token + ".json"), "w") as fh:
        json.dump({"rel": rel, "by": "colourways", "created": int(time.time()),
                   "is_dir": False, "mode": "full"}, fh)
    return token, f"{PUBLIC_BASE}/s/{token}/raw"


def _unshare(tokens):
    for token in tokens:
        try:
            os.unlink(os.path.join(DROP_SHARES, token + ".json"))
        except OSError:
            pass


def _file_in_drop(src, name):
    folder = os.path.join(DROP_ROOT, DROP_DIR)
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, name)
    stem, ext = os.path.splitext(name)
    n = 2
    while os.path.exists(dest):
        dest = os.path.join(folder, f"{stem} ({n}){ext}")
        n += 1
    shutil.copyfile(src, dest)
    return f"{DROP_DIR}/{os.path.basename(dest)}"


def _errors(payload, key="userErrors"):
    errs = (payload or {}).get(key) or []
    if errs:
        raise ColourwayError("Shopify said: " + "; ".join(e.get("message", "") for e in errs), 502)


def _wait_media(product_id, wanted, timeout=120):
    """Wait until Shopify has finished processing the new photos."""
    q = """query($id: ID!) { product(id: $id) { media(first: 30) { nodes { id status } } } }"""
    deadline = time.time() + timeout
    while True:
        nodes = _gql(q, {"id": product_id})["product"]["media"]["nodes"]
        state = {n["id"]: n["status"] for n in nodes}
        if any(state.get(i) == "FAILED" for i in wanted):
            raise ColourwayError("Shopify could not process the new photo.", 502)
        if all(state.get(i) == "READY" for i in wanted):
            return
        if time.time() > deadline:
            raise ColourwayError("Shopify is still processing the photo. The listing is saved "
                                 "as a hidden draft; open it in Shopify in a minute.", 504)
        time.sleep(2.5)


def publish(job_id, fields, actor, hub_event=None):
    """Create the listing. The copy is built as a hidden draft and only made
    live as the very last step, so a failure part-way never shows customers a
    half-finished listing; it leaves a draft and says where it stopped."""
    live = str(fields.get("status") or "").upper() == "ACTIVE"
    with PUBLISH_LOCK:
        job = job_row(job_id)
        if job and job.get("product_id"):
            raise ColourwayError("This one is already on the store.")
        p = plan(job_id, fields)
        if not p["ok"]:
            raise ColourwayError(p["problems"][0])
        source = product(p["source"]["id"])
        folder = job_dir(job_id)
        log = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "by": actor, "steps": []}
        new_id, tokens = None, []

        def done(step, **more):
            log["steps"].append({"step": step, **more})
            if new_id:
                _update(job_id, publish_log=json.dumps(log))

        try:
            # 1. Copy the listing, hidden.
            data = _gql("""mutation($id: ID!, $title: String!) {
              productDuplicate(productId: $id, newTitle: $title, newStatus: DRAFT,
                               includeImages: false) {
                newProduct { id handle } userErrors { field message } } }""",
                        {"id": source["id"], "title": p["title"]})["productDuplicate"]
            _errors(data)
            new_id = data["newProduct"]["id"]
            _update(job_id, product_id=new_id, product_status="DRAFT",
                    product_handle=data["newProduct"]["handle"])
            done("copied", product=new_id)

            # 2. Its own name, address, words and tags.
            data = _gql("""mutation($product: ProductUpdateInput!) {
              productUpdate(product: $product) {
                product { id handle } userErrors { field message } } }""",
                        {"product": {"id": new_id, "handle": p["handle"],
                                     "descriptionHtml": p["description_html"],
                                     "tags": p["tags"],
                                     "seo": {"title": p["seo_title"],
                                             "description": p["seo_description"]}}})["productUpdate"]
            _errors(data)
            handle = data["product"]["handle"]
            _update(job_id, product_handle=handle)
            done("details", handle=handle)

            # 3. Photos: the new one first, then the TLCO twin, then the gallery.
            photos = product_photos(source)
            media = []
            rel = _file_in_drop(os.path.join(folder, "result.jpg"), f"{handle}.jpg")
            token, url = _share(rel)
            tokens.append(token)
            media.append({"originalSource": url, "alt": p["title"], "mediaContentType": "IMAGE"})
            has_tlco = os.path.exists(os.path.join(folder, "result-tlco.jpg"))
            if has_tlco:
                rel = _file_in_drop(os.path.join(folder, "result-tlco.jpg"), f"{handle}-tlco.jpg")
                token, url = _share(rel)
                tokens.append(token)
                media.append({"originalSource": url, "alt": p["title"] + " with TLCO logo",
                              "mediaContentType": "IMAGE"})
            for extra in photos["gallery"]:
                media.append({"originalSource": extra["image"]["url"], "alt": p["title"],
                              "mediaContentType": "IMAGE"})
            data = _gql("""mutation($id: ID!, $media: [CreateMediaInput!]!) {
              productCreateMedia(productId: $id, media: $media) {
                media { id } mediaUserErrors { field message } } }""",
                        {"id": new_id, "media": media})["productCreateMedia"]
            _errors(data, "mediaUserErrors")
            ids = [m["id"] for m in data["media"]]
            _wait_media(new_id, ids)
            hero_id = ids[0]
            tlco_id = ids[1] if has_tlco else None
            done("photos", count=len(ids))

            # 4. Each choice shows the right photo; stock matches the original.
            fresh = product(new_id)
            links = [{"variantId": v["id"],
                      "mediaIds": [tlco_id if (tlco_id and _is_tlco(v)) else hero_id]}
                     for v in fresh["variants"]["nodes"]]
            data = _gql("""mutation($id: ID!, $links: [ProductVariantAppendMediaInput!]!) {
              productVariantAppendMedia(productId: $id, variantMedia: $links) {
                userErrors { field message } } }""",
                        {"id": new_id, "links": links})["productVariantAppendMedia"]
            _errors(data)
            done("variant photos", count=len(links))

            stocked = _match_stock(source, fresh)
            done("stock", set=stocked)

            # 5. Only now, if asked, make it live on the same channels.
            if live:
                data = _gql("""mutation($product: ProductUpdateInput!) {
                  productUpdate(product: $product) {
                    product { id status } userErrors { field message } } }""",
                            {"product": {"id": new_id, "status": "ACTIVE"}})["productUpdate"]
                _errors(data)
                have = {n["publication"]["id"] for n in fresh["resourcePublicationsV2"]["nodes"]
                        if n.get("isPublished")}
                want = [n["publication"]["id"] for n in source["resourcePublicationsV2"]["nodes"]
                        if n.get("isPublished") and n["publication"]["id"] not in have]
                if want:
                    data = _gql("""mutation($id: ID!, $input: [PublicationInput!]!) {
                      publishablePublish(id: $id, input: $input) {
                        userErrors { field message } } }""",
                                {"id": new_id,
                                 "input": [{"publicationId": i} for i in want]})["publishablePublish"]
                    _errors(data)
                done("live", channels=len(want))
            status = "ACTIVE" if live else "DRAFT"
            _update(job_id, status="published", product_status=status,
                    published_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                    publish_log=json.dumps(log))
        except Exception as exc:
            known = isinstance(exc, ColourwayError)
            why = str(exc) if known else f"Something went wrong ({type(exc).__name__}: {exc})."
            if not known:
                traceback.print_exc()
            if new_id:
                log["error"] = why
                _update(job_id, publish_log=json.dumps(log))
                raise ColourwayError(
                    f"{why} The copy was saved as a hidden draft and is not on the site. "
                    "Open it in Shopify to finish or delete it.", 502)
            if known:
                raise
            raise ColourwayError(why, 500)
        finally:
            _unshare(tokens)
        with _CATALOGUE_LOCK:
            _CATALOGUE["at"] = 0.0
        if hub_event:
            try:
                hub_event("product_create",
                          f"{p['title']} ({status.lower()}, from Colourways)", actor,
                          app="shopify")
            except Exception:
                pass
        return job_public(job_row(job_id))


def _match_stock(source, fresh):
    """A copied listing can start at zero stock, which reads as sold out.
    Bring each choice up to what the same choice has on the original."""
    def key(v):
        return tuple(sorted((o["name"], o["value"]) for o in v.get("selectedOptions") or []))

    have = {key(v): v for v in source["variants"]["nodes"]}
    need = []
    for v in fresh["variants"]["nodes"]:
        src = have.get(key(v))
        item = v.get("inventoryItem") or {}
        if not src or not item.get("tracked"):
            continue
        want, now = int(src.get("inventoryQuantity") or 0), int(v.get("inventoryQuantity") or 0)
        if want > now:
            need.append((item["id"], want, now))
    if not need:
        return 0
    locations = _gql("{ locations(first: 5) { nodes { id isActive } } }")["locations"]["nodes"]
    location = next((l["id"] for l in locations if l.get("isActive")), None)
    if not location:
        raise ColourwayError("Could not find the stock location to set stock.", 502)
    data = _gql("""mutation($input: InventorySetQuantitiesInput!, $key: String!) {
      inventorySetQuantities(input: $input) @idempotent(key: $key) {
        userErrors { field message } } }""",
                {"key": secrets.token_hex(16),
                 "input": {"name": "available", "reason": "correction",
                           "quantities": [{"inventoryItemId": item, "locationId": location,
                                           "quantity": want, "changeFromQuantity": now}
                                          for item, want, now in need]}})["inventorySetQuantities"]
    _errors(data)
    return len(need)
