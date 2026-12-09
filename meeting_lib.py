#!/usr/bin/env python3
"""Meeting intake logic: identity, dedupe, coverage and priority.

Kept out of ``agent_chat_server`` so tests can import it without triggering the
live-DB schema migrations that module runs at import time — the same reason
``board_lib``, ``order_numbers`` and ``order_taxonomy`` are their own modules.

Nothing in here talks to a model. Every number the meetings page ranks on is
computed in Python, for the reason ``weekly_brief`` already states plainly: a
model asked to both calculate and summarise will occasionally produce a
confident wrong total, and a priority list you have to double-check is worse
than no priority list. The model's only job downstream is to read a meeting and
propose items; the ordering is arithmetic.
"""
import datetime as dt
import difflib
import hashlib
import re
import unicodedata


# --- sources ---------------------------------------------------------------
# Two recorders run in parallel by the owner's choice (tl;dv primary, Gemini as
# the fallback that needs no new permissions), so the same meeting routinely
# arrives twice and must collapse to one row. 'manual' is the escape hatch for
# a meeting neither recorder caught.
SOURCES = ("tldv", "gemini", "manual")
SOURCE_RANK = {"tldv": 0, "gemini": 1, "manual": 2}  # lower wins on conflict

CATEGORIES = ("labs_os", "business", "decision")
CATEGORY_LABELS = {
    "labs_os": "Labs OS build",
    "business": "Business op",
    "decision": "Decision needed",
}

# 'already_built' is not a lifecycle stage the team moves an item through, it is
# a verdict the extractor reaches by checking the item against the live system
# inventory. It exists because on 2026-08-16 three of four action items from a
# call were already shipped and nobody in the room knew.
ITEM_STATUSES = ("open", "in_progress", "done", "dropped", "already_built")
OPEN_STATUSES = ("open", "in_progress")


# --- people ----------------------------------------------------------------
# Auto-transcription mangles every name in this company. Treating "Sheezan" and
# "Schezan" as two people silently splits one person's workload across two
# owners and makes the shared board wrong in a way nobody would think to check.
PEOPLE = {
    "schezan":      {"label": "Schezan", "role": "Owner / automation"},
    "mohammad_kazi": {"label": "Mohammad Kazi", "role": "Operations"},
    "abd_hannan":   {"label": "Abd Hannan", "role": "Team"},
    "dev":          {"label": "Dev", "role": "External developer"},
    "agent":        {"label": "AI agent", "role": "External build agent"},
}
ALIASES = {
    "schezan": "schezan", "sheezan": "schezan", "shezan": "schezan",
    "sezan": "schezan", "shehzan": "schezan", "owner": "schezan",
    "mohammad kazi": "mohammad_kazi", "mohammed kazi": "mohammad_kazi",
    "muhammad kazi": "mohammad_kazi", "mohd kazi": "mohammad_kazi",
    "kazi": "mohammad_kazi",
    "abd hannan": "abd_hannan", "abdul hannan": "abd_hannan",
    "abd hannaan": "abd_hannan", "hannan": "abd_hannan",
    "dev": "dev", "developer": "dev",
}


# Words that appear where a name should be but are not a person. Left
# unhandled these render as an owner called "Timelabs", which reads like a
# real assignment and hides that the item is nobody's.
NOT_A_PERSON = {
    "timelabs", "timelabs co", "team", "everyone", "all", "we", "us", "our",
    "company", "someone", "somebody", "anyone", "tbd", "na", "n a", "none",
    "everybody", "the team", "both", "all of us",
}


def normalise_person(raw):
    """Map a transcribed name to a canonical key, or ``None`` if unrecognised.

    Returning None rather than guessing is deliberate: an item parked on
    'unassigned' is visibly nobody's, whereas an item wrongly pinned on a real
    person looks handled and never gets chased. The Aug 12 call produced an
    owner literally named "Keep", which is a mangled word, not a colleague.
    """
    if not raw:
        return None
    s = unicodedata.normalize("NFKD", str(raw)).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z ]+", " ", s.lower())
    s = re.sub(r"\s+", " ", s).strip()
    if not s or s in NOT_A_PERSON:
        return None
    if s in ALIASES:
        return ALIASES[s]
    # A first name on its own is common in notes ("Kazi to build the sheet").
    for alias, key in ALIASES.items():
        if s == alias.split()[0] and len(alias.split()) > 1:
            return key
    # Last resort: close spelling, but only for a single token, and only when
    # exactly one candidate is close. Two near-matches means guessing.
    near = difflib.get_close_matches(s, list(ALIASES), n=2, cutoff=0.86)
    if len(near) == 1:
        return ALIASES[near[0]]
    return None


