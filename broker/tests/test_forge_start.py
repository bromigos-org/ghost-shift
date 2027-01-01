"""forgestart.py: the one function that starts a workflow on the lab forge
(docs/events.md, "Runs the engine starts on the forge"), its setting, and the
signed webhook that asks for a site's preview. No network."""

import base64
import copy
import http.client as http_client
import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forgehooks  # noqa: E402
import relay  # noqa: E402
import test_forge_hooks as hooks  # noqa: E402
from forgestart import ENGINE, MAX_QUEUED, STARTS, ForgeStarter, pull_of  # noqa: E402

URL = "http://forgejo-http.forgejo-acme.svc.cluster.local:3000"
PASSWORD = "p" * 32


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        os.makedirs(os.path.join(self.dir, "acme"))
        self.account(ENGINE)
        self.sent, self.lines, self.answers, self.now = [], [], [(201, b'{"id": 41, "run_number": 3, "jobs": ["head"]}')], 0.0

    def account(self, name):
        for file, value in (("username", name), ("password", PASSWORD), (forgehooks.SECRET_FILE, hooks.SECRET)):
            with open(os.path.join(self.dir, "acme", file), "w", encoding="ascii") as handle:
                handle.write(value)

    def http(self, method, url, headers, body, timeout):
        self.sent.append((method, url, headers, json.loads(body)))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def starter(self, allowed=None):
        made = ForgeStarter({"acme": URL}, self.dir, {"acme": {"site-preview": ["acme/Site"]}} if allowed is None else allowed, self.http,
                            lambda **fields: self.lines.append(fields), clock=lambda: self.now)
        made.thread = threading.current_thread()      # the tests step it themselves
        return made


class Starting(Case):
    def test_it_starts_mains_workflow_as_the_engine_and_says_which_run(self):
        self.assertEqual(self.starter().start("acme", "site-preview", "acme/site", {"pr": "12"}), ("started", 41))
        ((method, url, headers, body),) = self.sent
        self.assertEqual((method, url), ("POST", f"{URL}/api/v1/repos/acme/site/actions/workflows/site-preview.yml/dispatches"))
        self.assertEqual(body, {"ref": "main", "inputs": {"pr": "12"}, "return_run_info": True})
        self.assertEqual(headers["Authorization"], "Basic " + base64.b64encode(f"{ENGINE}:{PASSWORD}".encode()).decode())
        self.assertNotIn("Sudo", headers)

    def test_only_a_listed_repository_and_kind_and_only_the_inputs_named(self):
        start = self.starter().start
        for args in (("acme", "site-preview", "acme/other", {"pr": "1"}), ("acme", "model-run", "acme/site", {"pr": "1"}), ("other", "site-preview", "acme/site", {"pr": "1"}),
                     ("acme", "site-preview", None, {"pr": "1"})):
            self.assertEqual(start(*args), ("not_allowed", 0), args)
        for inputs in ({}, {"pr": 1}, {"pr": "0"}, {"pr": "1\n"}, {"pr": "1; id"}, {"pr": "\u0661"}, {"pr": "12345678"}, {"pr": "1", "sha": "a"}, {"sha": "1"}, None):
            self.assertEqual(start("acme", "site-preview", "acme/site", inputs), ("bad_inputs", 0), inputs)
        self.assertEqual(self.sent, [])

    def test_the_media_kind_takes_the_ids_of_pictures_and_nothing_else(self):
        start = self.starter({"acme": {"media": ["acme/app"]}}).start
        for bad in ("", "*", "play-*", "a,", ",a", "a,,b", "a b", "a\n", "A", "../a", "a;b", "$(id)", "a" * 61, ",".join(["a"] * 201)):
            self.assertEqual(start("acme", "media", "acme/app", {"only": bad}), ("bad_inputs", 0), bad)
        self.assertEqual(start("acme", "site-preview", "acme/app", {"pr": "1"}), ("not_allowed", 0), "one kind never allows another")
        self.assertEqual(self.sent, [])
        ids = ",".join(["play-phone-01-home", "desk.wall_2"] + ["a" * 60] * 198)
        self.assertEqual(start("acme", "media", "acme/app", {"only": ids}), ("started", 41))
        ((_method, url, _headers, body),) = self.sent
        self.assertEqual((url, body["ref"], body["inputs"]), (f"{URL}/api/v1/repos/acme/app/actions/workflows/media-reshoot.yml/dispatches", "main", {"only": ids}))

    def test_no_other_account_starts_one(self):
        for name in ("forge-admin", "ghost-builder", "forgejo-actions"):
            self.account(name)
            self.assertEqual(self.starter().start("acme", "site-preview", "acme/site", {"pr": "1"}), ("wrong_account", 0))
        os.unlink(os.path.join(self.dir, "acme", "username"))
        self.assertEqual(self.starter().start("acme", "site-preview", "acme/site", {"pr": "1"}), ("no_account", 0))
        self.assertEqual(self.sent, [])

    def test_what_the_forge_answers(self):
        for answer, said in (((204, b""), ("started", 0)), ((201, b"not json"), ("started", 0)), ((201, b'{"id": "x"}'), ("started", 0)), ((201, b"[]"), ("started", 0)),
                             ((403, b""), ("refused", 0)), ((404, b""), ("no_workflow", 0)), ((400, b""), ("status", 0)), ((502, b""), ("away", 0)), (OSError("x"), ("away", 0))):
            self.answers = [answer]
            self.assertEqual(self.starter().start("acme", "site-preview", "acme/site", {"pr": "1"}), said, answer)

    def test_every_kind_takes_patterned_inputs_and_mains_copy_only(self):
        for kind, what in STARTS.items():
            self.assertEqual(what.ref, "main", kind)
            for name, pattern in what.inputs.items():
                for free in ("a b", "it's a ticket's title", "x" * 200, ""):
                    self.assertIsNone(__import__("re").fullmatch(pattern, free), (kind, name))


