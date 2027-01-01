"""The vendored copy of the lab's Plane Job scripts (broker/tests/plane_lab, for plane_e2e.sh) is
the one VENDORED.json names, and the Plane the route table and the end-to-end check stand for is
the one the lab runs (the lab's repository keeps the same two numbers in helm/plane/vendored.json, and its
check fails when helm/plane/content or the Plane pin moves without them)."""

import hashlib
import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LAB = os.path.join(HERE, "plane_lab")


def content_sha256(files: dict, read) -> str:
    """The same number the lab's check makes: each vendored file's path in the lab's repository and its
    sha256, one line each, sorted by path, hashed."""
    lines = "".join(f"{path[len('helm/plane/content/'):]} {hashlib.sha256(read(path, local)).hexdigest()}\n" for path, local in sorted(files.items()))
    return hashlib.sha256(lines.encode()).hexdigest()


class Vendored(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(LAB, "VENDORED.json"), encoding="utf-8") as f:
            self.doc = json.load(f)

    def test_the_files_are_the_ones_it_names(self):
        def read(_path, local):
            with open(os.path.join(LAB, local), "rb") as f:
                return f.read()
        self.assertRegex(self.doc["homelab_sha"], r"^[0-9a-f]{40}$")
        self.assertEqual(content_sha256(self.doc["files"], read), self.doc["content_sha256"],
                         "a vendored file changed by hand: re-vendor from the lab's repository and update VENDORED.json")
        listed = set(self.doc["files"].values()) | {"VENDORED.json", "seed_people.py"}
        self.assertEqual(set(os.listdir(LAB)) - {"__pycache__"}, listed)

    def test_the_route_table_is_for_the_plane_the_lab_runs(self):
        with open(os.path.join(HERE, "plane_routes.py"), encoding="utf-8") as f:
            header = f.read(2000)
        digest = self.doc["images"]["plane_backend"].rsplit("@", 1)[1]
        self.assertIn(digest, header, "the lab's Plane moved: regenerate plane_routes.py from its image")
        for name, ref in self.doc["images"].items():
            self.assertRegex(ref, r"@sha256:[0-9a-f]{64}$", name)


if __name__ == "__main__":
    unittest.main()
