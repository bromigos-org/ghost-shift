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
import work
from agentlib import config, decisionnote, feed, ghosttickets, markers, planner, policy as policies, preflight, retro, sizecheck, sizeplan, splitparts, stillfound, ticketstyle, unstick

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

    def test_every_ticket_that_waits_is_on_the_leads_list(self):
        for number in range(13, 13 + 24):
            self.gh.add_issue("app", number, labeled_at=LABELLED)
        p = self.plan()
        waits = {w["number"] for w in p["waiting"] if w["kind"] == "size"}
        self.assertEqual(len(waits), 25)
        self.assertEqual({e["issue"] for e in p["size_queue"]}, waits)
        shown = feed._Feed(fx.cfg(), None, {"size_queue": p["size_queue"]}, (), NOW, True).size_check()
        self.assertEqual({e["issue"] for e in shown}, waits)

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

    def test_one_tickets_parts_a_tick(self):
        """A part's key is the tick's run and its number: two tickets split in one tick gave two parts one key, and
        the second one's was never filed (eight pairs, December 2026)."""
        self.gh.add_issue("app", 13, labeled_at=LABELLED)
        self.gh.items["app"][-1].update(title="Rewrite the whole upload page and its tests", body="Many things.")
        both = (size_request(), size_request(key=f"size/app/13/{EPOCH}", request_id="d" * 32))
        p = self.plan(*both, policy=pol(per_tick="none"))
        self.assertEqual([(a["key"], a["request_line"]) for a in self.of(p, "size")], [(KEY, True)])
        self.assertEqual([r["request_id"] for r in p["lead_results"]], ["e" * 32], "the other answer comes again next tick")
        self.assertIn("one ticket's are filed a tick", next(w["why"] for w in p["waiting"] if w["number"] == 13))
        with mock.patch.object(planner._Planner, "tracker_ref", lambda *a, **k: "ACME-7"), \
                mock.patch.object(planner._Planner, "split_to_tracker", lambda *a: True):
            p = self.plan(*both, policy=pol(per_tick="none"))
        self.assertEqual([a["request_line"] for a in self.of(p, "size")], [False, False], "a tracker item's parts have keys of their own")

    def test_the_same_key_is_a_duplicate_without_asking(self):
        self.issue["body"] = "Some text.\n\nFor the system: key ghost/123/author/1"
        self.gh.add_issue("app", 9, labels=("agent-working",))
        self.gh.items["app"][-1].update(title="Something else entirely", body="x\n\nFor the system: key ghost/123/author/1")
        p = self.plan()
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"], size["block"]["of"], size["unready"]), ("duplicate", "duplicate.key", 9, True))
        self.assertIn("same outcome as #9 (open)", size["comment"])
        self.assertEqual((p["size_queue"], self.of(p, "work")), ([], []))

    def test_the_model_is_the_tie_break_among_the_tickets_offered(self):
        self.gh.add_issue("app", 9, labels=("agent-working",))
        self.gh.items["app"][-1].update(title="Rework the parser and add a cache", body="")
        (entry,) = self.plan()["size_queue"]
        self.assertEqual(entry["candidates"], [{"issue": 9, "title": "Rework the parser and add a cache", "state": "open"}])
        p = self.plan(size_request(decision="duplicate", body=answer("duplicate", of=9, reason="The same rework, a ghost has it.")))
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


PLAN_KEY = f"plan/app/12/{EPOCH}"
PLAN = {"plan": "1. Read the parser and its tests.\n2. Read uploaded files in large blocks.\n3. Add the timing test.",
        "done_when": "The timing test reads a million lines in under two seconds.",
        "review": {"model": "gpt-6.2-astra", "verdict": "agree", "reason": "The steps are in order and the timing test proves it."}}


def plan_request(key=PLAN_KEY, decision="plan", body=None, request_id="d" * 32):
    return {"request_id": request_id, "business": "acme", "kind": "plan", "repo": key.split("/")[1], "title": "Plan: rework the parser",
            "body": json.dumps(PLAN) if body is None else body, "paths": [], "size": 1,
            "source": {"intake_id": "f" * 32, "provenance": "lead_plan", "quote": "Plan: rework the parser"}, "agreement": "agreed",
            "decided_at": "2026-11-27T19:30:00Z", "target": "plan", "key": key, "decision": decision}


