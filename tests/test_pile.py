"""The lead works the control repository's pile (agentlib/pile.py; 2026-12-09:
971 open issues in example-org/control, 665 digests, 216 on the lead's lane,
the jobs' output piling up unworked). Superseded digests and repeated
findings close into the newer one; what waited a day is filed in the
tracker with its link, then closed; at most PER_TICK moves a tick."""

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx
from fake_github import ACTIONS_BOT

from agentlib import pile

NOW = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)


def issue(number, title, *labels, hours=48, user=ACTIONS_BOT, body="A finding."):
    at = (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"number": number, "title": title, "labels": [{"name": l} for l in labels], "user": {"login": user}, "body": body,
            "created_at": at, "updated_at": at}


def moves(*issues, per_tick=pile.PER_TICK):
    return {d["number"]: (d["move"], d["into"]) for d in pile.decide({i["number"]: i for i in issues}, NOW, (ACTIONS_BOT,), per_tick)}


class Digests(unittest.TestCase):
    def test_a_newer_digest_of_the_same_job_supersedes_the_older(self):
        got = moves(issue(10, "Shift doctor: 2026-12-08 22:41", "digest", "schedule:shift-doctor"),
                    issue(12, "Shift doctor: 2026-12-08 23:37", "digest", "schedule:shift-doctor"),
                    issue(11, "UI scout: 2026-12-08", "digest", "schedule:ui-scout"))
        self.assertEqual(got, {10: ("supersede", 12)}, "the newest of each job stays")


class Findings(unittest.TestCase):
    def test_the_same_finding_again_merges_into_the_newest(self):
        got = moves(issue(20, 'Friction: The reviewer found "Report does not match what ran" on 6 tickets (2026-12-08)', "agent-filed", "for:lead", hours=2),
                    issue(25, 'Friction: The reviewer found "Report does not match what ran" on 4 tickets (2026-12-09)', "agent-filed", "for:lead", hours=1))
        self.assertEqual(got, {20: ("merge", 25)})

    def test_a_day_untriaged_is_filed_in_the_tracker(self):
        self.assertEqual(moves(issue(30, "Shift doctor: the intake job stopped", "for:lead", hours=30)), {30: ("file", 0)})
        self.assertEqual(moves(issue(30, "Shift doctor: the intake job stopped", "for:lead", hours=3)), {}, "not before a day")

    def test_never_a_persons_one_in_progress_a_builders_or_a_founders_matter(self):
        self.assertEqual(moves(issue(40, "A finding", "for:lead", user="a-person")), {})
        for held in ("agent-ready", "agent-working", "agent-stuck", "agent-builder", "for:coordinator", "needs-owner", "agent-state"):
            self.assertEqual(moves(issue(41, "A finding", "for:lead", held)), {}, held)
        self.assertEqual(moves(issue(42, "Buy a second GPU for the lab", "for:lead", body="Purchase a GPU for $900.")), {})

    def test_the_catch_up_runs_in_batches_oldest_first(self):
        many = [issue(n, f"Doctor: {n}", "digest", "schedule:shift-doctor") for n in range(100, 160)]
        got = moves(*many, per_tick=25)
        self.assertEqual(sorted(got), list(range(100, 125)))
        self.assertTrue(all(into == 159 for _move, into in got.values()))


class ThePlanner(unittest.TestCase):
    def test_the_tick_closes_and_files_with_the_link(self):
        from unittest import mock

        from agentlib import planner, trackeritems
        p = planner._Planner.__new__(planner._Planner)
        p.unlisted, p.now, p.actions, p.tracker_notes = set(), NOW, [], []
        p.cfg = mock.Mock(bot_login="acme-bot[bot]", org="acme", control_repo="control")
        p.open_issues = {"control": {i["number"]: i for i in (issue(10, "Doctor: a", "digest", "schedule:shift-doctor"),
                                                              issue(12, "Doctor: b", "digest", "schedule:shift-doctor"),
                                                              issue(30, "The intake job stopped", "for:lead", hours=30))}}
        p.act = lambda type_, why, **fields: p.actions.append({"type": type_, "why": why, **fields})
        p.docs, p.tracker_lines, p.schedule_list, p.ticket_lines = {}, [], [], {}
        p.pile_context = lambda issues: {"tracker": True, "pages": {}, "doctors": set(), "held": set()}
        with mock.patch.object(trackeritems, "target", lambda cfg: ("plane", "ACME")):
            p.handle_pile()
        kinds = [(a["type"], a.get("number")) for a in p.actions]
        # With a tracker, the newest digest closes too: run records are filed closed now (agentlib/schedroute.py).
        self.assertEqual(kinds, [("pile_close", 10), ("pile_close", 12), ("file_tracker_item", 0), ("pile_close", 30)])
        self.assertEqual(p.actions[1]["move"], "outdated")
        p.actions = p.actions[:1] + p.actions[2:]
        filed = p.actions[1]["item"]
        self.assertEqual(filed["key"], "pile/control/30")
        self.assertEqual(filed["link"]["url"], "https://github.com/acme/control/issues/30")
        self.assertIn("superseded, merged or filed", p.tracker_notes[0])


