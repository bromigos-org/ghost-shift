"""The incremental Plan's memory and shadow (agentlib/incremental.py; the
architecture note's section 10): digests of each per-issue answer carried
between ticks, compared when an issue's `updated_at` did not move. Every
read still goes to GitHub, and the plan is the same."""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import plan as plan_script
from agentlib import incremental, kept as kept_mod, plancost, planner

STAMP = "2026-12-14T02:00:00Z"
LATER = "2026-12-14T02:10:00Z"
# The tick before's list of the repository, SETTLE after STAMP.
SETTLED = int(incremental.seconds(STAMP)) + incremental.SETTLE


def listed(objects, repo="app", number=7, updated=STAMP):
    objects.note_listed(repo, [{"number": number, "updated_at": updated}])


class Memory(unittest.TestCase):
    def test_an_unmoved_issue_is_compared_and_a_moved_one_is_not(self):
        before = incremental.Objects()
        listed(before)
        listed(before, number=8)
        before.observe("comments", "app", 7, (), {}, [{"id": 1, "body": "hello"}])
        before.observe("issue_trust", "app", 8, (), {}, {"author": "alice"})
        now = incremental.Objects.load(before.dump())
        listed(now)                              # the same updated_at
        listed(now, number=8, updated=LATER)     # moved: not compared
        now.observe("comments", "app", 7, (), {}, [{"id": 1, "body": "hello"}])
        now.observe("comments", "app", 7, (), {}, [{"id": 1, "body": "hello"}])   # asked twice: counted once
        now.observe("issue_trust", "app", 8, (), {}, {"author": "alice"})
        self.assertEqual((now.same(), now.differ(), now.kinds), (1, 0, {"comments": [1, 0]}))

    def test_a_different_answer_is_named(self):
        before = incremental.Objects()
        listed(before)
        before.observe("issue", "app", 7, (), {}, {"title": "a"})
        now = incremental.Objects.load(before.dump())
        listed(now)
        now.observe("issue", "app", 7, (), {}, {"title": "b"})
        self.assertEqual((now.same(), now.differ(), now.differing), (0, 1, ["app#7 issue"]))
        self.assertIn("Differing: app#7 issue.", now.words("shadow"))
        # And on the Plan's log line.
        from agentlib import plancost
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), now, "shadow")
        self.assertIn("Differing: app#7 issue.", " ".join(plancost.summary_lines(cost)))

    def test_each_reads_arguments_are_their_own_key(self):
        before = incremental.Objects()
        listed(before)
        before.observe("comments", "app", 7, (), {"since": "2026-12-13T00:00:00Z"}, [1])
        now = incremental.Objects.load(before.dump())
        listed(now)
        now.observe("comments", "app", 7, (), {}, [1])            # another read: nothing to compare
        self.assertEqual(now.kinds, {})
        now.observe("comments", "app", 7, (), {"since": "2026-12-13T00:00:00Z"}, [1])
        self.assertEqual(now.kinds, {"comments": [1, 0]})

    def test_an_issue_no_list_gave_is_not_remembered(self):
        objects = incremental.Objects()
        objects.observe("issue", "app", 99, (), {}, {"title": "closed"})
        self.assertEqual(objects.new, {})

    def test_no_text_is_carried(self):
        """ticket 1230: plan-kept holds no target repository's titles, bodies
        or comments. Digests only."""
        objects = incremental.Objects()
        listed(objects)
        objects.observe("comments", "app", 7, (), {}, [{"id": 1, "body": "a secret plan for the launch"}])
        objects.observe("issue", "app", 7, (), {}, {"title": "Launch day", "body": "the words"})
        text = json.dumps(objects.dump())
        for words in ("secret plan", "Launch day", "the words"):
            self.assertNotIn(words, text)

    def test_a_section_out_of_place_is_dropped_whole(self):
        objects = incremental.Objects()
        listed(objects)
        objects.observe("issue", "app", 7, (), {}, {"title": "a"})
        good = objects.dump()
        self.assertEqual(len(incremental.Objects.load(good).old), 1)
        tampered = json.loads(json.dumps(good))
        tampered["rows"][0]["updated_at"] = LATER
        self.assertEqual(incremental.Objects.load(tampered).old, {}, "its digest no longer matches")
        for bad in ({"repo": "a b"}, {"number": True}, {"updated_at": "yesterday"}, {"reads": {"issue": "not-hex"}}):
            row = dict(good["rows"][0], **bad)
            rows = [row]
            part = {"rows": rows, "sha256": incremental.hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}
            self.assertEqual(incremental.Objects.load(part).old, {}, bad)
        for nothing in (None, [], {"rows": "x"}):
            self.assertEqual(incremental.Objects.load(nothing).old, {})

    def test_the_newest_are_kept_within_the_cap(self):
        objects = incremental.Objects()
        for n in range(1, 6):
            listed(objects, number=n, updated=f"2026-12-14T02:0{n}:00Z")
            objects.observe("issue", "app", n, (), {}, {"n": n})
        with mock.patch.object(incremental, "OBJECTS_MOST", 2):
            self.assertEqual([r["number"] for r in objects.dump()["rows"]], [4, 5])

    def test_the_mode(self):
        for value, how in ((None, "off"), ("", "off"), ("shadow", "shadow"), ("ON", "on"), ("yes", "off")):
            with mock.patch.dict(os.environ, {} if value is None else {"AGENTS_PLAN_INCREMENTAL": value}, clear=False):
                if value is None:
                    os.environ.pop("AGENTS_PLAN_INCREMENTAL", None)
                self.assertEqual(incremental.mode(), how, value)
        # business.yml's `plan.incremental`, with the variable over it.
        import dataclasses
        for configured, variable, how in (("shadow", None, "shadow"), ("off", "shadow", "shadow"), ("shadow", "off", "off"), ("on", "maybe", "on"),
                                          ("off", None, "off")):
            cfg = dataclasses.replace(fx.cfg(), plan_incremental=configured)
            with mock.patch.dict(os.environ, {} if variable is None else {"AGENTS_PLAN_INCREMENTAL": variable}):
                if variable is None:
                    os.environ.pop("AGENTS_PLAN_INCREMENTAL", None)
                self.assertEqual(incremental.mode(cfg), how, (configured, variable))
        from agentlib import config as config_mod
        self.assertEqual(config_mod.parse(fx.BUSINESS + '\nplan:\n  incremental: "on"\n').plan_incremental, "on")
        self.assertEqual(config_mod.parse(fx.BUSINESS).plan_incremental, "off", "off when business.yml says nothing")
        for bad in ('\nplan:\n  incremental: "yes"\n', '\nplan:\n  other: 1\n', "\nplan: 3\n"):
            with self.assertRaises(config_mod.ConfigError, msg=bad):
                config_mod.parse(fx.BUSINESS + bad)
        with mock.patch.dict(os.environ, {"AGENTS_PLAN_INCREMENTAL": "on"}):
            self.assertEqual(plan_script.incremental_mode(), "on")
        with mock.patch.dict(os.environ, {"AGENTS_PLAN_INCREMENTAL_SKIP": "comments, issue_trust,pulls"}):
            self.assertEqual(incremental.skipped(), {"comments", "issue_trust"}, "only the kinds it knows")
            self.assertEqual(incremental.skipped(dataclasses.replace(fx.cfg(), plan_incremental_skip=("issue_edits",))), {"comments", "issue_trust", "issue_edits"})
        from agentlib import config as config_mod
        self.assertEqual(config_mod.parse(fx.BUSINESS + "\nplan:\n  incremental_skip: [issue_trust]\n").plan_incremental_skip, ("issue_trust",))
        with self.assertRaises(config_mod.ConfigError):
            config_mod.parse(fx.BUSINESS + "\nplan:\n  incremental_skip: [pulls]\n")



