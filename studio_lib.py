#!/usr/bin/env python3
"""Labs Studio — component library, build specs and render records.

Stdlib only. The agent-chat service runs on system python (no Pillow, no
numpy), so every pixel operation shells out to `studio_compose.py` under
venv-imaging, the same split board_lib uses for thumbnails.

A build is a spec: a family plus one part id per slot, optionally a dial mark.
A render is a spec plus an output size and background. Because the spec is the
record, any kept render can be rebuilt byte-identically later, which is what
stops an unreproducible image ending up in the catalogue.
"""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time

DB = "/root/ops-dashboard/data/hermes.db"
IMAGING_PY = "/root/ops-dashboard/venv-imaging/bin/python"
COMPOSER = "/root/ops-dashboard/studio_compose.py"
LAYERS_DIR = "/var/www/ops/cfg-assets/layers"
THUMBS_DIR = "/var/www/ops/cfg-assets/thumbs"
RENDER_ROOT = "/root/ops-dashboard/data/studio-renders"
CONFIGURATOR_HTML = "/var/www/ops/configurator-v2.html"

COMPOSE_TIMEOUT = 120

# Output presets. Renders are square because every source layer is square and
# the stage is 1:1; a 4:5 or 16:9 crop is a frame placed around that square,
# which belongs to the presentation layer rather than the compositor.
PRESETS = {
    "product":   {"size": 1200, "bg": "white",        "shadow": True},
    "social":    {"size": 1080, "bg": "warm",         "shadow": True},
    "cutout":    {"size": 1200, "bg": "transparent",  "shadow": False},
    "prototype": {"size": 1600, "bg": "white",        "shadow": True},
    "preview":   {"size": 600,  "bg": "configurator", "shadow": True},
}

SLOT_ORDER = ["strap", "case", "dial", "hands", "secondhand"]
ID_RE = re.compile(r"^[a-z]{1,3}[0-9]{1,3}$")


# --- schema ----------------------------------------------------------------

def db():
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn=None):
    """Create the Studio tables. Idempotent, safe to call on every import."""
    own = conn is None
    conn = conn or db()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS studio_families ("
        "  key TEXT PRIMARY KEY,"
        "  label TEXT NOT NULL,"
        "  base_price INTEGER NOT NULL DEFAULT 0,"
        "  slots TEXT NOT NULL,"          # JSON list, back-to-front render order
        "  steps TEXT,"                   # JSON list, the order a person builds in
        "  defaults TEXT NOT NULL,"       # JSON {slot: part_id}
        "  archived INTEGER NOT NULL DEFAULT 0,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')))")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS studio_parts ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  family TEXT NOT NULL,"
        "  slot TEXT NOT NULL,"
        "  part_id TEXT NOT NULL,"
        "  name TEXT NOT NULL,"
        "  price INTEGER NOT NULL DEFAULT 0,"
        "  layer_path TEXT NOT NULL,"
        "  thumb_path TEXT,"
        "  source TEXT,"                  # where the layer came from
        "  status TEXT NOT NULL DEFAULT 'live',"   # live | review | archived
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')),"
        "  UNIQUE(family, slot, part_id))")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_studio_parts_family "
        "ON studio_parts(family, slot, status)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS studio_renders ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  spec TEXT NOT NULL,"           # JSON build spec, the reproducible record
        "  spec_hash TEXT NOT NULL,"
        "  family TEXT NOT NULL,"
        "  preset TEXT,"
        "  size INTEGER NOT NULL,"
        "  background TEXT NOT NULL,"
        "  title TEXT,"
        "  price_total INTEGER,"
        "  logo_name TEXT,"
        "  file_path TEXT NOT NULL,"
        "  is_render INTEGER NOT NULL DEFAULT 1,"  # never a photograph
        "  kept INTEGER NOT NULL DEFAULT 1,"
        "  created_by TEXT,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')),"
        "  shopify_product_id TEXT,"
        "  notes TEXT)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_studio_renders_created "
        "ON studio_renders(created_at DESC)")
    conn.commit()
    if own:
        conn.close()


# --- library ---------------------------------------------------------------

def _configurator_data():
    """Read the deployed configurator's own DATA block.

    The deployed page is the source of truth for part names and price deltas,
    so importing from it means those are never retyped and never drift.
    """
    with open(CONFIGURATOR_HTML) as fh:
        html = fh.read()
    m = re.search(r"var DATA = (\{.*?\});\n", html, re.S)
    if not m:
        raise RuntimeError("could not find DATA block in " + CONFIGURATOR_HTML)
    return json.loads(m.group(1))


def import_configurator_library(conn=None, verbose=False):
    """Seed families and parts from the live configurator. Idempotent."""
    own = conn is None
    conn = conn or db()
    init_db(conn)
    data = _configurator_data()
    family = data.get("family") or "SEIJUST"

    # Render order and build order are different things: layers stack
    # back-to-front (strap first, so the case sits on top of it), but a person
    # picks the case and dial first and the seconds hand last.
    steps = [s["key"] for s in (data.get("steps") or []) if s.get("key")]
    conn.execute(
        "INSERT INTO studio_families (key, label, base_price, slots, steps, defaults) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
        "  label=excluded.label, base_price=excluded.base_price,"
        "  slots=excluded.slots, steps=excluded.steps, defaults=excluded.defaults",
        (family, family, int(data.get("base") or 0),
         json.dumps(data.get("layerOrder") or SLOT_ORDER),
         json.dumps(steps or data.get("layerOrder") or SLOT_ORDER),
         json.dumps(data.get("defaults") or {})))

    added = skipped = 0
    for slot, opts in (data.get("options") or {}).items():
        for opt in opts:
            part_id = opt["id"]
            layer = os.path.join(LAYERS_DIR, f"{slot}-{part_id}.webp")
            if not os.path.exists(layer):
                skipped += 1
                if verbose:
                    print(f"  skip {slot}-{part_id}: no layer on disk")
                continue
            thumb = os.path.join(THUMBS_DIR, f"{slot}-{part_id}.webp")
            conn.execute(
                "INSERT INTO studio_parts "
                "(family, slot, part_id, name, price, layer_path, thumb_path, source) "
                "VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(family, slot, part_id) DO UPDATE SET "
                "  name=excluded.name, price=excluded.price,"
                "  layer_path=excluded.layer_path, thumb_path=excluded.thumb_path",
                (family, slot, part_id, opt.get("name") or part_id,
                 int(opt.get("price") or 0), layer,
                 thumb if os.path.exists(thumb) else None,
                 "configurator-v2"))
            added += 1
    conn.commit()
    if own:
        conn.close()
    return {"family": family, "parts": added, "skipped": skipped}


