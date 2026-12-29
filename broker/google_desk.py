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
        "meet": {"meeting_codes": ["abc-mnop-xyz"], "notes_folder": "<folder id>",
                 "claude_export_folder": "<folder id>",    # optional: a Claude Team export, read with each call
                 "seat": "agent@example.com",             # optional: the company's own in-call agent seat; it joins the calls it is invited to
                 "join_minutes_before": 3,                # how long before such a call its desk is started (1 to 15)
                 "founders": {"nick": {"meet_users": ["users/123"], "email": "nick@example.com"},
                              "sam": {"connection": "default", "email": "sam@example.com"}}},  # optional: who missed a call (attendance); by their own connection
        "files": {"max_bytes": 10485760},
        "acts": ["doc_section", ...],              # optional narrowing; absent: every act
        "outside": false,                          # the founders' switch
        "spending": false,                         # the founders' switch
        "mail": {"read": false, "accounts": [],     # the mail desk (mail_desk.py): off unless on; which mailboxes
                 "conversations": {...}},           # how a thread is tracked, by code (docs/mail.md, "Conversations")
        "documents": {"index": false, "accounts": [],  # the documents index (documents_reporter.py): off unless on; which accounts
                      "keep": false, "keep_model": "hive",  # the files keeper (files_keeper.py): smart groups and one line per file
                      "archive": false, "archive_grace_days": 7}}}}  # the archive job (files_archiver.py): moves only, never deletes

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

import secretpaths  # beside this file: the shapes of a secret's file, never read
from outwardyes import NEEDED, OutwardYes

__all__ = ["GoogleSite", "GoogleDesk", "GoogleError", "GoogleConfigError", "parse_google_config", "google_detail", "SCOPES", "MAIL_SCOPES", "ACTS", "READS", "allowed",
           "DEFAULT_ACCOUNT", "ACCOUNT_RE", "MAX_ACCOUNTS", "account_folder", "book_name", "parse_accounts"]

# The acts that can reach someone outside the company, in the founders' words (outwardyes.py).
OUTSIDE_SAYS = {"share": "Share a file or folder with someone outside the company", "meeting_invite": "Send a meeting's invitation to guests outside the company",
                "event_create": "Create a calendar event with guests outside the company", "event_update": "Change a calendar event that has guests outside the company",
                "event_cancel": "Cancel a calendar event that has guests outside the company", "comment": "Comment on a document and name someone outside the company",
                "comment_reply": "Reply to a comment and name someone outside the company"}

# What the founder's sign-in asks for (docs/google.md, "Scopes"). Broad by
# the owner's choice: the business runs itself through these.
SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/calendar",                 # every calendar: read, create, change, cancel events
    "https://www.googleapis.com/auth/drive",                    # every Drive file: read, create, edit, move, share, trash, comments
    "https://www.googleapis.com/auth/meetings.space.readonly",  # Meet's conference records, transcripts and smart notes
    "https://www.googleapis.com/auth/meetings.space.created",   # the Meet spaces the broker makes for its own meetings, and their members
)
# A meeting the agents make gets a Meet space of its own (docs/google.md,
# "Meetings": `spaces.create`, Trusted access, the company's people its
# members), only when the account's sign-in granted this; else Calendar's own
# Meet link, as before, and the act's answer says why.
SPACE_SCOPE = "https://www.googleapis.com/auth/meetings.space.created"
MAX_SPACE_MEMBERS = 20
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
USERINFO = "https://www.googleapis.com/oauth2/v3/userinfo"      # whose sign-in a token is
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
# The only hosts the desk (and the mail desk, mail_desk.py) ever calls, by
# HTTPS; any other address is refused before it is sent (`_call`).
# workspaceevents.googleapis.com: the subscription to Meet's events (pubsub.py
# `subscribe_if_due`), which the Meet scope already covers; no new scope.
HOSTS = ("oauth2.googleapis.com", "www.googleapis.com", "docs.googleapis.com", "meet.googleapis.com", "gmail.googleapis.com",
         "workspaceevents.googleapis.com")

READS = ("calendar", "files", "file", "meeting", "calls", "claude", "free_slots")
# A `claude` read hands a job at most this many imported Claude documents (docs/google.md, "Turning them into work").
MAX_CLAUDE_READS = 6
# Each act: (what it needs from the outside switch, whether it spends).
# `outside` is decided per call from its arguments (addresses outside the
# own domains); no act here spends money today.
ACTS = ("doc_create", "doc_section", "doc_append", "folder_create", "file_upload", "file_copy", "file_rename", "file_move", "file_trash",
        "file_restore", "share", "unshare", "comment", "comment_reply", "event_create", "event_update", "event_cancel", "event_respond",
        "meeting_hold", "meeting_invite", "calendar_create", "calendar_share", "calendar_unshare", "calendar_delete")
# A company calendar the lab makes (docs/google.md, "A company calendar"): its
# description ends with this line, which is how the desk knows a calendar is
# one it made (the only kind `calendar_delete` deletes, and only while empty).
CALENDAR_MARK = "Made by the company's lab: its calls and meetings."
CALENDAR_ROLES = ("freeBusyReader", "reader", "writer")   # never `owner`: the calendar stays the business's account's
# Meetings (docs/google.md, "Meetings"): free time from the calendars' busy time, by code.
MEETING_HOURS = (9, 17)            # the working day a free slot lies in, in the business's time zone, Monday to Friday
MEETING_MINUTES = (15, 240)        # how long a meeting may be
MAX_SLOTS, SLOTS_A_DAY = 10, 3
SLOT_STEP_MINUTES = 30
MAX_SLOT_DAYS = 14
MAX_GUESTS = 20
# A recurring series (docs/google.md, "A recurring meeting"): `every` on a timed event being made.
# Google Calendar API v3 events.insert `recurrence`, one RFC 5545 RRULE line: weekly, every 1 to 4
# weeks, on the start's weekday or the named ones, for `count` meetings or with no end.
EVERY_WEEKS = (1, 2, 3, 4)
EVERY_COUNT = (2, 104)
WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
NEXT_MEETINGS = 3                  # a series' next meetings the answer names, read back from Google
# A call started on the spot (docs/google.md, "A call started on the spot"): a call of the last
# SPOT_HOURS that no calendar event holds is put on the company's `calls` calendar, marked with the
# call's conference record in a private extended property; while it is on, its event runs SPOT_MINUTES
# past now, and it is moved to the call's real end once Meet has one.
SPOT_CALENDAR = "calls"
SPOT_HOURS = 3
SPOT_MINUTES = 30
SPOT_PROPERTY = "lab_spot_call"
SPOT_TITLE = "Call (started on the spot)"
GUESTS_PROPERTY = "ghosts_guests"  # the hold's outside guests, in its private extended properties, until the invite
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
# Company Files' previews (`thumbnail`): Drive's own thumbnail, from Google's image host alone, at most 64 KiB
# (the store's own cap), asked at 320 pixels and again smaller when that is larger.
THUMB_HOST_RE = re.compile(r"lh[0-9]\.googleusercontent\.com")
THUMB_SIZES = (320, 200)
THUMB_MAX_BYTES = 64 * 1024
THUMB_MAGIC = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "image/webp": b"RIFF"}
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
FILE_FIELDS = "id,name,mimeType,size,parents,driveId,trashed,webViewLink,modifiedTime,headRevisionId,version,labelInfo,shortcutDetails(targetId,targetMimeType)"
# Company Files (docs/google.md, "The documents index"): the daily full listing's
# page and cap, the keeper's model by default (the lab's own), the archive's grace.
LIST_PAGE = 1000
MAX_LISTED = 20000
DEFAULT_KEEP_MODEL = "hive"
DEFAULT_GRACE_DAYS = 7
_KEEP_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}")
_PAGE_TOKEN_DRIVE_RE = re.compile(r"[A-Za-z0-9_~./+=-]{1,1000}")
ARCHIVE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,59}")

# Folders closed by their name (secretpaths.py `closed_folder`): how long what is in them is kept, the most pages looked through.
CLOSED_SECONDS = 300.0
MAX_CLOSED_PAGES = 20
CALL_NOTE_REFUSAL = "file_id: a call's notes stay with the owners; a founder shares them, in Drive"
CLOSED_REFUSAL = "file_id: in a folder named as not for everyone; it is closed to every agent until a founder opens it"
# A file named like a credential's (secretpaths.py `secret_titled`): listed by name and flagged, never opened or changed.
CREDENTIAL_REFUSAL = "file_id: named like a credential file; nothing here opens, copies, renames, moves or shares it (a person does, in Drive)"


def call_note_named(meta: dict) -> bool:
    """Is this a call's notes, transcript, recording or chat? The owners' by
    default, whichever account holds it: a call is a founder's until it is
    known not to be, and nothing here knows that (docs/google.md, "Call notes")."""
    return meta.get("mimeType") != FOLDER and secretpaths.call_note(str(meta.get("name") or ""))


def call_note_opened(op: str, answer: dict) -> dict | None:
    """What to log when a read handed out a call's notes: {account, id},
    never a title; None when it did not."""
    if op == "file" and (answer.get("file") or {}).get("call_note"):
        return {"account": answer["file"].get("account"), "id": answer["file"].get("id")}
    if op == "meeting":
        found = [m for m in [answer.get("meeting"), *(answer.get("meetings") or [])] if isinstance(m, dict)]
        if found:
            return {"account": found[0].get("account"), "id": str(found[0].get("ref") or found[0].get("record") or "")[:200]}
    return None


def credential_named(meta: dict) -> bool:
    return meta.get("mimeType") != FOLDER and secretpaths.secret_titled(str(meta.get("name") or ""))


_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_ID_RE = re.compile(r"[A-Za-z0-9_-]{10,200}")
_CAL_ID_RE = re.compile(r"primary|[A-Za-z0-9._%+-]{1,200}@[A-Za-z0-9.-]{1,200}")
_EVENT_ID_RE = re.compile(r"[A-Za-z0-9_]{5,1024}")
# The account's own calendar, as Google names it; and the ids the broker makes a founder's own meetings under (MeetingDesk, below):
# Google takes 0-9 and a-v.
OWN_CALENDAR = "primary"
_OWN_EVENT_ID_RE = re.compile(r"mtr[0-9a-f]{40}")
# The system's own notes on an event (`event_update` with `block`): between two marker lines, one block per name.
_BLOCK_NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
BLOCK_BEGIN = "--- VECTOR's notes"
BLOCK_END = "--- end of VECTOR's notes"
MAX_BLOCK = 3000
_PAGE_TOKEN_RE = re.compile(r"\{\{page:(pg_[0-9a-hjkmnp-tv-z]{26})\}\}")


def splice_block(description: str, name: str, text: str) -> str | None:
    """`description` with the block named `name` set to `text`: in place
    when it is there, else added at the end after a blank line. Everything
    outside the block's two marker lines is kept exactly. None when one
    marker is there without the other (nothing is written then)."""
    begin = f"{BLOCK_BEGIN} ({name}), kept current by the system; write above or below it ---"
    end = f"{BLOCK_END} ({name}) ---"
    block = f"{begin}\n{text.strip()}\n{end}"
    start, finish = description.find(begin), description.find(end)
    if start < 0 and finish < 0:
        return (description.rstrip() + "\n\n" if description.strip() else "") + block
    if start < 0 or finish < start:
        return None
    return description[:start] + block + description[finish + len(end):]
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
_ACL_RULE_RE = re.compile(r"(?:user|group|domain):[A-Za-z0-9._%+@-]{1,254}")
# Meet (docs/google.md, "The call's notes, without pasting"): a conference
# record's name, the Docs a call's notes link to, how far a list pages.
_RECORD_NAME_RE = re.compile(r"conferenceRecords/[A-Za-z0-9_-]{1,200}")
_RECORD_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,200}")
_DOC_LINK_RE = re.compile(r"https://docs\.google\.com/(?:document|spreadsheets|presentation)/d/([A-Za-z0-9_-]{10,200})")
MEET_PAGES = 5
MAX_CALLS = 60
MAX_PARTICIPANTS = 50
# A call's attendance (docs/meetings.md, "A recap for a founder who missed
# the call"): each founder by the name the session store knows them by (a
# member's sub or tracker name), their signed-in Google user ids as Meet
# names them (`users/<id>`, the account's OpenID `sub`), and the address
# the call's calendar event invites them by.
MAX_FOUNDERS = 12
FOUNDER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MEET_USER_RE = re.compile(r"users/[0-9]{1,40}")
MAX_CALL_DAYS = 31
MAX_ATTACHED = 8
ATTACHED_CHARS = 60_000
_SECRET_RE = re.compile(r"[!-~]{8,2048}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MEET_LINK_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")
_SPACE_NAME_RE = re.compile(r"spaces/[A-Za-z0-9_-]{1,128}")
_MOMENT_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


class GoogleConfigError(ValueError):
    pass


class GoogleError(Exception):
    """`reason` is one of the broker's own words (consent_needed, not_signed_in,
    scope_missing, not_found, forbidden, google_unavailable, ...)."""

    def __init__(self, reason: str, status: int = 0, detail: str = ""):
        super().__init__(reason)
        self.reason, self.status, self.detail = reason, status, detail


def google_detail(data: bytes) -> str:
    """Google's own words for a refusal, safe to log: its `error.status` and
    the start of its `error.message` (`INVALID_ARGUMENT: Invalid filter`),
    with anything like an address, a link or a token taken out. '' when the
    answer says nothing of the kind."""
    try:
        found = json.loads(data[:65536].decode("utf-8", "replace")).get("error")
    except (ValueError, AttributeError, RecursionError):
        return ""
    if not isinstance(found, dict):
        return ""
    status = found.get("status") if isinstance(found.get("status"), str) and re.fullmatch(r"[A-Z_]{1,40}", found["status"]) else ""
    message = found.get("message") if isinstance(found.get("message"), str) else ""
    message = _EMAILS_IN_TEXT.sub("<address>", message)
    message = re.sub(r"https?://\S+", "<link>", message)
    message = re.sub(r"[A-Za-z0-9_\-./+=]{32,}", "<long>", message)
    message = " ".join(_CONTROL_RE.sub("", message).split())[:160]
    return ": ".join(part for part in (status, message) if part)


# Google says "too many calls" with a 403 as well as with a 429: these words in the refusal, and only these, mean it.
TOO_FAST = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded", "RATE_LIMIT_EXCEEDED"})


