"""Acts through the engine (scripts/agentlib/actrequests.py; docs/tools.md):
a schedule asks in a fenced block, the file job checks the shape and the
cap, the tick decides each once by its key from a digest of a real run, Act
writes the ledger line, the tracker step sends a run's acts to the broker
and keeps what became of them, and the Status step says on the digest what
was made and what it cost. A ghost's run may ask only when a person put
`agent-may-create` on its ticket. The doctor reports spend against budget.
Made-up names throughout.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import account_ticket  # noqa: E402
import act  # noqa: E402
import fake_github as fx  # noqa: E402
import status  # noqa: E402
import tickets_tick  # noqa: E402
from agentlib import actrequests, doctor, planner, schedules  # noqa: E402

JOB = ("---\nname: Trend watch\nwhen: daily 09:00\ntools: [web, admin-read, admin-create]\nmay_create: 2\nvisibility: private\n---\n"
       "Find one rising trend in the business's field and make a short video about it, then a draft for the calendar.\n")
VIDEO = {"act": "make_video", "arguments": {"prompt": "a fox in neon light", "aspect": "9:16"}, "why": "the trend is rising"}
DRAFT = {"act": "draft_in_calendar", "arguments": {"asset_url": "@1.link", "caption": "Out now"}, "why": "so a person can post it"}


class ParkedQuestionsFetch(unittest.TestCase):
    """docs/how-it-works.md, "A parked run": the tick asks the broker which of
    its ghosts' questions were settled lately, states only, into
    `questions.json` beside the trackers' files; never a failed tick."""

    def fetch(self, answer, older=False):
        calls = []

        def call(broker, path, body, _what, _directory):
            calls.append((path, json.loads(body)))
            return (400, {}, 2) if older and "open" in calls[-1][1] else (*answer, 141)

        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(tickets_tick, "_list", call), mock.patch.object(tickets_tick, "_choice_broker", lambda: "http://broker.example:8080"):
                try:
                    said = tickets_tick.fetch_questions(directory)
                except tickets_tick.NotDone as error:
                    said = f"not done: {error}"
            path = os.path.join(directory, "questions.json")
            kept = json.load(open(path)) if os.path.exists(path) else None
        return said, calls, kept

    def test_states_only_into_questions_json(self):
        rows = [{"short_id": "Q-41", "run": 5, "state": "answered", "by": "person"}]
        said, calls, kept = self.fetch((200, {"questions": rows}))
        self.assertEqual(calls, [("/v1/sessions/questions", {"days": 15, "open": True})])
        self.assertEqual(kept, {"questions": rows})
        self.assertIn("1 question(s) of the ghosts' runs (141 bytes)", said)
        said, calls, kept = self.fetch((200, {"questions": rows}), older=True)
        self.assertEqual((calls[-1][1], kept), ({"days": 15}, {"questions": rows}), "an older broker is asked as before")
        import plan as plan_script
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "questions.json"), "w") as handle:
                json.dump({"questions": rows}, handle)
            self.assertEqual(plan_script.question_inputs(os.path.join(directory, "plane.json")), {"questions": rows})
            self.assertIsNone(plan_script.question_inputs(""))

    def read(self, raw: bytes, status=200, fetch="fetch_questions"):
        """(what the step says, the file it left, what the plan is told) for an answer of these bytes."""
        import contextlib
        import plan as plan_script
        response = mock.Mock(status=status, read=lambda most: raw[:most])
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(tickets_tick, "_choice_broker", lambda: "http://broker.example:8080"), \
                mock.patch.object(tickets_tick.brokerclient, "identity_token", lambda _broker: "t"), \
                mock.patch.object(tickets_tick.brokerclient, "_open", lambda *_a: contextlib.nullcontext(response)):
            try:
                said = getattr(tickets_tick, fetch)(directory)
            except tickets_tick.NotDone as error:
                said = f"not done: {error}"
            beside = os.path.join(directory, "plane.json")
            return said, plan_script.question_inputs(beside), plan_script.tickwords.unread(beside)

    def test_a_list_over_the_limit_or_cut_short_is_an_error_the_plan_is_told_never_no_answers(self):
        """26 December 2026: 200 settled questions of about 141 bytes were read with a limit of 32 kB, and an answer over it read as
        "the account broker answered 200", in the tick's log alone."""
        rows = [{"short_id": f"Q-{n}", "run": 52031441098, "state": "answered", "by": "person", "option_kind": "owner_does_it", "choice": "a" * 24,
                 "at": "2026-12-26T16:40:08Z"} for n in range(1000, 1400)]
        whole = json.dumps({"schema": 1, "questions": rows}, separators=(",", ":")).encode()
        self.assertGreater(len(whole), 2 * 32768)
        said, kept, told = self.read(whole)
        self.assertEqual((said.split(";")[0], len(kept["questions"]), told), (f"400 question(s) of the ghosts' runs ({len(whole):,} bytes)", tickets_tick.parking.MAX_QUESTIONS, []))
        for raw, why in ((whole + b" " * tickets_tick.MAX_LIST_BYTES, "the answer is over the 256 kB this reader takes"),
                         (whole[:-9], f"the answer was cut short or is not JSON ({len(whole) - 9} bytes came)")):
            said, kept, told = self.read(raw)
            words = f"The tick could not read the ghosts' questions from the session store: {why}. None of them is known this tick."
            self.assertEqual((said, kept, told), (f"not done: {words}", None, [words]))
        for fetch in ("fetch_choices", "fetch_asks"):
            self.assertEqual(len(self.read(b"{", fetch=fetch)[2]), 1, "the other lists of the store read the same way")
        self.assertEqual(self.read(b"<html>", status=502)[2], [], "a broker that is away is no list cut short")

    def test_a_broker_without_the_route_or_a_bad_answer_is_one_line(self):
        said, _calls, kept = self.fetch((404, {}))
        self.assertIn("no route for parked questions yet", said)
        self.assertIsNone(kept)
        said, _calls, kept = self.fetch((503, {}))
        self.assertTrue(said.startswith("not done"))
        self.assertIsNone(kept)


