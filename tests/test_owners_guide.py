"""docs/owners-guide.md: the owner's guide to the lead (what it starts by
itself, what it always asks, what it never does, how to pause or stop it,
and the decision list). It is held to the business's policy.yml here, so a
kind added to a list there cannot go unexplained in the guide. No network.

Which list a kind stands in is one business's value, so it is not asserted
here (tests/test_this_business.py is the one module that may): only that
every kind any list names is explained, once, in one of the guide's three
lists."""

import os
import re
import sys
import unittest

import fake_github  # noqa: F401  (sets up the import path)
from fake_github import own_policy, taken_copy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import public_tree  # noqa: E402

DOCS = os.path.join(ROOT, "docs")
GUIDE = os.path.join(DOCS, "owners-guide.md")
# The business's own registers (standing-decisions.yml, company-rules.yml) are
# its files, not the engine's: tests/make_copy.py, the public tree and a take
# carry none of this business's. In this business's own checkout (its
# tests/test_this_business.py, and no take's marker) the guide's naming of
# them is held to the files; elsewhere only the engine's are.
OWN_CHECKOUT = os.path.isfile(os.path.join(ROOT, "tests", "test_this_business.py")) and not taken_copy()

# The guide's three lists, by the heading of their section, and the
# policy.yml list each one shows.
LISTS = {"Starts by itself": "start_kinds", "Always asks": "ask_kinds", "Never does": "never_kinds"}
ROW = re.compile(r"^\|\s*`([a-z][a-z0-9-]*)`\s*\|")
LINK = re.compile(r"\]\(([^)\s]+)\)")


def text(path: str = GUIDE) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def sections(body: str) -> dict:
    """{heading of a `## ` section: its text, up to the next `## `}."""
    out, name = {}, None
    for line in body.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            out[name] = []
        elif name is not None:
            out[name].append(line)
    return {name: "\n".join(lines) for name, lines in out.items()}


def listed(body: str) -> dict:
    """{heading in LISTS: the kinds the first column of its tables names, in order}."""
    parts = sections(body)
    return {heading: [m.group(1) for m in map(ROW.match, parts.get(heading, "").splitlines()) if m] for heading in LISTS}


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation but `-` and `_` gone, spaces to `-`."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def anchors(path: str) -> set:
    return {slug(line.lstrip("#")) for line in text(path).splitlines() if re.match(r"^#{1,6} ", line)}


class Lists(unittest.TestCase):
    def setUp(self):
        self.body = text()
        self.lists = listed(self.body)

    def test_each_list_has_its_section_and_kinds(self):
        for heading in LISTS:
            self.assertIn(heading, sections(self.body), f"the guide has no section `## {heading}`")
            self.assertTrue(self.lists[heading], f"the section `## {heading}` lists no kind in a table")

    def test_no_kind_is_in_two_lists_or_twice_in_one(self):
        every = [kind for kinds in self.lists.values() for kind in kinds]
        twice = sorted({kind for kind in every if every.count(kind) > 1})
        self.assertEqual(twice, [], "a kind the guide lists more than once")

    def test_every_kind_policy_yml_lists_is_explained(self):
        policy = own_policy()
        explained = {kind for kinds in self.lists.values() for kind in kinds}
        for heading, field in LISTS.items():
            missing = sorted(set(getattr(policy, field)) - explained)
            self.assertEqual(missing, [], f"policy.yml lists these kinds ({field}) and the guide explains none of them")

    def test_listed_finds_the_kinds_of_a_table_and_nothing_else(self):
        body = ("## Starts by itself\n\n| Kind | What |\n| --- | --- |\n| `fix` | a fix |\n| `docs` | docs |\n\nNot `chore`.\n"
                "## Always asks\n\n| `release` | a release |\n## Never does\n\n- `money`, in a list, is not a row\n")
        self.assertEqual(listed(body), {"Starts by itself": ["fix", "docs"], "Always asks": ["release"], "Never does": []})


class Stopping(unittest.TestCase):
    def test_pause_and_stop_name_every_switch(self):
        part = sections(text()).get("Pausing and stopping it", "")
        for word in ("LEAD_AUTOSTART", "AGENTS_ENABLED", "lead.enabled", "lead.review_by", "agent-ready",
                     "sessions.md#orders-stop-pause-resume"):
            self.assertIn(word, part, f"the section on pausing and stopping does not name {word}")


class DecisionList(unittest.TestCase):
    def test_it_names_where_the_decisions_are_and_they_exist(self):
        part = sections(text()).get("The decision list", "")
        for name, path, engines in (("decisions/README.md", os.path.join(DOCS, "decisions", "README.md"), True),
                                    ("standing-decisions.yml", os.path.join(ROOT, "standing-decisions.yml"), False),
                                    ("company-rules.yml", os.path.join(ROOT, "company-rules.yml"), False),
                                    ("Lead <year>-<month>", None, True)):
            self.assertIn(name, part, f"the decision list does not name {name}")
            if path and (engines or OWN_CHECKOUT):
                self.assertTrue(os.path.isfile(path), f"{name} is named but not in the repository")


class Links(unittest.TestCase):
    def test_every_link_reaches_a_file_and_its_heading(self):
        broken = []
        for target in LINK.findall(text()):
            if re.match(r"^[a-z]+:", target):
                continue
            path, _, anchor = target.partition("#")
            full = os.path.normpath(os.path.join(DOCS, path)) if path else GUIDE
            if not os.path.isfile(full):
                broken.append(f"{target}: no such file")
            elif anchor and full.endswith(".md") and anchor not in anchors(full):
                broken.append(f"{target}: no such heading")
        self.assertEqual(broken, [])

    def test_slug_is_githubs(self):
        self.assertEqual(slug("`policy.yml`"), "policyyml")
        self.assertEqual(slug("Trust: when the bot's `agent-ready` counts"), "trust-when-the-bots-agent-ready-counts")
        self.assertEqual(slug("`lead_scope`: a ticket cannot widen itself"), "lead_scope-a-ticket-cannot-widen-itself")


class Private(unittest.TestCase):
    def test_nothing_the_public_build_refuses_by_its_fixed_rules(self):
        rules = [(label, re.compile(pattern), secret) for label, pattern, secret in public_tree.RULES]
        self.assertEqual(public_tree.scan_text("docs/owners-guide.md", text(), rules), [])


if __name__ == "__main__":
    unittest.main()
