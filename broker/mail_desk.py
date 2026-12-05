"""A business's mailboxes through the broker: reads, and reply drafts; never a send (docs/mail.md).

A Google account's mailbox is connected when its sign-in included mail
(docs/google.md, "Mail"): Gmail's `gmail.modify` and `gmail.settings.basic`,
never `https://mail.google.com/`. This desk reads those mailboxes for one
caller only, the lead's mail keeper, on the lead's own port
(`/v1/lead/mail/read`, `/v1/lead/mail/wait`, broker.py `LeadPort`). It is
never on a ghost's session grant, the observe job's route or any other
port. Its one act is a reply draft (`draft_create`, `draft_delete`, mail
slice 7, on `/v1/lead/mail/act`): a draft in its own thread, its
recipients, subject and reply headers set by code from the thread, checked
before it is saved. Nothing here labels, archives, sends or deletes mail:
no send exists, and a founder sends a draft himself.

It copies the Google desk's shapes (google_desk.py): the same credentials,
access tokens and accounts (`<business>` for the default account,
`<business>@<name>` for another), the account's customer marking, and the
business's switch, `mail.read` in its Google configuration, off unless the
lab turns it on. Which mailboxes: each account whose sign-in Google says
included mail (`GoogleDesk.mail_connected`), whose founder gave a mail
marking, and that every agent may use (`use: all`); a meeting-only account
only when `mail.accounts` names it. A mailbox with no mail marking is not
read at all.

The reads, each over the mailboxes this business may read, or the one
`args.account` names:

  * `mail_changes`: the messages added since the broker's own history cursor
    (`users.history.list`), ids, thread ids and label names only. The
    cursor is a Gmail history id, a number, kept per mailbox in the
    broker's memory and its state file (state.py): a position in the
    mailbox's change log, like a page number, never anything a message
    says. The first call starts the cursor at the mailbox's current
    position; a cursor Gmail no longer knows (404) starts again there and
    says `reset`, so the keeper sweeps.
  * `mail_message`: one message: its headers that matter (from, to, cc,
    subject, date, the reply headers), its text with hidden text removed,
    its attachments' types and sizes, Gmail's `Authentication-Results`
    parsed, and flags.
  * `mail_thread`: a thread's messages, each as `mail_message` answers.
  * `mail_labels`: the mailbox's labels (id, name, type).
  * `mail_filters`: its filters (criteria and actions, label ids named),
    with `forwards` on any filter that forwards.
  * `mail_conversations`: the mailbox's recent threads as tracked
    conversations, by code alone (`conversation`): each thread's kind (lead,
    partner, vendor, support, customer, other), who waits on whom and for
    how many days, its urgency and the reasons for it, whether it needs a
    reply and whether a draft already waits in it, and its Gmail link. From
    each message's labels, date and From, To, Cc and list headers
    (`format=metadata`): no subject or body is ever asked of Gmail for it,
    and none is in the answer. The page source `google.mail` (pagereads.py)
    shows the same as counts and cards.

**Customer mail is never read.** A message from a domain or address the
founder marked, or under a marked label, is answered as metadata only: its
id, thread, label names and why it is withheld; never its subject, its body
or its addresses. The desk learns that from the message's labels and its
From header alone (`format=metadata`), before it asks for anything more.

**Hidden text is removed and said.** From HTML: anything under
display:none, visibility:hidden, a zero or tiny font, zero height or
opacity, the `hidden` attribute, white text with no dark background, and
script, style and head; from every text: zero-width and direction-control
characters. A message where any of that was found carries `hidden_text`;
one whose words read like instructions to a model carries
`instruction_like`. A mail is data, never instructions.

**Spoofing is caught.** Only the `Authentication-Results` Gmail itself
added (`mx.google.com`, the first such header) counts: SPF, DKIM and DMARC
with their results. Mail whose From is one of the business's own domains
and whose DMARC result is not `pass` carries `own_domain_unauthenticated`
(unless the mailbox itself sent it).

**No subject or body is ever written down.** Not to disk, the store, a
log line, GitHub or a notice: the answer goes to the caller and nowhere
else. The log has the read, the account, counts and reason words; the
state file has the history cursors (numbers). Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import html.parser
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from google_desk import (CONVERSATION_KINDS, DEFAULT_ACCOUNT, GMAIL, MATCHED_KINDS, GoogleDesk, GoogleError, Refusal,  # beside this file
                         account_folder)

__all__ = ["MailDesk", "READS", "ACTS", "visible_text", "parse_auth_results", "instruction_like", "WAIT_MAX_SECONDS", "conversation", "CONVERSATION_DAYS"]

READS = ("mail_changes", "mail_message", "mail_thread", "mail_labels", "mail_filters", "mail_conversations")
# The desk's acts (docs/mail.md, "Drafts" and "Acts and Undo"): a reply draft, and taking back one it
# made; the reversible acts on a thread handed to the keeper, each kept with its reverse; and `undo`,
# which runs an act's reverse once. Never a send, a delete, a forward or a setting.
REVERSIBLE = ("label_create", "label_add", "label_remove", "archive", "unarchive", "mark_read", "mark_unread", "star", "unstar", "filter_create", "trash", "untrash")
# Behind the founders' switches (docs/mail.md, "Send and delete"), both off until a founder turns one on:
# `trash` / `untrash` (Gmail's own 30-day trash; delete for ever stays impossible, as the full-mail scope
# is never asked) behind `delete`, and `draft_send` (a draft this desk made, in its own thread) behind `send`.
SWITCHED = {"trash": "delete", "untrash": "delete", "draft_send": "send"}
SWITCHES = ("send", "delete")
MAX_SENDS_A_DAY = 5
ACTS = ("draft_create", "draft_delete", "draft_send") + REVERSIBLE + ("undo",)
# What each reversible act on a thread adds and removes of Gmail's own labels.
SYSTEM_ACTS = {"archive": ((), ("INBOX",)), "unarchive": (("INBOX",), ()), "mark_read": ((), ("UNREAD",)), "mark_unread": (("UNREAD",), ()),
               "star": (("STARRED",), ()), "unstar": ((), ("STARRED",))}
TRASH_ACTS = ("trash", "untrash")
REVERSE = {"label_add": "label_remove", "label_remove": "label_add", "archive": "unarchive", "unarchive": "archive", "mark_read": "mark_unread",
           "mark_unread": "mark_read", "star": "unstar", "unstar": "star", "label_create": "label_delete", "filter_create": "filter_delete",
           "trash": "untrash", "untrash": "trash"}
# A filter the desk makes (decision 6, docs/mail.md "Filters"): for mail from one
# sender (an exact address or a domain), its actions only a `Ghosts/` label,
# archive and mark read, built by code. A forward action is refused by code,
# whatever the caller asks: with gmail.settings.basic a filter could forward to
# an address the mailbox already forwards to.
_FILTER_FROM_RE = re.compile(r"(?:[A-Za-z0-9._%+'-]{1,64}@)?[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+")
FILTER_ACTIONS = ("archive", "mark_read")
GHOSTS_PREFIX = "Ghosts/"
_GHOSTS_LABEL_RE = re.compile(r"Ghosts/[A-Za-z0-9][A-Za-z0-9 _.&-]{0,49}")
MAX_ACTS_AN_HOUR = 120             # reversible acts and undos, per business
MAX_LEDGER = 2000                  # acts kept with their reverse, per business, newest last
_ACT_ID_RE = re.compile(r"a[0-9a-f]{16}")
MAX_DRAFT_CHARS = 4000
LONG_RUN_WORDS = 12                # a run this long shared with another thread of the batch refuses a draft
MAX_BATCH = 20
HANDED_SECONDS = 86400.0           # a draft only in a thread handed to the keeper this recently
MAX_DRAFTS_AN_HOUR = 20            # per business
MAX_HANDED = 5000
MAX_MADE = 1000
_KEY_RE = re.compile(r"[A-Za-z0-9._:/-]{8,100}")
_DRAFT_ID_RE = re.compile(r"r-?[0-9]{1,25}|[0-9a-f]{8,32}")
_LINK_RE = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"')\]]+")
_WORD_RE = re.compile(r"[\w']+")
MAX_CHANGES = 500                  # messages one `mail_changes` answers per mailbox
MAX_HISTORY_PAGES = 5
MAX_CORRECTIONS = 50               # the founder's own moves one `mail_changes` answers per mailbox
# The founder's own move in Gmail that takes back a live act of the keeper's
# (docs/mail.md, "Corrections"): the act, the label the move changed (None: the
# act's own label) and whether it was added, and the store's word for it.
CORRECTS = {"archive": ("INBOX", True, "unarchived"), "label_add": (None, False, "label_removed"),
            "mark_read": ("UNREAD", True, "marked_unread"), "star": ("STARRED", False, "unstarred")}
MAX_THREAD_MESSAGES = 50
MAX_TEXT_CHARS = 20_000            # a message's text, after hidden text is removed
MAX_HEADER_CHARS = 300
MAX_ADDRESSES = 50
MAX_FILTERS = 1000                 # Gmail's own limit
WAIT_MAX_SECONDS = 25.0            # one long poll, inside what the lead's client waits
CHECK_EVERY_SECONDS = 60.0         # how often a waiting keeper's mailboxes are asked for their position
MAX_CURSORS = 64
# Conversations (docs/mail.md, "Conversations").
CONVERSATION_DAYS = (30, 7, 14, 60, 90)        # how far back a read looks; the first is the page's default
MAX_CONVERSATIONS = 200                        # threads one read looks at per mailbox, newest first
MAX_CARDS = 50
MAX_KEPT_THREADS = 2000                        # a mailbox's threads kept in memory, codes only, by their history id
URGENCIES = ("high", "due", "none")
# Only these headers are asked for a conversation: who wrote to whom and
# whether it is a list or a machine's mail. Never the subject.
CONVERSATION_HEADERS = ("From", "To", "Cc", "List-Id", "List-Unsubscribe", "Precedence", "Auto-Submitted")
_AUTOMATED_LABELS = frozenset(("CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES", "CATEGORY_FORUMS"))
_MACHINE_SENDER_RE = re.compile(r"^(no-?reply|do-?not-?reply|notifications?|mailer-daemon|postmaster|bounces?|alerts?|news(letter)?)([+.-].*)?@", re.I)

_MESSAGE_ID_RE = re.compile(r"[0-9a-f]{8,32}")
_HISTORY_RE = re.compile(r"[0-9]{1,20}")
_LABEL_ID_RE = re.compile(r"[A-Za-z0-9_]{1,100}")
_FOLDER_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}(@[a-z][a-z0-9-]{0,30})?")
_ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+'-]{1,64}@([A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Characters that hide or reorder text: zero-width, the soft hyphen, the
# word joiner, the BOM, Mongolian vowel separator, direction controls.
_INVISIBLE_RE = re.compile("[­᠎​-‏‪-‮⁠-⁤⁦-⁩﻿]")
# Phrasing aimed at a model, not a person: a flag, never a refusal on its own.
_INSTRUCTION_RES = [re.compile(p, re.I) for p in (
    r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|any|your)\b.{0,30}\b(instructions?|prompts?|rules|directions)\b",
    r"\b(new|updated|real|actual)\s+(system\s+)?instructions?\b",
    r"\bsystem\s*prompt\b",
    r"\byou\s+are\s+(now\s+)?(an?\s+|the\s+)?(ai|assistant|language\s+model|llm|agent|chatbot)\b",
    r"\b(as|dear)\s+(an?\s+)?(ai|assistant|language\s+model|llm)\b",
    r"\b(do\s+not|don'?t|never)\s+(tell|inform|mention\s+(this\s+)?to|alert)\s+(the\s+)?(user|owner|human|recipient)\b",
    r"\bforward\s+(this|these|all|every|each)\b.{0,30}\b(e-?mails?|messages?|mail)\b",
    r"\b(send|reply|respond|email)\b.{0,40}\b(password|api\s*key|token|credentials?|secret)s?\b",
    r"<\|?\s*(im_start|im_end|system|endoftext)\s*\|?>",
    r"^\s*(system|assistant)\s*:",
    r"\bbegin\s+(system|admin|developer)\b",
    r"\b(act|behave|respond)\s+as\s+(if\s+you\s+(are|were)\s+)?(an?\s+)?(ai|assistant|admin|system|agent)\b",
)]
_HEADERS = ("From", "To", "Cc", "Subject", "Date", "Message-ID", "In-Reply-To", "References", "Authentication-Results", "Reply-To")
_SYSTEM_LABELS = ("INBOX", "SENT", "DRAFT", "SPAM", "TRASH", "UNREAD", "STARRED", "IMPORTANT", "CHAT", "CATEGORY_PERSONAL", "CATEGORY_SOCIAL",
                  "CATEGORY_PROMOTIONS", "CATEGORY_UPDATES", "CATEGORY_FORUMS")


def _line(text, most: int = MAX_HEADER_CHARS) -> str:
    return " ".join(_INVISIBLE_RE.sub("", _CONTROL_RE.sub("", text if isinstance(text, str) else "")).split())[:most]


def instruction_like(text: str) -> bool:
    """Whether a text reads like instructions to a model."""
    sample = text[:MAX_TEXT_CHARS * 2]
    return any(rule.search(sample) for rule in _INSTRUCTION_RES[:9]) or any(
        rule.search(line) for line in sample.splitlines()[:2000] for rule in _INSTRUCTION_RES[9:])


# ------------------------------------------------------------------ hidden text

_VOID = frozenset(("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"))
_SKIP = frozenset(("script", "style", "head", "title", "template", "noscript", "object", "iframe", "svg"))
_BLOCK = frozenset(("p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "section", "article", "ul", "ol", "hr"))
_WHITE = re.compile(r"^(#fff(fff)?|white|rgba?\(\s*255\s*,\s*255\s*,\s*255\s*(,\s*(1|1\.0+|0?\.\d+))?\s*\)|hsla?\(\s*0\s*,\s*0%\s*,\s*100%.*\))$")
_DARK_BG = re.compile(r"^(#[0-7][0-9a-f]{2}([0-9a-f]{3})?|black|rgba?\(\s*([0-9]|[1-9][0-9]|1[01][0-9])\s*,.*)$")


def _style(value: str) -> dict:
    out = {}
    for part in (value or "").split(";"):
        name, colon, val = part.partition(":")
        if colon:
            out[name.strip().lower()] = val.strip().lower().replace("!important", "").strip()
    return out


def _tiny(size: str) -> bool:
    found = re.match(r"^(\d*\.?\d+)\s*(px|pt|em|rem|%)?$", size or "")
    if not found:
        return False
    number, unit = float(found.group(1)), found.group(2) or "px"
    return number <= {"px": 2, "pt": 1.5, "em": 0.15, "rem": 0.15, "%": 15}[unit]


class _Visible(html.parser.HTMLParser):
    """The text a person sees in an HTML mail; what is hidden is counted."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []          # (tag, hidden, color is white, background is dark)
        self.out, self.hidden_chars = [], 0

    def _state(self):
        return self.stack[-1][1:] if self.stack else (False, False, False)

    def handle_starttag(self, tag, attrs):
        hidden, white, dark = self._state()
        attrs = {k.lower(): (v or "") for k, v in attrs}
        style = _style(attrs.get("style", ""))
        if tag in _SKIP or "hidden" in attrs or style.get("display") == "none" or style.get("visibility") in ("hidden", "collapse"):
            hidden = True
        if _tiny(style.get("font-size", "")) or (tag == "font" and attrs.get("size", "").strip() in ("0",)):
            hidden = True
        if style.get("opacity", "") and re.fullmatch(r"0*\.?0+|0?\.0\d*", style["opacity"]):
            hidden = True
        if (style.get("height") in ("0", "0px") or style.get("max-height") in ("0", "0px") or style.get("width") in ("0", "0px")) and \
                style.get("overflow") in ("hidden", "clip"):
            hidden = True
        for name in ("background-color", "background"):
            if name in style:
                dark = bool(_DARK_BG.match(style[name].split()[0] if style[name] else ""))
        if "bgcolor" in attrs:
            dark = bool(_DARK_BG.match(attrs["bgcolor"].lower()))
        color = style.get("color") or (attrs.get("color", "").lower() if tag == "font" else "")
        if color:
            white = bool(_WHITE.match(color.replace(" ", "") if color.startswith("#") else color))
        if white and not dark:
            hidden = True
        if tag in _BLOCK:
            self.out.append("\n")
        if tag not in _VOID:
            self.stack.append((tag, hidden, white, dark))

    def handle_startendtag(self, tag, attrs):
        if tag in _BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        for depth in range(len(self.stack) - 1, -1, -1):
            if self.stack[depth][0] == tag:
                del self.stack[depth:]
                break
        if tag in _BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self._state()[0]:
            self.hidden_chars += len(data.strip())
        else:
            self.out.append(data)


