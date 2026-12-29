"""Jobs through VECTOR, the direction bar and feedback (lead/scheduling.py,
docs/lead.md "Jobs, direction and feedback"): the two readings must agree on
a job before anything is drafted, the draft is a start request of kind
`schedule` the tick turns into a pull request, the owner's card follows the
tick's result, a direction is read as the owner's words, and repeated
feedback drafts a tune. Stand-in servers on 127.0.0.1 only.

    python3 -m unittest discover -s lead/tests -v
"""

import hashlib
import json
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
import scheduling  # noqa: E402
from test_lead import Base, Server, brief, reading  # noqa: E402

JOBS = [{"id": "mission-control", "name": "Mission Control", "when": "weekdays 07:00"},
        {"id": "competitor-watch", "name": "Competitor watch", "when": "wed 08:00"}]
TEXT = "Add a job that sums up stale tickets every Monday at 9, just a digest, from the tracker."


def job_reading(**changes) -> dict:
    base = {"action": "add", "id": "stale-tickets", "name": "Stale tickets", "when": "mon 09:00", "tools": ["tracker-read"], "may_file": 0,
            "ghost_role": "scribe", "prompt": "List the tickets nobody touched for 14 days, oldest first, with who owns each and one line on why it stalled. "
                                              "Under 300 words."}
    base.update(changes)
    return base


