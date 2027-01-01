"""One reading is not two (docs/lead.md, "One reading is not two").

The Leads' frontier chain is [lead-main, copilot-claude-opus-5.5, hive]
(lab-infra#1820). With the ChatGPT plan and Claude both used up, the chain
runs on to hive, the local model itself: its answer is not a second
reading. Nor is an answer the gateway served with a model of the local
model's family, nor one whose reply names no model. Such a decision never
starts alone: work that is not urgent waits until a plan is back and is read
again by itself then; urgent work is filed as a proposal that says it rests
on one reading.

    python3 -m unittest discover -s lead/tests -v
"""

import json
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import families  # noqa: E402
import lead  # noqa: E402
from agentlib import responses  # noqa: E402
from test_lead import TEXT, Base, brief, reading  # noqa: E402

CHAIN = ["lead-main", "copilot-claude-opus-5.5", "hive"]
START = 1800000000.0
HOUR = 3600


class Families(unittest.TestCase):
    def test_the_lab_s_routes_and_the_names_replies_carry(self):
        for name, family in (("lead-main", "gpt"), ("chatgpt/gpt-6.3-astra", "gpt"), ("gpt-6.2-sol", "gpt"), ("plan-review", "gpt"),
                             ("copilot-claude-opus-5.5", "claude"), ("github_copilot/claude-opus-5.5", "claude"), ("anthropic/claude-opus-4-8", "claude"),
                             ("copilot-gemini-4-neon", "gemini"), ("github_copilot/gemini-4-neon", "gemini"),
                             ("hive", "lab"), ("HIVE", "lab"), ("openai/nvidia/Qwen3.8-Flash-Next-NVFP4", "lab"), ("nvidia/Qwen3.8-Flash-Next-NVFP4", "lab"),
                             ("RedHatAI/Qwen3.5-9B-FP8-dynamic", "lab"), ("qwen3.8-flash-next", "lab"), ("nemotron-lightning-30b", "lab"),
                             ("", "unknown"), ("mystery-model-9", "unknown"), ("kimi-k3", "unknown"),
                             # Words of two families: either could be behind it.
                             ("gpt-qwen-distill", "unknown"), ("claude-on-nemotron", "unknown"), ("gpt-hive", "unknown"), ("claude-o3", "unknown"),
                             ("gemini/gpt-6.3", "unknown"), ("claude-gpt-6.3", "unknown"), ("gemini/hive", "unknown"), ("?", "unknown"),
                             # `gptq` packs any model: not GPT's word.
                             ("llama-3-8b-gptq", "unknown"), ("gpt4", "gpt"), ("gpt-4o-mini", "gpt"), ("o3-mini", "gpt"),
                             # A route's name is its family's word wherever it stands.
                             ("lead-main/claude-opus-5.5", "unknown"), ("openai/lead-main", "gpt"), ("openai/hive", "lab"),
                             # Words inside other words name nobody.
                             ("mystery-claudette", "unknown"), ("unknown-o123abc", "unknown"), ("geminis-twin", "unknown"), ("ogpt", "unknown"),
                             ("o4-mini", "gpt"), ("claude", "claude"), ("archive-model", "unknown"),
                             # A route's name inside another name is nobody's.
                             ("mystery-cheap-model", "unknown"), ("mystery-hive-x", "unknown"), ("openai/lead-main", "gpt"),
                             # A provider's name says nothing of an unknown model behind it, and makes another family's unknown.
                             ("chatgpt/mystery-model", "unknown"), ("anthropic/mystery", "unknown"), ("gemini/mystery", "unknown"),
                             ("chatgpt-4o-latest", "gpt"), ("gemini/gemini-4-neon", "gemini"), ("claude/gpt-6.3", "unknown"),
                             ("gpt/claude-opus-5.5", "unknown"), ("copilot-claude/gpt-6.3", "unknown"), ("vendor-gemini/claude-x", "unknown"),
                             ("github_copilot/claude-opus-5.5", "claude"), ("openai/nvidia/Qwen3.8-Flash-Next-NVFP4", "lab"),
                             # A family's word at the very end counts too.
                             ("claude-chatgpt", "unknown"), ("gemini-codex", "unknown"), ("qwen-claude", "unknown"),
                             # A maker's name alone names no model.
                             ("nvidia/mystery", "unknown"), ("redhatai/mystery-9b", "unknown")):
            with self.subTest(name=name):
                self.assertEqual(families.family(name), family)

    def test_only_a_known_other_family_is_a_second_reading(self):
        for answered in ("mystery-claudette", "unknown-o123abc", "llama-3-8b-gptq", "mystery-cheap-model", "chatgpt/mystery-model"):
            self.assertFalse(families.second_reading("hive", answered), answered)
        self.assertFalse(families.second_reading("archive-model", "gpt-6.3-astra"), "a local model of no known family")
        self.assertTrue(families.second_reading("hive", "chatgpt/gpt-6.3-astra"))
        self.assertTrue(families.second_reading("hive", "github_copilot/claude-opus-5.5"))
        for answered in ("hive", "openai/nvidia/Qwen3.8-Flash-Next-NVFP4", "RedHatAI/Qwen3.5-9B-FP8-dynamic", "", "mystery-model-9"):
            with self.subTest(answered=answered):
                self.assertFalse(families.second_reading("hive", answered))
        self.assertFalse(families.second_reading("mystery-local", "gpt-6.2-sol"), "a local model nobody knows: fail safe")


