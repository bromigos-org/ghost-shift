"""What ghosts may and may not change in the control repository (docs/security.md,
"What ghosts never change"; decided 2026-12-01, widened the same night, and
widened again by the owner on 2026-12-02, the related change, with the measuring code
kept closed).

Two lists, matched without regard to case (a case-insensitive checkout must not
open a door):

  CONTROL_CLOSED   closed even for authoring: the work run's checks (work.py
                   `check_bundle`) refuse any change to one of these, and no
                   `agent-may-edit:` line opens it. Every workflow and the
                   repository's settings; the files that instruct agents
                   (`control_closed` asks sanitizer.steering_path); every file
                   that mints, reads, holds or passes on a credential; what
                   decides which files a run may touch and how paths are
                   matched (this file among them); the gate's own decision (the
                   verdict, the families, the review cap, the reviewer's job,
                   the passages an approval must name, the design judge);
                   the stricter path's own enforcement (here: `merge_refused`,
                   `stricter_path_refusal`, `gate_family_refusal`); and the
                   measuring code (the ledgers' line formats and readers, the
                   size check's ledger and measure, the retro's computation).
                   In `broker/`, everything but BROKER_OPEN.
  CONTROL_GATED    the stricter path: open for authoring, never merged by
                   itself. A run may change one only when its ticket names that
                   path in an `agent-may-edit:` line that counts
                   (agentlib/task.py); the change needs two reviews by models of
                   different families (`stricter_path_refusal`,
                   `gate_family_refusal`); its pull request carries GATED_LABEL,
                   on which the planner's merge and Act refuse (`merge_refused`),
                   so a person merges it; the retro counts these pull requests
                   apart.

In the control repository the engine merges a ghost's approved pull request
by itself only when its own changed files touch neither list, no workflow and
no file that instructs agents (`merge_refused`; the coordinator, 2026-12-02,
decision 20261203-055222).

tests/test_control_paths.py pins both lists, so widening either is a visible
change.

Standard library only.
"""

from __future__ import annotations

from . import sanitizer

__all__ = ["CONTROL_CLOSED", "CONTROL_GATED", "BROKER_OPEN", "GATED_LABEL", "SECOND_GATED", "SECOND_FAMILY", "PULL_FILES_MOST", "control_closed",
           "control_gated", "merge_guarded", "listed_paths", "merge_refused", "stricter_path_refusal", "gate_family_refusal"]

