"""ghosts/labels.json: the labels each organisation on the lab forge has (scripts/org_labels.py)."""
import ast
import contextlib
import io
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github  # noqa: E402
from agentlib import controlpaths, decidinglabels, trackers  # noqa: E402
import org_labels  # noqa: E402


class OrgLabels(unittest.TestCase):
    def test_every_stop_reason_is_among_them(self):
        self.assertEqual([name for name in org_labels.ALSO if name.startswith("stop:") and not trackers.HANDOFF_LABEL_RE.fullmatch(name)], [])
        self.assertEqual(sum(name.startswith("stop:") for name in org_labels.ALSO), trackers.HANDOFF_LABEL_RE.pattern.count("|"), "each of them")

    def test_each_name_it_knows_decides_something(self):
        cfg = fake_github.own_business()
        more = decidinglabels.of(cfg)
        self.assertEqual([name for name in org_labels.known(cfg, []) if not decidinglabels.decides(name, more)], [])

    def run_it(self, *args, labels=()):
        said = io.StringIO()
        cfg = fake_github.own_business()
        gh = mock.Mock(paginate=lambda path, *_a, **_k: list(labels) if path.endswith(f"/{cfg.control_repo}/labels") else [])
        with mock.patch.object(org_labels.config, "load", lambda: cfg), mock.patch.object(org_labels.config, "repo_root", lambda: self.root), mock.patch.object(org_labels.schedules, "load_all", lambda _d: []), \
                mock.patch.object(org_labels.runtime, "github_from_env", lambda _name: gh), contextlib.redirect_stdout(said):
            return org_labels.main(list(args)), said.getvalue()

    def test_a_mark_the_broker_puts_on_a_pull_request_is_there(self):
        """The broker opens none whose marks did not take (`labels_not_set`)."""
        with open(os.path.join(ROOT, "broker", "forgetokens.py"), encoding="utf-8") as handle:
            marks = ast.literal_eval(re.search(r"(?m)^PULL_LABELS = (\(.*?\))", handle.read()).group(1))
        self.assertIn("agent-gated-path", marks)
        self.assertLessEqual({*marks, controlpaths.RUNNER_LABEL, controlpaths.TWO_LABEL} - {"agent"}, org_labels.known(fake_github.own_business(), []))

    def test_it_adds_what_is_missing_and_changes_nothing_else(self):
        with tempfile.TemporaryDirectory() as self.root:
            os.mkdir(os.path.join(self.root, "ghosts"))
            path = os.path.join(self.root, org_labels.FILE)
            org_labels.write(path, [{"name": "hold", "color": "aa0000", "description": "Waits"}])
            self.assertEqual(self.run_it()[0], 1)
            self.assertEqual(self.run_it("--write")[0], 0)
            self.assertEqual(self.run_it()[0], 0)
            code, said = self.run_it("--github", labels=[{"name": "Agent-Extra", "color": "00FF00", "description": "x"}, {"name": "nice", "color": "ffffff"}])
            self.assertEqual((code, said.splitlines()[-1].strip()), (1, "agent-extra"))
            self.assertEqual(self.run_it("--write", "hold:release")[0], 0)
            self.assertEqual(self.run_it("--write", "nice")[0], 2)
            rows = {row["name"]: row for row in org_labels.read(path)}
            cfg = fake_github.own_business()
            self.assertEqual([len(rows), rows[cfg.label("ready")]["color"]], [len(org_labels.known(cfg, [])) + 1, "ededed"])
            self.assertEqual((rows["hold"]["color"], rows["hold:release"]["color"], "nice" in rows), ("aa0000", "ededed", False))

    def test_a_file_out_of_shape_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "labels.json")
            for rows in ([{"name": "Hold", "color": "aa0000", "description": ""}], [{"name": "hold", "color": "#aa0000", "description": ""}], [{"name": "hold", "color": "aa0000"}],
                         [{"name": "hold", "color": "aa0000", "description": ""}] * 2):
                org_labels.write(path, rows)
                with self.assertRaises(ValueError):
                    org_labels.read(path)


if __name__ == "__main__":
    unittest.main()