class Queue(Case):
    def step(self, made):
        job, _left = made.due()
        self.assertIsNotNone(job)
        made.do(job)

    def test_a_forge_that_is_away_is_asked_twice_more_and_holds_up_no_other(self):
        made = self.starter()
        self.answers = [OSError("x"), (201, b'{"id": 5}'), OSError("x"), OSError("x")]
        self.assertEqual(made.later("acme", "site-preview", "acme/site", {"pr": "1"}), "queued")
        self.step(made)
        self.assertEqual(made.due(), (None, 15))
        self.assertEqual(made.later("acme", "site-preview", "acme/site", {"pr": "2"}), "queued")
        self.step(made)
        self.assertEqual([(line["result"], line["inputs"]["pr"], line["again"], line["run"]) for line in self.lines], [("away", "1", True, None), ("started", "2", None, 5)])
        self.now = 15
        self.step(made)
        self.assertEqual(made.due(), (None, 90))
        self.now = 105
        self.step(made)
        self.assertEqual([(line["result"], line["again"]) for line in self.lines[2:]], [("away", True), ("away", None)])
        self.assertEqual(made.due(), (None, None))

    def test_nothing_is_queued_that_may_not_start_or_does_not_fit(self):
        made = self.starter()
        self.assertEqual(made.later("acme", "site-preview", "acme/other", {"pr": "1"}), "not_allowed")
        self.assertEqual(made.later("acme", "site-preview", "acme/site", {"pr": "a ticket's words"}), "bad_inputs")
        self.assertEqual((made.jobs, self.lines), ([], []))
        for _ in range(MAX_QUEUED):
            made.later("acme", "site-preview", "acme/site", {"pr": "1"})
        self.assertEqual(made.later("acme", "site-preview", "acme/site", {"pr": "2"}), "full")

    def test_inputs_changed_after_the_call_change_nothing(self):
        made, inputs = self.starter(), {"pr": "1"}
        made.later("acme", "site-preview", "acme/site", inputs)
        inputs["pr"] = "a secret"
        self.step(made)
        self.assertEqual(self.sent[0][3]["inputs"], {"pr": "1"})

    def test_a_refusal_is_not_tried_again_and_no_log_holds_the_account(self):
        made = self.starter()
        self.answers = [(403, b"")]
        made.later("acme", "site-preview", "acme/site", {"pr": "1"})
        self.step(made)
        self.assertEqual(made.jobs, [])
        for secret in (PASSWORD, base64.b64encode(f"{ENGINE}:{PASSWORD}".encode()).decode()):
            self.assertNotIn(secret, json.dumps(self.lines))

    def test_an_answer_that_broke_off_is_tried_again(self):
        def http(*_args):
            raise http_client.IncompleteRead(b"")
        made = ForgeStarter({"acme": URL}, self.dir, {"acme": {"site-preview": ["acme/site"]}}, http, lambda **fields: self.lines.append(fields))
        made._put(0, "acme", "site-preview", "acme/site", {"pr": "1"}, 0)
        end = time.monotonic() + 20
        while not self.lines and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((self.lines[0]["result"], self.lines[0]["again"]), ("away", True))

    def test_a_log_that_fails_does_not_end_the_thread(self):
        done = []

        def log(**fields):
            done.append(fields)
            if len(done) < 3:
                raise OSError("no log")
        made = ForgeStarter({"acme": URL}, self.dir, {"acme": {"site-preview": ["acme/site"]}}, lambda *_args: (201, b'{"id": 1}'), log)
        for n in ("1", "2"):
            made.later("acme", "site-preview", "acme/site", {"pr": n})
        end = time.monotonic() + 20
        while len(done) < 3 and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual([line["result"] for line in done], ["started", "failed", "started"])
        self.assertTrue(made.thread.is_alive())

    def test_the_thread_starts_every_one_that_many_ask_for_at_once(self):
        seen, lock = [], threading.Lock()

        def http(method, url, headers, body, timeout):
            with lock:
                seen.append(json.loads(body)["inputs"]["pr"])
                first = len(seen) == 1
            if first:
                raise OSError("away")       # its retry waits 15 s and must hold up nothing
            return 201, b'{"id": 1}'
        # A clock that stands still: the second try never comes due, however slow this machine is.
        made = ForgeStarter({"acme": URL}, self.dir, {"acme": {"site-preview": ["acme/site"]}}, http, lambda **fields: self.lines.append(fields), clock=lambda: 0.0)

        def ask(base):
            for n in range(1, 21):
                while made.later("acme", "site-preview", "acme/site", {"pr": str(base * 100 + n)}) == "full":
                    time.sleep(0.001)
        threads = [threading.Thread(target=ask, args=(base,)) for base in range(1, 16)]
        # The one that is tried again first, while there is room for its second try.
        self.assertEqual(made.later("acme", "site-preview", "acme/site", {"pr": "1"}), "queued")
        end = time.monotonic() + 20
        while not self.lines and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((self.lines[0]["result"], self.lines[0]["again"]), ("away", True))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        end = time.monotonic() + 20
        while len(self.lines) < 301 and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((len(seen), len(set(seen))), (301, 301))
        self.assertEqual(sum(line["result"] == "started" for line in self.lines), 300)
        self.assertEqual(len(made.jobs), 1)


