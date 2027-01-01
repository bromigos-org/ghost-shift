"""The lead's moves on stopped tickets, in the planner (agentlib/unstick.py;
docs/lead.md, "Moving stopped work on").

A mixin of the planner's `_Planner`, like keepplan.py: it reads what the
planner already loaded (the open issues, the stuck pull requests it saw, the
ledgers, the lead's requests), decides by code, and changes nothing itself:
what it decides is an `unstick` action for act.py, which writes the Unstick
line first and then the change.

    unstick_cards  the stopped tickets the lead may move: labelled stuck (on
                   the issue or on its pull request), stopped by the tick for
                   a reason the lead takes (agentlib/unstick.py `classify`),
                   not the owner's under triage, not parked on a waits-on line;
                   and a ticket waiting in a class no one has (agentlib/held.py
                   `who` nobody: `unowned_waits`), unchanged for `age_hours`,
                   as `aged` (docs/sessions.md, "The question a card asks")
                   and a ticket waiting in a way no founder decides (unstick
                   WAIT_CLASSES: too large to start again, its pull request
                   closed unmerged or merged), as its class
    unstick_check  the lead's moves (requests of kind `unstick`), each checked
                   by code: still stopped for that reason, a move allowed for
                   it, its words of the right shape, within the caps
    unstick_queue  the cards due for the lead (not offered in `every_hours`),
                   with what stopped them and the reviewer's last findings,
                   for the status feed's `for_unstick`
    lead_may       every card the lead may move now, for the store
"""

from __future__ import annotations

import collections
import hashlib
import json
import math
import os
import re
from collections import Counter
from datetime import timedelta

from . import approvals, backoff, config as config_mod, controlpaths, decisionnote, effectivescope, envfit, homes, scopeanchor, scopereconcile, ladder, task as tasks, trackerclose
from . import outputs
from . import approvedhead, founderq, grants as grants_mod, groom as groom_mod, held as held_mod, handoffnote, labgate, markers, mergequeue, otherrepo, ownstops, parking, policy as policies, preflight, prompts, protected, reviewcap, sizecheck, stillfound, trackeritems, trackers, triage, unstick, reopened, reread
from .forgetickets import NOT_TOLD
from .github import ACTIONS_BOT, GitHubError

REFUSED_ALERT = 3                 # the lead's moves refused for their words in one tick that make a notice
# Stopped tickets whose stop is read (their comments) a tick. 16 until 2026-12-20, when the lead
# (unstick_at_once 3, the brief second reading) cleared every pass it was offered and Plan ran about
# 350-390 s of its 750; 8 until 3 Dec 2026.
MAX_READS = 32
LADDER_READS = 12                 # more of them, for the hand-off ladder (agentlib/ladder.py): lowest rung first
# Cards the feed offers the lead at once (feed.FOR_UNSTICK): every card whose stop the tick read, so no
# read is wasted and no GitHub call is added (12 until 2026-12-12, when 4 of the 16 read were dropped each
# tick with 169 cards on VECTOR; 4 until 3 Dec 2026).
MAX_QUEUE = MAX_READS
MAX_MAY = 400                     # stopped tickets the store is told the lead may move (sessions/sources.py MAX_LEAD_MAY)
# Of them, for cards VECTOR moved before that stopped again: with these alone behind every card never moved, one
# waited as long as new stops kept coming (2026-12-23: brodec#1306 wasn't among a round's cards, new tickets held
# for a file took the places).
MOVED_PLACES = 4
HANDED_READS = 2                  # tickets off the ghosts' queue whose words a tick reads, in turn (`handed_back`)
CLOSE_READS = 20                  # answers "close this ticket" whose run is looked at a tick, the newest first (`close_answered`)
CLOSE_ANSWER_DAYS = timedelta(days=7)      # and how old one may be
STOP_UNREAD = " Not checked: whether a file VECTOR may open stopped it."
# Offered cards with an open pull request whose narrow is checked a tick (`same_head_anchor`: the pull request,
# the Reviews ledger's matching lines and a failed review's artifacts); past it the narrow is offered as before.
NARROW_CHECKS = 8
OWN_STOPS = 12                    # tickets the engine stopped by its own fault that are read for a fresh start a tick (`free_own_stops`)
FULL_REVIEWS = 12                 # of them, the first this many get the review count's full read; the rest the ledger's alone (no call)
STUCK_READS = 40                  # stuck tickets whose label time the day's measure reads a tick
TEXT = 1200
# A ticket held for a file: VECTOR gets its whole text, up to this; `open` is not offered on one it would see cut.
OPEN_TEXT = 8000
TESTS_SHOWN = 10                  # existing tests of the held file VECTOR may open with it, in the one question (`tests_of`)
# The headings scripts/work.py puts over a run's own words when it stops. A heading missing here means VECTOR is asked with an empty
# stop, so tests/test_unstick.py holds this to every one that work.py writes.
RUN_SAID = (unstick.BLOCKED_WORDS, envfit.STOP_HEADING, otherrepo.HEADING, approvedhead.HEADING, "The agent met a decision this run could not settle",
            "The agent asked for another trial", "The agent asked for a trial that can't be run as written",
            "The system tried this round's contract on the commit it starts from")
# A run that published no pull request, left no reason of its own and labelled its ticket stuck itself (scripts/work.py,
# "6. Labels"): its run record is the stop. Until 2026-12-26 `stop_words` never read it, so such a ticket waited `age_hours`
# with no mover and went to VECTOR as `aged`, with an older stop or none (ticket 3769: 94 tickets in 48 hours on 2026-12-18).
# Now its reason is the stop: a class the lead has takes it (`too_large`), the rest are `no_pr`, offered at once.
RUN_RECORD = re.compile(r"\AAgent run \((?:fix|new work)\) for #[0-9]{1,9}: ")      # every run's record, whatever it ended with
RUN_STOP = re.compile(RUN_RECORD.pattern + r".*?result: (no pull request \(.*?\))\. Labelled `(?P<label>[^`]{1,50})`: "
                      r"remove that label to let an agent try again\.", re.S)
RUN_ENDED = "Its run ended with no pull request ("


def run_stop(body, stuck: str) -> str:
    """The reason of a run record that labelled its ticket `stuck` because it
    published no pull request ("Its run ended with no pull request (...)."),
    or '' for any other comment."""
    match = RUN_STOP.match(str(body or ""))
    if match is None or match.group("label") != stuck:
        return ""
    return f"Its run ended with {match.group(1)}."


FINDINGS = 6
REVIEWED_WITHIN = timedelta(hours=12)      # how old a review may be that shows which model families answer now (`nobody_could_review`)
FILES_SHOWN = 8                    # closed files a card offers a narrow to open with it (`may_open`)
# What a stopped ticket left behind in Plane: itself, filed again narrower, or (`/follow`) what it left over.
LEFT_KEY = re.compile(r"unstick/([A-Za-z0-9._-]{1,100})/([1-9][0-9]{0,8})(/follow[0-9]{0,4})?")
_SHIPPED = "its approved change came back from the merge queue, and each attempt after it started on the queue's own commit, which the system's check refuses."
FREED_WHY = {"queue": _SHIPPED, "moved": _SHIPPED,
             "conflict": "its change conflicts with the default branch, so GitHub ran no checks on it, and the system took that for checks that never ran.",
             "unread": "it was ruled to be reviewed again, and the tries from before that ruling stopped it once more with no review started.",
             "depth": "the check of its commits could not follow them back to where the attempt had begun, so it took them for work from elsewhere."}
LEFT_AT_ONCE = 12                 # old leftovers on the lead's list before another ticket's join them (a ticket's leftovers are read side by side)


def _labels(item: dict) -> set:
    return {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}


def _login(item: dict, key: str = "user") -> str:
    return ((item or {}).get(key) or {}).get("login") or ""


_WORD = re.compile(r"[a-z_][a-z0-9_]{3,}")


def belonging(stem: str, texts: dict, said: str = "", memo: dict | None = None) -> list[tuple]:
    """The test files of a module `stem` out of `texts` ({path: text}), best
    first, [(path, why)]: named after it, or importing it. Before the others
    those `said`, the ticket's words, name; then `test_<stem>.py`; then by
    how many of the ticket's words the test has, a rare word counting more and
    one in its name most. `memo` keeps each file's words between calls.
    On 16 second openings of 22 to 26 December 2026 the test that was needed
    was among the first ten twelve times; by how often a test uses the module, six."""
    imports = re.compile(rf"^[ \t]*(?:from[ \t]+(?:[\w.]+\.)?{stem}[ \t]+import\b|(?:from[ \t]+[\w.]+[ \t]+)?import[ \t]+(?:[^\n#]*[^\w\n#])?{stem}(?!\w))", re.M)
    memo = {} if memo is None else memo
    found = {}
    for path, text in texts.items():
        name = path.rsplit("/", 1)[-1][len("test_"):-len(".py")]
        named, imported = name == stem or name.startswith(stem + "_"), stem in text and imports.search(text) is not None
        if named or imported:
            memo.setdefault(path, set(_WORD.findall(text.lower())))
            found[path] = (name, "; ".join(filter(None, ("the ticket names it" if grants_mod.names(said, path) else "",
                                                         "named after the file" if named else "", "imports it" if imported else ""))))
    asked = set(_WORD.findall(said.lower()))
    asked |= {part for word in asked for part in word.split("_") if len(part) > 3}
    rare = {word: math.log(len(found) / count) for word in asked if (count := sum(word in memo[path] for path in found))}

    def rank(path: str) -> tuple:
        name, _why = found[path]
        shared = sum(weight for word, weight in rare.items() if word in memo[path]) / (1 + math.log(1 + len(memo[path])))
        return not grants_mod.names(said, path), name != stem, -shared - 2 * sum(1 + rare.get(word, 0) for word in set(name.split("_")) if word in asked), path
    return [(path, found[path][1]) for path in sorted(found, key=rank)]


