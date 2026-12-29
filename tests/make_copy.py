"""Build a synthetic copy of this engine for another business, to run the
whole suite there (CI's "Unit tests (as a copy)", docs/new-business.md).

    python3 tests/make_copy.py <empty directory>

docs/new-business.md says a copy edits only business.yml, policy.yml,
schedules/ (and ghosts.yml, README.md): `.github/`, `scripts/`, `prompts/`
and `tests/` never need per-business edits. This makes such a copy the way
a real one is made, with values that share nothing with this one's:

* business.yml: another business name, organisation, bot and owner;
  `scope.include_public: false`; its own tracker (`tickets.linear`, never
  this one's Plane) and its own `people`;
* business.yml also turns AI attribution off (`commits.attribution: false`),
  as a business whose repositories refuse such lines does, and gives its
  scheduled jobs a model of their own (`schedule_model`): `OWN` lists every
  value the copy sets, whatever the business's own file says or leaves out;
* policy.yml: another owner, another review date, no excluded repositories
  (`OWN_POLICY`);
* goals.md: another owner;
* schedules/: the jobs a business keeps, ADAPTED as a real copy adapts
  them (tests/fixtures/copy: a founders brief, a mission control, a weekly
  recap, a stale triage filing to the tracker, a competitor watch, each
  with other names, times and words) and no CI doctor or shift doctor;
* only what a take carries (scripts/engine.py's list of the engine's
  files, and the business's own files its `.engine-business` lists; its
  marker `.engine.json` too, when this repository is itself a take) plus
  business.yml, policy.yml, goals.md and desk.yml: never this business's
  pages/, ghosts.yml (the defaults), tracker.md, security.yml, data/,
  README.md, review-rules.yml, docs/decisions/ or
  tests/test_this_business.py (its own values; a copy writes its own if it
  wants);
* projects.yml: its own two repositories, its control repository among
  them (`control_repo` is another name too), no merge queue;
* business.yml has no `writers` (the shares alone decide);
* business.yml has no `system_work`: the copy is not the agent system's
  home (it has no Plane project to hold the system's items), so its
  wrap-up reports complaints to its broker, as any other business's does
  (docs/meetings.md, "Complaints about the system");
* business.yml's runners have names of its own (`_own_lane`);
* policy.yml's optional settings differ too, or are left out: no schedule_filed, no size
  check (`split:`), nothing starting alone in a public repository, no
  tracker items from the lead; and business.yml has no public guard, other
  models for authors and schedules, another merge method, time zone and
  label names;
* business.yml leaves out every other setting the engine can do without
  (`_without_options`), so a test that takes one of ours for everyone's
  fails here first.

A test that compares this repository's own files with literals or fixtures
fails here; a test of the engine uses fixtures, and checks a business's own
files only for what any business's must hold (they load, their keys).

Not a test itself (no `test_` prefix): the copy's own suite is the test.
Standard library only.
"""

from __future__ import annotations

import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(ROOT, "scripts") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
SKIP = {".git", "__pycache__", ".venv", "node_modules"}
OWNER = "example-owner"
# Another business's tracker and people, as its business.yml would say them.
TRACKER_AND_PEOPLE = {
    "tickets": """
  linear:
    workspace: example-labs
    ready_label: ghost-ready
    open_at_once: 2
    per_tick: 1
    teams:
      EXL:
        default_repo: ''""",
    "people": f"""
  {OWNER}:
    linear: Example Owner""",
}


# A key as agentlib/miniyaml.py has it, with what stands before it.
_KEY = re.compile(r"( *)([A-Za-z0-9_][A-Za-z0-9_.-]*(?:\[bot\])?):(?=\s|$)")


def _span(lines: list, key: str, indent: str, first: int, last: int) -> tuple | None:
    """Where `key` and what hangs on it stand among lines[first:last], without the blanks and comments after it."""
    at = next((n for n in range(first, last) if (found := _KEY.match(lines[n])) and found.groups() == (indent, key)), None)
    if at is None:
        return None
    end = after = at + 1
    while after < last:
        line = lines[after]
        after += 1
        if line.strip() and not line.lstrip().startswith("#"):
            if not line.startswith((indent + " ", indent + "- ")):
                break
            end = after
    return at, end


def _comment(line: str) -> str:
    """The comment after a line's value, with the blanks before it, as the engine's own reader finds it; '' without one."""
    from agentlib import miniyaml

    return line.rstrip()[len(miniyaml._strip_comment(line.rstrip(), 0)):]


