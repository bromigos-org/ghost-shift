"""What an agent may change only when the task says so, and how file names
an agent chose are shown.

Read-only by default, in every repository:

  * existing test files (editing or deleting one; new test files are free);
  * test-runner configuration and snapshots, new or changed;
  * the `test` scripts of a package.json;
  * the files that steer coding agents and their tools.

The only way to open one of them is a line of exactly this form, written by
a person in `allowed_actors` (in an issue they opened, or in a comment they
made before the run was triggered; agentlib/task.py decides whose lines
count):

    agent-may-edit: <repository-relative path or glob>

One per line, as a paragraph of its own or inside a code fence. Nothing else
in the wording of a task opens anything: not "fix the tests", not the
mention of a file name. A line a reader of the rendered text would not see
as plain text does not count.

One narrow exception: when the ticket's own "Done when", in a
body whose lines count, names a behaviour change (`behaviour_change`), the
run may EDIT existing test files by their name (`behaviour_opens`): never
delete one, never test configuration, a snapshot, a build file's test parts
or a file that steers agents. Those edits are judged apart by a reviewer of
another model family than the writer (agentlib/testreview.py), whose
refusal holds the change. With business.yml `existing_tests: judged`, any
"Done when" in such a body counts (`done_when`), whatever its words.
"""

from __future__ import annotations

import json
import re

from . import controlpaths, globs, sanitizer

__all__ = ["opt_ins", "fenced", "DRAWN", "opted_in", "opens", "kind", "is_test_path", "is_test_config", "test_scripts", "content_checked", "test_parts", "assertion_lines",
           "swallowed_error_lines", "SWALLOWED_ERRORS_FACT",
           "bad_path", "show_path", "OPT_IN", "behaviour_change", "done_when", "behaviour_opens", "MAX_DONE_WHEN_CHARS"]

OPT_IN = "agent-may-edit:"
_OPT_IN = re.compile(r"^ {0,3}agent-may-edit:[ \t]*`?([^`\n]*?)`?[ \t]*$")
_OPT_IN_IN_FENCE = re.compile(r"^[ \t]*agent-may-edit:[ \t]*`?([^`\n]*?)`?[ \t]*$")
_HTML = re.compile(r"<[A-Za-z/!?]")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")

_TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|specs?|testdata)/|(^|/)test_[^/]+$|[._-](test|spec)s?\.[A-Za-z0-9]+$", re.I
)
_TEST_CLASS = re.compile(r"[a-z0-9]Tests?\.(java|kt|cs|swift|scala|groovy)$")
# Test-runner configuration and harness files, by file name, and snapshots.
_TEST_CONFIG_NAMES = ("conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "jest.config.*", "vitest.config.*", ".mocharc*", "karma.conf.*", "playwright.config.*", "*.snap")
_TEST_SCRIPT = re.compile(r"^(?:pre|post)?test(?::.*)?$")

_PLAIN = re.compile(r"^[A-Za-z0-9._\-/+@ ]+$")
MAX_PATH_BYTES = 255


# Fenced blocks GitHub draws (a diagram, a map, a 3D model, a formula)
# instead of showing their text.
DRAWN = ("mermaid", "geojson", "topojson", "stl", "math")


def fenced(text: str) -> list[tuple[str, str]]:
    """Every line of a markdown text with what it is: `text` (outside any
    fenced block), `fence` (a line that opens or closes one), `code` (inside
    a block that is shown as text) or `drawn` (inside one GitHub renders as
    a picture: its text is not what a reader sees).

    Fences as CommonMark has them, for blocks at the top level: an opening
    line is at most three spaces, then three or more backticks or tildes,
    then an info string; the info string of a backtick fence cannot contain
    a backtick (so "``` a`b" is ordinary text, not a fence). It closes with
    the same character, at least as many of them, and nothing else on the
    line; an unclosed block runs to the end."""
    out: list[tuple[str, str]] = []
    fence = None  # (the fence character, how many, drawn?) while inside a block
    for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        mark = _FENCE.match(line)
        if fence:
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= fence[1] and line.strip() == mark.group(1):
                fence = None
                out.append(("fence", line))
            else:
                out.append(("drawn" if fence[2] else "code", line))
            continue
        info = line[mark.end():] if mark else ""
        if mark and not (mark.group(1)[0] == "`" and "`" in info):
            word = info.strip().split()[0].lower() if info.strip() else ""
            fence = (mark.group(1)[0], len(mark.group(1)), word.strip("{}.") in DRAWN)
            out.append(("fence", line))
        else:
            out.append(("text", line))
    return out


def opt_ins(text: str) -> list[str]:
    """The globs a text opens with `agent-may-edit:` lines, counting only
    lines a person reading the rendered text sees as plain text.

    This is deliberately narrow rather than clever. A line counts when it is
    a paragraph of its own (a blank line, or another such line, before it;
    at most three spaces in front), or a line of a fenced code block that is
    shown as text (`fenced`; not a mermaid, geojson, topojson, stl or math
    block, which GitHub draws). From
    the first HTML tag or comment on, nothing counts: so nothing inside a
    collapsed `<details>`, an HTML attribute or a comment can. A line that
    continues other text does not count: so nothing inside an image's alt
    text, a link's title, a link reference definition or a footnote can.
    A glob must name something (`globs.concrete`): `**` opens nothing.

    Who wrote the text is the caller's question (agentlib/task.py)."""
    found: list[str] = []
    clean = True  # is the next line the start of a paragraph of its own?
    for kind, line in fenced(text):
        if kind == "fence":
            clean = True
        elif kind == "code":
            match = _OPT_IN_IN_FENCE.match(line)
            if match:
                found.append(match.group(1).strip())
        elif kind == "drawn":
            pass  # drawn as a picture, not shown as text
        elif _HTML.search(line):
            break
        elif not line.strip():
            clean = True
        else:
            match = _OPT_IN.match(line)
            if match and clean:
                found.append(match.group(1).strip())
                continue  # the next line may be another one
            clean = False
    return [glob for glob in found if globs.concrete(glob)]


# A repository path written out in prose or in code: plain characters only,
# ending in a file extension, not glued to a longer word, a URL or a path.
_NAMED_PATH = re.compile(r"(?<![A-Za-z0-9._\-/+@:])((?:\./)?[A-Za-z0-9_][A-Za-z0-9._\-/+@]*\.[A-Za-z0-9]+)(?![A-Za-z0-9_\-/+@])")
MAX_NAMED_TESTS = 20
_REFERENCE_LINE = re.compile(r"^ {0,3}\[[^\]\n]{1,300}\]:")
_IMAGE_ALT = re.compile(r"!\[[^\]\n]*\]")
_LINK_TARGET = re.compile(r"\]\([^)\n]*\)")


def named_tests(text: str) -> list[str]:
    """The existing test files a text names by their exact path
    (`test/marketing-comment-dm-db.test.ts`, `tests/test_parser.py`), where
    a person reading the rendered text sees them: the same places
    `opt_ins` reads (plain text and fenced code shown as text, nothing from
    the first HTML tag or comment on, nothing in a drawn block), but
    anywhere in a line, since a path in a sentence is read like any other
    word.

    Exact paths only: no glob, nothing that is part of a URL (`://x/...`),
    no `..`, at most MAX_NAMED_TESTS. A path counts only if it is a test file
    by its name (`kind` "tests"), never test configuration or a file that
    steers agents: those still need an `agent-may-edit:` line.

    Who wrote the text is the caller's question (agentlib/task.py): a
    ticket's own text by a trusted author names the test file it asks the
    agent to extend, and naming it is as clear as the line would be."""
    found: list[str] = []
    for kind_, line in fenced(text):
        if kind_ in ("fence", "drawn"):
            continue
        if kind_ == "text":
            if _HTML.search(line):
                break
            if _REFERENCE_LINE.match(line):
                continue  # a link reference definition or a footnote
            # What a reader does not see as text: an image's alt text, a
            # link's target and title.
            line = _LINK_TARGET.sub("] ", _IMAGE_ALT.sub(" ", line))
        for match in _NAMED_PATH.finditer(line):
            path = match.group(1)
            path = path[2:] if path.startswith("./") else path
            if globs.concrete(path) and not bad_path(path) and kind(path, "M") == "tests" and path not in found:
                found.append(path)
    return found[:MAX_NAMED_TESTS]


MAX_DONE_WHEN_CHARS = 600
_DONE_WHEN = re.compile(r"\bdone when\b[*_ \t]*:?[*_ \t]*", re.I)
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
# Words that say the software will do something other than it does now. A
# "Done when" that holds none of them names no behaviour change, and the
# existing tests stay read-only (fail closed).
_BEHAVIOUR = re.compile(
    r"\b(?:renam(?:e|es|ed|ing)|replac(?:e|es|ed|ing)|no longer|instead of|becomes?"
    r"|now (?:says|reads|prints|shows|returns|logs|writes|answers|reports|counts|gives|sends|lists|uses|names|is|are|has|have)"
    r"|chang(?:e|es|ed|ing) (?:from|to)"
    r"|from\s+[`\"'“][^`\"'”\n]{1,120}[`\"'”]\s+to)\b", re.I)


def _done_when_passages(text: str) -> list[str]:
    """Each "Done when" of a text, from those words to the end of their
    paragraph (or, after a bare "Done when:", the paragraph or list that
    follows), at most MAX_DONE_WHEN_CHARS each. Read where `opt_ins` and
    `named_tests` read: visible text only, nothing from the first HTML tag
    or comment on, nothing in a link reference definition, an image's alt
    text or a link's target or title. Fenced code is skipped (a check
    command, not words)."""
    passages: list[str] = []
    current: list[str] | None = None

    def close() -> None:
        nonlocal current
        if current is not None:
            words = " ".join(" ".join(current).split())
            if words:
                passages.append(words[:MAX_DONE_WHEN_CHARS])
        current = None

    for kind_, line in fenced(text):
        if kind_ != "text":
            continue
        if _HTML.search(line):
            break
        if _REFERENCE_LINE.match(line):
            continue
        line = _LINK_TARGET.sub("] ", _IMAGE_ALT.sub(" ", line))
        found = _DONE_WHEN.search(line)
        if found:
            close()
            current = [line[found.end():]]
            continue
        if current is None:
            continue
        if _HEADING.match(line):
            close()
        elif not line.strip():
            if any(part.strip() for part in current):
                close()
        else:
            current.append(line)
    close()
    return passages


def behaviour_change(text: str) -> str:
    """The ticket's "Done when" when it names a behaviour change (a log line
    renamed, a message that now says something else, a value that changes
    from one thing to another), or ''. Only the words of a "Done when" count,
    never the rest of the ticket; who wrote the text is the caller's question
    (agentlib/task.py, as for `agent-may-edit:` lines)."""
    for passage in _done_when_passages(text):
        if names_change(passage):
            return passage
    return ""


def names_change(passage: str) -> bool:
    """Do these words of a "Done when" name a behaviour change?"""
    return bool(_BEHAVIOUR.search(passage))


def done_when(text: str) -> str:
    """The ticket's first "Done when", whatever its words, or '' when it has
    none. What opens the existing tests with business.yml `existing_tests:
    judged`: `behaviour_change` knows a change of behaviour by a list of
    words, and a ticket that says the same in others was stopped at the test
    it had to change (20 times from 8 to 22 December 2026). The test reviewer
    judges those edits as it judges the others, against this text; a ticket
    without one gives it nothing to judge by, so its tests stay read-only."""
    return next(iter(_done_when_passages(text)), "")


def behaviour_opens(path: str, status: str = "M") -> bool:
    """May a run whose ticket names a behaviour change (`behaviour_change`,
    or `done_when`) edit this file? Only an existing test file by its name (`kind`
    "tests"), only edited (status M: never deleted, never replaced by an
    added file), and never one whose content decides how tests run (a
    package.json, pyproject.toml, Makefile and the like under a test
    folder). Test configuration, snapshots and files that steer agents are
    other kinds and stay closed. The control repository's closed and gated
    lists are checked before this (scripts/work.py `check_bundle`)."""
    return status == "M" and kind(path, status) == "tests" and not content_checked(path)


def opted_in(allowed: list[str], path: str) -> bool:
    return any(globs.match(glob, path) for glob in allowed)


def opens(allowed, path: str, control: bool) -> bool:
    """`opted_in`, and in the control repository (`control`) a closed file
    only by its own exact name: a line such as `scripts/**`, written while no
    line opened a closed file, opens none now, and a workflow's folder is
    never open (controlpaths.shut)."""
    if control and controlpaths.control_closed(path):
        return not controlpaths.shut(path) and path in tuple(allowed or ())
    return opted_in(allowed, path)


def is_test_path(path: str) -> bool:
    return bool(_TEST_PATH.search(path) or _TEST_CLASS.search(path))


def is_test_config(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if "__snapshots__" in path.split("/")[:-1]:
        return True
    return any(globs.match(pattern, name, ignore_case=True) for pattern in _TEST_CONFIG_NAMES)


def test_scripts(package_json: str) -> dict | None:
    """The scripts of a package.json that run tests ({name: command}), or
    None if the file cannot be read as one."""
    try:
        data = json.loads(package_json)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    scripts = data.get("scripts", {})
    if not isinstance(scripts, dict):
        return None
    return {name: command for name, command in scripts.items() if isinstance(name, str) and _TEST_SCRIPT.match(name)}


# Files that hold test configuration next to other things. For these the
# test-relevant parts of the old and the new content are compared, so an
# ordinary change to the file stays an ordinary change.
_TOML_TABLES = {
    "pyproject.toml": ("tool.pytest", "tool.coverage", "tool.tox"),
    "cargo.toml": ("profile.test", "test"),
}
_MAKE_NAMES = ("makefile", "gnumakefile", "justfile", ".justfile", "taskfile")
_TARGETS = ("test", "check", "lint", "ci")
_TARGET_LINE = re.compile(r"^([ \t]*)@?([A-Za-z0-9_.\-/]+)([^:#\n]*):(?!=)")
_TOML_HEADER = re.compile(r"^\s*\[\[?\s*([^\[\]]+?)\s*\]\]?\s*(?:#.*)?$")


def _base(path: str) -> str:
    return path.rsplit("/", 1)[-1].lower()


def content_checked(path: str) -> bool:
    """Is this a file whose test-relevant parts are compared (`test_parts`)?"""
    name = _base(path)
    return name == "package.json" or name in _TOML_TABLES or name in _MAKE_NAMES or (name.startswith("taskfile.") and name.endswith((".yml", ".yaml")))


def _toml_tables(text: str, wanted: tuple) -> dict | None:
    """The tables named in `wanted` (and everything under them)."""
    def under(name: str) -> bool:
        return any(name == prefix or name.startswith(prefix + ".") for prefix in wanted)

    try:
        import tomllib
    except ImportError:  # Python 3.10: by table headers, line by line
        found: dict = {}
        table = ""
        for line in text.splitlines():
            header = _TOML_HEADER.match(line)
            if header:
                table = re.sub(r"[\s\"']", "", header.group(1))
                continue
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            key = re.sub(r"[\s\"']", "", stripped.split("=", 1)[0])
            if under(table) or under(f"{table}.{key}" if table else key):
                found.setdefault(table, []).append(stripped)
        return found
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError):
        return None
    found = {}
    for prefix in wanted:
        node = data
        for part in prefix.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if node is not None:
            found[prefix] = node
    return found


def _targets(text: str) -> dict:
    """The rules of a Makefile, justfile or Taskfile named test, check, lint
    or ci: {name: [the rule line and its body]}."""
    lines = text.replace("\r\n", "\n").split("\n")
    found: dict = {}
    index = 0
    while index < len(lines):
        match = _TARGET_LINE.match(lines[index])
        # The first name, and (a Makefile rule may have several) any after it.
        names = [name for name in ([match.group(2)] + match.group(3).split() if match else []) if name in _TARGETS]
        if not names:
            index += 1
            continue
        indent = len(match.group(1).expandtabs(8))
        body = [lines[index].strip()]
        index += 1
        while index < len(lines) and (not lines[index].strip() or len(lines[index].expandtabs(8)) - len(lines[index].expandtabs(8).lstrip()) > indent):
            if lines[index].strip():
                body.append(lines[index].strip())
            index += 1
        for name in names:
            found.setdefault(name, []).append(body)
    return found


def test_parts(path: str, text: str):
    """The parts of a `content_checked` file that decide how tests run, in a
    form that can be compared between two versions; None if the file cannot
    be read as what its name says (which then counts as a change)."""
    name = _base(path)
    if name == "package.json":
        return test_scripts(text)
    if name in _TOML_TABLES:
        return _toml_tables(text, _TOML_TABLES[name])
    return _targets(text)


_ASSERTION = re.compile(r"\bassert|\bexpect\(|#\[test\]|@Test\b|\bit\(|\bdescribe\(")


def assertion_lines(diff: str) -> int:
    """How many removed or changed lines of a diff look like assertions or
    test declarations. Tests written inside source files cannot be protected
    by path; this number tells a reviewer to look."""
    return sum(1 for line in (diff or "").split("\n") if line.startswith("-") and not line.startswith("---") and _ASSERTION.search(line))


# Error-swallowing constructs on an ADDED line (control#1126, GS-369):
# an error that is caught and dropped, a command whose failure is ignored, a
# step that may fail without failing its job. Agent-written code carries more
# of them (GitClear 2026: error-masking constructs up 47%), and a reviewer
# misses them in a long diff. One line each, so the count is a pointer, never
# a verdict: some are right (a cleanup that may find nothing to clean).
_SWALLOW_ONE_LINE = re.compile(
    r"\bexcept\b[^:\n]*:\s*(?:pass|\.\.\.)\s*(?:#.*)?$"                          # Python: except ...: pass
    r"|\bsuppress\(\s*(?:Base)?Exception\s*\)"                                     # contextlib.suppress(Exception)
    r"|\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}"                                          # JS/TS/Java/C#/C++: catch (e) {}
    r"|\.catch\(\s*(?:\(\s*\w*\s*\)|\w+)\s*=>\s*(?:\{\s*\}|null|undefined|void 0)\s*\)"  # .catch(() => {}) / null
    r"|\|\|\s*(?:true|:)\s*(?:[;)#]|$)"                                                 # shell: cmd || true, cmd || :
    r"|\bcontinue-on-error:\s*true\b"                                                  # a CI step that may fail unseen
    r"|^\s*_\s*=\s*err\s*$"                                                           # Go: _ = err
    r"|^\s*(?:on\s+error\s+resume\s+next)\b",                                         # VB/VBA
    re.IGNORECASE,
)
# A handler that opens on one line and does nothing on the next: Python's
# `except ...:` then `pass` or `...`, a brace language's `catch (...) {` then `}`.
_SWALLOW_OPEN = re.compile(r"^\s*(?:except\b[^:\n]*:|\}?\s*catch\s*(?:\([^)]*\))?\s*\{)\s*(?:#.*|//.*)?$")
_SWALLOW_BODY = re.compile(r"^\s*(?:pass|\.\.\.|\})\s*(?:#.*|//.*)?$")

SWALLOWED_ERRORS_FACT = (
    "{n} added line(s) look like they swallow an error (an except or catch that does nothing, `|| true`, `.catch(() => {{}})`, "
    "`contextlib.suppress(Exception)`, `continue-on-error: true`, `_ = err`). Find each in the diff (lines starting with `+`): "
    "it must keep the failure visible (handle, log, count or re-raise it) or the issue must ask for it; see the check on swallowed errors."
)


def swallowed_error_lines(diff: str) -> int:
    """How many ADDED lines of a diff look like they swallow an error:
    `_SWALLOW_ONE_LINE` on one line, or a handler opened on one added line
    whose next added line is an empty body. Removed and context lines are
    never counted: the change did not write them."""
    lines = (diff or "").split("\n")
    count = 0
    for index, line in enumerate(lines):
        if not line.startswith("+") or line.startswith("+++"):
            continue
        code = line[1:]
        if _SWALLOW_ONE_LINE.search(code):
            count += 1
        elif _SWALLOW_OPEN.match(code) and index + 1 < len(lines):
            following = lines[index + 1]
            if following.startswith("+") and not following.startswith("+++") and _SWALLOW_BODY.match(following[1:]):
                count += 1
    return count


def kind(path: str, status: str) -> str:
    """Which protected set a changed path falls in ('' for none), from its
    name and whether it was added (A), modified (M) or deleted (D). The
    package.json rule needs the file's content and is the caller's."""
    if sanitizer.steering_path(path):
        return "steering"
    if is_test_config(path):
        return "test_config"
    if status != "A" and is_test_path(path):
        return "tests"
    return ""


def bad_path(path: str) -> str:
    """Why a file name is refused outright, or ''."""
    if len(path.encode("utf-8", "replace")) > MAX_PATH_BYTES:
        return f"a file name is longer than {MAX_PATH_BYTES} bytes"
    if "`" in path:
        return "a file name contains a backtick"
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in path):
        return "a file name contains a control character or a line break"
    return ""


def show_path(path: str) -> str:
    """A file name as text for a prompt, a comment or a log. Plain names
    (letters, digits, `._-/+@` and spaces, also non-ASCII letters and digits)
    are shown as they are; anything else is shown escaped, in quotes, so a
    name cannot pass for a sentence or carry anything invisible."""
    if _PLAIN.fullmatch(path) or (path and all(_PLAIN.fullmatch(c) or (ord(c) > 127 and c.isalnum()) for c in path)):
        return path
    shown = "".join(c if _PLAIN.fullmatch(c) or (ord(c) > 127 and c.isalnum()) else f"\\u{{{ord(c):04X}}}" for c in path[:300])
    return f'(escaped) "{shown}"'
