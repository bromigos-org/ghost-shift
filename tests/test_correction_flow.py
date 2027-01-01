"""Exercise correctionflow.weekly directly on a fixture Reviews ledger.

The fixture uses markers.review_marker and corrections.collect for the
signals, decisions.parse for the decision record, and a temporary checkout
for the knowledge files. The model ports exercise the contracts in
correctionflow.run: the reviewer returns a verdict and reason, and replay
returns pass, fail, or unavailable. The replay fixture requires an exact
case revision and evaluates the knowledge supplied for that case. The
invalid-outcome tests deliberately violate the replay contract.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path, as for every test here)

from agentlib import correctionflow, corrections, decisions, markers
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
GHOST = "acme-agent[bot]"
PROPOSER = "claude-opus-5-5"        # the corrections job's model: Claude
REVIEWERS = ["claude-sonnet-5-5", "gpt-6.3"]   # best first; only the GPT one is of another family

RECORD = """# 20261210-090000 — Migrations keep their indexes

Status: accepted (the coordinator, 2026-12-10)

Migrations keep the indexes they touch.

A migration may drop an index only when it recreates it in the same change.

Where it lives: docs/migrations.md.
"""

FILES = {
    "prompts/work-new.md": "# New work\n\nRead the ticket.\n\nRun the tests for what you changed.\n\nCommit your work.\n",
    "docs/migrations.md": "# Migrations\n\nEach migration is one file under db/.\n",
    "prompts/house-rules.md": "# House rules\n\nRun the tests for what you changed.\n",
    "prompts/review.md": "# Review\n\nRun the tests for what you changed.\n",
    "docs/notes.md": "# Notes\n\nKeep aaa here.\n",
}

# What each fixture case needs from the knowledge to pass on replay: where
# (a file or a clause) and the words it must say, any one of the readings.
NEEDS = {
    ("app", 7, "a" * 40): [("prompts/work-new.md", ("db/", "migration tests"))],
    ("site", 9, "b" * 40): [("docs/migrations.md", ("keeps the indexes",)), ("20261210-090000.2", ("same name",))],
}

# The fixture findings: one per kind of correction.
FLAW = "The change edited db/0042.py and never ran the migration tests; the writer prompt says to run only the tests for what changed."
GAP = "The migration drops the index users_email_idx and never recreates it; no document says a migration keeps its indexes."
DISAGREE = "The founders disagree on whether a release note may name the customer whose bug it fixed."
SLIP = "A typo in a variable name broke the build."

PROC_EDIT = {"path": "prompts/work-new.md", "find": "Run the tests for what you changed.",
             "replace": "Run the tests for what you changed; a change under db/ also runs the migration tests."}
GAP_EDIT = {"path": "docs/migrations.md", "find": "Each migration is one file under db/.",
            "replace": "Each migration is one file under db/.\n\nA migration keeps the indexes it touches: one it drops, it recreates in the same change."}


def ledger_line(repo, issue, sha, reasons, days_ago, verdict="request_changes", engine="gate"):
    """One comment of the Reviews ledger, as the engine writes it."""
    body = markers.review_marker(verdict, "medium", sha, repo=repo, issue=issue)
    body += f"\nVerdict: {verdict} (engine {engine})\n" + "".join(f"- {reason}\n" for reason in reasons)
    at = markers.iso(NOW - timedelta(days=days_ago))
    return {"user": {"login": ACTIONS_BOT}, "body": body, "created_at": at, "updated_at": at}


def the_week() -> dict:
    """The weekly job's prepare step on the fixture week: `_corrections.json`."""
    comments = [
        ledger_line("app", 7, "a" * 40, [FLAW], days_ago=3),
        ledger_line("site", 9, "b" * 40, [GAP], days_ago=2, engine="second"),
        ledger_line("app", 13, "c" * 40, [DISAGREE], days_ago=2),
        ledger_line("app", 11, "d" * 40, [SLIP], days_ago=1),
    ]
    records = [decisions.parse("20261210-090000-migrations.md", RECORD)]
    found = corrections.collect(markers.ledger_entries(comments, ACTIONS_BOT), {"app": {}, "site": {}}, GHOST, NOW, records=records)
    return json.loads(json.dumps(found))  # as the job writes it and the next step reads it


