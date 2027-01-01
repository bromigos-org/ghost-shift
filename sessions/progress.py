"""Larger pieces of work for the desktop's Progress (docs/sessions.md,
"Progress"): `GET /v1/progress` (the roll-up across the person's companies)
and `GET /v1/t/{tenant}/progress/{piece}` (one piece's page).

Part of the session store's image, beside stats.py and tracker.py. Standard
library only, and nothing of sessions.py: the store hands in the pool, the
companies with the person's role, and the clock.

A piece is the channels' own unit (channelwork.desktop_line): a tracker
**module**, else, for merged work no module holds, its **project** (the
repository). Everything comes from what the store already holds: the
tracker projection (modules, their items, each item's work session by its
`plane:<ref>` anchor), the sessions' pull requests, attempts and review
verdicts, the releases and deploys that carried a merge (sources.py), and
the company's goals. Nothing is estimated: a number the store cannot know
is null, never zero.

Highlights: what the highlights schedule wrote for the piece (`piece_highlight`,
migration 078; `moved` gives it the pieces that moved since, `save_highlights`
takes its words back), else the merged changes' own titles. Each cites the
pull requests it speaks of.

Owners and members only; each company read under its own row-level
security; an owners-only job's sessions are left out for a member. Display
only: no decision reads any of it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import overview
import sources
import stats
import tracker

__all__ = ["progress", "piece", "moved", "save_highlights", "PIECE_RE", "MIN_DAYS", "MAX_DAYS", "DEFAULT_DAYS", "BASIS"]

UTC = timezone.utc
MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 7, 90, 28
WORK_KINDS = stats.WORK_KINDS
# A piece's id, the `{piece}` of its page: `module:<project>:<module id>` or
# `project:<repository name>`. URL-safe as it stands.
PIECE_RE = re.compile(r"(module:[A-Z0-9]{1,12}:[0-9A-Za-z-]{1,64}|project:[A-Za-z0-9][A-Za-z0-9._-]{0,99})")
MAX_HIGHLIGHTS = 3
MAX_TEXT = 120
MAX_PIECES = 200
MAX_TICKETS = 200
MAX_CHANGES = 100
MAX_TIMELINE = 150
# A ticket in a parenthesis at a title's end, "" or "(#12)": not for a highlight.
_TAIL_IDS = re.compile(r"\s*\((?:[A-Z][A-Z0-9]{0,11}-[0-9]+|#[0-9]+)[^)]*\)\s*$")
_ANY_ID = re.compile(r"\b(?:[A-Z][A-Z0-9]{1,11}-[0-9]+|ses_[0-9a-z]{26}|[0-9a-f]{12,40})\b")
GROUP_LANE = {"completed": "done", "cancelled": "closed", "started": "working"}
# What the roll-up's and a piece page's merge numbers count, said with every
# answer (docs/sessions.md, "Progress"). A piece's merges are its whole
# history, not only its period: an older merge is kept on purpose, and one no
# release carried is counted with no release, never as shipped.
BASIS = {
    "merged": ("counts.merged and a piece's changes keep every merge of the piece's work, older ones from before the window "
               "included on purpose: a piece counts its whole history, not only its period. An older merge that no release or "
               "deploy carried is still counted, with release null; it is never called shipped"),
    "shipped": "the releases and deploys inside the window that carried one of the piece's merges",
}


def iso(moment: datetime | None) -> str | None:
    return stats.iso(moment)


def _words(text, most: int = MAX_TEXT) -> str | None:
    """A title as a highlight's words: no ticket ids, one line, at most `most`."""
    if not isinstance(text, str):
        return None
    text = _TAIL_IDS.sub("", " ".join(text.split()))
    text = _ANY_ID.sub("", text).strip(" -:;,")
    text = re.sub(r"\s{2,}", " ", text)
    if not text:
        return None
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


def _repo_name(payload: dict) -> str | None:
    found = stats.project_of(payload or {})
    name = found.rsplit("/", 1)[-1] if isinstance(found, str) else None
    return name if name and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", name) else None