class BigTickets(Planning):
    """ticket 142 (builder part ticket 419, the tick's part ticket 420): the size
    check may find a ticket one outcome but big enough to plan first. Its
    first start then waits for the lead's plan, definition of done and
    review, however long that takes; the plan and its review go
    on the ticket and on the plan's own Split line before the start."""

    BIG = answer("big", reason="One outcome, but it touches the parser, the cache and the tests.")

    def test_big_is_a_reading_and_the_plan_a_strict_request(self):
        made = size_request(decision="big", body=self.BIG)
        self.assertEqual(policies.parse_request(made), made)
        self.assertEqual(sizecheck.parse_answer(self.BIG)["verdict"], "big")
        self.assertEqual(judged(body=self.BIG)[:2], ("big", "split.big"))
        self.assertEqual(judged(sizecheck.NARROW, body=self.BIG)[:2], ("person", "narrow.cannot"), "never after the reviews")
        plan = plan_request()
        self.assertEqual(policies.parse_request(plan), plan)
        for bad in (dict(plan, target="size"), dict(plan, decision="big"), dict(plan, key=KEY), dict(plan, repo="other"),
                    dict(plan, paths=["src/x.py"]), dict(plan, source={**plan["source"], "provenance": "lead_size"})):
            with self.assertRaises(policies.RequestError):
                policies.parse_request(bad)
        with self.assertRaises(policies.PolicyError):
            policies.parse(tt.POLICY.replace("kinds: [feature-large, release, migration, follow-up]", "kinds: [feature-large, release, plan]"))
        self.assertEqual(sizecheck.parse_plan(json.dumps(PLAN))["review"]["verdict"], "agree")
        self.assertIsNone(sizecheck.parse_plan(json.dumps(dict(PLAN, review=None)))["review"])
        for bad in (dict(PLAN, plan="short"), dict(PLAN, done_when="no"), dict(PLAN, review={"model": "x", "verdict": "maybe", "reason": "r"}),
                    dict(PLAN, extra=1), {k: v for k, v in PLAN.items() if k != "review"}):
            self.assertIsNone(sizecheck.parse_plan(json.dumps(bad)), bad)

    def test_a_big_ticket_waits_for_its_plan(self):
        p = self.plan(size_request(decision="big", body=self.BIG))
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"], size["unready"]), ("big", "split.big", False))
        self.assertIn("Held for a plan", size["comment"])
        self.assertEqual(self.of(p, "work"), [], "its first start waits for the plan")
        self.assertEqual([e["key"] for e in p["size_queue"]], [PLAN_KEY], "the lead is asked for the plan")
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertIn("waits for its plan", wait["why"] if "why" in wait else json.dumps(wait))
        shown = feed._Feed(fx.cfg(), None, {"size_queue": p["size_queue"]}, (), NOW, True).size_check()
        self.assertEqual([(e["key"], e["kind"]) for e in shown], [(PLAN_KEY, "plan")])
        p = self.plan(split=[split_line(outcome="big", rule="split.big", children=[], at=fx.ago(minutes=5))])
        self.assertEqual((self.of(p, "work"), [e["key"] for e in p["size_queue"]]), ([], [PLAN_KEY]), "still waiting the next tick")

    def test_with_its_plan_it_starts_and_the_review_is_on_its_receipt(self):
        p = self.plan(plan_request(), split=[split_line(outcome="big", rule="split.big", children=[], at=fx.ago(minutes=5))])
        (size,) = self.of(p, "size")
        self.assertEqual((size["key"], size["outcome"], size["rule"]), (PLAN_KEY, "whole", "plan.in"))
        self.assertEqual(size["block"]["trial"], PLAN["review"], "the review is kept on the plan's line")
        self.assertIn("Plan receipt", size["comment"])
        self.assertIn("> 2. Read uploaded files in large blocks.", size["comment"])
        self.assertIn("Done when: The timing test reads a million lines", size["comment"])
        self.assertIn("Reviewed by gpt-6.2-astra: it agrees (The steps are in order", size["comment"])
        self.assertEqual(len(self.of(p, "work")), 1)
        self.assertEqual(p["lead_results"], [{"request_id": "d" * 32, "outcome": "never", "rule": "size.whole", "repo": "app", "issue": 0}])
        text = sizecheck.comment(size["key"], size["outcome"], size["rule"], size["depth"], size["request_id"], fx.TICK_RUN, size["block"], size["note"])
        (line,) = sizecheck.lines([fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=1))], ACTIONS_BOT)
        self.assertEqual((line["kind"], line["block"]["trial"]["verdict"]), ("plan", "agree"))
        p = self.plan(split=[split_line(outcome="big", rule="split.big", children=[], at=fx.ago(minutes=5)),
                             fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=1))])
        self.assertEqual((len(self.of(p, "work")), self.of(p, "size")), (1, []), "a plan's line, once written, starts it")

    def big_line(self, minutes):
        return split_line(outcome="big", rule="split.big", children=[], at=fx.ago(minutes=minutes))

    def held(self, p) -> str:
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        return wait["why"] if "why" in wait else json.dumps(wait)

    def test_no_plan_in_time_still_waits_and_the_lead_is_asked_again(self):
        """ticket 2370: past PLAN_WAIT_MINUTES a big ticket no
        longer starts as it is: it waits, the lead is asked again through
        the size queue, and the waiting line says since when."""
        p = self.plan(split=[self.big_line(61)])
        self.assertEqual((self.of(p, "size"), self.of(p, "work")), ([], []), "no start and no line that would start it")
        self.assertEqual([e["key"] for e in p["size_queue"]], [PLAN_KEY], "the lead is asked again")
        self.assertIn(f"no plan came within {sizecheck.PLAN_WAIT_MINUTES} minutes", self.held(p))
        self.assertIn("held for its plan since", self.held(p))
        p = self.plan(split=[split_line(outcome="big", rule="split.big", children=[], at=fx.ago(days=3))])
        self.assertEqual(self.of(p, "work"), [], "days later still waiting")

    def test_a_plan_out_of_shape_or_without_a_review_waits_for_a_person(self):
        cases = ((plan_request(body="{not json"), "plan.unreadable", "not of the shape asked for"),
                 (plan_request(decision="unknown", body="No plan could be written for this ticket: no answer."), "plan.unreadable", "No plan could be written"),
                 (plan_request(body=json.dumps(dict(PLAN, review=None))), "plan.unreviewed", "without a recorded review"))
        for request, rule, why in cases:
            with self.subTest(rule=rule, why=why):
                p = self.plan(request, split=[self.big_line(90)])
                self.assertEqual((self.of(p, "size"), self.of(p, "work")), ([], []))
                self.assertEqual(p["lead_results"], [{"request_id": "d" * 32, "outcome": "never", "rule": rule, "repo": "app", "issue": 0}],
                                 "the request is answered once, with its rule")
                self.assertIn(why, self.held(p))
                self.assertIn("put `agent-ready` back on", self.held(p))

    def test_the_lead_away_still_waits(self):
        def plan(seen):
            self.gh.state_issue("Split", 11, [self.big_line(90)])
            return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": pol(), "autostart": True},
                                      lead={"requests": [], "policy": pol(), "autostart": True}, lead_seen=seen)
        p = plan({"heard_at": NOW - timedelta(minutes=16), "since": NOW - timedelta(days=1)})
        self.assertEqual((self.of(p, "size"), self.of(p, "work")), ([], []))
        self.assertIn("no lead has read this business's feed", self.held(p))
        self.assertEqual([e["key"] for e in p["size_queue"]], [PLAN_KEY], "asked for when a lead reads its feed again")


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


