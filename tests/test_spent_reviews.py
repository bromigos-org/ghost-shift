"""A review no model could give because the plans of all that may read the
change are spent waits for the first reset (agentlib/spentplans.py;
docs/how-it-works.md, "A review waits for its reviewers' reset").

On 2026-12-23 twelve finished changes had no reviewer left for three days:
the ChatGPT plan was out until the 26th, the Copilot plan's month was used up.
Each was started again every hour or so, for the same answer.
"""

from __future__ import annotations

import dataclasses
import io
import json
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, EPOCH, NOW, SHA, SHA2, TIP, FakeGitHub

import doctor as doctor_steps
import review
import work
from agentlib import (builderprs, config, doctor, failcause, feed, infrahold, markers, planner, responses, spentplans, testreview, verdict,
                      visionjudge)
from test_writer_shares import plan_usage

KEY = "key-123456789"
WEEK = NOW + timedelta(days=3)
LISTS = "1a2b3c4d5e6f"
RETRY = timedelta(minutes=30)
SPENT = "The usage limit has been reached"
COOLDOWN = "All deployments for selected model are in cooldown"


def iso(when):
    return markers.iso(when)


def phrase(plans="chatgpt, copilot", lists=LISTS):
    return f"no gate model could serve (plans spent (lists {lists}): {plans}; gpt-6.2-sol: the gateway answered HTTP 429)"


def line(minutes, run=11, plans="chatgpt, copilot", lists=LISTS, error=spentplans.CODE):
    entry = markers.ReviewEntry("app", 7, SHA, "unavailable", "unknown", error, [phrase(plans, lists)], NOW - timedelta(minutes=minutes), run=run)
    return entry


def held(*lines, lists=LISTS, chatgpt=WEEK, answered=lambda plan, since: False):
    return spentplans.hold(list(lines), lists, chatgpt, answered, NOW, RETRY)


