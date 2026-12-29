"""One malformed meeting edge never hides a page's valid meetings.

The store checks a meeting ref only when a link is written
(sessions/links.py:76 and `check_node`); its graph read returns each edge's
stored `from_ref` as it is (sessions/links.py:229, `_graph` rows), so a row
written before that check, or by hand, reaches the view unchecked. This
stand-in answers the store's real graph shape with such rows beside a valid
meeting.
"""

import tempfile
import threading
import unittest

import test_deskview as base
import deskview
import test_page_meetings as meetings

START = meetings.START
PAGE = meetings.PAGE


class Store(meetings.Store):
    def _send(self, status, body, *args, **kwargs):
        if status == 200 and isinstance(body, dict) and isinstance(body.get("in"), list):
            other = {"session_id": None, "short_id": None, "title": None}
            bad = {"kind": "outcome", "why": "", "by": "tick", "source": None, "since": "2026-12-02T15:00:00Z"}
            body = {**body, "in": [
                {**bad, "from": {"kind": "meeting", "ref": "calendar/noatsign", **other}},
                {**bad, "from": {"kind": "meeting", "ref": "calendar/emptystart@", **other}},
                {**bad, "from": {"kind": "meeting", "ref": None, **other}},
                *body["in"],
            ]}
        return super()._send(status, body, *args, **kwargs)


class MalformedMeetingLink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        state = tempfile.TemporaryDirectory()
        cls.addClassCleanup(state.cleanup)
        store = base.serve(Store)
        cls.addClassCleanup(store.server_close)
        cls.addClassCleanup(store.shutdown)
        config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{store.server_port}",
            "origin": "https://desk.example", "desk": {"host": "127.0.0.1"},
            "state_dir": state.name, "secure_cookie": False,
        })
        server = deskview.serve(config, host="127.0.0.1", port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.port = server.server_port

    request = base.ViewTest.request
    sign_in = base.ViewTest.sign_in

    def test_bad_meeting_ref_keeps_the_valid_meetings(self):
        _, _, member = self.sign_in(base.MEMBER_TOKEN)
        status, data, _ = self.request("GET", f"/api/pages/{PAGE}/meetings", cookie=member)
        self.assertEqual(status, 200)
        self.assertEqual(data, {"meetings": [{"role": "outcome", "start": START}]})


if __name__ == "__main__":
    unittest.main()
