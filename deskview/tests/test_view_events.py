"""The real desk and signed-in view on loopback, and the page on their replies."""

import http.client
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / 'desk')]
import deskd
import deskview


class ViewEvents(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        call = deskd.Call(directory.name)
        call.mode = 'sign_in'
        self.board = deskd.Board(directory.name, call)
        desk = deskd.serve_status(self.board, '127.0.0.1', port=0)
        self.addCleanup(desk.server_close)
        self.addCleanup(desk.shutdown)
        config = deskview.Config({'tenant': 'example', 'origin': 'https://desk.example', 'state_dir': directory.name,
                                  'store': 'http://127.0.0.1:1', 'desk': {'host': '127.0.0.1', 'status_port': desk.server_port,
                                                                         'view_port': 1, 'control_port': 1}})
        self.addCleanup(setattr, deskview.Handler, 'view', deskview.Handler.view)
        self.server = deskview.serve(config, '127.0.0.1', 0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.signins = deskview.Handler.view.signins

    def get(self, path, sid=''):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        connection.request('GET', path, headers={'Cookie': f'{deskview.COOKIE}={sid}'})
        response = connection.getresponse()
        self.addCleanup(response.close)
        return response

    def test_stream_requires_signin_and_grants_receive_no_chat(self):
        path = '/api/desk/events'
        self.assertEqual(self.get(path).status, 401)
        expired = self.signins.add(None, 'watcher', 'member', kind='view', seconds=0)
        self.assertEqual(self.get(path, expired).status, 401)
        sid = self.signins.add(None, 'watcher', 'member', kind='view')
        self.assertEqual(self.get('/api/chat', sid).status, 403)
        response = self.get(path, sid)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader('Content-Type'), 'text/event-stream')
        for text in ('', 'Private reply'):
            if text:
                self.board.say(text)
            self.assertRegex(response.readline(), rb'^id: [0-9]+\n$')
            self.assertEqual(response.readline(), b'data: changed\n')
            self.assertEqual(response.readline(), b'\n')
        self.signins.drop(sid)
        self.board.set_state('working')
        self.assertEqual(response.read(), b'')
        self.assertEqual(self.get(path, sid).status, 401)

    def test_signout_during_frame_prevents_delivery(self):
        """Sign out as the relay reads the real desk frame's final newline."""
        sid = self.signins.add(None, 'watcher', 'member', kind='view')
        readline = http.client.HTTPResponse.readline

        def sign_out_on_boundary(response, limit=-1):
            line = readline(response, limit)
            if line == b'\n':
                self.signins.drop(sid)
                self.board.set_state('working')
            return line

        with patch.object(http.client.HTTPResponse, 'readline', sign_out_on_boundary):
            response = self.get('/api/desk/events', sid)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), b'')
        self.assertIsNone(self.signins.find(sid))

    def test_viewer_can_read_status_and_chat_from_a_pre_stream_desk(self):
        """GET /events on loopback, 2026-12-22, 9739912 desk/deskd.py:3498-3514:
        404 Not Found, text/html;charset=utf-8. Keep the real status and replies handlers.
        """
        sid = self.signins.add(None, 'member', 'member')
        requests = []

        def missing_route(handler):
            requests.append((handler.command, handler.path, 'Cookie' in handler.headers, 'Authorization' in handler.headers))
            handler.send_error(404)

        with patch.object(self.board, 'stream', missing_route):
            self.assertEqual(self.get('/api/desk/events', sid).status, 502)
            self.assertEqual(requests, [('GET', '/events', False, False)])
            self.board.set_state('working')
            self.board.say('A reply')
            self.assertEqual(json.load(self.get('/api/desk', sid))['desk']['state'], 'working')
            replies = json.load(self.get('/api/chat?reply=0&message=0', sid))['replies']
            self.assertEqual([reply['text'] for reply in replies], ['A reply'])
            self.assertEqual(json.load(self.get('/api/chat?reply=1&message=0', sid))['replies'], [])

    def test_page_follows_changes_without_idle_reads_or_duplicate_replies(self):
        sid = self.signins.add(None, 'member', 'member')

        def read(path):
            response = self.get(path, sid)
            self.assertEqual(response.status, 200)
            return json.load(response)

        self.board.set_state('listening')
        self.board.set_seat('signed_in')
        initial = read('/api/desk')
        empty = read('/api/chat?reply=0&message=0')
        self.board.set_state('working')
        self.board.say('New reply')
        replies = read('/api/chat?reply=0&message=0')
        frames = {'me': read('/api/me'), 'doctor': read('/api/doctor'), 'initial': initial, 'changed': read('/api/desk'),
                  'empty': empty, 'replies': replies,
                  'caughtUp': read('/api/chat?reply=1&message=0')}
        core = self.root / 'novnc' / 'core'
        core.mkdir(parents=True)
        shutil.copy(HERE / 'js' / 'rfb_stand_in.js', core / 'rfb.js')
        shutil.copy(HERE.parent / 'static' / 'view.js', self.root)
        (self.root / 'package.json').write_text('{"type":"module"}')
        done = subprocess.run(['node', HERE / 'js' / 'events.mjs', (self.root / 'view.js').as_uri()],
                              input=json.dumps(frames), text=True, capture_output=True, timeout=15)
        self.assertEqual(done.returncode, 0, done.stderr)
