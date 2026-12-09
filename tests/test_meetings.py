#!/usr/bin/env python3
"""Meeting intake: identity, dedupe, ranking, coverage, and what the public
board is allowed to say.

The share surface tests are the ones worth keeping honest — that URL needs no
login, so a field leaking into it is a disclosure, not a cosmetic bug.
"""
import datetime as dt
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, "/root/ops-dashboard")
import meeting_lib
import meeting_intake
import meetings as meetings_mod


UTC = dt.timezone.utc


def at(y, m, d, hh=12, mm=0):
    return dt.datetime(y, m, d, hh, mm, tzinfo=UTC)


class PeopleTests(unittest.TestCase):
    def test_transcription_variants_collapse_to_one_person(self):
        for raw in ("Schezan", "Sheezan", "sheezan", "SHEZAN", "Shehzan", "owner"):
            self.assertEqual(meeting_lib.normalise_person(raw), "schezan", raw)

    def test_first_name_alone_resolves(self):
        self.assertEqual(meeting_lib.normalise_person("Kazi"), "mohammad_kazi")
        self.assertEqual(meeting_lib.normalise_person("Hannan"), "abd_hannan")

    def test_a_mangled_word_is_not_invented_into_a_person(self):
        # The Aug 12 call produced an owner literally named "Keep".
        for raw in ("Keep", "", None, "the team", "asap"):
            self.assertIsNone(meeting_lib.normalise_person(raw), raw)


class MeetingIdentityTests(unittest.TestCase):
    def test_two_recorders_of_one_call_collapse(self):
        self.assertTrue(meeting_lib.same_meeting(
            at(2026, 8, 16, 17, 0), "Notes by Gemini - Meeting started",
            at(2026, 8, 16, 17, 4), "Timelabs weekly sync"))

    def test_distant_meetings_stay_separate(self):
        self.assertFalse(meeting_lib.same_meeting(
            at(2026, 8, 16, 9, 0), "Standup",
            at(2026, 8, 16, 17, 0), "Supplier call"))

    def test_same_window_needs_title_agreement_when_hours_apart(self):
        self.assertFalse(meeting_lib.same_meeting(
            at(2026, 8, 16, 12, 0), "Supplier pricing",
            at(2026, 8, 16, 13, 15), "Instagram creative review"))


class RepeatTests(unittest.TestCase):
    def test_restatements_of_one_complaint_are_one_item(self):
        self.assertTrue(meeting_lib.is_repeat(
            "fix the category dropdown", "category dropdown still broken"))
        self.assertTrue(meeting_lib.is_repeat(
            "mobile left-right scroll glitch", "scroll glitch on mobile"))

    def test_plural_and_singular_match(self):
        self.assertTrue(meeting_lib.is_repeat(
            "upload shipping labels", "shipping label upload"))

    def test_unrelated_items_do_not_merge(self):
        self.assertFalse(meeting_lib.is_repeat(
            "fix the category dropdown", "fix the mobile scroll"))
        self.assertFalse(meeting_lib.is_repeat(
            "build order tracking sheet", "create instagram creative"))

    def test_one_shared_word_is_not_enough(self):
        # Guards the degenerate containment case a terse note would trigger.
        self.assertFalse(meeting_lib.is_repeat("instagram", "instagram creative"))


class PriorityTests(unittest.TestCase):
    def base(self, **kw):
        item = {"title": "fix a thing", "category": "labs_os", "status": "open",
                "repeat_count": 1, "first_seen": at(2026, 8, 15),
                "owner": "schezan", "blocked": False, "evidence": ""}
        item.update(kw)
        return item

    def test_repeats_outrank_a_fresh_item(self):
        repeated = meeting_lib.priority_score(self.base(repeat_count=3))
        fresh = meeting_lib.priority_score(self.base(repeat_count=1))
        self.assertGreater(repeated, fresh)

    def test_closed_items_score_zero(self):
        for status in ("done", "dropped", "already_built"):
            self.assertEqual(
                meeting_lib.priority_score(self.base(status=status)), 0.0)

    def test_unowned_items_are_pushed_up(self):
        self.assertGreater(meeting_lib.priority_score(self.base(owner=None)),
                           meeting_lib.priority_score(self.base()))

    def test_urgency_words_are_read_from_evidence_too(self):
        self.assertGreater(
            meeting_lib.priority_score(self.base(evidence="this is blocked")),
            meeting_lib.priority_score(self.base()))

    def test_bands_are_ordered(self):
        self.assertEqual(meeting_lib.priority_band(40), "urgent")
        self.assertEqual(meeting_lib.priority_band(3), "low")