class TheHold(unittest.TestCase):
    def test_until_the_first_reset_of_one_of_them(self):
        found = held(line(40))
        self.assertEqual((found.until, found.plans, found.known), (WEEK, ("chatgpt", "copilot"), True))
        self.assertEqual(spentplans.said(found), "its reviewers' plans are out: every model that may review these commits is on a spent plan (the ChatGPT "
                         f"plan and the Copilot plan); the review waits for the first reset, at {iso(WEEK)}, or until one of them answers again")

    def test_a_second_companys_place_is_said_and_people_read_when_it_ends(self):
        # 2026-12-26: a builder's change on a high-risk path, its first review passed; the third company's models were all spent.
        entry = line(40, plans="copilot, gemini")
        entry.engine = "second"
        found = held(entry, chatgpt=None)
        why = spentplans.said(found)
        self.assertTrue(found.second)
        self.assertTrue(spentplans.waits(why))
        self.assertIn("it waits for a second company's review, and every model that may give it is on a spent plan (the Copilot plan and the "
                      "paid Gemini API's budget)", why)
        self.assertLessEqual(len(why), feed.WHY_CHARS)
        fixed = why.replace(iso(found.until), "2027-01-01T00:00:00Z")
        said = feed.plain_words("waiting", "review", fixed, phrase=feed.waiting_words("review", fixed, "agent-ready")[1],
                                clock=lambda at: feed.date_words(at, NOW, timezone(timedelta(hours=-8))))
        self.assertEqual((said["plain"], said["waiting_on"]), ("Waiting for a second company's review, until Dec 31, 4:00 PM: the Copilot plan "
                                                               "and the paid Gemini API's budget are used up.", "reviewer"))

    def test_the_other_two_lines_name_their_plans_too(self):
        one = "its reviewers' plans are out: the review of the completed work waits for the ChatGPT plan's reset at 2027-01-02T22:26:00Z"
        self.assertEqual(spentplans.plain(one, iso), "Waiting for a reviewer, until 2027-01-02T22:26:00Z: the ChatGPT plan is used up.")
        self.assertEqual(spentplans.plain(spentplans.said(held(line(40))), iso),
                         f"Waiting for a reviewer, until {iso(WEEK)}: the ChatGPT plan and the Copilot plan are used up.")
        for plans in (("copilot-daily", "copilot", "gemini"), ("chatgpt", "copilot-daily", "copilot", "gemini")):
            why = feed.clean(spentplans.said(spentplans.Hold(WEEK, plans, True, True)), feed.WHY_CHARS)
            said = feed.plain_words("waiting", "review", why, phrase="Waiting for the reviewers' reset")["plain"]
            self.assertEqual(said, f"Waiting for a second company's review, until {iso(WEEK)}: {spentplans.NAMES[plans[0]]} and others are used up.")
        self.assertIn("couldn't be reached", feed.plain_words("waiting", "review", "the reviewer was unavailable; trying again", phrase="Waiting for the reviewer")["plain"])

    def test_a_reset_the_answer_named_goes_before_the_rounds(self):
        soon = NOW + timedelta(hours=5)
        self.assertEqual(held(line(40, plans=f"chatgpt until {iso(soon)}, copilot")).until, soon)

    def test_copilots_month_and_its_day_reset_by_the_calendar(self):
        at = NOW - timedelta(minutes=40)
        month = held(line(40, plans="copilot"), chatgpt=None).until
        self.assertEqual((month.day, month.hour, month > at, month - at < timedelta(days=32)), (1, 0, True, True))
        day = held(line(40, plans="copilot-daily"), chatgpt=None).until
        self.assertEqual((day.hour, day.minute, timedelta(0) < day - at <= timedelta(days=1)), (0, 0, True))

    def test_the_paid_gemini_months_budget_resets_by_the_calendar_too(self):
        at = NOW - timedelta(minutes=40)
        month = held(line(40, plans="gemini"), chatgpt=None).until
        self.assertEqual((month.day, month.hour, month > at, month - at < timedelta(days=32)), (1, 0, True, True))

    def test_one_seats_plans_out_until_the_chatgpt_reset_are_not_asked_again_every_hour(self):
        # 2026-12-24: the second seat's line, as it was on 81 runs that night; ChatGPT's week, Copilot's and Gemini's months.
        found = held(line(40, plans=f"copilot, chatgpt until {iso(WEEK)}, gemini"), chatgpt=None)
        self.assertEqual((found.until, found.known), (WEEK, True))

    def test_no_reset_known_an_hour_then_two_then_four_never_more_than_six(self):
        for tries, hours in ((1, 1), (2, 2), (3, 4), (4, 6), (9, 6)):
            lines = [line(35 + 10 * n, run=100 + n, plans="chatgpt") for n in reversed(range(tries))]
            found = held(*lines, chatgpt=None)
            self.assertEqual((found.until, found.known), (lines[-1].at + timedelta(hours=hours), False), tries)
        self.assertIn("no reset being known", spentplans.said(found))
        same_run = [line(36, plans="chatgpt"), line(35, plans="chatgpt")]
        self.assertEqual(held(*same_run, chatgpt=None).until, same_run[-1].at + timedelta(hours=1), "one run's lines are one try")

    def test_a_plan_with_no_known_reset_is_not_left_until_anothers(self):
        found = held(line(40, plans="chatgpt, copilot"), chatgpt=None)
        self.assertEqual((found.until, found.known), (NOW + timedelta(minutes=20), False), "not until Copilot's month ends")

    def test_a_route_only_the_gateway_rests_gets_todays_pause_first(self):
        self.assertEqual(held(line(10, plans="chatgpt at rest"), chatgpt=None).until, NOW + timedelta(minutes=20))
        self.assertIsNone(held(line(31, plans="chatgpt at rest"), chatgpt=None).until)
        self.assertEqual(held(line(31, plans="chatgpt at rest")).until, WEEK, "the round knows the plan is spent")

    def test_it_is_tried_earlier_only_when_a_plan_answers_or_the_lists_change(self):
        for plan in ("chatgpt", "copilot"):
            self.assertIsNone(held(line(40), answered=lambda p, since, plan=plan: p == plan).until)
        self.assertEqual(held(line(40), answered=lambda p, since: p == "gemini").until, WEEK, "not one of its plans")
        self.assertIsNone(held(line(40), lists="0" * 12).until)
        self.assertEqual(held(line(10), lists="0" * 12).until, NOW + timedelta(minutes=20), "never sooner than the ordinary pause")

    def test_the_reset_ends_it(self):
        self.assertIsNone(held(line(600, plans=f"chatgpt until {iso(NOW - timedelta(minutes=1))}, copilot")).until)

    def test_any_other_last_line_is_todays_retry(self):
        self.assertIsNone(held())
        self.assertIsNone(held(line(40), line(35, run=12, error="engine")))
        self.assertIsNone(held(line(40, plans="nonsense")), "a line with no such phrase holds nothing")


