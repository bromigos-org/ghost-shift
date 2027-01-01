"""The one order in the tick (agentlib/workorder.py), in grooming and at the
start line. Until 2026-12-17 an urgent ask of the owner's, in this week's
cycle with three items waiting on it, was promoted after a proposal of the
system's own that nobody had accepted and that said "company page", and the
start line never read a priority. Nothing here imports the new module, so each
case can be run on the code of before."""

import inspect
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, NOW

from agentlib.github import GitHubError
from agentlib import forgestarts, goals, planner, schedroute, trackeritems, trackers, triage, workorder

import test_groom as tg
import test_plane as tp

FILL = tg.GROOM.replace("per_tick: 2", "per_tick: 1") + "  fill: true\n"
GOALS = """---
status: draft
owner: octo
quarter: 2026-Q4
reviewed: "2026-11-29"
---
# Goals

## North star
- G1: A company sees its own work on one page, every week.

## Objectives
- O1 (G1): Show the company page with links. Check: the page is live.

## Non-goals
- N1: Money.

## Standing priorities
- P1: Plain first.
"""
OWNER = tg.GOOD.replace("The parser drops", "The owner, 2026-12-02: fix this. The parser drops")


def proposal(n=31, **over):
    return tg.row(n, **{"name": "Show company page links every week", "system": True, "key": "schedule/ui-review/1001/1", "created_at": fx.ago(days=3), **over})


def waits_on(n, ref):
    return tg.row(n, name=f"Use what the parser keeps, part {n}", description_html=tg.GOOD + f"<p>Depends on {ref}.</p>")


class Tick(tp.Base):
    plan = tg.Planned.plan

    def setUp(self):
        super().setUp()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "goals.md")
            with open(path, "w", encoding="utf-8") as out:
                out.write(GOALS)
            held = goals.load(path)
        patch = mock.patch.object(goals, "load", return_value=held)
        patch.start()
        self.addCleanup(patch.stop)

    def refs(self, p):
        return [a["item"]["ref"] for a in self.filed(p)]


