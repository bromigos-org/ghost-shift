"""The author's receipt held to its own session
(docs/how-it-works.md, "New work").

A writer's receipt says what it did: "the tests pass", "it builds", "lint is
clean", "checked in the browser". Each such claim is matched here against
what the run's session shows: was there a run of that check, did its last
run pass, and was code edited after it.

The agent job builds the record as the run goes (`Record`, fed the live
transcript's lines, agentlib/transcript.py `Lines`, for every harness): one
letter per check run, upper case when it passed and lower case when it
failed or did not finish, and `e` for an edit to a file in the checkout. No
command, path or output is kept: nothing of the session leaves the job but
those letters, which go in the run's report (`result.json`). The verify job
reads them back strictly (`checked`) and judges the receipt's claims
(`judge`):

- `supported`: the check ran, its last run passed, and no file in the
  checkout was edited after it;
- `stale`: its last run passed, but a file was edited after it;
- `missing`: the session has no run of that check;
- `false`: its last run failed (or did not finish).

The unsupported ones go to the gate reviewer as facts, each with the
receipt's line (as the author's text, in a data block of its own). A false
claim counts against the attempt: the receipt's Verification says so, and
the gate's approval does not stand while it does (scripts/work.py `gate`).

`claims_of` can also read the pull request text (pr-body.md, its `body`).
The verify job passes it only the receipt today: whether the pull request
text's claims hold the gate's approval too is a separate decision
(control#6059's review), so a `body` here only parses. Its sections that say what was not run
(a heading with "not verified", "unverified", "could not", "not run", "left
to CI" ...), quoted lines and fenced blocks claim nothing. Each claim says
where it was found (`where`: "receipt" or "pull request"), so the finding
names the text to correct.

What it does not see: a file changed by a shell command (`sed -i`, a
redirect), and a check run under a name none of the patterns know. So a
claim is only ever called false on a run the session shows failing.
Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["KINDS", "WHERE", "Record", "Tee", "checked", "claims_of", "body_sentences", "judge", "fact", "reason", "MAX_EVENTS"]

MAX_EVENTS = 4000          # letters kept, the newest
MAX_CLAIMS = 8
MAX_LINE = 200

# kind: (its letter, the words the system uses for it).
KINDS = {
    "test": ("t", "the tests"),
    "build": ("b", "the build"),
    "lint": ("l", "the linters or type checks"),
    "browser": ("w", "a check in a browser"),
}
_EDIT = "e"
_EVENTS = re.compile(r"^[TtBbLlWwe]{0,%d}$" % MAX_EVENTS)

# What a shell command runs, by kind. One command may run several.
_COMMANDS = {
    "test": re.compile(
        r"\b(pytest|py\.test|unittest|nose2|tox|nox|jest|vitest|mocha|karma|rspec|phpunit|ctest)\b"
        r"|\b(cargo|go|deno|bun|dotnet|mix|swift|zig|flutter|dart) test\b"
        r"|\b(npm|pnpm|yarn)( run)? test\b|\bplaywright test\b|\bcypress run\b"
        r"|\bmake (test|check)\b|\bgradlew? (test|check)\b|\bmvnw? (test|verify)\b"),
    "build": re.compile(
        r"\b(cargo|go|dotnet|swift|zig|deno|docker|podman) build\b|\b(npm|pnpm|yarn|bun)( run)? build\b"
        r"|\b(vite|next|astro|nuxt) build\b|\bwebpack\b|\bcmake --build\b|\bninja\b"
        r"|\bmvnw? (package|compile|install)\b|\bgradlew? (build|assemble)\b|\bpython3? -m (build|compileall|py_compile)\b"
        r"|\btsc\b(?!.*--noemit)|\bmake\b(?!\s+(test|check|lint))"),
    "lint": re.compile(
        r"\b(eslint|ruff|flake8|pylint|mypy|pyright|stylelint|clippy|golangci-lint|shellcheck|rubocop|biome|hadolint|actionlint)\b"
        r"|\bblack --check\b|\bprettier (--check|-c)\b|\btsc\b.*--noemit|\bgo vet\b"
        r"|\b(npm|pnpm|yarn|bun)( run)? (lint|typecheck|type-check)\b|\bmake lint\b"),
    "browser": re.compile(r"\bplaywright (screenshot|open|codegen)\b|\bpuppeteer\b|\b(chromium|chrome|google-chrome)\b.*--(headless|screenshot)|\bmedia render\b"),
}
# A tool (not the shell) that drives a browser: an MCP server's, by its name.
_BROWSER_TOOL = re.compile(r"playwright|puppeteer|chrome|browser", re.I)
_FAILED_OUTPUT = re.compile(r"\A\s*Exit code [1-9][0-9]*\b|\bExit code [1-9][0-9]*\s*\Z")

# What a receipt claims, by kind: in one sentence, without a negation.
_CLAIMS = {
    "test": re.compile(
        r"\b(tests?|test suite|specs?|suite)\b.{0,40}\b(pass(es|ed|ing)?|green|succeed(s|ed)?)\b"
        r"|\bpass(es|ed|ing)?\b.{0,20}\b(tests?|test suite|specs?)\b|\b[1-9][0-9]* (tests? )?passed\b|\b0 fail(ed|ures?)\b", re.I),
    "build": re.compile(
        r"\b(build|builds|built|compiles?|compiled|compilation)\b.{0,30}\b(pass(es|ed)?|succeed(s|ed)?|success(fully)?|clean(ly)?|green|fine|without (errors|warnings))\b", re.I),
    "lint": re.compile(
        r"\b(lint(s|ed|ing|er|ers)?|eslint|ruff|flake8|clippy|mypy|pyright|tsc|type ?checks?|type-check(s|ed|ing)?|typecheck(s|ed|ing)?)\b"
        r".{0,30}\b(pass(es|ed)?|clean|green|no (errors|warnings|issues|findings)|succeed(s|ed)?)\b", re.I),
    "browser": re.compile(
        r"\b(checked|verified|tested|confirmed|looked at|opened|viewed|exercised|clicked through)\b.{0,50}"
        r"\b(in|with|using|through) (the |a )?(browser|chrom(e|ium)|firefox|playwright|puppeteer|devtools)\b", re.I),
}
_NEGATION = re.compile(r"\b(not|never|unable|cannot|could ?n[o']t|did ?n[o']t|was ?n[o']t|have ?n[o']t|has ?n[o']t|skipped|without running|no longer)\b|n't\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
# The receipt's parts that say what was done (never `not_verified`, which says what was not).
CLAIM_PARTS = ("delivered", "why")
# Where a claim was found, in the system's words, and the file the writer corrects.
WHERE = {"receipt": ("the receipt", "receipt.json"), "pull request": ("the pull request text", "pr-body.md")}
# A section of the pull request text that says what was not run or checked.
_NOT_RUN_HEADING = re.compile(r"\b(not verified|unverified|could ?n[o']t|cannot|can't|not run|did ?n[o']t|left to ci|not checked|untested|"
                              r"limitations?|assumptions?|known issues?|follow[- ]?ups?|found,? not fixed|not done)\b", re.I)
_HEADING = re.compile(r"^\s{0,3}(#{1,6}\s+(?P<atx>.*?)\s*#*\s*$|(\*\*|__)(?P<bold>[^*_]+?)(\*\*|__):?\s*$)")
_FENCE = re.compile(r"^\s{0,3}(?P<fence>`{3,}|~{3,})(?P<rest>.*)$")


class Record:
    """The session's checks and edits, as the letters above, from the
    transcript's lines (dicts: `run`, `output`, `edit`, `tool`)."""

    def __init__(self):
        self.events: list[str] = []
        self.pending: dict = {}      # ref -> its index in events, while its output has not come

    def add(self, line) -> None:
        if not isinstance(line, dict):
            return
        kind, ref = line.get("kind"), line.get("ref")
        if kind == "run":
            text = str(line.get("text") or "").lower()
            found = [name for name, pattern in _COMMANDS.items() if pattern.search(text)]
            places = []
            for name in found:
                places.append(len(self.events))
                self.events.append(KINDS[name][0])        # not finished yet: as failed
            if places and ref:
                self.pending[ref] = places
        elif kind == "tool" and _BROWSER_TOOL.search(str(line.get("tool") or "")):
            if ref:
                self.pending[ref] = [len(self.events)]
            self.events.append(KINDS["browser"][0])
        elif kind == "output" and ref in self.pending:
            places = self.pending.pop(ref)
            if not line.get("error") and not _FAILED_OUTPUT.search(str(line.get("text") or "")):
                for place in places:
                    if place < len(self.events):
                        self.events[place] = self.events[place].upper()
        elif kind == "edit":
            path = line.get("path")
            # A file in the checkout (its path relative to it); not the author's own notes, which live outside.
            if isinstance(path, str) and path and not path.startswith(("/", "~")) and (not self.events or self.events[-1] != _EDIT):
                self.events.append(_EDIT)

    def text(self) -> str:
        """The record for the run's report: the newest MAX_EVENTS letters."""
        return "".join(self.events)[-MAX_EVENTS:]


