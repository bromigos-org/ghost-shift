"""The scout's brief for a new attempt (ticket 1542; docs/how-it-works.md,
"The scout's brief").

Before a new attempt's writer starts, the lab's small model (business.yml
`work_scout.model`) gets the ticket, a capped index of the checkout (paths and
sizes from `git ls-files`) and capped grep hits for the ticket's key words, and
answers in JSON: the files to read first, a few facts, the likely test command.
Only paths that are in the index are kept. The writer's prompt then carries a
short "Where to start" section, so it does not spend its first turns (and the
cached tokens every later turn re-reads) exploring.

The same answer is the ticket's plan: the line ranges to change
(`ranges`, held to the files in the index and their real lengths) and the
repositories the ticket needs changed (`repos`, held to the business's known
ones), with the areas (a changed file's folder; tests and docs go with any
change and are not counted). It is a pointer for the writer and stops
nothing: until 2026-12-22 more than three areas, or a second repository, kept
the writer from starting; a run that finds its work belongs in another
repository now hands it over (agentlib/otherrepo.py). `scripts/scout.py plan
--ticket <ref>` prints the plan for a lead.

Advisory: one chat call through the gateway, "no-log", with a timeout. Any
failure means no brief, no plan and the run goes on as before.
"""

import json
import os
import re
import stat
import subprocess
import urllib.error
import urllib.request

from . import prompts

MAX_INDEX_FILES = 1500
MAX_INDEX_CHARS = 40_000
MAX_WORDS = 8
MAX_HITS = 80
MAX_HITS_PER_WORD = 15
MAX_HIT_CHARS = 160
MAX_TICKET_CHARS = 6_000
MAX_FILES = 12
MAX_FACTS = 8
MAX_FACT_CHARS = 240
MAX_TEST_CHARS = 200
TIMEOUT_SECONDS = 90
MAX_RANGES = 16
MAX_REPOS = 6
MAX_CHANGES = 16
MAX_LINE_COUNT_BYTES = 8 * 1024 * 1024   # a file larger than this is not read to count its lines
_CHANGE_PATH = re.compile(r"[A-Za-z0-9._+@-][A-Za-z0-9._+@/-]{0,199}")
BIG_FILE_LINES = 1000         # a file this long is read by range
UNCOUNTED_AREAS = ("tests", "docs")
_REPO_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")

SYSTEM = (
    "You are a scout for a coding agent. You get a ticket, an index of the repository (path and size in bytes) and grep hits for the "
    "ticket's key words. Name where the work is. Answer with one JSON object and nothing else: "
    '{"files": [up to 12 repository paths from the index to read first, most important first], '
    '"facts": [up to 8 short facts about where the code is and how it fits, each one sentence], '
    '"test": "the command that most likely runs the tests for this change, or an empty string", '
    '"ranges": [up to 16 objects {"path": a path from the index, "start": first line, "end": last line}: the lines most likely to change], '
    '"changes": [up to 16 existing paths from the index the ticket changes], '
    '"creates": [up to 16 new files the ticket adds to this repository, which may be in folders that do not exist yet], '
    '"repos": [every repository the ticket needs changed, by name, this one only if it needs changes here]}. '
    "In files, ranges and changes name only paths that appear in the index; in creates name only paths that are not in it. Do not guess at code you have not seen; say where to look instead. "
    "Name another repository only when the ticket says that part of the work is in it."
)

_STOP = frozenset("""a an and are as at be but by can do does for from has have how if in into is it its make
may must new no not of on once one or our out should so than that the their them then there these this to
up use was we what when where which while who will with without you your ticket done file files add change
build test tests run runs line lines each only more less same also before after""".split())
_WORD = re.compile(r"`([^`\n]{3,60})`|\b([A-Za-z_][A-Za-z0-9_.\-/]{3,59})\b")
_LEADING_THINK = re.compile(r"\A\s*<think>.*?</think>\s*", re.S)


def keywords(title: str, body: str) -> list[str]:
    """Up to MAX_WORDS search words from the ticket: code spans first, then
    words shaped like code (snake_case, paths, dotted names), then the title's
    longer words."""
    found, seen = [], set()

    def take(word: str):
        word = word.strip().strip(".,:;()[]'\"")
        if len(word) < 4 or word.lower() in _STOP or word.lower() in seen or not re.fullmatch(r"[A-Za-z0-9_.\-/ ]{4,60}", word):
            return
        seen.add(word.lower())
        found.append(word)

    text = f"{title}\n{body}"
    for match in _WORD.finditer(text):
        if match.group(1):
            take(match.group(1))
    for match in _WORD.finditer(text):
        word = match.group(2) or ""
        if "_" in word or "/" in word or ("." in word.strip(".") and not word[0].isupper()):
            take(word)
    for word in re.findall(r"[A-Za-z][A-Za-z0-9_-]{5,}", title):
        take(word)
    return found[:MAX_WORDS]


