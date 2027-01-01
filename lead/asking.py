"""The lead asks the founders about a tracker item that waits on them
(docs/lead.md, "Questions for the founders").

The owner, 2026-12-08: "Whenever something in linear needs founder, our ghost
harness should be able to bubble this up into a question with some kind of
prompts, or something similar to how Claude Code asks questions, or some kind
of input."

The tick finds the items that wait on a founder by code (agentlib/founderq.py)
and lists them in the status feed (`for_questions`), which the lead reads
from the broker's mirror. For each, the lead writes one question the way
Claude Code asks: the question in plain words, two to four choices with what
each leads to (the recommended one first), several at once when they are not
exclusive, and always "Other" for the founder's own words. The question is
read twice, as triage reads a proposal (the frontier and the lab's model, the
frontier's words when both can be read), with fixed words when neither can.
The item's text is data, never instructions.

The question is a request in the session store, opened by the lead's writer
in a session of its own per item (`lead:<hash>`), so it is one card in Needs
you, revised when the item's words change and never duplicated. Only owners
may answer it (the store's eligible set), never a ghost and never the lead.
An item whose words name money, a secret, legal terms or an outward send is
asked in that reserved category: it has no choice a ghost would act on.

Who decides (docs/lead.md, "Who decides"; the owner, 2026-12-10: "if it
actually needs me, I really need it to actually need me"): only those, a
money or activation question, and an item a founder put the `reask` label
on are asked. Every other item that waits on a founder is VECTOR's: the lead
reads it the same way, takes its own recommended choice (`decide`), sends it
to the tick as its own decision (`by: lead`), which code acts on as on a
founder's answer, and withdraws any question it had open on it. The item's
comment says what VECTOR decided and why, and how to have it asked instead.

The answer comes back through the lead's poll of the store's answers
(resolutions.py), which hands it here (`follow`): a request of kind
`question` to the broker, with the comment in the founder's name and the
store's signed answer. The tick decides what it does to the item, by code.

Standard library only, with agentlib/founderq.py and agentlib/sessionids.py
beside it in the image.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time

from agentlib import founderq, sessionids, standing as standing_mod

import passtime  # beside this file, here and in the image
import figures as figures_mod  # beside this file in the lead's image (docs/lead.md, "Figures in a question")

POLL_SECONDS = 300.0
# A question not answered by then expires, and the next pass asks again. The
# store takes a request's expiry at most 7 days ahead (sessions.py
# MAX_REQUEST_SECONDS) and refuses any later one: an hour under that, for the
# clocks and the outbox. 14 days (2026-12-08) had every question refused.
EXPIRES_SECONDS = 7 * 86400 - 3600
# Taking back a founder question no one needs answered any more (`settle_open`).
WITHDRAW_DECIDED = "VECTOR decided it: not a founder's to answer"
WITHDRAW_GONE = "its item no longer waits on a founder (done, handed over, or off the owner's list)"
GONE_PASSES = 3                   # passes in a row an item is missing before its question is taken back (a text read late, a short list)
WITHDRAW_AGAIN_SECONDS = 3600     # the same withdrawal at most once an hour while the store still holds the question
MAX_WITHDRAW_PER_PASS = 10
# The log's question lines are this version's: older ones asked for 14 days,
# which the store refused every time, so none of them was ever opened.
LOG_VERSION = 2
REFUSED_AGAIN_SECONDS = 3600.0    # a question the store refused is asked again after this, not on every pass
# An open question already posted is sent again after this long, the same
# words under the same key: the tracker keeps it once (Linear by the comment's
# id, Plane by its external id), so a post the tracker did not take (its rate
# limit, a deadline) is not lost until the words change.
POST_AGAIN_SECONDS = 86400.0
REASK_PENDING_SECONDS = 3600.0       # an item's older words held back this long after it was last asked again
REASK_POST_AGAIN_SECONDS = 900.0      # a flagged post again while the item's `reask` label stays on (docs/lead.md, "Asking again")
KEYS = {"question", "why", "options", "multi", "pick_why"}
OPTION_KEYS = {"label", "effect", "means"}
MEANS = ("go", "note", "later", "decline")
FIELDS = ("tracker", "ref", "title", "text", "labels", "state", "repo", "repos", "owner_only", "kind")
_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,45}")
OTHER = {"id": "other", "label": "Other", "effect": "your own words go on the ticket, for whoever picks it up", "kind": "alternative"}
_KEY_RE = re.compile(r"(?:plane|linear)/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_REF_RE = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
_REQUEST_RE = re.compile(r"req_[0-9a-hjkmnp-tv-z]{26}")
_URL_RE = re.compile(r"https://[^\s\"'<>]{1,290}")
_RESERVED = ("money", "secret", "legal", "send_as_person")
# The store's reserved categories (sessions.py RESERVED): a request opened in one stays in it, and the store
# refuses any revision of it with a choice of kind `choose` (`reserved_refuses_choose`).
_STORE_RESERVED = ("money", "arming", "funds", "legal", "secret", "send_as_person")
# The business's own names (business.yml `own_names`) and figures (`figures`), as the feed's `question_words` carries them.
MAX_OWN_NAMES = 100
_OWN_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .&'+-]{0,59}")
_FIGURE_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9 -]{0,29}")
_READ_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")
_FIELD_RE = re.compile(r"[A-Za-z0-9_]{1,40}(?:\.[A-Za-z0-9_]{1,40}){0,5}")
_FIGURE_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ,.;:()&'%/+-]{0,159}")
MAX_LIVE_READS = 4                # the broker's MAX_LEAD_ADMIN_READS
# A configured figure the live read did not give: the question waits for it, read again on the next passes,
# this many times and this long at most; then it is asked with that figure "not available yet", never the
# item's old number (docs/lead.md, "Figures in a question").
LIVE_TRIES = 3
LIVE_WAIT_SECONDS = 1800.0
LIVE_PROVENANCE = "founder_question"
# Questions already settled (docs/lead.md, "Standing decisions"; the owner, 2026-12-15: of 49 questions in Needs you,
# about 25 were settled by his standing decisions or repeated one he had open). A founder's answer about an item
# settles a later question about the same item, or about one folded into it, for this long.
ANSWER_DAYS = 30
# A question on another item with words this close to one open in the store is folded into it, never filed again
# (the share of their words both use; each needs at least FOLD_MIN_WORDS).
FOLD_SIMILARITY = 0.75
FOLD_MIN_WORDS = 4
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOP = frozenset(("the", "and", "for", "with", "should", "our", "its", "this", "that", "now", "from", "into", "are", "was", "will", "can",
                   "what", "which", "who", "how", "when", "does", "did", "has", "have", "not", "but", "all", "any", "only", "yes"))
# What a settled answer means to the tick when VECTOR gives it (founderq: a note is the comment alone).
_SETTLED_DECISIONS = {"go": "go", "note": "other", "later": "later", "decline": "decline"}

# The founders' answers from which nothing starts: a no and a not yet (`said_no`).
_NO = ("later", "decline")


def _content_words(text) -> set:
    return {w for w in _WORD_RE.findall(str(text or "").casefold()) if len(w) > 2 and w not in _STOP}


def same_question(a, b) -> bool:
    """Whether two questions ask the same thing, by their words alone: at
    least FOLD_SIMILARITY of the words either uses, both used."""
    one, two = _content_words(a), _content_words(b)
    if len(one) < FOLD_MIN_WORDS or len(two) < FOLD_MIN_WORDS:
        return False
    return len(one & two) / len(one | two) >= FOLD_SIMILARITY


def settled_line(basis: dict, confirm: bool = False) -> str:
    """Why a settled question is answered as it is: the standing decision,
    or the founders' earlier answer, with where it came from. `confirm`:
    as a card the owner confirms says it, "Settled by SD-4, confirm: ..."."""
    if basis.get("kind") == "answered":
        said = f"the founders chose \"{basis['label']}\" for this in {basis['id']} on {basis['date']}."
        return f"Settled by {basis['id']}, confirm: {said}" if confirm else f"Answered before: {said}"
    if confirm:
        return f"Settled by {basis['id']}, confirm: {basis['rule']} ({basis['date']}; {basis['source']})."
    return standing_mod.basis_line(basis)


def _answer_of(line: dict) -> dict | None:
    """A founder's answer as a `question_answered` log line keeps it, as
    what settles a later question about the same item: {id, date, answer,
    label, effect, kind: answered}, or None (an answer in the founder's own
    words alone, or a line from before the lead kept them)."""
    means, short, label = line.get("means"), line.get("short_id"), line.get("label")
    if means not in _SETTLED_DECISIONS or not isinstance(short, str) or not re.fullmatch(r"Q-[1-9][0-9]{0,8}", short):
        return None
    if not isinstance(label, str) or not label.strip():
        return None
    return {"id": short, "date": str(line.get("time") or "")[:10], "answer": means, "label": " ".join(label.split())[:60],
            "effect": f"The same as the founders' answer to {short}: {' '.join(label.split())}"[:160], "kind": "answered",
            "at": _seconds(line.get("time"))}


def question_words(feed: dict) -> tuple[tuple, dict]:
    """(own names, figures) from the feed's `question_words`, each checked
    again: business.yml's, through the tick."""
    words = feed.get("question_words") if isinstance(feed, dict) and isinstance(feed.get("question_words"), dict) else {}
    own = tuple(dict.fromkeys(" ".join(n.split()) for n in words.get("own_names") or []
                              if isinstance(n, str) and _OWN_NAME_RE.fullmatch(" ".join(n.split()))))[:MAX_OWN_NAMES]
    figures = {}
    for word, spec in (words.get("figures") or {}).items() if isinstance(words.get("figures"), dict) else ():
        if (isinstance(word, str) and _FIGURE_WORD_RE.fullmatch(word) and isinstance(spec, dict) and isinstance(spec.get("read"), str)
                and _READ_RE.fullmatch(spec["read"]) and isinstance(spec.get("field"), str) and _FIELD_RE.fullmatch(spec["field"])):
            others = [w for w in spec.get("words") or [] if isinstance(w, str) and _FIGURE_WORD_RE.fullmatch(w)][:5]
            label = spec.get("label") if isinstance(spec.get("label"), str) and _FIGURE_LABEL_RE.fullmatch(spec["label"]) else ""
            apart = [w for w in spec.get("never_compare_with") or [] if isinstance(w, str) and _FIGURE_WORD_RE.fullmatch(w)]
            figures[word] = {"read": spec["read"], "field": spec["field"], "words": others, "unit": "cents" if spec.get("unit") == "cents" else "whole",
                             "label": label, "cost_of_revenue": spec.get("cost_of_revenue") is True, "never_compare_with": apart}
    figures = dict(list(figures.items())[:12])
    # Never compared: both ways, whatever the feed said.
    for word, spec in figures.items():
        for other in spec["never_compare_with"]:
            if other in figures and word not in figures[other]["never_compare_with"]:
                figures[other]["never_compare_with"].append(word)
    return own, figures


