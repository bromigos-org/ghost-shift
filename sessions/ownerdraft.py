"""What an owner said yes to when VECTOR drafted a change to a job or to the goals, where the control repository lives on the lab's forge
(docs/security.md, "What an owner chose, on the lab's forge").

The broker opens the draft's pull request and keeps here what the file on its branch says (`keep`), under the lead's request, before the
lead asks the owner. The card is opened in the session `lead:<request>`, and shows every line that changes and where (`shown`), from the text kept here:
a forge's pull request is not one the lead can link to. Only an owner signed in as themselves answers it (`own_answer`). `said` puts the two
together for the merge lane: the text's hash, and whether an owner themselves said yes to that card, after the text was kept. It decides
nothing: the lane does (scripts/agentlib/approvals.py).
"""

from __future__ import annotations

import difflib
import hashlib
import re

__all__ = ["BRANCH_RE", "check_keep", "keep", "shown", "own_answer", "said"]

SCHEMA = 1
MOST_TEXT = 64 * 1024
MOST_SHOWN = 12000          # characters of a card; more, and it is a person's merge
MOST_LINES = 2000           # of a file that is compared: the store does it inside a transaction
AROUND = 2                  # unchanged lines shown on each side of a change
BRANCH_RE = re.compile(r"schedule-draft/([a-z0-9][a-z0-9-]{0,48})-([0-9a-f]{8})|goals-draft/([0-9a-f]{8})")
_REQUEST_RE = re.compile(r"[0-9a-f]{32}")
_BLOB_RE = re.compile(r"[0-9a-f]{40}")
_ANCHOR_RE = re.compile(r"lead:([0-9a-f]{32})")
_HEADING_RE = re.compile(r"#{1,6} ")
_HUNK_RE = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _path_of(branch: str, request: str) -> str | None:
    """The one file a draft's branch may change, or None for a branch that isn't this request's."""
    named = BRANCH_RE.fullmatch(branch)
    if named is None or (named.group(2) or named.group(3)) != request[:8]:
        return None
    return f"schedules/{named.group(1)}.md" if named.group(1) else "goals.md"


def check_keep(data) -> dict | None:
    """{"schema", "request", "branch", "number", "path", "was" (the blob the text was made from) and "before" (that blob's
    text), both null for a new file, "text"}, or None when off."""
    if not isinstance(data, dict) or set(data) != {"schema", "request", "branch", "number", "path", "was", "before", "text"} or data["schema"] != SCHEMA:
        return None
    if not isinstance(data["request"], str) or not _REQUEST_RE.fullmatch(data["request"]) or not isinstance(data["branch"], str) \
            or data["path"] != _path_of(data["branch"], data["request"]) or data["path"] is None:
        return None
    if type(data["number"]) is not int or not 1 <= data["number"] <= 999999999:
        return None
    if data["was"] is not None and not (isinstance(data["was"], str) and _BLOB_RE.fullmatch(data["was"])):
        return None
    if not _is_text(data["text"]) or not data["text"] or (data["was"] is None) != (data["before"] is None):
        return None
    if data["before"] is not None and (not _is_text(data["before"]) or _blob_of(data["before"]) != data["was"]):
        return None
    return {k: data[k] for k in ("request", "branch", "number", "path", "was", "before", "text")}


def _is_text(text) -> bool:
    return isinstance(text, str) and "\x00" not in text and len(text.encode("utf-8", "replace")) <= MOST_TEXT


def _blob_of(text: str) -> str:
    raw = text.encode("utf-8", "replace")
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()          # git's own name of it


def keep(conn, tenant_id: str, ask: dict) -> dict:
    """`kept` or `same`; `differs`: something else is kept for that request, and stays."""
    digest = hashlib.sha256(ask["text"].encode("utf-8")).hexdigest()
    row = conn.execute("INSERT INTO owner_draft (tenant_id, request, branch, number, path, was, before, text, sha256) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                       "ON CONFLICT DO NOTHING RETURNING request",
                       (tenant_id, ask["request"], ask["branch"], ask["number"], ask["path"], ask["was"], ask["before"], ask["text"], digest)).fetchone()
    if row is not None:
        return {"schema": SCHEMA, "result": "kept", "sha256": digest}
    held = conn.execute("SELECT branch, number, path, was, sha256 FROM owner_draft WHERE tenant_id = %s AND request = %s", (tenant_id, ask["request"])).fetchone()
    same = held == (ask["branch"], ask["number"], ask["path"], ask["was"], digest)
    return {"schema": SCHEMA, "result": "same" if same else "differs", "sha256": held[4] if held else ""}


def _place(lines: list, at: int) -> str:
    """Where in the file line `at` (from 0) stands: a job's settings, or the nearest heading above it."""
    settings = next((i for i, line in enumerate(lines) if i and line == "---"), 0) if lines[:1] == ["---"] else 0
    if settings and at <= settings:
        return "in the settings"
    above = next((line for line in reversed(lines[settings:at]) if _HEADING_RE.match(line)), None)
    return f"under \u201c{above.lstrip('#').strip()}\u201d" if above else "in the prompt" if settings else "at the top"


