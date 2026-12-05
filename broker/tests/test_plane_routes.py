"""Every call the broker makes to Plane is one Plane 1.5.1 serves (plane_routes.ROUTES, read
from the backend image the lab runs), and every fake Plane refuses what the real one refuses.

The tracker hub's first mirror in the lab sent PUT to the work-item list: Plane 1.5.1 answers
405 there, the fake answered 201, and every test passed.
"""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import plane_routes  # noqa: E402
import test_broker  # noqa: E402
import test_mirror  # noqa: E402

BROKER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker.py")
ID = "11111111-1111-4111-8111-111111111111"
CALL = re.compile(r'self\._(call|results|get)\(\s*site,\s*\w+,\s*(?:"([A-Z]+)",\s*)?(f?"[^"]*"(?:\s*f?"[^"]*")*|[a-z_]+)')


def plane_calls(source: str) -> list:
    """(method, path, line) for each call to Plane in broker.py, its placeholders filled: an
    item's reference (`work-items/{...['parent']}/`) as ACME-1, anything else as an id. A path
    held in a variable is resolved from where it is made (`base`, the memberships' `path`)."""
    variables = {
        "base": [m.group(1) for m in re.finditer(r'\bbase = f"([^"]+)"', source)],
        "path": [m.group(2) for m in re.finditer(r'memberships\.append\(\("(\w+)", f"([^"]+)"\)\)', source)],
    }
    found = []
    for m in CALL.finditer(source):
        kind, method, expr = m.group(1), m.group(2) or "GET", m.group(3)
        line = source.count("\n", 0, m.start()) + 1
        if expr.startswith(("f\"", "\"")):
            texts = ["".join(part for part in re.findall(r'f?"([^"]*)"', expr))]
        else:
            if expr == "path" and kind == "call" and method == "GET":
                continue                                         # `_get`'s own parameter: its callers are listed
            texts = variables.get(expr)
            if texts is None:
                raise AssertionError(f"broker.py line {line}: a Plane path in `{expr}` this reader cannot resolve; teach it")
        for text in texts:
            text = re.sub(r"\{base\}", variables["base"][0] if variables["base"] else "{base}", text)
            text = re.sub(r"work-items/\{[^}]*parent[^}]*\}", "work-items/ACME-1", text)
            found.append((method, re.sub(r"\{[^}]*\}", ID, text).split("?", 1)[0], line))
    return found


class Routes(unittest.TestCase):
    def test_every_call_in_the_broker_is_one_plane_serves(self):
        with open(BROKER, encoding="utf-8") as handle:
            calls = plane_calls(handle.read())
        self.assertGreaterEqual(len(calls), 30, "the reader of broker.py found the calls")
        for want in (("POST", f"projects/{ID}/work-items/"), ("GET", f"projects/{ID}/work-items/{ID}/activities/"), ("GET", "members/"),
                     ("POST", f"projects/{ID}/modules/{ID}/module-issues/"), ("POST", f"projects/{ID}/work-items/{ID}/comments/")):
            self.assertIn(want, [(m, p) for m, p, _ in calls])
        refused = [(m, p, line, plane_routes.verdict(m, p)) for m, p, line in calls if plane_routes.verdict(m, p)]
        self.assertEqual(refused, [], "Plane 1.5.1 does not serve these (method, path, broker.py line, its answer)")

    def test_the_table_knows_plane(self):
        self.assertIsNone(plane_routes.verdict("POST", f"projects/{ID}/work-items/"))
        self.assertEqual(plane_routes.verdict("PUT", f"projects/{ID}/work-items/"), 405)   # the upsert view exists; no route serves it
        self.assertEqual(plane_routes.verdict("GET", f"projects/{ID}/pages/"), 404)        # no pages in the public API
        self.assertEqual(plane_routes.verdict("PATCH", f"projects/{ID}/work-items/{ID}/activities/"), 405)
        self.assertIsNone(plane_routes.verdict("GET", "work-items/ACME-12/?fields=id"))


class Fakes(unittest.TestCase):
    def test_every_fake_refuses_what_plane_refuses(self):
        url = f"{test_broker.PLANE_URL}/api/v1/workspaces/acme/projects/{test_broker.PROJECT}/work-items/"
        fakes = [test_broker.FakePlane(1_800_000_000), test_mirror.FakePlane()]
        for module in ("test_assignment", "test_create", "test_index", "test_snapshot"):
            mod = __import__(module)
            fakes += [cls(1_800_000_000) for name, cls in vars(mod).items()
                      if isinstance(cls, type) and issubclass(cls, plane_routes.Plane151) and cls.__module__ == module]
        self.assertGreaterEqual(len(fakes), 6)
        for fake in fakes:
            status, _ = fake("PUT", url, {}, b"{}", 5)
            self.assertEqual(status, 405, type(fake).__name__)
            self.assertEqual(fake.refused[-1][2], 405)
            status, _ = fake("GET", url.replace("work-items/", "pages/"), {}, None, 5)
            self.assertEqual(status, 404, type(fake).__name__)


if __name__ == "__main__":
    unittest.main()
