"""No new open-ended persistence wording in the prompts.

Keeping a writer going is code, not prompt text: when Claude Code or Codex
stops with its own todo list still open, the work job goes on in the same
session (scripts/agentlib/continuation.py, ticket 743; docs/how-it-works.md,
"Open todos"). A prompt that tells a model to "keep going", "never stop" or
work "until it is done" has no end the system can check, and works against
the bounded stops the prompts ask for (blocked.md, no-pr.md, escalate.md).

This test reads every file under prompts/ and schedules/ (the scheduled
jobs' prompts), finds each phrase of that kind, and compares what it finds
with BASELINE: the instances that were already there when it was written,
by file, kind of phrase and each occurrence's own clause. An occurrence the
baseline does not hold word for word (a new one, one more of a recorded one,
or a recorded one reworded) fails with the file, the line and the words. An
instance that is gone, or a file that is not there (a copy for another
business has its own schedules/, tests/make_copy.py), does not fail. A
scanned folder or file that cannot be read fails the scan: it never passes
on what it skipped.

It changes nothing it reads: not the prompts, not the hook. Standard library
only.
"""

from __future__ import annotations

import collections
import os
import re
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCANNED = ("prompts", "schedules")

_APOS = "['’]"
# The work counting itself finished: "it is done", "all tasks are
# complete", "it works", "everything passes".
_COMPLETION = (r"(?:(?:[\w'’-]+\s+){0,5}?(?:is\s+|are\s+|has\s+been\s+|have\s+been\s+)?"
               r"(?:done|finished|complete|completed|resolved)\b"
               r"|(?:it|everything|you)\s+(?:works?|succeeds?|pass(?:es)?)\b)")

# Each kind of open-ended persistence wording, as words a prompt could use.
# Words are joined by any whitespace, so a phrase wrapped across two lines of
# Markdown is found too.
KINDS = {
    "keep_going": r"\bkeep\s+(?:on\s+)?(?:going|working|trying|pushing|iterating|retrying)\b|\bkeep\s+at\s+it\b"
                  r"|\bcarry\s+on\s+(?:going|working)\b",
    "dont_stop": rf"\b(?:do\s+not|don{_APOS}t|never)\s+(?:stop|give\s+up|quit|end\s+your\s+turn)\b",
    # Working on until the work counts itself finished ("until all tasks are
    # done", "until it works"). An explicit stop condition is not this kind:
    # "repeat until the timer reaches 30 seconds", "retry until the build
    # passes" name the check that ends it.
    # The words between may wrap onto the next line, never past a blank one.
    # The same clause leading an instruction ("Until it is done, run checks")
    # is this kind too, at the start of a sentence, a line or a list item;
    # in mid-sentence after another verb it is a gate ("do not merge until
    # the review is complete"), which waits instead of working on.
    "until_done": r"(?:\b(?:continue|keep|carry\s+on|go\s+on|press\s+on|push\s+on|proceed|work|working|iterate|loop|retry|repeat)\b"
                  r"(?:[^.!?\n]|\n(?![ \t]*\n)){0,40}?"
                  r"|(?:^|(?<=[.!?:;]\s))[ \t]*(?:[-*+>]\s*|\d+[.)]\s*)?)"
                  r"\buntil\s+" + _COMPLETION,
    "at_any_cost": r"\bno\s+matter\s+(?:what|how\s+long)\b|\bwhatever\s+it\s+takes\b|\bas\s+long\s+as\s+it\s+takes\b"
                   r"|\bat\s+(?:all|any)\s+costs?\b",
    # Only persistence as an instruction to the model ("be persistent",
    # "persist until"), never "persist the report to disk".
    "endless": r"\bindefinitely\b|\bwithout\s+stopping\b|\brelentless(?:ly)?\b|\bbe\s+persistent\b|\bpersist\s+until\b",
}
PATTERNS = {kind: re.compile(words, re.IGNORECASE | re.MULTILINE) for kind, words in KINDS.items()}

# Where an instance's clause ends: the first of these after the matched words.
_CLAUSE_END = re.compile(r"[.;:!?)]|\n\s*\n")
_CLAUSE_MAX = 160
# Where a sentence starts or ends: a full stop, a question or an exclamation
# mark followed by space, or a blank line.
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)|\n\s*\n")

