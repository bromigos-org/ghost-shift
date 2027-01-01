"""Citations: a digest's claims, checked against what the run read
(docs/schedules.md, "Citations").

A schedule with `citations: true` asks the model to end every claim line
with `[src: <url or id>]`, naming something in the snapshot it was given.
The model's answer is untrusted text, so the file job checks every line
here, deterministically, against the sources it collects itself from the
prepare job's archive (opened only after its hash matched):

  * a claim line with at least one `[src: ...]`, every one of which names a
    source of the snapshot, is cited;
  * any other claim line (no citation, or one the snapshot does not have: a
    made-up URL, an issue number that is not there) gets "Unverified: "
    written in front of its text;
  * the counts go at the top of the digest.

What is a claim line: a list item, a table body row, or a line of a
paragraph. Not one: a blank line, a heading, a rule, a table's header and
separator rows, anything in a fenced block, a short label that ends in a
colon (`Decisions needed:`), a short line that is all emphasis (a section
label like `**Hyprland ecosystem**`), a line whose text starts with one of
`EXEMPT_PREFIXES` (the run's own "Could not reach:" and "Odd:" lines, a
"Suggestion:", one already marked "Unverified:"), and the list items right
under a "Could not reach:" or "Odd:" label (the run saying what it could
not read is not a claim about the world).

What is a source: every `https://` address in the snapshot's files; each
issue and pull request as `<repo>#<number>` (and `<org>/<repo>#<number>`);
each tracker item's reference (`ACME-12`) and address; and the snapshot's
own file names (`index.md`, `<repo>.json`, `_control.json`, ...), for a
claim about what the snapshot does or does not hold.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re

__all__ = ["collect_sources", "check", "extract_sources", "normal_url", "EXEMPT_PREFIXES", "MARK"]

MARK = "Unverified: "
EXEMPT_PREFIXES = ("could not reach", "odd:", "unverified:", "suggestion:")
MAX_FILES = 400
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_SOURCES = 200000
MAX_LABEL_WORDS = 6

_URL = re.compile(r"https://[^\s\"'<>()\[\]`]{1,800}")
_SRC = re.compile(r"\[src:\s*([^\]\n]{1,900})\]", re.I)
_REF = re.compile(r"[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_LINE_NUMBER = re.compile(r"^(L[0-9]{4,6}) \|", re.M)
_LINE_RANGE = re.compile(r"(L[0-9]{4,6})-(L[0-9]{4,6})")
_LIST = re.compile(r"^(\s*(?:[-*+]|[0-9]{1,3}[.)])\s+)(.*)$")
_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_NUMBER_KEYS = ("open_issues", "open_pull_requests", "agent_pull_request_details", "digests_last_8_days", "digests_last_15_days")


def _normal_url(url: str) -> str:
    """An address without trailing punctuation, fragment or slash: a
    citation of `.../issues/7#issuecomment-1` or `.../issues/7/` names the
    issue the snapshot has."""
    return url.strip().rstrip(".,;:").split("#", 1)[0].rstrip("/")


normal_url = _normal_url


def extract_sources(text) -> list:
    """Every `https://` link in `text` (a model's answer, a page), in the form
    `normal_url` gives, each once, in the order it first appears: the same
    form `collect_sources` gathers and `check` matches. Not text: none."""
    out: list = []
    if not isinstance(text, str):
        return out
    seen: set = set()
    for match in _URL.finditer(text):
        url = _normal_url(match.group(0))
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _walk(value, out: set, depth: int = 0) -> None:
    if depth > 12 or len(out) >= MAX_SOURCES:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("ref", "identifier") and isinstance(item, str) and _REF.fullmatch(item):
                out.add(item)
            _walk(item, out, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _walk(item, out, depth + 1)
    elif isinstance(value, str):
        for match in _URL.finditer(value):
            out.add(_normal_url(match.group(0)))


def collect_sources(data_dir: str, org: str = "", control_repo: str = "") -> set:
    """Every source a citation may name, from the snapshot's files in
    `data_dir` (the prepare job's archive, verified). A file that will not
    parse adds its name only."""
    out: set = set()
    try:
        names = sorted(os.listdir(data_dir))[:MAX_FILES]
    except OSError:
        return out
    for name in names:
        path = os.path.join(data_dir, name)
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        out.add(name)
        if os.path.getsize(path) > MAX_FILE_BYTES:
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError):
            continue
        if name == "_meeting.md":
            # A call's record (agentlib/meetingread.py): each numbered line is a
            # source, cited as `L0012` (a range `L0012-L0015` is checked by its ends).
            out.update(match.group(1) for match in _LINE_NUMBER.finditer(text))
        if not name.endswith(".json"):
            for match in _URL.finditer(text):
                out.add(_normal_url(match.group(0)))
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        _walk(data, out)
        repo = data.get("repository") if isinstance(data, dict) and isinstance(data.get("repository"), str) else ""
        if name == "_control.json" and control_repo:
            repo = control_repo
        if repo and isinstance(data, dict):
            keys = [k for k in data if k in _NUMBER_KEYS or k.startswith("closed_in_last_")]
            for key in keys:
                for item in data.get(key) or []:
                    number = item.get("number") if isinstance(item, dict) else None
                    if isinstance(number, int) and not isinstance(number, bool) and number > 0:
                        out.add(f"{repo}#{number}")
                        if org:
                            out.add(f"{org}/{repo}#{number}")
    return out


def _known(citation: str, sources: set) -> bool:
    citation = citation.strip().strip("<>`").strip()
    if not citation:
        return False
    if citation.lower().startswith("https://"):
        return _normal_url(citation) in sources
    ranged = _LINE_RANGE.fullmatch(citation)
    if ranged:
        return ranged.group(1) in sources and ranged.group(2) in sources and ranged.group(1) <= ranged.group(2)
    return citation in sources


def _cited(text: str, sources: set) -> bool:
    found = _SRC.findall(text)
    if not found:
        return False
    for group in found:
        parts = [part for part in re.split(r"[,;]\s*|\s+", group.strip()) if part]
        if not parts or not all(_known(part, sources) for part in parts):
            return False
    return True


_EMPHASIS = re.compile(r"^(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1$")
# Labels whose list items are the run's own report, not claims.
_REPORT_LABELS = ("could not reach", "odd:")


def _exempt(text: str) -> bool:
    plain = text.strip().lstrip("*_").strip().lower()
    if plain.startswith(EXEMPT_PREFIXES):
        return True
    # A short label that ends in a colon: `Decisions needed:`.
    bare = text.strip().strip("*_ ").strip()
    if bare.endswith(":") and len(bare.split()) <= MAX_LABEL_WORDS and "[src:" not in bare.lower():
        return True
    # A short line that is all emphasis: `**Hyprland ecosystem**`.
    whole = _EMPHASIS.match(text.strip())
    return bool(whole) and len(whole.group(2).split()) <= MAX_LABEL_WORDS and "[src:" not in text.lower() and not whole.group(2).rstrip().endswith(".")


def _report_label(text: str) -> bool:
    """`Could not reach:` or `Odd:` standing alone, its list below it."""
    plain = text.strip().strip("*_ ").strip().lower()
    return plain.startswith(_REPORT_LABELS) and plain.endswith(":")


def check(digest: str, sources: set) -> tuple[str, dict]:
    """The digest with every claim line that is not cited by the snapshot
    marked "Unverified: ", and the counts at the top. Returns (digest,
    {"claims", "cited", "marked"})."""
    lines = digest.replace("\r\n", "\n").split("\n")
    out = []
    fenced = False
    report = False   # inside the list under a "Could not reach:" label
    claims = cited = marked = 0
    for index, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            out.append(line)
            continue
        stripped = line.strip()
        if fenced or not stripped or stripped.startswith("#") or _RULE.match(line):
            # A heading `## Could not reach:` opens a report list too; any
            # other heading, a rule or a blank line ends one.
            report = stripped.startswith("#") and _report_label(stripped.lstrip("#"))
            out.append(line)
            continue
        if report and _LIST.match(line):
            out.append(line)
            continue
        report = _report_label(line)
        if report:
            out.append(line)
            continue
        if stripped.startswith("|"):
            following = lines[index + 1] if index + 1 < len(lines) else ""
            if _TABLE_SEPARATOR.match(line) or (_TABLE_SEPARATOR.match(following) and following.strip().startswith("|")):
                out.append(line)
                continue
            cells = line.split("|")
            first = next((n for n, cell in enumerate(cells) if cell.strip()), None)
            if first is None or _exempt(cells[first]):
                out.append(line)
                continue
            claims += 1
            if _cited(line, sources):
                cited += 1
                out.append(line)
                continue
            marked += 1
            cell = cells[first]
            lead = cell[:len(cell) - len(cell.lstrip())]
            cells[first] = f"{lead}{MARK}{cell.lstrip()}"
            out.append("|".join(cells))
            continue
        match = _LIST.match(line)
        prefix, text = (match.group(1), match.group(2)) if match else (line[:len(line) - len(line.lstrip())], line.lstrip())
        if stripped.startswith(">"):
            quote = re.match(r"^(\s*(?:>\s*)+)(.*)$", line)
            prefix, text = quote.group(1), quote.group(2)
            if not text.strip():
                out.append(line)
                continue
        if _exempt(text):
            out.append(line)
            continue
        claims += 1
        if _cited(text, sources):
            cited += 1
            out.append(line)
            continue
        marked += 1
        out.append(f"{prefix}{MARK}{text}")
    counts = {"claims": claims, "cited": cited, "marked": marked}
    head = (f"**Sources:** {cited} of {claims} claim line(s) cite what this run read; {marked} marked \"Unverified\" "
            "(no source, or one the snapshot does not have).")
    return head + "\n\n" + "\n".join(out), counts
