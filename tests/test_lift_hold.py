"""The engine's own hold comes off when a gated path was its only reason
(agentlib/lifthold.py; the owner, 2026-12-21). The cases are the nine pull
requests held on that day: eight for the path alone, one (control#4112) with
a workflow's part still to land. No network."""

import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, SHA, FakeGitHub

import act
from agentlib import controlpaths, lifthold, planner, readypatch
from agentlib.github import GitHubError
from test_approvals import BUSINESS, CLOSED as WHO_MAY_APPROVE, GATED, Hub, TIP, cfg, line

HELD = controlpaths.GATED_LABEL
WHO, CLOSED = WHO_MAY_APPROVE, "broker/broker.py"         # a person merges the first; two approvals the second, since 2026-12-24
PATCH = [{"path": ".github/workflows/schedule.yml", "protected": "a workflow, which no ghost changes", "why": "It fetches the file.", "tests": "The digest.",
          "diff": "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n", "lines": 2}]


def put_on(who=BOT, label=HELD, at="2026-11-26T08:00:00Z"):
    return fx.labeled(label, actor=who, at=at)


class WhyKept(unittest.TestCase):
    def kept(self, events=None, issue_labels=("agent-ready",), comments=(), files=(GATED,), unread="", patched=(), on_pull=(), **pull):
        return lifthold.why_kept({"user": {"login": BOT}, "body": "", **pull}, [put_on()] if events is None else events,
                                 None if issue_labels is None else set(issue_labels), on_pull, comments, None if files is None else list(files), unread, BOT, patched)

    def test_the_path_alone_lifts_it(self):
        for files in ((GATED,), (GATED, "docs/a.md", "tests/test_a.py")):
            self.assertEqual(self.kept(files=files), "")
        self.assertEqual(self.kept(events=[put_on(), put_on("alex", "agent-ready")]), "", "a person's other label")

    def test_a_person_who_ever_put_it_on_keeps_it(self):
        self.assertIn("a person", self.kept(events=[put_on("alex")]))
        self.assertIn("a person", self.kept(events=[put_on(), put_on("alex")]))
        self.assertIn("a person", self.kept(events=[put_on("alex"), put_on()]))
        self.assertIn("a person", self.kept(events=[put_on(), {**put_on(), "actor": None}]))
        self.assertIn("nothing says who", self.kept(events=[]))
        self.assertIn("its issue is held", self.kept(issue_labels=(HELD,)))
        self.assertIn("not the ghosts' own", self.kept(user={"login": "alex"}))

    def test_a_hold_from_after_the_rule_began_keeps_it(self):
        """From then on the engine puts it on for a ready patch or a closed file only, whether or not its receipt could be posted."""
        self.assertEqual(self.kept(events=[put_on(at="2026-12-23T23:59:59Z")]), "")
        for at in (lifthold.BEFORE, "2027-01-02T00:00:00Z", "", None, "?"):
            self.assertIn("another reason", self.kept(events=[put_on(), {**put_on(), "created_at": at}]), at)

    def test_a_hold_for_a_closed_file_comes_off_since_the_owner_opened_those_to_two_approvals(self):
        """2026-12-24. The engine put it on until then, whatever else the change holds."""
        for files in ((CLOSED,), (GATED, CLOSED)):
            for at in ("2026-12-24T18:00:00Z", "2026-12-26T23:59:59Z"):
                self.assertEqual(self.kept(files=files, events=[put_on(at=at)]), "", files)
            self.assertIn("another reason", self.kept(files=files, events=[put_on(at=lifthold.CLOSED_BEFORE)]))
            self.assertIn("a person", self.kept(files=files, events=[put_on("alex")]))
        self.assertIn("another reason", self.kept(events=[put_on(at="2026-12-24T18:00:00Z")]), "a gated one's hold of that day was for something else")

    def test_a_part_a_person_lands_keeps_it(self):
        said = fx.comment(readypatch.comment_text(PATCH, "agent/issue-7", 12), user=BOT)
        self.assertIn("ready patch", self.kept(comments=[said]))
        self.assertIn("ready patch", self.kept(patched=(".github/workflows/schedule.yml",)))
        self.assertIn("ready patch", self.kept(body="The change.\n\n" + readypatch.receipt_part(PATCH)))
        self.assertIn("ready patch", self.kept(comments=[fx.comment("Agent run (fix) for #7.\n\n" + readypatch.receipt_part(PATCH), user=BOT)]))
        self.assertEqual(lifthold.RECEIPT, readypatch.receipt_part(PATCH)[:len(lifthold.RECEIPT)])
        self.assertEqual(self.kept(comments=[fx.comment("A ready patch would help here.", user="alex")]), "")

    def test_a_patch_that_is_in_the_change_now_lifts_it(self):
        """The ghost's next run made that part itself, with the file opened for its ticket: until 2026-12-24 such a change waited for a person for good."""
        late = [put_on(at="2027-01-02T00:00:00Z")]
        part = [dict(PATCH[0], path="scripts/act.py", protected="a gated engine path")]
        said = fx.comment(readypatch.comment_text(part, "agent/issue-7", 12), user=BOT)
        receipt = fx.comment("Agent run (new) for #7.\n\n" + readypatch.receipt_part(part), user=BOT)
        self.assertTrue(said["body"].startswith(readypatch.OPENING))
        whole = {"files": (GATED, "scripts/act.py"), "events": late, "number": 12}
        self.assertEqual(self.kept(comments=[said, receipt], patched=("scripts/act.py",), **whole), "")
        self.assertIn("not in the change yet", self.kept(comments=[said], events=late, number=12))
        self.assertIn("not in the change yet", self.kept(comments=[said], **{**whole, "files": None}))
        self.assertIn("not in the change yet", self.kept(comments=[said], patched=("scripts/work.py",), **whole))
        self.assertIn("two approvals do not open", self.kept(comments=[said], patched=("scripts/act.py",), **{**whole, "files": (GATED, "scripts/act.py", WHO)}), "who may approve is still a person's to merge")
        self.assertIn("a person", self.kept(comments=[said], **{**whole, "events": [*late, put_on("alex")]}))

    def test_a_runs_own_words_never_lift_it(self):
        late = [put_on(at="2027-01-02T00:00:00Z")]
        part = [dict(PATCH[0], path=GATED)]
        for words in (readypatch.receipt_part(part), "A note. " + readypatch.comment_text(part, "agent/issue-7", 12)):
            self.assertIn("another reason", self.kept(body=words, events=late, number=12), "only the engine's own comment says what the hold was for")
        self.assertIn("another reason", self.kept(comments=[said := fx.comment(readypatch.comment_text(part, "agent/issue-7", 12), user=BOT)], events=late, number=12),
                      "nor does that comment alone: the ledger has to name the part too")
        self.assertEqual(self.kept(comments=[said], events=late, number=12, patched=(GATED,)), "")
        self.assertIn("ready patch", self.kept(body="Pull request #9 carries the rest.\n" + readypatch.receipt_part(PATCH), number=12))
        self.assertIn("ready patch", self.kept(body=lifthold.RECEIPT + " and no file named", number=12))
        other = fx.comment(readypatch.comment_text(PATCH, "agent/issue-7", 9), user=BOT)
        self.assertEqual(self.kept(comments=[other], number=12), "", "an earlier pull request's part, closed since")

    def test_a_description_that_begins_like_the_engines_comment_never_lifts_it(self):
        """work.py puts the ghost's own pr-body.md first in the pull request's text, and a comment on the pull request may quote it."""
        late = [put_on(at="2027-01-02T00:00:00Z")]
        exact = readypatch.comment_text([dict(PATCH[0], path=GATED)], "agent/issue-7", 12)
        self.assertTrue(exact.startswith(readypatch.OPENING))
        for where in ({"body": exact}, {"on_pull": [fx.comment(exact, user=BOT)]}):
            for ledger in ((), (GATED,)):
                self.assertIn("another reason", self.kept(events=late, number=12, patched=ledger, **where), (list(where), ledger))

    def test_a_description_that_names_another_pull_request_is_still_read(self):
        """Passed over as another pull request's, its receipt would go unread: the workflow it hands over is not in the change."""
        for opening in (readypatch.comment_text([dict(PATCH[0], path=GATED)], "agent/issue-7", 999), f"{readypatch.OPENING}\nPull request #999 carries the rest."):
            text = opening + "\n\n" + readypatch.receipt_part(PATCH)
            for where in ({"body": text}, {"on_pull": [fx.comment(text, user=BOT)]}):
                for events in (None, [put_on(at="2027-01-02T00:00:00Z")]):
                    self.assertIn("not in the change yet", self.kept(events=events, number=12, **where))

    def test_another_file_or_what_cannot_be_read_keeps_it(self):
        for files in ((WHO,), (GATED, WHO), (GATED, ".github/workflows/ci.yml"), (GATED, "AGENTS.md"), ("business.yml",), (GATED, "policy.yml"), ("docs/a.md",), (), None):
            self.assertTrue(self.kept(files=files), files)
        self.assertEqual(self.kept(files=None, unread="GitHub answered 502"), "GitHub answered 502")
        self.assertIn("could not be read", self.kept(issue_labels=None))
        self.assertIn("could not be read", self.kept(comments=None))
        self.assertIn("could not be read", self.kept(on_pull=None))