def too_fast(data: bytes) -> bool:
    """Whether a 403's answer is Google's limit on how many calls we make,
    which passes by itself, and not a permission that is missing."""
    try:
        found = json.loads(data[:65536].decode("utf-8", "replace")).get("error")
    except (ValueError, AttributeError, RecursionError):
        return False
    if not isinstance(found, dict):
        return False
    said = [e.get("reason") for key in ("errors", "details") for e in (found.get(key) if isinstance(found.get(key), list) else ())
            if isinstance(e, dict)]
    return any(isinstance(reason, str) and reason in TOO_FAST for reason in said)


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
    # Where a founder drops a Claude Team data export (its conversations.json),
    # read with each call (claudeexport.py): an extension point, off when empty.
    claude_export_folder: str = ""
    # VECTOR's own Workspace seat (docs/desk.md, "Joining by the calendar"):
    # a Meet event on the business's calendars with this address among its
    # guests is joined by the desk `join_before` minutes before it starts
    # (meetjoins.py). Off when empty.
    seat: str = ""
    join_before: int = 3
    # Who missed a call (`meet.founders`): {name: (Meet user ids, invited address)}. Off when empty.
    # An id written `=<connection>` is that connection's own account, asked of Google when it is needed.
    founders: dict = field(default_factory=dict)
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
    # The files keeper (files_keeper.py; docs/google.md, "The files keeper"): off
    # unless `documents.keep`; the gateway's model it asks (the lab's own by default,
    # so a company's documents never leave the lab).
    documents_keep: bool = False
    documents_keep_model: str = DEFAULT_KEEP_MODEL
    # The archive job (files_archiver.py; docs/google.md, "The archive job"): off
    # unless `documents.archive`; how many days a file stays marked before it moves.
    documents_archive: bool = False
    documents_grace_days: int = DEFAULT_GRACE_DAYS
    # The business's source of truth for what a draft may quote (ticket 904;
    # docs/mail.md, "Prices and policies"): `mail.facts`, the founders' own
    # lines (prices, refunds, trials, guarantees). A price or a term a draft
    # names must be in these lines or in its own thread.
    facts: tuple = ()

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
        _only(meet, ("meeting_codes", "notes_folder", "claude_export_folder", "seat", "join_minutes_before", "founders"), f"{where}.meet")
        codes = meet.get("meeting_codes", [])
        if not isinstance(codes, list) or len(codes) > 10 or not all(isinstance(c, str) and _CODE_RE.fullmatch(c) for c in codes):
            raise GoogleConfigError(f"`{where}.meet.meeting_codes` lists Meet codes (abc-mnop-xyz)")
        notes_folder = meet.get("notes_folder", "")
        if not isinstance(notes_folder, str) or (notes_folder and not _ID_RE.fullmatch(notes_folder)):
            raise GoogleConfigError(f"`{where}.meet.notes_folder` is a folder's id")
        claude_export_folder = meet.get("claude_export_folder", "")
        if not isinstance(claude_export_folder, str) or (claude_export_folder and not _ID_RE.fullmatch(claude_export_folder)):
            raise GoogleConfigError(f"`{where}.meet.claude_export_folder` is a folder's id")
        seat = meet.get("seat", "")
        seat_match = _EMAIL_RE.fullmatch(seat) if isinstance(seat, str) else None
        if not isinstance(seat, str) or (seat and (seat_match is None or seat != seat.lower()
                                                   or (seat_match.group(1) not in domains and seat not in addresses))):
            raise GoogleConfigError(f"`{where}.meet.seat` is VECTOR's own seat: one lowercase address of the business's own domains")
        join_before = meet.get("join_minutes_before", 3)
        if isinstance(join_before, bool) or not isinstance(join_before, int) or not 1 <= join_before <= 15:
            raise GoogleConfigError(f"`{where}.meet.join_minutes_before` is 1 to 15")
        founders = _founders(meet.get("founders", {}), domains, addresses, f"{where}.meet.founders")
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
        _only(mail, ("read", "accounts", "conversations", "facts"), f"{where}.mail")
        if not isinstance(mail.get("read", False), bool):
            raise GoogleConfigError(f"`{where}.mail.read` is true or false")
        mail_accounts = mail.get("accounts", [])
        if not isinstance(mail_accounts, list) or len(mail_accounts) > MAX_ACCOUNTS or not all(
                isinstance(a, str) and (a == DEFAULT_ACCOUNT or ACCOUNT_RE.fullmatch(a)) for a in mail_accounts):
            raise GoogleConfigError(f"`{where}.mail.accounts` lists account names (default, or a connection's name)")
        documents = entry.get("documents", {})
        if not isinstance(documents, dict):
            raise GoogleConfigError(f"`{where}.documents` is an object")
        _only(documents, ("index", "accounts", "keep", "keep_model", "archive", "archive_grace_days"), f"{where}.documents")
        for switch in ("index", "keep", "archive"):
            if not isinstance(documents.get(switch, False), bool):
                raise GoogleConfigError(f"`{where}.documents.{switch}` is true or false")
        if (documents.get("keep") or documents.get("archive")) and not documents.get("index"):
            raise GoogleConfigError(f"`{where}.documents.keep` and `.archive` work on the index: `documents.index` must be on")
        keep_model = documents.get("keep_model", DEFAULT_KEEP_MODEL)
        if not isinstance(keep_model, str) or not _KEEP_MODEL_RE.fullmatch(keep_model):
            raise GoogleConfigError(f"`{where}.documents.keep_model` is a model's name on the gateway")
        grace = documents.get("archive_grace_days", DEFAULT_GRACE_DAYS)
        if isinstance(grace, bool) or not isinstance(grace, int) or not 1 <= grace <= 90:
            raise GoogleConfigError(f"`{where}.documents.archive_grace_days` is 1 to 90 days")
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
            customer_calendars=frozenset(customer_calendars), meeting_codes=tuple(codes), notes_folder=notes_folder,
            claude_export_folder=claude_export_folder, seat=seat, join_before=join_before, founders=founders, max_bytes=most,
            acts=frozenset(acts), outside=entry.get("outside", False), spending=entry.get("spending", False),
            pages=_pages(entry.get("pages", {}), shareable, f"{where}.pages", mail.get("read", False)),
            mail_read=mail.get("read", False), mail_accounts=tuple(dict.fromkeys(mail_accounts)),
            conversations=_conversations(mail.get("conversations", {}), f"{where}.mail.conversations"),
            page_mail_accounts=_page_mail_accounts(entry.get("pages", {}), f"{where}.pages"),
            documents_index=documents.get("index", False), documents_accounts=tuple(dict.fromkeys(documents_accounts)),
            documents_keep=documents.get("keep", False), documents_keep_model=keep_model,
            documents_archive=documents.get("archive", False), documents_grace_days=grace,
            facts=_facts(mail.get("facts", []), f"{where}.mail.facts"))
    return sites


MAX_FACTS, MAX_FACT_CHARS = 100, 300


def _facts(raw, where: str) -> tuple:
    """`mail.facts`: the founders' lines a draft may quote prices and
    policies from, at most MAX_FACTS of MAX_FACT_CHARS each."""
    if not isinstance(raw, list) or len(raw) > MAX_FACTS or not all(isinstance(f, str) and 0 < len(f.strip()) <= MAX_FACT_CHARS for f in raw):
        raise GoogleConfigError(f"`{where}` lists at most {MAX_FACTS} lines of at most {MAX_FACT_CHARS} characters: the prices and policies a draft may quote")
    return tuple(" ".join(f.split()) for f in raw)


def _founders(raw, domains, addresses, where: str) -> dict:
    """`meet.founders`, strictly: {name: {"meet_users": ["users/<id>", ...],
    "email": "<an address of the business's own>"}}, at most MAX_FOUNDERS;
    no Meet user id under two names (an identity names one founder only).
    In place of `meet_users`, `connection` names the founder's own Google
    connection here (`default` is the company's own sign-in): Google itself
    says which account that is, so no id is typed in. Kept as `=<name>`."""
    if not isinstance(raw, dict) or len(raw) > MAX_FOUNDERS:
        raise GoogleConfigError(f"`{where}` is an object of at most {MAX_FOUNDERS} founders")
    out, seen = {}, set()
    for name, entry in raw.items():
        if not isinstance(name, str) or not FOUNDER_NAME_RE.fullmatch(name) or not isinstance(entry, dict):
            raise GoogleConfigError(f"`{where}` names each founder as the session store knows them, with an object")
        _only(entry, ("meet_users", "connection", "email"), f"{where}.{name}")
        users, email = entry.get("meet_users"), entry.get("email")
        if "connection" in entry:
            connection = entry["connection"]
            if users is not None or not isinstance(connection, str) or not ACCOUNT_RE.fullmatch(connection):
                raise GoogleConfigError(f"`{where}.{name}` has `meet_users`, or the name of their own `connection`, never both")
            users = [f"={connection}"]
        if not isinstance(users, list) or not 1 <= len(users) <= 4 or not all(isinstance(u, str) and (_MEET_USER_RE.fullmatch(u) or "connection" in entry) for u in users):
            raise GoogleConfigError(f"`{where}.{name}.meet_users` lists 1 to 4 Meet user ids (users/<digits>)")
        if set(users) & seen:
            raise GoogleConfigError(f"`{where}.{name}.meet_users`: a Meet user id names one founder only")
        seen |= set(users)
        match = _EMAIL_RE.fullmatch(email) if isinstance(email, str) else None
        if match is None or email != email.lower() or (match.group(1) not in domains and email not in addresses):
            raise GoogleConfigError(f"`{where}.{name}.email` is one lowercase address of the business's own")
        out[name] = (tuple(dict.fromkeys(users)), email)
    return out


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


def free_slots(busy: list, begin: datetime, end: datetime, now: datetime, minutes: int) -> list:
    """Free times of `minutes` within the working day (MEETING_HOURS, Monday
    to Friday, in `begin`'s time zone), from an hour from now, on the half
    hour, clear of every busy span: at most SLOTS_A_DAY a day, MAX_SLOTS in
    all, earliest first. By code alone."""
    zone, step, length = begin.tzinfo, timedelta(minutes=SLOT_STEP_MINUTES), timedelta(minutes=minutes)
    earliest = now + timedelta(hours=1)
    out, day = [], begin.date()
    while day < end.date() and len(out) < MAX_SLOTS:
        if day.weekday() < 5:
            at = datetime(day.year, day.month, day.day, MEETING_HOURS[0], tzinfo=zone)
            close = datetime(day.year, day.month, day.day, MEETING_HOURS[1], tzinfo=zone)
            taken = 0
            while at + length <= close and taken < SLOTS_A_DAY and len(out) < MAX_SLOTS:
                if at >= earliest and not any(b0 < at + length and at < b1 for b0, b1 in busy):
                    out.append((at, at + length))
                    taken += 1
                    at += max(length, step)
                    continue
                at += step
        day += timedelta(days=1)
    return out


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


def _moment(value: str) -> datetime:
    """An RFC 3339 time Google answered (`2026-11-30T02:00:00.123456Z`)."""
    value = value.replace("Z", "+00:00")
    head, _dot, rest = value.partition(".")
    if _dot:
        digits = re.match(r"[0-9]*", rest).group(0)
        value = head + "." + (digits + "000000")[:6] + rest[len(digits):]
    return datetime.fromisoformat(value)


def _part_of(name) -> str | None:
    """Which part of a call a Doc Meet wrote is, by the name Meet gives it:
    "... - Transcript" is the transcript; "... - Notes by Gemini" the notes."""
    low = str(name or "").lower()
    if "transcript" in low:
        return "transcript"
    if "notes by gemini" in low or "gemini notes" in low:
        return "notes"
    return None


def _joined(calls: list) -> dict:
    """Every call of one date as one record, oldest first: each call opens
    with a line of its own, `# Call: <title> (<start>-<end>)`, so the lines
    of an earlier call keep their numbers when a later call of the same day
    is added (the wrap-up's keys are the record's lines). `calls` lists
    each one's record and account (the wrap-up's ledger)."""
    calls = sorted(calls, key=lambda c: c.get("started_at") or "")
    parts = []
    for call in calls:
        start, end = (call.get("started_at") or "")[11:16], (call.get("ended_at") or "")[11:16]
        parts.append(f"# Call: {call['title'] or call['ref']} ({start}-{end})\n\n{call['text'].strip()}\n")
    text = "\n".join(parts)
    first = calls[0]
    return {**{k: first.get(k) for k in ("date", "title", "ref", "url", "started_at", "ended_at")},
            "title": first["title"] if len(calls) == 1 else f"{len(calls)} calls",
            "updated_at": max(c.get("updated_at") or "" for c in calls), "text": text[:MAX_TEXT_CHARS], "truncated": len(text) > MAX_TEXT_CHARS,
            "documents": [d for c in calls for d in c.get("documents") or []],
            "calls": [{k: c.get(k) for k in ("record", "account", "title", "started_at", "ended_at", "attached", "outside_attendees", "sources")} for c in calls]}


def _event_codes(event: dict) -> set:
    """The Meet codes an event carries: its Meet link, its conference's
    video entry points, its conference id."""
    data = event.get("conferenceData") if isinstance(event.get("conferenceData"), dict) else {}
    links = [event.get("hangoutLink")] + [p.get("uri") for p in data.get("entryPoints") or [] if isinstance(p, dict)]
    codes = {link.rstrip("/").rsplit("/", 1)[1] for link in links if isinstance(link, str) and _MEET_LINK_RE.fullmatch(link.rstrip("/"))}
    if isinstance(data.get("conferenceId"), str) and _CODE_RE.fullmatch(data["conferenceId"]):
        codes.add(data["conferenceId"])
    return codes


