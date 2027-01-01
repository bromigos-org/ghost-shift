"""Nothing of the engine speaks MCP's old HTTP+SSE transport.

MCP 2026-07-28 deprecated the old HTTP+SSE transport (the 2024-11-05 one:
a GET /sse stream plus a POST endpoint), and its deprecation registry allows
its removal from the 2027-03-30 spec
(https://modelcontextprotocol.io/specification/2026-07-28/deprecated, read
on 2026-12-09 by the standards watch; data/standards.json, the change
`mcp-http-sse-removal`). Streamable HTTP, which may answer with SSE inside
one POST, is not that transport and stays.

The engine's MCP code is the `ghosts` server (scripts/ghosts_mcp.py) and the
`desk` server (desk/desk_mcp.py), both on stdio, and the broker's client for
a company's own servers (broker/admin.py), on Streamable HTTP. This test reads
every tracked Python file outside the tests and fails when one reaches for the
old transport in the official SDK (`mcp` 2.3.0, scripts/mcp-requirements.txt).
The names it looks for are the SDK's own, as that release ships them:

  * mcp/client/sse.py: `sse_client`;
  * mcp/server/sse.py: `SseServerTransport`;
  * mcp/server/mcpserver/server.py: `run(transport="sse")`, `run_sse_async`,
    `sse_app`.

It reads source with `ast`, so it needs neither the SDK nor a network.
The tests that run the real code (both servers answer a host on stdio, the
broker's client sends only Streamable HTTP POSTs) need the SDK and are in
tests/test_mcp_transport_run.py, which CI runs in its test venv.
"""

import ast
import json
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(ROOT, "scripts") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
# Folders that are never the engine's own source (as tests/make_copy.py skips them).
NOT_SOURCE = {".git", "__pycache__", ".venv", "venv", "node_modules"}

OLD_MODULES = ("mcp.client.sse", "mcp.server.sse")
OLD_NAMES = ("sse_client", "SseServerTransport", "run_sse_async", "sse_app")