class Tee:
    """Feeds each line to the record, and to the live transcript's sender
    when there is one (agentlib/transcript.py `Sender`)."""

    def __init__(self, record: Record, sender=None, *others):
        self.record, self.sender, self.others = record, sender, others

    def add(self, line) -> None:
        self.record.add(line)
        for other in self.others:
            other.add(line)
        if self.sender is not None:
            self.sender.add(line)


def checked(value) -> str | None:
    """The record from the run's report, read strictly: None when it is not
    one (an older engine, or a report of another shape)."""
    return value if isinstance(value, str) and _EVENTS.fullmatch(value) else None


def body_sentences(body: str | None) -> list[str]:
    """The pull request text's lines that may claim something: none under a
    heading that says what was not run or checked (through its subheadings,
    until the next heading of its level or higher; a bold line counts as
    below every `#` heading), none quoted (`>`) and none in a fenced block
    (which only a fence of its own character, at least as long and with
    nothing after it, closes).
    Any other heading is read like a line ("**All tests pass**" claims;
    "**Tests:**" does not, for no claim pattern matches it)."""
    out, skip_level, fence = [], 0, ""
    for line in (body if isinstance(body, str) else "").splitlines():
        found = _FENCE.match(line)
        if fence:
            if found and found.group("fence")[0] == fence[0] and len(found.group("fence")) >= len(fence) and not found.group("rest").strip():
                fence = ""
            continue
        if found and not (found.group("fence")[0] == "`" and "`" in found.group("rest")):
            fence = found.group("fence")
            continue
        heading = _HEADING.match(line)
        if heading:
            atx = heading.group("atx")
            level = len(line.lstrip().split(None, 1)[0]) if atx is not None else 7
            text = atx if atx is not None else heading.group("bold")
            if skip_level and level > skip_level:
                continue
            skip_level = level if _NOT_RUN_HEADING.search(text or "") else 0
            if not skip_level and text:
                out.append(text)
            continue
        if skip_level or line.lstrip().startswith(">"):
            continue
        out.append(line)
    return out


