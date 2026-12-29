"""Open tickets opened again on the lab forge when their repository moves
(scripts/reopen.py; agentlib/origins.py): who wrote what stays who wrote it,
a step cut short goes on, and nothing half done is believed. The forge is a
stand-in here; tests/reopen_proof.py does the same with a real one."""

import collections
import contextlib
import hashlib
import http.server
import io
import json
import os
import random
import re
import sys
import tempfile
import threading
import types
import unittest
import unittest.mock
import urllib.parse
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, os.path.join(HERE, "..", "sessions"))

import reopen  # noqa: E402
import ticketorigin  # noqa: E402  (the store's own checks)
from agentlib import decidinglabels, github, moved, origins  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from agentlib.forgeroute import Failed  # noqa: E402
from agentlib.forgetickets import ForgeTickets, digest  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

ENGINE = {"login": "forge-engine", "id": 1}
PEOPLE = {1: "acme-agent[bot]", 2: "owner"}
READY = "agent-ready"
CFG = types.SimpleNamespace(org="acme", bot_login="acme-agent[bot]", control_repo="agents", sessions_forge_people=PEOPLE, builders=None, label=lambda key: {"state": "agent-state", "digest": "digest"}[key],
                            labels={}, work_gpt_claude_labels=(), work_local_out_skip_labels=(), writers_lanes=(), writers_outside=(), exclude_repos=("old", "*-x"),
                            public_terms=("blue harbor",), public_patterns=())