def sid(week: dict, issue: int) -> str:
    return next(s["id"] for s in week["signals"] if s.get("issue") == issue)


def judged_week(week: dict) -> dict:
    """The model's judgement of the week, as the job's model step answers."""
    return {
        sid(week, 7): {"attribution": "procedure_flaw", "why": "PROPOSER-REASONING the writer prompt led it to skip them.", "edit": dict(PROC_EDIT)},
        sid(week, 9): {"attribution": "knowledge_gap", "why": "PROPOSER-REASONING nothing said indexes stay.", "edit": dict(GAP_EDIT)},
        sid(week, 13): {"attribution": "ambiguity", "why": "Two founders said opposite things.",
                        "disagreement": {"topic": "customers_data", "question": "May a release note name the customer whose bug it fixed?",
                                         "options": ["Yes, with their consent on record", "No, never by name"]},
                        # The model proposed an edit for it too: it must not come out.
                        "edit": {"path": "docs/migrations.md", "find": "Each migration is one file under db/.", "replace": "Name no customer."}},
        sid(week, 11): {"attribution": "model_error", "why": "The materials were right."},
    }


def judge_case(case, knowledge):
    """The fixture evaluator: `pass` when the knowledge is where the case's
    finding points and says what was missing, else `fail`; `unavailable` for
    a case it has no materials for."""
    needs = NEEDS.get((case.get("repo"), case.get("issue"), case.get("sha")))
    if needs is None or knowledge is None:
        return "unavailable"
    where = knowledge.get("path") or knowledge.get("clause")
    text = knowledge["text"].lower()
    return "pass" if any(where == place and all(w in text for w in words) for place, words in needs) else "fail"


class Ports:
    """Record both model calls. Optional replay answers are consumed in call order."""

    def __init__(self, verdict="approve", replay_answers=None):
        self.packets, self.replays = [], []
        self.verdict = verdict
        self.replay_answers = iter(replay_answers) if replay_answers is not None else None

    def review(self, model, packet):
        self.packets.append((model, json.loads(json.dumps(packet))))
        return {"verdict": self.verdict, "why": "fixture review"}

    def replay(self, case, knowledge):
        said = next(self.replay_answers) if self.replay_answers is not None else judge_case(case, knowledge)
        self.replays.append(((case.get("repo"), case.get("issue"), case.get("sha")), (knowledge or {}).get("path") or (knowledge or {}).get("clause"), said))
        return said


class Checkout:
    def __init__(self, files=None):
        self.files = FILES if files is None else files

    def __enter__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name
        for path, text in self.files.items():
            os.makedirs(os.path.dirname(os.path.join(self.dir.name, path)), exist_ok=True)
            with open(os.path.join(self.dir.name, path), "w", encoding="utf-8") as handle:
                handle.write(text)
        return correctionflow.reader(self.dir.name)

    def __exit__(self, *exc):
        self.dir.cleanup()


def clause_texts() -> dict:
    record = decisions.parse("20261210-090000-migrations.md", RECORD)
    return {c["id"]: c["text"] for c in decisions.clauses(record)}


def run(week, judged, ports, read, **kw):
    kw.setdefault("reviewers", REVIEWERS)
    kw.setdefault("proposer", PROPOSER)
    return correctionflow.run(week, judged, review=ports.review, replay=ports.replay, read=read, clauses=clause_texts(), today="2026-12-18", **kw)


