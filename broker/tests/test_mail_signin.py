"""Mail as an opt-in on the Google connection (docs/google.md, "Mail";
docs/connections.md, "Mail"): the two Gmail scopes beside the base list,
never the full-mail scope; the mail marking inside `customer_data`, parsed
strictly; and the Connections list's mail rows, from the scopes Google says
each token was granted, never from a stored field and never assumed.
Google is a stand-in token endpoint; nothing here reaches Google."""

import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import connections  # noqa: E402
import credentials  # noqa: E402
import google_desk as gd  # noqa: E402
import test_broker  # noqa: E402

BASE = ("openid", "email", "https://www.googleapis.com/auth/calendar", "https://www.googleapis.com/auth/drive",
        "https://www.googleapis.com/auth/meetings.space.readonly", "https://www.googleapis.com/auth/meetings.space.created")
MAIL = ("https://www.googleapis.com/auth/gmail.modify", "https://www.googleapis.com/auth/gmail.settings.basic")
GRANTED_BASE = "openid https://www.googleapis.com/auth/userinfo.email " + " ".join(BASE[2:])
SECRET = "client-s3cr3t-value"
REFRESH = "1//refresh-s3cr3t-value"


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class TokenEndpoint:
    """Google's token endpoint for a refresh: an access token and the scopes
    the sign-in granted (`scope`), per refresh token."""

    def __init__(self, scope_by_refresh: dict):
        self.scope_by_refresh, self.calls, self.error = scope_by_refresh, [], None

    def __call__(self, method, url, headers, body, timeout):
        assert url == gd.TOKEN_URL, url
        form = dict(urllib.parse.parse_qsl(body.decode()))
        self.calls.append(form["refresh_token"])
        if self.error:
            return 400, {}, json.dumps({"error": self.error}).encode()
        answer = {"access_token": "ya29.access-" + "a" * 20, "expires_in": 3599, "token_type": "Bearer"}
        scope = self.scope_by_refresh.get(form["refresh_token"])
        if scope is not None:
            answer["scope"] = scope
        return 200, {"Content-Type": "application/json"}, json.dumps(answer).encode()


def account(directory: str, folder: str, refresh: str = REFRESH, **files) -> None:
    os.makedirs(os.path.join(directory, folder), exist_ok=True)
    for name, value in dict({"client_id": "1234-abc.apps.googleusercontent.com", "client_secret": SECRET, "refresh_token": refresh}, **files).items():
        with open(os.path.join(directory, folder, name), "w", encoding="utf-8") as handle:
            handle.write(value)


def make_desk(directory: str, endpoint) -> gd.GoogleDesk:
    sites = gd.parse_google_config(json.dumps({"businesses": {"example": {"own_domains": ["example.com"]}}}), {"example"})
    return gd.GoogleDesk(sites, directory, send=endpoint, monotonic=lambda: 1000.0)


class Scopes(unittest.TestCase):
    def test_the_base_list_is_unchanged_and_mail_is_apart(self):
        self.assertEqual(gd.SCOPES, BASE, "a company that does not opt in is asked exactly what it was")
        self.assertEqual(gd.MAIL_SCOPES, MAIL)
        self.assertFalse(set(gd.MAIL_SCOPES) & set(gd.SCOPES), "never asked of a company that does not opt in")

    def test_the_full_mail_scope_is_never_asked(self):
        self.assertEqual(gd.NEVER_SCOPES, ("https://mail.google.com/",))
        for scope in gd.SCOPES + gd.MAIL_SCOPES:
            self.assertNotEqual(scope, "https://mail.google.com/")
            self.assertFalse(scope.rstrip("/").endswith("mail.google.com"), scope)


