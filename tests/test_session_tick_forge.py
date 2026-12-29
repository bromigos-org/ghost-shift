"""The session store's run on the lab's forge (scripts/session_tick.py; docs/sessions.md, "What the forge's tick hands over").

No network: the broker and the store behind it are a dictionary."""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import gzip
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import ledgers_fetch  # noqa: E402
import session_tick  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

BROKER = "http://broker:8080"
PART = 40


class Case(unittest.TestCase):
    def setUp(self):
        self.files, self.markers, self.run_id, self.later, self.kept_at = {}, set(), 0, None, {}
        self.enterContext(mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "AGENT_BROKER_URL": BROKER, "GITHUB_EVENT_NAME": "schedule"}))
        self.enterContext(mock.patch.object(session_tick, "ledger_post", side_effect=self.post))
        self.enterContext(mock.patch.object(session_tick, "held_keys", side_effect=lambda _b, _a, keys: (self.markers & set(keys), "")))
        self.dir = self.enterContext(tempfile.TemporaryDirectory())

    def post(self, _broker, path, body):
        if path == session_tick.INPUT_ROUTE:
            self.files[self.run_id] = base64.b64decode(body["gz"])
            self.assertEqual((set(body), hashlib.sha256(self.files[self.run_id]).hexdigest()), ({"schema", "sha256", "gz"}, body["sha256"]))
            return {"schema": 1, "result": "kept"}
        if "run" not in body:
            return {"schema": 1, "runs": [{"run": n, "attempt": 1, "kept_at": self.kept_at.get(n, "2026-12-26T05:00:00Z"), "bytes": len(f)} for n, f in sorted(self.files.items())]}
        found = self.files.get(body["run"])
        if self.later and body["from"]:
            found = self.later
        if found is None:
            return {"schema": 1, "missing": True}
        return {"schema": 1, "bytes": len(found), "sha256": hashlib.sha256(found).hexdigest(), "from": body["from"],
                "gz": base64.b64encode(found[body["from"]:body["from"] + PART]).decode()}

    def tick(self, run, **plan):
        """What tick.yml's two steps do."""
        self.run_id = run
        paths = [os.path.join(self.dir, name) for name in ("plan.json", "feed.json")]
        for path, what in zip(paths, ({"status": {"items": []}, **plan}, {"schema": 1, "generated_at": "2026-12-26T04:59:00Z"})):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(what, handle)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run), "ACT_OUTCOME": "success"}):
            session_tick.keep(*paths, self.dir)
        return session_tick.hand_over(self.dir)

    def covers(self):
        ticks, said = session_tick.pending_forge(BROKER)
        return [t.id for t in ticks], said


class HandsOver(Case):
    def test_what_a_tick_hands_over_comes_back_whole(self):
        self.tick(3, notices=["x" * 500])
        (tick,), _said = session_tick.pending_forge(BROKER)
        self.assertEqual((tick.id, tick.act, tick.plan["notices"], tick.feed["generated_at"]), (3, "success", ["x" * 500], "2026-12-26T04:59:00Z"))
        (first, *_rest) = session_tick.firing_events("acme", tick.run, tick.by)
        self.assertEqual((first["source"]["key"], first["payload"]["by"]), ("wakes/tick/3", "clock"))

    def test_every_one_the_store_has_no_marker_of_oldest_first(self):
        for run in (9, 10, 11):
            self.tick(run)
        self.assertEqual(self.covers()[0], [9, 10, 11], "with no marker yet every tick counts, the first after the switch too")
        self.markers = {"wakes/tick/9"}
        self.assertEqual(self.covers()[0], [10, 11])
        self.markers = {"wakes/tick/10"}
        self.assertEqual(self.covers()[0], [9, 11], "9 was handed over late, in the same second as 10 or whenever")
        self.kept_at[10] = "2026-12-26T05:30:00Z"
        self.assertEqual(self.covers()[0], [9, 11], "10 was handed over twice: once is enough, and it hides no other")
        self.markers = {"wakes/tick/10", "wakes/tick/11"}
        self.assertEqual(self.covers(), ([], ["Tick 9's file came after tick 11 was covered: it goes with the next tick's."]), "never as the newest word")
        self.tick(12)
        self.assertEqual(self.covers()[0], [9, 12])
        del self.files[12]
        self.markers = {f"wakes/tick/{n}" for n in (9, 10, 11)}
        self.assertEqual(self.covers(), ([], ["The session store has every tick up to 11: nothing new."]))

    def test_one_that_cannot_be_read_is_passed_over_and_said(self):
        for run in (1, 2, 3):
            self.tick(run)
        self.files[2] = b"no gzip"
        ids, said = self.covers()
        self.assertEqual((ids, len(said), said[0][:11]), ([1, 3], 1, "::warning::"))
        self.files[2] = self.files[1]
        self.assertEqual(self.covers()[0], [1, 3], "another run's file")
        self.files = {1: self.files[1]}
        self.later = self.files[1] + b"x"
        self.assertEqual(self.covers()[0], [], "a later attempt's file came in between two parts")
        self.files[1] = gzip.compress(b"[" * 200000)
        self.later = None
        self.assertEqual((self.covers()[0], "passed over" in self.covers()[1][0]), ([], True), "nested too deep to be read")

    def test_it_stops_before_one_the_store_did_not_give(self):
        for run in (1, 2, 3):
            self.tick(run)
        real = self.post

        def post(broker, path, body):
            if body.get("run") == 2:
                raise session_tick.NotSent("the store is away")
            return real(broker, path, body)
        with mock.patch.object(session_tick, "ledger_post", side_effect=post):
            ids, said = self.covers()
        self.assertEqual((ids, "the next run starts there" in said[0]), ([1], True))
        self.markers = {"wakes/tick/1"}
        self.assertEqual(self.covers()[0], [2, 3], "none was lost")

    def test_not_knowing_what_is_held_covers_nothing(self):
        self.tick(1)
        with mock.patch.object(session_tick, "held_keys", return_value=(None, "away")), self.assertRaises(session_tick.NotSent):
            session_tick.pending_forge(BROKER)

    def test_only_on_the_forge(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}), self.assertRaises(session_tick.NotSent):
            self.tick(1)
        self.assertEqual(self.files, {})