CONTROL_CLOSED = (
    ".github/**",                      # every workflow file, and the repository's own settings
    # The token code: what mints, holds and passes on the run's credentials.
    "scripts/agentlib/runtime.py",     # the job's own tokens and identity, read from the environment
    "scripts/agentlib/brokerclient.py",  # asks the broker for tickets and tokens
    "scripts/agentlib/github.py",      # holds a token and sends it with every call
    "scripts/agentlib/controlreads.py",  # which token a work run's reads of this repository fall back to, and that writes never do
    "scripts/account_token.py",        # exchanges a ticket for an account's token
    "scripts/account_ticket.py",       # asks the broker for a one-time ticket against the job's identity token
    "scripts/google_signin.py",        # a founder's Google sign-in: holds the refresh token on its way to the secret store
    # What decides which files a run may touch, and how paths are matched.
    "scripts/agentlib/controlpaths.py",  # these lists, their matching, and the stricter path's enforcement
    "scripts/agentlib/protected.py",   # which files are read-only to a run, and what opens one
    "scripts/agentlib/provenance.py",  # what a skill or knowledge file must say about where it came from (the related change)
    "scripts/agentlib/skillscan.py",   # what the shift doctor calls a suspicious block in a ghost-written skill (the related change)
    "scripts/agentlib/task.py",        # what a task opens, and whose `agent-may-edit:` lines count
    "scripts/agentlib/grants.py",      # which paths code may open for a run, and never which
    "scripts/agentlib/globs.py",       # how an opened path's pattern is matched
    "scripts/agentlib/sanitizer.py",   # which files instruct agents, and what text is hidden from a reader
    # The gate's own decision.
    "scripts/review.py",               # the reviewer's job: which models may review, the gate's and the second reviewer's verdicts
    "scripts/agentlib/verdict.py",     # what an answer must be to approve, and the model families
    "scripts/agentlib/reviewcap.py",   # how many reviews a ticket gets
    "scripts/agentlib/addressed.py",   # which passages an approval must name before it counts
    "scripts/agentlib/visionjudge.py",  # the design judge, whose verdict on the renders can turn an approval down
    "scripts/agentlib/testreview.py",  # the test reviewer, whose refusal holds a behaviour change's edited tests (the related change)
    # The measuring code: what the retro and the doctors count, and from what.
    "scripts/agentlib/markers.py",     # the ledgers' line formats and their readers
    "scripts/agentlib/contractsource.py",
    "scripts/agentlib/effectivescope.py", "scripts/agentlib/keptverdict.py", "scripts/agentlib/unstick.py", "scripts/agentlib/reviewguard.py",
    "scripts/agentlib/scopeanchor.py", "scripts/agentlib/scopereconcile.py", "scripts/agentlib/scopeplan.py",
    "scripts/agentlib/sizecheck.py",   # the size check's ledger and its measure
    "scripts/agentlib/retro.py",       # the retro's computation
    # The replay suite's judge (the related change): where ghosts cannot write it (self-improving agents fake their own scores).
    "scripts/agentlib/replaycases.py",  # the cases, what each should get and how a candidate is scored
    "scripts/agentlib/experiments.py",  # what keeps or drops a scout's experiment, and its ledger (the related change)
    "scripts/replay.py",               # the replay suite's command, which refuses a candidate that scores worse
    # The rules ghosts work under (the coordinator, 2026-12-03): never a ghost's own edit.
    "prompts/house-rules.md",          # the shared brief every new work and fix run loads (agentlib/prompts.py)
    # The broker: everything in it but BROKER_OPEN. By what each module does:
    "broker/broker.py",                # the service: tickets, tokens, grants and every port
    "broker/egress.py",                # the egress grant: GitHub credentials added on the way out
    "broker/state.py",                 # its kept state: tickets, grants and waiting lines
    "broker/admin.py",                 # a business's own tools: holds their secrets and calls them
    "broker/google_desk.py",           # Google: holds each account's refresh token, mints access tokens
    "broker/gcp.py",                   # each company's cloud identity: exchanges the lab's token for its service account's, acts on its project
    "broker/mail_desk.py",             # mail: reads the founders' mailboxes with Google's access tokens, for the lead alone
    "broker/linear.py",                # Linear: holds the app's credentials, mints its tokens
    "broker/webhook.py",               # checks the trackers' signed webhooks with their secrets
    "broker/notify.py",                # sends to the company's channels with their webhook addresses
    "broker/credentials.py",           # reads the credentials the broker holds and when they expire
    "broker/holds.py",                 # which Claude accounts are held at their limit: refuses their tokens, read from peer brokers
    "broker/connections.py",           # what each connection holds and how it is signed in
    "broker/bell.py",                  # the trackers' doorbell, with its secret
    "broker/relay.py",                 # the event bus: pulls from the relay with each company's key, rings the bell
    "broker/pubsub.py",                # the event bus's Pub/Sub pulls, as the company's cloud identity; the mailbox's watch
    "broker/directacts.py",            # the event bus's direct acts: rolls back, restarts, runs jobs as the company's cloud identity
    "broker/eventsetup.py",            # the event bus: keeps the alerting policies wired, as the company's cloud identity
    "broker/pagereads.py",             # reads a page's sources with the company's credentials
    "broker/documents_reporter.py",    # reads each Google account's Drive files and sends them to the store with the broker's writer key
    "broker/mail_ledger.py",           # writes the mail keeper's acts to the store with the broker's writer key, and runs the founders' Undo
    "broker/tickkeeper.py",            # starts the heartbeat with the events App's token (actions: write on the control repository)
    "broker/deskstarter.py",           # starts the desk workflow with the same token, for an owner's signed request
    "broker/secretpaths.py",           # which paths look like secrets and are never read
    "broker/consult.py",               # a writer's question to another mind, with the business's gateway key
    "broker/tracesread.py",            # a business's model usage from the trace store, with the store's key
    "broker/cache.py",                 # the sandbox caches' publish routes, with the cache bucket's writer key
    "broker/labpins.py",               # mints the lab's pin bot's tokens: its App's (contents and pull requests: write on the lab's repository) and the events App's reads
    "broker/actrules.py",              # an act's rules; a review's gateway key and a carried file's signed address
    "broker/Dockerfile", "broker/.dockerignore", "broker/requirements.txt",   # what goes into the broker's image
    "broker/**",                       # anything else in the broker, a new file included: closed unless on BROKER_OPEN
)

