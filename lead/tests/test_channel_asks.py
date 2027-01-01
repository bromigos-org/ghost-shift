"""Three coordinator messages in NORTHWIND's General channel (2026-12-11, about
00:42-00:45 UTC on the 12th), replayed through the lead's direction poll as
they came, with stand-in models that read them the way the lead's models
did. Before lead/channelasks.py, VECTOR refused all three: "I could not read
it clearly enough to act on", "I read the ticket two ways ... Say it again
with the title and the owner", "it does not say what to change".

    python3 -m unittest discover -s lead/tests -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hashlib  # noqa: E402
import threading  # noqa: E402

import channelasks  # noqa: E402
import lead  # noqa: E402
import scheduling  # noqa: E402
from test_lead import Base, Server, reading, ticket_reading  # noqa: E402
from test_scheduling import job_reading  # noqa: E402

PROPOSAL = """Please file this as a proposal (from the coordinator).
Title: Call wrap-up reads Meet's notes and runs when a call ends
Why: Nick had a call today, and its notes are in Google Drive, but nothing turned it into tickets. NORTHWIND's call-wrapup schedule has only tracker-read, no meeting-read, so it can't see Meet's notes or transcript. It runs only on the clock (daily 18:20), not when a call ends. It has also stopped twice this week with 'ran 2 times today without filing a digest; giving up'. Bromigos's wrap-up reads Meet and starts on call end (docs/meetings.md, 'With Google Workspace, nobody hands them over').
Done when: call-wrapup lists meeting-read and tracker-read, and has `on: call` plus its daily run. The NORTHWIND broker holds the founders' Google connection with Meet/Drive read. Within an hour of a founders' call ending, Linear has a ticket for each action, assigned to Nick or Louie as said, labelled meeting:<date>, linking the notes. Today's call (2026-12-11) is wrapped up by the first run after the fix.
Size: small"""

MEETING = """Nick just had a meeting, and its notes or transcript are in Google Drive (most likely the Google Meet notes or transcript in a founder's Drive, from today, Dec 11, Pacific). Please find it through the founders' connected Drive and turn every action item into decision-ready Linear tickets:
- one per action;
- assigned to Nick or Louie as the meeting said, or left unassigned if it didn't say;
- each with a plain title, why, what done looks like, a size, and a link to the meeting notes.
Work for the ghosts goes in as normal proposals. Reply here with the list: title, owner, size. If you can't find or read the meeting, say exactly why (no Drive access, which account, what the file is called) so we can fix the access instead of pasting notes by hand."""

CORRECTION = """Correction to the wrap-up proposal I just filed: Google is already connected. The NORTHWIND broker holds Nick's Google connection ('nick', set up this week with `--use all`, plus mail), so the access is there. The gap is only the call-wrapup schedule: it lists tracker-read and not meeting-read, and it runs daily at 18:20 with no `on: call`. Adding meeting-read and `on: call` should be the whole fix. For today's call, read it through that same connection."""

WRAPUP = {"id": "call-wrapup", "name": "Call wrap-up", "when": "daily 18:20", "next_at": "2026-12-12T02:20:00Z", "paused": False,
          "last_outcome": "failed", "last_words": "ran 2 times today without filing a digest; giving up"}
JOBS = [WRAPUP, {"id": "founders-brief", "name": "Founders brief", "when": "weekdays 07:00"}]
NOT_JSON = "I think this is about the wrap-up job."


class Replay(Base):
    """The three messages, as a member's in the General channel, through a
    stand-in session store (as test_scheduling.Desk)."""

    def setUp(self):
        super().setUp()
        self.local_job = self.frontier_job = job_reading()
        self.local = lambda body: (200, json.dumps(self.local_job if "scheduled jobs" in body["messages"][0]["content"]
                                                   else reading(kind="schedule", repo=None, paths=[], size=0)))
        self.frontier = lambda model, body: (200, json.dumps(self.frontier_job if "scheduled jobs" in body["instructions"]
                                                             else reading(kind="schedule", repo=None, paths=[], size=0)))
        self.directions, self.outcomes, self.ordered, self.orders = [], [], [], {}
        self.store = Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 40 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.lead = self.make(self.settings)
        stop = threading.Event()
        self.addCleanup(stop.set)
        threading.Thread(target=self.lead.work, args=(stop,), daemon=True).start()

    def answer_store(self, method, path, body):
        if path.startswith("/v1/directions?"):
            return 200, json.dumps({"schema": 1, "directions": self.directions, "next": 0}).encode(), "application/json"
        if path.endswith("/order") and method == "POST":
            asked = json.loads(body)
            self.ordered.append(asked)
            status, answer = self.orders.get(asked["ref"], (200, {"data": {"result": "posted"}}))
            return status, json.dumps(answer).encode(), "application/json"
        if path.startswith("/v1/directions/") and method == "POST":
            self.outcomes.append((path, json.loads(body)))
            return 200, b'{"schema":1,"status":"recorded"}', "application/json"
        return 200, b'{"schema":1,"status":"added"}', "application/json"

    def direction(self, text):
        direction_id = "dir_" + "a" * 26
        target = {"kind": "company"}
        receipt = {"v": 1, "tenant": "example-co", "direction_id": direction_id, "given_by": "uid-coordinator", "role": "member", "via": "cli",
                   "voice": False, "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "given_at": "2026-12-12T00:43:28Z", "target": target,
                   "links_sha256": "0" * 64, "event": {"session_id": "ses_" + "b" * 26, "seq": 3}}
        return {"tenant_seq": 7, "direction_id": direction_id, "text": text, "receipt": receipt, "sig": "ed25519:" + "A" * 86 + "==",
                "state": "queued", "target": target, "to": None, "links": [], "from": "the coordinator"}

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "control_repo": "example-org/engine", "timezone": "America/Los_Angeles", "schedules": JOBS}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "feed": feed}]}).encode(), "application/json"
        return Base.answer_broker(self, method, path, body)

    def general(self, text):
        self.directions = [self.direction(text)]
        self.taken.clear()
        self.outcomes.clear()
        self.lead.desk.directions.after = 0
        self.assertEqual(self.lead.desk.poll_directions(), 1)
        said = dict(self.outcomes)
        direction = "dir_" + "a" * 26
        return said[f"/v1/directions/{direction}/outcome"], said.get(f"/v1/directions/{direction}/answer")

    def test_the_coordinators_proposal_is_filed_as_one_with_its_fields(self):
        # The models could not read it (as on the day): the proposal never goes to them.
        self.local = lambda body: (200, NOT_JSON)
        self.frontier = lambda model, body: (200, NOT_JSON)
        outcome, answer = self.general(PROPOSAL)
        self.assertEqual(outcome["outcome"], "proposing", outcome)
        self.assertIn("Filing it as a proposal in the tracker within a tick: Call wrap-up reads Meet's notes and runs when a call ends (size small)",
                      outcome["line"])
        (request,) = self.taken
        self.assertEqual((request["kind"], request["target"], request["repo"], request["paths"], request["assignee"], request["agreement"]),
                         ("ticket", "tracker", "", [], "", "agreed"))
        self.assertEqual(request["source"]["provenance"], "channel_proposal", "a proposal, never the owner's word")
        self.assertEqual(request["title"], "Call wrap-up reads Meet's notes and runs when a call ends")
        why = PROPOSAL.split("\nWhy: ")[1].split("\nDone when: ")[0]
        done = PROPOSAL.split("\nDone when: ")[1].split("\nSize: ")[0]
        self.assertEqual(request["body"], f"Why: {why}\n\nDone when: {done}\n\nSize: small", "every field as it was sent, whole")
        self.assertEqual((answer["did"]["kind"], answer["did"]["ref"]), ("ticket", f"lead:{request['request_id']}"))
        self.assertEqual([s for s in self.gateway.seen], [], "no model reads a structured proposal")

    def test_the_meetings_action_items_go_to_the_wrap_up_not_back_as_a_question(self):
        # Two ticket readings that differ on the title (as on the day).
        self.local = lambda body: (200, json.dumps(ticket_reading(title="Turn Nick's Dec 11 meeting action items into Linear tickets", assignee=None,
                                                                   quote="turn every action item into decision-ready Linear tickets")))
        self.frontier = lambda model, body: (200, json.dumps(ticket_reading(title="File one Linear ticket per action item from Nick's Dec 11 meeting",
                                                                            assignee="Nick", quote="Please find it through the founders' connected Drive")))
        outcome, answer = self.general(MEETING)
        self.assertEqual(outcome["outcome"], "answered", outcome)
        line = outcome["line"]
        for words in ("That is the job Call wrap-up's work (call-wrapup)", "one ticket per action item", "every day 18:20 PT",
                      "run it now from its card", "Its last run failed (ran 2 times today without filing a digest; giving up)"):
            self.assertIn(words, line)
        self.assertNotIn("Say it again", line)
        self.assertEqual(self.taken, [], "nothing filed by hand: the job files them")
        self.assertEqual(answer["did"], {"kind": "answer"})

    def test_the_correction_is_answered_with_what_can_change(self):
        self.local_job = self.frontier_job = job_reading(action="change", id="call-wrapup", name=None, when=None, tools=None, may_file=None,
                                                         ghost_role=None, prompt=None)
        outcome, _answer = self.general(CORRECTION)
        self.assertEqual(outcome["outcome"], "noted", outcome)
        line = outcome["line"]
        self.assertNotIn("it does not say what to change", line)
        for words in ("what should change in Call wrap-up (call-wrapup, now every day 18:20 PT)?", "(1) when it runs",
                      "(2) what it reads (github-read, web, tracker-read)", "(3) how many tickets it may file", "meeting-read, on: call are not something I draft",
                      "schedules/call-wrapup.md", "send it as a proposal (Title:, Why:, Done when:, Size: lines)"):
            self.assertIn(words, line)
        self.assertLessEqual(len(line), 600)
        self.assertEqual(self.taken, [])