class Plan(unittest.TestCase):
    def plan(self, *lines, files=(GATED,), events=None, comments=(), issue_labels=("agent-ready",), checks=("success",), text=BUSINESS):
        gh = FakeGitHub()
        gh.add_repo("control")
        gh.add_issue("control", 7, labels=issue_labels)
        gh.items["control"][-1].setdefault("created_at", fx.ago(hours=5))
        gh.add_pull("control", 12, 7, labels=("agent", HELD))
        gh.pulls[("control", 12)]["labels"] = [{"name": "agent"}, {"name": HELD}]
        gh.checks[("control", SHA)] = [fx.check(conclusion=c) for c in checks]
        gh.events[("control", 12)] = [put_on()] if events is None else events
        gh.comment_map[("control", 7)] = list(comments)
        gh.run_ledger(fx.started("control", 7))
        gh.state_issue("Reviews", 2, list(lines))
        gh.tips["control"] = TIP
        gh.searches = {f"repos/acme/control/compare/{TIP}...{SHA}": {"status": "ahead", "files": [{"filename": f} for f in files]}}
        with mock.patch.object(planner._Planner, "merge_queue", lambda self, name: name == "control"):
            p = planner.build_plan(cfg(text), gh, NOW, 2)
        return [a["type"] for a in p["actions"] if a["type"] in ("lift_hold", "merge", "review")]

    def mine(self, **over):
        return line(issue=7, run=fx.work_run("control", 7), **over)

    def test_it_is_planned_and_nothing_merges_in_the_same_tick(self):
        self.assertEqual(self.plan(self.mine()), ["lift_hold"])
        self.assertEqual(self.plan(self.mine(writer="")), ["lift_hold"], "approved before lines named their writer: asked again once the hold is off")

    def test_it_is_not_planned(self):
        said = fx.comment(readypatch.comment_text(PATCH, "agent/issue-7", 12), user=BOT)
        for over in ({"events": [put_on("alex")]}, {"comments": [said]}, {"files": (GATED, WHO)}, {"issue_labels": ("agent-ready", HELD)},
                     {"text": BUSINESS.replace("gated_merge: two_approvals", "gated_merge: person")}):
            with self.subTest(over=list(over)):
                self.assertEqual(self.plan(self.mine(), **over), [])


