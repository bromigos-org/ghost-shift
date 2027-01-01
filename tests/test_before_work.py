"""The work of the ticket this one continues (scripts/agentlib/beforework.py;
docs/how-it-works.md, "Work from the ticket before"): both ways a given-up
ticket is asked again, and what becomes of its kept commits. Real git, the
lab forge through test_forge_work's stand-in."""

import dataclasses
import io
import json
import os
import subprocess
import sys
import types
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

import fake_github as fx  # noqa: E402
import test_act_and_work as aw  # noqa: E402
import test_forge_work as fw  # noqa: E402
import test_plane as tp  # noqa: E402
import work  # noqa: E402
from agentlib import beforework, config, handoffnote, orgrule, ownstops, planner, splitparts, trackers, unstick  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

NOW, SHA_A, SHA_B = fx.NOW, "a" * 40, "b" * 40
LAB = ".".join(("10", "20", "30", "40"))   # a private address, never written whole here (tests/test_workflows.py)


def note(**where):
    return handoffnote.note("the goal", "the reviewer said no", "kept", 41, NOW - timedelta(days=5), None, "none", **where)


class WhichTicket(unittest.TestCase):
    ITEM = tp.uid(7)

    def line(self, issue):
        return {"repo": "app", "issue": issue, "item": self.ITEM}

    def test_the_same_item_under_a_new_number(self):
        self.assertEqual(beforework.ticket_before([self.line(11), self.line(12)], self.ITEM, "app", ""), ("app", 12))
        self.assertIsNone(beforework.ticket_before([dict(self.line(12), item=tp.uid(8))], self.ITEM, "app", ""))
        self.assertIsNone(beforework.ticket_before([self.line(12)], self.ITEM, "site", ""), "another repository's commits help nobody")

    def test_an_item_a_drop_filed_again_narrower(self):
        self.assertEqual(beforework.ticket_before([], self.ITEM, "app", "unstick/app/12"), ("app", 12))
        for key in ("unstick/app/12/follow", "unstick/app/12/follow2", "unstick/site/12", "narrower/app/12", ""):
            self.assertIsNone(beforework.ticket_before([], self.ITEM, "app", key), key)

    def test_the_nearest_ticket_with_commits_through_the_ones_before(self):
        follows = {13: ("app", 12), 12: ("app", 11), 11: ("app", 13)}
        self.assertEqual(beforework.chain(lambda _repo, issue: follows.get(issue), "app", 13), [("app", 12), ("app", 11)], "a circle ends")
        self.assertEqual(len(beforework.chain(lambda repo, issue: (repo, issue + 1), "app", 1)), beforework.MAX_CHAIN)
        entry = lambda issue, found: {"repo": "app", "issue": issue, "note": found}  # noqa: E731
        kept = note(forge="agent/issue-11", head=SHA_A, start=SHA_B)
        self.assertEqual(beforework.note([entry(11, kept), entry(12, note())], [("app", 12), ("app", 11)])[0], ("app", 11))
        self.assertEqual(beforework.note([entry(11, kept), entry(11, note())], [("app", 11)])[1], kept, "a last attempt that ended empty hides none")
        self.assertIsNone(beforework.note([entry(12, note())], [("app", 12)]))