class FilesAPartMakes(unittest.TestCase):
    """ticket 7559: a file the part is to make is not one it builds on."""

    TREE = frozenset({"src/app.py", "src/read.py", ".github/workflows/work.yml", "docs/a/notes.md", "docs/b/notes.md"})

    def cut(self, *children, check=sizecheck.LARGE, **over):
        args = {"on_default": lambda path: path in self.TREE, "tree": self.TREE}
        args.update(over)
        return judged(body=answer(children=list(children)), check=check, **args)

    def test_a_file_the_refused_run_made_stays_and_the_part_says_it_makes_it(self):
        outcome, rule, parts, _reason, _ = self.cut(
            part("Read uploaded files in large blocks", paths=["src/parser.py", "src/app.py"]),
            part("Keep parsed files in a small cache", paths=["src/cache.py", "src/new/deep.py"], after=True),
            run_files={"src/parser.py", "src/cache.py", "src/new/deep.py", "src/app.py"})
        self.assertEqual((outcome, rule), ("split", "large"))
        self.assertEqual([p["paths"] for p in parts], [["src/parser.py", "src/app.py"], ["src/cache.py", "src/new/deep.py"]])
        self.assertIn(sizecheck.NEW_FILES + "src/parser.py.", parts[0]["start"])
        self.assertIn(sizecheck.NEW_FILES + "src/cache.py, src/new/deep.py.", parts[1]["start"])
        self.assertNotIn("size check also named", "".join(p.get("not_in_scope", "") for p in parts))

    def test_a_file_the_ticket_names_or_the_part_says_it_makes(self):
        other = part("Keep parsed files in a small cache", paths=["src/read.py"])
        named = part("Read uploaded files in large blocks", paths=["src/parser.py"])
        self.assertEqual(self.cut(named, other, ticket="The new code goes in `src/parser.py`.")[0], "split")
        self.assertEqual(self.cut(named, other, ticket="It goes in my_parser.py or parser.pyi.")[:2], ("person", "large.not-on-default"), "another file's name")
        for what, made in (("Adds a new module parser.py that reads a file block by block", True), ("Create parser.py for the block reader", True),
                           ("The block reader moves to a new file, parser.py, on its own", True), ("Adds a block reader to parser.py, for large files", False),
                           ("Writes less memory by changing parser.py a little", False), ("Change how parser.py reads a large file", False)):
            with self.subTest(what=what):
                self.assertEqual(self.cut({**named, "what": what}, other)[0], "split" if made else "person")
        self.assertEqual(self.cut({**named, "paths": ["lib/parser.py"], "what": "Create parser.py for the block reader"}, other)[0], "person",
                         "no such folder: a wrong name")

    def test_a_later_part_that_names_a_new_file_waits_for_the_one_that_makes_it(self):
        parts = self.cut(part("Read uploaded files in large blocks", paths=["src/parser.py"]), part("Say in the notes what a block is", paths=["docs/a/notes.md"]),
                         part("Keep parsed files in a small cache", paths=["src/parser.py", "src/app.py"]), run_files={"src/parser.py"})[2]
        self.assertEqual([p["after"] for p in parts], [False, True, True])
        self.assertEqual(parts[2]["paths"], ["src/parser.py", "src/app.py"])
        self.assertNotIn(sizecheck.NEW_FILES, parts[2]["start"], "one part makes it")

    def test_a_short_name_is_the_one_file_it_can_be_and_a_wrong_one_goes(self):
        parts = self.cut(part("Read uploaded files in large blocks", paths=["work.yml", "src/app.py", "src/gone.py", "notes.md"]),
                         part("Keep parsed files in a small cache", paths=["src/read.py"]))[2]
        self.assertEqual(parts[0]["paths"], [".github/workflows/work.yml", "src/app.py"], "two files are called notes.md")
        self.assertIn("The size check also named src/gone.py, notes.md, which the default branch does not have", parts[0]["not_in_scope"])
        self.assertIn("Left to the other parts", parts[0]["not_in_scope"])
        self.assertNotIn("also named", parts[1]["not_in_scope"])

    def test_a_part_with_no_file_left_is_refused(self):
        outcome, rule, parts, reason, _ = self.cut(part("Read uploaded files in large blocks", paths=["src/gone.py"]),
                                                   part("Keep parsed files in a small cache", paths=["src/read.py"]))
        self.assertEqual((outcome, rule, parts, reason), ("person", "large.not-on-default", [], "Part 1 names src/gone.py, which is not on the default branch."))

    def test_what_the_ticket_may_touch_still_holds(self):
        children = part("Read uploaded files in large blocks", paths=["work.yml"]), part("Keep parsed files in a small cache", paths=["src/read.py"])
        self.assertEqual(self.cut(*children, kind="fix", paths=("src/**", "work.yml"))[1], "large.wider", "judged by the file the short name stands for")
        made = part("Read uploaded files in large blocks", paths=["lib/parser.py"]), children[1]
        self.assertEqual(self.cut(*made, kind="fix", paths=("src/**",), run_files={"lib/parser.py"})[1], "large.wider")

    def test_the_filed_part_is_not_held_as_naming_missing_files(self):
        """The pre-flight holds a ticket whose files are all missing, unless a line says they are made (preflight.missing)."""
        parts = self.cut(part("Read uploaded files in large blocks", paths=["src/parser.py"]), part("Keep parsed files in a small cache", paths=["src/*", "src/gone.py"]),
                         run_files={"src/parser.py"})[2]
        row = {"id": "a" * 32, "ref": "APP-1", "project": "APP", "name": "Read large files"}
        items = splitparts.size_items(row, [{k: v for k, v in p.items() if k != "after"} for p in parts], "app", 12)
        self.assertEqual(len(items), 2)
        self.assertIn(sizecheck.NEW_FILES + "src/parser.py", json.dumps(items[0]))
        for item in items:
            text = item["text"] if "text" in item else json.dumps(item).replace("\\n", "\n")
            self.assertEqual(preflight.missing(text, lambda path: path in self.TREE, (), self.TREE), [])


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

    def test_one_an_owner_opened_again_is_not_narrowed_and_closed(self):
        """Opening a closed ticket again is asking for it (agentlib/reopened.py): it stops, and VECTOR moves it."""
        self.issue["state_reason"] = "reopened"
        for who, stops in ((fx.OWNER, True), ("a-builder", False)):
            with self.subTest(who):
                self.gh.events[("app", 12)] = [*({"event": kind, "actor": {"login": by}, "created_at": fx.ago(hours=hours)} for kind, by, hours in (("closed", fx.BOT, 6), ("reopened", who, 5))),
                                               fx.labeled("agent-ready", at=fx.ago(hours=1))]
                p = self.plan(size_request(NARROW, body=answer(children=PARTS[:1], reason="Faster reads alone would have passed.")), reviews=self.rejected(), runs=self.runs())
                self.assertEqual((bool(self.of(p, "stuck")), [a["outcome"] for a in self.of(p, "size")]), (stops, [] if stops else ["narrow"]))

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

    def test_one_an_owner_opened_again_is_not_closed_for_its_parts_a_second_time(self):
        """Its parts were done when it closed: an owner who opens it says that they were not all of it, so VECTOR has it."""
        self.issue.update(labels=[], state_reason="reopened")
        ghost = [gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/{n}", issue=60 + n, outcome="start", origin=("app", 12)) for n in (1, 2, 3)]
        for who, closes in ((fx.OWNER, 0), ("a-builder", 1)):
            with self.subTest(who):
                self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=fx.ago(days=4)), {**fx.labeled("agent-ready", fx.BOT, fx.ago(days=3)), "event": "unlabeled"},
                                               *({"event": kind, "actor": {"login": by}, "created_at": fx.ago(hours=hours)} for kind, by, hours in (("closed", fx.BOT, 6), ("reopened", who, 5)))]
                p = self.plan(split=[split_line(at=fx.ago(days=3))], reviews=[self.request(at=fx.ago(days=3))], ghost=ghost)
                self.assertEqual(len(self.of(p, "split_close")), closes)
                self.assertEqual([line for line in p["groom_report"] if line.startswith("Tickets opened again")],
                                 [] if closes else ["Tickets opened again after the system closed them: 1; 0 started again, 0 wait for the next round's places, 1 on VECTOR's list."])

    def test_a_public_ticket_closes_without_naming_the_private_repository_its_parts_were_in(self):
        self.issue["labels"] = []
        self.gh.add_repo("server")
        for repo in self.gh.repos:
            repo.update({"private": False, "visibility": "public"} if repo["name"] == "app" else {"private": True, "visibility": "private"})
        ghost = [gt.ghost_line(f"ghost/{fx.TICK_RUN}/split/{n}", repo="server", issue=60 + n, outcome="start", origin=("app", 12)) for n in (1, 2, 3)]
        p = self.plan(split=[split_line(at=fx.ago(days=3))], reviews=[self.request(at=fx.ago(days=3))], ghost=ghost)
        (closing,) = self.of(p, "split_close")
        self.assertEqual(closing["comment"], "Done: every part it was split into is done. Closing this one.")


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


