#!/usr/bin/env python3
"""Shared writing brief and editorial lint for TimeLabs content tools.

This module does not detect AI authorship. It flags patterns for editorial
review and blocks only residue or sourcing problems that should never ship.
Keep it stdlib-only: agent_chat_server imports adjacent content modules on the
system Python runtime.
"""
import os
import re
import sqlite3
from dataclasses import dataclass

# Ranges cover the pictographic blocks, dingbats, transport/symbols and the
# regional indicators. Deliberately excludes the ASCII range and the currency
# and degree signs reddit_clean.py already allows through.
EMOJI_PATTERN = (
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002190-\U000021FF"
    "\U00002300-\U000023FF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\U0000FE0F"
    "]"
)


@dataclass(frozen=True)
class Rule:
    code: str
    pattern: str
    message: str
    severity: str = "review"
    channels: tuple = ()


# These preserve the deterministic Reddit gate's existing behaviour while
# giving every content surface one source of truth. A phrase match is a signal
# to rewrite the sentence, never proof that a model wrote it.
PHRASE_RULES = (
    Rule("phrase.abstract.delve", r"\bdelv(e|es|ed|ing)\b", "replace abstract exploration with the actual action"),
    Rule("phrase.abstract.tapestry", r"\b(?:rich\s+)?tapestry\b", "name the concrete mix or history"),
    Rule("phrase.inflated.testament", r"\btestament to\b", "state what the evidence demonstrates"),
    Rule("phrase.promo.elevate", r"\belevat(e|es|ing|ed)\b", "name what improves and how"),
    Rule("phrase.promo.seamless", r"\bseamless(?:ly)?\b", "describe the transition or fit"),
    Rule("phrase.promo.robust", r"\brobust\b", "replace broad quality language with evidence"),
    Rule("phrase.promo.leverage", r"\bleverag(?:e|es|ed|ing)\b", "use an ordinary verb"),
    Rule("phrase.promo.unlock", r"\bunlock(?:s|ed|ing)?\b", "state the result directly"),
    Rule("phrase.promo.empower", r"\bempower(?:s|ed|ing)?\b", "state what the person can do"),
    Rule("phrase.promo.game_changer", r"\bgame[- ]chang(?:er|ing)\b", "prove the change or remove the claim"),
    Rule("phrase.abstract.navigate", r"\bnavigat(?:e|es|ed|ing) (?:the )?(?:complexities|landscape|world)\b", "name the actual constraint"),
    Rule("intro.generic.today", r"\bin today'?s (?:world|market|landscape|fast[- ]paced world)\b", "start with the event, fact or object"),
    Rule("phrase.transition.note", r"\bit'?s (?:worth|important to) not(?:e|ing)\b", "state the point without announcing it"),
    Rule("phrase.transition.that_said", r"\bthat said,", "use the actual contrast or delete the transition"),
    Rule("phrase.transition.moreover", r"\bmoreover,", "delete the essay transition"),
    Rule("phrase.transition.furthermore", r"\bfurthermore,", "delete the essay transition"),
    Rule("outro.generic.conclusion", r"\bin conclusion\b", "end on the natural next beat"),
    Rule("phrase.transition.end_of_day", r"\bat the end of the day\b", "state the decision directly"),
    Rule("phrase.abstract.when_it_comes", r"\bwhen it comes to\b", "begin with the specific subject"),
    Rule("structure.parallelism.not_just", r"\bnot just .{1,55}? but(?: also)?\b", "replace manufactured contrast with a fact"),
    Rule("structure.parallelism.isnt_just", r"\bisn'?t just .{1,55}? it'?s\b", "replace manufactured significance with a fact"),
    Rule("structure.parallelism.more_than", r"\bmore than just\b", "say what else it is and prove it"),
    Rule("intro.generic.whether", r"\bwhether you'?re\b", "address the actual reader or remove the audience sweep"),
    Rule("phrase.abstract.dive", r"\bdive (?:deep )?into\b", "start the subject directly"),
    Rule("phrase.promo.crafted", r"\bcrafted\b", "name the build work instead"),
    Rule("phrase.promo.meticulous", r"\bmeticulous(?:ly)?\b", "show the precise work instead"),
    Rule("phrase.inflated.stands", r"\bstands? as\b", "use is, has or a concrete verb"),
    Rule("phrase.promo.boasts", r"\bboasts?\b", "use has or name the feature"),
    Rule("phrase.abstract.core", r"\bat (?:its|the) core\b", "state the central fact directly"),
    Rule("phrase.abstract.realm", r"\bin the realm of\b", "name the subject directly"),
    Rule("phrase.inflated.underscores", r"\b(?:underscores?|highlights?) the (?:importance|need|significance)\b", "explain the consequence with evidence"),
    Rule("phrase.promo.blend", r"\b(?:perfect|seamless) (?:blend|fusion)\b", "name the two elements and their visible relationship"),
)

