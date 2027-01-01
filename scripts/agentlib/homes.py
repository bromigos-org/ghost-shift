"""One client for both homes: each repository is asked for where it lives
(docs/how-it-works.md, "Reading a repository on the lab forge").

projects.yml says of each repository `home: github` or `home: forge`
(agentlib/projects.py `home`). `by_home` puts `ByHome` in front of the GitHub
client once any has moved; until then it gives that client back, and nothing
is different. The callers don't change: both clients have the same method
names and answer in the same shapes.

* A repository that moved is read from the forge alone. Its copy on GitHub is
  never asked, whatever the forge answers: it could be old. What the forge's
  client has no answer for is an error, as a read GitHub refused.
* Nothing is ever written to that copy either. A job that was given a writer
  for it writes on the forge through the broker: tickets and comments
  (WRITES; a run with its pass, `by_pass`), pull requests (PULLS). Every other write is refused here.
* A repository nobody knows the home of (projects.yml doesn't load, or doesn't
  name it while others have moved) is asked for nowhere.
* The organisation's list of repositories still comes from GitHub, and with it
  a repository's `id`, which the session store knows it by; what else it says of
  one that moved (its default branch, whether it is archived) is the forge's.
  In a round without a token for GitHub (`alone`) the list is projects.yml's:
  that is for the day nothing worked on lives there any more.
* The control repository is two things (agentlib/moved.py). While this job runs
  on GitHub, the engine's runs and records are read there after its code has
  moved; its code, pull requests and tickets are the forge's. Which one a call
  means is told by its name, an issue's label or its number, so most callers
  say nothing. `engine_side` and `code_side` are for one that has to.
* The search over the organisation's pull requests is GitHub's for those it
  has, those from before a move among them, and the forge's list for the rest.

Standard library only.
"""

from __future__ import annotations

import bisect
import os
import re
import urllib.parse
from datetime import timedelta

from . import brokerclient, decidinglabels, forgelogs, github, moved, projects, pullkeys
from .forgechecks import ForgeChecks
from .forgepulls import ForgePulls
from .forgeread import ForgeError
from .forgeroute import Failed, Route
from .forgetickets import Unseen
from .forgewrite import ForgeWrite
from .github import GitHubError

__all__ = ["ByHome", "by_home", "by_pass", "code_side", "engine_side", "moved_tickets", "moved_here", "on_forge", "unproven_runs"]

# Reads the forge answers, by GitHub's name for them: `(owner, repo, ...)`.
READS = ("behind_many", "blob", "branch_runs", "branch_sha", "check_runs", "closed_issues", "closed_items", "closed_pulls", "closing_pulls", "comments", "commit",
         "commit_statuses", "commits_since", "commits_touching", "compare", "compare_diff", "compare_status", "dir_list", "file_bytes", "file_text", "files_many",
         "issue", "issue_edits", "issue_events", "issue_history", "issue_reads", "issue_trust", "issues", "items_since", "job_log_tail", "job_said", "jobs_list",
         "labelled_issue_numbers_graphql", "labelled_issues_graphql", "open_items", "open_milestones", "open_pulls", "path_changed_since", "pull", "pull_commits",
         "pull_conflicts", "pull_files", "pulls_for_branch", "repo_comments", "repo_labels", "required_checks", "run_jobs", "runs_for_sha", "runs_list",
         "skipped_required", "state_list", "statuses", "tree", "tree_paths", "unfinished_runs", "who_wrote_many", "workflow_paths", "workflow_run", "workflow_runs", "workflow_runs_since")
FORGE_ALONE = ("seen_at", "as_labelled", "lost_record", "branch_checks", "pull_reviews", "working_red")         # GitHub needs none: its answers say who edited what, no job there can touch a record's label, and a pull request has its checks itself
# Of the forge too, and this module's own: see below.
OWN = ("org_repos", "repo", "closed_issues_many", "comments_many", "get", "paginate", "request", "text", "refresh_workflow_run")
# Writes to a ticket the broker makes on the forge, in a job that was given a writer with these names; refused in every other.
WRITES = ("add_labels", "assign", "close_issue", "comment", "create_issue", "ensure_label", "remove_label", "update_comment", "update_issue")
# Of a pull request that lives on the forge (agentlib/forgepulls.py), for the tick's Act alone.
PULLS = ("again", "close_pull", "draft_file", "drop_branch", "land", "open_pull")
# Of no repository: GitHub's.
PLAIN = ("close", "is_record", "waited_words", "rate_allowance", "edited_comments", "runs_in_job")         # the last two ask by GitHub's own ids (of comments, of runs), which the forge's have none of
# Everything else is refused for a repository that moved: its writes, and what the forge has no answer for.
# Of a run there, what Forgejo 15 has no address for: said as it is, so that nobody looks for a fault.
_NO_FILES = "a run's files can't be read on the lab forge: what a later run needs is in the session store"
ABSENT = {**dict.fromkeys(("artifact_zip", "delete_run_artifacts", "run_artifact", "run_artifacts"), _NO_FILES),
          "cancel_run": "the lab forge has no way to stop a run: nothing was done, and it goes on"}
