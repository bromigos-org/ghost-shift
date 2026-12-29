"""Trial repositories (docs/how-it-works.md, "Trial repositories"): business.yml
`scope.trial_repos`. Out of every job as an excluded repository is, except a
ticket's own run, and there only for a ticket a person labelled
`model:<family>`; never public, never named by a schedule, listed as
`status: trial` in projects.yml; and nothing run there counts as the
business's (its ledger lines say `trial=1`, its waits are kept apart).

Also the lab writer: chosen only for a ticket labelled `model:lab`, and run in
the same job, with the same limits, as the GPT writer."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import stat
import tempfile
import types
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import codex_cli, config, feed, markers, opencode_cli, planner, projects, schedules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as handle:
        return handle.read()


def write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def trial_cfg(**limits):
    return dataclasses.replace(fx.cfg(**limits), trial_repos=("sandbox-work",))


class Settings(unittest.TestCase):
    def parse(self, scope: str):
        return config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n" + scope))

    def test_the_list(self):
        cfg = self.parse("  trial_repos: [sandbox-work]\n")
        self.assertEqual(cfg.trial_repos, ("sandbox-work",))
        self.assertTrue(cfg.is_trial("Sandbox-Work"))
        self.assertFalse(cfg.is_trial("app"))
        self.assertEqual(fx.cfg().trial_repos, (), "none unless a business names one")

    def test_what_it_refuses(self):
        for scope, why in (("  trial_repos: [control]\n", "control repository"),
                           ("  trial_repos: [paused]\n", "also in `exclude_repos`"),
                           ("  trial_repos: [old-archive]\n", "also in `exclude_repos`"),
                           ("  trial_repos: [a, A]\n", "once"),
                           ("  trial_repos: [\"x/y\"]\n", "repository names"),
                           ("  trial_repos: sandbox-work\n", "repository names")):
            with self.subTest(scope=scope), self.assertRaises(config.ConfigError) as caught:
                self.parse(scope)
            self.assertIn(why, str(caught.exception))

    def test_out_of_every_job_but_a_tickets_own_run(self):
        cfg = trial_cfg()
        private, public = fx.repo("sandbox-work"), fx.repo("sandbox-work", public=True)
        self.assertIn("trial repository", cfg.excluded_reason(private), "the doctor's, the schedules', every other job's question")
        self.assertIsNone(cfg.excluded_reason(private, trial_ok=True), "the planner's ticket path, work.py, review.py")
        self.assertIn("never public", cfg.excluded_reason(public, trial_ok=True), "a trial repository cannot be public-facing")
        self.assertIsNone(cfg.excluded_reason(fx.repo("app")), "other repositories as before")
        self.assertIsNone(cfg.excluded_reason(fx.repo("app"), trial_ok=True))

    def test_only_the_ticket_paths_ask_with_trial_ok(self):
        """Every caller of excluded_reason that passes trial_ok is a ticket's own run."""
        callers = {}
        for folder in ("scripts", os.path.join("scripts", "agentlib")):
            for name in sorted(os.listdir(os.path.join(ROOT, folder))):
                if name.endswith(".py"):
                    text = read(ROOT, folder, name)
                    found = len(re.findall(r"excluded_reason\([^)]*trial_ok=True", text))
                    if found:
                        callers[name] = found
        self.assertEqual(callers, {"work.py": 2, "review.py": 1, "planner.py": 1})


