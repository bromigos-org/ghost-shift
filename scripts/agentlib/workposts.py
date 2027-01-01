"""The ghosts' work as conversation in the company's channels
(docs/sessions.md, "Work in the channels"; the store's side is
sessions/channelwork.py).

After the session step sends a tick's events, it turns the same records into
short posts in each ticket's line channel, written as the ghost that did the
step (or as VECTOR), so a founder watches the work happen and the channel
never says something the card does not:

  attempt.started    a ghost starts a ticket, starts again, or comes back to fix
  contract.recorded  its plan: what done means
  a review start     a commit pushed to its pull request (the reviewers are on it)
  pr.opened          its pull request, with the diff's size when known
  review.verdict     the reviewer's findings or approval, addressed to the writer
  pr.merged          merged
  state.changed      stuck (who has it now), or closed some other way
  artifact.recorded  the run's pictures (the media kit's before and after)
  Unstick lines      the ladder's rungs and VECTOR's rulings, narrowings, drops
  a big plan         Planner · Owen's plan and Plan Reviewer · Lena's verdict
  Done-when checks   Verifier · Vera: live and holding, or what still fails
  a first start      VECTOR hands the ticket to its ghost in the open ("@Designer
                     · Diego brodec#12 is yours: it's a Designer job"),
                     then the ghost's own "Starting on" answers it
  Messages lines     a ghost's message to another, in the open
  handoff notes      a stopped attempt's hand-off: ref@commit, why, who next
  kept work          a refused attempt's hand-off: its commits kept, the
                     findings still open, and that the next attempt is a
                     fix round on them (`kept_lines`)

(A consult is posted by the account broker as it answers it, and a ghost's
own `report` by the store: sessions/channelwork.py.)

and, once a day after DAILY_HOUR in the company's time zone, VECTOR's short
status in General: what moved, what is stuck and who has it, what needs a
founder, and the tick's Ready tickets line.

Only what happened in the last WINDOW_HOURS posts, and nothing on a
backfill, so a first run or a restart never floods a channel. Each post's
key comes from its record's own key, so a post is made once however many
ticks send it; the store caps a ticket's posts an hour. Each post names the
ticket's tracker item (the store finds its line from the item's module) and,
for a ticket with no item, the line most of its repository's items are on.

Display only: no decision reads it. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import ladder, markers, whole

__all__ = ["WINDOW_HOURS", "DAILY_HOUR", "posts_of", "status_post", "edges_of", "edge_batches", "writers_of", "lines_of"]

WINDOW_HOURS = 6
# How old a ticket's first start may be for VECTOR's hand-out of it to still be said.
HAND_OUT_MINUTES = 60
# How old any start may be to be said at all: a tick that plans slowly brings one an hour late, and it is news still.
START_NEWS_HOURS = 2
DAILY_HOUR = 8
MAX_POSTS = 120           # a call (the store's limit); a tick's go in as many calls as they need
MAX_POSTS_BYTES = 480 * 1024                              # of a call; the broker takes 512 KiB
MAX_CARDS, MAX_EDGES, MAX_EDGES_BYTES = 400, 1000, 480 * 1024     # cards read whole, and edges, of a call (the store's limits)
# Until 2026-12-24 a tick sent the first 120 of the window's posts, the oldest, and the same again the next tick: in a busy
# company the hand-offs and rulings, listed last, were never said. What is from before this moment still goes the old way,
# so the first tick that sends them all does not say hours of them at once. From 2026-12-27 on nothing is that old.
WHOLE_SINCE = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
FINDINGS = 3
_REF = re.compile(r"([A-Za-z0-9._-]{1,100})#([0-9]{1,9})")
# A ticket's title as a message between ghosts names it (the store's sessions/channelwork.py `short_title`).
SHORT_TITLE = 56
_DANGLING = re.compile(r"(?:[\s,;:.(-]+(?:a|an|the|and|or|of|to|in|on|at|by|for|from|with|its|is|as|that|so|but|into|not|no))+$", re.I)
_REF_TAIL = re.compile(r"\s*\((?:[A-Z][A-Z0-9]{0,11}-[0-9]+|#[0-9]+)\)\s*$")
TOP_FILES = 3
WHO_WORDS = {"vector": "VECTOR has it now", "founder": "it needs a founder", "builder": "a builder has it", "reviewer": "the reviewers have it",
             "ghost": "its ghost is on it", "system": "it moves on by itself", "nobody": "nobody has it yet"}


def _key(*parts) -> str:
    return "w-" + hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:48]


def _when(stamp) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(stamp or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else None


def _one_line(text, most: int = 300) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= most else text[: most - 1].rsplit(" ", 1)[0] + "…"


def _first_sentence(text, most: int = 240) -> str:
    text = _one_line(text, 2000)
    found = re.match(r"(.+?[.!?])(\s|$)", text)
    return _one_line(found.group(1) if found else text, most)


def writers_of(ghost_events: list) -> dict:
    """{anchor: ghost id} from the session's `ghost.assigned` (no seat): the
    writer each ticket's posts are made as."""
    out = {}
    for event in ghost_events:
        payload = event.get("payload") or {}
        if event.get("type") == "ghost.assigned" and not payload.get("seat") and payload.get("id"):
            anchor = (event.get("session") or {}).get("anchor")
            if payload.get("assigned_by") == "handoff":
                out[anchor] = payload["id"]          # a hand-off: the new ghost writes it from now on
            else:
                out.setdefault(anchor, payload["id"])
    return out


