"""A stand-in for the account broker as the always-on desk first meets it (desk/pod-check.sh): a lease for the pod's
token, no kept sign-in, no call. It keeps nothing and says each request in its log. Loopback only."""
import http.server
import json
import sys
import time

GRANT = "s" * 43
ANSWERS = {("POST", "/v1/desk/lease"): {"grant": GRANT, "expires_at": 0}, ("POST", "/v1/desk/renew"): {"grant": GRANT, "expires_at": 0},
           ("GET", "/v1/desk/offer"): {"schema": 1, "offer": None, "call": False}, ("POST", "/v1/desk/state"): {"schema": 1}}


class Broker(http.server.BaseHTTPRequestHandler):
    def answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        said = self.headers.get("Authorization", "")
        good = said == ("Bearer projected-token-for-the-check" if self.path == "/v1/desk/lease" else f"Bearer {GRANT}")
        if not good:
            status, body = 403, {"error": "forbidden"}
        elif (self.command, self.path) == ("GET", "/v1/desk/profile"):
            status, body = 404, {"error": "not found", "reason": "no_backup"}
        elif (self.command, self.path) in ANSWERS:
            status, body = 200, dict(ANSWERS[(self.command, self.path)])
            if "expires_at" in body:
                body["expires_at"] = int(time.time()) + 900
        else:
            status, body = 404, {"error": "not found"}
        print(f"stand-in broker: {self.command} {self.path} {status}", flush=True)
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = answer

    def log_message(self, *_args):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Broker).serve_forever()
