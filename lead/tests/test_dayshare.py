"""A share a day of a model paid for by the answer, and a message that waits
for a second reading read as soon as a model has room (docs/lead.md, "A share a
day" and "One reading is not two"; 2026-12-23).

    python3 -m unittest discover -s lead/tests -v
"""

import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dayshare  # noqa: E402
import lead  # noqa: E402
import passtime  # noqa: E402
import test_one_reading as O  # noqa: E402
import test_triaging as T  # noqa: E402
from agentlib import responses  # noqa: E402

NEON = "gemini-4-neon"
CHAIN = ["lead-main", "copilot-claude-opus-5.5", NEON, "hive"]
SHARE = {NEON: {"dollars": 1, "for": ["triage", "plan"], "prices": [3, 0.15, 15]}}
START, HOUR = O.START, O.HOUR
# One card of 2026-12-23: 24,000 tokens in, two thirds of them cached, 3,600 out.
CARD = {"input": 24000, "cached": 16000, "output": 3600}


class Share(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now = START
        self.path = os.path.join(self.dir.name, "day-share.json")

    def make(self, data=SHARE):
        return dayshare.DayShare(dayshare.checked(data, CHAIN, ("triage", "plan", "size")), self.path, lambda: self.now)

    def test_an_answer_costs_what_its_tokens_cost(self):
        share = self.make()
        self.assertEqual(share.charge(NEON, "triage", CARD), 0.0804)
        self.assertEqual(share.left(NEON), 0.9196)
        self.assertEqual(share.charge(NEON, "reading", CARD), 0.0804, "counted for the log")
        self.assertEqual(share.left(NEON), 0.9196, "and not taken from the share: it is not for that")
        self.assertIsNone(share.charge(NEON, "triage", None), "refused before it began: nothing")
        self.assertEqual(share.charge(NEON, "triage", {}), dayshare.TYPICAL, "broke off: it cost, and nobody says how much")
        self.assertIsNone(share.charge("lead-main", "triage", CARD), "a plan's model costs nothing by the answer")

    def test_it_fills_up_through_the_day_and_holds_one_day_at_most(self):
        share = self.make()
        while share.held_until(NEON, "triage") is None:
            share.charge(NEON, "triage", CARD)
        self.assertLess(share.left(NEON), dayshare.START_ROOM)
        self.assertIsNone(share.held_until(NEON, "reading"), "what a person asks is never held")
        self.assertIsNone(share.held_until("lead-main", "triage"))
        until = share.held_until(NEON, "triage")
        self.assertTrue(START < until < START + 3 * HOUR, until - START)
        self.now = until - 5
        self.assertIsNotNone(share.held_until(NEON, "triage"))
        self.now = until
        self.assertIsNone(share.held_until(NEON, "triage"), "at the time it named, it goes")
        self.now = START + 10 * 86400
        self.assertEqual(share.left(NEON), 1.0, "ten quiet days are not ten days' money")

    def test_a_restart_does_not_fill_it(self):
        self.make().charge(NEON, "triage", {"input": 0, "output": 66000})
        self.assertAlmostEqual(self.make().left(NEON), 0.01)
        self.now -= 86400                               # a clock set back gives nothing, and takes nothing
        share = self.make()
        self.assertAlmostEqual(share.left(NEON), 0.01)
        self.now += 12 * HOUR
        self.assertAlmostEqual(share.left(NEON), 0.51, msg="and it fills on from there, not a day later")
        for broken in ("", "[]", '{"%s": 5}' % NEON, '{"%s": ["x", 1]}' % NEON, '{"%s": [NaN, 1]}' % NEON):
            with open(self.path, "w", encoding="utf-8") as handle:
                handle.write(broken)
            self.assertEqual(self.make().left(NEON), 1.0, broken)

    def test_its_settings_are_strict(self):
        good = SHARE[NEON]
        for wrong in ([], {"gpt-6.2-sol": good}, {NEON: {**good, "dollars": 0.1}}, {NEON: {**good, "dollars": True}}, {NEON: {**good, "for": ["reading"]}}, {NEON: {**good, "for": []}},
                      {NEON: {**good, "prices": [3, 15]}}, {NEON: {**good, "prices": [3, -1, 15]}}, {NEON: {**good, "thinking": {"size": "low"}}},
                      {NEON: {**good, "thinking": {"triage": "none"}}}, {NEON: {**good, "more": 1}}, {NEON: {"dollars": 1}}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.make(wrong)


class Cards(T.Triage):
    """The waiting cards while both plans are used up and Neon has a share a day."""

    def setUp(self):
        super().setUp()
        said = {"lead-main": (429, "The usage limit has been reached"), "copilot-claude-opus-5.5": (402, "quota_exceeded")}
        self.for_lead = [T.proposal(key=f"ghost/{4000000 + n}/author/1") for n in range(4)]
        self.reported_model = lambda model: model
        self.frontier = lambda model, body: said.get(model) or (200, T.answer())
        self.usage = {"input": 0, "output": 120000}          # $1.80
        patch = unittest.mock.patch.object(responses, "usage_of", lambda completed: dict(self.usage))
        patch.start()
        self.addCleanup(patch.stop)
        self.build(SHARE)

    def build(self, share):
        self.now = [START]
        if os.path.exists(os.path.join(self.dir.name, "day-share.json")):
            os.remove(os.path.join(self.dir.name, "day-share.json"))
        settings = lead.parse_settings(json.dumps(self.settings_dict(frontier_models=CHAIN, only_for={NEON: ["reading", "triage", "plan"]}, day_share=share)))
        gateway = lead.Gateway(settings, spent=responses.SpentRoutes("", clock=lambda: self.now[0]), sleep=lambda seconds: None)
        self.lead = lead.Lead(settings, gateway, lead.Broker(settings), lead.Log(settings.log_path, settings.max_log_bytes, self.lines.append),
                              clock=lambda: self.now[0], new_id=iter(f"{n:032x}" for n in range(1, 1000)).__next__)
        self.lead.triage.clock = lambda: self.now[0]
        for plan in CHAIN[:2]:
            gateway.spent.mark(plan, 2 * 86400)

    def paid(self):
        return [c["model"] for c in self.frontier_calls()].count(NEON)

    def said(self, event):
        return [entry for entry in map(json.loads, self.lines) if entry.get("event") == event]

    def test_past_the_days_share_a_card_waits_and_nothing_is_decided_for_it(self):
        locals_ = []
        plain = self.local
        self.local = lambda body: locals_.append(1) or plain(body)
        self.assertEqual(self.lead.triage.pass_once(), 1, "the first took more than the day's dollar, and is decided")
        self.assertEqual((self.paid(), len(locals_)), (1, 1), "the others were not begun, on the lab's model neither")
        self.assertEqual((self.lead.triage._unread, len(self.lead.triage.waiting())), ({}, 3), "no try is counted, and they still wait")
        (line,) = [entry for entry in self.said("triage") if entry["result"] == "plan_wait"]
        self.assertEqual(line["why"], "day_share")
        (bought,) = self.said("paid")
        self.assertEqual((bought["model"], bought["purpose"], bought["dollars"], bought["left_today"]), (NEON, "triage", 1.8, -0.8))
        for _ in range(60):                             # five hours of passes
            self.now[0] += T.triaging.POLL_SECONDS
            self.lead.triage.pass_once()
        self.assertEqual((self.paid(), len({t["key"] for t in self.taken})), (1, 1), "80 cents under, so nobody is next for 21 hours")
        self.now[0] = START + 86400
        self.lead.triage.pass_once()
        self.assertEqual((self.paid(), len({t["key"] for t in self.taken})), (2, 2), "a day later the next one goes")

    def test_a_share_can_not_hold_back_what_a_person_asks(self):
        with self.assertRaisesRegex(lead.SettingsError, "day_share"):
            lead.parse_settings(json.dumps(self.settings_dict(frontier_models=CHAIN, day_share={NEON: {**SHARE[NEON], "for": ["reading"]}})))

    def test_what_a_person_asks_is_read_though_the_share_is_used_up(self):
        self.lead.triage.pass_once()
        self.assertFalse(self.lead.gateway.other_family_has_room("triage"))
        self.assertTrue(self.lead.gateway.other_family_has_room("reading"))
        self.assertIsNotNone(self.lead.gateway.respond("Read it.", "Words.", purpose="reading"))
        self.assertEqual(self.lead.gateway.answered()[0], NEON)

    def test_a_card_begun_is_ended_past_the_share(self):
        """The two readings differ and the first took the share: the third is still asked, or the card would be the coordinator's for the money's sake."""
        self.local = lambda body: (200, T.answer("decline"))
        self.assertEqual(self.lead.triage.pass_once(), 1)
        self.assertEqual((self.paid(), self.taken[0]["decision"]), (2, "accept"))

    def test_nothing_is_bought_for_a_card_the_labs_model_did_not_read(self):
        self.local = lambda body: (503, "")
        self.assertEqual(self.lead.triage.pass_once(), 0)
        self.assertEqual((self.paid(), self.taken), (0, []))
        self.assertEqual(self.lead.triage._unread[self.for_lead[0]["key"]], 1, "a try, as with any model that does not answer")

    def test_a_plan_that_is_back_reads_without_a_share(self):
        self.lead.triage.pass_once()
        self.frontier = lambda model, body: (200, T.answer())
        self.reported_model = lambda model: {"lead-main": "chatgpt/gpt-6.3-astra"}.get(model, model)
        self.lead.gateway.spent.until.clear()
        self.now[0] += 1801
        self.assertEqual(self.lead.triage.pass_once(), 3)
        self.assertEqual(self.paid(), 1)

    def looks(self):
        return [c["model"] for c in self.frontier_calls() if "Are you there?" in json.dumps(c)]

    def test_a_plan_back_before_its_time_is_found_within_half_an_hour(self):
        """2026-12-25: the ChatGPT plan was back 23 hours before the time it had named, and the Lead asked it nothing."""
        self.lead.triage.pass_once()
        self.assertEqual(self.looks(), CHAIN[:2], "each used-up plan once, the paid model never")
        self.assertEqual(self.paid(), 1)
        self.frontier = lambda model, body: (402, "quota_exceeded") if model == CHAIN[1] else (200, T.answer())
        self.reported_model = lambda model: {"lead-main": "chatgpt/gpt-6.3-astra"}.get(model, model)
        self.now[0] += 600
        self.assertEqual(self.lead.triage.pass_once(), 0, "not asked again within the half hour")
        self.assertEqual(len(self.looks()), 2)
        self.now[0] += 1201
        self.assertEqual(self.lead.triage.pass_once(), 3, "its plan had said two days: every card that waited is read now")
        self.assertEqual(self.paid(), 1)
        self.assertIsNone(self.lead.gateway.spent.spent(CHAIN[0]))
        self.assertEqual([e["model"] for e in self.said("plan_back")], [CHAIN[0]])
        self.now[0] += 1801
        self.lead.triage.pass_once()
        self.assertEqual(self.looks().count(CHAIN[0]), 2, "a plan that is back is not looked at")

    def test_a_refusal_leaves_the_time_the_plan_named(self):
        spent = self.lead.gateway.spent
        named = {plan: spent.spent(plan) for plan in CHAIN[:2]}
        for _ in range(3):
            self.lead.triage.pass_once()
            self.now[0] += 1801
        self.assertEqual(len(self.looks()), 6)
        for plan in CHAIN[:2]:
            self.assertAlmostEqual(spent.spent(plan), named[plan], delta=5, msg="people were told this time")
        # Neither does an answer that breaks off, or a gateway that is down.
        self.frontier = lambda model, body: (503, "")
        self.lead.triage.pass_once()
        self.assertAlmostEqual(spent.spent(CHAIN[0]), named[CHAIN[0]], delta=5)
        self.assertEqual(self.said("plan_back"), [])

    def test_a_look_that_is_refused_is_no_cards_try_and_never_moves_the_time_later(self):
        spent = self.lead.gateway.spent
        named = {plan: spent.spent(plan) for plan in CHAIN[:2]}
        self.lead.gateway.share.charge(NEON, "triage", {"input": 0, "output": 1000000})      # the day's share is used up: only the looks go out
        for _ in range(20):
            self.assertEqual(self.lead.triage.pass_once(), 0)
            self.now[0] += 1801
            for plan in CHAIN[:2]:
                self.assertLessEqual(spent.spent(plan), named[plan], "never past the plan's own word")
        self.assertEqual([c["model"] for c in self.frontier_calls()], CHAIN[:2] * 20, "one request a look, though the plan refuses it")
        self.assertEqual((self.lead.triage._unread, self.taken), ({}, []))
        self.assertEqual([e for e in self.log_entries() if e["event"] == "triage_no_answer"], [])

    def test_a_lead_that_starts_again_looks_on_its_first_pass(self):
        """The used-up time is kept beside the log, so the new Lead reads the old one's: it looks at once, not at that time."""
        path = os.path.join(self.dir.name, "spent-routes.json")
        clock = lambda: self.now[0]  # noqa: E731
        responses.SpentRoutes(path, clock=clock).mark(CHAIN[0], 2 * 86400)
        settings = self.lead.settings
        self.frontier = lambda model, body: (200, T.answer())
        self.reported_model = lambda model: {"lead-main": "chatgpt/gpt-6.3-astra"}.get(model, model)
        gateway = lead.Gateway(settings, spent=responses.SpentRoutes(path, clock=clock), sleep=lambda seconds: None)
        self.assertIsNotNone(gateway.spent.spent(CHAIN[0]))
        again = lead.Lead(settings, gateway, lead.Broker(settings), lead.Log(settings.log_path, settings.max_log_bytes, self.lines.append),
                          clock=clock, new_id=iter(f"{n:032x}" for n in range(1, 1000)).__next__)
        again.triage.clock = clock
        self.assertEqual(again.triage.pass_once(), 4, "its first pass, 30 seconds after the start, reads the cards that wait")
        self.assertEqual((self.looks(), self.paid()), ([CHAIN[0]], 0))
        self.assertIsNone(responses.SpentRoutes(path, clock=clock).spent(CHAIN[0]), "and the next start knows too")

    def test_less_thinking_only_where_the_settings_say_so(self):
        asked = []
        plain = self.frontier
        self.frontier = lambda model, body: asked.append((model, body.get("reasoning"))) or plain(model, body)
        self.lead.triage.pass_once()
        self.build({NEON: {**SHARE[NEON], "dollars": 5, "thinking": {"triage": "low"}}})
        self.for_lead = [T.proposal(key="ghost/4000009/author/1")]
        self.lead.triage.pass_once()
        self.lead.gateway.respond("Read it.", "Words.", purpose="reading")
        self.assertEqual([how for model, how in asked if model == NEON], [None, {"effort": "low"}, None])


class SoonerThanTheReset(O.OneReading):
    """A message whose missing reading another model can give before the plans are back."""

    def setUp(self):
        super().setUp()
        self.spent_plans = {"lead-main": "usage limit, try again in 71 hours", "copilot-claude-opus-5.5": "usage limit, try again in 150 hours"}
        self.answering[NEON] = "gemini/gemini-4-neon"
        self.process()

    def restart_with(self, only_for):
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(frontier_models=CHAIN, only_for=only_for)))
        spent = self.lead.gateway.spent
        self.lead = self.make(self.settings)
        self.lead.gateway.spent = spent

    def test_the_answer_names_the_day(self):
        line = self.outcomes()[-1]["line"]
        self.assertIn("until a plan is back (Sunday, Jan 17, about 11:00 PM Pacific) or another model has room", line)

    def test_a_model_with_room_reads_it_at_once_and_once(self):
        """2026-12-23: two messages waited for December 26 although Gemini could read since 07:12 that morning."""
        self.now[0] = START + 3 * HOUR
        self.assertIsNone(self.lead.due_plan_wait(), "nobody has room yet")
        self.restart_with({NEON: ["reading"]})
        job = self.lead.due_plan_wait()
        self.assertIsNotNone(job, "71 hours before the plan's reset")
        answer = self.lead.process(job)
        self.lead.plan_pass_done(job)
        self.assertEqual((answer["outcome"], self.lead.plan_waits()), ("starting", 0))

    def test_a_model_with_room_that_gives_no_reading_is_not_asked_every_minute(self):
        self.restart_with({NEON: ["reading"]})
        chain = self.frontier
        self.frontier = lambda model, body: (503, "") if model == NEON else chain(model, body)
        read = []
        for minute in range(8 * 60):
            job = self.lead.due_plan_wait()
            if job is not None:
                read.append(minute)
                self.lead.process(job)
                self.lead.plan_pass_done(job)
            self.now[0] += 60
        self.assertEqual(read, [0, 30, 90, 210, 450], "at once, then half an hour later, then twice as long each time")
        self.assertEqual((self.lead.plan_waits(), self.make().plan_waits()), (1, 1), "and it still waits, over a restart too")

    def test_a_wait_begun_while_a_model_had_room_is_not_brought_forward(self):
        self.restart_with({NEON: ["reading"]})
        job = self.lead.due_plan_wait()
        job.passes = 0
        self.lead.wait_for_plan(job, "what you asked")
        self.assertIsNone(self.lead.due_plan_wait(), "it had its chance just now")

    def test_a_model_that_may_not_give_that_reading_brings_nothing_forward(self):
        self.restart_with({NEON: ["triage"]})
        self.assertIsNone(self.lead.due_plan_wait())

    def test_a_wait_for_the_goals_waits_for_a_model_that_may_read_the_goals(self):
        """Gemini reads the message and may not read the goals: it would read the same message again and again, and be paid each time."""
        self.restart_with({NEON: ["reading"]})
        job = self.lead.due_plan_wait()
        self.lead.wait_for_plan(job, "a change to the goals", purpose="goals")
        self.assertIsNone(self.lead.due_plan_wait())
        job.passes = 0                                   # its first wait: brought forward, and only by a model for the goals
        self.lead.wait_for_plan(job, "a change to the goals", purpose="goals")
        self.assertTrue(job.wait_early)
        self.assertIsNone(self.lead.due_plan_wait())
        self.restart_with({NEON: ["reading"]})
        self.assertEqual((self.lead.plan_waits(), self.lead.due_plan_wait()), (1, None), "nor after a restart")


