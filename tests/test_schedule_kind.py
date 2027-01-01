"""A job VECTOR drafted (docs/lead.md, "Jobs: the schedule kind"): the edit
the lead leaves and the file it makes (agentlib/scheduledraft.py), what
policy.yml decides for each provenance, the planner's two actions, and
act.py drafting a pull request in the control repository and merging it
only on the owner's yes to that exact file."""

import json
import os
import unittest
from datetime import date
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import act
from agentlib import leadtickets, markers, planner, policy, scheduledraft, schedules
from agentlib.github import ACTIONS_BOT

POLICY = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n')
LEAD_ISSUE = 90
MAIN = "e" * 40
CURRENT = ("---\nname: Weekly recap\nwhen: fri 16:00\ntools:\n  - github-read\nmay_file: 0\nrepos: any\nghost_role: scribe\n---\n"
           "The week in the repositories in scope, in under 400 words.\n")
TODAY = date(2026, 11, 27)


def edit(action="add", job="stale-tickets", **more) -> str:
    body = {"schedule_edit": 1, "action": action, "id": job}
    if action == "add":
        body.update(set={"name": "Stale tickets", "when": "mon 09:00", "tools": ["github-read"], "may_file": 0, "ghost_role": "scribe"},
                    prompt="List the tickets nobody touched in 14 days, one table per repository.")
    body.update(more)
    return json.dumps(body)


def request(n=1, action="add", job="stale-tickets", provenance="owner_verified", body=None, **changes) -> dict:
    base = {
        "request_id": (f"{n:x}" * 32)[:32], "business": "acme", "kind": "schedule", "repo": "control", "title": f"Schedule {action}: {job}",
        "body": body if body is not None else edit(action, job), "paths": [f"schedules/{job}.md"], "size": 1,
        "source": {"intake_id": f"{n + 100:032x}", "provenance": provenance, "quote": "add a job for stale tickets"}, "agreement": "agreed",
        "decided_at": "2026-11-27T19:00:00Z",
    }
    base.update(changes)
    if provenance in policy.ANSWER_PROVENANCES:
        base["resolution"] = {"v": 1, "tenant": "acme", "request_id": "req_" + "0123456789abcdefghjkmnpqrs", "short_id": "Q-7", "version": 1,
                              "choice": "add", "option_kind": "choose", "answered_by": "sub-1", "role": policy.ANSWER_PROVENANCES[provenance],
                              "via": "phone", "device": None, "answered_at": "2026-11-27T19:30:00Z",
                              "event": {"session_id": "ses_" + "0123456789abcdefghjkmnpqrs", "seq": 9}}
        base["sig"] = "ed25519:" + "A" * 86 + "=="
    return base