def families(conn=None):
    own = conn is None
    conn = conn or db()
    rows = conn.execute(
        "SELECT key, label, base_price, slots, steps, defaults FROM studio_families "
        "WHERE archived=0 ORDER BY key").fetchall()
    out = []
    for r in rows:
        slots = json.loads(r["slots"])
        out.append({"key": r["key"], "label": r["label"],
                    "base_price": r["base_price"], "slots": slots,
                    "steps": json.loads(r["steps"]) if r["steps"] else slots,
                    "defaults": json.loads(r["defaults"])})
    if own:
        conn.close()
    return out


def parts(family, conn=None, include_review=False):
    """Return {slot: [part, ...]} for a family, in the family's slot order."""
    own = conn is None
    conn = conn or db()
    statuses = ("live", "review") if include_review else ("live",)
    rows = conn.execute(
        "SELECT slot, part_id, name, price, thumb_path, status FROM studio_parts "
        "WHERE family=? AND status IN (%s) ORDER BY slot, part_id"
        % ",".join("?" * len(statuses)),
        (family, *statuses)).fetchall()
    grouped = {}
    for r in rows:
        grouped.setdefault(r["slot"], []).append(
            {"id": r["part_id"], "name": r["name"], "price": r["price"],
             "thumb": r["thumb_path"], "status": r["status"]})
    for slot in grouped:
        grouped[slot].sort(key=lambda p: _natural(p["id"]))
    if own:
        conn.close()
    return grouped


def _natural(part_id):
    m = re.match(r"^([a-z]+)([0-9]+)$", part_id or "")
    return (m.group(1), int(m.group(2))) if m else (part_id or "", 0)


# --- specs -----------------------------------------------------------------

def normalise_spec(spec, conn=None):
    """Validate a build spec against the library. Raises ValueError on junk."""
    if not isinstance(spec, dict):
        raise ValueError("spec must be an object")
    family = str(spec.get("family") or "").strip()
    own = conn is None
    conn = conn or db()
    try:
        fam = conn.execute(
            "SELECT key, slots, base_price FROM studio_families "
            "WHERE key=? AND archived=0", (family,)).fetchone()
        if not fam:
            raise ValueError(f"unknown family {family!r}")
        slots = json.loads(fam["slots"])

        clean = {"family": fam["key"]}
        total = int(fam["base_price"])
        for slot in slots:
            part_id = spec.get(slot)
            if part_id in (None, "", "none"):
                continue
            part_id = str(part_id)
            if not ID_RE.match(part_id):
                raise ValueError(f"bad part id for {slot}: {part_id!r}")
            row = conn.execute(
                "SELECT name, price FROM studio_parts "
                "WHERE family=? AND slot=? AND part_id=? AND status!='archived'",
                (fam["key"], slot, part_id)).fetchone()
            if not row:
                raise ValueError(f"{slot} {part_id!r} is not in the {fam['key']} library")
            clean[slot] = part_id
            total += int(row["price"] or 0)
        return clean, total
    finally:
        if own:
            conn.close()


def spec_hash(spec, size, background, logo_name=None):
    """Stable identity for a rendered build."""
    payload = json.dumps(
        {"spec": spec, "size": size, "bg": background, "logo": logo_name or ""},
        sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def build_title(spec, conn=None):
    """A readable name, eg 'SEIJUST / Wimbledon Roman, Two-Tone Gold Fluted'."""
    own = conn is None
    conn = conn or db()
    try:
        bits = []
        for slot in ("dial", "case"):
            part_id = spec.get(slot)
            if not part_id:
                continue
            row = conn.execute(
                "SELECT name FROM studio_parts WHERE family=? AND slot=? AND part_id=?",
                (spec["family"], slot, part_id)).fetchone()
            if row:
                bits.append(row["name"])
        return f"{spec['family']} / " + ", ".join(bits) if bits else spec["family"]
    finally:
        if own:
            conn.close()


# --- rendering -------------------------------------------------------------

def compose(spec, out_path, size=1200, background="white", logo_path=None,
            shadow=True):
    """Run the compositor. Returns its report dict. Raises on failure."""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    cmd = [IMAGING_PY, COMPOSER,
           "--spec", json.dumps(spec, separators=(",", ":")),
           "--size", str(int(size)),
           "--bg", background,
           "--out", out_path]
    if logo_path:
        cmd += ["--logo", logo_path]
    if not shadow:
        cmd.append("--no-shadow")
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=COMPOSE_TIMEOUT)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "compositor failed").strip()[-400:])
    try:
        return json.loads(proc.stdout.strip())
    except json.JSONDecodeError:
        raise RuntimeError("compositor returned unreadable output")


