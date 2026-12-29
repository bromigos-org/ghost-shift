"""A founder's own coding agents take the company's tickets (ticket 2267,
control#2565; agentlib/outsidelane.py, docs/how-it-works.md "Outside lanes").

Done when: a ticket labelled for the outside lane shows on the Board with
its pull request's state once a pull request claiming it opens.

    python3 -m unittest discover -s tests -p test_outside_lanes.py -v
"""

from __future__ import annotations

import unittest

import fake_github as fx
from fake_github import NOW, OWNER, FakeGitHub

from agentlib import config, feed, outsidelane, planner
from agentlib.github import GitHubError

TICK = 9001
LANE = 'writers:\n  outside:\n    founders:\n      label: "outside:founders"\n      assignees: [nick-gh]\n      who: "the founders\' own agents"\n'


def cfg(extra=LANE):
    return config.parse(fx.BUSINESS + extra)


class Settings(unittest.TestCase):
    def test_a_company_names_its_lane(self):
        (lane,) = cfg().writers_outside
        self.assertEqual((lane.name, lane.label, lane.assignees, lane.who), ("founders", "outside:founders", ("nick-gh",), "the founders' own agents"))
        self.assertEqual(fx.cfg().writers_outside, (), "none named: nothing changes")

    def test_a_wrong_lane_stops_the_load(self):
        bad = {
            "a lane with no way in": 'writers:\n  outside:\n    founders:\n      who: "x"\n',
            "no who": 'writers:\n  outside:\n    founders:\n      label: "outside:founders"\n',
            "the start label": 'writers:\n  outside:\n    founders:\n      label: agent-ready\n      who: "x"\n',
            "a shared label": 'writers:\n  outside:\n    a:\n      label: "out"\n      who: "x"\n    b:\n      label: "out"\n      who: "y"\n',
            "a shared person": 'writers:\n  outside:\n    a:\n      assignees: [nick]\n      who: "x"\n    b:\n      assignees: [Nick]\n      who: "y"\n',
            "an unknown key": 'writers:\n  outside:\n    founders:\n      label: "o"\n      who: "x"\n      model: opus\n',
            "a bad name": 'writers:\n  outside:\n    Founders:\n      label: "o"\n      who: "x"\n',
        }
        for what, text in bad.items():
            with self.subTest(what=what), self.assertRaises(config.ConfigError):
                cfg(text)


class Claims(unittest.TestCase):
    LANES = outsidelane.parse({"founders": {"label": "outside:founders", "assignees": ["nick-gh"], "who": "the founders' own agents"}})

    def test_a_ticket_is_the_lanes_by_label_or_assignee(self):
        self.assertEqual(outsidelane.lane_of(self.LANES, fx.issue(1, ("outside:founders",))).name, "founders")
        self.assertEqual(outsidelane.lane_of(self.LANES, dict(fx.issue(2), assignees=[{"login": "Nick-GH"}])).name, "founders")
        self.assertIsNone(outsidelane.lane_of(self.LANES, fx.issue(3, ("agent-ready",))))

    def test_the_ghosts_rule_claims_it(self):
        self.assertEqual(outsidelane.claim(fx.pull(30, 21, user=OWNER), "main"), 21)
        self.assertIsNone(outsidelane.claim(fx.pull(30, 21, ref="feature/x"), "main"), "not an agent branch")
        self.assertIsNone(outsidelane.claim(fx.pull(30, 21, base="release"), "main"), "not into the default branch")
        self.assertIsNone(outsidelane.claim(fx.pull(30, 21, head_repo="someone/app"), "main"), "from a fork")

    def test_no_lane_no_read(self):
        class NoReads:
            def open_pulls(self, *args):
                raise AssertionError("read")
        self.assertEqual(outsidelane.collect((), NoReads(), "acme", {"app": {1: fx.issue(1, ("outside:founders",))}}, {"app": "main"}, []), [])

    def test_a_failed_read_is_a_warning(self):
        class Fails:
            def open_pulls(self, *args):
                raise GitHubError(502, "GET", "repos/acme/app/pulls", "bad gateway")
        warnings = []
        (ticket,) = outsidelane.collect(self.LANES, Fails(), "acme", {"app": {1: fx.issue(1, ("outside:founders",))}}, {"app": "main"}, warnings)
        self.assertIsNone(ticket["pr"])
        self.assertIn("app: its open pull requests could not be read (502)", warnings[0])


