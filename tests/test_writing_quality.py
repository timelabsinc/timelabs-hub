import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import writing_quality


ROOT = pathlib.Path(__file__).resolve().parents[1]


class WritingQualityTests(unittest.TestCase):
    def test_prompt_is_channel_specific(self):
        reddit = writing_quality.prompt_brief("reddit")
        instagram = writing_quality.prompt_brief("instagram")
        self.assertIn("useful participant", reddit)
        self.assertIn("image cannot show", instagram)
        self.assertNotEqual(reddit, instagram)

    def test_every_creator_channel_has_native_guidance(self):
        channels = (
            "reddit", "instagram", "linkedin", "meta_ad", "whatsapp",
            "sales", "email", "blog", "youtube", "product", "founder",
        )
        for channel in channels:
            with self.subTest(channel=channel):
                prompt = writing_quality.prompt_brief(channel)
                self.assertIn("Channel rule:", prompt)
                self.assertNotIn("shortest native shape", prompt)

    def test_latest_feedback_becomes_a_hard_revision_constraint(self):
        prompt = writing_quality.prompt_brief("whatsapp")
        self.assertIn("latest explicit user correction overrides", prompt)
        self.assertIn("criticized phrase, premise, structure or angle as rejected", prompt)
        self.assertIn("Do not mistake a complaint about wording", prompt)
        self.assertIn("remove every contradiction", prompt)
        standard = (ROOT / "docs/human-writing-standard.md").read_text(encoding="utf-8")
        self.assertIn("five-part revision ledger", standard)
        self.assertIn("Treat criticism as criticism", standard)
        self.assertIn("Does any rejected phrase, premise or structure remain?", standard)

    def test_whatsapp_introduces_links_without_inventing_the_entry_source(self):
        prompt = writing_quality.prompt_brief("whatsapp")
        self.assertIn("identify what it is and why it is relevant", prompt)
        self.assertIn("Do not assume where the person came from", prompt)

    def test_residue_and_vague_sources_block(self):
        text = "Here is a polished version. Studies show this is better."
        codes = {flag["code"] for flag in writing_quality.lint(text)}
        self.assertIn("residue.polished_version", codes)
        self.assertIn("claim.vague_source", codes)
        self.assertEqual(len(writing_quality.blocking_problems(text)), 2)

    def test_phrase_is_review_by_default_and_strict_for_reddit(self):
        text = "This is not just a watch but a testament to craft."
        self.assertEqual(writing_quality.blocking_problems(text), [])
        strict = writing_quality.blocking_problems(text, "reddit", include_phrases=True)
        self.assertTrue(any(item.startswith("structure.parallelism") for item in strict))
        self.assertTrue(any(item.startswith("phrase.inflated.testament") for item in strict))

    def test_single_question_is_not_a_rule_of_three(self):
        flags = writing_quality.lint("Would you keep the silver hands?")
        self.assertFalse(any(flag["code"].startswith("structure.rule_of_three") for flag in flags))

    def test_free_form_content_requests_are_routed(self):
        cases = {
            "Write an Instagram caption for these photos": "instagram",
            "Draft a WhatsApp sales message for this buyer": "sales",
            "Create a Reddit showcase post": "reddit",
            "Rewrite this customer email": "email",
            "Make this shorter without changing the facts": "general",
            "Adapt the approved copy for another channel": "general",
            "What were sales yesterday?": None,
        }
        for request, expected in cases.items():
            with self.subTest(request=request):
                self.assertEqual(writing_quality.infer_channel(request), expected)


