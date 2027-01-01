"""A channel's shared items, its contract (docs/sessions.md, "A channel's
shared items"; ticket 3349, for BRODEC's Files tab): the route answers the
asked line's channel and nothing else (never another line's, never
General's), and it is built from what was attached and linked alone: it
reads no message's or post's words and never invokes decryption, so it lists
the same items when the words are gone. Needs a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import re
import sys
import textwrap
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_channels as C  # noqa: E402
from test_sessions import DSN  # noqa: E402

from cryptography import fernet  # noqa: E402
from cryptography.hazmat.bindings._rust import openssl as rust_openssl  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, aead, algorithms, modes  # noqa: E402

# Every decryption entry point of the `cryptography` library the store ships with (sessions/requirements.txt):
# each public method whose name says decrypt, on every class that decrypts (symmetric ciphers, Fernet, the AEADs and
# an RSA private key; an elliptic-curve key never decrypts). Read from the classes, so a new one (decrypt_at_time,
# decrypt_into) is guarded without a list to keep.
DECRYPTING = (Cipher, fernet.Fernet, fernet.MultiFernet, rust_openssl.rsa.RSAPrivateKey,
              *(getattr(aead, name) for name in ("AESGCM", "AESGCMSIV", "AESCCM", "AESOCB3", "AESSIV", "ChaCha20Poly1305")))
DECRYPTS = tuple((cls, name) for cls in DECRYPTING for name in sorted(dir(cls)) if "decrypt" in name and not name.startswith("_"))
# Postgres's own (pgcrypto, https://www.postgresql.org/docs/17/pgcrypto.html, read 2026-12-22): every function that
# decrypts in the database, the bytea forms included.
PGCRYPTO_DECRYPTS = ("pgp_sym_decrypt", "pgp_sym_decrypt_bytea", "pgp_pub_decrypt", "pgp_pub_decrypt_bytea", "decrypt", "decrypt_iv")
SQL_DECRYPT = re.compile(r"\b(?:" + "|".join(PGCRYPTO_DECRYPTS) + r")\s*\(", re.IGNORECASE)


class Decrypted(AssertionError):
    """Raised by any decryption entry point while the route runs."""


class _Recording:
    """The store's real connection, every statement it runs written down."""

    def __init__(self, conn, statements: list):
        self._conn, self._statements = conn, statements

    def execute(self, query, *args, **kwargs):
        self._statements.append(str(query))
        return self._conn.execute(query, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._conn, name)


class _RecordingPool:
    """The store's real pool, handing out recording connections."""

    def __init__(self, pool, statements: list):
        self._pool, self._statements = pool, statements

    @contextlib.contextmanager
    def connection(self, *args, **kwargs):
        with self._pool.connection(*args, **kwargs) as conn:
            yield _Recording(conn, self._statements)

    def __getattr__(self, name):
        return getattr(self._pool, name)