def _number(payload: dict) -> int | None:
    pr = (payload or {}).get("pr")
    return pr if isinstance(pr, int) and not isinstance(pr, bool) else None


# How many local days a piece's burn-up covers (`merged_by_day`).
BURNUP_DAYS = 14


def merged_by_day(times: list, now: datetime, tz_name: str, days: int = BURNUP_DAYS) -> list:
    """`[{day, merged}]` for the last `days` days in the company's time zone,
    oldest first, today last: how many of a piece's changes merged on each
    (the desktop's burn-up on Progress). A day with none is 0."""
    zone = overview.zone(tz_name)
    today = now.astimezone(zone).date()
    first = today - timedelta(days=days - 1)
    counts: dict = {}
    for t in times:
        day = t.astimezone(zone).date()
        if first <= day <= today:
            counts[day] = counts.get(day, 0) + 1
    return [{"day": (today - timedelta(days=back)).isoformat(), "merged": counts.get(today - timedelta(days=back), 0)}
            for back in range(days - 1, -1, -1)]


# ------------------------------------------------------------------ what one company holds

class Company:
    """One company's pieces, read once under its row-level security."""

    def __init__(self, conn, tenant, role, now: datetime, since: datetime, hidden=frozenset()):
        self.slug, self.now, self.since = tenant.slug, now, since
        self.tz_name = stats.company_zone(conn, tenant)[0]
        found = tracker.entries(conn, tenant)
        self.has_tracker = bool(found["module"] or found["item"])
        self.modules = found["module"]
        self.items = [i for i in found["item"] if i.get("intake") in (None, "accepted")]
        goals = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND type = 'goals.synced' ORDER BY occurred_at DESC, seq DESC LIMIT 1",
                             (tenant.id,)).fetchone()
        objectives = (goals[0] or {}).get("objectives") if goals and isinstance(goals[0], dict) else None
        self.goals = {str(o["id"]).casefold(): o.get("text") for o in objectives or [] if isinstance(o, dict) and o.get("id")}
        # Each item's work session, by its anchor (`plane:<ref>`).
        anchors = {}
        for item in self.items:
            if item.get("tracker") == "plane":
                for key in {item.get("ref"), item.get("item")} - {None}:
                    anchors[f"plane:{key}"] = item
        # ... or by the tracker ref the session carries (`ref.added`, the store's provider refs).
        by_ref = {(i.get("tracker"), i["ref"]): i for i in self.items if i.get("ref")}
        referred = {}
        if by_ref:
            for entity, provider, native in conn.execute(
                    "SELECT entity_id, provider, native_id FROM provider_ref WHERE tenant_id = %s AND provider IN ('plane', 'linear') "
                    "AND native_kind = 'ref' AND native_id = ANY(%s)", (tenant.id, sorted({r for _k, r in by_ref}))).fetchall():
                if (provider, native) in by_ref:
                    referred.setdefault(entity, by_ref[(provider, native)])
        rows = conn.execute(
            "SELECT s.id, s.short_id, s.kind, s.anchor, s.ghost->>'id', s.snapshot, w.title, s.opened_at, s.work_id FROM session s "
            "JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id WHERE s.tenant_id = %s AND s.kind = ANY(%s) "
            "AND (s.anchor = ANY(%s) OR s.id = ANY(%s) OR s.work_id = ANY(%s) OR s.id IN (SELECT session_id FROM event WHERE tenant_id = %s "
            "AND type IN ('pr.merged', 'pr.opened') AND occurred_at >= %s))",
            (tenant.id, list(WORK_KINDS), list(anchors), list(referred), list(referred), tenant.id, since)).fetchall()
        self.sessions = {}
        self.item_of = {}
        for sid, short, kind, anchor, ghost, snapshot, title, opened, work_id in rows:
            if sid in hidden:
                continue
            self.sessions[sid] = {"short_id": short, "kind": kind, "anchor": anchor, "ghost": ghost, "snapshot": snapshot or {}, "title": title,
                                  "opened_at": opened}
            if anchor in anchors:
                self.item_of[sid] = anchors[anchor]
            elif sid in referred or work_id in referred:
                self.item_of[sid] = referred.get(sid) or referred[work_id]
        ids = list(self.sessions)
        self.pulls = {}            # session -> [(type, occurred, payload)] in order
        self.verdicts = {}         # session -> [(occurred, payload)]
        self.starts = {}           # session -> first non-review attempt start
        if ids:
            for sid, kind, occurred, payload in conn.execute(
                    "SELECT session_id, type, occurred_at, payload FROM event WHERE tenant_id = %s AND session_id = ANY(%s) "
                    "AND type IN ('pr.opened', 'pr.merged', 'pr.closed', 'review.verdict', 'attempt.started') ORDER BY occurred_at, seq",
                    (tenant.id, ids)).fetchall():
                payload = payload or {}
                if kind == "review.verdict":
                    self.verdicts.setdefault(sid, []).append((occurred, payload))
                elif kind == "attempt.started":
                    if payload.get("mode") != "review" and payload.get("workflow") != "review":
                        self.starts.setdefault(sid, occurred)
                else:
                    self.pulls.setdefault(sid, []).append((kind, occurred, payload))
        self.attempts = {}
        if ids:
            for sid, engine, model, account, mode, started in conn.execute(
                    "SELECT session_id, engine, model, account, mode, started_at FROM attempt WHERE tenant_id = %s AND session_id = ANY(%s) "
                    "ORDER BY started_at NULLS FIRST, created_at", (tenant.id, ids)).fetchall():
                if mode != "review":
                    self.attempts.setdefault(sid, []).append((started, engine, model, account))
        # The first release or deploy that carried each merged pull request (sources.py).
        found_releases, _tracked = sources.releases(conn, tenant, since - timedelta(days=365))
        self.release_of = {}
        for _sid, payload in found_releases:
            for entry in payload.get("prs") or []:
                self.release_of.setdefault((payload.get("repo_id"), entry.get("pr") if isinstance(entry, dict) else None), payload)
        self.pages = conn.execute("SELECT id, title, home_kind, home_ref, audience FROM page WHERE tenant_id = %s AND deleted_at IS NULL "
                                  "ORDER BY updated_at DESC LIMIT 500", (tenant.id,)).fetchall()
        self.role = role
        # What the highlights schedule wrote for each piece (migration 078).
        self.written = {r[0]: {"highlights": r[1] or [], "next": r[2], "as_of": r[3], "at": r[4]} for r in conn.execute(
            "SELECT piece, highlights, next_words, as_of, written_at FROM piece_highlight WHERE tenant_id = %s", (tenant.id,)).fetchall()}

    # -- which piece

    def module_items(self, module: dict) -> list:
        names = {module.get("module"), module.get("name")} - {None}
        return [i for i in self.items if i.get("project") == module["project"] and names & set(i.get("modules") or [])]

    def pieces(self) -> list:
        """[(piece id, kind, module or None, items, session ids)]."""
        out, claimed = [], set()
        for module in self.modules:
            if not module.get("module"):
                continue
            items = self.module_items(module)
            refs = {id(i) for i in items}
            sids = [s for s, i in self.item_of.items() if id(i) in refs]
            claimed.update(sids)
            out.append((f"module:{module['project']}:{module['module']}", "module", module, items, sids))
        by_repo: dict = {}
        for sid, pulls in self.pulls.items():
            if sid in claimed:
                continue
            merged = [p for p in pulls if p[0] == "pr.merged" and p[1] >= self.since]
            if not merged:
                continue
            name = _repo_name(merged[-1][2])
            if name:
                by_repo.setdefault(name, []).append(sid)
        for name, sids in sorted(by_repo.items()):
            out.append((f"project:{name}", "project", None, [], sids))
        return out

    # -- one piece's facts

    def changes(self, sids: list) -> list:
        """Each pull request of the piece's sessions, its latest state: merged
        ones and those still open (merged_at null), newest first."""
        out = []
        for sid in sids:
            latest: dict = {}
            for kind, occurred, payload in self.pulls.get(sid, []):
                key = (payload.get("repo_id") or payload.get("repo"), _number(payload))
                latest[key] = (kind, occurred, payload)
            for (repo_id, number), (kind, occurred, payload) in latest.items():
                if kind == "pr.closed":
                    continue
                out.append((sid, kind, occurred, payload))
        out.sort(key=lambda c: c[2], reverse=True)
        return out

    def change(self, sid: str, kind: str, occurred: datetime, payload: dict) -> dict:
        session = self.sessions[sid]
        item = self.item_of.get(sid)
        merged = kind == "pr.merged"
        writer = next((a for a in reversed(self.attempts.get(sid, [])) if not merged or a[0] is None or a[0] <= occurred), None)
        rounds, reviews = {}, []
        for at, verdict in self.verdicts.get(sid, []):
            if merged and at > occurred:
                continue
            if not verdict.get("verdict"):
                continue
            key = verdict.get("sha") or f"#{len(rounds)}"
            rounds.setdefault(key, len(rounds) + 1)
            reviews.append({"reviewer": verdict.get("reviewer"), "model": verdict.get("model"), "engine": verdict.get("engine"),
                            "verdict": verdict.get("verdict"), "risk": verdict.get("risk"), "round": rounds[key], "at": iso(at)})
        release = self.release_of.get((payload.get("repo_id"), _number(payload))) if merged else None
        released_at = overview.parse_time(release.get("at")) if release else None
        return {"title": payload.get("title") or session["title"], "pr": _number(payload), "display": payload.get("display"), "url": payload.get("url"),
                "repo": payload.get("repo"), "merged_at": iso(occurred) if merged else None, "opened_at": iso(occurred) if not merged else None,
                "session_id": sid, "short_id": session["short_id"],
                "ticket": (item.get("ref") or item.get("title")) if item else None,
                "author": {"ghost": session["ghost"], "engine": writer[1] if writer else None, "model": writer[2] if writer else None,
                           "account": writer[3] if writer else None},
                "reviews": reviews,
                "release": ({"tag": release.get("id"), "name": release.get("name"), "at": iso(released_at), "via": release.get("kind"), "url": release.get("url")}
                            if release and released_at and released_at >= occurred else None)}

    def objective(self, items: list) -> str | None:
        counts: dict = {}
        for item in items:
            for label in item.get("labels") or []:
                text = self.goals.get(str(label).casefold())
                if text:
                    counts[text] = counts.get(text, 0) + 1
        return max(counts, key=counts.get) if counts else None

    def summary(self, piece_id: str, kind: str, module, items: list, sids: list) -> dict | None:
        """The piece's card, or None for one with nothing to show in the window."""
        changes = self.changes(sids)
        merged = [c for c in changes if c[1] == "pr.merged"]
        merged_lately = [c for c in merged if c[2] >= self.since]
        live = [i for i in items if i.get("group") != "cancelled"]
        done = sum(1 for i in live if i.get("group") == "completed")
        open_items = [i for i in live if tracker.is_open(i)]
        started = [i for i in open_items if i.get("group") == "started" or any(self.item_of.get(s) is i for s in sids)]
        status = (module or {}).get("status")
        if kind == "module":
            finished = (bool(live) and not open_items) or status in ("completed",)
            if open_items and (started or status in ("in-progress", "started")):
                band = "in_progress"
            elif finished:
                if not merged_lately:
                    return None
                band = "shipped"
            else:
                band = "coming"
            progress = {"done": done, "total": len(live), "basis": "tickets"} if live else {"done": module.get("done"), "total": module.get("total"),
                                                                                             "basis": "tracker"}
        else:
            band = "shipped"
            progress = {"done": len(merged_lately), "total": None, "basis": "merges"}
        name = ((module or {}).get("name") or (module or {}).get("module")) if kind == "module" else f"Other work in {piece_id.split(':', 1)[1]}"
        times = [c[2] for c in changes] + [self.starts[s] for s in sids if s in self.starts]
        times += [at for s in sids for at, _v in self.verdicts.get(s, [])]
        started_at = min((self.starts[s] for s in sids if s in self.starts), default=None)
        last_change = max(times, default=None)
        highlights = []
        # The schedule reads as owner; its free-form prose has no audience provenance.
        written = self.written.get(piece_id) if overview.owner_sees(self.role) else None
        if written and written["highlights"]:
            # The schedule's words first (docs/schedules.md, "The highlights").
            highlights = [{"text": h.get("text"), "as_of": iso(written["as_of"]), "by": "job", "prs": list(h.get("prs") or [])}
                          for h in written["highlights"][:MAX_HIGHLIGHTS] if isinstance(h, dict) and h.get("text")]
        for sid, _kind, occurred, payload in ([] if highlights else merged_lately):
            text = _words(payload.get("title") or self.sessions[sid]["title"])
            if text and len(highlights) < MAX_HIGHLIGHTS and text not in [h["text"] for h in highlights]:
                highlights.append({"text": text, "as_of": iso(occurred), "by": "merge", "prs": [n for n in [_number(payload)] if n is not None]})
        shipped = []
        for sid, _kind, occurred, payload in merged:
            release = self.release_of.get((payload.get("repo_id"), _number(payload)))
            at = overview.parse_time(release.get("at")) if release else None
            if at and at >= occurred and at >= self.since and release.get("id") not in [s["release"] for s in shipped]:
                shipped.append({"release": release.get("id"), "name": release.get("name"), "at": iso(at)})
        next_item = next((i for i in sorted(open_items, key=lambda i: (i.get("group") != "started", tracker._ref_number(i))) if i.get("title")), None)
        last = merged_lately[0][2] if merged_lately else None
        if kind == "module" and live:
            words = f"{done} of {len(live)} done"
            words += f"; last merge {last.strftime('%a %b %-d')}" if last else ("; nothing merged yet" if band != "coming" else "; not started")
        elif kind == "module":
            words = "No tickets in it yet"
        else:
            words = f"{len(merged_lately)} merged change{'s' if len(merged_lately) != 1 else ''} outside the tracker's modules"
        return {"company": self.slug, "kind": kind, "id": piece_id, "name": name, "objective": self.objective(items), "band": band,
                "status_words": words, "progress": progress, "target": (module or {}).get("target"), "started_at": iso(started_at),
                "last_change_at": iso(last_change), "shipped": shipped, "highlights": highlights,
                "merged_by_day": merged_by_day([c[2] for c in merged], self.now, self.tz_name),
                "next": ({"text": written["next"], "by": "job"} if written and written.get("next") else
                         {"text": _words(next_item.get("title"), 200)} if next_item else None),
                "counts": {"tickets": len(live) if kind == "module" else None, "open": len(open_items) if kind == "module" else None, "merged": len(merged)}}

    def ticket(self, item: dict) -> dict:
        sid = next((s for s, i in self.item_of.items() if i is item), None)
        session = self.sessions.get(sid) if sid else None
        lane = (session or {}).get("snapshot", {}).get("lane") if session else None
        if any(p[0] == "pr.merged" for p in self.pulls.get(sid, [])) and item.get("group") != "cancelled":
            lane = "merged" if item.get("group") != "completed" else "done"
        lane = lane or GROUP_LANE.get(item.get("group")) or "planned"
        ghosts = [a.get("ghost") for a in item.get("assignees") or [] if a.get("kind") == "ghost" and a.get("ghost")]
        return {"title": item.get("title") or item.get("ref"), "short_id": item.get("ref"), "ref": item.get("ref"), "url": item.get("url"),
                "state": item.get("state"), "group": item.get("group"), "lane": lane, "session_id": sid,
                "session_short_id": session["short_id"] if session else None, "ghost": (session or {}).get("ghost") or (ghosts[0] if ghosts else None),
                "open": f"/c/{self.slug}/s/{sid}" if sid else None}

    def page_of(self, name: str, sids: list):
        wanted = (name or "").casefold()
        for page_id, title, home_kind, home_ref, audience in self.pages:
            if audience == "owners" and self.role != "owner":
                continue
            if (home_kind == "session" and home_ref in sids) or (wanted and (title or "").casefold() == wanted):
                return {"title": title, "id": page_id}
        return None

    def timeline(self, module, items: list, sids: list, changes: list) -> list:
        out = []
        if module and module.get("start"):
            out.append({"at": f"{module['start']}T00:00:00Z", "kind": "planned", "words": "Planned to start", "ref": None})
        for sid in sids:
            session = self.sessions[sid]
            title = _words(session["title"], 100) or "the work"
            if sid in self.starts:
                out.append({"at": iso(self.starts[sid]), "kind": "started", "words": f"Started: {title}", "ref": sid})
            seen = set()
            for at, verdict in self.verdicts.get(sid, []):
                if not stats.decisive(verdict) or (verdict.get("sha"), verdict.get("reviewer")) in seen:
                    continue
                seen.add((verdict.get("sha"), verdict.get("reviewer")))
                words = "Reviewed: approved" if stats.passes(verdict) else "Reviewed: asked for a change"
                out.append({"at": iso(at), "kind": "review", "words": f"{words} ({title})", "ref": sid})
        for change in changes:
            if change["merged_at"]:
                out.append({"at": change["merged_at"], "kind": "merge", "words": f"Merged: {_words(change['title'], 100) or 'a change'}",
                            "ref": change["session_id"]})
            if change["release"]:
                out.append({"at": change["release"]["at"], "kind": "release", "words": f"Released in {change['release']['tag'] or 'a release'}",
                            "ref": change["session_id"]})
        out = [e for e in out if e["at"]]
        out.sort(key=lambda e: e["at"])
        return out[-MAX_TIMELINE:]


