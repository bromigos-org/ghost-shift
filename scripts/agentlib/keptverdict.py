"""A review's verdict that GitHub's rate limit kept from being written, kept
for the next tick to write (ticket 1230; docs/how-it-works.md, "GitHub's rate
limit", and docs/security.md, "A verdict kept for the next tick").

On 2 and 3 December 2026 review runs finished their review and then failed
in the job "Write the verdict" on `403 API rate limit exceeded for
installation`: the finished review was thrown away, and the next tick
started another. Now the report step (scripts/review.py `report`) waits for
the reset GitHub names, at most `review.REPORT_LIMIT_WAIT` in all. If the
wait would be longer, or the write still fails, the step keeps the verdict
it would have written, exactly, in a file (`document`) that the job uploads
as this run's artifact `ARTIFACT`-<the attempt's suffix>, and fails.

The next tick's planner, for a pull request whose head has no verdict that
counts, looks at review runs for exactly that head that ended in failure
(scripts/agentlib/planner.py `kept_verdict`). A run counts only if it is our
own review.yml on the default branch, started by a dispatch, for that
repository, pull request and commit (agentlib/starts.py `run_checks_out`),
and no line of the Reviews ledger names it already. Its artifact must be the
one file it should be, GitHub's digest must match the bytes, and the verdict
in it must be for that run, repository, issue and commit (`read`). Then Act
writes it to the Reviews ledger as that run's verdict, once, with `posted=`
naming the tick run that wrote it (`posted`); the planner trusts such a line
when that tick run checks out for the moment it was written and the review
run checks out for the commit (planner `verdicts`).

Only our own code runs in a review run (no job checks out or runs anything
of the pull request, and the second reviewer has no tools), so an artifact
of the run is our code's. The file is checked as if it were not.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import zipfile
from dataclasses import asdict, dataclass

from . import markers, sanitizer

__all__ = ["none_here", "without_kept", "ARTIFACT", "FILE", "FOLDER", "MAX_BYTES", "MOST_RUNS", "Binding", "Saved", "document", "pick", "read", "checked_binding", "checked_comment", "posted"]

# The artifact's name (and `-` and the attempt's 16-hex suffix, as every
# artifact of review.yml: a re-run's upload never meets an earlier
# attempt's name), the one file in it, and the folder under RUNNER_TEMP the
# report step writes it to (review.yml uploads that file alone).
ARTIFACT = "review-kept-verdict"
_NAME = re.compile(rf"^{ARTIFACT}-[0-9a-f]{{16}}$")
FILE = "kept-verdict.json"
FOLDER = "review-kept"
VERSION = 2
# A ledger comment is at most 65,536 characters on GitHub; the file is that
# and a few fields.
MAX_COMMENT = 65000
MAX_BYTES = 300_000
# The newest failed review runs of one commit the planner looks at.
MOST_RUNS = 3
_REPO = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_MARKER = re.compile(r"\A(<!-- agent-review(?: [a-z]+=[A-Za-z0-9._-]+)+) -->")


# Where this job runs: GitHub's Actions say their server; the lab forge's runner says
# AGENT_RUN_PLACE=forge (agentlib/brokerclient.py `on_forge`) and its own server.
GITHUB_SERVER = "https://github.com"
RUN_PLACE = "AGENT_RUN_PLACE"


def none_here(control_repo: str = "") -> bool:
    """No kept verdicts unless this job runs at GitHub. They live in GitHub's
    run artifacts and are checked against GitHub's runs, so what decides is
    where the job runs, not where a repository lives (projects.yml `home`):
    while a repository's home is already the forge and its runs still run at
    GitHub, a verdict GitHub's rate limit refused is kept and the run's
    artifacts are deleted, as before. On the forge (no artifacts, no hourly
    limit), none: a review that cannot write its verdict fails and the next
    tick reviews again, and a kept verdict, or a scope anchor of one, is never
    made, read or trusted. GitHub only when its Actions say so (their server)
    and our runner does not say forge (AGENT_RUN_PLACE): a job that says
    neither, or whose environment was cleared, keeps and trusts none (a
    model's pod on the forge says forge and has no list of the repositories).
    `control_repo` is the caller's, kept for its callers; it decides nothing."""
    del control_repo
    if os.environ.get(RUN_PLACE, "").strip() == "forge":
        return True
    return os.environ.get("GITHUB_SERVER_URL", "").strip().rstrip("/") != GITHUB_SERVER


def without_kept(entries: list, control_repo: str) -> list:
    """Review ledger entries as the engine may trust them: on the forge
    (`none_here`), never a kept verdict's line (`posted=`), whoever reads them:
    the planner, the merge guards, the design judge's reuse, the review caps."""
    if not entries or not none_here(control_repo):
        return entries
    return [entry for entry in entries if not getattr(entry, "posted", 0)]


@dataclass(frozen=True, slots=True)
class Binding:
    task_hash: str
    epoch: str
    scope_digest: str

    def __post_init__(self) -> None:
        for value, pattern in ((self.task_hash, r"[0-9a-f]{32}"), (self.epoch, r"0|[0-9]{8}T[0-9]{6}Z"),
                               (self.scope_digest, r"none|[0-9a-f]{64}")):
            if not isinstance(value, str) or not re.fullmatch(pattern, value):
                raise ValueError("invalid kept verdict scope binding")


@dataclass(frozen=True, slots=True)
class Saved:
    comment: str
    binding: Binding | None


def checked_binding(value) -> Binding | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"task_hash", "epoch", "scope_digest"}:
        raise ValueError("invalid kept verdict scope binding")
    return Binding(**value)


