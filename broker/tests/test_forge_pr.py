"""The tick's Act about a moved repository's pull requests (`POST /v1/forge/pr`; forgetokens.py `pr`):
open from the working copy as the engine's account, close only the engine's own, ask the forge-main lane to land by
the reviewer ghost's official approval at exactly that head, drop one of the engine's own branches. And `propose`
for a moved repository: its lab PR opens in its home. A stand-in forge holds the home repository and its working copy.
"""

import base64
import json
import os
import sys
import types
import unittest
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import forgetokens  # noqa: E402
import test_forge_tokens  # noqa: E402
from test_broker import REPO, claims, sign, tick_claims  # noqa: E402
from test_cache import work_claims  # noqa: E402

OWNER = REPO.split("/", 1)[0]
HOME, WORK = f"{OWNER}/app", f"{OWNER}-work/app"
A, B = "a" * 40, "b" * 40
ENGINE = "forge-engine"


def setUpModule():
    test_forge_tokens.setUpModule()


def listed(rows, query, shown):
    """A list as Forgejo 15.0.13 gives it: whole without a page. With one it is cut first, and what the asker may not see left out after."""
    page, limit = int(query.get("page", ["0"])[0]), int(query.get("limit", ["50"])[0])
    return [row for row in (rows[(page - 1) * limit:page * limit] if page else rows) if shown(row)]


class Forge:
    """A home repository (its main here, no mirror) and its working copy: branches, pull requests, comments, reviews."""

    def __init__(self):
        self.mirror = False
        self.branches = {WORK: {"main": "d" * 40, "agent/issue-7": A, "builder/x": B, "wip/issue-7/run-5.1": A}, HOME: {"main": "d" * 40}}
        self.pulls, self.calls, self.down, self.approvers = [], [], {}, {"ghost-reviewer"}

    def __call__(self, method, url, headers, body, timeout):
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path).split("/api/v1/repos/", 1)[1]
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        data = json.loads(body) if body else None
        sudo = headers.get("Sudo", "")
        self.calls.append((method, path, sudo, data))
        owner, name, *rest = path.split("/", 2)
        repo, rest = f"{owner}/{name}", (rest[0] if rest else "")
        if (method, rest.split("/")[0]) in self.down:
            return self.down[method, rest.split("/")[0]], b"{}"
        if method == "GET" and not rest:
            repo = next((r for r in self.branches if r.lower() == repo.lower()), repo)       # as Forgejo: any case, its own name back
            if repo not in self.branches:
                return 404, b"{}"
            return 200, json.dumps({"full_name": repo, "default_branch": "main", "mirror": self.mirror if repo == HOME else False}).encode()
        if rest.startswith("branches/"):
            branch = rest[len("branches/"):]
            if method == "DELETE":
                return (204, b"") if self.branches[repo].pop(branch, None) else (404, b"")
            return (200, json.dumps({"commit": {"id": self.branches[repo][branch]}}).encode()) if branch in self.branches[repo] else (404, b"{}")
        if method == "POST" and rest == "branches":
            self.branches[repo][data["new_branch_name"]] = data["old_ref_name"]
            return 201, b"{}"
        if rest.startswith("git/refs/pull/"):               # where the pull request's own commits end: this ref doesn't move with the branch
            pull = self.pull(repo, int(rest.split("/")[3]))
            return (200, json.dumps([{"ref": "refs/" + rest[len("git/refs/"):], "object": {"sha": pull["kept"]}}]).encode()) if pull else (404, b"{}")
        if rest.startswith("git/commits/"):
            return 200, b"{}"
        if method == "GET" and rest == "pulls":
            state = query.get("state", ["open"])[0]
            return 200, json.dumps([self.shown(p) for p in self.pulls if p["repo"] == repo and (state == "all" or p["state"] == state)]).encode()
        if method == "POST" and rest == "pulls":
            head_repo, _, ref = data["head"].rpartition(":")
            head_repo = f"{head_repo}/app" if head_repo else repo
            return 201, json.dumps(self.shown(self.open(sudo or ENGINE, ref, head_repo, repo, data))).encode()
        if method == "POST" and rest.startswith("issues/") and rest.endswith("/labels"):
            pull = self.pull(repo, int(rest.split("/")[1]))
            pull["labels"] = [{"name": n} for n in sorted({l["name"] for l in pull["labels"]} | set(data["labels"]))]
            return 200, b"[]"
        if rest.startswith("issues/") and rest.endswith("/timeline"):
            rows = listed(self.pull(repo, int(rest.split("/")[1])).get("timeline", []), query, lambda e: e["type"] != "code")
            return 200, json.dumps(rows or None).encode()           # an empty one is `null`
        if rest.startswith("issues/") and rest.endswith("/comments"):
            pull = self.pull(repo, int(rest.split("/")[1]))
            pull["comments"].append(data["body"])
            pull.setdefault("timeline", []).append({"type": "comment", "user": {"login": sudo or ENGINE}, "body": data["body"]})
            return 201, b"{}"
        number, _, what = rest[len("pulls/"):].partition("/")
        pull = self.pull(repo, int(number))
        if pull is None:
            return 404, b"{}"
        if method == "PATCH":
            if data["state"] == "open" and getattr(self, "reopen_fails", 0):
                self.reopen_fails -= 1
                return 500, b"{}"
            pull["state"] = data["state"]
            pull.setdefault("timeline", []).append({"type": "close" if data["state"] == "closed" else "reopen", "user": {"login": sudo or ENGINE}})
            if data["state"] == "closed" and getattr(self, "person_closes_too", False):
                pull["timeline"].append({"type": "close", "user": {"login": "someone"}})       # a person's close right after the engine's
            return 201, b"{}"
        if method == "POST" and what.startswith("reviews/") and what.endswith("/dismissals"):
            next(r for r in pull["reviews"] if r.get("id") == int(what.split("/")[1]))["dismissed"] = True
            return 200, b"{}"
        if method == "POST" and what == "reviews":
            user = sudo or ENGINE
            pull["reviews"].append({"id": 1000 + len(pull["reviews"]), "user": {"login": user}, "state": data["event"], "commit_id": data["commit_id"],
                                    "stale": False, "dismissed": False, "official": user in self.approvers, "body": data["body"]})
            posted = pull["reviews"][-1]["id"]
            if getattr(self, "take_back_while_posting", False):
                pull["reviews"].append({"id": 2000, "user": {"login": "ghost-reviewer"}, "state": "REQUEST_CHANGES", "commit_id": data["commit_id"],
                                        "stale": False, "dismissed": False})
            return 200, json.dumps({"id": posted}).encode()
        return 200, json.dumps(listed(pull["reviews"], query, lambda r: r["state"] != "PENDING") if what else self.shown(pull)).encode()

    def open(self, user, ref, head_repo=WORK, repo=HOME, data=None, title="t", body=""):
        data = data or {"title": title, "body": body}
        self.pulls.append({"repo": repo, "number": 100001 + len([p for p in self.pulls if p["repo"] == repo]), "state": "open", "merged": False,
                           "user": {"login": user}, "head": {"label": ref, "ref": ref, "repo": {"full_name": head_repo}, "repo_id": 3 if head_repo != repo else 2},
                           "base": {"ref": "main", "repo": {"full_name": repo}, "repo_id": 2}, "title": data["title"], "body": data["body"],
                           "reviews": [], "comments": [], "labels": [], "kept": self.branches.get(head_repo, {}).get(ref, "")})
        return self.pulls[-1]

    def pull(self, repo, number):
        return next((p for p in self.pulls if p["repo"] == repo and p["number"] == number), None)

    def shown(self, pull):
        head_repo = pull["head"]["repo"]["full_name"]
        return dict({k: v for k, v in pull.items() if k not in ("reviews", "comments")},
                    head=dict(pull["head"], sha=self.branches.get(head_repo, {}).get(pull["head"]["ref"], pull["kept"])))

    def wrote(self):
        return [(m, p, s) for m, p, s, _d in self.calls if m != "GET"]


