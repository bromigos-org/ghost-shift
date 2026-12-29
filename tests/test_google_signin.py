"""The founder's one sign-in (scripts/google_signin.py; docs/google.md,
"Signing in"): Google's consent page through the loopback flow with PKCE,
the refresh token checked (every permission, the business's own account,
no time limit) and written straight into the secret store, never printed.
Stand-ins for Google's token endpoint and for Vault on 127.0.0.1; no real
account, no browser."""

import base64
import contextlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))

import google_signin  # noqa: E402

# The KV mount and a neutral entry, apart, so this file holds no store path.
MOUNT, ENTRY = "secret", "lab-a/google/example"

REFRESH = "1//refresh-" + "z" * 40
CLIENT = {"installed": {"client_id": "1234-abc.apps.googleusercontent.com", "client_secret": "GOCSPX-" + "c" * 28}}
ALL = " ".join(s if s != "email" else "https://www.googleapis.com/auth/userinfo.email" for s in google_signin.SCOPES)


def id_token(email, hosted):
    part = base64.urlsafe_b64encode(json.dumps({"email": email, "hd": hosted}).encode()).rstrip(b"=").decode()
    return f"eyJhbGciOiJSUzI1NiJ9.{part}.c2ln"


class Fakes(http.server.ThreadingHTTPServer):
    """Vault's KV v2 and Google's token endpoint, on one port."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.kv, self.version, self.exchanges, self.paths = {}, 0, [], []
        self.answer = {"access_token": "ya29.x", "expires_in": 3599, "refresh_token": REFRESH, "scope": ALL, "id_token": id_token("a@example.com", "example.com")}

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def reply(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        assert self.headers["X-Vault-Token"] == "hvs.test-token-xxxx"
        self.server.paths.append(self.path)
        if not self.server.version:
            return self.reply(404, {"errors": []})
        return self.reply(200, {"data": {"data": self.server.kv, "metadata": {"version": self.server.version}}})

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/token":
            self.server.exchanges.append(dict(urllib.parse.parse_qsl(body.decode())))
            return self.reply(200, self.server.answer)
        self.server.paths.append(self.path)
        sent = json.loads(body)
        if sent["options"]["cas"] != self.server.version:
            return self.reply(400, {"errors": ["check-and-set parameter did not match"]})
        self.server.kv, self.server.version = sent["data"], self.server.version + 1
        return self.reply(200, {"data": {"version": self.server.version}})


class SignIn(unittest.TestCase):
    def setUp(self):
        self.fakes = Fakes()
        threading.Thread(target=self.fakes.serve_forever, daemon=True).start()
        self.addCleanup(self.fakes.server_close)
        self.addCleanup(self.fakes.shutdown)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client_file = os.path.join(self.tmp.name, "client.json")
        with open(self.client_file, "w") as handle:
            json.dump(CLIENT, handle)
        self.env = {"VAULT_ADDR": self.fakes.url, "VAULT_TOKEN": "hvs.test-token-xxxx"}
        self.opened = []
        self.consent = {}

    def browser(self, url):
        """A person who signs in and allows: Google redirects to the loopback address."""
        self.opened.append(url)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        answer = {"state": query["state"], **({"code": "4/code-xyz"} if "error" not in self.consent else {}), **self.consent}
        threading.Thread(target=lambda: urllib.request.urlopen(query["redirect_uri"] + "?" + urllib.parse.urlencode(answer), timeout=10).read(),
                         daemon=True).start()
        return True

    def run_signin(self, *extra, path=None, customer=("--customer-data", "none")):
        out, err = io.StringIO(), io.StringIO()
        old = dict(os.environ)
        os.environ.update(self.env)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = google_signin.main(["--vault-path", ENTRY if path is None else path, "--domain", "example.com", *customer, *extra],
                                          open_browser=self.browser, auth_url="https://accounts.example.invalid/auth", token_url=self.fakes.url + "/token")
        finally:
            os.environ.clear()
            os.environ.update(old)
        return code, out.getvalue() + err.getvalue()

    def test_no_sign_in_without_the_customer_data_answer(self):
        code, printed = self.run_signin("--client-file", self.client_file, customer=())
        self.assertEqual(code, 1)
        self.assertIn("customers' material", printed)
        self.assertNotIn("refresh_token", self.fakes.kv)
        code, _printed = self.run_signin("--client-file", self.client_file, customer=("--customer-data", '{"folders": ["../x"]}'))
        self.assertEqual(code, 1)
        code, printed = self.run_signin("--client-file", self.client_file, customer=("--customer-data", '{"folders": ["1Customers"]}'))
        self.assertEqual(code, 0, printed)
        self.assertEqual(self.fakes.kv["customer_data"], '{"folders":["1Customers"]}')

    def test_the_first_sign_in_stores_the_client_and_the_token_and_prints_neither(self):
        code, printed = self.run_signin("--client-file", self.client_file)
        self.assertEqual(code, 0, printed)
        connected = self.fakes.kv.pop("connected_at")
        self.assertRegex(connected, r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$")
        self.assertEqual(self.fakes.kv, {"client_id": CLIENT["installed"]["client_id"], "client_secret": CLIENT["installed"]["client_secret"],
                                         "refresh_token": REFRESH, "account": "a@example.com", "customer_data": '{"none":true}'})
        for value in (REFRESH, CLIENT["installed"]["client_secret"], "4/code-xyz"):
            self.assertNotIn(value, printed)
        self.assertIn("Signed in as a@example.com", printed)
        (url,) = self.opened
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.assertEqual(query["scope"].split(), list(google_signin.SCOPES))
        self.assertEqual((query["code_challenge_method"], query["access_type"], query["prompt"], query["hd"]), ("S256", "offline", "consent", "example.com"))
        self.assertTrue(query["redirect_uri"].startswith("http://127.0.0.1:"), "the loopback flow")
        (sent,) = self.fakes.exchanges
        self.assertEqual(base64.urlsafe_b64encode(__import__("hashlib").sha256(sent["code_verifier"].encode()).digest()).rstrip(b"=").decode(),
                         query["code_challenge"], "PKCE: the verifier matches the challenge")

    def test_the_lab_s_path_with_or_without_the_mount_is_one_entry(self):
        self.assertEqual(google_signin.entry(MOUNT, ENTRY), (MOUNT, ENTRY))
        self.assertEqual(google_signin.entry(MOUNT, f"{MOUNT}/{ENTRY}"), (MOUNT, ENTRY))
        code, printed = self.run_signin("--client-file", self.client_file)
        self.assertEqual(code, 0, printed)
        self.assertEqual(set(self.fakes.paths), {f"/v1/{MOUNT}/data/{ENTRY}"}, "the lab's KV mount, `secret`")
        self.fakes.paths.clear()
        code, printed = self.run_signin(path=f"{MOUNT}/{ENTRY}")
        self.assertEqual(code, 0, printed)
        self.assertEqual(set(self.fakes.paths), {f"/v1/{MOUNT}/data/{ENTRY}"})
        self.assertIn("within 10 minutes; nothing needs restarting", printed)
        self.assertEqual(self.run_signin(path="secret")[0], 1, "the mount alone names no entry")

    def test_the_entry_s_prefix_shown_is_the_business_s_own(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "vault-paths.json")
            for text, prefix in (('{"google": "lab-a/google/"}', "lab-a/google"), ('{"accounts": "lab-a/accounts"}', "fleet/google"),
                                 ("{", "fleet/google"), ('{"google": "../up"}', "fleet/google")):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
                self.assertEqual(google_signin.vault_prefix("google", "fleet/google", path), prefix, text)
        self.assertEqual(google_signin.vault_prefix("google", "fleet/google", "/nonexistent/vault-paths.json"), "fleet/google")
        self.assertEqual(google_signin.GOOGLE_ENTRY, google_signin.vault_prefix("google", "fleet/google") + "/<business>")
        code, printed = self.run_signin(path="secret")
        self.assertEqual(code, 1)
        self.assertIn(google_signin.GOOGLE_ENTRY, printed, "the refusal shows where the entry is")

    def test_no_vault_token_says_to_use_your_own(self):
        self.env = {"VAULT_ADDR": self.fakes.url, "VAULT_TOKEN": ""}
        with mock.patch.object(google_signin.os.path, "expanduser", return_value="/nonexistent/.vault-token"):
            code, printed = self.run_signin("--client-file", self.client_file)
        self.assertEqual(code, 1)
        self.assertIn("set VAULT_TOKEN to your own Vault token", printed)
        self.assertNotIn("vault login", printed)

    def test_signing_in_again_reads_the_client_from_the_store(self):
        self.run_signin("--client-file", self.client_file)
        self.fakes.answer = dict(self.fakes.answer, refresh_token="1//second-" + "y" * 40)
        code, printed = self.run_signin()
        self.assertEqual(code, 0, printed)
        self.assertEqual(self.fakes.kv["refresh_token"], "1//second-" + "y" * 40)
        self.assertEqual(self.fakes.kv["client_id"], CLIENT["installed"]["client_id"], "the rest of the entry is kept")

    def test_an_unticked_permission_is_refused_and_nothing_is_stored(self):
        self.fakes.answer = dict(self.fakes.answer, scope="openid https://www.googleapis.com/auth/calendar")
        code, printed = self.run_signin("--client-file", self.client_file)
        self.assertEqual(code, 1)
        self.assertIn("tick every box", printed)
        self.assertIn("drive", printed)
        self.assertNotIn("refresh_token", self.fakes.kv)

    def test_another_account_is_refused(self):
        self.fakes.answer = dict(self.fakes.answer, id_token=id_token("me@consumer.example", ""))
        code, printed = self.run_signin("--client-file", self.client_file)
        self.assertEqual(code, 1)
        self.assertIn("business's own Google account", printed)
        self.assertNotIn("refresh_token", self.fakes.kv)

    def test_time_limited_access_is_refused(self):
        self.fakes.answer = dict(self.fakes.answer, refresh_token_expires_in=86400)
        self.assertEqual(self.run_signin("--client-file", self.client_file)[0], 1)

    def test_a_person_who_says_no(self):
        self.consent = {"error": "access_denied"}
        code, printed = self.run_signin("--client-file", self.client_file)
        self.assertEqual(code, 1)
        self.assertIn("you chose not to allow access", printed)
        self.assertEqual(self.fakes.exchanges, [])

    def test_no_client_yet_says_what_to_do(self):
        code, printed = self.run_signin()
        self.assertEqual(code, 1)
        self.assertIn("--client-file", printed)

    def test_a_web_client_file_is_refused(self):
        with open(self.client_file, "w") as handle:
            json.dump({"web": CLIENT["installed"]}, handle)
        code, printed = self.run_signin("--client-file", self.client_file)
        self.assertEqual(code, 1)
        self.assertIn("Desktop app", printed)

    def test_the_scopes_are_the_brokers(self):
        import google_desk
        self.assertEqual(google_signin.SCOPES, google_desk.SCOPES)

    # -- mail, an opt-in (docs/google.md, "Mail")

    def test_without_mail_the_sign_in_asks_exactly_what_it_did(self):
        """Byte for byte: the consent address's scope and the every-permission check."""
        code, printed = self.run_signin("--client-file", self.client_file)
        self.assertEqual(code, 0, printed)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.opened[0]).query))
        self.assertEqual(query["scope"], "openid email https://www.googleapis.com/auth/calendar https://www.googleapis.com/auth/drive "
                                         "https://www.googleapis.com/auth/meetings.space.readonly https://www.googleapis.com/auth/meetings.space.created")
        self.assertNotIn("gmail", self.opened[0])
        self.assertEqual(self.fakes.kv["customer_data"], '{"none":true}')
        refresh, _email = google_signin.check(self.fakes.answer, "example.com")
        self.assertEqual(refresh, REFRESH, "the base grant passes, without Gmail")
        self.assertEqual(google_signin.scopes(), google_signin.SCOPES)

    def test_with_mail_two_more_and_both_must_be_allowed(self):
        marking = '{"none": true, "mail": {"domains": ["Customer.example"], "addresses": [], "labels": ["Customers/Acme"]}}'
        self.fakes.answer = dict(self.fakes.answer, scope=ALL + " https://www.googleapis.com/auth/gmail.modify")
        code, printed = self.run_signin("--client-file", self.client_file, "--mail", customer=("--customer-data", marking))
        self.assertEqual(code, 1)
        self.assertIn("gmail.settings.basic", printed)
        self.assertNotIn("refresh_token", self.fakes.kv)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.opened[0]).query))
        self.assertEqual(query["scope"].split(), list(google_signin.SCOPES) + ["https://www.googleapis.com/auth/gmail.modify",
                                                                               "https://www.googleapis.com/auth/gmail.settings.basic"])
        self.fakes.answer = dict(self.fakes.answer, scope=ALL + " " + " ".join(google_signin.MAIL_SCOPES))
        code, printed = self.run_signin("--mail", customer=("--customer-data", marking))
        self.assertEqual(code, 0, printed)
        self.assertEqual(json.loads(self.fakes.kv["customer_data"]),
                         {"none": True, "mail": {"domains": ["customer.example"], "addresses": [], "labels": ["Customers/Acme"]}})
        self.assertEqual(set(self.fakes.kv), {"client_id", "client_secret", "refresh_token", "account", "customer_data", "connected_at"},
                         "nothing new is stored: the mailbox is known from Google's own answer")

    def test_with_mail_the_customer_mail_question_is_answered(self):
        for customer in (("--customer-data", "none"), ("--customer-data", '{"none": true}'), ("--customer-data", '{"none": true, "mail": {"senders": []}}'),
                         ("--customer-data", '{"none": true, "mail": {"addresses": ["not an address"]}}')):
            code, printed = self.run_signin("--client-file", self.client_file, "--mail", customer=customer)
            self.assertEqual(code, 1, customer)
            self.assertIn("whose mail is customers'", printed)
        self.assertEqual(self.fakes.exchanges, [], "nothing asked of Google")

    def test_the_full_mail_scope_can_never_be_asked(self):
        for mail in (False, True):
            self.assertNotIn("https://mail.google.com/", google_signin.scopes(mail))
            url = google_signin.consent_url("1234-abc.apps.googleusercontent.com", "http://127.0.0.1:1/", "c", "s", mail=mail)
            self.assertNotIn("mail.google.com", urllib.parse.unquote(url))
        with mock.patch.object(google_signin, "MAIL_SCOPES", google_signin.MAIL_SCOPES + ("https://mail.google.com/",)):
            with self.assertRaises(AssertionError):
                google_signin.scopes(True)

    def test_the_three_lists_are_in_step(self):
        """broker/google_desk.py, scripts/google_signin.py and sessions/connect.py
        (read from its source: the store's image is not importable here)."""
        import ast
        import google_desk
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "sessions", "connect.py"), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        found = {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                 and node.targets[0].id in ("GOOGLE_SCOPES", "GOOGLE_MAIL_SCOPES", "NEVER_SCOPES")}
        self.assertEqual(found["GOOGLE_SCOPES"], google_signin.SCOPES)
        self.assertEqual(found["GOOGLE_MAIL_SCOPES"], google_signin.MAIL_SCOPES)
        self.assertEqual(google_desk.MAIL_SCOPES, google_signin.MAIL_SCOPES)
        self.assertEqual(found["NEVER_SCOPES"], google_signin.NEVER_SCOPES)
        self.assertEqual(google_desk.NEVER_SCOPES, google_signin.NEVER_SCOPES)
        self.assertEqual(google_signin.MAIL_SCOPES, ("https://www.googleapis.com/auth/gmail.modify", "https://www.googleapis.com/auth/gmail.settings.basic"))


