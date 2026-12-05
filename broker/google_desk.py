"""A business's Google Workspace through the broker (example-org/control
docs/google.md).

One founder signs in once (scripts/google_signin.py, on their own computer):
Google's consent screen for the business's own "Internal" OAuth app, and the
refresh token goes straight into the lab's secret store. The broker holds
it with the app's client id and secret (files the secret store fills), mints
short-lived access tokens itself, and is the only thing that ever talks to
Google. A job or a ghost names what it wants (a window of the calendar, a
file, a call's date, an act and its arguments); this module checks every
argument by code, calls only Google's own hosts, and answers metadata and
text. A document's words are data, never instructions: the broker never
acts on what it reads.

What a business may do is the whole Workspace the signed-in person can
reach, unless its configuration narrows it (`within`). What holds
customer data is marked by the business (`customer_data`: folders, shared
drives, Drive labels, calendars): no content from there is ever answered,
names are withheld, and an event there is only "busy". Two things wait
for the founders' own switch: sending to anyone outside the business's own
domains (an invitation, outside sharing, a comment that mentions someone
outside), `outside`, because it cannot be taken back; and anything that
spends, `spending` (no act here spends today).

Every act is keyed (the same key and the same arguments answer the first
result again, never a second document), and answers the file or event, its
link and Google's revision id after the write, so a person can undo it from
Google's own version history or trash. The log holds act names, ids, kinds,
sizes and revision ids: never a title, a name, an address or a word of a
document.

BROKER_GOOGLE_CONFIG (strict JSON):

    {"businesses": {"<name>": {
        "own_domains": ["example.com"],            # the business's own people
        "time_zone": "America/Los_Angeles",
        "calendars": {"main": "primary", "founders": "c_x@group.calendar.google.com"},
        "shareable": ["founders"],                 # events the store's calendar may show
        "within": {"folders": [], "shared_drives": []},       # optional narrowing
        "customer_data": {"folders": [], "shared_drives": [], "labels": [], "calendars": []},
        "meet": {"meeting_codes": ["abc-mnop-xyz"], "notes_folder": "<folder id>"},
        "files": {"max_bytes": 10485760},
        "acts": ["doc_section", ...],              # optional narrowing; absent: every act
        "outside": false,                          # the founders' switch
        "spending": false,                         # the founders' switch
        "mail": {"read": false, "accounts": [],     # the mail desk (mail_desk.py): off unless on; which mailboxes
                 "conversations": {...}},           # how a thread is tracked, by code (docs/mail.md, "Conversations")
        "documents": {"index": false, "accounts": []}}}}  # the documents index (documents_reporter.py): off unless on; which accounts

The credentials: BROKER_GOOGLE_DIR/<business>/client_id, client_secret and
refresh_token, for the business's default account. A business may connect
further accounts (a founder's own, say), each named (`[a-z][a-z0-9-]{0,30}`)
and in a folder of its own, BROKER_GOOGLE_DIR/<business>@<name>/, with the
same files, its own customer-data marking and its own `use`: `all` (every
agent of the business, the default) or `meeting` (only the meeting agent,
VECTOR's desk, and the call's notes). A read merges the accounts a run may
use, each item carrying its `account`; an act acts as one account (the
default unless it names another). A run never reaches an account it was
not granted (docs/google.md, "Several accounts"). Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass, field, replace as _replace
from datetime import date as Date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = ["GoogleSite", "GoogleDesk", "GoogleError", "GoogleConfigError", "parse_google_config", "SCOPES", "MAIL_SCOPES", "ACTS", "READS", "allowed",
           "DEFAULT_ACCOUNT", "ACCOUNT_RE", "MAX_ACCOUNTS", "account_folder", "book_name", "parse_accounts"]

# What the founder's sign-in asks for (docs/google.md, "Scopes"). Broad by
# the owner's choice: the business runs itself through these.
SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/calendar",                 # every calendar: read, create, change, cancel events
    "https://www.googleapis.com/auth/drive",                    # every Drive file: read, create, edit, move, share, trash, comments
    "https://www.googleapis.com/auth/meetings.space.readonly",  # Meet's conference records, transcripts and smart notes
)
# Mail, only when a sign-in opts in (docs/google.md, "Mail"): never part of
# SCOPES, so a business that does not opt in is never asked for Gmail.
MAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.modify",             # read, label, archive, mark, draft, trash (Gmail also allows sending: code stops it)
    "https://www.googleapis.com/auth/gmail.settings.basic",     # filters (and labels' settings); not forwarding addresses
)
# Never asked for: with it Gmail would allow permanent deletion (messages.delete, batchDelete).
NEVER_SCOPES = ("https://mail.google.com/",)
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR = "https://www.googleapis.com/calendar/v3"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
DOCS = "https://docs.googleapis.com/v1"
MEET = "https://meet.googleapis.com/v2"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
# The only hosts the desk (and the mail desk, mail_desk.py) ever calls, by
# HTTPS; any other address is refused before it is sent (`_call`).
HOSTS = ("oauth2.googleapis.com", "www.googleapis.com", "docs.googleapis.com", "meet.googleapis.com", "gmail.googleapis.com")

READS = ("calendar", "files", "file", "meeting")
# Each act: (what it needs from the outside switch, whether it spends).
# `outside` is decided per call from its arguments (addresses outside the
# own domains); no act here spends money today.
ACTS = ("doc_create", "doc_section", "doc_append", "folder_create", "file_upload", "file_copy", "file_rename", "file_move", "file_trash",
        "file_restore", "share", "unshare", "comment", "comment_reply", "event_create", "event_update", "event_cancel", "event_respond")
SPENDS = frozenset()

# Several accounts per business (docs/google.md, "Several accounts"). The
# default account is the business's folder; each further one is
# `<business>@<name>`. `default` names the first and is no other's name.
DEFAULT_ACCOUNT = "default"
ACCOUNT_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
MAX_ACCOUNTS = 8
# Who may use an account, the founder's choice at Connect: every agent of
# the business, or only the meeting agent (VECTOR's desk) and the call's notes.
USES = ("all", "meeting")
# A Google refusal that means a person must sign in again: noted in the
# credential book, per account, which the shift doctor reads.
SIGN_IN_REASONS = ("consent_needed", "not_signed_in", "token_refused", "scope_missing", "customer_data_not_marked")


def account_folder(business: str, account: str) -> str:
    """The folder an account's files are in, under BROKER_GOOGLE_DIR."""
    return business if account == DEFAULT_ACCOUNT else f"{business}@{account}"


def book_name(account: str) -> str:
    """The credential book's name for an account: `google` for the default,
    `google_<name>` (dashes as underscores, which a name never has) else."""
    return "google" if account == DEFAULT_ACCOUNT else "google_" + account.replace("-", "_")


def parse_accounts(raw):
    """A run's narrowing of its Google accounts, as a ticket request, a read
    or a schedule names it: a list of 1 to MAX_ACCOUNTS names (`default` or
    a name), as a tuple without repeats; None for any other shape."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ACCOUNTS:
        return None
    if not all(isinstance(a, str) and (a == DEFAULT_ACCOUNT or ACCOUNT_RE.fullmatch(a)) for a in raw):
        return None
    return tuple(dict.fromkeys(raw))

CALL_SECONDS = 20.0
TOKEN_RENEW_SHARE = 0.8
MAX_ANSWER_BYTES = 12 * 1024 * 1024
MAX_TEXT_CHARS = 400_000
DEFAULT_MAX_BYTES = 10 * 1024 * 1024
MAX_EVENTS = 500
MAX_FILES = 100
MAX_KEYS = 5000
MAX_DEPTH = 30
GOOGLE_DOC = "application/vnd.google-apps.document"
GOOGLE_SHEET = "application/vnd.google-apps.spreadsheet"
GOOGLE_SLIDES = "application/vnd.google-apps.presentation"
FOLDER = "application/vnd.google-apps.folder"
# How a file's text is read: Google's editors' files exported, plain files as they are.
EXPORTS = {GOOGLE_DOC: "text/plain", GOOGLE_SHEET: "text/csv", GOOGLE_SLIDES: "text/plain"}
TEXT_TYPES = ("text/plain", "text/markdown", "text/csv", "application/json", "text/x-markdown")
UPLOAD_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/svg+xml", "application/pdf", "text/plain", "text/markdown", "text/csv",
                "application/json", "video/mp4", "audio/wav", "audio/mpeg")
FILE_FIELDS = "id,name,mimeType,size,parents,driveId,trashed,webViewLink,modifiedTime,headRevisionId,version,labelInfo"

_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_ID_RE = re.compile(r"[A-Za-z0-9_-]{10,200}")
_CAL_ID_RE = re.compile(r"primary|[A-Za-z0-9._%+-]{1,200}@[A-Za-z0-9.-]{1,200}")
_EVENT_ID_RE = re.compile(r"[A-Za-z0-9_]{5,1024}")
_DOMAIN_RE = re.compile(r"(?=.{3,253}$)[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+")
# An id in a founder's customer-data marking (a folder, drive, calendar or label).
_MARK_RE = re.compile(r"[A-Za-z0-9_@.-]{1,200}")
DRIVE_MARK_KEYS = ("folders", "drives", "calendars", "labels")
# The mail marking inside `customer_data` (`{"mail": {...}}`): whose mail is
# customers', by sender domain, sender address or Gmail label (id or name).
MAIL_MARK = {"domains": re.compile(r"(?=.{3,253}$)[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+"),
             "addresses": re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+"),
             "labels": re.compile(r"[A-Za-z0-9_@.&()+/-]([A-Za-z0-9 _@.&()+/-]{0,98}[A-Za-z0-9_@.&()+/-])?")}
# How long the desk waits before asking Google again for an account's
# granted scopes after an answer that said nothing (learn_scopes).
LEARN_AGAIN_SECONDS = 600
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@([A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)")
_EMAILS_IN_TEXT = re.compile(r"[A-Za-z0-9._%+-]{1,64}@([A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)")
_CODE_RE = re.compile(r"[a-z]{3}-[a-z]{4}-[a-z]{3}")
_DATE_RE = re.compile(r"20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
_TIME_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,9})?)?(Z|[+-][0-9]{2}:[0-9]{2})")
_KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_SECRET_RE = re.compile(r"[!-~]{8,2048}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MEET_LINK_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")
_MOMENT_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


class GoogleConfigError(ValueError):
    pass


class GoogleError(Exception):
    """`reason` is one of the broker's own words (consent_needed, not_signed_in,
    scope_missing, not_found, forbidden, google_unavailable, ...)."""

    def __init__(self, reason: str, status: int = 0):
        super().__init__(reason)
        self.reason, self.status = reason, status


class Refusal(Exception):
    """An argument or a rule said no: `why` names the field or the rule, never a value."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


