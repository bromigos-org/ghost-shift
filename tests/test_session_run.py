"""The session store's run (scripts/session_tick.py, sessions-tick.yml;
docs/sessions.md, "The session store's run"): the tick's session step, out
of the tick.

What these tests hold:

  * The tick keeps one file and decides nothing from the store: nothing
    after the old step in the tick read what it wrote, and nothing reads it
    now (`NothingReadsIt`).
  * The cursor is the store's own (the newest tick marker it holds), and a
    run covers every tick after it, in order (`Cursor`).
  * No event is lost or sent out of order when a run dies halfway or two
    runs overlap: every key reaches the store once, each tick's marker only
    after the tick's events, and no session's state goes back in time
    (`DiesOrOverlaps`).
  * The "gone, not waiting" rule (agents #480) still sees one complete
    `keeper.carried` per tick: a tick passed over makes no card gone, and a
    tick merged over is still covered (`GoneFromTheFeed`).
  * A line the store holds is not checked against GitHub again
    (`CheckedOnce`).

No network: GitHub and the broker (with a store behind it that keeps each
key once, as sessions/sessions.py does) are fakes."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse
import zipfile
from datetime import timedelta
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import session_tick  # noqa: E402
from agentlib import markers, sessionids, sessions  # noqa: E402

from test_session_tick import APP_ID, TENANT, Fixture  # noqa: E402

_spec = importlib.util.spec_from_file_location("keeping", os.path.join(ROOT, "sessions", "keeping.py"))
keeping = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(keeping)

BROKER = "http://broker:8080"


def read(*parts) -> str:
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def zipped(document: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(session_tick.INPUT_FILE, json.dumps(document))
    return out.getvalue()


class Store:
    """The session store behind the broker, as far as these tests need it:
    each (adapter, key) kept once (the same again is `duplicate`, other
    content `conflict`), a session's state applied only when it changed and
    is not older than the one it shows, and the held question."""

    def __init__(self):
        self.kept: dict = {}            # (adapter, key) -> digest
        self.appended: list = []        # every event appended, in order
        self.state: dict = {}           # session id -> (occurred_at, lane, phrase)
        self.applied: dict = {}         # session id -> [occurred_at of each state applied]
        self.dead_after = None          # events requests to answer before the broker stops answering
        self.on_event = None            # a hook: called with each event before it is kept

    @staticmethod
    def digest(event):
        return hashlib.sha256(json.dumps([event["type"], event["payload"]], sort_keys=True).encode()).hexdigest()

    def append(self, event) -> dict:
        if self.on_event:
            self.on_event(event)
        key = (event["source"]["adapter"], event["source"]["key"])
        if event["type"] == "state.changed":
            sid, at = event["session"]["id"], event["occurred_at"]
            now = self.state.get(sid)
            if now and (now[1], now[2]) == (event["payload"].get("lane"), event["payload"].get("phrase")):
                return {"status": "unchanged"}
            if now and at < now[0]:
                return {"status": "unchanged", "stale": True}
            if key in self.kept and self.kept[key] != self.digest(event):
                key = (key[0], f"{key[1]}#{len(self.appended)}")
            if key not in self.kept:
                self.state[sid] = (at, event["payload"].get("lane"), event["payload"].get("phrase"))
                self.applied.setdefault(sid, []).append(at)
        if key in self.kept:
            return {"status": "duplicate" if self.kept[key] == self.digest(event) else "conflict", "reason": "same_key_other_content"}
        self.kept[key] = self.digest(event)
        self.appended.append(dict(event, source=dict(event["source"], key=key[1])))
        return {"status": "appended"}

    def answer(self, request, max_bytes=None, timeout=None):
        path = urllib.parse.urlsplit(request.full_url).path
        body = json.loads(request.data) if request.data else {}
        if path == "/v1/sessions/held":
            return 200, {"schema": 1, "held": sorted(k for k in body["keys"] if (body["adapter"], k) in self.kept)}
        if path == "/v1/sessions/events":
            if self.dead_after is not None:
                if self.dead_after == 0:
                    raise OSError("the broker went away")
                self.dead_after -= 1
            return 200, {"receipts": [self.append(e) for e in body["events"]]}
        if path == "/v1/sessions/steers":
            return 200, {"results": [{"result": "present"} for _ in body["steers"]]}
        if path == "/v1/sessions/work-posts":
            # The line channels (agentlib/workposts.py): each key once.
            self.posts = getattr(self, "posts", {})
            results = []
            for post in body["posts"]:
                results.append({"key": post["key"], "result": "duplicate" if post["key"] in self.posts else "posted"})
                self.posts.setdefault(post["key"], post)
            return 200, {"results": results}
        if path == "/v1/sessions/edges":
            self.edges = body
            return 200, {"results": [{"result": "kept"} for _ in body["edges"]], "removed": 0}
        return 404, {}

    def markers(self) -> list:
        return sorted(int(k.rsplit("/", 1)[1]) for a, k in self.kept if a == "wakes" and re.fullmatch(r"wakes/tick/[0-9]+", k))

    def carried(self) -> list:
        """keeping.carried: the last two ticks' lists, newest first."""
        return keeping.whole(sorted(((e["payload"], e["occurred_at"]) for e in self.appended if e["type"] == "keeper.carried"), key=lambda e: e[1], reverse=True))


