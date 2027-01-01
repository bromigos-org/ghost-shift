"""The one way a run's ledger line is written: as a comment on the month's
issue, to the session store, or both (docs/sessions.md, "The store as the
ledgers' record").

`append` writes one line. Where it goes is the ledger's interval in the store
(agentlib/ledgersource.py): `github`, a comment; `dual`, a comment and then
its direct line, one line by its key; `store`, the store alone. Only a ledger
the configuration names (`ledger_sources`) can be anywhere but `github`, so
for every other nobody is asked and nothing changes.

One line, once, whatever fails:

  * **The store decides, not this run.** A write says the interval it was
    made under. When the ledger moved meanwhile, the store keeps nothing and
    says where it is now, and the line is written there. A line it had
    already kept (its answer was lost) is `duplicate`, before and after a
    move: each line keeps its key through every try.
  * **GitHub out of reach, `dual`:** the line goes to the store under a key of
    its own. When the comment was made after all, and only the answer was
    lost, the two have the same text, and a reader takes them as one
    (ledgersource.py `unanswered`).
  * **On the lab's forge, `dual`:** no comment is made. It would be the forge's, which nothing copies and no reader takes: the
    line goes to the store under a key of its own, or is NotWritten.
  * **The store out of reach, `dual`:** the comment stands for the line,
    but in the minutes when the ledger may just have moved to `store`: then
    `NotWritten`, for no reader may take it. The comment stands too for a job
    with neither the run's pass (scripts/ledger_pass.py) nor a right to an
    identity token, which says so once.
  * **The store out of reach, `store`** (or the interval unknown on a ledger
    the configuration gives the store alone): tried for `patience()`
    seconds, then `NotWritten`. Never a comment instead: no reader would take it.

A comment goes on the oldest of the month's issues with room (`issue`):
shards keep the exact month title, so readers include them. Closed shards
stay readable and writable. Two runs that create one at once leave two, both
read.
"""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import os
import re
import secrets
import time
from http.client import HTTPException

from . import brokerclient, ledgerdirect, ledgerread, ledgersource, ledgerstore
from .config import Config
from .github import ACTIONS_BOT, GitHub, GitHubError

# Leave room for writers already holding an issue and cancellation lines.
# This is headroom, not a distributed reservation against concurrent writers.
WRITE_LIMIT = 2400
CAPACITY_MESSAGE = "Commenting is disabled on issues with more than 2500 comments"
# The broker's routes for a store-first line: a run's, and the tick's own.
WRITE_ROUTE, TICK_ROUTE = "/v1/sessions/ledger/write", "/v1/sessions/ledger"
# One line's own answer (`as_kept`) names every line of its month that was taken back.
READ_ROUTE, READ_BYTES = "/v1/sessions/ledger/read", 2 * 1024 * 1024
# How long a line waits for a store out of reach (AGENT_LEDGER_PATIENCE).
PATIENCE_SECONDS = 300
# How long one try waits for its answer.
TRY_SECONDS = 10
# After a wait in vain, the next lines of this process get one try of this length each, for this long (`patience`).
SHORT_SECONDS, QUIET_SECONDS = 5, 300
# How long the list of ledger issues a write chose its issue from serves the next writes (`_listed`), in seconds.
LIST_SECONDS = 120
# When the store last did not answer this process (time.monotonic).
_DOWN: list = [None]
# A ledger moves a few times in its life: more than this in one write is a fault, not a move.
MOST_MOVES = 4
# Where each ledger is written, as the store last told this process: {store name: {"source", "from", "spans"}}. An old answer does
# no harm: the store refuses a line written under it, and dual lasts longer than any run does (ledger_sources.py).
_KNOWN: dict = {}
# The ledgers this process said it writes on GitHub alone, once each.
_TOLD: set = set()


