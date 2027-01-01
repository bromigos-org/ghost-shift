"""A work run that starts from a Plane item with no issue (docs/how-it-works.md,
"Work from a Plane item", P4b 3c-2): work.yml's input `subject` names the item
and `issue` is 0. The prepare job reads the task from the item its ledgers job
fetched; the jobs after it take it from prepare's `item_task`; every ledger
line the run writes carries the subject; the pull request names the item and
closes no issue; and nothing is read from or written to an issue.

A run of an issue is unchanged: tests/test_act_and_work.py runs every stage
of one, and `IssueRunsUnchanged` here holds the parts this slice touched.

Run: python3 -m unittest discover -s tests -p test_subject_run.py
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT

import work
from agentlib import config, grants, handoff, handoffnote, markers, planeitem, runtime, starts, trackers
from agentlib.github import GitHub, GitHubError

import test_act_and_work as stages_tests
from test_act_and_work import ENV, SHA, SHA2, TIP, commit, sh
from test_plane import PLANE, document, item, uid

SUBJECT = "plane:ACME-7"
EPOCH = ENV["IN_EPOCH"]
RUN = 77


def plane_cfg(**limits):
    """fx.cfg with the business's Plane (tests/test_plane.py `PLANE`)."""
    return config.parse(_business(**limits) + PLANE)


def _business(**limits) -> str:
    text = fx.BUSINESS
    for key, value in limits.items():
        if f"  {key}:" in text:
            text = "\n".join(f"  {key}: {value}" if line.startswith(f"  {key}:") else line for line in text.splitlines()) + "\n"
        else:
            text = text.replace("limits:\n", f"limits:\n  {key}: {value}\n")
    return text


def the_item():
    """The item as the run reads it (parsed), and the task the planner dispatches it with."""
    cfg = plane_cfg()
    (one,), _ = trackers.PLANE.parse_items(document(item()), cfg.plane)
    title, body, task = planeitem.run_task(one, cfg.plane.ready_label)
    return one, title, body, task


def ledgers_file(directory: str, run: int = RUN, ref: str = "ACME-7") -> str:
    path = os.path.join(directory, "ledgers.json")
    with open(path, "w", encoding="ascii") as out:
        json.dump({"schema": 2, "run": run, "job": "ledgers", "ledgers": {},
                   "plane_item": {"item": uid(7), "ref": ref, "document": document(item())}}, out)
    return path


def subject_env(**over) -> dict:
    """ENV for a run of the item: issue 0, the subject, its task's fingerprint."""
    _one, _title, _body, task = the_item()
    values = {"IN_ISSUE": "0", "IN_SUBJECT": SUBJECT, "IN_TASK_HASH": task.fingerprint}
    values.update(over)
    return values