class Ticks(Fixture):
    """Tick runs of tick.yml, each with the file it kept, on a fake GitHub."""

    BASE = 46_000_000

    def setUp(self):
        super().setUp()
        self.store = Store()
        self.ticks, self.files = [], {}
        self.gh.workflow_runs = lambda owner, name, workflow=None, created=None: (
            [dict(r) for r in reversed(self.ticks)] if workflow == session_tick.TICK_WORKFLOW else [])
        self.gh.run_artifact = lambda owner, name, run, artifact: (
            {"id": run + 1, "name": artifact, "expired": False} if run in self.files and artifact == session_tick.INPUT_ARTIFACT else None)
        self.gh.artifact_zip = lambda owner, name, artifact, max_bytes: self.files[artifact - 1]

    def tick(self, minutes, feed=True, kept=True, status="completed", **feed_lists):
        """A tick `minutes` before NOW: its run, and (with `kept`) its file."""
        run = self.BASE + len(self.ticks)
        at = markers.iso(fg.NOW - timedelta(minutes=minutes))
        info = {"id": run, "path": ".github/workflows/tick.yml", "head_branch": "main", "event": "workflow_dispatch", "status": status,
                "created_at": at, "run_started_at": at, "updated_at": at, "actor": {"login": fg.ACTIONS_BOT},
                "triggering_actor": {"login": fg.ACTIONS_BOT}}
        fg.RUN_INFOS[run] = info
        self.ticks.append(info)
        if kept:
            the_feed = dict(self.feed, generated_at=at, **feed_lists) if feed else None
            self.files[run] = zipped({"schema": 1, "run_id": run, "by": "heartbeat", "plan": self.plan, "feed": the_feed})
        return run

    def broker(self):
        return mock.patch.multiple(session_tick.brokerclient, identity_token=mock.DEFAULT, answer=mock.DEFAULT)

    def reader(self, backfill=False):
        return session_tick.Reader(self.gh, fg.cfg(), fg.NOW, backfill)

    def once(self, reader=None):
        """One run of the session store's run: (covered tick ids, counts)."""
        reader = reader or self.reader()
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=self.store.answer), \
                mock.patch.object(session_tick.runtime, "env", side_effect=lambda name, default="": {"GITHUB_SERVER_URL": "https://github.com"}.get(name, default)):
            ticks, _said = session_tick.pending(reader, BROKER, None)
            if not ticks:
                return [], {}
            covered, counts, _made = session_tick.cover(reader, BROKER, TENANT, ticks,
                                                        ask_ledgers=lambda keys: session_tick.held_keys(BROKER, "gh-ledger", keys)[0])
            return covered, counts