_PATH = re.compile(r"(?:^|/)repos/+([^/?#]+)/+([^/?#]+)(?:/([^?#]*))?")         # wherever an address has it: GitHub takes a whole one too
_KEEP = ("id", "node_id")
# The control repository's own half, while the engine runs on GitHub: its runs, and its records by their number, their label, or a comment's number.
RUNS = ("artifact_zip", "cancel_run", "delete_run_artifacts", "dispatch", "refresh_workflow_run", "run_artifact", "run_artifacts", "run_jobs", "unfinished_runs", "workflow_run", "workflow_runs", "workflow_runs_since")
NUMBERED = ("add_labels", "assign", "close_issue", "comment", "comments", "fresh_issue", "issue", "issue_edits", "issue_events", "issue_history", "issue_trust", "remove_label", "update_issue")
LABELLED = ("issues", "labelled_issue_numbers_graphql", "labelled_issues_graphql", "state_list")
RECENT = timedelta(hours=24)        # how far back a run's unproven lines keep a tick on the forge from acting (`unproven_runs`)
GITHUB_RUNS = 10 ** 9                # its runs too (ledgerread.py MAX_FORGE_RUN)
GITHUB_COMMENTS = 10 ** 9           # GitHub's comments are numbered in the billions; a forge's own count from 1


class NoPass(ForgeError):
    """This job was given no way to ask the forge (`by_home`'s `lacking`): every job at GitHub that has no identity token. It is no
    fault of the forge's, so a job goes on without what lives there and says so. Never that there is nothing: that is not known."""


def on_forge(gh, repo: str) -> bool:
    """Is this repository read from the forge? `gh`: whatever client the caller has."""
    asked = getattr(gh, "lives_on_forge", None)
    return asked is not None and asked(repo) is True


def unproven_runs(control: str, now) -> tuple[list[int], list[int], str]:
    """Of a job on the forge: (GitHub's runs of the control repository that ledger lines name and the store doesn't have,
    those of them that are history, why such a tick may not act, or ''). An old one is history nobody kept: whatever run it was,
    or started, has ended, for no run's jobs may take that long together (tests/test_old_runs_on_the_forge.py adds them up). A recent one may have written a start, a hand-over or
    an attempt, and a tick that takes those for no lines does the same work again. GitHub counts up, so a run began no later
    than the next higher one the store has; the store misses one that ran long while it kept the shorter ones after it. And it
    began before any line it wrote: after a move the store gets no higher one, so the lines' own age ends the wait."""
    name = str(control).lower()
    missing = sorted(run for repo, run in github.UNPROVEN_RUNS if repo == name)
    if not missing:
        return [], [], ""
    if name in github.KEPT_SHORT:
        return missing, [], "the store's runs were not all read this time"
    kept = sorted((run, str(found.get("created_at") or "")) for (repo, run), found in github.KEPT_RUNS.items() if repo == name)
    cutoff = now - RECENT

    def old(run: int) -> bool:
        line = github.UNPROVEN_AT.get((name, run))
        if kept and line is not None and line < cutoff:     # a store that gives no run at all proves nothing old
            return True
        after = bisect.bisect(kept, (run, ""))
        return after < len(kept) and "" < kept[after][1] < cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")

    history = [run for run in missing if old(run)]
    recent = sorted(set(missing) - set(history))
    if not recent:
        return missing, history, ""
    return missing, history, f"GitHub's run {recent[-1]} may have begun in the last {int(RECENT.total_seconds() // 3600)} hours, and the store has to have it first"


def engine_side(gh):
    """The client for where the engine's own runs and records are, for a call whose name doesn't say it means those."""
    return gh._gh if isinstance(gh, ByHome) and not brokerclient.on_forge() else gh


def code_side(gh):
    """The same client with the control repository read by its home alone, its CI's runs on the forge included."""
    if not isinstance(gh, ByHome):
        return gh
    other = gh.over(gh._gh)
    other._records, other._held, other._ids = None, gh._held, gh._ids
    return other


def _no_answer(gh, error: GitHubError) -> bool:
    """Did GitHub give this run on the lab's forge no answer, so that it goes on with what the forge has? A refusal of GitHub's, or an error of the forge's, is no such thing."""
    return (isinstance(gh, ByHome) and brokerclient.on_forge() and gh._registry is not None and not isinstance(error, ForgeError)
            and (error.status == 0 or error.status >= 500))


