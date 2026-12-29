"""control#4404: docs/ledger-readers.md lists every reader of
last month's agent-state logs with its file and line. The page is a report
taken at one commit, which it names ("Line numbers are as of `<sha>`"), and
this holds it to that commit's code: each line reference it gives
(`path:line` or a short `:line`) carries a code token found on the line it
points at, each row of its per-file tables points at a ledger read, and every
ledger read in that commit's scripts/ has a row.

It reads that commit's files (`git show`), not the working tree: a report of
line numbers held to the working tree would fail every later change that moves
a line in one of some forty scripts (the first version of this test did, and
went red as soon as main moved). Where the named commit is not in the
checkout's history, the checks that read it are skipped and say why; the
page's own form is checked in every checkout. No network, no stand-ins."""

import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOC = os.path.join(ROOT, "docs", "ledger-readers.md")

# The commit the page's line numbers are taken at.
SNAPSHOT = re.compile(r"Line numbers are as of `([0-9a-f]{40})`")
# A line reference in the page: `scripts/x.py:N` or `:N`, and the code token after it if any.
REFERENCE = re.compile(r"`(scripts/[\w/]+\.py)?:(\d+)`(?:\s+`([^`]+)`)?")
# The shared readers a caller reads a monthly ledger (or one of its comments) through.
CALL = re.compile(r"runtime\.ledger_comments\(|ledgerread\.(comments|matching|stored|one_comment)\(|reader\.comments(_since)?\(|self\.ledger\(|(?<![\w.])lines_with\(")
# The shared path itself (and its internal calls), listed in its own table, not as a reader.
SHARED = {"scripts/agentlib/runtime.py", "scripts/agentlib/ledgerread.py"}
# Wrappers that call through to the shared path: their own lines are the path, not readers.
WRAPPERS = (("scripts/session_tick.py", "def comments("), ("scripts/session_tick.py", "def comments_since("),
            ("scripts/review.py", "def lines_with("))


def git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, check=False)


def doc():
    with open(DOC, encoding="utf-8") as handle:
        return handle.read()


def snapshot(text):
    found = SNAPSHOT.search(text)
    return found.group(1) if found else None


class Source:
    """The files of scripts/ at one commit."""

    def __init__(self, sha):
        self.sha, self.cache = sha, {}
        # When scripts/ is as it was there, its files are read from the checkout: the same text, without a `git show` each.
        self.same = git("diff", "--quiet", sha, "--", "scripts").returncode == 0

    def lines(self, path):
        if path not in self.cache and self.same:
            with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
                self.cache[path] = handle.read().split("\n")
        if path not in self.cache:
            shown = git("show", f"{self.sha}:{path}")
            if shown.returncode:
                raise FileNotFoundError(f"{path} at {self.sha}: {shown.stderr.strip()}")
            self.cache[path] = shown.stdout.split("\n")
        return self.cache[path]

    def scripts(self):
        listed = git("ls-tree", "-r", "--name-only", self.sha, "--", "scripts")
        return [p for p in listed.stdout.split("\n") if p.endswith(".py")]


def table_rows(text):
    """(path, line) of each row in the per-file tables (`### `path``, then `| N |` rows)."""
    out, current = [], None
    for line in text.split("\n"):
        heading = re.match(r"### `(scripts/[^`]+)`\s*$", line)
        if heading:
            current = heading.group(1)
            continue
        if line.startswith("## "):
            current = None
        row = re.match(r"\| (\d+) \|", line)
        if current and row:
            out.append((current, int(row.group(1))))
    return out


def body_range(src, opener):
    """The lines (1-based, inclusive) of the def that starts with `opener`, to its next def at the same indent."""
    start = next(i for i, line in enumerate(src) if line.strip().startswith(opener))
    indent = len(src[start]) - len(src[start].lstrip())
    end = len(src)
    for j in range(start + 1, len(src)):
        stripped = src[j].lstrip()
        if stripped.startswith("def ") and len(src[j]) - len(stripped) <= indent:
            end = j
            break
    return start + 1, end


