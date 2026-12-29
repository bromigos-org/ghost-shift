"""One guarded gateway per company: every outside call a ghost
makes goes through the company's broker, and an act marked `approval:
"each"` runs only with a person's one-time yes for exactly that request
(docs/tools.md, "A person's yes for each act"). The broker asks the owner
itself, reads the answer from the store itself, and spends the yes once.

    python3 -m unittest discover -s broker/tests -p test_act_approval.py -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import test_acts  # noqa: E402
import test_broker  # noqa: E402
import test_session_grant  # noqa: E402
from test_acts import CLI_TOKEN, PROMPT, STUDIO_TOKEN, VIDEO, FakeStudio, config  # noqa: E402
from test_broker import sign  # noqa: E402


def setUpModule():
    test_acts.setUpModule()


def approved_config() -> dict:
    data = config()
    data["businesses"]["example"]["acts"][0] = {**copy.deepcopy(VIDEO), "approval": "each"}
    return data


def answered(request_id: str, choice: str = "approve", role: str = "owner", seq: int = 41, **more) -> dict:
    resolution = {"v": 1, "tenant": "example", "request_id": request_id, "short_id": "Q-1", "version": 1, "choice": choice,
                  "option_kind": "choose" if choice == "approve" else "decline", "answered_by": "owner-sub", "role": role, "via": "phone",
                  "device": None, "answered_at": "2027-01-15T18:00:00Z", "event": {"session_id": "ses_" + "s" * 26, "seq": 3}, **more}
    return {"tenant_seq": seq, "state": "answered", "request_id": request_id, "short_id": "Q-1", "version": 1, "choice": choice,
            "option_kind": resolution["option_kind"], "note": None, "resolution": resolution, "sig": "ed25519:" + "A" * 86 + "=="}


class Gateway(test_session_grant.SessionCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        creds = os.path.join(tmp.name, "admin")
        for folder, name, value in (("example@studio", "token", STUDIO_TOKEN), ("example@cli", "token", CLI_TOKEN)):
            os.makedirs(os.path.join(creds, folder), exist_ok=True)
            with open(os.path.join(creds, folder, name), "w") as handle:
                handle.write(value + "\n")
        self.studio = FakeStudio()
        desk = admin.AdminDesk(admin.parse_admin_config(json.dumps(approved_config()), {"example"}), creds, send=self.studio,
                               monotonic=lambda: self.mono)
        ledger = acts.SpendLedger(os.path.join(tmp.name, "state"), clock=lambda: self.now)
        self.assertTrue(ledger.open())
        self.addCleanup(ledger.close)
        self.broker.acts = acts.ActDesk(desk, ledger, creds, clock=lambda: self.now)
        self.port.acts = self.broker.acts

    def act_grant(self, n=3, run_id="777001"):
        status, body = self.ask(sign(test_broker.claims(run_id=run_id)), "author", json.dumps({"purpose": "author", "session_anchor": test_session_grant.ANCHOR,
                                                                                    "acts": n}).encode())
        self.assertEqual(status, 200, self.last())
        _status, answer = self.redeem(body["ticket"])
        return answer["session"]["grant"]

    def video(self, grant, key="launch-clip", prompt=PROMPT, approval=None):
        body = {"key": key, "act": "make_video", "arguments": {"prompt": prompt}}
        if approval is not None:
            body["approval"] = approval
        return self.call("POST", "/v1/session/act", grant, body)

    def test_an_act_without_its_yes_is_refused_and_the_owner_is_asked_for_exactly_it(self):
        grant = self.act_grant()
        status, answer = self.video(grant)
        self.assertEqual((status, answer["result"]), (202, "approval_needed"), self.lines[-1])
        self.assertEqual(self.studio.tools(), [], "nothing reached the product")
        (opened,) = [e for e in self.store.appended() if e["type"] == "request.opened"]
        self.assertIn("make_video", opened["payload"]["question"])
        self.assertIn(PROMPT, opened["payload"]["detail"], "the owner sees exactly what would be made")
        self.assertEqual(opened["payload"]["eligible"], {"roles": ["owner"], "subs": []})
        self.assertEqual([o["id"] for o in opened["payload"]["options"]], ["approve", "decline"])
        again_status, again = self.video(grant)
        self.assertEqual((again_status, again["request_id"]), (202, answer["request_id"]), "asked once, not again")
        self.assertEqual(len([e for e in self.store.appended() if e["type"] == "request.opened"]), 1)
        pending_status, pending = self.video(grant, approval=answer["request_id"])
        self.assertEqual((pending_status, pending["result"]), (202, "approval_pending"))
        self.assertEqual(self.studio.tools(), [])

    def test_the_owners_yes_makes_exactly_that_request_once(self):
        grant = self.act_grant()
        _status, asked = self.video(grant)
        self.store.inbox = {"resolutions": [answered(asked["request_id"])], "next": 41}
        other_status, other = self.video(grant, key="another", approval=asked["request_id"])
        self.assertEqual((other_status, other["reason"]), (403, "approval_not_for_this_request"), "another key is another request")
        changed_status, changed = self.video(grant, prompt="a different picture", approval=asked["request_id"])
        self.assertEqual((changed_status, changed["reason"]), (403, "approval_not_for_this_request"), "other arguments too")
        self.assertEqual(self.studio.tools(), [])
        status, made = self.video(grant, approval=asked["request_id"])
        self.assertEqual((status, made["result"]), (200, "made"), self.lines[-1])
        self.assertEqual(self.studio.tools(), ["generate_video"])
        status, present = self.video(grant, approval=asked["request_id"])
        self.assertEqual((status, present["result"]), (200, "present"), "the same request again is what was made, not a second act")
        self.assertEqual(self.studio.tools(), ["generate_video"], "made once")

    def test_a_no_vectors_own_decision_or_a_relayed_answer_is_not_a_yes(self):
        for run, entry in enumerate((lambda rid: answered(rid, choice="decline"), lambda rid: answered(rid, role="lead"),
                                     lambda rid: answered(rid, relayed_by="bridge"))):
            grant = self.act_grant(run_id=f"77800{run}")
            _status, asked = self.video(grant)
            self.store.inbox = {"resolutions": [entry(asked["request_id"])], "next": 41}
            status, answer = self.video(grant, approval=asked["request_id"])
            self.assertEqual((status, answer["reason"]), (403, "approval_declined"))
        self.assertEqual(self.studio.tools(), [])

    def test_the_ghost_holds_no_credential_every_call_goes_through_the_broker(self):
        grant = self.act_grant()
        _status, info = self.call("GET", "/v1/session/grant", grant)
        _status, asked = self.video(grant)
        self.store.inbox = {"resolutions": [answered(asked["request_id"])], "next": 41}
        _status, made = self.video(grant, approval=asked["request_id"])
        for seen in (info, asked, made):
            self.assertNotIn(STUDIO_TOKEN, json.dumps(seen))
            self.assertNotIn(CLI_TOKEN, json.dumps(seen))
        (call,) = [headers for url, headers, body in self.studio.calls if json.loads(body).get("method") == "tools/call"]
        self.assertEqual(call["Authorization"], f"Bearer {STUDIO_TOKEN}", "the broker called with the connection's token")


class Jobs(unittest.TestCase):
    """The tick's route can carry no person's yes: a job's call of such an act is refused."""
    make, act = test_acts.Desk.make, test_acts.Desk.act

    def setUp(self):
        test_acts.Desk.setUp(self)
        self.desk = self.make(approved_config())

    def test_a_jobs_call_is_refused_before_anything_is_sent(self):
        result = self.act()
        self.assertEqual((result["result"], result["why"]), ("refused", "approval_needed"))
        self.assertEqual(self.studio.tools(), [])
        catalog = {entry["act"]: entry for entry in self.desk.catalog("example")["acts"]}
        self.assertEqual(catalog["make_video"]["approval"], "each")
        made = self.act(name="draft_in_calendar", key="schedule/trend-watch/101/2", asset_url="https://studio.example/v/1")
        self.assertEqual(made["result"], "made", "an act without `approval` runs as before")

    def test_the_configuration(self):
        data = config()
        data["businesses"]["example"]["acts"][0]["approval"] = "always"
        with self.assertRaisesRegex(admin.AdminConfigError, "approval` is"):
            admin.parse_admin_config(json.dumps(data), {"example"})
        data["businesses"]["example"]["acts"] = [{"name": "doc_create", "via": "google", "approval": "each"}]
        with self.assertRaisesRegex(admin.AdminConfigError, "approval` is"):
            admin.parse_admin_config(json.dumps(data), {"example"})


if __name__ == "__main__":
    unittest.main()