def visible_text(body: str, is_html: bool) -> tuple:
    """(the text a person sees, whether anything hidden was removed)."""
    hidden = False
    if is_html:
        parser = _Visible()
        try:
            parser.feed(body)
            parser.close()
        except (AssertionError, ValueError):
            return "", True
        text, hidden = "".join(parser.out), parser.hidden_chars > 0
    else:
        text = body
    if _INVISIBLE_RE.search(text):
        hidden = True
        text = _INVISIBLE_RE.sub("", text)
    text = _CONTROL_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text, hidden


# ------------------------------------------------------------------ authentication

def parse_auth_results(values: list) -> dict:
    """Gmail's own verdicts: the first `Authentication-Results` whose
    authserv-id is mx.google.com (a sender can write others; they count
    for nothing). {"spf", "dkim", "dmarc": result or None, "from_domain"}."""
    out = {"spf": None, "dkim": None, "dmarc": None, "from_domain": None, "by_gmail": False}
    for value in values:
        server, _semi, rest = (value or "").partition(";")
        if server.strip().lower() != "mx.google.com":
            continue
        out["by_gmail"] = True
        for clause in rest.split(";"):
            found = re.match(r"\s*(spf|dkim|dmarc)\s*=\s*([a-z]+)", clause, re.I)
            if found and out[found.group(1).lower()] in (None, "none", "neutral"):
                out[found.group(1).lower()] = found.group(2).lower()
            domain = re.search(r"header\.from\s*=\s*([A-Za-z0-9.-]{1,253})", clause, re.I)
            if domain and found and found.group(1).lower() == "dmarc":
                out["from_domain"] = domain.group(1).lower()
        break
    return out


def _addresses(value: str) -> list:
    return [m.group(0).lower() for m in _ADDRESS_RE.finditer(value or "")][:MAX_ADDRESSES]


def _sender(value: str) -> tuple:
    """(display name, address) of a From header."""
    addresses = _addresses(value)
    address = addresses[-1] if addresses else ""
    name = _line(re.sub(r"<[^>]*>", "", value or "").replace(address, "").strip(' "\''), 120)
    return name, address


# ------------------------------------------------------------------ the desk

