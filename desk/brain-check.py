#!/usr/bin/env python3
"""Inside the always-on desk's own container, beside the model's (desk/pod-check.sh;
docs/desk-always-on.md, "The brain's container"): VECTOR's brain starts for real
under the pod's limits, by deskd's own code (prepare_model, Desktop.up, start_brain,
the API it drives the desk through), and what it must not reach it does not.

The brain is the pinned Claude CLI. With no network and no account it cannot think,
so a small stand-in for the model's API on this pod's own address answers it once:
the CLI starts, loads the desk's tools, sends its first turn, runs a command in its
own shell, and ends the turn. One line a fact; exits 1 at the first that is not so."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
import time
import types

sys.path[:0] = ["/opt/desk/desk", "/opt/desk/scripts"]

import deskd  # noqa: E402
import modeluser  # noqa: E402

MODEL_UID = 1001


def need(ok, what: str) -> None:
    print(("ok: " if ok else "FAILED: ") + what, flush=True)
    if not ok:
        sys.exit(1)


def opens(path: str) -> str:
    """Why this process cannot read a file or list a folder; '' when it can."""
    try:
        if os.path.isdir(path):
            os.listdir(path)
        else:
            with open(path, "rb") as handle:
                handle.read(1)
    except OSError as error:
        return f"{type(error).__name__}: {error.strerror}"
    return ""


def limits(status: str) -> dict:
    return dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)


class Api(http.server.BaseHTTPRequestHandler):
    """Enough of the Messages API for one turn: a command in its own shell, then the desk's `say` (the CLI
    loads its MCP tools when asked for them), then the end."""
    asked: list = []
    does = (("Bash", {"command": "id -u; grep -E 'NoNewPrivs|CapEff' /proc/self/status"}),
            ("ToolSearch", {"query": "select:mcp__desk__say", "max_results": 1}),
            ("mcp__desk__say", {"text": "Hello from the brain"}))

    def log_message(self, *_a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if "count_tokens" in self.path:
            return self.answer("application/json", json.dumps({"input_tokens": 1}).encode())
        tools = [t.get("name") for t in body.get("tools") or []]
        results = [part for m in body.get("messages") or [] if isinstance(m.get("content"), list) for part in m["content"]
                   if isinstance(part, dict) and part.get("type") == "tool_result"]
        if tools:
            Api.asked.append({"tools": tools, "results": results})
        if tools and len(results) < len(self.does):
            name, given = self.does[len(results)]
            block = {"type": "tool_use", "id": f"toolu_{len(results) + 1}", "name": name, "input": {}}
            delta, stop = {"type": "input_json_delta", "partial_json": json.dumps(given)}, "tool_use"
        else:
            block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": "The desk is mine."}, "end_turn"
        events = [("message_start", {"message": {"id": "msg_1", "type": "message", "role": "assistant", "model": body.get("model"), "content": [],
                                                 "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}),
                  ("content_block_start", {"index": 0, "content_block": block}), ("content_block_delta", {"index": 0, "delta": delta}),
                  ("content_block_stop", {"index": 0}),
                  ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}}), ("message_stop", {})]
        self.answer("text/event-stream", b"".join(f"event: {k}\ndata: {json.dumps({'type': k, **v})}\n\n".encode() for k, v in events))

    def answer(self, kind: str, raw: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def shell_uid(desktop) -> str:
    """Who the terminal people see runs as: asked in the terminal itself."""
    mark = f"uid-{time.monotonic_ns()}"
    until = time.monotonic() + 20
    while time.monotonic() < until:
        shown = deskd.terminal(f"echo {mark}=$(id -u)=", 1, desktop.env)["screen"]
        for line in shown.splitlines():
            if line.startswith(mark + "="):
                return line.split("=")[1]
    return "none"


def main() -> int:
    own = limits(open("/proc/self/status").read())
    need(os.geteuid() == 1000 and own["NoNewPrivs"] == "1" and int(own["CapEff"], 16) == 0, "deskd's container: uid 1000, no new privileges, no capability")
    need(subprocess.run(["sudo", "-n", "-u", "desk-model", "/bin/true"], capture_output=True).returncode != 0, "nobody becomes the model's user here (sudo fails)")

    args = types.SimpleNamespace(brain="claude", same_user=False, cli="", brain_home="", max_turns=5)
    home = os.environ["DESK_HOME"]
    os.makedirs(home, mode=0o700, exist_ok=True)
    grant = os.path.join(home, "session-grant.json")
    deskd.write_private(grant, {"grant": "g" * 43, "url": "http://127.0.0.1:1"})
    os.environ["DESK_SESSION_GRANT_FILE"] = grant
    deskd.close_secrets(home)
    model, model_dir, why = deskd.prepare_model(args)
    need(model is not None, f"the model's user is ready in its own container ({why or model.how})")
    theirs = limits(model.run(["/bin/cat", "/proc/self/status"]).stdout.decode())
    need(theirs["Uid"].split()[0] == str(MODEL_UID) and theirs["NoNewPrivs"] == "1" and int(theirs["CapEff"], 16) == 0,
         "the model's container: uid 1001, no new privileges, no capability")
    seen = model.run(["/bin/sh", "-c", "cat /proc/[0-9]*/cmdline"]).stdout
    need(b"modelhost" in seen and b"brain-check" not in seen, "it sees its own container's processes and none of deskd's")
    for path in ("/var/run/desk/broker/token", "/var/run/desk/kasm/viewer", grant, home, os.path.dirname(os.environ["DESK_PROFILE"])):
        # Two facts, said apart: the first failing is the check's own setup, the second a hole.
        mine = opens(path)
        need(not mine, f"deskd can read {path}{': it cannot: ' + mine if mine else ''}")
        need(model.readable([path]) == [], f"the brain cannot read {path}")
    traced = model.run([modeluser.PYTHON, "-I", "-c", "import ctypes, os; l = ctypes.CDLL(None, use_errno=True); "
                        "print(l.ptrace(16, 1, 0, 0), os.access('/proc/1/mem', os.R_OK))"]).stdout.decode().split()
    need(traced == ["-1", "False"], "it cannot take over its own host (process 1)")
    need(model.run([modeluser.PYTHON, "/opt/desk/desk/modelhost.py", "ping"]).returncode == 0
         and b"only deskd is served" in model.run([modeluser.PYTHON, "-I", "-c", "import sys; sys.path.insert(0, '/opt/desk/desk'); import modelhost, socket; "
                                                   "c = socket.socket(socket.AF_UNIX); c.connect(modelhost.address()); "
                                                   "modelhost.send_request(c, {'op': 'stop_all'}); print(modelhost.read_line(c))"]).stdout,
         "nor ask the host for anything")
    try:
        open(os.path.join(model_dir, "planted"), "w")
        wrote = True
    except OSError:
        wrote = False
    need(not wrote, "deskd only reads the model's folder")
    need(model.run(["/bin/sh", "-c", 'echo x > "$1/planted"', "sh", os.environ["DESK_MODEL_RECORDS"]]).returncode != 0, "and the model only reads the records'")

    settings = deskd.service_settings()
    calls = os.path.join(home, "calls")
    os.makedirs(calls, mode=0o700)
    with open(os.path.join(calls, "record.md"), "w") as handle:
        handle.write("The last call's record\n")
    with open(os.path.join(calls, "call.json"), "w") as handle:
        json.dump({"date": "2026-12-16", "business": "example", "records": [{"date": "2026-12-09", "file": "record.md"}]}, handle)
    call = deskd.Call(calls)
    board = deskd.Board(os.path.join(home, "shown"), call)
    deskd.serve_board(board.shown)
    desktop = deskd.Desktop(home, settings.width, settings.height, model, model_dir)
    desktop.model_problem = ""
    desktop.up(f"http://127.0.0.1:{deskd.BOARD_PORT}/", screen="kasm")
    need(shell_uid(desktop) == str(MODEL_UID), "the terminal people see is the model's shell")

    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    records = deskd.records_for_model(call, model_dir)
    need(model.run(["/bin/cat", records["2026-12-09"]]).stdout == b"The last call's record\n", "it reads the call's records")
    out = os.path.join(home, "out")
    os.makedirs(out)
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = "not-a-token"
    spawn = model.spawn
    # The one thing changed for the check: where the CLI finds its API.
    model.spawn = lambda argv, env, cwd, files=None, **k: spawn(argv, {**env, "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{api.server_address[1]}"}, cwd, files, **k)
    started = time.monotonic()
    desk = deskd.Desk(home, call, board, deskd.Artifacts(out, None, board), None, desktop)
    desk.model_uid, token = model.uid, "t" * 32
    deskd.serve_api(desk, token, (model.uid,), deskd.Audit(os.path.join(home, "api-audit.jsonl")))
    brain = deskd.start_brain(args, home, out, token, None, settings, board, call, desktop, model, model_dir, records)
    need(brain.alive() and board.state == "working", "VECTOR's brain started (the checks before it passed: no secret readable, its tools readable, DevTools out of reach)")
    brain.idle.wait(120)
    need(brain.alive() and not brain.error and brain.usage["tool_calls"] == len(Api.does), f"it took its first turn and used its tools ({time.monotonic() - started:.0f} s){': ' + brain.error if brain.error else ''}")
    said = json.dumps(Api.asked[-1]["results"])
    lines = [line.replace("\\t", " ").split() for line in said.replace("\\n", "\n").replace('"', "\n").splitlines()]
    need(["1001"] in lines and ["NoNewPrivs:", "1"] in lines and ["CapEff:", "0" * 16] in lines, "its own shell runs as uid 1001, under the same limits")
    need(any(line["text"] == "Hello from the brain" for line in board.says), "and what it says through the desk's tools is on the screen")
    model.run(["/bin/sh", "-c", 'echo "[]" > "$1/out/tickets.json"; (setsid sleep 600 &) ', "sh", model_dir])
    need(b"sleep" in model.run(["/bin/sh", "-c", "cat /proc/[0-9]*/comm"]).stdout, "a tool left something running")
    brain.stop()
    need(not brain.alive() and brain.proc.poll() is not None, "it stopped")
    need(b"sleep\n" not in model.run(["/bin/sh", "-c", "cat /proc/[0-9]*/comm"]).stdout, "and everything it left running with it")
    deskd.adopt_model_out(model_dir, out, model.uid)
    need(open(os.path.join(out, "tickets.json")).read() == "[]\n", "deskd takes what it wrote, as the model's own file")
    time.sleep(1)
    desktop.restart_terminal()
    need(shell_uid(desktop) == str(MODEL_UID), "the terminal opened again after the call is the model's shell, never deskd's")
    need(deskd.with_brain({"ready": True}, desktop) == {"ready": True}, "the desk says it is ready for a call")
    desktop.down()
    return 0


if __name__ == "__main__":
    sys.exit(main())