# Families below come from blader/humanizer v2.9.1 (MIT), vendored at
# docs/humanizer-skill.md. Section numbers refer to that reference.
#
# These live in their own tuple on purpose. TELL_PATTERNS is derived from
# PHRASE_RULES alone, and reddit_clean.verify() fails a draft on any tell, so
# anything added to PHRASE_RULES silently becomes a hard publication blocker.
# These are editorial signals, several of which fire on perfectly good prose
# (a genuine three-item list, one "in order to"), so they inform the editor and
# the rewrite prompt without gating publication. Promote one here only after
# deciding it should stop a draft from shipping.
HUMANIZER_RULES = (
    Rule("phrase.inflated.pivotal", r"\b(?:a |the )?(?:pivotal|crucial|vital|key|significant) (?:role|moment|turning point)\b", "state what actually changed"),
    Rule("phrase.inflated.marking", r"\bmark(?:ing|s|ed) a (?:pivotal|significant|major|key)\b", "give the date and the change"),
    Rule("phrase.inflated.broader", r"\breflect(?:s|ing|ed)? (?:a )?broader\b", "name the specific trend or cut the claim"),
    Rule("phrase.inflated.stage", r"\bsetting the stage for\b", "say what happened next"),
    Rule("phrase.inflated.indelible", r"\b(?:indelible mark|deeply rooted|enduring legacy)\b", "replace with the concrete outcome"),
    Rule("phrase.notability.coverage", r"\b(?:independent coverage|(?:local|regional|national) media outlets|active social media presence|a leading expert)\b", "name the source and what it said, or cut it"),
    Rule("phrase.participle.tackon", r",\s+(?:highlighting|underscoring|emphasizing|reflecting|symbolizing|showcasing|serving as|contributing to|cultivating|fostering|encompassing|ensuring|solidifying)\b", "end the sentence, the participle adds no fact"),
    Rule("phrase.promo.vibrant", r"\b(?:vibrant|breathtaking|stunning|must[- ]visit|renowned|nestled|groundbreaking)\b", "replace the adjective with the observable detail"),
    Rule("phrase.promo.heart_of", r"\bin the heart of\b", "give the actual location"),
    Rule("phrase.promo.commitment", r"\bcommitment to (?:excellence|quality|innovation|sustainability)\b", "show the decision that proves it"),
    Rule("phrase.promo.exemplifies", r"\bexemplif(?:y|ies|ied)\b", "state the example directly"),
    Rule("claim.vague_attribution", r"\b(?:industry reports|observers have (?:cited|noted)|experts argue|some critics argue|several (?:sources|publications))\b", "name the source or drop the claim"),
    Rule("structure.challenges_section", r"\b(?:despite (?:its|these) challenges|faces (?:several|numerous) challenges|challenges and (?:legacy|future)|future (?:outlook|prospects))\b", "state the specific problem, skip the formula"),
    Rule("phrase.aivocab.stack", r"\b(?:interplay|intricate|intricacies|garner(?:s|ed|ing)?|align with|pivotal|showcase(?:s|d)?)\b", "use the ordinary word"),
    Rule("phrase.copula.serves", r"\b(?:serves?|serving) as (?:a|an|the)\b", "use is or has"),
    Rule("phrase.copula.features", r"\b(?:features?|offers?) (?:a|an|the) (?:range|variety|selection|array)\b", "list what it actually has"),
    # Two forms: a single stock tail, or the stacked ", no X, no Y." rhythm,
    # which is the stronger signal and does not depend on a word list.
    Rule("structure.tailing_negation", r",\s+no (?:guessing|wasted motion|surprises|fuss|nonsense|exceptions|shortcuts|fluff|filler)\b|,\s+no \w+,\s+no \w+", "write the clause out or cut it"),
    Rule("structure.rule_of_three.list", r"\b\w+(?:\s+\w+){0,2},\s+\w+(?:\s+\w+){0,2},\s+and\s+\w+(?:\s+\w+){0,2}\b(?=[.!?])", "three-item lists are a cadence habit, keep only what earns its place"),
    Rule("structure.false_range", r"\bfrom\s+\w+(?:\s+\w+){0,3}\s+to\s+\w+(?:\s+\w+){0,3},\s+from\b", "name the items, they are not a scale"),
    Rule("phrase.sycophantic.great", r"(?:^|\n)\s*(?:great|excellent|fantastic|good) (?:question|point)\b", "answer without the compliment"),
    Rule("phrase.filler.in_order_to", r"\bin order to\b", "use to"),
    Rule("phrase.filler.due_to_fact", r"\bdue to the fact that\b", "use because"),
    Rule("phrase.filler.point_in_time", r"\bat this point in time\b", "use now"),
    Rule("phrase.filler.ability_to", r"\bhas the ability to\b", "use can"),
    Rule("phrase.filler.in_the_event", r"\bin the event that\b", "use if"),
    Rule("phrase.hedge.stack", r"\b(?:could potentially|might possibly|may perhaps|it could be argued that|somewhat of a)\b", "make the claim or drop it"),
    Rule("outro.generic.exciting", r"\b(?:exciting times|step in the right direction|journey toward)\b", "end on the last concrete fact"),
    Rule("phrase.hyphen.predicate", r"\bis (?:high-quality|data-driven|cross-functional|end-to-end|real-time|long-term|client-facing)\b", "drop the hyphen after the noun"),
    Rule("phrase.authority.real_question", r"\b(?:the real question is|what really matters|the deeper issue|the heart of the matter)\b", "make the point without the fanfare"),
    Rule("phrase.authority.in_reality", r"\b(?:in reality|fundamentally),", "delete the framing"),
    Rule("phrase.signpost.lets", r"\blet'?s (?:dive in(?:to)?|explore|break (?:this|it) down|look at)\b", "do it instead of announcing it"),
    Rule("phrase.signpost.need_to_know", r"\b(?:here'?s what you need to know|without further ado|now let'?s)\b", "start with the content"),
    Rule("phrase.aphorism.x_of_y", r"\bis the (?:language|currency|architecture|backbone|foundation) of\b", "state the concrete claim underneath"),
    Rule("phrase.aphorism.becomes_trap", r"\bbecomes? a (?:trap|mirror|crutch)\b", "say what actually goes wrong"),
    Rule("intro.rhetorical_opener", r"(?:^|\n)\s*(?:honestly\?|look,|here'?s the thing|the thing is,|let'?s be honest|real talk)", "say the thing without the pause"),
    Rule("phrase.diff_anchored", r"\b(?:was (?:added|changed|updated) to replace|previously,? (?:this|the) (?:function|code|approach)|instead of the (?:old|previous) )\b", "describe what it is, not what changed"),
)