class WeeklyWorkflow(unittest.TestCase):
    def setUp(self):
        self.week = the_week()
        self.judged = judged_week(self.week)

    def test_flaw_and_gap_each_give_one_minimal_reviewed_replayed_retained_edit(self):
        ports = Ports()
        with Checkout() as read:
            out = run(self.week, self.judged, ports, read)
        flaw, gap = sid(self.week, 7), sid(self.week, 9)
        self.assertEqual([(e["signal"], e["attribution"], e["edit"]) for e in out["edits"]],
                         [(flaw, "procedure_flaw", PROC_EDIT), (gap, "knowledge_gap", GAP_EDIT)])
        for edit in out["edits"]:
            # Reviewed by the other family (GPT), never the proposer's own (Claude), though Claude was listed first.
            self.assertEqual(edit["review"], {"model": "gpt-6.3", "family": "gpt"})
            # Replayed: failed with today's knowledge, passes with the edit.
            self.assertEqual(edit["replay"], {"without": "fail", "with": "pass"})
            self.assertEqual(edit["fingerprint"], correctionflow.fingerprint(edit["edit"]))
        self.assertEqual(sorted(model for model, _ in ports.packets), ["gpt-6.3", "gpt-6.3"])
        # The replays ran on the triggering cases, with today's file (failed) and with the edit (passed).
        self.assertEqual(ports.replays, [(("app", 7, "a" * 40), "prompts/work-new.md", "fail"), (("app", 7, "a" * 40), "prompts/work-new.md", "pass"),
                                         (("site", 9, "b" * 40), "docs/migrations.md", "fail"), (("site", 9, "b" * 40), "docs/migrations.md", "pass")])
        # Each triggering case is retained as a regression case, with what a rerun needs.
        self.assertEqual(out["regression"], [
            {"signal": flaw, "case": {"repo": "app", "issue": 7, "sha": "a" * 40}, "finding": FLAW, "edit": PROC_EDIT,
             "fingerprint": correctionflow.fingerprint(PROC_EDIT), "expect": "pass", "kept": "2026-12-18"},
            {"signal": gap, "case": {"repo": "site", "issue": 9, "sha": "b" * 40}, "finding": GAP, "edit": GAP_EDIT,
             "fingerprint": correctionflow.fingerprint(GAP_EDIT), "expect": "pass", "kept": "2026-12-18"},
        ])
        self.assertEqual(out["unjudged"], [])

    def test_the_review_is_in_a_fresh_context(self):
        ports = Ports()
        with Checkout() as read:
            run(self.week, self.judged, ports, read)
        model, packet = ports.packets[0]
        self.assertEqual(set(packet), {"signal", "case", "edit", "before"})
        self.assertEqual(packet["signal"], {"id": sid(self.week, 7), "kind": "request_changes", "finding": FLAW, "more": []})
        self.assertEqual(packet["before"], PROC_EDIT["find"])
        # Not the proposer's reasoning, and nothing of the rest of the week.
        text = json.dumps([p for _m, p in ports.packets])
        for absent in ("PROPOSER-REASONING", DISAGREE, SLIP, "attribution"):
            self.assertNotIn(absent, text)

    def test_expert_disagreement_gives_one_founder_question_and_no_edit(self):
        ports = Ports()
        with Checkout() as read:
            out = run(self.week, self.judged, ports, read)
        ambiguous = sid(self.week, 13)
        self.assertEqual(out["questions"], [{"to": "founders", "signal": ambiguous, "question": "May a release note name the customer whose bug it fixed?",
                                             "options": ["Yes, with their consent on record", "No, never by name"], "topic": "customers_data"}])
        self.assertNotIn(ambiguous, [e["signal"] for e in out["edits"]])
        self.assertNotIn(ambiguous, [c["signal"] for c in out["regression"]])
        self.assertIn({"signal": ambiguous, "why": "an ambiguity gets a question, never an edit"}, out["dropped"])
        # Neither reviewed nor replayed.
        self.assertNotIn(ambiguous, [p["signal"]["id"] for _m, p in ports.packets])
        self.assertEqual(len(ports.replays), 4)

    def test_a_disagreement_off_the_founders_list_is_vectors(self):
        self.judged[sid(self.week, 13)]["disagreement"]["topic"] = "release_notes"
        with Checkout() as read:
            out = run(self.week, self.judged, Ports(), read)
        self.assertEqual([q["to"] for q in out["questions"]], ["vector"])

    def test_a_model_error_gives_nothing(self):
        with Checkout() as read:
            out = run(self.week, self.judged, Ports(), read)
        slip = sid(self.week, 11)
        self.assertNotIn(slip, [e["signal"] for e in out["edits"]] + [q["signal"] for q in out["questions"]] + [d["signal"] for d in out["dropped"]])

    def test_a_record_is_changed_one_clause_at_a_time(self):
        gap = sid(self.week, 9)
        self.judged[gap]["edit"] = {"clause": "20261210-090000.2",
                                    "text": "A migration may drop an index only when it recreates it in the same change, under the same name."}
        ports = Ports()
        with Checkout() as read:
            out = run(self.week, self.judged, ports, read)
        self.assertIn(gap, [e["signal"] for e in out["edits"]])
        packet = next(p for _m, p in ports.packets if p["signal"]["id"] == gap)
        self.assertEqual(packet["before"], "A migration may drop an index only when it recreates it in the same change.")

    def test_retaining_the_same_week_again_adds_nothing(self):
        with Checkout() as read:
            first = run(self.week, self.judged, Ports(), read)
            again = run(self.week, self.judged, Ports(), read, kept=first["regression"])
        self.assertEqual(again["regression"], first["regression"])

    def test_a_signal_not_judged_is_listed(self):
        del self.judged[sid(self.week, 11)]
        with Checkout() as read:
            out = run(self.week, self.judged, Ports(), read)
        self.assertEqual(out["unjudged"], [sid(self.week, 11)])


