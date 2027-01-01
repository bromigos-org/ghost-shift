"""The forge's tick reads what still lives at GitHub (broker.py `tick_github`;
docs/security.md, "What the forge's tick reads at GitHub"), and says where the
repositories live, across the switch.

    python3 -m unittest discover -s broker/tests -p 'test_tick_github.py' -v
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]

import broker as brokerd  # noqa: E402
import egress  # noqa: E402
import schedtoken  # noqa: E402
import shiftcontroller  # noqa: E402
import state  # noqa: E402
import test_schedule_token as apps  # noqa: E402
import test_tick_clock as clock  # noqa: E402
import test_tick_switch as switch  # noqa: E402
import ticks  # noqa: E402
from test_github_app_reads import Wire  # noqa: E402


def setUpModule():
    switch.setUpModule()


class Case(clock.Turning):
    """On the forge, long after the switch, with two repositories: `app` still at GitHub, `moved` on the forge."""

    def setUp(self):
        super().setUp()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        os.makedirs(os.path.join(folder, "example"))
        for name, value in (("github_app_id", "4021"), ("github_app_installation_id", "333"), ("github_app_private_key", "a stand-in")):
            with open(os.path.join(folder, "example", name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.github = apps.FakeGitHub()
        self.broker.schedule = schedtoken.ScheduleDesk(folder, send=self.github, jwt=lambda app_id, key, now: f"jwt-{app_id}")
        self.change("forge")
        self.later(ticks.SHADOW_GITHUB_SECONDS)     # a first broker knows of no shadow's token since then
        self.homes(self.who("forge", "5"), app="github", Site="github", moved="forge")
        self.state = os.path.join(folder, "state")
        self.broker.state_store = self.file()

    def file(self):
        """The broker's own state file, as at its start (broker.py `serve`)."""
        self.let_go(getattr(self.broker, "state_store", None))
        kept = brokerd.state_file(self.broker, self.state)
        kept.clock = lambda: self.now
        self.assertTrue(kept.acquire())
        self.addCleanup(self.let_go, kept)
        kept.load()
        return kept

    def change(self, word):
        super().change(word)
        if getattr(self, "state", None):
            self.broker.state_store = self.file()

    def let_go(self, kept):
        if kept is None:
            return
        handle, kept._lock_handle = kept._lock_handle, None
        if handle is not None:
            os.close(handle)

    def homes(self, who, **said):
        return self.ask("POST", "/v1/homes", who, {"schema": 1, "homes": said})[0]

    def token(self, *names, who=None, **more):
        return self.ask("POST", ticks.GITHUB_ROUTE, who or self.who("forge"), {"schema": 1, "repositories": list(names), **more})