class Grooming(Tick):
    def test_the_owners_urgent_ask_goes_before_a_proposal_nobody_accepted(self):
        """The audit's example, 2026-12-17."""
        ask = tg.row(21, priority="urgent", cycle="current", description_html=OWNER, created_at=fx.ago(hours=3))
        p = self.plan(proposal(), ask, *(waits_on(n, "ACME-21") for n in (41, 42, 43)), policy=tg.pol(FILL))
        self.assertEqual(self.refs(p), ["ACME-21"], "one place this tick, and the proposal took it")

    def test_a_proposal_takes_only_the_writers_the_accepted_items_leave(self):
        rows = [tg.row(n, name=f"Keep the last line of file {n}") for n in (21, 22)]
        policy = tg.pol(tg.GROOM.replace("per_tick: 2", "per_tick: 9") + "  fill: true\n")
        wide = tp.cfg(tp.PLANE.replace("open_at_once: 3", "open_at_once: 9").replace("per_tick: 2", "per_tick: 9"))
        slots = wide.limit("max_parallel_work")
        self.cfg = wide
        fillers = [proposal(31 + n, name=f"Show company page {n} links") for n in range(slots + 2)]
        p = self.plan(*fillers, *rows, policy=policy)
        self.assertEqual(self.refs(p)[:2], ["ACME-21", "ACME-22"])
        self.assertEqual(len(self.refs(p)), max(slots, 2), "never more than the free writers, the accepted items counted")

    def test_priority_before_the_cycle_and_the_owners_ask_and_low_last(self):
        rows = [tg.row(21, cycle="current"), tg.row(22, priority="high"), tg.row(23, priority="low", created_at=fx.ago(days=30)),
                tg.row(24, description_html=OWNER, created_at=fx.ago(hours=2))]       # under a day old: not past the caps as an overdue ask
        got = []
        for left in (4, 3, 2, 1):
            p = self.plan(*rows, policy=tg.pol(tg.GROOM.replace("per_tick: 2", "per_tick: 1")))
            got += self.refs(p)
            rows = [r for r in rows if f"ACME-{r['sequence_id']}" not in got]
            self.assertEqual(len(rows), left - 1)
        # Since 27 December 2026 the owner's ask has one of the round's few places (workorder.SOON_PLACES), before "high".
        self.assertEqual(got, ["ACME-24", "ACME-22", "ACME-21", "ACME-23"])

    def test_a_small_item_two_others_wait_on_does_not_pass_an_urgent_one(self):
        p = self.plan(tg.row(21), waits_on(41, "ACME-21"), waits_on(42, "ACME-21"), tg.row(22, priority="urgent"),
                      policy=tg.pol(tg.GROOM.replace("per_tick: 2", "per_tick: 1")))
        self.assertEqual(self.refs(p), ["ACME-22"])

    def test_a_date_long_past_is_a_question_and_moves_nothing_up(self):
        old = tg.row(21, due=(NOW.date() - timedelta(days=8)).isoformat())
        p = self.plan(old, tg.row(22, priority="medium", name="Keep the last line of file 22"), policy=tg.pol(tg.GROOM.replace("per_tick: 2", "per_tick: 1")))
        self.assertEqual(self.refs(p), ["ACME-22"])
        (asked,) = [u for u in p["plane_updates"] if u["key"].startswith("askdue/")]
        self.assertEqual((asked["item"], asked["key"]), (tp.uid(21), f"askdue/{old['due']}"), "once for that date")
        self.assertIn("Is the date still true?", asked["text"])
        self.assertIn("ACME-21", p["ready_held"]["line"], "the lead's line names it")
        near = tg.row(21, due=(NOW.date() - timedelta(days=1)).isoformat())
        p = self.plan(near, tg.row(22, priority="medium", name="Keep the last line of file 22"), policy=tg.pol(tg.GROOM.replace("per_tick: 2", "per_tick: 1")))
        self.assertEqual(self.refs(p), ["ACME-21"], "a day late still counts")
        self.assertFalse([u for u in p["plane_updates"] if u["key"].startswith("askdue/")])

    def test_the_switch_puts_the_order_of_before_back(self):
        self.cfg = tp.cfg(tp.PLANE + "\nwork_order: before\n")
        ask = tg.row(21, priority="urgent", cycle="current", description_html=OWNER, created_at=fx.ago(hours=3))
        p = self.plan(proposal(), ask, policy=tg.pol(FILL))
        self.assertEqual(self.refs(p), ["ACME-31"])