TELL_PATTERNS = tuple(rule.pattern for rule in PHRASE_RULES)

BLOCKING_RULES = (
    Rule("residue.ai_identity", r"\bas an ai(?: language model)?\b", "remove AI self-reference", "block"),
    Rule("residue.offer_more", r"\blet me know if you(?: would|'d) like\b", "remove assistant follow-up offer", "block"),
    # Widened after a live humanise pass opened with "Here's the rewritten
    # text:" and shipped it. The original list named four adjectives and two
    # nouns, and the model simply picked different ones.
    # Two alternatives on purpose. With a describing adjective the phrase is
    # narration regardless of punctuation ("Here is a polished version."). With
    # no adjective it needs the trailing colon, otherwise an ordinary sentence
    # like "here is the text you asked about" would block.
    Rule("residue.polished_version", r"\bhere(?:'s| is) (?:a |the |your )?(?:polished|revised|rewritten|reworked|humanized|humanised|updated|edited|cleaned[- ]up|final) (?:version|draft|text|copy|rewrite)\b|\bhere(?:'s| is) (?:a |the |your )?(?:version|draft|text|copy|rewrite)\s*:", "remove assistant narration", "block"),
    Rule("residue.below_is", r"\bbelow is (?:a |the )?(?:draft|post|caption|email|article|script)\b", "remove assistant narration", "block"),
    Rule("residue.placeholder", r"(?:\[(?:insert|add|your)[^\]\n]{0,50}\]|<(?:insert|company|name|link|detail)[^>\n]{0,40}>)", "replace or remove placeholder copy", "block"),
    Rule("claim.vague_source", r"\b(?:experts say|studies show|research (?:shows|suggests|indicates)|many believe|it is widely (?:known|believed))\b", "name and verify the source or remove the claim", "block"),
    # From blader/humanizer §20 and §21. These join the blocking set rather than
    # HUMANIZER_RULES because they are the same defect class the residue rules
    # already stop: chatbot correspondence pasted in as content, and a model
    # covering a missing source with invented filler. Neither has a legitimate
    # reading in published copy.
    Rule("residue.of_course", r"(?:of course!|certainly!|absolutely!|you'?re absolutely right)", "remove chatbot correspondence", "block"),
    Rule("residue.want_me_to", r"\b(?:would you like me to|want me to|should i continue|i hope this helps)\b", "remove chatbot correspondence", "block"),
    Rule("claim.speculative_gapfill", r"\b(?:maintains a low profile|keeps personal details private|prefers to stay out of the spotlight|likely (?:grew up|studied|began)|it is believed that)\b", "say what is not known, or cut the sentence", "block"),
    Rule("claim.cutoff_disclaimer", r"\b(?:as of my last (?:training )?update|up to my last training|while specific details (?:are|remain) (?:limited|scarce)|based on available information)\b", "remove the model disclaimer", "block"),
)