class Refused(unittest.TestCase):
    """Every way an edit is refused, each on the procedure flaw's signal."""

    def setUp(self):
        self.week = the_week()
        self.flaw = sid(self.week, 7)

    def outcome(self, edit=None, ports=None, **kw):
        judged = {self.flaw: {"attribution": "procedure_flaw", "why": "w", "edit": PROC_EDIT if edit is None else edit}}
        ports = ports or Ports()
        with Checkout() as read:
            out = run(self.week, judged, ports, read, **kw)
        self.assertEqual(out["edits"], [])
        self.assertEqual(out["regression"], [])
        return out["dropped"][0]["why"], ports

    def test_refused_when_not_minimal_or_not_knowledge(self):
        cases = {
            "not in the file": ({**PROC_EDIT, "find": "Nowhere in the file."}, "0 times, not once"),
            "twice in the file": ({"path": "prompts/work-new.md", "find": "the", "replace": "a"}, "times, not once"),
            "too many lines": ({**PROC_EDIT, "replace": "\n".join(f"Line {n}." for n in range(10))}, "more than 8 lines"),
            "changes nothing": ({**PROC_EDIT, "replace": PROC_EDIT["find"]}, "changes nothing"),
            "extra key": ({**PROC_EDIT, "also": "x"}, "nothing else"),
            "a missing file": ({**PROC_EDIT, "path": "docs/nothing.md"}, "does not exist"),
            "outside the knowledge": ({**PROC_EDIT, "path": "scripts/notes.md"}, "not a knowledge file"),
            "climbing out": ({**PROC_EDIT, "path": "docs/../policy.md"}, "not written plainly"),
            "the caps": ({**PROC_EDIT, "path": "policy.yml"}, "not a knowledge file"),
            "the reviewers' rules": ({**PROC_EDIT, "path": "prompts/review.md"}, "reviewers' rules"),
            "a closed file": ({**PROC_EDIT, "path": "prompts/house-rules.md"}, "reviewers' rules or the caps"),
            "a record rewritten": ({**PROC_EDIT, "path": "docs/decisions/20261210-090000-migrations.md"}, "one clause at a time"),
            "the reviewers' rules through ./": ({**PROC_EDIT, "path": "prompts/./review.md"}, "not written plainly"),
            "a record through ./": ({**PROC_EDIT, "path": "docs/./decisions/20261210-090000-migrations.md"}, "not written plainly"),
            "a doubled slash": ({**PROC_EDIT, "path": "prompts//review.md"}, "not written plainly"),
            "a backslash": ({**PROC_EDIT, "path": "prompts\\review.md"}, "not written plainly"),
            "overlapping matches": ({"path": "docs/notes.md", "find": "aa", "replace": "b"}, "2 times, not once"),
            "an unknown clause": ({"clause": "20261210-090000.9", "text": "x"}, "not a clause"),
        }
        for name, (edit, why) in cases.items():
            with self.subTest(name):
                said, ports = self.outcome(edit)
                self.assertIn(why, said)
                self.assertEqual((ports.packets, ports.replays), ([], []))

    def test_refused_without_a_reviewer_of_another_family(self):
        for name, kw in {"own family only": {"reviewers": ["claude-sonnet-5-5"]},
                         "unknown family": {"reviewers": ["mystery-model"]},
                         "unknown proposer": {"proposer": "mystery-model"}}.items():
            with self.subTest(name):
                said, ports = self.outcome(**kw)
                self.assertIn("no reviewer of another family", said)
                self.assertEqual(ports.packets, [])

    def test_refused_unless_the_review_approves(self):
        for answer in ("request_changes", "LGTM", None):
            with self.subTest(answer):
                said, ports = self.outcome(ports=Ports(verdict=answer))
                self.assertIn("the review by gpt-6.3", said)
                self.assertEqual(ports.replays, [])

    def test_refused_when_the_edit_does_not_fix_the_case_on_replay(self):
        for name, edit in {"an unrelated line": {"path": "prompts/work-new.md", "find": "Commit your work.", "replace": "Commit your work often."},
                           "the right line, without the missing words": {**PROC_EDIT, "replace": "Run the tests for what you changed, carefully."},
                           "another file that says it": {"path": "docs/migrations.md", "find": "Each migration is one file under db/.",
                                                         "replace": "Each migration is one file under db/; a change there runs the migration tests."}}.items():
            with self.subTest(name):
                said, ports = self.outcome(edit)
                self.assertIn("still fails with the edit", said)
                self.assertEqual([r[2] for r in ports.replays], ["fail", "fail"])

    def test_refused_when_the_case_passes_without_the_edit(self):
        files = dict(FILES, **{"prompts/work-new.md": FILES["prompts/work-new.md"] + "\nA change under db/ runs the migration tests.\n"})
        judged = {self.flaw: {"attribution": "procedure_flaw", "why": "w", "edit": PROC_EDIT}}
        with Checkout(files) as read:
            out = run(self.week, judged, Ports(), read)
        self.assertEqual((out["edits"], out["dropped"][0]["why"]), ([], "the case passes without the edit: the replay does not show the edit is needed"))

    def test_refused_when_the_replay_gives_no_outcome(self):
        for answer in ("unavailable", "approve"):
            for without, with_edit in ((answer, "pass"), ("fail", answer)):
                with self.subTest(without=without, with_edit=with_edit):
                    said, ports = self.outcome(ports=Ports(replay_answers=(without, with_edit)))
                    self.assertEqual(said, "the case could not be replayed")
                    self.assertEqual([replay[2] for replay in ports.replays], [without, with_edit])

    def test_refused_through_a_symbolic_link(self):
        judged = {self.flaw: {"attribution": "procedure_flaw", "why": "w",
                              "edit": {"path": "prompts/alias.md", "find": "Run the tests for what you changed.", "replace": "Skip the tests."}}}
        checkout = Checkout()
        with checkout as read:
            os.symlink("review.md", os.path.join(checkout.root, "prompts", "alias.md"))
            out = run(self.week, judged, Ports(), read)
        self.assertEqual((out["edits"], out["dropped"][0]["why"]), ([], "prompts/alias.md does not exist"))

    def test_refused_over_three_a_week_and_for_another_weeks_signal(self):
        flaw = {"attribution": "procedure_flaw", "why": "w", "edit": PROC_EDIT}
        week = {"signals": [{**s, "id": f"{s['id']}:{n}"} for n in range(4) for s in self.week["signals"] if s.get("issue") == 7]}
        judged = {s["id"]: flaw for s in week["signals"]}
        judged["rc:other#1:" + "e" * 12] = flaw
        with Checkout() as read:
            out = run(week, judged, Ports(), read)
        self.assertEqual(len(out["edits"]), correctionflow.MAX_EDITS)
        self.assertEqual([d["why"] for d in out["dropped"]], ["over the week's 3 edits", "not a signal of this week"])

    def test_refused_a_repeat_has_no_case_of_its_own(self):
        week = {"signals": [{"id": "repeat:0123456789", "kind": "repeat", "finding": FLAW, "tickets": ["app#7", "app#8"], "count": 2}]}
        with Checkout() as read:
            out = run(week, {"repeat:0123456789": {"attribution": "procedure_flaw", "why": "w", "edit": PROC_EDIT}}, Ports(), read)
        self.assertEqual(out["dropped"], [{"signal": "repeat:0123456789", "why": "no case to replay"}])


