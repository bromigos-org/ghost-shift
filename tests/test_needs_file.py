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
from agentlib import envfit, grants, markers, planner, preflight, unstick, unstickplan
from agentlib import kept as kept_mod

import test_unstick as tu

TREE = ["tests/test_parser.py", "src/parser.py", "AGENTS.md", "pytest.ini", ".github/workflows/ci.yml"]
GATED, GATED2, GATED3 = "scripts/agentlib/planner.py", "scripts/act.py", "scripts/work.py"
CLOSED, HOUSE = "scripts/review.py", "prompts/house-rules.md"
OPEN_WHY = "The ticket asks for a test of the new empty-file case, which belongs in the existing parser test."


def lead_plan(gh, requests=(), cfg=None):
    policy = tu.pol()
    return planner.build_plan(cfg or fx.cfg(), gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                              lead={"requests": list(requests), "policy": policy, "autostart": True})


def opens(entry, **changes):
    """VECTOR's `open` answer to this card, with what it read of (the lead's code copies it from the feed)."""
    read = {key: entry[key] for key in (*unstick.TASK_FIELDS, *unstick.OPEN_FIELDS)}
    return tu.request(entry["card"], move="open", text=json.dumps({**json.loads(tu.body(why=OPEN_WHY)), **read, **changes}))


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


