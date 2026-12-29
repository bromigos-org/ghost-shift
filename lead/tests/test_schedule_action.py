"""A job the owner asked for from the command line (`bromigos ghosts schedule
add`; bromigOS docs/ghosts.md, "Jobs and making things"), end to end: the
CLI's `bromigos.schedule_action` arrives as the owner's direction, the lead
drafts it by code (lead/scheduling.py `action_of`, `action_edit`), the tick
opens a pull request with the job file and merges nothing (scripts/act.py
`draft_schedule`), the owner's card asks their yes, and only the owner's
answer merges exactly that file (`merge_schedule`). A member's yes or a
ghost's merges nothing.

The session store and the broker are stand-in HTTP servers on 127.0.0.1, as
in test_lead.py; GitHub is tests/fake_github.py, as in tests/test_schedule_kind.py.
The direction's shape is the store's own (sessions/sessions.py
`give_direction`: the receipt's fields, `by_ghost`, `through`), the action's
the CLI's own (bromigOS tests/ghosts/test_schedule_edit.py, "the text is
exactly that JSON object"), the answer's the store's resolution
(policy.py `_resolution` refuses any other role or shape).

    python3 -m unittest discover -s lead/tests -p test_schedule_action.py -v
"""

import hashlib
import json
import os
import re
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import lead  # noqa: E402
import scheduling  # noqa: E402
from test_lead import Base, Server  # noqa: E402

# The tick's side, after the lead's modules (no name is in both folders).
sys.path.append(os.path.join(ROOT, "tests"))
import fake_github as fx  # noqa: E402
from fake_github import NOW, FakeGitHub  # noqa: E402

import act  # noqa: E402
from agentlib import leadtickets, markers, planner, policy  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

BUSINESS = "acme"            # fake_github's business
POLICY = policy.parse('lead:\n  owner: alice\n  review_by: "2027-02-27"\n')
LEAD_ISSUE = 90
MAIN = "e" * 40
JOBS = [{"id": "weekly-recap", "name": "Weekly recap", "when": "fri 16:00"}]
SIG = "ed25519:" + "A" * 86 + "=="


def cli_text(**changes) -> str:
    """Exactly what `bromigos ghosts schedule add --company acme --title "Weekly digest" --does ... --when ... --yes` sends."""
    action = {"kind": "bromigos.schedule_action", "schema": 1, "action": "add", "company": BUSINESS, "job": None, "title": "Weekly digest",
              "does": "Sum up the week's merged work", "when": "every Monday at 9:00", "model_tier": "local"}
    action.update(changes)
    return json.dumps(action, ensure_ascii=False)