class CoverageTests(unittest.TestCase):
    def event(self, **kw):
        base = {"event_id": "e1", "title": "Team sync",
                "started_at": dt.datetime.now(UTC) - dt.timedelta(days=1),
                "ended_at": dt.datetime.now(UTC) - dt.timedelta(days=1,
                                                                hours=-1),
                "attendee_count": 3, "conference_link": "abc", "cancelled": False}
        base.update(kw)
        return base

    def test_a_meeting_with_no_notes_is_reported(self):
        gaps = meeting_lib.coverage_gaps([self.event()], [])
        self.assertEqual(len(gaps), 1)

    def test_a_meeting_that_produced_notes_is_not_reported(self):
        ev = self.event()
        gaps = meeting_lib.coverage_gaps(
            [ev], [{"started_at": ev["started_at"], "title": "Team sync"}])
        self.assertEqual(gaps, [])

    def test_solo_calendar_blocks_are_not_meetings(self):
        gaps = meeting_lib.coverage_gaps(
            [self.event(attendee_count=1, conference_link="")], [])
        self.assertEqual(gaps, [])

    def test_a_call_that_just_ended_is_inside_the_grace_window(self):
        now = dt.datetime.now(UTC)
        gaps = meeting_lib.coverage_gaps(
            [self.event(started_at=now - dt.timedelta(minutes=40),
                        ended_at=now - dt.timedelta(minutes=5))], [])
        self.assertEqual(gaps, [])

    def test_cancelled_events_are_ignored(self):
        self.assertEqual(
            meeting_lib.coverage_gaps([self.event(cancelled=True)], []), [])


class DuplicateDetectionTests(unittest.TestCase):
    """The deterministic half of 'is this already built'."""

    INDEX = [
        ("route", "/outbound/label/upload", {"outbound", "label", "upload"}),
        ("commit", "2026-08-16 Add outbound fulfillment and Network 21 sheets",
         meeting_lib.content_words(
             "Add outbound fulfillment and Network 21 sheets")),
    ]

    def test_a_live_route_is_matched(self):
        hits = meeting_intake.coverage_hint(
            "Add PDF upload for shipping labels", self.INDEX)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["label"], "/outbound/label/upload")

    def test_genuinely_new_work_matches_nothing(self):
        self.assertEqual(meeting_intake.coverage_hint(
            "Decide the perfume line naming", self.INDEX), [])

    def test_routes_outrank_commit_subjects(self):
        hits = meeting_intake.coverage_hint(
            "outbound label upload fulfillment", self.INDEX)
        self.assertEqual(hits[0]["kind"], "route")


class ExtractionValidationTests(unittest.TestCase):
    def test_an_item_without_a_quote_is_dropped(self):
        items = meeting_intake._clean_items([
            {"title": "Do a thing", "evidence": "", "category": "labs_os"},
            {"title": "", "evidence": "he said so", "category": "labs_os"},
            {"title": "Real one", "evidence": "we must fix the dropdown",
             "category": "labs_os"},
        ])
        self.assertEqual([i["title"] for i in items], ["Real one"])

    def test_an_unknown_category_falls_back_rather_than_being_stored(self):
        items = meeting_intake._clean_items([
            {"title": "x", "evidence": "y", "category": "nonsense"}])
        self.assertEqual(items[0]["category"], "business")

    def test_owner_is_normalised_and_the_raw_text_kept(self):
        items = meeting_intake._clean_items([
            {"title": "x", "evidence": "y", "owner": "Sheezan"}])
        self.assertEqual(items[0]["owner"], "schezan")
        self.assertEqual(items[0]["owner_raw"], "Sheezan")

    def test_non_dict_entries_do_not_crash_the_run(self):
        self.assertEqual(meeting_intake._clean_items(
            ["nope", None, 42, {"title": "a", "evidence": "b"}]).__len__(), 1)

    def test_item_count_is_capped(self):
        many = [{"title": f"t{i}", "evidence": "e"} for i in range(200)]
        self.assertLessEqual(len(meeting_intake._clean_items(many)),
                             meeting_intake.MAX_ITEMS_PER_MEETING)


class ShareSurfaceTests(unittest.TestCase):
    """What an unauthenticated URL is allowed to contain."""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        meeting_intake.ensure_schema(self.conn)
        now = "2026-08-16 10:00:00"
        self.conn.execute(
            "INSERT INTO meetings (id, started_at, title, created_at)"
            " VALUES (1,?,?,?)", (now, "Team sync", now))
        self.conn.execute(
            "INSERT INTO meeting_items (meeting_id, title, detail, evidence,"
            " category, owner, status, blocked, fingerprint, repeat_count,"
            " first_seen, last_seen, score, band, created_at, updated_at)"
            " VALUES (1,?,?,?,?,?,'open',0,'fp',2,?,?,30,'urgent',?,?)",
            ("Fix the category dropdown", "still broken on mobile",
             "Rahul Sharma on 98765 43210 said the dropdown is broken",
             "labs_os", "schezan", now, now, now, now))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_public_json_carries_no_evidence_quote(self):
        data = meetings_mod.board_data(self.conn)
        payload = meetings_mod.render_share_json(data)
        blob = repr(payload)
        self.assertNotIn("Rahul", blob)
        self.assertNotIn("98765", blob)

    def test_public_html_carries_no_evidence_quote(self):
        data = meetings_mod.board_data(self.conn)
        html = meetings_mod.render_share_html(data)
        self.assertNotIn("Rahul", html)
        self.assertNotIn("98765", html)
        self.assertIn("Fix the category dropdown", html)

    def test_staff_html_does_show_the_quote(self):
        data = meetings_mod.board_data(self.conn)
        html = meetings_mod._sections(data, public=False)
        self.assertIn("Rahul", html)

    def test_markdown_renders_the_item(self):
        data = meetings_mod.board_data(self.conn)
        md = meetings_mod.render_share_markdown(data)
        self.assertIn("Fix the category dropdown", md)
        self.assertNotIn("98765", md)

    def test_token_is_reused_not_reminted(self):
        a = meetings_mod.share_token(self.conn)
        b = meetings_mod.share_token(self.conn)
        self.assertEqual(a, b)

    def test_revoked_and_garbage_tokens_are_refused(self):
        token = meetings_mod.share_token(self.conn)
        self.assertTrue(meetings_mod.token_valid(self.conn, token))
        self.conn.execute("UPDATE meeting_share SET revoked_at='now'")
        self.conn.commit()
        self.assertFalse(meetings_mod.token_valid(self.conn, token))
        for bad in ("", "short", "../../etc/passwd", None):
            self.assertFalse(meetings_mod.token_valid(self.conn, bad), bad)


