"""Answers Plan keeps for the next tick: conditional requests for what
rarely changes (docs/how-it-works.md, "What Plan cost").

Plan reads the same things of this repository every tick: the ledgers'
issue list and their comments (two months of them), and the workflow runs
the ledger lines name, to check that each line was written by one of our own
runs (`run_ok`). Most of them have not changed since the tick before. GitHub
answers a request that carries the ETag of its last answer
(`If-None-Match`) with `304 Not Modified` when nothing changed, and a 304
does not count against the rate limit.

So each answer to one of those reads is kept with its ETag (`Kept`), and the
next tick sends the ETag; on a 304 it uses the kept answer, byte for byte
what GitHub said before. What is kept, of this organisation's repositories
only:

* the ledgers' issue list (`issues?labels=<state label>`);
* the comments of an issue or pull request of this repository
  (`issues/<n>/comments`, all pages), the ledgers' and any other's;
* an issue of this repository (`issues/<n>`), never a pull request's own
  answer (`pulls/<n>`: whether it can be merged changes without its
  `updated_at`);
* a comparison of two commits named by their full SHAs
  (`compare/<sha>...<sha>`), in any repository of the organisation, only
  its status, counts and commits' SHAs.

Nothing of another repository's text is kept (the coordinator, 2026-12-03): a target repository's issues and comments are always read in
full, and a comparison never keeps a file's name, a patch or a commit's
words. A kept file that holds a target repository's issue or comments is
refused whole (`load`).
* a workflow run of this repository (`actions/runs/<id>`), only once it is
  `completed`: a run queued or in progress is never kept, so it is always
  read afresh.

GitHub's ETag of an answer is the token's, and every tick mints its own
installation token, so across ticks the 304 never comes (2026-12-03: two
ticks five minutes apart kept 37 ledger pages, 35 of them with the same
bytes and every one with another ETag). So a kept answer is used without
asking when something read this tick says it cannot have changed
(`without_asking`):

* a page of comments (`_usable`): one read a repository of its comments
  written or edited since its kept pages were last known good (`changes`,
  scripts/plan.py `comment_changes`; a call for each 100, up to 1,500 of them) and an issue
  list read this tick that gives the issue. A page is used as it was kept
  only when the list gives the issue as many comments as its kept pages
  hold and the changes add (none deleted), none of the page's comments was
  edited since (its `updated_at`), and it is not the issue's last page while
  comments were added to it;
* an issue: an issue list read this tick gives it with the same
  `updated_at` as the kept one;
* a comparison of two commits: always (what lies between two commits never
  changes), carried from tick to tick even when not asked for, at most
  COMPARE_MOST and COMPARE_BYTES, the ones used longest ago dropped first;
* a finished run: until the runs listing shows it changed, or its refresh.

Any doubt (the changes not all read; a kept answer out of shape; an issue
no list gave, or gave otherwise) is a full read, as before. A page or an
issue is read afresh at least once a day all the same (between
REFRESH_HOURS / 2 and REFRESH_HOURS since GitHub last gave it). Plan
changes nothing, so one asked again the same tick is the same kept answer.

Two more things carry from tick to tick, for when the session store cannot
be read (2026-12-12: the broker crash-looped, the store's runs answered 503,
and each Plan asked about 1,700 runs of GitHub, 2,200 calls, past its job's
15 minutes):

* the store's own completed runs this Plan held (`store_runs`, the compact
  records of agentlib/ledgerread.py `runs_of`), at most STORE_RUNS_MOST and
  STORE_RUNS_BYTES, the newest first. A tick whose fetch of them failed
  answers its run checks from these (`carried_runs`), the same records the
  store gave the tick before; a tick that got them from the store keeps the
  store's;
* a file over MAX_BYTES sheds its biggest answers first until it fits
  (`shed`), instead of keeping nothing: a tick that kept nothing made the
  next one read everything again, and that one was too big to keep in turn.
  Each answer saves one call however big it is, so the biggest go first: a
  page of a ledger's comments is about 560 KB, a finished run a few. Until
  2026-12-16 only finished runs were shed; the ledgers' comment pages grew
  past 42 MB, shedding every run could not make room, nothing was kept from
  04:15 UTC on, and each Plan asked about 100 more runs of GitHub and took a
  third longer (tick wall time 18 -> 30 minutes).

Between ticks they live in the tick's own artifact `plan-kept`, kept a day
(tick.yml), left only by a full Plan (scripts/plan.py `KEPT_AFTER`). The
next tick takes the newest one from a tick.yml run on the default branch
started by the schedule or a dispatch, looking back past ticks that yielded
and kept none, checks the artifact's digest and every answer's own, and uses
none of it when anything is out of place: then every read is a full read, as
before (scripts/plan_kept.py).
No Actions cache: a cache one job writes another reads (tests/test_workflows.py).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.parse

from . import stopturn

__all__ = ["Kept", "SCHEMA", "MAX_BYTES", "REFRESH_HOURS"]

SCHEMA = 2
# The most the kept answers may hold, as JSON.
MAX_BYTES = 48 * 1024 * 1024
# The most questions kept for the next Plan to ask ahead (agentlib/readahead.py MAX_QUESTIONS).
QUESTIONS_MOST = 5000
# Answers within this many bytes of each other count as the same size when
# shedding (`shed`): the longest-read of them goes first.
SHED_STEP = 64 * 1024
_RUN = re.compile(r"/repos/(?P<org>[^/]+)/(?P<repo>[^/]+)/actions/runs/(?P<id>[0-9]{1,15})\Z")
# A listing of this repository's runs (all, or one workflow's): what
# `load_runs` reads first, newest first, which says whether a kept run is
# still as it was.
_RUNS_LIST = re.compile(r"/repos/(?P<org>[^/]+)/(?P<repo>[^/]+)/actions/(?:workflows/[^/]+/)?runs\Z")
# A kept run is used without asking GitHub for at most this long since it
# was last read from GitHub, then read afresh. Each run's own bound lies
# between REFRESH_HOURS / 2 and REFRESH_HOURS (by its id), so the refreshes
# spread over the ticks of the day instead of landing in one.
REFRESH_HOURS = 24
_LIST = re.compile(r"/repos/(?P<org>[^/]+)/(?P<repo>[^/]+)/issues\Z")
# A later page of an issue list, as GitHub links to it.
_LIST_PAGE = re.compile(r"/repositories/[0-9]{1,15}/issues\Z")
_COMMENTS = re.compile(r"/(?:repos/(?P<org>[^/]+)/(?P<repo>[^/]+)|repositories/(?P<rid>[0-9]{1,15}))/issues/(?P<n>[0-9]{1,10})/comments\Z")
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')
_ISSUE_URL = re.compile(r"/issues/(?P<n>[0-9]{1,10})\Z")
_ISSUE = re.compile(r"/repos/(?P<org>[^/]+)/(?P<repo>[^/]+)/issues/(?P<n>[0-9]{1,10})\Z")
# A comparison of two commits by their full SHAs (never a branch, a tag or a
# short SHA, which can come to name another commit).
_COMPARE = re.compile(r"/repos/(?P<org>[^/]+)/(?P<repo>[^/]+)/compare/(?P<base>[0-9a-f]{40})\.\.\.(?P<head>[0-9a-f]{40})\Z")
# The most comparisons kept, and the most bytes of them, the ones used
# longest ago dropped first.
COMPARE_MOST = 1000
COMPARE_BYTES = 4 * 1024 * 1024
# The changes are asked for from this long before the kept pages were last
# known good: against the runners' clocks and GitHub's lists running behind.
CHANGES_MARGIN = 15 * 60
# The most pages a ledger has (two months of the Runs ledger: 13 on 2026-12-03).
MOST_PAGES = 100
# The most of the store's runs carried to the next tick, and the most bytes
# of them (2026-12-12: 1,584 runs of about 400 bytes each).
STORE_RUNS_MOST = 6000
STORE_RUNS_BYTES = 8 * 1024 * 1024


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class Kept:
    """The kept answers of one Plan: what the tick before left (`load`), and
    what this one read (`dump`, only what was used or read this time)."""

    def __init__(self, org: str, control: str, state_label: str, bot: str, entries: dict | None = None):
        self.org, self.control, self.state_label, self.bot = org.lower(), control.lower(), state_label, bot
        self.stops = stopturn.Rotation()
        # url -> {"etag", "body" (bytes), "link", "read_at", "checked_at"}
        self._old: dict = dict(entries or {})
        self._new: dict = {}
        # The ledgers' issue numbers (from the list), and the later pages of
        # the comments read this tick GitHub linked to: url -> (repo, number).
        self.ledgers: set = set()
        self._pages: dict = {}
        # The later pages of the issue lists read this tick: url -> repo.
        self._list_pages: dict = {}
        # Answers GitHub said had not changed (304), for the cost line; and
        # what was used without asking GitHub at all (`without_asking`):
        # finished runs, comment pages, issues and comparisons.
        self.not_modified = 0
        self.kept_used = 0
        self.pages_used = 0
        self.issues_used = 0
        self.compares_used = 0
        # What says whether a kept page of comments changed (set by
        # scripts/plan.py `comment_changes`): changes(repo, since) -> the
        # repository's issue comments written or edited since then (an ISO
        # time), every one, or None when they could not all be read. None:
        # kept comment pages are only asked again with their ETag.
        self.changes = None
        self._changes: dict = {}      # repo -> {number: {comment id: updated_at}} or None, asked once a tick
        self._changes_at: dict = {}   # repo -> when it was asked
        # What the issue lists read this tick gave, (repo, number) ->
        # (comments, updated_at); and per issue the kept pages of its
        # comments that may be used without asking (`_usable`).
        self._listed: dict = {}
        self._usable_pages: dict = {}
        self._chains: dict | None = None
        # The store's completed runs of this repository: the ones this Plan
        # held, to carry (set by scripts/plan.py before `dump`), and the ones
        # the tick before carried (`load`), for when the store cannot be read.
        # run id -> record (agentlib/ledgerread.py `runs_of`).
        self.store_runs: dict = {}
        self.carried_runs: dict = {}
        # Answers dropped to fit MAX_BYTES (`shed`): finished runs, and the rest.
        self.runs_shed = 0
        self.others_shed = 0
        # The incremental Plan's issues (agentlib/incremental.py `Objects`):
        # the tick before's section as it came (`load`), and this tick's,
        # set by scripts/plan.py, written by `dump`. Digests only.
        self.carried_objects = None
        # The plain reads of the Plan that kept these answers, in its order (agentlib/readahead.py `AskAhead`).
        self.questions: list = []
        self.objects = None

    # ------------------------------------------------------------ which reads

    def _ours(self, org, repo) -> bool:
        return (org or "").lower() == self.org and (repo or "").lower() == self.control

    def _in_org(self, org) -> bool:
        return (org or "").lower() == self.org

    def kind(self, url: str) -> str:
        """`run`, `list`, `comments`, `issue`, `compare`, `issues` (an issue
        list: learnt from, never kept) or '' (neither)."""
        parts = urllib.parse.urlsplit(url)
        path, query = parts.path, urllib.parse.parse_qs(parts.query)
        found = _RUN.search(path)
        if found and self._ours(found["org"], found["repo"]) and not parts.query:
            return "run"
        found = _LIST.search(path)
        if found and self._in_org(found["org"]):
            if self._ours(found["org"], found["repo"]) and query.get("labels") == [self.state_label] and "since" not in query:
                return "list"
            return "issues"
        if _LIST_PAGE.search(path) and url in self._list_pages:
            return "issues"
        found = _COMMENTS.search(path)
        if found and "since" not in query:
            if found["rid"] is not None:
                return "comments" if url in self._pages else ""
            if self._ours(found["org"], found["repo"]) and query == {"per_page": ["100"]}:
                return "comments"
        found = _ISSUE.search(path)
        if found and self._ours(found["org"], found["repo"]) and not parts.query:
            return "issue"
        found = _COMPARE.search(path)
        if found and self._in_org(found["org"]) and set(query) <= {"per_page"}:
            return "compare"
        return ""

    def is_runs_list(self, url: str) -> bool:
        found = _RUNS_LIST.search(urllib.parse.urlsplit(url).path)
        return bool(found and self._ours(found["org"], found["repo"]))

    # ------------------------------------------------------------ without asking

    def without_asking(self, url: str, now: float | None = None) -> tuple[bytes, str] | None:
        """A kept answer used without asking GitHub (decided 2026-12-02: the
        ETag of an answer is the token's, and every tick has its own, so a
        304 never comes): a page of an issue's comments that cannot have
        changed (`_page_without_asking`), an issue the lists show unchanged
        (`_issue_without_asking`), a comparison of two commits
        (`_compare_without_asking`), or a finished run of this repository.

        A run: only one that was `completed` when it was read; not once the
        runs listing showed it changed (`observe_runs`); and not once its own
        refresh bound since it was last read from GitHub has passed (then it
        is read afresh). A finished run's record does not change unless the
        run is started again, and a kept one that is older than the truth can
        only fail a line's check (agentlib/starts.py `run_checks_out`: the
        lifetime it gives ends earlier), never pass one."""
        kind = self.kind(url)
        now = time.time() if now is None else now
        if kind == "comments":
            return self._page_without_asking(url, now)
        if kind == "issue":
            return self._issue_without_asking(url, now)
        if kind == "compare":
            return self._compare_without_asking(url, now)
        if kind != "run":
            return None
        entry = self._new.get(url) or self._old.get(url)
        if not entry or not entry.get("read_at") or not _completed(entry["body"]):
            return None
        if now - entry["read_at"] >= _refresh_seconds(url):
            return None
        self._new[url] = entry
        self.kept_used += 1
        return entry["body"], entry["link"]

    # ------------------------------------------------------------ a page of comments, without asking

    def _where(self, url: str) -> tuple | None:
        """(repo, number) of a page of an issue's comments."""
        found = _COMMENTS.search(urllib.parse.urlsplit(url).path)
        if not found:
            return None
        if found["rid"] is None:
            return found["repo"].lower(), int(found["n"])
        return self._pages.get(url)

    def _page_without_asking(self, url: str, now: float) -> tuple[bytes, str] | None:
        """A kept page of an issue's comments that cannot have changed (`_usable`)."""
        entry = self._old.get(url)
        if self.changes is None or not entry or now - entry["read_at"] >= _refresh_seconds(url):
            return None
        where = self._where(url)
        if where is None or url not in self._usable(where, now):
            return None
        entry = dict(entry, checked_at=self._changes_at.get(where[0], now))
        self._new[url] = entry
        self.pages_used += 1
        self._learn(url, entry["body"], entry["link"])
        return entry["body"], entry["link"]

    def _usable(self, where: tuple, now: float) -> set:
        """The URLs of the issue's kept pages of comments that are as GitHub
        would give them now; empty at any doubt. Decided once a tick."""
        if where in self._usable_pages:
            return self._usable_pages[where]
        usable = self._usable_pages[where] = set()
        count, chain = (self._listed.get(where) or (None, None))[0], self._old_chains().get(where)
        if count is None or not chain:
            return usable
        changes = self._changed(where[0], now)
        if changes is None:
            return usable
        kept, pages = {}, []
        for url in chain:
            # The chain is worked out once a tick, but a page of it read from
            # GitHub since (`answered`) is no longer kept: the issue's pages
            # are then read in full (2026-12-07: control#705's first page,
            # every tick failed with a KeyError for two hours).
            if url not in self._old:
                return usable
            try:
                comments = json.loads(self._old[url]["body"] or b"null")
            except ValueError:
                return usable
            if not isinstance(comments, list):
                return usable
            ids = {}
            for comment in comments:
                if not isinstance(comment, dict) or not _an_id(comment.get("id")) or comment["id"] in kept or comment["id"] in ids:
                    return usable
                ids[comment["id"]] = comment.get("updated_at")
            kept.update(ids)
            pages.append((url, ids))
        changed = changes.get(where[1], {})
        added = {i for i in changed if i not in kept}
        edited = {i for i, updated in changed.items() if i in kept and updated != kept[i]}
        if count != len(kept) + len(added):
            return usable
        for place, (url, ids) in enumerate(pages):
            if (added and place == len(pages) - 1) or edited & ids.keys():
                continue
            usable.add(url)
        return usable

    def _old_chains(self) -> dict:
        """(repo, number) -> the issue's kept pages of comments in order,
        from its first to the one that links to no next; only an issue whose
        every page is kept."""
        if self._chains is not None:
            return self._chains
        self._chains = {}
        for first in list(self._old):               # a copy, as in `observe_runs`
            parts = urllib.parse.urlsplit(first)
            found = _COMMENTS.search(parts.path)
            if not (found and found["rid"] is None and self._ours(found["org"], found["repo"]) and urllib.parse.parse_qs(parts.query) == {"per_page": ["100"]}):
                continue
            chain, url = [], first
            while url is not None:
                if url not in self._old or url in chain or len(chain) >= MOST_PAGES:
                    chain = []
                    break
                chain.append(url)
                found_next = _NEXT.search(self._old[url]["link"] or "")
                url = found_next.group(1) if found_next else None
            if chain:
                self._chains[(found["repo"].lower(), int(found["n"]))] = chain
        return self._chains

    def _changed(self, repo: str, now: float) -> dict | None:
        """{issue number: {comment id: updated_at}} of the repository's
        comments written or edited since its kept pages were last known good,
        less the margin; None when they could not all be read. Asked once a
        tick for each repository."""
        if repo in self._changes:
            return self._changes[repo]
        self._changes[repo] = None
        known = [self._old[url].get("checked_at") or self._old[url]["read_at"]
                 for (name, _n), chain in self._old_chains().items() if name == repo for url in chain if url in self._old]
        if not known or self.changes is None:
            return None
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max(0.0, min(known) - CHANGES_MARGIN)))
        self._changes_at[repo] = now
        try:
            found = self.changes(repo, since)
        except Exception:  # noqa: BLE001 - any doubt: the comments are read in full
            return None
        if not isinstance(found, list):
            return None
        out: dict = {}
        for comment in found:
            issue = _ISSUE_URL.search(str(comment.get("issue_url") or "")) if isinstance(comment, dict) else None
            if not issue or not _an_id(comment.get("id")):
                return None
            out.setdefault(int(issue["n"]), {})[comment["id"]] = comment.get("updated_at")
        self._changes[repo] = out
        return out

    # ------------------------------------------------------------ an issue, without asking

    def _issue_without_asking(self, url: str, now: float) -> tuple[bytes, str] | None:
        """A kept issue that an issue list read this tick gives with the same
        `updated_at` as the kept one. Any change to an issue
        (its body, title, state, labels, assignees, a comment) moves its
        `updated_at`."""
        entry = self._old.get(url)
        if not entry or now - entry["read_at"] >= _refresh_seconds(url):
            return None
        found = _ISSUE.search(urllib.parse.urlsplit(url).path)
        listed = self._listed.get((found["repo"].lower(), int(found["n"])))
        try:
            kept = json.loads(entry["body"] or b"null")
        except ValueError:
            return None
        if not listed or not isinstance(kept, dict) or kept.get("number") != int(found["n"]) or not isinstance(kept.get("updated_at"), str):
            return None
        if listed[1] != kept["updated_at"]:
            return None
        self._new[url] = dict(entry, checked_at=now)
        self.issues_used += 1
        return entry["body"], entry["link"]

    # ------------------------------------------------------------ a comparison, without asking

    def _compare_without_asking(self, url: str, now: float) -> tuple[bytes, str] | None:
        """A comparison of two commits named by their full SHAs: what lies
        between two commits never changes, so a kept one is always used."""
        entry = self._new.get(url) or self._old.get(url)
        if not entry:
            return None
        self._new[url] = dict(entry, checked_at=now)
        self.compares_used += 1
        return entry["body"], entry["link"]

    def observe_runs(self, body: bytes) -> None:
        """The runs listing `load_runs` reads: a kept run it shows with
        another `updated_at` or `run_attempt` (started again) is dropped, and
        read afresh when it is asked for."""
        try:
            runs = (json.loads(body or b"{}") or {}).get("workflow_runs") or []
        except (ValueError, AttributeError):
            return
        listed = {}
        for run in runs:
            if isinstance(run, dict) and isinstance(run.get("id"), int):
                listed[run["id"]] = (run.get("updated_at"), run.get("run_attempt"), run.get("status"))
        for store in (self._old, self._new):
            for url in [u for u in list(store) if self.kind(u) == "run"]:           # a copy: questions asked ahead are kept meanwhile
                found = _RUN.search(urllib.parse.urlsplit(url).path)
                seen = listed.get(int(found["id"])) if found else None
                if seen is None:
                    continue
                try:
                    kept = json.loads(store[url]["body"])
                except ValueError:
                    kept = {}
                if seen != (kept.get("updated_at"), kept.get("run_attempt"), kept.get("status")):
                    store.pop(url, None)

    # ------------------------------------------------------------ one request

    def etag(self, url: str) -> str | None:
        """The ETag to send with this request, or None."""
        entry = self._old.get(url) or self._new.get(url)
        return entry["etag"] if entry and self.kind(url) else None

    def unchanged(self, url: str) -> tuple[bytes, str]:
        """GitHub said 304: the kept answer (its body, its Link header)."""
        now = time.time()
        entry = dict(self._old.get(url) or self._new[url], read_at=now, checked_at=now)
        self._new[url] = entry
        self.not_modified += 1
        self._learn(url, entry["body"], entry["link"])
        return entry["body"], entry["link"]

    def answered(self, url: str, etag: str | None, body: bytes, link: str) -> None:
        """GitHub answered 200: keep it if it is one to keep."""
        kind = self.kind(url)
        self._old.pop(url, None)
        if not kind:
            return
        self._learn(url, body, link)
        if kind == "compare":
            # Only what the readers take of it (agentlib/github.py
            # `compare_status`, agentlib/shipments.py `_carried`), never a
            # target repository's file names, patches or commit messages.
            body, etag = _compare_kept(body), etag or "-"
        if kind == "issues" or not etag or body is None or (kind == "run" and not _completed(body)):
            self._new.pop(url, None)
            return
        now = time.time()
        self._new[url] = {"etag": etag, "body": body, "link": link or "", "read_at": now, "checked_at": now}

    def _learn(self, url: str, body: bytes, link: str) -> None:
        kind = self.kind(url)
        if kind in ("list", "issues"):
            found = _LIST.search(urllib.parse.urlsplit(url).path)
            repo = found["repo"].lower() if found else self._list_pages[url]
            following = _NEXT.search(link or "")
            if following:
                self._list_pages[following.group(1)] = repo
            try:
                issues = json.loads(body or b"[]")
            except ValueError:
                issues = []
            for issue in issues if isinstance(issues, list) else []:
                if not isinstance(issue, dict) or not _an_id(issue.get("number")):
                    continue
                if kind == "list" and (issue.get("user") or {}).get("login") == self.bot:
                    self.ledgers.add(issue["number"])
                count = issue.get("comments")
                if isinstance(count, int) and not isinstance(count, bool) and count >= 0 and isinstance(issue.get("updated_at", ""), str):
                    self._listed[(repo, issue["number"])] = (count, issue.get("updated_at"))
        if kind == "comments":
            found, where = _NEXT.search(link or ""), self._where(url)
            if found and where is not None:
                self._pages[found.group(1)] = where

    # ------------------------------------------------------------ between ticks

    def dump(self, run_id: int) -> dict:
        """What the next tick may use: this Plan's answers, each with its digest."""
        entries = []
        for url, entry in sorted(self._dumped().items()):
            body = entry["body"]
            entries.append({"url": url, "etag": entry["etag"], "link": entry["link"], "sha256": digest(body), "body": body.decode("utf-8"),
                            "read_at": int(entry.get("read_at") or 0), "checked_at": int(entry.get("checked_at") or entry.get("read_at") or 0)})
        out = {"schema": SCHEMA, "run_id": int(run_id), "org": self.org, "control": self.control, "entries": entries,
               "stop_cursor": self.stops.dump()}
        if self.objects is not None:
            out["objects"] = self.objects.dump()
        # This Plan's plain reads in its order, for the next full Plan to ask ahead (agentlib/readahead.py).
        if self.questions:
            out["questions"] = [q for q in self.questions if isinstance(q, str)][:QUESTIONS_MOST]
        records = _store_records(self.store_runs)
        if records:
            text = json.dumps(records, sort_keys=True, separators=(",", ":"))
            out["store_runs"] = {"records": records, "sha256": digest(text.encode("utf-8"))}
        return out

    def shed(self, most_bytes: int) -> int:
        """Drop kept answers, the biggest first (each saves one call, whatever
        its size), until their bodies are at least `most_bytes` fewer. How
        many it dropped. An answer dropped is read afresh next tick, as with
        no file: nothing else changes. Comparisons (kept apart, `_dumped`)
        are never dropped here."""
        # By size in steps of SHED_STEP (a ledger page before any run), then
        # the longest-read first, as runs alone were before.
        ranked = sorted((url for url in self._new if self.kind(url) != "compare"),
                        key=lambda url: (-(len(self._new[url].get("body") or "") // SHED_STEP), self._new[url].get("read_at") or 0, url))
        dropped = freed = 0
        for url in ranked:
            if freed >= most_bytes:
                break
            run = self.kind(url) == "run"
            freed += len(self._new.pop(url).get("body") or "") + len(url) + 200
            dropped += 1
            if run:
                self.runs_shed += 1
            else:
                self.others_shed += 1
        return dropped

    def shed_runs(self, most_bytes: int) -> int:
        """Drop kept finished runs, the longest-read first, until their
        bodies are at least `most_bytes` fewer. How many it dropped. A run
        dropped is read afresh next tick, as with no file: nothing else
        changes."""
        runs = sorted((url for url in self._new if self.kind(url) == "run"), key=lambda url: (self._new[url].get("read_at") or 0, url))
        dropped = freed = 0
        for url in runs:
            if freed >= most_bytes:
                break
            freed += len(self._new.pop(url)["body"]) + len(url) + 200
            dropped += 1
        self.runs_shed += dropped
        return dropped

    def _dumped(self) -> dict:
        """This Plan's answers, and the comparisons kept before it did not
        ask for (they never change): at most COMPARE_MOST of them and
        COMPARE_BYTES, the ones used longest ago dropped first."""
        out = {url: entry for url, entry in self._new.items() if self.kind(url) != "compare"}
        compares = {url: entry for url, entry in self._old.items() if _COMPARE.search(urllib.parse.urlsplit(url).path)}
        compares.update((url, entry) for url, entry in self._new.items() if self.kind(url) == "compare")
        size = 0
        for url, entry in sorted(compares.items(), key=lambda item: (-(item[1].get("checked_at") or item[1]["read_at"]), item[0]))[:COMPARE_MOST]:
            size += len(entry["body"])
            if size > COMPARE_BYTES:
                break
            out[url] = entry
        return out

    @classmethod
    def load(cls, document, org: str, control: str, state_label: str, bot: str, run_id: int | None = None) -> tuple["Kept", str]:
        """(the kept answers, '') or (none, why none): a document of another
        shape, another repository or another run, an answer whose digest is
        not its body's, or a run that was not completed is all refused
        together, never in part."""
        empty = cls(org, control, state_label, bot)
        if not isinstance(document, dict) or document.get("schema") != SCHEMA:
            return empty, "not the kept answers' shape"
        if str(document.get("org")) != org.lower() or str(document.get("control")) != control.lower():
            return empty, "another repository's"
        if run_id is not None and document.get("run_id") != run_id:
            return empty, "not the run's own"
        entries = {}
        for item in document.get("entries") or []:
            try:
                url, body = str(item["url"]), str(item["body"]).encode("utf-8")
                etag, link = str(item["etag"]), str(item.get("link") or "")
                read_at = item.get("read_at")
                # When the answer was last known good (a ledger page): read_at in older files.
                checked_at = item.get("checked_at", read_at)
                for value in (read_at, checked_at):
                    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                        raise TypeError("read_at")
            except (KeyError, TypeError):
                return empty, "an answer out of shape"
            if digest(body) != item.get("sha256"):
                return empty, "an answer does not match its digest"
            if not url.startswith("https://") or not etag:
                return empty, "an answer out of shape"
            entries[url] = {"etag": etag, "body": body, "link": link, "read_at": float(read_at), "checked_at": float(checked_at)}
        kept = cls(org, control, state_label, bot, entries)
        kept.carried_runs = _carried(document.get("store_runs"))
        kept.carried_objects = document.get("objects")
        # The last Plan's plain reads (agentlib/readahead.py): addresses only; anything else in the list makes the
        # list empty, never the answers. Only this client's own API's are ever asked ahead (`AskAhead`).
        questions = document.get("questions") or []
        kept.questions = ([q for q in questions[:QUESTIONS_MOST]] if isinstance(questions, list)
                          and all(isinstance(q, str) and q.startswith(("https://", "http://")) and len(q) < 2048 for q in questions[:QUESTIONS_MOST]) else [])
        stops = stopturn.restore(document.get("stop_cursor"))
        if stops is None:
            return empty, "a stop cursor out of shape"
        kept.stops = stops
        for url, entry in entries.items():
            path = urllib.parse.urlsplit(url).path
            found = _COMMENTS.search(path) or _ISSUE.search(path)
            if found and found["repo"] is not None and not kept._ours(found["org"], found["repo"]):
                return empty, "another repository's issue or comments"
            if _RUN.search(urllib.parse.urlsplit(url).path) and not _completed(entry["body"]):
                return empty, "a run that was not completed"
            if _COMPARE.search(urllib.parse.urlsplit(url).path) and _compare_kept(entry["body"]) != entry["body"]:
                return empty, "a comparison out of shape"
        return kept, ""


def _store_record(record) -> bool:
    """A record of the store's completed run, as agentlib/ledgerread.py
    `runs_of` takes one."""
    return (isinstance(record, dict) and _an_id(record.get("id")) and record.get("status") == "completed"
            and isinstance(record.get("path"), str) and isinstance(record.get("created_at"), str))


def _store_records(runs: dict) -> list:
    """The store's runs to carry: completed ones only, the newest (largest
    id) first, at most STORE_RUNS_MOST and STORE_RUNS_BYTES; by id."""
    out, size = [], 0
    for run_id in sorted((i for i in runs if _an_id(i)), reverse=True)[:STORE_RUNS_MOST]:
        record = runs[run_id]
        if not _store_record(record) or record["id"] != run_id:
            continue
        size += len(json.dumps(record, separators=(",", ":")))
        if size > STORE_RUNS_BYTES:
            break
        out.append(record)
    return sorted(out, key=lambda r: r["id"])


def _carried(part) -> dict:
    """The store's runs the tick before carried, {run id: record}, or none
    at all when anything of them is out of place (its digest, a record):
    then the run checks ask GitHub, as before."""
    if not isinstance(part, dict) or not isinstance(part.get("records"), list):
        return {}
    records = part["records"]
    text = json.dumps(records, sort_keys=True, separators=(",", ":"))
    if digest(text.encode("utf-8")) != part.get("sha256") or len(records) > STORE_RUNS_MOST:
        return {}
    if not all(_store_record(r) for r in records):
        return {}
    return {r["id"]: r for r in records}


def _refresh_seconds(url: str) -> float:
    """This run's bound: between half of REFRESH_HOURS and all of it, by a
    hash of its address, so the day's refreshes spread over its ticks."""
    share = int(hashlib.sha256(url.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF
    return REFRESH_HOURS * 3600 * (0.5 + share / 2)


def _compare_kept(body: bytes) -> bytes | None:
    """What is kept of a comparison: its status, counts and commits' SHAs."""
    try:
        found = json.loads(body or b"null")
    except ValueError:
        return None
    if not isinstance(found, dict) or not isinstance(found.get("status"), str):
        return None
    kept = {key: found[key] for key in ("status", "ahead_by", "behind_by", "total_commits") if isinstance(found.get(key), (str, int))}
    shas = [c.get("sha") for c in found.get("commits") or [] if isinstance(c, dict)]
    if any(not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha) for sha in shas):
        return None
    kept["commits"] = [{"sha": sha} for sha in shas]
    return json.dumps(kept, separators=(",", ":")).encode()


def _an_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _completed(body: bytes) -> bool:
    try:
        run = json.loads(body or b"null")
    except ValueError:
        return False
    return isinstance(run, dict) and run.get("status") == "completed"