REVIEW_RULES = (
    Rule("intro.generic.imagine", r"(?:^|\n)\s*(?:imagine|picture this)\b", "open on the real scene, object or result"),
    Rule("intro.generic.wondered", r"(?:^|\n)\s*have you ever wondered\b", "answer directly unless a real answer is expected"),
    Rule("intro.generic.introducing", r"(?:^|\n)\s*introducing\b", "name what is new and why it was built"),
    Rule("intro.generic.thrilled", r"\bwe (?:are|'re) (?:thrilled|excited|delighted) to (?:announce|unveil|introduce)\b", "state the announcement and useful detail"),
    Rule("outro.generic.future", r"\bthe future (?:looks|is) bright\b", "end with the result, decision or next experiment"),
    Rule("outro.generic.only_time", r"\bonly time will tell\b", "state what will be tested or decided"),
    Rule("outro.generic.feedback", r"\blet (?:us|me) know what you think\b", "ask one specific question or end earlier"),
)

CHANNEL_GUIDANCE = {
    "reddit": (
        "Write as a useful participant, not a brand account performing expertise. "
        "Use the exact part, visible detail, failed attempt or build decision. Keep it short. "
        "No hashtags, sales CTA, feature dump or generic praise. End only with a question a builder would genuinely answer."
    ),
    "instagram": (
        "Choose one job for the caption: reveal a build choice, explain a component, answer an objection, "
        "show a before/after, tell a customer story or ask a precise preference. Add what the image cannot show. "
        "Do not stack luxury adjectives, emoji or generic DM calls."
    ),
    "linkedin": (
        "Start from a real decision, mistake, customer moment or number. Keep the specific detail that makes the story recognizable. "
        "Do not manufacture vulnerability, stack hooks, force a three-lesson structure or end with engagement bait."
    ),
    "meta_ad": (
        "Lead with one concrete buyer problem, proof point or product distinction. Match every claim to supplied evidence. "
        "No fake urgency, generic luxury language, invented social proof or pressure disguised as a call to action."
    ),
    "email": (
        "State the reason early, include only decision-relevant context, make one clear request and close naturally. "
        "Acknowledge the customer's actual issue before policy. Avoid formal filler and repeated summaries."
    ),
    "whatsapp": (
        "Use short natural turns, one request at a time and the customer's actual name/details. "
        "Do not turn a message into an email or hide the answer behind a long preamble. "
        "Before presenting a community, group, form or other link, identify what it is and why it is relevant. "
        "Do not assume where the person came from unless the trigger proves it."
    ),
    "sales": (
        "Answer the buyer's actual question first. Use only supplied price, availability, specification and delivery facts. "
        "Be helpful and confident without pressure, fake scarcity or a scripted close. Offer one clear next step."
    ),
    "blog": (
        "Answer the search question early. Use first-party measurements, build records, failures, photos and sources. "
        "Delete generic history, keyword-shaped padding and sections that exist only for length."
    ),
    "youtube": (
        "Write for breath and footage. Open on the object, conflict or result; mark what should be shown. "
        "Do not repeatedly preview or recap the video. End after the answer or next experiment."
    ),
    "product": (
        "Lead with the distinguishing build detail, then accurate movement, case, dial, size, finish and delivery facts. "
        "No luxury filler, unsupported superlatives, fake scarcity or factory-Seiko implication."
    ),
    "founder": (
        "Start from a real decision, mistake, customer moment or number. Keep the awkward specific detail. "
        "Avoid manufactured confession, stacked hooks, false vulnerability and a universal founder moral."
    ),
}

