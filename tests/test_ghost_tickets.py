"""Tickets the ghosts file (agentlib/ghosttickets.py; docs/tickets.md,
"Tickets from the ghosts"): a work run's author proposes them in
`tickets.json`, the verify job checks their shape and shows them to the
reviewer, who may strike any, the finish job writes the rest into the
Reviews ledger, and the tick decides and files each one, exactly once."""

import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, CONTROL, NOW, FakeGitHub

import act
import work
from agentlib import config, ghosts, ghosttickets, leadtickets, markers, planner, policy as policies, prompts, receipt, sessions, trackeritems, trackers, verdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TRACKER_BUSINESS = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    file_project: OPS
    projects:
      OPS:
        default_repo: ""
"""


def proposal(title="Parser drops the last line of a file", **over):
    entry = {"title": title, "why": "parse() stops one line early when a file has no newline at the end.", "kind": "fix", "repo": "app",
             "acceptance": "A file without a final newline parses all its lines; a test says so.", "size": 30, "evidence": "src/parser.py:41"}
    entry.update(over)
    return entry


def items(*entries):
    found, problems = ghosttickets.parse_file(json.dumps(list(entries)))
    assert not problems, problems
    return found


def request_line(entries, repo="app", issue=7, pr=40, run=None, source="author", user=ACTIONS_BOT, at=None):
    run = fx.work_run(repo, issue) if run is None else run
    return fx.comment(ghosttickets.request_comment(repo, issue, pr, run, source, entries), user=user, at=at or fx.ago(minutes=20))


def ghost_line(made_key, repo="app", issue=57, outcome="propose", rule="ghost.proposed", origin=("app", 7), depth=1, title="Something filed before",
               run=fx.TICK_RUN, at=None, user=ACTIONS_BOT):
    block = {"kind": "fix", "max_changed_lines": 30, "paths": [], "size": 30, "title": title, "source": "author", "ghost": "", "role": "", "session": "",
             "where": "github" if issue else ""}
    return fx.comment(ghosttickets.comment(made_key, repo, issue, outcome, rule, origin, depth, run, block, "a note"), user=user, at=at or fx.ago(hours=2))


class Shapes(unittest.TestCase):
    def test_the_authors_file_is_held_to_its_shape(self):
        good = proposal(paths=["src/parser.py", "tests/test_parser.py"])
        found, problems = ghosttickets.parse_file(json.dumps([good, proposal("x"), proposal(title="Parser drops the LAST line of a file")]))
        expected = {**good, "evidence": ["src/parser.py:41"], "goal": "", "module": "", "labels": [], "estimate": "", "parent": "", "blocked_by": [], "due": "",
                    "cycle": "", "assignee": ""}
        self.assertEqual(found, [expected])
        self.assertEqual(len(problems), 2, problems)
        self.assertEqual(ghosttickets.parse_file(json.dumps(["nope"]))[1], ["item 1: not an object"])
        self.assertTrue(any("same title" in p for p in problems))

    def test_at_most_three_and_nothing_from_a_file_of_another_shape(self):
        found, problems = ghosttickets.parse_file(json.dumps([proposal(f"A proposed ticket number {n}") for n in range(5)]))
        self.assertEqual(len(found), 3)
        self.assertIn("only the first 3 count", problems[0])
        for text, why in (("{}", "not a list"), ("not json", "not JSON"), ("[" + "1," * 20000 + "1]", "larger than")):
            found, problems = ghosttickets.parse_file(text)
            self.assertEqual(found, [])
            self.assertIn(why, problems[0])
        self.assertEqual(ghosttickets.parse_file(""), ([], []))

    def test_every_field_is_checked(self):
        bad = {
            "an unknown key": dict(proposal(), owner="bob"),
            "a missing key": {k: v for k, v in proposal().items() if k != "why"},
            "a title on two lines": proposal("Two lines\nof title text"),
            "a control character": proposal(why="bell\x07"),
            "a kind that is not a word": proposal(kind="Fix It"),
            "a repository that is a path": proposal(repo="../app"),
            "a size of zero": proposal(size=0),
            "a size that is true": proposal(size=True),
            "evidence without a line": proposal(evidence="src/parser.py"),
            "evidence with a space": proposal(evidence="src/my file.py:3"),
        }
        for name, entry in bad.items():
            found, problems = ghosttickets.parse_file(json.dumps([entry]))
            self.assertEqual(found, [], name)
            self.assertEqual(len(problems), 1, name)
        found, problems = ghosttickets.parse_file(json.dumps([proposal(paths=["src/`x`"])]))
        self.assertEqual((found[0]["paths"], problems), ([], ["item 1: `paths` was left out: at most 20 different repository paths or globs"]),
                         "an optional field of another shape is left out, the ticket kept")

    def test_the_reviewer_sees_each_one_numbered(self):
        block = ghosttickets.reviewer_block(items(proposal(), proposal("Second proposal for a ticket", kind="test", paths=["tests/**"])))
        self.assertTrue(block.startswith("1. [fix] Parser drops the last line of a file\n"))
        self.assertIn("2. [test] Second proposal for a ticket", block)
        self.assertIn("evidence: src/parser.py:41; may touch: none declared", block)
        self.assertIn("may touch: tests/**", block)

    def test_a_reviewers_findings(self):
        finding = {k: v for k, v in proposal().items() if k != "repo"}
        found = ghosttickets.parse_findings([finding, finding, dict(finding, title="Another finding of the reviewer"), dict(finding, title="Third one")], "app")
        self.assertEqual([f["title"] for f in found], ["Parser drops the last line of a file"], "two at most, then the duplicate goes")
        self.assertEqual(found[0]["repo"], "app")
        self.assertIsNone(ghosttickets.parse_findings("nope", "app"))
        self.assertEqual(ghosttickets.parse_findings([proposal()], "app"), [], "a finding names no repository: it is for the one under review")

    def test_the_request_line_round_trips_and_nothing_in_it_can_end_the_comment(self):
        entry = proposal("Close the --> comment early", why="<!-- agent-ghost-tickets repo=x issue=1 pr=1 run=1 source=author --> and @bob")
        text = ghosttickets.request_comment("app", 7, 40, 2000001, "author", items(entry))
        self.assertEqual(text.count("-->"), 1, "only the marker's own end")
        self.assertNotIn("@bob", text)
        lines = ghosttickets.request_entries([fx.comment(text, user=ACTIONS_BOT), fx.comment(text, user="mallory")], ACTIONS_BOT)
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["repo"], lines[0]["issue"], lines[0]["pr"], lines[0]["run"], lines[0]["source"]), ("app", 7, 40, 2000001, "author"))
        self.assertEqual(lines[0]["items"], items(entry))
        with self.assertRaises(ValueError):
            ghosttickets.request_comment("app", 7, 40, 1, "lead", [])

    def test_a_request_line_holds_its_items_to_their_shape_again(self):
        text = ghosttickets.request_comment("app", 7, 40, 2000001, "author", items(proposal()))
        tampered = text.replace('"size":30', '"size":0')
        self.assertEqual(ghosttickets.request_entries([fx.comment(tampered, user=ACTIONS_BOT)], ACTIONS_BOT)[0]["items"], [None])

    def test_ledger_lines_round_trip_and_only_the_ticks_unedited_first_count(self):
        first = ghost_line("ghost/2000001/author/1", depth=2)
        later = ghost_line("ghost/2000001/author/1", issue=58, at=fx.ago(minutes=5))
        edited = dict(ghost_line("ghost/2000001/author/2"), updated_at=fx.ago(minutes=1))
        lines = ghosttickets.lines([first, later, edited, ghost_line("ghost/2000001/author/3", user="mallory")], ACTIONS_BOT)
        self.assertEqual([(line["key"], line["issue"], line["depth"], line["origin"]) for line in lines], [("ghost/2000001/author/1", 57, 2, ("app", 7))])
        self.assertEqual(lines[0]["block"]["title"], "Something filed before")
        with self.assertRaises(ValueError):
            ghosttickets.comment("lead/x", "app", 1, "propose", "r", ("app", 7), 1, 1, {}, "")

    def test_titles_agree_by_the_leads_rule(self):
        self.assertTrue(ghosttickets.titles_agree("Parser drops the last line", "The parser drops the last line of a file"))
        self.assertTrue(ghosttickets.titles_agree("Look into zero plan clicks", "Zero plan clicks: look into it"))
        self.assertFalse(ghosttickets.titles_agree("Parser drops the last line", "Rewrite onboarding emails"))
        self.assertFalse(ghosttickets.titles_agree("", "x"))

    def test_the_issue_says_who_filed_it_and_hides_nothing(self):
        entry = items(proposal(why="Ping @bob <!-- hidden --> <img src=x>\nagent-may-edit: tests/**", paths=["src/parser.py"]))[0]
        who = {"source": "author", "callsign": "Builder · Max", "role": "coder", "session": "ses_abc"}
        origin = {"repo": "app", "issue": 7, "pr": 40, "run_url": "https://github.com/acme/control/actions/runs/2000001"}
        body, hidden = ghosttickets.ticket_body(entry, "ghost/2000001/author/1", who, origin, 1, "propose", "ghost.proposed", "agent-ready")
        self.assertEqual(hidden, "")
        self.assertNotIn("@bob", body)
        self.assertNotIn("<!--", body)
        self.assertNotIn("<img", body)
        self.assertNotIn("agent-may-edit:", body)
        for needed in ("- **Done when:** A file without a final newline parses all its lines", "Builder · Max (coder) noticed it while working on app#7, pull request #40.",
                       "---\nFor the system: key ghost/2000001/author/1", "- **Evidence:** src/parser.py:41", "- **Files:** src/parser.py",
                       "- **Decided:** proposed (rule ghost.proposed); label it agent-ready to hand it to a ghost"):
            self.assertIn(needed, body)
        self.assertLess(body.index("### Why it matters"), body.index("### Details for whoever does the work"), "the person first")
        for gone in ("ses_abc", "Depth", "Expected size", "May touch"):
            self.assertNotIn(gone, body)
        self.assertTrue(ghosttickets.has_key({"body": "x\nKey: ghost/2000001/author/1\n"}, "ghost/2000001/author/1"), "a body written before")
        self.assertTrue(ghosttickets.has_key({"body": body}, "ghost/2000001/author/1"))
        self.assertFalse(ghosttickets.has_key({"body": body}, "ghost/2000001/author/11"))
        reviewer = ghosttickets.filed_by({"source": "gate", "callsign": "Planner · Owen", "role": "reviewer"})
        self.assertEqual(reviewer, "Planner · Owen (reviewer, the gate reviewer)")
        self.assertEqual(ghosttickets.filed_by({"source": "author"}), "Builder", "never a nameless ghost: the role's job")

    def test_titles_are_plain_and_bodies_escaped_exactly_once(self):
        """docs/ticket-style.md: a title is plain text in GitHub and every
        tracker, never escaped; the tracker's text is plain (the broker
        escapes it once); an issue's Markdown escapes `<` once."""
        tricky = "Fix <b>bold</b> & \"quotes\" 'single' `code` \U0001F680 a > b"
        entry = items(proposal(title=tricky, why="Why: " + tricky + " <!-- x -->", acceptance="Done when " + tricky))[0]
        self.assertEqual(ghosttickets.ticket_title(entry), tricky)
        self.assertEqual(leadtickets.ticket_title({"title": tricky}), tricky)
        self.assertEqual(trackers.ticket_title({"name": tricky, "ref": "ABC-1"}), tricky.replace("`", "'") + " (ABC-1)")
        for title in (ghosttickets.ticket_title(items(proposal(title="Keep <!-- this --> visible"))[0]), prompts.title_line("Keep <!-- this --> visible")):
            self.assertNotIn("<!--", title)
            self.assertNotIn("&lt;", title)
        who = {"source": "author", "callsign": "Builder · Max", "role": "coder", "session": "ses_abc"}
        origin = {"repo": "app", "issue": 7, "pr": 40}
        text = ghosttickets.tracker_text(entry, "ghost/2000001/author/1", who, origin, 1)
        self.assertIn("Why: " + tricky.replace("`", "`"), text)
        self.assertNotIn("&lt;", text)
        self.assertNotIn("&amp;", text)
        self.assertNotIn("<!--", text)
        body, _hidden = ghosttickets.ticket_body(entry, "ghost/2000001/author/1", who, origin, 1, "propose", "ghost.proposed", "agent-ready")
        self.assertIn("Why: Fix &lt;b>bold&lt;/b> & \"quotes\" 'single' `code` \U0001F680 a > b", body)
        self.assertNotIn("&amp;lt;", body)

    def test_the_from_label(self):
        self.assertEqual(ghosttickets.from_label("app", 7), "from:app#7")
        self.assertEqual(ghosttickets.from_label("a" * 60, 7), "")