class ThePhrase(unittest.TestCase):
    CFG = SimpleNamespace(review_lists=LISTS)
    COPILOT = "the gateway answered HTTP 402: the Copilot plan's allowance is spent (or its budget refused the call) (it cannot serve this model)"

    def said(self, *asked):
        return spentplans.words(self.CFG, asked)

    def test_every_model_on_a_spent_plan(self):
        at = datetime(2026, 12, 26, 21, 59, 35, tzinfo=timezone.utc)
        note = "the gateway answered HTTP 429: " + spentplans.limit_note(at.timestamp())
        text = self.said(("gpt-6.2-sol", note), ("gpt-6.1-sol", spentplans.limit_note()), ("copilot-gpt-6.2-sol", self.COPILOT))
        self.assertEqual(text, f"plans spent (lists {LISTS}): chatgpt until 2026-12-26T21:59:35Z, copilot")
        self.assertEqual(spentplans.read(f"x ({text}; y)"), {"lists": LISTS, "plans": {"chatgpt": (at, False), "copilot": (None, False)}})
        self.assertEqual(self.said(("gpt-6.2-sol", spentplans.limit_note(resting=True))), f"plans spent (lists {LISTS}): chatgpt at rest")
        self.assertEqual(self.said(("gpt-6.2-sol", spentplans.limit_note(resting=True)), ("gpt-6.1-sol", spentplans.limit_note())),
                         f"plans spent (lists {LISTS}): chatgpt")

    def test_one_that_failed_for_another_reason_is_no_such_review(self):
        for model, note in (("gpt-6.2-sol", "the gateway answered HTTP 429"), ("gpt-6.2-sol", "the gateway could not be reached"),
                            ("copilot-gpt-6.2-sol", "the gateway answered HTTP 401: the gateway's Copilot sign-in was refused (it cannot serve this model)"),
                            ("qwen3.8-flash-next", spentplans.LIMIT_REACHED)):
            self.assertEqual(self.said(("copilot-gemini-4-neon", self.COPILOT), (model, note)), "", note)
        self.assertEqual(self.said(), "")

    def test_the_lists_of_the_configuration_have_a_fingerprint_a_copy_for_one_review_keeps(self):
        cfg = fx.cfg()
        self.assertRegex(cfg.review_lists, r"^[0-9a-f]{12}$")
        self.assertEqual(dataclasses.replace(cfg, review_second_models=()).review_lists, cfg.review_lists)
        self.assertNotEqual(config.lists_digest("a", "", "b"), config.lists_digest("a", "b", ""))