class Readings(Base):
    def test_a_long_check_or_quote_is_cut_never_the_reading_lost(self):
        long_done = "The wrap-up files one ticket per action " * 12
        found = lead.parse_reading(json.dumps(reading(done=long_done, quote="x" * 700)), ("fix",), ("app",))
        self.assertEqual((len(found["done"]), found["quote"]), (300, "x" * 500))

    def test_a_reading_nobody_can_read_asks_what_it_is(self):
        self.local = lambda body: (200, NOT_JSON)
        self.frontier = lambda model, body: (200, NOT_JSON)
        answer = self.process(text="Sort out the thing from today")
        self.assertEqual(answer["outcome"], "kept")
        self.assertIn("Which is it: (1) a ticket to file", answer["line"])
        self.assertNotIn("could not read it clearly", answer["line"])

    def test_two_readings_of_a_ticket_are_asked_as_options(self):
        line = lead.ticket_question(ticket_reading(title="Rewrite the onboarding emails", assignee=None), ticket_reading())
        self.assertEqual(line, "I kept that, but nothing is filed yet: I read the ticket two ways. Which title: (1) \"Look into zero plan clicks on the "
                               "pricing page\" or (2) \"Rewrite the onboarding emails\"? Whose is it: nobody yet or Louie?")
        self.assertNotIn("Whose", lead.ticket_question(ticket_reading(title="Rewrite the onboarding emails", assignee="louie"), ticket_reading()))


