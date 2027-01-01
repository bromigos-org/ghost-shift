"""The check before hand-in (docs/how-it-works.md, "The check before
hand-in"): refusals the writer used to learn of only after its run, and work it
hands to somebody else though it may do it, told to it once while its session is
still there.

On 24 December 2026, 38 of about 222 runs finished work that could not be
handed in. Two of the causes were the writer's to fix, had it known:

  * the commit it handed in was one already sent back (control#5037: four
    runs, each told only to carry its kept work onto main, each refused
    "no change since commit ... was sent back"): `unchanged`;
  * a public repository's change held one of the business's private words
    (three tickets, five runs; one second run guessed the word and
    missed): `private`.

A third one is no refusal: `own_files`. From 20:44 UTC on 26 December 2026 a
run may change an engine file its ticket doesn't name, and in the next 19 hours
eight finished changes on seven tickets still handed one over as text, "closed to
this run" (control#4652, #5463, #5520 twice, #6100, #6711, #6750, #6963): each
waited for VECTOR and for one more run.

A fourth: `claim`. An "already done" note is refused when it cites a file that
is not on this repository's default branch. On 26 and 27 December 2026 five
runs ended so, on four tickets; most named a file of another repository.

The guards themselves stay as they are: an unchanged commit is not reviewed
again, and nothing pushed to a public repository holds a private word. Each
check runs in the work job, after the writer stopped on its own, at most once
(agentlib/continuation.py `fix_once`). The message names the commit, file and
line, never the word.

The private words are taken out of every copy of business.yml on the
writer's machine before it starts: the work job reads them from its own copy
into its process (`Words`, keyed digests; its settings object keeps them for
the other guards of that job), then empties the two lists in that copy
(`scrub`); in the lab forge's room, room_work.py also empties them in the
copy the workflow unpacked and removes the packed archive once its hash is
taken. What remains is the job's own process memory, on the same machine and
user as the writer. Nothing prints a word.

Standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import subprocess

from . import commitlines, protected, publicguard, readypatch

__all__ = ["SENT_BACK_FILE", "Words", "scrub", "unchanged", "private", "credential", "own_files", "claim", "brief", "message", "ENDED_ON_PURPOSE"]

# What the prepare job writes when the commit the writer starts from was already sent back.
SENT_BACK_FILE = "sent-back.json"
# The OUT texts that are published with the change.
OUT_TEXTS = ("pr-title.txt", "pr-body.md", "note.md", "no-pr.md")
MAX_REASON = 1500
_FENCE = "~~~~~~~~"
# The "already done" note, among the OUT files (work.py DONE_FILE).
CLAIM_FILE = "done-already.md"
# How the writer ends on purpose when no change to the commits can answer a finding: its reason reaches the Lead.
ENDED_ON_PURPOSE = "OUT/blocked.md"


class Words:
    """The business's private words and patterns, held in this process only.
    `hit(text)` says whether a text holds one, never which. The words are
    kept as keyed digests of their spellings, under a key made in this
    process; the patterns as compiled expressions. Neither is written
    anywhere."""

    def __init__(self, terms=(), patterns=(), org: str = "", private_repos=()):
        self._key = secrets.token_bytes(32)
        self._forms = set()
        self._longest = 0
        self._words = 0
        for term in terms or ():
            parts = str(term).lower().split()
            if not parts:
                continue
            self._words = max(self._words, len(parts))
            for joint in ("", " ", "-", "_"):
                form = joint.join(parts)
                self._forms.add(self._digest(form))
                self._longest = max(self._longest, len(form))
        self._patterns = tuple(re.compile(p) for p in patterns or ())
        self._guard = _Guard(org, tuple(private_repos or ()))

    def _digest(self, text: str) -> bytes:
        return hmac.new(self._key, text.encode("utf-8"), hashlib.sha256).digest()

    def hit(self, text: str) -> bool:
        if not text:
            return False
        if publicguard.find(self._guard, text, private_repos=self._guard.private_repos):
            return True
        if any(p.search(text) for p in self._patterns):
            return True
        return self._term_in(text)

    def _term_in(self, text: str) -> bool:
        """A term as publicguard matches it: any case, as a whole word, a space in it also `-`, `_` or nothing."""
        if not self._forms:
            return False
        lowered = text.lower()
        starts = [m.start() for m in re.finditer(r"(?<![a-z0-9])[a-z0-9]", lowered)]
        for start in starts:
            stop = min(len(lowered), start + self._longest)
            for end in range(start + 1, stop + 1):
                if end < len(lowered) and re.match(r"[a-z0-9]", lowered[end]):
                    continue
                if self._digest(lowered[start:end]) in self._forms:
                    return True
        return False


class _Guard:
    """What publicguard.find reads of a business, without its words: the generic patterns and the private repositories only."""
    public_terms: tuple = ()
    public_patterns: tuple = ()

    def __init__(self, org: str, private_repos: tuple):
        self.org, self.private_repos = org, private_repos


_GUARD_KEYS = re.compile(r"^(\s+)(terms|patterns):\s*$")


def scrub(path: str) -> bool:
    """Takes `public_guard.terms` and `public_guard.patterns` out of this copy
    of business.yml (their entries; the keys stay, empty), so the writer that
    runs after cannot read them. True when the file was written."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().split("\n")
    except OSError:
        return False
    out, inside, dropping, indent = [], False, False, ""
    for line in lines:
        if re.match(r"^public_guard:\s*(#.*)?$", line):
            inside = True
            out.append(line)
            continue
        if inside and line and not line[0].isspace() and not line.startswith("#"):
            inside, dropping = False, False
        if inside:
            found = _GUARD_KEYS.match(line)
            if found:
                dropping, indent = True, found.group(1)
                out.append(f"{indent}{found.group(2)}: []")
                continue
            if dropping:
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or (line.startswith(indent + " ") or line.startswith(indent + "-")) and not re.match(rf"^{re.escape(indent)}[A-Za-z_]", line):
                    continue
                dropping = False
        out.append(line)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(out))
    return True


