"""The broker's own clip judge (`via: judge`; actrules.parse_judge,
acts.ActDesk._judge; docs/tools.md, "The broker's own clip judge"): two
clips the business's studio made, a trial and its baseline, each judged on
a few frames against the founders' rubric by a vision model at the lab's
gateway. The clips' addresses never leave the broker, the clips never leave
it either (only the frames reach the model), and nothing is outward. A
stand-in studio, gateway and clip fetch; the frames are real (ffmpeg) where
the machine has it.

    python3 -m unittest discover -s broker/tests -v
"""

import base64
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import actrules  # noqa: E402
import admin  # noqa: E402
import test_act_rules as R  # noqa: E402
import test_acts  # noqa: E402

# A made-up QC prompt of the same shape as a business's (its own is company data and stays in its configuration):
# the rules named in capitals, `{n}` for the frame count, lower-case keys in the answer.
GATE = ("Look at the {n} frames of ONE shot. 1. CLOTHED: everyone wears clothing. 2. NO_TEXT: no garbled lettering. 3. EYES_FACES: "
        "natural eyes and faces. 4. ANATOMY: no extra or missing limbs. Answer ONLY with JSON: "
        '{"checks": {"clothed": {"pass": true, "why": "..."}, ...}, "verdict": "pass", "reasons": []}')
JUDGE = {
    "name": "judge_clips", "via": "judge", "connection": "studio",
    "from": {"act": "job_status", "id_field": "job_id", "url": "asset.signed_url", "host": "storage.googleapis.com", "bucket": R.BUCKET,
             "made_by": ["make_video"], "ready": ["done"]},
    "model": {"url": R.GATEWAY, "key_file": "review_key", "model": "gpt-vision", "family": "openai"},
    "gate": GATE,
}
FRAME = b"\xff\xd8\xff" + b"jpeg-frame-bytes"
PASS = {"checks": {c: {"pass": True, "why": ""} for c in actrules.GATE_CHECKS}, "verdict": "pass", "reasons": []}


def scores(a: int, b: int) -> dict:
    part = lambda n: {"prompt_adherence": n, "motion_coherence": n, "subject_consistency": n, "look": n, "score": n}  # noqa: E731
    return {"A": part(a), "B": part(b)}


def config(**changes) -> dict:
    data = R.config(**changes)
    data["businesses"]["example"]["acts"].append(copy.deepcopy(JUDGE))
    # Room for the many clips these tests make.
    for budget in data["businesses"]["example"].get("budgets", {}).values():
        budget["amount"] = 100000
    return data