class Proposals(unittest.TestCase):
    def test_the_shape_propose_ticket_sends(self):
        # bromigOS lib/bromigos_mcp.py t_propose_ticket, without a size and with a context line.
        text = ("(Sent in the company's General channel by the coordinator, a member of the company. Answer it there.)\n"
                "Please file this as a proposal (from the coordinator).\nTitle: Fix it\nWhy: Because.\nIt matters.\nDone when: It is fixed.")
        self.assertEqual(channelasks.proposal(text), {"title": "Fix it", "why": "Because.\nIt matters.", "done": "It is fixed.", "size": ""})
        for not_one in ("Please file this as a proposal.\nTitle: x\nDone when: y", "Title: x\nWhy: y\nDone when: z", "File this.\n" + PROPOSAL):
            self.assertIsNone(channelasks.proposal(not_one), not_one)

    def test_a_job_s_work_only_when_the_company_has_the_job(self):
        self.assertEqual(channelasks.job_for(MEETING, {"schedules": JOBS})[0]["id"], "call-wrapup")
        self.assertIsNone(channelasks.job_for(MEETING, {"schedules": JOBS[1:]}))
        self.assertIsNone(channelasks.job_for("File a ticket for the pricing page, assign it to Louie.", {"schedules": JOBS}))


class Questions(unittest.TestCase):
    def test_a_change_naming_nothing_draftable(self):
        jobs = {"call-wrapup": {"name": "Call wrap-up", "when": "daily 18:20"}}
        change = job_reading(action="change", id="call-wrapup", name=None, when=None, tools=None, may_file=None, ghost_role=None, prompt=None)
        self.assertIsNone(scheduling.change_question(dict(change, when="daily 19:00"), jobs, CORRECTION, "UTC"))
        self.assertIsNone(scheduling.change_question(dict(change, id="other"), jobs, CORRECTION, "UTC"))
        line = scheduling.change_question(change, jobs, "Change the wrap-up please", "UTC")
        self.assertTrue(line.startswith("Noted, nothing drafted yet: what should change in Call wrap-up (call-wrapup, now every day 18:20 UTC)?"))
        self.assertNotIn("pull request", line, "nothing named that only a pull request changes")