class TitleTimestampTests(unittest.TestCase):
    """Two calls on one day must not collapse into one meeting."""

    def test_the_clock_in_a_gemini_title_is_read_and_converted_from_ist(self):
        got = meeting_intake.started_from_title(
            "Meeting started 2026/07/31 20:16 IST – Notes by Gemini")
        self.assertEqual(got, dt.datetime(2026, 7, 31, 14, 46, tzinfo=UTC))

    def test_two_calls_the_same_day_stay_apart(self):
        a = meeting_intake.started_from_title(
            "Meeting started 2026/07/31 17:16 IST – Notes by Gemini")
        b = meeting_intake.started_from_title(
            "Meeting started 2026/07/31 20:16 IST – Notes by Gemini")
        self.assertFalse(meeting_lib.same_meeting(a, "Notes by Gemini",
                                                  b, "Notes by Gemini"))

    def test_a_date_only_title_does_not_invent_a_clock(self):
        self.assertEqual(meeting_intake.started_from_title("Notes 2026-08-16"),
                         dt.datetime(2026, 8, 16, 0, 0, tzinfo=UTC))

    def test_a_title_with_no_date_returns_nothing(self):
        self.assertIsNone(meeting_intake.started_from_title("weekly sync"))


class NonPersonOwnerTests(unittest.TestCase):
    def test_the_company_name_is_not_an_owner(self):
        for raw in ("Timelabs", "timelabs co", "the team", "everyone", "TBD"):
            self.assertIsNone(meeting_lib.normalise_person(raw), raw)

    def test_a_real_unknown_name_stays_visible_as_unmapped(self):
        # "John" appeared in a real call. Returning None keeps him visible as
        # unassigned rather than being silently folded onto someone else.
        self.assertIsNone(meeting_lib.normalise_person("John"))


class TokenSlotTests(unittest.TestCase):
    """A second Google connection must not disturb the first."""

    def test_default_slot_is_the_original_shared_credential(self):
        import google_token_store as store
        self.assertEqual(store._paths(None),
                         (store.TOKEN_PATH, store.LOCK_PATH))

    def test_a_named_slot_uses_its_own_files(self):
        import google_token_store as store
        token_path, lock_path = store._paths("meetings")
        self.assertNotEqual(token_path, store.TOKEN_PATH)
        self.assertNotEqual(lock_path, store.LOCK_PATH)
        self.assertIn("meetings", token_path)

    def test_a_slot_name_cannot_escape_the_directory(self):
        import google_token_store as store
        for bad in ("../../etc/passwd", "a/b", "Meetings!", "x" * 40, " "):
            with self.assertRaises(ValueError, msg=bad):
                store._paths(bad)


class HealthTests(unittest.TestCase):
    def test_a_broken_source_makes_the_run_unhealthy(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        meeting_intake.ensure_schema(conn)
        original = meeting_intake.HEALTH_PATH
        meeting_intake.HEALTH_PATH = "/tmp/.meeting-health-test.json"
        try:
            good = meeting_intake.write_health(conn, "fine", source_errors=[])
            self.assertTrue(good["ok"])
            bad = meeting_intake.write_health(
                conn, "fetched 0", source_errors=["gmail: no permission"])
            self.assertFalse(bad["ok"])
            self.assertIn("gmail: no permission", bad["source_errors"])

            # A run that never touched the sources must not clear their
            # verdict. Treating "not tested" as "tested clean" is how a
            # partial run turns a broken reader green.
            partial = meeting_intake.write_health(
                conn, "relinked only", source_errors=None)
            self.assertFalse(partial["ok"])
            self.assertIn("gmail: no permission", partial["source_errors"])
        finally:
            meeting_intake.HEALTH_PATH = original
            conn.close()
            if os.path.exists("/tmp/.meeting-health-test.json"):
                os.remove("/tmp/.meeting-health-test.json")


if __name__ == "__main__":
    unittest.main()