class Inputs(unittest.TestCase):
    def read(self, **over):
        values = dict(ENV, RUNNER_TEMP="/nonexistent", **over)
        with mock.patch.dict(os.environ, values, clear=True), mock.patch("sys.stdout"):
            return work.read_inputs(fx.cfg(), 2)

    def test_a_run_of_an_item_has_issue_0_its_subject_and_the_items_branch(self):
        inputs = self.read(**subject_env())
        self.assertEqual((inputs["issue"], inputs["subject"], inputs["branch"], inputs["round"]), (0, SUBJECT, "agent/ACME-7", 1))
        self.assertTrue(work.subject_only(inputs))
        self.assertEqual(work.ticket_words(inputs), "app plane:ACME-7")
        self.assertEqual(work.ticket_number(inputs), 7, "the writer's parity is the item's number")

    def test_a_subject_needs_issue_0_and_issue_0_needs_a_subject(self):
        for over in ({"IN_ISSUE": "7", "IN_SUBJECT": SUBJECT}, {"IN_ISSUE": "0"}, {"IN_ISSUE": "0", "IN_SUBJECT": "plane:acme-7"},
                     {"IN_ISSUE": "0", "IN_SUBJECT": "ACME-7"}, {"IN_ISSUE": "0", "IN_SUBJECT": "plane:ACME-7 x"}):
            with self.subTest(over=over), self.assertRaises(runtime.Stop):
                self.read(**over)

    def test_the_round_follows_from_prior(self):
        self.assertEqual(work.round_of("", ""), 1)
        self.assertEqual(work.round_of("3", ""), 3, "an older run's own `round` is still read")
        prior = "1.2." + "a" * 64 + "." + SHA + "." + SHA2 + "." + "b" * 64
        found = work.parse_prior(prior)
        if found is not None:
            self.assertEqual(work.round_of("", prior), len(found["runs"]) + 1)

    def test_the_run_name_and_the_concurrency_name_the_item(self):
        name = markers.work_run_name("app", 0, "new", 1, subject=SUBJECT)
        self.assertEqual(name, "work app#0 plane:ACME-7 new a1")
        found = markers.parse_run_name(name)
        self.assertEqual((found["repo"], found["issue"], found["subject"]), ("app", 0, SUBJECT))
        self.assertNotIn("subject", markers.parse_run_name("work app#7 new a1"))
        self.assertIsNone(markers.parse_run_name("work app#7 plane:ACME-7 new a1"), "a subject goes with issue 0 alone")
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("work-${{ inputs.repo }}-${{ inputs.subject || inputs.issue }}", text)
        self.assertIn("ITEM_TASK: ${{ needs.prepare.outputs.item_task }}", text)

    def test_a_start_line_fits_its_own_item_only(self):
        inputs = {"repo": "app", "issue": "0", "subject": SUBJECT, "mode": "new"}
        line = markers.run_marker("start", "app", 0, EPOCH, "new", 1, run=5, subject=SUBJECT)
        (entry,) = markers.run_entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(markers.work_key(entry), ("subject", SUBJECT))
        inputs = dict(inputs, epoch=EPOCH, account="1", task_hash="c" * 32)
        record = {"kind": "start", "fields": {"repo": "app", "issue": 0, "epoch": EPOCH, "account": 1, "task": "c" * 32, "subject": SUBJECT}}
        fits = getattr(starts, "_fits")
        self.assertTrue(fits("work", record, inputs))
        self.assertFalse(fits("work", record, dict(inputs, subject="plane:ACME-8")), "another item's line is not this run's")
        issue = {"kind": "start", "fields": dict(record["fields"], issue=7, subject="")}
        self.assertTrue(fits("work", issue, dict(inputs, issue="7", subject="")), "an issue's line fits as before")


