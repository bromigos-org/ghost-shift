"""Acting on a scheduled job from the Schedules screen (docs/sessions.md, "The
Schedules screen", "Acting"): change when it runs, its model or whether an
unchanged run is skipped; duplicate it; remove it. Owners only, checked in
the engine's rules and plain words, kept as a choice the tick carries out,
followed pending, applied with its pull request, or refused. The companies
and jobs here are made up."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import schedact as A  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER  # noqa: E402
from test_stats import StatsCase, catalog  # noqa: E402

PT = "America/Los_Angeles"
ANSWER = ("openid", "lab:read", "ghosts:answer")


class ShapeTest(unittest.TestCase):
    def test_routes_and_scopes(self):
        cfg = S.parse_config(json.dumps({"tenants": {"example-co": {}}, "writers": {}}))
        for word in ("edit", "duplicate", "remove"):
            parts = ["t", "example-co", "schedules", "ci-doctor", word]
            self.assertEqual(S._route_method(parts), "POST")
            self.assertEqual(S._scope_of(cfg, "POST", parts), cfg.answer_scope)
        self.assertEqual(S._route_method(["t", "example-co", "schedule-changes", "cho_" + "a" * 26]), "GET")

    def test_the_line_beside_the_copy_button(self):
        import schedboard as B
        self.assertEqual(B.copy_words(B.model_of({"model_tier": "frontier", "model": "gpt-6.2-sol"}), 21.0),
                         "A copy keeps the model and the schedule, so it costs as much again: on the plan, 21 runs a week. "
                         "It does not start work or file tickets by itself.")
        self.assertEqual(B.copy_words(B.model_of({"model_tier": "local"}), 7.0),
                         "A copy keeps the model and the schedule, free on the lab's model, 7 runs a week. It does not start work or file tickets by itself.")

    def test_the_words_of_a_change(self):
        detail = {"job": "ci-doctor", "from": {"when": "daily 06:35,18:35", "model": "local"}, "to": {"when": "daily 06:35,20:05", "model": "gateway"}}
        self.assertEqual(A.words_of("edit_job", detail, PT),
                         "When: from every day at 6:35 am and 6:35 pm to every day at 6:35 am and 8:05 pm; model: from the lab's model to the gateway's model")
        self.assertEqual(A.words_of("remove_job", {"job": "x"}, PT), "Remove the job")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ActingTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        reg = cls.now - timedelta(days=3)
        events = [catalog("ci-doctor", "daily 06:35,18:35", PT, reg, title="CI doctor", kind="doctor"),
                  catalog("ci-watch", "daily 09:05", PT, reg, title="CI watch", auto_start=True, may_file=3),
                  catalog("evening-brief", "daily 19:05", PT, reg, title="Evening brief"),
                  catalog("founders-brief", "daily 07:35", PT, reg, title="Founders brief"),
                  catalog("trigger-dms", None, PT, reg, kind="automation", title="Trigger DMs", trigger={"kind": "comment", "words": "A comment"})]
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer
        cls.n = 0

    def key(self):
        type(self).n += 1
        return f"{self.n:032x}"

    def act(self, job, word, body, sub=OWNER, scp=ANSWER):
        data = {"schema": 1, "key": self.key(), "device": {"id": "phone-1", "surface": "phone"}, **body}
        answer = self.reader.handle("POST", f"/v1/t/example-co/schedules/{job}/{word}", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"},
                                    "192.0.2.2", json.dumps(data).encode())
        return answer[0], answer[1], data

    def tick(self):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = self.writer.handle("POST", "/v1/choices", headers, "192.0.2.1", json.dumps({"after": 0}).encode())
        self.assertEqual(status, 200, answer)
        return answer["choices"]

    def outcome(self, choice_id, body):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = self.writer.handle("POST", f"/v1/choices/{choice_id}/outcome", headers, "192.0.2.1", json.dumps(body).encode())
        return status, answer

    def test_a_new_time_pending_then_applied_with_its_pull_request(self):
        status, answer, data = self.act("ci-doctor", "edit", {"set": {"when": {"days": "daily", "times": ["06:35", "20:05"]}}})
        self.assertEqual(status, 202, answer)
        self.assertEqual(answer["status"], "queued")
        change = answer["change_id"]
        # The same key again is the same change.
        again = self.reader.handle("POST", "/v1/t/example-co/schedules/ci-doctor/edit", {"authorization": f"Bearer {KEYS.token(scp=ANSWER)}"},
                                   "192.0.2.2", json.dumps(data).encode())
        self.assertEqual((again[0], again[1]["status"], again[1]["choice_id"]), (202, "duplicate", change))
        # One at a time per job.
        status, answer, _ = self.act("ci-doctor", "edit", {"set": {"model": "gateway"}})
        self.assertEqual((status, answer["error"]["message"]), (409, "A change to this job is still being carried out."))
        status, followed = self.get(f"/v1/t/example-co/schedule-changes/{change}?tz={PT}")
        self.assertEqual(status, 200, followed)
        self.assertEqual((followed["state"], followed["action"], followed["from"], followed["to"], followed["by"]),
                         ("pending", "edit", {"when": "daily 06:35,18:35"}, {"when": "daily 06:35,20:05"}, "you"))
        # The tick reads it with what it changes, and says what came of it.
        (queued,) = [c for c in self.tick() if c["choice_id"] == change]
        self.assertEqual((queued["choice"], queued["target"], queued["detail"]["to"]), ("edit_job", "ci-doctor", {"when": "daily 06:35,20:05"}))
        url = "https://github.com/example-org/control/pull/77"
        line = "Applied: CI doctor now runs every day at 6:35 AM and 8:05 PM, from its next run."
        self.assertEqual(self.outcome(change, {"state": "done", "line": line, "url": url})[0], 200)
        status, followed = self.get(f"/v1/t/example-co/schedule-changes/{change}")
        self.assertEqual((followed["state"], followed["line"], followed["pr"]), ("applied", line, {"number": 77, "url": url}))
        status, page = self.get("/v1/t/example-co/schedules/ci-doctor")
        self.assertEqual(page["job"]["changes"][0]["change_id"], change)
        self.assertEqual(self.outcome(change, {"state": "done", "line": line, "url": "javascript:alert(1)"})[0], 400)

    def owners_change(self, branch, token=None, **over):
        headers = {"authorization": f"Bearer {token or self.tokens['writer_broker']}", "session-tenant": "example-co"}
        return self.writer.handle("POST", "/v1/owners-change", headers, "192.0.2.1", json.dumps({"schema": 1, "branch": branch, **over}).encode())[:2]

    def test_the_merge_lane_reads_what_an_owner_chose_by_its_branch(self):
        """scripts/agentlib/approvals.py `_not_an_owners` decides by it; the branch is jobtext.py's."""
        from agentlib import jobtext
        status, answer, _ = self.act("ci-doctor", "edit", {"set": {"when": {"days": "daily", "times": ["06:35", "20:05"]}}})
        self.assertEqual(status, 202, answer)
        change = answer["change_id"]
        branch = jobtext.branch_of("ci-doctor", change)
        status, found = self.owners_change(branch)
        self.assertEqual((status, found["branch"]), (200, branch))
        choice = found["choice"]
        self.assertEqual({k: choice[k] for k in ("id", "kind", "state", "owner", "own_hand", "newest")},
                         {"id": change, "kind": "edit_job", "state": "queued", "owner": True, "own_hand": True, "newest": True})
        self.assertEqual((choice["detail"]["from"], choice["detail"]["to"]), ({"when": "daily 06:35,18:35"}, {"when": "daily 06:35,20:05"}))
        for other in (branch[:-1] + ("0" if branch[-1] != "0" else "1"), jobtext.branch_of("founders-brief", change), "schedule-draft/" + branch[14:], "main"):
            self.assertEqual(self.owners_change(other), (200, {"schema": 1, "branch": other, "choice": None}), other)
        for bad in (dict(schema=2), dict(more=1), dict(branch=7), dict(branch="x" * 201)):
            self.assertEqual(self.owners_change(**{"branch": branch, **bad})[0], 400, bad)
        self.assertIn(self.owners_change(branch, token="x")[0], (401, 403))

        def said(words, *args):
            with self.pool.connection() as conn, conn.transaction():
                conn.execute("ALTER TABLE choice DISABLE TRIGGER USER")        # the store itself can change no recorded choice (053)
                conn.execute(words, args)
                conn.execute("ALTER TABLE choice ENABLE TRIGGER USER")
            return self.owners_change(branch)[1]["choice"]
        self.assertFalse(said("UPDATE choice SET detail = detail || '{\"via\": \"vector\"}' WHERE id = %s", change)["own_hand"], "VECTOR in their name is not their own hand")
        self.assertFalse(said("UPDATE choice SET detail = detail - 'via' || '{\"by\": \"coordinator\"}' WHERE id = %s", change)["own_hand"])
        self.assertTrue(said("UPDATE choice SET detail = detail - 'by' WHERE id = %s", change)["own_hand"])
        self.assertFalse(said("UPDATE member SET role = 'member' WHERE sub = (SELECT sub FROM choice WHERE id = %s)", change)["owner"], "an owner no longer")
        self.assertTrue(said("UPDATE member SET role = 'owner' WHERE sub = (SELECT sub FROM choice WHERE id = %s)", change)["owner"])
        self.assertEqual(self.outcome(change, {"state": "refused", "line": "Not made."})[0], 200)
        status, answer, _ = self.act("ci-doctor", "edit", {"set": {"model": "gateway"}})
        self.assertEqual(status, 202, answer)
        first = self.owners_change(branch)[1]["choice"]
        self.assertEqual((first["state"], first["newest"]), ("refused", False))
        self.assertTrue(self.owners_change(jobtext.branch_of("ci-doctor", answer["change_id"]))[1]["choice"]["newest"])

    def test_refused_before_anything_is_queued_in_plain_words(self):
        cases = [
            ({"set": {"when": {"days": "daily", "times": ["07:35"]}}}, 400, "Founders brief starts at 07:35 too: pick another minute."),
            ({"set": {"when": {"days": "daily", "times": ["13:00"]}}}, 400, "That time is on the hour: pick a few minutes past."),
            ({"set": {"when": {"days": "daily", "times": ["13:05", "13:35"]}}}, 400, "Times must be at least an hour apart."),
            ({"set": {"model": "opus"}}, 400, "The model is local, gateway or frontier."),
            ({"set": {"when": {"days": "daily", "times": ["07:35"]}}}, 400, None),
            ({"set": {}}, 400, "Say what to change: when, model, skip_unchanged, auto_start, may_file or file_to."),
        ]
        for body, status, words in cases:
            got, answer, _ = self.act("founders-brief" if words is None else "ci-doctor", "edit", body)
            if words is None:
                self.assertEqual((got, answer["error"]["message"]), (409, "That is how it runs already."))
                continue
            self.assertEqual((got, answer["error"]["message"]), (status, words), body)
        self.assertEqual(self.act("no-such-job", "edit", {"set": {"model": "local"}})[:2][0], 404)
        status, answer, _ = self.act("trigger-dms", "edit", {"set": {"model": "local"}})
        self.assertEqual((status, answer["error"]["message"]), (409, "An automation is changed in its own product, not here."))
        status, answer, _ = self.act("founders-brief", "remove", {})
        self.assertEqual((status, answer["error"]["code"]), (400, "confirm_needed"))
        self.assertEqual(self.act("founders-brief", "edit", {"set": {"model": "local"}, "extra": 1})[0], 400)

    def test_only_an_owner_from_an_interactive_sign_in(self):
        status, answer, _ = self.act("founders-brief", "edit", {"set": {"model": "gateway"}}, sub=MEMBER)
        self.assertEqual((status, answer["error"]["message"]), (403, "Only an owner of this company changes its jobs."))
        self.assertEqual(self.act("founders-brief", "edit", {"set": {"model": "gateway"}}, sub=VIEWER)[0], 403)
        self.assertEqual(self.act("founders-brief", "edit", {"set": {"model": "gateway"}}, scp=("openid", "lab:read"))[0], 403)

    def test_a_copy_never_acts_by_itself_and_switching_that_on_is_said_and_confirmed(self):
        status, answer, _ = self.act("ci-watch", "duplicate", {"when": {"days": "daily", "times": ["10:05"]}})
        self.assertEqual(status, 202, answer)
        status, followed = self.get(f"/v1/t/example-co/schedule-changes/{answer['change_id']}")
        self.assertTrue(followed["words"].endswith("This copy does not start work or file tickets by itself; the original does."), followed["words"])
        self.assertEqual(followed["from"], {"auto_start": True, "may_file": 3, "file_to": "github"})
        status, answer, _ = self.act("evening-brief", "edit", {"set": {"may_file": 2, "auto_start": True}})
        self.assertEqual((status, answer["error"]["code"]), (400, "confirm_needed"))
        self.assertEqual(answer["error"]["message"], "Tickets this job files will start ghosts by themselves. This job will file up to 2 tickets a run by "
                                                     "itself. Send confirm: true to switch it on.")
        status, answer, _ = self.act("evening-brief", "edit", {"set": {"may_file": 2, "auto_start": True}, "confirm": True})
        self.assertEqual(status, 202, answer)
        status, followed = self.get(f"/v1/t/example-co/schedule-changes/{answer['change_id']}")
        self.assertIn("tickets it files start ghosts by themselves", followed["words"])
        from agentlib import choices, jobtext
        (queued,) = [c for c in self.tick() if c["choice_id"] == answer["change_id"]]
        self.assertNotIn("confirmed", queued["detail"], "the tick takes no key it does not know")
        self.assertIsNotNone(choices.detail_of(queued["detail"]))
        kept = self.owners_change(jobtext.branch_of("evening-brief", answer["change_id"]))[1]["choice"]["detail"]
        words = ["Tickets this job files will start ghosts by themselves.", "This job will file up to 2 tickets a run by itself."]
        self.assertEqual(kept["confirmed"], {"words": words, "sha256": jobtext.confirmation(kept, words)})
        # Switching it off needs no confirmation (here refused only because the
        # copy asked for above is still being carried out: one at a time).
        status, answer, _ = self.act("ci-watch", "edit", {"set": {"auto_start": False}})
        self.assertEqual((status, answer["error"]["code"]), (409, "choice_pending"))

    def test_duplicate_and_remove(self):
        status, answer, _ = self.act("founders-brief", "duplicate", {"when": {"days": "weekdays", "times": ["08:05"]}})
        self.assertEqual(status, 202, answer)
        (queued,) = [c for c in self.tick() if c["choice_id"] == answer["change_id"]]
        self.assertEqual((queued["detail"]["new_id"], queued["detail"]["name"], queued["detail"]["to"]),
                         ("founders-brief-2", "Founders brief 2", {"when": "weekdays 08:05"}))
        self.outcome(answer["change_id"], {"state": "refused", "line": "Refused: a job with that id exists already."})
        status, answer, _ = self.act("founders-brief", "duplicate", {"new_id": "ci-doctor"})
        self.assertEqual((status, answer["error"]["message"]), (409, "A job with that id exists already."))
        status, answer, _ = self.act("founders-brief", "remove", {"confirm": True})
        self.assertEqual(status, 202, answer)
        status, followed = self.get(f"/v1/t/example-co/schedule-changes/{answer['change_id']}")
        self.assertEqual((followed["action"], followed["words"]), ("remove", "Remove the job"))
        # Another company's change is simply not there.
        self.assertEqual(self.get(f"/v1/t/night-block/schedule-changes/{answer['change_id']}")[0], 404)


if __name__ == "__main__":
    unittest.main()
