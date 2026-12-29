"""The sessions know this control repository by its number at GitHub, wherever
the run is (agentlib/ownrepo.py; docs/sessions.md, "Whose number is in an anchor").

Run: python3 -m unittest discover -s tests -p test_own_number.py -v
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import ledgers_fetch  # noqa: E402
import schedule  # noqa: E402
import session_tick  # noqa: E402
from agentlib import ledgerread, ownissue, ownrepo  # noqa: E402

GITHUBS, FORGES = 1475073738, 9
AT_GITHUB = {"GITHUB_REPOSITORY_ID": str(GITHUBS), "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "812"}
ON_FORGE = {"GITHUB_REPOSITORY_ID": str(FORGES), "GITHUB_SERVER_URL": "https://forge.example", "GITHUB_RUN_ID": "812", "AGENT_RUN_PLACE": "forge"}
SAID = {"schema": 1, "runs": [], "repository_id": str(GITHUBS)}
DOCTOR = SimpleNamespace(name="Shift doctor", kind="doctor", page=False)


class OwnNumber(unittest.TestCase):
    def setUp(self):
        ownrepo.forget()
        self.addCleanup(ownrepo.forget)
        titled = mock.patch.object(session_tick.runtime, "titled_issue", return_value={"number": 100431, "body": ownissue.text("cost-guard", None)})
        titled.start()
        self.addCleanup(titled.stop)

    def at(self, env):
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("AGENT_RUN_PLACE",):
            if name not in env:
                os.environ.pop(name, None)

    def reader(self, broker="http://broker:8080"):
        cfg = SimpleNamespace(org="example-org", control_repo="agents", label=lambda name: name)
        return SimpleNamespace(cfg=cfg, broker=broker, warnings=[], number_asked=False, gh=mock.Mock(**{"repo.return_value": {"id": FORGES}, "issue_edits.return_value": []}))

    def test_at_github_it_is_the_run_s_own_and_nobody_is_asked(self):
        self.at(AT_GITHUB)
        with mock.patch.object(session_tick, "ledger_post", side_effect=AssertionError("nobody")):
            self.assertEqual(session_tick.own_number(self.reader()), GITHUBS)
        self.assertEqual(schedule.own_anchor(None, None, DOCTOR), f"github:{GITHUBS}#100431")

    def test_on_the_forge_it_is_the_broker_s_word_and_never_the_forge_s_number(self):
        self.at(ON_FORGE)
        job, reader = SimpleNamespace(id="cost-guard", name="Cost guard", page=True, audience="owners"), self.reader()
        with mock.patch.object(session_tick, "fresh_identity", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", return_value=(200, SAID)) as asked:
            self.assertEqual(session_tick.page_anchors(reader, [job], say=lambda _line: None), {"cost-guard": f"github:{GITHUBS}#100431"})
            self.assertEqual(session_tick.own_number(reader), GITHUBS)
        self.assertEqual((asked.call_count, reader.warnings), (1, []))
        self.assertEqual(json.loads(asked.call_args.args[0].data), {"schema": 1, "repo": "agents", "ids": []})

    def test_without_the_broker_s_word_there_is_no_anchor_and_it_is_said_once(self):
        job = SimpleNamespace(id="cost-guard", name="Cost guard", page=True, audience="owners")
        for env in (ON_FORGE, {**ON_FORGE, "AGENT_RUN_PLACE": ""}, {**ON_FORGE, "GITHUB_SERVER_URL": "https://github.com"}):
            for answer in ((200, {"schema": 1, "runs": []}), (503, {})):
                with self.subTest(env=env, answer=answer):
                    self.at(env)
                    reader = self.reader()
                    with mock.patch.object(session_tick, "fresh_identity", return_value="a.b.c"), mock.patch.object(session_tick.brokerclient, "answer", return_value=answer):
                        self.assertIsNone(session_tick.own_number(reader))
                        self.assertEqual(session_tick.page_anchors(reader, [job]), {})
                    self.assertEqual(len([w for w in reader.warnings if "number at GitHub is not known" in w]), 1)
                    self.assertIsNone(schedule.own_anchor(None, None, DOCTOR))

    def test_the_ledgers_file_brings_it_to_the_job_that_reads_it(self):
        """The fetching job asks the broker; the next one is another process, and has the file alone."""
        self.at(ON_FORGE)
        cfg = SimpleNamespace(accounts_source="broker", org="example-org", control_repo="agents")

        def answer(request, max_bytes=None, timeout=None):
            if request.full_url.endswith("/v1/sessions/runs/read"):
                return 200, SAID
            return 200, {"schema": 1, "lines": [], "next": 0, "more": False, "check": {"complete": None}}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ledgers_fetch.config, "load", return_value=cfg), \
                mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker:8080", "GITHUB_REPOSITORY": "example-org/agents", "GITHUB_JOB": "ledgers"}), \
                mock.patch.object(ledgers_fetch.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=answer), mock.patch("builtins.print"):
            path = os.path.join(folder, "ledgers.json")
            ledgers_fetch.main(["fetch", path])
            ownrepo.forget()
            self.assertIsNone(schedule.own_anchor(None, None, DOCTOR))
            self.assertIsNotNone(ledgerread.load_file(path))
            self.assertEqual(schedule.own_anchor(None, None, DOCTOR), f"github:{GITHUBS}#100431")
            # Another run's file proves nothing.
            ownrepo.forget()
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "813"}):
                ledgerread.load_file(path)
            self.assertIsNone(ownrepo.number())

    def test_only_a_number_counts(self):
        self.at(ON_FORGE)
        for word in (None, "", "0", "-1", "1x", 1475073738, "1" * 17, ["1"]):
            ownrepo.learn({"repository_id": word})
        for answer in (None, [], "x"):
            ownrepo.learn(answer)
        self.assertIsNone(ownrepo.number())


class NobodyElse(unittest.TestCase):
    """What an anchor is made from, in every file a run executes."""
    # On the forge the broker makes this one's anchor itself (broker/deskcalls.py `parse_prepared`), and the script asks for the number at GitHub alone.
    MAY_READ = {"scripts/agentlib/ownrepo.py", "scripts/desk_prepare.py"}
    # The functions that put one together, from a number their caller gives them.
    MAY_BUILD = {"scripts/agentlib/desk.py": 1, "scripts/agentlib/ghosts.py": 1, "scripts/agentlib/sessions.py": 1}
    NUMBER = re.compile(r"GITHUB_REPOSITORY_ID|FORGEJO_REPOSITORY_ID|GITEA_REPOSITORY_ID|\b(?:github|forgejo|forge|gitea)\.repository_id\b|\bevent\.repository\.id\b")
    ANCHOR = re.compile(r"""["']github:(?:\{|%|["']\s*[+%])""")

    def files(self):
        for top in ("scripts", "room", ".github/workflows", ".forgejo/workflows", ".github/actions"):
            for folder, _dirs, names in os.walk(os.path.join(ROOT, top)):
                for name in names:
                    if name.endswith((".py", ".sh", ".yml", ".yaml", ".js", ".mjs")):
                        path = os.path.join(folder, name)
                        with open(path, encoding="utf-8") as handle:
                            yield os.path.relpath(path, ROOT), handle.read()

    @staticmethod
    def code(text: str) -> str:
        """Without what a sentence says of it: comment lines, and a module's own docstring."""
        text = re.sub(r'\A(?:#!.*\n)?"""[\s\S]*?"""', "", text)
        return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

    def test_no_script_reads_the_run_s_own_repository_number(self):
        found = {path for path, text in self.files() if self.NUMBER.search(self.code(text))}
        self.assertEqual(found, self.MAY_READ, "use agentlib/ownrepo.py `number`: on the lab's forge this variable is the forge's own number, and the sessions know the repository by GitHub's")

    def test_an_anchor_is_built_by_these_functions_alone(self):
        found = {path: len(self.ANCHOR.findall(self.code(text))) for path, text in self.files() if self.ANCHOR.search(self.code(text))}
        self.assertEqual(found, self.MAY_BUILD, "use ghosts.fleet_anchor with agentlib/ownrepo.py `number`")

    def test_a_new_one_would_be_found(self):
        for line in ('own = os.environ["GITHUB_REPOSITORY_ID"]', "  REPO_ID: ${{ github.repository_id }}", "id=$GITHUB_REPOSITORY_ID"):
            self.assertTrue(self.NUMBER.search(self.code(line)), line)
        for line in ('f"github:{repo_id}#{issue}"', "'github:%s#%s' % pair", '"github:" + str(own)'):
            self.assertTrue(self.ANCHOR.search(self.code(line)), line)


if __name__ == "__main__":
    unittest.main()