class OneReading(Base):
    def setUp(self):
        self.now = [START]
        super().setUp()
        self.spent_plans = {"lead-main": "You have hit your usage limit. Try again in 60 minutes.",
                            "copilot-claude-opus-5.5": "usage_limit_reached: try again in 120 minutes"}
        self.answering = {"lead-main": "chatgpt/gpt-6.3-astra", "copilot-claude-opus-5.5": "github_copilot/claude-opus-5.5", "hive": "hive"}
        self.frontier = self.chain_frontier
        self.reported_model = lambda model: self.answering.get(model, model)
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(frontier_models=CHAIN)))
        self.lead = self.make()

    def make(self, settings=None):
        settings = settings or self.settings
        ids = iter(f"{n:032x}" for n in range(1, 1000))
        clock = lambda: self.now[0]  # noqa: E731
        log = lead.Log(settings.log_path, settings.max_log_bytes, self.lines.append)
        gateway = lead.Gateway(settings, spent=responses.SpentRoutes("", clock=clock), sleep=lambda seconds: None)
        return lead.Lead(settings, gateway, lead.Broker(settings), log, clock=clock, new_id=lambda: next(ids))

    def answer_broker(self, method, path, body):
        # A request id the broker holds already is `known` (broker.py LeadQueue), never taken twice.
        if path == "/v1/lead/requests" and method == "POST" and json.loads(body)["request_id"] in {r["request_id"] for r in self.taken}:
            return 200, b'{"status":"known"}', "application/json"
        return super().answer_broker(method, path, body)

    def chain_frontier(self, model, body):
        if model in self.spent_plans:
            return 429, json.dumps({"error": {"message": self.spent_plans[model]}})
        # The Copilot plan's Claude routes carry the instructions in the user's message (agentlib/responses.py `request_parts`).
        return 200, json.dumps(brief() if "write the brief" in json.dumps(body) else reading())

    def outcomes(self):
        return [entry for entry in self.log_entries() if entry["event"] == "outcome"]

    def test_both_plans_spent_and_hive_answering_waits_and_is_read_again_after_the_reset(self):
        answer = self.process()
        self.assertEqual(answer["outcome"], "kept")
        self.assertEqual(self.taken, [], "nothing filed, nothing started")
        self.assertIn("one reading is not enough", answer["line"])
        self.assertIn("until a plan is back (about 1:00 AM Pacific)", answer["line"], "lead-main's own reset, the sooner of the two")
        self.assertEqual(self.outcomes()[-1]["agreement"], "one-reading")
        self.assertEqual(self.outcomes()[-1]["waits_for"], "plan")
        self.assertEqual(self.lead.plan_waits(), 1)
        receipts = [entry for entry in self.log_entries() if entry["event"] == "model_response" and entry["purpose"] == "reading"]
        self.assertEqual([(e["model"], e["status"], e["response_model"]) for e in receipts],
                         [("lead-main", "unavailable", ""), ("copilot-claude-opus-5.5", "unavailable", ""), ("hive", "ok", "hive")])

        # Before the reset nothing is read again.
        self.now[0] = START + HOUR - 1
        self.assertIsNone(self.lead.due_plan_wait())

        # A restart keeps it waiting (the log).
        again = self.make()
        self.assertEqual(again.plan_waits(), 1)

        # The ChatGPT plan is back: it is read again by itself, now with two readings, and starts.
        self.now[0] = START + HOUR + 1
        self.spent_plans.pop("lead-main")
        job = self.lead.due_plan_wait()
        self.assertEqual(self.lead.plan_waits(), 0)
        self.assertEqual((job.intake_id, job.passes), ("c" * 32, 1))
        self.assertEqual(self.make().plan_waits(), 1, "a restart before its pass ends reads it again")
        answer = self.lead.process(job)
        self.lead.plan_pass_done(job)
        self.assertEqual(answer["outcome"], "starting")
        (request,) = self.taken
        self.assertEqual(request["agreement"], "agreed")
        self.assertEqual(self.make().plan_waits(), 0, "read again: no longer waiting after a restart either")
        # Its second pass is a new event for the session store, never the first one's key.
        events = self.lead.sessions.intake_events(job, "example-co", "starting", "x", request["request_id"], "2027-01-15T09:21:00Z", {})
        self.assertEqual([e["source"]["key"] for e in events], [f"intake/again/{'c' * 32}/1", f"outcome/{'c' * 32}/again-1"])

    def test_tickets_it_ordered_are_ordered_once_and_said_once(self):
        """"Take these first", then something else that has to wait: read again, the tickets keep what was done to them since."""
        rest = TEXT
        job = lead.Job("d" * 32, "Take ACME-7 first. " + rest, "owner_verified", "general", "direction:dir_" + "a" * 26,
                       order={"order": "this-first", "refs": ["ACME-7"], "rest": rest, "told": False}, proposer="owner")
        ordered = []
        with unittest.mock.patch.object(self.lead.desk, "order", side_effect=lambda _id, ref: ordered.append(ref) or "done"):
            line = self.lead.process(job)["line"]
            self.assertTrue(line.startswith("Going first now: ACME-7.") and "until a plan is back" in line, line)
            self.now[0] = START + 2 * HOUR + 1
            self.spent_plans.clear()
            again = self.lead.due_plan_wait()
            line = self.lead.process(again)["line"]
        self.assertEqual((ordered, again.text, "ACME-7" in line), (["ACME-7"], rest, False), line)
        self.assertEqual(len(self.taken), 1, "the rest was filed")

    DIRECTION = "dir_" + "a" * 26

    def waited(self, text=TEXT, ref=f"direction:dir_{'a' * 26}", received="2027-01-15T08:00:00Z", **more):
        """A message that waited for a plan, and the pass that reads it again an hour and more later."""
        self.lead.process(lead.Job("d" * 32, text, "owner_verified", "general", ref, received, in_channel=ref.startswith("direction:"), **more))
        self.assertEqual(self.lead.plan_waits(), 1)
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        return self.lead.due_plan_wait()

    def test_what_came_of_it_is_said_where_it_was_said(self):
        """2026-12-23: a message of 4:32 AM was read again at 4:30 PM and noted, and its thread still said "I'll read it again"."""
        job = self.waited()
        said = []
        with unittest.mock.patch.object(self.lead, "read", return_value=({"intent": "statement"}, {"intent": "statement"}, True, True)), \
                unittest.mock.patch.object(self.lead.desk, "answer", side_effect=lambda *a: said.append(a) or 200):
            self.lead.pass_one(job)
            self.lead.follow_feed_once()
        self.assertEqual(said, [(self.DIRECTION, f"lead-{'a' * 26}-read_again",
                                 "I've read this again, as I said I would. Noted, nothing to start. If you still want something done, say it again.",
                                 {"kind": "answer"})], "once")
        self.assertEqual(self.make()._again, {}, "nor after a restart")

    def test_a_ticket_it_filed_then_is_named_there(self):
        said = []
        with unittest.mock.patch.object(self.lead.desk, "answer", side_effect=lambda *a: said.append(a) or 200):
            self.lead.pass_one(self.waited())
        (request,) = self.taken
        ((_id, _key, text, did),) = said
        self.assertTrue(text.startswith("I've read this again, as I said I would. Starting: "), text)
        self.assertEqual((did["kind"], did["ref"]), ("ticket", f"lead:{request['request_id']}"))

    def test_a_store_that_is_away_is_told_again_and_after_a_restart_too(self):
        answers = []
        with unittest.mock.patch.object(self.lead.desk, "answer", side_effect=lambda *a: answers.append(a) or 503):
            self.lead.pass_one(self.waited())
            self.lead.follow_feed_once()
        self.assertEqual(len(answers), 2, "not taken: a minute later again")
        again = self.make()
        with unittest.mock.patch.object(again.desk, "answer", side_effect=lambda *a: answers.append(a) or 200):
            self.assertEqual((again.tell_read_again(), again.tell_read_again()), (1, 0))
        self.assertEqual(answers[2], answers[0], "the same words under the same key")
        self.assertEqual(self.make()._again, {})

    def test_one_that_waits_on_says_nothing_yet(self):
        job = self.waited()
        self.spent_plans["lead-main"] = self.spent_plans["copilot-claude-opus-5.5"] = "You have hit your usage limit. Try again in 60 minutes."
        with unittest.mock.patch.object(self.lead.desk, "answer") as answer:
            self.lead.pass_one(job)
        self.assertEqual((answer.call_count, self.lead.plan_waits()), (0, 1))

    def test_in_the_owner_s_chat_it_is_an_update_in_the_thread_with_the_words_the_log_may_keep(self):
        job = self.waited(ref="$event:example.org", room="!room:example.org")
        with unittest.mock.patch.object(self.lead, "process", side_effect=lambda j: self.lead._finish(j, "answered", "61 open", kept="The pipeline's numbers")):
            self.lead.pass_one(job)
        (update,) = self.lead.updates(0)["updates"]
        self.assertEqual((update["thread_root"], update["text"]), ("$event:example.org", "I've read this again, as I said I would. The pipeline's numbers"))
        self.assertNotIn("61 open", json.dumps(self.log_entries()))

    def test_a_channel_hears_the_whole_answer_and_the_log_what_it_may_keep(self):
        job, said = self.waited(), []
        with unittest.mock.patch.object(self.lead, "process", side_effect=lambda j: self.lead._finish(j, "answered", "61 open", kept="The pipeline's numbers")), \
                unittest.mock.patch.object(self.lead.desk, "answer", side_effect=lambda *a: said.append(a[2]) or 200):
            self.lead.pass_one(job)
        self.assertEqual(said, ["I've read this again, as I said I would. 61 open"])
        self.assertNotIn("61 open", json.dumps(self.log_entries()))

    def test_one_nobody_said_is_told_to_nobody(self):
        job = self.waited(ref="feedback:job:0123")
        self.lead.pass_one(job)
        self.assertEqual((self.lead._again, [e for e in self.log_entries() if e["event"] == "plan_told"]), ({}, []))

    def test_its_readers_are_told_when_it_was_written_and_what_time_it_is(self):
        def asked():
            return [b for b in (s["body"].decode() for s in self.gateway.seen) if "OWNER MESSAGE" in b and "write the brief" not in b]
        job = self.waited(received="2027-01-15T08:00:00.123Z")
        self.assertFalse([b for b in asked() if "The message was written on" in b], "read at once: nothing to say")
        before = len(asked())
        self.lead.pass_one(job)
        late = asked()[before:]
        self.assertGreaterEqual(len(late), 2, "the local model and the frontier")
        for body in late:
            self.assertIn("The message was written on Friday, January 15, 2027, 12:00 AM Pacific. It is now Friday, January 15, 2027, 2:00 AM Pacific.", body)

    def test_the_work_loop_picks_it_up_by_itself(self):
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        import threading
        stop = threading.Event()
        worker = threading.Thread(target=self.lead.work, args=(stop,), daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if self.taken:
                    break
                worker.join(0.05)
        finally:
            stop.set()
            worker.join(5)
        self.assertEqual([request["agreement"] for request in self.taken], ["agreed"])

    def test_a_plan_back_during_the_pass_is_tried_again_soon(self):
        """lead-main's reset passes while hive is answering: the next look is in a minute, not at Claude's later reset."""
        self.lead.gateway.spent.mark("lead-main", 10)
        self.lead.gateway.spent.mark("copilot-claude-opus-5.5", 5 * HOUR)
        chain = self.frontier

        def frontier(model, body):
            if model == "hive":
                self.now[0] = START + 30             # lead-main came back meanwhile
            return chain(model, body)

        self.frontier = frontier
        self.spent_plans.clear()
        self.process()
        (_job, due, _since) = self.lead._plan_waits["c" * 32]
        self.assertEqual(due, START + 30 + lead.PLAN_RECHECK_SECONDS)

    def test_plans_back_during_a_pass_hive_cannot_answer_is_tried_again_soon(self):
        """Both resets pass while hive is asked, and hive answers nothing usable: still a wait, read again in a minute."""
        self.lead.gateway.spent.mark("lead-main", 10)
        self.lead.gateway.spent.mark("copilot-claude-opus-5.5", 20)
        for hive in ((503, ""), (200, "not json")):
            with self.subTest(hive=hive):
                self.now[0] = START
                self.lead.gateway.spent.mark("lead-main", 10)
                self.lead.gateway.spent.mark("copilot-claude-opus-5.5", 20)
                self.lead._plan_waits.clear()

                def frontier(model, body, hive=hive):
                    self.now[0] = START + 30              # both came back meanwhile
                    return hive

                self.frontier = frontier
                answer = self.process()
                self.assertEqual((answer["outcome"], self.taken), ("kept", []))
                (_job, due, _since) = self.lead._plan_waits["c" * 32]
                self.assertEqual(due, START + 30 + lead.PLAN_RECHECK_SECONDS)

    def test_a_limit_first_met_in_the_pass_that_resets_during_it_is_tried_again_soon(self):
        """No plan was marked before: lead-main says "usage limit" for 10 seconds, Claude for hours, and hive answers
        after lead-main's reset (and once, answers nothing usable): read again in a minute."""
        self.spent_plans = {"lead-main": "usage limit, try again in 10 seconds", "copilot-claude-opus-5.5": "usage limit, try again in 5 hours"}
        chain = self.chain_frontier
        for hive in (None, (503, "")):
            with self.subTest(hive=hive):
                self.now[0] = START
                self.lead.gateway.spent.until.clear()
                self.lead._plan_waits.clear()

                def frontier(model, body, hive=hive):
                    if model == "hive":
                        self.now[0] = START + 30
                        return hive or chain(model, body)
                    return chain(model, body)

                self.frontier = frontier
                self.assertEqual((self.process()["outcome"], self.taken), ("kept", []))
                (_job, due, _since) = self.lead._plan_waits["c" * 32]
                self.assertEqual(due, START + 30 + lead.PLAN_RECHECK_SECONDS)

    def test_still_one_reading_after_the_reset_waits_again(self):
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        self.answering["lead-main"] = "hive"       # the plan is back, but the gateway put the lab's model in
        answer = self.lead.process(self.lead.due_plan_wait())
        self.assertEqual((answer["outcome"], self.taken), ("kept", []))
        self.assertIn("I'll try again at about", answer["line"], "no plan says when: PLAN_RETRY_SECONDS")
        self.assertEqual(self.lead.plan_waits(), 1)

    def test_urgent_work_goes_ahead_as_a_proposal_that_says_so(self):
        urgent = reading(kind="ci-fix", title="Fix the red check on main")
        self.local = lambda body: (200, json.dumps(urgent))
        self.frontier = lambda model, body: (self.chain_frontier(model, body) if model in self.spent_plans or "write the brief" in json.dumps(body)
                                             else (200, json.dumps(urgent)))
        answer = self.process()
        self.assertEqual(answer["outcome"], "proposing", "never started alone")
        self.assertIn("It rests on one reading", answer["line"])
        (request,) = self.taken
        self.assertEqual(request["agreement"], "one-reading")
        self.assertEqual(self.lead.plan_waits(), 0)

    def test_one_urgent_reading_and_one_not_is_not_urgent(self):
        self.local = lambda body: (200, json.dumps(reading(kind="ci-fix")))
        self.assertEqual(self.process()["outcome"], "kept")
        self.assertEqual(self.taken, [])

    def test_a_substitute_in_the_local_family_is_one_reading(self):
        """lead-main answers, but the gateway's reply says the lab's Qwen did."""
        self.spent_plans.clear()
        for answered in ("openai/nvidia/Qwen3.8-Flash-Next-NVFP4", "RedHatAI/Qwen3.5-9B-FP8-dynamic", "hive"):
            with self.subTest(answered=answered):
                self.taken.clear()
                self.answering["lead-main"] = answered
                answer = self.process()
                self.assertEqual((answer["outcome"], self.taken), ("kept", []))
                self.assertEqual(self.outcomes()[-1]["agreement"], "one-reading")

    def test_a_local_reading_the_gateway_served_with_the_frontier_s_family_is_one_reading(self):
        """The gateway put GPT in for hive on the local call, and GPT answers the frontier: one family, one reading."""
        self.spent_plans.clear()
        self.local_reported = "chatgpt/gpt-6.3-astra"
        self.assertEqual((self.process()["outcome"], self.taken), ("kept", []))
        self.local_reported = "openai/nvidia/Qwen3.8-Flash-Next-NVFP4"
        self.assertEqual(self.process()["outcome"], "starting", "the lab's model named: two families")

    def test_a_local_reply_naming_a_model_that_cannot_be_kept_is_one_reading(self):
        """Not the settings' `hive` in its place: a name it gave and we could not keep is of no family."""
        self.spent_plans.clear()
        for reported in ("model\nwith-control-text", None, "", 7, False, [], {}):
            with self.subTest(reported=reported):
                self.local_reported = reported          # there, but no name that can be kept: never the settings' `hive`
                self.assertEqual((self.process()["outcome"], self.taken), ("kept", []))

    def test_a_reread_the_frontier_cannot_answer_waits_again(self):
        """The plan's reset came, but no route answers just then: it keeps waiting, never dropped."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        self.frontier = lambda model, body: (503, "")
        job = self.lead.due_plan_wait()
        answer = self.lead.process(job)
        self.lead.plan_pass_done(job)
        self.assertEqual((answer["outcome"], self.taken), ("kept", []))
        self.assertEqual(self.lead.plan_waits(), 1)
        self.assertEqual(self.make().plan_waits(), 1, "still waiting after a restart")

    def test_a_reread_with_an_unreadable_local_family_answer_waits_again(self):
        """At the reset only hive answers again, and not in the shape asked: no second reading, so it waits again."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.frontier = lambda model, body: self.chain_frontier(model, body) if model in self.spent_plans else (200, "not json")
        job = self.lead.due_plan_wait()
        answer = self.lead.process(job)
        self.lead.plan_pass_done(job)
        self.assertEqual((answer["outcome"], self.taken, self.lead.plan_waits()), ("kept", [], 1))
        self.assertEqual(self.make().plan_waits(), 1)

    def test_a_restart_after_a_reread_was_filed_sends_the_same_request_never_waits_again(self):
        """The reread's request was on its way when the lead stopped, and the plans ran out again by the restart:
        the same request goes again (the broker holds it: `known`), and the owner is told it was filed."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        saved = dict(self.spent_plans)
        self.spent_plans.clear()
        job = self.lead.due_plan_wait()
        self.assertEqual(self.lead.process(job)["outcome"], "starting")
        self.spent_plans.update(saved)               # used up again by the time it is back
        again = self.make()
        replay = again.due_plan_wait()
        self.assertIsNotNone(replay.pending_request)
        answer = again.process(replay)
        again.plan_pass_done(replay)
        self.assertEqual(answer["outcome"], "noted")
        self.assertTrue(answer["line"].startswith("Filed: "), answer["line"])
        self.assertEqual(len(self.taken), 1)
        self.assertEqual((again.plan_waits(), self.make().plan_waits()), (0, 0))

    def test_a_reread_that_fails_with_an_error_keeps_waiting(self):
        """A waiting message leaves the waits only once the broker has it or its outcome is recorded: an error in its pass keeps it."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        job = self.lead.due_plan_wait()
        with unittest.mock.patch.object(self.lead, "process", side_effect=RuntimeError("boom")):
            self.lead.pass_one(job)
        self.assertEqual((self.taken, self.lead.plan_waits()), ([], 1))
        self.assertEqual(self.make().plan_waits(), 1, "and after a restart")
        self.assertNotIn("plan_wait_end", [e["event"] for e in self.log_entries()])
        # Read again by itself later, it is filed then.
        self.now[0] += lead.PLAN_RETRY_SECONDS + 1
        again = self.lead.due_plan_wait()
        self.lead.pass_one(again)
        self.assertEqual((len(self.taken), self.lead.plan_waits()), (1, 0))

    def test_a_reread_whose_brief_fails_keeps_waiting(self):
        """Both readings at the reset, then no brief: not filed, so it stays waiting, also across a restart."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        self.frontier = lambda model, body: ((200, "not a brief") if "write the brief" in json.dumps(body) else self.chain_frontier(model, body))
        job = self.lead.due_plan_wait()
        self.lead.pass_one(job)
        self.assertEqual((self.taken, self.lead.plan_waits()), ([], 1))
        self.assertEqual(self.make().plan_waits(), 1, "and after a restart")
        self.frontier = self.chain_frontier
        self.now[0] += lead.PLAN_RETRY_SECONDS + 1
        self.lead.pass_one(self.lead.due_plan_wait())
        self.assertEqual((len(self.taken), self.lead.plan_waits()), (1, 0))

    def test_a_resend_the_broker_cannot_answer_is_kept_and_sent_again(self):
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        job = self.lead.due_plan_wait()
        self.lead.process(job)
        sent = list(self.taken)
        self.taken.clear()
        again = self.make()
        replay = again.due_plan_wait()
        self.broker_status = 503
        answer = again.process(replay)
        again.plan_pass_done(replay)
        self.assertEqual((answer["outcome"], self.taken), ("kept", []))
        self.assertIn("send the same again", answer["line"])
        self.assertEqual(again.plan_waits(), 1)
        later = self.make()                              # and after one more restart it is still the same request
        self.assertEqual(list(later._plan_waits.values())[0][0].pending_request["request_id"], sent[0]["request_id"])

    def test_a_reread_the_broker_cannot_answer_is_kept_and_sent_again(self):
        """The reread's own first send: lost on the way, it is never read anew; the same request goes again later."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        job = self.lead.due_plan_wait()
        self.broker_status = 503
        answer = self.lead.process(job)
        self.lead.plan_pass_done(job)
        self.assertEqual((answer["outcome"], self.lead.plan_waits()), ("kept", 1))
        self.assertIn("send the same again", answer["line"])
        first = job.pending_request["request_id"]
        self.broker_status = 200
        self.now[0] += lead.PLAN_RETRY_SECONDS + 1
        replay = self.lead.due_plan_wait()
        answer = self.lead.process(replay)
        self.assertEqual(answer["outcome"], "noted")
        self.assertEqual([r["request_id"] for r in self.taken], [first])
        self.assertNotIn("restart", answer["line"], "no restart happened")

    def test_an_urgent_one_reading_request_sent_again_still_says_so(self):
        urgent = reading(kind="ci-fix", title="Fix the red check on main")
        self.local = lambda body: (200, json.dumps(urgent))
        self.frontier = lambda model, body: (self.chain_frontier(model, body) if model in self.spent_plans or "write the brief" in json.dumps(body)
                                             else (200, json.dumps(urgent)))
        job = lead.Job("c" * 32, lead.redact(TEXT), "owner_verified", "matrix", "$event", plan_since=START)
        self.broker_status = 503
        answer = self.lead.process(job)
        self.assertIn("send the same again", answer["line"])
        self.broker_status = 200
        self.now[0] += 2 * HOUR + 1                  # past the plan's reset: it is sent again
        answer = self.lead.process(self.lead.due_plan_wait())
        self.assertEqual(self.taken[0]["agreement"], "one-reading")
        self.assertIn("It rests on one reading", answer["line"])

    def test_a_request_on_its_way_past_the_week_is_never_sent(self):
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        job = self.lead.due_plan_wait()
        self.lead.process(job)
        self.taken.clear()
        self.now[0] = START + lead.PLAN_WAIT_MAX_SECONDS + 1
        replay = self.make().due_plan_wait()
        self.assertIsNotNone(replay.pending_request)
        answer = self.lead.process(replay)
        self.assertEqual((answer["outcome"], self.taken), ("kept", []))
        self.assertIn("It may have been filed just before a restart", answer["line"])

    def test_a_reread_s_request_the_log_cannot_keep_is_not_sent(self):
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        job = self.lead.due_plan_wait()
        self.lead.log.max_bytes = 0
        answer = self.lead.process(job)
        self.assertEqual((answer["outcome"], self.taken), ("kept", []))
        # Not sent, and the wait cannot be noted again either: the owner is told, never promised a later read.
        self.assertIn("something went wrong before it reached the fleet, and I cannot note it", answer["line"])

    def test_a_wait_the_log_cannot_keep_is_not_promised(self):
        self.lead.log.max_bytes = 0                  # full: it takes no more (lead.Log never rotates)
        answer = self.process()
        self.assertEqual((answer["outcome"], self.taken, self.lead.plan_waits()), ("kept", [], 0))
        self.assertIn("Say it again in a while", answer["line"])

    def test_a_wait_never_outlasts_the_week(self):
        """Read again on day 5, the plans say a week more: the next look is at the week's end, which ends it."""
        self.spent_plans = {model: "usage limit, try again in 168 hours" for model in self.spent_plans}
        self.process()
        job = self.lead._plan_waits.pop("c" * 32)[0]
        self.now[0] = START + 5 * 86400
        self.lead.gateway.spent.until.clear()           # asked again, they say a week from now
        self.lead.process(job)
        (_job, due, since) = self.lead._plan_waits["c" * 32]
        self.assertEqual((since, due), (START, START + lead.PLAN_WAIT_MAX_SECONDS + 1))
        self.now[0] = due
        answer = self.lead.process(self.lead.due_plan_wait())
        self.assertIn("for a week", answer["line"])
        self.assertEqual(self.taken, [])

    def test_a_reply_that_names_no_model_or_an_unknown_one_is_one_reading(self):
        self.spent_plans.clear()
        for answered in ("", "mystery-model-9"):
            with self.subTest(answered=answered):
                self.taken.clear()
                self.answering["lead-main"] = answered
                self.assertEqual((self.process()["outcome"], self.taken), ("kept", []))

    def test_two_models_of_different_families_are_unchanged(self):
        self.spent_plans.clear()
        answer = self.process()
        self.assertEqual(answer["outcome"], "starting")
        self.assertEqual(self.taken[0]["agreement"], "agreed")
        self.assertEqual(self.lead.plan_waits(), 0)

    def test_claude_alone_is_a_second_reading(self):
        self.spent_plans.pop("copilot-claude-opus-5.5")
        self.assertEqual(self.process()["outcome"], "starting")
        self.assertEqual(self.taken[0]["agreement"], "agreed")

    def test_a_wait_past_a_week_at_a_restart_ends_with_a_word_to_the_owner(self):
        self.process()
        self.now[0] = START + lead.PLAN_WAIT_MAX_SECONDS + 1
        again = self.make()
        self.assertEqual(again.plan_waits(), 1, "never dropped without a word")
        job = again.due_plan_wait()
        answer = again.process(job)
        again.plan_pass_done(job)
        self.assertIn("for a week", answer["line"])
        self.assertNotEqual(self.outcomes()[-1].get("agreement"), "one-reading", "no longer counted as waiting")
        self.assertEqual(self.make().plan_waits(), 0)

    def test_a_busy_line_does_not_starve_a_wait(self):
        """The worker looks before each job, not only when the line is empty: with a message always waiting
        in the line, the one whose plan is back is still read."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        import threading
        real, seen = self.lead.process, []

        def busy(n):
            return lead.Job(f"{n + 100:032x}", "Thanks, nothing to do.", "owner_verified", "matrix", f"$busy{n}")

        def process(job):
            seen.append(job.intake_id)
            if job.intake_id != "c" * 32 and len(seen) < 50:
                self.lead.jobs.put_nowait(busy(len(seen)))      # another message is always in the line
                return {"outcome": "noted"}
            return real(job)

        self.lead.process = process
        self.lead.jobs.put_nowait(busy(0))
        stop = threading.Event()
        worker = threading.Thread(target=self.lead.work, args=(stop,), daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if self.taken:
                    break
                worker.join(0.05)
        finally:
            stop.set()
            worker.join(5)
        self.assertIn("c" * 32, seen)
        self.assertEqual([request["agreement"] for request in self.taken], ["agreed"])

    def test_a_week_without_a_plan_ends_it(self):
        self.process()
        self.now[0] = START + lead.PLAN_WAIT_MAX_SECONDS + 1
        answer = self.lead.process(self.lead.due_plan_wait())
        self.assertEqual((answer["outcome"], self.taken, self.lead.plan_waits()), ("kept", [], 0))
        self.assertIn("for a week", answer["line"])

    def test_a_plan_back_after_a_week_still_ends_it(self):
        """Past a week it is never acted on, even with two readings to be had."""
        self.process()
        self.now[0] = START + lead.PLAN_WAIT_MAX_SECONDS + 1
        self.spent_plans.clear()
        answer = self.lead.process(self.lead.due_plan_wait())
        self.assertEqual((answer["outcome"], self.taken), ("kept", []))
        self.assertIn("for a week", answer["line"])

    def test_a_pass_replayed_after_a_restart_is_the_same_request(self):
        """The broker took the request, then the lead stopped before the pass ended: the pass is read
        again with the same request id, which the broker answers `known`."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        self.spent_plans.clear()
        job = self.lead.due_plan_wait()
        self.assertEqual(self.lead.process(job)["outcome"], "starting")
        again = self.make()                     # no plan_pass_done: the restart came first
        replay = again.due_plan_wait()
        self.assertEqual(replay.intake_id, job.intake_id)
        answer = again.process(replay)
        self.assertEqual(len(self.taken), 1, "the broker takes it once (`known`)")
        self.assertNotEqual(self.taken[0]["request_id"], f"{1:032x}", "not the line's next new id")
        # What the broker holds is the first pass's decision: the replay says nothing of its own.
        self.assertEqual(answer["outcome"], "noted")
        self.assertTrue(answer["line"].startswith("Filed: "), answer["line"])

    def test_a_full_line_does_not_starve_a_wait_and_waits_do_not_starve_the_line(self):
        """Due waits and the line take turns: a wait goes first, then never two running while the line holds one."""
        self.process()
        self.now[0] = START + 2 * HOUR + 1
        import queue
        import threading
        n = 0
        try:
            while True:
                self.lead.jobs.put_nowait(lead.Job(f"{n + 100:032x}", "Thanks, nothing to do.", "owner_verified", "matrix", f"$full{n}"))
                n += 1
        except queue.Full:
            pass
        for k in range(3):          # more waits come due
            other = lead.Job(f"{k + 900:032x}", "x", "owner_verified", "matrix", f"$w{k}", plan_since=START)
            self.lead._plan_waits[other.intake_id] = (other, START + 60 + k, START)
        order = []
        self.lead.process = lambda job: (order.append("wait" if job.plan_since else "line"), {"outcome": "noted"})[1]
        stop = threading.Event()
        worker = threading.Thread(target=self.lead.work, args=(stop,), daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if len(order) >= 8:
                    break
                worker.join(0.05)
        finally:
            stop.set()
            worker.join(5)
        self.assertEqual(order[:8], ["wait", "line", "wait", "line", "wait", "line", "wait", "line"])


if __name__ == "__main__":
    unittest.main()
