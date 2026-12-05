"""A ticket held because a ghost needs a protected file (decision
20261202-180000, replacing "only a person opens a file"): a gated engine
path or an existing test is VECTOR's to open or re-scope; a file no line
opens is a builder's; "Needs you" holds only the founders' list. On 2 Dec
2026 the owner saw 14 "Needs you" cards, nearly all "a ghost needs <file>
opened". No network."""

import json
import re
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import act
from agentlib import grants, markers, planner, preflight, unstick
from agentlib import kept as kept_mod

import test_unstick as tu

TREE = ["tests/test_parser.py", "src/parser.py", "AGENTS.md", "pytest.ini", ".github/workflows/ci.yml"]
OPEN_WHY = "The ticket asks for a test of the new empty-file case, which belongs in the existing parser test."


def lead_plan(gh, requests=(), cfg=None):
    policy = tu.pol()
    return planner.build_plan(cfg or fx.cfg(), gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                              lead={"requests": list(requests), "policy": policy, "autostart": True})


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


class Held(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.trees = {"app": TREE}

    def issue(self, number, body, title="Keep the parser's last line"):
        self.gh.add_issue("app", number, labels=("agent-ready",))
        item = self.gh.items["app"][-1]
        item.update(title=title, body=body, user={"login": "mallory"})
        return item

    def test_a_test_file_goes_to_vector_and_its_comment_waits_for_no_founder(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        p = lead_plan(self.gh)
        self.assertEqual(actions(p, "work"), [])
        (wait,) = [w for w in p["waiting"] if w.get("number") == 7]
        self.assertEqual(wait["kind"], preflight.WAIT_KIND)
        (note,) = actions(p, "note")
        self.assertIn("VECTOR, who leads the shift, reads what this ticket needs", note["comment"])
        self.assertIn("Nothing here waits for a founder", note["comment"])
        (entry,) = [e for e in p["unstick_queue"] if e["card"] == "app#7"]
        self.assertEqual((entry["class"], entry["moves"]), ("needs_file", ["open", "narrow"]))
        self.assertIn("tests/test_parser.py", entry["stop"])

    def test_vectors_open_grants_that_one_file_with_its_reason(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        p = lead_plan(self.gh, [tu.request("app#7", move="open", text=tu.body(why=OPEN_WHY))])
        (grant,) = actions(p, "grant")
        self.assertEqual((grant["path"], grant["by"], grant["reason"]), ("tests/test_parser.py", "lead", OPEN_WHY))
        (move,) = actions(p, "unstick")
        self.assertEqual((move["move"], move["klass"], move["reset"]), ("open", "needs_file", False))
        self.assertTrue(move["line"].startswith("VECTOR opened tests/test_parser.py for this ticket"))
        self.assertIn("app", p["write_repos"])
        # The next tick, with the grant line and the Unstick line written: it starts.
        self.gh.state_issue("Grants", 90, [fx.comment(grants.line("app", 7, grant["epoch"], grant["path"], fx.TICK_RUN, OPEN_WHY, "lead"),
                                                       user=ACTIONS_BOT, at=fx.ago(minutes=5))])
        self.assertEqual([a["issue"] for a in actions(lead_plan(self.gh), "work")], [7])

    def test_vector_may_re_scope_instead_and_the_text_no_longer_holds_it(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        text = tu.body(why="The fix is in src/parser.py; a new test file covers it, the existing test stays as it is.",
                       done="A new test file shows the parser keeps a file's last line.")
        entry = lead_plan(self.gh)["unstick_queue"][0]
        text = json.dumps(dict(json.loads(text), **{key: entry[key] for key in unstick.TASK_FIELDS}))
        p = lead_plan(self.gh, [tu.request("app#7", move="narrow", text=text)])
        (move,) = actions(p, "unstick")
        self.assertEqual((move["move"], move["klass"]), ("narrow", "needs_file"))
        self.assertEqual(actions(p, "grant"), [])
        line = unstick.comment(("app", 7), "needs_file", "narrow", False, "issue", 0, "d" * 32, fx.TICK_RUN, json.loads(text), None)
        self.gh.state_issue("Unstick", 88, [fx.comment(line, user=ACTIONS_BOT, at=markers.iso(NOW))])
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=markers.iso(NOW))]
        self.assertEqual([a["issue"] for a in actions(lead_plan(self.gh), "work")], [7], "re-scoped: it starts, and the checks still judge it")

    def test_aged_narrow_restarts_the_lookup_without_opening_the_engine_file(self):
        self.gh.trees[fx.CONTROL] = ["scripts/work.py"]
        self.gh.add_issue(fx.CONTROL, 1141)
        item = self.gh.items[fx.CONTROL][-1]
        original = "Hand prior per-file review findings to the writer in scripts/work.py."
        item["body"] = original
        fields = {"why": "Build and test the per-file lookup separately.",
                  "done_when": "Tests verify that the lookup returns only matching paths without changing scripts/work.py.", "title": ""}
        line = unstick.comment((fx.CONTROL, 1141), "aged", "narrow", False, "issue", 0, "d" * 32, fx.TICK_RUN, fields, None)
        self.gh.state_issue("Unstick", 88, [fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=5))])

        p = lead_plan(self.gh, cfg=fx.gated_cfg())

        self.assertEqual(actions(p, "work"), [], "a legacy narrowing cannot authorize a fresh task")
        self.assertEqual(actions(p, "grant"), [])
        fields.update(task_card=f"{fx.CONTROL}#1141", task_hash=markers.task_hash(item["title"], original), task_at=fx.ago(minutes=5))
        line = unstick.comment((fx.CONTROL, 1141), "aged", "narrow", False, "issue", 0, "e" * 32, fx.TICK_RUN, fields, None)
        self.gh.comment_map[(fx.CONTROL, 88)].append(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=5)))
        self.gh.events[(fx.CONTROL, 1141)] = [fx.labeled("agent-ready", at=fx.ago(minutes=1))]
        p = lead_plan(self.gh, cfg=fx.gated_cfg())

        self.assertEqual([(a["repo"], a["issue"]) for a in actions(p, "work")], [(fx.CONTROL, 1141)])
        self.assertEqual(actions(p, "grant"), [], "narrowing never grants the engine file")
        self.assertEqual(item["body"], original, "the original acceptance remains on the ticket")

    def test_only_the_latest_trusted_issue_narrowing_avoids_the_named_file_hold(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        fields = {"why": "Use a new test instead.", "done_when": "A new test proves the last line is kept.", "title": ""}
        line = unstick.comment(("app", 7), "aged", "narrow", False, "issue", 0, "d" * 32, fx.TICK_RUN, fields, None)
        narrow = fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=5))
        later = tu.ledger_line("app#7", klass="aged", move="rule", reset=False, at=fx.ago(minutes=1), id=2)
        cases = {
            "superseded": [narrow, later],
            "superseded file hold": [dict(narrow, body=line.replace("class=aged", "class=needs_file")), later],
            "other issue": [dict(narrow, body=line.replace("app#7", "app#8"))],
            "other repository": [dict(narrow, body=line.replace("app#7", "other#7"))],
            "pull request": [dict(narrow, body=line.replace("where=issue pr=0", "where=pr pr=9"))],
            "untrusted author": [dict(narrow, user={"login": "mallory"})],
            "edited": [dict(narrow, updated_at=fx.ago(minutes=4))],
            "unknown run": [dict(narrow, body=line.replace(f"run={fx.TICK_RUN}", "run=987654"))],
            "missing acceptance": [dict(narrow, body=line.replace(fields["done_when"], ""))],
        }
        self.gh.state_issue("Unstick", 88, [])
        for case, comments in cases.items():
            with self.subTest(case=case):
                self.gh.comment_map[(fx.CONTROL, 88)] = comments
                p = lead_plan(self.gh)
                self.assertEqual(actions(p, "work"), [])
                self.assertEqual(actions(p, "grant"), [])
                expected = "scope" if case in ("superseded", "superseded file hold", "missing acceptance") else preflight.WAIT_KIND
                self.assertEqual([w["kind"] for w in p["waiting"] if w.get("number") == 7], [expected])

    def test_a_file_no_line_opens_goes_to_a_builder_never_the_founders_or_vector(self):
        self.issue(7, "Add the lint step to .github/workflows/ci.yml.")
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "ACME")):
            p = lead_plan(self.gh)
        (builder,) = actions(p, "for_builder")
        self.assertEqual((builder["repo"], builder["number"], builder["path"]), ("app", 7, ".github/workflows/ci.yml"))
        self.assertIn("A builder takes this", builder["comment"])
        (item,) = actions(p, "file_tracker_item")
        self.assertEqual(item["item"]["key"], "builder/app/7")
        self.assertEqual(item["item"]["labels"], ["for:coordinator", "repo:app"])
        self.assertEqual([e for e in p["unstick_queue"] if e["card"] == "app#7"], [], "never VECTOR's")
        (wait,) = [w for w in p["waiting"] if w.get("number") == 7]
        self.assertEqual(wait["kind"], "for-builder")
        self.assertIn("app", p["write_repos"])
        # A file that instructs agents is a builder's too.
        self.gh.items["app"].clear()
        self.issue(8, "Say in AGENTS.md that the parser keeps last lines.")
        self.assertEqual([a["number"] for a in actions(lead_plan(self.gh), "for_builder")], [8])

    def test_a_ghost_stopped_by_a_closed_file_goes_to_a_builder_not_to_vector(self):
        """2 Dec 2026: ghosts stopped on broker/broker.py and said so in their
        own words (control#886, #892, #934, #1026); each waited as "blocked on
        a question" for VECTOR, when only a builder could move it."""
        self.issue(12, "Run the lint step on every pull request.")
        self.gh.items["app"][-1]["labels"].append({"name": "agent-blocked"})
        self.gh.comment_map[("app", 12)] = [fx.comment(
            unstick.BLOCKED_WORDS + ", and why:\n\n> It requires changing .github/workflows/ci.yml:12. "
            "scripts/agentlib/controlpaths.py:47 marks the file CONTROL_CLOSED.", user=fx.BOT, at=fx.ago(hours=1))]
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "ACME")):
            p = lead_plan(self.gh)
        (builder,) = actions(p, "for_builder")
        self.assertEqual((builder["number"], builder["path"]), (12, ".github/workflows/ci.yml"), "the file, not the list that names it")
        self.assertIn("agent-blocked", builder["labels"])
        self.assertEqual([e for e in p["unstick_queue"] if e["card"] == "app#12"], [], "never VECTOR's")
        (wait,) = [w for w in p["waiting"] if w.get("number") == 12]
        self.assertEqual(wait["kind"], "for-builder")

    def test_a_stop_that_names_a_closed_file_only_for_context_stays_vectors(self):
        self.issue(12, "Run the lint step on every pull request.")
        self.gh.items["app"][-1]["labels"].append({"name": "agent-blocked"})
        self.gh.comment_map[("app", 12)] = [fx.comment(
            unstick.BLOCKED_WORDS + ", and why:\n\n> A person must choose which linter: the job in .github/workflows/ci.yml:3 runs either.",
            user=fx.BOT, at=fx.ago(hours=1))]
        p = lead_plan(self.gh)
        self.assertEqual(actions(p, "for_builder"), [])
        (entry,) = [e for e in p["unstick_queue"] if e["card"] == "app#12"]
        self.assertEqual(entry["class"], "blocked")

    def test_every_blocked_stop_is_read_in_turn_not_the_same_twelve(self):
        """3 Dec 2026: of 46 blocked tickets the same first twelve were read
        every tick, and control#1234, whose stop asked for a builder, waited
        for VECTOR as a question, never read."""
        self.check_stop_rotation(30, 10)

    def test_blocked_stops_rotate_when_ticks_skip_or_repeat_clock_slots(self):
        for minutes in (20, 0):
            with self.subTest(minutes=minutes):
                self.setUp()
                self.check_stop_rotation(24, minutes)

    def check_stop_rotation(self, count: int, minutes: int) -> None:
        self.gh.kept = kept_mod.Kept(fx.ORG, fx.CONTROL, "agent-state", ACTIONS_BOT)
        for number in range(1, count + 1):
            self.issue(number, "Run the lint step on every pull request.")
            self.gh.items["app"][-1]["labels"].append({"name": "agent-blocked"})
            why = (f"ticket {number}: it requires changing .github/workflows/ci.yml:12, which controlpaths.py marks CONTROL_CLOSED." if number == count
                   else f"ticket {number}: a person must choose which linter.")
            self.gh.comment_map[("app", number)] = [fx.comment(unstick.BLOCKED_WORDS + ", and why:\n\n> " + why, user=fx.BOT, at=fx.ago(hours=1))]
        stopped_on = preflight.stopped_on
        read, builders = [], []
        for tick in range((count + planner.BLOCKED_READS - 1) // planner.BLOCKED_READS):
            seen = []
            def spy(text, *rest):
                seen.append(int(re.search(r"ticket (\d+):", text).group(1)))
                return stopped_on(text, *rest)
            with mock.patch.object(planner.preflight, "stopped_on", side_effect=spy), \
                 mock.patch.object(planner.trackeritems, "target", return_value=("plane", "ACME")):
                p = planner.build_plan(fx.cfg(), self.gh, NOW + timedelta(minutes=minutes * tick), 2, (),
                                       ghost_policy={"policy": tu.pol(), "autostart": True}, lead={"requests": [], "policy": tu.pol(), "autostart": True})
            self.assertLessEqual(len(set(seen)), planner.BLOCKED_READS, "the bound a tick holds")
            read += seen
            builders += [a["number"] for a in actions(p, "for_builder")]
            self.gh.kept.stops.finish(True)
            self.gh.kept, why = kept_mod.Kept.load(json.loads(json.dumps(self.gh.kept.dump(tick))), fx.ORG, fx.CONTROL, "agent-state", ACTIONS_BOT)
            self.assertEqual(why, "")
        self.assertEqual(sorted(set(read)), list(range(1, count + 1)), "every stop read within the bounded number of completed plans")
        self.assertEqual(builders, [count], "the one stopped by a closed file is a builder's")

    def test_what_a_stop_says_is_closed(self):
        said = preflight.said_closed
        self.assertEqual(said("Needs broker/broker.py:10779 changed. scripts/agentlib/controlpaths.py:80 marks it CONTROL_CLOSED."), ["broker/broker.py"])
        self.assertEqual(said("Route it to a builder: scripts/agentlib/controlpaths.py lists the file."), ["scripts/agentlib/controlpaths.py"],
                         "the list itself, when it is the only closed file named")
        self.assertEqual(said("src/parser.py is CONTROL_CLOSED, it says."), [], "not on the closed list")
        self.assertEqual(said("The job in broker/broker.py runs it; a person must choose."), [], "no word that it is closed or a builder's")

    def test_a_ghost_stopped_for_a_test_file_is_vectors_to_open(self):
        """2 Dec 2026: 13 blocked and stuck tickets waited for a file to be
        opened, and a blocked stop was offered only rule, narrow or drop."""
        self.issue(12, "Keep the last line.")
        self.gh.items["app"][-1]["labels"].append({"name": "agent-blocked"})
        self.gh.comment_map[("app", 12)] = [fx.comment(
            unstick.BLOCKED_WORDS + ", and why:\n\n> The fix needs the existing parser test changed.\n\nagent-may-edit: tests/test_parser.py",
            user=fx.BOT, at=fx.ago(hours=1))]
        p = lead_plan(self.gh)
        (wait,) = [w for w in p["waiting"] if w.get("number") == 12]
        self.assertEqual(wait["kind"], preflight.WAIT_KIND)
        (entry,) = [e for e in p["unstick_queue"] if e["card"] == "app#12"]
        self.assertEqual((entry["class"], entry["moves"]), ("needs_file", ["open", "narrow"]))
        self.assertIn("tests/test_parser.py", entry["stop"])
        self.assertEqual(actions(p, "for_builder"), [], "a file a grant may open is not a builder's")

    def test_a_stop_asking_for_a_file_vector_cannot_open_stays_a_builders(self):
        self.issue(12, "Run lint.")
        self.gh.items["app"][-1]["labels"].append({"name": "agent-blocked"})
        self.gh.comment_map[("app", 12)] = [fx.comment(unstick.BLOCKED_WORDS + ", and why:\n\nagent-may-edit: .github/workflows/ci.yml",
                                                       user=fx.BOT, at=fx.ago(hours=1))]
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "ACME")):
            p = lead_plan(self.gh)
        self.assertEqual([a["path"] for a in actions(p, "for_builder")], [".github/workflows/ci.yml"])
        self.assertEqual([e for e in p["unstick_queue"] if e["card"] == "app#12"], [])

    def test_without_the_lead_it_is_as_before(self):
        self.issue(7, "Raise the timeout in pytest.ini.")
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2)
        self.assertIn("Two ways on", actions(p, "note")[0]["comment"])
        self.assertEqual(actions(p, "for_builder"), [])