def at(minute: int) -> str:
    return (datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%SZ")


class GitHub:
    """The repository as it was: {number: ticket}, every read counted."""

    def __init__(self):
        self.tickets, self.reads, self.there = {}, 0, True

    def add(self, number: int, author: str, body: str | None, *comments, labels=(), events=(), edits=(), **more) -> None:
        self.tickets[number] = {"issue": {"number": number, "title": f"Ticket {number}", "body": body, "state": "open", "state_reason": None, "comments": len(comments), "created_at": at(number),
                                          "updated_at": at(number + 900), "user": {"login": author, "id": 1000 + len(author)}, "labels": [{"name": n, "color": "00aabb", "description": "d"} for n in labels], **more},
                                "comments": [{"id": 5000 + number * 200 + n, "user": {"login": who, "id": 1000 + len(who)}, "body": text, "created_at": at(number + 10 + n), "editors": list(changed)}
                                             for n, (who, text, *changed) in enumerate(comments)],
                                "events": [{"event": kind, "actor": {"login": who}, "created_at": at(when), **({"label": {"name": label}} if label else {})} for kind, who, when, label in events],
                                "edits": [{"at": at(when), "deleted_at": at(gone[0]) if gone else None, "editor": who} for who, when, *gone in edits]}

    def _of(self, number, what):
        self.reads += 1
        return json.loads(json.dumps(self.tickets[number][what]))

    def issue(self, _owner, _repo, number):
        return self._of(number, "issue")

    def comments(self, _owner, _repo, number):
        return [{k: v for k, v in c.items() if k != "editors"} for c in self._of(number, "comments")]

    def issue_events(self, _owner, _repo, number):
        return self._of(number, "events")

    def issue_edits(self, _owner, _repo, number):
        return self._of(number, "edits")

    def issue_trust(self, _owner, _repo, number):
        return {"author": "", "editors": [], "comments": [{"id": c["id"], "editors": c["editors"]} for c in self._of(number, "comments")]}

    def open_items(self, _owner, repo):
        if not self.there:
            raise GitHubError(404, "GET", repo, "Not Found")
        return [json.loads(json.dumps(t["issue"])) for t in reversed(self.tickets.values()) if t["issue"]["state"] == "open"]

    def paginate(self, _path, _params=None, **_more):
        since = (_params or {}).get("since", "")
        return [json.loads(json.dumps(t["issue"])) for t in self.tickets.values() if t["issue"]["updated_at"] >= since]

    def repo(self, _owner, _repo):
        return {"open_issues_count": sum(t["issue"]["state"] == "open" for t in self.tickets.values())}


class Changing(GitHub):
    """People at work on it while it moves: before every `each`th read somebody changes something."""
    WHO = ("owner", "stranger", "builder", "acme-agent[bot]")

    def __init__(self, tickets: int, comments: int, each: int, seed: int = 1):
        super().__init__()
        self.random, self.each, self.minute, self.did, self.asked = random.Random(seed), each, 20000, collections.Counter(), 0
        for n in range(1, tickets + 1):
            self.add(n, self.WHO[n % 3], f"Ticket {n}\r\n\r\n- [ ] one\n" + "word " * 60, *((self.WHO[c % 4], f"comment {c} of {n}\n\n" + "said " * 20) for c in range(comments // tickets + (n <= comments % tickets))),
                     labels=(READY, "area/web")[:n % 3], events=(("labeled", "owner", n + 1, READY),))

    def _turn(self) -> None:
        self.asked += 1
        if self.each and self.asked % self.each == 0:
            self.change(self.random.choice(("title", "text", "comment", "comment", "comment edited", "comment deleted", "label on", "label off", "closed", "reopened", "opened", "a pull request")))

    def change(self, what: str) -> None:
        self.minute, pick = self.minute + 1, self.random.choice
        who, now, n = pick(self.WHO), at(self.minute), pick(sorted(self.tickets))
        ticket = self.tickets[n]
        issue, comments = ticket["issue"], ticket["comments"]
        event = lambda kind, **more: ticket["events"].append({"event": kind, "actor": {"login": who}, "created_at": now, **more})  # noqa: E731
        if what in ("opened", "a pull request"):
            n = max(self.tickets) + 1
            self.add(n, who, f"new {n}", **({"pull_request": {"merged_at": None}} if what != "opened" else {}))
            self.tickets[n]["issue"].update(updated_at=now, created_at=now)
        elif what == "title":
            issue["title"] = f"Ticket {n}, {self.minute}"
            event("renamed")
        elif what == "text":
            issue["body"] = f"other words {self.minute}"
            ticket["edits"].append({"at": now, "deleted_at": None, "editor": who})
        elif what == "comment":
            comments.append({"id": 10 ** 6 + self.minute, "user": {"login": who, "id": 1000 + len(who)}, "body": f"said {self.minute}", "created_at": now, "editors": []})
        elif what in ("comment edited", "comment deleted"):
            if not comments:
                return
            one = pick(comments)
            if what == "comment deleted":
                comments.remove(one)
            else:
                one.update(body=f"other {self.minute}", editors=one["editors"] + [who])
        elif what in ("label on", "label off"):
            name, has = pick((READY, "area/web", "agent-hold")), {row["name"] for row in issue["labels"]}
            if (name in has) == (what == "label on"):
                return
            issue["labels"] = [row for row in issue["labels"] if row["name"] != name] + ([{"name": name, "color": "00aabb", "description": "d"}] if what == "label on" else [])
            event("labeled" if what == "label on" else "unlabeled", label={"name": name})
        else:
            if issue["state"] == ("closed" if what == "closed" else "open") or "pull_request" in issue:
                return
            issue.update(state="closed" if what == "closed" else "open", state_reason="completed" if what == "closed" else None)
            event(what)
        self.tickets[n]["issue"].update(updated_at=now, comments=len(self.tickets[n]["comments"]))
        self.did[what] += 1

    def _of(self, number, what):
        self._turn()
        return super()._of(number, what)

    def open_items(self, owner, repo):
        self._turn()
        return super().open_items(owner, repo)

    def paginate(self, path, params=None, **more):
        self._turn()
        return super().paginate(path, params, **more)


def compare(gh: GitHub, client, repo: str = "app") -> collections.Counter:
    """Every number GitHub has, held against what the engine reads of it on the forge, and every open ticket there against GitHub's. How many of what are the same."""
    same: collections.Counter = collections.Counter()

    def hold(what: str, number: int, there, here) -> None:
        assert there == here, f"#{number}, {what}: {here!r} on the forge, {there!r} on GitHub"
        same[what] += len(there) if isinstance(there, list) else 1
    ours = {}
    for number, ticket in sorted(gh.tickets.items()):
        issue = ticket["issue"]
        if "pull_request" in issue:
            hold("pull requests left behind", number, issue["state"], client.pull("acme", repo, number)["state"])
            continue
        here = client.issue("acme", repo, number)
        if issue["state"] == "closed":
            hold("tickets closed on GitHub", number, (number, "closed", issue["state_reason"]), (here["number"], here["state"], here["state_reason"]))
            continue
        ours[here["number"]] = number
        hold("tickets", number, (issue["title"], issue["body"], "open", issue["user"]["login"], issue["created_at"], issue["comments"]),
             (here["title"], here["body"], here["state"], here["user"]["login"], here["created_at"], here["comments"]))
        hold("labels", number, sorted(row["name"] for row in issue["labels"]), sorted(row["name"] for row in here["labels"]))
        hold("comments", number, [(row["user"]["login"], row["body"], row["created_at"]) for row in ticket["comments"]],
             [(row["user"]["login"], row["body"], row["created_at"]) for row in client.comments("acme", repo, here["number"])])
        hold("events", number, [(row["event"], row["actor"]["login"], row["created_at"], (row.get("label") or {}).get("name")) for row in ticket["events"]],
             [(row["event"], row["actor"]["login"], row["created_at"], (row.get("label") or {}).get("name")) for row in client.issue_events("acme", repo, here["number"])])
        hold("edits", number, [(row["at"], row["editor"]) for row in ticket["edits"]], [(row["at"], row["editor"]) for row in client.issue_edits("acme", repo, here["number"])])
        hold("who edited a comment", number, [[who.removesuffix("[bot]") for who in row["editors"]] for row in ticket["comments"]], [row["editors"] for row in client.issue_trust("acme", repo, here["number"])["comments"]])
    listed = [row["number"] for row in client.open_items("acme", repo)]
    assert sorted(listed) == sorted(ours), f"open there and not on GitHub: {sorted(set(listed) - set(ours))}, or missing: {sorted(set(ours) - set(listed))}"
    same["open there, each of them GitHub's"] = len(listed)
    return same


def label(name: str, whose: str | None = None) -> dict:
    """As the forge gives one: the organisation's when it decides something, the repository's else."""
    whose = whose or ("orgs/acme" if decidinglabels.decides(name) else "repos/acme/app")
    number = 1 + sum(name.encode())
    return {"id": number, "name": name, "url": f"http://f/api/v1/{whose}/labels/{number}"}


class Forge:
    """What the forge has, its writes as the broker makes them (each key once), its answers as Forgejo gives them."""

    def __init__(self, first=100001):
        self.issues, self.timeline, self.next, self.ids, self.made, self.labels, self.writes, self.stop_at, self.minute, self.pulls, self.whose = {}, {}, first, 0, {}, {}, 0, None, 5000, [], None

    # -- the engine's writes, with agentlib/forgewrite.py's names
    def _wrote(self, key: str, make, *words):
        key = hashlib.sha256(json.dumps([key, *words]).encode()).hexdigest()       # as the broker binds a key to the words
        if key not in self.made:
            if self.stop_at == self.writes:
                raise GitHubError(503, "POST", "/v1/forge/issue", "away")
            self.writes += 1
            self.made[key] = make()
        return dict(self.made[key])

    def _row(self, number: int, kind: str, who: dict, **more) -> dict:
        self.ids, self.minute = self.ids + 1, self.minute + 1
        row = {"id": self.ids, "type": kind, "user": who, "created_at": at(self.minute), "updated_at": at(self.minute), **more}
        self.timeline[number].append(row)
        return row

    @staticmethod
    def _mark(key: str) -> str:
        return f"\n<!-- agent-write key={key} by=tick.yml#1 -->"

    def create_issue(self, _owner, _repo, title, body, labels, *, key):
        def make():
            number, self.next = self.next, self.next + 1
            self.timeline[number] = []
            self.issues[number] = {"id": number, "number": number, "title": title, "body": body + self._mark(key), "state": "open", "labels": [label(n, self.whose) for n in labels], "user": ENGINE, "pull_request": None,
                                   "created_at": at(self.minute), "updated_at": at(self.minute), "closed_at": None, "repository": {"full_name": "acme/app"}}
            for name in labels:
                self._row(number, "label", ENGINE, body="1", label=label(name, self.whose))
            return {"number": number}
        return self._wrote(key, make, title, body, labels)

    def comment(self, _owner, _repo, number, body, *, key):
        return self._wrote(key, lambda: self.say(number, ENGINE, body + self._mark(key)), number, body)

    def say(self, number: int, who: dict, body: str) -> dict:
        return self._row(number, "comment", who, body=body, issue_url=f"https://forge.example/acme/app/issues/{number}")

    def ensure_label(self, _owner, _repo, name, color, description):
        self.labels[name] = (color, description)

    def add_labels(self, _owner, _repo, number, labels):
        raise AssertionError("no ticket here has so many")

    def close_issue(self, _owner, _repo, number, reason):
        self.issues[number].update(state="closed", closed_at=at(self.minute))
        self._row(number, "close", ENGINE)

    # -- its answers
    def ask(self, path: str, params: dict):
        rest = path.removeprefix("repos/acme/app").strip("/")
        found = re.fullmatch(r"issues/(\d+)(?:/(comments|timeline))?", rest)
        if rest == "":
            return 200, {}, json.dumps({"full_name": "acme/app", "default_branch": "main"}).encode()
        if rest == "issues":
            rows = [self._issue(n) for n in sorted(self.issues, reverse=True) if params.get("state") in ("all", self.issues[n]["state"])]
        elif rest == "issues/comments":
            rows = [row for n in self.timeline for row in self._said(n)]
        elif rest == "pulls":
            rows = self.pulls
        elif found and int(found.group(1)) in self.issues:
            number = int(found.group(1))
            if found.group(2) is None:
                return 200, {}, json.dumps(self._issue(number)).encode()
            rows = self._said(number) if found.group(2) == "comments" else self.timeline[number]
        else:
            return 404, {}, b"{}"
        page = rows if found or rest == "issues/comments" else rows[50 * (params.get("page", 1) - 1):][:50]
        return 200, {"X-Total-Count": str(len(rows))}, json.dumps(page).encode()

    def _said(self, number: int) -> list:
        return [row for row in self.timeline[number] if row["type"] == "comment"]

    def _issue(self, number: int) -> dict:
        return {**self.issues[number], "comments": len(self._said(number))}


class Store:
    """The session store's rows, by its own checks (sessions/ticketorigin.py), and what it says of each edit."""

    def __init__(self):
        self.rows, self.last, self.edits, self.away = {}, None, [], False

    def origins(self, repo):
        if self.away:
            raise Failed("the broker answered 503")
        return [json.loads(json.dumps(row)) for row in self.rows.values()], json.loads(json.dumps(self.last))

    def keep_origin(self, what, body):
        ask = {"keep": ticketorigin.check_keep, "end": ticketorigin.check_end}[what]({"schema": 1, **json.loads(json.dumps(body))})
        assert ask is not None, body
        row = {name: ask[name] for name in (("number", "kind", "old", "origin") if what == "keep" else ("count", "digest", "at", "old", "twice"))}
        if what == "end":
            assert (row["count"], row["digest"]) == (len(self.rows), ticketorigin.digest_of(list(self.rows.values())))
            self.last = row
            return "kept"
        if self.last is not None or self.rows.get(row["number"], row) != row:
            return "differs"
        self.rows[row["number"]] = row
        return "kept"


def story() -> GitHub:
    gh = GitHub()
    gh.add(7, "stranger", "Do this.\r\n\r\n  code \u00e9 `x`\n", ("owner", "ready: yes"), ("github-actions[bot]", "<!-- agent run=1 -->\nstarted", "github-actions", ""), ("stranger", "changed", "owner"),
           labels=(READY, "area/web"), events=(("labeled", "owner", 20, READY), ("closed", "owner", 21, None), ("reopened", "stranger", 22, None), ("assigned", "owner", 23, None),
                                               ("labeled", "acme-agent[bot]", 24, "area/web"), ("renamed", "owner", 25, None)), edits=(("stranger", 15), ("", 18, 19)))
    gh.add(9, "acme-agent[bot]", None)
    gh.add(12, "owner", "waits-on: issue app#7 closed\nwaits-on: issue app#3 closed")
    gh.add(3, "owner", "done before", state="closed", state_reason="completed")
    gh.add(4, "owner", "not needed", state="closed", state_reason="not_planned")
    gh.add(5, "owner", "twice", state="closed", state_reason="duplicate")
    gh.add(6, "acme-agent[bot]", "Closes #3", state="closed", pull_request={"merged_at": at(30)})
    gh.add(8, "owner", "left", state="closed", pull_request={"merged_at": None})
    gh.add(10, "builder", "still open", pull_request={"merged_at": None})
    gh.add(11, "acme-agent[bot]", "the Runs ledger", ("github-actions[bot]", "a line"), labels=("agent-state",))
    return gh


def meaning(t: unittest.TestCase, client, raw, first: int = 100001) -> None:
    """What the planner reads of `story` once it moved, by the names it asks for: as GitHub said it. `client` reads with the origins, `raw` without."""
    a, b, c = first, first + 1, first + 2
    one = client.issue("acme", "app", a)
    t.assertEqual((one["number"], one["title"], one["body"], one["state"], one["user"]["login"], one["created_at"], one["comments"]),
                  (a, "Ticket 7", "Do this.\r\n\r\n  code \u00e9 `x`\n", "open", "stranger", at(7), 3))
    t.assertEqual({label["name"] for label in one["labels"]}, {READY, "area/web"})
    t.assertEqual([(i["number"], i["user"]["login"], i["body"]) for i in client.open_items("acme", "app")],
                  [(c, "owner", "waits-on: issue app#7 closed\nwaits-on: issue app#3 closed"), (b, "acme-agent[bot]", ""), (a, "stranger", one["body"])])
    t.assertEqual([(e["event"], e["actor"]["login"], e["created_at"], (e.get("label") or {}).get("name")) for e in client.issue_events("acme", "app", a)],
                  [("labeled", "owner", at(20), READY), ("closed", "owner", at(21), None), ("reopened", "stranger", at(22), None), ("labeled", "acme-agent[bot]", at(24), "area/web"),
                   ("renamed", "owner", at(25), None)])
    said = client.comments("acme", "app", a)
    t.assertEqual([(s["user"]["login"], s["body"], s["created_at"], s["updated_at"]) for s in said],
                  [("owner", "ready: yes", at(17), at(17)), ("github-actions[bot]", "<!-- agent run=1 -->\nstarted", at(18), at(18)), ("stranger", "changed", at(19), at(19))])
    t.assertEqual(client.comments("acme", "app", a, since=at(4000)), [], "nobody said it anew on the day of the move")
    t.assertEqual(client.repo_comments("acme", "app", at(4000)), [])
    t.assertEqual([(e["at"], e["editor"], e["deleted_at"]) for e in client.issue_edits("acme", "app", a)], [(at(15), "stranger", None), (at(18), "", at(19))])
    trust = client.issue_trust("acme", "app", a)
    t.assertEqual((trust["author"], trust["editors"], [(s["author"], s["editors"]) for s in trust["comments"]]),
                  ("stranger", ["stranger", ""], [("owner", []), ("github-actions", ["github-actions", ""]), ("stranger", ["owner"])]))
    t.assertTrue(client.seen_at("acme", "app", a, "owner", at(20)))
    for who, when in (("stranger", at(20)), ("owner", at(19))):
        t.assertFalse(client.seen_at("acme", "app", a, who, when))
    # Its number on GitHub is its own here still; those that did not move are what they had become there.
    t.assertEqual((client.issue("acme", "app", 7)["number"], client.issue("acme", "app", 7)["state"]), (a, "open"))
    t.assertEqual([(client.issue("acme", "app", n)["state"], client.issue("acme", "app", n)["state_reason"]) for n in (3, 4, 5, 11)],
                  [("closed", "completed"), ("closed", "not_planned"), ("closed", "not_planned"), ("open", None)])
    t.assertEqual([bool(client.pull("acme", "app", n)["merged_at"]) for n in (6, 8, 10)], [True, False, False])
    for read, number in ((client.issue, 6), (client.pull, 3), (client.issue, 77), (client.comments, 7)):
        with t.assertRaises(ForgeError):
            read("acme", "app", number)
    # People see where it is from.
    seen = raw.issue("acme", "app", a)
    t.assertEqual((seen["user"]["login"], seen["body"].split("\n")[0]), ("acme-agent[bot]", "> Moved here from GitHub, where it was #7, written by stranger on 2026-12-01."))


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.gh, self.forge, self.store = story(), Forge(), Store()
        self.clock = 0

    def raw(self, **more):
        return ForgeTickets(self.forge.ask, "acme", people=PEOPLE, **more)

    def client(self):
        return self.raw(edits=lambda _repo, number: [row for row in self.store.edits if row["number"] == number], origins=self.store.origins, now=lambda: datetime(2027, 1, 1, tzinfo=timezone.utc))

    def mover(self, **more):
        return reopen.Mover(CFG, self.gh, ForgeTickets(self.forge.ask, "acme"), self.forge, self.store, "app", **more)


class Moving(Case):
    def test_all_of_it_means_what_it_meant(self):
        mover = self.mover()
        self.assertEqual((mover.run(), mover.moved, mover.failed), ("all 3 are here: its tickets are read from the forge from now on", 3, []))
        self.assertEqual(self.store.last["old"], {"completed": [3], "not_planned": [4, 5], "open": [11], "merged": [6], "closed": [8], "open_pulls": [10]})
        self.assertEqual(self.forge.labels, {"area/web": ("00aabb", "d")}, "none that decides something is made in the repository")
        meaning(self, self.client(), self.raw())
        writes, reads = self.forge.writes, self.gh.reads
        self.assertEqual((self.mover().run(), self.forge.writes, self.gh.reads), ("", writes, reads), "and nothing more of it, nor of GitHub")

    def test_a_tick_leaves_it_to_a_run_of_its_own(self):
        mover = self.mover(elsewhere=lambda: True)
        self.assertEqual((mover.run(), mover.moved, self.forge.writes), ("a run of its own opens them now, and this tick leaves them to it", 0, 0))
        out, homes = io.StringIO(), types.SimpleNamespace(projects=[types.SimpleNamespace(name="app", home="forge", left_on_github=None), types.SimpleNamespace(name="new", home="forge", left_on_github=()),
                                                                    types.SimpleNamespace(name="web", home="github", left_on_github=None)])
        with unittest.mock.patch.object(reopen.config, "load", return_value=CFG), unittest.mock.patch.object(reopen.projects, "load_homes", return_value=homes), \
                unittest.mock.patch.object(reopen, "Route", return_value=self.store), unittest.mock.patch.object(reopen, "ForgeTickets", lambda *_a, **_k: ForgeTickets(self.forge.ask, "acme")), \
                unittest.mock.patch.object(reopen, "GitHub", return_value=self.gh), unittest.mock.patch.object(reopen, "ForgeWrite", return_value=self.forge), \
                unittest.mock.patch.object(self.store, "ask", None, create=True), contextlib.redirect_stdout(out):
            self.assertEqual((reopen.main(["over", "web"]), reopen.main(["over", "new"]), reopen.main(["over"]), self.forge.writes), (2, 2, 2, 0), "one at GitHub, one with nothing to bring over, none")
            self.assertEqual(reopen.main(["over", "app"]), 0)
        self.assertIn("app: 3 ticket(s) opened again; all 3 are here", out.getvalue())
        self.assertEqual(self.mover(elsewhere=self.fail).run(), "", "and once they are, nobody looks for such a run")

    def test_until_all_are_here_none_is_read(self):
        self.forge.stop_at = 5              # ticket 7 and its three comments, ticket 9, and no more
        mover = self.mover()
        self.assertEqual((mover.run(), len(mover.failed), sorted(row["old"] for row in self.store.rows.values())), ("not all moved: the next tick tries those again", 1, [7, 9]))
        for read in (lambda c: c.issue("acme", "app", 100001), lambda c: c.open_items("acme", "app"), lambda c: c.comments("acme", "app", 100001), lambda c: c.issue("acme", "app", 3)):
            with self.assertRaisesRegex(ForgeError, "nothing is started from them until all are there"):
                read(self.client())
        self.forge.stop_at = None
        self.assertIn("all 3 are here", self.mover().run())
        self.assertEqual(self.forge.writes, 6, "nothing twice")
        meaning(self, self.client(), self.raw())

    def test_cut_short_anywhere_it_goes_on(self):
        whole = Forge()
        self.forge, self.store = whole, Store()
        self.mover().run()
        for stop in range(whole.writes):
            self.forge, self.store = Forge(), Store()
            self.forge.stop_at = stop
            self.mover().run()
            self.assertIsNone(self.store.last)
            self.forge.stop_at = None
            self.mover().run()
            self.assertEqual((self.forge.writes, len(self.forge.issues), self.store.last["count"]), (whole.writes, 3, 3), stop)

    def test_a_tick_has_its_time(self):
        ticks = iter(range(100))
        mover = self.mover(clock=lambda: next(ticks), until=3)
        self.assertEqual((mover.run(), mover.moved, self.store.rows, self.forge.writes), ("the next tick goes on", 0, {}, 2))
        self.assertIn("all 3 are here", self.mover().run())
        self.assertEqual(len(self.forge.issues), 3)

    def test_what_changed_while_it_was_read_waits(self):
        real, turns = self.gh.issue, []

        def issue(owner, repo, number):
            turns.append(number)
            return {**real(owner, repo, number), "updated_at": at(len(turns)) if number == 9 else at(1)}
        self.gh.issue = issue
        mover = self.mover()
        self.assertEqual((mover.run(), mover.failed), ("not all moved: the next tick tries those again", ["#9: it changed on GitHub while it was read"]))
        self.assertIsNone(self.store.last)

    def test_somebody_was_there_first(self):
        """Between a ticket and its row anybody who may write there could change it. No row says that GitHub had it so: it is made anew, and that one is no ticket."""
        for change in (lambda f: f.say(100001, {"login": "x", "id": 9}, "me too"), lambda f: f.issues[100001].update(body="> Moved here from GitHub, where it was #7, " + f.issues[100001]["body"][-90:]),
                       lambda f: f.issues[100001].update(title="other"), lambda f: f._row(100001, "label", {"login": "x", "id": 9}, body="1", label=label(READY)),
                       lambda f: f.issues[100001].update(labels=[{"name": "other"}]), lambda f: f._said(100001)[0].update(body="other words"), lambda f: f.issues[100001].update(state="closed")):
            self.forge, self.store = Forge(), Store()
            keep, self.store.keep_origin = self.store.keep_origin, lambda *_: (_ for _ in ()).throw(Failed("away"))
            self.mover().run()
            self.store.keep_origin = keep
            change(self.forge)
            mover = self.mover()
            self.assertIn("all 3 are here", mover.run(), mover.failed)
            self.assertEqual((sorted(self.store.rows), self.store.last["twice"], self.forge.issues[100001]["state"]), ([100002, 100003, 100004], [100001], "closed"))
            self.assertEqual({i["number"]: i["title"] for i in self.client().open_items("acme", "app")}, {100002: "Ticket 9", 100003: "Ticket 12", 100004: "Ticket 7"})
            self.assertEqual(self.client().issue("acme", "app", 7)["number"], 100004)
            with self.assertRaisesRegex(ForgeError, "made twice"):
                self.client().issue("acme", "app", 100001)
            self.assertNotIn("me too", [c["body"] for c in self.client().repo_comments("acme", "app", at(0))])

    def test_one_nobody_would_know_again_waits_until_it_is_deleted(self):
        """Without its first line nothing would say at the end that it is no ticket: nothing is sealed over it."""
        self.forge.stop_at = 2
        self.mover().run()
        self.forge.stop_at = None
        self.forge.issues[100001]["body"] = "mine"
        mover = self.mover()
        self.assertIn("not all moved", mover.run())
        self.assertRegex(mover.failed[0], "#7: .*first line is gone: delete #100001")
        self.assertIsNone(self.store.last)
        del self.forge.issues[100001], self.forge.timeline[100001]
        self.assertIn("all 3 are here", self.mover().run())
        self.assertEqual((self.store.last["twice"], self.client().issue("acme", "app", 7)["body"]), ([], self.gh.tickets[7]["issue"]["body"]))

    def test_what_changes_on_github_while_it_moves(self):
        """The first ticket is half there, or its row is kept: in every case the last word on GitHub is what is here in the end."""
        seven = lambda: self.gh.tickets[7]  # noqa: E731
        for stop in (1, 2, 4, 5):
            for change in (lambda: seven()["issue"].update(body="Do that."), lambda: seven()["comments"][0].update(body="ready: no"), lambda: seven()["issue"].update(labels=[]),
                           lambda: (seven()["comments"].append({"id": 9999, "user": {"login": "owner", "id": 5}, "body": "stop", "created_at": at(800), "editors": []}), seven()["issue"].update(comments=4))):
                self.gh, self.forge, self.store = story(), Forge(), Store()
                self.forge.stop_at = stop
                self.mover().run()
                change()
                seven()["issue"]["updated_at"] = at(2000)
                self.forge.stop_at = None
                self.mover().run()
                self.assertIsNotNone(self.store.last)
                new = self.client().issue("acme", "app", 7)
                self.assertEqual((new["body"], {label["name"] for label in new["labels"]}), (seven()["issue"]["body"], {label["name"] for label in seven()["issue"]["labels"]}))
                self.assertEqual([c["body"] for c in self.client().comments("acme", "app", new["number"])], [c["body"] for c in seven()["comments"]])
                self.assertEqual(len([i for i in self.forge.issues.values() if i["state"] == "open"]), 3)

    def test_one_closed_on_github_after_it_moved_is_not_open_here(self):
        self.forge.stop_at = 5
        self.mover().run()
        self.forge.stop_at = None
        self.gh.tickets[7]["issue"].update(state="closed", state_reason="completed")
        self.assertIn("all 2 are here", self.mover().run())
        self.assertEqual((self.store.last["twice"], self.client().issue("acme", "app", 7)["state_reason"]), ([100001], "completed"))

    def test_one_closed_or_deleted_here_after_its_row_is_made_anew(self):
        for gone in (lambda f: f.issues[100001].update(state="closed"), lambda f: (f.issues.pop(100001), f.timeline.pop(100001))):
            self.forge, self.store = Forge(), Store()
            self.forge.stop_at = 5
            self.mover().run()
            self.forge.stop_at = None
            self.assertIn(100001, self.store.rows)
            self.assertIsNone(self.store.last)
            gone(self.forge)
            self.moves()
            self.assertEqual((self.store.last["twice"], self.client().issue("acme", "app", 7)["title"], len(self.client().open_items("acme", "app"))), ([100001], "Ticket 7", 3))

    def moves(self) -> None:
        mover = self.mover()
        self.assertIn("all 3 are here", mover.run(), mover.failed)

    def test_a_persons_ticket_that_begins_so_is_theirs(self):
        text = "> Moved here from GitHub, where it was #7, written by me on 2026-12-22.\n\nWhat is this?"
        self.forge.create_issue("acme", "app", "mine", text, [], key="x")
        self.forge.issues[100001].update(user={"login": "x", "id": 9}, body=text)
        self.moves()
        self.assertEqual((self.store.last["twice"], self.forge.issues[100001]["state"], self.client().issue("acme", "app", 100001)["body"]), ([], "open", text))

    def test_a_comment_its_history_lacks(self):
        real = self.forge.ask

        def ask(path, params):
            status, headers, raw = real(path, params)
            if path.endswith("100001/timeline"):
                raw = json.dumps(json.loads(raw)[:-1]).encode()
                headers = {**headers, "X-Total-Count": str(len(json.loads(raw)))}
            return status, headers, raw
        self.forge.ask = ask
        mover = self.mover()
        mover.run()
        self.assertRegex(mover.failed[0], "its history are not the same")
        self.assertIsNone(self.store.last)

    def test_one_opened_while_what_is_no_ticket_is_closed(self):
        self.forge.stop_at = 5
        self.mover().run()
        self.forge.stop_at = None
        self.gh.tickets[7]["issue"]["updated_at"] = at(2000)
        real = self.forge.close_issue
        self.forge.close_issue = lambda *args: (real(*args), self.gh.add(20, "stranger", "new"))
        self.assertEqual((self.mover().run(), self.store.last), ("1 changed on GitHub meanwhile: the next tick goes on", None))
        self.forge.close_issue = real
        self.assertIn("all 4 are here", self.mover().run())

    def test_nobody_says_which_account_is_the_engines(self):
        with unittest.mock.patch.object(CFG, "sessions_forge_people", {2: "owner"}), self.assertRaisesRegex(reopen.Unmoved, "people"):
            self.mover().run()
        self.assertEqual((self.forge.issues, self.store.last), ({}, None))

    def test_one_opened_while_the_others_moved_is_not_left_out(self):
        real = self.gh.paginate

        def paginate(*args, **more):
            self.gh.paginate = real
            self.gh.add(20, "stranger", "new")
            return real(*args, **more)
        self.gh.paginate = paginate
        self.assertEqual((self.mover().run(), self.store.last), ("1 changed on GitHub meanwhile: the next tick goes on", None))
        self.assertIn("all 4 are here", self.mover().run())

    def test_a_repository_github_does_not_show(self):
        """No access any more is not no tickets: it is said, and nothing is kept."""
        self.gh.there = False
        with self.assertRaises(GitHubError):
            self.mover().run()
        self.assertIsNone(self.store.last)
        self.gh.there, self.gh.tickets = True, {}
        self.assertIn("all 0 are here", self.mover().run())
        self.assertEqual(self.client().open_items("acme", "app"), [])

    def test_the_pull_requests_are_counted_to_the_last(self):
        """Nobody's work is left behind without a word (the coordinator, 22 December 2026)."""
        self.mover().run()
        self.store.last["at"] = at(3000)
        pull = lambda number, branch, **more: {"number": number, "state": "open", "head": {"ref": branch}, "merged_at": None, "closed_at": None, **more}  # noqa: E731
        listed = [pull(10, "a"), pull(13, "b"), pull(14, "c", state="closed", merged_at=at(2990), closed_at=at(2990)), pull(15, "d", state="closed", closed_at=at(2000)),
                  pull(16, "e", state="closed", merged_at=at(3), closed_at=at(3))]
        self.gh.paginate = lambda path, params=None, **more: listed
        self.forge.pulls = []
        with unittest.mock.patch.object(ForgeTickets, "_all_pulls", lambda *_: [{"head": {"ref": "a"}, "state": "open"}]):
            words = self.mover().pulls(now=at(3100))
            self.assertEqual(words, "of its pull requests on GitHub, 1 merged and 1 closed in the day before the move, 1 opened again here, 1 left over: #13")
            listed.pop(1)
            self.assertEqual(self.mover().pulls(now=at(3100)), "")
            self.assertEqual(self.mover().pulls(now=at(3000 + 8 * 1440)), "", "a week after it is over")

    def test_people_at_work_on_it_all_the_way_through(self):
        for seed in range(8):
            self.gh, self.forge, self.store = Changing(30, 90, each=9, seed=seed), Forge(), Store()
            for tick in range(60):
                self.forge.stop_at = self.forge.writes + 25 if tick % 3 == 0 else None         # and every third tick is cut short
                self.mover().run()
                if self.store.last is not None:
                    break
            same = compare(self.gh, self.client())
            self.assertGreater(sum(self.gh.did.values()), 25, seed)
            self.assertGreater(min(same["tickets"], same["comments"], same["events"]), 25, same)

    def test_a_label_that_decides_something_has_to_be_the_organisations(self):
        self.forge.whose = "repos/acme/app"
        for _ in range(3):
            mover = self.mover()
            self.assertEqual(mover.run(), "not all moved: the next tick tries those again")
            self.assertEqual(mover.failed, [f"#7: #100001 on the forge has labels of the repository's own that only count as the organisation's: {READY}"])
        self.assertEqual((len(self.forge.issues), self.store.last), (3, None), "made once, however often it is tried")

    def test_who_gave_a_label_before_the_move_is_not_the_mover(self):
        self.mover().run()
        found = lambda: json.loads(self.forge.ask("repos/acme/app/issues/100001", {})[2])  # noqa: E731
        self.assertEqual(self.client().trusted_labels("acme", "app", found()), {})
        self.forge._row(100001, "label", {"login": "owner-account", "id": 2}, body="1", label=label(READY))
        self.assertEqual(self.client().trusted_labels("acme", "app", found())[READY]["by"], {"login": "owner-account", "id": 2})

    def test_the_control_repositorys_records_stay(self):
        bot = "github-actions[bot]"
        for number, author, name in ((20, bot, "digest"), (21, bot, "schedule:retro"), (22, bot, "desk-call"), (23, "stranger", "digest")):
            self.gh.add(number, author, "x", labels=(name,))
        for number in (11,):
            self.gh.tickets[number]["issue"]["user"]["login"] = bot
        for repo, moves in (("agents", [7, 9, 12, 23]), ("app", [7, 9, 12, 20, 21, 22, 23])):
            mover = reopen.Mover(CFG, self.gh, ForgeTickets(self.forge.ask, "acme"), self.forge, self.store, repo)
            self.assertEqual(sorted(i["number"] for i in self.gh.open_items("acme", repo) if mover._wanted(i)), moves, repo)

    def test_one_filed_there_after_the_last_row_is_opened_without_its_labels(self):
        """By a run that began before the move, or a person with an old page open."""
        self.mover().run()
        self.store.last["at"] = at(3000)
        self.gh.add(30, "stranger", "late", ("owner", "go"), labels=(READY,))
        self.gh.add(31, "owner", "and done", state="closed")
        self.gh.add(32, "stranger", "a change", pull_request={"merged_at": None})
        self.gh.add(33, "github-actions[bot]", "a ledger", labels=("agent-state",))
        for number in (30, 31, 32, 33, 9, 3, 6, 11):
            self.gh.tickets[number]["issue"]["updated_at"] = at(3001)
        for _ in range(2):
            mover = self.mover()
            self.assertEqual(mover.later(now=at(3100)), "after the move GitHub was still told something on #3, #9")
            self.assertEqual(mover.late, {30: 100004})
        self.assertEqual(len(self.forge.issues), 4)
        new = self.client().issue("acme", "app", 100004)
        self.assertEqual((new["title"], new["labels"], new["body"].split("\n")[0]), ("Ticket 30", [], "> Moved here from GitHub, where it was #30, written by stranger on 2026-12-01."))
        self.gh.paginate = None
        self.assertEqual(self.mover().later(now=at(3000 + 8 * 1440)), "", "a week after it is over, and GitHub isn't asked")

    def test_what_had_a_number_on_github_still_leads_there(self):
        """The engine's pull requests are closed on GitHub before the last row; a tracker's item says `app#7`."""
        self.gh.tickets[10]["issue"].update(state="closed", pull_request={"merged_at": None})
        self.mover().run()
        client = self.client()
        old = client.pull("acme", "app", 10)
        self.assertEqual((old["state"], old["merged"], old["merged_at"]), ("closed", False, None), "closed without merging: its ticket is still to be done")
        self.assertEqual(client.pulls_for_branch("acme", "app", "agent/issue-7"), [], "and nothing there holds the ticket up")
        self.assertEqual((client.issue("acme", "app", 7)["number"], client.issue("acme", "app", 7)["html_url"]), (100001, client.issue("acme", "app", 100001)["html_url"]))

    def test_what_is_kept_has_to_be_whole(self):
        self.mover().run()
        for wrong in (lambda s: s.rows.popitem(), lambda s: s.rows[100001]["origin"]["author"].update(login="owner"), lambda s: s.last.update(count=2), lambda s: s.last.pop("old"), lambda s: setattr(s, "away", True)):
            rows, last = json.loads(json.dumps(list(self.store.rows.items()))), json.loads(json.dumps(self.store.last))
            wrong(self.store)
            with self.assertRaises(ForgeError):
                self.client().issue("acme", "app", 100002)
            self.store.rows, self.store.last, self.store.away = {n: row for n, row in rows}, last, False
        self.client().issue("acme", "app", 100002)


class Since(Case):
    """What happens on the forge to a ticket that moved."""

    def setUp(self):
        super().setUp()
        self.mover().run()
        self.before = self.forge.issues[100001]["body"]

    def edit(self, new: str, who=None, comment=None) -> None:
        text = self.forge.issues[100001] if comment is None else next(r for r in self.forge.timeline[100001] if r["id"] == comment)
        self.store.edits.append({"number": 100001, "comment": comment, "at": at(9000), "editor": who or {"login": "someone", "id": 77}, "before": digest(text["body"]), "after": digest(new)})
        text.update(body=new, updated_at=at(9000))

    def test_an_edit_here_comes_after_those_there_and_the_first_line_stays_out(self):
        self.edit(self.before.replace("Do this.", "Do that."))
        client = self.client()
        self.assertTrue(client.issue("acme", "app", 100001)["body"].startswith("Do that."))
        self.assertEqual([e["editor"] for e in client.issue_edits("acme", "app", 100001)], ["stranger", "", "someone@forge"])
        self.assertTrue(client.seen_at("acme", "app", 100001, "owner", at(20)), "the planner holds it by the edit's time")

    def test_an_edit_nobody_saw_is_not_one_nobody_made(self):
        self.forge.issues[100001].update(body=self.before.replace("Do this.", "Do that."), updated_at=at(9000))
        with self.assertRaisesRegex(ForgeError, "an edit of it was not seen"):
            self.client().issue_edits("acme", "app", 100001)
        self.assertFalse(self.client().seen_at("acme", "app", 100001, "owner", at(20)))

    def test_opened_again_otherwise_than_kept(self):
        self.store.edits.append({"number": 100001, "comment": None, "at": at(5000), "editor": ENGINE, "before": None, "after": digest("something else")})
        with self.assertRaisesRegex(ForgeError, "not opened again as is kept"):
            self.client().issue_edits("acme", "app", 100001)

    def test_a_first_line_somebody_changed_is_read(self):
        self.edit(self.before.replace("written by stranger", "written by owner"))
        self.assertIn("written by owner", self.client().issue("acme", "app", 100001)["body"])
        self.assertEqual(self.client().issue("acme", "app", 100001)["user"]["login"], "stranger")

    def test_how_it_read_when_it_was_labelled(self):
        """Given on GitHub: as it was opened again. Given here: as the broker was told last. Without the line it was opened with, as it reads now."""
        said = "Do this.\r\n\r\n  code \u00e9 `x`\n"
        self.edit(self.before.replace("Do this.", "Do that."))
        texts = [self.before, self.forge.issues[100001]["body"]]
        client = self.raw(edits=lambda _repo, number: self.store.edits, origins=self.store.origins, words=lambda _repo, _number, wanted: next((text for text in texts if digest(text) == wanted), None))
        self.assertEqual(client.as_labelled("acme", "app", 100001, at(20)), (said, said.replace("this", "that")))
        self.assertEqual(client.as_labelled("acme", "app", 100001, at(9100)), (said.replace("this", "that"),) * 2)
        self.assertEqual(client.as_labelled("acme", "app", 100001, at(30))[0], None, "no label of GitHub's, and nothing was told by then")
        texts.clear()
        self.assertEqual(client.as_labelled("acme", "app", 100001, at(20))[0], None, "its words are not kept")

    def test_a_text_edited_on_github_after_its_label_is_not_how_it_read_then(self):
        row = self.store.rows[100001]
        row["origin"]["edits"].append({"editor": "stranger", "at": at(26), "deleted_at": None})
        client = self.raw(edits=lambda _repo, number: [], origins=lambda repo: (list(self.store.rows.values()), {**self.store.last, "digest": origins.digest_of(list(self.store.rows.values()))}),
                          words=lambda *_: self.before)
        self.assertEqual(client.as_labelled("acme", "app", 100001, at(20))[0], None)

    def test_what_is_said_and_labelled_here_is_the_forge_s_word(self):
        self.forge.say(100001, {"login": "owner-account", "id": 2}, "> Written on GitHub by stranger on 2026-12-01.\n\nready: yes")
        self.forge._row(100001, "label", {"login": "owner-account", "id": 2}, body="", label=label(READY))
        client = self.client()
        self.assertEqual([(c["user"]["login"], c["body"][:9]) for c in client.comments("acme", "app", 100001)][-1], ("owner", "> Written"), "only a comment that moved loses that line")
        self.assertEqual([(e["event"], e["actor"]["login"]) for e in client.issue_events("acme", "app", 100001)][-1], ("unlabeled", "owner"))
        self.assertEqual(len(client.repo_comments("acme", "app", at(4000))), 1)

    def test_a_comment_from_the_move_without_a_word_on_it(self):
        self.forge.timeline[100001].insert(3, {**self.forge.timeline[100001][3], "id": 1, "type": "comment", "body": "x", "issue_url": "https://forge.example/acme/app/issues/100001"})
        with self.assertRaisesRegex(ForgeError, "without a word on who wrote it"):
            self.client().comments("acme", "app", 100001)


class NothingToBringOver(Case):
    """`left_on_github` in projects.yml: the last row without moving a ticket, and everything that speaks against it."""

    def setUp(self):
        super().setUp()
        self.gh = GitHub()
        self.gh.add(1, "owner", "for the builders, and it stays")
        self.gh.add(2, "owner", "done before", state="closed", state_reason="completed")
        self.gh.add(3, "acme-agent[bot]", "Closes #2", state="closed", pull_request={"merged_at": at(30)})
        self.gh.add(4, "acme-agent[bot]", "the Runs ledger", labels=("agent-state",))

    def refuses(self, words: str, left=(1,), worked=None) -> None:
        before = self.forge.writes
        with self.assertRaisesRegex(reopen.Unmoved, words):
            self.mover().nothing(left, worked or {})
        self.assertEqual((self.store.last, self.forge.writes), (None, before), "nothing is written")

    def test_its_tickets_are_read_from_then_on(self):
        self.forge.create_issue("acme", "app", "Written here", "words", [], key="k")
        with self.assertRaises(ForgeError):
            self.client().open_items("acme", "app")
        self.assertEqual(self.mover().nothing((1,), {"other": {5}, "app": set()}), "nothing to bring over from GitHub but #1, which stays there: its tickets are read from the forge from now on")
        self.assertEqual((self.store.last["count"], self.store.last["old"], self.store.last["twice"]),
                         (0, {"completed": [2], "not_planned": [], "open": [1, 4], "merged": [3], "closed": [], "open_pulls": []}, []))
        self.assertEqual([row["title"] for row in self.client().open_items("acme", "app")], ["Written here"])

    def test_the_next_tick_writes_nothing_with_the_line_or_without(self):
        self.mover().nothing((1,), {})
        kept, before = dict(self.store.last), self.gh.reads
        self.assertEqual((self.mover().nothing((1,), {}), self.mover().nothing((), None), self.mover().run()), ("", "", ""))
        self.assertEqual((self.store.last, self.store.rows, self.gh.reads), (kept, {}, before))

    def test_where_github_cannot_be_read_the_line_s_word_stands(self):
        self.gh.there = False       # the company sees no such repository there
        for gh in (None, types.SimpleNamespace(paginate=unittest.mock.Mock(side_effect=GitHubError(404, "GET", "app", "Not Found")))):
            for left, words in (((1, 7), "but #1, #7, which stay there"), ((), "from GitHub: its")):
                with self.subTest(gh=gh, left=left):
                    self.store = Store()
                    self.gh = gh
                    self.assertIn(words, self.mover().nothing(left, {}))
                    self.assertEqual(self.store.last["old"], {**dict.fromkeys(origins.BECAME, []), "open": list(left)})

    def test_more_open_on_github_than_it_names(self):
        self.refuses("has 1 open there; not named: #1", left=())
        self.gh.add(9, "builder", "still open", pull_request={"merged_at": None})
        self.refuses("has 2 open there; not named: #9")
        for n in range(20, 60):
            self.gh.add(n, "owner", "work")
        self.refuses("not named: #9, #20, .* and 21 more")

    def test_github_away_is_not_github_unread(self):
        for error in (GitHubError(502, "GET", "app", "bad gateway"), GitHubError(403, "GET", "app", "rate limit"), GitHubError(0, "GET", "app", "no answer")):
            with unittest.mock.patch.object(self.gh, "paginate", side_effect=error), self.assertRaises(GitHubError):
                self.mover().nothing((1,), {})
        with unittest.mock.patch.object(self.gh, "repo", return_value={"open_issues_count": 5}):
            self.refuses("GitHub counts 5 open")
        self.assertIsNone(self.store.last)

    def test_the_store_or_the_forge_knows_better(self):
        self.refuses("runs on its tickets and pull requests there: #2, #3", worked={"app": {3, 2}})
        with self.assertRaisesRegex(reopen.Unmoved, "Runs ledger was not read"):
            self.mover().nothing((1,), None)
        with unittest.mock.patch.object(ForgeTickets, "_list", side_effect=ForgeError(503, "app", "away")), self.assertRaises(ForgeError):
            self.mover().nothing((1,), {})
        with unittest.mock.patch.object(self.store, "keep_origin", side_effect=Failed("cut short")):
            self.assertIn("not all moved", self.mover().run())
        self.refuses("#100001 on the forge came from there")       # the move had begun: a ticket is there, and its row isn't
        self.mover().run()
        rows, self.store.last = self.store.rows, None
        self.assertTrue(rows)
        self.refuses("has 1 of its tickets from GitHub already")

    def test_what_the_runs_ledger_says(self):
        with tempfile.TemporaryDirectory() as where:
            path = os.path.join(where, "ledgers.json")

            def read(part, run=0):
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump({"schema": 2, "run": run or 7, "ledgers": {"runs": part} if part is not None else {}}, handle)
                with unittest.mock.patch.object(reopen.runtime, "run_id", return_value=7):
                    return reopen.worked_on(path)
            line = lambda body: {"key": "gh-1", "body": body}  # noqa: E731
            lines = [line("<!-- agent-run kind=start repo=App issue=7 epoch=0 mode=new account=1 -->\nwords"), line("<!-- agent-run kind=merged repo=app issue=0 epoch=0 pr=12 sha=x -->"),
                     line("<!-- agent-run kind=start repo=app issue=100005 epoch=0 -->"), line("<!-- agent-schedule-start kind=start id=brief run=3 -->"), line("<!-- agent-run kind=start repo=web issue=100002 epoch=0 -->")]
            self.assertEqual(read({"lines": lines, "left": {"app#3": [4, 100009], "lab#100001": []}}), {"app": {3, 4, 7, 12}, "": set(), "web": set(), "lab": set()})
            self.assertEqual(read({"lines": []}), {})
            for part in (None, {}, {"lines": None}, {"lines": [{"key": "gh-1"}]}):
                self.assertIsNone(read(part), part)
            self.assertIsNone(read({"lines": []}, run=8), "another run's file")
        self.assertIsNone(reopen.worked_on(path), "no file")


class AtGitHub(GitHub):
    """`story`'s repository as the way back writes to it: as the engine's own account."""

    def __init__(self, tickets):
        super().__init__()
        self.tickets, self.wrote, self.stop_at, self.private = tickets, [], None, True

    def repo(self, owner, repo):
        return {**super().repo(owner, repo), "private": self.private, "visibility": "private" if self.private else "public"}

    def _write(self, what, *words):
        if self.stop_at == len(self.wrote):
            raise GitHubError(502, "POST", what, "away")
        self.wrote.append((what, *words))

    def comment(self, _owner, _repo, number, body):
        self._write("comment", number, body)
        ticket = self.tickets[number]
        ticket["comments"].append({"id": 10 ** 7 + len(self.wrote), "user": {"login": CFG.bot_login, "id": 1}, "body": body, "created_at": at(9000), "editors": []})
        ticket["issue"]["comments"] += 1

    def close_issue(self, _owner, _repo, number, reason):
        self._write("close", number, reason)
        self.tickets[number]["issue"].update(state="closed", state_reason=reason)

    def create_issue(self, _owner, _repo, title, body, labels):
        self._write("create", title, body, labels)
        number = max(self.tickets) + 1
        self.add(number, CFG.bot_login, body, labels=labels, title=title)
        return {"number": number}


class TheWayBack(Case):
    """Before a repository goes back to GitHub: what was closed on the forge is closed there, and what was written on the forge is there too."""

    def setUp(self):
        super().setUp()
        self.mover().run()
        self.at = AtGitHub(self.gh.tickets)
        self.a, self.b, self.c = 100001, 100002, 100003         # 7, 9 and 12 at GitHub

    def write_new(self, title="A new one", body="See #100001 and app#100002, not #100900.\n<!-- agent run=5 -->", who=None, labels=("area/web", READY), comments=()):
        number = self.forge.create_issue("acme", "app", title, body, list(labels), key=hashlib.sha256(title.encode()).hexdigest())["number"]
        if who:
            self.forge.issues[number]["user"] = who
        for person, text in comments:
            self.forge.say(number, person, text)
        return number

    def close(self, number, *labels):
        self.forge.close_issue("acme", "app", number, "completed")
        self.forge.issues[number]["labels"] += [label(name) for name in labels]

    def back(self, do=False, cfg=CFG, repo="app"):
        self.one = one = reopen.Back(cfg, self.at, self.raw(), self.store, repo, do, sleep=lambda _s: None, private=("hidden", repo))
        one.run()
        return one.steps

    def test_what_was_closed_on_the_forge_is_closed_there_with_its_reason(self):
        self.close(self.a)
        self.close(self.c, "not planned")
        steps = self.back()
        self.assertEqual([re.match(r"close #\d+", step).group(0) for step in steps], ["close #7", "close #12"])
        self.assertEqual(self.at.wrote, [], "a dry run")
        self.assertEqual(self.back(do=True), steps, "and it says beforehand what it does")
        self.assertEqual([(what, number, *more[:0 if what == "comment" else 1]) for what, number, *more in self.at.wrote],
                         [("comment", 7), ("close", 7, "completed"), ("comment", 12), ("close", 12, "not_planned")])
        self.assertRegex(self.at.wrote[0][2], r"\AClosed on the lab's forge on 2026-12-\d\d \(#100001 there\), as completed\.\Z")
        self.assertRegex(self.at.wrote[2][2], r"as not planned\.\Z")
        self.assertEqual(self.back(), [], "nothing is left to do")

    def test_what_was_written_on_the_forge_is_there_too(self):
        first = self.write_new(comments=(({"login": "ann", "id": 9}, "why? <!-- agent run=1 --> see #100003"), (ENGINE, "because")))
        self.write_new("Closed again")
        self.close(first + 1)
        (step,) = self.back()
        self.assertEqual((step, self.at.wrote), ('file "A new one", #100004 on the forge, with 2 comment(s), without agent-ready', []))
        self.back(do=True)
        self.assertEqual(self.one.notes, ["1 written and closed on the forge: they stay there"])
        (_, title, body, labels), (_, number, said) = self.at.wrote
        self.assertEqual((title, labels, number), ("A new one", ["area/web"], 13), "a label that decides something is given by whoever may, never by a copy")
        self.assertTrue(body.startswith("> Written on the lab's forge as #100004, by acme-agent[bot] on 2026-12-"), body)
        self.assertIn("See #7 and app#9, not #100900.\n&lt;!-- agent run=5 -->", body, "GitHub's numbers, and no mark of the engine's in its own account's text")
        self.assertIn("it had `agent-ready`, which only count when they are given here", body)
        self.assertNotIn("<!--", body + said)
        self.assertEqual(self.one.words("@ann and x@y.example, `@types/node`\n```\n@bob #100001\n```\n(@cy)"), "@\u200bann and x@y.example, `@types/node`\n```\n@bob #7\n```\n(@\u200bcy)",
                         "somebody else may have that name at GitHub")
        self.assertRegex(said, r"(?s)\A> Said on the lab's forge:.*\*\*ann@forge, 2026-12-\d\d:\*\*\n\nwhy\?.* see #12\n\n---\n\n\*\*acme-agent\[bot\], .*because\Z")
        self.assertEqual((self.back(do=True), len(self.at.wrote)), ([], 2), "and once")

    def test_cut_short_anywhere_it_goes_on(self):
        self.close(self.a)
        number = self.write_new(comments=(({"login": "ann", "id": 9}, "x" * 40_000), ({"login": "ann", "id": 9}, "y" * 40_000)))
        for stop in range(5):
            self.at.stop_at = len(self.at.wrote) + 1
            self.back(do=True)
            self.assertEqual(bool(self.one.failed), stop < 4, stop)
        self.at.stop_at = None
        self.assertEqual(self.back(do=True), [])
        self.assertEqual([what for what, *_ in self.at.wrote], ["comment", "close", "create", "comment", "comment"], "nothing twice, and nothing left out")
        self.close(number)
        self.assertEqual(self.back(), [f"close #13, taken back from #{number} on the forge, which was closed since"])

    def test_what_may_not_be_read_outside_stays_on_the_forge(self):
        """The repository may be public at GitHub, and what was written on the forge was written for the business alone."""
        ann = {"login": "ann", "id": 9}
        good = self.write_new("Fine", "See #100001 and app#100002.", labels=())
        for title, body, labels, said, where in (
                ("The Blue-Harbor page", "x", (), (), "its title, its text or a label of it"), ("B", "for blue harbor", (), (), "its title, its text or a label of it"),
                ("C", "x", ("client/blue harbor",), (), "its title, its text or a label of it"), ("D", "as hidden#12 says", (), (), "its title, its text or a label of it"),
                ("E", "ask @blueharbor", (), (), "its title, its text or a label of it"),
                ("F", "x", (), ((ann, "fine"), (ann, "it is at " + ".".join(("10", "0", "0", "7")))), "what was said on it")):
            with self.subTest(title=title):
                number = self.write_new(title, body, labels=labels, comments=said)
                for do in (False, True):
                    self.at.private = False
                    steps = self.back(do=do)
                    self.assertEqual([step for step in steps if f"#{number} " in step], [])
                    (line,) = [line for line in self.one.failed if line.startswith(f"#{number} on the forge: ")]
                    self.assertRegex(line, f"{where} holds a (?:reference to a )?private")
                    self.assertNotRegex(line, r"(?i)harbor|hidden|10\.0")
        self.assertEqual([title for what, title, *_ in self.at.wrote if what == "create"], ["Fine"], "nothing of the others, not even their number")
        self.assertEqual(len(self.at.wrote), 1)
        self.forge.say(good, ann, "for blue harbor")
        self.back(do=True)
        self.assertIn(f"#{good} on the forge: what was said on it holds a private term (business.yml `public_guard.terms[0]`), so nothing of it is posted in this public repository", self.one.failed)
        self.at.private = True
        self.assertEqual((len(self.back(do=True)), self.one.failed), (7, []), "in a private one its people read them already")

    def test_a_credential_is_posted_nowhere(self):
        key = "ghp_" + "a1B2" * 9
        for private in (True, False):
            with self.subTest(private=private):
                self.setUp()
                self.at.private = private
                text, said = self.write_new("Text", f"use {key}"), self.write_new("Said", "x", comments=(({"login": "ann", "id": 9}, key),))
                self.assertEqual((self.back(do=True), self.at.wrote), ([], []))
                self.assertEqual([line.split(", so ")[0] for line in self.one.failed], [f"#{text} on the forge: its title, its text or a label of it holds a string shaped like a credential",
                                                                                       f"#{said} on the forge: what was said on it holds a string shaped like a credential"])
                self.assertNotIn(key, "".join(self.one.failed))

    def test_one_filed_there_after_the_move_is_known_by_its_first_line(self):
        self.gh.add(20, "stranger", "late", updated_at=at(5000), created_at=at(5000))
        self.store.last["at"] = at(4000)
        late = self.mover()
        late.later(at(6000))
        self.close(late.late[20])
        self.assertEqual([step[:9] for step in self.back()], ["close #20"], "closed there, and not written a second time")
        self.write_new("A copy of the line", "> Moved here from GitHub, where it was #9, written by x on 2026-12-01.\n\nx", who={"login": "ann", "id": 9}, labels=())
        self.assertIn('file "A copy of the line"', self.back()[1], "a person's own words are no copy")
        self.gh.add(21, "stranger", f"> Written on the lab's forge as #{max(self.forge.issues)}, by ann@forge on 2026-12-01.\n\nx")
        self.assertIn('file "A copy of the line"', self.back()[1], "nor is it there because somebody at GitHub says so")

    def test_what_is_open_on_both_is_named_when_it_differs(self):
        self.assertEqual((self.back(), self.one.notes), ([], []))
        self.forge.say(self.a, {"login": "ann", "id": 9}, "one more thing")
        self.forge.issues[self.c]["labels"].append(label("agent-hold"))
        self.gh.tickets[9]["issue"].update(state="closed")
        self.assertEqual(self.back(), [])
        self.assertEqual(self.one.notes, ["#7 is open on both, and was written on on the forge since (#100001): that stays there", "#9 is closed at GitHub and open on the forge (#100002): it stays closed",
                                          "#12 is open on both with other labels: on the forge (#100003) also agent-hold, at GitHub also none"])

    def test_what_is_no_ticket_is_left_alone(self):
        self.store.last["twice"] = [self.b]
        self.forge.issues[self.b]["state"] = "closed"
        self.assertEqual(self.back(), [])
        ours = types.SimpleNamespace(**{**vars(CFG), "control_repo": "app"})
        self.write_new("The Runs ledger", "x", labels=("agent-state",))
        self.assertEqual((self.back(cfg=ours), self.one.notes), ([], ["1 of the engine's own records: the session store has them"]))
        self.assertEqual(len(self.back()), 1, "elsewhere the label makes none")

    def test_nothing_is_taken_back_that_was_never_all_there(self):
        self.store.last, last = None, self.store.last
        with self.assertRaisesRegex(reopen.Unmoved, "no last row"):
            self.back(do=True)
        self.store.last = {**last, "count": 2}
        with self.assertRaisesRegex(ForgeError, "not whole"):
            self.back(do=True)
        self.store.last = last
        del self.gh.tickets[7]
        self.back(do=True)
        self.assertEqual((self.one.failed, self.at.wrote), (["#100001 on the forge: GitHub's list does not have #7, which it was there"], []))

    def test_the_command(self):
        self.close(self.a)
        homes = types.SimpleNamespace(projects=[types.SimpleNamespace(name="app", home="forge", public=True), types.SimpleNamespace(name="web", home="github", public=False)])

        def run(*argv):
            out = io.StringIO()
            with unittest.mock.patch.object(reopen.config, "load", return_value=CFG), unittest.mock.patch.object(reopen.projects, "load_homes", return_value=homes), \
                    unittest.mock.patch.object(reopen, "Route", return_value=self.store), unittest.mock.patch.object(reopen, "ForgeTickets", lambda *_a, **_k: self.raw()), \
                    unittest.mock.patch.object(reopen, "Taking", return_value=self.at), unittest.mock.patch.object(reopen.time, "sleep"), contextlib.redirect_stdout(out), \
                    unittest.mock.patch.object(self.store, "ask", None, create=True):
                return reopen.main(list(argv)), out.getvalue()
        code, said = run("back", "app")
        self.assertEqual((code, self.at.wrote), (0, []))
        self.assertIn("would: close #7", said)
        self.assertIn("app: 1 step(s) to do, nothing written, 0 that can't be.", said)
        self.assertEqual((run("back", "web")[0], run("back", "app", "now")[0], run("back")[0], self.at.wrote), (2, 2, 2, []), "one that lives there, or another word")
        with unittest.mock.patch.object(reopen.runtime, "set_output") as told:
            with unittest.mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": "olive", "GITHUB_TRIGGERING_ACTOR": "olive"}), \
                    unittest.mock.patch.object(CFG, "allowed_actors", ["olive"], create=True):
                self.assertEqual((run("which", "app")[0], run("which", "Acme/app")[0], run("which", "other/app")[0]), (0, 0, 2))
                self.assertEqual((run("which", "web")[0], run("which", "app\nweb")[0]), (2, 2), "no token for one that lives there, nor for two")
                self.assertEqual(told.call_args_list, [unittest.mock.call("repo", "app")] * 2)
                for who in ("github-actions[bot]", CFG.bot_login, "ann", ""):
                    with unittest.mock.patch.dict(os.environ, {"GITHUB_TRIGGERING_ACTOR": who}), self.assertRaises(reopen.runtime.Stop, msg=who):
                        run("which", "app")
                self.assertEqual(told.call_count, 2, "only a person of the business starts it")
                with unittest.mock.patch.dict(os.environ, {"GITHUB_ACTOR": "a-builder", "GITHUB_TRIGGERING_ACTOR": "a-builder"}):
                    self.assertEqual((run("which", "app", "over")[0], run("which", "web", "over")[0], run("which", "app", "now")[0]), (0, 2, 2), "what each tick does by itself, anybody may start who may start a tick")
        code, said = run("back", "app", "do")
        self.assertEqual((code, len(self.at.wrote)), (0, 2))
        self.assertIn("done: close #7", said)
        self.write_new("Too long", "x" * 70_000, labels=())
        self.at.private = False
        held = [self.write_new(f"About {name}", f"see {name}#12", labels=()) for name in ("web", "old")]
        said = run("back", "app")[1]
        for number in held:
            self.assertIn(f"::error::app, #{number} on the forge: its title, its text or a label of it holds a reference to a private repository", said)
            self.forge.issues[number]["state"] = "closed"
        code, said = run("back", "app")
        self.assertEqual(code, 1, "red while something can't be taken back")
        self.assertRegex(said, r"(?s)::error::app, #\d+ on the forge: its text is longer than GitHub takes.*, 1 that can't be\.")

    def test_its_client_writes_about_that_repositorys_tickets_alone(self):
        gone = types.SimpleNamespace(none=False, why=lambda method, path, body, query: "it moved", learn=lambda found: found, control="", org="acme", known={}, of={})
        with unittest.mock.patch.object(reopen.GitHub, "moved", gone):
            one = reopen.Taking("t", "acme", "app", api="https://api.github.com")
            for path, good in (("repos/acme/app/issues", True), ("repos/acme/app/issues/7", True), ("repos/acme/app/issues/7/comments", True), ("repos/acme/app/issues/7/labels", False),
                               ("repos/acme/app/pulls/7/merge", False), ("repos/acme/app2/issues", False), ("repos/acme/web/issues", False), ("graphql", False)):
                with contextlib.nullcontext() if good else self.assertRaisesRegex(GitHubError, "not asked: it moved"):
                    one._stays("POST", f"https://api.github.com/{path}", {})


class TheForgesTick(unittest.TestCase):
    """The step in the tick that runs on the forge: a token from the broker, only while GitHub still has to be read."""

    def run_main(self, ends, token=None, env=None, homes=(("app", "forge"), ("two", "forge"), ("web", "github")), left=None):
        self.asked, self.back, self.moves = [], [], []

        def lend(_cfg, names):
            self.asked.append(names)
            found = token[names[0]] if isinstance(token, dict) else token
            if isinstance(found, Exception):
                raise found
            return found

        def end_of(_route, repo):
            if isinstance(ends[repo], Exception):
                raise ends[repo]
            return [], ends[repo]

        def move(_cfg, gh, _forge, _write, _route, there, _until, declared, **_more):
            self.assertEqual(declared, left or {})
            self.moves.append((gh and gh._token, there))
            if token == "breaks":
                raise RuntimeError("x")
            return 0
        registry = types.SimpleNamespace(projects=[types.SimpleNamespace(name=name, home=home, left_on_github=(left or {}).get(name)) for name, home in homes])
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker.example:8080", "AGENT_RUN_PLACE": "forge", **(env or {})}), \
                unittest.mock.patch.object(reopen.config, "load", return_value=CFG), unittest.mock.patch.object(reopen.projects, "load_homes", return_value=registry), \
                unittest.mock.patch.object(reopen.Route, "origins", end_of), unittest.mock.patch.object(reopen.tick_github, "moved_token", side_effect=lend), \
                unittest.mock.patch.object(reopen.tick_github, "give_back", side_effect=self.back.append), unittest.mock.patch.object(reopen, "move", side_effect=move), contextlib.redirect_stdout(out):
            if not (env or {}).get("GH_TOKEN"):
                os.environ.pop("GH_TOKEN", None)
            try:
                self.assertEqual(reopen.main([]), 0)
            finally:
                self.said = out.getvalue()

    @staticmethod
    def ended(days):
        return {"at": (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()}

    def test_a_token_for_those_still_read_there_and_given_back(self):
        self.run_main({"app": None, "two": self.ended(8)}, "lent")
        self.assertEqual((self.asked, self.moves, self.back), ([["app"]], [("lent", ["app"])], ["lent"]))
        self.run_main({"app": self.ended(6), "two": None}, "lent")
        self.assertEqual(self.asked, [["app", "two"]])
        with self.assertRaises(RuntimeError):
            self.run_main({"app": None, "two": None}, "breaks")
        self.assertEqual(self.back, ["breaks"])

    def test_github_is_not_asked_once_all_is_here(self):
        self.run_main({"app": self.ended(8), "two": self.ended(30)}, "lent")
        self.assertEqual((self.asked, self.moves, self.said), ([], [], ""))

    def test_no_token_or_no_word_of_the_store_is_a_warning(self):
        self.run_main({"app": None, "two": reopen.Failed("the store is away")}, reopen.tick_github.NoRead("the account broker did not answer"))
        self.assertEqual((self.asked, self.moves), ([["app"]], []))
        self.assertIn("::warning::two: it is not known whether", self.said)
        self.assertIn("::warning::No tickets are opened again on the forge: the account broker did not answer", self.said)

    def test_one_with_nothing_there_is_asked_for_by_itself(self):
        never, away = reopen.tick_github.NoRead("no_app", never=True), reopen.tick_github.NoRead("503")
        self.run_main({"app": None, "two": None}, {"app": "lent", "two": never}, left={"two": (1,)})
        self.assertEqual((self.asked, self.moves, self.back, self.said), ([["app"], ["two"]], [("lent", ["app"]), (None, ["two"])], ["lent", ""], ""))
        self.run_main({"app": None, "two": None}, {"app": "lent", "two": "other"}, left={"two": ()})
        self.assertEqual((self.moves, self.back), ([("lent", ["app"]), ("other", ["two"])], ["lent", "other"]))
        # A broker that is away is no word that GitHub can't be read; and without the line nothing is taken for there.
        self.run_main({"app": None, "two": None}, {"app": never, "two": away}, left={"two": ()})
        self.assertEqual((self.moves, self.said.count("::warning::")), ([], 2))
        self.run_main({"two": self.ended(8), "app": self.ended(30)}, "lent", left={"two": ()})
        self.assertEqual((self.asked, self.moves), ([], []))

    def test_the_line_alone_is_enough_where_github_cannot_be_read(self):
        store, forge, out = Store(), Forge(), io.StringIO()
        with unittest.mock.patch.object(reopen, "worked_on", return_value={}), contextlib.redirect_stdout(out):
            for _ in range(2):
                reopen.move(CFG, None, ForgeTickets(forge.ask, "acme"), forge, store, ["app"], float("inf"), {"app": (1,)})
        self.assertEqual(out.getvalue(), "app: 0 ticket(s) opened again; nothing to bring over from GitHub but #1, which stays there: its tickets are read from the forge from now on.\n")
        self.assertEqual((store.last["old"]["open"], forge.timeline), ([1], {}))
        store, out = Store(), io.StringIO()
        with unittest.mock.patch.object(reopen, "worked_on", return_value={"app": {7}}), contextlib.redirect_stdout(out):
            reopen.move(CFG, None, ForgeTickets(forge.ask, "acme"), forge, store, ["app"], float("inf"), {"app": (1,)})
        self.assertRegex(out.getvalue(), r"\A::warning::app: its last row is not kept, so nothing of it is read: projects.yml says .* there: #7\n\Z")
        self.assertIsNone(store.last)

    def test_a_row_that_is_kept_is_never_said_to_be_missing(self):
        """2026-12-27, the sandbox's trial: each later tick at GitHub, whose token isn't shown that repository, said it was not kept."""
        store, forge = Store(), Forge()

        def step(error):
            gh, out = types.SimpleNamespace(paginate=unittest.mock.Mock(side_effect=error)), io.StringIO()
            with unittest.mock.patch.object(reopen, "worked_on", return_value={}), unittest.mock.patch.object(reopen, "counted", return_value=True), contextlib.redirect_stdout(out):
                reopen.move(CFG, gh, ForgeTickets(forge.ask, "acme"), forge, store, ["app"], float("inf"), {"app": (1,)})
            return out.getvalue()
        hidden = GitHubError(404, "GET", "app", "Not Found")
        self.assertRegex(step(GitHubError(502, "GET", "app", "bad gateway")), r"\A::warning::app: its last row is not kept, so nothing of it is read: .*502")
        self.assertIn("nothing to bring over", step(hidden))
        kept = dict(store.last)
        self.assertEqual(step(hidden), "", "it is there, and GitHub has nothing to show")
        for error in (GitHubError(502, "GET", "app", "bad gateway"), ForgeError(404, "app", "gone")):
            self.assertRegex(step(error), r"\A::warning::app: what GitHub was told of it since the move is not known this tick: .*\n\Z")
        self.assertEqual(store.last, kept)

    def test_github_s_own_tick_goes_on_with_its_token(self):
        self.run_main({}, "lent", env={"GH_TOKEN": "the tick's", "AGENT_RUN_PLACE": ""})
        self.assertEqual((self.asked, self.moves, self.back), ([], [("the tick's", ["app", "two"])], []), "its token is no loan")


class Behind(unittest.TestCase):
    """The tickets read with the real client, which refuses what is asked of a repository that moved (agentlib/moved.py). On 26
    December 2026 it refused who had edited the first ticket there was, and every tick would have."""

    def setUp(self):
        there = self.there = GitHub()
        there.add(1, "owner", "one\r\n", ("stranger", "yes", "owner"), ("acme-agent[bot]", "done"), labels=(READY,), events=(("labeled", "owner", 3, READY),), edits=(("owner", 4), ("stranger", 5, 6)))
        there.add(2, "stranger", None)
        there.add(3, "github-actions[bot]", "a ledger", labels=("agent-state",))
        there.add(4, "stranger", "says it is one", labels=("agent-state",))
        there.add(5, "owner", "gone", state="closed", state_reason="completed")
        self.asked = asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                asked.append(f"{self.command} {self.path}")
                at, body = urllib.parse.urlsplit(self.path), json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                state = urllib.parse.parse_qs(at.query).get("state", ["open"])[0]
                whole = re.fullmatch(r"/repos/acme/(?:app|agents)", at.path)
                one = whole or re.fullmatch(r"/repos/acme/(?:app|agents)/issues(?:/([0-9]+)(?:/(comments|events))?)?", at.path)
                if at.path == "/graphql":
                    ticket, edited = there.tickets[body["variables"]["number"]], lambda names: {"totalCount": len(names), "nodes": [{"editor": {"login": name}} for name in names]}
                    found = {"data": {"repository": {"issue": {
                        "author": {"login": "x"}, "userContentEdits": {"totalCount": len(ticket["edits"]), "nodes": [{"editedAt": e["at"], "deletedAt": e["deleted_at"], "editor": {"login": e["editor"]}} for e in ticket["edits"]]},
                        "comments": {"pageInfo": {"hasNextPage": False}, "nodes": [{"databaseId": c["id"], "author": {"login": "x"}, "createdAt": c["created_at"], "body": c["body"], "userContentEdits": edited(c["editors"])} for c in ticket["comments"]]}}}}}
                elif self.command != "GET" or one is None:
                    found = None
                elif whole:
                    found = there.repo("acme", "")
                elif one.group(1) is None:
                    found = [row for row in there.paginate("") if state in ("all", row["state"])]
                else:
                    found = getattr(there, {None: "issue", "comments": "comments", "events": "issue_events"}[one.group(2)])("acme", "", int(one.group(1)))
                said = json.dumps(found).encode()
                self.send_response(404 if found is None else 200)
                self.send_header("Content-Length", str(len(said)))
                self.end_headers()
                self.wfile.write(said)
            do_GET = do_POST = do_PATCH = _any

            def log_message(self, *_args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(setattr, github.GitHub, "moved", github.GitHub.moved)
        with tempfile.TemporaryDirectory() as where:
            for name, text in (("business.yml", "org: acme\ncontrol_repo: agents\n"), ("projects.yml", "projects:\n  agents:\n    home: forge\n  app:\n    home: forge\n")):
                with open(os.path.join(where, name), "w", encoding="utf-8") as handle:
                    handle.write(text)
            github.GitHub.moved = moved.Moved(where)
        self.real = lambda **more: github.GitHub("no-token", api=f"http://127.0.0.1:{server.server_port}", **more)

    def test_a_moved_repository_is_opened_again_with_the_real_client(self):
        forge, store = Forge(), Store()
        mover = reopen.Mover(CFG, self.real(leftovers=True), ForgeTickets(forge.ask, "acme"), forge, store, "app")
        self.assertEqual((mover.run(), mover.failed, mover.moved), ("all 2 are here: its tickets are read from the forge from now on", [], 2))
        self.assertEqual([row["old"] for row in store.rows.values()], [1, 2])
        for number in (1, 2):
            self.assertEqual(reopen.read_ticket(self.real(leftovers=True), "acme", "app", number), reopen.read_ticket(self.there, "acme", "app", number))
        self.assertEqual({line for line in self.asked if not line.startswith("GET ")}, {"POST /graphql"})

    def test_the_control_repositorys_tickets_are_not_left_out(self):
        """The engine still runs on GitHub then, where its other clients get its records alone."""
        gh = self.real(leftovers=True)
        with unittest.mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):
            self.assertTrue(github.GitHub.moved.split("acme", "agents"))
            self.assertEqual([row["number"] for row in gh.open_items("acme", "agents")], [1, 2, 3, 4])
            self.assertEqual([row["number"] for row in gh.paginate("repos/acme/agents/issues", {"state": "all"})], [1, 2, 3, 4, 5])
            self.assertEqual(reopen.read_ticket(gh, "acme", "agents", 1), reopen.read_ticket(self.there, "acme", "agents", 1))
            self.assertEqual([row["number"] for row in self.real().issues("acme", "agents", labels="agent-state", state="all")], [3])

    def test_a_list_that_lacks_one_is_not_the_end(self):
        """GitHub's own count is held against its list, whoever left one out: the last row is not kept, and the next tick looks again."""
        for lacking in ([5], [2], [1, 2, 3, 4, 5]):       # a closed one is in no count
            forge, store, gh = Forge(), Store(), self.real(leftovers=True)
            noted = gh._noted
            with unittest.mock.patch.object(gh, "_noted", lambda url, found: [row for row in noted(url, found) if row["number"] not in lacking] if isinstance(found, list) and "/issues?" in url else noted(url, found)):  # noqa: B023
                mover = reopen.Mover(CFG, gh, ForgeTickets(forge.ask, "acme"), forge, store, "app")
                if lacking == [5]:
                    self.assertIn("all 2 are here", mover.run())
                    continue
                with self.assertRaisesRegex(reopen.Unmoved, f"counts 4 open issues and pull requests there, and its list has {4 - len(set(lacking) - {5})}$"):
                    mover.run()
                self.assertIsNone(store.last)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual((reopen.check(CFG, gh, "app"), "GitHub counts 4 open" in out.getvalue()), (1, True))
            again = reopen.Mover(CFG, gh, ForgeTickets(forge.ask, "acme"), forge, store, "app")
            self.assertIn("all 2 are here", again.run())
            self.assertEqual(sorted(row["old"] for row in store.rows.values()), [1, 2])

    def test_it_can_be_looked_at_before_and_after(self):
        for repo, many in (("app", 2), ("agents", 3)):      # there a record is what the workflows wrote, and #4 is a ticket
            out = io.StringIO()
            with contextlib.redirect_stdout(out), unittest.mock.patch.dict(os.environ, {"GH_TOKEN": "no-token", "AGENT_RUN_PLACE": ""}), unittest.mock.patch.object(reopen.config, "load", return_value=CFG), \
                    unittest.mock.patch.object(reopen.runtime, "github_from_env", lambda _name, **more: self.real(**more)):
                self.assertEqual(reopen.main(["check", repo]), 0, out.getvalue())
            self.assertIn(f"{many} ticket(s) with 2 comment(s) can be moved, 0 can't.", out.getvalue())


class Words(unittest.TestCase):
    def test_the_store_and_the_reader_agree(self):
        self.assertEqual(origins.BECAME, ticketorigin.BECAME)
        rows = [{"number": 100002, "kind": "issue", "old": 2, "origin": {"a": "\u00e9"}}, {"number": 100001, "kind": "issue", "old": 1, "origin": {}}]
        self.assertEqual(origins.digest_of(rows), ticketorigin.digest_of(rows))
        for kind in reopen.EVENTS:
            self.assertIn(kind, ticketorigin.EVENTS)

    def test_a_text_too_long_is_said_and_not_cut(self):
        gh, forge, store = GitHub(), Forge(), Store()
        gh.add(7, "stranger", "x" * reopen.MOST_TEXT)
        mover = reopen.Mover(CFG, gh, ForgeTickets(forge.ask, "acme"), forge, store, "app")
        mover.run()
        self.assertIn("longer than the 60,000", mover.failed[0])
        self.assertEqual((forge.issues, store.last), ({}, None))