class NotWritten(GitHubError):
    """The line is nowhere a reader takes it from: the caller's record is not made. A GitHubError, so that every caller
    does what it does when GitHub refuses its comment: a start whose line is not written starts nothing. `maybe`: the
    line was sent and no answer came, so the store may have kept it all the same. `before`: the store keeps a line under this
    very key already, in other words."""

    def __init__(self, words: str, maybe: bool = False, before: bool = False):
        super().__init__(503, "POST", "the session store", words)
        self.maybe, self.before = maybe, before

    def __str__(self) -> str:
        return self.message


class _Time:
    """What one line may still wait for the store, over all it asks: `patience()` and one try, and never less than a
    short try for an ask (GitHub's own time for the comment between them is not counted)."""

    def __init__(self):
        self.wait, self.each = patience(), SHORT_SECONDS if _quiet() else TRY_SECONDS
        self.left = self.wait + self.each

    def ask(self, *args, **more) -> tuple:
        began = time.monotonic()
        try:
            with brokerclient.within(max(SHORT_SECONDS, self.left)):
                return brokerclient.post(*args, wait_for=self.wait, timeout=self.each, **more)
        except HTTPException as error:
            raise _OutOfReach(f"the store's answer was cut short ({type(error).__name__})") from None
        finally:
            self.left -= time.monotonic() - began


class _NoIdentity(Exception):
    """This job has no pass and no right to an identity token: it cannot ask the store anything."""


class _OutOfReach(Exception):
    """The store gave no answer: a line sent to it may be kept or not."""


# How this process proves what it is: set by its script (`identify`), never by the library on its own.
_IDENTITY: list = [None]
# The last identity token this process sent the broker.
_SENT: list = [""]


def identify(asker) -> None:
    """The script's own way to an identity token for the broker, `asker(broker)`. Without one, or in a job with no right
    to a token, a line keeps to GitHub (`_NoIdentity`)."""
    _IDENTITY[0] = asker


def _token(broker: str) -> str:
    """An identity token this process has not sent yet: the lab's forge
    gives the same one twice in a second, and each counts once."""
    for _ in range(4):
        token = _IDENTITY[0](broker)
        if token != _SENT[0] or os.environ.get("AGENT_IDENTITY_FILE"):       # a pod's own is one token for many asks
            break
        time.sleep(1.1)
    _SENT[0] = token
    return token


def bearer(broker: str):
    """What each ask of the broker proves this run with, as a callable: the run's pass where this job was handed one
    (good many times), else an identity token of its own; None when it has neither."""
    held = brokerclient.run_pass()
    if held:
        return lambda: held
    return (lambda: _token(broker)) if _IDENTITY[0] is not None and brokerclient.may_ask() else None


def _quiet() -> bool:
    return _DOWN[0] is not None and time.monotonic() - _DOWN[0] < QUIET_SECONDS


def patience() -> int:
    """How long one line waits for a store that does not answer (and TRY_SECONDS more for its last try). A step that writes many (Act) waits once: for
    QUIET_SECONDS after the store did not answer, a line is tried once, for SHORT_SECONDS."""
    if _quiet():
        return 0
    raw = os.environ.get("AGENT_LEDGER_PATIENCE", "").strip()
    return min(1800, int(raw)) if raw.isdigit() and len(raw) <= 5 else PATIENCE_SECONDS


def _listed(gh: GitHub, cfg: Config, title: str, fresh: bool) -> list[dict]:
    """The issues with this title, from the list the last write read when that is under LIST_SECONDS old and has the title.

    A run's last step writes a dozen ledgers, one line each, and listed the same issues again for every line (two calls each,
    2026-12-22). A write needs only an issue's number and its count of comments: this process adds its own (`_ledger_counts`),
    and for other writers' there is WRITE_LIMIT's headroom, then GitHub's refusal, which lists again (`fresh`). A read never
    takes this list: it goes by when an issue was last written on (ledgerread.py `state_issues`)."""
    from . import runtime

    held = getattr(gh, '_ledger_list', None)
    if not fresh and held is not None and held['repo'] == (cfg.org, cfg.control_repo) and time.monotonic() - held['at'] < LIST_SECONDS:
        same = [i for i in held['issues'] if i.get('title') == title]
        if same:
            return same
    started = time.monotonic()
    issues = runtime.state_issues(gh, cfg, titles=(title,))
    try:
        gh._ledger_list = {'repo': (cfg.org, cfg.control_repo), 'at': started, 'issues': [dict(i) for i in issues]}
    except AttributeError:
        pass
    return [i for i in issues if i.get('title') == title]


