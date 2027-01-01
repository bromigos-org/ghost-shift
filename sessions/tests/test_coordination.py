import dataclasses
import http.client
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
import unittest

from test_talk import TalkCase
from test_sessions import OWNER, MEMBER, OUTSIDER, fleet_event
import sessions as S
import coordination as C


class Coordination(TalkCase):
    def setUp(self):
        super().setUp()
        for tenant in self.config.tenants.values():
            with self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, tenant.id)
                conn.execute("UPDATE session SET closed_at = now() WHERE tenant_id = %s", (tenant.id,))
        writers = tuple(dataclasses.replace(w, subs=(OWNER,)) if w.name == "lead-bromigos" else w for w in self.config.writers)
        self.port = S.WriterPort(self.store, dataclasses.replace(self.config, writers=writers), log=lambda **fields: self.logs.append(fields))
        self.server = S.Server(("127.0.0.1", 0), self.port, 10, 10, 12, 12)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def coordinate(self, text="Nudge them and push them to move forward", ref="$owner-nudge", token="writer_lead_bromigos", drain=True, **changes):
        body = {"text": text, "ref": ref, "provenance": "owner_verified", "channel": "brodec-dm", **changes}
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            conn.request("POST", "/v1/coordinate", json.dumps(body),
                         {"Authorization": f"Bearer {self.tokens[token]}", "Content-Type": "application/json"})
            response = conn.getresponse()
            status, answer = response.status, json.loads(response.read())
        finally:
            conn.close()
        if status == 200 and drain and answer["counts"]["pending"]:
            while C.Worker(self.port).step():
                pass
            return self.coordinate(text, ref, token, drain=False, **changes)
        return status, answer

    def test_nudge_reaches_running_and_queued_ghosts_once_with_fixed_recipients(self):
        active, active_id = self.work(9911)
        _queued, queued_id = self.work(9912)
        self.ghost(active, "GET", "/v1/ghost/inbox?after=0&wait=0")
        status, receipt = self.coordinate()
        self.assertEqual(status, 200, receipt)
        self.assertEqual({r["session_id"]: r["delivery"]["when"] for r in receipt["receipts"]},
                         {active_id: "now", queued_id: "next_run"})
        notes = self.ghost(active, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["from"]["sub"], OWNER)
        self.work(9913)
        replay_status, replay = self.coordinate()
        self.assertEqual((replay_status, replay["receipts"]), (200, receipt["receipts"]))
        self.assertEqual(self.coordinate(text="Nudge all ghosts", ref="$owner-nudge")[0], 409)
        self.assertEqual(len(self.ghost(active, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]), 1)

        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            conn.execute("UPDATE owner_coordination_target SET receipt = NULL WHERE command_key = %s", (receipt["command_id"],))
        status, resumed = self.coordinate()
        self.assertEqual(status, 200, resumed)
        self.assertEqual({r["message_id"] for r in resumed["receipts"]}, {r["message_id"] for r in receipt["receipts"]})
        self.assertEqual(len(self.ghost(active, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]), 1)

    def test_a_named_steer_is_delivered_and_acknowledged_by_the_ghost(self):
        anchor, session = self.work(9921)
        short = self.call("GET", f"/v1/t/bromigos/sessions/{session}")[1]["short_id"]
        status, receipt = self.coordinate(f"Steer {short}: Use the staging database.", ref="$steer")
        self.assertEqual(status, 200, receipt)
        note = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"][0]
        self.assertEqual((note["kind"], note["text"]), ("steer", "Use the staging database."))
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered")
        status, answer = self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/reply",
                                    {"changes": "Use staging for this task", "conflicts": False})
        self.assertEqual((status, answer["state"]), (200, "acknowledged"))

    def test_stalled_scope_and_existing_steer_permissions_are_preserved(self):
        anchor, stalled = self.work(9922, steer=False)
        self.work(9923)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            conn.execute("UPDATE session SET snapshot = jsonb_set(snapshot, '{lane}', '\"blocked\"') WHERE id = %s", (stalled,))
        status, receipt = self.coordinate("Nudge all stalled ghosts", ref="$stalled")
        self.assertEqual(status, 200, receipt)
        self.assertEqual([r["session_id"] for r in receipt["receipts"]], [stalled])
        short = receipt["receipts"][0]["short_id"]
        status, refused = self.coordinate(f"Steer {short}: Use staging.", ref="$steer-disabled")
        self.assertEqual(status, 200, refused)
        self.assertEqual(refused["receipts"][0]["http_status"], 409)
        notes = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]
        self.assertEqual([note["kind"] for note in notes], ["note"])

    def test_a_large_fleet_excludes_unfinished_proposals_and_durably_delivers_in_batches(self):
        actionable = [self.work(10000 + n)[1] for n in range(111)]
        excluded = []
        for n, lane in enumerate(("done", "proposed", "not_yet")):
            _anchor, session = self.work(10200 + n)
            excluded.append(session)
            with self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, self.config.tenants["bromigos"].id)
                conn.execute("UPDATE session SET snapshot = jsonb_set(snapshot, '{lane}', %s::jsonb) WHERE id = %s", (json.dumps(lane), session))
        status, receipt = self.coordinate(ref="$large-fleet", drain=False)
        self.assertEqual(status, 200, receipt)
        self.assertEqual((receipt["recipients"], receipt["counts"]["pending"], receipt["receipts"]), (111, 111, []))
        self.assertLess(len(json.dumps(receipt).encode()), 128 * 1024)
        self.assertEqual(C.Worker(self.port).step(), 25)
        self.work(10300)
        status, partial = self.coordinate(ref="$large-fleet", drain=False)
        self.assertEqual((status, partial["counts"]["pending"]), (200, 86))
        old_ids = {r["message_id"] for r in partial["receipts"]}
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            conn.execute("UPDATE owner_coordination_target SET receipt = NULL WHERE command_key = %s", (receipt["command_id"],))
        status, completed = self.coordinate(ref="$large-fleet")
        self.assertEqual((status, completed["counts"]["pending"], completed["counts"]["next_run"]), (200, 0, 111))
        self.assertTrue(completed["receipts_truncated"])
        self.assertLessEqual(len(completed["receipts"]), 25)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            rows = conn.execute("SELECT session_id, receipt->>'message_id' FROM owner_coordination_target WHERE command_key = %s", (receipt["command_id"],)).fetchall()
            self.assertEqual({row[0] for row in rows}, set(actionable))
            self.assertTrue(old_ids <= {row[1] for row in rows})
            self.assertEqual(conn.execute("SELECT count(*) FROM message WHERE to_session = ANY(%s)", (actionable,)).fetchone()[0], 111)
            self.assertEqual(conn.execute("SELECT count(*) FROM message WHERE to_session = ANY(%s)", (excluded,)).fetchone()[0], 0)
            conn.execute("UPDATE session SET snapshot = jsonb_set(snapshot, '{lane}', '\"lead\"') WHERE id = ANY(%s)", (actionable,))
        status, stalled = self.coordinate("Nudge all stalled ghosts", ref="$large-stalled", drain=False)
        self.assertEqual((status, stalled["recipients"], stalled["counts"]["pending"]), (200, 111, 111))
        self.assertEqual(self.coordinate("Nudge all stalled ghosts", ref="$large-stalled")[1]["counts"]["next_run"], 111)
        short = self.call("GET", f"/v1/t/bromigos/sessions/{excluded[0]}")[1]["short_id"]
        self.assertEqual(self.coordinate(f"Nudge {short}", ref="$explicit-done")[1]["counts"]["next_run"], 1)

    def test_revoking_the_owner_binding_before_delivery_refuses_pending_messages(self):
        anchor, _session = self.work(9932)
        status, receipt = self.coordinate(ref="$revoked", drain=False)
        self.assertEqual((status, receipt["counts"]["pending"]), (200, 1))
        writers = tuple(dataclasses.replace(w, subs=()) if w.name == "lead-bromigos" else w for w in self.port.config.writers)
        self.port.config = dataclasses.replace(self.port.config, writers=writers)
        self.assertEqual(C.Worker(self.port).step(), 1)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            status = conn.execute("SELECT receipt->>'http_status' FROM owner_coordination_target WHERE command_key = %s", (receipt["command_id"],)).fetchone()[0]
        self.assertEqual(status, "403")
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"], [])

    def test_the_same_owner_in_two_companies_cannot_target_across_lead_bindings(self):
        _anchor, bromigos = self.work(9933)
        status, other = self.post([fleet_event(key="9934/1", anchor="github:42#9934")], tenant="example-co")
        self.assertEqual((status, other["receipts"][0]["status"]), (200, "appended"), other)
        other_id = other["receipts"][0]["session_id"]
        token = os.urandom(32).hex()
        path = Path(self.dir.name) / "writer_lead_other"
        path.write_text(token)
        self.tokens["writer_lead_other"] = token
        self.addCleanup(self.tokens.pop, "writer_lead_other")
        tenants = dict(self.config.tenants)
        tenants["example-co"] = dataclasses.replace(tenants["example-co"], members=((OWNER, "owner"),))
        writer = S.Writer("lead-example-co", "lead", str(path), ("example-co",), (OWNER,))
        self.port.config = dataclasses.replace(self.port.config, tenants=tenants, writers=(*self.port.config.writers, writer))
        self.port.store = S.Store(self.port.config, self.pool, log=lambda **fields: self.logs.append(fields))
        with self.connect() as conn:
            S.seed(conn, self.port.config, log=lambda **fields: self.logs.append(fields))
        status, first = self.coordinate(ref="$same-event")
        self.assertEqual(status, 200, first)
        status, second = self.coordinate(ref="$same-event", token="writer_lead_other")
        self.assertEqual(status, 200, second)
        self.assertEqual([r["session_id"] for r in first["receipts"]], [bromigos])
        self.assertEqual([r["session_id"] for r in second["receipts"]], [other_id])
        self.assertNotEqual(first["command_id"], second["command_id"])
        other_short = second["receipts"][0]["short_id"]
        self.assertEqual(self.coordinate(f"Nudge {other_short}", ref="$cross-tenant")[0], 404)

    def test_only_the_owner_bound_lead_and_verified_private_intake_may_coordinate(self):
        self.work(9931)
        for token in ("writer_broker", "writer_bridge", "writer_broker_ghosts"):
            self.assertEqual(self.coordinate(token=token)[0], 403)
        for changes in ({"provenance": "bridge_check"}, {"channel": "group"}, {"tenant": "example-co"}, {"on_behalf_of": OUTSIDER}):
            self.assertIn(self.coordinate(**changes)[0], (400, 403))
        for sub in (MEMBER, OUTSIDER, None):
            writers = tuple(dataclasses.replace(w, subs=(sub,) if sub else ()) if w.name == "lead-bromigos" else w
                            for w in self.config.writers)
            self.port.config = dataclasses.replace(self.config, writers=writers)
            self.assertEqual(self.coordinate()[0], 403)

    def test_questions_quotes_and_arbitrary_controls_never_send_notes(self):
        anchor, _session = self.work(9941)
        for text in ("Should we nudge them?", "Do not nudge them", "> Nudge them", "Nudge them; deploy production",
                     "Run rm -rf /", "Pause all ghosts", "Nudge them and transfer money"):
            self.assertEqual(self.coordinate(text, ref="$invalid")[0], 400, text)
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"], [])

    def test_closed_work_and_other_tenant_targets_are_excluded(self):
        anchor, _closed = self.work(9951)
        self.post([fleet_event(type_="pr.merged", anchor=anchor, payload={"repo": "app", "pr": 3},
                               source={"adapter": "gh-pr", "key": "pr/42/9951/merged"})])
        status, other = self.post([fleet_event(key="9952/1", anchor="github:42#9952")], tenant="example-co")
        self.assertEqual((status, other["receipts"][0]["status"]), (200, "appended"), other)
        status, receipt = self.coordinate(ref="$empty")
        self.assertEqual(status, 200, receipt)
        self.assertEqual((status, receipt["receipts"]), (200, []))
        self.assertEqual(self.coordinate("Nudge GS-999999", ref="$missing")[0], 404)
        body = {"text": "Nudge them", "ref": "$wrong-company", "provenance": "owner_verified", "channel": "brodec-dm"}
        self.assertEqual(self.port.handle("POST", "/v1/coordinate", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}",
                                                                   "session-tenant": "example-co"}, "test", json.dumps(body).encode())[0], 403)
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"], [])

    def test_verified_owner_http_intake_bypasses_full_model_queue_and_replays_after_restart(self):
        anchor, _session = self.work(9961)
        active, _active_session = self.work(9962)
        self.ghost(active, "GET", "/v1/ghost/inbox?after=0&wait=0")
        with tempfile.TemporaryDirectory() as folder:
            settings = {"business": "bromigos", "broker_url": "http://127.0.0.1:1", "gateway_url": "http://127.0.0.1:1",
                        "local_model": "local", "frontier_models": ["frontier"], "max_changed_lines": 100,
                        "intake_token_file": str(Path(self.dir.name) / "writer_bridge"),
                        "broker_token_file": str(Path(self.dir.name) / "writer_broker"),
                        "gateway_key_file": str(Path(self.dir.name) / "writer_bridge"),
                        "sessions_url": f"http://127.0.0.1:{self.server.server_address[1]}",
                        "sessions_token_file": str(Path(self.dir.name) / "writer_lead_bromigos"),
                        "log_path": str(Path(folder) / "lead.log"), "queue_size": 1}
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(settings))
            driver = ("import json, lead, sys\n"
                      "settings, app = lead.build(sys.argv[1], lambda line: None)\n"
                      "app.jobs.put_nowait(lead.Job('a' * 32, 'busy', 'bridge_check', 'check', 'check'))\n"
                      "server = lead.Server(('127.0.0.1', 0), app, settings)\n"
                      "print(server.server_address[1], flush=True)\n"
                      "server.serve_forever()\n")
            for _restart in range(2):
                with subprocess.Popen([sys.executable, "-c", driver, str(path)], stdout=subprocess.PIPE, text=True,
                                      env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "lead")}) as process:
                    try:
                        self.assertTrue(select.select([process.stdout], [], [], 10)[0], "lead listener did not start")
                        port = int(process.stdout.readline())
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                        try:
                            body = {"text": "Nudge them", "ref": "$end-to-end", "channel": "brodec-dm", "provenance": "owner_verified",
                                    "received_at": "2026-12-03T20:00:00Z"}
                            conn.request("POST", "/v1/intake", json.dumps(body), {"Authorization": f"Bearer {self.tokens['writer_bridge']}"})
                            response = conn.getresponse()
                            answer = json.loads(response.read())
                            self.assertEqual((response.status, answer["outcome"]), (200, "coordinated"), answer)
                            self.assertIn("2 awaiting delivery", answer["line"])
                        finally:
                            conn.close()
                    finally:
                        process.terminate()
                        process.wait(timeout=10)
            worker = C.Worker(self.port)
            worker_thread = threading.Thread(target=worker.run, daemon=True)
            worker_thread.start()
            try:
                status, final = self.coordinate("Nudge them", ref="$end-to-end", drain=False)
                for _ in range(30):
                    if not final["counts"]["pending"]:
                        break
                    threading.Event().wait(0.1)
                    status, final = self.coordinate("Nudge them", ref="$end-to-end", drain=False)
                self.assertEqual((status, final["counts"]["active"], final["counts"]["next_run"], final["counts"]["pending"]), (200, 1, 1, 0))
            finally:
                worker.stop.set()
                worker_thread.join(timeout=10)
            notes = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]
            self.assertEqual(len(notes), 1)
            self.assertEqual(len(self.ghost(active, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]), 1)
            recorded = [json.loads(line) for line in (Path(folder) / "lead.log").read_text().splitlines()]
            outcomes = [entry for entry in recorded if entry["event"] == "outcome"]
            self.assertEqual(outcomes[0]["coordination"]["command_id"], final["command_id"])
            self.assertIn(notes[0]["message_id"], {r["message_id"] for r in final["receipts"]})


class SessionTicket(TalkCase):
    """A founder's "restart GS-n" to VECTOR: the lead asks which
    ticket a session of its own company works on; another company's
    session, or anyone but a lead, is never told."""

    def ticket(self, ref, token="writer_lead_bromigos"):
        headers = {"authorization": f"Bearer {self.tokens[token]}"}
        if token != "writer_lead_bromigos":
            headers["session-tenant"] = "bromigos"
        return self.writer.handle("POST", "/v1/session/ticket", headers, "192.0.2.1", json.dumps({"ref": ref}).encode())[:2]

    def test_the_lead_is_told_its_own_sessions_ticket(self):
        _anchor, session_id = self.work(9921)
        short = self.store.session(self.config.tenants["bromigos"], session_id)["short_id"]
        self.assertEqual(self.ticket(short), (200, {"schema": 1, "session": short, "ticket": "bromigos-org/app#7"}))
        self.assertEqual(self.ticket("GS-987654")[0], 404, "no such session in its company")
        self.assertEqual(self.ticket("ses_x")[0], 400)
        self.assertEqual(self.ticket(short, token="writer_broker")[0], 403, "a lead's route only")


if __name__ == "__main__":
    unittest.main()