class Strikes(unittest.TestCase):
    def answer(self, **extra):
        data = json.loads(fx.answer(reviewed=fx.CHANGED))
        data.update(extra)
        return json.dumps(data)

    def test_a_reviewer_may_strike_proposed_tickets(self):
        result = verdict.evaluate(self.answer(strike_tickets=[2, 1, 2]), changed=fx.CHANGED)
        self.assertEqual((result["verdict"], result["struck"]), ("approve", [1, 2]))
        self.assertEqual(verdict.evaluate(self.answer(), changed=fx.CHANGED)["struck"], [])

    def test_a_strike_of_another_shape_voids_the_answer_and_no_other_key_is_taken(self):
        for value in ([0], [4], ["1"], [True], "1", list(range(1, 5))):
            self.assertEqual(verdict.evaluate(self.answer(strike_tickets=value), changed=fx.CHANGED)["verdict"], "unavailable", value)
        self.assertEqual(verdict.evaluate(self.answer(file_tickets=[1]), changed=fx.CHANGED)["verdict"], "unavailable")
        twice = self.answer(strike_tickets=[1])[:-1] + ', "strike_tickets": []}'
        self.assertEqual(verdict.evaluate(twice, changed=fx.CHANGED)["error"], "parse")

    def test_a_reviewer_may_name_findings_that_are_out_of_scope(self):
        finding = {k: v for k, v in proposal().items() if k != "repo"}
        bad = dict(finding, title="short")
        result = verdict.evaluate(self.answer(out_of_scope=[finding, bad, dict(finding, title="A second finding of the reviewer"), dict(finding, title="Third")]),
                                  changed=fx.CHANGED)
        self.assertEqual(result["verdict"], "approve")
        self.assertEqual([f["title"] for f in result["out_of_scope"]], ["Parser drops the last line of a file"], "two looked at, the short one left out")
        self.assertNotIn("repo", result["out_of_scope"][0])
        rejected = verdict.evaluate(fx.answer("request_changes", "medium", ["x"])[:-1] + f', "out_of_scope": {json.dumps([finding])}}}')
        self.assertEqual((rejected["verdict"], len(rejected["out_of_scope"])), ("request_changes", 1), "whatever the verdict")
        self.assertEqual(verdict.evaluate(self.answer(out_of_scope="look at the parser"), changed=fx.CHANGED)["verdict"], "unavailable")
        self.assertEqual(verdict.evaluate(self.answer(), changed=fx.CHANGED)["out_of_scope"], [])
        self.assertEqual([f["repo"] for f in ghosttickets.findings_for(result["out_of_scope"], "app")], ["app"])
        self.assertEqual(ghosttickets.findings_for("nope", "app"), [])

    def test_the_finish_job_files_only_what_no_reviewer_struck(self):
        text = json.dumps([proposal(f"Proposed ticket number {n}") for n in (1, 2, 3)])
        kept = work.filed_tickets(text, json.dumps({"struck": [2]}), [3])
        self.assertEqual([entry["title"] for entry in kept], ["Proposed ticket number 1"])
        self.assertEqual(work.filed_tickets(text, "", []), [], "a gate output that cannot be read strikes them all")
        self.assertEqual(work.filed_tickets(text, "not json", []), [])
        token = "ghp_" + "Ab12" * 9
        self.assertEqual(work.filed_tickets(json.dumps([proposal(why=f"use {token}")]), json.dumps({"struck": []}), []), [])

    def test_the_receipt_lists_what_will_be_filed(self):
        text = receipt.render({}, "", [], [], "fallback", tickets=["# Not a heading @bob", "Second ticket"])
        part = text.split("**Proposed as tickets**", 1)[1]
        self.assertIn("- \\# Not a heading", part)
        self.assertNotIn("@bob", part)
        self.assertNotIn("Proposed as tickets", receipt.render({}, "", [], [], "fallback"))

    def test_a_ci_workflow_change_is_known_by_its_paths(self):
        """A ticket every one of whose declared paths is a workflow."""
        workflow = proposal("Run the phone spec in CI", kind="ci-fix", paths=[".github/workflows/ci.yml", ".github/workflows/e2e.yml"])
        self.assertTrue(ghosttickets.workflow_change(workflow))
        for other in (proposal(), proposal(paths=["src/parser.py"]), proposal(paths=[".github/workflows/ci.yml", "src/x.py"]),
                      proposal(paths=[".github/dependabot.yml"])):
            self.assertFalse(ghosttickets.workflow_change(other), other.get("paths"))
        self.assertEqual(ghosttickets.receipt_title(workflow), "Run the phone spec in CI (a CI workflow change: agents may not edit workflows, so it is for a person)")
        self.assertEqual(ghosttickets.receipt_title(proposal()), "Parser drops the last line of a file")

    def test_a_turned_down_change_still_writes_down_its_ci_workflow_change(self):
        """Without a publication only a workflow change the reviewers
        saw and turned the change down with is written down; with one, all.
        Never when the reviewer could not answer or the checks refused first."""
        workflow = proposal("Run the phone spec in CI", kind="ci-fix", paths=[".github/workflows/ci.yml"])
        text = json.dumps([proposal(), workflow])
        none_struck = json.dumps({"struck": []})
        self.assertEqual([e["title"] for e in work.tickets_to_write(text, none_struck, [], True, "approved")],
                         ["Parser drops the last line of a file", "Run the phone spec in CI"])
        self.assertEqual([e["title"] for e in work.tickets_to_write(text, none_struck, [], False, "rejected")], ["Run the phone spec in CI"])
        for final in ("unavailable", "", "approved"):
            self.assertEqual(work.tickets_to_write(text, none_struck, [], False, final), [], final)
        self.assertEqual(work.tickets_to_write(text, json.dumps({"struck": [2]}), [], False, "rejected"), [], "a struck one is never filed")
        self.assertEqual(work.tickets_to_write(text, none_struck, [2], False, "rejected"), [], "nor one the second reviewer struck")

    def test_an_unpublished_runs_receipt_lists_its_ci_workflow_change(self):
        text = receipt.render({}, "", [["gate", "failed", "x"]], [], "fallback", full=False, tickets=["Run the phone spec in CI (a CI workflow change)"])
        self.assertIn("_Nothing was published", text)
        self.assertIn("**Proposed as tickets**", text)
        self.assertIn("- Run the phone spec in CI", text)
        self.assertNotIn("Proposed as tickets", receipt.render({}, "", [["gate", "failed", "x"]], [], "fallback", full=False))


