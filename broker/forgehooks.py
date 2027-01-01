"""The lab forge's webhook, into the event bus (docs/events.md, "The lab
forge's events"; architecture "Less GitHub, fewer waits", section 9.4,
"Webhooks to the engine"; control#2861, F2).

The ghosts' work on the forge (pushes to `<owner>-work/<name>`, lab pull
requests, the reviewer ghost's approvals and change requests, comments) was
seen by the engine only when it next asked. Now the forge posts each of them
to the broker at `/v1/forge/webhook/<business>`, on a port of its own
(BROKER_FORGE_HOOK_PORT, 8092, `ForgePort`, which serves nothing else and
which the lab opens to the business's forge pods alone: a network policy
opens ports, not paths, and the shared webhook port also serves
Alertmanager's route): one webhook on the working copies' org,
made by the forge's own Job (lab-infra helm/forgejo). Forgejo 15 has no
system webhook in its API; an org's webhook covers every repository of the
org, including those made later. The listener takes a delivery only when

  * the business has a `forge` source in its event registry (relay.py,
    `arrives: lab`) that is on;
  * the business's forge webhook secret is here
    (`<BROKER_FORGE_DIR>/<business>/webhook_secret`, from the forge's
    generated Secret forgejo-engine, as the engine's account is);
  * `X-Forgejo-Signature` is the HMAC-SHA256 (hex) of the raw body with
    that secret, compared in constant time (Forgejo signs the body it sends),
    and the body is one JSON object.

Forgejo signs the body alone, not its headers. So what an event is comes
from the signed body (`kind_of`), and `X-Forgejo-Event-Type` must agree
with it; the delivery is `forge-` and the first 32 hex of the body's
SHA-256, so a signed body sent again, under any header, is the store's
`duplicate` and acts once.

What it keeps is the event's identity, never its words: a type from a fixed
list, a subject (`forge/<owner>-work/<name>/branch/<branch>` for a push,
`.../pull/<n>` for a pull request's events), and facts from relay.FACTS
`forge`:

  * `repo`, the GitHub repository the working copy is of (`owner/name`).
    Only the business's own working copies' org (`<its GitHub org>-work`)
    is taken: its repositories are made by the forge's mirrors Job alone,
    each a fork named as the GitHub repository it copies, so a name here is
    one the company gave a repository on GitHub, never a name a sender
    chose;
  * `branch`, only the engine's own (`agent/issue-<N>`, `agent/<item>`,
    `wip/...`, `candidate/issue-<N>`) or a default branch's usual name;
    any other is left unnamed: a name a person chose could hold anything;
  * `sha` (7 characters) and `pr`;
  * `sender`: `ghost`, `engine` or `person`, by the account's name: which
    kind of account, never its name (names share one namespace with
    people's, and could hold anything), and no rule may match on it
    (relay.py);
  * `state` (`open`, `closed`, `merged`) and `item`, the Plane item
    (`ticket 123`) of the ticket's branch (`agent/ticket 123`), else the one a lab pull request's title starts with, so an event leads
    to its ticket.

A repository that lives on the forge (its project's `home`) is in the
company's own org there, not its working copies': its tickets, pull requests,
reviews and comments are taken the same way (`issue.*` too, subject
`.../issue/<n>`), its pushes are not (most of that org are copies, which the
mirror pushes all day). And who changed a text there is kept, apart from the
bus, for the forge tells nobody afterwards (`text_row`; docs/sessions.md, "Who
edited what on the lab forge"): the text as a digest, and the account's number
and name, which the engine holds against those it trusts.

Never a title, a comment, a review's words, a commit message or an address.
Any other event Forgejo sends is answered 200 and ignored, so Forgejo does
not mark the webhook failing. Each event is appended to the store as
`event.received` and routed (relay.Router): the source's rules say which
ring the tick (a lab pull request opened, approved or sent back), so the
engine sees a ghost's handoff to another at once instead of at its next
read. A store that is away is a 503; Forgejo does not send again, so the
next read picks the work up as before.

A pull request of a repository on the forge itself, not of a working copy, is
no event of the bus. It may start a run there (forgestart.py, `starter`): a
site's preview, for the repositories the business's `forge_starts` lists.
Every decision is one log line,
never the body, the signature or the secret. Standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timezone

from forgestart import pull_of
from relay import FORGE_BRANCH_RE, FORGE_KINDS, SECRETISH_RE, append, store_event

__all__ = ["ForgeHooks", "ForgePort", "forge_item", "forge_event", "kind_of", "text_row", "digest", "ROUTE_RE", "SECRET_FILE", "EVENTS", "FORGE_HOOK_LIMITS"]

ROUTE_RE = re.compile(r"/v1/forge/webhook/([a-z0-9][a-z0-9-]{0,40})")
SECRET_FILE = "webhook_secret"
# The working copies' owner is `<owner>-work` (forgewake.WORK_SUFFIX): the
# repository's own name on GitHub is the owner without it.
WORK_SUFFIX = "-work"
# X-Forgejo-Event-Type, as Forgejo 15.0.13 sent them (2026-12-22), and the
# shape of the signed body each must have (`kind_of`): a push has `ref`,
# `after` and `pusher`; a review, `review.type` naming the same event type;
# a comment on a pull request, `comment` and `is_pull`; a pull request's own
# event, `action` and `pull_request` and neither of the others. (Its
# X-Forgejo-Event is `pull_request_approved`, `issue_comment` and so on.)
EVENTS = {"push": "push", "pull_request": "pull_request", "pull_request_sync": "pull_request",
          "pull_request_review_approved": "review.approved", "pull_request_review_rejected": "review.rejected",
          "pull_request_review_comment": "review.commented", "pull_request_comment": "comment.created",
          "issues": "issue", "issue_label": "issue.labeled", "issue_comment": "comment.created"}
# A workflow's run that ended, for whoever waits for its commit's checks (runchain.py `checks_done`); no event of the bus.
# Its body is `action`, `run` and `prior_status`. Not counted on: a step also looks again at its time.
RUN_ENDS = {"action_run_success": "success", "action_run_failure": "failure", "action_run_recover": "recover"}
# A run's end is taken once, and only within this of the moment it says it stopped: the same signed body wakes nobody again.
RUN_END_SECONDS, RUN_END_AHEAD_SECONDS, MOST_RUN_ENDS = 600, 60, 5000
ISSUE_ACTIONS = ("opened", "reopened", "closed", "edited")
PULL_ACTIONS = ("opened", "reopened", "closed", "synchronized", "edited")
FORGE_HOOK_LIMITS = {"request_seconds": 10.0, "idle_seconds": 5.0, "max_connections": 16, "max_per_source": 8}
# A ticket's edit has the text twice, as it was and as it is. An event over this is lost, and an edit with it.
MAX_BODY_BYTES = 8 * 1024 * 1024
_LOGIN_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_SIGNATURE_RE = re.compile(r"[0-9a-f]{64}")
_SECRET_RE = re.compile(r"[!-~]{16,256}")
_OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
# The branches the bus names (relay.FORGE_BRANCH_RE): the engine's own and a
# default branch's usual names. Any other is left unnamed: a name a person
# chose could hold anything, a key with a slash or a dash in it too, and no
# filter of shapes is proof against that.
_BRANCH_RE = FORGE_BRANCH_RE
OTHER_BRANCH = ""
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_SENDER_KINDS = (("ghost-", "ghost"), ("forge-", "engine"))
# Where the engine names a Plane item: the ticket's branch (`agent/ticket 123`),
# else a lab pull request's title that starts with it (`ticket 123: ...`). Not
# anywhere in a title: `Fix CVE-2026-12345` names no item.
# The engine's REF grammar (scripts/agentlib/markers.py SUBJECT_RE).
_ITEM = r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}"
_ITEM_BRANCH_RE = re.compile(rf"agent/({_ITEM})")
_ITEM_TITLE_RE = re.compile(rf"({_ITEM}): ")

OK = (200, {"status": "ok"})
IGNORED = (200, {"status": "ignored"})
NOT_FOUND = (404, {"error": "not found"})
NOT_ALLOWED = (405, {"error": "method not allowed"})
FORBIDDEN = (403, {"error": "forbidden"})
BAD = (400, {"error": "not a Forgejo webhook"})
AWAY = (503, {"error": "the store is away"})


def _iso(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def _clean(value: str) -> bool:
    """Nothing shaped like a credential in a repository's owner or name (each
    on its own: the filter counts `/` and `-` among a key's characters, so a
    whole path is often longer than its limit; neither part holds a slash)."""
    return not any(SECRETISH_RE.search(part) for part in value.split("/"))


def _branch(name) -> str:
    """The branch as the bus names it: one of the shapes above, else ''."""
    return name if isinstance(name, str) and _BRANCH_RE.fullmatch(name) and not SECRETISH_RE.search(name) else OTHER_BRANCH


def _repo(data: dict, org: str) -> tuple:
    """(its full name on the forge, the repository's own name), or ('', '')
    for one outside the business's org and its working copies'."""
    repository = data.get("repository")
    full = repository.get("full_name") if isinstance(repository, dict) else None
    if not org or not isinstance(full, str) or full.count("/") != 1:
        return "", ""
    owner, name = full.split("/")
    if owner not in (org, org + WORK_SUFFIX) or not (_OWNER_RE.fullmatch(owner) and _NAME_RE.fullmatch(name) and _clean(full)):
        return "", ""
    return full, f"{org}/{name}"


def _sender(data: dict) -> str:
    sender = data.get("sender")
    login = (sender.get("login") or sender.get("username")) if isinstance(sender, dict) else None
    return next((kind for prefix, kind in _SENDER_KINDS if isinstance(login, str) and login.startswith(prefix)), "person")


def forge_item(branch, title=None) -> str:
    """The Plane item (`ticket 123`) the branch is the ticket's branch of, else
    the one the title starts with, or ''."""
    found = _ITEM_BRANCH_RE.fullmatch(branch) if isinstance(branch, str) else None
    if found is None and isinstance(title, str):
        found = _ITEM_TITLE_RE.match(title[:40])
    return found.group(1) if found else ""


def kind_of(data: dict) -> str:
    """Which of EVENTS' event types the signed body is, by its shape alone, or ''."""
    review = data.get("review")
    if isinstance(review, dict):
        named = review.get("type")
        return named if named in ("pull_request_review_approved", "pull_request_review_rejected", "pull_request_review_comment") else ""
    if isinstance(data.get("comment"), dict):
        if data.get("action") != "created":
            return ""
        if data.get("is_pull") is True:
            return "pull_request_comment" if isinstance(data.get("pull_request"), dict) else ""
        return "issue_comment" if data.get("is_pull") is False and isinstance(data.get("issue"), dict) else ""
    if isinstance(data.get("pull_request"), dict) and isinstance(data.get("action"), str):
        return "pull_request"
    if isinstance(data.get("ref"), str) and isinstance(data.get("after"), str) and isinstance(data.get("pusher"), dict):
        return "push"
    if isinstance(data.get("issue"), dict):
        return "issue_label" if data.get("action") in ("label_updated", "label_cleared") else "issues"
    return ""


MOST_TEXT = 65536         # characters: the store keeps no longer one (sessions/forgetexts.py)


def digest(text: str) -> str:
    """As the engine's (scripts/agentlib/forgetickets.py `digest`)."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def text_row(data: dict, delivery: str, now: float, org: str) -> dict | None:
    """Who made a text what it now is, for the store's /v1/forge/text, of a
    ticket, pull request or comment of a repository that lives on the forge;
    None when this event changed none. A label given or taken says how the text
    was then (`before` and `after` the same), so one given to a text whose edit
    never came shows. At the later of the forge's time and
    ours: an admin may give an edit an earlier one. A ticket's or pull request's
    own text goes along as it reads (`text`), when it isn't too long to keep."""
    full, _repository = _repo(data, org)
    action = {"label_updated": "seen", "label_cleared": "seen"}.get(data.get("action"), data.get("action"))
    if not full.startswith(f"{org}/") or action not in ("opened", "created", "edited", "seen") or isinstance(data.get("review"), dict):
        return None
    comment = data.get("comment") if isinstance(data.get("comment"), dict) else None
    on = next((data[key] for key in ("issue", "pull_request") if isinstance(data.get(key), dict)), None)
    changed, sender = comment or on, data.get("sender")
    changes = data.get("changes") if isinstance(data.get("changes"), dict) else {}
    if on is None or not isinstance(sender, dict) or (action == "edited" and not isinstance(changes.get("body"), dict)):
        return None
    was = changes["body"].get("from") if action == "edited" else changed.get("body") if action == "seen" else None
    login, body, said = sender.get("login"), changed.get("body"), changed.get("updated_at")
    try:
        at = max(now, datetime.fromisoformat(said).timestamp())
    except (TypeError, ValueError, OverflowError):
        at = now
    if (type(on.get("number")) is not int or type(sender.get("id")) is not int or not isinstance(login, str) or not _LOGIN_RE.fullmatch(login)
            or not isinstance(body, str) or (comment is not None and type(comment.get("id")) is not int) or (action in ("edited", "seen") and not isinstance(was, str))):
        return None
    return {"schema": 1, "repo": full.split("/")[1], "number": on["number"], "comment": comment["id"] if comment is not None else 0, "at": _iso(at),
            "editor": {"id": sender["id"], "login": login}, "before": digest(was) if was is not None else None, "after": digest(body), "delivery": delivery,
            **({"text": body} if comment is None and len(body) <= MOST_TEXT and "\x00" not in body else {})}


def keep_text(broker, business: str, row: dict) -> bool:
    """The store holds the row."""
    return _tell_store(broker, business, "/v1/forge/text", row) is not None


def _tell_store(broker, business: str, path: str, row: dict) -> bytes | None:
    """The store's answer to a 200, or None."""
    store = broker.sessions
    token = store.token() if store.url else None
    if token is None:
        return None
    parts = urllib.parse.urlsplit(store.url)
    headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
               "User-Agent": "agent-broker"}
    try:
        status, *rest = store.send(f"{parts.scheme}://{parts.netloc}{path}", headers, json.dumps(row).encode("ascii"), 30.0)
        return (rest[-1] if rest and isinstance(rest[-1], bytes) else b"") if status == 200 else None
    except Exception:  # noqa: BLE001 - a store that is away: the next reader finds an edit nobody saw, and the ticket waits
        return None