def issue(gh: GitHub, cfg: Config, title: str, body: str, create: bool = True, excluded: frozenset[int] = frozenset()) -> dict | None:
    """Oldest shard with headroom, discovering lagging shards before creating."""
    from . import runtime

    counts = getattr(gh, '_ledger_counts', {})
    held = getattr(gh, '_ledger_list', None)
    same = _listed(gh, cfg, title, fresh=bool(excluded))

    def writable(candidates: list[dict]) -> dict | None:
        for candidate in sorted(candidates, key=lambda i: i['number']):
            number = int(candidate['number'])
            if number in excluded:
                continue
            count = candidate.get('comments')
            if count is None:
                # GraphQL's lag fallback does not include comment counts.
                count = gh.issue(cfg.org, cfg.control_repo, number).get('comments', 0)
            if max(int(count), counts.get(number, 0)) < WRITE_LIMIT:
                return dict(candidate, comments=count)
        return None

    selected = writable(same)
    if selected is None and held is not None and held is getattr(gh, '_ledger_list', None):
        # Full by the list held: another writer may have made the next one since.
        selected = writable(_listed(gh, cfg, title, fresh=True))
    if selected is not None or not create:
        return selected
    # An old full issue satisfies the title lookup, so state_issues would not
    # otherwise ask GraphQL about a newer shard hidden by REST lag.
    try:
        found = gh.labelled_issues_graphql(cfg.org, cfg.control_repo, cfg.label('state'))
    except AttributeError:  # Older test/in-process adapters have only REST.
        found = []
    lagging = [i for i in found if i.get('title') == title and (i.get('user') or {}).get('login') == ACTIONS_BOT]
    for candidate in lagging:
        runtime._remember(gh, candidate, cfg.control_repo)
    selected = writable(lagging)
    if selected is not None:
        return selected
    runtime.not_lost(gh, cfg, title)
    made = gh.create_issue(cfg.org, cfg.control_repo, title, body, [cfg.label('state')])
    runtime._remember(gh, dict(made, title=title, state=made.get('state') or 'open',
                               user=made.get('user') or {'login': ACTIONS_BOT}), cfg.control_repo)
    return made


def _comment(gh: GitHub, cfg: Config, base: str, line: str, body: str = "") -> dict:
    """The line as a comment, once, retrying only a definite capacity rejection, at most once.

    The unchanged line carries the same event/nonce on retry. Other errors,
    including ambiguous transport failures, propagate without another POST.
    """
    from . import runtime

    counts = getattr(gh, '_ledger_counts', None)
    if counts is None:
        counts = gh._ledger_counts = {}
    title = runtime.ledger_title(base, runtime.now())
    body = body or 'Append-only ledger. All issues with this month title are read together.'
    selected = issue(gh, cfg, title, body)
    number = int(selected['number'])
    try:
        written = gh.comment(cfg.org, cfg.control_repo, number, line)
    except GitHubError as error:
        if error.status != 403 or error.message.rstrip('.') != CAPACITY_MESSAGE:
            raise
        counts[number] = 2500
        selected = issue(gh, cfg, title, body, excluded=frozenset((number,)))
        number = int(selected['number'])
        written = gh.comment(cfg.org, cfg.control_repo, number, line)
    counts[number] = max(counts.get(number, 0), int(selected.get('comments') or 0)) + 1
    return written