class Marking(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.desk = make_desk(self.tmp.name, TokenEndpoint({}))

    def mark(self, value) -> None:
        account(self.tmp.name, "example", customer_data=value if isinstance(value, str) else json.dumps(value))

    def test_absent_is_no_mail_marking_as_today(self):
        for value in ({"none": True}, {"folders": ["1AbCdEf"]}):
            self.mark(value)
            self.assertEqual(self.desk.marking("example"), value, "the marking reads as it did")
            self.assertIsNone(self.desk.mail_marking("example"))

    def test_the_mail_marking_rides_inside_customer_data(self):
        self.mark({"none": True, "mail": {"domains": ["customer.example"], "addresses": ["jane@customer.example"], "labels": ["Customers/Acme"]}})
        self.assertEqual(self.desk.mail_marking("example"), {"domains": ["customer.example"], "addresses": ["jane@customer.example"],
                                                             "labels": ["Customers/Acme"]})
        site = self.desk.site_for("example")
        self.assertEqual((site.customer_folders, site.customer_labels), (frozenset(), frozenset()), "mail's marking is not Drive's")
        self.mark({"folders": ["1AbCdEf"], "mail": {"domains": [], "addresses": [], "labels": []}})
        self.assertEqual(self.desk.mail_marking("example"), {"domains": [], "addresses": [], "labels": []}, "empty lists: no customer mail")
        self.assertEqual(self.desk.site_for("example").customer_folders, frozenset({"1AbCdEf"}))

    def test_another_shape_is_no_marking_at_all(self):
        for value in ({"none": True, "mail": {"senders": ["x"]}}, {"none": True, "mail": {"domains": "customer.example"}},
                      {"none": True, "mail": {"domains": ["Customer.EXAMPLE"]}}, {"none": True, "mail": {"addresses": ["not an address"]}},
                      {"none": True, "mail": ["customer.example"]}, {"mail": {"domains": []}}, {"none": True, "mail": {"labels": [" padded"]}}):
            self.mark(value)
            self.assertIsNone(self.desk.marking("example"), value)
            with self.assertRaises(gd.GoogleError):
                self.desk.site_for("example")


class Granted(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.endpoint = TokenEndpoint({REFRESH: GRANTED_BASE, "1//nick-refresh": GRANTED_BASE + " " + " ".join(MAIL)})
        account(self.tmp.name, "example", customer_data='{"none":true}')
        account(self.tmp.name, "example@nick", refresh="1//nick-refresh", customer_data=json.dumps({"none": True, "mail": {"domains": []}}))
        self.desk = make_desk(self.tmp.name, self.endpoint)

    def test_not_known_until_google_says(self):
        self.assertIsNone(self.desk.mail_connected("example"))
        self.assertIsNone(self.desk.mail_connected("example", "nick"))
        self.assertEqual(self.endpoint.calls, [], "nothing asked of Google yet")

    def test_learned_from_the_token_answer(self):
        self.desk.learn_scopes("example")
        self.assertEqual(sorted(self.endpoint.calls), ["1//nick-refresh", REFRESH], "one token per account")
        self.assertIs(self.desk.mail_connected("example"), False)
        self.assertIs(self.desk.mail_connected("example", "nick"), True)
        self.desk.learn_scopes("example")
        self.assertEqual(len(self.endpoint.calls), 2, "known: not asked again")

    def test_one_of_the_two_is_not_mail(self):
        self.endpoint.scope_by_refresh[REFRESH] = GRANTED_BASE + " " + MAIL[0]
        self.desk.learn_scopes("example")
        self.assertIs(self.desk.mail_connected("example"), False, "both or not connected")

    def test_an_answer_without_scope_stays_unknown_and_is_tried_later(self):
        self.endpoint.scope_by_refresh.pop(REFRESH)
        self.desk.learn_scopes("example")
        self.assertIsNone(self.desk.mail_connected("example"), "never assumed")
        calls = len(self.endpoint.calls)
        self.desk.learn_scopes("example")
        self.assertEqual(len(self.endpoint.calls), calls, "not again before LEARN_AGAIN_SECONDS")

    def test_consent_revoked_forgets_what_was_granted(self):
        self.desk.learn_scopes("example")
        self.desk._tokens.clear()
        self.endpoint.error = "invalid_grant"
        with self.assertRaises(gd.GoogleError):
            self.desk._token("example@nick")
        self.assertIsNone(self.desk.mail_connected("example", "nick"))


class Rows(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.broker.book = credentials.CredentialBook(lambda: self.now)
        self.folder = os.path.join(self.dir.name, "google")
        self.endpoint = TokenEndpoint({REFRESH: GRANTED_BASE})
        account(self.folder, "example", customer_data='{"none":true}', account="admin@example.com", connected_at="2026-12-01T10:00:00Z")
        self.broker.google = make_desk(self.folder, self.endpoint)

    def rows(self):
        return {row["id"]: row for row in connections.catalogue(self.broker, "example")}

    def test_not_known_yet_until_the_broker_hears_from_google(self):
        row = self.rows()["mail"]
        self.assertEqual(row["state"], "not_connected")
        self.assertIn("Not known yet", row["detail"])
        self.assertEqual(self.endpoint.calls, [], "the catalogue itself calls nothing")

    def test_without_mail_it_says_how_to_connect(self):
        self.broker.google.learn_scopes("example")
        row = self.rows()["mail"]
        self.assertEqual((row["state"], row["connect"]), ("not_connected", "oauth"))
        self.assertIn("--mail", row["needs"])

    def test_with_mail_each_account_has_its_row(self):
        self.endpoint.scope_by_refresh[REFRESH] = GRANTED_BASE + " " + " ".join(MAIL)
        account(self.folder, "example", customer_data=json.dumps({"none": True, "mail": {"domains": ["customer.example"]}}),
                account="admin@example.com", connected_at="2026-12-01T10:00:00Z")
        account(self.folder, "example@nick", refresh="1//nick-refresh", customer_data='{"none":true}', account="nick@example.com")
        self.broker.google.learn_scopes("example")
        rows = self.rows()
        row = rows["mail"]
        self.assertEqual((row["state"], row["as_whom"], row["outward"], row["customer_data"], row["since"]),
                         ("connected", "admin@example.com", False, "marked", "2026-12-01T10:00:00Z"))
        self.assertEqual(row["detail"], "Email (admin@example.com): connected, read, organise and draft; drafts only, never sends (a founder's `bromigos mail switch` sets ask or auto).")
        self.assertNotIn("mail.nick", rows, "nick's sign-in did not include mail")
        self.assertEqual(set(row), set(connections.entry("x", "mail", "x", "google", "connected")), "the row's shape is every row's")
        for value in (REFRESH, SECRET):
            self.assertNotIn(value, json.dumps(rows))

    def test_a_further_account_with_mail_is_mail_dot_name(self):
        self.endpoint.scope_by_refresh["1//nick-refresh"] = GRANTED_BASE + " " + " ".join(MAIL)
        account(self.folder, "example@nick", refresh="1//nick-refresh", customer_data=json.dumps({"none": True, "mail": {}}), account="nick@example.com")
        self.broker.google.learn_scopes("example")
        rows = self.rows()
        self.assertNotIn("mail", rows, "the default account has no mailbox here; nick's row stands for mail")
        row = rows["mail.nick"]
        self.assertEqual((row["name"], row["state"], row["as_whom"]), ("Email (nick)", "connected", "nick@example.com"))
        self.assertEqual(row["detail"], "Email (nick@example.com): connected, read, organise and draft; drafts only, never sends (a founder's `bromigos mail switch` sets ask or auto).")

    def test_the_store_takes_the_mail_rows(self):
        """The store's allowlist (sessions/connection_feed.py ENTRY) refuses a key it does not know."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sessions"))
        import connection_feed  # noqa: E402
        self.endpoint.scope_by_refresh[REFRESH] = GRANTED_BASE + " " + " ".join(MAIL)
        self.broker.google.learn_scopes("example")
        for row in self.rows().values():
            if row["group"] == "mail":
                self.assertFalse(set(row) - set(connection_feed.ENTRY), row["id"])

    def test_the_reporter_learns_before_it_builds(self):
        token_file = os.path.join(self.dir.name, "writer")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" * 40)
        sent = []

        def send(url, headers, body, timeout):
            sent.append((headers["Session-Tenant"], json.loads(body)))
            return 200, json.dumps({"receipts": [{"status": "appended"}]}).encode()

        self.endpoint.scope_by_refresh[REFRESH] = GRANTED_BASE + " " + " ".join(MAIL)
        self.broker.sessions = broker.SessionsRelay("http://store:8091/v1/append", token_file, send)
        connections.Reporter(self.broker).send_once()
        entries = next(b for tenant, b in sent if tenant == "example")["events"][0]["payload"]["entries"]
        mail = next(e for e in entries if e["id"] == "mail")
        self.assertEqual(mail["state"], "connected")


if __name__ == "__main__":
    unittest.main()