class PathFakes(http.server.ThreadingHTTPServer):
    """Vault's KV v2 with one entry per path (and DELETE), and Google's token
    endpoint: for a business's further accounts."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), PathHandler)
        self.entries, self.deleted, self.exchanges = {}, [], []
        self.answer = {"access_token": "ya29.x", "expires_in": 3599, "refresh_token": REFRESH, "scope": ALL, "id_token": id_token("nick@example.com", "example.com")}

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class PathHandler(Handler):
    def do_GET(self):  # noqa: N802
        held = self.server.entries.get(self.path)
        if held is None:
            return self.reply(404, {"errors": []})
        return self.reply(200, {"data": {"data": held[0], "metadata": {"version": held[1]}}})

    def do_DELETE(self):  # noqa: N802
        self.server.deleted.append(self.path)
        self.server.entries.pop(self.path, None)
        return self.reply(204, {})

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/token":
            self.server.exchanges.append(dict(urllib.parse.parse_qsl(body.decode())))
            return self.reply(200, self.server.answer)
        sent = json.loads(body)
        version = self.server.entries.get(self.path, ({}, 0))[1]
        if sent["options"]["cas"] != version:
            return self.reply(400, {"errors": ["check-and-set parameter did not match"]})
        self.server.entries[self.path] = (sent["data"], version + 1)
        return self.reply(200, {"data": {"version": version + 1}})


DEFAULT_ENTRY = f"/v1/{MOUNT}/data/{ENTRY}"
NICK_ENTRY = DEFAULT_ENTRY + "/nick"


class FurtherAccounts(unittest.TestCase):
    """docs/google.md, "Several accounts": `--connection`, the same client and
    domain check, its own marking and `--use`, asked before replacing, removed."""

    browser, run_signin = SignIn.browser, SignIn.run_signin

    def setUp(self):
        self.opened, self.consent = [], {}
        self.fakes = PathFakes()
        threading.Thread(target=self.fakes.serve_forever, daemon=True).start()
        self.addCleanup(self.fakes.server_close)
        self.addCleanup(self.fakes.shutdown)
        self.env = {"VAULT_ADDR": self.fakes.url, "VAULT_TOKEN": "hvs.test-token-xxxx"}
        self.fakes.entries[DEFAULT_ENTRY] = ({"client_id": CLIENT["installed"]["client_id"], "client_secret": CLIENT["installed"]["client_secret"],
                                              "refresh_token": "1//admin-" + "a" * 40, "account": "admin@example.com"}, 3)

    def test_a_founders_own_account_beside_the_default(self):
        code, printed = self.run_signin("--connection", "nick", "--use", "meeting", customer=("--customer-data", '{"folders": ["1Own"]}'))
        self.assertEqual(code, 0, printed)
        self.assertIn("more than company material", printed)
        held = self.fakes.entries[NICK_ENTRY][0]
        self.assertEqual((held["account"], held["use"], held["customer_data"], held["client_id"]),
                         ("nick@example.com", "meeting", '{"folders":["1Own"]}', CLIENT["installed"]["client_id"]), "the same client as the default")
        self.assertEqual(self.fakes.entries[DEFAULT_ENTRY][0]["account"], "admin@example.com", "the default account untouched")
        self.assertNotIn(REFRESH, printed)

    def test_the_same_domain_check(self):
        self.fakes.answer = dict(self.fakes.answer, id_token=id_token("nick@consumer.example", ""))
        code, printed = self.run_signin("--connection", "nick")
        self.assertEqual(code, 1)
        self.assertIn("not one of example.com's", printed)
        self.assertNotIn(NICK_ENTRY, self.fakes.entries)

    def test_a_connected_name_asks_before_replacing(self):
        self.fakes.entries[NICK_ENTRY] = ({"refresh_token": "1//old-" + "o" * 40, "account": "nick@example.com"}, 1)
        with mock.patch.object(google_signin, "confirm", return_value=False):
            code, printed = self.run_signin("--connection", "nick")
        self.assertEqual(code, 1)
        self.assertIn("kept \"nick\" as it is", printed)
        self.assertEqual(self.fakes.exchanges, [], "nothing asked of Google")
        with mock.patch.object(google_signin, "confirm", return_value=True):
            code, printed = self.run_signin("--connection", "nick")
        self.assertEqual((code, self.fakes.entries[NICK_ENTRY][0]["refresh_token"]), (0, REFRESH), printed)
        self.assertEqual(self.run_signin("--connection", "nick", "--yes")[0], 0, "--yes answers yes")

    def test_removing_one_is_a_plain_command(self):
        self.fakes.entries[NICK_ENTRY] = ({"refresh_token": "1//old-" + "o" * 40}, 1)
        code, printed = self.run_signin("--connection", "nick", "--remove", customer=())
        self.assertEqual(code, 0, printed)
        self.assertEqual(self.fakes.deleted, [NICK_ENTRY])
        self.assertIn(DEFAULT_ENTRY, self.fakes.entries)
        self.assertEqual(self.run_signin("--remove", customer=())[0], 1, "the default account is not removed here")
        self.assertEqual(self.run_signin("--connection", "Nick!")[0], 1)


if __name__ == "__main__":
    unittest.main()


class PersonalAccount(unittest.TestCase):
    """Mail slice 10: a consumer account by its exact address (`--account`),
    since gmail.com has no domain of its own."""

    def token(self, email, verified=True):
        part = base64.urlsafe_b64encode(json.dumps({"email": email, "email_verified": verified}).encode()).rstrip(b"=").decode()
        return {"refresh_token": REFRESH, "scope": ALL, "id_token": f"eyJhbGciOiJSUzI1NiJ9.{part}.c2ln"}

    def test_only_that_address_verified(self):
        mine = ("pat.personal@example.com",)
        self.assertEqual(google_signin.check(self.token("Pat.Personal@example.com"), "", accounts=mine)[0], REFRESH)
        for wrong in (self.token("someone@example.com"), self.token("pat.personal@example.com", verified=False)):
            with self.assertRaises(google_signin.SignInError):
                google_signin.check(wrong, "", accounts=mine)

    def test_the_consent_page_hints_at_the_one_address(self):
        url = google_signin.consent_url("id", "http://127.0.0.1:1/", "c", "s", "", accounts=("pat.personal@example.com",))
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.assertEqual((query.get("hd"), query["login_hint"]), (None, "pat.personal@example.com"))
