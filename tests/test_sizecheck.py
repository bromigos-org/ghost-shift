"""The size check (agentlib/sizecheck.py, agentlib/sizeplan.py; docs/how-it-works.md,
"The size check"): before a ticket's first start, and before a ticket the
reviewer sent back for the last time goes to a person, the lead's local
model reads it once and code decides from its one JSON answer: start it as
it is, split it into 2 to 4 smaller tickets that take the normal lanes, link
it to the ticket with the same outcome, or narrow it with what the reviews
objected to. Written to the Split ledger first, so a tick that dies at any
step is finished by the next.

Business-neutral: every fixture here is made up, nothing reads this
business's own files."""

import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_ghost_tickets as gt
import test_triage as tt
from fake_github import ACTIONS_BOT, NOW, FakeGitHub

import act
from agentlib import config, feed, ghosttickets, markers, planner, policy as policies, retro, sizecheck, ticketstyle

SPLIT = """split:
  enabled: true
  per_tick: {per_tick}
  per_day: {per_day}
  max_children: 4
  max_depth: 2
  wait_minutes: 30
  starts_per_day: 4
"""
LABELLED = fx.ago(minutes=10)          # the start label: fresh, so the check is waited for
EPOCH = markers.epoch_of(markers.parse_time(LABELLED))
KEY = f"size/app/12/{EPOCH}"
NARROW = f"narrow/app/12/{fx.EPOCH}"     # a ticket labelled an hour ago, turned down twice since


def pol(per_tick=2, per_day=6, on=True):
    return tt.policy(extra=SPLIT.format(per_tick=per_tick, per_day=per_day) if on else "")


def part(title, what="The parser reads the files people upload, one line at a time.", after=False, size=60, paths=None, kind="fix"):
    return {"title": title, "what": what, "why": "Large files take minutes to read today, and people give up and leave the page.",
            "done": "Reading the sample file of one million lines takes under two seconds in the timing test.", "size": size,
            "paths": ["src/parser.py"] if paths is None else paths, "kind": kind, "after": after}


PARTS = [part("Read uploaded files in large blocks"), part("Keep parsed files in a small cache", after=True),
         part("Let people read a file from the command line", what="A small command reads one file and prints how it parsed.", after=True)]


def answer(verdict="split", children=None, reason="It asks for three things: faster reads, a cache and a command.", of=0, count=None):
    children = list(PARTS if children is None and verdict == "split" else children or [])
    return json.dumps({"verdict": verdict, "reason": reason, "duplicate_of": of, "children": children,
                       "count": len(children) if count is None else count})


def size_request(key=KEY, decision="split", body=None, request_id="e" * 32):
    return {"request_id": request_id, "business": "acme", "kind": "size", "repo": key.split("/")[1], "title": "Size check: rework the parser",
            "body": answer() if body is None else body, "paths": [], "size": 1,
            "source": {"intake_id": "f" * 32, "provenance": "lead_size", "quote": "Size check: rework the parser"}, "agreement": "agreed",
            "decided_at": "2026-11-27T19:30:00Z", "target": "size", "key": key, "decision": decision}


def split_line(made=KEY, outcome="split", rule="split", depth=0, children=None, at=None, reason="It asks for three things.", of=0, dont=()):
    parts = children if children is not None else (judged()[2] if outcome in ("split", "narrow") else [])
    data = sizecheck.block(reason, parts, of, dont, len(parts), "Rework the parser and add a cache and a command")
    return fx.comment(sizecheck.comment(made, outcome, rule, depth, "e" * 32, fx.TICK_RUN, data, "note"), user=ACTIONS_BOT, at=at or fx.ago(minutes=20))


def judged(check=sizecheck.CHECK, body=None, **over):
    args = {"check": check, "repo": "app", "issue": 12, "title": "Rework the parser and add a cache and a command", "kind": "", "paths": (),
            "depth": 0, "split": pol().split, "max_lines": 1000, "policy": pol(), "candidates": set()}
    args.update(over)
    return sizecheck.judge(sizecheck.parse_answer(answer() if body is None else body), **args)


