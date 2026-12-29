"""The connections receiver (docs/connections.md, "Connecting").

The one thing in the lab that takes a business's credential from a founder
and puts it in the lab's Vault, where the account broker reads it. It never
reads a secret back: its Vault identity may create and update (and delete,
for Disconnect) the connection entries of the businesses it serves, and
nothing else, not even read them (lab-infra: ansible role `vault`, policy
`connections-receiver`). It never returns, logs or shows a value: an answer
says what was stored, by whom and when, and at most a key's last four
characters.

Who may: a founder of that business, proven by the Bromigos access token
every surface already holds (checked offline against the account system's
keys, as the store does), with the owners' acts scope `ghosts:answer`, and
an `owner` of that company in the store's own configuration (the same file
the store reads). A member, a viewer, a stranger and a script's personal
access token are refused.

Google Workspace, path (a), a browser or the command line on a device on
the lab's private network:

    POST /v1/connect/google/start   {"company", "customer_data", "surface", "mail"}
         -> {"flow", "url", "expires_at"}
    GET  /v1/connect/google/callback?state=&code=   (Google sends the browser here)
         -> a page: "Connected as agents@..." or what went wrong, in words
    GET  /v1/connect/flows/{flow}             -> {"state": pending|done|refused, "words", "as_whom"}
    GET  /v1/connect/google/ready?company=X   -> {"company", "web": bool, "desktop": bool, "words"}
         (a founder: whether the business's sign-in clients are in the lab, before
         anyone is asked the customer questions; nothing of a client is answered)

It is the authorization-code flow with PKCE (S256) of the business's own
"Web application" client, whose one redirect is this receiver's address on
the private network (`public_base` + /v1/connect/google/callback). Google
redirects the browser there; nothing of the lab is reachable from outside,
and nothing passes through any other service. The code is redeemed here
with the client's secret and the flow's verifier; the refresh token goes
straight into Vault at the path the broker already reads, with the account's
address, when, and the customer-data marking the founder gave before the
sign-in (no flow starts without one). Path (b), the phone and desktop apps
running the sign-in themselves, hands the code and its verifier to
`POST /v1/connect/{company}/google/code` ({"code", "verifier", "redirect_uri",
"client", "customer_data", "surface"}): the same checks and the same write.

The business's OAuth clients themselves (the web and desktop clients' ids
and secrets; the Android client has none) are handed once:

    POST /v1/connect/{company}/google/clients  {"web": {"client_id", "client_secret"}, "desktop": {...}}
         -> {"stored": [{"client": "web", "ends_in": "••••x9Qa"}], "words"}

written to `clients_path` (write-only here, like every path); the lab copies
that entry back to this receiver as files (`clients_dir`), so a client handed
now counts within a minute.

The business's own tools (docs/connections.md, "Tokens and the stop"): an
admin system's client, a product connection's client or token (the drafts
project it files into beside it), and the stop for every act:

    POST /v1/connect/tools/store  {"company", "connection": ""|name, "client_id", "client_secret" | "token", "project_id"}
         -> {"stored": [{"field", "ends_in"}], "row": "admin" | "tool.<name>" | "notify.<name>", "synced_within_s", "words"}
    POST /v1/connect/acts/stop    {"company", "stopped": true|false, "check"?: true}  (check: every refusal, nothing written)
    POST /v1/connect/mail/switch  {"company", "switch": "delete", "on": true|false}: the mail desk's trash switch
                                  {"company", "switch": "send", "connection"?: name, "mode": drafts|ask|auto, "auto"?: [rules], "per_day"?}:
                                  the founder's own send switch for one mailbox (docs/mail.md, "Sending")
                                  {"company", "switch": "read", "connection"?: name, "scope": all|labels|off, "labels"?: [...]}:
                                  what the agents may read of one mailbox (docs/mail.md, "Read scope")
                                  (then rings the business's broker's stop port at once:
                                  `in_effect` and `in_effect_s` in the answer)
         -> {"status": "stored"|"lifted", "row": "switches", "synced_within_s", "words"}

A test message on a notice channel (docs/connections.md, "A test message"):
one fixed message through the store's outbox, the broker and the stored
webhook, waited for about ten seconds:

    POST /v1/connect/notify/test         {"company", "channel"}
    POST /v1/connect/notify/test/result  {"company", "test_id"}
         -> {"schema": 1, "company", "channel", "test_id", "state": queued|taken|sent|failed, "took", "why",
             "channel_state", "failures", "words", "poll"?}

The Claude pool (docs/accounts.md): one subscription for every company, by
a founder of the business whose entry holds it, written by a JSON merge patch
of that account's fields alone, never read back:

    POST /v1/connect/claude/store  {"number", "token", "rotate", "label", "issued"} | {"number", "label"}
         -> {"stored": [{"field", "ends_in"}], "row", "number", "issued", "label", "companies", "words"}

A business's generated secrets (docs/connections.md, "Company setup"): the
lab's own code makes each one its settings name (`generated`, 32 random
bytes as hex), and writes it once, never read back and never shown:

    POST /v1/connect/company/setup  {"company", "check": true|false}
         -> {"schema": 1, "company", "check", "secrets": [{"name", "state": made|already|failed|would_make, "why"?}],
             "remains": [what the receiver cannot make, as the settings say it], "words"}

each at <prefix>/generated/<company>/<name> (field `value`; `<prefix>` is the
configuration's `vault.prefix`, every path this receiver writes is below it), with
check-and-set 0 under a create-only policy: a new entry is made, one that
is there already stays as it is. The receiver also does this by itself at
start (`make_generated`): every company's `generated` names, so a name the
lab's settings add is made when the receiver next starts, with no one's
command; a pass that could not finish (Vault away) is tried again every
GENERATED_RETRY_SECONDS until it does. The command stays, for a check.

A business's egress App (docs/connections.md, "The egress App"), the GitHub
App the lab reads its private repositories with: `bromigos connect github`
makes it with GitHub's manifest flow, read-only by construction (Contents:
read and Metadata: read, no webhook, private), and each of its three values
is written once, create-only, the moment it is known:

    POST /v1/connect/github/start   {"company", "check", "base"} -> {"flow", "post_url", "manifest"} | {"entries"} (check)
    GET  /v1/connect/github/created?code=&state=            (GitHub sends the browser here after Create)
    GET  /v1/connect/github/installed?installation_id=&state=   (and here after Install)
    GET  /v1/connect/github/flows/{flow}  -> {"state": pending|installing|done|refused, "app", "entries", "words"}
    POST /v1/connect/github/reads   {"company"} -> what the App can read, from the company's broker

The company's events App (docs/events.md, "The events App"): the same flow
with `"events": true` (`bromigos connect github --company NAME --events`),
for a second App whose only job is to send GitHub's events to the lab's
relay, and for the broker's tick keeper. Checks, Contents, Issues, Metadata
and Pull requests: read; Actions: write and Variables: read (the keeper
starts the heartbeat on the control repository), subscribed to check suites and runs, pull requests,
issues, releases and workflow runs, its webhook active at the company's
relay address (`github.events_hook`). Its id, key, installation and webhook
secret are written create-only beside the egress App's
(`github-events-app-id`, `-key`, `-installation`, `github-events-webhook-
secret`), and the company's relay key (`event-relay-key`, 32 random bytes as
hex) is made if there is none.

The lab's pin bot's App (docs/lab-pins.md): the same flow with `"lab_pins":
true` (`bromigos connect github --company NAME --lab-pins`), for a third App
whose only job is the lab's "Lab follows main" pull request: Contents and
Pull requests: write, Metadata: read, no webhook, private, installed on the
lab's infrastructure repository alone (`github.lab_pins_repository`). Its
id, key and installation are written create-only beside the others
(`github-lab-pins-app-id`, `-key`, `-installation`); the broker mints its
tokens for that one repository, per round, for the pin workflow alone.

The scheduled jobs' App (docs/schedules.md, "The scheduled jobs' own
budget"): the same flow with `"schedule": true` (`bromigos connect github
--company NAME --schedule`), for a fourth App whose only job is to give the
control repository's scheduled jobs (schedule.yml) a GitHub allowance of
their own, apart from the tick's and the work runs' App: Actions, Issues and
Pull requests: write; Checks, Commit statuses, Contents and Metadata: read;
no webhook, private, installed on the same repositories as the fleet's App.
Its id, key and installation are written create-only beside the others
(`github-schedule-app-id`, `-key`, `-installation`); the broker mints its
tokens per job (POST /v1/schedule/token), for schedule.yml's jobs alone.

The merge queue's App (docs/merge-queue.md): the same flow with
`"merge_queue": true` (`bromigos connect github --company NAME
--merge-queue`), for the lab's merge queue's own identity: Actions, Contents,
Issues and Pull requests: write; Checks, Commit statuses and Metadata: read.
Its entries `github-merge-queue-app-id`, `-key`, `-installation`. The
scheduled jobs' App and this one are rows of APP_KINDS: one flow, two names.

GitHub's two redirects are the person's own browser's, so they go to the
address the person's computer reached this receiver on: Start's `base`
(`https://host`, the command's own store address), when it is one of the
addresses the lab serves it at (`public_base` and `public_bases`: the
private network's name and the LAN's). Any other `base` is refused, and
nothing is issued. A Start without `base` (an older command) gets
`public_base`, as before. Both callbacks answer on every one of them.

Only the connections the lab's settings name for that business (`tools`),
each at the one path the broker's chart reads: <prefix>/admin/<b> for the
admin system, <prefix>/admin/<b>-<name> for a named connection, and
<prefix>/admin/<b>-stop (field `acts_stop`) for the stop.

Mail is an opt-in per sign-in (docs/google.md, "Mail"): Start's `"mail":
true` asks Google for two more permissions, `gmail.modify` and
`gmail.settings.basic` (GOOGLE_MAIL_SCOPES), and the sign-in is refused
unless both were granted. Never `https://mail.google.com/`, so Gmail itself
refuses permanent deletion. Nothing new is stored: whether a mailbox is
connected is what Google says the token was granted, which the broker reads
from each token it mints. A sign-in with mail answers the customer-mail
question too, inside `customer_data`: `{"mail": {"domains", "addresses",
"labels"}}` (lists, empty for none), whose mail is never read.

A business may connect several Google accounts (docs/google.md, "Several
accounts"): Start's `connection` names one (`[a-z][a-z0-9-]{0,30}`), whose
entry is the default's child, `<prefix>/google/<business>/<name>`; `use`
says who may use it (`all`, every agent, the default; `meeting`, only the
meeting agent), and `replace: true` says the founder was asked before an
account of that name was replaced (this receiver can't read whether one
is there; the surface asks from /v1/connections). Removing one, and
changing who may use one (`use`, a JSON merge patch of that one field):

    POST /v1/connect/google/remove  {"company", "connection"}
    POST /v1/connect/google/use     {"company", "connection", "use"}

Every connect is an event on the business's standing session
`connections:lab`: `connection.changed` ("A founder connected Google
Workspace as agents@..."), as the store's `connect` writer, so every
surface shows who did what and when.

Standard library, plus what sessions.py already uses (cryptography, for the
access token's signature).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import sessions as S  # noqa: E402  (the store's own token checks, configuration and server)
import outbound  # noqa: E402  (beside sessions.py: the notice channels' naming rule, shared with the store)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
# The broker's Google desk asks for these (broker/google_desk.py SCOPES; scripts/google_signin.py).
GOOGLE_SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/meetings.space.readonly",
    "https://www.googleapis.com/auth/meetings.space.created",
)
# Mail, only when a sign-in opts in (broker/google_desk.py MAIL_SCOPES;
# scripts/google_signin.py). Read, label, archive, draft and trash; filters.
# Never `https://mail.google.com/`: without it Gmail refuses permanent
# deletion (messages.delete, batchDelete) whatever the code asks.
GOOGLE_MAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.settings.basic",
)
NEVER_SCOPES = ("https://mail.google.com/",)


def google_scopes(mail: bool = False) -> tuple:
    """What a sign-in asks for: the base list, and mail's two when it opts in."""
    scopes = GOOGLE_SCOPES + (GOOGLE_MAIL_SCOPES if mail else ())
    if set(scopes) & set(NEVER_SCOPES):
        raise AssertionError("the full-mail scope is never asked for")
    return scopes


# What the agents may read of a mailbox (docs/mail.md, "Read scope"): the Accounts tab's three answers; the
# broker reads the same words (mail_desk.py READ_SCOPES).
MAIL_READ_SCOPES = ("all", "labels", "off")
MAIL_READ_MAX_LABELS = 50
# The founder's send switch per mailbox (docs/mail.md, "Sending"); the broker reads the same words (mail_desk.py).
MAIL_SEND_MODES = ("drafts", "ask", "auto")
MAIL_AUTO_RULES = ("follow_ups", "known_contacts")
MAIL_AUTO_PER_DAY = 10
MAIL_AUTO_MAX_PER_DAY = 200
CALLBACK_PATH = "/v1/connect/google/callback"
FLOW_SECONDS = 600
MAX_FLOWS = 200
MAX_BODY = 8192
CLIENT_KINDS = ("web", "desktop", "android", "ios")
SURFACES = ("phone", "watch", "desktop", "tui", "cli", "board")
# How long the lab takes to use what was stored: its secret store copies an
# entry every five minutes, the kubelet up to two after, and the broker reports
# its connections every two: about four minutes typically, up to about ten.
# Every answer says so, and the surfaces wait that long.
SYNC_SECONDS = 600
# How long the receiver waits for a broker to take the founders' stop at once.
STOP_BELL_SECONDS = 5.0
# How long a test message is waited for (the broker takes every few seconds),
# inside the port's request limit; past it the answer says how to ask again.
TEST_WAIT_SECONDS = 10.0
TEST_POLL_SECONDS = 1.0
_TEST_ID_RE = re.compile(r"[1-9][0-9]{0,18}")
PORT_LIMITS = {"request_seconds": 15.0, "idle_seconds": 5.0, "max_connections": 32, "max_per_source": 16}

_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_FLOW_RE = re.compile(r"cfl_[A-Za-z0-9_-]{22}")
_STATE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_CODE_RE = re.compile(r"[!-~]{10,2048}")
_VERIFIER_RE = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_CLIENT_ID_RE = re.compile(r"[0-9]{3,40}-[a-z0-9]{8,64}\.apps\.googleusercontent\.com")
_CLIENT_SECRET_RE = re.compile(r"[A-Za-z0-9_-]{16,128}")
_SECRET_RE = re.compile(r"[!-~]{8,2048}")
_ITEM_RE = re.compile(r"[A-Za-z0-9_@.-]{1,200}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")
_CONN_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")      # the broker chart's own rule for a connection's name
_TOOL_ID_RE = re.compile(r"[A-Za-z0-9._@:/+=-]{1,512}")
_PROJECT_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
# A segment may hold an underscore: a named connection's entry is
# <prefix>/admin/<business>-<name>, and a name is [a-z][a-z0-9_]* (the
# broker chart's rule, _CONN_RE), so notify_slack's entry has one.
# Below the receiver's prefix (Settings.vault_prefix): a path is
# `<prefix>/<kind>/...`, and the patterns are of what follows the prefix.
DEFAULT_VAULT_PREFIX = "fleet"
_PREFIX_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,40}(/[a-z0-9][a-z0-9_-]{0,40}){0,2}")
_PATH_RE = re.compile(r"[a-z0-9-]{1,40}(/[a-z0-9_-]{1,60}){1,3}")
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z .'-]{0,39}")
_CONNECTION_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_REDIRECT_RE = re.compile(r"(https://[A-Za-z0-9.-]{1,200}/[!-~]{0,200}|http://(127\.0\.0\.1|localhost|\[::1\]):[0-9]{2,5}(/[!-~]{0,100})?|"
                          r"[a-z][a-z0-9.+-]{2,100}:/[!-~]{0,200}|)")

ASK_CUSTOMER_DATA = ("Which folders, drives or calendars hold customers' material? They will not be read. "
                     "Answer with their ids, or say none.")
# Asked too when a sign-in includes mail: whose mail is customers' (it is
# never read, only its labels and ids are seen).
ASK_CUSTOMER_MAIL = ("Which senders' mail is customers' material? It will not be read. Answer with domains, addresses or Gmail labels "
                     "(customer_data.mail: {\"domains\": [], \"addresses\": [], \"labels\": []}), empty lists for none.")
MAIL_MARK_KEYS = ("domains", "addresses", "labels")
_MAIL_DOMAIN_RE = re.compile(r"(?=.{3,253}$)[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+")
_MAIL_ADDRESS_RE = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+")
# A Gmail label, by its id (Label_12, INBOX) or its name as Gmail shows it (Customers/Acme).
_MAIL_LABEL_RE = re.compile(r"[A-Za-z0-9_@.&()+/-]([A-Za-z0-9 _@.&()+/-]{0,98}[A-Za-z0-9_@.&()+/-])?")
# Said at Connect for every account beside the business's default one: a
# founder's own mailbox and Drive hold more than company material, so the
# customer-material question is asked again for it, and who may use it.
PERSONAL_ACCOUNT = ("A personal account's mailbox and Drive hold more than company material: answer the customer-material question again for this "
                    "account, and choose who may use it (every agent of this company, or only the meeting agent).")
USES = ("all", "meeting")


def connection_name(value) -> str:
    """A Google account's name beside the business's default one, or "" for
    the default (none given, or `default`). Refused for another shape."""
    if value in (None, "", "default"):
        return ""
    if not isinstance(value, str) or not _CONNECTION_RE.fullmatch(value):
        raise Refused("bad_request", "connection is a short name for the account: a-z, 0-9 and dashes, starting with a letter (nick, sales-desk).")
    return value


def connection_id(name: str) -> str:
    """The id of the account's row in the Connections list: `google`, or `google.<name>`."""
    return f"google.{name}" if name else "google"


def tool_row(name: str) -> str:
    """The row the broker reports for a named connection stored here: a
    notice channel's is `notify.<name>` (broker/notify.py `catalogue_rows`),
    any other `tool.<name>` (broker/connections.py, the admin system's
    connections). The settings say only client or token, not which, so the
    channel's naming rule decides, the one the broker and the store use
    (outbound.CHANNEL_RE). Until 2026-12-02 every one was `tool.<name>`, and
    `bromigos connect token --name notify_slack` waited on a row the broker
    never reports, until it timed out."""
    return f"notify.{name}" if outbound.CHANNEL_RE.fullmatch(name) else f"tool.{name}"


def log_line(**fields) -> None:
    S.log_line(service="connect", **fields)


class Refused(Exception):
    """A plain-words refusal: `word` is the fixed code, `words` the sentence a screen shows."""

    def __init__(self, word: str, words: str, status: int = 400):
        super().__init__(word)
        self.word, self.words, self.status = word, words, status


# ------------------------------------------------------------------ configuration

@dataclass(frozen=True)
class GoogleSite:
    vault_path: str
    clients_path: str
    clients_dir: str
    # The business's Google Workspace domain; '' for a person's consumer
    # account (gmail.com has no domain of its own), named by `accounts`.
    domain: str
    # The client an app's loopback sign-in uses (the phone, the desktop, the
    # command line on a computer off the private network): `desktop` today
    # (Google's loopback redirect is documented for desktop clients);
    # `android` later, an Android app's server code for the web client.
    app_client: str = "desktop"
    # A consumer account's exact addresses (lowercase): the only accounts its
    # sign-in takes, in place of a domain.
    accounts: tuple = ()


@dataclass(frozen=True)
class ToolsSite:
    """What a founder may store for a business's own tools: its admin system's
    client (`admin`), its named connections (name -> "client" or "token"),
    and the stop for every act (`stop`). `uses`: for a connection no broker
    reports (its reader is elsewhere, such as the model gateway, or switched
    off), what reads it, in a line: the answer says so and that there is no
    report to wait for (`wait: false`)."""
    admin: bool
    connections: dict
    stop: bool
    uses: dict = field(default_factory=dict)


@dataclass(frozen=True)
class SetupSite:
    """What `company setup` makes for a business (`generated`: name -> kind)
    and what it cannot, each as one line of the settings (`remains`)."""
    generated: tuple
    remains: tuple


# The kinds of secret the receiver makes: `hex32`, 32 random bytes as hex;
# `saml-key`, the lab's sign-in key for a company's agent seats
# (docs/agent-seat-sso.md): an RSA-2048 key (`value`) and its self-signed
# certificate (`certificate`, public: the one Google holds), one entry, so the
# two never part.
GENERATED_KINDS = {"hex32": 32, "saml-key": 0}
SEAT_SSO_BASE = "https://seat-sso.bromigos.org"     # the broker's (broker/seat_sso.py SIGN_IN_BASE)
# The SSO profile Google made for a company's agent seats, as an owner records
# it (POST /v1/connect/seat-sso/profile): Google's exact SP shapes, one profile
# id (letters, digits, `_`, `-`), the same as broker/seat_sso.py takes.
SEAT_SSO_PROFILE = "seat-sso-profile"
_RPID = r"[A-Za-z0-9_-]{1,100}"
_SSO_ACS_RE = re.compile(rf"https://accounts\.google\.com/samlrp/(?:acs\?rpid=(?P<q>{_RPID})|(?P<p>{_RPID})/acs)")
_SSO_ENTITY_RE = re.compile(rf"https://accounts\.google\.com/samlrp/(?:metadata\?rpid=(?P<q>{_RPID})|(?P<p>{_RPID}))")
_SSO_SEAT_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}@([a-z0-9.-]{1,200}\.[a-z]{2,63})")


def _sso_profile_id(url, pattern) -> str:
    match = pattern.fullmatch(url) if isinstance(url, str) else None
    return (match.group("q") or match.group("p")) if match else ""


def generated_fields(kind: str, company: str) -> dict:
    """The fields of one new generated entry of `kind`, made here, written once."""
    if kind == "saml-key":
        return seat_sso_pair(company)
    return {"value": secrets.token_hex(GENERATED_KINDS[kind])}


def seat_sso_pair(company: str, now: float | None = None) -> dict:
    """{value: the private key (PKCS#8 PEM), certificate: its self-signed
    X.509 certificate (PEM), ten years, SHA-256}: what Google's SSO profile
    for the company's agent seats verifies the lab's sign-ins with."""
    from datetime import timedelta
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Bromigos lab"),
                      x509.NameAttribute(NameOID.COMMON_NAME, f"{company} agent seats sign-in")])
    start = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).replace(microsecond=0) - timedelta(days=1)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(start + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return {"value": key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode("ascii"),
            "certificate": cert.public_bytes(serialization.Encoding.PEM).decode("ascii")}
_GENERATED_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,47}")
_GENERATED_PATH_RE = re.compile(r"generated/[a-z0-9][a-z0-9-]{0,40}/[a-z][a-z0-9_-]{0,47}")
_RETIRE_PATH_RE = re.compile(r"generated/[a-z0-9][a-z0-9-]{0,40}/github-app-(id|key|installation)")
GITHUB_GONE = ("github_404", "github_401")   # GitHub's own answer to the App's signed request: the only "gone"
GITHUB_PICKUP_SECONDS = 1800       # how long a new App's entries may take to reach the broker, at most