class Judge(R.Rules):
    def setUp(self):
        super().setUp()
        self.desk = self.make(config())
        self.fetched, self.sampled = [], []
        self.shots = {"trial": 2, "baseline": 4}

        def fetch(url, path, timeout=None):
            self.fetched.append(url)
            with open(path, "wb") as handle:
                handle.write(b"not really a clip")
            return ""

        def shots(ffmpeg, path):
            which = "trial" if len(self.sampled) % 2 == 0 else "baseline"
            self.sampled.append(which)
            return [[FRAME + which.encode() + bytes([n, k]) for k in range(3)] for n in range(self.shots[which])], ""

        self.desk.fetch_clip, self.desk.sample_shots = fetch, shots
        self.answers([PASS] * 6 + [scores(82, 85)])

    def answers(self, answers):
        queue = list(answers)
        real = R.FakeProduct.__call__

        def gateway(method, url, headers, body, timeout):
            if url.startswith(R.GATEWAY):
                self.studio.gateway_calls.append((url, dict(headers), json.loads(body)))
                return 200, {}, json.dumps({"choices": [{"message": {"content": json.dumps(queue.pop(0))}}]}).encode()
            return real(self.studio, method, url, headers, body, timeout)
        self.desk.admin.send = gateway

    def made_video(self, key="v1", who=None):
        # Each clip from a run of its own: a run's own budget holds three.
        self.runs = getattr(self, "runs", 0) + 1
        return super().made_video(key, who or f"schedule/studio/{self.runs}")

    def judge(self, key, **more):
        trial, baseline = self.made_video(f"v-{key}-1"), self.made_video(f"v-{key}-2")
        self.last = {"trial": trial, "baseline": baseline, **more}
        return self.one("judge_clips", self.last, key), trial

    def test_each_clip_is_gated_both_are_scored_blind_and_nothing_else_leaves(self):
        refused = self.one("judge_clips", {"trial": "9001", "baseline": "9002"}, "j0")
        self.assertEqual((refused["result"], refused["why"]), ("failed", "judge:trial:not_ours"), "jobs this business never made")
        result, trial = self.judge("j1", prompt="A red sneaker spinning on a white table")
        self.assertEqual(result["result"], "made", result)
        self.assertEqual(result["made"], {"id": trial, "link": None, "status": "judged"})
        judged = result["judge"]
        self.assertEqual((judged["trial"]["gate"]["verdict"], judged["trial"]["shots"], judged["baseline"]["shots"]), ("pass", 2, 4))
        self.assertEqual(judged["delta"], 82 - 85 if judged["trial"]["score"]["score"] == 82 else 85 - 82)
        self.assertEqual({judged["trial"]["score"]["score"], judged["baseline"]["score"]["score"]}, {82, 85})
        self.assertEqual(self.fetched, [R.SIGNED, R.SIGNED], "each clip fetched by the broker itself, from its checked address")
        calls = [body for _url, _h, body in self.studio.gateway_calls]
        # The gate: the QC prompt verbatim, one shot (three frames) a call, `{n}` filled: the trial's 2 shots, the baseline's 4.
        gates = [c for c in calls if c["messages"][0]["content"] == GATE.replace("{n}", "3")]
        self.assertEqual([len([x for x in c["messages"][1]["content"] if x["type"] == "image_url"]) for c in gates], [3] * 6)
        # The score: blind, one call, A and B, never "trial", "baseline" or which model made them.
        (score,) = [c for c in calls if c["messages"][0]["content"] == actrules.SCORE_PROMPT]
        text = json.dumps(score)
        for never in ("trial", "baseline", "Seedance", "seedance", trial):
            self.assertNotIn(never, text)
        self.assertIn("A red sneaker spinning on a white table", text)
        self.assertEqual(len([x for x in score["messages"][1]["content"] if x["type"] == "image_url"]), 6 + 6)
        sent = json.dumps(self.studio.gateway_calls)
        self.assertNotIn(base64.b64encode(b"not really a clip").decode(), sent)
        seen = json.dumps(result) + self.ledger_text() + json.dumps(self.lines) + json.dumps(self.desk.catalog("example")) + sent
        for part in R.SECRET_PARTS:
            self.assertNotIn(part, seen)
        entry = next(a for a in self.desk.catalog("example")["acts"] if a["act"] == "judge_clips")
        self.assertEqual((entry["judge"], entry["outward"]), ({"family": "openai"}, False))
        calls = len(self.studio.gateway_calls)
        again = self.one("judge_clips", self.last, "j1")
        self.assertEqual((again["result"], len(self.studio.gateway_calls)), ("present", calls), "the same key again: not judged twice")

    def test_the_order_is_random_and_mapped_back(self):
        seen = set()
        for n in range(12):
            self.answers([PASS] * 6 + [scores(10, 90)])
            result, _trial = self.judge(f"r{n}")
            seen.add(result["judge"]["trial"]["score"]["score"])
            self.assertEqual(abs(result["judge"]["delta"]), 80)
        self.assertEqual(seen, {10, 90}, "the trial was A sometimes and B other times")
        rigged = actrules.score_call(lambda *a: (200, {}, json.dumps({"choices": [{"message": {"content": json.dumps(scores(10, 90))}}]}).encode()),
                                     {"model": "m", "model_url": R.GATEWAY}, [[FRAME]], [[FRAME]], "", "k", 5,
                                     rng=type("R", (), {"shuffle": staticmethod(lambda order: order.reverse())})())[0]
        self.assertEqual((rigged["trial"]["score"], rigged["baseline"]["score"]), (90, 10), "B was the trial: its score is the trial's")

    def test_anatomy_is_never_waived(self):
        waived = copy.deepcopy(PASS)
        waived["checks"]["anatomy"] = {"pass": False, "why": "Six fingers on the left hand."}
        self.answers([waived] + [PASS] * 5 + [scores(70, 90)])
        result, _trial = self.judge("a1")
        gate = result["judge"]["trial"]["gate"]
        self.assertEqual((gate["verdict"], gate["checks"]["anatomy"]), ("fail", {"pass": False, "why": "Six fingers on the left hand."}),
                         "the model said pass; anatomy failed, so the clip fails")
        self.assertEqual(result["judge"]["baseline"]["gate"]["verdict"], "pass")
        # A failure in any one call of a clip fails that check for the clip.
        later = copy.deepcopy(PASS)
        later["checks"]["no_text"] = {"pass": False, "why": "Garbled letters on the sign."}
        later["verdict"] = "fail"
        self.answers([PASS, PASS, PASS, later, PASS, PASS, scores(70, 90)])
        result, _trial = self.judge("a2")
        self.assertEqual((result["judge"]["baseline"]["gate"]["verdict"], result["judge"]["baseline"]["gate"]["checks"]["no_text"]["pass"]),
                         ("fail", False))

    def test_what_cannot_be_judged_is_a_failure_released_and_a_bad_answer_too(self):
        trial, baseline = self.made_video("v1"), self.made_video("v2")
        self.studio.job_state = "queued"
        self.assertEqual(self.one("judge_clips", {"trial": trial, "baseline": baseline}, "j2")["why"], "judge:trial:not_ready")
        self.studio.job_state = "done"
        self.studio.signed = R.SIGNED.replace(R.BUCKET, "someone-elses-bucket")
        self.assertEqual(self.one("judge_clips", {"trial": trial, "baseline": baseline}, "j3")["why"], "judge:trial:bad_source")
        self.studio.signed = R.SIGNED
        self.desk.sample_shots = lambda *_a: ([], "frames:not_a_clip")
        self.assertEqual(self.one("judge_clips", {"trial": trial, "baseline": baseline}, "j4")["why"], "judge:trial:frames:not_a_clip")
        self.assertEqual(self.studio.gateway_calls, [], "nothing reached the model")
        self.desk.sample_shots = lambda *_a: ([[FRAME] * 3], "")
        missing = {"checks": {c: {"pass": True, "why": ""} for c in ("clothed", "no_text", "eyes_faces")}, "verdict": "pass", "reasons": []}
        for answers, why in (([missing], "judge_failed:gate:ill_shaped"), ([{**PASS, "verdict": "maybe"}], "judge_failed:gate:ill_shaped"),
                             ([PASS, PASS, {"A": {"score": 101}, "B": {}}], "judge_failed:score:ill_shaped"),
                             ([PASS, PASS, {**scores(50, 50), "C": scores(1, 1)["A"]}], "judge_failed:score:ill_shaped")):
            self.answers(answers)
            result = self.one("judge_clips", {"trial": trial, "baseline": baseline}, f"j-{why}-{len(answers)}")
            self.assertEqual((result["result"], result["why"]), ("failed", why), answers)
        self.answers([PASS, PASS, scores(60, 70)])
        self.assertEqual(self.one("judge_clips", {"trial": trial, "baseline": baseline}, "j4")["result"], "made", "released: asked again")

    def test_no_key_no_judge(self):
        os.remove(os.path.join(self.accounts, "example", "review_key"))
        result, _trial = self.judge("k1")
        self.assertEqual(result["why"], "judge:no_key")
        self.assertEqual(self.fetched, [])

    def test_the_configuration_is_strict(self):
        for change in ({"gate": ""}, {"gate": "Check CLOTHED and NO_TEXT only."}, {"gate": GATE + "x" * 16001}, {"rubric": "x"},
                       {"gate": GATE + " {waive_clothed}"},
                       {"model": {"url": "http://evil.example:4000", "key_file": "review_key", "model": "m", "family": "openai"}},
                       {"from": {**JUDGE["from"], "host": "evil.example"}}, {"connection": "nowhere"}):
            data = R.config()
            data["businesses"]["example"]["acts"].append({**copy.deepcopy(JUDGE), **change})
            with self.assertRaises(admin.AdminConfigError, msg=str(change)[:80]):
                self.make(data)


