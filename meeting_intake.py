#!/usr/bin/env python3
"""Read every meeting, from every recorder, and turn it into ranked items.

Three sources, deliberately overlapping, because the owner's instruction was
that no meeting goes unnoticed:

  * tl;dv   — posts its notes by email; richest source, has owners per item
  * Gemini  — writes a Doc to Drive; needs no new permission, so it is the
              fallback that keeps working when the others break
  * Calendar— not a source of notes at all. It is the *baseline*: the only
              record that a meeting happened even when nobody recorded it.
              Comparing it against the notes is how a missed recording gets
              caught, which is not derivable from the notes themselves.

The same call routinely arrives from two recorders, so sources are stored
individually and collapsed onto one meeting row by time-and-title match.

Extraction runs on Hermes (`--ignore-rules -t web`), matching weekly_brief.py:
it costs no Claude budget, and --ignore-rules is the prompt-injection boundary
that matters here, because meeting notes are third-party text this server did
not author. The model never gets a terminal, and its output is parsed as strict
JSON and validated field by field before a single row is written.

The model proposes; Python ranks. Priority arithmetic lives in meeting_lib.

  python3 meeting_intake.py --sync       fetch, link, extract, rank (the timer)
  python3 meeting_intake.py --fetch      fetch and link only
  python3 meeting_intake.py --extract    extract pending meetings only
  python3 meeting_intake.py --rescore    recompute repeats and priority
  python3 meeting_intake.py --coverage   refresh the missed-recording check
"""
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys

sys.path.insert(0, "/root/ops-dashboard")
import google_api
import meeting_lib

BASE = "/root/ops-dashboard"
DB = f"{BASE}/data/hermes.db"
CONTEXT_DOC = f"{BASE}/CONTEXT.md"
HEALTH_PATH = f"{BASE}/data/.meeting-intake-health.json"

# The meeting notes arrive in the business account's inbox, while every sheet
# this system owns was created by the app under the personal account. Rather
# than re-point the one shared credential and orphan those sheets, intake gets
# its own connection. Falls back to the shared token so the pipeline still runs
# (against whatever that account can see) before the dedicated one is granted.
MEETING_SLOT = "meetings"

LOOKBACK_DAYS = 45
HERMES_TIMEOUT = 600
MAX_NOTE_CHARS = 60_000
MAX_ITEMS_PER_MEETING = 25


def db():
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_iso(value):
    """Tolerant ISO-8601 parse to aware UTC. Returns None on anything odd."""
    if not value:
        return None
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    s = str(value).strip().replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = dt.datetime.fromisoformat(s) if fmt is None else dt.datetime.strptime(s, fmt)
            return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- schema
def ensure_schema(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS meetings (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at   TEXT,
        title        TEXT,
        created_at   TEXT,
        extract_status TEXT DEFAULT 'pending',
        extracted_at TEXT,
        extract_error TEXT,
        summary      TEXT
    );
    CREATE TABLE IF NOT EXISTS meeting_sources (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        meeting_id  INTEGER,
        source      TEXT NOT NULL,
        external_id TEXT NOT NULL,
        title       TEXT,
        started_at  TEXT,
        url         TEXT,
        body        TEXT,
        fetched_at  TEXT
    );
    CREATE UNIQUE INDEX IF NOT EXISTS meeting_sources_ext
        ON meeting_sources(source, external_id);
    CREATE TABLE IF NOT EXISTS meeting_items (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        meeting_id   INTEGER,
        title        TEXT NOT NULL,
        detail       TEXT,
        evidence     TEXT,
        category     TEXT,
        owner        TEXT,
        owner_raw    TEXT,
        status       TEXT DEFAULT 'open',
        blocked      INTEGER DEFAULT 0,
        built_note   TEXT,
        fingerprint  TEXT,
        repeat_count INTEGER DEFAULT 1,
        first_seen   TEXT,
        last_seen    TEXT,
        score        REAL DEFAULT 0,
        band         TEXT,
        created_at   TEXT,
        updated_at   TEXT
    );
    CREATE INDEX IF NOT EXISTS meeting_items_status ON meeting_items(status);
    CREATE INDEX IF NOT EXISTS meeting_items_fp ON meeting_items(fingerprint);
    CREATE TABLE IF NOT EXISTS meeting_coverage (
        event_id       TEXT PRIMARY KEY,
        title          TEXT,
        started_at     TEXT,
        attendee_count INTEGER,
        status         TEXT DEFAULT 'missing',
        noticed_at     TEXT
    );
    CREATE TABLE IF NOT EXISTS meeting_share (
        token      TEXT PRIMARY KEY,
        label      TEXT,
        created_at TEXT,
        revoked_at TEXT
    );
    """)
    conn.commit()


# ---------------------------------------------------------------- fetching
def _store_source(conn, source, external_id, title, started, url, body):
    """Insert one recorder's record. Idempotent on (source, external_id)."""
    if not body or not body.strip():
        return False
    cur = conn.execute(
        "INSERT OR IGNORE INTO meeting_sources"
        " (source, external_id, title, started_at, url, body, fetched_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (source, str(external_id), title or "",
         started.strftime("%Y-%m-%d %H:%M:%S") if started else None,
         url or "", body[:MAX_NOTE_CHARS], now_iso()))
    return cur.rowcount > 0


