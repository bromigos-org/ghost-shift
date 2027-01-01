"""Searching what runs said (docs/sessions.md, "Searching transcripts"): a word that only a ghost run's kept transcript holds finds
that run, beside the pages (the company's curated memory) the same search
finds; with the same reach as reading a transcript. The shape tests need
no database; the rest needs a Postgres (SESSIONS_TEST_DSN), like the other
database tests, and sends its lines through the real writers' port."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import types
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import transcripts  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, VIEWER, fleet_event  # noqa: E402
from test_transcript_store import TENANT, TranscriptCase, line  # noqa: E402


class Shape(unittest.TestCase):
    def test_the_words_searched(self):
        self.assertEqual(transcripts.search_words("  Parser parser EMPTY a b c d e f "), ["parser", "empty", "a", "b", "c", "d"])
        self.assertEqual(transcripts.search_words(""), [])
        self.assertEqual(transcripts.search_words(None), [])

    def test_who_finds_the_words(self):
        self.assertIsNone(transcripts.who_reads("viewer", "uid-v"), "a viewer reads no transcript's words, so finds none")
        self.assertIsNone(transcripts.who_reads("service", None), "nor a service reader")
        self.assertIsNone(transcripts.who_reads(None, None), "nor a role nobody named")
        owner, member, ghost = (transcripts.who_reads(r, s) for r, s in (("owner", "uid-o"), ("member", "uid-m"), ("ghost", None)))
        self.assertNotIn("s.audience <> 'owners'", owner[0], "an owner finds owners-only sessions")
        self.assertIn("s.audience <> 'owners'", member[0], "a member never does")
        self.assertIn("uid-m", member[1], "a person's own interactive session: its opener alone")
        self.assertIn("s.audience <> 'owners'", ghost[0])
        self.assertEqual(ghost[1], [list(transcripts.GHOST_KINDS)], "a ghost: the fleet's own runs only")
        self.assertNotIn("interactive", transcripts.GHOST_KINDS)
        self.assertNotIn("assistant", transcripts.GHOST_KINDS)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class SearchCase(TranscriptCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        assert transcripts.make_index(S.connect_factory(cls.conninfo), lambda **_: None, is_quiet=lambda conn: True)

    def word(self) -> str:
        """A word no other line of this database holds: the run's own term."""
        return f"zebrafjord{time.time_ns()}"

    def open_session(self, number: int) -> tuple:
        anchor = f"github:42#{number}"
        status, answer = self.post([fleet_event(key=f"{number}/{time.time_ns()}", anchor=anchor)])
        self.assertEqual(status, 200, answer)
        return anchor, ids.session_id(TENANT, anchor)

    def search(self, q, sub=None, limit=None):
        query = urllib.parse.urlencode({"q": q, **({"limit": limit} if limit else {})})
        return self.get(f"/v1/t/bromigos/search?{query}", token=KEYS.token(sub=sub) if sub else None)

    def set_session(self, session_id: str, **columns):
        conn = self.connect()
        try:
            for column, value in columns.items():
                conn.execute(f"UPDATE session SET {column} = %s WHERE tenant_id = %s AND id = %s", (value, TENANT, session_id))
        finally:
            conn.close()

    def found(self, answer) -> list:
        return [s["session_id"] for s in answer["transcripts"]["sessions"]]