def selected(statement: str) -> str:
    """A SELECT's column list (what it reads), lower case; '' for anything else."""
    found = re.match(r"\s*select\s+(.*?)\s+from\s", statement, re.IGNORECASE | re.DOTALL)
    return found.group(1).lower() if found else ""


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Scope(C.ChannelsTest):
    """On test_channels' company, lines and pages; only the tests below run here (load_tests)."""

    def shared(self, query="", line=C.LINE, sub=None):
        return self.send("GET", f"/v1/t/bromigos/lines/{line}/shared{query}", sub=sub or C.OWNER, scp=C.READ)

    def work_post(self, key, line, links):
        status, answer = self.writer.handle("POST", "/v1/work-posts", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                            "192.0.2.5", json.dumps({"schema": 1, "posts": [
                                                {"key": key, "by": {"kind": "ghost", "ghost": "fandroid"}, "kind": "pr", "thread": f"app#{key.rsplit('-', 1)[1]}", "line": line,
                                                 "text": "Opened the pull request.", "links": links}]}).encode())[:2]
        assert status == 200, answer

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Something shared in each of three channels: this line, another line (the owners' Finance) and General.
        cls.here = {"pr": "https://github.com/acme/app/pull/31", "link": "https://example.org/here"}
        cls.elsewhere = {"pr": "https://github.com/acme/app/pull/32", "link": "https://example.org/finance"}
        cls.general = {"link": "https://example.org/general"}
        made = cls("test_only_the_asked_channels_items")   # the shared helpers are instance methods
        made.work_post("w-31", C.LINE, [{"kind": "pr", "href": cls.here["pr"], "title": "Here's change"}])
        made.work_post("w-32", C.SECRET_LINE, [{"kind": "pr", "href": cls.elsewhere["pr"], "title": "Finance's change"}])
        for n, target, href in ((3401, {"kind": "line", "line": C.LINE}, cls.here["link"]),
                                (3402, {"kind": "line", "line": C.SECRET_LINE}, cls.elsewhere["link"]),
                                (3403, {"kind": "company"}, cls.general["link"])):
            status, answer = made.message(n, target, links=[href])
            assert status == 202, answer
        status, posted = made.grant("/v1/ghost/post", {"key": "scope-general", "target": {"kind": "company"}, "text": "The overnight page, for everyone.",
                                                           "attachments": [{"kind": "page", "page": cls.page}]}, cls.ghost_anchor, "ghost")
        assert (status, posted.get("status")) == (200, "posted"), posted

    def test_only_the_asked_channels_items(self):
        status, here = self.shared()
        self.assertEqual(status, 200, here)
        self.assertEqual(here["line"], C.LINE)
        hrefs = {i["open"].get("href") for i in here["items"]}
        self.assertTrue({self.here["pr"], self.here["link"]} <= hrefs, here)
        words = json.dumps(here)
        for href in (*self.elsewhere.values(), *self.general.values()):
            self.assertNotIn(href, words, "another channel's item never lists here")
        self.assertNotIn(self.page, [i["open"].get("page_id") for i in here["items"]], "a page posted in General is General's")
        # The other line's own list has its items and none of this line's.
        status, there = self.shared(line=C.SECRET_LINE)
        self.assertEqual(status, 200, there)
        theirs = {i["open"].get("href") for i in there["items"]}
        self.assertTrue(set(self.elsewhere.values()) <= theirs, there)
        self.assertFalse(theirs & set(self.here.values()), "this line's items never list there")
        # A line nothing was shared in: an empty list, never another channel's.
        status, empty = self.shared(line="9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b")
        self.assertEqual((status, empty["items"]), (200, []), empty)

    @staticmethod
    def guard(stack) -> list:
        """Every decryption entry point made to fail while `stack` holds; the mocks, in DECRYPTS' order."""
        return [stack.enter_context(mock.patch.object(cls, name, side_effect=Decrypted(f"{cls.__name__}.{name}"))) for cls, name in DECRYPTS]

    def guarded(self):
        """Read this line's shared items with every decryption entry point made to fail and every statement recorded:
        (status, answer, the entry points called, what the statements did wrong); status None when a guard stopped the route."""
        statements: list = []
        with contextlib.ExitStack() as stack:
            guards = self.guard(stack)
            # The guard is real: a decryption while it holds fails (every entry point: test_every_decryption_entry_point_is_guarded).
            with self.assertRaises(Decrypted):
                aead.AESGCM(b"\0" * 16).decrypt(b"\0" * 12, b"\0" * 32, None)
            for g in guards:
                g.reset_mock()
            stack.enter_context(mock.patch.object(self.store, "pool", _RecordingPool(self.store.pool, statements)))
            try:
                status, answer = self.shared()
            except Decrypted as stopped:
                # The guard stopped a decryption inside the route: no answer; `called` below names it.
                status, answer = None, {"stopped": str(stopped)}
        called = [f"{cls.__name__}.{name}" for guard, (cls, name) in zip(guards, DECRYPTS) if guard.called]
        wrong = [f"decrypts in the database: {s}" for s in statements if SQL_DECRYPT.search(s)]
        wrong += [f"reads words: {s}" for s in statements if re.search(r"(?<![\w.])(?:\w+\.)?text\b", selected(s))]
        if status == 200 and not [s for s in statements if re.search(r"\b(?:line_post|direction)\b", s, re.IGNORECASE)]:
            wrong.append("never read the channel's posts and messages: the recording saw nothing")
        return status, answer, called, wrong

    def test_built_without_decrypting_or_reading_words(self):
        status, before, called, wrong = self.guarded()
        self.assertEqual(called, [], "the route invoked decryption")
        self.assertEqual(status, 200, before)
        self.assertEqual(wrong, [], "the route decrypted or read words in the database")
        self.assertTrue({self.here["pr"], self.here["link"]} <= {i["open"].get("href") for i in before["items"]}, before)

        # The words as ciphertext whose key nobody kept (all the store would hold of an end-to-end encrypted chat): the same list.
        sealing = fernet.Fernet(fernet.Fernet.generate_key())
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            for table in ("line_post", "direction"):
                for row_id, words in conn.execute(f"SELECT id, text FROM {table} WHERE tenant_id = %s AND text IS NOT NULL", (self.bromigos.id,)).fetchall():
                    conn.execute(f"UPDATE {table} SET text = %s WHERE tenant_id = %s AND id = %s",
                                 (sealing.encrypt(words.encode()).decode(), self.bromigos.id, row_id))
        status, sealed, called, wrong = self.guarded()
        self.assertEqual((status, called, wrong), (200, [], []), sealed)
        self.assertEqual(sealed["items"], before["items"], "the list never depended on the words")

        # And none at all: the same list.
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            conn.execute("UPDATE line_post SET text = NULL WHERE tenant_id = %s", (self.bromigos.id,))
            conn.execute("UPDATE direction SET text = NULL WHERE tenant_id = %s", (self.bromigos.id,))
        status, after = self.shared()
        self.assertEqual(status, 200, after)
        self.assertEqual(after["items"], before["items"], "the list never depended on the words")

    def test_the_checks_catch_a_route_that_decrypts(self):
        """The checks above tell the real route from one that decrypts. The real Store.line_shared, run under
        the same guards, passes them; the same route compiled from its own source with one change (its posts'
        SELECT also reads the words, and each is decrypted with the store's own cryptography library) is caught
        by each. If the real route's source drifts from the anchors below, this test fails and says so."""
        status, answer, called, wrong = self.guarded()
        self.assertEqual((status, called, wrong), (200, [], []), answer)

        source = textwrap.dedent(inspect.getsource(S.Store.line_shared))
        select = '"SELECT by_kind, by_id, attachments, links, created_at FROM line_post '
        unpack = "by_kind, by_id, attachments, links, at = row"
        for anchor in (select, unpack):
            self.assertEqual(source.count(anchor), 1, f"the real route no longer has {anchor!r}: update this test with it")
        indent = re.search(r"\n( *)" + re.escape(unpack), source).group(1)
        mutant = (source.replace(select, '"SELECT by_kind, by_id, attachments, links, text, created_at FROM line_post ')
                  .replace(unpack, f"by_kind, by_id, attachments, links, words, at = row\n{indent}fernet.Fernet(SEALED).decrypt((words or '').encode())"))
        scope = {**vars(S), "fernet": fernet, "SEALED": fernet.Fernet.generate_key()}
        exec(compile(mutant, S.__file__, "exec"), scope)
        with mock.patch.object(S.Store, "line_shared", scope["line_shared"]):
            status, answer, called, wrong = self.guarded()
        self.assertIn("Fernet.decrypt", called, "a decryption in the route is caught")
        self.assertTrue(any(w.startswith("reads words: SELECT by_kind, by_id, attachments, links, text") for w in wrong), wrong)
        self.assertIsNone(status, "the guard stops the route at its first decryption")


    def test_every_decryption_entry_point_is_guarded(self):
        """The guard covers every way the library decrypts, each called for real while it holds: Fernet's and
        MultiFernet's decrypt and decrypt_at_time, an AEAD's decrypt and decrypt_into, a cipher's decryptor and an
        RSA key's decrypt. And the SQL check knows every pgcrypto decryption, the bytea forms included."""
        for wanted in ((fernet.Fernet, "decrypt_at_time"), (fernet.MultiFernet, "decrypt_at_time"), (aead.AESGCM, "decrypt_into"),
                       (aead.ChaCha20Poly1305, "decrypt_into"), (rust_openssl.rsa.RSAPrivateKey, "decrypt")):
            self.assertIn(wanted, DECRYPTS)
        key = fernet.Fernet.generate_key()
        token = fernet.Fernet(key).encrypt(b"words")
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        sealed = private.public_key().encrypt(b"words", padding.PKCS1v15())
        uses = {
            "Fernet.decrypt": lambda: fernet.Fernet(key).decrypt(token),
            "Fernet.decrypt_at_time": lambda: fernet.Fernet(key).decrypt_at_time(token, 60, 0),
            "MultiFernet.decrypt": lambda: fernet.MultiFernet([fernet.Fernet(key)]).decrypt(token),
            "MultiFernet.decrypt_at_time": lambda: fernet.MultiFernet([fernet.Fernet(key)]).decrypt_at_time(token, 60, 0),
            "AESGCM.decrypt": lambda: aead.AESGCM(b"\0" * 16).decrypt(b"\0" * 12, b"\0" * 32, None),
            "AESGCM.decrypt_into": lambda: aead.AESGCM(b"\0" * 16).decrypt_into(b"\0" * 12, b"\0" * 32, None, bytearray(16)),
            "Cipher.decryptor": lambda: Cipher(algorithms.AES(b"\0" * 16), modes.CBC(b"\0" * 16)).decryptor(),
            "RSAPrivateKey.decrypt": lambda: private.decrypt(sealed, padding.OAEP(padding.MGF1(hashes.SHA256()), hashes.SHA256(), None)),
        }
        with contextlib.ExitStack() as stack:
            self.guard(stack)
            for name, use in uses.items():
                with self.subTest(name), self.assertRaises(Decrypted, msg=f"{name} is guarded"):
                    use()
        self.assertEqual(fernet.Fernet(key).decrypt(token), b"words", "the guard lifts after the read")
        for function in PGCRYPTO_DECRYPTS:
            with self.subTest(function):
                self.assertTrue(SQL_DECRYPT.search(f"SELECT {function}(text, 'k') FROM line_post"), function)
        self.assertIsNone(SQL_DECRYPT.search("SELECT by_kind, by_id, attachments, links, created_at FROM line_post"))

def load_tests(loader, tests, pattern):
    """This file's own tests, not the channel tests it builds on (those run in test_channels)."""
    suite = unittest.TestSuite()
    suite.addTests(Scope(name) for name in sorted(n for n in vars(Scope) if n.startswith("test_")))
    return suite


if __name__ == "__main__":
    unittest.main()