def file_index(checkout: str) -> tuple[list[str], str]:
    """(every tracked path, the index text: `path size` lines, capped)."""
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=checkout, capture_output=True, timeout=60, check=True).stdout
    paths = [p for p in listed.decode("utf-8", "replace").split("\0") if p]
    lines, total = [], 0
    for path in paths[:MAX_INDEX_FILES]:
        try:
            size = os.path.getsize(os.path.join(checkout, path))
        except OSError:
            continue
        line = f"{path} {size}"
        if total + len(line) + 1 > MAX_INDEX_CHARS:
            lines.append(f"[... {len(paths) - len(lines)} more paths not listed]")
            break
        lines.append(line)
        total += len(line) + 1
    else:
        if len(paths) > MAX_INDEX_FILES:
            lines.append(f"[... {len(paths) - MAX_INDEX_FILES} more paths not listed]")
    return paths, "\n".join(lines)


def grep_hits(checkout: str, words: list[str]) -> str:
    """`path:line: text` for each word, capped per word and in all."""
    out = []
    for word in words:
        if len(out) >= MAX_HITS:
            break
        try:
            found = subprocess.run(["git", "grep", "-n", "-I", "-i", "-F", "--max-count=3", "-e", word, "--"], cwd=checkout,
                                   capture_output=True, timeout=30).stdout.decode("utf-8", "replace").splitlines()
        except (OSError, subprocess.SubprocessError):
            continue
        for line in found[:min(MAX_HITS_PER_WORD, MAX_HITS - len(out))]:
            out.append(line[:MAX_HIT_CHARS])
    return "\n".join(out)


def area_of(path: str) -> str:
    """A changed file's area: its folder ('.' at the top); '' for tests and
    docs, which go with any change and are not counted."""
    folder = os.path.dirname(path) or "."
    top = folder.split("/", 1)[0]
    return "" if top in UNCOUNTED_AREAS else folder