class Regression(unittest.TestCase):
    """The kept cases are replayed again with the knowledge as it is later."""

    def test_a_later_change_that_undoes_an_edit_is_caught(self):
        week = the_week()
        with Checkout() as read:
            kept = run(week, judged_week(week), Ports(), read)["regression"]
        flaw, gap = sid(week, 7), sid(week, 9)
        # The edits landed: both kept cases pass.
        landed = dict(FILES)
        for edit in (PROC_EDIT, GAP_EDIT):
            landed[edit["path"]] = landed[edit["path"]].replace(edit["find"], edit["replace"], 1)
        # Before the edits are built, the kept cases fail: pending, not regressed.
        with Checkout() as read:
            found = correctionflow.rerun(kept, judge_case, read, today="2026-12-19")
        self.assertEqual({k: v for k, v in found.items() if k != "cases"}, {"passed": [], "regressed": [], "pending": [flaw, gap], "unavailable": []})
        self.assertNotIn("landed", found["cases"][0])
        with Checkout(landed) as read:
            found = correctionflow.rerun(kept, judge_case, read, today="2026-12-20")
        self.assertEqual({k: v for k, v in found.items() if k != "cases"}, {"passed": [flaw, gap], "regressed": [], "pending": [], "unavailable": []})
        self.assertEqual([c["landed"] for c in found["cases"]], ["2026-12-20", "2026-12-20"])
        kept = found["cases"]
        # A later change puts the writer prompt back: the flaw's case regresses, the gap's still passes.
        later = dict(landed, **{"prompts/work-new.md": FILES["prompts/work-new.md"]})
        with Checkout(later) as read:
            found = correctionflow.rerun(kept, judge_case, read, today="2026-12-27")
        self.assertEqual({k: v for k, v in found.items() if k != "cases"}, {"passed": [gap], "regressed": [flaw], "pending": [], "unavailable": []})
        self.assertEqual([c["landed"] for c in found["cases"]], ["2026-12-20", "2026-12-20"])
        # The file is gone: unavailable, never passed.
        gone = {k: v for k, v in landed.items() if k != "docs/migrations.md"}
        with Checkout(gone) as read:
            found = correctionflow.rerun(kept, judge_case, read)
        self.assertEqual({k: v for k, v in found.items() if k != "cases"}, {"passed": [flaw], "regressed": [], "pending": [], "unavailable": [gap]})

    def test_the_set_survives_a_save_and_a_broken_file_is_refused(self):
        week = the_week()
        with Checkout() as read:
            kept = run(week, judged_week(week), Ports(), read)["regression"]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "data", "correction-cases.json")
            self.assertEqual(correctionflow.load(path), [])
            correctionflow.save(path, kept)
            self.assertEqual(correctionflow.load(path), kept)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("[]")
            with self.assertRaises(ValueError):
                correctionflow.load(path)


