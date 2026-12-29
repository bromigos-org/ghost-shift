"""The overdue-rules report for the lead's triage (agentlib/overduerules.py,
scripts/overdue_rules_report.py; control#4432).

Fixed date: the report runs on 2026-12-22. The doctor's state is made by the
doctor's own code (`update_state`, then its issue round trip, as
tests/test_doctor_rule_renewal.py does), so `check_renewals` has the shape
the doctor writes. The owners' learning view is a response recorded from the
session store's real code on PostgreSQL (fixtures/overdue_rules/
learning_view.json, recorded 2026-12-22 by record_learning_view.py beside
it): a lesson that fired 3 times past its renewal day, one due today, one in
date, and one written before renewal tracking.
"""

import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from agentlib import doctor, overduerules, schedroute, trackeritems  # noqa: E402
import overdue_rules_report  # noqa: E402
sys.path.insert(0, str(ROOT / "sessions"))
import learning  # noqa: E402  (the session store's own lesson code)

TODAY = date(2026, 12, 22)
OLD = datetime(2026, 11, 1, 9, tzinfo=timezone.utc)        # renew_by 2026-12-01: overdue
EDGE = datetime(2026, 11, 22, 9, tzinfo=timezone.utc)      # renew_by 2026-12-22: due today, still in date
FRESH = datetime(2026, 12, 10, 9, tzinfo=timezone.utc)     # renew_by 2027-01-09: in date


def check(name):
    def run(github, lab):
        return [doctor.Finding(f"{name}:{repo}", name, "slow", f"{name} fired", "A problem", [], "none", repo, {})
                for repo in github.get(name, [])]
    return name, run


def doctor_state() -> dict:
    """`old_rule` registered on 11-01 and fired on two days; `edge_rule` on
    11-22, never fired; `fresh_rule` on 12-10, fired once."""
    old, edge, fresh = check("old_rule"), check("edge_rule"), check("fresh_rule")

    def save(previous, when, checks, fired):
        findings, problems = doctor.run_checks({"checks": [name for name, _ in checks], **fired}, None)
        assert not problems, problems
        state, _ = doctor.update_state(previous, findings, when)
        return doctor.read_state(doctor.render_issue(state, findings, "observe", "", []))

    with patch.object(doctor, "CHECKS", (*doctor.CHECKS, old)):
        state = save({}, OLD, [old], {})
        state = save(state, OLD + timedelta(days=1), [old], {"old_rule": ["app"]})
        state = save(state, OLD + timedelta(days=2), [old], {"old_rule": ["app", "web"]})
    with patch.object(doctor, "CHECKS", (*doctor.CHECKS, old, edge)):
        state = save(state, EDGE, [old, edge], {})
    with patch.object(doctor, "CHECKS", (*doctor.CHECKS, old, edge, fresh)):
        state = save(state, FRESH, [old, edge, fresh], {"fresh_rule": ["app"]})
    # The doctor registers every check of its own too; keep the three here.
    state["check_renewals"] = {name: state["check_renewals"][name] for name in ("old_rule", "edge_rule", "fresh_rule")}
    return state


RECORDED_VIEW = ROOT / "tests" / "fixtures" / "overdue_rules" / "learning_view.json"


def learning_view() -> dict:
    """The owners' learning view as the real store answered it."""
    return json.loads(RECORDED_VIEW.read_text(encoding="utf-8"))


def lessons_of(view: dict, kind: str) -> list:
    return next(k for k in view["kinds"] if k["kind"] == kind)["lessons"]


class _FrozenDict(dict):
    def _refuse(self, *args, **kwargs):
        raise TypeError("a stored entry was changed")
    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _refuse


class _FrozenList(list):
    def _refuse(self, *args, **kwargs):
        raise TypeError("a stored entry was changed")
    __setitem__ = __delitem__ = append = extend = insert = pop = remove = clear = sort = reverse = __iadd__ = __imul__ = _refuse


def frozen(value):
    """A deep copy of `value` whose dicts and lists raise on any write."""
    if isinstance(value, dict):
        return _FrozenDict({key: frozen(item) for key, item in value.items()})
    if isinstance(value, list):
        return _FrozenList(frozen(item) for item in value)
    return value