def _set(text: str, name: str, value: str) -> str:
    """The file with the setting `name` (`key` or `block.key`) as `value`: in its place when the file has it, however it
    was written and with the comment after it, else added, inside its block when the file has that, never a second key.
    A business may leave out most settings, and writes the others in its own way: another company's CI stopped here on a
    second `commits:` (2026-11-30), on an `environment` it doesn't have and on a comment after a date (2026-12-23). No
    line pattern of a setting's value, so none can miss. A value of more lines starts with a new line."""
    block, _, key = name.rpartition(".")
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    indent = "  " if block else ""
    first, more, rest = value.partition("\n")
    around = _span(lines, block, "", 0, len(lines)) if block else (-1, len(lines))
    found = _span(lines, key, indent, around[0] + 1, around[1]) if around else None
    made = f"{indent}{key}:{' ' * bool(first)}{first}{_comment(lines[found[0]]) if found else ''}{more}{rest}\n"
    if around is None:
        return "".join(lines) + f"\n{block}:\n{made}"
    if found:
        lines[found[0]:found[1]] = [made]
    elif block:
        lines.insert(around[0] + 1, made)
    else:
        lines.append("\n" + made)
    return "".join(lines)


# What the copy's policy.yml says: another owner and review date; nothing starts alone in a public repository, schedules'
# tickets never start alone, and the lead files no tracker items. What it leaves out goes with every other option: no
# excluded repositories, no `schedule_filed` and no size check (`split:`), as in a business that has not opted in.
OWN_POLICY = {
    "lead.owner": OWNER,
    "lead.review_by": '"2027-06-30"',
    "start_alone.provenance": "[owner_verified, request_answer_owner, ghost_filed]",
    "start_alone.public_repos": "false",
    "tracker_items.enabled": "false",
}


def _policy(text: str, path: str) -> str:
    """The copy's policy.yml, made as `_business` makes its business.yml."""
    return _own(_without_options(text, path, _policy_error), path, _policy_error, OWN_POLICY)


def _goals(text: str) -> str:
    """goals.md with the copy's owner in its front matter; one without front matter as it is."""
    head = re.match(r"\s*---[ \t]*\n(.*?\n)(?=[ \t]*---[ \t]*(\n|$))", text, re.S)
    return text[:head.start(1)] + _set(head[1], "owner", OWNER) + text[head.end(1):] if head else text


# The business files a copy starts from (each edited below, schedules/
# replaced); every other business file is left out, as a new business has
# only what it writes (docs/new-business.md).
BUSINESS_KEPT = ("business.yml", "policy.yml", "goals.md", "desk.yml")
# Its own repositories (docs/projects.md): its control repository and one
# product, neither served by a merge queue.
PROJECTS = """# Example Labs' repositories (tests/make_copy.py).
projects:
  example-control:
    status: active
    about: "Example Labs' control repository: the engine and its business files."
    visibility: private
    healthy: [bugs-triaged]
    release_by: none
  example-app:
    status: active
    about: "Example Labs' product."
    visibility: private
    healthy: [bugs-triaged]
    release_by: none
  # A repository named as this engine's home names its own, with nothing of the lab's in it (no lab charts).
  agents:
    status: paused
    about: "Example Labs' old copy of the engine."
    visibility: private
"""


def carried(root: str) -> list[str]:
    """The files the copy is made from, as paths from `root`."""
    import engine

    own = engine.source_own(root)
    files = set(engine.engine_files(root, own)) | own
    # The take's marker goes along when this repository is itself a take: without it
    # fake_github.taken_copy() took the copy for the engine's own home, and tests of
    # the home's own goals.md and business.yml ran there (2026-12-17).
    files |= {f for f in BUSINESS_KEPT + (engine.BUSINESS_FILES, engine.MARKER) if os.path.isfile(os.path.join(root, f))}
    return sorted(f for f in files if not set(f.split("/")) & SKIP)


# What the copy's business.yml says, whatever the business's own does: settings the engine needs, and optional ones
# with another value than this business's. Where NORTHWIND's take of 200bdbc1 differed and engine tests failed (2026-12-22,
# 18 of them): its shell lacks GitHub's release downloads too; a repository named `agents` is out of its scope (its own
# engine copy); a GPT change merges after the gateway's second review.
OWN = {
    "business": "Example Labs",
    "org": "example-labs",
    "control_repo": "example-control",
    "bot_login": '"example-labs-agent[bot]"',
    "allowed_actors": f"\n  - {OWNER}",
    "exclude_repos": '\n  - agents\n  - "*-archive"',
    "scope.include_public": "false",
    **{f"labels.{key}": f"ghost-{name}" for key, name in (
        ("ready", "go"), ("filed", "filed"), ("pr", "pr"), ("working", "busy"), ("stuck", "stuck"), ("blocked", "blocked"), ("digest", "digest"),
        ("state", "state"), ("lead", "lead"))},
    "review.second_reviewer": "gateway",
    "review.second_models": "\n    - gpt-6.2-sol\n    - gpt-6.1-sol",        # no Gemini: it pays for none
    "events.app": '"example-labs-lab-events[bot]"',
    "agent_model": '"sonnet"',
    "schedule_model": '"gpt-6.2-sol"',
    "work_gpt.model": "gpt-6.2-sol",
    "work_gpt.merge": "after_review",
    "environment.lacks": "[github_downloads, gpu, device]",
    "merge_method": "merge",
    "timezone": "Europe/Berlin",
    "commits.attribution": "false",
    **TRACKER_AND_PEOPLE,
}