class Planning(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.repos[-1]["id"] = 101
        self.gh.add_repo("site", public=True)
        self.run = fx.work_run("app", 7)

    def plan(self, cfg_=None, reg=None):
        return planner.build_plan(cfg_ or fx.cfg(), self.gh, NOW, 2, (), ghosts=reg)

    def reviews(self, *comments):
        self.gh.state_issue("Reviews", 4, comments)

    def filed(self, p):
        return [a for a in p["actions"] if a["type"] == "file_ghost_ticket"]

    def test_a_published_runs_tickets_are_filed_for_a_person(self):
        self.reviews(request_line(items(proposal(), proposal("A missing test for the empty file case", kind="test"))))
        p = self.plan()
        first, second = self.filed(p)
        self.assertEqual((first["key"], first["repo"], first["issue"], first["outcome"], first["rule"], first["where"], first["depth"]),
                         (f"ghost/{self.run}/author/1", "app", 0, "propose", "ghost.proposed", "github", 1))
        self.assertEqual(first["origin"], {"repo": "app", "issue": 7, "pr": 40, "run": self.run})
        self.assertEqual(second["item"]["kind"], "test")
        self.assertEqual(p["write_repos"], ["app"], "a GitHub issue needs the write token for its repository")

    def test_a_key_already_written_down_is_not_decided_again(self):
        self.reviews(request_line(items(proposal())))
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/{self.run}/author/1")])
        self.assertEqual(self.filed(self.plan()), [])

    def test_a_line_of_a_run_for_other_work_or_by_someone_else_counts_for_nothing(self):
        other = fx.work_run("app", 8)
        self.reviews(request_line(items(proposal()), run=other), request_line(items(proposal()), user="mallory"))
        p = self.plan()
        self.assertEqual(self.filed(p), [])
        self.assertTrue(any("not a run for that work" in note for note in p["ghost_notes"]))

    def test_a_reviewers_findings_may_come_from_a_review_run_an_authors_never(self):
        review = fx.review_run("app", 40, fx.SHA)
        self.reviews(request_line(items(proposal()), run=review, source="gate"),
                     request_line(items(proposal("An author's ticket from a review run")), run=review, source="author"))
        (found,) = self.filed(self.plan())
        self.assertEqual(found["key"], f"ghost/{review}/gate/1")

    def test_never_where_agents_do_not_work_or_in_a_public_repository(self):
        self.reviews(request_line(items(proposal(repo="elsewhere"), proposal("A ticket for the public site", repo="site"))))
        rules = [(a["repo"], a["outcome"], a["rule"], a["issue"]) for a in self.filed(self.plan())]
        self.assertEqual(rules, [("elsewhere", "never", "repo-not-in-scope", 0), ("site", "never", "repo-public", 0)])

    def test_a_duplicate_of_an_open_ticket_is_not_filed(self):
        self.gh.add_issue("app", 12, labels=())
        self.gh.items["app"][-1]["title"] = "The parser drops the last line of a file"
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", title="Missing test for the empty file case", origin=("app", 3))])
        self.reviews(request_line(items(proposal(), proposal("Missing test for the empty file case"), proposal("Something new and different"))))
        rules = [(a["outcome"], a["rule"]) for a in self.filed(self.plan())]
        self.assertEqual(rules, [("never", "duplicate"), ("never", "duplicate"), ("propose", "ghost.proposed")])

    def test_one_alarm_is_never_another_s_duplicate(self):
        """2026-12-12 to 12-17: 61 of the lab's 63 alarms were "duplicates" of whichever alarm had a ticket."""
        alarm = "Fix what the alert {} points at".format
        self.gh.add_issue("app", 12, labels=())
        self.gh.items["app"][-1]["title"] = alarm("PodLogsFailing")
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", title=alarm("KubePodNotReady"), origin=("app", 3))])
        self.reviews(request_line(items(proposal(alarm("PodLogsFailing")), proposal(alarm("KubePodNotReady")), proposal(alarm("LokiStoresNothing")))))
        rules = [(a["outcome"], a["rule"]) for a in self.filed(self.plan())]
        self.assertEqual(rules, [("never", "duplicate"), ("never", "duplicate"), ("propose", "ghost.proposed")])
        self.assertTrue(ghosttickets.titles_agree(alarm("LokiStoresNothing"), alarm("lokistoresnothing")))
        self.assertFalse(ghosttickets.titles_agree(alarm("KubePodNotReady"), alarm("KubePodCrashLooping")))

    def test_two_jobs_of_one_alarm_are_two_tickets(self):
        """The broker names the job since 2026-12-18 (broker/labalerts.py): KubeJobFailed for a
        backup and for a report are two failures, not one ticket and its duplicate."""
        alarm = "Fix what the alert KubeJobFailed points at"
        self.assertFalse(ghosttickets.titles_agree(f"{alarm}: db-backup", f"{alarm}: report"))
        self.assertFalse(ghosttickets.titles_agree(f"{alarm}: db-backup", alarm))
        self.assertTrue(ghosttickets.titles_agree(f"{alarm}: db-backup", f"{alarm}: db-backup"))
        self.assertFalse(ghosttickets.titles_agree(f"{alarm}: db-backup", "Fix what the alert BackupMissing points at: db-backup"))

    def test_the_brokers_workload_titles_are_alarms_too(self):
        """Since 2026-12-22 the broker names the alert, the workload and the namespace
        ("Fix KubeJobFailed: db-backup in gateway"): another workload or namespace is
        another alarm, never a duplicate by the rule of words."""
        agree = ghosttickets.titles_agree
        self.assertEqual(ghosttickets.alert_of("Fix ArgoCDAppStuck: app litellm in litellm"), "argocdappstuck: app litellm in litellm")
        self.assertEqual(ghosttickets.alert_of("Fix CIQueueStuck in arc-runners"), "ciqueuestuck in arc-runners")
        self.assertEqual(ghosttickets.alert_of("Fix the parser's last line"), "")
        self.assertFalse(agree("Fix ArgoCDAppStuck: app litellm in litellm", "Fix ArgoCDAppStuck: app brodec in brodec"))
        self.assertFalse(agree("Fix BackupFailedTwice: db-backup in gateway", "Fix BackupFailedTwice: db-backup in other"))
        self.assertTrue(agree("Fix BackupFailedTwice: db-backup in gateway", "Fix BackupFailedTwice: db-backup in gateway"))
        self.assertFalse(agree("Fix BackupFailedTwice: db-backup in gateway", "Fix what the alert BackupFailedTwice points at: db-backup"))

    def test_an_alarm_that_fires_again_after_a_day_is_filed_again(self):
        title = "Fix what the alert LokiStoresNothing points at"
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", title=title, origin=("app", 3), at=NOW - timedelta(days=2))])
        self.reviews(request_line(items(proposal(title))))
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.filed(self.plan())], [("propose", "ghost.proposed")])

    def test_past_three_of_one_origin_and_past_ten_a_day_none_is_dropped(self):
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/1/author/{n}", issue=50 + n, title=f"Earlier ticket {n} of app seven") for n in (1, 2)])
        self.reviews(request_line(items(proposal(), proposal("Another new thing to look at"))))
        rules = [a["rule"] for a in self.filed(self.plan())]
        self.assertEqual(rules, ["ghost.proposed", "ghost.proposed"], "both are filed; neither was going to start")
        lines = [ghost_line(f"ghost/{n}/author/1", issue=60 + n, origin=("app", 100 + n), title=f"Unrelated earlier {n} words") for n in range(10)]
        self.gh.state_issue("Ghost tickets", 9, lines)
        p = self.plan()
        self.assertEqual(self.filed(p), [], "they wait for a tick with room; no line says never")
        self.assertEqual(len([note for note in p["ghost_notes"] if "(ghost.per_day)" in note]), 2)

    def test_the_depth_of_a_chain(self):
        # app#7 is itself a ticket a ghost filed (depth 1): what a run on it files is depth 2.
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", issue=7, origin=("app", 3), title="Origin of the chain here")])
        self.reviews(request_line(items(proposal())))
        self.assertEqual(self.filed(self.plan())[0]["depth"], 2)

    def test_an_issue_an_earlier_tick_filed_and_did_not_write_down_is_taken_up(self):
        self.reviews(request_line(items(proposal())))
        self.gh.add_issue("app", 31, labels=("agent-filed",), user=BOT)
        self.gh.items["app"][-1].update(title="Unrelated words entirely", body=f"why\n\n---\nKey: ghost/{self.run}/author/1\nKind: fix.")
        (found,) = self.filed(self.plan())
        self.assertEqual((found["issue"], found["outcome"]), (31, "propose"))

    def test_with_a_tracker_they_go_to_the_tracker(self):
        self.reviews(request_line(items(proposal(), proposal("A ticket for the public site", repo="site"))))
        first, second = self.filed(self.plan(config.parse(TRACKER_BUSINESS)))
        self.assertEqual((first["where"], second["where"], second["outcome"]), ("plane", "plane", "propose"), "the tracker is the company's own place")
        tracked = first["tracked"]
        self.assertEqual((tracked["key"], tracked["project"], tracked["labels"]), (f"ghost/{self.run}/author/1", "OPS", []))
        self.assertEqual(tracked["link"], {"title": "app#40", "url": "https://github.com/acme/app/pull/40"})
        self.assertIn("Who raised it\nBuilder noticed it while working on app#7, pull request #40.", tracked["text"])
        self.assertTrue(tracked["text"].endswith(f"For the system: key ghost/{self.run}/author/1"))
        self.assertNotIn("Depth", tracked["text"])
        self.assertEqual(self.plan(config.parse(TRACKER_BUSINESS))["write_repos"], [])
        self.assertNotIn("doc", tracked, "a broker that does not say it renders documents gets plain text only")

    def test_below_the_standard_it_is_refused_when_the_business_enforces_it(self):
        """docs/ticket-style.md: still below it after the rewrite pass, a
        ghost's ticket is `never`, rule `style`, the reason in the notes; a
        business that does not enforce it files it with the note."""
        import dataclasses
        self.reviews(request_line(items(proposal())))
        p = planner.build_plan(dataclasses.replace(fx.cfg(), ticket_style_enforce=True), self.gh, NOW, 2, ())
        (found,) = self.filed(p)
        self.assertEqual((found["outcome"], found["rule"]), ("never", "style"))
        self.assertTrue(any("below the ticket standard" in n for n in p["ghost_notes"]))
        (filed,) = self.filed(self.plan())
        self.assertEqual(filed["outcome"], "propose")

    def test_a_broker_that_renders_documents_gets_the_tickets_document(self):
        """docs/ticket-style.md: the person-facing sections, the details; the
        broker writes the markup and the key."""
        self.reviews(request_line(items(proposal(what="The parser drops the last line of a file that has no final newline.",
                                                 if_accepted="A ghost fixes the parser and adds a test for it.",
                                                 if_declined="Files without a final newline keep losing their last line.",
                                                 risk="Small: about 30 lines, low risk."))))
        p = planner.build_plan(config.parse(TRACKER_BUSINESS), self.gh, NOW, 2, (), tickets={"plane": {"schema": 1, "projects": [], "renders": ["doc"]}})
        (first,) = self.filed(p)
        doc = first["tracked"]["doc"]
        self.assertEqual([s["heading"] for s in doc["sections"]],
                         ["What this is", "Why it matters", "If you accept", "If you decline", "Size and risk", "Who raised it"])
        self.assertEqual([d["label"] for d in doc["details"]][:2], ["Evidence", "Done when"])
        self.assertNotIn("footer", doc, "the broker writes the key")
        line = trackeritems.comment("plane", "ghost", 1, first["tracked"], "x")
        self.assertEqual(trackeritems.lines([{"user": {"login": ACTIONS_BOT}, "created_at": "2026-11-30T10:00:00Z", "updated_at": "2026-11-30T10:00:00Z",
                                             "body": line}], ACTIONS_BOT)[0]["item"], first["tracked"], "the ledger keeps it whole")

    def test_a_key_in_the_tracker_ledger_is_not_decided_again(self):
        self.reviews(request_line(items(proposal())))
        made = trackeritems.item(f"ghost/{self.run}/author/1", "OPS", "t t t t t t", "")
        self.gh.state_issue("Tracker", 8, [fx.comment(trackeritems.comment("plane", "ghost", fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(hours=1))])
        self.assertEqual(self.filed(self.plan(config.parse(TRACKER_BUSINESS))), [])

    def test_a_held_proposal_that_started_tells_its_tracker_item(self):
        made = f"ghost/{self.run}/author/1"
        tracked = trackeritems.item(made, "OPS", "Parser drops the last line of a file", "")
        self.gh.state_issue("Tracker", 8, [fx.comment(trackeritems.comment("plane", "ghost", fx.TICK_RUN, tracked, "n"), user=ACTIONS_BOT, at=fx.ago(hours=3))])
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(made, issue=0, outcome="propose", rule="autostart-off", at=fx.ago(hours=3)),
                                                 ghost_line(made, issue=61, outcome="start", rule="switch-on.start_alone.fix", at=fx.ago(hours=1))])
        p = self.plan(config.parse(TRACKER_BUSINESS))
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("started/")]
        self.assertEqual((update["item"], update["project"], update["key"], update["state"]), (f"key:{made}", "OPS", "started/app/61", "group:started"))
        self.assertEqual(update["text"], "Started by the system: https://github.com/acme/app/issues/61")

    def test_who_filed_it_comes_from_the_ticks_own_data(self):
        base = ghosts.load(ROOT)
        reg = ghosts.Registry({"identity_version": base.identity_version, "ghosts": base.ghosts}, config.parse_ghosts("", base.ghosts))
        coder = sorted(g for g, e in base.ghosts.items() if "coder" in e["roles"])[0]
        self.gh.run_ledger(fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "d" * 32, run=fx.TICK_RUN,
                                                         ghost={"id": coder, "assigned_by": "registry"}) + "\nnote", user=ACTIONS_BOT, at=fx.ago(hours=3)))
        self.reviews(request_line(items(proposal())))
        (found,) = self.filed(self.plan(reg=reg))
        self.assertEqual(found["who"], {"source": "author", "ghost": coder, "callsign": base.callsign(coder), "role": base.ghosts[coder]["role"],
                                        "session": ghosts.session_ref(ghosts.tenant_slug(fx.cfg().business), "github:101#7")})

    def test_old_requests_are_left_alone(self):
        self.reviews(request_line(items(proposal()), at=markers.iso(NOW - timedelta(days=planner.GHOST_REQUEST_DAYS + 1))))
        self.assertEqual(self.filed(self.plan()), [])