class TheTick(tp.Base):
    def comment_of(self, action):
        return trackers.PLANE.comment("app", 600, tp.uid(7), tp.PROJECT, "ACME-7", 1, follows=tuple(action["follows"]) if action.get("follows") else None)

    def test_an_item_promoted_from_a_drop_names_the_dropped_ticket(self):
        self.assertNotIn("follows", self.filed(self.plan(doc=tp.document(tp.item(key="unstick/app/12"))))[0], "a key no drop in the ledger filed")
        drop = unstick.comment(("app", 12), "review_cap", "drop", False, "issue", 0, "d" * 32, fx.TICK_RUN,
                               {"why": "Too wide.", "done_when": "", "title": "Fix the parser"}, "unstick/app/12")
        filed = unstick.lines([fx.comment(drop, user=ACTIONS_BOT, at=fx.ago(hours=3))], ACTIONS_BOT)
        for project, named in (("OTHER", False), ("ACME", True)):
            tracked = [{"key": "unstick/app/12", "kind": "plane", "source": "lead:" + "d" * 32, "run": fx.TICK_RUN, "at": fx.NOW - timedelta(hours=3),
                        "item": {"key": "unstick/app/12", "project": project, "title": "Fix the parser", "text": "x", "labels": []}}]
            for name, value in (("unstick_ok", lambda _self: filed), ("tracker_lines", property(lambda _self, tracked=tracked: tracked, lambda _self, _value: None))):
                patcher = mock.patch.object(planner._Planner, name, value, create=True)
                patcher.start()
                self.addCleanup(patcher.stop)
            self.assertEqual("follows" in self.filed(self.plan(doc=tp.document(tp.item(key="unstick/app/12"))))[0], named, project)
        # A person's ready item is in the broker's `items` alone, one a bot marked ready in its `backlog` too.
        (action,) = self.filed(self.plan(doc=tp.document(tp.item(key="unstick/app/12"))))
        doc = tp.document(tp.item())
        doc["projects"][0]["backlog"] = [{"id": tp.uid(7), "sequence_id": 7, "name": "Fix the parser", "key": "unstick/app/12"}]
        self.assertEqual(self.filed(self.plan(doc=doc))[0]["follows"], action["follows"])
        self.assertEqual(action["follows"], ["app", 12])
        (line,) = trackers.PLANE.lines([fx.comment(self.comment_of(action), user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(line["follows"], ("app", 12))

    def test_a_part_names_the_ticket_it_was_cut_from(self):
        """Its finished work was thrown away with the stop, and each part wrote its own again."""
        parent = tp.uid(3)
        key = splitparts.size_key(parent, 1)
        copy = lambda repo, number: fx.comment(trackers.PLANE.comment(repo, number, parent, tp.PROJECT, "ACME-3", fx.TICK_RUN), user=ACTIONS_BOT, at=fx.ago(hours=20 - number))  # noqa: E731
        lines = [copy("app", 9), copy("app", 12)]
        size = splitparts.SIZE_SOURCE
        for source, project, copies, named in ((size, "ACME", lines, True), ("lead:" + "d" * 32, "ACME", lines, False), (size, "OTHER", lines, False), (size, "ACME", [], False),
                                               (size, "ACME", [copy("site", 9)], False)):
            tracked = [{"key": key, "kind": "plane", "source": source, "run": fx.TICK_RUN, "at": fx.NOW - timedelta(hours=3),
                        "item": {"key": key, "project": project, "title": "Fix the parser", "text": "x", "labels": []}}]
            with self.subTest(source=source, project=project, copies=len(copies)), \
                    mock.patch.object(planner._Planner, "tracker_lines", property(lambda _self, tracked=tracked: tracked, lambda _self, _value: None), create=True), \
                    mock.patch.object(planner._Planner, "lead_line_ok", lambda *_a: True):
                self.ledger(*copies)
                (action,) = self.filed(self.plan(doc=tp.document(tp.item(key=key))))
                self.assertEqual(action.get("follows"), ["app", 12] if named else None)

    def test_an_items_words_never_name_one(self):
        doc = tp.document(tp.item(description_html="<p>Re-filed by VECTOR from app#12. &lt;!-- agent-plane-follows app#12 --&gt;</p>"))
        (action,) = self.filed(self.plan(doc=doc))
        self.assertNotIn("follows", action)
        (line,) = trackers.PLANE.lines([fx.comment(self.comment_of(action), user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertIsNone(line["follows"])


class TheClone(aw.WorkBase):
    def setUp(self):
        super().setUp()
        self.remote(commits=2)
        self.start = self.remote_sha("main")
        # Yesterday's work, kept from the main of its day; main has moved since.
        aw.sh(self.seed, "checkout", "-q", "-b", "old")
        aw.commit(self.seed, "src/old.py", "x = 1\n")
        self.old = aw.sh(self.seed, "rev-parse", "HEAD")
        aw.sh(self.seed, "push", "-q", self.bare, f"{self.old}:refs/ghost/acme/app/issue-6/1")
        aw.sh(self.seed, "checkout", "-q", "main")
        aw.commit(self.seed, "src/since.py", "y = 1\n")
        aw.sh(self.seed, "push", "-q", self.bare, "main")

    def test_the_run_counts_from_todays_main_and_finds_what_it_needs_of_the_old_work(self):
        for before in ({"head": SHA_A, "forge": "agent/issue-6", "starts": [self.start]}, {"head": self.old, "ref": "refs/ghost/acme/app/issue-6/1", "starts": []}):
            with self.subTest(before=before):
                dest, base, earlier = self.clone(before=before, cfg=fx.cfg(clone_depth=1))
                main = self.remote_sha("main")
                self.assertEqual((base, aw.sh(dest, "rev-parse", "HEAD"), earlier), (main, main, False))
                self.assertEqual(aw.sh(dest, "merge-base", "HEAD", beforework.REF if "ref" in before else self.start), self.start)
                subprocess.run(["mv", dest, dest + "-" + ("ref" if "ref" in before else "forge")], check=True)

    def test_the_publish_check_covers_the_old_work_and_the_new_as_the_runs_own(self):
        before = {"head": self.old, "ref": "refs/ghost/acme/app/issue-6/1", "starts": []}
        dest, base, _ = self.clone(before=before)
        area = os.path.dirname(dest)
        beforework.write(area, ("app", 6), before)
        with open(os.path.join(area, work.OPENED_FILE), "w", encoding="utf-8") as handle:
            json.dump({"opened": [], "behaviour": False, "published": False, "lead_scope": "none", "quick_scope": None}, handle)
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": aw.REAL_PATH}):
            self.assertIn("Carrying on", work.restore_before(fx.cfg(), dest, dict(aw.NEW, round=1), area))
            aw.agent(dest, "src/rest.py", "z = 1\n")
            path = os.path.join(self.tmp.name, "next.bundle")
            aw.sh(dest, "bundle", "create", path, f"{base}..agent/issue-7")
            check = work.check_bundle(fx.cfg(), aw.NEW, self.url, "", path, base, "main", os.path.join(self.tmp.name, "pub"), "123")
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual((check["commits"], sorted(check["paths"]), check["lines"]), (2, ["src/old.py", "src/rest.py"], 2), "and nothing main did since")
        self.assertIn("x = 1", check["diff"], "the reviewer reads the old change too")

    def sent_back(self, path="src/app.py", text="print(20)\n"):
        """The ticket's approved change as the lab merge queue shipped it: one commit with the bot as its author and the queue
        as its committer, on GitHub's agent/issue-7 and under its closed pull request #12."""
        aw.sh(self.seed, "checkout", "-q", "-b", "shipped", self.start)
        with open(os.path.join(self.seed, path), "w", encoding="utf-8") as handle:
            handle.write(text)
        aw.sh(self.seed, "add", "-A")
        subprocess.run(["git", "commit", "-qm", "The change"], cwd=self.seed, check=True, env={
            "PATH": aw.REAL_PATH, "HOME": self.tmp.name, "GIT_AUTHOR_NAME": fx.BOT, "GIT_AUTHOR_EMAIL": f"123+{fx.BOT}@users.noreply.github.com",
            "GIT_COMMITTER_NAME": "merge queue", "GIT_COMMITTER_EMAIL": "merge-queue@example.invalid"})
        sha = aw.sh(self.seed, "rev-parse", "HEAD")
        aw.sh(self.seed, "push", "-q", self.bare, f"{sha}:refs/pull/12/head", f"{sha}:refs/heads/agent/issue-7")
        aw.sh(self.seed, "checkout", "-q", "main")
        return sha, {"head": sha, "ref": "refs/pull/12/head", "starts": [], "back": 12}

    def handed_over(self, before, then=lambda dest: aw.agent(dest, "src/rest.py", "z = 1\n")):
        """(what the log says, the publish check's answer): the prepare job, the agent's and the check after it, GitHub's branch gone."""
        dest, base, _ = self.clone(**({"before": before} if before else {}))
        area = os.path.dirname(dest)
        if before:
            beforework.write(area, ("app", 7), before)
        with open(os.path.join(area, work.OPENED_FILE), "w", encoding="utf-8") as handle:
            json.dump({"opened": [], "behaviour": False, "published": False, "lead_scope": "none", "quick_scope": None}, handle)
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": aw.REAL_PATH}):
            said = work.restore_before(fx.cfg(), dest, dict(aw.NEW, round=1), area)
            then(dest)
            if before:
                aw.sh(self.bare, "update-ref", "-d", "refs/heads/agent/issue-7")        # act.py, before the run began
            path = os.path.join(self.tmp.name, "next.bundle")
            aw.sh(dest, "bundle", "create", path, f"{base}..agent/issue-7")
            return said, base, dest, work.check_bundle(fx.cfg(), aw.NEW, self.url, "", path, base, "main", os.path.join(self.tmp.name, "pub"), "123")

    def test_a_change_that_came_back_starts_on_todays_main_as_the_bots_own_commit(self):
        """2026-12-24: 32 attempts on 12 tickets after a send-back, none handed over. They began on the merge queue's commit."""
        _sha, before = self.sent_back()
        said, base, dest, check = self.handed_over(before)
        self.assertIn("Carrying on from this ticket's approved change, which came back from pull request #12", said)
        self.assertEqual(base, self.remote_sha("main"), "though its old branch was still there when it was cloned")
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual((check["commits"], sorted(check["paths"])), (2, ["src/app.py", "src/rest.py"]))

    def test_begun_on_the_merge_queues_commit_nothing_can_be_handed_over(self):
        self.sent_back()
        _said, _base, _dest, check = self.handed_over(None)
        self.assertFalse(check["ok"])
        self.assertIn("not authored and committed as the agent's bot identity", check["reason"])
        self.assertEqual(ownstops.cause({"stop": "checks", "ended": f"{ownstops.REFUSED}{check['reason']})"}), "queue", "known for the engine's own fault")

    def test_one_that_conflicts_is_there_to_merge_and_only_the_conflict_is_left_to_solve(self):
        _sha, before = self.sent_back()
        with open(os.path.join(self.seed, "src/app.py"), "w", encoding="utf-8") as handle:
            handle.write("print(30)\n")
        aw.sh(self.seed, "add", "-A")
        aw.sh(self.seed, "commit", "-qm", "main's own")
        aw.sh(self.seed, "push", "-q", self.bare, "main")

        def solve(dest):
            """What the prompt asks for (beforework.BACK)."""
            self.assertNotEqual(subprocess.run(["git", "merge", "--squash", beforework.REF], cwd=dest, capture_output=True).returncode, 0)
            with open(os.path.join(dest, "src/app.py"), "w", encoding="utf-8") as handle:
                handle.write("print(20)\n")
            aw.agent(dest, "src/app.py", "print(30)\n")
        said, _base, _dest, check = self.handed_over(before, solve)
        self.assertIn("it conflicts with today's default branch", said)
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual((check["commits"], check["paths"]), (1, ["src/app.py"]))

    def test_a_ref_that_is_gone_is_no_reason_not_to_start(self):
        dest, base, _ = self.clone(before={"head": self.old, "ref": "refs/ghost/acme/app/issue-5/1", "starts": []})
        self.assertEqual((base, aw.sh(dest, "for-each-ref", beforework.REF)), (self.remote_sha("main"), ""))

    def test_only_a_ledger_line_that_counts_names_a_ticket(self):
        """Each step is held to `trusted_line`: a later line for the same
        issue, or one no tick wrote, changes nothing."""
        cfg = tp.cfg()
        line = lambda issue, follows, run: fx.comment(trackers.PLANE.comment("app", issue, tp.uid(7), tp.PROJECT, "ACME-7", run, follows=("app", follows)), user=ACTIONS_BOT,  # noqa: E731
                                                      at=fx.ago(hours=2 if run == fx.TICK_RUN else 1))
        self.control.state_issue("Plane", 90, [line(7, 6, fx.TICK_RUN), line(7, 3, 999999), line(6, 2, 999999)])
        self.control.add_repo(cfg.control_repo)
        with mock.patch.object(trackers, "MONTHS", 1):
            checked = lambda _gh, _org, _repo, run, *_a, **_k: run == fx.TICK_RUN  # noqa: E731
            with mock.patch("agentlib.starts.checked_run", checked), mock.patch.object(self.control, "workflow_run", lambda *_a: {}, create=True):
                self.assertEqual(trackers.trusted_follows(self.control, cfg, "app", 7, NOW), [("app", 6)])

    def test_the_prompt_says_which_ticket_and_what_to_do_with_its_work(self):
        inputs = dict(aw.NEW)
        found = note(forge="agent/issue-6", head=SHA_A, start=SHA_B)
        work._READ_BEFORE[work.handoff_key(inputs)] = (("app", 6), found, beforework.carry(found), "main")
        self.addCleanup(work._READ_BEFORE.clear)
        with mock.patch.object(work, "stored_handoff", lambda *_a: None):
            text = work.handoff_context(fx.cfg(), inputs, "t")
            self.assertIn("This ticket continues app#6", text)
            self.assertIn("git diff origin/main...refs/workspace/before", text)
            self.assertIn("`git checkout refs/workspace/before -- <file>`", text)
            self.assertIn("BEGIN HANDOFF FROM THE TICKET BEFORE", text)
            self.assertNotIn("never start over", text)
            self.assertEqual(work.handoff_context(fx.cfg(), inputs, "t"), "", "said once")

    def test_the_start_reads_the_note_of_the_ticket_its_ledger_line_names(self):
        found = note(forge="agent/issue-6", head=SHA_A, start=SHA_B)
        self.control.state_issue("Reviews", 2, [fx.comment(handoffnote.comment("app", 6, "d" * 32, found), user=ACTIONS_BOT, at=fx.ago(hours=120))])
        inputs = dict(aw.NEW)
        with mock.patch.dict(os.environ, {"CONTROL_TOKEN": "t"}), mock.patch.object(work, "GitHub", lambda token, api=None: self.control):
            with mock.patch.object(work.trackers, "trusted_follows", lambda *_a: [("app", 6)]):
                ticket, _note, where = work.ticket_before(fx.cfg(), inputs, None)
                self.assertEqual((ticket, where), (("app", 6), {"head": SHA_A, "forge": "agent/issue-6", "starts": [SHA_B]}))
                self.assertIsNone(work.ticket_before(fx.cfg(), inputs, found), "its own work comes first")
                self.assertIsNone(work.ticket_before(fx.cfg(), dict(inputs, mode="fix"), None))
            with mock.patch.object(work.trackers, "trusted_follows", lambda *_a: []):
                self.assertIsNone(work.ticket_before(fx.cfg(), inputs, None))


class CameBack(unittest.TestCase):
    """work.py `came_back`: whether this ticket's approved change came back from the lab merge queue's pull request."""
    APP = "q[bot]"
    SHIPPED = {"base": SHA_B, "forge": 5, "head": "c" * 40, "issue": 7, "sha": SHA_A}
    WHY = "<!-- forge-shipped-back person=no -->\nNot merged as it is: failing checks: Unit tests; what failed: test_x (test_y). It goes back."

    def setUp(self):
        self.gh = fx.FakeGitHub()
        pull = fx.pull(12, 7, user=self.APP, sha=SHA_A)
        pull.update(state="closed", merged_at=None, closed_at=fx.ago(hours=2), labels=[{"name": "forge-shipped"}], body='<!-- forge-ship {"forge":5} -->')
        self.pull = pull
        self.gh.branch_pulls[("app", "agent/issue-7")] = [pull]
        self.said([(self.APP, f"<!-- forge-ship-proof {json.dumps(self.SHIPPED)} -->"), (fx.BOT, self.WHY)])
        self.cfg = config.parse(fx.BUSINESS + f'merge_queue:\n  app: "{self.APP}"\n')
        # `forge_review` off in projects.yml: a change that went out while it was on may come back after (agents, 2026-12-24).
        patch = mock.patch.object(work, "forge_review_on", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    def said(self, words):
        self.gh.comment_map[("app", 12)] = [dict(fx.comment(body, user=who, id=50 + n), node_id=f"IC_{n}") for n, (who, body) in enumerate(words)]

    def back(self, own=None, **over):
        return work.came_back(self.cfg, self.gh, dict(aw.NEW, **over), own)

    def test_the_shipped_commit_under_its_closed_pull_request(self):
        ticket, said, where = self.back()
        self.assertEqual((ticket, where), (("app", 7), {"head": SHA_A, "ref": "refs/pull/12/head", "starts": [], "back": 12}))
        self.assertIn("test_x (test_y)", said["back"])

    def test_what_a_later_attempt_did_on_it_is_taken_instead(self):
        later = {**note(forge="agent/issue-7", head=SHA_A, start=SHA_B), "at": fx.ago(hours=1)}
        self.assertEqual(self.back(later)[2], {"head": SHA_A, "forge": "agent/issue-7", "starts": [SHA_B], "back": 12})
        self.assertEqual(self.back({**later, "at": fx.ago(hours=3)})[2]["ref"], "refs/pull/12/head", "from before it was sent back")
        self.assertEqual(self.back({**note(), "at": fx.ago(hours=1)})[2]["ref"], "refs/pull/12/head", "one with no commits hides nothing")

    def test_nothing_else_counts_for_one(self):
        self.assertIsNone(self.back(mode="fix"))
        proof = self.gh.comment_map[("app", 12)][0]["body"]
        for what, words in (("closed by hand", [(self.APP, proof)]), ("somebody else's word", [(self.APP, proof), ("mallory", self.WHY)]),
                            ("no proof", [(fx.BOT, self.WHY)]), ("somebody else's proof", [("mallory", proof), (fx.BOT, self.WHY)])):
            with self.subTest(what):
                self.said(words)
                self.assertIsNone(self.back())
        self.setUp()
        self.gh.edited_nodes = {"IC_1"}
        self.assertIsNone(self.back(), "an edited word")
        self.setUp()
        self.pull["merged_at"] = fx.ago(hours=1)
        self.assertIsNone(self.back(), "it landed")
        self.setUp()
        self.gh.fail["pulls_for_branch"] = GitHubError(502, "GET", "pulls", "Bad Gateway")
        self.assertIsNone(self.back(), "a help is never a reason not to start")

    def test_the_prompt_says_finish_it_and_why_it_came_back(self):
        inputs = dict(aw.NEW)
        work._READ_BEFORE[work.handoff_key(inputs)] = (*self.back(), "main")
        self.addCleanup(work._READ_BEFORE.clear)
        with mock.patch.object(work, "stored_handoff", lambda *_a: None):
            text = work.handoff_context(self.cfg, inputs, "t")
        for words in ("pull request #12", "don't write it again", "git log origin/main..HEAD", f"git merge --squash {beforework.REF}", "BEGIN WHY IT CAME BACK", "test_x (test_y)"):
            self.assertIn(words, text)
        self.assertNotIn("forge-shipped-back", text)


class TheWritersCheckout(unittest.TestCase):
    """The agent's job: the old branch from the forge, merged into today's main."""
    setUpLane, clone = fw.Lane.setUp, fw.Lane.clone
    INPUTS = dict(aw.NEW, round=1)

    def setUp(self):
        self.setUpLane()
        self.area = os.path.join(self.tmp, "area")
        os.makedirs(self.area)
        self.opened()

    def opened(self, *paths, published=False, lead_scope="none", quick_scope=None):
        with open(os.path.join(self.area, work.OPENED_FILE), "w", encoding="utf-8") as handle:
            json.dump({"opened": list(paths), "behaviour": False, "published": published, "lead_scope": lead_scope, "quick_scope": quick_scope}, handle)

    def old(self, path, text, branch="agent/issue-6"):
        """The old ticket's branch on the forge, from the main of its day."""
        other = self.clone("old")
        fw.write(other, path, text)
        fw.sh(other, "add", "-A")
        fw.sh(other, "commit", "-qm", "the old change")
        fw.sh(other, "push", "-q", self.bare, f"HEAD:refs/heads/{branch}")
        return fw.sh(other, "rev-parse", "HEAD")

    def main_moves(self, path, text):
        fw.write(self.seed, path, text)
        fw.sh(self.seed, "add", "-A")
        fw.sh(self.seed, "commit", "-qm", "main moved")

    def start(self, head, branch="agent/issue-6", has=()):
        """(what the log says, the checkout, its commit before)."""
        beforework.write(self.area, ("app", 6), {"head": head, "forge": branch, "starts": [self.main]})
        dest = self.clone("new")
        for path in has:
            fw.write(dest, path, "this ticket's own\n")
        at = fw.sh(dest, "rev-parse", "HEAD")
        return work.restore_before(fx.cfg(), dest, self.INPUTS, self.area), dest, at

    def test_the_old_work_is_put_on_todays_main_as_one_commit(self):
        head = self.old("src/old.py", "x = 1\n")
        self.main_moves("src/since.py", "y = 1\n")
        said, dest, at = self.start(head)
        self.assertIn("Carrying on from the work of app#6", said)
        self.assertTrue(all(os.path.isfile(os.path.join(dest, p)) for p in ("src/old.py", "src/since.py")))
        self.assertEqual(fw.sh(dest, "log", "--format=%P %s", "origin/main..HEAD"), f"{at} Work kept from app#6, which this ticket continues")

    def test_what_was_done_since_a_change_came_back_comes_along_as_one_commit_of_the_bots(self):
        """The lab forge's branch of the tickets refused again and again: the merge queue's commit is among theirs."""
        head = self.old("src/old.py", "x = 1\n", branch="agent/issue-7")
        self.main_moves("src/since.py", "y = 1\n")
        beforework.write(self.area, ("app", 7), {"head": head, "forge": "agent/issue-7", "starts": [self.main], "back": 12})
        dest = self.clone("new")
        at = fw.sh(dest, "rev-parse", "HEAD")
        said = work.restore_before(fx.cfg(), dest, self.INPUTS, self.area)
        self.assertIn("Carrying on from this ticket's approved change, which came back from pull request #12", said)
        self.assertEqual(fw.sh(dest, "log", "--format=%P %s", "origin/main..HEAD"), f"{at} The approved change of #12, carried on")

    def test_a_pull_requests_commits_are_only_for_a_change_that_came_back(self):
        beforework.write(self.area, ("app", 6), {"head": SHA_A, "ref": "refs/pull/12/head", "starts": []})
        self.assertIsNone(beforework.read(self.area))

    def test_work_the_default_branch_has_done_since_is_not_done_again(self):
        head = self.old("src/old.py", "x = 1\n")
        self.main_moves("src/old.py", "x = 1\n")
        said, dest, at = self.start(head)
        self.assertIn("Nothing to bring in: today's default branch has all of", said)
        self.assertEqual((fw.sh(dest, "rev-parse", "HEAD"), fw.sh(dest, "status", "--porcelain")), (at, ""))

    def fresh(self, said, dest, at, words, readable=True):
        self.assertIn(words, said)
        self.assertIn("Starting fresh", said)
        self.assertEqual((fw.sh(dest, "rev-parse", "HEAD"), fw.sh(dest, "status", "--porcelain")), (at, ""))
        self.assertEqual(bool(fw.sh(dest, "for-each-ref", beforework.REF)), readable)

    def test_a_conflict_starts_fresh_with_the_old_change_there_to_read(self):
        head = self.old("src/app.py", "print(2)\n")
        self.main_moves("src/app.py", "print(3)\n")
        said, dest, at = self.start(head)
        self.fresh(said, dest, at, "it conflicts with today's default branch")
        self.assertIn("+print(2)", fw.sh(dest, "diff", f"origin/main...{beforework.REF}"))

    def test_a_branch_that_is_gone_starts_fresh_and_the_log_says_so(self):
        self.fresh(*self.start(SHA_A), "Gone, or not to be read", readable=False)

    def test_a_branch_replaced_since_is_not_taken(self):
        self.old("src/other.py", "z = 1\n")
        self.fresh(*self.start(SHA_A), "Gone or replaced since", readable=False)

    def test_commits_pushed_there_after_the_note_are_not_taken(self):
        head = self.old("src/old.py", "x = 1\n")
        fw.write(os.path.join(self.tmp, "old"), "src/more.py", "z = 1\n")
        for args in (("add", "-A"), ("commit", "-qm", "later"), ("push", "-q", self.bare, "HEAD:refs/heads/agent/issue-6")):
            fw.sh(os.path.join(self.tmp, "old"), *args)
        self.fresh(*self.start(head), "Gone or replaced since", readable=False)

    def test_old_work_on_a_file_this_ticket_does_not_open_never_stops_it(self):
        fw.write(self.seed, "tests/test_app.py", "assert True\n")
        fw.sh(self.seed, "add", "-A")
        fw.sh(self.seed, "commit", "-qm", "a test")
        self.main = fw.sh(self.seed, "rev-parse", "HEAD")
        head = self.old("tests/test_app.py", "assert 1\n")
        said, dest, at = self.start(head)
        self.fresh(said, dest, at, "tests/test_app.py, which this ticket may not change")
        self.assertEqual(work.not_open(fx.cfg(), self.INPUTS, self.area, dest), [], "the writer starts")
        self.opened("tests/test_app.py")
        subprocess.run(["mv", dest, dest + "-1"], check=True)
        self.assertIn("Carrying on", self.start(head)[0])

    def test_the_writer_never_starts_under_instructions_the_old_ticket_brought(self):
        for n, path in enumerate(("AGENTS.md", ".github/workflows/ci.yml", ".forgejo/workflows/ci.yml", ".gitea/workflows/ci.yml", ".github/workflows", "pytest.ini", "skills/a/SKILL.md", ".gitattributes")):
            with self.subTest(path=path):
                head = self.old(path, "x\n", branch=f"agent/issue-{60 + n}")
                said, dest, at = self.start(head, branch=f"agent/issue-{60 + n}")
                self.fresh(said, dest, at, f"it changes {path}, which this ticket may not change")
                self.assertFalse(os.path.exists(os.path.join(dest, path)))
                for name in ("old", "new"):
                    subprocess.run(["mv", os.path.join(self.tmp, name), os.path.join(self.tmp, f"{name}-{n}")], check=True)

    def test_the_old_work_is_held_to_what_the_publish_check_holds_this_ticket_to(self):
        """What publish would refuse is left out at the start, or a help would be why the ticket fails."""
        rule = types.SimpleNamespace(protected_paths=("db/**",))
        dest = self.clone("new")
        base = fw.sh(dest, "rev-parse", "HEAD")
        fw.sh(dest, "commit", "-q", "--allow-empty", "-m", "start")

        def closed(files, repo="app", opened=(), behaviour=False, link="", **cfg):
            fw.sh(dest, "reset", "-q", "--hard", base)
            for path, text in files.items():
                fw.write(dest, path, text)
            if link:
                os.symlink("src", os.path.join(dest, link))
            fw.sh(dest, "add", "-A", "-f")
            fw.sh(dest, "commit", "-qm", "brought")
            with open(os.path.join(self.area, work.OPENED_FILE), "w", encoding="utf-8") as handle:
                json.dump({"opened": list(opened), "behaviour": behaviour}, handle)
            return work.brought_closed(dataclasses.replace(fx.cfg(), **cfg), dict(self.INPUTS, repo=repo), self.area, dest, base)
        self.assertEqual(closed({"src/new.py": "x = 1\n", "tests/test_new.py": "assert 1\n", "package.json": '{"name": "a"}\n'}), [])
        self.assertEqual(closed({"package.json": '{"scripts": {"test": "true"}}\n'}), ["package.json"])
        self.assertEqual(closed({"db/one.sql": "x\n"}, org_pr_rule=rule), ["db/one.sql"])
        self.assertEqual(closed({}, link="there"), ["there"])
        self.assertEqual(closed({"src/big.bin": "\0" * (work.MAX_BINARY_BYTES + 1), "src/small.bin": "\0"}), ["src/big.bin"])
        self.assertEqual(closed({"scripts/agentlib/controlpaths.py": "x = 1\n"}, repo=fx.CONTROL), ["scripts/agentlib/controlpaths.py"], "closed in the control repository")
        self.assertEqual(closed({"scripts/agentlib/controlpaths.py": "x = 1\n"}), [], "and an ordinary file elsewhere")
        # Closed files open as they do for the publish check since 2026-12-22: by their own name, never by a pattern, with a second reviewer.
        control = {"repo": fx.CONTROL, "review_second": "gateway"}
        self.assertEqual(closed({"scripts/agentlib/controlpaths.py": "x = 1\n"}, opened=("scripts/agentlib/controlpaths.py",), **control), [])
        self.assertEqual(closed({"scripts/agentlib/controlpaths.py": "x = 1\n"}, opened=("scripts/**",), **control), ["scripts/agentlib/controlpaths.py"])
        self.assertEqual(closed({"scripts/agentlib/controlpaths.py": "x = 1\n"}, repo=fx.CONTROL, opened=("scripts/agentlib/controlpaths.py",), review_second=""),
                         ["scripts/agentlib/controlpaths.py"])
        self.assertEqual(closed({".github/dependabot.yml": "x\n"}, opened=(".github/dependabot.yml",), **control), [".github/dependabot.yml"], "nothing opens it")
        self.assertEqual(closed({"pytest.ini": "x\n"}, opened=("pytest.ini",)), [])
        closed({"scripts/agentlib/controlpaths.py": "x = 1\n"})
        start = fw.sh(dest, "rev-parse", "HEAD")
        os.chmod(os.path.join(dest, "scripts/agentlib/controlpaths.py"), 0o755)
        fw.sh(dest, "commit", "-qam", "made executable")
        with open(os.path.join(self.area, work.OPENED_FILE), "w", encoding="utf-8") as handle:
            json.dump({"opened": ["scripts/agentlib/controlpaths.py"], "behaviour": False}, handle)
        self.assertEqual(work.brought_closed(dataclasses.replace(fx.cfg(), review_second="gateway"), dict(self.INPUTS, repo=fx.CONTROL), self.area, dest, start),
                         ["scripts/agentlib/controlpaths.py"], "a closed file's mode is never a run's to change")
        self.assertEqual(closed({"pytest.ini": "x\n"}, opened=("pytest.ini",)), [])
        os.unlink(os.path.join(self.area, work.OPENED_FILE))
        self.assertEqual(work.brought_closed(fx.cfg(), self.INPUTS, self.area, dest, base), ["pytest.ini"], "all of it when what is open is not known")

    def test_old_work_that_holds_a_credential_or_a_private_term_is_not_taken(self):
        """The writer could take it out again, and this commit would still hold it."""
        for n, (text, public, words) in enumerate((("password = 'ghp_" + "a1B2" * 9 + "'\n", False, "it adds something shaped like a credential"),
                                                   ("\0 ghp_" + "a1B2" * 9 + "\n", False, "it adds something shaped like a credential"),
                                                   (f"the lab's {LAB}\n", True, "it adds what nothing published in a public repository may hold"),
                                                   (f"the lab's {LAB}\n", False, "Carrying on"))):
            with self.subTest(words=words):
                self.opened(published=public)
                branch = f"agent/issue-{70 + n}"
                said, dest, at = self.start(self.old("src/old.py", text, branch=branch), branch=branch)
                self.assertIn(words, said)
                self.assertEqual(fw.sh(dest, "rev-parse", "HEAD") == at, words != "Carrying on")
                for name in ("old", "new"):
                    subprocess.run(["mv", os.path.join(self.tmp, name), os.path.join(self.tmp, f"{name}-{n}")], check=True)

    def test_old_work_with_a_login_to_localhost_is_carried_on(self):
        """An ordinary change may add one (sanitizer.change_secrets), and this work ends as one."""
        said, dest, at = self.start(self.old("src/old.py", "DB = 'postgres://app:" "pw7@localhost:5432/app'\n", branch="agent/issue-70"), branch="agent/issue-70")
        self.assertIn("Carrying on", said)
        self.assertNotEqual(fw.sh(dest, "rev-parse", "HEAD"), at)

    def test_old_work_with_a_login_to_a_real_host_is_not_taken(self):
        said, dest, at = self.start(self.old("src/old.py", "DB = 'postgres://app:" "pw7@" "db.shop-seven.com:5432/app'\n", branch="agent/issue-70"), branch="agent/issue-70")
        self.assertIn("it adds something shaped like a credential", said)
        self.assertEqual(fw.sh(dest, "rev-parse", "HEAD"), at)

    def test_old_work_wider_than_this_ticket_may_touch_is_not_taken(self):
        narrow = json.dumps({"paths": ["docs/**"], "max_changed_lines": 100, "request": "d" * 32})
        wide = json.dumps({"paths": ["src/**"], "max_changed_lines": 100, "request": "d" * 32})
        for n, (scopes, words) in enumerate((({"lead_scope": narrow}, "it is more than this ticket may touch"), ({"quick_scope": ["docs"]}, "it is more than this ticket may touch"),
                                             ({"lead_scope": ""}, "it is more than this ticket may touch"), ({"lead_scope": wide, "quick_scope": ["src"]}, "Carrying on"))):
            with self.subTest(scopes=scopes):
                self.opened(**scopes)
                branch = f"agent/issue-{80 + n}"
                self.assertIn(words, self.start(self.old("src/old.py", "x = 1\n", branch=branch), branch=branch)[0])
                for name in ("old", "new"):
                    subprocess.run(["mv", os.path.join(self.tmp, name), os.path.join(self.tmp, f"{name}-{n}")], check=True)

    def test_a_change_that_was_too_large_is_there_to_read_not_to_start_from(self):
        """Asked again narrower after "too large", it would end the same way."""
        head = self.old("src/old.py", "x = 1\n" * 1001)
        said, dest, at = self.start(head)
        self.fresh(said, dest, at, "it is larger than one change may be")

    def test_a_merge_that_was_stopped_leaves_a_clean_start(self):
        self.main_moves(".gitignore", "*.log\n")
        self.main = fw.sh(self.seed, "rev-parse", "HEAD")
        old = self.clone("old")
        for path in ("src/half.py", "src/half.log"):
            fw.write(old, path, "x\n")
        for args in (("add", "-A", "-f"), ("commit", "-qm", "the old change"), ("push", "-q", self.bare, "HEAD:refs/heads/agent/issue-6")):
            fw.sh(old, *args)
        head, whole = fw.sh(old, "rev-parse", "HEAD"), work.git

        def stopped(args, *rest, **more):
            if "merge" in args:
                fw.write(more["cwd"], "mine.log", "from the kept workspace\n")
                for path in (".git/index.lock", "src/half.py", "src/half.log"):
                    open(os.path.join(more["cwd"], path), "w").close()
                return subprocess.CompletedProcess(args, work.GIT_TIMED_OUT, "", "")
            return whole(args, *rest, **more)
        with mock.patch.object(work, "git", stopped):
            said, dest, at = self.start(head)
        self.fresh(said, dest, at, "it could not be merged")
        self.assertEqual([os.path.exists(os.path.join(dest, p)) for p in ("src/half.py", "src/half.log", "mine.log")], [False, False, True])

    def test_a_file_of_this_tickets_own_is_never_written_over_or_taken_away(self):
        self.main_moves(".gitignore", "*.log\nsrc/made\n")
        self.main = fw.sh(self.seed, "rev-parse", "HEAD")
        for n, (path, has) in enumerate((("src/old.log", "src/old.log"), ("src/made/x.py", "src/made"))):
            branch = f"agent/issue-{90 + n}"
            other = self.clone("old")
            fw.write(other, path, "theirs\n")
            for args in (("add", "-A", "-f"), ("commit", "-qm", "the old change"), ("push", "-q", self.bare, f"HEAD:refs/heads/{branch}")):
                fw.sh(other, *args)
            said, dest, at = self.start(fw.sh(other, "rev-parse", "HEAD"), branch=branch, has=(has,))
            self.assertIn("a file it adds is here already", said)
            self.assertEqual(fw.sh(dest, "rev-parse", "HEAD"), at)
            with open(os.path.join(dest, has), encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "this ticket's own\n")
            for name in ("old", "new"):
                subprocess.run(["mv", os.path.join(self.tmp, name), os.path.join(self.tmp, f"{name}-{n}")], check=True)

    def test_a_clean_up_that_was_stopped_still_ends_clean(self):
        head, whole, resets = self.old("src/old.py", "x = 1\n"), work.git, []

        def stopped(args, *rest, **more):
            if args[0] == "reset":
                resets.append(1)
                if len(resets) == 1:
                    return subprocess.CompletedProcess(args, 124, "", "")
            return subprocess.CompletedProcess(args, 124, "", "") if "clean" in args else whole(args, *rest, **more)
        with mock.patch.object(work, "git", stopped), mock.patch.object(work, "brought_refused", return_value="it is larger than one change may be"):
            said, dest, at = self.start(head)
        self.fresh(said, dest, at, "it is larger than one change may be")
        self.assertFalse(os.path.exists(os.path.join(dest, "src/old.py")))

    def test_the_old_commits_words_do_not_start_the_writers_message(self):
        said, dest, _at = self.start(self.old("src/old.py", "x = 1\n"))
        self.assertIn("Carrying on", said)
        self.assertEqual([name for name in ("SQUASH_MSG", "MERGE_MSG") if os.path.exists(os.path.join(dest, ".git", name))], [])

    def test_a_name_that_is_no_utf8_starts_fresh(self):
        other = self.clone("old")
        with open(os.path.join(os.fsencode(other), b"src-\xff.log"), "w") as handle:
            handle.write("x\n")
        for args in (("add", "-A"), ("commit", "-qm", "the old change"), ("push", "-q", self.bare, "HEAD:refs/heads/agent/issue-6")):
            fw.sh(other, *args)
        said, dest, at = self.start(fw.sh(other, "rev-parse", "HEAD"))
        self.fresh(said, dest, at, "what it changes could not be read")

    def test_an_edit_of_this_tickets_own_not_yet_committed_stays(self):
        name = fw.sh(self.seed, "ls-files").splitlines()[0]
        head = self.old("src/old.py", "x = 1\n")
        said, dest, _at = self.start(head, has=(name,))
        self.assertIn("this ticket has work of its own, not committed", said)
        with open(os.path.join(dest, name), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "this ticket's own\n")

    def test_a_folder_main_renamed_does_not_move_what_the_old_work_adds(self):
        self.main_moves("src/pkg/a.py", "a = 1\nb = 2\nc = 3\n")
        head = self.old("src/pkg/new.py", "x = 1\n")
        fw.sh(self.seed, "mv", "src/pkg", "src/box")
        fw.sh(self.seed, "commit", "-qm", "renamed")
        self.main = fw.sh(self.seed, "rev-parse", "HEAD~1")
        said, dest, _at = self.start(head)
        self.assertIn("Carrying on", said)
        self.assertEqual(fw.sh(dest, "diff", "--name-only", "HEAD~1", "HEAD"), "src/pkg/new.py")

    def test_the_organisations_own_line_limit_counts_too(self):
        head = self.old("src/old.py", "x = 1\n" * 30)
        with mock.patch.object(orgrule, "too_large", lambda _rule, per_file: (30, "too large") if per_file == [("src/old.py", 30)] else (0, "")):
            said, dest, at = self.start(head)
        self.fresh(said, dest, at, "it is larger than one change may be")

    def test_a_staged_change_that_cannot_be_read_starts_fresh(self):
        head, whole = self.old("src/old.py", "x = 1\n"), work.git
        with mock.patch.object(work, "git", lambda args, *rest, **more: subprocess.CompletedProcess(args, 124, "", "") if args[:2] == ["diff", "--cached"] else whole(args, *rest, **more)):
            said, dest, at = self.start(head)
        self.fresh(said, dest, at, "it could not be committed")

    def test_a_line_that_begins_with_pluses_is_read_too(self):
        diff = f"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1,2 @@\n+++ the lab's {LAB}\n+y\ndiff --git a/z b/z\n--- /dev/null\n+++ b/z\n@@ -0,0 +1 @@\n+z"
        self.assertEqual(work.added_lines(diff), f"++ the lab's {LAB}\ny\nz")
        self.opened(published=True)
        said, dest, at = self.start(self.old("src/old.py", f"++ the lab's {LAB}\n"))
        self.assertIn("it adds what nothing published in a public repository may hold", said)

    def test_old_work_that_cannot_be_read_or_checked_starts_fresh(self):
        head, whole = self.old("src/old.py", "x = 1\n"), work.git
        with mock.patch.object(work, "git", lambda args, *rest, **more: subprocess.CompletedProcess(args, 124, "", "") if "--diff-filter=A" in args else whole(args, *rest, **more)):
            said, dest, at = self.start(head)
        self.fresh(said, dest, at, "what it changes could not be read")
        subprocess.run(["mv", os.path.join(self.tmp, "new"), os.path.join(self.tmp, "new-0")], check=True)
        with mock.patch.object(work, "brought_closed", side_effect=subprocess.CalledProcessError(124, "git")):
            said, dest, at = self.start(head)
        self.fresh(said, dest, at, "it could not be checked")

    def test_a_ticket_with_work_of_its_own_handed_on_keeps_to_that(self):
        head = self.old("src/old.py", "x = 1\n")
        beforework.write(self.area, ("app", 6), {"head": head, "forge": "agent/issue-6", "starts": [self.main]})
        dest = self.clone("new")
        fw.write(dest, "src/own.py", "y = 1\n")
        for args in (("add", "-A"), ("commit", "-qm", "its own"), ("update-ref", "refs/remotes/origin/handed-on", "HEAD")):
            fw.sh(dest, *args)
        own = fw.sh(dest, "rev-parse", "HEAD")
        self.assertIn("this ticket has work of its own", work.restore_before(fx.cfg(), dest, self.INPUTS, self.area))
        self.assertEqual(fw.sh(dest, "rev-parse", "HEAD"), own)

    def test_nothing_named_says_nothing(self):
        dest = self.clone("new")
        self.assertEqual(work.restore_before(fx.cfg(), dest, self.INPUTS, self.area), "")


if __name__ == "__main__":
    unittest.main()