class Index(SearchCase):
    """The search's index (transcripts.make_index), made by the running store and never by a migration."""

    def setUp(self):
        super().setUp()
        self.owner = self.connect()
        self.addCleanup(self.owner.close)

    def tearDown(self):
        self.assertTrue(self.make(), "each test leaves the index there")
        super().tearDown()

    def index(self, sql="SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass('transcript_line_terms_idx')"):
        row = self.owner.execute(sql).fetchone()
        return row and row[0]

    def make(self, said=None, connect=None, **more):
        return transcripts.make_index(connect or S.connect_factory(self.conninfo), lambda **f: said.append(f["result"]) if said is not None else None,
                                      **{"is_quiet": lambda conn: True, **more})

    def aside(self):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        return self.writer.handle("GET", "/v1/aside", headers, "x", b"")[1]["search_index_missing_since"]

    def test_the_migrations_do_not_make_it(self):
        self.owner.execute("DROP INDEX transcript_line_terms_idx")
        with open(os.path.join(S.MIGRATIONS, f"{transcripts.SEARCH_MIGRATION}_transcript_search.sql"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn("CREATE INDEX", text, "the store answers nobody while it migrates")
        self.assertRegex(self.aside() or "", "^2[0-9-]{9}T", "since when it is missing, for the shift doctor")

    def test_no_index_no_scan_and_the_store_makes_it_once(self):
        term = self.word()
        anchor, session = self.open_session(7410)
        self.send([line(1, text=term)], anchor=anchor, run="9410.1")
        self.assertIsNone(self.aside())
        self.owner.execute("DROP INDEX transcript_line_terms_idx")
        self.assertEqual(self.search(term)[1]["transcripts"], {"sessions": [], "searched": "timed_out"}, "it says so, and never reads every line")
        said = []
        self.assertTrue(self.make(said))
        self.assertEqual((said, self.index(), self.aside()), (["index_made"], True, None))
        self.assertEqual(self.found(self.search(term)[1]), [session])
        made = self.index("SELECT 'transcript_line_terms_idx'::regclass::oid")
        self.assertTrue(self.make(said))
        self.assertEqual((said, self.index("SELECT 'transcript_line_terms_idx'::regclass::oid")), (["index_made"], made), "there: not made again")

    def test_one_cut_off_half_way_is_dropped_and_made_again(self):
        self.owner.execute("DROP INDEX transcript_line_terms_idx")
        # A build waits for every transaction that writes the table; cut off there, it leaves the index INVALID.
        holder, failed = self.connect(), []
        try:
            holder.execute("BEGIN")
            holder.execute("LOCK TABLE transcript_line IN ROW EXCLUSIVE MODE")

            def build():
                try:
                    self.make()
                except Exception as error:  # noqa: BLE001
                    failed.append(type(error).__name__)
            thread = threading.Thread(target=build)
            thread.start()
            until = time.monotonic() + 20
            while time.monotonic() < until and not self.index("SELECT count(*) FROM pg_stat_activity WHERE query LIKE 'CREATE INDEX CONCURRENTLY%' AND wait_event_type = 'Lock' "
                                                              "AND datname = current_database()"):
                time.sleep(0.05)
            self.owner.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE 'CREATE INDEX CONCURRENTLY%' AND datname = current_database() "
                               "AND pid <> pg_backend_pid()")
            thread.join(20)
        finally:
            holder.close()
        self.assertEqual((len(failed), self.index()), (1, False), "there, but INVALID")
        self.assertEqual(self.search("anything")[1]["transcripts"]["searched"], "timed_out", "an INVALID index is no index")
        self.assertIsNotNone(self.aside())
        said = []
        self.assertTrue(self.make(said))
        self.assertEqual((said, self.index()), (["index_made"], True))
        self.assertEqual(self.index("SELECT count(*) FROM pg_indexes WHERE indexdef LIKE '%transcript_search_terms%'"), 1, "one, and nothing left of the other")

    def test_two_stores_never_both_make_it(self):
        self.owner.execute("DROP INDEX transcript_line_terms_idx")
        self.owner.execute("SELECT pg_advisory_lock(7461523)")        # the other store is at it
        said = []
        self.assertFalse(self.make(said))
        self.assertEqual((said, self.index()), ([], None))
        self.owner.execute("SELECT pg_advisory_unlock(7461523)")

    def test_it_waits_for_a_quiet_moment_but_not_for_ever(self):
        self.owner.execute("DROP INDEX transcript_line_terms_idx")
        now, busy = S.datetime.now(S.timezone.utc), lambda conn: False
        self.assertFalse(self.make(is_quiet=busy, now=now))
        self.assertIsNone(self.index())
        self.assertTrue(self.make(is_quiet=busy, now=now + transcripts.INDEX_AT_LATEST), "a store that is never quiet gets it too")

    def test_what_a_quiet_moment_is(self):
        self.assertTrue(transcripts.quiet(self.owner, looks=3, wait=lambda _s: None))
        others = [self.connect() for _ in range(transcripts.INDEX_BUSY + 1)]
        threads = [threading.Thread(target=other.execute, args=("SELECT pg_sleep(1.5)",)) for other in others]
        for thread in threads:
            thread.start()
        time.sleep(0.4)
        self.assertFalse(transcripts.quiet(self.owner, looks=3, wait=lambda _s: None))
        for thread, other in zip(threads, others):
            thread.join()
            other.close()

    def test_the_thread_that_makes_it(self):
        """Not right after a start; again until a quiet moment; an hour after a failure; no more once it is there."""
        waits, answers, said = [], [False, OSError("disk full"), False, True], []

        class Stop:
            def wait(self, seconds):
                waits.append(seconds)
                return False

        def make(_connect, _log):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        S.keep_search_index(None, Stop(), log=lambda **f: said.append((f["result"], f["reason"])), make=make)
        self.assertEqual((waits, answers, said), ([900, 300, 3600, 300], [], [("index_failed", "OSError")]))

    def test_a_search_is_served_by_the_index(self):
        used = "SELECT coalesce((SELECT idx_scan FROM pg_stat_user_indexes WHERE indexrelname = 'transcript_line_terms_idx'), 0)"
        term = self.word()
        anchor, session = self.open_session(7411)
        self.assertEqual(self.send([line(1, text=term)], anchor=anchor, run="9411.1")[0], 200)
        conn = self.owner
        with conn.transaction():
            conn.execute("INSERT INTO transcript_line (tenant_id, session_id, n, key, at, kind, text, bytes) SELECT %s, %s, g, 'many/' || g, now(), 'output', "
                         "repeat('line ' || g || ' of a long output ', 20), 400 FROM generate_series(100, 5100) g", (TENANT, session))
            conn.execute("ANALYZE transcript_line")
        before = self.index(used)
        conn = S.connect_factory(self.conninfo)()
        try:
            with conn.transaction():
                S.as_tenant(conn, TENANT)
                answer = transcripts.search(conn, TENANT, term, "owner", "x")
            conn.execute("SELECT pg_stat_force_next_flush()")
            conn.execute("SELECT 1")
        finally:
            conn.close()
        self.assertEqual([s["session_id"] for s in answer["sessions"]], [session])
        self.assertGreater(self.index(used), before, "under row-level security no index serves a text match: the owner's function does")


class OwnersFunction(SearchCase):
    """transcript_lines_saying (133) runs as the table's owner: what it can and cannot give away."""

    WIDE = "SELECT session_id, n FROM transcript_lines_saying(%s, NULL, %s, true, 2000)"       # every reach there is

    def ask(self, sql, *values, tenant=TENANT):
        """As the store asks: the request role, in one company; `tenant` None: no company set."""
        conn = S.connect_factory(self.conninfo)()
        try:
            with conn.transaction():
                if tenant is None:
                    conn.execute("SET LOCAL ROLE sessions_app")
                else:
                    S.as_tenant(conn, tenant)
                return conn.execute(sql, values).fetchall()
        finally:
            conn.close()

    def test_it_is_the_request_roles_alone_with_a_path_of_its_own(self):
        conn = self.connect()
        try:
            owner, definer, config, grants, answers = conn.execute(
                "SELECT pg_get_userbyid(proowner), prosecdef, proconfig, proacl::text[], pg_get_function_result(oid) "
                "FROM pg_proc WHERE proname = 'transcript_lines_saying'").fetchone()
        finally:
            conn.close()
        self.assertEqual((owner, definer, config), ("sessions", True, ["search_path=public, pg_temp"]))
        self.assertEqual(sorted(g.split("/")[0] for g in grants), ["sessions=X", "sessions_app=X"], "nobody else, PUBLIC neither")
        self.assertEqual(answers, "TABLE(session_id text, n bigint)", "where a line is, never a word of it")

    def test_another_companys_lines_never(self):
        term = self.word()
        anchor, session = self.open_session(7420)
        self.send([line(1, text=term)], anchor=anchor, run="9420.1")
        other = S.Store(self.config, self.pool).config.tenants["example-co"]
        self.assertEqual(self.ask(self.WIDE, term, MEMBER), [(session, 1)])
        self.assertEqual(self.ask(self.WIDE, term, MEMBER, tenant=other.id), [], "the company is the request's own, not an argument")
        self.assertEqual(self.ask(self.WIDE, term, MEMBER, tenant=None), [], "no company, no line")

    def test_whatever_it_was_told_the_reader_sees_only_his_own(self):
        """The function made to answer every line of every company: the search still shows nobody more than reading does."""
        term = self.word()
        sessions = {}
        for number, name in ((7421, "fleet"), (7422, "owners"), (7423, "own")):
            anchor, sessions[name] = self.open_session(number)
            self.send([line(1, text=term)], anchor=anchor, run=f"{number}.1")
        self.set_session(sessions["owners"], audience="owners")
        self.set_session(sessions["own"], kind="interactive", opened_by=MEMBER)
        other = self.config.tenants["example-co"].id
        conn = self.connect()
        try:
            conn.execute("INSERT INTO transcript_line (tenant_id, session_id, n, key, at, kind, text, bytes) SELECT %s, id, 990001, 'x/1', now(), 'say', %s, 1 "
                         "FROM session WHERE tenant_id = %s LIMIT 1", (other, term, other))
            was = conn.execute("SELECT pg_get_functiondef('transcript_lines_saying'::regproc)").fetchone()[0]
            conn.execute("CREATE OR REPLACE FUNCTION transcript_lines_saying(p_words text, p_kinds text[], p_sub text, p_owner boolean, p_limit integer) "
                         "RETURNS TABLE (session_id text, n bigint) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp "
                         "AS $$ SELECT session_id, n FROM transcript_line WHERE text = p_words $$")
            try:
                seen = {}
                for name, role, sub in (("owner", "owner", "uid-o"), ("member", "member", MEMBER), ("another", "member", "uid-m"), ("ghost", "ghost", None), ("viewer", "viewer", "uid-v")):
                    tenant = self.config.tenants["bromigos"]
                    found = S.Store(self.config, self.pool).search_transcripts(tenant, term, role, sub, 20)
                    seen[name] = sorted(k for k, v in sessions.items() if v in [s["session_id"] for s in found["sessions"]])
                    self.assertLessEqual({s["session_id"] for s in found["sessions"]}, set(sessions.values()), "no other company's")
            finally:
                conn.execute(was)
        finally:
            conn.close()
        self.assertEqual(seen, {"owner": ["fleet", "owners"], "member": ["fleet", "own"], "another": ["fleet"], "ghost": ["fleet"], "viewer": []})

    def test_a_search_has_its_own_settings_and_leaves_the_callers(self):
        """SEARCH_SETTINGS: without them a common word's search ran out of shared memory, or of time, on a lab's lines."""
        owner = self.connect()
        conn = S.connect_factory(self.conninfo)()
        try:
            was = owner.execute("SELECT pg_get_functiondef('transcript_lines_saying'::regproc)").fetchone()[0]
            owner.execute("CREATE OR REPLACE FUNCTION transcript_lines_saying(p_words text, p_kinds text[], p_sub text, p_owner boolean, p_limit integer) "
                          "RETURNS TABLE (session_id text, n bigint) LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$ BEGIN "
                          "ASSERT current_setting('max_parallel_workers_per_gather') = '0' AND current_setting('jit') = 'off' AND current_setting('work_mem') = '16MB' "
                          "AND current_setting('statement_timeout') = '5s'; END $$")
            try:
                with conn.transaction():
                    S.as_tenant(conn, TENANT)
                    ask = "SELECT current_setting('max_parallel_workers_per_gather'), current_setting('work_mem'), current_setting('jit'), current_setting('statement_timeout')"
                    conn.execute("SET LOCAL max_parallel_workers_per_gather = 3")
                    before = conn.execute(ask).fetchone()
                    self.assertEqual(transcripts.search(conn, TENANT, "word", "owner", "x")["searched"], "all")
                    self.assertEqual((conn.execute(ask).fetchone(), before[0]), (before, "3"))
            finally:
                owner.execute(was)
        finally:
            conn.close()
            owner.close()

    def test_lines_the_reader_may_not_see_take_no_place_of_his(self):
        term = self.word()
        anchor, fleet = self.open_session(7424)
        self.send([line(1, text=term)], anchor=anchor, run="7424.1")
        anchor, owners = self.open_session(7425)
        self.send([line(k, text=term) for k in range(1, 4)], anchor=anchor, run="7425.1")
        self.set_session(owners, audience="owners")
        one = "SELECT session_id FROM transcript_lines_saying(%s, %s, %s, %s, 1)"
        self.assertEqual(self.ask(one, term, None, MEMBER, False), [(fleet,)], "the newest a member may read")
        self.assertEqual(self.ask(one, term, list(transcripts.GHOST_KINDS), "", False), [(fleet,)])
        self.assertEqual(self.ask(one, term, None, "uid-o", True), [(owners,)])


class Finding(SearchCase):
    def test_a_word_only_a_transcript_holds_finds_that_transcript(self):
        term = self.word()
        anchor, session = self.open_session(7401)
        status, sent = self.send([line(1, text="Reading the parser first."), line(2, "run", f"pytest -k {term}", tool="Bash", ref="t1"),
                                  line(3, "output", f"1 failed: {term} on empty input", tool="Bash", ref="t1")], anchor=anchor, run="9401.1")
        self.assertEqual((status, sent["kept"]), (200, 3), sent)
        status, answer = self.search(term)
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["pages"], [], "no page says it: only the raw transcript does")
        self.assertEqual(answer["transcripts"]["searched"], "all")
        self.assertEqual(self.found(answer), [session])
        hit = answer["transcripts"]["sessions"][0]
        self.assertEqual(hit["lines"], 2, "both lines that say it")
        self.assertEqual(hit["title"], "Fix the parser on empty input", "a name, never only an id")
        self.assertEqual([h["kind"] for h in hit["hits"]], ["output", "run"], "the newest line first")
        self.assertIn(term, hit["hits"][0]["text"])
        self.assertEqual(hit["hits"][0]["run"], "9401.1")
        self.assertTrue(all(h["n"] for h in hit["hits"]), "each hit says its line, to open the transcript there")

    def test_index_finds_whole_terms_in_kept_lines(self):
        term = self.word()
        anchor, session = self.open_session(7407)
        status, sent = self.send([line(1, text=f"prefix{term}"), line(2, "edit", "+1", path=f"src/{term}_parser.py")],
                                 anchor=anchor, run="9407.1")
        self.assertEqual((status, sent["kept"]), (200, 2), sent)
        status, answer = self.search(term.upper())
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.found(answer), [session])
        self.assertEqual([hit["n"] for hit in answer["transcripts"]["sessions"][0]["hits"]], [2])

    def test_the_same_search_returns_a_dossier_and_a_transcript(self):
        term = self.word()
        anchor, session = self.open_session(7408)
        status, sent = self.send([line(1, text=term)], anchor=anchor, run="9408.1")
        self.assertEqual((status, sent["kept"]), (200, 1), sent)
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos",
                   "session-anchor": anchor, "session-as": "ghost", "session-run": "9408.1"}
        body = {"schema": 1, "key": "search-dossier", "name": "search-dossier", "title": "Parser Dossier",
                "audience": "members", "widgets": [{"id": "note", "kind": "note", "title": "Finding",
                                                    "options": {"text": term}}], "by": "ghost"}
        status, page = self.writer.handle("POST", "/v1/ghost/page", headers, "192.0.2.5", json.dumps(body).encode())[:2]
        self.assertEqual((status, page.get("status")), (200, "saved"), page)
        status, answer = self.search(term)
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.found(answer), [session])
        self.assertEqual([hit["page_id"] for hit in answer["pages"]], [page["page_id"]])

    def test_every_word_in_one_line_and_a_path_counts(self):
        term = self.word()
        anchor, session = self.open_session(7402)
        self.send([line(1, text=f"{term} alpha"), line(2, text="beta only"), line(3, "edit", "+3 −1", path=f"src/{term}_beta.py")],
                  anchor=anchor, run="9402.1")
        self.assertEqual(self.found(self.search(f"{term} alpha")[1]), [session])
        self.assertEqual(self.search(f"{term} beta")[1]["transcripts"]["sessions"][0]["lines"], 1, "the edit's path holds both words")
        self.assertEqual(self.found(self.search(f"{term} gamma")[1]), [], "a word no line says: nothing")
        self.assertEqual(self.found(self.search(term.upper())[1]), [session], "case does not matter")

    def test_the_session_with_more_matching_lines_first(self):
        term = self.word()
        one, first = self.open_session(7403)
        two, second = self.open_session(7404)
        self.send([line(1, text=term)], anchor=one, run="9403.1")
        self.send([line(1, text=term), line(2, text=f"{term} again")], anchor=two, run="9404.1")
        self.assertEqual(self.found(self.search(term)[1]), [second, first])
        self.assertEqual(self.found(self.search(term, limit=1)[1]), [second])

    def test_the_words_of_a_search_as_a_reader_types_them(self):
        term = self.word()
        anchor, session = self.open_session(7406)
        self.send([line(1, text=f"{term} parser empty alpha beta gamma")], anchor=anchor, run="9406.1")
        self.assertEqual(self.found(self.search(f"{term.upper()} PARSER {term}")[1]), [session], "any case, a word said twice")
        six = f"{term} parser empty alpha beta gamma"
        self.assertEqual(self.found(self.search(f"{six} parser absentword")[1]), [session], "past six different words, the rest are not searched")
        self.assertEqual(self.found(self.search(f"{term} parser absentword")[1]), [], "within six, every word must be there")

    def test_what_is_not_a_search(self):
        self.assertEqual(self.search("")[0], 400)
        self.assertEqual(self.search("x" * 81)[0], 400)
        self.assertEqual(self.get("/v1/t/bromigos/search?q=a&limit=0")[0], 400)
        self.assertEqual(self.get("/v1/t/bromigos/search?q=a&other=1")[0], 400)

    def test_a_search_past_its_limit_says_so(self):
        term = self.word()
        anchor, session = self.open_session(7405)
        self.send([line(1, text=term)], anchor=anchor, run="9405.1")
        # A real conflicting table lock makes Postgres cancel the query
        # at its statement timeout, independent of database size or CPU speed.
        old = transcripts.SEARCH_STATEMENT_MS
        transcripts.SEARCH_STATEMENT_MS = 20
        try:
            with self.connect() as blocker, self.connect() as conn:
                with blocker.transaction(), conn.transaction():
                    blocker.execute("LOCK TABLE transcript_line IN ACCESS EXCLUSIVE MODE")
                    limit = conn.execute("SELECT current_setting('statement_timeout')").fetchone()[0]
                    answer = transcripts.search(conn, TENANT, term, "owner", None)
                    self.assertEqual(conn.execute("SELECT 1").fetchone()[0], 1, "the caller's transaction is still usable")
                    self.assertEqual(conn.execute("SELECT current_setting('statement_timeout')").fetchone()[0], limit,
                                     "and keeps its own statement limit")
        finally:
            transcripts.SEARCH_STATEMENT_MS = old
        self.assertEqual(answer, {"sessions": [], "searched": "timed_out"}, "never a silent empty list")
        found = self.search(term)[1]["transcripts"]
        self.assertEqual((found["searched"], [s["session_id"] for s in found["sessions"]]), ("all", [session]),
                         "with its own limit the same search finds it")
        conn = self.connect()
        try:
            with conn.transaction():
                limit = conn.execute("SELECT current_setting('statement_timeout')").fetchone()[0]
                self.assertEqual(transcripts.search(conn, TENANT, term, "owner", None)["searched"], "all")
                self.assertEqual(conn.execute("SELECT current_setting('statement_timeout')").fetchone()[0], limit,
                                 "a search that ran gives the caller its own statement limit back")
        finally:
            conn.close()


