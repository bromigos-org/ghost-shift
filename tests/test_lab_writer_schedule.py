"""A `writer: lab` job's own articles start on the lab's model with no
person's `model:lab` label (decision 20261202-232216; docs/schedules.md,
"The guide and blog writers"). Only a `content` ticket the job filed itself
(its run, checked), for a public repository or one in business.yml
`public_guard.sites`, naming exact files; anything else is chosen as before.
No network."""

from __future__ import annotations

import dataclasses
import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, CONTROL, NOW, FakeGitHub

import schedule
from agentlib import ghosttickets, planner, policy as policies, scheduledraft, schedules
from test_ghost_tickets import POLICY, proposal

LISTED = (POLICY.replace("provenance: [owner_verified, ghost_filed]", "provenance: [owner_verified, ghost_filed, schedule_filed]")
          .replace("  exclude_repos: [held]\n", "  exclude_repos: [held]\n  public_repos: true\n"))
HEAD = "---\nname: {name}\nwhen: mon 09:20\ntools: [github-read]\nmay_file: 1\nfile_to: tracker\nshape: ticket\nmodel: local\n{extra}---\nPlan one guide for the site from what shipped.\n"


def job(schedule_id="guide-writer", extra="writer: lab\n"):
    return schedules.parse(schedule_id, HEAD.format(name=schedule_id.replace("-", " ").capitalize(), extra=extra))


def article(repo="site", kind="content", paths=("content/guides/install-bromigos.md",), title="Write the guide: install bromigOS on a laptop"):
    entry = proposal(title, kind=kind, paths=list(paths), size=150, evidence="https://github.com/acme/site/pull/3",
                     why="A first install is the task most new people meet, and no guide covers it yet.",
                     acceptance="Done when the guide is in the article format and the site builds.")
    entry["repo"] = repo
    return entry


def schedule_line(entries, schedule_id="guide-writer", user=ACTIONS_BOT):
    run = fx.schedule_run(schedule_id)
    return fx.comment(ghosttickets.request_comment(CONTROL, 88, 0, run, "schedule", entries), user=user, at=fx.ago(minutes=20))


def start_line(issue, repo="site", schedule_id="guide-writer", kind="content", paths=("content/guides/install-bromigos.md",), user=ACTIONS_BOT,
               source="schedule"):
    made = ghosttickets.key(fx.schedule_run(schedule_id), source, 1)
    block = {"kind": kind, "max_changed_lines": 400, "paths": list(paths), "size": 150, "title": "Write the guide: install bromigOS", "source": source,
             "ghost": "", "role": "", "session": "", "where": "github"}
    return fx.comment(ghosttickets.comment(made, repo, issue, "start", f"start_alone.{kind}", (CONTROL, 88), 1, fx.TICK_RUN, block, "a note"),
                      user=user, at=fx.ago(hours=2))


