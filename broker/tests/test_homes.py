"""Where each repository lives, as the tick says it (homes.py;
docs/security.md, "Where a repository lives").

    python3 -m unittest discover -s broker/tests -p 'test_homes.py' -v
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import homes  # noqa: E402
import test_broker  # noqa: E402
from test_broker import KEYS, NOW, REPO, Source, claims, jwks, sign, tick_claims  # noqa: E402
from test_holds import CONFIG_A  # noqa: E402

OWNER = REPO.split("/")[0]


def setUpModule():
    test_broker.setUpModule()


class Answers(unittest.TestCase):
    def setUp(self):
        self.homes = homes.Homes({"example": "Example-Org", "other": "other-org"})

    def of(self, repository, business="example", now=NOW):
        return self.homes.home_of(business, repository, now)

    def test_nothing_was_ever_said(self):
        self.assertIsNone(self.of("example-org/app"))
        self.assertFalse(self.homes.told("example"))

    def test_a_listed_one_lives_where_the_tick_said(self):
        self.homes.replace("example", {"app": "forge", "site": "github"}, 5, NOW)
        self.assertEqual((self.of("example-org/app"), self.of("Example-Org/APP"), self.of("example-org/site")), ("forge", "forge", "github"))
        self.assertTrue(self.homes.told("example"))
        # Only its own: not another owner's of the same name, not another business's, not half a name.
        for repository, business in (("other-org/app", "example"), ("example-org/app", "other"), ("app", "example"), ("example-org/", "example"),
                                     ("example-org/app/x", "example"), ("example-org-work/app", "example")):
            with self.subTest(repository=repository, business=business):
                self.assertIsNone(self.of(repository, business))

    def test_the_places_a_reading_run_is_told(self):
        self.assertIsNone(self.homes.places("example", NOW), "no tick said it")
        self.homes.replace("example", {"app": "github", "site": "github"}, 5, NOW)
        self.assertIsNone(self.homes.places("example", NOW), "none has moved")
        self.homes.replace("example", {"app": "forge", "site": "github"}, 6, NOW)
        self.assertEqual(self.homes.places("example", NOW), {"owner": "example-org", "github": ["site"], "forge": ["app"]})
        late = NOW + homes.MAX_AGE_SECONDS
        self.assertEqual(self.homes.places("example", late), {"owner": "example-org", "github": [], "forge": ["app"]}, "an old word: nothing is known to be at GitHub")
        self.homes.replace("example", {"site": "github"}, 7, NOW)
        self.assertEqual(self.homes.places("example", NOW)["forge"], ["app"], "its entry taken out is not a move back")
        self.homes.replace("example", None, 8, NOW)
        self.assertEqual(self.homes.places("example", NOW), {"owner": "example-org", "github": [], "forge": ["app"]})
        self.homes.replace("example", {"app": "github", "site": "github"}, 9, NOW)
        self.assertIsNone(self.homes.places("example", NOW), "back")

    def test_one_that_is_not_listed_is_on_github_only_while_none_has_moved(self):
        self.homes.replace("example", {"site": "github"}, 5, NOW)
        self.assertEqual(self.of("example-org/app"), "github")
        self.homes.replace("example", {}, 6, NOW)
        self.assertEqual(self.of("example-org/app"), "github", "a business with no projects.yml")
        for malformed in ("example-org/app/x", "example-org/", "example-org/a b", "app"):
            self.assertIsNone(self.of(malformed), malformed)
        self.homes.replace("example", {"site": "forge"}, 7, NOW)
        self.assertIsNone(self.of("example-org/app"), "it could be the moved one, renamed")
        # Its entry taken out, or a tick that could not read: not a move back.
        self.homes.replace("example", {"app": "github"}, 8, NOW)
        self.assertEqual((self.of("example-org/site"), self.of("example-org/app"), self.of("example-org/other")), (None, "github", None))
        self.homes.replace("example", None, 9, NOW)
        self.homes.replace("example", {}, 10, NOW)
        self.assertIsNone(self.of("example-org/site"))
        self.homes.replace("example", {"site": "github"}, 11, NOW)
        self.assertEqual((self.of("example-org/site"), self.of("example-org/other")), ("github", "github"), "said by name: it is back")

    def test_unread_old_and_from_the_future_are_not_known(self):
        self.homes.replace("example", {"app": "github"}, 5, NOW)
        self.assertEqual(self.of("example-org/app", now=NOW + homes.MAX_AGE_SECONDS - 1), "github")
        self.assertEqual(self.of("example-org/app", now=NOW - 60), "github", "clocks differ a little")
        for now in (NOW + homes.MAX_AGE_SECONDS, NOW - homes.MAX_SKEW_SECONDS - 1, NOW - 3600):
            self.assertIsNone(self.of("example-org/app", now=now))
        self.homes.replace("example", None, 6, NOW)
        self.assertIsNone(self.of("example-org/app"))
        self.assertTrue(self.homes.told("example"), "it has spoken: this is not a business from before")

    def test_a_tick_run_again_moves_nothing_back(self):
        self.assertEqual(self.homes.replace("example", {"app": "github", "site": "github"}, 5, NOW), [])
        self.assertEqual(self.homes.replace("example", {"app": "forge", "site": "github"}, 6, NOW), [("app", "github", "forge")])
        self.assertIsNone(self.homes.replace("example", {"app": "github", "site": "github"}, 5, NOW + 60))
        self.assertEqual(self.of("example-org/app"), "forge")
        self.assertIsNone(self.homes.replace("example", {"app": "github", "site": "github"}, 6, NOW + 60), "nor the last one, run again")
        self.assertEqual(self.of("example-org/app"), "forge")
        self.assertIsNone(self.of("example-org/app", now=NOW + homes.MAX_AGE_SECONDS), "and what it said is no younger")
        self.assertEqual(self.homes.replace("example", None, 7, NOW), [("app", "forge", None)])
        self.assertEqual(self.homes.replace("example", {"app": "forge", "site": "github"}, 8, NOW), [("app", None, "forge")])

    def test_the_two_sides_runs_are_counted_apart_there_and_back_over_restarts(self):
        def restarted():
            again = homes.Homes({"example": "example-org", "other": "other-org"})
            again.restore(json.loads(json.dumps(self.homes.snapshot(NOW))), NOW)
            self.homes = again
        github = 51_000_000_000
        self.assertEqual(self.homes.replace("example", {"app": "github"}, github, NOW), [])
        restarted()
        self.assertEqual(self.homes.replace("example", {"app": "forge"}, 3, NOW, "forge"), [("app", "github", "forge")], "the forge's numbers start at 1")
        restarted()
        self.assertIsNone(self.homes.replace("example", {"app": "github"}, 3, NOW, "forge"))
        self.assertIsNone(self.homes.replace("example", {"app": "github"}, 2, NOW, "forge"))
        self.assertIsNone(self.homes.replace("example", {"app": "github"}, github, NOW), "GitHub's last one, run again, moves nothing back")
        self.assertEqual(self.homes.replace("example", {"app": "forge"}, 4, NOW, "forge"), [])
        restarted()
        self.assertEqual(self.homes.replace("example", {"app": "github"}, github + 1, NOW), [("app", "forge", "github")], "and back")
        restarted()
        self.assertIsNone(self.homes.replace("example", {"app": "forge"}, 4, NOW, "forge"))
        self.assertEqual(self.homes.replace("example", {"app": "forge"}, 5, NOW, "forge"), [("app", "github", "forge")])

    def test_a_state_file_from_before_the_forge_had_a_tick(self):
        self.homes.restore({"example": {"owner": "example-org", "homes": {"app": "forge"}, "at": NOW, "run": 9, "moved": ["app"]}}, NOW)
        self.assertEqual(self.of("example-org/app"), "forge")
        self.assertIsNone(self.homes.replace("example", {"app": "github"}, 9, NOW))
        self.assertEqual(self.homes.replace("example", {"app": "forge"}, 1, NOW, "forge"), [])

    def test_the_list_of_what_moved_has_an_end(self):
        for run in range(1, 4):
            self.homes.replace("example", {f"r{run}-{n}": "forge" for n in range(homes.MAX_REPOSITORIES)}, run, NOW)
        kept = self.homes.snapshot(NOW)["example"]["moved"]
        self.assertEqual((len(kept), {name.split("-")[0] for name in kept}), (homes.MAX_REPOSITORIES, {"r3"}), "the newest list's own stay")
        self.homes.replace("example", {}, 4, NOW)
        self.assertIsNone(self.of("example-org/r1-1"))

    def test_a_restart_forgets_nothing(self):
        self.homes.replace("example", {"app": "forge"}, 6, NOW)
        self.homes.replace("example", {}, 7, NOW)
        self.homes.replace("example", {"app": "forge", "old": "forge"}, 8, NOW)
        self.homes.replace("example", {"app": "forge"}, 9, NOW)
        self.homes.replace("other", None, 9, NOW)
        kept = json.loads(json.dumps(self.homes.snapshot(NOW)))
        again = homes.Homes({"example": "example-org", "other": "other-org"})
        self.assertEqual(again.restore(kept, NOW + 60), 2)
        self.assertEqual(again.home_of("example", "example-org/app", NOW + 60), "forge")
        self.assertTrue(again.told("other"))
        self.assertIsNone(again.replace("example", {"app": "github"}, 9, NOW + 60), "nor which tick was the last")
        again.replace("example", {"app": "github"}, 10, NOW + 60)
        self.assertIsNone(again.home_of("example", "example-org/old", NOW + 60), "nor what had moved")
        renamed = homes.Homes({"example": "new-owner"})
        self.assertEqual((renamed.restore(kept, NOW), renamed.told("example")), (0, False), "another owner's repositories")
        # Long after, it is not known, and not forgotten either.
        late = homes.Homes({"example": "example-org"})
        late.restore(kept, NOW + 10 * homes.MAX_AGE_SECONDS)
        self.assertIsNone(late.home_of("example", "example-org/app", NOW + 10 * homes.MAX_AGE_SECONDS))
        self.assertTrue(late.told("example"))
        self.assertFalse(late.told("other"), "a business this broker does not serve")
        good = {"owner": "example-org", "homes": {}, "at": 1, "runs": {"github": 1}, "moved": []}
        for bad in ({"example": {}}, {"Bad Name": good}, *({"example": {**good, key: value}} for key, value in (
                ("homes", {"app": "gitlab"}), ("at", "x"), ("runs", {"github": True}), ("runs", {"gitlab": 1}), ("runs", 1), ("run", 1), ("moved", "app"), ("moved", ["a/b"]), ("more", 1)))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                late.restore(bad, NOW)
        self.assertTrue(late.told("example"), "a file it cannot read changes nothing")

    def test_what_is_not_a_list_of_homes(self):
        self.assertEqual(homes.parse_homes(b'{"schema":1,"homes":null}'), (True, None, ()))
        self.assertEqual(homes.parse_homes(b'{"schema":1,"homes":{"App":"forge"}}'), (True, {"app": "forge"}, ()))
        self.assertEqual(homes.parse_homes(b'{"schema":1,"homes":{"App":"forge","site":"github"},"public":["Site","site"]}'), (True, {"app": "forge", "site": "github"}, ("site",)))
        many = json.dumps({"schema": 1, "homes": {f"r{n}": "github" for n in range(homes.MAX_REPOSITORIES + 1)}}).encode()
        for bad in (b"", b"[]", b"{}", b'{"schema":1}', b'{"schema":2,"homes":{}}', b'{"schema":true,"homes":{}}', b'{"schema":1,"homes":[]}',
                    b'{"schema":1,"homes":{},"business":"other"}', b'{"schema":1,"homes":{"app":"gitlab"}}', b'{"schema":1,"homes":{"app":null}}',
                    b'{"schema":1,"homes":{"app":["forge"]}}', b'{"schema":1,"homes":{"a/b":"forge"}}', b'{"schema":1,"homes":{"app":"forge","APP":"github"}}',
                    b'{"schema":1,"homes":{"app":"forge","app":"github"}}', b"\xff",
                    b'{"schema":1,"homes":{"app":"github"},"public":"app"}', b'{"schema":1,"homes":{"app":"github"},"public":["other"]}',
                    b'{"schema":1,"homes":{"app":"github"},"public":[1]}', b'{"schema":1,"homes":null,"public":["app"]}', b"[" * 100000, many):
            with self.subTest(bad=bad[:60]):
                self.assertEqual(homes.parse_homes(bad), (False, None, ()))

    def test_which_are_public(self):
        """Only what the last tick said by name, not long ago, and never after a restart until the next one."""
        self.homes.replace("example", {"app": "github", "site": "github"}, 5, NOW, public=("site",))
        self.assertTrue(self.homes.public("example", "Example-Org/Site", NOW + 60))
        for business, repository, now in (("example", "example-org/app", NOW), ("example", "other-org/site", NOW), ("other", "other-org/site", NOW),
                                          ("example", "example-org/site", NOW + homes.MAX_AGE_SECONDS), ("example", "example-org/site", NOW - 3600)):
            with self.subTest((business, repository, now)):
                self.assertFalse(self.homes.public(business, repository, now))
        kept = self.homes.snapshot(NOW)
        self.assertNotIn("public", kept["example"], "a broker from before it must read the file")
        self.homes.restore(kept, NOW)
        self.assertFalse(self.homes.public("example", "example-org/site", NOW))
        self.homes.replace("example", {"app": "github", "site": "github"}, 6, NOW)
        self.assertFalse(self.homes.public("example", "example-org/site", NOW), "a tick that doesn't say it takes it back")


class Route(unittest.TestCase):
    def setUp(self):
        self.dir, self.lines, self.now, self.count = tempfile.TemporaryDirectory(), [], NOW, 0
        self.addCleanup(self.dir.cleanup)
        self.broker = self.make()

    def make(self):
        settings = broker.parse_config(json.dumps(CONFIG_A))
        keys = broker.Jwks(Source(jwks(("key-1", KEYS["github"]))), settings.jwks_ttl_seconds, settings.jwks_max_stale_seconds,
                           settings.jwks_refetch_seconds, clock=lambda: 1000.0, log=lambda **f: None)
        return broker.Broker(settings=settings, accounts_dir=self.dir.name, jwks=keys, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def say(self, said, make=tick_claims, method="POST", **changes):
        token = sign(make(iat=int(self.now) - 5, nbf=int(self.now) - 300, exp=int(self.now) + 295, **changes))
        body = said if isinstance(said, bytes) else json.dumps({"schema": 1, "homes": said}).encode()
        return self.broker.handle(method, "/v1/homes", {"authorization": f"Bearer {token}"}, "192.0.2.30", body)

    def of(self, name):
        return self.broker.homes.home_of("example", f"{OWNER}/{name}", self.now)

    def test_the_tick_says_it_and_a_move_is_on_the_record(self):
        self.assertEqual(self.say({"app": "github", "site": "github"}, run_id="900001"), (200, {"schema": 1, "kept": 2, "forge": []}))
        self.assertEqual([line for line in self.lines if line.get("event") == "home"], [])
        self.assertEqual(self.say({"app": "forge", "site": "github"}, run_id="900002"), (200, {"schema": 1, "kept": 2, "forge": ["app"]}))
        self.assertEqual((self.of("app"), self.of("site")), ("forge", "github"))
        (line,) = [line for line in self.lines if line.get("event") == "home"]
        self.assertEqual((line["repository"], line["before"], line["after"], line["run"]), ("app", "github", "forge", "900002"))
        self.assertEqual(self.say({"app": "github", "site": "github"}, run_id="900001")[0], 409)
        self.assertEqual(self.of("app"), "forge")
        self.assertEqual(self.say(None, run_id="900003"), (200, {"schema": 1, "kept": 0, "forge": []}))
        self.assertIsNone(self.of("app"))

    def test_nobody_but_the_tick(self):
        self.say({"app": "forge"}, run_id="900002")
        for name, make, changes in (("a work run", claims, {}), ("another branch", tick_claims, {"ref": "refs/heads/x"}),
                                    ("another workflow", tick_claims, {"job_workflow_ref": f"{REPO}/.github/workflows/work.yml@refs/heads/main"})):
            with self.subTest(name):
                self.assertEqual(self.say({"app": "github"}, make=make, run_id="900009", **changes), broker.FORBIDDEN)
        self.assertEqual(self.broker.handle("POST", "/v1/homes", {}, "192.0.2.30", b'{"schema":1,"homes":{"app":"github"}}'), broker.FORBIDDEN)
        self.assertEqual(self.say(b'{"schema":1,"homes":"github"}', run_id="900009")[0], 400)
        self.assertEqual(self.say({}, method="GET"), broker.NOT_ALLOWED)
        self.assertEqual(self.of("app"), "forge")

    def test_a_move_is_on_disk_at_once_and_back_after_a_restart(self):
        with tempfile.TemporaryDirectory() as state_dir:
            state = broker.state_file(self.broker, state_dir)
            self.assertTrue(state.acquire())
            self.broker.state_store = state
            for run, said, home in ((900002, {"app": "forge"}, "forge"), (900003, None, None), (900004, {"app": "forge"}, "forge"), (900005, {"app": "forge"}, "forge")):
                with self.subTest(run=run):
                    self.assertEqual(self.say(said, run_id=str(run))[0], 200)
                    again = self.make()
                    broker.state_file(again, state_dir).load()
                    self.assertEqual(again.homes.home_of("example", f"{OWNER}/app", self.now), home)
                    self.assertIsNone(again.homes.replace("example", {"app": "github"}, run, self.now), "a token used before the restart says nothing after it")


if __name__ == "__main__":
    unittest.main()
