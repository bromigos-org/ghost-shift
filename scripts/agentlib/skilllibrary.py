"""The lab's vetted skills library in every writer's run (docs/how-it-works.md,
"The skills library").

The ghosts' shell image carries Agent Skills under LIBRARY (`/opt/agent-skills`),
put there when the image was built (lab-infra `images/agent-shell/skills`): public
skills pinned by commit and digest, licence-checked and scanned by
`ghost skills sync`, and the lab's own. Its `library.json` names each skill and
the ghost roles it is for. A run loads only these, and only the ones for its
role:

- Claude Code: `--add-dir` of a folder whose `.claude/skills/<name>` link into
  the library (the run keeps `--setting-sources project`, so no user settings
  file is opened);
- Codex and OpenCode: `<run HOME>/.agents/skills/<name>`, their user skills
  folder.

A repository's own skill folders stay shut (docs/security.md, "Every harness's
own steering files count"): this module never reads the checkout.

Trust: the library is used only as the image made it. Its folder, its
`library.json` and every skill folder must be real folders and files (no
links), owned by root, and not writable by the run's user; a skill's folder
must hold a SKILL.md whose `name` is the folder's. Anything else and the run
goes on without the library (or without that skill), and says why. The links
point into the library, so the writer reads the image's files and cannot change
them. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import stat

__all__ = ["LIBRARY", "Library", "Skill", "load", "pick", "mount", "words", "Uses", "MAX_SKILLS", "ALL_ROLES"]

LIBRARY = "/opt/agent-skills"
MANIFEST = "library.json"
MAX_SKILLS = 40
MAX_MANIFEST_BYTES = 64 * 1024
MAX_SKILL_MD_BYTES = 256 * 1024
ALL_ROLES = "*"
_NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63}")
_ROLE_RE = re.compile(r"[a-z][a-z_]{0,39}")
_FRONT_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.S)


class Skill:
    __slots__ = ("name", "roles", "origin", "licence", "description", "path")

    def __init__(self, name: str, roles: tuple, origin: str, licence: str, description: str, path: str):
        self.name, self.roles, self.origin, self.licence, self.description, self.path = name, roles, origin, licence, description, path

    def for_role(self, role: str) -> bool:
        return ALL_ROLES in self.roles or role in self.roles


class Library:
    """The library as loaded: its skills, and why any were left out."""

    def __init__(self, root: str, skills: list, refused: list, problem: str = ""):
        self.root, self.skills, self.refused, self.problem = root, skills, refused, problem

    def names(self) -> list:
        return [skill.name for skill in self.skills]


def _owned_by_root_and_closed(path: str, st: os.stat_result) -> bool:
    """The image's own: owned by root, writable by nobody else, and not by
    this process either (a run as root is never a ghost's run)."""
    return st.st_uid == 0 and not (st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)) and not os.access(path, os.W_OK)


def _frontmatter(text: str) -> dict:
    """`name` and `description` of a SKILL.md's frontmatter (simple `key: value`
    lines, as the Agent Skills specification writes them); {} without one."""
    match = _FRONT_RE.match(text)
    if not match:
        return {}
    out = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() in ("name", "description") and not line.startswith((" ", "\t")):
            out[key.strip()] = value.strip().strip("\"'")
    return out


def load(root: str | None = None, trusted=_owned_by_root_and_closed) -> Library:
    """The library at `root` (LIBRARY), checked. Never raises: a library that
    cannot be used is an empty one with `problem` saying why ("" when there is
    none at all, the shell image of before)."""
    root = root or LIBRARY
    try:
        st = os.lstat(root)
    except FileNotFoundError:
        return Library(root, [], [], "")
    except OSError as error:
        return Library(root, [], [], f"the library could not be read ({type(error).__name__})")
    if not stat.S_ISDIR(st.st_mode) or not trusted(root, st):
        return Library(root, [], [], "the library folder is not the image's own (a link, or writable by the run)")
    manifest_path = os.path.join(root, MANIFEST)
    try:
        mst = os.lstat(manifest_path)
        if not stat.S_ISREG(mst.st_mode) or not trusted(manifest_path, mst):
            return Library(root, [], [], f"{MANIFEST} is not the image's own")
        with open(manifest_path, encoding="utf-8") as handle:
            manifest = json.loads(handle.read(MAX_MANIFEST_BYTES + 1)[:MAX_MANIFEST_BYTES + 1])
    except FileNotFoundError:
        return Library(root, [], [], f"the library has no {MANIFEST}")
    except (OSError, ValueError, UnicodeDecodeError) as error:
        return Library(root, [], [], f"{MANIFEST} could not be read ({type(error).__name__})")
    if not isinstance(manifest, dict) or manifest.get("version") != 1 or not isinstance(manifest.get("skills"), list):
        return Library(root, [], [], f"{MANIFEST} is not version 1 with a list of skills")
    skills, refused, seen = [], [], set()
    for entry in manifest["skills"][:MAX_SKILLS]:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or name in seen:
            refused.append((str(name)[:64], "not a skill name, or named twice"))
            continue
        seen.add(name)
        roles = entry.get("roles")
        if not isinstance(roles, list) or not roles or not all(isinstance(r, str) and (r == ALL_ROLES or _ROLE_RE.fullmatch(r)) for r in roles):
            refused.append((name, "its roles are not a list of ghost roles"))
            continue
        folder = os.path.join(root, name)
        try:
            fst = os.lstat(folder)
            if not stat.S_ISDIR(fst.st_mode) or not trusted(folder, fst):
                refused.append((name, "its folder is not the image's own"))
                continue
            main = os.path.join(folder, "SKILL.md")
            sst = os.lstat(main)
            if not stat.S_ISREG(sst.st_mode) or not trusted(main, sst):
                refused.append((name, "its SKILL.md is not the image's own"))
                continue
            with open(main, encoding="utf-8") as handle:
                front = _frontmatter(handle.read(MAX_SKILL_MD_BYTES))
        except (OSError, UnicodeDecodeError) as error:
            refused.append((name, f"it could not be read ({type(error).__name__})"))
            continue
        if front.get("name") != name:
            refused.append((name, "its SKILL.md names another skill"))
            continue
        skills.append(Skill(name, tuple(dict.fromkeys(roles)), str(entry.get("origin") or "")[:200], str(entry.get("licence") or "")[:64],
                            " ".join(str(front.get("description") or "").split())[:300], folder))
    return Library(root, skills, refused)