def render(spec, preset="product", logo_path=None, logo_name=None,
           created_by=None, notes=None, conn=None):
    """Validate, composite and record a build. Returns the render row id + path."""
    own = conn is None
    conn = conn or db()
    try:
        init_db(conn)
        clean, total = normalise_spec(spec, conn)
        opts = dict(PRESETS.get(preset) or PRESETS["product"])
        digest = spec_hash(clean, opts["size"], opts["bg"], logo_name)

        stamp = time.strftime("%Y%m%d-%H%M%S")
        # "render" stays in the filename so one cannot later be mistaken for a photo.
        name = f"{clean['family'].lower()}-{digest}-render.png"
        out_dir = os.path.join(RENDER_ROOT, stamp[:8])
        out_path = os.path.join(out_dir, name)

        report = compose(clean, out_path, size=opts["size"],
                         background=opts["bg"], logo_path=logo_path,
                         shadow=opts["shadow"])

        cur = conn.execute(
            "INSERT INTO studio_renders "
            "(spec, spec_hash, family, preset, size, background, title, "
            " price_total, logo_name, file_path, created_by, notes) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (json.dumps(clean, sort_keys=True), digest, clean["family"], preset,
             opts["size"], opts["bg"], build_title(clean, conn), total,
             logo_name, out_path, created_by, notes))
        conn.commit()
        return {"id": cur.lastrowid, "path": out_path, "spec": clean,
                "price_total": total, "preset": preset, "report": report}
    finally:
        if own:
            conn.close()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--import":
        print(json.dumps(import_configurator_library(verbose=True), indent=1))
    else:
        init_db()
        print(json.dumps({"families": families()}, indent=1))


# --- render records --------------------------------------------------------

def render_row(render_id, conn=None):
    own = conn is None
    conn = conn or db()
    try:
        row = conn.execute(
            "SELECT * FROM studio_renders WHERE id=?", (int(render_id),)).fetchone()
        return dict(row) if row else None
    except (TypeError, ValueError):
        return None
    finally:
        if own:
            conn.close()


def mark_unkept(render_id, conn=None):
    """Flag a render as an export rather than a kept one.

    Exports are still recorded, so a PNG on someone's desktop can always be
    traced back to the build that made it, but the Studio page lists only
    kept renders so the shortlist stays a shortlist.
    """
    own = conn is None
    conn = conn or db()
    try:
        conn.execute("UPDATE studio_renders SET kept=0 WHERE id=?", (int(render_id),))
        conn.commit()
    finally:
        if own:
            conn.close()


def thumb_for(row, max_px=360):
    """Return a cached thumbnail path for a kept render, building it on demand."""
    path = row.get("file_path") if isinstance(row, dict) else row["file_path"]
    if not path or not os.path.exists(path):
        return None
    thumb = os.path.splitext(path)[0] + f".thumb{max_px}.png"
    if os.path.exists(thumb) and os.path.getmtime(thumb) >= os.path.getmtime(path):
        return thumb
    proc = subprocess.run(
        [IMAGING_PY, "-c",
         "import sys;from PIL import Image;"
         "im=Image.open(sys.argv[1]);im.thumbnail((int(sys.argv[3]),int(sys.argv[3])));"
         "im.save(sys.argv[2]+'.part','PNG');"
         "import os;os.replace(sys.argv[2]+'.part',sys.argv[2])",
         path, thumb, str(max_px)],
        capture_output=True, text=True, timeout=60)
    return thumb if proc.returncode == 0 and os.path.exists(thumb) else None


# --- projects --------------------------------------------------------------
#
# A project is a saved piece of work: a brief, the builds explored under it,
# and the renders they produced. It exists so a question like "what did we try
# for the green diver line" has an answer three weeks later, which a folder of
# loose PNGs never does.

def init_projects(conn=None):
    own = conn is None
    conn = conn or db()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS studio_projects ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  name TEXT NOT NULL,"
        "  brief TEXT,"
        "  family TEXT,"
        "  status TEXT NOT NULL DEFAULT 'open',"   # open | done | archived
        "  created_by TEXT,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')),"
        "  updated_at TEXT NOT NULL DEFAULT (datetime('now')))")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS studio_batches ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  project_id INTEGER NOT NULL,"
        "  label TEXT,"
        "  matrix TEXT NOT NULL,"       # JSON {base spec, varying slot, part ids}
        "  preset TEXT NOT NULL DEFAULT 'product',"
        "  status TEXT NOT NULL DEFAULT 'queued',"  # queued|running|done|failed
        "  done_count INTEGER NOT NULL DEFAULT 0,"
        "  total_count INTEGER NOT NULL DEFAULT 0,"
        "  error TEXT,"
        "  created_by TEXT,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')))")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_studio_batches_status "
        "ON studio_batches(status, id)")
    # Renders join a project and, when they came from one, a batch.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(studio_renders)")}
    for col in ("project_id", "batch_id"):
        if col not in cols:
            conn.execute(f"ALTER TABLE studio_renders ADD COLUMN {col} INTEGER")
    conn.commit()
    if own:
        conn.close()


def create_project(name, brief=None, family=None, created_by=None, conn=None):
    own = conn is None
    conn = conn or db()
    try:
        init_projects(conn)
        name = (name or "").strip()[:120]
        if not name:
            raise ValueError("a project needs a name")
        cur = conn.execute(
            "INSERT INTO studio_projects (name, brief, family, created_by) "
            "VALUES (?,?,?,?)",
            (name, (brief or "").strip()[:4000] or None, family, created_by))
        conn.commit()
        return cur.lastrowid
    finally:
        if own:
            conn.close()