class NothingReadsIt(unittest.TestCase):
    """Proof 1: the step decided nothing in the tick, and nothing reads what
    it wrote. The old step wrote no file and no step output (only the job
    summary and its log), and the steps after it read only files other steps
    wrote; no decision imports the store (tests/test_sessions_boundary.py)."""

    def test_the_old_step_left_nothing_for_a_later_step(self):
        text = read("scripts", "session_tick.py")
        # It writes one file, the kept one, and only in --keep; no step output.
        self.assertEqual(re.findall(r'open\(.*, "w"', text), ['open(os.path.join(out_dir, INPUT_FILE), "w"'])
        self.assertNotIn("GITHUB_OUTPUT", text)
        tick = read(".github", "workflows", "tick.yml")
        # The kept file is read by no step of the tick: written into
        # $RUNNER_TEMP by the keep step, uploaded, removed.
        self.assertEqual(tick.count("sessions-input.json"), 2)
        # No step reads anything of the store's: after the keep step come the
        # upload, the ring, the reports that were there before it (moved up
        # on 2026-12-12 so a job cut short still hands over) and the removal,
        # and of those only the upload and the removal touch the kept file,
        # and no report runs the session step or reads its file.
        after = tick.split("      - name: Keep what the session store needs\n", 1)[1]
        names = re.findall(r"(?m)^      - name: (.*)$", after)
        self.assertEqual(names[:2], ["Upload what the session store needs", "Start the session store's run"])
        # Last of all, only when a ledger could not be read: the red step that says so. It reads Plan's own word.
        self.assertEqual(names[-2:], ["Remove the plan and the feed", "Say that the session store is away"])
        reports = set(names[2:-2])
        self.assertLessEqual(reports, {"Mirror the status feed into the lab", "Tell the lead what became of its requests",
                                       "Tell the trackers what the ghosts did",
                                       # A repository's tickets, once, when it moves to the lab's forge (scripts/reopen.py).
                                       "Open the tickets of a repository that moved",
                                       # The incremental Plan's answers to the lab (scripts/plan_answers.py keep): its own file only.
                                       "Keep the answers in the lab"})
        steps = re.split(r"(?m)^      - name: ", after)[1:]
        for step in steps:
            name = step.split("\n", 1)[0]
            if name in reports:
                self.assertNotIn("sessions-input", step, name)
                self.assertNotIn("session_tick.py", step, name)
                self.assertNotIn("steps.", step.split("run:", 1)[-1], name)
        for script in ("feed_mirror.py", "lead_tick.py", "tickets_tick.py"):
            self.assertNotIn("sessions-input", read("scripts", script), script)
            self.assertNotRegex(read("scripts", script), r"(?m)^\s*(import|from)\s[^\n]*session_tick", script)
        # The one thing the tick reads from the store is people's choices on
        # cards: fetched before the plan (`tickets_tick.py fetch`, into
        # choices.json), written by people, never by the session step, and
        # read before the old step ever ran in the same tick.
        before_plan = tick.split("      - name: Plan\n", 1)[0]
        # (beside the ledgers' fetch since 2026-12-24: scripts/fetch_before_plan.py runs `tickets_tick.py fetch DIR`)
        self.assertIn('python3 scripts/fetch_before_plan.py "$RUNNER_TEMP"', before_plan)
        self.assertIn('os.path.join(HERE, "tickets_tick.py"), "fetch", directory', read("scripts", "fetch_before_plan.py"))
        self.assertIn('"/v1/sessions/choices"', read("scripts", "tickets_tick.py"))
        self.assertNotIn("/v1/sessions/choices", read("scripts", "session_tick.py"))
        # And the planner, policy and Act never import the session step.
        for script in ("plan.py", "act.py", "agentlib/planner.py", "agentlib/policy.py"):
            if os.path.exists(os.path.join(ROOT, "scripts", script)):
                self.assertNotRegex(read("scripts", script), r"(?m)^\s*(import|from)\s[^\n]*session_tick", script)


class Keep(Ticks):
    def test_the_tick_keeps_the_plans_keys_the_store_needs_and_the_whole_feed(self):
        with tempfile.TemporaryDirectory() as directory:
            plan, feed = os.path.join(directory, "plan.json"), os.path.join(directory, "feed.json")
            with open(plan, "w") as handle:
                json.dump(dict(self.plan, decisions=["start x"], api_calls=900, write_repos="app"), handle)
            with open(feed, "w") as handle:
                json.dump(self.feed, handle)
            with mock.patch.object(session_tick.runtime, "env", side_effect=lambda name, default="": {"GITHUB_RUN_ID": "77"}.get(name, default)), \
                    mock.patch.object(session_tick, "tick_by", return_value="heartbeat"):
                said = session_tick.keep(plan, feed, directory)
            with open(os.path.join(directory, session_tick.INPUT_FILE)) as handle:
                document = json.load(handle)
        self.assertIn("with the feed", said)
        self.assertEqual((document["schema"], document["run_id"], document["by"]), (1, 77, "heartbeat"))
        self.assertEqual(sorted(document["plan"]), sorted(k for k in session_tick.PLAN_KEYS if k in self.plan))
        self.assertEqual(document["feed"], self.feed)

    def test_a_feed_of_four_megabytes_is_kept_whole(self):
        """ticket 1243: the tick's file of the feed may be 4 MB
        (feed.FILE_FEED_BYTES). The store's run takes the kept file whole, the
        plan's keys beside it, well under MAX_INPUT_BYTES."""
        from agentlib import feed as feed_mod
        self.assertGreaterEqual(session_tick.MAX_INPUT_BYTES, 4 * feed_mod.FILE_FEED_BYTES)
        big = dict(self.feed, pad="x" * (feed_mod.FILE_FEED_BYTES - 1000))
        with tempfile.TemporaryDirectory() as directory:
            plan, feed = os.path.join(directory, "plan.json"), os.path.join(directory, "feed.json")
            with open(plan, "w") as handle:
                json.dump(self.plan, handle)
            with open(feed, "w") as handle:
                json.dump(big, handle)
            with mock.patch.object(session_tick.runtime, "env", side_effect=lambda name, default="": {"GITHUB_RUN_ID": "77"}.get(name, default)), \
                    mock.patch.object(session_tick, "tick_by", return_value="heartbeat"):
                self.assertIn("with the feed", session_tick.keep(plan, feed, directory))
            with open(os.path.join(directory, session_tick.INPUT_FILE)) as handle:
                self.assertEqual(json.load(handle)["feed"], big)

    def test_every_plan_key_collect_reads_is_kept(self):
        found = set(re.findall(r'plan\.get\("([a-z_]+)"\)', read("scripts", "session_tick.py")))
        self.assertGreater(len(found), 8)
        self.assertLessEqual(found, set(session_tick.PLAN_KEYS))