class Who(SearchCase):
    def test_the_reach_of_reading_a_transcript(self):
        term = self.word()
        anchor, session = self.open_session(7411)
        self.send([line(1, text=f"the words {term}")], anchor=anchor, run="9411.1")
        self.assertEqual(self.found(self.search(term, sub=MEMBER)[1]), [session], "a member finds it")
        status, viewer = self.search(term, sub=VIEWER)
        self.assertEqual(status, 200)
        self.assertEqual((viewer["transcripts"]["sessions"], viewer["transcripts"]["searched"]), ([], "none"), "a viewer never reads the words")
        self.assertEqual(self.search(term, sub=OUTSIDER)[0], 404, "another company: as if it did not exist")
        board = {"authorization": f"Bearer {self.tokens['reader_board']}"}
        self.assertEqual(self.service.handle("GET", f"/v1/t/bromigos/search?q={term}", board, "x")[0], 404, "never the service readers")

    def test_an_owners_only_session_is_found_by_owners_alone(self):
        term = self.word()
        anchor, session = self.open_session(7412)
        self.send([line(1, text=term)], anchor=anchor, run="9412.1")
        self.set_session(session, audience="owners")
        self.assertEqual(self.found(self.search(term)[1]), [session], "an owner")
        self.assertEqual(self.found(self.search(term, sub=MEMBER)[1]), [], "a member: as if it did not exist")

    def test_a_persons_own_session_is_found_by_its_opener_alone(self):
        term = self.word()
        anchor, session = self.open_session(7413)
        self.send([line(1, text=term)], anchor=anchor, run="9413.1")
        self.set_session(session, kind="interactive", opened_by=MEMBER)
        self.assertEqual(self.found(self.search(term, sub=MEMBER)[1]), [session], "the account that opened it")
        self.assertEqual(self.found(self.search(term)[1]), [], "an owner too gets nothing of another person's own session")

    def test_words_the_clock_emptied_are_never_found(self):
        term = self.word()
        anchor, session = self.open_session(7414)
        self.send([line(1, text=term)], anchor=anchor, run="9414.1")
        conn = self.connect()
        try:
            conn.execute("UPDATE transcript_line SET text = NULL, path = NULL, expired = true WHERE tenant_id = %s AND session_id = %s",
                         (TENANT, session))
        finally:
            conn.close()
        self.assertEqual(self.found(self.search(term)[1]), [])