# The act rules' own tests run in their own module, not again here.
for _name in dir(R.Rules):
    if _name.startswith("test_") and _name not in Judge.__dict__:
        setattr(Judge, _name, None)


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Shots(unittest.TestCase):
    def test_a_real_clip_is_cut_at_its_scene_changes_three_frames_a_shot(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = os.path.join(folder, "clip.mp4")
            # Three shots: red 1.5 s, a 0.3 s flash of white (folded into the shot before), blue 2 s.
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=640x360:d=1.5:r=24", "-f", "lavfi",
                            "-i", "color=c=white:s=640x360:d=0.3:r=24", "-f", "lavfi", "-i", "testsrc=s=640x360:d=2:r=24",
                            "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", clip], check=True)
            shots, why = actrules.sample_shots(shutil.which("ffmpeg"), clip)
            self.assertEqual(why, "")
            self.assertEqual(len(shots), 2, "the 0.3 s flash is shorter than a shot")
            self.assertTrue(all(len(s) == 3 and all(f.startswith(b"\xff\xd8\xff") for f in s) for s in shots))
            with open(os.path.join(folder, "junk.mp4"), "wb") as handle:
                handle.write(b"not a clip at all")
            self.assertEqual(actrules.sample_shots(shutil.which("ffmpeg"), os.path.join(folder, "junk.mp4")), ([], "frames:not_a_clip"))

    def test_shots_fold_short_ones_and_stop_at_twelve(self):
        self.assertEqual(actrules.shots_of(5.0, []), [(0.0, 5.0)])
        self.assertEqual(actrules.shots_of(5.0, [1.0, 1.2, 3.0]), [(0.0, 1.2), (1.2, 3.0), (3.0, 5.0)])
        many = actrules.shots_of(30.0, [float(n) for n in range(1, 30)])
        self.assertEqual((len(many), many[-1]), (12, (11.0, 30.0)))


class Fetch(unittest.TestCase):
    def test_a_clip_is_fetched_whole_and_never_too_large(self):
        class Answer:
            def __init__(self, size):
                self.status, self.left = 200, size

            def read(self, n):
                take = min(n, self.left)
                self.left -= take
                return b"x" * take

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "clip")
            self.assertEqual(actrules.fetch_clip(R.SIGNED, path, opener=lambda r, timeout: Answer(3_000_000)), "")
            self.assertEqual(os.path.getsize(path), 3_000_000)
            self.assertEqual(actrules.fetch_clip(R.SIGNED, path, opener=lambda r, timeout: Answer(actrules.MAX_CLIP_BYTES + 1)), "fetch:too_large")
            self.assertEqual(actrules.fetch_clip(R.SIGNED, path, opener=lambda r, timeout: Answer(0)), "fetch:empty")


if __name__ == "__main__":
    unittest.main()
