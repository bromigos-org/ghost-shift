"""The shift doctor's `router_names` check (control#6066, a part of ticket 559):
the lab names the lab repository gives the router's reverse proxy against the
names the router serves now. On 2026-12-02 the live view of VECTOR's desk
answered "not found": its name was merged on 11-30 and the router's play had
not run since, and nothing said so. No network.

The lab's answer has the shape the account broker's POST /v1/observe gives
each query (broker/broker.py `ObserveDesk.ask`: {"status": "ok", "series":
[{"labels", "value"}]}, or {"status": "error", "reason"}; `shape_series`), and
a query the broker's configuration lacks is simply not in `results`.
The lab repository's file is the shape of lab-infra
ansible/inventory/group_vars/gateway.yml (`nginx_services`, read 2026-12-24),
with made-up backends. The stand-in GitHub serves only the two reads the
collector makes, as GitHub's REST API answers them (GET
/repos/{owner}/{repo}/contents/{path}: base64 `content` with `encoding`
"base64"; GET /repos/{owner}/{repo}/commits?path=: a list of commits, newest
first, each `commit.committer.date`; docs.github.com/en/rest/repos/contents
and /rest/commits/commits, API version 2022-11-28, read 2026-12-24), and
refuses every other route with a 404 as GitHub does."""
from __future__ import annotations

import base64
import importlib.util
import os
import unittest
from datetime import datetime, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, schedules
from agentlib.github import GitHubError
import doctor as doctor_steps

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAKEN = "2026-12-24T18:00:00Z"
NOW = datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)

GATEWAY = """---
cert_dir: /data/example
udm_port_forwards:
  - name: wan-to-proxy          # a port forward is no lab name
    port: "443"

# LAN-only reverse proxy services.
nginx_unlisted_backend: "http://proxy.example"
nginx_services:
  - name: wiki
    backend: "https://hypervisor.example:8006"
    upstream_host: "wiki:8006"

  # The live view of VECTOR's desk.
  - name: desk
    backend: "http://proxy.example"
    upstream_host: "desk.lab.example"

  - name: "Board"
    backend: "http://proxy.example"
    upstream_host: "board.lab.example"

udm_after:
  - name: not-a-router-name
"""


def served(*names, value=1):
    return {"results": {"router_served_names": {"status": "ok", "series": [{"labels": {"name": n}, "value": value} for n in names]}}}


def data(names=("board", "desk", "wiki"), changed="2026-12-24T10:00:00Z"):
    return {"lab_repo": "lab-infra", "control_repo": "agents", "taken_at": TAKEN, "router_names": list(names), "router_names_changed_at": changed}


class ParseRouterNames(unittest.TestCase):
    def test_only_the_names_of_nginx_services(self):
        self.assertEqual(doctor.parse_router_names(GATEWAY), ["board", "desk", "wiki"])

    def test_no_list_or_no_text_is_not_read(self):
        self.assertIsNone(doctor.parse_router_names("cert_dir: /x\n"))
        self.assertIsNone(doctor.parse_router_names(None))
        self.assertEqual(doctor.parse_router_names("nginx_services: []\n"), [])