class Forgetter:
    """The words of a ticket's text (docs/sessions.md, "How a ticket read before") are for a ticket that may still start. So once an
    hour each repository's open tickets and pull requests are listed on the forge, and the store forgets the words of every other:
    closed, or deleted, which the forge tells nobody. A list that could not be read whole forgets nothing; a repository that is gone,
    everything of it."""

    EVERY = 3600
    MOST_PAGES = 200

    def __init__(self, broker, orgs: dict, log, clock=time.time):
        self.broker, self.orgs, self.log, self.clock = broker, dict(orgs), log, clock

    def start(self, stop) -> threading.Thread:
        def run():
            while not stop.is_set():
                for business in self.orgs:
                    try:
                        self.run_once(business)
                    except Exception as error:  # noqa: BLE001 - never the thread's end: the next pass does all of it again
                        self.log(time=_iso(self.clock()), event="forge_words", business=business, decision="failed", reason=type(error).__name__)
                stop.wait(self.EVERY)
        thread = threading.Thread(target=run, name="forge_words", daemon=True)
        thread.start()
        return thread

    def _ask(self, business: str, repo: str | None, open_: list, before: str) -> dict | None:
        raw = _tell_store(self.broker, business, "/v1/forge/texts/forget", {"schema": 1, "repo": repo, "open": open_, "before": before})
        try:
            answer = json.loads(raw) if raw else None
        except ValueError:
            answer = None
        return answer if isinstance(answer, dict) and isinstance(answer.get("repos"), list) else None

    def _open(self, forge, business: str, repo: str) -> list | None:
        """The numbers of what is open there; [] for a repository that is gone; None when it could not be read whole."""
        where, numbers = f"/repos/{self.orgs[business]}/{repo}", []
        about, why = forge._read(business, where, absent=(404,))
        if why or about is None:
            return None if why else []
        for page in range(1, self.MOST_PAGES + 1):
            listed, why = forge._read(business, f"{where}/issues?state=open&sort=oldest&limit=50&page={page}")
            if why or not isinstance(listed, list) or not all(isinstance(t, dict) and type(t.get("number")) is int for t in listed):
                return None
            numbers += [t["number"] for t in listed]
            if len(listed) < 50:
                return sorted(set(numbers))
        return None

    def run_once(self, business: str) -> None:
        forge = self.broker.egress.forge if self.broker.egress is not None else None
        if forge is None or not forge.on(business):
            return
        # What is opened or edited after this second is kept, whatever the list says.
        before = _iso(self.clock())
        known = self._ask(business, None, [], before)
        for repo in (known or {}).get("repos", []):
            numbers = self._open(forge, business, repo)
            done = self._ask(business, repo, numbers, before) if numbers is not None else None
            self.log(time=_iso(self.clock()), event="forge_words", business=business, repo=repo, decision="failed" if done is None else "forgotten",
                     reason="not_read" if numbers is None else "not_told" if done is None else "closed_or_gone", count=(done or {}).get("count"))