class Acting(unittest.TestCase):
    def setUp(self):
        self.gh, self.control = FakeGitHub(), FakeGitHub()
        self.entry = items(proposal())[0]

    def action(self, **over):
        a = {"type": "file_ghost_ticket", "key": "ghost/2000001/author/1", "repo": "app", "issue": 0, "item": self.entry, "outcome": "propose",
             "rule": "ghost.proposed", "origin": {"repo": "app", "issue": 7, "pr": 40, "run": 2000001}, "depth": 1,
             "who": {"source": "author", "ghost": "builder", "callsign": "Builder · Max", "role": "coder", "session": "ses_x"}, "where": "github",
             "max_changed_lines": 30, "why": "a ghost proposed it"}
        a.update(over)
        return a

    def act(self, *actions, cfg_=None):
        actor = act.Actor(cfg_ or fx.cfg(), self.gh, self.control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": list(actions)})
        return actor

    def ledger(self):
        comments = [fx.comment(entry[3], user=ACTIONS_BOT) for entry in self.control.did("comment")]
        return ghosttickets.lines(comments, ACTIONS_BOT)

    def test_a_splits_waiting_part_is_filed_in_a_public_repository_too(self):
        """A part of a split that waits (a proposal) is an issue there, without the start
        label and its text held to the private terms; any other proposal is never filed in public."""
        split = {"source": "split", "ghost": "", "callsign": "", "role": "", "session": "", "narrow": False}
        actor = self.act(self.action(public=True, who=split, key="ghost/2000001/split/2"))
        self.assertEqual(actor.failed, 0, actor.results)
        ((_, repo, _title, _body, labels, _),) = [entry for entry in self.gh.log if entry[0] == "create_issue"]
        self.assertEqual((repo, labels), ("app", ("agent-filed",)))
        self.gh.log.clear()
        self.act(self.action(public=True, key="ghost/2000001/author/2"))
        self.assertEqual([e for e in self.gh.log if e[0] == "create_issue"], [], "an author's proposal is never filed in public")

    def test_the_issue_first_without_the_start_label_then_the_line(self):
        actor = self.act(self.action())
        self.assertEqual(actor.failed, 0, actor.results)
        ((_, repo, title, body, labels, _),) = [entry for entry in self.gh.log if entry[0] == "create_issue"]
        self.assertEqual((repo, title, labels), ("app", "Parser drops the last line of a file", ("agent-filed", "from:app#7")))
        self.assertNotIn("agent-ready", labels)
        self.assertIn("### Who raised it\n\nBuilder · Max (coder) noticed it while working on app#7, pull request #40.", body)
        self.assertNotIn("ses_x", body, "the session is the ledger's, never the text's")
        self.assertEqual(self.gh.did("add_labels"), [])
        (line,) = self.ledger()
        self.assertEqual((line["key"], line["outcome"], line["origin"], line["depth"]), ("ghost/2000001/author/1", "propose", ("app", 7), 1))
        self.assertGreater(line["issue"], 0)
        self.assertEqual((line["block"]["ghost"], line["block"]["role"], line["block"]["where"]), ("builder", "coder", "github"))

    def test_the_issue_gets_the_repositorys_labels_and_milestone(self):
        self.gh.labels_of = {"app": ["Engine", "agent-ready"]}
        self.gh.milestones_of = {"app": [{"number": 9, "title": "Later", "due_on": "2027-03-01T00:00:00Z"},
                                         {"number": 4, "title": "Soon", "due_on": "2026-12-20T00:00:00Z"}]}
        self.entry = dict(self.entry, labels=["engine", "agent-ready", "gone"], cycle="next", module="")
        with mock.patch.object(act.runtime, "now", lambda: NOW):
            actor = self.act(self.action())
        self.assertEqual(actor.failed, 0, actor.results)
        ((_, _repo, _title, _body, labels, _),) = [entry for entry in self.gh.log if entry[0] == "create_issue"]
        self.assertEqual(labels, ("agent-filed", "from:app#7", "Engine"), "the repository's spelling; never a start label; never made")
        self.assertEqual([entry[3] for entry in self.gh.log if entry[0] == "milestone"], [9], "next: the one due after the soonest")
        self.entry = dict(self.entry, labels=[], cycle="", module="soon")
        with mock.patch.object(act.runtime, "now", lambda: NOW):
            self.act(self.action(key="ghost/2000001/author/2"))
        self.assertEqual([entry[3] for entry in self.gh.log if entry[0] == "milestone"], [9, 4], "a milestone by its title")

    def test_a_ci_workflow_change_is_linked_from_the_work_it_came_from(self):
        """The pull request it came from (or the issue, when nothing
        was published) names the filed ticket; any other ticket adds nothing."""
        workflow = items(proposal("Run the phone spec in CI", kind="ci-fix", paths=[".github/workflows/ci.yml"]))[0]
        actor = self.act(self.action(item=workflow))
        self.assertEqual(actor.failed, 0, actor.results)
        ((_, repo, on, body),) = self.gh.did("comment")
        self.assertEqual((repo, on), ("app", 40))
        self.assertRegex(body, r"filed for a person: #\d+\. Agents may not edit workflows")
        self.gh = FakeGitHub()
        self.act(self.action(item=workflow, origin={"repo": "app", "issue": 7, "pr": 0, "run": 2000001}))
        self.assertEqual([entry[2] for entry in self.gh.did("comment")], [7], "no pull request: on the issue")
        self.gh = FakeGitHub()
        self.act(self.action())
        self.assertEqual(self.gh.did("comment"), [])

    def test_an_issue_an_earlier_tick_filed_is_not_filed_again(self):
        self.act(self.action(issue=31))
        self.assertEqual([entry for entry in self.gh.log if entry[0] == "create_issue"], [])
        self.assertEqual(self.ledger()[0]["issue"], 31)

    def test_never_writes_the_line_only(self):
        self.act(self.action(outcome="never", rule="duplicate", where=""))
        self.assertEqual(self.gh.log, [])
        (line,) = self.ledger()
        self.assertEqual((line["outcome"], line["rule"], line["issue"]), ("never", "duplicate", 0))

    def test_a_ticket_github_will_not_file_is_written_down_as_never(self):
        self.gh.fail["create_issue"] = fx.GitHubError(410, "POST", "x", "issues are off")
        actor = self.act(self.action())
        (line,) = self.ledger()
        self.assertEqual((line["outcome"], line["rule"]), ("never", "cannot-file"))
        self.assertEqual(actor.failed, 1)

    def test_for_the_tracker_the_tracker_line_first_then_the_ghost_line(self):
        cfg_ = config.parse(TRACKER_BUSINESS)
        tracked = trackeritems.item("ghost/2000001/author/1", "OPS", "Parser drops the last line of a file", "text", [], "",
                                    {"title": "app#40", "url": "https://github.com/acme/app/pull/40"})
        actor = self.act(self.action(where="plane", tracked=tracked), cfg_=cfg_)
        self.assertEqual(actor.failed, 0, actor.results)
        bodies = [entry[3] for entry in self.control.did("comment")]
        self.assertTrue(bodies[0].startswith("<!-- agent-tracker-item key=ghost/2000001/author/1 kind=plane source=ghost"))
        self.assertTrue(bodies[1].startswith("<!-- agent-ghost-ticket key=ghost/2000001/author/1"))
        self.assertEqual(actor.tracker_creates, [{"kind": "plane", "item": tracked}])
        self.assertEqual(self.gh.log, [], "nothing in the target repository")



POLICY = """
lead:
  owner: alice
  review_by: "2099-01-01"
start_alone:
  kinds: [fix, test, docs, chore, ci-fix, research]
  provenance: [owner_verified, ghost_filed]
  exclude_repos: [held]
always_ask:
  kinds: [feature-large, migration, follow-up]
"""


class Policy(unittest.TestCase):
    def test_the_ghost_guards_have_defaults_and_ranges(self):
        loaded = policies.parse(POLICY)
        self.assertEqual({k: loaded.ghost_limit(k) for k in policies.GHOST_DEFAULTS}, policies.GHOST_DEFAULTS)
        changed = policies.parse(POLICY + "ghost_filed:\n  max_depth: 1\n  starts_per_day: 0\n")
        self.assertEqual((changed.ghost_limit("max_depth"), changed.ghost_limit("starts_per_day"), changed.ghost_limit("per_origin")), (1, 0, 3))
        for bad in ("ghost_filed:\n  max_depth: 0\n", "ghost_filed:\n  max_depth: 9\n", "ghost_filed:\n  per_day: true\n", "ghost_filed:\n  depth: 2\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                policies.parse(POLICY + bad)

    def request(self, kind="fix", size=30, provenance=policies.GHOST_FILED, paths=("src/parser.py",)):
        entry = items(proposal(kind=kind, size=size, paths=list(paths)))[0]
        made = ghosttickets.as_request(entry, "ghost/1/author/1", ("app", 7), "acme", markers.iso(NOW))
        made["source"]["provenance"] = provenance
        return made

    def check(self, request, **over):
        counters = dict(autostart=True, today=NOW.date(), repo_in_scope=True, repo_has_checks=True, repo_private=True)
        counters.update(over)
        return policies.check(request, fx.cfg(), policies.parse(POLICY), policies.Counters(**counters))

    def test_a_ghosts_small_follow_up_may_start_the_leads_always_asks(self):
        self.assertEqual(self.check(self.request("follow-up", 80)), ("start", "start_alone.follow-up"))
        self.assertEqual(self.check(self.request("follow-up", 101)), ("propose", "ghost.follow-up-size"))
        self.assertEqual(self.check(self.request("follow-up", 10, "owner_verified")), ("propose", "always_ask.follow-up"))
        self.assertEqual(self.check(self.request("migration")), ("propose", "always_ask.migration"))

    def test_every_line_the_leads_tickets_meet_holds(self):
        self.assertEqual(self.check(self.request()), ("start", "start_alone.fix"))
        self.assertEqual(self.check(self.request(paths=())), ("propose", "no-paths"))
        self.assertEqual(self.check(self.request(paths=("*.py",))), ("propose", "paths-too-wide"))
        self.assertEqual(self.check(self.request(size=500)), ("propose", "size"))
        self.assertEqual(self.check(self.request(), autostart=False), ("propose", "autostart-off"))
        self.assertEqual(self.check(self.request(), repo_has_checks=False), ("propose", "repo-has-no-checks"))
        self.assertEqual(self.check(self.request(), open=3), ("propose", "limit.open_at_once"))


class Starting(unittest.TestCase):
    setUp_planning, reviews, filed = Planning.setUp, Planning.reviews, Planning.filed

    def setUp(self):
        self.setUp_planning()
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        self.policy = policies.parse(POLICY)

    def plan(self, cfg_=None, reg=None, policy=None, autostart=True):
        return planner.build_plan(cfg_ or fx.cfg(), self.gh, NOW, 2, (), ghosts=reg,
                                  ghost_policy={"policy": self.policy if policy is None else policy, "autostart": autostart})

    def small(self, title="Parser drops the last line of a file", **over):
        return proposal(title, paths=["src/parser.py", "tests/test_parser.py"], **over)

    def test_a_proposal_held_only_by_the_switch_starts_when_it_is_on(self):
        self.reviews(request_line(items(self.small(), self.small("A second small fix for the parser here"))))
        made = f"ghost/{self.run}/author/1"
        held = ghost_line(made, issue=0, outcome="propose", rule="autostart-off", title="Parser drops the last line of a file")
        other = ghost_line(f"ghost/{self.run}/author/2", issue=0, outcome="propose", rule="no-paths", title="A second small fix for the parser here")
        self.gh.state_issue("Ghost tickets", 9, [held, other])
        (found,) = self.filed(self.plan())
        self.assertEqual((found["key"], found["outcome"], found["rule"], found["where"], found["issue"]), (made, "start", "switch-on.start_alone.fix", "github", 0))
        self.assertEqual(self.filed(self.plan(autostart=False)), [], "with the switch off it stays a proposal")

    def test_a_ticket_naming_a_file_the_default_branch_lacks_never_starts_by_itself(self):
        """Rule 3 of the stopped tickets (1 Dec 2026)."""
        self.reviews(request_line(items(self.small())))
        self.gh.trees = {"app": ["src/other.py"]}                                     # the default branch has no src/parser.py
        (found,) = [a for a in self.plan()["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual((found["outcome"], found["rule"]), ("propose", "ghost.not-on-default"))
        self.gh.trees = {"app": ["src/parser.py", "tests/test_parser.py"]}
        (found,) = [a for a in self.plan()["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual(found["outcome"], "start")

    def test_a_part_of_a_split_may_name_a_file_it_makes(self):
        """ticket 7559: the size check held it to the default branch when it was cut."""
        import test_sizecheck as ts
        self.gh.trees = {"app": ["src/other.py"]}
        self.gh.state_issue("Split", 11, [ts.split_line(made=f"size/app/7/{ts.EPOCH}", at=fx.ago(minutes=20))])
        self.reviews(request_line(items(self.small()), pr=0, run=fx.TICK_RUN, source="split", at=fx.ago(minutes=19)))
        (found,) = [a for a in self.plan(policy=policies.parse(POLICY + ts.SPLIT.format(per_tick=2, per_day=6)))["actions"] if a["type"] == "file_ghost_ticket"]
        self.assertEqual(found["key"], f"ghost/{fx.TICK_RUN}/split/1")
        self.assertNotEqual(found["rule"], "ghost.not-on-default")

    def test_held_proposals_stay_within_the_daily_start_cap(self):
        lines = [ghost_line(f"ghost/{n}/author/1", issue=60 + n, outcome="start", rule="start_alone.fix", origin=("app", 100 + n),
                            title=f"Unrelated earlier {n} words") for n in range(3)]
        lines.append(ghost_line(f"ghost/{self.run}/author/1", issue=0, outcome="propose", rule="autostart-off", title="Parser drops the last line of a file"))
        self.gh.state_issue("Ghost tickets", 9, lines)
        self.reviews(request_line(items(self.small())))
        p = self.plan()
        self.assertEqual(self.filed(p), [])
        self.assertTrue(any("it waits for the window (ghost.starts_per_day)" in note for note in p["ghost_notes"]), p["ghost_notes"])

    def test_a_proposal_held_by_a_cap_starts_when_the_window_frees(self):
        self.reviews(request_line(items(self.small())))
        made = f"ghost/{self.run}/author/1"
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(made, issue=0, outcome="propose", rule="ghost.starts_per_day",
                                                            title="Parser drops the last line of a file")])
        (found,) = self.filed(self.plan())
        self.assertEqual((found["outcome"], found["rule"]), ("start", "queued.start_alone.fix"))

    def test_a_held_proposal_whose_paths_changed_since_is_stale(self):
        self.reviews(request_line(items(self.small())))
        made = f"ghost/{self.run}/author/1"
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(made, issue=0, outcome="propose", rule="autostart-off", title="Parser drops the last line of a file")])
        self.gh.changed_paths = {"app": ("src/parser.py",)}
        (found,) = self.filed(self.plan())
        self.assertEqual((found["outcome"], found["rule"], found["where"]), ("never", "stale", ""))

    def test_the_ledger_takes_the_switch_on_start_in_place_of_the_held_line(self):
        made = "ghost/2000001/author/1"
        held = ghost_line(made, issue=0, outcome="propose", rule="autostart-off", at=fx.ago(hours=3))
        start = ghost_line(made, issue=61, outcome="start", rule="switch-on.start_alone.fix", at=fx.ago(hours=1))
        other = ghost_line(made, issue=62, outcome="start", rule="start_alone.fix", at=fx.ago(minutes=30))
        (line,) = ghosttickets.lines([held, start, other], ACTIONS_BOT)
        self.assertEqual((line["outcome"], line["issue"], line["rule"]), ("start", 61, "switch-on.start_alone.fix"))
        (line,) = ghosttickets.lines([ghost_line(made, issue=0, outcome="propose", rule="no-paths", at=fx.ago(hours=3)), start], ACTIONS_BOT)
        self.assertEqual(line["outcome"], "propose", "only a line held by the switch is replaced")

    def test_a_small_ticket_in_a_listed_kind_starts_by_itself(self):
        self.reviews(request_line(items(self.small())))
        (found,) = self.filed(self.plan())
        self.assertEqual((found["outcome"], found["rule"], found["where"], found["max_changed_lines"]), ("start", "start_alone.fix", "github", 400))

    def test_with_a_tracker_a_start_is_still_a_github_issue(self):
        self.reviews(request_line(items(self.small(), proposal("A proposal without paths for now"))))
        start, proposal_ = self.filed(self.plan(config.parse(TRACKER_BUSINESS)))
        self.assertEqual((start["outcome"], start["where"]), ("start", "github"))
        self.assertEqual((proposal_["outcome"], proposal_["rule"], proposal_["where"]), ("propose", "no-paths", "plane"))

    def test_not_listed_in_policy_or_no_policy_or_switched_off_proposes(self):
        self.reviews(request_line(items(self.small())))
        unlisted = policies.parse(POLICY.replace("provenance: [owner_verified, ghost_filed]", "provenance: [owner_verified]"))
        self.assertEqual(self.filed(self.plan(policy=unlisted))[0]["rule"], "ghost.proposed")
        self.assertEqual(self.filed(planner.build_plan(fx.cfg(), self.gh, NOW, 2, ()))[0]["rule"], "ghost.proposed")
        self.assertEqual(self.filed(self.plan(autostart=False))[0]["rule"], "autostart-off")

    def test_a_chain_deeper_than_max_depth_only_proposes(self):
        # app#7 is a ghost-filed ticket of depth 2: what a run on it files is depth 3.
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", issue=7, depth=2, origin=("app", 3), title="Origin of the chain here")])
        self.reviews(request_line(items(self.small())))
        (found,) = self.filed(self.plan())
        self.assertEqual((found["depth"], found["outcome"], found["rule"]), (3, "propose", "ghost.depth"))

    def test_a_per_day_cap_on_the_ghosts_starts_apart_from_the_leads(self):
        lines = [ghost_line(f"ghost/{n}/author/1", issue=60 + n, outcome="start", rule="start_alone.fix", origin=("app", 100 + n),
                            title=f"Unrelated earlier {n} words") for n in range(3)]
        self.gh.state_issue("Ghost tickets", 9, lines)
        self.reviews(request_line(items(self.small())))
        self.assertEqual(self.filed(self.plan())[0]["rule"], "ghost.starts_per_day")

    def test_open_starts_of_the_lead_and_the_ghosts_count_together(self):
        for number in (60, 61, 62):
            self.gh.add_issue("app", number, labels=(), user=BOT)
            self.gh.items["app"][-1]["title"] = f"Open started ticket {number} words"
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", issue=60, outcome="start", rule="start_alone.fix", origin=("app", 100),
                                                           title="Open started ticket 60 words", at=fx.ago(days=2))])
        lead = {"kind": "fix", "max_changed_lines": 400, "paths": ["a"], "size": 1}
        self.gh.state_issue("Lead", 10, [fx.comment(f"<!-- agent-lead-ticket repo=app issue={n} request={'a' * 31}{n % 10} outcome=start rule=start_alone.fix "
                                                    f"intake={'b' * 32} run={fx.TICK_RUN} -->\n```json\n{json.dumps(lead)}\n```\nx", user=ACTIONS_BOT,
                                                    at=fx.ago(days=2)) for n in (61, 62)])
        self.reviews(request_line(items(self.small())))
        self.assertEqual(self.filed(self.plan())[0]["rule"], "limit.open_at_once")

    def test_a_stuck_or_blocked_ticket_frees_its_slot(self):
        for number in (60, 61, 62):
            self.gh.add_issue("app", number, labels=("agent-stuck",) if number != 62 else ("agent-blocked",), user=BOT)
            self.gh.items["app"][-1]["title"] = f"Open started ticket {number} words"
        self.gh.state_issue("Ghost tickets", 9, [ghost_line(f"ghost/{n}/author/1", issue=60 + n, outcome="start", rule="start_alone.fix",
                                                            origin=("app", 100 + n), title=f"Open started ticket {60 + n} words", at=fx.ago(days=2))
                                                 for n in range(3)])
        self.reviews(request_line(items(self.small())))
        self.assertEqual(self.filed(self.plan())[0]["outcome"], "start", "three stuck or blocked tickets hold no slot")

    def test_a_ci_workflow_change_is_always_a_proposal_for_a_person(self):
        """`ci-fix` may start alone, but never a change to a
        workflow (any `.github/` path is asked about, in code), nor one that
        declares no paths."""
        self.reviews(request_line(items(self.small(), proposal("Run the phone spec in CI", kind="ci-fix", paths=[".github/workflows/ci.yml"], size=5),
                                        proposal("Add the lint step to the CI workflow", kind="ci-fix"))))
        found = self.filed(self.plan())
        self.assertEqual([(a["outcome"], a["rule"]) for a in found], [("start", "start_alone.fix"), ("propose", "path-always-ask"), ("propose", "no-paths")])

    def test_excluded_repositories_and_ask_kinds_never_start(self):
        self.gh.add_repo("held")
        self.reviews(request_line(items(self.small(repo="held"), self.small("A migration that someone must plan", kind="migration"))))
        rules = [a["rule"] for a in self.filed(self.plan())]
        self.assertEqual(rules, ["repo-always-ask", "always_ask.migration"])

    def test_the_bots_start_label_counts_on_a_started_ghost_ticket(self):
        self.gh.add_issue("app", 57, labels=("agent-ready", "agent-filed"), actor=BOT, user=BOT)
        self.gh.items["app"][-1]["title"] = "A ghost-filed ticket"
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] == "work"], [], "no line: the bot's label does not count")
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", issue=57, outcome="start", rule="start_alone.fix")])
        (work,) = [a for a in self.plan()["actions"] if a["type"] == "work"]
        self.assertEqual((work["repo"], work["issue"]), ("app", 57))

    def test_a_start_line_whose_label_is_missing_gets_it_within_the_hour(self):
        self.gh.add_issue("app", 57, labels=("agent-filed",), user=BOT)
        self.gh.events[("app", 57)] = []
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", issue=57, outcome="start", rule="start_alone.fix", at=fx.ago(minutes=20))])
        (found,) = self.filed(self.plan())
        self.assertEqual((found["recorded"], found["issue"], found["outcome"]), (True, 57, "start"))
        self.assertEqual(self.filed(self.plan(autostart=False)), [])
        self.gh.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", issue=57, outcome="start", rule="start_alone.fix", at=fx.ago(hours=2))])
        self.assertEqual(self.filed(self.plan()), [], "later, a missing label is someone's decision")


