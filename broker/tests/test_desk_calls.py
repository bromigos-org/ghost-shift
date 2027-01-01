"""VECTOR's always-on desk's calls on GitHub's side (deskcalls.py;
docs/desk-always-on.md, "A call's page and memory" and "Where a call's
outputs go"): an offer waits for desk-prepare.yml, whose job hands the
broker the call's page, memory and records; only then does the desk see it,
and its call gets that page as its session's anchor. After the call the
desk's outputs are held under a one-time id, desk-finish.yml is dispatched,
and its job fetches them once. Only those two workflows' identities reach
those routes. GitHub, the store and the API server are stand-ins. No network."""

import base64
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import deskcalls  # noqa: E402
from deskservice import service_run  # noqa: E402
import test_broker  # noqa: E402
from test_broker import REPO, REPO_ID, claims, sign  # noqa: E402
import test_desk_service  # noqa: E402
from test_desk_service import JOIN, MEET, RID, UID  # noqa: E402

PREPARE = f"{REPO}/.github/workflows/desk-prepare.yml@refs/heads/main"
FINISH = f"{REPO}/.github/workflows/desk-finish.yml@refs/heads/main"
DESK = f"{REPO}/.github/workflows/desk.yml@refs/heads/main"
TOKEN = "ghs_starter" + "k" * 30
PAGE = {"date": "2026-12-09", "issue": 41, "url": f"https://github.com/{REPO}/issues/41", "anchor": f"github:{REPO_ID}#41",
        "view": "https://desk.example.test", "earlier": [{"date": "2026-12-02", "issue": 30, "items": [{"name": "a.png"}], "decisions": ["Ship it"]}],
        "brief": [{"file": "call-demo", "title": "Since last call", "demo": True, "order": 1}], "problems": []}
RECORDS = [{"date": "2026-12-02", "text": "# The call's record, 2026-12-02\n\nL0001 | We decided to ship.\n"}]


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def job_claims(ref: str, **changes) -> dict:
    base = {"sub": f"repo:{REPO}:environment:agents", "workflow": "Desk", "event_name": "workflow_dispatch", "workflow_ref": ref,
            "job_workflow_ref": ref, "environment": "agents", "run_id": "888003"}
    base.update(changes)
    return claims(**base)


class FakeGitHub:
    """The events App's installation token and the dispatches it makes."""

    def __init__(self):
        self.dispatched, self.answer = [], 204

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace("https://api.github.com", "")
        if method == "GET" and path == f"/repos/{REPO}/installation":
            return 200, {}, json.dumps({"id": 4242}).encode()
        if method == "POST" and path == "/app/installations/4242/access_tokens":
            return 201, {}, json.dumps({"token": TOKEN, "expires_at": "2027-01-15T09:00:00Z"}).encode()
        if method == "POST" and path.endswith("/dispatches"):
            self.dispatched.append((path.split("/")[-2], json.loads(body)["inputs"]))
            return self.answer, {}, b"" if self.answer == 204 else b'{"message":"no"}'
        return 404, {}, b"{}"


SETTINGS = {"desk.yml": "people:\n  acct_owner: Ada\n", "business.yml": "name: example\n"}