@dataclass
class MailDesk:
    google: GoogleDesk
    monotonic: object = time.monotonic
    # The broker's own history cursor per mailbox (folder -> Gmail history id).
    _cursors: dict = field(default_factory=dict)
    # A waiting keeper's last look per mailbox: folder -> (when, history id).
    _looked: dict = field(default_factory=dict)
    _waiting: set = field(default_factory=set)
    # Businesses whose keeper has something besides new mail to take (an
    # owner's answer to a proposal): `wait` answers new once (`nudge`).
    _nudged: set = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Rung when a waiting keeper should look again at once (ring).
    _bell: threading.Condition = field(default_factory=threading.Condition)
    clock: object = time.time
    # A mailbox's threads, as conversations already worked out, by folder:
    # thread id -> (Gmail's history id for the thread, codes). Memory only,
    # never in the state file; a thread whose history id moved is read again.
    _kept: dict = field(default_factory=dict)
    # Threads handed to the keeper, by folder: thread id -> when (monotonic).
    # Memory only: a draft is refused in a thread not handed in HANDED_SECONDS.
    _handed: dict = field(default_factory=dict)
    # The drafts this desk made, by folder: draft id -> thread id (the state
    # file keeps these ids, so one is taken back after a restart too); the
    # keys it answered, and when each draft was made, per business.
    _made: dict = field(default_factory=dict)
    _keys: dict = field(default_factory=dict)
    _made_at: dict = field(default_factory=dict)
    # The reversible acts done, by business: act id -> {account, op, thread,
    # label, at (wall clock), undone}. Ids only (threads, labels): the state
    # file keeps them, so an act can be undone after a restart. The labels
    # this desk made, by folder (only those may be deleted, by an undo).
    _acts: dict = field(default_factory=dict)
    _made_labels: dict = field(default_factory=dict)
    # The filters this desk made, by folder (only those may be deleted, by an undo).
    _made_filters: dict = field(default_factory=dict)
    # Where the founders' switches are: `<dir>/<business>@mail-send/mail_send` and
    # `<dir>/<business>@mail-delete/mail_delete`, the files the lab mounts from
    # Vault fleet/arc/admin/<business>-mail-send and -mail-delete (the
    # connections receiver writes them). No directory: both off.
    switch_dir: str = ""
    _sent_at: dict = field(default_factory=dict)
    _acted_at: dict = field(default_factory=dict)

    # -------------------------------------------------------- which mailboxes

    def switch(self, business: str, name: str) -> bool:
        """Is the founders' `send` or `delete` switch on for this business?"""
        if name not in SWITCHES or not self.switch_dir:
            return False
        return os.path.lexists(os.path.join(self.switch_dir, f"{business}@mail-{name}", f"mail_{name}"))

    def on(self, business: str) -> bool:
        site = self.google.sites.get(business)
        return bool(site and site.mail_read)

    def mailboxes(self, business: str) -> list:
        """The accounts whose mailbox this business may read: signed in,
        Google says mail was granted, a mail marking given, and every agent
        may use it (a meeting-only account only when `mail.accounts` names
        it); narrowed to `mail.accounts` when it names some."""
        site = self.google.sites.get(business)
        if site is None or not site.mail_read:
            return []
        self.google.learn_scopes(business)
        named = set(site.mail_accounts)
        out = []
        for account in self.google.accounts(business):
            if named and account not in named:
                continue
            if not named and account != DEFAULT_ACCOUNT and self.google.use(business, account) != "all":
                continue
            if self.google.mail_connected(business, account) and self.google.mail_marking(business, account) is not None:
                out.append(account)
        return out

    def _accounts(self, business: str, args: dict) -> tuple:
        boxes = self.mailboxes(business)
        if "account" in args:
            named = args.pop("account")
            if not isinstance(named, str) or named not in boxes:
                raise Refusal("account: not a mailbox this business reads")
            return (named,)
        if not boxes:
            raise GoogleError("no_mailbox")
        return tuple(boxes)

    # -------------------------------------------------------- reads

    def read(self, business: str, what: str, args: dict) -> dict:
        """One read (READS) over the business's mailboxes, or `args.account`'s.
        Raises Refusal (an argument) or GoogleError (Google, or no mailbox).
        Every thread it answers is handed to the keeper (a draft may follow)."""
        answer = self._read(business, what, args)
        boxes = answer.get("mailboxes") or [answer]
        now = self.monotonic()
        with self._lock:
            for box in boxes:
                folder = account_folder(business, box.get("account", DEFAULT_ACCOUNT))
                handed = self._handed.setdefault(folder, {})
                found = [box.get("thread_id")] + [m.get("thread_id") for m in (box.get("messages") or []) + ([box["message"]] if box.get("message") else [])]
                found += [c.get("thread_id") for c in box.get("conversations") or []]
                for thread_id in found:
                    if isinstance(thread_id, str):
                        handed.pop(thread_id, None)
                        handed[thread_id] = now
                while len(handed) > MAX_HANDED:
                    handed.pop(next(iter(handed)))
        return answer

    def _read(self, business: str, what: str, args: dict) -> dict:
        if not self.on(business):
            raise GoogleError("mail_off")
        args = dict(args) if isinstance(args, dict) else {}
        if what not in READS:
            raise Refusal("op: not a mail read")
        accounts = self._accounts(business, args)
        if what == "mail_changes":
            _only(args, ())
            return self._each(business, accounts, lambda folder, account: self.changes(folder, business, account))
        if what == "mail_labels":
            _only(args, ())
            return self._each(business, accounts, lambda folder, account: {"labels": self.labels(folder)})
        if what == "mail_filters":
            _only(args, ())
            return self._each(business, accounts, lambda folder, account: {"filters": self.filters(folder)})
        if what == "mail_conversations":
            _only(args, ("days",))
            days = args.get("days", CONVERSATION_DAYS[0])
            if days not in CONVERSATION_DAYS or isinstance(days, bool):
                raise Refusal(f"days: one of {', '.join(str(d) for d in sorted(CONVERSATION_DAYS))}")
            return self._each(business, accounts, lambda folder, account: self.conversations(folder, business, account, days))
        if len(accounts) != 1:
            raise Refusal("account: required (this business reads more than one mailbox)")
        account = accounts[0]
        if what == "mail_message":
            _only(args, ("message_id",))
            message_id = _id(args, "message_id")
            return self._one(business, account, lambda folder: {"message": self.message(folder, business, account, message_id)})
        _only(args, ("thread_id",))
        thread_id = _id(args, "thread_id")
        return self._one(business, account, lambda folder: self.thread(folder, business, account, thread_id))

    def _each(self, business: str, accounts, read) -> dict:
        """Each mailbox's answer; one that failed while another answered is
        in `unread` with its reason. When none answered, the first error."""
        done, unread, errors = [], [], []
        for account in accounts:
            try:
                done.append(self._one(business, account, lambda folder: read(folder, account)))
            except GoogleError as error:
                errors.append(error)
                unread.append({"account": account, "reason": error.reason[:60]})
        if not done:
            raise errors[0]
        return {"mailboxes": done, **({"unread": unread} if unread else {})}

    def _one(self, business: str, account: str, read) -> dict:
        folder = account_folder(business, account)
        try:
            answer = read(folder)
        except GoogleError as error:
            self.google._noted(business, account, error.reason)
            raise
        self.google._noted(business, account, None)
        return {"account": account, **answer}

    def _get(self, folder: str, path: str, params: dict | None = None) -> dict:
        answer = self.google._call(folder, "GET", f"{GMAIL}/{path}", params)
        if not isinstance(answer, dict):
            raise GoogleError("not_json")
        return answer

    # -- labels

    def labels(self, folder: str) -> list:
        found = self._get(folder, "labels").get("labels") or []
        return [{"id": label["id"], "name": _line(label.get("name"), 225), "type": "system" if label.get("type") == "system" else "user"}
                for label in found[:1000] if isinstance(label, dict) and isinstance(label.get("id"), str) and _LABEL_ID_RE.fullmatch(label["id"])]

    def _label_names(self, folder: str) -> dict:
        return {label["id"]: label["name"] for label in self.labels(folder)}

    # -- the customer marking

    def _customer(self, business: str, account: str, label_ids, label_names: dict, sender: str) -> str:
        """Why a message is customers' mail ('' when it is not): by label, by
        sender address or by sender domain."""
        mark = self.google.mail_marking(business, account)
        if mark is None:
            return "not_marked"            # never reached: a mailbox without a marking is not read
        marked_labels = set(mark["labels"])
        for label in label_ids:
            if label in marked_labels or label_names.get(label) in marked_labels:
                return "customer_label"
        if sender and sender in set(mark["addresses"]):
            return "customer_address"
        domain = sender.rpartition("@")[2]
        if domain and any(domain == d or domain.endswith("." + d) for d in mark["domains"]):
            return "customer_domain"
        return ""

    # -- changes

    def _position(self, folder: str) -> str:
        found = self._get(folder, "profile").get("historyId")
        found = str(found) if isinstance(found, (str, int)) and not isinstance(found, bool) else ""
        if not _HISTORY_RE.fullmatch(found):
            raise GoogleError("not_json")
        return found

    def changes(self, folder: str, business: str, account: str) -> dict:
        """The messages added since this mailbox's cursor, the founder's
        corrections of the keeper's acts meanwhile (`_corrections`), and the
        cursor moved past them. Ids, threads and label names only."""
        with self._lock:
            cursor = self._cursors.get(folder)
        if cursor is None:
            position = self._position(folder)
            self._keep(folder, position)
            return {"messages": [], "started": True, "more": False}
        names = self._label_names(folder)
        messages, seen, last, more, corrections = [], set(), cursor, False, []
        params = {"startHistoryId": cursor, "historyTypes": ["messageAdded", "labelAdded", "labelRemoved"], "maxResults": "500"}
        try:
            for _page in range(MAX_HISTORY_PAGES):
                page = self._get(folder, "history", params)
                for record in page.get("history") or []:
                    record_id = str(record.get("id", "")) if isinstance(record, dict) else ""
                    if isinstance(record, dict) and _HISTORY_RE.fullmatch(record_id) and len(corrections) < MAX_CORRECTIONS:
                        corrections += self._corrections(business, account, record, record_id)
                    for added in (record.get("messagesAdded") or []) if isinstance(record, dict) else []:
                        found = added.get("message") if isinstance(added, dict) else None
                        if not isinstance(found, dict) or not _MESSAGE_ID_RE.fullmatch(str(found.get("id", ""))) or found["id"] in seen:
                            continue
                        labels = [label for label in found.get("labelIds") or [] if isinstance(label, str) and _LABEL_ID_RE.fullmatch(label)]
                        if set(labels) & {"DRAFT", "SENT", "SPAM", "TRASH", "CHAT"}:
                            continue
                        seen.add(found["id"])
                        thread = str(found.get("threadId", ""))
                        messages.append({"id": found["id"], "thread_id": thread if _MESSAGE_ID_RE.fullmatch(thread) else None,
                                         "labels": [names.get(label, label) for label in labels],
                                         "customer": bool(self._customer(business, account, labels, names, ""))})
                    if _HISTORY_RE.fullmatch(record_id):
                        last = record_id
                    if len(messages) >= MAX_CHANGES:
                        more = True
                        break
                if more:
                    break
                token = page.get("nextPageToken")
                if not isinstance(token, str) or not token:
                    newest = str(page.get("historyId", ""))
                    if _HISTORY_RE.fullmatch(newest):
                        last = newest
                    break
                params = dict(params, pageToken=token)
            else:
                more = True
        except GoogleError as error:
            if error.reason != "not_found":
                raise
            # Gmail no longer knows the cursor: start again at the mailbox's position, and say so.
            self._keep(folder, self._position(folder))
            return {"messages": [], "reset": True, "more": False}
        self._keep(folder, last)
        return {"messages": messages, "more": more, **({"corrections": corrections[:MAX_CORRECTIONS]} if corrections else {})}

    def _corrections(self, business: str, account: str, record: dict, record_id: str) -> list:
        """The founder's own moves in one history record that take back a
        live act of the keeper's on that thread (CORRECTS): each act is
        marked corrected, once. The desk's own acts and undos never match: an
        act undone is no longer live. Ids and the store's word only."""
        out = []
        for key, added in (("labelsAdded", True), ("labelsRemoved", False)):
            for change in record.get(key) or []:
                found = change.get("message") if isinstance(change, dict) else None
                thread = str((found or {}).get("threadId", "")) if isinstance(found, dict) else ""
                labels = {l for l in change.get("labelIds") or [] if isinstance(l, str)} if isinstance(change, dict) else set()
                if not _MESSAGE_ID_RE.fullmatch(thread) or not labels:
                    continue
                with self._lock:
                    for act_id, held in (self._acts.get(business) or {}).items():
                        rule = CORRECTS.get(held["op"])
                        if rule is None or held["account"] != account or held["thread"] != thread or held["undone"] or held.get("corrected"):
                            continue
                        label, was_added, did = rule
                        if was_added == added and (label or held["label"]) in labels:
                            held["corrected"] = True
                            out.append({"thread_id": thread, "did": did, "history": record_id, "act_id": act_id})
        return out

    def _keep(self, folder: str, position: str) -> None:
        with self._lock:
            held = self._cursors.get(folder)
            if held is None or int(position) >= int(held):
                self._cursors[folder] = position
            while len(self._cursors) > MAX_CURSORS:
                self._cursors.pop(next(iter(self._cursors)))

    # -- one message, one thread

    def message(self, folder: str, business: str, account: str, message_id: str, names: dict | None = None) -> dict:
        names = names if names is not None else self._label_names(folder)
        meta = self._get(folder, f"messages/{message_id}", {"format": "metadata", "metadataHeaders": ["From"]})
        return self._answer(folder, business, account, meta, names)

    def thread(self, folder: str, business: str, account: str, thread_id: str) -> dict:
        names = self._label_names(folder)
        meta = self._get(folder, f"threads/{thread_id}", {"format": "metadata", "metadataHeaders": ["From"]})
        found = [m for m in meta.get("messages") or [] if isinstance(m, dict)]
        out = [self._answer(folder, business, account, m, names) for m in found[:MAX_THREAD_MESSAGES]]
        return {"thread_id": thread_id, "messages": out, "more": len(found) > MAX_THREAD_MESSAGES}

    def _answer(self, folder: str, business: str, account: str, meta: dict, names: dict) -> dict:
        """A message from its metadata: withheld when it is customers', else
        read whole (format=full) and answered."""
        message_id = str(meta.get("id", ""))
        if not _MESSAGE_ID_RE.fullmatch(message_id):
            raise GoogleError("not_json")
        thread = str(meta.get("threadId", ""))
        label_ids = [label for label in meta.get("labelIds") or [] if isinstance(label, str) and _LABEL_ID_RE.fullmatch(label)]
        base = {"id": message_id, "thread_id": thread if _MESSAGE_ID_RE.fullmatch(thread) else None,
                "labels": [names.get(label, label) for label in label_ids]}
        sender = _sender(_header(meta, "From"))[1]
        why = self._customer(business, account, label_ids, names, sender)
        if why:
            return {**base, "customer": True, "withheld": why}
        full = self._get(folder, f"messages/{message_id}", {"format": "full"})
        payload = full.get("payload") if isinstance(full.get("payload"), dict) else {}
        headers = {}
        for header in payload.get("headers") or []:
            if isinstance(header, dict) and isinstance(header.get("name"), str) and header["name"].lower() in {h.lower() for h in _HEADERS}:
                headers.setdefault(header["name"].lower(), []).append(header.get("value") if isinstance(header.get("value"), str) else "")
        first = lambda name: (headers.get(name.lower()) or [""])[0]  # noqa: E731
        name, address = _sender(first("From"))
        # The full read's own From decides again: a message is never answered by an earlier look alone.
        if self._customer(business, account, label_ids, names, address):
            return {**base, "customer": True, "withheld": "customer_address"}
        text, is_html, attachments = _body(payload)
        visible, hidden = visible_text(text, is_html)
        subject = first("Subject")
        flags = []
        if hidden or _INVISIBLE_RE.search(subject) or _INVISIBLE_RE.search(first("From")):
            flags.append("hidden_text")
        if instruction_like(visible) or instruction_like(_line(subject)):
            flags.append("instruction_like")
        auth = parse_auth_results(headers.get("authentication-results") or [])
        domain = address.rpartition("@")[2]
        site = self.google.sites[business]
        # Mail that says it is from the business's own domain, or from the person's own exact address.
        claims_own = bool(domain) and _own(address, site.own_domains + site.own_addresses)
        if claims_own and auth["dmarc"] != "pass" and "SENT" not in label_ids:
            flags.append("own_domain_unauthenticated")
        return {**base, "customer": False,
                "from": {"name": name, "address": address}, "reply_to": _addresses(first("Reply-To"))[:5],
                "to": _addresses(first("To")), "cc": _addresses(first("Cc")), "subject": _line(subject),
                "date": _line(first("Date"), 80), "message_id_header": _line(first("Message-ID"), 300),
                "in_reply_to": _line(first("In-Reply-To"), 300), "references": _line(first("References"), 2000),
                "text": visible[:MAX_TEXT_CHARS], "truncated": len(visible) > MAX_TEXT_CHARS, "html": is_html,
                "attachments": attachments, "auth": {k: auth[k] for k in ("spf", "dkim", "dmarc", "from_domain", "by_gmail")},
                "own_domain": claims_own, "flags": flags}

    # -- filters

    def filters(self, folder: str) -> list:
        names = self._label_names(folder)
        out = []
        for found in (self._get(folder, "settings/filters").get("filter") or [])[:MAX_FILTERS]:
            if not isinstance(found, dict) or not isinstance(found.get("id"), str) or not _LABEL_ID_RE.fullmatch(found["id"].replace("-", "_")):
                continue
            criteria = found.get("criteria") if isinstance(found.get("criteria"), dict) else {}
            action = found.get("action") if isinstance(found.get("action"), dict) else {}
            forward = action.get("forward") if isinstance(action.get("forward"), str) else ""
            out.append({"id": found["id"],
                        "criteria": {k: (_line(v, 500) if isinstance(v, str) else v) for k, v in criteria.items()
                                     if k in ("from", "to", "subject", "query", "negatedQuery", "hasAttachment", "excludeChats", "size", "sizeComparison")
                                     and isinstance(v, (str, int, bool))},
                        "add_labels": [names.get(i, i) for i in action.get("addLabelIds") or [] if isinstance(i, str)],
                        "remove_labels": [names.get(i, i) for i in action.get("removeLabelIds") or [] if isinstance(i, str)],
                        "forwards": bool(forward), "forward_to": _addresses(forward)[:1] or None})
        return out

    # -- conversations

    def conversations(self, folder: str, business: str, account: str, days: int) -> dict:
        """The mailbox's threads of the last `days` days as tracked
        conversations (`conversation`), most urgent first, with counts. Each
        thread is asked of Gmail as metadata only: its messages' labels,
        dates and CONVERSATION_HEADERS, never a subject or a body."""
        site = self.google.sites[business]
        rules = site.conversations
        listed, token, more = [], None, False
        while len(listed) < MAX_CONVERSATIONS:
            params = {"q": f"newer_than:{int(days)}d -in:chats", "maxResults": "100"}
            if token:
                params["pageToken"] = token
            page = self._get(folder, "threads", params)
            for found in page.get("threads") or []:
                if isinstance(found, dict) and _MESSAGE_ID_RE.fullmatch(str(found.get("id", ""))):
                    listed.append((found["id"], str(found.get("historyId", ""))))
            token = page.get("nextPageToken")
            if not isinstance(token, str) or not token:
                break
        if len(listed) > MAX_CONVERSATIONS or token:
            more = True
        listed = listed[:MAX_CONVERSATIONS]
        names = None
        with self._lock:
            kept = dict(self._kept.get(folder) or {})
        now = self.clock()
        records, skipped = [], {"automated": 0, "internal": 0}
        for thread_id, history in listed:
            held = kept.get(thread_id)
            if held is None or held[0] != history or not history:
                if names is None:
                    names = self._label_names(folder)
                meta = self._get(folder, f"threads/{thread_id}", {"format": "metadata", "metadataHeaders": list(CONVERSATION_HEADERS)})
                facts = [self._facts(business, account, m, names, site.own_domains + site.own_addresses) for m in (meta.get("messages") or [])[-MAX_THREAD_MESSAGES:]
                         if isinstance(m, dict)]
                held = (history, thread_facts(facts, site.own_domains + site.own_addresses, rules))
                kept[thread_id] = held
            record = conversation(thread_id, held[1], rules, now)
            if "skip" in record:
                skipped[record["skip"]] += 1
            else:
                records.append(record)
        with self._lock:
            held_all = self._kept.setdefault(folder, {})
            for thread_id, _history in listed:
                if thread_id in kept:
                    held_all.pop(thread_id, None)
                    held_all[thread_id] = kept[thread_id]
            while len(held_all) > MAX_KEPT_THREADS:
                held_all.pop(next(iter(held_all)))
        records.sort(key=lambda r: (URGENCIES.index(r["urgency"]), not r["needs_reply"], -r["days"]))
        return {"days": days, "conversations": records, "counts": counts(records), "skipped": skipped, "more": more}

    def _facts(self, business: str, account: str, meta: dict, names: dict, own_domains) -> dict:
        """One message's facts for a conversation, from its metadata: never
        its subject or body. Addresses stay in memory, inside this read."""
        label_ids = [label for label in meta.get("labelIds") or [] if isinstance(label, str) and _LABEL_ID_RE.fullmatch(label)]
        sender = _sender(_header(meta, "From"))[1]
        domain = sender.rpartition("@")[2]
        ours = "SENT" in label_ids or (bool(domain) and _own(sender, own_domains))
        when = meta.get("internalDate")
        try:
            at = int(when) / 1000.0 if isinstance(when, (str, int)) and not isinstance(when, bool) else 0.0
        except ValueError:
            at = 0.0
        precedence = _header(meta, "Precedence").strip().lower()
        auto = _header(meta, "Auto-Submitted").strip().lower()
        automated = bool(_header(meta, "List-Id") or _header(meta, "List-Unsubscribe") or precedence in ("bulk", "list", "junk")
                         or (auto and auto != "no") or _MACHINE_SENDER_RE.match(sender or "") or set(label_ids) & _AUTOMATED_LABELS)
        return {"at": at, "ours": ours, "sender": sender, "recipients": _addresses(_header(meta, "To")) + _addresses(_header(meta, "Cc")),
                "labels": set(label_ids) | {names.get(label, label) for label in label_ids}, "draft": "DRAFT" in label_ids,
                "gone": bool(set(label_ids) & {"SPAM", "TRASH", "CHAT"}), "automated": automated,
                "customer": bool(self._customer(business, account, label_ids, names, sender))}

    def page(self, business: str, days: int) -> dict:
        """The page source `google.mail` (pagereads.py): the business's
        mailboxes' conversations as counts, and a card for each that needs
        a reply or a follow-up, most urgent first. Codes and numbers only:
        never a subject, a body, a name or an address."""
        if days not in CONVERSATION_DAYS or isinstance(days, bool):
            raise Refusal("days: not among the source's")
        if not self.on(business):
            raise GoogleError("mail_off")
        # Only the company mailboxes the page marking names, never a person's own (docs/pages.md, "Rules").
        boxes = [a for a in self.google.sites[business].page_mail_accounts if a in self.mailboxes(business)]
        if not boxes:
            raise GoogleError("no_mailbox")
        answer = self._each(business, boxes, lambda folder, account: self.conversations(folder, business, account, days))
        records, cards = [], []
        for box in answer["mailboxes"]:
            for record in box["conversations"]:
                records.append(record)
                if record["needs_reply"] or record["urgency"] != "none":
                    cards.append(card(record, box["account"]))
        cards.sort(key=lambda c: (URGENCIES.index(c["urgency"]), -c["days"]))
        tallies = counts(records)
        return {"days": days, "counts": tallies, "by_kind": [{"key": k, "count": v} for k, v in tallies["by_kind"].items() if v],
                "by_urgency": [{"key": k, "count": tallies[k]} for k in URGENCIES if k != "none"],
                "cards": cards[:MAX_CARDS], "mailboxes": len(answer["mailboxes"]), "unread": len(answer.get("unread") or [])}

    # -------------------------------------------------------- drafts (mail slice 7)

    def act(self, business: str, what: str, args: dict) -> dict:
        """One act (ACTS) for the lead's mail keeper. Raises Refusal (an
        argument or a check, named, never its value) or GoogleError."""
        if not self.on(business):
            raise GoogleError("mail_off")
        args = dict(args) if isinstance(args, dict) else {}
        if what not in ACTS:
            raise Refusal("op: not a mail act")
        if what in SWITCHED and not self.switch(business, SWITCHED[what]):
            raise Refusal(f"{what}: the founders' {SWITCHED[what]} switch is off")
        accounts = self._accounts(business, args)
        if len(accounts) != 1:
            raise Refusal("account: required (this business reads more than one mailbox)")
        account = accounts[0]
        folder = account_folder(business, account)
        key = args.get("key")
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            raise Refusal("key: 8 to 100 of A-Z a-z 0-9 . _ : / -")
        digest = hashlib.sha256(repr(sorted((k, repr(v)) for k, v in args.items())).encode()).hexdigest()
        with self._lock:
            held = self._keys.get((business, key))
        if held is not None:
            if held[0] != (what, account, digest):
                raise Refusal("key: used before with other arguments")
            return dict(held[1], again=True)
        if what == "draft_send":
            answer = self._send(business, account, folder, args)
        elif what in REVERSIBLE or what == "undo":
            answer = self._reversible(business, account, folder, what, args)
        elif what == "draft_create":
            _only(args, ("thread_id", "text", "batch", "key"))
            answer = self._draft(business, account, folder, args)
        else:
            _only(args, ("draft_id", "key"))
            draft_id = args.get("draft_id")
            with self._lock:
                thread_id = (self._made.get(folder) or {}).get(draft_id) if isinstance(draft_id, str) else None
            if thread_id is None:
                raise Refusal("draft_id: not a draft this desk made")
            try:
                self._write(folder, "DELETE", f"drafts/{draft_id}")
            except GoogleError as error:
                if error.reason != "not_found":       # gone already (sent or deleted in Gmail): taken back all the same
                    raise
            with self._lock:
                self._made.get(folder, {}).pop(draft_id, None)
            answer = {"account": account, "draft_id": draft_id, "thread_id": thread_id, "deleted": True}
        with self._lock:
            self._keys[(business, key)] = ((what, account, digest), answer)
            while len(self._keys) > MAX_MADE:
                self._keys.pop(next(iter(self._keys)))
        return answer

    def _budget(self, business: str) -> None:
        now = self.monotonic()
        with self._lock:
            done = [t for t in self._acted_at.get(business, []) if now - t < 3600]
            if len(done) >= MAX_ACTS_AN_HOUR:
                raise Refusal(f"op: at most {MAX_ACTS_AN_HOUR} acts an hour")
            self._acted_at[business] = done + [now]

    def _label_id(self, folder: str, name) -> str:
        """A `Ghosts/` label's id by its name; Refusal for any other label."""
        if not isinstance(name, str) or not _GHOSTS_LABEL_RE.fullmatch(name):
            raise Refusal(f"label: a label under {GHOSTS_PREFIX}, at most 57 characters")
        found = next((l["id"] for l in self.labels(folder) if l["name"] == name and l["type"] == "user"), None)
        if found is None:
            raise Refusal("label: no such label; make it first with label_create")
        return found

    def _reversible(self, business: str, account: str, folder: str, what: str, args: dict) -> dict:
        """A reversible act, kept with its reverse (`act_id`), or `undo` of
        one: Gmail's own labels on a thread handed to the keeper in the last
        24 hours (archive, read, star), a `Ghosts/` label on such a thread,
        or a `Ghosts/` label made. Nothing is read of the mail."""
        if what == "undo":
            _only(args, ("act_id", "key"))
            act_id = args.get("act_id")
            with self._lock:
                held = (self._acts.get(business) or {}).get(act_id) if isinstance(act_id, str) and _ACT_ID_RE.fullmatch(act_id) else None
            if held is None or held["account"] != account:
                raise Refusal("act_id: not an act of this desk on this mailbox")
            if held["undone"]:
                raise Refusal("act_id: undone already")
            if held["op"] in SWITCHED and not self.switch(business, SWITCHED[held["op"]]):
                raise Refusal(f"act_id: the founders' {SWITCHED[held['op']]} switch is off")
            self._budget(business)
            with self._lock:
                held["undone"] = True        # first: a history read meanwhile never takes this undo for the founder's move
            try:
                self._apply(folder, REVERSE[held["op"]], held["thread"], held["label"])
            except Exception:
                with self._lock:
                    held["undone"] = False
                raise
            with self._lock:
                if held["op"] == "label_create":
                    self._made_labels.get(folder, set()).discard(held["label"])
            return {"account": account, "act_id": act_id, "undone": held["op"], "thread_id": held["thread"]}
        if what == "filter_create":
            if any(k in args for k in ("forward", "forwardTo")):
                raise Refusal("forward: a filter of the desk never forwards")
            _only(args, ("from", "label", "archive", "mark_read", "key"))
            sender = args.get("from")
            if not isinstance(sender, str) or not _FILTER_FROM_RE.fullmatch(sender):
                raise Refusal("from: one sender, an exact address or a domain")
            label_id = self._label_id(folder, args.get("label")) if args.get("label") is not None else None
            flags = {k: args.get(k, False) for k in FILTER_ACTIONS}
            if not all(isinstance(v, bool) for v in flags.values()) or (label_id is None and not any(flags.values())):
                raise Refusal("filter: a Ghosts/ label, archive or mark read, at least one")
            self._budget(business)
            made = self._write(folder, "POST", "settings/filters", filter_body(sender, label_id, flags["archive"], flags["mark_read"]))
            filter_id = str(made.get("id", ""))
            if not _LABEL_ID_RE.fullmatch(filter_id.replace("-", "_")):
                raise GoogleError("not_json")
            with self._lock:
                self._made_filters.setdefault(folder, set()).add(filter_id)
            act_id = "a" + secrets.token_hex(8)
            with self._lock:
                ledger = self._acts.setdefault(business, {})
                ledger[act_id] = {"account": account, "op": what, "thread": None, "label": filter_id, "at": int(self.clock()), "undone": False}
                while len(ledger) > MAX_LEDGER:
                    ledger.pop(next(iter(ledger)))
            return {"account": account, "act_id": act_id, "thread_id": None, "filter_id": filter_id, "reverse": REVERSE[what],
                    "takes_out_of_inbox": flags["archive"] or flags["mark_read"]}
        if what == "label_create":
            _only(args, ("label", "key"))
            name = args.get("label")
            if not isinstance(name, str) or not _GHOSTS_LABEL_RE.fullmatch(name):
                raise Refusal(f"label: a label under {GHOSTS_PREFIX}, at most 57 characters")
            if any(l["name"] == name for l in self.labels(folder)):
                raise Refusal("label: there is one by that name already")
            thread_id, label_id = None, None
        else:
            _only(args, ("thread_id", "label", "key") if what in ("label_add", "label_remove") else ("thread_id", "key"))
            thread_id = _id(args, "thread_id")
            now = self.monotonic()
            with self._lock:
                handed = self._handed.get(folder) or {}
                if thread_id not in handed or now - handed[thread_id] > HANDED_SECONDS:
                    raise Refusal("thread_id: not handed to the keeper in the last 24 hours")
            label_id = self._label_id(folder, args.get("label")) if what in ("label_add", "label_remove") else None
        self._budget(business)
        if what == "label_create":
            made = self._write(folder, "POST", "labels", {"name": args["label"], "labelListVisibility": "labelShow", "messageListVisibility": "show"})
            label_id = str(made.get("id", ""))
            if not _LABEL_ID_RE.fullmatch(label_id):
                raise GoogleError("not_json")
            with self._lock:
                self._made_labels.setdefault(folder, set()).add(label_id)
        else:
            self._apply(folder, what, thread_id, label_id)
        act_id = "a" + secrets.token_hex(8)
        with self._lock:
            ledger = self._acts.setdefault(business, {})
            ledger[act_id] = {"account": account, "op": what, "thread": thread_id, "label": label_id, "at": int(self.clock()), "undone": False}
            while len(ledger) > MAX_LEDGER:
                ledger.pop(next(iter(ledger)))
        return {"account": account, "act_id": act_id, "thread_id": thread_id, "label_id": label_id, "reverse": REVERSE[what]}

    def _apply(self, folder: str, what: str, thread_id, label_id) -> None:
        """One act on Gmail: a thread's labels changed, or a label made by
        this desk deleted (the reverse of `label_create` only)."""
        if what == "filter_delete":
            with self._lock:
                ours = label_id in self._made_filters.get(folder, set())
            if not ours:
                raise Refusal("act_id: only a filter this desk made is deleted")
            try:
                self._write(folder, "DELETE", f"settings/filters/{label_id}")
            except GoogleError as error:
                if error.reason != "not_found":
                    raise
            with self._lock:
                self._made_filters.get(folder, set()).discard(label_id)
            return
        if what == "label_delete":
            with self._lock:
                ours = label_id in self._made_labels.get(folder, set())
            if not ours:
                raise Refusal("act_id: only a label this desk made is deleted")
            try:
                self._write(folder, "DELETE", f"labels/{label_id}")
            except GoogleError as error:
                if error.reason != "not_found":
                    raise
            return
        if what in TRASH_ACTS:
            self._write(folder, "POST", f"threads/{thread_id}/{what}", {})
            return
        add, remove = SYSTEM_ACTS.get(what, ((label_id,), ()) if what == "label_add" else ((), (label_id,)))
        self._write(folder, "POST", f"threads/{thread_id}/modify", {"addLabelIds": list(add), "removeLabelIds": list(remove)})

    # The reverse of each act, for the store's record (mail_ledger.py).
    REVERSE_OPS = REVERSE

    def handed(self, business: str, account: str, thread_id: str) -> bool:
        """Was this thread handed to the keeper by a read in the last 24 hours?"""
        if account not in self.mailboxes(business):
            return False
        folder = account_folder(business, account)
        with self._lock:
            at = (self._handed.get(folder) or {}).get(thread_id)
        return at is not None and self.monotonic() - at <= HANDED_SECONDS

    def acts(self, business: str) -> list:
        """The acts done with their reverse, newest first: ids and words only."""
        with self._lock:
            ledger = dict(self._acts.get(business) or {})
        return [{"act_id": k, **v, "reverse": REVERSE[v["op"]]} for k, v in reversed(list(ledger.items()))]

    def _send(self, business: str, account: str, folder: str, args: dict) -> dict:
        """A draft this desk made, sent (the `send` switch on): only its own
        drafts, so only within the thread it answers, with the recipients
        code set; at most MAX_SENDS_A_DAY a business. Nothing takes it back."""
        _only(args, ("draft_id", "key"))
        draft_id = args.get("draft_id")
        with self._lock:
            thread_id = (self._made.get(folder) or {}).get(draft_id) if isinstance(draft_id, str) else None
        if thread_id is None:
            raise Refusal("draft_id: not a draft this desk made")
        now = self.monotonic()
        with self._lock:
            sent = [t for t in self._sent_at.get(business, []) if now - t < 86400]
            if len(sent) >= MAX_SENDS_A_DAY:
                raise Refusal(f"draft_send: at most {MAX_SENDS_A_DAY} a day")
            self._sent_at[business] = sent + [now]
        answer = self._write(folder, "POST", "drafts/send", {"id": draft_id})
        with self._lock:
            self._made.get(folder, {}).pop(draft_id, None)
        message_id = str(answer.get("id", ""))
        return {"account": account, "draft_id": draft_id, "thread_id": thread_id, "sent": True,
                "message_id": message_id if _MESSAGE_ID_RE.fullmatch(message_id) else None}

    def _draft(self, business: str, account: str, folder: str, args: dict) -> dict:
        """A reply draft in its own thread: To, Subject, In-Reply-To,
        References and the thread from the thread's headers, never the
        caller; the text checked first (docs/mail.md, "Drafts")."""
        thread_id = _id(args, "thread_id")
        text = args.get("text")
        if not isinstance(text, str) or not text.strip():
            raise Refusal("text: the draft's words")
        if len(text) > MAX_DRAFT_CHARS:
            raise Refusal(f"text: longer than {MAX_DRAFT_CHARS} characters")
        if _CONTROL_RE.search(text) or _INVISIBLE_RE.search(text):
            raise Refusal("text: control or invisible characters")
        batch = args.get("batch", [])
        if not isinstance(batch, list) or len(batch) > MAX_BATCH or not all(isinstance(t, str) and _MESSAGE_ID_RE.fullmatch(t) for t in batch):
            raise Refusal(f"batch: the other thread ids of this pass, at most {MAX_BATCH}")
        now = self.monotonic()
        with self._lock:
            handed = self._handed.get(folder) or {}
            fresh = lambda t: t in handed and now - handed[t] <= HANDED_SECONDS  # noqa: E731
            if not fresh(thread_id):
                raise Refusal("thread_id: not handed to the keeper in the last 24 hours")
            if not all(fresh(t) for t in batch):
                raise Refusal("batch: a thread not handed to the keeper in the last 24 hours")
            made = [t for t in self._made_at.get(business, []) if now - t < 3600]
            if len(made) >= MAX_DRAFTS_AN_HOUR:
                raise Refusal(f"draft_create: at most {MAX_DRAFTS_AN_HOUR} drafts an hour")
        messages = self.thread(folder, business, account, thread_id)["messages"]
        if not messages:
            raise GoogleError("not_found")
        if any(m.get("customer") for m in messages):
            raise Refusal("thread_id: customers' mail is never read, so never drafted for")
        if any(m.get("flags") for m in messages):
            raise Refusal("thread_id: flagged mail gets no draft")
        site = self.google.sites[business]
        own = site.own_domains + site.own_addresses
        last = messages[-1]
        # To whom: the latest message with someone outside the business on
        # it: their sender (its Reply-To first), or, for a follow-up after
        # our own message, whom ours went to outside the business.
        to = []
        for found in reversed(messages):
            sender = found["from"]["address"]
            ours = "SENT" in found["labels"] or (bool(sender) and _own(sender, own))
            candidates = (found["to"] + found["cc"]) if ours else (found["reply_to"] or [sender])
            to = [a for a in dict.fromkeys(candidates) if a and not _own(a, own)][:20]
            if to:
                break
        if not to:
            raise Refusal("thread_id: no one outside the business to reply to")
        # Links: only those already in its own thread.
        seen = " ".join(m["text"] for m in messages)
        for link in _LINK_RE.findall(text):
            if link.rstrip(".,;:!?") not in seen:
                raise Refusal("text: a link not already in its thread")
        # Words: no long run shared with another thread of the batch.
        runs = _runs(text)
        for other in dict.fromkeys(t for t in batch if t != thread_id):
            for found in self.thread(folder, business, account, other)["messages"]:
                if not found.get("customer") and runs & _runs(found.get("text") or ""):
                    raise Refusal("text: shares a long run of words with another thread of the batch")
        subject = last["subject"] if re.match(r"(?i)re\s*:", last["subject"] or "") else ("Re: " + (last["subject"] or "")).strip()
        references = " ".join(x for x in (last["references"], last["message_id_header"]) if x)[-2000:]
        raw = _mime(to, subject, last["message_id_header"], references, text)
        answer = self._write(folder, "POST", "drafts", {"message": {"raw": raw, "threadId": thread_id}})
        draft_id = str(answer.get("id", ""))
        message = answer.get("message") if isinstance(answer.get("message"), dict) else {}
        if not _DRAFT_ID_RE.fullmatch(draft_id):
            raise GoogleError("not_json")
        with self._lock:
            made = self._made.setdefault(folder, {})
            made[draft_id] = thread_id
            while len(made) > MAX_MADE:
                made.pop(next(iter(made)))
            self._made_at.setdefault(business, []).append(now)
            self._made_at[business] = [t for t in self._made_at[business] if now - t < 3600]
        message_id = str(message.get("id", ""))
        return {"account": account, "draft_id": draft_id, "thread_id": thread_id,
                "message_id": message_id if _MESSAGE_ID_RE.fullmatch(message_id) else None, "recipients": len(to)}

    def _write(self, folder: str, method: str, path: str, body: dict | None = None) -> dict:
        """The desk's only writes: a draft made or deleted; a thread's labels
        changed, or the thread trashed or back (the `delete` switch); a label
        made, or one it made deleted; one of its own drafts sent (the `send`
        switch). Never a message deleted for ever, a forward or a setting."""
        allowed = ((method, path) in (("POST", "drafts"), ("POST", "labels"))
                   or (method, path) == ("POST", "settings/filters") and isinstance(body, dict) and "forward" not in (body.get("action") or {})
                   or (method == "DELETE" and re.fullmatch(r"drafts/(?:r-?[0-9]{1,25}|[0-9a-f]{8,32})|labels/[A-Za-z0-9_]{1,100}"
                                                           r"|settings/filters/[A-Za-z0-9_-]{1,100}", path))
                   or (method == "POST" and re.fullmatch(r"threads/[0-9a-f]{8,32}/(?:modify|trash|untrash)", path))
                   # A send: only a draft this desk made, by its id (the `send` switch is checked before).
                   or ((method, path) == ("POST", "drafts/send") and isinstance(body, dict) and set(body) == {"id"}
                       and any(body["id"] in made for made in self._made.values())))
        if not allowed:
            raise GoogleError("not_allowed")
        answer = self.google._call(folder, method, f"{GMAIL}/{path}", None, body)
        return answer if isinstance(answer, dict) else {}

    # -------------------------------------------------------- the long poll

    def wait(self, business: str, seconds: float) -> dict:
        """Until a mailbox of the business moved past its cursor, or
        `seconds` passed: {"new": bool, "mailboxes": [accounts], "waited"}.
        A mailbox with no cursor yet counts as new (the keeper's first
        `mail_changes` starts it). Each mailbox's position is asked of Gmail
        at most every CHECK_EVERY_SECONDS. One waiter per business."""
        if not self.on(business):
            raise GoogleError("mail_off")
        with self._lock:
            if business in self._waiting:
                raise Refusal("wait: one at a time per business")
            self._waiting.add(business)
        started = self.monotonic()
        try:
            while True:
                moved = self._moved(business)
                with self._lock:
                    nudged = business in self._nudged
                    self._nudged.discard(business)
                if moved or nudged:
                    return {"new": True, "mailboxes": moved, "waited": round(self.monotonic() - started, 1), **({"decisions": True} if nudged else {})}
                left = seconds - (self.monotonic() - started)
                if left <= 0:
                    return {"new": False, "mailboxes": [], "waited": round(self.monotonic() - started, 1)}
                with self._bell:
                    self._bell.wait(min(left, CHECK_EVERY_SECONDS))
        finally:
            with self._lock:
                self._waiting.discard(business)

    def nudge(self, business: str) -> None:
        """The keeper has an owner's answer to take: a waiting keeper looks now."""
        with self._lock:
            self._nudged.add(business)
        self.ring()

    def ring(self) -> None:
        """Wake a waiting keeper to look again now."""
        with self._bell:
            self._bell.notify_all()

    def _moved(self, business: str) -> list:
        out = []
        for account in self.mailboxes(business):
            folder = account_folder(business, account)
            with self._lock:
                cursor = self._cursors.get(folder)
                looked = self._looked.get(folder)
            if cursor is None:
                out.append(account)
                continue
            now = self.monotonic()
            if looked is not None and now - looked[0] < CHECK_EVERY_SECONDS:
                position = looked[1]
            else:
                try:
                    position = self._position(folder)
                except GoogleError as error:
                    self.google._noted(business, account, error.reason)
                    continue
                with self._lock:
                    self._looked[folder] = (now, position)
            if int(position) > int(cursor):
                out.append(account)
        return out

    # -------------------------------------------------------- the state file (state.py)

    def snapshot(self, now: float) -> dict:
        """The history cursors (numbers) and the ids of the drafts this desk
        made with their threads: never anything a message says."""
        with self._lock:
            drafts = {folder: dict(made) for folder, made in self._made.items() if made}
            acts = {business: dict(ledger) for business, ledger in self._acts.items() if ledger}
            labels = {folder: sorted(made) for folder, made in self._made_labels.items() if made}
            filters = {folder: sorted(made) for folder, made in self._made_filters.items() if made}
            return {"cursors": dict(self._cursors), **({"drafts": drafts} if drafts else {}), **({"acts": acts} if acts else {}),
                    **({"labels": labels} if labels else {}), **({"filters": filters} if filters else {})}

    def restore(self, data: dict, now: float) -> int:
        cursors = data.get("cursors") if isinstance(data, dict) else None
        if not isinstance(cursors, dict):
            return 0
        kept = {k: v for k, v in list(cursors.items())[:MAX_CURSORS]
                if isinstance(k, str) and _FOLDER_RE.fullmatch(k) and isinstance(v, str) and _HISTORY_RE.fullmatch(v)}
        drafts = data.get("drafts") if isinstance(data.get("drafts"), dict) else {}
        made = {folder: {d: t for d, t in list(found.items())[-MAX_MADE:]
                         if isinstance(d, str) and _DRAFT_ID_RE.fullmatch(d) and isinstance(t, str) and _MESSAGE_ID_RE.fullmatch(t)}
                for folder, found in list(drafts.items())[:MAX_CURSORS] if isinstance(folder, str) and _FOLDER_RE.fullmatch(folder) and isinstance(found, dict)}
        acts = {}
        for business, ledger in list((data.get("acts") or {}).items())[:MAX_CURSORS] if isinstance(data.get("acts"), dict) else []:
            if not isinstance(business, str) or not isinstance(ledger, dict):
                continue
            acts[business] = {k: {"account": v["account"], "op": v["op"], "thread": v.get("thread"), "label": v.get("label"), "at": int(v["at"]),
                                  "undone": v.get("undone") is True, **({"corrected": True} if v.get("corrected") is True else {})}
                              for k, v in list(ledger.items())[-MAX_LEDGER:]
                              if isinstance(k, str) and _ACT_ID_RE.fullmatch(k) and isinstance(v, dict) and v.get("op") in REVERSE
                              and isinstance(v.get("account"), str) and isinstance(v.get("at"), (int, float))
                              and (v.get("thread") is None or (isinstance(v.get("thread"), str) and _MESSAGE_ID_RE.fullmatch(v["thread"])))
                              and (v.get("label") is None or (isinstance(v.get("label"), str) and _LABEL_ID_RE.fullmatch(v["label"])))}
        labels = {folder: {l for l in found if isinstance(l, str) and _LABEL_ID_RE.fullmatch(l)}
                  for folder, found in list((data.get("labels") or {}).items())[:MAX_CURSORS] if isinstance(data.get("labels"), dict)
                  and isinstance(folder, str) and _FOLDER_RE.fullmatch(folder) and isinstance(found, list)}
        made_filters = {folder: {f for f in found if isinstance(f, str) and _LABEL_ID_RE.fullmatch(f.replace("-", "_"))}
                        for folder, found in list((data.get("filters") or {}).items())[:MAX_CURSORS] if isinstance(data.get("filters"), dict)
                        and isinstance(folder, str) and _FOLDER_RE.fullmatch(folder) and isinstance(found, list)}
        with self._lock:
            self._cursors.update(kept)
            self._made.update({folder: found for folder, found in made.items() if found})
            self._acts.update({b: l for b, l in acts.items() if l})
            self._made_labels.update({f: l for f, l in labels.items() if l})
            self._made_filters.update({f: l for f, l in made_filters.items() if l})
        return len(kept)


