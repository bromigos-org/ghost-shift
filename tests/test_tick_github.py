"""The reads of the forge's tick at GitHub (scripts/tick_github.py; docs/security.md, "What the forge's tick reads at GitHub")."""

import contextlib
import io
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github as fx  # noqa: E402
import plan  # noqa: E402
import tick_github  # noqa: E402
from agentlib import brokerclient, projects  # noqa: E402

BROKER = "http://broker.example:8080"
TOKEN = "ghs_" + "a" * 36
CFG = types.SimpleNamespace(accounts_source="broker")


def repositories(*lines):
    return types.SimpleNamespace(projects=[types.SimpleNamespace(name=n, home=h, status=s) for n, h, s in lines])


SOME = repositories(("app", "github", "active"), ("moved", "forge", "active"), ("old", "github", "retired"), ("copy", "github", "fork"), ("Site", "github", "paused"))


class Case(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.answer = (200, {"schema": 1, "token": TOKEN, "expires_at": 1})
        self.said = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(mock.patch.dict(os.environ, {"AGENT_BROKER_URL": BROKER, "AGENT_RUN_PLACE": "forge", "GITHUB_API_URL": "http://forge.example/api/v1"}))
        os.environ.pop("GH_TOKEN", None)
        self.projects = mock.Mock(return_value=SOME)
        self.enterContext(mock.patch.object(tick_github, "projects", types.SimpleNamespace(load=self.projects, ProjectsError=projects.ProjectsError, LEFT_ALONE=projects.LEFT_ALONE)))
        self.enterContext(mock.patch.object(brokerclient, "identity_token", return_value="x.y.z"))
        self.enterContext(mock.patch.object(brokerclient, "answer", side_effect=self.broker))

    def broker(self, request, *_args, **_kwargs):
        self.asked.append((request.get_method(), request.full_url, request.data))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Asks(Case):
    def test_names_only_what_still_lives_at_github(self):
        self.assertEqual(tick_github.read_token(CFG), TOKEN)
        self.assertEqual(self.asked, [("POST", BROKER + "/v1/tick/github", b'{"schema":1,"repositories":["Site","app"]}')])
        self.assertEqual(self.said.getvalue().strip(), f"::add-mask::{TOKEN}")

    def test_what_github_s_last_runs_left(self):
        self.projects.return_value = repositories(("moved", "forge", "active"))
        self.assertEqual(tick_github.leftovers_token(CFG), TOKEN)
        self.assertEqual(self.asked, [("POST", BROKER + "/v1/tick/github", b'{"schema":1,"leftovers":true}')])
        self.answer = (409, {"error": "x", "reason": "no_leftovers_now"})
        with self.assertRaisesRegex(tick_github.NoRead, "no_leftovers_now"):
            tick_github.leftovers_token(CFG)

    def test_what_moved_repositories_left(self):
        self.assertEqual(tick_github.moved_token(CFG, ["moved", "also"]), TOKEN)
        self.assertEqual(self.asked, [("POST", BROKER + "/v1/tick/github", b'{"schema":1,"moved":["also","moved"]}')])
        self.assertEqual(self.said.getvalue().strip(), f"::add-mask::{TOKEN}")
        self.answer = (409, {"error": "x", "reason": "not_moved"})
        with self.assertRaisesRegex(tick_github.NoRead, "not_moved"):
            tick_github.moved_token(CFG, ["moved"])

    def test_nothing_is_asked_when_all_have_moved(self):
        self.projects.return_value = repositories(("moved", "forge", "active"), ("old", "github", "retired"))
        self.assertEqual((tick_github.read_token(CFG), self.asked), ("", []))

    def test_no_token_is_said_and_never_guessed(self):
        for answer in ((503, {"error": "unavailable", "reason": "github_422"}), (403, {}), (200, {}), (200, {"token": "a\nb"}), OSError()):
            self.answer = answer
            with self.subTest(answer=answer), self.assertRaises(tick_github.NoRead) as raised:
                tick_github.read_token(CFG)
            self.assertNotIn("a\nb", str(raised.exception))
            self.assertEqual(raised.exception.never, "github_422" in str(answer))
        for reason, never in (("no_app", True), ("not_installed", True), ("github_422", True), ("not_moved", False), ("github_502", False), ("app_files", False), ("", False)):
            self.answer = (503, {"error": "unavailable", "reason": reason})
            with self.assertRaises(tick_github.NoRead) as raised:
                tick_github.moved_token(CFG, ["moved"])
            self.assertEqual(raised.exception.never, never, reason)
        self.projects.return_value = None
        with self.assertRaises(tick_github.NoRead):
            tick_github.read_token(CFG)
        self.projects.side_effect = projects.ProjectsError("line 3")
        with self.assertRaises(tick_github.NoRead):
            tick_github.read_token(CFG)

    def test_given_back_at_github_alone(self):
        with mock.patch.object(tick_github.urllib.request, "urlopen") as opened:
            opened.return_value.__enter__.return_value.status = 204
            self.assertTrue(tick_github.give_back(TOKEN))
            self.assertTrue(tick_github.give_back(""))
        ((request,), _), = opened.call_args_list
        self.assertEqual((request.get_method(), request.full_url), ("DELETE", "https://api.github.com/installation/token"))


class Plans(Case):
    """scripts/plan.py on the forge, as far as its client. Its business is the tests' own: this one's files name its own repositories."""

    def plan(self):
        made = []

        class Stop(Exception):
            pass

        def client(token, api):
            made.append((token, api))
            return mock.MagicMock(api=api)
        with (tempfile.TemporaryDirectory() as folder, mock.patch.object(plan, "GitHub", side_effect=client), mock.patch.object(plan, "_set_alarm", return_value=None),
              mock.patch.object(plan.plancost, "Clock", return_value=mock.Mock(failure=None)), mock.patch.object(plan.plancost, "with_hot", side_effect=Stop),
              mock.patch.object(plan.config, "load", lambda path=None: fx.cfg()), mock.patch.object(plan.schedules, "load_all", lambda path: []),
              mock.patch.object(plan.ghosts_mod, "load", lambda root: None), mock.patch.object(plan.projects, "trial_refusals", lambda *_: []),
              mock.patch.object(plan, "plan_and_write", side_effect=Stop), mock.patch.object(tick_github, "give_back", return_value=True) as back):
            try:
                code = plan.main(["--accounts", "0"])
            except Stop:
                code = "stopped"
        return code, made, [call.args for call in back.call_args_list], folder

    def test_the_token_goes_to_github_never_to_the_forge_and_is_given_back_when_the_plan_fails(self):
        code, made, back, _ = self.plan()
        self.assertEqual((made, back), ([(TOKEN, "https://api.github.com")], [(TOKEN,)]), code)

    def test_no_token_no_plan(self):
        self.answer = (503, {"reason": "no_app"})
        self.assertEqual(self.plan()[:3], (1, [], []))
        self.assertIn("no_app", self.said.getvalue())
        os.environ["AGENT_RUN_PLACE"] = ""
        self.asked.clear()
        self.assertEqual((self.plan()[:3], self.asked), ((1, [], []), []), "a tick at GitHub has its own, or none")

    def test_a_token_of_its_own_is_used_as_today(self):
        os.environ.update(GH_TOKEN="given", AGENT_RUN_PLACE="", GITHUB_API_URL="https://api.example")
        # Its own token, as today; to GitHub's own address, never the runner's GITHUB_API_URL (on the forge the forge's).
        self.assertEqual((self.plan()[1:3], self.asked), (([("given", "https://api.github.com")], []), []))


if __name__ == "__main__":
    unittest.main()