def every_rule(every) -> str:
    """`every` as one RRULE line: {"weeks": 1 to 4 (1 without), "count": 2
    to 104 (no end without), "days": weekdays MO to SU (the start's own
    without)}. Refusal for anything else."""
    words = "every: {weeks: 1 to 4, count: 2 to 104, days: [MO..SU]}, each optional"
    if not isinstance(every, dict) or set(every) - {"weeks", "count", "days"}:
        raise Refusal(words)
    weeks, count, days = every.get("weeks", 1), every.get("count"), every.get("days")
    if type(weeks) is not int or weeks not in EVERY_WEEKS:
        raise Refusal(words)
    if count is not None and (type(count) is not int or not EVERY_COUNT[0] <= count <= EVERY_COUNT[1]):
        raise Refusal(words)
    if days is not None and (not isinstance(days, list) or not 1 <= len(days) <= 7 or not all(d in WEEKDAYS for d in days)):
        raise Refusal(words)
    rule = f"RRULE:FREQ=WEEKLY;INTERVAL={weeks}"
    if days:
        rule += ";BYDAY=" + ",".join(d for d in WEEKDAYS if d in days)
    return rule + (f";COUNT={count}" if count is not None else "")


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
    # The Claude Team export taken in as documents (claudeimport.py
    # ClaudeImports.docs_for): (business, start, end, title) -> [{title, url,
    # file}]. None: a call's record reads a loose conversations file only.
    claude_docs: object = None
    # What happens to an act that reaches outside with no recorded yes (outwardyes.py): recorded, or refused.
    yes: OutwardYes = field(default_factory=OutwardYes)
    # The Claude documents taken in since a time, for a job's `claude` read
    # (claudeimport.py ClaudeImports.new_since): (business, since) ->
    # [{file, fingerprint, kind, call, taken}], oldest first. None: no import.
    claude_new: object = None
    # Calls someone did not agree to have noted (callconsent.CallConsent): what Meet wrote of one is never read. None: no desk says.
    consent: object = None
    # Where each business's live view opens a page (BROKER_PAGES_VIEW): the notes on a call's event link its pages.
    views: dict = field(default_factory=dict)
    _tokens: dict = field(default_factory=dict)
    # What Google said each account's token was granted (the `scope` field of
    # its token answer), by folder: the only source of "is mail connected".
    _scopes: dict = field(default_factory=dict)
    _learn_after: dict = field(default_factory=dict)
    _space_outcomes: dict = field(default_factory=dict)   # a made Meet space's code (or Calendar's request id) -> what _meet_space did
    _keys: OrderedDict = field(default_factory=OrderedDict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _closed_kept: dict = field(default_factory=dict)   # business -> (when, closed_ids' answer, each account's part)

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

    def address_of(self, business: str, account: str = DEFAULT_ACCOUNT) -> str:
        """The address Google verified when the account was connected (the
        file `account` beside its sign-in), lower case; '' when not recorded."""
        try:
            with open(f"{self.cred_dir}/{account_folder(business, account)}/account", encoding="utf-8") as handle:
                return handle.read(320).strip().lower()
        except (OSError, UnicodeDecodeError):
            return ""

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

    def forget_token(self, business: str) -> None:
        """Drop the account's held access token, so the next call is made with
        its sign-in as it is now (callpeople.py: who the account is)."""
        with self._lock:
            self._tokens.pop(business, None)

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
              raw: bool = False, if_match: str | None = None):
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
            if if_match:
                # Only if nobody changed it since it was read (an event's etag): Google answers 412 otherwise.
                headers["If-Match"] = if_match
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
            detail = google_detail(data) if status in (400, 403) else ""
            if status == 403 and ("insufficient" in text.lower() or "SCOPE_INSUFFICIENT" in text):
                raise GoogleError("scope_missing", status, detail)
            if status == 404:
                raise GoogleError("not_found", status)
            if status == 403 and too_fast(data):
                raise GoogleError("google_busy", status, detail)
            if status == 403:
                raise GoogleError("forbidden", status, detail)
            if status == 400:
                raise GoogleError("google_refused", status, detail)
            if status == 409:
                raise GoogleError("conflict", status)
            if status == 412:
                raise GoogleError("changed_meanwhile", status)
            if status == 429:
                raise GoogleError("google_busy", status)
            raise GoogleError("google_unavailable", status)
        raise GoogleError("consent_needed", 401)

    # -------------------------------------------------------- where a file is

    def _meta(self, business: str, site: GoogleSite, file_id: str) -> dict:
        params = {"fields": FILE_FIELDS + ",owners(emailAddress)", "supportsAllDrives": "true"}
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
        return inside and not self._closed(business, meta, cache), customer

    # -- folders closed by their name

    def _pages(self, folder: str, params: dict):
        """Every file of a Drive listing, page by page; more than MAX_CLOSED_PAGES is an error, never a short answer."""
        token = None
        for _page in range(MAX_CLOSED_PAGES):
            answer = self._call(folder, "GET", f"{DRIVE}/files", {"pageSize": "1000", "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
                                                                  "corpora": "allDrives", **params, **({"pageToken": token} if token else {})})
            yield from (m for m in answer.get("files") or [] if isinstance(m, dict) and isinstance(m.get("id"), str))
            token = answer.get("nextPageToken")
            if not token:
                return
        raise GoogleError("too_many_files")

    def _closed_in(self, folder: str) -> tuple:
        """(ids closed, every folder seen) in what one account sees: the
        folders closed by their name, every folder and file under them
        however deep, and what a shortcut in them points to."""
        names, under = {}, {}
        for meta in self._pages(folder, {"q": f"mimeType = '{FOLDER}' and trashed = false", "fields": "nextPageToken,files(id,name,mimeType,parents)"}):
            if meta.get("mimeType") == FOLDER:
                names[meta["id"]] = str(meta.get("name") or "")
                for parent in meta.get("parents") or []:
                    under.setdefault(parent, set()).add(meta["id"])
        closed, todo = set(), [f for f, name in names.items() if secretpaths.closed_folder(name)]
        while todo:
            level = [f for f in dict.fromkeys(todo) if f not in closed and _ID_RE.fullmatch(f)]
            closed.update(level)
            todo = [child for f in level for child in under.get(f, ())]
            for start in range(0, len(level), 20):
                batch = level[start:start + 20]
                for meta in self._pages(folder, {"q": "(" + " or ".join(f"'{f}' in parents" for f in batch) + ") and trashed = false",
                                                 "fields": "nextPageToken,files(id,mimeType,parents,shortcutDetails(targetId,targetMimeType))"}):
                    if not set(meta.get("parents") or []) & set(batch):
                        continue
                    to = meta.get("shortcutDetails") or {}
                    if meta.get("mimeType") == FOLDER:
                        todo.append(meta["id"])
                        continue
                    closed.add(meta["id"])
                    if isinstance(to.get("targetId"), str):
                        (todo.append if to.get("targetMimeType") == FOLDER else closed.add)(to["targetId"])
        return frozenset(closed), frozenset(names)

    def closed_ids(self, business: str) -> tuple:
        """(closed ids, every folder seen, sure): `_closed_in` over every
        account the business connected. A file shared straight out of a
        closed folder is so closed for the account it was shared with,
        which cannot see the folder it is in. Kept CLOSED_SECONDS. `sure` is
        False while an account could not be looked through and never was."""
        now = self.monotonic()
        with self._lock:
            held = self._closed_kept.get(business)
        if held is not None and now - held[0] < CLOSED_SECONDS:
            return held[1]
        before = held[2] if held is not None else {}
        per, sure = {}, True
        for account in self.accounts(business):
            if not self.signed_in(business, account):
                continue
            try:
                per[account] = self._closed_in(account_folder(business, account))
            except GoogleError:
                if account in before:
                    per[account] = before[account]   # what was closed stays closed
                else:
                    sure = False
        found = (frozenset().union(*(c for c, _f in per.values())), frozenset().union(*(f for _c, f in per.values())), sure)
        with self._lock:
            self._closed_kept[business] = (now, found, per)
        return found

    def _closed(self, folder: str, meta: dict, cache: dict) -> bool:
        """Is this in a folder closed by its name, or such a folder, or a
        shortcut to either? A folder made since the kept list is looked up.
        One whose folder this account does not see is closed while some
        connected account could not be asked."""
        if meta.get("mimeType") == FOLDER and secretpaths.closed_folder(str(meta.get("name") or "")):
            return True
        closed, known, sure = self.closed_ids(folder.split("@", 1)[0])
        if meta.get("id") in closed or (meta.get("shortcutDetails") or {}).get("targetId") in closed:
            return True
        seen, todo, placed, names = set(), list(meta.get("parents") or []), False, cache.setdefault("names", {})
        while todo:
            at = todo.pop()
            if at in closed:
                return True
            if not isinstance(at, str) or at in seen or not _ID_RE.fullmatch(at):
                continue
            seen.add(at)
            if len(seen) > MAX_DEPTH:
                return True    # deeper than anyone looks: not known to be open
            if at in known:
                placed = True
                continue
            if at not in names:
                try:
                    found = self._call(folder, "GET", f"{DRIVE}/files/{at}", {"fields": "id,name,parents", "supportsAllDrives": "true"})
                    names[at] = (str(found.get("name") or ""), found.get("parents") or [])
                except GoogleError as error:
                    if error.reason not in ("not_found", "forbidden"):
                        raise
                    names[at] = None
            if names[at] is None:
                continue
            placed = True
            if secretpaths.closed_folder(names[at][0]):
                return True
            todo.extend(names[at][1])
        return not placed and not sure

    def _founders_own(self, business: str) -> frozenset:
        """The addresses of the accounts beside the default one: a founder's own, whose files are the owners' alone."""
        out = set()
        for account in self.accounts(business):
            if account != DEFAULT_ACCOUNT:
                out.add(self.address_of(business, account))
        return frozenset(out - {""})

    def _target(self, business: str, site: GoogleSite, file_id: str, cache: dict) -> tuple:
        """A file an act or a read names: (meta, customer). Outside `within`
        is refused, and so is a file named like a credential's: no read and
        no act (a copy or a new name would be the way around a refused read)."""
        meta = self._meta(business, site, file_id)
        inside, customer = self._place(business, site, meta, cache)
        if not inside:
            raise Refusal(CLOSED_REFUSAL if self._closed(business, meta, cache) else "file_id: outside the folders this business works in")
        if credential_named(meta):
            raise Refusal(CREDENTIAL_REFUSAL)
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
                and meta["webViewLink"].startswith("https://") else None, "trashed": meta.get("trashed") is True, "customer_data": customer,
                "credential": credential_named(meta)}

    def sharing(self, business: str, account: str, file_id: str) -> dict | None:
        """Who a file is shared with, from Drive's metadata alone (never a
        word of the file): {shared, people: [{who, role}], anyone, domains},
        or None when Google does not show it to this account. For the
        coordinator's list of files named like a credential's; nothing keeps it."""
        if not isinstance(file_id, str) or not _ID_RE.fullmatch(file_id):
            return None
        try:
            self.site_for(business, account)
            meta = self._call(account_folder(business, account), "GET", f"{DRIVE}/files/{file_id}",
                              {"fields": "id,shared,permissions(type,role,emailAddress,domain)", "supportsAllDrives": "true"})
        except (GoogleError, Refusal):
            return None
        listed = meta.get("permissions") if isinstance(meta, dict) else None
        if not isinstance(listed, list):
            return None
        found = [p for p in listed if isinstance(p, dict)]
        return {"shared": meta.get("shared") is True,
                "people": [{"who": _line(p.get("emailAddress"), 254), "role": _line(p.get("role"), 20)} for p in found if p.get("type") in ("user", "group")][:50],
                "anyone": next((_line(p.get("role"), 20) for p in found if p.get("type") == "anyone"), None),
                "domains": [{"domain": _line(p.get("domain"), 253), "role": _line(p.get("role"), 20)} for p in found if p.get("type") == "domain"][:10]}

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
        if what == "free_slots":
            _only_args(args, ("days", "from", "minutes", "calendars"))
            minutes = args.get("minutes", 30)
            if isinstance(minutes, bool) or not isinstance(minutes, int) or not MEETING_MINUTES[0] <= minutes <= MEETING_MINUTES[1]:
                raise Refusal(f"minutes: a whole number from {MEETING_MINUTES[0]} to {MEETING_MINUTES[1]}")
            if isinstance(args.get("days", 7), int) and not isinstance(args.get("days", 7), bool) and args.get("days", 7) > MAX_SLOT_DAYS:
                raise Refusal(f"days: at most {MAX_SLOT_DAYS} for free slots")
            done, unread = self._each(business, accounts, lambda who, account, site: self.busy(who, site, args))
            site = self.sites[business]
            begin, end = done[0][1]["from"], done[0][1]["to"]
            busy = sorted(b for _account, answer in done for b in answer["busy"])
            slots = free_slots(busy, begin, end, datetime.fromtimestamp(self.clock(), ZoneInfo(site.time_zone)), minutes)
            return {"from": begin.isoformat(), "to": end.isoformat(), "time_zone": site.time_zone, "minutes": minutes,
                    "slots": [{"start": a.isoformat(), "end": b.isoformat()} for a, b in slots], **({"unread": unread} if unread else {})}
        if what == "calendar":
            _only_args(args, ("days", "from", "calendars", "calls"))
            if "calls" in args:
                # Only the business's own calls (calls_ahead): what a job started before a call reads to find its event.
                if args["calls"] is not True or "calendars" in args:
                    raise Refusal("calls: true, without calendars")
                begin, end = self._window(self.sites[business], args)
                return {"from": begin.isoformat(), "to": end.isoformat(), "time_zone": self.sites[business].time_zone,
                        "events": self.calls_ahead(business, begin, end, accounts)}
            done, unread = self._each(business, accounts, lambda who, account, site: self.calendar(who, site, args, account))
            return self._merged_calendar(done, unread)
        if what == "files":
            _only_args(args, ("folder", "name", "limit", "words"))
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
            if len(done) > 1 and args.get("words") is None:
                # Newest first over every account: until 2026-12-16 the first account's files came first, and a full
                # page of them hid every other account.
                files.sort(key=lambda f: f.get("modified") or "", reverse=True)
            return {"files": files[:limit], **({"unread": unread} if unread else {})}
        if what == "file":
            _only_args(args, ("file_id",))
            file_id = _need(args, "file_id", str, pattern=_ID_RE)
            return self._first(business, accounts, lambda who, account, site: {"file": dict(self.file(who, site, file_id)["file"], account=account)})
        if what == "calls":
            _only_args(args, ("since", "until"))
            since, until = args.get("since"), args.get("until", "")
            if not isinstance(since, str) or not _DATE_RE.fullmatch(since):
                raise Refusal("since: YYYY-MM-DD")
            if not isinstance(until, str) or (until and not _DATE_RE.fullmatch(until)):
                raise Refusal("until: YYYY-MM-DD or empty")
            done, unread = self._each(business, accounts, lambda who, account, site: self.calls(who, site, since, until))
            # One call, seen by several accounts: the view with the most written
            # parts, on the account that can read them (its organiser's). Until
            # 2026-12-08 the first account's view won, `default` first, and a
            # founder's call the admin account also listed showed no parts.
            rank = {"ready": 2, "pending": 1}
            best: dict = {}
            for account, listed in done:
                for call in listed:
                    # Then, nothing written on any, the view that saw people join (the organiser's).
                    score = (sum(rank.get(call.get(part), 0) for part in ("notes", "transcript")), call.get("participants") or 0)
                    if call["record"] not in best or score > best[call["record"]][0]:
                        best[call["record"]] = (score, dict(call, account=account))
            calls = sorted((call for _score, call in best.values()), key=lambda c: c["started_at"])
            return {"calls": calls[-MAX_CALLS:], **({"unread": unread} if unread else {})}
        if what == "meeting":
            _only_args(args, ("date", "record", "every"))
            when, record, every = args.get("date", ""), args.get("record", ""), args.get("every", False)
            if not isinstance(when, str) or (when and not _DATE_RE.fullmatch(when)):
                raise Refusal("date: YYYY-MM-DD or empty")
            if not isinstance(record, str) or (record and not _RECORD_ID_RE.fullmatch(record)):
                raise Refusal("record: a conference record's id")
            if not isinstance(every, bool) or (every and (record or not when)):
                raise Refusal("every: true or false, with a date and no record")
            if every:
                done, unread = self._each(business, accounts, lambda who, account, site: self.meeting(who, site, when, every=True))
                seen, calls = set(), []
                for account, answer in done:
                    for call in answer["every"]:
                        key = call.get("record") or call["ref"]
                        if key not in seen:
                            seen.add(key)
                            calls.append(dict(call, account=account))
                listed = [{k: c.get(k) for k in ("date", "title", "ref", "url", "started_at", "documents", "account")} for c in calls]
                meeting = dict(_joined(calls), account=calls[0]["account"]) if calls else None
                return {"meeting": meeting, "meetings": listed, **({"unread": unread} if unread else {})}
            done, unread = self._each(business, accounts, lambda who, account, site: self.meeting(who, site, when, record=record))
            # Meet lists only the calls an account organised: each account's
            # newest call, the newest of all in full.
            found = sorted(((account, record) for account, record in done if record), key=lambda pair: pair[1].get("started_at") or pair[1]["date"],
                           reverse=True)
            calls = [{**{k: record.get(k) for k in ("date", "title", "ref", "url", "started_at", "documents")}, "account": account} for account, record in found]
            meeting = dict(found[0][1], account=found[0][0]) if found else None
            return {"meeting": meeting, "meetings": calls, **({"unread": unread} if unread else {})}
        if what == "claude":
            # The Claude conversations and artifacts list taken in as the
            # company's documents (claudeimport.py) since `since`, oldest
            # first, each read as a `file` is: inside the business's
            # folders, never one marked as customer data.
            _only_args(args, ("since",))
            since = args.get("since", "")
            if not isinstance(since, str) or (since and not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", since)):
                raise Refusal("since: YYYY-MM-DDTHH:MM:SSZ or empty")
            if self.claude_new is None:
                raise Refusal("claude: this business takes in no Claude export")
            listed = self.claude_new(business.split("@", 1)[0], since)
            docs = []
            for entry in listed[:MAX_CLAUDE_READS]:
                try:
                    found = self._first(business, accounts, lambda who, account, site, wanted=entry["file"]: {"file": self.file(who, site, wanted)["file"]})
                except (Refusal, GoogleError) as error:
                    docs.append({"id": entry["file"], "read": False, "why": str(getattr(error, "why", "") or getattr(error, "reason", "") or "unread")[:80]})
                    continue
                docs.append({**found["file"], "read": True, "fingerprint": entry["fingerprint"], "kind": entry["kind"], "call": entry.get("call"),
                             "taken": entry["taken"]})
            return {"docs": docs, "waiting": max(0, len(listed) - MAX_CLAUDE_READS)}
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

    def busy(self, business: str, site: GoogleSite, args: dict) -> dict:
        """The busy times of the business's calendars (or those `calendars`
        names) over the window, from Google's free/busy: times only, never an
        event's title or guests, customer calendars' too."""
        begin, end = self._window(site, args)
        names = args.get("calendars") or list(site.calendars)
        if not isinstance(names, list) or not all(isinstance(n, str) and n in site.calendars for n in names):
            raise Refusal("calendars: names this business configured")
        return self._busy(business, site, begin, end, [site.calendars[n] for n in dict.fromkeys(names)])

    def own_free_times(self, business: str, account: str, day: str, days: int, minutes: int) -> dict:
        """Free times on the account's own calendar (a founder's ask from the
        app, MeetingDesk below), by the same rule as the `free_slots` read."""
        site = self.site_for(business, account)
        begin, end = self._window(site, {"from": day, "days": days})
        try:
            busy = self._busy(account_folder(business, account), site, begin, end, [OWN_CALENDAR])["busy"]
        except GoogleError as error:
            self._noted(business, account, error.reason)
            raise
        self._noted(business, account, None)
        slots = free_slots(sorted(busy), begin, end, datetime.fromtimestamp(self.clock(), ZoneInfo(site.time_zone)), minutes)
        return {"slots": [{"start": a.isoformat(), "end": b.isoformat()} for a, b in slots], "time_zone": site.time_zone}

    def _busy(self, business: str, site: GoogleSite, begin: datetime, end: datetime, ids: list) -> dict:
        answer = self._call(business, "POST", f"{CALENDAR}/freeBusy", None,
                            {"timeMin": begin.isoformat(), "timeMax": end.isoformat(), "timeZone": site.time_zone, "items": [{"id": i} for i in ids]})
        busy = []
        for calendar_id in ids:
            found = ((answer.get("calendars") or {}).get(calendar_id) or {}) if isinstance(answer, dict) else {}
            if found.get("errors"):
                raise GoogleError("calendar_unreadable")
            for span in found.get("busy") or []:
                try:
                    busy.append((datetime.fromisoformat(str(span["start"]).replace("Z", "+00:00")),
                                 datetime.fromisoformat(str(span["end"]).replace("Z", "+00:00"))))
                except (KeyError, TypeError, ValueError):
                    raise GoogleError("bad_answer") from None
        return {"from": begin, "to": end, "busy": busy}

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
                                "title": event["title"][:120], "kind": "call" if event.get("call") else "event", "calendar": name,
                                **self._call_flags(site, event)})
        return sorted(out, key=lambda e: e["start"])[:MAX_EVENTS]

    def calls_ahead(self, business: str, start: datetime, end: datetime, accounts=None) -> list:
        """The business's own calls between `start` and `end`, found by what
        names them, never by whose calendar is shareable (docs/schedules.md,
        "Before a call"): a Meet event whose code is one of the founders'
        calls (`meet.meeting_codes`) or that VECTOR's seat (`meet.seat`) is
        on, on any calendar the business configured, through each of its
        connections (or `accounts`), so a call a founder organises on his own
        calendar is found through his own connection without that calendar
        being shareable. Every other event read is dropped here: it leaves
        the broker in no answer, no log and no store. Each call: its id, start
        and end, the configured calendar's name, the account and whether that
        account's copy is the organiser's (`organizer`), and the flags; never
        a title, a guest, a link or a description. Each account's copy of a
        call once, the organiser's copy first: the others stay, so a job can
        still write through a seat the organiser gave edit rights when the
        organiser is not connected. A business with neither a code nor a
        seat reads nothing."""
        site = self.sites[business]
        if not site.meeting_codes and not str(getattr(site, "seat", "") or ""):
            return []
        found: dict = {}
        for account in tuple(accounts or self.accounts(business)):
            if not self.signed_in(business, account):
                continue
            try:
                sited = self.site_for(business, account)
            except GoogleError as error:
                self._noted(business, account, error.reason)
                continue
            for name, calendar_id in sited.calendars.items():
                if name in sited.customer_calendars:
                    continue
                try:
                    raws = self._events(account_folder(business, account), calendar_id, start, end)
                except GoogleError as error:
                    # A connection sees its own `primary` and what is shared with it.
                    if error.reason not in ("not_found", "forbidden"):
                        self._noted(business, account, error.reason)
                    continue
                for raw in raws:
                    event = self._event(sited, name, raw, False)
                    if not event or event.get("private") or not event.get("call") or event["all_day"]:
                        continue
                    flags = self._call_flags(site, event)
                    if not (flags["seat"] or flags["founders"]):
                        continue
                    organizer = (raw.get("organizer") or {}).get("self") is True
                    held = found.get((event["id"], account))
                    if held is None or (organizer and not held["organizer"]):
                        found[(event["id"], account)] = {"id": event["id"], "start": event["start"], "end": event["end"], "all_day": False, "kind": "call",
                                              "calendar": name, "account": account, "organizer": organizer, **flags}
        return sorted(found.values(), key=lambda e: (e["start"], not e["organizer"], e["account"] != DEFAULT_ACCOUNT))[:MAX_EVENTS]

    @staticmethod
    def _call_flags(site: GoogleSite, event: dict) -> dict:
        """What a job started before a call needs of an event, as flags
        (docs/schedules.md, "Before a call"): `seat`, VECTOR's own seat
        (`meet.seat`) is a guest and has not declined; `founders`, its Meet
        code is one of the founders' calls (`meet.meeting_codes`); `outside`,
        it has a guest from outside the business. Never an address."""
        seat = str(getattr(site, "seat", "") or "").lower()
        invited = bool(seat) and any(p.get("email") == seat and p.get("response") != "declined" for p in event.get("attendees") or [])
        code = str(event.get("meet") or "").rsplit("/", 1)[-1].lower()
        return {"seat": invited, "founders": bool(code) and code in {c.lower() for c in site.meeting_codes},
                "outside": (event.get("outside_attendees") or 0) > 0}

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
        if args.get("words") is not None:
            # Words in the file's text, its name or its description (Drive's `fullText contains`).
            words = _need(args, "words", str, 100)
            query.append("fullText contains '" + words.replace("\\", "\\\\").replace("'", "\\'") + "'")
        params = {"q": " and ".join(query), "pageSize": str(limit), "fields": "files(" + FILE_FIELDS + ",owners(emailAddress))", "supportsAllDrives": "true",
                  "includeItemsFromAllDrives": "true", "orderBy": "modifiedTime desc"}
        if args.get("words") is not None:
            del params["orderBy"]   # Drive sorts a `fullText` search by relevance and refuses another order
        if site.customer_labels:
            params["includeLabels"] = ",".join(sorted(site.customer_labels))
        answer = self._call(business, "GET", f"{DRIVE}/files", params)
        out = []
        for meta in answer.get("files") or []:
            if not isinstance(meta, dict) or not isinstance(meta.get("id"), str):
                continue
            inside, customer = self._place(business, site, meta, cache)
            if inside and args.get("words") is not None and credential_named(meta):
                continue   # a search by words would say what is in it
            if inside and (call_note_named(meta) or (meta.get("mimeType") == FOLDER and secretpaths.call_folder(str(meta.get("name") or "")))):
                continue   # the owners' alone: no list or search names one, nor the folder named after its call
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
            founders = self._founders_own(business) if account == DEFAULT_ACCOUNT else frozenset()
            params = {"q": f"trashed = false and mimeType != '{FOLDER}' and modifiedTime >= '{since}'", "pageSize": str(limit),
                      "fields": "nextPageToken,files(" + FILE_FIELDS + ",createdTime,owners(emailAddress))", "supportsAllDrives": "true",
                      "includeItemsFromAllDrives": "true", "corpora": "allDrives", "orderBy": "modifiedTime"}
            if site.customer_labels:
                params["includeLabels"] = ",".join(sorted(site.customer_labels))
            out: list = []
            # A page Drive filled, less what is left out here, is not the end: the caller takes fewer than `limit` as all there is.
            for _page in range(MAX_CLOSED_PAGES):
                answer = self._call(folder, "GET", f"{DRIVE}/files", params)
                out += self._index_entries(folder, site, answer.get("files") or [], cache, founders)
                if len(out) >= limit or not answer.get("nextPageToken"):
                    break
                params["pageToken"] = answer["nextPageToken"]
        except GoogleError as error:
            self._noted(business, account, error.reason)
            raise
        self._noted(business, account, None)
        return out

    def _index_entries(self, folder: str, site: GoogleSite, found: list, cache: dict, founders: frozenset = frozenset()) -> list:
        """Drive's answer as the index's entries: the desk's usual answer (a
        customer-marked one without its name) with `shared_drive`, its first
        parent folder (`parent`), whether it is a folder and when it was made.
        Never outside `within`, in a folder closed by its name, or a founder's own (`founders`)."""
        out = []
        for meta in found:
            if not isinstance(meta, dict) or not isinstance(meta.get("id"), str) or not _ID_RE.fullmatch(meta["id"]):
                continue
            # A founder's own file the company's account sees because it was shared: the founder's account lists it, for
            # owners alone. Listed here too, every member would see it.
            if any(isinstance(o, dict) and str(o.get("emailAddress") or "").lower() in founders for o in meta.get("owners") or []):
                continue
            inside, customer = self._place(folder, site, meta, cache)
            if not inside:
                continue
            parent = next((p for p in meta.get("parents") or [] if isinstance(p, str) and _ID_RE.fullmatch(p)), None)
            created = meta.get("createdTime")
            out.append(dict(self._file_answer(meta, customer), shared_drive=bool(meta.get("driveId")), parent=parent,
                            folder=meta.get("mimeType") == FOLDER, created=created if isinstance(created, str) else None))
        return out

    def listing(self, business: str, account: str, page_token: str | None = None) -> tuple:
        """The documents index's daily full listing (documents_reporter.py):
        (one page of every file and folder the account can reach, at most
        LIST_PAGE, in every drive; the next page's token or None). Never a
        trashed file, never outside `within`; a customer-marked one without
        its name, as `recent`. Raises GoogleError (noted) or Refusal."""
        if page_token is not None and not (isinstance(page_token, str) and _PAGE_TOKEN_DRIVE_RE.fullmatch(page_token)):
            raise Refusal("page_token: Drive's own")
        try:
            site = self.site_for(business, account)
            folder, cache = account_folder(business, account), {}
            params = {"q": "trashed = false", "pageSize": str(LIST_PAGE), "fields": "nextPageToken,files(" + FILE_FIELDS + ",createdTime,owners(emailAddress))",
                      "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", "corpora": "allDrives", "orderBy": "folder,modifiedTime desc"}
            if page_token:
                params["pageToken"] = page_token
            if site.customer_labels:
                params["includeLabels"] = ",".join(sorted(site.customer_labels))
            answer = self._call(folder, "GET", f"{DRIVE}/files", params)
            out = self._index_entries(folder, site, answer.get("files") or [], cache,
                                      self._founders_own(business) if account == DEFAULT_ACCOUNT else frozenset())
        except GoogleError as error:
            self._noted(business, account, error.reason)
            raise
        self._noted(business, account, None)
        following = answer.get("nextPageToken")
        return out, following if isinstance(following, str) and _PAGE_TOKEN_DRIVE_RE.fullmatch(following) else None

    def excerpt(self, business: str, account: str, file_id: str, most: int) -> str | None:
        """The files keeper's read (files_keeper.py): the first `most`
        characters of a file the desk reads as text (Docs, Sheets, Slides,
        plain text), or None: customer-marked, named like a secret's file
        (secretpaths.py), in the trash, outside `within`, another kind, too
        large, or Google refused. Never raises."""
        if not isinstance(file_id, str) or not _ID_RE.fullmatch(file_id):
            return None
        try:
            site = self.site_for(business, account)
            folder = account_folder(business, account)
            meta, customer = self._target(folder, site, file_id, {})
            if customer or meta.get("trashed") or not (meta.get("mimeType") in EXPORTS or meta.get("mimeType") in TEXT_TYPES):
                return None
            text, _truncated = self._text_of(folder, site, meta)
        except (GoogleError, Refusal):
            return None
        return text[:most]

    def archive_folder(self, business: str, account: str, name: str) -> str:
        """The account's archive folder (files_archiver.py): a folder named
        `name` at the top of its My Drive, made there when it has none. Its
        id. Raises Refusal (a business narrowed to named folders has no top
        to put it in) or GoogleError."""
        if not isinstance(name, str) or not ARCHIVE_NAME_RE.fullmatch(name):
            raise Refusal("name: the archive folder's name")
        site = self.site_for(business, account)
        if site.narrowed:
            raise Refusal("within: this business works in named folders only; its archive folder is not made at the top")
        folder = account_folder(business, account)
        escaped = name.replace("\\", "\\\\").replace("'", "\\'")
        found = self._call(folder, "GET", f"{DRIVE}/files", {"q": f"name = '{escaped}' and mimeType = '{FOLDER}' and 'root' in parents and trashed = false",
                                                             "pageSize": "10", "fields": "files(id,name,mimeType,parents)", "corpora": "user"})
        for meta in found.get("files") or []:
            if isinstance(meta, dict) and meta.get("name") == name and meta.get("mimeType") == FOLDER and _ID_RE.fullmatch(str(meta.get("id") or "")):
                return meta["id"]
        made = self._call(folder, "POST", f"{DRIVE}/files", {"supportsAllDrives": "true", "fields": "id,name,mimeType"},
                          {"name": name, "mimeType": FOLDER, "parents": ["root"]})
        if not isinstance(made, dict) or not _ID_RE.fullmatch(str(made.get("id") or "")):
            raise GoogleError("not_json")
        return made["id"]

    def in_closed_folder(self, business: str, account: str, file_id: str) -> bool:
        """Is a file in a folder closed by its name (`_closed`), asked of
        Drive now? For a row the index held before its folder was closed.
        Raises GoogleError or Refusal: the caller then leaves the file alone."""
        if not isinstance(file_id, str) or not _ID_RE.fullmatch(file_id):
            raise Refusal("file_id: not an id")
        site, folder = self.site_for(business, account), account_folder(business, account)
        return self._closed(folder, self._meta(folder, site, file_id), {})

    def thumbnail(self, business: str, account: str, file_id: str, cache: dict | None = None) -> tuple | None:
        """A Drive file's own small preview, for Company Files (files_thumbs.py):
        ("image/png" | "image/jpeg" | "image/webp", bytes of at most
        THUMB_MAX_BYTES), ("none", b"") when Drive has none, or None when it
        is not to have one here: customer-marked, named like a credential's
        or a call's notes, in a folder closed by its name, outside `within`,
        trashed or a folder. Drive's `thumbnailLink` is fetched with the
        account's own token, from Google's image host alone
        (THUMB_HOST_RE), never following a redirect. Raises GoogleError."""
        if not isinstance(file_id, str) or not _ID_RE.fullmatch(file_id):
            return None
        site, folder, cache = self.site_for(business, account), account_folder(business, account), {} if cache is None else cache
        try:
            meta, customer = self._target(folder, site, file_id, cache)
        except Refusal:
            return None
        if customer or meta.get("trashed") or meta.get("mimeType") == FOLDER or secretpaths.call_note(meta.get("name")):
            return None
        found = self._call(folder, "GET", f"{DRIVE}/files/{file_id}", {"fields": "id,hasThumbnail,thumbnailLink", "supportsAllDrives": "true"})
        link = found.get("thumbnailLink") if isinstance(found, dict) else None
        if not isinstance(link, str) or not found.get("hasThumbnail", True):
            return ("none", b"")
        parts = urllib.parse.urlsplit(link)
        if parts.scheme != "https" or not THUMB_HOST_RE.fullmatch(parts.hostname or ""):
            return ("none", b"")
        for size in THUMB_SIZES:
            url = re.sub(r"=s[0-9]{2,4}$", f"=s{size}", link) if re.search(r"=s[0-9]{2,4}$", link) else link
            try:
                status, heads, data = self.send("GET", url, {"Authorization": f"Bearer {self._token(folder)}", "Accept": "image/*",
                                                             "User-Agent": "agent-broker"}, None, CALL_SECONDS)
            except (OSError, ValueError) as error:
                raise GoogleError("google_unavailable") from error
            if status == 404:
                return ("none", b"")
            if status != 200:
                raise GoogleError("google_unavailable" if status >= 500 or status == 429 else "google_refused", status)
            kind = next((k for k, magic in THUMB_MAGIC.items() if data.startswith(magic) and (k != "image/webp" or data[8:12] == b"WEBP")), None)
            if kind is None:
                return ("none", b"")
            if len(data) <= THUMB_MAX_BYTES:
                return (kind, data)
        return ("none", b"")

    def archive_check(self, business: str, account: str, file_id: str, archive: str | None = None) -> dict:
        """What the archive job would do with one file, changing nothing:
        {result: move | skipped | refused, reason, from}. The job's move
        starts here, so the list a person reads first and the moves are one
        set of rules. Skipped: a folder, a file on a shared drive, one the
        account does not own, one in the trash, customer-marked, outside
        `within`, named like a credential's, in a folder closed by its name,
        already there, or gone. Never raises."""
        if not isinstance(file_id, str) or not _ID_RE.fullmatch(file_id) or (archive is not None and (not isinstance(archive, str) or not _ID_RE.fullmatch(archive))):
            return {"result": "refused", "reason": "not_an_id", "from": None}
        folder = account_folder(business, account)
        try:
            site = self.site_for(business, account)
            params = {"fields": FILE_FIELDS + ",ownedByMe", "supportsAllDrives": "true"}
            if site.customer_labels:
                params["includeLabels"] = ",".join(sorted(site.customer_labels))
            meta = self._call(folder, "GET", f"{DRIVE}/files/{file_id}", params)
            if not isinstance(meta, dict) or meta.get("id") != file_id:
                return {"result": "refused", "reason": "not_json", "from": None}
            inside, customer = self._place(folder, site, meta, {})
            parents = [p for p in meta.get("parents") or [] if isinstance(p, str) and _ID_RE.fullmatch(p)]
            old = ",".join(parents) or None
            why = ("closed_folder" if self._closed(folder, meta, {}) else "outside_within" if not inside else "customer_data" if customer else "trashed" if meta.get("trashed")
                   else "folder" if meta.get("mimeType") == FOLDER else "credential" if credential_named(meta) else "shared_drive" if meta.get("driveId")
                   else "not_owned" if meta.get("ownedByMe") is not True else "already_archived" if archive is not None and archive in parents else "")
            return {"result": "skipped", "reason": why, "from": old} if why else {"result": "move", "reason": None, "from": old}
        except Refusal as refusal:
            return {"result": "refused", "reason": str(refusal)[:80], "from": None}
        except GoogleError as error:
            self._noted(business, account, error.reason)
            return {"result": "skipped" if error.reason == "not_found" else "refused", "reason": error.reason[:80], "from": None}

    def archive_move(self, business: str, account: str, file_id: str, archive: str) -> dict:
        """One move into the archive folder (files_archiver.py), after
        `archive_check`: {result: moved | skipped | refused, reason, from}. A
        move only: its parents change, nothing else; never the trash, never a
        delete. Never raises."""
        found = self.archive_check(business, account, file_id, archive)
        if found["result"] != "move":
            return found
        old = found["from"]
        try:
            self._call(account_folder(business, account), "PATCH", f"{DRIVE}/files/{file_id}",
                       {"supportsAllDrives": "true", "fields": "id,parents", "addParents": archive, **({"removeParents": old} if old else {})}, {})
        except GoogleError as error:
            self._noted(business, account, error.reason)
            return {"result": "skipped" if error.reason == "not_found" else "refused", "reason": error.reason[:80], "from": None}
        self._noted(business, account, None)
        return {"result": "moved", "reason": None, "from": old}

    def _text_of(self, business: str, site: GoogleSite, meta: dict) -> tuple:
        """(text, truncated) of a file a job may read whole; never one named like a credential's, and never
        what Meet wrote of a call someone did not agree to have noted (callconsent.py)."""
        if credential_named(meta):
            raise Refusal(CREDENTIAL_REFUSAL)
        if self.consent is not None:
            # Which files are such a call's is learnt when one named like a call's notes is asked for; a renamed one stays withheld.
            for record in self.consent.unlearnt(business) if call_note_named(meta) or _part_of(meta.get("name")) else []:
                self._withhold(business, site, record)
            if self.consent.withheld(business, meta["id"]):
                raise Refusal("file_id: Meet's notes of a call that someone in it did not agree to have noted; nobody reads it here")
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
        return {"file": {**self._file_answer(meta), "text": text, "truncated": truncated,
                         **({"call_note": True} if call_note_named(meta) else {})}}

    # -------------------------------------------------------- meetings

    def _records(self, business: str, site: GoogleSite, start: datetime, end: datetime) -> list:
        """The ended conference records the account organised that started in
        [start, end), oldest first, at most MAX_CALLS. The filter is Meet's
        documented grammar only (conferenceRecords.list: `start_time>=` and
        `start_time<=` joined by AND, `space.meeting_code = "..."`): Google
        answered `start_time<`, `end_time IS NOT NULL` and an OR group with
        400 (2026-12-01 to 12-08, every NORTHWIND wrap-up). A call still on
        (no `endTime`) is left out here, by code. One list per meeting code."""
        utc = lambda moment: moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"  # noqa: E731
        window = f'start_time>="{utc(start)}" AND start_time<="{utc(end - timedelta(milliseconds=1))}"'
        filters = [f'space.meeting_code = "{code}" AND {window}' for code in site.meeting_codes] or [window]
        found: dict = {}
        for condition in filters:
            token = None
            for _page in range(MEET_PAGES):
                params = {"filter": condition, "pageSize": "100", **({"pageToken": token} if token else {})}
                answer = self._call(business, "GET", f"{MEET}/conferenceRecords", params)
                for record in answer.get("conferenceRecords") or []:
                    if (isinstance(record, dict) and isinstance(record.get("name"), str) and _RECORD_NAME_RE.fullmatch(record["name"])
                            and _TIME_RE.fullmatch(str(record.get("startTime") or "")) and _TIME_RE.fullmatch(str(record.get("endTime") or ""))):
                        found[record["name"]] = record
                token = answer.get("nextPageToken")
                if not isinstance(token, str) or not token:
                    break
        return sorted(found.values(), key=lambda r: r["startTime"])[-MAX_CALLS:]

    # -- a call started on the spot (docs/google.md, "A call started on the spot")

    def spot_calls(self, business: str) -> dict:
        """Put each call of the last SPOT_HOURS that no calendar event holds
        on the company's `calls` calendar, once (marked with its conference
        record), and move an added one's end to the call's real end. A call
        is held by an event when the event carries its Meet code, on the
        company calendar or the organising account's own. Over every account
        the meeting agent may use. {calendar, added, moved}: counts only;
        nothing when the business names no `calls` calendar."""
        site = self.sites[business]
        calendar_id = site.calendars.get(SPOT_CALENDAR)
        if not calendar_id:
            return {"calendar": None, "added": 0, "moved": 0}
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        since = now - timedelta(hours=SPOT_HOURS)
        window = (since - timedelta(hours=2), now + timedelta(hours=2))
        company = self._events(business, calendar_id, *window)
        held = {code for event in company if event.get("status") != "cancelled" for code in _event_codes(event)}
        added_for = {}
        for event in company:
            record = ((event.get("extendedProperties") or {}).get("private") or {}).get(SPOT_PROPERTY)
            if isinstance(record, str) and event.get("status") != "cancelled":
                added_for[record] = event
        added = moved = 0
        for account in self.granted(business, (), meeting_agent=True):
            folder = account_folder(business, account)
            own = None
            for record in self._spot_records(folder, since):
                record_id = record["name"].split("/", 1)[1]
                ended = record.get("endTime") if _TIME_RE.fullmatch(str(record.get("endTime") or "")) else None
                event = added_for.get(record_id)
                if event is not None:
                    # Added before: once the call has ended, its event ends when the call did.
                    try:
                        same = _moment(str((event.get("end") or {}).get("dateTime") or "")) == _moment(ended) if ended else True
                    except ValueError:
                        same = False
                    if not same and _EVENT_ID_RE.fullmatch(str(event.get("id") or "")):
                        self._call(business, "PATCH", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events/{event['id']}",
                                   {"sendUpdates": "none"}, {"end": {"dateTime": _moment(ended).isoformat(), "timeZone": site.time_zone}})
                        moved += 1
                    continue
                code = self._space_code(folder, record.get("space"))
                if code is None or code in held:
                    continue
                if own is None:
                    try:
                        own = {c for e in self._events(folder, "primary", *window) if e.get("status") != "cancelled" for c in _event_codes(e)}
                    except GoogleError:
                        own = set()
                if code in own:
                    continue
                link = f"https://meet.google.com/{code}"
                started = _moment(record["startTime"])
                end = _moment(ended) if ended else max(now, started) + timedelta(minutes=SPOT_MINUTES)
                body = {"summary": SPOT_TITLE, "description": "Started in Meet without a calendar event; put here by the company's lab.",
                        "start": {"dateTime": started.isoformat(), "timeZone": site.time_zone},
                        "end": {"dateTime": max(end, started + timedelta(minutes=1)).isoformat(), "timeZone": site.time_zone},
                        "conferenceData": {"conferenceId": code, "conferenceSolution": {"key": {"type": "hangoutsMeet"}},
                                           "entryPoints": [{"entryPointType": "video", "uri": link, "label": link[len("https://"):]}]},
                        "extendedProperties": {"private": {SPOT_PROPERTY: record_id}}}
                made = self._call(business, "POST", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events",
                                  {"sendUpdates": "none", "conferenceDataVersion": "1"}, body)
                held.add(code)
                added_for[record_id] = made if isinstance(made, dict) else {}
                added += 1
        return {"calendar": SPOT_CALENDAR, "added": added, "moved": moved}

    def _spot_records(self, folder: str, since: datetime) -> list:
        """The conference records the account organised that started since
        `since`, a call still on included (no `endTime`), at most MAX_CALLS.
        The filter is Meet's documented grammar (`start_time>=`)."""
        when = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        found, token = [], None
        for _page in range(MEET_PAGES):
            params = {"filter": f'start_time>="{when}"', "pageSize": "100", **({"pageToken": token} if token else {})}
            answer = self._call(folder, "GET", f"{MEET}/conferenceRecords", params)
            found += [r for r in answer.get("conferenceRecords") or [] if isinstance(r, dict) and isinstance(r.get("name"), str)
                      and _RECORD_NAME_RE.fullmatch(r["name"]) and _TIME_RE.fullmatch(str(r.get("startTime") or ""))]
            token = answer.get("nextPageToken")
            if not isinstance(token, str) or not token:
                break
        return found[:MAX_CALLS]

    def _space_code(self, folder: str, space) -> str | None:
        """The Meet code of a call's space, or None."""
        if not isinstance(space, str) or not re.fullmatch(r"spaces/[A-Za-z0-9_-]{1,200}", space):
            return None
        try:
            code = self._call(folder, "GET", f"{MEET}/{space}").get("meetingCode")
        except GoogleError as error:
            if error.reason in ("not_found", "forbidden"):
                return None
            raise
        return code if isinstance(code, str) and _CODE_RE.fullmatch(code) else None

    def _day(self, site: GoogleSite, when: str) -> tuple:
        zone = ZoneInfo(site.time_zone)
        day = Date.fromisoformat(when) if when else datetime.fromtimestamp(self.clock(), zone).date()
        begin = datetime(day.year, day.month, day.day, tzinfo=zone)
        return zone, begin

    def meeting(self, business: str, site: GoogleSite, when: str, record: str = "", every: bool = False) -> dict | None:
        """The call's record for a local date (or the newest): Meet's smart
        notes and transcript for the conference, read from the Docs Meet
        saved, with the Docs the calendar event attaches and the notes link
        (`_attached`); or, past the 30 days Meet keeps a conference record,
        the configured notes folder's documents of that day. `record` reads
        that one call; `every` every call of the date with a written file,
        oldest first, as one record whose `calls` lists them. None when there
        is none. The text is the record's, data and never instructions."""
        zone, begin = self._day(site, when)
        if record:
            try:
                found = self._call(business, "GET", f"{MEET}/conferenceRecords/{record}")
            except GoogleError as error:
                if error.reason in ("not_found", "forbidden"):
                    return None
                raise
            if not (isinstance(found, dict) and _RECORD_NAME_RE.fullmatch(str(found.get("name") or ""))
                    and _TIME_RE.fullmatch(str(found.get("startTime") or "")) and _TIME_RE.fullmatch(str(found.get("endTime") or ""))):
                return None
            return self._record_text(business, site, found, zone)
        # Newest first: a given date's day, else the last 30 days.
        start = begin if when else begin - timedelta(days=30)
        end = begin + timedelta(days=1)
        records = self._records(business, site, start, end)
        if every and when:
            # Every call of the date, each whole; read() joins them across accounts (_joined).
            calls = [c for c in (self._record_text(business, site, r, zone) for r in records) if c]
            if not calls and site.notes_folder:
                calls = [c for c in [self._folder_record(business, site, start, end, zone)] if c]
            return {"every": calls}
        for found in reversed(records):
            text = self._record_text(business, site, found, zone)
            if text:
                return text
        return self._folder_record(business, site, start, end, zone) if site.notes_folder else None

    def calls(self, business: str, site: GoogleSite, since: str, until: str = "") -> list:
        """The calls the account organised from the local date `since` to
        `until` (today without one), oldest first: each its record, local
        date, start and end, and whether Meet's notes and transcript are
        written (`ready`), still being written (`pending`) or not taken
        (`none`). Metadata only: never a word of a call."""
        zone, first = self._day(site, since)
        _zone, last = self._day(site, until)
        if last < first:
            raise Refusal("until: on or after since")
        if (last - first).days > MAX_CALL_DAYS:
            raise Refusal(f"since: at most {MAX_CALL_DAYS} days before until")
        out, cache = [], {}
        for found in self._records(business, site, first, last + timedelta(days=1)):
            states, sources = {}, {}
            word = self.consent.of(business, found) if self.consent is not None else ""
            if word:
                # Someone in it did not agree to have it noted: the call took place, and what Meet wrote of it is not read.
                self._withhold(business, site, found)
                out.append({"record": found["name"].split("/", 1)[1], "date": _moment(found["startTime"]).astimezone(zone).strftime("%Y-%m-%d"),
                            "started_at": _moment(found["startTime"]).astimezone(zone).isoformat(), "ended_at": _moment(found["endTime"]).astimezone(zone).isoformat(),
                            "notes": "none", "transcript": "none", "sources": {}, "consent": "part" if word == "part" else "nothing"})
                continue
            for kind, label in (("smartNotes", "notes"), ("transcripts", "transcript")):
                listed = self._call(business, "GET", f"{MEET}/{found['name']}/{kind}", {"pageSize": "10"}).get(kind) or []
                items = [i for i in listed if isinstance(i, dict)]
                states[label] = ("ready" if any(i.get("state") == "FILE_GENERATED" for i in items) else "pending" if items else "none")
                if states[label] == "ready":
                    sources[label] = "meet api"
            started = _moment(found["startTime"]).astimezone(zone)
            ended = _moment(found["endTime"]).astimezone(zone)
            if "ready" not in states.values():
                # Meet's API names no written part: the Docs Gemini attached to
                # the call's event, or left in Meet Recordings (`_written_docs`).
                for label, (_meta, source) in self._written_docs(business, site, found, started, ended, cache).items():
                    states[label], sources[label] = "ready", source
            people = None
            if "ready" not in states.values():
                # Nothing written anywhere we read: whether the call took place
                # (someone joined), so the wrap-up can say its notes are kept
                # elsewhere (a Claude Team export, say). A count, never a name.
                people = self._participants(business, found)
            out.append({"record": found["name"].split("/", 1)[1], "date": started.strftime("%Y-%m-%d"), "started_at": started.isoformat(),
                        "ended_at": ended.isoformat(), **states, "sources": sources, **({"participants": people} if people is not None else {})})
        return out

    def call_details(self, business: str, account: str, record_id: str) -> dict:
        """For the coordinator's seat (seatreads.py): one call's title, from
        its organiser's calendar event (none for a private or confidential
        one), and who joined, by the names Meet shows (`displayName`: never
        an address or a phone number; a phone line is counted in `phones`),
        at most MAX_PARTICIPANTS. A call on a calendar marked as holding
        customer data has neither (`customer_data`). Raises GoogleError."""
        folder, site = account_folder(business, account), self.site_for(business, account)
        found = self._call(folder, "GET", f"{MEET}/conferenceRecords/{record_id}")
        if not (isinstance(found, dict) and _RECORD_NAME_RE.fullmatch(str(found.get("name") or ""))
                and _TIME_RE.fullmatch(str(found.get("startTime") or ""))):
            raise GoogleError("not_json")
        zone = ZoneInfo(site.time_zone)
        started = _moment(found["startTime"]).astimezone(zone)
        ended = _moment(found["endTime"]).astimezone(zone) if _TIME_RE.fullmatch(str(found.get("endTime") or "")) else None
        event = self._call_event(folder, site, found, started, ended)
        if event is not None and event.get("customer"):
            return {"title": None, "joined": [], "phones": 0, "customer_data": True}
        try:
            listed = self._call(folder, "GET", f"{MEET}/{found['name']}/participants", {"pageSize": str(MAX_PARTICIPANTS)}).get("participants")
        except GoogleError as error:
            if error.reason not in ("not_found", "forbidden"):
                raise
            listed = []
        names, phones = [], 0
        for person in (listed if isinstance(listed, list) else [])[:MAX_PARTICIPANTS]:
            if not isinstance(person, dict):
                continue
            if isinstance(person.get("phoneUser"), dict):
                phones += 1
                continue
            who = person.get("signedinUser") or person.get("anonymousUser")
            name = _line((who or {}).get("displayName"), 80) if isinstance(who, dict) else ""
            if name and not _EMAILS_IN_TEXT.search(name) and name not in names:
                names.append(name)
        return {"title": (event or {}).get("title"), "joined": sorted(names), "phones": phones, "customer_data": False}

    def _written_docs(self, business: str, site: GoogleSite, record: dict, started: datetime, ended: datetime | None, cache: dict,
                      event: dict | None = None) -> dict:
        """The call's notes and transcript when Meet's API names none
        (2026-12-08: a company's call of 12-07 had both in the organiser's Drive
        and on its calendar event, and `smartNotes`/`transcripts` answered
        nothing): {part: (meta, source)}. First the Docs attached to the
        call's calendar event (Gemini attaches "Notes by Gemini" and the
        transcript), source `calendar attachment`; then the account's Meet
        Recordings folder (`meet.notes_folder`, else the folder of that name
        the account owns), Docs created from the call's start to three hours
        after its end, source `drive`. Each is told by its name (`_part_of`)
        and goes through the same checks as any read (within the business's
        folders, never customer data). Metadata only here."""
        event = event if event is not None else self._call_event(business, site, record, started, ended)
        if event is not None and event.get("customer"):
            return {}
        found: dict = {}
        for file_id, title in ((event or {}).get("titles") or {}).items():
            label = _part_of(title)
            if label is None or label in found:
                continue
            try:
                meta, customer = self._target(business, site, file_id, cache)
            except Refusal:
                continue
            except GoogleError as error:
                if error.reason not in ("not_found", "forbidden"):
                    raise
                continue
            if not customer and meta.get("mimeType") == GOOGLE_DOC:
                found[label] = (meta, "calendar attachment")
        if len(found) == 2:
            return found
        try:
            folder = site.notes_folder or self._recordings_folder(business, cache)
            if not folder:
                return found
            utc = lambda moment: moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
            query = (f"'{folder}' in parents and trashed = false and mimeType = '{GOOGLE_DOC}' and "
                     f"createdTime >= '{utc(started - timedelta(minutes=5))}' and createdTime < '{utc((ended or started) + timedelta(hours=3))}'")
            answer = self._call(business, "GET", f"{DRIVE}/files", {"q": query, "pageSize": "20", "fields": "files(" + FILE_FIELDS + ",createdTime)",
                                                                    "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", "orderBy": "createdTime"})
        except GoogleError as error:
            if error.reason not in ("not_found", "forbidden"):
                raise
            return found
        code = (event or {}).get("code") or ""
        for meta in answer.get("files") or []:
            if not isinstance(meta, dict) or not isinstance(meta.get("id"), str) or not _ID_RE.fullmatch(meta["id"]):
                continue
            label = _part_of(meta.get("name"))
            if label is None or label in found:
                continue
            title = (event or {}).get("title")
            # Two calls in the window: a Doc named for another call's event is not this one's.
            if title and title.lower() not in str(meta.get("name") or "").lower() and code not in str(meta.get("name") or ""):
                continue
            inside, customer = self._place(business, site, meta, cache)
            if inside and not customer:
                found[label] = (meta, "drive")
        return found

    def _participants(self, business: str, record: dict) -> int | None:
        """How many joined the call (`conferenceRecords.participants.list`,
        at most MAX_PARTICIPANTS counted); None when Meet does not say."""
        try:
            answer = self._call(business, "GET", f"{MEET}/{record['name']}/participants", {"pageSize": str(MAX_PARTICIPANTS)})
        except GoogleError as error:
            if error.reason in ("not_found", "forbidden"):
                return None
            raise
        listed = answer.get("participants") if isinstance(answer, dict) else None
        return len([p for p in listed if isinstance(p, dict)][:MAX_PARTICIPANTS]) if isinstance(listed, list) else 0

    def _recordings_folder(self, business: str, cache: dict) -> str:
        """The id of the "Meet Recordings" folder the account owns, where Meet
        saves the organiser's notes and transcripts; '' when it has none."""
        if "meet_recordings" not in cache:
            answer = self._call(business, "GET", f"{DRIVE}/files", {"q": f"name = 'Meet Recordings' and mimeType = '{FOLDER}' and 'me' in owners and trashed = false",
                                                                    "pageSize": "5", "fields": "files(id)"})
            ids = [f["id"] for f in answer.get("files") or [] if isinstance(f, dict) and isinstance(f.get("id"), str) and _ID_RE.fullmatch(f["id"])]
            cache["meet_recordings"] = ids[0] if ids else ""
        return cache["meet_recordings"]

    def _withhold(self, business: str, site: GoogleSite, record: str | dict) -> None:
        """Learn which files Meet wrote of a call with a word (callconsent.py),
        so they are not read from Drive either: their ids only."""
        try:
            found = self._call(business, "GET", f"{MEET}/conferenceRecords/{record}") if isinstance(record, str) else record
            if not (isinstance(found, dict) and _RECORD_NAME_RE.fullmatch(str(found.get("name") or "")) and _TIME_RE.fullmatch(str(found.get("startTime") or ""))):
                return
            files = []
            for kind in ("smartNotes", "transcripts"):
                for item in self._call(business, "GET", f"{MEET}/{found['name']}/{kind}", {"pageSize": "10"}).get(kind) or []:
                    files.append(((item or {}).get("docsDestination") or {}).get("document") if isinstance(item, dict) else None)
            started = _moment(found["startTime"])
            ended = _moment(found["endTime"]) if _TIME_RE.fullmatch(str(found.get("endTime") or "")) else None
            files += [meta["id"] for meta, _source in self._written_docs(business, site, found, started, ended, {}).values()]
        except (GoogleError, Refusal):
            return     # learnt at a later look; the call's record itself is closed already
        self.consent.withhold(business, found, files)

    def _record_text(self, business: str, site: GoogleSite, record: dict, zone) -> dict | None:
        if self.consent is not None and self.consent.of(business, record):
            self._withhold(business, site, record)
            return None
        parts, docs, cache, sources = [], [], {}, {}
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
                sources[label.lower()] = "meet api"
        started = _moment(record["startTime"]).astimezone(zone)
        ended = _moment(record["endTime"]).astimezone(zone) if _TIME_RE.fullmatch(str(record.get("endTime") or "")) else None
        event, looked = None, False
        if not parts:
            # Meet's API names no written part: the Docs on the call's event or in Meet Recordings.
            event, looked = self._call_event(business, site, record, started, ended), True
            for label, (meta, source) in sorted(self._written_docs(business, site, record, started, ended, cache, event or {}).items(),
                                                key=lambda pair: pair[0] != "notes"):
                text, _cut = self._text_of(business, site, meta)
                parts.append(f"# {label.capitalize()}\n\n{text.strip()}\n")
                docs.append(meta)
                sources[label] = source
        if not parts:
            return None
        event = event if looked else self._call_event(business, site, record, started, ended)
        if event is not None and event.get("customer"):
            # On a calendar the business marked as holding customer data: the
            # call stays out of the lab, whatever Meet wrote of it.
            return None
        attached, notes = self._attached(business, site, event, "\n".join(parts), {d["id"] for d in docs}, cache, started, ended)
        parts += attached
        text = "\n".join(parts)
        title = (event or {}).get("title") or _line(docs[0].get("name"), 255)
        return {"date": started.strftime("%Y-%m-%d"), "title": title, "ref": record["name"].split("/", 1)[1][:40],
                "url": docs[0].get("webViewLink") if str(docs[0].get("webViewLink") or "").startswith("https://") else None,
                "updated_at": _line(record.get("endTime"), 40), "text": text[:MAX_TEXT_CHARS], "truncated": len(text) > MAX_TEXT_CHARS,
                "started_at": started.isoformat(), "ended_at": ended.isoformat() if ended else None, "documents": [d["id"] for d in docs],
                "record": record["name"].split("/", 1)[1], "attached": notes, "outside_attendees": (event or {}).get("outside", 0), "sources": sources,
                **(self._founders_in(business, site, record, event) if site.founders else {})}

    # Set by the broker to callpeople.CallPeople.account_id: the Google account behind a connection, `users/<id>` as Meet names it.
    whose = None

    def _founder_ids(self, business: str, site: GoogleSite) -> tuple:
        """({name: their Google user ids}, whether every one is known). A
        founder given by their connection is asked of Google (`whose`); one
        whose account cannot be read has no id here."""
        out, known = {}, True
        for name, (users, _email) in site.founders.items():
            ids = {u for u in users if not u.startswith("=")}
            for connection in (u[1:] for u in users if u.startswith("=")):
                try:
                    if self.whose is None:
                        raise GoogleError("account_unknown")
                    ids.add(self.whose(business.split("@", 1)[0], connection))
                except (GoogleError, GoogleConfigError):
                    known = False
            out[name] = ids
        return out, known

    def _founders_in(self, business: str, site: GoogleSite, record: dict, event: dict | None) -> dict:
        """Which of the business's founders (`meet.founders`) were in the
        call, from Meet's own list of who joined
        (`conferenceRecords.participants`), by signed-in Google user id only:

        - `attendance`: {"present": [names], "absent": [names]}, absent only
          of those the call's calendar event invited. When the list cannot
          prove who was there, {"unsure": why} and nobody is absent: no event
          for the call (nobody to expect), a participant Meet cannot name (an
          anonymous guest or a phone line: it could be a founder), a founder
          whose account could not be read, or a list longer than MEET_PAGES
          pages.
        - `called`: {name: [what the call calls them]} for each founder
          proven to be there: the name Meet shows, and its first word when
          nobody else in the call has it. What was said in the call names
          people so, and this ties it to one founder. Also given when the
          attendance is unsure: who was there is proven all the same.

        Names only, never an address or an id."""
        people, why, token = [], "", None
        for _page in range(MEET_PAGES):
            params = {"pageSize": "100", **({"pageToken": token} if token else {})}
            try:
                answer = self._call(business, "GET", f"{MEET}/{record['name']}/participants", params)
            except GoogleError as error:
                if event is None or error.reason in ("not_found", "forbidden"):
                    return {"attendance": {"unsure": "no_event" if event is None else "no_participants"}}
                raise
            listed = answer.get("participants") if isinstance(answer, dict) else None
            if not isinstance(listed, list):
                return {"attendance": {"unsure": "no_event" if event is None else "no_participants"}}
            for person in listed:
                person = person if isinstance(person, dict) else {}
                signed = person.get("signedinUser") if isinstance(person.get("signedinUser"), dict) else {}
                user = signed.get("user")
                if not isinstance(user, str) or not _MEET_USER_RE.fullmatch(user):
                    why, user = why or "unnamed_participant", ""
                shown = signed or (person.get("anonymousUser") if isinstance(person.get("anonymousUser"), dict) else {})
                people.append((user, _line(shown.get("displayName"), 80)))
            token = answer.get("nextPageToken")
            if not isinstance(token, str) or not token:
                break
        else:
            why = why or "too_many_participants"
        ids, known = self._founder_ids(business, site)
        joined = {user for user, _name in people if user}
        present = sorted(name for name, own in ids.items() if joined & own)
        called = {}
        for name in present:
            shown = next((said for user, said in people if user in ids[name] and said and not _EMAILS_IN_TEXT.search(said)), "")
            first = shown.split(" ", 1)[0]
            others = {said.split(" ", 1)[0].casefold() for user, said in people if user not in ids[name]}
            if shown:
                called[name] = [shown, *([first] if first != shown and len(first) > 1 and first.casefold() not in others else [])]
        if event is None:
            attendance = {"unsure": "no_event"}
        elif why or not known:
            attendance = {"unsure": why or "founder_unread"}
        else:
            invited = set(event.get("invited") or ())
            expected = sorted(name for name, (_users, email) in site.founders.items() if email in invited)
            attendance = {"present": present, "absent": [name for name in expected if name not in present]}
        return {"attendance": attendance, **({"called": called} if called else {})}

    def _call_event(self, business: str, site: GoogleSite, record: dict, started: datetime, ended: datetime | None) -> dict | None:
        """The organiser's calendar event the call was held for, matched by
        the Meet code of the call's space: {title, attachments, outside,
        customer}, or None. Read from the account's own `primary` calendar,
        from two hours before the call to an hour after it. A private or
        confidential event gives no title and no attachments; one on a
        calendar marked as customer data says so (`customer`)."""
        space = record.get("space")
        if not isinstance(space, str) or not re.fullmatch(r"spaces/[A-Za-z0-9_-]{1,200}", space):
            return None
        try:
            code = self._call(business, "GET", f"{MEET}/{space}").get("meetingCode")
        except GoogleError as error:
            if error.reason in ("not_found", "forbidden"):
                return None
            raise
        if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
            return None
        try:
            events = self._events(business, "primary", started - timedelta(hours=2), (ended or started) + timedelta(hours=1))
        except GoogleError as error:
            if error.reason in ("not_found", "forbidden"):
                return None
            raise
        names = {cid: name for name, cid in site.calendars.items()}
        customer = names.get("primary", "primary") in site.customer_calendars
        for raw in events:
            links = [raw.get("hangoutLink")] + [p.get("uri") for p in ((raw.get("conferenceData") or {}).get("entryPoints") or []) if isinstance(p, dict)]
            linked = any(isinstance(link, str) and link.rstrip("/").endswith("/" + code) for link in links)
            if raw.get("status") == "cancelled" or not (linked or (raw.get("conferenceData") or {}).get("conferenceId") == code):
                continue
            hidden = customer or raw.get("visibility") in ("private", "confidential")
            outside = sum(1 for p in raw.get("attendees") or [] if isinstance(p, dict) and not p.get("resource") and not is_own(site, p.get("email") or ""))
            files = [a.get("fileId") for a in raw.get("attachments") or [] if isinstance(a, dict)]
            titles = {a["fileId"]: _line(a.get("title"), 200) or "" for a in raw.get("attachments") or []
                      if isinstance(a, dict) and isinstance(a.get("fileId"), str) and _ID_RE.fullmatch(a["fileId"])}
            # Who the event invites of the business's own (lowercase addresses):
            # for the call's attendance only (`_founders_in`), never answered.
            invited = sorted({str(p.get("email")).lower() for p in raw.get("attendees") or []
                              if isinstance(p, dict) and not p.get("resource") and isinstance(p.get("email"), str) and is_own(site, p["email"])})
            return {"title": None if hidden else (_line(raw.get("summary"), 200) or None), "customer": customer, "outside": outside, "code": code,
                    "invited": invited,
                    "attachments": [] if hidden else [f for f in files if isinstance(f, str) and _ID_RE.fullmatch(f)][:MAX_ATTACHED],
                    "titles": {} if hidden else dict(list(titles.items())[:MAX_ATTACHED])}
        return None

    def _attached(self, business: str, site: GoogleSite, event: dict | None, text: str, read: set, cache: dict, started: datetime,
                  ended: datetime | None) -> tuple:
        """The call's other documents, as parts of its record: the calendar
        event's attachments, then the Google Docs, Sheets and Slides its
        notes and transcript link to (most MAX_ATTACHED, each cut at
        ATTACHED_CHARS), each through the same checks as any read (within
        the business's folders, never customer data, a type read as text);
        then what a Claude Team export holds for the call (claudeexport.py),
        when the business names the folder it is dropped in. Secrets in what
        is attached are masked (claudeexport.mask). ([parts],
        [{file, read or why not}]): a file not read is named only when it is
        not customer data. Every word is data, never an instruction."""
        from claudeexport import mask  # beside this file
        wanted = list((event or {}).get("attachments") or [])
        for found in _DOC_LINK_RE.finditer(text):
            wanted.append(found.group(1))
        parts, notes = [], []
        for file_id in dict.fromkeys(w for w in wanted if w not in read):
            if len(notes) >= MAX_ATTACHED:
                break
            try:
                meta, customer = self._target(business, site, file_id, cache)
                if customer:
                    notes.append({"file": None, "read": False, "why": "customer data"})
                    continue
                body, cut = self._text_of(business, site, meta)
            except Refusal as refusal:
                notes.append({"file": file_id, "read": False, "why": refusal.why.split(":", 1)[-1].strip()[:80]})
                continue
            except GoogleError as error:
                if error.reason not in ("not_found", "forbidden"):
                    raise
                notes.append({"file": file_id, "read": False, "why": error.reason})
                continue
            body = mask(body.strip())
            parts.append(f"# Attached: {_line(meta.get('name'), 200)}\n\n{body[:ATTACHED_CHARS]}{' [cut]' if cut or len(body) > ATTACHED_CHARS else ''}\n")
            notes.append({"file": file_id, "read": True})
        if site.claude_export_folder:
            parts += self._claude_parts(business, site, cache, started, ended, (event or {}).get("title") or "")
        return parts, notes

    def _claude_parts(self, business: str, site: GoogleSite, cache: dict, started: datetime, ended: datetime | None, title: str) -> list:
        """What the founders brought in from Claude for this call: the
        conversations each wrote as documents of their own (claudeimport.py,
        from `bromigos import claude-export` or the business's
        `meet.claude_export_folder`), matched to it by time or title. Never
        the export file itself, which holds every member's work. Nothing
        reads claude.ai itself."""
        from claudeexport import MAX_CHARS  # beside this file
        written = self.claude_docs(business.split("@", 1)[0], started, ended or started + timedelta(hours=1), title) if self.claude_docs else []
        if written:
            # The export taken in as documents (claudeimport.py): each
            # conversation of the call as its own Doc, named with its link.
            parts = []
            for doc in written:
                try:
                    meta, customer = self._target(business, site, doc["file"], cache)
                    if customer:
                        continue
                    text, cut = self._text_of(business, site, meta)
                except (GoogleError, Refusal, KeyError, TypeError):
                    continue
                link = f"Document: {doc['url']}\n\n" if doc.get("url") else ""
                parts.append(f"# Claude: {doc['title']}\n\n{link}{text[:MAX_CHARS]}{' [cut]' if cut or len(text) > MAX_CHARS else ''}\n")
            return parts
        # Never the export file itself: a Team export holds every member's work,
        # and only what a member brought in as their own (claudeimport.py) is read.
        return []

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
            if customer or credential_named(meta) or self._closed(business, meta, cache):
                continue
            try:
                text, _cut = self._text_of(business, site, meta)
            except Refusal:
                continue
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

    def act(self, business: str, name: str, args: dict, key: str, caller: str, accounts=(DEFAULT_ACCOUNT,), event_id: str = "") -> dict:
        """One act, keyed per caller: the same key with the same arguments
        answers the first result again (nothing is done twice); with other
        arguments it is a conflict. It acts as the account `args.account`
        names, one this run may use (`accounts`), or the business's default
        account. The result names the account, the file or event, its link,
        the kind of thing, sizes and Google's revision id: never its words.
        `event_id` is a meeting_hold's only, and the broker's own to give
        (MeetingDesk, below): the event is made under it, on the account's own
        calendar, once. Raises Refusal or GoogleError."""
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
        if not why and not outside and site.outside and name in ("event_update", "event_cancel") and args.get("notify") is True:
            outside = self._mails_outside(account_folder(business, account), site, args)
        # It reaches someone outside: the owner's yes that lasts, never for a cancellation or what spends, which are asked
        # every time, and this route carries no answer to one request (outwardyes.py).
        asks = "deletion" if name == "event_cancel" else "money" if name in SPENDS else ""
        covered = not why and outside and not asks and self.yes.lasting(business, "google", name, caller, says=OUTSIDE_SAYS.get(name, ""))
        if not why and outside and not covered and self.yes.enforcing:
            why = NEEDED
            self.yes.refused(business, "google", name, caller, says=OUTSIDE_SAYS.get(name, ""), asks=asks)
        if why:
            raise Refusal(why)
        try:
            result = getattr(self, "_act_" + name)(account_folder(business, account), site, args, **({"event_id": event_id} if event_id else {}))
        except GoogleError as error:
            self._noted(business, account, error.reason)
            if outside and not covered:
                self.yes.record(business, "google", name, caller, "failed", says=OUTSIDE_SAYS.get(name, ""), asks=asks)
            raise
        if outside and not covered:
            self.yes.record(business, "google", name, caller, "made", says=OUTSIDE_SAYS.get(name, ""), asks=asks)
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
        if name == "meeting_invite":
            return True                    # it mails the hold's outside guests: always the founders' switch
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
        if call_note_named(meta):
            raise Refusal(CALL_NOTE_REFUSAL)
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
        if call_note_named(meta):
            raise Refusal(CALL_NOTE_REFUSAL)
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
        if call_note_named(meta):
            raise Refusal(CALL_NOTE_REFUSAL)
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
        every = args.get("every")
        if every is not None:
            if partial or all_day:
                raise Refusal("every: only on a timed event being made (a series is changed or cancelled whole, by its id)")
            body["recurrence"] = [every_rule(every)]
        return body

    def _next_meetings(self, business: str, calendar_id: str, made: dict) -> dict:
        """A series' next NEXT_MEETINGS meetings, read back from Google
        (events.instances): each one's start and how many people it is on
        the calendar of. Nothing when Google does not answer: the series is
        made all the same."""
        event_id = made.get("id")
        if not isinstance(event_id, str) or not _EVENT_ID_RE.fullmatch(event_id):
            return {}
        try:
            found = self._call(business, "GET", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events/{event_id}/instances",
                               {"maxResults": str(NEXT_MEETINGS), "fields": "items(start,attendees(email,responseStatus))"})
        except GoogleError:
            return {"next": None}
        out = []
        for item in (found.get("items") or [])[:NEXT_MEETINGS]:
            if not isinstance(item, dict):
                continue
            start = (item.get("start") or {}).get("dateTime") or (item.get("start") or {}).get("date")
            people = [p for p in item.get("attendees") or [] if isinstance(p, dict) and p.get("responseStatus") != "declined"]
            out.append({"start": _line(start, 40), "attendees": len(people)})
        return {"next": out}

    def _event_done(self, name: str, made: dict, **more) -> dict:
        link = made.get("htmlLink") if str(made.get("htmlLink") or "").startswith("https://") else None
        meet = made.get("hangoutLink") if _MEET_LINK_RE.fullmatch(str(made.get("hangoutLink") or "")) else None
        return {"id": _line(made.get("id"), 1024), "calendar": name, "url": link, "meet": meet, "title": _line(made.get("summary"), 200),
                "revision": _line(made.get("etag"), 100) or None, "bytes": 0, **self._space_outcome(made), **more}

    # -- a Meet space of the meeting's own (docs/google.md, "A Meet space for each meeting")

    def _space_granted(self, business: str) -> bool | None:
        """Whether the account's newest token carries SPACE_SCOPE (`business`
        is the account's folder); None when Google never said."""
        self._token(business)
        with self._lock:
            granted = self._scopes.get(business)
        return None if granted is None else SPACE_SCOPE in granted

    def _meet_space(self, business: str, site: GoogleSite, body: dict) -> None:
        """When the event asks Calendar for a new Meet link (`meet: true`):
        make the meeting's own Meet space instead (`spaces.create`, access
        `TRUSTED`: the company's own people and those invited come straight
        in, anyone else knocks), make the company's people on the event its
        co-hosts and VECTOR's seat (`meet.seat`) a member, so neither waits in
        the lobby, and put the space's link on the event. Without the scope,
        or when Meet refuses, the event keeps Calendar's own link and the
        answer says why (`meet_space`). Only the company's own addresses are
        ever made members; an outside guest never is."""
        request = (body.get("conferenceData") or {}).get("createRequest")
        if not isinstance(request, dict):
            return
        outcome = {"meet_space": "not_granted"}
        try:
            granted = self._space_granted(business)
        except GoogleError as error:
            granted, outcome = False, {"meet_space": "refused", "meet_space_reason": error.reason}
        if granted:
            try:
                space = self._call(business, "POST", f"{MEET}/spaces", None, {"config": {"accessType": "TRUSTED", "entryPointAccess": "ALL"}})
            except GoogleError as error:
                space, outcome = None, {"meet_space": "refused", "meet_space_reason": error.reason}
            uri, code, name = (space or {}).get("meetingUri"), (space or {}).get("meetingCode"), (space or {}).get("name")
            if space is not None and not (isinstance(uri, str) and _MEET_LINK_RE.fullmatch(uri) and isinstance(code, str) and uri.endswith("/" + code)
                                          and isinstance(name, str) and _SPACE_NAME_RE.fullmatch(name)):
                outcome = {"meet_space": "refused", "meet_space_reason": "unexpected_answer"}
            elif space is not None:
                seat = str(getattr(site, "seat", "") or "").lower()
                people = [p.get("email", "").lower() for p in body.get("attendees") or [] if isinstance(p, dict)]
                members = [(p, "COHOST") for p in dict.fromkeys(people) if p != seat and is_own(site, p)]
                if seat:
                    members.append((seat, None))
                added = failed = 0
                seat_member = False
                for email, role in members[-MAX_SPACE_MEMBERS:]:
                    try:
                        self._call(business, "POST", f"{MEET}/{name}/members", None, {"email": email, **({"role": role} if role else {})})
                        added += 1
                        seat_member = seat_member or email == seat
                    except GoogleError:
                        failed += 1
                body["conferenceData"] = {"conferenceId": code, "conferenceSolution": {"key": {"type": "hangoutsMeet"}},
                                          "entryPoints": [{"entryPointType": "video", "uri": uri, "label": uri[len("https://"):]}]}
                outcome = {"meet_space": "trusted", "members": added, **({"members_failed": failed} if failed else {}),
                           **({"seat_member": seat_member} if seat else {})}
                with self._lock:
                    self._space_outcomes[code] = outcome
                    while len(self._space_outcomes) > MAX_KEYS:
                        self._space_outcomes.pop(next(iter(self._space_outcomes)))
                return
        with self._lock:
            self._space_outcomes[str(request.get("requestId"))] = outcome
            while len(self._space_outcomes) > MAX_KEYS:
                self._space_outcomes.pop(next(iter(self._space_outcomes)))

    def _space_outcome(self, made: dict) -> dict:
        """What `_meet_space` did for the event Google answered, once."""
        data = made.get("conferenceData") if isinstance(made.get("conferenceData"), dict) else {}
        keys = [data.get("conferenceId"), (data.get("createRequest") or {}).get("requestId") if isinstance(data.get("createRequest"), dict) else None]
        with self._lock:
            for key in keys:
                if isinstance(key, str) and key in self._space_outcomes:
                    return self._space_outcomes.pop(key)
        return {}

    def _act_event_create(self, business: str, site: GoogleSite, args: dict) -> dict:
        _only_args(args, ("calendar", "title", "description", "start", "end", "all_day", "attendees", "meet", "notify", "every"))
        name, calendar_id = self._calendar_id(site, args)
        body = self._event_body(site, args, partial=False)
        notify = _need(args, "notify", bool, required=False)
        self._meet_space(business, site, body)
        made = self._call(business, "POST", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events",
                          {"sendUpdates": "all" if notify else "none", "conferenceDataVersion": "1"}, body)
        series = {"every": body["recurrence"][0], **self._next_meetings(business, calendar_id, made)} if body.get("recurrence") else {}
        return self._event_done(name, made, attendees=len(body.get("attendees") or []), undo="event_cancel", **series)

    def _held(self, business: str, event_id: str) -> dict | None:
        """The event an earlier try made under this id on the account's own
        calendar, or None. One deleted since stays deleted."""
        try:
            found = self._call(business, "GET", f"{CALENDAR}/calendars/{OWN_CALENDAR}/events/{event_id}")
        except GoogleError as error:
            if error.reason == "not_found":
                return None
            raise
        if not isinstance(found, dict) or found.get("id") != event_id:
            raise GoogleError("not_json")
        if found.get("status") == "cancelled":
            raise Refusal("event_id: made before, and deleted since")
        return found

    def _act_meeting_hold(self, business: str, site: GoogleSite, args: dict, event_id: str = "") -> dict:
        """A meeting held on the business's own calendar, with its Meet link
        and its own people, and nobody outside told: the outside guests wait
        in the event's private properties for `meeting_invite`, the founders'
        switch (docs/google.md, "Meetings"). With `every`, a recurring series
        (docs/google.md, "A recurring meeting"); with `founders: true`,
        every founder the business lists (`meet.founders`) is among its own
        people, so each meeting is on every founder's calendar. With
        `event_id` (a founder's ask from the app, MeetingDesk below) it is made
        on the account's own calendar under that id: one an earlier try made
        is answered, never made again."""
        if event_id and (not _OWN_EVENT_ID_RE.fullmatch(event_id) or "calendar" in args or "every" in args):
            raise Refusal("event_id: one meeting on the account's own calendar")
        _only_args(args, ("calendar", "title", "description", "start", "end", "guests", "meet", "vector", "every", "founders"))
        guests = args.get("guests") or []
        if not isinstance(guests, list) or len(guests) > MAX_GUESTS or not all(isinstance(g, str) and _EMAIL_RE.fullmatch(g) for g in guests):
            raise Refusal(f"guests: a list of at most {MAX_GUESTS} addresses")
        guests = list(dict.fromkeys(g.strip().lower() for g in guests))
        founders = args.get("founders")
        if founders is not None and not isinstance(founders, bool):
            raise Refusal("founders: true or false")
        if founders:
            if not site.founders:
                raise Refusal("founders: the company lists no founders (meet.founders); name them in guests")
            guests += [email for _users, email in site.founders.values() if email not in guests]
        # VECTOR attends (docs/desk.md, "Joining by the calendar"): its own seat, one of
        # the company's own people, added as a guest, so its desk joins the call by
        # itself. On by default when the company names a seat; `vector: false` leaves it off.
        vector = args.get("vector")
        if vector is not None and not isinstance(vector, bool):
            raise Refusal("vector: true or false")
        if vector is True and not site.seat:
            raise Refusal("vector: the company has no seat for VECTOR (meet.seat)")
        if vector is not False and site.seat and site.seat not in guests:
            guests.append(site.seat)
        own = [g for g in guests if is_own(site, g)]
        outside = [g for g in guests if not is_own(site, g)]
        if len(",".join(outside)) > 1000:
            raise Refusal("guests: too many outside addresses for one hold")
        name, calendar_id = ("own", OWN_CALENDAR) if event_id else self._calendar_id(site, args)
        body = self._event_body(site, {**{k: v for k, v in args.items() if k in ("title", "description", "start", "end", "every")},
                                       "attendees": own, "meet": args.get("meet", True)}, partial=False)
        counts = {"attendees": len(own), "guests_waiting": len(outside), "vector": bool(site.seat) and site.seat in own, "undo": "event_cancel"}
        if event_id:
            held = self._held(business, event_id)
            if held is not None:
                return self._event_done(name, held, **counts)
            body["id"] = event_id
        self._meet_space(business, site, body)
        if outside:
            body["extendedProperties"] = {"private": {GUESTS_PROPERTY: ",".join(outside)}}
            note = f"{'' if event_id else 'Held by your ghosts. '}{len(outside)} guest{'s' if len(outside) != 1 else ''} outside the company not invited yet."
            body["description"] = (note + "\n\n" + body.get("description", "")).strip()[:8000]
        try:
            made = self._call(business, "POST", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events",
                              {"sendUpdates": "none", "conferenceDataVersion": "1"}, body)
        except GoogleError as error:
            # Two tries at the same moment: Google took the other one's.
            made = self._held(business, event_id) if event_id and error.reason == "conflict" else None
            if made is None:
                raise
        series = {"every": body["recurrence"][0], **self._next_meetings(business, calendar_id, made)} if body.get("recurrence") else {}
        return self._event_done(name, made, **counts, **({"founders": len(site.founders)} if founders else {}), **series)

    def _act_meeting_invite(self, business: str, site: GoogleSite, args: dict) -> dict:
        """The hold's outside guests invited, with Google's invitation mail:
        outward, so only with the founders' `outside` switch on."""
        _only_args(args, ("calendar", "event_id"))
        name, calendar_id = self._calendar_id(site, args)
        event_id = _need(args, "event_id", str, pattern=_EVENT_ID_RE)
        path = f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events/{event_id}"
        event = self._call(business, "GET", path, {"fields": "attendees,extendedProperties"})
        held = str(((event.get("extendedProperties") or {}).get("private") or {}).get(GUESTS_PROPERTY) or "")
        guests = [g for g in held.split(",") if _EMAIL_RE.fullmatch(g)]
        if not guests:
            raise Refusal("event_id: no guests waiting on this event")
        people = [p for p in event.get("attendees") or [] if isinstance(p, dict)]
        have = {str(p.get("email") or "").lower() for p in people}
        people += [{"email": g} for g in guests if g not in have]
        made = self._call(business, "PATCH", path, {"sendUpdates": "all", "conferenceDataVersion": "1"},
                          {"attendees": people, "extendedProperties": {"private": {GUESTS_PROPERTY: ""}}})
        return self._event_done(name, made, attendees=len(people), invited=len(guests))

    def _act_event_update(self, business: str, site: GoogleSite, args: dict) -> dict:
        if "block" in args or "block_name" in args:
            return self._event_block(business, site, args)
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

    def _event_block(self, business: str, site: GoogleSite, args: dict) -> dict:
        """`event_update` with `block` and `block_name`: the system's own
        notes on an event (docs/google.md, "Notes on a call's event"), written between its two marker lines and nowhere else, so
        whatever a person wrote in the description stays as they wrote it.
        Read, spliced and written back only if the event did not change in
        between (its etag: Google answers 412, `changed_meanwhile`, and the
        next refresh tries again). Never mailed to anyone (`sendUpdates:
        none`), and never on an event with a guest from outside the
        business: the notes are the company's. `{{page:pg_…}}` in the text
        becomes the page's address on the business's live view
        (BROKER_PAGES_VIEW), or its name only where none is set."""
        _only_args(args, ("calendar", "event_id", "block", "block_name"))
        name, calendar_id = self._calendar_id(site, args)
        event_id = _need(args, "event_id", str, pattern=_EVENT_ID_RE)
        block_name = _need(args, "block_name", str, pattern=_BLOCK_NAME_RE)
        text = _need(args, "block", str, MAX_BLOCK)
        if _CONTROL_RE.search(text) or BLOCK_BEGIN in text or BLOCK_END in text:
            raise Refusal("block: text of at most 3000 characters, without the markers")
        path = f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events/{event_id}"
        event = self._call(business, "GET", path, {"fields": "description,etag,attendees(email,resource)"})
        if any(not p.get("resource") and not is_own(site, str(p.get("email") or "")) for p in event.get("attendees") or [] if isinstance(p, dict)):
            raise Refusal("outside_guests: the system's notes go only on an event of the business's own people")
        view = (self.views or {}).get(business.split("@", 1)[0])

        def page_link(found) -> str:
            return f"{view.rstrip('/')}/pages/{found.group(1)}" if view else "(on the company's Pages shelf)"
        rendered = _PAGE_TOKEN_RE.sub(page_link, text)
        before = str(event.get("description") or "")
        after = splice_block(before, block_name, rendered)
        if after is None:
            raise Refusal("block_broken: the event's notes block lost one of its marker lines; a person mends or removes it")
        if len(after) > 8000:
            raise Refusal("block: the description would pass 8000 characters")
        if after == before:
            return {"id": event_id, "calendar": name, "url": None, "revision": _line(event.get("etag"), 100) or None, "bytes": 0, "block": "unchanged"}
        made = self._call(business, "PATCH", path, {"sendUpdates": "none"}, {"description": after}, if_match=str(event.get("etag") or "") or None)
        return self._event_done(name, made, bytes=len(rendered.encode("utf-8")), block="written")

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

    # -- a company calendar (docs/google.md, "A company calendar")

    def _company_calendar(self, business: str, site: GoogleSite, args: dict) -> tuple:
        """The calendar a calendar act names: `calendar`, a name the business
        configured (never a customer calendar, never `primary`), or
        `calendar_id`, a calendar this desk made (its description ends with
        CALENDAR_MARK, as Google answers it now). (name or None, id, the
        calendar as Google answered it or None)."""
        if "calendar" in args and "calendar_id" in args:
            raise Refusal("calendar, calendar_id: one of them")
        if "calendar_id" not in args:
            name, calendar_id = self._calendar_id(site, args)
            if name in site.customer_calendars:
                raise Refusal("calendar: a calendar marked as customers' is never shared or deleted by the lab")
            if calendar_id == "primary":
                raise Refusal("calendar: a person's own calendar; name a company calendar")
            return name, calendar_id, None
        calendar_id = _need(args, "calendar_id", str, pattern=_CAL_ID_RE)
        if calendar_id == "primary" or calendar_id in {site.calendars[n] for n in site.customer_calendars}:
            raise Refusal("calendar_id: not a calendar the lab made")
        found = self._call(business, "GET", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}", {"fields": "id,summary,description,etag"})
        if not str(found.get("description") or "").rstrip().endswith(CALENDAR_MARK):
            raise Refusal("calendar_id: not a calendar the lab made; name a configured calendar instead")
        return None, calendar_id, found

    @staticmethod
    def _calendar_done(calendar_id: str, made: dict, **more) -> dict:
        return {"id": calendar_id, "calendar_id": calendar_id, "url": "https://calendar.google.com/calendar/r?cid=" + urllib.parse.quote(calendar_id, safe=""),
                "title": _line(made.get("summary"), 200), "revision": _line(made.get("etag"), 100) or None, "bytes": 0, **more}

    def _act_calendar_create(self, business: str, site: GoogleSite, args: dict) -> dict:
        """A new calendar owned by the account the act runs as, in the
        business's time zone, its description ending with CALENDAR_MARK. Nobody
        is told and nothing is shared: `calendar_share` does that, with the
        business's own people only. To hold the company's calls it is then
        named in the business's `calendars` (docs/google.md)."""
        _only_args(args, ("title", "description", "time_zone"))
        title = _need(args, "title", str, 200)
        description = _need(args, "description", str, 4000, required=False)
        zone = _need(args, "time_zone", str, 64, required=False) or site.time_zone
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise Refusal("time_zone: not a time zone name") from error
        body = {"summary": title, "description": (description.rstrip() + "\n\n" if description else "") + CALENDAR_MARK, "timeZone": zone}
        made = self._call(business, "POST", f"{CALENDAR}/calendars", None, body)
        calendar_id = made.get("id")
        if not isinstance(calendar_id, str) or not _CAL_ID_RE.fullmatch(calendar_id) or calendar_id == "primary":
            raise GoogleError("unexpected_answer")
        return self._calendar_done(calendar_id, made, time_zone=zone, undo="calendar_delete")

    def _act_calendar_share(self, business: str, site: GoogleSite, args: dict) -> dict:
        """The calendar shared with one of the business's own people, one of
        its own groups, or one of its own domains, as Google's access rule.
        Anyone outside the business's own domains is refused by code, whatever
        the founders' `outside` switch says: a company calendar holds its calls."""
        _only_args(args, ("calendar", "calendar_id", "type", "email", "domain", "role", "notify"))
        name, calendar_id, _found = self._company_calendar(business, site, args)
        kind, role = args.get("type", "user"), args.get("role", "reader")
        if kind not in ("user", "group", "domain"):
            raise Refusal("type: user, group or domain (never everyone)")
        if role not in CALENDAR_ROLES:
            raise Refusal("role: freeBusyReader, reader or writer (ownership stays the business's account's)")
        if kind == "domain":
            value = _need(args, "domain", str, 253).lower()
            if not _DOMAIN_RE.fullmatch(value):
                raise Refusal("domain: not a domain")
            if value not in site.own_domains:
                raise Refusal("domain: outside the business's own domains; a company calendar is shared only with its own people")
        else:
            value = _need(args, "email", str, 254)
            if not _EMAIL_RE.fullmatch(value):
                raise Refusal("email: not an address")
            value = value.lower()
            if not is_own(site, value):
                raise Refusal("email: outside the business's own domains; a company calendar is shared only with its own people")
        notify = _need(args, "notify", bool, required=False) or False
        made = self._call(business, "POST", f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/acl",
                          {"sendNotifications": "true" if notify else "false"}, {"role": role, "scope": {"type": kind, "value": value}})
        rule = made.get("id")
        if not isinstance(rule, str) or not _ACL_RULE_RE.fullmatch(rule):
            raise GoogleError("unexpected_answer")
        return {"id": calendar_id, "calendar_id": calendar_id, "calendar": name, "url": None, "revision": _line(made.get("etag"), 100) or None,
                "bytes": 0, "rule_id": rule, "role": role, "type": kind, "undo": "calendar_unshare"}

    def _act_calendar_unshare(self, business: str, site: GoogleSite, args: dict) -> dict:
        """One access rule taken off the calendar (`calendar_share`'s undo).
        An owner's rule is never taken off: that would lock the business out."""
        _only_args(args, ("calendar", "calendar_id", "rule_id"))
        name, calendar_id, _found = self._company_calendar(business, site, args)
        rule = _need(args, "rule_id", str, pattern=_ACL_RULE_RE)
        path = f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/acl/{urllib.parse.quote(rule, safe='')}"
        held = self._call(business, "GET", path, {"fields": "id,role"})
        if held.get("role") == "owner":
            raise Refusal("rule_id: an owner's access is never taken off by the lab")
        self._call(business, "DELETE", path)
        return {"id": calendar_id, "calendar_id": calendar_id, "calendar": name, "url": None, "revision": None, "bytes": 0, "rule_id": rule}

    def _act_calendar_delete(self, business: str, site: GoogleSite, args: dict) -> dict:
        """`calendar_create`'s undo: a calendar this desk made, only while it
        holds no event (Google deletes a calendar for good, so one with events
        is refused; cancel them first, into Calendar's trash)."""
        _only_args(args, ("calendar_id",))
        _name, calendar_id, found = self._company_calendar(business, site, args)
        quoted = urllib.parse.quote(calendar_id, safe="@")
        events = self._call(business, "GET", f"{CALENDAR}/calendars/{quoted}/events", {"maxResults": "1", "showDeleted": "false", "fields": "items(id)"})
        if events.get("items"):
            raise Refusal("calendar_id: it holds events; cancel them first (Calendar keeps them in its trash), then delete it")
        self._call(business, "DELETE", f"{CALENDAR}/calendars/{quoted}")
        return {"id": calendar_id, "calendar_id": calendar_id, "url": None, "title": _line((found or {}).get("summary"), 200), "revision": None, "bytes": 0}

    def _mails_outside(self, folder: str, site: GoogleSite, args: dict) -> bool:
        """Whether an update or a cancellation with `notify` mails someone
        outside who is already on the event. An event that cannot be read is
        taken to have one: the act itself then says what is wrong with it."""
        try:
            _name, calendar_id = self._calendar_id(site, args)
            event_id = _need(args, "event_id", str, pattern=_EVENT_ID_RE)
            self._notifies_outside(folder, _replace(site, outside=False),
                                   f"{CALENDAR}/calendars/{urllib.parse.quote(calendar_id, safe='@')}/events/{event_id}")
        except (Refusal, GoogleError):
            return True
        return False

    def _notifies_outside(self, business: str, site: GoogleSite, path: str) -> None:
        """An update or a cancellation with `notify` mails every attendee the
        event already has: anyone outside needs the founders' switch."""
        if site.outside:
            return
        event = self._call(business, "GET", path, {"fields": "attendees(email)"})
        if any(not is_own(site, str((p or {}).get("email") or "")) for p in event.get("attendees") or [] if isinstance(p, dict)):
            raise Refusal("outside_switch_off")