# Gemini names its docs "Meeting started 2026/07/31 20:16 IST – Notes by Gemini".
# The time is not decoration: two calls on one day, three hours apart, both
# parsed as midnight and then collapsed into a single meeting by the time-match
# in link_sources. Capture the clock and the zone label, not just the date.
_WHEN_IN_TITLE = re.compile(
    r"(20\d{2})[/-](\d{1,2})[/-](\d{1,2})"
    r"(?:[\sT]+(\d{1,2}):(\d{2})(?:\s*(IST|UTC|GMT))?)?")
# The company runs on IST and Gemini stamps its titles in it. An unlabelled
# clock is far likelier to be local than UTC, so assume IST and say so here
# rather than silently shifting every meeting five and a half hours.
_TZ_OFFSETS = {"IST": dt.timedelta(hours=5, minutes=30),
               "UTC": dt.timedelta(0), "GMT": dt.timedelta(0)}
_DEFAULT_TZ = "IST"


def started_from_title(title):
    """UTC start time parsed out of a recorder's document title, or None."""
    m = _WHEN_IN_TITLE.search(str(title or ""))
    if not m:
        return None
    year, month, day, hour, minute, zone = m.groups()
    try:
        naive = dt.datetime(int(year), int(month), int(day),
                            int(hour or 0), int(minute or 0))
    except ValueError:
        return None
    if hour is None:
        # Date only. Leave it at midnight UTC rather than inventing a clock,
        # and let the title comparison in same_meeting carry the weight.
        return naive.replace(tzinfo=dt.timezone.utc)
    offset = _TZ_OFFSETS.get((zone or _DEFAULT_TZ).upper(), dt.timedelta(0))
    return (naive - offset).replace(tzinfo=dt.timezone.utc)


def fetch_gemini(conn, access):
    """Gemini meeting-notes Docs from Drive. Returns (added, error_or_None).

    Every source reports its own failure upward rather than printing and
    returning zero. A source that is quietly broken looks identical to a source
    with nothing new in it, and 'no meeting goes unnoticed' is the entire point
    of this pipeline — so a broken reader has to make the board say so.
    """
    added = 0
    error = None
    seen = set()
    queries = [
        "name contains 'Notes by Gemini'",
        "name contains 'Meeting started'",
    ]
    for q in queries:
        full = (f"{q} and mimeType='application/vnd.google-apps.document'"
                " and trashed=false")
        try:
            files = google_api.drive_search(access, full, limit=50)
        except google_api.GoogleError as e:
            error = f"drive: {e}"
            print(f"[intake] drive search failed: {e}", flush=True)
            continue
        for f in files:
            fid = f.get("id")
            if not fid or fid in seen:
                continue
            seen.add(fid)
            if conn.execute("SELECT 1 FROM meeting_sources WHERE source='gemini'"
                            " AND external_id=?", (fid,)).fetchone():
                continue
            started = (started_from_title(f.get("name"))
                       or parse_iso(f.get("createdTime")))
            try:
                text = google_api.export_doc_text(access, fid)
            except google_api.GoogleError as e:
                print(f"[intake] export {fid} failed: {e}", flush=True)
                continue
            if _store_source(conn, "gemini", fid, f.get("name"), started,
                             f.get("webViewLink"), text):
                added += 1
    conn.commit()
    return added, error