class Rows:
    """Stands in for the store's database connection only: it answers
    `lessons_for`'s one SELECT with the rows given, in its column order
    (words, meaning, created_at, renew_by, fire_count, id; sessions/learning.py:282)."""
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params):
        assert sql.startswith("SELECT words, meaning, created_at, renew_by, fire_count, id FROM lesson"), sql
        return self

    def fetchall(self):
        return list(self.rows)


class OverdueRulesReportTest(unittest.TestCase):
    def setUp(self):
        self.state, self.view = doctor_state(), learning_view()

    def test_lists_only_overdue_checks_and_lessons_with_fire_counts(self):
        result = overduerules.report(self.state, self.view, TODAY)
        self.assertEqual([(r["name"], r["renew_by"], r["fire_count"], r["days_overdue"]) for r in result["checks"]],
                         [("old_rule", "2026-12-01", 2, 21)])
        self.assertEqual([(r["card_kind"], r["words"], r["renew_by"], r["fire_count"], r["days_overdue"]) for r in result["lessons"]],
                         [("request.direction", "Use the house track.", "2026-12-01", 3, 21)])
        self.assertEqual(result["counts"], {"checks": 1, "lessons": 1})
        self.assertEqual(result["unreadable"], {"checks": 0, "lessons": 0})
        text = overduerules.markdown(result)
        self.assertIn("`old_rule`: renew by 2026-12-01 (21 days overdue), fired 2 times", text)
        self.assertIn("\"Use the house track.\" (written 2026-11-01): renew by 2026-12-01 (21 days overdue), fired 3 times", text)
        for in_date in ("edge_rule", "fresh_rule", "Prefer the smaller change", "Icons over words", "Keep the title short"):
            self.assertNotIn(in_date, text)

    def test_the_day_after_renewal_it_is_overdue(self):
        result = overduerules.report(self.state, self.view, TODAY + timedelta(days=1))
        self.assertEqual([r["name"] for r in result["checks"]], ["old_rule", "edge_rule"])
        self.assertEqual([r["words"] for r in result["lessons"]], ["Use the house track.", "Prefer the smaller change."])

    def test_unreadable_entries_are_counted_not_guessed(self):
        state = copy.deepcopy(self.state)
        state["check_renewals"]["broken"] = {"added_on": "2026-01-01", "renew_by": "soon", "fire_count": 1}
        view = copy.deepcopy(self.view)
        lessons_of(view, "request.direction").append({"words": "x", "meaning": None, "at": "2026-01-01T00:00:00Z", "renew_by": "2026-01-31", "fire_count": -1})
        result = overduerules.report(state, view, TODAY)
        self.assertEqual(result["unreadable"], {"checks": 1, "lessons": 1})
        self.assertNotIn("broken", [r["name"] for r in result["checks"]])
        self.assertIn("Not read", overduerules.markdown(result))

    def test_routes_to_the_lead_for_triage_not_the_owner(self):
        result = overduerules.report(self.state, self.view, TODAY)
        self.assertEqual(result["route"], {"to": "lead", "for": "triage", "labels": ["for:lead"]})
        [entry] = overduerules.lead_entries(result, "agents", "https://github.com/acme/agents/actions/runs/1")
        self.assertEqual(entry["labels"], ["for:lead"])
        self.assertNotIn("needs-owner", entry["labels"])
        self.assertEqual(entry["assignee"], "")
        self.assertIn("It goes to the lead", entry["text"])
        self.assertIn("Nothing here is the owner's.", entry["text"])
        self.assertTrue(schedroute.IDENTITY_RE.fullmatch(entry["identity"]))
        self.assertTrue(entry["identity"].endswith("/20261221"), "keyed by the week's Monday")
        self.assertIsNotNone(trackeritems.item(entry["identity"], "BROMI", entry["title"], entry["text"], entry["labels"]),
                             "a tracker item the broker's create route takes")
        later = overduerules.report(self.state, self.view, TODAY + timedelta(days=2))
        later["checks"], later["lessons"], later["counts"] = result["checks"], result["lessons"], result["counts"]
        self.assertEqual(overduerules.lead_entries(later, "agents")[0]["identity"], entry["identity"], "one ticket a week for the same set")

    def test_nothing_overdue_asks_the_lead_nothing(self):
        result = overduerules.report(self.state, self.view, date(2026, 11, 20))
        self.assertEqual(result["counts"], {"checks": 0, "lessons": 0})
        self.assertEqual(overduerules.lead_entries(result, "agents"), [])

    def test_leaves_stored_entries_unchanged(self):
        """The stored entries are handed in frozen: any write to them (a
        fire count, a renewal date, a sort or a pop) raises, so a report
        that changed what it read fails here rather than passing quietly."""
        state, view = copy.deepcopy(self.state), copy.deepcopy(self.view)
        frozen_state, frozen_view = frozen(self.state), frozen(self.view)
        result = overduerules.report(frozen_state, frozen_view, TODAY)
        overduerules.lead_entries(result, "agents")
        overduerules.markdown(result)
        self.assertEqual(result["counts"], {"checks": 1, "lessons": 1}, "it read the frozen entries")
        self.assertEqual(frozen_state, state)
        self.assertEqual(frozen_view, view)
        with self.assertRaises(TypeError):
            frozen_state["check_renewals"]["old_rule"]["fire_count"] = 99   # the guard itself bites

    def test_the_recorded_view_has_the_shape_the_store_writes(self):
        """The learning view fixture against the store's own code: each lesson
        comes from sessions/learning.py `lessons_for` (the rows of its SELECT,
        sessions/learning.py:282), owners only (sessions/sessions.py
        `learning_view`, the `GET /v1/t/{t}/learning` route). A tracked lesson
        carries words, meaning, at, renew_by and fire_count; one written before
        renewal tracking has no renew_by (NULL in the table) and so neither;
        anyone not an owner gets words None and no renewal fields."""
        tracked = learning.lessons_for(Rows([("Use the house track.", None, OLD, date(2026, 12, 1), 3, "lsn_a")]), "t", "request.direction")
        untracked = learning.lessons_for(Rows([("Keep the title short.", None, OLD - timedelta(days=60), None, None, "lsn_c")]), "t", "request.direction")
        self.assertEqual(tracked, [{"words": "Use the house track.", "meaning": None, "at": "2026-11-01T09:00:00Z",
                                    "renew_by": "2026-12-01", "fire_count": 3}])
        self.assertEqual(untracked, [{"words": "Keep the title short.", "meaning": None, "at": "2026-09-02T09:00:00Z"}])
        recorded = [lesson for kind in self.view["kinds"] for lesson in kind["lessons"]]
        self.assertIn(tracked[0], recorded, "the recorded overdue lesson is what the store's code makes of its row")
        self.assertIn(untracked[0], recorded, "the recorded untracked lesson has no renewal fields, as the store writes it")
        for lesson in recorded:
            self.assertIn(set(lesson), ({"words", "meaning", "at"}, {"words", "meaning", "at", "renew_by", "fire_count"}))
        # What the store gives a member who is not an owner: no words and no
        # renewal fields (sessions/sessions.py learning_view); nothing is overdue.
        member = copy.deepcopy(self.view)
        for kind in member["kinds"]:
            kind["lessons"] = [{"words": None, "meaning": x["meaning"], "at": x["at"]} for x in kind["lessons"]]
        self.assertEqual(overduerules.report(None, member, TODAY)["counts"], {"checks": 0, "lessons": 0})

    def many(self, n=120):
        """The doctor's state with `n` more overdue checks and the view with
        `n` more overdue lessons, each with its own fire count."""
        state, view = copy.deepcopy(self.state), copy.deepcopy(self.view)
        for i in range(n):
            state["check_renewals"][f"rule_{i:03d}"] = {"added_on": "2026-10-01", "renew_by": "2026-10-31", "fire_count": 1000 + i}
        recorded = lessons_of(view, "request.direction")
        overdue = next(lesson for lesson in recorded if lesson["words"] == "Use the house track.")
        recorded += [{**overdue, "words": f"Lesson number {i:03d}.", "fire_count": 2000 + i,
                      "at": (OLD - timedelta(minutes=i + 1)).isoformat().replace("+00:00", "Z")} for i in range(n)]
        return state, view

    def test_many_overdue_rules_are_all_kept(self):
        state, view = self.many()
        result = overduerules.report(state, view, TODAY)
        self.assertEqual(result["counts"], {"checks": 121, "lessons": 121})
        self.assertEqual(len(result["checks"]), 121)
        self.assertEqual(len(result["lessons"]), 121)
        text = overduerules.markdown(result)
        entries = overduerules.lead_entries(result, "agents")
        self.assertGreater(len(entries), 1, "too many rules for one tracker item: split, not cut")
        joined = "\n".join(e["text"] for e in entries)
        for i in range(120):
            self.assertIn(f"`rule_{i:03d}`: renew by 2026-10-31 (52 days overdue), fired {1000 + i} times", text)
            self.assertIn(f"`rule_{i:03d}`: renew by 2026-10-31 (52 days overdue), fired {1000 + i} times", joined)
            self.assertIn(f"\"Lesson number {i:03d}.\"", text)
            self.assertRegex(joined, f"\"Lesson number {i:03d}.\" \\(written [0-9-]+\\): renew by 2026-12-01 \\(21 days overdue\\), fired {2000 + i} times")
        self.assertNotIn("…", joined)
        self.assertEqual(len({e["identity"] for e in entries}), len(entries))
        for n, entry in enumerate(entries, 1):
            self.assertEqual(entry["labels"], ["for:lead"])
            self.assertIn(f"(part {n} of {len(entries)})", entry["title"])
            self.assertTrue(entry["identity"].endswith("/20261221"))
            self.assertLessEqual(len(entry["text"]), trackeritems.MAX_TEXT_CHARS)
            self.assertIsNotNone(trackeritems.item(entry["identity"], "BROMI", entry["title"], entry["text"], entry["labels"]))

    def test_a_later_rule_changes_the_key(self):
        state, view = self.many()
        keys = [e["identity"] for e in overduerules.lead_entries(overduerules.report(state, view, TODAY), "agents")]
        self.assertEqual(keys, [e["identity"] for e in overduerules.lead_entries(overduerules.report(state, view, TODAY - timedelta(days=1)), "agents")],
                         "the same set in the same week: the same keys")
        changed = copy.deepcopy(state)
        changed["check_renewals"]["rule_119"]["renew_by"] = "2026-11-02"
        other = [e["identity"] for e in overduerules.lead_entries(overduerules.report(changed, view, TODAY), "agents")]
        self.assertTrue(set(keys).isdisjoint(other), "a rule past the 50th changed: another key")
        relesson = copy.deepcopy(view)
        lessons_of(relesson, "request.direction")[-1]["words"] = "Lesson number 119, said again."
        other = [e["identity"] for e in overduerules.lead_entries(overduerules.report(state, relesson, TODAY), "agents")]
        self.assertTrue(set(keys).isdisjoint(other))
        dropped = copy.deepcopy(state)
        del dropped["check_renewals"]["rule_119"]
        other = [e["identity"] for e in overduerules.lead_entries(overduerules.report(dropped, view, TODAY), "agents")]
        self.assertTrue(set(keys).isdisjoint(other))

    def test_a_lesson_changed_past_the_shown_words_changes_the_key(self):
        """Two versions of a lesson that agree on their first 160 characters
        and differ after them are different sets of overdue rules."""
        prefix = "Prefer the house track when a ghost asks which way to go, " * 4
        keys = []
        for ending in ("and say why.", "unless the owner said otherwise."):
            view = copy.deepcopy(self.view)
            next(lesson for lesson in lessons_of(view, "request.direction") if lesson["words"] == "Use the house track.")["words"] = prefix + ending
            result = overduerules.report(self.state, view, TODAY)
            self.assertEqual(result["lessons"][0]["words"], prefix + ending, "the report keeps the lesson's whole words")
            keys.append([e["identity"] for e in overduerules.lead_entries(result, "agents")])
        self.assertTrue(set(keys[0]).isdisjoint(keys[1]))

    def test_an_oversized_rule_keeps_its_name_and_fire_count(self):
        """A rule whose name or words alone would not fit one tracker item is
        shortened in the words, never cut before its fire count."""
        state, view = copy.deepcopy(self.state), copy.deepcopy(self.view)
        long_name = "rule_" + "x" * (trackeritems.MAX_TEXT_CHARS * 2)
        state["check_renewals"][long_name] = {"added_on": "2026-10-01", "renew_by": "2026-10-31", "fire_count": 4321}
        next(lesson for lesson in lessons_of(view, "request.direction") if lesson["words"] == "Use the house track.")["words"] = "word " * 3000
        result = overduerules.report(state, view, TODAY)
        self.assertIn(long_name, [r["name"] for r in result["checks"]])
        entries = overduerules.lead_entries(result, "agents")
        joined = "\n".join(e["text"] for e in entries)
        self.assertRegex(joined, r"`rule_x+…`: renew by 2026-10-31 \(52 days overdue\), fired 4321 times")
        self.assertRegex(joined, r"\"(word )+word…\" \(written 2026-11-01\): renew by 2026-12-01 \(21 days overdue\), fired 3 times")
        self.assertIn("`old_rule`: renew by 2026-12-01 (21 days overdue), fired 2 times", joined)
        for entry in entries:
            self.assertLessEqual(len(entry["text"]), trackeritems.MAX_TEXT_CHARS)
            self.assertNotIn("…\n\nFor the system", entry["text"], "the details were not cut at the end")
            self.assertIsNotNone(trackeritems.item(entry["identity"], "BROMI", entry["title"], entry["text"], entry["labels"]))

    def test_malformed_dates_are_unreadable(self):
        state, view = copy.deepcopy(self.state), copy.deepcopy(self.view)
        for i, bad in enumerate(("2026-12-01invalid", "2026-12-01T00:00:00", " 2026-12-01", "2026-12-1", "2026-13-01")):
            state["check_renewals"][f"bad_{i}"] = {"added_on": "2026-11-01", "renew_by": bad, "fire_count": 1}
            lessons_of(view, "request.design").append({"words": f"bad {i}", "meaning": None, "at": "2026-11-01T00:00:00Z", "renew_by": bad, "fire_count": 1})
        result = overduerules.report(state, view, TODAY)
        self.assertEqual(result["unreadable"], {"checks": 5, "lessons": 5})
        self.assertEqual([r["name"] for r in result["checks"]], ["old_rule"])
        self.assertEqual([r["words"] for r in result["lessons"]], ["Use the house track."])

    def test_command_prints_the_report_from_saved_files(self):
        state = copy.deepcopy(self.state)
        body = doctor.render_issue(state, [], "observe", "", [])
        with tempfile.TemporaryDirectory() as folder:
            issue, view = os.path.join(folder, "doctor.md"), os.path.join(folder, "learning.json")
            Path(issue).write_text(body, encoding="utf-8")
            Path(view).write_text(json.dumps(self.view), encoding="utf-8")
            before = (Path(issue).read_bytes(), Path(view).read_bytes())
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(overdue_rules_report.main(["--doctor", issue, "--learning", view, "--today", "2026-12-22", "--json"]), 0)
            printed = json.loads(out.getvalue())
            self.assertEqual([r["name"] for r in printed["report"]["checks"]], ["old_rule"])
            self.assertEqual(printed["lead_entries"][0]["labels"], ["for:lead"])
            self.assertEqual((Path(issue).read_bytes(), Path(view).read_bytes()), before, "the files it read are unchanged")
            Path(view).write_text("not json", encoding="utf-8")
            with redirect_stdout(io.StringIO()), patch("sys.stderr", io.StringIO()):
                self.assertEqual(overdue_rules_report.main(["--learning", view]), 2)


if __name__ == "__main__":
    unittest.main()
