"""Tickets the engine took off the ghosts' queue and nobody had since are the
lead's stopped work again (unstickplan.py `handed_back`; docs/lead.md, "Moving
stopped work on"). On 2026-12-24 eleven stood so, the oldest since the 17th. No network."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, FakeGitHub

import act
import test_groom as tg
import test_plane as tp
import test_unstick as tu
from agentlib import config, planner, unstick

N = fx.CONTROL
GATED, WORKFLOW = "scripts/work.py", ".github/workflows/tick.yml"
OLD = "A builder takes this: it needs `{}` changed, and no ghost may change it (it is on the control repository's closed list). It is off the ghosts' queue."
NEW = "A builder takes this: it needs `{}` changed, and a ghost cannot open it (it is closed). It is off the ghosts' queue."
LADDER = "Stopped again: 4 of 4 starts used and no pull request. Rung 4 of 4: the lead decides what is left of it, with the whole trail; it is off the ghosts' queue."


class HandedBack(unittest.TestCase):
    def tick(self, said=OLD.format(GATED), item=(), labels=("agent-builder",), by=BOT, count=1, group="backlog", requests=()):
        gh = self.gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_repo(N)
        rows = []
        for n in range(7, 7 + count):
            gh.add_issue(N, n, labels=labels)
            gh.items[N][-1].update(title="Count the files", body="The digest counts the files it read.", updated_at=fx.ago(days=3))
            gh.comment_map[(N, n)] = [fx.comment(said, user=by, at=fx.ago(days=3))] if said else []
            if item is not None:
                rows.append(tg.row(20 + n, key=f"builder/{N}/{n}", name="Builder: Count the files", labels=list(item), system=True, state={"name": "Backlog", "group": group},
                                   description_html=f"<p>{N}#{n} needs a file changed. A builder does it.</p>", created_at=fx.ago(days=3)))
        policy = tg.pol(tg.GROOM + tu.UNSTICK)
        cfg = config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n  control_repo: gated\n") + tp.PLANE)
        with mock.patch.object(planner._Planner, "groom_pulls", lambda *_a, **_k: {"ACME": []}):
            self.p = planner.build_plan(cfg, gh, NOW, 2, (), plane=tg.document(*rows), ghost_policy={"policy": policy, "autostart": True},
                                        lead={"requests": list(requests), "policy": policy, "autostart": True})
        return self.p["unstick_queue"]

    def test_a_file_vector_may_open_now_puts_it_on_the_leads_list(self):
        for said in (OLD, NEW):
            (card,) = self.tick(said.format(GATED))
            self.assertEqual((card["card"], card["class"]), (f"{N}#7", "aged"))
            self.assertIn("nobody has it since", card["stop"])
            self.assertIn("VECTOR may open that file for a ticket now", card["stop"])
            self.assertIn("rule", card["moves"])

    def test_a_ticket_whose_attempts_ran_out_is_offered_too(self):
        (card,) = self.tick(LADDER)
        self.assertIn("4 of 4 starts used", card["stop"])
        self.assertNotIn("VECTOR may open", card["stop"])
        self.assertEqual(len(self.tick("Handed to the lead: no progress for 5.0 hours (its checks never finished), and 3 tries did not move it.")), 1)

    def test_who_has_it_already_keeps_it(self):
        for over in ({"said": OLD.format(WORKFLOW)}, {"said": OLD.format("AGENTS.md")}, {"item": ("for:lead",)}, {"item": ("queued",)}, {"item": ("for:coordinator",)}, {"item": ("needs-owner",)}, {"item": None}, {"group": "started"},
                     {"said": ""}, {"by": "mallory"}, {"labels": ("agent-builder", "agent-working")}):
            with self.subTest(over=over):
                self.assertEqual(self.tick(**over), [], "a person's file, the lead's lane, its own ticket, or no word of the engine's why")

    def test_two_a_tick_and_every_one_in_turn(self):
        self.assertEqual(len(self.tick(count=9)), 2)
        seen = set()
        for hour in range(12):
            with mock.patch("test_handed_back.NOW", NOW + timedelta(minutes=10 * hour)):
                seen |= {card["card"] for card in self.tick(count=4)}
        self.assertEqual(len(seen), 4)

    def test_the_leads_ruling_starts_it_again_and_the_label_comes_off(self):
        (card,) = self.tick()
        self.tick(requests=[tu.request(card["card"], move="rule", text=tu.body(why="Its file may be opened now; the change is still wanted."))])
        (move,) = [a for a in self.p["actions"] if a["type"] == "unstick"]
        self.assertEqual((move["move"], move["issue"], move["labels"]), ("rule", 7, ["agent-builder"]))
        actor = act.Actor(fx.gated_cfg(), self.gh, self.gh, "main")
        with mock.patch.object(act.Actor, "line", lambda *a, **k: None):
            actor.unstick(move)
        self.assertIn((N, 7, "agent-builder"), [call[-3:] for call in self.gh.did("remove_label")])
        self.assertEqual(len(self.gh.did("add_labels")), 1)

    def test_its_item_closes_once_the_lead_started_it(self):
        line = {"repo": N, "issue": 7, "move": "rule", "where": "issue", "at": NOW}
        for started, over in ((line, 1), (dict(line, at=NOW - timedelta(days=9)), 0), (None, 0)):
            with mock.patch.object(planner._Planner, "unstick_start", lambda *a: started):
                self.tick(labels=("agent-ready",))
            said = [u for u in self.p["plane_updates"] if u["key"].startswith("handoffgoes/")]
            self.assertEqual(len(said), over, started)
            if said:
                self.assertEqual(said[0]["state"], "group:cancelled")
                self.assertIn("the lead started", said[0]["text"])

    def test_the_words(self):
        self.assertEqual(unstick.handed_words([OLD.format("a.py"), "Something else.", NEW.format("b.py")])[0], "b.py")
        self.assertEqual(unstick.handed_words(["He said: " + OLD.format("a.py")]), ("", ""), "the engine's own comment begins so")


if __name__ == "__main__":
    unittest.main()