class Ledgers(unittest.TestCase):
    """Every ledger line a run of an item writes names its subject, and the
    readers keep one item's lines apart from another's (and from issues')."""

    def entries(self, reader, *lines):
        return reader([fx.comment(line, user=ACTIONS_BOT) for line in lines], ACTIONS_BOT)

    def test_grants(self):
        line = grants.line("app", 0, EPOCH, "docs/x.md", 9, "asked", subject=SUBJECT)
        other = grants.line("app", 0, EPOCH, "docs/y.md", 9, "asked", subject="plane:ACME-8")
        issue = grants.line("app", 7, EPOCH, "docs/z.md", 9, "asked")
        found = self.entries(grants.lines, line, other, issue)
        self.assertEqual([g.get("subject", "") for g in found], [SUBJECT, "plane:ACME-8", ""])
        self.assertEqual(grants.opened(found, "app", 0, EPOCH, set(), subject=SUBJECT), ("docs/x.md",))
        self.assertEqual(grants.opened(found, "app", 7, EPOCH, set()), ("docs/z.md",))
        for bad in ({"issue": 0}, {"issue": 7, "subject": SUBJECT}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                grants.line("app", bad["issue"], EPOCH, "docs/x.md", 9, "asked", subject=bad.get("subject", ""))

    def test_handoff_notes(self):
        task = "c" * 32
        mine = handoffnote.marker("app", 0, task, 9, subject=SUBJECT)
        self.assertTrue(mine.endswith(f" subject={SUBJECT} -->"))
        self.assertNotIn("subject", handoffnote.marker("app", 7, task, 9), "an issue's line is as it was")
        for issue, subject in ((7, SUBJECT), (0, "ACME-7")):
            with self.subTest(issue=issue, subject=subject), self.assertRaises(ValueError):
                handoffnote.marker("app", issue, task, 9, subject=subject)

    def test_kept_parked_and_spent(self):
        kept = markers.kept_marker("app", 0, 1, 9, 5, "a" * 64, SHA, SHA2, "b" * 64, [9], True, subject=SUBJECT)
        (entry,) = self.entries(markers.kept_entries, kept)
        self.assertEqual((entry["issue"], entry["subject"]), (0, SUBJECT))
        self.assertNotEqual(markers.kept_artifact_name("app", 0, 1, subject=SUBJECT), markers.kept_artifact_name("app", 0, 1, subject="plane:ACME-8"))
        self.assertEqual(markers.kept_artifact_name("app", 7, 1), markers.kept_artifact_name("app", 7, 1, subject=""), "an issue's name is as it was")
        spent = markers.spent_line(1, 9, "app", 0, {"input": 1, "output": 2}, None, subject=SUBJECT)
        (entry,) = self.entries(markers.spent_entries, spent)
        self.assertEqual(entry["subject"], SUBJECT)
        (entry,) = self.entries(markers.spent_entries, markers.spent_line(1, 9, "app", 7, {"input": 1, "output": 2}, None))
        self.assertNotIn("subject", entry)

    def test_review_lines(self):
        line = markers.review_marker("approve", "low", SHA, "app", 0, base=SHA2, run=9, subject=SUBJECT)
        (entry,) = markers.ledger_entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry.issue, entry.subject), (0, SUBJECT))
        with self.assertRaises(ValueError):
            markers.review_marker("approve", "low", SHA, "app", 7, base=SHA2, run=9, subject=SUBJECT)

    def test_same_ticket_compares_the_subject_only_for_issue_0(self):
        item_run = {"repo": "app", "issue": 0, "subject": SUBJECT}
        issue_run = {"repo": "app", "issue": 7}
        self.assertTrue(work.same_ticket(item_run, "app", 0, SUBJECT))
        self.assertFalse(work.same_ticket(item_run, "app", 0, "plane:ACME-8"))
        self.assertFalse(work.same_ticket(item_run, "app", 0, ""))
        self.assertTrue(work.same_ticket(issue_run, "app", 7, ""))
        self.assertFalse(work.same_ticket(issue_run, "app", 0, SUBJECT))
        self.assertEqual(work.subject_kw(issue_run), {}, "a run of an issue passes no subject anywhere")
        self.assertEqual(work.subject_kw(item_run), {"subject": SUBJECT})


