"""The merge queue's pod in the broker (queuepod.py; docs/security.md): it
proves itself with its projected ServiceAccount token (a stand-in TokenReview),
on the routes and for the repositories its business's configuration names, and
a landing on a person's word becomes one must-see line in the store.

Run: python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import queuepod  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import RELAY_TOKEN, SessionCase  # noqa: E402,F401
from test_shift_controller import DESK, OWN, UNBOUND, FakeApiServer, projected, review_answer  # noqa: E402

AUDIENCE = "agent-broker-example-merge-queue"
QUEUE, OTHER_PLACE = projected("queue"), projected("elsewhere")
SITE = {"namespace": "merge-queue", "service_account": "merge-queue", "audience": AUDIENCE, "repositories": ["agents", "app"], "routes": ["verdict", "person_landed"],
        "time_zone": "America/Los_Angeles"}
LANDED = {"schema": 1, "key": "forge:agents!100007", "sha": "a" * 40, "approved": "b" * 40, "by": "the-owner", "title": "Workflow: pin the runner", "at": 1_798_000_000}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Queue(SessionCase):
    def setUp(self):
        super().setUp()
        self.told, self.word = [], "appended"

        def send(url, headers, body, timeout):
            self.told.append((headers["Session-Tenant"], json.loads(body)["events"]))
            return (503, b"") if self.word is None else (200, json.dumps({"receipts": [{"status": self.word}]}).encode())
        self.broker.sessions.send = send
        self.api = FakeApiServer()
        good = dict(sa="merge-queue", ns="merge-queue", audiences=(AUDIENCE,))
        self.api.answers.update({QUEUE: review_answer(**good), OTHER_PLACE: review_answer(**{**good, "ns": "merge-queue-2"}), UNBOUND: review_answer(**good, bound=False)})
        path = os.path.join(self.dir.name, "own-token")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(OWN)
        self.business = self.broker.settings.businesses[0].name
        found = queuepod.parse_queue_config(json.dumps({"businesses": {self.business: SITE}}), {self.business})
        self.broker.queue_pods = queuepod.QueueDesk(queuepod.QueueConfig(found.sites, token_file=path), review_send=self.api, clock=self.broker.clock)

    def ask(self, token=QUEUE, body=None, method="POST", **change):
        body = json.dumps({**LANDED, **change}).encode() if body is None else body
        return self.broker.handle(method, queuepod.PERSON_LANDED_ROUTE, {"authorization": f"Bearer {token}"} if token else {}, "192.0.2.9", body)[:2]

    def test_a_landing_is_one_line_in_the_store_and_the_answer_names_it(self):
        self.assertEqual(self.ask(), (200, {"schema": 1, "key": LANDED["key"], "sha": LANDED["sha"]}))
        ((tenant, (event,)),) = self.told
        self.assertEqual((tenant, event["type"], event["source"]["key"]), (self.business, "keeper.notice", "keeper/notice/person_landed/2026-12-23/" + "a" * 40))
        self.assertEqual(event["payload"]["line"], "Landed on a person's Approve, Dec 22 20:26 PST: head bbbbbbbb as aaaaaaaa, agents 100007, by the-owner. Workflow pin the runner")
        self.word = "duplicate"
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.told[0], self.told[1], "the same words, so the store takes it for the same event")

    def test_it_is_answered_only_once_the_store_has_it(self):
        for word in (None, "refused"):
            self.word = word
            self.assertEqual(self.ask()[0], 503, word)

    def test_no_other_pod_and_no_other_repository(self):
        for token in (None, DESK, OTHER_PLACE, UNBOUND, projected("nobody"), "x"):
            self.assertEqual(self.ask(token)[0], 403, token)
        self.assertEqual(self.ask(key="forge:lab-infra!7")[0], 403)
        self.api.down = True
        self.broker.queue_pods._reviewed.clear()
        self.assertEqual(self.ask()[0], 503)
        self.broker.queue_pods.config = None
        self.assertEqual(self.ask()[0], 404)
        self.assertEqual(self.told, [])

    def test_what_is_out_of_shape_is_refused(self):
        for change in (dict(schema=2), dict(schema=True), dict(key="control#7"), dict(key="forge:agents!0"), dict(sha="a" * 39), dict(approved=None), dict(by="a b"), dict(by=""),
                       dict(title="x" * 301), dict(at="now"), dict(at=True), dict(at=1), dict(more=1)):
            self.assertEqual(self.ask(change and QUEUE, **change)[0], 400, change)
        self.assertEqual((self.ask(body=b"{")[0], self.ask(body=b"[]")[0], self.ask(method="GET")[0]), (400, 400, 405))
        self.assertEqual(self.told, [])

    def test_the_title_is_words_alone_and_cut(self):
        event = queuepod.landed_event(queuepod.read_landed(json.dumps({**LANDED, "title": "@everyone <http://x|click>\n*now* " + "y" * 200}).encode()))
        line = event["payload"]["line"]
        self.assertEqual((len(line), [c for c in "@<>|*/\n" if c in line], "http" in line, line.count(".")), (160, [], True, 1))
        self.assertIn("http x click", line)
        self.assertNotIn(".com", queuepod.landed_event({**queuepod.read_landed(json.dumps(LANDED).encode()), "title": "see evil.com"})["payload"]["line"])

    def test_the_facts_never_fall_off_the_line(self):
        long = {**LANDED, "key": f"forge:{'r' * 100}!9999999999", "by": "p" * 39, "title": "t" * 300}
        line = queuepod.landed_event(queuepod.read_landed(json.dumps(long).encode()), "America/Los_Angeles")["payload"]["line"]
        self.assertLessEqual(len(line), 160)
        for fact in ("Dec 22 20:26 PST", "b" * 8, "a" * 8, "r" * 40 + " 9999999999", "p" * 24):
            self.assertIn(fact, line)

    def test_what_an_owner_chose_is_read_for_the_lane_and_for_no_one_else(self):
        """`POST /v1/sessions/owners-change`: the business's own control repository's, from its own store."""
        own, asked = self.broker.settings.businesses[0].repository.rpartition("/")[2], []
        branch, choice = "schedule-edit/ci-doctor-01234567", {"id": "cho_x", "kind": "edit_job", "detail": {}, "state": "queued"}
        given = [200, {"schema": 1, "branch": branch, "choice": choice}]
        self.broker.sessions.send = lambda url, headers, body, timeout: (asked.append((url.rpartition("/v1/")[2], headers["Session-Tenant"], json.loads(body))),
                                                                         (given[0], json.dumps(given[1]).encode()))[1]

        def ask(token=QUEUE, body=None, method="POST", **change):
            body = json.dumps({"schema": 1, "repo": own, "branch": branch, **change}).encode() if body is None else body
            return self.broker.handle(method, queuepod.OWNERS_CHANGE_ROUTE, {"authorization": f"Bearer {token}"} if token else {}, "192.0.2.9", body)[:2]

        def site(**change):
            found = queuepod.parse_queue_config(json.dumps({"businesses": {self.business: {**SITE, "repositories": [own, "app"], "routes": ["owners_change"], **change}}}), {self.business})
            self.broker.queue_pods = queuepod.QueueDesk(queuepod.QueueConfig(found.sites, token_file=self.broker.queue_pods.config.token_file), review_send=self.api, clock=self.broker.clock)
        self.assertEqual(ask()[0], 403, "its configuration does not name the route")
        site()
        self.assertEqual(ask(), (200, {"schema": 1, "branch": branch, "choice": choice}))
        self.assertEqual(asked, [("owners-change", self.business, {"schema": 1, "branch": branch})])
        given[1] = {"schema": 1, "branch": branch, "choice": None}
        self.assertEqual(ask(), (200, given[1]))
        asked.clear()
        for token in (None, DESK, OTHER_PLACE, UNBOUND, projected("nobody"), "x"):
            self.assertEqual(ask(token)[0], 403, token)
        for repo in ("app", "lab-infra", "", "other/" + own):
            self.assertEqual(ask(repo=repo)[0], 403, repo)
        for change in (dict(schema=2), dict(more=1), dict(branch=""), dict(branch=None), dict(branch="x" * 201), dict(repo=None)):
            self.assertEqual(ask(**change)[0], 400, change)
        self.assertEqual((ask(body=b"{")[0], ask(body=b"[]")[0], ask(method="GET")[0]), (400, 400, 405))
        self.assertEqual(self.broker.body_limit("POST", queuepod.OWNERS_CHANGE_ROUTE), 1024)
        site(repositories=["app"])
        self.assertEqual(ask()[0], 403)
        self.assertEqual(asked, [], "the store is asked by no refused one")
        site()
        for status, said in ((503, {}), (404, {}), (200, {}), (200, {"schema": 1, "branch": "schedule-edit/other-01234567", "choice": choice})):
            given[:] = [status, said]
            self.assertEqual(ask()[0], 503, (status, said))

    def test_each_route_is_named_for_the_pod(self):
        self.assertEqual(self.broker.prove_queue_pod(f"Bearer {QUEUE}", "verdict", 0), queuepod.QueuePod(self.business, ("agents", "app"), "shift-controller-7d9f-abcde", "America/Los_Angeles"))
        found = queuepod.parse_queue_config(json.dumps({"businesses": {self.business: {**SITE, "routes": ["verdict"]}}}), {self.business})
        self.broker.queue_pods.config = queuepod.QueueConfig(found.sites, token_file=self.broker.queue_pods.config.token_file)
        self.broker.queue_pods._reviewed.clear()
        self.assertEqual(self.ask()[0], 403)
        with self.assertRaises(broker.Refused) as no:
            self.broker.prove_queue_pod(f"Bearer {QUEUE}", "person_landed", 0)
        self.assertEqual(no.exception.reason, "queue_route_not_allowed")

    def test_a_mistake_in_the_configuration_is_said(self):
        for change in (dict(namespace="A"), dict(service_account=None), dict(audience="kubernetes"), dict(repositories="agents"), dict(repositories=["a/b"]), dict(routes=[]),
                       dict(routes=["everything"]), dict(time_zone="Moon/Base"), dict(more=1),
                       dict(control_repositories="agents"), dict(control_repositories=["other"]), dict(control_repositories=["agents", "agents"])):
            with self.assertRaises(queuepod.QueueConfigError, msg=change):
                queuepod.parse_queue_config(json.dumps({"businesses": {"b": {**SITE, **change}}}), {"b"})
        twice = {"businesses": {"x": SITE, "y": {**SITE, "audience": "another"}}}
        with self.assertRaisesRegex(queuepod.QueueConfigError, "of its own"):
            queuepod.parse_queue_config(json.dumps(twice), {"x", "y"})
        named = queuepod.landed_event({**queuepod.read_landed(json.dumps(LANDED).encode()), "by": "evil.com", "repo": "bad.com_x"})["payload"]["line"]
        self.assertIn("bad com x 100007, by evil com. ", named)
        for text in ("{", "[]", '{"businesses": {"x": {}}}', '{"businesses": {}, "api_server": "http://x"}'):
            with self.assertRaises(queuepod.QueueConfigError, msg=text):
                queuepod.parse_queue_config(text, {"b"})
        two = {"b": SITE, "c": SITE}
        with self.assertRaises(queuepod.QueueConfigError):
            queuepod.parse_queue_config(json.dumps({"businesses": two}), {"b", "c"})


if __name__ == "__main__":
    unittest.main()
