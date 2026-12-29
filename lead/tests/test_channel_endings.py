"""Every "Filing it as a proposal within a tick" said in a channel gets its
ending there (docs/lead.md, "Every promise gets its ending"): the ticket's
number, title and link, why it was not filed, or why it still waits after an
hour. On 2026-12-17 a proposal in the sandbox's General channel had been a
ticket for an hour and the message still read "within a tick".

    python3 -m unittest discover -s lead/tests -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
from test_channel_asks import PROPOSAL, Replay as _Replay  # noqa: E402

T0 = 1800000000.0
TITLE = "Call wrap-up reads Meet's notes and runs when a call ends"
BROWSE = "https://plane.lab.example/example/browse/"
ANSWER = f"/v1/directions/{'dir_' + 'a' * 26}/answer"


class Endings(_Replay):
    # Its stand-ins, not its tests.
    for _name in [n for n in vars(_Replay) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def setUp(self):
        self.clock, self.status_feed, self.store_status = [T0], {}, 200
        super().setUp()
        self.general(PROPOSAL)
        self.outcomes.clear()

    def make(self, settings=None):
        made = super().make(settings)
        made.clock = lambda: self.clock[0]
        return made

    def answer_store(self, method, path, body):
        if self.store_status != 200 and path.endswith("/answer"):
            return self.store_status, b'{"error":"away"}', "application/json"
        return super().answer_store(method, path, body)

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            if self.status_feed is None:
                return 404, b"{}", "application/json"
            feed = {"schema": 1, "repos": self.repos, "timezone": "UTC", "schedules": [], "generated_at": "2027-01-15T09:05:00Z",
                    "waiting": [{"plane_url": f"{BROWSE}EX-3/"}], **self.status_feed}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "feed": feed}]}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def report(self, outcome, rule, seq=1, **more):
        self.results = {"schema": 1, "next": seq, "results": [{"seq": seq, "request_id": self.taken[0]["request_id"], "outcome": outcome, "rule": rule, "repo": "",
                                                               "issue": 0, "at": "2027-01-15T08:09:00Z", **more}]}
        self.lead.poll_results()

    def later(self, seconds):
        self.clock[0] = T0 + seconds
        self.lead.follow_feed_once()

    def said(self):
        return [(body["key"].rsplit("-", 1)[1], body["text"], body["did"]) for path, body in self.outcomes if path == ANSWER]

    def test_filed_is_said_there_with_its_number_title_and_link(self):
        self.report("filed", "tracker_items.proposal", ref="EX-12")
        self.assertEqual(self.said(), [("filed", f"Filed EX-12: {TITLE}. {BROWSE}EX-12/", {"kind": "ticket", "ref": "EX-12", "title": TITLE})])
        self.later(2 * 3600)
        self.later(30 * 3600)
        self.assertEqual(len(self.said()), 1, "one ending, and nothing after it")
        self.assertEqual(self.lead.updates(0)["updates"], [], "not in his chat: it was not said there")
        self.assertEqual(self.lead.ledger.open_records(), [], "one answer was owed, not the work's every step")

    def test_a_tick_from_before_carried_files_it_as_anyones_and_never_loses_it(self):
        """docs/lead.md, "Who proposed it": an older engine refuses a provenance it doesn't know, for good."""
        item = self.direction(PROPOSAL)
        item["receipt"].update(role="owner", through="vector", owners_message=True, direction_id="dir_" + "c" * 26)
        item["direction_id"] = "dir_" + "c" * 26
        self.directions, self.lead.desk.directions.after = [item], 0
        self.taken.clear()
        self.outcomes.clear()
        self.lead.desk.poll_directions()
        self.assertEqual(self.taken[0]["source"]["provenance"], "channel_proposal_carried")
        self.lead = self.make(self.settings)            # started over before the tick answered: its log knows the ask
        self.report("never", "provenance")
        self.lead = self.make(self.settings)
        self.report("never", "provenance")              # the broker's kept answer, read again: not filed a third time
        first, again = self.taken
        self.assertEqual(again["source"], dict(first["source"], provenance="channel_proposal"))
        self.assertEqual((again["title"], again["body"]), (first["title"], first["body"]))
        self.assertNotEqual(again["request_id"], first["request_id"])
        with open(self.settings.log_path, encoding="utf-8") as log:
            events = [json.loads(line) for line in log]
        steps = [e["event"] for e in events if e.get("event") == "follow" and e["request_id"] == again["request_id"]
                 or e.get("event") == "channel_update" and e.get("step") == "refiled"]
        self.assertEqual(steps, ["follow", "channel_update"], "followed before it is said")
        self.assertIs(self.lead._follows[again["request_id"]]["ends"], True, "after a restart too: its wait and its day's end are still said")
        self.outcomes.clear()
        self.taken[:] = [again]
        self.report("filed", "tracker_items.proposal", seq=2, ref="EX-12")
        said = [(path, body["key"].rsplit("-", 1)[1]) for path, body in self.outcomes if path.endswith("/answer")]
        self.assertEqual(said, [("/v1/directions/dir_" + "c" * 26 + "/answer", "filed")])

    def test_a_request_that_is_an_open_ticket_already_says_which(self):
        self.report("filed", "tracker_items.joined", ref="EX-3")
        ((step, text, did),) = self.said()
        self.assertEqual((step, did["ref"]), ("joined", "EX-3"))
        self.assertEqual(text, f"Added to EX-3: {TITLE}. It was asked for there already, so no second ticket was filed. {BROWSE}EX-3/")

    def test_not_filed_says_why_in_words(self):
        for outcome, rule, why in (("never", "tracker-items.proposals-off", "proposals from a channel are switched off in this company's policy.yml"),
                                   ("expired", "not-decided-in-time", "no tick decided it within a day; send it again")):
            with self.subTest(rule=rule):
                self.setUp()
                self.report(outcome, rule)
                self.assertEqual(self.said(), [("not_filed", f"Not filed: {TITLE}. Reason: {why}.", {"kind": "answer"})])

    def test_an_hour_later_it_says_why_it_waits_once_and_still_ends(self):
        self.later(3500)
        self.assertEqual(self.said(), [])
        self.status_feed = {"unfiled_tickets": {"waiting": [{"request_id": self.taken[0]["request_id"], "why": "tracker-items.proposals_per_day"}]}}
        self.later(3700)
        self.later(3800)
        ((step, text, _did),) = self.said()
        self.assertEqual((step, text), ("waiting", f"Still waiting after an hour: {TITLE}. Reason: the day's number of proposals is used up; it is filed on the "
                                                   "first tick with room. I'll say here when it is filed."))
        self.report("filed", "tracker_items.proposal", ref="EX-12")
        self.assertEqual([s for s, _t, _d in self.said()], ["waiting", "filed"])

    def test_why_it_waits_when_the_tick_says_nothing_of_it(self):
        for feed, why in (({"generated_at": "2027-01-15T07:59:00Z"}, "no tick has finished since you sent it"),
                          ({"generated_at": "2027-01-15T08:50:00Z"}, "the last tick did not get it into the tracker; each tick tries again"),
                          (None, "the company's status could not be read, so I can't see what holds it")):
            with self.subTest(feed=feed):
                self.setUp()
                self.status_feed = feed
                self.later(3700)
                self.assertIn(f"Reason: {why}.", self.said()[0][1])

    def test_no_word_in_a_day_ends_it_too(self):
        self.later(3700)
        self.later(26 * 3600)
        self.later(27 * 3600)
        self.assertEqual([s for s, _t, _d in self.said()], ["waiting", "not_filed"])
        self.assertIn("look in the tracker, and send it again if it isn't there", self.said()[1][1])

    def test_a_store_that_is_away_gets_it_a_minute_later(self):
        self.store_status = 503
        self.report("filed", "tracker_items.proposal", ref="EX-12")
        self.later(60)
        self.assertEqual(self.said(), [])
        self.store_status = 200
        self.later(120)
        self.later(180)
        self.assertEqual([s for s, _t, _d in self.said()], ["filed"])

    def test_a_restart_says_it_once(self):
        self.report("filed", "tracker_items.proposal", ref="EX-12")
        self.lead = self.make(self.settings)
        self.lead.poll_results()          # the broker's results again, from the first
        self.later(2 * 3600)
        self.assertEqual([s for s, _t, _d in self.said()], ["filed"])
        self.assertEqual(len(self.said()), 1)

    def test_a_restart_before_the_ending_still_ends_it(self):
        self.lead = self.make(self.settings)
        self.report("filed", "tracker_items.proposal", ref="EX-12")
        self.assertEqual([s for s, _t, _d in self.said()], ["filed"])

    def test_one_followed_by_an_older_lead_is_left_alone(self):
        """Nothing is said now of what nobody answered weeks ago."""
        log = self.settings.log_path
        with open(log, encoding="ascii") as handle:
            lines = [json.loads(line) for line in handle]
        with open(log, "w", encoding="ascii") as handle:
            for line in lines:
                line.pop("ends", None)
                handle.write(json.dumps(line) + "\n")
        self.lead = self.make(self.settings)
        self.later(3 * 86400)
        self.assertEqual(self.said(), [])


if __name__ == "__main__":
    unittest.main()