# ------------------------------------------------------------------ the two reads

def _companies(pool, tenants: list, now: datetime, since: datetime, hidden_of):
    for tenant, role in tenants:
        if role not in ("owner", "member"):
            continue
        with pool.connection() as conn, conn.transaction():
            overview.as_tenant(conn, tenant.id)
            yield tenant, Company(conn, tenant, role, now, since, hidden_of(conn, tenant, role))


def _hidden(conn, tenant, role) -> frozenset:
    return frozenset() if overview.owner_sees(role) else frozenset(overview.hidden_sessions(conn, tenant.id, role))


BAND_ORDER = {"in_progress": 0, "shipped": 1, "coming": 2}


def _sort_key(piece: dict):
    if piece["band"] == "shipped":
        return (BAND_ORDER["shipped"], "~" if not piece["last_change_at"] else "", _neg(piece["last_change_at"]), piece["name"] or "")
    return (BAND_ORDER[piece["band"]], piece["target"] is None, piece["target"] or "", "", piece["name"] or "")


def _neg(text: str | None) -> str:
    """Newest first in an ascending sort."""
    return "".join(chr(0x10FFFF - ord(c)) for c in text) if text else ""


# ------------------------------------------------------------------ the highlights schedule

MAX_MOVED = 30               # pieces one run is given
MAX_MOVED_CHANGES = 20       # merged changes of a piece it is given
_PLAIN_RE = re.compile(r"[^\x00-\x1f\x7f<>`]{1,%d}")