def lines_of(ctx, events: list) -> tuple[dict, dict]:
    """({tracker item: its first module}, {repository: the module most of its
    tracked tickets are on}) from this run's `tracker.item` records."""
    modules = {}
    for event in events:
        payload = event.get("payload") or {}
        if event.get("type") == "tracker.item" and payload.get("item") and payload.get("modules"):
            modules[str(payload["item"])] = str(payload["modules"][0])
    counts: dict = {}
    for (repo, _issue), item in (getattr(ctx, "plane", {}) or {}).items():
        line = modules.get(str(item))
        if line:
            counts.setdefault(repo, {}).setdefault(line, 0)
            counts[repo][line] += 1
    repo_line = {repo: sorted(found.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] for repo, found in counts.items()}
    return modules, repo_line


def diff_words(summary) -> str:
    """A change in one short line from its `diff_summary` (agentlib/
    stepdiff.py): "4 files, +120 −30: a.py (+80 −10), b.py (+30), c.py
    (−5)" with the top TOP_FILES files by lines changed. '' without one."""
    if not isinstance(summary, dict):
        return ""
    totals = summary.get("totals") or {}
    files, added, removed = totals.get("files"), totals.get("added"), totals.get("removed")
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in (files, added, removed)) or not files:
        return ""

    def counts(a, r) -> str:
        return " ".join(part for part in (f"+{a}" if a else "", f"\u2212{r}" if r else "") if part)

    top = sorted((f for f in summary.get("files") or [] if isinstance(f, dict) and isinstance(f.get("path"), str)),
                 key=lambda f: -((f.get("added") or 0) + (f.get("removed") or 0)))[:TOP_FILES]
    named = ", ".join(f"{f['path'].rsplit('/', 1)[-1]}" + (f" ({c})" if (c := counts(f.get("added") or 0, f.get("removed") or 0)) else "") for f in top)
    return f"{files} file{'s' if files != 1 else ''}, {counts(added, removed) or 'no lines'}" + (f": {named}" if named else "")