class Lift(unittest.TestCase):
    def run_act(self, labels=("agent", HELD), events=None, comments=(), on_pull=(), text=BUSINESS, sha=SHA, **hub):
        gh = Hub(user=BOT, ref="agent/issue-7", issue=7, **hub)
        gh.add_issue("control", 7)
        gh.pulls[("control", 12)]["labels"] = [{"name": n} for n in labels]
        gh.events[("control", 12)] = [put_on()] if events is None else events
        gh.comment_map[("control", 7)] = list(comments)
        gh.comment_map[("control", 12)] = list(on_pull)
        act.Actor(cfg(text), gh, gh, "main").run({"actions": [{"type": "lift_hold", "repo": "control", "number": 12, "issue": 7, "sha": sha, "why": "the path alone"}]})
        return gh

    def test_it_takes_it_off_says_why_and_merges_nothing(self):
        gh = self.run_act()
        self.assertEqual([e[1:] for e in gh.did("remove_label")], [("control", 12, HELD)])
        self.assertEqual(gh.did("add_labels")[0][3], (controlpaths.TWO_LABEL,))
        self.assertIn("put the label back", gh.did("comment")[0][3])
        self.assertEqual(gh.did("merge"), [])

    def test_a_step_that_fails_leaves_the_hold_and_says_nothing(self):
        for step in ("add_labels", "remove_label", "gone"):
            with self.subTest(step=step):
                def refuse(this, *a, **k):
                    raise GitHubError(502, "POST", step, "down")
                with mock.patch.object(FakeGitHub, "remove_label", lambda *a, **k: False) if step == "gone" else mock.patch.object(FakeGitHub, step, refuse):
                    gh = self.run_act()
                self.assertEqual((gh.did("comment"), gh.did("remove_label")), ([], []))
                self.assertEqual(len(gh.did("add_labels")), 0 if step == "add_labels" else 1)
        self.assertEqual(len(self.run_act(labels=("agent", HELD, controlpaths.TWO_LABEL)).did("comment")), 1, "the next tick finishes it, and says it once")
        self.assertEqual(self.run_act(labels=("agent", controlpaths.TWO_LABEL)).did("comment"), [])

    def test_a_part_the_ledger_names_and_no_comment_does_keeps_it_in_act_too(self):
        gh = Hub(user=BOT, ref="agent/issue-7", issue=7)
        gh.add_issue("control", 7)
        gh.pulls[("control", 12)]["labels"] = [{"name": "agent"}, {"name": HELD}]
        gh.events[("control", 12)] = [put_on()]
        for patched, lifted in (([".github/workflows/schedule.yml"], 0), ([GATED], 1)):
            act.Actor(cfg(BUSINESS), gh, gh, "main").run({"actions": [{"type": "lift_hold", "repo": "control", "number": 12, "issue": 7, "sha": SHA,
                                                                       "why": "the path alone", "patched": patched}]})
            self.assertEqual(len(gh.did("remove_label")), lifted, patched)

    def test_it_reads_everything_again(self):
        said = fx.comment(readypatch.comment_text(PATCH, "agent/issue-7", 12), user=BOT)
        receipt = fx.comment("Agent run (fix) for #7.\n\n" + readypatch.receipt_part(PATCH), user=BOT)
        for over in ({"events": [put_on(), put_on("alex")]}, {"comments": [said]}, {"on_pull": [receipt]}, {"files": (GATED, WHO)}, {"labels": ("agent",)}, {"sha": "b" * 40},
                     {"text": BUSINESS.replace("gated_merge: two_approvals", "gated_merge: person")}):
            with self.subTest(over=list(over)):
                gh = self.run_act(**over)
                self.assertEqual((gh.did("remove_label"), gh.did("comment")), ([], []))


if __name__ == "__main__":
    unittest.main()