# Inside `broker/`, the only paths on the stricter path; everything else there is closed.
BROKER_OPEN = (
    "broker/acts.py",                  # what an act is and its budget's ledger, no credential
    "broker/callitems.py",             # a call's items, no credential
    "broker/desktickets.py",           # the desk's tickets, no credential
    "broker/eventtickets.py",          # the alerts' tickets, no credential
    "broker/*.example.json",           # the example settings files
    "broker/tests/**",                 # the broker's own tests
)

CONTROL_GATED = (
    "scripts/agentlib/config.py",      # what is in scope and what is excluded
    "scripts/agentlib/planner.py",     # the start rules and the merge rules
    "scripts/agentlib/starts.py", "scripts/agentlib/sizeplan.py",
    "scripts/agentlib/unstickplan.py",
    "scripts/work.py",                 # the run's checks
    "scripts/act.py",                  # what carries out a merge, a start, a label
    "policy.yml", "business.yml", "ghosts.yml", "projects.yml", "CODEOWNERS",
    "review-rules.yml",                # the rules the gate learned: each promotion or retirement is a reviewed change
    "scripts/agentlib/policy.py",      # what starts by itself and what asks
    "scripts/agentlib/publicguard.py",  # what may be published in a public repository
    # Chosen open on purpose (the coordinator, 2026-12-02): each does much more
    # than guarding or measuring, so it is on the stricter path, not closed.
    "scripts/agentlib/ghosttickets.py",  # ghosts' proposals and their ledger, which the retro also reads
    "scripts/agentlib/triage.py",      # who decides a proposal, and its ledger
    "scripts/schedule.py",             # the scheduled jobs, the retro's inputs among them
    "scripts/agentlib/preflight.py",   # what a start would be refused for, ahead of the bundle check
    *BROKER_OPEN,
)

# On a pull request that changes a CONTROL_GATED path: the planner never merges it.
GATED_LABEL = "agent-gated-path"
# The verify job's `second` output for a change to a CONTROL_GATED path: the
# second reviewer is required, and the gate must be of another family than it.
SECOND_GATED = "gated"
# The second reviewer's family: Claude, with no tools (review.py `claude_answer`).
SECOND_FAMILY = "claude"


def _match(entries, path: str) -> str:
    lowered = str(path or "").lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/")
    for entry in entries:
        pattern = entry.lower()
        if pattern.endswith("/**"):
            if lowered == pattern[:-3] or lowered.startswith(pattern[:-2]):
                return entry
        elif "/*." in pattern and pattern.count("*") == 1:
            # `folder/*.suffix`: a file directly in that folder, by its ending.
            folder, _, suffix = pattern.partition("/*")
            rest = lowered[len(folder) + 1:] if lowered.startswith(folder + "/") else ""
            if rest and "/" not in rest and rest.endswith(suffix) and len(rest) > len(suffix):
                return entry
        elif lowered == pattern:
            return entry
    return ""


def control_closed(path: str) -> str:
    """The CONTROL_CLOSED entry a repository-relative path falls under, or ''.
    A file that instructs agents (sanitizer.steering_path) is closed as
    `steering`; a broker path on BROKER_OPEN is not closed."""
    if sanitizer.steering_path(str(path or "")):
        return "steering"
    if _match(BROKER_OPEN, path):
        return ""
    return _match(CONTROL_CLOSED, path)


def control_gated(path: str) -> str:
    """The CONTROL_GATED entry a repository-relative path falls under, or ''
    (never one that is closed)."""
    if control_closed(path):
        return ""
    return _match(CONTROL_GATED, path)


# -- the stricter path's own enforcement (closed with these lists) -----------

# GitHub lists at most this many files of a pull request (`pulls/<n>/files`);
# a list that long may have been cut short.
PULL_FILES_MOST = 3000
WORKFLOWS = ".github/workflows/"