class TrackerParts(unittest.TestCase):
    """GS-909: a split of a ticket that is a tracker item's copy files no
    GitHub "Part n of N" issue: each part is a sub-item of that item, in
    order, and a tick that died after the Split line files them next tick."""
    setUp = Planning.setUp
    of = Planning.of

    def plan(self, *requests, split=(), tracker=(), ledger=True, backlog=(), policy=None):
        import test_groom as tgm
        import test_plane as tp
        self.gh.state_issue("Split", 11, list(split))
        if ledger:
            self.gh.state_issue("Plane", tp.PLANE_ISSUE, [tp.ledger_line(repo="app", issue=12, n=21)])
        if tracker:
            self.gh.state_issue("Tracker", 990, list(tracker))
        policy = policy or pol()
        return planner.build_plan(tp.cfg(), self.gh, NOW, 2, (), plane=tgm.document(*backlog), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": list(requests), "policy": policy, "autostart": True})

    def created(self, p) -> list:
        return [a for a in p["actions"] if a["type"] == "file_tracker_item"]

    def test_the_parts_are_sub_items_of_the_item_in_order_and_no_issue_is_filed(self):
        import test_plane as tp
        from agentlib import groom
        p = self.plan(size_request())
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["unready"], size["request_line"]), ("split", True, False), "no request line: no GitHub part issue")
        self.assertIn("sub-items of ACME-21", size["comment"])
        made = self.created(p)
        self.assertEqual([a["item"]["key"] for a in made], [f"parts/{tp.uid(21)}/{n}" for n in (1, 2, 3)])
        self.assertEqual({a["source"] for a in made}, {"size:parts"})
        self.assertEqual([a["item"]["title"] for a in made], [part["title"] for part in PARTS])
        for n, action in enumerate(made, 1):
            item = action["item"]
            self.assertEqual((item["project"], item["labels"], item["fields"]), ("ACME", ["repo:app"], {"parent": "ACME-21", "priority": "none"}))
            back = groom.parse_text(item["title"], item["text"])
            self.assertEqual((back["repository"], back["done"]), ("app", True))
            self.assertIn(f"Part {n} of 3 of ACME-21", item["text"])
            self.assertEqual("It waits on part 1, the sub-item before it." in item["text"], n == 2)
        (said,) = [u for u in p["plane_updates"] if u["key"] == f"split/{tp.uid(21)}"]
        self.assertIn("cut into 3 parts, each a sub-item of this one", said["text"])
        self.assertIn("1. Read uploaded files in large blocks; 2. Keep parsed files in a small cache", said["text"])
        self.assertEqual(self.moves(p), [("split", "group:unstarted")], "its parts are the work now, and no pick-up is said after it")
        self.assertLess(act.ORDER["size"], act.ORDER["file_tracker_item"], "the Split line comes before the parts")
        self.assertEqual(self.of(p, "work"), [])

    def test_a_ticket_that_is_no_items_copy_goes_to_the_intake_as_before(self):
        (size,) = self.of(self.plan(size_request(), ledger=False), "size")
        self.assertTrue(size["request_line"])
        self.assertEqual(self.created(self.plan(size_request(), ledger=False)), [])

    def test_dying_after_the_line_the_next_tick_files_the_sub_items_once(self):
        import test_plane as tp
        from agentlib import trackeritems
        p = self.plan(split=[split_line()])
        (size,) = self.of(p, "size")
        self.assertEqual((size["recorded"], size["request_line"], size["unready"]), (True, False, True))
        made = [a["item"] for a in self.created(p)]
        self.assertEqual([m["key"] for m in made], [f"parts/{tp.uid(21)}/{n}" for n in (1, 2, 3)])
        tracker = [fx.comment(trackeritems.comment("plane", "size:parts", fx.TICK_RUN, m, "n"), user=ACTIONS_BOT, at=fx.ago(minutes=19)) for m in made]
        self.issue["labels"] = []
        p = self.plan(split=[split_line()], tracker=tracker)
        self.assertEqual((self.of(p, "size"), self.created(p)), ([], []), "filed once: nothing more")

    def test_a_part_of_a_tracker_split_is_one_split_deeper(self):
        import test_groom as tgm
        import test_plane as tp
        from agentlib import splitparts, trackeritems
        made = self.created(self.plan(size_request()))[0]["item"]
        tracker = [fx.comment(trackeritems.comment("plane", "size:parts", fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(minutes=19))]
        self.gh.add_issue("app", 61, user=fx.BOT, labeled_at=LABELLED)
        self.gh.items["app"][-1].update(title="Read uploaded files in large blocks", body="b")
        self.gh.state_issue("Plane", tp.PLANE_ISSUE, [tp.ledger_line(repo="app", issue=12, n=21), tp.ledger_line(repo="app", issue=61, n=31)])
        part = tgm.row(31, labels=["repo:app"], system=True, key=splitparts.size_key(tp.uid(21), 1), parent=21)
        p = self.plan(split=[split_line(depth=1)], tracker=tracker, backlog=[part], ledger=False)
        (entry,) = [e for e in p["size_queue"] if e["issue"] == 61]
        self.assertEqual(entry["depth"], 2)
        # Sent to the store as a part of it: a question to the split ticket goes to the ghost on a part (docs/sessions.md, "A question is answered").
        self.assertIn({"repo": "app", "issue": 61, "kind": "part_of", "source": "split", "to": {"kind": "ticket", "ref": "app#12", "repo": "app", "issue": 12}},
                      p["card_edges"])

    def beside_parts(self, state="started", labels=(), parts=2, tracker=True, ledger=True, **over):
        """The plan with item ACME-21 in `state`, its copy app#12 open with `labels`, and its open parts listed."""
        import test_groom as tgm
        import test_plane as tp
        from agentlib import splitparts, trackeritems
        made = [a["item"] for a in self.created(self.plan(size_request()))]
        self.issue["labels"] = [{"name": name} for name in labels]
        rows = [tgm.row(21, state={"name": "x", "group": state}, labels=["queued"], **over)]
        rows += [tgm.row(30 + n, labels=["repo:app"], system=True, key=splitparts.size_key(tp.uid(21), n), parent=21) for n in range(1, parts + 1)]
        return self.plan(split=[split_line()], backlog=rows, ledger=ledger, policy=tt.policy(extra=SPLIT.format(per_tick=2, per_day=6) + tgm.GROOM), tracker=[
            fx.comment(trackeritems.comment("plane", "size:parts", fx.TICK_RUN, m, "n"), user=ACTIONS_BOT, at=fx.ago(minutes=19)) for m in made] if tracker else ())

    @staticmethod
    def moves(p) -> list:
        import test_plane as tp
        return [(u["key"].split("/")[0], u["state"]) for u in p["plane_updates"] if u["item"] == tp.uid(21) and u["state"]]

    def test_one_in_progress_beside_its_open_parts_goes_back_to_the_queue(self):
        # 2026-12-26: 87 of the 578 items in progress were such items.
        p = self.beside_parts()
        self.assertEqual(self.moves(p), [("cut", "group:unstarted")], "and nothing says a ghost picked it up")
        self.assertEqual(self.of(p, "work"), [])
        p = self.beside_parts(state="unstarted")
        self.assertEqual((self.moves(p), self.of(p, "work")), ([], []), "there already: nothing to say, and it is never started")
        self.assertIn("1 has open sub-items (its parts are done first)", p["groom_report"][0])

    def test_one_a_ghost_or_a_person_has_stays_where_it_is(self):
        self.assertNotIn(("cut", "group:unstarted"), self.moves(self.beside_parts(tracker=False)), "nothing says code cut it")
        self.assertNotIn(("cut", "group:unstarted"), self.moves(self.beside_parts(labels=("agent-ready",))), "it was started again since")
        self.assertNotIn(("cut", "group:unstarted"), self.moves(self.beside_parts(labels=("agent-stuck",))), "it waits for a person")
        self.assertNotIn(("cut", "group:unstarted"), self.moves(self.beside_parts(parts=0)), "no part is open: it closes, or a person decides")

    def test_it_is_not_what_comes_next(self):
        refs = [e["ref"] for e in self.beside_parts(state="unstarted")["next_up"]["plane"]["ACME"]]
        self.assertNotIn("ACME-21", refs, "its parts are what comes next")

    @staticmethod
    def narrowed(card):
        repo, number = card.split("#")
        return fx.comment(unstick.comment((repo, int(number)), "blocked", "narrow", True, "issue", 0, "a" * 32, fx.TICK_RUN,
                                          {"why": "Part 1 is not merged.", "done_when": "The manual shows the example."}, None), user=ACTIONS_BOT, at=fx.ago(minutes=10))

    def test_a_part_of_a_tracker_split_never_starts_beside_the_one_before_it(self):
        # 2026-12-17: parts 2 and 3 of a split item started while part 1 was with a ghost, asked where its work was, and stopped.
        import test_plane as tp
        from agentlib import splitparts, trackeritems
        made = [a["item"] for a in self.created(self.plan(size_request()))]
        tracker = [fx.comment(trackeritems.comment("plane", "size:parts", fx.TICK_RUN, m, "n"), user=ACTIONS_BOT, at=fx.ago(minutes=19)) for m in made]
        for number, n in ((61, 1), (62, 2)):
            self.gh.add_issue("app", number, user=fx.BOT, labeled_at=LABELLED)
            self.gh.items["app"][-1].update(title=f"Part {n}", body=f"A part.\n\nFor the system: key {splitparts.size_key(tp.uid(21), n)}")
        self.gh.state_issue("Plane", tp.PLANE_ISSUE, [tp.ledger_line(repo="app", issue=12, n=21), tp.ledger_line(repo="app", issue=61, n=31),
                                                      tp.ledger_line(repo="app", issue=62, n=32)])
        whole = [split_line(depth=1)] + [split_line(f"size/app/{number}/{EPOCH}", outcome="whole", rule="groom.sized", children=[]) for number in (61, 62)]
        p = self.plan(split=whole, tracker=tracker, ledger=False)
        self.assertEqual([w["issue"] for w in self.of(p, "work")], [61])
        (wait,) = [w for w in p["waiting"] if w["number"] == 62]
        self.assertEqual((wait["kind"], "it starts after part 1, app#61 has landed" in wait["why"]), ("split", True), wait)
        self.gh.repos.append(fx.repo(fx.CONTROL))
        self.gh.state_issue("Unstick", 993, [self.narrowed("app#62")])
        p = self.plan(split=whole, tracker=tracker, ledger=False)
        self.assertEqual([w for w in p["waiting"] if w["number"] == 62 and w["kind"] == "split"], [],
                         "VECTOR narrowed it: its work is no longer the part that builds on part 1")
        self.gh.state_issue("Unstick", 993, [])
        self.gh.items["app"] = [i for i in self.gh.items["app"] if i["number"] != 61]
        self.assertEqual([w["issue"] for w in self.of(self.plan(split=whole, tracker=tracker, ledger=False), "work")], [62], "part 1 landed")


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


LONG = ("## What this is\n\nMain is red.\n\n## Why it matters\n\n" + "Nothing can land while it is. " * 60 + "\n\n## Evidence\n\n- Failed: `CI`, step `unit tests`, run 4711\n\n"
        "## What to do\n\n1. Read the failing step.\n\n## Done when\n\nThe unit tests pass on main.\n")


class TheWholeText(unittest.TestCase):
    """26 December 2026: brodec#1583 was held because it "does not specify which step is failing". Its evidence did, past the 1,200th character."""

    def shown(self, body):
        entry = sizecheck.entry(KEY, "app", 12, "Main is red", body, depth=0, max_children=4, limits={}, declared={})
        (out,) = feed._Feed(fx.cfg(), None, {"size_queue": [entry]}, (), NOW, True).size_check()
        return out["text"]

    def test_the_reading_gets_all_of_a_ticket_through_both_steps(self):
        self.assertGreater(len(LONG), 1200)
        self.assertEqual(self.shown(LONG), " ".join(LONG.split()))
        longest = "x " * (sizecheck.MAX_TEXT // 2 - 10) + "the last words"
        self.assertTrue(self.shown(longest).endswith("the last words"))

    def test_a_longer_one_keeps_what_a_reader_would_ask_for_and_says_how_much_is_missing(self):
        for filler in ("word " * 20_000, "## More\n\nword\n\n" * 5_000):
            body = LONG.replace("## Evidence", f"## Notes\n\n{filler}\n\n## Evidence")
            text, left = sizecheck.shown(body)
            self.assertLessEqual(len(text), sizecheck.MAX_TEXT)
            self.assertGreater(left, len(body) - sizecheck.MAX_TEXT)
            seen = self.shown(body)
            for kept in ("Main is red.", f"The system left out {left} characters", "never a reason to ask", "run 4711", "1. Read the failing step.", "The unit tests pass on main."):
                self.assertIn(kept, seen)
        self.assertEqual(sizecheck.shown(LONG), (LONG, 0))
        text, left = sizecheck.shown("y" * 30_000)
        self.assertEqual((text.count("y") + left, len(text) <= sizecheck.MAX_TEXT), (30_000 + sizecheck.LEFT_OUT.count("y"), True), "one with no parts")
        text, left = sizecheck.shown("## Evidence\n\n" + "z" * 30_000)
        self.assertEqual(text.count("z") + left + len("## Evidence\n\n"), 30_000 + len("## Evidence\n\n"), "a kept part cut to its share counts as left out")
        self.assertLessEqual(len(text), sizecheck.MAX_TEXT)

    def test_a_full_list_fits_the_feeds_room(self):
        entry = sizecheck.entry(KEY, "app", 12, "Main is red", LONG + "é" * 600, depth=0, max_children=4, limits={}, declared={})
        self.assertLess(len(json.dumps([entry] * sizeplan.MAX_QUEUE)), 400_000)

    def test_the_ledger_says_how_much_was_read_where_an_older_reader_stops(self):
        data = sizecheck.block("One question?", title="T")
        new = sizecheck.comment(KEY, "question", "ready.question", 0, "e" * 32, 1, data, "a note", (12_000, 15_000))
        old = sizecheck.comment(KEY, "question", "ready.question", 0, "e" * 32, 1, data, "a note")
        self.assertEqual(sizecheck._LINE.match(new).group(0), old[:old.rindex("\n")], "all of a line an older engine reads is as it was")
        for text, read in ((new, (12_000, 15_000)), (old, None), (old + "\n<!-- agent-split-read 1 of 2 -->", None)):
            (line,) = sizecheck.lines([fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=5))], ACTIONS_BOT)
            self.assertEqual((line["read"], line["outcome"], line["block"]["reason"]), (read, "question", "One question?"))