class PersonFirst(Tick):
    """A ticket a person said goes first is never held by the counts that keep the pile small. On 2026-12-21,
    97 stood ready under an `open_at_once` of 16, and one the owner had marked waited behind them."""

    def full(self):
        """Five ready issues and two work slots: three wait, as many as `open_at_once` allows."""
        StartLine.ready(self, 7, 8, 9, 10, 11)
        return [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None) for n in (7, 8, 9, 10, 11)]

    def many(self, **over):
        return [tg.row(n, name=f"Keep the last line of file {n}", **over) for n in range(21, 26)]

    def test_every_marked_ticket_is_promoted_past_the_pile_and_an_unmarked_one_waits(self):
        full = self.full()
        self.assertEqual(self.refs(self.plan(*full, *self.many())), [])
        got = self.refs(self.plan(*full, *self.many(labels=["this-first"]), tg.row(31, priority="urgent", name="Keep the last line of file 31")))
        self.assertEqual(got, [f"ACME-{n}" for n in range(21, 26)], "five, with per_tick 2 and no place under open_at_once")

    def test_the_switch_and_every_check_still_hold_it(self):
        full = self.full()
        self.assertEqual(self.refs(self.plan(*full, *self.many(labels=["this-first"]), autostart=False)), [])
        self.assertEqual(self.refs(self.plan(*full, *self.many(labels=["this-first", "needs-owner"]))), [])
        self.assertEqual(self.refs(self.plan(*full, tg.row(21, labels=["this-first"], description_html="<p>Do something about it.</p>"))), [])

    def test_a_founders_own_proposal_counts_by_its_signed_author_never_by_its_words(self):
        full, key = self.full(), "lead/" + "d" * 32
        said = tg.row(21, system=True, key=key, description_html=OWNER, created_at=fx.ago(hours=2))
        self.gh.state_issue("Triage", 13, [fx.comment(triage.comment(f"plane/{tp.uid(21)}", "accept", "c" * 32, fx.TICK_RUN, "Fine."),
                                                      user=ACTIONS_BOT, at=fx.ago(hours=1))])
        for who, expected in (("seat", []), ("owner", ["ACME-21"])):
            made = trackeritems.item(key, "ACME", "Stop the parser from dropping a file's last line", "")
            self.gh.state_issue("Tracker", 12, [fx.comment(trackeritems.comment("plane", f"lead:{'d' * 32}:{who}", fx.TICK_RUN, made, "n"),
                                                           user=ACTIONS_BOT, at=fx.ago(hours=2))])
            self.assertEqual(self.refs(self.plan(*full, said)), expected, who)

    def test_a_run_github_cannot_show_costs_the_ticket_its_place_not_the_tick(self):
        full, key = self.full(), "lead/" + "d" * 32
        made = trackeritems.item(key, "ACME", "Stop the parser from dropping a file's last line", "")
        self.gh.state_issue("Tracker", 12, [fx.comment(trackeritems.comment("plane", f"lead:{'d' * 32}:owner", fx.TICK_RUN, made, "n"),
                                                       user=ACTIONS_BOT, at=fx.ago(hours=2))])
        with mock.patch.object(planner._Planner, "proposer_of", side_effect=GitHubError(503, "GET", "/runs", "down")):
            p = self.plan(*full, tg.row(21, key=key), tg.row(22, labels=["this-first"], name="Keep the last line of file 22"))
        self.assertEqual(self.refs(p), ["ACME-22"])

    def test_a_days_allowance_used_up_holds_only_the_unmarked(self):
        policy = tg.pol(tg.GROOM.replace("per_day: 8", "per_day: 1"))
        self.ledger(tp.ledger_line(issue=501, n=11, at=fx.ago(hours=2)))
        got = self.refs(self.plan(tg.row(31, priority="urgent", name="Keep the last line of file 31"), *self.many(labels=["this-first"]), policy=policy))
        self.assertEqual(got, [f"ACME-{n}" for n in range(21, 26)])

    def test_a_marked_proposal_nobody_accepted_still_waits_for_a_free_writer(self):
        self.full()
        rows = [proposal(31 + n, name=f"Show company page {n} links", labels=["this-first"]) for n in range(6)]
        slots = self.cfg.limit("max_parallel_work")
        self.assertLessEqual(len(self.refs(self.plan(*rows, policy=tg.pol(FILL)))), slots)

    def test_a_members_own_ready_mark_passes_both_limits_when_marked_first(self):
        full = self.full()
        ready = [tp.item(n) for n in (21, 22, 23)]
        self.assertEqual(self.refs(self.plan(*full, items=ready)), [])
        marked = [tp.item(n, labels=["ghost-ready", "repo:app", "this-first"]) for n in (21, 22, 23)]
        self.assertEqual(self.refs(self.plan(*full, items=marked)), ["ACME-21", "ACME-22", "ACME-23"])