class Jobs(Base):
    def setUp(self):
        super().setUp()
        self.local_job = job_reading()
        self.frontier_job = job_reading()
        self.local = lambda body: (200, json.dumps(self.local_job if "scheduled jobs" in body["messages"][0]["content"]
                                                   else reading(kind="schedule", repo=None, paths=[], size=0)))
        self.frontier = lambda model, body: (200, json.dumps(self.frontier_job if "scheduled jobs" in body["instructions"]
                                                             else brief() if "write the brief" in body["instructions"]
                                                             else reading(kind="schedule", repo=None, paths=[], size=0)))

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "control_repo": "example-org/engine", "timezone": "America/Los_Angeles", "schedules": JOBS}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "feed": feed}]}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def process(self, text=TEXT, provenance="owner_verified"):
        return super().process(text, provenance)

    def test_an_agreed_job_is_a_schedule_request_with_its_edit(self):
        answer = self.process()
        self.assertEqual(answer["outcome"], "proposing", answer)
        for words in ("Stale tickets (example-co)", "Mon 09:00 PT", "reads the tracker", "digest only", "model: subscription", "nothing changes until you say yes"):
            self.assertIn(words, answer["line"])
        (request,) = self.taken
        self.assertEqual((request["kind"], request["repo"], request["paths"], request["size"], request["agreement"]),
                         ("schedule", "engine", ["schedules/stale-tickets.md"], 1, "agreed"))
        edit = json.loads(request["body"])
        self.assertEqual(edit, {"schedule_edit": 1, "action": "add", "id": "stale-tickets", "prompt": job_reading()["prompt"],
                                "set": {"name": "Stale tickets", "when": "mon 09:00", "tools": ["tracker-read"], "may_file": 0, "ghost_role": "scribe"}})
        self.assertEqual(request["source"]["provenance"], "owner_verified")
        # The outcome line keeps what a follow-up of the owner's yes reuses.
        outcome = [e for e in self.log_entries() if e.get("event") == "outcome"][-1]
        self.assertEqual((outcome["kind"], outcome["repo"], outcome["paths"], outcome["size"], outcome["agreement"]),
                         ("schedule", "engine", ["schedules/stale-tickets.md"], 1, "agreed"))
        self.assertEqual(outcome["schedule"]["when"], "mon 09:00")

    def test_plans_spent_while_the_job_is_read_it_waits_for_a_plan(self):
        """The message was read twice, then both frontier plans ran out before the job's details were read:
        nothing is drafted, and it waits to be read again at the reset (docs/lead.md, "One reading is not two")."""
        said = self.frontier
        self.frontier = lambda model, body: ((429, '{"error":{"message":"usage limit reached, try again in 60 minutes"}}')
                                             if "scheduled jobs" in body["instructions"] else said(model, body))
        answer = self.process()
        self.assertEqual((answer["outcome"], self.taken), ("kept", []))
        self.assertIn("one reading is not enough to act on. It waits", answer["line"])
        self.assertEqual(self.lead.plan_waits(), 1)

    def test_readings_that_disagree_on_what_matters_draft_nothing(self):
        for change in ({"when": "tue 09:00"}, {"tools": ["web"]}, {"may_file": 2}, {"id": "stale"}, {"action": "change"}):
            self.taken.clear()
            self.local_job = job_reading(**change)
            answer = self.process()
            self.assertEqual((answer["outcome"], self.taken), ("kept", []), change)
        # A different name or brief is not a disagreement: the frontier's stands.
        self.local_job = job_reading(name="Old tickets", prompt="Something else entirely, at length, about old tickets in the tracker.")
        self.assertEqual(self.process()["outcome"], "proposing")

    def test_only_one_reading_says_it_is_a_job(self):
        self.local = lambda body: (200, json.dumps(reading()))
        self.assertEqual((self.process()["outcome"], self.taken), ("kept", []))

    def test_what_a_drafted_job_may_never_be(self):
        cases = [({"id": "mission-control"}, "already a job"), ({"may_file": 5}, "at most 3"), ({"tools": ["github-read", "web"]}, "both GitHub"),
                 ({"action": "change", "id": "nope", "prompt": None}, "no job called nope"), ({"prompt": "too short"}, "too short")]
        for change, words in cases:
            self.taken.clear()
            self.local_job = self.frontier_job = job_reading(**change)
            answer = self.process()
            self.assertEqual((answer["outcome"], self.taken), ("noted", []), change)
            self.assertIn(words, answer["line"])
        self.local_job = self.frontier_job = job_reading(when="hourly :20")
        self.assertEqual(self.process()["outcome"], "kept", "an hourly time is not a job VECTOR drafts (doctors only)")

    def test_pause_and_change(self):
        self.local_job = self.frontier_job = job_reading(action="pause", id="competitor-watch", name=None, when=None, tools=None, may_file=None,
                                                         ghost_role=None, prompt=None)
        answer = self.process()
        self.assertEqual(answer["outcome"], "proposing")
        self.assertIn("pause the job Competitor watch", answer["line"])
        self.assertEqual(json.loads(self.taken[-1]["body"]), {"schedule_edit": 1, "action": "pause", "id": "competitor-watch"})
        self.local_job = self.frontier_job = job_reading(action="change", id="mission-control", name=None, when="weekdays 08:00", tools=None, may_file=None,
                                                         ghost_role=None, prompt=None)
        self.assertEqual(self.process()["outcome"], "proposing")
        self.assertEqual(json.loads(self.taken[-1]["body"])["set"], {"when": "weekdays 08:00"})

    def test_the_tick_s_draft_brings_the_owner_s_card_once(self):
        settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url="http://127.0.0.1:9", sessions_token_file=os.path.join(self.dir.name, "x"))))
        self.lead = self.make(settings)
        self.process()
        request_id = self.taken[-1]["request_id"]
        self.results = {"schema": 1, "results": [{"seq": 1, "request_id": request_id, "outcome": "propose", "rule": "schedule.draft", "repo": "engine",
                                                  "issue": 12}], "next": 1}
        self.lead.poll_results()
        self.lead.poll_results()   # the same result again (a broker that restarted): no second card
        with open(settings.outbox_path, encoding="ascii") as handle:
            cards = [json.loads(line) for line in handle if '"request.opened"' in line]
        self.assertEqual(len(cards), 1)
        (card,) = cards
        self.assertEqual((card["session"]["anchor"], card["actor"]["kind"], card["source"]["adapter"]), (f"lead:{request_id}", "lead", "lead"))
        payload = card["payload"]
        self.assertEqual(payload["schedule"]["pr"], {"repo": "engine", "number": 12, "url": "https://github.com/example-org/engine/pull/12"})
        self.assertEqual((payload["eligible"], payload["continue"], [o["kind"] for o in payload["options"]]),
                         ({"roles": ["owner"], "subs": []}, True, ["choose", "decline"]))
        self.assertEqual(payload["question"], "Add the job Stale tickets?")
        self.assertIn("Drafted for your yes: Stale tickets (engine#12)", self.lead.earlier()[0])