class Schedule(unittest.TestCase):
    def test_the_tool_and_its_limits(self):
        job = schedules.parse("trend-watch", JOB)
        self.assertEqual((job.may_create, "admin-create" in job.tools), (2, True))
        self.assertEqual(schedules.parse("trend-watch", JOB.replace("may_create: 2", "may_create: 8")).may_create, 8)
        for bad in (JOB.replace("may_create: 2", "may_create: 9"), JOB.replace("may_create: 2\n", ""),
                    JOB.replace("tools: [web, admin-read, admin-create]", "tools: [web, admin-create]"),
                    JOB.replace("tools: [web, admin-read, admin-create]", "tools: [web, admin-read]"),
                    JOB.replace("visibility: private", "visibility: public")):
            with self.assertRaises(schedules.ScheduleError, msg=bad[:120]):
                schedules.parse("trend-watch", bad)


class Requests(unittest.TestCase):
    def test_the_model_only_asks_and_the_file_job_checks(self):
        answer = ("Rising: foxes.\n\n```admin-acts\n" + json.dumps([VIDEO, {"act": "Make Video", "arguments": {}}, DRAFT,
                                                                     {"act": "make_video", "arguments": {"prompt": "x <!-- y -->"}}, VIDEO]) + "\n```\n")
        text, made, notes = actrequests.extract(answer, 2)
        self.assertEqual(text, "Rising: foxes.")
        self.assertEqual([m["act"] for m in made], ["make_video", "draft_in_calendar"])
        self.assertEqual(len(notes), 3)
        self.assertEqual(actrequests.extract("no block", 2), ("no block", [], []))

    def test_a_request_block_round_trips_and_cannot_close_its_comment(self):
        block = actrequests.block("trend-watch", 42, [{**VIDEO, "arguments": {"prompt": "a -- b"}}])
        self.assertEqual(block.count("-->"), 1)
        ((schedule_id, run, made),) = actrequests.requests("text\n" + block)
        self.assertEqual((schedule_id, run, made[0]["arguments"]["prompt"]), ("trend-watch", 42, "a -- b"))

    def test_the_digest_note_says_what_was_made_and_what_it_cost(self):
        note = actrequests.digest_note([
            {"act": "make_video", "result": "made", "why": "ok", "made": {"id": "9001", "link": "https://studio.example/v/9001", "status": "queued"},
             "cost": 25, "unit": "credits"},
            {"act": "draft_in_calendar", "result": "refused", "why": "over_budget", "cost": None, "unit": "credits", "spent": 25, "budget": 100,
             "left": 75, "period": "2027-W02"}])
        self.assertIn("Made make_video `9001` (https://studio.example/v/9001): 25 credits", note)
        self.assertIn("draft_in_calendar: refused (over_budget)", note)
        self.assertIn("Spent 25 of 100 credits this period (2027-W02), 75 left.", note)
        hostile = actrequests.digest_note([{"act": "make_video", "result": "made", "made": {"id": "@everyone <img>", "link": "javascript:alert(1)"},
                                            "cost": 1, "unit": "credits"}])
        self.assertNotIn("javascript", hostile)
        self.assertNotIn("@everyone", hostile)

    def test_the_weekly_spend_line(self):
        line = actrequests.spend_line([{"connection": "studio", "spent": 140, "budget": 500, "unit": "credits", "period": "week", "acts": 6,
                                        "refused_for_budget_24h": 1, "held": ["make_video"]}])
        self.assertEqual(line, "Spend: studio: 140 of 500 credits this week (6 made, 1 refused for the budget today, held: make_video).")
        self.assertEqual(actrequests.spend_line([]), "")