class Projects(unittest.TestCase):
    ENTRY = 'status: trial\nabout: "A sandbox where merges mean nothing."\nvisibility: private\nsandbox: small\n'

    def parse(self, entry: str):
        return projects.parse("projects:\n  sandbox-work:\n" + "".join(f"    {line}\n" for line in entry.strip().splitlines()))

    def test_a_trial_project(self):
        held = self.parse(self.ENTRY).get("sandbox-work")
        self.assertEqual(held.status, "trial")
        self.assertFalse(held.kept, "no slot in the keeper's rota")

    def test_never_public_facing_and_watched_by_no_job(self):
        for entry, why in ((self.ENTRY.replace("private", "public"), "never public-facing"),
                           (self.ENTRY + 'release_by: workflow\nrelease_flow: "Pushes to main publish it."\n', "releases nothing"),
                           (self.ENTRY + "watched_by: [project-keeper]\n", "no job watches"),
                           (self.ENTRY + "healthy: [ci-green]\n", "no health checks"),
                           (self.ENTRY + "keeper_day: fri\n", "never looks at")):
            with self.subTest(entry=entry), self.assertRaises(projects.ProjectsError) as caught:
                self.parse(entry)
            self.assertIn(why, str(caught.exception))

    def test_the_companys_other_repositories_can_be_read_there_alone(self):
        self.assertIs(self.scoped("").company_reads, False)
        self.assertEqual(self.scoped("  trial_repos: [sandbox-work]\n  company_reads: trial\n").company_reads, "trial")
        self.assertIs(self.scoped("  company_reads: true\n").company_reads, True)
        for scope in ("  company_reads: trial\n", "  trial_repos: [sandbox-work]\n  company_reads: company\n", "  company_reads: 1\n"):
            with self.subTest(scope), self.assertRaises(config.ConfigError):
                self.scoped(scope)

    def test_the_open_web_can_be_theirs_alone(self):
        self.assertIs(self.scoped("").open_web, False)
        self.assertEqual(self.scoped("  trial_repos: [sandbox-work]\n  open_web: trial\n").open_web, "trial")
        self.assertIs(self.scoped("  open_web: true\n").open_web, True)
        for scope in ("  open_web: trial\n", "  trial_repos: [sandbox-work]\n  open_web: some\n", "  open_web: 1\n", "  open_web: 1.0\n", "  open_web: \"true\"\n"):
            with self.subTest(scope), self.assertRaises(config.ConfigError):
                self.scoped(scope)

    def scoped(self, scope):
        return config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n" + scope))

    def test_business_and_projects_agree(self):
        registry = self.parse(self.ENTRY)
        self.assertEqual(projects.trial_refusals(registry, ("sandbox-work",)), [])
        self.assertIn("does not name it", projects.trial_refusals(registry, ())[0])
        self.assertIn("does not list", projects.trial_refusals(None, ("sandbox-work",))[0])
        active = projects.parse('projects:\n  sandbox-work:\n    status: active\n    about: "Some thing we keep."\n    visibility: private\n    healthy: [ci-green]\n')
        self.assertIn("does not list", projects.trial_refusals(active, ("sandbox-work",))[0])


class Schedules(unittest.TestCase):
    def job(self, extra: str):
        return schedules.parse("job", f"---\nname: Job\nwhen: weekdays 07:00\ntools: [github-read]\n{extra}---\nSay what happened in the last day.\n")

    def test_no_schedule_may_name_one(self):
        for extra in ("repos: [app, sandbox-work]\n", "read_files: [\"sandbox-work:README.md\"]\n"):
            with self.subTest(extra=extra):
                (refusal,) = schedules.trial_refusals([self.job(extra)], ("sandbox-work",))
                self.assertIn("names sandbox-work, a trial repository", refusal)
        self.assertEqual(schedules.trial_refusals([self.job("repos: [app]\n"), self.job("")], ("sandbox-work",)), [],
                         "`repos: any` leaves it out by itself: excluded_reason without trial_ok")

    def test_the_tick_and_the_check_refuse_it(self):
        import plan  # scripts/plan.py
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "schedules"))
            text = fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  trial_repos: [sandbox-work]\n")
            write(os.path.join(root, "business.yml"), text)
            write(os.path.join(root, "projects.yml"), "projects:\n  sandbox-work:\n" + "".join(f"    {line}\n" for line in Projects.ENTRY.strip().splitlines()))
            write(os.path.join(root, "schedules", "watch.md"), "---\nname: Watch\nwhen: weekdays 07:00\ntools: [github-read]\nrepos: [sandbox-work]\n---\nSay what happened in the last day.\n")
            with mock.patch("builtins.print") as said:
                self.assertEqual(plan.main(["--check", "--config", os.path.join(root, "business.yml")]), 1)
            self.assertIn("watch: names sandbox-work, a trial repository", " ".join(str(c) for c in said.call_args_list))


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("sandbox-work")

    def works(self, p):
        return [(a["repo"], a["issue"], a["family"]) for a in p["actions"] if a["type"] == "work"]

    def test_only_a_ticket_a_person_chose_a_writer_for(self):
        self.gh.add_issue("sandbox-work", 3)
        self.gh.add_issue("sandbox-work", 4, labels=("agent-ready", "model:gpt"))
        self.gh.add_issue("sandbox-work", 5, labels=("agent-ready", "model:claude"))
        self.gh.add_issue("app", 7)
        p = planner.build_plan(dataclasses.replace(trial_cfg(max_parallel_work=4), work_gpt_model="gpt-6.2-sol"), self.gh, NOW, 2)
        self.assertEqual(sorted(self.works(p)), [("app", 7, "claude"), ("sandbox-work", 4, "gpt"), ("sandbox-work", 5, "claude")])
        (wait,) = p["trial_waiting"]
        self.assertEqual((wait["repo"], wait["number"], wait["kind"]), ("sandbox-work", 3, "trial"))
        self.assertNotIn("sandbox-work", [w["repo"] for w in p["waiting"]], "never the business's waits")
        self.assertEqual([r["repo"] for r in p["repos"]["included"]], ["app"], "never in scope for anything else")
        self.assertEqual([r["repo"] for r in p["repos"]["trial"]], ["sandbox-work"])
        self.assertNotIn("sandbox-work", [e["repo"] for e in p["repos"]["excluded"]], "its sessions are not released")

    def test_a_person_s_pull_request_there_is_not_the_ghosts(self):
        self.gh.add_pull("sandbox-work", 9, 3, user=fx.OWNER)
        p = planner.build_plan(trial_cfg(), self.gh, NOW, 2)
        self.assertEqual([a for a in p["actions"] if a.get("repo") == "sandbox-work"], [])

    def test_a_public_one_is_left_out(self):
        self.gh.repos = [r for r in self.gh.repos if r["name"] != "sandbox-work"]
        self.gh.add_repo("sandbox-work", public=True)
        self.gh.add_issue("sandbox-work", 4, labels=("agent-ready", "model:gpt"))
        p = planner.build_plan(dataclasses.replace(trial_cfg(), work_gpt_model="gpt-6.2-sol"), self.gh, NOW, 2)
        self.assertEqual(self.works(p), [])
        self.assertIn("never public", next(e["why"] for e in p["repos"]["excluded"] if e["repo"] == "sandbox-work"))

    def test_without_the_setting_it_is_an_ordinary_repository(self):
        self.gh.add_issue("sandbox-work", 3)
        self.assertEqual(self.works(planner.build_plan(fx.cfg(), self.gh, NOW, 2)), [("sandbox-work", 3, "claude")])