class ReadAgain(unittest.TestCase):
    """A ticket held by a reading that had only the first 1,200 characters is read once more, whole."""
    setUp, plan, of = Planning.setUp, Planning.plan, Planning.of
    HELD_AT = fx.ago(minutes=8)
    AGAIN = f"size/app/12/{markers.epoch_of(markers.parse_time(HELD_AT))}"

    def held(self, outcome="question", key=KEY, at=HELD_AT, read=None):
        data = sizecheck.block("Which step fails?", [], 0, (), 0, "Main is red")
        text = sizecheck.comment(key, outcome, "ready." + outcome.replace("_", "-"), 0, "e" * 32, fx.TICK_RUN, data, "note", read)
        return fx.comment(text, user=ACTIONS_BOT, at=at)

    def long(self):
        self.issue.update(title="Main is red", body=LONG)

    def test_it_is_asked_once_more_under_its_own_key_and_stays_held_until_then(self):
        self.long()
        for outcome in sizecheck.READINESS_HOLDS:
            p = self.plan(split=[self.held(outcome)])
            (entry,) = p["size_queue"]
            self.assertEqual((entry["key"], entry["text"]), (self.AGAIN, LONG))
            self.assertEqual(([w["kind"] for w in p["waiting"] if w["number"] == 12], self.of(p, "work"), self.of(p, "size")), (["cannot-pass"], [], []))

    def test_no_question_left_starts_it_and_says_so(self):
        self.long()
        p = self.plan(size_request(key=self.AGAIN, decision="whole", body=answer("whole", reason="One repair with one check.")), split=[self.held()])
        (size,) = self.of(p, "size")
        self.assertEqual((size["key"], size["outcome"], size["read"]), (self.AGAIN, "whole", [len(LONG), len(LONG)]))
        self.assertIn("read all of it now, and has no question", size["comment"])
        self.assertEqual(len(self.of(p, "work")), 1)
        self.assertEqual([r["rule"] for r in p["lead_results"]], ["size.whole"])
        later = self.plan(split=[self.held(), split_line(self.AGAIN, outcome="whole", rule="split.whole", children=[], at=fx.ago(minutes=2))])
        self.assertEqual((later["size_queue"], self.of(later, "size"), len(self.of(later, "work"))), ([], [], 1), "the tick after, from the line")

    def test_a_question_that_stays_holds_it_with_the_new_words_and_no_third_reading(self):
        self.long()
        asked = size_request(key=self.AGAIN, decision="question", body=answer("question", reason="May the old runner go?"))
        p = self.plan(asked, split=[self.held()])
        self.assertIn("May the old runner go?", self.of(p, "size")[0]["comment"])
        self.assertEqual(self.of(p, "work"), [])
        second = split_line(self.AGAIN, outcome="question", rule="ready.question", children=[], at=fx.ago(minutes=2), reason="May the old runner go?")
        later = self.plan(split=[self.held(), second])
        self.assertEqual((later["size_queue"], self.of(later, "work"), self.of(later, "size")), ([], [], []))
        self.assertIn("May the old runner go?", next(w["why"] for w in later["waiting"] if w["number"] == 12))

    def test_an_answer_nobody_can_read_leaves_it_held(self):
        self.long()
        for request in (size_request(key=self.AGAIN, decision="unknown", body="The local model did not answer."), size_request(key=self.AGAIN, body="{not json")):
            p = self.plan(request, split=[self.held()])
            (size,) = self.of(p, "size")
            self.assertEqual((size["outcome"], size["rule"], size["block"]["reason"], size["comment"]), ("question", "again.unreadable", "Which step fails?", ""))
            self.assertEqual(self.of(p, "work"), [])

    def test_a_second_reading_that_finds_several_things_splits_it(self):
        self.long()
        p = self.plan(size_request(key=self.AGAIN), split=[self.held()])
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["unready"], self.of(p, "work")), ("split", True, []))

    def test_never_when_it_was_read_whole_or_answered(self):
        moved = [{"repo": "app", "issue": 12, "where": "issue", "move": "drop", "done_when": "", "reset": False, "card": "app#12", "why": "Gone.", "run": 1, "at": markers.parse_time(fx.ago(minutes=2))}]
        self.assertEqual(self.plan(split=[self.held()])["size_queue"], [], "a short ticket was read whole")
        self.long()
        self.assertEqual(self.plan(split=[self.held(read=(len(LONG), len(LONG)))])["size_queue"], [])
        self.assertEqual(self.plan(split=[self.held(read=(12_000, 90_000))])["size_queue"], [], "the same reading again would get no more of it")
        with mock.patch.object(planner._Planner, "unstick_ok", return_value=moved):
            self.assertEqual(self.plan(split=[self.held()])["size_queue"], [])
        old = self.plan(split=[self.held(key="size/app/12/20261127T170000Z", at=fx.ago(hours=2))])
        self.assertEqual((old["size_queue"], len(self.of(old, "work"))), ([], 1), "a person put the start label back on")

    def test_a_few_at_once_behind_every_new_ticket_and_each_gets_its_turn(self):
        maker = planner._Planner.__new__(planner._Planner)
        maker.size_queue, maker.now = [{"key": f"new{n}"} for n in range(3)], NOW
        maker.size_again, maker.size_asked = [(f"size/app/{n:03}/x",) for n in range(10)], []
        with mock.patch.object(planner._Planner, "size_facts", lambda _self, made: {"key": made}):
            seen = set()
            for turn in range(5):
                maker.now = NOW + timedelta(seconds=sizeplan.AGAIN_TURN * turn)
                listed = [e["key"] for e in maker.size_list()]
                self.assertEqual((listed[:3], len(listed)), (["new0", "new1", "new2"], 3 + sizeplan.AGAIN_AT_ONCE))
                seen |= set(listed[3:])
            self.assertEqual(len(seen), 10, "one the lead never answers keeps no other waiting")
            maker.size_asked = [(f"size/app/{n}/20261226T0{9 - n}0000Z",) for n in range(3)]
            listed = [e["key"] for e in maker.size_list()]
            self.assertEqual((listed[3:6], len(listed)), ([f"size/app/{n}/20261226T0{9 - n}0000Z" for n in (2, 1, 0)], 3 + sizeplan.AGAIN_AT_ONCE),
                             "a first question goes before a cut reading's hold, the oldest first, in the same room")
            maker.size_asked = []
            maker.size_queue = [{"key": f"new{n}"} for n in range(sizeplan.MAX_QUEUE)]
            self.assertEqual(maker.size_list(), maker.size_queue, "a full list has no room for them")

    def test_vector_answers_the_question_from_the_ticket_too(self):
        import test_unstick as tu
        both = tt.policy(lead=True, extra=SPLIT.format(per_tick=2, per_day=6) + tu.UNSTICK)
        for body, whole in ((LONG, True), (LONG.replace("## Evidence", "## Notes\n\n" + "word " * 4000 + "\n\n## Evidence"), False)):
            self.issue.update(title="Main is red", body=body)
            p = self.plan(split=[self.held()], policy=both)
            (entry,) = p["unstick_queue"]
            self.assertEqual(entry["class"], "cannot_pass")
            (shown,) = feed._Feed(fx.cfg(), None, {"unstick_queue": p["unstick_queue"]}, (), NOW, True).for_unstick()
            self.assertIn("run 4711", shown["text"])
            self.assertEqual((shown["text"] == " ".join(LONG.split()), "never a reason to ask" in shown["text"]), (whole, not whole))

    def test_a_repair_of_a_red_main_is_asked_nothing(self):
        with mock.patch.object(planner._Planner, "repairs_main", lambda _self, name, number: (name, number) == ("app", 12)):
            p = self.plan()
            (size,) = self.of(p, "size")
            self.assertEqual((size["outcome"], size["rule"], size["comment"], p["size_queue"], len(self.of(p, "work"))), ("whole", "split.red-main", "", [], 1))
            for outcome in ("question", "not_needed", "big"):
                line = split_line(KEY, outcome=outcome, rule="ready.question", children=[], at=self.HELD_AT)
                p = self.plan(split=[line])
                self.assertEqual((len(self.of(p, "work")), p["size_queue"]), (1, []), f"one held before its branch turned red ({outcome})")

    def test_the_repair_of_what_a_critical_alarm_says_stands_still_is_asked_nothing(self):
        self.issue.update(user={"login": fx.BOT}, body="The alert SessionStoreTakesNoTick fired (severity critical). The later ticks wait.\n\n---\nFor the system: key ghost/77/event/1")
        with mock.patch.object(planner._Planner, "alarm_open", lambda _self, key, _at: key == "ghost/77/event/1"):
            p = self.plan()
            (size,) = self.of(p, "size")
            self.assertEqual((size["outcome"], size["rule"], p["size_queue"], len(self.of(p, "work"))), ("whole", "split.alarm", [], 1))
            p = self.plan(split=[split_line(KEY, outcome="question", rule="ready.question", children=[], at=self.HELD_AT)])
            self.assertEqual((len(self.of(p, "work")), p["size_queue"]), (1, []))
        self.assertEqual(self.of(self.plan(), "size"), [], "its alarm is over: read like any other")

    def test_a_repair_is_known_by_the_ledger_never_by_its_words(self):
        maker = planner._Planner.__new__(planner._Planner)
        with mock.patch.object(planner._Planner, "red_main_items", lambda _self: {"item-1"}), \
                mock.patch.object(planner._Planner, "items_of", lambda _self, name, number: {("plane", "item-1")} if number == 12 else set()):
            self.assertEqual((maker.repairs_main("app", 12), maker.repairs_main("app", 13)), (True, False))