# blader/humanizer's DETECTION GUIDANCE, which this codebase had no equivalent
# of. Every regex hit used to read as a defect. Most of these patterns appear in
# clean human prose too, and an editor who does not know that will flatten good
# writing to satisfy the linter. Attached to the brief so the rewriter sees the
# limits at the same time as the rules.
FALSE_POSITIVES = (
    "Polish is not a tell. Professional or edited prose reads clean.",
    "Mixed casual and formal register usually means a technical or young writer, not a model.",
    "Dry prose is not AI prose. AI has specific tells, not general dullness.",
    "Formal vocabulary is fine. Only the specific overused set counts.",
    "Curly quotes alone mean nothing, most editors insert them automatically.",
    "A single em dash means nothing. Frequency and company are what count.",
    "One short emphatic sentence is a human habit. Only a run of them is staccato drama.",
    "One 'however' or 'additionally' is ordinary. Stacked transitions are the tell.",
    "'Honestly' or 'look' mid-sentence is ordinary speech, the tell is the theatrical opener.",
    "Unsourced claims prove nothing, most writing is unsourced.",
    "Never rewrite a watched phrase inside a quotation, title, proper name or example.",
)

HUMAN_SIGNALS = (
    "Specific, hard-to-fabricate detail: a real part number, an odd quote, an exact price.",
    "Mixed feelings and unresolved tension, rather than a clean take.",
    "Dated, era-bound references, slang and in-jokes tied to a year.",
    "Choices the writer could defend if asked why.",
    "Sentence length that genuinely varies.",
    "Real asides, parentheticals and self-corrections.",
)