class HeldBeyondPlaces(Tick):
    """Round 52383681092, 2026-12-28: 29 of the 32 places every repository shares stood full of agents' tickets that no free
    place would start, and 72 more were about to join them."""
    POLICY = tg.GROOM.replace("per_tick: 2", "per_tick: 20").replace("per_day: 8", "per_day: 500") + "  fill: true\n"
    HELD = 101

    def setUp(self):
        super().setUp()
        for name in ("phone", "lab", "desktop"):
            self.gh.add_repo(name)
        self.cfg = tp.cfg(tp.PLANE.replace("open_at_once: 3", "open_at_once: 32").replace("per_tick: 2", "per_tick: 20"))

        def wait(tick, name, number, item, *_rest):
            if name != "app":
                return
            if number % 3 == 0:
                tick.wait_for_second(name, number, "scripts/x.py")
            elif number % 3 == 1:
                finished_before(tick, name, number)
            else:
                tick.wait(name, number, "queued", f"work waits: {forgestarts.HELD}, data/work-may-start is not on its default branch")

        def finished_before(tick, name, number):
            tick.wait(name, number, "queued", "its change was written before this repository moved here")
        self.hold = wait

    def stand(self, held, free=0, slots=40):
        """`held` ready tickets of app that nothing here starts, and `free` that wait for a free place alone."""
        numbers = range(1000, 1000 + held + free)
        self.ledger(*(tp.ledger_line(issue=n, n=n) for n in numbers))
        for n in numbers:
            self.mirror(n, n=n, body="x")

        def handle(tick, repo, item, *rest):
            if item["number"] < 1000 + held:
                self.hold(tick, repo["name"], item["number"], item)
            else:
                tick.wait(repo["name"], item["number"], "queued", "every sandbox it may use is taken")
        for name, new in (("handle_issue", handle), ("count_slots", lambda tick: setattr(tick, "slots", slots)),
                          ("second_out", lambda _tick: NOW + timedelta(days=3))):
            patch = mock.patch.object(planner._Planner, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def rows(self, repo, first, count=8, text=tg.GOOD, **over):
        return [tg.row(first + n, name=f"Keep the last line of file {first + n}", labels=[f"repo:{repo}"],
                       description_html=text.replace("Repository: app.", f"Repository: {repo}."), **over) for n in range(count)]

    def by_repo(self, p):
        out = {}
        for a in self.filed(p):
            out[a["repo"]] = out.get(a["repo"], 0) + 1
        return out

    def held(self, p):
        return {t["ref"]: t["held"] for t in p["open_tickets"]}

    def test_a_full_repository_closes_nobody_elses_door_and_does_not_grow(self):
        self.stand(self.HELD)
        rows = self.rows("app", 21, 20, priority="urgent") + self.rows("phone", 51, 5) + self.rows("lab", 61, 5) + self.rows("desktop", 71, 5)
        p = self.plan(*rows, policy=tg.pol(self.POLICY))
        self.assertEqual(self.by_repo(p), {"phone": 5, "lab": 5, "desktop": 5}, "app's urgent ones stood first, and none of them went")
        self.assertEqual({self.held(p)[f"ACME-{n}"] for n in range(21, 41)}, {"repo-full"})
        self.assertFalse([up for up in p["next_up"]["plane"]["ACME"] if int(up["ref"][5:]) < 41], "no free place starts them, so they aren't next")
        self.assertIn("Ready tickets from Plane that no free place would start, so each counts against the 32 places (open_at_once) of its own "
                      "repository only: 101 in app (34 wait for the pull request of a change that is written already, 34 wait until work may start on "
                      "our own Git server, 33 wait for a second company's approval).", p["ready_held"]["line"])

    def test_what_waits_for_a_place_alone_still_counts_for_every_repository(self):
        self.stand(0, free=30)
        p = self.plan(*self.rows("phone", 51), policy=tg.pol(self.POLICY))
        self.assertEqual(self.by_repo(p), {"phone": 2}, "two of the 32 were left")
        self.assertNotIn("no free place would start", p["ready_held"]["line"])

    def test_a_repository_with_a_few_held_ones_gets_the_places_they_leave(self):
        self.stand(29, free=1)
        p = self.plan(*self.rows("app", 21), *self.rows("phone", 51), policy=tg.pol(self.POLICY))
        self.assertEqual(self.by_repo(p), {"app": 2, "phone": 8}, "app: 32 less 29 held and 1 waiting; the others: 32 less 1, less what went before")
        self.assertEqual({w for ref, w in self.held(p).items() if ref in {f"ACME-{n}" for n in range(23, 29)}}, {"waits-for-room"})

    def test_an_overdue_ask_past_the_caps_counts_the_held_ones_of_its_repository_too(self):
        """It goes past `per_tick`, never past the places (`open_at_once`): one promoted there would only be refused when it is filed."""
        self.stand(31)
        policy = tg.pol(self.POLICY.replace("per_tick: 20", "per_tick: 0") + "watchdog:\n  owner_ask_per_tick: 9\n")
        plane = tp.PLANE.replace("open_at_once: 3", "open_at_once: 32").replace("per_tick: 2", "per_tick: 20")
        for more in ("", "\nwork_order: before\n"):             # as the round's few, and as an overdue one of the older order
            with self.subTest(more=more):
                self.cfg = tp.cfg(plane + more)
                p = self.plan(*self.rows("app", 21, 3, OWNER, created_at=fx.ago(hours=30)), *self.rows("phone", 51, 3, OWNER, created_at=fx.ago(hours=30)), policy=policy)
                self.assertEqual(self.by_repo(p), {"app": 1, "phone": 3}, "app: 32 less 31 held")
                self.assertFalse([n for n in p["plane_updates"] if "Not picked up yet" in n["text"]], "none was promoted and then refused")
                if more:
                    continue
                # One that a person said first takes the place that was left (the older order knows no first).
                p = self.plan(*self.rows("app", 21, 3, OWNER, created_at=fx.ago(hours=30)), tg.row(29, name="Show the last file", labels=["repo:app", "this-first"]), policy=policy)
                self.assertEqual({a["item"]["ref"] for a in self.filed(p)}, {"ACME-29"}, "and no ask goes after it")

    def test_an_owners_ask_counts_the_free_ones_that_stand_in_its_repository_too(self):
        self.stand(31, free=1)
        for more in ("", "\nwork_order: before\n"):
            with self.subTest(more=more):
                self.cfg = tp.cfg(tp.PLANE.replace("open_at_once: 3", "open_at_once: 32").replace("per_tick: 2", "per_tick: 20") + more)
                p = self.plan(*self.rows("app", 21, 2, OWNER, created_at=fx.ago(hours=30)), *self.rows("phone", 51, 2, OWNER, created_at=fx.ago(hours=30)),
                              policy=tg.pol(self.POLICY.replace("per_tick: 20", "per_tick: 0") + "watchdog:\n  owner_ask_per_tick: 9\n"))
                self.assertEqual(self.by_repo(p), {"phone": 2}, "31 held and 1 free make 32 in app")

    def test_what_a_person_hands_over_there_is_told_that_it_waits(self):
        self.stand(self.HELD)
        p = self.plan(items=[tp.item(7), tp.item(8, labels=["ghost-ready", "repo:phone"])], policy=tg.pol(self.POLICY))
        self.assertEqual(self.by_repo(p), {"phone": 1})
        self.assertTrue([u for u in p["plane_updates"] if u["key"].startswith("waiting/") and u["text"].startswith("Not picked up yet: 101 items")])

    def test_what_a_person_said_first_goes_there_too(self):
        self.stand(self.HELD)
        p = self.plan(*self.rows("app", 21, 2), policy=tg.pol(self.POLICY))
        self.assertEqual(self.by_repo(p), {})
        with mock.patch.object(planner._Planner, "picked", lambda _tick, ref: ref == "ACME-22"):
            self.assertEqual(self.refs(self.plan(*self.rows("app", 21, 2), policy=tg.pol(self.POLICY))), ["ACME-22"])

    def test_the_rules_it_goes_by_are_the_planners_own(self):
        """A wait carries the name of the method that made it: one renamed would put its tickets back into everyone's count."""
        # `finished_before` comes with the change that starts the finished ones; until then nothing makes such a wait.
        self.assertIn("wait_for_second", workorder.BEYOND)
        for rule in (rule for rule in workorder.BEYOND if rule != "finished_before" or hasattr(planner._Planner, rule)):
            self.assertIn('self.wait(name, number, "queued"', inspect.getsource(getattr(planner._Planner, rule)))
        said = {"kind": "queued", "rule": "dispatch_work", "why": "GitHub's events have not caught up"}
        self.assertEqual(workorder.beyond_places(said, forgestarts.HELD), "")
        self.assertEqual(workorder.beyond_places(dict(said, kind="review", rule="wait_for_second"), forgestarts.HELD), "")


class StartLine(Tick):
    """Ready issues, each the copy of a Plane item, oldest start label first."""

    def ready(self, *numbers, fills=()):
        lines, step = [], min(1, 38 / len(numbers))      # hours between their start labels, all within two days
        for place, n in enumerate(numbers):
            body = trackers.PLANE.ticket_body(tp.parsed(tp.item(n)), "")[0]
            self.gh.items.setdefault("app", []).append(dict(fx.issue(500 + n, ("agent-filed", "agent-plane", "agent-ready"), user=BOT, title=f"Ticket {n}"),
                                                            body=body, created_at=fx.ago(hours=40 - place * step)))
            self.gh.events[("app", 500 + n)] = [fx.labeled("agent-ready", actor=BOT, at=fx.ago(hours=40 - place * step))]
            entry = tp.ledger_line(issue=500 + n, n=n, at=fx.ago(hours=40 - place * step))
            if n in fills:
                entry = dict(entry, body=entry["body"].replace("\n", f"\n{trackers.PLANE.fills_line}\n", 1))
            lines.append(entry)
        self.lines = lines
        self.ledger(*lines)

    def started(self, *rows):
        p = self.plan(*(dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None, **over) for n, over in rows))
        return [(a["issue"] - 500, a.get("why_next")) for a in p["actions"] if a["type"] == "work"]

    def findings(self, *made, word="found"):
        """Findings of the shift doctor the tick has filed: (n of its item, repository, check). The doctor's state still has each as `word`."""
        self.keys, lines, refs, read = {}, [], [], {}
        for n, repo, check in made:
            title = f"Repair number {n} in {repo}"
            e = schedroute.entry(title, tg.GOOD, repo, "Shift doctor", fx.CONTROL, NOW, start=True, fp=schedroute.finding_fp("shift-doctor", f"{check}:{repo}:{n}"))
            line = trackeritems.item(e["identity"], "ACME", e["title"], e["text"], e["labels"])
            lines.append(fx.comment(trackeritems.comment("plane", "schedule:shift-doctor", fx.TICK_RUN, line, "n"), user=ACTIONS_BOT))
            refs.append(fx.comment(schedroute.finding_line(e["identity"], "plane", tp.uid(n), f"ACME-{n}", fx.TICK_RUN), user=ACTIONS_BOT))
            read[schedroute.fp_of(e["identity"])] = {"key": e["identity"], "word": word, "severity": "block", "check": check}
            self.keys[n] = {"system": True, "key": e["identity"], "labels": e["labels"]}
        self.gh.state_issue("Tracker", 12, lines)
        self.gh.state_issue(schedroute.FINDINGS_TITLE, 13, refs)
        patch = mock.patch.object(planner._Planner, "doctor_reading", lambda _planner: read)
        patch.start()
        self.addCleanup(patch.stop)

    def pile(self, *findings, ready=112):
        """2026-12-26, 07:07 UTC: 112 tickets from Plane ready and unstarted, under a limit of 32."""
        self.cfg = tp.cfg(tp.PLANE.replace("open_at_once: 3", "open_at_once: 32"))
        numbers = range(100, 100 + ready)
        self.ready(*numbers)
        self.findings(*findings)
        return [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None) for n in numbers]

    def test_a_red_main_gets_its_copy_past_the_pile_and_another_finding_says_what_holds_it(self):
        rows = self.pile((21, "app", "flakes"), (22, "app", "red_default"), (23, "app", "red_at_github"))
        p = self.plan(*rows, *(tg.row(n, **self.keys[n]) for n in (21, 22, 23)))
        self.assertEqual([a["item"]["ref"] for a in p["actions"] if a.get("how") == "finding"], ["ACME-22", "ACME-23"])
        started = sum(a["type"] == "work" for a in p["actions"])
        (why,) = [n["why"] for n in p["plane_notes"] if n["ref"] == "ACME-21"]
        self.assertRegex(why, r"^its GitHub copy waits: 1[01][0-9] tickets from Plane stand ready and unstarted \(open_at_once 32\)$")
        self.assertEqual(int(why.split()[4]), 112 - started + 2, "with the two copies just made")

    def test_and_starts_first_of_them_all_in_the_next_round(self):
        for seen in (True, False):
            with self.subTest(item_read=seen):
                self.gh.items["app"] = []
                rows = self.pile((21, "app", "flakes"), (22, "app", "red_default"))
                self.newest(22)
                own = [dict(tg.row(22, **self.keys[22]), state={"name": "In Progress", "group": "started"})] if seen else []
                p = self.plan(*rows, *own, tg.row(21, **self.keys[21]))
                works = [a for a in p["actions"] if a["type"] == "work"]
                self.assertEqual(works[0]["issue"], 522, "the newest of 113, and marked by nobody")
                self.assertIn("broken right now. 112 other ready tickets come after it.", works[0]["why_next"])

    def newest(self, n):
        """The copy the tick before made of item `n`: the last of the pile."""
        body = trackers.PLANE.ticket_body(tp.parsed(tp.item(n)), "")[0]
        self.gh.items["app"].append(dict(fx.issue(500 + n, ("agent-filed", "agent-plane", "agent-ready"), user=BOT, title=f"Repair number {n}"), body=body, created_at=fx.ago(hours=1)))
        self.gh.events[("app", 500 + n)] = [fx.labeled("agent-ready", actor=BOT, at=fx.ago(hours=1))]
        self.lines.append(tp.ledger_line(issue=500 + n, n=n, at=fx.ago(hours=1)))
        self.ledger(*self.lines)

    def test_one_that_turned_green_waits_like_any_other(self):
        rows = self.pile()
        self.findings((22, "app", "red_default"), word="passing")
        p = self.plan(*rows, tg.row(22, **self.keys[22]))
        self.assertFalse([a for a in p["actions"] if a.get("how") == "finding"])
        self.assertIn("open_at_once 32", next(n["why"] for n in p["plane_notes"] if n["ref"] == "ACME-22"))

    def test_the_copies_a_tick_still_bound_them_and_the_red_ones_go_first(self):
        rows = self.pile((21, "app", "flakes"), *((n, "app", "red_default") for n in (22, 23, 24, 25)), ready=5)
        p = self.plan(*rows, *(tg.row(n, **self.keys[n]) for n in range(21, 26)))
        self.assertEqual([a["item"]["ref"] for a in p["actions"] if a.get("how") == "finding"], ["ACME-22", "ACME-23", "ACME-24"])
        self.assertEqual({n["ref"]: n["why"].split("(")[1].split(")")[0] for n in p["plane_notes"] if "GitHub copy" in n["why"]}, {"ACME-25": "copies per_tick", "ACME-21": "copies per_tick"})

    def test_the_trackers_priority_now_counts_for_a_ticket_promoted_before(self):
        self.ready(7, 8, 9)
        got = self.started((7, {}), (8, {"priority": "low"}), (9, {"priority": "urgent"}))
        self.assertEqual([n for n, _why in got][:1], [9], "the newest label, marked urgent in Plane since")
        self.assertEqual(got[0][1], "Next because it is marked urgent, and it has waited longest of those. 2 other ready tickets come after it.")
        self.assertEqual([n for n, _why in got], [9, 7, 8][:len(got)])

    def test_this_first_and_a_date_that_must_start_now(self):
        self.ready(7, 8, 9)
        due = (NOW.date()).isoformat()
        got = self.started((7, {"priority": "urgent"}), (8, {"due": due}), (9, {"labels": ["This-First"]}))
        self.assertEqual([n for n, _why in got], [9, 8, 7][:len(got)])

    def test_a_promoted_proposal_nobody_accepted_starts_last(self):
        self.ready(7, 8, fills=(7,))
        got = self.started((7, {"system": True, "key": "schedule/retro/1001/1"}), (8, {"priority": "low"}))
        self.assertEqual([n for n, _why in got], [8, 7][:len(got)])

    def test_a_blocker_already_promoted_goes_with_what_waits_on_it(self):
        self.ready(7, 8)
        rows = [dict(tg.row(7), state={"name": "In Progress", "group": "started"}, description_html=None, priority="high"),
                dict(tg.row(8), state={"name": "In Progress", "group": "started"}, description_html=None),
                dict(waits_on(41, "ACME-8"), priority="urgent")]
        p = self.plan(*rows)
        works = [a for a in p["actions"] if a["type"] == "work"]
        self.assertEqual(works[0]["issue"], 508)
        self.assertIn("another ticket waits on it, one marked urgent", works[0]["why_next"])

    def test_an_alarm_counts_while_its_incident_is_open(self):
        body = ("### Why it matters\n\nThe lab alert DiskFull fired (severity critical) in db. Alertmanager sent it.\n\n---\nFor the system: key ghost/77/event/1")
        for number, text, hours in ((601, "A plain ticket.", 60), (602, body, 30)):
            self.gh.items.setdefault("app", []).append(dict(fx.issue(number, ("agent-filed", "agent-ready"), user=BOT), body=text, created_at=fx.ago(hours=hours)))
            self.gh.events[("app", number)] = [fx.labeled("agent-ready", at=fx.ago(hours=hours))]

        def first(events):
            return next(a["issue"] for a in planner.build_plan(self.cfg, self.gh, NOW, 2, (), event_tickets=events)["actions"] if a["type"] == "work")
        self.assertEqual(first({"tickets": [], "closes": [], "open": ["ghost/77/event/1"]}), 602)
        self.assertEqual(first({"tickets": [], "closes": [], "open": []}), 601, "it cleared: yesterday's alarm moves nothing up")
        self.assertEqual(first({"tickets": [], "closes": []}), 601, "a broker that does not say: a day from the filing, and this is older")
        # The broker says what fires now: its critical alert cleared while a warning still fires, so it is no
        # live critical alarm any more, only a warning's medium.
        def why(events):
            return next(a["why_next"] for a in planner.build_plan(self.cfg, self.gh, NOW, 2, (), event_tickets=events)["actions"] if a["type"] == "work")
        live = why({"tickets": [], "closes": [], "open": ["ghost/77/event/1"], "levels": {"ghost/77/event/1": "critical"}})
        cleared = why({"tickets": [], "closes": [], "open": ["ghost/77/event/1"], "levels": {"ghost/77/event/1": "warning"}})
        self.assertIn("alarm", live)
        self.assertNotIn("alarm", cleared)
        # A ticket filed for a warning whose workload now fires a critical alert is a live critical alarm.
        self.gh.items["app"][-1]["body"] = body.replace("severity critical", "severity warning")
        self.assertIn("alarm", why({"tickets": [], "closes": [], "open": ["ghost/77/event/1"], "levels": {"ghost/77/event/1": "critical"}}))

    def test_with_the_tracker_unread_they_go_oldest_first(self):
        self.ready(7, 8)
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, ())
        self.assertEqual([a["issue"] for a in p["actions"] if a["type"] == "work"], [507, 508][:len([a for a in p["actions"] if a["type"] == "work"])])

    def test_the_switch_puts_the_oldest_label_first_again(self):
        self.ready(7, 9)
        self.cfg = tp.cfg(tp.PLANE + "\nwork_order: before\n")
        got = self.started((7, {}), (9, {"priority": "urgent"}))
        self.assertEqual(got[0], (7, None))


class Ledger(unittest.TestCase):
    def test_the_plane_ledger_keeps_that_a_proposal_only_filled_a_writer(self):
        said = trackers.PLANE.comment("app", 5, tp.uid(7), tp.PROJECT, "ACME-7", fx.TICK_RUN, vouched=True, fills=True)
        (line,) = trackers.PLANE.lines([fx.comment(said, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["fills"], line["vouched"]), (True, True))
        (line,) = trackers.PLANE.lines([tp.ledger_line()], ACTIONS_BOT)
        self.assertIs(line["fills"], False)


if __name__ == "__main__":
    unittest.main()