class Unsticking:
    def unstick_init(self) -> None:
        self.unstick_lines: list[dict] = []
        self.unstick_requests: list[dict] = []
        # The lead's moves refused for their words this tick: (card, why), for `refused_notice`.
        self.unstick_refused: list[tuple] = []
        self.unstick_queue: list[dict] = []
        # Pull requests labelled stuck, by their issue (handle_pull): {(repo, issue): pr}.
        self.stuck_pulls: dict = {}
        # Blocked tickets the lead moves on, by why (handle_issue, parked_turn):
        # `blocked` (the agent could not do it as asked, or its question ended
        # unanswered) or `declined` (VECTOR declined what it asked).
        self.unstick_hints: dict = {}
        self.text_asked: dict = {}           # {(repo, issue): why}: an answer asks for another text first (planner `text_first`)
        # Tickets the pre-flight holds for a gated engine path or an existing test (handle_issue,
        # planner `preflight_hold`): {(repo, issue): {path, why, epoch}}. VECTOR opens it or re-scopes.
        self.needs_file_holds: dict = {}
        # Tickets the pre-flight holds as not passable as written (planner `preflight_cannot`, 2026-12-09):
        # {(repo, issue): {why, epoch}}. VECTOR narrows or closes them; never a writer.
        self.cannot_pass_holds: dict = {}
        # Tickets VECTOR reads again (`read_again`): {(repo, issue): [each place that differs, before and now]}.
        self.rereads: dict = {}
        self.close_asked: set = set()        # tickets VECTOR answered "close" about (`close_answered`)
        # Tickets started again this tick after a stop that was the engine's own fault (`free_own_stops`): no other move on them.
        self.freed: set = set()
        self._unstick_cards: dict | None = None
        self._unstick_unread: list = []        # the stopped tickets this tick's reads did not reach
        self.unstick_later: set[str] = set()   # those not offered this tick whose turn comes by itself: held since their last restart, or a read failed
        self.unstick_held: dict[str, dict] = {}   # {card: {until, restarts} or {question}}: a stop the lead is not offered now, for its card's words
        self.parked_open: set[tuple] = set()   # blocked tickets whose run waits on an open question, and the store did not say whose (planner `parked_turn`)
        self.owner_asked: dict[tuple, str] = {}   # and those whose open question only the owner answers: {(repo, number): Q-n}
        self._unstick_reads = 0
        self._ladder_reads = 0
        self._narrow_checks = 0

    @property
    def unstick_policy(self):
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        return getattr(policy, "unstick", None) if policy is not None else None

    def unstick_ok(self) -> list[dict]:
        """The Unstick lines that count (the run check every ledger line is held to).
        Worked out once for the lines the tick read (`unstick_lines` is set once,
        by load_ledgers): it is asked for each ticket, about 22 places a tick."""
        lines = self.unstick_lines
        kept = self.__dict__.get("_unstick_ok")
        if kept is None or kept[0] is not lines or kept[1] != len(lines):
            kept = (lines, len(lines), [line for line in lines if self.lead_line_ok(line)])
            self._unstick_ok = kept
        return list(kept[2])

    def unstick_start(self, repo: str, number: int) -> dict | None:
        """The newest Unstick line that started this issue again (a restart
        move on the issue itself): what makes the bot's start label count
        (planner `label_counts`), as a Choices line does."""
        found = [line for line in self.unstick_ok() if line["repo"] == repo and line["issue"] == number and line["move"] in unstick.RESTARTS
                 and line["where"] == "issue"]
        return found[-1] if found else None

    def issue_now(self, repo: str, number: int) -> dict:
        """The ticket as GitHub has it now, never from memory (the incremental Plan's, or this tick's own reads): for
        a check that acts on its text, so an edit since the tick's list counts."""
        fresh = getattr(self.gh, "fresh_issue", None)
        return fresh(self.org, repo, number) if callable(fresh) else self.gh.issue(self.org, repo, number)

    def rescope_restart(self, repo: str, number: int, labeled_at, error) -> bool:
        """A ticket whose start label is older than the lead's newest move
        that changes its acceptance (effectivescope.StaleAttempt): the move
        was decided and written down, but the attempt it would bind to
        started before it (2026-12-08, a tenant's ticket held in
        Waiting as "the lead decision is newer than this attempt's start
        label" with nothing to move it). The attempt is stale, not the
        decision: the bot takes the start label off and puts it back, which
        counts because that move's Unstick line is the newest restart of
        this issue (`unstick_start`), so the next attempt starts on the
        decided scope. Only when that restart line is the decision itself or
        newer, and the label is older than it; never on a pull request
        (a narrowing there reviews the existing head). True: planned, or
        held with what a fresh start would still be held on."""
        line = self.unstick_start(repo, number)
        at = getattr(error, "at", None)
        if line is None or at is None or line["at"] < at or labeled_at >= at:
            return False
        # Only a restart that would be given a scope: the ticket's task now,
        # at a start label of now. One that would still hold (a later ruling
        # to reconcile, a narrowing with no task snapshot or no acceptance)
        # waits with that reason instead, and nothing is relabelled.
        try:
            # The ticket's text from GitHub now, never memory: the restart relabels on it.
            issue = self.issue_now(repo, number)
            fingerprint = tasks.read(self.gh, self.cfg, repo, issue, self.now, self.tracker_vouch(repo, number)).fingerprint
            effectivescope.resolve(self.scope_reads, self.cfg, {"repo": repo, "issue": number, "epoch": markers.epoch_of(self.now),
                                                                "task_hash": fingerprint})
        except (effectivescope.ScopeError, GitHubError) as held:
            self.hold_scope(repo, number, held, labeled_at)
            return True
        self.act("rescope_restart", f"VECTOR's {line['move']} on {repo}#{number} came after this attempt's start label; it starts again on it",
                 repo=repo, number=number, issue=number, move=line["move"], decided=markers.iso(line["at"]),
                 comment=(f"VECTOR's {unstick.MOVE_WORDS.get(line['move'], line['move'])} of {markers.iso(line['at'])} came after this "
                          "attempt's start label, so the attempt could not use it. The work starts again on it now (the start label off "
                          "and on, by the system)."))
        self.wait(repo, number, "queued", f"starts again on VECTOR's {line['move']} of {markers.iso(line['at'])}, which came after its start label")
        return True

    def unstick_pr_restart(self, repo: str, number: int):
        """When the lead last started this ticket's pull request again (a
        restart move on the pull request), or None: its starts count from
        then (planner `fix_or_stuck`)."""
        found = [line["at"] for line in self.unstick_ok() if line["repo"] == repo and line["issue"] == number and line["move"] in unstick.RESTARTS
                 and line["where"] == "pr" and line["at"] is not None]
        return found[-1] if found else None

    def unstick_scope(self, repo: str, number: int) -> dict:
        """The latest trusted issue decision about the ticket's scope: every
        move but `open`, which opens a file, and `look`, which reads the lab:
        both leave the scope as it was (effectivescope.KEEPS_ACCEPTANCE)."""
        found = [line for line in self.unstick_ok() if line["repo"] == repo and line["issue"] == number and line["where"] == "issue" and line["move"] not in ("open", "look")]
        return found[-1] if found else {}

    def unstick_rescoped(self, repo: str, number: int) -> str:
        """The latest trusted issue decision's narrower acceptance ('' when
        the latest one narrowed nothing).
        Its previous stop class does not change that scope. This only avoids
        holding on the old text; it grants no file and the checks still judge it.
        A `look` after it leaves it as it is (`unstick_scope`)."""
        last = self.unstick_scope(repo, number)
        return str(last["done_when"] or "") if last.get("move") == "narrow" else ""

    def unstick_asked(self, repo: str, number: int) -> set:
        """The files VECTOR was asked about for this ticket and answered by
        narrowing it: never asked about again. One it opened, by itself or
        with the narrowing, is open by its grant, and asked about again when
        that ends."""
        return {line["asked"] for line in self.unstick_ok() if line.get("asked") and line["move"] == "narrow" and line["asked"] not in line["files"]
                and (line["repo"], line["issue"], line["where"]) == (repo, number, "issue")}

    def unstick_reset_at(self, repo: str, number: int):
        """When the lead's one reset of this ticket's review count was made,
        or None (agentlib/reviewcap.py counts reviews after it)."""
        found = [line["at"] for line in self.unstick_ok() if line["repo"] == repo and line["issue"] == number and line["reset"]]
        # The newest: each rung of the hand-off ladder starts the count again (agentlib/ladder.py).
        return found[-1] if found else None

    def unread_ruled_at(self, repo: str, number: int):
        """When VECTOR last sent a change no reviewer could judge back for its review, or None."""
        return max((line["at"] for line in self.unstick_ok() if (line["repo"], line["issue"], line["class"]) == (repo, number, "unreviewed")
                    and line["move"] in unstick.RESTARTS and line["at"]), default=None)

    # ------------------------------------------------------------ the cards

    def stop_words(self, repo: str, number: int) -> str:
        """The newest "Needs a person" comment the bot wrote on this issue or
        pull request: the tick's own words for why it stopped ('' if none),
        or a run's own reason for ending with nothing. Until 2026-12-24 the
        reason of a run that committed nothing was not read here, so VECTOR
        was asked with an empty stop, and ruled "the ticket is clear, start
        the work" on nine tickets in a day (five ended the same way again).
        Until 2026-12-25 nor was a hand-over to another repository, and it
        narrowed such tickets with "no stated reason and no findings", back
        into the repository they do not belong in. Why code did not move it is said
        with it (`not_moved`). Until 2026-12-26 nor was the record of a run
        that labelled it stuck with no pull request and no reason of its own
        (`run_stop`): only that record's reason is returned."""
        comments = self.gh.comments(self.org, repo, number)
        stuck = self.cfg.label("stuck")
        bot = sorted((c for c in comments if _login(c) == self.cfg.bot_login), key=lambda c: str(c.get("created_at") or ""))
        mine = [c for c in bot if "Needs a person" in str(c.get("body") or "") or run_stop(c.get("body"), stuck)
                or str(c.get("body") or "").startswith(RUN_SAID) or str(c.get("body") or "").startswith((unstick.ESCALATED_WORDS, unstick.UNREVIEWED_WORDS))]
        body = str(mine[-1].get("body") or "") if mine else ""
        if run_stop(body, stuck):
            # A run record that labelled it stuck. Its run's agent may have said why just before it (work.py posts that note,
            # then the record): that note speaks for the run. Only back to the run before, whatever that one ended with.
            reason = run_stop(body, stuck)
            for c in reversed(bot[:bot.index(mine[-1])]):
                said = str(c.get("body") or "")
                if RUN_RECORD.match(said):
                    break
                if said.startswith(RUN_SAID):
                    reason = said
                    break
            if not reason.startswith(otherrepo.HEADING):
                return reason
            body, mine = reason, [c]
        if not body.startswith(otherrepo.HEADING):
            return body
        moved = f"{otherrepo.HEADING[:-1]}.{self.not_moved(repo, number, str(mine[-1].get('created_at') or ''))}"
        return unstick.with_reason(moved, body[len(otherrepo.HEADING):])

    def not_moved(self, repo: str, number: int, since: str) -> str:
        """Why the tick did not move work its run handed over, from its line in the Split ledger after that comment (a tick's length before
        it aside: the run records first and comments then), or ''. In general words where the ticket is public."""
        found = [l for l in getattr(self, "split_lines", []) or [] if (l["repo"], l["issue"], l["kind"], l["outcome"]) == (repo, number, otherrepo.KIND, "person")
                 and self.lead_line_ok(l) and since and l["at"] >= markers.parse_time(since) - timedelta(minutes=1)]
        if not found:
            return ""
        public = next((policies.repo_public(r) for r in self.included if r["name"] == repo), True)
        return f" Code did not move it: {otherrepo.why_kept(found[-1]['rule'], found[-1]['block']['reason'], public)}."

    def moved_after_stop(self, repo: str, number: int, card_lines: list, heading: str = envfit.STOP_HEADING) -> bool:
        """Did the lead start this ticket again after its run's last own
        reason (`heading`)? Then that stop is over: what stopped
        it now is something else."""
        said = max((str(c.get("created_at") or "") for c in self.gh.comments(self.org, repo, number)
                    if _login(c) == self.cfg.bot_login and str(c.get("body") or "").startswith(heading)), default="")
        return bool(said) and any(l["move"] in unstick.RESTARTS and l.get("at") and l["at"] > markers.parse_time(said) for l in card_lines)

    def handed_back(self, wanted=None) -> dict:
        """{(repo, number): why it stopped} of tickets the engine took off
        the ghosts' queue (`agent-builder`) that nobody has: no run, no
        start, and a hand-off item that stands open in the tracker in no
        lane (a lane has its own way on) and not promoted (then its own
        ticket does the work).
        On 2026-12-24 eleven stood so, the oldest since the 17th. Most waited for a file
        no ghost could write then and VECTOR may open now; the others had
        used their attempts up. The lead is offered them as any stopped work
        (class `aged`), HANDED_READS a tick in a turning order, or a
        request's own (`wanted`). Never one whose file only a person opens
        (its tracker item says so), and none whose label no word of the
        engine explains: a person put it on. A started one that needs a file
        is held for it and VECTOR is asked to open it, as every ticket."""
        if self.unstick_policy is None:
            return {}
        builder, others = self.cfg.label("builder"), {self.cfg.label(key) for key in ("ready", "working", "stuck", "blocked")}
        items = {row["key"]: row
                 for project in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(project, dict)
                 for row in project.get("backlog") or [] if isinstance(row, dict) and isinstance(row.get("key"), str)}
        found = []
        for name in sorted(self.open_issues):
            for number, item in sorted(self.open_issues[name].items()):
                labels = _labels(item)
                if (builder not in labels or labels & others or (name, number) in self.stuck_pulls or (name, number) in self.active_work
                        or self.cfg.is_trial(name) or (wanted is not None and f"{name}#{number}" not in wanted)):
                    continue
                row = items.get(self.builder_item(name, number)) or {}
                if (row.get("state") or {}).get("group") in ("backlog", "unstarted") and not {"for:lead", "for:coordinator", "needs-owner", "queued"} & {
                        str(label).casefold() for label in row.get("labels") or []}:
                    found.append((name, number))
        found = self.in_turn(found)
        read, out = self.__dict__.setdefault("_handed_words", {}), {}
        for key in found:
            if key not in read:
                if wanted is None and len(read) >= HANDED_READS:
                    continue
                try:
                    read[key] = unstick.handed_words([str(c.get("body") or "") for c in self.gh.comments(self.org, *key) if _login(c) == self.cfg.bot_login])
                except GitHubError as error:
                    self.warnings.append(f"{key[0]}#{key[1]}: why it is off the queue could not be read ({error.status}); a later tick looks again")
                    continue
            path, words = read[key]
            paths = {path, *(p["path"] for entry in self.ready_patches_of(*key) for p in entry["patches"])} - {""}
            if words and not self.patch_sides(key[0], sorted(paths), self.patch_engine(*key))[0]:
                out[key] = words + (" VECTOR may open that file for a ticket now: started again, it is held for the file first and asked for it." if paths else "")
        return out

    def in_turn(self, keys) -> list:
        """(repo, number)s in another order every ten minutes, so where a tick reads only so many each gets its turn."""
        turn = int(self.now.timestamp()) // 600
        return sorted(keys, key=lambda key: hashlib.sha256(f"{turn}|{key[0]}#{key[1]}".encode()).hexdigest())

    def refiled(self, repo: str, item: dict) -> bool:
        """Is this ticket one a drop filed again? Its text says so, or its
        title is one a drop filed (the Unstick ledger)."""
        if unstick.REFILED_RE.search(str(item.get("body") or "")):
            return True
        title = " ".join(str(item.get("title") or "").split()).casefold()
        return bool(title) and any(line["move"] == "drop" and line["refile"] and line["title"].casefold() == title for line in self.unstick_ok())

    def unstick_cards(self, wanted=None, ladder_first: bool = False) -> dict:
        """{card: facts} for the stopped tickets the lead may move. `wanted`:
        only these cards are read (a request's), else as many as MAX_READS
        allows, those not offered for longest first. `ladder_first`: the
        hand-off ladder's own read (`ladder_pass`): only tickets labelled
        stuck, the lowest rung first, within LADDER_READS of its own (2 Dec
        2026: the first tick after the ladder read only 8 stopped tickets, all
        never offered before, and none of the 25 stuck ones climbed)."""
        if self._unstick_cards is not None and wanted is None and not ladder_first:
            return self._unstick_cards
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        if policy is None or policy.triage is None:
            return {}
        stuck, blocked = self.cfg.label("stuck"), self.cfg.label("blocked")
        offered = {}
        for line in self.unstick_ok():
            offered[line["card"]] = line["at"]
        found = []
        unowned = self.unowned_waits()
        handed = {} if ladder_first else self.handed_back(wanted)
        # Closed by the system, opened again, and not ready before (agentlib/reopened.py): back here, where it stood.
        back = {} if ladder_first else {key: entry for key, entry in self.reopened_tickets().items() if not entry["ready"]}
        # Waits that stood in the owner's "Needs you" with no founder's decision in them: VECTOR's.
        waits = {}
        for wait in getattr(self, "waiting", None) or []:
            if isinstance(wait, dict) and unstick.wait_class(wait.get("kind"), wait.get("why")):
                waits[(wait.get("repo"), wait.get("number"))] = (unstick.wait_class(wait.get("kind"), wait.get("why")), str(wait.get("why") or ""))
        for repo in sorted(self.open_issues):
            for number, item in sorted(self.open_issues[repo].items()):
                if (repo, number) in self.freed:
                    continue
                if (repo, number) in self.owner_asked:
                    self.unstick_held[f"{repo}#{number}"] = {"owner": self.owner_asked[(repo, number)]}
                    continue
                pr = self.stuck_pulls.get((repo, number), 0)
                labels = _labels(item)
                if mergequeue.LAB_LABEL in labels and not pr:
                    # Its approved change waits in the lab: the lane moves it, and dropping or narrowing it throws
                    # finished work away (2026-12-17: eight were dropped as `aged` overnight, each with an approval).
                    continue
                hint = self.unstick_hints.get((repo, number)) if blocked in labels else None
                if (repo, number) in self.needs_file_holds:
                    hint = "needs_file"
                elif (repo, number) in self.cannot_pass_holds:
                    hint = "cannot_pass"
                elif (repo, number) in waits:
                    hint = waits[(repo, number)][0]
                elif (repo, number) in self.close_asked:
                    hint = "declined"          # VECTOR's own answer was to close it (`close_answered`)
                if ((repo, number) in handed or (repo, number) in back) and not hint:
                    hint = "aged"
                if not hint and stuck not in labels and not pr and (repo, number) in unowned and self.aged(item):
                    # A card that waits on nobody: VECTOR is its owner, as for a stop with no mover.
                    hint = "aged"
                card = f"{repo}#{number}"
                if wanted is not None and card not in wanted:
                    continue
                # Parked on its waits-on lines: not a stop, unless the only ones that do
                # not hold are words no one in the system owns, unchanged for `age_hours`
                # (docs/lead.md, "Moving stopped work on"), and not lifted. Lines that all
                # hold park nothing: the ticket is the stop it is. Until 2026-12-15 such a
                # ticket was skipped here while the planner showed it stuck, so no one ever
                # moved it (brodec#536, #598, #746 and #823, stuck since 3 to 12 Dec).
                unmet = self.parked_on(item.get("body"), repo, number) if groom_mod.waits_on(str(item.get("body") or "")) else []
                if unmet:
                    if any(w["kind"] not in unstick.FREE_WAITS for w in unmet) or not self.aged(item):
                        continue
                    hint = "free_wait"
                elif stuck not in labels and not pr and not hint:
                    continue
                if ladder_first and (hint or (stuck not in labels and not pr)):
                    continue
                kind = self.keep_kind(repo, number)
                if triage.stuck_lane(policy, kind, item.get("title") or "", repo)[0] == triage.OWNER:
                    continue                     # the owner's kind of decision: his card, as before
                found.append((offered.get(card) is not None, card, repo, number, item, pr, kind, hint))
        # MOVED_PLACES of those moved before, then the never moved, then the rest, in an order that turns every ten minutes (decided 2026-12-02: in name
        # order the same four cards were offered every tick while VECTOR had not moved them, and the rest
        # never reached it). The lead reads each card once a window, so a turning order reaches them all.
        turn = int(self.now.timestamp()) // 600
        if ladder_first:
            # The lowest rung first: what code moves on (rungs 1 and 2, then a builder) before what waits for VECTOR.
            rungs = {f[1]: ladder.rung_of(ladder.rung_lines(self.unstick_ok(), f[2], f[3])) for f in found}
            # One whose writer has no third try waits for VECTOR from its first stop (`ladder.next_rung`), so it is read with those: an order alone, by
            # the ledger's lines as they stand.
            noes = collections.Counter((e.repo, e.issue) for e in getattr(self, "review_lines", None) or () if e.verdict == "request_changes" and e.writer in ladder.NO_THIRD_TRY and e.error not in markers.PRE_GATE_ERRORS)
            rungs = {f[1]: rungs[f[1]] or (3 if noes[(f[2], f[3])] >= self.cfg.limit("max_review_rounds") else 0) for f in found}
            found.sort(key=lambda f: (rungs[f[1]], hashlib.sha256(f"{turn}|{f[1]}".encode()).hexdigest()))
        else:
            # What VECTOR asked for first (agentlib/vectorasks.py), then as before.
            asked = list(self.asked_cards())
            found.sort(key=lambda f: (asked.index(f[1]) if f[1] in asked else len(asked), f[0], hashlib.sha256(f"{turn}|{f[1]}".encode()).hexdigest()))
            again = [f for f in found if f[0] and f[1] not in asked][:MOVED_PLACES]
            first = [f for f in found if f[1] in asked]
            found = first + again + [f for f in found if f not in first and f not in again]
            if wanted is None:
                self._unstick_unread = found[max(0, MAX_READS - self._unstick_reads):]
        out = {}
        for _seen, card, repo, number, item, pr, kind, hint in found:
            if ladder_first:
                if self._ladder_reads >= LADDER_READS:
                    break
                self._ladder_reads += 1
            else:
                if self._unstick_reads >= MAX_READS:
                    break
                self._unstick_reads += 1
            held = self.needs_file_holds.get((repo, number)) if hint == "needs_file" else None
            cannot = self.cannot_pass_holds.get((repo, number)) if hint == "cannot_pass" else None
            waited = waits.get((repo, number)) if hint and hint == (waits.get((repo, number)) or ("",))[0] else None
            try:
                # What the hold was read from: the ticket's own text, or the lead's narrower "Done when", which its text does not show.
                narrowed = f"You narrowed this ticket to: \"{held['narrowed']}\". " if held and held.get("narrowed") else ""
                words = (f"{narrowed}{'Held' if held.get('patch') else 'Held before a start'}: a ghost needs {held['path']} opened ({held['why']})."
                         + (f" {held['patch']}" if held.get("patch") else "") if held
                         else (cannot.get("words") or f"Held before a start: it cannot pass as written ({cannot['why']}).") if cannot
                         else f"Waiting: {waited[1]}." if waited
                         else handed[(repo, number)] if hint == "aged" and (repo, number) in handed
                         else self.stop_words(repo, pr or number))
            except GitHubError as error:
                self.warnings.append(f"{card}: its stop could not be read ({error.status}); the lead is offered it later")
                self.unstick_later.add(card)
                continue
            mine = [l for l in self.unstick_ok() if l["card"] == card]
            again = back.get((repo, number)) if hint in ("aged", "free_wait") else None
            untried = self.untried(repo, number, mine) if again else []
            # What no run has tried is no answer to the last one's reason, and no restart it has had.
            mine = [l for l in mine if l not in untried]
            if again and hint == "aged" and words.startswith(unstick.BLOCKED_WORDS):
                hint = "blocked"
            # A run read this ticket whole and ended with nothing, and said why. Its words are an agent's: never read for a class.
            # Not where its machine stopped it (`lane_hold` has those), nor one the ticket was started again after.
            wrote = words.startswith(envfit.STOP_HEADING)
            ended = wrote and hint in (None, "aged") and envfit.stop_need(words) is None and not self.moved_after_stop(repo, pr or number, mine)
            unanswered = ended or (hint == "blocked" and words.startswith(unstick.BLOCKED_WORDS) and not self.moved_after_stop(repo, pr or number, mine, unstick.BLOCKED_WORDS))
            handed_on = words.startswith(otherrepo.HEADING[:-1])       # nor these, a hand-over's
            # An approved commit whose check stays red (planner `found_right`): VECTOR's at once, no more tries by the ladder.
            red = words.startswith(approvedhead.HEADING)
            klass = "blocked" if ended or (red and hint in (None, "aged")) else hint or ("" if wrote or handed_on else unstick.classify(words))
            if not klass and words.startswith(RUN_ENDED):
                # Its run's own record is the stop (`run_stop`): VECTOR moves it at once, not after `age_hours` as `aged`.
                klass = "no_pr"
            reason = ""
            if ended:
                words, reason = unstick.ENDED_NOTE, words[len(envfit.STOP_HEADING):]
            # An answer asks for another text first (planner `text_first`): said before the stop's own words.
            first = self.text_asked.get((repo, number), "") if hint == "declined" else ""
            first = reopened.back_words(again["who"], untried[-1] if untried else None) if again else first
            words = f"{first} {words}".strip() if first else words
            unread = STOP_UNREAD if not pr and hint in (None, "blocked") and self.stop_unread(repo, number) else ""
            if ended and unread and any(b["openable"] for b in preflight.stopped_on(reason, repo, self.control, lambda path: True, self.cfg.org_pr_rule)):
                self.unstick_later.add(card)         # it asks for a file, and the read that offers `open` failed: next tick, with it
                continue
            if not klass and self.aged(item):
                # A stop the lead has no class for (a person's own stuck label, no checks
                # ever ran, an edit after the hand-over), with no mover and no change for
                # `age_hours`: the lead gives it one (decided 2026-12-02).
                klass = "aged"
            if not klass:
                continue
            if klass == "too_large" and self.split_policy() is not None and not any(
                    l["repo"] == repo and l["issue"] == number and l["key"].startswith("large/") and l["outcome"] == "person" and self.lead_line_ok(l) and not self.cut_again(l)
                    for l in getattr(self, "split_lines", [])):
                continue                     # the size check cuts it first (sizeplan `large_gate`); the lead only when it could not
            restarts = len([l for l in mine if unstick.counts_as_restart(l)])
            other = "claude" if self.written_by(repo, number) == "gpt" else "gpt"
            # Never on a ticket that opens a gated path: its change needs two families that did not write it.
            free = (other == "claude" or not self.gpt_ready()) and not self.one_family(repo, number)
            whole = " ".join(str(item.get("body") or "").split())
            # VECTOR answers a question about the ticket from the ticket: as much of it as for a file it opens (2026-12-26).
            asked_of = " ".join(sizecheck.shown(item.get("body"), OPEN_TEXT)[0].split()) if klass == "cannot_pass" else whole[:OPEN_TEXT if held else TEXT]
            closed = ""
            if held:
                # VECTOR opens a file for a text it has read whole, and never one a person took back.
                try:
                    closed = ("a person took the file back" if controlpaths.person_closed(held["path"], tasks.taken_back(self.gh, self.cfg, repo, item))
                              else "its text is longer than VECTOR is shown" if len(whole) > OPEN_TEXT or len(str(item.get("title") or "")) > 200 else "")
                except GitHubError as error:
                    self.warnings.append(f"{card}: could not read whether a person took {held['path']} back ({error.status}); the lead is offered it later")
                    self.unstick_later.add(card)
                    continue
            out[card] = {"card": card, "repo": repo, "issue": number, "pr": pr, "where": "pr" if pr else "issue", "class": klass, "kind": kind,
                         "title": str(item.get("title") or "")[:200], "text": asked_of,
                         "stop": prompts.one_line(words.split("Needs a person", 1)[0], 600 - 80) + (f" VECTOR cannot open it: {closed}." if closed else unread), "labels": sorted(l for l in _labels(item) if isinstance(l, str)),
                         "kept": "", "restarted": restarts > 0, "refiled": self.refiled(repo, item),
                         "writer": self.written_by(repo, number), "other_writer": other, "path": held["path"] if held else "",
                         "stands": self.finding_stands(card, item.get("title"), item.get("body"), most=stillfound.CARD_READS),
                         "text_hash": markers.task_hash(item.get("title"), item.get("body")),
                         "epoch": held["epoch"] if held else cannot["epoch"] if cannot else "",
                         "moves": (tuple(m for m in unstick.allowed(restarts, free, klass) if m != "open") if closed or (held and held.get("taken"))   # a person took the file back: not VECTOR's to open again
                                   else ("narrow", "drop") if klass in ladder.CLASSES and self.ladder_on()
                                   # The hand-off ladder's rung 3 (agentlib/ladder.py): VECTOR narrows, splits or re-scopes.
                                   else unstick.allowed(restarts, free, klass))}
            if (repo, number) in self.parked_open:
                # Its question may be the owner's alone (an older store does not say): narrowed at most, never closed or ruled on over it.
                out[card]["moves"] = ("narrow",)
            if "drop" in out[card]["moves"]:
                # Never closed, whatever the reason: the owner's own ask, and finished work (stillfound.py `never_dropped`).
                out[card]["kept"] = self.never_dropped(repo, number, item, reads=stillfound.CARD_READS if wanted is None else 0)
            if held and "open" in out[card]["moves"] and out[card]["where"] == "issue":
                tests = self.tests_of(repo, number, item, held, f"{item.get('title') or ''}\n{item.get('body') or ''}\n{words}")
                if tests:
                    out[card]["tests"] = tests
                listed = self.outputs_of(repo, number, item, held)
                if listed:
                    # Its kept patch's recorded outputs, one opening: what changes in each, and which list with which changes that is.
                    out[card].update({"outputs": outputs.card(listed), unstick.OPEN_LIST: outputs.digest(listed)})
            if "narrow" in out[card]["moves"] and out[card]["where"] == "issue":
                files = self.may_open(repo, number, item, whole, held)
                if files:
                    # A file is opened for a text VECTOR read whole.
                    out[card].update(files=files[:FILES_SHOWN], files_left=files[FILES_SHOWN:], text=whole)
            only = out[card]["moves"] == ("drop",)
            if "drop" in out[card]["moves"] and (out[card]["kept"] or out[card]["stands"] or only):
                # It goes on whatever came before: as it is or narrower, and what is still found narrower or as another ticket. A
                # move past the lead's own limit on restarts waits first (`unstick.restart_wait`). With a drop as the one
                # move, two families agree on it whatever they think (2026-12-23: 9 of 26 ended so, five of them wrongly).
                offered_now = out[card]["moves"]
                if out[card]["kept"]:
                    why = f" It is never dropped: {out[card]['kept']}."
                    moves = tuple(m for m in offered_now if m != "drop") or ("rule", "narrow")
                elif klass == "unreviewed" and only:
                    # 2026-12-24: ten pull requests nobody had read could only be narrowed or dropped.
                    why = " No reviewer has read it, so nothing is known against the work: a ruling starts its review again."
                    moves = ("rule", "narrow", "drop")
                elif not out[card]["stands"]:
                    why = f" It was started again {'once' if restarts == 1 else f'{restarts} times'} and stopped again: narrow it to a part that can be done, or drop it if there is none."
                    moves = ("narrow", "drop")
                else:
                    why = " What it was filed for is still found today, so it is not closed with nothing in its place: narrow it to the fix."
                    moves = ("narrow",) + tuple(m for m in offered_now if m != "narrow")
                if moves[0] not in offered_now and restarts:
                    last = max((l["at"] for l in mine if unstick.counts_as_restart(l) and l.get("at")), default=None)
                    wait = unstick.restart_wait(restarts, unanswered)
                    if last is not None and self.now - last < wait:
                        self.unstick_later.add(card)
                        self.unstick_held[card] = {"until": markers.iso(last + wait), "restarts": restarts}
                        del out[card]
                        continue
                out[card]["moves"] = moves
                out[card]["stop"] = prompts.one_line(out[card]["stop"], 600 - len(why)) + why
            if ended or first:
                # The same ticket ends the same: VECTOR's way on is to change it.
                out[card]["moves"] = tuple(m for m in out[card]["moves"] if m != "rule")
            # Not where the week's starts are used (agentlib/backoff.py): the run it asks for would be held at once.
            if self.unstick_policy is not None and self.unstick_policy.look and backoff.spent(
                    self.run_lines or [], repo, number, self.now, lambda ep, r=repo, n=number: self.item(r, n, ep).starts)[0] < backoff.limit(self.cap):
                # From the moves' marks, not the lines that count: an edited line, or one whose run is gone, was a move all the same.
                made = [*mine, *(m for m in getattr(self, "unstick_marks", []) if m["card"] == card)]
                # Checked again for a move; the offer to the lead asks it of the cards it shows (`unstick_offer`).
                no_look = self.narrowed(repo, number) or (wanted is not None and self.look_held(out[card], self.reviews_used(repo, number)))
                out[card]["moves"] = out[card]["moves"] if no_look else unstick.with_look(out[card]["moves"], klass, made, any(m["move"] == "open" for m in made) or any(
                    g["repo"] == repo and g["issue"] == number for g in getattr(self, "grant_lines", [])))
            out[card].update(task_card=card, task_at=markers.iso(self.now),
                             task_hash=tasks.read(self.gh, self.cfg, repo, item, self.now, self.tracker_vouch(repo, number)).fingerprint)
            # Checked again for a move where `rule` is one only while the narrow is held: else it is offered here and refused there.
            if (wanted is None or ended or first or hint == "blocked") and not ladder_first and "narrow" in out[card]["moves"]:
                # A narrow on a ticket with an open pull request is a review of that exact head, which needs its
                # authenticated anchor (docs/lead.md, "Reviewing an existing head after narrowing"). Without one the
                # tick holds every narrow (`unstick_move`), so it is not offered, and the stop says why
                # (2026-12-21: three tickets were each offered it hourly and held each time).
                try:
                    # The branch's pull requests as the planner reads them (state "all": one batched query a repository,
                    # agentlib/batchreads.py); a ticket with none open costs nothing more.
                    open_pulls = [p for p in self.gh.pulls_for_branch(self.org, repo, markers.branch_for(number), state="all")
                                  if p.get("state") == "open"]
                    if open_pulls and self._narrow_checks < NARROW_CHECKS:
                        self._narrow_checks += 1
                        found = self.same_head_anchor(repo, number, out[card]["task_hash"], open_pulls)
                        over = self.no_review_left(repo, number, found[0], klass) if found is not None else ""
                        if over:
                            why = f" {unstick.closed_words(found[0].pr, over)}: a narrow now closes it, and a writer starts afresh."
                            out[card]["stop"] = prompts.one_line(out[card]["stop"], 600 - len(why) - 1) + why
                    elif open_pulls:
                        self.warnings.append(f"{card}: whether a narrow could go ahead was not checked ({NARROW_CHECKS} a tick); it is offered")
                except effectivescope.ScopeError as held:
                    moves = tuple(m for m in out[card]["moves"] if m != "narrow")
                    # Its text cannot be changed now: a ruling, or nothing would move it. Until 26 December 2026 a blocked ticket was
                    # left out here without a word, for ever. Not one whose question is still open: that may be the owner's alone.
                    asks = (repo, number) in self.parked_open
                    if ended or first or (hint == "blocked" and not asks):
                        moves = ("rule",) + tuple(m for m in moves if m != "rule")
                    if not moves or moves == ("drop",):      # a drop is never the one move on offer
                        if asks:
                            self.unstick_held[card] = {"question": True}
                        del out[card]
                        continue
                    why = prompts.one_line(f"A narrow is not offered: {held}.", 200)
                    out[card]["moves"] = moves
                    out[card]["stop"] = prompts.one_line(out[card]["stop"], 600 - len(why) - 1) + " " + why
                except GitHubError as error:
                    self.warnings.append(f"{card}: its pull requests could not be read ({error.status}); the lead is offered it later")
                    self.unstick_later.add(card)
                    del out[card]
                    continue
                if klass != "free_wait" and {"rule", "narrow"} <= set(out[card]["moves"]) and any(
                        l["repo"] == repo and l["issue"] == number and l["move"] == "narrow" for l in self.unstick_ok()):
                    # A ruling after a narrowing holds the ticket's scope (effectivescope.resolve) until VECTOR narrows it again: of 19
                    # such rulings from 19 to 26 December 2026, 16 took that second round, one to eleven hours later.
                    why = " It has a narrowed \"Done when\", which a ruling would put on hold: say your answer in a narrow, with the same \"Done when\" if that stands."
                    out[card]["moves"] = tuple(m for m in out[card]["moves"] if m != "rule")
                    out[card]["stop"] = prompts.one_line(out[card]["stop"], 600 - len(why)) + why
            if out[card].get("files_left") and "narrow" in out[card]["moves"]:
                why = f" Closed files it may need that are not listed here, so no narrow opens them: {len(out[card]['files_left'])}, the first {out[card]['files_left'][0]}."
                out[card]["stop"] = prompts.one_line(out[card]["stop"], 600 - len(why) - 1) + why
            if ended:
                out[card]["stop"] = unstick.with_reason(out[card]["stop"], reason)
        if wanted is None and not ladder_first:
            self._unstick_cards = out
        return out

    def may_open(self, repo: str, number: int, item: dict, whole: str, held: dict | None) -> list[str]:
        """The closed files a narrow of this ticket may open with it: those
        VECTOR opened for it before (its narrowing ends that), those its last
        stop or this hold names, and those its own text names. Each one there
        on the default branch, closed to a run, VECTOR's to open with a narrowing
        (grants.narrow_opens), and not taken back by a person. [] for a text longer than VECTOR reads whole."""
        if len(whole) > OPEN_TEXT or len(str(item.get("title") or "")) > 200:
            return []
        before = [g["path"] for g in getattr(self, "grant_lines", []) if g["repo"] == repo and g["issue"] == number and g["by"] == "lead"]
        found = [held["path"]] if held else []
        try:
            found += before + [b["path"] for b in self.stop_files(repo, number)]
            self.on_default(repo, ".")
            found += [b["path"] for b in preflight.named(str(item.get("body") or ""), repo, self.control, lambda path: bool(self.on_default(repo, path)),
                                                         tree=self.__dict__.get("_groom_trees", {}).get(repo) or (), org_rule=self.cfg.org_pr_rule)]
            found = [path for path in dict.fromkeys(found) if not grants_mod.narrow_opens(path, repo, self.control)
                     and preflight.guarded(path, repo, self.control, self.cfg.org_pr_rule)[0] and self.on_default(repo, path)]
            taken = tasks.taken_back(self.gh, self.cfg, repo, item) if found else set()
            return [path for path in found if not controlpaths.person_closed(path, taken)]
        except GitHubError:
            return []                       # the narrow goes without; a file it needs is asked for by itself, as before

    def tests_of(self, repo: str, number: int, item: dict, held: dict, said: str) -> list[dict]:
        """The existing tests of the file this ticket is held for that are shut
        to its next run too, [{path, why}], at most TESTS_SHOWN: VECTOR may
        open the ones the change needs in the same answer. Named after the
        file, or import it; those the ticket names (`said`) first. The control
        repository's alone, read from this checkout. Never one that only the
        owner decides on (owners-tests.yml, or a file a person lands), nor one a
        person took back; none where the ticket has no room for another file.
        From 22 to 26 December 2026, 18 of 34 second openings were for such a test."""
        path, listed = held["path"], self.cfg.owner_tests.get(repo.lower())
        stem = re.fullmatch(r"(?:[^/]+/)*([A-Za-z_][A-Za-z0-9_]*)\.py", path)
        opened = {g["path"] for g in getattr(self, "grant_lines", []) if g["repo"] == repo and g["issue"] == number and g["epoch"] == held["epoch"] and g["by"] == "lead"}
        if (repo.lower() != self.control.lower() or listed is None or stem is None or protected.is_test_path(path)
                or self.openings_made(repo, number, held["epoch"]) + (path not in opened) >= grants_mod.MAX_PER_ISSUE or not self.on_default(repo, path)):
            return []
        found = belonging(stem.group(1), {name: text for name, text in self.test_texts(repo).items() if name not in opened and name not in listed
                                          and not grants_mod.narrow_opens(name, repo, self.control)}, said, self.__dict__.setdefault("_test_words", {}))
        try:
            shut = self.still_shut(repo, item, number, markers.parse_epoch(held["epoch"]), [
                {"path": name, "why": why, "openable": True} for name, why in found], after=True) if found else []
            taken = tasks.taken_back(self.gh, self.cfg, repo, item) if shut else set()
        except (GitHubError, ValueError):
            return []                       # the question goes without; a test it needs is asked for by itself, as before
        return [{"path": b["path"], "why": b["why"]} for b in shut or [] if not controlpaths.person_closed(b["path"], taken)][:TESTS_SHOWN]

    def outputs_of(self, repo: str, number: int, item: dict, held: dict) -> list[dict]:
        """The recorded outputs the ticket's kept patch changes that are shut
        to its next run, [{path, diff}], the one it is held for first: VECTOR
        opens them as one list (agentlib/outputs.py). [] when the file it is
        held for is none, with more than outputs.MOST, and when the ticket has
        no opening left: then it is asked for one file, as before. None of a
        file a person took back or that only the owner decides on
        (owners-tests.yml)."""
        parts = self.patch_parts(repo, number, held.get("pull") or 0)[0]
        listed = self.cfg.owner_tests.get(repo.lower()) or {}
        found = [path for path in parts if outputs.recorded(path, repo, self.control) and not outputs.problem(parts[path]["diff"]) and path not in listed]
        if held["path"] not in found:
            return []
        try:
            here = self.permissions(repo, number, held["epoch"], item)[0]
            taken = tasks.taken_back(self.gh, self.cfg, repo, item)
            shut = self.still_shut(repo, item, number, markers.parse_epoch(held["epoch"]), [
                {"path": path, "why": "", "openable": True} for path in found if path not in here and preflight.guarded(path, repo, self.control, self.cfg.org_pr_rule)[1]], after=True)
        except (GitHubError, ValueError):
            return []                       # the question goes without, for the one file
        left = sorted((b["path"] for b in shut or [] if not controlpaths.person_closed(b["path"], taken)), key=lambda path: (path != held["path"], path))
        if not left or left[0] != held["path"] or len(left) > outputs.MOST or self.openings_made(repo, number, held["epoch"]) >= grants_mod.MAX_PER_ISSUE:
            return []
        return [{"path": path, "diff": parts[path]["diff"]} for path in left]

    def openings_made(self, repo: str, number: int, epoch: str) -> int:
        """How many openings of VECTOR's this start has, a list of recorded outputs as one."""
        return grants_mod.count(g for g in getattr(self, "grant_lines", []) if g["repo"] == repo and g["issue"] == number and g["epoch"] == epoch and g["by"] == "lead")

    def test_texts(self, repo: str) -> dict:
        """{path: text} of the control repository's existing Python test files, from this checkout, read once a tick."""
        if "_test_texts" not in self.__dict__:
            self._test_texts = {}
            for path in sorted(self.__dict__.get("_groom_trees", {}).get(repo) or ()):
                if re.search(r"(?:^|/)test_[^/]*\.py$", path):
                    try:
                        with open(os.path.join(config_mod.repo_root(), path), encoding="utf-8") as handle:
                            self._test_texts[path] = handle.read()
                    except (OSError, UnicodeDecodeError):
                        self._test_texts[path] = ""         # its name still says whose it is
        return self._test_texts

    def lead_may(self) -> list[str] | None:
        """The stopped tickets the lead may move now, `repo#issue`, for the
        store: VECTOR asks the lead about these alone (sessions/rounds.py).
        Not one this tick moves, nor one held back since its last restart.
        One this tick had no read left for is judged by the ledger, and left
        out when only its stop's words could say. None when this tick did not
        look (`lists_made`), so the store keeps the list before.
        2026-12-23: 14 of 41 entries VECTOR would have asked about were not
        the lead's to move: three it had moved in that tick, six held back,
        and five it is never offered (a trial's, a builder's, a pull request
        whose ticket had closed)."""
        if self.unstick_policy is None or "unstick" not in self.lists_made:
            return None
        moved = {a["card"] for a in self.actions if a["type"] == "unstick"}
        asked = self.asked_cards()
        may = list(self.unstick_cards())
        for _seen, card, _repo, _number, item, _pr, _kind, hint in self._unstick_unread:
            mine = [l for l in self.unstick_ok() if l["card"] == card and unstick.counts_as_restart(l)]
            last = max((l["at"] for l in mine if l.get("at")), default=None)
            held = (unstick.allowed(len(mine), False, hint or "aged") == ("drop",) and last is not None
                    and self.now - last < unstick.restart_wait(len(mine), hint == "blocked"))
            if card in asked or (hint or self.aged(item)) and not held:
                may.append(card)
        return [card for card in may if card not in moved][:MAX_MAY]

    def unowned_waits(self) -> set:
        """{(repo, number)} of this tick's waits that no one has: a wait whose
        class (agentlib/held.py) is no one's, the card the store says waits on
        nobody. Not one in no lane (left alone, a trial's)."""
        return {(w.get("repo"), w.get("number")) for w in getattr(self, "waiting", None) or []
                if isinstance(w, dict) and w.get("kind") not in ("ignored", "trial")
                and held_mod.who_of(held_mod.classify(w.get("kind"), w.get("why"))) == "nobody"}

    def aged(self, item: dict) -> bool:
        """No change on the ticket for `unstick.age_hours` (its own updated time)."""
        rules = self.unstick_policy
        try:
            updated = markers.parse_time(item.get("updated_at"))
        except (TypeError, ValueError):
            return False
        return rules is not None and self.now - updated >= timedelta(hours=getattr(rules, "age_hours", 6))

    def lifted(self, repo: str, number: int) -> bool:
        """Did the lead lift this ticket's free-text waits (an Unstick `rule` on
        a `free_wait`)? Then they hold no more (planner `parked_on`)."""
        return any(l["repo"] == repo and l["issue"] == number and l["class"] == "free_wait" and l["move"] == "rule" for l in self.unstick_ok())

    def findings(self, repo: str, number: int) -> list:
        """The reviewer's last findings on this ticket: what it objected to."""
        rejected = [e for e in self.verdicts(repo, number) if (e.verdict == "request_changes" and e.error not in markers.PRE_GATE_ERRORS)
                    or (e.verdict == "approve" and e.risk != "low")]
        return [prompts.one_line(r, 200) for e in rejected[-3:] for r in e.reasons[:2] if str(r).strip()][-FINDINGS:]

    # ------------------------------------------------------------ the lead's moves

    def unstick_answer(self, request: dict, rule: str) -> None:
        if not request.get("_answered"):
            request["_answered"] = True
            self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": f"unstick.{rule}", "repo": "", "issue": 0})

    def unstick_check(self, request: dict) -> None:
        """One move of the lead's, checked by code and answered once."""
        rules = self.unstick_policy
        if rules is None:
            return self.unstick_answer(request, "off")
        match = unstick.KEY_RE.fullmatch(request["key"])
        card_id = f"{match.group(1)}#{match.group(2)}" if match else ""
        if any(line["request"] == request["request_id"] for line in self.unstick_lines):
            return self.unstick_answer(request, "recorded")
        if any(a["type"] == "unstick" and a["card"] == card_id for a in self.actions):
            return self.unstick_answer(request, "moved")
        card = self.unstick_cards(wanted={card_id}).get(card_id) if card_id else None
        if card is None:
            return self.unstick_answer(request, "gone")
        # VECTOR's own moves only: the ladder's rungs are the tick's, bounded by the ladder itself.
        today = len([l for l in self.unstick_lines if self.now - l["at"] < timedelta(days=1) and l.get("request")])
        this_tick = len([a for a in self.actions if a["type"] == "unstick" and a.get("request_id")])
        if this_tick >= rules.per_tick or today + this_tick >= rules.per_day:
            self.warnings.append(f"the lead's move on {card_id} waits: {rules.per_tick} a tick, {policies.said(rules.per_day)} a day")
            return                                  # no answer: a later tick decides it
        move = request["decision"]
        if move == "drop" and card["kept"]:
            self.warnings.append(f"{card_id}: the lead's drop was refused (it is never dropped: {card['kept']})")
            self.unstick_refused.append((card_id, f"it is never dropped: {card['kept']}"))
            return self.unstick_answer(request, "refused")
        if move not in card["moves"]:
            return self.unstick_answer(request, "not-allowed")
        fields, problem = unstick.parse_body(move, request["body"], groom_mod.done_shape)
        if fields is None:
            self.warnings.append(f"{card_id}: the lead's move was refused ({problem})")
            self.unstick_refused.append((card_id, problem))
            return self.unstick_answer(request, "refused")
        if move in ("narrow", "same", "changed"):
            cutoff = unstick.task_cutoff(fields, card_id, self.now)
            item = self.issue_now(card["repo"], card["issue"])
            if cutoff is None or tasks.read(self.gh, self.cfg, card["repo"], item, self.now,
                                            self.tracker_vouch(card["repo"], card["issue"])).fingerprint != fields["task_hash"]:
                return self.unstick_answer(request, "task-changed")
        if move == "open" and not self.open_as_read(card, fields):
            return self.unstick_answer(request, "task-changed")
        if fields.pop("left_out", ""):
            self.warnings.append(f"{card_id}: the lead's open also gave a \"Done when\" with no title: those words are dropped, and the opening goes on")
        if move == "drop" and (problem := self.drop_problem(card, fields)):
            # A guess never closes a ticket (agentlib/stillfound.py).
            self.warnings.append(f"{card_id}: the lead's drop was refused ({problem})")
            self.unstick_refused.append((card_id, problem))
            return self.unstick_answer(request, "refused")
        beside = decisionnote.find(fields["why"])
        if beside and beside["both"]:       # it goes against a decision of the company's (lead/deciding.py; sizeplan.py `decision_yields`)
            if move == "drop" and self.decision_dropped(card_id, beside["id"]):
                self.warnings.append(f"{card_id}: the lead's drop was refused (decision {beside['id']} closed it before, and it was opened again)")
                self.unstick_refused.append((card_id, f"decision {beside['id']} closed it once before, and it was opened again"))
                return self.unstick_answer(request, "refused")
            if move != "drop" and stillfound.ASKED in card["kept"]:
                self.decision_outdated(beside, card_id)
        if self.unstick_move(card, move, fields, request["request_id"]) is False:
            return self.unstick_answer(request, "scope-held")
        return self.unstick_answer(request, move)

    def open_as_read(self, card: dict, fields: dict) -> bool:
        """Is the ticket still what VECTOR read when it answered `open`: held
        for the same file, at the same start, with the same text (read again
        now), and may the file still be opened (no person took it back)? A
        file VECTOR did not read of is never opened under its reason; the
        card is offered again as it is."""
        if unstick.task_cutoff(fields, card["card"], self.now) is None:
            return False
        # An answer without the list (a lead older than it) is about the one file: that is all it opens (`unstick_move`).
        if any(fields.get(name, value if name == unstick.OPEN_LIST else None) != value for name, value in unstick.open_read(card).items()) or not unstick.open_read(card):
            return False
        if unstick.OPEN_LIST in fields and not card.get("outputs"):
            return False
        item = self.issue_now(card["repo"], card["issue"])
        return (tasks.read(self.gh, self.cfg, card["repo"], item, self.now, self.tracker_vouch(card["repo"], card["issue"])).fingerprint == fields["task_hash"]
                and not controlpaths.person_closed(card["path"], tasks.taken_back(self.gh, self.cfg, card["repo"], item)))

    def read_again(self, repo: str, number: int, item: dict, labeled_at) -> None:
        """A ticket whose text nobody was told of when it changed or was
        labelled (docs/lead.md, "A ticket changed while nobody was told"),
        whose start label counts: how it read by then against how it reads
        now (agentlib/reread.py). The same words: started again here. A few
        others: VECTOR's to read. Else a person's."""
        ready = self.cfg.label("ready")

        def person(why: str) -> None:
            self.wait(repo, number, "not-told", f"{NOT_TOLD}, and {why}: someone who may start it reads it, then takes `{ready}` off and puts it on again")

        if self.unstick_policy is None:
            return person("VECTOR moves no stopped ticket here")
        then, now = self.gh.as_labelled(self.org, repo, number, markers.iso(labeled_at))
        if now != str(item.get("body") or ""):
            return self.wait(repo, number, "queued", "its text changed while the tick ran")
        if then is None:
            return person("how it read before isn't on record")
        verdict, places = reread.compare(then, now)
        if verdict == "other":
            return person("it reads otherwise than it did, by more than VECTOR may judge")
        card = f"{repo}#{number}"
        task = tasks.read(self.gh, self.cfg, repo, item, self.now, self.tracker_vouch(repo, number)).fingerprint
        mine = [line for line in self.unstick_ok() if line["card"] == card and line["class"] == "not_told"]
        if len([line for line in mine if line["move"] == "same" and self.now - line["at"] < timedelta(days=1)]) >= reread.AGAIN_A_DAY:
            return person("its start label was put on again and nobody was told of that either")
        said = next((line for line in reversed(mine) if line["move"] == "changed" and line["at"] > labeled_at and line.get("task_hash") == task), None)
        if said is not None:
            return person(f"VECTOR says it asks for something else now ({prompts.one_line(said['why'], 200)})")
        if verdict == "small":
            self.rereads[(repo, number)] = places
            return self.wait(repo, number, "not-told", f"{NOT_TOLD}; a few of its words differ from what was known: {unstick.READS_AGAIN}")
        fields = {"why": "It says word for word what was last known of it.", "done_when": "", "title": "",
                  "task_card": card, "task_at": markers.iso(self.now), "task_hash": task}
        self.act("unstick", f"{card} reads as it did when nobody was told of its label", repo=repo, number=number, issue=number, card=card, klass="not_told",
                 move="same", reset=False, where="issue", pr=0, request_id="", fields=fields, refile=None, gave_up=False, writer="",
                 labels=sorted(label for label in _labels(item) if label), line=unstick.words("same", fields))

    def open_keys(self) -> dict:
        """{creation key: its project's identifier} of the open items Plane
        listed this tick that the engine filed."""
        return {row["key"]: project["identifier"] for project in (self.docs.get("plane") or {}).get("projects") or []
                if isinstance(project, dict) and isinstance(project.get("identifier"), str)
                for row in project.get("backlog") or [] if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"]}

    def unstick_home(self, repo: str, number: int) -> str:
        """The reference of the open Plane item this ticket is the copy of,
        when the broker takes narrower words for it (`rescopes`), or ''."""
        doc = self.docs.get("plane") or {}
        if doc.get("rescopes") is not True:
            return ""
        latest = {line["item"]: line for line in self.ticket_lines.get("plane") or []}
        found = [l for l in latest.values() if l["repo"] == repo and l["issue"] == number and l.get("ref") and self.lead_line_ok(l)]
        listed = {row.get("id") for project in doc.get("projects") or [] if isinstance(project, dict)
                  for row in project.get("backlog") or [] if isinstance(row, dict)}
        return found[0]["ref"] if len(found) == 1 and found[0]["item"] in listed else ""

    def narrowed_item(self, line: dict, writer: str = "") -> dict | None:
        """The update that puts a drop's narrower words on the ticket's own
        item (`home`), from the Unstick ledger: built every tick, so one that
        did not reach Plane is sent again; the broker writes it once."""
        if (self.docs.get("plane") or {}).get("rescopes") is not True:
            return None
        repo, number = line["repo"], line["issue"]
        move = next((l for l in reversed(self.unstick_ok()) if l["repo"] == repo and l["issue"] == number), None)
        if move is None or move["move"] != "drop" or not move["home"] or move["home"] != line.get("ref") or move["class"] == "one_writer":
            return None
        row = next((r for project in self.docs["plane"].get("projects") or [] if isinstance(project, dict)
                    for r in project.get("backlog") or [] if isinstance(r, dict) and r.get("id") == line["item"]), {})
        # Its title too, on an item a system account made and in the first day only: a title a person gave it, then or later, stays.
        # Never a job's finding: its job finds the open ticket by the title (planner `finding_open`), and would file it again every day.
        was = " ".join(str(row.get("name") or "").split())
        retitle = (bool(was) and was != move["title"] and self.now - move["at"] < timedelta(days=1)
                   and founderq.system_made("plane", row, self.system_accounts)
                   and str(row.get("key") or "").startswith(("unstick/", "parts/")))
        return trackers.update(
            line["item"], line["project"], f"narrowed/{repo}/{number}",
            f"VECTOR narrowed this ticket after {repo}#{number} stopped: {move['why']} It is now \"{move['title']}\", in the same ticket: the narrower "
            "words stand above what it asked before, which is unchanged." + (f" Its title was \"{prompts.one_line(was, 200)}\"." if retitle else ""),
            ghost=writer, title=move["title"] if retitle else "",
            rescope={"from": f"{repo}#{number}", "title": move["title"], "why": move["why"], "done_when": move["done_when"]})

    def linked_item(self, line: dict, url=None, writer: str = "") -> dict | None:
        """The update that names, on a dropped ticket's own item, the item its
        replacement was filed as (other work, or another repository's; that
        one names the ticket in its text), once Plane lists it. Drops of the
        last two days only: older ones are not told again."""
        repo, number = line["repo"], line["issue"]
        move = next((l for l in reversed(self.unstick_ok()) if l["repo"] == repo and l["issue"] == number), None)
        if move is None or move["move"] != "drop" or not move["refile"] or self.now - move["at"] > timedelta(days=2):
            return None
        found = next((f"{project['identifier']}-{row['sequence_id']}" for project in (self.docs.get("plane") or {}).get("projects") or []
                      if isinstance(project, dict) and isinstance(project.get("identifier"), str) for row in project.get("backlog") or []
                      if isinstance(row, dict) and row.get("key") == move["refile"] and isinstance(row.get("sequence_id"), int) and row.get("id") != line["item"]), "")
        if not found:
            return None
        return trackers.update(
            line["item"], line["project"], f"linked/{repo}/{number}",
            f"When {repo}#{number} stopped, VECTOR filed other work from it as {found}: \"{move['title']}\". This ticket stays open for what it asks itself.",
            [{"title": found, "url": url(found)}] if url else (), ghost=writer)

    def same_head_anchor(self, repo: str, number: int, task_hash: str, pulls: list | None = None):
        """What a narrow on this issue reviews when its branch has an open pull
        request: (target, anchor), the exact head and its authenticated
        publication or bound kept verdict (agentlib/scopeanchor.py). None when
        there is no open pull request (a narrow starts the work again).
        ScopeError when a narrow would be held (no anchor, more than one pull
        request, no original epoch); GitHubError when it could not be read.
        `pulls`: the branch's open pull requests when the caller has them."""
        if pulls is None:
            pulls = self.gh.pulls_for_branch(self.org, repo, markers.branch_for(number), state="open")
        if not pulls:
            return None
        if len(pulls) != 1:
            raise effectivescope.ScopeError("same-head review needs one unambiguous open pull request")
        pull = self.gh.pull(self.org, repo, int(pulls[0]["number"]))
        epoch = next((line["epoch"] for line in reversed(self.run_lines)
                      if line["repo"] == repo and line["issue"] == number and line["kind"] == "start"
                      and self.item(repo, number, line["epoch"]).task == task_hash), "")
        target = scopeanchor.Target.parse({"repo": repo, "issue": number, "pr": int(pull["number"]),
                                           "head": (pull.get("head") or {}).get("sha"), "task_hash": task_hash, "epoch": epoch})
        runs = tuple(run["id"] for run in self.failed_reviews.get((repo, target.pr, target.head), []))
        return target, scopeanchor.discover(self.scope_reads.again(), self.cfg, target, runs)

    def refused_as_narrowed(self, repo: str, number: int, head: str) -> bool:
        """Whether a review of this exact commit asked for changes under the narrowing in force, itself one for an existing
        head. Another narrowing would only have the same commit reviewed again: brodec#1348's was, 15 times on 22 and 23
        December 2026, each time under other words that asked for what the commit doesn't do."""
        try:
            _, scope = self.verdict_scope(repo, number)
        except (effectivescope.ScopeError, GitHubError):
            return False
        if scope is None or not scope.reconciliation:
            return False
        said = [entry for entry in self.verdicts(repo, number) if entry.sha == head and entry.verdict != "unavailable"]
        return bool(said) and not said[-1].mergeable

    def no_review_left(self, repo: str, number: int, target, klass: str = "") -> str:
        """Why a narrow can't have this commit reviewed: `refused` (`refused_as_narrowed`), `taken_back` (a card of class
        `same_commit` on the forge, whose commit no review can approve again), `conflict` or `checks`; or ''. Such a
        review starts only on green checks and a clean merge, and no writer may work on the commit under it, so one that
        conflicts or failed its checks waited for ever (2026-12-26: three of the four tickets then waiting on such a
        review). Checks still running, cancelled, or a merge not worked out yet count as neither."""
        from .planner import commit_state  # the planner imports this module; read at call time
        if self.refused_as_narrowed(repo, number, target.head):
            return "refused"
        if klass == "same_commit" and homes.on_forge(self.gh, repo) and self.approved_again(repo, number, target.head):
            return "taken_back"
        pull = self.gh.pull(self.org, repo, target.pr)
        if (pull.get("head") or {}).get("sha") != target.head:
            return ""
        if pull.get("mergeable") is False:
            return "conflict"
        state, _failed, _pending = commit_state(self.gh, self.org, repo, target.head, (pull.get("base") or {}).get("ref") or "", target.pr)
        return "checks" if state == "failure" else ""

    def narrowed_home(self, repo: str, fields: dict) -> str:
        """The repository what VECTOR's narrowing leaves over (a narrow's rest, a follow-up, a drop's narrower ticket)
        belongs in, or '' (it is filed as before). Only from the
        narrowing's own fields (its title, "Done when", reason and the files it names), and only what names a repository
        outright: a `Repository:` line, `<org>/<repository>`, or a file path that exactly one of the ghosts' repositories
        holds. Never a word of the text. It counts when all of that names exactly one of the ghosts' repositories, and not
        this ticket's own. 2026-12-25: five of the 16 tickets handed over to another repository were such remainders, filed
        back in the narrowed ticket's repository (vector#102, brodec#1541, #1542, #1551, lab-infra#2402); one of them named
        its repository outright (brodec#1542: "Verify the route in <org>/agents")."""
        workable = {r["name"] for r in self.included if r.get("name")}
        if not workable:
            return ""
        names = {name.casefold(): name for name in workable}
        text = "\n".join(str(fields.get(k) or "") for k in ("title", "done_when", "why"))
        named = set(groom_mod.declared_repos(text, workable))
        named |= {names[m.casefold()] for m in re.findall(rf"(?<![A-Za-z0-9._/-]){re.escape(self.org)}/([A-Za-z0-9._-]{{1,100}})", text, re.I)
                  if m.casefold() in names}
        for path in [*groom_mod.paths_named(text)[:6], *[str(p) for p in fields.get("files") or ()][:6]]:
            holding = {name for name in workable if self.groom_has_path(name, path)}
            if len(holding) == 1:
                named |= holding
        if len(named) != 1:
            return ""
        (home,) = named
        return home if home.casefold() != repo.casefold() else ""

    def with_source(self, text: str, repo: str, number: int, first: dict | None = None) -> str:
        """The new ticket's text, cut to fit, with the finding or alert the first one was filed for (stillfound.source_line).
        `first`: that ticket as just read, when it is closed and so not in the tick's list."""
        line = stillfound.source_line((first or (self.open_issues.get(repo) or {}).get(number) or {}).get("body"))
        return text[:trackeritems.MAX_TEXT_CHARS - len(line)] + line

    def replacement(self, card: dict, fields: dict) -> dict | str | None:
        """What a drop puts in the ticket's place: the tracker item to file, or, for the same work, the reference of its
        own item (`home`), which takes the narrower words. None when neither can be made."""
        repo, number = card["repo"], card["issue"]
        if fields.get("same") and (home := self.unstick_home(repo, number)):
            return home
        where = trackeritems.target(self.cfg)
        if where is None:
            return None
        text = (f"{fields['why']}\n\nDone when: {fields['done_when']}\n\n"
                f"Re-filed by VECTOR from {repo}#{number} (\"{prompts.one_line(card['title'], 120)}\"), which was dropped after it stopped: "
                f"{prompts.one_line(card['stop'], 300)}")
        marks, labels = self.carried(repo, number)
        home = self.narrowed_home(repo, fields)
        if home:
            labels = [f"{trackers.REPO_PREFIX}{home}", *labels][:trackeritems.MAX_LABELS]
        return trackeritems.item(unstick.refile_key(repo, number), where[1], fields["title"], self.with_source(text, repo, number), labels, fields=marks)

    def unstick_move(self, card: dict, move: str, fields: dict, request_id: str) -> bool | None:
        """The `unstick` action (and, for a drop, the narrower item for the
        tracker). The review count is reset with a restart only when the
        reviews stopped it, and only once per ticket (the lead's one reset)."""
        repo, number = card["repo"], card["issue"]
        reset = move in unstick.RESTARTS and card["class"] in ("review_cap", "turned_down") and self.unstick_reset_at(repo, number) is None
        close_head = ""
        if move == "narrow":
            try:
                found = self.same_head_anchor(repo, number, fields["task_hash"])
                target, anchor = found or (None, None)
                over = self.no_review_left(repo, number, target, card["class"]) if target is not None else ""
                if over:
                    # The saved commit had its review as narrowed, or can't have one. Nothing blesses it for a writer, so it goes, and
                    # the ticket starts afresh on the new words, as any narrowed ticket without a pull request does.
                    close_head = target.head
                    fields = {**fields, "closed": target.pr, "closed_for": over}
                    card = {**card, "where": "issue", "pr": target.pr}
                elif target is not None:
                    reads = self.scope_reads.again()
                    receipt = scopereconcile.make(reads, self.cfg, target, anchor, card["card"], request_id, fields)
                    scopereconcile.validate(self.gh, reads, self.cfg, receipt, fields)
                    fields = {**fields, "reconcile": receipt.document()}
                    card = {**card, "where": "issue", "pr": target.pr}
                    reset = False
            except (effectivescope.ScopeError, GitHubError) as error:
                self.wait(repo, card["pr"] or number, "scope", f"same-head review held: {error}")
                return False
        if fields.get("files") and move != "open":
            # Only what this card offered (`may_open`), and none for a review of an open pull request, which no writer starts on.
            files = [path for path in fields["files"] if path in (card.get("files") or ())] if "reconcile" not in fields and request_id else []
            left = [path for path in fields["files"] if path not in files]
            if left:
                self.warnings.append(f"{card['card']}: the lead's narrow names {left[0]}, which it may not open with it; it goes on without")
            fields = {**{k: v for k, v in fields.items() if k != "files"}, **({"files": files} if files else {})}
        refile, gave_up, writer, home = None, False, "", ""
        if move == "drop":
            where = trackeritems.target(self.cfg)
            if card["refiled"] and (not fields["title"] or self.card_stands(card) is False):
                gave_up = True
            elif not fields["title"]:
                pass                            # nothing replaces it: closed with the reason, no item
            elif fields.get("same") and (home := self.unstick_home(repo, number)):
                # The same work: its own item takes the narrower words once the ticket is closed (`narrowed_item`).
                fields = {**fields, "home": home}
            elif where is not None:
                kind, made = where[0], self.replacement(card, fields)
                if made is not None:
                    refile = made["key"]
                    self.act("file_tracker_item", f"the lead dropped {repo}#{number} and files it again narrower", kind=kind, source="lead:unstick",
                             item=made, repo=self.control, number=0)
        follow, held, left = "", False, False
        mine = [l for l in self.unstick_ok() if l["card"] == card["card"]]
        kept = unstick.leftovers(mine)
        filed = {line["key"] for line in self.tracker_lines}
        rest = self.key_filed(unstick.rest_of(mine, fields["title"])) if move != "drop" and fields["title"] else ""
        if rest and rest in kept and rest not in filed:
            # The same rest again: it is on this ticket already.
            follow, left, fields = fields["title"], True, {**fields, "rest": rest, "left": kept[rest]["left"]}
        elif rest and rest in (listed := self.open_keys()):
            # The same rest an earlier move on this ticket filed, still open: that item hears of it, never a second one.
            follow, held, fields = fields["title"], True, {**fields, "rest": rest}
            self.ticket_updates["plane"].append(trackers.update(
                f"key:{rest}", listed[rest], f"rest/{repo}/{number}/{request_id[:12] or unstick.window(self.now, 1)}",
                f"VECTOR narrowed {repo}#{number} again: {fields['why']} This ticket still holds the rest: \"{fields['title']}\"."))
        elif move != "drop" and fields["title"]:
            # A follow-up the lead names with its ruling or narrowing (what is
            # out of this ticket's scope but still wanted). It stays on this
            # ticket, in the Unstick line, and `hand_leftovers` gives it to the
            # lead when the ticket closes (2026-12-22: 1,192 of the 2,975 open
            # tickets were leftovers of 868 others, most out of date by then).
            # Only what nobody could do in this ticket (`same: false`: another
            # repository, or a person) is its own item at once. With a
            # `narrow` it is the rest of the ticket (the split): its "Done
            # when" is the narrowed ticket's, so the rest gets its own when it
            # is groomed. One key per follow-up the ticket has had.
            where = trackeritems.target(self.cfg)
            if where is not None:
                kind, project = where
                before = len([l for l in mine if l["move"] != "drop" and l["title"]])
                key = unstick.refile_key(repo, number, follow=before + 1)
                marks, labels = self.carried(repo, number)
                # Filed in the one repository the lead's own fields name, when it is another of ours (`narrowed_home`);
                # else, as before, where its words lead the grooming.
                home = self.narrowed_home(repo, fields)
                if home:
                    labels = [f"{trackers.REPO_PREFIX}{home}"] + [label for label in labels if not label.lower().startswith(trackers.REPO_PREFIX)]
                    labels = labels[:trackeritems.MAX_LABELS]
                left = fields.get("same") is not False
                source = f"{repo}#{number} (\"{prompts.one_line(card['title'], 120)}\")"
                text = (f"{fields['why']}\n\nThe rest of {source}, which VECTOR narrowed when it stopped, to: {fields['done_when']} "
                        "That \"Done when\" is the narrowed ticket's, not this item's." if move == "narrow" else
                        f"{fields['why']}\n\nDone when: {fields['done_when']}\n\nA follow-up VECTOR filed from {source} when it stopped."
                        )
                text = self.with_source(text, repo, number)
                made = trackeritems.item(key, project, fields["title"], text, labels, fields=marks)
                if made is not None and left:
                    follow, fields = fields["title"], {**fields, "rest": key, "left": {"labels": sorted(labels), "fields": dict(marks), "asked": self.ticket_asked(repo, number)}}
                    self.tell_leftover(repo, number, key, fields)
                elif made is not None:
                    follow, fields = fields["title"], {**fields, "rest": key}
                    self.act("file_tracker_item", f"the lead files a follow-up of {repo}#{number}", kind=kind, source="lead:unstick", item=made,
                             repo=self.control, number=0)
        if move == "writer":
            writer = card["other_writer"]
            fields = {**fields, "writer": writer}
        if move == "open":
            # VECTOR's grant (agentlib/grants.py `by=lead`): one file, this labelling, its reason; the Unstick line
            # below records the move with the same reason.
            if not card.get("path") or grants_mod.grantable(card["path"], repo, self.control, "lead"):
                self.warnings.append(f"{card['card']}: the lead's open was refused: {card.get('path') or 'no file'} cannot be opened by a grant")
                return
            # Act writes the grant in the same step (act.py `unstick`): a file it does not open is never said to be open.
            # Its existing tests with it: only those this card offered (`tests_of`), as many as the ticket has room for.
            offered = [test["path"] for test in card.get("tests") or ()]
            opened = {g["path"] for g in getattr(self, "grant_lines", []) if g["repo"] == repo and g["issue"] == number and g["epoch"] == card["epoch"] and g["by"] == "lead"}
            room = grants_mod.MAX_PER_ISSUE - self.openings_made(repo, number, card["epoch"]) - (card["path"] not in opened)
            tests = [path for path in fields.get("files") or () if path in offered][:max(0, room)]
            left = [path for path in fields.get("files") or () if path not in tests]
            if left:
                self.warnings.append(f"{card['card']}: the lead's open names {left[0]}, which it may not open with it; it goes on without")
            fields = {**{k: v for k, v in fields.items() if k != "files"}, **({"files": tests} if tests else {}),
                      **({"outputs": [row["path"] for row in card["outputs"]]} if fields.get(unstick.OPEN_LIST) else {})}
        if card["class"] == "needs_file" and card.get("path"):
            fields = {**fields, "asked": card["path"]}
        line = unstick.words(move, fields, writer="VECTOR" if move == "same" else {"gpt": "GPT", "claude": "Claude"}.get(writer, ""), refiled=fields["title"] if refile else "",
                             gave_up=gave_up, follow=follow, path=card.get("path") or "", home=home, held=held, left=left and bool(follow))
        self.act("unstick", f"the lead: {move} on {repo}#{number} ({card['class']})", repo=repo, number=card["pr"] or number, issue=number,
                 card=card["card"], klass=card["class"], move=move, reset=reset, where=card["where"], pr=card["pr"], request_id=request_id,
                 fields=fields, refile=refile, gave_up=gave_up, writer=writer, labels=card["labels"], line=line,
                 **({"close_head": close_head} if close_head else {}))

    def write_again_first(self, name: str, issue: int, pull: dict, labels: set, sha: str) -> bool:
        """The same, before a review or a fix round is spent on it: with both
        as writers no verdict on it can count for the merge, and a rebase
        leaves both as writers. Until 2026-12-23 that was looked at only after
        a valid approval: the first evening three such changes got a review
        and two fix runs of up to 40 minutes, and none could land.

        True when nothing else is to be done for it in this tick: it is on its
        way back to its ticket, its hold comes off first, or it waits, with
        the reason. False for every other change, and for one that this can't
        help (a person's hold, a person's ticket, written again once): that
        goes on as before and ends with a person."""
        if (name.lower() != self.control.lower() or self.cfg.review_gated_merge != approvals.TWO or pull.get("draft")
                or not approvals.too_many_wrote(self.writers(name, issue))):
            return False
        try:
            tip = self.gh.commit(self.org, name, (pull.get("base") or {}).get("ref") or "").get("sha", "")
        except GitHubError:
            tip = ""
        files, unread = self.control_files(name, tip, sha)
        if unread:
            self.wait(name, int(pull["number"]), "again", f"Claude and GPT both wrote it, and its files could not be read ({unread}): the next tick looks again")
            return True
        if not controlpaths.needs_two(files):
            return False
        if controlpaths.GATED_LABEL in _labels(pull) and self.lift_hold(name, int(pull["number"]), issue, pull, sha):
            return True
        held = controlpaths.held(labels | _labels(pull), self.issue_labels(name, issue))
        if held:
            self.again_waits.append(f"{name}#{issue} ({held})")
            return False
        return self.write_again(name, issue, pull, labels, sha)

    def nobody_could_review(self, writer: str) -> str:
        """Why a change `writer` wrote now would find no two reviewers, or ''.
        By what they did, not by what the settings list: a gate and a second
        reviewer of two other families both gave a verdict in one review of
        the last REVIEWED_WITHIN."""
        for e in self.review_lines:
            if (e.engine == "second" and e.review_context == "fresh" and e.verdict != "unavailable" and not e.error
                    and e.at and self.now - REVIEWED_WITHIN <= e.at <= self.now):
                pair = {approvals.model_family(model, self.cfg.review_model_families) for model in (e.gate_model, e.model) if model}
                if len(pair & (set(approvals.SEATS) - {writer})) == 2:
                    return ""
        return (f"no review of the last {int(REVIEWED_WITHIN.total_seconds() // 3600)} hours had verdicts of two model families other than "
                f"{'GPT' if writer == 'gpt' else 'Claude'}, who would write it")

    def write_again(self, repo: str, number: int, pull: dict, labels: set, sha: str) -> bool:
        """A change to a gated engine path that both Claude and GPT wrote for:
        no two families are left to approve it, and no review or fix can alter
        that. Its own Plane item goes back to the backlog, with its text as it
        is, and only when Plane itself lists it there, with nobody on it, are
        its GitHub copy and its pull request closed; then the lead promotes it
        again and one family writes it from the start under a new number
        (`one_family`), given what the first attempts found and what their
        reviewers said (work.py `written_again_context`). The first change's
        branch stays, and the item links to its pull request.

        By code, and once an item: a change mixed again was made so by a
        person's label. Never without exactly one open item to go back to,
        never while a person has the item or holds the change, and never on a
        ticket a person opened again. `sha`: the commit this tick judged; one
        pushed since is never closed. False when it is not written again: the
        change goes on as before. What the next tick may read otherwise is
        waited for, and so is a time when two others can review what is
        written (`nobody_could_review`). Should the item leave the backlog between the
        listing and the close, it comes back by itself: a copy the system
        closed always sends its item back to the lead (`follow_closed_copy`)."""
        where, pr = f"{repo}#{number}", int(pull.get("number") or 0)

        def later(why: str) -> bool:
            self.again_waits.append(f"{where} ({why})")
            self.wait(repo, pr, "again", f"Claude and GPT both wrote it, so one of them writes it again from the start, but not yet: {why}")
            return True
        source = next((s for s in trackers.SOURCES if s.kind == "plane"), None)
        listed = self.tracker_listed_states(source) if source is not None else None
        try:
            item = self.issue_now(repo, number)
        except GitHubError as error:
            return later(f"it could not be read: {error.status}")
        if listed is None:
            return later("Plane did not list every open item this tick")
        latest = {line["item"]: line for line in self.ticket_lines.get("plane") or []}
        homes = [l for l in latest.values() if l["repo"] == repo and l["issue"] == number]
        done = [l for l in self.unstick_ok() if l["class"] == "one_writer" and l["repo"] == repo]
        row = next((r for p in (self.docs.get("plane") or {}).get("projects") or [] if isinstance(p, dict) for r in p.get("backlog") or []
                    if isinstance(r, dict) and homes and r.get("id") == homes[0]["item"]), {})
        shared = self.tracker_account(source, None) if source is not None else ""
        # Who has it, a ghost aside: a person, or a lane (groom `waiting`, what keeps an item from being promoted).
        someone = groom_mod.waiting(dict(row, system=False, state={"group": "backlog"}), lambda ghost: False)
        free = not groom_mod.waiting(dict(row, system=False))
        why = ("VECTOR's moves are off (policy.yml `unstick`)" if self.unstick_policy is None
               else "it changed while the tick looked at it" if not sha or (pull.get("head") or {}).get("sha") != sha or pull.get("draft")
               else controlpaths.held(labels | _labels(pull), _labels(item)) or ("a person opened it again" if item.get("state_reason") == "reopened"
               else "its Plane item is not known for certain" if len(homes) != 1 or not homes[0].get("ref") or not self.lead_line_ok(homes[0])
               else "its Plane item is not open" if homes[0]["item"] not in listed
               else "a person or a lane has its Plane item" if someone
               else "its item was written again once already" if any(l["home"] == homes[0]["ref"] and l["issue"] != number for l in done)
               else "its ghost could not be taken off its Plane item" if not free and not shared else self.opened_again(repo, pr)))
        if why:
            self.again_waits.append(f"{where} ({why})")
            return False
        ref = homes[0]["ref"]
        self.again_refs.add((repo, number))
        said = "Claude and GPT both wrote parts of the first change, so no two other model families were left to approve it."
        if listed[homes[0]["item"]] != "backlog" or not free:
            # Asked before it is sent there, never once it is on its way. A ticket that opens a gated path is Claude's
            # to write, unless a person's label says GPT (planner `writer_for`).
            nobody = self.nobody_could_review("gpt" if "model:gpt" in _labels(item) else "claude")
            if nobody:
                return later(nobody)
            # Said again every six hours while Plane still has it elsewhere: the broker moves an item only with a new comment.
            self.ticket_updates["plane"].append(trackers.update(
                homes[0]["item"], homes[0]["project"], f"again/{repo}/{number}/{self.now:%Y%m%d}-{self.now.hour // 6}",
                f"Back to the backlog as it is: {said} One family writes it again from the start, under a new number. Once this item is there, "
                f"{where} and its pull request #{pr} are closed. The first change stays on its branch, and the next writer is given what its reviewers said.",
                [{"title": f"The first change: {repo}#{pr}", "url": str(pull.get("html_url") or f"https://github.com/{self.org}/{repo}/pull/{pr}")}],
                trackerclose.BACKLOG, shared))
            self.wait(repo, pr, "again", f"{said} Its ticket {ref} goes back to the backlog, then this is closed and one family writes it again")
            self.again_first.append(f"{where} and its pull request #{pr} ({ref})")
            return True
        self.again_now.append(f"{where} and its pull request #{pr} ({ref})")
        words = (f"This change is written again. {said} One family writes it again from the start. Its ticket {ref} is back in the backlog as it is, "
                 "and the next writer is given what was found and what the reviewers said. This change stays on its branch.")
        self.close_again(repo, number, pr, sha, ref, words, finish=any(l["issue"] == number and (l["pr"], l["head"]) == (pr, sha) for l in done))
        return True

    def opened_again(self, repo: str, pr: int) -> str:
        """Why a pull request somebody opened again stays open, or '' (whoever it was: nothing of ours opens one again)."""
        try:
            return "a person opened its pull request again" if any(e.get("event") == "reopened" for e in self.gh.issue_history(self.org, repo, pr)) else ""
        except GitHubError as error:
            return f"whether a person opened its pull request again could not be read ({error.status})"

    def close_again(self, repo: str, number: int, pr: int, sha: str, ref: str, words: str, finish: bool) -> None:
        self.act("unstick", f"written again by one family: {repo}#{number}", repo=repo, number=pr, issue=number, card=f"{repo}#{number}", klass="one_writer",
                 move="drop", reset=False, where="issue", pr=pr, request_id="", refile=None, gave_up=False, writer="", sha=sha, line=words, finish=finish,
                 fields={"why": "Claude and GPT both wrote parts of the first change, so no two other model families were left to approve it. One family writes "
                                "it again from the start.", "title": "", "done_when": "", "home": ref, "head": sha}, labels=[])

    def finish_again(self, repo: str, number: int, pull: dict, labels: set) -> bool:
        """An earlier tick closed the ticket to have it written again and was
        cut off before its pull request: that alone is closed now, and only
        that one, at the commit the ledger's line names. Its item was in the
        backlog then; it may be promoted already. True when this pull request
        is such a one."""
        now = (int(pull.get("number") or 0), str((pull.get("head") or {}).get("sha") or ""))
        line = next((l for l in reversed(self.unstick_ok()) if l["class"] == "one_writer" and l["repo"] == repo and l["issue"] == number
                     and l["head"] and (l["pr"], l["head"]) == now), None)
        if labels & {mergequeue.LABEL, self.cfg.label("working")} or pull.get("draft"):
            return False                # Act would refuse it: a working label left behind is cleared first, by the tick's own look
        if line is None or number in (self.open_issues.get(repo) or {}) or repo not in self.open_issues or self.opened_again(repo, now[0]):
            return False
        pr, sha = now
        self.again_now.append(f"{repo}#{number}'s pull request #{pr} alone, its ticket is closed ({line['home']})")
        self.close_again(repo, number, pr, sha, line["home"], "Closed with its ticket, which is written again.", finish=True)
        return True

    def say_written_again(self) -> None:
        """One line in the tick's log, before anything is moved or closed."""
        parts = [f"{word}: {', '.join(found)}" for word, found in (
            ("closed once its item is back in the backlog (sent there now)", self.again_first), ("closed now, its item is in the backlog", self.again_now),
            ("left as it is", self.again_waits)) if found]
        if parts:
            self.groom_report.append("Changes two model families wrote, written again by one: " + "; ".join(parts) + ".")

    # -------------------------------------------------------- what is left over

    def tell_leftover(self, repo: str, number: int, key: str, fields: dict) -> None:
        """The leftover as one line on the ticket's own item in Plane, when it
        has one; on GitHub the move's own words say it."""
        latest = {line["item"]: line for line in self.ticket_lines.get("plane") or []}
        for line in [l for l in latest.values() if l["repo"] == repo and l["issue"] == number and l.get("ref") and self.lead_line_ok(l)][:1]:
            self.ticket_updates["plane"].append(trackers.update(
                line["item"], line["project"], f"left/{key.removeprefix('unstick/')}",
                f"Left over from {repo}#{number}: \"{fields['title']}\". {fields['why']} It stays on this ticket; when {repo}#{number} closes, VECTOR "
                "reads whether it is still needed."))

    def hand_leftovers(self) -> None:
        """What a closed ticket still had left over goes to the lead, once:
        an item on the lead's list for each, which the lead accepts as work or
        closes with the reason it isn't needed (the lead's lane, as any
        proposal). Whichever way the ticket closed (merged, dropped, filed
        again, closed by a person): all that counts is that it is no longer
        open, or that its repository is no longer the ghosts'. One that stays
        open for LEFT_DAYS is handed over too, before the ledger forgets it. Written down in the Tracker ledger first, so never twice; at most
        MAX_PER_TICK a tick, the rest the next one."""
        where = trackeritems.target(self.cfg)
        if where is None:
            return
        kind, project = where
        filed = {line["key"] for line in self.tracker_lines} | set(self.open_keys())
        room = trackeritems.MAX_PER_TICK
        for key, line in unstick.leftovers(self.unstick_ok()).items():
            repo, number = line["repo"], line["issue"]
            if key in filed or repo in self.unlisted:
                continue                    # handed over, or its list couldn't be read this tick
            if room <= 0:
                break
            how, item = "", None
            if repo not in self.open_issues:
                how = "its repository is no longer one the ghosts work in"
            elif number not in self.open_issues[repo]:
                try:
                    item = self.issue_now(repo, number)
                except GitHubError as error:
                    if error.status not in (404, 410):
                        self.warnings.append(f"{repo}#{number} closed with something left over; it could not be read ({error.status}), so that goes to the lead later")
                        continue
                    item = {"state": "closed", "state_reason": "gone"}
                if item.get("number", number) != number or item.get("repository_url", "").rpartition("/")[2] not in ("", repo):
                    item = {"state": "closed", "state_reason": "gone"}      # moved to another repository: GitHub answers with the new one
                if item.get("state") != "closed":
                    continue
                how = {"completed": "it closed as done", "gone": "it is no longer there"}.get(item.get("state_reason") or "", "it closed without being done")
            elif self.now - line["at"] > timedelta(days=unstick.LEFT_DAYS):
                how = f"it is still open after {unstick.LEFT_DAYS} days"
            if not how:
                continue
            done = f"\n\nDone when: {line['done_when']}" if line["move"] != "narrow" and line["done_when"] else ""
            text = (f"Left over from {repo}#{number}, and {how}. VECTOR's reason then: {line['why']}{done}\n\n"
                    "Is it still needed? Read what that ticket became first: a later change may have done this already.\n"
                    "If accepted: a ghost does it as a ticket of its own.\nIf declined: "
                    + ("VECTOR asks the owner whether to do it anyway, because a person may have asked for the ticket it comes from. It stays open until they answer. While what they asked for is still open elsewhere, nobody is asked." if self.left_asked(line)
                       else "it closes with the reason."))
            text = self.with_source(text, repo, number, item)
            # The repository the lead's narrowing named for it (`narrowed_home`, kept with its labels), else the ticket's own.
            home = next((label for label in line["left"]["labels"] if label.lower().startswith(trackers.REPO_PREFIX)), f"repo:{repo}")
            own = ["for:lead", home]
            labels = own + [label for label in line["left"]["labels"] if label not in own and not label.startswith("for:")
                            and not label.lower().startswith(trackers.REPO_PREFIX)][:trackeritems.MAX_LABELS - len(own)]
            made = (trackeritems.item(key, project, line["title"], text, labels, fields=line["left"]["fields"])
                    or trackeritems.item(key, project, line["title"], text, own[:1]))
            if made is None:
                self.warnings.append(f"what {repo}#{number} left over could not be written as a ticket: {line['title']}")
                continue
            room -= 1
            self.act("file_tracker_item", f"left over from {repo}#{number}, and {how}: the lead's to read", kind=kind, source="lead:unstick", item=made,
                     repo=self.control, number=0)

    def leftover_rows(self) -> dict:
        """{(repo, number): [(project, row)]} of the open Plane items a
        stopped ticket left behind, lowest number first: the ticket itself
        filed again, narrower (`unstick/<repo>/<n>`), and what it left over
        (`.../follow`)."""
        out: dict = {}
        for project in (self.docs.get("plane") or {}).get("projects") or []:
            for row in (project.get("backlog") or []) if isinstance(project, dict) else []:
                found = LEFT_KEY.fullmatch(self.key_now(row.get("key"))) if isinstance(row, dict) and isinstance(row.get("sequence_id"), int) else None
                if found:
                    out.setdefault((found.group(1), int(found.group(2))), []).append((project, row))
        for rows in out.values():
            rows.sort(key=lambda entry: entry[1]["sequence_id"])
        return out

    def offer_old_leftovers(self) -> None:
        """The leftovers filed as tickets of their own before they stayed on
        their ticket go on the lead's list, all of one ticket together, the
        ticket with the most first, a few tickets at a time (policy.yml
        `unstick.old_leftovers`). Only what no one works on, no person holds,
        nothing waits on and the lead hasn't decided. Nothing else changes:
        the lead accepts or declines each like anything on its list, with
        `leftover_said` in front."""
        rules = self.unstick_policy
        if rules is None or not rules.old_leftovers or not self.plane_listed_whole():
            return
        groups, lane = self.leftover_rows(), triage.label(triage.LEAD).casefold()
        busy = sum(1 for rows in groups.values() for _project, row in rows if lane in {str(label).casefold() for label in row.get("labels") or []})
        free: dict = {}
        for card, rows in groups.items():
            if "all" not in rules.old_leftovers and f"{card[0]}#{card[1]}" not in rules.old_leftovers:
                continue
            free[card] = [(project, row) for project, row in rows if row["key"].count("/") == 3 and self.untaken(project, row)]
        for card, rows in sorted(free.items(), key=lambda entry: (-len(entry[1]), entry[0])):
            if not rows or busy >= LEFT_AT_ONCE:
                continue
            busy += len(rows)
            for project, row in rows:
                self.ticket_updates["plane"].append(trackers.update(
                    row["id"], project["id"], f"lane/leftover/{card[0]}/{card[1]}",
                    f"Left over from {card[0]}#{card[1]}. On the lead's list with what else that ticket left over: the lead decides whether each is still "
                    "needed.", lane=triage.label(triage.LEAD)))

    def untaken(self, project: dict, row: dict) -> bool:
        """Does no one work on this open Plane item, no person hold it, no
        list have it, nothing wait on it, and has the lead not decided it?"""
        if "_untaken" not in self.__dict__:
            self._untaken = ({line["item"] for line in self.ticket_lines.get("plane") or []},
                             {(other.get("identifier"), number) for other in self.docs["plane"]["projects"] for each in other.get("backlog") or []
                              if isinstance(each, dict) for number in each.get("blocked_by") or []})
        copied, waited = self._untaken
        return ((row.get("state") or {}).get("group") in ("backlog", "unstarted") and not row.get("intake")
                and not any(str(label).casefold().startswith(("for:", "needs-", "queued", "agent-ready", "this-first")) for label in row.get("labels") or [])
                and not row.get("assignees") and row.get("parent") is None and row["id"] not in copied
                and (project.get("identifier"), row["sequence_id"]) not in waited and self.triage_standing(f"plane/{row['id']}") is None)

    def left_origin(self, repo: str, number: int) -> dict:
        """The ticket something was left over from, open or closed, read once a tick."""
        kept = self.__dict__.setdefault("_left_of", {})
        if (repo, number) not in kept:
            kept[repo, number] = self.issue_now(repo, number)
        return kept[repo, number]

    def leftover_said(self, row: dict) -> str:
        """In front of the text the lead decides from, on what a ticket left
        over: what became of that ticket, and the older ones it left behind.
        Only older ones are named as what this may repeat, so of two copies
        the lead never closes both, each for the other."""
        found = LEFT_KEY.fullmatch(self.key_now(row.get("key")))
        if not found or not found.group(3) or not isinstance(row.get("sequence_id"), int):
            return ""
        repo, number = found.group(1), int(found.group(2))
        try:
            item = self.left_origin(repo, number)
        except GitHubError as error:
            item = {"state": "gone"} if error.status in (404, 410) else {}
        ended = {"open": "It is still open.", "gone": "It is no longer there."}.get(item.get("state") or "", "What became of it could not be read.")
        if item.get("state") == "closed":
            ended = "It closed as done." if item.get("state_reason") == "completed" else "It closed without being done."
        older = []
        for project, other in self.leftover_rows().get((repo, number)) or []:
            if other["sequence_id"] < row["sequence_id"]:
                works = (other.get("state") or {}).get("group") == "started"
                older.append(f"{project.get('identifier')}-{other['sequence_id']}{' (a ghost is on it)' if works else ''}: \"{prompts.one_line(str(other.get('name') or ''), 120)}\"")
        return (f"THIS IS LEFT OVER FROM {repo}#{number}"
                + (f" (\"{prompts.one_line(str(item.get('title')), 120)}\")" if item.get("title") else "") + f". {ended} "
                + (f"Still open from the same ticket, and older: {'; '.join(older[:8])}. Decline this one when one of those asks for the same, and name it. " if older else "")
                + "Accept it only when it is still wanted and no older one covers it. Answer ask when a person may have asked for it. What it asks: ")

    # ------------------------------------------------------------ the queue

    def narrowed(self, repo: str, number: int) -> bool:
        """Has this ticket a narrowed "Done when"? A look is no move on one: a
        new start binds that scope anew (effectivescope.py), so its reviews
        would count from none again, and a pull request of it may only be reviewed.
        An owner's own "try again, narrower" is one too (work.py `narrowed_words`)."""
        return (any(line["repo"] == repo and line["issue"] == number and line["move"] == "narrow" for line in self.unstick_ok())
                or any(c["kind"] == "retry_narrow" and c["repo"] == repo and c["issue"] == number for c in getattr(self, "choice_lines", [])))

    def look_held(self, card: dict, counted) -> bool:
        """Would the run of a look be stopped before it began? A look starts
        the count of starts again and nothing else: so not with no review left
        (`counted`), a limit on rounds without progress, on findings or on
        turned-down reviews reached since it was started last (as its next run
        would count them; a look's own label is no such start), or, for a pull request, its issue held on its own."""
        repo, issue = card["repo"], card["issue"]
        if counted is None or counted[0] >= counted[1]:
            return True
        if card["pr"] and card.get("class") == "aged":
            return True             # stopped by a word of no class, such as its issue's edit after the hand-over: that stands, and stops it again before a run
        if card["pr"] and _labels((self.open_issues.get(repo) or {}).get(issue) or {}) & {self.cfg.label("blocked"), self.cfg.label("stuck")}:
            return True
        if card["pr"]:
            # Held since its last start that counts, whoever took the label off since: its next run would be too.
            try:
                events = self.gh.issue_events(self.org, repo, issue)
                started = self.started_at(repo, issue, events)
            except GitHubError:
                return True
            held = [markers.parse_time(e["created_at"]) for e in events if e.get("event") == "labeled" and e.get("created_at")
                    and (e.get("label") or {}).get("name") == self.cfg.label("blocked")]
            if held and (not started or max(held) >= started[1]):
                return True

        if not card["pr"]:
            # The issue's own stop, with a pull request of it open and not stopped: a start label there waits for that one.
            if any(repo_ == repo and facts.get("issue") == issue for (repo_, _), facts in (getattr(self, "pull_facts", None) or {}).items()):
                return True
            try:
                if self.gh.pulls_for_branch(self.org, repo, markers.branch_for(issue), state="open"):
                    return True
            except GitHubError:
                return True

        def stops(since) -> bool:
            # As the next run would count: a pull request's fix rounds from the lead's reset too, an issue's start from its label alone.
            after = max((at for at in (since, self.unstick_reset_at(repo, issue) if card["pr"] else None) if at is not None), default=None)
            return bool(self.progress_stop(repo, issue, since)[0] or self.findings_stop(repo, issue, since)
                        or self.turned_down(repo, issue, after) >= self.cfg.limit("max_review_rounds"))
        # Too few send-backs over all its starts to stop the last one: no history to read. All of them counted, not from the newest low
        # in findings (`findings_low`): a round can be a new low over all its starts and none in the last one.
        if (not stops(None) and self.rejections(repo, issue, None) < self.cfg.limit("max_review_rounds")
                and reviewcap.findings_rounds(self.verdicts(repo, issue), repo, issue)[0] < self.cfg.limit("max_findings_rounds")):
            return False
        try:
            found = self.started_at(repo, issue, self.gh.issue_events(self.org, repo, issue))
            since = self.judged_since(repo, issue, found[1]) if found else None
            if since is not None and card["pr"]:
                person = reviewcap.reset(self.gh.comments(self.org, repo, issue), self.cfg.allowed_actors, self.cfg.bot_login)
                since = max(since, person[0]) if person else since
        except GitHubError:
            return True
        return since is None or stops(since)

    def unstick_offer(self) -> None:
        """The cards due for the lead, for the status feed's `for_unstick`:
        every card the tick may move but did not move this tick, keyed by the
        `every_hours` window, MOVED_PLACES moved before and then those never moved first, each with its `state`
        (the lead reads a card it answered again only when that or the
        entry's words changed). At most MAX_QUEUE."""
        rules = self.unstick_policy
        if rules is None:
            return
        when = unstick.window(self.now, rules.every_hours)
        moved = {a["card"] for a in self.actions if a["type"] == "unstick"}
        waiting = self.unstick_waiting()
        asked = self.asked_cards()
        for index, card in enumerate(list(self.unstick_cards().values())[:MAX_QUEUE]):
            if card["card"] in moved or card["card"] in waiting:
                continue
            reviews = (self.reviews_used(card["repo"], card["issue"]) if index < FULL_REVIEWS
                       else self.reviews_known(card["repo"], card["issue"]))
            if "look" in card["moves"] and self.look_held(card, reviews):
                card["moves"] = tuple(m for m in card["moves"] if m != "look")
            try:
                state = self.unstick_state(card)
            except GitHubError as error:
                self.warnings.append(f"{card['card']}: its pull requests could not be read ({error.status}); the lead is offered it later")
                continue
            self.unstick_queue.append({
                **({"ask": asked[card["card"]]} if card["card"] in asked else {}),
                "key": unstick.key(card["repo"], card["issue"], when), "card": card["card"], "class": card["class"], "title": card["title"],
                **{key: card[key] for key in unstick.TASK_FIELDS}, **unstick.open_read(card),
                **({"tests": card["tests"]} if card.get("tests") and "open" in card["moves"] else {}),
                **({"outputs": card["outputs"]} if card.get("outputs") and "open" in card["moves"] else {}),
                **({"files": card["files"]} if card.get("files") and "narrow" in card["moves"] else {}),
                "text": card["text"], "stop": card["stop"], "findings": self.rereads[(card["repo"], card["issue"])] if card["class"] == "not_told" else self.findings(card["repo"], card["issue"]),
                "reviews": {"used": reviews[0], "cap": reviews[1]} if reviews else None,
                "starts": len(markers.work_item(self.run_lines or [], card["repo"], card["issue"], "0").starts),
                "writer": card["writer"], "moves": list(card["moves"]), "refiled": card["refiled"], "state": state, "leftovers": True,
                # How long a reason this engine takes: the lead's image and the engine are not always of one day.
                "why_chars": unstick.REASON_CHARS})

    def unstick_waiting(self) -> set:
        """The cards whose move the lead asked for is still waiting: a request
        of kind `unstick` this tick took from the broker and neither carried
        out nor refused (`unstick_check` leaves it unanswered past `per_tick`
        or `per_day`), so the broker keeps it pending for a later tick
        (broker/broker.py `LeadQueue.record` drops only what was answered).
        Such a card is not offered again while it waits: its answer is already
        given (ticket 4597, 2026-12-22: 32 of the lead's 67 answers in a day
        were re-offers of a card whose queued move had not been applied yet,
        each a lab reading and often a frontier call)."""
        out = set()
        for request in self.unstick_requests:
            if request.get("_answered"):
                continue
            match = unstick.KEY_RE.fullmatch(str(request.get("key") or ""))
            if match:
                out.add(f"{match.group(1)}#{match.group(2)}")
        return out

    def unstick_state(self, card: dict) -> str:
        """What else a card's answer rests on that its entry does not carry,
        as a digest the lead compares (lead/unsticking.py `basis`): its pull
        request (number, last change, draft), how many comments its issue has
        (a person's word on it), and the start its hold is of. From what this
        tick holds already, but for a card a narrow is offered on: its issue
        branch's open pull requests, one call, as `unstick_move` reads them
        (at most MAX_QUEUE a tick). The lead reads a card it
        answered again only when this or the entry's own words changed, or
        after its retry time (2026-12-21: 32 of the lead's 67 answers in six
        hours were cards it had answered, the window in the key the only
        change)."""
        repo, number, pr = card["repo"], card["issue"], card["pr"]
        item = (self.open_issues.get(repo) or {}).get(number) or {}
        # Every open pull request of this issue the tick read, stuck or not: one that is not labelled stuck
        # can still hold a narrow (`unstick_move`), and its change or its closing is a change of the card.
        pulls = sorted((number_, str((facts.get("times") or [""])[0] or ""), bool(facts.get("draft")), "")
                       for (repo_, number_), facts in (getattr(self, "pull_facts", None) or {}).items()
                       if repo_ == repo and (facts.get("issue") == number or number_ == pr))
        if "narrow" in card.get("moves", ()):
            # What a narrow is held on is exactly the issue branch's open pull requests, whatever their base (the tick
            # leaves one on another base out of `pull_facts`): read as `unstick_move` reads them, one call a card.
            # A failed read raises: the card is offered later, never on a state that would read as a change.
            pulls = sorted((int(p.get("number") or 0), str(p.get("updated_at") or ""), bool(p.get("draft")), str((p.get("head") or {}).get("sha") or ""))
                           for p in self.gh.pulls_for_branch(self.org, repo, markers.branch_for(number), state="open"))
        comments = item.get("comments")
        state = {"pr": pr, "pulls": pulls, "comments": comments if isinstance(comments, int) and not isinstance(comments, bool) else None,
                 "epoch": card.get("epoch") or ""}
        return hashlib.sha256(json.dumps(state, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()[:16]

    def reviews_known(self, repo: str, issue: int) -> tuple[int, int] | None:
        """The review count as `reviews_used` gives it, from what this tick
        already holds (its scope read, the Reviews ledger, the lead's one
        reset), never a GitHub call: a person's own reset line is not seen.
        None when the scope was not read this tick. Words for the lead; the
        tick counts again before any move."""
        if (repo, issue) not in getattr(self, "_verdict_scopes", {}):
            return None
        cap = self.cfg.limit("max_reviews_per_ticket")
        return reviewcap.used(self.verdicts(repo, issue), repo, issue, self.unstick_reset_at(repo, issue)), cap

    def stuck_over_day(self) -> int:
        """The ladder's measure (to none over a week): open tickets
        and pull requests whose stuck label went on more than a day ago, by
        their events (2 Dec 2026: counting by a ticket's own updated time read
        0 while 25 were stuck, each touched since). At most STUCK_READS read a
        tick; one that cannot be read is not counted."""
        stuck = self.cfg.label("stuck")
        targets = sorted({(repo, number) for repo, items in self.open_issues.items() for number, item in items.items() if stuck in _labels(item)}
                         | {(repo, pr) for (repo, _issue), pr in self.stuck_pulls.items()})
        old = 0
        for repo, number in targets[:STUCK_READS]:
            try:
                events = self.gh.issue_events(self.org, repo, number)
            except GitHubError:
                continue
            times = [e.get("created_at") for e in events if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == stuck]
            try:
                on = max(markers.parse_time(t) for t in times if t) if times else None
            except (TypeError, ValueError):
                on = None
            old += on is not None and self.now - on > timedelta(days=1)
        return old

    def unstick_report(self) -> dict | None:
        """For the status feed and the founders' brief: the lead's moves of
        the last 24 hours, counted by move, a `notice` when the number is
        unusual (most of the day's allowance used, or ten resets or more: a
        notice, never a cap), and what it gave up on in the last 7 days."""
        if self.unstick_policy is None:
            return None
        lines = self.unstick_ok()
        day = [l for l in lines if self.now - l["at"] < timedelta(days=1)]
        mine = [a for a in self.actions if a["type"] == "unstick"]
        counts = {m: len([l for l in day if l["move"] == m]) + len([a for a in mine if a["move"] == m]) for m in unstick.MOVES}
        gave_up = [{"card": l["card"], "why": l["why"], "at": markers.iso(l["at"])} for l in lines
                   if l["move"] == "drop" and not l["refile"] and not l["home"] and l["title"] and self.now - l["at"] < timedelta(days=7)]
        # VECTOR's own moves and resets, for the notice: the ladder's rungs are the tick's (agentlib/ladder.py).
        lead_day = [l for l in day if l.get("request")]
        resets = len([l for l in lead_day if l["reset"]]) + len([a for a in mine if a["reset"] and a.get("request_id")])
        total = len(lead_day) + len([a for a in mine if a.get("request_id")])
        notice = (f"VECTOR moved {total} stopped tickets in a day, near its allowance of {self.unstick_policy.per_day}" if total * 5 >= self.unstick_policy.per_day * 4
                  else f"VECTOR reset {resets} tickets' review counts in a day" if resets >= 10 else None)
        if notice:
            self.warnings.append(f"unusual: {notice}")
        old = self.stuck_over_day()
        return {"day": counts, "resets_day": resets, "notice": notice, "gave_up": gave_up[-20:], "stuck_over_day": old,
                # For the lead: after this long, an undecided question goes ahead on the ghost's own pick.
                "pick_after_hours": getattr(self.unstick_policy, "pick_after_hours", 2)}

    def handle_unstick(self) -> None:
        if self.unstick_policy is None:
            for request in self.unstick_requests:
                self.unstick_answer(request, "off")
            return
        self.free_own_stops()
        self.free_own_pull_stops()
        # The hand-off ladder first (agentlib/ladder.py): what climbs by code this tick is not offered.
        self.ladder_pass()
        for request in self.unstick_requests:
            self.unstick_check(request)
        self.close_answered()
        self.hand_leftovers()
        self.offer_old_leftovers()
        self.refused_notice()
        self.unstick_offer()

    def close_answered(self) -> None:
        """A ghost asked VECTOR what to do with its ticket, and VECTOR chose the option that closes it (its id is `close`,
        parking.py): the ticket is closed as not planned, by the lead's drop and under its rules (docs/lead.md, "What a
        drop never closes"). 2026-12-23: the run could only stop, so its ticket was marked stuck and went back to VECTOR
        as a new problem (Q-443, Q-438). Only the ticket's last run's question, with no move of VECTOR's since."""
        asked: dict = {}
        said = [(markers.parse_time(found["at"]), number, found) for number, found in self.questions.items() if found.get("close") and found["by"] == "lead" and found["at"]]
        for at, number, found in sorted(said, key=lambda entry: entry[:2], reverse=True)[:CLOSE_READS]:
            if self.now - at > CLOSE_ANSWER_DAYS:
                break
            about: list = []
            if not self.run_ok(found["run"], ("work.yml",), match=lambda parsed: about.append(parsed) or parsed["kind"] == "work", line=False) or not about:
                continue
            repo, issue = about[0]["repo"], about[0]["issue"]
            labels = _labels((self.open_issues.get(repo) or {}).get(issue) or {})
            began = [line["at"] for line in self.run_lines if (line["repo"], line["issue"], line["kind"]) == (repo, issue, "start") and line["at"]]
            moved = [line["at"] for line in self.unstick_ok() if line["card"] == f"{repo}#{issue}"]
            if labels & {self.cfg.label("stuck"), self.cfg.label("blocked")} and all(when <= at for when in (*began, *moved)):
                asked.setdefault(f"{repo}#{issue}", number)
                self.close_asked.add((repo, issue))
        cards = self.unstick_cards(wanted=set(asked)) if asked else {}
        for card_id, card in cards.items():
            fields = {"why": f"Its ghost asked what to do with it (Q-{asked[card_id]}), and VECTOR chose to close this ticket. The ghost's reason is in its last comment.",
                      "title": "", "done_when": ""}
            if "drop" in card["moves"] and not card["kept"] and not self.drop_problem(card, fields) \
                    and not any(a["type"] == "unstick" and a["card"] == card_id for a in self.actions):
                self.unstick_move(card, "drop", fields, "")

    def ended_notes(self, repo: str, number: int, days: int) -> list:
        """The hand-on notes of a ticket's attempts of the last `days`, oldest first, from the Reviews ledger the tick read."""
        cache = self.__dict__.setdefault("_handoffs", None)
        if cache is None:
            cache = self._handoffs = handoffnote.entries(self.review_comments or [], ACTIONS_BOT)
        since = markers.iso(self.now - timedelta(days=days))
        return [{**entry["note"], "at": entry["created_at"]} for entry in cache if entry["repo"] == repo and entry["issue"] == number and entry["created_at"] >= since]

    def free_own_stops(self) -> None:
        """Starts each ticket again that the engine stopped by a fault of its
        own this engine no longer has (agentlib/ownstops.py; docs/lead.md, "A
        stop that was the engine's own fault"): once ever, by the engine's own
        record of the refusal. Left as it is: a stop a person set or wrote
        under, a question still open, a file or a line it waits for, an open
        pull request, and the owner's kind of ticket."""
        stuck, blocked = self.cfg.label("stuck"), self.cfg.label("blocked")
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        moved = {line["card"] for line in [*self.unstick_lines, *getattr(self, "unstick_marks", [])] if line["move"] in ("freed", "unreadable")}
        reads = 0
        for repo, number in self.in_turn((repo, number) for repo, items in self.open_issues.items() for number in items):
            item = self.open_issues[repo][number]
            labels, card = _labels(item), f"{repo}#{number}"
            if not labels & {stuck, blocked} or mergequeue.LAB_LABEL in labels or card in moved or self.stuck_pulls.get((repo, number)) \
                    or self.cfg.label("working") in labels or (repo, number) in self.active_work:
                continue
            if (blocked in labels and self.unstick_hints.get((repo, number)) != "blocked") or (repo, number) in self.needs_file_holds or (repo, number) in self.cannot_pass_holds:
                continue
            why, note = ownstops.stopped_by(self.ended_notes(repo, number, handoffnote.CARRY_DAYS))
            if not why or groom_mod.waits_on(str(item.get("body") or "")) and self.parked_on(item.get("body"), repo, number):
                continue
            if policy.triage is not None and triage.stuck_lane(policy, self.keep_kind(repo, number), item.get("title") or "", repo)[0] == triage.OWNER:
                continue
            if reads >= OWN_STOPS:
                return
            reads += 1
            try:
                if self.held_by_more(repo, number, labels & {stuck, blocked}, note) or why == "moved" and labgate.sent_back(self.gh, self.cfg, repo, number) is None:
                    continue
                task = tasks.read(self.gh, self.cfg, repo, self.issue_now(repo, number), self.now, self.tracker_vouch(repo, number)).fingerprint
            except GitHubError as error:
                self.warnings.append(f"{card}: whether the system's own fault stopped it could not be read ({error.status}); read again next tick")
                continue
            self.free_stop(card, repo, number, 0, why, task, labels)

    def free_own_pull_stops(self) -> None:
        """The same for a pull request, by the words it was stopped with
        (agentlib/ownstops.py `conflict` and `unread`). The next tick starts
        what it was due: the rebase, or its review."""
        stuck = self.cfg.label("stuck")
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        moved = {line["card"] for line in [*self.unstick_lines, *getattr(self, "unstick_marks", [])] if line["move"] in ("freed", "unreadable")}
        reads = 0
        for repo, issue in self.in_turn(self.stuck_pulls):
            number, card, item = self.stuck_pulls[(repo, issue)], f"{repo}#{issue}", (self.open_issues.get(repo) or {}).get(issue)
            if item is None or card in moved or (repo, issue) in self.active_work or groom_mod.waits_on(str(item.get("body") or "")) and self.parked_on(item.get("body"), repo, issue):
                continue
            if policy.triage is not None and triage.stuck_lane(policy, self.keep_kind(repo, issue), item.get("title") or "", repo)[0] == triage.OWNER:
                continue
            if reads >= OWN_STOPS:
                return
            reads += 1
            try:
                said = self.stop_words(repo, number)
                why = "conflict" if ownstops.NO_CHECKS in said else "unread" if said.startswith(unstick.UNREVIEWED_WORDS) else ""
                if not why:
                    continue
                at = max(str(c.get("created_at") or "") for c in self.gh.comments(self.org, repo, number) if _login(c) == self.cfg.bot_login and str(c.get("body") or "") == said)
                pull = self.gh.pull(self.org, repo, number)
                sha = (pull.get("head") or {}).get("sha") or ""
                if why == "conflict":
                    due = (self.merge_known(repo, pull).get("mergeable") is False
                           and not self.gh.check_runs(self.org, repo, sha) and not self.gh.statuses(self.org, repo, sha))
                else:
                    ruled = self.unread_ruled_at(repo, issue)
                    due = (ruled is not None and ruled < markers.parse_time(at) and not self.dead_reviews(repo, number, issue, sha)
                           and not any(e.sha == sha and e.at and e.at > ruled for e in self.verdicts(repo, issue)))
                if not due or self.held_by_more(repo, number, {stuck}, {"at": at}):
                    continue
                task = tasks.read(self.gh, self.cfg, repo, self.issue_now(repo, issue), self.now, self.tracker_vouch(repo, issue)).fingerprint
            except GitHubError as error:
                self.warnings.append(f"{card}: whether pull request #{number} was stopped by the system's own fault could not be read ({error.status}); read again next tick")
                continue
            self.free_stop(card, repo, issue, number, why, task, _labels(item))

    def free_stop(self, card: str, repo: str, issue: int, pr: int, why: str, task: str, labels) -> None:
        """One such ticket, or its pull request (`pr`), started again as it is."""
        self.freed.add((repo, issue))
        fields = {"why": FREED_WHY[why], "done_when": "", "title": "", "task_card": card, "task_at": markers.iso(self.now), "task_hash": task}
        self.act("unstick", f"{card} was stopped by a fault of the system's own that is mended", repo=repo, number=pr or issue, issue=issue, card=card,
                 klass="own_stop", move="freed", reset=False, where="pr" if pr else "issue", pr=pr, request_id="", fields=fields, refile=None, gave_up=False, writer="",
                 labels=sorted(label for label in labels if isinstance(label, str)), line=unstick.words("freed", fields))

    def held_by_more(self, repo: str, number: int, stops: set, note: dict) -> bool:
        """Does anything but that refusal hold this ticket: a stop label the
        bot did not put on after it, a person's word since, or a question of
        the ticket's last run that is still open?"""
        about = markers.iso(markers.parse_time(note["at"]) - timedelta(minutes=5))      # the finish job writes both, in either order
        events = self.gh.issue_events(self.org, repo, number)
        for name in stops:
            put_on = [e for e in events if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == name]
            if not put_on or (put_on[-1].get("actor") or {}).get("login") != self.cfg.bot_login or str(put_on[-1].get("created_at") or "") < about:
                return True
        if any(_login(c) != self.cfg.bot_login and not _login(c).endswith("[bot]") and str(c.get("created_at") or "") > note["at"] for c in self.gh.comments(self.org, repo, number)):
            return True
        parked = max((line for line in self.parked_lines if line["repo"] == repo and line["issue"] == number and line["at"] is not None
                      and markers.iso(line["at"]) >= note["at"]), key=lambda line: line["at"], default=None)
        # Answered "close": the ticket ends (`close_answered`).
        return parked is not None and (not parking.settled(self.parked_asker(parked), self.questions) or bool((self.questions.get(parked["question"]) or {}).get("close")))

    def refused_notice(self) -> None:
        """When the tick refuses REFUSED_ALERT or more of VECTOR's moves for
        their words in one tick, one line in the founders' channel (the
        `unstick_moves` notice, once a day): its tickets stay blocked while
        it does. A lead older than the engine is named as that, with what
        fixes it (2026-12-04 to 07: every narrow refused, 44 tickets blocked)."""
        if len(self.unstick_refused) < REFUSED_ALERT and not any(problem == unstick.OUTDATED_OPEN for _card, problem in self.unstick_refused):
            return                      # one `open` from an outdated lead is enough: no file opens until its image is pinned
        why = Counter(problem for _card, problem in self.unstick_refused).most_common(1)[0][0]
        cards = ", ".join(card for card, _problem in self.unstick_refused[:4])
        if why in (unstick.OUTDATED_LEAD, unstick.OUTDATED_OPEN):
            line = (f"The tick refused {len(self.unstick_refused)} of VECTOR's moves on stopped tickets: the lab's lead image is older "
                    f"than the engine. Pin a newer lead image ({cards})")
        else:
            line = f"The tick refused {len(self.unstick_refused)} of VECTOR's moves on stopped tickets ({why}): {cards}"
        self.notices.append({"kind": "unstick_moves", "date": self.now.astimezone(self.cfg.tz).date().isoformat(), "at": markers.iso(self.now),
                             "line": prompts.one_line(line, 160)})