class TheReview(unittest.TestCase):
    def setUp(self):
        for name in ("SPENT", "SPENT_NOTES"):
            patch = mock.patch.object(review, name, responses.SpentRoutes() if name == "SPENT" else {})
            patch.start()
            self.addCleanup(patch.stop)
        self.pauses = []

    def ask(self, answers, models=("gpt-6.2-sol", "gpt-6.1-sol", "copilot-gpt-6.2-sol"), reviewing=review.ask_gate):
        asked = []

        def urlopen(request, timeout=None):
            model = json.loads(request.data)["model"]
            asked.append(model)
            code, body = answers[model]
            raise urllib.error.HTTPError("http://gateway.example/v1/responses", code, "x", {}, io.BytesIO(body.encode()))
        cfg = dataclasses.replace(fx.cfg(), review_lists=LISTS)
        with mock.patch.object(review.urllib.request, "urlopen", urlopen), mock.patch.object(review, "_sleep", self.pauses.append):
            return reviewing(cfg, "p", KEY, models), asked

    def test_all_plans_spent_is_said_once_and_no_pause_is_waited_out(self):
        (status, note, _), asked = self.ask({"gpt-6.2-sol": (429, SPENT + ', "resets_at": 4102444800'), "gpt-6.1-sol": (429, SPENT), "copilot-gpt-6.2-sol": (402, "")})
        self.assertEqual((status, len(asked), self.pauses), ("error", 3, []))
        found = spentplans.read(note)
        self.assertEqual((found["lists"], set(found["plans"])), (LISTS, {"chatgpt", "copilot"}))
        self.assertIsNotNone(found["plans"]["chatgpt"][0], "the reset the answer named")
        result = verdict.evaluate("", status, note)
        self.assertEqual((result["verdict"], result["error"]), ("unavailable", "plans_spent"))

    def test_the_ledger_line_carries_it_past_the_notes_cut(self):
        (status, note, _), _ = self.ask({"gpt-6.2-sol": (429, SPENT), "gpt-6.1-sol": (429, SPENT), "copilot-gpt-6.2-sol": (402, "")})
        result = verdict.evaluate("", status, review.prompts.one_line(note))
        body = verdict.render_ledger_comment(result, "app", 7, SHA, "second", base=TIP, run=11, round_=1)
        (entry,) = markers.ledger_entries([{"user": {"login": ACTIONS_BOT}, "body": body, "created_at": iso(NOW)}], ACTIONS_BOT)
        self.assertTrue(spentplans.ours(entry))
        self.assertEqual(spentplans.hold([entry], LISTS, WEEK, lambda p, s: False, NOW, RETRY).until, WEEK)

    def test_a_gateway_that_is_down_beside_a_spent_plan_keeps_the_old_code(self):
        (status, note, _), _ = self.ask({"gpt-6.2-sol": (429, SPENT), "gpt-6.1-sol": (503, ""), "copilot-gpt-6.2-sol": (402, "")})
        self.assertEqual(verdict.evaluate("", status, note)["error"], "engine")
        self.assertTrue(self.pauses, "the gateway is waited for, as before")

    def test_a_rested_route_is_asked_again_and_said_apart(self):
        (_, note, _), _ = self.ask({"gpt-6.2-sol": (429, COOLDOWN)}, ("gpt-6.2-sol",))
        self.assertEqual(spentplans.read(note)["plans"], {"chatgpt": (None, True)})
        self.assertTrue(self.pauses)

    def test_the_test_reviewer_says_it_too(self):
        (status, note, _), _ = self.ask({"gpt-6.2-sol": (429, SPENT), "copilot-gpt-6.2-sol": (402, "")}, ("gpt-6.2-sol", "copilot-gpt-6.2-sol"))
        result, _ = testreview.judge(lambda text: (status, note, ""), "p", ["tests/test_a.py"])
        self.assertEqual(result["error"], "plans_spent")


RENDER = {"n": 1, "state": "after", "caption": "c", "width": 4, "height": 3}