def line_count(checkout: str, path: str) -> int:
    """The file's number of lines; 0 when it is not a regular file inside
    the checkout (a symlink, a folder, a device or a pipe is never opened,
    nor anything a path leads to outside it), is larger than
    MAX_LINE_COUNT_BYTES, or cannot be read."""
    root = os.path.realpath(checkout)
    full = os.path.join(root, path)
    try:
        if os.path.commonpath([root, os.path.realpath(full)]) != root:
            return 0
        status = os.lstat(full)
        if not stat.S_ISREG(status.st_mode) or status.st_size > MAX_LINE_COUNT_BYTES:
            return 0
        handle = os.open(full, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(handle, "rb") as opened:
            if not stat.S_ISREG(os.fstat(opened.fileno()).st_mode):
                return 0
            data = opened.read(MAX_LINE_COUNT_BYTES + 1)
    except (OSError, ValueError):
        return 0
    if len(data) > MAX_LINE_COUNT_BYTES:
        return 0
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _shaped_paths(raw) -> list[str]:
    """Relative paths of the right shape, each once: no `..`, no empty part,
    and no `.` part past a leading `./`, so an alias such as
    `scripts/./work.py` can neither pass for a new file nor count as an
    area of its own."""
    out = []
    for path in raw if isinstance(raw, list) else []:
        path = path.strip() if isinstance(path, str) else ""
        path = path[2:] if path.startswith("./") else path
        parts = path.split("/")
        if _CHANGE_PATH.fullmatch(path) and ".." not in parts and "." not in parts and "" not in parts and path not in out:
            out.append(path)
    return out


def held_changes(raw, known: set) -> list[str]:
    """The existing paths the model says the ticket changes: in the index
    only. At most MAX_CHANGES. They count as areas whether or not a line
    range could be named for them."""
    return [path for path in _shaped_paths(raw) if path in known][:MAX_CHANGES]


def held_creates(raw, known: set) -> list[str]:
    """The new files the model says the ticket adds: not in the index, not
    an existing folder, and not under an existing file; a new folder is
    allowed (its folder is then a new area). At most MAX_CHANGES."""
    folders = {os.path.dirname(p) for p in known}
    folders |= {"/".join(f.split("/")[:n]) for f in list(folders) for n in range(1, f.count("/") + 1)}
    out = []
    for path in _shaped_paths(raw):
        parts = path.split("/")
        under_file = any("/".join(parts[:n]) in known for n in range(1, len(parts)))
        if path not in known and path not in folders and not under_file:
            out.append(path)
    return out[:MAX_CHANGES]


def held_ranges(raw, known: set, lines_of) -> list[dict]:
    """The model's ranges held to known paths and the files' real lengths:
    whole numbers, 1 <= start <= end, the end cut to the file's last line;
    a range past the end of its file, or of a file that cannot be read, is
    dropped. At most MAX_RANGES, each once."""
    out, seen = [], set()
    for row in raw if isinstance(raw, list) else []:
        if not isinstance(row, dict):
            continue
        path, start, end = row.get("path"), row.get("start"), row.get("end")
        path = path.strip() if isinstance(path, str) else ""
        path = path[2:] if path.startswith("./") else path
        if path not in known or any(isinstance(n, bool) or not isinstance(n, int) for n in (start, end)) or not 1 <= start <= end:
            continue
        total = lines_of(path)
        if total < start:
            continue
        held = {"path": path, "start": start, "end": min(end, total), "lines": total}
        if (path, start, held["end"]) not in seen:
            seen.add((path, start, held["end"]))
            out.append(held)
        if len(out) >= MAX_RANGES:
            break
    return out


def held_repos(raw, repo: str, repos, here: bool) -> list[str]:
    """The repositories the ticket needs changed: the model's that are
    among the business's known ones (`repos`; by name, any case, written as
    the registry writes it), each once. The checkout's own repository
    (`repo`) is one of them only when the model names it or `here` (it
    named ranges or changes in this checkout); never just for being the
    checkout. This one first when it is."""
    names = {str(n).lower(): str(n) for n in repos or ()}
    if repo:
        names.setdefault(repo.lower(), repo)
    out = [repo] if repo and here else []
    for name in raw if isinstance(raw, list) else []:
        if not isinstance(name, str):
            continue
        name = name.strip().rsplit("/", 1)[-1]
        if not _REPO_NAME.fullmatch(name) or name.lower() not in names:
            continue
        if names[name.lower()].lower() not in {n.lower() for n in out}:
            out.append(names[name.lower()])
    return out[:MAX_REPOS]


def parse(answer: str, known: set, checkout: str = "", repo: str = "", repos=()) -> dict | None:
    """The model's JSON, held to its shape: known paths only (at most
    MAX_FILES), clipped facts, a one-line test command; and the plan
   : its line ranges in known files within their lengths, the
    repositories it needs among the known ones, and the areas its ranges touch.
    None when nothing usable is left."""
    text = _LEADING_THINK.sub("", answer or "").strip()
    if text.startswith("```"):
        text = re.sub(r"\A```[a-z]*\s*|\s*```\s*\Z", "", text)
    try:
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    files = []
    for path in data.get("files") or []:
        path = path.strip() if isinstance(path, str) else ""
        path = path[2:] if path.startswith("./") else path
        if path in known and path not in files:
            files.append(path)
    facts = [prompts.one_line(f, MAX_FACT_CHARS) for f in (data.get("facts") or []) if isinstance(f, str) and f.strip()][:MAX_FACTS]
    test = prompts.one_line(data.get("test"), MAX_TEST_CHARS) if isinstance(data.get("test"), str) else ""
    ranges = held_ranges(data.get("ranges"), known, lambda path: line_count(checkout, path)) if checkout else []
    changes = held_changes(data.get("changes"), known)
    creates = held_creates(data.get("creates"), known)
    needed = held_repos(data.get("repos"), repo, repos, bool(ranges or changes or creates))
    if repo and needed and needed[0] != repo and any(n.lower() == repo.lower() for n in needed):
        needed = [repo] + [n for n in needed if n.lower() != repo.lower()]
    # Areas from every changed path, with or without a line range (a new file has none).
    areas = sorted({area_of(path) for path in [r["path"] for r in ranges] + changes + creates} - {""})
    # Where the work is stands on its own: it is kept even when no pointer could be offered.
    if not files and not facts and not ranges and not changes and not creates and not [n for n in needed if n.lower() != repo.lower()]:
        return None
    return {"files": files[:MAX_FILES], "facts": facts, "test": test, "ranges": ranges, "changes": changes, "creates": creates, "repos": needed, "areas": areas}


def ask(gateway_url: str, model: str, key: str, user_text: str, opener=urllib.request.urlopen) -> str:
    """One chat completion through the gateway; '' on any failure."""
    body = {"model": model, "temperature": 0, "max_tokens": 1200, "stream": False, "user": "scout",
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user_text}]}
    request = urllib.request.Request(f"{gateway_url}/v1/chat/completions", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with opener(request, timeout=TIMEOUT_SECONDS) as response:
            choice = json.loads(response.read(1024 * 1024))["choices"][0]
        answer = choice["message"]["content"]
        if not isinstance(answer, str) or choice.get("finish_reason") not in ("stop", None) or (len(key) >= 12 and key in answer):
            return ""
        return answer
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return ""


def brief(gateway_url: str, model: str, key: str, checkout: str, title: str, body: str, opener=urllib.request.urlopen,
          repo: str = "", repos=()) -> dict | None:
    """The scout's brief and plan for this checkout and ticket, or None.
    `repo`: this checkout's repository; `repos`: the business's known ones
    (projects.yml), the only others a plan may name."""
    if not (gateway_url and model and key):
        return None
    try:
        paths, index = file_index(checkout)
    except (OSError, subprocess.SubprocessError):
        return None
    words = keywords(title, body)
    user_text = (f"TICKET TITLE: {prompts.clip(title, 300)}\n\nTICKET TEXT:\n{prompts.clip(body, MAX_TICKET_CHARS)}\n\n"
                 f"REPOSITORY INDEX (path size):\n{index}\n\nGREP HITS for {', '.join(words) or 'nothing'}:\n{grep_hits(checkout, words)}\n")
    return parse(ask(gateway_url, model, key, user_text, opener), set(paths), checkout, repo, repos)


def section(found: dict, tag: str) -> str:
    """The "Where to start" section of the writer's prompt
    (prompts/scout-brief.md); the model's words inside a tagged block."""
    ranges = found.get("ranges") or []
    lines = [f"- `{path}`" for path in found["files"]]
    if ranges:
        lines += ["", "Lines most likely to change:"] + [pointer(r) for r in ranges]
    if len(found.get("areas") or []) > 1:
        lines += ["", "Folders the change likely touches: " + ", ".join(f"`{area}`" for area in found["areas"])]
    if found["facts"]:
        lines += ["", "Notes:"] + [f"- {fact}" for fact in found["facts"]]
    if found.get("repos") and (len(found["repos"]) > 1 or not found.get("areas")):
        lines += ["", f"Repositories that may need changes: {', '.join(found['repos'])}"]
    if found["test"]:
        lines += ["", f"Likely test command: {found['test']}"]
    return prompts.render(prompts.load_template("scout-brief.md"), {"BRIEF": prompts.block("SCOUT BRIEF", "\n".join(lines), tag)})


def pointer(span: dict) -> str:
    """One range as a `path:start-end` line; a big file says to read it by range."""
    big = f" (the file has {span['lines']} lines: read it by range, not whole)" if span.get("lines", 0) >= BIG_FILE_LINES else ""
    return f"- `{span['path']}:{span['start']}-{span['end']}`{big}"


def plan_text(ref: str, found: dict | None) -> str:
    """The plan as `scripts/scout.py plan` prints it for a lead."""
    if not found:
        return f"{ref}: the scout gave no plan (no answer, or nothing usable in it).\n"
    head = (f"{ref}: {len(found['repos'])} {'repository' if len(found['repos']) == 1 else 'repositories'}, "
            f"{len(found['areas'])} {'area' if len(found['areas']) == 1 else 'areas'}.")
    out = [head, "", "Ranges to change:"] + ([pointer(r)[2:].replace("`", "") for r in found["ranges"]] or ["(none named)"])
    out += ["", f"Repositories: {', '.join(found['repos']) or '(none named)'}", f"Areas: {', '.join(found['areas']) or '(none)'}"]
    if found["files"]:
        out += ["", "Files to read first:"] + found["files"]
    if found["test"]:
        out += ["", f"Likely test command: {found['test']}"]
    return "\n".join(out) + "\n"


def record(found: dict | None, text: str) -> dict:
    """What the run record keeps of it: used or not, its size."""
    return {"used": bool(found), "chars": len(text) if found else 0, "files": len(found["files"]) if found else 0}