def forge_hits(gh, error: GitHubError, query: str) -> list | None:
    """After a search over the organisation's pull requests failed with `error`: the forge's own hits, when it is GitHub that gave no answer.
    They are half an answer: for a caller to whom one missing means only that it is not known yet. None: go without, as ever."""
    gh = by_home_in(gh)
    if not _no_answer(gh, error):
        return None
    try:
        return gh._searched(query, [])
    except ForgeError:
        return None


def org_repos(gh, org: str) -> list[dict]:
    """The organisation's repositories, for a run that can go on without GitHub. In a run on the lab's forge that GitHub doesn't answer, those that live on
    the forge, as projects.yml names them and the forge describes them: the job works on with them and its log says so. One the forge
    doesn't describe is left out. Any refusal of GitHub's (a bad token, its rate limit) is still an error, and so is anything missing from the
    list of a round that has no token for GitHub (`ByHome.alone`): that one is whole or fails.
    `gh.unlisted` then says of each project that isn't in the list why: {name: why}. It is empty when GitHub answered. `gh` may be
    the client by home or anything in front of it."""
    gh = by_home_in(gh) or gh
    try:
        rows = gh.org_repos(org)
        if isinstance(gh, ByHome):
            gh.unlisted, gh.list_error = {}, ""
        return rows
    except GitHubError as error:
        if (isinstance(gh, ByHome) and gh.alone) or not _no_answer(gh, error):
            raise
        out, unlisted = [], {}
        for project in gh._registry.projects:
            try:
                if gh._home(org, project.name) == "forge":
                    out.append(gh.repo(org, project.name))
                else:
                    unlisted[project.name] = "it lives at GitHub, which doesn't answer"
            except ForgeError as unsaid:
                unlisted[project.name] = str(unsaid)
                print(f"::warning::{project.name} is left out of this run: {unsaid}")
        if not out:
            raise
        gh.unlisted = unlisted
        gh.list_error = f"GitHub's own error {error.status}" if error.status else "no answer"
        print(f"::warning::GitHub gave no list of the repositories ({str(error)[:200]}): this run goes on with the {len(out)} that live on the forge.")
        return out


def by_home_in(gh) -> "ByHome | None":
    """The client by home behind `gh` (agentlib/readonce.py stands in front of the planner's), None when there is none."""
    found = getattr(gh, "itself", None)
    return found if isinstance(found, ByHome) else None


# Of a job whose client for the ledgers knows no home: what its own pass was told, {(the pass, repository): the tickets}.
_TOLD: dict = {}
_PASSES = ("FORGE_READ_PASS_FILE", "FORGE_VERIFY_PASS_FILE", "FORGE_WRITE_PASS_FILE")


def moved_tickets(gh, cfg, repo: str) -> dict:
    """{GitHub's number: the one it has now} of a repository's tickets that moved to the lab forge with it; {} for one that didn't
    move. `gh`: whatever client the caller has; one that knows no home (a run's, for the ledgers) is helped by the job's own pass.
    A GitHubError when it can't be known: the caller waits or refuses, and never takes a ticket for one nothing was said of."""
    found = by_home_in(gh)
    if found is not None:
        return found.moved_tickets(repo)
    try:
        if projects.home(projects.load_homes(), repo) != "forge":
            return {}
    except projects.ProjectsError as error:
        raise ForgeError(0, str(repo), f"{error}: nobody knows where it lives") from None
    variable = next((name for name in _PASSES if brokerclient.run_pass(name)), "")
    key = (brokerclient.run_pass(variable) if variable else "", str(repo).lower())
    if not variable or key not in _TOLD:
        _TOLD[key] = by_pass(gh, cfg, variable or _PASSES[0]).moved_tickets(repo)
    return _TOLD[key]


def moved_here(gh) -> tuple[dict, dict]:
    """({repository: its `moved_tickets`}, {repository: why they aren't known}) of every one that lives on the lab forge."""
    found, known, unknown = by_home_in(gh), {}, {}
    for project in found._registry.projects if found is not None and found._registry is not None else ():
        try:
            if tickets := found.moved_tickets(project.name):
                known[project.name] = tickets
        except GitHubError as error:
            unknown[project.name] = error
    return known, unknown


def silent(gh) -> str:
    """The question GitHub gave no answer to, after which this round asked it nothing (agentlib/github.py `one_round`); '' while it answers."""
    found = by_home_in(gh)
    return found.silent if found is not None else ""


def list_error(gh) -> str:
    """What `org_repos` got from GitHub in its list's place: "no answer", or an error of GitHub's own; '' when the list came."""
    found = by_home_in(gh)
    return found.list_error if found is not None else ""