# ticket 4637's exact message, 2026-12-22 07:03 UTC, sent by VECTOR's account in General.
FIRST = ("Three small proof tickets are filed: ticket 4634 (a shell check that says what a ghost's machine can do), ticket 4635 (one picture, one voice line "
         "and one render on the lab's models) and ticket 4636 (the Android debug app built in a shell). The coordinator needs their results tonight for a "
         "list of what ghosts can and cannot do. Please take them first when you next choose from the backlog, once GitHub's allowance is back at 00:22 "
         "Pacific. Each asks for one run; a failed step is a result to write down, not a reason to stop. If one cannot start, say which rule holds it.")
THREE = ["ticket 4634", "ticket 4635", "ticket 4636"]


class TakeFirst(Replay):
    """ticket 4637: the message that was read as a new ticket."""

    def said(self, text, role="owner", refs=THREE, rest="", told=False, **more):
        self.taken.clear()
        self.outcomes.clear()
        item = dict(self.direction(text), order={"order": "this-first", "refs": refs, "rest": rest, "told": told}, **more)
        item["receipt"]["role"] = role
        with self.lead._refs_lock:
            self.lead._refs.clear()                     # each a message of its own
        self.directions, self.lead.desk.directions.after = [item], 0
        self.lead.desk.poll_directions()
        return next(answer["line"] for path, answer in self.outcomes if path.endswith("/outcome"))

    def test_an_owner_is_answered_for_each_ticket_and_nothing_is_filed(self):
        self.orders = {"ticket 4635": (200, {"data": {"result": "present"}}),
                       "ticket 4636": (422, {"error": {"code": "refused", "message": "this company's tickets live in Linear"}})}
        line = self.said(FIRST, told=True)
        self.assertEqual(self.ordered, [{"ref": ref} for ref in THREE])
        self.assertEqual(self.taken, [], "nothing filed")
        for words in ("Going first now: ticket 4634.", "Already so: ticket 4635.", "Not changed: ticket 4636 (this company's tickets live in Linear)."):
            self.assertIn(words, line)
        self.assertIn("I read the rest of the message as background.", line)
        self.assertNotIn("repository", line)

    def test_anyone_else_is_told_who_may(self):
        for more in ({}, {"from_seat": True}):
            line = self.said(FIRST, role="member", **more)
            self.assertIn("only an owner says which ticket goes first", line)
            self.assertIn("ticket 4636", line)
        self.assertEqual((self.ordered, self.taken), ([], []))

    def test_a_ticket_nobody_has_leaves_the_message_to_the_models(self):
        self.orders = {"UTF-8": (404, {"error": {"code": "not_found"}})}
        self.assertNotIn("UTF-8", self.said("Take UTF-8 first.", refs=["UTF-8"]))

    def test_the_rest_of_the_message_is_still_read(self):
        line = self.said("Take ACME-7 first. Please pause the wrap-up job on Fridays.", refs=["ACME-7"], rest="Please pause the wrap-up job on Fridays.")
        self.assertTrue(line.startswith("Going first now: ACME-7."), line)
        self.assertGreater(len(line), len("Going first now: ACME-7. Every check still holds before a ghost starts one.") + 5, line)


class Order(unittest.TestCase):
    """What the lead takes from the store; reading the words is the store's (sessions/tests/test_seat_tracker.py)."""

    def test_only_a_sound_order_of_the_stores_is_one(self):
        good = {"order": "this-first", "refs": THREE, "rest": " Also this. ", "told": False}
        self.assertEqual(channelasks.order(good), {"order": "this-first", "refs": THREE, "rest": "Also this.", "told": False})
        for bad in (None, "this-first", {}, dict(good, order="urgent"), dict(good, refs=[]), dict(good, refs=["acme"]), dict(good, rest=None)):
            self.assertIsNone(channelasks.order(bad), bad)


if __name__ == "__main__":
    unittest.main()