class Grants(unittest.TestCase):
    def test_vectors_grant_opens_a_gated_path_or_a_test_never_a_closed_one(self):
        control = fx.CONTROL
        self.assertTrue(grants.grantable("tests/test_parser.py", "app", control), "the tick's own grant never opens a test")
        self.assertEqual(grants.grantable("tests/test_parser.py", "app", control, "lead"), "")
        self.assertEqual(grants.grantable("scripts/agentlib/planner.py", control, control, "lead"), "")
        for path, repo in ((".github/workflows/ci.yml", "app"), ("broker/broker.py", control), ("AGENTS.md", "app")):
            self.assertTrue(grants.grantable(path, repo, control, "lead"), path)
        line = grants.line("app", 7, "20261127T190000Z", "tests/test_parser.py", 42, OPEN_WHY, "lead")
        (found,) = grants.lines([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((found["path"], found["by"]), ("tests/test_parser.py", "lead"))
        (old,) = grants.lines([fx.comment(grants.line("app", 7, "20261127T190000Z", "pytest.ini", 42, "x"), user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(old["by"], "tick")
        self.assertIn("VECTOR opened `tests/test_parser.py`", grants.note("tests/test_parser.py", "lead", OPEN_WHY))

    def test_the_move_and_its_line(self):
        self.assertEqual(unstick.allowed(False, True, "needs_file"), ("open", "narrow"))
        self.assertNotIn("open", unstick.allowed(False, True, "turned_down"))
        text = unstick.comment(("app", 7), "needs_file", "open", False, "issue", 0, "", 42, {"why": OPEN_WHY, "done_when": "", "title": ""}, None)
        (line,) = unstick.lines([fx.comment(text, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["class"], line["move"], line["why"]), ("needs_file", "open", OPEN_WHY))


class Acted(unittest.TestCase):
    def test_open_on_a_stopped_ticket_takes_its_stop_label_off_and_keeps_its_labelling(self):
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        actor = act.Actor(fx.cfg(), write, control, "main")
        actor.run({"actions": [
            {"type": "unstick", "repo": "app", "number": 9, "issue": 9, "card": "app#9", "klass": "needs_file", "move": "open", "reset": False,
             "where": "issue", "pr": 0, "request_id": "e" * 32, "fields": {"why": OPEN_WHY, "done_when": "", "title": ""},
             "labels": ["agent-ready", "agent-blocked"], "line": "VECTOR opened it.", "why": "x"}]})
        changed = [e for e in write.log if e[0] in ("remove_label", "add_labels") and e[2] == 9]
        self.assertEqual(changed, [("remove_label", "app", 9, "agent-blocked")], "the start label stays: the grant is for this labelling")

    def test_open_says_so_and_changes_no_label_and_a_builder_takes_the_start_label_off(self):
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        actor = act.Actor(fx.cfg(), write, control, "main")
        fields = {"why": OPEN_WHY, "done_when": "", "title": ""}
        actor.run({"actions": [
            {"type": "grant", "repo": "app", "issue": 7, "epoch": "20261127T190000Z", "path": "tests/test_parser.py", "reason": OPEN_WHY, "by": "lead",
             "why": "x"},
            {"type": "unstick", "repo": "app", "number": 7, "issue": 7, "card": "app#7", "klass": "needs_file", "move": "open", "reset": False,
             "where": "issue", "pr": 0, "request_id": "d" * 32, "fields": fields, "labels": ["agent-ready"], "line": "VECTOR opened it.", "why": "x"},
            {"type": "for_builder", "repo": "app", "number": 8, "path": ".github/workflows/ci.yml", "labels": ["agent-ready"],
             "comment": "A builder takes this.", "why": "x"}]})
        bodies = [e[3] for e in control.log if e[0] == "comment"]
        self.assertTrue(any("by=lead -->" in b for b in bodies), "the grant line, marked as VECTOR's")
        self.assertTrue(any("move=open" in b for b in bodies), "the Unstick line with its reason")
        self.assertEqual([e for e in write.log if e[0] in ("remove_label", "add_labels") and e[2] == 7], [], "open changes no label")
        self.assertIn(("remove_label", "app", 8, "agent-ready"), write.log)
        self.assertIn(("add_labels", "app", 8, ("agent-builder",)), write.log)


if __name__ == "__main__":
    unittest.main()