def ledger_reads(source):
    """Every line in scripts/ where a caller reads a monthly ledger."""
    found = set()
    for path in source.scripts():
        if path in SHARED:
            continue
        for number, line in enumerate(source.lines(path), 1):
            stripped = line.strip()
            if stripped.startswith(("def ", "#")) or not CALL.search(line):
                continue
            if path == "scripts/act.py" and "self.ledger(" in line:
                continue        # act's `ledger` writes a line; it reads nothing
            found.add((path, number))
    for path, opener in WRAPPERS:
        start, end = body_range(source.lines(path), opener)
        found -= {(path, n) for n in range(start, end + 1)}
    # The planner reads its ledgers through its own `comments` and `github_comments` in `load_ledgers`.
    src = source.lines("scripts/agentlib/planner.py")
    start, end = body_range(src, "def load_ledgers(")
    for number in range(start, end + 1):
        line = src[number - 1]
        if not line.strip().startswith("def ") and re.search(r"(?<![\w.])(github_)?comments\(", line):
            found.add(("scripts/agentlib/planner.py", number))
    return found


def wrong_references(text, source):
    """The page's line references whose token is not on the line they name, and how many were checked."""
    wrong, checked, section = [], 0, None
    for number_in_doc, line_of_doc in enumerate(text.split("\n"), 1):
        heading = re.match(r"### `(scripts/[^`]+)`\s*$", line_of_doc)
        if heading or line_of_doc.startswith("## "):
            section = heading.group(1) if heading else None
            continue
        path = section
        for match in REFERENCE.finditer(line_of_doc):
            path = match.group(1) or path
            if path is None:
                wrong.append(f"page line {number_in_doc}: `:{match.group(2)}` has no file before it")
                continue
            line, token = int(match.group(2)), match.group(3)
            if token is None:
                wrong.append(f"{path}:{line} names nothing")
                continue
            src = source.lines(path)
            code = src[line - 1] if 0 < line <= len(src) else ""
            method = f"def {token.rsplit('.', 1)[-1]}("
            if token not in code and not ("." in token and code.strip().startswith(method)):
                wrong.append(f"{path}:{line} {token}")
            checked += 1
    return wrong, checked


class LedgerReadersDoc(unittest.TestCase):
    """The page's form: in every checkout."""

    def test_the_page_names_the_commit_its_lines_are_from(self):
        self.assertIsNotNone(snapshot(doc()))

    def test_no_row_says_a_reader_filters_by_state(self):
        rows = [line for line in doc().split("\n") if re.match(r"\| \d+ \|", line)]
        self.assertTrue(rows)
        self.assertEqual([r for r in rows if not r.rstrip().endswith("| None |")], [])


class LedgerReadersAtTheirCommit(unittest.TestCase):
    """The page against the code of the commit it names."""

    @classmethod
    def setUpClass(cls):
        sha = snapshot(doc())
        if sha is None or git("cat-file", "-e", f"{sha}^{{commit}}").returncode:
            raise unittest.SkipTest(f"the commit the page's lines are from ({sha}) is not in this checkout's history")
        cls.source = Source(sha)

    def test_each_named_reference_names_its_line(self):
        wrong, checked = wrong_references(doc(), self.source)
        self.assertEqual(wrong, [])
        self.assertGreater(checked, 40)

    def test_a_reference_to_the_wrong_line_is_refused(self):
        # The same check, on a page whose one reference points a line off.
        wrong, checked = wrong_references("`scripts/agentlib/runtime.py:1` `state_issues`", self.source)
        self.assertEqual((wrong, checked), (["scripts/agentlib/runtime.py:1 state_issues"], 1))

    def test_dotted_short_and_unnamed_references_are_each_checked(self):
        # A page line in the report's own forms: a dotted method name (`Reader.comments`, matched by its `def`), short
        # `:N` references that take the file before them, one of them a line off, and one that names nothing. Each is
        # checked against the named commit's session_tick.py, where :264 is `def comments(` and :331 `def comments_since(`.
        page = ("| `scripts/session_tick.py:264` `Reader.comments`, `:331` `comments_since`, "
                "`:332` `comments_since` (list at `:344`) | x | None |")
        wrong, checked = wrong_references(page, self.source)
        self.assertEqual(wrong, ["scripts/session_tick.py:332 comments_since", "scripts/session_tick.py:344 names nothing"])
        self.assertEqual(checked, 3)

    def test_a_short_reference_takes_its_file_from_the_heading(self):
        text = "### `scripts/session_tick.py`\n\nAt `:331` `comments_since`, and `:264` `comments_since`."
        self.assertEqual(wrong_references(text, self.source), (["scripts/session_tick.py:264 comments_since"], 2))

    def test_each_row_points_at_a_ledger_read(self):
        rows = table_rows(doc())
        self.assertTrue(rows)
        self.assertEqual(sorted(set(rows) - ledger_reads(self.source)), [])

    def test_every_ledger_read_has_a_row(self):
        self.assertEqual(sorted(ledger_reads(self.source) - set(table_rows(doc()))), [])


if __name__ == "__main__":
    unittest.main()