def document(run: int, repo: str, pr: int, issue: int, sha: str, comment: str, why: str, *, binding: Binding | None = None) -> dict:
    """What the report step keeps: the ledger comment it would have written,
    and what it is about. `why`: GitHub's refusal, for people."""
    return {"kept": VERSION, "run": int(run), "repo": repo, "pr": int(pr), "issue": int(issue), "sha": sha,
            "comment": comment, "why": str(why)[:300], "binding": asdict(binding) if binding else None}


def pick(artifacts) -> dict | None:
    """Of a run's artifacts (GitHub's list), its newest kept verdict, or None."""
    found = [a for a in artifacts or [] if isinstance(a, dict) and _NAME.match(str(a.get("name") or "")) and not a.get("expired")
             and isinstance(a.get("id"), int)]
    return max(found, key=lambda a: (str(a.get("created_at") or ""), a["id"])) if found else None


def checked_comment(comment, run: int, repo: str, issue: int, sha: str) -> str:
    """The ledger comment, if it is a verdict line for exactly this run,
    repository, issue and commit and carries nothing that looks like a
    secret; else ValueError."""
    if not isinstance(comment, str) or not comment or len(comment) > MAX_COMMENT:
        raise ValueError("the verdict is missing or too long")
    fields = markers.parse_review_marker(comment)
    if not fields:
        raise ValueError("it is not a verdict line")
    if "posted" in fields:
        raise ValueError("it says it was written already")
    if (fields.get("repo"), fields.get("issue"), fields.get("sha"), fields.get("run")) != (repo, str(int(issue)), sha, str(int(run))):
        raise ValueError("the verdict is not this run's, for this commit")
    if sanitizer.has_secret_shape(comment):
        raise ValueError("it holds a credential-shaped string")
    return comment


def read(raw: bytes, artifact: dict, run: int, repo: str, pr: int, issue: int, sha: str) -> tuple[Saved | None, str]:
    """(the saved verdict and binding, '') from a run's artifact `ARTIFACT`
    (its zip, and GitHub's record of it), or (None, why not).
    Legacy documents remain readable but cannot authorize a replay."""
    said = str((artifact or {}).get("digest") or "")
    if not said:
        return None, "GitHub names no digest for it"
    if said != f"sha256:{hashlib.sha256(raw).hexdigest()}":
        return None, "it does not match the digest GitHub has for it"
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if archive.namelist() != [FILE]:
                return None, "it is not the one file it should be"
            info = archive.getinfo(FILE)
            if info.file_size > MAX_BYTES:
                return None, "it is too large"
            kept = json.loads(archive.read(info).decode("utf-8"))
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, ValueError, RecursionError):
        return None, "it could not be read"
    if not isinstance(kept, dict) or type(kept.get("kept")) is not int or kept["kept"] not in (1, VERSION):
        return None, "it is not a kept verdict"
    if (kept.get("run"), kept.get("repo"), kept.get("pr"), kept.get("issue"), kept.get("sha")) != (int(run), repo, int(pr), int(issue), sha):
        return None, "it is not this run's verdict for this pull request's head"
    try:
        binding = checked_binding(kept.get("binding")) if kept["kept"] == VERSION else None
        return Saved(checked_comment(kept.get("comment"), run, repo, issue, sha), binding), ""
    except ValueError as error:
        return None, str(error)


def posted(comment: str, tick_run: int) -> str:
    """The kept comment as the tick writes it: its marker names the tick run
    that wrote it (`posted=`), and a last row says so."""
    match = _MARKER.match(comment or "")
    if not match or not int(tick_run) > 0:
        raise ValueError("not a verdict line, or no tick run")
    first, rest = comment.split("\n", 1) if "\n" in comment else (comment, "")
    marker = f"{match.group(1)} posted={int(tick_run)} -->"
    if first != match.group(0):
        raise ValueError("the marker is not the whole first row")
    note = f"Written by tick run {int(tick_run)}: the review run finished this verdict, and GitHub's rate limit kept it from writing it."
    return "\n".join(part for part in (marker, rest, note) if part)
