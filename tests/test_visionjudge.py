"""The design judge (docs/media.md, "The design judge"): a visual ticket's
renders checked as hostile files, asked of a vision model of another family
through the gateway in the request shape that model takes, the verdict
decided by code and failing closed, and its say in the review; the media
kit's renders reaching the session store as `artifact.recorded` kind
`render` with their state and caption; and the UI review's eyes (our own
renders, looked at by the vision model before the lab model reads).

The gateway here is a stand-in HTTP server on 127.0.0.1 that records every
request as it arrives, so the shape is the one on the wire. No network.

    python3 -m unittest discover -s tests -v
"""

import base64
import dataclasses
import json
import os
import struct
import tempfile
import unittest
import zlib
from datetime import datetime, timezone
from unittest import mock

import fake_github as fx
from test_review_and_schedule import Gateway, finished, stream

import schedule
import work
import review as reviewing
from agentlib import markers, receipt, schedules, sessions, visionjudge as vj


def png(width=4, height=3) -> bytes:
    """A real, tiny PNG."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x10\x20\x30" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def jpeg(width=640, height=480) -> bytes:
    return b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9 + b"\xff\xc0" + struct.pack(">HBHH", 17, 8, height, width) + b"\x00" * 12


def webp_vp8x(width=1100, height=800) -> bytes:
    return b"RIFF" + struct.pack("<I", 30) + b"WEBPVP8X" + struct.pack("<I", 10) + b"\x00" * 4 + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")


VERDICT_FAIL = {"verdict": "pass", "scores": {"acceptance": 2, "readable": 1, "icons": 2, "plain_path": 2, "sample_data": None, "our_look": 2, "no_regression": 2},
                "summary": "Close, but the main action is hidden.",
                "points": [{"severity": "blocking", "plain": "Show the Start button on the card.", "where": "after, the first card", "detail": "It is only in a menu."},
                           {"severity": "nit", "plain": "Brighten the grey labels.", "where": "after, header", "detail": ""}]}
VERDICT_PASS = {"verdict": "pass", "scores": {k: 2 for k, _ in vj.RUBRIC}, "summary": "The cards read at a glance.",
                "points": [{"severity": "should", "plain": "Give the History button a hover hint.", "where": "after, bottom", "detail": ""}]}


def cfg_with(gateway_url, **over):
    settings = {"review_gateway_url": gateway_url, "review_gate_model": "gpt-6.2-sol", "review_vision_model": "gpt-6.2-sol", "review_vision_api": "responses",
                "review_vision_family": "", "review_vision_fallback_models": (), "agent_model": "opus", **over}
    return dataclasses.replace(fx.cfg(), **settings)


class Renders(unittest.TestCase):
    def test_which_tickets_ask(self):
        for text in ("Done when: before and after renders, judged by a vision model.", "the design judge passes the renders", "Before-and-after screenshots"):
            self.assertTrue(vj.asks_for_renders(text), text)
        for text in ("Fix the render loop in the canvas.", "Text a person reading the rendered page would not see.", ""):
            self.assertFalse(vj.asks_for_renders(text), text)

    def test_pictures_by_their_own_headers(self):
        self.assertEqual(vj.image_info(png(4, 3)), ("image/png", 4, 3))
        self.assertEqual(vj.image_info(jpeg(640, 480)), ("image/jpeg", 640, 480))
        self.assertEqual(vj.image_info(webp_vp8x(1100, 800)), ("image/webp", 1100, 800))
        for bad in (b"", b"GIF89a....", b"<svg>", png(9000, 10), png(0, 10), b"\x89PNG\r\n\x1a\nbroken"):
            self.assertIsNone(vj.image_info(bad))

    def test_a_runs_renders_are_hostile_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for name, data in (("render-1", png()), ("render-2", b"#!/bin/sh\nrm -rf /"), ("render-3", jpeg()), ("render-9", png())):
                paths[name] = os.path.join(tmp, name)
                with open(paths[name], "wb") as handle:
                    handle.write(data)
            listing = json.dumps([{"n": 1, "state": "before", "caption": "Today‮'s\nroom"}, {"n": 3, "state": "sideways", "caption": "x" * 300}])
            renders, problems = vj.take_renders(paths, listing)
        self.assertEqual([(r["n"], r["state"], r["mime"]) for r in renders], [(1, "before", "image/png"), (3, "other", "image/jpeg")])
        self.assertEqual(renders[0]["caption"], "Today 's room", "no control characters, one line")
        self.assertLessEqual(len(renders[1]["caption"]), vj.MAX_CAPTION)
        self.assertEqual(len(problems), 1, "the script is said; render-9 is past the limit and never looked at")

    def test_families(self):
        self.assertEqual([vj.family(m) for m in ("opus", "claude-opus-5-5", "gpt-6.2-sol", "o3-pro", "qwen3-vl-32b", "gemini-3-pro", "hive")],
                         ["anthropic", "anthropic", "openai", "openai", "qwen", "google", ""])
        self.assertEqual(vj.family("hive", "qwen"), "qwen", "a lab alias says its family in business.yml")


class Judge(unittest.TestCase):
    def setUp(self):
        self.gateway = Gateway(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.renders = []
        for n, (state, data) in enumerate((("before", png(8, 6)), ("after", png(8, 6))), 1):
            path = os.path.join(self.tmp.name, f"render-{n}")
            with open(path, "wb") as handle:
                handle.write(data)
            self.renders.append({"n": n, "path": path, "mime": "image/png", "width": 8, "height": 6, "state": state, "caption": f"the room, {state}"})

    def ask(self, **over):
        return vj.judge(cfg_with(self.gateway.url, **over), self.renders, "Make the room readable", "Done when: before and after renders.",
                        "gateway-key-value-123", author_model="opus", sleep=lambda s: None)

    def test_the_request_on_the_wire_carries_the_pictures(self):
        """What was verified: the Responses API request the gate's route
        takes, with each picture as an `input_image` data URL after a line
        naming it, streamed, not stored, with the gateway key."""
        self.gateway.replies["gpt-6.2-sol"] = [stream(finished(json.dumps(VERDICT_PASS)))]
        judged = self.ask()
        self.assertEqual(judged["verdict"], "pass")
        call = self.gateway.seen[0]
        self.assertEqual((call["path"], call["authorization"]), ("/v1/responses", "Bearer gateway-key-value-123"))
        body = call["body"]
        self.assertEqual((body["model"], body["stream"], body["store"]), ("gpt-6.2-sol", True, False))
        content = body["input"][0]["content"]
        self.assertEqual([part["type"] for part in content], ["input_text", "input_text", "input_image", "input_text", "input_image"])
        self.assertIn("THE RUBRIC", content[0]["text"])
        self.assertEqual(content[1]["text"], "Image 1: before, the room, before")
        with open(self.renders[0]["path"], "rb") as handle:
            self.assertEqual(content[2]["image_url"], "data:image/png;base64," + base64.b64encode(handle.read()).decode())

    def test_the_chat_route_for_a_lab_vision_model_later(self):
        body = vj.request_body("chat", "qwen3-vl", "judge", self.renders)
        parts = body["messages"][1]["content"]
        self.assertEqual([p["type"] for p in parts], ["text", "text", "image_url", "text", "image_url"])
        self.assertTrue(parts[2]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertFalse(body["stream"])

    def test_no_gateway_fallback_judges_in_the_models_place(self):
        for api in ("responses", "chat"):
            self.assertIs(vj.request_body(api, "gpt-6.2-sol", "judge", self.renders)["disable_fallbacks"], True, api)

    def test_code_decides_the_verdict(self):
        self.gateway.replies["gpt-6.2-sol"] = [stream(finished("```json\n" + json.dumps(VERDICT_FAIL) + "\n```"))]
        judged = self.ask()
        self.assertEqual(judged["verdict"], "fail", "the model said pass, but a point is blocking")
        self.assertEqual([p["severity"] for p in judged["points"]], ["blocking", "nit"])
        zero = dict(VERDICT_PASS, scores=dict(VERDICT_PASS["scores"], acceptance=0), points=[])
        self.assertEqual(vj.parse(json.dumps(zero))["verdict"], "fail", "a criterion scored 0 fails")

    def test_it_fails_closed(self):
        for answer in ("Looks great, ship it!", json.dumps({"verdict": "maybe", "scores": {}}), json.dumps(dict(VERDICT_PASS, scores={"acceptance": 7}))):
            self.gateway.replies["gpt-6.2-sol"] = [stream(finished(answer))]
            self.assertEqual(self.ask()["verdict"], "unavailable", answer)

    def test_never_its_own_family_and_never_without_a_key(self):
        self.assertIn("author's own family", self.ask(review_vision_model="claude-opus-5-5")["note"])
        self.assertIn("names no model family", self.ask(review_vision_model="hive")["note"])
        self.assertEqual(vj.judge(cfg_with(self.gateway.url), self.renders, "t", "a", "", author_model="opus")["note"], "no gateway key")
        self.assertEqual(self.gateway.seen, [], "nothing was asked")

    def test_a_judge_that_cannot_serve_hands_on_to_one_of_another_family(self):
        """ticket 646: when the judge's model cannot serve (after its own
        retries), the next picture-reading model of another family than the
        author's answers; a fallback of the author's own family, or of no
        known family, is passed over; one that answered is final."""
        over = {"review_vision_fallback_models": ("copilot-claude-sonnet-5.5", "mystery-vision", "copilot-gemini-4-neon"),
                "review_model_families": {"copilot-claude-sonnet-5.5": "claude", "copilot-gemini-4-neon": "gemini"}}
        busy = [(503, {"error": "busy"})] * (len(vj.PAUSES) + 1)
        self.gateway.replies["gpt-6.2-sol"] = list(busy)
        self.gateway.replies["copilot-gemini-4-neon"] = [stream(finished(json.dumps(VERDICT_PASS)))]
        judged = self.ask(**over)
        self.assertEqual((judged["verdict"], judged["model"]), ("pass", "copilot-gemini-4-neon"))
        self.assertEqual([c["body"]["model"] for c in self.gateway.seen], ["gpt-6.2-sol"] * len(busy) + ["copilot-gemini-4-neon"],
                         "never the author's family, never a model of no known family")
        self.assertIn("a fallback judge answered (after gpt-6.2-sol", judged["note"])
        # The first judge answered: no fallback is asked, whatever its verdict.
        self.gateway.seen.clear()
        self.gateway.replies["gpt-6.2-sol"] = [stream(finished(json.dumps(VERDICT_FAIL)))]
        self.assertEqual((self.ask(**over)["model"], len(self.gateway.seen)), ("gpt-6.2-sol", 1))
        # Every judge unavailable: unavailable, never a pass.
        self.gateway.seen.clear()
        self.gateway.replies["gpt-6.2-sol"] = list(busy)
        self.gateway.replies["copilot-gemini-4-neon"] = list(busy)
        self.assertEqual(self.ask(**over)["verdict"], "unavailable")
        # Only judges no one may use: said, nothing asked.
        self.gateway.seen.clear()
        judged = self.ask(review_vision_model="claude-opus-5-5", review_vision_fallback_models=("mystery-vision",))
        self.assertIn("author's own family", judged["note"])
        self.assertIn("mystery-vision names no model family", judged["note"])
        self.assertEqual(self.gateway.seen, [])

    def test_a_fallbacks_family_comes_from_the_model_families(self):
        cfg = dataclasses.replace(fx.cfg(), review_vision_model="gpt-6.2-sol", review_vision_family="",
                                  review_vision_fallback_models=("copilot-gemini-4-neon", "qwen3-vl"),
                                  review_model_families={"copilot-gemini-4-neon": "gemini"})
        self.assertEqual(vj.candidates(cfg), [("gpt-6.2-sol", "openai"), ("copilot-gemini-4-neon", "google"), ("qwen3-vl", "qwen")])

    def test_a_busy_gateway_is_asked_again_and_a_refusal_is_not(self):
        self.gateway.replies["gpt-6.2-sol"] = [(503, {"error": "busy"}), stream(finished(json.dumps(VERDICT_PASS)))]
        self.assertEqual(self.ask()["verdict"], "pass")
        self.assertEqual(len(self.gateway.seen), 2)
        self.gateway.seen.clear()
        self.gateway.replies["gpt-6.2-sol"] = [(403, {"error": {"message": "key not allowed to access model", "code": "403"}})]
        judged = self.ask()
        self.assertEqual((judged["verdict"], len(self.gateway.seen)), ("unavailable", 1))
        self.assertIn("403", judged["note"])


class InTheReview(unittest.TestCase):
    GATE = {"verdict": "approve", "risk": "low", "reasons": ["[ok] The change does what the issue asks."], "error": "", "note": "",
            "coverage": {"reviewed": 1, "omitted": 0, "complete": True, "changed": 1}}

    def test_combine(self):
        render = [{"n": 1}]
        self.assertIs(vj.combine(self.GATE, None, False, []), self.GATE, "not a visual ticket")
        none = vj.combine(self.GATE, None, True, [], ["render 1 is not a PNG, JPEG or WebP picture of a sensible size"])
        self.assertEqual(none["verdict"], "request_changes")
        self.assertTrue(none["reasons"][-1].startswith("[new] Design judge, blocking: the ticket asks for before and after renders"))
        down = vj.combine(self.GATE, {"verdict": "unavailable", "note": "the gateway answered HTTP 503", "points": []}, True, render)
        self.assertEqual((down["verdict"], down["error"]), ("unavailable", "engine"))
        self.assertIn("the design judge could not answer", down["note"])
        failed = vj.combine(self.GATE, {**vj.parse(json.dumps(VERDICT_FAIL)), "model": "m", "note": ""}, True, render)
        self.assertEqual(failed["verdict"], "request_changes")
        self.assertEqual(failed["reasons"][1], "[new] Design judge, blocking: Show the Start button on the card (where: after, the first card). It is only in a menu.")
        passed = vj.combine(self.GATE, {**vj.parse(json.dumps(VERDICT_PASS)), "model": "m", "note": ""}, True, render)
        self.assertEqual((passed["verdict"], passed["risk"]), ("approve", "low"))
        self.assertEqual(passed["reasons"][1], "[pass] Design judge: passed, 7 of 7 criteria met. The cards read at a glance.")
        from agentlib import verdict
        points = verdict.points(failed["reasons"], failed["verdict"])
        self.assertEqual([(p["status"], p["severity"], p["where"]) for p in points][1:], [("new", "blocking", "after, the first card"), ("new", "nit", "after, header")],
                         "the board's readable points (#228's shape) keep the judge's own severity and place")
        self.assertEqual(points[1]["plain"], "Design judge: Show the Start button on the card")
        self.assertEqual(set(points[1]), {"status", "severity", "plain", "where", "detail"})
        on_pass = verdict.points(passed["reasons"], passed["verdict"])
        self.assertEqual([(p["status"], p["severity"]) for p in on_pass], [("fixed", "should"), ("passed", None), ("new", "should")],
                         "a pass reads as a pass, never as a fixed finding")
        self.assertEqual(on_pass[1]["plain"], "Design judge: passed, 7 of 7 criteria met.")
        partly = vj.pass_line({"scores": dict(VERDICT_PASS["scores"], readable=1, sample_data=None), "summary": ""})
        self.assertEqual(partly, "Design judge: passed, 5 of 7 criteria met, 1 partly, 1 not visible in a still.")
        gate_down = dict(self.GATE, verdict="unavailable")
        self.assertIs(vj.combine(gate_down, None, True, []), gate_down, "nothing is judged without the gate's verdict")

    def test_the_review_job_reads_the_verify_jobs_archive(self):
        """verify packs the checked renders and visual.json; the review job's
        design_judgement takes them from there and asks the judge."""
        gateway = Gateway(self)
        gateway.replies["gpt-6.2-sol"] = [stream(finished(json.dumps(VERDICT_FAIL)))]
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "after.png")
            with open(source, "wb") as handle:
                handle.write(png())
            prompt = os.path.join(tmp, "prompt.md")
            with open(prompt, "w") as handle:
                handle.write("the prompt")
            renders = [{"n": 1, "path": source, "mime": "image/png", "width": 4, "height": 3, "state": "after", "caption": "the room"}]
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
                tar = reviewing.pack_for_claude(prompt, ["a.py"], renders=renders, visual={"asked": True, "title": "Room", "acceptance": "before and after renders",
                                                                                          "problems": []})
            area = os.path.join(tmp, "area")
            work.handoff.unpack(tar, area)
            self.assertEqual(sorted(os.listdir(os.path.join(area, "renders"))), ["render-1", "renders.json"])
            with mock.patch.object(work.runtime, "summary", lambda text: None), mock.patch.object(vj, "PAUSES", ()):
                result = work.design_judgement(cfg_with(gateway.url), area, dict(self.GATE), "gateway-key-value-123")
        self.assertEqual(result["verdict"], "request_changes")
        self.assertEqual(len(gateway.seen), 1)

    def test_a_visual_ticket_without_renders_is_sent_back_without_asking(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "visual.json"), "w") as handle:
                json.dump({"asked": True, "title": "t", "acceptance": "a", "problems": []}, handle)
            with mock.patch.object(work.runtime, "summary", lambda text: None):
                result = work.design_judgement(cfg_with("http://127.0.0.1:9"), tmp, dict(self.GATE), "k")
        self.assertEqual(result["verdict"], "request_changes")


    def test_a_pass_on_the_same_head_stands_when_no_picture_was_pushed(self):
        """bromigOS#262, 2026-12-01: the judge passed run 46xxx's renders of
        2df6d29 and approved; 55 minutes later the default branch moved and
        review.yml re-reviewed the same head, found no picture in the pull
        request (a ghost hands its renders to its run) and refused it for
        "no renders it could read"."""
        line = "[pass] Design judge: passed, 5 of 7 criteria met. The steps look like Ghost UI."
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "visual.json"), "w") as handle:
                json.dump({"asked": True, "title": "t", "acceptance": "a", "problems": [], "passed_at": {"run": 46545714963, "line": line}}, handle)
            said = []
            record = vj.judge_folder(cfg_with("http://127.0.0.1:9"), tmp, dict(self.GATE), "k", say=said.append)
        self.assertIsNone(record["judged"], "the judge is not asked again")
        self.assertIn("run 46545714963", said[0])
        result = vj.apply(dict(self.GATE), json.loads(json.dumps(record)))
        self.assertEqual(result["verdict"], "approve")
        self.assertTrue(result["reasons"][-1].startswith(line))
        self.assertIn("at this head commit in run 46545714963", result["reasons"][-1])
        # Held to its shape: anything but a run number and a pass line is no pass.
        for planted in ({"run": True, "line": line}, {"run": 0, "line": line}, {"run": "5", "line": line}, {"run": 5, "line": "[new] Design judge, blocking: x"},
                        {"run": 5, "line": "[ok] Design judge: passed"}, "run 5", None):
            self.assertEqual(vj.apply(dict(self.GATE), {**record, "passed_at": planted})["verdict"], "request_changes", planted)

    def test_the_ledger_says_whether_this_head_passed(self):
        def ledger(*lines):
            return [{"user": {"login": fx.ACTIONS_BOT}, "created_at": f"2026-12-01T0{i}:00:00Z",
                     "body": body} for i, body in enumerate(lines)]
        sha, other = "a" * 40, "b" * 40
        head = "<!-- agent-review repo=bromigOS issue=262 verdict={v} risk=low sha={sha} base=" + "c" * 40 + " run={run} reviewed=1 omitted=0 changed=1 complete=yes -->\n{reason}"
        passed = head.format(v="approve", sha=sha, run=11, reason="- [pass] Design judge: passed, 5 of 7 criteria met.")
        failed = head.format(v="request_changes", sha=sha, run=12, reason="- [new] Design judge, blocking: the cards overlap.")
        elsewhere = head.format(v="approve", sha=other, run=13, reason="- [pass] Design judge: passed, 7 of 7 criteria met.")
        silent = head.format(v="request_changes", sha=sha, run=14, reason="- [new] The test does not cover the error path.")
        judged = {"run": 11, "line": "[pass] Design judge: passed, 5 of 7 criteria met.", "base": "c" * 40}
        cases = [((passed,), judged), ((passed, silent), judged),
                 ((passed, failed), None), ((elsewhere,), None), ((), None)]
        for lines, expected in cases:
            with mock.patch.object(reviewing.runtime, "ledger_comments", lambda control, cfg, title, lines=lines, **_: ledger(*lines)):
                self.assertEqual(reviewing.judged_at(object(), fx.cfg(), "bromigOS", 262, sha), expected, lines)
        with mock.patch.object(reviewing.runtime, "ledger_comments", mock.Mock(side_effect=reviewing.GitHubError(502, "GET", "/issues", "down"))):
            self.assertIsNone(reviewing.judged_at(object(), fx.cfg(), "bromigOS", 262, sha))

    def test_a_pass_stands_only_when_nothing_that_draws_moved_under_it(self):
        """The coordinator's guard: the identical head commit, and nothing on
        the default branch since the judged tip that may draw."""
        old, new = "c" * 40, "d" * 40

        class Compare:
            def __init__(self, diff, truncated=False, fail=False):
                self.diff, self.truncated, self.fail, self.asked = diff, truncated, fail, []

            def compare_diff(self, owner, name, base, head, max_bytes):
                self.asked.append((name, base, head))
                if self.fail:
                    raise reviewing.GitHubError(502, "GET", "/compare", "down")
                return self.diff, self.truncated

        def diff(*paths):
            return "".join(f"diff --git a/{p} b/{p}\n+x\n" for p in paths)

        mine = ["installer/steps/guidance.py", "installer/steps/welcome.py"]
        quiet = Compare(diff("docs/notes.md", "broker/state.py", "Makefile"))
        self.assertFalse(reviewing.draws_since(quiet, fx.cfg(), "bromigOS", old, new, mine))
        self.assertEqual(quiet.asked, [("bromigOS", old, new)])
        self.assertFalse(reviewing.draws_since(Compare(""), fx.cfg(), "bromigOS", old, old, mine), "the same tip: nothing moved")
        for moved in ("installer/steps/network.py", "app/src/Card.tsx", "share/theme/colors.toml", "web/styles/site.scss", "assets/logo.svg",
                      "bromigos/gui.py", "shell/look.py"):
            self.assertTrue(reviewing.draws_since(Compare(diff("docs/notes.md", moved)), fx.cfg(), "bromigOS", old, new, mine), moved)
        self.assertTrue(reviewing.draws_since(Compare(diff("docs/notes.md"), truncated=True), fx.cfg(), "bromigOS", old, new, mine), "cut short")
        self.assertTrue(reviewing.draws_since(Compare("", fail=True), fx.cfg(), "bromigOS", old, new, mine), "cannot be read")
        self.assertTrue(reviewing.draws_since(quiet, fx.cfg(), "bromigOS", "", new, mine), "no judged tip on record")

    def test_a_fix_round_carries_the_renders_and_says_when_to_draw_again(self):
        """bromigOS#262 and #289, 2026-12-01: a round after the judge passed
        drew nothing new ("renders stored last round") and was refused for no
        renders: the round's OUT started without them."""
        for name in (vj.RENDERS_FILE, *(vj.render_name(n) for n in range(1, vj.MAX_RENDERS + 1))):
            self.assertIn(name, work.ROUND_CARRY)
            self.assertIn(name, work.OUT_FILES)
        self.assertIn('rm -f "$AGENT_OUT"/render-* "$AGENT_OUT"/renders.json', work.RENDER_ROUND_WORDS)
        with open(os.path.join(os.path.dirname(work.__file__), "work.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('if inputs["round"] > 1:\n            prompt_text += RENDER_ROUND_WORDS', source)


class Record(unittest.TestCase):
    """A judge record travels from the gate step to the report step (a file,
    or a job output for the second reviewer's report job) and is held to its
    shape again before it counts."""

    GATE = InTheReview.GATE

    def test_through_json_and_held_to_shape(self):
        record = {"asked": True, "renders": 2, "problems": [], "judged": {**vj.parse(json.dumps(VERDICT_FAIL)), "model": "m", "note": ""}}
        back = json.loads(json.dumps(record))
        self.assertEqual(vj.apply(dict(self.GATE), back)["verdict"], "request_changes")
        planted = {"asked": True, "renders": 1, "problems": [], "judged": {"verdict": "pass", "points": [{"severity": "approve", "plain": "x"}],
                                                                           "scores": {"acceptance": "2", "evil": 2}, "summary": "s" * 900}}
        applied = vj.apply(dict(self.GATE), planted)
        self.assertEqual(applied["verdict"], "approve")
        self.assertEqual(len(applied["reasons"]), 2, "the off-shape point is dropped")
        self.assertIs(vj.apply(self.GATE, None), self.GATE)
        self.assertIs(vj.apply(self.GATE, {"asked": "yes"}), self.GATE)
        self.assertEqual(vj.apply(dict(self.GATE), {"asked": True, "renders": 0, "problems": [], "judged": None})["verdict"], "request_changes")

    def test_the_report_step_finds_it(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp, "REVIEW_JUDGE": ""}):
            self.assertIsNone(reviewing.judge_record())
            with mock.patch.dict(os.environ, {"REVIEW_JUDGE": json.dumps({"asked": True, "renders": 0})}):
                self.assertEqual(reviewing.judge_record(), {"asked": True, "renders": 0})
            os.makedirs(reviewing.workdir(), exist_ok=True)
            reviewing.write_json("judge.json", {"asked": True, "renders": 3})
            self.assertEqual(reviewing.judge_record()["renders"], 3, "this job's own file first")


class PushedRenders(unittest.TestCase):
    """review.yml: the pictures a person's push changed, before and after,
    read through the contents API for the design judge."""

    def test_before_and_after_of_each_changed_picture(self):
        cfg = fx.cfg()
        gh = fx.FakeGitHub()
        gh.binaries = {("app", "main", "docs/room.png"): png(4, 3), ("app", "abc", "docs/room.png"): png(8, 6), ("app", "abc", "docs/new.webp"): webp_vp8x(),
                       ("app", "abc", "docs/broken.png"): b"nope"}
        files = [{"filename": "docs/room.png", "status": "modified"}, {"filename": "docs/new.webp", "status": "added"},
                 {"filename": "docs/gone.png", "status": "removed"}, {"filename": "src/app.py", "status": "modified"},
                 {"filename": "docs/broken.png", "status": "added"}]
        with tempfile.TemporaryDirectory() as dest:
            count, problems = reviewing.pushed_renders(gh, cfg, "app", files, "main", "abc", dest)
            with open(os.path.join(dest, "renders", "renders.json")) as handle:
                listing = json.load(handle)
            renders, bad = vj.take_renders({name: os.path.join(dest, "renders", name) for name in os.listdir(os.path.join(dest, "renders"))},
                                           json.dumps(listing))
        self.assertEqual(count, 3)
        self.assertEqual([(e["state"], e["caption"]) for e in listing],
                         [("before", "docs/room.png, on the default branch"), ("after", "docs/room.png, in this change"), ("after", "docs/new.webp, in this change")])
        self.assertEqual([r["width"] for r in renders], [4, 8, 1100])
        self.assertEqual((len(problems), bad), (1, []), "the broken picture is said, the removed one and the code file are not pictures to judge")


class ByHand(unittest.TestCase):
    """`media judge`: the same judge on pictures given by hand."""

    def test_it_writes_the_verdict_files(self):
        gateway = Gateway(self)
        gateway.replies["gpt-6.2-sol"] = [stream(finished(json.dumps(VERDICT_FAIL)))]
        with tempfile.TemporaryDirectory() as tmp:
            pictures = []
            for state in ("other", "after"):
                path = os.path.join(tmp, f"{state}.png")
                with open(path, "wb") as handle:
                    handle.write(png())
                pictures.append((path, state, f"the page, {state}"))
            out = os.path.join(tmp, "verdict")
            judged = vj.by_hand(cfg_with(gateway.url), pictures, "A page", "Done when: it matches the mock-up.", "gateway-key-value-123", out, author_model="opus")
            self.assertEqual(sorted(os.listdir(out)), ["VERDICT.md", "answer.json", "request-shape.json", "verdict.json"])
            with open(os.path.join(out, "verdict.json")) as handle:
                saved = json.load(handle)
            with open(os.path.join(out, "request-shape.json")) as handle:
                shape = handle.read()
        self.assertEqual(judged["verdict"], "fail")
        self.assertEqual([p["severity"] for p in saved["points"]], ["blocking", "nit"])
        self.assertNotIn("base64", shape, "the request is saved without the pictures")

    def test_a_long_acceptance_is_read_whole_and_out_of_scope_criteria_stay_null(self):
        """A brief by hand (twelve pass/fail statements and what is not in the
        change) runs past 4,000 characters; the judge reads it whole, and a
        criterion the acceptance puts out of scope is left null, not failed."""
        acceptance = "Pass if ... " * 700 + "Not in this change: label sample data."
        prompt = vj.build_prompt("t", acceptance, [{"n": 1, "state": "after", "caption": "c", "width": 1, "height": 1}])
        self.assertIn("Not in this change: label sample data.", prompt)
        self.assertIn("says it is not part of this change: then leave it null", prompt)

    def test_several_pictures_of_the_after(self):
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shell"))
        from shellmedia import cli
        seen = {}

        class Fake:
            MAX_ACCEPTANCE = vj.MAX_ACCEPTANCE

            @staticmethod
            def by_hand(cfg, pictures, title, acceptance, key, out, author_model=""):
                seen["pictures"] = pictures
                return {"verdict": "pass", "points": [], "note": ""}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SHELL_MEDIA_JUDGE_KEY": "k" * 20}), \
                mock.patch.object(cli, "_engine_judge", lambda: (mock.Mock(load=lambda: fx.cfg()), Fake)), mock.patch("builtins.print"):
            accept = os.path.join(tmp, "done.md")
            with open(accept, "w") as handle:
                handle.write("Done when: it reads.")
            self.assertEqual(cli.main(["judge", "before.png", "after.png", "after-end.png", "--acceptance", accept, "-o", tmp]), 0)
        self.assertEqual([state for _path, state, _caption in seen["pictures"]], ["before", "after", "after"])

    def test_the_command_needs_a_key_from_the_environment(self):
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shell"))
        from shellmedia import cli
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SHELL_MEDIA_JUDGE_KEY": ""}), mock.patch("sys.stderr"):
            accept = os.path.join(tmp, "done.md")
            with open(accept, "w") as handle:
                handle.write("Done when: it reads.")
            self.assertEqual(cli.main(["judge", "a.png", "--acceptance", accept, "-o", tmp]), 1)


class ToTheStore(unittest.TestCase):
    """`media render` stores kind `render` with its state and caption; the
    receipt, the Reviews ledger's media line and the tick carry them to the
    session store's `artifact.recorded`."""

    def test_receipt_ledger_and_event(self):
        media = {"schema": 1, "store": "broker", "bucket": "agent-media", "items": [
            {"name": "render-1-after.png", "key": "bromigos/77-1/render-1-after.png", "bytes": 4000, "sha256": "a" * 64, "kind": "render", "state": "after",
             "caption": "The room\nwith <b>cards</b>"},
            {"name": "loop.gif", "key": "bromigos/77-1/loop.gif", "bytes": 10, "sha256": "b" * 64, "kind": "loop", "state": "sideways"}]}
        bucket, items = receipt.parse_media(json.dumps(media), "77")
        self.assertEqual((items[0]["kind"], items[0]["state"], items[0]["caption"]), ("render", "after", "The room with b cards /b"))
        self.assertNotIn("state", items[1])
        line = markers.media_comment("app", 7, 77, 1, bucket, items)
        entries = markers.media_entries([{"user": {"login": "github-actions[bot]"}, "body": line, "created_at": "2026-11-30T10:00:00Z"}], "github-actions[bot]")
        self.assertEqual((entries[0]["items"][0]["state"], entries[0]["items"][0]["caption"]), ("after", "The room with b cards /b"))

        class Ctx:
            def session(self, repo, issue):
                return {"anchor": "github:1#7", "kind": "work"}

            def common(self, repo, issue, run=0):
                return {"repo": repo, "issue": issue}

        with mock.patch.object(sessions, "ledger_key", lambda comment: "9/1"), mock.patch.object(sessions, "_event", lambda *a, **k: a[6]):
            payloads = sessions.media_events(Ctx(), [(entries[0], {"html_url": "u"})])
        self.assertEqual((payloads[0]["kind"], payloads[0]["state"], payloads[0]["caption"]), ("render", "after", "The room with b cards /b"))
        self.assertNotIn("state", payloads[1])


class Eyes(unittest.TestCase):
    """The UI review's own renders: fetched from the media manifest by the
    prepare job, looked at by the vision model in the model job."""

    MANIFEST = ('format = 1\nrepo = "app"\n\n[[assets]]\nid = "play-phone-02-vector"\nout = ["store/02_vector.png"]\nshows = "VECTOR\'s screen"\n\n'
                '[[assets]]\nid = "play-phone-03-comms"\nout = ["store/03_comms.png"]\nshows = "COMMS"\n\n[[assets]]\nid = "clip"\nout = ["docs/x.mp4"]\n')

    def test_the_new_keys(self):
        job = "---\nname: J\nwhen: mon 06:30\ntools: [github-read]\n{extra}---\nA prompt long enough to load.\n"
        loaded = schedules.parse("j", job.format(extra="digests_from: [ui-scout]\nrenders: [\"app:play-phone-*\"]\n"))
        self.assertEqual((loaded.digests_from, loaded.renders, schedules.renders_for(loaded)), (("ui-scout",), ("app:play-phone-*",), ("app:play-phone-*",)))
        for bad in ("digests_from: [j]\n", "digests_from: [UI]\n", "renders: [\"no-colon\"]\n", "renders: [\"app:../x\"]\n",
                    "renders:\n  phone: [\"app:x\"]\n"):
            with self.subTest(bad), self.assertRaises(schedules.ScheduleError):
                schedules.parse("j", job.format(extra=bad))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("j", job.format(extra="digests_from: [ui-scout]\n").replace("[github-read]", "[web]\nmodel: local"))

    def test_prepare_fetches_our_renders_and_a_web_job_never_a_private_one(self):
        cfg = fx.cfg()
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.contents[("app", "main", "media.toml")] = self.MANIFEST
        gh.binaries = {("app", "main", "store/02_vector.png"): png(20, 40), ("app", "main", "store/03_comms.png"): b"not a picture"}
        repos = [{"name": "app", "private": True, "visibility": "private", "default_branch": "main"}]
        job = schedules.parse("j", "---\nname: J\nwhen: mon 06:30\ntools: [github-read]\nrenders: [\"app:play-phone-*\"]\n---\nA prompt long enough.\n")
        with tempfile.TemporaryDirectory() as dest:
            problems = schedule.write_renders(cfg, gh, job, job.renders, repos, dest)
            with open(os.path.join(dest, "_renders.json")) as handle:
                index = json.load(handle)
            self.assertEqual([(r["id"], r["width"], r["height"]) for r in index["renders"]], [("play-phone-02-vector", 20, 40)])
            self.assertEqual(index["renders"][0]["address"], f"https://github.com/{cfg.org}/app/blob/main/store/02_vector.png")
            self.assertTrue(os.path.isfile(os.path.join(dest, index["renders"][0]["file"])))
            self.assertTrue(any("not a picture" in p for p in problems))
        web = schedules.parse("j", "---\nname: J\nwhen: mon 06:30\ntools: [web]\nmodel: local\nrenders: [\"app:play-phone-*\"]\n---\nA prompt long enough.\n")
        with tempfile.TemporaryDirectory() as dest:
            problems = schedule.write_renders(cfg, gh, web, web.renders, repos, dest)
            self.assertTrue(any("never read by a job that reads the web" in p for p in problems))

    def test_the_vision_model_looks_before_the_lab_model_reads(self):
        gateway = Gateway(self)
        seen = {"renders": [{"n": 1, "sees": "VECTOR's hologram fills the screen; a chat floats over it.", "issues": ["The send button is a word, not an icon."]}]}
        gateway.replies["gpt-6.2-sol"] = [stream(finished(json.dumps(seen)))]
        with tempfile.TemporaryDirectory() as dest:
            os.makedirs(os.path.join(dest, "renders"))
            with open(os.path.join(dest, "renders", "1-vector.png"), "wb") as handle:
                handle.write(png(20, 40))
            schedule.write_json(os.path.join(dest, "_renders.json"), {"model": "", "note": "not looked at yet", "renders": [
                {"n": 1, "id": "play-phone-02-vector", "file": "renders/1-vector.png", "shows": "VECTOR's screen", "sees": None, "issues": []}]})
            line = schedule.look_at_renders(cfg_with(gateway.url), dest, "gateway-key-value-123")
            with open(os.path.join(dest, "_renders.json")) as handle:
                index = json.load(handle)
        self.assertEqual(index["renders"][0]["sees"], seen["renders"][0]["sees"])
        self.assertEqual(index["renders"][0]["issues"], seen["renders"][0]["issues"])
        self.assertIn("1 of 1", line)
        self.assertEqual([p["type"] for p in gateway.seen[0]["body"]["input"][0]["content"]], ["input_text", "input_text", "input_image"])

    def test_renders_max_and_focus(self):
        job = "---\nname: J\nwhen: mon 06:30\ntools: [github-read]\n{extra}---\nA prompt long enough to load.\n"
        loaded = schedules.parse("j", job.format(extra="renders: [\"app:desktop-*\"]\nrenders_max: 30\nrenders_focus: \"say where motion belongs\"\n"))
        self.assertEqual((loaded.renders_max, loaded.renders_focus), (30, "say where motion belongs"))
        self.assertEqual((schedules.parse("j", job.format(extra="renders: [\"app:x\"]\n")).renders_max), 0)
        for bad in ("renders_max: 30\n", "renders: [\"app:x\"]\nrenders_max: 41\n", "renders: [\"app:x\"]\nrenders_max: 0\n",
                    "renders: [\"app:x\"]\nrenders_max: many\n", "renders_focus: \"x\"\n", "renders: [\"app:x\"]\nrenders_focus: \"" + "x" * 401 + "\"\n"):
            with self.subTest(bad), self.assertRaises(schedules.ScheduleError):
                schedules.parse("j", job.format(extra=bad))

    def test_prepare_fetches_up_to_renders_max(self):
        cfg = fx.cfg()
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.contents[("app", "main", "media.toml")] = 'format = 1\nrepo = "app"\n' + "".join(
            f'\n[[assets]]\nid = "desktop-{n:02d}"\nout = ["r/{n}.png"]\nshows = "screen {n}"\n' for n in range(1, 10))
        gh.binaries = {("app", "main", f"r/{n}.png"): png(8, 6) for n in range(1, 10)}
        repos = [{"name": "app", "private": True, "visibility": "private", "default_branch": "main"}]
        text = "---\nname: J\nwhen: mon 06:30\ntools: [github-read]\nrenders: [\"app:desktop-*\"]\n{extra}---\nA prompt long enough.\n"
        for extra, count in (("", vj.MAX_RENDERS), ("renders_max: 8\n", 8), ("renders_max: 40\n", 9)):
            job = schedules.parse("j", text.format(extra=extra))
            with self.subTest(extra), tempfile.TemporaryDirectory() as dest:
                problems = schedule.write_renders(cfg, gh, job, job.renders, repos, dest)
                with open(os.path.join(dest, "_renders.json")) as handle:
                    self.assertEqual(len(json.load(handle)["renders"]), count)
                self.assertEqual(any("the rest are left out" in p for p in problems), count < 9)

    def test_the_vision_model_sees_many_renders_six_at_a_time_with_the_focus(self):
        gateway = Gateway(self)
        first = {"renders": [{"n": n, "sees": f"Screen {n}: a flat list.", "issues": []} for n in range(1, 7)]}
        second = {"renders": [{"n": n, "sees": f"Screen {n}: a static card.", "issues": []} for n in (7, 8)]}
        gateway.replies["gpt-6.2-sol"] = [stream(finished(json.dumps(first))), stream(finished(json.dumps(second)))]
        with tempfile.TemporaryDirectory() as dest:
            os.makedirs(os.path.join(dest, "renders"))
            listed = []
            for n in range(1, 9):
                with open(os.path.join(dest, "renders", f"{n}-s.png"), "wb") as handle:
                    handle.write(png(20, 40))
                listed.append({"n": n, "id": f"desktop-{n}", "file": f"renders/{n}-s.png", "shows": f"screen {n}", "sees": None, "issues": []})
            schedule.write_json(os.path.join(dest, "_renders.json"), {"model": "", "note": "not looked at yet", "renders": listed})
            line = schedule.look_at_renders(cfg_with(gateway.url), dest, "gateway-key-value-123", focus="where the screen is flat and motion belongs")
            with open(os.path.join(dest, "_renders.json")) as handle:
                index = json.load(handle)
        self.assertEqual([r["sees"] for r in index["renders"]], [f"Screen {n}: a flat list." for n in range(1, 7)] + ["Screen 7: a static card.", "Screen 8: a static card."])
        self.assertIn("8 of 8", line)
        self.assertEqual(len(gateway.seen), 2)
        self.assertEqual([sum(p["type"] == "input_image" for p in s["body"]["input"][0]["content"]) for s in gateway.seen], [6, 2])
        prompt = " ".join(p.get("text", "") for p in gateway.seen[0]["body"]["input"][0]["content"])
        self.assertIn("where the screen is flat and motion belongs", prompt)
        self.assertIn("at most 200 words", prompt)

    def test_today_digest_by_its_own_name(self):
        cfg = fx.cfg()
        gh = fx.FakeGitHub()
        gh.digest(41, "ui-scout", body="## Ideas\n\n" + "x" * 9000)
        job = schedules.parse("j", "---\nname: J\nwhen: mon 06:30\ntools: [github-read]\ndigests_from: [ui-scout, other]\n---\nA prompt long enough.\n")
        with tempfile.TemporaryDirectory() as dest:
            problems = schedule.write_digests(cfg, gh, job, fx.NOW, dest)
            with open(os.path.join(dest, "_digest--ui-scout.md")) as handle:
                text = handle.read()
        self.assertTrue(text.startswith("Address: "))
        self.assertGreater(len(text), 9000, "whole, not cut at 6,000 characters")
        self.assertEqual(problems, ["`other` has filed no digest today"])


if __name__ == "__main__":
    unittest.main()