@dataclass(frozen=True)
class GitHubSite:
    """`bromigos connect github` for a business: its GitHub organisation
    (where the egress App is made and installed), its site (the App's
    homepage and its inactive webhook's address) and the App's name as
    GitHub's page first shows it (the owner may change it there)."""
    org: str
    site: str
    app_name: str
    # The events App (docs/events.md): its webhook's address at the relay,
    # `https://<relay>/in/<company>/github`, and its name. No address: no events App.
    events_hook: str = ""
    events_name: str = ""
    # The lab's pin bot's App (docs/lab-pins.md): the one repository it is
    # installed on, and its name. No repository: no lab-pins App.
    lab_pins_repository: str = ""
    lab_pins_name: str = ""
    # The scheduled jobs' App (docs/schedules.md): its name. Every company may have one.
    schedule_name: str = ""
    # The merge queue's App (docs/merge-queue.md): its name. Every company may have one.
    merge_queue_name: str = ""
    # A person's own account instead of an organisation (`account: user`): the personal
    # space's control repository lives on its owner's account. GitHub's pages for Apps
    # are then the account's own settings, not an organisation's.
    user: bool = False

    def apps_new(self, state: str) -> str:
        """GitHub's page that makes an App from a manifest, on the organisation or the account."""
        where = "settings" if self.user else f"organizations/{urllib.parse.quote(self.org)}/settings"
        return f"{GITHUB_WEB}/{where}/apps/new?state={state}"

    def app_page(self, slug: str, page: str = "") -> str:
        """An App's own settings page (`permissions`, `advanced`, or its main page)."""
        where = "settings" if self.user else f"organizations/{urllib.parse.quote(self.org)}/settings"
        return f"{GITHUB_WEB}/{where}/apps/{urllib.parse.quote(slug)}" + (f"/{page}" if page else "")

    def installation_page(self, installation) -> str:
        """Where an installation's changed permissions are accepted."""
        where = "settings" if self.user else f"organizations/{urllib.parse.quote(self.org)}/settings"
        return f"{GITHUB_WEB}/{where}/installations/{installation}"


# The egress App (docs/connections.md, "The egress App"): its three entries,
# each `value`, create-only, in the order they become known.
GITHUB_ENTRIES = ("github-app-id", "github-app-key", "github-app-installation")
# The App's permissions, all of them: the broker mints its tokens with these
# (egress.json `github_permissions`); none can write.
GITHUB_PERMISSIONS = {"contents": "read", "metadata": "read"}
# The events App (docs/events.md, "The events App"): its entries, each
# `value`, create-only, in the order they become known; the company's relay
# key beside them; its permissions (every one read: GitHub sends an App only
# the events its permissions cover; and since ticket 1209 Actions write and
# Variables read, for the broker's tick keeper, which starts the heartbeat
# again on the control repository when the tick has stopped) and the
# events it asks for.
GITHUB_EVENTS_ENTRIES = ("github-events-app-id", "github-events-app-key", "github-events-webhook-secret", "github-events-app-installation")
EVENT_RELAY_KEY = "event-relay-key"
# Variables read is `actions_variables`, GitHub's name for it on an App and
# its installation (`variables` until ticket 1676: no App holds that name, so
# the keeper's mint was refused and this asked for a permission already there).
# Commit statuses read since control#2828: the shift controller's read token is
# the events App's (broker/shiftcontroller.py), and the planner reads a pull
# request's combined status as the tick's read-only token does.
GITHUB_EVENTS_PERMISSIONS = {"actions": "write", "actions_variables": "read", "checks": "read", "contents": "read", "issues": "read",
                             "metadata": "read", "pull_requests": "read", "statuses": "read"}
# What an events App made before ticket 1209 (and control#2828) lacks: its owner
# grants these once (`bromigos connect github --events` opens the App's
# permissions page), each in the words GITHUB_EVENTS_ADDED_WORDS give.
GITHUB_EVENTS_ADDED = {"actions": "write", "actions_variables": "read", "statuses": "read"}
GITHUB_EVENTS_ADDED_WORDS = {"actions": "Actions to Read and write", "actions_variables": "Variables to Read-only",
                             "statuses": "Commit statuses to Read-only"}


def _settings_words(adds: dict) -> str:
    """'A', 'A and B', 'A, B and C': the settings an App's permissions page is asked to change."""
    words = [GITHUB_EVENTS_ADDED_WORDS[k] for k in GITHUB_EVENTS_ADDED if k in adds]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _and_list(names) -> str:
    """'a', 'a and b', 'a, b and c'."""
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


_LEVELS = {"read": 1, "write": 2, "admin": 3}
# The events the App sends to the relay. Not `check_run` or `workflow_run`
# (2026-12-03): each Actions run is its own check suite, so `check_suite`
# says when CI ends, while those two sent one delivery per job and per step
# (about 120,000 of 141,000 a day), more than the relay's free Cloudflare
# plan answers (100,000 Worker requests a day; docs/events.md, "The relay").
GITHUB_EVENTS = ["check_suite", "issues", "pull_request", "release"]
# The App's display names of the events an App made before may still send,
# for the owner's words: what to untick on its permissions page.
GITHUB_EVENTS_DROPPED = {"check_run": "Check run", "workflow_run": "Workflow run"}
# The lab's pin bot's App (docs/lab-pins.md): its three entries, each
# `value`, create-only, in the order they become known; its permissions, all
# of them: it pushes the bot's branch and writes its pull request, on the
# one repository it is installed on, and never merges.
GITHUB_LAB_PINS_ENTRIES = ("github-lab-pins-app-id", "github-lab-pins-app-key", "github-lab-pins-app-installation")
GITHUB_LAB_PINS_PERMISSIONS = {"contents": "write", "metadata": "read", "pull_requests": "write"}
# The scheduled jobs' App (docs/schedules.md, "The scheduled jobs' own
# budget"): its three entries, each `value`, create-only, in the order they
# become known; its permissions, all of them: what schedule.yml's jobs mint
# today from the fleet's App (the snapshot's reads; the tickets and the
# digest's issues; a doctor's reruns and its note on a pull request), and
# nothing else. No Contents write, no Administration, no Secrets.
GITHUB_SCHEDULE_ENTRIES = ("github-schedule-app-id", "github-schedule-app-key", "github-schedule-app-installation")
GITHUB_SCHEDULE_PERMISSIONS = {"actions": "write", "checks": "read", "contents": "read", "issues": "write", "metadata": "read",
                               "pull_requests": "write", "statuses": "read"}
# The merge queue's App (docs/merge-queue.md; lab-infra helm/merge-queue): its
# three entries, each `value`, create-only; its permissions, all of them: what
# the queue does today with a person's sign-in (pushes its queue commits and
# merges, comments and labels, re-runs failed jobs; reads checks and
# statuses), and nothing else. No Administration, no Secrets, no Workflows.
GITHUB_MERGE_QUEUE_ENTRIES = ("github-merge-queue-app-id", "github-merge-queue-app-key", "github-merge-queue-app-installation")
GITHUB_MERGE_QUEUE_PERMISSIONS = {"actions": "write", "checks": "read", "contents": "write", "issues": "write", "metadata": "read",
                                  "pull_requests": "write", "statuses": "read"}


@dataclass(frozen=True)
class AppKind:
    """One App the lab makes for a single job of its own, by the same flow
    (Start, Create, Install; each entry create-only), told apart by its
    names and words: the scheduled jobs' App and the merge queue's. `body`:
    Start's flag; `name_of`: the GitHubSite field with its name."""
    kind: str
    body: str
    flag: str
    entries: tuple
    permissions: dict
    noun: str           # "scheduled jobs' App"
    purpose: str        # the record's "for the lab's ..."
    error: str          # the refusal code's prefix
    name_of: str
    about: str          # Start's words: what it is for
    granted: str        # the refusal's words for its permissions
    installed: str      # the words once it is installed
    install_to: str     # where to install it when the fleet's list is unknown


APP_KINDS = {
    "schedule": AppKind(
        "schedule", "schedule", "--schedule", GITHUB_SCHEDULE_ENTRIES, GITHUB_SCHEDULE_PERMISSIONS, "scheduled jobs' App", "scheduled jobs",
        "schedule_app", "schedule_name",
        "This is the scheduled jobs' own App: their GitHub allowance apart from the tick's and the work runs', with the permissions they "
        "use today and no others.",
        "the scheduled jobs' (Actions, Issues and Pull requests: write; Checks, Commit statuses, Contents and Metadata: read)",
        "from then on the scheduled jobs spend their own GitHub allowance, not the fleet's.",
        "the same repositories as the fleet's App: the control repository and every work repository"),
    "merge-queue": AppKind(
        "merge-queue", "merge_queue", "--merge-queue", GITHUB_MERGE_QUEUE_ENTRIES, GITHUB_MERGE_QUEUE_PERMISSIONS, "merge queue's App",
        "merge queue", "merge_queue_app", "merge_queue_name",
        "This is the merge queue's own App: it pushes its queue commits, merges on green and labels and comments on queued pull "
        "requests, with its own GitHub allowance and no person's sign-in.",
        "the merge queue's (Actions, Contents, Issues and Pull requests: write; Checks, Commit statuses and Metadata: read)",
        "the merge queue in the lab signs in with it from then on (lab-infra helm/merge-queue).",
        "the repositories the merge queue serves (lab-infra helm/merge-queue `repos`)"),
}
_REPO_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
_EVENTS_HOOK_RE = re.compile(r"https://[a-z0-9.-]{1,200}/in/[a-z0-9][a-z0-9-]{0,40}/github")
_WEBHOOK_SECRET_RE = re.compile(r"[!-~]{16,256}")
GITHUB_API = "https://api.github.com"
GITHUB_WEB = "https://github.com"
GITHUB_FLOW_SECONDS = 3600         # a manifest's code works for an hour; so does each state
GITHUB_CREATED_PATH = "/v1/connect/github/created"
GITHUB_INSTALLED_PATH = "/v1/connect/github/installed"
_ORG_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_SITE_RE = re.compile(r"https://[a-z0-9.-]{1,200}(/[A-Za-z0-9._~/-]{0,100})?")
_APP_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,33}")
_APP_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
_GITHUB_CODE_RE = re.compile(r"[A-Za-z0-9._-]{8,200}")
_GITHUB_FLOW_RE = re.compile(r"gfl_[A-Za-z0-9_-]{22}")
GITHUB_STALE = "This link was already used, or is from an older try. Run `bromigos connect github --company {company}` again."


@dataclass(frozen=True)
class Settings:
    store: S.Config
    public_base: str
    vault_addr: str
    vault_mount: str
    vault_auth: dict
    writer_url: str
    writer_token_file: str
    google: dict                       # business -> GoogleSite
    # The BRODEC bridge, which relays a founder's Connect from the phone and
    # the desktop over their end-to-end encrypted channel, inside the cluster:
    # its token's file, or "" (then only people's own sign-ins come in).
    bridge_token_file: str = ""
    google_auth_url: str = GOOGLE_AUTH_URL
    google_token_url: str = GOOGLE_TOKEN_URL
    tools: dict = field(default_factory=dict)   # business -> ToolsSite
    # The founders' stop, told at once (docs/connections.md, "Tokens and the
    # stop"): each business's broker's stop port and the bell's token file.
    # Empty: the stop lands by the lab's copy of the entry, as before.
    stop_brokers: dict = field(default_factory=dict)   # business -> http://host:port
    # Where the lab keeps the businesses' entries under the mount (config
    # `vault.prefix`): every path this receiver writes or checks
    # is below it, and only there.
    vault_prefix: str = DEFAULT_VAULT_PREFIX
    stop_token_file: str = ""
    setup: dict = field(default_factory=dict)   # business -> SetupSite
    github: dict = field(default_factory=dict)  # business -> GitHubSite
    github_api_url: str = GITHUB_API
    # Every https address the lab serves this receiver at, `public_base`
    # first (the private network's name, then the LAN's): GitHub's redirects
    # go back to the one the person's computer reached it on.
    public_bases: tuple = ()
    # The Claude pool (docs/accounts.md, "The Claude pool"): the business whose
    # accounts entry holds every company's Claude subscriptions, and the
    # businesses that share it. None: no `bromigos connect claude` here.
    claude_pool: "ClaudePool | None" = None
    # The agent seats' sign-in (docs/agent-seat-sso.md): where the lab's secret
    # store puts each company's certificate (`<dir>/<company>/certificate`), the
    # public half of its generated `saml-key`; never the key. '' for none.
    seat_sso_dir: str = ""

    def bases(self) -> tuple:
        return self.public_bases or (self.public_base,)


@dataclass(frozen=True)
class ClaudePool:
    business: str
    shared_with: tuple = ()


