"""Fair turns at the tracker's ready places (ticket 7803, agentlib/fairturns.py):
grooming replayed tick after tick against the fake GitHub, with 32 ready
places (`open_at_once`) and 20 promotions a tick (`groom.per_tick`). Each
promotion becomes a ledger line and a ready issue in its repository, as the
tick's act step writes them, so the next tick counts it against the places.
Two repositories, `app` (A, every item older) and `tools` (B), with items
equally urgent; a held item (it waits on an open one) in each."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import planner

import test_groom as tg
import test_plane as tp
import test_work_order_tick as wt

PLACES, PER_TICK = 32, 20
HELD_BY = 300           # an open item no ghost may start: it is on the lead's list
FAIR = tg.GROOM.replace("per_tick: 2", f"per_tick: {PER_TICK}").replace("per_day: 8", "per_day: 200")


def a_item(k: int, **over) -> dict:
    return tg.row(100 + k, created_at=fx.ago(days=200 - k), **over)


def b_item(k: int, **over) -> dict:
    return tg.row(200 + k, created_at=fx.ago(days=100 - k), description_html=tg.GOOD.replace("Repository: app.", "Repository: tools."), **over)


def held(n: int, repo: str) -> dict:
    """Decision-ready but for one thing: it depends on the open ACME-300."""
    return tg.row(n, created_at=fx.ago(days=400), description_html=tg.GOOD.replace("Repository: app.", f"Repository: {repo}.")
                  + f"<p>It depends on ACME-{HELD_BY} for the new reader.</p>")


class FairTurns(tp.Base):
    def setUp(self):
        super().setUp()
        self.gh.add_repo("tools")
        self.cfg = tp.cfg(tp.PLANE.replace("open_at_once: 3", f"open_at_once: {PLACES}").replace("per_tick: 2", f"per_tick: {PER_TICK}"))
        # Both work slots busy all along: nothing ready starts unless a test starts it.
        self.gh.runs += [fx.run(f"work app#{900 + k} new a1") for k in range(2)]
        self.lines: list = []
        self.number = 500
        self.promoted: list = []            # (repository, item number), every tick
        self.held_refs = {f"ACME-{HELD_BY}"}

    def backlog(self, *rows) -> list:
        out = [tg.row(HELD_BY, labels=["for:lead"]), *rows]
        self.held_refs |= {f"ACME-{r['sequence_id']}" for r in rows if f"ACME-{HELD_BY}" in r["description_html"]}
        return out

    def tick(self, rows: list) -> list:
        """One tick of grooming; what it promoted is written back the way the act step does, and leaves the backlog."""
        def found(_planner, identifiers, state="merged"):
            return {"ACME": []}
        with mock.patch.object(planner._Planner, "groom_pulls", found):
            p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=tg.document(*rows),
                                   ghost_policy={"policy": tg.pol(FAIR), "autostart": True})
        self.assertEqual([a for a in p["actions"] if a["type"] == "work"], [], "no work slot is free: nothing starts by itself")
        got = []
        for action in (a for a in p["actions"] if a["type"] == "file_plane_ticket"):
            n = int(action["item"]["ref"].split("-")[1])
            self.number += 1
            self.lines.append(tp.ledger_line(repo=action["repo"], issue=self.number, n=n, at=fx.ago(minutes=90 - len(self.promoted) // PER_TICK)))
            self.gh.items.setdefault(action["repo"], []).append(dict(fx.issue(self.number, ("agent-filed", "agent-plane", "agent-ready"), user=tp.BOT,
                                                                              title=action["title"]), body=action["body"], created_at=fx.ago(hours=1)))
            self.gh.events[(action["repo"], self.number)] = [fx.labeled("agent-ready", actor=tp.BOT, at=fx.ago(hours=1))]
            got.append((action["repo"], n))
        self.ledger(*self.lines)
        self.promoted += got
        rows[:] = [r for r in rows if r["sequence_id"] not in {n for _repo, n in got}]
        # What holds whatever the order: no held item, no item twice, never more ready than the places.
        self.assertFalse({f"ACME-{n}" for _repo, n in got} & self.held_refs, "a held item was promoted")
        self.assertEqual(len(self.promoted), len(set(self.promoted)), "an item was promoted twice")
        self.assertLessEqual(self.ready_count(), PLACES, "more ready than the places")
        self.assertLessEqual(len(got), PER_TICK)
        return got

    def ready_count(self) -> int:
        return sum(1 for name in ("app", "tools") for i in self.gh.items[name] if any(label["name"] == "agent-ready" for label in i["labels"])
                   and not any(label["name"] == "agent-working" for label in i["labels"]))

    def start_one(self, repo: str) -> None:
        """One ready issue of `repo` starts: a place is free."""
        issue = next(i for i in self.gh.items[repo] if i["number"] > 500 and not any(label["name"] == "agent-working" for label in i["labels"]))
        issue["labels"] = [{"name": "agent-filed"}, {"name": "agent-plane"}, {"name": "agent-working"}]

    @staticmethod
    def per_repo(got: list) -> dict:
        return {name: len([1 for repo, _n in got if repo == name]) for name in ("app", "tools")}

    def fill(self):
        rows = self.backlog(*[a_item(k) for k in range(32)], *[b_item(k) for k in range(32)], held(400, "app"), held(401, "tools"))
        first = self.tick(rows)
        second = self.tick(rows)
        return rows, first, second

    def test_two_equal_repositories_share_the_free_places(self):
        rows, first, second = self.fill()
        self.assertEqual(self.per_repo(first), {"app": 10, "tools": 10}, first)
        self.assertEqual(self.per_repo(second), {"app": 6, "tools": 6}, second)
        self.assertEqual(self.ready_count(), PLACES)
        self.assertEqual(self.tick(rows), [], "every place is taken")
        # Each repository's own items still go oldest first.
        for name in ("app", "tools"):
            numbers = [n for repo, n in first + second if repo == name]
            self.assertEqual(numbers, sorted(numbers))

    def test_one_vacancy_a_tick_goes_to_each_in_turn(self):
        rows, _first, _second = self.fill()
        refills = []
        for _ in range(4):
            self.start_one("app")           # always an A ticket starts: the turn still alternates
            got = self.tick(rows)
            self.assertEqual(len(got), 1, got)
            refills.append(got[0][0])
        self.assertEqual(refills, ["app", "tools", "app", "tools"])

    def test_a_lone_repository_fills_every_vacancy(self):
        rows = self.backlog(*[a_item(k) for k in range(40)], held(400, "tools"), held(401, "tools"))
        self.assertEqual(self.per_repo(self.tick(rows)), {"app": 20, "tools": 0})
        self.assertEqual(self.per_repo(self.tick(rows)), {"app": 12, "tools": 0})
        for _ in range(4):
            self.start_one("app")
            self.assertEqual([repo for repo, _n in self.tick(rows)], ["app"], "tools has nothing it could start: its turn is lent")
        self.assertEqual(self.ready_count(), PLACES)

    def test_more_urgent_work_is_never_rotated_behind(self):
        # A was served last, so among equals it is B's turn; A's two urgent items still go first, and so does the A item an urgent B item
        # waits on (the one order lifts it to the place of what waits on it, workorder.Order.lifted).
        self.lines.append(tp.ledger_line(repo="tools", issue=801, n=801, at=fx.ago(hours=5)))
        self.lines.append(tp.ledger_line(repo="app", issue=802, n=802, at=fx.ago(hours=4)))
        self.ledger(*self.lines)
        blocker = a_item(30)
        waiting = b_item(30, priority="urgent")
        waiting["description_html"] += "<p>It depends on ACME-130 for the new reader.</p>"
        rows = self.backlog(a_item(0), a_item(1), a_item(2, priority="urgent"), a_item(3, priority="urgent"), b_item(0), b_item(1), blocker, waiting)
        self.held_refs.add("ACME-230")
        got = [f"ACME-{n}" for _repo, n in self.tick(rows)]
        self.assertEqual(got[:3], ["ACME-102", "ACME-103", "ACME-130"], "urgent first, and what an urgent item waits on, whoever's turn it is")
        self.assertEqual(got[3:], ["ACME-200", "ACME-100", "ACME-201", "ACME-101"], "then the equals, B's turn first")


class ShortWindows(wt.Tick):
    """Both repositories hold 28 ready tickets that no free place would start (workorder.py `beyond_places`). Each counts against
    its own repository's 32 places only, and every ticket promoted this tick counts against every held repository's places
    (the check in `groom` and the take path's `open_at_once`): 4 promotions in all, whoever gets them. Served one repository
    after the other, app took all four and tools none (review of control#100374, round 1)."""
    POLICY = tg.GROOM.replace("per_tick: 2", f"per_tick: {PER_TICK}").replace("per_day: 8", "per_day: 500")
    HELD = 28

    def setUp(self):
        super().setUp()
        self.gh.add_repo("tools")
        self.cfg = tp.cfg(tp.PLANE.replace("open_at_once: 3", f"open_at_once: {PLACES}").replace("per_tick: 2", f"per_tick: {PER_TICK}"))
        lines = []
        for repo, first in (("app", 1000), ("tools", 2000)):
            for n in range(first, first + self.HELD):
                lines.append(tp.ledger_line(repo=repo, issue=n, n=n, at=fx.ago(hours=3)))
                self.gh.items.setdefault(repo, []).append(dict(fx.issue(n, ("agent-filed", "agent-plane", "agent-ready"), user=tp.BOT, title=f"Ticket {n}"),
                                                               body="x", created_at=fx.ago(hours=3)))
                self.gh.events[(repo, n)] = [fx.labeled("agent-ready", actor=tp.BOT, at=fx.ago(hours=3))]
        self.ledger(*lines)

        def handle(tick, repo, item, *_rest):
            # What holds them no free place ends: each waits for a second company's approval (workorder.BEYOND).
            tick.wait_for_second(repo["name"], item["number"], "scripts/x.py")
        for name, new in (("handle_issue", handle), ("count_slots", lambda tick: setattr(tick, "slots", 40)),
                          ("second_out", lambda _tick: NOW + timedelta(days=3))):
            patch = mock.patch.object(planner._Planner, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def test_two_short_windows_take_turns_at_the_places_they_share(self):
        rows = [a_item(k) for k in range(28)] + [b_item(k) for k in range(28)]
        p = self.plan(*rows, policy=tg.pol(self.POLICY))
        self.assertEqual(p["ready_held"]["line"].count("28 in"), 2, p["ready_held"]["line"])
        got = [a["repo"] for a in self.filed(p)]
        self.assertEqual(FairTurns.per_repo([(repo, 0) for repo in got]), {"app": 2, "tools": 2}, got)
        self.assertEqual(got, ["app", "tools", "app", "tools"], "turns, app first: neither was served before and app's are older")


if __name__ == "__main__":
    unittest.main()