class Posts:
    """The posts of one tick, each once."""

    def __init__(self, ctx, registry, writers: dict, modules: dict, repo_line: dict, now: datetime):
        self.ctx, self.registry, self.writers, self.modules, self.repo_line, self.now = ctx, registry, writers, modules, repo_line, now
        self.out: list = []
        self.keys: set = set()
        self.at: datetime | None = None     # when what is being said happened (`recent`)
        self.times: list = []               # that time of each post of `out`
        self.sent_back: dict = {}       # anchor: the ghost whose verdict this batch sent it back
        self.since = now - timedelta(hours=WINDOW_HOURS)

    def recent(self, stamp) -> bool:
        at = self.at = _when(stamp)
        return at is not None and self.since <= at <= self.now + timedelta(minutes=10)

    def callsign(self, ghost: str | None) -> str:
        if not ghost:
            return ""
        try:
            return self.registry.callsign(ghost) if self.registry is not None else ghost.upper()
        except Exception:  # noqa: BLE001  (a name in words, never a failure)
            return ghost.upper()

    def known(self, ghost) -> bool:
        return bool(ghost) and self.registry is not None and self.registry.known(ghost) and ghost != getattr(self.registry, "lead", "")

    def forge_link(self, repo: str, branch: str | None = None, head: str | None = None, mirror: bool = False) -> dict | None:
        """A link to work on the lab forge (business.yml `sessions.forge`):
        a ghost's branch in the repository's working copy (`<org>-work/
        <repo>`, lab-infra docs/forgejo.md, "Working copies"), or with
        `mirror` the pull request's branch in the forge's copy of GitHub;
        its commit when there is no branch. Only for the readers the
        business names (`audience`); None without a forge."""
        web = getattr(self.ctx, "forge_web", "") or ""
        if not web or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", repo or ""):
            return None
        owner = self.ctx.org if mirror else f"{self.ctx.org}-work"
        if branch and re.fullmatch(r"[A-Za-z0-9_./-]{1,120}", branch) and ".." not in branch:
            href, title = f"{web}/{owner}/{repo}/src/branch/{branch}", f"{branch} on the lab forge"
        elif head and re.fullmatch(r"[0-9a-f]{40}", head):
            href, title = f"{web}/{owner}/{repo}/commit/{head}", f"{head[:7]} on the lab forge"
        else:
            return None
        return {"kind": "forge", "href": href, "title": title[:80], "audience": getattr(self.ctx, "forge_readers", "owners") or "owners"}

    def add(self, key: str, kind: str, repo: str, issue, text: str, by: str | None, to: str | None = None, pr=None, renders=(),
            to_vector: bool = False, diff=None, extra=()) -> None:
        """One post about `repo#issue`, as the ghost `by` (VECTOR when None)."""
        if key in self.keys or not repo or not issue or not text:
            return
        if by is not None and not self.known(by):
            return
        anchor = self.ctx.anchor(repo, issue)
        if anchor is None:
            return
        self.keys.add(key)
        item = (getattr(self.ctx, "plane", {}) or {}).get((repo, int(issue)))
        line = self.modules.get(str(item)) if item else None
        url = self.ctx.issue_url(repo, issue)
        links = [{"kind": "ticket", "href": url, "title": f"{repo}#{int(issue)}"}] if url else []
        # A moved repository's ticket: its lab forge address for the forge's readers alone (an owner by default).
        owners = self.ctx.forge_link(repo, issue) if not url and hasattr(self.ctx, "forge_link") else None
        if owners:
            links.append(owners)
        # The ticket in its tracker (Plane's item, Linear's issue), from the tracker's own address (business.yml, the broker's web).
        tracked = (getattr(self.ctx, "trackers", {}) or {}).get((repo, int(issue)))
        if tracked and tracked.get("url"):
            links.append({"kind": "tracker", "href": tracked["url"], "title": tracked.get("ref") or "The tracker's item"})
        post = {"key": key, "by": {"kind": "ghost", "ghost": by} if by else {"kind": "vector"}, "kind": kind, "thread": f"{repo}#{int(issue)}",
                "text": _one_line(text, 2000), "anchor": anchor, "links": links,
                "ticket": {k: v for k, v in {"repo": repo, "issue": int(issue), "title": _one_line(self.ctx.titles.get((repo, int(issue))), 120) or None,
                                             "url": url}.items() if v}}
        if line or self.repo_line.get(repo):
            post["line"] = line or self.repo_line[repo]
        if item and re.fullmatch(r"[0-9a-f-]{36}", str(item)):
            post["item"] = str(item)
        if to and self.known(to) and to != by:
            post["to"] = {"kind": "ghost", "ghost": to}
        elif to_vector:
            post["to"] = {"kind": "vector"}
        if pr:
            pr_url = self.ctx.pull_url(repo, pr)
            post["pr"] = {"number": int(pr), **({"url": pr_url} if pr_url else {})}
            if pr_url:
                links.append({"kind": "pr", "href": pr_url, "title": f"PR #{int(pr)}"})
            elif hasattr(self.ctx, "forge_link") and (owners := self.ctx.forge_link(repo, pr, "pull")):
                links.append(owners)
        for link in extra:
            if link and link.get("href") and not any(link["href"] == other["href"] for other in links):
                links.append(link)
        if renders:
            post["renders"] = list(renders)[:4]
        if diff:
            post["diff"] = diff
        self.out.append(post)
        self.times.append(self.at)

    # -- from the store's records ------------------------------------------

    def event(self, event: dict) -> None:
        kind, payload = event.get("type"), event.get("payload") or {}
        repo, issue = payload.get("repo"), payload.get("issue")
        if not self.recent(event.get("occurred_at")) or not repo or not issue:
            return
        anchor = (event.get("session") or {}).get("anchor")
        writer = self.writers.get(anchor)
        ref, key = f"{repo}#{issue}", _key(kind, (event.get("source") or {}).get("key"))
        title = self.ctx.titles.get((repo, int(issue)))
        if kind == "attempt.started" and self.now - _when(event.get("occurred_at")) > timedelta(hours=START_NEWS_HOURS):
            # A start heard of late is on its card at its own time, and no news to anybody: a day of them came at once
            # when the ledger's lines without a comment were told again (2026-12-25).
            return
        if kind == "attempt.started" and payload.get("workflow") == "work":
            mode = payload.get("mode")
            if payload.get("kind") == "handover":
                return
            if mode == "fix":
                # Said to the reviewer who sent it back (docs/ghosts.md, "In the channels").
                back = self.sent_back.get(anchor) or self.gate_of(anchor)
                mention = f"@{self.callsign(back)} " if self.known(back) and back != writer else ""
                self.add(key, "fixing", repo, issue, f"{mention}Back on {ref}: fixing what the review found.", writer, to=back)
            elif mode == "restart":
                self.add(key, "fixing", repo, issue, f"Starting {ref} over on a clean branch.", writer)
            elif (payload.get("number") or 1) > 1:
                self.add(key, "started", repo, issue, f"Starting {ref} again" + (f": {title}." if title else "."), writer)
            else:
                # The lead hands it out in the open first (docs/ghosts.md, "In the channels"): the thread's root is
                # VECTOR naming the ghost the ticket needs, and the ghost's start answers it.
                # Only while the start is news: the batch that first carried these posts handed out 13 tickets
                # started hours before, some closed since (2026-12-17).
                started = _when(event.get("occurred_at"))
                if self.known(writer) and started is not None and self.now - started <= timedelta(minutes=HAND_OUT_MINUTES):
                    job = str(((getattr(self.registry, "ghosts", {}) or {}).get(writer) or {}).get("job") or "")
                    need = f": it's {'an' if job[0] in 'AEIOU' else 'a'} {job} job" if job and writer != "builder" else ""
                    self.add(_key("assigned", key), "ruling", repo, issue, f"@{self.callsign(writer)} {ref} is yours{need}." + (f" {title}." if title else ""),
                             None, to=writer)
                self.add(key, "started", repo, issue, f"Starting on {ref}" + (f": {title}." if title else "."), writer)
        elif kind == "attempt.started" and payload.get("workflow") == "review" and payload.get("sha"):
            self.add(key, "step", repo, issue, f"Pushed {str(payload['sha'])[:7]} to PR #{payload.get('pr')}; the reviewers are on it.", writer,
                     pr=payload.get("pr"))
        elif kind == "contract.recorded":
            done = _first_sentence(payload.get("done_means"), 400)
            if done:
                lead = "My plan for" if payload.get("kind") != "amended" else "I changed my plan for"
                self.add(key, "plan", repo, issue, f"{lead} {ref}: done means {done}", writer)
        elif kind == "pr.opened":
            pr = payload.get("pr")
            change = diff_words(payload.get("diff_summary"))
            pr_url = self.ctx.pull_url(repo, pr)
            self.add(key, "pr", repo, issue, f"Opened PR #{pr}" + (f": {_one_line(payload.get('title'), 160)}." if payload.get("title") else ".")
                     + (f" {change}." if change else ""), writer, pr=pr,
                     extra=[{"kind": "diff", "href": f"{pr_url}/files", "title": "The whole diff on GitHub"} if pr_url and change else None,
                            self.forge_link(repo, markers.branch_for(issue), mirror=True)])
        elif kind == "review.verdict":
            self.verdict(key, repo, issue, payload, writer, anchor)
        elif kind == "pr.merged":
            pr = payload.get("pr")
            self.add(key, "merged", repo, issue, f"Merged PR #{pr}: {ref} is done." + (f" {_one_line(title, 160)}." if title else ""), writer, pr=pr)
        elif kind == "state.changed":
            held = payload.get("held") or {}
            if payload.get("lane") in ("needs_you", "lead"):
                who = WHO_WORDS.get(held.get("who"), "")
                text = f"Stuck on {ref}: {_one_line(payload.get('plain') or payload.get('phrase'), 200)}" + (f" ({who})." if who else "")
                self.add(key, "stuck", repo, issue, text, writer, to_vector=held.get("who") == "vector")
            elif payload.get("lane") == "done" and str(payload.get("phrase") or "").startswith("Closed"):
                self.add(key, "closed", repo, issue, f"{ref}: {_one_line(payload.get('plain'), 200)}", writer)

    def gate_of(self, anchor) -> str | None:
        """The gate seat's ghost of a session (the resolver's own seats), for
        whom a fix round answers when this batch holds no verdict."""
        try:
            seats = self.registry.review(getattr(self.ctx, "tenant", ""), anchor) if self.registry is not None and anchor else {}
        except Exception:  # noqa: BLE001  (display only)
            return None
        return (seats.get("gate") or {}).get("id")

    def verdict(self, key: str, repo: str, issue, payload: dict, writer: str | None, anchor=None) -> None:
        verdict, seat, pr = payload.get("verdict"), payload.get("reviewer"), payload.get("pr")
        reviewer = payload.get("ghost")
        if verdict == "request_changes" and reviewer and anchor:
            self.sent_back[anchor] = reviewer
        points = [p for p in payload.get("points") or [] if isinstance(p, dict) and p.get("status") != "fixed" and p.get("severity") in ("blocking", "should")]
        points.sort(key=lambda p: 0 if p.get("severity") == "blocking" else 1)
        where = f"PR #{pr}" if pr else f"{repo}#{issue}"
        mention = f"@{self.callsign(writer)} " if writer else ""
        if seat == "checks":
            if verdict == "request_changes":
                first = _first_sentence((points[0] if points else {}).get("plain") or "", 200)
                self.add(key, "review", repo, issue, f"The checks sent {where} back" + (f": {first}" if first else "."), writer, pr=pr)
            return
        if not reviewer or verdict not in ("approve", "request_changes"):
            return
        # The round's own change (the gate's verdict carries it: session_tick.py `round_diffs`).
        change = diff_words(payload.get("diff_summary"))
        sha = str(payload.get("sha") or "")
        commit = f"{self.ctx.server}/{self.ctx.org}/{repo}/commit/{sha}" if change and re.fullmatch(r"[0-9a-f]{40}", sha) else None
        extra = [{"kind": "diff", "href": commit, "title": f"What round {payload.get('round') or ''} changed".replace("  ", " ")} if commit else None,
                 self.forge_link(repo, head=sha, mirror=True) if commit else None]
        round_words = f" This round: {change}." if change else ""
        if verdict == "approve":
            risk = payload.get("risk")
            text = f"{mention}approved {where}" + (f", {risk} risk." if risk in ("low", "medium", "high") else ".")
            if points:
                text += f" One thing to follow up: {_first_sentence(points[0].get('plain'), 200)}"
            text += round_words
        else:
            found = [_first_sentence(p.get("plain"), 200) for p in points[:FINDINGS] if p.get("plain")]
            if found:
                text = (f"{mention}{len(points)} finding{'s' if len(points) != 1 else ''} on {where}: "
                        + " ".join(f"{n}) {f}" for n, f in enumerate(found, 1)))
            else:
                text = f"{mention}sent {where} back for changes."
            text += round_words
        self.add(key, "review", repo, issue, text, reviewer, to=writer, pr=pr, extra=extra)

    def renders(self, events: list) -> None:
        """The run's pictures, one post a run: before and after first."""
        runs: dict = {}
        made: dict = {}                     # when each run's newest picture was
        for event in events:
            payload = event.get("payload") or {}
            if (event.get("type") != "artifact.recorded" or not self.recent(event.get("occurred_at")) or not payload.get("repo")
                    or not str(payload.get("name") or "").lower().rsplit(".", 1)[-1] in ("png", "jpg", "jpeg", "webp", "gif")):
                continue
            which = (payload["repo"], payload.get("issue"), payload.get("run_id"), (event.get("session") or {}).get("anchor"))
            runs.setdefault(which, []).append(payload)
            made[which] = self.at
        for (repo, issue, run, anchor), found in runs.items():
            found.sort(key=lambda p: {"before": 0, "after": 1}.get(p.get("state"), 2))
            renders = [{"key": p["key"], **({"state": p["state"]} if p.get("state") in ("before", "after", "other") else {}),
                        **({"caption": _one_line(p["caption"], 120)} if p.get("caption") else {})} for p in found[:4] if p.get("key")]
            self.at = made.get((repo, issue, run, anchor))
            pair = {p.get("state") for p in found} >= {"before", "after"}
            text = "Before and after:" if pair else "What it looks like now:"
            captions = [r.get("caption") for r in renders if r.get("caption")]
            if captions:
                text += " " + "; ".join(captions[:2]) + "."
            self.add(_key("renders", repo, issue, run), "step", repo, issue, text, self.writers.get(anchor), renders=renders)

    # -- from the plan -----------------------------------------------------

    def unstick(self, lines: list) -> None:
        """The ladder's rungs (the tick's own) and VECTOR's moves on stopped
        tickets, from the Unstick ledger's recent lines."""
        for found in lines or []:
            match = _REF.fullmatch(str(found.get("card") or ""))
            if not match or not self.recent(found.get("at")):
                continue
            repo, issue = match.group(1), int(match.group(2))
            writer = self.writers.get(self.ctx.anchor(repo, issue))
            ref, move, why = f"{repo}#{issue}", found.get("move"), _one_line(found.get("why"), 400)
            key = _key("unstick", found.get("card"), found.get("run"), move, found.get("at"))
            vector_move = bool(found.get("request"))
            family = ladder.FAMILY_WORDS.get(found.get("writer") or "", "")
            if move == "again" and not vector_move:
                self.add(key, "handoff", repo, issue, f"I stopped on {ref}: {why} Trying once more with the reviewer's findings (rung 1 of 4).", writer)
            elif move == "writer" and not vector_move:
                new, old = found.get("ghost") or "", found.get("from_ghost") or ""
                if self.known(new) and new != old:
                    # Another family is another ghost: the one that stopped hands it to the one that takes it.
                    text = f"@{self.callsign(new)}, handing you {ref}" + (f" ({family} takes the branch)" if family else "") + f": {why} (rung 2 of 4)"
                    self.add(key, "handoff", repo, issue, text, old if self.known(old) else None, to=new)
                else:
                    text = (f"Handing {ref} to the {family} writer with my notes: {why}" if family else f"Handing {ref} to a writer of another model: {why}")
                    self.add(key, "handoff", repo, issue, text + " (rung 2 of 4)", writer)
            elif move == "builder":
                self.add(key, "handoff", repo, issue, f"{ref} goes to a builder with the whole trail: every ghost and model the ladder tried stopped "
                                                      "(rung 4 of 4).", None)
            elif move == "rule":
                self.add(key, "ruling", repo, issue, f"{'@' + self.callsign(writer) + ' ' if writer else ''}my ruling on {ref}: {why} Start again "
                                                     "with that.", None, to=writer)
            elif move == "narrow":
                self.add(key, "ruling", repo, issue, f"{'@' + self.callsign(writer) + ' ' if writer else ''}I narrowed {ref}: {why}", None, to=writer)
            elif move == "writer":
                self.add(key, "ruling", repo, issue, f"I handed {ref} to the {family or 'other'} writer: {why}", None, to=writer)
            elif move == "look":
                self.add(key, "ruling", repo, issue, f"{'@' + self.callsign(writer) + ' ' if writer else ''}read the lab's own log for {ref}: {why}", None, to=writer)
            elif move == "drop":
                self.add(key, "ruling", repo, issue, f"I dropped {ref}: {why}", None, to=writer)
            elif move in ("open", "needs_file"):
                self.add(key, "ruling", repo, issue, f"I opened the file {ref} needs: {why}", None, to=writer)

    def kept(self, lines: list) -> None:
        """A refusal is never a dead end (2026-12-12): when an attempt's fix
        rounds ran out and its work was kept, its ghost hands it on in the
        ticket's thread: where the commits are, what the reviewer still asks
        (at most FINDINGS, numbered), and that the next attempt carries them
        on as a fix round instead of starting over."""
        for found in lines or []:
            repo, issue = found.get("repo"), found.get("issue")
            if not repo or not issue or not self.recent(found.get("at")) or not re.fullmatch(r"[0-9a-f]{40}", str(found.get("head") or "")):
                continue
            ref = f"{repo}#{int(issue)}"
            open_points = [_first_sentence(text, 200) for text in found.get("open") or [] if text][:FINDINGS]
            asks = (" The reviewer still asks: " + " ".join(f"{n}) {text}" for n, text in enumerate(open_points, 1))) if open_points else ""
            text = (f"Handing {ref} on: my commits are kept at {found['head'][:7]}." + asks
                    + " The next attempt carries them on as a fix round and answers these first, instead of starting over.")
            self.add(_key("kept", repo, issue, found.get("run"), found.get("head")), "handoff", repo, issue, text,
                     self.writers.get(self.ctx.anchor(repo, issue)))

    def work_title(self, repo: str, issue) -> str:
        """A ticket's title as a message names it: without its number, cut at a word."""
        text = _REF_TAIL.sub("", _one_line(self.ctx.titles.get((repo, int(issue))), 300) or "").rstrip(" .:;,")
        if len(text) <= SHORT_TITLE:
            return text
        return _DANGLING.sub("", text[:SHORT_TITLE + 1].rsplit(" ", 1)[0].rstrip(" .:;,-(")).rstrip(" .:;,-(") + "\u2026"

    def work_at(self, anchor) -> str:
        """The title of the ticket a session's anchor stands for, or ''."""
        return next((self.work_title(repo, issue) for repo, issue in self.ctx.titles if anchor and self.ctx.anchor(repo, issue) == anchor), "")

    def messages(self, lines: list) -> None:
        """A ghost's message to another (the Messages ledger), in the open,
        in the thread of the ticket it is about."""
        for found in lines or []:
            match = _REF.fullmatch(str(found.get("target") or ""))
            if not match or not self.recent(found.get("at")):
                continue
            sender, receiver = found.get("from"), found.get("to")
            text = _one_line(found.get("text"), 500)
            if not text or not self.known(sender):
                continue
            lead = {"question": "a question", "handoff": "a hand-over", "fyi": "for you"}.get(found.get("kind"), "")
            words = f"@{self.callsign(receiver)} " + (f"({lead}) " if lead else "") + text
            own = self.work_at(found.get("from_anchor")) if sender == receiver else None
            theirs = self.work_title(match.group(1), int(match.group(2)))
            if own and theirs:
                # The same ghost on both tickets: told apart by the work each is on, as the store's own (channelwork.work_named).
                name, verb = self.callsign(sender).rsplit(" \u00b7 ", 1)[-1], {"question": "asks", "handoff": "hands over to"}.get(found.get("kind"), "tells")
                words, receiver = f"{name}, on {own}, {verb} {name}, on {theirs}: {text}", None
            self.add(_key("message", found.get("key")), "message", match.group(1), int(match.group(2)), words, sender, to=receiver)

    def plans(self, reviews: list) -> None:
        """A big ticket's plan (the size check held its first start for it,
        agentlib/sizeplan.py `plan_gate`) as Planner · Owen's, and its review
        as Plan Reviewer · Lena's, to the planner, in the ticket's thread."""
        planner = self.registry.for_role("planner") if self.registry is not None and hasattr(self.registry, "for_role") else None
        reviewer = self.registry.for_role("plan_reviewer") if self.registry is not None and hasattr(self.registry, "for_role") else None
        for found in reviews or []:
            repo, issue = found.get("repo"), found.get("issue")
            if not repo or not isinstance(issue, int) or not self.recent(found.get("at")):
                continue
            ref = f"{repo}#{issue}"
            done = _first_sentence(found.get("done_when"), 400)
            if done and self.known(planner):
                self.add(_key("plan", found.get("key")), "plan", repo, issue, f"The plan for {ref} before its first start: done means {done}", planner)
            verdict = str(found.get("verdict") or "").lower()
            said = {"agree": "the plan holds", "disagree": "the plan has a gap"}.get(verdict)    # sizecheck.TRIAL_VERDICTS
            reason = _first_sentence(found.get("reason"), 300)
            if said and self.known(reviewer):
                mention = f"@{self.callsign(planner)} " if self.known(planner) else ""
                self.add(_key("plan-review", found.get("key")), "review", repo, issue, f"{mention}{said} for {ref}" + (f": {reason}" if reason else "."),
                         reviewer, to=planner)

    def verified(self, shipping: list) -> None:
        """Each merge's Done-when check (the planner's Shipping, the feed's
        `shipping`) as Verifier · Vera's, to the ghost that wrote the change:
        live and holding, or what still fails. Only a merge of the last
        WINDOW_HOURS * 8, so a first run never floods a thread."""
        verifier = self.registry.for_role("verifier") if self.registry is not None and hasattr(self.registry, "for_role") else None
        if not self.known(verifier):
            return
        for found in shipping or []:
            repo, issue, pr, step, check = found.get("repo"), found.get("issue"), found.get("pr"), found.get("step"), found.get("check")
            merged = _when(found.get("merged_at"))
            if not repo or not isinstance(issue, int) or not isinstance(pr, int) or merged is None or self.now - merged > timedelta(hours=WINDOW_HOURS * 8):
                continue
            self.at = merged
            anchor = self.ctx.anchor(repo, issue)
            writer = self.writers.get(anchor) if anchor else None
            mention = f"@{self.callsign(writer)} " if self.known(writer) else ""
            why = _first_sentence(found.get("why"), 240)
            if step == "live":
                holds = "its Done when holds there" if check == "passed" else "no Done-when check could run, so being live decides"
                self.add(_key("verified", repo, pr, "live"), "closed", repo, issue, f"{mention}{repo}#{issue} is live" + (f" ({why})" if why else "")
                         + f" and {holds}. Done.", verifier, to=writer, pr=pr)
            elif step == "check" and check == "failed":
                why = why if not why or why.endswith((".", "!", "?")) else why + "."
                self.add(_key("verified", repo, pr, "failed"), "note", repo, issue, f"{mention}{repo}#{issue} is live, but its Done when does not hold yet"
                         + (f": {why}" if why else ".") + " It stays open until it does.", verifier, to=writer, pr=pr)

    def handoffs(self, notes: list) -> None:
        """A stopped attempt's hand-off (its handoff note: agentlib/
        handoffnote.py, agentlib/stoppedwork.py), in the ticket's thread as
        the ghost that stopped, to the lead when it has a question."""
        for found in notes or []:
            repo, issue = found.get("repo"), found.get("issue")
            if not isinstance(repo, str) or not isinstance(issue, int) or not self.recent(found.get("at")):
                continue
            writer = self.writers.get(self.ctx.anchor(repo, issue))
            head = str(found.get("head") or "")
            extra = []
            if found.get("forge"):
                extra.append(self.forge_link(repo, str(found["forge"])))
            elif found.get("ref") and re.fullmatch(r"[0-9a-f]{40}", head) and getattr(self.ctx, "server", "") and getattr(self.ctx, "org", ""):
                # refs/ghost/... is not browsable on GitHub; its head commit is.
                extra.append({"kind": "commit", "href": f"{self.ctx.server}/{self.ctx.org}/{repo}/commit/{head}", "title": f"{head[:7]} on GitHub"})
            self.add(_key("handoff", repo, issue, found.get("run")), "handoff", repo, issue, handoff_text(f"{repo}#{issue}", found), writer,
                     to_vector=found.get("stop") == "blocked", extra=extra)