def forge_event(event_type: str, data: dict, delivery: str, now: float, org: str = "") -> dict | None:
    """The relay-shaped item of one Forgejo delivery (relay.store_event takes
    it), or None for one the bus does not take: an event type the body's
    own shape does not bear out is none."""
    shape = kind_of(data)
    # A pull request's sync comes as its own event type, and its signed action says so.
    sync = event_type == "pull_request_sync" and shape == "pull_request" and data.get("action") == "synchronized"
    if not shape or (event_type != shape and not sync):
        return None
    kind = EVENTS.get(event_type)
    full, repo = _repo(data, org)
    if kind is None or not full:
        return None
    facts = {"repo": repo, "sender": _sender(data)}
    if not full.startswith(f"{org}{WORK_SUFFIX}/") and kind == "push":
        return None
    if isinstance(data.get("issue"), dict) and not isinstance(data.get("pull_request"), dict):
        issue = data["issue"]
        number = issue.get("number")
        if type(number) is not int or not 0 < number < 10 ** 7 or full != repo:
            return None
        if kind == "issue":
            if data.get("action") not in ISSUE_ACTIONS:
                return None
            kind = f"issue.{data['action']}"
        if issue.get("state") in ("open", "closed"):
            facts["state"] = issue["state"]
        item = forge_item(None, issue.get("title"))
        subject = f"forge/{full}/issue/{number}"
    elif kind == "push":
        ref = data.get("ref")
        after = data.get("after")
        if not (isinstance(ref, str) and ref.startswith("refs/heads/")):
            return None
        branch = _branch(ref[len("refs/heads/"):])
        if not isinstance(after, str) or not _SHA_RE.fullmatch(after):
            return None
        if set(after) == {"0"}:
            kind = "push.deleted"
        else:
            facts["sha"] = after[:7]
        if branch != OTHER_BRANCH:
            facts["branch"] = branch
        item = forge_item(branch)
        subject = f"forge/{full}/branch/{branch}" if branch else f"forge/{full}/unnamed-branch"
    else:
        pull = data.get("pull_request")
        if not isinstance(pull, dict):
            return None
        number = pull.get("number")
        if isinstance(number, bool) or not isinstance(number, int) or not 0 < number < 10 ** 7:
            return None
        if kind == "pull_request":
            action = data.get("action")
            if action not in PULL_ACTIONS:
                return None
            kind = f"pull_request.{action}"
        head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
        branch, sha = head.get("ref"), head.get("sha")
        branch = _branch(branch)
        if branch != OTHER_BRANCH:
            facts["branch"] = branch
        if isinstance(sha, str) and _SHA_RE.fullmatch(sha):
            facts["sha"] = sha[:7]
        facts["pr"] = str(number)
        state = "merged" if pull.get("merged") is True else pull.get("state")
        if state in ("open", "closed", "merged"):
            facts["state"] = state
        item = forge_item(facts.get("branch"), pull.get("title"))
        subject = f"forge/{full}/pull/{number}"
    if item:
        facts["item"] = item
    if len(subject) > 120:
        return None
    return {"type": kind, "subject": subject, "delivery": delivery, "at": _iso(now), "facts": facts}


