"""An owner's change to a job from the Schedules screen, carried out by the
tick (docs/sessions.md, "The Schedules screen", "Acting"): decided by the
planner only for a company that turned it on, made by Act as a small pull
request to the control repository and merged on that choice, written in the
Choices ledger with its pull request, and told back to the store. And the
rule that only a person may put a job on a paid model or run a paid job
more often. No network."""

from __future__ import annotations

import dataclasses
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import act
from agentlib import choices, markers, planner, scheduledraft, schedules
from agentlib.github import ACTIONS_BOT, GitHubError

CHOICE = "cho_" + "e" * 26
MAIN = "a" * 40
FILE = "---\nname: Morning\npurpose: The morning report\nwhen: daily 18:05\ntools: [github-read]\nskip_unchanged: true\nquiet_hours: 12\n---\nReport on the repositories in scope, bluntly.\n"


class AppToken:
    """The business's App token over the same fake GitHub: what it writes is
    the App's (its pull requests are the App bot's), and every call it takes
    is logged, so a test can say which token did what."""

    def __init__(self, gh, login="acme-agent[bot]"):
        self.gh, self.login, self.calls = gh, login, []

    def __getattr__(self, name):
        method = getattr(self.gh, name)

        def call(*args, **kwargs):
            self.calls.append(name)
            out = method(*args, **kwargs)
            if name == "create_pull" and isinstance(out, dict):
                out["user"] = {"login": self.login}
            return out
        return call


def edit_choice(kind="edit_job", to=None, cid=CHOICE, **more):
    detail = {"job": "evening", "from": {"when": "daily 18:05"}, "to": to if to is not None else {"when": "daily 06:35,18:35"}, **more}
    return {"choice_id": cid, "choice": kind, "target": "evening", "detail": detail, "at": markers.iso(NOW)}