def moved(pool, tenant, now: datetime, days: int = DEFAULT_DAYS) -> dict:
    """The pieces whose work moved since the highlights the schedule last
    wrote for them (or that have none), with what it needs to write them:
    each merged change of the period (its pull request, title, ticket,
    when) and the releases that carried them. Ids and titles only."""
    since = now - timedelta(days=days)
    out = []
    for _tenant, company in _companies(pool, [(tenant, "owner")], now, since, lambda *_a: frozenset()):
        for found in company.pieces():
            piece_id, _kind, _module, _items, sids = found
            summary = company.summary(*found)
            if summary is None:
                continue
            merged = [c for c in company.changes(sids) if c[1] == "pr.merged" and c[2] >= since]
            if not merged:
                continue
            written = company.written.get(piece_id)
            last = max(c[2] for c in merged)
            if written and written["as_of"] >= last:
                continue
            changes = []
            for sid, kind, occurred, payload in merged[:MAX_MOVED_CHANGES]:
                change = company.change(sid, kind, occurred, payload)
                changes.append({"pr": change["pr"], "title": change["title"], "ticket": change["ticket"], "merged_at": change["merged_at"],
                                "release": (change["release"] or {}).get("tag")})
            out.append({"id": piece_id, "name": summary["name"], "kind": summary["kind"], "band": summary["band"], "status_words": summary["status_words"],
                        "as_of": iso(last), "changes": changes, "shipped": summary["shipped"],
                        "written": [{"text": h.get("text"), "prs": h.get("prs")} for h in (written or {}).get("highlights") or []]})
    out.sort(key=lambda p: p["as_of"] or "", reverse=True)
    return {"schema": 1, "company": tenant.slug, "pieces": out[:MAX_MOVED], "truncated": len(out) > MAX_MOVED}