def article(characters: int) -> str:
    """A draft's text as an article's JSON: quotes and all, `characters` long."""
    block = json.dumps({"type": "p", "text": "Pick the preset, then render."}, separators=(",", ":"))
    text = '{"steps":[' + ",".join([block] * ((characters - 13) // (len(block) + 1))) + "]}"
    return text[:-2] + " " * (characters - len(text)) + text[-2:]


DOC = {"act": "draft_article", "arguments": {"title": "How to render", "doc": article(32000)}, "why": "the guide the trend asks for"}


class LargeFields(unittest.TestCase):
    """docs/tools.md, "Large fields": a 32,000-character argument goes the whole
    way, never cut; a run whose acts would pass what GitHub takes is refused
    plainly, by act and field, never by value."""

    def test_a_32000_character_draft_is_asked_written_down_and_read_back_whole(self):
        self.assertEqual(len(DOC["arguments"]["doc"]), 32000)
        _text, made, notes = actrequests.extract("Guide.\n\n```admin-acts\n" + json.dumps([DOC, VIDEO]) + "\n```\n", 2)
        self.assertEqual((len(made), notes), (2, []))
        block = actrequests.block("trend-watch", 42, made)
        self.assertLessEqual(len(block), actrequests.MAX_BLOCK_CHARS + 200)
        ((_id, _run, back),) = actrequests.requests("The digest.\n\n---\n" + block)
        self.assertEqual(back[0]["arguments"]["doc"], DOC["arguments"]["doc"], "whole, not cut")
        line = actrequests.comment("schedule/trend-watch/42/1", 7, back[0], "asked for by run 42: " + "w" * 400)
        self.assertLess(len(line), actrequests.GITHUB_MAX_CHARS)
        (read,) = actrequests.lines([fx.comment(line, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertEqual(read["act"]["arguments"]["doc"], DOC["arguments"]["doc"])

    def test_several_large_acts_stop_at_the_block_and_say_which_by_field(self):
        second = {"act": "update_article", "arguments": {"id": "a_Q7x2k9", "doc": article(30000)}, "why": "and the other guide"}
        _text, made, notes = actrequests.extract("```admin-acts\n" + json.dumps([DOC, second, VIDEO]) + "\n```", 8)
        self.assertEqual([m["act"] for m in made], ["draft_article", "make_video"], "the act that does not fit is left out whole")
        self.assertEqual(len(notes), 1)
        self.assertIn("act 2 (update_article)", notes[0])
        self.assertIn("`doc`", notes[0])
        self.assertNotIn("Pick the preset", " ".join(notes), "never the value")
        with self.assertRaises(ValueError):
            actrequests.block("trend-watch", 42, [DOC, second])

    def test_a_text_past_the_ceiling_is_dropped_naming_its_field(self):
        long = {"act": "draft_article", "arguments": {"title": "How to", "doc": "x" * 32001}}
        _text, made, notes = actrequests.extract("```admin-acts\n" + json.dumps([long]) + "\n```", 2)
        self.assertEqual(made, [])
        self.assertEqual(notes, ["dropped act 1 (draft_article) of another shape: `doc`: longer than 32000 characters"])
        self.assertIsNone(actrequests.check(long))

    def test_a_mostly_escaped_text_that_cannot_fit_is_refused_before_anything_is_sent(self):
        wide = {"act": "draft_article", "arguments": {"title": "How to", "doc": "\u00e9" * 32000}}
        _text, made, notes = actrequests.extract("```admin-acts\n" + json.dumps([wide]) + "\n```", 2)
        self.assertEqual(made, [])
        self.assertIn("act 1 (draft_article)", notes[0])

    def test_the_digest_body_never_passes_what_github_takes(self):
        import schedule as schedule_script
        _text, made, _notes = actrequests.extract("```admin-acts\n" + json.dumps([DOC, VIDEO]) + "\n```", 2)
        prose = "A long digest. " * 4000
        footer = ["", "---", "To be made:", "- draft_article: the guide", actrequests.block("trend-watch", 42, made), "Schedule `trend-watch`."]
        body, kept = schedule_script.fit_issue(prose, footer, (2, 5))
        whole = body + "\n" + "\n".join(kept)
        self.assertLessEqual(len(whole), actrequests.GITHUB_MAX_CHARS)
        self.assertEqual(kept, footer, "the request block whole")
        self.assertIn("more characters cut", body, "the prose says it was cut")
        ((_id, _run, back),) = actrequests.requests(whole)
        self.assertEqual(back[0]["arguments"]["doc"], DOC["arguments"]["doc"])
        # A footer that leaves the prose too little: the acts are not asked, and the digest says so.
        big = ["", "---", "x" * 30000, "To be made:", actrequests.block("trend-watch", 42, made), "Schedule `trend-watch`."]
        body, kept = schedule_script.fit_issue(prose, big, (3, 5))
        whole = body + "\n" + "\n".join(kept)
        self.assertLessEqual(len(whole), actrequests.GITHUB_MAX_CHARS)
        self.assertEqual(actrequests.requests(whole), [])
        self.assertIn("this run's acts were not asked", whole)
        # A short digest is left as it is.
        self.assertEqual(schedule_script.fit_issue("Short.", footer, (2, 5)), ("Short.", footer))

    def test_the_tick_s_request_for_a_run_fits_the_broker_s_route(self):
        with tempfile.TemporaryDirectory() as directory:
            key = "schedule/trend-watch/5/"
            with open(os.path.join(directory, "tracker-create.json"), "w") as handle:
                json.dump({"items": [{"kind": "act", "number": 70, "item": {"key": key + "1", "act": "draft_article", "arguments": DOC["arguments"]}},
                                     {"kind": "act", "number": 70, "item": {"key": key + "2", "act": "make_video", "arguments": VIDEO["arguments"]}}]},
                          handle)
            sent = []

            def call(broker, path, body, most):
                sent.append(body)
                return 200, {"results": []}

            with mock.patch.object(tickets_tick, "_call", call), mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker.example:8080"}), \
                    mock.patch.object(tickets_tick.config, "load", lambda: fx.cfg()):
                tickets_tick.admin_act(directory)
        (body,) = sent
        self.assertEqual(json.loads(body)["items"][0]["arguments"]["doc"], DOC["arguments"]["doc"])
        self.assertLess(len(body), 12 * 32000 + 32768, "the broker's MAX_ADMIN_ACT_BYTES")


class LaggingDigests(fx.FakeGitHub):
    """GitHub's REST list leaves out the digests in `hidden`; GraphQL lists
    them, and each can be read by its number (the other company's #151, 2026-12-02)."""

    def __init__(self):
        super().__init__()
        self.hidden = set()

    def issues(self, owner, name, labels=None, state="open", since=None):
        return [i for i in super().issues(owner, name, labels, state, since) if i.get("number") not in self.hidden]

    def labelled_issue_numbers_graphql(self, owner, name, label, state="all"):
        return [(i["number"], i.get("created_at") or "", i.get("state") or "open") for i in self.control_issues
                if label is None or label in {l["name"] for l in i["labels"]}]

    def issue(self, owner, name, number):
        for item in self.control_issues:
            if item["number"] == number:
                return dict(item)
        return super().issue(owner, name, number)


class LaggingList(unittest.TestCase):
    def test_a_digest_the_rest_list_leaves_out_still_has_its_acts_sent(self):
        gh = LaggingDigests()
        job = schedules.parse("trend-watch", JOB)
        run = fx.schedule_run("trend-watch")
        gh.digest(151, "trend-watch", body="The digest.\n\n---\n" + actrequests.block("trend-watch", run, [VIDEO]))
        gh.hidden.add(151)
        found = [a for a in planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [job])["actions"] if a["type"] == "make_act"]
        self.assertEqual([(a["key"], a["number"]) for a in found], [(f"schedule/trend-watch/{run}/1", 151)])

    def test_without_graphql_the_rest_list_alone_as_before(self):
        gh = fx.FakeGitHub()
        self.assertFalse(hasattr(gh, "labelled_issue_numbers_graphql"))
        job = schedules.parse("trend-watch", JOB)
        run = fx.schedule_run("trend-watch")
        gh.digest(70, "trend-watch", body="The digest.\n\n---\n" + actrequests.block("trend-watch", run, [VIDEO]))
        self.assertEqual(len([a for a in planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [job])["actions"] if a["type"] == "make_act"]), 1)

class Tick(unittest.TestCase):
    def test_the_tick_decides_a_run_s_acts_once_and_act_writes_them_down(self):
        gh = fx.FakeGitHub()
        job = schedules.parse("trend-watch", JOB)
        run = fx.schedule_run("trend-watch")
        gh.digest(70, "trend-watch", body="The digest.\n\n---\n" + actrequests.block("trend-watch", run, [VIDEO, DRAFT]))
        p = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [job])
        found = [a for a in p["actions"] if a["type"] == "make_act"]
        self.assertEqual([a["key"] for a in found], [f"schedule/trend-watch/{run}/1", f"schedule/trend-watch/{run}/2"])
        control = fx.FakeGitHub()
        actor = act.Actor(fx.cfg(), gh, control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": found})
        self.assertEqual(actor.failed, 0, actor.results)
        self.assertEqual(actor.tracker_creates[0], {"kind": "act", "number": 70, "item": {"key": f"schedule/trend-watch/{run}/1", "act": "make_video",
                                                                                         "arguments": VIDEO["arguments"]}})
        comments = [fx.comment(entry[3], user=fx.ACTIONS_BOT) for entry in control.did("comment")]
        self.assertEqual(len(actrequests.lines(comments, fx.ACTIONS_BOT)), 2)
        gh.state_issue(actrequests.TITLE, 81, comments)
        self.assertEqual([a for a in planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [job])["actions"] if a["type"] == "make_act"], [])

    def test_a_run_of_more_than_three_acts_goes_in_one_tick_up_to_its_may_create(self):
        """A job a person allowed 5 acts asks for 6; the file job
        keeps 5, and the tick decides all 5 together, in one tick."""
        job = schedules.parse("launch", JOB.replace("may_create: 2", "may_create: 5"))
        asked = [VIDEO] + [dict(DRAFT, arguments={"asset_url": "@1.link", "caption": f"Post {n}"}) for n in range(5)]
        _text, made, notes = actrequests.extract("Launch.\n\n```admin-acts\n" + json.dumps(asked) + "\n```\n", job.may_create)
        self.assertEqual((len(made), notes), (5, ["dropped an act over this job's 5"]))
        gh = fx.FakeGitHub()
        run = fx.schedule_run("launch")
        gh.digest(72, "launch", body="The digest.\n\n---\n" + actrequests.block("launch", run, made))
        found = [a for a in planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [job])["actions"] if a["type"] == "make_act"]
        self.assertEqual([a["key"] for a in found], [f"schedule/launch/{run}/{n}" for n in range(1, 6)])
        # Never more than the most a run may ask for, whatever the block says.
        self.assertEqual(len(actrequests.requests(actrequests.block("launch", run, [VIDEO] * 12))[0][2]), actrequests.MAX_PER_RUN)

    def test_a_request_from_another_run_or_a_person_s_digest_is_ignored(self):
        gh = fx.FakeGitHub()
        gh.digest(70, "trend-watch", body=actrequests.block("trend-watch", 999999, [VIDEO]))
        gh.digest(71, "trend-watch", body=actrequests.block("trend-watch", fx.schedule_run("trend-watch"), [VIDEO]), user=fx.OWNER)
        p = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [schedules.parse("trend-watch", JOB)])
        self.assertEqual([a for a in p["actions"] if a["type"] == "make_act"], [])

    def test_the_tracker_step_sends_a_run_s_acts_together_and_keeps_the_results(self):
        with tempfile.TemporaryDirectory() as directory:
            key = "schedule/trend-watch/5/"
            with open(os.path.join(directory, "tracker-create.json"), "w") as handle:
                json.dump({"items": [{"kind": "act", "number": 70, "item": {"key": key + "1", "act": "make_video", "arguments": VIDEO["arguments"]}},
                                     {"kind": "act", "number": 70, "item": {"key": key + "2", "act": "draft_in_calendar", "arguments": DRAFT["arguments"]}}]},
                          handle)
            sent = []

            def call(broker, path, body, most):
                sent.append((path, json.loads(body)))
                return 200, {"results": [{"key": key + "1", "act": "make_video", "result": "made", "made": {"id": "9001"}, "cost": 25, "unit": "credits"},
                                         {"key": key + "2", "act": "draft_in_calendar", "result": "made", "made": {"id": "9002"}, "cost": 0.5,
                                          "unit": "credits", "spent": 25.5, "budget": 100, "left": 74.5, "period": "2027-W02"}]}

            with mock.patch.object(tickets_tick, "_call", call), mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker.example:8080"}), \
                    mock.patch.object(tickets_tick.config, "load", lambda: fx.cfg()):
                summary = tickets_tick.admin_act(directory)
            self.assertEqual(summary, "Acts: 2 made (or made before), 0 refused, failed or of unknown cost.")
            self.assertEqual([(path, len(body["items"])) for path, body in sent], [("/v1/admin/act", 2)], "one request for one run")
            self.assertEqual(tickets_tick.MAX_ACT_ITEMS, actrequests.MAX_PER_RUN)
            with open(os.path.join(directory, "tracker-results.json")) as handle:
                results = json.load(handle)["results"]
            self.assertEqual([(r["kind"], r["number"], r["result"]) for r in results], [("act", 70, "made"), ("act", 70, "made")])
            # The Status step says it on the digest.
            control = fx.FakeGitHub()
            with mock.patch.object(status.runtime, "github_from_env", lambda name: control), mock.patch.object(status.config, "load", lambda: fx.cfg()):
                status.acts_on_digests(os.path.join(directory, "plan.json"))
            ((_repo, number, body),) = [c[1:] for c in control.did("comment")]
            self.assertEqual(number, 70)
            self.assertIn("Made make_video `9001`: 25 credits", body)
            self.assertIn("Spent 25.5 of 100 credits", body)


