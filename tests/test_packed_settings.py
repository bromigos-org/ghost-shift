"""What a model's job gets of this repository loads its settings there: the gate's and the second reader's archives
(scripts/review.py `handover`, `pack_for_claude`) and a work run's (scripts/work.py `prepare`, tests/test_act_and_work.py)
carry projects.yml beside business.yml. Without it the job reads the control repository as one on GitHub, and
`ledger_sources.reviews: store`, right for one on the lab's forge, is refused: every gate would stop.

Run: python3 -m unittest discover -s tests -p 'test_packed_settings.py'
"""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github as fx  # noqa: E402
import review  # noqa: E402
from agentlib import config, handoff  # noqa: E402

MOVED = 'projects:\n  control:\n    status: trial\n    about: "The control repository."\n    visibility: private\n    home: forge\n'


class Packed(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp, self.root = temp.name, os.path.join(temp.name, "control")
        os.makedirs(self.root)
        for name in ("scripts", "prompts", "schedules"):
            os.symlink(os.path.join(ROOT, name), os.path.join(self.root, name))
        self.write("business.yml", fx.BUSINESS + "\nledger_sources:\n  reviews: store\n")
        for patch in (mock.patch.dict(os.environ, {"RUNNER_TEMP": self.temp}), mock.patch.object(config, "repo_root", return_value=self.root)):
            patch.start()
            self.addCleanup(patch.stop)
        review.workdir()

    def write(self, name, text):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    def archives(self):
        prompt = os.path.join(self.temp, "prompt.md")
        with open(prompt, "w", encoding="utf-8") as handle:
            handle.write("p")
        self.assertEqual(review.handover(), 0)
        return {"the gate's": os.path.join(self.temp, "review-work.tar"), "the second reader's": review.pack_for_claude(prompt)}

    def loads(self, tar):
        """What the settings in the unpacked copy say, loaded in a process of its own as the job does."""
        area = tempfile.mkdtemp(dir=self.temp)
        handoff.unpack(tar, area)
        env = {"PATH": os.environ["PATH"], "PYTHONPATH": os.path.join(area, "control", "scripts"), "GITHUB_SERVER_URL": "https://github.com"}
        done = subprocess.run([sys.executable, "-B", "-c", "from agentlib import config; print(config.load(need_timezone=False).ledger_sources)"],
                              env=env, cwd=area, capture_output=True, text=True)
        return done.stdout.strip() or done.stderr.strip().splitlines()[-1]

    def test_reviews_in_the_store_load_in_every_packed_copy(self):
        self.write("projects.yml", MOVED)
        for whose, tar in self.archives().items():
            with self.subTest(whose):
                self.assertEqual(self.loads(tar), "{'reviews': 'store'}")

    def test_a_business_without_a_list_is_packed_and_still_on_github(self):
        for whose, tar in self.archives().items():
            with self.subTest(whose):
                self.assertIn("can't be store yet", self.loads(tar))


if __name__ == "__main__":
    unittest.main()