STOP_WORDS = {"quota": "out of plan room", "cap": "at my time, turn or token limit", "review": "the reviewer said no",
              "checks": "the checks refused my commits", "ci": "the checks stayed red", "signin": "a sign-in failed",
              "lost": "my run was lost", "tool": "the machine lacked a tool", "blocked": "I have a question", "stopped": "a person stopped me",
              "other": "I did not finish"}


def handoff_text(ref: str, found: dict) -> str:
    """The stopping ghost's hand-off in the ticket's thread, in one post:
    where the work is, why it stopped, what is left to whom."""
    why = STOP_WORDS.get(str(found.get("stop") or ""), "I did not finish")
    head = f" ({str(found.get('head') or '')[:7]})" if found.get("head") else ""
    if found.get("forge"):
        where = f"my work is on the lab forge's `{found['forge']}`{head}, not reviewed yet; the next attempt starts from it"
    elif found.get("ref"):
        where = f"my work is at `{found['ref']}`{head}, not reviewed yet; the next attempt starts from it"
    work = _one_line(found.get("work"), 200)
    if not found.get("forge") and not found.get("ref"):
        where = "I left no commits" if work.lower() in ("", "none") else ""
    text = f"Handing off {ref}: stopped ({why})" + (f"; {where}." if where else ".")
    if work and work.lower() != "none":
        text += f" Done: {work}"
    if found.get("next"):
        text += f" Left: {_one_line(found['next'], 240)}"
    if found.get("resume_after"):
        text += f" The plan has room again from {found['resume_after']}."
    return text