class Route(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.fake = Forge()
        self.tokens.http = self.fake

    def ask(self, action, token=None, **body):
        document = {"schema": 1, "action": action, "repo": "app", **body}
        return self.broker.handle("POST", forgetokens.PR_ROUTE, {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.61",
                                  json.dumps(document).encode())

    def open(self, **over):
        return self.ask("open", **{"head": "agent/issue-7", "base": "main", "title": "A change", "text": "What it does", "draft": False, "key": "k1", **over})

    # -- who may ask
    def test_the_tick_alone(self):
        for token in (sign(claims()), sign(work_claims()), sign(tick_claims(ref="refs/heads/other")), sign(tick_claims(event_name="pull_request"))):
            self.assertEqual(self.open(token=token)[0], 403)
        self.assertEqual(self.fake.calls, [])

    def test_a_bad_shape_is_refused(self):
        for body in ({"head": "../x"}, {"key": "a b"}, {"draft": "yes"}, {"title": ""}, {"extra": 1}):
            self.assertEqual(self.open(**body)[0], 400, body)
        self.assertEqual(self.ask("merge")[0], 400)
        self.assertEqual(self.ask("land", number=100001, head="x", approval="ok")[0], 400)
        self.assertEqual(self.ask("drop", branch="main")[0], 400, "only the engine's own kinds of branch")

    def test_a_repository_still_a_mirror_is_no_home(self):
        self.fake.mirror = True
        self.assertEqual(self.open(), (409, {"error": "refused", "reason": "not_home"}))
        self.assertEqual(self.fake.wrote(), [])

    # -- open
    def test_open_from_the_working_copy_as_the_engine_once_a_key(self):
        self.assertEqual(self.open(), (200, {"number": 100001, "created": True, "state": "open"}))
        (pull,) = self.fake.pulls
        self.assertEqual((pull["user"]["login"], pull["head"]["repo"]["full_name"], pull["head"]["ref"], pull["repo"]), (ENGINE, WORK, "agent/issue-7", HOME))
        self.assertIn("<!-- forge-open key=k1 -->", pull["body"])
        self.assertEqual([s for m, p, s in self.fake.wrote()], [""], "as the engine's account itself, no Sudo")
        self.assertEqual(self.open(), (200, {"number": 100001, "created": False, "state": "open"}), "the same key: the first")
        pull["state"] = "closed"
        self.assertEqual(self.open()[1]["created"], False, "closed too: never a second")
        self.assertEqual(self.open(head="builder/x")[0], 409, "the key names another branch")
        self.assertEqual(len(self.fake.pulls), 1)

    def test_open_a_draft_onto_main_only_from_a_branch_that_is_there(self):
        self.assertEqual(self.open(draft=True, key="k2")[0], 200)
        self.assertTrue(self.fake.pulls[-1]["title"].startswith("WIP: "))
        self.assertEqual(self.open(base="other", key="k3")[0], 409)
        self.assertEqual(self.open(head="agent/issue-9", key="k4"), (200, {"number": 0, "created": False, "state": "absent"}))

    # -- close
    def test_close_the_engines_own_with_a_word_and_its_branch(self):
        self.open()
        self.assertEqual(self.ask("close", number=100001, comment="Done here.", delete_branch=True), (200, {"closed": True, "already": False, "branch_deleted": True}))
        (pull,) = self.fake.pulls
        self.assertEqual((pull["state"], pull["comments"]), ("closed", ["Done here."]))
        self.assertNotIn("agent/issue-7", self.fake.branches[WORK])
        self.assertEqual(self.ask("close", number=100001, comment="Again.", delete_branch=True), (200, {"closed": True, "already": True, "branch_deleted": False}))
        self.assertEqual(pull["comments"], ["Done here."], "said once")

    def test_never_somebody_elses_and_never_a_default_branch(self):
        self.fake.open("bromigodev", "builder/x")
        self.assertEqual(self.ask("close", number=100001, comment="x", delete_branch=True), (403, {"error": "refused", "reason": "not_engines"}))
        self.fake.open(ENGINE, "main")
        self.assertEqual(self.ask("close", number=100002, comment="x", delete_branch=True)[1]["branch_deleted"], False)
        self.assertIn("main", self.fake.branches[WORK])

    def test_close_a_merged_one_deletes_its_branch_only(self):
        self.open()
        self.fake.pulls[0].update(state="closed", merged=True)
        self.assertEqual(self.ask("close", number=100001, comment="x", delete_branch=True), (200, {"closed": True, "already": True, "branch_deleted": True}))
        self.assertEqual(self.fake.pulls[0]["comments"], [])

    # -- land
    def test_land_asks_by_the_reviewers_official_approval_at_that_head(self):
        self.fake.open("bromigodev", "builder/x")                   # a builder's: the engine need not have opened it
        self.assertEqual(self.ask("land", number=100001, head=B, approval="Reviews line 4242"), (200, {"state": "asked"}))
        (review,) = self.fake.pulls[0]["reviews"]
        self.assertEqual((review["user"]["login"], review["state"], review["commit_id"], review["body"]), ("ghost-reviewer", "APPROVED", B, "Reviews line 4242"))
        self.assertEqual(self.ask("land", number=100001, head=B, approval="again"), (200, {"state": "asked_already"}))
        self.assertEqual(len(self.fake.pulls[0]["reviews"]), 1)

    def test_land_says_what_became_of_it_and_never_asks_again_what_was_taken_back(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        self.assertEqual(self.ask("land", number=100001, head=B, approval="x"), (200, {"state": "moved"}))
        pull["labels"] = [{"name": "agent-stuck"}]
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "held", "reason": "agent-stuck"}))
        pull["labels"] = []
        pull["reviews"].append({"user": {"login": "ghost-reviewer"}, "state": "REQUEST_CHANGES", "commit_id": A, "dismissed": False, "stale": False})
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "taken_back"}))
        pull["reviews"] = [{"user": {"login": "ghost-reviewer"}, "state": "APPROVED", "commit_id": A, "dismissed": True, "stale": False, "official": True}]
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "taken_back"}))
        pull.update(merged=True, merge_commit_sha="e" * 40)
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "landed", "commit": "e" * 40}))
        pull.update(merged=False, state="closed")
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "not_open"}))

    def test_land_refuses_what_the_lane_would_not_count(self):
        self.fake.approvers = set()                                  # the reviewer is not on main's approvers: Forgejo says not official
        self.fake.open(ENGINE, "agent/issue-7")
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (409, {"error": "refused", "reason": "not_official"}))
        self.fake.approvers = {"ghost-reviewer"}
        self.fake.open(ENGINE, "main", head_repo=HOME)               # not from the working copy
        self.assertEqual(self.ask("land", number=100002, head="d" * 40, approval="x")[1]["reason"], "not_from_working_copy")
        self.fake.open(ENGINE, "agent/issue-7", title="WIP: later")
        self.assertEqual(self.ask("land", number=100003, head=A, approval="x")[1]["reason"], "draft")

    def test_land_never_approves_on_a_read_that_failed_and_says_when_the_head_moved_under_it(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        real = self.fake.__call__

        def no_reviews(method, url, headers, body, timeout):
            if method == "GET" and url.split("?")[0].endswith("/reviews"):
                return 500, b"{}"
            return real(method, url, headers, body, timeout)
        self.tokens.http = no_reviews
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x")[0], 503)
        self.assertEqual(pull["reviews"], [])

        def moves(method, url, headers, body, timeout):
            answer = real(method, url, headers, body, timeout)
            if method == "POST" and url.endswith("/reviews"):
                self.fake.branches[WORK]["agent/issue-7"] = B
            return answer
        self.tokens.http = moves
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "moved"}))

    def test_open_finds_its_key_after_the_branch_is_gone_and_one_key_line_is_ours(self):
        self.open(text="Mine.\n<!-- forge-open key=other -->")
        self.assertEqual(self.fake.pulls[0]["body"].count("<!-- forge-open key="), 1)
        self.assertIn("<!-- forge-open key=k1 -->", self.fake.pulls[0]["body"])
        del self.fake.branches[WORK]["agent/issue-7"]
        self.assertEqual(self.open(), (200, {"number": 100001, "created": False, "state": "open"}))

    def test_close_deletes_a_branch_only_while_it_is_still_its_own(self):
        self.open()
        self.fake.pulls[0]["state"] = "closed"
        shown = self.fake.shown
        self.fake.shown = lambda pull: dict(shown(pull), head=dict(shown(pull)["head"], sha=A))      # the closed one's head, as it was
        self.fake.branches[WORK]["agent/issue-7"] = B                                                # made again since, by other work
        self.assertEqual(self.ask("close", number=100001, comment="x", delete_branch=True)[1]["branch_deleted"], False)
        self.fake.branches[WORK]["agent/issue-7"] = A
        self.fake.open("bromigodev", "agent/issue-7")                                                # another open one comes from it
        self.assertEqual(self.ask("close", number=100001, comment="x", delete_branch=True)[1]["branch_deleted"], False)
        self.assertIn("agent/issue-7", self.fake.branches[WORK])

    def test_a_working_copy_pull_request_of_the_same_number_still_counts(self):
        self.open()
        self.fake.pulls[0]["state"] = "closed"
        inside = self.fake.open("bromigodev", "agent/issue-7", head_repo=WORK, repo=WORK)
        inside["number"] = 100001                                                                    # numbers are each repository's own
        self.assertEqual(self.ask("close", number=100001, comment="x", delete_branch=True)[1]["branch_deleted"], False)

    def test_a_take_back_that_comes_while_asking_wins(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        self.fake.take_back_while_posting = True
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "taken_back"}))
        self.assertTrue(pull["reviews"][0]["dismissed"], "its own approval dismissed")

    def test_an_approval_beside_a_take_back_is_dismissed_and_never_counts(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        pull["reviews"] = [{"id": 1, "user": {"login": "ghost-reviewer"}, "state": "REQUEST_CHANGES", "commit_id": A, "dismissed": False, "stale": False},
                           {"id": 2, "user": {"login": "ghost-reviewer"}, "state": "APPROVED", "commit_id": A, "dismissed": False, "stale": False, "official": True}]
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "taken_back"}))
        self.assertTrue(pull["reviews"][1]["dismissed"])

    def test_asks_are_one_at_a_time(self):
        entered, held = [], []

        class Watched:
            def __enter__(self_):
                entered.append(True)
                held.append(True)

            def __exit__(self_, *_):
                held.pop()
                return False
        self.tokens._writing = Watched()
        real = self.fake.__call__

        def inside(method, url, headers, body, timeout):
            if method != "GET":
                self.assertTrue(held, f"{method} {url} outside the lock")
            return real(method, url, headers, body, timeout)
        self.tokens.http = inside
        self.open()
        self.ask("close", number=100001, comment="x", delete_branch=True)
        self.assertEqual((len(entered), held), (2, []))

    def test_a_branch_another_pull_request_goes_into_is_kept(self):
        inside = self.fake.open("bromigodev", "feature", head_repo=WORK, repo=WORK)
        inside["base"] = {"ref": "wip/issue-7/run-5.1", "repo": {"full_name": WORK}, "repo_id": 3}
        self.assertEqual(self.ask("drop", branch="wip/issue-7/run-5.1")[0], 409)

    def test_a_held_one_with_a_take_back_still_loses_its_approval(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        pull["labels"] = [{"name": "agent-stuck"}]
        pull["reviews"] = [{"id": 1, "user": {"login": "ghost-reviewer"}, "state": "REQUEST_CHANGES", "commit_id": A, "dismissed": False, "stale": False},
                           {"id": 2, "user": {"login": "ghost-reviewer"}, "state": "APPROVED", "commit_id": A, "dismissed": False, "stale": False, "official": True}]
        self.assertEqual(self.ask("land", number=100001, head=A, approval="x"), (200, {"state": "taken_back"}))
        self.assertTrue(pull["reviews"][1]["dismissed"])

    def test_close_deletes_only_the_engines_own_kinds_of_branch(self):
        self.open(head="builder/x", key="kb")
        self.assertEqual(self.ask("close", number=100001, comment="x", delete_branch=True)[1]["branch_deleted"], False)
        self.assertIn("builder/x", self.fake.branches[WORK])

    # -- again
    def test_again_closes_and_opens_the_engines_own_at_that_head_with_a_word_first(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        self.assertEqual(self.ask("again", number=100001, head=A, comment="Its checks start again."), (200, {"state": "started"}))
        self.assertEqual([e["type"] for e in pull["timeline"]], ["comment", "close", "reopen"])
        self.assertTrue(pull["comments"][0].startswith(f"<!-- forge-again head={A} -->"))
        self.assertEqual(pull["state"], "open")

    def test_again_refuses_what_it_must_not_touch(self):
        pull = self.fake.open("bromigodev", "agent/issue-7")
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "not_engines")
        pull["user"] = {"login": ENGINE}
        self.assertEqual(self.ask("again", number=100001, head=B, comment="x"), (200, {"state": "moved"}))
        pull["reviews"] = [{"id": 1, "user": {"login": "ghost-reviewer"}, "state": "APPROVED", "commit_id": A, "dismissed": False, "stale": False, "official": True}]
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "asked_of_lane")
        pull["reviews"], pull["merged"] = [], True
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "merged")
        pull["merged"], pull["title"] = False, "WIP: later"
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "draft")
        self.assertEqual(pull["comments"], [])

    def test_a_close_it_could_not_undo_is_undone_by_the_next_ask_and_nobody_elses_ever(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        self.fake.reopen_fails = 2
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x"), (200, {"state": "closed"}))
        self.assertEqual(pull["state"], "closed")
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x"), (200, {"state": "started"}))
        self.assertEqual(len(pull["comments"]), 1, "only opened the second time")
        pull["state"] = "closed"
        pull["timeline"].append({"type": "close", "user": {"login": "someone"}})
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "closed_by_another")
        self.assertEqual(pull["state"], "closed")

    def test_a_persons_close_on_a_later_page_or_right_after_ours_stands(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        self.fake.reopen_fails = 2
        self.ask("again", number=100001, head=A, comment="x")              # closed by again, could not open
        pull["timeline"] += [{"type": "label", "user": {"login": "x"}}] * 60 + [{"type": "close", "user": {"login": "someone"}}]
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "closed_by_another")
        self.assertEqual(pull["state"], "closed")
        other = self.fake.open(ENGINE, "agent/issue-8", data={"title": "t", "body": ""})
        self.fake.branches[WORK]["agent/issue-8"] = A
        self.fake.person_closes_too = True
        self.assertEqual(self.ask("again", number=other["number"], head=A, comment="x")[1]["reason"], "closed_by_another")
        self.assertEqual(other["state"], "closed")

    def test_a_push_while_asking_is_never_closed_and_a_timeline_unread_is_unavailable(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        real = self.fake.__call__

        def push_after_comment(method, url, headers, body, timeout):
            answer = real(method, url, headers, body, timeout)
            if method == "POST" and url.endswith("/comments"):
                self.fake.branches[WORK]["agent/issue-7"] = B      # pushed just after the word went on
            return answer
        self.tokens.http = push_after_comment
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x"), (200, {"state": "moved"}))
        self.assertEqual(pull["state"], "open")
        self.tokens.http = real
        self.fake.branches[WORK]["agent/issue-7"] = A
        pull["state"] = "closed"
        pull["timeline"] = [{"type": "comment", "user": {"login": ENGINE}, "body": f"<!-- forge-again head={A} -->"}, {"type": "close", "user": {"login": ENGINE}}]

        def no_timeline(method, url, headers, body, timeout):
            if "/timeline" in url:
                return 500, b"{}"
            return real(method, url, headers, body, timeout)
        self.tokens.http = no_timeline
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[0], 503)
        self.assertEqual(pull["state"], "closed")

    def test_a_head_pushed_while_closed_by_again_is_reopened_and_said_moved(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        self.fake.reopen_fails = 2
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x"), (200, {"state": "closed"}))
        self.fake.branches[WORK]["agent/issue-7"] = B                 # pushed while closed
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x"), (200, {"state": "moved"}))
        self.assertEqual(pull["state"], "open", "its own close undone")

    def test_what_the_forge_hides_never_ends_a_list(self):
        """Somebody's pending review and a comment on a line are left out of a page after it was cut. The newest word stands behind them."""
        pull = self.fake.open(ENGINE, "agent/issue-7")
        old = {"id": 1, "user": {"login": "ghost-reviewer"}, "state": "APPROVED", "commit_id": A, "stale": False, "dismissed": False, "official": True}
        for many in (0, 9, 10, 11, 49, 50, 120):
            pull["reviews"] = [old, *({"id": 2 + n, "user": {"login": "x"}, "state": "PENDING" if n == 3 else "COMMENT", "commit_id": A} for n in range(many)), {**old, "id": 900, "state": "REQUEST_CHANGES"}]
            self.assertEqual(self.tokens._taken_back("example", f"/repos/{HOME}", pull["number"], A), (True, ""), many)
            pull["timeline"] = [{"type": "code" if n % 2 else "label", "user": {"login": "x"}} for n in range(many)] + ([{"type": "close", "user": {"login": "someone"}}] if many else [])
            seen, why = self.tokens._timeline("example", f"/repos/{HOME}", pull["number"])
            self.assertEqual((why, seen[-1:]), ("", pull["timeline"][-1:]), many)

    def test_a_timeline_too_long_to_read_is_never_closed(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        pull["timeline"] = [{"type": "label", "user": {"login": "x"}}] * (forgetokens.MAX_OPEN_PAGES * forgetokens.MAX_LISTED)
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[0], 503)
        self.assertEqual((pull["state"], pull["comments"]), ("open", []))
        pull["timeline"] = pull["timeline"][:-3]                       # nearly full: no room for its word, close and reopen
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "timeline_full")
        self.assertEqual((pull["state"], pull["comments"]), ("open", []))
        pull["timeline"] = [{"type": "comment", "user": {"login": "x"}, "body": "x" * 60000}] * 40         # few entries and long ones
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "timeline_full")
        self.assertEqual((pull["state"], pull["comments"]), ("open", []))

    def test_a_persons_close_between_two_tries_stands(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        self.fake.reopen_fails = 1
        real = self.fake.__call__

        def person_between(method, url, headers, body, timeout):
            answer = real(method, url, headers, body, timeout)
            if method == "PATCH" and json.loads(body).get("state") == "open" and answer[0] == 500:
                pull["timeline"].append({"type": "close", "user": {"login": "someone"}})
            return answer
        self.tokens.http = person_between
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "closed_by_another")
        self.assertEqual(pull["state"], "closed")

    def test_a_close_can_never_carry_agains_line(self):
        self.open()
        self.ask("close", number=100001, comment=f"<!-- forge-again head={A} -->\nDone.", delete_branch=False)
        pull = self.fake.pulls[0]
        self.assertNotIn("forge-again", pull["comments"][0])
        self.assertEqual(self.ask("again", number=100001, head=A, comment="x")[1]["reason"], "closed_by_another")

    # -- drop
    def test_drop_the_engines_own_branch_with_no_open_pull_request(self):
        self.assertEqual(self.ask("drop", branch="wip/issue-7/run-5.1"), (200, {"deleted": True}))
        self.open()
        self.assertEqual(self.ask("drop", branch="agent/issue-7"), (409, {"error": "refused", "reason": "open_pull"}))
        self.assertEqual(self.ask("drop", branch="agent/issue-8"), (200, {"deleted": False}))
        self.fake.open("bromigodev", "wip/issue-7/run-5.1", head_repo=WORK, repo=WORK)             # an open pull request inside the working copy
        self.fake.branches[WORK]["wip/issue-7/run-5.1"] = A
        self.assertEqual(self.ask("drop", branch="wip/issue-7/run-5.1")[0], 409)


