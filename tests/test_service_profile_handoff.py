"""Handing over a verified service profile (docs/how-it-works.md, "Handing
over a verified service profile"; ticket 1715, the rest of control#1267).

The page says what is true of the code today and who lands each piece of
the wiring. These tests keep those claims true: projects.yml takes no
service-profile key, the memory class (`sandbox`) is the per-repository
input dispatch reads, `shell_label` never makes up a label, each file the
page calls gated or closed is so in controlpaths, and no `bromigos` command
or script here stands in for the installed one. No network."""

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import controlpaths, lanes, projects  # noqa: E402

PAGE = os.path.join(ROOT, "docs", "how-it-works.md")
CLI = os.path.join(ROOT, "docs", "cli.md")

ENTRY = """\
projects:
  app:
    status: active
    about: "The company's web app."
    visibility: private
    healthy: [ci-green]
"""


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def section(text, heading):
    start = text.index(heading + "\n")
    rest = text[start + len(heading) + 1:]
    end = re.search(r"^#{2,3} ", rest, re.M)
    return rest[:end.start()] if end else rest


def anchors(text):
    """GitHub's anchor for each heading: lower case, spaces to hyphens, other
    punctuation dropped."""
    return {re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
            for heading in re.findall(r"^#{1,6} (.+)$", text, re.M)}


class ThePage(unittest.TestCase):
    def setUp(self):
        self.text = read(PAGE)
        self.body = section(self.text, "### Handing over a verified service profile")

    def test_the_handover_carries_every_fact_the_checklist_verifies(self):
        # The checklist's items are read from the checklist itself: an item
        # added there and not carried by the handover note fails here.
        checklist = section(self.text, "### Before enabling a service profile")
        facts = [name.lower() for name in re.findall(r"^- \*\*(.+?)\.\*\*", checklist, re.M)]
        self.assertGreaterEqual(len(facts), 5)
        start = self.body.index("**What the handover carries.**")
        carries = self.body[start:self.body.index("\n\n", start)].lower()
        for fact in facts:
            self.assertIn(fact, carries, fact)

    def test_what_it_calls_gated_and_closed_is_so(self):
        # Each file path the section names is followed, in its sentence, by
        # the status the page gives it; controlpaths decides whether it holds.
        seen = {}
        for sentence in re.split(r"(?<=[.:])\s+(?=[A-Z*`])|\n", self.body):
            for match in re.finditer(r"`([\w./-]+(?:\.py|\.yml|/))`", sentence):
                path = match.group(1)
                said = re.search(r"\b(open|gated|closed)\b", sentence[match.end():])
                if said is None:
                    continue
                probe = path + "work.yml" if path.endswith("/") else path
                real = "closed" if controlpaths.control_closed(probe) else "gated" if controlpaths.control_gated(probe) else "open"
                self.assertEqual(said.group(1), real, path)
                seen[path] = real
        # Every engine file, workflow and projects.yml the section names has
        # its status said; other files (business.yml) are named for another
        # reason and need none.
        named = {path for path in re.findall(r"`([\w./-]+(?:\.py|\.yml|/))`", self.body)
                 if path.startswith(("scripts/", ".github/")) or path == "projects.yml"}
        self.assertEqual(named - set(seen), set())
        self.assertTrue({"gated", "open", "closed"} <= set(seen.values()), seen)

    def test_each_file_it_names_exists(self):
        # Every file name in the section, in code or bare, in a link or in
        # the text, is a file here: at the root, or beside this page.
        files = set(re.findall(r"(?<![\w/.-])([\w.-]+(?:/[\w.-]+)*(?:\.py|\.yml|\.md|/))(?![\w-])", self.body))
        self.assertTrue({"projects.yml", "business.yml", ".github/workflows/work.yml", "scripts/work.py"} <= files, files)
        for path in files:
            self.assertTrue(os.path.exists(os.path.join(ROOT, path)) or os.path.exists(os.path.join(ROOT, "docs", path)), path)

    def test_links_resolve(self):
        # Every link in the section and the checklist goes to a heading that
        # is there, by GitHub's anchor for it.
        text = section(self.text, "### Before enabling a service profile") + self.body
        links = re.findall(r"\]\(([^)\s]+)\)", text)
        self.assertTrue(links)
        for link in links:
            name, _, anchor = link.partition("#")
            target = os.path.join(ROOT, "docs", name) if name else PAGE
            self.assertTrue(os.path.exists(target), link)
            if anchor:
                self.assertIn(anchor, anchors(read(target)), link)


class TodaysCode(unittest.TestCase):
    def test_projects_yml_takes_no_service_profile_key(self):
        for line in ("    services: [postgres]\n", "    image: ghcr.io/acme/sandbox:1\n", "    start_hook: ./start.sh\n",
                     "    service_profile: web\n"):
            key = line.split(":")[0].strip()
            with self.subTest(key=key), self.assertRaisesRegex(projects.ProjectsError, re.escape(key)):
                projects.parse(ENTRY + line)

    def test_the_memory_class_is_the_per_repository_input(self):
        registry = projects.parse(ENTRY + "    sandbox: large\n")
        self.assertEqual(registry.sandbox("app"), "large")
        self.assertEqual(projects.parse(ENTRY).sandbox("app"), "standard")
        with self.assertRaisesRegex(projects.ProjectsError, "sandbox must be"):
            projects.parse(ENTRY + "    sandbox: prepared\n")

    def test_shell_label_picks_the_sizes_configured_label_and_never_makes_one_up(self):
        # The lab has the standard set, its wide label, a small amd64 set and
        # a large wide set only. Each size and architecture gets the label
        # the page's path describes; a size the lab has no set for (amd64
        # large, the prepared sandbox that has no label yet) falls back to the
        # standard set, never to a label built from the size's name.
        shell, wide, sizes = "pool", "pool-any", ("pool-small", "pool-large-any")
        want = {
            ("amd64", "small"): "pool-small",
            ("amd64", "standard"): "pool",
            ("amd64", "large"): "pool",
            ("amd64", "prepared"): "pool",
            ("amd64", ""): "pool",
            ("any", "small"): "pool-small",
            ("any", "standard"): "pool-any",
            ("any", "large"): "pool-large-any",
            ("any", "prepared"): "pool-any",
            ("any", ""): "pool-any",
        }
        for (arch, size), label in want.items():
            with self.subTest(arch=arch, size=size):
                self.assertEqual(lanes.shell_label(arch, size, shell, wide, sizes), label)
        self.assertEqual(lanes.shell_label("amd64", "large", "", "", ()), "")

    def test_no_service_profile_command_or_script_stands_in(self):
        self.assertNotRegex(read(CLI).lower(), r"bromigos [a-z ]*(profile|services?)\b")
        scripts = os.listdir(os.path.join(ROOT, "scripts"))
        self.assertEqual([name for name in scripts if re.search(r"service.?profile|sandbox.?profile", name)], [])


if __name__ == "__main__":
    unittest.main()