def posts_of(ctx, events: list, plan: dict, registry, writers: dict, now: datetime, modules: dict | None = None, repo_line: dict | None = None,
             feed: dict | None = None) -> list:
    """The work posts of one tick's events and plan (and the status feed's
    Shipping, for the Done-when checks), every one (WHOLE_SINCE)."""
    posts = Posts(ctx, registry, writers, modules or {}, repo_line or {}, now)
    for event in sorted(events, key=lambda e: str(e.get("occurred_at") or "")):
        posts.event(event)
    posts.renders(events)
    posts.unstick(plan.get("unstick_lines") if isinstance(plan.get("unstick_lines"), list) else [])
    posts.kept(plan.get("kept_lines") if isinstance(plan.get("kept_lines"), list) else [])
    posts.messages(plan.get("ghost_messages") if isinstance(plan.get("ghost_messages"), list) else [])
    posts.handoffs(plan.get("handoff_notes") if isinstance(plan.get("handoff_notes"), list) else [])
    posts.plans(plan.get("plan_reviews") if isinstance(plan.get("plan_reviews"), list) else [])
    posts.verified((feed or {}).get("shipping") if isinstance((feed or {}).get("shipping"), list) else [])
    told = [(post, at is not None and at < WHOLE_SINCE) for post, at in zip(posts.out, posts.times)]
    old = [post for post, before in told if before][:MAX_POSTS]
    return old + [post for post, before in told if not before]