class ForgeHooks:
    """What the webhook port does with `/v1/forge/webhook/<business>`.
    `config` is the event registry (relay.EventsConfig) or None, `router`
    a callable giving the broker's event router (set after the port starts),
    `forge_dir` where each business's forge secrets are mounted."""

    def __init__(self, broker, config, router, forge_dir: str, log, clock=time.time, append_events=append, orgs: dict | None = None,
                 starter=None):
        self.starter = starter      # forgestart.ForgeStarter, or None: nothing is started
        self.broker, self.config, self.router, self.forge_dir = broker, config, router, forge_dir
        # business -> its GitHub org; the forge's working copies are `<org>-work`.
        self.orgs = dict(orgs or {})
        self.log, self.clock, self.append = log, clock, append_events
        self.lock, self.run_ends = threading.Lock(), {}         # delivery -> until when it is remembered

    def source(self, business: str):
        sources = (self.config.businesses.get(business) or {}) if self.config is not None else {}
        return next((s for _n, s in sorted(sources.items()) if s.kind in FORGE_KINDS and s.on), None)

    def secret(self, business: str) -> str | None:
        if not self.forge_dir:
            return None
        try:
            with open(os.path.join(self.forge_dir, business, SECRET_FILE), "rb") as handle:
                value = handle.read(1024).decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return value if _SECRET_RE.fullmatch(value) else None

    def _audit(self, remote: str, decision: str, reason: str, **more) -> None:
        self.log(time=_iso(self.clock()), event="forge_webhook", decision=decision, reason=reason, remote=remote, **more)

    def _keep_text(self, business: str, data: dict, delivery: str, remote: str) -> bool:
        """False when a text was changed and the store does not hold by whom."""
        row = text_row(data, delivery, self.clock(), self.orgs.get(business, ""))
        if row is None:
            return True
        kept = keep_text(self.broker, business, row)
        self._audit(remote, "taken" if kept else "deferred", "text_kept" if kept else "text_not_kept", business=business, repo=row["repo"], number=row["number"],
                    comment=row["comment"] or None, delivery=delivery)
        return kept

    def handle(self, method: str, business: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if method != "POST":
            return NOT_ALLOWED
        source = self.source(business)
        secret = self.secret(business) if source is not None else None
        if secret is None:
            self._audit(remote, "refused", "no_forge_source" if source is None else "no_secret",
                        business=business if self.config is not None and business in self.config.businesses else None)
            return NOT_FOUND
        signature = (headers.get("x-forgejo-signature") or "").strip().lower()
        if not _SIGNATURE_RE.fullmatch(signature) or not hmac.compare_digest(
                hmac.new(secret.encode("ascii"), body, hashlib.sha256).hexdigest(), signature):
            self._audit(remote, "refused", "bad_signature", business=business, bytes=len(body))
            return FORBIDDEN
        # The body is what Forgejo signed: the delivery is named by it, so a
        # signed body sent again, under any header, is the same delivery.
        delivery = "forge-" + hashlib.sha256(body).hexdigest()[:32]
        event_type = (headers.get("x-forgejo-event-type") or "").strip()
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            self._audit(remote, "refused", "not_json", business=business, bytes=len(body))
            return BAD
        # Its body alone says so: under this header, anything else is taken as what it is.
        if event_type in RUN_ENDS and isinstance(data.get("run"), dict) and not {"issue", "pull_request", "comment", "review", "pusher"} & set(data):
            return self._run_ended(business, event_type, data, delivery, remote)
        texts = self._keep_text(business, data, delivery, remote)
        answer = self._handle(business, source, event_type, data, delivery, remote)
        return answer if texts else AWAY

    def _new_end(self, delivery: str, stopped) -> bool:
        """Whether this run's end is a fresh one and not taken before. By the time it was signed with, so a restart that
        forgets what was taken opens no more than these minutes."""
        try:
            at = datetime.fromisoformat(stopped).timestamp()
        except (TypeError, ValueError, OverflowError):
            return False
        with self.lock:                         # one look at the clock for both, or a digest could be forgotten between them
            now = self.clock()
            if not -RUN_END_AHEAD_SECONDS <= now - at <= RUN_END_SECONDS:
                return False
            self.run_ends = {key: until for key, until in self.run_ends.items() if until >= now}
            if delivery in self.run_ends or len(self.run_ends) >= MOST_RUN_ENDS:
                return False
            self.run_ends[delivery] = at + RUN_END_SECONDS
        return True

    def _run_ended(self, business: str, event_type: str, data: dict, delivery: str, remote: str) -> tuple:
        """Wakes the steps that wait for this commit. Nothing else hangs on it: who hears nothing looks again at its time."""
        run = data["run"]
        full, name = _repo(run, self.orgs.get(business, ""))
        commit = run.get("commit_sha")
        chain = getattr(self.broker, "run_chain", None)
        if not full or not isinstance(commit, str) or not _SHA_RE.fullmatch(commit) or data.get("action") != RUN_ENDS[event_type] or chain is None:
            self._audit(remote, "ignored", "other_event", business=business, forge_event=event_type)
            return IGNORED
        if not self._new_end(delivery, run.get("stopped")):
            self._audit(remote, "ignored", "old_run_end", business=business, forge_event=event_type)
            return IGNORED
        taken = chain.checks_done(business, sorted({full, name}), commit, (full, str(run.get("workflow_id"))))
        self._audit(remote, "taken" if taken else "not_acted", "checks_ended", business=business, forge_event=event_type)
        return OK

    def _start(self, business: str, event_type: str, data: dict, delivery: str, remote: str) -> None:
        """The run an event starts on the forge (forgestart.py). Only for an event
        the store has just taken as new: a delivery sent again starts nothing."""
        pull = pull_of(event_type, data) if self.starter is not None else None
        if pull is None:
            return
        queued = self.starter.later(business, "site-preview", pull[0], {"pr": str(pull[1])})
        if queued != "not_allowed":
            self._audit(remote, "taken" if queued == "queued" else "dropped", f"start_{queued}", business=business, delivery=delivery)

    def _closed(self, business: str, event_type: str, data: dict) -> None:
        """A closed ticket has no next round: the run chain need not keep its work."""
        issue, chain = data.get("issue"), getattr(self.broker, "run_chain", None)
        if chain is None or event_type != "issues" or data.get("action") != "closed" or not isinstance(issue, dict) or type(issue.get("number")) is not int:
            return
        full, name = _repo(data, self.orgs.get(business, ""))
        if full:
            chain.ticket_closed(business, name.split("/")[1], str(issue["number"]))

    def _handle(self, business: str, source, event_type: str, data: dict, delivery: str, remote: str) -> tuple:
        item = forge_event(event_type, data, delivery, self.clock(), self.orgs.get(business, ""))
        said = event_type if event_type in EVENTS or event_type in ("create", "delete") else "other"
        if item is None:
            self._audit(remote, "ignored", "other_event", business=business, forge_event=said)
            return IGNORED
        event, facts = store_event(source, item)
        if event is None:
            self._audit(remote, "ignored", f"not_taken_{facts}", business=business, forge_event=said)
            return IGNORED
        # The router is made after the listener starts: until it is there,
        # nothing is written, so no event is kept that its rules never saw.
        router = self.router() if callable(self.router) else self.router
        if router is None:
            self._audit(remote, "deferred", "no_router", business=business, forge_event=said)
            return AWAY
        receipts = self.append(self.broker, business, [event])
        if receipts is None:
            self._audit(remote, "deferred", "store_away", business=business, forge_event=said)
            return AWAY
        word = receipts[0].get("status") if isinstance(receipts[0], dict) else None
        routed = ()
        if word == "appended":
            try:
                routed = router.route(business, source, event["payload"]["type"], facts, event["payload"])
            finally:    # the store has the event now, so no second delivery would start it
                self._start(business, event_type, data, delivery, remote)
                self._closed(business, event_type, data)
        # `duplicate` (the same body again in the same second) and `conflict` (the same
        # body again later: the store also keys on the time) act on nothing; nor does a
        # refusal.
        reason = word if word in ("appended", "duplicate", "conflict", "refused") else "other_receipt"
        self._audit(remote, "taken" if word == "appended" else "not_acted", reason, business=business, type=event["payload"]["type"],
                    delivery=event["payload"]["delivery"], acts=",".join(routed) or None)
        return OK


class ForgePort:
    """What the forge's own listener serves (BROKER_FORGE_HOOK_PORT): POST
    /v1/forge/webhook/<business>, and nothing else."""

    def __init__(self, hooks: ForgeHooks):
        self.hooks = hooks

    def log(self, **fields) -> None:
        self.hooks.log(**fields)

    def body_limit(self, method: str, target: str) -> int:
        return MAX_BODY_BYTES

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        found = ROUTE_RE.fullmatch(target.split("?", 1)[0])
        if found is None:
            return NOT_FOUND
        return self.hooks.handle(method, found.group(1), headers, remote, body)