def of(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


class Policy(unittest.TestCase):
    def test_off_unless_a_business_switches_it_on(self):
        self.assertIsNone(tt.policy().split)
        self.assertIsNone(pol(on=False).split)
        self.assertIsNone(policies.parse(tt.POLICY + "split:\n  enabled: false\n  per_day: 3\n").split)
        found = pol().split
        self.assertEqual((found.per_tick, found.per_day, found.max_children, found.max_depth, found.wait_minutes, found.starts_per_day), (2, 6, 4, 2, 30, 4))

    def test_the_block_reads_strictly(self):
        for bad in ("split:\n  enabled: yes\n", "split:\n  enabled: true\n  max_children: 5\n", "split:\n  enabled: true\n  max_children: 1\n",
                    "split:\n  enabled: true\n  max_depth: 9\n", "split:\n  enabled: true\n  wait_minutes: 1\n", "split:\n  enabled: true\n  anything: 1\n",
                    "split:\n  enabled: false\n  per_tick: 99\n", "split: true\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                policies.parse(tt.POLICY + bad)

    def test_size_is_never_a_listed_kind(self):
        with self.assertRaises(policies.PolicyError):
            policies.parse(tt.POLICY.replace("kinds: [feature-large, release, migration, follow-up]", "kinds: [feature-large, release, size]"))

    def test_the_leads_reading_is_a_strict_request(self):
        made = size_request()
        self.assertEqual(policies.parse_request(made), made)
        for bad in (dict(made, target="triage"), dict(made, decision="start"), dict(made, key="ghost/1/author/1"), dict(made, key="size/app/12/0"),
                    dict(made, paths=["src/x.py"]), dict(made, size=40), dict(made, source={**made["source"], "provenance": "owner_verified"}),
                    {k: v for k, v in made.items() if k != "key"}):
            with self.assertRaises(policies.RequestError):
                policies.parse_request(bad)


class Ledger(unittest.TestCase):
    def test_a_line_round_trips_and_the_first_counts(self):
        first, second = split_line(), split_line(outcome="whole", rule="split.whole", children=[], at=fx.ago(minutes=5))
        (line,) = sizecheck.lines([second, first], ACTIONS_BOT)
        self.assertEqual((line["key"], line["repo"], line["issue"], line["epoch"], line["outcome"], line["depth"]), (KEY, "app", 12, EPOCH, "split", 0))
        self.assertEqual([c["title"] for c in line["block"]["children"]], [p["title"] for p in PARTS])
        self.assertEqual([c["after"] for c in line["block"]["children"]], [False, True, True])
        self.assertEqual(sizecheck.lines([fx.comment(first["body"], user="someone")], ACTIONS_BOT), [], "only the workflow's own lines")
        edited = dict(first, updated_at=fx.ago(minutes=1))
        self.assertEqual(sizecheck.lines([edited], ACTIONS_BOT), [], "an edited line counts for nothing")
        with self.assertRaises(ValueError):
            sizecheck.comment(KEY, "start", "x", 0, "e" * 32, 1, sizecheck.block("r"), "n")

    def test_nothing_a_model_wrote_can_close_the_comment(self):
        data = sizecheck.block("Fine --> <b>@here</b> `x`", [], 0, ["Do not -->"], 0, "T")
        text = sizecheck.comment(KEY, "whole", "split.whole", 0, "e" * 32, 1, data, "n")
        self.assertEqual(text.count("-->"), 1)
        self.assertNotIn("<b>", text)


class Answers(unittest.TestCase):
    def test_only_the_shape_asked_for_is_read(self):
        self.assertEqual(sizecheck.parse_answer(answer())["verdict"], "split")
        for bad in ("not json", answer()[:-1], json.dumps({"verdict": "split"}), answer("start"), answer("whole", children=PARTS),
                    answer("duplicate", of=0), answer("whole", of=4), answer(children=[dict(PARTS[0], extra=1)]),
                    answer(children=[dict(PARTS[0], kind="money")]), answer(children=[dict(PARTS[0], title="x")]),
                    answer(children=[dict(PARTS[0], paths=["../etc/passwd"])]), '{"verdict":"whole","verdict":"split"}', None, 7):
            self.assertIsNone(sizecheck.parse_answer(bad), bad)

    def test_a_good_split_becomes_tickets_of_the_standard(self):
        outcome, rule, parts, reason, of = judged()
        self.assertEqual((outcome, rule, len(parts), of), ("split", "split", 3, 0))
        for n, made in enumerate(parts, 1):
            self.assertEqual(ticketstyle.check(made), [], made["title"])
            self.assertEqual((made["repo"], made["evidence"]), ("app", ["app#12"]))
            self.assertIn(f"Part {n} of 3 of app#12", made["start"])
        self.assertIn("after part 1 has landed", parts[1]["start"])
        self.assertIn("Left to the other parts", parts[0]["not_in_scope"])

    def test_an_over_eager_split_is_refused_and_the_ticket_starts_whole(self):
        five = [part(f"Make step number {n} of the parser faster") for n in range(1, 6)]
        self.assertEqual(judged(body=answer(children=five))[:2], ("whole", "split.too-many"))
        self.assertEqual(judged(body=answer(children=five[:4], count=9))[:2], ("whole", "split.too-many"), "the count the model gave")
        self.assertEqual(judged(body=answer(children=five[:1]))[:2], ("whole", "split.too-few"))

    def test_bad_json_starts_whole_and_after_the_reviews_goes_to_a_person(self):
        self.assertEqual(judged(body="I think it should be split into three.")[:2], ("whole", "split.unreadable"))
        self.assertEqual(judged(check=sizecheck.NARROW, body="{")[:2], ("person", "narrow.unreadable"))

    def test_a_split_never_makes_the_owners_work(self):
        money = [part("Show prices in the shop's cart"), part("Keep parsed files in a small cache")]
        self.assertEqual(judged(body=answer(children=money))[:2], ("whole", "split.reserved"))
        secret = [part("Rotate the passwords the bot uses"), part("Keep parsed files in a small cache")]
        self.assertEqual(judged(body=answer(children=secret))[:2], ("whole", "split.reserved"))
        self.assertEqual(judged(kind="migration")[:2], ("whole", "split.kind"), "an always-ask kind is cut by a person only")
        self.assertEqual(judged(kind="money")[:2], ("whole", "split.kind"))

    def test_a_part_never_widens_or_outgrows_the_ticket(self):
        self.assertEqual(judged(paths=("src/parser.py", "tests/**"))[:2], ("split", "split"))
        self.assertEqual(judged(paths=("tests/**",))[:2], ("whole", "split.wider"))
        self.assertEqual(judged(body=answer(children=[part("Read uploaded files in large blocks", size=5000), PARTS[1]]))[:2], ("whole", "split.too-large"))

    def test_depth_and_duplicates(self):
        self.assertEqual(judged(depth=2)[:2], ("person", "split.depth"))
        self.assertEqual(judged(body=answer("duplicate", of=30), candidates={30})[:2], ("duplicate", "duplicate.model"))
        self.assertEqual(judged(body=answer("duplicate", of=31), candidates={30})[:2], ("whole", "split.not-a-candidate"))
        self.assertEqual(judged(check=sizecheck.NARROW, body=answer("duplicate", of=30), candidates={30})[:2], ("person", "narrow.not-a-candidate"))

    def test_a_narrowing_carries_what_the_reviews_objected_to(self):
        outcome, rule, parts, _r, _of = judged(check=sizecheck.NARROW, body=answer(children=PARTS[:1]), dont=["The cache is never cleared."])
        self.assertEqual((outcome, rule, len(parts)), ("narrow", "narrow", 1))
        self.assertIn("Do not repeat what the reviewer objected to: The cache is never cleared.", parts[0]["not_in_scope"])
        self.assertEqual(judged(check=sizecheck.NARROW, body=answer("cannot"))[:2], ("person", "narrow.cannot"))


class Planning(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        self.gh.add_issue("app", 12, labeled_at=LABELLED)
        self.issue = self.gh.items["app"][-1]
        self.issue.update(title="Rework the parser and add a cache and a command", body="Make reads fast, cache them, and add a command.")

    def plan(self, *requests, policy=None, split=(), reviews=(), ghost=(), runs=(), business=None):
        policy = pol() if policy is None else policy
        self.gh.state_issue("Split", 11, list(split))
        if reviews:
            self.gh.state_issue("Reviews", 4, list(reviews))
        if ghost:
            self.gh.state_issue("Ghost tickets", 9, list(ghost))
        if runs:
            self.gh.run_ledger(*runs)
        return planner.build_plan(business or fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": policy, "autostart": True})

    def of(self, p, kind):
        return of(p, kind)

    def test_off_it_starts_as_always(self):
        p = self.plan(policy=pol(on=False))
        self.assertEqual(len(self.of(p, "work")), 1)
        self.assertEqual((self.of(p, "size"), p["size_queue"]), ([], []))

    def test_on_the_first_start_waits_for_the_check(self):
        p = self.plan()
        self.assertEqual(self.of(p, "work"), [], "not started before the check answers")
        (entry,) = p["size_queue"]
        self.assertEqual((entry["key"], entry["kind"], entry["repo"], entry["issue"], entry["max_children"]), (KEY, "size", "app", 12, 4))
        self.assertEqual(entry["limits"], {"max_changed_lines": 1000, "starts_alone_up_to": 400})
        self.assertIn("Make reads fast", entry["text"])
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertEqual(wait["kind"], "size")
        shown = feed._Feed(fx.cfg(), None, {"size_queue": p["size_queue"] + [{"key": "x", "repo": "../etc", "kind": "size", "issue": 1}]}, (), NOW,
                           True).size_check()
        self.assertEqual([e["key"] for e in shown], [KEY], "the feed takes each field of its kind")

    def test_whole_starts_it_and_the_line_comes_first(self):
        p = self.plan(size_request(decision="whole", body=answer("whole", reason="One small change with one test.")))
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"], size["comment"], size["unready"]), ("whole", "split.whole", "", False))
        self.assertEqual(len(self.of(p, "work")), 1)
        self.assertLess(act.ORDER["size"], act.ORDER["work"], "Act writes the line before the start")
        self.assertEqual(p["lead_results"], [{"request_id": "e" * 32, "outcome": "never", "rule": "size.whole", "repo": "app", "issue": 0}])

    def test_bad_json_from_the_model_starts_it_whole(self):
        p = self.plan(size_request(decision="unknown", body="The size check could not read this ticket: its answer was not the one JSON object asked for."))
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"]), ("whole", "split.unreadable"))
        self.assertIn("not the one JSON object", size["block"]["reason"])
        self.assertEqual(len(self.of(p, "work")), 1)
        p = self.plan(size_request(body="{not json"))
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.of(p, "size")], [("whole", "split.unreadable")], "garbage behind a split verdict")
        self.assertEqual(len(self.of(p, "work")), 1)

    def test_an_over_eager_split_is_refused_and_it_starts_whole(self):
        five = [part(f"Make step number {n} of the parser faster") for n in range(1, 6)]
        p = self.plan(size_request(body=answer(children=five)))
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"], size["block"]["count"]), ("whole", "split.too-many", 5))
        self.assertEqual(len(self.of(p, "work")), 1)

    def test_a_split_files_nothing_itself_and_does_not_start(self):
        p = self.plan(size_request())
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["unready"], size["request_line"], len(size["block"]["children"])), ("split", True, True, 3))
        self.assertIn("split into 3 smaller tickets", size["comment"])
        self.assertIn("2. Keep parsed files in a small cache (after the one before it)", size["comment"])
        self.assertEqual((self.of(p, "work"), self.of(p, "file_ghost_ticket")), ([], []), "the parts take the normal lanes, from the next tick")
        self.assertIn("app", p["write_repos"])

    def test_on_a_public_repository_the_comment_holds_nothing_private(self):
        import dataclasses
        self.gh.repos[-1].update(visibility="public", private=False)
        cfg = dataclasses.replace(fx.cfg(), public_terms=("lantern",))
        body = answer(reason="It asks for three things, and the lantern machine runs the parser.")
        (size,) = self.of(planner.build_plan(cfg, self.gh, NOW, 2, (), ghost_policy={"policy": pol(), "autostart": True},
                                             lead={"requests": [size_request(body=body)], "policy": pol(), "autostart": True}), "size")
        self.assertEqual(size["outcome"], "split")
        self.assertNotIn("lantern", size["comment"])
        self.assertIn("split this into 3 smaller tickets", size["comment"])

    def test_no_answer_in_time_starts_it_whole(self):
        self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=fx.ago(hours=2))]
        p = self.plan()
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"]), ("whole", "split.no-answer"))
        self.assertEqual(len(self.of(p, "work")), 1)

    def test_no_lead_heard_from_for_fifteen_minutes_starts_it_whole_at_once(self):
        """THROUGHPUT.md, 2026-12-01: 14 of 14 of the other company's size checks went
        unanswered (median 37 minutes held); it has no lead in the lab. The
        broker says when the business's lead last read its feed: not for 15
        minutes, and the ticket starts whole now, `split.no-lead`."""
        def plan(seen):
            self.gh.state_issue("Split", 11, [])
            return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": pol(), "autostart": True},
                                      lead={"requests": [], "policy": pol(), "autostart": True}, lead_seen=seen)
        for seen in ({"heard_at": NOW - timedelta(minutes=16), "since": NOW - timedelta(days=1)},
                     {"heard_at": None, "since": NOW - timedelta(minutes=16)}):
            p = plan(seen)
            (size,) = self.of(p, "size")
            self.assertEqual((size["outcome"], size["rule"]), ("whole", "split.no-lead"), seen)
            self.assertIn("no lead has read this business's feed", size["block"]["reason"])
            self.assertEqual(len(self.of(p, "work")), 1)
        # Heard from lately, or a broker that just started, or one that does
        # not say: the check waits for the lead as before.
        for seen in ({"heard_at": NOW - timedelta(minutes=5), "since": NOW - timedelta(days=1)}, {"heard_at": None, "since": NOW - timedelta(minutes=5)}, None):
            p = plan(seen)
            self.assertEqual((self.of(p, "size"), self.of(p, "work")), ([], []), seen)
            self.assertEqual([w["kind"] for w in p["waiting"] if w["number"] == 12], ["size"], seen)

    def test_the_caps_per_tick_and_per_day(self):
        self.gh.add_issue("app", 13, labeled_at=LABELLED)
        self.gh.items["app"][-1].update(title="Rewrite the whole upload page and its tests", body="Many things.")
        second = f"size/app/13/{EPOCH}"
        p = self.plan(size_request(), size_request(key=second, request_id="d" * 32), policy=pol(per_tick=1))
        self.assertEqual([a["key"] for a in self.of(p, "size")], [KEY])
        self.assertEqual([r["request_id"] for r in p["lead_results"]], ["e" * 32], "the held answer comes again next tick")
        day = [split_line(f"size/app/{n}/{EPOCH}", at=fx.ago(hours=3)) for n in range(40, 46)]
        p = self.plan(size_request(), split=day)
        (size,) = [a for a in self.of(p, "size") if a["key"] == KEY]
        self.assertEqual((size["outcome"], size["rule"]), ("whole", "split.per_day"))

    def test_the_same_key_is_a_duplicate_without_asking(self):
        self.issue["body"] = "Some text.\n\nFor the system: key ghost/123/author/1"
        self.gh.closed["app"] = [{"number": 9, "title": "Something else entirely", "body": "x\n\nFor the system: key ghost/123/author/1",
                                  "closed_at": fx.ago(days=2), "labels": []}]
        p = self.plan()
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"], size["block"]["of"], size["unready"]), ("duplicate", "duplicate.key", 9, True))
        self.assertIn("same outcome as #9 (closed)", size["comment"])
        self.assertEqual((p["size_queue"], self.of(p, "work")), ([], []))

    def test_the_model_is_the_tie_break_among_the_tickets_offered(self):
        self.gh.closed["app"] = [{"number": 9, "title": "Rework the parser and add a cache", "body": "", "closed_at": fx.ago(days=3), "labels": []}]
        (entry,) = self.plan()["size_queue"]
        self.assertEqual(entry["candidates"], [{"issue": 9, "title": "Rework the parser and add a cache", "state": "closed"}])
        p = self.plan(size_request(decision="duplicate", body=answer("duplicate", of=9, reason="The same rework, done last week.")))
        self.assertEqual([(a["outcome"], a["block"]["of"]) for a in self.of(p, "size")], [("duplicate", 9)])
        p = self.plan(size_request(decision="duplicate", body=answer("duplicate", of=77, reason="Something.")))
        self.assertEqual([(a["outcome"], a["rule"]) for a in self.of(p, "size")], [("whole", "split.not-a-candidate")])

    def test_a_person_who_puts_the_label_back_starts_it_whole(self):
        self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=fx.ago(minutes=10))]
        old = "size/app/12/20261127T170000Z"
        parts = [{k: v for k, v in p.items() if k != "after"} for p in judged()[2]]
        request = fx.comment(ghosttickets.request_comment("app", 12, 0, fx.TICK_RUN, sizecheck.SOURCE, parts), user=ACTIONS_BOT, at=fx.ago(minutes=100))
        p = self.plan(split=[split_line(old, at=fx.ago(hours=2))], reviews=[request])
        self.assertEqual((self.of(p, "size"), p["size_queue"]), ([], []))
        self.assertEqual(len(self.of(p, "work")), 1)

    def test_a_lead_ticket_of_a_kind_that_asks_is_never_cut(self):
        self.issue["user"] = {"login": fx.BOT}
        block = {"kind": "follow-up", "max_changed_lines": 400, "paths": ["src/parser.py"], "size": 40}
        line = fx.comment(f"<!-- agent-lead-ticket repo=app issue=12 request={'a' * 32} outcome=start rule=x intake={'b' * 32} run={fx.TICK_RUN} -->\n"
                          f"```json\n{json.dumps(block)}\n```\nnote", user=ACTIONS_BOT, at=fx.ago(hours=2))
        self.gh.state_issue("Lead", 12, [line])
        self.assertEqual(self.plan()["size_queue"], [])