def _plain(text, most: int) -> str | None:
    """Plain words for the screen: one line, no ids, nothing a screen could take for markup; None when not."""
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    if not text or len(text) > most or not re.fullmatch(_PLAIN_RE.pattern % most, text) or _ANY_ID.search(text) or re.search(r"https?://|#[0-9]", text):
        return None
    return text


def save_highlights(pool, tenant, data, by: str, now: datetime, days: int = DEFAULT_DAYS) -> tuple:
    """The schedule's words for the pieces it was given: {pieces: [{id,
    as_of, highlights: [{text, prs}], next?}]}. Each piece must be one this
    company has, each highlight at most 120 characters of plain words with
    no ids, citing only pull requests merged into that piece; a piece that
    fails is refused by name, the rest are kept. (status, answer)."""
    pieces = data.get("pieces") if isinstance(data, dict) and not set(data) - {"schema", "pieces"} else None
    if not isinstance(pieces, list) or not 1 <= len(pieces) <= MAX_MOVED:
        return 400, {"error": "bad_request", "reason": f"{{pieces: 1 to {MAX_MOVED} of {{id, as_of, highlights, next?}}}}"}
    since = now - timedelta(days=days)
    saved, refused = [], []
    for _tenant, company in _companies(pool, [(tenant, "owner")], now, since, lambda *_a: frozenset()):
        known = {}
        for piece_id, _kind, _module, _items, sids in company.pieces():
            known[piece_id] = {c[3].get("pr") for c in company.changes(sids) if c[1] == "pr.merged"}
        rows = []
        for item in pieces:
            item = item if isinstance(item, dict) else {}
            piece_id, as_of = item.get("id"), overview.parse_time(item.get("as_of"))
            if set(item) - {"id", "as_of", "highlights", "next"} or not isinstance(piece_id, str) or piece_id not in known or as_of is None:
                refused.append({"id": str(piece_id)[:120], "why": "not a piece of this company, or no as_of"})
                continue
            said = item.get("highlights")
            if not isinstance(said, list) or not 1 <= len(said) <= MAX_HIGHLIGHTS:
                refused.append({"id": piece_id, "why": f"1 to {MAX_HIGHLIGHTS} highlights"})
                continue
            kept, why = [], ""
            for h in said:
                text = _plain(h.get("text") if isinstance(h, dict) else None, MAX_TEXT)
                prs = h.get("prs") if isinstance(h, dict) else None
                if text is None:
                    why = f"a highlight is at most {MAX_TEXT} characters of plain words, no ids or links"
                elif not isinstance(prs, list) or not 1 <= len(prs) <= 10 or not all(isinstance(n, int) and not isinstance(n, bool) for n in prs):
                    why = "each highlight cites 1 to 10 pull requests by number"
                elif not set(prs) <= known[piece_id]:
                    why = "a highlight cites a pull request not merged into this piece"
                if why:
                    break
                kept.append({"text": text, "prs": sorted(set(prs))})
            next_words = _plain(item.get("next"), 200) if item.get("next") is not None else None
            if not why and item.get("next") is not None and next_words is None:
                why = "next is at most 200 characters of plain words"
            if why:
                refused.append({"id": piece_id, "why": why})
                continue
            rows.append((piece_id, kept, next_words, as_of))
        if rows:
            from psycopg.types.json import Jsonb  # the store's own dependency, only where it writes

            with pool.connection() as conn, conn.transaction():
                overview.as_tenant(conn, tenant.id)
                for piece_id, kept, next_words, as_of in rows:
                    conn.execute("INSERT INTO piece_highlight (tenant_id, piece, highlights, next_words, as_of, written_by, written_at) "
                                 "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, piece) DO UPDATE SET highlights = EXCLUDED.highlights, "
                                 "next_words = EXCLUDED.next_words, as_of = EXCLUDED.as_of, written_by = EXCLUDED.written_by, written_at = EXCLUDED.written_at",
                                 (tenant.id, piece_id, Jsonb(kept), next_words, as_of, by[:200], now))
                    saved.append(piece_id)
    return 200, {"schema": 1, "saved": saved, "refused": refused}


