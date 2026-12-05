"""A line of work's Status (sessions/linestatus.py; the desktop's per-line
Status tab): GET /v1/t/{t}/lines/repo:<name>/status from the store's own
events and sessions.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import linestatus  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, OWNER, fleet_event  # noqa: E402


class Keys(unittest.TestCase):
    def test_a_repositorys_line(self):
        self.assertEqual(linestatus.repo_of_key("repo:desktop-app"), "desktop-app")
        for bad in ("desktop-app", "repo:", "repo:../x", "tracker:SBX", None):
            self.assertIsNone(linestatus.repo_of_key(bad))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LineStatusTest(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        anchor = "github:42#8100"
        now = S.datetime.now(S.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        def state_key(anchor_, n):
            return f"state/{S.ids.session_id(S.ids.tenant_id('bromigos'), anchor_)}/{n:064x}"
        events = [
            fleet_event(type_="state.changed", key="s1", anchor=anchor, occurred_at=now, source={"adapter": "feed", "key": state_key(anchor, 1)},
                        payload={"repo": "app", "issue": 8100, "lane": "working", "phrase": "Writing", "next_actor": "ghost",
                                 "url": "https://github.com/bromigos-org/app/issues/8100"}),
            fleet_event(type_="ghost.assigned", key="8100/2", anchor=anchor, occurred_at=now,
                        payload={"repo": "app", "issue": 8100, "id": "fandroid", "roster": "public", "assigned_by": "rotation", "identity_version": "a" * 40}),
            fleet_event(type_="pr.opened", key="pr/42/474/opened", anchor=anchor, occurred_at=now, source={"adapter": "gh-pr", "key": "pr/42/474/opened"},
                        payload={"repo": "app", "issue": 8100, "pr": 474, "title": "Strip debug symbols", "display": "bromigos-org/app#474",
                                 "url": "https://github.com/bromigos-org/app/pull/474"}),
            fleet_event(type_="state.changed", key="s2", anchor="github:42#8101", occurred_at=now, source={"adapter": "feed", "key": state_key("github:42#8101", 2)},
                        payload={"repo": "other", "issue": 8101, "lane": "working", "phrase": "Writing", "next_actor": "ghost"}),
        ]
        status, answer = cls.post(cls, events)
        assert status == 200, answer

    def read(self, key, query=""):
        answer = self.reader.handle("GET", f"/v1/t/bromigos/lines/{key}/status{query}", {"authorization": f"Bearer {KEYS.token(sub=OWNER)}"}, "192.0.2.4", b"")
        return answer[0], answer[1]

    def test_the_lines_status_in_the_desktops_shape(self):
        status, answer = self.read("repo:app")
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["schema"], answer["line"]), (1, "repo:app"))
        (ticket,) = answer["tickets"]
        self.assertEqual((ticket["ref"], ticket["state"]), ("app#8100", "Writing"))
        (pull,) = answer["prs"]
        self.assertEqual((pull["number"], pull["state"], pull["url"]), (474, "open", "https://github.com/bromigos-org/app/pull/474"))
        self.assertEqual(answer["repo_url"], "https://github.com/bromigos-org/app")
        self.assertEqual(answer["merged_week"], {"count": 0, "items": []})
        self.assertEqual([w["ghost"] for w in answer["working"]], ["fandroid"], "who works on it")
        self.assertIsNone(answer["release"])
        self.assertNotIn("other", json.dumps(answer["tickets"]), "another repository's work is not this line's")

    def test_a_key_that_is_not_a_repositorys_line(self):
        self.assertEqual(self.read("tracker:SBX")[0], 404)
        self.assertEqual(self.read("repo:app", "?x=1")[0], 400)


if __name__ == "__main__":
    unittest.main()
