"""A hand-over through the engine (ticket 4881, control#5589): a work run's
finish job records the task's next hand-over from `OUT/handover.json` in the
Reviews ledger, the tick turns it into one keyed comment on the task's
existing tracker item, and the next run of the task starts with its notes
and work links.

The ledger is written and read by the engine's own code (agentlib/
ledgerwrite.py `append`, runtime.py `ledger_comments`) over fake_github's
GitHub (`LedgerGitHub`), whose comment answers carry the fields GitHub's do
(id, body, user.login, created_at, updated_at, html_url, issue_url: the
"issue-comment" response of the same API docs, below). That shape is held
to a recorded real answer: tests/fixtures/forge-tickets-15.0.13.json keeps
what a real Forgejo 15.0.13 answered for
GET repos/acme/app/issues/1/comments (recorded by tests/forge_tickets_proof.py,
2026-12-23; Forgejo serves the same comment object, and is the code's main
home, CR-203); `StandIns` checks the stand-in's keys against it and reads a
hand-over line back out of that recorded comment. The stand-in refuses what GitHub's "Create an issue
comment" refuses: a comment on an issue the repository does not have (404)
and a blank body or one over 65,536 characters (422). Source: GitHub REST
API, POST /repos/{owner}/{repo}/issues/{issue_number}/comments, API version
2022-11-28 (docs.github.com/en/rest/issues/comments, read 2026-12-23), and
the 422 "body is too long (maximum is 65536 characters)" GitHub answered
the lab on 2026-12-11 (tests/test_digest_size.py). `StandIns` holds it to
that.

The tracker comment goes through the broker's real `POST /v1/plane/updates`
route over test_broker's `FakePlane`, a `plane_routes.Plane151` (Plane
1.5.1's routes and verbs, read from the lab's backend image), which answers
409 for a second comment with an external id the item already has. The real
Plane does the same: broker/tests/plane_e2e.py (run by plane_e2e.sh against
a real Plane 1.5.1) sends one update twice and checks "the same update
again is present", and fails on any 4xx but that 409 (its docstring);
broker/broker.py `PlaneDesk` maps that 409 to `present`. `StandIns` holds
the fake to the 409 and to the 405 Plane 1.5.1 answers for a verb its
comment route does not serve (plane_routes.ROUTES, `work-items/<uuid>/
comments/`: GET and POST only). What Plane answers for a comment on an item
it does not have could not be read from here (its source is not reachable
from this machine), so no test here says what that answer is."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx  # puts scripts/ on the path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Appended, never first: broker/tests has modules named as tests/ has (test_homes, test_desk, ...), and a
# discover run of tests/ must keep finding its own.
for where in (os.path.join(ROOT, "broker"), os.path.join(ROOT, "broker", "tests")):
    if where not in sys.path:
        sys.path.append(where)

import plane_routes  # noqa: E402
import test_broker as tb  # noqa: E402  (the module, so none of its tests run here)
import work  # noqa: E402
from agentlib import handover, handoveract, ledgerread, planner, runtime, trackers  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

RUN = 7001
NOVA = {"id": "tester", "assigned_by": "planner", "callsign": "Tester", "role": "tester"}
WANTED = {"to": {"kind": "ghost", "id": "reviewer"}, "done": ["Wrote the parser fix."], "learned": ["The old input is still valid."],
          "left": ["Review the fix against the issue."], "work": [{"kind": "commit", "ref": "a" * 40}]}
INPUTS = {"repo": "app", "issue": 12, "subject": "", "branch": "agent/issue-12", "timeout_minutes": 10, "reason": "start", "mode": "new", "family": "gpt"}


def setUpModule():
    if "github" not in tb.KEYS:
        tb.setUpModule()


RECORDED = os.path.join(ROOT, "tests", "fixtures", "forge-tickets-15.0.13.json")   # a real Forgejo's answers (the module's docstring)
GITHUB_MAX_BODY = 65536   # GitHub's issue comment body limit (see the module's docstring)


class LedgerGitHub(fx.FakeGitHub):
    """fake_github's GitHub, keeping each comment as GitHub answers it and
    refusing what GitHub refuses (see the module's docstring)."""

    def comment(self, owner, name, number, body):
        path = f"repos/{owner}/{name}/issues/{int(number)}/comments"
        known = [i["number"] for i in self.control_issues] if name == fx.CONTROL else [i["number"] for i in self.items.get(name, [])]
        if owner != fx.ORG or int(number) not in known:
            raise GitHubError(404, "POST", path, "Not Found")
        if not isinstance(body, str) or not body.strip():
            raise GitHubError(422, "POST", path, "Validation Failed; body cannot be blank")
        if len(body) > GITHUB_MAX_BODY:
            raise GitHubError(422, "POST", path, "Validation Failed; body is too long (maximum is 65536 characters)")
        super().comment(owner, name, number, body)
        made = sum(len(v) for v in self.comment_map.values()) + 1
        at = fx.markers.iso(fx.NOW)
        # The documented issue-comment object (the fields a recorded real answer carries, `StandIns`).
        entry = {"id": made, "body": body, "user": {"id": 41898282, "login": ACTIONS_BOT}, "created_at": at, "updated_at": at,
                 "html_url": f"https://github.com/{owner}/{name}/issues/{int(number)}#issuecomment-{made}",
                 "issue_url": f"https://api.github.com/repos/{owner}/{name}/issues/{int(number)}"}
        self.comment_map.setdefault((name, number), []).append(entry)
        return entry


class HandoverWiring(tb.PlaneCase):
    def setUp(self):
        super().setUp()
        self.gh, self.cfg = LedgerGitHub(), fx.cfg()
        self.gh.state_issue(planner.REVIEWS_TITLE, 330)
        self.addCleanup(ledgerread.forget)
        for target, name, value in ((runtime, "now", fx.NOW), (runtime, "run_id", RUN), (work, "ledger_client", self.gh)):
            patch = mock.patch.object(target, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, handoveract.FILE)

    def hand_over(self, wanted=WANTED, on_shift=NOVA) -> str:
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(wanted, handle)
        return work.record_handover(self.gh, self.cfg, INPUTS, {handoveract.FILE: self.path}, on_shift, 19, fx.NOW)

    def ledger(self) -> list:
        return [c for c in self.gh.comment_map[(fx.CONTROL, 330)] if c["body"].startswith("<!-- agent-handover ")]

    def chain(self) -> list:
        found = handoveract.entries(runtime.ledger_comments(self.gh, self.cfg, planner.REVIEWS_TITLE), ACTIONS_BOT)
        return handoveract.chain_for(found, "app#12")[0]

    def test_a_submitted_hand_over_is_one_persisted_chain_and_a_retry_writes_nothing(self):
        self.assertEqual(self.hand_over(), "")
        self.assertEqual(len(self.ledger()), 1)
        self.assertTrue(self.ledger()[0]["body"].startswith(f"<!-- agent-handover task=app#12 seq=1 run={RUN} -->\n"))
        records = self.chain()
        self.assertEqual([(r["seq"], r["from"], r["to"]) for r in records],
                         [(1, {"kind": "ghost", "id": "tester"}, {"kind": "ghost", "id": "reviewer"})])
        self.assertEqual(records[0]["links"], [{"kind": "run", "ref": str(RUN)}, {"kind": "pull", "ref": "app#19"}, {"kind": "commit", "ref": "a" * 40}])
        # The finish job run again (GitHub's re-run): the same hand-over, no second line.
        self.assertEqual(self.hand_over(), "")
        self.assertEqual(len(self.ledger()), 1)

    def test_a_repository_named_in_capitals_links_its_pull_request_in_lower_case(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(WANTED, handle)
        self.assertEqual(work.record_handover(self.gh, self.cfg, dict(INPUTS, repo="App"), {handoveract.FILE: self.path}, NOVA, 19, fx.NOW), "")
        (record,) = self.chain()
        self.assertEqual(record["task"], "app#12")
        self.assertIn({"kind": "pull", "ref": "app#19"}, record["links"])

    def test_the_next_hand_over_follows_the_holder_and_a_non_holder_is_refused(self):
        self.assertEqual(self.hand_over(), "")
        refused = self.hand_over(dict(WANTED, to={"kind": "line", "id": "design"}))
        self.assertIn("only the task's holder hands it over", refused)
        self.assertEqual(len(self.ledger()), 1)
        reviewer = dict(NOVA, id="reviewer")
        self.assertEqual(self.hand_over(dict(WANTED, to={"kind": "line", "id": "design"}, done=["Reviewed."]), reviewer), "")
        records = self.chain()
        self.assertEqual([r["seq"] for r in records], [1, 2])
        self.assertIn({"kind": "handover", "ref": "app#12/1"}, records[1]["links"])

    def test_what_the_finish_job_refuses(self):
        self.assertIn("no ghost nobody on the roster", self.hand_over(dict(WANTED, to={"kind": "ghost", "id": "nobody"})))
        self.assertIn("no ghost is on this run's start line", self.hand_over(on_shift=None))
        self.assertIn("notes", self.hand_over(dict(WANTED, done=[], learned=[], left=[])))
        self.assertIn("an object with `to`", self.hand_over({"to": WANTED["to"], "why": "extra"}))
        self.assertEqual(self.ledger(), [])

    def test_a_ledger_github_refuses_is_said_on_the_run_and_nothing_is_kept(self):
        self.gh.fail["comment"] = GitHubError(502, "POST", "repos/x/y/issues/330/comments", "Bad Gateway")
        self.assertEqual(self.hand_over(), "the hand-over was not recorded (502)")
        del self.gh.fail["comment"]
        self.assertEqual(self.ledger(), [])
        # The next finish job (GitHub's re-run) writes it.
        self.assertEqual(self.hand_over(), "")
        self.assertEqual(len(self.ledger()), 1)

    def test_the_tracker_item_gets_one_keyed_comment(self):
        self.assertEqual(self.hand_over(), "")
        found = handoveract.entries(runtime.ledger_comments(self.gh, self.cfg, planner.REVIEWS_TITLE), ACTIONS_BOT)
        line = {"repo": "app", "issue": 12, "item": tb.ITEM_A, "project": tb.PROJECT, "ref": "ticket 12"}
        updates, notes = handoveract.tracker_updates("plane", found, [line], fx.NOW)
        self.assertEqual(notes, [])
        self.assertEqual([u["key"] for u in updates], ["handover/app/12/1"])
        status, answer = self.update(updates)
        self.assertEqual(status, 200, answer)
        self.assertEqual([row["result"] for row in answer["results"]], ["posted"])
        # The tick sends it again (a retry, or the next tick within RESEND_HOURS): present, nothing new on the item.
        self.assertEqual(self.hand_over(), "")
        again, _notes = handoveract.tracker_updates(
            "plane", handoveract.entries(runtime.ledger_comments(self.gh, self.cfg, planner.REVIEWS_TITLE), ACTIONS_BOT), [line], fx.NOW)
        self.assertEqual(again, updates)
        status, answer = self.update(again)
        self.assertEqual([row["result"] for row in answer["results"]], ["present"])
        on_item = [key for key in self.fake.comments if key.startswith(f"{tb.ITEM_A}/handover/")]
        self.assertEqual(on_item, [f"{tb.ITEM_A}/handover/app/12/1"])
        text = self.fake.comments[on_item[0]]["comment_html"]
        self.assertIn("Hand-over 1 of app#12: ghost tester to ghost reviewer", text)
        self.assertIn("Review the fix against the issue.", text)
        # Past RESEND_HOURS it is no longer sent.
        later, _notes = handoveract.tracker_updates("plane", found, [line], fx.NOW + timedelta(hours=handoveract.RESEND_HOURS + 1))
        self.assertEqual(later, [])

    def test_the_receiving_run_starts_with_the_notes_and_work_links(self):
        self.assertEqual(self.hand_over(), "")
        with mock.patch.object(work, "stored_handoff", return_value=None):
            brief = work.build_prompt(self.cfg, None, INPUTS, "main", {"title": "Fix the parser", "body": "The parser drops old input."})
        start = brief.index("This task was handed over: ghost tester gave it to ghost reviewer")
        block = brief[start:]
        for words in ("BEGIN HAND-OVER OF THIS TASK", "Done:\n- Wrote the parser fix.", "Learned:\n- The old input is still valid.",
                      "Left:\n- Review the fix against the issue.", f"Work: run {RUN}, pull app#19, commit {'a' * 40}"):
            self.assertIn(words, block)
        # Before the ticket's own text, as the handoff note is.
        self.assertLess(start, brief.index("BEGIN ISSUE #12 TITLE"))

    def test_a_run_of_a_task_with_no_hand_over_is_told_nothing(self):
        with mock.patch.object(work, "stored_handoff", return_value=None):
            brief = work.build_prompt(self.cfg, None, INPUTS, "main", {"title": "Fix the parser", "body": "The parser drops old input."})
        self.assertNotIn("HAND-OVER OF THIS TASK", brief)
        self.assertIn("OUT/handover.json", brief)


class StandIns(tb.PlaneCase):
    """The two stand-ins refuse what the real services refuse (the module's
    docstring cites each)."""

    def test_the_ledger_github_refuses_what_github_refuses(self):
        gh = LedgerGitHub()
        gh.state_issue(planner.REVIEWS_TITLE, 330)
        for args, status in (((fx.ORG, fx.CONTROL, 331, "x"), 404), (("someone-else", fx.CONTROL, 330, "x"), 404),
                             ((fx.ORG, fx.CONTROL, 330, " \n"), 422), ((fx.ORG, fx.CONTROL, 330, "x" * (GITHUB_MAX_BODY + 1)), 422)):
            with self.assertRaises(GitHubError) as caught:
                gh.comment(*args)
            self.assertEqual(caught.exception.status, status, args[:3])
        self.assertEqual(gh.comment_map[(fx.CONTROL, 330)], [])
        made = gh.comment(fx.ORG, fx.CONTROL, 330, "x" * GITHUB_MAX_BODY)
        self.assertEqual((made["user"]["login"], gh.comment_map[(fx.CONTROL, 330)][-1]), (ACTIONS_BOT, made))
        # The longest hand-over line the engine writes is within it.
        self.assertLess(handoveract.MAX_COMMENT_CHARS, GITHUB_MAX_BODY)

    def test_the_ledger_githubs_comments_have_the_recorded_real_shape(self):
        with open(RECORDED, encoding="utf-8") as handle:
            real = json.load(handle)["asks"]["repos/acme/app/issues/1/comments?"][0][2]
        gh = LedgerGitHub()
        gh.state_issue(planner.REVIEWS_TITLE, 330)
        made = gh.comment(fx.ORG, fx.CONTROL, 330, "x")
        for recorded in real:
            # `pull_request_url` is Forgejo's own; GitHub's issue-comment object has none.
            self.assertEqual(set(made), set(recorded) - {"pull_request_url"})
            self.assertEqual(set(made["user"]), set(recorded["user"]))
            self.assertRegex(recorded["created_at"], r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
            self.assertRegex(made["created_at"], r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
        # The engine reads a hand-over line out of a real comment's shape, and only its author's.
        record = handover.create("app#12", {"kind": "ghost", "id": "tester"}, {"kind": "ghost", "id": "reviewer"}, left=["Review."], at=fx.NOW)
        line = dict(real[0], body=handoveract.comment(record, RUN))
        self.assertEqual([e["record"] for e in handoveract.entries([line], real[0]["user"]["login"])], [record])
        self.assertEqual(handoveract.entries([line], ACTIONS_BOT), [])

    def test_the_plane_stand_in_refuses_a_second_comment_and_an_unserved_verb(self):
        route = f"{tb.PLANE_URL}/api/v1/workspaces/acme/projects/{tb.PROJECT}/work-items/{{}}/comments/"
        body = json.dumps({"comment_html": "<p>x</p>", "external_id": f"{tb.ITEM_A}/handover/app/12/1", "external_source": "ghosts"}).encode()
        self.assertEqual(self.fake("POST", route.format(tb.ITEM_A), {}, body, 5)[0], 201)
        self.assertEqual(self.fake("POST", route.format(tb.ITEM_A), {}, body, 5)[0], 409)
        self.assertIn(("projects/<uuid:project_id>/work-items/<uuid:issue_id>/comments/", ("GET", "POST")), plane_routes.ROUTES)
        self.assertEqual(self.fake("PUT", route.format(tb.ITEM_A), {}, body, 5)[0], 405)
        self.assertEqual(len([k for k in self.fake.comments if k.startswith(f"{tb.ITEM_A}/handover/")]), 1)


class PlannerInput(unittest.TestCase):
    """What the tick's planner sends (the ready patch for scripts/agentlib/
    planner.py): the Plane ledger's lines as trackers.PLANE.lines reads them,
    and the Reviews ledger's hand-overs."""

    def test_planner_input_from_the_real_ledger_lines(self):
        marker = trackers.PLANE.marker("app", 12, tb.ITEM_A, tb.PROJECT, "ticket 12", 55)
        lines = trackers.PLANE.lines([fx.comment(marker, user=ACTIONS_BOT, at=fx.markers.iso(fx.NOW))], ACTIONS_BOT)
        record = handover.create("app#12", {"kind": "ghost", "id": "tester"}, {"kind": "ghost", "id": "reviewer"}, left=["Review."], at=fx.NOW)
        found = handoveract.entries([fx.comment(handoveract.comment(record, RUN), user=ACTIONS_BOT, at=fx.markers.iso(fx.NOW))], ACTIONS_BOT)
        updates, notes = handoveract.tracker_updates("plane", found, lines, fx.NOW)
        self.assertEqual(notes, [])
        self.assertEqual(updates, [trackers.handover_update("plane", tb.ITEM_A, tb.PROJECT, record)])
        self.assertIsNotNone(tb.broker.parse_plane_updates(json.dumps({"updates": updates}).encode()))

    def test_planner_input_for_work_with_no_issue(self):
        marker = trackers.PLANE.marker("app", 0, tb.ITEM_A, tb.PROJECT, "ticket 12", 55)
        lines = trackers.PLANE.lines([fx.comment(marker, user=ACTIONS_BOT, at=fx.markers.iso(fx.NOW))], ACTIONS_BOT)
        record = handover.create("ticket 12", {"kind": "ghost", "id": "tester"}, {"kind": "line", "id": "design"}, left=["Review."], at=fx.NOW)
        found = handoveract.entries([fx.comment(handoveract.comment(record, RUN), user=ACTIONS_BOT, at=fx.markers.iso(fx.NOW))], ACTIONS_BOT)
        updates, _notes = handoveract.tracker_updates("plane", found, lines, fx.NOW)
        self.assertEqual([u["key"] for u in updates], ["handover/ticket 12/1"])

    def test_a_foreign_or_mismatched_line_is_not_read(self):
        record = handover.create("app#12", {"kind": "ghost", "id": "tester"}, {"kind": "ghost", "id": "reviewer"}, left=["Review."], at=fx.NOW)
        body = handoveract.comment(record, RUN)
        foreign = fx.comment(body, user="someone", at=fx.markers.iso(fx.NOW))
        relabelled = fx.comment(body.replace("task=app#12 seq=1", "task=app#13 seq=1", 1), user=ACTIONS_BOT, at=fx.markers.iso(fx.NOW))
        self.assertEqual(handoveract.entries([foreign, relabelled], ACTIONS_BOT), [])
        self.assertEqual(len(handoveract.entries([fx.comment(body, user=ACTIONS_BOT, at=fx.markers.iso(fx.NOW))], ACTIONS_BOT)), 1)


class TheTickSendsIt(unittest.TestCase):
    """The tick's planner (`handover_updates`, from the ready patch on control#5589): a hand-over of today becomes one keyed
    update for the task's Plane item, sent again by the next tick under the same key, which the broker writes once. Read
    from the Reviews ledger the plan already loaded, never a second time."""

    def test_one_update_now_and_the_same_key_next_tick(self):
        import test_plane as tp
        base = tp.Base("run")
        base.setUp()
        base.ledger(tp.ledger_line())
        base.mirror()
        record = handover.create("app#501", {"kind": "ghost", "id": "tester"}, {"kind": "ghost", "id": "reviewer"}, left=["Review the fix."],
                                 at=fx.NOW - timedelta(hours=2))
        base.gh.state_issue(planner.REVIEWS_TITLE, 330, [fx.comment(handoveract.comment(record, RUN), user=ACTIONS_BOT, at=fx.ago(hours=2))])
        seen = []
        real = handoveract.entries
        with mock.patch.object(handoveract, "entries", lambda comments, author: seen.append(comments) or real(comments, author)):
            first, second = base.plan(), base.plan()
        mine = lambda p: [u for u in p["plane_updates"] if u["key"].startswith("handover/")]  # noqa: E731
        self.assertEqual([u["key"] for u in mine(first)], ["handover/app/501/1"])
        self.assertEqual(mine(first), mine(second), "the next tick sends the same keyed update; the broker writes it once")
        self.assertEqual(mine(first)[0]["item"], tp.uid(7))
        self.assertTrue(seen and all(any(handoveract._LINE.match(c.get("body") or "") for c in comments) for comments in seen),
                        "the comments it reads are the Reviews ledger's, as the plan loaded them")
        # Older than the resend window: nothing is sent any more.
        old = handover.create("app#501", {"kind": "ghost", "id": "tester"}, {"kind": "ghost", "id": "reviewer"}, left=["Review."],
                              at=fx.NOW - timedelta(hours=handoveract.RESEND_HOURS + 1))
        base.gh.comment_map[(fx.CONTROL, 330)] = [fx.comment(handoveract.comment(old, RUN), user=ACTIONS_BOT, at=fx.ago(hours=handoveract.RESEND_HOURS + 1))]
        self.assertEqual(mine(base.plan()), [])


if __name__ == "__main__":
    unittest.main()
