"""VECTOR's desk as an always-on service (deskservice.py; docs/desk-always-on.md,
"Credentials: grants that deskd renews"): the desk's pod proves itself with
its projected ServiceAccount token (checked by a stand-in TokenReview), gets a
stand-by grant, renews it and its call's grants, takes the call it is offered
once, and nothing else gets a desk's grants. The API server, the store and
GitHub are stand-ins. No network."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import deskservice  # noqa: E402
from deskservice import service_run  # noqa: E402
import deskstarter  # noqa: E402
import state as statefile  # noqa: E402
import test_broker  # noqa: E402
from test_broker import ACCOUNT_ONE, CONFIG, REPO, REPO_ID, Case, claims, sign  # noqa: E402
from test_media import BUSINESSES, MEDIA, FakeLab  # noqa: E402
from test_session_grant import APPEND, GHOST_TOKEN, SESSIONS, FakeStore  # noqa: E402

UID = "0f6c1a2b-3c4d-4e5f-8a9b-0c1d2e3f4a5b"
OTHER_UID = "11111111-2222-4333-8444-555555555555"
DESK_TOKEN = "eyJhbGciOiJSUzI1NiJ9.desk-pod-token.signature-" + "a" * 20
OTHER_POD_TOKEN = "eyJhbGciOiJSUzI1NiJ9.other-pod-token.signature-" + "b" * 20
WRONG_SA_TOKEN = "eyJhbGciOiJSUzI1NiJ9.runner-token.signature-" + "c" * 20
WRONG_NS_TOKEN = "eyJhbGciOiJSUzI1NiJ9.other-namespace.signature-" + "d" * 20
WRONG_AUD_TOKEN = "eyJhbGciOiJSUzI1NiJ9.api-audience.signature-" + "e" * 20
UNBOUND_TOKEN = "eyJhbGciOiJSUzI1NiJ9.unbound.signature-" + "f" * 20
JOIN = "dsj_" + "a" * 24
RID = "dsr_" + "b" * 24
MEET = "https://meet.google.com/abc-defg-hij"
SITE = {"namespace": "business-example", "account": 1, "call_hours": 2}
ANCHOR = f"github:{REPO_ID}#41"


def review_answer(uid=UID, ns="business-example", sa="desk", audiences=("agent-broker-example",), authenticated=True, bound=True):
    user = {"username": f"system:serviceaccount:{ns}:{sa}", "uid": "x"}
    if bound:
        user["extra"] = {"authentication.kubernetes.io/pod-name": ["desk-0"], "authentication.kubernetes.io/pod-uid": [uid]}
    return {"apiVersion": "authentication.k8s.io/v1", "kind": "TokenReview",
            "status": {"authenticated": authenticated, "audiences": list(audiences), "user": user}}


class FakeApiServer:
    """TokenReview, as the API server answers it for each stand-in token."""

    def __init__(self):
        self.calls, self.down, self.gone = [], False, set()
        self.answers = {
            DESK_TOKEN: review_answer(),
            OTHER_POD_TOKEN: review_answer(uid=OTHER_UID),
            WRONG_SA_TOKEN: review_answer(sa="default"),
            WRONG_NS_TOKEN: review_answer(ns="business-other"),
            WRONG_AUD_TOKEN: review_answer(audiences=("https://kubernetes.default.svc",)),
            UNBOUND_TOKEN: review_answer(bound=False),
        }

    def __call__(self, url, headers, body, timeout):
        assert url == "https://kubernetes.default.svc/apis/authentication.k8s.io/v1/tokenreviews", url
        assert headers["Authorization"] == "Bearer broker-own-sa-token-" + "z" * 20
        if self.down:
            raise OSError("connection refused")
        spec = json.loads(body)["spec"]
        self.calls.append(spec["audiences"])
        token = spec["token"]
        if token in self.gone or token not in self.answers:
            return 201, json.dumps({"status": {"authenticated": False, "error": "pod gone"}}).encode()
        answer = json.loads(json.dumps(self.answers[token]))
        # the API server answers the audiences the token has that were asked for
        answer["status"]["audiences"] = [a for a in answer["status"]["audiences"] if a in spec["audiences"]]
        return 201, json.dumps(answer).encode()


class FakeRelay:
    url = "http://store.example.test:8091/v1/append"

    def __init__(self):
        self.said = []

    def token(self):
        return "writer-token"

    def send(self, url, headers, data, timeout, method="POST"):
        if method == "POST" and "/v1/desk/requests/" in url:
            self.said.append((url.rsplit("/", 2)[1], json.loads(data)))
        return 200, b'{"schema":1,"requests":[]}'


class DeskService(Case):
    def setUp(self):
        super().setUp()
        settings = dict(CONFIG, sessions=SESSIONS, businesses=dict(CONFIG["businesses"], example=dict(
            CONFIG["businesses"]["example"], workflows=dict(CONFIG["businesses"]["example"]["workflows"], **{".github/workflows/desk.yml": ["desk"]}))))
        self.settings = broker.parse_config(json.dumps(settings))
        self.broker.settings = self.settings
        sessions_dir = os.path.join(self.dir.name, "sessions")
        os.makedirs(sessions_dir)
        ghost_file = os.path.join(sessions_dir, "writer_broker_ghosts")
        with open(ghost_file, "w", encoding="ascii") as handle:
            handle.write(GHOST_TOKEN + "\n")
        self.broker.ghost_sessions = broker.SessionDesk(broker.SessionsConfig(SESSIONS["url"], ghost_file, 3600, {"example": ("author", "desk")}),
                                                        APPEND, send=FakeStore())
        keys = os.path.join(self.dir.name, "media")
        os.makedirs(os.path.join(keys, "example"))
        for name in ("s3_access_key", "s3_secret_key"):
            with open(os.path.join(keys, "example", name), "w", encoding="ascii") as handle:
                handle.write("k" * 40 + "\n")
        media = dict(MEDIA, businesses={"example": dict(MEDIA["businesses"]["example"], purposes=["author", "schedule", "desk"])})
        self.broker.media = broker.MediaDesk(broker.parse_media_config(json.dumps(media), BUSINESSES), keys, send=FakeLab(), clock=lambda: self.now)
        # the broker's own ServiceAccount token, which TokenReview is asked with
        own = os.path.join(self.dir.name, "sa-token")
        with open(own, "w", encoding="ascii") as handle:
            handle.write("broker-own-sa-token-" + "z" * 20)
        config = deskservice.parse_desk_service_config(json.dumps({"businesses": {"example": SITE}}), BUSINESSES)
        self.broker.desk_service = deskservice.DeskServiceConfig(config.sites, config.api_server, own, "")
        self.api = FakeApiServer()
        self.broker.desk_reviewer = deskservice.TokenReviewer(self.broker.desk_service, send=self.api)
        # the desk starter, offering to the service desk instead of dispatching
        app = os.path.join(self.dir.name, "apps", "example")
        os.makedirs(app)
        for name, value in (("github_app_id", b"123456"), ("github_app_private_key", b"a stand-in")):
            with open(os.path.join(app, name), "wb") as handle:
                handle.write(value)
        self.relay = FakeRelay()
        self.starter = deskstarter.DeskStarter({"example": (REPO, "main")}, os.path.join(self.dir.name, "apps"), self.relay,
                                               log=lambda **f: self.lines.append(f), send=lambda *a: self.fail("nothing is dispatched"),
                                               clock=lambda: self.now, jwt=lambda *a: "jwt")
        self.starter.services = {"example"}
        self.broker.desk_starter = self.starter

    # ---- helpers

    def call(self, method, route, auth=None, body=None):
        headers = {"authorization": f"Bearer {auth}"} if auth else {}
        raw = json.dumps(body).encode() if body is not None else b""
        return self.broker.handle(method, f"/v1/desk/{route}", headers, "192.0.2.30", raw)

    def lease(self, token=DESK_TOKEN):
        status, answer = self.call("POST", "lease", token)
        self.assertEqual(status, 200, self.desk_lines()[-1])
        return answer["grant"]

    def desk_lines(self):
        return [line for line in self.lines if line.get("event") == "desk_service"]

    def offer_join(self, until_minutes=60):
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", MEET, self.now + until_minutes * 60), "offered")

    def take_call(self, grant, body=None):
        return self.call("POST", "call", grant, {"join": JOIN, "anchor": ANCHOR} if body is None else body)

    # ---- the lease

    def test_the_desks_pod_gets_a_stand_by_grant_with_its_projected_token(self):
        grant = self.lease()
        line = self.desk_lines()[-1]
        self.assertEqual((line["decision"], line["business"], line["run_id"], line["pod"]), ("issued", "example", service_run(UID), "desk-0"))
        self.assertEqual(self.api.calls[-1], ["agent-broker-example"], "the review asks for the broker's own audience")
        status, answer = self.call("GET", "offer", grant)
        self.assertEqual((status, answer["offer"]), (200, None))
        text = json.dumps(self.lines)
        self.assertNotIn(DESK_TOKEN, text)
        self.assertNotIn(grant, text)

    def test_only_the_desks_own_token_gets_a_lease(self):
        for token, reason in ((WRONG_SA_TOKEN, "not_the_desk"), (WRONG_NS_TOKEN, "not_the_desk"), (WRONG_AUD_TOKEN, "wrong_audience"),
                              (UNBOUND_TOKEN, "not_bound_to_a_pod"), ("eyJ.unknown.token-" + "q" * 20, "not_authenticated")):
            status, answer = self.call("POST", "lease", token)
            self.assertEqual((status, answer), (403, {"error": "forbidden"}), token)
            self.assertEqual(self.desk_lines()[-1]["reason"], reason, token)
        self.assertEqual(self.call("POST", "lease")[0], 403, "no token")
        self.assertEqual(self.desk_lines()[-1]["reason"], "no_token")
        # a GitHub identity token is not a desk's
        self.assertEqual(self.call("POST", "lease", sign(claims()))[0], 403)

    def test_an_api_server_that_cannot_be_asked_gives_no_grant(self):
        self.api.down = True
        self.assertEqual(self.call("POST", "lease", DESK_TOKEN), (503, {"error": "unavailable"}))
        self.assertEqual(self.desk_lines()[-1]["reason"], "unavailable")

    def test_off_for_a_broker_without_the_desk_service(self):
        self.broker.desk_service = None
        self.assertEqual(self.call("POST", "lease", DESK_TOKEN)[0], 404)
        self.assertEqual(self.call("GET", "offer", "x" * 43)[0], 404)

    def test_the_routes_need_a_live_stand_by_grant(self):
        for method, route in (("POST", "renew"), ("GET", "offer"), ("GET", "profile"), ("POST", "call"), ("POST", "end"), ("POST", "state")):
            self.assertEqual(self.call(method, route, "y" * 43, {})[0], 403, route)
            self.assertEqual(self.call(method, route, None, {})[0], 403, route)
        self.assertEqual(self.call("GET", "renew", "y" * 43)[0], 405)
        grant = self.lease()
        self.now += deskservice.LEASE_SECONDS + 1
        self.assertEqual(self.call("GET", "offer", grant)[0], 403, "lapsed")

    # ---- the seat's kept sign-in (docs/desk.md, "The profile's backup")

    def test_a_desk_that_lost_its_profile_reads_the_kept_one_before_any_call_and_never_writes_it(self):
        kept, down = {}, []

        def send(method, url, headers, body, timeout, max_bytes):
            if down:
                raise ConnectionRefusedError()
            if method == "PUT":
                kept[url] = body
                return 200, {}, b""
            return (200, {}, kept[url]) if url in kept else (404, {}, b"")
        self.broker.media.send = send
        grant = self.lease()
        self.assertEqual(self.call("GET", "profile", grant), (404, {"error": "not found", "reason": "no_backup"}))
        # kept by a call's media grant, as today
        self.offer_join()
        media = self.take_call(grant)[1]["media"]["grant"]
        bundle = b"Cookies and Local State, a tar" * 40
        port = broker.MediaPort(self.broker.media, log=lambda **line: self.lines.append(line), clock=lambda: self.now)
        self.assertEqual(port.handle("PUT", "/v1/media/desk-profile", {"authorization": f"Bearer {media}"}, "192.0.2.30", bundle)[0], 200)
        self.assertEqual(self.call("POST", "end", grant)[0], 200)
        # the pod after it, on an empty volume: its stand-by grant alone
        grant = self.lease(OTHER_POD_TOKEN)
        status, body, headers = self.call("GET", "profile", grant)
        self.assertEqual((status, body, headers["Content-Type"]), (200, bundle, "application/octet-stream"))
        self.assertEqual((self.desk_lines()[-1]["route"], self.desk_lines()[-1]["reason"], self.desk_lines()[-1]["bytes"]), ("profile", "ok", len(bundle)))
        self.assertNotIn("Cookies", json.dumps(self.lines))
        for method in ("PUT", "POST"):
            self.assertEqual(self.call(method, "profile", grant, {"x": 1}), broker.NOT_ALLOWED)
        self.assertEqual(self.call("GET", "profile", media)[0], 403, "a call's grant is not a stand-by grant")
        for url in kept:
            kept[url] = b"damaged"
        self.assertEqual(self.call("GET", "profile", grant)[1]["reason"], "unreadable")
        down.append(1)
        self.assertEqual(self.call("GET", "profile", grant), (502, {"error": "company storage did not answer"}))
        self.assertEqual(self.desk_lines()[-1]["why"], "ConnectionRefusedError")
        self.broker.media = None
        self.assertEqual(self.call("GET", "profile", grant)[0], 503)

    def test_nobody_but_the_desks_own_pod_gets_the_kept_sign_in(self):
        """Refused before the storage is asked, one by one: no grant, a ghost's run (its media and its session grant), the
        pod's own Kubernetes token, a call's two grants, what the live view holds (no grant of the broker's), a lease that
        lapsed or was replaced, and another business's desk, which is answered for itself."""
        reads = []

        def send(method, url, headers, body, timeout, max_bytes):
            reads.append((url, max_bytes))
            return 404, {}, b""
        asked = json.dumps({"purpose": "author", "session_anchor": ANCHOR}).encode()
        author = self.redeem(self.ask(sign(claims()), "author", asked)[1]["ticket"])[1]
        grant = self.lease()
        self.offer_join()
        call = self.take_call(grant)[1]
        self.broker.media.send = send
        for who, value in (("nobody", None), ("a ghost's media grant", author["media"]["grant"]), ("a ghost's session grant", author["session"]["grant"]),
                           ("the pod's projected token", DESK_TOKEN), ("the call's media grant", call["media"]["grant"]),
                           ("the call's session grant", call["session"]["grant"]), ("the live view's cookie", "v" * 43)):
            self.assertEqual(self.call("GET", "profile", value), broker.FORBIDDEN, who)
            self.assertEqual((self.desk_lines()[-1]["route"], self.desk_lines()[-1]["reason"]), ("profile", "no_lease"), who)
        self.assertEqual(reads, [])
        # another business's desk: its own copy's place, never this one's
        self.broker.desk_service.sites["empty"] = deskservice.DeskSite("empty", "business-empty", "desk", "agent-broker-empty", 1, 2.0, ())
        other, _lease = self.broker.desk_leases.issue("empty", OTHER_UID, "desk-0", self.now)
        self.assertEqual(self.call("GET", "profile", other)[0], 503, "it has no storage here")
        self.assertEqual(reads, [])
        self.assertEqual(self.call("GET", "profile", grant)[0], 404)
        self.assertEqual([url.split("agent-media/")[1] for url, _most in reads], ["example/desk-profile/chrome.sealed"])
        self.assertEqual(reads[0][1], broker.MAX_DESK_PROFILE_BYTES + 64, "never more than 32 MiB and its seal")
        self.lease(OTHER_POD_TOKEN)
        self.assertEqual(self.call("GET", "profile", grant), broker.FORBIDDEN, "replaced by the next pod's")
        second = self.lease()
        self.now += deskservice.LEASE_SECONDS + 1
        self.assertEqual(self.call("GET", "profile", second), broker.FORBIDDEN, "lapsed")
        self.assertEqual(len(reads), 1)

    def test_a_kept_copy_larger_than_the_limit_is_not_answered(self):
        def send(method, url, headers, body, timeout, max_bytes):
            raise ValueError("answer too large")        # as `_media_send` past max_bytes
        self.broker.media.send = send
        self.assertEqual(self.call("GET", "profile", self.lease()), (502, {"error": "company storage did not answer"}))

    # ---- renewal

    def test_renewal_needs_a_fresh_review_of_the_same_pod_and_stops_the_old_grant(self):
        grant = self.lease()
        self.now += 300
        status, answer = self.call("POST", "renew", grant, {"token": DESK_TOKEN})
        self.assertEqual(status, 200)
        self.assertEqual(answer["expires_at"], int(self.now + deskservice.LEASE_SECONDS))
        self.assertEqual(self.call("GET", "offer", grant)[0], 403, "the old grant stops at once")
        self.assertEqual(self.call("GET", "offer", answer["grant"])[0], 200)
        # another pod's token, even the desk's own service account, renews nothing
        self.assertEqual(self.call("POST", "renew", answer["grant"], {"token": OTHER_POD_TOKEN})[0], 403)
        self.assertEqual(self.desk_lines()[-1]["reason"], "another_pod")
        # the pod gone: its token's review fails, so the lease lapses within its 15 minutes
        self.api.gone.add(DESK_TOKEN)
        self.assertEqual(self.call("POST", "renew", answer["grant"], {"token": DESK_TOKEN})[0], 403)
        self.assertEqual(self.desk_lines()[-1]["reason"], "not_authenticated")
        self.now += deskservice.LEASE_SECONDS
        self.assertEqual(self.call("GET", "offer", answer["grant"])[0], 403)

    def test_a_new_lease_replaces_the_earlier_one(self):
        first = self.lease()
        second = self.lease(OTHER_POD_TOKEN)
        self.assertEqual(self.call("GET", "offer", first)[0], 403, "one lease per business")
        self.assertEqual(self.call("GET", "offer", second)[0], 200)

    # ---- the call

    def test_a_join_is_offered_taken_once_and_opens_what_a_desk_ticket_opens(self):
        grant = self.lease()
        self.offer_join()
        status, answer = self.call("GET", "offer", grant)
        self.assertEqual(answer["offer"], {"kind": "join", "id": JOIN, "join": JOIN, "date": "2026-12-09", "meet": MEET, "end": int(self.now + 3600)},
                         "its id also under the name deskd takes it by")
        status, answer = self.take_call(grant)
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["token"], ACCOUNT_ONE)
        self.assertEqual((answer["session"]["anchor"], answer["call"]["meet"], answer["call"]["attempt"]), (ANCHOR, MEET, 1))
        self.assertIn("media", answer)
        self.assertLessEqual(answer["session"]["expires_at"], self.now + deskservice.LEASE_SECONDS, "never past the stand-by grant")
        session = self.broker.ghost_sessions.grants.find(answer["session"]["grant"], self.now)
        self.assertEqual((session.purpose, session.run_id, session.run_attempt), ("desk", service_run(UID), "1"))
        # once
        self.assertEqual(self.call("GET", "offer", grant)[1]["offer"], None)
        self.broker.handle("POST", "/v1/desk/end", {"authorization": f"Bearer {grant}"}, "192.0.2.30", b"")
        self.assertEqual(self.take_call(grant)[0], 403)
        self.assertEqual(self.desk_lines()[-1]["reason"], "not_offered")
        text = json.dumps(self.lines)
        for secret in (ACCOUNT_ONE, answer["session"]["grant"], answer["media"]["grant"], grant):
            self.assertNotIn(secret, text)

    def test_no_call_that_was_not_offered_for_this_business(self):
        grant = self.lease()
        self.assertEqual(self.take_call(grant)[0], 403, "no join made")
        self.offer_join()
        self.assertTrue(self.starter.cancel_join("example", JOIN) is False)
        self.assertEqual(self.take_call(grant)[0], 403, "a cancelled event's join")
        self.offer_join(until_minutes=1)
        self.now += 120
        self.assertEqual(self.take_call(grant)[0], 403, "a call that has ended")
        for body in ({"join": JOIN, "request": RID}, {}, {"join": "dsj_x"}, {"join": JOIN, "extra": 1}):
            self.assertEqual(self.take_call(grant, body)[0], 400, body)

    def test_the_anchor_is_a_page_of_the_businesss_own_control_repository(self):
        grant = self.lease()
        self.offer_join()
        self.assertEqual(self.take_call(grant, dict(join=JOIN, anchor="github:999#4"))[0], 400)
        self.assertEqual(self.take_call(grant, dict(join=JOIN, anchor="lead:" + "0" * 32))[0], 400)
        self.assertEqual(self.take_call(grant, dict(join=JOIN, anchor=ANCHOR))[0], 200, "still offered after a refused shape")

    def test_an_owners_start_is_offered_and_taken_once(self):
        grant = self.lease()
        record = {"v": 1, "tenant": "example", "request_id": RID, "action": "start", "given_by": "acct_owner", "role": "owner", "date": "2026-12-09"}
        self.assertEqual(self.starter._carry("example", {"request_id": RID, "action": "start", "record": record, "sig": "ed25519:" + "A" * 86}),
                         "offered")
        self.assertEqual(self.relay.said[-1][1]["state"], "carried")
        self.assertEqual(self.call("GET", "offer", grant)[1]["offer"], {"kind": "request", "id": RID, "request": RID, "date": "2026-12-09"})
        status, answer = self.take_call(grant, dict(request=RID, anchor=ANCHOR))
        self.assertEqual((status, answer["call"]["kind"]), (200, "request"))
        self.assertEqual(self.relay.said[-1][1]["state"], "done")

    def test_a_sign_in_is_carried_once_its_desk_has_it_and_says_which_desk(self):
        """The command that asked reads the desk as soon as it hears a word: never before the desk is in the sign-in."""
        grant = self.lease()
        record = {"v": 1, "tenant": "example", "request_id": RID, "action": "start", "mode": "sign_in", "given_by": "acct_owner", "role": "owner"}
        asked = {"request_id": RID, "action": "start", "record": record, "sig": "ed25519:" + "A" * 86}
        before = len(self.relay.said)
        for _ in range(3):
            self.assertEqual(self.starter._carry("example", asked), "offered", "the store lists it until it is carried")
        self.assertEqual(len(self.relay.said), before)
        self.assertEqual(self.call("GET", "offer", grant)[1]["offer"]["mode"], "sign_in")
        self.assertEqual(self.take_call(grant, dict(request=RID))[0], 200)
        said = self.relay.said[-1][1]
        self.assertEqual(said["state"], "done")
        self.assertIn("always-on desk", said["line"])
        self.assertLessEqual(len(said["line"]), 200)

    def test_a_sign_in_its_desk_never_takes_ends_with_a_sentence(self):
        """The owner's command waits on this request: it hears why within two minutes, and the desk can't take it afterwards."""
        grant = self.lease()
        record = {"v": 1, "tenant": "example", "request_id": RID, "action": "start", "mode": "sign_in", "given_by": "acct_owner", "role": "owner"}
        self.starter._carry("example", {"request_id": RID, "action": "start", "record": record, "sig": "ed25519:" + "A" * 86})
        self.now += deskstarter.SIGN_IN_TAKEN_SECONDS - 1
        self.assertEqual(self.starter.untaken("example"), [])
        self.now += 1
        self.assertEqual(self.starter.untaken("another"), [], "another company's")
        self.assertEqual(self.starter.untaken("example"), [RID])
        said = self.relay.said[-1][1]
        self.assertEqual((said["state"], said["line"]), ("refused", deskstarter.SIGN_IN_NOT_TAKEN))
        self.assertLessEqual(len(said["line"]), 200)
        self.assertIsNone(self.call("GET", "offer", grant)[1]["offer"])
        self.assertEqual(self.take_call(grant, dict(request=RID))[0], 403)
        self.assertEqual(self.starter.untaken("example"), [], "said once")

    def test_one_call_at_a_time(self):
        grant = self.lease()
        self.offer_join()
        self.assertEqual(self.take_call(grant)[0], 200)
        self.starter.start_join("example", "dsj_" + "c" * 24, "2026-12-09", MEET, self.now + 3600)
        self.assertEqual(self.take_call(grant, dict(join="dsj_" + "c" * 24, anchor=ANCHOR))[0], 409)

    def test_the_calls_grants_renew_with_the_stand_by_grant_until_the_cap(self):
        grant = self.lease()
        self.offer_join(until_minutes=600)
        _status, answer = self.take_call(grant)
        session, media = answer["session"]["grant"], answer["media"]["grant"]
        cap = answer["call"]["cap_at"]
        for _ in range(int(2 * 3600 / 300) - 1):
            self.now += 300
            status, renewed = self.call("POST", "renew", grant, {"token": DESK_TOKEN, "session": session, "media": media})
            self.assertEqual(status, 200, self.desk_lines()[-1])
            self.assertIsNone(self.broker.ghost_sessions.grants.find(session, self.now), "the old session grant stops at once")
            self.assertIsNone(self.broker.media.grants.find(media, self.now))
            grant, session, media = renewed["grant"], renewed["session"]["grant"], renewed["media"]["grant"]
            self.assertLessEqual(renewed["session"]["expires_at"], min(renewed["expires_at"], cap))
        self.assertEqual(self.broker.ghost_sessions.grants.find(session, self.now).run_attempt, "1", "the same call")
        self.now = cap + 1
        status, _answer = self.call("POST", "renew", grant, {"token": DESK_TOKEN, "session": session, "media": media})
        self.assertIn(status, (403, 409), "past the cap")

    def test_a_grant_of_another_run_is_never_renewed_on_this_lease(self):
        grant = self.lease()
        self.offer_join()
        _status, answer = self.take_call(grant)
        # a ghost's own session grant (another run) cannot ride on the desk's lease
        stranger = self.broker.ghost_sessions.grants.issue("example", "777", "1", ANCHOR, self.now + 3600, self.now)
        status, _body = self.call("POST", "renew", grant, {"token": DESK_TOKEN, "session": stranger})
        self.assertEqual(status, 403)
        self.assertEqual(self.desk_lines()[-1]["reason"], "not_this_calls_session")
        self.assertIsNotNone(self.broker.ghost_sessions.grants.find(answer["session"]["grant"], self.now), "the call's own grant untouched")

    def test_the_calls_grants_stop_when_it_ends_or_its_lease_is_replaced(self):
        grant = self.lease()
        self.offer_join()
        _status, answer = self.take_call(grant)
        self.assertEqual(self.call("POST", "end", grant)[1], {"schema": 1, "ended": True})
        self.assertIsNone(self.broker.ghost_sessions.grants.find(answer["session"]["grant"], self.now))
        self.assertIsNone(self.broker.media.grants.find(answer["media"]["grant"], self.now))
        self.starter.start_join("example", "dsj_" + "d" * 24, "2026-12-09", MEET, self.now + 3600)
        status, answer = self.take_call(grant, dict(join="dsj_" + "d" * 24, anchor=ANCHOR))
        self.assertEqual(status, 200, self.desk_lines()[-1])
        self.lease()   # deskd started again: a new lease
        self.assertIsNone(self.broker.ghost_sessions.grants.find(answer["session"]["grant"], self.now), "they die with their stand-by grant")

    # ---- state, tickets, restart

    def test_the_desk_says_where_its_seat_stands(self):
        grant = self.lease()
        status, _answer = self.call("POST", "state", grant, {"seat": "signed_out", "health": "degraded", "degraded": ["chrome"], "restarts": {"chrome": 5}})
        self.assertEqual(status, 200)
        self.assertEqual(self.broker.desk_leases.states["example"]["seat"], "signed_out")
        self.assertEqual((self.desk_lines()[-1]["seat"], self.desk_lines()[-1]["degraded"]), ("signed_out", ["chrome"]))
        for bad in ({"seat": "maybe", "health": "ready"}, {"seat": "signed_in"}, {"seat": "signed_in", "health": "ready", "note": "x"},
                    {"seat": "signed_in", "health": "ready", "degraded": ["Bad Part"]}):
            self.assertEqual(self.call("POST", "state", grant, bad)[0], 400, bad)

    def test_tried_out_the_workflow_keeps_every_call_but_the_named_ones(self):
        """`meets`: one call at a time may be given to the new desk while the old one keeps the rest."""
        import dataclasses
        site = self.broker.desk_service.sites["example"]
        self.broker.desk_service.sites["example"] = dataclasses.replace(site, meets=("abc-defg-hij",))
        self.starter.named = {"example": frozenset({"abc-defg-hij"})}
        desk = f"{REPO}/.github/workflows/desk.yml@refs/heads/main"
        token = sign(claims(job_workflow_ref=desk, workflow_ref=desk))
        self.ask(token, "desk")
        self.assertNotEqual(self.last().get("reason"), "desk_is_a_service")
        self.assertEqual(self.starter.start_join("example", JOIN, "2026-12-09", "https://meet.google.com/abc-defg-hij", self.now + 3600), "offered")
        self.assertTrue(self.starter.offered(JOIN))
        status, _answer = self.broker.handle("POST", "/v1/ticket", {"authorization": f"Bearer {sign(claims(job_workflow_ref=desk, workflow_ref=desk, jti='another'))}"},
                                             "192.0.2.10", json.dumps({"purpose": "desk", "desk_request": JOIN}).encode())
        self.assertEqual((status, self.last()["reason"]), (403, "bad_desk_request"), "a workflow's run never takes the named call")
        self.assertEqual(self.take_call(self.lease())[0], 200, "the new desk does")

    def test_what_names_the_calls_and_where_the_lab_puts_the_token(self):
        def parse(**entry):
            return deskservice.parse_desk_service_config(json.dumps({"businesses": {"example": {"namespace": "business-example", "account": 1, **entry}}}), {"example"})
        self.assertEqual(parse().sites["example"].meets, ())
        self.assertEqual(parse(meets=["abc-defg-hij"]).sites["example"].meets, ("abc-defg-hij",))
        for bad in ([], "abc-defg-hij", ["https://meet.google.com/abc-defg-hij"], ["abc-defg-hij"] * 6, [1], None):
            with self.assertRaises(deskservice.DeskServiceConfigError, msg=bad):
                parse(meets=bad)
        lab = deskservice.with_lab_api(parse(), {"BROKER_K8S_TOKEN_FILE": "/var/run/secrets/k8s/token", "BROKER_K8S_CA_FILE": "/var/run/secrets/k8s/ca.crt"})
        self.assertEqual((lab.token_file, lab.ca_file, lab.api_server), ("/var/run/secrets/k8s/token", "/var/run/secrets/k8s/ca.crt", "https://kubernetes.default.svc"))
        self.assertEqual(sorted(lab.sites), ["example"])

    def test_no_workflow_run_gets_a_desk_ticket_for_a_service_desks_business(self):
        desk = f"{REPO}/.github/workflows/desk.yml@refs/heads/main"
        status, _answer = self.ask(sign(claims(job_workflow_ref=desk, workflow_ref=desk)), "desk")
        self.assertEqual(status, 403)
        self.assertEqual(self.last()["reason"], "desk_is_a_service")
        self.broker.desk_service = deskservice.DeskServiceConfig({}, "https://kubernetes.default.svc")
        self.assertEqual(self.ask(sign(claims(job_workflow_ref=desk, workflow_ref=desk, run_id="9001")), "desk")[0], 200, "the workflow path, off the service")

    def test_a_lease_and_its_call_survive_a_restart_without_a_grant_on_disk(self):
        grant = self.lease()
        self.offer_join()
        _status, answer = self.take_call(grant)
        state_dir = os.path.join(self.dir.name, "state")
        stores = {"desk_leases": self.broker.desk_leases, "sessions": self.broker.ghost_sessions.grants, "media": self.broker.media.grants}
        state = statefile.StateFile(state_dir, stores, clock=lambda: self.now)
        self.assertTrue(state.acquire())
        state.write_once()
        with open(os.path.join(state_dir, statefile.STATE_NAME), encoding="utf-8") as handle:
            raw = handle.read()
        for secret in (grant, answer["session"]["grant"], answer["media"]["grant"], ACCOUNT_ONE, DESK_TOKEN):
            self.assertNotIn(secret, raw)
        leases = deskservice.Leases()
        self.assertEqual(leases.restore(json.loads(raw)["stores"]["desk_leases"], self.now), 1)
        lease = leases.find(grant, self.now)
        self.assertEqual((lease.pod_uid, lease.call["id"], lease.call["attempt"]), (UID, JOIN, 1))


class Config(unittest.TestCase):
    def test_the_example_file_parses(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "desk-service.example.json"), encoding="utf-8") as handle:
            config = deskservice.parse_desk_service_config(handle.read(), {"example"})
        self.assertEqual(config.sites["example"].audience, "agent-broker-example")

    def test_mistakes_stop_the_broker(self):
        good = {"namespace": "business-example", "account": 1}
        for bad in ({"businesses": {"stranger": good}}, {"businesses": {"example": dict(good, audience="https://kubernetes.default.svc")}},
                    {"businesses": {"example": dict(good, account=0)}}, {"businesses": {"example": dict(good, call_hours=9)}},
                    {"businesses": {"example": dict(good, namespace="Bad_NS")}}, {"businesses": {"example": dict(good, extra=1)}},
                    {"businesses": {}, "api_server": "http://plain"}, {"other": 1}):
            with self.assertRaises(deskservice.DeskServiceConfigError, msg=bad):
                deskservice.parse_desk_service_config(json.dumps(bad), {"example"})


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


if __name__ == "__main__":
    unittest.main()