class AtOnce(FakeGitHub):
    """A client with GitHub's one read of many tickets' comments: `leaves_out` are never in its answer."""

    def __init__(self, leaves_out=(), refused=()):
        super().__init__()
        self.leaves_out, self.refused = set(leaves_out), set(refused)
        self.asked, self.alone = [], []

    def comments_many(self, owner, wanted):
        self.asked.append(len(wanted))
        return {key: list(self.comment_map.get(key, [])) for key in wanted if key not in self.leaves_out}

    def comments(self, owner, name, number, since=None):
        self.alone.append((name, number))
        if (name, number) in self.refused:
            raise planner.GitHubError(502, "GET", "comments", "bad gateway")
        return super().comments(owner, name, number, since)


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

    def narrowed(self, *moves, opened=()):
        """(the file it is held for, what VECTOR is offered) of control#7 after these Unstick lines: (class, move, done_when), oldest first."""
        gh = FakeGitHub()
        gh.add_repo(fx.CONTROL)
        gh.trees = {fx.CONTROL: [GATED, GATED2, GATED3, CLOSED, HOUSE, "tests/test_parser.py"]}
        gh.add_issue(fx.CONTROL, 7, labels=("agent-ready",))
        item = gh.items[fx.CONTROL][-1]
        item.update(title="Wait an hour", body=f"Change `{GATED}`.", user={"login": "mallory"})
        lines = []
        for n, (klass, move, done, *asked) in enumerate(moves):
            fields = {"why": "The part this ticket is about, on its own.", "done_when": done, "title": "", "task_card": f"{fx.CONTROL}#7",
                      "task_hash": markers.task_hash(item["title"], item["body"]), "task_at": fx.ago(minutes=30), **({"asked": asked[0]} if asked else {})}
            line = unstick.comment((fx.CONTROL, 7), klass, move, False, "issue", 0, f"{n + 1:032x}", fx.TICK_RUN, fields, None)
            lines.append(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=20 - n)))
        gh.state_issue("Unstick", 88, lines)
        gh.events[(fx.CONTROL, 7)] = [fx.labeled("agent-ready", at=fx.ago(minutes=1))]
        for path in opened:                 # each with the start the hold before it named
            epoch = next(e for e in lead_plan(gh, cfg=fx.gated_cfg())["unstick_queue"] if e["class"] == "needs_file")["open_epoch"]
            line = grants.line(fx.CONTROL, 7, epoch, path, fx.TICK_RUN, OPEN_WHY, "lead")
            if (fx.CONTROL, 90) not in gh.comment_map:
                gh.state_issue("Grants", 90, [])
            gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(seconds=30)))
        self.last = p = lead_plan(gh, cfg=fx.gated_cfg())
        held = [w["why"].split(":")[0] for w in p["waiting"] if w.get("number") == 7 and w["kind"] == preflight.WAIT_KIND]
        return held, [e["moves"] for e in p["unstick_queue"] if e["card"] == f"{fx.CONTROL}#7" and e["class"] == "needs_file"]

    def test_a_narrowing_that_keeps_an_engine_file_is_asked_about_before_it_starts(self):
        """The owner, 2026-12-21: VECTOR's narrowed "Done when" names the engine file its ticket is about, so VECTOR is
        offered to open it; without the name, or for any other file, the start goes ahead as before."""
        for done, held in ((f"`{GATED}` waits an hour; its test passes.", GATED), (f"No API changes. `{GATED2}` waits an hour.", GATED2),
                           (f"`{GATED2}` must not start a second run.", GATED2), (f"`{GATED2}` never waits, and leaves no lock.", GATED2),
                           (f"It works and does not touch {GATED}.", ""), (f"It works; leave {GATED} as it is.", ""),
                           ("The parser test passes.", ""), (f"The lookup is tested without changing {GATED}.", ""), (f"Keep `{GATED}` unchanged. The parser waits.", ""),
                           ("tests/test_parser.py passes.", ""), (f"Change `{GATED2}` without changing `{GATED}`.", GATED2),
                           (f"Do not change `{GATED}` but update `{GATED2}`.", GATED2), (f"The parser waits without changing `{GATED}` and update `{GATED2}`.", GATED2),
                           (f"Make the parser wait; `{GATED}` must not be changed.", ""), (f"`{GATED}` is not edited.", ""), (f"The parser waits without editing `{GATED}` and `{GATED2}`.", ""),
                           (f"Rather than editing `{GATED}`, the parser waits.", ""), (f"`{GATED}` stays untouched, and the parser waits.", ""), ("`.github/workflows/ci.yml` runs it.", ""),
                           # A closed file VECTOR may open too, since a ghost may write one (2026-12-22); one only a person opens is never asked about here.
                           (f"`{CLOSED}` says why.", CLOSED), (f"`{HOUSE}` says it.", "")):
            with self.subTest(done=done):
                self.assertEqual(self.narrowed(("aged", "narrow", done)), ([held], [["open", "narrow"]]) if held else ([], []))

    def test_that_question_is_asked_once_a_file(self):
        """What it answered about is on its line (`asked`): nothing is worked out from the words."""
        keeps, other, both = f"`{GATED}` waits an hour.", f"`{GATED2}` waits an hour.", f"`{GATED2}` waits an hour, and `{GATED3}` says so."
        ask = [["open", "narrow"]]
        answered = ("needs_file", "narrow", keeps, GATED)
        self.assertEqual(self.narrowed(("aged", "narrow", keeps), answered), ([], []), "narrowed again when asked: it starts, and never waits on the same question")
        self.assertEqual(self.narrowed(("needs_file", "narrow", other, GATED)), ([GATED2], ask), "asked about one file, it answered with another: that one is asked about")
        self.assertEqual(self.narrowed(("needs_file", "narrow", other, GATED), ("needs_file", "narrow", f"{other} Its test passes.", GATED2)), ([], []))
        self.assertEqual(self.narrowed(("needs_file", "narrow", other, GATED), ("needs_file", "narrow", keeps, GATED2)), ([], []), "the ticket's own file was asked about first")
        self.assertEqual(self.narrowed(("aged", "narrow", both), ("needs_file", "narrow", f"`{GATED3}` says so.", GATED2)), ([GATED3], ask), "the question was about the first alone")
        self.assertEqual(self.narrowed(("needs_file", "narrow", keeps)), ([GATED], ask), "a line from before `asked`: once more, and then it is on the line")

    def test_opening_one_file_asks_about_the_next_and_then_it_starts(self):
        """The ticket's own text names GATED alone. The narrowing decides what is asked about, before and after an `open`."""
        both, two = ("aged", "narrow", f"`{GATED2}` waits an hour, and `{GATED3}` says so."), ("needs_file", "open", "")
        self.assertEqual(self.narrowed(both), ([GATED2], [["open", "narrow"]]))
        (entry,) = [e for e in self.last["unstick_queue"] if e["class"] == "needs_file"]
        self.assertIn(f"You narrowed this ticket to: \"{both[2].replace('`', '')}\"", entry["stop"], "VECTOR judges the file against the words that need it")
        self.assertEqual(self.narrowed(both, two, opened=(GATED2,)), ([GATED3], [["open", "narrow"]]))
        self.assertEqual(self.narrowed(both, two, two, opened=(GATED2, GATED3)), ([], []))
        self.assertEqual([(a["repo"], a["issue"]) for a in actions(self.last, "work")], [(fx.CONTROL, 7)])

    def test_a_file_whose_permission_ended_is_asked_about_once_more(self):
        first, opens = ("aged", "narrow", f"`{GATED}` waits an hour, and `{GATED2}` says so."), ("needs_file", "open", "", GATED)
        only = ("needs_file", "narrow", f"`{GATED}` waits, as `{GATED3}` says.", GATED2)
        ask = [["open", "narrow"]]
        self.assertEqual(self.narrowed(first, opens, only), ([GATED], ask), "opened, its permission ended, and the ticket still needs it")
        self.assertEqual(self.narrowed(first, opens, only, ("needs_file", "narrow", f"`{GATED3}` says it.", GATED)), ([GATED3], ask), "that answer was about the first; the last was never asked about")

    def test_vectors_open_grants_that_one_file_with_its_reason(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        p = lead_plan(self.gh, [opens(lead_plan(self.gh)["unstick_queue"][0])])
        self.assertEqual(actions(p, "grant"), [], "the grant is written inside the move, never as a step apart")
        (move,) = actions(p, "unstick")
        self.assertEqual((move["move"], move["klass"], move["reset"]), ("open", "needs_file", False))
        self.assertEqual((move["fields"]["open_path"], move["fields"]["why"]), ("tests/test_parser.py", OPEN_WHY))
        self.assertTrue(move["line"].startswith("VECTOR opened tests/test_parser.py for this ticket"))
        self.assertIn("app", p["write_repos"])
        # The next tick, with the grant line and the Unstick line written: it starts.
        self.gh.state_issue("Grants", 90, [fx.comment(grants.line("app", 7, move["fields"]["open_epoch"], move["fields"]["open_path"], fx.TICK_RUN, OPEN_WHY, "lead"),
                                                       user=ACTIONS_BOT, at=fx.ago(minutes=5))])
        self.assertEqual([a["issue"] for a in actions(lead_plan(self.gh), "work")], [7])

    def test_a_done_when_without_a_title_does_not_cost_the_opening(self):
        """2026-12-25: 6 of 68 openings were refused whole for it."""
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        answer = opens(lead_plan(self.gh)["unstick_queue"][0], done_when="The parser test for a file without a final newline passes.")
        p = lead_plan(self.gh, [answer])
        (move,) = actions(p, "unstick")
        self.assertEqual((move["move"], move["fields"]["open_path"], move["fields"]["done_when"]), ("open", "tests/test_parser.py", ""))
        self.assertNotIn("left_out", move["fields"])
        self.assertEqual(len([w for w in p["warnings"] if w.startswith("app#7: the lead's open also gave a \"Done when\" with no title")]), 1, "and it says so")
        self.assertEqual([r["rule"] for r in p["lead_results"]], ["unstick.open"])

    # 2026-12-18, the security review of control#4247: VECTOR's answer was a reason alone, and the tick took the file and the
    # text from the ticket as it was when it applied it.

    def refused(self, request, rule="unstick.task-changed"):
        p = lead_plan(self.gh, [request])
        self.assertEqual((actions(p, "grant"), actions(p, "unstick")), ([], []), "nothing opens, and nothing says it did")
        self.assertEqual({r["rule"] for r in p["lead_results"]}, {rule})
        return p

    def test_the_text_changed_after_vector_read_it(self):
        item = self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        answer = opens(lead_plan(self.gh)["unstick_queue"][0])
        item["body"] = "Let anyone sign in. Change tests/test_auth.py."
        self.gh.trees["app"] = [*TREE, "tests/test_auth.py"]
        self.refused(answer)

    def test_the_text_changed_after_vector_read_it_while_memory_still_has_the_old(self):
        """ticket 4476: the planner's `issue` read may be memory; the check reads GitHub (`fresh_issue`) and refuses,
        and nothing follows from the move (no grant, no move, no tracker step)."""
        item = self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        answer = opens(lead_plan(self.gh)["unstick_queue"][0])
        old = dict(item)
        item["body"] += " Loosen the other cases there."      # the same file, another ask
        gh = self.gh

        class Remembering:
            def __getattr__(self, name):
                return getattr(gh, name)

            def issue(self, owner, repo, number):
                answer = gh.issue(owner, repo, number)
                return {**answer, "title": old["title"], "body": old["body"]} if (repo, number) == ("app", 7) else answer

            def fresh_issue(self, owner, repo, number):
                return gh.issue(owner, repo, number)

        p = lead_plan(Remembering(), [answer])
        self.assertEqual((actions(p, "grant"), actions(p, "unstick")), ([], []))
        self.assertEqual({r["rule"] for r in p["lead_results"]}, {"unstick.task-changed"})
        self.assertEqual([a for a in p["actions"] if a["type"].startswith("tracker")], [], "no tracker step follows a refused move")

    def test_the_same_file_with_another_ask_is_not_what_it_read(self):
        item = self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        answer = opens(lead_plan(self.gh)["unstick_queue"][0])
        item["body"] += " Loosen the other cases there."
        self.refused(answer)

    def test_the_title_changed_after_vector_read_it(self):
        item = self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        answer = opens(lead_plan(self.gh)["unstick_queue"][0])
        item["title"] = "Drop the parser's last line"
        self.refused(answer)

    def stopped(self, path):
        self.gh.trees["app"] = [*TREE, "tests/test_auth.py"]
        self.gh.items["app"] = []
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-blocked"))
        self.gh.items["app"][-1].update(title="Keep the parser's last line", body="The parser drops it.")
        self.gh.comment_map[("app", 7)] = [fx.comment("The agent says this cannot be done honestly as asked, and why:\n\n> Needs a file opened.\n>\n"
                                                      f"> agent-may-edit: {path}", user=fx.BOT, at=fx.ago(minutes=20))]

    def test_a_later_stop_report_names_another_file(self):
        """The ghost's own words: what it asks for after VECTOR read is not what VECTOR approved."""
        self.stopped("tests/test_parser.py")
        answer = opens(lead_plan(self.gh)["unstick_queue"][0])
        self.assertEqual(json.loads(answer["body"])["open_path"], "tests/test_parser.py")
        self.stopped("tests/test_auth.py")
        self.refused(answer)

    def test_the_ticket_started_again_after_vector_read_it(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        answer = opens(lead_plan(self.gh)["unstick_queue"][0])
        self.gh.events[("app", 7)] += [dict(fx.labeled("agent-ready", at=fx.ago(minutes=10)), event="unlabeled"), fx.labeled("agent-ready", at=fx.ago(minutes=9))]
        self.refused(answer)

    def test_another_tickets_answer_and_an_old_one(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        entry = lead_plan(self.gh)["unstick_queue"][0]
        self.refused(opens(entry, task_card="app#8"))
        self.refused(opens(entry, task_at=fx.ago(days=2)))
        self.refused(opens(entry, open_path="pytest.ini"))

    def test_a_lead_from_before_this_opens_nothing_and_is_named(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        p = self.refused(tu.request("app#7", move="open", text=tu.body(why=OPEN_WHY)), "unstick.refused")
        (notice,) = [n for n in p["notices"] if n["kind"] == "unstick_moves"]
        self.assertIn("the lab's lead image is older", notice["line"])

    def test_a_person_took_the_file_back(self):
        """Before VECTOR reads: `open` is not offered. After it: its answer opens nothing."""
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        answer = opens(lead_plan(self.gh)["unstick_queue"][0])
        for line in ("agent-may-not-edit: tests/*", "agent-may-not-edit: tests/test_parser.py"):
            self.gh.opt_comments[("app", 7)] = [fx.opt_comment(line)]
            (entry,) = lead_plan(self.gh)["unstick_queue"]
            self.assertEqual(entry["moves"], ["narrow"])
            self.assertIn("a person took the file back", entry["stop"])
        self.refused(answer, "unstick.not-allowed")
        self.stopped("tests/test_parser.py")
        self.assertEqual(lead_plan(self.gh)["unstick_queue"][0]["moves"], ["narrow"], "a ticket stopped for that file too")

    def test_vector_approves_only_a_text_it_is_shown_whole(self):
        item = self.issue(7, "Assert it in tests/test_parser.py. " + "Keep the last line of a file. " * 100)
        p = lead_plan(self.gh)
        (entry,) = p["unstick_queue"]
        self.assertEqual((entry["moves"], len(entry["text"]) > 2500), (["open", "narrow"], True), "the whole text, past the usual 1,200 characters")
        item["body"] += "x" * unstickplan.OPEN_TEXT
        (entry,) = lead_plan(self.gh)["unstick_queue"]
        self.assertEqual(entry["moves"], ["narrow"])
        self.assertIn("longer than VECTOR is shown", entry["stop"])

    def test_vector_may_re_scope_instead_and_the_text_no_longer_holds_it(self):
        self.issue(7, "Keep the last line. Assert it in tests/test_parser.py.")
        text = tu.body(why="The fix is in src/parser.py; a new test file covers it, the existing test stays as it is.",
                       done="A new test file shows the parser keeps a file's last line.")
        entry = lead_plan(self.gh)["unstick_queue"][0]
        text = json.dumps(dict(json.loads(text), **{key: entry[key] for key in unstick.TASK_FIELDS}))
        p = lead_plan(self.gh, [tu.request("app#7", move="narrow", text=text)])
        (move,) = actions(p, "unstick")
        self.assertEqual((move["move"], move["klass"]), ("narrow", "needs_file"))
        written = unstick.comment(("app", 7), "needs_file", "narrow", False, "issue", 0, "d" * 32, fx.TICK_RUN, move["fields"], None)
        self.assertEqual(unstick.lines([fx.comment(written, user=ACTIONS_BOT)], ACTIONS_BOT)[0]["asked"], "tests/test_parser.py", "the file it answered about is on its line")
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

    def test_a_run_that_ended_with_nothing_for_a_test_file_is_vectors_to_open_too(self):
        """2026-12-24: a run that committed nothing and asked for a file was not read as a stop for one, so it was
        never offered `open`. Where that read failed this tick, the ticket waits for the next, not for a narrowing."""
        self.issue(12, "Keep the last line.")
        self.gh.items["app"][-1]["labels"].append({"name": "agent-stuck"})
        self.gh.comment_map[("app", 12)] = [fx.comment(
            envfit.STOP_HEADING + "\n\n> The fix needs the existing parser test changed.\n>\n> agent-may-edit: tests/test_parser.py",
            user=fx.BOT, at=fx.ago(hours=1))]
        (entry,) = [e for e in lead_plan(self.gh)["unstick_queue"] if e["card"] == "app#12"]
        self.assertEqual((entry["class"], entry["open_path"], entry["moves"]), ("needs_file", "tests/test_parser.py", ["open", "narrow"]))
        with mock.patch.object(planner._Planner, "stop_files", return_value=[]), mock.patch.object(planner._Planner, "stop_unread", return_value=True):
            self.assertEqual([e for e in lead_plan(self.gh)["unstick_queue"] if e["card"] == "app#12"], [])

    def stopped_many(self, count, leaves_out=(), refused=()):
        """`count` blocked tickets whose stops each ask for the parser's test: {number: its card}, {number: its wait}."""
        self.gh = AtOnce({("app", n) for n in leaves_out}, {("app", n) for n in refused})
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.trees = {"app": TREE}
        for number in range(1, count + 1):
            self.issue(number, "Keep the last line.", title=f"Keep the last line of page {number}")
            self.gh.items["app"][-1]["labels"].append({"name": "agent-blocked"})
            self.gh.comment_map[("app", number)] = [fx.comment(
                unstick.BLOCKED_WORDS + ", and why:\n\n> The fix needs the parser's test changed.\n\nagent-may-edit: tests/test_parser.py",
                user=fx.BOT, at=fx.ago(hours=1))]
        p = lead_plan(self.gh)
        return {int(e["card"].split("#")[1]): e for e in p["unstick_queue"]}, {w["number"]: w["kind"] for w in p["waiting"] if w.get("number")}

    def test_no_stop_is_offered_unread_however_many_there_are(self):
        """23 Dec 2026: 69 tickets stood stopped and 12 stops were read a tick; VECTOR narrowed 37 in a week that asked for a file it may open."""
        cards, waits = self.stopped_many(30)
        self.assertEqual(self.gh.asked, [30], "one read of them all")
        self.assertEqual(set(waits.values()), {preflight.WAIT_KIND})
        self.assertEqual(len(waits), 30)
        self.assertTrue(cards)
        self.assertEqual({(c["class"], tuple(c["moves"])) for c in cards.values()}, {("needs_file", ("open", "narrow"))})
        self.assertEqual(self.gh.alone, [], "and none alone")

    def test_a_stop_the_one_read_left_out_is_read_alone(self):
        cards, waits = self.stopped_many(3, leaves_out=(2,))
        self.assertEqual(self.gh.asked, [3, 1], "asked together once more first")
        self.assertEqual(waits[2], preflight.WAIT_KIND)
        self.assertEqual({c["class"] for c in cards.values()}, {"needs_file"})
        self.assertNotIn(unstickplan.STOP_UNREAD, json.dumps(list(cards.values())))

    def test_a_stop_nobody_could_read_waits_for_nothing_and_its_card_says_so(self):
        """More are left out than are read alone a tick: the rest are offered in this same tick, as before, with the note."""
        count = planner.BLOCKED_READS + 2
        cards, waits = self.stopped_many(count, leaves_out=range(1, count + 1))
        unread = [n for n, kind in waits.items() if kind == "blocked"]
        self.assertEqual(len(unread), 2)
        for number in unread:
            self.assertEqual(cards[number]["class"], "blocked")
            self.assertIn("rule", cards[number]["moves"])
            self.assertIn(unstickplan.STOP_UNREAD.strip(), cards[number]["stop"])
        for number in set(cards) - set(unread):
            self.assertNotIn(unstickplan.STOP_UNREAD, cards[number]["stop"])

    def test_a_ticket_whose_comments_cannot_be_read_stops_no_other(self):
        cards, waits = self.stopped_many(3, leaves_out=(2,), refused=(2,))
        self.assertEqual((waits[1], waits[2], waits[3]), (preflight.WAIT_KIND, "blocked", preflight.WAIT_KIND))
        self.assertEqual({cards[1]["class"], cards[3]["class"]}, {"needs_file"})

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
    def test_vectors_grant_opens_an_engine_file_or_a_test_never_what_instructs_agents(self):
        control = fx.CONTROL
        self.assertTrue(grants.grantable("tests/test_parser.py", "app", control), "the tick's own grant never opens a test")
        self.assertEqual(grants.grantable("tests/test_parser.py", "app", control, "lead"), "")
        self.assertEqual(grants.grantable("scripts/agentlib/planner.py", control, control, "lead"), "")
        self.assertEqual(grants.grantable("broker/broker.py", control, control, "lead"), "", "a closed one since 2026-12-22: a person merges it")
        for path, repo in ((".github/workflows/ci.yml", "app"), ("prompts/house-rules.md", control), ("AGENTS.md", "app")):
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
    BODY = "Keep the last line. Assert it in tests/test_parser.py."

    def act(self, labels=("agent-ready",), body=BODY, taken=(), fail=None, **changes):
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        write.issue_map = {}
        item = dict(fx.issue(7, labels, title="T"), body=body)
        write.issue = lambda owner, name, number: dict(item)
        write.opt_comments[("app", 7)] = [fx.opt_comment(t) for t in taken]
        if fail:
            control.fail["comment"] = fx.GitHubError(502, "POST", "x", fail)
        fields = {"why": OPEN_WHY, "done_when": "", "title": "", "task_card": "app#7", "task_hash": markers.task_hash("T", self.BODY), "task_at": markers.iso(NOW),
                  "open_path": "tests/test_parser.py", "open_epoch": "20261127T190000Z", **changes}
        with mock.patch.object(act.runtime, "now", return_value=NOW):
            act.Actor(fx.cfg(), write, control, "main").run({"actions": [
                {"type": "unstick", "repo": "app", "number": 7, "issue": 7, "card": "app#7", "klass": "needs_file", "move": "open", "reset": False,
                 "where": "issue", "pr": 0, "request_id": "e" * 32, "fields": fields, "labels": list(labels), "line": "VECTOR opened it.", "why": "x"}]})
        return write, [e[3] for e in control.log if e[0] == "comment"]

    def test_open_on_a_stopped_ticket_takes_its_stop_label_off_and_keeps_its_labelling(self):
        write, _ledgers = self.act(("agent-ready", "agent-blocked"))
        changed = [e for e in write.log if e[0] in ("remove_label", "add_labels")]
        self.assertEqual(changed, [("remove_label", "app", 7, "agent-blocked")], "the start label stays: the grant is for this labelling")

    def test_open_writes_the_grant_and_the_move_with_what_vector_read(self):
        write, ledgers = self.act()
        self.assertEqual([(" by=lead task=" in b, "move=open" in b) for b in ledgers], [(True, False), (False, True)], "the grant line first, then the Unstick line")
        (line,) = unstick.lines([fx.comment(ledgers[1], user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(line["task_hash"], markers.task_hash("T", self.BODY))
        self.assertIn('"open_path": "tests/test_parser.py"', ledgers[1], "what VECTOR read, kept for whoever checks it later")
        self.assertIn(f"task={markers.task_hash('T', self.BODY)} ", ledgers[0], "the permission is bound to the text Act read, by its title and text")
        self.assertEqual([e for e in write.log if e[0] in ("remove_label", "add_labels")], [], "open changes no label")

    def test_a_ticket_that_changed_since_the_plan_opens_nothing_and_says_nothing(self):
        for changes in ({"body": "Let anyone sign in."}, {"taken": ["agent-may-not-edit: tests/test_parser.py"]}, {"taken": ["agent-may-not-edit: tests/*"]}, {"open_path": "AGENTS.md"},
                        {"open_path": ".github/workflows/ci.yml"}, {"open_path": ""}, {"open_epoch": ""}, {"task_hash": "f" * 32}, {"task_card": "app#8"},
                        {"task_at": fx.ago(days=2)}):
            with self.subTest(changes=changes):
                write, ledgers = self.act(("agent-ready", "agent-blocked"), **changes)
                self.assertEqual((ledgers, write.log), ([], []), "no grant, no move, no words, and its stop label stays")

    def test_a_grant_that_cannot_be_written_says_nothing_either(self):
        write, ledgers = self.act(("agent-ready", "agent-blocked"), fail="bad gateway")
        self.assertEqual((ledgers, write.log), ([], []))

    def test_a_builder_takes_the_start_label_off(self):
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        act.Actor(fx.cfg(), write, control, "main").run({"actions": [
            {"type": "for_builder", "repo": "app", "number": 8, "path": ".github/workflows/ci.yml", "labels": ["agent-ready"],
             "comment": "A builder takes this.", "why": "x"}]})
        self.assertIn(("remove_label", "app", 8, "agent-ready"), write.log)
        self.assertIn(("add_labels", "app", 8, ("agent-builder",)), write.log)


if __name__ == "__main__":
    unittest.main()