class StaleRound(unittest.TestCase):
    """The transition (docs/how-it-works.md, "Work from a Plane item"): work.yml
    no longer takes `round`; a dispatch that still names it is either made
    again without it (empty) or refused and taken back by the run that made
    it, so the planner counts no round that never ran."""

    def client(self, answers):
        gh = GitHub("token")
        sent = []

        def request(method, path, body=None, **kwargs):
            sent.append(json.loads(json.dumps(body)))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        gh.request = request
        return gh, sent

    def unexpected(self, *names):
        return GitHubError(422, "POST", "repos/acme/control/actions/workflows/work.yml/dispatches",
                           f'{{"message":"Unexpected inputs provided: {json.dumps(list(names))}"}}')

    def test_an_empty_stale_input_is_dropped_and_the_dispatch_made_again(self):
        gh, sent = self.client([self.unexpected("round"), {"workflow_run_id": 991}])
        with mock.patch("sys.stdout"):
            found = gh.dispatch("acme", "control", "work.yml", "main", {"repo": "app", "issue": 7, "round": "", "prior": "x"}, details=True)
        self.assertEqual(found, 991)
        self.assertEqual([sorted(s["inputs"]) for s in sent], [["issue", "prior", "repo", "round"], ["issue", "prior", "repo"]])
        self.assertEqual(starts.inputs_digest(sent[0]["inputs"]), starts.inputs_digest(sent[1]["inputs"]), "the start's binding still fits the run")

    def test_a_stale_input_with_a_value_is_not_dropped(self):
        gh, sent = self.client([self.unexpected("round")])
        with self.assertRaises(GitHubError):
            gh.dispatch("acme", "control", "work.yml", "main", {"repo": "app", "issue": 7, "round": "2"})
        self.assertEqual(len(sent), 1, "its run would not fit its start line: the dispatch fails and is taken back instead")
        gh, sent = self.client([GitHubError(422, "POST", "x", "Required input 'repo' not provided")])
        with self.assertRaises(GitHubError):
            gh.dispatch("acme", "control", "work.yml", "main", {"repo": "", "round": ""})
        self.assertEqual(len(sent), 1, "any other 422 is not retried")

    def test_a_round_whose_dispatch_failed_is_taken_back_so_nothing_strands(self):
        # What an older run's finish job writes when its `round` dispatch is
        # refused: the round line, then a cancel of that round by the same
        # run. The planner's count of the attempt (markers.work_item) has no
        # round then, and the item is free for its next start; a hand-over
        # that failed leaves the working label, which the planner's stale
        # check clears (docs/how-it-works.md, "Recovering lost starts").
        start = markers.run_marker("start", "app", 7, EPOCH, "new", 1, run=5)
        round_line = markers.run_marker("round", "app", 7, EPOCH, "new", 1, run=6, round_=2)
        cancel = markers.run_marker("cancel", "app", 7, EPOCH, "new", 1, run=6, round_=2)
        entries = markers.run_entries([fx.comment(text, user=ACTIONS_BOT) for text in (start, round_line, cancel)], ACTIONS_BOT)
        found = markers.work_item(entries, "app", 7, EPOCH)
        self.assertEqual((len(found.starts), found.rounds), (1, []))