# The base classes' own tests run in their own files: a name that is None here is no test.
for _case, _base in ((Cards, T.Triage), (SoonerThanTheReset, O.OneReading)):
    for _name in dir(_base):
        if _name.startswith("test") and _name not in vars(_case):
            setattr(_case, _name, None)
del _case, _base, _name


class Pacific(unittest.TestCase):
    def test_the_day_is_named_when_it_is_another_one_there(self):
        noon = 1798056000.0                              # 2026-12-23 20:00 UTC, noon in California
        self.assertEqual(passtime.pacific(noon + 2 * HOUR, noon), "about 2:00 PM Pacific")
        self.assertEqual(passtime.pacific(noon + 11 * HOUR, noon), "about 11:00 PM Pacific", "tomorrow in UTC, today there")
        self.assertEqual(passtime.pacific(noon + 13 * HOUR, noon), "Thursday, Dec 24, about 1:00 AM Pacific", "a wait past midnight there")
        late = noon + 4.5 * HOUR                         # 00:30 UTC on the 24th, 4:30 PM on the 23rd
        self.assertEqual(passtime.pacific(late + 8 * HOUR, late), "Thursday, Dec 24, about 12:30 AM Pacific", "the same day in UTC, another there")
        self.assertEqual(passtime.pacific(noon, noon, about=""), "12:00 PM Pacific")


if __name__ == "__main__":
    unittest.main()