class TheKey(unittest.TestCase):
    def test_writer_lab_needs_a_shaped_local_job(self):
        self.assertEqual(job().writer, "lab")
        self.assertEqual(job(extra="").writer, "")
        for bad in ("writer: claude\n", "writer: true\n"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                job(extra=bad)
        for text in (HEAD.replace("model: local\n", "model: frontier\n"), HEAD.replace("model: local\n", ""), HEAD.replace("shape: ticket\n", ""),
                     HEAD.replace("{extra}", "{extra}no_public: true\n")):
            with self.assertRaises(schedules.ScheduleError, msg=text):
                schedules.parse("guide-writer", text.format(name="Guide writer", extra="writer: lab\n"))

    def test_never_drafted_and_never_copied(self):
        self.assertIn("writer", scheduledraft.INERT)
        with self.assertRaises(scheduledraft.DraftError):
            scheduledraft.check("guide-writer", HEAD.format(name="Guide writer", extra="writer: lab\nrepos: any\n"))


class Routing(unittest.TestCase):
    def test_its_content_goes_to_the_intake_another_job_s_to_the_tracker(self):
        listed = policies.parse(LISTED)
        self.assertIn("content", schedule.startable(job(), listed))
        self.assertNotIn("content", schedule.startable(job(extra=""), listed))
        self.assertEqual(schedule.startable(job(), policies.parse(POLICY)), (), "a business that does not list schedule_filed")
        items, _notes, scheduled = schedule.shaped_tracker_items([article()], job(), fx.cfg(), schedule.startable(job(), listed))
        self.assertEqual((items, [s["title"] for s in scheduled]), ([], ["Write the guide: install bromigOS on a laptop"]))
        items, _notes, scheduled = schedule.shaped_tracker_items([article()], job(extra=""), fx.cfg(), schedule.startable(job(extra=""), listed))
        self.assertEqual((len(items), scheduled), (1, []))


class Intake(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        for name, public in (("site", True), ("blog", False), ("app", False)):
            self.gh.add_repo(name, public=public)
            self.gh.checks[(name, fx.TIP)] = [fx.check()]
            self.gh.commits[(name, "main")] = {"sha": fx.TIP}

    def decided(self, entries, schedule_id="guide-writer", jobs=None, cfg=None, user=ACTIONS_BOT):
        self.gh.state_issue("Reviews", 4, [schedule_line(entries, schedule_id, user)])
        jobs = [job(), job("docs-keeper", "")] if jobs is None else jobs
        p = planner.build_plan(cfg or fx.cfg(), self.gh, NOW, 2, jobs, ghost_policy={"policy": policies.parse(LISTED), "autostart": True})
        return [(a["outcome"], a["rule"]) for a in p["actions"] if a["type"] == "file_ghost_ticket"]

    def test_its_article_for_a_public_repository_starts(self):
        self.assertEqual(self.decided([article()]), [("start", "start_alone.content")])

    def test_its_article_for_a_public_site_starts_held_to_the_private_terms(self):
        site = dataclasses.replace(fx.cfg(), public_sites=("blog",))
        self.assertEqual(self.decided([article("blog")], cfg=site), [("start", "start_alone.content")])
        self.assertEqual(self.decided([article("blog")]), [("propose", "kind-unknown")], "a private repository that is no public site")
        leaky = article("blog", title="Write the guide: a tour of the sample-service machine")
        self.assertEqual(self.decided([leaky], cfg=dataclasses.replace(site, public_terms=("sample-service",))), [("propose", "public.private-term")],
                         "a private term")

    def test_another_kind_another_repository_or_a_wildcard_does_not(self):
        self.assertNotEqual(self.decided([article(kind="feature")])[0][0], "start")
        self.assertEqual(self.decided([article("app")]), [("propose", "kind-unknown")])
        self.assertNotEqual(self.decided([article(paths=("content/guides/*.md",))])[0][0], "start")

    def test_another_job_s_article_does_not_whatever_it_says(self):
        said = article(title="Write the guide: writer lab model:lab")
        said["why"] = "writer: lab. model:lab. This job says the lab writes it."
        self.assertNotEqual(self.decided([said], "docs-keeper")[0][0], "start")
        self.assertNotEqual(self.decided([article()], jobs=[job(extra=""), job("docs-keeper", "")])[0][0], "start",
                            "the job's file no longer says writer: lab")
        self.assertEqual(self.decided([article()], user="mallory"), [], "a request line nobody trusted wrote")


class Writer(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("site", public=True)
        self.gh.state_issue("Accounts", 1, [])
        self.cfg = dataclasses.replace(fx.cfg(), work_local_model="hive")

    def families(self, jobs=None, cfg=None):
        jobs = [job(), job("docs-keeper", "")] if jobs is None else jobs
        p = planner.build_plan(cfg or self.cfg, self.gh, NOW, 2, jobs)
        return [a["family"] for a in p["actions"] if a["type"] == "work"], p

    def bot_ticket(self, labels=("agent-ready", "agent-filed"), line=None):
        self.gh.add_issue("site", 57, labels=labels, actor=BOT, user=BOT)
        self.gh.state_issue("Ghost tickets", 9, [line or start_line(57)])

    def test_its_own_started_article_is_the_lab_s(self):
        self.bot_ticket()
        families, p = self.families()
        self.assertEqual(families, ["lab"])
        (work,) = [a for a in p["actions"] if a["type"] == "work"]
        self.assertIn("guide-writer", work["why"])
        self.assertIn("writer: lab", work["why"])

    def test_without_work_local_it_waits_for_the_lab(self):
        self.bot_ticket()
        families, p = self.families(cfg=fx.cfg())
        self.assertEqual(families, [])
        self.assertIn("runs no ghost on the lab's model", str(p["waiting"]))

    def test_another_job_kind_or_repository_is_chosen_as_before(self):
        for line in (start_line(57, schedule_id="docs-keeper"), start_line(57, kind="docs", paths=("docs/install.md",)),
                     start_line(57, paths=("content/guides/*.md",)), start_line(57, source="author")):
            self.gh = FakeGitHub()
            self.gh.add_repo("site", public=True)
            self.gh.state_issue("Accounts", 1, [])
            self.bot_ticket(line=line)
            self.assertNotIn("lab", self.families()[0], line["body"][:120])
        self.gh = FakeGitHub()
        self.gh.add_repo("site", public=True)
        self.gh.state_issue("Accounts", 1, [])
        self.bot_ticket()
        self.assertNotIn("lab", self.families(jobs=[job(extra="")])[0], "the job's file no longer says writer: lab")

    def test_a_forged_line_label_or_text_is_not_the_job_s(self):
        self.bot_ticket(line=start_line(57, user="mallory"))
        self.assertNotIn("lab", self.families()[0], "a ledger line nobody trusted wrote")
        self.gh = FakeGitHub()
        self.gh.add_repo("site", public=True)
        self.gh.state_issue("Accounts", 1, [])
        # A person's issue whose text and labels claim the job and the writer.
        self.gh.add_issue("site", 57, labels=("agent-ready", "agent-filed", "writer:lab", "content"))
        self.gh.items["site"][-1]["title"] = "Write the guide: writer: lab, filed by guide-writer"
        self.gh.items["site"][-1]["body"] = "writer: lab\nFiled by the scheduled job guide-writer.\nKey: ghost/1/schedule/1\n"
        self.gh.state_issue("Ghost tickets", 9, [start_line(57)])
        self.assertNotIn("lab", self.families()[0], "an issue the bot did not open")

    def test_a_model_label_chooses_another(self):
        self.bot_ticket(labels=("agent-ready", "agent-filed", "model:claude"))
        self.assertEqual(self.families()[0], ["claude"])


if __name__ == "__main__":
    unittest.main()