def cluster_verdict(flags):
    """Density signal over lint() output. One tell is noise, several is a pattern.

    Returns (level, reason). Blocking flags are defects on their own and are
    reported as such regardless of how many other flags are present. The soft
    families are judged together, because that is how they actually read.
    """
    blocking = [f for f in flags if f["severity"] == "block"]
    if blocking:
        return "block", f"{len(blocking)} defect(s) that should never ship"
    families = {f["code"].split(".")[0] + "." + f["code"].split(".")[1]
                for f in flags if f["code"].count(".") >= 1}
    soft = len(flags)
    if soft >= 6 and len(families) >= 4:
        return "rewrite", f"{soft} tells across {len(families)} families, this reads as generated"
    if soft >= 3:
        return "review", f"{soft} tells, check whether they cluster in one passage"
    if soft:
        return "light", f"{soft} isolated flag(s), likely fine on their own"
    return "clean", "no flags"


BASE_BRIEF = (
    "TimeLabs human-writing standard: write from verified facts and one specific point of view. "
    "Choose one route and one job before drafting. Prefer ordinary verbs, concrete nouns and details unique to this item. "
    "Vary rhythm because the thought changes, not by formula. Do not inflate significance, restate the previous sentence, "
    "manufacture three-part cadence, use vague authority or add facts during a style rewrite. Match the native shape of the channel. "
    "End on the natural next action or unresolved detail, not a summary. After editing, compare every claim with the source and read it aloud."
)

REVISION_DISCIPLINE = (
    "Revision discipline: the latest explicit user correction overrides earlier instructions and every prior draft. "
    "Treat a criticized phrase, premise, structure or angle as rejected unless the user clearly asks you to develop it. "
    "Do not mistake a complaint about wording for a new creative direction. If the intended correction has two plausible meanings, "
    "ask one short clarifying question instead of choosing the more inventive interpretation. Before rewriting, silently identify the "
    "piece's job, must-keep facts, requested change, rejected ideas and unknowns. Rebuild from that ledger; do not defend the old draft, "
    "repeat the rejected idea in the explanation or smuggle it back into the copy. Then compare the replacement against the latest "
    "feedback and remove every contradiction before returning it. Give the replacement draft first and explain only what helps the decision."
)


def prompt_brief(channel="general", voice=None):
    """Return the concise standard content generators should receive up front.

    `voice` is an optional writing sample. Per blader/humanizer, a real sample
    outranks the style rules, because matching the author beats scrubbing tells.
    """
    key = (channel or "general").strip().lower()
    guidance = CHANNEL_GUIDANCE.get(key, "Use the shortest native shape that completes the reader's job.")
    parts = [BASE_BRIEF, REVISION_DISCIPLINE, "Channel rule: " + guidance]
    parts.append(
        "Do not over-correct. These are not tells on their own: "
        + " ".join(FALSE_POSITIVES)
    )
    parts.append(
        "Preserve these, they are what makes writing read as human: "
        + " ".join(HUMAN_SIGNALS)
    )
    if voice:
        parts.append(voice_instruction(voice))
    return "\n".join(parts)


def voice_instruction(voice):
    """The voice-sample paragraph on its own.

    Separate so a pass whose context already carries prompt_brief can add the
    sample without repeating the whole standard.
    """
    if not voice:
        return ""
    return (
        "Voice sample from previously approved copy. Match its sentence lengths, "
        "vocabulary and habits rather than a generic natural style. Where it "
        "conflicts with a style rule above, the sample wins. Do not copy its "
        "facts, only its voice:\n" + voice
    )


_HUMANIZER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "docs", "humanizer-skill.md")
_humanizer_cache = None


