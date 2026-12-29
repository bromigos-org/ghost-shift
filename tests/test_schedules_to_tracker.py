"""Scheduled jobs' output goes to the company's tracker, not into GitHub
issues nobody works (agentlib/schedroute.py; docs/schedules.md, "Where a
job's output goes"; the owner, 2026-12-09; NORTHWIND's rules of the same day).

  * a finding is a decision-ready tracker ticket, routed (ghost backlog,
    the lead, the builders' lane) and keyed by what it is, so a repeat by
    the same job or another is never a second ticket while one is open;
  * a ghost-backlog finding gets its GitHub copy in its product repository
    (the control repository only for one that starts by itself) through the trackers' copy path, linked
    both ways;
  * a doctor's finding updates its one ticket and closes it when its check
    passes;
  * a report is one rolling page, with call content kept out and outside
    people named by company or role only;
  * the pile's migration, on the tick, in batches;
  * the shift doctor alarms when a job files GitHub issues or its findings
    wait a day with no work, and the lead (never a founder) acts.
"""

import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
import test_triage as tt
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

from agentlib import config, doctor, pagefile, pile, planner, schedroute, schedules, trackeritems, trackers

TRACKER_BUSINESS = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    file_project: OPS
    projects:
      OPS:
        default_repo: ""
"""

JOB = """---
name: Funnel doctor
when: weekdays 07:00
tools: [github-read]
may_file: 3
repos: any
---
Find what keeps visitors from paying.
"""

PROJECT_ID = "11111111-2222-4333-8444-555555555555"
ITEM_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def cfg():
    return config.parse(TRACKER_BUSINESS)


def job(text=JOB, schedule_id="funnel-doctor"):
    return schedules.parse(schedule_id, text)


class Fingerprints(unittest.TestCase):
    """NORTHWIND's three real pairs, 2026-12-09. The titles are as their session
    described them (the issues themselves are NORTHWIND's, never read here)."""

    def test_the_same_finding_in_other_words_is_one(self):
        pairs = [
            ("Promote northwind-admin to production behind its flag", "Promote northwind-admin to production behind its flag (2026-12-08)"),  # ticket 2429 / ticket 2377
            ("Refresh the disposable-email domain list", "Disposable email domains list: refresh weekly"),                                # ticket 2434 / ticket 2436
            ("Align the service tool shape across branches", "Service tool shape differs between branches"),                             # ticket 2433 / ticket 2444
        ]
        for a, b in pairs:
            self.assertTrue(schedroute.similar(a, b), (a, b))
        self.assertEqual(schedroute.fingerprint(pairs[0][0]), schedroute.fingerprint(pairs[0][1]), "dates and counts never change a key")

    def test_different_findings_stay_apart(self):
        self.assertFalse(schedroute.similar("CI: build fails on main: rust", "CI: tests fail on main: flutter"))
        self.assertFalse(schedroute.similar("Pricing page shows zero plan clicks", "Signup page loads slowly on mobile"))

    def test_keys(self):
        key = schedroute.identity(schedroute.fingerprint("A finding"), datetime(2026, 12, 9))
        self.assertRegex(key, r"\Afinding/[0-9a-f]{16}/20261209\Z")
        self.assertTrue(trackeritems.KEY_RE.fullmatch(key) and trackeritems.IDENTITY_RE.fullmatch(key))
        self.assertEqual(schedroute.fp_of(key), key.split("/")[1])


class Routing(unittest.TestCase):
    def test_a_ghost_can_do_it_or_the_lead_decides_and_never_a_builder(self):
        self.assertEqual(schedroute.route("app", "Fix the parser.", "agents"), ("ghost", ["queued", "board:todo", "repo:app"]))
        self.assertEqual(schedroute.route("agents", "Change scripts/agentlib/controlpaths.py.", "agents")[0], "lead", "grooming names its closed file")
        self.assertEqual(schedroute.route("app", "x", "agents", lane="coordinator")[0], "ghost")
        self.assertEqual(schedroute.route("", "x", "agents"), ("lead", ["for:lead"]))
        self.assertEqual(schedroute.route("agents", "x", "agents", start=True), ("ghost", ["queued", "board:todo", "repo:agents"]), "doctor.STARTS_IN_CONTROL")
        self.assertEqual(schedroute.route("agents", "Change docs/lead.md.", "agents")[0], "lead", "the control repository gets no GitHub copy")

    def test_nothing_goes_to_a_founder(self):
        """The owner, 2026-12-09: no founder question, no Needs-you card from
        any path of this work."""
        for lane in ("", "lead", "owner", "coordinator", "queued"):
            for start in (False, True):
                _where, labels = schedroute.route("app", "x", "agents", lane=lane, start=start)
                self.assertFalse({"needs-owner", "needs-founder"} & set(labels), (lane, start, labels))
        entry = schedroute.entry("Upload page drops files over 2 GB", "Big uploads fail.", "app", "Funnel doctor", "agents", NOW, lane="owner")
        self.assertEqual(entry["labels"][0], "for:lead")
        self.assertNotIn("founder", entry["text"].replace("Nothing here goes to a founder", ""))

    def test_the_ticket_is_decision_ready(self):
        entry = schedroute.entry("Upload page drops files over 2 GB", "Big uploads fail.\n\n## Done when\n\nA 3 GB upload works.", "app",
                                 "Funnel doctor", "agents", NOW, "https://github.com/acme/agents/actions/runs/1")
        text = entry["text"]
        order = [text.index(f"## {h}") for h in ("What this is", "Why it matters", "If you accept", "If you decline", "Size and risk",
                                                  "Who raised it", "Repository", "Done when", "Details for whoever does the work")]
        self.assertEqual(order, sorted(order), "the person's part first, the worker's after")
        self.assertIn("A 3 GB upload works.", text.split("## Done when")[1])
        self.assertIn("already done, with the evidence", text)
        self.assertIn("not needed, with the reason", text)
        self.assertTrue(text.endswith(f"For the system: key {entry['identity']}"))
        self.assertIsNotNone(trackeritems.item(entry["identity"], "OPS", entry["title"], entry["text"], entry["labels"]))
        long = schedroute.entry("A long one", "x" * 20000, "app", "Funnel doctor", "agents", NOW)
        self.assertLessEqual(len(long["text"]), trackeritems.MAX_TEXT_CHARS)
        self.assertTrue(long["text"].endswith(long["identity"]))

    def test_the_request_block_carries_the_key_through(self):
        entry = schedroute.entry("Upload page drops files over 2 GB", "Big uploads fail.", "app", "Funnel doctor", "agents", NOW)
        [(_sid, _run, [asked])] = trackeritems.requests(trackeritems.block("funnel-doctor", 7, [entry]))
        self.assertEqual(asked["identity"], entry["identity"])


class Privacy(unittest.TestCase):
    def test_outside_people_are_named_by_company_or_role_only(self):
        text = ("Ask jane.doe@example.com, or Jane Doe <jd@studio.example>; call +1 (661) 555-0123 on 2026-12-09; @bob said so, @alice agreed; "
                "Dr Smith asked for it. 1,260 items, 930 starts.")
        out = schedroute.private_text(text, ["alice"])
        for gone in ("jane.doe", "Jane Doe", "jd@", "555-0123", "@bob", "Dr Smith"):
            self.assertNotIn(gone, out, gone)
        for kept in ("someone at example", "someone at studio", "@alice", "2026-12-09", "1,260 items", "930 starts"):
            self.assertIn(kept, out, kept)

    def test_call_content_keeps_no_rolling_page(self):
        c = cfg()
        self.assertTrue(schedroute.rolling_page(c, job()))
        wrap = job(JOB.replace("tools: [github-read]", "kind: wrapup\ntools: [meeting-read]"))
        on_call = job(JOB.replace("tools: [github-read]", "tools: [github-read]\non:\n  call:\n    before: 60"))
        owners = job(JOB.replace("may_file: 3\n", "").replace("tools: [github-read]", "tools: [github-read]\naudience: owners"))
        for name, schedule in (("wrap-up", wrap), ("a call starts it", on_call), ("owners only", owners)):
            self.assertFalse(schedroute.rolling_page(c, schedule), name)
        self.assertFalse(schedroute.rolling_page(fx.cfg(), job()), "GitHub is the tracker: nothing changes")

    def test_the_page_body_is_the_stores_shape_and_holds_no_address(self):
        body = schedroute.page_body(job(), "Two gaps. Ask jane@example.com.\n\n```json\n[]\n```", "funnel-doctor-7-1",
                                    chain="- Upload fails (OPS-12 → app issue 45): a ghost works on it")
        self.assertEqual([w["id"] for w in body["widgets"]], ["note", "work"])
        self.assertEqual(body["name"], "funnel-doctor")
        dump = json.dumps(body)
        self.assertNotIn("jane@", dump)
        self.assertIn("someone at example", dump)
        pagefile.check({k: body[k] for k in ("title", "about", "topics", "pinned")} | {"schema": 1, "widgets": schedroute.page(job())["widgets"]},
                       "funnel-doctor")


class Chain(unittest.TestCase):
    def test_report_to_tickets_to_work(self):
        at = NOW - timedelta(days=1)
        key = schedroute.identity("0" * 16, at)
        other = schedroute.identity("1" * 16, at)
        lines = [{"key": key, "source": "schedule:funnel-doctor", "at": at, "item": {"title": "Upload fails", "labels": ["queued", "repo:app"]}},
                 {"key": other, "source": "schedule:funnel-doctor", "at": at, "item": {"title": "Pricing copy", "labels": ["for:lead"]}},
                 {"key": schedroute.identity("2" * 16, at), "source": "schedule:else", "at": at, "item": {"title": "Not ours", "labels": []}}]
        refs = {key: {"kind": "plane", "item": ITEM_ID, "ref": "OPS-12", "run": 1, "at": at}, other: {"kind": "plane", "item": "x", "ref": "OPS-13"}}
        rows = schedroute.chain_rows("funnel-doctor", lines, refs, {ITEM_ID: ("app", 45)},
                                     {("app", 45): {"state": "open", "labels": [{"name": "agent-working"}]}}, NOW)
        self.assertEqual([(r["ref"], r["repo"], r["issue"], r["stage"]) for r in rows],
                         [("OPS-12", "app", 45, "a ghost works on it"), ("OPS-13", "", 0, "in the tracker, the lead's to end")])
        self.assertIn("1 became work", schedroute.chain_note(rows))


class Ledger(unittest.TestCase):
    def test_which_item_each_finding_became(self):
        key = schedroute.identity("a" * 16, NOW)
        results = [{"kind": "plane", "key": key, "result": "created", "id": ITEM_ID, "ref": "OPS-12"},
                   {"kind": "plane", "key": key, "result": "present", "id": ITEM_ID, "ref": "OPS-12"},
                   {"kind": "plane", "key": "schedule/x/1/1", "result": "created", "id": ITEM_ID, "ref": "OPS-13"},
                   {"kind": "plane", "key": schedroute.identity("b" * 16, NOW), "result": "failed", "id": None, "ref": None}]
        lines = schedroute.new_finding_lines(results, [], 99)
        self.assertEqual(len(lines), 1, "once per finding key, only what the tracker took")
        self.assertEqual(schedroute.new_finding_lines(results, [key], 99), [], "what the plan knows is not written again")
        read = schedroute.finding_lines([fx.comment(lines[0], user=ACTIONS_BOT), fx.comment(lines[0], user="mallory")], ACTIONS_BOT)
        self.assertEqual({k: (v["item"], v["ref"], v["run"]) for k, v in read.items()}, {key: (ITEM_ID, "OPS-12", 99)})

    def test_every_order_of_a_run_reaches_the_tick(self):
        """2026-12-22: a doctor's record held 28 closings, and its block the first 20 orders; the rest was told to nobody."""
        wanted = [{"key": f"finding/{n:016x}/20261222", "text": f"Closing {n}: passes -- again", "close": n % 2 == 0} for n in range(45)]
        block = schedroute.update_block("shift-doctor", 5, wanted)
        read = schedroute.updates("Its tickets:\n" + block + "\nSchedule `shift-doctor`")
        self.assertEqual([len(entries) for _, _, entries in read], [20, 20, 5])
        self.assertEqual([entry for _, _, entries in read for entry in entries], wanted)
        self.assertEqual(schedroute.updates(schedroute.update_block("shift-doctor", 5, [])), [("shift-doctor", 5, [])])

    def test_updates_round_trip_and_hold_their_shape(self):
        key = schedroute.identity("a" * 16, NOW)
        block = schedroute.update_block("shift-doctor", 5, [{"key": key, "text": "Closing: passes -- again", "close": True},
                                                            {"key": "schedule/x/1/1", "text": "not a finding", "close": True}])
        [(sid, run, wanted)] = schedroute.updates(block)
        self.assertEqual((sid, run, wanted), ("shift-doctor", 5, [{"key": key, "text": "Closing: passes -- again", "close": True}]))


class ThePlanner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.job = job()
        self.run = fx.schedule_run("funnel-doctor")

    def record(self, entries, number=50, run=None, updates=None):
        body = "The digest.\n\n---\n" + trackeritems.block("funnel-doctor", self.run if run is None else run, entries)
        if updates:
            body += "\n" + schedroute.update_block("funnel-doctor", self.run if run is None else run, updates)
        self.gh.digest(number, "funnel-doctor", body=body)

    def plan(self, tickets=None):
        return planner.build_plan(cfg(), self.gh, NOW, 2, [self.job], tickets=tickets)

    def filed(self, p):
        return [a for a in p["actions"] if a["type"] == "file_tracker_item"]

    def entry(self, title="Upload page drops files over 2 GB", repo="app"):
        return schedroute.entry(title, "Big uploads fail.", repo, "Funnel doctor", "agents", NOW)

    def docs(self, names, more=False):
        return {"plane": {"projects": [{"id": PROJECT_ID, "identifier": "OPS", "backlog_more": more,
                                        "backlog": [{"id": ITEM_ID, "sequence_id": 7 + n, "name": name, "labels": [], "state": {"group": "backlog"}}
                                                    for n, name in enumerate(names)]}]}}

    def test_a_finding_is_filed_with_its_key_and_route(self):
        e = self.entry()
        self.record([e])
        [item] = self.filed(self.plan())
        self.assertEqual(item["item"]["key"], e["identity"])
        self.assertIn("repo:app", item["item"]["labels"])
        self.assertIn("queued", item["item"]["labels"])

    def test_never_a_second_ticket_while_one_is_open_whoever_filed_it(self):
        # Open in the tracker already, in other words, by a founder or another job.
        self.record([self.entry()])
        p = self.plan(self.docs(["Upload page: files over 2 GB get dropped"]))
        self.assertEqual(self.filed(p), [])
        self.assertTrue(any("already open as OPS-7" in n for n in p["tracker_notes"]))

    def test_filed_before_and_closed_since_is_a_new_ticket_with_a_new_day(self):
        before = schedroute.entry("Upload page drops files over 2 GB", "x", "app", "Funnel doctor", "agents", NOW - timedelta(days=5))
        line = trackeritems.item(before["identity"], "OPS", before["title"], before["text"], before["labels"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:funnel-doctor", fx.TICK_RUN, line, "n"),
                                                      user=ACTIONS_BOT, at=fx.ago(days=5))])
        self.record([self.entry()])
        # The whole listing, and nothing like it open: filed again.
        self.assertEqual(len(self.filed(self.plan(self.docs(["Something else entirely"])))), 1)
        # A listing that is not whole: the earlier ticket may still be open, so not.
        self.assertEqual(self.filed(self.plan(self.docs(["Something else entirely"], more=True))), [])

    def test_a_doctors_update_and_close_go_by_the_tickets_key(self):
        e = self.entry()
        line = trackeritems.item(e["identity"], "OPS", e["title"], e["text"], e["labels"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:funnel-doctor", fx.TICK_RUN, line, "n"), user=ACTIONS_BOT)])
        self.record([], updates=[{"key": e["identity"], "text": "Closing: the check passed twice.", "close": True},
                                 {"key": schedroute.identity("f" * 16, NOW), "text": "never filed", "close": True}])
        p = self.plan()
        [update] = [u for u in p["plane_updates"] if u["item"].startswith("key:finding/")]
        self.assertEqual((update["item"], update["project"], update["state"]), (f"key:{e['identity']}", "OPS", "group:completed"))
        self.assertTrue(any("never filed" in n or "the tick never filed" in n for n in p["tracker_notes"]))

    def test_a_ghost_backlog_finding_gets_its_github_copy_never_in_the_control_repo(self):
        e = self.entry()
        line = trackeritems.item(e["identity"], "OPS", e["title"], e["text"], e["labels"])
        lead = self.entry("Docs page about the parser is wrong", repo=fx.CONTROL)
        lead_line = trackeritems.item(lead["identity"], "OPS", lead["title"], lead["text"], lead["labels"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:funnel-doctor", fx.TICK_RUN, made, "n"), user=ACTIONS_BOT)
                                           for made in (line, lead_line)])
        other = "bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        self.gh.state_issue(schedroute.FINDINGS_TITLE, 10, [
            fx.comment(schedroute.finding_line(e["identity"], "plane", ITEM_ID, "OPS-12", fx.TICK_RUN), user=ACTIONS_BOT),
            fx.comment(schedroute.finding_line(lead["identity"], "plane", other, "OPS-13", fx.TICK_RUN), user=ACTIONS_BOT)])
        p = self.plan(self.docs([e["title"], lead["title"]]))
        copies = [a for a in p["actions"] if a["type"] == trackers.PLANE.action and a.get("how") == "finding"]
        self.assertEqual([(a["repo"], a["item"]["ref"]) for a in copies], [("app", "OPS-12")], "the lead's own stays in the tracker")
        self.assertIn(f"({ITEM_ID})", copies[0]["body"], "the copy links its item")
        self.assertIn("A 3 GB" if False else "Big uploads fail.", copies[0]["body"])
        self.assertIn(e["identity"], p["finding_refs_known"])
        # No path here makes a founder question or a Needs-you card.
        self.assertFalse([a for a in p["actions"] if "founder" in a["type"] or "question" in a["type"]])
        self.assertFalse([u for u in p["plane_updates"] if u.get("ready") or u.get("lane") == "needs-owner"])

    def red_branch(self, repo, said="", check="red_default", word="found", policy=True):
        """The plan with a red default branch of `repo` filed, and what the doctor's own state says of it."""
        red = {"repo": repo, "branch": "main", "workflow": ".github/workflows/ci.yml", "name": "CI", "since": fx.ago(hours=5), "runs": 3,
               "url": f"https://github.com/acme/{repo}/actions/runs/9", "at_least": False, "broken": True, "jobs": ["`test`, step `Run tests`" + said]}
        (finding,) = doctor.check_red_default({"taken_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "control_repo": fx.CONTROL, "red_default": [red]})
        e = schedroute.entry(finding.ticket_title, finding.ticket_body, repo, "Shift doctor", fx.CONTROL, NOW, "https://github.com/acme/control/actions/runs/5",
                             start=True, fp=schedroute.finding_fp("shift-doctor", finding.key))
        line = trackeritems.item(e["identity"], "OPS", e["title"], e["text"], e["labels"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:shift-doctor", fx.TICK_RUN, line, "n"), user=ACTIONS_BOT)])
        self.gh.state_issue(schedroute.FINDINGS_TITLE, 10, [fx.comment(schedroute.finding_line(e["identity"], "plane", ITEM_ID, "OPS-12", fx.TICK_RUN), user=ACTIONS_BOT)])
        read = {schedroute.fp_of(e["identity"]): {"key": e["identity"], "word": word, "severity": "block", "check": check}}
        gated = config.parse(TRACKER_BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n"))
        rules = replace(tt.policy(lead=True), public_starts=policy)
        with mock.patch.object(planner._Planner, "doctor_reading", lambda _planner: read):
            p = planner.build_plan(gated, self.gh, NOW, 2, [self.job], tickets=self.docs([e["title"]]), ghost_policy={"policy": rules})
        return p, [a for a in p["actions"] if a["type"] == trackers.PLANE.action and a.get("how") == "finding"]

    def test_a_red_main_gets_its_copy_in_the_control_repo_too(self):
        self.gh.add_repo(fx.CONTROL)
        _plan, copies = self.red_branch(fx.CONTROL)
        self.assertEqual([(a["repo"], a["public"]) for a in copies], [(fx.CONTROL, False)])

    def test_a_red_public_repository_gets_a_copy_in_its_own_facts(self):
        """24 of the 35 branches red for over 2 hours in December 2026 were in public repositories, where no finding got a copy."""
        self.gh.add_repo("tool", public=True)
        _plan, (copy,) = self.red_branch("tool")
        self.assertEqual((copy["repo"], copy["public"], copy["title"]), ("tool", True, "Make tool's default branch green again: CI fails"))
        self.assertIn("Failed: `test`, step `Run tests`", copy["body"])
        self.assertIn(f"tracked internally ({ITEM_ID})", copy["body"], "the link both ways goes by the item's id")
        for private in ("OPS-12", "actions/runs/5", "Shift doctor", "the lead", fx.CONTROL, "agent-"):
            self.assertNotIn(private, copy["body"])

    def test_a_moved_public_repositorys_ticket_leaves_out_our_git_servers_address(self):
        """Its runs are on a server nobody outside can reach. With that address in it the guards refuse the whole ticket, and no ghost would start."""
        self.gh.add_repo("tool", public=True)
        real = doctor.check_red_default
        def there(github):
            return real({**github, "red_default": [{**red, "url": "https://git.example." + "internal/acme/tool/actions/runs/9", "moved": True, "run_id": 9} for red in github["red_default"]]})
        with mock.patch.object(doctor, "check_red_default", there):
            _plan, (copy,) = self.red_branch("tool")
        self.assertIn("the newest, run 9", copy["body"])
        self.assertNotIn("git.example", copy["body"])

    def test_and_none_when_it_may_not_be_said_there(self):
        self.gh.add_repo("tool", public=True)
        for what, more, why in (("another check's", dict(check="flakes"), "the company's"), ("it is gone", dict(word="passing"), "any more"),
                                ("policy.yml starts nothing there", dict(policy=False), "starts nothing there"),
                                ("a private address in a job's name", dict(said=" on 10." + "0.10.7`"), "may not go into a public repository"),
                                ("a private repository's name", dict(said=f" of acme/{fx.CONTROL}"), "may not go into a public repository")):
            with self.subTest(what):
                self.gh.control_issues.clear()
                plan, copies = self.red_branch("tool", **more)
                self.assertEqual(copies, [])
                self.assertIn(why, " ".join(n["why"] for n in plan["plane_notes"]))

    def test_a_finding_for_a_repository_no_ghost_works_in_is_never_next(self):
        e = self.entry(repo="elsewhere")
        line = trackeritems.item(e["identity"], "OPS", e["title"], e["text"], e["labels"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:funnel-doctor", fx.TICK_RUN, line, "n"), user=ACTIONS_BOT)])
        self.gh.state_issue(schedroute.FINDINGS_TITLE, 10, [fx.comment(schedroute.finding_line(e["identity"], "plane", ITEM_ID, "OPS-12", fx.TICK_RUN), user=ACTIONS_BOT)])
        p = self.plan(self.docs([e["title"]]))
        self.assertIn("`elsewhere` is not a repository ghosts work in", " ".join(n["why"] for n in p["plane_notes"]))
        self.assertNotIn("OPS-12", json.dumps(p["next_up"]))

    def test_a_lab_checks_finding_and_its_github_copy_carry_the_lab_label(self):
        """ticket 2765: the shift doctor's lab tickets (lab-infra#1098, #1099, egress) had no `lab` label, so
        their runs went to a shell that cannot read the lab and stopped for it."""
        e = schedroute.entry("Egress refused forgejo-http", "The lane's proxy refused it.", "app", "Shift doctor", "agents", NOW, lab=True)
        self.assertEqual(e["labels"], ["queued", "board:todo", "repo:app", schedroute.LAB_LABEL])
        self.assertNotIn(schedroute.LAB_LABEL, self.entry()["labels"], "only a lab check's finding")
        line = trackeritems.item(e["identity"], "OPS", e["title"], e["text"], e["labels"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:shift-doctor", fx.TICK_RUN, line, "n"), user=ACTIONS_BOT)])
        self.gh.state_issue(schedroute.FINDINGS_TITLE, 10, [
            fx.comment(schedroute.finding_line(e["identity"], "plane", ITEM_ID, "OPS-12", fx.TICK_RUN), user=ACTIONS_BOT)])
        p = self.plan(self.docs([e["title"]]))
        (copy,) = [a for a in p["actions"] if a["type"] == trackers.PLANE.action and a.get("how") == "finding"]
        self.assertIs(copy.get("lab"), True)

    def test_where_each_jobs_findings_stand(self):
        e = self.entry()
        line = trackeritems.item(e["identity"], "OPS", e["title"], e["text"], e["labels"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:funnel-doctor", fx.TICK_RUN, line, "n"),
                                                      user=ACTIONS_BOT, at=fx.ago(hours=30))])
        work = self.plan(self.docs([]))["report_work"]
        self.assertEqual(work["funnel-doctor"]["filed"], 1)
        self.assertEqual(work["funnel-doctor"]["started"], 0)
        self.assertEqual(len(work["funnel-doctor"]["waiting"]), 1)


def issue(number, title, *labels, hours=48, user=ACTIONS_BOT, body="A finding."):
    at = (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"number": number, "title": title, "labels": [{"name": l} for l in labels], "user": {"login": user}, "body": body,
            "created_at": at, "updated_at": at}


FILED = 'A finding.\n\n---\nFiled by the scheduled job "{}" on 2026-11-20.'


class Migration(unittest.TestCase):
    """The tick moves every open schedule issue of the control repository,
    PER_TICK a tick: a tracker ticket, a closed digest pointing at its
    job's rolling page, or closed as fixed or outdated. Nothing deleted."""

    def moves(self, *issues, context=None, per_tick=None):
        ctx = {"tracker": True, "pages": {"schedule:ui-scout": 900}, "doctors": {"Shift doctor"}, "held": {77}} if context is None else context
        return {d["number"]: (d["move"], d["into"]) for d in pile.decide({i["number"]: i for i in issues}, NOW, (ACTIONS_BOT,), per_tick, ctx)}

    def test_digests_close_into_the_rolling_page_and_the_newest_closes_too(self):
        got = self.moves(issue(10, "UI scout: 2026-12-07", "digest", "schedule:ui-scout"), issue(11, "UI scout: 2026-12-08", "digest", "schedule:ui-scout"),
                         issue(20, "Shift doctor: 1", "digest", "schedule:shift-doctor"), issue(21, "Shift doctor: 2", "digest", "schedule:shift-doctor"))
        self.assertEqual(got, {10: ("page", 900), 11: ("page", 900), 20: ("outdated", 0), 21: ("outdated", 0)},
                         "never superseded by #21, which closes too")

    def test_a_supersede_never_points_at_an_issue_the_pile_closes(self):
        """A business's pile on 2026-12-10: #33 and #65 were closed as
        superseded by #95 (Funnel doctor 12-01, failed), which the pass then
        closed as outdated. The whole pile is planned first: what every
        digest of a job closes into is what survives, the job's rolling page,
        else nothing (each is what the newest is: outdated)."""
        digests = [issue(n, f"Funnel doctor: 12-0{i + 1}" + (" (failed)" if n == 95 else ""), "digest", "schedule:funnel-doctor")
                   for i, n in enumerate((33, 65, 95))]
        got = self.moves(*digests)
        self.assertEqual(got, {33: ("outdated", 0), 65: ("outdated", 0), 95: ("outdated", 0)})
        # The same in batches: the first takes #33 alone, and still points nowhere #95's move closes.
        self.assertEqual(self.moves(*digests, per_tick=1), {33: ("outdated", 0)})
        # With the job's rolling page, every one points at the page.
        ctx = {"tracker": True, "pages": {"schedule:funnel-doctor": 900}, "doctors": set(), "held": set()}
        self.assertEqual(self.moves(*digests, context=ctx), {33: ("page", 900), 65: ("page", 900), 95: ("page", 900)})
        # Without a tracker the newest stays open, and the others point at it.
        self.assertEqual(self.moves(*digests, context={}), {33: ("supersede", 95), 65: ("supersede", 95)})

    def test_a_merge_points_at_what_stays_or_rides_with_the_tracker_item(self):
        # The newest of the same finding closes as outdated: the older ones close the same way, not into it.
        old = [issue(n, "Friction: report does not match what ran (2026-11-1%d)" % n, "agent-filed", body=FILED.format("Model watch"), hours=24 * 20)
               for n in (40, 41)]
        self.assertEqual(self.moves(*old), {40: ("outdated", 0), 41: ("outdated", 0)})
        # A doctor's newest is fixed but an older one it still holds stays open: the duplicate merges into the one that stays.
        got = self.moves(issue(70, "Lab disk full", "for:lead", body=FILED.format("Shift doctor"), hours=2),
                         issue(77, "Lab disk full", "for:lead", body=FILED.format("Shift doctor")),
                         issue(78, "Lab disk full", "for:lead", body=FILED.format("Shift doctor")), context={"tracker": True, "doctors": {"Shift doctor"},
                                                                                                           "held": {70}})
        self.assertEqual(got, {77: ("fixed", 0), 78: ("fixed", 0)}, "#70 stays: what is fixed closes on its own")
        # A day old, the held one is filed in the tracker and still nothing points at a closed issue.
        got = self.moves(issue(70, "Lab disk full", "for:lead", body=FILED.format("Shift doctor")),
                         issue(78, "Lab disk full", "for:lead", body=FILED.format("Shift doctor")), context={"tracker": True, "doctors": {"Shift doctor"},
                                                                                                           "held": {70}})
        self.assertEqual(got, {70: ("file", 0), 78: ("fixed", 0)})
        # Nothing of it stays open: the newest is filed, and the older go with it into its tracker item, right after it.
        many = [issue(n, "Add a parser test", "agent-filed", body=FILED.format("Ideas filer"), hours=30) for n in (50, 51, 52)]
        plan = pile.decide({i["number"]: i for i in many}, NOW, (ACTIONS_BOT,), None, {"tracker": True, "doctors": set(), "held": set()})
        self.assertEqual([(d["number"], d["move"], d["into"], d.get("then")) for d in plan],
                         [(52, "file", 0, None), (50, "merge", 52, "file"), (51, "merge", 52, "file")])
        plan = pile.decide({i["number"]: i for i in many}, NOW, (ACTIONS_BOT,), 2, {"tracker": True, "doctors": set(), "held": set()})
        self.assertEqual(len(plan), 3, "a batch never splits a tracker item from what goes with it")

    def test_no_plan_points_at_an_issue_it_closes(self):
        pile_of = [issue(n, f"Funnel doctor: {n}", "digest", "schedule:funnel-doctor") for n in (1, 2, 3)]
        pile_of += [issue(n, f"Shift doctor: {n}", "digest", "schedule:shift-doctor") for n in (4, 5)]
        pile_of += [issue(n, "Add a parser test", "agent-filed", body=FILED.format("Ideas filer"), hours=30) for n in (6, 7)]
        pile_of += [issue(n, "Try a new model", "agent-filed", body=FILED.format("Model watch"), hours=24 * 20) for n in (8, 9)]
        pile_of += [issue(n, "Runner pool queued", "for:lead", body=FILED.format("Shift doctor")) for n in (10, 11)]
        pile_of += [issue(n, "Same thing again", "for:lead", hours=h) for n, h in ((12, 48), (13, 2))]
        for ctx in ({"tracker": True, "pages": {"schedule:ui-scout": 900}, "doctors": {"Shift doctor"}, "held": {10}}, {}):
            plan = pile.decide({i["number"]: i for i in pile_of}, NOW, (ACTIONS_BOT,), None, ctx)
            closed = {d["number"] for d in plan}
            pointed = {d["into"] for d in plan if d["move"] in ("supersede", "merge") and not d.get("then")}
            self.assertFalse(pointed & closed, (ctx, plan))
            for d in plan:
                if d.get("then"):
                    self.assertEqual(next(x["move"] for x in plan if x["number"] == d["into"]), "file")

    def test_a_doctors_ticket_closes_as_fixed_unless_its_finding_still_holds_it(self):
        got = self.moves(issue(76, "Runner pool queued", "for:lead", body=FILED.format("Shift doctor")),
                         issue(77, "Lab disk full", "for:lead", body=FILED.format("Shift doctor"), hours=2))
        self.assertEqual(got, {76: ("fixed", 0)})

    def test_old_job_tickets_are_not_needed_and_the_rest_are_filed(self):
        got = self.moves(issue(30, "Try a new model", "agent-filed", body=FILED.format("Model watch"), hours=24 * 20),
                         issue(31, "Add a parser test", "agent-filed", body=FILED.format("Ideas filer"), hours=30),
                         issue(32, "Coordinator: pins drift", "agent-filed", "for:coordinator", body=FILED.format("Ideas filer"), hours=30))
        self.assertEqual(got, {30: ("outdated", 0), 31: ("file", 0), 32: ("file", 0)})

    def test_without_a_tracker_the_pile_is_as_before(self):
        got = self.moves(issue(10, "UI scout: 1", "digest", "schedule:ui-scout"), issue(11, "UI scout: 2", "digest", "schedule:ui-scout"),
                         issue(32, "Coordinator: pins drift", "for:coordinator", body=FILED.format("Ideas filer")), context={})
        self.assertEqual(got, {10: ("supersede", 11)})

    def test_in_batches(self):
        many = [issue(n, f"UI scout: {n}", "digest", "schedule:ui-scout") for n in range(100, 160)]
        self.assertEqual(len(self.moves(*many, per_tick=pile.PER_TICK)), pile.PER_TICK)
        self.assertEqual(len(self.moves(*many)), 60, "the dry run sees every move")

    def test_the_tick_files_a_jobs_ticket_as_a_finding_and_says_where_it_went(self):
        p = planner._Planner.__new__(planner._Planner)
        p.unlisted, p.now, p.actions, p.tracker_notes = set(), NOW, [], []
        p.cfg = mock.Mock(bot_login="acme-bot[bot]", org="acme", control_repo="control")
        p.docs, p.tracker_lines, p.schedule_list, p.ticket_lines = {}, [], [], {}
        p.hold_to_catalog = lambda kind, project, key, labels, fields: ([l for l in labels if trackeritems.system_label(l)], {})
        p.open_issues = {"control": {31: issue(31, "Add a parser test", "agent-filed", body=FILED.format("Ideas filer"), hours=30),
                                     12: issue(12, "UI scout: 2", "digest", "schedule:ui-scout")}}
        p.pile_context = lambda issues: {"tracker": True, "pages": {"schedule:ui-scout": 900}, "doctors": set(), "held": set()}
        p.act = lambda type_, why, **fields: p.actions.append({"type": type_, "why": why, **fields})
        with mock.patch.object(trackeritems, "target", lambda cfg: ("plane", "OPS")):
            p.handle_pile()
        [filed] = [a for a in p.actions if a["type"] == "file_tracker_item"]
        self.assertRegex(filed["item"]["key"], r"\Afinding/[0-9a-f]{16}/" + (NOW - timedelta(hours=30)).strftime("%Y%m%d") + r"\Z", "keyed by the day it was first filed")
        self.assertEqual(filed["source"], "schedule:ideas-filer")
        closes = {a["number"]: a for a in p.actions if a["type"] == "pile_close"}
        self.assertIn(filed["item"]["key"], closes[31]["comment"])
        self.assertIn("#900", closes[12]["comment"])
        self.assertIn("nothing is deleted", closes[31]["comment"].lower())


    def test_the_tick_closes_a_duplicate_into_the_tracker_item_not_the_closed_issue(self):
        p = planner._Planner.__new__(planner._Planner)
        p.unlisted, p.now, p.actions, p.tracker_notes = set(), NOW, [], []
        p.cfg = mock.Mock(bot_login="acme-bot[bot]", org="acme", control_repo="control")
        p.docs, p.tracker_lines, p.schedule_list, p.ticket_lines = {}, [], [], {}
        p.hold_to_catalog = lambda kind, project, key, labels, fields: ([l for l in labels if trackeritems.system_label(l)], {})
        p.open_issues = {"control": {n: issue(n, "Add a parser test", "agent-filed", body=FILED.format("Ideas filer"), hours=30) for n in (50, 51)}}
        p.pile_context = lambda issues: {"tracker": True, "pages": {}, "doctors": set(), "held": set()}
        p.act = lambda type_, why, **fields: p.actions.append({"type": type_, "why": why, **fields})
        with mock.patch.object(trackeritems, "target", lambda cfg: ("plane", "OPS")):
            p.handle_pile()
        [filed] = [a for a in p.actions if a["type"] == "file_tracker_item"]
        closes = [a for a in p.actions if a["type"] == "pile_close"]
        self.assertEqual([(a["number"], a["move"]) for a in closes], [(51, "file"), (50, "merge")])
        self.assertIn(filed["item"]["key"], closes[1]["comment"], "the duplicate points at the tracker item")
        self.assertNotIn("Merged into #51", closes[1]["comment"])


class DoctorChecks(unittest.TestCase):
    def github(self, issues=(), work=None):
        return {"taken_at": "2026-12-09T09:00:00Z", "control_repo": "agents",
                "schedule_filing": {"tracker": "plane", "issues": list(issues), "report_work": work}}

    def test_a_job_that_files_a_github_issue_is_an_alarm(self):
        [f] = doctor.check_schedule_filing(self.github([{"repo": "app", "number": 4, "title": "X", "url": "u"}]))
        self.assertEqual((f.check, f.lane, f.action), ("schedule_filing", "coordinator", "ticket"))
        self.assertEqual(doctor.check_schedule_filing(self.github()), [])
        self.assertEqual(doctor.check_schedule_filing({"taken_at": "2026-12-09T09:00:00Z", "schedule_filing": {"tracker": ""}}), [],
                         "GitHub is the tracker: nothing to say")

    def test_findings_waiting_a_day_with_no_work_go_to_the_lead_never_a_founder(self):
        work = {"funnel-doctor": {"filed": 3, "started": 0, "ended_unused": 0, "waiting": [{"title": "Upload fails", "ref": "OPS-12", "hours": 30}]},
                "busy": {"filed": 3, "started": 1, "ended_unused": 0, "waiting": [{"title": "x", "ref": "OPS-1", "hours": 30}]}}
        [f] = doctor.check_report_work(self.github(work=work))
        self.assertEqual((f.key, f.lane), ("report_work:funnel-doctor", "lead"))
        for words in ("already done, with the evidence", "not needed, with the reason", "a ghost starts", "Nothing here goes to a founder"):
            self.assertIn(words, f.ticket_body, words)

    def test_a_job_whose_findings_keep_ending_unused_is_tuned_or_retired_by_the_lead(self):
        work = {"model-watch": {"filed": 9, "started": 1, "ended_unused": 7, "waiting": []}}
        [f] = doctor.check_report_work(self.github(work=work))
        self.assertEqual((f.key, f.lane), ("report_unused:model-watch", "lead"))
        self.assertIn("schedules/model-watch.md", f.ticket_body)
        self.assertIn("retire it", f.ticket_body)

    def test_no_check_of_this_work_lands_on_the_owners_lane(self):
        work = {"a": {"filed": 9, "started": 0, "ended_unused": 9, "waiting": [{"title": "x", "ref": "OPS-1", "hours": 30}]}}
        found = doctor.check_report_work(self.github(work=work)) + doctor.check_schedule_filing(self.github([{"repo": "app", "number": 1}]))
        self.assertTrue(found)
        self.assertFalse([f for f in found if f.lane == "owner"])
        for f in found:
            _where, labels = schedroute.route(f.repo, f.ticket_body, "agents", lane=f.lane)
            self.assertFalse({"needs-owner", "needs-founder"} & set(labels))

    def test_the_checks_are_registered(self):
        names = [name for name, _check in doctor.CHECKS]
        self.assertIn("schedule_filing", names)
        self.assertIn("report_work", names)
        self.assertIn("schedule_filing", schedules.DOCTOR_CHECKS)
        self.assertIn("report_work", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