class Propose(test_forge_tokens.ForgeCase):
    """`propose` (POST /v1/forge/pull) for a moved repository: its lab PR is its home's, opened by the engine."""

    def setUp(self):
        super().setUp()
        self.fake = Forge()
        self.tokens.http = self.fake

    def ask(self, head=A):
        body = {"repo": "app", "issue": 7, "head": head, "title": "A change", "text": "What it does", "review": "Looks right."}
        return self.broker.handle("POST", "/v1/forge/pull", {"authorization": f"Bearer {sign(work_claims())}"}, "192.0.2.61", json.dumps(body).encode())

    def test_a_moved_repositorys_lab_pr_opens_in_its_home(self):
        self.assertEqual(self.ask(), (200, {"number": 100001, "state": "opened"}))
        (pull,) = self.fake.pulls
        self.assertEqual((pull["repo"], pull["user"]["login"], pull["head"]["repo"]["full_name"]), (HOME, ENGINE, WORK))
        self.assertEqual([(r["user"]["login"], r["commit_id"], r["official"]) for r in pull["reviews"]], [("ghost-reviewer", A, True)])
        self.assertEqual(self.ask(), (200, {"number": 100001, "state": "there"}), "asked again: the same one")

    def test_what_was_closed_or_landed_meanwhile_is_not_opened_a_second_time(self):
        """The step that asked lost its machine after the answer and is begun again (scripts/work_home.py `finish`)."""
        for landed in (False, True):
            with self.subTest(landed=landed):
                self.fake.pulls.clear()
                self.fake.branches[WORK]["agent/issue-7"] = A
                self.assertEqual(self.ask()[1]["state"], "opened")
                self.fake.pulls[0].update(state="closed", merged=landed)
                if landed:
                    del self.fake.branches[WORK]["agent/issue-7"]
                wrote = len(self.fake.wrote())
                self.assertEqual(self.ask(), (200, {"number": 100001, "state": "over"}))
                self.assertEqual((len(self.fake.pulls), len(self.fake.wrote())), (1, wrote), "nothing opened, no branch made again")

    def test_an_open_one_at_that_commit_goes_before_a_closed_one(self):
        self.ask()
        self.fake.pulls[0]["state"] = "closed"
        self.fake.open(ENGINE, "agent/issue-7")
        self.assertEqual(self.ask(), (200, {"number": 100002, "state": "approved"}))

    def test_somebody_elses_closed_one_stops_nothing(self):
        self.fake.open("ghost-builder", "agent/issue-7")["state"] = "closed"
        self.assertEqual(self.ask(), (200, {"number": 100002, "state": "opened"}))

    def test_another_tickets_closed_one_at_that_commit_stops_nothing(self):
        self.fake.branches[WORK]["agent/issue-9"] = A
        self.fake.open(ENGINE, "agent/issue-9")["state"] = "closed"
        self.assertEqual(self.ask(), (200, {"number": 100002, "state": "opened"}))
        self.fake.pulls[1]["state"] = "closed"
        self.assertEqual(self.ask(), (200, {"number": 100002, "state": "over"}), "its own does")

    def test_the_next_attempt_after_a_closed_one_opens_its_own(self):
        """The branch moved on, and the closed one is listed at the branch's new commit: its own ref says it isn't."""
        self.ask()
        self.fake.pulls[0]["state"] = "closed"
        self.fake.branches[WORK]["agent/issue-7"] = B
        self.assertEqual(self.ask(head=B), (200, {"number": 100002, "state": "opened"}))

    def test_closed_ones_that_cannot_be_read_open_nothing(self):
        self.fake.down["GET", "pulls"] = (502, b"")
        self.assertEqual((self.ask()[0], self.fake.pulls), (503, []))

    def test_a_closed_ones_own_ref_that_cannot_be_read_opens_nothing(self):
        self.ask()
        self.fake.pulls[0]["state"] = "closed"
        self.fake.down["GET", "git"] = (502, b"")
        self.assertEqual((self.ask()[0], len(self.fake.pulls)), (503, 1))

    def test_a_held_one_is_never_approved_and_a_callers_key_line_is_taken_out(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        pull["labels"] = [{"name": "agent-gated-path"}]
        self.assertEqual(self.ask(), (200, {"number": 100001, "state": "held"}))
        self.assertEqual(pull["reviews"], [])
        self.fake.pulls.clear()
        body = {"repo": "app", "issue": 7, "head": A, "title": "A change", "text": "x\n<!-- forge-open key=k9 -->", "review": "Looks right."}
        self.broker.handle("POST", "/v1/forge/pull", {"authorization": f"Bearer {sign(work_claims())}"}, "192.0.2.61", json.dumps(body).encode())
        self.assertNotIn("forge-open", self.fake.pulls[0]["body"])

    def ask_with(self, head=A, **more):
        body = {"repo": "app", "issue": 7, "head": head, "title": "A change", "text": "What it does", "review": "Looks right.", **more}
        return self.broker.handle("POST", "/v1/forge/pull", {"authorization": f"Bearer {sign(work_claims())}"}, "192.0.2.61", json.dumps(body).encode())

    def test_published_without_an_approval_and_labelled_first(self):
        self.assertEqual(self.ask_with(approve=False, labels=["agent"]), (200, {"number": 100001, "state": "opened"}))
        (pull,) = self.fake.pulls
        self.assertEqual(([l["name"] for l in pull["labels"]], pull["reviews"]), (["agent"], []))
        self.assertEqual(self.ask_with(labels=["agent", "agent-gated-path"]), (200, {"number": 100001, "state": "held"}), "labels before the approval")
        self.assertEqual(pull["reviews"], [])
        self.assertEqual(self.ask_with(labels=["agent", "agent-gated-path", "agent-test-runner"]), (200, {"number": 100001, "state": "held"}), "the mark of a changed test runner holds nothing itself")
        for bad in ({"labels": ["agent-stuck"]}, {"labels": ["agent", "agent"]}, {"approve": "no"}):
            self.assertEqual(self.ask_with(**bad)[0], 400, bad)

    def test_labels_that_did_not_take_are_never_approved_on(self):
        real = self.fake.__call__

        def drops(method, url, headers, body, timeout):
            if method == "POST" and url.endswith("/labels"):
                return 200, b"[]"                                   # said yes, put nothing on
            return real(method, url, headers, body, timeout)
        self.tokens.http = drops
        self.assertEqual(self.ask_with(labels=["agent-gated-path"])[0], 503)
        self.assertEqual(self.fake.pulls[0]["reviews"], [])

    def test_a_differently_cased_name_is_the_same_home(self):
        self.assertEqual(self.tokens._home("example", HOME.upper())[1], "")
        self.fake.open(ENGINE, "agent/issue-7")
        answer, _ = self.tokens.propose("example", HOME.upper(), 7, B, "t", "x", "ok")
        self.assertEqual(answer["state"], "branch_has_pull")
        self.assertEqual(self.fake.branches[WORK]["agent/issue-7"], A, "kept, whatever the case of the ask")

    def test_a_pull_request_onto_another_branch_keeps_its_branch_too(self):
        pull = self.fake.open(ENGINE, "agent/issue-7")
        pull["base"] = {"ref": "release", "repo": {"full_name": HOME}, "repo_id": 2}
        self.assertEqual(self.ask_with(head=B)[1]["state"], "branch_has_pull")
        self.assertEqual(self.fake.branches[WORK]["agent/issue-7"], A)

    def test_a_fix_rounds_branch_is_never_deleted_from_under_its_pull_request(self):
        self.fake.open(ENGINE, "agent/issue-7")
        self.assertEqual(self.ask_with(head=B), (200, {"number": 100001, "state": "branch_has_pull"}))
        self.assertEqual((self.fake.branches[WORK]["agent/issue-7"], self.fake.pulls[0]["state"]), (A, "open"))

    def test_a_mirror_still_opens_in_the_working_copy_as_before(self):
        self.fake.mirror = True
        self.fake.branches[f"{OWNER}-work/app"] = self.fake.branches[WORK]
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.fake.pulls[0]["repo"], WORK)