def event(at, kind="labeled", label="agent-ready", actor="bromigos-agent[bot]"):
    """A label event as the GraphQL batch gives it (agentlib/batchreads.py)."""
    return {"event": kind, "actor": {"login": actor}, "created_at": at, "label": {"name": label}}


def rest(found):
    """The same event as REST gives it: more fields, none the planner reads."""
    return {**found, "id": 99, "node_id": "LE_x", "url": "https://api.github.com/x", "commit_id": None, "commit_url": None,
            "actor": {**found["actor"], "id": 5, "type": "Bot", "site_admin": False}, "label": {**found["label"], "color": "ededed"},
            "performed_via_github_app": None}


# An issue last changed at UPDATED, read by this tick at READ.
UPDATED = "2026-12-14T03:46:02Z"
READ = incremental.seconds("2026-12-14T08:31:37Z")


class Late(unittest.TestCase):
    """GitHub's answer trailing the change it shows (14 December 2026: the
    shadow's first 8 differences): `late`, not `differ`, when the only
    change is items added that GitHub dates no later than the issue's
    updated_at, or within SETTLE before the read; anything else differs."""

    def compare(self, kind, old, new, updated=UPDATED, now=READ):
        before = incremental.Objects()
        listed(before, updated=updated)
        before.observe(kind, "app", 7, (), {}, old, now=now - 600)
        objects = incremental.Objects.load(before.dump())
        listed(objects, updated=updated)
        objects.observe(kind, "app", 7, (), {}, new, now=now)
        return objects

    def test_events_github_caught_up_on_are_late(self):
        """The batch gave the tick before the events up to 00:32Z; this tick
        up to 03:46Z, the issue's updated_at, which did not move."""
        old = [event("2026-12-14T00:32:54Z", "unlabeled"), event("2026-12-14T00:32:55Z")]
        new = old + [event("2026-12-14T02:54:01Z", "unlabeled"), event("2026-12-14T02:54:02Z"),
                     event("2026-12-14T03:46:01Z", "unlabeled"), event("2026-12-14T03:46:02Z")]
        objects = self.compare("issue_events", old, new)
        self.assertEqual((objects.same(), objects.differ(), objects.lated()), (0, 0, 1))
        self.assertEqual((objects.late, objects.kinds, objects.differing), ({"issue_events": 1}, {}, []))
        cost = plancost.with_incremental({}, objects, "shadow")["incremental"]
        self.assertEqual((cost["late"], cost["late_kinds"]), (1, {"issue_events": 1}))
        self.assertIn("Late (GitHub's answer added what it dates before the issue's updated_at", objects.words("shadow"))

    def test_a_change_made_during_the_tick_is_late(self):
        """A label and a comment made after the tick's list (which still gave
        the old updated_at) and before its read of the issue."""
        stamp = "2026-12-14T08:29:27Z"   # after UPDATED, two minutes before READ
        objects = self.compare("issue_events", [event("2026-12-14T03:46:02Z")], [event("2026-12-14T03:46:02Z"), event(stamp, "unlabeled")])
        self.assertEqual((objects.differ(), objects.lated()), (0, 1))
        trust = {"author": "alice", "editors": [], "comments": [{"id": 1, "author": "alice", "created_at": "2026-12-14T01:00:00Z", "body": "a", "editors": []}]}
        added = dict(trust, comments=trust["comments"] + [{"id": 2, "author": "bot", "created_at": stamp, "body": "b", "editors": []}])
        objects = self.compare("issue_trust", trust, added)
        self.assertEqual((objects.differ(), objects.late), (0, {"issue_trust": 1}))

    def test_a_real_change_still_differs(self):
        old = [event("2026-12-14T00:32:55Z")]
        for why, new in (
                ("added after updated_at, and before the window", old + [event("2026-12-14T05:00:00Z", "unlabeled")]),
                ("an item changed, not added", [event("2026-12-14T00:32:55Z", label="agent-working")]),
                ("one changed and one GitHub caught up on", [event("2026-12-14T00:32:55Z", actor="mallory"), event("2026-12-14T01:00:00Z")]),
                ("one taken away", []),
                ("an added item with no date", old + [{"event": "labeled", "actor": {"login": "x"}, "label": {"name": "y"}}])):
            objects = self.compare("issue_events", old, new)
            self.assertEqual((objects.differ(), objects.lated(), objects.differing), (1, 0, ["app#7 issue_events"]), why)
        objects = self.compare("issue", {"title": "a"}, {"title": "b"})
        self.assertEqual((objects.differ(), objects.lated()), (1, 0), "an answer GitHub does not only add to")

    def test_the_same_events_from_rest_and_from_the_batch_are_the_same(self):
        """The tick before read the events from REST (the batch could not
        answer the issue whole), this one from the batch."""
        events = [event("2026-12-13T04:47:54Z"), event("2026-12-14T00:32:33Z", "unlabeled", "agent-working")]
        noise = {"id": 1, "event": "subscribed", "actor": {"login": "x"}, "created_at": "2026-12-13T04:47:54Z"}
        for old, new in (([rest(e) for e in events] + [noise], events), (events, [rest(e) for e in events])):
            objects = self.compare("issue_events", old, new)
            self.assertEqual((objects.same(), objects.differ(), objects.lated()), (1, 0, 0))
        objects = self.compare("issue_events", [rest(events[0])], [rest(e) for e in events], updated="2026-12-14T00:32:33Z")
        self.assertEqual((objects.differ(), objects.lated()), (0, 1), "and REST catching up is late too")

    def test_a_digest_from_before_counts_and_projection(self):
        """A row carried before the counts and the projection: the same answer
        is the same, a different one differs (nothing to say it is late)."""
        answer = [rest(event("2026-12-14T00:32:55Z"))]
        before = incremental.Objects()
        listed(before)
        before.observe("issue_events", "app", 7, (), {}, answer)
        part = before.dump()
        for row in part["rows"]:
            row["reads"] = {"issue_events": incremental.digest(answer)}
            row.pop("counts", None)
        part["sha256"] = __import__("hashlib").sha256(json.dumps({"rows": part["rows"], "lists": part["lists"]}, sort_keys=True,
                                                                 separators=(",", ":")).encode()).hexdigest()
        objects = incremental.Objects.load(part)
        listed(objects)
        objects.observe("issue_events", "app", 7, (), {}, answer)
        self.assertEqual((objects.same(), objects.differ()), (1, 0))
        objects = incremental.Objects.load(part)
        listed(objects)
        objects.observe("issue_events", "app", 7, (), {}, answer + [rest(event("2026-12-14T01:00:00Z"))])
        self.assertEqual((objects.differ(), objects.lated()), (1, 0))

    def test_counts_are_carried_and_checked(self):
        before = incremental.Objects()
        listed(before)
        before.observe("issue_events", "app", 7, (), {}, [event(STAMP)])
        before.observe("issue", "app", 7, (), {}, {"title": "a"})
        part = before.dump()
        self.assertEqual(part["rows"][0]["counts"], {"issue_events": 1}, "numbers only, for the answers GitHub adds to")
        self.assertEqual(incremental.Objects.load(part).old[("app", 7)]["counts"], {"issue_events": 1})
        for bad in ({"issue_events": -1}, {"issue_events": "1"}, {"issue_events": True}, {"comments": 1}, ["x"]):
            rows = [dict(part["rows"][0], counts=bad)]
            text = json.dumps({"rows": rows, "lists": part["lists"]}, sort_keys=True, separators=(",", ":"))
            broken = dict(part, rows=rows, sha256=__import__("hashlib").sha256(text.encode()).hexdigest())
            self.assertEqual(incremental.Objects.load(broken).old, {}, bad)

    def test_on_asks_github_for_an_answer_read_before_github_settled(self):
        """`on` uses the tick before's answer only when that tick listed the
        repository at least SETTLE after the issue's updated_at."""
        objects = incremental.Objects()
        answer = [event(STAMP)]
        objects.answers_old = {("app", 7, "issue_events"): {"updated_at": STAMP, "sha256": incremental.digest(answer), "answer": answer}}
        objects.old = {("app", 7): {"updated_at": STAMP, "reads": {"issue_events": incremental.digest(answer)}, "counts": {}, "given": {"issue_events": 0}}}
        listed(objects)
        clock = quiet_clock()()
        for listed_at, expected in ((SETTLED, answer), (SETTLED - 1, None)):
            objects.lists_old = {"app": {"listed_at": listed_at, "open": {}}}
            self.assertEqual(objects.from_memory("issue_events", "app", 7, (), {}, clock), expected, listed_at)


