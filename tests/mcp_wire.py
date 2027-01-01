"""An MCP host's side of a stdio server, line by line, for the tests of our
servers (scripts/ghosts_mcp.py, desk/desk_mcp.py): what Codex sends (the
`initialize` handshake), what Claude Code and OpenCode send (the stateless
2026-07-28 form: `server/discover`, then every request with its version and
capabilities in `_meta`), and the SDK's own client both ways.

The server runs as the hosts run it: this interpreter (CI's test venv has the
MCP SDK, scripts/mcp-requirements.txt) with the script as its argument."""

import json
import os
import select
import subprocess
import sys
import time

MODERN = "2026-07-28"
ENVELOPE = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "tests", "version": "1"}}


class StdioServer:
    """One server process; `request` writes a line and reads lines until the answer with its id."""

    def __init__(self, case, script: str, env: dict | None = None):
        environment = {"PATH": os.environ.get("PATH", ""), **(env or {})}
        self.process = subprocess.Popen([sys.executable, script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        env=environment)
        case.addCleanup(self.close)
        self.next_id = 0
        self.buffer = b""

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdout.close()

    def send(self, message) -> None:
        line = message if isinstance(message, bytes) else json.dumps(message).encode()
        self.process.stdin.write(line + b"\n")
        self.process.stdin.flush()

    def notify(self, method: str, params: dict | None = None) -> None:
        self.send({"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})})

    def request(self, method: str, params: dict | None = None, modern: bool = False, timeout: float = 30) -> dict:
        """The whole answer (`result` or `error`) to one request; `modern` puts the 2026-07-28 envelope on it."""
        self.next_id += 1
        ident = self.next_id
        if modern:
            params = {**(params or {}), "_meta": {**ENVELOPE, **((params or {}).get("_meta") or {})}}
        self.send({"jsonrpc": "2.0", "id": ident, "method": method, **({"params": params} if params is not None else {})})
        return self.answer(ident, timeout)

    def answer(self, ident, timeout: float = 30) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            while b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                if line.strip():
                    message = json.loads(line)
                    if message.get("id") == ident and ("result" in message or "error" in message):
                        return message
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no answer to request {ident}")
            ready, _, _ = select.select([self.process.stdout], [], [], left)
            if not ready:
                continue
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise EOFError(f"the server ended before answering request {ident}")
            self.buffer += chunk

    def handshake(self, version: str = "2025-06-18") -> dict:
        """The `initialize` handshake as a 2025-era host makes it (Codex)."""
        answer = self.request("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "tests", "version": "1"}})
        self.notify("notifications/initialized")
        return answer


def sdk_client(script: str, mode: str, env: dict | None = None):
    """The SDK's own client on the server, `mode` "legacy" (the handshake) or "auto" (discover first)."""
    from mcp import Client, StdioServerParameters

    return Client(StdioServerParameters(command=sys.executable, args=[script], env={"PATH": os.environ.get("PATH", ""), **(env or {})}),
                  mode=mode)