def _send(ledger: str, lines: list, interval: dict | None, left: _Time) -> dict:
    """One ask of the store through the broker: its answer. Each try has the
    run's pass or an identity token of its own (one counts once), and the same lines. No
    lines: only the question where the ledger is written now."""
    from . import runtime

    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    prove = bearer(broker)
    if prove is None:
        raise _NoIdentity("this job has neither this run's pass nor a right to an identity token, so it cannot write to the session store")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise _OutOfReach("AGENT_BROKER_URL is not set to the broker's address")
    workflow = os.path.basename(runtime.env("GITHUB_WORKFLOW_REF").split("@", 1)[0])
    try:
        status, answer = left.ask(broker, TICK_ROUTE if workflow == "tick.yml" else WRITE_ROUTE, prove, {"schema": 1, "ledger": ledger, "lines": lines, "interval": interval})
    except brokerclient.NoToken as error:
        _DOWN[0] = time.monotonic()
        raise _OutOfReach(str(error)) from None
    _DOWN[0] = None
    spans = ledgersource.intervals(answer, ledger) if isinstance(answer, dict) else None
    said = answer.get("interval") if isinstance(answer, dict) else None
    if (status != 200 or spans is None or not isinstance(said, dict) or said != {k: spans[-1][k] for k in ("source", "from")}
            or not isinstance(answer.get("results"), list)):
        # 403 (not this job's to write), 400 or 404 (an older store or broker): nothing was kept. An answer cut short, or
        # the broker's word that the store's was none (5xx): the line may be kept.
        raise (_OutOfReach if status == 200 or status >= 500 else NotWritten)(f"the store did not take it: the account broker answered {status}")
    _KNOWN[ledger] = {"source": said["source"], "from": said["from"], "spans": spans}
    return answer


class NotSaid(Exception):
    """The store gave no answer about a line, or one that is not about it."""


def as_kept(ledger: str, line: dict) -> tuple[str, bool]:
    """What the store says now of one of its own lines, `line` as a job's copy has it (`key`, `comment_id`, `month`): (the SHA-256 of
    the text it was kept with, was it taken back?). Asked with this job's own proof, for that line alone. Anything but an
    answer about that very line is NotSaid."""
    from . import runtime

    broker, seq = runtime.env("AGENT_BROKER_URL").rstrip("/"), line["comment_id"] - ledgerread.DIRECT_ID_BASE
    prove, left = bearer(broker), _Time()
    if prove is None or not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotSaid("this job cannot ask the session store")
    try:
        status, answer = left.ask(broker, READ_ROUTE, prove, {"schema": 1, "ledger": ledger, "months": [line["month"]], "after": seq - 1, "limit": 1,
                                                              "keys_only": True, "direct": "only"}, max_bytes=READ_BYTES)
    except (brokerclient.NoToken, _OutOfReach):
        _DOWN[0] = time.monotonic()
        raise NotSaid("the session store did not answer") from None
    _DOWN[0] = None
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1 or answer.get("ledger") != ledger:
        raise NotSaid(f"the account broker answered {status}")
    lines, back = answer.get("lines"), ledgerread._revoked(answer)
    said = lines[0] if isinstance(lines, list) and len(lines) == 1 and isinstance(lines[0], dict) else {}
    if (said.get("key"), said.get("seq")) != (line["key"], seq) or not re.fullmatch(r"[0-9a-f]{64}", str(said.get("sha256"))) or back is None:
        raise NotSaid("the session store's answer is not about that line")
    return said["sha256"], line["key"] in back


def _counts(ledger: str, comment: dict) -> bool:
    """Whether a reader takes this comment: by the interval GitHub's time for it falls in (ledgersource.py `union`),
    which another move since can have made a `store` one."""
    return ledgersource.source_at(_KNOWN[ledger]["spans"], str(comment.get("created_at") or "")) in (ledgersource.GITHUB, ledgersource.DUAL)


