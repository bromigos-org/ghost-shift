"""What survives a broker restart (state.py; docs/security.md, "What
survives a restart"): hashes, bindings, expiry and spent flags, never a
ticket, a grant or a token, written behind serving by one writer."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402
import egress  # noqa: E402
import state  # noqa: E402

NOW = 1_800_000_000.0
MINTED = "ghs_" + "R" * 36  # a repository token the egress desk minted for a grant
REAL_TOKEN = "sk-ant-oat01-" + "Q" * 90  # a held Claude token: memory only
STAND_IN = "sk-ant-oat01-" + "s" * 90  # its stand-in, which the job holds and which opens nothing: kept


def stores():
    return {"tickets": broker.Memory(), "media": broker.MediaGrants(), "sessions": broker.SessionGrants(), "egress": egress.EgressGrants()}


def fill(held):
    """One of each, as a run's ticket job and redeem make them; returns the
    values a holder has (which must never reach the file)."""
    ticket = broker.Ticket("bromigos", 2, "46371924577", "1", "example-org/agents/.github/workflows/work.yml@refs/heads/main", "author", NOW + 600,
                           "github:1475073738#5", "bromigos-org/mehshell", 5)
    value, why = held["tickets"].issue("jti-abc", NOW + 900, (2000002, "46371924577", "1", "author"), NOW + 7200, ticket, NOW)
    assert why is None
    spent, _ = held["tickets"].issue("jti-def", NOW + 900, (2000002, "46371924577", "1", "second-review"), NOW + 7200,
                                     broker.Ticket("bromigos", 2, "46371924577", "1", "w", "second-review", NOW + 600), NOW)
    held["tickets"].redeem(spent, NOW)
    media = held["media"].issue("bromigos", "46371924577", "1", NOW + 3600, NOW)
    held["media"].reserve(held["media"].find(media, NOW), "demo.mp4", 1024)
    session = held["sessions"].issue("bromigos", "46371924577", "1", "github:1475073738#5", NOW + 3600, NOW)
    found = held["sessions"].find(session, NOW)
    held["sessions"].event_for(found, "report", "k1", "d" * 64, lambda at: {"type": "ghost.report", "text": "SECRET-SOUNDING WORDS A GHOST WROTE"}, NOW)
    found.transcript_lines, found.transcript_bytes, found.replies = 40, 9000, 2
    grant = egress.EgressGrant("bromigos", "46371924577", "1", "author", "bromigos-org/mehshell", 5, NOW + 3600,
                               held=(("token", "api.anthropic.com", STAND_IN, REAL_TOKEN),), account=3)
    out = held["egress"].issue(grant, NOW)
    grant.token, grant.token_expires_at = MINTED, NOW + 3600
    return {"ticket": value, "spent": spent, "media": media, "session": session, "egress": out}


class StateFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "state")
        self.files = []

    def file(self, held, clock=lambda: NOW):
        made = state.StateFile(self.path, held, clock=clock)
        self.assertTrue(made.acquire())
        self.files.append(made)
        self.addCleanup(lambda: made._lock_handle and made in self.files and os.close(made._lock_handle))
        return made

    def test_a_restart_keeps_the_tickets_and_grants_of_running_jobs(self):
        held = stores()
        values = fill(held)
        self.assertTrue(self.file(held).write_once())
        again = stores()
        made = state.StateFile(self.path, again, clock=lambda: NOW + 60)
        counts = made.load()
        self.assertEqual(counts, {"tickets": 5, "media": 1, "sessions": 1, "egress": 1}, "two tokens, two run attempts, one live ticket; the spent one is gone")
        ticket, why = again["tickets"].redeem(values["ticket"], NOW + 60)
        self.assertEqual((why, ticket.purpose, ticket.repository, ticket.issue), (None, "author", "bromigos-org/mehshell", 5))
        self.assertEqual(again["tickets"].redeem(values["spent"], NOW + 60)[1], "unknown_or_used_ticket", "a spent ticket stays spent")
        self.assertEqual(again["tickets"].issue("jti-abc", NOW + 900, (9, "x", "1", "author"), NOW + 7200, ticket, NOW + 60)[1], "replayed_token")
        self.assertEqual(again["tickets"].issue("jti-new", NOW + 900, (2000002, "46371924577", "1", "author"), NOW + 7200, ticket, NOW + 60)[1],
                         "ticket_already_issued", "one ticket per run attempt and purpose, across the restart")
        self.assertEqual(again["media"].find(values["media"], NOW + 60).objects, {"demo.mp4": 1024})
        session = again["sessions"].find(values["session"], NOW + 60)
        self.assertEqual((session.anchor, session.reports, session.transcript_lines, session.transcript_bytes, session.replies),
                         ("github:1475073738#5", 1, 40, 9000, 2), "the counts stay, the transcript's and the replies' too")
        self.assertEqual(session.events, {"k1": ("report", "d" * 64, None, NOW)}, "of the event: its route, digest and time; not the event")
        grant = again["egress"].find(values["egress"], NOW + 60)
        self.assertEqual((grant.repository, grant.issue, grant.token), ("bromigos-org/mehshell", 5, ""), "the repository token is minted again")
        self.assertEqual((grant.account, grant.held), (3, (("token", "api.anthropic.com", STAND_IN, ""),)),
                         "a held credential comes back without its value, which the desk reads again")
        # What expired while the broker was down does not come back.
        late = stores()
        state.StateFile(self.path, late, clock=lambda: NOW + 4000).load()
        self.assertIsNone(late["egress"].find(values["egress"], NOW + 4000))
        self.assertEqual(late["tickets"].redeem(values["ticket"], NOW + 4000)[1], "unknown_or_used_ticket")

    def test_the_file_holds_no_secret_material(self):
        held = stores()
        values = fill(held)
        self.file(held).write_once()
        with open(os.path.join(self.path, state.STATE_NAME), "rb") as handle:
            raw = handle.read()
        text = raw.decode("utf-8")
        self.assertNotIn(REAL_TOKEN, text, "a held value is never written")
        self.assertIn(STAND_IN, text, "its stand-in is, so the value is read again after a restart")
        text = text.replace(STAND_IN, "")
        for name, value in values.items():
            self.assertNotIn(value, text, f"the {name} itself is never written")
        # No field named token (a held credential's field name, "token", is a value: no key).
        for secret in (MINTED, "SECRET-SOUNDING WORDS", "ghs_", "sk-ant-", "token\":"):
            self.assertNotIn(secret, text, secret)
        data = json.loads(raw)
        self.assertEqual(set(data), {"version", "stores"})
        keys = [key for name in ("media", "sessions", "egress") for key in data["stores"][name]] + list(data["stores"]["tickets"]["tickets"])
        self.assertTrue(keys and all(len(key) == 64 and set(key) <= set("0123456789abcdef") for key in keys), "grants and tickets only by their hashes")
        allowed = {"business", "account", "run_id", "run_attempt", "workflow", "purpose", "expires_at", "session_anchor", "repository", "issue", "objects",
                   "anchor", "kind", "asks", "reports", "sends", "acts", "acts_used", "reads", "google",  # google: the Google accounts' names
                   "transcript_lines", "transcript_bytes", "replies", "events",  # events: key -> [route, sha256 of the body, when built]
                   "family", "consults",  # the writer's model family and how many it consulted (consult.py): a word and a count
                   "standins",  # how often it asked the stand-in check (consult.py): a count
                   "record_reads",  # and of its issues, pull requests and ledgers (recordreads.py): a count
                   "run_reads",  # how many reads of the company's runs a session grant made (runreads.py): a count
                   "used",  # whether a session grant was used beyond the seat's routes (seat_sso.py): a flag
                   "room",  # the lab forge's repository a session grant's run is a run of (labreads.py): a repository's name
                   "run_purpose",  # what the run is for (labreads.py): a word of the broker's own list
                   "paints",  # the painter's job ids a media grant queued, and when: no secret
                   "renders",  # the GPU render job's job ids a media grant queued, and when: no secret
                   "workspace",  # the ticket's workspace: a hash of its session anchor
                   "home", "forge_names", "forge_ended",  # where its repository lived, its forge tokens by name, and that it ended (egress.py)
                   "held"}  # an egress grant's held credentials: [field, host, stand-in], never the value (egress.py)
        for name in ("media", "sessions", "egress"):
            for entry in data["stores"][name].values():
                self.assertLessEqual(set(entry), allowed, name)
        for entry in data["stores"]["tickets"]["tickets"].values():
            self.assertLessEqual(set(entry), allowed)
        for entry in data["stores"]["sessions"].values():
            for key, held in entry["events"].items():
                self.assertEqual((len(held), held[0], len(held[1]), type(held[2])), (3, "report", 64, float), key)
        self.assertEqual(os.stat(os.path.join(self.path, state.STATE_NAME)).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o700)

    def restarted(self, held, at=NOW + 60):
        """A new broker's stores over the same state directory."""
        self.file(held).write_once()
        os.close(self.files.pop()._lock_handle)
        again = stores()
        made = state.StateFile(self.path, again, clock=lambda: at)
        self.assertTrue(made.acquire())
        made.load()
        os.close(made._lock_handle)
        return again

    def test_a_ticket_minted_before_a_restart_redeems_once_after_it(self):
        held = stores()
        values = fill(held)
        again = self.restarted(held)
        ticket, why = again["tickets"].redeem(values["ticket"], NOW + 60)
        self.assertEqual((why, ticket.run_id, ticket.purpose), (None, "46371924577", "author"))
        self.assertEqual(again["tickets"].redeem(values["ticket"], NOW + 61), (None, "unknown_or_used_ticket"), "still single-use")
        # And another restart after that redeem does not bring it back.
        third = self.restarted(again, NOW + 120)
        self.assertEqual(third["tickets"].redeem(values["ticket"], NOW + 121), (None, "unknown_or_used_ticket"))

    def test_a_session_grant_keeps_its_limits_and_expiry_across_a_restart(self):
        held = stores()
        session = held["sessions"].issue("bromigos", "46371924577", "1", "github:1475073738#5", NOW + 3600, NOW)
        grant = held["sessions"].find(session, NOW)
        for n in range(broker.MAX_SESSION_ASKS - 1):
            self.assertIsNotNone(held["sessions"].event_for(grant, "ask", f"a{n}", f"{n:064x}", lambda at: {"at": at}, NOW)[0])
        grant.transcript_lines, grant.transcript_bytes, grant.replies = broker.MAX_TRANSCRIPT_LINES, 10, broker.MAX_SESSION_REPLIES
        again = self.restarted(held)
        grant = again["sessions"].find(session, NOW + 60)
        # One ask left, as before the restart; then the limit.
        self.assertIsNotNone(again["sessions"].event_for(grant, "ask", "last", "e" * 64, lambda at: {"at": at}, NOW + 60)[0])
        self.assertEqual(again["sessions"].event_for(grant, "ask", "over", "f" * 64, lambda at: {"at": at}, NOW + 60), (None, "ask_limit"))
        self.assertEqual((grant.transcript_lines, grant.replies), (broker.MAX_TRANSCRIPT_LINES, broker.MAX_SESSION_REPLIES), "spent, as before the restart")
        # And it ends when it ended.
        self.assertIsNone(again["sessions"].find(session, NOW + 3600))

    def test_a_retry_after_a_restart_sends_the_same_event_and_counts_nothing_again(self):
        held = stores()
        session = held["sessions"].issue("bromigos", "46371924577", "1", "github:1475073738#5", NOW + 3600, NOW)
        grant = held["sessions"].find(session, NOW)

        def build(at):
            return {"type": "ghost.report", "occurred_at": broker._utc(at), "payload": {"text": "the retry's own words"}}

        first, _ = held["sessions"].event_for(grant, "report", "k1", "a" * 64, build, NOW)
        held["sessions"].event_for(grant, "ticket_text", "t1", "b" * 64, build, NOW)
        again = self.restarted(held, NOW + 90)
        grant = again["sessions"].find(session, NOW + 90)
        retried, why = again["sessions"].event_for(grant, "report", "k1", "a" * 64, build, NOW + 90)
        self.assertEqual((retried, why), (first, None), "built again at the first moment: the store answers duplicate")
        self.assertEqual(grant.reports, 1, "counted once")
        # Another body under the same key is still a conflict.
        self.assertEqual(again["sessions"].event_for(grant, "report", "k1", "c" * 64, build, NOW + 90), (None, "key_used_for_other_content"))
        # The ticket's text is given once, across the restart too.
        self.assertEqual(again["sessions"].event_for(grant, "ticket_text", "t2", "d" * 64, build, NOW + 90), (None, "ticket_text_once"))
        self.assertIsNotNone(again["sessions"].event_for(grant, "ticket_text", "t1", "b" * 64, build, NOW + 90)[0], "its own retry still goes")

    def test_shutdown_answers_what_is_in_flight_before_the_last_write(self):
        order = []

        class Listener:
            def __init__(self, name):
                self.name = name

            def shutdown(self):
                order.append(("shutdown", self.name))

            def server_close(self):
                order.append(("close", self.name))

            def drain(self, timeout):
                order.append(("drain", self.name))
                return True

        class Last:
            def flush(self, timeout):
                order.append(("flush", timeout))
                return True

        broker.stop_serving([Listener("main"), Listener("media")], Last())
        self.assertEqual(order, [("shutdown", "main"), ("shutdown", "media"), ("close", "main"), ("close", "media"), ("drain", "main"), ("drain", "media"),
                                 ("flush", 2.0)])
        # With a real listener: a request in flight when shutdown begins is answered, then the file written.
        held = stores()
        made = self.file(held)
        entered, release = threading.Event(), threading.Event()

        class Slow:
            def handle(self, *args, **kwargs):
                entered.set()
                release.wait(5)
                value, _ = held["tickets"].issue("jti-late", NOW + 900, (7, "8", "1", "author"), NOW + 7200,
                                                 broker.Ticket("bromigos", 1, "8", "1", "w", "author", NOW + 600), NOW)
                return 200, {"ticket": value}

        server = broker.Server(("127.0.0.1", 0), Slow())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        import urllib.request
        answers = []
        caller = threading.Thread(target=lambda: answers.append(urllib.request.urlopen(
            urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/v1/ticket", data=b"{}", method="POST"), timeout=5).read()))
        caller.start()
        self.assertTrue(entered.wait(5))
        threading.Timer(0.2, release.set).start()
        broker.stop_serving([server], made, drain_seconds=3.0)
        caller.join(5)
        self.assertTrue(answers, "the request in flight was answered")
        with open(os.path.join(self.path, state.STATE_NAME), "rb") as handle:
            written = json.loads(handle.read())
        self.assertIn("jti-late", written["stores"]["tickets"]["tokens"], "the ticket it made is in the last write")

    def test_a_stopping_broker_refuses_new_requests_clearly(self):
        """ticket 401: from the moment the broker begins stopping, a new
        request is answered 503 `restarting` (with Retry-After and a log
        line), never a 200 with nothing in it or a dropped connection."""
        import urllib.error
        import urllib.request
        lines, handled = [], []

        class App:
            def log(self, **fields):
                lines.append(fields)

            def handle(self, *args, **kwargs):
                handled.append(args[1])
                return 200, {"schema": 1, "results": {}}

        server = broker.Server(("127.0.0.1", 0), App())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/v1/admin/read?x=1"

        def call():
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=b"{}", method="POST"), timeout=5) as response:
                    return response.status, json.loads(response.read()), response.headers
            except urllib.error.HTTPError as error:
                with error:
                    return error.code, json.loads(error.read()), error.headers
        self.assertEqual(call()[0], 200)
        slept = threading.Event()
        stopping = threading.Thread(target=broker.stop_serving, args=([server], None),
                                    kwargs={"refuse_seconds": 1.0, "sleep": lambda seconds: (slept.set(), time.sleep(seconds))})
        stopping.start()
        self.assertTrue(slept.wait(5))
        status, body, headers = call()
        self.assertEqual((status, body, headers.get("Retry-After")), (503, {"error": "restarting", "reason": "restarting"}, "5"))
        self.assertEqual(handled, ["/v1/admin/read?x=1"], "the refused request never reached the routes")
        refused = [line for line in lines if line.get("reason") == "restarting"]
        self.assertEqual([(line["event"], line["route"], line["method"]) for line in refused], [("refused", "/v1/admin/read", "POST")],
                         "one log line, by its path alone")
        stopping.join(10)
        self.assertFalse(stopping.is_alive())

    def test_one_writer(self):
        first = self.file(stores())
        self.assertIsNotNone(first)
        self.assertFalse(state.StateFile(self.path, stores()).acquire(), "a second broker on the same file serves from memory alone")

    def test_a_stalled_disk_never_holds_up_serving(self):
        held = stores()
        fill(held)
        made = self.file(held)
        gate = threading.Event()
        real = os.fsync

        def stalled(descriptor):
            gate.wait(5)
            return real(descriptor)

        with mock.patch.object(state.os, "fsync", stalled):
            writer = threading.Thread(target=made.write_once)
            writer.start()
            time.sleep(0.1)
            began = time.monotonic()
            # Serving goes on while the write hangs: a new ticket and a lookup.
            ticket = broker.Ticket("bromigos", 1, "2", "1", "w", "author", NOW + 600)
            value, why = held["tickets"].issue("jti-xyz", NOW + 900, (1, "2", "1", "author"), NOW + 7200, ticket, NOW)
            self.assertIsNone(why)
            self.assertIsNotNone(held["tickets"].redeem(value, NOW)[0])
            self.assertLess(time.monotonic() - began, 0.5)
            # And shutdown does not wait for it either.
            began = time.monotonic()
            self.assertFalse(made.flush(timeout=0.3))
            self.assertLess(time.monotonic() - began, 1.0)
            gate.set()
            writer.join(5)
            # The flush's own last write goes on after the stall: wait for it,
            # so the directory is not removed under it.
            for thread in [t for t in threading.enumerate() if t.name == "state-flush"]:
                thread.join(5)

    def test_a_file_that_cannot_be_read_starts_empty(self):
        os.makedirs(self.path, mode=0o700)
        for raw in (b"not json", b'{"version": 99, "stores": {}}', b'{"version": 1, "stores": {"egress": {"zz": {"expires_at": 1}}}}'):
            with open(os.path.join(self.path, state.STATE_NAME), "wb") as handle:
                handle.write(raw)
            held = stores()
            state.StateFile(self.path, held, clock=lambda: NOW).load()
            self.assertEqual(held["egress"].snapshot(NOW), {})

    def test_only_a_change_is_written(self):
        held = stores()
        made = self.file(held)
        self.assertTrue(made.write_once())
        self.assertFalse(made.write_once())
        fill(held)
        self.assertTrue(made.write_once())



class SeatFilesKept(unittest.TestCase):
    def test_what_the_seat_filed_is_in_the_brokers_own_state_file(self):
        """broker.py `state_file` names it: without that a restart would give the day's limit back."""
        import seatwrites
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state")
            found = []
            for _start in range(2):
                files = seatwrites.SeatFiles(clock=lambda: NOW)
                with mock.patch.object(broker, "StateFile", lambda directory, stores, **more: stores):
                    stores_kept = broker.state_file(mock.MagicMock(seat_files=files), path)
                made = state.StateFile(path, {"seat_files": stores_kept["seat_files"]}, clock=lambda: NOW)
                self.assertTrue(made.acquire())
                made.load()
                found.append(len(files.filed.get("bromigos", [])))
                files.take("bromigos", "a" * 32, "ACME", "One")
                made.write_once()
                os.close(made._lock_handle)
        self.assertEqual(found, [0, 1])


if __name__ == "__main__":
    unittest.main()