class Reads(Case):
    def test_seven_reads_of_the_named_ones_and_nothing_in_the_log(self):
        status, answer = self.token("app", "Site")
        self.assertEqual((status, set(answer), answer["token"]), (200, {"schema", "token", "expires_at"}, apps.TOKEN), self.lines[-1])
        (call,) = self.github.calls
        self.assertEqual(call[3], {"permissions": shiftcontroller.READ_PERMISSIONS, "repositories": ["Site", "app"]})
        self.assertEqual(set(shiftcontroller.READ_PERMISSIONS.values()), {"read"})
        self.assertEqual((self.lines[-1]["event"], self.lines[-1]["decision"], self.lines[-1]["repositories"]), ("tick_github", "minted", 2))
        self.assertNotIn(apps.TOKEN, json.dumps(self.lines))

    def test_the_answer_for_many_repositories_is_read_whole_and_a_cut_one_says_so(self):
        """2026-12-28: agents' forge tick names 17, GitHub describes each in its answer, and at 64 KiB every one was cut: no plan."""
        self.github.pad = "d" * 6000
        self.broker.schedule.send = egress._github_send             # the real sender, with its limits
        self.enterContext(mock.patch.object(egress.urllib.request, "build_opener", lambda *_handlers: Wire(self.github)))
        for run, many in enumerate((17, 60, schedtoken.MAX_REPOSITORIES), 6):
            with self.subTest(many=many):
                names = [f"r{n:03d}" for n in range(many)]
                self.assertEqual(self.homes(self.who("forge", str(run)), moved="forge", **dict.fromkeys(names, "github")), 200, self.lines[-1])
                status, answer = self.token(*names)
                self.assertEqual((status, answer.get("token")), (200, apps.TOKEN), self.lines[-1])
                self.assertEqual(self.github.calls[-1][3]["repositories"], names)
                with mock.patch.object(schedtoken, "TOKEN_ANSWER_MAX", egress.ANSWER_MAX):
                    self.assertEqual(self.token(*names), (503, {"error": "unavailable", "reason": "github_answer"}))
                self.assertEqual((self.lines[-1]["check"], self.lines[-1]["answer_limit"]), ("github_answer_truncated", egress.ANSWER_MAX))
        self.github.pad = "d" * schedtoken.TOKEN_ANSWER_MAX
        self.assertEqual(self.token("r000"), (503, {"error": "unavailable", "reason": "github_answer"}))
        self.assertEqual((self.lines[-1]["check"], self.lines[-1]["answer_limit"]), ("github_answer_truncated", schedtoken.TOKEN_ANSWER_MAX))
        self.assertNotIn(apps.TOKEN, json.dumps(self.lines))

    def test_one_that_moved_or_that_nobody_knows_gets_none_for_all(self):
        for name in ("moved", "MOVED", "never-listed"):
            self.assertEqual(self.token("app", name)[0], 409, name)
        self.later(7 * 3600)
        self.assertEqual(self.token("app")[0], 409, "what the tick said seven hours ago is not known any more")
        self.assertEqual(self.github.calls, [])

    def test_a_request_of_another_shape(self):
        self.assertEqual([self.token()[0], self.token("a/b")[0], self.token("app", "app")[0], self.token("app", permissions={"contents": "write"})[0]], [400] * 4)
        self.assertEqual(self.github.calls, [])

    def left(self, who=None, **more):
        return self.ask("POST", ticks.GITHUB_ROUTE, who or self.who("forge"), {"schema": 1, "leftovers": True, **more})

    def test_what_github_s_last_runs_left_is_read_for_two_days(self):
        own = self.broker.settings.businesses[0].repository.split("/", 1)[1]
        self.assertEqual(self.homes(self.who("forge", "6"), app="github", Site="github", moved="forge", **{own: "forge"}), 200)
        self.assertEqual(self.token(own)[0], 409)
        status, answer = self.left()
        self.assertEqual((status, set(answer)), (200, {"schema", "token", "expires_at"}), self.lines[-1])
        self.assertEqual(self.github.calls[-1][3], {"permissions": {"actions": "read", "issues": "read", "metadata": "read"}, "repositories": [own]})
        self.assertEqual((self.lines[-1]["decision"], self.lines[-1]["leftovers"]), ("minted", True))
        made = len(self.github.calls)
        self.assertEqual([self.left(repositories=["app"])[0], self.ask("POST", ticks.GITHUB_ROUTE, self.who("forge"), {"schema": 1, "leftovers": 1})[0],
                          self.ask("POST", ticks.GITHUB_ROUTE, self.who("forge"), {"schema": 1, "leftovers": False})[0]], [400] * 3)
        # A restart in between keeps the hour of the switch.
        self.later(ticks.LEFTOVER_SECONDS - 7200)
        self.assertTrue(self.broker.state_store.save())
        self.broker.doors = ticks.Doors(clock=lambda: self.now)
        self.broker.state_store = self.file()
        self.broker.doors.counting("example", "forge")
        self.assertEqual(self.left()[0], 200)
        made += 1
        self.later(7200)
        self.assertEqual(self.left(), (409, {"error": "GitHub's last runs are read by the tick alone, for two days after the switch", "reason": "no_leftovers_now"}))
        self.assertEqual(len(self.github.calls), made)
        # With its state file lost, a broker counts from its own start (docs/security.md says so).
        self.broker.doors = ticks.Doors(clock=lambda: self.now)
        self.broker.doors.counting("example", "forge")
        self.assertTrue(self.broker.doors.leftovers("example"))

    def left_there(self, *names, who=None, **more):
        return self.ask("POST", ticks.GITHUB_ROUTE, who or self.who("forge"), {"schema": 1, "moved": list(names), **more})

    def test_what_a_moved_repository_left_there(self):
        status, answer = self.left_there("moved")
        self.assertEqual((status, set(answer), answer["token"]), (200, {"schema", "token", "expires_at"}, apps.TOKEN), self.lines[-1])
        self.assertEqual(self.github.calls[-1][3], {"permissions": {"issues": "read", "metadata": "read", "pull_requests": "read"}, "repositories": ["moved"]})
        self.assertEqual((self.lines[-1]["decision"], self.lines[-1]["moved"]), ("minted", True))
        self.assertNotIn(apps.TOKEN, json.dumps(self.lines))
        made = len(self.github.calls)
        for names in (("app",), ("moved", "app"), ("never-listed",)):
            self.assertEqual((self.left_there(*names)[0], self.lines[-1]["reason"]), (409, "not_moved"), names)
        self.assertEqual([self.left_there()[0], self.left_there("a/b")[0], self.left_there("moved", "moved")[0], self.left_there("moved", repositories=["app"])[0],
                          self.left_there("moved", leftovers=True)[0], self.left_there("moved", permissions={"contents": "write"})[0]], [400] * 6)
        self.later(7 * 3600)
        self.assertEqual(self.left_there("moved")[0], 409, "what the tick said seven hours ago is not known any more")
        self.assertEqual(len(self.github.calls), made)

    def test_what_moved_is_the_tick_s_alone(self):
        shadow = dict(self.who("forge"), **{k: v for k, v in switch.forged(switch.SHADOW).items() if "workflow" in k})
        self.assertEqual(self.left_there("moved", who=self.who("github"))[0], 403)
        self.change("shadow")
        self.assertEqual((self.left_there("moved", who=shadow)[0], self.lines[-1]["reason"]), (409, "not_for_a_shadow"))
        self.assertEqual(self.left_there("moved")[0], 403)
        self.assertEqual(self.github.calls, [])

    def test_nothing_left_for_a_shadow_or_the_other_side(self):
        shadow = dict(self.who("forge"), **{k: v for k, v in switch.forged(switch.SHADOW).items() if "workflow" in k})
        self.change("shadow")
        self.assertEqual([self.left(shadow)[0], self.left()[0], self.left(self.who("github"))[0]], [409, 403, 403])
        self.assertEqual(self.github.calls, [])

    def test_nobody_else_and_not_in_the_pause(self):
        self.assertEqual(self.token("app", who=dict(self.who("forge"), **{k: v for k, v in switch.forged(switch.SESSIONS).items() if "workflow" in k}))[0], 403)
        self.assertEqual(self.token("app", who=self.who("github"))[0], 403)
        # A forge tick that had its yes may still say what it did, and nothing more.
        self.assertEqual(self.turn(self.who("forge", "7"))[0], 200)
        self.change("github")
        self.assertEqual((self.pending("forge", "7"), self.token("app", who=self.who("forge", "7"))[0]), (200, 403))
        self.assertEqual(self.token("app", who=self.who("github"))[0], 403, "the pause")
        self.later(ticks.HANDOVER_SECONDS)
        self.assertEqual(self.token("app", who=self.who("github"))[0], 403, "GitHub's tick mints its own")
        self.assertEqual(self.github.calls, [])

    def test_a_shadow_reads_too_once_an_hour(self):
        shadow = dict(self.who("forge"), **{k: v for k, v in switch.forged(switch.SHADOW).items() if "workflow" in k})
        self.assertEqual(self.token("app", who=shadow)[0], 403, "not while the forge's tick counts")
        self.change("shadow")
        self.github.answer = (500, b"{}")
        self.assertEqual(self.token("app", who=shadow)[0], 503)
        self.github.answer = None
        status, answer = self.token("app", who=shadow)
        self.assertEqual((status, answer["token"], self.github.calls[-1][3]), (200, apps.TOKEN, {"permissions": shiftcontroller.READ_PERMISSIONS, "repositories": ["app"]}),
                         "one it didn't get doesn't count")
        self.assertEqual(self.token("app", who=shadow), (429, {"error": "a shadow gets one token for GitHub an hour", "reason": "a_shadow_had_one_this_hour"}))
        self.assertEqual(self.token("moved", who=shadow)[0], 409, "the same limits")
        self.assertEqual(self.token("app")[0], 403, "the forge's tick itself does not count now")
        # The broker is killed here (nothing is written at its end), and the next one starts from the file.
        self.broker.doors = ticks.Doors(clock=lambda: self.now)
        self.broker.state_store = self.file()
        self.broker.doors.counting("example", "shadow")
        self.assertEqual(self.token("app", who=shadow)[0], 429, "a restart gives no second one")
        # One that finds its file broken doesn't know, so its shadow waits from the start.
        with open(self.broker.state_store.path, "w", encoding="ascii") as handle:
            handle.write("{")
        self.now += 60
        self.broker.doors = ticks.Doors(clock=lambda: self.now)
        self.broker.state_store = self.file()
        self.broker.doors.counting("example", "shadow")
        self.homes(self.who("github", "9"), app="github", moved="forge")
        turned = dict(self.broker.doors._turned)
        # Started once more, it knows no more than that; and a file whose part about this is broken costs the ticks nothing.
        started = self.now
        for part in (None, "shadow_from", "shadow_read"):
            kept = json.loads(json.dumps(self.broker.doors.snapshot(self.now)))
            self.now += 1
            if part:
                kept[part] = "x"
            self.broker.doors = ticks.Doors(clock=lambda: self.now)
            self.broker.doors.restore(kept, self.now)
            self.assertEqual((self.broker.doors._turned, self.broker.doors._shadow_from), (turned, self.now if part else started))
        self.later(ticks.SHADOW_GITHUB_SECONDS - 1)
        late = dict(shadow, iat=self.now - 1, nbf=self.now - 1, exp=self.now + 500)
        self.assertEqual(self.token("app", who=late)[0], 429)
        self.later(1)
        self.assertEqual(self.token("app", who=dict(shadow, iat=self.now - 1, nbf=self.now - 1, exp=self.now + 500))[0], 200)

    def test_the_shadow_s_hour_is_on_disk_before_the_token_and_only_its_own_is_given_back(self):
        shadow = dict(self.who("forge"), **{k: v for k, v in switch.forged(switch.SHADOW).items() if "workflow" in k})
        self.assertEqual(self.token("app", who=shadow)[0], 403)
        self.change("github")
        self.assertEqual(self.token("app", who=shadow)[0], 403)
        self.change("shadow")
        asked = []

        held = self.broker.state_store

        class Full:
            def save(inner):
                asked.append((len(self.github.calls), self.broker.doors.snapshot(self.now)["shadow_read"]))
                return False
        self.broker.state_store = Full()
        self.assertEqual(self.token("app", who=shadow), (503, {"error": "unavailable", "reason": "not_on_disk"}))
        self.assertEqual((asked, self.github.calls), ([(0, [["example", self.now]])], []))
        self.broker.state_store = None
        self.assertEqual(self.token("app", who=shadow)[0], 503, "a broker that keeps no state file")
        self.assertEqual((self.lines[-1]["reason"], self.lines[-1]["error"]), ("not_on_disk", "no_state_file"))
        self.broker.state_store = held
        with mock.patch.object(state, "MAX_STATE_BYTES", 10):
            self.assertEqual(self.token("app", who=shadow)[0], 503, "a state that is too large for its file is not written")
        self.assertEqual((self.lines[-1]["error"], self.github.calls), ("not_written", []))
        self.assertEqual(self.token("app", who=shadow)[0], 200, "none of the three used the hour")
        self.later(ticks.SHADOW_GITHUB_SECONDS)
        first = self.broker.doors.shadow_reads("example")
        self.later(ticks.SHADOW_GITHUB_SECONDS)
        self.assertTrue(self.broker.doors.shadow_reads("example"))
        self.broker.doors.shadow_got_none("example", first)
        self.assertFalse(self.broker.doors.shadow_reads("example"), "a slow failure of the first does not give back the second's")

    def test_github_s_no_is_said(self):
        self.github.answer = (422, b"{}")
        status, answer = self.token("app")
        self.assertEqual((status, answer["reason"]), (503, "github_422"))
        self.broker.schedule = schedtoken.ScheduleDesk("")
        self.assertEqual(self.token("app")[1]["reason"], "no_app")


class HomesAcrossTheSwitch(Case):
    def test_the_forge_s_small_numbers_are_heard_and_github_s_after_the_way_back(self):
        repository = self.broker.settings.businesses[0].repository.split("/")[0] + "/app"
        def home():
            return self.broker.homes.home_of("example", repository, self.now)
        self.assertEqual(self.homes(self.who("forge", "6"), app="forge"), 200)
        self.assertEqual((home(), self.homes(self.who("forge", "6"), app="github")), ("forge", 409))
        self.change("github")
        self.later(ticks.HANDOVER_SECONDS)
        self.assertEqual((self.homes(self.who("github", "51000000001"), app="github"), home()), (200, "github"))
        self.change("forge")
        self.later(ticks.HANDOVER_SECONDS)
        self.assertEqual((self.homes(self.who("forge", "6"), app="forge"), self.homes(self.who("forge", "7"), app="forge"), home()), (409, 200, "forge"))


if __name__ == "__main__":
    unittest.main()
