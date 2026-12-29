"""The founder's brief (docs/sessions.md, "The founder's brief"):
the lead posts a morning brief through the writers' port, the store keeps it
for the one owner the company designates (`brief_to`), and only that person
reads it, with its counts and its run and Page links as posted, in their own
signed-in inbox. Every other user, the other owner too, finds nothing of it.

The configuration tests need no database; the rest need a Postgres
(SESSIONS_TEST_DSN), like the other database tests, and run against the real
store: its migrations, its row-level security, its writers' and people's
ports. Nothing here stands in for the store. With SESSIONS_REQUIRE_DB=1 and
no database, this file fails instead of skipping them, as CI's sessions
workflow requires."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_overview as TO  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import COFOUNDER, DSN, KEYS, MEMBER, OUTSIDER, OWNER, REQUIRE_DB, VIEWER  # noqa: E402
from test_vector_delegation import HOST, VECTOR_KEY, delegated_token  # noqa: E402

SEAT = "uid-vector-seat-0009"   # VECTOR's account, a member of bromigos with its seat
READ = ("openid", "lab:read")
SEND = ("openid", "lab:read", "ghosts:send", "ghosts:answer")
RUN = "https://github.com/example-org/control/actions/runs/12345678901"


def key(n: int) -> str:
    return f"{n:032x}"


def source(token_dir: str, brief_to: str | None = OWNER) -> dict:
    cfg = TO._config_source(token_dir)
    cfg["tenants"]["bromigos"]["members"].append({"sub": SEAT, "role": "member", "seat": "vector"})
    if brief_to is not None:
        cfg["tenants"]["bromigos"]["brief_to"] = brief_to
    return cfg


def brief_config(token_dir: str) -> S.Config:
    """The tests' configuration: bromigos's brief is for OWNER; COFOUNDER is
    an owner too, and must never read it."""
    return S.parse_config(json.dumps(source(token_dir)))


def brief(n: int, day: str = "2026-12-15", page_id: str | None = None, **more) -> dict:
    links = [{"kind": "run", "label": "Last night's tick", "url": RUN}]
    if page_id:
        links.append({"kind": "page", "label": "Overnight", "page_id": page_id})
    body = {"schema": 1, "key": key(n), "day": day, "title": "Good morning",
            "counts": [{"label": "merged", "value": 7}, {"label": "needs you", "value": 2}, {"label": "stuck", "value": 0}],
            "links": links, "lines": ["Two questions wait on you."]}
    body.update(more)
    return body


class ConfigTest(unittest.TestCase):
    """`brief_to` names one owner of its own company, or nothing."""

    def test_config_brief_to_is_one_of_its_owners(self):
        self.assertEqual(S.parse_config(json.dumps(source("/tokens"))).tenants["bromigos"].brief_to, OWNER)
        self.assertEqual(S.parse_config(json.dumps(source("/tokens", None))).tenants["bromigos"].brief_to, "")
        for who in (MEMBER, VIEWER, SEAT, OUTSIDER, "uid-nobody-0099", 7, ["x"]):
            with self.subTest(who=who), self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps(source("/tokens", who)))

    def test_config_check_brief_shapes(self):
        self.assertIsNotNone(S.check_brief(brief(1, page_id="pg_" + "a" * 26)))
        bad = [
            brief(1, counts=[]),                                                   # a brief opens with counts
            brief(1, counts=[{"label": "merged", "value": -1}]),
            brief(1, counts=[{"label": "merged", "value": True}]),
            brief(1, counts=[{"label": "", "value": 1}]),
            brief(1, links=[{"kind": "run", "label": "x", "url": "https://example.org/actions/runs/1"}]),
            brief(1, links=[{"kind": "run", "label": "x", "url": "http://github.com/a/b/actions/runs/1"}]),
            brief(1, links=[{"kind": "page", "label": "x", "page_id": "pg_short"}]),
            brief(1, links=[{"kind": "page", "label": "x", "url": RUN}]),
            brief(1, links=[{"kind": "mail", "label": "x", "url": RUN}]),
            brief(1, day="2026-02-30"),
            brief(1, key="not-a-key"),
            brief(1, title=""),
            brief(1, title="x" * 121),
            brief(1, lines=["x" * 401]),
            brief(1, schema=2),
            brief(1, recipient=MEMBER),                                            # the store, never the lead, says who reads it
        ]
        for n, body in enumerate(bad):
            with self.subTest(n=n):
                self.assertIsNone(S.check_brief(body))
        no_links = brief(1)
        no_links["links"] = []
        self.assertIsNotNone(S.check_brief(no_links), "counts alone are a brief")


    def test_config_run_links_with_dot_segments_refused(self):
        """GitHub has no owner or repository named "." or ".." (a login is
        letters, digits and single inner hyphens), so such a link names no run."""
        for url in ("https://github.com/../agents/actions/runs/1", "https://github.com/./agents/actions/runs/1",
                    "https://github.com/bromigos-org/../actions/runs/1", "https://github.com/bromigos-org/./actions/runs/1",
                    "https://github.com/-bromigos/agents/actions/runs/1", "https://github.com/bromigos--org/agents/actions/runs/1",
                    "https://github.com/example-org/control/actions/runs/0"):
            with self.subTest(url=url):
                self.assertIsNone(S.check_brief(brief(1, links=[{"kind": "run", "label": "x", "url": url}])))
        for url in (RUN, "https://github.com/bromigos-org/.github/actions/runs/7/job/9", "https://github.com/a/b.c/actions/runs/7/attempts/2"):
            with self.subTest(url=url):
                self.assertIsNotNone(S.check_brief(brief(1, links=[{"kind": "run", "label": "x", "url": url}])))

    def test_config_run_link_owner_at_most_39_characters(self):
        """GitHub's login limit is 39 characters, hyphens counted (the sign-up
        form and the users API refuse a 40th), so a 40-character owner names no run."""
        def link(owner):
            return brief(1, links=[{"kind": "run", "label": "x", "url": f"https://github.com/{owner}/agents/actions/runs/1"}])
        for owner in ("a" * 39, "a-" * 19 + "a", "a" * 37 + "-a"):
            with self.subTest(owner=owner, length=len(owner)):
                self.assertEqual(len(owner), 39)
                self.assertIsNotNone(S.check_brief(link(owner)))
        for owner in ("a" * 40, "a-" * 19 + "ab", "a-" * 38 + "a"):
            with self.subTest(owner=owner, length=len(owner)):
                self.assertGreater(len(owner), 39)
                self.assertIsNone(S.check_brief(link(owner)))


class BriefCase(T.DatabaseCase):
    config_of = staticmethod(brief_config)

    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = cls.config_of
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]

    def lead(self, body, writer="writer_lead_bromigos", tenant=None):
        headers = {"authorization": f"Bearer {self.tokens[writer]}"}
        if tenant is not None:
            headers["session-tenant"] = tenant
        answer = self.writer.handle("POST", "/v1/briefs", headers, "192.0.2.1", json.dumps(body).encode())
        return answer[0], answer[1]

    def as_person(self, method, path, sub, scp=READ, body=None):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def make_page(self, n):
        body = {"schema": 1, "key": key(n), "name": f"overnight-{n}", "title": "Overnight", "audience": "owners",
                "widgets": [{"id": "why", "kind": "note", "title": "Why", "options": {"text": "A note."}}]}
        status, made = self.as_person("POST", "/v1/t/bromigos/pages", OWNER, SEND, body)
        self.assertEqual(status, 200, made)
        return made["page_id"]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class FounderBriefTest(BriefCase):
    def test_a_brief_keeps_its_counts_and_links_in_the_founders_inbox(self):
        page_id = self.make_page(500)
        posted = brief(1, "2026-12-14", page_id)
        status, answer = self.lead(posted)
        self.assertEqual((status, answer["status"]), (200, "posted"), answer)
        brief_id = answer["brief_id"]
        self.assertRegex(brief_id, r"^brf_[0-9a-f]{32}$")
        # In the designated founder's signed-in inbox, as posted.
        status, inbox = self.as_person("GET", "/v1/t/bromigos/inbox", OWNER)
        self.assertEqual(status, 200, inbox)
        (kept,) = [b for b in inbox["briefs"] if b["brief_id"] == brief_id]
        self.assertEqual(kept["counts"], posted["counts"])
        self.assertEqual(kept["links"], posted["links"])
        self.assertEqual([link["kind"] for link in kept["links"]], ["run", "page"])
        self.assertEqual((kept["day"], kept["title"], kept["lines"]), ("2026-12-14", posted["title"], posted["lines"]))
        self.assertIn("requests", inbox)
        self.assertIn("unread", inbox)
        # Its own route and the list say the same.
        status, one = self.as_person("GET", f"/v1/t/bromigos/briefs/{brief_id}", OWNER)
        self.assertEqual(status, 200, one)
        self.assertEqual({k: one[k] for k in ("counts", "links", "day", "title", "lines")},
                         {k: kept[k] for k in ("counts", "links", "day", "title", "lines")})
        status, listed = self.as_person("GET", "/v1/t/bromigos/briefs", OWNER)
        self.assertEqual(status, 200, listed)
        (in_list,) = [b for b in listed["briefs"] if b["brief_id"] == brief_id]
        self.assertEqual(in_list["counts"], posted["counts"])
        self.assertEqual(in_list["links"], posted["links"])
        self.assertEqual((in_list["day"], in_list["title"], in_list["lines"]), ("2026-12-14", posted["title"], posted["lines"]))
        # A resend is the same brief; another under the key, or a second for the day, is refused.
        self.assertEqual(self.lead(posted)[1], {"schema": 1, "status": "duplicate", "brief_id": brief_id})
        self.assertEqual(self.lead(brief(1, "2026-12-14", page_id, title="Another"))[0], 409)
        status, again = self.lead(brief(2, "2026-12-14"))
        self.assertEqual((status, again["error"]["code"]), (409, "already_posted"))
        # Newest day first.
        self.assertEqual(self.lead(brief(3, "2026-12-15"))[0], 200)
        days = [b["day"] for b in self.as_person("GET", "/v1/t/bromigos/briefs", OWNER)[1]["briefs"]]
        self.assertEqual(days[:2], ["2026-12-15", "2026-12-14"])

    def test_a_brief_is_unreadable_by_everyone_else(self):
        status, answer = self.lead(brief(10, "2026-11-01"))
        self.assertEqual(status, 200, answer)
        brief_id = answer["brief_id"]
        self.assertIn(brief_id, [b["brief_id"] for b in self.as_person("GET", "/v1/t/bromigos/inbox", OWNER)[1]["briefs"]])
        # The other owner, a member, a viewer and VECTOR's seat: nothing in their inbox, nothing at its route.
        for sub in (COFOUNDER, MEMBER, VIEWER, SEAT):
            with self.subTest(sub=sub):
                status, inbox = self.as_person("GET", "/v1/t/bromigos/inbox", sub)
                self.assertEqual(status, 200, inbox)
                self.assertEqual(inbox["briefs"], [])
                self.assertEqual(self.as_person("GET", "/v1/t/bromigos/briefs", sub)[1]["briefs"], [])
                self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{brief_id}", sub)[0], 404)
                self.assertNotIn("12345678901", json.dumps(inbox))
        # Anonymous: no token, or a token that is not one.
        for headers in ({}, {"authorization": "Bearer not-a-token"}):
            for path in ("/v1/t/bromigos/inbox", "/v1/t/bromigos/briefs", f"/v1/t/bromigos/briefs/{brief_id}"):
                with self.subTest(headers=headers, path=path):
                    status, body = self.reader.handle("GET", path, headers, "192.0.2.5")[:2]
                    self.assertEqual(status, 401, body)
                    self.assertNotIn(brief_id, json.dumps(body))
                    self.assertNotIn("12345678901", json.dumps(body))
        # A person of another company, and the founder themselves in another company.
        self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{brief_id}", OUTSIDER)[0], 404)
        for path in ("/v1/t/bromigos/inbox", "/v1/t/bromigos/briefs"):
            with self.subTest(outsider=path):
                status, body = self.as_person("GET", path, OUTSIDER)
                self.assertEqual((status, body["error"]["code"]), (404, "not_found"), body)
                self.assertNotIn(brief_id, json.dumps(body))
        self.assertEqual(self.as_person("GET", "/v1/t/example-co/inbox", OUTSIDER)[1]["briefs"], [])
        self.assertEqual(self.as_person("GET", f"/v1/t/example-co/briefs/{brief_id}", OWNER)[0], 404)
        # The service readers (the board, the bridge): no route at all.
        for reader in ("reader_board", "reader_bridge"):
            for path in ("/v1/t/bromigos/briefs", f"/v1/t/bromigos/briefs/{brief_id}", "/v1/t/bromigos/inbox"):
                with self.subTest(reader=reader, path=path):
                    status = self.service.handle("GET", path, {"authorization": f"Bearer {self.tokens[reader]}"}, "x")[0]
                    self.assertEqual(status, 404)
        # No event of it anywhere in the company: its counts and links live on its row alone.
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            found = conn.execute("SELECT count(*) FROM event WHERE tenant_id = %s AND payload::text LIKE %s",
                                 (self.bromigos.id, "%12345678901%")).fetchone()[0]
        self.assertEqual(found, 0)

    def test_a_brief_refused(self):
        # Anyone but the company's lead.
        for writer in ("writer_broker", "writer_broker_ghosts", "writer_connect"):
            with self.subTest(writer=writer):
                self.assertEqual(self.lead(brief(20), writer=writer, tenant="bromigos")[0], 403)
        self.assertEqual(self.lead(brief(20), tenant="example-co")[0], 403)
        # Not a brief.
        self.assertEqual(self.lead(brief(21, counts=[]))[0], 400)
        self.assertEqual(self.lead(brief(21, links=[{"kind": "run", "label": "x", "url": "https://example.org/x"}]))[0], 400)
        # A page this company does not have.
        status, answer = self.lead(brief(22, "2026-10-01", "pg_" + "a" * 26))
        self.assertEqual((status, answer["error"]["code"]), (409, "unknown_page"))
        # A person cannot post one, nor read with a method it does not serve.
        self.assertEqual(self.as_person("POST", "/v1/t/bromigos/briefs", OWNER, SEND, brief(23))[0], 405)
        self.assertEqual(self.as_person("GET", "/v1/t/bromigos/briefs/not-an-id", OWNER)[0], 400)
        self.assertEqual(self.as_person("GET", "/v1/t/bromigos/briefs?limit=1", OWNER)[0], 400)

    def test_old_briefs_are_deleted_after_sensitive_days(self):
        status, answer = self.lead(brief(30, "2026-09-01"))
        self.assertEqual(status, 200, answer)
        later = datetime.now(timezone.utc) + timedelta(days=S.DEFAULT_RETENTION["sensitive_days"] + 1)
        S.Clock(self.store, self.connect, log=lambda **f: None)._expire_messages(self.bromigos, later)
        self.assertNotIn(answer["brief_id"], [b["brief_id"] for b in self.as_person("GET", "/v1/t/bromigos/briefs", OWNER)[1]["briefs"]])



@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class DesignationAndDelegationTest(BriefCase):
    """A brief is read only by the founder the company designates now, and
    who stored it, signed in themselves: never by a former designee, a new
    designee reading an older brief, or the founder's VECTOR by delegation."""

    def designate(self, sub):
        self.config.tenants["bromigos"] = dataclasses.replace(self.bromigos, brief_to=sub)
        self.addCleanup(self.config.tenants.__setitem__, "bromigos", self.bromigos)

    def as_vector(self, path, sub, liveness_error=None):
        token = delegated_token(sub=sub)
        # Boundary contract: sessions.py, Introspector.delegated and ReaderPort._bound,
        # and docs/sessions.md, "A person's VECTOR (delegation)". The checker returns
        # None for a live grant, raises Refused for an ended grant, and raises
        # Unavailable on transport failure. JWT and DPoP verification still run.
        # No account-provider response is supplied by this test.
        introspector = S.Introspector(self.config)
        headers = {"authorization": f"DPoP {token}",
                   "dpop": VECTOR_KEY.proof(token, method="GET", url=f"https://{HOST}{path}"), "host": HOST}
        with patch.object(self.reader, "introspector", introspector), patch.object(
            introspector, "delegated", autospec=True, return_value=None, side_effect=liveness_error,
        ) as check:
            status, body = self.reader.handle("GET", path, headers, "192.0.2.9")[:2]
        check.assert_called_once()
        checked_token, claims, thumbprint = check.call_args.args
        self.assertTrue(checked_token == token, "the liveness check receives the signed request's token")
        self.assertEqual((claims["sub"], claims["client_id"], thumbprint), (sub, "vector", VECTOR_KEY.jkt))
        return status, body

    def ids_read_by(self, sub):
        inbox = self.as_person("GET", "/v1/t/bromigos/inbox", sub)[1]["briefs"]
        listed = self.as_person("GET", "/v1/t/bromigos/briefs", sub)[1]["briefs"]
        return {b["brief_id"] for b in inbox} | {b["brief_id"] for b in listed}

    def test_unreadable_by_the_founders_vector_by_delegation(self):
        status, answer = self.lead(brief(60, "2026-08-01"))
        self.assertEqual(status, 200, answer)
        brief_id = answer["brief_id"]
        self.assertIn(brief_id, self.ids_read_by(OWNER), "the founder signed in reads it")
        paths = ("/v1/t/bromigos/inbox", "/v1/t/bromigos/briefs", f"/v1/t/bromigos/briefs/{brief_id}")
        for error, statuses in (
            (None, (200, 404, 404)),
            (S.Refused("delegation_revoked"), (401, 401, 401)),
            (S.Refused("delegation_off"), (401, 401, 401)),
            (S.Unavailable("introspection_unavailable"), (503, 503, 503)),
        ):
            for path, expected_status in zip(paths, statuses, strict=True):
                with self.subTest(path=path, status=expected_status, outcome=type(error).__name__):
                    status, body = self.as_vector(path, OWNER, error)
                    self.assertEqual(status, expected_status)
                    if expected_status == 200:
                        self.assertEqual(body["briefs"], [])
                        self.assertEqual(body["requests"], self.as_person("GET", path, OWNER)[1]["requests"])
                        self.assertIn("unread", body)
                    if expected_status == 401:
                        self.assertEqual(body["error"]["code"], "delegation_ended")
                    said = json.dumps(body)
                    self.assertNotIn(brief_id, said)
                    self.assertNotIn("12345678901", said)
                    self.assertNotIn("Two questions wait on you.", said)
        self.assertIn(brief_id, self.ids_read_by(OWNER), "and the founder still reads it")

    def test_unreadable_after_the_designation_moves_or_is_cleared(self):
        status, answer = self.lead(brief(70, "2026-07-01"))
        self.assertEqual(status, 200, answer)
        old = answer["brief_id"]
        self.assertIn(old, self.ids_read_by(OWNER))
        # The company now designates the co-founder: the former designee reads nothing,
        # and the new one never reads the brief kept for the former.
        self.designate(COFOUNDER)
        self.assertEqual(self.ids_read_by(OWNER), set())
        self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{old}", OWNER)[0], 404)
        self.assertNotIn(old, self.ids_read_by(COFOUNDER))
        self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{old}", COFOUNDER)[0], 404)
        # A brief posted now is the co-founder's alone.
        status, answer = self.lead(brief(71, "2026-07-02"))
        self.assertEqual(status, 200, answer)
        new = answer["brief_id"]
        self.assertEqual(self.ids_read_by(COFOUNDER), {new})
        self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{new}", COFOUNDER)[0], 200)
        self.assertEqual(self.ids_read_by(OWNER), set())
        # No designation at all: nobody reads either.
        self.designate("")
        for sub in (OWNER, COFOUNDER):
            with self.subTest(sub=sub):
                self.assertEqual(self.ids_read_by(sub), set())
                for found in (old, new):
                    self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{found}", sub)[0], 404)

    def test_a_retry_after_reassignment_is_never_acknowledged_to_the_new_founder(self):
        """The lead retries a brief it posted for the former founder (the same
        key and body) after the company designates another: the store must not
        answer `duplicate`, which tells the lead it was delivered, when the new
        founder cannot read it. It says `409 recipient_changed`, and keeps
        nothing new; a different brief for the same day is refused the same way."""
        original = brief(80, "2026-06-01")
        status, answer = self.lead(original)
        self.assertEqual((status, answer["status"]), (200, "posted"), answer)
        old = answer["brief_id"]
        self.assertEqual(self.lead(original)[1], {"schema": 1, "status": "duplicate", "brief_id": old}, "same founder: a plain duplicate")
        self.designate(COFOUNDER)
        status, retried = self.lead(original)
        self.assertEqual(status, 409, retried)
        self.assertEqual(retried["error"]["code"], "recipient_changed")
        self.assertNotIn(old, json.dumps(retried))
        status, other = self.lead(brief(81, "2026-06-01"))
        self.assertEqual((status, other["error"]["code"]), (409, "recipient_changed"), other)
        # The new founder reads nothing of it; the brief stays kept for the former one alone.
        self.assertEqual(self.ids_read_by(COFOUNDER), set())
        self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{old}", COFOUNDER)[0], 404)
        # Designated again, the original founder's retry is a plain duplicate once more.
        self.designate(OWNER)
        self.assertEqual(self.lead(original)[1], {"schema": 1, "status": "duplicate", "brief_id": old})
        self.assertIn(old, self.ids_read_by(OWNER))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ExpiredBriefRetryTest(BriefCase):
    """The clock deletes a brief after `sensitive_days`; the lead may still
    retry its key. The store must never keep that text again (it was retained
    away) nor acknowledge it as delivered: the key is remembered without the
    brief, so the retry is `409 brief_expired`, or `409 recipient_changed`
    when the company designates another founder now, whatever else that day
    holds."""

    designate = DesignationAndDelegationTest.designate
    ids_read_by = DesignationAndDelegationTest.ids_read_by

    def expire(self):
        later = datetime.now(timezone.utc) + timedelta(days=S.DEFAULT_RETENTION["sensitive_days"] + 1)
        S.Clock(self.store, self.connect, log=lambda **f: None)._expire_messages(self.bromigos, later)

    def kept(self):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            return {r[0] for r in conn.execute("SELECT id FROM founder_brief WHERE tenant_id = %s", (self.bromigos.id,)).fetchall()}

    def test_a_retry_of_an_expired_brief_is_refused_and_keeps_nothing(self):
        original = brief(90, "2026-05-01")
        status, answer = self.lead(original)
        self.assertEqual((status, answer["status"]), (200, "posted"), answer)
        self.expire()
        self.assertNotIn(answer["brief_id"], self.kept(), "the clock deleted it")
        status, retried = self.lead(original)
        self.assertEqual((status, retried["error"]["code"]), (409, "brief_expired"), retried)
        self.assertEqual(self.kept(), set(), "the retry stored nothing")
        self.assertEqual(self.ids_read_by(OWNER), set())
        # Another body under the same key is still the key's conflict.
        status, other = self.lead(brief(90, "2026-05-01", title="Another"))
        self.assertEqual((status, other["error"]["code"]), (409, "conflict"), other)
        self.assertEqual(self.kept(), set())

    def test_a_retry_of_an_expired_brief_after_the_founder_changes_is_recipient_changed(self):
        original = brief(91, "2026-05-02")
        self.assertEqual(self.lead(original)[0], 200)
        self.expire()
        self.designate(COFOUNDER)
        status, retried = self.lead(original)
        self.assertEqual((status, retried["error"]["code"]), (409, "recipient_changed"), retried)
        self.assertEqual(self.kept(), set(), "nothing was kept for the new founder")
        self.assertEqual(self.ids_read_by(COFOUNDER), set())

    def test_an_expired_key_is_checked_before_the_new_founders_brief_for_that_day(self):
        """The former founder's brief for a day expires, the company designates
        another founder, who gets their own brief for that day under a new key:
        retrying the former founder's key must still say `recipient_changed`
        (it was never delivered to the new founder), not `already_posted`."""
        original = brief(92, "2026-05-03")
        self.assertEqual(self.lead(original)[0], 200)
        self.expire()
        self.designate(COFOUNDER)
        status, answer = self.lead(brief(93, "2026-05-03"))
        self.assertEqual((status, answer["status"]), (200, "posted"), answer)
        replacement = answer["brief_id"]
        status, retried = self.lead(original)
        self.assertEqual((status, retried["error"]["code"]), (409, "recipient_changed"), retried)
        self.assertEqual(self.kept(), {replacement})
        self.assertEqual(self.ids_read_by(COFOUNDER), {replacement})
        # The new founder's own key is still a plain duplicate; a third key that day is already_posted.
        self.assertEqual(self.lead(brief(93, "2026-05-03"))[1], {"schema": 1, "status": "duplicate", "brief_id": replacement})
        self.assertEqual(self.lead(brief(94, "2026-05-03"))[1]["error"]["code"], "already_posted")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class EachGuardOnItsOwnTest(BriefCase):
    """Four guards keep a brief private: the people's port serves it only to
    a person signed in themselves (ReaderPort, `_VIA`), the store reads it only
    for today's `brief_to` (Store.briefs_for, Store.brief_of), the row is read
    only for its stored `recipient_sub`, and the table's row-level security
    shows it only to its own company. Each test below takes a reader whom the
    other guards let through, so it fails if that one guard goes."""

    designate = DesignationAndDelegationTest.designate
    as_vector = DesignationAndDelegationTest.as_vector

    def store_reads(self, sub, found):
        tenant = self.config.tenants["bromigos"]
        return ({b["brief_id"] for b in self.store.briefs_for(tenant, sub, 30)}
                | {b["brief_id"] for b in self.store.inbox(tenant, sub, "owner")["briefs"]},
                self.store.brief_of(tenant, sub, found))

    def test_the_route_alone_stops_the_founders_vector(self):
        """The delegated read names the founder's own sub, which the store and
        the row both serve: only the route's signed-in check refuses it."""
        status, answer = self.lead(brief(80, "2026-06-01"))
        self.assertEqual(status, 200, answer)
        found = answer["brief_id"]
        ids, one = self.store_reads(OWNER, found)
        self.assertIn(found, ids, "the store serves the founder's sub")
        self.assertEqual(one["brief_id"], found)
        self.assertEqual(self.as_vector("/v1/t/bromigos/inbox", OWNER)[1]["briefs"], [])
        self.assertEqual(self.as_vector("/v1/t/bromigos/briefs", OWNER)[0], 404)
        self.assertEqual(self.as_vector(f"/v1/t/bromigos/briefs/{found}", OWNER)[0], 404)

    def test_the_designation_alone_stops_a_former_designee(self):
        """The former founder reads signed in themselves (the route lets them
        through) and is the row's recipient: only today's `brief_to` refuses."""
        status, answer = self.lead(brief(81, "2026-06-02"))
        self.assertEqual(status, 200, answer)
        found = answer["brief_id"]
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            recipient = conn.execute("SELECT recipient_sub FROM founder_brief WHERE tenant_id = %s AND id = %s",
                                     (self.bromigos.id, found)).fetchone()[0]
        self.assertEqual(recipient, OWNER, "the row still names the former founder")
        self.designate(COFOUNDER)
        ids, one = self.store_reads(OWNER, found)
        self.assertEqual((found in ids, one), (False, None))
        self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{found}", OWNER)[0], 404)

    def test_the_row_alone_stops_a_new_designee_reading_an_older_brief(self):
        """The new founder reads signed in themselves and is today's `brief_to`:
        only the row's stored recipient refuses the brief kept for the former."""
        status, answer = self.lead(brief(82, "2026-06-03"))
        self.assertEqual(status, 200, answer)
        found = answer["brief_id"]
        self.designate(COFOUNDER)
        self.assertEqual(self.config.tenants["bromigos"].brief_to, COFOUNDER, "the designation lets the co-founder through")
        ids, one = self.store_reads(COFOUNDER, found)
        self.assertEqual((found in ids, one), (False, None))
        self.assertEqual(self.as_person("GET", f"/v1/t/bromigos/briefs/{found}", COFOUNDER)[0], 404)

    def test_row_level_security_alone_keeps_the_brief_in_its_company(self):
        """The table's own policy (migration 090), with no WHERE clause to help:
        the request role sees a brief only as its company, never as another
        company or with no company set, and writes none into another company."""
        import psycopg

        status, answer = self.lead(brief(83, "2026-06-04"))
        self.assertEqual(status, 200, answer)
        found = answer["brief_id"]
        example = self.config.tenants["example-co"]
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, self.bromigos.id)
                self.assertIn(found, {r[0] for r in conn.execute("SELECT id FROM founder_brief").fetchall()})
                self.assertIn(found, {r[0] for r in conn.execute("SELECT brief_id FROM founder_brief_key").fetchall()})
            with conn.transaction():
                S.as_tenant(conn, example.id)
                self.assertEqual(conn.execute("SELECT count(*) FROM founder_brief").fetchone()[0], 0)
                self.assertEqual(conn.execute("DELETE FROM founder_brief WHERE id = %s", (found,)).rowcount, 0)
                self.assertEqual(conn.execute("SELECT count(*) FROM founder_brief_key").fetchone()[0], 0, "nor its key")
            with conn.transaction():
                conn.execute("SET LOCAL ROLE sessions_app")
                self.assertEqual(conn.execute("SELECT count(*) FROM founder_brief").fetchone()[0], 0)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege) as refused, conn.transaction():
                S.as_tenant(conn, example.id)
                conn.execute("INSERT INTO founder_brief (tenant_id, id, brief_key, recipient_sub, day, title, counts, links, lines, digest, writer, created_at) "
                             "VALUES (%s, %s, %s, %s, '2026-06-05', 't', '[]', '[]', '[]', %s, 'w', now())",
                             (self.bromigos.id, "brf_" + key(84), key(84), OWNER, "0" * 64))
            self.assertIn('violates row-level security policy for table "founder_brief"', str(refused.exception))
            with conn.transaction():
                S.as_tenant(conn, self.bromigos.id)
                self.assertIn(found, {r[0] for r in conn.execute("SELECT id FROM founder_brief").fetchall()})
        finally:
            conn.close()


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class NoFounderDesignatedTest(BriefCase):
    config_of = staticmethod(lambda token_dir: S.parse_config(json.dumps(source(token_dir, None))))

    def test_a_brief_refused_with_no_designated_founder(self):
        status, answer = self.lead(brief(40))
        self.assertEqual((status, answer["error"]["code"]), (409, "no_recipient"))
        for sub in (OWNER, COFOUNDER):
            self.assertEqual(self.as_person("GET", "/v1/t/bromigos/inbox", sub)[1]["briefs"], [])


@unittest.skipUnless(REQUIRE_DB and not DSN, "only when a database is required")
class FounderBriefNeedsADatabaseTest(unittest.TestCase):
    """The brief's storage and privacy tests must run where a database is required, never be skipped."""

    def test_the_database_tests_ran(self):
        self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the founder's brief database tests did not run")


if __name__ == "__main__":
    unittest.main()
