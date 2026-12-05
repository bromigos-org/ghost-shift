from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).parents[1]))
import connect


class PublicBehavior(unittest.TestCase):
    def test_startup_generated_credentials_use_configured_prefix_over_http(self) -> None:
        for prefix in ("fleet/arc", "customer/production"):
            with self.subTest(case=prefix):
                with tempfile.TemporaryDirectory() as directory:
                    tmp_path = Path(directory)
                    requests = []

                    class Handler(BaseHTTPRequestHandler):
                        def log_message(self, format: str, *args: str) -> None:
                            return

                        def do_POST(self) -> None:
                            requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                            self.send_response(204)
                            self.end_headers()

                    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
                    thread = Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    token = tmp_path / "token"
                    token.write_text("x" * 32)
                    settings = connect.Settings(store=None, public_base="https://sessions.example.com",
                                                vault_addr=f"http://127.0.0.1:{server.server_port}", vault_mount="example-secrets",
                                                vault_auth={"token_file": str(token)}, writer_url="", writer_token_file="", google={},
                                                vault_prefix=prefix, setup={"example-co": connect.SetupSite((("worker-key", "hex32"),), ())})
                    receiver = SimpleNamespace(settings=settings, vault=connect.Vault(settings), log=lambda **fields: None)
                    try:
                        assert connect.make_generated(receiver)
                        assert len(requests) == 1
                        path, body = requests[0]
                        assert path == f"/v1/example-secrets/data/{prefix}/generated/example-co/worker-key"
                        assert body["options"] == {"cas": 0}
                        assert len(bytes.fromhex(body["data"]["value"])) == 32
                    finally:
                        server.shutdown()
                        server.server_close()
                        thread.join(timeout=5)