def parse_settings(text: str, store: S.Config) -> Settings:
    """The receiver's configuration (CONNECT_CONFIG), strictly. Every Vault
    path is one the lab-infra policy names: a wrong one would only be refused
    by Vault, but it is refused here first, so a typo never reads as a
    working connection."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise S.ConfigError("the receiver's configuration is not JSON") from error
    keys = {"public_base", "public_bases", "vault", "writer", "businesses", "bridge", "stop_bell", "google_auth_url", "google_token_url", "github_api_url",
            "claude_pool", "seat_sso"}
    if not isinstance(data, dict) or set(data) - keys or not {"public_base", "vault", "writer", "businesses"} <= set(data):
        raise S.ConfigError(f"the receiver's configuration has exactly {sorted(keys)} (the *_url ones for tests)")
    base = data["public_base"]
    if not isinstance(base, str) or not re.fullmatch(r"https://[a-z0-9.-]{1,200}", base):
        raise S.ConfigError("public_base is the receiver's https address on the private network, with no path")
    more = data.get("public_bases", [])
    if (not isinstance(more, list) or len(more) > 8
            or not all(isinstance(b, str) and re.fullmatch(r"https://[a-z0-9.-]{1,200}", b) for b in more)):
        raise S.ConfigError("public_bases is a list of the receiver's other https addresses (the LAN's name), with no path")
    bases = tuple(dict.fromkeys([base] + more))
    vault = data["vault"]
    if not isinstance(vault, dict) or set(vault) - {"addr", "mount", "auth", "prefix"} or not isinstance(vault.get("addr"), str) or not re.fullmatch(
            r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?", vault["addr"]):
        raise S.ConfigError("vault is {addr, mount, auth, prefix}")
    prefix = vault.get("prefix", DEFAULT_VAULT_PREFIX)
    if not isinstance(prefix, str) or not _PREFIX_RE.fullmatch(prefix):
        raise S.ConfigError("vault.prefix is where the lab keeps the businesses' entries: one to three lower-case path segments, like lab/agents")
    auth = vault.get("auth")
    if not (isinstance(auth, dict) and (set(auth) == {"kubernetes"} and isinstance(auth["kubernetes"], dict)
                                         and set(auth["kubernetes"]) == {"role", "jwt_file"}
                                         or set(auth) == {"token_file"} and isinstance(auth["token_file"], str))):
        raise S.ConfigError("vault.auth is {kubernetes: {role, jwt_file}} in the lab, or {token_file} in a test")
    writer = data["writer"]
    if not isinstance(writer, dict) or set(writer) != {"url", "token_file"} or not all(isinstance(v, str) for v in writer.values()):
        raise S.ConfigError("writer is {url, token_file}: the store's writers' port and this receiver's writer token")
    google, tools, setup, github = {}, {}, {}, {}
    for name, entry in (data["businesses"] or {}).items():
        if name not in store.tenants:
            raise S.ConfigError(f"businesses.{name} is not a company of the store")
        if not isinstance(entry, dict) or set(entry) - {"google", "tools", "generated", "remains", "github"}:
            raise S.ConfigError(f"businesses.{name} has google, tools, generated, remains and github")
        if "github" in entry:
            gh = entry["github"]
            if (not isinstance(gh, dict) or set(gh) - {"app_name", "events_hook", "events_name", "lab_pins_repository", "lab_pins_name", "schedule_name",
                                                       "merge_queue_name", "account"} != {"org", "site"}
                    or not isinstance(gh.get("org"), str)
                    or not _ORG_RE.fullmatch(gh["org"]) or not isinstance(gh.get("site"), str) or not _SITE_RE.fullmatch(gh["site"])
                    or not isinstance(gh.get("app_name", "x"), str) or not _APP_NAME_RE.fullmatch(gh.get("app_name", "x"))):
                raise S.ConfigError(f"businesses.{name}.github is {{org, site, app_name}}: the GitHub organisation, the company's https site, "
                                    "and the App's name (at most 34 characters)")
            hook = gh.get("events_hook", "")
            if hook and not (isinstance(hook, str) and _EVENTS_HOOK_RE.fullmatch(hook) and hook.endswith(f"/in/{name}/github")):
                raise S.ConfigError(f"businesses.{name}.github.events_hook is https://<the relay>/in/{name}/github")
            if not isinstance(gh.get("events_name", "x"), str) or not _APP_NAME_RE.fullmatch(gh.get("events_name", "x")):
                raise S.ConfigError(f"businesses.{name}.github.events_name is the events App's name (at most 34 characters)")
            pins = gh.get("lab_pins_repository", "")
            if pins and not (isinstance(pins, str) and _REPO_NAME_RE.fullmatch(pins)):
                raise S.ConfigError(f"businesses.{name}.github.lab_pins_repository is the name of one repository of the organisation")
            if not isinstance(gh.get("lab_pins_name", "x"), str) or not _APP_NAME_RE.fullmatch(gh.get("lab_pins_name", "x")):
                raise S.ConfigError(f"businesses.{name}.github.lab_pins_name is the lab-pins App's name (at most 34 characters)")
            if not isinstance(gh.get("schedule_name", "x"), str) or not _APP_NAME_RE.fullmatch(gh.get("schedule_name", "x")):
                raise S.ConfigError(f"businesses.{name}.github.schedule_name is the scheduled jobs' App's name (at most 34 characters)")
            if not isinstance(gh.get("merge_queue_name", "x"), str) or not _APP_NAME_RE.fullmatch(gh.get("merge_queue_name", "x")):
                raise S.ConfigError(f"businesses.{name}.github.merge_queue_name is the merge queue's App's name (at most 34 characters)")
            if gh.get("account", "organization") not in ("organization", "user"):
                raise S.ConfigError(f"businesses.{name}.github.account is organization (the default) or user (a person's own account)")
            if gh.get("account") == "user" and pins:
                raise S.ConfigError(f"businesses.{name}.github: the lab's pin bot is the lab's own organisation's, never on a person's account")
            github[name] = GitHubSite(gh["org"], gh["site"], gh.get("app_name") or f"{name} lab reader"[:34], hook,
                                      gh.get("events_name") or (f"{name} lab events"[:34] if hook else ""), pins,
                                      gh.get("lab_pins_name") or (f"{name} lab pins"[:34] if pins else ""),
                                      user=gh.get("account") == "user", schedule_name=gh.get("schedule_name") or f"{name} scheduled jobs"[:34],
                                      merge_queue_name=gh.get("merge_queue_name") or f"{name} merge queue"[:34])
        if "generated" in entry or "remains" in entry:
            made, left = entry.get("generated") or [], entry.get("remains") or []
            if (not isinstance(made, list) or not all(isinstance(g, dict) and set(g) == {"name", "kind"} and isinstance(g["name"], str)
                                                      and _GENERATED_NAME_RE.fullmatch(g["name"]) and g["kind"] in GENERATED_KINDS for g in made)
                    or len({g["name"] for g in made}) != len(made) or len(made) > 50):
                raise S.ConfigError(f"businesses.{name}.generated is a list of {{name, kind}}: a short lower-case name, each once, and a kind of "
                                    f"{sorted(GENERATED_KINDS)}")
            if not isinstance(left, list) or not all(isinstance(r, str) and 0 < len(r) <= 300 and "\n" not in r for r in left) or len(left) > 20:
                raise S.ConfigError(f"businesses.{name}.remains is a list of lines: what the receiver cannot make, and what makes it")
            setup[name] = SetupSite(tuple((g["name"], g["kind"]) for g in made), tuple(left))
        t = entry.get("tools")
        if t is not None:
            if not isinstance(t, dict) or set(t) - {"admin", "connections", "stop", "uses"} or not all(isinstance(t.get(k, False), bool) for k in ("admin", "stop")):
                raise S.ConfigError(f"businesses.{name}.tools is {{admin: bool, connections: {{name: client|token}}, stop: bool, uses: {{name: words}}}}")
            conns = t.get("connections") or {}
            if not isinstance(conns, dict) or not all(isinstance(k, str) and _CONN_RE.fullmatch(k) and k != "stop" and v in ("client", "token")
                                                      for k, v in conns.items()):
                raise S.ConfigError(f"businesses.{name}.tools.connections maps a connection's name (lower case) to client or token")
            uses = t.get("uses") or {}
            if not isinstance(uses, dict) or not all(k in conns and isinstance(v, str) and 0 < len(v) <= 300 and "\n" not in v
                                                     for k, v in uses.items()):
                raise S.ConfigError(f"businesses.{name}.tools.uses maps a connection it names to a line saying what reads it")
            tools[name] = ToolsSite(bool(t.get("admin")), dict(conns), bool(t.get("stop")), dict(uses))
        g = entry.get("google")
        if g is None:
            continue
        keys = set(g) - {"app_client"} if isinstance(g, dict) else set()
        if not isinstance(g, dict) or keys not in ({"vault_path", "clients_path", "clients_dir", "domain"}, {"vault_path", "clients_path", "clients_dir", "accounts"}):
            raise S.ConfigError(f"businesses.{name}.google is {{vault_path, clients_path, clients_dir, domain or accounts, app_client}}")
        if g.get("app_client", "desktop") not in ("desktop", "android"):
            raise S.ConfigError(f"businesses.{name}.google.app_client is desktop or android")
        if g["vault_path"] != f"{prefix}/google/{name}" or g["clients_path"] != f"{prefix}/connect/{name}/google-clients":
            raise S.ConfigError(f"businesses.{name}.google: the paths are {prefix}/google/{name} and {prefix}/connect/{name}/google-clients")
        if "domain" in g and (not isinstance(g["domain"], str) or not re.fullmatch(r"[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+", g["domain"])):
            raise S.ConfigError(f"businesses.{name}.google.domain is the business's Google domain")
        accounts = g.get("accounts", [])
        if "accounts" in g and (not isinstance(accounts, list) or not 1 <= len(accounts) <= 10
                                or not all(isinstance(a, str) and a == a.lower() and _EMAIL_RE.fullmatch(a) for a in accounts)):
            raise S.ConfigError(f"businesses.{name}.google.accounts lists a person's own exact addresses (1 to 10, lowercase)")
        google[name] = GoogleSite(g["vault_path"], g["clients_path"], g["clients_dir"], g.get("domain", ""), g.get("app_client", "desktop"),
                                  tuple(accounts))
    bridge = data.get("bridge")
    if bridge is not None and (not isinstance(bridge, dict) or set(bridge) != {"token_file"} or not isinstance(bridge["token_file"], str)):
        raise S.ConfigError("bridge is {token_file}: the BRODEC bridge's token for this receiver")
    bell = data.get("stop_bell")
    if bell is not None:
        if (not isinstance(bell, dict) or set(bell) != {"token_file", "brokers"} or not isinstance(bell["token_file"], str)
                or not isinstance(bell["brokers"], dict)):
            raise S.ConfigError("stop_bell is {token_file, brokers: {business: http://host:port}}")
        for name, url in bell["brokers"].items():
            if name not in tools or not tools[name].stop:
                raise S.ConfigError(f"stop_bell.brokers.{name}: a business whose tools take the stop")
            if not isinstance(url, str) or not re.fullmatch(r"http://[a-z0-9.-]{1,200}:[0-9]{2,5}", url):
                raise S.ConfigError(f"stop_bell.brokers.{name} is the broker's stop port, http://host:port")
    pool = None
    raw_pool = data.get("claude_pool")
    if raw_pool is not None:
        if (not isinstance(raw_pool, dict) or set(raw_pool) != {"business", "shared_with"} or not isinstance(raw_pool["shared_with"], list)
                or not isinstance(raw_pool["business"], str) or not _SLUG_RE.fullmatch(raw_pool["business"])
                or not all(isinstance(b, str) and _SLUG_RE.fullmatch(b) and b != raw_pool["business"] for b in raw_pool["shared_with"])):
            raise S.ConfigError("claude_pool is {business, shared_with: [the other businesses]}: where the Claude pool's entry is, and who shares it")
        pool = ClaudePool(raw_pool["business"], tuple(raw_pool["shared_with"]))
    seat_sso = data.get("seat_sso")
    if seat_sso is not None and (not isinstance(seat_sso, dict) or set(seat_sso) != {"dir"} or not isinstance(seat_sso["dir"], str)
                                 or not seat_sso["dir"].startswith("/")):
        raise S.ConfigError("seat_sso is {dir}: where the agent seats' certificates are, one folder per company")
    return Settings(store=store, public_base=base, claude_pool=pool, seat_sso_dir=(seat_sso or {}).get("dir", ""), vault_addr=vault["addr"], vault_mount=vault.get("mount") or "secret", vault_auth=auth, vault_prefix=prefix,
                    writer_url=writer["url"], writer_token_file=writer["token_file"], google=google, tools=tools,
                    bridge_token_file=(bridge or {}).get("token_file", ""),
                    stop_brokers=dict((bell or {}).get("brokers") or {}), stop_token_file=(bell or {}).get("token_file", ""), setup=setup,
                    google_auth_url=data.get("google_auth_url", GOOGLE_AUTH_URL), google_token_url=data.get("google_token_url", GOOGLE_TOKEN_URL),
                    github=github, github_api_url=data.get("github_api_url", GITHUB_API), public_bases=bases)


# ------------------------------------------------------------------ Vault: write, never read

class VaultError(Exception):
    def __init__(self, reason: str, status: int = 0):
        super().__init__(reason)
        self.reason, self.status = reason, status


def _http(method: str, url: str, headers: dict, body: bytes | None, timeout: float = 15.0) -> tuple:
    """(status, the answer's bytes). No proxy, no redirects."""
    opener = urllib.request.build_opener(S._NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(1024 * 1024)
    except urllib.error.HTTPError as error:
        return error.code, error.read(1024 * 1024)


class Vault:
    """The receiver's Vault identity: a token from Kubernetes auth (or a file,
    in a test), kept until shortly before its lease ends. Writes only."""

    def below(self, path: str) -> str | None:
        """What follows the receiver's prefix in `path` (Settings.vault_prefix),
        or None for a path outside it: nothing is written anywhere else."""
        head = self.settings.vault_prefix + "/"
        return path[len(head):] if isinstance(path, str) and path.startswith(head) else None

    def __init__(self, settings: Settings, send=_http, clock=time.time):
        self.settings, self.send, self.clock = settings, send, clock
        self._token, self._until = None, 0.0
        self._lock = threading.Lock()

    def token(self) -> str:
        auth = self.settings.vault_auth
        if "token_file" in auth:
            try:
                with open(auth["token_file"], encoding="ascii") as handle:
                    value = handle.read(512).strip()
            except (OSError, UnicodeDecodeError):
                value = ""
            if not re.fullmatch(r"[A-Za-z0-9._-]{20,256}", value):
                raise VaultError("no_vault_token")
            return value
        with self._lock:
            if self._token and self.clock() < self._until:
                return self._token
            try:
                with open(auth["kubernetes"]["jwt_file"], encoding="ascii") as handle:
                    jwt = handle.read(16384).strip()
            except OSError as error:
                raise VaultError("no_service_account_token") from error
            body = json.dumps({"role": auth["kubernetes"]["role"], "jwt": jwt}).encode("ascii")
            try:
                status, raw = self.send("POST", f"{self.settings.vault_addr}/v1/auth/kubernetes/login", {"Content-Type": "application/json"}, body)
            except (urllib.error.URLError, OSError) as error:
                raise VaultError("vault_unreachable") from error
            if status != 200:
                raise VaultError("vault_login_refused", status)
            answer = json.loads(raw).get("auth") or {}
            self._token = answer.get("client_token")
            self._until = self.clock() + max(30, int(answer.get("lease_duration") or 0) - 60)
            if not self._token:
                raise VaultError("vault_login_refused", status)
            return self._token

    # The one field a patch may change: who may use a further Google account.
    # Vault cannot limit a patch to one field, so this code does: the
    # customer-material marking and the sign-in itself only ever change with
    # a fresh sign-in (a whole new version, `put`), never here.
    PATCHABLE = frozenset({"use"})

    def patch(self, path: str, data: dict) -> None:
        """Change who may use a further Google account (its field `use`, a
        JSON merge patch; KV version 2), never reading the entry. Refused for
        any other field, any other entry, and when there is none."""
        rest = self.below(path)
        if rest is None or not _PATH_RE.fullmatch(rest) or not re.fullmatch(r"google/[a-z0-9-]{1,40}/[a-z][a-z0-9-]{0,30}", rest):
            raise VaultError("path_not_a_connection")
        if not data or set(data) - self.PATCHABLE or data.get("use") not in USES:
            raise VaultError("field_not_patchable")
        body = json.dumps({"data": data}).encode("utf-8")
        url = f"{self.settings.vault_addr}/v1/{self.settings.vault_mount}/data/{path}"
        try:
            status, _raw = self.send("PATCH", url, {"X-Vault-Token": self.token(), "Content-Type": "application/merge-patch+json"}, body)
        except (urllib.error.URLError, OSError) as error:
            raise VaultError("vault_unreachable") from error
        if status == 404:
            raise VaultError("no_such_entry", status)
        if status not in (200, 204):
            raise VaultError("vault_refused", status)

    def patch_account(self, business: str, number: int, data: dict) -> None:
        """One Claude subscription of the pool (docs/accounts.md): a JSON merge
        patch of its own fields alone, claude_<n>, claude_<n>_issued and
        claude_<n>_label, of <prefix>/accounts/<business>; every other
        field (the other accounts, the gateway and review keys, a lead's token)
        stays as it is, and nothing is read. Refused for any other field."""
        allowed = {f"claude_{number}", f"claude_{number}_issued", f"claude_{number}_label"}
        if not _SLUG_RE.fullmatch(business) or not 1 <= number <= 99 or not data or set(data) - allowed:
            raise VaultError("field_not_patchable")
        body = json.dumps({"data": data}).encode("utf-8")
        url = f"{self.settings.vault_addr}/v1/{self.settings.vault_mount}/data/{self.settings.vault_prefix}/accounts/{business}"
        try:
            status, _raw = self.send("PATCH", url, {"X-Vault-Token": self.token(), "Content-Type": "application/merge-patch+json"}, body)
        except (urllib.error.URLError, OSError) as error:
            raise VaultError("vault_unreachable") from error
        if status == 404:
            raise VaultError("no_such_entry", status)
        if status not in (200, 204):
            raise VaultError("vault_refused", status)

    def put(self, path: str, data: dict) -> None:
        """Replace the entry's latest version with `data` (KV version 2: a new
        version; create or update). Never read first: this identity may not."""
        if not _PATH_RE.fullmatch(self.below(path) or ""):
            raise VaultError("path_not_a_connection")
        body = json.dumps({"data": data}).encode("utf-8")
        url = f"{self.settings.vault_addr}/v1/{self.settings.vault_mount}/data/{path}"
        try:
            status, _raw = self.send("POST", url, {"X-Vault-Token": self.token(), "Content-Type": "application/json"}, body)
        except (urllib.error.URLError, OSError) as error:
            raise VaultError("vault_unreachable") from error
        if status not in (200, 204):
            raise VaultError("vault_refused", status)

    def create(self, path: str, data: dict) -> str:
        """Write a new entry once, never reading it: `made`, or `already`
        when one is there (KV version 2, check-and-set 0). Under the
        receiver's create-only policy on <prefix>/generated/+/+ an
        existing entry is refused by Vault before the check-and-set: writing
        to it would need `update`, which the policy lacks (403). So a 403
        reads as `already` only when this token's own capabilities on that
        exact path include `create` (sys/capabilities-self): Vault allows
        creating it, so what it refused was an update, of an entry that
        exists. Any other 403 (the policy is not there, the token was
        revoked) is a failure, as is everything else. A 400 for the
        check-and-set (with `update`, an existing entry) is `already` too."""
        if not _GENERATED_PATH_RE.fullmatch(self.below(path) or ""):
            raise VaultError("path_not_generated")
        body = json.dumps({"options": {"cas": 0}, "data": data}).encode("utf-8")
        url = f"{self.settings.vault_addr}/v1/{self.settings.vault_mount}/data/{path}"
        try:
            status, raw = self.send("POST", url, {"X-Vault-Token": self.token(), "Content-Type": "application/json"}, body)
        except (urllib.error.URLError, OSError) as error:
            raise VaultError("vault_unreachable") from error
        if status in (200, 204):
            return "made"
        if status == 400 and "check-and-set" in _vault_errors(raw):
            return "already"
        if status == 403 and "create" in self.capabilities(path):
            return "already"
        raise VaultError("vault_refused", status)

    def retire(self, path: str) -> None:
        """Destroy one of an egress App's three entries, every version and its
        metadata (KV version 2 `DELETE metadata/<path>`), never reading it:
        so a create-only write (check-and-set 0) makes it again. Only those
        three names (the policy's one metadata path and its only delete:
        generated/+/github-app-*), and only for an App GitHub says is gone.
        An entry that isn't there is no error (Vault answers 204)."""
        if not _RETIRE_PATH_RE.fullmatch(self.below(path) or ""):
            raise VaultError("path_not_retirable")
        url = f"{self.settings.vault_addr}/v1/{self.settings.vault_mount}/metadata/{path}"
        try:
            status, _raw = self.send("DELETE", url, {"X-Vault-Token": self.token()}, None)
        except (urllib.error.URLError, OSError) as error:
            raise VaultError("vault_unreachable") from error
        if status not in (200, 204):
            raise VaultError("vault_refused", status)

    def capabilities(self, path: str) -> list:
        """This token's capabilities on one path (sys/capabilities-self):
        what its policy allows there, whatever is or is not stored. [] when
        Vault does not say."""
        full = f"{self.settings.vault_mount}/data/{path}"
        try:
            status, raw = self.send("POST", f"{self.settings.vault_addr}/v1/sys/capabilities-self", {"X-Vault-Token": self.token(),
                                                                                                      "Content-Type": "application/json"},
                                    json.dumps({"paths": [full]}).encode("utf-8"))
            found = json.loads(raw).get(full) if status == 200 else None
        except (urllib.error.URLError, OSError, ValueError, AttributeError):
            return []
        return [c for c in found if isinstance(c, str)] if isinstance(found, list) else []

    def delete(self, path: str) -> None:
        """Delete the entry's latest version (Disconnect): the lab's copy then
        empties and the broker signs the business out."""
        if not _PATH_RE.fullmatch(self.below(path) or ""):
            raise VaultError("path_not_a_connection")
        url = f"{self.settings.vault_addr}/v1/{self.settings.vault_mount}/data/{path}"
        try:
            status, _raw = self.send("DELETE", url, {"X-Vault-Token": self.token()}, None)
        except (urllib.error.URLError, OSError) as error:
            raise VaultError("vault_unreachable") from error
        if status not in (200, 204):
            raise VaultError("vault_refused", status)


def _vault_errors(raw: bytes) -> str:
    try:
        return " ".join(str(e) for e in (json.loads(raw).get("errors") or []))
    except (ValueError, AttributeError, TypeError):
        return ""


# ------------------------------------------------------------------ Google

def pkce() -> tuple:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def consent_url(settings: Settings, client_id: str, redirect: str, challenge: str, state: str, domain: str, mail: bool = False,
                accounts: tuple = ()) -> str:
    """Google's consent page: `hd` for a Workspace domain; for a consumer
    account, Google's own hint at the one address (when there is one). Both
    are hints only: `check_answer` holds the account to them."""
    query = {"client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(google_scopes(mail)),
             "access_type": "offline", "prompt": "consent", "include_granted_scopes": "false", "state": state,
             "code_challenge": challenge, "code_challenge_method": "S256"}
    if domain:
        query["hd"] = domain
    elif len(accounts) == 1:
        query["login_hint"] = accounts[0]
    return settings.google_auth_url + "?" + urllib.parse.urlencode(query)


# What Google's token endpoint answers, in a founder's words. Every one is
# `exchange_failed` to a screen that only knows the codes (the phone's
# contract, PHONE-CONNECT.md), with the sentence beside it.
GOOGLE_ERRORS = {
    "invalid_grant": "Google didn't accept the sign-in's one-time code (it was used, expired, or made for another sign-in): connect again.",
    "invalid_client": "Google didn't recognise the business's sign-in client: hand the lab the client file again.",
    "redirect_uri_mismatch": "The sign-in client doesn't list this redirect: check the client's type and its redirect in Google Cloud.",
    "unauthorized_client": "The sign-in client isn't allowed to do this: check its type in Google Cloud.",
    "invalid_request": "Google refused the request as malformed: connect again.",
}


def exchange(settings: Settings, code: str, client_id: str, secret: str | None, redirect: str, verifier: str, send=_http) -> dict:
    form = {"grant_type": "authorization_code", "code": code, "client_id": client_id, "redirect_uri": redirect}
    if verifier:
        form["code_verifier"] = verifier
    if secret:
        form["client_secret"] = secret
    try:
        status, raw = send("POST", settings.google_token_url, {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                           urllib.parse.urlencode(form).encode("ascii"))
    except (urllib.error.URLError, OSError) as error:
        raise Refused("exchange_failed", "Google couldn't be reached from the lab: try again in a minute.", 502) from error
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        raise Refused("exchange_failed", "Google's answer couldn't be read: connect again.", 502)
    if status != 200:
        word = data.get("error") if isinstance(data.get("error"), str) else ""
        raise Refused("exchange_failed", GOOGLE_ERRORS.get(word, "Google refused the sign-in: connect again."), 400)
    return data


def check_answer(answer: dict, domain: str, mail: bool = False, accounts: tuple = ()) -> tuple:
    """(the refresh token, the account's address), or Refused saying what is
    missing: the same refusals as scripts/google_signin.py `check`. With
    mail, every permission includes mail's two. A consumer account
    (`accounts`, no domain) is one of those exact addresses, verified by
    Google; a Workspace account is on `domain`."""
    refresh = answer.get("refresh_token")
    if not isinstance(refresh, str) or not _SECRET_RE.fullmatch(refresh):
        raise Refused("no_refresh_token", "Google didn't give lasting access: remove the app's access at myaccount.google.com/connections, then connect again.")
    granted = set(str(answer.get("scope") or "").split())
    missing = [s.rsplit("/", 1)[-1] for s in google_scopes(mail) if s not in granted and not (s == "email" and "https://www.googleapis.com/auth/userinfo.email" in granted)]
    if missing:
        raise Refused("scopes_missing", f"Not every permission was allowed ({', '.join(missing)}): connect again and tick every box.")
    if answer.get("refresh_token_expires_in"):
        raise Refused("time_limited", "Google gave time-limited access: connect again and choose no end date.")
    email, hosted, verified = "", "", False
    token = answer.get("id_token")
    if isinstance(token, str) and token.count(".") == 2:
        try:
            payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==").decode("utf-8"))
            email, hosted = str(payload.get("email") or ""), str(payload.get("hd") or "")
            verified = payload.get("email_verified") in (True, "true")
        except (ValueError, UnicodeDecodeError):
            pass
    if not domain:
        if not accounts or email.lower() not in accounts or not verified or not _EMAIL_RE.fullmatch(email):
            raise Refused("wrong_account", f"That account isn't {' or '.join(accounts) or 'the one named'}: choose that Google account.")
        return refresh, email.lower()
    if hosted.lower() != domain or not email.lower().endswith("@" + domain) or not _EMAIL_RE.fullmatch(email):
        raise Refused("wrong_domain", f"That account isn't one of {domain}'s: choose the business's own Google account.")
    return refresh, email.lower()


def mail_marking(value) -> dict:
    """The founder's answer to "whose mail is customers'": {"domains",
    "addresses", "labels"}, each a list (empty for none), strictly: another
    key or another shape is refused. Domains and addresses lowercase."""
    if not isinstance(value, dict) or set(value) - set(MAIL_MARK_KEYS):
        raise Refused("customer_mail_needed", ASK_CUSTOMER_MAIL)
    out = {}
    for key, pattern in (("domains", _MAIL_DOMAIN_RE), ("addresses", _MAIL_ADDRESS_RE), ("labels", _MAIL_LABEL_RE)):
        items = value.get(key, [])
        if not isinstance(items, list) or len(items) > 50 or not all(isinstance(i, str) for i in items):
            raise Refused("customer_mail_needed", ASK_CUSTOMER_MAIL)
        items = [i.lower() for i in items] if key != "labels" else items
        if not all(pattern.fullmatch(i) for i in items):
            raise Refused("customer_mail_needed", ASK_CUSTOMER_MAIL)
        out[key] = sorted(set(items))
    return out


def customer_marking(value, mail: bool = False) -> dict:
    """The founder's answer to "which folders, drives or calendars hold
    customers' material": {"none": true}, or ids under folders, drives,
    calendars (and labels). Required: no sign-in starts without it. Mail's
    marking rides inside it, `{"mail": {...}}` (mail_marking), required when
    the sign-in includes mail; absent, there is no mail marking."""
    if not isinstance(value, dict) or not value:
        raise Refused("customer_data_needed", ASK_CUSTOMER_DATA)
    marked_mail = None
    if "mail" in value:
        value = dict(value)
        marked_mail = mail_marking(value.pop("mail"))
    elif mail:
        raise Refused("customer_mail_needed", ASK_CUSTOMER_MAIL)
    if value == {"none": True}:
        return {"none": True, **({"mail": marked_mail} if marked_mail is not None else {})}
    if not value or set(value) - {"folders", "drives", "calendars", "labels"}:
        raise Refused("customer_data_needed", ASK_CUSTOMER_DATA)
    out = {}
    for key, items in value.items():
        if not isinstance(items, list) or len(items) > 50 or not all(isinstance(i, str) and _ITEM_RE.fullmatch(i) for i in items):
            raise Refused("customer_data_needed", ASK_CUSTOMER_DATA)
        if items:
            out[key] = sorted(set(items))
    if not out:
        raise Refused("customer_data_needed", ASK_CUSTOMER_DATA)
    if marked_mail is not None:
        out["mail"] = marked_mail
    return out


def ends_in(value: str) -> str:
    return "••••" + value[-4:]


# ------------------------------------------------------------------ the one state machine

@dataclass
class Flow:
    """One sign-in, from Start to Finish, whichever door it came in by: the
    PKCE verifier and the state stay here; only the consent URL leaves."""
    flow_id: str
    state: str
    company: str
    kind: str
    sub: str
    device: str
    who: str
    client: str                        # the business's client the code is redeemed with: web, desktop or android
    redirect: str                      # the redirect the consent URL names (and the token request repeats)
    verifier: str
    customer_data: dict
    surface: str
    expires: float
    status: str = "pending"            # pending | done | refused
    connection: str = ""               # "" for the business's default account, else its name
    use: str = "all"                   # who may use it: all (every agent) or meeting (the meeting agent only)
    replace: bool = False              # the founder was asked before replacing an account of this name
    mail: bool = False                 # the sign-in asks for mail's two permissions too (GOOGLE_MAIL_SCOPES)
    word: str = ""
    words: str = ""
    as_whom: str = ""


@dataclass
class Flows:
    clock: object = time.time
    _by_state: dict = field(default_factory=dict)
    _by_id: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, flow: Flow) -> None:
        with self._lock:
            now = self.clock()
            for key in [k for k, f in self._by_id.items() if f.expires + FLOW_SECONDS < now]:
                self._by_state.pop(self._by_id.pop(key).state, None)
            if len(self._by_id) >= MAX_FLOWS:
                raise Refused("busy", "Too many sign-ins are open at once: wait a few minutes.", 503)
            self._by_state[flow.state], self._by_id[flow.flow_id] = flow, flow

    def take(self, state: str) -> Flow:
        """The flow this state names, once: whatever happens next, it is used."""
        with self._lock:
            flow = self._by_state.get(state)
            if flow is None:
                raise Refused("state_unknown", "That sign-in isn't one the lab started: start again.")
            if flow.status != "pending":
                raise Refused("state_used", "That sign-in was finished already: start again.")
            if self.clock() > flow.expires:
                flow.status, flow.word, flow.words = "refused", "state_expired", "That sign-in took too long: start again."
                raise Refused("state_expired", flow.words)
            flow.status = "finishing"
            return flow

    def get(self, flow_id: str) -> Flow | None:
        with self._lock:
            return self._by_id.get(flow_id)


@dataclass
class GitHubFlow:
    """One `bromigos connect github`, from Start to the install: its states
    (one per GitHub callback, each used once) are bound to the owner's
    account and the company; the App's key is never kept here."""
    flow_id: str
    company: str
    sub: str
    who: str
    surface: str
    expires: float
    status: str = "pending"            # pending (Create next) | installing (Install next) | done | refused
    kind: str = "egress"               # egress (the reads App) | events (the events App) | lab-pins (the pin bot's App) | an APP_KINDS kind
    app_name: str = ""
    app_slug: str = ""
    install_url: str = ""
    entries: dict = field(default_factory=dict)     # entry name -> made | already | failed
    word: str = ""
    words: str = ""


@dataclass
class GitHubStates:
    """The states the receiver issued for GitHub's two callbacks: each names
    one flow and one step (`created` or `installed`), works once, and
    expires an hour after it was issued. A used or expired one is kept
    until an hour past its end, so its page can say so plainly."""
    clock: object = time.time
    _states: dict = field(default_factory=dict)     # state -> [flow, step, expires, used]
    _flows: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, flow: GitHubFlow) -> None:
        with self._lock:
            now = self.clock()
            for key in [k for k, f in self._flows.items() if f.expires + GITHUB_FLOW_SECONDS < now]:
                del self._flows[key]
            for key in [k for k, s in self._states.items() if s[2] + GITHUB_FLOW_SECONDS < now]:
                del self._states[key]
            if len(self._flows) >= MAX_FLOWS:
                raise Refused("busy", "Too many connects are open at once: wait a few minutes.", 503)
            self._flows[flow.flow_id] = flow

    def issue(self, flow: GitHubFlow, step: str) -> str:
        state = secrets.token_urlsafe(32)
        with self._lock:
            expires = self.clock() + GITHUB_FLOW_SECONDS
            self._states[state] = [flow, step, expires, False]
            flow.expires = max(flow.expires, expires)
        return state

    def take(self, state: str, step: str) -> GitHubFlow:
        """The flow this state names, once, for this step; Refused with the
        company (when known) for anything else: never issued, used,
        expired, or the other step's."""
        with self._lock:
            held = self._states.get(state) if isinstance(state, str) and _STATE_RE.fullmatch(state) else None
            if held is None:
                raise Refused("state_unknown", GITHUB_STALE.format(company="NAME"))
            flow, kind, expires, used = held
            words = GITHUB_STALE.format(company=flow.company)
            if used:
                raise Refused("state_used", words)
            if kind != step:
                raise Refused("state_unknown", words)
            held[3] = True
            if self.clock() > expires:
                if flow.status in ("pending", "installing"):
                    flow.status, flow.word, flow.words = "refused", "state_expired", "The hour this connect had ran out: " + words
                raise Refused("state_expired", words)
            return flow

    def get(self, flow_id: str) -> GitHubFlow | None:
        with self._lock:
            return self._flows.get(flow_id)


def github_manifest(site: GitHubSite, base: str) -> dict:
    """The egress App's manifest, exactly: read-only by construction. Its
    only permissions are Contents: read and Metadata: read; no webhook is
    active and no event is asked for; it is private (installable only on
    the organisation that owns it). GitHub's redirects go to this receiver
    at `base`, an address the lab serves it at that the person's own
    computer reached it on: they are the browser's, so nothing of the lab
    is reachable from outside. No `setup_on_update`: the setup address is
    used once, at the install."""
    return {"name": site.app_name, "url": site.site, "public": False, "default_permissions": dict(GITHUB_PERMISSIONS), "default_events": [],
            "hook_attributes": {"url": site.site, "active": False}, "redirect_url": base + GITHUB_CREATED_PATH,
            "setup_url": base + GITHUB_INSTALLED_PATH}


def github_events_manifest(site: GitHubSite, base: str) -> dict:
    """The events App's manifest, exactly (docs/events.md, "The events
    App"): every permission read, the events the bus wants, its webhook
    active at the company's relay address (outside the lab: the relay is
    a Worker on our account), private. Its webhook secret is GitHub's (or,
    when GitHub gives none, the lab's, set right after Create)."""
    return {"name": site.events_name, "url": site.site, "public": False, "default_permissions": dict(GITHUB_EVENTS_PERMISSIONS),
            "default_events": list(GITHUB_EVENTS), "hook_attributes": {"url": site.events_hook, "active": True},
            "redirect_url": base + GITHUB_CREATED_PATH, "setup_url": base + GITHUB_INSTALLED_PATH}


def github_lab_pins_manifest(site: GitHubSite, base: str) -> dict:
    """The lab's pin bot's App's manifest, exactly (docs/lab-pins.md):
    Contents and Pull requests: write and Metadata: read, nothing else; no
    webhook and no event; private. Its owner installs it on the lab's
    infrastructure repository alone."""
    return {"name": site.lab_pins_name, "url": site.site, "public": False, "default_permissions": dict(GITHUB_LAB_PINS_PERMISSIONS),
            "default_events": [], "hook_attributes": {"url": site.site, "active": False}, "redirect_url": base + GITHUB_CREATED_PATH,
            "setup_url": base + GITHUB_INSTALLED_PATH}


def github_app_manifest(spec: AppKind, site: GitHubSite, base: str) -> dict:
    """An AppKind's manifest, exactly: its permissions, nothing else; no
    webhook and no event; private."""
    return {"name": getattr(site, spec.name_of), "url": site.site, "public": False, "default_permissions": dict(spec.permissions),
            "default_events": [], "hook_attributes": {"url": site.site, "active": False}, "redirect_url": base + GITHUB_CREATED_PATH,
            "setup_url": base + GITHUB_INSTALLED_PATH}


def flow_entries(flow) -> tuple:
    if flow.kind == "lab-pins":
        return GITHUB_LAB_PINS_ENTRIES
    if flow.kind in APP_KINDS:
        return APP_KINDS[flow.kind].entries
    return GITHUB_EVENTS_ENTRIES + (EVENT_RELAY_KEY,) if flow.kind == "events" else GITHUB_ENTRIES


def app_jwt(app_id: int, pem: str, now: float) -> str:
    """A GitHub App's own JWT (RS256, nine minutes, issued a minute back for
    clock drift), for the one call the events App's Create needs."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = b64(json.dumps({"iat": int(now) - 60, "exp": int(now) + 540, "iss": str(app_id)}, separators=(",", ":")).encode())
    return f"{head}.{claims}.{b64(key.sign(f'{head}.{claims}'.encode('ascii'), padding.PKCS1v15(), hashes.SHA256()))}"


# ------------------------------------------------------------------ the receiver

PAGE = ("<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>{title}</title><body style='font:16px/1.5 system-ui,sans-serif;max-width:34em;margin:3em auto;padding:0 1em;"
        "background:#101418;color:#e8eef2'><h1 style='font-size:1.4em'>{title}</h1><p>{words}</p>"
        "<p style='color:#9aa7b0'>You can close this tab.</p></body></html>")


def page(status: int, title: str, words: str) -> S.Download:
    body = PAGE.format(title=html.escape(title), words=html.escape(words)).encode("utf-8")
    return S.Download(status, {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(body)), "Referrer-Policy": "no-referrer",
                               "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"},
                      iter([body]), lambda: None)


def redirect(url: str) -> S.Download:
    """Send the browser on (GitHub's install page): no body, no referrer."""
    return S.Download(303, {"Location": url, "Content-Length": "0", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"},
                      iter([b""]), lambda: None)


def _answer(status: int, doc: dict) -> tuple:
    return status, dict({"schema": 1}, **doc)


def _refusal(refused: Refused) -> tuple:
    return refused.status, {"schema": 1, "error": {"code": refused.word, "message": refused.words}}


@dataclass(frozen=True)
class Caller:
    sub: str
    device: str
    who: str                           # a name for the record: "Nick", or "A founder"
    via: str                           # person | bridge


@dataclass
class Receiver:
    settings: Settings
    jwks: S.Jwks
    vault: Vault
    flows: Flows = field(default_factory=Flows)
    github_states: GitHubStates = field(default_factory=GitHubStates)
    # company -> (the App id this receiver stored, when): so a run while the
    # lab is still picking a new App up never retires it (its broker still
    # holds the App it replaced). Memory only; see github_start.
    github_stored: dict = field(default_factory=dict)
    send: object = _http
    clock: object = time.time
    log: object = log_line
    sleep: object = time.sleep

    def body_limit(self, method: str, target: str) -> int:
        return MAX_BODY if method == "POST" else 0

    # ---- who
    def caller(self, headers: dict, company: str, data: dict) -> Caller:
        """A founder (an owner) of `company`, by one of two doors:

        * a person's own Bromigos access token (the board, the command line,
          a browser on the lab's network), with the owners' acts scope;
        * the BRODEC bridge's token, inside the cluster, with `who` from the
          bridge's own checks (an owner's cross-signed device, its signed
          message, and the store's word that the token's account owns that
          company: PHONE-CONNECT.md, "What the bridge checks").

        Either way the account must be an owner of that company in the
        store's own configuration. A member, a viewer, a stranger, and a
        script's personal access token are refused."""
        authorization = headers.get("authorization") or ""
        bridge = S._BEARER_WRITER_RE.fullmatch(authorization) if self.settings.bridge_token_file else None
        if bridge is not None:
            held = S.read_token(self.settings.bridge_token_file)
            if held is None or not hmac.compare_digest(held, bridge.group(1).encode("ascii")):
                raise Refused("unauthorized", "This caller isn't the lab's bridge.", 401)
            who = data.get("who")
            if (not isinstance(who, dict) or set(who) - {"sub", "matrix_user", "device_id"} or not isinstance(who.get("sub"), str)
                    or not S._SUB_RE.fullmatch(who["sub"]) or not isinstance(who.get("device_id"), str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", who["device_id"])):
                raise Refused("bad_request", "who is {sub, matrix_user, device_id}, from the bridge's own checks.")
            sub, device, name, via = who["sub"], who["device_id"], "A founder", "bridge"
        else:
            match = S._BEARER_JWT_RE.fullmatch(authorization)
            if match is None:
                raise Refused("unauthorized", "Sign in first: this needs your Bromigos sign-in.", 401)
            try:
                claims = S.verify_reader(match.group(1), self.jwks, self.settings.store, self.clock())
            except S.Refused as refused:
                # Why, in the log (an access token past its life is `expired`: the person's
                # program renews it and asks again, and nothing of a connect is lost).
                self.log(event="sign_in", result="refused", why=refused.reason)
                raise Refused("sign_in_again", "Your sign-in wasn't accepted: sign in again.", 401) from refused
            except S.Unavailable as error:
                raise Refused("unavailable", "The account system's keys can't be read right now: try again in a minute.", 503) from error
            if S.ANSWER_SCOPE not in S.scopes_of(claims):
                raise Refused("scope_missing", "This sign-in can read but not connect: sign in again from the app or `bromigos login`.", 403)
            sub, device, via = claims["sub"], "", "person"
            name = claims.get("name") if isinstance(claims.get("name"), str) and _NAME_RE.fullmatch(claims["name"]) else "A founder"
        tenant = self.settings.store.tenants.get(company)
        role = dict(tenant.members).get(sub) if tenant else None
        if role is None:
            raise Refused("unknown_company", "No such company.", 404)
        if role != "owner":
            raise Refused("not_company_owner", "Only a founder of this business can connect, change or disconnect its accounts.", 403)
        return Caller(sub, device, name, via)

    def google_site(self, company: str) -> GoogleSite:
        site = self.settings.google.get(company)
        if site is None:
            raise Refused("unknown_company", "This business isn't set up for Google in the lab yet: name its Google domain and what holds "
                                             "customers' material in the lab's settings first.", 409)
        return site

    def client(self, site: GoogleSite, kind: str) -> tuple:
        """(client id, secret or None) of the business's `kind` client, from
        the files the lab copies from the clients entry (this receiver may not
        read Vault; the lab's secret store hands it these, and nothing else)."""
        def read(name: str, pattern) -> str | None:
            try:
                with open(os.path.join(site.clients_dir, f"{kind}_{name}"), encoding="ascii") as handle:
                    value = handle.read(4096).strip()
            except (OSError, UnicodeDecodeError):
                return None
            return value if pattern.fullmatch(value) else None
        client_id = read("client_id", _CLIENT_ID_RE)
        secret = read("client_secret", _CLIENT_SECRET_RE) if kind in ("web", "desktop") else None
        if client_id is None or (kind in ("web", "desktop") and secret is None):
            raise Refused("no_client", f"The business's Google sign-in ({kind} client) isn't set up in the lab yet: hand it the client file first "
                                       "(bromigos connect google --clients ...); it counts within a minute.", 409)
        return client_id, secret

    # ---- the record
    def record(self, company: str, sub: str, connection: str, action: str, words: str, surface: str, as_whom: str = "") -> bool:
        token = S.read_token(self.settings.writer_token_file)
        if token is None:
            return False
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        event = {"type": "connection.changed", "session": {"anchor": "connections:lab", "kind": "connections", "title": "Connections"},
                 "occurred_at": now, "actor": {"kind": "person", "id": sub[:80]},
                 "source": {"adapter": "connect", "key": f"connect/{connection}/{secrets.token_hex(16)}"}, "class": "index",
                 "payload": {"connection": connection, "action": action, "as_whom": as_whom or None, "words": words[:200], "surface": surface}}
        body = json.dumps({"schema": 1, "events": [event]}).encode("utf-8")
        try:
            status, raw = self.send("POST", self.settings.writer_url, {"Authorization": f"Bearer {token.decode('ascii')}", "Session-Tenant": company,
                                                                     "Content-Type": "application/json"}, body)
            receipts = json.loads(raw).get("receipts") or [{}]
            return status == 200 and receipts[0].get("status") == "appended"
        except (urllib.error.URLError, OSError, ValueError, AttributeError):
            return False

    # ---- Start
    def start(self, kind: str, headers: dict, body: bytes) -> tuple:
        """Start a sign-in. Body: {company, customer_data, redirect: web |
        loopback, surface} (and, from the bridge, who). `web`: Google
        redirects the browser to this receiver on the lab's private network.
        `loopback`: to the device's own 127.0.0.1 on a port picked here; the
        device catches the code and sends it to Finish."""
        data = _json(body)
        if set(data) - {"company", "kind", "customer_data", "redirect", "surface", "who", "connection", "use", "replace", "mail"}:
            raise Refused("bad_request", "The body is {company, customer_data, redirect, surface, connection, use, replace, mail} (and who, from the bridge).")
        if kind != "google" or data.get("kind", kind) != kind:
            raise Refused("unknown_kind", "That kind of account can't be connected from here yet.", 404)
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.google_site(company)
        name = connection_name(data.get("connection"))
        use = data.get("use", "all")
        if use not in USES or (use != "all" and not name):
            raise Refused("bad_request", "use is all (every agent of this company) or meeting (only the meeting agent), for an account beside "
                                         "the business's default one.")
        replace = data.get("replace", False)
        if not isinstance(replace, bool):
            raise Refused("bad_request", "replace is true or false: whether the founder said yes to replacing an account of this name.")
        mail = data.get("mail", False)
        if not isinstance(mail, bool):
            raise Refused("bad_request", "mail is true or false: whether this sign-in also connects the account's mailbox.")
        customer = customer_marking(data.get("customer_data"), mail)
        redirect_kind = data.get("redirect") or ("loopback" if caller.via == "bridge" else "web")
        if redirect_kind not in ("web", "loopback") or (caller.via == "bridge" and redirect_kind != "loopback"):
            raise Refused("bad_request", "redirect is web (a browser on the lab's network) or loopback (an app).")
        surface = data.get("surface") if data.get("surface") in SURFACES else ("phone" if caller.via == "bridge" else "board")
        port = None
        if redirect_kind == "web":
            client = "web"
            redirect = self.settings.public_base + CALLBACK_PATH
        else:
            client = site.app_client
            port = 49152 + secrets.randbelow(65535 - 49152 + 1)
            redirect = f"http://127.0.0.1:{port}/callback"
        client_id, _secret = self.client(site, "web" if client == "android" else client)
        verifier, challenge = pkce()
        state = secrets.token_urlsafe(32)
        flow = Flow("cfl_" + secrets.token_urlsafe(16), state, company, kind, caller.sub, caller.device, caller.who, client, redirect, verifier,
                    customer, surface, self.clock() + FLOW_SECONDS, connection=name, use=use, replace=replace, mail=mail)
        self.flows.add(flow)
        url = consent_url(self.settings, client_id, redirect, challenge, state, site.domain, mail, site.accounts)
        self.log(event="connect_start", result="ok", company=company, kind=kind, via=caller.via, redirect=redirect_kind, connection=name or "default",
                 **({"mail": True} if mail else {}))
        words = ("Google's sign-in opens next: choose the business's account and allow every permission." if not name else
                 f"Google's sign-in opens next: choose the account for \"{name}\" and allow every permission. {PERSONAL_ACCOUNT}")
        if mail:
            words += (" It asks for the mailbox too: read and organise mail, and its filters. Nothing is sent and nothing is deleted "
                      "for good: sending stays off, and Gmail refuses permanent deletion to this sign-in.")
        return _answer(200, {"flow": flow.flow_id, "state": state, "auth_url": url, "url": url, "redirect_port": port,
                             "expires_at": _iso(flow.expires), "expires_at_ms": int(flow.expires * 1000), "connection": connection_id(name),
                             "words": words})

    # ---- Finish (either door)
    def finish(self, flow: Flow, code: str) -> str:
        """Redeem the code with the flow's verifier and the business's client,
        check what Google granted, store it, record it. The flow is used
        whatever happens. The account's address, or Refused."""
        try:
            site = self.google_site(flow.company)
            if flow.client == "android":
                # An Android app's server code is the web client's: no redirect, no verifier.
                client_id, secret = self.client(site, "web")
                answer = exchange(self.settings, code, client_id, secret, "", "", self.send)
            else:
                client_id, secret = self.client(site, flow.client)
                answer = exchange(self.settings, code, client_id, secret, flow.redirect, flow.verifier, self.send)
            refresh, email = check_answer(answer, site.domain, flow.mail, site.accounts)
            stored = {"client_id": client_id, "client_secret": secret or "", "refresh_token": refresh, "account": email,
                      "connected_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "customer_data": json.dumps(flow.customer_data, sort_keys=True, separators=(",", ":"))}
            if flow.connection:
                # Who may use an account beside the default one (the broker's `use` file).
                stored["use"] = flow.use
            try:
                # A new version of the entry, never read first (this identity
                # may not read); the one-use state is what keeps two finishes
                # of one sign-in from both landing.
                self.vault.put(self.entry(site, flow.connection), stored)
            except VaultError as error:
                self.log(event="connect_finish", result="vault_refused", company=flow.company, reason=error.reason, vault_status=error.status)
                raise Refused("vault_refused", "The lab couldn't store the sign-in (its Vault refused): nothing was saved.", 502) from error
        except Refused as refused:
            flow.status, flow.word, flow.words = "refused", refused.word, refused.words
            self.log(event="connect_finish", result="refused", company=flow.company, reason=refused.word)
            raise
        # `connection.changed` for this account (`google` or `google.<name>`):
        # where the store's event stream picks up a new sign-in.
        what = "Google Workspace" + (f" ({flow.connection})" if flow.connection else "") + (" with mail" if flow.mail else "")
        recorded = self.record(flow.company, flow.sub, connection_id(flow.connection), "connected",
                               f"{flow.who} connected {what} as {email}" + (", replacing the earlier sign-in" if flow.replace else ""), flow.surface, email)
        flow.status, flow.as_whom = "done", email
        flow.words = f"Connected as {email}. Every screen shows it within {SYNC_SECONDS // 60} minutes."
        self.log(event="connect_finish", result="stored", company=flow.company, client=flow.client, recorded=recorded)
        return email

    def finish_loopback(self, kind: str, headers: dict, body: bytes) -> tuple:
        """The device caught Google's code on its own loopback: {state, code}
        (and who, from the bridge). The same founder and device that started."""
        data = _json(body)
        if set(data) - {"company", "kind", "state", "code", "who"} or kind != "google":
            raise Refused("bad_request", "The body is {state, code} (and who, from the bridge).")
        state, code = data.get("state"), data.get("code")
        if not (isinstance(state, str) and _STATE_RE.fullmatch(state)) or not (isinstance(code, str) and _CODE_RE.fullmatch(code)):
            raise Refused("bad_request", "state and code are the sign-in's, as Google's redirect gave them.")
        with self.flows._lock:
            pending = self.flows._by_state.get(state)
        if pending is None:
            raise Refused("state_unknown", "That sign-in isn't one the lab started: start again.")
        caller = self.caller(headers, pending.company, data)
        if caller.sub != pending.sub or caller.device != pending.device or pending.redirect.startswith("https://"):
            raise Refused("state_unknown", "That sign-in isn't one the lab started: start again.")
        flow = self.flows.take(state)
        email = self.finish(flow, code)
        return _answer(200, {"status": "connected", "account": email, "connection": connection_id(flow.connection), "synced_within_s": SYNC_SECONDS,
                             "words": flow.words})

    def callback(self, query: str):
        """Google's redirect of a browser on the lab's private network."""
        params = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))
        state = params.get("state") or ""
        try:
            if not _STATE_RE.fullmatch(state):
                raise Refused("state_unknown", "That sign-in isn't one the lab started: press Connect again.")
            flow = self.flows.take(state)
        except Refused as refused:
            return page(400, "Not connected", refused.words)
        if not flow.redirect.startswith("https://"):
            flow.status, flow.word, flow.words = "refused", "state_unknown", "That sign-in belongs to an app: start again there."
            return page(400, "Not connected", flow.words)
        if params.get("error"):
            flow.status, flow.word = "refused", "access_denied" if params["error"] == "access_denied" else "exchange_failed"
            flow.words = ("You chose not to allow access: nothing was connected." if params["error"] == "access_denied"
                          else "Google stopped the sign-in: press Connect again.")
            return page(400, "Not connected", flow.words)
        code = params.get("code") or ""
        if not _CODE_RE.fullmatch(code):
            flow.status, flow.word, flow.words = "refused", "exchange_failed", "Google sent no sign-in code: press Connect again."
            return page(400, "Not connected", flow.words)
        try:
            self.finish(flow, code)
        except Refused as refused:
            return page(400, "Not connected", refused.words)
        return page(200, "Connected", flow.words)

    def google_ready(self, headers: dict, query: str) -> tuple:
        """Whether the business's Google sign-in clients are in the lab: the web
        client (the browser's sign-in) and the desktop client (this computer's
        loopback). Asked by `bromigos connect google` before the customer
        questions, so a sign-in that would be refused `no_client` costs nobody
        any typing. A founder only, as for a start; it answers two booleans and
        never an id, a secret or how one ends."""
        values = urllib.parse.parse_qs(query or "", keep_blank_values=True)
        company = (values.get("company") or [""])[0]
        if set(values) - {"company"} or not _SLUG_RE.fullmatch(company):
            raise Refused("bad_request", "Ask with ?company=<the business's short name>.")
        self.caller(headers, company, {})
        site = self.google_site(company)
        ready = {}
        for kind in ("web", "desktop"):
            try:
                self.client(site, kind)
                ready[kind] = True
            except Refused:
                ready[kind] = False
        missing = [k for k, ok in ready.items() if not ok]
        words = ("Both sign-in clients are in the lab." if not missing else
                 f"The business's Google sign-in ({' and '.join(missing)} client{'s' if len(missing) > 1 else ''}) isn't set up in the lab "
                 "yet: hand it the client files first (bromigos connect google setup, or bromigos connect google --clients ...).")
        return _answer(200, {"company": company, **ready, "words": words})

    def flow_state(self, flow_id: str, headers: dict) -> tuple:
        flow = self.flows.get(flow_id) if _FLOW_RE.fullmatch(flow_id) else None
        if flow is None:
            raise Refused("not_found", "No such sign-in.", 404)
        caller = self.caller(headers, flow.company, {})
        if caller.sub != flow.sub:
            raise Refused("not_found", "No such sign-in.", 404)
        if flow.status == "pending" and self.clock() > flow.expires:
            flow.status, flow.word, flow.words = "refused", "state_expired", "That sign-in took too long: start again."
        state = "pending" if flow.status in ("pending", "finishing") else flow.status
        return _answer(200, {"flow": flow.flow_id, "company": flow.company, "state": state, "error": flow.word or None,
                             "words": flow.words or "Waiting for Google's sign-in.", "as_whom": flow.as_whom or None, "expires_at": _iso(flow.expires)})

    def entry(self, site: GoogleSite, name: str) -> str:
        """The account's entry: the default's path, or its child for a named account."""
        return f"{site.vault_path}/{name}" if name else site.vault_path

    # ---- a named account: remove it, or change who may use it
    def remove(self, kind: str, headers: dict, body: bytes) -> tuple:
        """Remove an account beside the business's default one: its entry's
        latest version is deleted, the lab's copy empties, and the broker no
        longer has it. The default account's Disconnect is not this."""
        data = _json(body)
        if kind != "google" or set(data) - {"company", "connection", "surface", "who"}:
            raise Refused("bad_request", "The body is {company, connection} (and who, from the bridge).")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.google_site(company)
        name = connection_name(data.get("connection"))
        if not name:
            raise Refused("bad_request", "Name the account to remove; the business's default account is disconnected, not removed.")
        try:
            self.vault.delete(self.entry(site, name))
        except VaultError as error:
            self.log(event="connect_remove", result="vault_refused", company=company, reason=error.reason, vault_status=error.status)
            raise Refused("vault_refused", "The lab couldn't remove it (its Vault refused): nothing changed.", 502) from error
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        # `connection.changed` for the removed account.
        recorded = self.record(company, caller.sub, connection_id(name), "disconnected", f"{caller.who} removed Google Workspace ({name})", surface)
        self.log(event="connect_remove", result="removed", company=company, connection=name, recorded=recorded)
        return _answer(200, {"status": "removed", "connection": connection_id(name), "synced_within_s": SYNC_SECONDS,
                             "words": f"Removed \"{name}\". The agents stop using it within {SYNC_SECONDS // 60} minutes; "
                                      "to end Google's side too, remove the app at myaccount.google.com/connections."})

    def use(self, kind: str, headers: dict, body: bytes) -> tuple:
        """Change who may use an account beside the default one: `all` (every
        agent of this company) or `meeting` (only the meeting agent)."""
        data = _json(body)
        if kind != "google" or set(data) - {"company", "connection", "use", "surface", "who"}:
            raise Refused("bad_request", "The body is {company, connection, use} (and who, from the bridge).")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.google_site(company)
        name = connection_name(data.get("connection"))
        use = data.get("use")
        if not name or use not in USES:
            raise Refused("bad_request", "Name the account, and use: all (every agent of this company) or meeting (only the meeting agent).")
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        who = "every agent of this company" if use == "all" else "only the meeting agent"
        # On the company's record first, with who and from where: a change
        # that can't be recorded is not made, so none is ever silent.
        recorded = self.record(company, caller.sub, connection_id(name), "changed",
                               f"{caller.who} let {who} use Google Workspace ({name}), from the {surface}" + (" app" if caller.via == "bridge" else ""), surface)
        if not recorded:
            self.log(event="connect_use", result="not_recorded", company=company, connection=name)
            raise Refused("not_recorded", "The lab couldn't put the change on the company's record, so nothing was changed: try again in a minute.", 502)
        try:
            self.vault.patch(self.entry(site, name), {"use": use})
        except VaultError as error:
            self.log(event="connect_use", result=error.reason, company=company, vault_status=error.status)
            # The record said it changed: say on the record that it didn't.
            self.record(company, caller.sub, connection_id(name), "changed", f"The change to who may use Google Workspace ({name}) didn't happen: "
                        + ("it isn't connected." if error.reason == "no_such_entry" else "the lab's Vault refused it."), surface)
            if error.reason == "no_such_entry":
                raise Refused("not_connected", f"\"{name}\" isn't connected: connect it first.", 404) from error
            raise Refused("vault_refused", "The lab couldn't change it (its Vault refused): nothing changed.", 502) from error
        self.log(event="connect_use", result="changed", company=company, connection=name, use=use, recorded=recorded)
        return _answer(200, {"status": "changed", "connection": connection_id(name), "use": use, "synced_within_s": SYNC_SECONDS,
                             "words": f"Now {who} may use \"{name}\", within {SYNC_SECONDS // 60} minutes."})

    # ---- the business's clients
    def clients(self, kind: str, headers: dict, body: bytes) -> tuple:
        data = _json(body)
        if kind != "google" or not data or set(data) - {"company", "web", "desktop", "android", "ios", "surface", "who"}:
            raise Refused("bad_request", "The body is {company, web, desktop, android, ios}: each client as {client_id, client_secret}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.google_site(company)
        fields, stored = {}, []
        for client in CLIENT_KINDS:
            given = data.get(client)
            if given is None:
                continue
            if not isinstance(given, dict) or set(given) - {"client_id", "client_secret"} or not _CLIENT_ID_RE.fullmatch(str(given.get("client_id"))):
                raise Refused("bad_request", f"The {client} client is {{client_id, client_secret}}, as Google's client file has them.")
            secret = given.get("client_secret")
            if client in ("web", "desktop") and not (isinstance(secret, str) and _CLIENT_SECRET_RE.fullmatch(secret)):
                raise Refused("bad_request", f"The {client} client needs its secret, from the file Google offered when it was made.")
            fields[f"{client}_client_id"] = given["client_id"]
            if secret:
                fields[f"{client}_client_secret"] = secret
            stored.append({"client": client, "ends_in": ends_in(secret or given["client_id"])})
        if "web" not in data:
            raise Refused("web_client_needed", "The web client is needed every time (the others are optional): give its file too.")
        try:
            self.vault.put(site.clients_path, fields)
        except VaultError as error:
            self.log(event="google_clients", result="vault_refused", company=company, reason=error.reason, vault_status=error.status)
            raise Refused("vault_refused", "The lab couldn't store the clients (its Vault refused): nothing was saved.", 502) from error
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        names = ", ".join(s["client"] for s in stored)
        self.record(company, caller.sub, "google.clients", "stored", f"{caller.who} handed the lab the Google sign-in clients ({names})", surface)
        self.log(event="google_clients", result="stored", company=company, clients=[s["client"] for s in stored])
        return _answer(200, {"stored": stored, "words": f"Stored: the {names} client(s). The lab uses them within a minute. "
                                                        "You may delete the downloaded files now."})

    # ---- the business's own tools: a client or a token, and the stop
    def tools_site(self, company: str) -> ToolsSite:
        site = self.settings.tools.get(company)
        if site is None:
            raise Refused("unknown_company", "This business's own tools aren't set up in the lab yet: its settings name which "
                                             "connections a founder may store here.", 409)
        return site

    def store_tool(self, headers: dict, body: bytes) -> tuple:
        data = _json(body)
        if not data or set(data) - {"company", "connection", "client_id", "client_secret", "token", "project_id", "surface", "who"}:
            raise Refused("bad_request", "The body is {company, connection, client_id and client_secret, or token (and project_id)}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.tools_site(company)
        name = data.get("connection") or ""
        if name:
            kind = site.connections.get(name) if isinstance(name, str) else None
            if kind is None:
                raise Refused("unknown_connection", f"The lab's settings name no connection {str(name)[:40]!r} for this business: "
                                                    f"{', '.join(sorted(site.connections)) or 'none yet'}.", 404)
            path, row = f"{self.settings.vault_prefix}/admin/{company}-{name}", tool_row(name)
        else:
            if not site.admin:
                raise Refused("unknown_connection", "The lab's settings don't take this business's admin system from here.", 404)
            kind, path, row = "client", f"{self.settings.vault_prefix}/admin/{company}", "admin"
        fields = {}
        if kind == "client":
            if not (isinstance(data.get("client_id"), str) and _TOOL_ID_RE.fullmatch(data["client_id"])):
                raise Refused("bad_request", "This connection takes a client: its client id (one line, no spaces) and its secret.")
            if not (isinstance(data.get("client_secret"), str) and _SECRET_RE.fullmatch(data["client_secret"])):
                raise Refused("bad_request", "This connection takes a client: its secret is one line, at least 8 characters, no spaces.")
            if data.get("token") is not None or data.get("project_id") is not None:
                raise Refused("bad_request", "This connection takes a client, not a token.")
            fields = {"client_id": data["client_id"], "client_secret": data["client_secret"]}
        else:
            if not (isinstance(data.get("token"), str) and _SECRET_RE.fullmatch(data["token"])):
                raise Refused("bad_request", "This connection takes a token: one line, at least 8 characters, no spaces.")
            if data.get("client_id") is not None or data.get("client_secret") is not None:
                raise Refused("bad_request", "This connection takes a token, not a client.")
            fields = {"token": data["token"]}
            if data.get("project_id") is not None:
                if not (isinstance(data["project_id"], str) and _PROJECT_RE.fullmatch(data["project_id"])):
                    raise Refused("bad_request", "project_id is the product's id of the project its drafts are filed into.")
                fields["project_id"] = data["project_id"]
        try:
            self.vault.put(path, fields)
        except VaultError as error:
            self.log(event="tool_store", result="vault_refused", company=company, connection=row, reason=error.reason, vault_status=error.status)
            raise Refused("vault_refused", "The lab couldn't store it (its Vault refused): nothing was saved.", 502) from error
        stored = [{"field": k, "ends_in": ends_in(v)} for k, v in fields.items()]
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        label = f"the {name} connection" if name else "the admin system's client"
        uses = site.uses.get(name) if name else None
        # A connection whose reader no broker reports is recorded `stored`: the
        # store shows it "stored, not in use yet" (connection_feed.py), never a
        # connected row that nothing confirms.
        self.record(company, caller.sub, row, "stored" if uses else "connected", f"{caller.who} stored {label}", surface)
        self.log(event="tool_store", result="stored", company=company, connection=row, fields=sorted(fields))
        if uses:
            return _answer(200, {"stored": stored, "row": row, "synced_within_s": SYNC_SECONDS, "wait": False, "uses": uses,
                                 "words": f"Stored {label}. What uses it: {uses.rstrip('.')}."})
        return _answer(200, {"stored": stored, "row": row, "synced_within_s": SYNC_SECONDS,
                             "words": f"Stored {label}. The lab uses it within about {SYNC_SECONDS // 60} minutes."})

    def store_claude(self, headers: dict, body: bytes) -> tuple:
        """`bromigos connect claude` (docs/accounts.md, "The Claude pool"): one
        Claude subscription into the pool every company shares, by a founder of
        the business whose entry holds it. Body {number, token, rotate, label,
        issued, surface} (who, from the bridge), or {number, label} to change
        only an account's label. The token was checked on the founder's own
        computer (it signed in); here its shape is checked again, and it is
        written by a patch of that account's fields alone, never read back,
        logged or answered: the answer has its last four characters."""
        data = _json(body)
        if not data or set(data) - {"number", "token", "rotate", "label", "issued", "surface", "who"}:
            raise Refused("bad_request", "The body is {number, token, rotate, label, issued, surface}.")
        pool = self.settings.claude_pool
        if pool is None:
            raise Refused("no_claude_pool", "The lab's settings take no Claude subscription from here yet.", 404)
        caller = self.caller(headers, pool.business, data)
        number = data.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= 99:
            raise Refused("bad_request", "number is the account's number in the pool, 1 to 99.")
        label = data.get("label")
        if label is not None and (not isinstance(label, str) or not _CLAUDE_LABEL_RE.fullmatch(label)):
            raise Refused("bad_request", "label is a short name for the account (letters, digits, spaces and . , ' ( ) & -; at most 40).")
        fields = {f"claude_{number}_label": label} if label is not None else {}
        token = data.get("token")
        if token is not None:
            if not isinstance(token, str) or not _CLAUDE_TOKEN_RE.fullmatch(token):
                raise Refused("bad_request", "That is not a token from `claude setup-token`.")
            issued = data.get("issued") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
            if not isinstance(issued, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", issued) or issued > datetime.now(timezone.utc).strftime("%Y-%m-%d"):
                raise Refused("bad_request", "issued is the day the token was made, YYYY-MM-DD, not in the future.")
            fields.update({f"claude_{number}": token, f"claude_{number}_issued": issued})
        elif data.get("rotate") or not fields:
            raise Refused("bad_request", "A token from `claude setup-token`, or a label to change.")
        try:
            self.vault.patch_account(pool.business, number, fields)
        except VaultError as error:
            self.log(event="claude_store", result="vault_refused", company=pool.business, account=number, reason=error.reason, vault_status=error.status)
            if error.reason == "no_such_entry":
                raise Refused("no_pool_entry", "The Claude pool's entry is not in the lab's Vault yet: nothing was saved.", 404) from error
            raise Refused("vault_refused", "The lab couldn't store it (its Vault refused): nothing was saved.", 502) from error
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        row = f"claude_{number}"
        what = ("rotated" if data.get("rotate") else "added") if token is not None else "relabelled"
        self.record(pool.business, caller.sub, row, "connected", f"{caller.who} {what} Claude account {number} of the Claude pool", surface)
        self.log(event="claude_store", result="stored", company=pool.business, account=number, fields=sorted(fields), rotate=bool(data.get("rotate")))
        shared = [pool.business, *pool.shared_with]
        words = (f"{'Rotated' if data.get('rotate') else 'Added'} Claude account {number} of the Claude pool"
                 if token is not None else f"Claude account {number} is now labelled {label!r}")
        return _answer(200, {"stored": [{"field": row, "ends_in": ends_in(token)}] if token is not None else [], "row": row, "number": number,
                             "issued": fields.get(f"claude_{number}_issued"), "label": label, "companies": shared, "synced_within_s": SYNC_SECONDS,
                             "words": f"{words}. Every company's broker ({', '.join(shared)}) has it within about {SYNC_SECONDS // 60} minutes, "
                                      "and the planner counts it from then on."})

    def mail_switch(self, headers: dict, body: bytes) -> tuple:
        """A founder sets the mail desk's switches (docs/mail.md, "Send and
        delete" and "Sending"), only by the founder's own sign-in or the
        bridge's checked device, never a ghost's or a ticket's word:

        - `delete`, business-wide, on or off: Vault
          <prefix>/admin/<company>-mail-delete (field `mail_delete`);
        - `send`, per mailbox (`connection`: a further Google account's name;
          none for the default account): `drafts` (draft only, the default),
          `ask` (each send is a card the founder taps Send on) or `auto`
          (sends by itself under the rules he lists, `follow_ups` and
          `known_contacts`, at most `per_day` a day). Vault
          <prefix>/admin/<company>-mail-send[-<connection>] (field
          `mail_send`, the setting as JSON); `drafts` removes the entry;
        - `read`, per mailbox: what the agents may read of it (the Accounts
          tab's answer): `all`, `labels` (only the Gmail labels in `labels`,
          by id or name, 1 to 50) or `off` (not now, the keeper too). Vault
          <prefix>/admin/<company>-mail-read[-<connection>] (field
          `mail_read`, the scope as JSON); every answer is kept, `off` too,
          since no entry means no choice recorded.

        The lab mounts each entry beside the admin client for the broker.
        An older body {switch: send, on} still works: on is `ask`, off is
        `drafts`."""
        data = _json(body)
        keys = {"company", "switch", "on", "connection", "mode", "auto", "per_day", "scope", "labels", "surface", "who"}
        if not data or set(data) - keys or data.get("switch") not in ("send", "delete", "read"):
            raise Refused("bad_request", "The body is {company, switch: delete, on} or {company, switch: send, connection?, mode: drafts|ask|auto, "
                                         "auto?: [follow_ups, known_contacts], per_day?} or {company, switch: read, connection?, "
                                         "scope: all|labels|off, labels?: [...]}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        switch = data["switch"]
        if switch != "read" and set(data) & {"scope", "labels"}:
            raise Refused("bad_request", "scope and labels go with the read switch only.")
        if switch == "read":
            if set(data) & {"on", "mode", "auto", "per_day"} or data.get("scope") not in MAIL_READ_SCOPES:
                raise Refused("bad_request", "scope is all (read everything), labels (only the Gmail labels you pick) or off (not now).")
            labels = data.get("labels", [])
            if data["scope"] == "labels":
                if not isinstance(labels, list) or not 1 <= len(labels) <= MAIL_READ_MAX_LABELS \
                        or not all(isinstance(l, str) and _MAIL_LABEL_RE.fullmatch(l) for l in labels):
                    raise Refused("bad_request", f"labels are the Gmail labels the agents may read, by name or id, 1 to {MAIL_READ_MAX_LABELS}.")
            elif labels not in ([], None):
                raise Refused("bad_request", "labels go with scope labels only.")
            connection = connection_name(data.get("connection"))
            setting = {"scope": data["scope"], **({"labels": list(dict.fromkeys(labels))} if data["scope"] == "labels" else {})}
        elif switch == "delete":
            if not isinstance(data.get("on"), bool) or set(data) & {"connection", "mode", "auto", "per_day"}:
                raise Refused("bad_request", "The delete switch is {company, switch: delete, on: true or false}.")
            setting, connection = None, ""
        else:
            mode = data.get("mode")
            if mode is None and isinstance(data.get("on"), bool):
                mode = "ask" if data["on"] else "drafts"
            elif "on" in data:
                raise Refused("bad_request", "Say mode (drafts, ask or auto), not on.")
            if mode not in MAIL_SEND_MODES:
                raise Refused("bad_request", "mode is drafts (draft only), ask (you tap Send on each) or auto (sends by itself under your rules).")
            connection = connection_name(data.get("connection"))
            rules, per_day = data.get("auto", []), data.get("per_day")
            if mode == "auto":
                if not isinstance(rules, list) or not rules or not all(r in MAIL_AUTO_RULES for r in rules) or len(set(rules)) != len(rules):
                    raise Refused("bad_request", f"auto needs the rules it may send by itself: {', '.join(MAIL_AUTO_RULES)}.")
                if per_day is None:
                    per_day = MAIL_AUTO_PER_DAY
                if not isinstance(per_day, int) or isinstance(per_day, bool) or not 1 <= per_day <= MAIL_AUTO_MAX_PER_DAY:
                    raise Refused("bad_request", f"per_day is how many it may send by itself a day, 1 to {MAIL_AUTO_MAX_PER_DAY}.")
            elif rules not in ([], None) or per_day is not None:
                raise Refused("bad_request", "auto rules and per_day go with mode auto only.")
            setting = {"mode": mode, **({"auto": rules, "per_day": per_day} if mode == "auto" else {})}
        caller = self.caller(headers, company, data)
        self.tools_site(company)
        path = f"{self.settings.vault_prefix}/admin/{company}-mail-{switch}" + (f"-{connection}" if connection else "")
        on = data["on"] if switch == "delete" else True if switch == "read" else setting["mode"] != "drafts"
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            if not on:
                self.vault.delete(path)
            elif switch == "delete":
                self.vault.put(path, {"mail_delete": stamp})
            elif switch == "read":
                self.vault.put(path, {"mail_read": json.dumps({**setting, "at": stamp}, separators=(",", ":"))})
            else:
                self.vault.put(path, {"mail_send": json.dumps({**setting, "at": stamp}, separators=(",", ":"))})
        except VaultError as error:
            self.log(event="mail_switch", result="vault_refused", company=company, switch=switch, connection=connection or None, reason=error.reason,
                     vault_status=error.status)
            raise Refused("vault_refused", "The lab couldn't change the switch (its Vault refused): nothing changed.", 502) from error
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        box = f"the {connection} mailbox" if connection else "the default mailbox"
        if switch == "delete":
            words = "let the mail keeper move mail to Gmail's trash (30 days, undoable)" if on else "turned the mail keeper's trash off"
            row, status = "switches", "on" if on else "off"
        elif switch == "read":
            words = {"all": f"let the agents read everything in {box}",
                     "labels": f"let the agents read only {len(setting.get('labels', []))} chosen label(s) of {box}",
                     "off": f"set {box} to not now: no agent reads it"}[setting["scope"]]
            row, status = (f"mail.{connection}" if connection else "mail"), f"read_{setting['scope']}"
        else:
            words = {"drafts": f"set sending for {box} to drafts: the keeper drafts and never sends",
                     "ask": f"set sending for {box} to ask: each send waits for a founder's Send",
                     "auto": f"set sending for {box} to auto for {' and '.join(r.replace('_', ' ') for r in setting.get('auto', []))}, "
                             f"at most {setting.get('per_day')} a day; anything else waits for a founder's Send"}[setting["mode"]]
            row, status = (f"mail.{connection}" if connection else "mail"), setting["mode"]
        self.record(company, caller.sub, row, "changed", f"{caller.who} {words}", surface)
        self.log(event="mail_switch", result=status, company=company, switch=switch, connection=connection or None)
        return _answer(200, {"status": status, "switch": switch, "row": row, **({"connection": connection or "default", **setting} if setting else {}),
                             "synced_within_s": SYNC_SECONDS,
                             "words": f"{words[0].upper()}{words[1:]}: in effect once the lab has it, within about {SYNC_SECONDS // 60} minutes."})

    def acts_stop(self, headers: dict, body: bytes) -> tuple:
        started = time.monotonic()
        data = _json(body)
        if (not data or set(data) - {"company", "stopped", "surface", "who", "check"} or not isinstance(data.get("stopped"), bool)
                or not isinstance(data.get("check", False), bool)):
            raise Refused("bad_request", "The body is {company, stopped: true or false, check?: true or false}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.tools_site(company)
        if not site.stop:
            raise Refused("unknown_connection", "The lab's settings don't take this business's stop from here yet.", 404)
        path, stopping = f"{self.settings.vault_prefix}/admin/{company}-stop", data["stopped"]
        if data.get("check"):
            # `bromigos ghosts acts stop|start --check`: every refusal above, and whether the
            # broker can be told at once; nothing written, rung or recorded
            bell = bool(self.settings.stop_brokers.get(company))
            self.log(event="acts_stop", result="checked", company=company, stopping=stopping, bell=bell)
            would = "stop every act of" if stopping else "lift the stop on acts of"
            return _answer(200, {"schema": 1, "check": True, "status": "would_stop" if stopping else "would_lift", "row": "switches",
                                 "synced_within_s": SYNC_SECONDS, "bell": bell,
                                 "words": f"{caller.who} may {would} {company} from here. "
                                          + ("It would take effect in seconds (the lab rings the broker at once). " if bell else
                                             f"It would take effect within about {SYNC_SECONDS // 60} minutes (no stop bell for this "
                                             "business: the lab's copy of the entry carries it). ")
                                          + "Nothing was changed."})
        try:
            if stopping:
                self.vault.put(path, {"acts_stop": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
            else:
                self.vault.delete(path)
        except VaultError as error:
            self.log(event="acts_stop", result="vault_refused", company=company, reason=error.reason, vault_status=error.status)
            raise Refused("vault_refused", "The lab couldn't change the stop (its Vault refused): nothing changed.", 502) from error
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        self.record(company, caller.sub, "switches", "changed", f"{caller.who} {'stopped every act' if stopping else 'lifted the stop on acts'}", surface)
        seconds, why = self.ring_stop(company, stopping, started)
        self.log(event="acts_stop", result="stored" if stopping else "lifted", company=company,
                 in_effect=seconds is not None, in_effect_s=seconds, why=why)
        answer = {"status": "stored" if stopping else "lifted", "row": "switches", "synced_within_s": SYNC_SECONDS,
                  "in_effect": seconds is not None, "in_effect_s": seconds}
        if seconds is not None:
            answer["words"] = (f"Stopped: every act of this business is refused now (in effect in {seconds:g} s)." if stopping else
                               f"Stop lifted: acts go on now, within the budgets (in effect in {seconds:g} s).")
        else:
            answer["why"] = why
            answer["words"] = (("Stopped: every act of this business is refused once the lab has it, within about "
                                f"{SYNC_SECONDS // 60} minutes." if stopping else
                                f"Stop lifted: acts go on, within the budgets, within about {SYNC_SECONDS // 60} minutes.")
                               + f" The broker couldn't be told at once ({why}), so it takes this from the lab's copy.")
        return _answer(200, answer)

    # ---- the company's generated secrets
    def company_setup(self, headers: dict, body: bytes) -> tuple:
        """`bromigos company setup <company> [--check]` (docs/connections.md,
        "Company setup"): every secret the lab's settings say the company
        needs that the lab's own code makes (`generated`), made here with
        `secrets` and written once to <prefix>/generated/<company>/<name>
        (field `value`), never read back, never in the answer or the log.
        `check`: nothing is written; this receiver cannot read, so it cannot
        tell made from missing: each says whether the lab would make it if it
        is missing (the receiver's policy allows creating it), and no more."""
        data = _json(body)
        if not data or set(data) - {"company", "check", "surface", "who"} or not isinstance(data.get("check", False), bool):
            raise Refused("bad_request", "The body is {company, check: true or false}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.settings.setup.get(company)
        if site is None:
            raise Refused("unknown_company", "The lab's settings name no secrets to make for this company yet (`generated`).", 409)
        check = bool(data.get("check"))
        out, made = [], 0
        for name, kind in site.generated:
            path = f"{self.settings.vault_prefix}/generated/{company}/{name}"
            row = {"name": name}
            try:
                if check:
                    allowed = "create" in self.vault.capabilities(path)
                    row["state"] = "would_make" if allowed else "failed"
                    if not allowed:
                        row["why"] = "the receiver's Vault policy does not let it make this one"
                else:
                    row["state"] = self.vault.create(path, generated_fields(kind, company))
                    made += row["state"] == "made"
            except VaultError as error:
                row["state"], row["why"] = "failed", error.reason + (f" ({error.status})" if error.status else "")
            out.append(row)
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        counts = {state: sum(1 for r in out if r["state"] == state) for state in ("made", "already", "failed", "would_make")}
        if check:
            words = (f"Checked: {counts['would_make']} the lab would make if missing, {counts['failed']} it could not. This receiver may not read "
                     "Vault, so it cannot tell which are there already.")
        else:
            words = f"Made {counts['made']}, {counts['already']} there already, {counts['failed']} failed."
            if made:
                self.record(company, caller.sub, "setup", "stored", f"{caller.who} made {made} of the company's generated secrets in the lab", surface)
        self.log(event="company_setup", result="checked" if check else "done", company=company,
                 states={r["name"]: r["state"] for r in out})
        return _answer(200, {"schema": 1, "company": company, "check": check, "secrets": out, "remains": list(site.remains), "words": words})

    # ---- the agent seats' sign-in
    def seat_sso(self, headers: dict, body: bytes) -> tuple:
        """`bromigos desk sso --company <c>` (docs/agent-seat-sso.md): for an
        owner of the company, what Google Admin's SSO profile for its agent
        seats takes: the sign-in page, the entity ID and the certificate (the
        public half of the company's generated `saml-key`, as the lab's secret
        store copied it here). Never the key: this receiver is never given it."""
        data = _json(body)
        if not data or set(data) - {"company", "surface", "who"}:
            raise Refused("bad_request", "The body is {company}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        self.caller(headers, company, data)
        if not self.settings.seat_sso_dir:
            raise Refused("not_set_up", "This lab has no seat sign-in yet (the receiver's settings have no seat_sso).", 409)
        try:
            with open(os.path.join(self.settings.seat_sso_dir, company, "certificate"), "rb") as handle:
                pem = handle.read(16384)
            from cryptography import x509
            from cryptography.hazmat.primitives import hashes
            cert = x509.load_pem_x509_certificate(pem)
        except (OSError, ValueError):
            raise Refused("no_certificate", f"The lab has not made this company's seat sign-in key yet, or has not copied it here: "
                                            f"`bromigos company setup {company}` makes it; it reaches this receiver within ten minutes.", 409) from None
        answer = {"schema": 1, "company": company, "sign_in_url": f"{SEAT_SSO_BASE}/{company}/sso", "entity_id": f"{SEAT_SSO_BASE}/{company}",
                  "certificate": pem.decode("ascii"), "certificate_sha256": cert.fingerprint(hashes.SHA256()).hex(),
                  "not_after": _iso(cert.not_valid_after_utc.timestamp())}
        self.log(event="seat_sso", result="answered", company=company)
        return _answer(200, {**answer, "words": "What Google Admin's SSO profile for the agent seats takes."})

    def seat_sso_profile(self, headers: dict, body: bytes) -> tuple:
        """`bromigos desk sso --company <c>`, after Google Admin made the SSO
        profile (docs/agent-seat-sso.md): an owner records the profile's SP
        entity ID and ACS and the one seat the lab may sign in. Written once,
        create-only, to <prefix>/generated/<company>/seat-sso-profile (field
        `value`, JSON); the broker signs nothing without it, and only for that
        profile and that seat. The seat must be on the company's own Google
        domain. A change: the owner destroys the entry with their own Vault
        login, then records it again."""
        data = _json(body)
        if not data or set(data) - {"company", "seat", "sp_entity_id", "acs", "surface", "who"}:
            raise Refused("bad_request", "The body is {company, seat, sp_entity_id, acs}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        self.caller(headers, company, data)
        site = self.settings.google.get(company)
        seat = data.get("seat").strip().lower() if isinstance(data.get("seat"), str) else ""
        match = _SSO_SEAT_RE.fullmatch(seat)
        if site is None or not site.domain:
            raise Refused("not_set_up", "This company has no Google Workspace domain in the lab's settings: an agent seat is a Workspace account.", 409)
        if match is None or match.group(1) != site.domain:
            raise Refused("not_own_domain", f"The seat is one address of {site.domain}, the company's own Workspace.")
        entity, acs = data.get("sp_entity_id"), data.get("acs")
        rpid = _sso_profile_id(acs, _SSO_ACS_RE)
        if not rpid or rpid != _sso_profile_id(entity, _SSO_ENTITY_RE):
            raise Refused("not_a_profile", "Copy the SSO profile's Entity ID and ACS URL as Google Admin shows them under SP details: "
                                           "https://accounts.google.com/samlrp/... of one profile (never the legacy /a/<domain>/acs).")
        path = f"{self.settings.vault_prefix}/generated/{company}/{SEAT_SSO_PROFILE}"
        try:
            state = self.vault.create(path, {"value": json.dumps({"seat": seat, "sp_entity_id": entity, "acs": acs}, sort_keys=True)})
        except VaultError as error:
            raise Refused("vault", f"The lab could not record it ({error.reason}).", 502) from None
        self.log(event="seat_sso_profile", result=state, company=company)
        if state == "already":
            words = ("A profile is recorded already and is never changed here. To record another, remove it first with your own Vault login "
                     f"(`vault kv metadata delete secret/{path}`), then run this again.")
        else:
            words = f"Recorded: the lab signs in {seat} with this profile only. It reaches the broker within ten minutes."
        return _answer(200, {"schema": 1, "company": company, "state": state, "seat": seat, "words": words})

    # ---- a test message through the stored webhook
    def _store_call(self, company: str, method: str, path: str, body: dict | None) -> dict:
        # A 404: the store has no such route (older than the test) when
        # asking for one, no such test when reading one back.
        """The store's writers' port, with this receiver's `connect` token."""
        token = S.read_token(self.settings.writer_token_file)
        if token is None:
            raise Refused("store_unreachable", "The lab's store can't be asked: this receiver has no writer token.", 502)
        base = self.settings.writer_url.rsplit("/v1/", 1)[0]
        headers = {"Authorization": f"Bearer {token.decode('ascii')}", "Session-Tenant": company}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            status, raw = self.send(method, base + path, headers, json.dumps(body).encode("utf-8") if body is not None else None)
            doc = json.loads(raw or b"{}")
        except (urllib.error.URLError, OSError, ValueError):
            raise Refused("store_unreachable", "The lab's store didn't answer: try again in a minute.", 502) from None
        if status == 404:
            if method == "POST":
                raise Refused("store_too_old", "The lab's store is older than the test: it has no test route yet.", 502)
            raise Refused("unknown_test", "No such test for this company.", 404)
        if status not in (200, 202) or not isinstance(doc, dict):
            raise Refused("store_refused", f"The lab's store refused the test ({status}).", 502)
        return doc

    def _test_answer(self, company: str, doc: dict, waited: bool) -> tuple:
        channel = doc.get("channel") or ""
        state, why = doc.get("state"), doc.get("why")
        where = "Slack" if channel.startswith("notify_slack") else "Discord"
        if state == "sent":
            words = f"The test reached {channel}: look for \"Test from your lab\" in that {where} channel."
        elif why == "no_webhook_stored":
            words = f"No webhook is stored for {channel}: bromigos connect token --company {company} --name {channel}"
        elif why == "not_a_webhook":
            words = (f"What is stored for {channel} is not a webhook address: make an incoming webhook in {where}, then store its address: "
                     f"bromigos connect token --company {company} --name {channel}")
        elif why == "not_yet_in_broker":
            words = (f"The webhook for {channel} is stored, but the lab's broker doesn't have it yet: it takes about "
                     f"{SYNC_SECONDS // 60} minutes after storing. Try the test again then.")
        elif why == "not_configured":
            words = f"The lab's settings don't send this company's notices to {channel}: add it to the broker's notify settings."
        elif why == "broker_not_taking":
            words = "The lab's broker isn't taking messages: it isn't running, or it is older than this. Nothing was sent."
        elif why and why.startswith("http_"):
            words = (f"{where} refused the webhook ({why}): it was deleted or its address is wrong. Make a new one and store it again."
                     if why in ("http_404", "http_403", "http_401", "http_410") else f"{where} didn't take it ({why}).")
        elif why == "rate_limited":
            words = f"{where} asked the lab to slow down: try the test again in a minute."
        elif why == "unreachable":
            words = f"The lab couldn't reach {where}."
        elif state == "failed":
            words = f"It didn't get there ({why or 'failed'})."
        else:
            words = (f"On its way: the broker hasn't answered in {int(TEST_WAIT_SECONDS)} seconds. Ask again with test {doc.get('test_id')}."
                     if waited else "On its way.")
        if doc.get("channel_state") == "not_delivering" and state != "sent":
            words += f" The channel is marked not delivering: its last {doc.get('failures')} messages failed."
        answer = {"schema": 1, "company": company, "channel": channel, "test_id": doc.get("test_id"), "state": state, "took": doc.get("took"),
                  "why": why, "channel_state": doc.get("channel_state"), "failures": doc.get("failures"), "words": words}
        if state in ("queued", "taken"):
            answer["poll"] = {"path": "/v1/connect/notify/test/result", "body": {"company": company, "test_id": doc.get("test_id")}}
        return _answer(200, answer)

    def notify_test(self, headers: dict, body: bytes) -> tuple:
        """`bromigos connect token --company <c> --name notify_slack --test`
        (docs/connections.md, "A test message"): one fixed message through
        the store's outbox, the broker and the stored webhook, waited for a
        few seconds; the answer says whether the webhook took it, or why not."""
        data = _json(body)
        if not data or set(data) - {"company", "channel", "surface", "who"}:
            raise Refused("bad_request", "The body is {company, channel}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.tools_site(company)
        channel = data.get("channel")
        if not (isinstance(channel, str) and S._CHANNEL_RE.fullmatch(channel)):
            raise Refused("bad_request", "channel is a notice channel: notify_slack, notify_discord, or notify_slack_<name>.")
        if channel not in site.connections:
            raise Refused("unknown_connection", f"The lab's settings name no notice channel {channel} for this business: "
                                                f"{', '.join(sorted(c for c in site.connections if S._CHANNEL_RE.fullmatch(c))) or 'none yet'}.", 404)
        doc = self._store_call(company, "POST", "/v1/notify/test", {"channel": channel, "by": caller.sub})
        test_id = doc.get("test_id")
        if not isinstance(test_id, int):
            raise Refused("store_refused", "The lab's store didn't say which test it queued.", 502)
        self.log(event="notify_test", result=doc.get("status"), company=company, channel=channel)
        for left in range(int(TEST_WAIT_SECONDS / TEST_POLL_SECONDS), -1, -1):
            doc = self._store_call(company, "GET", f"/v1/notify/test/{test_id}", None)
            if doc.get("state") not in ("queued", "taken") or doc.get("why") or not left:
                return self._test_answer(company, doc, True)
            self.sleep(TEST_POLL_SECONDS)

    def notify_test_result(self, headers: dict, body: bytes) -> tuple:
        """What became of a test asked for before (`test_id`), for an owner."""
        data = _json(body)
        if not data or set(data) - {"company", "test_id", "surface", "who"} or not (isinstance(data.get("test_id"), int)
                                                                                     and _TEST_ID_RE.fullmatch(str(data["test_id"]))):
            raise Refused("bad_request", "The body is {company, test_id}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        self.caller(headers, company, data)
        return self._test_answer(company, self._store_call(company, "GET", f"/v1/notify/test/{data['test_id']}", None), False)

    # ---- the company's egress App (`bromigos connect github`)
    def github_site(self, company: str) -> GitHubSite:
        site = self.settings.github.get(company)
        if site is None:
            raise Refused("unknown_company", "This company isn't set up for GitHub in the lab yet: its settings name its GitHub organisation "
                                             "and site first.", 409)
        return site

    def github_base(self, data: dict) -> str:
        """Where GitHub sends the person's browser back: Start's `base`, the
        address their computer reached this receiver on, when the lab serves
        it there; `public_base` for a command that sends none. Refused
        otherwise, before anything is issued."""
        if "base" not in data:
            return self.settings.public_base
        given = data["base"]
        base = given.rstrip("/").lower() if isinstance(given, str) and len(given) <= 220 else ""
        if base in self.settings.bases():
            return base
        raise Refused("unknown_base", "GitHub would send your browser back to an address this lab's receiver isn't served at, so "
                                      "nothing was started. Set your store's address to one of the lab's: "
                                      + ", ".join(self.settings.bases()) + ".")

    def github_start(self, headers: dict, body: bytes) -> tuple:
        """`bromigos connect github --company NAME [--check]` (docs/
        connections.md, "The egress App"): for an owner of the company, the
        manifest the command's page posts to GitHub, with a state for
        GitHub's first callback. `check`: nothing is written and no state is
        issued; each of the three entries says whether the receiver's policy
        lets it make it (`would_make`) or not (`failed`), as company setup's
        check does. When the company's broker already holds an App, nothing
        starts: each entry is `already` and the answer says what it reads."""
        data = _json(body)
        kinds = ("events", "lab_pins", *(k.body for k in APP_KINDS.values()))
        if (not data or set(data) - {"company", "check", "surface", "who", "base", *kinds} or not isinstance(data.get("check", False), bool)
                or not all(isinstance(data.get(k, False), bool) for k in kinds) or sum(bool(data.get(k)) for k in kinds) > 1):
            raise Refused("bad_request", "The body is {company, check: true or false, base, and at most one of events, lab_pins, schedule or merge_queue: true}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        caller = self.caller(headers, company, data)
        site = self.github_site(company)
        base = self.github_base(data)
        surface = data.get("surface") if data.get("surface") in SURFACES else "cli"
        if data.get("events"):
            return self._github_events_start(company, site, caller, base, surface, bool(data.get("check")))
        if data.get("lab_pins"):
            return self._github_lab_pins_start(company, site, caller, base, surface, bool(data.get("check")))
        for spec in APP_KINDS.values():
            if data.get(spec.body):
                return self._github_kind_start(spec, company, site, caller, base, surface, bool(data.get("check")))
        if data.get("check"):
            entries = []
            for name in GITHUB_ENTRIES:
                try:
                    allowed = "create" in self.vault.capabilities(f"{self.settings.vault_prefix}/generated/{company}/{name}")
                except VaultError as error:
                    allowed = False
                    self.log(event="github_start", result="vault_refused", company=company, reason=error.reason)
                entries.append({"name": name, "state": "would_make"} if allowed else
                               {"name": name, "state": "failed", "why": "the receiver's Vault policy does not let it make this one"})
            would = sum(1 for e in entries if e["state"] == "would_make")
            self.log(event="github_start", result="checked", company=company, states={e["name"]: e["state"] for e in entries})
            return _answer(200, {"company": company, "check": True, "org": site.org, "entries": entries, "permissions": dict(GITHUB_PERMISSIONS),
                                 "returns_to": base,
                                 "words": f"Checked: the lab would make {would} of the App's {len(entries)} entries if missing. Nothing was "
                                          "written. This receiver may not read Vault, so it cannot tell which are there already."})
        reads = self.github_reads_of(company)
        if "repositories" in reads:
            self.log(event="github_start", result="already", company=company)
            return _answer(200, {"company": company, "check": False, "status": "already", "org": site.org,
                                 "entries": [{"name": n, "state": "already"} for n in GITHUB_ENTRIES], "reads": reads,
                                 "words": "This company's egress App is there already and working: nothing was started. If it's ever deleted "
                                          "on GitHub, this command replaces it."})
        held = self.github_held_of(company, site.org)
        if held.get("held") and held.get("alive"):
            return self._github_resume(company, site, caller, surface, held)
        stored = self.github_stored.get(company)
        picking_up = stored is not None and self.github_states.clock() - stored[1] < GITHUB_PICKUP_SECONDS and (
            not held.get("held") or held.get("app_id") != stored[0])
        if picking_up:
            # This receiver stored a new App moments ago, and the broker still holds the one it
            # replaced (or none): never retire the new one, never make another.
            minutes = max(1, int((stored[1] + SYNC_SECONDS - self.github_states.clock()) // 60) + 1)
            self.log(event="github_start", result="picking_up", company=company)
            raise Refused("picking_up", f"The lab stored a new GitHub App for {company} a few minutes ago and is still picking it up. "
                                        f"Nothing was started: run `bromigos connect github --company {company}` again in about "
                                        f"{min(minutes, 10)} minutes.", 409)
        retired = None
        if held.get("held") and held.get("checked") is False:
            self.log(event="github_start", result="app_unreadable", company=company, reason=held.get("unreadable"))
            raise Refused("app_unreadable", "The lab's copy of this company's GitHub App (its id or key) can't be read, so nothing was "
                                            "checked with GitHub, retired or started. The lab's operator looks at the broker's copy of "
                                            f"the App's entries; then run `bromigos connect github --company {company}` again.", 503)
        if held.get("held") and held.get("gone") not in GITHUB_GONE:
            # Only GitHub's own 404 or 401 to the App's signed request says it's gone: never retire on anything else.
            self.log(event="github_retire", result="refused", company=company, reason="not_githubs_answer", gone=held.get("gone"))
            raise Refused("retire_unproven", "The lab couldn't confirm with GitHub that the App it holds is gone, so nothing was retired "
                                             f"or started. Try again in a minute: `bromigos connect github --company {company}`.", 503)
        if held.get("held"):
            retired = self._github_retire(company, caller, surface, held)
        elif held.get("why") in ("unknown", "broker_unreachable", "broker_answer"):
            raise Refused("github_unchecked", "The lab couldn't check with GitHub whether it holds an App for this company already, so "
                                              f"nothing was started. Try again in a minute: `bromigos connect github --company {company}`.", 503)
        flow = GitHubFlow("gfl_" + secrets.token_urlsafe(16), company, caller.sub, caller.who, surface, self.github_states.clock() + GITHUB_FLOW_SECONDS)
        self.github_states.add(flow)
        state = self.github_states.issue(flow, "created")
        manifest = github_manifest(site, base)
        post_url = site.apps_new(state)
        self.log(event="github_start", result="ok", company=company, via=caller.via, returns_to=base, retired=bool(retired))
        words = (f"GitHub opens next: press Create GitHub App for {site.org}, then install it on the company's "
                 "repositories (Only select repositories).")
        if retired:
            words = (f"The App the lab held for {company} is gone from GitHub, so the lab retired it and makes a new one now. If GitHub says "
                     "the name is taken, an App of that name is still in the organisation's settings: delete it there (the lab can't use "
                     "it), or add a number to the name on GitHub's page. " + words)
        answer = {"company": company, "check": False, "status": "started", "flow": flow.flow_id, "org": site.org, **({"account": "user"} if site.user else {}), "post_url": post_url,
                  "manifest": manifest, "permissions": dict(GITHUB_PERMISSIONS), "expires_at": _iso(flow.expires), "words": words}
        if retired:
            answer["retired"] = retired
        return _answer(200, answer)

    def _github_events_start(self, company: str, site: GitHubSite, caller: Caller, base: str, surface: str, check: bool) -> tuple:
        """`bromigos connect github --company NAME --events [--check]` (docs/
        events.md, "The events App"): the events App's manifest, with a state
        for GitHub's first callback; or, with `check`, whether the receiver's
        policy lets it make each entry and the relay key. Its webhook points
        at the company's relay address, so a company without one in the
        lab's settings is refused before anything is issued."""
        if not site.events_hook:
            raise Refused("no_events_hook", "The lab's settings have no relay address for this company's GitHub events yet "
                                            "(github.events_hook), so nothing was started.", 409)
        names = GITHUB_EVENTS_ENTRIES + (EVENT_RELAY_KEY,)
        if check:
            entries = []
            for name in names:
                try:
                    allowed = "create" in self.vault.capabilities(f"{self.settings.vault_prefix}/generated/{company}/{name}")
                except VaultError as error:
                    allowed = False
                    self.log(event="github_start", result="vault_refused", company=company, reason=error.reason, kind="events")
                entries.append({"name": name, "state": "would_make"} if allowed else
                               {"name": name, "state": "failed", "why": "the receiver's Vault policy does not let it make this one"})
            would = sum(1 for e in entries if e["state"] == "would_make")
            self.log(event="github_start", result="checked", company=company, kind="events", states={e["name"]: e["state"] for e in entries})
            return _answer(200, {"company": company, "check": True, "kind": "events", "org": site.org, **({"account": "user"} if site.user else {}), "entries": entries,
                                 "permissions": dict(GITHUB_EVENTS_PERMISSIONS), "events": list(GITHUB_EVENTS), "hook": site.events_hook,
                                 "returns_to": base,
                                 "words": f"Checked: the lab would make {would} of the events App's {len(entries)} entries if missing. Nothing "
                                          "was written."})
        held = self.github_held_of(company, site.org, kind="events")
        if held.get("held") and held.get("alive"):
            return self._github_events_held(company, site, held)
        flow = GitHubFlow("gfl_" + secrets.token_urlsafe(16), company, caller.sub, caller.who, surface,
                          self.github_states.clock() + GITHUB_FLOW_SECONDS, kind="events")
        self.github_states.add(flow)
        state = self.github_states.issue(flow, "created")
        post_url = site.apps_new(state)
        self.log(event="github_start", result="ok", company=company, kind="events", via=caller.via, returns_to=base)
        return _answer(200, {"company": company, "check": False, "status": "started", "kind": "events", "flow": flow.flow_id, "org": site.org, **({"account": "user"} if site.user else {}),
                             "post_url": post_url, "manifest": github_events_manifest(site, base), "permissions": dict(GITHUB_EVENTS_PERMISSIONS),
                             "events": list(GITHUB_EVENTS), "expires_at": _iso(flow.expires),
                             "words": (f"GitHub opens next: press Create GitHub App for {site.org}. This is the events App: it sends GitHub's "
                                       "events to the lab's relay, and when the lab's planner stops it may start its heartbeat again "
                                       "(Actions: write, Variables: read). Then install it on the same repositories as the egress App, and "
                                       "the company's control repository too (Only select repositories).")})

    def _github_lab_pins_start(self, company: str, site: GitHubSite, caller: Caller, base: str, surface: str, check: bool) -> tuple:
        """`bromigos connect github --company NAME --lab-pins [--check]`
        (docs/lab-pins.md): the pin bot's App's manifest, with a state for
        GitHub's first callback; or, with `check`, whether the receiver's
        policy lets it make each entry. A company whose settings name no
        infrastructure repository is refused before anything is issued. An
        App the broker holds already is never made again: installed, nothing
        starts; not installed, the answer is its install page."""
        repo = site.lab_pins_repository
        if not repo:
            raise Refused("no_lab_pins_repository", "The lab's settings name no repository for this company's pin bot yet "
                                                    "(github.lab_pins_repository), so nothing was started.", 409)
        words_install = f"Only select repositories, then {repo} alone"
        if check:
            entries = []
            for name in GITHUB_LAB_PINS_ENTRIES:
                try:
                    allowed = "create" in self.vault.capabilities(f"{self.settings.vault_prefix}/generated/{company}/{name}")
                except VaultError as error:
                    allowed = False
                    self.log(event="github_start", result="vault_refused", company=company, reason=error.reason, kind="lab-pins")
                entries.append({"name": name, "state": "would_make"} if allowed else
                               {"name": name, "state": "failed", "why": "the receiver's Vault policy does not let it make this one"})
            would = sum(1 for e in entries if e["state"] == "would_make")
            self.log(event="github_start", result="checked", company=company, kind="lab-pins", states={e["name"]: e["state"] for e in entries})
            return _answer(200, {"company": company, "check": True, "kind": "lab-pins", "org": site.org, "repository": repo, "entries": entries,
                                 "permissions": dict(GITHUB_LAB_PINS_PERMISSIONS), "returns_to": base,
                                 "words": f"Checked: the lab would make {would} of the pin bot's App's {len(entries)} entries if missing. Nothing "
                                          "was written."})
        held = self.github_held_of(company, site.org, kind="lab-pins")
        if held.get("held") and held.get("alive"):
            slug, name = held["slug"], held.get("name") or held["slug"]
            answer = {"company": company, "check": False, "kind": "lab-pins", "org": site.org, "repository": repo, "app": {"name": name, "slug": slug}}
            if held.get("installation"):
                self.log(event="github_start", result="already", company=company, kind="lab-pins", app=slug)
                return _answer(200, dict(answer, status="already", words=f"{company}'s pin bot App is there already and installed: nothing was started."))
            flow = GitHubFlow("gfl_" + secrets.token_urlsafe(16), company, caller.sub, caller.who, surface,
                              self.github_states.clock() + GITHUB_FLOW_SECONDS, kind="lab-pins")
            flow.app_slug, flow.app_name = slug, name
            flow.entries.update({"github-lab-pins-app-id": "already", "github-lab-pins-app-key": "already"})
            self.github_states.add(flow)
            state = self.github_states.issue(flow, "installed")
            flow.status = "installing"
            flow.install_url = f"{GITHUB_WEB}/apps/{urllib.parse.quote(slug)}/installations/new?state={state}"
            flow.words = f"{name} was made before; install it on {site.org}: {words_install}."
            self.log(event="github_start", result="install_existing", company=company, kind="lab-pins", app=slug)
            return _answer(200, dict(answer, status="install", flow=flow.flow_id, install_url=flow.install_url, words=flow.words,
                                     expires_at=_iso(flow.expires)))
        if held.get("held"):
            # Made before but not usable (gone from GitHub, or the lab's copy unreadable): nothing is retired here.
            self.log(event="github_start", result="held_unusable", company=company, kind="lab-pins")
            raise Refused("lab_pins_app_unusable", "The lab holds a pin bot App for this company that it can't use (GitHub doesn't know it, or "
                                                   "the lab's copy can't be read), so nothing was started. The lab's operator removes its "
                                                   "three entries (github-lab-pins-app-*), then run this again.", 409)
        if held.get("why") in ("unknown", "broker_unreachable", "broker_answer"):
            raise Refused("github_unchecked", "The lab couldn't check with GitHub whether it holds a pin bot App for this company already, so "
                                              f"nothing was started. Try again in a minute: `bromigos connect github --company {company} --lab-pins`.", 503)
        flow = GitHubFlow("gfl_" + secrets.token_urlsafe(16), company, caller.sub, caller.who, surface,
                          self.github_states.clock() + GITHUB_FLOW_SECONDS, kind="lab-pins")
        self.github_states.add(flow)
        state = self.github_states.issue(flow, "created")
        post_url = site.apps_new(state)
        self.log(event="github_start", result="ok", company=company, kind="lab-pins", via=caller.via, returns_to=base)
        return _answer(200, {"company": company, "check": False, "status": "started", "kind": "lab-pins", "flow": flow.flow_id, "org": site.org,
                             "repository": repo, "post_url": post_url, "manifest": github_lab_pins_manifest(site, base),
                             "permissions": dict(GITHUB_LAB_PINS_PERMISSIONS), "expires_at": _iso(flow.expires),
                             "words": (f"GitHub opens next: press Create GitHub App for {site.org}. This is the lab's pin bot App: it pushes "
                                       "the \"Lab follows main\" branch and writes its pull request (Contents and Pull requests: write), and "
                                       f"never merges. Then install it: {words_install}.")})

    def _github_lab_pins_created(self, flow: GitHubFlow, site: GitHubSite, app_id: int, owner: str, granted: dict, pem: str, settings_url: str):
        """After Create, for the pin bot's App: its id, then its key, each
        create-only; then on to Install, on the one repository."""
        again = f"`bromigos connect github --company {flow.company} --lab-pins`"
        if owner.lower() != site.org.lower() or granted != GITHUB_LAB_PINS_PERMISSIONS:
            why = (f"it belongs to {owner or 'another account'}, not {site.org}" if owner.lower() != site.org.lower()
                   else "its permissions aren't exactly Contents and Pull requests: write and Metadata: read")
            return self._github_failed(flow, "wrong_app", f"The new App wasn't kept: {why}. Delete it ({settings_url}), then run {again} again.")
        made = self._github_write(flow, "github-lab-pins-app-id", str(app_id))
        if made != "made":
            return self._github_failed(flow, "already" if made == "already" else "vault_refused",
                                       (f"The lab holds a pin bot App for {flow.company} already, so this new one couldn't be kept. Delete it "
                                        f"({settings_url}).") if made == "already" else
                                       f"The lab couldn't store the App (its Vault refused). Delete it ({settings_url}), then run {again} again.")
        if self._github_write(flow, "github-lab-pins-app-key", pem) != "made":
            return self._github_failed(flow, "vault_refused", f"The lab stored the pin bot App's id but couldn't store its key. Delete the App "
                                       f"({settings_url}) and the id's entry, then run {again} again.")
        state = self.github_states.issue(flow, "installed")
        flow.status = "installing"
        flow.install_url = f"{GITHUB_WEB}/apps/{flow.app_slug}/installations/new?state={state}"
        flow.words = (f"GitHub made {flow.app_name}, and the lab stored it. Now install it: Only select repositories, then "
                      f"{site.lab_pins_repository} alone.")
        self.log(event="github_connect", result="created", company=flow.company, kind="lab-pins", app=flow.app_slug, entries=dict(flow.entries))
        return redirect(flow.install_url)

    def _github_kind_start(self, spec: AppKind, company: str, site: GitHubSite, caller: Caller, base: str, surface: str, check: bool) -> tuple:
        """`bromigos connect github --company NAME --schedule|--merge-queue
        [--check]` (APP_KINDS; docs/schedules.md, "The scheduled jobs' own
        budget"; docs/merge-queue.md): the kind's App's manifest, with a state for GitHub's first callback; or,
        with `check`, whether the receiver's policy lets it make each entry.
        An App the broker holds already is never made again: installed,
        nothing starts; not installed, the answer is its install page.
        `to_tick`: the repositories to choose at Install, when the egress
        App's listing gives them (its project list and the control
        repository), else empty and the words say which."""
        again = f"`bromigos connect github --company {company} {spec.flag}`"
        if check:
            entries = []
            for name in spec.entries:
                try:
                    allowed = "create" in self.vault.capabilities(f"{self.settings.vault_prefix}/generated/{company}/{name}")
                except VaultError as error:
                    allowed = False
                    self.log(event="github_start", result="vault_refused", company=company, reason=error.reason, kind=spec.kind)
                entries.append({"name": name, "state": "would_make"} if allowed else
                               {"name": name, "state": "failed", "why": "the receiver's Vault policy does not let it make this one"})
            would = sum(1 for e in entries if e["state"] == "would_make")
            self.log(event="github_start", result="checked", company=company, kind=spec.kind, states={e["name"]: e["state"] for e in entries})
            return _answer(200, {"company": company, "check": True, "kind": spec.kind, "org": site.org, "entries": entries,
                                 "permissions": dict(spec.permissions), "returns_to": base,
                                 "words": f"Checked: the lab would make {would} of the {spec.noun}'s {len(entries)} entries if missing. "
                                          "Nothing was written."})
        reads = self.github_reads_of(company)
        to_tick = list(reads.get("to_tick") or [])
        if reads.get("control") and reads["control"] not in to_tick:
            to_tick.append(reads["control"])
        words_install = "Only select repositories, then " + _and_list(to_tick) if to_tick else spec.install_to
        held = self.github_held_of(company, site.org, kind=spec.kind)
        if held.get("held") and held.get("alive"):
            slug, name = held["slug"], held.get("name") or held["slug"]
            answer = {"company": company, "check": False, "kind": spec.kind, "org": site.org, "to_tick": to_tick,
                      "app": {"name": name, "slug": slug}}
            if held.get("installation"):
                self.log(event="github_start", result="already", company=company, kind=spec.kind, app=slug)
                return _answer(200, dict(answer, status="already", words=f"{company}'s {spec.noun} is there already and installed: "
                                                                          "nothing was started."))
            flow = GitHubFlow("gfl_" + secrets.token_urlsafe(16), company, caller.sub, caller.who, surface,
                              self.github_states.clock() + GITHUB_FLOW_SECONDS, kind=spec.kind)
            flow.app_slug, flow.app_name = slug, name
            flow.entries.update({spec.entries[0]: "already", spec.entries[1]: "already"})
            self.github_states.add(flow)
            state = self.github_states.issue(flow, "installed")
            flow.status = "installing"
            flow.install_url = f"{GITHUB_WEB}/apps/{urllib.parse.quote(slug)}/installations/new?state={state}"
            flow.words = f"{name} was made before; install it on {site.org}: {words_install}."
            self.log(event="github_start", result="install_existing", company=company, kind=spec.kind, app=slug)
            return _answer(200, dict(answer, status="install", flow=flow.flow_id, install_url=flow.install_url, words=flow.words,
                                     expires_at=_iso(flow.expires)))
        if held.get("held"):
            # Made before but not usable (gone from GitHub, or the lab's copy unreadable): nothing is retired here.
            self.log(event="github_start", result="held_unusable", company=company, kind=spec.kind)
            raise Refused(f"{spec.error}_unusable", f"The lab holds a {spec.noun} for this company that it can't use (GitHub doesn't "
                                                    "know it, or the lab's copy can't be read), so nothing was started. The lab's operator "
                                                    f"removes its three entries ({spec.entries[0].rsplit('-', 1)[0]}-*), then run this again.", 409)
        if held.get("why") in ("unknown", "broker_unreachable", "broker_answer"):
            raise Refused("github_unchecked", f"The lab couldn't check with GitHub whether it holds a {spec.noun} for this company "
                                              f"already, so nothing was started. Try again in a minute: {again}.", 503)
        flow = GitHubFlow("gfl_" + secrets.token_urlsafe(16), company, caller.sub, caller.who, surface,
                          self.github_states.clock() + GITHUB_FLOW_SECONDS, kind=spec.kind)
        self.github_states.add(flow)
        state = self.github_states.issue(flow, "created")
        post_url = site.apps_new(state)
        self.log(event="github_start", result="ok", company=company, kind=spec.kind, via=caller.via, returns_to=base)
        return _answer(200, {"company": company, "check": False, "status": "started", "kind": spec.kind, "flow": flow.flow_id, "org": site.org,
                             **({"account": "user"} if site.user else {}), "to_tick": to_tick, "post_url": post_url,
                             "manifest": github_app_manifest(spec, site, base), "permissions": dict(spec.permissions),
                             "expires_at": _iso(flow.expires),
                             "words": f"GitHub opens next: press Create GitHub App for {site.org}. {spec.about} Then install it: {words_install}."})

    def _github_kind_created(self, spec: AppKind, flow: GitHubFlow, site: GitHubSite, app_id: int, owner: str, granted: dict, pem: str, settings_url: str):
        """After Create, for an AppKind's App: its id, then its key,
        each create-only; then on to Install."""
        again = f"`bromigos connect github --company {flow.company} {spec.flag}`"
        if owner.lower() != site.org.lower() or granted != spec.permissions:
            why = (f"it belongs to {owner or 'another account'}, not {site.org}" if owner.lower() != site.org.lower()
                   else "its permissions aren't exactly " + spec.granted)
            return self._github_failed(flow, "wrong_app", f"The new App wasn't kept: {why}. Delete it ({settings_url}), then run {again} again.")
        made = self._github_write(flow, spec.entries[0], str(app_id))
        if made != "made":
            return self._github_failed(flow, "already" if made == "already" else "vault_refused",
                                       (f"The lab holds a {spec.noun} for {flow.company} already, so this new one couldn't be kept. "
                                        f"Delete it ({settings_url}).") if made == "already" else
                                       f"The lab couldn't store the App (its Vault refused). Delete it ({settings_url}), then run {again} again.")
        if self._github_write(flow, spec.entries[1], pem) != "made":
            return self._github_failed(flow, "vault_refused", f"The lab stored the {spec.noun}'s id but couldn't store its key. "
                                       f"Delete the App ({settings_url}) and the id's entry, then run {again} again.")
        state = self.github_states.issue(flow, "installed")
        flow.status = "installing"
        flow.install_url = f"{GITHUB_WEB}/apps/{flow.app_slug}/installations/new?state={state}"
        flow.words = f"GitHub made {flow.app_name}, and the lab stored it. Now install it on {spec.install_to}."
        self.log(event="github_connect", result="created", company=flow.company, kind=spec.kind, app=flow.app_slug, entries=dict(flow.entries))
        return redirect(flow.install_url)

    def _github_events_held(self, company: str, site: GitHubSite, held: dict) -> tuple:
        """An events App the lab holds already (its broker says GitHub knows
        it): nothing is made. When the App lacks what was added since it was
        made (GITHUB_EVENTS_ADDED), the answer is its permissions page
        (`update`): the owner sets them and saves, and GitHub then asks once
        to approve the change on its installation. When the App still sends
        events the lab no longer takes (GITHUB_EVENTS_DROPPED, which the
        broker reads from GitHub's `GET /app`), the same page with `drops`:
        the owner unticks them and saves, with no approval to follow. When
        the App has them and its installation hasn't accepted them yet, the
        installation's page (`review`). Otherwise `already`."""
        slug, name = held["slug"], held.get("name") or held["slug"]
        app, installed = held.get("permissions") or {}, held.get("installation_permissions") or {}

        def lacks(have: dict) -> dict:
            return {k: v for k, v in GITHUB_EVENTS_ADDED.items() if _LEVELS.get(have.get(k, ""), 0) < _LEVELS[v]}
        base = {"company": company, "check": False, "kind": "events", "org": site.org, **({"account": "user"} if site.user else {}), "app": {"name": name, "slug": slug}}
        installation = held.get("installation")
        drops = [e for e in held.get("events") or [] if e in GITHUB_EVENTS_DROPPED]
        if drops and not lacks(app):
            # Only events to untick: the same page, Save changes, and no approval on the installation (nothing is granted).
            untick = " and ".join(GITHUB_EVENTS_DROPPED[e] for e in drops)
            self.log(event="github_start", result="update", company=company, kind="events", app=slug, drops=drops)
            return _answer(200, dict(base, status="update", adds={}, drops=drops,
                                     update_url=site.app_page(slug, "permissions"),
                                     words=(f"{name} still sends an event for every CI job and step, more than the lab's relay may answer "
                                            f"in a day. On the page that opens, under Subscribe to events, untick {untick}, and press Save "
                                            "changes. Nothing else about the App changes, and GitHub asks no approval for it.")))
        if lacks(app):
            self.log(event="github_start", result="update", company=company, kind="events", app=slug, adds=sorted(lacks(app)))
            also = (f" Under Subscribe to events on the same page, untick {' and '.join(GITHUB_EVENTS_DROPPED[e] for e in drops)}." if drops else "")
            return _answer(200, dict(base, status="update", adds=lacks(app), **({"drops": drops} if drops else {}),
                                     update_url=site.app_page(slug, "permissions"),
                                     words=(f"{name} was made before the lab asked it for more. On the page that opens, set "
                                            f"{_settings_words(lacks(app))}.{also} Press Save changes. GitHub then asks "
                                            "once to approve the new permissions on its installation: press Review request, then Accept new "
                                            "permissions. Nothing else about the App changes. Install it on the company's control repository "
                                            "too, if it isn't there yet.")))
        if installation and lacks(installed):
            self.log(event="github_start", result="review", company=company, kind="events", app=slug)
            return _answer(200, dict(base, status="review",
                                     review_url=site.installation_page(installation),
                                     words=(f"{name} has the new permissions, but its installation on {site.org} hasn't accepted them yet. "
                                            "On the page that opens, press Review request, then Accept new permissions.")))
        self.log(event="github_start", result="already", company=company, kind="events", app=slug)
        words = (f"{company}'s events App is there already, with every permission it needs: nothing was started." if installation else
                 f"{name} was made before but isn't installed on {site.org}: install it from its page on GitHub, on the same repositories "
                 "as the egress App and the company's control repository.")
        return _answer(200, dict(base, status="already", words=words))

    def _github_events_created(self, flow: GitHubFlow, site: GitHubSite, app_id: int, owner: str, granted: dict, pem: str, hook_secret,
                               settings_url: str):
        """After Create, for the events App: its id and key, then its webhook
        secret (GitHub's own; when GitHub gave none, one the lab makes and
        sets on the App with the App's own JWT), then the company's relay key
        if there is none, each create-only; then on to Install."""
        again = f"`bromigos connect github --company {flow.company} --events`"
        if owner.lower() != site.org.lower() or granted != GITHUB_EVENTS_PERMISSIONS:
            why = (f"it belongs to {owner or 'another account'}, not {site.org}" if owner.lower() != site.org.lower()
                   else "its permissions aren't exactly the events App's (reads, Actions write and Variables read)")
            return self._github_failed(flow, "wrong_app", f"The new App wasn't kept: {why}. Delete it ({settings_url}), then run {again} again.")
        made = self._github_write(flow, "github-events-app-id", str(app_id))
        if made != "made":
            return self._github_failed(flow, "already" if made == "already" else "vault_refused",
                                       (f"The lab holds an events App for {flow.company} already, so this new one couldn't be kept. Delete it "
                                        f"({settings_url}).") if made == "already" else
                                       f"The lab couldn't store the App (its Vault refused). Delete it ({settings_url}), then run {again} again.")
        if self._github_write(flow, "github-events-app-key", pem) != "made":
            return self._github_failed(flow, "vault_refused", f"The lab stored the events App's id but couldn't store its key. Delete the App "
                                       f"({settings_url}) and the id's entry, then run {again} again.")
        secret = hook_secret if isinstance(hook_secret, str) and _WEBHOOK_SECRET_RE.fullmatch(hook_secret) else None
        if secret is None:
            secret = secrets.token_hex(32)
            body = json.dumps({"url": site.events_hook, "content_type": "json", "secret": secret, "insecure_ssl": "0"}).encode("utf-8")
            try:
                status, _raw = self.send("PATCH", f"{self.settings.github_api_url}/app/hook/config",
                                         {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                          "Authorization": f"Bearer {app_jwt(app_id, pem, self.github_states.clock())}",
                                          "Content-Type": "application/json", "User-Agent": "connections-receiver"}, body, 15.0)
            except (urllib.error.URLError, OSError, ValueError):
                status = None
            if status != 200:
                return self._github_failed(flow, "hook_not_set", f"GitHub made the events App, but the lab couldn't set its webhook secret "
                                           f"({status or 'no answer'}). Delete the App ({settings_url}) and its two entries, then run {again} again.")
        pem = None
        if self._github_write(flow, "github-events-webhook-secret", secret) != "made":
            return self._github_failed(flow, "vault_refused", f"The lab couldn't store the events App's webhook secret. Delete the App "
                                       f"({settings_url}) and its entries, then run {again} again.")
        secret = None
        if self._github_write(flow, EVENT_RELAY_KEY, secrets.token_hex(32)) == "failed":
            return self._github_failed(flow, "vault_refused", "The lab stored the events App but couldn't make the company's relay key "
                                       "(its Vault refused): ask the lab's operator to look at the receiver's log.")
        state = self.github_states.issue(flow, "installed")
        flow.status = "installing"
        flow.install_url = f"{GITHUB_WEB}/apps/{flow.app_slug}/installations/new?state={state}"
        flow.words = (f"GitHub made {flow.app_name}, and the lab stored it. Now install it: Only select repositories, then the same ones as "
                      "the egress App, and the company's control repository too.")
        self.log(event="github_connect", result="created", company=flow.company, kind="events", app=flow.app_slug, entries=dict(flow.entries))
        return redirect(flow.install_url)

    def _github_retire(self, company: str, caller: Caller, surface: str, held: dict) -> dict:
        """The App the broker holds is gone by GitHub's own answer (404 or 401
        to its signed JWT, and nothing else: checked again here): destroy its three entries
        (Vault.retire, never reading them), record who, when and why, and go
        on to Create in the same run. Refused, and nothing started, when
        Vault won't: the receiver's policy needs its retire stanza."""
        why = held.get("gone")
        if why not in GITHUB_GONE:
            raise Refused("retire_unproven", "The lab couldn't confirm with GitHub that the App is gone: nothing was retired.", 503)
        for name in GITHUB_ENTRIES:
            try:
                self.vault.retire(f"{self.settings.vault_prefix}/generated/{company}/{name}")
            except VaultError as error:
                self.log(event="github_retire", result="failed", company=company, entry=name, reason=error.reason, vault_status=error.status)
                raise Refused("retire_refused", "The App the lab holds for this company is gone from GitHub, and the lab couldn't retire it: "
                                                "its secret store refused. Nothing was started. The lab's operator applies the receiver's "
                                                "secret-store policy (its connections play), then this runs again.", 503) from error
        app = held.get("app_id")
        self.log(event="github_retire", result="retired", company=company, app_id=app, why=why)
        self.record(company, caller.sub, "github", "retired",
                    f"{caller.who} replaced the GitHub App {app or ''} the lab held: GitHub says it's gone ({why})".replace("  ", " "), surface)
        return {"app_id": app, "why": why}

    def _github_resume(self, company: str, site: GitHubSite, caller: Caller, surface: str, held: dict) -> tuple:
        """An App made before (the company's broker holds its id and key):
        never Create again. When GitHub says it is installed on the company's
        organisation, its installation is kept (create-only) and the connect
        is done; when it isn't, the answer is the existing App's install page,
        with a state for GitHub's return, as after Create."""
        slug, name = held["slug"], held.get("name") or held["slug"]
        flow = GitHubFlow("gfl_" + secrets.token_urlsafe(16), company, caller.sub, caller.who, surface, self.github_states.clock() + GITHUB_FLOW_SECONDS)
        flow.app_slug, flow.app_name = slug, name
        flow.entries.update({"github-app-id": "already", "github-app-key": "already"})
        self.github_states.add(flow)
        installation = held.get("installation")
        if installation:
            made = self._github_write(flow, "github-app-installation", str(installation))
            if made == "failed":
                flow.status, flow.word = "refused", "vault_refused"
                flow.words = (f"{name} is installed on {site.org}, but the lab couldn't store its installation (its Vault refused). "
                              "Ask the lab's operator to look at the receiver's log.")
            else:
                flow.status = "done"
                flow.words = (f"{name} was made before, and GitHub says it is installed on {site.org}: the lab kept its installation. "
                              f"It picks it up within {SYNC_SECONDS // 60} minutes; the terminal says what it can read."
                              if made == "made" else f"{name} was made before and is installed on {site.org}; the lab has its installation already.")
                if made == "made":
                    self.record(company, caller.sub, "github", "connected", f"{caller.who} connected the GitHub App {name} for the lab's reads",
                                surface)
            self.log(event="github_start", result="resumed", company=company, app=slug, entries=dict(flow.entries))
            return _answer(200, {"company": company, "check": False, "status": "resumed", "flow": flow.flow_id, "org": site.org,
                                 "app": {"name": name, "slug": slug}, "entries": [{"name": n, "state": flow.entries[n]} for n in GITHUB_ENTRIES],
                                 "state": flow.status, "selection": held.get("selection") or "", "words": flow.words,
                                 "expires_at": _iso(flow.expires)})
        state = self.github_states.issue(flow, "installed")
        flow.status = "installing"
        flow.install_url = f"{GITHUB_WEB}/apps/{urllib.parse.quote(slug)}/installations/new?state={state}"
        flow.words = f"{name} was made before; install it on {site.org}: Only select repositories, then the company's."
        self.log(event="github_start", result="install_existing", company=company, app=slug)
        return _answer(200, {"company": company, "check": False, "status": "install", "flow": flow.flow_id, "org": site.org,
                             "app": {"name": name, "slug": slug}, "install_url": flow.install_url,
                             "entries": [{"name": n, "state": flow.entries[n]} for n in GITHUB_ENTRIES if n in flow.entries],
                             "words": flow.words, "expires_at": _iso(flow.expires)})

    def _github_failed(self, flow: GitHubFlow, word: str, words: str) -> S.Download:
        flow.status, flow.word, flow.words = "refused", word, words
        self.log(event="github_connect", result=word, company=flow.company, entries=dict(flow.entries))
        return page(400, "Not connected", words)

    def _github_write(self, flow: GitHubFlow, name: str, value: str) -> str:
        """One entry, create-only, the moment it is known: made, already or failed."""
        try:
            state = self.vault.create(f"{self.settings.vault_prefix}/generated/{flow.company}/{name}", {"value": value})
        except VaultError as error:
            self.log(event="github_write", result="failed", company=flow.company, entry=name, reason=error.reason, vault_status=error.status)
            state = "failed"
        flow.entries[name] = state
        return state

    def github_created(self, query: str):
        """GitHub's first callback (the owner pressed Create): convert the
        one-hour code into the App (no token: the code is the credential),
        write its id and its key create-only at once, drop the key, and
        send the browser to the App's install page with the second state."""
        params = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))
        try:
            flow = self.github_states.take(params.get("state") or "", "created")
        except Refused as refused:
            self.log(event="github_callback", step="created", result="refused", reason=refused.word, state_given=bool(params.get("state")))
            return page(400, "Not connected", refused.words)
        site = self.settings.github.get(flow.company)
        code = params.get("code") or ""
        if site is None or not _GITHUB_CODE_RE.fullmatch(code):
            return self._github_failed(flow, "no_code", "GitHub sent no code for the new App: " + GITHUB_STALE.format(company=flow.company))
        try:
            status, raw = self.send("POST", f"{self.settings.github_api_url}/app-manifests/{urllib.parse.quote(code)}/conversions",
                                    {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "connections-receiver"},
                                    b"", 15.0)
        except (urllib.error.URLError, OSError):
            return self._github_failed(flow, "github_unreachable", "GitHub couldn't be reached from the lab. The App was made on GitHub but "
                                       "nothing was stored: delete it in the organisation's settings (Developer settings, GitHub Apps), then "
                                       f"run `bromigos connect github --company {flow.company}` again.")
        try:
            app = json.loads(raw) if status == 201 else None
        except ValueError:
            app = None
        if not isinstance(app, dict):
            return self._github_failed(flow, "conversion_failed", f"GitHub didn't accept the App's code ({status}): it works once, for an hour. "
                                       + GITHUB_STALE.format(company=flow.company))
        app_id, slug, name, pem = app.get("id"), app.get("slug"), app.get("name"), app.get("pem")
        owner = ((app.get("owner") or {}).get("login") or "") if isinstance(app.get("owner"), dict) else ""
        granted = app.get("permissions") if isinstance(app.get("permissions"), dict) else {}
        hook_secret = app.get("webhook_secret") if flow.kind == "events" else None
        app["pem"] = app["client_secret"] = app["webhook_secret"] = None      # never kept here; the events App's secret is stored below
        if (isinstance(app_id, bool) or not isinstance(app_id, int) or not 0 < app_id < 10 ** 12 or not isinstance(slug, str)
                or not _APP_SLUG_RE.fullmatch(slug) or not isinstance(pem, str) or not pem.startswith("-----BEGIN") or len(pem) > 8192):
            return self._github_failed(flow, "conversion_failed", "GitHub's answer for the new App couldn't be read: nothing was stored. "
                                       + GITHUB_STALE.format(company=flow.company))
        flow.app_slug = slug
        flow.app_name = name if isinstance(name, str) and len(name) <= 80 else slug
        settings_url = site.app_page(slug, "advanced")
        if flow.kind == "events":
            return self._github_events_created(flow, site, app_id, owner, granted, pem, hook_secret, settings_url)
        if flow.kind == "lab-pins":
            return self._github_lab_pins_created(flow, site, app_id, owner, granted, pem, settings_url)
        if flow.kind in APP_KINDS:
            return self._github_kind_created(APP_KINDS[flow.kind], flow, site, app_id, owner, granted, pem, settings_url)
        if owner.lower() != site.org.lower() or granted != GITHUB_PERMISSIONS:
            pem = None
            why = (f"it belongs to {owner or 'another account'}, not {site.org}" if owner.lower() != site.org.lower()
                   else "its permissions aren't exactly Contents: read and Metadata: read")
            return self._github_failed(flow, "wrong_app", f"The new App wasn't kept: {why}. Delete it ({settings_url}), then run "
                                       f"`bromigos connect github --company {flow.company}` again.")
        if self._github_write(flow, "github-app-id", str(app_id)) != "made":
            pem = None
            already = flow.entries["github-app-id"] == "already"
            return self._github_failed(flow, "already" if already else "vault_refused",
                                       ("The lab holds another App for this company that it hadn't picked up yet, so this new one couldn't "
                                        f"be kept. Run `bromigos connect github --company {flow.company}` again in ten minutes: it checks "
                                        f"the held App with GitHub and goes on with it, or replaces it if it's gone. This new App can't be "
                                        f"used; you can delete it ({settings_url}).") if already else
                                       ("The lab couldn't store the App (its Vault refused), so nothing was kept. Delete the new App "
                                        f"({settings_url}), then run `bromigos connect github --company {flow.company}` again."))
        self.github_stored[flow.company] = (app_id, self.github_states.clock())
        key_state = self._github_write(flow, "github-app-key", pem)
        pem = None
        if key_state != "made":
            return self._github_failed(flow, "vault_refused", "The lab stored the App's id but couldn't store its key. Delete the new App "
                                       f"({settings_url}) and the id's entry, then run `bromigos connect github --company {flow.company}` again.")
        state = self.github_states.issue(flow, "installed")
        flow.status = "installing"
        flow.install_url = f"{GITHUB_WEB}/apps/{slug}/installations/new?state={state}"
        flow.words = f"GitHub made {flow.app_name}, and the lab stored its id and key. Now install it: Only select repositories, then the company's."
        self.log(event="github_connect", result="created", company=flow.company, app=slug, entries=dict(flow.entries))
        return redirect(flow.install_url)

    def github_installed(self, query: str):
        """GitHub's second callback (the owner installed it): the
        installation id, create-only. GitHub warns that it can be spoofed;
        here it is taken only inside this state's flow, and a wrong one
        cannot grant anything: a token is minted only with this App's own
        key, and a private App installs only on its own organisation."""
        params = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))
        try:
            flow = self.github_states.take(params.get("state") or "", "installed")
        except Refused as refused:
            # An install started from the App's own GitHub page, not from the command's link, comes
            # back with no state: the command's next run finds that installation through the broker.
            self.log(event="github_callback", step="installed", result="refused", reason=refused.word, state_given=bool(params.get("state")),
                     setup_action=re.sub(r"[^a-z_]", "", (params.get("setup_action") or "")[:20]) or None)
            words = refused.words if params.get("state") else (
                "GitHub sent no link of this lab's with the install, so it couldn't be kept from here. Run "
                "`bromigos connect github --company NAME` again: the lab finds the installation on GitHub and keeps it.")
            return page(400, "Not connected", words)
        installation = params.get("installation_id") or ""
        if not re.fullmatch(r"[1-9][0-9]{0,14}", installation):
            return self._github_failed(flow, "no_installation", "GitHub sent no installation: install the App from its page "
                                       f"({GITHUB_WEB}/apps/{flow.app_slug}/installations/new), then run "
                                       f"`bromigos connect github --company {flow.company}` again to see what it reads.")
        entry = {"events": "github-events-app-installation", "lab-pins": "github-lab-pins-app-installation",
                 **{k: spec.entries[2] for k, spec in APP_KINDS.items()}}.get(flow.kind, "github-app-installation")
        state = self._github_write(flow, entry, installation)
        if state == "failed":
            return self._github_failed(flow, "vault_refused", "The lab couldn't store the installation (its Vault refused). The App is made "
                                       "and its key stored: ask the lab's operator to look at the receiver's log.")
        flow.status = "done"
        flow.words = (f"{flow.app_name} is installed. The lab picks it up within {SYNC_SECONDS // 60} minutes; the terminal says what it can read."
                      if state == "made" else f"{flow.app_name} is installed, and an installation was stored already: the lab keeps that one.")
        if flow.kind == "events" and state == "made":
            # It reads nothing the lab lists: the lab's relay starts taking its events once the lab has picked it up.
            flow.words = (f"{flow.app_name} is installed. GitHub now sends the company's events to the lab's relay; the lab picks up the "
                          "App and starts collecting them within about 20 minutes.")
        if flow.kind == "lab-pins" and state == "made":
            flow.words = (f"{flow.app_name} is installed. The lab picks it up within {SYNC_SECONDS // 60} minutes; the pin bot's next round "
                          "then opens its pull request.")
        if flow.kind in APP_KINDS and state == "made":
            flow.words = f"{flow.app_name} is installed. The lab picks it up within {SYNC_SECONDS // 60} minutes; {APP_KINDS[flow.kind].installed}"
        purpose = {"events": "events", "lab-pins": "pin bot", **{k: spec.purpose for k, spec in APP_KINDS.items()}}.get(flow.kind, "reads")
        self.record(flow.company, flow.sub, "github", "connected", f"{flow.who} made the GitHub App {flow.app_name} for the lab's {purpose}", flow.surface)
        self.log(event="github_connect", result="installed", company=flow.company, kind=flow.kind, app=flow.app_slug, entries=dict(flow.entries))
        return page(200, "Installed", flow.words)

    def github_flow(self, flow_id: str, headers: dict) -> tuple:
        """Where the connect stands, for the owner who started it."""
        flow = self.github_states.get(flow_id) if _GITHUB_FLOW_RE.fullmatch(flow_id) else None
        if flow is None:
            raise Refused("not_found", "No such connect.", 404)
        caller = self.caller(headers, flow.company, {})
        if caller.sub != flow.sub:
            raise Refused("not_found", "No such connect.", 404)
        if flow.status in ("pending", "installing") and self.github_states.clock() > flow.expires:
            flow.status, flow.word, flow.words = "refused", "state_expired", "The hour this connect had ran out: " + GITHUB_STALE.format(company=flow.company)
        return _answer(200, {"flow": flow.flow_id, "company": flow.company, "state": flow.status, "error": flow.word or None,
                             "app": {"name": flow.app_name, "slug": flow.app_slug} if flow.app_slug else None,
                             "entries": [{"name": n, "state": flow.entries[n]} for n in flow_entries(flow) if n in flow.entries],
                             "kind": flow.kind,
                             "words": flow.words or "Waiting for GitHub: press Create GitHub App.", "expires_at": _iso(flow.expires)})

    def github_reads_of(self, company: str) -> dict:
        """What the company's egress App can read, from its broker (POST
        /v1/github/app on the broker's stop port, the stop bell's token):
        {repositories, missing, compared, permissions}, or {why}."""
        url = self.settings.stop_brokers.get(company)
        if not url:
            return {"why": "no_broker"}
        try:
            with open(self.settings.stop_token_file, encoding="ascii") as handle:
                token = handle.read(512).strip()
        except (OSError, UnicodeDecodeError):
            token = ""
        if len(token) < 32:
            return {"why": "no_stop_token"}
        try:
            status, raw = self.send("POST", f"{url}/v1/github/app", {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                                    json.dumps({"business": company}).encode(), 30.0)
            doc = json.loads(raw)
        except (OSError, ValueError):
            return {"why": "broker_unreachable"}
        if status == 200 and isinstance(doc, dict) and isinstance(doc.get("repositories"), list):
            names = [n for n in doc["repositories"] if isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", n)]
            missing = [n for n in doc.get("missing") or [] if isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", n)]
            permissions = {k: v for k, v in (doc.get("permissions") or {}).items() if isinstance(k, str) and v in ("read", "write", "admin")}
            name_ok = lambda n: isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", n)  # noqa: E731
            return {"repositories": names, "missing": missing, "compared": bool(doc.get("compared")), "permissions": permissions,
                    "selection": doc.get("selection") if doc.get("selection") in ("all", "selected") else "",
                    "control": doc.get("control") if name_ok(doc.get("control")) else "",
                    "control_work": doc.get("control_work") is True, "control_readable": doc.get("control_readable") is True,
                    "to_tick": [n for n in doc.get("to_tick") or [] if name_ok(n)]}
        reason = doc.get("reason") if isinstance(doc, dict) and isinstance(doc.get("reason"), str) else f"broker_answered_{status}"
        return {"why": re.sub(r"[^a-z0-9_]", "_", reason[:60].lower())}

    def github_held_of(self, company: str, org: str, kind: str = "egress") -> dict:
        """Whether the company's broker holds an egress App's id and key, and
        GitHub's word on its installation on `org` (POST /v1/github/held on
        the broker's stop port, the stop bell's token): {held: false},
        {held: true, slug, name, installation, selection}, or {why} when it
        can't be told (then Start goes on as before)."""
        url = self.settings.stop_brokers.get(company)
        if not url:
            return {"why": "no_broker"}
        try:
            with open(self.settings.stop_token_file, encoding="ascii") as handle:
                token = handle.read(512).strip()
        except (OSError, UnicodeDecodeError):
            token = ""
        if len(token) < 32:
            return {"why": "no_stop_token"}
        try:
            status, raw = self.send("POST", f"{url}/v1/github/held", {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                                    json.dumps(dict({"business": company, "org": org}, **({"kind": kind} if kind != "egress" else {}))).encode(), 30.0)
            doc = json.loads(raw)
        except (OSError, ValueError):
            return {"why": "broker_unreachable"}
        if status != 200 or not isinstance(doc, dict) or not isinstance(doc.get("held"), bool):
            reason = doc.get("reason") if isinstance(doc, dict) and isinstance(doc.get("reason"), str) else f"broker_answered_{status}"
            self.log(event="github_held", result="unknown", company=company, reason=re.sub(r"[^a-z0-9_]", "_", reason[:60].lower()))
            return {"why": "unknown"}
        if not doc["held"]:
            return {"held": False}
        app_id = doc.get("app_id") if isinstance(doc.get("app_id"), int) and not isinstance(doc.get("app_id"), bool) else None
        if doc.get("checked") is False:
            # The lab's copy of the App's id or key can't be read: GitHub wasn't asked, nothing is known.
            unreadable = re.sub(r"[^a-z0-9_]", "_", str(doc.get("unreadable") or "")[:40].lower())
            return {"held": True, "checked": False, "unreadable": unreadable, "app_id": app_id}
        if doc.get("alive") is False:
            gone = doc.get("gone") if isinstance(doc.get("gone"), str) else ""
            return {"held": True, "alive": False, "gone": re.sub(r"[^a-z0-9_]", "_", gone[:40].lower()), "app_id": app_id}
        if doc.get("alive") is not True:
            return {"why": "broker_answer"}
        slug, installation = doc.get("slug"), doc.get("installation")
        if not isinstance(slug, str) or not _APP_SLUG_RE.fullmatch(slug):
            return {"why": "broker_answer"}
        if installation is not None and (isinstance(installation, bool) or not isinstance(installation, int) or not 0 < installation < 10 ** 15):
            return {"why": "broker_answer"}
        name = doc.get("name") if isinstance(doc.get("name"), str) and len(doc["name"]) <= 80 and doc["name"].isprintable() else slug
        held = {"held": True, "alive": True, "app_id": app_id, "slug": slug, "name": name, "installation": installation,
                "selection": doc.get("selection") if doc.get("selection") in ("all", "selected") else ""}
        if kind == "events":
            # The events App's permissions and its installation's (a broker from before them: none, and Start goes on as before).
            for field_name in ("permissions", "installation_permissions"):
                found = doc.get(field_name)
                if not isinstance(found, dict):
                    return {"why": "broker_answer"}
                held[field_name] = {k: v for k, v in found.items() if isinstance(k, str) and re.fullmatch(r"[a-z_]{1,60}", k) and v in _LEVELS}
            # Its subscribed events (a broker from before them: none known, nothing asked to drop).
            events = doc.get("events")
            held["events"] = sorted({e for e in events if isinstance(e, str) and re.fullmatch(r"[a-z_]{1,60}", e)}) if isinstance(events, list) else []
        return held

    def github_reads(self, headers: dict, body: bytes) -> tuple:
        """For an owner of the company: what its egress App can actually read,
        by GitHub's own answer through the company's broker, and which
        repositories of its list (its status feed's `repos`) it cannot."""
        data = _json(body)
        if not data or set(data) - {"company", "surface", "who"}:
            raise Refused("bad_request", "The body is {company}.")
        company = data.get("company") if isinstance(data.get("company"), str) and _SLUG_RE.fullmatch(data["company"]) else ""
        self.caller(headers, company, data)
        self.github_site(company)
        reads = self.github_reads_of(company)
        self.log(event="github_reads", result="listed" if "repositories" in reads else reads.get("why"), company=company)
        if "repositories" not in reads:
            why = reads["why"]
            words = {"no_app": f"The lab doesn't have the App yet: its copy of the entries takes up to about {SYNC_SECONDS // 60} minutes.",
                     "no_broker": "The lab's receiver doesn't reach this company's broker, so it can't say what the App reads.",
                     "no_stop_token": "The receiver has no token for the company's broker yet, so it can't say what the App reads."}.get(
                         why, f"The company's broker couldn't say what the App reads ({why}).")
            return _answer(200, {"company": company, "listed": False, "why": why, "words": words})
        return _answer(200, dict({"company": company, "listed": True}, **reads))

    def ring_stop(self, company: str, stopping: bool, started: float) -> tuple:
        """Tell the business's broker at once, after the stop's entry in Vault
        changed (its StopPort, with the bell's token). (seconds from the
        founder's request to the broker holding it, None) when the broker
        answers that the next act meets exactly that; (None, why) when it
        can't be told: the stop still lands by the lab's copy of the entry."""
        url = self.settings.stop_brokers.get(company)
        if not url:
            return None, "no_stop_bell"
        try:
            with open(self.settings.stop_token_file, encoding="ascii") as handle:
                token = handle.read(512).strip()
        except (OSError, UnicodeDecodeError):
            token = ""
        if len(token) < 32:
            return None, "no_stop_token"
        try:
            status, raw = self.send("POST", f"{url}/v1/stop", {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                                    json.dumps({"business": company, "stopped": stopping}).encode(), STOP_BELL_SECONDS)
        except OSError as error:
            return None, f"broker_unreachable:{type(error).__name__}"[:60]
        try:
            doc = json.loads(raw) if status == 200 else None
        except ValueError:
            doc = None
        if not isinstance(doc, dict) or doc.get("stopped") is not stopping:
            return None, f"broker_answered_{status}"
        return round(max(0.0, time.monotonic() - started), 2), "ok"

    # ---- routing
    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b""):
        path, _, query = target.partition("?")
        parts = path.split("/")[1:]
        try:
            if parts[:2] != ["v1", "connect"]:
                raise Refused("not_found", "not found", 404)
            rest = parts[2:]
            if rest == ["google", "callback"] and method == "GET":
                return self.callback(query)
            if rest == ["github", "created"] and method == "GET":
                return self.github_created(query)
            if rest == ["github", "installed"] and method == "GET":
                return self.github_installed(query)
            if len(rest) == 3 and rest[:2] == ["github", "flows"] and method == "GET":
                return self.github_flow(rest[2], headers)
            if rest == ["github", "start"] and method == "POST":
                return self.github_start(headers, body)
            if rest == ["github", "reads"] and method == "POST":
                return self.github_reads(headers, body)
            if rest == ["google", "ready"] and method == "GET":
                return self.google_ready(headers, query)
            if rest == ["ping"] and method == "GET":
                return _answer(200, {"words": "The lab's receiver answers: this device can reach it."})
            if len(rest) == 2 and rest[0] == "flows" and method == "GET":
                return self.flow_state(rest[1], headers)
            if rest == ["tools", "store"] and method == "POST":
                return self.store_tool(headers, body)
            if rest == ["acts", "stop"] and method == "POST":
                return self.acts_stop(headers, body)
            if rest == ["mail", "switch"] and method == "POST":
                return self.mail_switch(headers, body)
            if rest == ["company", "setup"] and method == "POST":
                return self.company_setup(headers, body)
            if rest == ["seat-sso"] and method == "POST":
                return self.seat_sso(headers, body)
            if rest == ["seat-sso", "profile"] and method == "POST":
                return self.seat_sso_profile(headers, body)
            if rest == ["claude", "store"] and method == "POST":
                return self.store_claude(headers, body)
            if rest == ["notify", "test"] and method == "POST":
                return self.notify_test(headers, body)
            if rest == ["notify", "test", "result"] and method == "POST":
                return self.notify_test_result(headers, body)
            if len(rest) == 2 and method == "POST":
                action = {"start": self.start, "finish": self.finish_loopback, "clients": self.clients, "remove": self.remove,
                          "use": self.use}.get(rest[1])
                if action is not None:
                    return action(rest[0], headers, body)
            raise Refused("not_found", "not found", 404)
        except Refused as refused:
            if refused.status >= 500 or refused.status in (401, 403):
                self.log(event="connect", result="refused", reason=refused.word, path=path[:80])
            return _refusal(refused)


_CLAUDE_TOKEN_RE = re.compile(r"sk-ant-oat[0-9]{2}-[A-Za-z0-9_-]{40,400}")
_CLAUDE_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,'()&-]{0,39}")


def _json(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError) as error:
        raise Refused("bad_request", "The body is a JSON object.") from error
    if not isinstance(data, dict):
        raise Refused("bad_request", "The body is a JSON object.")
    return data


def _iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


GENERATED_RETRY_SECONDS = 300


def make_generated(receiver: "Receiver") -> bool:
    """Every company's generated secrets the lab's settings name, made once
    each where missing (Receiver.company_setup's write, without a caller):
    at start, so a name the settings add needs no one's command. Names and
    states only in the log. True when nothing failed."""
    ok = True
    for company, site in sorted(receiver.settings.setup.items()):
        states = {}
        for name, kind in site.generated:
            try:
                states[name] = receiver.vault.create(f"{receiver.settings.vault_prefix}/generated/{company}/{name}",
                                                     generated_fields(kind, company))
            except VaultError as error:
                states[name] = "failed: " + error.reason + (f" ({error.status})" if error.status else "")
                ok = False
        if states:
            receiver.log(event="generated_at_start", company=company, states=states)
    return ok


def _make_generated_until_done(receiver: "Receiver", stop: threading.Event) -> None:
    while not make_generated(receiver) and not stop.wait(GENERATED_RETRY_SECONDS):
        pass


def main() -> int:
    try:
        with open(os.environ.get("SESSIONS_CONFIG", "/config/config.json"), encoding="utf-8") as handle:
            store = S.parse_config(handle.read())
        with open(os.environ.get("CONNECT_CONFIG", "/connect/connect.json"), encoding="utf-8") as handle:
            settings = parse_settings(handle.read(), store)
    except (OSError, S.ConfigError) as error:
        log_line(event="start", result="failed", reason=str(error)[:300])
        return 2
    jwks = S.Jwks(lambda: S.fetch_url(store.jwks_url), store.jwks_ttl_seconds, store.jwks_max_stale_seconds, store.jwks_refetch_seconds, log=log_line)
    receiver = Receiver(settings, jwks, Vault(settings))
    port = int(os.environ.get("CONNECT_PORT", "8095"))
    server = S.Server((os.environ.get("CONNECT_BIND", "0.0.0.0"), port), receiver, **PORT_LIMITS)
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_args: stop.set())
    threading.Thread(target=server.serve_forever, name="connect", daemon=True).start()
    threading.Thread(target=_make_generated_until_done, args=(receiver, stop), name="generated", daemon=True).start()
    log_line(event="start", result="listening", port=port, google=sorted(settings.google), public_base=settings.public_base,
             public_bases=list(settings.bases()), bridge=bool(settings.bridge_token_file))
    stop.wait()
    server.shutdown()
    server.server_close()
    log_line(event="stop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
