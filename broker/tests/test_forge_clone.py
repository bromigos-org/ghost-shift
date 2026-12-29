"""A home step's clone token (broker/forgeclone.py; docs/security.md, "A home step's clone").

    python3 -m unittest discover -s broker/tests -p 'test_forge_clone.py' -v
"""

import os
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]

import broker as brokerd  # noqa: E402
import forgeclone  # noqa: E402
import forgetokens  # noqa: E402
import test_run_chain as chains  # noqa: E402
from test_broker import sign  # noqa: E402


def setUpModule():
    chains.setUpModule()


NOW = 1_800_000_000.0
REPO = "example-org/site"


class Forge:
    """The forge's tokens: what was asked of it, and which are alive."""

    def __init__(self, now=lambda: NOW):
        self.asked, self.alive, self.reaped, self.during, self.away, self.now = [], {}, 0, None, False, now

    def mint(self, business, user, ends_at, run, only="", scopes=None):
        self.asked.append((business, user, ends_at, run, only, scopes))
        if self.during:
            self.during()
        name = f"run-{int(ends_at)}-{run}-{len(self.asked):08x}"
        self.alive[name] = f"{len(self.asked):040x}"
        return self.alive[name], name, "minted"

    def revoke(self, _business, _user, name):
        if self.away:
            return "away"
        return "revoked" if self.alive.pop(name, None) else "gone"

    def reap(self, business, user, most_away=1):
        """forgetokens.py `reap`, by the end in each name."""
        self.reaped += 1
        for name in [n for n in self.alive if int(forgetokens.NAME_RE.fullmatch(n).group(1)) <= self.now()]:
            self.revoke(business, user, name)


class Clone(unittest.TestCase):
    def setUp(self):
        self.now, self.forge, self.said = NOW, Forge(lambda: self.now), []
        self.clones = self.desk()

    def desk(self):
        return forgeclone.Clones(self.forge, lambda: self.now, start=lambda work: work(), say=lambda **line: self.said.append(line))

    def give(self, run="7", step="prepare", repository=REPO):
        return self.clones.give("example", run, step, repository)

    def test_reads_the_one_repository_for_half_an_hour(self):
        token, ends_at, why = self.give()
        self.assertEqual((token, ends_at, why), (f"{1:040x}", int(NOW) + 1800, "minted"))
        self.assertEqual(self.forge.asked, [("example", "ghost-reviewer", int(NOW) + 1800, "7.1", REPO, ["read:repository"])])
        self.assertEqual(self.forge.reaped, 0, "the watch does that, once a minute, however often a step asks")

    def test_the_end_of_the_step_takes_it_back_however_often_it_is_said(self):
        self.give()
        self.give(step="verify")
        self.clones.ended("example", "7", "prepare")
        self.clones.ended("example", "7", "prepare")
        self.assertEqual(list(self.forge.alive.values()), [f"{2:040x}"], "the other step keeps its own")
        self.assertEqual([(line["decision"], line["step"]) for line in self.said], [("revoked", "prepare")])
        self.assertEqual(self.give(), ("", 0, "ended"))
        self.assertEqual(len(self.forge.asked), 2, "and none is made for it again")
        self.assertEqual(self.give(run="8")[2], "minted")

    def test_one_made_while_the_step_ends_is_nobody_s(self):
        self.forge.during = lambda: self.clones.ended("example", "7", "prepare")
        self.assertEqual((self.give(), self.forge.alive), (("", 0, "ended"), {}))

    def test_asked_twice_leaves_one(self):
        self.give()
        self.assertEqual(self.give()[0], f"{2:040x}")
        self.assertEqual(list(self.forge.alive.values()), [f"{2:040x}"])

    def test_after_a_restart_the_end_is_in_the_name(self):
        self.give()
        self.clones = self.desk()
        self.clones.ended("example", "7", "prepare")
        self.now += forgeclone.MAX_SECONDS - 1
        self.clones.sweep(["example"])
        self.assertEqual(len(self.forge.alive), 1)
        self.now += 1
        self.clones.sweep(["example"])
        self.assertEqual(self.forge.alive, {})

    def test_half_an_hour_is_the_end_though_nobody_says_the_step_ended(self):
        self.give()
        self.now += forgeclone.MAX_SECONDS
        self.clones.sweep(["example"])
        self.assertEqual(self.forge.alive, {})

    def test_a_forge_that_is_away_when_the_step_ends_is_asked_again(self):
        self.give()
        self.forge.away = True
        self.clones.ended("example", "7", "prepare")
        self.clones.sweep(["example"])
        self.assertEqual(len(self.forge.alive), 1)
        self.forge.away = False
        self.clones.sweep(["example"])
        self.assertEqual((self.forge.alive, self.clones._owed), ({}, {}))

    def test_one_that_never_answers_keeps_no_other_and_one_thread_pays_at_a_time(self):
        for run in "123":
            self.give(run=run)
        stuck, real, asked = list(self.forge.alive)[0], self.forge.revoke, []

        def revoke(business, user, name):
            asked.append(name)
            self.clones._pay()              # as another step's end, meanwhile
            return "away" if name == stuck else real(business, user, name)
        self.forge.revoke = revoke
        for run in "123":
            self.clones.ended("example", run, "prepare")
        self.assertEqual((list(self.forge.alive), [n for _b, n in self.clones._owed]), ([stuck], [stuck]))
        self.clones.sweep(["other"])
        self.assertEqual(asked.count(stuck), 4, "once a try")

    def test_the_watch_goes_on_after_a_failure_and_ends_with_the_broker(self):
        stop, seen = threading.Event(), []
        real = threading.Event.wait
        self.clones.sweep = lambda businesses: (seen.append(businesses), stop.set() if len(seen) > 1 else None, 1 / 0)
        with mock.patch.object(forgeclone, "SWEEP_SECONDS", 0.01):
            self.clones.watch(stop, ("example",))
            real(stop, 5)
        self.assertEqual(seen[:2], [("example",)] * 2)

    def test_no_token_from_the_forge_is_said(self):
        self.forge.mint = lambda *_a, **_k: ("", "", "away")
        self.assertEqual(self.give(), ("", 0, "away"))

    def test_nothing_is_kept_for_ever(self):
        self.give()
        self.clones.ended("example", "9", "verify")
        self.now += forgeclone.KEPT_SECONDS + 1
        self.clones.ended("example", "10", "verify")
        self.assertEqual((self.clones._names, list(self.clones._ended)), ({}, [("example", "10", "verify")]))


