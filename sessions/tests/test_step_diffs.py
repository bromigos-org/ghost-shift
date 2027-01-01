"""A step's diff (docs/sessions.md, "A step's diff"): the tick
sends each code-carrying step's diff after its event; the store checks and
screens it, keeps it once by the step's event, and serves it capped (or whole
with ?all=1) to whoever reads the session. The event carries `diff_summary`.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, OWNER, fleet_event  # noqa: E402

PR_URL = "https://github.com/bromigos-org/app/pull/474"


def record(lines_per_hunk=3, hunks=1, files=1, secret=False):
    def hunk(n):
        lines = [{"t": "+" if i % 2 else "-", "s": f"line {n}.{i}"} for i in range(lines_per_hunk)]
        if secret:
            lines[0] = {"t": "+", "s": "token = 'ghp_" + "a" * 36 + "'"}
        return {"old_start": 10 * n + 1, "old_lines": 3, "new_start": 10 * n + 1, "new_lines": 3, "header": "fn strip_symbols", "lines": lines}
    return {"schema": 1, "repo": "bromigos-org/app", "base": "a1b2c3d", "head": "e4f5a6b", "pr": {"number": 474, "url": PR_URL},
            "totals": {"files": files, "added": 40, "removed": 6}, "truncated": False,
            "files": [{"path": f"src/file{f}.rs", "old_path": None, "status": "modified", "language": "rust", "added": 40, "removed": 6,
                       "binary": False, "url": f"{PR_URL}/files#diff-{'ab' * 8}", "hunks": [hunk(n) for n in range(hunks)], "hunks_omitted": 0}
                      for f in range(files)]}


class Checks(unittest.TestCase):
    def test_a_good_record_and_its_screening(self):
        clean = S.check_diff_record(record(secret=True))
        self.assertIsNotNone(clean)
        self.assertNotIn("ghp_" + "a" * 36, json.dumps(clean), "a credential in the diff is taken out, like any store text")

    def test_what_is_refused(self):
        for change in (lambda r: r.update(schema=2), lambda r: r["files"][0].update(status="exploded"),
                       lambda r: r["pr"].update(url="https://evil.example/pull/1"), lambda r: r["files"][0].update(url="http://github.com/x/y/pull/1"),
                       lambda r: r["files"][0]["hunks"][0]["lines"].append({"t": "*", "s": "x"}), lambda r: r.update(extra=1),
                       lambda r: r["files"][0]["hunks"][0]["lines"].append({"t": "+", "s": "x" * (S.MAX_DIFF_LINE + 1)})):
            bad = record()
            change(bad)
            with self.subTest(bad=bad):
                self.assertIsNone(S.check_diff_record(bad))

    def test_an_answer_is_capped_and_says_so(self):
        capped = S.cap_diff(S.check_diff_record(record(lines_per_hunk=200, hunks=3, files=2)))
        self.assertTrue(capped["truncated"])
        first = capped["files"][0]
        self.assertEqual((len(first["hunks"]), first["hunks_omitted"]), (1, 2), "300 lines a file")
        self.assertLessEqual(sum(len(h["lines"]) for f in capped["files"] for h in f["hunks"]), S.DIFF_ANSWER_LINES)
        whole = S.check_diff_record(record(lines_per_hunk=3))
        self.assertFalse(S.cap_diff(whole)["truncated"])

    def test_the_summary_rides_on_the_event(self):
        summary = {"totals": {"files": 6, "added": 120, "removed": 14}, "truncated": False,
                   "files": [{"path": "src/package.rs", "status": "modified", "added": 40, "removed": 6}]}
        self.assertIn("diff_summary", S.PAYLOADS["pr.opened"])
        self.assertIn("diff_summary", S.PAYLOADS["attempt.finished"])
        self.assertIn("diff_summary", S.PAYLOADS["review.verdict"], "each round's verdict carries what its commit changed")
        self.assertIn("review.verdict", S.DIFF_STEP_TYPES)
        commit = S.check_diff_record({**record(), "pr": None, "commit": "e4f5a6b7c8",
                                      "files": [{**record()["files"][0], "url": "https://github.com/bromigos-org/app/commit/e4f5a6b7c8#diff-" + "ab" * 8}]})
        self.assertEqual(commit["commit"], "e4f5a6b7c8")
        self.assertEqual(summary["totals"]["files"], 6)

    def test_one_bad_diff_is_refused_by_name_and_the_others_are_taken(self):
        source = {"adapter": "gh-ledger", "key": "6060/1"}
        wide = record(lines_per_hunk=300, hunks=3)
        for hunk in wide["files"][0]["hunks"]:
            hunk["lines"] = [{"t": "+", "s": "\U0001f47b" * 200}] * 300                    # 2.1 MB as the store counts it
        body = {"schema": 1, "diffs": [{"source": source, "record": record()}, {"source": {**source, "key": "6060/2"}, "record": wide},
                                       {"source": {**source, "key": "6060/3"}, "record": {**record(), "repo": "no slash"}},
                                       {"source": {**source, "key": "6060/4"}, "record": record(lines_per_hunk=S.MAX_DIFF_KEPT_LINES + 1)},
                                       {"source": {"adapter": "gh-ledger"}, "record": record()}, "x", {"source": source, "record": record(), "more": 1},
                                       {"source": {**source, "url": "https://github.com/example-org/control/issues/1#issuecomment-1"}, "record": record()}]}
        found = S.check_diffs(body)
        self.assertEqual([(f["source"] and f["source"]["key"], f.get("why")) for f in found],
                         [("6060/1", None), ("6060/2", "too_large"), ("6060/3", "bad_record"), ("6060/4", "too_many_lines"), (None, "bad_source"),
                          (None, "bad_source"), ("6060/1", "bad_record"), ("6060/1", None)])
        self.assertEqual(found[-1]["source"], source, "an older tick's `url` is let go, not refused")
        for shape in ([], {"schema": 2, "diffs": body["diffs"]}, {"schema": 1, "diffs": []}, {"schema": 1, "diffs": [body["diffs"][0]] * (S.MAX_DIFFS + 1)}):
            self.assertIsNone(S.check_diffs(shape))

    def test_an_answer_says_how_much_it_leaves_out(self):
        self.assertEqual(S.say_omitted(record(lines_per_hunk=46))["omitted"], {"files": 0, "hunks": 0, "lines": 0})
        cut = record(lines_per_hunk=6)
        cut["files"][0]["hunks_omitted"], cut["totals"]["files"], cut["truncated"] = 4, 3, True
        self.assertEqual(S.say_omitted(cut)["omitted"], {"files": 2, "hunks": 4, "lines": 40})

    def test_the_writers_route(self):
        self.assertIn("/v1/diffs", S.WRITER_ROUTES)
        self.assertEqual(S.WRITER_BODY_LIMITS["/v1/diffs"], S.MAX_DIFFS_BODY_BYTES)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class DiffsTest(T.DatabaseCase):
    def setUp(self):
        self.anchor = "github:42#7400"
        summary = {"totals": {"files": 1, "added": 40, "removed": 6}, "truncated": False,
                   "files": [{"path": "src/file0.rs", "status": "modified", "added": 40, "removed": 6}]}
        status, answer = self.post([fleet_event(type_="pr.opened", key="pr/42/474/opened", anchor=self.anchor,
                                                payload={"repo": "app", "issue": 7400, "pr": 474, "url": PR_URL, "display": "bromigos-org/app#474",
                                                         "diff_summary": summary}, source={"adapter": "gh-pr", "key": "pr/42/474/opened"})])
        self.assertEqual(status, 200, answer)

    def send(self, diffs):
        answer = self.writer.handle("POST", "/v1/diffs", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                    "192.0.2.1", json.dumps({"schema": 1, "diffs": diffs}).encode())
        return answer[0], answer[1]

    def read(self, path):
        answer = self.reader.handle("GET", path, {"authorization": f"Bearer {KEYS.token(sub=OWNER)}"}, "192.0.2.4", b"")
        return answer[0], answer[1]

    def test_kept_once_by_its_event_and_read_capped_or_whole(self):
        status, answer = self.send([{"source": {"adapter": "gh-pr", "key": "pr/42/474/opened"}, "record": record(lines_per_hunk=200, hunks=3)}])
        self.assertEqual(status, 200, answer)
        (result,) = answer["results"]
        self.assertEqual(result["result"], "kept")
        again = self.send([{"source": {"adapter": "gh-pr", "key": "pr/42/474/opened"}, "record": record()}])[1]["results"][0]
        self.assertEqual(again["result"], "duplicate", "one diff a step")
        session_id, seq = result["session_id"], result["seq"]
        status, capped = self.read(f"/v1/t/bromigos/sessions/{session_id}/diffs/{seq}")
        self.assertEqual(status, 200, capped)
        self.assertTrue(capped["truncated"])
        self.assertEqual(capped["files"][0]["hunks_omitted"], 2)
        status, whole = self.read(f"/v1/t/bromigos/sessions/{session_id}/diffs/{seq}?all=1")
        self.assertEqual(len(whole["files"][0]["hunks"]), 3)
        self.assertEqual(self.read(f"/v1/t/bromigos/sessions/{session_id}/diffs/{seq + 999}")[0], 404)
        self.assertEqual(self.read(f"/v1/t/bromigos/sessions/{session_id}/diffs/{seq}?all=yes")[0], 400)

    def test_one_over_the_size_beside_small_ones(self):
        payload = {"repo": "app", "issue": 7400, "reviewer": "gate", "verdict": "approve"}
        status, answer = self.post([fleet_event(type_="review.verdict", key=f"7401/{n}", anchor=self.anchor, payload=payload) for n in (1, 2, 3)])
        self.assertEqual(status, 200, answer)
        wide = record(lines_per_hunk=300, hunks=3)
        for hunk in wide["files"][0]["hunks"]:
            hunk["lines"] = [{"t": "+", "s": "\U0001f47b" * 200}] * 300
        page = "https://github.com/example-org/control/issues/7400#issuecomment-3"
        lines = []
        with mock.patch.object(self.writer, "log", side_effect=lambda **fields: lines.append(fields)):
            status, answer = self.send([{"source": {"adapter": "gh-ledger", "key": "7401/1"}, "record": record()},
                                        {"source": {"adapter": "gh-ledger", "key": "7401/2"}, "record": wide},
                                        {"source": {"adapter": "gh-ledger", "key": "7401/3", "url": page}, "record": record()}])
        self.assertEqual((status, [r["result"] for r in answer["results"]]), (200, ["kept", "refused", "kept"]))
        self.assertEqual(answer["results"][1], {"source": {"adapter": "gh-ledger", "key": "7401/2"}, "result": "refused", "why": "too_large"})
        (line,) = [entry for entry in lines if entry.get("event") == "diffs"]
        self.assertEqual((line["kept"], line["refused"]), (2, [{"key": "7401/2", "why": "too_large"}]))
        kept = answer["results"][2]
        status, whole = self.read(f"/v1/t/bromigos/sessions/{kept['session_id']}/diffs/{kept['seq']}")
        self.assertEqual((status, whole["omitted"]), (200, {"files": 0, "hunks": 0, "lines": 43}), "46 lines changed, 3 shown")

    def test_a_body_that_is_refused_whole_says_why_in_the_log(self):
        lines = []
        with mock.patch.object(self.writer, "log", side_effect=lambda **fields: lines.append(fields)):
            self.assertEqual(self.send([])[0], 400)
        self.assertEqual([(l["decision"], l["reason"]) for l in lines if l.get("event") == "diffs"], [("refused", "bad_shape")])

    def test_no_event_and_a_step_that_carries_no_code(self):
        status, answer = self.send([{"source": {"adapter": "gh-pr", "key": "pr/42/999/opened"}, "record": record()}])
        self.assertEqual(answer["results"][0]["result"], "no_event")
        status, _answer = self.post([fleet_event(key="7400/1", anchor=self.anchor)])
        self.assertEqual(status, 200)
        answer = self.send([{"source": {"adapter": "gh-ledger", "key": "7400/1"}, "record": record()}])[1]
        self.assertEqual(answer["results"][0]["result"], "not_a_code_step")

    def test_only_the_relay_writes_them(self):
        answer = self.writer.handle("POST", "/v1/diffs", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"},
                                    "192.0.2.1", json.dumps({"schema": 1, "diffs": [{"source": {"adapter": "gh-pr", "key": "pr/42/474/opened"},
                                                                                    "record": record()}]}).encode())
        self.assertEqual(answer[0], 403)


if __name__ == "__main__":
    unittest.main()
