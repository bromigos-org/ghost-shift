"""What a card asks someone to look at (docs/sessions.md, "What to look at"; EXAMPLE-1220): a request carries up to six
pictures, clips or pages, each with its caption and the option it shows; the read gives each one as a surface draws it
inside the card (a stored file by its id once recorded, a page by its title when the reader may open it), and the card
carries them above its choices. Needs a Postgres (SESSIONS_TEST_DSN) beyond the shape's checks."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import test_requests as R  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, fleet_event  # noqa: E402

ANCHOR = "github:42#4310"
OPTIONS = [{"id": "a", "label": "Option A", "effect": "ship the dark rail", "kind": "choose"},
           {"id": "b", "label": "Option B", "effect": "ship the glass rail", "kind": "choose"}]
LOOK = [{"kind": "picture", "key": "bromigos/555-1/rail-a.png", "caption": "A: the dark rail", "option": "a"},
        {"kind": "picture", "key": "bromigos/555-1/rail-b.png", "caption": "B: the glass rail", "option": "b"},
        {"kind": "clip", "key": "bromigos/555-1/rail-b-hover.webm", "caption": "B on hover", "option": "b"}]


class Shape(unittest.TestCase):
    def payload(self, look, options=OPTIONS):
        S._request_payload("request.opened", {"category": "design", "question": "Which rail?", "options": options, "expires_at": "2026-12-03T00:00:00Z",
                                              "look": look})

    def test_only_stored_files_and_pages(self):
        self.payload(LOOK)
        for look, why in (([{"kind": "picture", "key": "https://example.com/a.png", "caption": "x"}], "a web address"),
                          ([{"kind": "picture", "key": "bromigos/555-1/a.svg", "caption": "x"}], "an svg"),
                          ([{"kind": "clip", "key": "bromigos/555-1/a.png", "caption": "x"}], "a picture named a clip"),
                          ([{"kind": "page", "page": "pg_nope", "caption": "x"}], "not a page id"),
                          ([{"kind": "page", "page": "pg_" + "a" * 26, "key": "bromigos/555-1/a.png", "caption": "x"}], "both"),
                          ([{"kind": "picture", "key": "bromigos/555-1/a.png", "caption": "x", "option": "c"}], "not an option"),
                          ([{"kind": "film", "key": "bromigos/555-1/a.png", "caption": "x"}], "unknown kind"),
                          (LOOK * 3, "too many")):
            with self.subTest(why=why), self.assertRaises(S.Invalid):
                self.payload(look)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Card(R.RequestCase):
    def test_a_design_question_shows_what_it_asks_about(self):
        receipt = self.open_request("look1", anchor=ANCHOR, category="design", options=OPTIONS, look=LOOK)
        ref = receipt["short_id"] if "short_id" in receipt else receipt["request"]["short_id"]
        status, req = self.get_as(f"/v1/t/bromigos/requests/{ref}")
        self.assertEqual(status, 200, req)
        self.assertEqual([(i["kind"], i["caption"], i["option"], i["ready"]) for i in req["look"]],
                         [("picture", "A: the dark rail", "a", False), ("picture", "B: the glass rail", "b", False), ("clip", "B on hover", "b", False)],
                         "a file the store has not recorded yet says so, with no address")
        self.assertEqual(req["card"]["look"], req["look"], "the card carries them above its choices")
        # The run's files are recorded: each now opens by its id through the store.
        status, answer = self.post([fleet_event(type_="artifact.recorded", key="4310/9", anchor=ANCHOR, **{"class": "work"},
                                                payload={"repo": "app", "issue": 4310, "bucket": "agent-media", "key": "bromigos/555-1/rail-a.png",
                                                         "name": "rail-a.png", "kind": "render", "bytes": 1200, "sha256": "d" * 64})])
        self.assertEqual(status, 200, answer)
        first = self.get_as(f"/v1/t/bromigos/requests/{ref}")[1]["look"][0]
        self.assertTrue(first["ready"] and first["artifact_id"].startswith("art_"), first)
        self.assertEqual(first["url"], f"/v1/t/bromigos/renders/{first['artifact_id']}")
        self.assertEqual(self.get_as(f"/v1/t/bromigos/requests/{ref}", sub=MEMBER)[1]["look"][0]["ready"], True, "members see it too")

    def test_another_companys_file_is_refused(self):
        status, answer = self.ghost_post([R.ask(key="look2", anchor=ANCHOR, category="design", options=OPTIONS,
                                                look=[{"kind": "picture", "key": "example-co/1-1/theirs.png", "caption": "theirs"}])], anchor=ANCHOR)
        self.assertEqual(answer["receipts"][0]["status"], "refused", answer)


if __name__ == "__main__":
    unittest.main()
