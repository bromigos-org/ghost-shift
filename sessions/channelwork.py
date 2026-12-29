"""The ghosts' work as conversation in the company's channels, and the cards'
edges (docs/sessions.md, "Work in the channels" and "Card edges";
migration 063_work_posts.sql).

Work posts. The tick turns what the fleet did (a ghost starting a ticket,
its plan, a commit pushed, a pull request, the reviewer's findings, a fix,
the merge, a stop, the ladder's hand-offs, VECTOR's rulings, a message
between ghosts, a consult) into short posts, written as the ghost (or as
VECTOR), and sends them through the account broker's relay to
`POST /v1/work-posts`. The store puts each in its ticket's line channel
(the line the tick names; else the module of the ticket's tracker item,
from the store's own tracker projection; else General), in one thread per
ticket per channel (the ticket's first post is the root every later one
replies to), keyed so nothing posts twice, and at most CAP_PER_HOUR a
ticket an hour: a post over the cap is held (`capped`) and said in the
ticket's next post, all of them in one message (`with_held`), except a
milestone (MILESTONES), which always goes. A ghost's own work note (`ghost.report` on its work) is made a
post by the store itself (`note_post`).

Card edges. What a card waits on, what it blocks, what it is part of (a
split), where it came from (a call, a Dossier, a request) and whom it was
handed off from (the ladder), each to a ticket, a tracker ref, a call's
line, a page or a request. The tick sends the edges it read for the cards it
read whole (`POST /v1/edges`); a ghost adds one it found on its own card
through its grant (`/v1/ghost/edge`). Served on each session's detail and as
the company's graph (`GET /v1/t/{t}/graph`).

Standard library only (psycopg is the caller's); part of the store's image.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

WORK_KINDS = ("started", "plan", "step", "note", "pr", "review", "fixing", "merged", "closed", "stuck", "handoff", "ruling", "consult", "message",
              "status")
# What always goes, over the hourly cap: a ticket's start, its pull request, its end, a stop, a hand-off and VECTOR's word.
MILESTONES = ("started", "pr", "merged", "closed", "stuck", "handoff", "ruling", "status")
# Set by a Claude session with the first version (2 December 2026, #914), with no reason recorded; the owner had asked to
# watch the ghosts work. Since 22 December (a builder, on the coordinator's word) it only gathers posts into fewer
# messages: until then a post over it was never read by anyone.
CAP_PER_HOUR = 6
MAX_TEXT = 2000                     # a post's text (check_work_posts, and line_post's own check)
HELD_WORDS = 200                    # how much of each held post the next one says
MAX_POSTS = 120
MAX_POSTS_BYTES = 512 * 1024
MAX_LINKS = 8
MAX_RENDERS = 4
LINK_KINDS = ("ticket", "pr", "session", "run", "tracker", "diff", "page", "call", "forge", "commit")
# Who may see a link (`audience`): the lab forge is reached from the lab only, so its links
# go to the readers the business names (business.yml `sessions.forge.readers`).
LINK_AUDIENCES = ("owners", "members")
RENDER_STATES = ("before", "after", "other")
IMAGE_TYPES = ("png", "jpg", "jpeg", "webp", "gif")

EDGE_KINDS = ("waits_on", "blocks", "part_of", "origin", "handed_off_from")
OTHER_KINDS = ("ticket", "tracker", "call", "page", "request", "ghost")
EDGE_SOURCES = ("plane", "linear", "issue", "split", "ladder", "call", "page", "request", "ghost", "lead")
# What a ghost may add on its own card: what it found it waits on or blocks.
GHOST_EDGE_KINDS = ("waits_on", "blocks")
MAX_EDGES = 1000
MAX_EDGES_BYTES = 512 * 1024
MAX_COMPLETE = 400
# The inverse each edge reads as from its other end.
INVERSE = {"waits_on": "blocks", "blocks": "waits_on", "part_of": "parts", "handed_off_from": "handed_off_to",
           # The graph's other links (sessions/links.py, migration 068), read from their other end.
           "made_from": "made_into", "implements": "implemented_by", "discusses": "discussed_in", "decided_by": "decides",
           "reported_in": "reports", "triggered_by": "triggered", "forked_from": "forked_into"}

THREAD_RE = re.compile(r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}|[A-Z0-9]{1,12}-[0-9]{1,9}")
KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
GHOST_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")
ANCHOR_RE = re.compile(r"[a-z][a-z0-9_]{1,15}:[A-Za-z0-9#._:/-]{1,200}")
LINE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HTTPS_RE = re.compile(r"https://[^\s<>\"'`]{3,500}")
APP_RE = re.compile(r"/c/[A-Za-z0-9._~/-]{1,300}")
STORAGE_KEY_RE = re.compile(r"[A-Za-z0-9._/-]{3,300}")
REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
OTHER_REF_RE = re.compile(r"[A-Za-z0-9#._:/-]{1,120}")
ART_RE = re.compile(r"art_[0-9a-hjkmnp-tv-z]{26}")


def _short(words, raw, most: int):
    """`words(raw, most)` for an optional field: None stays None; anything
    else must pass, or the whole item is refused (False)."""
    if raw is None:
        return None
    found = words(raw, most)
    return found if found is not None else False


def check_work_posts(data, ghost_ids, words) -> list | None:
    """The tick's work posts: {schema: 1, posts: [...]}, each
    {key, by {kind: ghost|vector, ghost?}, kind, thread, line?, item?, to?
    {kind, ghost?}, text, links? [{kind, href, title}], renders? [{key,
    state?, caption?}], ticket? {repo, issue, title?, ref?, url?}, pr?
    {number, url?}, anchor?, diff? {files, added, removed}}. None when any
    item is out of shape."""
    if not isinstance(data, dict) or set(data) - {"schema", "posts"} or data.get("schema") != 1:
        return None
    posts = data.get("posts")
    if not isinstance(posts, list) or len(posts) > MAX_POSTS:
        return None
    out = []
    allowed = {"key", "by", "kind", "thread", "line", "item", "to", "text", "links", "renders", "ticket", "pr", "anchor", "diff"}
    for post in posts:
        if not isinstance(post, dict) or set(post) - allowed:
            return None
        by, to = post.get("by"), post.get("to")
        text = words(post.get("text"), 2000)
        # `by: {kind: session}`: the ghost on the post's session (`anchor`), in its ticket's thread, for a post the broker makes
        # from a run's grant (a consult), which names neither.
        from_session = isinstance(by, dict) and by.get("kind") == "session"
        if (not isinstance(post.get("key"), str) or not KEY_RE.fullmatch(post["key"]) or post.get("kind") not in WORK_KINDS or text is None
                or (not from_session and not (isinstance(post.get("thread"), str) and THREAD_RE.fullmatch(post["thread"])))
                or (from_session and (post.get("thread") is not None or not isinstance(post.get("anchor"), str)))):
            return None
        if not isinstance(by, dict) or set(by) - {"kind", "ghost"} or by.get("kind") not in ("ghost", "vector", "session"):
            return None
        if by["kind"] == "ghost" and by.get("ghost") not in ghost_ids:
            return None
        if to is not None and (not isinstance(to, dict) or set(to) - {"kind", "ghost"} or to.get("kind") not in ("ghost", "vector")
                               or (to["kind"] == "ghost" and to.get("ghost") not in ghost_ids)):
            return None
        line, item, anchor = post.get("line"), post.get("item"), post.get("anchor")
        if line is not None and not (isinstance(line, str) and LINE_RE.fullmatch(line)):
            return None
        if item is not None and not (isinstance(item, str) and (UUID_RE.fullmatch(item) or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item))):
            return None
        if anchor is not None and not (isinstance(anchor, str) and ANCHOR_RE.fullmatch(anchor)):
            return None
        links = []
        for link in post.get("links") or []:
            if (not isinstance(link, dict) or set(link) - {"kind", "href", "title", "audience"} or link.get("kind") not in LINK_KINDS
                    or not isinstance(link.get("href"), str) or not (HTTPS_RE.fullmatch(link["href"]) or APP_RE.fullmatch(link["href"]))
                    or ("audience" in link and link["audience"] not in LINK_AUDIENCES)):
                return None
            title = _short(words, link.get("title"), 80)
            if title is False:
                return None
            links.append({"kind": link["kind"], "href": link["href"], "title": title, **({"audience": link["audience"]} if "audience" in link else {})})
        if not isinstance(post.get("links") or [], list) or len(links) > MAX_LINKS:
            return None
        # Absent means none; any other value that is not a list ({}, false, 0, "") refuses the batch (control#6185).
        if not isinstance(post.get("renders", []), list):
            return None
        renders = []
        for render in post.get("renders", []):
            if (not isinstance(render, dict) or set(render) - {"key", "state", "caption"} or not isinstance(render.get("key"), str)
                    or not STORAGE_KEY_RE.fullmatch(render["key"]) or ".." in render["key"]
                    or (render.get("state") is not None and render["state"] not in RENDER_STATES)):
                return None
            caption = _short(words, render.get("caption"), 120)
            if caption is False:
                return None
            renders.append({"key": render["key"], "state": render.get("state"), "caption": caption})
        if len(renders) > MAX_RENDERS:
            return None
        ticket = post.get("ticket")
        if ticket is not None:
            if (not isinstance(ticket, dict) or set(ticket) - {"repo", "issue", "title", "ref", "url"} or not isinstance(ticket.get("repo"), str)
                    or not REPO_RE.fullmatch(ticket["repo"]) or not isinstance(ticket.get("issue"), int) or isinstance(ticket.get("issue"), bool)
                    or not 0 < ticket["issue"] < 10**9 or (ticket.get("ref") is not None and not (isinstance(ticket["ref"], str)
                                                                                                and re.fullmatch(r"[A-Z0-9]{1,12}-[0-9]{1,9}", ticket["ref"])))
                    or (ticket.get("url") is not None and not (isinstance(ticket["url"], str) and HTTPS_RE.fullmatch(ticket["url"])))):
                return None
            title = _short(words, ticket.get("title"), 120)
            if title is False:
                return None
            ticket = {k: v for k, v in {**ticket, "title": title}.items() if v is not None}
        pr = post.get("pr")
        if pr is not None and (not isinstance(pr, dict) or set(pr) - {"number", "url"} or not isinstance(pr.get("number"), int)
                               or isinstance(pr.get("number"), bool) or not 0 < pr["number"] < 10**9
                               or (pr.get("url") is not None and not (isinstance(pr["url"], str) and HTTPS_RE.fullmatch(pr["url"])))):
            return None
        diff = post.get("diff")
        if diff is not None and (not isinstance(diff, dict) or set(diff) != {"files", "added", "removed"}
                                 or not all(isinstance(diff[k], int) and not isinstance(diff[k], bool) and 0 <= diff[k] < 10**8 for k in diff)):
            return None
        out.append({"key": post["key"], "by": {"kind": by["kind"], "ghost": by.get("ghost") if by["kind"] == "ghost" else None}, "kind": post["kind"],
                    "thread": post.get("thread"), "line": line, "item": item, "anchor": anchor, "text": text,
                    "to": {"kind": to["kind"], "ghost": to.get("ghost") if to["kind"] == "ghost" else None} if to else None,
                    "links": links, "renders": renders, "ticket": ticket, "pr": pr, "diff": diff})
    return out


def _other(raw, words) -> dict | None:
    if (not isinstance(raw, dict) or set(raw) - {"kind", "ref", "anchor", "title"} or raw.get("kind") not in OTHER_KINDS
            or not isinstance(raw.get("ref"), str) or not OTHER_REF_RE.fullmatch(raw["ref"])
            or (raw.get("anchor") is not None and not (isinstance(raw["anchor"], str) and ANCHOR_RE.fullmatch(raw["anchor"])))):
        return None
    title = _short(words, raw.get("title"), 120)
    if title is False:
        return None
    return {"kind": raw["kind"], "ref": raw["ref"], "anchor": raw.get("anchor"), "title": title}


def check_edges(data, words) -> dict | None:
    """The tick's edges: {schema: 1, complete: [anchors read whole], edges:
    [{anchor, kind, to {kind, ref, anchor?, title?}, why?, source}]}."""
    if not isinstance(data, dict) or set(data) - {"schema", "complete", "edges"} or data.get("schema") != 1:
        return None
    complete, edges = data.get("complete") or [], data.get("edges")
    if (not isinstance(complete, list) or len(complete) > MAX_COMPLETE or not all(isinstance(a, str) and ANCHOR_RE.fullmatch(a) for a in complete)
            or not isinstance(edges, list) or len(edges) > MAX_EDGES):
        return None
    out = []
    for edge in edges:
        if (not isinstance(edge, dict) or set(edge) - {"anchor", "kind", "to", "why", "source"} or not isinstance(edge.get("anchor"), str)
                or not ANCHOR_RE.fullmatch(edge["anchor"]) or edge.get("kind") not in EDGE_KINDS or edge.get("source") not in EDGE_SOURCES):
            return None
        other, why = _other(edge.get("to"), words), _short(words, edge.get("why"), 300)
        if other is None or why is False:
            return None
        out.append({"anchor": edge["anchor"], "kind": edge["kind"], "to": other, "why": why, "source": edge["source"]})
    return {"complete": list(dict.fromkeys(complete)), "edges": out}


def check_ghost_edge(data, words) -> dict | None:
    """A dependency a ghost found on its own card: {kind: waits_on|blocks,
    to {kind: ticket|tracker, ref, title?}, why}."""
    if not isinstance(data, dict) or set(data) - {"schema", "kind", "to", "why"} or data.get("kind") not in GHOST_EDGE_KINDS:
        return None
    other, why = _other(data.get("to"), words), words(data.get("why"), 300)
    if other is None or why is None or other["kind"] not in ("ticket", "tracker") or other.get("anchor"):
        return None
    if other["kind"] == "ticket" and not re.fullmatch(r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}", other["ref"]):
        return None
    if other["kind"] == "tracker" and not re.fullmatch(r"[A-Z0-9]{1,12}-[0-9]{1,9}", other["ref"]):
        return None
    return {"kind": data["kind"], "to": other, "why": why}


# ------------------------------------------------------------------ posts

def with_held(text: str, links: list, held: list) -> tuple:
    """(the text, the links, how many are said) of a post that also says the
    ticket's held ones, oldest first: a line each while they fit, then how
    many more wait for its next post."""
    if not held:
        return text, links, 0
    rows = []
    for words, _links in held:
        words = " ".join(words.split())
        rows.append("- " + (words if len(words) <= HELD_WORDS else words[:HELD_WORDS - 1].rstrip() + "\u2026"))
    out, said = text + "\n\nBefore this:", 0
    while said < len(rows) and len(out) + 1 + len(rows[said]) <= MAX_TEXT - 60:       # 60: the line that says how many more
        out += "\n" + rows[said]
        said += 1
    if not said:
        return text, links, 0
    if said < len(rows):
        out += f"\n- and {len(rows) - said} more, in this ticket's next post"
    links, seen = list(links), {link["href"] for link in links}
    for link in (link for _words, more in held[:said] for link in more or []):
        if len(links) < MAX_LINKS and link["href"] not in seen:
            links.append(link)
            seen.add(link["href"])
    return out, links, said


def line_of_item(conn, tenant_id: str, item: str, live: dict) -> str | None:
    """The line (a module, by id) of a tracker item, from the store's own
    tracker projection: its first module that is live."""
    row = conn.execute("SELECT record->'modules' FROM tracker_entry WHERE tenant_id = %s AND what = 'item' AND native_id = %s AND removed_at IS NULL "
                       "ORDER BY updated_at DESC LIMIT 1", (tenant_id, item)).fetchone()
    modules = row[0] if row and isinstance(row[0], list) else []
    return next((str(m) for m in modules if str(m) in live), None)


def desktop_line(conn, tenant_id: str, session_id: str) -> str | None:
    """The line the desktop files a session's work under (brodec chat.rs
    `line_of`), from the session's own events, newest first: a tracker
    module (`modules`), else its tracker project (`project:<key>`), else its
    repository (`repo:<name>`); None for none of them. The store's channel
    key for a module is its id."""
    rows = [r[0] for r in conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND session_id = %s ORDER BY seq DESC LIMIT 400",
                                       (tenant_id, session_id)).fetchall() if isinstance(r[0], dict)]
    for payload in rows:
        modules = payload.get("modules")
        if isinstance(modules, list) and modules and isinstance(modules[0], str) and LINE_RE.fullmatch(modules[0][:64]):
            return modules[0][:64]
    for payload in rows:
        project = payload.get("project")
        if isinstance(project, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,55}", project):
            return f"project:{project}"
    for payload in rows:
        repo = payload.get("repo")
        name = repo.rsplit("/", 1)[-1] if isinstance(repo, str) else ""
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,55}", name):
            return f"repo:{name}"
    return None


def where(store, conn, tenant, post: dict, live: dict) -> dict:
    """The channel a work post goes to: the line the desktop shows the
    ticket's work under (its session's own events, `desktop_line`), else the
    tick's line when the store knows it, else the item's module, else where
    its thread already is, else General."""
    if post.get("anchor"):
        found = desktop_line(conn, tenant.id, ids_session(tenant.id, post["anchor"]))
        if found:
            return {"kind": "line", "ref": found}
    line = post.get("line")
    if line and (line in live or conn.execute("SELECT 1 FROM line_policy WHERE tenant_id = %s AND line = %s", (tenant.id, line)).fetchone()):
        return {"kind": "line", "ref": line}
    if post.get("item"):
        found = line_of_item(conn, tenant.id, post["item"], live)
        if found:
            return {"kind": "line", "ref": found}
    # Where its ticket's thread already is (a work note, a tick that could not read the tracker this time).
    row = conn.execute("SELECT target_kind, target_ref FROM line_post WHERE tenant_id = %s AND thread_key = %s AND state = 'posted' "
                       "ORDER BY created_at DESC LIMIT 1", (tenant.id, post["thread"])).fetchone()
    if row:
        return {"kind": row[0], "ref": row[1]}
    return {"kind": "company", "ref": "general"}


def ids_session(tenant_id: str, anchor: str) -> str:
    from agentlib import sessionids

    return sessionids.session_id(tenant_id, anchor)


def post(store, tenant, data: dict, now: datetime, ids, Jsonb, lines) -> tuple:
    """One work post (checked): (status, {status: posted|capped|duplicate,
    post_id, where}). A key already taken is `duplicate`, whatever its
    words: the tick's words for one event may change, the first stands."""
    if data["by"]["kind"] == "session":
        found = session_author(store, tenant, ids.session_id(tenant.id, data["anchor"]))
        if found is None:
            return 200, {"status": "no_session"}
        data = {**data, "by": {"kind": "ghost", "ghost": found[0]}, "thread": found[1]}
    by_kind = data["by"]["kind"]
    by_id = data["by"]["ghost"] if by_kind == "ghost" else "vector"
    post_id = ids.post_id(tenant.id, f"{by_kind}:{by_id}", data["key"])
    digest = hashlib.sha256(data["text"].encode("utf-8")).hexdigest()
    with store.pool.connection() as conn, conn.transaction():
        store_as_tenant(conn, tenant.id)
        conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
        before = conn.execute("SELECT id, state FROM line_post WHERE tenant_id = %s AND by_kind = %s AND by_id = %s AND post_key = %s",
                              (tenant.id, by_kind, by_id, data["key"])).fetchone()
        if before is not None:
            return 200, {"status": "duplicate", "post_id": before[0]}
        live = lines.modules(conn, tenant.id)
        target = where(store, conn, tenant, data, live)
        session_id = store._channel(conn, tenant, "owner", target, now)
        if session_id is None:
            target = {"kind": "company", "ref": "general"}
            session_id = store._channel(conn, tenant, "owner", target, now)
        root = conn.execute("SELECT id FROM line_post WHERE tenant_id = %s AND target_kind = %s AND target_ref = %s AND thread_key = %s "
                            "AND state = 'posted' ORDER BY created_at, id LIMIT 1", (tenant.id, target["kind"], target["ref"], data["thread"])).fetchone()
        recent = conn.execute("SELECT count(*) FROM line_post WHERE tenant_id = %s AND target_kind = %s AND target_ref = %s AND thread_key = %s "
                              "AND state = 'posted' AND created_at > %s", (tenant.id, target["kind"], target["ref"], data["thread"],
                                                                            now - timedelta(hours=1))).fetchone()[0]
        state = "capped" if recent >= CAP_PER_HOUR and data["kind"] not in MILESTONES else "posted"
        renders = []
        for render in data["renders"]:
            found = conn.execute("SELECT id, name FROM artifact WHERE tenant_id = %s AND key = %s ORDER BY created_at DESC LIMIT 1",
                                 (tenant.id, render["key"])).fetchone()
            if found and found[1].rsplit(".", 1)[-1].lower() in IMAGE_TYPES:
                renders.append({"artifact_id": found[0], "name": found[1], "state": render["state"], "caption": render["caption"]})
        session = None
        if data.get("anchor"):
            sid = ids.session_id(tenant.id, data["anchor"])
            row = conn.execute("SELECT short_id FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, sid)).fetchone()
            if row:
                session = {"id": sid, "short_id": row[0]}
        diff = data.get("diff")
        if session and data.get("pr"):
            # The pull request's diff as the store keeps it (docs/sessions.md, "A step's diff"): its size from the `pr.opened`
            # event's `diff_summary`, and that event's seq, where the desktop reads the whole diff.
            opened = conn.execute("SELECT seq, payload->'diff_summary'->'totals' FROM event WHERE tenant_id = %s AND session_id = %s "
                                  "AND type = 'pr.opened' AND payload->>'pr' = %s ORDER BY seq DESC LIMIT 1",
                                  (tenant.id, session["id"], str(data["pr"]["number"]))).fetchone()
            if opened:
                totals = opened[1] if isinstance(opened[1], dict) else {}
                diff = {**(diff or {k: totals.get(k) for k in ("files", "added", "removed") if isinstance(totals.get(k), int)}), "seq": opened[0]}
        work = {"ticket": data.get("ticket"), "pr": data.get("pr"), "session": session, "renders": renders, "diff_summary": diff or None}
        links = list(data["links"])
        if session and not any(link["kind"] == "session" for link in links):
            links.append({"kind": "session", "href": f"/c/{tenant.slug}/s/{session['id']}", "title": "The work's thread"})
        if state == "posted":
            seq = store._next_seq(conn, tenant, session_id)
            store._store_event(conn, tenant, session_id, seq, "line.posted", f"post/{post_id}",
                               {"post_id": post_id, "author_kind": by_kind, "attachments": len(renders)}, now, actor={"kind": by_kind, "id": by_id})
            # What the cap held goes with this one, as far as it fits; the rest waits for the next.
            held = conn.execute("SELECT id, text, links FROM line_post WHERE tenant_id = %s AND target_kind = %s AND target_ref = %s AND thread_key = %s "
                                "AND state = 'capped' AND NOT COALESCE(work ? 'said_in', false) ORDER BY created_at, ctid",
                                (tenant.id, target["kind"], target["ref"], data["thread"])).fetchall()
            said, links, count = with_held(data["text"], links, [(row[1] or "", row[2]) for row in held])
            if count:
                conn.execute("UPDATE line_post SET work = COALESCE(work, '{}'::jsonb) || %s WHERE tenant_id = %s AND id = ANY(%s)",
                             (Jsonb({"said_in": post_id}), tenant.id, [row[0] for row in held[:count]]))
        else:
            # Over the cap: held for the ticket's next post, and its key never posts again; no event, so no screen rereads for it.
            said = data["text"]
            seq = conn.execute("SELECT last_seq FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()[0]
        to = data.get("to")
        conn.execute("INSERT INTO line_post (tenant_id, id, post_key, target_kind, target_ref, by_kind, by_id, text, text_sha256, attachments, reply_to, "
                     "session_id, seq, created_at, thread_key, work_kind, to_kind, to_ghost, links, work, state) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (tenant.id, post_id, data["key"], target["kind"], target["ref"], by_kind, by_id, said, digest, Jsonb([]),
                      root[0] if root else None, session_id, seq, now, data["thread"], data["kind"], to["kind"] if to else None,
                      (to or {}).get("ghost"), Jsonb(links), Jsonb(work), state))
    if state == "posted":
        store.after_commit(tenant.id)
    return 200, {"status": state, "post_id": post_id, "where": target}


def session_author(store, tenant, session_id: str) -> tuple | None:
    """(the ghost on a fleet session, its ticket's thread `repo#n`), or None
    when it has no ghost or no GitHub issue."""
    found = session_thread(store, tenant, session_id)
    return found if found is not None and found[0] is not None else None


def session_thread(store, tenant, session_id: str) -> tuple | None:
    """(the ghost on a fleet session, or None while no ghost is on it, its
    ticket's thread `repo#n`), or None when it has no GitHub issue."""
    with store.pool.connection() as conn, conn.transaction():
        store_as_tenant(conn, tenant.id)
        row = conn.execute("SELECT kind, ghost->>'id' FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
        display = conn.execute("SELECT display FROM provider_ref WHERE tenant_id = %s AND entity_id = %s AND provider = 'github' "
                               "AND native_kind = 'issue' ORDER BY created_at LIMIT 1", (tenant.id, session_id)).fetchone()
    thread = str(display[0]).rsplit("/", 1)[-1] if display else ""
    if row is None or row[0] != "fleet_task" or not THREAD_RE.fullmatch(thread):
        return None
    return row[1] if row[1] in store.config.ghost_ids else None, thread


SHORT_TITLE = 56
_REF_TAIL = re.compile(r"\s*\((?:[A-Z][A-Z0-9]{0,11}-[0-9]+|#[0-9]+)\)\s*$")


# A cut title never ends on one of these ("... to another channel or a...").
_DANGLING = re.compile(r"(?:[\s,;:.(-]+(?:a|an|the|and|or|of|to|in|on|at|by|for|from|with|its|is|as|that|so|but|into|not|no))+$", re.I)


def short_title(title) -> str:
    """A ticket's title as a message names it: without its number, cut at a
    word that can end it."""
    text = _REF_TAIL.sub("", " ".join(str(title or "").split())).rstrip(" .:;,")
    if len(text) <= SHORT_TITLE:
        return text
    return _DANGLING.sub("", text[:SHORT_TITLE + 1].rsplit(" ", 1)[0].rstrip(" .:;,-(")).rstrip(" .:;,-(") + "\u2026"


def work_named(store, tenant, session_id: str) -> dict | None:
    """`work_of`, on a connection of its own."""
    with store.pool.connection() as conn, conn.transaction():
        store_as_tenant(conn, tenant.id)
        return work_of(conn, tenant.id, session_id)


def work_of(conn, tenant_id: str, session_id: str, server: str = "https://github.com") -> dict | None:
    """A fleet session's work by name, for a message between ghosts: {title,
    link}, the link's title the very words of the text, so a screen can put
    the link behind them. None when it has no title or no GitHub issue."""
    row = conn.execute("SELECT w.title FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                       "WHERE s.tenant_id = %s AND s.id = %s", (tenant_id, session_id)).fetchone()
    display = conn.execute("SELECT display FROM provider_ref WHERE tenant_id = %s AND entity_id = %s AND provider = 'github' "
                           "AND native_kind = 'issue' ORDER BY created_at LIMIT 1", (tenant_id, session_id)).fetchone()
    title, found = short_title(row[0] if row else ""), re.fullmatch(r"([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100})#([0-9]{1,9})", str(display[0]) if display else "")
    if not title or not found:
        return None
    return {"title": title, "link": {"kind": "ticket", "href": f"{server}/{found.group(1)}/issues/{found.group(2)}", "title": title}}


def store_as_tenant(conn, tenant_id: str) -> None:
    """sessions.as_tenant: the request role and the one tenant whose rows it may see."""
    conn.execute("SET LOCAL ROLE sessions_app")
    conn.execute("SELECT set_config('app.tenant', %s, true)", (tenant_id,))


def shown_to(link: dict, role: str | None) -> bool:
    """A link with an `audience` only for those readers: `owners`, the
    company's owners; `members`, its owners and members."""
    audience = link.get("audience")
    return audience is None or (audience == "owners" and role == "owner") or (audience == "members" and role in ("owner", "member"))


def read_extra(slug: str, row_links, row_work, work_kind, thread_key, to_kind, to_name, reply_to, post_id, role: str | None = None) -> dict:
    """What a work post adds to its item in a channel's read: `links` (the
    https and app addresses, as strings, the way a message has them),
    `to`, `thread` and `work`, each render with the route its bytes are read
    at. A link with an `audience` the reader is not in is left out."""
    links = [link for link in (row_links or []) if isinstance(link, dict) and shown_to(link, role)]
    work = dict(row_work or {})
    work["renders"] = [{**r, "kind": "render", "url": f"/v1/t/{slug}/renders/{r['artifact_id']}"} for r in work.get("renders") or [] if isinstance(r, dict)]
    work.update({"kind": work_kind, "thread": thread_key, "links": links})
    return {"links": [link["href"] for link in links if str(link.get("href", "")).startswith("https://")],
            "to": {"kind": to_kind, "name": "VECTOR" if to_kind == "vector" else to_name} if to_kind else None,
            "thread": {"key": thread_key, "root": reply_to or post_id}, "work": work}


# ------------------------------------------------------------------ edges

def edge_row(conn, tenant, session_id: str, edge: dict, by_kind: str, by_id: str | None, source: str, now: datetime, ids) -> None:
    other = edge["to"]
    other_session = ids.session_id(tenant.id, other["anchor"]) if other.get("anchor") else None
    if other_session and not conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, other_session)).fetchone():
        other_session = None
    conn.execute("INSERT INTO card_edge (tenant_id, session_id, kind, other_kind, other_ref, other_session, title, why, by_kind, by_id, source, created_at, "
                 "seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                 "ON CONFLICT (tenant_id, session_id, kind, other_kind, other_ref) DO UPDATE SET seen_at = EXCLUDED.seen_at, removed_at = NULL, "
                 "other_session = coalesce(EXCLUDED.other_session, card_edge.other_session), title = coalesce(EXCLUDED.title, card_edge.title), "
                 "why = coalesce(EXCLUDED.why, card_edge.why) "
                 # A ghost's or the lead's edge stays theirs; the tick only confirms it.
                 "WHERE card_edge.by_kind = EXCLUDED.by_kind OR card_edge.removed_at IS NOT NULL",
                 (tenant.id, session_id, edge["kind"], other["kind"], other["ref"], other_session, other.get("title"), edge.get("why"), by_kind, by_id,
                  source, now, now))


def put_edges(store, tenant, data: dict, now: datetime, ids) -> dict:
    """The tick's pass: each edge onto its card (a card the store has), and
    for each card the pass read whole, the tick's edges it no longer names
    removed. A ghost's or the lead's edges, and a hand-off's (`ladder`, history),
    are never removed here."""
    results, named = [], {}
    with store.pool.connection() as conn, conn.transaction():
        store_as_tenant(conn, tenant.id)
        known = {}
        for edge in data["edges"]:
            sid = ids.session_id(tenant.id, edge["anchor"])
            if sid not in known:
                known[sid] = conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, sid)).fetchone() is not None
            if not known[sid]:
                results.append({"anchor": edge["anchor"], "result": "no_session"})
                continue
            edge_row(conn, tenant, sid, edge, "tick", None, edge["source"], now, ids)
            named.setdefault(sid, set()).add((edge["kind"], edge["to"]["kind"], edge["to"]["ref"]))
            results.append({"anchor": edge["anchor"], "result": "kept"})
        removed = 0
        for anchor in data["complete"]:
            sid = ids.session_id(tenant.id, anchor)
            # Only the edges this pass sends: the tick's links (links.py) are not the pass's to remove.
            for kind, other_kind, other_ref in conn.execute("SELECT kind, other_kind, other_ref FROM card_edge WHERE tenant_id = %s AND session_id = %s "
                                                            "AND by_kind = 'tick' AND source <> 'ladder' AND kind = ANY(%s) AND removed_at IS NULL",
                                                            (tenant.id, sid, list(EDGE_KINDS))).fetchall():
                if (kind, other_kind, other_ref) not in named.get(sid, set()):
                    conn.execute("UPDATE card_edge SET removed_at = %s WHERE tenant_id = %s AND session_id = %s AND kind = %s AND other_kind = %s "
                                 "AND other_ref = %s", (now, tenant.id, sid, kind, other_kind, other_ref))
                    removed += 1
    return {"results": results, "removed": removed}