class InLine(unittest.TestCase):
    """A trial ticket waits in the business's line, behind its own work, and
    says so on the ticket once it has waited two ticks."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("sandbox-work")

    def plan(self, **limits):
        return planner.build_plan(dataclasses.replace(trial_cfg(**limits), work_gpt_model="gpt-6.2-sol"), self.gh, NOW, 2)

    def notes(self, p):
        return [a for a in p["actions"] if a["type"] == "note" and a["repo"] == "sandbox-work"]

    def started(self, p):
        return [(a["repo"], a["issue"]) for a in p["actions"] if a["type"] == "work"]

    def test_behind_the_business_s_own_work_until_the_bound(self):
        """Labelled 30 minutes ago (inside 45): behind a business ticket labelled after it."""
        self.gh.add_issue("sandbox-work", 4, labels=("agent-ready", "model:gpt"), labeled_at=fx.ago(minutes=30))
        self.gh.add_issue("app", 7, labeled_at=fx.ago(minutes=10))
        p = self.plan(max_new_work_per_tick=1)
        self.assertEqual(self.started(p), [("app", 7)], "the older trial label does not jump the line yet")
        (wait,) = [w for w in p["trial_waiting"] if w["number"] == 4]
        self.assertEqual(wait["kind"], "queued")
        (note,) = self.notes(p)
        self.assertEqual(note["number"], 4)
        self.assertIn("<!-- agent-trial-wait epoch=", note["comment"])
        self.assertIn("Not started yet: ready; this tick already started 1 (max_new_work_per_tick).", note["comment"])
        # 19:30 UTC + 45 minutes = 20:15 UTC, 12:15 in Los Angeles.
        self.assertIn("This one is behind the business's own work until 12:15 PST, then by its own turn (`scope.trial_wait_minutes`: 45).", note["comment"])
        self.assertIn("At this tick it was number 2 in the line of ready tickets, and 1 started.", note["comment"])
        self.assertNotIn(4, [w["number"] for w in p["waiting"]], "still never the business's wait")

    def test_after_the_bound_by_its_own_label_s_time(self):
        """Labelled 3 hours ago (past 45): ahead of a business ticket labelled after it, behind one labelled before."""
        self.gh.add_issue("sandbox-work", 4, labels=("agent-ready", "model:gpt"), labeled_at=fx.ago(hours=3))
        self.gh.add_issue("app", 7, labeled_at=fx.ago(minutes=30))
        p = self.plan(max_new_work_per_tick=1)
        self.assertEqual(self.started(p), [("sandbox-work", 4)])
        self.gh.items["app"], self.gh.items["sandbox-work"] = [], []
        self.gh.add_issue("sandbox-work", 4, labels=("agent-ready", "model:gpt"), labeled_at=fx.ago(hours=3))
        self.gh.add_issue("app", 7, labeled_at=fx.ago(hours=4))
        p = self.plan(max_new_work_per_tick=1)
        self.assertEqual(self.started(p), [("app", 7)], "an older business label is still ahead")
        (note,) = self.notes(p)
        self.assertIn("This one is by its own turn now, its place set by its start label's time like any other ticket", note["comment"])

    def test_the_bound_is_a_setting(self):
        self.gh.add_issue("sandbox-work", 4, labels=("agent-ready", "model:gpt"), labeled_at=fx.ago(hours=3))
        self.gh.add_issue("app", 7, labeled_at=fx.ago(minutes=30))
        cfg = dataclasses.replace(trial_cfg(max_new_work_per_tick=1), work_gpt_model="gpt-6.2-sol", trial_wait_minutes=240)
        self.assertEqual(self.started(planner.build_plan(cfg, self.gh, NOW, 2)), [("app", 7)], "4 hours: still behind")
        self.assertEqual(fx.cfg().trial_wait_minutes, 45, "the default")
        scope = "scope:\n  include_public: true\n"
        self.assertEqual(config.parse(fx.BUSINESS.replace(scope, scope + "  trial_wait_minutes: 0\n")).trial_wait_minutes, 0)
        for bad in ("-1", "1441", "true", "\"45\""):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS.replace(scope, scope + f"  trial_wait_minutes: {bad}\n"))

    def test_said_once_and_only_after_two_ticks(self):
        self.gh.add_issue("sandbox-work", 4, labels=("agent-ready", "model:gpt"), labeled_at=fx.ago(minutes=10))
        self.gh.add_issue("app", 7, labeled_at=fx.ago(minutes=30))
        self.assertEqual(self.notes(self.plan(max_new_work_per_tick=1)), [], "ten minutes: one tick, not yet")
        self.gh.events[("sandbox-work", 4)] = [fx.labeled(l, at=fx.ago(minutes=25)) for l in ("agent-ready", "model:gpt")]
        (note,) = self.notes(self.plan(max_new_work_per_tick=1))
        self.gh.comment_map[("sandbox-work", 4)] = [fx.comment(note["comment"], user=fx.cfg().bot_login)]
        self.assertEqual(self.notes(self.plan(max_new_work_per_tick=1)), [], "once for this labelling")

    def test_a_ticket_without_a_model_label_is_told(self):
        self.gh.add_issue("sandbox-work", 3)
        (note,) = self.notes(self.plan())
        self.assertIn("it starts only with a person's model:claude, model:gpt or model:lab label", note["comment"])


class LabWriterOnlyByLabel(unittest.TestCase):
    """The lab writer is chosen in one place, planner.writer_for, and only
    for a ticket labelled `model:lab` or a `writer: lab` job's own article
    (decision 20261202-232216): never when Claude or GPT has no room."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.state_issue("Accounts", 1, [fx.limit(n, "schedule morning", NOW - timedelta(hours=n)) for n in (1, 2)])

    def families(self, cfg, accounts=2):
        p = planner.build_plan(cfg, self.gh, NOW, accounts)
        return [a["family"] for a in p["actions"] if a["type"] == "work"], p

    def test_never_chosen_for_room(self):
        self.gh.add_issue("app", 7)
        lab = dataclasses.replace(fx.cfg(), work_local_model="hive")
        # No Claude room and no GPT writer.
        self.assertEqual(self.families(lab)[0], [])
        self.assertEqual(self.families(lab, accounts=0)[0], [])
        # No Claude room and GPT at its plan's limit.
        line = markers.account_line(0, NOW - timedelta(minutes=5), "work app#6", fx.work_run("app", 6), until=NOW + timedelta(minutes=50))
        self.gh.state_issue("Accounts", 1, [fx.limit(n, "schedule morning", NOW - timedelta(hours=n)) for n in (1, 2)]
                            + [fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=4))])
        both = dataclasses.replace(lab, work_gpt_model="gpt-6.2-sol")
        families, p = self.families(both)
        self.assertEqual(families, [])
        self.assertNotIn("lab", json.dumps(p["waiting"]).replace("labelled", ""), "it waits for Claude or GPT, never for the lab")
        # Asked for GPT, it waits for GPT.
        self.gh.items["app"] = []
        self.gh.add_issue("app", 8, labels=("agent-ready", "model:gpt"))
        self.assertEqual(self.families(both)[0], [])

    def test_the_label_chooses_it(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", "model:lab"))
        self.assertEqual(self.families(dataclasses.replace(fx.cfg(), work_local_model="hive"))[0], ["lab"])
        families, p = self.families(fx.cfg())
        self.assertEqual(families, [], "labelled model:lab where the business has no work_local: it waits")
        self.assertIn("runs no ghost on the lab's model", json.dumps(p["waiting"]))

    def test_one_line_returns_the_lab(self):
        source = read(ROOT, "scripts", "agentlib", "planner.py")
        # writer_for itself; a lane (business.yml `writers.lanes`) is one other way, and only when the
        # business named the lab in that lane's chain, checked below; a `writer: lab` job's own article the other.
        body = source[source.index("    def writer_for("):source.index("    def lane_for(")]
        lane = source[source.index("    def lane_writer("):source.index("    def stricter_paths(")]
        self.assertEqual(len(re.findall(r'return self\.lab_writer\(\)', lane)), 1)
        self.assertIn('elif family == "lab":\n                self.choice = f"written by the lab\'s model: a {lane.name} ticket goes to {order} first"\n                return self.lab_writer()', lane,
                      "only for a lane whose chain names the lab")
        # The one other way since ticket 1541: the lab when the plans are out,
        # only under business.yml `work_local.when_plans_out` (tests/test_lab_when_plans_out.py).
        self.assertEqual(lane.count("self.lab_when_out("), 1)
        self.assertEqual(len(re.findall(r'return "lab"', body)), 1, "the wait where the business has no work_local")
        self.assertEqual(len(re.findall(r'return self\.lab_writer\(\)', body)), 2,
                         "a person's label or a `writer: lab` job's own article, and a fix round of a lab attempt")
        guard = body.index('if "model:lab" in labels or lab_job:')
        self.assertIn('lab_job = "" if labels & set(TRIAL_LABELS) else self.schedule_lab_writer(repo, issue)', body,
                      "the job's own article (tests/test_lab_writer_schedule.py), never when a label chose")
        self.assertTrue(all(m.start() > guard for m in re.finditer(r'return "lab"|return self\.lab_writer\(\)', body)))
        self.assertIn('if keep == "lab" and self.cfg.work_local_model:', body)
        self.assertLess(body.rindex("return self.lab_writer()"), body.index("wanted = "), "before the room-based choice")
        when_out = source[source.index("    def lab_when_out("):source.index("    def second_try_family(")]
        self.assertIn("if not (self.cfg.work_local_when_out and self.cfg.work_local_model):\n            return None", when_out)


class Ledgers(unittest.TestCase):
    def test_trial_runs_are_marked(self):
        start = markers.run_marker("start", "sandbox-work", 3, "20261130T120000Z", "new", 1, run=5, family="lab", trial=True)
        self.assertIn("trial=1", start)
        (entry,) = markers.run_entries([fx.comment(start, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertTrue(entry["trial"])
        self.assertEqual(entry["family"], "lab")
        plain = markers.run_marker("start", "app", 3, "20261130T120000Z", "new", 1, run=5)
        self.assertNotIn("trial", plain)
        self.assertFalse(markers.run_entries([fx.comment(plain, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)[0]["trial"])

        merged = markers.merged_marker("sandbox-work", 3, 9, fx.SHA, 77, "tick", 5, trial=True)
        (entry,) = markers.merged_entries([fx.comment(merged, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertTrue(entry["trial"])
        self.assertFalse(markers.merged_entries([fx.comment(markers.merged_marker("app", 3, 9, fx.SHA, 77, "tick"), user=fx.ACTIONS_BOT)],
                                                fx.ACTIONS_BOT)[0]["trial"])

        spent = markers.spent_line(0, 5, "sandbox-work", 3, {"input": 900, "output": 40}, None, trial=True)
        (entry,) = markers.spent_entries([fx.comment(spent, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertTrue(entry["trial"])
        self.assertEqual(entry["tokens"], {"input": 900, "output": 40})
        self.assertEqual(entry["windows"], {})

    def test_the_writers_pass_it(self):
        for path, count in (("act.py", 3), ("work.py", 3)):
            text = read(ROOT, "scripts", path)
            self.assertEqual(len(re.findall(r"trial=(?:self\.)?cfg\.is_trial\(", text)), count, path)


class Feed(unittest.TestCase):
    """A trial repository's cards follow their tickets like any other, marked
    `trial`, and never count: not in the business's starts, merges,
    rejections or lane sizes."""

    def test_counts(self):
        fake = types.SimpleNamespace(cfg=trial_cfg(), now=NOW, facts={"merged": [{"repo": "sandbox-work", "at": fx.ago(hours=1), "trial": True},
                                                                                {"repo": "app", "at": fx.ago(hours=1)}]})
        merged = feed._Feed.merged(fake)
        self.assertEqual([m["repo"] for m in merged], ["sandbox-work", "app"], "the trial's merge is known: its card ends")
        lines = [markers.run_marker("start", repo, 3, "20261127T180000Z", "new", 1, run=5, trial=trial)
                 for repo, trial in (("sandbox-work", True), ("app", False))]
        fake.run_lines = markers.run_entries([fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(hours=1)) for line in lines], fx.ACTIONS_BOT)
        self.assertEqual(len(feed._Feed.starts(fake)), 1)
        fake.reviews = [types.SimpleNamespace(repo=repo, at=NOW - timedelta(hours=1), verdict="request_changes", error="", risk="low")
                        for repo in ("sandbox-work", "app")]
        rejected = feed._Feed.rejections(fake)
        self.assertEqual([e.repo for e in rejected], ["sandbox-work", "app"])
        counts = feed._Feed.counts(fake, [], merged, rejected, feed._Feed.starts(fake))
        self.assertEqual((counts["seven_days"]["merged"], counts["seven_days"]["rejected"], counts["seven_days"]["started"]), (1, 1, 1),
                         "only the business's own")


class TrialCard(unittest.TestCase):
    """A trial ticket's card follows it to the end like any other (its merge
    closes it, as `pr.merged` and a done state), in the same lane any card
    would stand in, marked `trial` and "Trial · "; the business's counts and
    lane sizes do not change (GS-135 sat at "being merged" after its pull
    request merged, because the feed left trial merges out)."""

    def build(self, with_trial_merge):
        import test_status as ts
        gh = ts.fleet()
        gh.add_repo("sandbox-work")
        if with_trial_merge:
            gh.closed_pull_map["sandbox-work"] = [ts.closed_pull(6, 3, "Normalize repeated and edge dashes in slugs", merged=fx.ago(hours=1),
                                                                  repo="sandbox-work")]
            gh.comment_map[(ts.CONTROL, 3)] = gh.comment_map.get((ts.CONTROL, 3), []) + [
                fx.started("sandbox-work", 3, at=fx.ago(hours=2))]
        cfg = trial_cfg()
        plan = planner.build_plan(cfg, gh, NOW, 2, ts.SCHEDULES, facts=feed.collect)
        return plan, feed.build(cfg, gh, plan, ts.SCHEDULES, NOW, True, ts.TICK)

    def test_its_merge_closes_its_card_and_counts_nothing(self):
        from agentlib import sessions
        _plan, before = self.build(False)
        plan, after = self.build(True)
        (card,) = [e for e in after["recent"] if e["repo"] == "sandbox-work"]
        self.assertEqual((card["outcome"], card["issue"], card["pr"], card["trial"], card["lane"]), ("merged", 3, 6, True, "done"))
        self.assertEqual(card["phrase"], "Trial · Merged")
        self.assertEqual([m["trial"] for m in plan["status"]["merged"] if m["repo"] == "sandbox-work"], [True])
        for window in ("today", "seven_days"):
            self.assertEqual(after["counts"][window], before["counts"][window], "the business's counts are unchanged")
        self.assertEqual(after["lanes"], before["lanes"], "and so are its lanes' sizes")
        self.assertEqual(after["headline"], before["headline"])
        ctx = sessions.Context("acme", "acme", "control", "https://github.com", {"app": 101, "web": 102, "sandbox-work": 103})
        events = [e for e in sessions.feed_events(ctx, after) if e["payload"].get("repo") == "sandbox-work"]
        self.assertIn("pr.merged", [e["type"] for e in events], "the session learns its end")
        (state,) = [e for e in events if e["type"] == "state.changed"]
        self.assertEqual(state["payload"]["lane"], "done")


STANDIN = """#!/usr/bin/env python3
import json, os, sys
sys.stdin.read()
open(os.environ["SEEN_FILE"], "w").write(json.dumps(dict(os.environ)))
"""


class SameLimitsAsGPT(unittest.TestCase):
    """The lab writer's run gets what the GPT writer's gets, nothing wider."""

    def test_the_same_job(self):
        text = read(ROOT, ".github", "workflows", "work.yml")
        agent = text[text.index("\n  agent:\n"):]
        agent = agent[:re.search(r"\n  [a-z_-]+:\n", agent[1:]).start() + 1]
        # One job for every family: its runner, its token, its environment never depend on it.
        family_lines = [line.strip() for line in agent.splitlines() if "family" in line and not line.strip().startswith("#")]
        self.assertEqual(family_lines, ["- name: ${{ inputs.family == 'gpt' && 'Run the GPT writer' || inputs.family == 'lab' && 'Run OpenCode on the lab model' || 'Run Claude Code' }}",
                                        "WORK_FAMILY: ${{ inputs.family }}"])
        self.assertIn("    permissions: {}\n", agent)
        self.assertIn("runs-on: ${{ needs.prepare.outputs.shell || vars.AGENT_SHELL || inputs.runner }}", agent)
        self.assertNotIn("environment:", agent, "no environment, so no secret of one")
        self.assertIn("TICKET_PURPOSE: ${{ inputs.family == 'gpt' && 'author-gpt' || inputs.family == 'lab' && 'author-local' || 'author' }}", text)

    def test_the_same_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = os.path.join(tmp, "cli")
            write(binary, STANDIN)
            os.chmod(binary, os.stat(binary).st_mode | stat.S_IEXEC)
            work = os.path.join(tmp, "repo")
            os.makedirs(work)
            proxy = {"HTTPS_PROXY": "http://egress:3128", "HTTP_PROXY": "http://egress:3128", "NO_PROXY": "localhost"}
            leaks = {"GITHUB_TOKEN": "leak", "CLAUDE_CODE_OAUTH_TOKEN": "leak", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "leak", "AGENT_BROKER_URL": "leak"}
            seen = {}
            common = dict(key="gateway-key-1234", gateway_url="http://litellm.litellm.svc.cluster.local:4000", workdir=work, timeout=60, egress_temp=tmp)
            with mock.patch.dict(os.environ, leaks), mock.patch.object(codex_cli.egress_mod, "proxy_env", lambda environ, temp="": dict(proxy)):
                for name, run in (("gpt", lambda extra: codex_cli.run_exec(binary, "x", model="gpt-6.2-sol", home=os.path.join(tmp, "h-gpt"), extra_env=extra, **common)),
                                  ("lab", lambda extra: opencode_cli.run_exec(binary, "x", model="hive", api="chat", context_tokens=131072,
                                                                               home=os.path.join(tmp, "h-lab"), extra_env=extra, **common))):
                    out = os.path.join(tmp, f"{name}.json")
                    run({"SEEN_FILE": out, "AGENT_OUT": "/tmp/out", "CI": "true"})
                    seen[name] = json.loads(read(out))
        for env in seen.values():
            for leak in leaks:
                self.assertNotIn(leak, env)
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "no_proxy", "LAB_GATEWAY_KEY", "AGENT_OUT", "CI", "LANG"):
            self.assertEqual(seen["lab"].get(name), seen["gpt"].get(name), name)
        secretish = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.I)
        self.assertEqual(sorted(n for n in seen["lab"] if secretish.search(n)), ["LAB_GATEWAY_KEY"], "one credential, the gateway key")
        self.assertEqual(sorted(n for n in seen["gpt"] if secretish.search(n)), ["LAB_GATEWAY_KEY"])
        extra = sorted(set(seen["lab"]) - set(seen["gpt"]) - {"SEEN_FILE"})
        self.assertTrue(all(n.startswith(("OPENCODE_", "XDG_")) for n in extra), extra)


if __name__ == "__main__":
    unittest.main()