def person_label(key):
    return PEOPLE.get(key, {}).get("label", "Unassigned")


# --- meeting identity ------------------------------------------------------
_TITLE_NOISE = re.compile(
    r"\b(notes? by gemini|meeting notes|transcript|recording|tl;?dv|"
    r"google meet|zoom|call|meeting|summary|\d{1,2}[:.]\d{2}\s*(am|pm)?)\b",
    re.I,
)


def clean_title(title):
    """Strip recorder boilerplate so two recorders' titles can be compared."""
    t = _TITLE_NOISE.sub(" ", str(title or ""))
    t = re.sub(r"[-–—_/|]+", " ", t)
    t = re.sub(r"[^\w\s]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip().lower()
    return t


def same_meeting(a_started, a_title, b_started, b_title, window_minutes=90):
    """True when two source records describe one meeting.

    Time is the strong signal and title the weak one: tl;dv and Gemini name the
    same call differently ("Notes by Gemini - Meeting started" vs the calendar
    subject), but they cannot disagree by much about when it happened. Titles
    only have to agree when the start times are far apart within the window.
    """
    if a_started is None or b_started is None:
        return False
    gap = abs((a_started - b_started).total_seconds()) / 60.0
    if gap > window_minutes:
        return False
    if gap <= 15:
        return True
    ta, tb = clean_title(a_title), clean_title(b_title)
    if not ta or not tb:
        return False
    return difflib.SequenceMatcher(None, ta, tb).ratio() >= 0.6


def meeting_bucket(started):
    """Stable coarse key for indexing candidate matches without an O(n^2) scan."""
    if started is None:
        return "unknown"
    return started.strftime("%Y-%m-%d")


# --- item identity ---------------------------------------------------------
_STOP = {
    "the", "a", "an", "to", "for", "of", "and", "on", "in", "we", "our", "is",
    "be", "should", "need", "needs", "needed", "please", "can", "will", "make",
    "add", "get", "this", "that", "it", "with", "by", "from", "up", "at",
    # Generic action verbs and filler. These carry no subject matter, and
    # leaving them in makes every "fix X" look like every other "fix Y".
    "fix", "fixed", "update", "updated", "check", "confirm", "also", "new",
    "still", "again", "do", "done", "use", "using", "via", "per", "all", "any",
    "not", "but", "so", "out", "into", "his", "her", "their", "them",
}


def stem(word):
    """Crudest possible singulariser, applied to both sides of every compare.

    Without it "add PDF upload for shipping labels" does not match the route
    ``/outbound/label/upload`` — one shared word instead of two, so a feature
    that has been live for days reads as new work. Precision matters less than
    symmetry here: "status" becoming "statu" is harmless as long as it happens
    identically everywhere.
    """
    w = word
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def content_words(title):
    """The subject-matter words of an item title, stopwords stripped, stemmed."""
    s = unicodedata.normalize("NFKD", str(title or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]+", " ", s.lower())
    words = {stem(w) for w in s.split() if w not in _STOP and len(w) > 2}
    if not words:  # a title made entirely of stopwords still needs an identity
        words = {stem(w) for w in s.split() if w}
    return words


def item_fingerprint(title):
    """Exact-match key. Fast bucket for identical restatements only."""
    key = " ".join(sorted(content_words(title))[:8])
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def item_similarity(a, b):
    """Overlap coefficient over content words, 0..1.

    Overlap rather than Jaccard because the same item gets restated at
    different lengths across meetings — "category dropdown" one week, "category
    dropdown still broken on mobile" the next. Jaccard punishes the added words
    and scores that pair 0.4; overlap correctly reads the short title as
    contained in the long one.
    """
    wa, wb = content_words(a), content_words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / min(len(wa), len(wb))


def is_repeat(a, b, threshold=0.6):
    """Whether two item titles are the same item raised twice.

    The two-shared-word floor guards the degenerate case: a one-word title is
    trivially "contained" in any longer title sharing that word, which would
    merge unrelated items the moment somebody wrote a terse note.
    """
    wa, wb = content_words(a), content_words(b)
    shared = len(wa & wb)
    if shared < 2 and not (shared == 1 and wa == wb):
        return False
    return item_similarity(a, b) >= threshold


# --- priority --------------------------------------------------------------
URGENT_HINTS = re.compile(
    r"\b(urgent|asap|today|blocked|blocker|broken|down|failing|expired?|"
    r"negative|overdue|customer waiting|losing|bottleneck)\b", re.I)

# Money and customers outrank internal polish. These are ordered by how much a
# day of delay costs, not by how interesting the work is.
CATEGORY_WEIGHT = {"decision": 6, "business": 5, "labs_os": 3}


def priority_score(item, now=None):
    """Rank an open item. Higher is more urgent.

    ``item`` is a dict with: title, category, status, repeat_count, first_seen
    (date), last_seen (date), owner, blocked (bool), evidence (str).
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    if item.get("status") in ("done", "dropped", "already_built"):
        return 0.0

    score = 0.0

    # Repeats dominate. Something said twice was not actioned after the first
    # time, which is a process failure the board exists to make visible.
    repeats = max(1, int(item.get("repeat_count") or 1))
    score += 14.0 * (repeats - 1)

    score += CATEGORY_WEIGHT.get(item.get("category"), 3)

    text = f"{item.get('title', '')} {item.get('evidence', '')}"
    if URGENT_HINTS.search(text):
        score += 9.0

    # Age of the *first* sighting, not the last: an item re-raised weekly is not
    # fresh just because it was mentioned yesterday.
    first = item.get("first_seen")
    if isinstance(first, dt.datetime):
        if first.tzinfo is None:
            first = first.replace(tzinfo=dt.timezone.utc)
        days = max(0.0, (now - first).total_seconds() / 86400.0)
        score += min(12.0, days * 0.6)

    if item.get("blocked"):
        score += 4.0
    if not item.get("owner"):
        score += 3.0  # nobody owns it, so nobody is going to do it

    return round(score, 2)


def priority_band(score):
    if score >= 25:
        return "urgent"
    if score >= 14:
        return "high"
    if score >= 7:
        return "medium"
    return "low"


# --- coverage --------------------------------------------------------------
# A calendar event is only expected to produce notes when it plausibly was a
# meeting: it has a conferencing link or more than one attendee. Otherwise every
# solo focus block on the calendar would report as a missed recording and the
# alert would be ignored inside a week.
def looks_like_meeting(event):
    if event.get("cancelled"):
        return False
    if event.get("conference_link"):
        return True
    return int(event.get("attendee_count") or 0) > 1


def coverage_gaps(events, meetings, window_minutes=90, grace_hours=3):
    """Calendar events that finished but produced no notes from any source.

    This is the half of the system that cannot be built from the notes
    themselves: an unrecorded meeting leaves no trace to ingest, so the only way
    to notice it is to compare against what was supposed to happen. ``grace``
    keeps a call that ended ten minutes ago from being reported before tl;dv has
    finished processing it.
    """
    now = dt.datetime.now(dt.timezone.utc)
    gaps = []
    for ev in events:
        if not looks_like_meeting(ev):
            continue
        started = ev.get("started_at")
        if not isinstance(started, dt.datetime):
            continue
        if started.tzinfo is None:
            started = started.replace(tzinfo=dt.timezone.utc)
        ended = ev.get("ended_at") or started + dt.timedelta(minutes=30)
        if ended.tzinfo is None:
            ended = ended.replace(tzinfo=dt.timezone.utc)
        if (now - ended).total_seconds() < grace_hours * 3600:
            continue
        matched = any(
            same_meeting(started, ev.get("title"),
                         m.get("started_at"), m.get("title"), window_minutes)
            for m in meetings
        )
        if not matched:
            gaps.append({
                "event_id": ev.get("event_id"),
                "title": ev.get("title") or "(untitled)",
                "started_at": started,
                "attendee_count": ev.get("attendee_count") or 0,
            })
    gaps.sort(key=lambda g: g["started_at"], reverse=True)
    return gaps