def humanizer_brief():
    """Full pattern reference, inlined into the humanise pass.

    Read from the vendored copy rather than the Hermes skills directory so the
    text is pinned in git. Labs OS calls Hermes with --ignore-rules, and a
    preloaded skill body does not reach a one-shot prompt regardless, so
    inlining is the only delivery path that works. Cached: this is ~30KB and the
    humanise pass runs per draft.
    """
    global _humanizer_cache
    if _humanizer_cache is None:
        try:
            with open(_HUMANIZER_PATH, encoding="utf-8") as handle:
                _humanizer_cache = handle.read()
        except OSError:
            # A missing reference must not take the pipeline down. The
            # deterministic gate still runs, and the pass still humanises from
            # the brief; it just loses the detailed pattern list.
            _humanizer_cache = ""
    return _humanizer_cache


VOICE_SAMPLE_FLOOR = 1500
VOICE_SAMPLE_CAP = 6000


def voice_sample(db_path=None, floor=VOICE_SAMPLE_FLOOR):
    """Assemble a voice sample from copy a person actually approved.

    Returns "" when there is not enough material. Calibrating on one paragraph
    is worse than not calibrating, so a thin corpus falls back to the default
    voice silently rather than teaching the model a sample of one.
    """
    path = db_path or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "data", "hermes.db")
    pieces = []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            for query in (
                    "SELECT body FROM content_library WHERE approved=1 "
                    "AND body IS NOT NULL ORDER BY id DESC LIMIT 20",
                    "SELECT body FROM reddit_posts WHERE status='posted' "
                    "AND body IS NOT NULL ORDER BY id DESC LIMIT 10",
            ):
                try:
                    pieces.extend(row[0] for row in conn.execute(query) if row[0])
                except sqlite3.Error:
                    continue
        finally:
            conn.close()
    except sqlite3.Error:
        return ""

    sample = "\n\n---\n\n".join(p.strip() for p in pieces if p and p.strip())
    if len(sample) < floor:
        return ""
    return sample[:VOICE_SAMPLE_CAP]


def infer_channel(request):
    """Best-effort routing for free-form content requests in Command.

    This only chooses editorial guidance. It grants no tool or publishing
    permission, and an unrecognized request safely falls back to general.
    """
    text = (request or "").strip().lower()
    if not re.search(
            r"\b(?:write|draft|rewrite|edit|shorten|lengthen|expand|adapt|humanize|"
            r"humanise|create|prepare|caption|copy|script|message|post|description|"
            r"reply|email|ad)\b|\bmake (?:this|it)\b", text):
        return None
    routes = (
        ("reddit", ("reddit", "subreddit")),
        ("sales", ("sales message", "sales reply", "sales dm", "buyer reply", "lead reply")),
        ("instagram", ("instagram", "reel caption", "story caption", "carousel caption")),
        ("linkedin", ("linkedin",)),
        ("meta_ad", ("meta ad", "facebook ad", "instagram ad", "paid ad")),
        ("whatsapp", ("whatsapp", "community message")),
        ("email", ("email", "newsletter")),
        ("youtube", ("youtube", "video script")),
        ("blog", ("blog", "article", "seo post")),
        ("product", ("product description", "pdp", "product page", "listing copy")),
        ("founder", ("founder post", "founder note")),
    )
    for channel, needles in routes:
        if any(needle in text for needle in needles):
            return channel
    if "caption" in text:
        return "instagram"
    if "ad copy" in text:
        return "meta_ad"
    return "general"