def fetch_tldv(conn, access):
    """tl;dv summaries from Gmail. Read-only; never marks mail read.

    Returns (added, error_or_None) for the reason fetch_gemini explains.
    """
    added = 0
    query = f"from:tldv.io newer_than:{LOOKBACK_DAYS}d"
    try:
        ids = google_api.gmail_search(access, query, limit=60)
    except google_api.GoogleError as e:
        print(f"[intake] gmail search failed: {e}", flush=True)
        return 0, f"gmail: {e}"
    error = None
    for mid in ids:
        if conn.execute("SELECT 1 FROM meeting_sources WHERE source='tldv'"
                        " AND external_id=?", (mid,)).fetchone():
            continue
        try:
            msg = google_api.gmail_message(access, mid)
        except google_api.GoogleError as e:
            error = f"gmail: {e}"
            print(f"[intake] gmail fetch {mid} failed: {e}", flush=True)
            continue
        started = None
        if msg.get("internal_ms"):
            started = dt.datetime.fromtimestamp(
                msg["internal_ms"] / 1000.0, dt.timezone.utc)
        if _store_source(conn, "tldv", mid, msg.get("subject"), started,
                         f"https://mail.google.com/mail/u/0/#inbox/{mid}",
                         msg.get("text")):
            added += 1
    conn.commit()
    return added, error


def fetch_calendar(conn, access):
    """Calendar events in the window — the coverage baseline, not a note source.

    Returns (events, error_or_None). A calendar this cannot read means the
    unrecorded-meeting check is blind, which must be said out loud rather than
    rendering an encouraging empty list.
    """
    now = dt.datetime.now(dt.timezone.utc)
    lo = (now - dt.timedelta(days=LOOKBACK_DAYS)).isoformat()
    hi = (now + dt.timedelta(days=1)).isoformat()
    try:
        return google_api.calendar_events(access, lo, hi), None
    except google_api.GoogleError as e:
        print(f"[intake] calendar failed: {e}", flush=True)
        return [], f"calendar: {e}"


