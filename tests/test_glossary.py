"""docs/glossary.md: the engine's glossary, and its entry for "business".

A business is one company the engine works for: one control repository with
its business.yml, one tenant (company) of the session store, and the same
companies BRODEC shows (its architecture docs: "The owner's businesses are the
store's companies; there is one model, not two"). The lab's business lane and
bromigOS's `bromigos business` manifest belong to one business each; neither is
a second meaning. The glossary is engine docs, so it reaches the public tree
and must pass its privacy check. No network."""

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import public_tree  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_github as fx  # noqa: E402

CONTROL_CHECKOUT = os.path.isfile(os.path.join(ROOT, "tests", "test_this_business.py")) and not fx.taken_copy()

GLOSSARY = os.path.join(ROOT, "docs", "glossary.md")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def entry(text, heading):
    """The text under `## heading`, up to the next `## `."""
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1) if match else None


def anchor(heading):
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


class Business(unittest.TestCase):
    def setUp(self):
        self.assertTrue(os.path.isfile(GLOSSARY), "docs/glossary.md is missing")
        self.text = read(GLOSSARY)
        self.business = entry(self.text, "Business")
        self.assertIsNotNone(self.business, "the glossary has no '## Business' entry")
        self.flat = " ".join(self.business.split())

    def test_one_company_one_control_repository(self):
        self.assertIn("one company the engine works for", self.flat)
        self.assertIn("`business.yml`", self.flat)
        self.assertIn("control repository", self.flat)

    def test_the_session_stores_company_and_brodecs_are_one_model(self):
        self.assertIn("tenant of the session store", self.flat)
        self.assertIn('"company" and "business" name the same thing', self.flat)
        self.assertIn("one model, not two", self.flat)
        self.assertIn("BRODEC", self.flat)

    def test_the_lane_and_the_manifest_belong_to_one_business(self):
        self.assertIn("business lane", self.flat)
        self.assertIn("it is not a business of its own", self.flat)
        self.assertIn("`bromigos business` manifest", self.flat)
        self.assertIn("does not make a second kind", self.flat)


class Links(unittest.TestCase):
    def test_every_relative_link_and_anchor_resolves(self):
        text = read(GLOSSARY)
        links = re.findall(r"\]\(([^)\s]+)\)", text)
        self.assertTrue(links)
        for link in links:
            path, _, frag = link.partition("#")
            target = os.path.normpath(os.path.join(ROOT, "docs", path))
            self.assertTrue(os.path.isfile(target), f"{link}: no such file")
            if frag:
                headings = re.findall(r"^#+ (.+)$", read(target), re.M)
                self.assertIn(frag, [anchor(h) for h in headings], f"{link}: no such heading")

    # README.md is this business's own: a copy (tests/make_copy.py, `make`) or a take for another company
    # never carries it. So the check is scoped to the engine's own control checkout, told by its identity
    # (tests/test_this_business.py, which neither carries, and no take's `.engine.json`), the same test as
    # tests/test_first_pass_shadow.py's CONTROL_CHECKOUT, and never by whether README.md is there: in this
    # checkout a missing README fails. The glossary is engine docs and is carried, so the rest runs there too.
    @unittest.skipUnless(CONTROL_CHECKOUT, "not the engine's own control checkout: README.md is that business's own")
    def test_the_readme_points_at_it(self):
        self.assertIn("(docs/glossary.md)", read(os.path.join(ROOT, "README.md")))


class Public(unittest.TestCase):
    def test_passes_the_public_trees_privacy_check(self):
        business = read(os.path.join(ROOT, "business.yml"))
        words_path = os.path.join(ROOT, public_tree.WORDS)
        words = read(words_path) if os.path.isfile(words_path) else ""
        found = public_tree.scan_files({"docs/glossary.md": read(GLOSSARY).encode("utf-8")},
                                       public_tree.rules_for(business, words))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