class AskedOnce(unittest.TestCase):
    """A question holds a ticket only when a second reading asks too: the same model asked about 9 of 37 tickets one time and not the other."""
    setUp, plan, of = Planning.setUp, Planning.plan, Planning.of
    ASK, AT = "Which step fails?", fx.ago(minutes=8)
    AGAIN = f"size/app/12/{markers.epoch_of(markers.parse_time(AT))}"

    def first(self, at=AT):
        return split_line(KEY, outcome="question", rule=sizecheck.ASKED_ONCE, children=[], reason=self.ASK, at=at)

    def waits(self, p):
        return [(w["kind"], w["why"]) for w in p["waiting"] if w["number"] == 12]

    def with_vector(self, *requests, split):
        import test_unstick as tu
        return self.plan(*requests, split=split, policy=tt.policy(lead=True, extra=SPLIT.format(per_tick=2, per_day=6) + tu.UNSTICK))

    def test_a_first_question_is_told_to_nobody_and_read_once_more(self):
        p = self.with_vector(size_request(decision="question", body=answer("question", reason=self.ASK)), split=[])
        (size,) = self.of(p, "size")
        self.assertEqual((size["key"], size["outcome"], size["rule"], size["comment"]), (KEY, "question", sizecheck.ASKED_ONCE, ""))
        for q, listed in ((p, []), (self.with_vector(split=[self.first()]), [self.AGAIN])):
            self.assertEqual(([e["key"] for e in q["size_queue"]], q["unstick_queue"], self.of(q, "work")), (listed, [], []), "VECTOR isn't asked yet")
            ((kind, why),) = self.waits(q)
            self.assertEqual(kind, "size")
            self.assertIn(self.ASK, why)

    def test_a_second_reading_without_a_question_starts_it_and_says_nothing(self):
        p = self.plan(size_request(key=self.AGAIN, decision="whole", body=answer("whole", reason="One repair with one check.")), split=[self.first()])
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["comment"], len(self.of(p, "work"))), ("whole", "", 1))

    def test_one_that_asks_too_holds_it_with_one_comment_and_vector_is_asked(self):
        for request, words, rule in ((size_request(key=self.AGAIN, decision="question", body=answer("question", reason="May the old runner go?")), "May the old runner go?", "ready.question"),
                                     (size_request(key=self.AGAIN, decision="not_needed", body=answer("not_needed", reason="It is there already.")), "It is there already", "ready.not-needed"),
                                     (size_request(key=self.AGAIN, body="{not json"), self.ASK, "again.unreadable")):
            p = self.with_vector(request, split=[self.first()])
            (size,) = self.of(p, "size")
            self.assertEqual((size["rule"], self.of(p, "work"), self.waits(p)[0][0]), (rule, [], "cannot-pass"))
            self.assertIn(words, size["comment"])
            later = self.with_vector(split=[self.first(), split_line(self.AGAIN, outcome=size["outcome"], rule=rule, children=[], reason=words, at=fx.ago(minutes=2))])
            self.assertEqual((later["size_queue"], self.of(later, "size"), [e["class"] for e in later["unstick_queue"]]), ([], [], ["cannot_pass"]), "no third reading, no second comment")

    def test_after_an_hour_without_an_answer_the_question_stands(self):
        for minutes, stands in ((59, False), (61, True)):
            at = fx.ago(minutes=minutes)
            self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=LABELLED)]
            p = self.with_vector(split=[self.first(at)])
            sizes = [(a["outcome"], a["rule"], self.ASK in a["comment"]) for a in self.of(p, "size")]
            self.assertEqual((sizes, len(p["size_queue"]), self.waits(p)[0][0], self.of(p, "work")),
                             ([("question", "again.no-answer", True)], 0, "cannot-pass", []) if stands else ([], 1, "size", []))

    def test_an_answer_settles_it_without_a_second_reading(self):
        narrowed = [{"repo": "app", "issue": 12, "where": "issue", "move": "narrow", "done_when": "The cache test passes.", "reset": False, "card": "app#12", "why": "Memory.", "run": 1, "at": markers.parse_time(fx.ago(minutes=2))}]
        with mock.patch.object(planner._Planner, "unstick_ok", return_value=narrowed):
            p = self.plan(split=[self.first()])
        self.assertEqual((p["size_queue"], len(self.of(p, "work"))), ([], 1), "VECTOR's")
        old = split_line("size/app/12/20261127T170000Z", outcome="question", rule=sizecheck.ASKED_ONCE, children=[], at=fx.ago(minutes=20))
        p = self.plan(split=[old])
        self.assertEqual((p["size_queue"], len(self.of(p, "work"))), ([], 1), "a person's: the start label put back on")

    def test_the_retro_counts_such_a_ticket_once(self):
        lines = sizecheck.lines([self.first(), split_line(self.AGAIN, outcome="question", rule="ready.question", children=[], at=fx.ago(minutes=2))], ACTIONS_BOT)
        found = sizecheck.measure(lines, [], [], [], {}, NOW)
        self.assertEqual((found["checked"], found["held_for_a_question"]), (1, 1))
        self.assertEqual(sizecheck.measure(lines[:1], [], [], [], {}, NOW)["held_for_a_question"], 0)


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


