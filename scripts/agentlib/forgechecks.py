"""The checks and workflow runs of a repository that lives on the lab forge,
read from there, in GitHub's shape (docs/how-it-works.md, "Where a repository
lives"). `ForgeChecks` adds them to the forge's client.

What Forgejo 15.0.13 does otherwise, measured (tests/forge_checks_proof.py
asks a real one again), and what is made of it here:

* It has no check runs: a workflow's jobs report as commit statuses, named
  `<workflow> / <job> (<event>)`, which is the name a protected branch
  requires. One that a person's or an account's token set has a maker, and is
  among `statuses`, whatever it links to. One without may be a workflow's or
  written by any job with its own token, of any name and on any commit. So it
  is a check only as far as a run bears it out (`_borne_out`), which no job
  can write: that run is of this commit, by the event and the workflow the
  name says, and how the job is, is what the run and its tasks say, never the
  status. What no run bears out is nobody's word, and left out.
* A job skipped for the one before it has no task: only the words of its
  status tell it from one that waits.
* A job's link has its run's number in the repository, not the run's id, so
  that number is what ties the two here (`check_suite`).
* A run doesn't say which attempt it is. A job run twice is listed twice, so
  a run asked for by itself is given one from that; a list of runs has none.
* Nor does it say its workflow's name, or where the file is: `name` is the
  file's, and the folder the one its commit has. In a list over many commits
  it is the default branch's, or each one would cost a question.
* A workflow file it can't read makes a run that failed at once, with no job
  and no task, and one status, `<file> / <the run's title> (<event>)`. That
  is a failed check (`UNREAD`): left unread, the change would stand still.
* It has no annotations and tells no steps. Its runner writes both into the
  job's log, so `job_said` reads them there (agentlib/forgejoblog.py).
* No token may read a job's log: `logs` asks where they are kept. A log goes
  by its task's number, which a status doesn't say: found by the run and the
  job's name when the log of a check that failed is asked for. A check's own
  number is below 1, so that no status's is ever taken for a task's.
"""
from __future__ import annotations

import json
import re
from datetime import timedelta

from . import forgejoblog, forgeread, runtime
from .forgeread import MOST_PAGES, PAGE, ForgeError, _q, _utc
from .forgetickets import ForgeTickets

__all__ = ["ForgeChecks", "FOLDERS"]

FOLDERS = (".forgejo/workflows", ".gitea/workflows", ".github/workflows")       # the first there is, is the one it takes
_LINK = re.compile(r"/actions/runs/([1-9][0-9]{0,9})/jobs/([0-9]{1,4})")
_RUN = {"success": ("completed", "success"), "failure": ("completed", "failure"), "cancelled": ("completed", "cancelled"), "skipped": ("completed", "skipped"),
        "running": ("in_progress", None), "waiting": ("queued", None), "blocked": ("queued", None)}
_NAMED = re.compile(r"""^name:[ \t]*(?:"((?:[^"\\\r\n]|\\.)*)"|'((?:[^'\r\n]|'')*)'|([^\s"'#|>&*!%@`{\[][^\r\n]*?))(?:[ \t]+#.*|[ \t]*)\r?$""", re.M)
_CHANGE = ("push", "pull_request", "pull_request_target")         # what starts a run for a change
_ODD = re.compile(r"""^(?:["']?name["']?[ \t]*:|[{&!?])""", re.M)       # a name after all, or a file whose first keys can't be told by their lines
# GitHub's word for a run's state -> the forge's own. `pending` and `waiting` are GitHub's alone: held back by a concurrency group or an environment.
_ASKED = {"success": ("success",), "failure": ("failure",), "cancelled": ("cancelled",), "skipped": ("skipped",), "queued": ("waiting", "blocked"),
          "in_progress": ("running",), "completed": ("success", "failure", "cancelled", "skipped"), "pending": (), "waiting": (), "timed_out": (), "startup_failure": ()}
_CREATED = re.compile(r"(?:>=(\d{4}-\d\d-\d\d)|>=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)|(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\.\.(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ))")
LOG_MOST = 4 * 1024 * 1024
UNREAD = "The forge could not read this workflow file, so none of its jobs ran: it is not valid for Forgejo Actions."
_STATE = {"success": "success", "pending": "pending", "failure": "failure", "error": "error", "warning": "failure"}


def _moment(value):
    """As `_utc`; None for a time not reached yet, which it writes as 1970."""
    return None if str(value).startswith("1970-") else _utc(value)


