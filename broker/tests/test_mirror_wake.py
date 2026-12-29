"""The git mirror's wake (broker/mirrorwake.py; docs/events.md, "The git
mirror"): a business whose events entry names its own mirror has the
repository of every GitHub event that can mean new commits fetched there,
off the event's path, once while queued, and nothing but the repository's
name is sent. Any other mirror address is refused at start.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mirrorwake  # noqa: E402
import relay  # noqa: E402
from test_relay import GITHUB, Case, Relay, item  # noqa: E402

URL = "http://git-mirror.git-mirror-acme.svc.cluster.local:8081"


def config_with_mirror(mirror=URL):
    return json.dumps({"relay": "https://events.example.org", "businesses": {"acme": {"sources": [GITHUB], "mirror": mirror}}})


class Waker:
    """Collects wakes instead of sending them."""

    def __init__(self):
        self.woken = []

    def wake(self, business, repo):
        self.woken.append((business, repo))
        return True


class Parsing(unittest.TestCase):
    def test_only_the_businesss_own_mirror(self):
        cfg = relay.parse_events_config(config_with_mirror(), {"acme"})
        self.assertEqual(cfg.mirrors, {"acme": URL})
        self.assertEqual(relay.parse_events_config(config_with_mirror("http://git-mirror.git-mirror-acme.svc:8081"), {"acme"}).mirrors["acme"],
                         "http://git-mirror.git-mirror-acme.svc:8081")
        for bad in ("http://git-mirror.git-mirror-other.svc.cluster.local:8081", "https://git-mirror.git-mirror-acme.svc.cluster.local:8081",
                    "http://git-mirror.git-mirror-acme.svc.cluster.local:8080", "http://evil.example/git-mirror.git-mirror-acme.svc:8081", 5):
            with self.assertRaises(relay.EventsConfigError, msg=bad):
                relay.parse_events_config(config_with_mirror(bad), {"acme"})

    def test_none_without_the_key(self):
        cfg = relay.parse_events_config(json.dumps({"relay": "https://events.example.org", "businesses": {"acme": {"sources": [GITHUB]}}}), {"acme"})
        self.assertEqual(cfg.mirrors, {})
        self.assertIsNone(relay.Router(object(), cfg, direct=object()).mirror)

    def test_the_repository_of_a_subject(self):
        self.assertEqual(mirrorwake.repo_of("acme/app"), "acme/app")
        self.assertEqual(mirrorwake.repo_of("acme/app#12"), "acme/app")
        self.assertEqual(mirrorwake.repo_of("acme/app@abc1234"), "acme/app")
        for bad in ("acme", "acme/app/x", "acme/../x", "acme/app.git", "acme/app x", None, 5):
            self.assertIsNone(mirrorwake.repo_of(bad), bad)

    def test_which_types_wake(self):
        for kind in ("push", "pull_request.closed", "pull_request.opened", "check_suite.completed", "release.published", "create", "delete"):
            self.assertTrue(mirrorwake.wanted(kind), kind)
        for kind in ("issues.opened", "issues.labeled", "incident.opened", "pushy", None):
            self.assertFalse(mirrorwake.wanted(kind), kind)


class Routed(Case):
    def test_a_github_event_wakes_its_repository_and_an_issue_does_not(self):
        waker = Waker()
        follower = self.follower(Relay([item("d1", "check_suite.completed", "acme/app#12"), dict(item("d2", "issues.opened", "acme/app#3"), seq=2),
                                        dict(item("d3", "pull_request.closed", "acme/web#4"), seq=3)]), text=config_with_mirror())
        follower.router.mirror = waker
        self.assertEqual(follower.once("acme"), "pulled")
        self.assertEqual(waker.woken, [("acme", "acme/app"), ("acme", "acme/web")])

    def test_a_duplicate_wakes_nothing(self):
        waker = Waker()
        follower = self.follower(Relay([item("d1")]), text=config_with_mirror())
        follower.router.mirror = waker
        follower.once("acme")
        follower.cursors["acme"] = 0
        follower.http = Relay([item("d1")])
        follower.once("acme")
        self.assertEqual(waker.woken, [("acme", "acme/app")])


class Sending(unittest.TestCase):
    def setUp(self):
        self.sent, self.lines, self.status = [], [], 202

    def http(self, method, url, headers, body, timeout):
        if self.status is None:
            raise OSError("refused")
        self.sent.append((method, url, json.loads(body), timeout))
        return self.status, b"{}"

    def test_one_post_with_the_name_alone_and_once_while_queued(self):
        waker = mirrorwake.MirrorWaker({"acme": URL}, self.http, lambda **f: self.lines.append(f))
        waker.thread = "started"  # no thread: sent by hand below
        self.assertTrue(waker.wake("acme", "acme/app"))
        self.assertFalse(waker.wake("acme", "acme/app"))
        self.assertFalse(waker.wake("other", "acme/app"))
        self.assertEqual(waker.send(*waker.queue.get_nowait()), "queued")
        self.assertEqual(self.sent, [("POST", URL + "/v1/fetch", {"repo": "acme/app"}, mirrorwake.TIMEOUT_SECONDS)])
        self.assertTrue(waker.wake("acme", "acme/app"))

    def test_an_away_mirror_is_a_word_never_a_retry(self):
        waker = mirrorwake.MirrorWaker({"acme": URL}, self.http, lambda **f: self.lines.append(f))
        self.status = None
        self.assertEqual(waker.send("acme", "acme/app"), "away")
        self.status = 404
        self.assertEqual(waker.send("acme", "acme/app"), "refused")
        self.assertTrue(waker.queue.empty())


if __name__ == "__main__":
    unittest.main()