def projects(conn=None, include_archived=False):
    own = conn is None
    conn = conn or db()
    try:
        init_projects(conn)
        where = "" if include_archived else "WHERE p.status != 'archived'"
        rows = conn.execute(
            "SELECT p.*, "
            "  (SELECT COUNT(*) FROM studio_renders r WHERE r.project_id=p.id) AS renders, "
            "  (SELECT COUNT(*) FROM studio_batches b WHERE b.project_id=p.id) AS batches "
            f"FROM studio_projects p {where} ORDER BY p.updated_at DESC, p.id DESC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        if own:
            conn.close()


def touch_project(project_id, conn=None):
    own = conn is None
    conn = conn or db()
    try:
        conn.execute("UPDATE studio_projects SET updated_at=datetime('now') WHERE id=?",
                     (int(project_id),))
        conn.commit()
    finally:
        if own:
            conn.close()


# --- batches ---------------------------------------------------------------

MAX_BATCH = 60


def expand_matrix(matrix, conn=None):
    """Turn {base, vary: {slot: [ids]}} into the list of specs it means.

    One case with twelve dials is the shape this exists for. Several varying
    slots multiply out, which is why MAX_BATCH caps the result: a careless
    three-slot request is thousands of renders.
    """
    if not isinstance(matrix, dict):
        raise ValueError("matrix must be an object")
    base = dict(matrix.get("base") or {})
    vary = matrix.get("vary") or {}
    if not isinstance(vary, dict) or not vary:
        raise ValueError("pick at least one part to vary")

    own = conn is None
    conn = conn or db()
    try:
        specs = [base]
        for slot, ids in vary.items():
            if not isinstance(ids, (list, tuple)) or not ids:
                raise ValueError(f"no parts listed for {slot}")
            grown = []
            for spec in specs:
                for part_id in ids:
                    nxt = dict(spec)
                    nxt[slot] = part_id
                    grown.append(nxt)
            specs = grown
            if len(specs) > MAX_BATCH:
                raise ValueError(
                    f"that is {len(specs)} renders; the limit is {MAX_BATCH} in one batch")
        # Validate every one before running any, so a typo in the last dial
        # does not surface after twenty renders have already been written.
        out = []
        for spec in specs:
            clean, total = normalise_spec(spec, conn)
            out.append((clean, total))
        return out
    finally:
        if own:
            conn.close()


def create_batch(project_id, matrix, preset="product", label=None,
                 created_by=None, conn=None):
    own = conn is None
    conn = conn or db()
    try:
        init_projects(conn)
        specs = expand_matrix(matrix, conn)
        cur = conn.execute(
            "INSERT INTO studio_batches "
            "(project_id, label, matrix, preset, total_count, created_by) "
            "VALUES (?,?,?,?,?,?)",
            (int(project_id), (label or "").strip()[:120] or None,
             json.dumps(matrix, sort_keys=True), preset, len(specs), created_by))
        conn.commit()
        return cur.lastrowid, len(specs)
    finally:
        if own:
            conn.close()


def run_batch(batch_id, logo_path=None, logo_name=None, conn=None):
    """Render every spec in a batch. Returns a summary dict."""
    own = conn is None
    conn = conn or db()
    try:
        init_projects(conn)
        row = conn.execute("SELECT * FROM studio_batches WHERE id=?",
                           (int(batch_id),)).fetchone()
        if not row:
            raise ValueError("no such batch")
        conn.execute("UPDATE studio_batches SET status='running', done_count=0, "
                     "error=NULL WHERE id=?", (int(batch_id),))
        conn.commit()

        matrix = json.loads(row["matrix"])
        specs = expand_matrix(matrix, conn)
        made, failed = [], []
        for spec, _total in specs:
            try:
                res = render(spec, preset=row["preset"], logo_path=logo_path,
                             logo_name=logo_name, created_by=row["created_by"],
                             conn=conn)
                conn.execute(
                    "UPDATE studio_renders SET project_id=?, batch_id=? WHERE id=?",
                    (row["project_id"], int(batch_id), res["id"]))
                made.append(res["id"])
            except Exception as exc:
                failed.append({"spec": spec, "error": str(exc)[:200]})
            conn.execute("UPDATE studio_batches SET done_count=? WHERE id=?",
                         (len(made), int(batch_id)))
            conn.commit()

        status = "done" if not failed else ("failed" if not made else "done")
        conn.execute(
            "UPDATE studio_batches SET status=?, done_count=?, error=? WHERE id=?",
            (status, len(made),
             json.dumps(failed)[:2000] if failed else None, int(batch_id)))
        conn.commit()
        touch_project(row["project_id"], conn)
        return {"batch_id": int(batch_id), "rendered": made,
                "failed": failed, "status": status}
    finally:
        if own:
            conn.close()


# --- generations -----------------------------------------------------------
#
# The image-generation side, kept apart from the compositor. A generation
# records the instruction a person typed, the prompt that was actually sent,
# what went in, which backend answered and what came back. That record is the
# project's memory: "like the last one but warmer" only means something if the
# last one is still written down.

def init_generations(conn=None):
    own = conn is None
    conn = conn or db()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS studio_generations ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  project_id INTEGER,"
        "  parent_id INTEGER,"            # the generation this one iterates on
        "  asked TEXT NOT NULL,"          # what the person typed
        "  prompt TEXT NOT NULL,"         # what was actually sent
        "  inputs TEXT,"                  # JSON list of input descriptions
        "  engine TEXT, model TEXT,"
        "  seconds REAL,"
        "  file_path TEXT,"
        "  status TEXT NOT NULL DEFAULT 'done',"   # done | failed
        "  error TEXT,"
        "  verdict TEXT,"                 # kept | rejected | NULL
        "  verdict_note TEXT,"
        "  created_by TEXT,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')))")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_studio_gen_project "
        "ON studio_generations(project_id, id DESC)")
    # Reusable context that outlives one prompt: house style, a saved reference,
    # a rule learnt the hard way. Scoped to a project, or global when NULL.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS studio_context ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  project_id INTEGER,"
        "  kind TEXT NOT NULL,"           # style | rule | reference | note
        "  label TEXT,"
        "  body TEXT,"
        "  file_path TEXT,"
        "  active INTEGER NOT NULL DEFAULT 1,"
        "  created_by TEXT,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')))")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_studio_context_project "
        "ON studio_context(project_id, active)")
    conn.commit()
    if own:
        conn.close()