# ---------------------------------------------------------------- linking
def link_sources(conn):
    """Attach unlinked source records to a meeting, creating one if needed.

    tl;dv wins the meeting's title and time when both recorders caught the same
    call, per SOURCE_RANK — it names meetings after the calendar subject while
    Gemini names them after its own boilerplate.
    """
    rows = conn.execute(
        "SELECT * FROM meeting_sources WHERE meeting_id IS NULL"
        " ORDER BY started_at").fetchall()
    linked = 0
    for row in rows:
        started = parse_iso(row["started_at"])
        match = None
        if started:
            window_lo = (started - dt.timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S")
            window_hi = (started + dt.timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S")
            for cand in conn.execute(
                    "SELECT * FROM meetings WHERE started_at BETWEEN ? AND ?",
                    (window_lo, window_hi)).fetchall():
                if meeting_lib.same_meeting(started, row["title"],
                                            parse_iso(cand["started_at"]),
                                            cand["title"]):
                    match = cand
                    break
        if match is None:
            cur = conn.execute(
                "INSERT INTO meetings (started_at, title, created_at)"
                " VALUES (?,?,?)",
                (row["started_at"], row["title"] or "(untitled)", now_iso()))
            meeting_id = cur.lastrowid
        else:
            meeting_id = match["id"]
            # A better-ranked source supersedes the title we first stored.
            existing = conn.execute(
                "SELECT source FROM meeting_sources WHERE meeting_id=?"
                " ORDER BY id", (meeting_id,)).fetchall()
            best = min((meeting_lib.SOURCE_RANK.get(r["source"], 9)
                        for r in existing), default=9)
            if meeting_lib.SOURCE_RANK.get(row["source"], 9) < best:
                conn.execute("UPDATE meetings SET title=?, started_at=?,"
                             " extract_status='pending' WHERE id=?",
                             (row["title"], row["started_at"], meeting_id))
            else:
                conn.execute("UPDATE meetings SET extract_status='pending'"
                             " WHERE id=?", (meeting_id,))
        conn.execute("UPDATE meeting_sources SET meeting_id=? WHERE id=?",
                     (meeting_id, row["id"]))
        linked += 1
    conn.commit()
    return linked


def teach_hermes(conn):
    """Write what each meeting was about into Hermes' durable memory.

    The board answers "what is owed". This answers "what did we decide, and
    why" — which is the half that used to live only in a Doc nobody reopens.
    One replaceable row per meeting under its own category, keyed so a
    re-extraction updates rather than duplicates. Deliberately not category
    'state': context_sync owns that namespace and wipes it every run, and a
    meeting is a durable record, not a live counter.
    """
    import context_sync
    context_sync.ensure_schema(conn)
    written = 0
    for m in conn.execute(
            "SELECT id, started_at, title, summary FROM meetings"
            " WHERE extract_status='ok' ORDER BY started_at DESC LIMIT 40"
    ).fetchall():
        items = conn.execute(
            "SELECT title, category, owner, status FROM meeting_items"
            " WHERE meeting_id=? ORDER BY score DESC", (m["id"],)).fetchall()
        if not (m["summary"] or items):
            continue
        decisions = [i["title"] for i in items if i["category"] == "decision"]
        actions = [
            f"{i['title']}"
            + (f" ({meeting_lib.person_label(i['owner'])})" if i["owner"] else "")
            for i in items if i["category"] != "decision"]
        parts = [f"Meeting {(m['started_at'] or '')[:16]} — {m['title']}."]
        if m["summary"]:
            parts.append(m["summary"])
        if decisions:
            parts.append("Decisions: " + "; ".join(decisions[:8]) + ".")
        if actions:
            parts.append("Actions raised: " + "; ".join(actions[:10]) + ".")
        fact = " ".join(parts)[:1800]
        key = f"meeting/{m['id']}"
        conn.execute("DELETE FROM memory_facts WHERE fact_key=?", (key,))
        conn.execute(
            "INSERT INTO memory_facts (category, fact, fact_key, confidence,"
            " source_chat_id) VALUES ('meetings',?,?,'high','meeting_intake')",
            (fact, key))
        written += 1
    conn.commit()
    return written


def relink(conn):
    """Recompute every source's start time from its title and regroup.

    Needed after a parsing fix: two calls on one day whose titles carried a
    clock were both stored at midnight and collapsed into one meeting. Sources
    keep their fetched bodies, so this costs no API calls — but it does discard
    extracted items and any statuses set by hand, since meeting ids change.
    """
    moved = 0
    for row in conn.execute(
            "SELECT id, title, started_at FROM meeting_sources").fetchall():
        started = started_from_title(row["title"])
        if not started:
            continue
        stamp = started.strftime("%Y-%m-%d %H:%M:%S")
        if stamp != (row["started_at"] or ""):
            conn.execute("UPDATE meeting_sources SET started_at=? WHERE id=?",
                         (stamp, row["id"]))
            moved += 1
    conn.execute("DELETE FROM meeting_items")
    conn.execute("DELETE FROM meetings")
    conn.execute("UPDATE meeting_sources SET meeting_id=NULL")
    conn.commit()
    linked = link_sources(conn)
    return moved, linked


# ---------------------------------------------------------------- inventory
def system_inventory():
    """What Labs OS can already do, for the extractor to check items against.

    This exists because of a specific, expensive failure: on 2026-08-16 a call
    produced four action items and three of them were already built and
    shipping. Handing the model the shipped-work record turns "add PDF label
    upload" into "already built" instead of a job someone starts on Monday.

    Git subjects are the most honest record of what shipped, so they lead.
    """
    parts = []
    try:
        log = subprocess.run(
            ["git", "-C", BASE, "log", "--format=%ad %s", "--date=short", "-60"],
            capture_output=True, text=True, timeout=30)
        if log.returncode == 0 and log.stdout.strip():
            parts.append("SHIPPED WORK (most recent 60 commits):\n" + log.stdout.strip())
    except Exception:
        pass
    try:
        with open(CONTEXT_DOC) as f:
            doc = f.read()
        heads = [ln.strip() for ln in doc.splitlines()
                 if ln.startswith("#") or ln.startswith("**")]
        if heads:
            parts.append("SYSTEM DOC SECTIONS:\n" + "\n".join(heads[:120]))
    except OSError:
        pass
    try:
        import access_store
        tools = sorted({t for r in access_store.ROLES.values()
                        for t in (r["tools"] if isinstance(r["tools"], list) else [])})
        parts.append("LIVE TOOLS: " + ", ".join(tools))
        parts.append("LIVE PAGES: " + ", ".join(
            sorted(p for p in access_store._OPS_PATH_TO_TOOL if p)))
    except Exception:
        pass
    # The API routes are the most precise feature inventory this system has.
    # Commit subjects describe a change in the author's words; a route is the
    # capability itself. Without these, "add PDF upload for shipping labels"
    # reads as new work even though /outbound/label/upload has been live for
    # days — which is exactly the miss this whole check exists to prevent.
    try:
        with open(f"{BASE}/agent_chat_server.py") as f:
            server = f.read()
        routes = set(re.findall(r'path\s*==\s*"(/[a-z0-9/_.-]+)"', server))
        routes |= set(re.findall(r'fullmatch\(\s*r?"(/[a-z0-9/_.-]+)', server))
        routes |= set(re.findall(r'startswith\(\s*"(/[a-z0-9/_.-]+)"', server))
        if routes:
            parts.append("LIVE API ROUTES:\n" + ", ".join(sorted(routes)))
    except OSError:
        pass
    return "\n\n".join(parts)[:20_000]


# ---------------------------------------------------------------- extraction
PROMPT = """You are reading notes from an internal meeting at Timelabs Co, a \
small Indian company that sells modded Seiko-based watches. Your job is to \
pull out the action items and decisions, and nothing else.

Return STRICT JSON only. No prose, no markdown fence. Shape:

{"summary": "<=40 words, what the meeting was about",
 "items": [
   {"title": "<=90 chars, imperative, specific",
    "detail": "<=200 chars of useful context, or empty",
    "evidence": "a VERBATIM quote from the notes that this item came from",
    "owner": "the person named as responsible, exactly as written, or empty",
    "category": "labs_os" | "business" | "decision",
    "blocked": true | false,
    "already_built": true | false,
    "built_note": "if already_built, which existing feature covers it, else empty"}
 ]}

Rules that matter:
- Every item MUST carry a verbatim `evidence` quote from the notes. If you \
cannot quote it, do not invent the item.
- category: `labs_os` = a change to the internal ops software; `business` = a \
commercial or operational task; `decision` = something the team must decide, \
not build.
- `already_built`: compare each software item against the SYSTEM INVENTORY \
below. If the inventory shows the thing already exists, set already_built true \
and name the existing feature in built_note. This is important: the team \
repeatedly assigns work that is already shipped.
- Do NOT invent owners. Copy the name as written or leave empty.
- Ignore small talk, pleasantries and scheduling chatter.

SYSTEM INVENTORY
----------------
{inventory}

MEETING NOTES
-------------
{notes}
"""


def _inventory_index():
    """Inventory as searchable lines: (kind, label, token set).

    The model's already-built verdict turned out to vary run to run on the same
    notes — it read the inventory correctly once and missed the same match the
    next time. A judgment that flips is worse than no judgment, because the
    board is meant to be the thing nobody has to double-check. So the match is
    computed here, deterministically, and the model's opinion is only allowed to
    *add* to it, never to be the sole reason an item is marked already built.
    """
    index = []
    inv = system_inventory()
    section = ""
    for line in inv.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.endswith(":") or line.startswith(("SHIPPED WORK", "LIVE ", "SYSTEM DOC")):
            section = line.rstrip(":")
            if not line.startswith("LIVE API ROUTES"):
                continue
        if section.startswith("LIVE API ROUTES") or line.startswith("/"):
            for route in line.replace("LIVE API ROUTES:", "").split(","):
                route = route.strip()
                if route.startswith("/") and len(route) > 3:
                    toks = {meeting_lib.stem(t)
                            for t in re.split(r"[/_.-]+", route.lower())
                            if len(t) > 2}
                    if toks:
                        index.append(("route", route, toks))
        else:
            toks = meeting_lib.content_words(line)
            if len(toks) >= 2:
                index.append(("commit", line[:120], toks))
    return index


def coverage_hint(title, index, min_shared=2):
    """Deterministic 'this may already exist' check for one item title."""
    words = meeting_lib.content_words(title)
    if len(words) < 2:
        return []
    scored = []
    for kind, label, toks in index:
        shared = words & toks
        if len(shared) < min_shared:
            continue
        # Routes are stronger evidence than a commit subject: a route is the
        # capability, a subject is one person's description of a change.
        weight = len(shared) / len(words) + (0.25 if kind == "route" else 0)
        scored.append((weight, kind, label, sorted(shared)))
    scored.sort(reverse=True)
    return [{"kind": k, "label": l, "matched": m} for _, k, l, m in scored[:3]]


def _json_from(reply):
    """Parse the model's reply as JSON, tolerating a stray fence."""
    text = (reply or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\s*|\s*```$", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start:end + 1])


def _clean_items(raw_items):
    """Validate the model's items field by field. Anything odd is dropped."""
    out = []
    for it in (raw_items or [])[:MAX_ITEMS_PER_MEETING]:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "").strip()[:90]
        evidence = str(it.get("evidence") or "").strip()[:400]
        if not title or not evidence:
            continue  # no quote anchor, no item
        category = it.get("category")
        if category not in meeting_lib.CATEGORIES:
            category = "business"
        owner_raw = str(it.get("owner") or "").strip()[:60]
        out.append({
            "title": title,
            "detail": str(it.get("detail") or "").strip()[:200],
            "evidence": evidence,
            "category": category,
            "owner_raw": owner_raw,
            "owner": meeting_lib.normalise_person(owner_raw),
            "blocked": 1 if it.get("blocked") is True else 0,
            "already_built": it.get("already_built") is True,
            "built_note": str(it.get("built_note") or "").strip()[:200],
        })
    return out


def extract_meeting(conn, meeting_id, inventory, index=None):
    """Run one meeting's notes through Hermes and store validated items."""
    if index is None:
        index = _inventory_index()
    sources = conn.execute(
        "SELECT source, body FROM meeting_sources WHERE meeting_id=?"
        " ORDER BY CASE source WHEN 'tldv' THEN 0 WHEN 'gemini' THEN 1"
        " ELSE 2 END", (meeting_id,)).fetchall()
    notes = "\n\n---\n\n".join(
        f"[{r['source']}]\n{r['body']}" for r in sources if r["body"])
    if not notes.strip():
        conn.execute("UPDATE meetings SET extract_status='failed',"
                     " extract_error='no notes body', extracted_at=?"
                     " WHERE id=?", (now_iso(), meeting_id))
        conn.commit()
        return 0

    prompt = PROMPT.replace("{inventory}", inventory).replace(
        "{notes}", notes[:MAX_NOTE_CHARS])
    try:
        r = subprocess.run(["hermes", "--ignore-rules", "-t", "web", "-z", prompt],
                           capture_output=True, text=True, timeout=HERMES_TIMEOUT)
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError((r.stderr or "empty reply")[-200:])
        data = _json_from(r.stdout)
    except Exception as e:
        conn.execute("UPDATE meetings SET extract_status='failed',"
                     " extract_error=?, extracted_at=? WHERE id=?",
                     (str(e)[:200], now_iso(), meeting_id))
        conn.commit()
        return 0

    items = _clean_items(data.get("items"))
    started = conn.execute("SELECT started_at FROM meetings WHERE id=?",
                           (meeting_id,)).fetchone()["started_at"] or now_iso()

    # Re-extraction replaces this meeting's own items but never touches a
    # status a human has since moved, so a re-run cannot reopen a closed item.
    keep = {
        row["fingerprint"]: row["status"]
        for row in conn.execute(
            "SELECT fingerprint, status FROM meeting_items WHERE meeting_id=?"
            " AND status != 'open'", (meeting_id,)).fetchall()
    }
    conn.execute("DELETE FROM meeting_items WHERE meeting_id=? AND status='open'",
                 (meeting_id,))
    written = 0
    for it in items:
        fp = meeting_lib.item_fingerprint(it["title"])
        if fp in keep:
            continue
        # Two independent opinions on "does this already exist": the model's,
        # and a deterministic match against live routes and shipped commits. An
        # item is only filed as already built when both agree. Either one alone
        # leaves it open with a visible warning, because silently closing real
        # work is a worse failure here than showing a duplicate the team can
        # dismiss in one click.
        hints = coverage_hint(it["title"], index)
        hint_text = "; ".join(h["label"] for h in hints[:2])
        if it["already_built"] and hints:
            status = "already_built"
            it["built_note"] = it["built_note"] or hint_text
        elif hints:
            status = "open"
            it["built_note"] = f"Possibly already built — check: {hint_text}"
        elif it["already_built"]:
            status = "open"
            it["built_note"] = ("Flagged as already built, but nothing in the "
                                "system inventory matched — verify. "
                                + it["built_note"])[:200]
        else:
            status = "open"
        conn.execute(
            "INSERT INTO meeting_items (meeting_id, title, detail, evidence,"
            " category, owner, owner_raw, status, blocked, built_note,"
            " fingerprint, repeat_count, first_seen, last_seen, created_at,"
            " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)",
            (meeting_id, it["title"], it["detail"], it["evidence"],
             it["category"], it["owner"], it["owner_raw"], status,
             it["blocked"], it["built_note"], fp, started, started,
             now_iso(), now_iso()))
        written += 1
    conn.execute("UPDATE meetings SET extract_status='ok', extract_error=NULL,"
                 " extracted_at=?, summary=? WHERE id=?",
                 (now_iso(), str(data.get("summary") or "")[:400], meeting_id))
    conn.commit()
    return written


def extract_pending(conn, limit=6):
    inventory = system_inventory()
    index = _inventory_index()
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM meetings WHERE extract_status IN ('pending','failed')"
        " ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()]
    total = 0
    for mid in ids:
        total += extract_meeting(conn, mid, inventory, index)
    return total


# ---------------------------------------------------------------- ranking
def rescore(conn):
    """Recompute repeat counts across meetings, then priority for every item.

    Repeats are found by comparing titles, not by exact key, because the same
    complaint is worded differently every time it is raised.
    """
    rows = conn.execute(
        "SELECT * FROM meeting_items ORDER BY first_seen").fetchall()
    groups = []          # [{titles:[], ids:[], first, last}]
    for row in rows:
        placed = False
        for g in groups:
            if any(meeting_lib.is_repeat(row["title"], t) for t in g["titles"]):
                g["titles"].append(row["title"])
                g["ids"].append(row["id"])
                g["first"] = min(g["first"], row["first_seen"] or "")
                g["last"] = max(g["last"], row["last_seen"] or "")
                placed = True
                break
        if not placed:
            groups.append({"titles": [row["title"]], "ids": [row["id"]],
                           "first": row["first_seen"] or "",
                           "last": row["last_seen"] or ""})

    by_id = {r["id"]: r for r in rows}
    for g in groups:
        count = len(g["ids"])
        for iid in g["ids"]:
            row = by_id[iid]
            item = {
                "title": row["title"], "category": row["category"],
                "status": row["status"], "repeat_count": count,
                "first_seen": parse_iso(g["first"]), "owner": row["owner"],
                "blocked": bool(row["blocked"]), "evidence": row["evidence"],
            }
            score = meeting_lib.priority_score(item)
            conn.execute(
                "UPDATE meeting_items SET repeat_count=?, first_seen=?,"
                " last_seen=?, score=?, band=?, updated_at=? WHERE id=?",
                (count, g["first"], g["last"], score,
                 meeting_lib.priority_band(score), now_iso(), iid))
    conn.commit()
    return len(rows)


# ---------------------------------------------------------------- coverage
def refresh_coverage(conn, access):
    events, cal_error = fetch_calendar(conn, access)
    if cal_error:
        return 0, cal_error
    parsed = [{
        "event_id": e["event_id"], "title": e["title"],
        "started_at": parse_iso(e["start"]), "ended_at": parse_iso(e.get("end")),
        "cancelled": e["cancelled"], "attendee_count": e["attendee_count"],
        "conference_link": e["conference_link"],
    } for e in events]
    meetings = [{"started_at": parse_iso(r["started_at"]), "title": r["title"]}
                for r in conn.execute(
                    "SELECT started_at, title FROM meetings").fetchall()]
    gaps = meeting_lib.coverage_gaps(parsed, meetings)
    found = {g["event_id"] for g in gaps}
    for g in gaps:
        conn.execute(
            "INSERT INTO meeting_coverage (event_id, title, started_at,"
            " attendee_count, status, noticed_at) VALUES (?,?,?,?, 'missing', ?)"
            " ON CONFLICT(event_id) DO UPDATE SET title=excluded.title,"
            " started_at=excluded.started_at,"
            " attendee_count=excluded.attendee_count",
            (g["event_id"], g["title"],
             g["started_at"].strftime("%Y-%m-%d %H:%M:%S"),
             g["attendee_count"], now_iso()))
    # An event that later produced notes stops being a gap. Dismissals a human
    # made are left alone.
    for row in conn.execute(
            "SELECT event_id FROM meeting_coverage WHERE status='missing'").fetchall():
        if row["event_id"] not in found:
            conn.execute("UPDATE meeting_coverage SET status='matched'"
                         " WHERE event_id=?", (row["event_id"],))
    conn.commit()
    return len(gaps), None


# ---------------------------------------------------------------- health
def write_health(conn, detail, ok=True, source_errors=None, account="",
                 dedicated=False):
    counts = {
        "meetings": conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0],
        "open_items": conn.execute(
            "SELECT COUNT(*) FROM meeting_items WHERE status IN ('open','in_progress')"
        ).fetchone()[0],
        "already_built": conn.execute(
            "SELECT COUNT(*) FROM meeting_items WHERE status='already_built'"
        ).fetchone()[0],
        "unrecorded": conn.execute(
            "SELECT COUNT(*) FROM meeting_coverage WHERE status='missing'"
        ).fetchone()[0],
        "failed_extracts": conn.execute(
            "SELECT COUNT(*) FROM meetings WHERE extract_status='failed'"
        ).fetchone()[0],
    }
    # source_errors=None means this run never touched the sources (a --relink or
    # --extract pass), so the previous verdict stands. Treating "not tested" as
    # "tested clean" is how a partial run turns a broken reader green, which is
    # precisely the failure this file exists to prevent.
    if source_errors is None:
        try:
            with open(HEALTH_PATH) as fh:
                errors = [e for e in (json.load(fh).get("source_errors") or []) if e]
        except (OSError, json.JSONDecodeError):
            errors = []
    else:
        errors = [e for e in source_errors if e]
    payload = {"ok": bool(ok and not errors), "detail": detail,
               "source_errors": errors, "counts": counts,
               "account": account, "dedicated_connection": bool(dedicated),
               "updated_at": now_iso()}
    tmp = HEALTH_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(payload, f, indent=1, sort_keys=True)
    os.replace(tmp, HEALTH_PATH)
    return payload


# ---------------------------------------------------------------- entry
def main():
    args = set(sys.argv[1:]) or {"--sync"}
    conn = db()
    ensure_schema(conn)

    # Only a run that actually reaches out to the sources may pronounce on
    # whether they are readable. See write_health.
    touches_sources = bool(args & {"--sync", "--fetch", "--coverage"})
    dedicated = google_api.connected(MEETING_SLOT)
    if not dedicated and not google_api.connected():
        write_health(conn, "google not connected", ok=False)
        print("[intake] Google not connected — connect the meetings account.")
        return 1

    access = google_api.access_token(MEETING_SLOT if dedicated else None)
    account = google_api.account_email(access)
    detail, errors = [], []
    if not dedicated:
        whose = account or "the shared account"
        errors.append(f"no dedicated meetings connection — reading {whose}, "
                      "which is not where the meeting notes arrive")
    detail.append(f"account={account or 'unknown'}")
    try:
        if "--relink" in args:
            moved, linked = relink(conn)
            detail.append(f"retimed={moved} regrouped={linked}")
        if args & {"--sync", "--fetch"}:
            g, g_err = fetch_gemini(conn, access)
            t, t_err = fetch_tldv(conn, access)
            errors += [g_err, t_err]
            linked = link_sources(conn)
            detail.append(f"fetched gemini={g} tldv={t} linked={linked}")
        if args & {"--sync", "--extract"}:
            n = extract_meeting_batch(conn)
            detail.append(f"items={n}")
        if args & {"--sync", "--rescore", "--extract"}:
            detail.append(f"ranked={rescore(conn)}")
        if args & {"--sync", "--extract", "--teach"}:
            detail.append(f"taught={teach_hermes(conn)}")
        if args & {"--sync", "--coverage"}:
            gaps, c_err = refresh_coverage(conn, access)
            errors.append(c_err)
            detail.append(f"unrecorded={gaps}")
    except Exception as e:
        write_health(conn, f"{type(e).__name__}: {e}"[:200], ok=False)
        print(f"[intake] failed: {e}")
        return 1

    health = write_health(conn, "; ".join(detail) or "nothing to do",
                          source_errors=errors if touches_sources else None,
                          account=account, dedicated=dedicated)
    print(f"[intake] {health['detail']} | {json.dumps(health['counts'])}")
    for err in health["source_errors"]:
        print(f"[intake] SOURCE BROKEN — {err}")
    # A broken source is a failed run. The timer's job state should reflect it
    # so an operator sees red, not a green unit that quietly reads nothing.
    return 2 if health["source_errors"] else 0


def extract_meeting_batch(conn):
    return extract_pending(conn)


if __name__ == "__main__":
    sys.exit(main())