class Setting(unittest.TestCase):
    def parse(self, **entry):
        return relay.parse_events_config(json.dumps({"businesses": {"acme": {"sources": [], "mirror": "http://git-mirror.git-mirror-acme.svc.cluster.local:8081", "forge": URL, **entry}}}), {"acme"})

    def test_off_without_it_and_strict_with_it(self):
        self.assertEqual(self.parse().forge_starts, {})
        self.assertEqual(self.parse(forge_starts={"site-preview": ["Acme/Site", "acme/site"]}).forge_starts, {"acme": {"site-preview": ("acme/site",)}})
        for bad in ({}, [], True, {"other": ["acme/site"]}, {"site-preview": []}, {"site-preview": "acme/site"}, {"site-preview": ["site"]}, {"site-preview": [1]}, {"site-preview": ["a/b/c"]}, {"site-preview": ["acme-work/site"]}, {"site-preview": ["Acme-Work/site"]}):
            with self.assertRaises(relay.EventsConfigError, msg=str(bad)):
                self.parse(forge_starts=bad)
        with self.assertRaises(relay.EventsConfigError):
            relay.parse_events_config(json.dumps({"businesses": {"acme": {"sources": [], "forge_starts": {"site-preview": ["acme/site"]}}}}), {"acme"})


class FromTheWebhook(Case):
    def setUp(self):
        super().setUp()
        self.intake = hooks.Intake()
        self.intake.setUp()
        self.addCleanup(self.intake.doCleanups)
        self.made = self.starter({"acme": {"site-preview": ["acme/site"]}})
        self.intake.hooks.starter = self.made

    def delivery(self, event_type="pull_request", action="opened", name="acme/site", **pull):
        found = copy.deepcopy(hooks.real("pull_request", "opened"))
        found["headers"]["x-forgejo-event-type"] = event_type
        found["body"]["action"] = action
        found["body"]["repository"]["full_name"] = name
        found["body"]["pull_request"].update(pull)
        return found

    def queued(self):
        out = [job[2:6] for job in sorted(self.made.jobs)]
        self.made.jobs.clear()
        return out

    def test_a_pull_request_opened_or_pushed_to_starts_its_preview(self):
        for event_type, action in (("pull_request", "opened"), ("pull_request", "reopened"), ("pull_request_sync", "synchronized")):
            self.assertEqual(self.intake.post(self.delivery(event_type, action, number=12)), forgehooks.OK)
            self.assertEqual(self.queued(), [("acme", "site-preview", "acme/site", {"pr": "12"})], action)
        self.assertEqual(len(self.intake.events()), 3)

    def test_nothing_else_starts_one(self):
        for delivery in (self.delivery(action="closed"), self.delivery(action="edited"), self.delivery(state="closed"), self.delivery(name="acme/other"), self.delivery(name="acme-work/site"),
                         self.delivery("pull_request", "synchronized"), self.delivery("push", "opened"), self.delivery(number="12"), self.delivery(number=True), hooks.real("push")):
            self.intake.post(delivery)
            self.assertEqual(self.queued(), [])
        self.assertEqual(self.intake.post(self.delivery(), secret="x" * 40), forgehooks.FORBIDDEN)
        self.assertEqual(self.queued(), [])

    def test_the_same_delivery_again_starts_nothing(self):
        for _ in range(3):
            self.assertEqual(self.intake.post(self.delivery(number=12)), forgehooks.OK)
        self.assertEqual(len(self.queued()), 1)

    def test_a_rule_that_fails_does_not_lose_the_start(self):
        class Router:
            def route(self, *_args):
                raise RuntimeError("a rule")
        self.intake.hooks.router = Router()
        with self.assertRaises(RuntimeError):
            self.intake.post(self.delivery(number=12))
        self.assertEqual(self.queued(), [("acme", "site-preview", "acme/site", {"pr": "12"})])

    def test_a_full_queue_is_said_and_the_event_kept(self):
        for _ in range(MAX_QUEUED):
            self.made.later("acme", "site-preview", "acme/site", {"pr": "1"})
        self.assertEqual(self.intake.post(self.delivery()), forgehooks.OK)
        self.assertEqual(len(self.intake.events()), 1)
        self.assertIn(("dropped", "start_full"), [(line.get("decision"), line.get("reason")) for line in self.intake.broker.lines])

    def test_without_it_every_event_is_as_before(self):
        self.assertEqual(self.intake.post(hooks.real("pull_request", "opened")), forgehooks.OK)
        self.assertEqual((len(self.intake.events()), self.queued()), (1, []))
        self.intake.hooks.starter = None
        self.assertEqual(self.intake.post(self.delivery()), forgehooks.OK)
        self.assertEqual((len(self.intake.events()), self.queued()), (2, []))

    def test_a_body_that_is_no_pull_request(self):
        for data in ({}, {"action": "opened"}, {"action": "opened", "pull_request": [], "repository": {}}, {"action": "opened", "pull_request": {"state": "open", "number": 1}, "repository": {"full_name": 3}}):
            self.assertIsNone(pull_of("pull_request", data))


if __name__ == "__main__":
    unittest.main()