class FromTheCommandLine(Base):
    def setUp(self):
        super().setUp()
        self.directions, self.resolutions, self.outcomes = [], [], []
        self.store = Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 40 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(business=BUSINESS, sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.lead = self.make(self.settings)
        stop = threading.Event()
        self.addCleanup(stop.set)
        threading.Thread(target=self.lead.work, args=(stop,), daemon=True).start()
        # The control repository, as the tick sees it.
        self.gh = FakeGitHub()
        self.gh.branches[("control", "main")] = MAIN
        patcher = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "LEAD_AUTOSTART": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    # -- the stand-ins ------------------------------------------------------
    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "control_repo": f"{fx.ORG}/control", "timezone": "America/Los_Angeles", "schedules": JOBS}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": BUSINESS, "feed": feed}]}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    # The store's routes this test calls, each with its one verb (sessions/sessions.py `WRITER_ROUTES`): another verb is 405, as there
    # (`NOT_ALLOWED`), and any other route 404.
    ROUTES = ((re.compile(r"/v1/directions(\?.*)?"), "GET"), (re.compile(r"/v1/resolutions(\?.*)?"), "GET"), (re.compile(r"/v1/reactions"), "POST"),
              (re.compile(r"/v1/directions/dir_[0-9a-hjkmnp-tv-z]{26}/outcome"), "POST"))
    NOT_ALLOWED = (405, b'{"error":{"code":"method_not_allowed","message":"method not allowed"}}', "application/json")
    BAD_REQUEST = (400, b'{"error":{"code":"bad_request","message":"bad request"}}', "application/json")

    def answer_store(self, method, path, body):
        verb = next((v for pattern, v in self.ROUTES if pattern.fullmatch(path)), None)
        if verb is None:
            return 404, b"{}", "application/json"
        if method != verb:
            return self.NOT_ALLOWED
        if path.startswith("/v1/directions?") or path == "/v1/directions":
            return 200, json.dumps({"schema": 1, "directions": self.directions, "next": 0}).encode(), "application/json"
        if path.startswith("/v1/resolutions"):
            return 200, json.dumps({"schema": 1, "resolutions": self.resolutions, "next": len(self.resolutions)}).encode(), "application/json"
        if path == "/v1/reactions":
            return 200, b'{"schema":1,"status":"added"}', "application/json"
        # POST /v1/directions/{id}/outcome: the body the store takes (sessions/sessions.py, the outcome route's checks), else 400.
        data = json.loads(body)
        if (not isinstance(data, dict) or set(data) - {"state", "outcome", "line", "request_id"} or data.get("state") not in ("read", "answered")
                or (data.get("outcome") is not None and not (isinstance(data["outcome"], str) and re.fullmatch(r"[a-z]{1,20}", data["outcome"])))
                or (data.get("line") is not None and not (isinstance(data["line"], str) and len(data["line"]) <= 600))
                or (data.get("request_id") is not None and not (isinstance(data["request_id"], str) and re.fullmatch(r"[0-9a-f]{32}", data["request_id"])))):
            return self.BAD_REQUEST
        self.outcomes.append((path, data))
        return 200, b'{"schema":1,"status":"recorded"}', "application/json"

    def direction(self, text, n=1, item_more=None, **receipt):
        """One item of GET /v1/directions, as the store keeps it (sessions.py `give_direction`)."""
        direction_id = "dir_" + "abcdefghjkmnpqrstvwxyz"[n - 1] * 26
        base = {"v": 1, "tenant": BUSINESS, "direction_id": direction_id, "given_by": "uid-owner", "role": "owner", "via": "cli", "voice": False,
                "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "given_at": "2027-01-15T08:00:00Z", "event": {"session_id": "ses_" + "b" * 26, "seq": 3}}
        base.update(receipt)
        return {"tenant_seq": n, "direction_id": direction_id, "text": text, "receipt": base, "sig": SIG, "state": "queued", **(item_more or {})}

    def answer(self, request_id, n, role="owner", option_kind="choose"):
        """One item of GET /v1/resolutions: the answer to the card that asks the owner's yes (scheduling.py `card_event`)."""
        resolution = {"v": 1, "tenant": BUSINESS, "request_id": "req_" + "0123456789abcdefghjkmnpqr" + "stvwxyz"[n], "short_id": f"Q-{40 + n}",
                      "version": 1, "choice": "add", "option_kind": option_kind, "answered_by": "sub-1234", "role": role, "via": "phone",
                      "device": None, "answered_at": "2027-01-15T07:58:00Z", "event": {"session_id": "ses_" + "c" * 26, "seq": 9}}
        return {"tenant_seq": n, "resolution": resolution, "sig": SIG, "note": None,
                "request": {"request_id": resolution["request_id"], "short_id": resolution["short_id"], "session_id": "ses_" + "c" * 26,
                            "short_session": "GS-9", "anchor": f"lead:{request_id}", "issue": None, "category": "direction", "continue": True,
                            "choice_label": "Add it"}}

    # -- the steps ----------------------------------------------------------
    def send(self, text, **more):
        self.taken.clear()
        self.directions = [self.direction(text, **more)]
        self.lead.desk.directions.after = 0
        self.assertEqual(self.lead.desk.poll_directions(), 1)
        return list(self.taken)

    def plan(self, *requests):
        p = planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), lead={"requests": list(requests), "policy": POLICY, "policy_error": "", "autostart": False})
        return [a for a in p["actions"] if a["type"] in ("draft_schedule", "merge_schedule")]

    def tick(self, *requests):
        """One tick: the plan's schedule actions, carried out; its Lead ledger lines are then what the next tick reads."""
        actions = self.plan(*requests)
        actor = act.Actor(fx.cfg(), None, self.gh, "main")
        actor.run({"actions": actions})
        bodies = [e[3] for e in self.gh.did("comment")]
        self.gh.control_issues.clear()
        self.gh.state_issue("Lead", LEAD_ISSUE, [fx.comment(body, user=ACTIONS_BOT, at=fx.ago(minutes=30)) for body in bodies])
        return actions, actor

    def ledger(self):
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        return leadtickets.lines(comments, ACTIONS_BOT)

    def answered(self, request_id, n, **kw):
        self.taken.clear()
        self.resolutions = [self.answer(request_id, n, **kw)]
        self.lead.answers.after = 0
        self.lead.answers.poll()
        return list(self.taken)

    def drafted(self):
        """The owner sends the CLI's action; the tick drafts it; the lead puts the card in front of them. The draft's request and PR."""
        (request,) = self.send(cli_text())
        actions, actor = self.tick(request)
        self.assertEqual([(a["type"], a["outcome"], a["rule"], a["mode"]) for a in actions], [("draft_schedule", "propose", "schedule.draft", "draft")])
        (result,) = [r for r in actor.lead_results if r["request_id"] == request["request_id"]]
        self.results = {"schema": 1, "results": [{"seq": 1, **result}], "next": 1}
        self.lead.poll_results()
        return request, result["issue"]

    # -- the tests ----------------------------------------------------------
    def test_an_owners_job_from_the_command_line_merges_only_on_their_yes(self):
        request, number = self.drafted()
        # The lead read it by code, as the owner's own direction, and left the job's draft.
        self.assertEqual((request["kind"], request["repo"], request["paths"], request["size"], request["source"]["provenance"]),
                         ("schedule", "control", ["schedules/weekly-digest.md"], 1, "owner_direction"))
        self.assertEqual(json.loads(request["body"]), {
            "schedule_edit": 1, "action": "add", "id": "weekly-digest", "prompt": "Sum up the week's merged work",
            "set": {"name": "Weekly digest", "when": "every Monday at 9:00", "tools": ["github-read"], "may_file": 0, "model": "local"}})
        self.assertEqual([c for c in self.gateway.seen if c["path"] in ("/v1/responses", "/v1/chat/completions")], [], "no model read it")
        ((path, said),) = self.outcomes
        self.assertEqual((path, said["state"], said["outcome"]), (f"/v1/directions/{'dir_' + 'a' * 26}/outcome", "answered", "proposing"))
        for words in ("Weekly digest (acme)", "every Monday at 9:00", "reads GitHub", "digest only", "model: local", "nothing changes until you say yes"):
            self.assertIn(words, said["line"])
        # The tick drafted the pull request with the job file, and merged nothing.
        (pull,) = self.gh.did("create_pull")
        self.assertEqual((pull[2], pull[5]), ("Schedule add: weekly-digest", "main"))
        (put,) = self.gh.did("put_file")
        self.assertEqual((put[2], put[3]), ("schedules/weekly-digest.md", pull[4]))
        for line in ("name: Weekly digest", "when: mon 09:00", "tools: [github-read]", "may_file: 0", "model: local", "auto_start: false"):
            self.assertIn(f"\n{line}\n", put[4])
        self.assertTrue(put[4].endswith("---\nSum up the week's merged work\n"), put[4])
        self.assertEqual(self.gh.did("merge"), [])
        # The owner's card asks their yes, about exactly that pull request.
        with open(self.settings.outbox_path, encoding="ascii") as handle:
            (card,) = [json.loads(line) for line in handle if '"request.opened"' in line]
        self.assertEqual(card["session"]["anchor"], f"lead:{request['request_id']}")
        self.assertEqual(card["payload"]["eligible"], {"roles": ["owner"], "subs": []})
        self.assertEqual((card["payload"]["schedule"]["pr"]["number"], card["payload"]["schedule"]["model_tier"]), (number, "local"))
        # Before the yes, another tick merges nothing: the draft waits.
        self.gh.files[("control", number)] = [{"filename": "schedules/weekly-digest.md"}]
        self.tick(request)
        self.assertEqual(self.gh.did("merge"), [])
        # The owner says "Add it": the lead's follow-up is their yes to that draft, and the tick merges exactly it.
        (yes,) = self.answered(request["request_id"], 1)
        self.assertEqual((yes["kind"], yes["repo"], yes["paths"], yes["source"]["provenance"]),
                         ("schedule", "control", ["schedules/weekly-digest.md"], "request_answer_owner"))
        actions, _actor = self.tick(yes)
        self.assertEqual([(a["type"], a["outcome"], a["rule"], a["pr"]) for a in actions], [("merge_schedule", "start", "schedule.merge", number)])
        (merged,) = self.gh.did("merge")
        self.assertEqual((merged[2], merged[4], merged[5]), (number, "squash", f"Schedule add: weekly-digest (#{number})"))
        self.assertEqual((self.ledger()[-1]["outcome"], self.ledger()[-1]["rule"]), ("start", "schedule.merge"))

    def test_a_members_yes_merges_nothing(self):
        request, number = self.drafted()
        self.gh.files[("control", number)] = [{"filename": "schedules/weekly-digest.md"}]
        (yes,) = self.answered(request["request_id"], 2, role="member")
        self.assertEqual(yes["source"]["provenance"], "request_answer_member")
        actions, _actor = self.tick(yes)
        self.assertEqual([(a["type"], a["outcome"], a["rule"], a["mode"]) for a in actions], [("draft_schedule", "propose", "schedule.member", "record")])
        self.assertEqual(self.gh.did("merge"), [])
        self.assertEqual((self.ledger()[-1]["outcome"], self.ledger()[-1]["rule"]), ("propose", "schedule.member"))

    def test_a_ghosts_yes_merges_nothing(self):
        request, number = self.drafted()
        self.gh.files[("control", number)] = [{"filename": "schedules/weekly-digest.md"}]
        # An answer by anyone but a person of the company (the store signs only `owner` or `member`): the lead files nothing.
        for role in ("ghost", "vector", "lead"):
            self.assertEqual(self.answered(request["request_id"], 3, role=role), [], role)
        # A ghost's own request for the job's file, in the owner's place: never merged.
        ghost = dict(request, request_id="9" * 32, source=dict(request["source"], intake_id="8" * 32, provenance=policy.GHOST_FILED))
        actions, _actor = self.tick(ghost)
        self.assertEqual([(a["type"], a["outcome"], a["rule"]) for a in actions], [("draft_schedule", "never", "schedule-provenance")])
        self.assertEqual(self.gh.did("merge"), [])
        self.assertEqual(len(self.gh.did("create_pull")), 1, "no second draft either")

    def test_the_action_from_anyone_but_the_owner_by_their_own_hand_drafts_nothing(self):
        for n, (receipt, more) in enumerate((({"by_ghost": "pilot"}, {}),                    # the owner's ghost brought it
                                             ({}, {"from_seat": True}),                      # VECTOR's account sent it
                                             ({"through": "vector"}, {})), start=1):         # a person's VECTOR carried it
            taken = self.send(cli_text(), n=n, item_more=more, **receipt)
            self.assertEqual(taken, [], (receipt, more))
            self.assertIn("only when an owner sends it themselves", self.outcomes[-1][1]["line"])
        # A member may not write a direction at all (the store refuses it, sessions.py `give_direction`); one that says so is not read.
        self.outcomes.clear()
        self.assertEqual(self.send(cli_text(), n=4, role="member"), [])
        self.assertEqual(self.outcomes, [])
        self.assertEqual(self.gh.did("create_pull"), [])

    def test_an_action_out_of_shape_drafts_nothing_and_says_why(self):
        cases = [({"company": "other-co"}, "another company"), ({"action": "change", "job": "weekly-recap"}, "only adding a job"),
                 ({"schema": 2}, "schema 1"), ({"title": "Weekly digest!"}, "a job's title"), ({"does": "Sum it"}, "20 to 4000"),
                 ({"model_tier": "gpt"}, "the model is local"), ({"model_tier": ["local"]}, "the model is local"),
                 ({"model_tier": {"local": True}}, "the model is local"), ({"model_tier": None}, "the model is local"),
                 ({"when": "x" * 41}, "at most 40"), ({"extra": 1}, "its fields exactly")]
        for n, (change, words) in enumerate(cases, start=1):
            self.assertEqual(self.send(cli_text(**change), n=n), [], change)
            self.assertEqual(self.outcomes[-1][1]["outcome"], "noted", change)
            self.assertIn(words, self.outcomes[-1][1]["line"], change)

    def test_a_title_like_an_existing_jobs_gets_an_id_of_its_own(self):
        (request,) = self.send(cli_text(title="Weekly recap", model_tier="subscription"))
        self.assertEqual(request["paths"], ["schedules/weekly-recap-2.md"])
        self.assertEqual(json.loads(request["body"])["set"]["model"], "frontier", "Claude, in the job file's words")


    # -- the stand-in itself -------------------------------------------------
    def call(self, method, path, body=None):
        import urllib.error
        import urllib.request
        request = urllib.request.Request(self.store.url + path, data=json.dumps(body).encode() if body is not None else None, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:
                return answer.status
        except urllib.error.HTTPError as error:
            return error.code

    def test_the_stand_in_store_refuses_what_the_store_refuses(self):
        """Another verb on a route, an unknown route, an outcome out of shape (sessions/sessions.py `WRITER_ROUTES`, the outcome route)."""
        outcome = f"/v1/directions/{'dir_' + 'a' * 26}/outcome"
        self.assertEqual(self.call("POST", "/v1/directions?after=0&limit=20", {}), 405)
        self.assertEqual(self.call("POST", "/v1/resolutions?after=0&limit=100", {}), 405)
        self.assertEqual(self.call("GET", outcome), 405)
        self.assertEqual(self.call("POST", f"/v1/directions/{'dir_' + 'a' * 26}/elsewhere", {}), 404)
        self.assertEqual(self.call("POST", outcome, {"state": "done"}), 400)
        self.assertEqual(self.call("POST", outcome, {"state": "answered", "extra": 1}), 400)
        self.assertEqual(self.call("POST", outcome, {"state": "answered", "outcome": "proposing", "line": "x", "request_id": "a" * 32}), 200)
        self.assertEqual(len(self.outcomes), 1)


class Pieces(unittest.TestCase):
    def test_only_the_cli_s_object_is_an_action(self):
        self.assertIsNotNone(scheduling.action_of(cli_text()))
        for text in ("Add a job that sums up the week every Monday at 9", '{"kind": "other"}', "{not json", '["bromigos.schedule_action"]'):
            self.assertIsNone(scheduling.action_of(text), text)

    def test_each_tier_is_the_job_file_s_model(self):
        """sessions/schedboard.py `model_of`: the store's `frontier` is the gateway's path, `subscription` is Claude's."""
        for tier, model in (("local", "local"), ("frontier", "gateway"), ("subscription", "frontier")):
            edit, why = scheduling.action_edit(json.loads(cli_text(model_tier=tier)), BUSINESS, {})
            self.assertEqual((edit["set"]["model"], why), (model, None))
            self.assertEqual(scheduling.preview_of(edit, {}, BUSINESS, "UTC")["model_tier"], tier)


if __name__ == "__main__":
    unittest.main()