class StartingActs(unittest.TestCase):
    setUp, action, act, ledger = Acting.setUp, Acting.action, Acting.act, Acting.ledger

    def test_a_start_files_the_issue_then_the_line_then_the_label(self):
        with mock.patch.dict(os.environ, {"LEAD_AUTOSTART": "true"}):
            actor = self.act(self.action(outcome="start", rule="start_alone.fix", max_changed_lines=400))
        self.assertEqual(actor.failed, 0, actor.results)
        kinds = [entry[0] for entry in self.gh.log]
        self.assertEqual(kinds, ["create_issue", "add_labels"])
        self.assertEqual(self.gh.log[1][3], ("agent-ready",))
        (line,) = self.ledger()
        self.assertEqual((line["outcome"], line["rule"], line["block"]["max_changed_lines"]), ("start", "start_alone.fix", 400))
        self.assertIn("**Decided:** starts by itself (rule start_alone.fix)", self.gh.log[0][3])

    def test_with_the_switch_off_now_it_is_filed_as_a_proposal(self):
        with mock.patch.dict(os.environ, {"LEAD_AUTOSTART": "false"}):
            self.act(self.action(outcome="start", rule="start_alone.fix"))
        self.assertEqual([entry[0] for entry in self.gh.log], ["create_issue"])
        self.assertEqual(self.ledger()[0]["rule"], "autostart-off")

    def test_a_recorded_start_only_gets_its_label(self):
        with mock.patch.dict(os.environ, {"LEAD_AUTOSTART": "true"}):
            self.act({"type": "file_ghost_ticket", "repo": "app", "issue": 57, "key": "ghost/1/author/1", "outcome": "start", "rule": "start_alone.fix",
                      "recorded": True, "where": "github", "why": "relabel"})
        self.assertEqual(self.gh.log, [("add_labels", "app", 57, ("agent-ready",))])
        self.assertEqual(self.control.did("comment"), [])