class Deciding(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.evening = schedules.parse("evening", FILE)
        self.on = dataclasses.replace(fx.cfg(), sessions_schedule_edits=True)

    def plan(self, doc, cfg_=None):
        return planner.build_plan(cfg_ or self.on, self.gh, NOW, 2, [self.evening], choices=doc)

    def test_a_change_becomes_an_act_only_where_it_is_turned_on(self):
        p = self.plan({"choices": [edit_choice()]})
        (action,) = [a for a in p["actions"] if a["type"] == "edit_schedule"]
        self.assertEqual((action["kind"], action["detail"]["job"], action["detail"]["to"], action["name"]),
                         ("edit_job", "evening", {"when": "daily 06:35,18:35"}, "Morning"))
        off = self.plan({"choices": [edit_choice()]}, fx.cfg())
        self.assertEqual(off["choice_outcomes"], [{"choice_id": CHOICE, "state": "refused", "line": choices.LINES["edits_off"]}])
        self.assertFalse([a for a in off["actions"] if a["type"] == "edit_schedule"])

    def test_the_apps_write_token_covers_the_control_repository_only_for_a_change(self):
        # tick.yml mints the App's write token for `write_repos`: the control
        # repository is in it only on a tick that carries a screen change.
        self.assertIn("control", self.plan({"choices": [edit_choice()]})["write_repos"])
        self.assertNotIn("control", self.plan({"choices": []})["write_repos"])
        self.assertNotIn("control", self.plan({"choices": [edit_choice()]}, fx.cfg())["write_repos"], "not where edits are off")

    def test_the_ticks_summary_names_each_change(self):
        # The plan step writes its summary before Act runs; an action with no
        # `repo` once failed it (KeyError), and with it the whole tick.
        import plan as plan_script
        for kind, words, job in (("edit_job", "change a job", "job evening"), ("duplicate_job", "copy a job", "job evening-2"),
                                 ("remove_job", "remove a job", "job evening")):
            more = {"new_id": "evening-2", "name": "Evening 2"} if kind == "duplicate_job" else {}
            p = self.plan({"choices": [edit_choice(kind, to={} if kind != "edit_job" else None, **more)]})
            # A job that never ran also gets its one late run (docs/schedules.md, "When a job is due"): not this test's.
            self.assertEqual([a["type"] for a in p["actions"] if not a.get("late")], ["edit_schedule"], kind)
            summary = plan_script.render_summary(p)
            self.assertIn(f"| {words}: an owner's choice on the Schedules screen | {job} |", summary)

    def test_a_job_that_is_gone_or_a_detail_of_another_shape(self):
        gone = dict(edit_choice(), target="nope", detail=dict(edit_choice()["detail"], job="nope"))
        self.assertEqual(self.plan({"choices": [gone]})["choice_outcomes"][0]["line"], choices.LINES["job_gone"])
        odd = edit_choice(to={"when": "daily 06:35", "visibility": "public"})
        self.assertIsNone(choices.parse({"choices": [odd]})[0]["detail"])
        self.assertEqual(self.plan({"choices": [odd]})["choice_outcomes"][0]["line"], choices.LINES["job_gone"])
        for bad in ({"to": {"model": "opus"}}, {"new_id": "Bad Id"}, {"job": "../x"}, {"name": "x\ny"}):
            self.assertIsNone(choices.detail_of({**edit_choice()["detail"], **bad}), bad)

    def test_a_change_carried_out_is_said_again_with_its_pull_request(self):
        url = "https://github.com/acme/control/pull/40"
        at = fx.ago(minutes=20)
        self.gh.state_issue("Choices", 30, [{"user": {"login": ACTIONS_BOT}, "created_at": at, "updated_at": at,
                                             "body": choices.comment(CHOICE, "edit_job", "evening", 0, fx.TICK_RUN, None, None, "Applied: x.", url)}])
        p = self.plan({"choices": [edit_choice()]})
        self.assertEqual(p["choice_outcomes"], [{"choice_id": CHOICE, "state": "done", "line": "Applied: x.", "url": url}])
        self.assertFalse([a for a in p["actions"] if a["type"] == "edit_schedule"])


class Acting(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.branches[("control", "main")] = MAIN
        self.gh.contents[("control", MAIN, "schedules/evening.md")] = FILE
        self.app = AppToken(self.gh)
        self.actor = act.Actor(dataclasses.replace(fx.cfg(), sessions_schedule_edits=True, timezone="America/Los_Angeles"), self.app, self.gh, "main")
        patcher = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_change(self, choice, name="Morning"):
        detail = choices.detail_of(choice["detail"])
        self.actor.run({"actions": [{"type": "edit_schedule", "choice_id": choice["choice_id"], "kind": choice["choice"], "detail": detail, "name": name,
                                     "at": choice["at"], "why": "an owner chose it"}]})

    def branch_text(self, path):
        branch = scheduledraft.screen_branch("evening", CHOICE)
        return self.gh.contents.get(("control", self.gh.branches[("control", branch)], path))

    def test_a_new_time_is_a_pull_request_merged_on_the_choice(self):
        self.run_change(edit_choice())
        text = self.branch_text("schedules/evening.md")
        self.assertIn("when: daily 06:35,18:35\n", text)
        self.assertEqual(text.replace("when: daily 06:35,18:35", "when: daily 18:05"), FILE, "nothing else in the file changes")
        (pull,) = self.gh.did("create_pull")
        self.assertEqual((pull[2], pull[4]), ("Schedule change: evening", scheduledraft.screen_branch("evening", CHOICE)))
        (merged,) = self.gh.did("merge")
        self.assertEqual((merged[2], merged[4]), (40, "squash"))
        url = "https://github.com/acme/control/pull/40"
        line = "Applied: Morning now runs every day at 6:35 AM and 6:35 PM, from its next run."
        self.assertEqual(self.actor.choice_outcomes, [{"choice_id": CHOICE, "state": "done", "line": line, "url": url}])
        ledger = next(e[3] for e in self.gh.did("comment") if "agent-choice" in e[3])
        (found,) = choices.lines([{"user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW), "updated_at": markers.iso(NOW), "body": ledger}],
                                 ACTIONS_BOT)
        self.assertEqual((found["kind"], found["repo"], found["url"]), ("edit_job", "evening", url))

    def test_model_and_skip(self):
        self.run_change(edit_choice(to={"model": "gateway", "skip_unchanged": False}))
        text = self.branch_text("schedules/evening.md")
        self.assertIn("model: gateway\n", text)
        self.assertNotIn("skip_unchanged", text)
        self.assertNotIn("quiet_hours", text, "it goes with skip_unchanged")
        self.assertEqual(self.actor.choice_outcomes[0]["line"], "Applied: Morning now runs on the gateway's model and runs the model every time, from its next run.")

    def test_remove_and_duplicate(self):
        self.run_change(edit_choice("remove_job", to={}))
        (deleted,) = self.gh.did("delete_file")
        self.assertEqual(deleted[2], "schedules/evening.md")
        self.assertEqual(self.actor.choice_outcomes[0]["line"], "Removed: Morning won't run again; its file is gone from the control repository.")
        self.gh.log.clear()
        self.actor.choice_outcomes.clear()
        other = "cho_" + "f" * 26
        self.run_change(edit_choice("duplicate_job", to={"when": "daily 07:05"}, cid=other, new_id="evening-2", name="Morning 2"))
        (put,) = self.gh.did("put_file")
        self.assertEqual(put[2], "schedules/evening-2.md")
        self.assertIn("name: Morning 2\n", put[4])
        self.assertIn("when: daily 07:05\n", put[4])
        self.assertEqual(self.actor.choice_outcomes[0]["line"],
                         "Added: Morning 2, a copy of Morning, runs every day at 7:05 AM. It does not start work or file tickets by itself.")
        # An id that exists by now is refused.
        self.gh.contents[("control", MAIN, "schedules/evening-3.md")] = FILE
        self.actor.choice_outcomes.clear()
        self.run_change(edit_choice("duplicate_job", to={}, cid="cho_" + "g" * 26, new_id="evening-3", name="Morning 3"))
        self.assertEqual(self.actor.choice_outcomes[0]["line"], choices.LINES["id_taken"])

    def test_a_copy_never_starts_work_or_files_by_itself(self):
        acting = FILE.replace("tools: [github-read]", "tools: [github-read]\nmay_file: 3\nauto_start: true")
        self.gh.contents[("control", MAIN, "schedules/evening.md")] = acting
        self.run_change(edit_choice("duplicate_job", to={"when": "daily 07:05"}, new_id="evening-2", name="Morning 2"))
        (put,) = self.gh.did("put_file")
        copy = schedules.parse("evening-2", put[4])
        self.assertEqual((copy.auto_start, copy.may_file, copy.file_to or "github"), (False, 0, "github"))
        self.assertNotIn("auto_start", put[4])
        self.assertTrue(self.actor.choice_outcomes[0]["line"].endswith("It does not start work or file tickets by itself."))

    def test_switching_it_on_is_a_change_of_its_own(self):
        self.gh.contents[("control", MAIN, "schedules/evening.md")] = FILE.replace("tools: [github-read]", "tools: [github-read]\nmay_file: 3")
        self.run_change(edit_choice(to={"auto_start": True}))
        text = self.branch_text("schedules/evening.md")
        self.assertIn("auto_start: true\n", text)
        self.assertEqual(self.actor.choice_outcomes[0]["line"],
                         "Applied: Morning now starts ghosts on the tickets it files, by itself, from its next run.")
        # The loader's rules still hold: a job that files nothing cannot start work.
        self.gh.contents[("control", MAIN, "schedules/evening.md")] = FILE
        self.actor.choice_outcomes.clear()
        self.run_change(edit_choice(to={"auto_start": True}, cid="cho_" + "h" * 26))
        self.assertTrue(self.actor.choice_outcomes[0]["line"].startswith("Refused: the file would not load: `auto_start` needs `may_file` above 0"))

    def test_a_file_that_would_not_load_is_refused_and_nothing_is_made(self):
        self.run_change(edit_choice(to={"when": "daily 06:35,07:05"}))
        self.assertEqual(self.actor.choice_outcomes[0]["state"], "refused")
        self.assertTrue(self.actor.choice_outcomes[0]["line"].startswith("Refused: the file would not load: "))
        self.assertFalse(self.gh.did("create_branch") or self.gh.did("create_pull") or self.gh.did("merge"))

    def test_made_already_by_a_tick_that_died(self):
        made, _path = scheduledraft.screen_text("edit_job", choices.detail_of(edit_choice()["detail"]), FILE)[1], None
        self.gh.contents[("control", MAIN, "schedules/evening.md")] = made
        self.run_change(edit_choice())
        self.assertFalse(self.gh.did("create_pull") or self.gh.did("merge"))
        self.assertEqual(self.actor.choice_outcomes[0]["state"], "done")

    def test_the_app_writes_the_change_and_the_workflows_token_only_reads(self):
        # The workflow's own token may not open a pull request (the
        # organisation's rule, kept); the business's App makes the change.
        control = AppToken(self.gh, login=None)
        self.actor.control = control
        self.run_change(edit_choice())
        self.assertEqual(self.actor.choice_outcomes[0]["state"], "done")
        writes = ("create_branch", "put_file", "delete_file", "create_pull", "merge", "close_pull", "delete_branch")
        for write in ("create_branch", "put_file", "create_pull", "merge", "delete_branch"):
            self.assertIn(write, self.app.calls, write)
        self.assertFalse([c for c in control.calls if c in writes], "the workflow's own token writes nothing of the change")
        self.assertIn("comment", control.calls, "the Choices ledger line stays the workflow's, as every ledger line")

    def test_without_the_app_it_says_so_in_plain_words_then_gives_up(self):
        patcher = mock.patch.object(act.runtime, "now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        actor = act.Actor(self.actor.cfg, None, self.gh, "main")
        detail = choices.detail_of(edit_choice()["detail"])
        change = {"type": "edit_schedule", "choice_id": CHOICE, "kind": "edit_job", "detail": detail, "name": "Morning", "why": "x"}
        actor.run({"actions": [dict(change, at=markers.iso(NOW))]})
        self.assertEqual(actor.failed, 0)
        self.assertEqual(actor.choice_outcomes, [])
        (line,) = [r[2] for r in actor.results if r[0] == "job change waits"]
        self.assertIn("this company's GitHub App is not set up for its tick", line)
        self.assertNotIn("403", line)
        self.assertFalse(self.gh.did("create_branch") or self.gh.did("create_pull"), "nothing is written without the App")
        actor.run({"actions": [dict(change, at=markers.iso(NOW - __import__("datetime").timedelta(hours=7)))]})
        self.assertEqual(actor.choice_outcomes[0], {"choice_id": CHOICE, "state": "refused", "line":
                         "Refused: this company's GitHub App is not set up for its tick, and only the App may open the change's pull request."})

    def test_a_pull_request_github_will_not_open_waits_then_is_refused_and_never_fails_the_tick(self):
        # Live in the sandbox (2026-12-01): its workflow token may not open
        # pull requests, and the 403 failed every tick while the choice waited.
        patcher = mock.patch.object(act.runtime, "now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gh.fail["create_pull"] = GitHubError(403, "POST", "pulls", "GitHub Actions is not permitted to create or approve pull requests.")
        self.run_change(edit_choice())
        self.assertEqual(self.actor.failed, 0, "the tick does not fail")
        self.assertEqual(self.actor.choice_outcomes, [], "pending: the next tick tries again")
        (what, where, outcome), = [r for r in self.actor.results if r[0] == "job change waits"]
        self.assertEqual(where, "evening")
        self.assertIn("403 GitHub Actions is not permitted", outcome)
        old = dict(edit_choice(), at=markers.iso(NOW - __import__("datetime").timedelta(hours=7)))
        self.run_change(old)
        self.assertEqual(self.actor.failed, 0)
        self.assertEqual(self.actor.choice_outcomes[0]["state"], "refused")
        self.assertEqual(self.actor.choice_outcomes[0]["line"],
                         "Refused: GitHub would not let the tick make the change: 403 GitHub Actions is not permitted to create or approve pull requests.")
        branch = scheduledraft.screen_branch("evening", CHOICE)
        self.assertTrue([e for e in self.gh.did("delete_branch") if branch in e], "its branch is removed")

    def test_one_choice_that_cannot_be_made_never_stops_the_others(self):
        patcher = mock.patch.object(act.runtime, "now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gh.fail["create_pull"] = GitHubError(403, "POST", "pulls", "not permitted")
        detail = choices.detail_of(edit_choice()["detail"])
        other = "cho_" + "f" * 26
        self.actor.run({"actions": [
            {"type": "edit_schedule", "choice_id": CHOICE, "kind": "edit_job", "detail": detail, "name": "Morning", "at": markers.iso(NOW), "why": "x"},
            {"type": "edit_schedule", "choice_id": other, "kind": "edit_job", "detail": detail, "name": "Morning", "at": markers.iso(NOW), "why": "x"}]})
        self.assertEqual(self.actor.failed, 0)
        self.assertEqual(len([r for r in self.actor.results if r[0] == "job change waits"]), 2, "each choice tried, each waits")

    def test_a_held_change_waits(self):
        """The hold counts here too (docs/security.md, "A hold on a merge"): no merge, and the choice stays open."""
        plain = self.gh.pull
        self.gh.pull = lambda *a: dict(plain(*a), labels=[{"name": "agent-gated-path"}])
        self.run_change(edit_choice())
        self.assertEqual(len(self.gh.did("create_pull")), 1)
        self.assertEqual(self.gh.did("merge") + self.gh.did("delete_branch"), [])
        self.assertEqual(self.actor.choice_outcomes, [])

    def test_a_merge_github_refuses_waits_then_is_refused(self):
        patcher = mock.patch.object(act.runtime, "now", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gh.fail["merge"] = GitHubError(405, "PUT", "merge", "Required status check is expected")
        self.run_change(edit_choice())
        self.assertEqual(self.actor.choice_outcomes, [], "pending: the next tick tries again")
        self.assertFalse([e for e in self.gh.did("comment") if "agent-choice" in e[3]], "no line until it is merged")
        self.run_change(edit_choice())
        self.assertEqual(len(self.gh.did("create_pull")), 1, "the same pull request")
        old = dict(edit_choice(), at=markers.iso(NOW - __import__("datetime").timedelta(hours=7)))
        self.run_change(old)
        self.assertEqual(self.actor.choice_outcomes[0]["state"], "refused")
        self.assertTrue(self.actor.choice_outcomes[0]["line"].startswith("Refused: the change could not be merged"))
        self.assertTrue(self.gh.did("close_pull"))


class FromATemplate(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.branches[("control", "main")] = MAIN
        self.cfg = dataclasses.replace(fx.cfg(), sessions_schedule_edits=True, timezone="America/Los_Angeles")
        patcher = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def choice(self, template="stale-tickets", new_id="stale-tickets", **to):
        return {"choice_id": CHOICE, "choice": "add_job", "target": new_id, "at": markers.iso(NOW),
                "detail": {"job": template, "template": template, "new_id": new_id, "name": "Stale tickets", "from": {}, "to": to}}

    def test_every_template_loads_as_a_job(self):
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates", "schedules")
        names = sorted(n[:-3] for n in os.listdir(root) if n.endswith(".md"))
        self.assertGreaterEqual(len(names), 6)
        for name in names:
            job = schedules.parse(name, scheduledraft.template_text(name))
            self.assertTrue(job.purpose and job.category, name)

    def test_the_ticks_summary_names_an_added_job(self):
        import plan as plan_script
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, [], choices={"choices": [self.choice(when="mon 09:10")]})
        self.assertEqual([a["type"] for a in p["actions"]], ["edit_schedule"])
        self.assertIn("| add a job from a template: an owner's choice on the Schedules screen | job stale-tickets |", plan_script.render_summary(p))

    def test_planned_and_made_from_the_templates_file(self):
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, [], choices={"choices": [self.choice(when="mon 09:10")]})
        (action,) = [a for a in p["actions"] if a["type"] == "edit_schedule"]
        actor = act.Actor(self.cfg, AppToken(self.gh), self.gh, "main")
        actor.run({"actions": [action]})
        (put,) = self.gh.did("put_file")
        self.assertEqual(put[2], "schedules/stale-tickets.md")
        self.assertIn("template: stale-tickets\n", put[4])
        self.assertIn("when: mon 09:10\n", put[4])
        self.assertEqual(actor.choice_outcomes[0]["line"], "Added: Stale tickets, from the template stale-tickets, runs every Monday at 9:10 AM.")
        gone = self.choice(template="no-such-template", new_id="x")
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, [], choices={"choices": [gone]})
        self.assertEqual(p["choice_outcomes"][0]["line"], choices.LINES["template_gone"])


class OnlyAPersonPaysMore(unittest.TestCase):
    def test_raises_paid(self):
        cfg_ = dataclasses.replace(fx.cfg(), schedule_model="local", schedule_local_model="hive")
        local = schedules.parse("j", FILE)
        gateway = schedules.parse("j", FILE.replace("tools:", "model: gateway\ntools:"))
        more = schedules.parse("j", FILE.replace("tools:", "model: gateway\ntools:").replace("daily 18:05", "daily 06:05,18:05"))
        fewer = schedules.parse("j", FILE.replace("tools:", "model: gateway\ntools:").replace("daily 18:05", "mon 18:05"))
        self.assertTrue(scheduledraft.raises_paid(local, gateway, cfg_), "onto a paid model")
        self.assertTrue(scheduledraft.raises_paid(gateway, more, cfg_), "a paid job more often")
        self.assertFalse(scheduledraft.raises_paid(gateway, fewer, cfg_))
        self.assertFalse(scheduledraft.raises_paid(gateway, local, cfg_))
        self.assertTrue(scheduledraft.raises_paid(None, gateway, cfg_), "a new paid job")

    def test_the_screen_is_a_persons_choice_and_nothing_else_writes_one(self):
        # A change comes only from the store's relay (an owner's signed-in
        # choice); the planner reads no other source of them.
        self.assertEqual(choices.EDIT_KINDS, ("edit_job", "duplicate_job", "remove_job", "add_job"))
        self.assertTrue(all(k in choices.KINDS for k in choices.EDIT_KINDS))


if __name__ == "__main__":
    unittest.main()