CONTROL = REPO.split("/", 1)[1]


class DraftForge(Forge):
    """The control repository and its working copy, which holds files and can fall behind."""

    def __init__(self):
        super().__init__()
        self.home, self.work, self.behind = REPO, f"{OWNER}-work/{CONTROL}", False
        self.branches = {self.work: {"main": "d" * 40}, self.home: {"main": "d" * 40}}
        self.blobs, self.written = {"schedules/recap.md": A, "goals.md": B}, []

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        path = urllib.parse.unquote(parts.path).split("/api/v1/repos/", 1)[1]
        repo, rest = "/".join(path.split("/")[:2]), "/".join(path.split("/")[2:])
        if (method, rest.split("/")[0]) not in self.down:
            if method == "GET" and rest.startswith("contents/"):
                self.calls.append((method, path, "", None))
                there = [f["content"] for wrote, data in self.written for f in data["files"] if wrote == repo and f["path"] == rest[len("contents/"):]
                         and urllib.parse.parse_qs(parts.query).get("ref") == ["c" * 40]]
                if there:
                    return 200, json.dumps({"type": "file", "sha": "f" * 40, "encoding": "base64", "content": there[-1]}).encode()
                blob = self.blobs.get(rest[len("contents/"):]) if repo == self.home else None
                return (200, json.dumps({"type": "file", "sha": blob}).encode()) if blob else (404, b"{}")
            if method == "GET" and rest == f"git/blobs/{A}" and repo == self.home:
                return 200, json.dumps({"sha": A, "encoding": "base64", "content": base64.b64encode(b"old\n").decode()}).encode()
            if method == "POST" and rest == "sync_fork":
                self.calls.append((method, path, "", None))
                if not self.behind:
                    self.branches[repo]["main"] = self.branches[self.home]["main"]
                return 204, b""
            if method == "POST" and rest == "contents":
                data = json.loads(body)
                self.calls.append((method, path, "", data))
                self.written.append((repo, data))
                self.branches[repo][data["new_branch"]] = "c" * 40
                return 201, b"{}"
        answer = super().__call__(method, url, headers, body, timeout)
        if (method, rest) == ("GET", ""):
            return answer[0], json.dumps({**json.loads(answer[1]), "mirror": False}).encode()
        if (method, rest) == ("POST", "pulls"):
            self.pulls[-1]["head"]["repo"]["full_name"] = self.work
        return answer