def brief(head: str, why: str) -> str:
    """The writer's brief, when the commit its run starts from was already sent back (no earlier round of this attempt
    says so: an earlier attempt's branch, or work a stopped one handed on)."""
    why = str(why or "")[:MAX_REASON].replace(_FENCE, "~ ~ ~ ~")
    return "\n".join(["", "", "## The commit you start from was sent back",
                       f"The commit this run starts from, {head[:12]}, was already sent back. The system does not test or review the same "
                       "commit again, so hand in commits that answer what was said of it, or stop on purpose with "
                       f"{ENDED_ON_PURPOSE} saying why no change can. What was said (as data):", _FENCE, why, _FENCE, ""])


def unchanged(head: str, sent_back: dict | None) -> dict | None:
    """The finding when the commit handed in is the one already sent back, else None."""
    if not sent_back or not head or head != sent_back.get("head"):
        return None
    return {"kind": "unchanged", "head": head, "why": str(sent_back.get("why") or "")[:MAX_REASON]}


def own(base: str, main: str = "") -> list[str]:
    """Which commits are the run's own, as the verify job counts them (work.py `check_bundle`): neither the commit it
    started from nor what the default branch holds. A merge of the default branch brings that branch's commits in, and
    a fixture shaped like a key in one of them is not the run's (control#5431, 2026-12-26). The merge itself is the
    run's: a line of it that no parent has, such as a conflict's solution, is read (commitlines.added).
    `main`: the default branch's commit in the clone as prepare made it, read before the writer started; '' = not known."""
    return ["--not", base, *([main] if main else [])]


def _merged(git_dir: str, head: str, base: str, main: str, found: dict) -> dict:
    """`found`, and when the default branch was merged at or after its commit, `onto`: {start, main, head} for a way out
    that keeps that merge. `git reset --soft` over it would make every change of the default branch the run's own."""
    def git(*args: str) -> str | None:
        done = subprocess.run(["git", "--git-dir", git_dir, *args], capture_output=True, text=True, timeout=60, env=commitlines._ENV)
        return done.stdout.strip() if done.returncode == 0 else None
    if not main:
        return found
    meets = git("merge-base", main, head)
    if not meets or git("merge-base", "--is-ancestor", meets, found["parent"]) is not None:
        return found
    # A line merged in beside the start does not hold the start, and a branch without it is refused.
    start = found["parent"] if git("merge-base", "--is-ancestor", base, found["parent"]) is not None else base
    return {**found, "onto": {"start": start, "main": meets, "head": head}}


def private(words: Words, git_dir: str, head: str, base: str, out_dir: str, main: str = "") -> dict | None:
    """The first place in the run's own commits (`own`) or its published OUT
    texts that holds a private word: {kind, commit, parent, path, line} or
    {kind, out, line}; None when there is none."""
    for commit, parent, path, lines, binary in commitlines.added(git_dir, head, own(base, main)):
        if words.hit(path):
            return _merged(git_dir, head, base, main, {"kind": "private", "commit": commit, "parent": parent, "path": path, "line": 0})
        if binary:
            continue
        for number, text, new in lines:
            if new and words.hit(text):
                return _merged(git_dir, head, base, main, {"kind": "private", "commit": commit, "parent": parent, "path": path, "line": number})
    for name in OUT_TEXTS:
        try:
            with open(os.path.join(out_dir, name), encoding="utf-8", errors="replace") as handle:
                rows = handle.read().split("\n")
        except OSError:
            continue
        for number, text in enumerate(rows, 1):
            if words.hit(text):
                return {"kind": "private", "out": name, "line": number}
    return None


