"""The broker's session port as the desk asks it (agentlib/meetinglinks.py),
run as the REAL broker code in process: broker/broker.py's own `SessionPort`
and `SessionDesk`, with grants issued by its own `SessionGrants.issue`. Only
the session store behind it is stood in. The stand-in takes only a path the
real store serves (`sessions.WRITER_ROUTES`), checks a link with the store's
own `links.check_links`, and answers in the store's shape; `older=True` is a
store from before the route (404). What the store does with a link is tested
on a real Postgres (sessions/tests/test_meeting_links.py)."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "broker"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

import broker as real_broker  # noqa: E402
import links as store_links  # noqa: E402
import sessions as real_store  # noqa: E402

ROUTE = "/v1/session/page/meeting-link"
STORE_ROUTE = "/v1/ghost/page/meeting-link"
# As broker/tests/test_session_grant.py: the anchor, the store's address, the broker's.
ANCHOR = "github:1475073738#12"
APPEND = "http://session-store.session-store.svc.cluster.local:8091/v1/append"
BROKER_URL = "http://agent-broker.agent-broker.svc.cluster.local:8084"
NOW = 1_764_500_000.0


class StoreStandIn:
    """The session store's writers' port behind the broker."""

    def __init__(self, older: bool = False):
        self.asked: list = []               # (path, headers, body) of what the broker sent
        self.older = older

    def __call__(self, method, url, headers, body, timeout):
        path, sent = url.split("8091", 1)[1], json.loads(body)
        self.asked.append((path, dict(headers), sent))
        if self.older:
            return real_store.NOT_FOUND[0], json.dumps(real_store.NOT_FOUND[1]).encode()
        assert real_store.WRITER_ROUTES[path] == method and path == STORE_ROUTE, path
        store_links.check_links({"links": [{"from": "meeting:" + sent["meeting"], "to": sent["item"], "kind": sent["role"]}]})
        return 200, json.dumps({"schema": 1, "status": "linked", **sent}).encode()


class SessionPortDouble:
    def __init__(self, older: bool = False):
        self.store = StoreStandIn(older)
        self.folder = tempfile.mkdtemp(prefix="sessionport-")
        token_file = os.path.join(self.folder, "writer_broker_ghosts")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" * 48 + "\n")
        m = real_broker
        self.desk = m.SessionDesk(m.SessionsConfig(BROKER_URL, token_file, 3600, {"example": ("author",)}), APPEND, send=self.store)
        self.lines: list = []
        self.port = m.SessionPort(desk=self.desk, clock=lambda: NOW, log=lambda **f: self.lines.append(f))

    def close(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def grant(self, purpose: str = "desk", kind: str = "fleet_task", run: str = "7100001") -> str:
        """A live grant from the broker's own SessionGrants: the desk's
        (`purpose="desk"`), a ghost's (`""`) or a scheduled job's (`kind="schedule"`)."""
        return self.desk.grants.issue("example", run, "1", ANCHOR, NOW + 3600, NOW, kind=kind, purpose=purpose)

    def answer(self, method: str, path: str, authorization: str, raw: bytes) -> tuple:
        headers = {"authorization": authorization} if authorization else {}
        return self.port.handle(method, path, headers, "192.0.2.30", raw)

    def sent(self) -> list:
        """The bodies the broker passed on to the store's meeting-link route."""
        return [body for path, _headers, body in self.store.asked if path == STORE_ROUTE]

    def serve(self):
        """Over HTTP, for the desk's own broker_call: (server, url)."""
        double = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _go(self, method):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                status, answer = double.answer(method, self.path, self.headers.get("Authorization") or "", raw)[:2]
                out = json.dumps(answer).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_POST(self):
                self._go("POST")

            def do_GET(self):
                self._go("GET")

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}"