def project_context(project_id, conn=None, limit_history=8):
    """Everything a model should know before writing the next prompt.

    Deliberately compact. A project with sixty generations should not send
    sixty prompts back to the model, it should send the standing rules and
    what happened recently.
    """
    own = conn is None
    conn = conn or db()
    try:
        init_generations(conn)
        out = {"brief": None, "family": None, "rules": [], "styles": [],
               "recent": [], "kept": []}
        if project_id:
            row = conn.execute(
                "SELECT name, brief, family FROM studio_projects WHERE id=?",
                (int(project_id),)).fetchone()
            if row:
                out["name"] = row["name"]
                out["brief"] = row["brief"]
                out["family"] = row["family"]
            for c in conn.execute(
                    "SELECT kind, label, body FROM studio_context "
                    "WHERE (project_id=? OR project_id IS NULL) AND active=1 "
                    "ORDER BY project_id IS NULL, id", (int(project_id),)):
                bucket = "rules" if c["kind"] == "rule" else "styles"
                if c["kind"] in ("rule", "style"):
                    out[bucket].append(
                        f"{c['label']}: {c['body']}" if c["label"] else c["body"])
            for g in conn.execute(
                    "SELECT asked, verdict, verdict_note FROM studio_generations "
                    "WHERE project_id=? AND status='done' ORDER BY id DESC LIMIT ?",
                    (int(project_id), int(limit_history))):
                entry = {"asked": g["asked"], "verdict": g["verdict"]}
                if g["verdict_note"]:
                    entry["note"] = g["verdict_note"]
                out["recent"].append(entry)
            out["recent"].reverse()
            out["kept"] = [r["asked"] for r in conn.execute(
                "SELECT asked FROM studio_generations WHERE project_id=? "
                "AND verdict='kept' ORDER BY id DESC LIMIT 5", (int(project_id),))]
        return out
    finally:
        if own:
            conn.close()


def record_generation(project_id, asked, prompt, inputs=None, parent_id=None,
                      result=None, error=None, created_by=None, conn=None):
    own = conn is None
    conn = conn or db()
    try:
        init_generations(conn)
        result = result or {}
        cur = conn.execute(
            "INSERT INTO studio_generations "
            "(project_id, parent_id, asked, prompt, inputs, engine, model, "
            " seconds, file_path, status, error, created_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (project_id, parent_id, asked, prompt,
             json.dumps(inputs or []), result.get("engine"), result.get("model"),
             result.get("seconds"), result.get("path"),
             "failed" if error else "done", error, created_by))
        conn.commit()
        if project_id:
            touch_project(project_id, conn)
        return cur.lastrowid
    finally:
        if own:
            conn.close()


def set_verdict(generation_id, verdict, note=None, conn=None):
    if verdict not in ("kept", "rejected", None):
        raise ValueError("a verdict is kept or rejected")
    own = conn is None
    conn = conn or db()
    try:
        conn.execute(
            "UPDATE studio_generations SET verdict=?, verdict_note=? WHERE id=?",
            (verdict, (note or "").strip()[:400] or None, int(generation_id)))
        conn.commit()
    finally:
        if own:
            conn.close()


def generation_row(generation_id, conn=None):
    own = conn is None
    conn = conn or db()
    try:
        row = conn.execute("SELECT * FROM studio_generations WHERE id=?",
                           (int(generation_id),)).fetchone()
        return dict(row) if row else None
    except (TypeError, ValueError):
        return None
    finally:
        if own:
            conn.close()


# --- prompt composition ----------------------------------------------------

HERMES_BIN = "/usr/local/bin/hermes"
PROMPT_TOOLSET = "clarify"
PROMPT_TIMEOUT = 120

# House rules every render inherits. These are the things that were true
# before anyone typed anything, and they are what stops each prompt having to
# re-explain the brand.
HOUSE_RULES = [
    "Timelabs builds Seiko-movement watch mods by hand in India. Renders are "
    "for prototyping and marketing, never presented as photographs of a "
    "finished product.",
    "Studio product shots sit on a pure white seamless background with one "
    "soft contact shadow under the case, the watch centred and filling about "
    "a third of the frame, shot straight on at eye level.",
    "Keep the case, bezel, bracelet and dial exactly as supplied in the input "
    "images. Change only what the instruction asks for.",
    "No text, no watermarks, no logos other than one supplied as an input.",
]


