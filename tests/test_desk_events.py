"""Read the desk's actual HTTP streams on loopback, without a desktop."""

import http.client
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'desk'))
import deskd


class DeskEvents(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.board = deskd.Board(directory.name, deskd.Call(directory.name))

    def subscribe(self, server):
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection(*server.server_address, timeout=3)
        connection.request('GET', '/events', headers={'Accept': 'text/event-stream'})
        response = connection.getresponse()
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader('Content-Type'), 'text/event-stream')
        return response

    def event(self, response):
        cursor = response.readline().decode().strip()
        self.assertRegex(cursor, r'^id: [0-9]+$')
        data = response.readline().decode().strip()
        self.assertTrue(data.startswith('data: '))
        self.assertEqual(response.readline(), b'\n')
        return int(cursor[4:]), data[6:]

    def test_status_only_signals_changes_even_for_seat_and_wheel(self):
        self.board.hold('Waiting for the call')
        response = self.subscribe(deskd.serve_status(self.board, '127.0.0.1', port=0))
        previous, data = self.event(response)
        self.assertEqual(data, 'changed')
        for change, value in ((self.board.set_state, 'working'), (self.board.say, 'Private reply'),
                              (self.board.set_seat, 'signed_in'), (self.board.set_wheel, {'by': 'Host'}),
                              (self.board.set_wheel, {})):
            change(value)
            current, data = self.event(response)
            self.assertGreater(current, previous)
            self.assertEqual(data, 'changed')
            previous = current

    def test_shared_board_stream_uses_the_filtered_snapshot_and_reconnects(self):
        self.board.say('Company only')
        with patch.object(deskd, 'BOARD_PORT', 0):
            server = deskd.serve_board(self.board)
        response = self.subscribe(server)
        _, data = self.event(response)
        self.assertEqual(json.loads(data)['says'][0]['text'], 'Company only')
        self.board.set_in_call({}, False)
        _, data = self.event(response)
        self.assertEqual(json.loads(data)['state'], 'held')
        self.assertNotIn('Company only', data)
        response.close()
        self.board.set_in_call({}, True)
        self.board.decide('Keep the notes')
        _, latest = self.event(self.subscribe(server))
        self.assertEqual(json.loads(latest), json.loads((Path(self.board.shown) / 'state.json').read_text()))
        self.assertEqual(json.loads(latest)['decisions'], ['Keep the notes'])
