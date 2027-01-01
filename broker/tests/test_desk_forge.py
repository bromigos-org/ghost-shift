"""VECTOR's always-on desk's calls when the engine lives on the lab's forge
(deskcalls.py, deskstarter.py; docs/desk-always-on.md, "On the lab's forge").

Where the business's setting lists its control repository for both of the
desk's kinds, the two runs are the forge's: started with the broker's own id
alone, which the run asks about with its identity; the page is on the forge,
its anchor still the repository's id on GitHub; what the call left goes to a
run where the page is, also after the setting is taken back. Without the
setting nothing changes. The forge, GitHub, the store and the API server are
stand-ins. No network."""

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import deskcalls  # noqa: E402
import deskstarter  # noqa: E402
import forgestart  # noqa: E402
import test_broker  # noqa: E402
from test_broker import KEYS, REPO, REPO_ID, Source, jwks, sign  # noqa: E402
import test_desk_calls  # noqa: E402 - the module: its own tests run there, once
from test_desk_calls import PAGE, RECORDS, SETTINGS  # noqa: E402
from test_desk_service import JOIN, MEET, RID  # noqa: E402
from test_forge_identity import FORGE, configured, run  # noqa: E402

FILES = {"prepare": ".forgejo/workflows/desk-prepare.yml", "finish": ".forgejo/workflows/desk-finish.yml"}
HOME = "https://forge.example.invalid"
ON_THE_FORGE = {**PAGE, "anchor": "", "url": ""}


def setUpModule():
    if "github" not in KEYS:
        test_broker.setUpModule()


class Starts:
    """forgestart.ForgeStarter with its answers given; which kinds it may start is its own rule."""

    def __init__(self, kinds=("desk-prepare", "desk-finish")):
        self.kinds, self.started, self.answer = set(kinds), [], ("started", 61)

    def may(self, business, kind, repo):
        return (business, repo) == ("example", REPO) and kind in self.kinds

    def start(self, business, kind, repo, inputs):
        assert forgestart.ForgeStarter.checked(kind, inputs) == inputs, inputs
        if kind not in self.kinds:
            return "not_allowed", 0
        self.started.append((kind, inputs))
        return self.answer


class OnTheForge(test_desk_calls.DeskCalls):
    def setUp(self):
        super().setUp()
        if "forge" not in KEYS:
            KEYS["forge"] = test_broker.rsa.generate_private_key(public_exponent=65537, key_size=2048)
        forge = copy.deepcopy(FORGE)
        forge["repositories"] = [{"repository": REPO, "branch": "main", "routes": {"desk": list(FILES.values())}},
                                 {"repository": "example-forge/other", "branch": "main", "routes": {"desk": list(FILES.values())}}]
        self.broker.settings = broker.parse_config(json.dumps(configured(forge)))
        self.broker.forge_keys = {"example": broker.Jwks(Source(jwks(("forge-1", KEYS["forge"]))), 3600, 21600, 30, clock=lambda: self.mono,
                                                         log=lambda **f: self.lines.append(f))}
        self.forge = self.starter.forge = Starts()
        self.starter.keeps(self.broker.desk_calls)
        self.asked = 0

    def on_forge(self, route, body, file="prepare", repo=REPO, **changes):
        self.asked += 1
        path = FILES.get(file, file)
        token = sign(run(**{**dict(repository=repo, repository_owner=repo.split("/")[0], sub=f"repo:{repo}:ref:refs/heads/main", workflow_ref=f"{repo}/{path}@refs/heads/main",
                                   iat=self.now - 5, nbf=self.now - 5, exp=self.now + 3000 + self.asked, run_id="61"), **changes}), key="forge", kid="forge-1")
        return self.broker.handle("POST", f"/v1/desk/{route}", {"authorization": f"Bearer {token}"}, "192.0.2.40", json.dumps(body).encode())

    def hand_over(self, page=ON_THE_FORGE, **changes):
        return self.on_forge("prepared", {"schema": 1, "offer": JOIN, "call": page, "records": RECORDS, "settings": SETTINGS}, **changes)

    def join(self):
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + 3600), "preparing")

    def take_forge_call(self):
        grant = self.lease()
        self.join()
        self.assertEqual(self.hand_over()[0], 200, self.lines[-1])
        status, answer = self.take_call(grant, {"join": JOIN})
        self.assertEqual(status, 200, self.lines[-1])
        return answer