class TheWorkRunsBounds(unittest.TestCase):
    def test_a_started_ghost_ticket_is_held_to_its_lines_paths_and_size(self):
        control = FakeGitHub()
        control.add_repo(CONTROL)
        control.state_issue("Ghost tickets", 9, [ghost_line("ghost/1/author/1", issue=57, outcome="start", rule="start_alone.fix")])
        found = json.loads(work.lead_scope_of(control, fx.cfg(), {"repo": "app", "issue": 57}))
        self.assertEqual(found, {"paths": [], "max_changed_lines": 30, "request": ghosttickets.request_id("ghost/1/author/1")})
        self.assertEqual(work.lead_scope_of(control, fx.cfg(), {"repo": "app", "issue": 58}), work.NO_LEAD_SCOPE)

    def bounds(self, **block):
        """What the run of a ghost ticket with this ledger block is held to, as verify reads it."""
        control = FakeGitHub()
        control.add_repo(CONTROL)
        block = {"kind": "fix", "max_changed_lines": 400, "paths": [], "size": 40, "title": "Fix what fires", "source": "event", "ghost": "", "role": "", "session": "",
                 "where": "github", **block}
        control.state_issue("Ghost tickets", 9, [fx.comment(ghosttickets.comment("ghost/1/event/1", "lab-infra", 57, "start", "queued.start_alone.fix", ("agents", 0), 1,
                                                                                 fx.TICK_RUN, block, "a note"), user=ACTIONS_BOT, at=fx.ago(hours=2))])
        scope, refused = work.read_lead_scope(work.lead_scope_of(control, fx.cfg(), {"repo": "lab-infra", "issue": 57}))
        self.assertEqual(refused, "")
        return scope

    def test_the_bounds_hold_what_vector_opened_and_the_test_its_narrowing_names(self):
        """control#6641, 26 and 27 December 2026: filed with one file. VECTOR opened its existing test, then narrowed the
        ticket to the fix and a new test; four runs stopped at "may touch only `tests/run_suite.py`"."""
        cfg = fx.cfg()
        filed = json.dumps({"paths": ["src/parser.py"], "max_changed_lines": 40, "request": "c" * 32})
        done = "src/parser.py keeps the last line, src/other.py stays, and a new tests/test_last_line.py fails before the fix and passes after it."

        def refused(lead_scope, *paths, lines=9):
            scope, why = work.read_lead_scope(lead_scope)
            self.assertEqual(why, "")
            return leadtickets.scope_refusal(scope, cfg, list(paths), lines)
        self.assertIn("outside the paths it declared", refused(filed, "tests/test_last_line.py"))
        wider = work.bounds_with(filed, ["tests/test_parser.py"], done)
        self.assertEqual(json.loads(wider)["paths"], ["src/parser.py", "tests/test_parser.py", "tests/test_last_line.py"])
        self.assertEqual(refused(wider, "src/parser.py", "tests/test_parser.py", "tests/test_last_line.py"), "")
        self.assertIn("outside the paths it declared", refused(wider, "src/other.py"), "words name a test into the bounds, never other code")
        self.assertIn("more than the 40", refused(wider, "src/parser.py", lines=41), "the size stays")
        risky = work.bounds_with(filed, ["db/migrations/0001_users.sql"], "")
        self.assertIn("may never change alone", refused(risky, "db/migrations/0001_users.sql"), "nor does it open what is asked about always")
        self.assertEqual(work.bounds_with(filed, [], ""), filed)
        for same in (work.NO_LEAD_SCOPE, work.UNREADABLE_LEAD_SCOPE, json.dumps({"paths": [], "max_changed_lines": 40, "request": "c" * 32, "alert": True})):
            self.assertEqual(work.bounds_with(same, ["tests/test_parser.py"], done), same)

    def test_an_alerts_fix_names_no_files_and_may_change_what_it_needs(self):
        # lab-infra#2238, #2367 and #2393, 24 and 25 December 2026: each started by itself for a firing alert, with no paths as it should, and every
        # file of its fix was refused as "outside the paths it declared (none)", seven runs in all.
        scope, cfg = self.bounds(), fx.cfg()
        for path in ("helm/prometheus/values.yaml", "docs/alerts.md", "src/parser.py"):
            self.assertEqual(leadtickets.scope_refusal(scope, cfg, [path], 37), "", path)
        for path in ("src/payments/charge.py", "config/credentials.py", ".github/workflows/ci.yml", "CODEOWNERS", "LICENSE", "db/one.sql"):
            self.assertIn("unasked", leadtickets.scope_refusal(scope, cfg, ["docs/alerts.md", path], 37), path)
        self.assertIn("binary file", leadtickets.scope_refusal(scope, cfg, ["a.png"], 1, ["a.png"]))
        self.assertIn("more than the 400", leadtickets.scope_refusal(scope, cfg, ["docs/alerts.md"], 401))
        said = work.lead_scope_words(scope)
        self.assertIn("at most 400 changed lines", said)
        self.assertNotIn("may touch only", said)

    def test_any_other_start_with_no_paths_may_still_change_nothing(self):
        for block in ({"source": "author"}, {"source": "schedule"}, {"kind": "ops"}, {"paths": ["docs/a.md"]}):
            scope = self.bounds(**block)
            self.assertNotIn("alert", scope)
            self.assertIn("outside the paths it declared", leadtickets.scope_refusal(scope, fx.cfg(), ["docs/alerts.md"], 1), block)

    def test_a_scope_that_claims_an_alert_and_names_paths_is_no_scope(self):
        for more in ({"alert": True, "paths": ["docs/a.md"]}, {"alert": False}, {"alert": "yes"}, {"other": 1}):
            text = json.dumps({"paths": [], "max_changed_lines": 9, "request": "r", **more})
            self.assertEqual(work.read_lead_scope(text), (None, work.SCOPE_UNREADABLE_WHY), more)

    def test_a_bot_label_on_a_ghost_ticket_without_its_line_is_refused(self):
        control, gh = FakeGitHub(), FakeGitHub()
        gh.events[("app", 58)] = [fx.labeled("agent-ready", actor=BOT)]
        issue = {"user": {"login": BOT}, "body": "why\n\n---\nKey: ghost/1/author/2\n", "labels": [{"name": "agent-ready"}]}
        self.assertEqual(work.lead_scope_of(control, fx.cfg(), {"repo": "app", "issue": 58}, gh, issue), work.UNREADABLE_LEAD_SCOPE)