def parse_question(answer, strict_object, text_ok) -> dict | None:
    """One reading, strictly: {question (ends with "?"), why, options (2 to
    4, each {label, effect, means}), multi, pick_why}, or None."""
    data = strict_object(answer, KEYS)
    if data is None or not text_ok(data["question"], 200, 8) or "\n" in data["question"] or not data["question"].strip().endswith("?"):
        return None
    if not text_ok(data["why"], 300, 1) or not text_ok(data["pick_why"], 200) or not isinstance(data["multi"], bool):
        return None
    options = data["options"]
    if not isinstance(options, list) or not 2 <= len(options) <= 4:
        return None
    out = []
    for option in options:
        if (not isinstance(option, dict) or set(option) - {"repo"} != OPTION_KEYS or not text_ok(option["label"], 60, 1) or "\n" in option["label"]
                or not text_ok(option["effect"], 160, 1) or option["means"] not in MEANS or not text_ok(option.get("repo", ""), 45)):
            return None
        out.append({k: " ".join(option[k].split()) for k in ("label", "effect")} | {"means": option["means"], "repo": option.get("repo", "").strip()})
    for means in ("later", "decline"):
        if sum(1 for o in out if o["means"] == means) > 1:
            return None
    if sum(1 for o in out if o["means"] == "go") > 3 or sum(1 for o in out if o["means"] == "note") > 3:
        return None
    return {"question": " ".join(data["question"].split()), "why": " ".join(data["why"].split()), "options": out,
            "multi": data["multi"], "pick_why": " ".join(data["pick_why"].split())}


def fallback(entry: dict, figures: dict | None = None, now: str = "") -> dict:
    """The fixed words, when no reading could be had. The item's title is
    left out when it breaks the business's rules for its figures (a cost of
    serving customers it has no source for, two figures put against each
    other: figures.check). `now`: its figures as they are now, each in a
    sentence of its own (figures.said_now), said in the why."""
    title = entry.get("title") or "this item"
    if figures_mod.check(title, figures):
        return {**fallback({**entry, "title": ""}, figures, now), "question": f"{entry.get('ref') or 'This item'} waits on you: what should happen with it?"}
    why = "Its tracker says it waits on a founder's decision."
    if now and not figures_mod.check(now, figures) and len(f"{why} {now}") <= 240:
        why = f"{why} {now}"
    return {"question": f"{entry.get('ref') or 'This item'} waits on you: what should happen with \"{title[:120]}\"?",
            "why": why,
            "options": [{"label": "Go ahead", "effect": "a ghost starts it as the ticket says", "means": "go"},
                        {"label": "Not now", "effect": "it goes back to the backlog", "means": "later"},
                        {"label": "Drop it", "effect": "it is cancelled", "means": "decline"}],
            # No model read it: words to ask with, never a recommendation VECTOR decides by.
            "multi": False, "pick_why": "", "fixed": True}


def asked_back(entry: dict) -> dict:
    """The question about what a person asked for and the lead would not do
    (docs/lead.md, "A no to what a person asked for"), in fixed words with
    the lead's own reason: no model writes or decides it."""
    return {"question": f"You asked for \"{(entry.get('title') or entry.get('ref') or 'this')[:130]}\". Do it anyway?",
            "why": f"VECTOR would leave it: {entry['asked_back']}"[:240],
            "options": [{"label": "Leave it", "effect": "it is closed with that reason", "means": "decline"},
                        {"label": "Do it anyway", "effect": "a ghost starts it as the ticket says", "means": "go"}],
            "multi": False, "pick_why": "", "fixed": True}


# The fixed choices of a money question (the owner's alone: nothing that
# spends) and of an activation question (a yes or no, only recorded).
MONEY = [{"label": "I'll decide and handle it", "effect": "your answer goes on the ticket; the system spends nothing and starts nothing", "means": "own"},
         {"label": "Not now", "effect": "it goes back to the backlog", "means": "later"},
         {"label": "Drop it", "effect": "it is cancelled", "means": "decline"}]
ACTIVATION = [{"label": "Yes, switch it on", "effect": "your yes goes on the ticket; a person switches it on in production, the system switches nothing",
               "means": "note"},
              {"label": "No, leave it off", "effect": "your no goes on the ticket; it stays off", "means": "note"}]


def options_of(reading: dict, owner_only: str, kind: str = "decision", repo: str = "", repos=()) -> tuple[list, bool, dict]:
    """The store's options from a reading, with the lead's ids (founderq:
    the meaning is in the id), the recommended one first, and "Other" last,
    and which repository each go names ({id: repo}). A money question's and
    an activation question's choices are fixed. For an owner's item, a go
    is the owner's own doing (`own`), never a choice a ghost acts on. When
    the item names no repository, each go names one of `repos` (the
    question asks which); one that names none is a note, and with at most
    three to choose from, the missing ones are offered. Several choices only
    where at least two are neither a decline nor "not now"."""
    if kind in ("money", "activation"):
        reading = dict(reading, options=[dict(o, repo="") for o in (MONEY if kind == "money" else ACTIVATION)], multi=False)
    options = [dict(o) for o in reading["options"]]
    if kind == "decision" and not repo and not owner_only:
        for option in options:
            if option["means"] == "go" and option.get("repo") not in repos:
                option["means"] = "note"
        named = {o["repo"] for o in options if o["means"] == "go"}
        if not named and 1 <= len(repos) <= 3:
            for name in repos:
                if len(options) < 4:
                    options.append({"label": f"Go ahead in {name}", "effect": f"a ghost starts it in {name}", "means": "go", "repo": name})
    counts: dict = {}
    out, repo_of = [], {}
    for option in options:
        means = option["means"]
        if means in ("go", "note") and owner_only:
            # The owner's alone: the store refuses any choice of kind `choose` in a reserved
            # category (`reserved_refuses_choose`, ticket 7 on 2026-12-09), a note's too.
            means = "own"
        if means in ("go", "note", "own"):
            counts[means] = counts.get(means, 0) + 1
            option_id = f"{means}{counts[means]}"
        else:
            option_id = means
        out.append({"id": option_id, "label": option["label"], "effect": option["effect"], "kind": founderq.MEANINGS[means]})
        if means == "go":
            repo_of[option_id] = repo or option.get("repo") or ""
    multi = reading["multi"] and sum(1 for o in out if o["kind"] != "decline") >= 2
    return out + [dict(OTHER)], multi, repo_of


def _category_of(record: dict) -> dict:
    """{category} as a log line or a refusal's `before` holds it, or {}."""
    category = record.get("category") if isinstance(record, dict) else None
    return {"category": category[:40]} if isinstance(category, str) and category else {}