class OnTheBoard(unittest.TestCase):
    def fleet(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_repo(fx.CONTROL)
        # app#21: the founders' ticket, and their agent's pull request #30 claims it.
        gh.add_issue("app", 21, labels=("outside:founders",))
        gh.add_pull("app", 30, 21, labels=(), user=OWNER)
        gh.open_pull_list = [fx.pull(30, 21, user=OWNER)]
        # app#22: theirs too, no pull request yet; app#23: assigned to Nick, a draft claims it.
        gh.add_issue("app", 22, labels=("outside:founders",))
        gh.add_issue("app", 23, labels=())
        next(i for i in gh.items["app"] if i["number"] == 23)["assignees"] = [{"login": "nick-gh"}]
        gh.open_pull_list.append(fx.pull(31, 23, user=OWNER, draft=True))
        return gh

    def board(self, gh):
        c = cfg()
        return feed.build(c, gh, planner.build_plan(c, gh, NOW, 2, [], facts=feed.collect), [], NOW, True, TICK)

    def test_the_ticket_shows_with_its_pull_requests_state(self):
        f = self.board(self.fleet())
        claimed = next(e for e in f["working"] if e["issue"] == 21)
        self.assertEqual((claimed["lane"], claimed["stage"], claimed["pr"]), ("working", "outside", 30))
        self.assertEqual(claimed["phrase"], "Outside lane \u00b7 the founders' own agents \u00b7 pull request #30 open")
        self.assertEqual(claimed["outside"], {"lane": "founders", "who": "the founders' own agents", "pr_state": "open", "both": False})
        self.assertTrue(claimed["pr_url"].endswith("/app/pull/30"))
        draft = next(e for e in f["working"] if e["issue"] == 23)
        self.assertEqual(draft["phrase"], "Outside lane \u00b7 the founders' own agents \u00b7 draft pull request #31")
        waiting = next(e for e in f["waiting"] if e["issue"] == 22)
        self.assertEqual((waiting["lane"], waiting["kind"], waiting["pr"], waiting["waiting_on"]), ("waiting", "outside", None, "other"))
        self.assertEqual(waiting["phrase"], "Outside lane \u00b7 the founders' own agents \u00b7 no pull request yet")
        self.assertNotIn("`", waiting["plain"])
        self.assertLessEqual(len(waiting["plain"]), feed.PLAIN_CHARS)

    def test_no_ghost_starts_it_and_nothing_else_lists_it(self):
        gh = self.fleet()
        c = cfg()
        plan = planner.build_plan(c, gh, NOW, 2, [], facts=feed.collect)
        self.assertFalse([a for a in plan.get("actions") or [] if a.get("repo") == "app" and a.get("issue") in (21, 22, 23)], "no start, review or merge")
        f = feed.build(c, gh, plan, [], NOW, True, TICK)
        cards = [e for e in f["working"] + f["waiting"] + f["needs_person"] + f["proposed"] if e.get("repo") == "app"]
        self.assertEqual(sorted(e["issue"] for e in cards), [21, 22, 23], "one card each")



SENDING = ('writers:\n  outside:\n    founders:\n      label: "outside:founders"\n      who: "the founders\' own agents"\n'
           '      send:\n        labels: ["for:coordinator"]\n        words: [provision]\n        paths: ["infra/**"]\n')


class Sending(unittest.TestCase):
    """The planner sends a ticket to a lane by the lane's `send:` rules, and
    never starts a ticket that carries a lane's label and the start label."""

    def test_the_send_rules(self):
        (lane,) = cfg(SENDING).writers_outside
        self.assertEqual((lane.send_labels, lane.send_words, lane.send_paths), (("for:coordinator",), ("provision",), ("infra/**",)))
        lanes = (lane,)
        self.assertEqual(outsidelane.to_send(lanes, fx.issue(1, ("for:coordinator",)))[1], "it carries `for:coordinator`")
        self.assertEqual(outsidelane.to_send(lanes, dict(fx.issue(2, ()), title="Provision Postgres"))[1], 'its title says "provision"')
        self.assertEqual(outsidelane.to_send(lanes, dict(fx.issue(3, ()), body="agent-may-edit: infra/db.yml"))[1], "it may edit `infra/db.yml`")
        self.assertEqual(outsidelane.to_send(lanes, dict(fx.issue(4, ()), title="Provisioning")), (None, ""), "a whole word only")
        self.assertEqual(outsidelane.to_send(lanes, fx.issue(5, ("for:coordinator", "outside:founders"))), (None, ""), "already the lane's")
        self.assertEqual(outsidelane.to_send(lanes, fx.issue(6, ("for:coordinator", "agent-ready")), ("agent-ready",)), (None, ""), "a ghost's")
        self.assertEqual(outsidelane.to_send((), fx.issue(7, ("for:coordinator",))), (None, ""))
        bad = {"an unknown key": "        model: [x]\n", "not a list": "        labels: x\n"}
        for what, text in bad.items():
            with self.subTest(what=what), self.assertRaises(config.ConfigError):
                cfg('writers:\n  outside:\n    founders:\n      label: "o"\n      who: "x"\n      send:\n' + text)
        with self.assertRaises(config.ConfigError):
            cfg('writers:\n  outside:\n    founders:\n      assignees: [nick]\n      who: "x"\n      send:\n        labels: [a]\n')

    def fleet(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_repo(fx.CONTROL)
        gh.add_issue("app", 40, labels=("for:coordinator",))                      # sent
        gh.add_issue("app", 41, labels=("for:coordinator",))                      # a person took the lane's label off before
        gh.events[("app", 41)].append({"event": "unlabeled", "label": {"name": "outside:founders"}, "actor": {"login": OWNER},
                                       "created_at": fx.ago(hours=2)})
        gh.add_issue("app", 42, labels=("outside:founders", "agent-ready"))       # both: held, never started
        return gh

    def test_the_planner_sends_once_and_never_starts_a_lanes_ticket(self):
        gh, c = self.fleet(), cfg(SENDING)
        plan = planner.build_plan(c, gh, NOW, 2, [], facts=feed.collect)
        (sent,) = [a for a in plan["actions"] if a["type"] == "outside_send"]
        self.assertEqual((sent["repo"], sent["issue"], sent["label"], sent["lane"]), ("app", 40, "outside:founders", "founders"))
        self.assertIn("Take the `outside:founders` label off", sent["comment"])
        self.assertIn("app", plan["write_repos"])
        self.assertFalse([a for a in plan["actions"] if a["type"] == "work"], "no ghost starts #42")
        (held,) = [w for w in plan["waiting"] if w["number"] == 42]
        self.assertEqual(held["kind"], "outside")
        f = feed.build(c, gh, plan, [], NOW, True, TICK)
        (card,) = [e for e in f["working"] + f["waiting"] + f["needs_person"] if e.get("repo") == "app" and e.get("issue") == 42]
        self.assertTrue(card["outside"]["both"])
        self.assertIn("take one off", card["phrase"])

    def test_without_send_rules_nothing_is_sent(self):
        plan = planner.build_plan(cfg(), self.fleet(), NOW, 2, [], facts=feed.collect)
        self.assertFalse([a for a in plan["actions"] if a["type"] == "outside_send"])


if __name__ == "__main__":
    unittest.main()