# DeskCalls' own tests run in their module, on GitHub.
for name in [n for n in dir(test_desk_calls.DeskCalls) if n.startswith("test_")]:
    setattr(OnTheForge, name, None)


class Before(OnTheForge):
    def test_the_run_is_told_the_offers_id_alone_and_asks_for_the_rest(self):
        self.join()
        self.assertEqual((self.forge.started, self.github.dispatched), ([("desk-prepare", {"offer": JOIN})], []))
        status, answer = self.on_forge("offered", {"schema": 1, "offer": JOIN})
        self.assertEqual((status, answer), (200, {"schema": 1, "offer": JOIN, "inputs": {"date": "2026-12-09", "meet": MEET, "join": JOIN}}))
        self.assertNotIn(MEET, json.dumps(self.lines), "the call's address is not a word of the log")

    def test_an_owners_signed_start_is_asked_for_too(self):
        record = {"v": 1, "tenant": "example", "request_id": RID, "action": "start", "given_by": "acct_owner", "role": "owner", "date": "2026-12-09"}
        sig = "ed25519:" + "A" * 86
        self.assertEqual(self.starter._carry("example", {"request_id": RID, "action": "start", "record": record, "sig": sig}), "preparing")
        self.assertEqual(self.forge.started, [("desk-prepare", {"offer": RID})])
        told = self.on_forge("offered", {"schema": 1, "offer": RID})[1]["inputs"]
        self.assertEqual((set(told), told["date"], told["request_sig"]), ({"date", "request", "request_sig"}, "2026-12-09", sig))

    def test_the_page_is_on_the_forge_and_its_anchor_is_the_brokers_own_word(self):
        answer = self.take_forge_call()
        self.assertEqual(answer["session"]["anchor"], f"github:{REPO_ID}#41")
        self.assertEqual((answer["call"]["issue"], answer["call"]["url"], answer["call"]["repo"]), (41, f"{HOME}/{REPO}/issues/41", REPO))

    def test_an_anchor_the_job_names_itself_is_refused(self):
        self.join()
        self.assertEqual(self.hand_over(page={**PAGE, "url": ""})[0], 400)
        self.assertEqual(self.hand_over(page=ON_THE_FORGE)[0], 200)

    def test_who_else_asks_is_refused(self):
        self.join()
        ask = {"schema": 1, "offer": JOIN}
        for label, changes, reason in (("the other file", {"file": "finish"}, "wrong_workflow"), ("another file", {"file": ".forgejo/workflows/work.yml"}, "wrong_workflow"),
                                       ("another repository of the business", {"repo": "example-forge/other"}, "another_repository"),
                                       ("a person's own start", {"actor": "ada"}, None), ("a pull request", {"event_name": "pull_request"}, None),
                                       ("a branch's copy", {"ref": "refs/heads/evil", "sub": f"repo:{REPO}:ref:refs/heads/evil",
                                                            "workflow_ref": f"{REPO}/{FILES['prepare']}@refs/heads/evil"}, None)):
            with self.subTest(label):
                self.assertEqual(self.on_forge("offered", ask, **changes)[0], 403)
                self.assertEqual(self.on_forge("offered", ask, **changes)[1], {"error": "forbidden"})
                if reason:
                    self.assertEqual(self.lines[-1]["reason"], reason)
        status, _ = self.job("offered", f"{REPO}/.github/workflows/desk-prepare.yml@refs/heads/main", ask)
        self.assertEqual((status, self.lines[-1]["reason"]), (403, "wrong_place"), "a run on GitHub has its inputs")
        self.assertEqual(self.on_forge("offered", ask)[0], 200, "and nobody spent it")

    def test_an_offer_that_does_not_wait_is_not_told(self):
        self.assertEqual(self.on_forge("offered", {"schema": 1, "offer": JOIN})[0], 409)
        self.join()
        for body in ({"schema": 1}, {"schema": 1, "offer": "x"}, {"schema": 1, "offer": JOIN, "more": 1}, {"schema": 2, "offer": JOIN}):
            self.assertEqual(self.on_forge("offered", body)[0], 400, body)
        self.assertEqual(self.hand_over()[0], 200)
        self.assertEqual(self.on_forge("offered", {"schema": 1, "offer": JOIN})[0], 409, "its page is there: nothing more to say")
        self.assertEqual(self.starter.inputs, {})

    def test_one_identity_token_counts_once(self):
        self.join()
        self.assertEqual(self.on_forge("offered", {"schema": 1, "offer": JOIN}, exp=self.now + 900)[0], 200)
        self.assertEqual(self.on_forge("offered", {"schema": 1, "offer": JOIN}, exp=self.now + 900)[0], 403)
        self.assertEqual(self.lines[-1]["reason"], "replayed_token")

    def test_a_forge_that_does_not_take_the_start_leaves_nothing_waiting(self):
        self.forge.answer = ("away", 0)
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + 3600), "forge_away")
        self.assertEqual((self.starter.waiting, self.starter.inputs, self.github.dispatched), ({}, {}, []), "never GitHub instead: its page would be the other place's")

    def test_a_run_that_failed_on_the_forge_is_said(self):
        said = []
        self.starter.forge_state = lambda business, repo, number: said.append((business, repo, number)) or "failure"
        self.assertIn("lab's forge ended as failure (run 61)", self.starter._failed_run("example", {"at": self.now, "title": "x", "read": 0, "forge_run": 61}, self.now))
        self.assertEqual(said, [("example", REPO, 61)])
        self.starter.forge_state = lambda *_: "running"
        self.assertIsNone(self.starter._failed_run("example", {"at": self.now, "title": "x", "read": 0, "forge_run": 61}, self.now))


