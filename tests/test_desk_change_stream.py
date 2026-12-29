"""The desk's resumable stream of desk-local changes (`GET /changes` on the status port), read over real HTTP on loopback."""

import http.client
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'desk'))
import deskd


class DeskChangeStream(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.board = deskd.Board(directory.name, deskd.Call(directory.name))
        self.server = deskd.serve_status(self.board, '127.0.0.1', port=0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def subscribe(self, last=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        headers = {'Accept': 'text/event-stream'}
        if last is not None:
            headers['Last-Event-ID'] = last
        connection.request('GET', '/changes', headers=headers)
        response = connection.getresponse()
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader('Content-Type'), 'text/event-stream')
        return response

    def event(self, response):
        """One whole event as the browser's EventSource reads it: (id, event, payload)."""
        cursor = response.readline().decode().rstrip('\n')
        self.assertRegex(cursor, r'^id: [0-9a-f]{12}:[0-9]+$')
        kind = response.readline().decode().rstrip('\n')
        self.assertIn(kind, ('event: change', 'event: reset'))
        data = response.readline().decode().rstrip('\n')
        self.assertTrue(data.startswith('data: '), data)
        self.assertEqual(response.readline(), b'\n')
        return cursor[4:], kind[7:], json.loads(data[6:])

    def test_a_new_reader_starts_from_the_whole_current_state(self):
        self.board.set_state('working')
        self.board.set_seat('signed_in')
        self.board.say('Hello, call', who='Ana')
        cursor, kind, payload = self.event(self.subscribe())
        self.assertEqual(kind, 'reset')
        # Written out from what this test did, not read back from the board: the state and seat it set,
        # one reply (number 1), and three changes after the board's own first write (revision 1).
        self.assertEqual(payload['status'], {
            'schema': 1, 'desk': 'VECTOR', 'state': 'working', 'date': self.board.call.date, 'repo': '', 'issue': 0,
            'business': '', 'last': 1, 'decisions': 0, 'artifacts': 0, 'mode': 'call', 'seat': 'signed_in',
            'seat_email': '', 'wheel': {'held': False}})
        self.assertEqual([(r['n'], r['who'], r['text']) for r in payload['replies']], [(1, 'Ana', 'Hello, call')])
        self.assertEqual(payload['revision'], 4)
        self.assertTrue(cursor.endswith(':4'), cursor)

    def test_each_change_carries_only_what_changed(self):
        self.board.set_state('waiting')
        response = self.subscribe()
        self.event(response)
        self.board.set_state('working')
        _, kind, payload = self.event(response)
        self.assertEqual(kind, 'change')
        self.assertEqual(payload['changed'], {'state': 'working'})
        self.assertNotIn('replies', payload)
        self.board.set_seat('signed_in')
        self.assertEqual(self.event(response)[2]['changed'], {'seat': 'signed_in'})
        self.board.set_wheel({'by': 'Host', 'since': '2026-12-25T10:00:00Z'})
        self.assertEqual(self.event(response)[2]['changed'], {'wheel': {'held': True, 'by': 'Host', 'since': '2026-12-25T10:00:00Z'}})
        number = self.board.say('Private reply', who='Ana')
        _, _, payload = self.event(response)
        self.assertEqual(payload['changed'], {'last': number})
        self.assertEqual([(r['n'], r['who'], r['text']) for r in payload['replies']], [(number, 'Ana', 'Private reply')])
        # A batch of incoming notes changes no status: the change says so, and nothing else.
        self.board.changed(chat=True)
        _, _, payload = self.event(response)
        self.assertEqual(payload['changed'], {})
        self.assertIs(payload['chat'], True)
        self.assertNotIn('replies', payload)
        # The revision in the payload is the one in the cursor, and both only grow.
        cursor, _, payload = self.event(self.subscribe())
        self.assertEqual(int(cursor.split(':')[1]), payload['revision'])

    def test_reconnect_replays_missed_changes(self):
        response = self.subscribe()
        self.board.set_state('working')
        cursor, _, _ = self.event(response)   # the reset may already show it; the cursor is what counts
        if self.board.revision != int(cursor.split(':')[1]):
            cursor, _, _ = self.event(response)
        response.close()
        self.board.set_seat('signed_out')
        first = self.board.say('While you were away')
        self.board.set_state('presenting')
        again = self.subscribe(cursor)
        missed = [self.event(again) for _ in range(3)]
        self.assertEqual([k for _, k, _ in missed], ['change'] * 3)
        self.assertEqual([p['changed'] for _, _, p in missed], [{'seat': 'signed_out'}, {'last': first}, {'state': 'presenting'}])
        self.assertEqual(missed[1][2]['replies'][0]['text'], 'While you were away')
        revisions = [int(c.split(':')[1]) for c, _, _ in missed]
        self.assertEqual(revisions, sorted(revisions))
        self.assertEqual(revisions[-1], self.board.revision)
        # Up to date: the reader hears the next change, and nothing it already had.
        self.board.set_seat('signed_in')
        self.assertEqual(self.event(again)[2]['changed'], {'seat': 'signed_in'})

    def test_cursor_it_cannot_honour_gets_a_reset(self):
        self.board.set_state('working')
        self.board.say('Before the reconnect')
        current, _, _ = self.event(self.subscribe())
        boot, _, number = current.partition(':')
        self.assertEqual(number, '3')
        for last in ('0123456789ab:1', f'{boot}:8', f'{boot}:x', 'nonsense', ''):
            with self.subTest(last=last):
                cursor, kind, payload = self.event(self.subscribe(last))
                # A whole fresh start at this run's own current cursor, never the asked-for one replayed.
                self.assertEqual(kind, 'reset')
                self.assertEqual(cursor, f'{boot}:3')
                self.assertEqual(payload['revision'], 3)
                self.assertEqual((payload['status']['state'], payload['status']['last']), ('working', 1))
                self.assertEqual([r['text'] for r in payload['replies']], ['Before the reconnect'])

    def test_a_cursor_this_run_never_handed_out_gets_a_reset(self):
        # The board's own first write is revision 1, so this run never handed out revision 0; a
        # cursor must be a bounded run of ASCII digits (5,000 digits, other scripts' digits and a
        # sign are malformed), and each of these gets the same fresh start as any other it cannot honour.
        self.board.set_state('working')
        current, _, _ = self.event(self.subscribe())
        boot, _, number = current.partition(':')
        self.assertEqual(number, '2')
        for last in (f'{boot}:0', f'{boot}:' + '9' * 5000, f'{boot}:' + '0' * 30 + '2',
                     f'{boot}:\u00b2', f'{boot}:-1', f'{boot}:+2', f'{boot}: 2'):
            with self.subTest(last=last[:40]):
                cursor, kind, payload = self.event(self.subscribe(last))
                self.assertEqual(kind, 'reset')
                self.assertEqual(cursor, f'{boot}:2')
                self.assertEqual(payload['status']['state'], 'working')
        # The same run's real cursors still resume: the first one it handed out included.
        self.board.set_state('presenting')
        _, kind, payload = self.event(self.subscribe(f'{boot}:1'))
        self.assertEqual((kind, payload['changed']), ('change', {'state': 'working'}))

    def test_a_cursor_older_than_the_kept_changes_gets_a_reset(self):
        with patch.object(deskd, 'CHANGE_LOG', 3):
            old, _, _ = self.event(self.subscribe())
            for state in ('a', 'b', 'c', 'd', 'e'):
                self.board.set_state(state)
            _, kind, payload = self.event(self.subscribe(old))
        self.assertEqual(kind, 'reset')
        self.assertEqual(payload['status']['state'], 'e')

    def test_a_desk_that_has_not_changed_since_the_cursor_sends_nothing_until_it_does(self):
        self.board.set_state('working')
        cursor, _, _ = self.event(self.subscribe())
        again = self.subscribe(cursor)
        self.board.say('Next')
        cursor_after, kind, payload = self.event(again)
        self.assertEqual(kind, 'change')
        self.assertEqual(payload['replies'][0]['text'], 'Next')
        self.assertGreater(int(cursor_after.split(':')[1]), int(cursor.split(':')[1]))


if __name__ == '__main__':
    unittest.main()
