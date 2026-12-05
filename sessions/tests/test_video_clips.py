"""Clips on a page (docs/pages.md, "Clips"): videos and
their posters a run carried into company storage, written on the page with
a caption, a score, a detail line and the pair each stands in; never a link
outside. The live read gives each clip's stored files by key and, once
recorded, by id; another company's file is never shown; the store's
`renders/<id>` serves a stored clip as it serves a picture. The shape tests
need no database; the rest needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, fleet_event  # noqa: E402

CLIPS = [
    {"video": "bromigos/880-1/dancer-seedance.mp4", "poster": "bromigos/880-1/dancer-seedance.png", "caption": "Seedance", "score": 8.6,
     "detail": "12 credits a clip · anatomy pass", "pair": "A dancer turning"},
    {"video": "bromigos/880-1/dancer-trial.mp4", "poster": "bromigos/880-1/dancer-trial.png", "caption": "The trial model", "score": 8.5,
     "detail": "5 credits a clip · anatomy pass", "pair": "A dancer turning"},
]
WIDGET = {"id": "pairs", "kind": "video", "title": "Side by side", "size": "large", "hint": "The same prompt on both models", "options": {"items": CLIPS}}


def same(text: str) -> str:
    return text


class Shape(unittest.TestCase):
    def test_clips_as_written(self):
        widget = P.check_widget(WIDGET, same)
        self.assertEqual(widget["options"]["items"], CLIPS)

    def test_what_a_clip_refuses(self):
        one = CLIPS[0]
        for item, reason in (({**one, "video": "https://storage.example.com/a.mp4"}, "widget_pairs_clip_video_not_a_stored_file"),
                             ({**one, "video": "bromigos/880-1/a.mov"}, "widget_pairs_clip_video_not_a_stored_file"),
                             ({**one, "poster": "bromigos/880-1/a.mp4"}, "widget_pairs_clip_poster_not_a_stored_file"),
                             ({**one, "score": "high"}, "widget_pairs_clip_score_not_valid"),
                             ({**one, "autoplay": True}, "widget_pairs_clip_not_valid"),
                             ({k: v for k, v in one.items() if k != "caption"}, "widget_pairs_clip_caption_required")):
            with self.assertRaises(P.Invalid) as caught:
                P.check_widget({**WIDGET, "options": {"items": [item]}}, same)
            self.assertTrue(caught.exception.reason.startswith(reason.rsplit("_required", 1)[0]), (caught.exception.reason, reason))
        for items in ([], [one] * (P.MAX_CLIPS + 1), None):
            with self.assertRaises(P.Invalid):
                P.check_widget({**WIDGET, "options": {"items": items}}, same)
        with self.assertRaises(P.Invalid):
            P.check_widget({**WIDGET, "source": {"name": "admin.x"}}, same)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Live(T.DatabaseCase):
    def test_a_page_of_clips_with_their_ids_and_the_renders_route(self):
        bromigos = self.config.tenants["bromigos"]
        files = [("dancer-seedance.mp4", "bromigos/880-1/dancer-seedance.mp4"), ("dancer-seedance.png", "bromigos/880-1/dancer-seedance.png")]
        events = [fleet_event(key="8801/1", anchor="github:42#8801")]
        for n, (name, key) in enumerate(files, 2):
            events.append(fleet_event(type_="artifact.recorded", key=f"8801/{n}", anchor="github:42#8801", **{"class": "work"},
                                      payload={"repo": "app", "issue": 8801, "bucket": "agent-media", "key": key, "name": name, "kind": "clip",
                                               "bytes": 900000, "sha256": "d" * 64}))
        status, answer = self.post(events)
        self.assertEqual(status, 200, answer)
        video_id, poster_id = (r.get("artifact_id") for r in answer["receipts"][1:])
        self.assertTrue(video_id and poster_id, answer)
        theirs = {**CLIPS[1], "video": "example-co/1-1/x.mp4"}
        body = {"schema": 1, "key": "d" * 32, "name": "trial", "title": "Cheaper than Seedance",
                "widgets": [{**WIDGET, "options": {"items": [CLIPS[0], CLIPS[1], theirs]}}]}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, page)
        clips = page["widgets"][0]["reading"]["data"]["clips"]
        self.assertEqual(len(clips), 2, "another company's file is never shown")
        self.assertEqual((clips[0]["video_id"], clips[0]["poster_id"], clips[1]["video_id"]), (video_id, poster_id, None))
        self.assertEqual(self.store.render_file(bromigos, video_id)[0], 200, "a stored clip, by id, as a picture is")


if __name__ == "__main__":
    unittest.main()
