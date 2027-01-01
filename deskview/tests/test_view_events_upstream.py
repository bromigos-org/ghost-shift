"""The view's relay of the desk's change signals, when the desk's side breaks.

A desk that resets the stream, ends it, or answers what HTTP cannot parse, is logged
as the desk's failure (ticket 5141: deskview.py had treated it like a closed browser
tab). A person who closes the tab is not a failure: it leaves only `browser_closed`,
never a desk-side line (the names are those of test_view_events_ends.py).

The broken desk is a raw socket on loopback that writes real bytes; the relay
parses them with the same http.client it uses against the real desk
(desk/deskd.py `Board.stream`), so every error here is one http.client raises.
"""

import http.client
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / 'desk')]
import deskd
import deskview

HEAD = b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\n'


class BrokenDesk:
    """One connection: read the request, write `script`'s parts, then end as told."""

    def __init__(self, test, parts, end='close'):
        self.listener = socket.create_server(('127.0.0.1', 0))
        test.addCleanup(self.listener.close)
        self.port = self.listener.getsockname()[1]
        self.parts, self.end = parts, end
        self.go = threading.Event()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        connection, _ = self.listener.accept()
        with connection:
            connection.recv(65536)
            for part in self.parts:
                if part is None:
                    self.go.wait(5)       # hold until the test has read what came before
                    continue
                connection.sendall(part)
            if self.end == 'reset':
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))


class Relay(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.lines = []
        logged = patch.object(deskview, 'log', lambda **line: self.lines.append(line))
        logged.start()
        self.addCleanup(logged.stop)
        self.finished = threading.Event()
        relay = deskview.Handler.desk_events

        def watched(handler):
            try:
                return relay(handler)
            finally:
                self.finished.set()

        events = patch.object(deskview.Handler, 'desk_events', watched)
        events.start()
        self.addCleanup(events.stop)
        self.addCleanup(setattr, deskview.Handler, 'view', deskview.Handler.view)

    def view(self, status_port):
        config = deskview.Config({'tenant': 'example', 'origin': 'https://desk.example', 'state_dir': self.directory,
                                  'store': 'http://127.0.0.1:1', 'desk': {'host': '127.0.0.1', 'status_port': status_port,
                                                                         'view_port': 1, 'control_port': 1}})
        server = deskview.serve(config, '127.0.0.1', 0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        sid = deskview.Handler.view.signins.add(None, 'watcher', 'member', kind='view')
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        self.addCleanup(connection.close)
        connection.request('GET', '/api/desk/events', headers={'Cookie': f'{deskview.COOKIE}={sid}'})
        return connection, connection.getresponse()

    def decided(self, *decisions):
        return [line for line in self.lines if line.get('decision') in decisions]

    def desk_side(self):
        return self.decided('desk_failed', 'desk_unreachable', 'desk_closed', 'invalid_frame', 'desk_refused')

    def test_reset_mid_stream_is_logged(self):
        desk = BrokenDesk(self, [HEAD + b'\r\n', b'id: 1\ndata: changed\n\n', None], end='reset')
        _, response = self.view(desk.port)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.readline(), b'id: 1\n')
        self.assertEqual(response.readline(), b'data: changed\n')
        self.assertEqual(response.readline(), b'\n')
        desk.go.set()
        self.assertEqual(response.read(), b'')
        self.assertTrue(self.finished.wait(5))
        self.assertEqual(self.desk_side(), [{'event': 'desk_events', 'decision': 'desk_failed', 'error': 'ConnectionResetError'}])
        self.assertEqual(self.decided('browser_closed'), [])

    def test_unparsable_chunk_mid_stream_is_logged(self):
        """http.client 3.12 reads a bad chunk size as the end of the body, not an error."""
        frame = b'id: 1\ndata: changed\n\n'
        desk = BrokenDesk(self, [HEAD + b'Transfer-Encoding: chunked\r\n\r\n', b'%x\r\n%s\r\n' % (len(frame), frame), None,
                                 b'not-a-size\r\n'])
        _, response = self.view(desk.port)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.readline(), b'id: 1\n')
        self.assertEqual(response.readline(), b'data: changed\n')
        self.assertEqual(response.readline(), b'\n')
        desk.go.set()
        self.assertEqual(response.read(), b'')
        self.assertTrue(self.finished.wait(5))
        self.assertEqual(len(self.desk_side()), 1, self.lines)
        self.assertEqual(self.decided('browser_closed'), [])

    def test_unparsable_answer_before_stream_is_logged_and_502(self):
        desk = BrokenDesk(self, [b'this is not http\r\n\r\n'])
        _, response = self.view(desk.port)
        self.assertEqual(response.status, 502)
        self.assertTrue(self.finished.wait(5))
        self.assertEqual(self.desk_side(), [{'event': 'desk_events', 'decision': 'desk_unreachable', 'error': 'BadStatusLine'}])

    def test_closed_tab_is_quiet(self):
        board = deskd.Board(self.directory, deskd.Call(self.directory))
        desk = deskd.serve_status(board, '127.0.0.1', port=0)
        self.addCleanup(desk.server_close)
        self.addCleanup(desk.shutdown)
        connection, response = self.view(desk.server_port)
        self.assertEqual(response.status, 200)
        self.assertRegex(response.readline(), rb'^id: [0-9]+\n$')
        self.assertEqual(response.readline(), b'data: changed\n')
        self.assertEqual(response.readline(), b'\n')
        response.close()
        connection.close()
        deadline = time.monotonic() + 10
        while not self.finished.is_set() and time.monotonic() < deadline:
            board.say('A reply nobody reads')
            self.finished.wait(0.05)
        self.assertTrue(self.finished.is_set())
        self.assertEqual(self.desk_side(), [])
        self.assertEqual(self.decided('browser_closed'), [{'event': 'desk_events', 'decision': 'browser_closed'}])


if __name__ == '__main__':
    unittest.main()