class Cursor(Ticks):
    def test_every_tick_after_the_cursor_in_order(self):
        first, second, third = self.tick(30), self.tick(20), self.tick(10)
        self.assertEqual(self.once()[0], [third], "no cursor yet: the newest tick only")
        self.assertEqual(self.store.markers(), [third])
        self.assertEqual(self.once()[0], [], "nothing new")
        fourth, fifth = self.tick(5), self.tick(2)
        self.assertEqual(self.once()[0], [fourth, fifth], "after the cursor, oldest first")
        self.assertEqual(self.store.markers(), [third, fourth, fifth])
        self.assertNotIn(first, self.store.markers())
        self.assertNotIn(second, self.store.markers())

    def test_a_finished_tick_that_kept_nothing_is_passed_over_and_a_running_one_waits(self):
        self.tick(30)
        self.once()
        skipped = self.tick(20, kept=False)
        running = self.tick(10, kept=False, status="in_progress")
        covered, _ = self.once()
        self.assertEqual(covered, [], "the running tick ends the list: the next run takes it")
        self.files[running] = zipped({"schema": 1, "run_id": running, "by": "", "plan": self.plan, "feed": dict(self.feed)})
        self.assertEqual(self.once()[0], [running])
        self.assertNotIn(skipped, self.store.markers())

    def test_at_most_max_ticks_a_run_and_the_rest_next(self):
        self.tick(200)
        self.once()
        later = [self.tick(100 - n) for n in range(session_tick.MAX_TICKS + 3)]
        self.assertEqual(self.once()[0], later[:session_tick.MAX_TICKS])
        self.assertEqual(self.once()[0], later[session_tick.MAX_TICKS:])

    def test_a_kept_file_that_is_not_its_runs_is_passed_over(self):
        self.tick(30)
        self.once()
        wrong = self.tick(20)
        self.files[wrong] = zipped({"schema": 1, "run_id": wrong + 5, "by": "", "plan": self.plan, "feed": self.feed})
        broken = self.tick(15)
        self.files[broken] = b"not a zip"
        good = self.tick(10)
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=self.store.answer):
            ticks, said = session_tick.pending(self.reader(), BROKER, None)
        self.assertEqual([t.id for t in ticks], [good], "never trusted, never retried for ever")
        self.assertEqual(len([line for line in said if "passed over" in line]), 2)

    def test_a_run_of_another_branch_or_workflow_is_never_a_tick(self):
        self.tick(20)
        self.once()
        bad = self.tick(10)
        self.ticks[-1]["head_branch"] = "mine"
        self.assertEqual(self.once()[0], [])
        self.assertNotIn(bad, self.store.markers())

    def test_a_store_or_broker_that_cannot_say_covers_the_newest_only(self):
        self.tick(20)
        newest = self.tick(10)

        def older(request, max_bytes=None, timeout=None):
            if request.full_url.endswith("/v1/sessions/held") and json.loads(request.data)["adapter"] == "wakes":
                return 400, {"error": "bad request"}
            return self.store.answer(request, max_bytes, timeout)

        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=older):
            ticks, said = session_tick.pending(self.reader(), BROKER, None)
        self.assertEqual([t.id for t in ticks], [newest])
        self.assertIn("newest tick only", said[0])