class Ghost(SearchCase):
    def ghost_search(self, q, as_="ghost", **said):
        anchor = "github:42#7421"
        self.post([fleet_event(key=f"7421/{time.time_ns()}", anchor=anchor)])
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor,
                   "session-as": as_, "session-run": "5.1"}
        status, answer = self.writer.handle("POST", "/v1/ghost/pages", headers, "192.0.2.5", json.dumps({"q": q, "contents": True, **(said or {"runs": True})}).encode())[:2]
        return status, answer

    def through_the_broker(self, q, reads="", desk=False):
        """The same search as a run makes it: its grant, the broker's own route and rule, this store."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
        import broker

        def send(_method, url, headers, body, _timeout):
            answer = self.writer.handle("POST", urllib.parse.urlsplit(url).path, {k.lower(): v for k, v in headers.items()}, "192.0.2.5", body)
            return answer[0], json.dumps(answer[1]).encode()
        anchor = "github:42#7421"
        self.post([fleet_event(key=f"7421/{time.time_ns()}", anchor=anchor)])
        config = broker.SessionsConfig("http://127.0.0.1:1", os.path.join(self.dir.name, "writer_broker_ghosts"), 3600, {"bromigos": ("author", "desk")}, ())
        sessions = broker.SessionDesk(config, "http://store:8091/v1/append", send=send)
        port, now = broker.SessionPort(desk=sessions, log=lambda **f: None), time.time()
        query = types.SimpleNamespace(name="signups", audience="members", page=None)
        port.admin = types.SimpleNamespace(sites={"bromigos": types.SimpleNamespace(queries=(query,))})
        grant = sessions.grants.issue("bromigos", "8701", "1", anchor, now + 3600, now, purpose="desk" if desk else "author",
                                      repository="bromigos-org/app", issue=7, reads=reads)
        asked = json.dumps({"q": q, "contents": True}).encode()
        status, answer = port.handle("POST", "/v1/session/pages", {"authorization": f"Bearer {grant}"}, "192.0.2.5", asked)[:2]
        self.assertEqual(status, 200, answer)
        return answer

    def test_a_run_that_may_not_read_private_code_finds_no_past_run(self):
        """Past runs' transcripts hold private code, diffs and output: what `company_reads` refuses a run, a search never hands it."""
        term = self.word()
        anchor, session = self.open_session(7430)
        self.send([line(1, "output", f"def private(): return '{term}'", tool="Bash", ref="t1")], anchor=anchor, run="9430.1")
        for said, more, found in (("a private repository, our own words", {"reads": "company"}, [session]),
                                  ("a public repository, or an outsider's words", {"reads": "public"}, []), ("no word of it", {}, []),
                                  ("VECTOR's desk with the company's own tools", {"desk": True}, [session])):
            with self.subTest(said):
                answer = self.through_the_broker(term, **more)
                self.assertEqual(self.found(answer), found)
                self.assertEqual(answer["transcripts"]["searched"], "all" if found else "none")
                self.assertEqual(answer["pages"], [], "and the pages as always")
                self.assertEqual("def private()" in json.dumps(answer), bool(found))

    def test_a_broker_that_says_nothing_of_it_gives_nothing_away(self):
        """A broker from before `runs`, with this store: the pages, and no transcript, whoever asks."""
        term = self.word()
        anchor, _session = self.open_session(7431)
        self.send([line(1, text=term)], anchor=anchor, run="9431.1")
        for as_ in ("ghost", "vector"):
            status, answer = self.ghost_search(term, as_=as_, contents=True)
            self.assertEqual((status, answer["pages"], answer["transcripts"]), (200, [], {"sessions": [], "searched": "none"}), as_)
        for value in (False, None, 1, "yes"):
            self.assertEqual(self.ghost_search(term, runs=value)[0], 400, value)

    def test_a_ghost_finds_the_fleets_runs_beside_the_pages(self):
        term = self.word()
        anchor, session = self.open_session(7422)
        self.send([line(1, "output", f"ImportError: {term}", tool="Bash", ref="t1")], anchor=anchor, run="9422.1")
        status, answer = self.ghost_search(term)
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["pages"], [])
        self.assertEqual(self.found(answer), [session])
        self.assertIn(term, answer["transcripts"]["sessions"][0]["hits"][0]["text"])
        status, desk = self.ghost_search(term, as_="vector")
        self.assertEqual(status, 200, desk)
        self.assertEqual(self.found(desk), [session], "VECTOR's desk alike")

    def test_never_a_persons_session_nor_an_owners_only_one(self):
        term = self.word()
        own_anchor, own = self.open_session(7423)
        owners_anchor, owners = self.open_session(7424)
        self.send([line(1, text=term)], anchor=own_anchor, run="9423.1")
        self.send([line(1, text=term)], anchor=owners_anchor, run="9424.1")
        self.set_session(own, kind="interactive", opened_by=MEMBER)
        self.set_session(owners, audience="owners")
        self.assertEqual(set(self.found(self.search(term)[1])), {owners}, "the owner finds the owners-only one, not the member's own")
        for as_ in ("ghost", "vector"):
            status, answer = self.ghost_search(term, as_=as_)
            self.assertEqual(status, 200, answer)
            self.assertEqual(self.found(answer), [], as_)


if __name__ == "__main__":
    unittest.main()
