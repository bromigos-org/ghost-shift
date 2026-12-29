#!/usr/bin/env python3
"""Local CLI boundary for the captured control#1302 overload and controls."""

import json
import os
import signal
import sys
from pathlib import Path

args = sys.argv[1:]
sys.stdin.read()
model = args[args.index("-m") + 1]
home = Path(os.environ["HOME"])
last = Path(args[args.index("-o") + 1])
mode = os.environ.get("CAPACITY_CASE", "overload")
calls = home / "calls.jsonl"
with calls.open("a") as handle:
    handle.write(json.dumps({"model": model, "resume": args[2] if args[1:2] == ["fork"] else ""}) + "\n")


def emit(value: dict) -> None:
    print(json.dumps(value), flush=True)


if mode == "lost_session" and args[1:2] == ["fork"]:
    # Codex 0.180.0 on a fork whose parent's file is not there: this on stderr, nothing on stdout.
    print("Error: thread/fork: thread/fork failed: invalid paginated history lineage: missing source rollout (code -32600)", file=sys.stderr)
    sys.exit(1)

emit({"type": "thread.started", "thread_id": "12345678-1234-1234-1234-123456789abc"})
emit({"type": "turn.started"})
if model == "gpt-6.2-sol" or mode == "all_capacity":
    failure = {"message": "Selected model is at capacity. Please try a different model.", "codex_error_info": "server_overloaded"}
    if mode == "text_only":
        failure.pop("codex_error_info")
    if mode in ("tool", "output"):
        emit({"type": "item.started" if mode == "tool" else "item.updated",
              "item": {"type": "command_execution" if mode == "tool" else "agent_message", "text": "started"}})
    if mode == "edit":
        Path("tracked.txt").write_text("writer edit\n")
    if mode == "ignored_edit":
        Path("ignored.txt").write_text("writer edit\n")
    if mode == "untracked":
        Path("new.txt").write_text("writer edit\n")
    if mode == "handoff":
        Path(os.environ["AGENT_OUT"], "receipt.md").write_text("kept work\n")
    if mode == "last_message":
        last.write_text("partial answer")
    if mode == "unknown_event":
        emit({"type": "future.output", "text": "unrecognized output"})
    if mode == "plain_output":
        print("unparsed output")
    if mode in ("quota", "auth", "unknown", "misleading_capacity"):
        failure = {"message": {"quota": "429 usage limit reached", "auth": "403 forbidden", "unknown": "unexpected failure",
                               "misleading_capacity": "capacity planning failed"}[mode]}
    if mode == "auth_then_capacity":
        emit({"type": "error", "message": "403 forbidden", "code": "unauthorized"})
    if mode == "contradictory_auth":
        failure["codex_error_info"] = "unauthorized"
    if mode == "malformed_code":
        failure["codex_error_info"] = 0
    if mode == "hang":
        signal.pause()
    emit({"type": "turn.failed", "error": failure})
    sys.exit(137 if mode == "killed" else 1)

Path("alternate.txt").write_text(f"repaired by {model}\n")
emit({"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "alternate.txt", "kind": "add"}]}})
emit({"type": "item.completed", "item": {"type": "agent_message", "text": "Repair complete."}})
emit({"type": "turn.completed", "usage": {"input_tokens": 20, "output_tokens": 4}})
last.write_text("Repair complete.")
