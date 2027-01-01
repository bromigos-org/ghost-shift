"""docs/done-contract-handoff.md (control#4118) against the code it
describes. The page hands the prompt wiring of the done contract to an
authorized builder; these tests fail when the code moves away from what the
page tells that builder: a file, link or function it names that no longer
exists, a setting that is not the Lead's or not off by default, contract
limits or keys that differ from lead/sizing.py, or a Plane page form the
engine's own `item_url` does not build. No network."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "docs" / "done-contract-handoff.md"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "lead"))

from agentlib.config import PlaneTickets  # noqa: E402
import lead  # noqa: E402
import sizing  # noqa: E402


def flat(text):
    """The page's text with each run of white space as one space."""
    return re.sub(r"\s+", " ", text)


LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
GITHUB = "https://github.com/bromigos-org/"
PLANE_BASE = "https://plane.example"


def plane_path(key):
    """The page form of a Plane item as the engine's own `item_url` builds it,
    without Plane's address."""
    tickets = PlaneTickets(workspace="bromigos", url=PLANE_BASE, ready_label="ghost-ready", projects=())
    return tickets.item_url(key)[len(PLANE_BASE) + 1:]


def link_problems(text):
    """Each link whose target is not what its label names: a `repo#n` label
    must open that repository's issue n, a code-span file label must open that
    file, and a bare repository name must open that repository. A link of any
    other shape is a problem too, so no link goes unchecked."""
    problems = []
    for label, target in LINK.findall(text):
        ref = re.fullmatch(r"([A-Za-z0-9_.-]+)#(\d+)", label)
        path = re.fullmatch(r"`([^`]+)`", label)
        if ref:
            want = f"{GITHUB}{ref[1]}/issues/{ref[2]}"
            if target != want:
                problems.append(f"[{label}] opens {target}, not {want}")
        elif path:
            if re.match(r"[a-z]+://", target) or (PAGE.parent / target).resolve() != (ROOT / path[1]).resolve():
                problems.append(f"[{label}] opens {target}, not {path[1]}")
        elif re.fullmatch(r"[A-Za-z0-9_.-]+", label):
            if target != f"{GITHUB}{label}":
                problems.append(f"[{label}] opens {target}, not {GITHUB}{label}")
        else:
            problems.append(f"[{label}]({target}) is a link this test cannot check")
    return problems


def plane_problems(text):
    """Each "Plane item KEY" not followed by the page form of that same KEY,
    and each page form on the page not named by its own key just before it."""
    text = flat(text)
    problems = []
    for key, rest in re.findall(r"Plane item ([A-Z]+-\d+) \(([^)]*)", text):
        form = re.match(r"`([^`]+)`", rest)
        if not form or form[1] != plane_path(key):
            problems.append(f"Plane item {key} is followed by {form[1] if form else rest!r}, not {plane_path(key)}")
    for before, key in re.findall(r"(\S+ \S+) \(`bromigos/browse/([A-Z]+-\d+)/`", text):
        if before != f"item {key}":
            problems.append(f"the page form of {key} follows {before!r}, not Plane item {key}")
    return problems