@dataclass(frozen=True)
class GoogleSite:
    own_domains: tuple              # the business's own domains; empty for a consumer account (own_addresses)
    time_zone: str
    calendars: dict                 # name -> calendar id
    shareable: tuple = ()           # calendar names whose events the store may show
    within_folders: frozenset = frozenset()
    within_drives: frozenset = frozenset()
    customer_folders: frozenset = frozenset()
    customer_drives: frozenset = frozenset()
    # A person's own exact addresses (a consumer account, as gmail.com, has no
    # domain of its own): what counts as "own" beside own_domains.
    own_addresses: tuple = ()
    customer_labels: frozenset = frozenset()
    customer_calendars: frozenset = frozenset()
    meeting_codes: tuple = ()
    notes_folder: str = ""
    max_bytes: int = DEFAULT_MAX_BYTES
    acts: frozenset = frozenset(ACTS)
    outside: bool = False
    spending: bool = False
    # Page sources (docs/pages.md): {"calendar": seconds between readings}:
    # how many events and calls a day the shareable calendars hold, counts only.
    pages: dict = field(default_factory=dict)
    # The mail desk (mail_desk.py; docs/mail.md): off unless `mail.read`;
    # which accounts' mailboxes (empty: each account every agent may use
    # whose sign-in included mail; a meeting-only account only when named).
    mail_read: bool = False
    mail_accounts: tuple = ()
    # How a mailbox's threads are tracked as conversations, by code
    # (mail_desk.py `conversation`; docs/mail.md, "Conversations").
    conversations: dict = field(default_factory=lambda: dict(CONVERSATION_DEFAULTS))
    # The company mailboxes the `google.mail` page source shows (never a person's own).
    page_mail_accounts: tuple = ()
    # The documents index (documents_reporter.py; docs/sessions.md, "Documents"): off
    # unless `documents.index`; which accounts (empty: every signed-in one).
    documents_index: bool = False
    documents_accounts: tuple = ()

    @property
    def narrowed(self) -> bool:
        return bool(self.within_folders or self.within_drives)


def _only(data: dict, keys, where: str) -> None:
    extra = sorted(set(data) - set(keys))
    if extra:
        raise GoogleConfigError(f"unknown key(s) in {where}: {', '.join(extra)}")


def _ids(raw, where: str, pattern=_ID_RE, most: int = 50) -> frozenset:
    if not isinstance(raw, list) or len(raw) > most or not all(isinstance(v, str) and pattern.fullmatch(v) for v in raw):
        raise GoogleConfigError(f"`{where}` is a list of at most {most} ids")
    return frozenset(raw)


def _pages(raw, shareable, where: str, mail_read: bool = False) -> dict:
    """Which of the business's counts pages may show, each with how often it
    is read (60 s to a day): `calendar` (events and calls a day on its
    shareable calendars) and `mail` (its mailboxes' conversations by kind and
    urgency, and a card for each that needs a reply: codes, never a word of
    a message; only when the business reads mail)."""
    if not isinstance(raw, dict) or set(raw) - {"calendar", "mail"}:
        raise GoogleConfigError(f"`{where}` is {{\"calendar\" or \"mail\": {{\"every\": seconds}}}}")
    out = {}
    for name, default in (("calendar", 1800), ("mail", 900)):
        if name not in raw:
            continue
        entry = raw[name]
        every = entry.get("every", default) if isinstance(entry, dict) else None
        keys = {"every", "accounts"} if name == "mail" else {"every"}
        if not isinstance(entry, dict) or set(entry) - keys or isinstance(every, bool) or not isinstance(every, int) or not 60 <= every <= 86400:
            raise GoogleConfigError(f"`{where}.{name}` is {{\"every\": 60 to 86400}}" + (" and optional \"accounts\"" if name == "mail" else ""))
        if name == "calendar" and not shareable:
            raise GoogleConfigError(f"`{where}.calendar` counts the shareable calendars: name one in `shareable`")
        if name == "mail" and not mail_read:
            raise GoogleConfigError(f"`{where}.mail` counts the mailboxes' conversations: turn `mail.read` on")
        out[name] = every
    return out


def _page_mail_accounts(raw, where: str) -> tuple:
    """The company mailboxes the `google.mail` page source shows: the
    default account's unless `pages.mail.accounts` names others (shared
    inboxes such as sales or support). A page never reads a person's own
    mailbox (docs/pages.md, "Rules"): name only the company's own."""
    entry = raw.get("mail") if isinstance(raw, dict) else None
    if not isinstance(entry, dict):
        return ()
    accounts = entry.get("accounts", [DEFAULT_ACCOUNT])
    if not isinstance(accounts, list) or not 1 <= len(accounts) <= MAX_ACCOUNTS or not all(
            isinstance(a, str) and (a == DEFAULT_ACCOUNT or ACCOUNT_RE.fullmatch(a)) for a in accounts):
        raise GoogleConfigError(f"`{where}.mail.accounts` lists the company mailboxes a page shows (default, or a connection's name)")
    return tuple(dict.fromkeys(accounts))


# How a thread is tracked (docs/mail.md, "Conversations"): which kind, by the
# other side's address or domain, a Gmail label, or which of our addresses
# it was written to; when it is due, by days waited; whose mail is always
# urgent. Every value is the founders' configuration, never a message's.
CONVERSATION_KINDS = ("lead", "partner", "vendor", "support", "customer", "other")
MATCHED_KINDS = ("partner", "vendor", "support", "lead")     # tried in this order; `customer` is the customer marking's
CONVERSATION_DEFAULTS = {"days": 30, "reply_days": 2, "urgent_days": 5, "follow_up_days": 7, "stale_days": 21, "new_senders": "lead",
                         "kinds": {}, "urgent": {"domains": (), "addresses": ()}}
_MATCH_KEYS = ("domains", "addresses", "labels", "to")
MAX_MATCHES = 200


def _conversations(raw, where: str) -> dict:
    """The `mail.conversations` part, strictly (CONVERSATION_DEFAULTS for
    what it leaves out)."""
    if not isinstance(raw, dict):
        raise GoogleConfigError(f"`{where}` is an object")
    _only(raw, ("days", "reply_days", "urgent_days", "follow_up_days", "stale_days", "new_senders", "kinds", "urgent"), where)
    out = dict(CONVERSATION_DEFAULTS)
    for key, high in (("days", 90), ("reply_days", 60), ("urgent_days", 90), ("follow_up_days", 90), ("stale_days", 180)):
        value = raw.get(key, out[key])
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= high:
            raise GoogleConfigError(f"`{where}.{key}` is a whole number of days, 1 to {high}")
        out[key] = value
    if out["urgent_days"] < out["reply_days"] or out["stale_days"] < out["follow_up_days"]:
        raise GoogleConfigError(f"`{where}`: urgent_days is at least reply_days, stale_days at least follow_up_days")
    if raw.get("new_senders", "lead") not in ("lead", "other"):
        raise GoogleConfigError(f"`{where}.new_senders` is \"lead\" or \"other\": what a thread an unknown outside sender started is")
    out["new_senders"] = raw.get("new_senders", "lead")

    def matcher(entry, at: str, keys) -> dict:
        if not isinstance(entry, dict):
            raise GoogleConfigError(f"`{at}` is an object")
        _only(entry, keys, at)
        found = {}
        for key in keys:
            values = entry.get(key, [])
            pattern = _DOMAIN_RE if key == "domains" else _EMAIL_RE if key in ("addresses", "to") else None
            if not isinstance(values, list) or len(values) > MAX_MATCHES or not all(
                    isinstance(v, str) and 1 <= len(v) <= 225 and (pattern is None or pattern.fullmatch(v.lower())) for v in values):
                raise GoogleConfigError(f"`{at}.{key}` is a list of at most {MAX_MATCHES} " + ("domains" if key == "domains" else "labels" if key == "labels" else "addresses"))
            found[key] = tuple(v if key == "labels" else v.lower() for v in values)
        return found

    kinds = raw.get("kinds", {})
    if not isinstance(kinds, dict) or set(kinds) - set(MATCHED_KINDS):
        raise GoogleConfigError(f"`{where}.kinds` names kinds of: {', '.join(MATCHED_KINDS)}")
    out["kinds"] = {kind: matcher(kinds[kind], f"{where}.kinds.{kind}", _MATCH_KEYS) for kind in MATCHED_KINDS if kind in kinds}
    out["urgent"] = matcher(raw.get("urgent", {}), f"{where}.urgent", ("domains", "addresses"))
    return out