class HeldAskedAgain(Ticks):
    """A question of which keys the store holds that got no answer is asked
    again before the run falls back to the slow way (run 46703130550: its
    first question never reached the broker, so it covered the newest tick
    only and checked 375 runs on GitHub, 3 min 12 s against 40 s)."""

    def ask(self, answers, tokens=None):
        slept, calls = [], []

        def answer(request, max_bytes=None, timeout=None):
            calls.append(request.full_url)
            found = answers.pop(0) if answers else (200, {"schema": 1, "held": ["wakes/tick/1"]})
            if isinstance(found, Exception):
                raise found
            return found

        token = mock.patch.object(session_tick.brokerclient, "identity_token", side_effect=tokens) if tokens else \
            mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c")
        with token, mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer), \
                mock.patch.object(session_tick, "_sleep", side_effect=slept.append):
            held, why = session_tick.held_keys(BROKER, "wakes", ["wakes/tick/1", "wakes/tick/2"])
        return held, why, slept, calls

    def test_no_answer_is_asked_again_and_then_answered(self):
        held, why, slept, calls = self.ask([OSError("refused"), (503, {}), (502, {})])
        self.assertEqual((held, why), ({"wakes/tick/1"}, ""))
        self.assertEqual((slept, len(calls)), ([2, 5, 10], 4))

    def test_no_identity_token_is_asked_again(self):
        tokens = [session_tick.brokerclient.NoToken("GitHub's identity token endpoint answered 500 without a token."), "a.b.c"]
        held, why, slept, _calls = self.ask([], tokens=tokens)
        self.assertEqual((held, slept), ({"wakes/tick/1"}, [2]))

    def test_it_gives_up_after_the_waits_and_says_why(self):
        held, why, slept, calls = self.ask([OSError("x")] * 4)
        self.assertIsNone(held)
        self.assertIn("did not answer", why)
        self.assertEqual((slept, len(calls)), (list(session_tick.HELD_RETRY_WAITS), 4))

    def test_an_older_broker_or_store_is_final_at_once(self):
        for status, said in ((400, "refused the question"), (404, "older")):
            held, why, slept, calls = self.ask([(status, {})])
            self.assertEqual((held, slept, len(calls)), (None, [], 1), status)
            self.assertIn(said, why)

    def test_a_run_whose_first_question_got_no_answer_still_finds_its_cursor(self):
        self.tick(30)
        self.once()
        later = [self.tick(20), self.tick(10)]
        first = {"done": False}
        real = self.store.answer

        def flaky(request, max_bytes=None, timeout=None):
            if not first["done"] and request.full_url.endswith("/v1/sessions/held"):
                first["done"] = True
                raise OSError("the broker was not reached")
            return real(request, max_bytes, timeout)

        self.store.answer = flaky
        with mock.patch.object(session_tick, "_sleep"):
            self.assertEqual(self.once()[0], later, "every tick after the cursor, not the newest only")


