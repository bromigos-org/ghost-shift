"""A forge-shipped pull request is queued by the engine itself, by the very rule a bot's change is queued by, on the
Reviews ledger's verdict at the lab head the merge queue's proof names (agentlib/labgate.py, planner `handle_pull`,
Act `merge`, reviewguard `check`; docs/merge-queue.md, "The lab forge's lane")."""

import json
import subprocess
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, SHA, SHA2, TIP, FakeGitHub

import act
from agentlib import config, feed, labgate, markers, mergequeue, planner, stall
from agentlib.github import GitHubError

APP = "q[bot]"
LAB = "c" * 40                   # the reviewed lab head; SHA is the commit the merge queue opened on GitHub
OTHER_BASE = "d" * 40
# The records of three that went back to their ghosts on 2026-12-23 at 07:11 PT, approved and green (control#5302, #5359,
# #5375): (issue, the lab head, the commit on GitHub, the proof's base, the approving verdict's base). The default branch
# moved between where each lab head began and its review: 26, 6 and 7 commits.
REAL = (
    (4430, "104997a1714198517f77e671cb7cb174ff781fc5", "712b3817745bc225d4e9ea83e0aaec02358931a3",
     "668ef4ca32454a7cb2f5ee43c5710cee8e22169f", "518938b60f703d202b87df9ecc7ccbd00b1cb0b0"),
    (4696, "818b2793b23f4de0eaab4fe8c1e7c32d130f9a8c", "2dd7703558bfb655b0366fe62d01943110d242ed",
     "d973025cc59786c6845e902ab3a97c31ee0c7759", "2f3b18d61aa06fa6fabe36c1a6e202242a5a92ed"),
    (5095, "d2b3d1fa142b93b696923822ccf37806772e873e", "8d9e1c864f0db2fa699252314980dc54bcfbf408",
     "2f3b18d61aa06fa6fabe36c1a6e202242a5a92ed", "9c9744ee1e57e3c5818ce51a08b1b243dcb9fb01"),
)


def history(gh, proof_base, verdict_base, before="ahead", on_main="ahead"):
    """GitHub's comparisons: the verdict's base after the proof's (`before`), and on main (`on_main`)."""
    gh.compares = {("app", proof_base, verdict_base): before, ("app", verdict_base, "main"): on_main}


def cfg():
    return config.parse(fx.BUSINESS + f'merge_queue:\n  app: "{APP}"\n')


def proof(sha=SHA, head=LAB, base=TIP, issue=7, forge=16, user=APP, at=None, id=50, edited=False):
    body = (f"<!-- forge-ship-proof {json.dumps({'base': base, 'forge': forge, 'head': head, 'issue': issue, 'sha': sha}, sort_keys=True, separators=(',', ':'))} -->"
            "\nThe lab merge queue checked it.")
    found = fx.comment(body, user=user, at=at, id=id)
    found["node_id"] = f"IC_{id}"
    if edited:
        found["updated_at"] = fx.ago(minutes=1)
    return found


def queued(on=True):
    return mock.patch.object(planner._Planner, "merge_queue", lambda self, name: on and name == "app")