def status_post(ctx, plan: dict, feed: dict | None, now: datetime, zone: str, company: str) -> dict | None:
    """VECTOR's daily status in General, once a day after DAILY_HOUR in the
    company's time zone: what moved, what is stuck and who has it, what
    needs a founder, each open pull request that waits (why, and since when),
    and the tick's Ready tickets line. None before then or
    without a feed."""
    if not isinstance(feed, dict):
        return None
    try:
        local = now.astimezone(ZoneInfo(zone))
    except (ValueError, ZoneInfoNotFoundError):
        local = now.astimezone(timezone.utc)
    if local.hour < DAILY_HOUR:
        return None
    from . import held as heldmod

    day_ago = now - timedelta(hours=24)

    def ref(entry) -> str:
        return f"{entry.get('repo')}#{entry.get('issue')}"

    merged = [e for e in feed.get("recent") or [] if isinstance(e, dict) and e.get("outcome") == "merged" and (_when(e.get("at")) or now) >= day_ago]
    working = [e for e in feed.get("working") or [] if isinstance(e, dict)]
    waiting = [e for e in feed.get("waiting") or [] if isinstance(e, dict)]
    stuck = [e for e in feed.get("needs_person") or [] if isinstance(e, dict) and e.get("triage_lane") != "owner"]
    founders = [e for e in feed.get("needs_person") or [] if isinstance(e, dict) and e.get("triage_lane") == "owner"]
    founders += [e for e in feed.get("proposed") or [] if isinstance(e, dict) and e.get("owner_level") is not False]
    open_prs = len({ref(e) for e in working + waiting + stuck + founders if e.get("pr")})
    lines = [f"Daily status for {company}, {local.strftime('%a %b')} {local.day}."]
    moved = f"Moved: {len(merged)} merged" + (f" ({', '.join(ref(e) for e in merged[:6])}{', …' if len(merged) > 6 else ''})" if merged else "")
    lines.append(moved + f", {len(working)} at work, {open_prs} pull request{'s' if open_prs != 1 else ''} open.")
    if stuck:
        parts = []
        for e in stuck[:6]:
            held = heldmod.for_entry("needs_person", e) or {}
            parts.append(f"{ref(e)} ({WHO_WORDS.get(held.get('who'), 'nobody has it yet')})")
        lines.append(f"Stuck: {len(stuck)}: " + "; ".join(parts) + ("; …" if len(stuck) > 6 else "") + ".")
    else:
        lines.append("Stuck: none.")
    if founders:
        lines.append(f"Needs a founder: {len(founders)}: " + "; ".join(f"{ref(e)} {_one_line(e.get('title'), 60)}" for e in founders[:5])
                     + ("; …" if len(founders) > 5 else "") + ".")
    else:
        lines.append("Needs a founder: nothing.")
    pulls = heldmod.held_pulls(plan)
    if pulls:
        # Each one by name, under its reason, with the day it began to wait: three waited, the oldest from 9 December, and this
        # post said "0 pull requests open" (2026-12-22).
        # The longest first; what the post (2000 characters at most) has no room for is counted, never cut mid-name.
        reasons, room = {}, 900
        for entry in pulls:
            day = _when(entry["since"])
            day = day.astimezone(local.tzinfo) if day else None
            said = entry["ref"] + (f" since {day.strftime('%b')} {day.day}" if day else "")
            room -= len(said) + 2 + (0 if entry["words"] in reasons else len(entry["words"]) + 4)
            if room < 0:
                break
            reasons.setdefault(entry["words"], []).append(said)
        left = len(pulls) - sum(len(refs) for refs in reasons.values())
        lines.append(f"Pull requests that wait: {len(pulls)}. " + "; ".join(f"{words}: {', '.join(refs)}" for words, refs in reasons.items())
                     + (f"; and {left} more, on the fleet's screen" if left else "") + ".")
    ready = (plan.get("ready_held") or {}).get("line") if isinstance(plan.get("ready_held"), dict) else None
    if ready:
        lines.append(f"Ready tickets: {_one_line(ready, 600)}")
    stamp = local.strftime("%Y%m%d")
    return {"key": f"status-{stamp}", "by": {"kind": "vector"}, "kind": "status", "thread": f"status#{stamp}", "text": "\n".join(lines)[:1990], "links": []}