def compose_prompt(asked, context=None, inputs=None, model=None):
    """Turn a plain instruction plus project context into an image prompt.

    Runs on whatever Hermes is configured for, which is MiniMax M3 here, so
    this costs nothing extra. If the model is unreachable the caller still
    gets a usable prompt: the instruction with the house rules appended, which
    is worse but never blocks the work.
    """
    context = context or {}
    fallback = _plain_prompt(asked, context, editing=bool(inputs))

    editing = bool(inputs)
    if editing:
        # An edit is not a fresh description. The first run of this got three
        # identical green dials back from three different control images,
        # because the style rules were rewriting the product instead of the
        # presentation. When there is a reference image, the product is a
        # given and only the photography is open to instruction.
        lines = ["Write one image-editing instruction for a model that has "
                 "been given a reference photograph of a watch. Reply with the "
                 "instruction text only, no preamble, no quotes. 40-70 words.",
                 "",
                 "CRITICAL: the watch in the reference image is a real product "
                 "built from real parts. The instruction must tell the model to "
                 "photograph that exact watch: same dial colour, same dial "
                 "texture, same markers and numerals, same hands, same bezel, "
                 "case and bracelet. It must not restyle, recolour, simplify or "
                 "'improve' any part of the watch. Describe only the "
                 "photography: lighting, background, framing, angle, shadow."]
    else:
        lines = ["Write one image-generation prompt. Reply with the prompt text "
                 "only, no preamble, no quotes, no explanation. Aim for 60-90 words."]
    lines.append("\nStanding rules:")
    lines += [f"- {r}" for r in HOUSE_RULES]
    # Learned rules say what a good watch looks like, which is a decision
    # already made once a reference image exists. Sending them into an edit is
    # what turned three different dials into three green ones: the model read
    # "prefer matte green" as an instruction rather than as taste. So they are
    # deliberately withheld when editing, and only the brief survives.
    if not editing:
        if context.get("styles"):
            lines.append("\nHouse style for this project:")
            lines += [f"- {s}" for s in context["styles"][:6]]
        if context.get("rules"):
            lines.append("\nProject rules:")
            lines += [f"- {r}" for r in context["rules"][:6]]
    if context.get("brief"):
        lines.append(f"\nProject brief: {context['brief'][:600]}")
    if inputs:
        lines.append("\nImages supplied with this request:")
        lines += [f"- {d}" for d in inputs[:8]]
    if context.get("recent") and not editing:
        lines.append("\nWhat was tried before, newest last:")
        for r in context["recent"][-5:]:
            verdict = r.get("verdict") or "no verdict"
            note = f" ({r['note']})" if r.get("note") else ""
            lines.append(f"- \"{r['asked'][:120]}\" -> {verdict}{note}")
    lines.append(f"\nThe request now: {asked}")
    if editing:
        lines.append("\nEnd the instruction with this sentence verbatim: "
                     "Keep the dial, hands, bezel, case and bracelet exactly as "
                     "they appear in the reference image.")
    else:
        lines.append("\nThe prompt must describe the finished image, not the edit "
                     "process. Name the watch parts concretely. Do not invent a "
                     "brand name or dial text.")

    try:
        proc = subprocess.run(
            [HERMES_BIN, "-t", PROMPT_TOOLSET, "--ignore-rules",
             "-z", "\n".join(lines)],
            capture_output=True, text=True, timeout=PROMPT_TIMEOUT)
        reply = (proc.stdout or "").strip()
        if proc.returncode != 0 or not reply:
            return fallback, "fallback"
        # Models like to wrap the answer. Take the longest paragraph and
        # strip surrounding quotes rather than trusting the whole reply.
        best = max((p.strip() for p in reply.split("\n\n")), key=len, default="")
        best = best.strip().strip('"').strip("'").strip()
        if len(best) < 25:
            return fallback, "fallback"
        return best[:1500], "composed"
    except (subprocess.TimeoutExpired, OSError):
        return fallback, "fallback"


def _plain_prompt(asked, context, editing=False):
    bits = [asked.strip()]
    if context.get("styles") and not editing:
        bits.append(context["styles"][0])
    bits.append(HOUSE_RULES[1])
    bits.append(HOUSE_RULES[2])
    if editing:
        bits.append("Keep the dial, hands, bezel, case and bracelet exactly as "
                    "they appear in the reference image")
    return " ".join(b.rstrip(".") + "." for b in bits if b)


def run_generation_batch(project_id, matrix, asked, preset="product",
                         engine="auto", created_by=None, on_step=None,
                         conn=None):
    """One case, many dials: composite each combination, then generate from it.

    The compositing half is free and exact, and it is what makes the case
    identical across every result. The generation half is the expensive one,
    so each composite is checked before it is sent and a failure on one
    combination does not stop the rest.
    """
    import render_engines

    own = conn is None
    conn = conn or db()
    try:
        init_projects(conn)
        init_generations(conn)
        specs = expand_matrix(matrix, conn)
        context = project_context(project_id, conn)
        opts = PRESETS.get(preset) or PRESETS["product"]

        results = []
        for index, (spec, total) in enumerate(specs, 1):
            label = build_title(spec, conn)
            step = {"spec": spec, "title": label, "price_total": total}
            try:
                res = render(spec, preset=preset, created_by=created_by, conn=conn)
                conn.execute("UPDATE studio_renders SET project_id=? WHERE id=?",
                             (project_id, res["id"]))
                conn.commit()
                step["render_id"] = res["id"]
                control = res["path"]
            except Exception as exc:
                step["error"] = f"could not composite: {exc}"[:200]
                results.append(step)
                if on_step:
                    on_step(index, len(specs), step)
                continue

            one_asked = f"{asked} ({label})"
            prompt, how = compose_prompt(
                one_asked, context,
                inputs=[f"starting image: composited {label}"])
            try:
                gen = render_engines.generate(prompt, images=[control],
                                              engine=engine)
                error = None
            except render_engines.EngineError as exc:
                gen, error = None, str(exc)[:300]
            step["generation_id"] = record_generation(
                project_id, one_asked, prompt,
                inputs=[f"composite render #{step.get('render_id')}"],
                result=gen, error=error, created_by=created_by, conn=conn)
            step["prompt_source"] = how
            if error:
                step["error"] = error
            else:
                step["engine"] = gen.get("engine")
                step["model"] = gen.get("model")
            results.append(step)
            if on_step:
                on_step(index, len(specs), step)

        return {"total": len(specs), "steps": results,
                "generated": sum(1 for r in results if r.get("generation_id")
                                 and not r.get("error")),
                "failed": sum(1 for r in results if r.get("error"))}
    finally:
        if own:
            conn.close()


