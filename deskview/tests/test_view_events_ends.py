"""How the view's relay of the desk's change stream ends, and what it logs.

A desk that fails or closes the stream is a failure to see in the logs; a
browser that leaves is the ordinary end. The two are logged apart.
The desk here is the real deskd status server on loopback; only its /events
handler is replaced where a test needs the desk to end or refuse its stream.
The lines are read from what the view really prints (deskview.log writes one
JSON object per line to stdout), not from a stand-in for its logger.
"""

import http.client
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / 'desk')]
import deskd
import deskview


class Printed(io.StringIO):
    """stdout for the view's threads: what was printed, and a wait for more."""

    def __init__(self):
        super().__init__()
        self.changed = threading.Condition()

    def write(self, text):
        with self.changed:
            written = super().write(text)
            self.changed.notify_all()
        return written

    def lines(self):
        with self.changed:
            return [line for line in self.getvalue().splitlines() if line.startswith('{')]


class EventsEnds(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        call = deskd.Call(directory.name)
        call.mode = 'sign_in'
        self.board = deskd.Board(directory.name, call)
        desk = deskd.serve_status(self.board, '127.0.0.1', port=0)
        self.addCleanup(desk.server_close)
        self.addCleanup(desk.shutdown)
        self.desk_port = desk.server_port
        self.addCleanup(setattr, deskview.Handler, 'view', deskview.Handler.view)
        self.server = self.serve(self.desk_port, directory.name)
        self.sid = deskview.Handler.view.signins.add(None, 'watcher', 'member', kind='view')
        self.stdout = Printed()
        patcher = patch('sys.stdout', self.stdout)
        patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, status_port, state_dir):
        config = deskview.Config({'tenant': 'example', 'origin': 'https://desk.example', 'state_dir': state_dir,
                                  'store': 'http://127.0.0.1:1', 'desk': {'host': '127.0.0.1', 'status_port': status_port,
                                                                         'view_port': 1, 'control_port': 1}})
        server = deskview.serve(config, '127.0.0.1', 0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def open_stream(self):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        self.addCleanup(connection.close)
        connection.request('GET', '/api/desk/events', headers={'Cookie': f'{deskview.COOKIE}={self.sid}'})
        response = connection.getresponse()
        self.addCleanup(response.close)
        return connection, response

    def events_lines(self, decisions, seconds=5.0):
        """The view's printed desk_events lines, once one with a decision in `decisions` is there; time left out."""
        def lines():
            printed = [json.loads(text) for text in self.stdout.lines()]
            return [{k: v for k, v in line.items() if k != 'time'} for line in printed if line.get('event') == 'desk_events']

        with self.stdout.changed:
            self.stdout.changed.wait_for(lambda: any(line['decision'] in decisions for line in lines()), timeout=seconds)
        return lines()

    def test_desk_failing_mid_stream_is_logged_as_a_desk_failure(self):
        """The real desk sends its first frame, then nothing for longer than the view waits.

        deskd's own stream sends a keep-alive only every 15 s, so with the view's
        wait set to half a second here the desk is, to the view, a stalled stream.
        """
        with patch.object(deskview, 'DESK_EVENTS_SECONDS', 0.5):
            _, response = self.open_stream()
            self.assertEqual(response.status, 200)
            self.assertRegex(response.readline(), rb'^id: [0-9]+\n$')
            self.assertEqual(response.readline(), b'data: changed\n')
            self.assertEqual(response.readline(), b'\n')
            first_frame = time.monotonic()
            self.assertEqual(response.read(), b'')
            ended = time.monotonic()
            lines = self.events_lines({'desk_failed'})
        self.assertGreaterEqual(ended - first_frame, 0.4)
        self.assertEqual(lines, [{'event': 'desk_events', 'decision': 'desk_failed', 'error': 'TimeoutError'}])

    def test_desk_closing_mid_stream_is_logged_as_the_desk_closing(self):
        """The desk's stream never ends by itself (desk/deskd.py Board.stream); here it does."""
        def one_frame_then_close(handler, shared=False):
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream')
            handler.end_headers()
            handler.wfile.write(b'id: 1\ndata: changed\n\n')
            handler.close_connection = True

        with patch.object(self.board, 'stream', one_frame_then_close):
            _, response = self.open_stream()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.readline(), b'id: 1\n')
            self.assertEqual(response.read(), b'data: changed\n\n')
            lines = self.events_lines({'desk_closed'})
        self.assertEqual(lines, [{'event': 'desk_events', 'decision': 'desk_closed'}])

    def test_browser_leaving_is_logged_as_a_disconnect(self):
        """The relay ends with the browser: no desk-side line follows, even past the view's wait.

        The view's wait is cut to 1 s here; while the browser is there the desk
        sends a frame every 0.1 s. Had the view kept reading the desk after the
        browser left, the desk's silence afterwards would log `desk_failed`.
        """
        def closed():
            return any(line['decision'] == 'browser_closed' for line in self.events_lines({'browser_closed'}, seconds=0.1))

        with patch.object(deskview, 'DESK_EVENTS_SECONDS', 1.0):
            connection, response = self.open_stream()
            self.assertEqual(response.status, 200)
            self.assertRegex(response.readline(), rb'^id: [0-9]+\n$')
            response.close()
            connection.sock and connection.sock.shutdown(socket.SHUT_RDWR)
            connection.close()
            deadline = time.monotonic() + 5
            while not closed() and time.monotonic() < deadline:
                self.board.say('a reply nobody reads')
            self.assertTrue(closed())
            time.sleep(1.5)     # past the view's wait, with the desk now silent
        lines = self.events_lines(set(), seconds=0)
        self.assertEqual(lines, [{'event': 'desk_events', 'decision': 'browser_closed'}])
        self.assertNotIn('desk_failed', self.stdout.getvalue())

    def test_unreachable_desk_is_logged(self):
        with socket.socket() as spare:
            spare.bind(('127.0.0.1', 0))
            closed_port = spare.getsockname()[1]
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.server = self.serve(closed_port, directory.name)
        self.sid = deskview.Handler.view.signins.add(None, 'watcher', 'member', kind='view')
        _, response = self.open_stream()
        self.assertEqual(response.status, 502)
        lines = self.events_lines({'desk_unreachable'})
        self.assertEqual(lines, [{'event': 'desk_events', 'decision': 'desk_unreachable', 'error': 'ConnectionRefusedError'}])

    def test_desk_refusing_the_stream_is_logged(self):
        """A desk from before the stream answers 404 (test_view_events.py records it)."""
        with patch.object(self.board, 'stream', lambda handler, shared=False: handler.send_error(404)):
            _, response = self.open_stream()
            self.assertEqual(response.status, 502)
            lines = self.events_lines({'desk_refused'})
        self.assertEqual(lines, [{'event': 'desk_events', 'decision': 'desk_refused', 'status': 404}])


if __name__ == '__main__':
    unittest.main()