def _sentences(text: str):
    for sentence in _SENTENCE.split(text):
        sentence = " ".join(sentence.split())
        if sentence and not _NEGATION.search(sentence):
            yield sentence


def claims_of(receipt: dict | None, body: str | None = None) -> list[dict]:
    """The claims in the author's receipt (agentlib/receipt.py `parse_agent`)
    and then in the pull request text (`body`, pr-body.md): [{kind, line,
    where}], one per kind in each text, so a claim said in both is reported
    for both and the writer corrects each; the receipt's first."""
    texts = [("receipt", (receipt or {}).get(part)) for part in CLAIM_PARTS]
    texts.append(("pull request", "\n".join(body_sentences(body))))
    out, seen = [], set()
    for where, text in texts:
        if not isinstance(text, str):
            continue
        for sentence in _sentences(text):
            for kind, pattern in _CLAIMS.items():
                if (where, kind) not in seen and pattern.search(sentence):
                    seen.add((where, kind))
                    out.append({"kind": kind, "line": sentence[:MAX_LINE], "where": where})
    return out[:MAX_CLAIMS]


def judge(claims: list[dict], record: str | None) -> list[dict]:
    """Each claim with its `status` (supported, stale, missing, false);
    [] when there is no record to judge them by."""
    if record is None:
        return []
    out = []
    for claim in claims:
        letter = KINDS[claim["kind"]][0]
        last = max(record.rfind(letter), record.rfind(letter.upper()))
        if last < 0:
            status = "missing"
        elif record[last] == letter:
            status = "false"
        elif _EDIT in record[last + 1:]:
            status = "stale"
        else:
            status = "supported"
        out.append({**claim, "status": status})
    return out


_SAID = {
    "missing": "the writer's session has no run of {what}",
    "stale": "{what} last passed in the writer's session, but files were edited after that run",
    "false": "the last run of {what} in the writer's session failed",
}


def _where(item: dict) -> tuple[str, str]:
    """Where a claim was said: the receipt unless it says otherwise (an older
    engine's claims carry no `where`)."""
    return WHERE.get(item.get("where"), WHERE["receipt"])


def fact(number: int, item: dict) -> str:
    """One unsupported claim, in the system's words, for the gate."""
    what = KINDS[item["kind"]][1]
    said = "the author's receipt" if item.get("where", "receipt") == "receipt" else "the author's pull request text"
    return (f"Claim C{number} in {said} (block CLAIMS IN THE RECEIPT) is about {what}: {_SAID[item['status']].format(what=what)}. "
            + ("This claim is false: it counts against the attempt, and the system will not let an approval stand while it does."
               if item["status"] == "false" else "Treat it as unverified: judge from the diff whether what it says holds."))


def reason(item: dict) -> str:
    """The finding the system adds for a false claim (scripts/work.py `gate`)."""
    what = KINDS[item["kind"]][1]
    text, file = _where(item)
    return (f"[new] {text[0].upper()}{text[1:]} says {what} passed, but the last run of {what} in this session failed. Run it until it passes and say so, "
            f"or correct {text} ({file}).")