class Ghost(unittest.TestCase):
    def dispatch(self, actor):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7, labels=("agent-ready", planner.CREATE_LABEL))
        gh.events[("app", 7)] = [fx.labeled("agent-ready"), fx.labeled(planner.CREATE_LABEL, actor=actor)]
        (work,) = [a for a in planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [])["actions"] if a["type"] == "work"]
        return work

    def test_a_person_s_label_allows_acts_and_the_bot_s_does_not(self):
        self.assertEqual(self.dispatch(fx.OWNER).get("create_acts"), planner.MAX_CREATE_ACTS)
        self.assertNotIn("create_acts", self.dispatch(fx.BOT))
        self.assertNotIn("create_acts", self.dispatch("stranger"))

    def test_the_ticket_job_sends_acts_only_for_the_author_with_a_session(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "event.json")
            for inputs, anchor, purpose, wanted in (({"create_acts": "3"}, "github:1#7", "author", 3), ({"create_acts": "3"}, "", "author", 0),
                                                    ({"create_acts": "3"}, "github:1#7", "second-review", 0), ({"create_acts": "9"}, "github:1#7", "author", 0),
                                                    ({"create_acts": ""}, "github:1#7", "author", 0)):
                with open(path, "w") as handle:
                    json.dump({"inputs": inputs}, handle)
                self.assertEqual(account_ticket.create_acts(path, "workflow_dispatch", anchor, purpose), wanted, (inputs, anchor, purpose))
            self.assertEqual(account_ticket.create_acts(path, "push", "github:1#7", "author"), 0)