class MeetingDesk:
    """A founder's new meeting from the app (docs/google.md, "A new meeting from
    the app").

    An owner asks the session store (`POST /v1/t/{t}/calendar/requests`, their own
    sign-in; sessions/meetingrequests.py) for a meeting on a Google account they
    connected for the company themselves, or for the free times there. Every
    POLL_SECONDS this says, for each business with a Google configuration, what the
    lab can do (`POST /v1/calendar/requests/take` on the writers' port, as the
    relay: the connected accounts' addresses, never a credential), and gets the
    asks under way. Each one's outcome goes back
    (`POST /v1/calendar/requests/{id}/state`): `carried` before Google is asked,
    then `done` with the event's links and counts, or `refused` with a plain line.

    It acts as the asker's own connection and no other. The store names the
    connection and the address it was connected with; before anything is asked of
    Google, this checks that the connection still holds that address, that the
    address is the business's own, and that it is not VECTOR's seat; then Google
    itself says whose sign-in it is, on a token made for this ask, so one kept from
    before another person signed that connection in never acts for them. The store
    is trusted for who asked, as for the desk's starts: it is reached with the relay's
    token, over the lab's own network.

    The meeting is the `meeting_hold` act (above), with its rules: its own
    Meet link, the company's people and VECTOR's seat on it, nobody mailed, and
    people outside the company kept with the event until `meeting_invite`, behind
    the founders' `outside` switch. This never invites them.

    One ask, one meeting: the event's id is made from the business and the request,
    so an ask tried again (Google or the store didn't answer, or this broker
    started again) finds the event of the first try. Google that doesn't answer is
    asked again, less and less often, until the ask lapses.

    A log line has the business, the request and what happened: never an address, a
    title, a guest or a link.

    One thread for every business with a Google configuration. `store` is
    broker.py's `claude_store`: the store's writers' port as the relay."""

    POLL_SECONDS = 5
    AWAY_SECONDS = 300          # a store from before this, or one that doesn't take this business: asked again this much later
    CALLER = "app"
    TRANSIENT = ("google_unavailable", "google_busy", "not_json", "too_large")      # Google may have made it: never "nothing was made"
    AGAIN_SECONDS = (5, 15, 45, 120)        # between tries: each may make a Meet space before the event is refused
    _REQUEST_RE = re.compile(r"mtr_[0-9a-f]{24}")
    _ADDRESS_RE = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){1,5}")
    _EVENT_URL_RE = re.compile(r"https://(www|calendar)\.google\.com/[!-~]{1,1000}")

    # Google's refusals in the words the sheet shows. Anything else is OTHER.
    WORDS = {
        "consent_needed": "Google asks you to sign in again: connect this account once more in Connections.",
        "not_signed_in": "This account isn't connected in the lab any more: connect it in Connections.",
        "scope_missing": "The sign-in lacks the calendar permission: connect this account again and tick every box.",
        "customer_data_not_marked": "Say in Connections what holds customers' material in this account first.",
        "forbidden": "Google doesn't let this account write to its calendar.",
    }
    OTHER = "Google didn't take it. Nothing was made: try again in a few minutes."
    NOT_THEIRS = "This connection isn't that person's account any more: connect it again in Connections."
    NOT_AN_ASK = "The request wasn't an owner's for their own calendar."
    DELETED = "This meeting was made and deleted since. Ask for it again as a new one."
    ACT_OFF = "This company's Google settings don't let the lab put meetings on a calendar."

    @staticmethod
    def event_id(business: str, request_id: str) -> str:
        """The event's id in Google Calendar, the same for every try of one ask."""
        return "mtr" + hashlib.sha256(f"{business}/{request_id}".encode("ascii")).hexdigest()[:40]

    @staticmethod
    def account_name(connection) -> str:
        """The account of a Connections row: `google` is the default one."""
        return DEFAULT_ACCOUNT if connection == "google" else str(connection)[len("google."):]

    @staticmethod
    def terms(record, business: str, request_id: str, kind, now: float) -> str:
        """'' when `record` is an owner's ask of this business under this id,
        not expired, else why not."""
        if not isinstance(record, dict) or record.get("v") != 1:
            return "record"
        if record.get("tenant") != business:
            return "another_business"
        if record.get("request_id") != request_id or record.get("kind") != kind or kind not in ("meeting", "times"):
            return "another_request"
        if record.get("role") != "owner" or not isinstance(record.get("given_by"), str) or not record["given_by"]:
            return "not_an_owner"
        if not isinstance(record.get("connection"), str) or not re.fullmatch(r"google(\.[a-z][a-z0-9-]{0,30})?", record["connection"]):
            return "connection"
        if not isinstance(record.get("account"), str) or not MeetingDesk._ADDRESS_RE.fullmatch(record["account"]):
            return "account"
        asked = record.get("ask")
        if not isinstance(asked, dict) or set(asked) != ({"title", "start", "end", "guests"} if kind == "meeting" else {"day", "days", "minutes"}):
            return "ask"
        try:
            expires = datetime.fromisoformat(str(record.get("expires_at")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return "expired"
        return "" if expires > now else "expired"

    def __init__(self, google, store, log, clock=time.time, sleep=time.sleep):
        self.google, self.store, self.log, self.clock, self.sleep = google, store, log, clock, sleep
        self.quiet: dict = {}          # business -> not asked again before this
        self.tries: dict = {}          # request id -> (tries Google didn't answer, not again before this)

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self.run, name="meeting-desk", daemon=True)
        thread.start()
        self.log(event="meeting_desk", result="on", businesses=sorted(self.google.sites))
        return thread

    def run(self) -> None:
        while True:
            for business in sorted(self.google.sites):
                try:
                    self.once(business)
                except Exception as error:  # noqa: BLE001 - one bad pass is a log line; the next tries again
                    self.log(event="meeting_desk", result="failed", business=business, reason=type(error).__name__[:40])
            self.sleep(self.POLL_SECONDS)

    def lab(self, business: str) -> dict:
        """What the lab can do for this business, as the store keeps it."""
        site, accounts = self.google.sites[business], []
        for account in self.google.accounts(business):
            address = self.google.address_of(business, account)
            if not self.google.signed_in(business, account) or not self._ADDRESS_RE.fullmatch(address):
                continue
            try:
                self.google.site_for(business, account)
                marked = True
            except GoogleError:
                marked = False
            accounts.append({"connection": "google" if account == DEFAULT_ACCOUNT else f"google.{account}", "address": address, "marked": marked})
        return {"accounts": accounts, "act": "meeting_hold" in site.acts, "outside": bool(site.outside), "seat": site.seat, "time_zone": site.time_zone,
                "own_domains": list(site.own_domains)[:10], "own_addresses": list(site.own_addresses)[:10],
                "people": [{"name": name, "address": email} for name, (_users, email) in sorted(site.founders.items())][:20]}

    def once(self, business: str) -> list:
        """One pass: each ask's outcome, as words."""
        if self.clock() < self.quiet.get(business, 0):
            return []
        status, answer = self.store("POST", "/v1/calendar/requests/take", business, {"schema": 1, "lab": self.lab(business)})
        if status in (400, 401, 403, 404, 405):
            # A store from before this, or a company it doesn't keep.
            self.quiet[business] = self.clock() + self.AWAY_SECONDS
            self.log(event="meeting_desk", result="store_refused", business=business, store_status=status)
            return []
        if status != 200 or not isinstance(answer, dict):
            return []
        asked = [r for r in (answer.get("requests") or [])[:10] if isinstance(r, dict)]
        self.tries = {rid: held for rid, held in self.tries.items() if self.clock() - held[1] < 3600}
        return [self._carry(business, request) for request in asked if self.clock() >= self.tries.get(request.get("request_id"), (0, 0))[1]]

    def _carry(self, business: str, request) -> str:
        rid = request.get("request_id")
        if not isinstance(rid, str) or not self._REQUEST_RE.fullmatch(rid):
            return "unreadable"
        kind, record = request.get("kind"), request.get("record")
        why = self.terms(record, business, rid, kind, self.clock())
        if why:
            return self._refused(business, rid, kind, why, self.NOT_AN_ASK)
        account = self.account_name(record["connection"])
        site = self.google.sites[business]
        if (account not in self.google.accounts(business) or self.google.address_of(business, account) != record["account"]
                or not is_own(site, record["account"]) or record["account"] == site.seat):
            return self._refused(business, rid, kind, "not_their_account", self.NOT_THEIRS)
        if request.get("state") == "queued" and self._say(business, rid, "carried", "Asking Google.") != 200:
            return "store_away"
        try:
            if not self._is(business, account, record["account"]):
                return self._refused(business, rid, kind, "another_sign_in", self.NOT_THEIRS)
            result, line = (self._meeting if kind == "meeting" else self._times)(business, account, rid, record["ask"])
        except Refusal as refusal:
            words = self.DELETED if refusal.why.startswith("event_id: made before") else self.ACT_OFF if refusal.why == "act_not_listed" else self.OTHER
            return self._refused(business, rid, kind, refusal.why.split(":")[0][:40], words)
        except GoogleError as error:
            if error.reason in self.TRANSIENT:
                # Asked again in a moment: the event's id finds one Google made without saying so.
                tries = self.tries.get(rid, (0, 0))[0]
                self.tries[rid] = (tries + 1, self.clock() + self.AGAIN_SECONDS[min(tries, len(self.AGAIN_SECONDS) - 1)])
                self.log(event="meeting_desk", result="google_away", business=business, request_id=rid, kind=kind, reason=error.reason, google_status=error.status)
                return "google_away"
            return self._refused(business, rid, kind, error.reason, self.WORDS.get(error.reason, self.OTHER), google_status=error.status)
        said = self._say(business, rid, "done", line, result)
        self.log(event="meeting_desk", result="done", business=business, request_id=rid, kind=kind, told=said == 200)
        return "done" if said == 200 else "done_untold"

    def _is(self, business: str, account: str, address: str) -> bool:
        """Google's own word for whose sign-in the connection holds now."""
        folder = account_folder(business, account)
        # The token held may be the earlier sign-in's.
        self.google.forget_token(folder)
        who = self.google._call(folder, "GET", USERINFO)
        return isinstance(who, dict) and who.get("email_verified") in (True, "true") and str(who.get("email") or "").lower() == address

    def _meeting(self, business: str, account: str, rid: str, asked: dict) -> tuple:
        site = self.google.sites[business]
        made = self.google.act(business, "meeting_hold", {"account": account, "title": asked["title"], "start": asked["start"], "end": asked["end"],
                                                          "guests": asked["guests"]}, rid, self.CALLER, accounts=(account,), event_id=self.event_id(business, rid))
        url = made.get("url")
        return {"url": url if isinstance(url, str) and self._EVENT_URL_RE.fullmatch(url) else None, "meet": made.get("meet"),
                "people": made["attendees"] - (1 if made["vector"] else 0), "seat": bool(site.seat) and made["vector"],
                "guests_waiting": made["guests_waiting"]}, "It's on your calendar."

    def _times(self, business: str, account: str, _rid: str, asked: dict) -> tuple:
        return self.google.own_free_times(business, account, asked["day"], asked["days"], asked["minutes"]), "Free times read."

    # ---- the store

    def _refused(self, business: str, rid: str, kind, why: str, line: str, **more) -> str:
        self._say(business, rid, "refused", line)
        self.log(event="meeting_desk", result="refused", business=business, request_id=rid, kind=str(kind)[:10], reason=why, **more)
        return "refused"

    def _say(self, business: str, rid: str, state: str, line: str, result: dict | None = None) -> int:
        return self.store("POST", f"/v1/calendar/requests/{rid}/state", business,
                          {"schema": 1, "state": state, "line": line, **({"result": result} if result is not None else {})})[0]