class DayNotices(Ticks):
    """2026-12-12: northwind's run covered seven ticks, and each said the day's
    `watch_starts` again with its own time and numbers under the day's key
    (`keeper/notice/watch_starts/<date>`): the store refused six as
    `same_key_other_content`, one warning a run. Now the day's first stands,
    and the rest are left out (the store holds it) or, from an older store,
    taken as told: never a refusal to warn about."""

    def notice(self, minutes, hours):
        self.plan = dict(self.plan, notices=[{"kind": "watch_starts", "date": "2026-11-30", "at": markers.iso(fg.NOW - timedelta(minutes=minutes)),
                                              "line": f"No work run started for {hours} h with 3 ticket(s) ready"}])
        return self.tick(minutes)

    def setUp(self):
        super().setUp()
        self.refused = []
        real = self.store.append

        def append(event):
            receipt = real(event)
            if receipt["status"] == "conflict":
                self.refused.append(event["source"]["key"])
            return receipt

        self.store.append = append

    def sent(self):
        return [e for e in self.store.appended if e["type"] == sessions.NOTICE_TYPE]

    def notices_refused(self):
        return [k for k in self.refused if k.startswith("keeper/notice/")]

    def test_the_days_first_notice_stands_and_the_rest_are_not_sent(self):
        self.notice(40, 2)
        self.once()
        (first,) = self.sent()
        self.assertEqual(first["source"]["key"], "keeper/notice/watch_starts/2026-11-30")
        asked = []
        real = self.store.answer

        def counting(request, max_bytes=None, timeout=None):
            if request.full_url.endswith("/v1/sessions/events"):
                asked.extend(e for e in json.loads(request.data)["events"] if e["type"] == sessions.NOTICE_TYPE)
            return real(request, max_bytes, timeout)

        self.store.answer = counting
        later = [self.notice(30, 2.2), self.notice(20, 2.3), self.notice(10, 2.5)]
        covered, counts = self.once()
        self.assertEqual(covered, later)
        self.assertEqual(asked, [], "the store holds the day's notice: not sent again")
        self.assertEqual(counts.get("notices told already"), 3)
        self.assertEqual(self.notices_refused(), [])
        self.assertEqual(self.sent(), [first], "the day's first stands")

    def test_one_run_sends_the_days_notice_once(self):
        self.tick(60)
        self.once()
        later = [self.notice(30, 2.2), self.notice(20, 2.3), self.notice(10, 2.5)]
        covered, counts = self.once()
        self.assertEqual(covered, later)
        (first,) = self.sent()
        self.assertIn("2.2 h", first["payload"]["line"])
        self.assertEqual(counts.get("notices told already"), 2)
        self.assertEqual(self.notices_refused(), [])

    def test_an_older_store_s_refusal_is_told_not_a_warning(self):
        self.notice(40, 2)
        self.once()
        real = self.store.answer

        def older(request, max_bytes=None, timeout=None):
            if request.full_url.endswith("/v1/sessions/held") and json.loads(request.data)["adapter"] == "keeper":
                return 400, {"error": "bad request"}
            return real(request, max_bytes, timeout)

        self.store.answer = older
        self.notice(20, 2.3)
        self.notice(10, 2.5)
        covered, counts = self.once()
        self.assertEqual(len(covered), 2)
        self.assertEqual(counts.get("notices told already"), 2, "one refused, one left out after it")
        self.assertEqual(self.notices_refused(), ["keeper/notice/watch_starts/2026-11-30"], "once, from the older store")
        others = len(self.refused) - len(self.notices_refused())
        self.assertEqual((counts.get("reasons") or {}).get("same_key_other_content", 0), others, "the notice's refusal is never a warning")
        self.assertEqual(len(self.sent()), 1)