def edges_of(ctx, plan: dict) -> tuple[list, list]:
    """(anchors read whole, edges) for the cards' edges (docs/sessions.md,
    "Card edges"): the plan's `card_edges` (a ticket's `waits-on:` lines, its
    split, a tracker item's blocked-by) and each open ticket's origin (a
    founders' call's line, the request it was filed for)."""
    edges, complete = [], []
    items = [i for i in ((plan.get("status") or {}).get("items") or []) if isinstance(i, dict) and not i.get("pull")]
    for item in items:
        anchor = ctx.anchor(item.get("repo"), item.get("number"))
        if anchor:
            complete.append(anchor)
            call = (getattr(ctx, "calls", {}) or {}).get((item.get("repo"), item.get("number")))
            if call:
                edges.append({"anchor": anchor, "kind": "origin", "to": {"kind": "call", "ref": str(call)[:120]}, "source": "call"})
            request = (getattr(ctx, "lead", {}) or {}).get((item.get("repo"), item.get("number")))
            if request:
                edges.append({"anchor": anchor, "kind": "origin", "to": {"kind": "request", "ref": f"lead:{request}"[:120]}, "source": "request"})
    for found in plan.get("card_edges") or []:
        if not isinstance(found, dict) or found.get("kind") not in ("waits_on", "blocks", "part_of") or not isinstance(found.get("to"), dict):
            continue
        if found.get("plane_item"):
            anchor = f"plane:{found['plane_item']}"
        else:
            anchor = ctx.anchor(found.get("repo"), found.get("issue")) if found.get("repo") and found.get("issue") else None
        to = found["to"]
        if not anchor or to.get("kind") not in ("ticket", "tracker") or not isinstance(to.get("ref"), str):
            continue
        other = {"kind": to["kind"], "ref": to["ref"][:120]}
        if to.get("repo") and to.get("issue"):
            other_anchor = ctx.anchor(to["repo"], to["issue"])
            if other_anchor:
                other["anchor"] = other_anchor
                title = ctx.titles.get((to["repo"], int(to["issue"])))
                if title:
                    other["title"] = _one_line(title, 120)
        elif to.get("item"):
            other["anchor"] = f"plane:{to['item']}"
        edges.append({"anchor": anchor, "kind": found["kind"], "to": other, "source": found.get("source") if found.get("source") in
                      ("plane", "linear", "issue", "split", "ladder") else "issue"})
    return list(dict.fromkeys(complete)), edges


