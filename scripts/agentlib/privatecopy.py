"""Private code copied into a public change (docs/security.md, "What may
reach a public repository").

`publicguard` knows words; this compares text. The lines a change adds to a
public repository are held against the default branch of each of the
business's private repositories, and a block of BLOCK lines in a row that is
in one of those, and in no public one, is a copy. Lines are compared without
their indentation and spacing, and a line with no words on it (a brace, a
rule) counts for nothing, so neither can hide or make a copy.

What it does not see: code written again in other words, a block shorter
than BLOCK lines, and code that is only on a private repository's branch.

Nothing here says which private repository or file a block came from: the
findings name the change's own files and lines, and those alone are shown.

`compare` does the whole of it for a trusted job on the lane: it reads the
trees from the lab's git mirror (agentlib/gitmirror.py; no credential), tries
again when that fails, and raises `Down` when the comparison could not be
made. That is never an answer of "no copy".

What is meant to be public is not private code, so it is no copy:
- what is in a public repository already, the changed one before the change
  included;
- what the engine publishes: a file of the control repository, or of a copy of
  it (`public_guard.engine_copies`), that scripts/public_tree.py would put in
  the engine's public repository;
- a private repository whose content is published (`public_guard.sites`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from datetime import timedelta

from . import gitmirror

__all__ = ["BLOCK", "MIN_CHARS", "added_lines", "brought_in", "windows", "tree_hits", "copies", "compare", "findings", "BadTree", "Down", "ON_THE_TICKET", "channel_line"]

ERROR = "copied"                               # the kind of its line in the Reviews ledger (markers.PRE_GATE_ERRORS)
BLOCK = 6
MIN_CHARS = 120
_WORD = re.compile(r"[A-Za-z0-9]{2}")
_HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# Files that are the same wherever they are used: a private repository's copy
# of one is not private. Judged by the private file's name, never the change's.
_COMMON = re.compile(r"(?:^|/)(?:package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|cargo\.lock|go\.sum|poetry\.lock|uv\.lock|gemfile\.lock|"
                     r"composer\.lock|flake\.lock|(?:[a-z0-9_-]+-)?requirements(?:[-_.][a-z0-9_-]+)*\.txt|gradlew(?:\.bat)?|gradle-wrapper\.properties|"
                     r"(?:licen[cs]e|copying|notice|code_of_conduct)(?:[-_][a-z0-9+-]+(?:\.\d+)*)?(?:\.(?:txt|md|rst|html|lesser))?|licen[cs]es/[^/]+\.(?:txt|md|html))$|"
                     r"(?:^|/)(?:node_modules|vendor|third_party)/", re.IGNORECASE)


# What a public ticket says of it, and all it says: never where the code came from.
ON_THE_TICKET = ("part of this change is the same as code that isn't public, so nothing of it was published. That part has to be written another way, "
                 "from what it must do")

PAUSES = (5, 20)                               # seconds before each further try


class BadTree(Exception):
    """A tree could not be read: the comparison did not happen."""


class Down(Exception):
    """The comparison could not be made, in fixed words."""


_ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0", "LANG": "C.UTF-8"}


def _plain(line: str) -> str:
    """The line as it is compared: without its spacing, '' for a line that
    says nothing (blank, or only marks)."""
    line = "".join(line.split())
    return line if _WORD.search(line) else ""


def added_lines(diff: str) -> list[tuple[str, list[tuple[int, str]]]]:
    """[(path, [(line number, line)])] for each stretch of added lines in a
    unified diff. Lines between two stretches break them: what a change did
    not add is not its copy."""
    out, path, number, run, left = [], "", 0, [], [0, 0]

    def end():
        nonlocal run
        if run:
            out.append((path, run))
        run = []
    for line in diff.split("\n"):
        if left[0] <= 0 and left[1] <= 0:
            end()
            if line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else line[4:]
            found = _HUNK.match(line)
            if found:
                number = int(found.group(1))
                old, new = re.findall(r"[-+]\d+(?:,(\d+))?", line)[:2]
                left = [int(old or "1"), int(new or "1")]
            continue
        if line.startswith("+"):
            run.append((number, line[1:]))
            number, left[1] = number + 1, left[1] - 1
        elif line.startswith("-"):
            left[0] -= 1                       # a removed line stands between nothing in the new file
        elif not line.startswith("\\"):
            end()
            number, left = number + 1, [left[0] - 1, left[1] - 1]
    end()
    return out


def brought_in(rows) -> list[tuple[str, list[tuple[int, str]]]]:
    """[(path, [(line number, line)])] for each stretch of the change's own
    lines as each commit left it (agentlib/commitlines.py `added`). A line an
    earlier commit of the change wrote in that file is its own too: a block
    put together over two commits stands whole in the second."""
    out, own = [], {}
    for _commit, _parent, path, lines, _binary in rows:
        mine = own.setdefault(path, set())
        mine.update(line for _, line, new in lines if new)
        run: list = []
        for number, line, _new in [*lines, (0, None, False)]:
            if line is not None and line in mine:
                run.append((number, line))
            elif run:
                out.append((path, run))
                run = []
    return out


def windows(stretches, block: int = BLOCK, chars: int = MIN_CHARS) -> dict[tuple, list[tuple[str, int, int]]]:
    """{block of lines: [(path, first line, last line)]} for every `block`
    lines in a row, with at least `chars` characters, that a change adds."""
    out: dict[tuple, list] = {}
    for path, lines in stretches:
        said = [(number, plain, len(" ".join(line.split()))) for number, line in lines if (plain := _plain(line))]
        for at in range(len(said) - block + 1):
            some = said[at:at + block]
            key = tuple(plain for _, plain, _ in some)
            if sum(size for _, _, size in some) >= chars:
                out.setdefault(key, []).append((path, some[0][0], some[-1][0]))
    return out


def _feed(pipe, data: bytes) -> None:
    try:
        pipe.write(data)
        pipe.close()
    except (OSError, ValueError):
        pass                                     # the reader sees the short answer


def _texts(repo: str, ref: str, timeout: int, common: bool, skip=None):
    """(path, text) of a tree's text files, whatever their size. One that
    can't be read raises: a part that was not compared is not clean."""
    def git(*args, **more):
        return subprocess.run(["git", "--git-dir", repo, *args], capture_output=True, timeout=timeout, env=_ENV, **more)
    listed = git("ls-tree", "-r", "-l", "-z", ref)
    if listed.returncode != 0:
        raise BadTree("listing")
    wanted = []
    for row in listed.stdout.decode("utf-8", "surrogateescape").split("\0"):
        about, tab, path = row.partition("\t")
        fields = about.split()
        if not tab or len(fields) != 4:
            if row:
                raise BadTree("listing")
        elif fields[1] == "blob" and not (common and _COMMON.search(path)) and not (skip and skip(path)):
            wanted.append((fields[2], path))
    asked = subprocess.Popen(["git", "--git-dir", repo, "cat-file", "--batch", "--buffer"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_ENV)
    # A read that hangs ends here: killed, it comes back short, and short is unread.
    limit = threading.Timer(timeout, asked.kill)
    limit.daemon = True
    limit.start()
    try:
        feed = threading.Thread(target=lambda: _feed(asked.stdin, b"".join(sha.encode() + b"\n" for sha, _ in wanted)), daemon=True)
        feed.start()
        for sha, path in wanted:
            head = asked.stdout.readline().split()
            if len(head) != 3 or head[0].decode() != sha:
                raise BadTree("reading")
            left = int(head[2])
            data = asked.stdout.read(min(left, 8000))
            text = b"\0" not in data
            left -= len(data)
            while left > 0:                      # a film's bytes are passed over, not kept
                more = asked.stdout.read(min(left, 1 << 20))
                if not more:
                    raise BadTree("reading")
                left -= len(more)
                if text:
                    data += more
            if asked.stdout.read(1) != b"\n":
                raise BadTree("reading")
            if text:
                yield path, data.decode("utf-8", "replace")
    finally:
        limit.cancel()
        asked.kill()
        asked.wait()


def tree_hits(repo: str, ref: str, wanted, block: int = BLOCK, *, common: bool = False, skip=None, timeout: int = 120) -> dict[tuple, str]:
    """{block: the first path that holds it} for the `wanted` blocks in a
    tree. `common`: leave out the files that are the same everywhere;
    `skip(path)`: and these."""
    lines, out = {line for key in wanted for line in key}, {}
    for path, text in _texts(repo, ref, timeout, common, skip):
        run: list[str] = []
        for line in text.splitlines():
            plain = _plain(line)
            if not plain:
                continue
            if plain not in lines:
                run = []
                continue
            run.append(plain)
            if len(run) >= block:
                key = tuple(run[-block:])
                if key in wanted:
                    out.setdefault(key, path)
    return out


def copies(wanted, private: set, public: set) -> list[dict]:
    """The change's own stretches that are copies, in order, touching ones
    joined: [{path, first, last}]."""
    found: dict[str, list] = {}
    for key, places in wanted.items():
        if key in private and key not in public:
            for path, first, last in places:
                found.setdefault(path, []).append((first, last))
    out = []
    for path in sorted(found):
        joined: list[list[int]] = []
        for first, last in sorted(found[path]):
            if joined and first <= joined[-1][1] + 1:
                joined[-1][1] = max(joined[-1][1], last)
            else:
                joined.append([first, last])
        out += [{"path": path, "first": first, "last": last} for first, last in joined]
    return out


def _status(base: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"{base}/v1/status", timeout=30) as answer:
        return json.loads(answer.read(4 * 1024 * 1024))


def _fetch(url: str, into: str) -> bool:
    """The tip of the default branch of `url`, alone, as HEAD's ref in `into`."""
    shutil.rmtree(into, ignore_errors=True)
    made = subprocess.run(["git", "init", "-q", "--bare", into], capture_output=True, timeout=60, env=_ENV)
    return made.returncode == 0 and subprocess.run(
        ["git", "--git-dir", into, "-c", "http.proxy=", "fetch", "-q", "--no-tags", "--depth", "1", url, "+HEAD:refs/copy/tip"],
        capture_output=True, timeout=300, env=_ENV).returncode == 0


def _again(what, words: str, pauses, sleep):
    """`what()` with a further try after each pause; Down when none worked."""
    for pause in (*pauses, None):
        try:
            done = what()
            if done:
                return done
        except (OSError, ValueError, BadTree, subprocess.SubprocessError):
            pass
        if pause is not None:
            sleep(pause)
    raise Down(words)


def _said(texts) -> list:
    return [(name, list(enumerate(text.split("\n"), 1))) for name, text in texts if text]


def compare(diff: str, texts=(), *, history=(), messages: str = "", base: str, org: str, target: str, public, before: tuple[str, str], area: str, control: str = "", copies_of_control=(),
            sites=(), selected=None, status=_status, fetch=_fetch, pauses=PAUSES, sleep=time.sleep) -> list[dict]:
    """The stretches of `diff`, a change to the public repository `target`,
    and of `texts` ([(name, text)], what is said about it in public) that are
    copies of private code ([] for none). `history` (`brought_in`)
    and `messages` (the commits') are published with the change: a copy that
    is only there is marked `earlier`. `base`: the mirror's read
    address; `public`: the names GitHub says anyone can read, asked for now;
    `before`: (git dir, commit) of `target` without the change. A repository
    the mirror holds that is not in `public` is private. Raises Down."""
    now = windows(added_lines(diff) + _said(texts))
    before_now = {key: places for key, places in windows([*history, *_said([("commit message", messages)])]).items() if key not in now}
    wanted = {**now, **before_now}
    if not wanted:
        return []
    if not base:
        raise Down("the lab's git mirror has no address here")
    listed = _again(lambda: status(base), "the lab's git mirror did not say what it holds", pauses, sleep)
    rows = listed.get("repos") if isinstance(listed, dict) else None
    names = [row.get("repo") if isinstance(row, dict) else None for row in rows] if isinstance(rows, list) else []
    try:
        for name in names:                       # one it can't name is one not compared
            gitmirror.clone_url(base, *name.split("/"))
    except (AttributeError, TypeError, ValueError):
        raise Down("the lab's git mirror lists something that is not a repository") from None
    held = sorted({name.partition("/")[2] for name in names if name.partition("/")[0].lower() == org.lower()})
    if not held:
        raise Down("the lab's git mirror lists no repository")
    open_names, published = {str(name).lower() for name in public} | {target.lower()}, {str(name).lower() for name in sites}
    engine = {name.lower() for name in (control, *copies_of_control) if name}

    def hits(name: str, keys, **more) -> dict:
        into = os.path.join(area, "copy-check.git")
        try:
            def read():
                return [tree_hits(into, "refs/copy/tip", keys, **more)] if fetch(gitmirror.clone_url(base, org, name), into) else None
            return _again(read, "a repository could not be read from the lab's git mirror", pauses, sleep)[0]
        finally:
            shutil.rmtree(into, ignore_errors=True)
    private: set = set()
    for name in held:
        if name.lower() not in open_names | published:
            private |= set(hits(name, wanted, common=True, skip=selected if name.lower() in engine else None))
    if private:
        private -= set(_again(lambda: [tree_hits(*before, private)], "the repository before the change could not be read", (), sleep)[0])
    for name in held:
        if private and name.lower() in open_names - {target.lower()} | published:
            private -= set(hits(name, private))
    return copies(now, private, set()) + [dict(one, earlier=True) for one in copies(before_now, private, set())]


def findings(copied: list[dict]) -> list[str]:
    """What the writer is told: its own lines, and never where else they are."""
    said = [f"`{c['path']}`, lines {c['first']} to {c['last']}{' (as an earlier commit of yours has it)' if c.get('earlier') else ''}: "
            "the same as code that is private, so it can't be published here as it is." for c in copied[:12]]
    if len(copied) > 12:
        said.append(f"{len(copied) - 12} more stretches like these.")
    return said


def channel_line(entries, now, still_open) -> str:
    """One line for the company's own channel, which is private: the tickets
    a copy stopped in the last day and that are still open; "" for none.
    `entries`: the Reviews ledger's lines that count."""
    since = now - timedelta(days=1)
    stopped = sorted({(e.repo, e.issue) for e in entries if e.error == ERROR and e.issue and e.at is not None and since < e.at <= now and still_open(e.repo, e.issue)})
    if not stopped:
        return ""
    named = ", ".join(f"{repo}#{issue}" for repo, issue in stopped[:4]) + (f" and {len(stopped) - 4} more" if len(stopped) > 4 else "")
    return f"Not published, part of it is the same as private code; to be written another way: {named}"