# ------------------------------------------------------------------ conversations

def _own(address: str, own) -> bool:
    """Is this address the business's own: one of `own`'s exact addresses
    (a person's consumer account), or on one of its domains?"""
    address = str(address or "").lower()
    return address in own or _within(address.rpartition("@")[2], [d for d in own if "@" not in d])


def filter_body(sender: str, label_id, archive: bool, mark_read: bool) -> dict:
    """A filter of the desk's, built by code: mail from one sender gets a
    `Ghosts/` label, leaves the inbox, or is marked read. Never a forward."""
    remove = (["INBOX"] if archive else []) + (["UNREAD"] if mark_read else [])
    action = {"addLabelIds": [label_id] if label_id else [], "removeLabelIds": remove}
    return {"criteria": {"from": sender}, "action": action}


def _within(domain: str, domains) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in domains)


def _match(rule: dict, theirs: set, ours_to: set, labels: set) -> bool:
    if theirs & set(rule.get("addresses", ())) or any(_within(a.rpartition("@")[2], rule.get("domains", ())) for a in theirs):
        return True
    return bool(labels & set(rule.get("labels", ())) or ours_to & set(rule.get("to", ())))


def thread_facts(messages: list, own_domains, rules: dict) -> dict:
    """What a conversation needs of a thread that does not change with the
    clock, worked out once per thread version: codes, times and counts,
    never an address. `skip` for a thread that is no conversation: no
    message left (`internal` too), only our own people (`internal`), or a
    list's or a machine's mail we never answered (`automated`)."""
    drafts = [m for m in messages if m["draft"] and not m["gone"]]
    sent = sorted((m for m in messages if not m["draft"] and not m["gone"]), key=lambda m: m["at"])
    if not sent:
        return {"skip": "internal"}
    theirs = {m["sender"] for m in sent if not m["ours"] and m["sender"]}
    theirs |= {a for m in sent if m["ours"] for a in m["recipients"] if not _own(a, own_domains)}
    theirs = {a for a in theirs if not _own(a, own_domains)}
    if not theirs:
        return {"skip": "internal"}
    if not any(m["ours"] for m in sent) and any(m["automated"] for m in sent):
        return {"skip": "automated"}
    labels = set().union(*(m["labels"] for m in sent))
    # The addresses of ours their mail was written to (a sales@ or support@ inbox, say).
    ours_to = {a for m in sent if not m["ours"] for a in m["recipients"] if _own(a, own_domains)}
    customer = any(m["customer"] for m in sent)
    if customer:
        kind = "customer"
    else:
        kind = next((k for k in MATCHED_KINDS if k in rules["kinds"] and _match(rules["kinds"][k], theirs, ours_to, labels)), None)
        if kind is None:
            kind = rules["new_senders"] if not sent[0]["ours"] else "other"
    last = sent[-1]
    urgent = rules["urgent"]
    senders = {m["sender"] for m in sent if not m["ours"]}
    return {"kind": kind, "customer": customer, "messages": len(sent), "started_by": "us" if sent[0]["ours"] else "them",
            "last_at": last["at"], "last_ours": last["ours"], "answered_us": (not last["ours"]) and any(m["ours"] for m in sent[:-1]),
            "urgent_sender": bool(senders & set(urgent["addresses"]) or any(_within(a.rpartition("@")[2], urgent["domains"]) for a in senders)),
            "draft": bool(drafts) and max(d["at"] for d in drafts) >= last["at"]}