class Proofs(unittest.TestCase):
    def test_the_apps_unedited_proof_for_this_commit(self):
        found, why = labgate.proof_for([proof()], APP, SHA, 7, set())
        self.assertEqual((found["head"], found["base"], found["sha"], why), (LAB, TIP, SHA, ""))
        self.assertIsNone(labgate.proof_for([proof()], APP, SHA, 7)[0], "edits not read: nothing is proven")
        self.assertIsNone(labgate.proof_for([proof()], APP, SHA, 7, {"IC_50"})[0], "edited within its second, as GitHub records it")

    def test_no_proof_counts_but_one_clean_one(self):
        cases = {
            "nobody's but the App's": [proof(user="mallory")],
            "edited": [proof(edited=True)],
            "edited a second after": [dict(proof(at="2026-11-20T12:00:00Z"), updated_at="2026-11-20T12:00:01Z")],
            "a second proof naming the same head with another commit": [proof(), proof(sha=SHA2, id=51)],
            "a second proof naming the same commit with another head": [proof(), proof(head="e" * 40, id=51)],
            "another issue": [proof(issue=8)],
            "two bases": [proof(), proof(base=OTHER_BASE, id=51)],
            "out of shape": [proof(), fx.comment("<!-- forge-ship-proof {\"sha\": \"x\"} -->", user=APP, id=52)],
            "for another commit": [proof(sha=SHA2)],
        }
        for what, comments in cases.items():
            with self.subTest(what):
                found, why = labgate.proof_for(comments, APP, SHA, 7, set())
                self.assertIsNone(found)
                self.assertTrue(why)
        self.assertIsNone(labgate.proof_for([proof()], "", SHA, 7, set())[0], "no App configured: nothing is proven")


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def shipped(self, verdict_sha=LAB, base=TIP, risk="low", verdict="approve", proofs=None, checks="success", labels=("forge-shipped",)):
        pull = self.gh.add_pull("app", 12, 7, labels=labels, user=APP)
        pull["labels"] = [{"name": name} for name in labels]
        self.gh.checks[("app", SHA)] = [fx.check(conclusion=checks)]
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, verdict_sha, verdict, risk, base=base)])
        self.gh.comment_map[("app", 12)] = [proof()] if proofs is None else proofs
        return pull

    def plan(self):
        with queued():
            return planner.build_plan(cfg(), self.gh, NOW, 2)

    @staticmethod
    def kinds(p, kind):
        return [a for a in p["actions"] if a["type"] == kind]

    def test_approved_at_its_lab_head_it_is_queued_as_a_bots_change_is(self):
        self.shipped()
        (merge,) = self.kinds(self.plan(), "merge")
        self.assertEqual((merge["pr"], merge["sha"], merge["queue"], merge["lab"]), (12, SHA, True, {"head": LAB, "base": TIP}))

    def test_the_same_rule_decides_whatever_the_risk(self):
        # Whatever the bot's rule says of a verdict, it says of this one: here, what a bot's change at risk "high" gets.
        self.shipped(risk="high")
        p = self.plan()
        self.assertEqual(self.kinds(p, "merge"), [])
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_pull("app", 12, 7)
        gh.checks[("app", SHA)] = [fx.check()]
        gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "approve", "high")])
        with queued():
            bots = planner.build_plan(cfg(), gh, NOW, 2)
        self.assertEqual(self.kinds(bots, "merge"), [], "the bot's change at that risk is not merged either")

    def test_a_verdict_on_the_github_commit_or_against_another_base_counts_for_nothing(self):
        for over in ({"verdict_sha": SHA}, {"base": OTHER_BASE}):
            with self.subTest(over):
                self.setUp()
                self.shipped(**over)
                p = self.plan()
                self.assertEqual(self.kinds(p, "merge"), [])

    def real(self, issue, head, sha, proof_base, verdict_base, verdict_sha=None):
        self.setUp()
        pull = self.gh.add_pull("app", 12, issue, labels=("forge-shipped",), user=APP, sha=sha)
        pull["labels"] = [{"name": "forge-shipped"}]
        self.gh.checks[("app", sha)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", issue, verdict_sha or head, "approve", "low", base=verdict_base)])
        self.gh.comment_map[("app", 12)] = [proof(sha=sha, head=head, base=proof_base, issue=issue)]
        self.gh.tips["app"] = verdict_base          # the review is of the tip: only which base counts is asked here

    def test_the_real_approvals_against_a_later_base_of_main_count(self):
        for issue, head, sha, proof_base, verdict_base in REAL:
            with self.subTest(issue):
                self.real(issue, head, sha, proof_base, verdict_base)
                history(self.gh, proof_base, verdict_base)
                p = self.plan()
                (merge,) = self.kinds(p, "merge")
                self.assertEqual((merge["issue"], merge["sha"], merge["lab"]), (issue, sha, {"head": head, "base": proof_base}))
                self.assertEqual(self.kinds(p, "lab_back"), [])

    def test_another_head_a_base_off_main_or_before_the_proofs_does_not_count(self):
        issue, head, sha, proof_base, verdict_base = REAL[0]
        for what, over, comparisons in (("another head", {"verdict_sha": "e" * 40}, {}),
                                        ("a base off main", {}, {"on_main": "diverged"}),
                                        ("a base before the proof's", {}, {"before": "behind"}),
                                        ("a base beside the proof's", {}, {"before": "diverged"})):
            with self.subTest(what):
                self.real(issue, head, sha, proof_base, verdict_base, **over)
                history(self.gh, proof_base, verdict_base, **comparisons)
                p = self.plan()
                self.assertEqual(self.kinds(p, "merge"), [])
                # No approval of this change: reviewed afresh at its own head, once the Runs ledger names its writer; never sent back.
                self.assertEqual(self.kinds(p, "lab_back"), [])
                self.assertEqual(len(self.kinds(p, "review")) + len([w for w in p["waiting"] if w["number"] == 12 and "names no writer" in w["why"]]), 1)

    def test_an_ancestry_that_cannot_be_read_only_waits(self):
        self.real(*REAL[0])
        self.gh.fail["compare_status"] = GitHubError(502, "GET", "compare", "Bad Gateway")
        p = self.plan()
        self.assertEqual([a["type"] for a in p["actions"] if a.get("repo") == "app"], [])
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertIn("could not be read", wait["why"])

    def live(self):
        """As business.yml has it: the control repository gated, the merge queue's App named."""
        return config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n")
                            + f'merge_queue:\n  app: "{APP}"\n')

    def sent_back(self, runs=True):
        """control#5302 as it stood at 07:11 PT, in the queued control repository: its proof, its approval 26 commits
        after the proof's base, its own two files, and main moved since its review by its REAL 770 files
        (tests/fixtures/agents-5302-move.txt: git diff 518938b6..53d64d17), the review contract among them, read from
        the tick's checkout past GitHub's 300. `runs`: the Runs ledger names its writer (Claude)."""
        issue, head, sha, proof_base, verdict_base = REAL[0]
        tip = "53d64d1700000000000000000000000000000000"
        gh = FakeGitHub()
        gh.add_repo(fx.CONTROL)
        pull = gh.add_pull(fx.CONTROL, 5302, issue, labels=("forge-shipped",), user=APP, sha=sha)
        pull["labels"] = [{"name": "forge-shipped"}]
        gh.checks[(fx.CONTROL, sha)] = [fx.check()]
        fx.register(51193128293, "work.yml", f"work {fx.CONTROL}#{issue} new a1")
        gh.state_issue("Reviews", 2, [fx.ledger(fx.CONTROL, issue, head, "approve", "low", base=verdict_base, run=51193128293)])
        if runs:
            gh.run_ledger(fx.started(fx.CONTROL, issue))
        gh.comment_map[(fx.CONTROL, 5302)] = [proof(sha=sha, head=head, base=proof_base, issue=issue)]
        gh.tips[fx.CONTROL] = tip
        gh.compares = {(fx.CONTROL, proof_base, verdict_base): "ahead", (fx.CONTROL, verdict_base, "main"): "ahead"}
        gh.searches = {
            f"repos/{fx.ORG}/{fx.CONTROL}/compare/{verdict_base}...{tip}": {"status": "ahead", "files": [{"filename": f"x/{n}.py"} for n in range(300)]},
            f"repos/{fx.ORG}/{fx.CONTROL}/compare/{tip}...{sha}": {"status": "diverged", "files": [
                {"filename": "sessions/deskrequests.py"}, {"filename": "sessions/tests/test_desk_requests_sql.py"}]},
        }
        with open(fx.os.path.join(fx.os.path.dirname(fx.__file__), "fixtures", "agents-5302-move.txt"), encoding="utf-8") as handle:
            self.moved = handle.read().split()
        return gh, tip

    def plan_live(self, gh):
        moved = "\0".join(self.moved) + "\0"
        git = lambda argv, timeout: subprocess.CompletedProcess(argv, 0, moved if argv[3] == "diff" else "", "")  # noqa: E731
        with mock.patch.object(planner._Planner, "merge_queue", lambda self, name: name == fx.CONTROL), \
                mock.patch.object(planner._Planner, "git_runner", staticmethod(git), create=True), \
                mock.patch.object(planner.gitremote, "url", lambda org, name, homes: f"https://github.com/{org}/{name}.git"), \
                mock.patch.object(planner.gitremote, "token_for", lambda address: ""), \
                mock.patch.object(planner.projects_mod, "load_homes", lambda: None):
            return planner.build_plan(self.live(), gh, NOW, 2)

    def fresh(self, gh, tip, verdict="approve", model="gpt-6.3-astra", writer="claude", run=None):
        """The fresh review's line: of #5302's own head, against today's tip, by a review run of that commit."""
        issue, _head, sha, _pb, _vb = REAL[0]
        line = fx.ledger(fx.CONTROL, issue, sha, verdict, "low", base=tip, run=run or fx.review_run(fx.CONTROL, 5302, sha), at=fx.ago(minutes=5))
        line["body"] = line["body"].replace(" -->", f" model={model} writer={writer} -->", 1)
        gh.comment_map[(fx.CONTROL, 2)].append(line)

    def test_a_real_sent_back_change_is_reviewed_afresh_and_goes_to_the_queue(self):
        gh, tip = self.sent_back()
        self.assertEqual(len(self.moved), 770)
        self.assertIn("scripts/agentlib/verdict.py", self.moved)
        p = self.plan_live(gh)
        self.assertEqual(self.kinds(p, "lab_back") + self.kinds(p, "merge"), [], "its contract moved: reviewed afresh, never sent back")
        (review,) = [a for a in self.kinds(p, "review") if a["pr"] == 5302]
        self.assertEqual((review["sha"], review["author_family"]), (REAL[0][2], "claude"))
        self.assertIn("the move changed the review contract", review["why"])
        self.fresh(gh, tip)
        p = self.plan_live(gh)
        self.assertEqual(self.kinds(p, "lab_back") + self.kinds(p, "review"), [])
        (merge,) = [a for a in self.kinds(p, "merge") if a["pr"] == 5302]
        self.assertEqual((merge["sha"], merge["queue"], merge["lab"]), (REAL[0][2], True, {"head": REAL[0][1], "base": REAL[0][3], "review": "pull"}))
        with mock.patch.object(act.runtime, "now", lambda: NOW):     # the plan's clock, which wrote the ledger's month
            act.Actor(self.live(), gh, gh, "main").run({"actions": [merge]})
        self.assertEqual(gh.did("add_labels"), [("add_labels", fx.CONTROL, 5302, ("merge-queue",))])

    def test_a_fresh_review_counts_only_from_a_review_run_by_another_family(self):
        for what, over in (("a work run's line", {"run": 51193128293}), ("the writer's own family", {"model": "claude-opus-5-5"}),
                           ("a family nobody knows", {"model": "mystery-1"}), ("told another writer", {"writer": "gpt"})):
            with self.subTest(what):
                gh, tip = self.sent_back()
                self.fresh(gh, tip, **over)
                p = self.plan_live(gh)
                self.assertEqual([a for a in self.kinds(p, "merge") if a["pr"] == 5302], [], what)
                self.assertEqual(self.kinds(p, "lab_back"), [], what)

    def test_with_no_writer_on_record_it_waits(self):
        gh, tip = self.sent_back(runs=False)
        p = self.plan_live(gh)
        self.assertEqual([a for a in p["actions"] if a.get("pr") == 5302], [])
        (wait,) = [w for w in p["waiting"] if w["number"] == 5302]
        self.assertIn("names no writer", wait["why"])
        self.fresh(gh, tip)
        self.assertEqual([a for a in self.plan_live(gh)["actions"] if a.get("pr") == 5302 and a["type"] == "merge"], [], "nor counts")

    def test_a_fresh_line_that_names_no_writer_gets_a_new_review(self):
        """As Act refuses it (reviewguard `_another_family`): not counted, so a review of its own, never a wait without end."""
        gh, tip = self.sent_back()
        self.fresh(gh, tip, writer="")
        gh.comment_map[(fx.CONTROL, 2)][-1]["body"] = gh.comment_map[(fx.CONTROL, 2)][-1]["body"].replace(" writer= -->", " -->")
        p = self.plan_live(gh)
        self.assertEqual([a for a in p["actions"] if a.get("pr") == 5302 and a["type"] in ("merge", "lab_back")], [])
        (review,) = [a for a in self.kinds(p, "review") if a["pr"] == 5302]
        self.assertEqual(review["sha"], REAL[0][2])

    def failed(self, gh, minutes):
        """What review.py's report writes for a run whose job died before a model was asked: no base, no model."""
        issue, _head, sha, _pb, _vb = REAL[0]
        gh.comment_map[(fx.CONTROL, 2)][0]["created_at"] = fx.ago(hours=10)      # its approval at the lab, before them all
        line = fx.ledger(fx.CONTROL, issue, sha, "unavailable", "unknown", error="engine", base="", run=fx.review_run(fx.CONTROL, 5302, sha), at=fx.ago(minutes=minutes))
        line["body"] = line["body"].replace(" -->", " writer=claude -->", 1)
        gh.comment_map[(fx.CONTROL, 2)].append(line)

    def test_a_review_that_failed_before_a_model_was_asked_is_a_try(self):
        """control#5621, 23 and 24 December 2026: 40 failed reviews of one commit, and none counted."""
        gh, _tip = self.sent_back()
        for tried, minutes in ((1, 300), (2, 240)):
            self.failed(gh, minutes)
            p = self.plan_live(gh)
            (review,) = [a for a in self.kinds(p, "review") if a["pr"] == 5302]
            self.assertIn(f"(try {tried + 1} of 3)", review["why"])
        self.failed(gh, 180)
        p = self.plan_live(gh)
        self.assertEqual([a for a in self.kinds(p, "review") + self.kinds(p, "merge") if a["pr"] == 5302], [], "three tries, and no fourth")
        (back,) = self.kinds(p, "lab_back")
        self.assertIn("the reviewer was unavailable 3 times", back["reason"])

    def test_the_failures_of_the_fault_that_is_fixed_count_for_nothing(self):
        gh, _tip = self.sent_back()
        for minutes in (300, 240, 180, 120):
            self.failed(gh, minutes)
        with mock.patch.object(markers, "REVIEWS_LOST", (NOW - timedelta(hours=6), NOW - timedelta(hours=1))):
            p = self.plan_live(gh)
        self.assertEqual(self.kinds(p, "lab_back"), [])
        (review,) = [a for a in self.kinds(p, "review") if a["pr"] == 5302]
        self.assertNotIn("(try", review["why"])

    def earlier(self, gh, number, words, edited=False):
        """A closed, earlier forge-shipped pull request for #5302's issue, with the engine's `words` on it (None: none)."""
        issue = REAL[0][0]
        old = fx.pull(number, issue, repo_name=fx.CONTROL, user=APP)
        old.update(state="closed", merged_at=None, labels=[{"name": "forge-shipped"}], body='<!-- forge-ship {"forge":15} -->')
        gh.branch_pulls.setdefault((fx.CONTROL, f"agent/issue-{issue}"), []).append(old)
        if words is not None:
            said = fx.comment(words, user=fx.BOT, id=900 + number)
            said["node_id"] = f"IC_{900 + number}"
            if edited:
                gh.edited_nodes = {said["node_id"]}
            gh.comment_map[(fx.CONTROL, number)] = [said]

    GREEN = ("<!-- forge-shipped-back person=no -->\nNot merged as it is: all checks green; its approval at the lab head does not count as "
             "it is. It goes back to its ghost: a new attempt from the default branch, reviewed again.")

    def test_a_green_send_back_before_does_not_make_the_next_one_a_persons(self):
        for what, earlier, person in (("one green before", [self.GREEN], False),
                                      ("two green before", [self.GREEN, self.GREEN], True),
                                      ("a real one before", ["<!-- forge-shipped-back person=no -->\nNot merged as it is: failing checks: tests."], True),
                                      ("one closed with no word of the engine's", [None], True),
                                      ("a green one edited", ["edited"], True)):
            with self.subTest(what):
                gh, tip = self.sent_back()
                for n, words in enumerate(earlier):
                    self.earlier(gh, 5000 + n, self.GREEN if words == "edited" else words, edited=words == "edited")
                self.fresh(gh, tip, verdict="request_changes")
                p = self.plan_live(gh)
                (back,) = self.kinds(p, "lab_back")
                self.assertEqual((back["pr"], back["person"]), (5302, person), what)
        with self.subTest("unreadable"):
            gh, tip = self.sent_back()
            self.earlier(gh, 5000, self.GREEN)
            self.fresh(gh, tip, verdict="request_changes")
            plain = gh.comments

            def comments(owner, name, number):
                if number == 5000:
                    raise GitHubError(502, "GET", "comments", "Bad Gateway")
                return plain(owner, name, number)
            gh.comments = comments
            p = self.plan_live(gh)
            self.assertEqual(self.kinds(p, "lab_back"), [])
            self.assertTrue([w for w in p["waiting"] if w["number"] == 5302 and "earlier pull requests could not be read" in w["why"]])

    def capped(self, cap=None, running=4, spent=True, gate_model="qwen3.8-flash-next", working=0, working_for=15, in_gate=None):
        """#5302 needs its fresh review while `running` reviews go; the newest gate verdict is `gate_model`'s."""
        gh, tip = self.sent_back()
        line = fx.ledger("sandbox", 21, "e" * 40, "approve", "low", engine="gate", at=fx.ago(minutes=20))
        line["body"] = line["body"].replace(" -->", f" model={gate_model} -->", 1)
        gh.comment_map[(fx.CONTROL, 2)].append(line)
        gh.runs += [fx.run(f"review {fx.CONTROL}#{900 + n} {'%040x' % n}", created=fx.ago(minutes=3)) for n in range(running)]
        gh.runs += [dict(fx.run(f"work {fx.CONTROL}#{800 + n} new a1", created=fx.ago(minutes=working_for)), node_id=f"WFR_{n}") for n in range(working)]
        if in_gate is not None:
            # GitHub's check runs, one query: which of these runs are in their Gate job now (github.py `runs_in_job`).
            self.asked_jobs = []
            gh.runs_in_job = lambda ids, job: self.asked_jobs.append((sorted(ids), job)) or {f"WFR_{n}" for n in in_gate}
        cfg = config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n")
                           .replace("review:\n", "review:\n" if cap is None else f"review:\n  lab_reviews_at_once: {cap}\n", 1).replace("  model_families:\n", "  model_families:\n    qwen3.8-flash-next: lab\n", 1) + f'merge_queue:\n  app: "{APP}"\n')
        reset = NOW + fx.timedelta(days=3) if spent else None
        with mock.patch.object(self, "live", lambda: cfg), mock.patch.object(planner._Planner, "chatgpt_reset", lambda planner_self: reset):
            p = self.plan_live(gh)
        return p

    def test_at_most_four_reviews_on_the_labs_model_at_once(self):
        p = self.capped()                          # the key left out: 4
        self.assertEqual([a for a in self.kinds(p, "review") if a["pr"] == 5302], [])
        (wait,) = [w for w in p["waiting"] if w["number"] == 5302]
        self.assertIn("4 reviews on the lab's model already", wait["why"])
        self.assertEqual(self.kinds(p, "lab_back"), [], "a wait, never a send-back")
        self.assertEqual([a for a in self.kinds(self.capped(cap=2, running=2), "review") if a["pr"] == 5302], [], "a cap of its own")
        for what, over in (("three going", {"running": 3}), ("no cap: 0", {"cap": 0}), ("ChatGPT has room", {"spent": False}),
                           ("the newest gate verdict is another model's", {"gate_model": "gpt-6.3-astra"})):
            with self.subTest(what):
                p = self.capped(**over)
                self.assertEqual(len([a for a in self.kinds(p, "review") if a["pr"] == 5302]), 1, what)

    def test_work_runs_at_their_gate_share_the_cap_and_reviews_keep_four(self):
        """2026-12-23: 8 work runs in their gate step and 7 reviews made 15 requests at once (10:54 PT); then finished changes
        waited behind runs still being written (12:36 PT): reviews of finished changes keep 4 places."""
        review = lambda p: [a for a in self.kinds(p, "review") if a["pr"] == 5302]  # noqa: E731
        p = self.capped(cap=6, running=4, working=3)
        (wait,) = [w for w in p["waiting"] if w["number"] == 5302]
        self.assertIn("4 reviews on the lab's model already, and 3 work runs at their gate", wait["why"])
        self.assertEqual(len(review(self.capped(cap=6, running=4, working=1))), 1, "one work run at its gate: room for a fifth review")
        self.assertEqual(len(review(self.capped(cap=6, running=4, working=3, working_for=3))), 1, "a work run three minutes in is still writing")
        self.assertEqual(len(review(self.capped(cap=6, running=3, working=8))), 1, "reviews keep four places whatever the work runs hold")
        self.assertEqual(len(review(self.capped(running=3, working=8))), 1, "with the cap of 4, all four")
        self.assertEqual([a for a in self.kinds(self.capped(running=2, working=8), "work") if a.get("issue") in range(800, 808)], [],
                         "no work run is stopped or started for it")

    def test_the_runs_really_at_their_gate_count_from_one_query(self):
        """12:36 PT: by age 14 counted, and 7 were in their Gate job."""
        p = self.capped(cap=6, running=4, working=3, in_gate=[1])
        self.assertEqual(len([a for a in self.kinds(p, "review") if a["pr"] == 5302]), 1, "only one of the three is at its gate")
        self.assertEqual(self.asked_jobs, [(["WFR_0", "WFR_1", "WFR_2"], planner.LAB_GATE_JOB)], "one query for all of them")
        p = self.capped(cap=6, running=4, working=3, in_gate=[0, 1, 2])
        self.assertEqual([a for a in self.kinds(p, "review") if a["pr"] == 5302], [])

    def test_a_review_that_waits_for_a_place_is_kept_for_the_next_free_one(self):
        self.assertNotIn("next_reviews", self.capped(), "one that needs a Claude account for its second review waits for a plan")
        with mock.patch.object(config.Config, "gateway_second", lambda cfg_self, writer: True):
            p = self.capped()
        (kept,) = p["next_reviews"]
        self.assertEqual((kept["type"], kept["repo"], kept["pr"], kept["sha"], kept["account"], kept["author_family"]),
                         ("review", fx.CONTROL, 5302, REAL[0][2], 0, "claude"))
        (now,) = [a for a in self.kinds(self.capped(running=0), "review") if a["pr"] == 5302]
        self.assertEqual((kept["ticket"], now["ticket"]), (REAL[0][0],) * 2, "each says which ticket it answers: a run on the forge has it from nowhere else")
        with mock.patch.object(config.Config, "gateway_second", lambda cfg_self, writer: True):
            self.assertNotIn("next_reviews", self.capped(running=0), "none waits: none kept")

    def test_the_setting_left_out_is_four(self):
        self.assertEqual(config.parse(fx.BUSINESS).review_lab_at_once, 4)
        self.assertEqual(config.parse(fx.BUSINESS.replace("review:\n", "review:\n  lab_reviews_at_once: 0\n", 1)).review_lab_at_once, 0)
        for bad in ("-1", "true", "four", "101"):
            with self.subTest(bad), self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS.replace("review:\n", f"review:\n  lab_reviews_at_once: {bad}\n", 1))

    def test_the_lab_merge_queues_pull_request_is_reviewed_first(self):
        """With room for one, the forge-shipped #5302 goes ahead of a bot's older #12 that also waits for a review."""
        gh, tip = self.sent_back()
        gh.add_pull(fx.CONTROL, 12, 7)
        gh.checks[(fx.CONTROL, SHA)] = [fx.check()]
        line = fx.ledger("sandbox", 21, "e" * 40, "approve", "low", engine="gate", at=fx.ago(minutes=20))
        line["body"] = line["body"].replace(" -->", " model=qwen3.8-flash-next -->", 1)
        gh.comment_map[(fx.CONTROL, 2)].append(line)
        cfg = config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n")
                           .replace("review:\n", "review:\n  lab_reviews_at_once: 1\n", 1).replace("  model_families:\n", "  model_families:\n    qwen3.8-flash-next: lab\n", 1) + f'merge_queue:\n  app: "{APP}"\n')
        with mock.patch.object(self, "live", lambda: cfg), mock.patch.object(planner._Planner, "chatgpt_reset", lambda planner_self: NOW + fx.timedelta(days=3)):
            p = self.plan_live(gh)
        self.assertEqual([a["pr"] for a in self.kinds(p, "review")], [5302])
        self.assertTrue([w for w in p["waiting"] if w["number"] == 12 and "1 reviews on the lab's model already" in w["why"]])

    def test_changes_wanted_by_the_fresh_review_go_to_its_ghost(self):
        gh, tip = self.sent_back()
        self.fresh(gh, tip, verdict="request_changes")
        p = self.plan_live(gh)
        (back,) = self.kinds(p, "lab_back")
        self.assertEqual((back["pr"], back["person"]), (5302, False))
        self.assertIn("the reviewer asked for changes", back["reason"])

    def test_a_proof_github_says_was_edited_waits(self):
        self.shipped()
        self.gh.edited_nodes = {"IC_50"}
        self.assertEqual(self.kinds(self.plan(), "merge"), [])

    def waiting_on_checks(self, runs, issue=7, retired=(), **over):
        """The pull request with its workflows as `runs`; returns (the plan, what was asked of GitHub about it)."""
        self.setUp()
        pull = self.shipped()
        pull.update(over)
        self.gh.add_issue("app", issue, labels=("agent-pr-open",))
        self.gh.checks[("app", SHA)] = [fx.check("tests", status="in_progress", conclusion=None)]
        self.gh.sha_runs = {("app", SHA): runs}
        self.gh.retired_workflows = set(retired)
        asked = []
        for name in ("comments", "check_runs", "statuses", "issue_events", "pull_files", "runs_for_sha", "required_checks"):
            def ask(owner, repo, what, *rest, _name=name, _real=getattr(self.gh, name), **kw):
                asked.append((_name, what))
                return _real(owner, repo, what, *rest, **kw)
            setattr(self.gh, name, ask)
        return self.plan(), asked

    @staticmethod
    def workflow(status="in_progress", conclusion=None, **over):
        return {"id": 3, "name": "CI", "path": ".github/workflows/ci.yml", "event": "pull_request", "status": status, "conclusion": conclusion, "run_attempt": 1,
                "updated_at": fx.ago(minutes=3), **over}

    def test_while_its_workflows_run_only_they_are_asked_about(self):
        p, asked = self.waiting_on_checks([self.workflow()])
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertEqual((wait["kind"], wait["why"]), ("checks", "waiting for 1 workflow(s): CI"))
        self.assertEqual([a["type"] for a in p["actions"] if 12 in (a.get("pr"), a.get("number"))], [])
        self.assertIn(("runs_for_sha", SHA), asked)
        self.assertEqual([a for a in asked if a in (("comments", 12), ("check_runs", SHA), ("statuses", SHA), ("pull_files", 12))], [])

    def test_a_stuck_ticket_shipped_again_waits_for_its_pull_request_and_for_nobody(self):
        """2026-12-23: the queue labelled four tickets stuck when it closed their pull requests, opened new ones ten minutes
        later, and the lead and VECTOR were asked about them all day."""
        for kind in ("has-pr", "stuck"):
            with self.subTest(kind):
                self.setUp()
                pull = self.shipped()
                if kind == "stuck":
                    pull["labels"] = [*pull["labels"], {"name": "agent-stuck"}]
                self.gh.add_issue("app", 7, labels=("agent-ready", "agent-stuck"))
                self.gh.checks[("app", SHA)] = [fx.check("tests", status="in_progress", conclusion=None)]
                self.gh.sha_runs = {("app", SHA): [self.workflow()]}
                plan = self.plan()
                (wait,) = [w for w in plan["waiting"] if w["number"] == 7]
                self.assertEqual(wait["kind"], kind)
                screen = mock.Mock(cfg=fx.cfg(), actions=[], plan_waiting=plan["waiting"], pr_of={}, needs_runs={}, facts={},
                                   items={("app", 7): {"repo": "app", "number": 7, "labels": ["agent-stuck"]}},
                                   ids=lambda repo, number: (number, None), entry=lambda repo, issue, pr, **more: {"repo": repo, "issue": issue, **more})
                screen.plan_stopped = lambda *ticket: feed._Feed.plan_stopped(screen, *ticket)
                asked = feed._Feed.needs_person(screen)
                self.assertEqual([e["issue"] for e in asked], [7] if kind == "stuck" else [], "and its card doesn't stand with the Lead")
                if kind == "has-pr":
                    self.assertIn("pull request #12 is open for it: shipped from the lab forge", wait["why"])

    def test_whatever_else_may_be_next_for_it_is_looked_at_whole(self):
        done = self.workflow("completed", "success")
        for what, runs, over in (
                ("its workflows ended", [done], {}),
                ("none has begun", [], {}),
                ("one was cancelled", [self.workflow(), self.workflow("completed", "cancelled", id=4)], {}),
                ("one runs again", [self.workflow(run_attempt=2)], {}),
                ("it conflicts", [self.workflow()], {"mergeable": False}),
                ("it is stuck", [self.workflow()], {"labels": [{"name": "forge-shipped"}, {"name": "agent-stuck"}]}),
                ("its ticket is not open", [self.workflow()], {"issue": 8})):
            with self.subTest(what):
                issue = over.pop("issue", 7)
                _p, asked = self.waiting_on_checks(runs, issue=issue, **over)
                self.assertIn(("comments", 12), asked)

    def test_a_retired_workflow_that_never_ends_does_not_hold_it(self):
        _p, asked = self.waiting_on_checks([self.workflow()], retired=(".github/workflows/ci.yml",))
        self.assertIn(("comments", 12), asked)

    def test_a_branch_is_asked_about_once_for_all_its_pull_requests(self):
        asked = []
        gh = mock.Mock()
        gh.required_checks.side_effect = lambda *a: asked.append(a) or {"tests"}
        gh.workflow_paths.side_effect = lambda *a: [".github/workflows/ci.yml"]
        gh.pull_files.side_effect = lambda _o, _n, number: [{"filename": f".github/workflows/new{number}.yml"}]
        kept = {}
        first, second = (planner.check_scope(gh, "acme", "app", "main", n, kept) for n in (1, 2))
        self.assertEqual(len(asked), 1)
        self.assertEqual(first.workflows, {".github/workflows/ci.yml", ".github/workflows/new1.yml"})
        self.assertEqual(second.workflows, {".github/workflows/ci.yml", ".github/workflows/new2.yml"}, "one's own files are not another's")
        planner.check_scope(gh, "acme", "app", "next", 1, kept)
        planner.check_scope(gh, "acme", "app", "main", 1)
        self.assertEqual(len(asked), 3, "another branch, and a caller that keeps nothing, ask")
        gh.required_checks.side_effect = GitHubError(502, "GET", "x", "bad gateway")
        self.assertIsNone(planner.check_scope(gh, "acme", "lib", "main", 1, kept).workflows)
        self.assertNotIn(("lib", "main"), kept, "a failed read is not kept")

    def test_no_proof_waits_and_starts_nothing(self):
        self.shipped(proofs=[proof(edited=True)])
        p = self.plan()
        self.assertEqual([a["type"] for a in p["actions"] if a.get("repo") == "app"], [])
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertIn("forge-shipped", wait["why"])

    def test_a_person_s_pull_request_with_the_label_is_not_the_apps(self):
        pull = self.gh.add_pull("app", 12, 7, labels=("forge-shipped",), user="mallory")
        pull["labels"] = [{"name": "forge-shipped"}]
        self.gh.checks[("app", SHA)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, LAB, "approve", "low")])
        self.gh.comment_map[("app", 12)] = [proof(user="mallory"), proof()]
        p = self.plan()
        self.assertEqual(self.kinds(p, "merge"), [])

    LOG = ("2026-12-24T05:58:00.1Z ERROR: test_act_and_work: it ran longer than 600s, and was stopped.\n"
           "2026-12-24T05:58:00.2Z FAIL: test_a_stream_event_is_acted_on (test_desk_stream.DeskStream.test_a_stream_event_is_acted_on)\n"
           "2026-12-24T05:58:00.3Z FAILED (failures=1, errors=1)\n")

    def red(self, asked=None, began=30, repo=fx.CONTROL, conclusion="failure", **run):
        """control#5988, 24 December 2026: approved, and red on its own checks. `asked`: how many minutes ago what failed
        was started again; `began`: how many minutes ago the attempt GitHub shows now began."""
        gh, _tip = self.sent_back()
        _issue, _head, sha, *_ = REAL[0]
        issue = REAL[0][0]
        gh.checks[(fx.CONTROL, sha)] = [fx.check("Unit tests", conclusion=conclusion, id=71)]
        gh.sha_runs = {(fx.CONTROL, sha): [{"id": 9, "name": "CI", "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": conclusion, "event": "pull_request",
                                          "created_at": fx.ago(minutes=200), "run_started_at": fx.ago(minutes=began), "updated_at": fx.ago(minutes=2), "run_attempt": 1, **run}]}
        gh.job_log_tail = lambda *_a: self.LOG
        if asked is not None:
            gh.state_issue("Stalls", 90, [fx.comment(stall.comment((fx.CONTROL, issue), 5302, sha, "red", "rerun", 1, fx.TICK_RUN, "once more"),
                                                     user=fx.ACTIONS_BOT, at=fx.ago(minutes=asked))])
        with mock.patch.object(planner._Planner, "stall_on", lambda _self: True):
            p = self.plan_live(gh)
        return p, sha

    def test_what_failed_runs_once_more_before_an_approved_change_goes_back(self):
        """Whatever failed: only the repeat decides. Not by GitHub's attempt number: the lane starts cancelled runs again,
        and control#5941 failed for the first time on its second attempt."""
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                p, sha = self.red(run_attempt=attempt)
                self.assertEqual(self.kinds(p, "lab_back"), [])
                (again,) = self.kinds(p, "stall")
                self.assertEqual((again["shape"], again["step"], again["pr"], again["sha"], again["runs"]), ("red", "rerun", 5302, sha, [9]))
                self.assertTrue([w for w in p["waiting"] if w["number"] == 5302 and "runs once more on the same commit" in w["why"]])

    def test_any_red_pull_request_of_the_control_repository_runs_once_more_before_a_fix(self):
        """2026-12-24: control#5770 (a lost runner) and control#5873 (a test that fails at times, on main too) each spent a
        fix run that rightly changed nothing. A ghost's ordinary pull request now gets the same one repeat first; red again,
        the fix run starts as before."""
        def plan(asked=None, began=60):
            gh = FakeGitHub()
            gh.add_repo(fx.CONTROL)
            gh.add_pull(fx.CONTROL, 12, 7)
            gh.checks[(fx.CONTROL, SHA)] = [fx.check("build"), fx.check("Unit tests", conclusion="failure", id=71)]
            gh.sha_runs = {(fx.CONTROL, SHA): [{"id": 9, "name": "CI", "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "failure",
                                               "event": "pull_request", "created_at": fx.ago(minutes=60), "run_started_at": fx.ago(minutes=began),
                                               "updated_at": fx.ago(minutes=40), "run_attempt": 1}]}
            gh.job_log_tail = lambda *_a: self.LOG
            if asked is not None:
                gh.state_issue("Stalls", 90, [fx.comment(stall.comment((fx.CONTROL, 7), 12, SHA, "red", "rerun", 1, fx.TICK_RUN, "once more"),
                                                         user=fx.ACTIONS_BOT, at=fx.ago(minutes=asked))])
            self.moved = []
            with mock.patch.object(planner._Planner, "stall_on", lambda _self: True):
                return self.plan_live(gh)
        p = plan()
        self.assertEqual(self.kinds(p, "work"), [])
        (again,) = self.kinds(p, "stall")
        self.assertEqual((again["shape"], again["step"], again["pr"], again["runs"]), ("red", "rerun", 12, [9]))
        p = plan(asked=40, began=30)
        (work,) = self.kinds(p, "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"), "red again after the repeat: the fix run starts")
        # On the forge nothing starts a failed job again (act.py `failed_again`): planned there, it was refused and waited for all the same.
        with mock.patch.object(planner.homes, "on_forge", lambda _gh, name: name == fx.CONTROL):
            p = plan()
        self.assertEqual(self.kinds(p, "stall"), [])
        (work,) = self.kinds(p, "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))

    def test_red_again_it_goes_back_with_the_names_of_what_failed(self):
        p, _sha = self.red(asked=40, began=30, run_attempt=2)
        self.assertEqual(self.kinds(p, "stall"), [])
        (back,) = self.kinds(p, "lab_back")
        self.assertFalse(back["person"])
        self.assertIn("failing checks: Unit tests, workflow CI; what failed: test_act_and_work (stopped after 600 s), test_a_stream_event_is_acted_on (test_desk_stream)",
                      back["reason"])

    def test_green_the_second_time_it_goes_on_with_its_approval(self):
        gh, tip = self.sent_back()
        self.moved = []                          # its review contract stands: the approval counts as it is
        gh.state_issue("Stalls", 90, [fx.comment(stall.comment((fx.CONTROL, REAL[0][0]), 5302, REAL[0][2], "red", "rerun", 1, fx.TICK_RUN, "once more"),
                                                 user=fx.ACTIONS_BOT, at=fx.ago(minutes=40))])
        p = self.plan_live(gh)
        self.assertEqual(self.kinds(p, "lab_back") + self.kinds(p, "stall"), [])
        self.assertEqual([a["pr"] for a in self.kinds(p, "merge")], [5302])

    def test_a_repeat_just_asked_for_waits_and_one_that_never_came_ends(self):
        p, _sha = self.red(asked=5)
        self.assertEqual(self.kinds(p, "lab_back") + self.kinds(p, "stall"), [])
        self.assertTrue([w for w in p["waiting"] if w["number"] == 5302 and "just started again" in w["why"]])
        p, _sha = self.red(asked=20)
        self.assertEqual((len(self.kinds(p, "lab_back")), self.kinds(p, "stall")), (1, []))

    def test_red_checks_send_it_back_to_its_ghost_and_the_second_time_to_a_person(self):
        self.shipped(checks="failure")
        p = self.plan()
        (back,) = self.kinds(p, "lab_back")
        self.assertEqual((back["pr"], back["issue"], back["sha"], back["person"]), (12, 7, SHA, False))
        self.assertEqual(self.kinds(p, "work") + self.kinds(p, "review"), [], "no run can push to or review the App's pull request")
        earlier = fx.pull(9, 7, user=APP)
        earlier.update(state="closed", merged_at=None, labels=[{"name": "forge-shipped"}], body='<!-- forge-ship {"forge":15} -->')
        self.gh.branch_pulls[("app", "agent/issue-7")] = [earlier]
        (back,) = self.kinds(self.plan(), "lab_back")
        self.assertTrue(back["person"])


class Act(unittest.TestCase):
    def setUp(self):
        # The Reviews ledger's lines are in NOW's month, and Act reads this month's and last by
        # runtime.now: one clock, or these fail once the calendar is two months on (control#5906).
        clock = mock.patch.object(act.runtime, "now", lambda: NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.write, self.control = FakeGitHub(), FakeGitHub()
        self.actor = act.Actor(cfg(), self.write, self.control, "main")
        pull = fx.pull(12, 7, user=APP)
        pull["labels"] = [{"name": "forge-shipped"}]
        self.write.pulls[("app", 12)] = pull
        self.write.comment_map[("app", 12)] = [proof()]
        self.control.add_repo(fx.CONTROL)
        fx.register(4242, "work.yml", "work app#7 new a1")
        self.control.state_issue("Reviews", 4, [fx.ledger("app", 7, LAB, "approve", "low", run=4242)])

    def merge_action(self, **over):
        action = {"type": "merge", "repo": "app", "pr": 12, "issue": 7, "sha": SHA, "method": "squash", "branch": "agent/issue-7",
                  "title": "Handle empty input", "why": "green", "approved_run": 4242, "queue": True, "lab": {"head": LAB, "base": TIP}}
        action.update(over)
        return action

    def test_it_is_queued_on_the_lab_heads_approval_read_again(self):
        self.actor.run({"actions": [self.merge_action()]})
        self.assertEqual(self.write.did("add_labels"), [("add_labels", "app", 12, ("merge-queue",))])
        (rec,) = mergequeue.records(self.write.did("comment")[0][3])
        self.assertEqual((rec["op"], rec["sha"], rec["by"]), ("enqueue", SHA, "tick"))

    def test_every_guard_holds_at_act_too(self):
        cases = {
            "no longer the App's": lambda: self.write.pulls[("app", 12)]["user"].update(login="mallory"),
            "its label gone": lambda: self.write.pulls[("app", 12)].update(labels=[]),
            "its proof edited": lambda: self.write.comment_map[("app", 12)][0].update(updated_at=fx.ago(minutes=1)),
            "a second proof for its head": lambda: self.write.comment_map[("app", 12)].append(proof(sha=SHA2, id=51)),
            "its proof edited within its second": lambda: setattr(self.write, "edited_nodes", {"IC_50"}),
            "the approval at another base": lambda: self.control.comment_map[(fx.CONTROL, 4)].__setitem__(
                0, fx.ledger("app", 7, LAB, "approve", "low", run=4242, base=OTHER_BASE)),
            "the approval at the GitHub commit only": lambda: self.control.comment_map[(fx.CONTROL, 4)].__setitem__(
                0, fx.ledger("app", 7, SHA, "approve", "low", run=4242)),
        }
        for what, spoil in cases.items():
            with self.subTest(what):
                self.setUp()
                spoil()
                self.actor.run({"actions": [self.merge_action()]})
                self.assertEqual(self.write.did("add_labels") + self.write.did("merge"), [], what)

    def test_a_later_verdict_against_another_base_does_not_hide_the_one_the_proof_names(self):
        fx.register(4243, "work.yml", "work app#7 new a2")
        self.control.comment_map[(fx.CONTROL, 4)].append(fx.ledger("app", 7, LAB, "approve", "low", run=4243, base=OTHER_BASE, at=fx.ago(minutes=5)))
        self.actor.run({"actions": [self.merge_action()]})
        self.assertEqual(self.write.did("add_labels"), [("add_labels", "app", 12, ("merge-queue",))])

    def real(self, issue, head, sha, proof_base, verdict_base):
        self.setUp()
        pull = fx.pull(12, issue, user=APP, sha=sha)
        pull["labels"] = [{"name": "forge-shipped"}]
        self.write.pulls[("app", 12)] = pull
        self.write.comment_map[("app", 12)] = [proof(sha=sha, head=head, base=proof_base, issue=issue)]
        fx.register(4244, "work.yml", f"work app#{issue} new a1")
        self.control.comment_map[(fx.CONTROL, 4)] = [fx.ledger("app", issue, head, "approve", "low", run=4244, base=verdict_base)]
        return self.merge_action(issue=issue, sha=sha, approved_run=4244, branch=f"agent/issue-{issue}", lab={"head": head, "base": proof_base})

    def test_the_real_approvals_are_queued_and_only_those(self):
        for issue, head, sha, proof_base, verdict_base in REAL:
            with self.subTest(issue):
                action = self.real(issue, head, sha, proof_base, verdict_base)
                history(self.write, proof_base, verdict_base)
                self.actor.run({"actions": [action]})
                self.assertEqual(self.write.did("add_labels"), [("add_labels", "app", 12, ("merge-queue",))])
        for what, comparisons in (("off main", {"on_main": "diverged"}), ("before the proof's", {"before": "behind"})):
            with self.subTest(what):
                action = self.real(*REAL[0])
                history(self.write, REAL[0][3], REAL[0][4], **comparisons)
                self.actor.run({"actions": [action]})
                self.assertEqual(self.write.did("add_labels") + self.write.did("merge"), [], what)
        with self.subTest("unreadable"):
            action = self.real(*REAL[0])
            self.write.fail["compare_status"] = GitHubError(502, "GET", "compare", "Bad Gateway")
            self.actor.run({"actions": [action]})
            self.assertEqual(self.write.did("add_labels") + self.write.did("merge") + self.write.did("close_pull"), [])

    def fresh_line(self, model="gpt-6.3-astra", writer="claude", run=None):
        line = fx.ledger("app", 7, SHA, "approve", "low", run=run or fx.review_run("app", 12, SHA))
        line["body"] = line["body"].replace(" -->", f" model={model} writer={writer} -->", 1)
        return line

    def test_a_fresh_review_of_its_own_head_is_queued_and_checked_again(self):
        run = fx.review_run("app", 12, SHA)
        self.control.comment_map[(fx.CONTROL, 4)] = [self.fresh_line(run=run)]
        action = self.merge_action(approved_run=run, lab={"head": LAB, "base": TIP, "review": "pull"})
        self.actor.run({"actions": [action]})
        self.assertEqual(self.write.did("add_labels"), [("add_labels", "app", 12, ("merge-queue",))])
        for what, spoil in (("a work run's line", lambda: self.control.comment_map[(fx.CONTROL, 4)].__setitem__(0, self.fresh_line(run=4242))),
                            ("the writer's own family", lambda: self.control.comment_map[(fx.CONTROL, 4)].__setitem__(
                                0, self.fresh_line(model="claude-opus-5-5", run=run))),
                            ("no writer named", lambda: self.control.comment_map[(fx.CONTROL, 4)].__setitem__(0, self.fresh_line(writer="", run=run))),
                            ("its proof gone", lambda: self.write.comment_map.__setitem__(("app", 12), []))):
            with self.subTest(what):
                self.setUp()
                self.control.comment_map[(fx.CONTROL, 4)] = [self.fresh_line(run=run)]
                spoil()
                self.actor.run({"actions": [self.merge_action(approved_run=4242 if what == "a work run's line" else run,
                                                              lab={"head": LAB, "base": TIP, "review": "pull"})]})
                self.assertEqual(self.write.did("add_labels") + self.write.did("merge"), [], what)

    def test_a_lab_merge_is_only_ever_a_queueing(self):
        self.actor.run({"actions": [self.merge_action(queue=False)]})
        self.assertEqual(self.write.did("merge") + self.write.did("add_labels"), [])

    def again(self, **over):
        return {"type": "stall", "repo": fx.CONTROL, "number": 12, "issue": 7, "pr": 12, "sha": SHA, "shape": "red", "step": "rerun", "try_": 1, "tries": 1,
                "runs": [9, 11], "why": "failing checks: tests", **over}

    def test_what_failed_is_started_again_by_the_ticks_own_token_and_nothing_is_closed(self):
        self.write.add_pull(fx.CONTROL, 12, 7, user=APP)
        asked = []
        self.control.request = lambda method, path, **_k: asked.append((method, path))
        self.actor.run({"actions": [self.again()]})
        self.assertEqual(asked, [("POST", f"repos/{fx.ORG}/{fx.CONTROL}/actions/runs/{n}/rerun-failed-jobs") for n in (9, 11)])
        self.assertEqual(self.write.did("close_pull"), [], "the lane takes a closed one for stopped")
        (said,) = self.write.did("comment")
        self.assertIn("goes on with the approval it has", said[3])
        self.assertEqual([c[3].split(" run=")[0] for c in self.control.did("comment")], [f"<!-- agent-stall card={fx.CONTROL}#7 pr=12 sha={SHA} shape=red step=rerun try=1"])

    def test_a_moved_head_another_repository_or_a_refusal_is_said_and_counted(self):
        for what, over in (("moved", {"sha": SHA2}), ("another repository", {"repo": "app"}), ("refused", {})):
            with self.subTest(what):
                self.setUp()
                for repo in (fx.CONTROL, "app"):
                    self.write.add_pull(repo, 12, 7, user=APP)

                def refuse(method, path, **_k):
                    raise GitHubError(403, method, path, "This workflow run cannot be retried")
                self.control.request = refuse
                self.actor.run({"actions": [self.again(**over)]})
                self.assertEqual(self.write.did("comment") + self.write.did("close_pull"), [])
                self.assertEqual(len([c for c in self.control.did("comment") if "shape=red step=rerun try=1" in c[3]]), 2, "its line, and what came of it")

    def test_sent_back_with_the_engines_word_for_the_lane(self):
        self.actor.run({"actions": [{"type": "lab_back", "repo": "app", "pr": 12, "issue": 7, "sha": SHA, "reason": "failing checks: tests", "person": False}]})
        (said,) = self.write.did("comment")
        self.assertTrue(said[3].startswith("<!-- forge-shipped-back person=no -->"))
        self.assertEqual(self.write.did("close_pull"), [("close_pull", "app", 12)])


if __name__ == "__main__":
    unittest.main()


class RunsInJob(unittest.TestCase):
    """github.py `runs_in_job`: which workflow runs have a job of this name going, one GraphQL query for up to 50 runs."""

    def test_one_query_and_its_answer(self):
        from agentlib import github as github_mod
        gh = github_mod.GitHub("t")
        asked = []

        def graphql(name, body):
            asked.append((name, body["variables"]))
            return {"data": {"nodes": [{"id": "WFR_1", "checkSuite": {"checkRuns": {"totalCount": 1}}},
                                       {"id": "WFR_2", "checkSuite": {"checkRuns": {"totalCount": 0}}}, None]}}
        with mock.patch.object(gh, "_graphql", graphql):
            self.assertEqual(gh.runs_in_job(["WFR_1", "WFR_2", "WFR_3", "WFR_1", ""], planner.LAB_GATE_JOB), {"WFR_1"})
        self.assertEqual(asked, [("runs_in_job", {"ids": ["WFR_1", "WFR_2", "WFR_3"], "name": planner.LAB_GATE_JOB})])
        with mock.patch.object(gh, "_graphql", lambda name, body: {"errors": [{"message": "no"}]}), self.assertRaises(GitHubError):
            gh.runs_in_job(["WFR_1"], planner.LAB_GATE_JOB)

    def test_the_job_name_is_work_ymls_own(self):
        import pathlib
        text = (pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/work.yml").read_text()
        self.assertIn(f"    name: {planner.LAB_GATE_JOB}\n", text)