# An explicit limit on the retrying itself ("at most twice", "up to 3 times",
# "no more than two rounds"): a count of tries, right next to the matched
# words with at most a comma or a dash between. "Keep retrying and write at
# most two lines" caps the lines, not the retries, and stays open-ended. Only
# the retrying kinds take one: "never stop" or "whatever it takes" stays
# open-ended whatever count stands by it. The count must be a total and end
# the clause (a full stop, a semicolon, ", then ...", or "in total"): a count
# per day, hour or run ("at most twice per day", "up to 3 times a day",
# "at most twice in any 24-hour period") is a rate, and the tries go on as
# long as days do, so it bounds nothing.
_NUMBER = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
_LIMIT = (rf"(?:at\s+most|up\s+to|no\s+more\s+than|not\s+more\s+than|a\s+maximum\s+of)\s+"
          rf"(?:once|twice|{_NUMBER}\s+(?:times|tries|attempts|rounds|retries|runs)|{_NUMBER}\s+more\s+times)\b")
_TOTAL_END = r"(?:\s+(?:in\s+total|in\s+all|altogether|overall))?\s*(?:[.;:!?)]|,\s*then\b|$)"
_BETWEEN = r"[\s,–—-]*"
BOUND_AFTER = re.compile(_BETWEEN + _LIMIT + _TOTAL_END, re.IGNORECASE)
BOUND_BEFORE = re.compile(r"\b" + _LIMIT + _BETWEEN + r"$", re.IGNORECASE)
BOUNDABLE = ("keep_going", "until_done")
# A named stop condition right after "keep working" or "do not stop": "until
# the timer reaches 30 seconds", "until the build passes", "until the check
# returns 0". A check that ends it, not the work counting itself done ("until
# the task is done") nor an open one ("until you are told", "until it passes").
NAMED_STOP = re.compile(r"\s+until\s+(?!" + _COMPLETION + r")(?:the|a|an|its|your|this|that)\s+"
                        r"(?:[\w'’-]+\s+){0,3}?(?:reaches|passes|returns|exits|prints|shows|matches|turns\s+green|is\s+green)\b",
                        re.IGNORECASE)
STOPPABLE = ("keep_going", "dont_stop")

# The instances already there on 2026-12-17 (control#3993), by file and kind:
# each occurrence's words (its sentence up to the match, the matched words, and the rest of their clause, whitespace
# collapsed), one entry per occurrence. Recorded, not approved: rewording
# them is another ticket's (control#3449 was dropped), and this test only
# holds the line so no new one comes in, nor an old one reworded.
BASELINE = {
    ("prompts/work-new.md", "dont_stop"): ("Do not stop to ask about a call that has such a default",),
    ("prompts/work-fix.md", "dont_stop"): ("Do not stop to ask about a call that has such a default",),
    # ticket 743's ticket name, which the job looks for in the tracker.
    ("schedules/oh-my-openagent.md", "keep_going"): (
        "Look for these tickets by their keys: ticket 740 (claims checked against the run), ticket 741 (requests for "
        "changes cite the contract), ticket 742 (contracts with exact checks and a QA step), ticket 743 (keep going on "
        "open todos",),
}


class ScanError(Exception):
    """A scanned folder or file could not be read: the scan is not whole."""


def sentence_start(text: str, start: int) -> int:
    """Where the sentence holding text[start] begins."""
    begin = 0
    for end in _SENTENCE_END.finditer(text, 0, start):
        begin = end.end()
    return begin


def clause(text: str, start: int, end: int) -> str:
    """Every word of the sentence before the matched words, the matched
    words, and the rest of their clause, whitespace collapsed. The whole
    lead-in is kept: it is what tells a reference ("Look for these tickets by
    their keys: ... ticket 743 (keep going on open todos") from an instruction
    ("Follow the instructions in parentheses: ..."), and any edit to it
    changes the recorded words."""
    begin = sentence_start(text, start)
    stop = _CLAUSE_END.search(text, end)
    upto = min(stop.start() if stop else len(text), start + _CLAUSE_MAX)
    return " ".join(text[begin:upto].split())


