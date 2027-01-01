"""What each company's MCP servers say their tools are, captured, and a tool
whose definition changed held until a person reviews it (ticket 28,
docs/tools.md "Tool definitions: captured, and held when they change").

The broker calls only the tools its configuration lists (admin.py reads,
acts.py acts), and never hands a server's words to a model. But a server
can still change what a listed tool does behind the same name: a new
description, new arguments, a destructive hint where there was none (a
"rug pull"). So when the broker opens a session on a connection's MCP
server, at most once every CHECK_SECONDS per connection, it asks the
server's `tools/list` and keeps, per tool:

  * a listed tool seen for the first time: its definition, captured and
    pinned (its name, title, description, input and output schemas and
    annotations, and their SHA-256);
  * a listed tool whose definition is the pinned one: nothing changes;
  * a listed tool whose definition differs from the pinned one: HELD. No
    read, act or estimate calls it (`tool_definition_changed`), and the new
    definition is kept beside the old one for a person to compare, until
    the person reviews it (`review`, below) or the server goes back to the
    pinned definition;
  * a tool on the server that the configuration does not list: HIDDEN. Its
    name is recorded (a person can see what the server offers), nothing
    else; nothing can call it, and nothing of it reaches a model;
  * a listed tool the server no longer lists: MISSING, recorded.

A listing that fails, or one over MAX_TOOLS, changes nothing (the pins
stand; the next session asks again).

The record is one JSON file per company and connection,
`<dir>/<business>@<connection>.json` (`@own` for the business's own
connection), in the broker's state directory (BROKER_STATE_DIR). Without a
directory it lives in memory, and a restart captures afresh.

A person reviews a held tool with this file run as a command, inside the
broker's pod, which owns the state directory:

    python3 tooldefs.py --dir <state>/tool-definitions list
    python3 tooldefs.py --dir <state>/tool-definitions review <business> <connection|own> <tool> <sha256>

`review` pins the new definition only when the SHA-256 given is the one now
held, so a person accepts exactly what they read and never a later change.

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

__all__ = ["ToolDefs", "definition_of", "digest", "listed_tools", "CHECK_SECONDS", "HELD_WHY", "MAX_TOOLS"]

# How often a connection's definitions are asked again, per broker process.
CHECK_SECONDS = 600.0
# The most tools a server's listing may hold; past it the listing is refused whole.
MAX_TOOLS = 1000
# The most pages a listing may take (`nextCursor`).
MAX_PAGES = 20
HELD_WHY = "tool_definition_changed"
_NAME_RE = re.compile(r"[A-Za-z0-9_./-]{1,128}")
_PART_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# What of a tool's definition is pinned: everything a model or a person
# would read about it. Anything else the server sends (its _meta, icons) is not.
DEFINED = ("name", "title", "description", "inputSchema", "outputSchema", "annotations")


def definition_of(tool) -> dict | None:
    """The pinned parts of one `tools/list` entry, or None when it is not one."""
    if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not _NAME_RE.fullmatch(tool["name"]):
        return None
    return {key: tool[key] for key in DEFINED if key in tool}


def digest(definition: dict) -> str:
    """The SHA-256 of a definition, over its canonical JSON."""
    return hashlib.sha256(json.dumps(definition, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def listed_tools(site, connection: str) -> set:
    """Every MCP tool a company's configuration may call on one connection:
    its reads, its acts and their estimates, its proposing tool. Every other
    tool of that server is hidden."""
    tools = set()
    for query in getattr(site, "queries", ()) or ():
        if getattr(query, "via", "mcp") == "mcp" and (query.connection or "") == connection:
            tools.add(query.tool)
    propose = getattr(site, "propose", None)
    if propose is not None and connection == "":
        tools.add(propose.tool)
    acts = getattr(getattr(site, "acts", None), "acts", None) or {}
    for act in acts.values():
        if getattr(act, "via", "") != "mcp" or (act.connection or "") != connection:
            continue
        tools.add(act.tool)
        if act.estimate is not None and act.estimate.get("tool"):
            tools.add(act.estimate["tool"])
    return tools


def _utc(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_name(business: str, connection: str) -> str:
    return f"{business}@{connection or 'own'}.json"


class ToolDefs:
    """The captured definitions of every company's MCP servers, and the held tools."""

    def __init__(self, directory: str = "", clock=time.time, log=None):
        self.directory, self.clock, self.log = directory, clock, log
        self._records: dict = {}       # (business, connection) -> record
        self._asked: dict = {}         # (business, connection) -> when the server was last asked
        self._lock = threading.Lock()

    # ---- the record
    def _path(self, business: str, connection: str) -> str:
        return os.path.join(self.directory, _file_name(business, connection)) if self.directory else ""

    def record(self, business: str, connection: str) -> dict:
        """The connection's record: {pinned, held, hidden, missing, checked}."""
        key = (business, connection)
        with self._lock:
            if key not in self._records:
                self._records[key] = self._load(business, connection)
            return self._records[key]

    def _load(self, business: str, connection: str) -> dict:
        empty = {"schema": 1, "pinned": {}, "held": {}, "hidden": [], "missing": [], "checked": ""}
        path = self._path(business, connection)
        if not path or not os.path.exists(path):
            return empty
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            # An unreadable record holds every tool of the connection until a
            # person looks: a pin that cannot be read is no proof of anything.
            return {**empty, "unreadable": True}
        if not isinstance(data, dict) or data.get("schema") != 1:
            return {**empty, "unreadable": True}
        return {**empty, **data}

    def _save(self, business: str, connection: str, record: dict) -> None:
        path = self._path(business, connection)
        if not path:
            return
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tooldefs-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(record, handle, sort_keys=True, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    # ---- asking
    def due(self, business: str, connection: str) -> bool:
        """Whether the connection's definitions should be asked now."""
        with self._lock:
            last = self._asked.get((business, connection))
        return last is None or self.clock() - last >= CHECK_SECONDS

    def check(self, business: str, connection: str, listed: set, tools) -> dict:
        """Compare a server's `tools/list` (a list of tool objects) with the
        pins: capture the new, hold the changed, record the hidden and the
        missing. Returns what changed: {captured, held, released, hidden, missing}."""
        now = self.clock()
        with self._lock:
            self._asked[(business, connection)] = now
        seen = {}
        for tool in tools if isinstance(tools, list) else ():
            definition = definition_of(tool)
            if definition is not None:
                seen[definition["name"]] = definition
        record = self.record(business, connection)
        changed = {"captured": [], "held": [], "released": [], "hidden": [], "missing": []}
        with self._lock:
            if record.get("unreadable"):
                return changed
            pinned, held = record["pinned"], record["held"]
            for name in sorted(seen):
                if name not in listed:
                    continue
                definition, sha = seen[name], digest(seen[name])
                pin = pinned.get(name)
                if pin is None:
                    pinned[name] = {"sha256": sha, "definition": definition, "since": _utc(now)}
                    changed["captured"].append(name)
                elif pin["sha256"] == sha:
                    if held.pop(name, None) is not None:
                        changed["released"].append(name)
                elif (held.get(name) or {}).get("sha256") != sha:
                    held[name] = {"sha256": sha, "was": pin["sha256"], "definition": definition, "since": _utc(now)}
                    changed["held"].append(name)
            hidden = sorted(name for name in seen if name not in listed)
            missing = sorted(name for name in listed if name not in seen)
            changed["hidden"] = [name for name in hidden if name not in record["hidden"]]
            changed["missing"] = [name for name in missing if name not in record["missing"]]
            record.update(hidden=hidden, missing=missing, checked=_utc(now))
            self._save(business, connection, record)
        if callable(self.log) and any(changed.values()):
            try:
                self.log(event="tool_definitions", business=business, connection=connection or "", **{k: v for k, v in changed.items() if v})
            except Exception:  # noqa: BLE001 - a log line never fails a session
                pass
        return changed

    def failed(self, business: str, connection: str) -> None:
        """A listing that failed: the pins stand, asked again after CHECK_SECONDS."""
        with self._lock:
            self._asked[(business, connection)] = self.clock()

    # ---- the gate
    def held(self, business: str, connection: str, tool: str) -> str:
        """'' when the tool may be called, else why not (HELD_WHY)."""
        record = self.record(business, connection)
        with self._lock:
            if record.get("unreadable") or tool in record["held"]:
                return HELD_WHY
        return ""

    def review(self, business: str, connection: str, tool: str, sha256: str) -> str:
        """A person's review of a held tool: its new definition pinned when
        `sha256` is the one held now. '' when done, else why not."""
        record = self.record(business, connection)
        with self._lock:
            hold = record["held"].get(tool)
            if hold is None:
                return "not_held"
            if hold["sha256"] != sha256:
                return "not_the_held_definition"
            record["pinned"][tool] = {"sha256": hold["sha256"], "definition": hold["definition"], "since": _utc(self.clock()),
                                      "reviewed_from": hold["was"]}
            del record["held"][tool]
            self._save(business, connection, record)
        return ""

    def summary(self, business: str, connection: str) -> dict:
        """For the connections catalogue: counts and names, never a description."""
        record = self.record(business, connection)
        with self._lock:
            return {"pinned": len(record["pinned"]), "held": sorted(record["held"]), "hidden": len(record["hidden"]),
                    "missing": list(record["missing"]), "checked": record["checked"] or None,
                    **({"unreadable": True} if record.get("unreadable") else {})}


def _records(directory: str):
    for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else ():
        if name.endswith(".json") and "@" in name and not name.startswith("."):
            business, connection = name[:-len(".json")].split("@", 1)
            yield business, "" if connection == "own" else connection


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="The captured MCP tool definitions, and a person's review of a held tool.")
    parser.add_argument("--dir", required=True, help="the broker's tool-definitions directory")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="each connection's pinned, held, hidden and missing tools")
    show = commands.add_parser("show", help="a held tool's pinned and new definitions, side by side")
    review = commands.add_parser("review", help="pin a held tool's new definition")
    for sub in (show, review):
        sub.add_argument("business")
        sub.add_argument("connection", help="the connection's name, or own")
        sub.add_argument("tool")
    review.add_argument("sha256")
    args = parser.parse_args(argv)
    defs = ToolDefs(args.dir)
    if args.command == "list":
        for business, connection in _records(args.dir):
            print(json.dumps({"business": business, "connection": connection or "own", **defs.summary(business, connection)}, sort_keys=True))
        return 0
    if not _PART_RE.fullmatch(args.business) or not _PART_RE.fullmatch(args.connection):
        print("business and connection are lower-case names", file=sys.stderr)
        return 2
    connection = "" if args.connection == "own" else args.connection
    if args.command == "show":
        record = defs.record(args.business, connection)
        print(json.dumps({"pinned": record["pinned"].get(args.tool), "held": record["held"].get(args.tool)}, sort_keys=True, indent=1))
        return 0
    why = defs.review(args.business, connection, args.tool, args.sha256)
    if why:
        print(f"not reviewed: {why}", file=sys.stderr)
        return 1
    print(f"{args.business} {args.connection} {args.tool}: pinned {args.sha256}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
