"""A signed-in computer's ghost sessions in the store's own-sessions index
(control#7144, ticket 1574, as VECTOR narrowed it on 2026-12-28): the
authenticated `own/append` route takes a `ghost:<machine>/<uuid>` anchor of
kind interactive, refuses malformed keys, keeps each session to the account
that opened it, and lists its id and state with no title and no transcript.

Everything goes through the real HTTP handler and a real Postgres
(SESSIONS_TEST_DSN), as the ghost client will call it; nothing is stubbed but
the token signer the other store tests share (test_sessions.KEYS). The rules
these tests read are the store's own: `sessionids.ANCHOR_RE`, the device
profile's checks in `sessions.check_event`, `Store.own_append`'s
`anchor_not_yours`, and the session list's `ghost:` rule (control#5855).
docs/sessions.md, "Your own sessions"."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from test_requests import ANSWER, tenant_of  # noqa: E402
from test_sessions import COFOUNDER, MEMBER, OUTSIDER, OWNER, STRANGER, VIEWER  # noqa: E402
from test_slice2b import MACHINE, SEND, TENANT, Slice2bCase, device_event, register_event, uuid_of  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402


def ghost_registered(n, pane=None):
    """ghost's own registration: the engine and the endpoint's adapter `ghost`, its own id as the pane."""
    event = register_event(n, pane or f"ses_01hzghost{n}", engine="ghost")
    event["payload"]["endpoint"]["adapter"] = "ghost"
    return event


def ghost_state(n, key_word, lane, **more):
    return device_event("state.changed", n, key_word, {"lane": lane}, engine="ghost", **more)


class GhostOwnIndexTest(Slice2bCase):
    def receipt(self, events, sub=MEMBER, **kw):
        status, answer = self.own(events, sub=sub, **kw)
        self.assertEqual(status, 200, answer)
        (receipt,) = answer["receipts"]
        return receipt

    def listed(self, sub, query="?kind=interactive"):
        status, answer = self.call("GET", f"/v1/t/bromigos/sessions{query}", sub=sub)
        self.assertEqual(status, 200, answer)
        return {row["session_id"]: row for row in answer["sessions"]}

    def test_a_valid_ghost_anchor_is_listed_with_its_id_and_state_and_no_title(self):
        n = 7100
        anchor = f"ghost:{MACHINE}/{uuid_of(n)}"
        status, answer = self.own([ghost_registered(n), ghost_state(n, "s1", "working")], sub=MEMBER, scopes=SEND)
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended", "appended"], answer)
        session_id = answer["receipts"][0]["session_id"]
        self.assertEqual(session_id, ids.session_id(TENANT, anchor), "the id is the anchor's, the same on every computer")
        session = self.store.session(tenant_of(self.config), session_id)
        self.assertEqual((session["kind"], session["anchor"]), ("interactive", anchor))

        row = self.listed(MEMBER)[session_id]
        self.assertEqual((row["kind"], row["engine"], row["snapshot"]["lane"]), ("interactive", "ghost", "working"))
        self.assertEqual((row["snapshot"]["phrase"], row["snapshot"]["plain"]), (None, None), "no words of the session")
        # No title came from the computer: the list shows the store's own label, named by the short id (CR-132), never an id.
        self.assertIn(row["short_id"], row["title"])
        self.assertNotIn(session_id, row["title"])
        # The state moves with the next event; still no words of the session.
        self.assertEqual(self.receipt([ghost_state(n, "s2", "done")])["status"], "appended")
        self.assertEqual(self.listed(MEMBER)[session_id]["snapshot"]["lane"], "done")
        # No transcript was ever sent: the session has none, and the list did not need one.
        status, page = self.call("GET", f"/v1/t/bromigos/sessions/{session_id}/transcript", sub=MEMBER)
        self.assertEqual(status, 200, page)
        self.assertEqual(page["lines"], [])

    def test_with_share_titles_its_words_are_kept(self):
        n = 7101
        self.assertEqual(self.receipt([ghost_registered(n)])["status"], "appended")
        shared = self.receipt([ghost_state(n, "s1", "working", share_titles=True, title="Fix the footer links")])
        self.assertEqual(shared["status"], "appended", shared)
        self.assertEqual(self.listed(MEMBER)[shared["session_id"]]["title"], "Fix the footer links")

    def test_malformed_ghost_keys_are_refused(self):
        n = 7110
        self.assertEqual(self.receipt([ghost_registered(n)])["status"], "appended")

        def refused(event):
            receipt = self.receipt([event])
            self.assertEqual(receipt["status"], "refused", (event, receipt))
            return receipt["reason"]

        # ghost's own session id where the uuid belongs, and a machine name the anchor does not allow.
        for bad_anchor in (f"ghost:{MACHINE}/ses_01hzghost", f"ghost:Not A Machine/{uuid_of(n)}", f"ghost:{MACHINE}/{uuid_of(n)}/extra",
                           f"ghost:/{uuid_of(n)}", f"ghosts:{MACHINE}/{uuid_of(n)}"):
            event = ghost_state(n, "a1", "working")
            event["session"]["anchor"] = bad_anchor
            self.assertEqual(refused(event), "anchor_not_valid", bad_anchor)
        # Only kind interactive for a computer's anchor.
        event = ghost_state(n, "a2", "working")
        event["session"]["kind"] = "work"
        self.assertEqual(refused(event), "session_kind_not_for_this_writer")
        # A key that names another session, or the same session under another engine.
        event = ghost_state(n, "a3", "working")
        event["source"]["key"] = f"ghost/{MACHINE}/{uuid_of(n + 1)}/a3"
        self.assertEqual(refused(event), "device_key_names_another_session")
        event = ghost_state(n, "a4", "working")
        event["source"]["key"] = f"claude/{MACHINE}/{uuid_of(n)}/a4"
        self.assertEqual(refused(event), "device_key_names_another_session")
        # The session's words without share_titles.
        self.assertEqual(refused(device_event("state.changed", n, "a5", {"lane": "done", "phrase": "Refactor the billing code"}, engine="ghost")),
                         "task_text_needs_share_titles")
        self.assertEqual(refused(ghost_state(n, "a6", "working", title="Refactor billing")), "task_text_needs_share_titles")
        # The registration's own engine session must be the anchor's uuid.
        bad = ghost_registered(n + 2)
        bad["payload"]["engine_session"] = uuid_of(n + 3)
        self.assertEqual(refused(bad), "engine_session_not_the_anchors")
        # A body that is not the index's shape is refused whole.
        status, answer = self.call("POST", "/v1/t/bromigos/own/append", {"schema": 1, "events": "not a list"}, sub=MEMBER)
        self.assertEqual(status, 400, answer)

    def test_account_isolation(self):
        n = 7120
        status, answer = self.own([ghost_registered(n), ghost_state(n, "s1", "working")], sub=MEMBER)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended", "appended"], answer)
        session_id = answer["receipts"][0]["session_id"]
        # Another account of the same company may not write to the anchor, not even an owner.
        for sub in (OWNER, COFOUNDER):
            theirs = self.receipt([ghost_state(n, f"x-{sub}", "done")], sub=sub)
            self.assertEqual((theirs["status"], theirs["reason"]), ("refused", "anchor_not_yours"), sub)
        self.assertEqual(self.listed(MEMBER)[session_id]["snapshot"]["lane"], "working", "the refused events changed nothing")
        # Only its own account lists it.
        self.assertIn(session_id, self.listed(MEMBER))
        for sub in (OWNER, COFOUNDER, VIEWER):
            self.assertNotIn(session_id, self.listed(sub), sub)
            self.assertNotIn(session_id, self.listed(sub, f"?ids={session_id}"), sub)
        # Nobody without the right to send writes at all: a viewer, a stranger, an outsider, another company,
        # and a member's token without ghosts:send.
        event = ghost_state(n, "y1", "working")
        self.assertEqual(self.own([event], sub=VIEWER)[0], 403)
        # Someone not in the company is not told it exists (the same 404 DeviceWriterTest reads).
        self.assertEqual(self.own([event], sub=STRANGER)[0], 404)
        self.assertEqual(self.own([event], sub=OUTSIDER)[0], 404)
        self.assertEqual(self.own([event], sub=MEMBER, tenant="example-co")[0], 404)
        status, answer = self.own([event], sub=MEMBER, scopes=ANSWER)
        self.assertEqual((status, answer["error"]["code"]), (403, "scope_missing"), answer)


if __name__ == "__main__":
    unittest.main()