class NotOnDefault(unittest.TestCase):
    """Rule 3 of the stopped tickets (1 Dec 2026): a split part that names a
    file the default branch does not hold is refused (echomancer#10 and #11
    were split against a file only a turned-down attempt had made)."""

    def test_a_part_naming_a_file_the_default_branch_lacks_is_refused(self):
        outcome, rule, parts, reason, _ = judged(on_default=lambda path: path != "src/parser.py")
        self.assertEqual((outcome, rule, parts), ("whole", "split.not-on-default", []))
        self.assertEqual(reason, "Part 1 names src/parser.py, which is not on the default branch.")
        self.assertEqual(judged(check=sizecheck.NARROW, on_default=lambda path: False)[:2], ("person", "narrow.not-on-default"))

    def test_held_unknown_or_not_a_file_is_not_refused(self):
        self.assertEqual(judged(on_default=lambda path: True)[0], "split")
        self.assertEqual(judged(on_default=lambda path: None)[0], "split", "a file list not read this tick refuses nothing")
        globbed = answer(children=[part("Read uploaded files in large blocks", paths=["src/*.py"]),
                                   part("Keep parsed files in a small cache", paths=["src/cache"], after=True)])
        self.assertEqual(judged(body=globbed, on_default=lambda path: False)[0], "split", "a glob or a directory: a part may add files there")