class HumanizerRuleTests(unittest.TestCase):
    """Families added from blader/humanizer v2.9.1 (docs/humanizer-skill.md)."""

    def test_new_families_are_detected(self):
        cases = {
            "The workshop serves as a hub for collectors.": "phrase.copula.serves",
            "It was rebuilt, highlighting the owner's care.": "phrase.participle.tackon",
            "The case is nestled in the heart of the city.": "phrase.promo.heart_of",
            "In order to fit the dial we filed the ring.": "phrase.filler.in_order_to",
            "It could potentially work on a smaller case.": "phrase.hedge.stack",
            "Let's dive into the movement swap.": "phrase.signpost.lets",
            "The real question is whether the crystal seats.": "phrase.authority.real_question",
            "Symmetry is the language of trust.": "phrase.aphorism.x_of_y",
            "Here's the thing. The bezel was wrong.": "intro.rhetorical_opener",
            "The report is high-quality and shipped late.": "phrase.hyphen.predicate",
            "The options come from the item, no guessing.": "structure.tailing_negation",
            "Despite these challenges the shop kept going.": "structure.challenges_section",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                codes = {flag["code"] for flag in writing_quality.lint(text)}
                self.assertIn(expected, codes)

    def test_chatbot_residue_and_speculation_block(self):
        for text in ("Of course! The dial is brushed steel.",
                     "Would you like me to expand on the movement?",
                     "She likely grew up near the coast.",
                     "As of my last training update the shop was open."):
            with self.subTest(text=text):
                self.assertTrue(writing_quality.blocking_problems(text),
                                f"expected a blocking flag for {text!r}")

    def test_narration_openers_found_in_a_live_pass_are_blocked(self):
        """Both of these came out of a real humanise call, not a fixture.

        The original residue rule named four adjectives and two nouns; the model
        opened with "Here's the rewritten text:" and sailed through.
        """
        for text in ("Here's the rewritten text:\n\nThe dial is brushed steel.",
                     "Here is your final copy: it ships Tuesday.",
                     "Here is the polished version: the case is 40mm."):
            with self.subTest(text=text):
                self.assertIn("residue.polished_version",
                              {f["code"] for f in writing_quality.lint(text)})

    def test_stacked_tailing_negation_needs_no_word_list(self):
        flags = writing_quality.lint("It is hand built, no shortcuts, no fluff.")
        self.assertIn("structure.tailing_negation", {f["code"] for f in flags})

    def test_new_rules_never_became_reddit_publication_blockers(self):
        """HUMANIZER_RULES must stay out of TELL_PATTERNS.

        reddit_clean.verify() fails a draft on any tell, so a rule that lands in
        PHRASE_RULES silently becomes a hard gate. These families fire on good
        prose too and must not stop a draft from shipping.
        """
        phrase_patterns = {rule.pattern for rule in writing_quality.PHRASE_RULES}
        self.assertEqual(set(writing_quality.TELL_PATTERNS), phrase_patterns)
        for rule in writing_quality.HUMANIZER_RULES:
            self.assertNotIn(rule.pattern, set(writing_quality.TELL_PATTERNS))
            self.assertEqual(rule.severity, "review")

    def test_format_excess_and_rhythm(self):
        emoji = writing_quality.lint("The build is done \U0001F680")
        self.assertIn("format.excess.emoji",
                      {flag["code"] for flag in emoji})

        bullets = writing_quality.lint(
            "- **Quality:** Inspected.\n- **Speed:** Fast.\n")
        self.assertIn("format.excess.bold_list",
                      {flag["code"] for flag in bullets})

        even = " ".join(["The movement was swapped and the dial was refitted."] * 8)
        self.assertIn("structure.uniform_rhythm",
                      {flag["code"] for flag in writing_quality.lint(even)})

        varied = ("The dial cracked. We refitted it with a spare from the parts "
                  "drawer, which took most of an afternoon and a lot of swearing. "
                  "It works. The crown still catches at the second position, so "
                  "that is the next job once the replacement stem arrives.")
        self.assertNotIn("structure.uniform_rhythm",
                         {flag["code"] for flag in writing_quality.lint(varied)})

    def test_short_copy_is_never_flagged_for_rhythm(self):
        self.assertIsNone(writing_quality._uniform_rhythm("Ships in nine days."))


class ClusterVerdictTests(unittest.TestCase):

    def test_isolated_flag_does_not_trigger_a_rewrite(self):
        level, _ = writing_quality.cluster_verdict(
            writing_quality.lint("In order to fit the dial we filed the ring."))
        self.assertEqual(level, "light")

    def test_a_cluster_reads_as_generated(self):
        text = ("Nestled in the heart of Chennai, the vibrant workshop stands as "
                "a testament to craft, serving as a pivotal hub.")
        level, _ = writing_quality.cluster_verdict(writing_quality.lint(text))
        self.assertEqual(level, "rewrite")

    def test_blocking_flag_reports_block_even_when_alone(self):
        level, _ = writing_quality.cluster_verdict(
            writing_quality.lint("Of course! The dial is steel."))
        self.assertEqual(level, "block")

    def test_clean_copy_is_clean(self):
        level, _ = writing_quality.cluster_verdict(
            writing_quality.lint("Movement is NH35. Case 40mm. Ships in nine days."))
        self.assertEqual(level, "clean")


class VoiceSampleTests(unittest.TestCase):

    def test_thin_corpus_returns_nothing(self):
        self.assertEqual(writing_quality.voice_sample(db_path="/nonexistent.db"), "")

    def test_floor_is_enforced(self):
        import sqlite3
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".db") as handle:
            conn = sqlite3.connect(handle.name)
            conn.execute("CREATE TABLE content_library "
                         "(id INTEGER PRIMARY KEY, body TEXT, approved INT)")
            conn.execute("INSERT INTO content_library (body, approved) VALUES (?, 1)",
                         ("word " * 500,))
            conn.commit()
            conn.close()
            self.assertTrue(writing_quality.voice_sample(db_path=handle.name))
            self.assertEqual(
                writing_quality.voice_sample(db_path=handle.name, floor=10 ** 6), "")

    def test_sample_is_capped(self):
        import sqlite3
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".db") as handle:
            conn = sqlite3.connect(handle.name)
            conn.execute("CREATE TABLE content_library "
                         "(id INTEGER PRIMARY KEY, body TEXT, approved INT)")
            conn.execute("INSERT INTO content_library (body, approved) VALUES (?, 1)",
                         ("x" * 50000,))
            conn.commit()
            conn.close()
            self.assertLessEqual(len(writing_quality.voice_sample(db_path=handle.name)),
                                 writing_quality.VOICE_SAMPLE_CAP)


class HumanizerBriefTests(unittest.TestCase):

    def test_reference_is_vendored_and_complete(self):
        brief = writing_quality.humanizer_brief()
        self.assertGreater(len(brief), 20000)
        self.assertIn("DETECTION GUIDANCE", brief)
        self.assertEqual(len(re.findall(r"\n### \d+\.", brief)), 33)

    def test_reference_locks_output_to_embedded_mode(self):
        """Upstream's default mode returns draft + audit bullets + rewrite.

        reddit_draft parses a bare TITLE:/BODY: reply, so the multi-part shape
        would break the pipeline.
        """
        brief = writing_quality.humanizer_brief()
        self.assertIn("Output only the final rewritten text", brief)
        self.assertNotIn("## Invocation Modes", brief)


if __name__ == "__main__":
    unittest.main()