class DeskCalls(test_desk_service.DeskService):
    def setUp(self):
        super().setUp()
        self.github = FakeGitHub()
        self.starter.send = self.github
        self.starter.prepares = {"example"}
        self.broker.desk_calls = deskcalls.DeskCalls(os.path.join(self.dir.name, "state"), clock=lambda: self.now, log=lambda **f: self.lines.append(f))
        self.port = broker.SessionPort(desk=self.broker.ghost_sessions, clock=lambda: self.now, log=lambda **f: self.lines.append(f),
                                       starter=self.starter, desk_calls=self.broker.desk_calls)

    def job(self, route: str, ref: str, body, **changes):
        token = sign(job_claims(ref, iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295, **changes))
        return self.broker.handle("POST", f"/v1/desk/{route}", {"authorization": f"Bearer {token}"}, "192.0.2.40", json.dumps(body).encode())

    def prepared(self, offer=JOIN, page=None, records=None, settings=None, **changes):
        return self.job("prepared", PREPARE, {"schema": 1, "offer": offer, "call": page or PAGE, "records": RECORDS if records is None else records,
                                                "settings": SETTINGS if settings is None else settings}, **changes)

    def finished(self, session_grant, files=None):
        files = {"desk.json": base64.b64encode(json.dumps({"decisions": ["Ship it"]}).encode()).decode(),
                 "call-notes.md": base64.b64encode(b"The founders' notes.").decode()} if files is None else files
        return self.port.handle("POST", "/v1/session/desk/finished", {"authorization": f"Bearer {session_grant}"}, "192.0.2.41",
                                json.dumps({"schema": 1, "files": files}).encode())

    def take_prepared_call(self):
        grant = self.lease()
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + 3600), "preparing")
        self.assertEqual(self.prepared()[0], 200, self.lines[-1])
        status, answer = self.take_call(grant, {"join": JOIN})
        self.assertEqual(status, 200, self.lines[-1])
        return grant, answer

    # ---- before the call

    def test_a_join_waits_for_its_page_then_the_call_gets_it(self):
        grant = self.lease()
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + 3600), "preparing")
        self.assertEqual(self.github.dispatched, [("desk-prepare.yml", {"date": "2026-12-09", "meet": MEET, "join": JOIN})])
        self.assertIsNone(self.call("GET", "offer", grant)[1]["offer"], "not shown before its page is ready")
        self.assertEqual(self.take_call(grant, {"join": JOIN})[0], 403, "nor taken")
        status, answer = self.prepared()
        self.assertEqual((status, answer), (200, {"schema": 1, "offered": JOIN}), self.lines[-1])
        self.assertEqual(self.call("GET", "offer", grant)[1]["offer"]["id"], JOIN)
        status, answer = self.take_call(grant, {"join": JOIN})
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["session"]["anchor"], PAGE["anchor"], "the page is the session's anchor")
        self.assertEqual({k: answer["call"][k] for k in ("issue", "url", "repo", "view", "business", "meet")},
                         {"issue": 41, "url": PAGE["url"], "repo": REPO, "view": PAGE["view"], "business": "example", "meet": MEET})
        self.assertEqual(answer["call"]["brief"], PAGE["brief"])
        self.assertEqual(answer["records"], RECORDS)
        self.assertEqual(answer["settings"], SETTINGS, "the company's own files: the desk's image carries none")
        self.assertEqual(answer["earlier"][0]["decisions"], ["Ship it"])
        text = json.dumps(self.lines)
        self.assertNotIn("We decided to ship", text, "never a word of a record in the log")

    def test_a_call_whose_page_is_made_ahead_is_shown_to_the_desk_only_at_its_time(self):
        grant, started = self.lease(), self.now
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + 3600, self.now + 600), "preparing")
        self.assertEqual(self.prepared()[0], 200, self.lines[-1])
        self.now = started + 200
        self.assertIsNone(self.call("GET", "offer", grant)[1]["offer"], "its page is ready, and it isn't time yet")
        self.assertEqual(self.take_call(grant, {"join": JOIN})[0], 403, "nor taken")
        self.now = started + 600
        offer = self.call("GET", "offer", grant)[1]["offer"]
        self.assertEqual((offer["id"], offer["end"]), (JOIN, int(started + 3600)), "with the event's end, for when nobody speaks any more")
        self.assertNotIn("opens", offer)
        self.assertEqual(self.take_call(grant, {"join": JOIN})[0], 200, self.lines[-1])

    def test_an_owners_start_waits_for_its_page_and_a_sign_in_does_not(self):
        record = {"v": 1, "tenant": "example", "request_id": RID, "action": "start", "given_by": "acct_owner", "role": "owner", "date": "2026-12-09"}
        sig = "ed25519:" + "A" * 86
        self.assertEqual(self.starter._carry("example", {"request_id": RID, "action": "start", "record": record, "sig": sig}), "preparing")
        workflow, inputs = self.github.dispatched[-1]
        self.assertEqual((workflow, inputs["date"], inputs["request_sig"]), ("desk-prepare.yml", "2026-12-09", sig))
        self.assertEqual(self.relay.said[-1][1]["state"], "carried")
        grant = self.lease()
        self.assertIsNone(self.call("GET", "offer", grant)[1]["offer"])
        self.assertEqual(self.prepared(offer=RID)[0], 200)
        self.assertEqual(self.call("GET", "offer", grant)[1]["offer"]["id"], RID)
        # the seat's sign-in has no page: offered at once, nothing dispatched
        other = "dsr_" + "c" * 24
        sign_in = dict(record, request_id=other, mode="sign_in")
        self.assertEqual(self.starter._carry("example", {"request_id": other, "action": "start", "record": sign_in, "sig": sig}), "offered")
        self.assertEqual(len(self.github.dispatched), 1)

    def test_a_prepare_github_refuses_refuses_the_start(self):
        self.github.answer = 403
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + 3600), "forbidden")
        self.assertEqual(self.prepared()[0], 409, "nothing waits for a page")

    def test_only_desk_prepare_yml_hands_a_page_and_only_for_a_waiting_offer(self):
        self.assertEqual(self.prepared()[0], 409, "no offer waits")
        self.assertEqual(self.lines[-1]["reason"], "not_waiting")
        self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + 3600)
        status, _ = self.job("prepared", DESK, {"schema": 1, "offer": JOIN, "call": PAGE, "records": []})
        self.assertEqual(status, 403, "desk.yml's identity is not the prepare workflow's")
        self.assertEqual(self.lines[-1]["reason"], "wrong_workflow")
        status, _ = self.job("prepared", FINISH, {"schema": 1, "offer": JOIN, "call": PAGE, "records": []})
        self.assertEqual(status, 403)
        for changes, reason in (({"environment": "agent-account-1", "sub": f"repo:{REPO}:environment:agent-account-1"}, "bad_environment"),
                                ({"event_name": "push"}, "wrong_event")):
            self.assertEqual(self.prepared(**changes)[0], 403, changes)
            self.assertEqual(self.lines[-1]["reason"], reason)
        for page in (dict(PAGE, anchor="github:999#41"), dict(PAGE, url="https://github.com/other/repo/issues/41"), dict(PAGE, date="today"),
                     dict(PAGE, issue="41")):
            self.assertEqual(self.prepared(page=page)[0], 400, page)
        self.assertEqual(self.prepared(records=[{"date": "2026-12-02", "text": "x", "more": 1}])[0], 400)
        for settings in ({}, {"business.yml": "x"}, {**SETTINGS, "policy.yml": "x"}, {**SETTINGS, "desk.yml": 1},
                         {**SETTINGS, "tracker.md": "x" * deskcalls.MAX_SETTINGS_CHARS}):
            self.assertEqual(self.prepared(settings=settings)[0], 400, "desk.yml always, the known files alone, not too much")
        self.assertEqual(self.prepared()[0], 200, "still waiting after refused shapes")
        self.assertEqual(self.prepared()[0], 409, "once")

    def test_records_after_the_call_and_over_the_limits_are_left_out(self):
        later = {"date": "2026-12-10", "text": "from the future"}
        big = [{"date": f"2026-11-{d:02d}", "text": "x" * 300_000} for d in range(1, 5)]
        prepared, why = deskcalls.parse_prepared({"schema": 1, "offer": JOIN, "call": PAGE, "settings": SETTINGS, "records": [later] + big}, REPO, REPO_ID)
        self.assertIsNone(why)
        self.assertNotIn("2026-12-10", [r["date"] for r in prepared["records"]])
        self.assertLessEqual(sum(len(r["text"]) for r in prepared["records"]), deskcalls.MAX_RECORDS_CHARS)
        self.assertEqual([r["date"] for r in prepared["records"]], sorted([r["date"] for r in prepared["records"]], reverse=True))

    def test_a_calls_run_is_a_number_every_reader_of_a_run_takes(self):
        _grant, answer = self.take_prepared_call()
        self.assertRegex(answer["run"], r"^9[0-9]{14}$")
        self.assertEqual((answer["run"], answer["attempt"]), (service_run(UID), 1), "the desk is told the run its grants name")
        self.assertNotEqual(service_run(UID), service_run(UID[:-1] + ("0" if UID[-1] != "0" else "1")))
        self.assertIsNone(self.port.run_link("example", answer["run"], "1"), "no page of GitHub's to link to")

    # ---- after the call

    def test_the_calls_outputs_are_held_and_fetched_once_by_desk_finish_yml(self):
        _grant, answer = self.take_prepared_call()
        status, said = self.finished(answer["session"]["grant"])
        self.assertEqual(status, 200, self.lines[-1])
        fid = said["finished"]
        self.assertRegex(fid, r"^dsf_[0-9a-f]{24}$")
        self.assertEqual(self.github.dispatched[-1], ("desk-finish.yml", {"finished": fid, "date": "2026-12-09", "issue": "41"}))
        self.assertNotIn("founders' notes", json.dumps(self.lines))
        status, _ = self.job("finished", PREPARE, {"schema": 1, "id": fid})
        self.assertEqual(status, 403, "the prepare workflow's identity fetches nothing")
        status, got = self.job("finished", FINISH, {"schema": 1, "id": fid})
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual((got["date"], got["issue"], sorted(got["files"])), ("2026-12-09", 41, ["call-notes.md", "desk.json"]))
        media = self.broker.media.grants.find(answer["media"]["grant"], self.now)
        self.assertEqual(media.prefix, f"example/{got['stored']}/", "where the call's files are, as its media grant stored them")
        self.assertEqual(base64.b64decode(got["files"]["call-notes.md"]), b"The founders' notes.")
        self.assertEqual(self.job("finished", FINISH, {"schema": 1, "id": fid})[0], 404, "once")
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 409, "handed on already")

    def test_a_retry_after_github_refused_the_finish_keeps_one_id(self):
        _grant, answer = self.take_prepared_call()
        self.github.answer = 500
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 503)
        self.github.answer = 204
        status, said = self.finished(answer["session"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual(len(self.broker.desk_calls.held), 1)
        self.assertEqual(self.job("finished", FINISH, {"schema": 1, "id": said["finished"]})[0], 200)

    def test_only_the_always_on_desks_call_hands_outputs_and_unknown_files_are_dropped(self):
        stranger = self.broker.ghost_sessions.grants.issue("example", "777", "1", f"github:{REPO_ID}#41", self.now + 3600, self.now)
        self.assertEqual(self.finished(stranger)[0], 404, "a ghost's grant")
        _grant, answer = self.take_prepared_call()
        files = {"desk.json": base64.b64encode(b"{}").decode(), "../../etc/passwd": base64.b64encode(b"x").decode()}
        status, said = self.finished(answer["session"]["grant"], files)
        self.assertEqual(status, 200)
        self.assertEqual(list(self.broker.desk_calls.held[said["finished"]]["files"]), ["desk.json"])
        self.assertEqual(self.finished(answer["session"]["grant"], {"desk.json": "not base64!"})[0], 400)
        # A file larger than desk_finish.py reads is left out, as that reader would.
        big = base64.b64encode(b"x" * (deskcalls.MAX_FILE_BYTES + 1)).decode()
        status, said = self.finished(answer["session"]["grant"], {"desk.json": big, "live.json": base64.b64encode(b"{}").decode()})
        self.assertEqual(status, 200)
        self.assertEqual(list(self.broker.desk_calls.held[said["finished"]]["files"]), ["live.json"])

    def test_a_call_taken_without_a_page_has_nowhere_to_hand_its_outputs(self):
        self.starter.prepares = set()
        grant = self.lease()
        self.offer_join()
        _status, answer = self.take_call(grant)
        self.assertEqual(self.finished(answer["session"]["grant"])[0], 409)
        self.assertEqual(self.lines[-1]["reason"], "not_a_call")

    def test_held_outputs_and_the_calls_page_survive_a_restart(self):
        _grant, answer = self.take_prepared_call()
        session = self.broker.ghost_sessions.grants.find(answer["session"]["grant"], self.now)
        self.assertEqual(session.run_id, service_run(UID))
        again = deskcalls.DeskCalls(os.path.join(self.dir.name, "state"), clock=lambda: self.now)
        self.assertEqual(again.call_of("example", session.run_id, session.run_attempt)["issue"], 41)
        status, said = self.finished(answer["session"]["grant"])
        self.assertEqual(status, 200)
        restarted = deskcalls.DeskCalls(os.path.join(self.dir.name, "state"), clock=lambda: self.now)
        held = restarted.take_held("example", said["finished"])
        self.assertEqual(sorted(held["files"]), ["call-notes.md", "desk.json"])
        self.assertIsNone(restarted.take_held("example", said["finished"]))
        for name in os.listdir(os.path.join(self.dir.name, "state", "desk-finished")):
            mode = os.stat(os.path.join(self.dir.name, "state", "desk-finished", name)).st_mode & 0o777
            self.assertEqual(mode, 0o600, name)

    def test_unfetched_outputs_are_dropped_after_a_day(self):
        _grant, answer = self.take_prepared_call()
        _status, said = self.finished(answer["session"]["grant"])
        self.now += deskcalls.HOLD_SECONDS + 1
        self.broker.desk_calls.prepare("example", {"offer": RID, "call": PAGE, "records": [], "settings": SETTINGS})   # any change expires the old
        self.assertEqual(self.job("finished", FINISH, {"schema": 1, "id": said["finished"]})[0], 404)


# Only this module's own tests: the service desk's own run in test_desk_service.py.
for _name in [n for n in dir(test_desk_service.DeskService) if n.startswith("test_")]:
    setattr(DeskCalls, _name, None)


class TheRealDeskAgainstTheRealBroker(DeskCalls):
    """deskd's own `Lease` (desk/deskd.py) talking to this broker, nothing between them made up. Each side had its own
    stand-in for the other until 2026-12-16, and they had drifted: renewals, states and offers were each refused or
    not understood, with every test green."""

    def desk(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        for folder in ("scripts", "desk"):
            if os.path.join(root, folder) not in sys.path:
                sys.path.append(os.path.join(root, folder))
        import deskd
        self.deskd = deskd
        token = os.path.join(self.dir.name, "projected-token")
        with open(token, "w", encoding="ascii") as handle:
            handle.write(test_desk_service.DESK_TOKEN)

        def call(grant, method, path, body=None, timeout=0, **_k):
            # The call's own routes are on the port its grants name, the desk's on the broker's main one.
            port = self.port if path.startswith("/v1/session/") else self.broker
            status, answer = port.handle(method, path, {"authorization": f"Bearer {grant['grant']}"}, "192.0.2.30",
                                                json.dumps(body).encode() if body is not None else b"")
            return status, json.dumps(answer).encode()
        return deskd.Lease("http://agent-broker.test:8080", token, call=call, clock=lambda: self.now)

    def test_a_day_at_the_desk(self):
        lease = self.desk()
        self.assertTrue(lease.keep(), lease.why)
        supervisor = {"ready": True, "restarts": {"window manager": 1}, "degraded": []}
        lease.tell(self.deskd.state_report("signed_in", supervisor))
        self.assertEqual(self.broker.desk_leases.states["example"]["health"], "ready", self.desk_lines()[-1])
        self.assertIsNone(lease.offer())
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + 3600), "preparing")
        self.assertIsNone(lease.offer(), "not before its page is ready")
        self.assertEqual(self.prepared()[0], 200)
        offer = lease.offer()
        self.assertEqual((offer or {}).get("join"), JOIN, "the desk sees the call it is offered")
        self.assertEqual(offer["meet"], MEET)
        answer, why = lease.call_grants(offer)
        self.assertEqual(why, "", self.desk_lines()[-1])
        env = self.deskd.call_files(self.dir.name, answer, offer)
        with open(env["DESK_SETTINGS"], encoding="utf-8") as handle:
            self.assertEqual(handle.read(), SETTINGS["desk.yml"], "the company's own settings, page and records arrive with it")
        self.assertEqual(env["DESK_MEET_URL"], MEET)
        self.assertTrue(env["DESK_SESSION_GRANT_FILE"] and env["DESK_MEDIA_GRANT_FILE"])
        held = {"session": (dict(answer["session"]), ""), "media": (dict(answer["media"]), "")}
        before = {name: grant["grant"] for name, (grant, _path) in held.items()}
        for _ in range(4):      # past the fifteen minutes a grant lives
            self.now += self.deskd.GRANT_RENEW_SECONDS
            self.assertTrue(lease.renew(held), self.desk_lines()[-1])
        self.assertNotEqual({name: grant["grant"] for name, (grant, _path) in held.items()}, before)
        out = os.path.join(self.dir.name, "out")
        os.makedirs(out)
        with open(os.path.join(out, "desk.json"), "w", encoding="utf-8") as handle:
            json.dump({"decisions": ["Ship it"]}, handle)
        self.assertEqual(self.deskd.hand_back(held["session"][0], out, call=lease.call), "handed")
        self.assertEqual([w for w, _inputs in self.github.dispatched], ["desk-prepare.yml", "desk-finish.yml"])
        self.assertTrue(lease.end())
        rid = "dsr_" + "e" * 24
        self.starter.started[rid] = ("example", self.now + 600)
        self.starter.offers[rid] = {"kind": "request", "id": rid, "date": "", "mode": "sign_in"}
        self.assertEqual(lease.offer(), {"request": rid, "mode": "sign_in"}, "the next one can be taken, and a sign-in is one")


if __name__ == "__main__":
    unittest.main()