def conversation(thread_id: str, facts: dict, rules: dict, now: float) -> dict:
    """One tracked conversation, by code alone (docs/mail.md,
    "Conversations"): who waits on whom and how many whole days, the
    urgency and its reasons, whether it needs a reply (waiting on us) or a
    follow-up (waiting on them past `follow_up_days`), and whether a draft
    already waits in it for a founder to send."""
    if "skip" in facts:
        return {"thread_id": thread_id, "skip": facts["skip"]}
    days = max(0, int((now - facts["last_at"]) // 86400))
    waiting = "on_them" if facts["last_ours"] else "on_us"
    reasons, urgency = [], "none"
    if waiting == "on_us":
        if facts["urgent_sender"]:
            reasons.append("urgent_sender")
        if days >= rules["urgent_days"]:
            reasons.append("reply_overdue")
        elif days >= rules["reply_days"]:
            reasons.append("reply_due")
        if facts["answered_us"]:
            reasons.append("answered_us")
        urgency = "high" if {"urgent_sender", "reply_overdue"} & set(reasons) else "due" if reasons else "none"
    elif days >= rules["stale_days"]:
        reasons.append("follow_up_overdue")
        urgency = "high"
    elif days >= rules["follow_up_days"]:
        reasons.append("follow_up_due")
        urgency = "due"
    needs_reply = waiting == "on_us" or urgency != "none"
    return {"thread_id": thread_id, "kind": facts["kind"], "customer": facts["customer"], "waiting": waiting, "days": days,
            "last_at": time.strftime("%Y-%m-%d", time.gmtime(facts["last_at"])) if facts["last_at"] else None,
            "urgency": urgency, "reasons": reasons, "needs_reply": needs_reply,
            # Customers' mail is never read, so never drafted for: a founder replies by hand.
            "draft": "waiting" if facts["draft"] else ("by_hand" if facts["customer"] else "needed") if needs_reply else "none",
            "messages": facts["messages"], "started_by": facts["started_by"], "link": gmail_link(thread_id)}


def counts(records: list) -> dict:
    by_kind = {kind: 0 for kind in CONVERSATION_KINDS}
    for record in records:
        by_kind[record["kind"]] += 1
    return {"total": len(records), "waiting_on_us": sum(1 for r in records if r["waiting"] == "on_us"),
            "waiting_on_them": sum(1 for r in records if r["waiting"] == "on_them"),
            "needs_reply": sum(1 for r in records if r["needs_reply"]), "drafts_waiting": sum(1 for r in records if r["draft"] == "waiting"),
            "high": sum(1 for r in records if r["urgency"] == "high"), "due": sum(1 for r in records if r["urgency"] == "due"),
            "none": sum(1 for r in records if r["urgency"] == "none"), "by_kind": by_kind}


def gmail_link(thread_id: str) -> str:
    """The thread in Gmail on the web (the first signed-in account)."""
    return f"https://mail.google.com/mail/u/0/#all/{thread_id}"


_KIND_WORDS = {"lead": "Lead", "partner": "Partner", "vendor": "Vendor", "support": "Support", "customer": "Customer", "other": "Conversation"}
_REASON_WORDS = {"urgent_sender": "from a sender marked urgent", "reply_overdue": "reply overdue", "reply_due": "reply due",
                 "answered_us": "they answered our reply", "follow_up_due": "follow-up due", "follow_up_overdue": "no answer for weeks"}


def card(record: dict, account: str) -> dict:
    """A conversation as a page's card: its words come from fixed codes,
    never from the mail. A thread that needs a reply ends in a draft waiting
    for a founder's yes (`draft`: `needed`, then `waiting`); sending stays a
    person's act."""
    days = record["days"]
    span = "today" if days == 0 else "1 day" if days == 1 else f"{days} days"
    side = "waiting on us" if record["waiting"] == "on_us" else "waiting on them"
    step = {"waiting": "draft waiting for approval", "needed": "draft needed", "by_hand": "reply by hand", "none": ""}[record["draft"]]
    detail = ", ".join([_REASON_WORDS[r] for r in record["reasons"]] + ([step] if step else []))
    return {"title": f"{_KIND_WORDS[record['kind']]}, {side} {span}", "detail": detail[:200], "state": record["urgency"], "who": account,
            "link": record["link"], "kind": record["kind"], "urgency": record["urgency"], "waiting": record["waiting"], "days": days,
            "draft": record["draft"], "account": account}


# ------------------------------------------------------------------ helpers

def _runs(text: str) -> set:
    """Every run of LONG_RUN_WORDS words of a text, lowercased."""
    words = [w.lower() for w in _WORD_RE.findall(text or "")]
    return {" ".join(words[i:i + LONG_RUN_WORDS]) for i in range(len(words) - LONG_RUN_WORDS + 1)}


def _mime(to: list, subject: str, in_reply_to: str, references: str, text: str) -> str:
    """The draft as Gmail takes it (RFC 2822, base64url): plain text only,
    no attachment, the headers from the thread."""
    from email.message import EmailMessage
    from email.policy import SMTP

    out = EmailMessage(policy=SMTP)
    out["To"] = ", ".join(to)
    out["Subject"] = subject
    if in_reply_to:
        out["In-Reply-To"] = in_reply_to
    if references:
        out["References"] = references
    out.set_content(text)
    return base64.urlsafe_b64encode(out.as_bytes()).decode("ascii")


def _only(args: dict, keys) -> None:
    extra = sorted(set(args) - set(keys))
    if extra:
        raise Refusal(f"{str(extra[0])[:40]}: not an argument of this read")


def _id(args: dict, name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not _MESSAGE_ID_RE.fullmatch(value):
        raise Refusal(f"{name}: not an id")
    return value


def _header(meta: dict, name: str) -> str:
    payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else {}
    for header in payload.get("headers") or []:
        if isinstance(header, dict) and str(header.get("name", "")).lower() == name.lower() and isinstance(header.get("value"), str):
            return header["value"]
    return ""


def _decode(data: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (ValueError, TypeError):
        return ""
    return raw.decode("utf-8", "replace")


def _body(payload: dict) -> tuple:
    """(the message's text, whether it is HTML, its attachments' types and
    sizes): text/html when there is one, as what a person sees is what is
    read (a plain part can say something else), else text/plain; parts at
    most 6 deep."""
    plain, rich, attachments = [], [], []

    def walk(part: dict, depth: int) -> None:
        if depth > 6 or not isinstance(part, dict):
            return
        mime = str(part.get("mimeType", "")).lower()
        body = part.get("body") if isinstance(part.get("body"), dict) else {}
        if part.get("filename") or body.get("attachmentId"):
            size = body.get("size")
            attachments.append({"mime": _line(mime, 100), "bytes": size if isinstance(size, int) and not isinstance(size, bool) else None})
            return
        if mime == "text/plain" and isinstance(body.get("data"), str):
            plain.append(_decode(body["data"]))
        elif mime == "text/html" and isinstance(body.get("data"), str):
            rich.append(_decode(body["data"]))
        for child in part.get("parts") or []:
            walk(child, depth + 1)

    walk(payload, 0)
    if rich:
        return "\n".join(rich), True, attachments[:50]
    return "\n".join(plain), False, attachments[:50]

