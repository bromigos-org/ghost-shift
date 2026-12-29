"""The web tool's docs say what the code does (docs/schedules.md, "When a
page is rendered").

The section is read as it is on disk and held to the code's own values: every
read mode `fetch_page` reports (`localmodel.READ_MODES`), every limit in its
table (`localmodel.MAX_*`, the defaults of `jsrender.Limits`), every reason
the sandbox records for a refused request (`Sandbox._refuse`'s reasons, read
from jsrender's source), and every reason a render gives in words when it did
not happen (each `why_not` and `why` of jsrender, read from its syntax tree).
A mode, limit or reason added to the code and not to the docs fails here.
Its links and anchors must resolve, so the page renders with no dead link.

    python3 -m unittest discover -s tests -p test_web_tool_docs.py -v
"""

import ast
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import jsrender, localmodel  # noqa: E402

SCHEDULES = os.path.join(ROOT, "docs", "schedules.md")
SECURITY = os.path.join(ROOT, "docs", "security.md")
JSRENDER = os.path.join(ROOT, "scripts", "agentlib", "jsrender.py")
MB = 1024 * 1024


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def section(text, heading):
    """The text under `## heading`, its `###` subsections included, up to the next `## `."""
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1) if match else ""


def flat(text):
    return " ".join(text.split())


def anchor(heading):
    # GitHub's: lower case, punctuation but - and _ dropped, spaces to hyphens.
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def row(text, name):
    """The one table row that names `name` in backticks."""
    rows = [line for line in text.splitlines() if line.startswith("|") and f"`{name}`" in line]
    return rows[0] if len(rows) == 1 else ""


def reasons():
    """Every reason in words a render can give when it did not happen: the
    strings given as `why_not=` or assigned to `why` or `navigation_failure`
    in jsrender, the module's constants they name resolved, and of an
    f-string its fixed start (`the browser failed (`)."""
    tree = ast.parse(read(JSRENDER))
    constants = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                 and isinstance(n.value.value, str) for t in n.targets if isinstance(t, ast.Name)}
    values = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "why_not":
            values.append(node.value)
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("why", "navigation_failure") for t in node.targets):
            values.append(node.value)
    found = set()
    for value in values:
        for part in ast.walk(value):
            if isinstance(part, ast.Constant) and isinstance(part.value, str) and part.value:
                found.add(part.value)
            elif isinstance(part, ast.Name) and part.id in constants:
                found.add(constants[part.id])
            elif isinstance(part, ast.JoinedStr) and part.values and isinstance(part.values[0], ast.Constant):
                found.add(part.values[0].value)
    # A JoinedStr's own pieces are walked too: keep only what is a reason's start, never its tail (")").
    return {r for r in found if len(r) > 3}


class Section(unittest.TestCase):
    def setUp(self):
        self.text = section(read(SCHEDULES), "When a page is rendered")
        self.assertTrue(self.text, "docs/schedules.md has no '## When a page is rendered'")
        self.flat = flat(self.text)


class Modes(Section):
    def test_every_read_mode_has_its_row(self):
        self.assertEqual(len(localmodel.READ_MODES), 7)
        for mode in localmodel.READ_MODES:
            self.assertTrue(row(self.text, mode), f"no one row of the read modes' table for `{mode}`")

    def test_it_says_where_the_modes_show_and_what_never_does(self):
        self.assertIn("### How each page was read", self.text)
        self.assertIn("`Page read: <mode>.`", self.text)
        self.assertIn("`Page read: <mode> (<why>).`", self.text)
        self.assertIn("under `pages`", self.flat)
        self.assertIn("Neither ever holds the page's address or its text", self.flat)

    def test_what_the_model_got_is_the_code_s_own_words(self):
        start, end = localmodel.NOT_RENDERED.split("{why}")
        self.assertTrue(start.startswith("[Not rendered: ") and start.endswith(" and "))
        self.assertIn(f"[Not rendered: … and <why>{end}", self.flat)
        self.assertIn("Not opened: only public http(s) pages can be opened.", self.flat)
        self.assertIn("That could not be fetched.", self.flat)
        self.assertIn("[Rendered: this page draws its text with JavaScript, so it was opened in a sandboxed browser", self.flat)