class HandoffMatchesTheCode(unittest.TestCase):
    def setUp(self):
        self.text = PAGE.read_text(encoding="utf-8")
        self.flat = flat(self.text)

    def test_every_relative_link_and_named_path_exists(self):
        targets = [t for t in re.findall(r"\]\(([^)\s]+)\)", self.text) if not re.match(r"[a-z]+://", t)]
        self.assertTrue(targets)
        for target in targets:
            with self.subTest(link=target):
                self.assertTrue((PAGE.parent / target).resolve().exists())
        paths = [p for p in re.findall(r"`([A-Za-z0-9_./-]+\.(?:py|md|json|yml))`", self.text)]
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).exists())

    def test_every_link_opens_what_its_label_names(self):
        links = LINK.findall(self.text)
        self.assertIn(("control#4118", f"{GITHUB}agents/issues/4118"), links)
        self.assertIn(("control#1709", f"{GITHUB}agents/issues/1709"), links)
        self.assertEqual(link_problems(self.text), [])

    def test_every_plane_item_is_followed_by_its_own_page_form(self):
        keys = re.findall(r"Plane item ([A-Z]+-\d+)", flat(self.text))
        self.assertEqual(keys, ["ticket 1558", "ticket 1646", "ticket 1701"])
        self.assertEqual(plane_problems(self.text), [])

    def test_a_ticket_id_as_plain_text_next_to_an_unrelated_link_is_refused(self):
        """A substring check passes these pages, since every id is in the
        text; the link checks refuse them, since no link opens it."""
        wrong_issue = "This ticket, control#4118 ([control#4118](https://github.com/example-org/control/issues/1709))."
        self.assertTrue(link_problems(wrong_issue))
        beside = "The ticket control#4118: [the narrowing](https://github.com/example-org/control/issues/1709)."
        self.assertTrue(link_problems(beside))
        wrong_file = "Pinned by [`ghost.lock.json`](../business.yml)."
        self.assertTrue(link_problems(wrong_file))
        wrong_repo = "The [ghost](https://github.com/example-org/control) repository."
        self.assertTrue(link_problems(wrong_repo))
        wrong_form = "Plane item ticket 1701 (`bromigos/browse/ticket 1558/`)."
        self.assertTrue(plane_problems(wrong_form))
        no_form = "Plane item ticket 1701 (see control#4118)."
        self.assertTrue(plane_problems(no_form))
        orphan = "ticket 1701 is next to it: the ticket (`bromigos/browse/ticket 1558/`)."
        self.assertTrue(plane_problems(orphan))
        right = (
            "Plane item ticket 1701 (`bromigos/browse/ticket 1701/`, "
            "[control#4118](https://github.com/example-org/control/issues/4118))."
        )
        self.assertEqual(link_problems(right) + plane_problems(right), [])

    def test_the_named_setting_is_the_leads_and_off_by_default(self):
        self.assertIn("`done_contract`", self.text)
        self.assertIn("done_contract", lead.Settings.__dataclass_fields__)
        self.assertIs(lead.Settings.__dataclass_fields__["done_contract"].default, False)
        self.assertIn("off by default", self.flat)

    def test_the_named_functions_exist_in_the_leads_planning_code(self):
        named = set(re.findall(r"`([a-z_]+)` and `([a-z_]+)` open a milestone", self.flat)[0])
        self.assertEqual(named, {"milestone_gate", "may_start"})
        for name in named:
            self.assertTrue(callable(getattr(sizing, name, None)), name)

    def test_the_contract_shape_on_the_page_is_what_the_lead_accepts(self):
        """The page's bounds and keys, fed to the Lead's own parser: a contract
        at each bound is accepted, one past it (or a criterion missing the
        `check` or `pass` the page names) is refused."""
        criteria = re.search(r"(\d+) to (\d+) criteria", self.flat)
        milestones = re.search(r"(\d+) to (\d+) milestones", self.flat)
        low_c, high_c = int(criteria[1]), int(criteria[2])
        low_m, high_m = int(milestones[1]), int(milestones[2])

        def contract(n_criteria, n_milestones, drop=None):
            rows = []
            for n in range(1, n_criteria + 1):
                row = {"criterion": f"Criterion number {n}", "check": f"python3 -m unittest t{n}", "pass": "exit 0"}
                if drop:
                    row.pop(drop)
                rows.append(row)
            groups = [[] for _ in range(n_milestones)]
            for n in range(1, n_criteria + 1):
                groups[min(n, n_milestones) - 1].append(n)
            steps = [{"title": f"Milestone {m}", "criteria": g} for m, g in enumerate(groups, 1)]
            return {"criteria": rows, "milestones": steps}

        def accepted(raw):
            return sizing.parse_contract(raw, lead.text_ok)[0] is not None

        self.assertEqual((low_c, low_m), (1, 1))
        self.assertTrue(accepted(contract(low_c, low_m)))
        self.assertTrue(accepted(contract(high_c, high_m)))
        self.assertFalse(accepted(contract(high_c + 1, high_m)), "more criteria than the page allows")
        self.assertFalse(accepted(contract(high_m + 1, high_m + 1)), "more milestones than the page allows")
        self.assertFalse(accepted({"criteria": [], "milestones": []}), "fewer than the page's least")
        for key in ("check", "pass"):
            with self.subTest(missing=key):
                self.assertIn(f"`{key}`", self.text)
                self.assertFalse(accepted(contract(1, 1, drop=key)))

    def test_the_plane_page_form_is_the_one_item_url_builds(self):
        form = re.search(r"`<Plane's address>/([^`]+)`", self.text)[1]
        base = "https://plane.example"
        built = PlaneTickets(workspace="bromigos", url=base, ready_label="ghost-ready", projects=()).item_url("ticket 1")
        self.assertEqual(form.replace("<key>", "ticket 1"), built[len(base) + 1:])
        self.assertNotRegex(self.text, r"https?://plane", "no lab host name in the repository")


if __name__ == "__main__":
    unittest.main()
