#!/usr/bin/env python3
"""A founder's one sign-in to Google, for a business's agents (docs/google.md,
"Signing in").

Run on the founder's own computer, once per business (and again whenever
the agents say "the Google connection needs signing in again"):

    python3 scripts/google_signin.py --vault-path <google prefix>/<business> --domain example.com
    # the first time, with the OAuth client file the admin step downloaded:
    python3 scripts/google_signin.py --vault-path ... --domain example.com --client-file ~/Downloads/client_secret_XXXX.json

The path is the entry as the lab names it (`<google prefix>/<business>`,
the prefix from the business's own `data/vault-paths.json`, `google`; its
`--help` shows it); the KV version 2 mount it lives on is `--mount`
(default `secret`, the lab's). A path that already starts with the mount
(`secret/<google prefix>/<business>`) is the same entry.

What it does:

1. Reads the business's OAuth client (client id and secret) from the lab's
   secret store (Vault, KV version 2; VAULT_ADDR, your own Vault token in
   VAULT_TOKEN or ~/.vault-token, and VAULT_CACERT when the lab's
   certificate authority is not in this computer's trust store), or from
   `--client-file` the first
   time, which it then stores there.
2. Opens Google's consent page in the founder's browser (or prints its
   address with `--no-browser`) and listens on 127.0.0.1 for Google's answer
   (the loopback flow for desktop apps, with PKCE). Nothing leaves this
   computer but the request to Google.
3. Exchanges the answer for a refresh token, checks that every permission
   was granted and that the account is the business's own (`--domain`),
   and writes the token straight into the secret store. The token is never
   printed, never written to a file and never sent anywhere else.

The broker reads it from there (the lab's secret store fills
BROKER_GOOGLE_DIR/<business>/refresh_token). Standard library only.

A further account of the same business (a founder's own, docs/google.md,
"Several accounts") is `--connection <name>`: its entry is the default's
child (`<google prefix>/<business>/<name>`), signed in with the same
client and the same domain check, with its own `--customer-data` and
`--use` (`all`: every agent of the business; `meeting`: only the meeting
agent). A name that is connected already asks before it is replaced
(`--yes` answers yes). `--remove --connection <name>` removes one.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import re
import secrets
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
# The same list as broker/google_desk.py SCOPES (tests/test_google_signin.py checks).
SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/meetings.space.readonly",
    "https://www.googleapis.com/auth/meetings.space.created",
)
# Mail, only with --mail (broker/google_desk.py MAIL_SCOPES; sessions/connect.py GOOGLE_MAIL_SCOPES).
MAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.settings.basic",
)
# Never asked for: with it Gmail would allow permanent deletion.
NEVER_SCOPES = ("https://mail.google.com/",)


def scopes(mail: bool = False) -> tuple:
    """What the sign-in asks for: the base list, and mail's two with --mail."""
    asked = SCOPES + (MAIL_SCOPES if mail else ())
    if set(asked) & set(NEVER_SCOPES):
        raise AssertionError("the full-mail scope is never asked for")
    return asked


WAIT_SECONDS = 300
_CONNECTION_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
PERSONAL_ACCOUNT = ("A personal account's mailbox and Drive hold more than company material: --customer-data answers again, for this "
                    "account, which folders, drives or calendars hold customers' material, and --use says who may use it.")
_SECRET_RE = re.compile(r"[!-~]{8,2048}")
_PATH_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}(/[a-z0-9][a-z0-9_.-]{0,62}){1,8}")
_PREFIX_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}(/[a-z0-9][a-z0-9_.-]{0,62}){0,7}")
# Where the business's secret store keeps its entries, as its lab names them:
# `data/vault-paths.json` (the business's own, never published or copied),
# else a neutral default. Only what `--help` and the refusals show: the entry
# itself is always `--vault-path`.
VAULT_PATHS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "vault-paths.json")