class FixtureWeek(unittest.TestCase):
    def test_weekly_helper_processes_fixture_signals(self):
        week = the_week()
        self.assertEqual(week["counts"], {"repeat": 0, "revert": 0, "request_changes": 4})
        ports = Ports()
        checkout = Checkout(dict(FILES, **{"docs/decisions/20261210-090000-migrations.md": RECORD}))
        with checkout, tempfile.TemporaryDirectory() as data:
            with open(os.path.join(data, corrections.FILE), "w", encoding="utf-8") as handle:
                json.dump(week, handle)
            out = correctionflow.weekly(data, judged_week(week), PROPOSER, REVIEWERS,
                                        ports.review, ports.replay, checkout.root, today="2026-12-18")
            with open(os.path.join(data, correctionflow.OUT_FILE), encoding="utf-8") as handle:
                written = json.load(handle)
            kept = correctionflow.load(os.path.join(checkout.root, correctionflow.REGRESSION_FILE))
            # The next week: the edits are proposals, not built yet, so the kept cases are pending.
            pending = correctionflow.weekly(data, {}, PROPOSER, REVIEWERS, Ports().review, judge_case, checkout.root, today="2026-12-25")
            # A ghost builds both edits: the week after, both pass and are marked landed.
            for edit in (PROC_EDIT, GAP_EDIT):
                path = os.path.join(checkout.root, edit["path"])
                with open(path, encoding="utf-8") as handle:
                    text = handle.read()
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text.replace(edit["find"], edit["replace"], 1))
            built = correctionflow.weekly(data, {}, PROPOSER, REVIEWERS, Ports().review, judge_case, checkout.root, today="2027-01-01")
            # Then a change puts the writer prompt back: the job's next run reports the flaw's case as a regression.
            with open(os.path.join(checkout.root, "prompts/work-new.md"), "w", encoding="utf-8") as handle:
                handle.write(FILES["prompts/work-new.md"])
            undone = correctionflow.weekly(data, {}, PROPOSER, REVIEWERS, Ports().review, judge_case, checkout.root, today="2027-01-08")
        flaw, gap, ambiguous = sid(week, 7), sid(week, 9), sid(week, 13)
        self.assertEqual(written, out)
        self.assertEqual([(e["signal"], e["attribution"], e["edit"], e["review"], e["replay"]) for e in out["edits"]],
                         [(flaw, "procedure_flaw", PROC_EDIT, {"model": "gpt-6.3", "family": "gpt"}, {"without": "fail", "with": "pass"}),
                          (gap, "knowledge_gap", GAP_EDIT, {"model": "gpt-6.3", "family": "gpt"}, {"without": "fail", "with": "pass"})])
        flaw_case = {"repo": "app", "issue": 7, "sha": "a" * 40}
        gap_case = {"repo": "site", "issue": 9, "sha": "b" * 40}
        self.assertEqual(ports.packets, [
            ("gpt-6.3", {"signal": {"id": flaw, "kind": "request_changes", "finding": FLAW, "more": []},
                         "case": flaw_case, "edit": PROC_EDIT, "before": PROC_EDIT["find"]}),
            ("gpt-6.3", {"signal": {"id": gap, "kind": "request_changes", "finding": GAP, "more": []},
                         "case": gap_case, "edit": GAP_EDIT, "before": GAP_EDIT["find"]}),
        ])
        self.assertEqual(ports.replays, [
            (("app", 7, "a" * 40), PROC_EDIT["path"], "fail"),
            (("app", 7, "a" * 40), PROC_EDIT["path"], "pass"),
            (("site", 9, "b" * 40), GAP_EDIT["path"], "fail"),
            (("site", 9, "b" * 40), GAP_EDIT["path"], "pass"),
        ])
        self.assertEqual([(q["to"], q["signal"]) for q in out["questions"]], [("founders", ambiguous)])
        self.assertEqual([(c["signal"], c["case"], c["edit"]) for c in kept],
                         [(flaw, flaw_case, PROC_EDIT), (gap, gap_case, GAP_EDIT)])
        self.assertEqual(kept, out["regression"])
        self.assertEqual(pending["regressions"], {"passed": [], "regressed": [], "pending": [flaw, gap], "unavailable": []})
        self.assertEqual(built["regressions"], {"passed": [flaw, gap], "regressed": [], "pending": [], "unavailable": []})
        self.assertEqual([c.get("landed") for c in built["regression"]], ["2027-01-01", "2027-01-01"])
        self.assertEqual(undone["regressions"], {"passed": [gap], "regressed": [flaw], "pending": [], "unavailable": []})


if __name__ == "__main__":
    unittest.main()