class Narrowing(unittest.TestCase):
    plan = Planning.plan
    of = Planning.of

    def setUp(self):
        Planning.setUp(self)
        self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=fx.ago(hours=1))]

    def rejected(self):
        run = fx.work_run("app", 12)
        return [fx.ledger("app", 12, fx.SHA, "request_changes", "low", reasons=("The cache is never cleared.",), run=run, at=fx.ago(minutes=50)),
                fx.ledger("app", 12, fx.SHA2, "request_changes", "low", reasons=("The command is not tested.",), run=run, at=fx.ago(minutes=20))]

    def runs(self):
        return [fx.started("app", 12, at=fx.ago(minutes=55)), fx.started("app", 12, at=fx.ago(minutes=30))]

    def test_after_the_last_review_it_waits_for_a_narrower_ticket(self):
        whole = split_line(f"size/app/12/{fx.EPOCH}", outcome="whole", rule="split.whole", children=[], at=fx.ago(minutes=58))
        p = self.plan(reviews=self.rejected(), runs=self.runs(), split=[whole])
        self.assertEqual(self.of(p, "stuck"), [])
        (entry,) = p["size_queue"]
        self.assertEqual((entry["key"], entry["findings"]), (NARROW, ["The cache is never cleared.", "The command is not tested."]))

    def test_a_size_check_that_does_not_answer_is_asked_again_twice_then_it_stops(self):
        """Rule 1 of the stopped tickets (1 Dec 2026): a check that timed out
        is retried, not a stop (bromigOS#259 stopped on one timeout)."""
        def at(minutes):
            run = fx.work_run("app", 12)
            return [fx.ledger("app", 12, fx.SHA, "request_changes", "low", reasons=("The cache is never cleared.",), run=run, at=fx.ago(minutes=minutes + 5)),
                    fx.ledger("app", 12, fx.SHA2, "request_changes", "low", reasons=("The command is not tested.",), run=run, at=fx.ago(minutes=minutes))]
        self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=fx.ago(hours=3))]
        for minutes, stops in ((35, False), (65, False), (95, True)):     # wait_minutes 30: the 2nd and 3rd windows ask again
            p = self.plan(reviews=at(minutes), runs=self.runs())
            self.assertEqual(bool(self.of(p, "stuck")), stops, minutes)
            if not stops:
                self.assertEqual(len(p["size_queue"]), 1, "asked again")
            else:
                (size,) = self.of(p, "size")
                self.assertEqual((size["outcome"], size["rule"]), ("person", "narrow.no-answer"))

    def test_a_part_of_a_narrowing_is_not_narrowed_again(self):
        """Rule 8 of the stopped tickets (1 Dec 2026): narrowed once; sent back
        again, it goes to the coordinator with what was tried."""
        ghost = [gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/1", issue=12, outcome="propose", origin=("app", 5))]
        narrowed = split_line(sizecheck.key(sizecheck.NARROW, "app", 5, EPOCH), outcome="narrow", rule="narrow", reason="The cache alone would have passed.")
        p = self.plan(split=[narrowed], reviews=self.rejected(), runs=self.runs(), ghost=ghost)
        (size,) = [a for a in self.of(p, "size") if a["issue"] == 12]
        self.assertEqual((size["outcome"], size["rule"]), ("person", "narrow.once"))
        (stuck,) = [a for a in self.of(p, "stuck") if a["number"] == 12]
        self.assertIn("Narrowed once already and sent back again, so it goes to the coordinator with what was tried", stuck["comment"])
        self.assertIn("a narrowing of app#5 already (The cache alone would have passed)", stuck["comment"])
        self.assertIn("The cache is never cleared.", stuck["comment"], "what the reviewer objected to this time")
        self.assertEqual(p["size_queue"], [], "the lead is not asked to narrow it again")

    def test_narrowed_the_wide_one_closes_as_split(self):
        p = self.plan(size_request(NARROW, body=answer(children=PARTS[:1], reason="Faster reads alone would have passed.")), reviews=self.rejected(),
                      runs=self.runs())
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["close"], size["request_line"]), ("narrow", True, True))
        self.assertEqual(size["block"]["dont"], ["The cache is never cleared.", "The command is not tested."])
        self.assertIn("Do not repeat what the reviewer objected to", size["block"]["children"][0]["not_in_scope"])
        self.assertIn("sent this back 2 times", size["comment"])
        self.assertEqual(self.of(p, "stuck"), [])

    def test_when_it_cannot_be_narrowed_the_card_says_so(self):
        p = self.plan(size_request(NARROW, decision="cannot", body=answer("cannot", reason="Each part needs the others to be tested.")),
                      reviews=self.rejected(), runs=self.runs())
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"]), ("person", "narrow.cannot"))
        (stuck,) = self.of(p, "stuck")
        self.assertEqual(stuck["why"], "the reviewer turned it down 2 times and it could not be narrowed")
        self.assertIn("found no narrower ticket that would pass: Each part needs the others to be tested.", stuck["comment"])
        words = feed.plain_words("needs_you", "stuck", stuck["why"], phrase="Stuck")
        self.assertIn("the size check found no narrower ticket", words["plain"])
        self.assertEqual(words["ask"]["choices"], ["retry_narrow", "handoff", "drop"], "the owner's own narrowing stays the one way to narrow by hand")

    def test_off_it_is_stuck_as_before(self):
        (stuck,) = self.of(self.plan(reviews=self.rejected(), runs=self.runs(), policy=pol(on=False)), "stuck")
        self.assertEqual(stuck["why"], "the reviewer turned it down 2 times")


