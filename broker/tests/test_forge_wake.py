"""The lab forge's sync (broker/forgewake.py; docs/events.md, "The lab
forge"): a business whose events entry names its own forge (beside its git
mirror) has the forge's copy of every repository the mirror is woken for
synced a little later, off the event's path, once while queued, as the
forge's engine account read from a file. Without the key nothing happens;
any other forge address, or a forge without a mirror, is refused at start.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import forgewake  # noqa: E402
import relay  # noqa: E402
from test_mirror_wake import URL as MIRROR, Waker  # noqa: E402
from test_relay import GITHUB, Case, Relay, item  # noqa: E402

FORGE = "http://forgejo-http.forgejo-acme.svc.cluster.local:3000"
PASSWORD = "p" * 40


def config_with_forge(forge=FORGE, mirror=MIRROR):
    entry = {"sources": [GITHUB], "forge": forge}
    if mirror:
        entry["mirror"] = mirror
    return json.dumps({"relay": "https://events.example.org", "businesses": {"acme": entry}})


class Syncs:
    """Collects syncs instead of sending them."""

    def __init__(self):
        self.synced = []

    def sync(self, business, repo):
        self.synced.append((business, repo))
        return True


class Parsing(unittest.TestCase):
    def test_only_the_businesss_own_forge_and_only_with_its_mirror(self):
        self.assertEqual(relay.parse_events_config(config_with_forge(), {"acme"}).forges, {"acme": FORGE})
        for bad in ("http://forgejo-http.forgejo-other.svc.cluster.local:3000", "https://forgejo-http.forgejo-acme.svc.cluster.local:3000",
                    "http://forgejo-http.forgejo-acme.svc.cluster.local:3001", "http://evil.example/forgejo-http.forgejo-acme.svc:3000", 5):
            with self.assertRaises(relay.EventsConfigError, msg=bad):
                relay.parse_events_config(config_with_forge(bad), {"acme"})
        with self.assertRaises(relay.EventsConfigError):
            relay.parse_events_config(config_with_forge(mirror=None), {"acme"})

    def test_off_without_the_key(self):
        cfg = relay.parse_events_config(json.dumps({"relay": "https://events.example.org",
                                                    "businesses": {"acme": {"sources": [GITHUB], "mirror": MIRROR}}}), {"acme"})
        self.assertEqual(cfg.forges, {})
        self.assertIsNone(relay.Router(object(), cfg, direct=object()).forge)


class Routed(Case):
    def test_each_mirror_wake_also_syncs_the_forge_and_an_issue_does_neither(self):
        waker, syncs = Waker(), Syncs()
        follower = self.follower(Relay([item("d1", "push", "acme/app"), dict(item("d2", "issues.opened", "acme/app#3"), seq=2)]),
                                 text=config_with_forge())
        follower.router.mirror, follower.router.forge = waker, syncs
        self.assertEqual(follower.once("acme"), "pulled")
        self.assertEqual(syncs.synced, waker.woken)
        self.assertEqual(syncs.synced, [("acme", "acme/app")])


class Sending(unittest.TestCase):
    def setUp(self):
        self.sent, self.lines, self.status, self.now = [], [], 200, 1000.0
        self.dir = self.enterContext(tempfile.TemporaryDirectory())
        os.makedirs(os.path.join(self.dir, "acme"))
        for name, value in (("username", "forge-engine"), ("password", PASSWORD)):
            with open(os.path.join(self.dir, "acme", name), "w") as handle:
                handle.write(value + "\n")

    def http(self, method, url, headers, body, timeout):
        if self.status is None:
            raise OSError("refused")
        self.sent.append((method, url, headers, body))
        return self.status, b""

    def syncer(self, forge_dir=None):
        slept = []
        syncer = forgewake.ForgeSyncer({"acme": FORGE}, self.dir if forge_dir is None else forge_dir, self.http,
                                       lambda **f: self.lines.append(f), clock=lambda: self.now, sleep=slept.append)
        syncer.thread = "started"  # no thread: stepped by hand below
        return syncer, slept

    def test_one_sync_after_the_delay_as_the_engine_account_and_once_while_queued(self):
        syncer, slept = self.syncer()
        self.assertTrue(syncer.sync("acme", "acme/app"))
        self.assertFalse(syncer.sync("acme", "acme/app"))
        self.assertFalse(syncer.sync("other", "acme/app"))
        self.now += 5
        self.assertEqual(syncer.step(), ("acme", "acme/app", "asked"))
        self.assertEqual(slept, [forgewake.DELAY_SECONDS - 5])
        method, url, headers, body = self.sent[0]
        self.assertEqual((method, url, body), ("POST", FORGE + "/api/v1/repos/acme/app/mirror-sync", b""))
        self.assertTrue(headers["Authorization"].startswith("Basic "))
        self.assertNotIn(PASSWORD, json.dumps(self.lines))
        self.assertTrue(syncer.sync("acme", "acme/app"))

    def test_no_account_away_or_refused_is_a_word_never_a_retry(self):
        syncer, _ = self.syncer(forge_dir="")
        self.assertEqual(syncer.send("acme", "acme/app"), "no_account")
        self.assertEqual(self.sent, [])
        syncer, _ = self.syncer()
        self.status = None
        self.assertEqual(syncer.send("acme", "acme/app"), "away")
        for status, word in ((401, "refused"), (404, "no_copy"), (500, "status")):
            self.status = status
            self.assertEqual(syncer.send("acme", "acme/app"), word)
        self.assertTrue(syncer.queue.empty())

    def test_a_malformed_account_is_no_account(self):
        with open(os.path.join(self.dir, "acme", "password"), "w") as handle:
            handle.write("short")
        self.assertIsNone(forgewake.account(self.dir, "acme"))
        self.assertIsNone(forgewake.account(self.dir, "other"))

    # Forgejo 15.0.13's answers to GET .../sync_fork (2026-12-17): the same commit, behind, and with a commit of
    # its own, which says 0 behind however far the mirror has gone.
    SAME = {"allowed": False, "fork_commit": "a" * 40, "base_commit": "a" * 40, "commits_behind": 0}
    BEHIND = {"allowed": True, "fork_commit": "a" * 40, "base_commit": "b" * 40, "commits_behind": 2}
    OWN = {"allowed": False, "fork_commit": "c" * 40, "base_commit": "b" * 40, "commits_behind": 0}

    def following(self, answers, work=None):
        """Every step of one sync with the working copy following: when each ran, and its word."""
        left = list(answers)

        def http(method, url, headers, body, timeout):
            self.sent.append((method, url.split("/api/v1/repos/")[1]))
            if method == "GET":
                return 200, json.dumps(left.pop(0)).encode()
            return (204 if url.endswith("/sync_fork") else 200), b""

        def sleep(seconds):
            self.now += seconds
        syncer = forgewake.ForgeSyncer({"acme": FORGE}, self.dir, http, lambda **f: self.lines.append(f), clock=lambda: self.now, sleep=sleep,
                                       work={"acme": None} if work is None else work)
        syncer.thread = "started"
        syncer.sync("acme", "acme/app")
        done = []
        while not syncer.queue.empty():
            word = syncer.step()[2]
            done.append((self.now - 1000.0 - forgewake.DELAY_SECONDS, word))
        return done

    def test_the_working_copy_follows_once_the_forge_has_pulled(self):
        self.assertEqual(self.following([self.SAME, self.BEHIND]), [(0, "asked"), (10, "level"), (30, "followed")])
        self.assertEqual(self.sent, [("POST", "acme/app/mirror-sync"), ("GET", "acme-work/app/sync_fork"), ("GET", "acme-work/app/sync_fork"),
                                     ("POST", "acme-work/app/sync_fork")])

    def test_nothing_to_bring_ends_after_the_last_look(self):
        self.assertEqual(self.following([self.SAME] * 3), [(0, "asked"), (10, "level"), (30, "level"), (90, "level")])

    def test_a_working_copy_with_commits_of_its_own_is_said_and_never_written(self):
        self.assertEqual(self.following([self.OWN] * 3), [(0, "asked"), (10, "apart"), (30, "apart"), (90, "diverged")])
        self.assertNotIn(("POST", "acme-work/app/sync_fork"), self.sent)

    def test_the_moment_between_landing_there_and_on_github_is_not_said(self):
        self.assertEqual(self.following([self.OWN, self.SAME, self.SAME])[-1], (90, "level"))

    def test_an_answer_that_is_not_understood_is_never_level(self):
        for odd in ({}, {"allowed": True}, {**self.SAME, "fork_commit": "", "base_commit": ""}, []):
            self.assertEqual(self.following([odd])[-1], (10, "status"), odd)
            self.now = 1000.0

    def test_only_where_the_ghosts_work_is_on(self):
        for work in ({"other": None}, {"acme": frozenset({"acme/else"})}):
            self.assertEqual(self.following([], work=work), [(0, "asked")])
            self.now = 1000.0
        config = json.loads(config_with_forge())
        config["businesses"]["acme"]["forge_work"] = ["acme/App"]
        router = relay.Router(object(), relay.parse_events_config(json.dumps(config), {"acme"}), direct=object())
        self.assertEqual([router.forge.works("acme", repo) for repo in ("acme/app", "acme/other")], [True, False])


if __name__ == "__main__":
    unittest.main()
