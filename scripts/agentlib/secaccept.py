"""The owner's "no" to a rotate card sticks (docs/security-ghost.md, "When
the owner declines").

The security ghost puts confirmed live credentials to the owner on one card
a scan, "Rotate N credentials" (agentlib/security.py `rotate_entry`). The
owner decided on 2026-12-07 that declining such a card accepts its
credentials as they are, for good, without anyone editing a file. So:

  1. The broker lists the items finished or cancelled in the last 30 days
     with their keys (`keep.closed`, broker.py `_keep`).
  2. The tick (`decide`, from keepplan.py) finds each cancelled one whose
     key is a security card the tick filed into the owner's lane (the
     Tracker ledger holds its text), reads the fingerprints the card names
     (`security.fingerprints_in`), and writes one line for it in the
     `Security accepted <yyyy-mm>` ledger (`comment`), once per card.
  3. The security job's prepare job reads every line of that ledger, as far
     back as MONTHS (`lines`, `accepted`), and hands the fingerprints on in
     its checked archive; the model and file jobs leave those findings out
     altogether (`security.apply_allowlist`): never filed, never counted.

A line:

    <!-- agent-security-accepted key=security/<16 hex> ref=ticket 12 run=<tick run> -->
    ```json
    {"fingerprints":["<commit>:<path>:<rule>:<line>", ...]}
    ```
    <one line for people>

Old cards, one finding each (filed before the grouped card, 2026-12-11):
the owner declined rotating them all on 2026-12-07 ("Why do we have to
rotate any keys?": unverified regex matches, mostly generic-api-key), and
no unverified finding reaches him since. `legacy` finds each one still
open in his lane or his intake, and the tick closes it as declined and
writes its line here, as if he had cancelled it (keepplan.py
`security_legacy`): never filed, counted or listed again.

Standard library only.
"""

from __future__ import annotations

import json
import re

from . import markers, prompts, security

__all__ = ["TITLE", "BODY", "MONTHS", "MAX_PER_TICK", "LEGACY_WORDS", "comment", "lines", "accepted", "decide", "legacy"]

TITLE = "Security accepted"
BODY = ("The security findings the owner accepted as they are, one comment per rotate card he declined or cancelled, written by the tick "
        "(docs/security-ghost.md, \"When the owner declines\"): the card's key and the gitleaks fingerprints it named. The security "
        "scan never files or counts these again. Written by the tick only. Do not edit.")
MONTHS = 120                    # read far back: a "no" does not expire
MAX_PER_TICK = 10
MAX_FINGERPRINTS = 60
_KEY = re.compile(r"security/[0-9a-f]{16}")
_REF = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
_LINE = re.compile(r"\A<!-- agent-security-accepted key=(security/[0-9a-f]{16}) ref=([A-Z0-9]{1,12}-[1-9][0-9]{0,8}) run=([0-9]{1,15}) -->\n"
                   r"```json\n(\{[^\n]{0,40000}\})\n```")
_EDIT_SLACK_SECONDS = 2
_GROUPED = re.compile(r"^Credential [0-9a-f]{16}:", re.M)
LEGACY_WORDS = ("Closed as declined: the owner decided on 2026-12-07 not to rotate the secret scan's one-finding cards, which reached him "
                "unchecked. Its finding is accepted as it is and never filed, counted or listed again. A finding a builder confirms "
                "as live still reaches him, on one card a scan.")


def _clean(fingerprints) -> list[str]:
    out = [str(f) for f in fingerprints or [] if isinstance(f, str) and security.FINGERPRINT_RE.fullmatch(f) and "-->" not in f and "`" not in f]
    return list(dict.fromkeys(out))[:MAX_FINGERPRINTS]


def comment(key: str, ref: str, run: int, fingerprints, note: str) -> str:
    found = _clean(fingerprints)
    if not _KEY.fullmatch(key or "") or not _REF.fullmatch(ref or "") or not found:
        raise ValueError("bad Security accepted ledger line")
    payload = json.dumps({"fingerprints": found}, ensure_ascii=True, separators=(",", ":")).replace("--", "-\\u002d")
    return f"<!-- agent-security-accepted key={key} ref={ref} run={int(run)} -->\n```json\n{payload}\n```\n{prompts.one_line(note, 300)}"