class SubjectStages(stages_tests.Stages):
    """A run of an item through every stage, with the fakes of
    tests/test_act_and_work.py: prepare reads the item from the ledgers
    file, verify and finish from prepare's `item_task`. No issue is read or
    written anywhere."""

    def setUp(self):
        super().setUp()
        self.cfg = plane_cfg(clone_depth=3)
        for patch in (mock.patch.object(work.config, "load", lambda path=None: self.cfg),
                      mock.patch.object(work.runtime, "run_id", lambda: RUN)):
            patch.start()
            self.addCleanup(patch.stop)
        work._ITEM.clear()
        self.addCleanup(work._ITEM.clear)
        self.issue_reads = []
        real_issue = self.gh.issue

        def issue(owner, repo, number, *args, **kwargs):
            self.issue_reads.append(int(number))
            return real_issue(owner, repo, number, *args, **kwargs)
        self.gh.issue = issue
        self.ledgers_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.ledgers_dir.cleanup)

    def env(self, **over):
        values = subject_env(**over)
        super().env(**values)

    def run_prepare(self, **over):
        url = self.remote()
        path = ledgers_file(self.ledgers_dir.name)
        self.env(GH_TOKEN="read-token-value", LEDGERS_FILE=path, GITHUB_RUN_ID=str(RUN), **over)
        with mock.patch.object(work, "remote_url", lambda cfg, repo: url):
            self.assertEqual(work.prepare(), 0)
        work._ITEM.clear()
        return self.outputs

    def no_issue_touched(self):
        self.assertEqual(self.issue_reads, [], "no issue is read")
        for kind in ("comment", "add_labels", "remove_label", "close_issue"):
            self.assertEqual([e for e in self.gh.did(kind) if e[2] in (0, "0")], [], f"no {kind} on issue 0")

    def test_prepare_reads_the_task_from_the_item(self):
        outputs = self.run_prepare()
        self.assertEqual(outputs["status"], "ready")
        _one, title, _body, task = the_item()
        given = json.loads(outputs["item_task"])
        self.assertEqual((given["subject"], given["title"], given["fingerprint"]), (SUBJECT, title, task.fingerprint))
        self.assertEqual(outputs.get("subject"), SUBJECT)
        area = os.path.join(self.tmp.name, "unpacked")
        handoff.unpack(os.path.join(self.tmp.name, "agent-in.tar"), area)
        with open(os.path.join(area, "prompt.md")) as handle:
            prompt = handle.read()
        self.assertIn(title, prompt)
        self.assertIn("PLANE ITEM ACME-7", prompt)
        self.assertNotIn("issue #0", prompt.lower())
        self.assertEqual(self.gh.log, [], "preparing changes nothing on GitHub")
        self.no_issue_touched()

    def test_an_item_edited_since_the_planner_chose_it_is_not_started(self):
        url = self.remote()
        path = ledgers_file(self.ledgers_dir.name)
        self.env(GH_TOKEN="read-token-value", LEDGERS_FILE=path, GITHUB_RUN_ID=str(RUN), IN_TASK_HASH="e" * 32)
        with mock.patch.object(work, "remote_url", lambda cfg, repo: url):
            self.assertEqual(work.prepare(), 0)
        self.assertEqual(self.outputs["status"], "edited", "as an issue edited since: the agent is not started")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "agent-in.tar")))
        self.no_issue_touched()

    def test_an_item_the_ledgers_job_did_not_fetch_stops_the_run(self):
        url = self.remote()
        path = ledgers_file(self.ledgers_dir.name, ref="ACME-8")
        self.env(GH_TOKEN="read-token-value", LEDGERS_FILE=path, GITHUB_RUN_ID=str(RUN))
        with mock.patch.object(work, "remote_url", lambda cfg, repo: url), self.assertRaises(runtime.Stop):
            work.prepare()
        self.no_issue_touched()

    def test_a_subject_only_start_end_to_end(self):
        """§9.7's Done-when for 3c-2: a run of an item, prepare to finish,
        with no issue read or written."""
        item_task = self.run_prepare()["item_task"]
        self.handoff(**{"pr-title.txt": "Handle empty input", "pr-body.md": "It works now."})
        self.common(ITEM_TASK=item_task)
        self.assertEqual(work.verify(), 0)
        self.assertEqual(self.outputs["state"], "review")
        self.assertEqual(self.checked[-1][0], "agent/ACME-7")
        prompt = self.prompt()
        self.assertIn("Proposed change for the Plane item ACME-7", prompt)
        self.assertNotIn("issue #0", prompt)
        self.finish(ITEM_TASK=item_task)
        ((_, name, title, body, head, _base),) = self.gh.did("create_pull")
        self.assertEqual((name, title, head), ("app", "Handle empty input", "agent/ACME-7"))
        self.assertNotIn("Closes #", body, "a run of an item closes no issue")
        self.no_issue_touched()
        written = "\n".join(e[3] for e in self.control.did("comment"))
        self.assertIn("issue=0", written)
        for entry in markers.run_entries([fx.comment(e[3], user=ACTIONS_BOT) for e in self.control.did("comment")], ACTIONS_BOT):
            self.assertEqual(markers.work_key(entry), ("subject", SUBJECT), "every Runs line names the item")

    def test_a_fix_round_of_an_item_starts_from_its_pull_request(self):
        """P4b 3c-7: the planner's `item_fix` dispatches a fix round by the
        subject; prepare checks the item's own pull request (`agent/<REF>`,
        the bot's), starts from its head and reads no issue."""
        url = self.remote()
        sh(self.seed, "checkout", "-q", "-b", "agent/ACME-7")
        head = commit(self.seed, "src/fix.py")
        sh(self.seed, "push", "-q", self.bare, "agent/ACME-7")
        self.gh.pulls[("app", 13)] = fx.pull(13, 0, ref="agent/ACME-7", sha=head)
        self.gh.checks[("app", head)] = [fx.check("unit tests", conclusion="failure", id=555)]
        path = ledgers_file(self.ledgers_dir.name)
        self.env(GH_TOKEN="read-token-value", LEDGERS_FILE=path, GITHUB_RUN_ID=str(RUN), IN_MODE="fix", IN_PR="13", IN_ATTEMPT="2", IN_REASON="checks")
        with mock.patch.object(work, "remote_url", lambda cfg, repo: url):
            self.assertEqual(work.prepare(), 0)
        work._ITEM.clear()
        self.assertEqual(self.outputs["status"], "ready")
        area = os.path.join(self.tmp.name, "unpacked")
        handoff.unpack(os.path.join(self.tmp.name, "agent-in.tar"), area)
        with open(os.path.join(area, "prompt.md")) as handle:
            prompt = handle.read()
        for needed in ("Pull request #13", "`agent/ACME-7`", "unit tests", "PLANE ITEM ACME-7"):
            self.assertIn(needed, prompt)
        self.assertNotIn("issue #0", prompt.lower())
        self.no_issue_touched()
        # Another item's pull request, or one a person opened, is never fixed as this item's.
        for pull in (fx.pull(13, 0, ref="agent/ACME-8", sha=head), fx.pull(13, 0, ref="agent/ACME-7", sha=head, user="mallory")):
            self.gh.pulls[("app", 13)] = pull
            with mock.patch.object(work, "remote_url", lambda cfg, repo: url), self.assertRaises(SystemExit):
                work.prepare()
            work._ITEM.clear()

    def test_a_malformed_item_task_publishes_nothing(self):
        self.run_prepare()
        self.handoff(**{"pr-title.txt": "x"})
        self.common(ITEM_TASK='{"subject":"plane:ACME-8"}')
        self.assertEqual(work.verify(), 0)
        self.assertNotEqual(self.outputs.get("state"), "review")
        self.no_issue_touched()