def _lines(before: str | None, text: str) -> tuple[str | None, str]:
    """(What changes, ""): each change with the lines around it and where in the file it is; a new file whole. (None, why) when the
    card can't show it as it is, and then no yes lands it."""
    if before is None:
        out = text
    else:
        old, new = before.split("\n"), text.split("\n")
        if max(len(old), len(new)) > MOST_LINES:
            return None, "is too long to compare on a card"
        parts = []
        for line in list(difflib.unified_diff(old, new, n=AROUND, lineterm=""))[2:]:       # past its two lines of file names
            hunk = _HUNK_RE.match(line)
            if hunk:
                # A count of 0 (nothing on that side) names the line before; else the first line shown.
                parts.append(("\n" if parts else "") + f"[{_place(new, int(hunk.group(1)) - (hunk.group(2) != '0'))}]")
            else:
                parts.append(f"{line[0]} {line[1:]}")
        out = "\n".join(parts)
    if len(out) > MOST_SHOWN:
        return None, "changes by more than a card can show"
    if not all(ch.isprintable() or ch in "\n\t" for ch in out):
        return None, "has characters that a card can't show as they are"
    return out, ""


def shown(conn, tenant_id: str, anchor: str | None) -> str | None:
    """What the card of the lead's in this session says of the kept draft, or None: no draft is kept for it."""
    named = _ANCHOR_RE.fullmatch(anchor or "")
    row = named and conn.execute("SELECT path, before, text FROM owner_draft WHERE tenant_id = %s AND request = %s", (tenant_id, named.group(1))).fetchone()
    if not row:
        return None
    path, before, text = row
    lines, why = _lines(before, text)
    if lines is None:
        return f"{path} {why}, so your yes alone does not land it: the merge on the forge is a person's."
    return f"{path}, {'the whole new file' if before is None else 'every line that changes (- is taken out, + is put in), with the lines around it'}:\n\n{lines}"


def own_answer(conn, tenant_id: str, anchor: str | None) -> bool:
    """Is this session's card about a kept draft? Then only an owner answers it, signed in as themselves."""
    named = _ANCHOR_RE.fullmatch(anchor or "")
    return bool(named) and conn.execute("SELECT 1 FROM owner_draft WHERE tenant_id = %s AND request = %s", (tenant_id, named.group(1))).fetchone() is not None


def said(conn, tenant_id: str, branch: str) -> dict | None:
    """The draft this branch holds and what an owner said to its card, or None: no such draft was kept. `yes`: an owner chose it on a card
    of the lead's that shows the lines (category `direction`) and was opened after the text was kept. `own_hand`: signed in as themselves, not VECTOR and not passed on for them:
    the store writes such an answer's event in their name, and only then (sessions.py `answer`). `newest`: no later draft of the same file. `whole`: the card showed every line as it is. `shown`: what the card
    said of a job, for the lane to hold beside the text."""
    row = conn.execute("SELECT d.request, d.number, d.path, d.was, d.sha256, d.kept_at, d.before, d.text, "
                       "NOT EXISTS (SELECT 1 FROM owner_draft l WHERE l.tenant_id = d.tenant_id AND l.path = d.path AND l.kept_seq > d.kept_seq) "
                       "FROM owner_draft d WHERE d.tenant_id = %s AND d.branch = %s", (tenant_id, branch)).fetchone()
    if row is None:
        return None
    request, number, path, was, digest, kept_at, before, text, newest = row
    cards = conn.execute("SELECT r.schedule, r.state, r.resolution, m.role, e.actor, r.category FROM request r JOIN session s ON s.tenant_id = r.tenant_id AND s.id = r.session_id "
                         "LEFT JOIN member m ON m.tenant_id = r.tenant_id AND m.sub = r.resolution->>'answered_by' "
                         "LEFT JOIN event e ON e.tenant_id = r.tenant_id AND e.session_id = r.session_id AND e.type = 'request.answered' "
                         "AND e.seq = (r.resolution->'event'->>'seq')::bigint AND e.payload->>'request_id' = r.id "
                         "WHERE r.tenant_id = %s AND s.anchor = %s AND r.source_adapter = 'lead' AND r.created_at >= %s ORDER BY r.created_at DESC LIMIT 2",
                         (tenant_id, f"lead:{request}", kept_at)).fetchall()
    out = {"id": request, "kind": "draft", "number": number, "path": path, "was": was, "sha256": digest, "newest": newest, "whole": _lines(before, text)[0] is not None,
           "state": "unasked", "yes": False, "owner": False, "own_hand": False, "shown": None}
    if len(cards) != 1:
        return out                      # none yet, or two: neither is known to be the one
    card, state, resolution, role, actor, category = cards[0]
    given = resolution if isinstance(resolution, dict) else {}
    shown = {k: card[k] for k in ("action", "id", "when", "tools", "may_file") if k in card} if isinstance(card, dict) else None
    return {**out, "shown": shown, "state": state, "yes": state == "answered" and category == "direction" and given.get("choice") == "yes" and given.get("option_kind") == "choose",
            "owner": given.get("role") == "owner" and role == "owner", "own_hand": bool(given) and "relayed_by" not in given and given.get("role") != "lead"
            and isinstance(actor, dict) and actor.get("kind") == "person" and "via" not in actor and actor.get("id") == str(given.get("answered_by"))[:80]}