def edge_batches(complete: list, edges: list) -> list[tuple[list, list]]:
    """(anchors read whole, edges) for each call to the store, within what
    it takes. The store takes off a card read whole every edge the call does
    not name, so a card's edges go with its name, in one call; one with more
    edges than a call takes goes without it, and that is said."""
    of: dict = {}
    for edge in edges:
        of.setdefault(edge["anchor"], []).append(edge)
    wanted = list(dict.fromkeys(complete))
    named = set(wanted)
    out: list = [([], [])]
    size = 0
    for anchor in [*wanted, *(a for a in of if a not in named)]:
        parts = whole.batches(of.get(anchor, []), MAX_EDGES, MAX_EDGES_BYTES) or [[]]
        if len(parts) > 1 and anchor in named:
            named.discard(anchor)
            whole.cut("a card's edges read whole (those that ended stay on it)", 0, 1)
        for part in parts:
            length = len(anchor) + 4 + sum(len(json.dumps(edge, separators=(",", ":"), ensure_ascii=True)) + 1 for edge in part)
            if len(out[-1][0]) >= MAX_CARDS or len(out[-1][1]) + len(part) > MAX_EDGES or (size and size + length > MAX_EDGES_BYTES):
                out.append(([], []))
                size = 0
            size += length
            out[-1][1].extend(part)
            if anchor in named:
                out[-1][0].append(anchor)
    return [batch for batch in out if batch[0] or batch[1]]