def lint(text, channel="general"):
    """Return structured editorial flags; matches are not authorship verdicts."""
    src = text or ""
    rules = BLOCKING_RULES + REVIEW_RULES + PHRASE_RULES + HUMANIZER_RULES
    flags = []
    for rule in rules:
        if rule.channels and channel not in rule.channels:
            continue
        match = re.search(rule.pattern, src, re.I | re.M)
        if match:
            flags.append({
                "code": rule.code,
                "severity": rule.severity,
                "match": match.group(0).strip()[:120],
                "message": rule.message,
            })

    questions = re.findall(r"[^?\n]{1,180}\?", src)
    if len(questions) >= 3:
        flags.append({
            "code": "structure.rule_of_three.questions",
            "severity": "review",
            "match": f"{len(questions)} questions",
            "message": "keep only questions the reader is genuinely expected to answer",
        })

    transitions = re.findall(
        r"(?:^|\n)\s*(?:Moreover|Furthermore|Additionally|In addition|Ultimately|Overall),?\b",
        src, re.I)
    if len(transitions) >= 2:
        flags.append({
            "code": "structure.transition_stack",
            "severity": "review",
            "match": f"{len(transitions)} paragraph transitions",
            "message": "replace essay scaffolding with the actual relationship between ideas",
        })

    flags.extend(_format_excess(src))
    rhythm = _uniform_rhythm(src)
    if rhythm:
        flags.append(rhythm)
    return flags


def _format_excess(src):
    """format.excess: emoji, bold-label bullets, title-case headings, bold runs.

    Documented in docs/human-writing-standard.md before it existed anywhere in
    code. Implements blader/humanizer §15 to §18.
    """
    found = []
    emoji = re.findall(EMOJI_PATTERN, src)
    if emoji:
        found.append(("emoji", f"{len(emoji)} emoji", "cut decorative emoji"))

    # The colon sits inside the bold as often as outside ("**Quality:**").
    bold_labels = re.findall(r"(?:^|\n)\s*[-*]\s+\*\*[^*\n]{1,60}\*\*\s*:|(?:^|\n)\s*[-*]\s+\*\*[^*\n]{1,60}:\s*\*\*", src)
    if len(bold_labels) >= 2:
        found.append(("bold_list", f"{len(bold_labels)} bold-label bullets",
                      "write it as prose, the labels carry no information"))

    bold_runs = re.findall(r"\*\*[^*\n]{1,80}\*\*", src)
    if len(bold_runs) >= 4:
        found.append(("boldface", f"{len(bold_runs)} bold spans",
                      "emphasis stops working when it is everywhere"))

    for heading in re.findall(r"(?:^|\n)#{1,6}\s+([^\n]{1,90})", src):
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]*", heading) if len(w) > 3]
        if len(words) >= 3 and all(w[0].isupper() for w in words):
            found.append(("title_case", heading.strip()[:60],
                          "sentence case, not Title Case"))
            break

    return [{"code": f"format.excess.{kind}", "severity": "review",
             "match": match, "message": message} for kind, match, message in found]


def _uniform_rhythm(src):
    """structure.uniform_rhythm: AI prose settles into an even mid-length cadence.

    Humans alternate hard. Flags only when there is enough text to judge and the
    spread of sentence lengths is genuinely narrow, so short copy and captions
    are never penalised for being short.
    """
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", src) if s.strip()]
    lengths = [len(s.split()) for s in sentences if len(s.split()) >= 3]
    if len(lengths) < 6:
        return None
    mean = sum(lengths) / len(lengths)
    if mean < 8:
        return None
    spread = (sum((n - mean) ** 2 for n in lengths) / len(lengths)) ** 0.5
    if spread / mean > 0.35 or max(lengths) - min(lengths) > 14:
        return None
    return {
        "code": "structure.uniform_rhythm",
        "severity": "review",
        "match": f"{len(lengths)} sentences averaging {mean:.0f} words",
        "message": "break the cadence, some sentences should be very short",
    }


def blocking_problems(text, channel="general", include_phrases=False):
    """Return human-readable failures for deterministic publication gates."""
    flags = lint(text, channel)
    selected = [f for f in flags if f["severity"] == "block"]
    if include_phrases:
        selected.extend(f for f in flags if f["code"].startswith(("phrase.", "structure.parallelism")))
    return [f"{flag['code']}: {flag['match']}" for flag in selected]