def vault_prefix(kind: str, default: str, path: str = VAULT_PATHS) -> str:
    """The entry prefix `kind` names in `path` (`{"google": "<prefix>"}`), or
    `default` when the file, the key or a well-formed value is not there."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return default
    value = data.get(kind) if isinstance(data, dict) else None
    return value.strip("/") if isinstance(value, str) and _PREFIX_RE.fullmatch(value.strip("/")) else default


GOOGLE_ENTRY = vault_prefix("google", "fleet/google") + "/<business>"
_DOMAIN_RE = re.compile(r"[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+")
_MAIL_DOMAIN_RE = re.compile(r"(?=.{3,253}$)[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+")
_MAIL_ADDRESS_RE = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+")
_MAIL_LABEL_RE = re.compile(r"[A-Za-z0-9_@.&()+/-]([A-Za-z0-9 _@.&()+/-]{0,98}[A-Za-z0-9_@.&()+/-])?")
ASK_CUSTOMER_MAIL = ("with --mail, --customer-data also answers whose mail is customers' (it will not be read): "
                     "{\"none\": true, \"mail\": {\"domains\": [], \"addresses\": [], \"labels\": []}}, empty lists for none")

PAGE_DONE = (b"<!doctype html><meta charset=utf-8><title>Signed in</title><body style='font-family:sans-serif;max-width:32em;margin:4em auto'>"
             b"<h1>Done</h1><p>You can close this tab and go back to the terminal.</p></body>")
PAGE_FAILED = (b"<!doctype html><meta charset=utf-8><title>Not signed in</title><body style='font-family:sans-serif;max-width:32em;margin:4em auto'>"
               b"<h1>Not signed in</h1><p>Go back to the terminal: it says what happened.</p></body>")


class SignInError(Exception):
    pass


def mail_marking(value) -> dict:
    """Whose mail is customers': {"domains", "addresses", "labels"}, each a
    list (empty for none), strictly (sessions/connect.py `mail_marking`)."""
    if not isinstance(value, dict) or set(value) - {"domains", "addresses", "labels"}:
        raise SignInError(ASK_CUSTOMER_MAIL)
    out = {}
    for key, pattern in (("domains", _MAIL_DOMAIN_RE), ("addresses", _MAIL_ADDRESS_RE), ("labels", _MAIL_LABEL_RE)):
        items = value.get(key, [])
        if not isinstance(items, list) or len(items) > 50 or not all(isinstance(i, str) for i in items):
            raise SignInError(ASK_CUSTOMER_MAIL)
        items = [i.lower() for i in items] if key != "labels" else items
        if not all(pattern.fullmatch(i) for i in items):
            raise SignInError(ASK_CUSTOMER_MAIL)
        out[key] = sorted(set(items))
    return out


def customer_marking(text: str, mail: bool = False) -> str:
    """--customer-data, as the broker reads it (broker/google_desk.py
    `marking`): `none`, or a JSON object of folders, drives, calendars and
    labels, with `mail` beside them when the sign-in includes mail. Required:
    a Google connection carries its marking before first use
    (docs/connections.md)."""
    if not text:
        raise SignInError("--customer-data is needed: which folders, drives or calendars hold customers' material? "
                          "They will not be read. Give `none`, or {\"folders\": [\"<id>\"], ...}")
    if text.strip().lower() == "none":
        if mail:
            raise SignInError(ASK_CUSTOMER_MAIL)
        return '{"none":true}'
    try:
        data = json.loads(text)
    except ValueError as error:
        raise SignInError("--customer-data is `none` or a JSON object") from error
    marked_mail = None
    if isinstance(data, dict) and "mail" in data:
        data = dict(data)
        marked_mail = mail_marking(data.pop("mail"))
    elif mail:
        raise SignInError(ASK_CUSTOMER_MAIL)
    if marked_mail is not None and data == {"none": True}:
        return json.dumps({"none": True, "mail": marked_mail}, sort_keys=True, separators=(",", ":"))
    if not isinstance(data, dict) or not data or set(data) - {"folders", "drives", "calendars", "labels"} or not all(
            isinstance(v, list) and len(v) <= 50 and all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9_@.-]{1,200}", i) for i in v) for v in data.values()):
        raise SignInError("--customer-data names folders, drives, calendars or labels, each a list of ids")
    out = {k: sorted(set(v)) for k, v in data.items() if v}
    if marked_mail is not None:
        out["mail"] = marked_mail
    return json.dumps(out, sort_keys=True, separators=(",", ":"))


# ------------------------------------------------------------------ Vault

def vault_token() -> str:
    value = os.environ.get("VAULT_TOKEN", "")
    if not value:
        try:
            with open(os.path.expanduser("~/.vault-token"), encoding="ascii") as handle:
                value = handle.read(4096).strip()
        except OSError:
            value = ""
    if not _SECRET_RE.fullmatch(value):
        raise SignInError("no Vault token: set VAULT_TOKEN to your own Vault token (or keep it in ~/.vault-token)")
    return value


def entry(mount: str, path: str) -> tuple[str, str]:
    """(mount, path inside it): the path as the lab names it, with or
    without the mount in front (`<prefix>/x` and `secret/<prefix>/x` are
    one entry on the mount `secret`)."""
    path = path.strip("/")
    if path.startswith(mount + "/"):
        path = path[len(mount) + 1:]
    return mount, path


def _context():
    """TLS that trusts this computer's store, and VAULT_CACERT when set."""
    cafile = os.environ.get("VAULT_CACERT", "")
    return ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()


