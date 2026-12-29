"""The engine's MCP code runs on stdio and Streamable HTTP, never on MCP's
old HTTP+SSE transport (ticket 2107; data/standards.json, the change
`mcp-http-sse-removal`). The companion of tests/test_mcp_no_http_sse.py,
whose scan reads source only: these tests run the real code, so they need
the MCP SDK (scripts/mcp-requirements.txt) and the broker's dependencies,
which CI's test venv installs. No network: the servers talk over pipes and
the broker's client talks to the broker tests' own stand-in.
"""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class EngineRunsOnCurrentTransports(unittest.TestCase):
    def test_both_servers_answer_a_host_on_stdio(self):
        # Behaviour, not source: each server is started as the hosts start it
        # (this interpreter, the script, pipes; tests/mcp_wire.py) and must
        # answer MCP 2026-07-28's `server/discover` on stdin and stdout. A
        # server moved to the old transport would wait for GET /sse instead
        # and never answer here. CI's test venv has the SDK
        # (scripts/mcp-requirements.txt).
        import mcp_wire
        with tempfile.TemporaryDirectory() as directory:
            grant = os.path.join(directory, "grant.json")
            with open(grant, "w") as handle:
                json.dump({"grant": "S" * 43, "url": "http://127.0.0.1:9", "expires_at": 1, "anchor": "github:1#7"}, handle)
            for script, env in (("scripts/ghosts_mcp.py", {"GHOSTS_GRANT_FILE": grant}), ("desk/desk_mcp.py", None)):
                server = mcp_wire.StdioServer(self, os.path.join(ROOT, script), env)
                found = server.request("server/discover", {}, modern=True)
                self.assertIn(mcp_wire.MODERN, found.get("result", {}).get("supportedVersions", []), (script, found))
                server.close()

    def test_the_broker_client_only_posts_streamable_http(self):
        # Behaviour, not source: the broker's MCP client (broker/admin.py
        # McpSession) reads a company's server through the broker tests' own
        # stand-in (broker/tests/test_admin.py FakeAdmin, which asserts every
        # MCP request is to its one URL with a JSON-RPC body). Streamable
        # HTTP sends each message as a POST to that one endpoint, accepting
        # application/json and text/event-stream (2025-03-26 and later,
        # "Sending Messages to the Server"); the old transport opens a GET
        # stream first and posts to an endpoint the server names.
        sys.path.insert(0, os.path.join(ROOT, "broker"))
        sys.path.insert(0, os.path.join(ROOT, "broker", "tests"))
        import test_admin_mcp
        from test_admin import MCP_URL
        case = test_admin_mcp.Base("run")
        case.setUp()
        try:
            self.assertEqual(case.desk.read("example")["counts"]["status"], "ok")
            sent = [(method, headers) for method, url, headers, _body in case.fake.calls if url == MCP_URL]
        finally:
            case.doCleanups()
        self.assertTrue(sent)
        for method, headers in sent:
            accept = {h: v for h, v in headers.items() if h.lower() == "accept"}
            self.assertEqual(method, "POST", sent)
            self.assertIn("text/event-stream", " ".join(accept.values()), headers)
            self.assertIn("application/json", " ".join(accept.values()), headers)




if __name__ == "__main__":
    unittest.main()