class AnExcludedControlRepository(unittest.TestCase):
    """NORTHWIND's tick 48463660002 (engine 3e9f2267): its control repository is
    out of scope (never `gated`) and named in `exclude_repos` too, so the
    open-items pass over the repositories in scope never listed it, and the
    pile pass found nothing (handle_pile 0.0 s, 355 open issues to 357). The
    pass lists it itself, read only: the repository stays out of scope."""

    def setUp(self):
        from agentlib import config
        self.cfg = config.parse(fx.BUSINESS.replace("exclude_repos:\n", "exclude_repos:\n  - control\n"))
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        # The backlog: 60 open schedule digests of one job, oldest first, and a ready ticket in the control repository that no ghost may take.
        self.gh.items[fx.CONTROL] = [issue(n, f"Shift doctor: {n}", "digest", "schedule:shift-doctor", hours=200 - n) for n in range(100, 160)]
        self.gh.items[fx.CONTROL].append(dict(issue(170, "Change the engine", "agent-ready", user=fx.OWNER, hours=1)))
        self.listed = []
        open_items = self.gh.open_items
        self.gh.open_items = lambda owner, name: (self.listed.append(name), open_items(owner, name))[1]

    def tick(self):
        from agentlib import planner
        return planner.build_plan(self.cfg, self.gh, fx.NOW, 2)

    def test_the_pile_is_listed_read_only_and_migrated_in_batches(self):
        self.assertEqual(self.cfg.excluded_reason(fx.repo(fx.CONTROL)), "the control repo")
        closed = []
        for batch in (25, 25, 9, 0):
            self.listed = []
            plan = self.tick()
            closes = [a for a in plan["actions"] if a["type"] == "pile_close"]
            self.assertEqual(len(closes), batch, closed)
            self.assertEqual(self.listed.count(fx.CONTROL), 1, "listed once, by the pile pass")
            self.assertTrue(all(a["repo"] == fx.CONTROL and a["move"] == "supersede" and a["into"] == 159 for a in closes))
            self.assertFalse([a for a in plan["actions"] if a.get("repo") == fx.CONTROL and a["type"] != "pile_close"],
                             "nothing else is done in the control repository")
            self.assertIn(fx.CONTROL, [e["repo"] for e in plan["repos"]["excluded"]], "it stays out of scope")
            self.assertNotIn(fx.CONTROL, [r["repo"] for r in plan["repos"]["included"]])
            numbers = {a["number"] for a in closes}
            self.assertTrue(numbers.isdisjoint(closed))
            closed += sorted(numbers)
            # Act closes them; the next tick lists what is left.
            self.gh.items[fx.CONTROL] = [i for i in self.gh.items[fx.CONTROL] if i["number"] not in numbers]
        self.assertEqual(closed, list(range(100, 159)), "oldest first; the newest digest stays")
        self.assertEqual([i["number"] for i in self.gh.items[fx.CONTROL]], [159, 170])

    def test_when_it_cannot_be_listed_the_tick_says_so_and_goes_on(self):
        from agentlib.github import GitHubError
        self.gh.fail[f"open_items:{fx.CONTROL}"] = GitHubError(502, "GET", "issues", "Bad Gateway")
        plan = self.tick()
        self.assertFalse([a for a in plan["actions"] if a["type"] == "pile_close"])
        self.assertTrue(any("the pile in the control repository could not be worked" in w for w in plan["warnings"]), plan["warnings"])


if __name__ == "__main__":
    unittest.main()