class Limits(Section):
    def test_each_limit_is_the_code_s_value(self):
        defaults = jsrender.Limits()
        expected = {
            "localmodel.MAX_TOOL_CALLS": str(localmodel.MAX_TOOL_CALLS),
            "localmodel.MAX_PAGE_BYTES": f"{localmodel.MAX_PAGE_BYTES // MB} MB",
            "localmodel.MAX_PAGE_CHARS": f"{localmodel.MAX_PAGE_CHARS:,}",
            "jsrender.Limits.chars": f"{defaults.chars:,}",
            "jsrender.Limits.seconds": str(int(defaults.seconds)),
            "jsrender.Limits.requests": str(defaults.requests),
            "jsrender.Limits.bytes": f"{defaults.bytes // MB} MB",
        }
        self.assertEqual(localmodel.MAX_PAGE_BYTES % MB, 0)
        self.assertEqual(defaults.bytes % MB, 0)
        for name, value in expected.items():
            line = row(self.text, name)
            self.assertTrue(line, f"no one row of the limits' table names `{name}`")
            cells = [c.strip() for c in line.strip("|").split("|")]
            self.assertTrue(cells[1].startswith(value), f"`{name}` is {value} in the code, the docs say {cells[1]!r}")

    def test_the_sandbox_bullets_agree(self):
        defaults = jsrender.Limits()
        self.assertIn(f"A {int(defaults.seconds)}-second wall-clock deadline", self.flat)
        self.assertIn(f"at most {defaults.requests} requests and {defaults.bytes // MB} MB", self.flat)


class Sandbox(Section):
    def test_every_refusal_reason_is_named(self):
        named = set(re.findall(r'_refuse\([\w.]+, "(\w+)"\)', read(JSRENDER)))
        self.assertEqual(named, {"method", "egress", "time", "size", "unreachable", "redirect"})
        for reason in named:
            self.assertIn(f"`{reason}` (", self.text, f"the refusal reason `{reason}` is not explained")

    def test_every_reason_a_render_gives_is_explained(self):
        found = reasons()
        self.assertIn(jsrender.TIME_LIMIT, found)
        self.assertIn("the browser failed (", found)
        for reason in found:
            self.assertIn(f'"{reason}', self.flat, f"the render's reason {reason!r} is not in the docs")

    def test_the_browser_s_own_sandbox_and_egress_are_stated(self):
        source = read(JSRENDER)
        self.assertIn("chromium_sandbox=True", source)
        self.assertIn("`chromium_sandbox=True`", self.text)
        self.assertIn("`jsrender.BROWSER_ARGS`", self.text)
        self.assertIn("service_workers=\"block\"", source)
        self.assertIn("service workers blocked", self.flat)
        self.assertIn("`localmodel.public_url`", self.text)

    def test_where_rendering_runs_today_is_said(self):
        self.assertNotIn("playwright", read(os.path.join(ROOT, ".github", "workflows", "schedule.yml")).lower())
        self.assertIn("does not run shell/ensure-media.sh or install Playwright today", self.flat)
        self.assertIn('"no browser is installed here"', self.flat)

    def test_security_points_at_it(self):
        self.assertIn("**A rendered page runs a stranger's script.**", read(SECURITY))


class Renders(unittest.TestCase):
    def test_every_link_and_anchor_resolves(self):
        for path, heading in ((SCHEDULES, "When a page is rendered"), (SECURITY, "What does not hold")):
            text = section(read(path), heading)
            links = re.findall(r"\]\(([^)\s]+)\)", text)
            self.assertTrue(links, f"{path}: no links in '{heading}'")
            for link in links:
                if link.startswith(("http://", "https://")):
                    continue
                target_path, _, frag = link.partition("#")
                target = os.path.normpath(os.path.join(os.path.dirname(path), target_path)) if target_path else path
                self.assertTrue(os.path.isfile(target), f"{link}: no such file")
                if frag:
                    headings = re.findall(r"^#+ (.+)$", read(target), re.M)
                    self.assertIn(frag, [anchor(h) for h in headings], f"{link}: no such heading")

    def test_the_tables_are_whole(self):
        text = section(read(SCHEDULES), "When a page is rendered")
        for table in re.findall(r"(?:^\|.*\|\n)+", text, re.M):
            lines = table.splitlines()
            self.assertGreaterEqual(len(lines), 3)
            self.assertTrue(re.fullmatch(r"\|(?:-+\|)+", lines[1]), f"no separator row under {lines[0]!r}")
            widths = {line.count("|") for line in lines}
            self.assertEqual(len(widths), 1, f"rows of different widths in the table under {lines[0]!r}")


if __name__ == "__main__":
    unittest.main()