class RouterNames(unittest.TestCase):
    def test_a_merged_name_the_router_does_not_serve_is_a_notice(self):
        """2 Dec: `desk` in the repository, not served by the router."""
        (found,) = doctor.check_router_names(data(), served("board", "wiki"))
        self.assertEqual((found.check, found.severity, found.action, found.repo, found.lane), ("router_names", "slow", "ticket", "lab-infra", "lead"))
        self.assertEqual(found.facts, {"missing": ["desk"], "extra": []})
        self.assertIn("In the repository, not served by the router: desk.", found.evidence)
        self.assertIn("1 lab name(s) in the repository the router does not serve", found.summary)
        self.assertIn("## Done when", found.ticket_body)
        self.assertIn(doctor.ROUTER_NAMES_FILE, found.ticket_body)

    def test_a_name_still_served_after_its_removal_is_a_notice_too(self):
        (found,) = doctor.check_router_names(data(("board", "wiki")), served("board", "desk", "wiki"))
        self.assertEqual(found.facts, {"missing": [], "extra": ["desk"]})
        self.assertIn("Served by the router, no longer in the repository: desk.", found.evidence)
        (both,) = doctor.check_router_names(data(("board", "forge")), served("board", "desk"))
        self.assertEqual(both.facts, {"missing": ["forge"], "extra": ["desk"]})

    def test_a_series_at_zero_is_not_served(self):
        lab = served("board", "wiki")
        lab["results"]["router_served_names"]["series"].append({"labels": {"name": "desk"}, "value": 0})
        (found,) = doctor.check_router_names(data(), lab)
        self.assertEqual(found.facts["missing"], ["desk"])

    def test_quiet_when_they_agree(self):
        self.assertEqual(doctor.check_router_names(data(), served("Board", "desk", "wiki")), [])

    def test_quiet_while_a_change_may_still_be_applied(self):
        fresh = data(changed="2026-12-24T17:30:00Z")
        self.assertEqual(doctor.check_router_names(fresh, served("board", "wiki")), [])
        # Past the time an apply takes, the same difference is drift.
        late = data(changed="2026-12-24T16:59:00Z")
        self.assertEqual(len(doctor.check_router_names(late, served("board", "wiki"))), 1)

    def test_quiet_while_either_side_is_unread(self):
        # An empty answer is Prometheus's for a metric nobody publishes yet: not "the router serves nothing".
        for lab in (None, {"results": {}}, {"results": {"router_served_names": {"status": "error", "reason": "not_an_instant_vector"}}}, served()):
            self.assertEqual(doctor.check_router_names(data(), lab), [])
        unread = data()
        unread["router_names"] = None
        self.assertEqual(doctor.check_router_names(unread, served("board")), [])

    def test_quiet_unread_router_proves_nothing_for_closing(self):
        """A lab without the query (a broker not configured for it yet) closes no ticket of this check."""
        github = {**data(), "checks": ["router_names"]}
        self.assertNotIn("router_names", doctor.checks_that_ran(github, {"results": {"argocd_apps": {"status": "ok", "series": []}}}, []))
        self.assertIn("router_names", doctor.checks_that_ran(github, served("board", "desk", "wiki"), []))
        self.assertNotIn("router_names", doctor.checks_that_ran({**github, "router_names": None}, served("board"), []))

    def test_a_default_doctor_run_raises_it(self):
        """A schedule that names no `checks` runs every check but the opt-in ones: the drift is in its findings."""
        findings, problems = doctor.run_checks(data(), served("board", "wiki"))
        self.assertEqual([p for p in problems if "router_names" in p], [])
        (found,) = [f for f in findings if f.check == "router_names"]
        self.assertEqual(found.facts, {"missing": ["desk"], "extra": []})

    def test_quiet_with_the_lab_unread_closes_nothing(self):
        """With the lab's numbers unread, silence is no pass: the ticket stays open."""
        github = {**data(), "checks": ["router_names"]}
        self.assertNotIn("router_names", doctor.checks_that_ran(github, None, []))
        self.assertEqual(doctor.check_router_names(github, None), [])

    def test_a_doctor_schedule_may_name_it(self):
        text = "---\nname: Router doctor\npurpose: Says when the router drifts\ncategory: doctor\nwhen: daily 09:05\nkind: doctor\ntools: [github-read, lab-read]\nchecks: [router_names]\nrepos: projects\n---\nWrite the opening of the router doctor digest from findings.md.\n"
        self.assertEqual(list(schedules.parse("router-doctor", text).checks), ["router_names"])
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("router-doctor", text.replace("[router_names]", "[router_namez]"))

    def test_the_lab_answer_handed_on_keeps_the_router_names(self):
        """The observe job hands the later jobs only the queries a check reads (scripts/doctor.py `pack_lab_kept`)."""
        spec = importlib.util.spec_from_file_location("doctor_script_router", os.path.join(ROOT, "scripts", "doctor.py"))
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        answer = {"schema": 1, "results": {**served("board")["results"], "not_read_by_any_check": {"status": "ok", "series": []}}}
        text, dropped = script.pack_lab_kept(answer)
        self.assertEqual(dropped, [])
        self.assertEqual(set(script.unpack_lab(text)["results"]), {"router_served_names"})


# GitHub's REST API for the two reads, as documented (read 2026-12-24, API version 2022-11-28;
# the live API was not called: this lane's egress refuses api.github.com):
#   GET /repos/{owner}/{repo}/contents/{path}
#     https://docs.github.com/en/rest/repos/contents?apiVersion=2022-11-28#get-repository-content
#     query `ref` only; 404 for a path or repository that is not there.
#   GET /repos/{owner}/{repo}/commits  ("List commits")
#     https://docs.github.com/en/rest/commits/commits?apiVersion=2022-11-28#list-commits
#     query parameters, each `"in": "query"`, none required: sha, path, author, committer, since,
#     until, per_page, page. Of `path` the page says "Only commits containing this file path will
#     be returned." (schema `{"type": "string"}`); of `per_page` "The number of results per page
#     (max 100)." (schema `{"type": "integer", "default": 30}`). Newest first; 404 for no such repository.
# The stand-in is stricter where the documentation is silent: a query parameter it does not list,
# a `path` that is not a string, or a per_page that is not an integer from 1 to 100, is refused
# (422) rather than ignored.
COMMITS_QUERY = {"sha", "path", "author", "committer", "since", "until", "per_page", "page"}