class Restart(OnTheForge):
    """The broker starts again between the start of a call's run and that run's question: what it offered was in memory."""

    RECORD = {"v": 1, "tenant": "example", "request_id": RID, "action": "start", "given_by": "acct_owner", "role": "owner", "date": "2026-12-09"}

    def start(self, **more):
        self.starter._carry("example", {"request_id": RID, "action": "start", "record": {**self.RECORD, **more}, "sig": "ed25519:" + "A" * 86})

    def restart(self):
        before = self.starter
        self.broker.desk_calls = deskcalls.DeskCalls(os.path.join(self.dir.name, "state"), clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        self.starter = self.broker.desk_starter = deskstarter.DeskStarter(before.repos, before.app_dir, before.relay, before.log, send=before.send, clock=before.clock)
        self.starter.services, self.starter.prepares, self.starter.forge, self.starter.forge_state = before.services, before.prepares, before.forge, before.forge_state
        self.starter.keeps(self.broker.desk_calls)
        self.relay.said.clear()

    def test_the_founder_is_told_to_start_it_again_at_the_first_pass(self):
        self.start()
        self.restart()
        self.assertEqual(self.on_forge("offered", {"schema": 1, "offer": RID})[0], 409, "the run ends: nobody waits for its page")
        self.starter.once("example")
        self.assertEqual(self.relay.said, [(RID, {"schema": 1, "state": "refused", "line": deskstarter.RESTARTED_LINE})])
        self.assertLessEqual(deskstarter.POLL_SECONDS, 60, "within a minute of the broker's start")
        self.starter.once("example")
        self.assertEqual(len(self.relay.said), 1, "once")
        self.restart()
        self.starter.once("example")
        self.assertEqual(self.relay.said, [])

    def test_so_is_one_whose_page_was_ready_and_whose_run_never_asks(self):
        for ready in (True, False):
            with self.subTest(ready):
                self.start()
                if ready:
                    self.assertEqual(self.on_forge("prepared", {"schema": 1, "offer": RID, "call": ON_THE_FORGE, "records": RECORDS, "settings": SETTINGS})[0], 200, self.lines[-1])
                self.restart()
                self.starter.once("example")
                self.assertEqual([said["line"] for _rid, said in self.relay.said], [deskstarter.RESTARTED_LINE])

    def test_a_store_that_is_away_is_told_later(self):
        self.start()
        self.restart()
        send, self.relay.send = self.relay.send, lambda *_a, **_k: (503, b"{}")
        self.starter.once("example")
        self.relay.send = send
        self.restart()
        self.starter.once("example")
        self.assertEqual([rid for rid, _said in self.relay.said], [RID])

    def test_a_call_that_was_taken_is_not_refused(self):
        self.start()
        self.assertTrue(self.starter.consume("example", RID))
        self.restart()
        self.starter.once("example")
        self.assertEqual(self.relay.said, [])

    def test_a_start_nobody_takes_does_not_hang(self):
        self.start()
        self.now += deskstarter.START_SECONDS + 1
        self.starter.once("example")
        self.assertEqual(self.relay.said[-1], (RID, {"schema": 1, "state": "refused", "line": deskstarter.LATE_LINE}))
        self.assertEqual((self.starter.offers, self.starter.waiting, self.starter.inputs, self.broker.desk_calls.open), ({}, {}, {}, {}))

    def test_a_calendars_join_is_started_again_by_itself(self):
        import meetjoins
        entry = {"start": self.now, "end": self.now + 3600, "meet": MEET, "date": "2026-12-09", "state": "dispatched"}
        for more, state, again in (({}, "planned", True), ({"taken": self.now}, "dispatched", False), ({"end": self.now - 60}, "dispatched", False)):
            for service in (True, False):
                with self.subTest(more, service=service):
                    folder = os.path.join(self.dir.name, "joins")
                    os.makedirs(folder, exist_ok=True)
                    with open(os.path.join(folder, meetjoins.STATE_NAME), "w", encoding="utf-8") as handle:
                        json.dump({"example": {JOIN: {**entry, **more}}}, handle)
                    self.restart()
                    self.starter.services = {"example"} if service else set()
                    joins = meetjoins.MeetJoins(None, self.starter, clock=lambda: self.now, state_dir=folder)
                    self.assertEqual(joins.joins["example"][JOIN]["state"], state if service else "dispatched")
                    if again and service:
                        self.forge.started.clear()
                        joins._before = lambda _business: 180
                        joins.act("example", self.now)
                        self.assertEqual(self.forge.started, [("desk-prepare", {"offer": JOIN})])
                        self.assertEqual(self.on_forge("offered", {"schema": 1, "offer": JOIN})[0], 200)


class Records(OnTheForge):
    """The call's record from the tracker and from Google, which the prepare job alone reads."""

    def read(self, route, body, file="prepare", **changes):
        self.asked += 1
        path = FILES[file]
        token = sign(run(**{**dict(repository=REPO, repository_owner=REPO.split("/")[0], sub=f"repo:{REPO}:ref:refs/heads/main", workflow_ref=f"{REPO}/{path}@refs/heads/main",
                                   iat=self.now - 5, nbf=self.now - 5, exp=self.now + 3000 + self.asked, run_id="61"), **changes}), key="forge", kid="forge-1")
        return self.broker.handle("POST", route, {"authorization": f"Bearer {token}"}, "192.0.2.40", json.dumps(body).encode())

    def test_the_prepare_run_reads_a_calls_record_and_nothing_else_of_googles(self):
        meeting = {"schema": 1, "reads": [{"op": "meeting", "args": {}}]}
        self.assertEqual((self.read("/v1/google/read", meeting)[0], self.lines[-1]["reason"]), (404, "no_google_for_business"), "taken: this business has no Google")
        for op in ("calendar", "files", "mail_list"):
            self.assertEqual((self.read("/v1/google/read", {"schema": 1, "reads": [{"op": op, "args": {}}]})[0], self.lines[-1]["reason"]), (403, "desk_reads_meetings_only"))
        self.assertEqual((self.read("/v1/google/read", meeting, file="finish")[0], self.lines[-1]["reason"]), (403, "wrong_workflow"))

    def test_nothing_else_of_a_scheduled_runs_is_the_desks(self):
        for route in ("/v1/plane/snapshot", "/v1/linear/snapshot"):
            self.assertEqual(self.read(route, {"schema": 1})[0], 403, route)
            self.assertEqual(self.lines[-1]["reason"], "wrong_workflow", route)

    def test_a_pass_for_the_control_repositorys_tickets_alone(self):
        fits = broker._scope_fits
        for file in broker.DESK_RUN_FILES:
            self.assertTrue(fits(file, broker.runpass.Scope(("agents",))))
            self.assertFalse(fits(file, broker.runpass.Scope(("agents",), issue=7)))
        self.assertEqual({kind for kind, files in broker.PASS_ASKERS.items() if "desk-prepare.yml" in files}, {"forge_tickets", "forge_issue"})
        self.assertEqual({kind for kind, files in broker.PASS_ASKERS.items() if "desk-finish.yml" in files}, {"forge_tickets", "forge_issue", "ledger"})


class After(OnTheForge):
    def test_the_finish_run_is_the_forges_and_reads_what_was_left_once(self):
        answer = self.take_forge_call()
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 200, self.lines[-1])
        kind, inputs = self.forge.started[-1]
        self.assertEqual((kind, set(inputs), self.github.dispatched), ("desk-finish", {"finished"}, []))
        body = {"schema": 1, "id": inputs["finished"]}
        self.assertEqual(self.on_forge("finished", body, file="prepare")[0], 403, "the prepare run has no business with it")
        status, found = self.on_forge("finished", body, file="finish")
        self.assertEqual((status, found["date"], found["issue"]), (200, "2026-12-09", 41))
        self.assertEqual(self.on_forge("finished", body, file="finish", run_id="62")[0], 404, "the run started for it alone")
        self.assertEqual(self.job("finished", f"{REPO}/.github/workflows/desk-finish.yml@refs/heads/main", {**body, "done": True})[0], 400)
        self.assertEqual(self.on_forge("finished", body, file="finish")[1]["files"], found["files"], "again, until it says it is done")
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 409, "the desk's own part is over")
        for wrong in ({**body, "done": False}, {**body, "done": 1}):
            self.assertEqual(self.on_forge("finished", wrong, file="finish")[0], 400)
        self.assertEqual(self.on_forge("finished", {**body, "done": True}, file="finish", run_id="62")[0], 404)
        self.assertEqual(self.on_forge("finished", {**body, "done": True}, file="finish"), (200, {"schema": 1, "done": inputs["finished"]}))
        self.assertEqual((self.on_forge("finished", body, file="finish")[0], self.broker.desk_calls.held), (404, {}))

    def ended(self):
        """A call whose finish run was started: the id of what the desk left."""
        answer = self.take_forge_call()
        self.said = "running"
        self.starter.forge_state = lambda *_: self.said
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 200, self.lines[-1])
        return self.forge.started[-1][1]["finished"]

    def finishes(self):
        return [inputs["finished"] for kind, inputs in self.forge.started if kind == "desk-finish"]

    def later(self, seconds=deskstarter.FINISH_SECONDS * deskstarter.FINISH_TRIES):
        self.now += seconds
        self.starter.once("example")

    def test_a_finish_that_failed_is_started_again_and_a_calls_notes_are_not_lost(self):
        fid = self.ended()
        self.assertEqual(self.on_forge("finished", {"schema": 1, "id": fid}, file="finish")[0], 200)
        self.later()
        self.assertEqual(self.finishes(), [fid], "it runs")
        self.said, self.forge.answer = "failure", ("started", 62)
        self.later()
        self.assertEqual(self.finishes(), [fid, fid])
        self.assertEqual(self.on_forge("finished", {"schema": 1, "id": fid}, file="finish")[0], 404, "the one before it")
        status, found = self.on_forge("finished", {"schema": 1, "id": fid}, file="finish", run_id="62")
        self.assertEqual((status, sorted(found["files"])), (200, ["call-notes.md", "desk.json"]))
        self.assertEqual(self.on_forge("finished", {"schema": 1, "id": fid, "done": True}, file="finish", run_id="62")[0], 200)
        self.later()
        self.assertEqual(self.finishes(), [fid, fid])

    def test_it_is_started_three_times_in_all_and_then_held_for_a_person(self):
        fid = self.ended()
        self.said = "failure"
        for _ in range(6):
            self.later()
        self.assertEqual(self.finishes(), [fid] * deskstarter.FINISH_TRIES)
        self.assertEqual([line["result"] for line in self.lines if line.get("finished") == fid and str(line.get("result")).startswith("finish_")],
                         ["finish_again", "finish_again", "finish_failed"])
        self.assertIn(fid, self.broker.desk_calls.held)

    def test_a_forge_that_does_not_take_it_is_asked_again(self):
        fid = self.ended()
        self.said, self.forge.answer = "failure", ("away", 0)
        self.later()
        self.later()
        self.assertEqual(self.broker.desk_calls.held[fid]["tries"], 1)
        self.forge.answer = ("started", 63)
        self.later()
        self.assertEqual((self.broker.desk_calls.held[fid]["run"], self.broker.desk_calls.held[fid]["tries"]), (63, 2))

    def test_a_start_the_forge_gives_no_number_for_is_not_forgotten(self):
        self.forge.answer = ("started", 0)
        fid = self.ended()
        self.assertEqual([line["finished"] for line in self.lines if line.get("result") == "finish_unnumbered"], [fid])
        self.starter.once("example")
        self.assertEqual(self.finishes(), [fid], "not before its five minutes")
        self.forge.answer = ("started", 62)
        self.later(deskstarter.FINISH_SECONDS)
        self.assertEqual((self.finishes(), self.broker.desk_calls.held[fid]["run"]), ([fid, fid], 62))

    def test_its_number_is_that_of_the_run_that_asks(self):
        self.forge.answer = ("started", 0)
        fid = self.ended()
        self.assertEqual(self.on_forge("finished", {"schema": 1, "id": fid}, file="finish", run_id="77")[0], 200)
        self.later()
        self.assertEqual((self.finishes(), self.broker.desk_calls.held[fid]["run"]), ([fid], 77), "it runs, and no second one beside it")
        self.assertEqual(self.on_forge("finished", {"schema": 1, "id": fid}, file="finish", run_id="78")[0], 404)
        self.said = "failure"
        self.later()
        self.assertEqual(self.finishes(), [fid, fid])

    def test_a_run_that_succeeded_unheard_is_done(self):
        fid = self.ended()
        self.said = "success"
        self.later()
        self.assertEqual((self.finishes(), self.broker.desk_calls.held), ([fid], {}))

    def test_what_a_finish_has_left_to_do_survives_a_restart(self):
        fid = self.ended()
        self.said = "failure"
        restarted = deskcalls.DeskCalls(os.path.join(self.dir.name, "state"), clock=lambda: self.now)
        self.starter.keeps(restarted)
        self.later()
        self.assertEqual((self.finishes(), restarted.held[fid]["tries"]), ([fid, fid], 2))

    def test_a_call_ends_where_it_began_when_the_setting_is_taken_back_meanwhile(self):
        """GitHub can't write the forge's page: a desk switched back during a call ends that call with the setting's word, and doesn't start the wrong run."""
        answer = self.take_forge_call()
        self.forge.kinds.clear()
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 503)
        self.assertEqual(self.github.dispatched, [])
        self.forge.kinds.update(("desk-prepare", "desk-finish"))
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 200, "asked again once it may")


class OnGitHub(OnTheForge):
    def test_one_kind_alone_starts_nothing_on_the_forge(self):
        for kinds in ((), ("desk-prepare",), ("desk-finish",)):
            with self.subTest(kinds):
                self.starter.started.clear()
                self.starter.waiting.clear()
                self.github.dispatched.clear()
                self.forge.kinds = set(kinds)
                self.join()
                self.assertEqual((self.forge.started, self.github.dispatched), ([], [("desk-prepare.yml", {"date": "2026-12-09", "meet": MEET, "join": JOIN})]))
                self.assertEqual(self.starter.inputs, {}, "a run on GitHub has them")

    def test_a_call_that_began_on_github_ends_there_after_the_switch(self):
        self.forge.kinds.clear()
        answer = self.take_prepared_call()[1]
        self.forge.kinds.update(("desk-prepare", "desk-finish"))
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 200, self.lines[-1])
        self.assertEqual((self.forge.started, self.github.dispatched[-1][0]), ([], "desk-finish.yml"))

    def test_without_a_forge_starter_nothing_changes(self):
        self.starter.forge = None
        self.join()
        self.assertEqual(self.github.dispatched[-1][0], "desk-prepare.yml")


if __name__ == "__main__":
    unittest.main()