# --- media library ---------------------------------------------------------
#
# Flow's workspace has three nouns: media, characters and scenes. The same
# three exist here with watch names, because the underlying problems are the
# same one: keep track of what you made, keep a subject identical across
# generations, and keep a setting you liked.
#
#   media  -> every image in the project, whatever produced it
#   parts  -> the library (studio_parts): a dial or case that must stay itself
#   builds -> a saved spec (studio_renders): a particular watch
#
# Media is the only new table; the other two already exist.

def init_media(conn=None):
    own = conn is None
    conn = conn or db()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS studio_media ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  project_id INTEGER,"
        "  kind TEXT NOT NULL,"          # upload | generation | composite | reference
        "  label TEXT,"
        "  file_path TEXT NOT NULL,"
        "  source_id INTEGER,"           # generation or render row it came from
        "  width INTEGER, height INTEGER,"
        "  pinned INTEGER NOT NULL DEFAULT 0,"
        "  created_by TEXT,"
        "  created_at TEXT NOT NULL DEFAULT (datetime('now')))")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_studio_media_project "
        "ON studio_media(project_id, id DESC)")
    conn.commit()
    if own:
        conn.close()


def add_media(project_id, kind, file_path, label=None, source_id=None,
              created_by=None, conn=None):
    own = conn is None
    conn = conn or db()
    try:
        init_media(conn)
        cur = conn.execute(
            "INSERT INTO studio_media "
            "(project_id, kind, label, file_path, source_id, created_by) "
            "VALUES (?,?,?,?,?,?)",
            (project_id, kind, (label or "").strip()[:200] or None,
             file_path, source_id, created_by))
        conn.commit()
        return cur.lastrowid
    finally:
        if own:
            conn.close()


def project_media(project_id, conn=None, limit=120):
    """Everything in the project's canvas, newest first.

    Generations and composites are read from their own tables rather than
    duplicated into studio_media, so a verdict set on a generation shows up
    here without a second write.
    """
    own = conn is None
    conn = conn or db()
    try:
        init_media(conn)
        out = []
        for r in conn.execute(
                "SELECT id, asked, file_path, verdict, engine, model, created_at "
                "FROM studio_generations WHERE project_id=? AND status='done' "
                "AND file_path IS NOT NULL ORDER BY id DESC LIMIT ?",
                (project_id, limit)):
            out.append({"kind": "generation", "id": r["id"], "label": r["asked"],
                        "verdict": r["verdict"], "meta": r["model"] or r["engine"],
                        "created_at": r["created_at"],
                        "url": f"/renders/image/{r['id']}"})
        for r in conn.execute(
                "SELECT id, title, price_total, created_at FROM studio_renders "
                "WHERE project_id=? ORDER BY id DESC LIMIT ?",
                (project_id, limit)):
            out.append({"kind": "composite", "id": r["id"], "label": r["title"],
                        "meta": f"Rs {r['price_total'] or 0:,}",
                        "created_at": r["created_at"],
                        "url": f"/studio/render/{r['id']}"})
        for r in conn.execute(
                "SELECT id, kind, label, created_at FROM studio_media "
                "WHERE project_id=? ORDER BY id DESC LIMIT ?",
                (project_id, limit)):
            out.append({"kind": r["kind"], "id": r["id"], "label": r["label"],
                        "meta": "uploaded", "created_at": r["created_at"],
                        "url": f"/renders/media/{r['id']}"})
        out.sort(key=lambda m: m["created_at"] or "", reverse=True)
        return out[:limit]
    finally:
        if own:
            conn.close()


def media_row(media_id, conn=None):
    own = conn is None
    conn = conn or db()
    try:
        row = conn.execute("SELECT * FROM studio_media WHERE id=?",
                           (int(media_id),)).fetchone()
        return dict(row) if row else None
    except (TypeError, ValueError):
        return None
    finally:
        if own:
            conn.close()


# --- the learning layer ----------------------------------------------------
#
# What "it learns" means here, stated plainly so nobody expects more: no model
# is trained and no weights change. What accumulates is *written rules*. Every
# keep and reject is evidence; distilling that evidence into durable sentences
# and feeding them into later prompts is the learning.
#
# Two guardrails, both of them lessons from the Board's tag problem:
#
#   A rule that applies to one render is a note, not a rule. Rules must
#   generalise or they are just history with extra steps.
#
#   The owner must be able to read, edit and switch off every rule. The moment
#   this becomes a black box it stops being trustworthy, and an untrustworthy
#   render tool is worse than no render tool.

MAX_LEARNED_RULES = 12

LEARN_SCHEMA_HINT = """Reply with JSON only, in this exact shape:
{"rules": [{"kind": "style" | "rule", "label": "<4-6 words>",
            "body": "<one instruction sentence>",
            "evidence": "<which verdicts support this>"}],
 "retire": ["<label of an existing rule the evidence now contradicts>"]}"""