class NoGitHub(Case):
    def test_every_read_is_one_github_could_not_answer(self):
        gh = session_tick.NoGitHub()
        for read in (gh.issues, gh.workflow_runs, gh.pull, gh.get):
            with self.assertRaises(GitHubError):
                read("acme", "control")
        with mock.patch.dict(os.environ, {"GITHUB_REF_NAME": "main"}):
            self.assertEqual(session_tick.Reader(gh, fg.cfg(), fg.NOW, False).branch, "main")

    def test_a_run_needs_no_token_copies_nothing_and_covers_the_ticks(self):
        self.tick(5)
        cfg, covered = dataclasses.replace(fg.cfg(), accounts_source="broker"), []
        self.enterContext(mock.patch.object(session_tick.config, "load", return_value=cfg))
        self.enterContext(mock.patch.object(session_tick.runtime, "require_control_repo"))
        self.enterContext(mock.patch.object(session_tick.runtime, "github_from_env", side_effect=AssertionError("no GitHub token on the forge")))
        self.enterContext(mock.patch.object(session_tick.Reader, "use_store", return_value="store"))
        self.enterContext(mock.patch.object(session_tick, "cover", side_effect=lambda r, _b, _t, ticks, **_k: (covered.extend(t.id for t in ticks) or [t.id for t in ticks], {}, 0)))
        self.enterContext(mock.patch.object(session_tick, "copy_ledger", side_effect=AssertionError("the store has the lines themselves")))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        words = session_tick.run(False)
        self.assertEqual(covered, [5])
        self.assertIn("Nothing is copied on the forge", words)
        self.markers = {"wakes/tick/5"}
        self.assertIn("nothing new", session_tick.run(False))

    def reader(self, **complete):
        reader = session_tick.Reader(session_tick.NoGitHub(), fg.cfg(), datetime(2026, 12, 26, 11, 5, tzinfo=timezone.utc), False)
        line = {"key": "gh-7", "comment_id": 7, "body": "<!-- agent-start repo=app issue=1 run=5 -->", "author": "github-actions[bot]",
                "at": "2026-12-26T09:00:00Z", "mirror_issue": 23, "month": "2026-12"}
        part = {"schema": 1, "ledger": "runs", "months": ["2026-12", "2026-11"], "lines": [line],
                "complete": {"watermark": 7, "at": "2026-12-26T11:00:00Z", "refused": [], **complete}}

        def fetch(_broker, name, _now):
            if name != "runs":
                raise ledgers_fetch.NotDone("away")
            return part
        with mock.patch.object(ledgers_fetch, "fetch_ledger", side_effect=fetch), mock.patch.object(ledgers_fetch, "attach_refused"):
            self.assertIn("1 of", reader.use_store(BROKER), "in the hour of GitHub's whole comparison too")
        return reader

    def test_a_ledger_whose_newest_lines_are_on_github_is_not_read_as_if_whole(self):
        reader = self.reader()
        self.assertEqual((reader.comments("Runs"), reader.failed), ([], {"Runs"}))
        self.assertIn("newest lines are on GitHub", reader.warnings[-1])
        reader.comments("Lead")
        self.assertIn("no copy", reader.warnings[-1])

    def test_a_ledger_the_store_has_whole_is_read_and_a_line_it_refuses_is_said(self):
        # Written to the store alone since 10:00, and copied whole after that.
        reader = self.reader(refused=[{"id": 6, "at": "2026-12-25T09:00:00Z", "month": "2026-12"}])
        reader.parts["runs"]["sources"] = [{"source": "github", "from": None, "to": "2026-12-26T10:00:00Z"}, {"source": "store", "from": "2026-12-26T10:00:00Z", "to": None}]
        self.assertEqual([c["id"] for c in reader.comments("Runs")], [7])
        self.assertIn("left out (6)", reader.warnings[-1])

    def test_a_run_nobody_here_knows_wrote_no_line_and_stops_nothing(self):
        reader = self.reader()
        self.assertEqual({reader.ok(n, ("tick.yml",), None) for n in range(1, session_tick.RUN_ASKS_MOST + 50)}, {False})

    def test_the_ring_rings_nothing(self):
        cfg = dataclasses.replace(fg.cfg(), accounts_source="broker")
        with mock.patch.object(session_tick.config, "load", return_value=cfg), mock.patch.object(session_tick.runtime, "github_from_env", side_effect=AssertionError):
            self.assertIn("its own schedule", session_tick.ring())


if __name__ == "__main__":
    unittest.main()