def _past_a_day(since: str, comment: dict) -> bool:
    """Whether `dual` had lasted the day after which the store lets a ledger move to it alone (sessions.py
    LEDGER_DUAL_SECONDS), an hour's difference between the clocks allowed for."""
    return ledgersource.seconds(str(comment["created_at"])) - ledgersource.seconds(since) > 23 * 3600


def _keep(ledger: str, key: str, line: str, interval: dict, left: _Time) -> dict | None:
    """The line kept in the store under `interval`: its record, as a
    comment's; None when the ledger is written elsewhere now (`_KNOWN`)."""
    from . import runtime

    for _ in range(2):
        now = runtime.now()
        at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        results = _send(ledger, [{"key": key, "month": now.strftime("%Y-%m"), "author": ACTIONS_BOT, "at": at, "body": line}], interval, left)["results"]
        result = results[0] if len(results) == 1 and isinstance(results[0], dict) else {}
        word, why = result.get("result"), result.get("why")
        if word in ("kept", "duplicate"):
            seq = result.get("seq")
            if result.get("key") != key or not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
                raise _OutOfReach("the store's answer is of no line of this number, or of another")
            return {"id": ledgerread.DIRECT_ID_BASE + seq, "key": key, "created_at": at, "body": line, "user": {"login": ACTIONS_BOT}}
        if why in ("source_moved", "not_store_first"):
            return None
        if why != "bad_month":          # sent at the month's last second: once more, in the new one
            break
    if word not in ("refused", "differs"):
        raise _OutOfReach("the store's answer has no word on it")
    raise NotWritten(f"the store did not take it: {word}{f' ({why})' if why else ''}", before=word == "differs")


# The ledgers whose lost line fails the run where people see it (`lost`): what ran, and what each account used.
MUST_BE_KEPT = ("runs", "accounts")
LOST_FILE = "ledger-lines-lost"


def fail_after(base: str, words: str) -> None:
    """Fails this run for a line of that ledger it could not write, whether or not the configuration names the ledger, but
    only in the job after this one (`_lost`): a limit nobody can read must be seen, and what this job keeps is kept first."""
    _lost(ledgerstore.BY_TITLE[base], words)


def _lost(ledger: str, words: str) -> None:
    """Says it as an error, and notes it for the job's own check at its end (scripts/ledger_lost.py): the work that goes on
    after a lost line (a push, an approval kept) is never stopped by it."""
    print(f"::error::{' '.join(words.split())}")
    where = os.environ.get("RUNNER_TEMP", "")
    if where and not _note(ledger, where):
        atexit.register(_note, ledger, where)          # once more at this step's end


def _note(ledger: str, where: str) -> bool:
    """The lost line noted. A disk that is full may leave the note empty (`lost` then says all of them), or make none: with
    no room left the job's last word can't be written either, and that step fails the run."""
    try:
        with open(os.path.join(where, LOST_FILE), "a", encoding="ascii") as handle:
            handle.write(ledger + "\n")
        return True
    except OSError as error:
        print(f"::error::the lost line could not be noted for this run's last job ({type(error).__name__})")
        return False


def lost() -> list:
    """The ledgers of MUST_BE_KEPT this job lost a line of, each once; all of them when the note is there and does not say."""
    try:
        with open(os.path.join(os.environ.get("RUNNER_TEMP", ""), LOST_FILE), encoding="ascii") as handle:
            found = set(handle.read().split())
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        return list(MUST_BE_KEPT)
    return [name for name in MUST_BE_KEPT if name in found] or list(MUST_BE_KEPT)


def _said(ledger: str, line: str) -> str:
    """A Runs line as the store takes it: every `run=` in it is this run's own. The words for people under its markers can
    quote anything, so a field's `=` in them becomes `:`."""
    if ledger != "runs":
        return line
    rows = line.split("\n")
    return "\n".join(row if at == 0 or row.startswith("<!--") else re.sub(r"\b(run|posted)=", r"\1:", row) for at, row in enumerate(rows))


