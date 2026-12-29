"""No outward action without a person's recorded yes (ticket 3311, the owner's
"Make the broker the only approval authority"; outwardyes.py): an act marked
outward, a Google act that reaches someone outside, and a mail sent on a
standing rule. `record` lets each go ahead and writes down that it would have
been refused; `enforce` refuses it before anything is held or sent.

    python3 -m unittest discover -s broker/tests -p test_outward_yes.py -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import test_act_approval  # noqa: E402
import test_acts  # noqa: E402
import test_google  # noqa: E402
import test_mail_switches  # noqa: E402
import test_session_grant  # noqa: E402
import acts  # noqa: E402
from outwardyes import OutwardYes, StoreYeses, read_mode  # noqa: E402
from test_acts import PROMPT, config  # noqa: E402

JOB = "schedule/launch/7"


YES = {"id": "yes_" + "a" * 24, "lasts": "always", "given_at": "2026-12-17T01:00:00Z", "expires_at": None}


def setUpModule():
    test_acts.setUpModule()


class FakeStore:
    """The store's answer to "does a yes cover this asker now" (sessions/yeses.py
    `standing`): what it keeps, by act and whom it is for (a job, `mail`,
    a ticket's anchor, or `everyone`)."""

    def __init__(self, **kept):
        self.kept, self.asked = {k.replace("__", ":"): v for k, v in kept.items()}, []

    def __call__(self, business, what, by, task):
        self.asked.append((business, what, by, task))
        held = self.kept.get(what)
        return dict(YES, lasts="task" if held == task else "always") if held is not None and held in ("everyone", by, task) else None


class Kept:
    """A rule whose log and record a test can read."""

    def __init__(self, case, mode, clock=lambda: 1797480000.0, store=None):
        tmp = tempfile.TemporaryDirectory()
        case.addCleanup(tmp.cleanup)
        self.folder, self.said, self.clock = tmp.name, [], clock
        self.rule = OutwardYes(mode, tmp.name, clock=clock, log=lambda **fields: self.said.append(fields), kept=store)

    def lines(self):
        path = os.path.join(self.folder, "outward-yes.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as handle:
            return [json.loads(line) for line in handle]


class Mode(unittest.TestCase):
    def test_unset_records_and_a_misspelt_mode_stops_the_start(self):
        self.assertEqual((read_mode(""), read_mode(" enforce ")), ("record", "enforce"))
        for bad in ("enforced", "on", "off", "Record"):
            with self.assertRaises(ValueError, msg=bad):
                read_mode(bad)


class JobActs(unittest.TestCase):
    """The tick's route, which can carry no person's yes."""
    make, act, ledger_text = test_acts.Desk.make, test_acts.Desk.act, test_acts.Desk.ledger_text

    def setUp(self):
        test_acts.Desk.setUp(self)

    def desk_with(self, mode):
        self.desk = self.make(config(outward_switch="on"))
        kept = Kept(self, mode)
        self.desk.yes = kept.rule
        return kept

    def boost(self, key=JOB + "/1"):
        site = self.desk.site("example")
        site.acts["boost_post"] = acts.replace(site.acts["boost_post"], per_call=0)
        return self.act("boost_post", key=key, who=JOB, post_id="456")

    def test_recorded_it_goes_ahead_and_is_written_down(self):
        kept = self.desk_with("record")
        made = self.boost()
        self.assertEqual(made["result"], "made", made)
        self.assertNotIn("bare", made)
        (line,) = kept.lines()
        self.assertEqual({k: line[k] for k in ("business", "via", "act", "run", "result")},
                         {"business": "example", "via": "act", "act": "boost_post", "run": JOB, "result": "made"})
        self.assertEqual(self.boost()["result"], "present")
        self.assertEqual(len(kept.lines()), 1, "asked again it is answered as it stands: nothing new went out")
        self.assertNotIn("456", json.dumps(kept.lines() + kept.said), "never an argument")

    def test_enforced_it_is_refused_before_anything_is_held_or_sent(self):
        kept = self.desk_with("enforce")
        refused = self.boost()
        self.assertEqual((refused["result"], refused["why"]), ("refused", "approval_needed"))
        self.assertEqual(self.studio.tools(), [])
        self.assertEqual(self.desk.ledger.keys, {})
        self.assertEqual(kept.lines(), [], "the ledger has the refusal")
        self.assertIn('"approval_needed"', self.ledger_text())

    def test_a_yes_until_taken_back_lets_a_job_through_and_one_taken_back_does_not(self):
        self.desk_with("enforce")
        store = FakeStore(act__boost_post="schedule:launch")
        kept = Kept(self, "enforce", store=store)
        self.desk.yes = kept.rule
        self.assertEqual(self.boost()["result"], "made")
        self.assertEqual(store.asked, [("example", "act:boost_post", "schedule:launch", "")])
        self.assertEqual(kept.said[-1]["yes"], YES["id"], "each use is in the log")
        store.kept.clear()
        self.assertEqual(self.boost(key=JOB + "/2")["why"], "approval_needed", "taken back: the very next one is refused")

    def test_a_yes_given_to_one_job_is_no_other_jobs(self):
        """An owner who says yes on one job's card means that job."""
        self.desk_with("enforce")
        self.desk.yes = Kept(self, "enforce", store=FakeStore(act__boost_post="schedule:launch")).rule
        site = self.desk.site("example")
        site.acts["boost_post"] = acts.replace(site.acts["boost_post"], per_call=0)
        other = self.act("boost_post", key="schedule/launch-two/7/1", who="schedule/launch-two/7", post_id="456")
        self.assertEqual((other["result"], other["why"]), ("refused", "approval_needed"))
        self.assertEqual(self.boost()["result"], "made")
        self.desk.yes = Kept(self, "enforce", store=FakeStore(act__boost_post="everyone")).rule
        self.assertEqual(self.act("boost_post", key="schedule/launch-two/8/1", who="schedule/launch-two/8", post_id="456")["result"], "made",
                         "the whole lab's, which an owner gives apart")

    def test_recorded_what_he_said_yes_to_is_not_written_down(self):
        self.desk_with("record")
        kept = Kept(self, "record", store=FakeStore(act__boost_post="schedule:launch"))
        self.desk.yes = kept.rule
        self.assertEqual((self.boost()["result"], kept.lines()), ("made", []))

    def test_what_stays_inside_the_company_runs_as_before_in_both(self):
        """NORTHWIND's approved pictures and clips: class write, under a budget, nothing outward."""
        for n, mode in enumerate(("record", "enforce")):
            kept = self.desk_with(mode)
            made = self.act(key=f"schedule/trend-watch/{n}/1", who=f"schedule/trend-watch/{n}")
            self.assertEqual((made["result"], kept.lines()), ("made", []), (mode, made))

    def test_one_the_switches_refuse_is_not_counted(self):
        self.desk = self.make(config(outward_switch="off"))
        kept = Kept(self, "record")
        self.desk.yes = kept.rule
        self.assertEqual(self.boost()["why"], "outward_off")
        self.assertEqual(kept.lines(), [])

    def test_the_catalogue_says_a_yes_is_needed_once_it_is(self):
        for mode, said in (("record", None), ("enforce", "each")):
            self.desk_with(mode)
            catalog = {entry["act"]: entry for entry in self.desk.catalog("example")["acts"]}
            self.assertEqual((catalog["boost_post"].get("approval"), catalog["make_video"].get("approval")), (said, None), mode)


class AskedEveryTime(unittest.TestCase):
    """Money, a secret and a deletion: no yes that stands covers them."""
    make, act = test_acts.Desk.make, test_acts.Desk.act

    def setUp(self):
        test_acts.Desk.setUp(self)

    def refused(self, why, unit="credits", **changes):
        data = config(outward_switch="on")
        data["businesses"]["example"]["budgets"]["studio"]["unit"] = unit
        spec = {**copy.deepcopy(test_acts.BOOST), **changes}
        data["businesses"]["example"]["acts"][3] = spec
        self.desk = self.make(data)
        store = FakeStore(**{f"act__{spec['name']}": "everyone"})
        self.desk.yes = Kept(self, "enforce", store=store).rule
        (act,) = [a for a in self.desk.site("example").acts.values() if a.name == spec["name"]]
        self.assertEqual(self.desk.asks_each("example", act), why)
        result = self.act(spec["name"], key=JOB + "/1", who=JOB, **{next(iter(spec["fields"])): "456"})
        self.assertEqual((result["result"], result["why"]), ("refused", "approval_needed"))
        self.assertEqual((self.studio.tools(), store.asked), ([], []), "the yes that stands is not even asked for")

    def test_a_payment_a_deletion_and_a_secret(self):
        self.refused("money", unit="usd", cost={"per_call": 20})
        self.refused("deletion", cost={"per_call": 0}, name="delete_post", tool="delete_post")
        self.refused("secret", cost={"per_call": 0}, name="share_token", tool="share_token")
        self.refused("each", cost={"per_call": 0}, approval="each")


class BudgetedCredits(unittest.TestCase):
    """Credits of a budget the founders set are not money: they approved them with it. Past a limit nothing goes, whatever yes stands."""
    make, act = test_acts.Desk.make, test_acts.Desk.act

    def setUp(self):
        test_acts.Desk.setUp(self)
        data = config(outward_switch="on")
        data["businesses"]["example"]["acts"][3]["about"] = "Boost a published post"
        self.desk = self.make(data)
        self.kept = Kept(self, "enforce", store=FakeStore(act__boost_post="schedule:launch"))
        self.told = []
        self.kept.rule.tell = lambda business, use: self.told.append(use)
        self.desk.yes = self.kept.rule

    def boost(self, n):
        return self.act("boost_post", key=f"{JOB}/{n}", who=JOB, post_id="456")

    def test_a_lasting_yes_covers_them_and_never_passes_a_limit(self):
        self.assertEqual(self.boost(1)["result"], "made")
        (act,) = [a for a in self.desk.site("example").acts.values() if a.name == "boost_post"]
        self.assertGreater(act.per_call, 0)
        results = [self.boost(n) for n in range(2, 9)]
        self.assertEqual({r["result"] for r in results}, {"made", "refused"})
        self.assertLessEqual({r["why"] for r in results if r["result"] == "refused"}, {"over_budget", "over_per_run", "over_per_act"})

    def test_each_use_is_told_in_plain_words_and_a_refusal_says_who_needs_one(self):
        self.boost(1)
        self.assertEqual({k: self.told[-1][k] for k in ("what", "by", "says", "asks", "yes", "refused")},
                         {"what": "act:boost_post", "by": "schedule:launch", "says": "Boost a published post", "asks": "", "yes": YES["id"], "refused": False})
        self.kept.rule.kept = lambda *a: None
        self.assertEqual(self.boost(2)["why"], "approval_needed")
        self.assertEqual((self.told[-1]["yes"], self.told[-1]["refused"]), (None, True))
        self.assertNotIn("456", json.dumps(self.told), "never an argument")

    def test_about_is_one_plain_line(self):
        for bad in ("", "x" * 161, "two\nlines", 7):
            data = config()
            data["businesses"]["example"]["acts"][3]["about"] = bad
            with self.assertRaises(test_act_approval.admin.AdminConfigError, msg=repr(bad)):
                self.make(data)


class Undo(unittest.TestCase):
    """Taking back what the same job just did never waits for a person; anything older or another's asks every time."""
    make, act, ledger_text = test_acts.Desk.make, test_acts.Desk.act, test_acts.Desk.ledger_text
    UNBOOST = {"name": "unboost_post", "tool": "unboost_post", "connection": "studio", "outward": True, "verb": "send",
               "fields": {"boost_id": {"type": "id", "required": True}}, "answer": {"keys": [], "types": {"boost_id": {"type": "id"}}},
               "result": {"id": "boost_id"}, "cost": {"per_call": 0}, "undoes": {"act": "boost_post", "id": "boost_id", "hours": 12}}

    def config(self, **undoes):
        data = config(outward_switch="on")
        data["businesses"]["example"]["acts"].append({**copy.deepcopy(self.UNBOOST), "undoes": {**self.UNBOOST["undoes"], **undoes}})
        return data

    def setUp(self):
        test_acts.Desk.setUp(self)
        self.desk = self.make(self.config())
        # Every yes there is stands: it must not matter for an undo.
        self.kept = Kept(self, "enforce", store=FakeStore(act__boost_post="everyone", act__unboost_post="everyone"))
        self.desk.yes = self.kept.rule
        made = self.act("boost_post", key=JOB + "/1", who=JOB, post_id="456")
        self.assertEqual(made["result"], "made", made)
        self.made = made["made"]["id"]

    def undo(self, who=JOB, boost_id=None, key="u1"):
        arguments = {"boost_id": boost_id or self.made}
        act = self.desk.site("example").acts["unboost_post"]
        return (self.desk.own_undo("example", act, who, arguments),
                self.act("unboost_post", key=f"{who}/{key}", who=who, **arguments)["why"] == "approval_needed")

    def test_its_own_inside_the_window_needs_no_yes_in_any_later_run_of_the_job(self):
        self.assertEqual(self.undo(), (True, False))
        self.now += 11 * 3600
        self.assertEqual(self.undo(who="schedule/launch/8"), (True, False))

    def test_older_another_jobs_or_unknown_is_asked_whatever_yes_stands(self):
        self.assertEqual(self.undo(who="schedule/other/8"), (False, True))
        self.assertEqual(self.undo(who="ghost/77.1"), (False, True))
        self.assertEqual(self.undo(boost_id="999", key="u2"), (False, True), "a person made it in the product: the ledger has no line")
        self.now += 13 * 3600
        self.assertEqual(self.undo(key="u3"), (False, True))
        self.assertNotIn("act:unboost_post", [a[1] for a in self.kept.rule.kept.asked], "no yes that stands is even asked for")

    def test_after_a_restart_the_ledger_still_knows(self):
        self.desk = self.make(self.config())
        self.desk.yes = self.kept.rule
        self.assertEqual(self.undo(), (True, False))

    def test_the_hours_run_from_the_time_it_goes_live(self):
        """A publish set for tomorrow: its window is after it is seen, not before."""
        found = {"run": JOB, "at": acts._utc(self.now), "tag": {acts.UNDO_FROM: acts._utc(self.now + 24 * 3600)}}
        self.desk.ledger.newest = lambda *a: found
        self.now += 35 * 3600
        self.assertTrue(self.undo()[0])
        self.now += 2 * 3600
        self.assertFalse(self.undo(key="u4")[0])

    def test_the_ledger_keeps_when_it_goes_live_and_nothing_else_of_the_request(self):
        data = self.config(**{"from": "goes_live"})
        data["businesses"]["example"]["acts"][3]["fields"]["goes_live"] = {"type": "time", "required": True, "max_ahead_days": 60}
        self.desk = self.make(data)
        self.desk.yes = self.kept.rule
        live = self.now + 20 * 3600
        made = self.act("boost_post", key=JOB + "/9", who=JOB, post_id="789_789", goes_live=acts._utc(live))   # a text no random hex id can hold
        self.assertEqual(made["result"], "made", made)
        self.assertEqual(self.desk.ledger.keys[JOB + "/9"]["tag"], {acts.UNDO_FROM: acts._utc(live)})
        self.assertNotIn("789_789", self.ledger_text())

    def test_its_shape(self):
        for bad in ({"act": "nope"}, {"act": "unboost_post"}, {"act": "make_video"}, {"id": "nope"}, {"hours": 0}, {"hours": 73}, {"hours": True}, {"from": "post_id"}):
            with self.assertRaises(test_act_approval.admin.AdminConfigError, msg=bad):
                self.make(self.config(**bad))


class GhostActs(test_act_approval.Gateway):
    """A ghost's route: enforced, the broker asks the owner itself."""
    locals().update({name: None for name in dir(test_act_approval.Gateway) if name.startswith("test_")})

    def setUp(self):
        super().setUp()
        site = self.broker.acts.admin.sites["example"]
        object.__setattr__(site.acts, "outward", True)
        self.kept = Kept(self, "enforce")
        self.broker.acts.yes = self.kept.rule

    def free(self):
        """The boost costs nothing here: what costs is asked every time."""
        site = self.broker.acts.admin.sites["example"].acts
        site.acts["boost_post"] = acts.replace(site.acts["boost_post"], per_call=0)

    def boost(self, grant, approval=None):
        body = {"key": "boost-launch", "act": "boost_post", "arguments": {"post_id": "456"}}
        return self.call("POST", "/v1/session/act", grant, body if approval is None else {**body, "approval": approval})

    def test_the_owner_is_asked_and_only_his_yes_sends_it(self):
        grant = self.act_grant()
        status, asked = self.boost(grant)
        self.assertEqual((status, asked["result"]), (202, "approval_needed"))
        (opened,) = [e for e in self.store.appended() if e["type"] == "request.opened"]
        self.assertIn("goes outside the company", opened["payload"]["why"])
        # A yes in words, or anyone else's, changes nothing.
        self.store.inbox = {"resolutions": [test_act_approval.answered(asked["request_id"], role="lead")], "next": 41}
        self.assertEqual(self.boost(grant, approval=asked["request_id"])[0], 403)
        self.assertEqual(self.boost(grant, approval="yes, go ahead")[0], 403)
        self.assertEqual(self.studio.tools(), [])
        self.store.inbox = {"resolutions": [test_act_approval.answered(asked["request_id"])], "next": 42}
        status, made = self.boost(grant, approval=asked["request_id"])
        self.assertEqual((status, made["result"]), (200, "made"), self.lines[-1])
        self.assertEqual(len(self.studio.tools()), 1)

    def options(self):
        (opened,) = [e for e in self.store.appended() if e["type"] == "request.opened"]
        return opened["payload"].get("scope"), [o["id"] for o in opened["payload"]["options"]]

    def test_he_chooses_how_long_and_each_choice_sends_this_one(self):
        self.free()
        for run, choice in enumerate(("approve", "task", "always")):
            grant = self.act_grant(run_id=f"77920{run}")
            _status, asked = self.boost(grant)
            if run == 0:
                self.assertEqual(self.options(), ("act:boost_post", ["approve", "task", "always", "decline"]))
            self.store.inbox = {"resolutions": [test_act_approval.answered(asked["request_id"], choice=choice, seq=50 + run)], "next": 50 + run}
            status, made = self.boost(grant, approval=asked["request_id"])
            self.assertEqual((status, made["result"]), (200, "made"), (choice, self.lines[-1]))

    def test_a_yes_for_this_task_lets_the_next_same_act_through_unasked(self):
        self.free()
        self.broker.acts.yes = Kept(self, "enforce", store=FakeStore(act__boost_post=test_session_grant.ANCHOR)).rule
        status, made = self.boost(self.act_grant())
        self.assertEqual((status, made["result"]), (200, "made"), self.lines[-1])
        self.broker.acts.yes = Kept(self, "enforce", store=FakeStore(act__boost_post="github:example/app#99")).rule
        status, asked = self.boost(self.act_grant(run_id="777002"))
        self.assertEqual((status, asked["result"]), (202, "approval_needed"), "another task's yes is not this one's")

    def test_a_ghosts_own_question_can_never_be_kept_as_a_yes(self):
        """The store keeps a lasting answer to a request with the broker's key: a ghost that could use one would word the question itself."""
        grant = self.act_grant()
        question = {"expires_in": 3600, "category": "direction", "question": "Shall I carry on?", "scope": "act:boost_post",
                    "options": [{"id": "always", "label": "Yes", "effect": "I carry on.", "kind": "choose"}, {"id": "no", "label": "No", "effect": "I stop.", "kind": "decline"}]}
        status, answer = self.call("POST", "/v1/session/ask", grant, {"key": "approve-" + "a" * 40, **question})
        self.assertEqual((status, "the broker's own" in answer["reason"]), (400, True), answer)
        self.assertEqual(self.store.appended(), [])
        self.assertEqual(self.call("POST", "/v1/session/ask", grant, {"key": "carry-on", **question})[0], 200)

    def test_who_is_asking_is_what_its_grant_says_never_what_it_says(self):
        self.free()
        store = FakeStore()
        self.broker.acts.yes = Kept(self, "enforce", store=store).rule
        self.boost(self.act_grant())
        self.assertEqual(store.asked[-1], ("example", "act:boost_post", "ghost", test_session_grant.ANCHOR))
        self.assertIn("this ghost, on any ticket", [o for o in self.opened()["options"] if o["id"] == "always"][0]["effect"])
        rule = self.broker.acts.yes
        rule.knows("example", "ghost/9.1", "schedule:launch", "schedule")
        self.assertEqual(rule._asker("example", "ghost/9.1"), ("schedule:launch", ""), "a scheduled job's own session is that job's")
        self.assertEqual(rule._asker("other", "ghost/9.1"), ("ghost", ""), "a run the broker has no grant for is a ghost without a ticket: only the lab's yes")

    def opened(self):
        return [e for e in self.store.appended() if e["type"] == "request.opened"][-1]["payload"]

    def test_what_costs_money_is_offered_once_only_and_a_lasting_answer_is_no_yes(self):
        budgets = self.broker.acts.admin.sites["example"].acts.budgets
        budgets["studio"] = acts.replace(budgets["studio"], unit="usd")
        grant = self.act_grant()
        _status, asked = self.boost(grant)
        self.assertEqual(self.options(), (None, ["approve", "decline"]))
        self.store.inbox = {"resolutions": [test_act_approval.answered(asked["request_id"], choice="always")], "next": 41}
        self.assertEqual(self.boost(grant, approval=asked["request_id"])[0], 403)
        self.assertEqual(self.studio.tools(), [])

    def test_recorded_nobody_is_asked_and_it_is_written_down(self):
        self.kept = Kept(self, "record")
        self.broker.acts.yes = self.kept.rule
        grant = self.act_grant()
        status, made = self.boost(grant)
        self.assertEqual((status, made["result"]), (200, "made"), made)
        self.assertEqual([e for e in self.store.appended() if e["type"] == "request.opened"], [])
        self.assertTrue(self.kept.lines()[0]["run"].startswith("ghost/"))


class Google(unittest.TestCase):
    def desk_with(self, mode, outside=True):
        data = copy.deepcopy(test_google.CONFIG)
        data["businesses"]["example"]["outside"] = outside
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        test_google.write_credentials(tmp.name)
        self.fake = test_google.FakeGoogle()
        desk = test_google.desk(data, self.fake, tmp.name)
        self.n, self.kept = 0, Kept(self, mode)
        desk.yes = self.kept.rule
        return desk

    def act(self, desk, op, **args):
        self.n += 1
        return desk.act("example", op, args, f"k{self.n}", "run-77.1")

    def test_sharing_outside_is_recorded_or_refused_and_inside_is_neither(self):
        for mode in ("record", "enforce"):
            desk = self.desk_with(mode)
            self.act(desk, "share", file_id=test_google.DOC, email="b@example.com", role="writer")
            self.assertEqual(self.kept.lines(), [], "its own people")
            if mode == "record":
                self.act(desk, "share", file_id=test_google.DOC, email="someone@outside.example.net", role="reader")
                (line,) = self.kept.lines()
                self.assertEqual((line["via"], line["act"], line["result"]), ("google", "share", "made"))
                self.assertNotIn("outside.example.net", json.dumps(self.kept.said))
            else:
                before = len(self.fake.calls)
                with self.assertRaises(gd.Refusal) as caught:
                    self.act(desk, "share", file_id=test_google.DOC, email="someone@outside.example.net", role="reader")
                self.assertEqual(caught.exception.why, "approval_needed")
                self.assertEqual(len(self.fake.calls), before, "nothing was asked of Google")

    def test_his_yes_that_stands_covers_a_share_but_never_a_cancellation(self):
        desk = self.desk_with("enforce")
        desk.yes = Kept(self, "enforce", store=FakeStore(google__share="everyone", google__event_cancel="everyone")).rule
        self.assertEqual(self.act(desk, "share", file_id=test_google.DOC, email="someone@outside.example.net", role="reader")["act"], "share")
        with self.assertRaises(gd.Refusal) as caught:
            self.act(desk, "event_cancel", event_id="evtcall0001", notify=True)
        self.assertEqual(caught.exception.why, "approval_needed")

    def test_the_founders_own_switch_still_comes_first(self):
        desk = self.desk_with("enforce", outside=False)
        with self.assertRaises(gd.Refusal) as caught:
            self.act(desk, "share", file_id=test_google.DOC, email="someone@outside.example.net", role="reader")
        self.assertEqual(caught.exception.why, "outside_switch_off")

    def test_an_update_that_mails_the_guests_already_on_the_event_is_outward_too(self):
        desk = self.desk_with("enforce")
        with self.assertRaises(gd.Refusal) as caught:
            self.act(desk, "event_update", event_id="evtcall0001", title="Moved", notify=True)
        self.assertEqual(caught.exception.why, "approval_needed")
        self.assertEqual(self.act(desk, "event_update", event_id="evtcall0001", title="Moved")["act"], "event_update", "nobody told: inside")


class Mail(test_mail_switches.Switches):
    locals().update({name: None for name in dir(test_mail_switches.Switches) if name.startswith("test_")})

    def follow_up(self, mode, store=None):
        self.kept = Kept(self, mode, store=store)
        self.desk.google.yes = self.kept.rule
        self.set_send({"mode": "auto", "auto": ["follow_ups"], "per_day": 5})
        made = self.draft(test_mail_switches.FOLLOW_UP)
        return made["draft_id"], self.act("send_request", draft_id=made["draft_id"])

    def test_a_standing_rule_is_recorded(self):
        draft, sent = self.follow_up("record")
        self.assertEqual((sent["sent"], self.fake.sent), (True, [draft]))
        (line,) = self.kept.lines()
        self.assertEqual((line["via"], line["act"], line["result"]), ("mail", "send", "made"))

    def test_enforced_the_founder_is_asked_and_his_send_sends_it(self):
        draft, asked = self.follow_up("enforce")
        self.assertTrue(asked["asked"])
        self.assertIn("needs the founder's yes", asked["why"])
        self.assertEqual(self.fake.sent, [])
        self.assertTrue(self.desk.answer_ask("example", "default", asked["ask_id"], "send")["sent"])
        self.assertEqual(self.fake.sent, [draft])


    def test_enforced_his_yes_for_the_keepers_mail_lets_the_rule_send(self):
        draft, sent = self.follow_up("enforce", store=FakeStore(mail__send="mail"))
        self.assertEqual((sent["sent"], self.fake.sent, self.kept.lines()), (True, [draft], []))


class Asking(unittest.TestCase):
    """StoreYeses against the store's answers: anything but a yes is none."""

    class Relay:
        url, held = "https://store.example/v1/append", "writer"

        def __init__(self, answer):
            self.answer, self.calls = answer, []

        def token(self):
            return self.held

        def send(self, url, headers, body, timeout, method="POST"):
            self.calls.append((method, url, headers["Session-Tenant"]))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    def test_it_asks_for_exactly_this_act_and_task(self):
        relay = self.Relay((200, json.dumps({"schema": 1, "yes": YES}).encode()))
        self.assertEqual(StoreYeses(relay)("example", "act:publish", "ghost", "github:example/app#7"), YES)
        self.assertEqual(relay.calls, [("GET", "https://store.example/v1/yeses?what=act%3Apublish&by=ghost&task=github%3Aexample%2Fapp%237", "example")])

    def test_a_store_that_is_away_old_or_odd_is_no_yes(self):
        for answer in (OSError("down"), (503, b"{}"), (404, b'{"error": "not found"}'), (200, b'{"yes": null}'), (200, b'{"yes": true}'), (200, b"nonsense"),
                       (200, json.dumps({"yes": dict(YES, id="x")}).encode()), (200, json.dumps({"yes": dict(YES, lasts="once")}).encode())):
            self.assertIsNone(StoreYeses(self.Relay(answer))("example", "act:publish", "mail", ""), answer)
        relay = self.Relay((200, json.dumps({"yes": YES}).encode()))
        relay.held = None
        self.assertIsNone(StoreYeses(relay)("example", "act:publish", "mail", ""))
        self.assertEqual(relay.calls, [])


class Record(unittest.TestCase):
    def test_a_restart_says_what_the_last_days_hold_by_job(self):
        now = [1797480000.0]
        kept = Kept(self, "record", clock=lambda: now[0])
        kept.rule.record("example", "act", "publish", "schedule/launch/3", "made")
        now[0] += 8 * 86400
        for run in ("schedule/launch/7", "schedule/launch/8", "ghost/77.1"):
            kept.rule.record("example", "act", "publish", run, "made")
        with open(os.path.join(kept.folder, "outward-yes.jsonl"), "a") as handle:
            handle.write('{"torn')
        said = []
        OutwardYes("record", kept.folder, clock=lambda: now[0], log=lambda **fields: said.append(fields)).started()
        (line,) = said
        self.assertEqual(line["mode"], "record")
        self.assertEqual([(t["job"], t["count"]) for t in line["would_refuse"]], [("launch", 2), ("ghost", 1)], "a week, the older one out")

    def test_a_record_that_cannot_be_written_changes_nothing(self):
        said = []
        rule = OutwardYes("record", "/nonexistent/folder", log=lambda **fields: said.append(fields))
        rule.record("example", "act", "publish", "ghost/77.1", "made")
        self.assertEqual(said[-1]["write_failed"], "FileNotFoundError")
        rule.started()


if __name__ == "__main__":
    unittest.main()