class Readiness(Planning):
    """The readiness check (2026-12-12; docs/how-it-works.md, "The size
    check"): before a first start the same reading may find one question to
    answer first, or that the ticket should not start at all. Either holds it
    as `cannot-pass` for the lead, never for a writer; VECTOR's narrowing after
    the check's line is the answer, and a person's relabelling starts it whole."""

    QUESTION = "Should the cache live in memory or on disk?"

    def test_only_a_first_start_may_be_held_for_a_question_or_as_not_needed(self):
        for verdict in ("question", "not_needed"):
            read = sizecheck.parse_answer(answer(verdict, reason=self.QUESTION))
            self.assertEqual((read["verdict"], read["by"]), (verdict, "local"))
            self.assertEqual(judged(body=answer(verdict, reason=self.QUESTION))[:2], (verdict, "ready." + verdict.replace("_", "-")))
            self.assertEqual(judged(check=sizecheck.NARROW, body=answer(verdict))[:2], ("person", "narrow.cannot"))
            self.assertEqual(judged(body=answer(verdict), kind="migration")[:2], ("whole", "split.kind"), "a person's kind starts as filed")
            self.assertIsNone(sizecheck.parse_answer(answer(verdict, children=PARTS)), "no parts with a hold")
        frontier = json.loads(answer("question", reason=self.QUESTION))
        self.assertEqual(sizecheck.parse_answer(json.dumps({**frontier, "by": "frontier"}))["by"], "frontier")
        self.assertIsNone(sizecheck.parse_answer(json.dumps({**frontier, "by": "a person"})))
        self.assertIn("question", policies.SIZE_VERDICTS)

    def test_a_question_holds_the_first_start_for_the_lead_and_says_why_on_the_ticket(self):
        """Once the second reading asks too (`AskedOnce`)."""
        first = split_line(KEY, outcome="question", rule=sizecheck.ASKED_ONCE, children=[], reason="Where?", at=fx.ago(minutes=8))
        again = f"size/app/12/{markers.epoch_of(markers.parse_time(fx.ago(minutes=8)))}"
        p = self.plan(size_request(key=again, decision="question", body=answer("question", reason=self.QUESTION)), split=[first])
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["rule"], size["unready"], size["close"]), ("question", "ready.question", False, False))
        self.assertIn(f"one question needs an answer: {self.QUESTION} VECTOR answers it", size["comment"])
        self.assertEqual(self.of(p, "work"), [], "never started while the question is open")
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertEqual(wait["kind"], "cannot-pass")
        self.assertIn(f"the readiness check asks first: {self.QUESTION}", wait["why"])

    def test_a_decision_holds_a_first_start_but_not_of_what_a_person_asked_for(self):
        """lead/deciding.py: two readings agree that the ticket goes against what the owner decided."""
        said = size_request(decision="not_needed", body=answer("not_needed", reason=decisionnote.against("CR-7", "2026-12-03")))
        for name, kept, before, outcome in (("nobody asked", "", False, "not_needed"), ("asked for", stillfound.ASKED, False, "whole"), ("opened again", "", True, "whole")):
            with self.subTest(name), mock.patch.object(planner._Planner, "never_dropped", lambda *_a, **_k: kept), \
                    mock.patch.object(planner._Planner, "decision_dropped", lambda *_a: before):
                p = self.plan(said)
                (size,) = self.of(p, "size")
                self.assertEqual((size["outcome"], bool(self.of(p, "work"))), (outcome, outcome == "whole"))
                self.assertIn("ecision CR-7 of 2026-12-03", size["comment"])
                filed = [t["title"] for a in self.of(p, "event_tickets_line") for t in a["items"]]
                self.assertEqual(filed, ["Bring decision CR-7 up to date with what was asked since"] if kept else [])

    def test_one_readings_note_starts_it_and_stands_on_the_ticket_and_in_the_ghosts_words(self):
        reason = "One outcome in one file. " + decisionnote.note("CR-7", "2026-12-03")
        p = self.plan(size_request(decision="whole", body=answer("whole", reason=reason)))
        (size,) = self.of(p, "size")
        self.assertEqual((size["outcome"], size["comment"], len(self.of(p, "work"))), ("whole", "Started as it is. Decision CR-7 of 2026-12-03 may say otherwise: a hint, no reason to stop.", 1))
        lines = [split_line(KEY, outcome="whole", rule="split.whole", children=[], reason=reason)]
        with mock.patch.object(work.runtime, "ledger_comments", return_value=lines):
            told = work.decision_note_words(None, fx.cfg(), {"repo": "app", "issue": 12})
            self.assertIn("Decision CR-7 of 2026-12-03 of the company may say otherwise", told)
            self.assertEqual(work.decision_note_words(None, fx.cfg(), {"repo": "app", "issue": 13}), "")

    def test_the_line_keeps_holding_it_on_later_ticks(self):
        line = split_line(KEY, outcome="not_needed", rule="ready.not-needed", children=[], reason="The command already exists.")
        p = self.plan(split=[line])
        self.assertEqual((self.of(p, "work"), self.of(p, "size")), ([], []))
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertEqual(wait["kind"], "cannot-pass")
        self.assertIn("may not be needed: The command already exists", wait["why"])

    def test_vectors_narrowing_after_the_line_is_the_answer(self):
        line = split_line(KEY, outcome="question", rule="ready.question", children=[], reason=self.QUESTION, at=fx.ago(minutes=8))
        narrowed = [{"repo": "app", "issue": 12, "where": "issue", "move": "narrow", "done_when": "The cache test passes.", "reset": False, "card": "app#12", "why": "Memory.", "run": 1, "at": markers.parse_time(fx.ago(minutes=2))}]
        earlier = [dict(narrowed[0], at=markers.parse_time(fx.ago(minutes=30)))]
        with mock.patch.object(planner._Planner, "unstick_ok", return_value=earlier):
            self.assertEqual(self.of(self.plan(split=[line]), "work"), [], "a narrowing before the question does not answer it")
        with mock.patch.object(planner._Planner, "unstick_ok", return_value=narrowed):
            self.assertEqual(len(self.of(self.plan(split=[line]), "work")), 1)

    def test_a_person_who_puts_the_label_back_starts_it_whole(self):
        self.gh.events[("app", 12)] = [fx.labeled("agent-ready", at=fx.ago(minutes=10))]
        old = "size/app/12/20261127T170000Z"
        p = self.plan(split=[split_line(old, outcome="question", rule="ready.question", children=[], at=fx.ago(hours=2))])
        self.assertEqual((self.of(p, "size"), p["size_queue"]), ([], []))
        self.assertEqual(len(self.of(p, "work")), 1)

    def test_the_retro_counts_the_holds(self):
        lines = sizecheck.lines([split_line(KEY, outcome="question", rule="ready.question", children=[]),
                                 split_line(f"size/app/13/{EPOCH}", outcome="not_needed", rule="ready.not-needed", children=[])], ACTIONS_BOT)
        found = sizecheck.measure(lines, [], [], [], {}, NOW)
        self.assertEqual((found["checked"], found["held_for_a_question"], found["held_not_needed"]), (2, 1, 1))
