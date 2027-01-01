"""This repository's client for a work run's steps (work.py): the workflow's
own token, and for its reads the App's read-only token when the first is out
of its allowance.

The workflow's own token (`github.token`, CONTROL_TOKEN) has 5,000 calls an
hour for this repository, shared by every job of every workflow here. On
3 Dec 2026 it ran out every hour at about :10 to :25 (the reset at :35):
the work runs' start checks and prepare steps failed on 403s ("work failed:
control#1300: 403"), and publish waited for the reset. The App has its own
budget. As scripts/plan_kept.py does for the tick, a read the workflow's
token is refused for its rate limit (RateLimited, or a 403 or 429 that says
so) is asked again with CONTROL_READ_TOKEN: an App token minted in the same
job for this repository alone, read only (metadata, contents, issues and
actions: read). From then on, the step's reads go to the App's token; the
workflow's token is not asked again for a read before its reset.

Reads only, by name (READS; `request` only for GET and HEAD). Every write
stays on the workflow's own token, with the wait the step had
(GitHub.default_limit_wait), and never falls back:

  * a ledger line (the Runs, Reviews, Accounts and other ledgers, the review
    verdict among them): every reader takes a line only from
    github-actions[bot] (ACTIONS_BOT) and holds it to the run check
    (starts.run_checks_out). A line the App wrote would not count; and
    taking the App's lines would let any job that holds an App token with
    `issues: write` here write lines that count, which is the rule "only our
    own runs write ledger lines" given up;
  * starting a run (the next fix round, another account, the tick): the
    start check takes a dispatch only from github-actions[bot] or a person
    in `allowed_actors`, so a run the App started would be refused;
  * deleting this run's artifacts: no App token with `actions: write` here
    is minted in the job, and it is tidying.

The reads are the same answers from either token: who wrote a line, its
text and its time are GitHub's, and every check after the read is the same.

Without CONTROL_READ_TOKEN (a business with no App, a job that mints none, or
a workflow from before this) the client is the workflow's own, as before.
Two steps never get it, by their own rules (tests/test_workflows.py): the
start check, before which no token is minted and no secret is read, and the
review job's verdict, which holds no App token at all and whose one act that
matters, the verdict's ledger line, could not fall back anyway.

Standard library only.
"""

from __future__ import annotations

from . import runtime
from .github import GitHub, GitHubError, RateLimited, api as github_api

__all__ = ["READ_TOKEN", "FIRST", "READS", "rate_limited", "Fallback", "wrap", "from_env"]

# The App's read-only token for this repository, minted in the same job.
READ_TOKEN = "CONTROL_READ_TOKEN"
# `app`: a step's reads go to the App's token first, not only once the workflow's own
# is spent (2026-12-14: the workflow's own token, which the tick's dispatches need,
# hit 0 at 19:53Z; a work run's publish step read about 15 of its 23 calls with it).
FIRST = "CONTROL_READS_FIRST"
# The client's methods that only read. Anything else goes to the workflow's
# token alone.
READS = frozenset((
    "get", "paginate", "text", "repo", "issue", "issues", "comments", "comments_many", "repo_comments", "issue_events", "issue_edits", "issue_trust",
    "issue_reads", "who_wrote_many", "labelled_issues_graphql", "labelled_issue_numbers_graphql", "closed_issues", "closed_issues_many", "closed_items",
    "workflow_run", "workflow_runs", "workflow_runs_since", "run_jobs", "run_artifact", "run_artifacts", "artifact_zip", "job_log_tail",
    "branch_runs", "runs_for_sha", "file_text", "file_bytes", "tree_paths", "branch_sha", "commit", "repo_labels", "open_milestones",
    "rate_allowance", "path_changed_since", "workflow_paths", "closing_pulls",
    # 2026-12-14: reads that went to the workflow's own token by being left out of this list: the
    # state issues' list every ledger write finds its issue by (runtime.state_issues; "issues" 6 to
    # 11 of a publish step's ~22 calls), and a run read again past the kept copy.
    "state_list", "refresh_workflow_run",
))
READ_METHODS = ("GET", "HEAD")


def rate_limited(error: GitHubError) -> bool:
    """Refused for the token's rate limit: the client's own word for it
    (RateLimited, from GitHub's headers), or a 403 or 429 that says so."""
    return isinstance(error, RateLimited) or (error.status in (403, 429) and "rate limit" in str(error.message).lower())


class Fallback:
    """The workflow's own token for everything (`writer`, with the step's
    wait for a write); its reads first with the same token made never to wait
    (`reader`), then, once that is refused for its rate limit, with the App's
    (`app`). `said(text)` is told once, when it falls back."""

    def __init__(self, writer, reader, app, said=print, app_first: bool = False):
        object.__setattr__(self, "_writer", writer)
        object.__setattr__(self, "_reader", reader)
        object.__setattr__(self, "_app", app)
        object.__setattr__(self, "_said", said)
        object.__setattr__(self, "fell_back", False)
        # APP_FIRST: reads go to the App's token from the start, and to the workflow's own
        # only if the App's is refused for its limit (`app_spent`).
        object.__setattr__(self, "app_first", app_first)
        object.__setattr__(self, "app_spent", False)

    def _is_read(self, name: str, args, kwargs) -> bool:
        if name == "request":
            method = args[0] if args else kwargs.get("method", "")
            return str(method).upper() in READ_METHODS
        return name in READS

    def __getattr__(self, name):
        attr = getattr(self._writer, name)
        if not callable(attr) or (name not in READS and name != "request"):
            return attr

        def call(*args, **kwargs):
            if not self._is_read(name, args, kwargs):
                return attr(*args, **kwargs)
            if self.app_first and not self.app_spent:
                try:
                    return getattr(self._app, name)(*args, **kwargs)
                except GitHubError as error:
                    if not rate_limited(error):
                        raise
                    object.__setattr__(self, "app_spent", True)
                    self._said(f"The App's read-only token is out of its allowance ({error.status}); this step's reads of this repository go on "
                               "with the workflow's own token.")
                    return getattr(self._reader, name)(*args, **kwargs)
            if self.fell_back:
                return getattr(self._app, name)(*args, **kwargs)
            try:
                return getattr(self._reader, name)(*args, **kwargs)
            except GitHubError as error:
                if not rate_limited(error):
                    raise
                object.__setattr__(self, "fell_back", True)
                self._said(f"The workflow's own token is out of its allowance ({error.status}); this step's reads of this repository go on with "
                           "the App's read-only token. Its writes (ledger lines, starts) stay on the workflow's own token.")
                return getattr(self._app, name)(*args, **kwargs)
        return call


def wrap(writer, make=GitHub, variable: str = "CONTROL_TOKEN"):
    """`writer` (the workflow's own token's client) as `Fallback` when the
    job minted the App's read-only token for this repository (READ_TOKEN);
    else `writer` itself, as before. `make(token, api=...)` makes a client."""
    token, own = runtime.env(READ_TOKEN), runtime.env(variable)
    if not token or not own:
        return writer
    api = github_api()
    reader = make(own, api=api)
    # The same token, never waiting for its reset: a read refused for the
    # limit goes to the App's token at once.
    reader.limit_wait = 0.0
    return Fallback(writer, reader, make(token, api=api), app_first=runtime.env(FIRST) == "app")


def from_env(variable: str = "CONTROL_TOKEN"):
    """This repository's client from the environment (`wrap` of the
    workflow's own token's client)."""
    return wrap(runtime.github_from_env(variable), variable=variable)