def learn_from_verdicts(project_id, conn=None, min_evidence=3, model=None):
    """Turn this project's keeps and rejects into durable rules.

    Returns {"added": [...], "retired": [...], "considered": n, "why": str}.
    Never raises: a failed distillation leaves the existing rules alone, which
    is the safe direction.
    """
    own = conn is None
    conn = conn or db()
    try:
        init_generations(conn)
        judged = conn.execute(
            "SELECT asked, prompt, verdict, verdict_note FROM studio_generations "
            "WHERE project_id=? AND verdict IS NOT NULL "
            "ORDER BY id DESC LIMIT 40", (int(project_id),)).fetchall()
        if len(judged) < min_evidence:
            return {"added": [], "retired": [], "considered": len(judged),
                    "why": f"only {len(judged)} judged renders so far; "
                           f"{min_evidence} is the minimum worth generalising from"}

        existing = conn.execute(
            "SELECT id, kind, label, body FROM studio_context "
            "WHERE project_id=? AND active=1 AND kind IN ('style','rule')",
            (int(project_id),)).fetchall()

        lines = ["You maintain the standing rules for a watch-render project.",
                 "Below is what was asked for and whether the result was kept "
                 "or rejected.", ""]
        for r in reversed(judged):
            note = f" — {r['verdict_note']}" if r["verdict_note"] else ""
            lines.append(f"[{r['verdict']}] {r['asked'][:160]}{note}")
        if existing:
            lines += ["", "Rules already in force:"]
            lines += [f"- {r['label']}: {r['body']}" for r in existing]
        lines += [
            "",
            "Propose at most 3 NEW rules that would have prevented the "
            "rejections or reproduced the keeps. A rule must generalise to "
            "future renders: if it only describes one render, leave it out. "
            "Do not restate a rule already in force. Name an existing rule in "
            "`retire` only if the evidence now contradicts it.",
            "",
            LEARN_SCHEMA_HINT,
        ]

        try:
            proc = subprocess.run(
                [HERMES_BIN, "-t", PROMPT_TOOLSET, "--ignore-rules",
                 "-z", "\n".join(lines)],
                capture_output=True, text=True, timeout=PROMPT_TIMEOUT)
            reply = (proc.stdout or "").strip()
        except (subprocess.TimeoutExpired, OSError) as exc:
            return {"added": [], "retired": [], "considered": len(judged),
                    "why": f"the model was unreachable: {exc}"}

        parsed = _extract_json(reply)
        if not isinstance(parsed, dict):
            return {"added": [], "retired": [], "considered": len(judged),
                    "why": "the model did not return usable JSON"}

        have = {(r["label"] or "").strip().lower() for r in existing}
        room = MAX_LEARNED_RULES - len(existing)
        added = []
        for rule in (parsed.get("rules") or [])[:3]:
            if room <= 0:
                break
            if not isinstance(rule, dict):
                continue
            label = str(rule.get("label") or "").strip()[:80]
            body = str(rule.get("body") or "").strip()[:400]
            kind = rule.get("kind") if rule.get("kind") in ("style", "rule") else "rule"
            if not label or not body or label.lower() in have:
                continue
            conn.execute(
                "INSERT INTO studio_context (project_id, kind, label, body, created_by) "
                "VALUES (?,?,?,?,?)",
                (int(project_id), kind, label, body, "learned"))
            added.append({"kind": kind, "label": label, "body": body,
                          "evidence": str(rule.get("evidence") or "")[:200]})
            have.add(label.lower())
            room -= 1

        retired = []
        for label in (parsed.get("retire") or [])[:3]:
            label = str(label or "").strip()
            if not label:
                continue
            cur = conn.execute(
                "UPDATE studio_context SET active=0 "
                "WHERE project_id=? AND active=1 AND lower(label)=lower(?)",
                (int(project_id), label))
            if cur.rowcount:
                retired.append(label)

        conn.commit()
        return {"added": added, "retired": retired, "considered": len(judged),
                "why": "" if added or retired else
                       "nothing new generalised from the evidence yet"}
    finally:
        if own:
            conn.close()


def _extract_json(text):
    """Pull the first JSON object out of a model reply."""
    if not text:
        return None
    start = text.find("{")
    while start >= 0:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


def project_rules(project_id, conn=None, include_off=False):
    """Every rule in force, so the owner can read and edit them."""
    own = conn is None
    conn = conn or db()
    try:
        init_generations(conn)
        where = "" if include_off else " AND active=1"
        rows = conn.execute(
            "SELECT id, kind, label, body, active, created_by, created_at "
            f"FROM studio_context WHERE project_id=?{where} "
            "AND kind IN ('style','rule') ORDER BY id", (int(project_id),)).fetchall()
        return [dict(r) for r in rows]
    finally:
        if own:
            conn.close()


def set_rule(project_id, label, body, kind="rule", rule_id=None,
             active=None, created_by=None, conn=None):
    """Add, edit or switch off one rule by hand. The owner always outranks
    anything the learning pass proposed."""
    own = conn is None
    conn = conn or db()
    try:
        init_generations(conn)
        if rule_id:
            if active is not None:
                conn.execute("UPDATE studio_context SET active=? WHERE id=? "
                             "AND project_id=?",
                             (1 if active else 0, int(rule_id), int(project_id)))
            if label or body:
                conn.execute("UPDATE studio_context SET label=?, body=? "
                             "WHERE id=? AND project_id=?",
                             ((label or "").strip()[:80], (body or "").strip()[:400],
                              int(rule_id), int(project_id)))
            conn.commit()
            return int(rule_id)
        if not (label or "").strip() or not (body or "").strip():
            raise ValueError("a rule needs a label and a sentence")
        cur = conn.execute(
            "INSERT INTO studio_context (project_id, kind, label, body, created_by) "
            "VALUES (?,?,?,?,?)",
            (int(project_id), kind if kind in ("style", "rule") else "rule",
             label.strip()[:80], body.strip()[:400], created_by or "owner"))
        conn.commit()
        return cur.lastrowid
    finally:
        if own:
            conn.close()
