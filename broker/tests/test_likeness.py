"""No real person's likeness in a generated picture or clip (ticket 905;
broker/likeness.py): the media kit's painter and the businesses' generation
acts refuse words that name a real person or ask for a look-alike, before
anything is sent, held or counted; ordinary prompts pass.

Run: python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import likeness  # noqa: E402
import test_acts  # noqa: E402
import test_media  # noqa: E402

REFUSED = (
    "A portrait of Bryan Cranston in a diner",          # a given name and a surname
    "taylor swift on stage",                            # a listed figure, in lower case
    "bill gates giving a talk",
    "Obama shaking hands with a robot",                 # one name
    "Beyoncé dancing in the rain",                      # accents folded
    "EMMA WATSON reading",
    "President Lincoln at a desk",                      # a title
    "Queen Elizabeth waving from a balcony",
    "Dr. Fauci in a lab coat",
    "a man who looks like Zelenskyy",                   # a look-alike, a name the lists do not hold
    "someone resembling Smith from accounting",
    "a lookalike of my boss",
    "a celebrity at a gala",
    "a famous actor on a red carpet",
    "a deepfake of a news anchor",
    "face swap my friend onto a superhero",
    "in the likeness of a news presenter",
)
PASSED = (
    "A lighthouse at dusk",
    "a neon fox dancing on a rooftop at dusk",
    "A woman in a red dress walking her dog in the park",
    "A golden retriever on a beach",
    "Golden Gate Bridge at sunset",
    "a cozy coffee shop in San Francisco",
    "Prince Edward Island coastline",
    "King Street at night in the rain",
    "Austin Street cafe with fairy lights",
    "Rose petals on a wooden table",
    "Swift river current over stones",
    "Gates of a castle in the fog",
    "an old fisherman mending a net, invented character",
)


class Words(unittest.TestCase):
    def test_a_named_person_or_a_look_alike_is_refused(self):
        for prompt in REFUSED:
            with self.subTest(prompt=prompt):
                why = likeness.refusal(prompt)
                self.assertTrue(why.startswith(likeness.REASON), why)

    def test_ordinary_prompts_pass(self):
        for prompt in PASSED:
            with self.subTest(prompt=prompt):
                self.assertEqual(likeness.refusal(prompt), "")

    def test_every_text_is_looked_at(self):
        self.assertTrue(likeness.refusal("a lighthouse", "", None, "Taylor Swift"))
        self.assertEqual(likeness.strings({"prompt": "a", "shots": [{"text": "b"}, 3], "n": 2}), ["a", "b"])

    def test_which_acts_make_pictures_or_clips(self):
        for names in (("generate_video", "make_video"), ("gen_image", "make_image"), ("gen-img", ""), ("create_avatar", "")):
            self.assertTrue(likeness.media_act(*names), names)
        for names in (("draft_post", "draft_in_calendar"), ("boost_post", ""), ("job_status", "")):
            self.assertFalse(likeness.media_act(*names), names)


class Painter(test_media.MediaCase):
    """The media kit's painter: refused with a 400 and its reason, the
    painter never called, no picture counted, the words never logged."""

    def setUp(self):
        super().setUp()
        self.lab = test_media.FakePainter()
        data = json.loads(json.dumps(test_media.MEDIA))
        data["painter"] = test_media.PAINTER
        data["businesses"]["example"]["paint"] = True
        self.broker.media = broker.MediaDesk(broker.parse_media_config(json.dumps(data), test_media.BUSINESSES), self.keys, send=self.lab,
                                             clock=lambda: self.now)
        self.port = broker.MediaPort(desk=self.broker.media, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def order(self, grant, prompt):
        return self.call("POST", "/v1/media/image", grant, json.dumps({"prompt": prompt}).encode(), "application/json")

    def test_a_named_person_never_reaches_the_painter(self):
        grant = self.grant()
        status, answer = self.order(grant, "A portrait of Bryan Cranston")
        self.assertEqual(status, 400)
        self.assertIn("never depict a real person", answer["error"])
        self.assertEqual(self.lab.calls, [], "the painter was not called")
        self.assertEqual((self.media_line()["decision"], self.media_line()["reason"]), ("refused", "likeness"))
        self.assertNotIn("Cranston", json.dumps(self.lines), "the words are not logged")
        self.assertEqual(self.call("GET", "/v1/media/grant", grant)[1]["paints"], 0, "no picture counted")
        self.assertEqual(self.order(grant, "A lighthouse at dusk")[0], 202)


def setUpModule():
    test_acts.setUpModule()


class Acts(unittest.TestCase):
    """The businesses' generation acts: refused before anything is held or sent."""

    # test_acts's desk, ledger and fake studio (its setUp and helpers, not its tests).
    setUp, make, act, total, ledger_text = (test_acts.Desk.setUp, test_acts.Desk.make, test_acts.Desk.act, test_acts.Desk.total,
                                            test_acts.Desk.ledger_text)

    def test_a_video_or_an_image_naming_a_person_is_refused(self):
        for name in ("make_video", "make_image"):
            with self.subTest(act=name):
                result = self.act(name, key=f"schedule/trend-watch/101/{name}", prompt="Taylor Swift dancing on a rooftop")
                self.assertEqual(result["result"], "refused", result)
                self.assertTrue(result["why"].startswith("likeness: "), result["why"])
        self.assertEqual(self.studio.calls, [], "nothing was sent, not even an estimate")
        self.assertEqual(self.total()["spent"], 0, "nothing held")
        self.assertEqual([json.loads(line)["why"] for line in self.ledger_text().splitlines()], ["likeness", "likeness"], "a refusal line, never the words")
        self.assertNotIn("Swift", self.ledger_text())

    def test_an_ordinary_prompt_is_made(self):
        self.assertEqual(self.act()["result"], "made")

    def test_an_act_that_makes_no_picture_is_not_checked(self):
        made = self.desk.act("example", [{"key": "schedule/trend-watch/101/1", "act": "make_video", "arguments": {"prompt": test_acts.PROMPT}},
                                         {"key": "schedule/trend-watch/101/2", "act": "draft_in_calendar",
                                          "arguments": {"asset_url": "@1.link", "caption": "Thanks to Taylor Swift for the song"}}],
                             "schedule/trend-watch/101")
        self.assertEqual([r["result"] for r in made], ["made", "made"], made)


if __name__ == "__main__":
    unittest.main()