def progress(pool, tenants: list, now: datetime, days: int, hidden_of=_hidden) -> dict:
    """The roll-up: each company's pieces, in three bands; `missing` names a
    company with nothing to group by (no tracker and no merges)."""
    since = now - timedelta(days=days)
    pieces, missing = [], []
    for tenant, company in _companies(pool, tenants, now, since, hidden_of):
        found = [s for s in (company.summary(*p) for p in company.pieces()) if s is not None]
        if not found and not company.has_tracker:
            missing.append({"company": tenant.slug, "reason": "no tracker modules in the store and nothing merged in the period"})
        pieces += found
    pieces.sort(key=_sort_key)
    return {"schema": 1, "generated_at": iso(now), "window": {"from": iso(since), "to": iso(now), "days": days},
            "pieces": pieces[:MAX_PIECES], "truncated": len(pieces) > MAX_PIECES, "missing": missing, "basis": dict(BASIS)}


def piece(pool, tenant, role, piece_id: str, now: datetime, days: int = DEFAULT_DAYS, hidden_of=_hidden) -> dict | None:
    """One piece's page, or None when this company has no such piece (or the
    reader may not see it)."""
    if not PIECE_RE.fullmatch(piece_id or ""):
        return None
    since = now - timedelta(days=days)
    for _tenant, company in _companies(pool, [(tenant, role)], now, since, hidden_of):
        for found in company.pieces():
            if found[0] != piece_id:
                continue
            _pid, kind, module, items, sids = found
            summary = company.summary(*found)
            changes = [company.change(sid, k, at, payload) for sid, k, at, payload in company.changes(sids)[:MAX_CHANGES]]
            if summary is None:
                # A finished piece with nothing in the period: still its page.
                saved = company.since
                company.since = datetime.min.replace(tzinfo=UTC)
                summary = company.summary(*found)
                company.since = saved
            tickets = sorted((company.ticket(i) for i in items), key=lambda t: (t["group"] in ("completed", "cancelled"), t["short_id"] or ""))
            return {"schema": 1, "generated_at": iso(now), "piece": summary, "tickets": tickets[:MAX_TICKETS], "changes": changes,
                    "page": company.page_of(summary["name"] if summary else "", sids), "timeline": company.timeline(module, items, sids, changes),
                    "basis": dict(BASIS)}
    return None
