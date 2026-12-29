"""A repository that lives on the lab's forge: what its runs get
(egress.py, forgetokens.py, homes.py; docs/security.md, "A moved repository's
runs").

  * its answer has the run's own read token of that one repository on the
    forge, never GitHub's, and GitHub is not asked (`Moved`);
  * not known, changed, or no forge: neither place, no ticket, and it is told
    (`Nowhere`);
  * a business that moved nothing is as before (`Unmoved`).

Run: python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import egress  # noqa: E402
import test_egress  # noqa: E402
from test_forge_tokens import FORGE, ForgeCase  # noqa: E402

APP = "example-org/app"


def setUpModule():
    test_egress.setUpModule()


class MovedCase(ForgeCase):
    def setUp(self):
        super().setUp()
        real, made = self.forge.__call__, []

        def each_its_own(method, url, headers, body, timeout):
            """The fake gives every token one value; here each mint has its own."""
            status, raw = real(method, url, headers, body, timeout)
            if method == "POST" and status == 201:
                made.append(1)
                raw = json.dumps(dict(json.loads(raw), sha1=f"{len(made):040x}")).encode()
            return status, raw
        self.tokens.http = self.forge_http = each_its_own
        self.broker.egress.homes, self.tick = self.broker.homes, 0
        self.say({"app": "forge", "site": "github"})

    def say(self, homes):
        self.tick += 1
        self.assertIsNotNone(self.broker.homes.replace("example", homes, self.tick, self.now))

    def of(self, run="777001", repository=APP, purpose="author", issue=4):
        return self.grant(run_id=run, repository=repository, purpose=purpose, issue=issue)["egress"]["grant"]

    def restart(self):
        kept = json.dumps(self.broker.egress.grants.snapshot(self.now))
        self.broker.egress.grants = egress.EgressGrants()
        self.broker.egress.grants.restore(json.loads(kept), self.now)

    def taken_back(self):
        return [c["url"].rsplit("/", 1)[1] for c in self.forge.calls if c["method"] == "DELETE"]

    def github_mints(self):
        return len(self.github.calls)

    def homes(self):
        return self.broker.egress.observed_homes("example", self.now)


class Moved(MovedCase):
    def test_a_writer_reads_it_on_the_forge_and_github_is_not_asked(self):
        asked = self.github_mints()
        status, answer = self.resolve(self.of())
        self.assertEqual((status, answer["home"], answer["repository"]), (200, "forge", APP))
        self.assertNotIn("github_token", answer)
        self.assertNotIn("missing", answer)
        self.assertEqual(self.github_mints(), asked)
        read, push = answer["forge_home"], answer["forge"]
        self.assertEqual((read["repository"], read["user"], read["host"]), (APP, "ghost-builder", push["host"]))
        self.assertEqual(push["repository"], "example-org-work/app")
        self.assertNotEqual(read["token"], push["token"])
        bodies = sorted((json.dumps(p["body"]["scopes"]), p["body"]["repositories"]) for p in self.posts())
        self.assertEqual(bodies, [('["read:repository"]', [{"owner": "example-org", "name": "app"}]), ('["write:repository"]', [{"owner": "example-org-work", "name": "app"}])],
                         "each held by the forge to its one repository")

    def test_a_run_that_reads_the_companys_others_is_told_which_moved(self):
        site = "example-org/site"
        reading = self.grant(run_id="777010", repository=site, purpose="author", issue=4, reads="company")["egress"]["grant"]
        self.assertEqual(self.resolve(reading)[1]["company_homes"], {"owner": "example-org", "github": ["site"], "forge": ["app"]})
        self.assertNotIn("company_homes", self.resolve(self.of("777011", site))[1], "one that reads its own alone needs no list")
        self.say({"app": "github", "site": "github"})
        self.assertNotIn("company_homes", self.resolve(reading)[1], "while none has moved the answer is as before")
        self.say({"app": "github", "site": "github", "other": "forge"})
        self.assertEqual(self.resolve(reading)[1]["company_homes"]["forge"], ["other"], "a run under way hears of a move too")

    def test_a_reviewer_reads_it_too_and_pushes_nothing(self):
        status, answer = self.resolve(self.of(purpose="second-review"))
        self.assertEqual((status, answer["forge_home"]["user"], answer.get("forge")), (200, "ghost-reviewer", None))
        self.assertEqual([p["body"]["scopes"] for p in self.posts()], [["read:repository"]])

    def test_one_token_a_run_and_none_after_its_end(self):
        grant = self.of()
        first = self.resolve(grant)[1]["forge_home"]["token"]
        self.assertEqual(self.resolve(grant)[1]["forge_home"]["token"], first)
        self.assertNotEqual(self.resolve(self.of("777002"))[1]["forge_home"]["token"], first)
        self.assertEqual(self.broker.egress.end_forge("example", "777001", "1"), "revoked")
        gone = [c["url"].rsplit("/", 1)[1] for c in self.forge.calls if c["method"] == "DELETE"]
        self.assertEqual(sorted(gone), sorted(p["body"]["name"] for p in self.posts() if "-777001.1-" in p["body"]["name"]), "both of its tokens")
        answer = self.resolve(grant)[1]
        self.assertEqual((answer["home"], answer.get("forge_home"), answer["missing"]["forge_home"]), ("forge", None, "ended"))

    def test_a_forge_that_is_away_never_opens_github(self):
        asked, real = self.github_mints(), self.forge.__call__

        def away(method, url, headers, body, timeout):
            if method == "POST":
                raise OSError("timed out")
            return real(method, url, headers, body, timeout)
        self.tokens.http = away
        grant = self.of()
        status, answer = self.resolve(grant)
        self.assertEqual((status, answer["home"], answer["missing"]), (200, "forge", {"forge": "away", "forge_home": "away"}))
        self.assertTrue(answer["repository"], "the rest of the grant is as usual")
        self.assertNotIn("github_token", answer)
        self.assertEqual(self.github_mints(), asked)
        self.tokens.http, self.now = self.forge_http, self.now + egress.GITHUB_RETRY_SECONDS + 1
        self.assertIn("forge_home", self.resolve(grant)[1])

    def test_the_control_repository_held_back_is_held_back_there_too(self):
        self.broker.egress.held_back = lambda business, repository: repository == APP
        answer = self.resolve(self.of())[1]
        self.assertEqual((answer.get("forge_home"), answer["missing"]["forge_home"]), (None, "control_repository"))

    def test_it_is_known_after_a_restart_and_no_token_is_on_disk(self):
        grant = self.of()
        token = self.resolve(grant)[1]["forge_home"]["token"]
        kept = json.dumps(self.broker.egress.grants.snapshot(self.now))
        self.assertNotIn(token, kept)
        self.restart()
        answer = self.resolve(grant)[1]
        self.assertEqual((answer["home"], "github_token" in answer), ("forge", False))
        self.assertNotEqual(answer["forge_home"]["token"], token, "made again")
        names = [p["body"]["name"] for p in self.posts()]
        until = time.monotonic() + 5
        while len(self.taken_back()) < 2 and time.monotonic() < until:
            time.sleep(0.01)                    # tidied once the answer is out
        self.assertEqual(sorted(self.taken_back()), sorted(names[:2]), "and the two from before are taken back")

    def test_a_run_that_ends_after_a_restart_still_ends_its_tokens(self):
        grant = self.of()
        self.resolve(grant)
        self.restart()
        self.assertEqual(self.broker.egress.end_forge("example", "777001", "1"), "revoked")
        self.assertEqual(sorted(self.taken_back()), sorted(p["body"]["name"] for p in self.posts()))
        self.restart()
        self.assertEqual(self.resolve(grant)[1]["missing"]["forge_home"], "ended", "ended stays ended")
        self.assertEqual(len(self.posts()), 2)

    def test_a_token_that_could_not_be_taken_back_is_the_word(self):
        self.resolve(self.of())
        real = self.tokens.http

        def one_fails(method, url, headers, body, timeout):
            return (500, b"") if method == "DELETE" and "/ghost-builder/" in url and url.endswith(read) else real(method, url, headers, body, timeout)
        read = next(p["body"]["name"] for p in self.posts() if p["body"]["scopes"] == ["read:repository"])
        self.tokens.http = one_fails
        self.assertEqual(self.broker.egress.end_forge("example", "777001", "1"), "forge_500")
        self.tokens.http = real
        self.assertEqual(self.broker.egress.end_forge("example", "777001", "1"), "revoked", "and it can be asked again")

    def test_a_forge_that_does_not_hold_the_token_to_the_repository_gets_it_back(self):
        own = [{"full_name": APP}]
        for said, scopes in ((None, ["read:repository"]), ([], ["read:repository"]), ([{"full_name": "example-org/other"}], ["read:repository"]), ("x", ["read:repository"]),
                             ([*own, {"full_name": "example-org/other"}], ["read:repository"]), (own, ["write:repository"]), (own, ["read:repository", "write:repository"]), (own, None)):
            with self.subTest(said=said, scopes=scopes):
                self.forge.answer = json.dumps({"sha1": "a" * 40, "repositories": said, "scopes": scopes}).encode()
                before = len(self.taken_back())
                self.assertEqual(self.tokens.mint("example", "ghost-reviewer", self.now + 60, "1.1", only=APP, scopes=["read:repository"]), ("", "", "forge_answer"))
                self.assertEqual(len(self.taken_back()), before + 1)

    def test_the_job_is_told_so_that_its_last_step_ends_the_token(self):
        self.assertEqual(self.grant(run_id="777001", repository=APP)["egress"]["home"], "forge")
        self.assertNotIn("home", self.grant(run_id="777002", repository="example-org/site")["egress"])


class Nowhere(MovedCase):
    def refuse(self, why, **more):
        status, answer = self.ask(self.sign_run(**more), body=json.dumps({"purpose": "author", "repository": APP, "issue": 4}).encode())
        self.assertEqual((status, answer), (409, {"error": why}))
        self.assertEqual((self.last()["decision"], self.last()["reason"], self.last()["target_repository"]), ("refused", why, APP))

    @staticmethod
    def sign_run(run="777009"):
        return test_egress.sign(test_egress.claims(run_id=run))

    def test_a_run_whose_repository_s_place_is_not_known_gets_no_ticket_and_it_is_told(self):
        self.say(None)
        self.refuse("home_not_known")
        said = self.homes()
        self.assertEqual((said["told"], said["known"], said["moved"]), (True, False, ["app"]))
        self.assertEqual([(h["why"], h["run"], h["repository"]) for h in said["homeless"]], [("home_not_known", "777009.1", APP)])
        self.say({"app": "forge"})
        self.assertEqual(self.ask(self.sign_run(), body=json.dumps({"purpose": "author", "repository": APP, "issue": 4}).encode())[0], 200, "nothing was spent")

    def test_moved_with_no_forge_for_the_business(self):
        self.broker.egress.forge = None
        self.refuse("home_without_forge")

    def test_a_grant_from_before_a_move_opens_neither_place(self):
        self.say({"app": "github"})
        grant = self.of()
        self.assertIn("github_token", self.resolve(grant)[1])
        for homes, why in (({"app": "forge"}, "home_changed"), (None, "home_not_known")):
            self.say(homes)
            status, answer = self.resolve(grant)
            self.assertEqual((status, answer["home"], answer["missing"]["home"]), (200, "unknown", why))
            for token in ("github_token", "forge", "forge_home"):
                self.assertNotIn(token, answer)
        self.assertEqual(len(self.homes()["homeless"]), 2)
        for _ in range(3):
            self.resolve(grant)
        self.assertEqual(len(self.homes()["homeless"]), 2, "said once, however often it asks")
        self.now += egress.HOMELESS_SECONDS + 1
        self.assertEqual(self.homes()["homeless"], [])

    def test_a_move_said_while_a_resolve_waits_counts(self):
        self.say({"app": "github"})
        grant, real = self.of(), self.broker.egress.send

        def slow(*request, **more):
            if self.tick == 2:
                self.say({"app": "forge"})
            return real(*request, **more)
        self.broker.egress.send = slow
        answer = self.resolve(grant)[1]
        self.assertEqual((answer["home"], "github_token" in answer), ("unknown", False))


    def test_a_tick_between_the_ticket_and_the_grant_opens_nothing(self):
        _status, body = self.ask(self.sign_run(), body=json.dumps({"purpose": "author", "repository": APP, "issue": 4}).encode())
        self.say(None)
        grant = self.redeem(body["ticket"])[1]["egress"]["grant"]
        self.say({"app": "forge"})
        answer = self.resolve(grant)[1]
        self.assertEqual((answer["home"], "github_token" in answer, "forge_home" in answer), ("unknown", False, False))


class Unmoved(MovedCase):
    def test_a_late_tick_stops_nobody_who_moved_nothing(self):
        self.broker.homes = self.broker.egress.homes = type(self.broker.homes)({"example": "example-org"})
        self.tick = 0
        self.say({"app": "github"})
        grant = self.of()
        for homes, ago in ((None, 0), ({"app": "github"}, 7 * 3600)):
            self.tick += 1
            self.broker.homes.replace("example", homes, self.tick, self.now - ago)
            self.assertIsNone(self.broker.homes.home_of("example", APP, self.now))
            self.assertIn("github_token", self.resolve(self.of(f"77700{self.tick}8"))[1])
        self.assertIn("github_token", self.resolve(grant)[1])
        self.assertEqual(self.homes()["homeless"], [])

    def test_a_repository_on_github_is_as_before(self):
        answer = self.resolve(self.of(repository="example-org/site"))[1]
        self.assertIn("github_token", answer)
        self.assertEqual({"home", "forge_home"} & set(answer), set())
        self.assertNotIn("repositories", self.posts()[0]["body"], "its push token too")

    def test_a_business_whose_tick_never_spoke_moved_nothing(self):
        self.broker.egress.homes = type(self.broker.homes)({"example": "example-org"})
        self.assertIn("github_token", self.resolve(self.of())[1])
        self.assertEqual(self.homes(), {"schema": 1, "told": False, "homeless": []})


if __name__ == "__main__":
    unittest.main()