class GhostTools(unittest.TestCase):
    def test_offered_only_when_the_grant_allows_acts(self):
        import ghosts_mcp
        names = lambda grant: [t["name"] for t in ghosts_mcp.tools_for(grant)]
        self.assertNotIn("create", names({"grant": "x"}))
        self.assertNotIn("create", names({"grant": "x", "acts": True}))
        self.assertEqual(names({"grant": "x", "acts": 3})[-2:], ["acts", "create"])


class Doctor(unittest.TestCase):
    def test_spend_is_reported_at_80_percent_with_refusals_holds_and_unknowns(self):
        item = {"connection": "studio", "unit": "credits", "period": "week", "period_key": "2027-W02", "budget": 100, "spent": 85, "share": 0.85,
                "acts": 4, "unknown": 1, "held": ["make_video"], "refused_for_budget_24h": 2, "switch": "on", "ledger": True}
        findings = doctor.check_spend({}, {"spend": {"schema": 1, "items": [item]}})
        self.assertEqual(sorted(f.facts["problem"] for f in findings), ["held", "refused", "share", "unknown"])
        self.assertTrue(all(f.action == "none" for f in findings), "reports only: a budget is the founders'")
        self.assertIn("85%", [f for f in findings if f.facts["problem"] == "share"][0].title)
        quiet = doctor.check_spend({}, {"spend": {"schema": 1, "items": [{**item, "spent": 10, "share": 0.1, "unknown": 0, "held": [],
                                                                            "refused_for_budget_24h": 0}]}})
        self.assertEqual(quiet, [])
        self.assertEqual(doctor.check_spend({}, None), [])


if __name__ == "__main__":
    unittest.main()