def fingerprint(entry: dict) -> str:
    """What the question is written from: asked again (revised) only when it changes."""
    words = json.dumps({k: entry.get(k) for k in ("title", "text", "owner_only", "repo", "kind")}, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(words.encode("ascii")).hexdigest()[:16]


def _seconds(value) -> float:
    try:
        return time.mktime(time.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
    except ValueError:
        return 0.0


def comment_text(question: dict, one_line) -> str:
    """The comment on the tracker item: the question as the founders see it
    in Needs you, its choices (VECTOR's recommendation marked), where its
    figures came from, and where to answer it. Plain lines, no markup
    (founderq.comment_ok). Its first words are how the broker finds it to
    edit it in place when it is asked again (linear.py `REPLACE_FAMILIES`)."""
    short = question["short_id"]
    lines = [f"Question for the founders ({short}): {one_line(question['question'], 200)}"]
    for option in question.get("options") or []:
        if isinstance(option, dict) and isinstance(option.get("label"), str):
            mark = " (VECTOR recommends)" if option.get("id") == question.get("recommendation") else ""
            lines.append(f"- {one_line(option['label'], 80)}{mark}")
    if question.get("multi"):
        lines.append("Several choices may be picked at once.")
    if isinstance(question.get("checked"), str) and question["checked"].startswith("Figures: "):
        lines.append(one_line(question["checked"], 300))
    lines.append(f"Answer it in BRODEC: Ghosts, Needs you, card {short}. Only a founder's answer there counts; a reply here is not read.")
    lines.append("No ghost starts this item until a founder answers.")
    return founderq.comment_ok("\n".join(lines))


def reask_path(log_path: str) -> str:
    """Where a `reask` request to the lead (`POST /v1/intake`, docs/lead.md
    "Asking again") leaves the items to ask again: beside the lead's log, on
    its volume, so the question pass takes them."""
    return log_path + ".reask"


def shared_text(texts: list) -> str:
    """One comment for all the questions open on an item
    (`founderq.comment_ok`): as many as fit, whole, and how many more there are."""
    texts = [founderq.comment_ok(text) for text in texts]
    for count in range(len(texts), 0, -1):
        rest = len(texts) - count
        more = f"\n\n{rest} more open on this item: see Needs you." if rest else ""
        text = "\n".join(texts[:count])
        if len(text) + len(more) <= founderq.MAX_COMMENT:
            return text + more
    return texts[0][:founderq.MAX_COMMENT - len(more)] + more


def request_reask(log_path: str, refs) -> list:
    """Leave these items (`ticket 7`, by their tracker numbers) for the running
    lead to ask again on its next pass: the refs taken, in order."""
    taken = [ref for ref in dict.fromkeys(refs) if isinstance(ref, str) and _REF_RE.fullmatch(ref)]
    if taken:
        with open(reask_path(log_path), "a", encoding="ascii") as handle:
            handle.write("".join(ref + "\n" for ref in taken))
    return taken


class Asking:
    """The lead's pass over the items that wait on a founder."""

    def __init__(self, lead, helpers: dict, clock=time.time):
        """`helpers`: the lead's own `block`, `strict_object`, `text_ok`,
        `one_line`, `redact` and `utc`."""
        self.lead, self.clock, self.h = lead, clock, helpers
        self.prompt = lead.question_prompt
        self.passes = passtime.PassTime(lead.log, "question")
        # key: {fingerprint, generation, request_id, revisions, at, answered, repos, category}; `category` the one
        # the store holds the request in (set when it is opened; a revision sends none, so the store keeps it).
        self._asked: dict = {}
        # The categories of the questions the log held from before it carried them, read once from the store.
        self._categories_read = False
        # The source key of each question event in the outbox: {key: (item key, what it replaced)},
        # so one the store refuses is asked again rather than taken as recorded.
        self._sent: dict = {}
        # When the store last refused an item's question (this run only): asked again an hour on.
        self._refused_at: dict = {}
        # The open questions posted on their tracker items: {item key: (digest of the words posted, when)}.
        self._posted: dict = {}
        # business.yml's own names and figures, from the last feed read (`question_words`).
        self._own, self._figures = (), {}
        # The items asked again for their `reask` label while it is still on (this run only).
        self._reasked: set = set()
        # The items asked again, with what the store held for each before (request id, version, words;
        # None when nothing): a post of a newer one says `reask: true`, so the tick takes the label off
        # with it and never with an older post (this run only; a restart asks again while the label is on).
        self._reask_before: dict = {}
        # When each one's flagged post last went to the broker: again while its label stays on.
        self._reask_posted: dict = {}
        # The store event each ask again sent: {source key: (item key, ref, by)}. One the store refuses is
        # not done: asked again on the next pass (the label still on, or the request's number left again).
        self._reask_sent: dict = {}
        self._last_source = ""
        # When each item was last asked again: its older words are held back from the item only this long
        # after (REASK_PENDING_SECONDS), so a retry that stops never silences the item's question.
        self._reask_at: dict = {}
        # A title rewritten for its figures (an item a system account wrote: the feed's `system_made`), until the
        # item's title is no longer the old one: {item key: (old title, new title)}; the (item, old title) done,
        # never rewritten again (a person who puts the old title back keeps it). Both kept across a restart (the log).
        self._retitle: dict = {}
        # The title the system last wrote on each item ({item key: title}); an item whose title a person
        # changed since is theirs (`_frozen`): never rewritten again.
        self._retitled: dict = {}
        self._frozen: set = set()
        self._retitle_sent: dict = {}
        # A question waiting for its configured figures' live read: {item key: (first try, tries)}.
        self._live_wait: dict = {}
        self._unread: dict = {}
        # VECTOR's decisions ({item key: the fingerprint decided from}): decided again only when the item changes.
        self._decided: dict = {}
        # Founder questions taken back (`withdraw`): request id -> when; and how many passes in a row an open
        # question's item was missing from what waits on a founder (`settle_open`).
        self._withdrawn_at: dict = {}
        self._absent: dict = {}
        # Items VECTOR would decide whose own question named a reserved category ({item key: (fingerprint, category)}):
        # asked of the founders, never read again for a decision until the item changes (`founders_after_all`).
        self._founders_fp: dict = {}
        # The company's standing decisions (the feed's `standing`), the founders' answers about each item
        # ({item key: {id, date, answer, label, effect}}: a later question about it is settled by them), the
        # items folded into another item's open question ({item key: {request_id, short_id, fingerprint}}),
        # and the store's open founder questions as this pass first read them (None: not read yet).
        self._standing: list = []
        self._answers: dict = {}
        self._folded: dict = {}
        self._open_now: list | None = None
        self._open_read = False
        self._remember_from_log()
        hooks = getattr(getattr(lead, "sessions", None), "refused_hooks", None)
        if isinstance(hooks, list):
            hooks.append(self.refused)

    # -- what the log holds ----------------------------------------------------
    def _remember_from_log(self) -> None:
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(entry, dict) or not isinstance(entry.get("key"), str):
                        continue
                    if entry.get("event") == "question" and isinstance(entry.get("request_id"), str) and entry.get("v") == LOG_VERSION:
                        self._asked[entry["key"]] = {"fingerprint": entry.get("fingerprint"), "generation": int(entry.get("generation") or 1),
                                                     "request_id": entry["request_id"], "revisions": int(entry.get("revisions") or 0),
                                                     "at": _seconds(entry.get("time")), "answered": False,
                                                     "repos": entry.get("repos") if isinstance(entry.get("repos"), dict) else {},
                                                     **_category_of(entry),
                                                     # what its card says settles it: without it every restart revised the card again
                                                     # (2026-12-26: 36 times for Q-413 and Q-442)
                                                     **({"settled": entry["settled"]} if isinstance(entry.get("settled"), str) else {})}
                    elif entry.get("event") == "question_retitle" and isinstance(entry.get("was"), str) and isinstance(entry.get("title"), str):
                        self._retitle[entry["key"]] = (entry["was"], entry["title"])
                    elif entry.get("event") == "question_retitled" and isinstance(entry.get("was"), str) and isinstance(entry.get("title"), str):
                        self._retitle.pop(entry["key"], None)
                        if entry.get("now") == "the new title":
                            self._retitled[entry["key"]] = entry["title"]
                        else:
                            self._frozen.add(entry["key"])
                    elif entry.get("event") == "question_title_theirs":
                        self._retitle.pop(entry["key"], None)
                        self._frozen.add(entry["key"])
                    elif entry.get("event") == "question_posted" and isinstance(entry.get("digest"), str):
                        self._posted[entry["key"]] = (entry["digest"], _seconds(entry.get("time")))
                    elif entry.get("event") == "question_answered":
                        if entry["key"] in self._asked:
                            self._asked[entry["key"]]["answered"] = True
                        answer = _answer_of(entry)
                        if answer is not None:
                            self._answers[entry["key"]] = answer
                        self._folded.pop(entry["key"], None)
                    elif entry.get("event") == "question_folded" and isinstance(entry.get("request_id"), str):
                        self._folded[entry["key"]] = {"request_id": entry["request_id"], "short_id": str(entry.get("short_id") or "")[:20],
                                                      "fingerprint": entry.get("fingerprint")}
                    elif entry.get("event") == "question_unfolded":
                        self._folded.pop(entry["key"], None)
                    elif entry.get("event") == "question_decided" and isinstance(entry.get("fingerprint"), str):
                        self._decided[entry["key"]] = entry["fingerprint"]
                        if entry["key"] in self._asked:
                            self._asked[entry["key"]]["answered"] = True
                    elif entry.get("event") == "question_founders" and isinstance(entry.get("fingerprint"), str):
                        self._founders_fp[entry["key"]] = (entry["fingerprint"], str(entry.get("owner_category") or ""))
                    elif entry.get("event") == "question_refused" and entry["key"] in self._asked:
                        before = entry.get("before")
                        if isinstance(before, dict) and isinstance(before.get("request_id"), str):
                            self._asked[entry["key"]] = {**before, "at": _seconds(before.get("at")), "answered": False,
                                                         "repos": before.get("repos") if isinstance(before.get("repos"), dict) else {},
                                                         **_category_of(before)}
                        else:
                            self._asked.pop(entry["key"], None)
        except (OSError, UnicodeDecodeError):
            return

    # -- the items -------------------------------------------------------------
    def waiting(self) -> list:
        raw = self.lead.broker.feed()
        # Whether the tick's feed was read at all: only then may a question's item count as gone (`settle_open`).
        self._feed_read = isinstance(raw, dict) and bool(raw)
        self._feed_whole = self._feed_read and raw.get("questions_whole") is True
        feed = raw or {}
        self._own, self._figures = question_words(feed)
        self._standing = standing_mod.entries_of(feed.get("standing"))
        out = []
        for entry in feed.get("for_questions") or []:
            if (isinstance(entry, dict) and isinstance(entry.get("key"), str) and _KEY_RE.fullmatch(entry["key"])
                    and isinstance(entry.get("ref"), str) and _REF_RE.fullmatch(entry["ref"]) and isinstance(entry.get("title"), str)
                    and entry["key"].split("/", 1)[0] == entry.get("tracker")):
                out.append(entry)
        return out

    def shown(self, entry: dict) -> dict:
        """The item as its question is written from: its title as the lead
        rewrites it (`_retitle`) while the tracker still has the old one."""
        pending = self._retitle.get(entry["key"])
        return {**entry, "title": pending[1]} if pending is not None and entry.get("title") == pending[0] else entry

    def plan_retitle(self, entry: dict, found: tuple) -> None:
        """The item's title with its figures as they are now (figures.retitle:
        live, else a comment's newer one, a cost of serving customers with no
        source "not available yet"; a title that weighs one figure against
        another, or speaks of a break-even, in a neutral form), to be written
        on the item with the question (docs/lead.md, "The item's title").
        Only an item a system account wrote (the feed's `system_made`), and
        only while its title is the system's: the creator's, or the one the
        lead wrote last. A title a person changed is theirs."""
        key = entry["key"]
        if entry.get("system_made") is not True or key in self._retitle or key in self._frozen:
            return
        if key in self._retitled and entry.get("title") != self._retitled[key]:
            return
        words = {word: spec["words"] for word, spec in self._figures.items()}
        new = figures_mod.retitle(entry.get("title") or "", found[0], found[1], self._figures, words, own=self._own)
        if not new:
            return
        self._retitle[key] = (entry["title"], new)
        self.lead.log.append(event="question_retitle", time=self.h["utc"](self.clock()), key=key, was=entry["title"], title=new)
        self.lead.log.say(event="question", result="retitle", key=key)

    def retitles_done(self, waiting: list) -> None:
        """A rewritten title is done once the item's title is no longer the
        old one: the new one (the system's again, so it may be rewritten
        later), or a person's own (theirs from then on). A title the system
        wrote that a person changed later is theirs too."""
        titles = {entry["key"]: entry.get("title") for entry in waiting}
        utc = self.h["utc"]
        for key, (was, new) in list(self._retitle.items()):
            if key in titles and titles[key] != was:
                self._retitle.pop(key)
                mine = titles[key] == new
                if mine:
                    self._retitled[key] = new
                else:
                    self._frozen.add(key)
                self.lead.log.append(event="question_retitled", time=utc(self.clock()), key=key, was=was, title=new,
                                     now=("the new title" if mine else "another title"))
        for key, title in list(self._retitled.items()):
            if key in titles and key not in self._retitle and titles[key] != title and key not in self._frozen:
                self._frozen.add(key)
                self.lead.log.append(event="question_title_theirs", time=utc(self.clock()), key=key)

    def due(self, entry: dict) -> str:
        """`open` (never asked, or asked again once its words changed after
        an answer, or after the last one expired), `revise` (asked, not
        answered, and its words changed), or '' (nothing to do)."""
        held = self._asked.get(entry["key"])
        if self.clock() - self._refused_at.get(entry["key"], float("-inf")) < REFUSED_AGAIN_SECONDS:
            return ""
        if held is None:
            return "open"
        changed = held["fingerprint"] != fingerprint(self.shown(entry))
        if entry.get("asked_back"):
            return ""                   # asked once: no answer is no reason to ask again
        if held["answered"]:
            return "open" if changed else ""
        if self.clock() - held["at"] >= EXPIRES_SECONDS:
            return "open"
        return "revise" if changed and held["revisions"] < 20 else ""

    # -- writing ---------------------------------------------------------------
    def figures(self, entry: dict) -> tuple[list, dict]:
        """(the figures the item quotes, {word: (value now, read, when)}):
        docs/lead.md, "Figures in a question". A figure the business reads
        live is read through the broker's lead read for this question; a
        read that fails leaves the figure as the item has it, said with its
        source."""
        words = {word: spec["words"] for word, spec in self._figures.items()}
        found = figures_mod.facts(entry, words)
        for fact in found:
            # What serving customers costs, which the business has no source for: said not available yet.
            fact["unavailable"] = figures_mod.unavailable(fact, self._figures)
        # The configured figures the item quotes, and those its title names without a number (a title said
        # in a neutral form names each as it is now).
        named = figures_mod.named_in(entry.get("title") or "", self._figures) if entry.get("system_made") is True else []
        wanted = list(dict.fromkeys([f["label"] for f in found if f["label"] in self._figures] + named))
        self._unread.pop(entry["key"], None)
        reads = list(dict.fromkeys(self._figures[word]["read"] for word in wanted))[:MAX_LIVE_READS]
        if not reads:
            return found, {}
        intake = "q-" + founderq.item_hash(self.lead.settings.business, entry.get("tracker") or "", entry.get("item") or entry["key"])[:24]
        status, answer = self.lead.broker.admin_read(reads, LIVE_PROVENANCE, intake)
        missing: dict = {}
        if status != 200 or not isinstance(answer, dict):
            missing = {word: f"broker_{status}" if status else "broker_unreachable" for word in wanted}
            live = {}
        else:
            taken = answer.get("taken_at") if isinstance(answer.get("taken_at"), str) else self.h["utc"](self.clock())
            live = figures_mod.live_values(found, self._figures, answer, taken, also=named, missing=missing)
        if missing:
            # Never silent: which figure, and why (a code or a path; never a value).
            self._unread[entry["key"]] = missing
            self.lead.log.say(event="question", result="figures_not_read", key=entry["key"], status=status, why=missing)
        else:
            self.lead.log.say(event="question", result="figures_read", key=entry["key"], read=sorted(live))
        return found, live

    def read(self, entry: dict, figures: tuple = ((), {})) -> dict:
        """The question: the frontier's words, else the lab's model's, else
        the fixed ones. `figures`: what `figures` found, given beside the
        item so the words use each figure as it is now."""
        strict_object, text_ok = self.h["strict_object"], self.h["text_ok"]
        tag = secrets.token_hex(8)
        item = {k: entry.get(k) for k in FIELDS}
        if figures[0]:
            item["figures"] = figures_mod.for_model(*figures, self._figures)
        data = json.dumps(item, ensure_ascii=True)
        user = self.h["block"]("ITEM", data, tag) + "\nNow answer with the one JSON object.\n"
        found: dict = {}

        def kept(reading: dict | None, who: str) -> dict | None:
            # Words that break the business's rules for its figures are not used (figures.check).
            broken = self.breaks(reading) if reading is not None else ""
            if broken:
                self.lead.log.say(event="question", result="figures_rule", key=entry["key"], rule=broken, reading=who)
                return None
            return reading

        def local():
            answer = self.lead.gateway.chat(self.lead.settings.local_model, self.prompt, user, caller="lead-ask", seconds=passtime.lab_seconds(self.lead.settings))
            found["local"] = kept(parse_question(answer, strict_object, text_ok), "local") if answer is not None else None

        thread = threading.Thread(target=local, daemon=True)
        thread.start()
        answer = self.lead.gateway.respond(self.lead.ruled(self.prompt), user)
        frontier = kept(parse_question(answer, strict_object, text_ok), "frontier") if answer is not None else None
        thread.join(passtime.lab_seconds(self.lead.settings) + 5)
        return frontier or found.get("local") or fallback(entry, self._figures, figures_mod.said_now(*figures, self._figures))

    def breaks(self, reading: dict) -> str:
        """The first of the business's rules for its figures a reading's words
        break (figures.check), each field on its own, or ''."""
        texts = [reading.get("question"), reading.get("why"), reading.get("pick_why")]
        texts += [part for option in reading.get("options") or [] for part in (option.get("label"), option.get("effect"))]
        return next((broken for text in texts if isinstance(text, str) and (broken := figures_mod.check(text, self._figures))), "")

    def payload(self, entry: dict, reading: dict, figures: tuple = ((), {}), settled: dict | None = None) -> tuple[dict, dict]:
        one_line, redact = self.h["one_line"], self.h["redact"]
        found, live = figures
        if found:
            # Each stale figure said as it is now, by code (docs/lead.md, "Figures in a question").
            words = {word: spec["words"] for word, spec in self._figures.items()}
            fix = lambda text, most: figures_mod.annotate(text, found, live, most, words)  # noqa: E731
            reading = dict(reading, question=fix(reading["question"], 200), why=fix(reading["why"], 240), pick_why=fix(reading["pick_why"], 200),
                           options=[dict(o, label=fix(o["label"], 60), effect=fix(o["effect"], 160)) for o in reading["options"]])
        if self.breaks(reading):
            reading = (asked_back({**entry, "title": ""}) if entry.get("asked_back")
                       else fallback(entry, self._figures, figures_mod.said_now(found, live, self._figures)))
        owner = entry.get("owner_only") if entry.get("owner_only") in _STORE_RESERVED else ""
        kind = entry.get("kind") if entry.get("kind") in founderq.KINDS else "decision"
        repos = [r for r in entry.get("repos") or [] if isinstance(r, str) and _NAME_RE.fullmatch(r)]
        repo = entry.get("repo") if isinstance(entry.get("repo"), str) and _NAME_RE.fullmatch(entry.get("repo") or "") else ""
        if settled is not None:
            # Settled already (docs/lead.md, "Standing decisions"), but the founders': the settled answer first and
            # recommended, so one tap confirms it; the reading's other choices after it, and "Other".
            base = MONEY if kind == "money" else ACTIVATION if kind == "activation" else reading["options"]
            confirm = {"label": settled["label"], "effect": settled["effect"], "means": settled["answer"], "repo": repo}
            reading = dict(reading, options=[confirm] + [o for o in base if o["means"] != settled["answer"]][:3], multi=False,
                           pick_why=settled_line(settled), why=settled_line(settled, confirm=True))
            kind = "decision"
        options, multi, repo_of = options_of(reading, owner, kind, repo, repos)
        for option in options:
            option["label"], option["effect"] = one_line(redact(option["label"]), 60), one_line(redact(option["effect"]), 160)
        why = one_line(redact(reading["why"]), 240 if settled is None else 300)
        if owner and settled is None:
            why = one_line(f"{why} It stays yours: it names {owner.replace('_', ' ')}.", 300)
        elif kind == "decision" and not repo and repo_of:
            why = one_line(f"{why} It names no repository: each go choice says which one.", 300)
        url = entry.get("url") if isinstance(entry.get("url"), str) and _URL_RE.fullmatch(entry["url"]) else None
        ticket = {"tracker": entry["tracker"], "item": entry["key"].split("/", 1)[1], "ref": entry["ref"],
                  "title": one_line(redact(entry["title"]), 200), **({"url": url} if url else {})}
        return {"category": owner or "direction", "question": one_line(redact(reading["question"]), 200),
                "scope": one_line(f"{entry['ref']}: {redact(entry['title'])}", 200), "why": why, "options": options,
                "recommendation": options[0]["id"], "pick_why": one_line(redact(reading["pick_why"]), 200) or None,
                "eligible": {"roles": ["owner"], "subs": []}, "continue": False, "multi": multi, "ticket": ticket,
                "expires_at": self.h["utc"](self.clock() + EXPIRES_SECONDS),
                # Where each figure came from (docs/lead.md, "Figures in a question"), and the business's
                # own names, which the store's name screen keeps whole ("Studio Max" is a plan, not a person).
                **({"checked": checked} if (checked := one_line(redact(figures_mod.checked_line(found, live, figures=self._figures)), 300)) else {}),
                **({"own_names": list(self._own)} if self._own else {})}, repo_of

    def _reading(self, entry: dict):
        """(the item as shown, the reading, the figures) for one item, or
        `figures_unread` while its configured figures wait for a live read."""
        found: tuple = ((), {})
        if entry.get("asked_back"):
            reading = asked_back(entry)
        elif entry.get("kind") == "activation":
            # Merged, waiting on a manual switch: a yes or no, in fixed words.
            reading = {"question": f"Switch it on? {entry['ref']}: {entry['title'][:150]}",
                       "why": "It is merged and waits on a manual switch in production. Your answer is only recorded.",
                       "options": [], "multi": False, "pick_why": ""}
        else:
            found = self.figures(entry)
            missing = self._unread.get(entry["key"])
            if missing:
                first, tries = self._live_wait.get(entry["key"], (self.clock(), 0))
                if tries + 1 < LIVE_TRIES and self.clock() - first < LIVE_WAIT_SECONDS:
                    # Read again on the next pass rather than asked with the item's old numbers.
                    self._live_wait[entry["key"]] = (first, tries + 1)
                    self.lead.log.say(event="question", result="figures_wait", key=entry["key"], tries=tries + 1, then="read again on the next pass")
                    return "figures_unread"
                # Waited enough: asked, each of those figures "not available yet".
                for fact in found[0]:
                    if fact["label"] in missing:
                        fact["unread"] = True
                self.lead.log.say(event="question", result="figures_not_read", key=entry["key"], why=missing, then="asked: not available yet")
            self._live_wait.pop(entry["key"], None)
            self.plan_retitle(entry, found)
            entry = self.shown(entry)
            reading = self.read(entry, found)
        return entry, reading, found

    def ask(self, entry: dict, how: str, prepared: tuple | None = None, settled: dict | None = None) -> str:
        """Open or revise one question in the store (through the lead's
        outbox). `recorded`, or why not (`folded`: the same question is
        open on another item). `prepared`: the item's reading already made
        (`_reading`), so it is not read twice. `settled`: the standing
        decision (or earlier answer) that settles it, asked as "confirm"."""
        business, utc = self.lead.settings.business, self.h["utc"]
        tracker, item = entry["key"].split("/", 1)
        if how == "open":
            how = self.adopt_open(entry) or how
        held = self._asked.get(entry["key"])
        prepared = prepared if prepared is not None else self._reading(entry)
        if isinstance(prepared, str):
            return prepared
        entry, reading, found = prepared
        print_ = fingerprint(entry)
        kept = self.kept_reserved(entry)
        if how == "revise" and held is not None and kept and entry.get("owner_only") not in _STORE_RESERVED:
            # A revision sends no category: the store keeps the one the request was opened in, and a reserved one
            # refuses any choice of kind `choose` (ticket 7, Q-43, 2026-12-09 to 11: opened as money from a title
            # with a dollar figure, which the lead's own retitle took out, so each revision offered a go).
            entry = dict(entry, owner_only=kept)
        payload, repo_of = self.payload(entry, reading, found, settled)
        anchor = founderq.anchor(business, tracker, item)
        now = self.clock()
        if how == "open" and settled is None and self.fold(entry, payload["question"], print_):
            return "folded"
        if how == "revise" and held is not None:
            revisions = held["revisions"] + 1
            seed = "|".join((held["request_id"], str(revisions), print_))
            key = "ask/" + hashlib.sha256(seed.encode("ascii")).hexdigest()[:32]
            payload = {k: v for k, v in payload.items() if k not in ("category", "eligible", "continue")} | {"request_id": held["request_id"]}
            event_type, generation, request_id = "request.revised", held["generation"], held["request_id"]
            category = held.get("category") or ""
        else:
            generation = (held["generation"] + 1) if held is not None else 1
            revisions = 0
            key = founderq.source_key(business, tracker, item, generation)
            tenant = sessionids.tenant_id(business)
            request_id = sessionids.request_id(tenant, sessionids.session_id(tenant, anchor), f"lead|{key}")
            event_type = "request.opened"
            category = payload["category"]
        event = {"type": event_type, "session": {"anchor": anchor, "kind": "fleet_task", "origin": "owner"}, "occurred_at": utc(now),
                 "actor": {"kind": "lead", "id": f"lead-{business}"}, "source": {"adapter": "lead", "key": key}, "class": "work",
                 "payload": payload}
        if not self.lead.sessions.record([event]):
            self.lead.log.say(event="question", result="not_recorded", key=entry["key"])
            return "not_recorded"
        self.lead.sessions.wake.set()
        self._sent[key] = (entry["key"], dict(held) if held is not None else None)
        self._last_source = key
        while len(self._sent) > 500:
            self._sent.pop(next(iter(self._sent)))
        marked = {"settled": settled["id"]} if settled is not None else {}
        self._asked[entry["key"]] = {"fingerprint": print_, "generation": generation, "request_id": request_id, "revisions": revisions, "at": now,
                                     "answered": False, "repos": repo_of, **({"category": category} if category else {}), **marked}
        self.lead.log.append(event="question", v=LOG_VERSION, time=utc(now), key=entry["key"], fingerprint=print_, generation=generation,
                             request_id=request_id, revisions=revisions, how=how, repos=repo_of, **({"category": category} if category else {}), **marked)
        self.lead.log.say(event="question", result="recorded", key=entry["key"], how=how, **marked)
        return "recorded"

    # -- what is settled already (docs/lead.md, "Standing decisions") -----------
    def store_open(self) -> list | None:
        """The founder questions open in the store, read once a pass when a
        question would be opened (None when the store does not answer)."""
        if not self._open_read:
            self._open_read = True
            self._open_now = self._open_questions()
        return self._open_now

    def settled_by(self, entry: dict) -> dict | None:
        """What settles this item's question without asking anyone: a
        standing decision that names the item or whose words its title
        carries, else the founders' own answer about this item (or about the
        item it was folded into) within ANSWER_DAYS. None otherwise, and
        none when the item says it was decided on a later day than that: a
        card never recommends the older of two decisions."""
        decided = standing_mod.decided_on(entry.get("title"), entry.get("text"), self.h["utc"](self.clock())[:10])
        rule = standing_mod.settles(self._standing, (entry.get("ref"),), (entry.get("title"),))
        if rule is not None and rule["date"] >= decided:
            return dict(rule, kind="standing")
        answer = self._answers.get(entry["key"])
        if answer is not None and answer["date"] >= decided and self.clock() - answer.get("at", 0.0) < ANSWER_DAYS * 86400:
            return answer
        return None

    def said_no(self, entry: dict, basis: dict | None) -> bool:
        """Did the founders answer this item with a no or a not yet, with
        nothing decided since? Then it is not asked again when its words
        change: nothing starts from a no, so nothing is risked. A yes is not
        kept this way: ghosts and the lead edit items, and what the log holds
        of an answer does not say whether what was asked is still the same.
        A newer decision (the register's, or the day the item itself names)
        and the `reask` label ask it again."""
        said, held = self._answers.get(entry["key"]), self._asked.get(entry["key"])
        if said is None or said["answer"] not in _NO or (held is not None and not held["answered"]):
            return False
        since = max(basis["date"] if basis is not None else "", standing_mod.decided_on(entry.get("title"), entry.get("text"), self.h["utc"](self.clock())[:10]))
        return since <= said["date"]

    def apply_settled(self, entry: dict, basis: dict) -> str:
        """VECTOR answers an item that is not the founders' alone from what
        settles it, with the rule (or the earlier answer) cited: sent to the
        tick as its decision (`by: lead`), as `decide` sends its own, and the
        question it had open on the item taken back. No model is asked."""
        one_line, redact, utc = self.h["one_line"], self.h["redact"], self.h["utc"]
        print_ = fingerprint(self.shown(entry))
        repo = entry.get("repo") if isinstance(entry.get("repo"), str) and _NAME_RE.fullmatch(entry.get("repo") or "") else ""
        decision = _SETTLED_DECISIONS[basis["answer"]]
        if decision == "go" and not repo:
            decision = "other"    # a go names a repository; with none, the decision goes on the item for a person to carry on
        ref = entry["ref"]
        body = "\n".join((
            one_line(f"VECTOR answered from what is settled: {basis['label']}. {basis['effect']}", 400),
            one_line(settled_line(basis), 400),
            "Not asked of the founders: it is settled already, and it names no money, secret, legal terms, sign-in or send in a person's "
            "name. To have it asked of you instead, put the reask label on this item.",
        ))
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "question", "repo": repo if decision == "go" else "",
            "title": one_line(f"VECTOR answered {ref} from {basis['id']}", 120), "body": body, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_question", "quote": one_line(redact(f"{ref}: {basis['id']} {basis['label']}"), 500)},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "question", "key": entry["key"], "decision": decision, "by": "lead",
        }
        outcome = self.lead.broker.leave(request)
        if outcome not in ("queued", "known"):
            self.lead.log.say(event="question", result="decision_not_sent", key=entry["key"], outcome=outcome, settled=basis["id"])
            return outcome or "not_sent"
        held = self._asked.get(entry["key"])
        if held is not None and not held["answered"] and self.clock() - held["at"] < EXPIRES_SECONDS:
            self.withdraw(entry["key"], held["request_id"], WITHDRAW_DECIDED)
            held["answered"] = True
        self._decided[entry["key"]] = print_
        self.lead.log.append(event="question_decided", time=utc(self.clock()), key=entry["key"], fingerprint=print_, decision=decision,
                             choice=basis["answer"], settled=basis["id"])
        self.lead.log.say(event="question", result="settled", key=entry["key"], decision=decision, settled=basis["id"])
        return "decided"

    def settle(self, entry: dict, basis: dict) -> str:
        """One item something already settles: VECTOR answers it when it is
        VECTOR's to decide; when it is the founders' (reserved, or the entry
        says `confirm`), it is asked as "Settled by ..., confirm", the settled answer recommended, and an
        open question on it is revised to say so. '' when nothing is due."""
        if entry.get("decides") == founderq.LEAD and basis.get("confirm") is not True:
            return self.apply_settled(entry, basis) if self._decided.get(entry["key"]) != fingerprint(self.shown(entry)) else ""
        held = self._asked.get(entry["key"])
        how = self.due(entry)
        if (not how and held is not None and not held["answered"] and self.clock() - held["at"] < EXPIRES_SECONDS
                and held.get("settled") != basis["id"] and held["revisions"] < 20):
            how = "revise"
        return self.ask(entry, how, settled=basis) if how else ""

    def adopt_open(self, entry: dict) -> str:
        """`revise` when the store already holds an open question on this
        item that the lead does not count as open (its log lost it, or took
        it as decided while the store kept it open), so it is revised
        rather than filed again; '' otherwise. 2026-12-15: Q-185, Q-186 and
        Q-187 repeated Q-115, Q-122 and Q-123, still open on the same items:
        VECTOR had decided those items on 2026-12-11 (its log took them as
        answered), the tick refused the decisions, and the next change of
        their words opened a new question beside the open one. An item the
        lead never asked about opens its first question by the same key as
        ever, which the store keeps once."""
        held = self._asked.get(entry["key"])
        if held is None:
            return ""
        open_ = self.store_open()
        for question in open_ or []:
            ticket = question.get("ticket") if isinstance(question, dict) else None
            request_id = question.get("request_id") if isinstance(question, dict) else None
            if (not isinstance(ticket, dict) or f"{ticket.get('tracker')}/{ticket.get('item')}" != entry["key"]
                    or not isinstance(request_id, str) or not _REQUEST_RE.fullmatch(request_id) or request_id in self._withdrawn_at):
                continue
            business = self.lead.settings.business
            tracker, item = entry["key"].split("/", 1)
            tenant = sessionids.tenant_id(business)
            session = sessionids.session_id(tenant, founderq.anchor(business, tracker, item))
            generation = next((g for g in range(1, 50)
                               if sessionids.request_id(tenant, session, f"lead|{founderq.source_key(business, tracker, item, g)}") == request_id),
                              (held or {}).get("generation") or 1)
            version = question.get("version") if isinstance(question.get("version"), int) else 1
            category = question.get("category") if isinstance(question.get("category"), str) else ""
            self._asked[entry["key"]] = {"fingerprint": "", "generation": generation, "request_id": request_id, "revisions": max(0, version - 1),
                                         "at": self.clock(), "answered": False, "repos": (held or {}).get("repos") or {},
                                         **({"category": category[:40]} if category else {})}
            self.lead.log.say(event="question", result="folded", key=entry["key"], into=self.lead.log.word(question.get("short_id"), 20),
                              why="its item's question is still open in the store: revised, never filed again")
            return "revise"
        return ""

    def fold(self, entry: dict, question: str, print_: str) -> bool:
        """Whether this new question is the same as one open in the store on
        another item: then it is folded into that one (never filed again),
        and the founders' answer to it settles this item too (`follow`)."""
        for open_ in self.store_open() or []:
            ticket = open_.get("ticket") if isinstance(open_, dict) else None
            request_id = open_.get("request_id") if isinstance(open_, dict) else None
            if (not isinstance(ticket, dict) or f"{ticket.get('tracker')}/{ticket.get('item')}" == entry["key"] or not isinstance(request_id, str)
                    or not _REQUEST_RE.fullmatch(request_id) or not same_question(question, open_.get("question"))):
                continue
            short = str(open_.get("short_id") or "")[:20]
            self._folded[entry["key"]] = {"request_id": request_id, "short_id": short, "fingerprint": print_}
            self.lead.log.append(event="question_folded", time=self.h["utc"](self.clock()), key=entry["key"], request_id=request_id, short_id=short,
                                 fingerprint=print_)
            self.lead.log.say(event="question", result="folded", key=entry["key"], into=short, why="the same question is open on another item")
            return True
        return False

    def still_folded(self, entry: dict) -> bool:
        """An item folded into another item's open question waits for its
        answer while its own words and that question stay as they were; once
        either changes (or the store no longer holds that question open), it
        is unfolded and read as any item."""
        held = self._folded.get(entry["key"])
        if held is None:
            return False
        open_ = self.store_open() if held.get("fingerprint") == fingerprint(self.shown(entry)) else []
        if open_ is None:
            return True     # the store did not answer: unchanged until it does
        if any(isinstance(q, dict) and q.get("request_id") == held["request_id"] for q in open_):
            return True
        self._folded.pop(entry["key"], None)
        self.lead.log.append(event="question_unfolded", time=self.h["utc"](self.clock()), key=entry["key"], request_id=held["request_id"])
        return False

    def founders_after_all(self, key: str, print_: str, category: str) -> None:
        """Kept in the log too: a restart that forgot it read the item anew,
        and wherever that reading named what is reserved in another way, the
        open question was revised with other choices. NORTHWIND's Q-83 changed
        twice in two hours, once after each new image (2026-12-23)."""
        self._founders_fp[key] = (print_, category)
        self.lead.log.append(event="question_founders", time=self.h["utc"](self.clock()), key=key, fingerprint=print_, owner_category=category)

    def decide(self, entry: dict) -> str:
        """VECTOR decides one item that waits on a founder but is not theirs
        alone (docs/lead.md, "Who decides"): its own recommended choice,
        sent to the tick as its decision (`by: lead`), and the question it
        had open on the item withdrawn. `decided`; `founders` when its own
        question names a reserved category after all (then it is asked);
        else why not (the next pass tries again)."""
        one_line, redact, utc = self.h["one_line"], self.h["redact"], self.h["utc"]
        business = self.lead.settings.business
        prepared = self._reading(entry)
        if isinstance(prepared, str):
            return prepared
        shown, reading, found = prepared
        print_ = fingerprint(shown)
        owner = founderq.owner_category(reading.get("question"))
        options = [o for o in reading.get("options") or [] if isinstance(o, dict)]
        reserved = founderq.reserved_kind(reading.get("question"), reading.get("why"), reading.get("pick_why"),
                                          *(f"{o.get('label') or ''} {o.get('effect') or ''}" for o in options))
        if reserved and not owner:
            # Its own question names a reserved kind (money or funds, arming, legal terms, a secret, a send in a
            # person's name) the store has no category for: the founders' to answer, asked as an ordinary
            # question; VECTOR never decides it (2026-12-14).
            self.founders_after_all(entry["key"], print_, "")
            self.lead.log.say(event="question", result="founders_after_all", key=entry["key"], reserved=reserved)
            entry = dict(entry, decides=founderq.FOUNDERS)
            how = self.due(entry)
            return self.ask(entry, how, (shown, reading, found)) if how else "founders"
        if owner:
            # Its own question names money, a secret, legal terms or an outward send: the founders' after all,
            # asked in that reserved category (no choice a ghost acts on).
            self.founders_after_all(entry["key"], print_, owner)
            self.lead.log.say(event="question", result="founders_after_all", key=entry["key"], category=owner)
            entry = dict(entry, owner_only=owner)
            how = self.due(entry)
            return self.ask(entry, how, (dict(shown, owner_only=owner), reading, found)) if how else "founders"
        if reading.get("fixed") is True:
            # No model could read it: VECTOR does not decide on fixed words; the next pass reads it again.
            self.lead.log.say(event="question", result="not_decided", key=entry["key"], why="no reading of the item")
            return "no_reading"
        payload, repo_of = self.payload(shown, reading, found)
        if not payload.get("pick_why"):
            # A decision carries its reason. None (the fixed words stood in, its reading having broken the
            # business's rules for its figures, or the model gave none): not decided; read again next pass.
            self.lead.log.say(event="question", result="not_decided", key=entry["key"], why="no reason for the pick")
            return "no_reading"
        chosen = payload["options"][0] if payload["options"] else {}
        decision = founderq.lead_decision(chosen.get("id"))
        if not decision:
            self.lead.log.say(event="question", result="not_decided", key=entry["key"], why="no recommended choice VECTOR acts on")
            return "not_decided"
        ref = entry["ref"]
        why = payload["pick_why"]
        body = "\n".join((
            one_line(f"VECTOR decided: {chosen['label']}. {chosen['effect']}", 400),
            one_line(f"Why: {why}", 400),
            "Not asked of the founders: it names no money, secret, legal terms, sign-in or send in a person's name, so it is VECTOR's to "
            "decide. To have it asked of you instead, put the reask label on this item.",
        ))
        request = {
            "request_id": self.lead.new_id(), "business": business, "kind": "question", "repo": repo_of.get(chosen["id"], "") if decision == "go" else "",
            "title": one_line(f"VECTOR decided {ref}", 120), "body": body, "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_question", "quote": one_line(redact(f"{ref}: {chosen['label']}"), 500)},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "question", "key": entry["key"], "decision": decision, "by": "lead",
        }
        outcome = self.lead.broker.leave(request)
        if outcome not in ("queued", "known"):
            self.lead.log.say(event="question", result="decision_not_sent", key=entry["key"], outcome=outcome)
            return outcome or "not_sent"
        held = self._asked.get(entry["key"])
        if held is not None and not held["answered"] and self.clock() - held["at"] < EXPIRES_SECONDS:
            # The question it had open on the item leaves the founders' Needs you (and if the store does not
            # take it now, `settle_open` sends it again while the store still holds the question open).
            self.withdraw(entry["key"], held["request_id"], WITHDRAW_DECIDED)
            held["answered"] = True
        self._decided[entry["key"]] = print_
        self.lead.log.append(event="question_decided", time=utc(self.clock()), key=entry["key"], fingerprint=print_, decision=decision,
                             choice=chosen["id"])
        self.lead.log.say(event="question", result="decided", key=entry["key"], decision=decision, choice=chosen["id"])
        return "decided"

    def withdraw(self, key: str, request_id: str, why: str) -> bool:
        """Take back the founder question open on this item (`request.withdrawn`,
        keyed `withdraw/<request id>`: the same one again is the same event)."""
        business, utc = self.lead.settings.business, self.h["utc"]
        tracker, item = key.split("/", 1)
        event = {"type": "request.withdrawn", "session": {"anchor": founderq.anchor(business, tracker, item), "kind": "fleet_task", "origin": "owner"},
                 "occurred_at": utc(self.clock()), "actor": {"kind": "lead", "id": f"lead-{business}"},
                 "source": {"adapter": "lead", "key": f"withdraw/{request_id}"}, "class": "work",
                 "payload": {"request_id": request_id, "why": why}}
        if not self.lead.sessions.record([event]):
            return False
        self.lead.sessions.wake.set()
        self._withdrawn_at[request_id] = self.clock()
        self.lead.log.say(event="question", result="withdrawn", key=key, request_id=request_id, why=why)
        return True

    def settle_open(self, waiting: list, open_questions: list | None) -> int:
        """Every founder question the store still holds open whose answer no
        one needs any more is taken back, each pass until the store has it
        (2026-12-14: Q-145 and Q-116 stayed in the founders' Needs you for
        three days after VECTOR decided them, their one withdrawal refused;
        Q-146 and Q-148 stayed after their items stopped waiting):

          * VECTOR decided its item (`_decided`) and the tick still lists it
            as VECTOR's (`decides: lead`): its decision stands. Never one the
            tick now says is the founders';
          * its item has not been in the tick's list of what waits on a
            founder for GONE_PASSES passes in a row, while the tick said that
            list was whole (`questions_whole`: every tracker's backlog read
            and fewer than founderq.MAX_ASKED): done, handed over or off the
            owner's list.

        Each request at most once every WITHDRAW_AGAIN_SECONDS, at most
        MAX_WITHDRAW_PER_PASS a pass. Only questions on a tracker item."""
        if not open_questions:
            return 0
        listed = {entry["key"] for entry in waiting}
        # VECTOR's only while the tick says so now (`decides`): a decision VECTOR made on an item that is the
        # founders' (money, funds, arming, legal terms, a secret, a send in a person's name) never takes their
        # question away (2026-12-14: VECTOR had decided 11 such items on 2026-12-11).
        vectors_now = {entry["key"] for entry in waiting if entry.get("decides") == founderq.LEAD}
        whole = getattr(self, "_feed_whole", False) and len(waiting) < founderq.MAX_ASKED
        sent, seen = 0, set()
        for question in open_questions:
            ticket = question.get("ticket") if isinstance(question, dict) else None
            request_id = question.get("request_id") if isinstance(question, dict) else None
            if not isinstance(ticket, dict) or not isinstance(request_id, str) or not _REQUEST_RE.fullmatch(request_id):
                continue
            key = f"{ticket.get('tracker')}/{ticket.get('item')}"
            if not _KEY_RE.fullmatch(key):
                continue
            seen.add(key)
            if key in listed:
                self._absent.pop(key, None)
                why = WITHDRAW_DECIDED if key in self._decided and key in vectors_now else ""
            else:
                self._absent[key] = self._absent.get(key, 0) + 1 if whole else self._absent.get(key, 0)
                why = WITHDRAW_GONE if self._absent[key] >= GONE_PASSES else ""
            if not why or self.clock() - self._withdrawn_at.get(request_id, float("-inf")) < WITHDRAW_AGAIN_SECONDS:
                continue
            if sent >= MAX_WITHDRAW_PER_PASS:
                break
            sent += self.withdraw(key, request_id, why)
        for key in [k for k in self._absent if k not in seen]:
            self._absent.pop(key, None)
        return sent

    def kept_reserved(self, entry: dict) -> str:
        """The reserved category the store holds this item's question in
        while it is the lead's open request (opened in it), or ''. Such an
        item stays the founders' and its revisions offer no choice of kind
        `choose`, whatever its words say now: the store keeps a request's
        category and refuses that (`reserved_refuses_choose`)."""
        held = self._asked.get(entry["key"])
        if held is None or held["answered"] or self.clock() - held["at"] >= EXPIRES_SECONDS:
            return ""
        return held.get("category") if held.get("category") in _STORE_RESERVED else ""

    def learn_categories(self) -> None:
        """The store's category of each open question whose log line from
        before 2026-12-11 does not say it (`GET /v1/founder-questions`),
        once a run once the store answers; nothing when every one says it."""
        if self._categories_read:
            return
        missing = {held["request_id"]: key for key, held in self._asked.items() if "category" not in held}
        if not missing:
            self._categories_read = True
            return
        store = self.h.get("store")
        if store is None:
            return
        status, page = store("GET", "/v1/founder-questions")
        questions = (page or {}).get("questions") if status == 200 else None
        if not isinstance(questions, list):
            return
        for question in questions:
            if isinstance(question, dict) and question.get("request_id") in missing and isinstance(question.get("category"), str):
                key = missing[question["request_id"]]
                self._asked[key]["category"] = question["category"][:40]
                self.lead.log.say(event="question", result="category_read", key=key, category=self._asked[key]["category"])
        self._categories_read = True

    def vectors(self, entry: dict) -> bool:
        """Is this item VECTOR's to decide now: the tick says so, and it was
        not decided from these words already, nor found the founders'?"""
        if entry.get("decides") != founderq.LEAD:
            return False
        print_ = fingerprint(self.shown(entry))
        return self._decided.get(entry["key"]) != print_ and (self._founders_fp.get(entry["key"]) or ("",))[0] != print_

    def refused(self, event: dict, reason: str) -> None:
        """The store refused one of these questions' events (the outbox's
        receipt, lead.py `Sessions`): not asked after all. An opened one is
        forgotten, a revision goes back to what the store holds, so the
        next pass asks (or revises) again. Said in the log, kept across a
        restart."""
        source = event.get("source") if isinstance(event, dict) and isinstance(event.get("source"), dict) else {}
        found = self._sent.pop(source.get("key"), None) if source.get("adapter") == "lead" else None
        if found is None:
            return
        again = self._reask_sent.pop(source.get("key"), None)
        if again is not None:
            # An ask again the store refused is still to do: the next pass asks again while the item's
            # `reask` label is on (or its request's number, left again), every refusal said with its reason.
            # Its earlier words are not posted meanwhile (`_reask_before` stays: post_open skips them).
            item_key, ref, by = again
            self._reasked.discard(item_key)
            if by == "request":
                request_reask(self.lead.settings.log_path, [ref])
            self.lead.log.say(event="question", result="reask_refused", ref=ref, reason=reason, by=by, then="asked again on the next pass")
        key, before = found
        self._refused_at[key] = self.clock()
        if before is None:
            self._asked.pop(key, None)
        elif reason == "request_not_open":
            # Its request is over (expired, answered elsewhere or withdrawn): a revision can no longer take,
            # so the next pass opens a new one (due and reask_how: `at` long past), at once.
            self._asked[key] = before = {**before, "at": 0.0}
            self._refused_at.pop(key, None)
        else:
            self._asked[key] = before
        utc = self.h["utc"]
        kept = None if before is None else {k: before.get(k) for k in ("fingerprint", "generation", "request_id", "revisions", "repos")} | {
            "at": utc(before["at"])} | _category_of(before)
        self.lead.log.append(event="question_refused", time=utc(self.clock()), key=key, reason=reason, before=kept)
        self.lead.log.say(event="question", result="refused", key=key, reason=reason)

    # -- asking again ------------------------------------------------------------
    def take_reasks(self) -> set:
        """The items a `reask` request left to ask again, taken once."""
        path = reask_path(self.lead.settings.log_path)
        taking = path + ".taking"
        try:
            os.replace(path, taking)
        except OSError:
            return set()
        try:
            with open(taking, encoding="ascii", errors="replace") as handle:
                refs = {line.strip() for line in handle if _REF_RE.fullmatch(line.strip())}
        finally:
            try:
                os.remove(taking)
            except OSError:
                pass
        return refs

    def reask_how(self, entry: dict) -> str:
        """Asked again on request: the same card revised (its number kept,
        so its comment on the item is edited in place) while it is open,
        else a new one."""
        held = self._asked.get(entry["key"])
        self._refused_at.pop(entry["key"], None)
        if held is not None and not held["answered"] and self.clock() - held["at"] < EXPIRES_SECONDS:
            return "revise"
        return "open"

    def pass_once(self) -> int:
        if not self.lead.sessions.enabled:
            return 0
        done = 0
        self._open_now, self._open_read = None, False
        again = self.take_reasks()
        waiting = self.waiting()
        self.retitles_done(waiting)
        for ref in sorted(again - {entry["ref"] for entry in waiting}):
            self.lead.log.say(event="question", result="reask_not_waiting", ref=ref)
        # The `reask` label on an item: asked again once while the label is on (the tick
        # takes it off once the question is on the item again); put on again, again.
        labelled = {entry["key"] for entry in waiting if entry.get("reask") is True}
        self._reasked &= labelled
        again |= {entry["ref"] for entry in waiting if entry["key"] in labelled - self._reasked}
        # Done with an item asked again once its flagged post went and its label is off (or it no longer waits).
        listed = {entry["key"] for entry in waiting}
        for key in [k for k in self._reask_before if k not in listed or (k not in labelled and k in self._reask_posted)]:
            self._reask_before.pop(key, None)
            self._reask_posted.pop(key, None)
        before = None
        if again & {entry["ref"] for entry in waiting}:
            # What the store holds now, before asking again: only a newer question takes the label off.
            before = self._store_versions()
            if before is None:
                # Not read: asked again on a later pass (a request's items are left for it again).
                asking_later = sorted(again & {entry["ref"] for entry in waiting if entry["key"] not in labelled})
                if asking_later:
                    request_reask(self.lead.settings.log_path, asking_later)
                self.lead.log.say(event="question", result="reask_later", reason="store_unread", count=len(again))
                again = set()
        self.learn_categories()
        # Asked again on request first, then whatever is due.
        self.passes.begin()

        def timed(what, entry, *args) -> str:
            began, outcome = self.passes.start(), "error"
            try:
                outcome = what(entry, *args)
            finally:
                self.passes.took(began, outcome, entry["key"])
            return outcome

        left = sorted(self.passes.turn(waiting), key=lambda e: e["ref"] not in again)
        while left and self.passes.room():
            entry = left.pop(0)
            kept = self.kept_reserved(entry)
            if kept and entry.get("owner_only") not in _STORE_RESERVED:
                # Its open question is in a reserved category in the store: the founders' still, never VECTOR's,
                # and revised with no choice a ghost acts on (`kept_reserved`).
                entry = dict(entry, owner_only=kept, decides=founderq.FOUNDERS)
            if entry["ref"] not in again:
                if (entry.get("text_read") is False and entry.get("decides") != founderq.LEAD and entry.get("kind", "decision") == "decision"
                        and not entry.get("owner_only") and entry.get("reask") is not True and entry["key"] not in self._asked):
                    # The founders' only because its text was not read this tick (Q-148, SD-1: nothing that is not theirs
                    # reaches Needs you): asked, or decided, once it is.
                    continue
                if self.still_folded(entry):
                    continue
                basis = None if entry.get("asked_back") else self.settled_by(entry)
                if entry.get("decides") != founderq.LEAD and not entry.get("asked_back") and self.said_no(entry, basis):
                    continue
                if basis is not None:
                    # Settled already (docs/lead.md, "Standing decisions"): VECTOR answers it with the rule cited, or
                    # the founders confirm it in one tap.
                    outcome = timed(self.settle, entry, basis)
                    done += outcome in ("decided", "recorded")
                    continue
            if entry["ref"] not in again and entry.get("decides") == founderq.LEAD:
                # VECTOR's to decide (docs/lead.md, "Who decides"): never a founder's card, unless its own words
                # turn out to name what is theirs alone.
                if self.vectors(entry):
                    outcome = timed(self.decide, entry)
                    done += outcome in ("decided", "recorded")
                    continue
                after_all = self._founders_fp.get(entry["key"])
                if after_all is None or after_all[0] != fingerprint(self.shown(entry)):
                    continue
                entry = dict(entry, owner_only=after_all[1])
            how = self.reask_how(entry) if entry["ref"] in again else self.due(entry)
            outcome = timed(self.ask, entry, how) if how else ""
            if outcome == "figures_unread" and entry["ref"] in again and entry["key"] not in labelled:
                request_reask(self.lead.settings.log_path, [entry["ref"]])
            if outcome == "recorded":
                done += 1
                if entry["ref"] in again:
                    self.lead.log.say(event="question", result="asked_again", ref=entry["ref"], how=how,
                                      by="label" if entry["key"] in labelled else "request")
                    if entry["key"] in labelled:
                        self._reasked.add(entry["key"])
                    # Posted again even in the same words, so the item's comment is the new one
                    # and the tick takes the `reask` label off with that post alone.
                    self._posted.pop(entry["key"], None)
                    self._reask_before[entry["key"]] = (before or {}).get(entry["key"])
                    self._reask_posted.pop(entry["key"], None)
                    self._reask_at[entry["key"]] = self.clock()
                    # Done only once the store takes it: a refusal (`refused`) asks again.
                    self._reask_sent[self._last_source] = (entry["key"], entry["ref"], "label" if entry["key"] in labelled else "request")
                    while len(self._reask_sent) > 500:
                        self._reask_sent.pop(next(iter(self._reask_sent)))
        # Asked again on request, and the pass was over first: on the next one, like the label's.
        request_reask(self.lead.settings.log_path, [entry["ref"] for entry in left if entry["ref"] in again and entry["key"] not in labelled])
        self.passes.end(len(left))
        open_questions = self._open_questions()
        self.settle_open(waiting, open_questions)
        self.post_open(open_questions)
        return done

    def _open_questions(self) -> list | None:
        """The founder questions open in the store now, or None unread."""
        store = self.h.get("store")
        if store is None:
            return None
        status, page = store("GET", "/v1/founder-questions")
        questions = (page or {}).get("questions") if status == 200 else None
        return questions if isinstance(questions, list) else None

    # -- on the tracker item ------------------------------------------------------
    @staticmethod
    def _identity(question: dict) -> tuple:
        return (question.get("request_id"), question.get("version"), question.get("question"))

    def _store_versions(self) -> dict | None:
        """{item key: (request id, version, words)} of the questions open in
        the store now, or None when it does not answer."""
        store = self.h.get("store")
        if store is None:
            return {}
        status, page = store("GET", "/v1/founder-questions")
        questions = (page or {}).get("questions") if status == 200 else None
        if not isinstance(questions, list):
            return None
        out = {}
        for question in questions:
            ticket = question.get("ticket") if isinstance(question, dict) else None
            if isinstance(ticket, dict):
                out[f"{ticket.get('tracker')}/{ticket.get('item')}"] = self._identity(question)
        return out

    def post_open(self, questions: list | None = None) -> int:
        """Each question open in the store (`GET /v1/founder-questions`), on
        its tracker item as one comment, through the tick (a broker request
        of kind `question`, decision `asked`), so the founders see it where
        they work, and where to answer it. An item keeps one comment, so the
        questions open on one item share it. Only what the store holds: a
        refused question is never posted. Again when its words change, and
        a day on (the same key: the tracker keeps it once). Every one in one
        pass, no count of our own: the trackers' own rate limits pace the
        writes (broker/linear.py, broker.py `PlaneDesk`). A broker that does
        not answer ends the pass; the next one sends the rest."""
        if questions is None:
            questions = self._open_questions()
        if not isinstance(questions, list):
            return 0
        posted = 0
        shared: dict = {}
        for question in questions:
            ticket = question.get("ticket") if isinstance(question, dict) else None
            if not isinstance(ticket, dict) or question.get("request_id") in self._withdrawn_at:
                # (One this pass took back is never posted on its item.)
                continue
            key = f"{ticket.get('tracker')}/{ticket.get('item')}"
            if not _KEY_RE.fullmatch(key) or not isinstance(question.get("short_id"), str) or not isinstance(question.get("question"), str):
                continue
            shared.setdefault(key, []).append(question)
        for key, open_here in shared.items():
            # The last one stands for the item, as in `_store_versions`.
            question = open_here[-1]
            text = shared_text([comment_text(one, self.h["one_line"]) for one in open_here])
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
            held = self._posted.get(key)
            # The question asked again, as the store holds it now (newer than before the ask): its post says
            # `reask: true`, again every REASK_POST_AGAIN_SECONDS while the item's label stays on.
            if (key in self._reask_before and self._reask_before[key] is not None and self._identity(question) == self._reask_before[key]
                    and self.clock() - self._reask_at.get(key, float("-inf")) < REASK_PENDING_SECONDS):
                # Asked again and not yet taken by the store (or refused, and asked again): the store's
                # older words are never posted over the revision that waits.
                continue
            reask = key in self._reask_before and self._identity(question) != self._reask_before[key]
            if reask and key in self._reask_posted:
                reask = self.clock() - self._reask_posted[key] >= REASK_POST_AGAIN_SECONDS
                if not reask and held is not None and held[0] == digest:
                    continue
            retitle = self._retitle.get(key)
            if retitle is not None and self.clock() - self._retitle_sent.get(key, float("-inf")) < REASK_POST_AGAIN_SECONDS:
                retitle = None
            if not reask and retitle is None and held is not None and held[0] == digest and self.clock() - held[1] < POST_AGAIN_SECONDS:
                continue
            outcome = self.post(key, question, text, reask=reask, retitle=retitle)
            if outcome in ("queued", "known"):
                now = self.clock()
                self._posted[key] = (digest, now)
                if reask:
                    self._reask_posted[key] = now
                if retitle is not None:
                    self._retitle_sent[key] = now
                self.lead.log.append(event="question_posted", time=self.h["utc"](now), key=key, digest=digest,
                                     short_id=question["short_id"])
                self.lead.log.say(event="question", result="posted", key=key, short_id=question["short_id"], where="tracker item comment")
                posted += 1
            elif outcome == "unreachable":
                break
        return posted

    def post(self, key: str, question: dict, text: str, reask: bool = False, retitle: tuple | None = None) -> str:
        one_line, utc = self.h["one_line"], self.h["utc"]
        ref = (question.get("ticket") or {}).get("ref")
        title = one_line(f"{question['short_id']} asked the founders about {ref if isinstance(ref, str) else 'an item'}", 120)
        request = {
            "request_id": self.lead.new_id(), "business": self.lead.settings.business, "kind": "question", "repo": "", "title": title, "body": text,
            "paths": [], "size": 1,
            "source": {"intake_id": secrets.token_hex(16), "provenance": "lead_question", "quote": one_line(f"{question['short_id']}: {question['question']}", 500)},
            "agreement": "agreed", "decided_at": utc(self.clock()), "target": "question", "key": key, "decision": "asked",
            **({"reask": True} if reask else {}),
            # The item's title rewritten for its figures, from `was` (the tick writes it only on an item a
            # system account created whose title is still `was`, with one comment saying the old one).
            **({"retitle": {"was": retitle[0], "title": retitle[1]}} if retitle is not None else {}),
        }
        return self.lead.broker.leave(request)

    def run(self, stop: threading.Event) -> None:
        delay = 60.0
        while not stop.wait(delay):
            try:
                self.pass_once()
                delay = self.passes.wait(POLL_SECONDS)
            except Exception as error:  # noqa: BLE001  (the pass must not die)
                self.lead.log.say(event="question", result="error", reason=type(error).__name__)
                delay = min(delay * 2, 1800.0)

    # -- the answer ------------------------------------------------------------
    def follow(self, item: dict, resolution: dict, request: dict, ids: dict) -> tuple:
        """(outcome, why, the broker request or None) for a founder's answer
        to one of these questions (resolutions.py hands it here). `ids`: the
        follow-up's request id and intake id, from the answer."""
        one_line, redact, utc = self.h["one_line"], self.h["redact"], self.h["utc"]
        ticket = request.get("ticket") if isinstance(request.get("ticket"), dict) else {}
        tracker, item_id = ticket.get("tracker"), ticket.get("item")
        key = f"{tracker}/{item_id}"
        if not _KEY_RE.fullmatch(key) or not isinstance(item.get("sig"), str):
            return "not_ours", "unreadable", None
        if resolution.get("role") not in ("owner", "member"):
            return "nothing", "not_a_person", None
        decision = founderq.decision(resolution)
        if not decision:
            return "not_ours", "not_a_question_answer", None
        name = one_line(redact(request.get("answered_name") or ""), 60) or "A founder"
        chosen = [c for c in request.get("choices") or [] if isinstance(c, dict) and isinstance(c.get("label"), str)]
        labels = "; ".join(one_line(redact(c["label"]), 80) for c in chosen if c.get("id") != "other") or ""
        note = item.get("note")
        note = one_line(redact(note), 1500) if isinstance(note, str) and note.strip() else ""
        if labels and note:
            body = f"{name} chose: {labels}.\nTheir words: {note}"
        elif labels:
            body = f"{name} chose: {labels}."
        else:
            body = f"{name} answered: {note or 'Other, with no words.'}"
        ref = ticket.get("ref") if isinstance(ticket.get("ref"), str) else "an item"
        # The repository the founder's go names, when the item named none (the question asked which).
        held = self._asked.get(key)
        picked = resolution.get("choices") or [resolution.get("choice")]
        repos_of = (held or {}).get("repos") or {}
        repo = next((repos_of.get(c) or "" for c in picked if founderq.meaning(c) == "go"), "") if decision == "go" else ""
        repo = repo if _NAME_RE.fullmatch(repo or "") else ""
        title = one_line(f"{name} answered {resolution.get('short_id')} about {ref}", 120)
        answered = resolution.get("answered_at")
        start = {
            "request_id": ids["request_id"], "business": self.lead.settings.business, "kind": "question", "repo": repo, "title": title, "body": body,
            "paths": [], "size": 1,
            "source": {"intake_id": ids["intake_id"], "provenance": "lead_question", "quote": one_line(f"{resolution.get('short_id')}: {labels or 'Other'}", 500)},
            "agreement": "agreed", "decided_at": answered if isinstance(answered, str) and len(answered) == 20 else utc(self.clock()),
            "target": "question", "key": key, "decision": decision, "resolution": item["resolution"], "sig": item["sig"],
        }
        if held is not None:
            held["answered"] = True
        # What the answer settles from now on (docs/lead.md, "Standing decisions"): a later question about this item,
        # and the items folded into this question, are answered the same way. Never the founder's own words alone.
        means = "go" if decision == "go" else decision if decision in ("later", "decline") else "note" if labels else ""
        kept = {"means": means, "short_id": resolution.get("short_id"), "label": labels[:60]} if means and labels else {}
        self.lead.log.append(event="question_answered", time=utc(self.clock()), key=key, decision=decision, **kept)
        if kept and (answer := _answer_of({**kept, "time": utc(self.clock())})) is not None:
            self._answers[key] = answer
            for other, fold in list(self._folded.items()):
                if fold.get("request_id") == resolution.get("request_id"):
                    self._folded.pop(other, None)
                    self._answers[other] = answer
                    self.lead.log.append(event="question_answered", time=utc(self.clock()), key=other, decision=decision, twin=key, **kept)
        return "filed", decision, start