def append(gh: GitHub, cfg: Config, base: str, line: str, body: str = "", once: str = "") -> dict:
    """`_append`, and a line of the ledgers MUST_BE_KEPT names that is not written is said where people see it, once the
    configuration names the ledger. `once`: what the line is about, for one that a second attempt of its run would write
    again: the store then keeps it under one key, once, and refuses it in other words (NotWritten `before`). An answer cut short or out of shape is a NotWritten too (the line may
    be there): every caller goes on, or stops, as it does for GitHub's refusal."""
    ledger = ledgerstore.BY_TITLE.get(base)
    try:
        try:
            return _append(gh, cfg, base, line, body or _bodies().get(base, ""), once)
        except (OSError, HTTPException, ValueError, LookupError, TypeError, AttributeError, ArithmeticError) as error:      # an answer with a field missing, too
            raise NotWritten(f"a line of the {base} ledger may not be written: its answer could not be read ({type(error).__name__})", maybe=True) from error
    except GitHubError as error:
        # What a first try of the run wrote of the same thing is kept, so nothing is lost.
        if ledger in MUST_BE_KEPT and ledger in (getattr(cfg, "ledger_sources", None) or {}) and not (once and getattr(error, "before", False)):
            _lost(ledger, error.message if isinstance(error, NotWritten) else f"a line of the {base} ledger was not written: GitHub answered {error.status}")
        raise


def ready(gh: GitHub, cfg: Config, base: str, body: str = "") -> None:
    """Whether a line of this ledger could be written now, for a caller about to make something outside that only its line
    accounts for. While the ledger takes comments: its month's issue is there, or made. In the store: the store says so.
    GitHubError or NotWritten when it can't be had."""
    from . import runtime

    ledger = ledgerstore.BY_TITLE.get(base)
    wanted = (getattr(cfg, "ledger_sources", None) or {}).get(ledger)
    if wanted != ledgersource.STORE and not (wanted == ledgersource.DUAL and brokerclient.on_forge()):
        issue(gh, cfg, runtime.ledger_title(base, runtime.now()), body or _bodies().get(base) or "Append-only ledger. All issues with this month title are read together.")
        return
    try:
        _send(ledger, [], None, _Time())
    except (_NoIdentity, _OutOfReach, NotWritten) as error:
        raise NotWritten(f"a line of the {base} ledger could not be written now: {error}") from None


def _bodies() -> dict:
    """The text of a month's issue, by the ledger's title, where the writer gives none."""
    from . import markers
    return {ledgerstore.LEDGERS["runs"]: markers.RUNS_BODY, ledgerstore.LEDGERS["accounts"]: markers.ACCOUNTS_BODY}


def unanswered(error) -> bool:
    """Whether GitHub may have made the comment this error is about: no answer came, one that could not be read, or its own
    failure. Its refusal (a 4xx) says it did not."""
    return error is not None and (not isinstance(error, GitHubError) or error.status == 0 or error.status >= 500)