def old_transport(source: str) -> list[str]:
    """Each use of the old HTTP+SSE transport in `source`, as 'line: what'."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            module = node.module
            if module in OLD_MODULES:
                found.append(f"{node.lineno}: from {module} import")
            elif module in ("mcp.client", "mcp.server"):
                found += [f"{node.lineno}: from {module} import {a.name}" for a in node.names if a.name == "sse"]
            found += [f"{node.lineno}: imports {a.name}" for a in node.names if a.name in OLD_NAMES]
        elif isinstance(node, ast.Import):
            found += [f"{node.lineno}: import {a.name}" for a in node.names if a.name in OLD_MODULES]
        elif isinstance(node, ast.Attribute) and node.attr in OLD_NAMES:
            found.append(f"{node.lineno}: .{node.attr}")
        elif isinstance(node, ast.Name) and node.id in OLD_NAMES:
            found.append(f"{node.lineno}: {node.id}")
        elif isinstance(node, ast.Call):
            for word in node.keywords:
                if word.arg == "transport" and isinstance(word.value, ast.Constant) and word.value.value == "sse":
                    found.append(f"{node.lineno}: transport=\"sse\"")
    return found


def engine_files() -> list[str]:
    """Every Python file of the engine that is not a test: the tracked ones in
    a git checkout; every one on disk in a copy for another business, which
    has no .git (tests/make_copy.py, CI's "Unit tests (as a copy)")."""
    if os.path.exists(os.path.join(ROOT, ".git")):
        out = subprocess.run(["git", "ls-files", "-z", "*.py"], cwd=ROOT, capture_output=True, check=True).stdout.decode()
        listed = list(filter(None, out.split("\0")))
    else:
        listed = []
        for top, dirs, names in os.walk(ROOT):
            dirs[:] = sorted(d for d in dirs if d not in NOT_SOURCE)
            rel = os.path.relpath(top, ROOT)
            listed += [name if rel == "." else f"{rel}/{name}".replace(os.sep, "/") for name in sorted(names) if name.endswith(".py")]
    files = []
    for path in listed:
        parts = path.split("/")
        if "tests" in parts or parts[-1].startswith("test_") or parts[-1] == "conftest.py":
            continue
        files.append(path)
    return files


def read(path: str) -> str:
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


class EngineSpeaksNoOldTransport(unittest.TestCase):
    def test_no_engine_file_uses_the_old_http_sse_transport(self):
        files = engine_files()
        self.assertIn("scripts/ghosts_mcp.py", files)
        offenders = {}
        for path in files:
            # A file that cannot be read or parsed fails the test: it is not skipped.
            found = old_transport(read(path))
            if found:
                offenders[path] = found
        self.assertEqual(offenders, {}, "MCP's old HTTP+SSE transport is deprecated and may be removed from the 2027-03-30 spec: "
                                        "use stdio or Streamable HTTP (data/standards.json, mcp-http-sse-removal)")

class TheWatchCitesTheGuard(unittest.TestCase):
    def test_the_deadline_entry_names_this_guard(self):
        # The lead closes ticket 2107 with evidence: the watch list's entry for
        # the deadline must point at a check that exists, not only at a person.
        # Read from the watch list this business uses (standards.path_of: its
        # own data/standards.json, else the engine's example). A business whose
        # list does not track this deadline has nothing to name here: a copy for
        # another business carries no data/ (tests/make_copy.py), and the
        # engine's example has no such entry. That Bromigos's list tracks it is
        # asserted in tests/test_this_business.py (its standards watch test).
        from agentlib import standards
        data = standards.load(ROOT)
        changes = [c for item in data["items"] for c in item.get("changes", []) if c["id"] == "mcp-http-sse-removal"]
        if not changes:
            self.skipTest(f"{standards.path_of(ROOT)} does not track mcp-http-sse-removal")
        change, = changes
        guard = "tests/" + os.path.basename(__file__)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, guard)))
        # What the lead reads: the deadline ticket the watch's own code writes
        # (standards.code_findings, the day after the change was noticed) names
        # the guard, so the evidence to close it with is in the ticket.
        from datetime import date, timedelta
        day = date.fromisoformat(change["noticed"]) + timedelta(days=1)
        item = next(i for i in data["items"] if change in i.get("changes", []))
        title = standards.deadline_title(item, change)
        tickets = [e for e in standards.code_findings(data, day, False, "control", "Standards watch") if e["title"] == title]
        self.assertEqual(len(tickets), 1, title)
        self.assertIn(guard, tickets[0]["text"])
        # What the entry promises is what the guard does: every SDK name it
        # says the guard catches, used in code, is caught by old_transport().
        cited = re.findall(r'\b(?:sse_client|SseServerTransport|sse_app|run_sse_async|transport="sse"|mcp\.(?:client|server)\.sse)\b"?', change["affects"])
        self.assertTrue(cited, "the entry names none of the SDK's old-transport calls the guard catches")
        for name in cited:
            if name.startswith("transport="):
                uses = [f"server.run({name})\n"]
            elif name.startswith("mcp."):
                uses = [f"import {name}\n", f"from {name} import x\n"]
            else:
                uses = [f"{name}()\n", f"sdk.{name}()\n"]
            for use in uses:
                self.assertTrue(old_transport(use), f"the entry says the guard catches {name}, but it misses: {use!r}")


class TheGuardFlags(unittest.TestCase):
    """Each way of adopting the old transport is caught (each test name has 'flags')."""

    def assertFlags(self, source: str):
        self.assertTrue(old_transport(source), source)

    def test_it_flags_the_sse_client_module(self):
        self.assertFlags("from mcp.client.sse import sse_client\n")
        self.assertFlags("import mcp.client.sse\n")
        self.assertFlags("from mcp.client import sse\n")

    def test_it_flags_the_sse_server_module(self):
        self.assertFlags("from mcp.server.sse import SseServerTransport\n")
        self.assertFlags("import mcp.server.sse as old\n")

    def test_it_flags_sse_client_by_attribute(self):
        self.assertFlags("import mcp.client\nasync def f(url):\n    async with mcp.client.sse.sse_client(url) as s:\n        pass\n")

    def test_it_flags_the_server_transport_class(self):
        self.assertFlags("t = transport.SseServerTransport('/messages/')\n")

    def test_it_flags_run_with_the_sse_transport(self):
        self.assertFlags("server.run(transport=\"sse\")\n")

    def test_it_flags_run_sse_async(self):
        self.assertFlags("anyio.run(server.run_sse_async)\n")

    def test_it_flags_sse_app(self):
        self.assertFlags("app = server.sse_app()\n")

    def test_streamable_http_and_stdio_pass(self):
        self.assertEqual(old_transport("from mcp.client.streamable_http import streamable_http_client\n"
                                       "from mcp.server.stdio import stdio_server\n"
                                       "server.run(transport=\"streamable-http\")\n"
                                       "headers = {'Accept': 'text/event-stream'}\n"), [])


if __name__ == "__main__":
    unittest.main()
