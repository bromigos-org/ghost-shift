"""Synthetic call audio through the real deskview HTTP server."""

from contextlib import contextmanager
import http.client
import os
import struct
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import deskview  # noqa: E402


class AudioStreamTests(unittest.TestCase):
    def start_view(self, source=None):
        state = self.enterContext(tempfile.TemporaryDirectory())
        config = deskview.Config({
            "tenant": "example",
            "store": "http://localhost",
            "origin": "http://localhost",
            "state_dir": state,
            "desk": {"host": "localhost"},
        })
        self.addCleanup(setattr, deskview.Handler, "view", deskview.Handler.view)
        server = deskview.serve(config, "127.0.0.1", 0, audio_source=source)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        view = server.RequestHandlerClass.view
        connection = http.client.HTTPConnection(*server.server_address, timeout=3)
        self.addCleanup(connection.close)
        return view, connection

    def test_signed_in_subscriber_receives_audio_before_source_ends(self):
        resume = threading.Event()
        first = struct.pack("!4h", 0, 1200, -1200, 0)
        second = struct.pack("!4h", 0, -600, 600, 0)

        @contextmanager
        def source():
            def chunks():
                yield first
                if not resume.wait(5):
                    raise TimeoutError("subscriber did not receive the first chunk")
                yield second

            yield chunks()

        view, connection = self.start_view(source)
        self.addCleanup(resume.set)
        sid = view.signins.add(None, "test-member", "member")
        connection.request("GET", "/api/desk/audio", headers={"Cookie": f"{deskview.COOKIE}={sid}"})
        with connection.getresponse() as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Type"), "audio/L16;rate=16000;channels=1")
            self.assertEqual(response.read(len(first)), first)
            resume.set()
            self.assertEqual(response.read(), second)

    def test_audio_requires_a_company_sign_in(self):
        view, connection = self.start_view()
        for sid, status in (("", 401), (view.signins.add(None, "test-viewer", "member", kind="view"), 403)):
            with self.subTest(status=status):
                connection.request("GET", "/api/desk/audio", headers={"Cookie": f"{deskview.COOKIE}={sid}"})
                with connection.getresponse() as response:
                    self.assertEqual(response.status, status)
                    response.read()

    def test_audio_without_a_source_is_unavailable(self):
        view, connection = self.start_view()
        sid = view.signins.add(None, "test-member", "member")
        connection.request("GET", "/api/desk/audio", headers={"Cookie": f"{deskview.COOKIE}={sid}"})
        with connection.getresponse() as response:
            self.assertEqual(response.status, 503)