def _append(gh: GitHub, cfg: Config, base: str, line: str, body: str = "", once: str = "") -> dict:
    """Write one ledger line, once, where the ledger is written now (above):
    the comment, or the store's record in a comment's shape. `body`: the
    text of the month's issue, if this line is what makes it. GitHubError as
    before when it is a comment that failed; NotWritten when it is the store."""
    ledger = ledgerstore.BY_TITLE.get(base)
    wanted = (getattr(cfg, "ledger_sources", None) or {}).get(ledger)
    if wanted is None:
        return _comment(gh, cfg, base, line, body)
    line = _said(ledger, line)
    key = "st-" + (hashlib.sha256(f"once {ledger} {once}".encode()).hexdigest()[:32] if once else secrets.token_hex(16))
    comment, failed, sent, left = None, None, False, _Time()
    # Whether a line that isn't in the store may be a comment instead: never on the forge, for a ledger that left GitHub.
    alone = wanted == ledgersource.STORE or (wanted == ledgersource.DUAL and brokerclient.on_forge())
    for _ in range(MOST_MOVES):
        try:
            if ledger not in _KNOWN:
                _send(ledger, [], None, left)
            interval = {k: _KNOWN[ledger][k] for k in ("source", "from")}
            if comment is not None and interval["source"] != ledgersource.DUAL and _counts(ledger, comment):
                return comment          # made while the ledger took comments: that is its line, wherever it is now
            if interval["source"] == ledgersource.GITHUB:
                if comment is None and failed is not None:
                    raise failed
                comment = _comment(gh, cfg, base, line, body)
                if _counts(ledger, comment):
                    return comment
                # GitHub's time for it is before the interval began (at the store's next whole second), while the ledger was
                # the store's alone: no reader takes it. Another, once GitHub's clock is past that; and the tick's note of
                # this one goes, which would make it a line of the store's.
                ledgerdirect.forget(comment.get("id"))
                time.sleep(max(0, min(60, ledgersource.seconds(interval["from"]) - ledgersource.seconds(comment["created_at"]))))
                comment = None
                continue
            if interval["source"] == ledgersource.DUAL and comment is None and failed is None and not brokerclient.on_forge():
                try:
                    comment = _comment(gh, cfg, base, line, body)
                except (GitHubError, OSError, HTTPException, ValueError) as error:       # an answer cut short, too
                    failed = error
                    print(f"::warning::GitHub did not take a line of the {base} ledger ({type(error).__name__}); it goes to the store alone")
            # Keyed from its comment when it has one. (Made after `store` began, by GitHub's clock, no reader takes that
            # comment, and in `store` a line so keyed is a line of its own.)
            sent = True
            kept = _keep(ledger, ledgerdirect.direct_key(comment["id"]) if comment is not None else key, line, interval, left)
            if kept is not None:
                return comment or kept
        except _NoIdentity as error:
            # A job that may not write there (docs/security.md, "The ledgers' writers"). Its comment is the line in `github`
            # and in `dual`; `store` is allowed only once every writer's lines reach the store (config.py).
            if alone:
                raise NotWritten(f"a line of the {base} ledger was not written: {error}") from None
            if ledger not in _TOLD:
                _TOLD.add(ledger)
                print(f"The {base} ledger is written on GitHub alone here: {error}.")
            return _comment(gh, cfg, base, line, body)
        except (_OutOfReach, NotWritten) as error:
            known = (_KNOWN.get(ledger) or {}).get("source")
            if comment is not None and known != ledgersource.STORE:
                if wanted == ledgersource.STORE and _past_a_day(_KNOWN[ledger]["from"], comment):
                    # The tick may have moved the ledger since the question: nobody can say whether a reader takes the comment.
                    raise NotWritten(f"a line of the {base} ledger is on GitHub, and the store could not be asked whether the ledger had moved to it "
                                     f"by then: {error}", maybe=True) from None
                print(f"::warning::a line of the {base} ledger is on GitHub alone (if the ledger moved to the store in that second, no reader takes it): {error}")
                return comment
            if comment is None and failed is None and not alone and known is None:
                print(f"::warning::where the {base} ledger is written could not be asked ({error}); written on GitHub")
                return _comment(gh, cfg, base, line, body)
            raise NotWritten(f"a line of the {base} ledger was not written: {error}", maybe=(sent and isinstance(error, _OutOfReach)) or unanswered(failed),
                             before=getattr(error, "before", False)) from (failed or None)
    raise NotWritten(f"a line of the {base} ledger was not written: the ledger moved {MOST_MOVES} times meanwhile", maybe=unanswered(failed))
