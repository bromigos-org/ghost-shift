"""Before a call: the pre-call failure handler on its own (agentlib/precall.py;
docs/connections.md, "Before a call: a reconnect card").

The handler is called directly, with no automatic refresh and no shift
doctor. Its input is not a stand-in: every row comes from the broker's own
`connections.catalogue` (broker/connections.py), built by the real `Broker`
of broker/tests/test_broker.py `Case`, over a real `CredentialBook` and a
real `GoogleDesk`. A connection is revoked the way the broker itself learns
it: its desk notes a refusal with a sign-in reason into the book
(`CredentialBook.refused`), and the catalogue turns that into
`needs_signin` (connections.py `_state_of`). `post` is the only port, a
recorder of what the handler hands over.
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import precall

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for folder in (os.path.join(ROOT, "broker"), os.path.join(ROOT, "broker", "tests")):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import connections  # noqa: E402
import credentials  # noqa: E402
import google_desk  # noqa: E402
import test_broker  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class PreCallFailures(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.broker.book = credentials.CredentialBook(lambda: self.now)
        self.posted = []

    def post(self, card):
        self.posted.append(card)

    def google(self, account: str = "default"):
        """A Google account the business connected, as the broker's desk
        reads it from its folder (docs/google.md, "Several accounts")."""
        root = os.path.join(self.dir.name, "google")
        folder = os.path.join(root, "example" if account == "default" else f"example@{account}")
        os.makedirs(folder, exist_ok=True)
        for name, value in (("client_id", "client-id.apps.googleusercontent.com"), ("client_secret", "placeholder"),
                            ("refresh_token", "placeholder"), ("account", f"{account}@example.com"),
                            ("connected_at", "2026-11-30T10:00:00Z")):
            with open(os.path.join(folder, name), "w", encoding="ascii") as handle:
                handle.write(value)
        sites = google_desk.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"]}}}), {"example"})
        self.broker.google = google_desk.GoogleDesk(sites, root)

    def rows(self):
        return connections.catalogue(self.broker, "example")

    def state(self, connection):
        return {row["id"]: row["state"] for row in self.rows()}[connection]

    def test_one_revoked_google_sign_in_posts_one_reconnect_card(self):
        self.google()
        self.broker.book.ok("example", "google", "oauth_user")
        self.now += 60
        self.broker.book.refused("example", "google", "oauth_user", "consent_needed")
        self.assertEqual(self.state("google"), "needs_signin")

        cards = precall.handle(self.rows(), "example", self.post, cli="bromigos")

        self.assertEqual(len(self.posted), 1, self.posted)
        self.assertEqual(cards, self.posted)
        card = self.posted[0]
        self.assertEqual(card["kind"], "reconnect")
        self.assertEqual(card["connection"], "google")
        self.assertEqual(card["command"], "bromigos connect google --company example")
        self.assertEqual(card["reason"], "consent_needed")
        opening = card["opening"]
        self.assertTrue(opening.startswith("Before we start: Google Workspace needs signing in again"), opening)
        self.assertIn("`bromigos connect google --company example`", opening)

    def test_all_connections_valid_posts_nothing(self):
        self.google()
        self.broker.book.ok("example", "google", "oauth_user")
        self.broker.book.ok("example", "claude_1", "setup_token")
        # Only the connections the business has, each verified valid: the
        # rows of connections it never set up are left out, so every row the
        # handler gets is a valid connection.
        valid = [row for row in self.rows() if row["state"] == "connected"]
        self.assertTrue({"google", "claude_1", "claude_2"} <= {row["id"] for row in valid}, valid)
        self.assertTrue(all(row["state"] == "connected" for row in valid))

        self.assertEqual(precall.handle(valid, "example", self.post, cli="bromigos"), [])
        self.assertEqual(self.posted, [])

    def test_connections_never_set_up_post_nothing(self):
        """The whole catalogue, with the Claude accounts valid and Google, a
        connection the handler has a command for, never set up: a row the
        business never connected is not a revoked sign-in, so no card."""
        self.broker.book.ok("example", "claude_1", "setup_token")
        rows = self.rows()
        self.assertEqual(self.state("google"), "not_connected")
        self.assertEqual(self.state("claude_1"), "connected")
        self.assertNotIn(precall.REVOKED, {row["state"] for row in rows}, rows)
        self.assertEqual(precall.handle(rows, "example", self.post, cli="bromigos"), [])
        self.assertEqual(self.posted, [])

    def test_a_sign_in_good_again_after_its_refusal_posts_nothing(self):
        self.google()
        self.broker.book.refused("example", "google", "oauth_user", "consent_needed")
        self.now += 60
        self.broker.book.ok("example", "google", "oauth_user")
        self.assertEqual(self.state("google"), "connected")
        precall.handle(self.rows(), "example", self.post, cli="bromigos")
        self.assertEqual(self.posted, [])

    def test_a_refusal_no_sign_in_fixes_posts_nothing(self):
        """`refused` for another reason (the service was busy, say) is not a
        revoked sign-in: a reconnect would not fix it."""
        self.google()
        self.broker.book.refused("example", "google", "oauth_user", "google_unavailable")
        self.assertEqual(self.state("google"), "refused")
        precall.handle(self.rows(), "example", self.post, cli="bromigos")
        self.assertEqual(self.posted, [])

    def test_a_further_google_account_names_its_connection(self):
        self.google()
        self.google("nick")
        self.broker.book.refused("example", "google_nick", "oauth_user", "invalid_grant")
        self.assertEqual(self.state("google.nick"), "needs_signin")
        self.assertEqual(self.state("google"), "connected")
        precall.handle(self.rows(), "example", self.post, cli="bromigos")
        self.assertEqual([card["command"] for card in self.posted], ["bromigos connect google --company example --connection nick"])
        self.assertIn("Google Workspace (nick)", self.posted[0]["opening"])

    def test_a_revoked_claude_account_gets_its_rotate_command(self):
        self.broker.book.ok("example", "claude_2", "setup_token")
        self.now += 60
        self.broker.book.refused("example", "claude_2", "setup_token", "token_refused")
        self.assertEqual(self.state("claude_2"), "needs_signin")
        precall.handle(self.rows(), "example", self.post, cli="bromigos")
        self.assertEqual([(card["connection"], card["command"]) for card in self.posted],
                         [("claude_2", "bromigos connect claude --rotate 2")])
        self.assertTrue(self.posted[0]["opening"].startswith("Before we start: Claude account 2 needs signing in again"))

    def test_a_revoked_connection_the_call_does_not_need_posts_nothing(self):
        self.broker.book.refused("example", "claude_2", "setup_token", "token_refused")
        precall.handle(self.rows(), "example", self.post, needed=("google", "claude_1"), cli="bromigos")
        self.assertEqual(self.posted, [])

    def test_only_google_and_claude_connections_have_a_reconnect_command(self):
        """No card names a fix it cannot give: a row with no single
        `bromigos connect` command for a sign-in posts nothing."""
        for connection in ("plane", "linear", "github", "mail", "seat_sso", "claude", "google.", "google_nick", "claude_0"):
            self.assertIsNone(precall.reconnect_command("example", connection, cli="bromigos"), connection)
            self.assertIsNone(precall.card_for("example", {"id": connection, "name": connection, "state": "needs_signin"}, cli="bromigos"), connection)
        self.assertIsNone(precall.reconnect_command("Not A Company", "google", cli="bromigos"))

    def test_the_command_is_given_in_the_business_tool_it_is_passed(self):
        """The engine names no business's tool: the caller passes it, and one
        that is not a plain word gives no command, so no card."""
        self.assertEqual(precall.reconnect_command("example", "claude_3", cli="othertool"), "othertool connect claude --rotate 3")
        for cli in ("", "Two Words", "rm;x", None):
            self.assertIsNone(precall.reconnect_command("example", "google", cli=cli), cli)

    def test_a_post_that_fails_is_not_hidden(self):
        self.broker.book.refused("example", "claude_1", "setup_token", "token_refused")

        def refuse(card):
            raise RuntimeError("store refused the card")

        with self.assertRaises(RuntimeError):
            precall.handle(self.rows(), "example", refuse, cli="bromigos")

    def test_the_handler_needs_no_refresh_and_no_doctor(self):
        """It is separated, by what it does: given the rows, it posts the
        reconnect card without asking the broker anything, without asking
        the Google desk to forget or mint a token or read (what a refresh
        does), leaves the broker's credential book as it was, and loads
        neither the refresh code nor the shift doctor when called."""
        self.google()
        self.broker.book.ok("example", "google", "oauth_user")
        self.now += 60
        self.broker.book.refused("example", "google", "oauth_user", "consent_needed")
        rows = self.rows()
        before = self.broker.credentials("example")

        touched = []

        def tripwire(name):
            def call(*args, **kwargs):
                touched.append(name)
                raise AssertionError(f"the pre-call handler reached {name}")
            return call

        desk = self.broker.google
        originals = {"credentials": self.broker.credentials}
        self.broker.credentials = tripwire("broker.credentials")
        for name in ("forget_token", "read", "_token"):
            originals[name] = getattr(desk, name)
            setattr(desk, name, tripwire(f"google.{name}"))
        try:
            precall.handle(rows, "example", self.post, cli="bromigos")
        finally:
            self.broker.credentials = originals.pop("credentials")
            for name, method in originals.items():
                setattr(desk, name, method)

        self.assertEqual(touched, [])
        self.assertEqual([card["connection"] for card in self.posted], ["google"])
        self.assertEqual(self.broker.credentials("example"), before, "nothing was refreshed or noted")
        self.assertEqual(self.state("google"), "needs_signin")

        # Calling it, in a fresh interpreter, loads neither the refresh nor the doctor.
        self.assertEqual(loaded_by_handle(os.path.join(ROOT, "scripts")), ["agentlib.precall"])

    def test_the_no_doctor_check_catches_a_handler_that_loads_the_doctor(self):
        """The check above can fail: run on a copy of precall.py whose
        `handle` imports the shift doctor lazily (no change to the module's
        own imports), it reports `agentlib.doctor` loaded."""
        with tempfile.TemporaryDirectory() as scripts:
            os.makedirs(os.path.join(scripts, "agentlib"))
            with open(os.path.join(ROOT, "scripts", "agentlib", "precall.py"), encoding="utf-8") as handle:
                source = handle.read()
            marker = '    wanted = None if needed is None else set(needed)\n'
            self.assertIn(marker, source)
            with open(os.path.join(scripts, "agentlib", "precall.py"), "w", encoding="utf-8") as handle:
                handle.write(source.replace(marker, "    from agentlib import doctor  # noqa: F401\n" + marker, 1))
            with open(os.path.join(scripts, "agentlib", "doctor.py"), "w", encoding="utf-8") as handle:
                handle.write("")
            self.assertEqual(loaded_by_handle(scripts), ["agentlib.doctor", "agentlib.precall"])


def loaded_by_handle(scripts: str) -> list:
    """The agentlib modules (and the broker's refresh and doctor modules)
    loaded in a fresh interpreter after calling `precall.handle` from
    `scripts` with one revoked row; the call must post exactly one card."""
    script = ("import sys; sys.path.insert(0, sys.argv[1]); from agentlib import precall; posted = []; "
              "precall.handle([{'id': 'claude_1', 'name': 'Claude account 1', 'state': 'needs_signin'}], 'example', posted.append, cli='bromigos'); "
              "assert len(posted) == 1, posted; "
              "print(sorted(m for m in sys.modules if m.startswith('agentlib.') or m in ('doctor', 'callrefresh', 'broker', 'connections', 'credentials', 'google_desk')))")
    out = subprocess.run([sys.executable, "-I", "-c", script, scripts], capture_output=True, text=True, check=True).stdout
    return ast.literal_eval(out.strip())

if __name__ == "__main__":
    unittest.main()