class DiesOrOverlaps(Ticks):
    """Proof 2: no event lost, none out of order."""

    def clean(self):
        """What an uninterrupted run leaves, from where the store is now."""
        other = copy.deepcopy(self.store)
        saved, self.store = self.store, other
        try:
            self.once()
            self.once()
        finally:
            self.store = saved
        return other

    def assert_in_order(self, store):
        for sid, times in store.applied.items():
            self.assertEqual(times, sorted(times), f"{sid}: a state older than the one shown was applied")

    def test_a_run_that_dies_halfway_is_finished_by_the_next_one(self):
        self.tick(40)
        self.once()
        for minutes in (30, 20, 10):
            self.tick(minutes, working=[{"repo": "app", "issue": 12, "pr": 13, "lane": "working", "phrase": f"Writing · {minutes}"}])
        expected = self.clean()
        # The broker answers one batch, then never again: the first tick's
        # events are half sent, and its marker is not.
        self.store.dead_after = 1
        covered, _ = self.once()
        self.assertEqual(covered, [])
        before = set(self.store.kept)
        self.assertNotIn(self.ticks[1]["id"], self.store.markers(), "no marker for a tick whose events did not all go")
        self.store.dead_after = None
        covered, counts = self.once()
        self.assertEqual(covered, [t["id"] for t in self.ticks[1:]], "the next run starts at the same tick")
        self.assertGreater(counts.get("duplicate", 0) + counts.get("already held, not sent", 0), 0, "what got through is not kept twice")
        self.assertTrue(before <= set(self.store.kept))
        self.assertEqual(set(self.store.kept), set(expected.kept), "the same keys as a run that never died")
        self.assertEqual(len(self.store.appended), len({(e["source"]["adapter"], e["source"]["key"]) for e in self.store.appended}), "each once")
        self.assert_in_order(self.store)

    def test_two_runs_that_overlap_send_each_key_once_and_nothing_back_in_time(self):
        self.tick(40)
        self.once()
        for minutes in (30, 20, 10):
            self.tick(minutes, working=[{"repo": "app", "issue": 12, "pr": 13, "lane": "working", "phrase": f"Writing · {minutes}"}])
        expected = self.clean()
        late = Ticks.once
        state = {"done": False}

        def meanwhile(event):
            # The moment run A's first tick has its marker, run B starts and
            # covers everything after it, while A goes on.
            if not state["done"] and event["source"]["key"] == session_tick.marker_key(self.ticks[1]["id"]):
                state["done"] = True
                self.store.on_event = None
                self.store.append(event)
                late(self)
                self.store.on_event = meanwhile

        self.store.on_event = meanwhile
        covered_a, _ = self.once()
        self.store.on_event = None
        self.assertEqual(covered_a, [self.ticks[1]["id"]], "run A stops where run B went on")
        self.assertEqual(self.store.markers(), [t["id"] for t in self.ticks])
        self.assertEqual(set(self.store.kept), set(expected.kept))
        self.assertEqual(len(self.store.appended), len({(e["source"]["adapter"], e["source"]["key"]) for e in self.store.appended}))
        self.assert_in_order(self.store)

    def test_two_runs_on_the_same_tick_at_once(self):
        """B runs whole between A's events of a tick and A's marker: B sends
        that tick again (all duplicates), then the rest; A's marker is a
        duplicate, and A stops."""
        self.tick(40)
        self.once()
        for minutes in (30, 20):
            self.tick(minutes, working=[{"repo": "app", "issue": 12, "pr": 13, "lane": "working", "phrase": f"Writing · {minutes}"}])
        state = {"done": False}
        late = Ticks.once

        def meanwhile(event):
            if not state["done"] and event["source"]["key"] == session_tick.marker_key(self.ticks[1]["id"]):
                state["done"] = True
                self.store.on_event = None
                late(self)
                self.store.on_event = meanwhile

        self.store.on_event = meanwhile
        self.once()
        self.store.on_event = None
        self.assertEqual(self.store.markers(), [t["id"] for t in self.ticks])
        self.assertEqual(len(self.store.appended), len({(e["source"]["adapter"], e["source"]["key"]) for e in self.store.appended}))
        self.assert_in_order(self.store)

    def test_a_late_older_state_is_never_shown_as_now(self):
        """The store's side (sessions/sessions.py `_older_state`), the last
        line of defence: a tick's state older than the session's is kept
        out of the snapshot."""
        sid = sessionids.session_id(sessionids.tenant_id(TENANT), f"github:{APP_ID}#12")
        new = {"type": "state.changed", "session": {"id": sid}, "occurred_at": "2026-11-27T19:50:00Z", "source": {"adapter": "feed", "key": "state/a"},
               "payload": {"lane": "waiting", "phrase": "Waiting"}}
        old = dict(new, occurred_at="2026-11-27T19:40:00Z", source={"adapter": "feed", "key": "state/b"}, payload={"lane": "working", "phrase": "Writing"})
        self.assertEqual(self.store.append(new)["status"], "appended")
        self.assertEqual(self.store.append(old), {"status": "unchanged", "stale": True})
        self.assertEqual(self.store.state[sid][1], "waiting")
        store_text = read("sessions", "sessions.py")
        self.assertIn('if current is not None and event.adapter == "feed" and _older_state(current[1] or {}, event.occurred_at):', store_text)