class SessionEvents(unittest.TestCase):
    def test_the_session_it_was_filed_from_says_who_filed_what(self):
        ctx = sessions.Context("tnt", "acme", CONTROL, "https://github.com", {"app": 101})
        comment = dict(ghost_line("ghost/1/author/1", issue=57, outcome="start", rule="start_alone.fix"), id=77,
                       issue_url="https://api.github.com/repos/acme/control/issues/9")
        comment["body"] = comment["body"].replace('"ghost":""', '"ghost":"builder"').replace('"role":""', '"role":"coder"')
        (entry,) = ghosttickets.lines([comment], ACTIONS_BOT)
        (event,) = sessions.ghost_ticket_events(ctx, [(entry, comment)])
        self.assertEqual(event["type"], "ticket.filed")
        self.assertEqual(event["session"]["anchor"], "github:101#7", "the origin's session")
        payload = event["payload"]
        self.assertEqual({k: payload[k] for k in ("source", "ghost", "role", "seat", "kind", "depth", "outcome", "ref", "where")},
                         {"source": "ghost", "ghost": "builder", "role": "coder", "seat": "author", "kind": "fix", "depth": 1, "outcome": "start",
                          "ref": "app#57", "where": "github"})
        never = dict(comment, body=ghost_line("ghost/1/author/2", issue=0, outcome="never", rule="duplicate")["body"])
        self.assertEqual(sessions.ghost_ticket_events(ctx, [(ghosttickets.lines([never], ACTIONS_BOT)[0], never)]), [])