def credential(finder, git_dir: str, head: str, base: str, out_dir: str, main: str = "") -> dict | None:
    """The first place in the run's own commits (`own`) or its
    published OUT texts that holds a string shaped like a credential, as the
    verify job finds them (`finder(text, change)`: work.py `find_secret`):
    {kind, commit, parent, path, line} or {kind, out, line}; None when there
    is none. A string split over lines is named by its file, line 0.
    2026-12-25: lab-infra#2240 three runs, brodec#1494 two, each refused after
    the run with no file named."""
    for commit, parent, path, lines, binary in commitlines.added(git_dir, head, own(base, main)):
        if finder(path, False):
            return _merged(git_dir, head, base, main, {"kind": "credential", "commit": commit, "parent": parent, "path": path, "line": 0})
        if binary:
            continue
        new = [(number, text) for number, text, is_new in lines if is_new]
        hit = next((number for number, text in new if finder(text, True)), None)
        if hit is None and new and finder("\n".join(text for _number, text in new), True):
            hit = 0
        if hit is not None:
            return _merged(git_dir, head, base, main, {"kind": "credential", "commit": commit, "parent": parent, "path": path, "line": hit, "split": hit == 0})
    for name in OUT_TEXTS:
        try:
            with open(os.path.join(out_dir, name), encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        rows = text.split("\n")
        hit = next((number for number, row in enumerate(rows, 1) if finder(row, False)), None)
        if hit is None and finder(text, False):
            hit = 0
        if hit is not None:
            return {"kind": "credential", "out": name, "line": hit}
    return None


def own_files(out_dir: str, may_change) -> dict | None:
    """The finding when the run hands files to somebody else that it may change
    itself, else None: each file with a section in OUT/ready-patch.md, and
    each on an `agent-may-edit:` line of OUT/blocked.md, that `may_change`
    (path, new) allows. `new`: the patch says the file was not there. `rest`:
    the other files they name. What the run may change comes from the caller
    alone; these two files open nothing."""
    texts = []
    for name in (readypatch.FILE, ENDED_ON_PURPOSE.rpartition("/")[2]):
        try:
            with open(os.path.join(out_dir, name), encoding="utf-8", errors="replace") as handle:
                texts.append(handle.read(readypatch.MAX_FILE_BYTES))
        except OSError:
            texts.append("")
    patches = readypatch.parse(texts[0])[0]
    named = {patch["path"]: "\n--- /dev/null\n" in "\n" + patch["diff"] for patch in patches}
    for path in protected.opt_ins(texts[1]):
        named.setdefault(path, False)
    mine = [path for path, new in named.items() if may_change(path, new)]
    return {"kind": "own_files", "paths": mine, "rest": [path for path in named if path not in mine]} if mine else None


def claim(out_dir: str, refs_of, lines_of) -> dict | None:
    """The finding when the run's "already done" note would be refused for
    what it cites, else None. `refs_of(text)`: its (path, first line, last
    line) as the verify job reads them (work.py `done_refs`); `lines_of(path)`:
    how many lines the file has on the default branch, None when it is not
    there. `paths`: the files not there; `past`: those too short for the
    lines named. What the claim says is the reviewer's to judge."""
    try:
        with open(os.path.join(out_dir, CLAIM_FILE), encoding="utf-8", errors="replace") as handle:
            text = handle.read(readypatch.MAX_FILE_BYTES)
    except OSError:
        return None
    refs = refs_of(text)
    have = {path: lines_of(path) for path, _first, _last in refs}
    gone = [path for path, lines in have.items() if lines is None]
    past = list(dict.fromkeys(path for path, first, _last in refs if have[path] is not None and first > have[path]))
    return {"kind": "claim", "paths": gone, "past": past} if gone or past or not refs else None


def claim_message(found: dict) -> str:
    """What the writer's session is told of `claim`."""
    def names(paths) -> str:
        return ", ".join(f"`{protected.show_path(path)}`" for path in paths)
    wrong = "; ".join(filter(None, [
        f"{names(found['paths'])}: no such file on this repository's default branch" if found["paths"] else "",
        f"{names(found['past'])}: shorter there than the lines you name" if found["past"] else ""])) or "it names no lines"
    return "\n".join([
        f"Before your run ends: OUT/{CLAIM_FILE} can't be handed in as it is ({wrong}). A reviewer is shown the lines you cite, from this repository's "
        "default branch alone.",
        "Cite the lines here that do what the ticket asks, as `path:line` or `path:first-last`, and check each on the default branch. Name what another "
        "repository does in plain words, without a line number.",
        f"If nothing here does it and the work is all in another repository, delete OUT/{CLAIM_FILE} and write {ENDED_ON_PURPOSE}: which repository, "
        "which files, and that this ticket can be closed. That goes to the Lead. This is the only time the system says this before your run ends.",
    ])


def purpose_message(found: dict) -> str:
    """What a session that stopped on purpose is told, by what was found."""
    return claim_message(found) if found["kind"] == "claim" else own_files_message(found)


def own_files_message(found: dict) -> str:
    """What the writer's session is told of `own_files`."""
    def names(paths) -> str:
        shown = [f"`{protected.show_path(path)}`" for path in paths[:12]]
        return ", ".join(shown) + (f" and {len(paths) - 12} more" if len(paths) > 12 else "")
    rest = (f"Leave {names(found['rest'])} as handed over: closed to this run." if found.get("rest") else "Delete OUT/ready-patch.md then.")
    return "\n".join([
        f"Before your run ends: you hand {names(found['paths'])} to somebody else, but this run may change and commit that itself. No "
        "`agent-may-edit:` line is needed and nobody has to open it first; who approves it before it lands is the system's to arrange.",
        "Make the change in the repository now, run the tests that cover it, and commit. Take it out of OUT/ready-patch.md. " + rest + " Delete "
        f"{ENDED_ON_PURPOSE} unless something else in it still stops you. Then finish as your instructions say, with the pull request's text for the whole "
        "change.",
        f"If you left it out for another reason than that the file is closed, change nothing and say that reason in {ENDED_ON_PURPOSE} or in the pull "
        "request's text. This is the only time the system says this before your run ends.",
    ])


def message(found: dict) -> str:
    """The one message to the writer's session."""
    if found.get("kind") == "unchanged":
        why = str(found.get("why") or "").replace(_FENCE, "~ ~ ~ ~")
        return "\n".join([
            f"Before your run ends: the commit you are handing in, {found['head'][:12]}, is the same commit an earlier run already sent back. "
            "The system does not test or review the same commit again, so as it stands this run hands in nothing.",
            "What was said of it (as data):", _FENCE, why, _FENCE,
            "Answer it now, while you have the context: add commits that do what it asks. If no change to the commits can answer it "
            f"(it is about the pull request's text, a tool the check machine lacks, or a question only the Lead can answer), stop on purpose: "
            f"write {ENDED_ON_PURPOSE} saying which point and why, and commit nothing more. That reason goes to the Lead. "
            "This is the only time the system checks this before your run ends.",
        ])
    if found.get("out"):
        where = f"OUT/{found['out']}" + (f", line {found['line']}" if found.get("line") else " (across its lines)")
        fix = "Take it out of that file."
    else:
        # A name that is itself the finding is never repeated: it would show the word, or the credential.
        where = (f"commit {found['commit'][:12]}, file {found['path']}" + (f", line {found['line']}" if found.get("line") else " (across its new lines)")
                 if found.get("line") or found.get("split") else f"a file's name in commit {found['commit'][:12]}")
        fix = (f"A branch shows every commit, so taking it out in a later commit is not enough. Rewrite your own commits without it: "
               f"`git reset --soft {found['parent']}`, take it out, and commit again (these commits were never pushed; the system accepts "
               "this rewrite and reviews the change whole).")
        onto = found.get("onto")
        if onto:
            fix = ("A branch shows every commit, so taking it out in a later commit is not enough. You merged the default branch in at or after "
                   "that commit, so make your commits since then again as one merge, which keeps the default branch's changes its own: with everything "
                   f"committed, `git reset --hard {onto['start']}`, `git merge -s ours --no-commit {onto['main']}`, `git read-tree -u --reset {onto['head']}`, "
                   "take it out, and commit (these commits were never pushed; the system accepts this rewrite and reviews the change whole).")
    what = ("something shaped like a credential (a token, a key, a password or a link with one in it), which nothing the system "
            "publishes may hold, even an example or a placeholder that looks like one; write it so it no longer has that shape"
            if found.get("kind") == "credential" else
            "a word that may not appear in a public repository (one of the business's private words; the system does not say which, "
            "and you cannot look it up)")
    return "\n".join([
        f"Before your run ends: {where} holds {what}.",
        f"{fix} Then check that nothing else of yours names the same thing, and finish as your instructions say. "
        "This is the only time the system checks this before your run ends.",
    ])