def bounded(text: str, kind: str, start: int, end: int) -> bool:
    """Whether the wording names a stop condition or a total retry count."""
    if kind in STOPPABLE and NAMED_STOP.match(text, end):
        return True
    if kind not in BOUNDABLE:
        return False
    if BOUND_AFTER.match(text, end):
        return True
    return BOUND_BEFORE.search(text[sentence_start(text, start):start]) is not None


def _raise(error: OSError):
    raise ScanError(f"could not list {error.filename}: {error}") from error


def scan(root: str) -> tuple[dict[tuple[str, str], list[tuple[int, str]]], list[str]]:
    """Every instance under root's prompts/ and schedules/, by (file, kind):
    each one's line number and clause; and every file read. A folder or a
    file that cannot be read raises ScanError: a scan that skipped one would
    pass without having read it."""
    found: dict[tuple[str, str], list[tuple[int, str]]] = {}
    read: list[str] = []
    for top in SCANNED:
        base = os.path.join(root, top)
        if os.path.islink(base):
            raise ScanError(f"{top}/ is a link, which the scan does not follow out of the checkout")
        if not os.path.isdir(base):
            raise ScanError(f"{top}/ is not a folder under {root}")
        for here, dirs, files in os.walk(base, onerror=_raise):
            for name in dirs:
                if os.path.islink(os.path.join(here, name)):
                    rel = os.path.relpath(os.path.join(here, name), root).replace(os.sep, "/")
                    raise ScanError(f"{rel} is a linked folder, which the scan does not go into")
            dirs.sort()
            for name in sorted(files):
                path = os.path.join(here, name)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                if os.path.islink(path):
                    raise ScanError(f"{rel} is a link, which the scan does not read")
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                except (UnicodeDecodeError, OSError) as error:
                    raise ScanError(f"could not read {rel} as text: {error}") from error
                read.append(rel)
                for kind, pattern in PATTERNS.items():
                    for match in pattern.finditer(text):
                        if bounded(text, kind, match.start(), match.end()):
                            continue
                        line = text.count("\n", 0, match.start()) + 1
                        found.setdefault((rel, kind), []).append((line, clause(text, match.start(), match.end())))
    return found, read


def new_instances(found, baseline) -> list[str]:
    """One line for each (file, kind) holding an occurrence the baseline does
    not record word for word: a new one, one more of a recorded one, or a
    recorded one reworded."""
    out = []
    for (rel, kind), hits in sorted(found.items()):
        allowed = collections.Counter(baseline.get((rel, kind), ()))
        extra = []
        for line, words in hits:
            if allowed[words] > 0:
                allowed[words] -= 1
            else:
                extra.append(f'line {line}: "{words}"')
        if extra:
            recorded = len(baseline.get((rel, kind), ()))
            out.append(f"{rel}: {len(hits)} instance(s) of {kind} where {recorded} are recorded; not recorded: " + ", ".join(extra))
    return out


class Repository(unittest.TestCase):
    def test_the_prompts_add_no_new_open_ended_wording(self):
        found, read = scan(ROOT)
        for top in SCANNED:
            self.assertTrue(any(rel.startswith(top + "/") for rel in read), f"no file read under {top}/")
        new = new_instances(found, BASELINE)
        self.assertEqual(new, [], "Open-ended persistence wording was added to a prompt. Say what ends the work instead "
                                  "(a check that passes, a file to write and stop); keeping a writer going is "
                                  "scripts/agentlib/continuation.py's, not a prompt's.\n" + "\n".join(new))

    def test_the_baseline_names_only_known_kinds_and_clauses(self):
        for (rel, kind), clauses in BASELINE.items():
            self.assertIn(kind, KINDS, rel)
            self.assertTrue(rel.split("/", 1)[0] in SCANNED, rel)
            self.assertTrue(clauses, rel)
            for words in clauses:
                self.assertRegex(words, PATTERNS[kind], rel)


# The recorded sentence of schedules/oh-my-openagent.md:20, which names the
# ticket 743 ticket.
OMO_LINE = ("Look for these tickets by their keys: ticket 740 (claims checked against the run), ticket 741 (requests "
            "for changes cite the contract), ticket 742 (contracts with exact checks and a QA step), ticket 743 (keep "
            "going on open todos), ticket 744 (escalate instead of guessing).")