class Draft(unittest.TestCase):
    def test_add_change_pause_resume_tune(self):
        text, job, notes, model = scheduledraft.make(scheduledraft.parse_edit(edit()), None, TODAY)
        self.assertEqual((job.id, job.when, job.tools, job.may_file, job.auto_start, job.enabled), ("stale-tickets", "mon 09:00", ("github-read",), 0, False, True))
        self.assertIn("auto_start: false", text)
        changed, job, _n, _m = scheduledraft.make(scheduledraft.parse_edit(edit("change", "weekly-recap", set={"when": "fri 17:00", "may_file": 2})), CURRENT, TODAY)
        self.assertEqual((job.when, job.may_file, job.ghost_role, job.tools), ("fri 17:00", 2, "scribe", ("github-read",)))
        self.assertIn("The week in the repositories", changed)
        paused, job, _n, _m = scheduledraft.make(scheduledraft.parse_edit(edit("pause", "weekly-recap")), CURRENT, TODAY)
        self.assertFalse(job.enabled)
        self.assertFalse(schedules.is_due(job, NOW.replace(hour=0), __import__("zoneinfo").ZoneInfo("America/Los_Angeles")))
        resumed, job, _n, _m = scheduledraft.make(scheduledraft.parse_edit(edit("resume", "weekly-recap")), paused, TODAY)
        self.assertTrue(job.enabled)
        self.assertNotIn("enabled", resumed)
        tuned, job, _n, _m = scheduledraft.make(scheduledraft.parse_edit(edit("tune", "weekly-recap", notes=["too long", "name the repositories"])),
                                                CURRENT, TODAY)
        self.assertTrue(tuned.endswith("## The owner's feedback (2026-11-27)\n\n- too long\n- name the repositories\n"), tuned)
        # A model's name is put as its tier (docs/schedules.md, "Which model").
        text, job, notes, model = scheduledraft.make(scheduledraft.parse_edit(edit(set={"name": "Stale tickets", "when": "mon 09:00", "tools": ["web"],
                                                                                   "may_file": 1, "model": "hive"})), None, TODAY)
        self.assertIn("\nmodel: local\n", text)
        self.assertEqual((model, job.model, notes), ("local", "local", []))
        # An engine whose schedules know no `model` key still drops it, and says so.
        self.assertNotIn("model", scheduledraft.drop_model(text))

    def test_refusals(self):
        def rule(body, current=None):
            with self.assertRaises(scheduledraft.DraftError) as caught:
                scheduledraft.make(scheduledraft.parse_edit(body), current, TODAY)
            return caught.exception.rule

        self.assertEqual(rule("not json"), "schedule-invalid")
        self.assertEqual(rule(json.dumps({"schedule_edit": 1, "action": "add", "id": "x", "set": {}, "prompt": "p" * 30, "extra": 1})), "schedule-invalid")
        self.assertEqual(rule(edit(set={"name": "X", "when": "mon 09:00", "tools": ["github-read", "web"], "may_file": 0})), "schedule-invalid")
        self.assertEqual(rule(edit(set={"name": "X", "when": "mon 09:00", "tools": ["github-read"], "may_file": 4})), "schedule-invalid")
        self.assertEqual(rule(edit(set={"name": "X", "when": "mon 09:00", "tools": ["lab-read"], "may_file": 0})), "schedule-invalid")
        self.assertEqual(rule(edit(set={"name": "X", "when": "hourly :20", "tools": ["github-read"], "may_file": 0})), "schedule-invalid")
        self.assertEqual(rule(edit(set={"name": "X", "when": "someday", "tools": ["github-read"], "may_file": 0})), "schedule-invalid")
        self.assertEqual(rule(edit(prompt="---\nname: evil\n---\nanything at all, long enough")), "schedule-invalid")
        self.assertEqual(rule(edit(set={"name": "X", "when": "mon 09:00", "tools": ["github-read"], "may_file": 0, "auto_start": True})),
                         "schedule-invalid")
        self.assertEqual(rule(edit(), CURRENT), "schedule-exists")
        self.assertEqual(rule(edit("change", "weekly-recap", set={"when": "fri 17:00"})), "schedule-missing")
        self.assertEqual(rule(edit("pause", "weekly-recap", notes=["x"])), "schedule-invalid")
        self.assertEqual(rule(edit("tune", "weekly-recap", notes=[])), "schedule-invalid")
        self.assertEqual(rule(edit("tune", "weekly-recap", notes=["x\ny"])), "schedule-invalid")
        self.assertEqual(rule(edit("change", "weekly-recap", set={"tools": ["web"]}), CURRENT.replace("may_file: 0", "may_file: 0\nauto_start: true")),
                         "schedule-invalid")