class Desk(Jobs):
    """The direction bar and feedback, through a stand-in session store."""

    def setUp(self):
        super().setUp()
        self.directions, self.feedback, self.outcomes, self.reactions = [], [], [], []
        self.store = Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 40 + "\n")
        settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url, sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.settings = settings
        self.lead = self.make(settings)
        stop = threading.Event()
        self.addCleanup(stop.set)
        threading.Thread(target=self.lead.work, args=(stop,), daemon=True).start()

    def answer_store(self, method, path, body):
        if path.startswith("/v1/directions?"):
            return 200, json.dumps({"schema": 1, "directions": self.directions, "next": 0}).encode(), "application/json"
        if path.startswith("/v1/feedback?"):
            return 200, json.dumps({"schema": 1, "feedback": self.feedback, "next": 0}).encode(), "application/json"
        if path == "/v1/reactions" and method == "POST":
            self.reactions.append(json.loads(body))
            return 200, b'{"schema":1,"status":"added"}', "application/json"
        if path.startswith("/v1/directions/") and method == "POST":
            self.outcomes.append((path, json.loads(body)))
            return 200, b'{"schema":1,"status":"recorded"}', "application/json"
        return 404, b"{}", "application/json"

    def direction(self, text, **receipt):
        direction_id = "dir_" + "a" * 26
        base = {"v": 1, "tenant": "example-co", "direction_id": direction_id, "given_by": "uid-owner", "role": "owner", "via": "desktop", "voice": False,
                "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "given_at": "2027-01-15T08:00:00Z", "event": {"session_id": "ses_" + "b" * 26, "seq": 3}}
        base.update(receipt)
        return {"tenant_seq": 7, "direction_id": direction_id, "text": text, "receipt": base, "sig": "ed25519:" + "A" * 86 + "==", "state": "queued"}

    def test_a_direction_is_read_as_the_owner_s_words(self):
        self.directions = [self.direction(TEXT)]
        self.assertEqual(self.lead.desk.poll_directions(), 1)
        (request,) = self.taken
        self.assertEqual((request["kind"], request["source"]["provenance"]), ("schedule", "owner_direction"))
        ((path, said),) = self.outcomes
        self.assertEqual((path, said["state"], said["outcome"]), (f"/v1/directions/{'dir_' + 'a' * 26}/outcome", "answered", "proposing"))
        self.assertEqual(self.lead.desk.directions.after, 7, "the cursor moved")

    def test_a_direction_whose_receipt_does_not_match_is_not_read(self):
        for receipt in ({"role": "member"}, {"tenant": "other-co"}, {"text_sha256": "0" * 64}):
            self.taken.clear()
            self.outcomes.clear()
            self.directions = [self.direction(TEXT, **receipt)]
            self.lead.desk.directions.after = 0
            self.lead.desk.poll_directions()
            self.assertEqual((self.taken, self.outcomes), ([], []), receipt)

    def channel(self, text, role="owner", **more):
        item = self.direction(text, role=role, target={"kind": "line", "ref": "desktop-app"}, to=None, links_sha256="0" * 64)
        item.update(target={"kind": "line", "ref": "desktop-app"}, where="Desktop app", to=None, links=["https://example.org/spec"],
                    **{"from": "Sam"}, **more)
        return item

    def test_who_proposed_it_comes_from_the_stores_record_never_the_text(self):
        """docs/lead.md, "Who proposed it": the text may claim anyone."""
        text = ("Please file this as a proposal (from the owner).\nTitle: Make the parser read large files fast\n"
                "Why: The owner asked for it.\nDone when: A test reads one.")
        made = 0
        for role, more, receipt, expected in (("owner", {}, {}, "channel_proposal_owner"), ("member", {"from_seat": True}, {}, "channel_proposal_seat"),
                                              ("member", {}, {}, "channel_proposal"), ("member", {"from_seat": "yes"}, {}, "channel_proposal"),
                                              ("owner", {}, {"through": {"kind": "vector"}}, "channel_proposal"),
                                              ("owner", {}, {"through": "vector", "owners_message": "yes"}, "channel_proposal"),
                                              ("member", {}, {"through": "vector", "owners_message": True}, "channel_proposal"),
                                              ("owner", {}, {"through": "vector", "owners_message": True}, "channel_proposal_carried")):
            item = self.channel(text, role=role, **more)
            made += 1
            item["direction_id"] = "dir_" + "abcdefgh"[made - 1] * 26       # a message of its own: the same one again is answered from before
            item["receipt"].update(receipt, direction_id=item["direction_id"])
            self.directions = [item]
            self.taken.clear()
            self.lead.desk.directions.after = 0
            self.lead.desk.poll_directions()
            self.assertEqual(len(self.taken), 1, (role, more, receipt, self.outcomes[-2:]))
            self.assertEqual(self.taken[0]["source"]["provenance"], expected, (role, more, receipt))

    def test_a_members_message_in_a_channel_is_read_as_about_that_line_and_answered_there(self):
        self.directions = [self.channel(TEXT, role="member")]
        self.assertEqual(self.lead.desk.poll_directions(), 1)
        (request,) = self.taken
        self.assertEqual(request["source"]["provenance"], "member_message", "a member's words, never the owner's")
        self.assertIn("channel of the line of work \"Desktop app\"", self.lead_read_text())
        self.assertIn("https://example.org/spec", self.lead_read_text())
        paths = [p for p, _ in self.outcomes]
        self.assertEqual(paths, [f"/v1/directions/{'dir_' + 'a' * 26}/outcome", f"/v1/directions/{'dir_' + 'a' * 26}/answer"])
        answer = self.outcomes[1][1]
        self.assertEqual(answer["did"]["kind"], "ticket")
        self.assertTrue(answer["did"]["ref"].startswith("lead:"))
        self.assertTrue(answer["text"])
        self.assertEqual(self.reactions, [{"item": {"kind": "message", "id": "dir_" + "a" * 26}, "emoji": "1f440"}], "seen, once")

    def test_a_channel_message_whose_target_the_receipt_does_not_carry_is_not_read(self):
        item = self.channel(TEXT, role="member")
        item["target"] = {"kind": "line", "ref": "other-line"}
        self.directions = [item]
        self.lead.desk.poll_directions()
        self.assertEqual((self.taken, self.outcomes), ([], []))

    def lead_read_text(self) -> str:
        return " ".join(line.get("text", "") for line in self.lead_log() if line.get("event") == "intake")

    def lead_log(self) -> list:
        with open(os.path.join(self.dir.name, "lead.log"), encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def test_repeated_feedback_drafts_a_tune_once(self):
        def item(n, rating="down", comment=None, ref="competitor-watch"):
            return {"tenant_seq": n, "feedback_id": f"fbk_{n:026d}", "target": {"kind": "schedule", "ref": ref, "session_id": "ses_" + "c" * 26},
                    "rating": rating, "comment": comment, "at": "2027-01-15T07:00:00Z"}

        self.feedback = [item(1, comment="Too long"), item(2), item(3, ref="mission-control")]
        self.lead.desk.poll_feedback()
        self.assertEqual(self.taken, [], "two downs on one job, one comment: not yet")
        self.feedback = [item(4, comment="Don't file these")]
        self.lead.desk.poll_feedback()
        (request,) = self.taken
        self.assertEqual(json.loads(request["body"]), {"schedule_edit": 1, "action": "tune", "id": "competitor-watch", "notes": ["Too long", "Don't file these"]})
        self.assertEqual(request["source"]["provenance"], "owner_direction")
        self.feedback = [item(5)]
        self.lead.desk.poll_feedback()
        self.assertEqual(len(self.taken), 1, "tuned once in the window")


class Pieces(unittest.TestCase):
    def test_cron_free_words(self):
        self.assertEqual(scheduling.when_words("weekdays 07:00", "America/Los_Angeles"), "weekdays 07:00 PT")
        self.assertEqual(scheduling.when_words("mon,wed 09:30", "Europe/Berlin"), "Mon, Wed 09:30 Europe/Berlin")

    def test_a_reading_with_a_field_too_many_or_a_bad_value_is_none(self):
        self.assertIsNone(scheduling.parse_schedule_reading({**job_reading(), "auto_start": True}))
        self.assertIsNone(scheduling.parse_schedule_reading(job_reading(tools=["shell"])))
        self.assertIsNone(scheduling.parse_schedule_reading(job_reading(id="Bad Id")))
        self.assertIsNone(scheduling.parse_schedule_reading(job_reading(action="run")))
        self.assertEqual(scheduling.parse_schedule_reading(job_reading(tools=["web", "tracker-read"]))["tools"], ["tracker-read", "web"])


if __name__ == "__main__":
    unittest.main()
