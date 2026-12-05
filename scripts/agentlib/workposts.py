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
  Messages lines     a ghost's message to another, in the open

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
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import ladder

__all__ = ["WINDOW_HOURS", "DAILY_HOUR", "posts_of", "status_post", "edges_of", "writers_of", "lines_of"]

WINDOW_HOURS = 6
DAILY_HOUR = 8
MAX_POSTS = 120
FINDINGS = 3
_REF = re.compile(r"([A-Za-z0-9._-]{1,100})#([0-9]{1,9})")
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


class Posts:
    """The posts of one tick, each once."""

    def __init__(self, ctx, registry, writers: dict, modules: dict, repo_line: dict, now: datetime):
        self.ctx, self.registry, self.writers, self.modules, self.repo_line, self.now = ctx, registry, writers, modules, repo_line, now
        self.out: list = []
        self.keys: set = set()
        self.since = now - timedelta(hours=WINDOW_HOURS)

    def recent(self, stamp) -> bool:
        at = _when(stamp)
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

    def add(self, key: str, kind: str, repo: str, issue, text: str, by: str | None, to: str | None = None, pr=None, renders=(),
            to_vector: bool = False, diff=None) -> None:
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
        if renders:
            post["renders"] = list(renders)[:4]
        if diff:
            post["diff"] = diff
        self.out.append(post)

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
        if kind == "attempt.started" and payload.get("workflow") == "work":
            mode = payload.get("mode")
            if payload.get("kind") == "handover":
                return
            if mode == "fix":
                self.add(key, "fixing", repo, issue, f"Back on {ref}: fixing what the review found.", writer)
            elif mode == "restart":
                self.add(key, "fixing", repo, issue, f"Starting {ref} over on a clean branch.", writer)
            elif (payload.get("number") or 1) > 1:
                self.add(key, "started", repo, issue, f"Starting {ref} again" + (f": {title}." if title else "."), writer)
            else:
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
            self.add(key, "pr", repo, issue, f"Opened PR #{pr}" + (f": {_one_line(payload.get('title'), 160)}." if payload.get("title") else "."),
                     writer, pr=pr)
        elif kind == "review.verdict":
            self.verdict(key, repo, issue, payload, writer)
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

    def verdict(self, key: str, repo: str, issue, payload: dict, writer: str | None) -> None:
        verdict, seat, pr = payload.get("verdict"), payload.get("reviewer"), payload.get("pr")
        reviewer = payload.get("ghost")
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
        if verdict == "approve":
            risk = payload.get("risk")
            text = f"{mention}approved {where}" + (f", {risk} risk." if risk in ("low", "medium", "high") else ".")
            if points:
                text += f" One thing to follow up: {_first_sentence(points[0].get('plain'), 200)}"
        else:
            found = [_first_sentence(p.get("plain"), 200) for p in points[:FINDINGS] if p.get("plain")]
            if found:
                text = (f"{mention}{len(points)} finding{'s' if len(points) != 1 else ''} on {where}: "
                        + " ".join(f"{n}) {f}" for n, f in enumerate(found, 1)))
            else:
                text = f"{mention}sent {where} back for changes."
        self.add(key, "review", repo, issue, text, reviewer, to=writer, pr=pr)

    def renders(self, events: list) -> None:
        """The run's pictures, one post a run: before and after first."""
        runs: dict = {}
        for event in events:
            payload = event.get("payload") or {}
            if (event.get("type") != "artifact.recorded" or not self.recent(event.get("occurred_at")) or not payload.get("repo")
                    or not str(payload.get("name") or "").lower().rsplit(".", 1)[-1] in ("png", "jpg", "jpeg", "webp", "gif")):
                continue
            runs.setdefault((payload["repo"], payload.get("issue"), payload.get("run_id"), (event.get("session") or {}).get("anchor")), []).append(payload)
        for (repo, issue, run, anchor), found in runs.items():
            found.sort(key=lambda p: {"before": 0, "after": 1}.get(p.get("state"), 2))
            renders = [{"key": p["key"], **({"state": p["state"]} if p.get("state") in ("before", "after", "other") else {}),
                        **({"caption": _one_line(p["caption"], 120)} if p.get("caption") else {})} for p in found[:4] if p.get("key")]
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
            elif move == "drop":
                self.add(key, "ruling", repo, issue, f"I dropped {ref}: {why}", None, to=writer)
            elif move in ("open", "needs_file"):
                self.add(key, "ruling", repo, issue, f"I opened the file {ref} needs: {why}", None, to=writer)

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
            self.add(_key("message", found.get("key")), "message", match.group(1), int(match.group(2)), words, sender, to=receiver)


def posts_of(ctx, events: list, plan: dict, registry, writers: dict, now: datetime, modules: dict | None = None, repo_line: dict | None = None) -> list:
    """The work posts of one tick's events and plan, at most MAX_POSTS."""
    posts = Posts(ctx, registry, writers, modules or {}, repo_line or {}, now)
    for event in sorted(events, key=lambda e: str(e.get("occurred_at") or "")):
        posts.event(event)
    posts.renders(events)
    posts.unstick(plan.get("unstick_lines") if isinstance(plan.get("unstick_lines"), list) else [])
    posts.messages(plan.get("ghost_messages") if isinstance(plan.get("ghost_messages"), list) else [])
    return posts.out[:MAX_POSTS]


def status_post(ctx, plan: dict, feed: dict | None, now: datetime, zone: str, company: str) -> dict | None:
    """VECTOR's daily status in General, once a day after DAILY_HOUR in the
    company's time zone: what moved, what is stuck and who has it, what
    needs a founder, and the tick's Ready tickets line. None before then or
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
    open_prs = len({ref(e) for e in working + waiting if e.get("pr")})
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
    return list(dict.fromkeys(complete))[:400], edges[:1000]