class Policy(unittest.TestCase):
    def decide(self, req, pol=POLICY, today=NOW.date()):
        return policy.check(policy.parse_request(req), fx.cfg(), pol, policy.Counters(today=today))

    def test_each_provenance(self):
        self.assertEqual(self.decide(request()), ("propose", "schedule.draft"))
        self.assertEqual(self.decide(request(provenance="owner_direction")), ("propose", "schedule.draft"))
        self.assertEqual(self.decide(request(provenance="request_answer_owner")), ("start", "schedule.merge"))
        self.assertEqual(self.decide(request(provenance="request_answer_member")), ("propose", "schedule.member"))
        self.assertEqual(self.decide(request(provenance="guest")), ("never", "schedule-provenance"))
        self.assertEqual(self.decide(request(repo="app")), ("never", "schedule-not-control-repo"))
        self.assertEqual(self.decide(request(paths=["schedules/a.md", "schedules/b.md"])), ("never", "schedule-path"))
        self.assertEqual(self.decide(request(paths=["policy.yml"])), ("never", "schedule-path"))
        off = policy.parse('lead:\n  enabled: false\n  owner: alice\n  review_by: "2027-02-27"\n')
        self.assertEqual(self.decide(request(provenance="request_answer_owner"), pol=off), ("propose", "lead-disabled"))
        self.assertEqual(self.decide(request(provenance="request_answer_owner"), today=date(2027, 3, 1)), ("propose", "review-by-passed"))
        stranger = policy.parse('lead:\n  owner: mallory\n  review_by: "2027-02-27"\n')
        self.assertEqual(self.decide(request(provenance="request_answer_owner"), pol=stranger), ("propose", "owner-not-allowed"))
        never = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\nnever:\n  kinds: [schedule]\n')
        self.assertEqual(self.decide(request(), pol=never), ("never", "never.schedule"))

    def test_owner_direction_starts_only_where_policy_lists_it(self):
        fix = {"request_id": "a" * 32, "business": "acme", "kind": "fix", "repo": "app", "title": "Fix the parser on empty input", "body": "b",
               "paths": ["src/parser.py"], "size": 10, "source": {"intake_id": "b" * 32, "provenance": "owner_direction", "quote": "fix it"},
               "agreement": "agreed", "decided_at": "2026-11-27T19:00:00Z"}
        counters = policy.Counters(autostart=True, today=NOW.date(), repo_in_scope=True, repo_has_checks=True, repo_private=True)
        self.assertEqual(policy.check(fix, fx.cfg(), POLICY, counters), ("propose", "provenance"))
        listed = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\nstart_alone:\n  provenance: [owner_verified, owner_direction]\n')
        self.assertEqual(policy.check(fix, fx.cfg(), listed, counters), ("start", "start_alone.fix"))


def ledger_line(req, number, outcome, rule, draft=None, run=fx.TICK_RUN):
    body = leadtickets.comment("control", number, req, outcome, rule, 1, run, "noted", draft)
    return fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=30))


class Plans(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, *requests, pol=POLICY):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), lead={"requests": list(requests), "policy": pol, "policy_error": "", "autostart": False})

    def actions(self, p):
        return [(a["type"], a["outcome"], a["rule"], a.get("mode"), a.get("pr")) for a in p["actions"] if a["type"] in ("draft_schedule", "merge_schedule")]

    def test_draft_merge_and_refusals(self):
        self.assertEqual(self.actions(self.plan(request())), [("draft_schedule", "propose", "schedule.draft", "draft", None)])
        self.assertEqual(self.actions(self.plan(request(provenance="request_answer_member"))),
                         [("draft_schedule", "propose", "schedule.member", "record", None)])
        self.assertEqual(self.actions(self.plan(request(provenance="request_answer_owner"))),
                         [("draft_schedule", "never", "schedule-draft-missing", "record", None)])
        draft = {"path": "schedules/stale-tickets.md", "sha256": "1" * 64, "branch": "schedule-draft/stale-tickets-00000000", "action": "add"}
        self.gh.state_issue("Lead", LEAD_ISSUE, [ledger_line(request(), 41, "propose", "schedule.draft", draft)])
        (merge,) = [a for a in self.plan(request(2, provenance="request_answer_owner"))["actions"] if a["type"] == "merge_schedule"]
        self.assertEqual((merge["pr"], merge["sha256"], merge["branch"], merge["outcome"]), (41, "1" * 64, draft["branch"], "start"))
        # A draft line someone else wrote counts for nothing.
        self.gh.control_issues.clear()
        self.gh.state_issue("Lead", LEAD_ISSUE, [ledger_line(request(), 41, "propose", "schedule.draft", draft, run=fx.work_run("app", 7))])
        self.assertEqual(self.actions(self.plan(request(2, provenance="request_answer_owner")))[0][2], "schedule-draft-missing")
        # Answered as recorded, as any request of the lead's.
        self.gh.control_issues.clear()
        self.gh.state_issue("Lead", LEAD_ISSUE, [ledger_line(request(), 41, "propose", "schedule.draft", draft)])
        p = self.plan(request())
        self.assertEqual(self.actions(p), [])
        self.assertEqual(p["lead_results"], [{"request_id": request()["request_id"], "outcome": "propose", "rule": "schedule.draft", "repo": "control",
                                              "issue": 41}])
        self.assertEqual(self.actions(self.plan(request(3), pol=None)), [("draft_schedule", "never", "policy-unreadable", "record", None)])

    def test_a_merge_line_counts_toward_none_of_the_leads_limits(self):
        merged = ledger_line(request(provenance="request_answer_owner"), 41, "start", "schedule.merge")
        self.gh.state_issue("Lead", LEAD_ISSUE, [merged] * 1)
        pol = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\nlimits:\n  starts_per_day: 1\n')
        self.gh.add_issue("app", 12, labels=())
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        fix = {"request_id": "c" * 32, "business": "acme", "kind": "fix", "repo": "app", "title": "Fix the parser on empty input", "body": "b",
               "paths": ["src/parser.py"], "size": 10, "source": {"intake_id": "d" * 32, "provenance": "owner_verified", "quote": "fix it"},
               "agreement": "agreed", "decided_at": "2026-11-27T19:00:00Z"}
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), lead={"requests": [fix], "policy": pol, "policy_error": "", "autostart": True})
        self.assertEqual([(a["outcome"], a["rule"]) for a in p["actions"] if a["type"] == "file_lead_ticket"], [("start", "start_alone.fix")])


