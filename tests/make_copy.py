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
* business.yml also turns AI attribution off (`commits.attribution: false`,
  set inside its `commits` block when it has one, never a second block),
  as a business whose repositories refuse such lines does, and gives its
  scheduled jobs a model of their own (`schedule_model`);
* policy.yml: another owner, another review date, no excluded repositories;
  what it narrows (public starts, schedule_filed, tracker items) is left as
  it is where the business's own file already has it so;
* goals.md: another owner;
* schedules/: the jobs a business keeps, ADAPTED as a real copy adapts
  them (tests/fixtures/copy: a founders brief, a mission control, a weekly
  recap, a stale triage filing to the tracker, a competitor watch, each
  with other names, times and words) and no CI doctor or shift doctor;
* only what a take carries (scripts/engine.py's list of the engine's
  files, and the business's own files its `.engine-business` lists) plus
  business.yml, policy.yml, goals.md and desk.yml: never this business's
  pages/, ghosts.yml (the defaults), tracker.md, security.yml, data/,
  README.md, review-rules.yml, docs/decisions/ or
  tests/test_this_business.py (its own values; a copy writes its own if it
  wants);
* projects.yml: its own two repositories, its control repository among
  them (`control_repo` is another name too), no merge queue;
* business.yml has no `writers.lanes` (the shares alone decide);
* every other optional setting differs too: no public guard, no
  schedule_filed in policy.yml, no size check (`split:`), nothing starting alone in a public
  repository, no tracker items from the lead, other models for authors and
  schedules, another merge method, time zone and label names.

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
SKIP = {".git", "__pycache__", ".venv", "node_modules"}
OWNER = "example-owner"
# Another business's tracker and people, as its business.yml would say them.
LINEAR_AND_PEOPLE = f"""tickets:
  linear:
    workspace: example-labs
    ready_label: ghost-ready
    open_at_once: 2
    per_tick: 1
    teams:
      EXL:
        default_repo: ""

people:
  {OWNER}:
    linear: Example Owner
"""


def _replace(text: str, pattern: str, new: str, path: str) -> str:
    out, count = re.subn(pattern, new, text, flags=re.M)
    if count == 0:
        raise SystemExit(f"make_copy: {path}: nothing matched {pattern!r}; the copy would not differ")
    return out


def _replace_unless(text: str, done: str, pattern: str, new: str, path: str) -> str:
    """_replace, skipped when the file already has the end state (`done`
    matches). A copy runs on its own business's files, which may already
    say what the copy wants: the other company's policy.yml has `public_repos: never`
    and no `schedule_filed`, and an unconditional edit stopped the copy
    there ("nothing matched", 2026-11-30)."""
    if re.search(done, text, flags=re.M):
        return text
    return _replace(text, pattern, new, path)


def _drop_block(text: str, key: str) -> str:
    """A top-level key and everything indented under it (and the comment
    lines right above it), as an edit by hand would remove it."""
    lines, out, skipping = text.splitlines(keepends=True), [], False
    for line in lines:
        if re.match(rf"{key}:\s*$", line):
            skipping = True
            while out and out[-1].lstrip().startswith("#"):
                out.pop()
            continue
        if skipping and (line.startswith((" ", "\t")) or not line.strip()):
            continue
        skipping = False
        out.append(line)
    return "".join(out)


def _attribution_off(text: str) -> str:
    """`commits.attribution: false`, written once. A business.yml that
    already has a `commits` block gets its `attribution` set (or added)
    inside that block, never a second `commits:` key: the other company's copy has
    `attribution: false` of its own, and the appended duplicate failed its
    CI three times (2026-11-30)."""
    block = re.search(r"^commits:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)*)", text if text.endswith("\n") else text + "\n", re.M)
    if not block:
        return text.rstrip("\n") + "\n\ncommits:\n  attribution: false\n"
    body = block.group(1)
    if re.search(r"^[ \t]+attribution:", body, re.M):
        body = re.sub(r"^([ \t]+attribution:)[ \t]*\S+", r"\1 false", body, count=1, flags=re.M)
    else:
        body = "  attribution: false\n" + body
    start, end = block.span(1)
    return text[:start] + body + text[end:]


# "No line of the file is like this": the end state of an edit that
# removes or narrows something (a regex for _replace_unless's `done`).
_NONE_OF = r"\A(?![\s\S]*%s)"


def _policy(text: str, path: str) -> str:
    """policy.yml as the copy's: another owner and review date, no excluded
    repositories; nothing starts alone in a public repository, schedules'
    tickets never start alone (`schedule_filed` is not listed and has no
    caps), and the lead files no tracker items. The last three are skipped
    where the business's own file already says so."""
    text = _replace(text, r"^(  owner:) \S+", rf"\1 {OWNER}", path)
    text = _replace(text, r'^(  review_by:) "[0-9-]+"', r'\1 "2027-06-30"', path)
    text = _replace(text, r"^(  exclude_repos:) \[[^\]]*\]", r"\1 []", path)
    text = _replace_unless(text, _NONE_OF % r"^  public_repos: true\b", r"^(  public_repos:) true", r"\1 false", path)
    text = _replace_unless(text, _NONE_OF % r"^  provenance: \[[^\]]*\bschedule_filed\b", r"^(  provenance: \[[^\]]*?), schedule_filed\]", r"\1]", path)
    text = _drop_block(text, "schedule_filed")
    # The size check is a business's own switch (off by default): the copy
    # runs without it, as a business that has not opted in.
    text = _drop_block(text, "split")
    text = _replace_unless(text, _NONE_OF % r"^tracker_items:\n  enabled: true\b", r"^(tracker_items:\n  enabled:) true", r"\1 false", path)
    return text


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
"""


def carried(root: str) -> list[str]:
    """The files the copy is made from, as paths from `root`."""
    sys.path.insert(0, os.path.join(root, "scripts"))
    import engine

    own = engine.source_own(root)
    files = set(engine.engine_files(root, own)) | own
    files |= {f for f in BUSINESS_KEPT + (engine.BUSINESS_FILES,) if os.path.isfile(os.path.join(root, f))}
    return sorted(f for f in files if not set(f.split("/")) & SKIP)


def _drop_lanes(text: str) -> str:
    """`writers.lanes` and everything under it: the copy's writers take
    work by the shares alone, as a business that has not chosen lanes."""
    out, skipping = [], False
    for line in text.splitlines(keepends=True):
        if re.match(r"  lanes:\s*$", line):
            skipping = True
            while out and out[-1].startswith("  #"):
                out.pop()
            continue
        if skipping and (line.startswith("    ") or not line.strip()):
            continue
        skipping = False
        out.append(line)
    for index, line in enumerate(out):
        if re.match(r"writers:\s*$", line):
            following = next((child for child in out[index + 1:] if child.strip() and not child.lstrip().startswith("#")), "")
            if not following.startswith((" ", "\t")):
                del out[index]
            break
    return "".join(out)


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
    # (EXAMPLE-1307).
    for rel in carried(ROOT):
        os.makedirs(os.path.dirname(os.path.join(target, rel)), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), os.path.join(target, rel))
    path = os.path.join(target, "business.yml")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    text = _replace(text, r"^business: .*$", "business: Example Labs", path)
    text = _replace(text, r"^org: .*$", "org: example-labs", path)
    text = _replace(text, r"^control_repo: .*$", "control_repo: example-control", path)
    text = _replace(text, r'^bot_login: .*$', 'bot_login: "example-labs-agent[bot]"', path)
    text = _replace(text, r"^allowed_actors:\n(?:  - .*\n)+", f"allowed_actors:\n  - {OWNER}\n", path)
    text = _replace(text, r"^(  include_public:) .*$", r"\1 false", path)
    text = _drop_block(text, "public_guard")
    text = _drop_block(text, "tickets")
    text = _drop_block(text, "people")
    text = text.rstrip("\n") + "\n\n" + LINEAR_AND_PEOPLE
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    # Its repositories refuse AI attribution lines in commits. It has no
    # public guard (public_guard is dropped above and not written again): a
    # test that needs the business to list private words must say so with a
    # fixture, never read it from the repository it runs in.
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(_attribution_off(text))
    # Every other optional setting differs from this repository's too: its
    # scheduled jobs' model, its authors' model, its merge method, its time
    # zone and its labels' names.
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    text = _replace(text, r'^schedule_model: .*$', 'schedule_model: "gpt-6.2-sol"', path)
    text = _replace(text, r'^agent_model: .*$', 'agent_model: "sonnet"', path)
    text = _replace(text, r'^merge_method: .*$', 'merge_method: merge', path)
    text = _replace(text, r'^timezone: .*$', 'timezone: Europe/Berlin', path)
    text = _drop_lanes(text)
    for key, name in (("ready", "ghost-go"), ("filed", "ghost-filed"), ("pr", "ghost-pr"), ("working", "ghost-busy"), ("stuck", "ghost-stuck"),
                      ("blocked", "ghost-blocked"), ("digest", "ghost-digest"), ("state", "ghost-state"), ("lead", "ghost-lead")):
        text = _replace(text, rf"^(  {key}:) \S+", rf"\1 {name}", path)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)

    path = os.path.join(target, "policy.yml")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(_policy(text, path))

    path = os.path.join(target, "goals.md")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        text = _replace(text, r"^owner: \S+$", f"owner: {OWNER}", path)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    schedules = os.path.join(target, "schedules")
    os.makedirs(schedules)
    adapted = os.path.join(ROOT, "tests", "fixtures", "copy")
    for name in sorted(os.listdir(adapted)):
        if name.endswith(".md"):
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