def _vault(method: str, address: str, path: str, token: str, body: dict | None = None) -> tuple[int, dict]:
    """`path` is `<mount>/<path inside it>` (entry() made it)."""
    mount, _, rest = path.partition("/")
    url = f"{address.rstrip('/')}/v1/{mount}/data/{rest}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"X-Vault-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30, context=_context() if url.startswith("https://") else None) as response:
            raw, status = response.read(1024 * 1024), response.status
    except urllib.error.HTTPError as error:
        raw, status = error.read(65536), error.code
    except (urllib.error.URLError, OSError) as error:
        raise SignInError(f"Vault could not be reached ({type(error).__name__})") from error
    try:
        answer = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        answer = {}
    return status, answer if isinstance(answer, dict) else {}


def vault_read(address: str, path: str, token: str) -> tuple[dict, int]:
    """(the entry's fields, its version); ({}, 0) when there is none yet."""
    status, answer = _vault("GET", address, path, token)
    if status == 404:
        return {}, 0
    if status != 200:
        raise SignInError(f"Vault refused to read {path} ({status}): is this the right path, and may your token read and write it?")
    data = (answer.get("data") or {}).get("data") or {}
    version = ((answer.get("data") or {}).get("metadata") or {}).get("version") or 0
    return (data if isinstance(data, dict) else {}), int(version)


def vault_delete(address: str, path: str, token: str) -> None:
    """Delete the entry's latest version: the lab's copy then empties."""
    status, _answer = _vault("DELETE", address, path, token)
    if status not in (200, 204):
        raise SignInError(f"Vault refused to delete {path} ({status}); nothing changed")


def vault_write(address: str, path: str, token: str, fields: dict) -> None:
    """The fields merged into the entry, checked-and-set against the version
    read, so a write by someone else in between is never lost."""
    current, version = vault_read(address, path, token)
    status, _answer = _vault("POST", address, path, token, {"data": {**current, **fields}, "options": {"cas": version}})
    if status not in (200, 204):
        raise SignInError(f"Vault refused the write to {path} ({status}); nothing was stored")


# ------------------------------------------------------------------ OAuth

def client_from_file(path: str) -> tuple[str, str]:
    """The client id and secret of a Desktop app's client file (Google Cloud
    console, Clients, Download JSON)."""
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        raise SignInError("the client file cannot be read as JSON") from error
    found = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(found, dict):
        raise SignInError("the client file is not a Desktop app's (it has no `installed` part): make the client of type Desktop app")
    client_id, secret = found.get("client_id"), found.get("client_secret")
    if not isinstance(client_id, str) or not client_id.endswith(".apps.googleusercontent.com") or not isinstance(secret, str) or not _SECRET_RE.fullmatch(secret):
        raise SignInError("the client file has no usable client id and secret")
    return client_id, secret


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def consent_url(client_id: str, redirect: str, challenge: str, state: str, domain: str = "", auth_url: str = AUTH_URL, mail: bool = False,
                accounts: tuple = ()) -> str:
    params = {"client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(scopes(mail)), "code_challenge": challenge,
              "code_challenge_method": "S256", "state": state, "access_type": "offline", "prompt": "consent"}
    if domain:
        params["hd"] = domain
    elif len(accounts) == 1:
        params["login_hint"] = accounts[0]
    return auth_url + "?" + urllib.parse.urlencode(params)


class Catcher(http.server.HTTPServer):
    """One answer from Google's redirect, on 127.0.0.1, then done."""

    def __init__(self, state: str):
        self.state, self.code, self.error = state, None, None
        self.done = threading.Event()
        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def redirect(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/"


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):   # never print the query: it holds the code
        return

    def do_GET(self):  # noqa: N802 - the http.server name
        server = self.server
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        if urllib.parse.urlsplit(self.path).path != "/" or server.done.is_set():
            self.send_response(404)
            self.end_headers()
            return
        if query.get("state") != server.state:
            server.error = "the answer was not for this sign-in (state)"
        elif "error" in query:
            server.error = {"access_denied": "you chose not to allow access"}.get(query["error"], f"Google said: {query['error'][:60]}")
        elif not query.get("code"):
            server.error = "Google's answer had no code"
        else:
            server.code = query["code"]
        body = PAGE_DONE if server.code else PAGE_FAILED
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        server.done.set()