class GoneFromTheFeed(Ticks):
    """Proof 3 (agents #480): one `keeper.carried` per tick a run covers, from
    that tick's own whole feed; `complete` as the feed says. A card is gone
    after the last two complete carried events (both newer than its state)
    do not carry it."""

    def setUp(self):
        super().setUp()
        self.card = sessionids.session_id(sessionids.tenant_id(TENANT), f"github:{APP_ID}#7")
        self.needs = [{"repo": "app", "issue": 7, "lane": "needs_you", "phrase": "Stuck · a reason"}]

    def gone(self, changed):
        return keeping.gone(self.store.carried(), self.card, changed)

    def carried_ticks(self):
        return sorted(e["occurred_at"] for e in self.store.appended if e["type"] == "keeper.carried")

    def test_one_carried_event_per_covered_tick_and_a_passed_over_tick_makes_no_card_gone(self):
        with_card = self.tick(40, needs_person=self.needs, waiting=[])
        self.once()
        changed = self.store.state[self.card][0]
        self.tick(30, kept=False)                                   # passed over: no file, no carried event
        self.tick(20, needs_person=[], waiting=[])
        self.once()
        self.assertEqual(len(self.carried_ticks()), 2, "one per tick covered, none for the tick passed over")
        self.assertFalse(self.gone(changed), "one tick without it is not enough, whatever was passed over")
        self.tick(10, needs_person=[], waiting=[])
        self.once()
        self.assertTrue(self.gone(changed), "two complete ticks without it: gone")
        self.assertIn(with_card, self.store.markers())

    def test_ticks_merged_over_are_still_covered_so_a_card_is_not_kept_for_ever(self):
        self.tick(40, needs_person=self.needs, waiting=[])
        self.once()
        changed = self.store.state[self.card][0]
        # Two ticks whose rings were merged over (GitHub keeps one waiting
        # run): the one run that comes covers both, each with its carried event.
        self.tick(20, needs_person=[], waiting=[])
        self.tick(10, needs_person=[], waiting=[])
        covered, _ = self.once()
        self.assertEqual(len(covered), 2)
        self.assertEqual(len(self.carried_ticks()), 3)
        self.assertTrue(self.gone(changed))

    def test_a_feed_that_left_proposals_out_says_nothing(self):
        self.tick(40, needs_person=self.needs, waiting=[])
        self.once()
        changed = self.store.state[self.card][0]
        self.tick(20, needs_person=[], waiting=[], omitted={"proposed": 4})
        self.tick(10, needs_person=[], waiting=[])
        self.once()
        self.assertFalse(self.gone(changed), "one of the last two is not complete")

    def test_a_tick_that_could_not_list_a_repository_says_nothing(self):
        """Its cards are missing from that tick's feed, not closed (the plan's `status.unread`)."""
        self.tick(40, needs_person=self.needs, waiting=[])
        self.once()
        changed = self.store.state[self.card][0]
        plan = self.plan
        self.plan = {**plan, "status": {**(plan.get("status") or {}), "unread": ["app"]}}
        self.tick(20, needs_person=[], waiting=[])
        self.plan = plan
        self.tick(10, needs_person=[], waiting=[])
        self.once()
        self.assertFalse(self.gone(changed))
        self.tick(5, needs_person=[], waiting=[])
        self.once()
        self.assertTrue(self.gone(changed), "the two after it: gone")

    def test_a_tick_without_its_feed_sends_no_carried_event(self):
        self.tick(40, needs_person=self.needs, waiting=[])
        self.once()
        self.tick(20, feed=False)
        self.once()
        self.assertEqual(len(self.carried_ticks()), 1)


class CheckedOnce(Ticks):
    def test_a_line_the_store_holds_is_not_checked_against_github_again(self):
        self.tick(20)
        reader = self.reader(backfill=True)
        self.once(reader)
        first = reader.checked
        self.assertGreater(first, 0)
        self.tick(10)
        again = self.reader(backfill=True)
        self.once(again)
        self.assertLess(again.checked, first, "the lines the store holds are not asked about again")

    def test_with_or_without_the_store_s_answer_the_same_events(self):
        """The memo changes how many runs are asked, never what is sent."""
        self.tick(10)
        self.once()
        held = lambda keys: {k for k in keys if ("gh-ledger", k) in self.store.kept}  # noqa: E731
        with mock.patch.object(session_tick.runtime, "env", side_effect=lambda name, default="": {"GITHUB_SERVER_URL": "https://github.com"}.get(name, default)):
            asked = session_tick.collect(self.reader(backfill=True), self.plan, self.feed, TENANT, ask=held)[0]
            plain = session_tick.collect(self.reader(backfill=True), self.plan, self.feed, TENANT)[0]
        self.assertEqual(asked, plain)


if __name__ == "__main__":
    unittest.main()


class ChannelWork(Ticks):
    """The ghosts' work in the line channels (agentlib/workposts.py): the
    same records the store gets become posts, each key once, never on a
    backfill; the cards' edges go with the newest tick."""

    def test_the_records_become_posts_once_and_the_edges_go(self):
        self.tick(5)
        self.once()
        posts = dict(getattr(self.store, "posts", {}))
        self.assertTrue(posts, "the tick's records were posted")
        self.assertIn("pr", {p["kind"] for p in posts.values()})
        self.assertTrue(all(p["by"]["kind"] in ("ghost", "vector") and p["thread"].startswith(("app#", "status#")) for p in posts.values()))
        # VECTOR's daily status in General. This tick's starts are hours old, so none is handed out as new (docs/ghosts.md).
        self.assertEqual({p["kind"] for p in posts.values() if p["by"]["kind"] == "vector"}, {"status"}, "VECTOR's daily status in General")
        self.assertIn("complete", getattr(self.store, "edges", {}))
        self.tick(1)
        self.once()
        self.assertLessEqual(set(posts), set(self.store.posts), "the same records are the same keys")

    def test_a_backfill_posts_nothing(self):
        self.tick(5)
        self.once(self.reader(backfill=True))
        self.assertFalse(getattr(self.store, "posts", {}))