def unread(gh) -> list[dict]:
    """What `org_repos` left out of its last list, shaped like its rows from what projects.yml says, with `unread`: why. Nothing in
    such a repository was asked for, so a caller that keeps track of them holds these as they were, and never takes one for gone."""
    found = by_home_in(gh)
    out = []
    for name, why in (found.unlisted if found is not None else {}).items():
        project = found._registry.get(name)
        private = project.visibility == "private"
        out.append({"name": project.name, "full_name": f"{found._org}/{project.name}", "private": private, "visibility": "private" if private else "public",
                    "archived": project.status == "retired", **found._number(name), "unread": why})
    return out


class ByHome:
    def __init__(self, gh, forge, registry, org: str, route=None, records=None, write=None, pulls=None):
        """`forge`: the forge's client, or a ForgeError why there is none. `registry`: `projects.load_homes`'s, None when it didn't load.
        `write`: the forge's writer of tickets, or None in a job that writes nothing there. `pulls`: forgepulls.py, in the tick's Act."""
        self._pulls = pulls
        self._gh, self._forge, self._registry, self._org, self._route, self._write = gh, forge, registry, org, route, write
        self._records = records         # (the control repository, `is_record`): None where it has no half of its own on GitHub
        self._ids: dict = {}            # a repository's name in small letters -> what GitHub's list says of it that stays
        self._held: dict = {}           # one of the forge's that did not say what it is now -> why
        self.unlisted: dict = {}        # a project `org_repos` left out while GitHub didn't answer -> why
        self.list_error = ""            # and what it got from GitHub: "no answer" or its own error; a refusal is raised instead
        self.unseen: list = []          # the texts whose edits nobody saw: (repository, number)
        self.alone = False              # nothing worked on lives at GitHub, and this run has no token for it: `org_repos` is projects.yml's

    @property
    def itself(self) -> "ByHome":
        return self

    @property
    def limit_wait(self):
        return self._gh.limit_wait

    @limit_wait.setter
    def limit_wait(self, seconds):
        """How long GitHub's client waits for its rate limit; the forge has none."""
        self._gh.limit_wait = seconds

    def over(self, gh) -> "ByHome":
        """The same with `gh` in GitHub's place: a client in front of that one."""
        made = ByHome(gh, self._forge, self._registry, self._org, self._route, self._records, self._write, self._pulls)
        made.alone = self.alone
        return made

    def cost(self) -> str:
        return f"{self._route.asked} request(s) of the lab forge through the broker, {self._route.seconds:.0f} s" if self._route is not None else "the lab forge was not asked"

    # ------------------------------------------------------------ where

    def lives_on_forge(self, repo) -> bool:
        return self._home(self._org, repo) == "forge"

    def _home(self, owner, repo) -> str:
        """`github` or `forge`; an error for a repository nobody knows the home of, and for one that is held."""
        if str(owner).lower() == self._org.lower() and str(repo).lower() in self._held:
            raise self._held[str(repo).lower()]
        return self._listed(owner, repo)

    def _listed(self, owner, repo) -> str:
        """The same by projects.yml alone, whatever the forge says or doesn't."""
        if str(owner).lower() != self._org.lower():
            return "github"             # another account's: a public action, a person's own
        name = str(repo).lower()
        known = next((p.name for p in (self._registry.projects if self._registry is not None else ()) if p.name.lower() == name), repo)
        home = projects.home(self._registry, known)
        if home not in projects.HOMES:
            raise ForgeError(0, str(repo), "nobody knows where it lives: projects.yml " + ("does not load" if self._registry is None else "does not name it, and others have moved"))
        return home

    def _split(self, owner, repo) -> bool:
        """Is this the control repository, moved (or nobody knows: projects.yml doesn't load), while the engine still runs on GitHub?
        Its records are at GitHub then, and a forge that doesn't answer takes nothing from them."""
        return (self._records is not None and str(repo).lower() == self._records[0].lower() and str(owner).lower() == self._org.lower()
                and not brokerclient.on_forge() and (self._registry is None or self._listed(owner, repo) == "forge"))

    def _engines(self, name: str, args: tuple, more: dict) -> bool:
        """Does this call mean the engine's runs or records? Its `args` start after the repository."""
        first = args[0] if args else None
        if name in RUNS:
            return True
        if name in NUMBERED:
            return self._record(more.get("number", first))
        if name in LABELLED:
            return self._records[1](str(more.get("labels", more.get("label", first)) or "").split(","))
        if name == "create_issue":
            return self._records[1](more.get("labels", args[2] if len(args) > 2 else ()))
        if name == "ensure_label":
            return self._records[1]([more.get("name", first)])
        return name == "update_comment" and int(more.get("comment_id", first)) >= GITHUB_COMMENTS

    def _record(self, number) -> bool:
        """Is it a record by this number? A ticket's old number is not: the forge's client knows what became of it."""
        return type(number) is int and number < pullkeys.FIRST and self._gh.is_record(number)

    def _there(self):
        if isinstance(self._forge, Exception):
            raise self._forge
        return self._forge

    def moved_tickets(self, repo: str) -> dict:
        return self._there().moved_tickets(repo) if self._home(self._org, repo) == "forge" else {}

    def _run_there(self, owner: str, repo: str, run_id: int) -> dict | None:
        """One run of a repository of the forge's, or None when there is none, as GitHub's client says it. To a job on the forge
        the store's word comes first. The forge's own runs are proven by the lines the store has from them (github.py `ForgeRun`).
        GitHub's runs, from before a move, are the store's kept ones, settled or not: GitHub is not there to be asked, and a run
        re-run since reads as its last kept attempt, which can only keep a line from counting. One the store doesn't have is
        noted (`unproven_runs`): its lines count for nothing."""
        key = (str(repo).lower(), int(run_id))
        if brokerclient.on_forge():
            if key in github.FORGE_RUNS:
                return github.FORGE_RUNS[key]
            if key[1] >= GITHUB_RUNS:
                kept = github.KEPT_RUNS.get(key)
                if kept is None:
                    github.UNPROVEN_RUNS.add(key)
                return dict(kept) if kept is not None else None
        try:
            return self._told(self._there().workflow_run, owner, repo, run_id)
        except ForgeError as error:
            if error.status == 404:         # said only of a repository the forge shows (forgeread.py `_get`)
                return None
            raise

    # ------------------------------------------------------------ asking

    def __getattr__(self, name):
        if name in FORGE_ALONE:
            return lambda owner, repo, *args: self._alone(name, owner, repo, *args)
        if name in PULLS:
            return lambda owner, repo, *args, **kwargs: self._pull_act(name, owner, repo, *args, **kwargs)
        theirs = getattr(self._gh, name)
        if name in PLAIN or not callable(theirs):
            return theirs

        def asked(*args, **kwargs):
            owner = args[0] if args else kwargs.get("owner")
            repo = args[1] if len(args) > 1 else kwargs.get("repo")
            if not isinstance(owner, str) or not isinstance(repo, str):
                raise ForgeError(0, name, "asked without naming its repository")
            if (self._split(owner, repo) and self._engines(name, args[2:], kwargs)) or self._home(owner, repo) == "github":
                # What only the forge's writer takes: GitHub has no word for a write that is made once.
                return theirs(*args, **({key: value for key, value in kwargs.items() if key not in ("key", "speaker")} if name in WRITES else kwargs))
            if name in WRITES and self._write is not None:
                return getattr(self._write, name)(*args, **kwargs)
            if name == "fresh_issue":           # the incremental Plan's word for a ticket's text as it is now (incremental.py): every read of the forge's is
                return self._told(self._there().issue, *args, **kwargs)
            if name not in READS:
                raise ForgeError(0, f"{repo} {name}", ABSENT.get(name) or "the repository lives on the lab forge: this can't be read there, or would write to its copy on GitHub")
            if name == "workflow_run":
                return self._run_there(*args, **kwargs)
            return self._told(getattr(self._there(), name), *args, **kwargs)
        return asked

    def _alone(self, name: str, owner: str, repo: str, *args):
        if self._home(owner, repo) == "github":
            raise ForgeError(0, f"{repo} {name}", "asked of a repository on GitHub, whose own answers say it")
        return self._told(getattr(self._there(), name), owner, repo, *args)

    def _pull_act(self, name: str, owner: str, repo: str, *args, **kwargs):
        if self._home(owner, repo) == "github":
            if name == "close_pull":
                return self._gh.close_pull(owner, repo, *args[:1], **{k: v for k, v in kwargs.items() if k == "number"})
            raise ForgeError(0, f"{repo} {name}", "asked for a repository on GitHub: only the lab forge has it")
        if self._pulls is None:
            raise ForgeError(0, f"{repo} {name}", "the repository lives on the lab forge, and this job may not do that there")
        return getattr(self._pulls, name)(owner, repo, *args, **kwargs)

    def _told(self, read, *args, **kwargs):
        """The forge's answer. A text changed by nobody anybody saw is told to the store once, so that it stands from now on."""
        try:
            return read(*args, **kwargs)
        except Unseen as error:
            if (error.repo, error.number) not in self.unseen:
                self.unseen.append((error.repo, error.number))
                told = self._route is not None and self._route.unseen(error.repo, error.number, error.comment, error.now)
                print(f"::warning::{error.repo}#{error.number}: {error.message}; the ticket is held until it is read again"
                      + ("." if told else ", and the store could not be told."))
            raise

    # ------------------------------------------------------------ the organisation's

    def org_repos(self, org: str) -> list[dict]:
        if self.alone:
            return self._all_here(org)
        out = []
        for row in self._gh.org_repos(org):
            name = row.get("name") if isinstance(row, dict) else None
            if isinstance(name, str) and str(org).lower() == self._org.lower():
                self._ids[name.lower()] = {key: row[key] for key in _KEEP if key in row}
                project = self._registry.get(name) if self._registry is not None else None
                if project is not None and project.github_id and project.github_id != row.get("id"):
                    print(f"::warning::projects.yml says {name} is GitHub's repository {project.github_id}, and GitHub says {row.get('id')}: "
                          "a round without GitHub would take its sessions for another's.")
                try:
                    if self._home(org, name) == "forge":
                        row = {**row, **self._facts(org, name)}
                except ForgeError as error:
                    if not isinstance(error, NoPass):       # which every read of it says itself: where it lives is known all the same
                        self._held[name.lower()] = error    # GitHub's word on it could be old: listed, and nothing of it is read this time
            out.append(row)
        return out

    def _all_here(self, org: str) -> list[dict]:
        """The list without GitHub: every project of projects.yml, each as the forge describes it. The whole list or an error: one left
        out would be taken for a deleted one. A row's `id` is projects.yml's (`_number`); the forge doesn't know GitHub's."""
        out = []
        for project in self._registry.projects if self._registry is not None else ():
            if self._home(org, project.name) == "forge":
                out.append(self.repo(org, project.name))
            elif project.status in projects.LEFT_ALONE:
                private = project.visibility == "private"
                out.append({"name": project.name, "full_name": f"{org}/{project.name}", "archived": True, "private": private, "visibility": "private" if private else "public"})
            else:
                raise ForgeError(0, project.name, "it lives at GitHub, and this run has no token for GitHub")
        if not out:
            raise ForgeError(0, org, "projects.yml names no repository")
        return out

    def _number(self, repo: str) -> dict:
        """GitHub's number of it: from its list, else as projects.yml has it."""
        project = self._registry.get(repo) if self._registry is not None else None
        return self._ids.get(str(repo).lower()) or ({"id": project.github_id} if project is not None and project.github_id else {})

    def _facts(self, owner: str, repo: str) -> dict:
        found = self._there().repo(owner, repo)
        if type(found.get("archived")) is not bool or type(found.get("private")) is not bool:
            raise ForgeError(0, f"{repo}", "a repository out of shape")
        # Its code is on GitHub too: public there is public, whatever the forge shows.
        project = self._registry.get(found.get("name") or repo)
        private = found["private"] and project is not None and project.visibility == "private"
        return {"name": found.get("name") or repo, "full_name": found["full_name"], "default_branch": found["default_branch"], "archived": found["archived"], "private": private,
                "visibility": "private" if private else "public", "description": found.get("description") or None, "place": "forge"}

    def repo(self, owner: str, repo: str) -> dict:
        """One without its `id` when neither GitHub's list nor projects.yml says it: the forge's own number is another repository's on GitHub."""
        if self._home(owner, repo) == "github":
            return self._gh.repo(owner, repo)
        return {**self._number(repo), **self._facts(owner, repo)}

    def refresh_workflow_run(self, owner: str, repo: str, run_id: int, *rest, **kwargs) -> dict | None:
        if self._split(owner, repo) or self._home(owner, repo) == "github":
            return self._gh.refresh_workflow_run(owner, repo, run_id, *rest, **kwargs)
        return self._run_there(owner, repo, run_id)          # nothing of the forge's is kept

    def closed_issues_many(self, owner: str, repos: list, since: str) -> dict:
        homes, out = {}, {}
        for repo in dict.fromkeys(repos):
            try:
                homes[repo] = self._home(owner, repo)
            except ForgeError as error:
                out[repo] = error
        there, here = ([r for r, home in homes.items() if home == name] for name in ("github", "forge"))
        out.update(self._gh.closed_issues_many(owner, there, since) if there else {})
        for repo in here:
            try:
                out[repo] = self._there().closed_issues(owner, repo, since)
            except ForgeError as error:
                out[repo] = error
        return out

    def comments_many(self, owner: str, wanted: list) -> dict:
        there, here = [], []
        for repo, number in dict.fromkeys(wanted):
            try:
                (there if (self._split(owner, repo) and self._engines("comments", (number,), {})) or self._home(owner, repo) == "github" else here).append((repo, number))
            except ForgeError:
                continue                # the caller asks `comments` for it, which says why
        out = dict(self._gh.comments_many(owner, there)) if there else {}
        if here and not isinstance(self._forge, Exception):
            out.update(self._forge.comments_many(owner, here))
        return out

    # ------------------------------------------------------------ by its address

    def _by_path(self, path, params=None):
        """None for GitHub's; else ("search", None), or (what of it, its repository) of one that moved."""
        if str(path).lstrip("/") == "search/issues":
            return "search", None
        plain = urllib.parse.unquote(str(path).partition("?")[0])
        written, found = _PATH.search(str(path).partition("?")[0]), _PATH.search(plain)
        unnamed = re.search(r"(?:^|/)(?:repositories/|graphql\b)", plain, re.I)
        if unnamed and (found is None or unnamed.start() < found.start()):
            raise ForgeError(0, str(path), "an address that doesn't name its repository, which may have moved")
        if found is None or (self._split(found.group(1), found.group(2)) and self._engines_path(urllib.parse.unquote(str(path)), params or {})):
            return None
        if self._home(found.group(1), found.group(2)) == "github":
            return None
        same = written is not None and written.groups()[:2] == found.groups()[:2]
        return (written if same else found).group(3) or "", found.group(2)

    def _engines_path(self, path: str, params: dict) -> bool:
        """The same of an address."""
        rest, query = _PATH.search(path).group(3) or "", path.partition("?")[2]
        issue = re.fullmatch(r"issues/([0-9]+)(?:/.*)?", rest)
        if issue:
            return self._record(int(issue.group(1)))
        labels = params.get("labels") or ",".join(urllib.parse.parse_qs(query).get("labels", ()))
        return rest.startswith(("actions/", "issues/comments/")) or (rest == "issues" and self._records[1](str(labels).split(",")))

    def get(self, path: str, *rest, **params):
        what = self._by_path(path, params)
        if what is None:
            return self._gh.get(path, *rest, **params)
        if what[0] == "search":
            found = self._gh.get(path, *rest, **params)
            return {**found, "items": self._searched(str(params.get("q") or ""), found.get("items") or [])} if isinstance(found, dict) else found
        rest_of_it, repo = what
        there, most, page = self._there(), int(params.get("per_page") or 30), int(params.get("page") or 1)
        two = re.fullmatch(r"compare/([^/]+?)\.\.\.([^/]+)", rest_of_it)
        if two:
            return there.compare(self._org, repo, *(urllib.parse.unquote(side) for side in two.groups()))
        tree = re.fullmatch(r"git/trees/([^/]+)", rest_of_it)
        if tree and params.get("recursive"):
            entries = there._tree(self._org, repo, there._sha(self._org, repo, urllib.parse.unquote(tree.group(1))))
            return {"truncated": False, "tree": [{"path": name, "type": kind, "mode": mode, "sha": sha} for name, (kind, mode, sha) in entries.items()]}
        if rest_of_it == "pulls" and params.get("state") == "closed" and params.get("sort") == "updated" and params.get("direction") == "desc":
            rows = sorted((p for p in there._all_pulls(self._org, repo) if p["state"] == "closed"), key=lambda p: str(p.get("updated_at") or ""), reverse=True)
            return rows[most * (page - 1):most * page]
        runs = re.fullmatch(r"actions/workflows/([A-Za-z0-9_.-]+)/runs", rest_of_it)
        if runs and set(params) <= {"branch", "status", "per_page"} and params.get("status") == "success":
            branch = {"ref": f"refs/heads/{params['branch']}"} if params.get("branch") else {}
            return {"workflow_runs": there._runs(self._org, repo, most, workflow_id=runs.group(1), status="success", **branch)[0]}
        raise ForgeError(0, str(path), "the repository lives on the lab forge, which has no answer for this address")

    def _elsewhere(self, path, params=None) -> None:
        what = self._by_path(path, params)
        if what is not None and what[0] != "search":
            raise ForgeError(0, str(path), "the repository lives on the lab forge: this address is its copy's on GitHub")

    def request(self, method: str, path: str, *rest, **kwargs):
        made = (kwargs.get("body") or {}).get("labels") if isinstance(kwargs.get("body"), dict) and method == "POST" else None
        self._elsewhere(path, {"labels": ",".join(map(str, made))} if isinstance(made, list) else kwargs.get("params") or (rest[0] if rest else None))
        return self._gh.request(method, path, *rest, **kwargs)

    def text(self, path: str, *rest, **kwargs):
        self._elsewhere(path)
        return self._gh.text(path, *rest, **kwargs)

    def paginate(self, path: str, params: dict | None = None, *rest, **kwargs):
        what = self._by_path(path, params)
        if what is None:
            return self._gh.paginate(path, params, *rest, **kwargs)
        if what[0] != "search":
            raise ForgeError(0, str(path), "the repository lives on the lab forge, which has no answer for this address")
        return self._searched(str((params or {}).get("q") or ""), self._gh.paginate(path, params, *rest, **kwargs) or [])

    def _searched(self, query: str, found: list) -> list:
        """GitHub's hits and the forge's. GitHub's of a repository that moved are true of what merged there before; an open one there is a leftover."""
        state = "merged" if "is:merged" in query else "open" if "is:open" in query else ""
        words = re.findall(r'"[^"]+"|\S+', query)
        since = next((w[len("merged:>="):] for w in words if w.startswith("merged:>=")), "")
        by = next((w[len("author:app/"):] + "[bot]" for w in words if w.startswith("author:app/")), "")
        plain = [w.strip('"').lower() for w in words if w != "OR" and not re.match(r"[a-z]+:", w)]
        if not state or "is:pr" not in words or f"org:{self._org}".lower() not in query.lower() or not plain or ("OR" not in words and len(plain) > 1):
            raise ForgeError(0, "search/issues", "a search the forge's pull requests can't be held to")
        out = []
        for row in found:
            name = str(row.get("repository_url") or "").rsplit("/", 1)[-1] if isinstance(row, dict) else ""
            try:
                if state == "open" and name and self.lives_on_forge(name):
                    continue
            except ForgeError:
                continue
            out.append(row)
        for project in self._registry.projects if self._registry is not None else ():
            if project.home != "forge":
                continue
            # One that can't be read fails the search: without it "no pull request has this ticket" would be a guess, and work done twice.
            for pull in self._there()._all_pulls(self._org, project.name):
                at = pull.get("merged_at") if state == "merged" else pull["state"] == "open"
                text = f"{pull.get('title') or ''}\n{pull.get('body') or ''}".lower()
                if at and (state == "open" or at[:len(since)] >= since) and (not by or (pull.get("user") or {}).get("login") == by) and any(word in text for word in plain):
                    out.append({**pull, "repository_url": f"https://api.github.com/repos/{self._org}/{project.name}", "pull_request": {"merged_at": pull.get("merged_at")}})
        return out


