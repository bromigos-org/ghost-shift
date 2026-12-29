"""A ticket is not closed on a guess while what it was filed for is still there, and one that was closed all the same is
filed again (agentlib/stillfound.py; the planner's `ended_found`; scripts/schedule.py `filed_again`). The words are those of
19 and 20 December 2026: a lab helper was down for 80 hours and its two tickets had been dropped."""

import json
import unittest
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

from agentlib import doctor, planner, schedroute, stillfound, trackeritems, trackers, unstick
from agentlib.github import GitHubError

import schedule
from test_copilot_notice_planner import CopilotNoticePlanner
from test_schedules_to_tracker import ITEM_ID, PROJECT_ID, ThePlanner
from test_unstick import CAP_STOP, Planned, body, ledger_line, request

FP = "784280748bd98925"
KEY = f"finding/{FP}/20261119"
GUESS = "The ticket is a stale alert for a transient crash loop, and the alert likely resolved itself. Close as not needed."
HELD = "No work remains here: read-only triage is owned by CR-83 and any Git fix by CR-45, so this ticket is held by those follow-ups."
TICKET = f"The shift doctor found a workload that is not running.\n\nFor the system: key {KEY}"


def state(found=True, passes=None, hours=0.5, ticket=f"tracker:{KEY}"):
    entry = {"ticket": ticket, "title": "`lab/helper` is down", "severity": "block", "action": "ticket", "check": "outage"}
    return {"schema": 1, "updated_at": (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"), "findings": {"outage:lab/helper": entry} if found else {},
            **({"clearing": {"outage:lab/helper": {**entry, "passes": passes}}} if passes is not None else {})}


class Reads(stillfound.StillFound):
    """What `finding_stands` reads of a tick."""

    def __init__(self, saved=None, open_events=None, issues=None):
        self.now, self.org, self.event_in, self.asked = NOW, "acme", None if open_events is None else {"open": open_events}, []
        self.schedule_list = [SimpleNamespace(kind="doctor", name="Shift doctor")]
        self.state_titles = {"Shift doctor": [{"body": "x"}]} if saved else {}
        self.saved, self.issues, self.gh = saved, issues or {}, self

    def issue(self, _org, repo, number):
        self.asked.append((repo, number))
        found = self.issues[(repo, number)]
        if isinstance(found, int):
            raise GitHubError(found, "GET", "issues/1", "no")
        return found

    def says(self, *args, **more):
        with mock.patch.object(doctor, "read_state", return_value=self.saved or {}):
            return self.finding_stands(*args, **more)


class Stands(unittest.TestCase):
    def test_a_doctors_finding(self):
        for saved, said in ((state(), True), (state(found=False), False), (state(found=False, passes=1), True), (state(found=False, passes=2), False),
                            (state(hours=4), None), (None, None)):
            with self.subTest(saved=saved):
                self.assertIs(Reads(saved).says(KEY), said)
                self.assertIs(Reads(saved).says("", "", TICKET), said, "from its text alone")
        self.assertIs(Reads(state()).says(f"finding/{FP}/20261203"), True, "filed again on another day")
        past = state()
        past["findings"]["outage:lab/helper"]["check"] = "same_family"
        self.assertIs(Reads(past).says(KEY), False, "no work makes it pass: it may be closed")
        self.assertIs(Reads(state()).says(f"finding/{'a' * 16}/20261119"), False)

    def test_a_ticket_on_github_alone_goes_by_its_name(self):
        saved = state(ticket="acme/lab-infra#7")
        self.assertIs(Reads(saved).says("lab-infra#7", "Lab helper is down", "It is down."), True)
        self.assertIs(Reads(saved).says("lab-infra#8", "Lab helper is down", "It is down."), False)
        self.assertIs(Reads(state(ticket="other/lab-infra#7")).says("lab-infra#7", "", "It is down."), False)
        self.assertIs(Reads(saved, issues={("lab-infra", 7): {"body": "It is down."}}).says("lab-infra#9", "", "Re-filed by VECTOR from lab-infra#7 (x)"), True)

    def test_one_on_github_alone_waits_for_a_fresh_state(self):
        filed = 'It is down.\n\n---\nFiled by the scheduled job "Shift doctor" (docs/shift-doctor.md in the control repository) on 2026-11-19 10:00.'
        self.assertIsNone(Reads(state(hours=4)).says("lab-infra#7", "", filed))
        self.assertIsNone(Reads().says("lab-infra#7", "", filed))
        self.assertIs(Reads(state()).says("lab-infra#7", "", filed), False)
        self.assertIs(Reads().says("lab-infra#7", "", "It is down."), False, "nobody's finding")

    def test_only_the_doctor_that_filed_it_can_say_it_is_gone(self):
        reads = Reads(state(found=False))
        reads.schedule_list += [SimpleNamespace(kind="doctor", name="Media doctor", hourly=False), SimpleNamespace(kind="digest", name="Funnel doctor")]
        by = 'The scheduled job "{}" found it; it holds until someone does it.\n\n' + TICKET
        self.assertEqual([reads.no_doctors(by.format(name)) for name in ("Shift doctor", "Funnel doctor", "A job that is gone")], [False, True, False])
        for name, said in (("Shift doctor", False), ("Media doctor", None), ("Funnel doctor", False), ("A job that is gone", None)):
            self.assertIs(reads.says("", "", by.format(name)), said, name)
        self.assertIsNone(reads.says("", "", TICKET), "no name: any of them may have filed it")
        reads.state_titles["Media doctor"] = [{"body": "x"}]
        self.assertIs(reads.says("", "", TICKET), None, "read once a tick")
        fresh = Reads(state(found=False, hours=20))
        fresh.schedule_list = [SimpleNamespace(kind="doctor", name="Shift doctor", hourly=False)]
        self.assertIs(fresh.says("", "", TICKET), False, "one that runs a few times a day")

    def test_a_ticket_filed_in_its_place_keeps_who_found_it(self):
        reads = Reads(state(found=False))
        reads.schedule_list += [SimpleNamespace(kind="doctor", name="Media doctor", hourly=False)]
        for name, said in (("Shift doctor", False), ("Media doctor", None)):
            first = f'The scheduled job "{name}" found it; it holds until someone does it.\n\n{TICKET}'
            for by in (first, f'{TICKET}\n\nFiled by the scheduled job "{name}" (docs/x.md) on 2026-11-19 10:00.'):
                line = stillfound.source_line(by)
                self.assertIs(reads.says("", "", "Smaller." + line), said, name)
                self.assertEqual(stillfound.source_line("Smaller again." + line), line, "however often")

    def test_a_state_with_a_number_that_is_none_stops_nothing(self):
        self.assertIs(Reads(state(found=False, passes="two")).says(KEY), True)

    def test_an_alerts_ticket_and_one_nobody_filed(self):
        self.assertIs(Reads(open_events=["ghost/12/event/1"]).says("ghost/12/event/1"), True)
        self.assertIs(Reads(open_events=[]).says("ghost/12/event/1"), False)
        self.assertIsNone(Reads().says("ghost/12/event/1"), "a broker that lists none")
        alert = "Key: `ghost/12/event/1`"
        self.assertIs(Reads(open_events=["ghost/12/event/1"]).says("", "", "The rest." + stillfound.source_line(alert)), True, "from the line a follow-up carries")
        self.assertIs(Reads(state()).says("schedule/x/1/1", "A page is slow", "Make it fast."), False)

    def test_a_finding_it_only_talks_of_is_not_what_it_was_filed_for(self):
        old = f"It looked like finding/{'a' * 16}/20261101 at first.\n\nRe-filed by VECTOR from lab-infra#1642 (x)"
        self.assertIs(Reads(state()).says("", "", old + stillfound.source_line(TICKET)), True)
        self.assertEqual(stillfound.source_line(old + stillfound.source_line(TICKET)), stillfound.source_line(TICKET))
        both = f"First finding/{'a' * 16}/20261101, now {KEY}."
        self.assertIs(Reads(state()).says("", "", "Smaller." + stillfound.source_line(both)), True, "all of them are handed on")
        reads = Reads(state(), issues={("lab-infra", 1642): {"body": TICKET}})
        self.assertIs(reads.says("", "", old), True, "one from before that line was carried is followed back")
        self.assertIs(Reads(state()).says("", "", f"See finding/{'a' * 16}/20261101 and {KEY}."), True, "no line says which")

    def test_a_ticket_filed_again_is_followed_back(self):
        for key, text in (("unstick/lab-infra/1642/follow", "..."), ("unstick/lab-infra/1642", "..."), ("", 'The rest of lab-infra#1642 ("Shift doctor"), which VECTOR narrowed'),
                          ("", "Re-filed by VECTOR from lab-infra#1642 (x)"), ("", 'A follow-up VECTOR filed from lab-infra#1642 ("x") when it stopped.')):
            with self.subTest(key=key, text=text):
                reads = Reads(state(), issues={("lab-infra", 1642): {"body": TICKET}})
                self.assertIs(reads.says(key, "", text), True)
                self.assertIs(reads.says(key, "", text), True)
                self.assertEqual(reads.asked, [("lab-infra", 1642)], "read once a tick")
        self.assertIsNone(Reads(state(), issues={("lab-infra", 1642): 502}).says("unstick/lab-infra/1642"))
        self.assertIs(Reads(state(), issues={("lab-infra", 1642): 404}).says("unstick/lab-infra/1642"), False)
        self.assertEqual(stillfound.source_line(TICKET), f"\n\nWhat it was first filed for is still checked: {KEY}")
        self.assertIs(Reads(state()).says("unstick/lab-infra/1642", "", "The rest." + stillfound.source_line(TICKET)), True, "the line it carries now needs no read")


class Held(unittest.TestCase):
    def test_an_open_item_holds_a_ticket_by_its_whole_key_or_its_name(self):
        reads = Reads()
        reads.docs = {"plane": {"projects": [{"identifier": "CR", "backlog": [
            {"key": key, "sequence_id": n, "name": name} for n, (key, name) in enumerate((
                ("unstick/app/123", "The palette"), ("unstick/app/12", "The palette"), ("unstick/app/12/follow", "The palette"), ("", "Keep the last line of a file")), 1)]}]}}
        card, item = {"repo": "app", "issue": 12, "card": "app#12"}, {"title": "Keep the last line of a file", "body": ""}
        said = [reads._shows(card, item, stillfound._REF_RE.search(f"It is held by CR-{n} now.")) for n in range(1, 6)]
        self.assertEqual(said, ["CR-1 is not about this ticket", "", "", "", "CR-5 is not another open item"])


class Drops(Planned):
    """The planner's own tests of VECTOR's moves run here again, with a doctor in the tick."""

    def setUp(self):
        super().setUp()
        self.saved = None

    def plan(self, requests=(), policy=None):
        real = stillfound.StillFound.doctor_reading
        read = None if self.saved is None else {FP: {"key": KEY, "word": "found", "severity": "block"}} if self.saved else {}
        gone = stillfound.StillFound.not_found
        with mock.patch.object(stillfound.StillFound, "doctor_reading", lambda planner: read if self.saved is not None else real(planner)), \
                mock.patch.object(stillfound.StillFound, "not_found", lambda planner, text: False if self.saved is not None else gone(planner, text)):
            return super().plan(requests, policy)

    def dropped(self, why, done="", title="", same=False):
        text = json.dumps({**json.loads(body(why=why, done=done, title=title)), "same": same})
        with mock.patch.object(trackeritems, "target", return_value=("plane", "ACME")):
            p = self.plan([request(move="drop", text=text)])
        return self.moves(p), " ".join(p["warnings"])

    def test_it_is_not_closed_while_the_doctor_still_finds_it(self):
        self.stopped(body_text=TICKET)
        self.saved = True
        for why in (GUESS, HELD, "Nobody wants this helper any more, by a founder's decision."):
            moves, said = self.dropped(why)
            self.assertEqual(moves, [])
            self.assertIn("still found", said)
        (entry,) = self.plan()["unstick_queue"]
        self.assertEqual(entry["moves"][0], "narrow")
        self.assertIn("is still found today", entry["stop"])
        with mock.patch.object(trackeritems, "item", return_value=None):
            moves, said = self.dropped("The doctor's evidence names the line.", "The helper's start test passes.", "Fix the helper's start line")
        self.assertEqual((moves, "nothing can be filed in its place" in said), ([], True), "never closed when its replacement cannot be made")
        moves, _said = self.dropped("The doctor's evidence names the line that stops it.", "The helper's start test passes.", "Fix the helper's start line")
        self.assertEqual([m["move"] for m in moves], ["drop"], "the same work goes on as a narrower ticket")
        self.saved = False
        self.assertEqual([m["move"] for m in self.dropped(GUESS)[0]], ["drop"], "its check passed since: that is the reading")

    def test_a_long_stop_does_not_push_the_reason_out(self):
        self.stopped(body_text=TICKET, stop="It stopped. " * 60 + CAP_STOP)
        self.saved = True
        (entry,) = self.plan()["unstick_queue"]
        self.assertTrue(len(entry["stop"]) <= 600 and entry["stop"].endswith("narrow it to the fix."), "the feed cuts at 600")
        self.assertEqual(entry["why_chars"], unstick.REASON_CHARS, "the lead is told how long a reason this engine takes")

    def test_after_a_restart_it_still_has_a_way_on(self):
        self.stopped(body_text=TICKET)
        self.saved = True
        with mock.patch.object(unstick, "allowed", return_value=("drop",)):
            self.assertEqual(self.plan()["unstick_queue"][0]["moves"], ["narrow", "drop"])
            for hours, times, offered in ((0.5, 1, 0), (2, 1, 1), (5, 2, 0), (7, 2, 1), (12, 3, 0), (200, 12, 1)):
                with self.subTest(hours=hours, times=times), mock.patch.object(planner._Planner, "run_ok", lambda *_a, **_k: True):
                    self.ledger(*[ledger_line(at=fx.ago(hours=hours), id=n + 1) for n in range(times)])
                    self.assertEqual(len(self.plan()["unstick_queue"]), offered, "an hour, six, then a day more each time, at most a week")

    def test_one_filed_again_once_may_be_replaced_again_while_it_is_still_found(self):
        self.stopped(body_text=TICKET + "\n\nRe-filed by VECTOR from app#3 (x)")
        self.saved = True
        self.assertEqual(self.dropped("Nobody can do this one.")[0], [])
        (move,), _said = self.dropped("The doctor's evidence names the line that stops it.", "The helper's start test passes.", "Fix the helper's start line")
        self.assertEqual((move["move"], move["gave_up"], bool(move["refile"])), ("drop", False, True))
        self.saved = False
        (move,), _said = self.dropped("The doctor's evidence names the line that stops it.", "The helper's start test passes.", "Fix the helper's start line")
        self.assertTrue(move["gave_up"], "as before, once it is gone")

    def test_one_nobody_can_file_again_is_held_to_the_same_questions(self):
        """A drop that names a replacement which cannot be made closes the ticket with nothing in its place."""
        self.stopped()
        for why, taken in ((GUESS, 0), ("The parser is meant to do this, by a founder's ruling.", 1)):
            with mock.patch.object(trackeritems, "item", return_value=None):
                self.assertEqual(len(self.dropped(why, "The start test passes.", "Fix the start line")[0]), taken)

    def test_a_finding_no_doctor_checks_again_needs_its_evidence(self):
        self.stopped(body_text=f'It is slow.\n\nFiled by the scheduled job "Funnel report" (docs/jobs.md)\n\nKey: {KEY}')
        with mock.patch.object(stillfound.StillFound, "no_doctors", lambda _p, text: "Funnel report" in text):
            moves, said = self.dropped(GUESS)
        self.assertEqual(moves, [])
        self.assertIn("names no pull request or ticket", said)

    def test_a_narrower_ticket_carries_what_it_was_first_filed_for(self):
        self.stopped(body_text=TICKET)
        self.saved = True
        said = json.loads(body(why="The finding asks for more than one change at once.", done="The helper's start test passes.", title="Fix the helper's start line"))
        for same, room, filed in ((False, trackeritems.MAX_TEXT_CHARS, 1), (False, 200, 1), (True, trackeritems.MAX_TEXT_CHARS, 0)):
            with self.subTest(same=same, room=room), mock.patch.object(trackeritems, "target", return_value=("plane", "ACME")), \
                    mock.patch.object(trackeritems, "MAX_TEXT_CHARS", room):
                p = self.plan([request(move="rule", text=json.dumps({**said, "same": same}))])
                items = [a["item"]["text"] for a in p["actions"] if a["type"] == "file_tracker_item"]
                self.assertEqual(len(items), filed, "one that stays on its ticket is no ticket of its own")
                self.assertTrue(all(text.endswith(KEY) and len(text) <= room for text in items), items)

    def test_a_reason_that_is_a_claim_names_what_shows_it(self):
        self.stopped()
        merged = {"number": 40, "state": "closed", "title": "Keep the last line", "body": "Fixes #12.", "pull_request": {"merged_at": "2026-11-26T00:00:00Z"}}
        cases = {41: dict(merged, number=41, body="Another thing."), 42: dict(merged, number=42, pull_request={"merged_at": None}),
                 44: dict(merged, number=44, title="The palette", body="It holds other-company/app#12."), 45: dict(merged, number=45, title="The palette", body="It holds acme/app#12."),
                 43: {"number": 43, "state": "open", "title": "The parser", "body": "It holds app#12 too."}, 40: merged,
                 46: {"number": 46, "state": "open", "title": "The parser", "body": "It keeps the line.\n\nCloses #12", "pull_request": {"merged_at": None}, "user": {"login": fx.BOT}},
                 47: {"number": 47, "state": "open", "title": "The parser", "body": "Closes #12", "pull_request": {"merged_at": None}, "user": {"login": "maya"}}}
        with mock.patch.object(type(self.gh), "issue", lambda gh, org, repo, number: cases[number]):
            for why, said in ((GUESS, "names no pull request or ticket"), (HELD, "CR-83 is not another open item"),
                              ("It was fixed already by app#41, which merged last week.", "app#41 is not about this ticket"),
                              ("It was fixed already by app#44, which merged.", "app#44 is not about this ticket"), ("It was fixed already by app#45, which merged.", ""),
                              ("It was fixed already by app#42, which merged last week.", "closed without the work done"),
                              ("It was fixed already by other/app#40, which merged.", "outside this company"),
                              ("It was fixed already by app#40, which merged last week.", ""), ("It is held by app#43, which is open.", ""),
                              ("It is held by app#46, which is open.", "app#46 is this ticket's own pull request"), ("It is held by app#47, which is open.", ""),
                              ("It is fixed already: see acme/APP#12.", "names no pull request or ticket"), ("It is held by APP#43, which is open.", ""),
                              ("It is fixed already: see acme/app#12.", "names no pull request or ticket"),
                              ("The parser is meant to do this, by a founder's ruling.", "")):
                with self.subTest(why=why):
                    moves, warned = self.dropped(why)
                    self.assertEqual(len(moves), 0 if said else 1, warned)
                    self.assertIn(said, warned)


class Ended(ThePlanner):
    def ticked(self, docs, severity="block", key="", copies=(), days=2):
        """A tick with one finding filed `days` ago as OPS-12, its GitHub copies ((number, state, hours since it closed), ...) and a doctor that still finds it."""
        e = self.entry()
        line = trackeritems.item(e["identity"], "OPS", e["title"], e["text"], e["labels"])
        self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:shift-doctor", fx.TICK_RUN, line, "n"), user=ACTIONS_BOT, at=fx.ago(days=days))])
        self.gh.state_issue(schedroute.FINDINGS_TITLE, 10, [
            fx.comment(schedroute.finding_line(e["identity"], "plane", ITEM_ID, "OPS-12", fx.TICK_RUN), user=ACTIONS_BOT, at=fx.ago(days=days))])
        read = {schedroute.fp_of(e["identity"]): {"key": key or e["identity"], "word": "found", "severity": severity}, "b" * 16: {"key": f"finding/{'b' * 16}/{NOW:%Y%m%d}", "word": "found", "severity": "block"},
                "c" * 16: {"key": f"finding/{'c' * 16}/20261101", "word": "passing", "severity": "block"}}
        lines = [{"item": ITEM_ID, "repo": "app", "issue": number, "ref": "OPS-12", "at": NOW, "by": "",
                  "project": PROJECT_ID, "run": fx.TICK_RUN, "ghost": None, "vouched": False, "call": None, "fills": False} for number, _state, _hours in copies]
        said = {number: {"number": number, "state": state, "body": "", "closed_at": None if state == "open" else fx.ago(hours=hours)} for number, state, hours in copies}
        with mock.patch.object(stillfound.StillFound, "doctor_reading", lambda planner: read), mock.patch.object(planner._Planner, "run_ok", lambda *_a, **_k: True), \
             mock.patch.object(trackers.PLANE.__class__, "lines", lambda source, *_a, **_k: lines if source.kind == "plane" else []), \
             mock.patch.object(stillfound.StillFound, "named_issue", lambda planner, repo, number: said.get(number)):
            return self.plan(docs), e["identity"]

    def ended(self, docs, **more):
        p, key = self.ticked(docs, **more)
        return p.get("ended_findings"), key

    def docs(self, names, more=False):
        docs = super().docs(names, more)
        docs["plane"]["projects"][0]["unlisted"] = []
        return docs

    def backlog(self, group="backlog"):
        docs = self.docs(["Upload page drops files over 2 GB"])
        docs["plane"]["projects"][0]["backlog"][0].update(sequence_id=12, state={"group": group})
        return docs

    def test_the_tick_names_the_ended_tickets_of_what_is_still_found(self):
        found, key = self.ended(self.docs(["Something else"]))
        self.assertEqual(found, {key: "OPS-12"})
        self.assertEqual(self.ended(self.backlog())[0], {})
        self.assertEqual(self.ended(self.docs(["Something else"], more=True))[0], {key: "OPS-12"}, "what a list leaves out is named beside it")
        docs = self.docs(["Something else"])
        docs["plane"]["projects"][0]["listed_cut"] = True
        self.assertEqual(self.ended(docs)[0], {}, "not every item was read")
        for intake in ([{"id": ITEM_ID, "key": None}], None):          # None: Linear
            docs = self.docs(["Something else"])
            docs["plane"]["projects"][0]["unlisted"] = intake
            self.assertEqual(self.ended(docs)[0], {}, "a person put it in the intake, or the broker does not say")
        closed = self.docs(["Something else"])
        closed["plane"]["projects"][0]["listed_cut"] = True
        closed["plane"]["keep"] = True
        closed["plane"]["projects"][0]["keep"] = {"closed": [{"id": ITEM_ID, "ref": "OPS-12", "group": "cancelled", "updated_at": "2026-11-27T00:00:00Z"}]}
        self.assertEqual(self.ended(closed)[0], {key: "OPS-12"})

    def test_a_tick_that_could_not_tell_says_so(self):
        """None, not {}: the doctor then keeps how long the ticket has been closed (`filed_again`)."""
        with mock.patch.object(planner._Planner, "ended_found", lambda _p: None):
            self.assertIsNone(self.ended(self.docs(["Something else"]))[0])
        p = object.__new__(planner._Planner)
        with mock.patch.object(stillfound.StillFound, "doctor_reading", lambda _p: None):
            self.assertIsNone(p.ended_found())

    def test_what_the_doctor_files_again_is_filed_though_the_backlog_was_cut(self):
        """The tick tells the doctor its ticket ended (`ended_found`): the filing must know it by the same lists."""
        again = schedroute.entry("Upload page drops files over 2 GB", "Big uploads fail.", "app", "Funnel doctor", "agents", NOW - timedelta(days=2))
        cut = self.docs(["Something else"], more=True)
        unknown = self.docs(["Something else"], more=True)
        unknown["plane"]["projects"][0]["listed_cut"] = True
        for docs, filed in ((cut, 1), (unknown, 0)):
            line = trackeritems.item(again["identity"], "OPS", again["title"], again["text"], again["labels"])
            self.gh.state_issue("Tracker", 9, [fx.comment(trackeritems.comment("plane", "schedule:funnel-doctor", fx.TICK_RUN, line, "n"), user=ACTIONS_BOT, at=fx.ago(days=2))])
            self.gh.state_issue(schedroute.FINDINGS_TITLE, 10, [
                fx.comment(schedroute.finding_line(again["identity"], "plane", ITEM_ID, "OPS-12", fx.TICK_RUN), user=ACTIONS_BOT, at=fx.ago(days=2))])
            self.record([self.entry()])
            self.assertEqual(len(self.filed(self.plan(docs))), filed)

    def test_a_later_days_key_that_was_never_filed_reads_the_ticket_that_was(self):
        later = f"{self.entry()['identity'].rsplit('/', 1)[0]}/20261126"
        self.assertEqual(self.ended(self.docs(["Something else"]), key=later)[0], {later: "OPS-12"})
        self.assertEqual(self.ended(self.backlog(), key=later)[0], {})

    def copied(self, *copies, **more):
        p, _key = self.ticked(self.backlog(more.pop("group", "backlog")), copies=copies, **more)
        return [a for a in p["actions"] if a.get("how") == "finding"], p

    def test_what_another_open_item_holds_comes_back_when_that_ends(self):
        docs = self.backlog()
        docs["plane"]["projects"][0]["backlog"].append({"id": "bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee", "sequence_id": 13, "name": "Fix the start line", "labels": [],
                                                        "key": "unstick/app/40/follow2", "state": {"group": "backlog"}})
        p, _key = self.ticked(docs, copies=((40, "closed", 90),))
        self.assertEqual([a for a in p["actions"] if a.get("how") == "finding"], [])
        docs = self.docs(["Fix the start line"])
        docs["plane"]["projects"][0]["backlog"][0]["key"] = "unstick/app/40"
        self.assertEqual(self.ended(docs, copies=((40, "closed", 90),))[0], {})

    def test_what_replaced_its_replacement_holds_it_too(self):
        docs = self.docs(["Fix the start line"])
        docs["plane"]["projects"][0]["backlog"][0]["key"] = "unstick/app/77"
        self.assertEqual(len(self.ended(docs, copies=((40, "closed", 90),))[0]), 1)
        key = self.entry()["identity"]
        for text, left in ((f"Smaller.\n\nWhat it was first filed for is still checked: {key}", 0), ("Another.", 1)):
            with mock.patch.object(trackeritems, "lines", return_value=[{"key": "unstick/app/77", "kind": "plane", "source": "x", "run": 1, "at": NOW - timedelta(days=1),
                                                                        "item": {"key": "unstick/app/77", "text": text}}]):
                self.assertEqual(len(self.ended(docs, copies=((40, "closed", 90),))[0]), left)
        filed = [{"key": "unstick/app/40", "kind": "plane", "source": "x", "run": 1, "at": NOW - timedelta(days=1), "item": {"key": "unstick/app/40", "title": "Fix", "text": "Smaller."}}]
        real = trackeritems.lines
        with mock.patch.object(trackeritems, "lines", lambda comments, author: real(comments, author) + filed):
            for cut, made in ((False, 1), (True, 0)):
                docs = self.backlog()
                docs["plane"]["projects"][0]["listed_cut"] = cut
                p, _key = self.ticked(docs, copies=((40, "closed", 90),))
                self.assertEqual(len([a for a in p["actions"] if a.get("how") == "finding"]), made, "its replacement may be among those left out")
        docs = self.docs(["Something else"])
        docs["plane"]["projects"][0]["unlisted"] = [{"id": "bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee", "key": "unstick/app/40"}]
        self.assertEqual(self.ended(docs, copies=((40, "closed", 90),))[0], {}, "in the intake, or handed over: open")

    def test_the_new_copy_says_what_the_ticket_was_narrowed_to(self):
        text = unstick.comment(("app", 40), "blocked", "drop", False, "issue", 0, "a" * 32, fx.TICK_RUN,
                               {"why": "x", "done_when": "Its start test passes.", "title": "Fix the start line", "home": "OPS-12"}, None)
        lines = unstick.lines([fx.comment(text, user=ACTIONS_BOT, at=fx.ago(hours=4), id=1)], ACTIONS_BOT)
        with mock.patch.object(planner._Planner, "unstick_ok", lambda _p: lines):
            (made,), _p = self.copied((40, "closed", 3))
        self.assertIn("VECTOR narrowed it: Fix the start line. Done when: Its start test passes.", made["body"])

    def test_one_never_filed_is_filed_unless_it_is_older_than_what_is_kept(self):
        p = planner._Planner.__new__(planner._Planner)
        p.now, p.docs, p.tracker_lines, p.unlisted, p.open_issues = NOW, {}, [], set(), {}
        p.doctor_reading = lambda: {}
        keys = {days: schedroute.identity(FP, NOW - timedelta(days=days)) for days in (0, 3, 40)}
        for days, said in ((0, 0), (3, 1), (40, 0)):
            p.found_items = lambda: [{"key": keys[days], "item": "", "ref": "", "kind": "", "group": "", "severity": "slow", "copies": []}]
            self.assertEqual(len(p.ended_found()), said, days)

    def test_three_alerts_do_not_keep_a_slow_one_waiting_for_ever(self):
        for minute in range(0, 30, 10):
            p = planner._Planner.__new__(planner._Planner)
            p.now, p.unlisted, p.open_issues, asked = NOW + timedelta(minutes=minute), set(), {}, []
            p.found_items = lambda: [{"key": f"k{n}", "item": f"i{n}", "ref": f"OPS-{n}", "kind": "plane", "group": "backlog", "severity": "slow" if n == 9 else "block",
                                      "copies": [{"repo": "app", "issue": n}]} for n in range(3, 10)]
            p.tracker_lines, p.follow_ups, p.named_issue = [], set, lambda repo, number: asked.append(number)
            p.copy_again("plane")
            self.assertEqual(len(asked), 3)
        # over a day of turns the slow one is read too
        seen = set()
        for tick in range(144):
            p.now, asked = NOW + timedelta(minutes=10 * tick), []
            p.named_issue = lambda repo, number: asked.append(number)
            p.copy_again("plane")
            seen |= set(asked)
        self.assertIn(9, seen)

    def test_an_item_still_in_the_backlog_gets_a_new_copy_once_its_last_was_closed(self):
        (made,), p = self.copied((40, "closed", 3))
        self.assertIn("## Filed again\n\nIts ticket app#40 was closed while the problem is still there.", made["body"])
        self.assertEqual(p["ended_findings"], {}, "its item goes on: no second item")
        self.assertEqual(len(self.copied((40, "closed", 25), severity="slow", days=20)[0]), 1, "an old item too")
        for copies, more in ((((40, "open", 0),), {}), (((40, "closed", 1),), {}), (((40, "closed", 23),), {"severity": "slow"}),
                             (((40, "closed", 90), (41, "closed", 20)), {}), (((40, "closed", 90),), {"group": "started"})):
            with self.subTest(copies=copies, more=more):
                self.assertEqual(self.copied(*copies, **more)[0], [])
        self.assertEqual(len(self.copied((40, "closed", 90), (41, "closed", 25))[0]), 1, "a day after its second")


class FiledAgain(unittest.TestCase):
    def setUp(self):
        self.finding = doctor.Finding("outage:lab/helper", "outage", "block", "`lab/helper` is down", "It is down.", ["It is down."], "ticket", "lab")
        self.gh = SimpleNamespace(issue=lambda org, repo, number: self.issue)
        self.cfg = SimpleNamespace(org="acme")
        self.issue = {"state": "closed", "closed_by": {"login": "ghosts[bot]", "type": "Bot"}}

    def ask(self, held, at, ended=None, finding=None):
        entry = {}
        ticket = str(held.get("ticket") or "")
        tracked = ticket.removeprefix("tracker:") if ticket.startswith("tracker:") else ""
        said = schedule.filed_again(self.gh, self.cfg, None, finding or self.finding, held, tracked, {KEY: "OPS-12 (lab#1640)"} if ended is None else ended, entry, at)
        return said, entry

    def test_two_hours_after_it_was_seen_closed_then_a_day_more_each_time(self):
        held = {"ticket": f"tracker:{KEY}"}
        said, entry = self.ask(held, NOW)
        self.assertEqual((said, entry), ("", {"ended_seen": "2026-11-27T20:00:00Z"} if NOW.hour == 20 else {"ended_seen": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}))
        self.assertEqual(self.ask({**held, **entry}, NOW + timedelta(hours=1))[0], "")
        said, _entry = self.ask({**held, **entry}, NOW + timedelta(hours=2))
        self.assertEqual(said, "OPS-12 (lab#1640)")
        again = {**held, **entry, "again": 2}
        self.assertEqual(self.ask(again, NOW + timedelta(hours=47)), ("", {"again": 2, "ended_seen": entry["ended_seen"]}))
        self.assertTrue(self.ask(again, NOW + timedelta(hours=48))[0])

    def test_one_closed_on_the_day_it_was_filed_waits_from_then(self):
        today = schedroute.identity(FP, NOW)
        held = {"ticket": f"tracker:{today}"}
        said, entry = self.ask(held, NOW, ended={today: "OPS-12"})
        self.assertEqual((said, entry), ("", {"ended_seen": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}))
        said, later = self.ask({**held, **entry}, NOW + timedelta(minutes=30), ended={today: "OPS-12"})
        self.assertEqual((said, later), ("", entry))
        self.assertEqual(self.ask({**held, **entry}, NOW + timedelta(days=1), ended={today: "OPS-12"})[0], "OPS-12")

    def test_a_list_that_was_not_read_starts_no_clock_again(self):
        held = {"ticket": f"tracker:{KEY}", "ended_seen": "2026-11-20T01:00:00Z", "again": 1}
        entry = {}
        self.assertEqual(schedule.filed_again(self.gh, self.cfg, None, self.finding, held, KEY, None, entry, NOW), "")
        self.assertEqual(entry, {"ended_seen": "2026-11-20T01:00:00Z", "again": 1})
        self.assertEqual(self.ask({**held, "ended_seen": "nonsense", "again": "two"}, NOW)[0], "", "a broken entry begins anew, and stops nothing")

    def test_how_often_is_kept_while_the_check_passes(self):
        key, at = self.finding.key, "2026-11-27T10:00:00Z"
        old = {"findings": {key: {"ticket": f"tracker:{KEY}", "action": "ticket", "check": "outage", "fingerprint": self.finding.fingerprint, "again": 3, "last_seen": at}}}
        gone = {"findings": {}}
        doctor.track_clearing(old, gone, [], set(), NOW)
        self.assertEqual(gone["clearing"][key]["again"], 3)
        back, _changes = doctor.update_state(gone, [self.finding], NOW)
        doctor.track_clearing(gone, back, [self.finding], set(), NOW)
        self.assertEqual((back["findings"][key]["ticket"], back["findings"][key]["again"]), (f"tracker:{KEY}", 3))

    def test_not_one_that_is_open_or_less_than_an_alert_or_a_persons(self):
        held = {"ticket": f"tracker:{KEY}", "ended_seen": (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        self.assertTrue(self.ask(held, NOW)[0])
        self.assertEqual(self.ask(held, NOW, ended={})[0], "")
        self.assertEqual(self.ask(held, NOW, finding=replace(self.finding, check="same_family"))[0], "", "a notice of what is past")
        self.assertEqual(self.ask(held, NOW, finding=replace(self.finding, severity="info"))[0], "")
        self.assertTrue(self.ask(held, NOW, finding=replace(self.finding, severity="slow"))[0])
        self.assertEqual(self.ask({**held, "ended_seen": (NOW - timedelta(hours=23)).strftime("%Y-%m-%dT%H:%M:%SZ")}, NOW, finding=replace(self.finding, severity="slow"))[0], "", "a day, below an alert")
        today = f"finding/{FP}/{NOW.strftime('%Y%m%d')}"
        self.assertEqual(self.ask({**held, "ticket": f"tracker:{today}"}, NOW, ended={today: "OPS-12"})[0], "", "its key of today is taken")
        plain = {**held, "ticket": "acme/lab#7"}
        self.assertTrue(self.ask(plain, NOW)[0])
        self.issue = {"state": "closed", "closed_by": {"login": "someone", "type": "User"}}
        self.assertEqual(self.ask(plain, NOW)[0], "")
        self.issue = {"state": "open"}
        self.assertEqual(self.ask(plain, NOW)[0], "")


class ThePlan(CopilotNoticePlanner):
    """The doctor's own plan step, with one block finding whose ticket a drop closed."""

    def test_it_is_in_the_plan_with_the_old_tickets_name(self):
        finding = doctor.Finding("outage:lab/helper", "outage", "block", "`lab/helper` is down", "It is down.", ["It is down."], "ticket", "agents", {"down": 1},
                                 "It is down.\n\n## Done when\n\nThe workload is available again.")
        held = {"ticket": "bromigos/control#7", "fingerprint": finding.fingerprint, "first_seen": "2026-12-19T01:53:00Z", "severity": "block", "action": "ticket",
                "title": finding.title, "check": "outage", "repo": "agents", "ended_seen": "2026-12-20T09:00:00Z"}
        saved = {"schema": 1, "updated_at": "2026-12-20T11:00:00Z", "findings": {finding.key: held}}
        view = lambda github, state, lab: ([finding], [], {"schema": 1, "findings": {finding.key: dict(held)}}, {"new": [], "changed": [], "cleared": []})
        with mock.patch.object(schedule, "doctor_view", view), mock.patch.object(schedule, "filed_again", return_value="control#7"):
            plan = self.plan("bromigos", "agents", "2026-12-20", None, state=saved)
        (ticket,) = plan["tickets"]
        self.assertIn("## Filed again\n\nIts ticket control#7 was closed while the problem is still there. The doctor has found it since 2026-12-19T01:53", ticket["body"])
        self.assertNotIn("again", plan["state"]["findings"][finding.key], "counted when it is filed, by the file job")


# The classes these are built on run in their own files; here only what is new.
for _made, _base in ((Drops, Planned), (Ended, ThePlanner), (ThePlan, CopilotNoticePlanner)):
    for _name in [n for n in dir(_base) if n.startswith("test_")]:
        setattr(_made, _name, None)
del Planned, ThePlanner, CopilotNoticePlanner


if __name__ == "__main__":
    unittest.main()
