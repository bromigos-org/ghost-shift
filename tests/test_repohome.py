"""Where a repository lives, read alone (agentlib/repohome.py): the merge
queue's lane decides by it, so what it brings with it is held here."""
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, SCRIPTS)

from agentlib import projects, repohome  # noqa: E402

BOTH = "projects:\n  app:\n    about: \"An app.\"\n  lab:\n    home: forge\n"


class Alone(unittest.TestCase):
    def load(self, text, name="projects.yml"):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "projects.yml"), "w", encoding="utf-8") as handle:
                handle.write(text)
            return repohome.load_homes(os.path.join(folder, name))

    def test_it_brings_two_files_of_the_engine(self):
        said = subprocess.run([sys.executable, "-I", "-c", "import os, sys; sys.path.insert(0, sys.argv[1]); from agentlib import repohome; "
                               "print(sorted(n for n, m in sys.modules.items() if os.path.abspath(getattr(m, '__file__', None) or '/').startswith(os.path.abspath(sys.argv[1]))))", SCRIPTS], capture_output=True, text=True, check=True)
        self.assertEqual(said.stdout.strip(), "['agentlib.miniyaml', 'agentlib.repohome']")
        self.assertFalse(os.path.exists(os.path.join(SCRIPTS, "agentlib", "__init__.py")), "it would be loaded too")

    def test_where_each_lives(self):
        homes = self.load(BOTH)
        self.assertEqual([repohome.home(homes, name) for name in ("app", "LAB", "other")], ["github", "forge", None])
        self.assertEqual(repohome.home(self.load("projects:\n  app:\n    about: x\n"), "other"), "github")
        self.assertIsNone(repohome.home(None, "app"))

    def test_no_file_is_none_moved_and_a_bad_one_raises(self):
        self.assertEqual(self.load(BOTH, "none.yml").projects, ())
        for bad in ("", "projects: x\n", "projects:\n  app: x\n", "projects:\n  app:\n    home: Forge\n", "projects:\n  app:\n    home: true\n", "projects:\n  app:\n    hoem: forge\n", "projects:\n  app:\n    Home: forge\n", "projects:\n  app:\n    homes: forge\n", "\tx", BOTH + "  LAB:\n    home: github\n"):
            with self.assertRaises(repohome.ProjectsError, msg=bad):
                self.load(bad)
        with self.assertRaises(repohome.ProjectsError):
            repohome.load_homes("/no-such-folder/projects.yml")
        self.assertIs(projects.ProjectsError, repohome.ProjectsError)

    def test_it_says_what_the_whole_reader_says(self):
        path = os.path.join(SCRIPTS, "..", "projects.yml")
        self.assertEqual([(p.name, p.home) for p in repohome.load_homes(path).projects], [(p.name, p.home) for p in projects.load_homes(path).projects])


if __name__ == "__main__":
    unittest.main()