def _records(cfg) -> tuple:
    own = moved.RECORDS | {cfg.label("state"), cfg.label("digest")}
    return cfg.control_repo, lambda labels: moved.is_record(labels, own)


def by_home(gh, cfg, identity=None, registry=None, writer=None, lacking: str = "", pulls=None, alone: bool = False, one_round: bool = False):
    """`gh` itself while no repository has moved; else the client that asks each where it lives.
    `identity(broker)`: mints the job's identity token made out to it; None in a job that has none. `registry`: a test's own.
    `writer(broker)`: the forge's writer, in a job that has one. `pulls`: the same mint
    in the job that opens, closes and lands pull requests there (Act). `lacking`: why this job can't ask the forge at all. `alone`: there is no token for
    GitHub, because nothing worked on lives there (`ByHome.alone`).
    `one_round`: a step of the tick, which gives up on GitHub at the first question without an answer (agentlib/github.py); a run that lasts keeps asking."""
    if registry is None:
        try:
            registry = projects.load_homes()
        except projects.ProjectsError as error:
            print(f"::error::{error}: nobody knows where any repository lives, so none is worked on.")
            return ByHome(gh, ForgeError(0, "", str(error)), None, cfg.org, records=_records(cfg))
    if not any(p.home != projects.DEFAULT_HOME for p in registry.projects):
        return gh
    gh.one_round = one_round
    write = act = None
    try:
        if lacking:
            raise Failed(lacking)
        broker = os.environ.get("AGENT_BROKER_URL", "") if identity is not None else ""
        route = Route(broker, lambda: identity(broker))
        forge = ForgeChecks(route.ask, cfg.org, people=cfg.sessions_forge_people, edits=route.edits, words=route.words, deciding=decidinglabels.of(cfg),
                            records=(*_records(cfg), cfg.bot_login) if brokerclient.on_forge() else None, origins=route.origins,
                            logs=lambda org, repo, task, most: forgelogs.answer(org, repo, task, min(most, forgelogs.MAX_BYTES), identity))
        write = writer(broker) if writer is not None else None
        act = ForgePulls(broker, pulls, cfg.org) if pulls is not None else None
    except Failed as error:
        # A job that was given no pass goes on without them (a scheduled job at GitHub gets none): said, and no cause of a failure.
        print(f"::{'warning' if lacking else 'error'}::The repositories on the lab forge can't be read: {error}.")
        route, forge = None, (NoPass if lacking else ForgeError)(0, "", str(error))
    made = ByHome(gh, forge, registry, cfg.org, route, _records(cfg), write, act)
    made.alone = alone
    return made


def by_pass(gh, cfg, variable: str = "FORGE_READ_PASS_FILE", writes: bool = False, registry=None):
    """`by_home` for a job without an identity: the broker is asked with the run's pass (scripts/ledger_pass.py), from the
    file `variable` names. `writes`: it is a pass to write tickets with too. Never an identity token instead, never GitHub."""
    found = brokerclient.run_pass(variable)
    return by_home(gh, cfg, lambda _broker: found, registry, (lambda broker: ForgeWrite.with_pass(broker, variable)) if writes else None,
                   "" if found else f"this job has no pass for it ({variable})")
