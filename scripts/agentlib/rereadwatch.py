"""Rereads after compaction: a replay-only stall signal (ticket 4082,
control#4401; scripts/reread_replay.py; docs/bench.md, "Rereads after
compaction").

The livelock study (arXiv 2612.29384) found that once a coding agent's
context is compacted it can reread the same files again and again without
getting anywhere. This signal looks for that in a recorded run: after a
compaction, REREADS reads in a row of a file (and range) the run had already
read, each bringing back exactly what the last read of that same file and
range brought, with no new tool result and no write in between. A read asked
before a compaction or a write whose result comes after it does not count.
The first time that holds is the run's flag.

It is a measure for replays and nothing else. It reads recorded CLI
messages (`see`), keeps counts, and says at which turn it would have
flagged. It holds no process, sends nothing, and nothing a live run imports
uses it (scripts/reread_replay.py checks that and says so in its report),
so it cannot stop or change a live run: a valid retry looks the same as a
stall, which is why it stays out of live runs. The live stop rules stay
agentlib/progresswatch.py's.

What it reads, in the CLIs' own shapes:

    compaction  Claude Code's stream-json `{"type": "system", "subtype":
                "compact_boundary", "compact_metadata": {...}}`
                (@anthropic-ai/claude-agent-sdk 0.3.355, sdk.d.ts
                `SDKCompactBoundaryMessage`, read 2026-12-22); a message whose
                `part` is OpenCode's `{"type": "compaction"}` part
                (@opencode-ai/sdk 1.19.6, types.gen.d.ts `CompactionPart`)
    read        Claude Code's `Read` tool (`file_path`); OpenCode's `read`
                tool (`filePath`)
    write       Claude Code's `Edit`, `MultiEdit`, `Write`, `NotebookEdit`;
                OpenCode's `edit`, `write`, `patch`, `multiedit`; Codex's
                `file_change` item
    turns and   as progresswatch.actions reads them, so a turn here is the
    results     same turn the live rule counts

Standard library only.
"""

from __future__ import annotations

from . import progresswatch

__all__ = ["REREADS", "RereadSignal", "events", "wrote"]

REREADS = 3    # rereads in a row after a compaction, with nothing new between them, before the flag

_READS = {"read": ("file_path", "filePath")}
_WRITES = {"edit", "multiedit", "write", "notebookedit", "patch", "apply_patch"}


def _compaction(message: dict) -> bool:
    if message.get("type") == "system" and message.get("subtype") == "compact_boundary":
        return True
    part = message.get("part")
    return isinstance(part, dict) and part.get("type") == "compaction"


def _tool_calls(message: dict) -> list:
    """(tool name lowered, input dict, call id) for each tool call the message makes."""
    out = []
    kind = message.get("type")
    if kind == "assistant" and isinstance(message.get("message"), dict):
        content = message["message"].get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                args = block.get("input") if isinstance(block.get("input"), dict) else {}
                out.append((str(block.get("name") or "").lower(), args, str(block.get("id") or "")))
    elif kind == "tool_use" and isinstance(message.get("part"), dict):
        part = message["part"]
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        if state.get("status") in ("completed", "error"):
            args = state.get("input") if isinstance(state.get("input"), dict) else {}
            out.append((str(part.get("tool") or "").lower(), args, str(part.get("callID") or part.get("id") or "")))
    elif kind == "item.completed" and isinstance(message.get("item"), dict) and message["item"].get("type") == "file_change":
        out.append(("apply_patch", {}, str(message["item"].get("id") or "")))
    return out


def wrote(message) -> bool:
    """Whether the message makes a write call (an edit, a new file, a patch)."""
    return isinstance(message, dict) and any(name in _WRITES for name, _args, _ident in _tool_calls(message))


def events(message) -> list:
    """What one recorded message says, in order: ("compact",), ("turn",
    key), ("read", path, call id), ("write", call id), ("result", digest,
    call id)."""
    if not isinstance(message, dict):
        return []
    if _compaction(message):
        return [("compact",)]
    calls = {ident: (name, args) for name, args, ident in _tool_calls(message)}
    unnamed = [(name, args) for name, args, ident in _tool_calls(message) if not ident]
    out: list = []
    for item in progresswatch.actions(message):
        if item[0] == "turn":
            out.append(("turn", item[1]))
        elif item[0] == "call":
            name, args = calls.get(item[2]) or (unnamed.pop(0) if unnamed else ("", {}))
            if name in _WRITES:
                out.append(("write", item[2]))
            elif name in _READS:
                path = next((args.get(key) for key in _READS[name] if isinstance(args.get(key), str) and args.get(key)), "")
                if path:
                    # The range read is part of what was read: a different slice of the same file is new material.
                    span = (args.get("offset"), args.get("limit"))
                    out.append(("read", path if span == (None, None) else f"{path}@{span[0]}:{span[1]}", item[2]))
        elif item[0] == "result":
            out.append(("result", item[1], item[2]))
    return out


class RereadSignal:
    """The signal over one recorded run (the module's docstring). `see` each
    message in order; `flag_turn` is the turn the first flag fell on, None
    when it never did."""

    def __init__(self, rereads: int = REREADS):
        self.rereads = max(1, int(rereads))
        self.compactions = 0
        self.turns = 0
        self.flag_turn: int | None = None
        self.flag_path = ""
        self.streak = 0
        self._turn_ids: set = set()
        self._results: set = set()
        self._last: dict = {}       # each read target's last result digest
        self._pending: dict = {}    # call id -> read target, for reads whose result has not come yet

    @property
    def flagged(self) -> bool:
        return self.flag_turn is not None

    def see(self, message) -> None:
        for event in events(message):
            kind = event[0]
            if kind == "compact":
                # A read asked before the compaction or a write is not part of what comes after it.
                self.compactions += 1
                self.streak = 0
                self._pending.clear()
            elif kind == "turn":
                if event[1] and event[1] in self._turn_ids:
                    continue
                if event[1]:
                    self._turn_ids.add(event[1])
                self.turns += 1
            elif kind == "write":
                self.streak = 0
                self._pending.clear()
            elif kind == "read":
                self._pending[event[2]] = event[1]
            elif kind == "result":
                digest, ident = event[1], event[2]
                target = self._pending.pop(ident, None)
                new = digest not in self._results
                self._results.add(digest)
                if target is None:
                    if new:
                        self.streak = 0
                    continue
                previous = self._last.get(target)
                self._last[target] = digest
                if new or previous != digest:
                    # New tool output, or this file or range now says something else than when it was last read.
                    self.streak = 0
                    continue
                if not self.compactions:
                    continue
                self.streak += 1
                if self.streak >= self.rereads and self.flag_turn is None:
                    self.flag_turn, self.flag_path = self.turns, target