class Parts(unittest.TestCase):
    """The parts go to the ghost tickets' intake (source `split`) and take the
    normal lanes; they wait for the part before them; the ticket they came
    from closes when they are all done."""
    setUp = Planning.setUp
    plan = Planning.plan
    of = Planning.of

    def request(self, at=None):
        parts = [{k: v for k, v in p.items() if k != "after"} for p in judged()[2]]
        return fx.comment(ghosttickets.request_comment("app", 12, 0, fx.TICK_RUN, sizecheck.SOURCE, parts), user=ACTIONS_BOT, at=at or fx.ago(minutes=19))

    def test_the_parts_are_filed_in_their_lanes_and_never_as_duplicates_of_their_ticket(self):
        p = self.plan(split=[split_line()], reviews=[self.request()])
        filed = self.of(p, "file_ghost_ticket")
        self.assertEqual([a["key"] for a in filed], [f"ghost/{fx.TICK_RUN}/split/{n}" for n in (1, 2, 3)])
        self.assertTrue(all(a["outcome"] in ("start", "propose") for a in filed), [(a["outcome"], a["rule"]) for a in filed])
        self.assertEqual(filed[0]["who"]["source"], "split")
        body, _hidden = ghosttickets.ticket_body(filed[0]["item"], filed[0]["key"], filed[0]["who"], filed[0]["origin"], 1, "propose", "x", "agent-ready")
        self.assertIn("The size check split app#12, which was too wide for one attempt.", body)
        self.assertEqual(self.of(p, "work"), [], "the ticket that was split does not start")

    def test_with_a_tracker_every_part_is_an_issue_from_the_cut(self):
        """BromigOS#284 and lab#446 waited on earlier parts of their splits that had gone
        to the tracker as proposals ("which has no issue yet"). Every part is an issue from the cut."""
        from agentlib import config
        import test_ghost_tickets as tg
        p = self.plan(split=[split_line()], reviews=[self.request()], business=config.parse(tg.TRACKER_BUSINESS))
        filed = self.of(p, "file_ghost_ticket")
        self.assertEqual(len(filed), 3)
        self.assertEqual({a["where"] for a in filed}, {"github"}, [(a["outcome"], a["rule"], a["where"]) for a in filed])
        self.assertIn("propose", {a["outcome"] for a in filed}, "a part that waits is an issue too, without the start label")

    def test_a_request_line_without_its_decision_counts_for_nothing(self):
        p = self.plan(reviews=[self.request()])
        self.assertEqual(self.of(p, "file_ghost_ticket"), [])

    def test_a_part_waits_for_the_one_before_it(self):
        self.gh.add_issue("app", 61, user=fx.BOT)
        self.gh.items["app"][-1].update(title="Keep parsed files in a small cache", body="b")
        self.gh.events[("app", 61)] = [fx.labeled("agent-ready", actor="alice")]
        ghost = [gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/1", issue=60, outcome="propose", origin=("app", 12)),
                 gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/2", issue=61, outcome="propose", origin=("app", 12))]
        self.gh.add_issue("app", 60, labels=())
        whole = split_line(f"size/app/61/{EPOCH}", outcome="whole", rule="split.whole", children=[], depth=1)
        p = self.plan(split=[split_line(), whole], reviews=[self.request()], ghost=ghost)
        (wait,) = [w for w in p["waiting"] if w["number"] == 61]
        self.assertEqual(wait["kind"], "split")
        self.assertIn("part 1, app#60", wait["why"])
        self.assertFalse(any(a.get("number") == 61 for a in self.of(p, "work")))
        self.gh.items["app"] = [i for i in self.gh.items["app"] if i["number"] != 60]
        p = self.plan(split=[split_line(), whole], reviews=[self.request()], ghost=ghost)
        self.assertTrue(any(a["issue"] == 61 for a in self.of(p, "work")), "part 1 landed: part 2 starts")

    def test_a_part_can_be_split_once_more_and_then_a_person_decides(self):
        self.gh.add_issue("app", 61, user=fx.BOT, labeled_at=LABELLED)
        self.gh.items["app"][-1].update(title="Keep parsed files in a small cache", body="b")
        ghost = [gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/1", issue=61, outcome="propose", origin=("app", 12))]
        (entry,) = [e for e in self.plan(split=[split_line(depth=1)], reviews=[self.request()], ghost=ghost)["size_queue"] if e["issue"] == 61]
        self.assertEqual(entry["depth"], 2)
        p = self.plan(size_request(f"size/app/61/{EPOCH}"), split=[split_line(depth=1)], reviews=[self.request()], ghost=ghost)
        (size,) = [a for a in self.of(p, "size") if a["issue"] == 61]
        self.assertEqual((size["outcome"], size["rule"]), ("person", "split.depth"))
        (stuck,) = [a for a in self.of(p, "stuck") if a["number"] == 61]
        self.assertIn("split 2 times already", stuck["comment"])
        self.assertFalse(any(a["issue"] == 61 for a in self.of(p, "work")), "a person decides the next cut before anything starts")
        self.gh.events[("app", 61)] = [fx.labeled("agent-ready", at=fx.ago(minutes=2))]
        decided = split_line(f"size/app/61/{EPOCH}", outcome="person", rule="split.depth", children=[], depth=2)
        p = self.plan(split=[split_line(depth=1), decided], reviews=[self.request()], ghost=ghost)
        self.assertTrue(any(a["issue"] == 61 for a in self.of(p, "work")), "the person put the label back: it starts as it is")

    def test_the_ticket_closes_when_every_part_is_done(self):
        self.issue["labels"] = []
        ghost = [gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/{n}", issue=60 + n, outcome="start", origin=("app", 12)) for n in (1, 2, 3)]
        p = self.plan(split=[split_line(at=fx.ago(days=3))], reviews=[self.request(at=fx.ago(days=3))], ghost=ghost)
        (closing,) = self.of(p, "split_close")
        self.assertEqual((closing["repo"], closing["number"]), ("app", 12))
        self.assertIn("#61, #62, #63", closing["comment"])
        self.gh.add_issue("app", 62, labels=())
        p = self.plan(split=[split_line(at=fx.ago(days=3))], reviews=[self.request(at=fx.ago(days=3))], ghost=ghost)
        self.assertEqual(self.of(p, "split_close"), [], "a part still open keeps it open")


class TickDies(unittest.TestCase):
    """A tick that dies after any step is finished by the next one, from the
    decision's line, and nothing happens twice."""
    setUp = Planning.setUp
    plan = Planning.plan
    of = Planning.of
    request = Parts.request

    def act(self, gh, control, *actions):
        actor = act.Actor(fx.cfg(), gh, control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": list(actions)})
        return actor

    def test_act_writes_the_line_then_the_parts_then_tells_the_ticket(self):
        (size,) = self.of(self.plan(size_request()), "size")
        target, control = FakeGitHub(), FakeGitHub()
        actor = self.act(target, control, size)
        self.assertEqual(actor.failed, 0, actor.results)
        lines = [entry[3] for entry in control.did("comment")]
        self.assertTrue(lines[0].startswith(f"<!-- agent-split key={KEY} outcome=split"), "the decision first")
        self.assertTrue(lines[1].startswith("<!-- agent-ghost-tickets repo=app issue=12 pr=0 run=1001 source=split -->"), "then the parts")
        (said,) = target.did("comment")
        self.assertIn(f"<!-- agent-split-note key={KEY} -->", said[3])
        self.assertEqual(target.did("remove_label"), [("remove_label", "app", 12, "agent-ready")])
        entries = ghosttickets.request_entries([fx.comment(lines[1], user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual([i["title"] for i in entries[0]["items"]], [p["title"] for p in PARTS])

    def test_dying_after_the_line_the_next_tick_files_the_parts_and_tells_the_ticket(self):
        p = self.plan(split=[split_line()])
        (size,) = self.of(p, "size")
        self.assertEqual((size["recorded"], size["request_line"], size["unready"], bool(size["comment"])), (True, True, True, True))
        self.assertEqual(self.of(p, "work"), [])
        target, control = FakeGitHub(), FakeGitHub()
        self.act(target, control, size)
        self.assertFalse(any("agent-split key=" in entry[3] for entry in control.did("comment")), "the line is not written twice")

    def test_dying_after_the_parts_the_next_tick_only_tells_the_ticket(self):
        (size,) = self.of(self.plan(split=[split_line()], reviews=[self.request()]), "size")
        self.assertEqual((size["recorded"], size["request_line"], size["unready"]), (True, False, True))

    def test_dying_after_the_comment_it_is_not_said_twice(self):
        (size,) = self.of(self.plan(split=[split_line()], reviews=[self.request()]), "size")
        target, control = FakeGitHub(), FakeGitHub()
        target.comment_map[("app", 12)] = [fx.comment(f"Not started ...\n\n<!-- agent-split-note key={KEY} -->", user=fx.BOT)]
        self.act(target, control, size)
        self.assertEqual(target.did("comment"), [])
        self.assertEqual(target.did("remove_label"), [("remove_label", "app", 12, "agent-ready")])

    def test_a_failure_halfway_leaves_the_line_and_the_next_tick_finishes(self):
        (size,) = self.of(self.plan(size_request()), "size")
        target, control = FakeGitHub(), FakeGitHub()
        target.fail["remove_label"] = fx.GitHubError(502, "DELETE", "label", "Bad Gateway")
        actor = self.act(target, control, size)
        self.assertEqual(actor.failed, 1)
        self.assertEqual(len(control.did("comment")), 2, "the line and the parts were written before the failure")

    def test_after_everything_nothing_more_happens(self):
        self.issue["labels"] = []
        p = self.plan(split=[split_line()], reviews=[self.request()])
        self.assertEqual(self.of(p, "size"), [])

    def test_a_narrowing_that_died_closes_the_wide_one_next_tick(self):
        self.issue["labels"] = [{"name": "agent-ready"}]
        p = self.plan(split=[split_line(NARROW, outcome="narrow", rule="narrow", dont=["The cache is never cleared."])], reviews=[self.request()])
        (size,) = self.of(p, "size")
        self.assertEqual((size["recorded"], size["close"], size["request_line"]), (True, True, False))


class Retro(unittest.TestCase):
    def test_the_numbers_say_whether_it_works(self):
        lines = sizecheck.lines([split_line(at=fx.ago(days=2)), split_line(f"size/app/13/{EPOCH}", outcome="whole", rule="split.too-many", children=[]),
                                 split_line(NARROW, outcome="narrow", rule="narrow", at=fx.ago(days=1)),
                                 split_line(f"size/app/14/{EPOCH}", outcome="duplicate", rule="duplicate.key", children=[], of=9)], ACTIONS_BOT)
        ghost = ghosttickets.lines([gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/{n}", issue=60 + n, outcome="start", origin=("app", 12)) for n in (1, 2, 3)]
                                   + [gt.ghost_line(f"ghost/{fx.TICK_RUN + 1}/split/1", issue=0, outcome="propose", origin=("app", 12))], ACTIONS_BOT)
        runs = markers.run_entries([fx.started("app", 61), fx.started("app", 62), fx.started("app", 62, mode="fix")], ACTIONS_BOT)
        reviews = markers.ledger_entries([fx.ledger("app", 62, fx.SHA, "request_changes", "low")], ACTIONS_BOT)
        repos = {"app": {"agent_pull_request_details": [{"head": "agent/issue-61", "merged_at": fx.ago(days=1)}],
                         "open_issues": [{"number": 63, "labels": ["agent-stuck"]}]}}
        found = sizecheck.measure(lines, ghost, runs, reviews, repos, NOW)
        self.assertEqual((found["checked"], found["split_before_start"], found["whole"], found["duplicates"], found["narrowed_after_reviews"]), (3, 1, 1, 1, 1))
        self.assertEqual(found["parts_ended"], {"merged_first_try": 1, "merged_later": 0, "sent_back": 1, "stuck": 1, "going": 0, "proposed": 1})
        self.assertEqual(found["not_taken"], [{"rule": "split.too-many", "count": 1}])
        numbers = retro.compute([], [], {}, fx.BOT, NOW, splits=found)
        text = retro.render(numbers)
        self.assertIn("| Size check | 3 checked before their first start: 1 split, 1 the same as another, 1 started whole; 1 narrowed", text)
        self.assertIn("| How the 4 parts ended | 1 merged on the first try", text)


class PlanReviewTrial(unittest.TestCase):
    """The plan-review trial: the lead's second model's verdict
    rides with the answer, is kept on the Split line, changes no decision,
    and the retro sets it against how the work ended."""

    setUp, plan, of = Planning.setUp, Planning.plan, Planning.of

    TRIAL = {"model": "gpt-6.2-astra", "verdict": "disagree", "reason": "The cache part needs the reads part first."}

    def with_trial(self, body: str, trial=None) -> str:
        return json.dumps({**json.loads(body), "trial": self.TRIAL if trial is None else trial})

    def test_the_answer_carries_it_and_a_bad_one_is_dropped_not_the_answer(self):
        self.assertEqual(sizecheck.parse_answer(self.with_trial(answer()))["trial"], self.TRIAL)
        bad = sizecheck.parse_answer(self.with_trial(answer(), {"model": "gpt-6.2-astra", "verdict": "maybe", "reason": "x"}))
        self.assertIsNotNone(bad, "the trial never costs the reading")
        self.assertIsNone(bad["trial"])
        self.assertIsNone(sizecheck.parse_answer(json.dumps({**json.loads(answer()), "other": 1})), "nothing else is taken")

    def test_kept_on_the_split_line_and_the_decision_is_the_same(self):
        plain = self.plan(size_request())
        p = self.plan(size_request(body=self.with_trial(answer())))
        (size,) = self.of(p, "size")
        (before,) = self.of(plain, "size")
        self.assertEqual((size["outcome"], size["rule"]), (before["outcome"], before["rule"]), "the trial changes no decision")
        self.assertEqual(size["block"]["trial"], self.TRIAL)
        line = fx.comment(sizecheck.comment(KEY, size["outcome"], size["rule"], 0, "e" * 32, fx.TICK_RUN, size["block"], "note"), user=ACTIONS_BOT)
        (read,) = sizecheck.lines([line], ACTIONS_BOT)
        self.assertEqual(read["block"]["trial"], self.TRIAL)
        self.assertNotIn("trial", self.of(plain, "size")[0]["block"], "no trial, no key: the old lines read as before")

    def test_a_high_risk_ticket_says_so_in_the_feed(self):
        self.issue.update(body="Make sign-in sessions last: change src/auth/session.py so a token refreshes.")
        (entry,) = self.plan()["size_queue"]
        self.assertTrue(entry["high_risk"])
        (shown,) = feed._Feed(fx.cfg(), None, {"size_queue": [entry]}, (), NOW, True).size_check()
        self.assertTrue(shown["high_risk"])
        self.issue.update(body="Make reads fast, cache them, and add a command.")
        self.assertFalse(self.plan()["size_queue"][0]["high_risk"])

    def test_the_retro_sets_it_against_how_the_work_ended(self):
        agreed = sizecheck.block("It asks for three things.", judged()[2], 0, (), 3, "Rework the parser", dict(self.TRIAL, verdict="agree"))
        disagreed = sizecheck.block("One small change.", [], 0, (), 0, "Fix the sign-in", self.TRIAL)
        lines = sizecheck.lines([fx.comment(sizecheck.comment(KEY, "split", "split", 0, "e" * 32, fx.TICK_RUN, agreed, "n"), user=ACTIONS_BOT),
                                 fx.comment(sizecheck.comment(f"size/app/13/{EPOCH}", "whole", "split.whole", 0, "e" * 32, fx.TICK_RUN, disagreed, "n"),
                                            user=ACTIONS_BOT)], ACTIONS_BOT)
        ghost = ghosttickets.lines([gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/{n}", issue=60 + n, outcome="start", origin=("app", 12)) for n in (1, 2)],
                                   ACTIONS_BOT)
        runs = markers.run_entries([fx.started("app", 61), fx.started("app", 13)], ACTIONS_BOT)
        reviews = markers.ledger_entries([fx.ledger("app", 13, fx.SHA, "request_changes", "low")], ACTIONS_BOT)
        repos = {"app": {"agent_pull_request_details": [{"head": "agent/issue-61", "merged_at": fx.ago(days=1)}], "open_issues": []}}
        found = sizecheck.measure(lines, ghost, runs, reviews, repos, NOW)["trial"]
        self.assertEqual(found["models"], ["gpt-6.2-astra"])
        self.assertEqual((found["agree"]["read"], found["agree"]["merged_first_try"], found["agree"]["going"]), (1, 1, 1))
        self.assertEqual((found["disagree"]["read"], found["disagree"]["sent_back"]), (1, 1), "the whole ticket it doubted, sent back by the gate")
        text = retro.render(retro.compute([], [], {}, fx.BOT, NOW, splits=sizecheck.measure(lines, ghost, runs, reviews, repos, NOW)))
        self.assertIn("| Plan-review trial (gpt-6.2-astra) | agreed: 1 read; their work: 1 merged on the first try", text)
        self.assertIsNone(sizecheck.measure(sizecheck.lines([split_line()], ACTIONS_BOT), [], [], [], {}, NOW)["trial"], "no trial, no row")


if __name__ == "__main__":
    unittest.main()