def merge_guarded(path) -> str:
    """Why a path a control-repository pull request changes keeps the engine
    from merging it, or '': as preflight.guarded and protected.kind decide,
    a workflow file, a file that instructs agents (sanitizer.steering_path),
    and the CONTROL_CLOSED and CONTROL_GATED lists. A name out of shape (not
    text, empty, too long, a control character, a backslash or a backtick)
    is refused too, and never shown: no list is matched against a name it
    cannot be read as."""
    if not isinstance(path, str) or not path.strip():
        return "a changed file with no name"
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in path) or "\\" in path or "`" in path or len(path) > 1024:
        return "a changed file whose name is out of shape"
    lowered = path.lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/")
    if lowered.startswith(WORKFLOWS) or lowered == WORKFLOWS.rstrip("/"):
        return f"`{path[:200]}` is a workflow"
    if sanitizer.steering_path(lowered):
        return f"`{path[:200]}` instructs agents"
    closed = control_closed(lowered)
    if closed:
        return f"`{path[:200]}` is closed (`{closed}`)"
    gated = control_gated(lowered)
    if gated:
        return f"`{path[:200]}` is on the stricter path (`{gated}`)"
    return ""


def listed_paths(entries, most: int = PULL_FILES_MOST) -> tuple[list | None, str]:
    """(every path in GitHub's list of a pull request's changed files, a
    rename's old name too; '') or (None, why): a list that is not one, a
    file out of shape, or a list `most` long, which GitHub may have cut
    short."""
    if not isinstance(entries, list):
        return None, "GitHub listed no files"
    if len(entries) >= most:
        return None, f"GitHub lists at most {most} files"
    paths = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str):
            return None, "a file out of shape"
        paths.append(entry["filename"])
        if entry.get("previous_filename") is not None:
            if not isinstance(entry["previous_filename"], str):
                return None, "a file out of shape"
            paths.append(entry["previous_filename"])
    return paths, ""


def merge_refused(repo: str, control_repo: str, *label_sets, files=None, unread: str = "") -> str:
    """Why the system must not merge this pull request by itself, or ''. The
    planner's merge rule and Act both ask (agentlib/planner.py, scripts/act.py).

    - Anywhere: a pull request labelled GATED_LABEL (on the issue or on the
      pull request) is a person's to merge.
    - In the control repository (the coordinator, 2026-12-02): a ghost's
      pull request merges by itself only when it touches no closed or gated
      path. `files` is the pull request's own changed paths as GitHub lists
      them, renames' old names included; touching is decided from them,
      never from labels alone. No list (`None`: it could not be read, or was
      cut short; `unread` says why), an empty one, or any path
      `merge_guarded` names: a person merges.
    - Elsewhere `files` is not read."""
    if any(GATED_LABEL in (labels or ()) for labels in label_sets):
        return "it changes a gated engine path: a person merges it"
    if str(repo or "").lower() != str(control_repo or "").lower():
        return ""
    if files is None or isinstance(files, (str, bytes)):
        why = f" ({unread})" if unread else ""
        return f"in the control repository its changed files could not be read{why}: a person merges"
    paths = list(files)
    if not paths:
        return "in the control repository GitHub listed no changed files: a person merges"
    for path in paths:
        guarded = merge_guarded(path)
        if guarded:
            return f"in the control repository it touches a closed or gated path ({guarded}): a person merges"
    return ""


def stricter_path_refusal(entry: str, opted_in: bool, review_second: str) -> str:
    """Why a run may not change a CONTROL_GATED path (`entry`), or '': only
    when its ticket names the path in an `agent-may-edit:` line that counts,
    and only in a business with a second reviewer, since the change needs two
    reviews by models of different families (work.py `check_bundle`)."""
    if not opted_in:
        return (f"(`{entry}`), code that decides what a ghost may do, which a run may change only when its ticket names it in an "
                "`agent-may-edit:` line")
    if not review_second:
        return f"(`{entry}`), which needs two reviews by models of different families, and this business has no second reviewer (`review.second`)"
    return ""


def gate_family_refusal(model: str, families: dict | None = None, second_family: str = SECOND_FAMILY) -> str:
    """Why a gate's approval of a change to a gated path does not count as one
    of its two reviews, or '': a gate of the second reviewer's own family, or
    of no known family (work.py `review`, review.py `gate`)."""
    from . import verdict   # here, not at the top: verdict reaches config, which imports these lists
    family = verdict.model_family(model or "", families or {})
    if second_family == "unknown" or family in ("unknown", second_family):
        return (f"a change to a gated engine path needs its gate of another family than the second reviewer ({second_family}); "
                f"this gate ({(model or 'unknown')[:80]}) is not")
    return ""