# Stages' own tests run in tests/test_act_and_work.py, for a run of an issue; not here again.
for _name in dir(stages_tests.Stages):
    if _name.startswith("test_") and _name not in vars(SubjectStages):
        setattr(SubjectStages, _name, None)


class IssueRunsUnchanged(stages_tests.WorkBase):
    """A run of an issue sends, reads and writes what it did before this slice."""

    def test_inputs_carry_no_subject_and_no_round(self):
        self.env()
        with mock.patch("sys.stdout"):
            inputs = work.read_inputs(fx.cfg(), 2)
        self.assertNotIn("subject", inputs)
        self.assertEqual((inputs["issue"], inputs["branch"], inputs["round"]), (7, "agent/issue-7", 1))
        handed = work.handover_inputs(dict(inputs, prior=""), 2)
        self.assertNotIn("subject", handed)
        self.assertNotIn("round", handed)
        self.assertNotIn("round", work.WORK_INPUTS)
        self.assertIs(work.target_client(fx.cfg(), inputs, self.gh), self.gh, "the target client is the plain one")
        self.assertEqual(work.ticket_words(inputs), "app#7")
        self.assertEqual(work.ticket_label(inputs), "ISSUE #7")
        self.assertEqual(work.for_item("Issue #0 and issue #0", inputs), "Issue #0 and issue #0")

    def test_ledger_lines_are_byte_for_byte_as_before(self):
        self.assertEqual(markers.work_run_name("app", 7, "new", 1), "work app#7 new a1")
        self.assertNotIn("subject", markers.run_marker("start", "app", 7, EPOCH, "new", 1, run=5))
        self.assertNotIn("subject", grants.line("app", 7, EPOCH, "docs/x.md", 9, "asked"))
        self.assertNotIn("subject", markers.kept_marker("app", 7, 1, 9, 5, "a" * 64, SHA, SHA2, "b" * 64, [9], True))
        self.assertNotIn("subject", markers.review_marker("approve", "low", SHA, "app", 7, base=TIP, run=9))


if __name__ == "__main__":
    unittest.main()