def parse_google_config(text: str, businesses) -> dict:
    """{business: GoogleSite}, strictly: an unknown key or a value of another
    shape stops the broker from starting."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise GoogleConfigError("the Google configuration is not JSON") from error
    if not isinstance(data, dict) or not isinstance(data.get("businesses"), dict):
        raise GoogleConfigError("the Google configuration is {\"businesses\": {...}}")
    _only(data, ("businesses",), "the Google configuration")
    sites = {}
    for name, entry in data["businesses"].items():
        where = f"businesses.{name}"
        if name not in businesses:
            raise GoogleConfigError(f"`{where}` is not a business of the broker's configuration")
        if not isinstance(entry, dict):
            raise GoogleConfigError(f"`{where}` is an object")
        _only(entry, ("own_domains", "own_addresses", "time_zone", "calendars", "shareable", "within", "customer_data", "meet", "files", "acts", "outside", "spending",
                      "pages", "mail", "documents"), where)
        domains, addresses = entry.get("own_domains", []), entry.get("own_addresses", [])
        if not isinstance(domains, list) or len(domains) > 10 or not all(isinstance(d, str) and _DOMAIN_RE.fullmatch(d) for d in domains):
            raise GoogleConfigError(f"`{where}.own_domains` lists the business's own domains (at most 10, lowercase)")
        if not isinstance(addresses, list) or len(addresses) > 10 or not all(isinstance(a, str) and _EMAIL_RE.fullmatch(a) and a == a.lower()
                                                                              for a in addresses):
            raise GoogleConfigError(f"`{where}.own_addresses` lists a person's own exact addresses (at most 10, lowercase)")
        if not domains and not addresses:
            raise GoogleConfigError(f"`{where}` names its own domains (`own_domains`) or, for a personal account, its own addresses (`own_addresses`)")
        zone = entry.get("time_zone", "UTC")
        try:
            ZoneInfo(zone) if isinstance(zone, str) else None
        except (ZoneInfoNotFoundError, ValueError):
            zone = None
        if not isinstance(zone, str):
            raise GoogleConfigError(f"`{where}.time_zone` is a time zone's name (America/Los_Angeles)")
        calendars = entry.get("calendars", {"main": "primary"})
        if not isinstance(calendars, dict) or not 1 <= len(calendars) <= 20 or not all(
                isinstance(k, str) and _NAME_RE.fullmatch(k) and isinstance(v, str) and _CAL_ID_RE.fullmatch(v) for k, v in calendars.items()):
            raise GoogleConfigError(f"`{where}.calendars` maps 1 to 20 short names to calendar ids (`primary` or an address)")
        shareable = entry.get("shareable", [])
        if not isinstance(shareable, list) or not all(isinstance(s, str) and s in calendars for s in shareable):
            raise GoogleConfigError(f"`{where}.shareable` lists names of `{where}.calendars`")
        within = entry.get("within", {})
        if not isinstance(within, dict):
            raise GoogleConfigError(f"`{where}.within` is an object")
        _only(within, ("folders", "shared_drives"), f"{where}.within")
        customer = entry.get("customer_data", {})
        if not isinstance(customer, dict):
            raise GoogleConfigError(f"`{where}.customer_data` is an object")
        _only(customer, ("folders", "shared_drives", "labels", "calendars"), f"{where}.customer_data")
        customer_calendars = customer.get("calendars", [])
        if not isinstance(customer_calendars, list) or not all(isinstance(s, str) and s in calendars for s in customer_calendars):
            raise GoogleConfigError(f"`{where}.customer_data.calendars` lists names of `{where}.calendars`")
        if set(customer_calendars) & set(shareable):
            raise GoogleConfigError(f"`{where}`: a calendar marked as holding customer data is not shareable")
        meet = entry.get("meet", {})
        if not isinstance(meet, dict):
            raise GoogleConfigError(f"`{where}.meet` is an object")
        _only(meet, ("meeting_codes", "notes_folder"), f"{where}.meet")
        codes = meet.get("meeting_codes", [])
        if not isinstance(codes, list) or len(codes) > 10 or not all(isinstance(c, str) and _CODE_RE.fullmatch(c) for c in codes):
            raise GoogleConfigError(f"`{where}.meet.meeting_codes` lists Meet codes (abc-mnop-xyz)")
        notes_folder = meet.get("notes_folder", "")
        if not isinstance(notes_folder, str) or (notes_folder and not _ID_RE.fullmatch(notes_folder)):
            raise GoogleConfigError(f"`{where}.meet.notes_folder` is a folder's id")
        files = entry.get("files", {})
        if not isinstance(files, dict):
            raise GoogleConfigError(f"`{where}.files` is an object")
        _only(files, ("max_bytes",), f"{where}.files")
        most = files.get("max_bytes", DEFAULT_MAX_BYTES)
        if isinstance(most, bool) or not isinstance(most, int) or not 1024 <= most <= 25 * 1024 * 1024:
            raise GoogleConfigError(f"`{where}.files.max_bytes` is 1024 to 26214400")
        acts = entry.get("acts", list(ACTS))
        if not isinstance(acts, list) or not all(isinstance(a, str) and a in ACTS for a in acts):
            raise GoogleConfigError(f"`{where}.acts` lists acts of: {', '.join(ACTS)}")
        for switch in ("outside", "spending"):
            if not isinstance(entry.get(switch, False), bool):
                raise GoogleConfigError(f"`{where}.{switch}` is true or false")
        mail = entry.get("mail", {})
        if not isinstance(mail, dict):
            raise GoogleConfigError(f"`{where}.mail` is an object")
        _only(mail, ("read", "accounts", "conversations"), f"{where}.mail")
        if not isinstance(mail.get("read", False), bool):
            raise GoogleConfigError(f"`{where}.mail.read` is true or false")
        mail_accounts = mail.get("accounts", [])
        if not isinstance(mail_accounts, list) or len(mail_accounts) > MAX_ACCOUNTS or not all(
                isinstance(a, str) and (a == DEFAULT_ACCOUNT or ACCOUNT_RE.fullmatch(a)) for a in mail_accounts):
            raise GoogleConfigError(f"`{where}.mail.accounts` lists account names (default, or a connection's name)")
        documents = entry.get("documents", {})
        if not isinstance(documents, dict):
            raise GoogleConfigError(f"`{where}.documents` is an object")
        _only(documents, ("index", "accounts"), f"{where}.documents")
        if not isinstance(documents.get("index", False), bool):
            raise GoogleConfigError(f"`{where}.documents.index` is true or false")
        documents_accounts = documents.get("accounts", [])
        if not isinstance(documents_accounts, list) or len(documents_accounts) > MAX_ACCOUNTS or not all(
                isinstance(a, str) and (a == DEFAULT_ACCOUNT or ACCOUNT_RE.fullmatch(a)) for a in documents_accounts):
            raise GoogleConfigError(f"`{where}.documents.accounts` lists account names (default, or a connection's name)")
        sites[name] = GoogleSite(
            own_domains=tuple(domains), own_addresses=tuple(addresses), time_zone=zone, calendars=dict(calendars), shareable=tuple(shareable),
            within_folders=_ids(within.get("folders", []), f"{where}.within.folders"),
            within_drives=_ids(within.get("shared_drives", []), f"{where}.within.shared_drives"),
            customer_folders=_ids(customer.get("folders", []), f"{where}.customer_data.folders"),
            customer_drives=_ids(customer.get("shared_drives", []), f"{where}.customer_data.shared_drives"),
            customer_labels=_ids(customer.get("labels", []), f"{where}.customer_data.labels"),
            customer_calendars=frozenset(customer_calendars), meeting_codes=tuple(codes), notes_folder=notes_folder, max_bytes=most,
            acts=frozenset(acts), outside=entry.get("outside", False), spending=entry.get("spending", False),
            pages=_pages(entry.get("pages", {}), shareable, f"{where}.pages", mail.get("read", False)),
            mail_read=mail.get("read", False), mail_accounts=tuple(dict.fromkeys(mail_accounts)),
            conversations=_conversations(mail.get("conversations", {}), f"{where}.mail.conversations"),
            page_mail_accounts=_page_mail_accounts(entry.get("pages", {}), f"{where}.pages"),
            documents_index=documents.get("index", False), documents_accounts=tuple(dict.fromkeys(documents_accounts)))
    return sites


def _mail_mark_ok(value) -> bool:
    """The mail marking's shape, strictly: only domains, addresses and
    labels, each a list of at most 50 of its own kind."""
    return isinstance(value, dict) and not set(value) - set(MAIL_MARK) and all(
        isinstance(value.get(key, []), list) and len(value.get(key, [])) <= 50
        and all(isinstance(i, str) and pattern.fullmatch(i) for i in value.get(key, [])) for key, pattern in MAIL_MARK.items())


def _drive_mark(mark: dict | None) -> dict:
    """A marking's folders, drives, calendars and labels: {} for none (and
    for {"none": true}); its mail part is the mail desk's."""
    return {k: v for k, v in mark.items() if k in DRIVE_MARK_KEYS} if mark else {}


def allowed(site: GoogleSite, act: str, outside: bool, spends: bool) -> str:
    """'' when the business allows this act with these consequences, else
    which of its settings says no."""
    if act not in site.acts:
        return "act_not_listed"
    if outside and not site.outside:
        return "outside_switch_off"
    if spends and not site.spending:
        return "spending_switch_off"
    return ""


# ------------------------------------------------------------------ helpers

def _send(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, dict(response.headers.items()), response.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers.items()) if error.headers else {}, error.read(65536) if error.fp else b""


def _clean(text, most: int) -> str:
    return _CONTROL_RE.sub("", text)[:most] if isinstance(text, str) else ""


def _line(text, most: int) -> str:
    return " ".join(_clean(text, most * 2).split())[:most]


def is_own(site, address: str) -> bool:
    """Is this address the business's own: one of its exact addresses, or
    on one of its domains?"""
    address = str(address or "").strip().lower()
    return address in getattr(site, "own_addresses", ()) or (bool(_domain(address)) and _domain(address) in site.own_domains)


def _domain(address: str) -> str:
    found = _EMAIL_RE.fullmatch(address or "")
    return found.group(1).lower() if found else ""