class Drafts(test_forge_tokens.ForgeCase):
    """`draft`: one job's file, or the goals, of the control repository, as a pull request (agents scripts/agentlib/owndrafts.py)."""

    def setUp(self):
        super().setUp()
        self.fake = self.tokens.http = DraftForge()

    def draft(self, **over):
        document = {"schema": 1, "action": "draft", "repo": CONTROL, "branch": "schedule-edit/recap-0123abcd", "path": "schedules/recap.md", "text": "new\n", "was": A,
                    "title": "Schedule change: recap", "body": "What it does", "key": "edit:1", **over}
        return self.broker.handle("POST", forgetokens.PR_ROUTE, {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.61", json.dumps(document).encode())

    def test_one_commit_on_homes_newest_and_one_pull_request_a_key(self):
        self.fake.branches[REPO]["main"] = "e" * 40           # the working copy is behind
        self.assertEqual(self.draft(), (200, {"number": 100001, "created": True, "state": "open", "head": "c" * 40}))
        ((repo, wrote),) = self.fake.written
        self.assertEqual((repo, wrote["branch"], wrote["new_branch"], wrote["message"]), (self.fake.work, "main", "schedule-edit/recap-0123abcd", "Schedule change: recap"))
        self.assertEqual(wrote["files"], [{"operation": "update", "path": "schedules/recap.md", "sha": A, "content": "bmV3Cg=="}])
        self.assertEqual(self.fake.branches[self.fake.work]["main"], "e" * 40)
        (pull,) = self.fake.pulls
        self.assertEqual((pull["repo"], pull["user"]["login"], pull["base"]["ref"]), (REPO, ENGINE, "main"))
        self.assertEqual(self.draft()[1]["created"], False)
        for change, state in ((dict(state="closed"), "closed"), (dict(merged=True), "merged")):
            pull.update(change)
            self.assertEqual((self.draft()[1]["state"], len(self.fake.pulls), len(self.fake.written)), (state, 1, 1))
        pull["head"]["ref"] = "refs/pull/100001/head"          # what Forgejo says once its branch is deleted
        self.assertEqual(self.draft()[1]["state"], "merged")
        pull["head"]["ref"] = "schedule-edit/other-0123abcd"
        self.assertEqual(self.draft()[1]["reason"], "key_names_another_branch")
        self.assertEqual([p for _m, p, _s in self.fake.wrote() if p.endswith(("merge", "reviews"))], [], "nothing merges or approves")

    def test_a_new_file_a_removal_and_the_goals(self):
        for more, wrote in (({"path": "schedules/new.md", "was": None, "branch": "schedule-draft/new-01234567"}, ("create", False, True)),
                            ({"text": None}, ("delete", True, False)), ({"path": "goals.md", "was": B, "branch": "goals-draft/01234567"}, ("update", True, True))):
            self.fake = self.tokens.http = DraftForge()
            self.assertEqual(self.draft(**more)[0], 200, more)
            (change,) = self.fake.written[0][1]["files"]
            self.assertEqual((change["operation"], "sha" in change, "content" in change), wrote)

    def test_a_file_changed_meanwhile_is_never_written_over(self):
        for was in (B, None):
            self.assertEqual(self.draft(was=was), (409, {"error": "refused", "reason": "changed"}))
        self.assertEqual(self.fake.wrote(), [])

    def test_what_an_ask_before_left_is_made_anew(self):
        self.fake.branches[self.fake.work]["schedule-edit/recap-0123abcd"] = B
        self.assertEqual(self.draft()[1]["head"], "c" * 40)
        self.assertEqual([m for m, p, _s in self.fake.wrote() if "/branches/" in p], ["DELETE"])

    def test_a_working_copy_that_stays_behind_or_a_forge_that_is_away_makes_nothing(self):
        self.fake.branches[REPO]["main"], self.fake.behind = "e" * 40, True
        self.assertEqual(self.draft()[0], 503)
        self.assertEqual((self.fake.written, self.fake.pulls), ([], []))
        self.fake.behind, self.fake.down = False, {("GET", "contents"): 500}
        self.assertEqual((self.draft()[0], self.fake.written, self.fake.pulls), (503, [], []))

    def test_what_vector_drafted_is_kept_in_the_store_before_the_owner_is_asked(self):
        """Read back from the branch, under the lead's request; a change from the Schedules screen has its choice there already."""
        kept, given = [], [200, {"schema": 1, "result": "kept", "sha256": "0" * 64}]
        self.broker.sessions = types.SimpleNamespace(url="http://store.invalid:8080", token=lambda: "writer", send=lambda url, headers, body, timeout: (
            kept.append((url, headers["Session-Tenant"], json.loads(body))), (given[0], json.dumps(given[1]).encode()))[1])
        ask = {"path": "schedules/new.md", "was": None, "branch": "schedule-draft/new-01234567", "key": "draft:01234567" + "a" * 24}
        self.assertEqual(self.draft(**ask)[0], 200)
        ((url, tenant, said),) = kept
        self.assertEqual((url, tenant), ("http://store.invalid:8080/v1/owner-drafts/keep", self.broker.settings.businesses[0].name))
        self.assertEqual(said, {"schema": 1, "request": "01234567" + "a" * 24, "branch": ask["branch"], "number": 100001, "path": ask["path"], "was": None, "before": None, "text": "new\n"})
        self.assertEqual((self.draft(**ask)[1]["created"], len(kept), len(self.fake.pulls)), (False, 2, 1), "asked again: the same, and one pull request")
        for status, answer in ((503, {}), (200, {"result": "differs"}), (400, {})):
            given[:] = [status, answer]
            self.assertEqual(self.draft(**ask)[0], 503, "not kept: not opened as far as the tick knows")
        kept.clear()
        self.assertEqual((self.draft()[0], kept), (200, []))
        given[:] = [200, {"result": "kept"}]
        self.assertEqual(self.draft(branch="schedule-draft/recap-01234567", key="draft:01234567" + "b" * 24)[0], 200)
        self.assertEqual((kept[0][2]["was"], kept[0][2]["before"], kept[0][2]["text"]), (A, "old\n", "new\n"), "with what it changes")

    def test_no_other_file_branch_or_repository(self):
        for off in ({"path": "policy.yml"}, {"path": "schedules/../policy.yml"}, {"path": "schedules/a/b.md"}, {"path": "Schedules/a.md"}, {"branch": "main"}, {"branch": "agent/issue-7"},
                    {"branch": "goals-draft/01234567"}, {"path": "goals.md"}, {"was": "x"}, {"text": None, "was": None}, {"text": ""}, {"text": "x" * 70000}, {"title": "a\nb"},
                    {"path": "goals.md", "branch": "goals-draft/01234567", "text": None}, {"key": "a b"}, {"base": "main"}):
            self.assertEqual(self.draft(**off)[0], 400, off)
        self.assertEqual(self.draft(repo="app"), (403, {"error": "refused", "reason": "not_control"}))
        self.assertEqual(self.fake.wrote(), [])


if __name__ == "__main__":
    unittest.main()