class Acts(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.branches[("control", "main")] = MAIN
        self.gh.contents[("control", MAIN, "schedules/weekly-recap.md")] = CURRENT
        self.actor = act.Actor(fx.cfg(), None, self.gh, "main")
        patcher = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "LEAD_AUTOSTART": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def lines(self):
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        return leadtickets.lines(comments, ACTIONS_BOT)

    def draft(self, req=None):
        req = req or request()
        self.actor.run({"actions": [{"type": "draft_schedule", "repo": "control", "request": req, "outcome": "propose", "rule": "schedule.draft",
                                     "mode": "draft", "why": "asked"}]})
        return req

    def merge(self, line_, req=None, **over):
        action = {"type": "merge_schedule", "repo": "control", "request": req or request(2, provenance="request_answer_owner"), "outcome": "start",
                  "rule": "schedule.merge", "pr": line_["issue"], "sha256": line_["draft"]["sha256"], "branch": line_["draft"]["branch"],
                  "action": line_["draft"]["action"], "draft_request": line_["request"], "why": "the owner said yes"}
        action.update(over)
        self.actor.run({"actions": [action]})

    def test_draft_then_merge(self):
        req = self.draft()
        branch = "schedule-draft/stale-tickets-11111111"
        (made,) = self.gh.did("create_branch")
        self.assertEqual((made[2], made[3]), (branch, MAIN))
        (put,) = self.gh.did("put_file")
        self.assertEqual((put[2], put[3]), ("schedules/stale-tickets.md", branch))
        (pull,) = self.gh.did("create_pull")
        self.assertEqual((pull[2], pull[4], pull[5]), ("Schedule add: stale-tickets", branch, "main"))
        self.assertIn("merges only on the owner's yes", pull[3])
        self.assertNotIn("@", pull[3])
        (written,) = self.lines()
        self.assertEqual((written["repo"], written["issue"], written["outcome"], written["rule"]), ("control", 40, "propose", "schedule.draft"))
        self.assertEqual(written["draft"], {"path": "schedules/stale-tickets.md", "sha256": scheduledraft.sha256(put[4]), "branch": branch, "action": "add"})
        self.assertEqual(self.actor.lead_results[-1], {"request_id": req["request_id"], "outcome": "propose", "rule": "schedule.draft", "repo": "control",
                                                       "issue": 40})
        self.gh.files[("control", 40)] = [{"filename": "schedules/stale-tickets.md"}]
        self.merge(written)
        (merged,) = self.gh.did("merge")
        self.assertEqual((merged[2], merged[3], merged[4]), (40, self.gh.branches[("control", branch)], "squash"))
        self.assertEqual(merged[5], "Schedule add: stale-tickets (#40)")
        self.assertEqual((self.lines()[-1]["outcome"], self.lines()[-1]["rule"], self.lines()[-1]["issue"]), ("start", "schedule.merge", 40))

    def test_a_held_draft_is_not_merged(self):
        """The hold counts here too, though the owner said yes to the draft (docs/security.md, "A hold on a merge")."""
        self.draft()
        (written,) = self.lines()
        self.gh.files[("control", 40)] = [{"filename": "schedules/stale-tickets.md"}]
        self.gh.pulls[("control", 40)]["labels"] = [{"name": "agent-gated-path"}]
        self.merge(written)
        self.assertEqual(self.gh.did("merge"), [])
        self.assertEqual((self.lines()[-1]["outcome"], self.lines()[-1]["rule"]), ("never", "held"))

    def test_a_changed_file_or_pull_request_is_never_merged(self):
        self.draft()
        (written,) = self.lines()
        self.gh.files[("control", 40)] = [{"filename": "schedules/stale-tickets.md"}]
        branch = written["draft"]["branch"]
        # Someone pushed to the draft's branch.
        self.gh.put_file("acme", "control", "schedules/stale-tickets.md", branch, CURRENT.replace("Weekly recap", "Other"), "edit")
        self.merge(written)
        self.assertEqual(self.gh.did("merge"), [])
        self.assertEqual((self.lines()[-1]["outcome"], self.lines()[-1]["rule"]), ("never", "schedule-draft-changed"))
        # More than the job's file.
        self.gh.files[("control", 40)] = [{"filename": "schedules/stale-tickets.md"}, {"filename": ".github/workflows/tick.yml"}]
        self.merge(written, sha256=scheduledraft.sha256(self.gh.contents[("control", self.gh.branches[("control", branch)], "schedules/stale-tickets.md")]))
        self.assertEqual(self.gh.did("merge"), [])
        # Not open any more.
        self.gh.pulls[("control", 40)]["state"] = "closed"
        self.merge(written)
        self.assertEqual(self.lines()[-1]["rule"], "schedule-draft-missing")
        self.assertEqual(self.gh.did("merge"), [])

    def test_a_tick_that_died_after_the_pull_request_takes_it_up(self):
        self.draft()
        self.gh.log = [e for e in self.gh.log if e[0] != "comment"]   # the line was never written
        self.actor = act.Actor(fx.cfg(), None, self.gh, "main")
        self.draft()
        self.assertEqual(len(self.gh.did("create_pull")), 1, "not opened twice")
        self.assertEqual(len(self.gh.did("create_branch")), 1)
        self.assertEqual(len(self.gh.did("put_file")), 1, "the same file is not committed again")
        (written,) = self.lines()
        self.assertEqual((written["issue"], written["rule"]), (40, "schedule.draft"))

    def test_a_second_draft_waits_and_an_invalid_one_is_refused(self):
        self.draft()
        self.draft(request(5))
        self.assertEqual(len(self.gh.did("create_pull")), 1)
        self.assertEqual((self.lines()[-1]["outcome"], self.lines()[-1]["rule"]), ("never", "schedule-draft-waiting"))
        self.draft(request(6, body=edit(set={"name": "X", "when": "mon 09:00", "tools": ["github-read", "web"], "may_file": 0})))
        self.assertEqual(self.lines()[-1]["rule"], "schedule-invalid")
        self.draft(request(7, job="weekly-recap", action="add", body=edit("add", "weekly-recap")))
        self.assertEqual(self.lines()[-1]["rule"], "schedule-exists")
        self.draft(request(8, action="change", job="weekly-recap", body=edit("change", "weekly-recap", set={"when": "fri 17:00"})))
        self.assertEqual(len(self.gh.did("create_pull")), 2)
        self.assertIn("when: fri 17:00", self.gh.did("put_file")[-1][4])

    def test_a_members_yes_is_written_down_and_merges_nothing(self):
        self.actor.run({"actions": [{"type": "draft_schedule", "repo": "control", "request": request(9, provenance="request_answer_member"),
                                     "outcome": "propose", "rule": "schedule.member", "mode": "record", "why": "a member said yes"}]})
        self.assertEqual(self.gh.did("merge") + self.gh.did("create_pull"), [])
        (written,) = self.lines()
        self.assertEqual((written["outcome"], written["rule"], written["issue"]), ("propose", "schedule.member", 0))


if __name__ == "__main__":
    unittest.main()