class ShapeAtTheTick(unittest.TestCase):
    setUp, reviews, filed = Planning.setUp, Planning.reviews, Planning.filed
    RICH = dict(module="Ghost engine & store", labels=["engine", "made-up"], estimate="S", parent="OPS-3", blocked_by=["OPS-4", "OPS-99"], cycle="next",
                goal="O1", due="2026-12-15", assignee="ghosts")

    def test_a_ghost_ticket_lands_with_what_the_tracker_has_and_unknown_values_are_said(self):
        self.reviews(request_line(items(proposal(**self.RICH))))
        # The catalog as the broker describes OPS in its items document
        # (agentlib/trackercatalog.py; docs/tickets.md, "The tracker's catalog").
        catalog = {"modules": [{"name": "Ghost engine & store", "status": "in-progress", "start": None, "target": None, "about": ""}],
                   "cycles": [{"name": "Week of 2026-12-07", "start": "2026-12-07", "end": "2026-12-13", "when": "next"}],
                   "labels": [{"name": "engine", "about": "the ghost engine"}], "estimates": ["S", "M", "L", "XL"], "refs": ["OPS-3", "OPS-4"]}
        document = {"schema": 1, "workspace": "acme", "projects": [{"identifier": "OPS", "id": None, "items": [], "catalog": catalog}]}
        p = planner.build_plan(config.parse(TRACKER_BUSINESS), self.gh, NOW, 2, (), tickets={"plane": document})
        (found,) = self.filed(p)
        item = found["item"]
        self.assertEqual({k: item[k] for k in self.RICH}, dict(self.RICH, labels=["engine"], blocked_by=["OPS-4"]))
        # What the tracker has goes to the create route as fields and labels.
        self.assertEqual((found["tracked"]["labels"], found["tracked"]["fields"]),
                         (["engine"], {"module": "Ghost engine & store", "cycle": "next", "estimate": "S", "parent": "OPS-3", "due": "2026-12-15"}))
        self.assertIn("Kind: fix; about 30 changed lines; estimate S; goal O1; module Ghost engine & store; cycle next; due 2026-12-15; part of OPS-3; "
                      "suggested for ghosts; blocked by OPS-4; labels engine", found["tracked"]["text"])
        self.assertTrue(any("'made-up'" in note for note in p["ghost_notes"]))
        self.assertTrue(any("'OPS-99'" in note for note in p["ghost_notes"]))

    def test_without_a_tracker_the_ticket_is_held_to_its_repositorys_labels_and_milestones(self):
        """agentlib/githubcatalog.py: the repository's own labels (not the
        engine's), its open milestones' titles as modules; no estimate scale
        and no refs on GitHub."""
        self.reviews(request_line(items(proposal(**self.RICH))))
        self.gh.labels_of = {"app": ["engine", "agent-ready", "agent-filed"]}
        self.gh.milestones_of = {"app": [{"number": 3, "title": "Ghost engine & store", "due_on": "2026-12-31T08:00:00Z"}]}
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())
        item = self.filed(p)[0]["item"]
        self.assertEqual((item["module"], item["labels"], item["estimate"], item["parent"], item["blocked_by"], item["cycle"]),
                         ("Ghost engine & store", ["engine"], "S", "", [], ""))
        self.assertEqual((item["goal"], item["due"], item["assignee"]), ("O1", "2026-12-15", "ghosts"))
        self.assertTrue(any("'made-up'" in note for note in p["ghost_notes"]))

    def test_a_repository_that_cannot_be_read_drops_the_tracker_only_fields(self):
        self.reviews(request_line(items(proposal(**self.RICH))))
        self.gh.fail["repo_labels"] = fx.GitHubError(403, "GET", "x", "no")
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, ())
        item = self.filed(p)[0]["item"]
        self.assertEqual((item["module"], item["labels"], item["estimate"], item["parent"], item["blocked_by"], item["cycle"]), ("", [], "", "", [], ""))
        self.assertEqual(len([n for n in p["ghost_notes"] if "no tracker catalog" in n]), 6)

    def test_a_broker_without_a_catalog_gets_no_fields(self):
        """A broker from before the catalog takes no `fields`: the tick sends
        none, and the tracker-only values go, said."""
        self.reviews(request_line(items(proposal(**self.RICH))))
        document = {"schema": 1, "workspace": "acme", "projects": [{"identifier": "OPS", "id": None, "items": []}]}
        p = planner.build_plan(config.parse(TRACKER_BUSINESS), self.gh, NOW, 2, (), tickets={"plane": document})
        (found,) = self.filed(p)
        self.assertNotIn("fields", found["tracked"])
        self.assertEqual(found["tracked"]["labels"], [])
        self.assertEqual(len([n for n in p["ghost_notes"] if "no tracker catalog" in n]), 6)


class Playbook(unittest.TestCase):
    def test_the_author_reads_the_playbook_and_the_business_conventions(self):
        text = ghosttickets.playbook()
        self.assertIn("## Filing tickets well", text)
        with self.subTest("a copy without tracker.md reads the playbook only"):
            import tempfile
            with tempfile.TemporaryDirectory() as tmp:
                os.makedirs(os.path.join(tmp, "prompts"))
                with open(os.path.join(ROOT, "prompts", "tracker-playbook.md")) as source, open(os.path.join(tmp, "prompts", "tracker-playbook.md"), "w") as out:
                    out.write(source.read())
                self.assertEqual(ghosttickets.playbook(tmp).strip(), text.split("\n\n# ", 1)[0].strip() if "\n\n# " in text else text.strip())
                with open(os.path.join(tmp, "tracker.md"), "w") as out:
                    out.write("# Tracker conventions\n\n## Labels\n- kind: bug\n")
                self.assertIn("- kind: bug", ghosttickets.playbook(tmp))

    def test_the_playbook_is_short(self):
        for name in (os.path.join(ROOT, "prompts", "tracker-playbook.md"), os.path.join(ROOT, ghosttickets.CONVENTIONS)):
            if os.path.exists(name):
                with open(name) as handle:
                    self.assertLessEqual(len(handle.read().splitlines()), 80, name)


if __name__ == "__main__":
    unittest.main()