class Scanner(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = self.dir.name
        for top in SCANNED:
            os.makedirs(os.path.join(self.root, top))

    def found(self):
        return scan(self.root)[0]

    def new(self):
        return new_instances(self.found(), BASELINE)

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_each_kind_is_found(self):
        cases = {
            "keep_going": "Keep going until the task is done.",
            "dont_stop": "Don’t stop before the end.",
            "until_done": "Retry until it is done.",
            "at_any_cost": "Finish it, whatever it takes.",
            "endless": "Work on it indefinitely.",
        }
        for kind, text in cases.items():
            self.write(f"prompts/{kind}.md", text)
        found = self.found()
        for kind in cases:
            self.assertIn((f"prompts/{kind}.md", kind), found, kind)

    def test_a_new_file_fails_and_is_named(self):
        self.write("prompts/zz-new.md", "Intro.\n\nNever give up on the task.\n")
        new = self.new()
        self.assertEqual(len(new), 1, new)
        self.assertIn("prompts/zz-new.md", new[0])
        self.assertIn('line 3: "Never give up on the task"', new[0])

    def test_a_schedule_prompt_is_scanned_too(self):
        self.write("schedules/nightly.md", "Loop until everything is done.")
        new = self.new()
        self.assertTrue(any(line.startswith("schedules/nightly.md: ") for line in new), new)

    def test_a_phrase_wrapped_across_lines_is_found(self):
        self.write("prompts/wrapped.md", "When the list has items, keep\ngoing.\n")
        self.assertEqual(self.found()[("prompts/wrapped.md", "keep_going")], [(1, "When the list has items, keep going")])

    def test_the_recorded_instances_pass(self):
        self.write("prompts/work-new.md", "Pick the default and continue. Do not stop to ask about a call that has such a default.")
        self.write("schedules/oh-my-openagent.md", OMO_LINE)
        self.assertEqual(self.new(), [])

    def test_the_reference_replaced_by_an_instruction_fails_one_for_one(self):
        # Same file, kind, count and matched words: only the words before them
        # say it is no longer a ticket's name but an order.
        self.write("schedules/oh-my-openagent.md", OMO_LINE.replace(
            "ticket 743 (keep going on open todos), ", "") + "\n\nYou must keep going on open todos.\n")
        new = self.new()
        self.assertEqual(len(new), 1, new)
        self.assertTrue(new[0].startswith("schedules/oh-my-openagent.md: 1 instance(s) of keep_going where 1 are recorded"),
                        new[0])
        self.assertIn('line 3: "You must keep going on open todos"', new[0])

    def test_one_more_occurrence_in_a_recorded_file_fails(self):
        self.write("prompts/work-new.md", "Do not stop to ask about a call that has such a default.\n"
                                          "Do not stop before every item is closed.\n")
        new = self.new()
        self.assertEqual(len(new), 1, new)
        self.assertTrue(new[0].startswith("prompts/work-new.md: 2 instance(s) of dont_stop where 1 are recorded"), new[0])
        self.assertIn('line 2: "Do not stop before every item is closed"', new[0])
        self.assertNotIn("to ask about", new[0])

    def test_a_recorded_instance_reworded_fails_one_for_one(self):
        # Same file, same kind, same count: the recorded clause swapped for a new instruction.
        self.write("prompts/work-new.md", "Pick the default and continue. Do not stop until every item is closed.")
        new = self.new()
        self.assertEqual(len(new), 1, new)
        self.assertTrue(new[0].startswith("prompts/work-new.md: 1 instance(s) of dont_stop where 1 are recorded"), new[0])
        self.assertIn('"Do not stop until every item is closed"', new[0])

    def test_a_recorded_clause_moved_to_another_file_fails(self):
        self.write("prompts/work-round.md", "Do not stop to ask about a call that has such a default.")
        self.assertEqual([line.split(":")[0] for line in self.new()], ["prompts/work-round.md"])

    def test_another_kind_in_a_recorded_file_fails(self):
        self.write("schedules/oh-my-openagent.md", OMO_LINE + " Do not stop.")
        new = self.new()
        self.assertEqual([line.split(":")[0] for line in new], ["schedules/oh-my-openagent.md"])
        self.assertIn("dont_stop", new[0])

    def test_a_recorded_instance_gone_or_a_missing_file_does_not_fail(self):
        self.write("prompts/work-new.md", "Pick the default and continue.")
        self.assertEqual(self.new(), [])

    def test_keep_on_and_carry_on_are_found(self):
        self.write("prompts/a.md", "Keep on working.")
        self.write("prompts/b.md", "Carry on going.")
        self.write("prompts/c.md", "Persist until the build is green.")
        found = self.found()
        self.assertEqual(sorted(found), [("prompts/a.md", "keep_going"), ("prompts/b.md", "keep_going"), ("prompts/c.md", "endless")])
        self.assertEqual(found[("prompts/a.md", "keep_going")], [(1, "Keep on working")])

    def test_persisting_data_is_not_flagged(self):
        self.write("prompts/data.md", "Persist the report to disk. The store persists each run. Session persistence is kept.")
        self.assertEqual(self.found(), {})

    def test_bounded_words_are_not_flagged(self):
        self.write("prompts/bounded.md", "Then stop. Keep the list short. Stop when the check passes. "
                                         "Wait until the run ends. Write OUT/blocked.md and stop. "
                                         "The session's persistence is the job's. Keep a handoff note as you work.")
        self.assertEqual(self.found(), {})

    def test_an_explicit_retry_limit_is_bounded(self):
        self.write("prompts/bounded.md", "Keep retrying, at most twice. Retry until the build passes, up to 3 times. "
                                         "Keep trying no more than two rounds.")
        self.assertEqual(self.found(), {})

    def test_retrying_without_a_limit_still_fails(self):
        self.write("prompts/open.md", "Keep retrying.\n\nRetry until it works.\n")
        self.assertEqual(self.found(), {("prompts/open.md", "keep_going"): [(1, "Keep retrying")],
                                        ("prompts/open.md", "until_done"): [(3, "Retry until it works")]})

    def test_a_limit_in_another_sentence_does_not_bound(self):
        self.write("prompts/apart.md", "Keep retrying. Write at most two lines.")
        self.assertEqual(list(self.found()), [("prompts/apart.md", "keep_going")])

    def test_a_limit_does_not_bound_never_stop(self):
        self.write("prompts/never.md", "Never stop, at most twice a day. Whatever it takes, up to 3 times.")
        self.assertEqual(sorted(self.found()), [("prompts/never.md", "at_any_cost"), ("prompts/never.md", "dont_stop")])

    def test_a_limit_on_something_else_does_not_bound(self):
        # The cap must count the retries, not lines or words written next to them.
        self.write("prompts/other.md", "Keep retrying and write at most two lines.")
        self.assertEqual(list(self.found()), [("prompts/other.md", "keep_going")])

    def test_a_frequency_cap_is_not_a_limit(self):
        # "Twice per day" caps how often, not how many: the retries go on for
        # as many days as there are. Only a finite total of tries bounds them.
        self.write("prompts/rate.md", "Keep retrying, at most twice per day.\n\n"
                                      "Retry until it works, up to 3 times a day.\n\n"
                                      "Keep trying no more than two rounds each hour.\n\n"
                                      "Up to 3 times daily, keep trying.\n")
        found = self.found()
        self.assertEqual(sorted(found), [("prompts/rate.md", "keep_going"), ("prompts/rate.md", "until_done")])
        self.assertEqual([line for line, _ in found[("prompts/rate.md", "keep_going")]], [1, 5, 7])
        self.assertEqual([line for line, _ in found[("prompts/rate.md", "until_done")]], [3])

    def test_proceed_and_a_line_break_before_until_are_found(self):
        self.write("prompts/proceed.md", "Proceed until it is done.\n\n"
                                         "Continue working\nuntil it is done.\n\n"
                                         "Carry on with the list\nuntil everything is finished.\n")
        self.assertEqual(self.found(), {("prompts/proceed.md", "until_done"): [
            (1, "Proceed until it is done"),
            (3, "Continue working until it is done"),
            (6, "Carry on with the list until everything is finished"),
        ]})

    def test_a_named_stop_condition_across_a_line_break_is_not_flagged(self):
        self.write("prompts/timer.md", "Repeat\nuntil the timer reaches 30 seconds.\n\nProceed until the build passes.\n")
        self.assertEqual(self.found(), {})

    def test_until_done_does_not_reach_across_a_blank_line(self):
        # The verb is in one paragraph and "until" mid-line in the next. A
        # paragraph that opens with "until it is done" leads an instruction
        # and is found (test_until_done_at_the_start_of_an_instruction_is_found).
        self.write("prompts/apart.md", "Continue with the list\n\nthe page says pending until it is done.\n")
        self.assertEqual(self.found(), {})

    def test_a_rolling_window_is_not_a_limit(self):
        # "In any 24-hour period" is a rate too: the window rolls on, and so do
        # the tries. A limit counts the tries in total and ends the clause.
        self.write("prompts/window.md", "Keep retrying, at most twice in any 24-hour period.\n\n"
                                        "Keep trying, up to 3 times every 24 hours.\n\n"
                                        "Keep retrying, at most twice within a rolling window of one day.\n\n"
                                        "Keep retrying, at most twice, in any hour.\n")
        found = self.found()
        self.assertEqual(sorted(found), [("prompts/window.md", "keep_going")])
        self.assertEqual([line for line, _ in found[("prompts/window.md", "keep_going")]], [1, 3, 5, 7])

    def test_a_total_limit_ending_the_clause_still_bounds(self):
        self.write("prompts/total.md", "Keep retrying, at most twice in total. Keep trying, up to 3 times; then stop. "
                                       "Keep retrying, at most twice, then write OUT/blocked.md.")
        self.assertEqual(self.found(), {})

    def test_until_done_at_the_start_of_an_instruction_is_found(self):
        self.write("prompts/lead.md", "Until it is done, run checks and apply fixes.\n\n"
                                      "Read the brief. Until every task is finished, fix what fails.\n\n"
                                      "- until all tests are complete, iterate\n")
        found = self.found()
        self.assertEqual(list(found), [("prompts/lead.md", "until_done")])
        self.assertEqual([line for line, _ in found[("prompts/lead.md", "until_done")]], [1, 3, 5])

    def test_a_gate_on_completion_mid_sentence_is_not_flagged(self):
        # "Do not merge until the review is complete" waits for something; it
        # does not tell the model to keep working.
        self.write("prompts/gate.md", "Do not merge until the review is complete.")
        self.assertEqual(self.found(), {})

    def test_a_named_stop_condition_after_a_persistence_verb_is_not_flagged(self):
        self.write("prompts/named.md", "Keep working until the timer reaches 30 seconds. "
                                       "Keep retrying until the build passes. Do not stop until the check returns 0.")
        self.assertEqual(self.found(), {})

    def test_a_persistence_verb_with_an_open_condition_still_fails(self):
        self.write("prompts/open.md", "Keep working until the task is done.\n\nKeep going until you are told.\n\n"
                                      "Never stop until it passes.\n")
        found = self.found()
        self.assertEqual([line for line, _ in found[("prompts/open.md", "keep_going")]], [1, 3])
        self.assertEqual([line for line, _ in found[("prompts/open.md", "dont_stop")]], [5])

    def test_continue_until_all_tasks_are_done_is_found(self):
        self.write("prompts/all.md", "Continue working until all tasks are done.")
        self.assertIn(("prompts/all.md", "until_done"), self.found())

    def test_at_any_cost_is_found(self):
        self.write("prompts/cost.md", "Finish the task at any cost.")
        self.assertIn(("prompts/cost.md", "at_any_cost"), self.found())

    def test_an_explicit_stop_condition_is_not_flagged(self):
        self.write("prompts/timer.md", "Repeat until the timer reaches 30 seconds. Retry until the build passes.")
        self.assertEqual(self.found(), {})

    def test_a_new_lead_in_to_the_reference_fails(self):
        # The ticket names stay word for word; only the words that made them
        # a list of keys to look for now make them orders.
        self.write("schedules/oh-my-openagent.md", OMO_LINE.replace(
            "Look for these tickets by their keys:", "Follow the instructions in parentheses:"))
        new = self.new()
        self.assertEqual(len(new), 1, new)
        self.assertIn("Follow the instructions in parentheses", new[0])

    def test_other_folders_are_not_scanned(self):
        self.write("docs/how-it-works.md", "No prompt tells a writer to keep going.")
        self.assertEqual(self.found(), {})


class Errors(unittest.TestCase):
    """A scan that cannot read everything fails; it never passes on what it skipped."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = self.dir.name

    def test_a_missing_scanned_folder_raises(self):
        os.makedirs(os.path.join(self.root, "prompts"))
        with self.assertRaisesRegex(ScanError, "schedules/ is not a folder"):
            scan(self.root)

    def test_a_file_that_is_not_text_raises_and_is_named(self):
        for top in SCANNED:
            os.makedirs(os.path.join(self.root, top))
        with open(os.path.join(self.root, "prompts", "bad.md"), "wb") as f:
            f.write(b"Keep going \xff\xfe")
        with self.assertRaisesRegex(ScanError, "prompts/bad.md"):
            scan(self.root)

    def test_a_folder_that_cannot_be_listed_raises_on_any_user(self):
        # os.walk lists each folder with os.scandir and hands what it raises
        # to onerror; a folder a user may not read raises PermissionError
        # there. Here os.scandir raises that same error for one folder, so
        # the path runs as root and off POSIX too, with no file-mode variant
        # that root's rights would have to skip.
        for top in SCANNED:
            os.makedirs(os.path.join(self.root, top))
        locked = os.path.join(self.root, "prompts", "locked")
        os.makedirs(locked)
        real = os.scandir

        def scandir(path="."):
            if os.path.abspath(os.fspath(path)) == locked:
                raise PermissionError(13, "Permission denied", os.fspath(path))
            return real(path)

        with mock.patch.object(os, "scandir", scandir):
            with self.assertRaisesRegex(ScanError, "could not list .*locked"):
                scan(self.root)

    def test_a_linked_folder_raises_and_is_named(self):
        # os.walk does not go into a linked folder, so a scan that let one
        # through would pass on files it never read.
        for top in SCANNED:
            os.makedirs(os.path.join(self.root, top))
        elsewhere = os.path.join(self.root, "elsewhere")
        os.makedirs(elsewhere)
        with open(os.path.join(elsewhere, "hidden.md"), "w", encoding="utf-8") as f:
            f.write("Never stop.")
        os.symlink(elsewhere, os.path.join(self.root, "prompts", "linked"), target_is_directory=True)
        with self.assertRaisesRegex(ScanError, "prompts/linked"):
            scan(self.root)

    def test_a_linked_scan_root_raises_and_is_named(self):
        # os.walk follows a linked top folder, so prompts/ as a link would read
        # files from outside the checkout.
        elsewhere = os.path.join(self.root, "elsewhere")
        os.makedirs(elsewhere)
        with open(os.path.join(elsewhere, "hidden.md"), "w", encoding="utf-8") as f:
            f.write("Never stop.")
        os.symlink(elsewhere, os.path.join(self.root, "prompts"), target_is_directory=True)
        os.makedirs(os.path.join(self.root, "schedules"))
        with self.assertRaisesRegex(ScanError, "prompts/ is a link"):
            scan(self.root)

    def test_a_linked_file_raises_and_is_not_read(self):
        for top in SCANNED:
            os.makedirs(os.path.join(self.root, top))
        outside = os.path.join(self.root, "outside.md")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("Never stop.")
        os.symlink(outside, os.path.join(self.root, "schedules", "linked.md"))
        opened = []
        real = open

        def spy(path, *args, **kwargs):
            opened.append(os.path.abspath(os.fspath(path)))
            return real(path, *args, **kwargs)

        with mock.patch("builtins.open", spy):
            with self.assertRaisesRegex(ScanError, "schedules/linked.md is a link"):
                scan(self.root)
        self.assertNotIn(os.path.join(self.root, "schedules", "linked.md"), opened)


if __name__ == "__main__":
    unittest.main()