class Route(chains.ChainCase):
    """`POST /v1/forge/clone`, by a home run's first job, for the ticket `app#7` its chain began with."""

    def setUp(self):
        super().setUp()
        self.owner, self.forge = "example-org", Forge(lambda: self.now)
        self.broker.clones = forgeclone.Clones(self.forge, lambda: self.now, start=lambda work: work(), say=lambda **line: self.lines.append(line))
        self.broker.run_chain.ended = self.broker.clones.ended
        self.lives("forge")

    def lives(self, home):
        """What the tick last said of `app`."""
        self.ticks = getattr(self, "ticks", 0) + 1
        self.assertIsNotNone(self.broker.homes.replace("example", {"app": home, "other": "forge"} if home else None, self.ticks, self.now))

    def clone(self, file="work.yml", body=b'{"schema": 1}', claims=None):
        self.tokens = getattr(self, "tokens", 0) + 1
        claims = {**(claims or chains.home_run(file)), "iat": chains.test_broker.NOW - 150 + self.tokens}
        return self.broker.handle("POST", forgeclone.CLONE_ROUTE, {"authorization": f"Bearer {sign(claims, key='forge', kid='forge-1')}"}, "192.0.2.9", body)[:2]

    def test_the_repository_of_its_chain_s_ticket_and_no_word_of_the_request(self):
        status, answer = self.clone()
        self.assertEqual((status, answer), (200, {"schema": 1, "token": f"{1:040x}", "repository": f"{self.owner}/app", "ends_at": int(self.now) + 1800}))
        self.assertEqual(self.forge.asked[0][3:], ("41.1", f"{self.owner}/app", ["read:repository"]))
        for body in (b'{"schema": 1, "repository": "example-org/other"}', b'{"schema": true}', b"[]", b"", b"x"):
            self.assertEqual(self.clone(body=body)[0], 400, body)
        self.assertNotIn(f"{1:040x}", str(self.lines), "the token is in no log")
        self.assertEqual(len(self.forge.asked), 1)

    def test_the_three_steps_that_read_code_and_no_other(self):
        got = {}
        for step, file in (("prepare", "work.yml"), ("verify", "work-verify.yml"), ("judge", "work-judge.yml"), ("decide", "work-decide.yml"), ("finish", "work-finish.yml")):
            self.is_step(step, file)
            got[step] = self.clone(file)[0]
        self.assertEqual(got, {"prepare": 200, "verify": 200, "judge": 403, "decide": 403, "finish": 200})
        self.is_step("prepare", "work.yml")
        self.assertEqual(self.clone("work-verify.yml")[0], 403, "another file's run than the one started for the step")

    def test_only_what_lives_on_the_forge(self):
        self.lives("github")
        self.assertEqual(self.clone(), (409, {"error": "not_on_the_forge"}))
        self.lives(None)
        self.assertEqual(self.clone()[0], 409, "where it lives is not known")
        self.assertEqual(self.forge.asked, [])

    def test_nobody_else(self):
        for claims in (chains.home_run("tick.yml"), chains.home_run(actor="forgejo-actions"), chains.home_run(run_attempt="2"), chains.home_run(ref="refs/heads/x")):
            self.assertEqual(self.clone(claims=claims)[0], 403, claims)
        self.assertEqual(self.broker.handle("POST", forgeclone.CLONE_ROUTE, {"authorization": f"Bearer {chains.GRANT}"}, "192.0.2.9", b'{"schema": 1}')[0], 403)
        self.assertEqual(self.broker.handle("GET", forgeclone.CLONE_ROUTE, {}, "192.0.2.9", b"")[0], 405)
        self.is_step("prepare", "work.yml", run="42")
        self.assertEqual(self.clone()[0], 503, "a run this broker doesn't know (yet)")
        self.assertEqual(self.forge.asked, [])

    def test_the_end_of_the_step_ends_it(self):
        self.clone()
        self.assertEqual(self.chain("end", {"schema": 1, "to": "stop", "why": "x"}, chains.GRANT)[0], 200, self.lines[-1])
        self.assertEqual((self.forge.alive, self.clone()[0]), ({}, 403))

    def test_the_forge_is_away_or_off(self):
        self.forge.mint = lambda *_a, **_k: ("", "", "away")
        self.assertEqual(self.clone()[0], 503)
        self.broker.clones = None
        self.assertEqual(self.clone()[0], 404)

    def test_the_broker_s_own_start_ties_it_to_the_chain(self):
        self.broker.egress.forge, self.broker.clones = self.forge, None
        server, _keeper = brokerd.run_chain_for(self.broker, chains.chain_config(), {"example": "http://127.0.0.1:9"}, ("127.0.0.1", 0))
        self.addCleanup(server.server_close)
        self.assertEqual((self.broker.clones.forge, self.broker.run_chain.ended), (self.forge, self.broker.clones.ended))


if __name__ == "__main__":
    unittest.main()