def _business_error(text: str) -> str:
    """Why the engine refuses this business.yml, naming the setting; '' when it doesn't."""
    from agentlib import config

    try:
        config.parse(text)
    except config.ConfigError as error:
        return str(error)
    return ""


def _policy_error(text: str) -> str:
    """The same for policy.yml."""
    from agentlib import policy

    try:
        policy.parse(text)
    except policy.PolicyError as error:
        return str(error)
    return ""


def _without_options(text: str, path: str, refused=_business_error) -> str:
    """The file with every setting left out that the engine can do without: whole blocks, and what is in the blocks that
    stay, until nothing more can go. A company writes only the settings it chooses, and a test that reads one of ours
    fails in its copy (2026-12-23: `review.second_skips_docs_and_new_tests`, two tests)."""
    if why := refused(text):
        raise SystemExit(f"make_copy: {path}: the engine refuses it, so no copy can be made from it: {why}")
    lines, before = text.splitlines(keepends=True), None
    while before != len(lines):
        before = len(lines)
        for indent in ("", "  "):
            at = 0
            while at < len(lines):
                key = _KEY.match(lines[at])
                left = lines[:at] + lines[_span(lines, key[2], indent, at, len(lines))[1]:] if key and key[1] == indent else None
                if left is not None and not refused("".join(left)):
                    lines = left
                else:
                    at += 1
    return "".join(lines)


def _own(text: str, path: str, refused, values: dict) -> str:
    for name, value in values.items():
        text = _set(text, name, value)
    if why := refused(text):
        raise SystemExit(f"make_copy: {path}: the engine refuses the copy's own values in it: {why}")
    return re.sub(r"\n{3,}", "\n\n", text)


def _own_lane(text: str) -> str:
    """Its own runners, by names that share nothing with this one's: a run is refused on a lane its business.yml does not
    name, so a test that names this business's lane fails in any other's copy (2026-12-22: two of test_room_work did).
    GitHub's own label stays: a business with no lab lane has it."""
    from agentlib import miniyaml

    for key, lane in miniyaml.loads(text)["runners"].items():
        if key in ("lane", "public") and not lane.startswith("ubuntu-"):
            text = _set(text, f"runners.{key}", "example-lane")
    return text


def _business(text: str, path: str) -> str:
    """The copy's business.yml: what the engine can't do without from the business's own, then the copy's own values."""
    return _own(_own_lane(_without_options(text, path)), path, _business_error, OWN)


def _edit(path: str, how) -> None:
    with open(path, encoding="utf-8") as handle:
        text = how(handle.read())
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def make(target: str) -> None:
    if os.path.exists(target) and os.listdir(target):
        raise SystemExit(f"make_copy: {target} is not empty")

    # What a business gets from a take (scripts/engine.py: its files, by the
    # same list), its own files inside the engine's folders when it lists
    # any (`.engine-business`, as a copy's CI runs this on itself), and only
    # the business files every business writes, edited below. Not a copy of
    # this whole repository: its projects.yml, review-rules.yml, data/,
    # README.md and the rest are this business's own, and a copy that kept
    # them let engine tests asserting them pass here and fail in the sandbox
    #.
    for rel in carried(ROOT):
        os.makedirs(os.path.dirname(os.path.join(target, rel)), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), os.path.join(target, rel))
    # No public guard and no `system_work` either (`_without_options`): a test that needs the business to list private
    # words says so with a fixture, and the copy is not the agent system's home.
    _edit(os.path.join(target, "business.yml"), lambda text: _business(text, os.path.join(target, "business.yml")))
    if os.path.exists(path := os.path.join(target, "policy.yml")):
        _edit(path, lambda text: _policy(text, path))
    if os.path.exists(goals := os.path.join(target, "goals.md")):
        _edit(goals, _goals)

    schedules = os.path.join(target, "schedules")
    os.makedirs(schedules, exist_ok=True)
    adapted = os.path.join(ROOT, "tests", "fixtures", "copy")
    for name in sorted(os.listdir(adapted)):
        # No experiments job: a business keeps only the jobs it wants, and engine tests once read this one's.
        if name.endswith(".md") and name != "experiments.md":
            shutil.copy(os.path.join(adapted, name), schedules)
    # Its own repositories. Never this business's ghosts.yml, tracker.md,
    # security.yml, pages/ or tests/test_this_business.py: they were never
    # carried (scripts/engine.py's BUSINESS and BUSINESS_TOP).
    with open(os.path.join(target, "projects.yml"), "w", encoding="utf-8") as handle:
        handle.write(PROJECTS)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: make_copy.py <empty directory>")
    make(sys.argv[1])
    print(f"a copy for Example Labs in {sys.argv[1]}")