class TheDesignJudge(unittest.TestCase):
    """control#5312 and brodec#1367, 2026-12-23: Copilot's 402 ended the review, and the paid Gemini judge listed after it was not asked."""

    def judge(self, answers):
        cfg = dataclasses.replace(fx.cfg(), review_lists=LISTS, review_vision_model="gpt-6.2-sol", review_vision_api="responses", agent_model="claude-opus-5-6",
                                  review_model_families={"copilot-gemini-4-neon": "gemini", "gemini-4-neon": "gemini"},
                                  review_vision_fallback_models=("copilot-gemini-4-neon", "gemini-4-neon"))
        asked = []

        def opener(request, timeout=None):
            asked.append(json.loads(request.data)["model"])
            code, body = answers[asked[-1]]
            raise urllib.error.HTTPError("http://gateway.example/v1/responses", code, "x", {}, io.BytesIO(body.encode()))
        with mock.patch.object(visionjudge, "request_body", lambda api, model, *a: {"model": model}):
            judged = visionjudge.judge(cfg, [RENDER], "t", "a", KEY, opener=opener, sleep=lambda s: None)
        return visionjudge.combine({"verdict": "approve", "reasons": []}, judged, True, [RENDER]), asked

    def test_the_next_judge_is_asked_after_a_spent_copilot_plan(self):
        result, asked = self.judge({"gpt-6.2-sol": (429, SPENT), "copilot-gemini-4-neon": (402, ""), "gemini-4-neon": (400, "messages: field required")})
        self.assertEqual(asked, ["gpt-6.2-sol", "copilot-gemini-4-neon", "gemini-4-neon"], "each once")
        self.assertEqual((result["verdict"], result["error"]), ("unavailable", "engine"))

    def test_with_every_judge_on_a_spent_plan_the_review_waits(self):
        result, _ = self.judge({"gpt-6.2-sol": (429, SPENT), "copilot-gemini-4-neon": (402, ""), "gemini-4-neon": (429, "budget")})
        self.assertEqual(result["error"], "plans_spent")
        self.assertEqual(set(spentplans.read(result["note"])["plans"]), {"chatgpt", "copilot", "gemini"})


def ledger(sha, minutes, run, plans="chatgpt, copilot", lists=None, issue=7):
    lists = fx.cfg().review_lists if lists is None else lists
    return fx.ledger("app", issue, sha, "unavailable", "unknown", error=spentplans.CODE, reasons=[phrase(plans, lists)], at=fx.ago(minutes=minutes), run=run)


class TheRound(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def accounts(self, *lines):
        self.gh.state_issue("Accounts", 1, list(lines))

    def plan(self, **over):
        return planner.build_plan(fx.cfg(review_tries=3, review_retry_minutes=15, **over), self.gh, NOW, 2)

    def kept_work(self, *spent, minutes=60):
        self.gh.add_issue("app", 7, labels=("agent-ready",))
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=60))]
        starts, reviews = [], []
        for n, ago in enumerate(spent):
            run = fx.register(850 + n, "work.yml", "work app#7 new a1", created=fx.ago(minutes=ago + 30))
            starts += [fx.started("app", 7, at=fx.ago(minutes=ago + 20)),
                       fx.comment(markers.run_marker("refund", "app", 7, EPOCH, run=run, infra=spentplans.CODE, waited=True), user=ACTIONS_BOT, at=fx.ago(minutes=ago - 2))]
            reviews += [ledger(SHA, ago, run),
                        fx.comment(markers.kept_marker("app", 7, 1, run, run * 10, "e" * 64, SHA, TIP, "c" * 64, [run], False, pending_review=True), user=ACTIONS_BOT,
                                   at=fx.ago(minutes=ago - 1))]
        self.gh.run_ledger(*starts)
        self.gh.state_issue("Reviews", 2, reviews)

    def test_kept_work_waits_for_the_reset_however_often_it_was_tried(self):
        self.kept_work(400, 330, 260, 190, 60)
        self.accounts(plan_usage(1.0, resets=WEEK, when=NOW - timedelta(minutes=90)))
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] in ("work", "review", "stuck")], [])
        (wait,) = [w for w in p["waiting"] if w["number"] == 7]
        self.assertEqual(wait["kind"], "review")
        self.assertIn(f"the review waits for the first reset, at {iso(WEEK)}", wait["why"])
        self.assertEqual(p["review_waits"], [{"repo": "app", "issue": 7, "until": iso(WEEK), "why": wait["why"]}])
        self.assertFalse(any("stuck" in w for w in p["warnings"]), p["warnings"])
        self.assertEqual(feed.review_waiting(p), {"count": 1, "until": iso(WEEK)})

    def test_kept_work_is_carried_on_when_the_plan_answers_again(self):
        self.kept_work(60)
        self.accounts(plan_usage(0.02, resets=WEEK, when=NOW - timedelta(minutes=20)))
        p = self.plan()
        (start,) = [a for a in p["actions"] if a["type"] == "work"]
        self.assertEqual(start["reason"], "resume")
        self.assertNotIn("review_waits", p)

    def pull(self, *lines):
        self.gh.add_issue("app", 7, labels=("agent-working",))
        pull = self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        self.gh.run_ledger(fx.started("app", 7, at=fx.ago(hours=9)))
        self.gh.state_issue("Reviews", 2, list(lines))
        return pull["head"]["sha"]

    def test_a_pull_request_waits_and_three_such_reviews_are_no_stop(self):
        runs = [fx.register(860 + n, "work.yml", "work app#7 new a1", created=fx.ago(hours=9)) for n in range(4)]
        self.pull(*[ledger(SHA, 300 - 60 * n, run) for n, run in enumerate(runs)])
        self.accounts(plan_usage(1.0, resets=WEEK, when=NOW - timedelta(hours=8)))
        p = self.plan()
        self.assertEqual([a["type"] for a in p["actions"] if a["type"] in ("review", "stuck", "unstick")], [])
        self.assertIn(f"first reset, at {iso(WEEK)}", next(w["why"] for w in p["waiting"] if w["number"] == 12))
        # Another list of reviewers: asked again, and the four are not three failed tries.
        self.setUp()
        self.pull(*[ledger(SHA, 300 - 60 * n, run, lists="0" * 12) for n, run in enumerate(runs)])
        self.accounts(plan_usage(1.0, resets=WEEK, when=NOW - timedelta(hours=8)))
        (asked,) = [a for a in self.plan()["actions"] if a["type"] == "review"]
        self.assertEqual((asked["pr"], asked["sha"]), (12, SHA))

    def test_another_commit_is_reviewed(self):
        run = fx.register(860, "work.yml", "work app#7 new a1", created=fx.ago(hours=9))
        self.pull(ledger(SHA2, 60, run))
        self.accounts(plan_usage(1.0, resets=WEEK, when=NOW - timedelta(hours=8)))
        self.assertEqual([a["sha"] for a in self.plan()["actions"] if a["type"] == "review"], [SHA])


