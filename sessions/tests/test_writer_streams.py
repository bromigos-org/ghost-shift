"""The writers' port's change streams (docs/sessions.md, "Change streams"):
a writer's new stream always ends the one it has for the same company, so a
lab service that restarts (the broker's pod rolls) gets its streams back at
once instead of waiting minutes for the dead pod's to time out, and the dead
one takes no other writer's place. Of two pods of one writer the newer keeps
it. Another writer is still refused at the cap, and nobody but the same
writer, as its token names it, ends a stream. No database: the store and its
notifier are stand-ins."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from test_sessions import TOKEN_FILES, config  # noqa: E402


class QuietStore:
    """A company with nothing new: every page is empty."""

    def live_head(self, tenant):
        return 0

    def live_page(self, tenant, cursor, kinds, session_id):
        return [], cursor


class Notifier:
    ANY = S.Notifier.ANY

    def __init__(self):
        self.watching = 0

    def subscribe(self, tenant_id, session_id, channel, flag):
        self.watching += 1

    def unsubscribe(self, tenant_id, session_id, flag):
        self.watching -= 1


def messages(stream, until):
    """Reads the stream's messages until one has `event: <until>`, or it ends."""
    out = []
    for chunk in stream.chunks:
        out.append(chunk.decode())
        if f"event: {until}\n" in out[-1]:
            break
    return out