def exchange(code: str, client_id: str, secret: str, redirect: str, verifier: str, token_url: str = TOKEN_URL) -> dict:
    form = urllib.parse.urlencode({"grant_type": "authorization_code", "code": code, "client_id": client_id, "client_secret": secret,
                                   "redirect_uri": redirect, "code_verifier": verifier}).encode("ascii")
    request = urllib.request.Request(token_url, data=form, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read(1024 * 1024)
    except urllib.error.HTTPError as error:
        raise SignInError(f"Google refused the exchange ({error.code}); run this again") from error
    except (urllib.error.URLError, OSError) as error:
        raise SignInError(f"Google could not be reached ({type(error).__name__})") from error
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as error:
        raise SignInError("Google's answer was not JSON") from error
    return data if isinstance(data, dict) else {}


def check(answer: dict, domain: str, mail: bool = False, accounts: tuple = ()) -> tuple[str, str]:
    """(the refresh token, the account's address), or SignInError saying
    what is missing: a permission left unticked (with --mail, mail's two
    are among them), another account, no token. With `accounts` (a
    person's consumer account, no domain): one of those exact addresses,
    verified by Google."""
    refresh = answer.get("refresh_token")
    if not isinstance(refresh, str) or not _SECRET_RE.fullmatch(refresh):
        raise SignInError("Google gave no refresh token: remove the app's access at myaccount.google.com/connections and run this again")
    granted = set(str(answer.get("scope") or "").split())
    missing = [scope.rsplit("/", 1)[-1] for scope in scopes(mail) if scope not in granted and not (scope == "email" and
                                                                                            "https://www.googleapis.com/auth/userinfo.email" in granted)]
    if missing:
        raise SignInError("not every permission was allowed (" + ", ".join(missing) + "): run this again and tick every box")
    if answer.get("refresh_token_expires_in"):
        raise SignInError("access was granted for a limited time: run this again and choose to allow it without an end date")
    email, hosted, verified = "", "", False
    token = answer.get("id_token")
    if isinstance(token, str) and token.count(".") == 2:
        try:
            payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==").decode("utf-8"))
            email, hosted = str(payload.get("email") or ""), str(payload.get("hd") or "")
            verified = payload.get("email_verified") in (True, "true")
        except ValueError:
            pass
    if accounts and (email.lower() not in accounts or not verified):
        raise SignInError(f"that account is not {' or '.join(accounts)}: sign in with that Google account")
    if domain and (hosted.lower() != domain or not email.lower().endswith("@" + domain)):
        raise SignInError(f"that account is not one of {domain}'s: sign in with the business's own Google account")
    return refresh, email


def vault_address() -> str:
    address = os.environ.get("VAULT_ADDR", "")
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/?", address):
        raise SignInError("VAULT_ADDR is not set to the lab's Vault")
    return address


def confirm(question: str) -> bool:
    """A yes from the person at the terminal; no terminal is a no."""
    if not sys.stdin.isatty():
        return False
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def main(argv=None, open_browser=webbrowser.open, auth_url: str = AUTH_URL, token_url: str = TOKEN_URL) -> int:
    parser = argparse.ArgumentParser(description="Sign a business's agents in to its Google Workspace (docs/google.md).")
    parser.add_argument("--vault-path", required=True, help=f"the business's Google entry in Vault, as the lab names it: {GOOGLE_ENTRY}")
    parser.add_argument("--mount", default="secret", help="the KV version 2 mount the entry is on (the lab's: secret)")
    parser.add_argument("--domain", default="", help="the business's own Google domain; any other account is refused")
    parser.add_argument("--account", action="append", default=[], help="instead of --domain, for a personal account (gmail.com has no domain "
                        "of its own): its exact address; any other account is refused. May be given more than once")
    parser.add_argument("--client-file", default="", help="the first time: the Desktop app client's JSON from the Google Cloud console")
    parser.add_argument("--no-browser", action="store_true", help="print the address instead of opening the browser")
    parser.add_argument("--customer-data", default="", help="which folders, drives or calendars hold customers' material (they will not be read): "
                                                            "none, or JSON such as {\"folders\": [\"<id>\"]}")
    parser.add_argument("--connection", default="", help="a further account of the business (a founder's own), by a short name: nick, sales-desk")
    parser.add_argument("--use", choices=("all", "meeting"), default="all", help="with --connection: who may use it, every agent of the business "
                                                                                  "(all) or only the meeting agent (meeting)")
    parser.add_argument("--yes", action="store_true", help="with --connection: replace an account of that name without asking")
    parser.add_argument("--remove", action="store_true", help="with --connection: remove that account (the default one is not removed here)")
    parser.add_argument("--mail", action="store_true", help="connect the account's mailbox too: read and organise mail, and its filters "
                                                            "(never sending, never deleting for good); --customer-data then says whose mail is customers'")
    args = parser.parse_args(argv)
    email = ""
    try:
        if not _PATH_RE.fullmatch(args.vault_path.strip("/")) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", args.mount):
            raise SignInError(f"--vault-path is the entry's path, as {GOOGLE_ENTRY}; --mount the KV mount (secret)")
        mount, inside = entry(args.mount, args.vault_path)
        if "/" not in inside:
            raise SignInError(f"--vault-path names the mount only: give the entry, as {GOOGLE_ENTRY}")
        where = f"{mount}/{inside}"
        name = "" if args.connection in ("", "default") else args.connection
        if name and not _CONNECTION_RE.fullmatch(name):
            raise SignInError("--connection is a short name: a-z, 0-9 and dashes, starting with a letter (nick, sales-desk)")
        if args.remove and args.mail:
            raise SignInError("--remove and --mail go apart: --remove removes the whole account")
        if (args.remove or args.use != "all" or args.yes) and not name:
            raise SignInError("--remove, --use and --yes are for a further account: name it with --connection")
        if args.remove:
            address, token = vault_address(), vault_token()
            vault_delete(address, f"{where}/{name}", token)
            print(f"Removed the account \"{name}\". The agents stop using it within 10 minutes. To end Google's side too, "
                  "remove the app at myaccount.google.com/connections, signed in as that account.")
            return 0
        if name:
            print(PERSONAL_ACCOUNT)
        customer = customer_marking(args.customer_data, args.mail)
        domain = args.domain.lower()
        if domain and not _DOMAIN_RE.fullmatch(domain):
            raise SignInError("--domain is a domain name, e.g. example.com")
        accounts = tuple(dict.fromkeys(a.strip().lower() for a in args.account))
        if accounts and (domain or not all(_MAIL_ADDRESS_RE.fullmatch(a) for a in accounts)):
            raise SignInError("--account is an exact address, e.g. you@example.com, given instead of --domain")
        address = vault_address()
        token = vault_token()
        target = f"{where}/{name}" if name else where
        if name:
            held, _version = vault_read(address, target, token)
            if held.get("refresh_token") and not args.yes and not confirm(
                    f"\"{name}\" is connected already{' as ' + held['account'] if isinstance(held.get('account'), str) else ''}. Replace it? [y/N] "):
                raise SignInError(f"kept \"{name}\" as it is (nothing was changed)")
        if args.client_file:
            client_id, secret = client_from_file(args.client_file)
            vault_write(address, where, token, {"client_id": client_id, "client_secret": secret})
            print("Stored the OAuth client in the secret store. You may delete the downloaded client file now.")
        else:
            held, _version = vault_read(address, where, token)
            client_id, secret = held.get("client_id"), held.get("client_secret")
            if not isinstance(client_id, str) or not isinstance(secret, str):
                raise SignInError("the secret store has no OAuth client for this business yet: run this once with --client-file")
        verifier, challenge = pkce()
        state = secrets.token_urlsafe(24)
        catcher = Catcher(state)
        threading.Thread(target=catcher.serve_forever, daemon=True).start()
        try:
            url = consent_url(client_id, catcher.redirect, challenge, state, domain, auth_url, args.mail, accounts)
            print(f"Sign in with the Google account for \"{name}\", and allow every permission it asks for." if name else
                  "Sign in with the business's Google account, and allow every permission it asks for.")
            if args.no_browser or not open_browser(url):
                print("Open this address in your browser on this computer:\n\n  " + url + "\n")
            else:
                print("Your browser opened Google's page. If it did not, open:\n\n  " + url + "\n")
            print("Waiting for Google (5 minutes)...")
            if not catcher.done.wait(WAIT_SECONDS):
                raise SignInError("no answer from Google within 5 minutes; run this again")
        finally:
            catcher.shutdown()
            catcher.server_close()
        if catcher.error or not catcher.code:
            raise SignInError(catcher.error or "no answer")
        refresh, email = check(exchange(catcher.code, client_id, secret, catcher.redirect, verifier, token_url), domain, args.mail, accounts)
        fields = {"refresh_token": refresh, "account": email.lower(), "customer_data": customer, "connected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if name:
            # The same client as the business's default account, beside its own sign-in (the broker reads each folder whole).
            fields.update(client_id=client_id, client_secret=secret, use=args.use)
        vault_write(address, target, token, fields)
    except SignInError as error:
        print(f"Not signed in: {error}.", file=sys.stderr)
        return 1
    print(f"Signed in{' as ' + email if email else ''}. The token went straight to the secret store. The lab picks it up "
          "within 10 minutes; nothing needs restarting.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
