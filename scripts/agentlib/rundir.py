"""A scheduled model run's own folder, kept to its snapshot (docs/schedules.md,
"The run's folder").

On 2026-12-02 the Ideas scout's digest said its data folder held `.env`,
`.env.production` and `.npmrc` beside `_feeds.json`. Nothing like that was
there: the folder is unpacked fresh from the prepare job's archive on a
runner thrown away after the job, and the run made it up. This module makes
both halves of that checkable, and keeps a real one from ever reaching a
model:

- `listing`: the files in the folder, as the system lists them just before
  the model starts (names only), kept in the run's record;
- `refusal`: a folder holding a file shaped like a secret's (the broker's
  list, `SECRET_PATH_RE`, the same as broker/secretpaths.py), a symbolic
  link, or anything but plain files and folders: the model is not started;
- `deny_settings`: Claude Code settings that deny reading every path
  outside the folder (each sibling of the folder and of each folder above
  it, by name), and the runner's own registration files by name, whatever
  the CLI's own rule on reads outside its working directory is;
- `listed_note`: a digest's claim about local files ("Odd:", "could not
  reach", "not opened", the data folder) answered with the system's
  listing, so a file the run made up reads as made up;
- `clear_leftovers`: the empty files shaped like a secret's that a Claude
  run's own sandbox left behind it, taken away before the next run in the
  same folder (a wrap-up's next part). The CLI is a Bun program, and Bun
  reads `.env`, `.env.local` and `.env.{development,production,test}[.local]`
  from its working directory; with CLAUDE_CODE_SUBPROCESS_ENV_SCRUB the CLI
  runs its tools under bubblewrap, which masks those paths and, where none
  was, leaves an empty file behind as the mount point. On a wrap-up of
  2026-12-07 part 1 ran and parts 2 and 3 were refused for nine of them.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re

__all__ = ["SECRET_PATH_RE", "listing", "refusal", "clear_leftovers", "deny_settings", "write_deny_settings", "listed_note", "RUNNER_FILES", "MAX_LISTED"]

# The same list as broker/secretpaths.py (tests/test_rundir.py holds them equal):
# the model's job copies only scripts/, so it keeps its own copy here.
SECRET_PATH_RE = re.compile(
    r"(?i)(^|/)("
    r"\.env(\..*)?|\.envrc"
    r"|[^/]*\.(pem|key|p12|pfx|jks|keystore|kdbx|asc|gpg|tfstate|tfstate\.backup|tfvars)"
    r"|id_(rsa|dsa|ecdsa|ed25519)[^/]*"
    r"|\.npmrc|\.pypirc|\.netrc|\.git-credentials|\.dockercfg"
    r"|credentials[^/]*|secrets?\.[^/]*|kubeconfig[^/]*"
    r")$"
    r"|(^|/)(\.ssh|\.aws|\.gnupg|\.docker|\.kube)/"
)

MAX_LISTED = 500
MAX_NAME = 200
MAX_DENY = 400
# The GitHub runner's own files in its root (the folder above `_work`): its
# registration, its credentials and the environment it was started with.
RUNNER_FILES = (".runner", ".credentials", ".credentials_rsaparams", ".env", ".path", ".service", ".setup_info")
RUNNER_HOME = "/home/runner"


def secret_shaped(path: str) -> bool:
    """Is `path` (relative, `/`-separated) shaped like a secret's file? A
    file encrypted at rest with sops is not."""
    if ".sops." in path.rsplit("/", 1)[-1]:
        return False
    return bool(SECRET_PATH_RE.search(path))


def _walk(folder: str):
    """(relative path, kind) for everything under `folder`, links not
    followed: kind is `file`, `dir`, `link` or `other`."""
    for root, dirs, files in os.walk(folder, followlinks=False):
        for name in sorted(dirs) + sorted(files):
            full = os.path.join(root, name)
            rel = os.path.relpath(full, folder).replace(os.sep, "/")
            if os.path.islink(full):
                yield rel, "link"
            elif os.path.isdir(full):
                yield rel, "dir"
            elif os.path.isfile(full):
                yield rel, "file"
            else:
                yield rel, "other"


def listing(folder: str) -> list[str]:
    """The plain files under `folder`, relative, sorted, at most MAX_LISTED."""
    return sorted(rel[:MAX_NAME] for rel, kind in _walk(folder) if kind == "file")[:MAX_LISTED]


def refusal(folder: str) -> str:
    """Why no model may start in `folder`, or '': a file or folder shaped
    like a secret's, a symbolic link, or anything but plain files and
    folders. Names only, never contents."""
    secret, odd = [], []
    for rel, kind in _walk(folder):
        if kind in ("link", "other"):
            odd.append(rel)
        elif secret_shaped(rel + ("/" if kind == "dir" else "")):
            secret.append(rel)
    parts = []
    if secret:
        parts.append(f"{len(secret)} file(s) shaped like a secret's ({', '.join('`' + n[:80] + '`' for n in secret[:5])})")
    if odd:
        parts.append(f"{len(odd)} symbolic link(s) or special file(s) ({', '.join('`' + n[:80] + '`' for n in odd[:5])})")
    return ("the run's folder holds " + " and ".join(parts) + "; the model was not started") if parts else ""


def clear_leftovers(folder: str, before: list[str] | None) -> list[str]:
    """Remove what a model run left in `folder` that is an empty plain file
    shaped like a secret's and was not in `before` (`listing` just before
    the run started); the names removed. A file with anything in it, one
    that was there before, a link, or anything else is left exactly where it
    is, and `refusal` still stops the next run for it. With no listing
    (`before` None) nothing is removed."""
    if before is None:
        return []
    had = set(before)
    removed = []
    for rel, kind in list(_walk(folder)):
        if kind != "file" or rel in had or not secret_shaped(rel):
            continue
        full = os.path.join(folder, *rel.split("/"))
        try:
            if os.lstat(full).st_size == 0 and not os.path.islink(full):
                os.remove(full)
                removed.append(rel)
        except OSError:
            continue
    return removed


def _rule(path: str) -> list[str]:
    """Claude Code's deny rules for one absolute path and all below it
    (`//` starts a path at the filesystem's root)."""
    path = "/" + path.strip("/")
    return [f"Read(/{path})", f"Read(/{path}/**)"]


def deny_settings(folder: str, runner_root: str = "") -> dict:
    """Settings that deny reading anything but `folder`: every entry beside
    the folder, and beside each folder above it up to the root, by name;
    and the runner's own files (RUNNER_FILES) in `runner_root` and in the
    runner's usual home, whether or not they are there now."""
    folder = os.path.realpath(folder)
    deny: list[str] = []
    # The runner's own files first, then the nearest folders: a long listing far up never crowds them out.
    for root in dict.fromkeys(r for r in (runner_root, RUNNER_HOME) if r):
        for name in RUNNER_FILES:
            deny += _rule(os.path.join(root, name))
    child = folder
    parent = os.path.dirname(child)
    while True:
        try:
            names = sorted(os.listdir(parent))
        except OSError:
            names = []
        keep = os.path.basename(child)
        for name in names:
            if name != keep:
                deny += _rule(os.path.join(parent, name))
        if parent == child or parent == os.path.dirname(parent):
            break
        child, parent = parent, os.path.dirname(parent)
    return {"permissions": {"deny": list(dict.fromkeys(deny))[:MAX_DENY]}}


def write_deny_settings(folder: str, path: str, runner_root: str = "") -> str:
    """`deny_settings` written to `path` (outside `folder`); the path."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(deny_settings(folder, runner_root), handle)
    return path


def runner_root_of(runner_temp: str) -> str:
    """The runner's root, from RUNNER_TEMP (`<root>/_work/_temp`), or ''."""
    work = os.path.dirname(runner_temp.rstrip("/")) if runner_temp else ""
    return os.path.dirname(work) if os.path.basename(work) == "_work" else ""


# A line that speaks of the run's own files.
_LOCAL = re.compile(r"\b(data folder|the folder|your folder|snapshot|working directory|not opened|"
                    r"could ?n[o']t (reach|read|open|find)|cannot (reach|read|open|find)|unable to (reach|read|open))\b", re.I)
# The label of a section about what looked wrong ("Odd:"): its lines count as about the folder.
_ODD = re.compile(r"^\W*(odd|could not reach|unreachable)\b.*:\s*$", re.I)
_TICKED = re.compile(r"`([^`\s]{1,200})`")
_FILE_LIKE = re.compile(r"^(?!https?:)(?=.*[._/])[A-Za-z0-9_.@+/-]+$")


def listed_note(answer: str, listed: list[str] | None) -> str:
    """The digest's line under a claim about the run's own files: when a
    line of the answer that speaks of its folder names files in backticks,
    the system's listing (taken before the model started), and which of
    the named files were not in it. '' when no such line names one, or the
    run kept no listing."""
    if listed is None:
        return ""
    have = set(listed)
    bases = {name.rsplit("/", 1)[-1] for name in listed}
    named: list[str] = []
    in_odd = False
    for line in str(answer or "").splitlines():
        if _ODD.match(line):
            in_odd = True
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            in_odd = False
        if not in_odd and not _LOCAL.search(line):
            continue
        for token in _TICKED.findall(line):
            token = token.strip("./") if token.startswith("./") else token
            if _FILE_LIKE.match(token) and token not in named:
                named.append(token)
    if not named:
        return ""
    absent = [n for n in named if n not in have and n not in bases]
    shown = ", ".join(f"`{n}`" for n in listed[:30]) + (f" and {len(listed) - 30} more" if len(listed) > 30 else "")
    line = f"**The run's folder, as the system listed it before the model started:** {shown or 'nothing'}."
    if absent:
        line += (f" Named in this digest but not in it: {', '.join('`' + n + '`' for n in absent[:10])}. "
                 "What the digest says about them did not come from the folder.")
    return line + "\n\n"