class WriterStreamsTest(unittest.TestCase):
    def setUp(self):
        self.heartbeat, S.HEARTBEAT_SECONDS = S.HEARTBEAT_SECONDS, 0.2
        self.dir = tempfile.TemporaryDirectory()
        self.tokens = {}
        for name in TOKEN_FILES:
            self.tokens[name] = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
            with open(os.path.join(self.dir.name, name), "w") as handle:
                handle.write(self.tokens[name] + "\n")
        self.logs = []
        self.notifier = Notifier()
        self.port = S.WriterPort(QuietStore(), config(self.dir.name), log=lambda **f: self.logs.append(f), notifier=self.notifier,
                                 streams=S.WriterStreams(2))
        self.opened = []
        self.now = 1000.0
        self.port.streams.monotonic = lambda: self.now

    def tearDown(self):
        for stream in self.opened:
            stream.close()
        S.HEARTBEAT_SECONDS = self.heartbeat
        self.dir.cleanup()

    def open(self, writer, tenant=None, remote="192.0.2.9"):
        headers = {"authorization": f"Bearer {self.tokens[writer]}"}
        if tenant:
            headers["session-tenant"] = tenant
        answer = self.port.handle("GET", "/v1/changes/stream", headers, remote)
        if isinstance(answer, S.Stream):
            self.opened.append(answer)
            self.assertIn("event: ready\n", "".join(messages(answer, "ready")))
        return answer

    def held(self):
        return [(slot.writer, slot.tenant) for slot in self.port.streams.held]

    def test_a_second_stream_from_the_same_writer_replaces_the_first(self):
        first = self.open("writer_broker", "bromigos")
        other = self.open("writer_broker", "example-co")
        self.assertEqual(self.held(), [("broker", "bromigos"), ("broker", "example-co")])
        # The pod restarted: its new stream for the same company, every place held.
        second = self.open("writer_broker", "bromigos")
        self.assertIsInstance(second, S.Stream)
        self.assertEqual(self.held(), [("broker", "example-co"), ("broker", "bromigos")])
        # The first is closed: an `end` that says why, then nothing.
        rest = "".join(messages(first, "end"))
        self.assertIn('event: end\ndata: {"schema":1,"reason":"replaced"}', rest)
        self.assertEqual(list(first.chunks), [])
        # Its handler closes it as ever; the place it gave away stays the new stream's.
        first.close()
        self.assertEqual(self.held(), [("broker", "example-co"), ("broker", "bromigos")])
        # The other company's stream was not touched: it still keeps alive.
        self.assertIn(": keep-alive", next(other.chunks).decode())

    def test_without_one_for_that_company_the_writers_oldest_goes(self):
        self.open("writer_broker", "example-co")
        self.open("writer_lead_bromigos")
        third = self.open("writer_broker", "bromigos")
        self.assertIsInstance(third, S.Stream)
        self.assertEqual(self.held(), [("lead-bromigos", "bromigos"), ("broker", "bromigos")])

    def test_another_writer_is_still_refused_at_the_cap(self):
        self.open("writer_broker", "bromigos")
        self.open("writer_broker", "example-co")
        answer = self.open("writer_lead_bromigos")
        self.assertEqual(answer[0], 503)
        answer = self.open("writer_broker_one", "bromigos")
        self.assertEqual(answer[0], 503)
        self.assertEqual(self.held(), [("broker", "bromigos"), ("broker", "example-co")])
        refused = [f for f in self.logs if f.get("decision") == "refused"]
        self.assertEqual([(f["reason"], f["writer"]) for f in refused], [("too_many_streams", "lead-bromigos"), ("too_many_streams", "broker-one")])

    def test_one_for_a_writer_and_a_company_with_places_free(self):
        for n in range(5):
            self.assertIsInstance(self.open("writer_broker", "bromigos", f"192.0.2.{n}"), S.Stream)
            self.assertEqual(self.held(), [("broker", "bromigos")])
        for stream in self.opened[:-1]:
            self.assertIn('"reason":"replaced"', "".join(messages(stream, "end")))
        self.assertIn(": keep-alive", next(self.opened[-1].chunks).decode())

    def test_two_leads_restart_and_each_has_its_place(self):
        """25 December 2026, 22:52 PT, all places held: one lead's old stream closed at once, the other's stayed as a dead
        socket. The other came back first, took the free place beside its own dead one, and the first was refused for an hour."""
        gone = self.open("writer_lead_bromigos", remote="192.0.2.1")
        self.open("writer_broker", "bromigos", "192.0.2.2")         # its pod dies, and nobody closes it
        gone.close()
        self.assertIsInstance(self.open("writer_broker", "bromigos", "192.0.2.12"), S.Stream)
        self.assertIsInstance(self.open("writer_lead_bromigos", remote="192.0.2.11"), S.Stream)
        self.assertEqual(self.held(), [("broker", "bromigos"), ("lead-bromigos", "bromigos")])
        self.assertEqual([f for f in self.logs if f["decision"] == "refused"], [])

    def test_an_older_pod_does_not_take_the_place_back(self):
        old, new = "192.0.2.1", "192.0.2.2"
        self.open("writer_broker", "bromigos", old)
        newer = self.open("writer_broker", "bromigos", new)
        # Told `replaced`, the older pod asks again at once, and goes on asking for longer than the time it is kept out.
        for _ in range(5):
            self.assertEqual(self.open("writer_broker", "bromigos", old)[0], 503)
            self.assertEqual((self.logs[-1]["decision"], self.logs[-1]["reason"]), ("refused", "newer_stream"))
            self.now += S.LIVE_REPLACED_SECONDS - 1
        self.assertIn(": keep-alive", next(newer.chunks).decode())
        # Its other company's stream is not in question, nor is the newer pod's own next stream.
        self.assertIsInstance(self.open("writer_broker", "example-co", old), S.Stream)
        self.assertIsInstance(self.open("writer_broker", "bromigos", new), S.Stream)
        self.assertEqual(self.held(), [("broker", "example-co"), ("broker", "bromigos")])

    def test_an_address_used_again_later_is_a_new_pod(self):
        self.open("writer_broker", "bromigos", "192.0.2.1")
        self.open("writer_broker", "bromigos", "192.0.2.2")
        self.now += S.LIVE_REPLACED_SECONDS + 1
        self.assertIsInstance(self.open("writer_broker", "bromigos", "192.0.2.1"), S.Stream)
        self.assertEqual(self.held(), [("broker", "bromigos")])

    def test_with_the_newer_stream_gone_the_older_pod_may_follow(self):
        self.open("writer_broker", "bromigos", "192.0.2.1")
        self.open("writer_broker", "bromigos", "192.0.2.2").close()
        self.assertIsInstance(self.open("writer_broker", "bromigos", "192.0.2.1"), S.Stream)
        # The newer one comes back (each stream ends after an hour): it was never the one put away.
        self.assertIsInstance(self.open("writer_broker", "bromigos", "192.0.2.2"), S.Stream)
        self.assertEqual(self.open("writer_broker", "bromigos", "192.0.2.1")[0], 503)

    def test_nobody_ends_another_writers_stream(self):
        """The writer is the token's, whatever the request says: from the same address, for the same company."""
        broker = self.open("writer_broker", "bromigos")
        self.assertIsInstance(self.open("writer_lead_bromigos"), S.Stream)
        self.assertEqual(self.held(), [("broker", "bromigos"), ("lead-bromigos", "bromigos")])
        answer = self.port.handle("GET", "/v1/changes/stream", {"authorization": "Bearer " + "x" * 43, "session-tenant": "bromigos"}, "192.0.2.9")
        self.assertIn(answer[0], (401, 403))
        self.assertIn(": keep-alive", next(broker.chunks).decode())
        self.assertEqual(len(self.held()), 2)

    def test_there_are_places_over(self):
        """Eight are in use: a broker and a lead for each of four companies."""
        self.assertGreater(S.LIVE_WRITER_STREAMS, 8)
        self.assertLess(S.LIVE_WRITER_STREAMS, S.WRITER_LIMITS["max_connections"] // 4)

    def test_kept_out_for_longer_than_anyone_waits_between_two_tries(self):
        root = os.path.dirname(os.path.dirname(HERE))
        for name in ("lead/storewake.py", "broker/bell.py"):
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                waits = re.search(r"^WAITS = \(([0-9, ]+)\)", handle.read(), re.M)
            self.assertLess(max(map(int, waits[1].split(","))), S.LIVE_REPLACED_SECONDS, name)

    def test_the_log_line(self):
        self.open("writer_broker", "bromigos")
        self.open("writer_broker", "example-co")
        self.logs.clear()
        self.open("writer_broker", "bromigos")
        self.assertEqual(self.logs[0], {"event": "stream", "decision": "replaced", "reason": "same_writer", "writer": "broker", "tenant": "bromigos",
                                        "remote": "192.0.2.9"})
        self.assertEqual(self.logs[1]["decision"], "streaming")
        self.assertNotIn(self.tokens["writer_broker"], json.dumps(self.logs))

    def test_a_closed_stream_gives_its_place_back(self):
        first = self.open("writer_broker", "bromigos")
        self.open("writer_broker", "example-co")
        first.close()
        self.assertIsInstance(self.open("writer_lead_bromigos"), S.Stream)
        self.assertEqual(self.held(), [("broker", "example-co"), ("lead-bromigos", "bromigos")])

    def test_replaced_before_its_stream_was_made(self):
        """A slot replaced between being taken and its stream attached: the
        stream stops as soon as it is attached."""
        streams = S.WriterStreams(1)
        slot, _ = streams.take("broker", "bromigos")
        newer, old = streams.take("broker", "bromigos")
        self.assertIs(old, slot)
        stopped = []
        slot.attach(stopped.append)
        self.assertEqual(stopped, ["replaced"])
        slot.release()
        self.assertEqual(streams.held, [newer])


if __name__ == "__main__":
    unittest.main()