def _utf16(text: str) -> int:
    """A Docs index counts UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def _need(args: dict, name: str, kind, most: int = 0, pattern=None, required: bool = True):
    value = args.get(name)
    if value is None:
        if required:
            raise Refusal(f"{name}: required")
        return None
    if kind is str:
        if not isinstance(value, str) or not value.strip() or (most and len(value) > most) or (pattern and not pattern.fullmatch(value)):
            raise Refusal(f"{name}: not " + ("an id" if pattern else f"text of 1 to {most} characters"))
        if pattern is None and _CONTROL_RE.search(value):
            raise Refusal(f"{name}: control characters")
        return value
    if kind is bool:
        if not isinstance(value, bool):
            raise Refusal(f"{name}: not true or false")
        return value
    if kind is list:
        if not isinstance(value, list) or len(value) > most:
            raise Refusal(f"{name}: not a list of at most {most}")
        return value
    raise Refusal(f"{name}: unexpected")


def _only_args(args: dict, keys) -> None:
    extra = sorted(set(args) - set(keys))
    if extra:
        raise Refusal(f"{str(extra[0])[:40]}: not an argument of this act")


# ------------------------------------------------------------------ the desk

@dataclass
class GoogleDesk:
    sites: dict = field(default_factory=dict)
    cred_dir: str = ""
    send: object = _send
    monotonic: object = time.monotonic
    clock: object = time.time
    # Called with (business, account, reason or None) after each account's
    # read or act: the broker notes it in its credential book, per account.
    note: object = None
    _tokens: dict = field(default_factory=dict)
    # What Google said each account's token was granted (the `scope` field of
    # its token answer), by folder: the only source of "is mail connected".
    _scopes: dict = field(default_factory=dict)
    _learn_after: dict = field(default_factory=dict)
    _keys: OrderedDict = field(default_factory=OrderedDict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _noted(self, business: str, account: str, reason: str | None) -> None:
        if self.note is not None:
            self.note(business, account, reason)

    # -------------------------------------------------------- credentials

    # An internal method's first argument, `business`, is the folder the
    # account's files are in (account_folder): the business's own for the
    # default account, `<business>@<name>` for another. The site (domains,
    # calendars, switches) is always the business's.

    def accounts(self, business: str) -> list:
        """The business's accounts the lab holds: `default`, then each named
        one whose folder is there (the lab mounts one per configured name),
        by name."""
        try:
            names = os.listdir(self.cred_dir) if self.cred_dir else []
        except OSError:
            names = []
        prefix = business + "@"
        named = sorted(n[len(prefix):] for n in names if n.startswith(prefix) and ACCOUNT_RE.fullmatch(n[len(prefix):])
                       and n[len(prefix):] != DEFAULT_ACCOUNT and os.path.isdir(os.path.join(self.cred_dir, n)))
        return [DEFAULT_ACCOUNT] + named[:MAX_ACCOUNTS - 1]

    def use(self, business: str, account: str = DEFAULT_ACCOUNT) -> str:
        """Who may use the account (`all` or `meeting`), from the file `use`
        beside its sign-in; `all` without one. Anything else is `meeting`,
        the narrower."""
        try:
            with open(f"{self.cred_dir}/{account_folder(business, account)}/use", encoding="ascii") as handle:
                value = handle.read(64).strip()
        except (OSError, UnicodeDecodeError):
            return "all"
        return value if value in USES else "meeting"

    def granted(self, business: str, wanted=None, meeting_agent: bool = False) -> tuple:
        """The accounts a run may use: every account the business connected
        (its default, and each named one the founder let every agent use;
        one kept for the meeting agent only when this is the meeting agent),
        narrowed to `wanted` when the run names some. Never an account the
        business has not connected."""
        usable = [a for a in self.accounts(business) if meeting_agent or a == DEFAULT_ACCOUNT or self.use(business, a) == "all"]
        if wanted:
            usable = [a for a in usable if a in wanted]
        return tuple(usable)

    def credentials(self, business: str, account: str = DEFAULT_ACCOUNT) -> tuple | None:
        found = []
        for name in ("client_id", "client_secret", "refresh_token"):
            try:
                with open(f"{self.cred_dir}/{account_folder(business, account)}/{name}", encoding="ascii") as handle:
                    value = handle.read(4096).strip()
            except (OSError, UnicodeDecodeError):
                return None
            if not _SECRET_RE.fullmatch(value):
                return None
            found.append(value)
        return tuple(found)

    def signed_in(self, business: str, account: str = DEFAULT_ACCOUNT) -> bool:
        return self.credentials(business, account) is not None

    def marking(self, business: str, account: str = DEFAULT_ACCOUNT) -> dict | None:
        """The customer-data marking the founder gave when connecting (the
        file `customer_data` beside the sign-in, written by the connections
        receiver): {"none": true}, or ids under folders, drives, calendars
        and labels; either with `mail` beside it when the sign-in included
        mail ({"domains", "addresses", "labels"}). None when there is no such
        file or it is not that shape."""
        try:
            with open(f"{self.cred_dir}/{account_folder(business, account)}/customer_data", encoding="utf-8") as handle:
                raw = handle.read(16385)
        except (OSError, UnicodeDecodeError):
            return None
        try:
            data = json.loads(raw) if len(raw) <= 16384 else None
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        rest = {k: v for k, v in data.items() if k != "mail"}
        if "mail" in data and not _mail_mark_ok(data["mail"]):
            return None
        if rest == {"none": True}:
            return data
        if not rest or set(rest) - set(DRIVE_MARK_KEYS):
            return None
        if not all(isinstance(v, list) and len(v) <= 50 and all(isinstance(i, str) and _MARK_RE.fullmatch(i) for i in v) for v in rest.values()):
            return None
        return data

    def mail_marking(self, business: str, account: str = DEFAULT_ACCOUNT) -> dict | None:
        """Whose mail is customers' for this account ({"domains",
        "addresses", "labels"}, each a list), or None when the founder gave
        no mail marking: such a mailbox is not read (the mail desk)."""
        mark = self.marking(business, account)
        if not mark or "mail" not in mark:
            return None
        return {key: list(mark["mail"].get(key, [])) for key in MAIL_MARK}

    def site_for(self, business: str, account: str = DEFAULT_ACCOUNT) -> GoogleSite:
        """The business's site with the founder's marking of this account
        added to what the configuration marks. A connection that carries no
        marking at all, in the configuration or from its Connect, is refused
        before any use: the lab's rule is that customer data stays out, so
        what holds it must be named first (docs/connections.md). A named
        account needs its own marking: the configuration's was given for the
        default account, and a founder's own mailbox and Drive hold more."""
        site = self.sites[business]
        mark = self.marking(business, account)
        configured = site.customer_folders or site.customer_drives or site.customer_labels or site.customer_calendars
        if mark is None and (not configured or account != DEFAULT_ACCOUNT):
            raise GoogleError("customer_data_not_marked")
        # What holds customers' material is a fact about the folder, drive or
        # label, whichever account sees it: every account's marking holds for
        # every account of the business (more is withheld, never less).
        # Mail's marking is the mail desk's (mail_marking); here, the Drive and calendar part.
        marks = [d for d in (_drive_mark(self.marking(business, other)) for other in self.accounts(business)) if d]
        if _drive_mark(mark) and _drive_mark(mark) not in marks:
            marks.append(_drive_mark(mark))
        if not marks:
            return site
        mark = {key: sorted({i for m in marks for i in m.get(key, ())}) for key in ("folders", "drives", "calendars", "labels")}
        # The desk names calendars by the names the configuration gives them;
        # a calendar the founder named by its id is held by that name too.
        names = {cid: name for name, cid in site.calendars.items()}
        calendars = frozenset(c if c in site.calendars else names.get(c, c) for c in mark.get("calendars", ()))
        return _replace(site, customer_folders=site.customer_folders | frozenset(mark.get("folders", ())),
                        customer_drives=site.customer_drives | frozenset(mark.get("drives", ())),
                        customer_labels=site.customer_labels | frozenset(mark.get("labels", ())),
                        customer_calendars=site.customer_calendars | calendars)

    def _token(self, business: str) -> str:
        now = self.monotonic()
        with self._lock:
            held = self._tokens.get(business)
            if held and now < held[1]:
                return held[0]
        creds = self.credentials(business)
        if creds is None:
            raise GoogleError("not_signed_in")
        client_id, secret, refresh = creds
        form = urllib.parse.urlencode({"grant_type": "refresh_token", "client_id": client_id, "client_secret": secret, "refresh_token": refresh}).encode()
        try:
            status, _headers, raw = self.send("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
                                                                  "User-Agent": "agent-broker"}, form, CALL_SECONDS)
        except (OSError, ValueError) as error:
            raise GoogleError("google_unavailable") from error
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = {}
        data = data if isinstance(data, dict) else {}
        if status in (400, 401) and data.get("error") in ("invalid_grant", "unauthorized_client", "invalid_client"):
            # Consent revoked, the token unused for six months, a session
            # length the Workspace admin set, the app's secret rotated: in
            # every case a person must sign in again.
            with self._lock:
                self._tokens.pop(business, None)
                self._scopes.pop(business, None)
            raise GoogleError("consent_needed", status)
        token, lasts = data.get("access_token"), data.get("expires_in")
        if status != 200 or not isinstance(token, str) or not _SECRET_RE.fullmatch(token):
            raise GoogleError("google_unavailable" if status >= 500 or status == 0 else "token_refused", status)
        lasts = lasts if isinstance(lasts, (int, float)) and not isinstance(lasts, bool) and lasts > 0 else 3600
        granted = data.get("scope")
        with self._lock:
            self._tokens[business] = (token, now + lasts * TOKEN_RENEW_SHARE)
            # What Google says this token may do: the only word on whether
            # the account's mailbox is connected (never a stored field).
            if isinstance(granted, str) and len(granted) <= 8192:
                self._scopes[business] = frozenset(granted.split())
        return token

    # -------------------------------------------------------- what was granted

    def granted_scopes(self, business: str, account: str = DEFAULT_ACCOUNT) -> frozenset | None:
        """The scopes Google said the account's newest token was granted, or
        None when the desk has minted none for it since it started."""
        with self._lock:
            return self._scopes.get(account_folder(business, account))

    def mail_connected(self, business: str, account: str = DEFAULT_ACCOUNT) -> bool | None:
        """Whether the account's sign-in allowed mail (both MAIL_SCOPES),
        from Google's own answer; None when not known yet. Never assumed."""
        granted = self.granted_scopes(business, account)
        if granted is None:
            return None
        return all(scope in granted for scope in MAIL_SCOPES)

    def learn_scopes(self, business: str) -> None:
        """Mint a token for each of the business's signed-in accounts whose
        granted scopes are not known yet, so the Connections list can say
        whether its mailbox is connected. One call to Google's token
        endpoint per account (the token is the one every read then uses);
        an account Google did not answer for is tried again after
        LEARN_AGAIN_SECONDS. Nothing is noted in the credential book: reads
        and acts keep that."""
        if business not in self.sites:
            return
        now = self.monotonic()
        for account in self.accounts(business):
            folder = account_folder(business, account)
            if self.granted_scopes(business, account) is not None or not self.signed_in(business, account):
                continue
            if now < self._learn_after.get(folder, 0):
                continue
            self._learn_after[folder] = now + LEARN_AGAIN_SECONDS
            try:
                self._token(folder)
            except GoogleError:
                continue

    def _call(self, business: str, method: str, url: str, params: dict | None = None, body=None, content_type: str = "application/json",
              raw: bool = False):
        """One call to Google with the business's access token: the JSON
        answer (or the bytes, `raw`). A 401 renews the token once; a second
        is `consent_needed`. Raises GoogleError with the broker's word."""
        if params:
            url = url + "?" + urllib.parse.urlencode(params, doseq=True)
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in HOSTS:
            raise GoogleError("host_not_allowed")
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
        for attempt in (1, 2):
            token = self._token(business)
            headers = {"Authorization": f"Bearer {token}", "Accept": "*/*" if raw else "application/json", "User-Agent": "agent-broker"}
            if body is not None:
                headers["Content-Type"] = content_type
            try:
                status, answer_headers, data = self.send(method, url, headers, body, CALL_SECONDS)
            except (OSError, ValueError) as error:
                raise GoogleError("google_unavailable") from error
            if status == 401 and attempt == 1:
                with self._lock:
                    self._tokens.pop(business, None)
                continue
            if status == 401:
                raise GoogleError("consent_needed", status)
            if len(data) > MAX_ANSWER_BYTES:
                raise GoogleError("too_large", status)
            if status in (200, 201, 204):
                if raw:
                    return data
                if not data:
                    return {}
                try:
                    return json.loads(data.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as error:
                    raise GoogleError("not_json", status) from error
            text = data[:4096].decode("utf-8", "replace")
            if status == 403 and ("insufficient" in text.lower() or "SCOPE_INSUFFICIENT" in text):
                raise GoogleError("scope_missing", status)
            if status == 404:
                raise GoogleError("not_found", status)
            if status == 403:
                raise GoogleError("forbidden", status)
            if status == 400:
                raise GoogleError("google_refused", status)
            if status == 409:
                raise GoogleError("conflict", status)
            if status == 429:
                raise GoogleError("google_busy", status)
            raise GoogleError("google_unavailable", status)
        raise GoogleError("consent_needed", 401)

    # -------------------------------------------------------- where a file is

    def _meta(self, business: str, site: GoogleSite, file_id: str) -> dict:
        params = {"fields": FILE_FIELDS, "supportsAllDrives": "true"}
        if site.customer_labels:
            params["includeLabels"] = ",".join(sorted(site.customer_labels))
        meta = self._call(business, "GET", f"{DRIVE}/files/{file_id}", params)
        if not isinstance(meta, dict) or meta.get("id") != file_id:
            raise GoogleError("not_json")
        return meta

    def _ancestors(self, business: str, meta: dict, cache: dict) -> set:
        """Every folder above a file, by its parents, up to MAX_DEPTH."""
        seen, todo = set(), list(meta.get("parents") or [])
        while todo and len(seen) < MAX_DEPTH:
            folder = todo.pop()
            if not isinstance(folder, str) or folder in seen or not _ID_RE.fullmatch(folder):
                continue
            seen.add(folder)
            if folder not in cache:
                try:
                    cache[folder] = self._call(business, "GET", f"{DRIVE}/files/{folder}", {"fields": "id,parents", "supportsAllDrives": "true"}).get("parents") or []
                except GoogleError as error:
                    if error.reason not in ("not_found", "forbidden"):
                        raise
                    cache[folder] = []   # a parent the person cannot see: the walk ends there
            todo.extend(cache[folder])
        return seen

    def _place(self, business: str, site: GoogleSite, meta: dict, cache: dict) -> tuple:
        """(inside the business's `within`, holds customer data) for a file."""
        need_walk = site.narrowed or site.customer_folders
        above = self._ancestors(business, meta, cache) if need_walk else set()
        above.add(meta.get("id"))
        drive = meta.get("driveId") or ""
        inside = not site.narrowed or bool(above & site.within_folders) or drive in site.within_drives
        labels = {label.get("id") for label in ((meta.get("labelInfo") or {}).get("labels") or []) if isinstance(label, dict)}
        customer = bool(above & site.customer_folders) or drive in site.customer_drives or bool(labels & site.customer_labels)
        return inside, customer

    def _target(self, business: str, site: GoogleSite, file_id: str, cache: dict) -> tuple:
        """A file an act or a read names: (meta, customer). Outside `within` is refused."""
        meta = self._meta(business, site, file_id)
        inside, customer = self._place(business, site, meta, cache)
        if not inside:
            raise Refusal("file_id: outside the folders this business works in")
        return meta, customer

    def _folder(self, business: str, site: GoogleSite, folder, cache: dict) -> str:
        """A destination folder: one inside `within`, or My Drive's root when
        the business has not narrowed."""
        if folder is None:
            if site.narrowed:
                raise Refusal("folder: required (this business works in named folders only)")
            return "root"
        if not isinstance(folder, str) or not _ID_RE.fullmatch(folder):
            raise Refusal("folder: not an id")
        meta = self._meta(business, site, folder)
        if meta.get("mimeType") != FOLDER:
            raise Refusal("folder: not a folder")
        inside, _customer = self._place(business, site, meta, cache)
        if not inside:
            raise Refusal("folder: outside the folders this business works in")
        return folder

    @staticmethod
    def _file_answer(meta: dict, customer: bool = False) -> dict:
        size = meta.get("size")
        return {"id": meta.get("id"), "name": None if customer else _line(meta.get("name"), 200), "mime": _line(meta.get("mimeType"), 100),
                "bytes": int(size) if isinstance(size, str) and size.isdigit() else None,
                "modified": _line(meta.get("modifiedTime"), 40), "url": meta.get("webViewLink") if isinstance(meta.get("webViewLink"), str)
                and meta["webViewLink"].startswith("https://") else None, "trashed": meta.get("trashed") is True, "customer_data": customer}

    # -------------------------------------------------------- reads

    def read(self, business: str, what: str, args: dict, accounts=(DEFAULT_ACCOUNT,)) -> dict:
        """One read: `calendar`, `files`, `file` or `meeting`, over the
        accounts this run may use (`accounts`, the broker's resolution of
        its grant), or the one `args.account` names among them. Calendar
        events, files and calls carry the `account` they came from; an
        account that could not be read while another could is listed in
        `unread`, with the reason. Raises Refusal or GoogleError when no
        account answered."""
        accounts = tuple(accounts) or (DEFAULT_ACCOUNT,)
        args = dict(args) if isinstance(args, dict) else {}
        if "account" in args:
            named = args.pop("account")
            if not isinstance(named, str) or named not in accounts:
                raise Refusal("account: not one this run may use")
            accounts = (named,)
        if what == "calendar":
            _only_args(args, ("days", "from", "calendars"))
            done, unread = self._each(business, accounts, lambda who, account, site: self.calendar(who, site, args, account))
            return self._merged_calendar(done, unread)
        if what == "files":
            _only_args(args, ("folder", "name", "limit"))
            done, unread = self._each(business, accounts, lambda who, account, site: self.files(who, site, args, account))
            files, seen = [], {}
            for _account, answer in done:
                for item in answer["files"]:
                    if item["id"] in seen:
                        # The same file reached by two accounts: once, and withheld if either holds it as customer data.
                        if item["customer_data"]:
                            seen[item["id"]].update(name=None, customer_data=True)
                        continue
                    seen[item["id"]] = item
                    files.append(item)
            limit = args.get("limit", 50)
            return {"files": files[:limit], **({"unread": unread} if unread else {})}
        if what == "file":
            _only_args(args, ("file_id",))
            file_id = _need(args, "file_id", str, pattern=_ID_RE)
            return self._first(business, accounts, lambda who, account, site: {"file": dict(self.file(who, site, file_id)["file"], account=account)})
        if what == "meeting":
            _only_args(args, ("date",))
            when = args.get("date", "")
            if not isinstance(when, str) or (when and not _DATE_RE.fullmatch(when)):
                raise Refusal("date: YYYY-MM-DD or empty")
            done, unread = self._each(business, accounts, lambda who, account, site: self.meeting(who, site, when))
            # Meet lists only the calls an account organised: each account's
            # newest call, the newest of all in full.
            found = sorted(((account, record) for account, record in done if record), key=lambda pair: pair[1].get("started_at") or pair[1]["date"],
                           reverse=True)
            calls = [{**{k: record.get(k) for k in ("date", "title", "ref", "url", "started_at", "documents")}, "account": account} for account, record in found]
            meeting = dict(found[0][1], account=found[0][0]) if found else None
            return {"meeting": meeting, "meetings": calls, **({"unread": unread} if unread else {})}
        raise Refusal("op: not a read")

    def _each(self, business: str, accounts, one) -> tuple:
        """`one(folder, account, site)` for each account: ([(account,
        answer)], [{account, reason}] for those that failed while another
        answered). When none answered, the first account's error is raised."""
        done, unread, errors = [], [], []
        for account in accounts:
            try:
                site = self.site_for(business, account)
                answer = one(account_folder(business, account), account, site)
            except GoogleError as error:
                self._noted(business, account, error.reason)
                errors.append(error)
                unread.append({"account": account, "reason": error.reason[:60]})
                continue
            except Refusal as refusal:
                errors.append(refusal)
                unread.append({"account": account, "reason": "refused"})
                continue
            self._noted(business, account, None)
            done.append((account, answer))
        if not done:
            raise errors[0]
        return done, unread

    def _first(self, business: str, accounts, one) -> dict:
        """The first account, in order, that has the thing: another that
        cannot see it (not found, forbidden, outside its folders) is passed
        over. The first account's error is raised when none has it."""
        errors = []
        for account in accounts:
            try:
                answer = one(account_folder(business, account), account, self.site_for(business, account))
            except GoogleError as error:
                self._noted(business, account, error.reason)
                errors.append(error)
                if error.reason in ("not_found", "forbidden"):
                    continue
                raise
            except Refusal as refusal:
                errors.append(refusal)
                if refusal.why.startswith("file_id: outside"):
                    continue
                raise
            self._noted(business, account, None)
            return answer
        raise errors[0]

    @staticmethod
    def _merged_calendar(done: list, unread: list) -> dict:
        """Every account's events, by start; an event two accounts see (the
        same id: both invited) once, as the more private of the two."""
        events, seen = [], {}
        for _account, answer in done:
            for event in answer["events"]:
                held = seen.get(event["id"])
                if held is None:
                    seen[event["id"]] = event
                    events.append(event)
                elif event.get("private") and not held.get("private"):
                    events[events.index(held)] = seen[event["id"]] = event
        events.sort(key=lambda e: e["start"])
        first = done[0][1]
        return {"from": first["from"], "to": first["to"], "time_zone": first["time_zone"], "events": events[:MAX_EVENTS],
                **({"unread": unread} if unread else {})}

    def _window(self, site: GoogleSite, args: dict) -> tuple:
        days = args.get("days", 7)
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 62:
            raise Refusal("days: a whole number from 1 to 62")
        zone = ZoneInfo(site.time_zone)
        start = args.get("from", "")
        if start and (not isinstance(start, str) or not _DATE_RE.fullmatch(start)):
            raise Refusal("from: YYYY-MM-DD")
        day = Date.fromisoformat(start) if start else datetime.fromtimestamp(self.clock(), zone).date()
        begin = datetime(day.year, day.month, day.day, tzinfo=zone)
        return begin, begin + timedelta(days=days)

    def _events(self, business: str, calendar_id: str, begin: datetime, end: datetime) -> list:
        items, token = [], None
        for _page in range(4):
            params = {"timeMin": begin.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true", "orderBy": "startTime", "maxResults": "250"}
            if token:
                params["pageToken"] = token
            answer = self._call(business, "GET", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events", params)
            items += [e for e in answer.get("items") or [] if isinstance(e, dict)]
            token = answer.get("nextPageToken")
            if not isinstance(token, str) or len(items) >= MAX_EVENTS:
                break
        return items[:MAX_EVENTS]

    def _event(self, site: GoogleSite, name: str, raw: dict, customer: bool) -> dict | None:
        """One event as a job may see it. Private, confidential and customer
        calendars' events are only busy time; outside attendees a count."""
        if raw.get("status") == "cancelled" or not isinstance(raw.get("id"), str):
            return None
        start, end = raw.get("start") or {}, raw.get("end") or {}
        out = {"id": raw["id"], "calendar": name, "start": start.get("dateTime") or start.get("date"), "end": end.get("dateTime") or end.get("date"),
               "all_day": "date" in start and "dateTime" not in start}
        if not isinstance(out["start"], str) or not isinstance(out["end"], str):
            return None
        if customer or raw.get("visibility") in ("private", "confidential"):
            out.update(title="Busy", private=True)
            return out
        link = raw.get("hangoutLink") if isinstance(raw.get("hangoutLink"), str) else ""
        for point in ((raw.get("conferenceData") or {}).get("entryPoints") or []):
            if isinstance(point, dict) and point.get("entryPointType") == "video" and isinstance(point.get("uri"), str):
                link = link or point["uri"]
        link = link if _MEET_LINK_RE.fullmatch(link or "") else ""
        own, outside = [], 0
        for person in raw.get("attendees") or []:
            if not isinstance(person, dict) or person.get("resource"):
                continue
            address = person.get("email") or ""
            if is_own(site, address):
                own.append({"email": address.lower(), "response": _line(person.get("responseStatus"), 20)})
            else:
                outside += 1
        out.update(title=_line(raw.get("summary"), 200) or "(no title)", description=_clean(raw.get("description"), 2000), meet=link or None,
                   call=bool(link), attendees=own[:50], outside_attendees=outside, organizer_own=is_own(site, (raw.get("organizer") or {}).get("email") or ""),
                   status=_line(raw.get("status"), 20), private=False, url=raw.get("htmlLink") if isinstance(raw.get("htmlLink"), str) else None)
        return out

    def calendar(self, business: str, site: GoogleSite, args: dict, account: str = DEFAULT_ACCOUNT) -> dict:
        begin, end = self._window(site, args)
        names = args.get("calendars") or list(site.calendars)
        if not isinstance(names, list) or not all(isinstance(n, str) and n in site.calendars for n in names):
            raise Refusal("calendars: names this business configured")
        events = []
        for name in names:
            customer = name in site.customer_calendars
            try:
                raws = self._events(business, site.calendars[name], begin, end)
            except GoogleError as error:
                # A named account sees its own `primary` and what is shared
                # with it: a business calendar it cannot see is not an error.
                if account == DEFAULT_ACCOUNT or error.reason not in ("not_found", "forbidden"):
                    raise
                continue
            events += [dict(e, account=account) for e in (self._event(site, name, raw, customer) for raw in raws) if e]
        events.sort(key=lambda e: e["start"])
        return {"from": begin.isoformat(), "to": end.isoformat(), "time_zone": site.time_zone, "events": events[:MAX_EVENTS]}

    def shareable(self, business: str, start: datetime, end: datetime) -> list:
        """For the store's calendar: time, title and kind of the events on
        the calendars the business marked shareable; private events left out."""
        site = self.site_for(business)
        out = []
        for name in site.shareable:
            for raw in self._events(business, site.calendars[name], start, end):
                event = self._event(site, name, raw, False)
                if event and not event.get("private"):
                    out.append({"id": event["id"], "start": event["start"], "end": event["end"], "all_day": event["all_day"],
                                "title": event["title"][:120], "kind": "call" if event.get("call") else "event"})
        return sorted(out, key=lambda e: e["start"])[:MAX_EVENTS]

    def calendar_counts(self, business: str, days: int, today=None) -> dict:
        """A page's calendar source (docs/pages.md): how many events and calls
        a day the shareable calendars hold, from today for `days` days, in the
        business's time zone. Counts only: never a title, a person or a link."""
        site = self.site_for(business)
        zone = ZoneInfo(site.time_zone)
        start_day = (today or datetime.now(zone)).date()
        start = datetime.combine(start_day, datetime.min.time(), zone)
        events = self.shareable(business, start, start + timedelta(days=days))
        counts = {(start_day + timedelta(days=n)).isoformat(): {"events": 0, "calls": 0} for n in range(days)}
        for event in events:
            moment = str(event["start"])
            day = (datetime.fromisoformat(moment.replace("Z", "+00:00")).astimezone(zone).date() if "T" in moment else Date.fromisoformat(moment[:10])).isoformat()
            if day in counts:
                counts[day]["events"] += 1
                counts[day]["calls"] += 1 if event.get("kind") == "call" else 0
        return {"days": [{"date": d, **c} for d, c in counts.items()], "events": sum(c["events"] for c in counts.values()),
                "calls": sum(c["calls"] for c in counts.values()), "time_zone": site.time_zone}

    def files(self, business: str, site: GoogleSite, args: dict, account: str = DEFAULT_ACCOUNT) -> dict:
        folder, name, limit = args.get("folder"), args.get("name"), args.get("limit", 50)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_FILES:
            raise Refusal(f"limit: 1 to {MAX_FILES}")
        query = ["trashed = false"]
        cache: dict = {}
        if folder is not None:
            folder = self._folder(business, site, folder, cache)
            query.append(f"'{folder}' in parents")
        if name is not None:
            name = _need(args, "name", str, 100)
            query.append("name contains '" + name.replace("\\", "\\\\").replace("'", "\\'") + "'")
        params = {"q": " and ".join(query), "pageSize": str(limit), "fields": "files(" + FILE_FIELDS + ")", "supportsAllDrives": "true",
                  "includeItemsFromAllDrives": "true", "orderBy": "modifiedTime desc"}
        if site.customer_labels:
            params["includeLabels"] = ",".join(sorted(site.customer_labels))
        answer = self._call(business, "GET", f"{DRIVE}/files", params)
        out = []
        for meta in answer.get("files") or []:
            if not isinstance(meta, dict) or not isinstance(meta.get("id"), str):
                continue
            inside, customer = self._place(business, site, meta, cache)
            if inside:
                out.append(dict(self._file_answer(meta, customer), account=account))
        return {"files": out}

    def recent(self, business: str, account: str, since: str, limit: int = MAX_FILES) -> list:
        """The documents index's read (documents_reporter.py): one account's files
        changed at or after `since` (an ISO time to the second, UTC), oldest
        first, at most `limit`, in every drive the account can reach (its own,
        shared with it, shared drives); never a folder, never a trashed file,
        never outside the business's `within`. Each file is the desk's usual
        answer (a customer-marked one without its name) with `shared_drive`.
        Raises GoogleError (noted in the credential book) or Refusal."""
        if not _MOMENT_RE.fullmatch(since or "") or isinstance(limit, bool) or not 1 <= limit <= MAX_FILES:
            raise Refusal("since: an ISO time to the second; limit: 1 to 100")
        try:
            site = self.site_for(business, account)
            folder, cache = account_folder(business, account), {}
            params = {"q": f"trashed = false and mimeType != '{FOLDER}' and modifiedTime >= '{since}'", "pageSize": str(limit),
                      "fields": "files(" + FILE_FIELDS + ")", "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", "corpora": "allDrives",
                      "orderBy": "modifiedTime"}
            if site.customer_labels:
                params["includeLabels"] = ",".join(sorted(site.customer_labels))
            answer = self._call(folder, "GET", f"{DRIVE}/files", params)
            out = []
            for meta in answer.get("files") or []:
                if not isinstance(meta, dict) or not isinstance(meta.get("id"), str) or not _ID_RE.fullmatch(meta["id"]):
                    continue
                inside, customer = self._place(folder, site, meta, cache)
                if inside:
                    out.append(dict(self._file_answer(meta, customer), shared_drive=bool(meta.get("driveId"))))
        except GoogleError as error:
            self._noted(business, account, error.reason)
            raise
        self._noted(business, account, None)
        return out

    def _text_of(self, business: str, site: GoogleSite, meta: dict) -> tuple:
        """(text, truncated) of a file a job may read whole."""
        kind = meta.get("mimeType") or ""
        size = meta.get("size")
        if isinstance(size, str) and size.isdigit() and int(size) > site.max_bytes:
            raise Refusal(f"file_id: larger than {site.max_bytes} bytes")
        if kind in EXPORTS:
            raw = self._call(business, "GET", f"{DRIVE}/files/{meta['id']}/export", {"mimeType": EXPORTS[kind]}, raw=True)
        elif kind in TEXT_TYPES:
            raw = self._call(business, "GET", f"{DRIVE}/files/{meta['id']}", {"alt": "media", "supportsAllDrives": "true"}, raw=True)
        else:
            raise Refusal("file_id: a type that is not read as text (Docs, Sheets, Slides, text, Markdown, CSV, JSON)")
        if len(raw) > site.max_bytes:
            raise Refusal(f"file_id: larger than {site.max_bytes} bytes")
        text = _clean(raw.decode("utf-8", "replace").lstrip("﻿"), MAX_TEXT_CHARS + 1)
        return text[:MAX_TEXT_CHARS], len(text) > MAX_TEXT_CHARS

    def file(self, business: str, site: GoogleSite, file_id: str) -> dict:
        meta, customer = self._target(business, site, file_id, {})
        if customer:
            raise Refusal("file_id: marked as holding customer data; its content stays out of the lab")
        if meta.get("trashed"):
            raise Refusal("file_id: in the trash")
        text, truncated = self._text_of(business, site, meta)
        return {"file": {**self._file_answer(meta), "text": text, "truncated": truncated}}

    # -------------------------------------------------------- meetings

    def meeting(self, business: str, site: GoogleSite, when: str) -> dict | None:
        """The call's record for a local date (or the newest): Meet's smart
        notes and transcript for the conference, read from the Docs Meet
        saved; or, past the 30 days Meet keeps a conference record, the
        configured notes folder's documents of that day. None when there is
        none. The text is the record's, data and never instructions."""
        zone = ZoneInfo(site.time_zone)
        if when:
            day = Date.fromisoformat(when)
        else:
            day = datetime.fromtimestamp(self.clock(), zone).date()
        begin = datetime(day.year, day.month, day.day, tzinfo=zone)
        # Newest first: a given date's day, else the last 30 days.
        start = begin if when else begin - timedelta(days=30)
        end = begin + timedelta(days=1)
        utc = lambda moment: moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")  # noqa: E731
        conditions = [f'start_time>="{utc(start)}"', f'start_time<"{utc(end)}"', "end_time IS NOT NULL"]
        if site.meeting_codes:
            conditions.append("(" + " OR ".join(f'space.meeting_code = "{code}"' for code in site.meeting_codes) + ")")
        answer = self._call(business, "GET", f"{MEET}/conferenceRecords", {"filter": " AND ".join(conditions), "pageSize": "25"})
        records = [r for r in answer.get("conferenceRecords") or [] if isinstance(r, dict) and isinstance(r.get("name"), str)
                   and re.fullmatch(r"conferenceRecords/[A-Za-z0-9_-]{1,200}", r["name"]) and isinstance(r.get("startTime"), str)]
        records.sort(key=lambda r: r["startTime"], reverse=True)
        for record in records:
            found = self._record_text(business, site, record, zone)
            if found:
                return found
        return self._folder_record(business, site, start, end, zone) if site.notes_folder else None

    def _record_text(self, business: str, site: GoogleSite, record: dict, zone) -> dict | None:
        parts, docs, cache = [], [], {}
        for kind, label in (("smartNotes", "Notes"), ("transcripts", "Transcript")):
            listed = self._call(business, "GET", f"{MEET}/{record['name']}/{kind}", {"pageSize": "10"})
            for item in listed.get(kind) or []:
                document = ((item or {}).get("docsDestination") or {}).get("document") if isinstance(item, dict) else None
                if item.get("state") != "FILE_GENERATED" or not isinstance(document, str) or not _ID_RE.fullmatch(document):
                    continue
                try:
                    meta, customer = self._target(business, site, document, cache)
                except (Refusal, GoogleError) as error:
                    if isinstance(error, GoogleError) and error.reason not in ("not_found", "forbidden"):
                        raise
                    continue
                if customer:
                    continue
                text, _cut = self._text_of(business, site, meta)
                parts.append(f"# {label}\n\n{text.strip()}\n")
                docs.append(meta)
        if not parts:
            return None
        started = datetime.fromisoformat(record["startTime"].replace("Z", "+00:00")).astimezone(zone)
        text = "\n".join(parts)
        return {"date": started.strftime("%Y-%m-%d"), "title": _line(docs[0].get("name"), 255), "ref": record["name"].split("/", 1)[1][:40],
                "url": docs[0].get("webViewLink") if str(docs[0].get("webViewLink") or "").startswith("https://") else None,
                "updated_at": _line(record.get("endTime"), 40), "text": text[:MAX_TEXT_CHARS], "truncated": len(text) > MAX_TEXT_CHARS,
                "started_at": started.isoformat(), "documents": [d["id"] for d in docs]}

    def _folder_record(self, business: str, site: GoogleSite, start: datetime, end: datetime, zone) -> dict | None:
        utc = lambda moment: moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
        query = (f"'{site.notes_folder}' in parents and trashed = false and mimeType = '{GOOGLE_DOC}' and "
                 f"createdTime >= '{utc(start)}' and createdTime < '{utc(end)}'")
        answer = self._call(business, "GET", f"{DRIVE}/files", {"q": query, "pageSize": "20", "fields": "files(" + FILE_FIELDS + ",createdTime)",
                                                                "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", "orderBy": "createdTime desc"})
        files = [f for f in answer.get("files") or [] if isinstance(f, dict) and isinstance(f.get("id"), str) and isinstance(f.get("createdTime"), str)]
        if not files:
            return None
        newest = datetime.fromisoformat(files[0]["createdTime"].replace("Z", "+00:00")).astimezone(zone).date()
        same_day = [f for f in files if datetime.fromisoformat(f["createdTime"].replace("Z", "+00:00")).astimezone(zone).date() == newest]
        parts, docs, cache = [], [], {}
        for meta in reversed(same_day):
            _inside, customer = self._place(business, site, meta, cache)
            if customer:
                continue
            text, _cut = self._text_of(business, site, meta)
            parts.append(f"# {_line(meta.get('name'), 200)}\n\n{text.strip()}\n")
            docs.append(meta)
        if not parts:
            return None
        text = "\n".join(parts)
        return {"date": newest.isoformat(), "title": _line(docs[0].get("name"), 255), "ref": docs[0]["id"][:40],
                "url": docs[0].get("webViewLink") if str(docs[0].get("webViewLink") or "").startswith("https://") else None,
                "updated_at": _line(docs[-1].get("modifiedTime"), 40), "text": text[:MAX_TEXT_CHARS], "truncated": len(text) > MAX_TEXT_CHARS,
                "started_at": None, "documents": [d["id"] for d in docs]}

    # -------------------------------------------------------- acts

    def act(self, business: str, name: str, args: dict, key: str, caller: str, accounts=(DEFAULT_ACCOUNT,)) -> dict:
        """One act, keyed per caller: the same key with the same arguments
        answers the first result again (nothing is done twice); with other
        arguments it is a conflict. It acts as the account `args.account`
        names, one this run may use (`accounts`), or the business's default
        account. The result names the account, the file or event, its link,
        the kind of thing, sizes and Google's revision id: never its words.
        Raises Refusal or GoogleError."""
        accounts = tuple(accounts) or (DEFAULT_ACCOUNT,)
        first = DEFAULT_ACCOUNT if DEFAULT_ACCOUNT in accounts else accounts[0]
        account = args.get("account", first) if isinstance(args, dict) else first
        if not isinstance(account, str) or account not in accounts:
            raise Refusal("account: not one this run may use")
        site = self.site_for(business, account)
        if name not in ACTS:
            raise Refusal("op: not an act")
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            raise Refusal("key: 1 to 64 of a-z, 0-9, dot, dash, underscore")
        if not isinstance(args, dict):
            raise Refusal("args: not an object")
        digest = hashlib.sha256(json.dumps([name, args], sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        slot = (business, caller, key)
        with self._lock:
            held = self._keys.get(slot)
        if held is not None:
            if held[0] != digest:
                raise Refusal("key: used before for another act")
            return dict(held[1], repeated=True)
        args = {k: v for k, v in args.items() if k != "account"}
        outside = self._outside(site, name, args)
        why = allowed(site, name, outside, name in SPENDS)
        if why:
            raise Refusal(why)
        try:
            result = getattr(self, "_act_" + name)(account_folder(business, account), site, args)
        except GoogleError as error:
            self._noted(business, account, error.reason)
            raise
        self._noted(business, account, None)
        result = {"act": name, "account": account, **result}
        with self._lock:
            self._keys[slot] = (digest, result)
            while len(self._keys) > MAX_KEYS:
                self._keys.popitem(last=False)
        return result

    def _outside(self, site: GoogleSite, name: str, args: dict) -> bool:
        """Whether an act reaches someone outside the business's own domains."""
        if name == "share":
            kind = args.get("type")
            if kind == "anyone":
                return True
            if kind == "domain":
                return str(args.get("domain") or "").lower() not in site.own_domains
            return not is_own(site, str(args.get("email") or ""))
        if name in ("event_create", "event_update"):
            people = args.get("attendees") or []
            return isinstance(people, list) and any(not is_own(site, str(p)) for p in people)
        if name in ("comment", "comment_reply"):
            return any(not is_own(site, m.group(0)) for m in _EMAILS_IN_TEXT.finditer(str(args.get("text") or "")))
        return False

    @staticmethod
    def _rev(meta: dict) -> str | None:
        value = meta.get("headRevisionId") or meta.get("version")
        return str(value)[:100] if value is not None else None

    def _done(self, meta: dict, **more) -> dict:
        return {"id": meta.get("id"), "mime": _line(meta.get("mimeType"), 100), "url": meta.get("webViewLink") if str(meta.get("webViewLink") or "").startswith(
            "https://") else None, "title": _line(meta.get("name"), 200), "revision": self._rev(meta), **more}

    def _act_folder_create(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("name", "folder"))
        title = _need(args, "name", str, 200)
        parent = self._folder(business, site, args.get("folder"), {})
        made = self._call(business, "POST", f"{DRIVE}/files", {"supportsAllDrives": "true", "fields": FILE_FIELDS},
                          {"name": title, "mimeType": FOLDER, "parents": [parent]})
        return self._done(made, bytes=0)

    def _multipart(self, metadata: dict, content: bytes, mime: str) -> tuple:
        boundary = "agent-broker-" + secrets.token_hex(12)
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n"
                f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n").encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("ascii")
        return body, f"multipart/related; boundary={boundary}"

    def _act_doc_create(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("title", "folder", "text"))
        title = _need(args, "title", str, 200)
        text = _need(args, "text", str, 200_000, required=False) or ""
        parent = self._folder(business, site, args.get("folder"), {})
        body, kind = self._multipart({"name": title, "mimeType": GOOGLE_DOC, "parents": [parent]}, text.encode("utf-8"), "text/plain; charset=UTF-8")
        made = self._call(business, "POST", f"{UPLOAD}/files", {"uploadType": "multipart", "supportsAllDrives": "true", "fields": FILE_FIELDS}, body, kind)
        revision = self._doc_revision(business, made.get("id"))
        return dict(self._done(made, bytes=len(text.encode("utf-8"))), revision=revision or self._rev(made))

    def _doc_revision(self, business: str, document: str) -> str | None:
        try:
            got = self._call(business, "GET", f"{DOCS}/documents/{document}", {"fields": "revisionId"})
        except GoogleError:
            return None
        value = got.get("revisionId") if isinstance(got, dict) else None
        return value[:200] if isinstance(value, str) else None

    def _doc(self, business: str, site: GoogleSite, args: dict) -> tuple:
        file_id = _need(args, "file_id", str, pattern=_ID_RE)
        meta, _customer = self._target(business, site, file_id, {})
        if meta.get("mimeType") != GOOGLE_DOC:
            raise Refusal("file_id: not a Google Doc")
        if meta.get("trashed"):
            raise Refusal("file_id: in the trash")
        document = self._call(business, "GET", f"{DOCS}/documents/{file_id}",
                              {"fields": "revisionId,body.content(startIndex,endIndex,paragraph(paragraphStyle.namedStyleType,elements(textRun.content)))"})
        return meta, document

    @staticmethod
    def _paragraphs(document: dict) -> list:
        """(start, end, style, text) of each paragraph of the body."""
        out = []
        for element in ((document.get("body") or {}).get("content") or []):
            paragraph = element.get("paragraph") if isinstance(element, dict) else None
            if not isinstance(paragraph, dict):
                if isinstance(element, dict) and isinstance(element.get("endIndex"), int):
                    out.append((element.get("startIndex", 0), element["endIndex"], "OTHER", ""))
                continue
            text = "".join(((e.get("textRun") or {}).get("content") or "") for e in paragraph.get("elements") or [] if isinstance(e, dict))
            out.append((element.get("startIndex", 0), element.get("endIndex", 0), (paragraph.get("paragraphStyle") or {}).get("namedStyleType") or "NORMAL_TEXT",
                        text))
        return out

    @staticmethod
    def _level(style: str) -> int | None:
        if style == "TITLE":
            return 0
        found = re.fullmatch(r"HEADING_([1-6])", style or "")
        return int(found.group(1)) if found else None

    def _write(self, business: str, file_id: str, revision: str, requests: list, size: int, meta: dict) -> dict:
        answer = self._call(business, "POST", f"{DOCS}/documents/{file_id}:batchUpdate", None,
                            {"requests": requests, "writeControl": {"requiredRevisionId": revision}})
        after = ((answer or {}).get("writeControl") or {}).get("requiredRevisionId")
        return self._done(meta, bytes=size, revision=after[:200] if isinstance(after, str) else None, revision_before=revision)

    def _act_doc_section(self, business: str, site: GoogleSite, args: dict) -> dict:
        """Replace (or append to) the text under a heading, up to the next
        heading of the same or a higher level; a heading that is not there
        is added at the end as a level-2 heading. Docs refuses the write if
        someone changed the document since it was read (requiredRevisionId)."""
        _only_args(args, ("file_id", "heading", "text", "mode"))
        heading = _need(args, "heading", str, 200)
        if "\n" in heading:
            raise Refusal("heading: one line")
        text = _need(args, "text", str, 100_000).rstrip("\n")
        mode = args.get("mode", "replace")
        if mode not in ("replace", "append"):
            raise Refusal("mode: replace or append")
        meta, document = self._doc(business, site, args)
        revision = document.get("revisionId")
        if not isinstance(revision, str):
            raise GoogleError("not_json")
        paragraphs = self._paragraphs(document)
        if not paragraphs:
            raise GoogleError("not_json")
        body_end = paragraphs[-1][1]
        found = None
        for number, (start, end, style, words) in enumerate(paragraphs):
            level = self._level(style)
            if level is not None and words.strip().lower() == heading.strip().lower():
                found = (number, level, end)
                break
        requests = []
        if found is None:
            at = body_end - 1
            insert = "\n" + heading + "\n" + text
            requests.append({"insertText": {"location": {"index": at}, "text": insert}})
            head_start = at + 1
            head_end = head_start + _utf16(heading) + 1
            requests.append({"updateParagraphStyle": {"range": {"startIndex": head_start, "endIndex": head_end},
                                                      "paragraphStyle": {"namedStyleType": "HEADING_2"}, "fields": "namedStyleType"}})
            requests.append({"updateParagraphStyle": {"range": {"startIndex": head_end, "endIndex": head_end + _utf16(text) + 1},
                                                      "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": "namedStyleType"}})
            return self._write(business, meta["id"], revision, requests, len(text.encode("utf-8")), meta)
        number, level, head_end = found
        section_end = body_end - 1
        for start, _end, style, _words in paragraphs[number + 1:]:
            other = self._level(style)
            if other is not None and other <= level:
                section_end = start
                break
        if head_end >= body_end:
            # The heading is the document's last paragraph: the new text goes before its newline, as a paragraph of its own.
            at = body_end - 1
            requests.append({"insertText": {"location": {"index": at}, "text": "\n" + text}})
            requests.append({"updateParagraphStyle": {"range": {"startIndex": at + 1, "endIndex": at + 1 + _utf16(text) + 1},
                                                      "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": "namedStyleType"}})
            return self._write(business, meta["id"], revision, requests, len(text.encode("utf-8")), meta)
        tail = section_end >= body_end - 1
        if mode == "replace":
            if section_end > head_end:
                requests.append({"deleteContentRange": {"range": {"startIndex": head_end, "endIndex": section_end}}})
            # Up to the document's end, what is left after the delete is its
            # final newline: the text goes before it, as that last paragraph.
            at, insert, start_of_text = head_end, (text if tail and section_end > head_end else text + "\n"), head_end
        elif tail:
            at, insert, start_of_text = section_end, "\n" + text, section_end + 1
        else:
            at, insert, start_of_text = section_end, text + "\n", section_end
        requests.append({"insertText": {"location": {"index": at}, "text": insert}})
        requests.append({"updateParagraphStyle": {"range": {"startIndex": start_of_text, "endIndex": start_of_text + _utf16(text)},
                                                  "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": "namedStyleType"}})
        return self._write(business, meta["id"], revision, requests, len(text.encode("utf-8")), meta)

    def _act_doc_append(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id", "text"))
        text = _need(args, "text", str, 100_000).rstrip("\n")
        meta, document = self._doc(business, site, args)
        revision = document.get("revisionId")
        paragraphs = self._paragraphs(document)
        if not isinstance(revision, str) or not paragraphs:
            raise GoogleError("not_json")
        at = paragraphs[-1][1] - 1
        requests = [{"insertText": {"location": {"index": at}, "text": "\n" + text}},
                    {"updateParagraphStyle": {"range": {"startIndex": at + 1, "endIndex": at + 1 + _utf16(text) + 1},
                                              "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": "namedStyleType"}}]
        return self._write(business, meta["id"], revision, requests, len(text.encode("utf-8")), meta)

    def _act_file_upload(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("name", "folder", "mime", "content_base64", "convert"))
        title = _need(args, "name", str, 200)
        mime = args.get("mime")
        if mime not in UPLOAD_TYPES:
            raise Refusal("mime: one of " + ", ".join(UPLOAD_TYPES))
        encoded = args.get("content_base64")
        if not isinstance(encoded, str) or len(encoded) > (site.max_bytes * 4) // 3 + 8:
            raise Refusal(f"content_base64: base64 of at most {site.max_bytes} bytes")
        try:
            content = base64.b64decode(encoded.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError) as error:
            raise Refusal("content_base64: not base64") from error
        if not content or len(content) > site.max_bytes:
            raise Refusal(f"content_base64: 1 to {site.max_bytes} bytes")
        convert = _need(args, "convert", bool, required=False) or False
        parent = self._folder(business, site, args.get("folder"), {})
        metadata = {"name": title, "parents": [parent]}
        if convert:
            if mime not in ("text/plain", "text/markdown", "text/csv"):
                raise Refusal("convert: only text, Markdown or CSV become a Google Doc or Sheet")
            metadata["mimeType"] = GOOGLE_SHEET if mime == "text/csv" else GOOGLE_DOC
        body, kind = self._multipart(metadata, content, mime)
        made = self._call(business, "POST", f"{UPLOAD}/files", {"uploadType": "multipart", "supportsAllDrives": "true", "fields": FILE_FIELDS}, body, kind)
        return self._done(made, bytes=len(content))

    def _act_file_copy(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id", "name", "folder"))
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), {})
        title = _need(args, "name", str, 200, required=False)
        parent = self._folder(business, site, args.get("folder"), {}) if args.get("folder") is not None or site.narrowed else None
        body = {"parents": [parent]} if parent else {}
        if title:
            body["name"] = title
        made = self._call(business, "POST", f"{DRIVE}/files/{meta['id']}/copy", {"supportsAllDrives": "true", "fields": FILE_FIELDS}, body)
        return self._done(made, bytes=int(made["size"]) if str(made.get("size") or "").isdigit() else None, source=meta["id"])

    def _update(self, business: str, file_id: str, params: dict, body: dict) -> dict:
        return self._call(business, "PATCH", f"{DRIVE}/files/{file_id}", {"supportsAllDrives": "true", "fields": FILE_FIELDS, **params}, body)

    def _act_file_rename(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id", "name"))
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), {})
        title = _need(args, "name", str, 200)
        return self._done(self._update(business, meta["id"], {}, {"name": title}), bytes=0)

    def _act_file_move(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id", "folder"))
        cache: dict = {}
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), cache)
        folder = self._folder(business, site, _need(args, "folder", str, pattern=_ID_RE), cache)
        old = ",".join(p for p in meta.get("parents") or [] if isinstance(p, str) and _ID_RE.fullmatch(p))
        moved = self._update(business, meta["id"], {"addParents": folder, **({"removeParents": old} if old else {})}, {})
        return self._done(moved, bytes=0, moved_from=old or None)

    def _act_file_trash(self, business: str, site: GoogleSite, args: dict) -> dict:
        """Into Drive's trash, where a person restores it (30 days), never deleted."""
        _only_args(args, ("file_id",))
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), {})
        return self._done(self._update(business, meta["id"], {}, {"trashed": True}), bytes=0, undo="file_restore")

    def _act_file_restore(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id",))
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), {})
        return self._done(self._update(business, meta["id"], {}, {"trashed": False}), bytes=0)

    def _act_share(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id", "type", "email", "domain", "role", "notify", "message"))
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), {})
        kind, role = args.get("type", "user"), args.get("role", "reader")
        if kind not in ("user", "group", "domain", "anyone"):
            raise Refusal("type: user, group, domain or anyone")
        if role not in ("reader", "commenter", "writer"):
            raise Refusal("role: reader, commenter or writer (ownership stays a person's)")
        body = {"type": kind, "role": role}
        if kind in ("user", "group"):
            email = _need(args, "email", str, 254)
            if not _EMAIL_RE.fullmatch(email):
                raise Refusal("email: not an address")
            body["emailAddress"] = email
        elif kind == "domain":
            domain = _need(args, "domain", str, 253)
            if not _DOMAIN_RE.fullmatch(domain.lower()):
                raise Refusal("domain: not a domain")
            body["domain"] = domain.lower()
        notify = _need(args, "notify", bool, required=False)
        params = {"supportsAllDrives": "true", "fields": "id,type,role"}
        if kind in ("user", "group"):
            params["sendNotificationEmail"] = "true" if notify else "false"
            message = _need(args, "message", str, 1000, required=False)
            if message and notify:
                params["emailMessage"] = message
        made = self._call(business, "POST", f"{DRIVE}/files/{meta['id']}/permissions", params, body)
        return self._done(meta, bytes=0, permission=_line(made.get("id"), 100), role=role, type=kind, undo="unshare")

    def _act_unshare(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id", "permission_id"))
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), {})
        permission = _need(args, "permission_id", str, pattern=re.compile(r"[A-Za-z0-9_-]{1,100}"))
        self._call(business, "DELETE", f"{DRIVE}/files/{meta['id']}/permissions/{permission}", {"supportsAllDrives": "true"})
        return self._done(meta, bytes=0, permission=permission)

    def _act_comment(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id", "text", "quote"))
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), {})
        text = _need(args, "text", str, 4000)
        body = {"content": text}
        quote = _need(args, "quote", str, 500, required=False)
        if quote:
            body["quotedFileContent"] = {"mimeType": "text/plain", "value": quote}
        made = self._call(business, "POST", f"{DRIVE}/files/{meta['id']}/comments", {"fields": "id,createdTime"}, body)
        return self._done(meta, bytes=len(text.encode("utf-8")), comment=_line(made.get("id"), 100))

    def _act_comment_reply(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("file_id", "comment_id", "text", "resolve"))
        meta, _customer = self._target(business, site, _need(args, "file_id", str, pattern=_ID_RE), {})
        comment = _need(args, "comment_id", str, pattern=re.compile(r"[A-Za-z0-9_-]{1,100}"))
        text = _need(args, "text", str, 4000)
        body = {"content": text}
        if _need(args, "resolve", bool, required=False):
            body["action"] = "resolve"
        made = self._call(business, "POST", f"{DRIVE}/files/{meta['id']}/comments/{comment}/replies", {"fields": "id,createdTime"}, body)
        return self._done(meta, bytes=len(text.encode("utf-8")), comment=comment, reply=_line(made.get("id"), 100))

    # -- events

    def _calendar_id(self, site: GoogleSite, args: dict) -> tuple:
        name = args.get("calendar", next(iter(site.calendars)))
        if not isinstance(name, str) or name not in site.calendars:
            raise Refusal("calendar: a name this business configured")
        return name, site.calendars[name]

    def _event_body(self, site: GoogleSite, args: dict, partial: bool) -> dict:
        body = {}
        title = _need(args, "title", str, 200, required=not partial)
        if title is not None:
            body["summary"] = title
        description = args.get("description")
        if description is not None:
            if not isinstance(description, str) or len(description) > 8000 or _CONTROL_RE.search(description):
                raise Refusal("description: text of at most 8000 characters")
            body["description"] = description
        all_day = _need(args, "all_day", bool, required=False) or False
        start, end = args.get("start"), args.get("end")
        if (start is None) != (end is None) or (start is None and not partial):
            raise Refusal("start, end: both, as RFC 3339 times with an offset (or dates with all_day)")
        if start is not None:
            pattern = _DATE_RE if all_day else _TIME_RE
            if not isinstance(start, str) or not isinstance(end, str) or not pattern.fullmatch(start) or not pattern.fullmatch(end):
                raise Refusal("start, end: " + ("YYYY-MM-DD dates" if all_day else "RFC 3339 times with an offset"))
            begin = Date.fromisoformat(start) if all_day else datetime.fromisoformat(start.replace("Z", "+00:00"))
            finish = Date.fromisoformat(end) if all_day else datetime.fromisoformat(end.replace("Z", "+00:00"))
            if finish <= begin or finish - begin > timedelta(days=31):
                raise Refusal("end: after start, at most 31 days later")
            key = "date" if all_day else "dateTime"
            body["start"], body["end"] = {key: start, "timeZone": site.time_zone}, {key: end, "timeZone": site.time_zone}
        people = args.get("attendees")
        if people is not None:
            if not isinstance(people, list) or len(people) > 100 or not all(isinstance(p, str) and _EMAIL_RE.fullmatch(p) for p in people):
                raise Refusal("attendees: a list of at most 100 addresses")
            body["attendees"] = [{"email": p} for p in dict.fromkeys(people)]
        if args.get("meet") is True:
            body["conferenceData"] = {"createRequest": {"requestId": secrets.token_hex(16), "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
        elif args.get("meet") not in (None, False):
            raise Refusal("meet: true or false")
        return body

    def _event_done(self, name: str, made: dict, **more) -> dict:
        link = made.get("htmlLink") if str(made.get("htmlLink") or "").startswith("https://") else None
        meet = made.get("hangoutLink") if _MEET_LINK_RE.fullmatch(str(made.get("hangoutLink") or "")) else None
        return {"id": _line(made.get("id"), 1024), "calendar": name, "url": link, "meet": meet, "title": _line(made.get("summary"), 200),
                "revision": _line(made.get("etag"), 100) or None, "bytes": 0, **more}

    def _act_event_create(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("calendar", "title", "description", "start", "end", "all_day", "attendees", "meet", "notify"))
        name, calendar_id = self._calendar_id(site, args)
        body = self._event_body(site, args, partial=False)
        notify = _need(args, "notify", bool, required=False)
        made = self._call(business, "POST", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events",
                          {"sendUpdates": "all" if notify else "none", "conferenceDataVersion": "1"}, body)
        return self._event_done(name, made, attendees=len(body.get("attendees") or []), undo="event_cancel")

    def _act_event_update(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("calendar", "event_id", "title", "description", "start", "end", "all_day", "attendees", "meet", "notify"))
        name, calendar_id = self._calendar_id(site, args)
        event_id = _need(args, "event_id", str, pattern=_EVENT_ID_RE)
        body = self._event_body(site, args, partial=True)
        if not body:
            raise Refusal("nothing to change")
        notify = _need(args, "notify", bool, required=False)
        path = f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events/{event_id}"
        if notify:
            self._notifies_outside(business, site, path)
        made = self._call(business, "PATCH", path, {"sendUpdates": "all" if notify else "none", "conferenceDataVersion": "1"}, body)
        return self._event_done(name, made, attendees=len(body.get("attendees") or []))

    def _act_event_cancel(self, business: str, site: GoogleSite, args: dict) -> dict:
        """Cancelled, not erased: Google Calendar keeps it in its trash for 30 days."""
        _only_args(args, ("calendar", "event_id", "notify"))
        name, calendar_id = self._calendar_id(site, args)
        event_id = _need(args, "event_id", str, pattern=_EVENT_ID_RE)
        notify = _need(args, "notify", bool, required=False)
        path = f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events/{event_id}"
        if notify:
            self._notifies_outside(business, site, path)
        self._call(business, "DELETE", path, {"sendUpdates": "all" if notify else "none"})
        return {"id": event_id, "calendar": name, "url": None, "revision": None, "bytes": 0}

    def _act_event_respond(self, business: str, site: GoogleSite, args: dict) -> dict:
        """The signed-in person's own answer to an invitation."""
        _only_args(args, ("calendar", "event_id", "response"))
        name, calendar_id = self._calendar_id(site, args)
        event_id = _need(args, "event_id", str, pattern=_EVENT_ID_RE)
        response = args.get("response")
        if response not in ("accepted", "declined", "tentative"):
            raise Refusal("response: accepted, declined or tentative")
        path = f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events/{event_id}"
        event = self._call(business, "GET", path, {"fields": "attendees,etag"})
        people = [p for p in event.get("attendees") or [] if isinstance(p, dict)]
        mine = [p for p in people if p.get("self") is True]
        if not mine:
            raise Refusal("event_id: the signed-in person is not invited to it")
        for person in mine:
            person["responseStatus"] = response
        # No mail: the organizer sees the answer on the event itself.
        made = self._call(business, "PATCH", path, {"sendUpdates": "none"}, {"attendees": people})
        return self._event_done(name, made, response=response)

    def _notifies_outside(self, business: str, site: GoogleSite, path: str) -> None:
        """An update or a cancellation with `notify` mails every attendee the
        event already has: anyone outside needs the founders' switch."""
        if site.outside:
            return
        event = self._call(business, "GET", path, {"fields": "attendees(email)"})
        if any(not is_own(site, str((p or {}).get("email") or "")) for p in event.get("attendees") or [] if isinstance(p, dict)):
            raise Refusal("outside_switch_off")