class Wrapper(unittest.TestCase):
    def test_every_read_goes_to_github_and_comes_back_as_it_was(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        gh.items["app"][0]["updated_at"] = STAMP
        objects = incremental.Objects()
        client = incremental.Incremental(gh, objects, fx.ORG)
        items = client.open_items(fx.ORG, "app")
        self.assertEqual(items, gh.open_items(fx.ORG, "app"))
        asked = []
        original = gh.issue_events
        gh.issue_events = lambda *a, **k: (asked.append(a), original(*a, **k))[1]
        self.assertEqual(client.issue_events(fx.ORG, "app", 7), original(fx.ORG, "app", 7))
        self.assertEqual(asked, [(fx.ORG, "app", 7)], "the read went to GitHub")
        self.assertIn(("app", 7), objects.new)
        # Another organisation's reads are not remembered; anything else passes through.
        client.issue_events("elsewhere", "app", 7)
        self.assertIs(client.log, gh.log)

    def test_a_failing_measurement_never_changes_a_read(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        objects = incremental.Objects()
        client = incremental.Incremental(gh, objects, fx.ORG)
        client.open_items(fx.ORG, "app")
        with mock.patch.object(objects, "observe", side_effect=RuntimeError("boom")):
            self.assertEqual(client.issue_events(fx.ORG, "app", 7), gh.issue_events(fx.ORG, "app", 7))

    def test_the_same_plan_through_the_wrapper(self):
        def plan_of(wrap):
            gh = FakeGitHub()
            for name in ("app", "web"):
                gh.add_repo(name)
            gh.add_issue("app", 1)
            gh.add_issue("app", 2, actor="mallory")
            gh.add_issue("web", 3)
            client = incremental.Incremental(gh, incremental.Objects(), fx.ORG) if wrap else gh
            return json.dumps(planner.build_plan(fx.cfg(), client, NOW, 2, ()), sort_keys=True)
        self.assertEqual(plan_of(True), plan_of(False))


class Carried(unittest.TestCase):
    def test_the_kept_file_carries_the_section(self):
        cfg = fx.cfg()
        kept = kept_mod.Kept(cfg.org, cfg.control_repo, cfg.label("state"), "github-actions[bot]")
        kept.objects = incremental.Objects()
        listed(kept.objects)
        kept.objects.observe("issue", "app", 7, (), {}, {"title": "a"})
        document = json.loads(json.dumps(kept.dump(4242)))
        again, why = kept_mod.Kept.load(document, cfg.org, cfg.control_repo, cfg.label("state"), "github-actions[bot]")
        self.assertEqual(why, "")
        self.assertEqual(list(incremental.Objects.load(again.carried_objects).old), [("app", 7)])
        # A file from before this section loads as before, with nothing to compare.
        del document["objects"]
        again, why = kept_mod.Kept.load(document, cfg.org, cfg.control_repo, cfg.label("state"), "github-actions[bot]")
        self.assertEqual((why, incremental.Objects.load(again.carried_objects).old), ("", {}))


class SinceList(unittest.TestCase):
    """The since-list shadow: what an incremental Plan would read instead of
    every page of a repository's open list."""

    def carried(self, open_items, listed_at=1_800_000_000):
        before = incremental.Objects()
        before.note_list("app", [{"number": n, "updated_at": u} for n, u in open_items.items()], listed_at)
        return incremental.Objects.load(before.dump())

    def test_the_merged_list_matches_the_whole_one(self):
        now = self.carried({1: STAMP, 2: STAMP, 3: STAMP})
        self.assertEqual(now.since_for("app"), "2027-01-15T07:30:00Z")
        now.note_list("app", [{"number": 1, "updated_at": STAMP}, {"number": 3, "updated_at": LATER}, {"number": 4, "updated_at": LATER}], 1_800_000_600)
        now.compare_list("app", [{"number": 3, "state": "open", "updated_at": LATER}, {"number": 4, "state": "open", "updated_at": LATER},
                                 {"number": 2, "state": "closed", "updated_at": LATER}])
        self.assertEqual(now.list_counts, [1, 0, 0])

    def test_a_change_the_since_list_missed_is_a_difference(self):
        now = self.carried({1: STAMP, 2: STAMP})
        now.note_list("app", [{"number": 1, "updated_at": STAMP}], 1_800_000_600)   # 2 gone, and the since-list did not say
        now.compare_list("app", [])
        self.assertEqual(now.list_counts, [0, 1, 0])
        self.assertEqual(now.list_differing, ["app (0 missing, 1 extra, 0 moved)"])

    def test_a_full_page_or_nothing_kept_is_not_compared(self):
        now = self.carried({1: STAMP})
        now.note_list("app", [{"number": 1, "updated_at": STAMP}], 1_800_000_600)
        now.compare_list("app", [{"number": n, "state": "open", "updated_at": STAMP} for n in range(100)])
        now.compare_list("web", [])
        now.compare_list("app", None)                     # the shadow's own read failed
        self.assertEqual(now.list_counts, [0, 0, 3])
        self.assertIsNone(incremental.Objects().since_for("app"))

    def test_lists_are_numbers_and_times_only_and_checked(self):
        objects = incremental.Objects()
        objects.note_list("app", [{"number": 1, "updated_at": STAMP, "title": "Launch day", "body": "the words"}], 1_800_000_000)
        dumped = objects.dump()
        self.assertNotIn("Launch day", json.dumps(dumped))
        self.assertEqual(incremental.Objects.load(dumped).lists_old, {"app": {"listed_at": 1_800_000_000, "open": {1: STAMP}}})
        dumped["lists"]["app"]["open"]["1"] = "soon"
        self.assertEqual(incremental.Objects.load(dumped).lists_old, {}, "its digest no longer matches")

    def test_the_wrapper_reads_the_since_list_only_in_the_shadow(self):
        def client(shadow):
            gh = FakeGitHub()
            gh.add_repo("app")
            gh.add_issue("app", 7)
            gh.items["app"][0]["updated_at"] = STAMP
            asked = []
            gh.items_since = lambda owner, repo, since: (asked.append((repo, since)), [])[1]
            return incremental.Incremental(gh, self.carried({7: STAMP}), fx.ORG, shadow=shadow, clock=lambda: 1_800_000_600), asked
        quiet, asked = client(False)
        quiet.open_items(fx.ORG, "app")
        self.assertEqual(asked, [])
        shadow, asked = client(True)
        shadow.open_items(fx.ORG, "app")
        self.assertEqual(asked, [("app", "2027-01-15T07:30:00Z")])
        self.assertEqual(shadow._objects.list_counts, [1, 0, 0])


class CostLine(unittest.TestCase):
    def test_the_shadow_in_the_cost_line_and_the_summary(self):
        objects = incremental.Objects()
        objects.kinds = {"comments": [5, 0], "issue_trust": [3, 1]}
        objects.new = {("app", 7): {}}
        cost = plancost.with_incremental({"x": 1}, objects, "shadow")
        self.assertEqual(cost["incremental"], {"mode": "shadow", "same": 8, "differ": 1, "late": 0, "objects": 1,
                                               "kinds": {"comments": [5, 0], "issue_trust": [3, 1]}, "lists": [0, 0, 0], "answered": 0})
        self.assertEqual(plancost.with_incremental({"x": 1}, objects, "off"), {"x": 1}, "off adds nothing")
        self.assertEqual(plancost.with_incremental({"x": 1}, None, "shadow"), {"x": 1})


# A clock on a tick that is no issue's resync tick below.
def quiet_clock(repo="app", number=7):
    for tick in range(incremental.RESYNC_TICKS):
        if not incremental.resync_due(repo, number, tick * incremental.TICK_SECONDS):
            return lambda: tick * incremental.TICK_SECONDS + 1
    raise AssertionError("every tick a resync")


def read_before(document) -> dict:
    """The tick before's record of these answers, as the plan-kept file carries it."""
    old: dict = {}
    for item in document["answers"]:
        row = old.setdefault((item["repo"], item["number"]), {"updated_at": item["updated_at"], "reads": {}, "counts": {}, "given": {}})
        row["reads"][item["key"]], row["given"][item["key"]] = item["sha256"], 0
    return old


class Answering(unittest.TestCase):
    """`on`: a per-issue read answered from the tick before's answer, kept
    in the lab (scripts/plan_answers.py), when nothing of the issue moved."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        self.gh.items["app"][0]["updated_at"] = STAMP
        self.asked = []
        original = self.gh.issue_events
        self.gh.issue_events = lambda *a, **k: (self.asked.append(a), original(*a, **k))[1]
        self.answer = original(fx.ORG, "app", 7)

    def kept(self, updated=STAMP, answer=None, sha=None):
        answer = self.answer if answer is None else answer
        return {"answers": [{"repo": "app", "number": 7, "key": "issue_events", "updated_at": updated,
                             "sha256": sha or incremental.digest(answer), "answer": answer}]}

    def client(self, document, answer=True, skip=(), clock=None, listed_at=SETTLED, whole=()):
        objects = incremental.Objects()
        objects.keep_answers = True
        # The tick before listed the repository (and read the issue after)
        # this long after the issue's updated_at.
        objects.lists_old = {} if listed_at is None else {"app": {"listed_at": listed_at, "open": {}}}
        self.assertEqual(objects.load_answers(document), "")
        objects.old = read_before(document)
        client = incremental.Incremental(self.gh, objects, fx.ORG, answer=answer, skip=set(skip), clock=clock or quiet_clock(), whole=set(whole))
        client.open_items(fx.ORG, "app")
        return client, objects

    def test_an_unmoved_issue_is_answered_from_the_lab(self):
        client, objects = self.client(self.kept())
        self.assertEqual(client.issue_events(fx.ORG, "app", 7), self.answer)
        self.assertEqual((self.asked, objects.answered), ([], {"issue_events": 1}))
        self.assertIn(("app", 7, "issue_events"), objects.answers_new, "kept again for the next tick")
        self.assertEqual(objects.kinds, {}, "an answer from memory is never counted as a comparison")

    def rounds(self, kind, starts, change=None) -> list:
        """Whole Plans at `starts` (seconds), each carrying to the next what the tick carries; `change(round)` before each.
        [(did it ask GitHub, the answer)]."""
        out, carried, answers = [], None, None
        for which, start in enumerate(starts):
            if change is not None:
                change(which)
            objects = incremental.Objects.load(json.loads(json.dumps(carried))) if carried else incremental.Objects()
            objects.keep_answers = True
            if answers:
                self.assertEqual(objects.load_answers(json.loads(json.dumps(answers))), "")
            client = incremental.Incremental(self.gh, objects, fx.ORG, answer=True, clock=lambda at=start: at)
            client.open_items(fx.ORG, "app")
            answer = getattr(client, kind)(fx.ORG, "app", 7)
            out.append((not objects.answered, answer))
            carried, answers = objects.dump(), objects.dump_answers()
        return out

    def missed(self, count, minutes=17):
        """`count` starts, `minutes` apart, none of them on the issue's own slot: each time it comes round, no Plan starts in it."""
        first = next(t for t in range(int(SETTLED), int(SETTLED) + 7200, 60) if not any(
            incremental.resync_due("app", 7, t + n * minutes * 60) for n in range(4)))
        starts = [first]
        while len(starts) < count:
            after = starts[-1] + minutes * 60
            while incremental.resync_due("app", 7, after):
                after += 60
            starts.append(after)
        return starts

    def test_a_missed_slot_never_makes_an_answer_older_than_an_hour(self):
        starts = self.missed(30)
        self.assertFalse([t for t in starts if incremental.resync_due("app", 7, t)], "its slot is missed every time")
        asked = [at for at, (fresh, _answer) in zip(starts, self.rounds("issue_events", starts)) if fresh]
        self.assertGreater(len(asked), 5)
        self.assertLess(len(asked), 15, "and memory still answers most")
        used = [at - max(a for a in asked if a <= at) for at in starts]
        self.assertLessEqual(max(used), incremental.AGE_MOST)
        self.assertGreater(max(used), 40 * 60)

    def test_an_edited_comment_that_moves_no_date_is_seen_within_the_hour(self):
        """Where comments may come from memory: GitHub moves no issue's updated_at for an edited one."""
        self.gh.comment_map[("app", 7)] = [{"id": 1, "body": "before", "created_at": STAMP}]

        def change(which):
            if which == 1:
                self.gh.comment_map[("app", 7)] = [{"id": 1, "body": "after", "created_at": STAMP}]
        starts = self.missed(6)
        words = [answer[0]["body"] for _fresh, answer in self.rounds("comments", starts, change)]
        self.assertEqual(words[0], "before")
        late = [at for at, word in zip(starts, words) if word == "before"]
        self.assertLessEqual(max(late) - starts[0], incremental.AGE_MOST)
        self.assertEqual(words[-1], "after")

    def test_an_answer_kept_without_its_time_or_from_later_is_asked(self):
        for given, asked in (({"issue_events": 0}, False), ({}, True), (None, True), ({"issue_events": 10 ** 9}, True)):
            self.asked.clear()
            client, objects = self.client(self.kept())
            row = objects.old[("app", 7)]
            row.pop("given")
            if given is not None:
                row["given"] = given
            client.issue_events(fx.ORG, "app", 7)
            self.assertEqual(bool(self.asked), asked, given)

    def test_github_is_asked_when_anything_is_in_doubt(self):
        for why, document, kwargs in (
                ("the issue moved", self.kept(updated=LATER), {}),
                ("its digest is not its answer's", self.kept(sha="0" * 64), {}),
                ("a changed answer under the old digest", {"answers": [dict(self.kept()["answers"][0], answer=[{"event": "x"}])]}, {}),
                ("off: the shadow only", self.kept(), {"answer": False}),
                ("a kind always read", self.kept(), {"skip": ("issue_events",)}),
                ("the control repository: its ledgers are read whole", self.kept(), {"whole": ("APP",)}),
                ("read before GitHub settled", self.kept(), {"listed_at": SETTLED - 60}),
                ("no list of the tick before", self.kept(), {"listed_at": None}),
                ("its resync tick", self.kept(), {"clock": lambda: next(t * incremental.TICK_SECONDS for t in range(incremental.RESYNC_TICKS)
                                                                         if incremental.resync_due("app", 7, t * incremental.TICK_SECONDS))})):
            self.asked.clear()
            client, objects = self.client(document, **kwargs)
            self.assertEqual(client.issue_events(fx.ORG, "app", 7), self.answer, why)
            self.assertEqual(self.asked, [(fx.ORG, "app", 7)], why)

    def production(self):
        """A configuration as this engine's home runs it (ticket 4476; tests/test_this_business.py holds its own
        business.yml to these values): never a copy's business.yml, which may leave the incremental Plan off."""
        import dataclasses
        return dataclasses.replace(fx.cfg(), plan_incremental="on", plan_incremental_skip=("issue_trust", "comments", "issue_events", "issue_edits"),
                                   plan_incremental_pulls="shadow", plan_incremental_checks="shadow")

    def test_the_production_configuration_is_on_for_the_issue_read_alone(self):
        """`issue` from memory; every per-issue read an authorisation rests on, GitHub's; the pull request and check
        reads in the shadow."""
        cfg = self.production()
        self.assertEqual((incremental.mode(cfg), incremental.pulls_mode(cfg), incremental.checks_mode(cfg)), ("on", "shadow", "shadow"))
        self.assertEqual(set(incremental.KINDS) - incremental.skipped(cfg), {"issue"})

    def test_with_memory_that_disagrees_only_the_issue_read_comes_from_it(self):
        """The Plan's own wrapper from the production configuration, memory holding another answer than GitHub's for
        every per-issue kind: the `issue` read is answered from memory; issue_events, issue_edits, comments and
        issue_trust go to GitHub; and nothing of the control repository comes from memory."""
        import dataclasses
        cfg = dataclasses.replace(self.production(), org=fx.ORG, control_repo="ledgers")
        stale = {"stale": True}
        kinds = ("issue", "issue_events", "issue_edits", "comments", "issue_trust")
        for repo in ("app", "ledgers"):
            if repo not in self.gh.items:
                self.gh.add_repo(repo)
                self.gh.add_issue(repo, 7)
                self.gh.items[repo][0]["updated_at"] = STAMP
            asked = []
            for kind in kinds:
                original = getattr(type(self.gh), kind)
                setattr(self.gh, kind, (lambda k, o: lambda *a, **kw: (asked.append(k), o(self.gh, *a, **kw))[1])(kind, original))
            objects = incremental.Objects()
            objects.keep_answers = True
            objects.lists_old = {repo: {"listed_at": SETTLED, "open": {}}}
            document = {"answers": [{"repo": repo, "number": 7, "key": kind, "updated_at": STAMP, "sha256": incremental.digest(stale), "answer": stale}
                                    for kind in kinds]}
            self.assertEqual(objects.load_answers(document), "")
            objects.old = read_before(document)
            client = incremental.for_config(self.gh, objects, cfg, "on")
            client._clock = quiet_clock(repo)
            client.open_items(fx.ORG, repo)
            got = {kind: getattr(client, kind)(fx.ORG, repo, 7) for kind in kinds}
            from_memory = {kind for kind, answer in got.items() if answer == stale}
            self.assertEqual(from_memory, {"issue"} if repo == "app" else set(), repo)
            self.assertEqual(set(asked), set(kinds) - from_memory, repo)

    def test_only_what_may_come_from_memory_is_kept_in_the_lab(self):
        """As business.yml has it, the `issue` read alone goes to the lab: 22 December 2026 the comments and edits
        nothing ever took from there made up all but a few of the answers, and one of them stopped every read."""
        import dataclasses
        cfg = dataclasses.replace(self.production(), org=fx.ORG, control_repo="ledgers")
        self.gh.add_repo("ledgers")
        self.gh.add_issue("ledgers", 7)
        self.gh.items["ledgers"][0]["updated_at"] = STAMP
        kinds = ("issue", "issue_events", "issue_edits", "comments", "issue_trust")
        for how, kept in (("on", {("app", "issue")}), ("shadow", {(repo, kind) for repo in ("app", "ledgers") for kind in kinds})):
            objects = incremental.Objects()
            objects.keep_answers = True
            client = incremental.for_config(self.gh, objects, cfg, how)
            for repo in ("app", "ledgers"):
                client.open_items(fx.ORG, repo)
                for kind in kinds:
                    getattr(client, kind)(fx.ORG, repo, 7)
            self.assertEqual({(repo, key.partition("|")[0]) for repo, _number, key in objects.answers_new}, kept, how)

    def test_on_and_never_working_is_said_in_the_ticks_report(self):
        client, objects = self.client({"answers": []}, skip=("comments",))
        objects.old = {("app", 7): {"updated_at": STAMP, "reads": {"issue_events": incremental.digest(self.answer)}, "counts": {}}}
        client.issue_events(fx.ORG, "app", 7)
        self.assertEqual(objects.nothing_given("on"), "The Plan's memory gave nothing this tick: 0 answer(s) came from the lab, and GitHub was "
                                                      "asked for 1 read(s) of issues that had not moved.")
        self.assertEqual(objects.nothing_given("shadow"), "")
        objects.checks.answered = 1
        self.assertEqual(objects.nothing_given("on"), "", "a check read from memory is something")
        client, objects = self.client(self.kept())
        client.issue_events(fx.ORG, "app", 7)
        self.assertEqual(objects.nothing_given("on"), "")

    def test_the_labs_copy_must_be_what_the_tick_before_read(self):
        """A kind that was skipped until now: its row in the lab is from before, GitHub has answered otherwise since."""
        for reads, asked in (({"issue_events": incremental.digest(self.answer)}, []), ({"issue_events": "0" * 64}, [(fx.ORG, "app", 7)]),
                             ({}, [(fx.ORG, "app", 7)])):
            self.asked.clear()
            client, objects = self.client(self.kept())
            objects.old = {("app", 7): {"updated_at": STAMP, "reads": reads, "counts": {}, "given": dict.fromkeys(reads, 0)}}
            client.issue_events(fx.ORG, "app", 7)
            self.assertEqual(self.asked, asked)

    def test_a_fresh_issue_read_never_comes_from_memory(self):
        stale = {"stale": True}
        objects = incremental.Objects()
        objects.keep_answers = True
        objects.lists_old = {"app": {"listed_at": SETTLED, "open": {}}}
        document = {"answers": [{"repo": "app", "number": 7, "key": "issue", "updated_at": STAMP, "sha256": incremental.digest(stale), "answer": stale}]}
        self.assertEqual(objects.load_answers(document), "")
        objects.old = read_before(document)
        client = incremental.Incremental(self.gh, objects, fx.ORG, answer=True, clock=quiet_clock())
        client.open_items(fx.ORG, "app")
        self.assertEqual(client.issue(fx.ORG, "app", 7), stale, "memory answers the planner's survey")
        self.assertEqual(client.fresh_issue(fx.ORG, "app", 7), self.gh.issue(fx.ORG, "app", 7), "GitHub answers a decision")

    def test_each_issue_is_read_afresh_once_an_hour(self):
        due = [tick for tick in range(incremental.RESYNC_TICKS * 4) if incremental.resync_due("app", 7, tick * incremental.TICK_SECONDS)]
        self.assertEqual(len(due), 4)
        self.assertEqual({b - a for a, b in zip(due, due[1:])}, {incremental.RESYNC_TICKS})

    def test_the_answers_leave_by_their_own_file_only(self):
        """ticket 1230: the answers hold the company's text: they go to the lab
        by plan-answers.json, never into the kept artifact."""
        objects = incremental.Objects()
        objects.keep_answers = True
        listed(objects)
        objects.observe("comments", "app", 7, (), {}, [{"id": 1, "body": "the launch words"}])
        self.assertIn("the launch words", json.dumps(objects.dump_answers()))
        self.assertNotIn("the launch words", json.dumps(objects.dump()))
        self.assertEqual(objects.dump_answers()["answers"][0]["sha256"], incremental.digest([{"id": 1, "body": "the launch words"}]))
        quiet = incremental.Objects()
        listed(quiet)
        quiet.observe("comments", "app", 7, (), {}, [1])
        self.assertEqual(quiet.dump_answers(), {"answers": []}, "off keeps nothing")

    def test_bad_answers_are_left_out(self):
        objects = incremental.Objects()
        good = self.kept()["answers"][0]
        self.assertEqual(objects.load_answers({"answers": [good, dict(good, repo="../x"), dict(good, number="7"), dict(good, key="Bad Key"),
                                                           dict(good, updated_at="yesterday"), "x"]}), "")
        self.assertEqual(list(objects.answers_old), [("app", 7, "issue_events")])
        self.assertNotEqual(incremental.Objects().load_answers(None), "")

    def test_the_same_plan_answered_from_the_lab(self):
        def plan_of(document_from=None):
            gh = FakeGitHub()
            for name in ("app", "web"):
                gh.add_repo(name)
            gh.add_issue("app", 1)
            gh.add_issue("app", 2, actor="mallory")
            gh.add_issue("web", 3)
            for items in gh.items.values():
                for item in items:
                    item["updated_at"] = STAMP
            objects = incremental.Objects()
            objects.keep_answers = True
            objects.lists_old = {name: {"listed_at": SETTLED, "open": {}} for name in ("app", "web")}
            if document_from is not None:
                objects.load_answers(document_from)
                objects.old = read_before(document_from)
            client = incremental.Incremental(gh, objects, fx.ORG, answer=document_from is not None, clock=lambda: 1)
            out = json.dumps(planner.build_plan(fx.cfg(), client, NOW, 2, ()), sort_keys=True)
            return out, objects
        first, objects = plan_of()
        self.assertGreater(len(objects.answers_new), 0)
        again, objects = plan_of(json.loads(json.dumps(objects.dump_answers())))
        self.assertEqual(again, first)
        self.assertGreater(sum(objects.answered.values()), 0, "some reads were answered from the lab")


if __name__ == "__main__":
    unittest.main()