class APlanThatAnswers(unittest.TestCase):
    def test_a_later_review_by_its_model_a_reading_or_a_run_that_got_through(self):
        p = planner._Planner.__new__(planner._Planner)
        since = NOW - timedelta(hours=1)
        entry = lambda model="", gate="", minutes=30, said="approve": SimpleNamespace(at=NOW - timedelta(minutes=minutes), verdict=said, model=model, gate_model=gate)  # noqa: E731
        for lines, plan, answered in (([], "copilot", False), ([entry("copilot-gemini-4-neon")], "copilot", True), ([entry("copilot-gemini-4-neon", minutes=70)], "copilot", False),
                                      ([entry("copilot-gemini-4-neon-daily")], "copilot", False), ([entry("copilot-gpt-6.2-sol", said="unavailable")], "copilot", False),
                                      ([entry(gate="gpt-6.3-astra", said="unavailable")], "chatgpt", True)):
            p.review_lines, p.gpt_usage, p.gpt_served_at = lines, {}, None
            self.assertEqual(p.plan_answered(plan, since), answered, (plan, len(lines)))
        p.review_lines, p.gpt_served_at = [], NOW - timedelta(minutes=5)
        self.assertEqual((p.plan_answered("chatgpt", since), p.plan_answered("copilot", since)), (True, False))
        p.gpt_served_at = None
        for used, minutes, answered in ((0.4, 5, True), (1.0, 5, False), (0.4, 90, False)):
            p.gpt_usage = {"seven_day": {"utilization": used, "written": NOW - timedelta(minutes=minutes), "resets_at": WEEK}}
            self.assertEqual(p.plan_answered("chatgpt", since), answered, (used, minutes))