class FakeLabRepo:
    """The lab repository on GitHub: its gateway file and a history in which the newest commit touched another file."""

    def __init__(self, text=GATEWAY, history=None, history_status=None):
        self.text, self.history_status, self.asked = text, history_status, []
        # Newest first, each with the files it changed.
        self.history = [
            ({"sha": "e" * 40, "commit": {"committer": {"date": "2026-12-24T17:50:00Z"}}}, {"helm/other/values.yaml"}),
            ({"sha": "d" * 40, "commit": {"committer": {"date": "2026-12-24T10:00:00Z"}}}, {doctor.ROUTER_NAMES_FILE}),
            ({"sha": "c" * 40, "commit": {"committer": {"date": "2026-12-01T10:00:00Z"}}}, {doctor.ROUTER_NAMES_FILE, "README.md"}),
        ] if history is None else history

    def get(self, path, **params):
        self.asked.append(("GET", path, params))
        if set(params) - {"ref"}:
            raise GitHubError(422, "GET", path, "Validation Failed")
        if path == "repos/acme/lab-infra/contents/" + doctor.ROUTER_NAMES_FILE and self.text is not None:
            return {"type": "file", "encoding": "base64", "path": doctor.ROUTER_NAMES_FILE, "content": base64.b64encode(self.text.encode()).decode()}
        raise GitHubError(404, "GET", path, "Not Found")

    def request(self, method, path, params=None, body=None):
        params = dict(params or {})
        self.asked.append((method, path, params))
        if method != "GET" or path != "repos/acme/lab-infra/commits" or body is not None:
            raise GitHubError(404, method, path, "Not Found")
        per_page = params.get("per_page", 30)
        if (set(params) - COMMITS_QUERY or not isinstance(per_page, int) or not 1 <= per_page <= 100
                or not isinstance(params.get("path", ""), str)):
            raise GitHubError(422, method, path, "Validation Failed")
        if self.history_status:
            raise GitHubError(self.history_status, method, path, "Server Error")
        found = [commit for commit, files in self.history if "path" not in params or params["path"] in files]
        return found[:per_page]


class Collect(unittest.TestCase):
    def collector(self, gh):
        return doctor_steps.Collector(gh, "acme", [], NOW, lab_repo="lab-infra", control_repo="agents")

    def test_it_reads_the_names_and_when_the_file_last_changed(self):
        """The file's own last commit, not the repository's newest (which touched another file)."""
        gh = FakeLabRepo()
        one = self.collector(gh)
        self.assertEqual(one.router_names(), (["board", "desk", "wiki"], "2026-12-24T10:00:00Z"))
        self.assertFalse(getattr(one, "unread_checks", set()))
        self.assertIn(("GET", "repos/acme/lab-infra/commits", {"path": doctor.ROUTER_NAMES_FILE, "per_page": 1}), gh.asked)

    def test_a_file_with_no_history_has_no_change_time(self):
        self.assertEqual(self.collector(FakeLabRepo(history=[])).router_names(), (["board", "desk", "wiki"], None))

    def test_the_stand_in_refuses_what_github_refuses(self):
        gh = FakeLabRepo()
        for method, path, params in (("POST", "repos/acme/lab-infra/commits", {}), ("GET", "repos/acme/other/commits", {}),
                                     ("GET", "repos/acme/lab-infra/commits", {"per_page": 101}), ("GET", "repos/acme/lab-infra/commits", {"files": "x"}),
                                     ("GET", "repos/acme/lab-infra/commits", {"path": ["a", "b"]})):
            with self.assertRaises(GitHubError):
                gh.request(method, path, params)
        with self.assertRaises(GitHubError):
            gh.get("repos/acme/lab-infra/contents/README.md")

    def test_an_unreadable_file_or_history_reads_nothing(self):
        for gh in (FakeLabRepo(text=None), FakeLabRepo(text="cert_dir: /x\n"), FakeLabRepo(history_status=502)):
            self.assertEqual(self.collector(gh).router_names(), (None, None))
        failed = self.collector(FakeLabRepo(history_status=502))
        failed.router_names()
        self.assertIn("router_names", failed.unread_checks)

    def test_no_lab_repository_reads_nothing(self):
        gh = FakeLabRepo()
        self.assertEqual(doctor_steps.Collector(gh, "acme", [], NOW, control_repo="agents").router_names(), (None, None))
        self.assertEqual(gh.asked, [])


if __name__ == "__main__":
    unittest.main()