def _edited(entry: dict) -> bool:
    created, updated = entry.get("created_at"), entry.get("updated_at")
    if not updated or updated == created:
        return False
    try:
        return (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS
    except (TypeError, ValueError):
        return True


def lines(comments: list[dict], author: str) -> list[dict]:
    """Every well-formed line written by `author` and never edited, oldest
    first, each key once: {key, ref, run, fingerprints}."""
    out, seen = [], set()
    for entry in sorted(comments, key=lambda e: str(e.get("created_at") or "")):
        if (entry.get("user") or {}).get("login") != author or _edited(entry):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match or match.group(1) in seen:
            continue
        try:
            data = json.loads(match.group(4))
        except ValueError:
            continue
        found = _clean(data.get("fingerprints") if isinstance(data, dict) else None)
        if not found:
            continue
        seen.add(match.group(1))
        out.append({"key": match.group(1), "ref": match.group(2), "run": int(match.group(3)), "fingerprints": found})
    return out


def accepted(ledger_lines: list[dict]) -> list[str]:
    """Every fingerprint the owner accepted, once."""
    return list(dict.fromkeys(f for line in ledger_lines for f in line["fingerprints"]))


def decide(closed: list[dict], tracker_lines: list[dict], recorded: set) -> list[dict]:
    """The rotate cards the owner declined that are not written down yet:
    [{key, ref, fingerprints}], at most MAX_PER_TICK. `closed`: the
    broker's `keep.closed` rows ({ref, group, key}); `tracker_lines`: the
    Tracker ledger's lines ({key, item}); `recorded`: the keys already in
    the Security accepted ledger. Only a cancelled item, only one the tick
    filed with a security key into the owner's lane, only the fingerprints
    its own text names."""
    filed = {}
    for line in tracker_lines:
        made = line.get("item") or {}
        if _KEY.fullmatch(str(line.get("key") or "")) and "needs-owner" in (made.get("labels") or []):
            filed.setdefault(line["key"], made)
    out = []
    for row in closed:
        key = str(row.get("key") or "")
        if row.get("group") != "cancelled" or key in recorded or key not in filed or not _REF.fullmatch(str(row.get("ref") or "")):
            continue
        found = _clean(security.fingerprints_in(filed[key].get("text") or ""))
        if found and key not in {o["key"] for o in out}:
            out.append({"key": key, "ref": row["ref"], "fingerprints": found})
        if len(out) >= MAX_PER_TICK:
            break
    return out


def legacy(open_refs: dict, tracker_lines: list[dict], recorded: set) -> tuple[list[dict], list[dict]]:
    """(the old one-finding rotate cards still open, not written down yet:
    [{key, ref, fingerprints}], at most MAX_PER_TICK; those written down
    already that are still open: [{key, ref}], to be closed again).
    `open_refs`: {key: ref} of the system's items still open in the owner's
    lane or intake, as the broker lists them; `tracker_lines`: the Tracker
    ledger's lines ({key, item}); `recorded`: the keys already in the
    Security accepted ledger. Only a card the tick filed with a security key
    into the owner's lane, naming one finding (no grouped `Credential`
    lines), and only the fingerprints its own text names."""
    filed = {}
    for line in tracker_lines:
        made = line.get("item") or {}
        if _KEY.fullmatch(str(line.get("key") or "")) and "needs-owner" in (made.get("labels") or []):
            filed.setdefault(line["key"], made)
    new, again = [], []
    for key, ref in sorted((open_refs or {}).items(), key=lambda kv: str(kv[1])):
        made = filed.get(key)
        if made is None or not _REF.fullmatch(str(ref or "")) or _GROUPED.search(str(made.get("text") or "")):
            continue
        if key in recorded:
            again.append({"key": key, "ref": ref})
            continue
        found = _clean(security.fingerprints_in(made.get("text") or ""))
        if found and len(new) < MAX_PER_TICK:
            new.append({"key": key, "ref": ref, "fingerprints": found})
    return new, again[:MAX_PER_TICK]