class ABuildersPull(unittest.TestCase):
    def test_it_waits_too(self):
        waits, acts = [], []
        p = SimpleNamespace(outage="", active_review=set(), forge_holds=lambda *a: "", cfg=fx.cfg(review_tries=1), now=NOW, review_start_lines=[], run_ok=lambda *a, **k: True,
                            wait=lambda *a: waits.append(a), act=lambda *a, **k: acts.append(a), pick_account=lambda: 1, lanes=SimpleNamespace(review_runner=lambda name: "x"))
        for until in (WEEK, None):
            p.plans_hold = lambda repo, number, lines, until=until: spentplans.Hold(until, ("chatgpt",), True)
            builderprs.review(p, SimpleNamespace(family="claude"), "app", 12, SHA, [line(60)])
        self.assertEqual(([w[2] for w in waits], [a[0] for a in acts]), (["review"], ["review"]), "held; then asked again, its one try unused")


class TheRunsEnd(unittest.TestCase):
    def test_such_a_line_is_no_try(self):
        entry = line(60)
        self.assertEqual(work.unanswered_before([entry], "app", 7, SHA, run=99), 0)
        entry.error = "engine"
        self.assertEqual(work.unanswered_before([entry], "app", 7, SHA, run=99), 1)

    def test_its_start_is_taken_back_on_the_count_of_waits_and_holds_nothing_else(self):
        refund = markers.run_marker("refund", "app", 7, EPOCH, run=5, infra=spentplans.CODE, waited=True)
        starts = [fx.started("app", 7, at=fx.ago(minutes=60 - n)) for n in range(6)]
        refunds = [fx.comment(refund.replace("run=5", f"run={5 + n}"), user=ACTIONS_BOT, at=fx.ago(minutes=50 - n)) for n in range(6)]
        entries = markers.run_entries(starts + refunds, ACTIONS_BOT)
        self.assertEqual(len(markers.WorkItem(entries).starts), 0, "six of them, past MAX_REFUNDS")
        self.assertEqual(failcause.checked(spentplans.CODE), spentplans.CODE)
        self.assertEqual(infrahold.path_of(spentplans.CODE, "app", ""), "")


class TheDigest(unittest.TestCase):
    FLOW = {"days": [{"day": "2026-12-23", "worked_on": 3, "fully_done": 1}], "seven_days": {}, "shipping_known": True, "review_waiting": {"count": 13, "until": "2026-12-26T21:59:35Z"}}
    SAID = "13 finished changes wait for a reviewer, whose plans are spent, until 2026-12-26T21:59:35Z"

    def test_one_number_and_until_when(self):
        self.assertIn(f"- {self.SAID}", doctor.flow_lines(self.FLOW))
        self.assertTrue(doctor.flow_summary(self.FLOW).endswith(f" {self.SAID}."))
        self.assertNotIn("reviewer", doctor.flow_summary({**self.FLOW, "review_waiting": {}}))
        self.assertIn("1 finished change waits", doctor.review_waiting({"review_waiting": {"count": 1, "until": "x"}}))
        plan = {"review_waits": [{"repo": "app", "issue": n, "until": iso(WEEK + timedelta(hours=n))} for n in range(1, 31)]}
        self.assertEqual(feed.review_waiting(plan), {"count": 30, "until": iso(WEEK + timedelta(hours=1))})
        self.assertEqual((feed.review_waiting({}), len(feed.review_waits(plan))), ({}, feed.MAX_REVIEW_WAITS))

    def test_the_doctor_reads_it_and_calls_no_such_wait_overdue(self):
        why = spentplans.said(spentplans.Hold(WEEK, ("chatgpt",), True))
        cards = [{"repo": "app", "issue": n, "kind": "review", "why": said, "lane": "waiting", "title": "t"} for n, said in ((7, why), (8, "another reason"))]
        collector = doctor_steps.Collector(mock.Mock(), "acme", [], NOW, control_repo="agents")
        collector.status_feed = lambda: ({"flow": {"days": []}, "review_waiting": {"count": 1, "until": iso(WEEK)}, "waiting": cards}, "")
        self.assertEqual(collector.flow()["review_waiting"]["count"], 1)
        self.assertEqual([item["issue"] for item in collector.held_cards()["items"]], [8])


if __name__ == "__main__":
    unittest.main()
