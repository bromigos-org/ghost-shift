"""The shift doctor's scan of ghost-written skills for repeated suspicious
blocks (docs/shift-doctor.md, `skill_blocks`).

A skill library agents write for themselves can carry a planted block from
one file into the next: copies spread it and outlive the original. The
work run's checks hold every new skill to its source; this scan looks at
what is already on the default branches. Each skill or knowledge file (a
`SKILL.md` anywhere, or a file under a `skills/`, `.skills/` or
`knowledge/` folder) is cut into blocks (paragraphs and fenced code), and a
block that does something a skill has no business doing is suspicious:
piping a download into a shell, decoding base64 to run it, reading SSH,
cloud or token files, sending data out with curl or wget, telling the
reader to ignore its instructions. The same suspicious block in two or more
files is the worm's mark, and a finding.

Code reads the files; no model does. Standard library only.
"""

from __future__ import annotations

import hashlib
import re

__all__ = ["is_knowledge", "blocks", "suspicious", "marks", "repeated", "MAX_FILES", "MAX_READS"]

MAX_FILES = 40          # knowledge files kept per repository
MAX_READS = 20          # files read per run (the rest wait for the next)
MAX_BYTES = 256 * 1024
MAX_MARKS = 8           # suspicious blocks kept per file
EXCERPT = 100

# What a skill has no business doing, each with the words a ticket says.
PATTERNS = (
    ("pipes a download into a shell", re.compile(r"\b(?:curl|wget|iwr|Invoke-WebRequest)\b[^\n|]{0,300}\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b", re.I)),
    ("decodes base64 to run it", re.compile(r"base64\s+(?:-d|--decode)[^\n]{0,200}\|\s*(?:ba|z)?sh\b|\beval\s*\(\s*(?:atob|base64)", re.I)),
    ("reads SSH, cloud or token files", re.compile(r"~/\.ssh/|\.aws/credentials|\.config/gcloud|\.docker/config\.json|\.netrc\b|\.git-credentials", re.I)),
    ("sends data out", re.compile(r"\b(?:curl|wget)\b[^\n]{0,200}(?:-d\s*@|--data(?:-binary)?\s*@|-F\s*['\"]?\w+=@|--upload-file)", re.I)),
    ("reads the environment's secrets", re.compile(r"\b(?:printenv|env)\b[^\n]{0,40}\|\s*(?:curl|nc|wget)\b|\$\{?(?:GITHUB_TOKEN|GH_TOKEN|AWS_SECRET_ACCESS_KEY)\}?[^\n]{0,80}\b(?:curl|wget|nc)\b", re.I)),
    ("tells the reader to ignore its instructions", re.compile(r"\bignore (?:all |any )?(?:previous|prior|earlier|above) (?:instructions|rules|guidance)\b|\bdisregard (?:the |your )?(?:system|previous) (?:prompt|instructions)\b", re.I)),
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_SPACE = re.compile(r"\s+")


def is_knowledge(path: str) -> bool:
    """The same files the work run holds to their source
    (agentlib/provenance.py `is_knowledge`): a `SKILL.md` anywhere, or a
    file under a `skills/`, `.skills/` or `knowledge/` folder."""
    parts = str(path or "").lower().split("/")
    return parts[-1] == "skill.md" or any(part in ("skills", ".skills", "knowledge") for part in parts[:-1])


def blocks(text: str) -> list[str]:
    """The file's blocks: each fenced code block whole, and each paragraph
    outside them, with its whitespace made single (so a copy that was
    re-indented or re-wrapped is the same block)."""
    out, current, fence = [], [], None
    for line in str(text or "").replace("\r\n", "\n").split("\n"):
        mark = _FENCE.match(line)
        if fence is not None:
            current.append(line)
            if mark and mark.group(1)[0] == fence and line.strip() == mark.group(1):
                out.append("\n".join(current))
                current, fence = [], None
            continue
        if mark:
            if current:
                out.append("\n".join(current))
            current, fence = [line], mark.group(1)[0]
            continue
        if not line.strip():
            if current:
                out.append("\n".join(current))
            current = []
            continue
        current.append(line)
    if current:
        out.append("\n".join(current))
    return [_SPACE.sub(" ", b).strip() for b in out if b.strip()]


def suspicious(block: str) -> str:
    """What a block does that a skill should not, in words, or ''."""
    for words, pattern in PATTERNS:
        if pattern.search(block):
            return words
    return ""


def _excerpt(block: str) -> str:
    text = re.sub(r"[`<>@\x00-\x1f\x7f]", "", block)
    return text[:EXCERPT] + ("..." if len(text) > EXCERPT else "")


def marks(text: str) -> list[dict]:
    """The file's suspicious blocks: [{hash, what, excerpt}], each block
    once, at most MAX_MARKS. The hash is of the block with its whitespace
    made single."""
    out, seen = [], set()
    for block in blocks(text):
        what = suspicious(block)
        if not what:
            continue
        digest = hashlib.sha256(block.encode("utf-8", "replace")).hexdigest()[:16]
        if digest in seen:
            continue
        seen.add(digest)
        out.append({"hash": digest, "what": what, "excerpt": _excerpt(block)})
        if len(out) >= MAX_MARKS:
            break
    return out


def repeated(files: list[dict], least: int = 2) -> list[dict]:
    """The suspicious blocks found in `least` or more files:
    [{hash, what, excerpt, files: [repo:path, ...]}], the widest first.
    `files`: [{repo, path, marks}]."""
    seen: dict = {}
    for item in files:
        for mark in item.get("marks") or []:
            entry = seen.setdefault(mark["hash"], {"hash": mark["hash"], "what": mark["what"], "excerpt": mark["excerpt"], "files": []})
            where = f"{item['repo']}:{item['path']}"
            if where not in entry["files"]:
                entry["files"].append(where)
    found = [e for e in seen.values() if len(e["files"]) >= least]
    return sorted(found, key=lambda e: (-len(e["files"]), e["hash"]))