def ghost_edge(store, tenant, session_id: str, ghost: str, data: dict, now: datetime, ids, ref_anchor) -> tuple:
    """A dependency a ghost found, on its own card. `ref_anchor(kind, ref)`:
    the other card's anchor when the store can tell, else None."""
    with store.pool.connection() as conn, conn.transaction():
        store_as_tenant(conn, tenant.id)
        other = dict(data["to"])
        other["anchor"] = ref_anchor(conn, other["kind"], other["ref"])
        before = conn.execute("SELECT removed_at FROM card_edge WHERE tenant_id = %s AND session_id = %s AND kind = %s AND other_kind = %s AND other_ref = %s",
                              (tenant.id, session_id, data["kind"], other["kind"], other["ref"])).fetchone()
        edge_row(conn, tenant, session_id, {**data, "to": other}, "ghost", ghost, "ghost", now, ids)
    store.after_commit(tenant.id)
    return 200, {"status": "unchanged" if before is not None and before[0] is None else "added"}


def edges_of(conn, tenant_id: str, session_ids: list | None) -> dict:
    """{session id: [edge]} for the given sessions (every live one when
    None), each edge read from its own card and, inverted, from its other
    end: a card another waits on reads `blocks`; a split's parent reads
    `parts`; a ticket handed off reads `handed_off_to` on the one it went
    from. The other card by its short number and title, never an id."""
    where_own = "" if session_ids is None else " AND e.session_id = ANY(%(ids)s)"
    where_other = "" if session_ids is None else " AND e.other_session = ANY(%(ids)s)"
    values = {"t": tenant_id, "ids": list(session_ids or [])}
    out: dict = {}

    def add(sid, kind, other, why, by_kind, source, created_at, inverse=False):
        out.setdefault(sid, []).append({"kind": kind, "to": other, "why": why, "by": by_kind, "source": source,
                                        "since": created_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "inverse": inverse})

    for sid, kind, other_kind, other_ref, other_session, title, why, by_kind, source, created_at, short, work_title in conn.execute(
            "SELECT e.session_id, e.kind, e.other_kind, e.other_ref, e.other_session, e.title, e.why, e.by_kind, e.source, e.created_at, s.short_id, "
            "w.title FROM card_edge e LEFT JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.other_session "
            "LEFT JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
            f"WHERE e.tenant_id = %(t)s AND e.removed_at IS NULL AND e.session_id IS NOT NULL{where_own}", values).fetchall():
        add(sid, kind, {"kind": other_kind, "ref": other_ref, "session_id": other_session, "short_id": short, "title": title or work_title},
            why, by_kind, source, created_at)
    for sid, kind, other_session, why, by_kind, source, created_at, short, title in conn.execute(
            "SELECT e.session_id, e.kind, e.other_session, e.why, e.by_kind, e.source, e.created_at, s.short_id, w.title FROM card_edge e "
            "JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
            f"WHERE e.tenant_id = %(t)s AND e.removed_at IS NULL AND e.other_session IS NOT NULL AND e.kind <> 'origin'{where_other}",
            values).fetchall():
        add(other_session, INVERSE[kind], {"kind": "ticket", "ref": short, "session_id": sid, "short_id": short, "title": title},
            why, by_kind, source, created_at, inverse=True)
    # A link to a card from a node that is not one (a Dossier that discusses it, a pull request that implements it; links.py).
    for kind, other_session, from_kind, from_ref, why, by_kind, source, created_at in conn.execute(
            "SELECT e.kind, e.other_session, e.from_kind, e.from_ref, e.why, e.by_kind, e.source, e.created_at FROM card_edge e "
            f"WHERE e.tenant_id = %(t)s AND e.removed_at IS NULL AND e.session_id IS NULL AND e.other_session IS NOT NULL{where_other}",
            values).fetchall():
        add(other_session, INVERSE.get(kind, kind), {"kind": from_kind, "ref": from_ref, "session_id": None, "short_id": None, "title": None},
            why, by_kind, source, created_at, inverse=True)
    for found in out.values():
        found.sort(key=lambda e: (EDGE_ORDER.get(e["kind"], 9), e["since"]))
    return out


EDGE_ORDER = {"waits_on": 0, "blocks": 1, "part_of": 2, "parts": 3, "handed_off_from": 4, "handed_off_to": 5, "origin": 6}
# The graph's other links (links.py) come after a card's own edges, in the order their kinds were listed.
