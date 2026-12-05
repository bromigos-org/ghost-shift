"""Whether a job's named admin reads changed (POST /v1/admin/fingerprint;
docs/schedules.md, "Starting on an event"): the tick's identity
alone, a SHA-256 of each answer held to its shape and never the answer, a
read the lab marks for owners `not_allowed` unless the job is owners-only,
and each read at most every FINGERPRINT_SECONDS.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402
import broker  # noqa: E402
import test_admin  # noqa: E402
from test_broker import sign, tick_claims  # noqa: E402
from test_observe import observe_claims  # noqa: E402


def setUpModule():
    test_admin.setUpModule()


class Fingerprint(test_admin.Admin):
    """(test_admin's own tests run here too, on the same stand-in.)"""
    def print_of(self, body, token=None):
        self.now += 1
        token = token or sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        status, payload = self.broker.handle("POST", "/v1/admin/fingerprint", {"authorization": f"Bearer {token}"}, "192.0.2.51",
                                             json.dumps(body).encode())
        return status, payload

    def owners_config(self):
        data = json.loads(json.dumps(test_admin.CONFIG))
        data["businesses"]["example"]["queries"][2]["audience"] = "owners"
        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps(data), {"example"}), self.tmp.name, send=self.fake,
                                            monotonic=lambda: self.mono)

    def test_a_hash_and_never_the_answer_and_a_read_is_not_read_again_within_its_minutes(self):
        status, answer = self.print_of({"schema": 1, "queries": ["dm_rules"]})
        self.assertEqual(status, 200, self.lines[-1])
        first = answer["results"]["dm_rules"]
        self.assertEqual(first["status"], "ok")
        self.assertRegex(first["fingerprint"], r"^[0-9a-f]{64}$")
        self.assertNotIn("created_at", json.dumps(answer))
        self.assertEqual(self.tools_called(), ["list_dm_rules"])
        self.fake.calls.clear()
        self.fake.answers["list_dm_rules"] = {"rules": [{"count": 4, "enabled": True, "created_at": "2026-11-21T10:00:00Z"}]}
        self.assertEqual(self.print_of({"schema": 1, "queries": ["dm_rules"]})[1]["results"]["dm_rules"], first, "cached")
        self.assertEqual(self.tools_called(), [])
        # Its minutes pass.
        self.broker._fingerprints = {k: (at - broker.FINGERPRINT_SECONDS - 1, *rest) for k, (at, *rest) in self.broker._fingerprints.items()}
        changed = self.print_of({"schema": 1, "queries": ["dm_rules"]})[1]["results"]["dm_rules"]
        self.assertNotEqual(changed["fingerprint"], first["fingerprint"])

    def test_a_members_job_never_learns_that_an_owners_number_changed(self):
        self.owners_config()
        status, answer = self.print_of({"schema": 1, "queries": ["cost_guard"]})
        self.assertEqual(answer["results"]["cost_guard"], {"status": "not_allowed", "fingerprint": None})
        self.assertEqual(self.tools_called(), [])
        status, answer = self.print_of({"schema": 1, "queries": ["cost_guard"], "audience": "owners"})
        self.assertRegex(answer["results"]["cost_guard"]["fingerprint"], r"^[0-9a-f]{64}$")

    def test_only_the_ticks_identity_and_a_plain_request(self):
        observe = sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(self.print_of({"schema": 1, "queries": ["dm_rules"]}, token=observe)[0], 403)
        for body in ({"schema": 1}, {"schema": 1, "queries": []}, {"schema": 1, "queries": ["dm_rules"], "tool": "x"},
                     {"schema": 1, "queries": ["dm_rules"], "audience": "everyone"}, {"schema": 1, "queries": ["Bad Name"]}):
            self.assertEqual(self.print_of(body)[0], 400, body)
        self.assertEqual(self.tools_called(), [])