def _name_of(text: str) -> str:
    """A workflow file's `name:`, in one of the usual ways to write one; '' when it has none. A ValueError for any other way:
    its checks would seem to be nobody's, one that failed or was skipped too."""
    found = _NAMED.search(text)
    if not found:
        if _ODD.search(text):
            raise ValueError("a workflow's name written in a way that isn't read")
        return ""
    if re.match(r"\n(?:[ \t]*\r?\n)*[ \t]+[^\s#]", text[found.end():]):
        raise ValueError("a workflow's name over several lines")
    double, single, plain = found.groups()
    if double is not None:
        return json.loads(f'"{double}"')
    return single.replace("''", "'") if single is not None else plain


class ForgeChecks(ForgeTickets):
    def __init__(self, *args, logs=None, **more):
        """`logs(owner, repo, task, most)`: the end of a job's log, by its task's number, as agentlib/forgelogs.py `answer` gives it."""
        super().__init__(*args, **more)
        self._logs = logs
        self._red: dict = {}                    # (repository, a check's number) -> a failed check this client gave out
        self._folders: dict = {}                # (repository, commit) -> where its workflows are
        self._files: dict = {}                  # (repository, commit) -> `_folder`'s answer
        self._titles: dict = {}                 # a workflow file's `name:`, by its content and by its commit

    # ------------------------------------------------------------ a commit's

    def _statuses(self, owner: str, repo: str, ref: str) -> list[dict]:
        """Every status of a commit, oldest first."""
        path = f"{self._home(owner, repo)}/commits/{self._sha(owner, repo, ref)}/statuses"
        rows = self._list(path, "id", sort="oldest")
        for row in rows:
            if type(row.get("id")) is not int or not isinstance(row.get("context"), str) or row.get("status") not in _STATE or not _utc(row.get("created_at")):
                raise ForgeError(0, path, "a status out of shape")
        return sorted(rows, key=lambda row: row["id"])

    def _job(self, repo: str, row: dict):
        """(its run's number, its place there) of a status a workflow's job made, or None."""
        link = str(row.get("target_url") or "")
        found = _LINK.fullmatch(link[len(f"/{self.org}/{repo}"):]) if link.lower().startswith(f"/{self.org}/{repo}/".lower()) else None
        return (int(found.group(1)), int(found.group(2))) if found and row.get("creator") is None else None

    def check_runs(self, owner: str, repo: str, sha: str) -> list[dict]:
        latest, began = {}, {}
        rows = [(row, job) for row in self._statuses(owner, repo, sha) for job in [self._job(repo, row)] if job is not None]
        # The newest run of a workflow has the word, not the newest status: one may be written about an older run at any time.
        for row, job, word in sorted(self._borne_out(owner, repo, sha, rows), key=lambda found: (found[1][0], found[0]["id"])):
            latest[row["context"]] = (row, job, word)
            if row["description"] == "Has started running":
                began[row["context"]] = row
        out = []
        for name, (row, (number, place), word) in latest.items():
            status, conclusion = _RUN["failure" if word == UNREAD else word]
            at = _utc(row["created_at"])
            out.append({"id": -(number * 10_000 + place), "name": name, "status": status, "conclusion": conclusion, "completed_at": at if status == "completed" else None,
                        "started_at": _utc(began[name]["created_at"]) if name in began else None if status == "queued" else at, "html_url": row["target_url"], "details_url": row["target_url"],
                        "app": {"slug": "github-actions"}, "check_suite": {"id": number}, "output": {"title": UNREAD if word == UNREAD else row["description"], "summary": None, "text": None}})
        self._red.update({(repo, check["id"]): check for check in out if check["conclusion"] == "failure"})
        return out

    def _borne_out(self, owner: str, repo: str, sha: str, rows: list) -> list:
        """[(status, its job, how that job is)] of the statuses that say a job made them and that a run of this commit bears out.
        How a job is comes from the run and its tasks, never from the status: a run is a success with skipped jobs in it, too."""
        if not rows:
            return []
        path = f"{self._home(owner, repo)}/actions/runs"
        sha = self._sha(owner, repo, sha)
        runs = {row.get("index_in_repo"): row for page, _last in self._newest(path, head_sha=sha) for row in page if row.get("commit_sha") == sha}
        numbers = {number for _row, (number, _place) in rows} & set(runs)
        if not numbers:
            return []
        for number in numbers:
            if runs[number].get("status") not in _RUN or not _moment(runs[number].get("created")):
                raise ForgeError(0, path, "a run out of shape")
        # The tasks of runs made about the same time are read together; between two far apart lies all that ran meanwhile.
        tasks, near = {}, []
        for number in [*sorted(numbers, key=lambda n: _moment(runs[n]["created"])), None]:
            began = number is not None and _moment(runs[number]["created"])
            if near and (number is None or all(end and forgeread._time(began) - forgeread._time(end) > timedelta(hours=1) for _n, _began, end in near)):
                ends = [end for _n, _began, end in near]
                tasks.update(self._tasks(owner, repo, {n for n, _began, _end in near}, near[0][1], max(ends) if all(ends) else ""))
                near = []
            if number is not None:
                near.append((number, began, _moment(runs[number].get("updated")) if _RUN[runs[number]["status"]][0] == "completed" else None))
        real, places = [], {}
        for row, (number, place) in rows:
            run, name = runs.get(number), str(row["context"])
            event = name[name.rfind(" (") + 2:-1]
            if run is None or event not in (run.get("event"), run.get("trigger_event")):
                continue
            title = f"{self._title(owner, repo, sha, str(run.get('workflow_id')))} / ".lstrip()
            if name.startswith(title):
                job = name[len(title):-len(f" ({event})")]
                places.setdefault((number, job), set()).add(place)
                real.append((row, (number, place), job))
        known = {number for _row, (number, _place), _job in real}
        unread = [(row, job, UNREAD) for row, job in rows for run in [runs.get(job[0])]
                  if job[0] in numbers - known and run["status"] == "failure" and not tasks[job[0]] and str(row["context"]).startswith(f"{run.get('workflow_id')} / ")]
        if numbers - known - {number for _row, (number, _place), _word in unread}:
            # Every run has its own jobs' statuses. With none of them known by its name the name is read wrong, and leaving them out would hide what failed.
            raise ForgeError(0, path, "the jobs of a run that can't be told by their workflow's name")
        out = unread
        for row, (number, place), job in real:
            state = runs[number]["status"]
            over = _RUN[state][0] == "completed"
            ended = [task["status"] for task in tasks[number] if task["name"] == job]
            if len(places[(number, job)]) > 1 and ended:
                # Several jobs of one name, and a task doesn't say of which it is: passed only when every one was, as the merge lane has it.
                word = next((w for w in ended if w != "success"), "success" if len(ended) >= len(places[(number, job)]) else "skipped" if over else "waiting")
            else:
                word = ended[-1] if ended else ""
            if not word:
                # It ran nothing: it waits, or was skipped for the job before it. In a run that failed only its own words tell that, and the run is red anyway.
                word = {"Has been skipped": "skipped", "Has been cancelled": "cancelled"}.get(
                    row["description"], "waiting" if not over else "skipped" if state in ("success", "skipped") and row["status"] == "success" else "failure")
            elif not over and row["status"] == "pending" and _RUN[word][0] == "completed":
                word = "waiting"                # to run once more
            out.append((row, (number, place), word))
        return out

    def _title(self, owner: str, repo: str, sha: str, file: str) -> str:
        """The `name:` of a workflow at that commit; '' when its file gives none, as its checks' names then begin with none."""
        folder = self._workflows(owner, repo, sha)[0]
        if (repo, sha, file) not in self._titles:
            blob = self._workflows(owner, repo, sha)[1].get(f"{folder}/{file}")
            if blob is None:
                return "\0"                 # no such file there: no name begins with this
            if (repo, blob) not in self._titles:
                text = self.file_text(owner, repo, f"{folder}/{file}", sha)[0] or ""
                try:
                    self._titles[(repo, blob)] = _name_of(text)
                except ValueError as error:
                    raise ForgeError(0, f"{repo} {folder}/{file}", str(error)) from None
            self._titles[(repo, sha, file)] = self._titles[(repo, blob)]
        return self._titles[(repo, sha, file)]

    def _workflows(self, owner: str, repo: str, sha: str) -> tuple:
        """(the folder of its workflows, {file: its content's name in git}) of a commit, asked once: neither can change."""
        if (repo, sha) not in self._files:
            self._files[(repo, sha)] = self._folder(owner, repo, sha)
        return self._files[(repo, sha)]

    def job_log_tail(self, owner: str, repo: str, job_id: int, tail_bytes: int) -> str:
        """Of a job by its task's number (`run_jobs`), or of a failed check this client gave, by the check's."""
        self._home(owner, repo)
        if type(job_id) is int and (repo, job_id) in self._red:
            check = self._red[(repo, job_id)]
            if check["output"]["title"] == UNREAD:
                return UNREAD
            # The status names the job last, before the event; of two jobs of one name, the newest that failed.
            number, name = check["check_suite"]["id"], check["name"].rsplit(" (", 1)[0]
            begun = forgeread._time(check["started_at"]) - timedelta(minutes=5)
            own = [t for t in self._tasks(owner, repo, {number}, begun.strftime("%Y-%m-%dT%H:%M:%SZ"))[number] if t["status"] == "failure" and name.endswith(f"/ {t['name']}")]
            job_id = max(own, key=lambda t: (len(t["name"]), t["id"]))["id"] if own else 0
        return self._log(repo, job_id, tail_bytes)["text"]

    def _log(self, repo: str, task, most: int) -> dict:
        if self._logs is None or type(task) is not int or task < 1:
            raise ForgeError(0, f"{repo} job {task}", "its log can't be read")
        found = self._logs(self.org, repo, task, most)
        if found.get("state") != "log":
            raise ForgeError(409, f"{repo} job {task}", f"its log can't be read: {found.get('state')}")
        return found

    def job_said(self, owner: str, repo: str, job_id: int) -> dict:
        """What a finished job (`run_jobs`) said of itself, from its log: the
        `step` that failed, and its errors and titled notices as GitHub's
        annotations, and the log's `text`. A log cut short, without its end, or not one of the runner's,
        is an error: a line that isn't in it could be in the part that is missing.
        The runner (13.3.0) writes only the first step's name into the log. With that one alone, which step failed
        isn't known, and `step` is ''."""
        self._home(owner, repo)
        found = self._log(repo, job_id, LOG_MOST)
        said = forgejoblog.read(found["text"], found["cut"])
        if not said.known or not said.outcome:
            raise ForgeError(0, f"{repo} job {job_id}", "its log is not whole")
        return {"step": said.failed_step if len(said.steps) > 1 else "", "text": found["text"], "notes": [{"annotation_level": "failure", "message": message, "title": ""} for message in said.errors]
                + [{"annotation_level": "notice", "message": message, "title": title} for title, message in said.notices.items()]}

    def _said_by_others(self, owner: str, repo: str, sha: str) -> list[dict]:
        return [{"id": row["id"], "context": row["context"], "state": _STATE[row["status"]], "description": row.get("description"), "target_url": row.get("target_url") or None,
                 "created_at": _utc(row["created_at"]), "updated_at": _utc(row.get("updated_at")), "creator": self._person(row.get("creator")),
                 "by_engine": row["creator"].get("login") == runtime.FORGE_ENGINE}         # the account broker's word (shipping.py `lab_wrote`): no job and no person signs in as it
                for row in self._statuses(owner, repo, sha) if row.get("creator") is not None]

    def statuses(self, owner: str, repo: str, sha: str) -> list[dict]:
        """The latest status per context."""
        return list({row["context"]: row for row in self._said_by_others(owner, repo, sha)}.values())

    def commit_statuses(self, owner: str, repo: str, sha: str) -> list[dict]:
        """The newest 100, newest first, each with who set it."""
        return self._said_by_others(owner, repo, sha)[::-1][:100]

    def required_checks(self, owner: str, repo: str, branch: str) -> set[str]:
        """The names of the checks `branch` requires. A pattern names none, and leaving it out would say that nothing is required by it."""
        path = f"{self._home(owner, repo)}/branches/{_q(branch)}"
        found = self._object(path)
        names = found.get("status_check_contexts")
        if found.get("name") != branch or type(found.get("enable_status_check")) is not bool:
            raise ForgeError(0, path, "another branch than the one asked for, or not in full")
        if not found["enable_status_check"]:
            return set()
        if not isinstance(names, list):
            raise ForgeError(0, path, "it requires checks and doesn't say which")
        if not all(isinstance(name, str) and name and not re.search(r"[*?\[\]{}\\!]", name) for name in names):
            raise ForgeError(0, path, "it requires checks by a pattern, which names none of them")
        return set(names)

    def skipped_required(self, owner: str, repo: str, branch: str, checks: list[dict]) -> list[str]:
        """The names of those of `checks` that ran nothing though `branch` requires them. The lab's merge lane lands nothing on such a one,
        and GitHub does. The lane runs a workflow by another event than a pull request may, so where the required name itself has not
        reported, the same job by a push or a pull request stands for it; one started by hand or by the clock doesn't."""
        if not any(c["conclusion"] == "skipped" for c in checks):
            return []
        out = set()
        for name in self.required_checks(owner, repo, branch):
            job = re.sub(r" \([a-z_]+\)$", "", name)
            its = [c for c in checks if c["name"] == name] or [c for c in checks if c["name"] in [f"{job} ({event})" for event in _CHANGE]]
            if not any(c["conclusion"] == "success" for c in its):
                out.update(c["name"] for c in its if c["conclusion"] == "skipped")
        return sorted(out)

    # ------------------------------------------------------------ workflows and their runs

    def _folder(self, owner: str, repo: str, ref: str) -> tuple:
        """(the folder its workflows are in at `ref`, {each file: its content's name in git}), or (None, {})."""
        sha = self._sha(owner, repo, ref)
        for folder in FOLDERS:
            path = f"{self._home(owner, repo)}/contents/{folder}"
            try:
                found, _ = self._get(path, ref=sha)
            except ForgeError as error:
                if error.status != 404:
                    raise
                continue
            if not isinstance(found, list) or not all(isinstance(e, dict) and isinstance(e.get("path"), str) for e in found):
                raise ForgeError(0, path, "not a directory")
            return folder, {e["path"]: e.get("sha") for e in found if e.get("type") == "file"}
        return None, {}

    def workflow_paths(self, owner: str, repo: str, ref: str) -> list[str]:
        return list(self._folder(owner, repo, ref)[1])

    def _run(self, owner: str, repo: str, found: dict, path: str, many: bool = False) -> dict:
        state = _RUN.get(found.get("status"))
        sha, file, ref = found.get("commit_sha"), found.get("workflow_id"), found.get("prettyref")
        if (state is None or type(found.get("id")) is not int or type(found.get("index_in_repo")) is not int or not re.fullmatch(r"[0-9a-f]{40}", str(sha))
                or not isinstance(file, str) or not file or not isinstance(ref, str) or not _moment(found.get("created"))):
            raise ForgeError(0, path, "a run out of shape")
        if found.get("need_approval") and state[0] != "completed":
            state = ("completed", "action_required")
        pulls = []
        if re.fullmatch(r"#[1-9][0-9]*", ref):
            # Of a pull request: it says that one's number, GitHub the branch it is of.
            pulls = [p for p in self._all_pulls(owner, repo) if p["number"] == int(ref[1:])]
            ref = pulls[0]["head"]["ref"] if pulls else None
        who, link = self._person(found.get("trigger_user")), found.get("html_url")
        at = "HEAD" if many else sha                    # its own commit's: the default branch's of today may be another
        if (repo, at) not in self._folders:
            self._folders[(repo, at)] = self._folder(owner, repo, at)[0] or FOLDERS[-1]
        return {"id": found["id"], "name": file, "path": f"{self._folders[(repo, at)]}/{file}", "workflow_id": file, "run_number": found["index_in_repo"],
                "display_title": str(found.get("title") or ""), "event": found.get("trigger_event") or found.get("event"), "status": state[0], "conclusion": state[1],
                "head_repository": {"full_name": f"{owner}/{repo}"} if found.get("is_fork_pull_request") is False else None,        # (it doesn't say which fork)
                "head_sha": sha, "head_branch": ref, "pull_requests": [{"number": p["number"]} for p in pulls], "actor": who, "triggering_actor": who,
                "created_at": _moment(found["created"]), "run_started_at": _moment(found.get("started")) or _moment(found["created"]), "updated_at": _moment(found.get("updated")),
                "html_url": link, "check_suite_id": found["index_in_repo"]}

    def _runs(self, owner: str, repo: str, most: int, /, since: str | None = None, home: str | None = None, **params) -> tuple:
        """(the newest runs, at most `most` and none made before `since`; whether that is every one). A run made
        while the pages are read moves the rest down, so one is seen twice and none is missed."""
        path = f"{home or self._home(owner, repo)}/actions/runs"
        out: dict = {}
        for rows, last in self._newest(path, **params):
            for run in (self._run(owner, repo, row, path, many="head_sha" not in params) for row in rows):
                if since and run["created_at"] < since:
                    return list(out.values()), True
                out.setdefault(run["id"], run)
                if len(out) > most:
                    return list(out.values())[:most], False
            if last:
                return list(out.values()), True
        return list(out.values()), False

    def _newest(self, path: str, **params):
        """The pages of a list of runs or tasks, newest first, each with whether it is the last. The forge says how many
        there are: a page that ends before is not the end of them."""
        seen: set = set()
        for page in range(1, MOST_PAGES + 1):
            found = self._object(path, limit=PAGE, page=page, **params)
            rows, total = found.get("workflow_runs"), found.get("total_count")
            if type(total) is int and total == 0 and rows is None:
                rows = []
            if not isinstance(rows, list) or type(total) is not int or not all(isinstance(row, dict) and type(row.get("id")) is int for row in rows):
                raise ForgeError(0, path, "a list out of shape")
            seen.update(row["id"] for row in rows)
            last = len(seen) >= total
            if len(rows) < PAGE and not last:
                raise ForgeError(0, path, f"the list ended at {len(seen)} of {total}")
            yield rows, last
            if last:
                return

    def runs_for_sha(self, owner: str, repo: str, sha: str) -> list[dict]:
        return self._runs(owner, repo, 100, head_sha=self._sha(owner, repo, sha))[0]

    def branch_checks(self, owner: str, repo: str, sha: str, branch: str) -> tuple:
        """(checks, statuses, runs) of the head of a pull request that came from the working copy by a builder's hand.
        The forge holds such a pull request's own runs until someone approves them, so they say nothing: what counts is
        the runs of its push to `branch`, in the working copy: another branch at the same commit has its own. Without one,
        or with a list that isn't whole, there are no checks yet, whatever the rest says. A run's state is the forge's own word; a status any job can set, so none is taken from there."""
        if not branch:
            return [], [], []
        sha = self._sha(owner, repo, sha)
        try:
            pushed, whole = self._runs(owner, repo, 100, home=self._work(owner, repo), head_sha=sha, event="push", ref=f"refs/heads/{branch}")
        except ForgeError as error:
            if error.status != 404:
                raise
            return [], [], []               # the working copy runs nothing: the forge has no list of runs where Actions is off
        if not whole or not pushed or not all((run["head_sha"], run["event"], run["head_branch"]) == (sha, "push", branch) for run in pushed):
            return [], [], []
        runs, whole = self._runs(owner, repo, 100, head_sha=sha)
        if not whole:
            return [], [], []
        # By their runs alone: each says itself how all of its jobs ended.
        return [], self.statuses(owner, repo, sha), [run for run in runs if (run["event"], run["conclusion"]) != ("pull_request", "action_required")] + pushed

    def working_red(self, owner: str, repo: str, sha: str, branch: str) -> list[dict]:
        """The failed jobs, as failed checks, of the runs that the push of a pull request's head to `branch` started in the
        working copy, where the engine's change is tested before it is reviewed. Only a run that has FINISHED and FAILED
        counts, the newest of its workflow on that commit and branch, and in it each job whose newest try failed; its `id` is
        that try's task, whose log the broker reads in the working copy (POST /v1/forge/log). The run's and the task's state
        are the forge's own word, never a status, which any job can write. A failed run without one job is a workflow file the
        forge could not read (`UNREAD`). What could not be read, or not whole, is a check that has not finished: not known yet,
        never green. A run missing, waiting, running or cancelled gives nothing: never a hold, and no pass either (the lane's
        test of the candidate is the proof for landing)."""
        if not branch:
            return []
        try:
            sha = self._sha(owner, repo, sha)
            work = self._work(owner, repo)
            pushed, whole = self._runs(owner, repo, 100, home=work, head_sha=sha, event="push", ref=f"refs/heads/{branch}")
            if not whole:
                return self._not_known(branch, "more runs than are read")
            newest: dict = {}
            for run in pushed:
                if (run["head_sha"], run["event"], run["head_branch"]) == (sha, "push", branch) and (run["workflow_id"] not in newest or run["id"] > newest[run["workflow_id"]]["id"]):
                    newest[run["workflow_id"]] = run
            red = {run["run_number"]: run for run in newest.values() if (run["status"], run["conclusion"]) == ("completed", "failure")}
            if not red:
                return []
            since = min(run["created_at"] for run in red.values())
            tasks = self._tasks(owner, repo, set(red), since, home=work)
        except ForgeError as error:
            # 404: the working copy runs nothing; the forge has no list of runs where Actions is off (as in `branch_checks`).
            return [] if error.status == 404 else self._not_known(branch, str(error))
        out = []
        for number, run in sorted(red.items()):
            last: dict = {}
            for task in tasks.get(number) or []:
                last[task["name"]] = task       # oldest first: a job's newest try is its last
            if not last:
                out.append(self._unread_there(repo, run))
            elif all(task["status"] != "failure" for task in last.values()):
                out += self._not_known(branch, f"run {number} failed, and none of its jobs says so")
            for name, task in sorted(last.items()):
                if task["status"] != "failure":
                    continue
                out.append({"id": task["id"], "name": f"{run['name']} / {name} (push)", "status": "completed", "conclusion": "failure",
                            "started_at": _moment(task.get("run_started_at")), "completed_at": _utc(task.get("updated_at")), "html_url": run["html_url"],
                            "details_url": run["html_url"], "app": {"slug": "github-actions"}, "check_suite": {"id": None},
                            "output": {"title": f"failed in the working copy, on the push to {branch}", "summary": None, "text": None}})
        return out

    @staticmethod
    def _not_known(branch: str, why: str) -> list[dict]:
        """The working copy's checks of a push as one that has not finished, with why."""
        print(f"::warning::the checks of the push to {branch} in the working copy are not known yet: {why}", flush=True)
        return [{"id": 0, "name": "the push's checks in the working copy, not read yet", "status": "queued", "conclusion": None, "started_at": None, "completed_at": None,
                 "html_url": None, "details_url": None, "app": {"slug": "github-actions"}, "check_suite": {"id": None}, "output": {"title": why, "summary": None, "text": None}}]

    def _unread_there(self, repo: str, run: dict) -> dict:
        """The failed check of a run in the working copy that has no job. Its number is no task's and none of a status here."""
        check = {"id": -(10 ** 15 + run["id"]), "name": f"{run['name']} (push)", "status": "completed", "conclusion": "failure", "started_at": run["created_at"],
                 "completed_at": run["updated_at"], "html_url": run["html_url"], "details_url": run["html_url"], "app": {"slug": "github-actions"},
                 "check_suite": {"id": None}, "output": {"title": UNREAD, "summary": None, "text": None}}
        self._red[(repo, check["id"])] = check
        return check

    def workflow_runs(self, owner: str, repo: str, workflow: str | None = None, created: str | None = None) -> list[dict]:
        if created is not None and not re.fullmatch(r">=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created):
            raise ForgeError(0, f"{repo} runs", f"a time it can't be asked by: {created}")
        return self._runs(owner, repo, 100, since=created and created[2:], workflow_id=workflow)[0]

    def unfinished_runs(self, owner: str, repo: str, workflow: str) -> list[dict]:
        """Every run of one workflow file that has not finished, as GitHub's client: one that began between two of the lists may come twice."""
        out = []
        for status in ("waiting", "blocked", "running"):
            rows, whole = self._runs(owner, repo, 300, workflow_id=workflow, status=status)
            if not whole:
                raise ForgeError(0, f"{repo} runs", f"more unfinished runs of {workflow} than are read")
            out += rows
        return out

    def workflow_runs_since(self, owner: str, repo: str, workflow: str, since: str, max_pages: int = 10) -> tuple[list[dict], bool]:
        return self._runs(owner, repo, max_pages * 100, since=_utc(since), workflow_id=workflow)

    def runs_list(self, owner: str, repo: str, *, workflow=None, max_pages: int = 1, per_page: int = 100, created: str | None = None, status: str | None = None,
                  event: str | None = None, branch: str | None = None) -> tuple[list[dict], bool]:
        """As GitHub's client: (the newest runs that are all of this, whether that is every one)."""
        most, path = max_pages * int(per_page), f"{repo} runs"
        if workflow is not None and not isinstance(workflow, str):
            raise ForgeError(0, path, f"{workflow} is a workflow's number on GitHub: the forge knows it by its file")
        if status is not None and status not in _ASKED:
            raise ForgeError(0, path, f"a state it can't be asked by: {status}")
        span = _CREATED.fullmatch(created) if created is not None else None
        if created is not None and span is None:
            raise ForgeError(0, path, f"a time it can't be asked by: {created}")
        since, until = (span.group(2) or span.group(3) or f"{span.group(1)}T00:00:00Z", span.group(4)) if span else (None, None)
        query = {name: value for name, value in (("workflow_id", workflow), ("event", event), ("ref", f"refs/heads/{branch}" if branch else None)) if value is not None}
        out, every = {}, True
        for state in (None,) if status is None else _ASKED[status]:
            found, whole = self._runs(owner, repo, most, since=since, **query, **({"status": state} if state else {}))
            out.update({run["id"]: run for run in found if until is None or run["created_at"] <= until})
            every = every and whole
        rows = sorted(out.values(), key=lambda run: -run["id"])
        return rows[:most], every and len(rows) <= most

    def jobs_list(self, owner: str, repo: str, run_id: int, *, max_pages: int = 2, filter: str = "latest") -> list[dict]:
        """`run_jobs`, which gives each job as it last ran: the forge's earlier times of one are not told apart from it."""
        if filter != "latest":
            raise ForgeError(0, f"{repo} run {run_id}", "every attempt of its jobs can't be told")
        return self.run_jobs(owner, repo, run_id)

    def branch_runs(self, owner: str, repo: str, branch: str) -> list[dict]:
        """As GitHub's client: the newest 30 on the branch, then each workflow's newest failed push or scheduled run, where none of it was among them."""
        ref = f"refs/heads/{branch}"
        runs = self._runs(owner, repo, 30, ref=ref)[0]
        seen = {r["workflow_id"] for r in runs if r["status"] == "completed" and r["event"] in ("push", "schedule")}
        for event in ("push", "schedule"):
            for failed in self._runs(owner, repo, 30, ref=ref, event=event, status="failure")[0]:
                if failed["workflow_id"] in seen:
                    continue
                seen.add(failed["workflow_id"])
                newest = next((r for r in self._runs(owner, repo, 30, ref=ref, event=event, workflow_id=failed["workflow_id"])[0] if r["status"] == "completed"), None)
                if newest and newest["conclusion"] == "failure":
                    runs.append(newest)
        return runs

    def _tasks(self, owner: str, repo: str, numbers: set, since: str, until: str = "", home: str | None = None) -> dict:
        """{a run's number: what its jobs did, each time one ran since `since`, oldest first}. The list is the whole repository's,
        newest first, and can't be asked for a run; with `until`, when the last of them was over, the page to begin at is looked for.
        `home`: another repository's list (the working copy's), as `_runs`."""
        path = f"{home or self._home(owner, repo)}/actions/tasks"

        def read(page: int) -> tuple:
            found = self._object(path, limit=PAGE, page=page)
            rows, total = found.get("workflow_runs"), found.get("total_count")
            rows = [] if rows is None and total == 0 else rows
            if (not isinstance(rows, list) or type(total) is not int or not all(isinstance(r, dict) and type(r.get("id")) is int and _utc(r.get("created_at"))
                                                                                and r.get("status") in _RUN and isinstance(r.get("name"), str) for r in rows)):
                raise ForgeError(0, path, "a list out of shape")
            last = -(-total // PAGE) <= page
            if len(rows) < PAGE and not last:
                raise ForgeError(0, path, f"page {page} ended at {len(rows)} of {total}")
            return rows, last, total

        first = read(1)
        low, high = 1, max(1, -(-first[2] // PAGE)) if until else 1
        while low < high:
            middle = (low + high) // 2
            rows = (first if middle == 1 else read(middle))[0]
            low, high = (low, middle) if not rows or _utc(rows[-1]["created_at"]) <= until else (middle + 1, high)
        out: dict = {}
        # A job begun meanwhile moves the rest down: one is seen twice then, and none is missed.
        for page in range(low, low + MOST_PAGES):
            rows, last, _total = first if page == 1 else read(page)
            out.update({r["id"]: r for r in rows if r.get("run_number") in numbers})
            if last or _utc(rows[-1]["created_at"]) < since:
                return {number: [out[task] for task in sorted(out) if out[task]["run_number"] == number] for number in numbers}
        raise ForgeError(0, path, f"more than {MOST_PAGES} pages")

    def _one(self, owner: str, repo: str, run_id: int) -> tuple:
        path = f"{self._home(owner, repo)}/actions/runs/{int(run_id)}"
        run = self._run(owner, repo, self._object(path), path)
        if run["id"] != int(run_id):
            raise ForgeError(0, path, "another run than the one asked for")
        tasks: dict = {}
        for task in self._tasks(owner, repo, {run["run_number"]}, run["created_at"])[run["run_number"]]:
            tasks.setdefault(task["name"], []).append(task)
        # Its jobs' statuses, which say each one's place in the run: two of one name are two jobs, not one run twice.
        own = [(row, job) for row in self._statuses(owner, repo, run["head_sha"]) for job in [self._job(repo, row)] if job and job[0] == run["run_number"]]
        places: dict = {}
        for name in tasks:
            places[name] = max(1, len({job[1] for row, job in own if row["context"].rsplit(" (", 1)[0].endswith(f"/ {name}")}))
        attempts = {name: -(-len(rows) // places[name]) for name, rows in tasks.items()}
        return dict(run, run_attempt=max(attempts.values(), default=1)), tasks, places, attempts

    def workflow_run(self, owner: str, repo: str, run_id: int) -> dict:
        return self._one(owner, repo, run_id)[0]

    def run_jobs(self, owner: str, repo: str, run_id: int) -> list[dict]:
        """Its jobs, each as it is now: as it last ran, or waiting for a runner, the first time or again. The forge tells no
        steps. A run started by hand has no statuses, so there two jobs of one name read as one that ran twice."""
        run, tasks, places, attempts = self._one(owner, repo, run_id)
        out: list = []
        for name, rows in tasks.items():
            for task in rows[-places[name]:]:
                status, conclusion = _RUN[task["status"]]
                out.append({"id": task["id"], "name": name, "status": status, "conclusion": conclusion, "started_at": _moment(task.get("run_started_at")),
                            "completed_at": _utc(task.get("updated_at")) if status == "completed" else None, "run_attempt": attempts[name]})
        for check in self.check_runs(owner, repo, run["head_sha"]):
            if check["check_suite"]["id"] != run["run_number"]:
                continue
            said = check["name"].rsplit(" (", 1)[0]
            known = max((name for name in tasks if said.endswith(f"/ {name}")), key=len, default=None)
            if known is not None and (check["status"] == "completed" or any(job["status"] != "completed" for job in out if job["name"] == known)):
                continue
            # No runner has taken it: not at all, or not again.
            out = [job for job in out if job["name"] != known]
            out.append({**{key: check[key] for key in ("id", "status", "conclusion", "started_at", "completed_at")}, "name": known or said.split("/ ", 1)[-1],
                        "run_attempt": attempts[known] + 1 if known else 1})
        return [dict(job, run_id=run["id"], head_sha=run["head_sha"], html_url=run["html_url"], runner_name=None, steps=[]) for job in out]