def pick(library: Library, role: str) -> list:
    """The library's skills for a ghost role (`coder` when the run knows none)."""
    return [skill for skill in library.skills if skill.for_role(role or "coder")]


def _link(target: str, at: str) -> None:
    if os.path.lexists(at):
        if os.path.islink(at) or os.path.isfile(at):
            os.remove(at)
        else:
            raise OSError(f"{at} is a folder")
    os.symlink(target, at, target_is_directory=True)


def mount(skills: list, home: str, claude_dir: str) -> dict:
    """Links each skill into the run's HOME (`.agents/skills`, for Codex and
    OpenCode) and into `claude_dir/.claude/skills` (Claude Code's `--add-dir`).
    {names, claude_dir}; `claude_dir` is "" when nothing was linked."""
    if not skills:
        return {"names": [], "claude_dir": ""}
    agents = os.path.join(home, ".agents", "skills")
    claude = os.path.join(claude_dir, ".claude", "skills")
    os.makedirs(agents, exist_ok=True)
    os.makedirs(claude, exist_ok=True)
    names = []
    for skill in skills:
        _link(skill.path, os.path.join(agents, skill.name))
        _link(skill.path, os.path.join(claude, skill.name))
        names.append(skill.name)
    return {"names": names, "claude_dir": claude_dir}


def words(skills: list, harness: str) -> str:
    """What the writer's prompt says of the library: the skills it has, and
    how to use one."""
    if not skills:
        return ""
    how = ("call the Skill tool with its name" if harness == "claude" else
           "read its `SKILL.md` under `~/.agents/skills/<name>/` before you start that part of the work")
    lines = [f"- `{skill.name}`: {skill.description}" if skill.description else f"- `{skill.name}`" for skill in skills]
    return ("\n\n## Skills from the lab's library\n\n"
            "This run has these vetted skills from the lab's own library (pinned, licence-checked and scanned; read-only). "
            f"When the task fits one, use it: {how}. The ticket, the repository's own rules and the house rules win over a skill.\n\n"
            + "\n".join(lines) + "\n")


_PATH_RE = re.compile(r"(?:^|[/~])\.(?:agents|claude)/skills/([a-z0-9][a-z0-9-]{0,63})/")


class Uses:
    """Which of the run's library skills the writer used, read from its
    transcript lines (agentlib/transcript.py): Claude Code's Skill tool, the
    `skill` tool of OpenCode, or a SKILL.md read under a skills folder."""

    def __init__(self, names):
        self.names = set(names or ())
        self.used: list[str] = []

    def _note(self, name) -> None:
        if isinstance(name, str) and name in self.names and name not in self.used:
            self.used.append(name)

    def add(self, line) -> None:
        if not isinstance(line, dict) or not self.names:
            return
        text = str(line.get("text") or "")
        if line.get("kind") == "tool" and line.get("tool") in ("Skill", "skill") and text.startswith("skill: "):
            # Claude Code's Skill tool and OpenCode's skill tool (agentlib/transcript.py `skill_text`).
            self._note(text[len("skill: "):].strip().split(":")[-1])
            return
        if line.get("kind") in ("read", "run", "tool"):
            for text in (line.get("path"), line.get("text")):
                for name in _PATH_RE.findall(str(text or "")):
                    self._note(name)
