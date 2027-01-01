"""No work is lost: what an attempt that stops hands to the next one
(docs/how-it-works.md, "Stopped work is pushed and handed on").

Before this, 633 of 686 repeat attempts in the week to 2026-12-12 (92%)
started over from the default branch: commits a run made but did not
publish were "not kept", its uncommitted changes never were, and a clean
restart closed the pull request and deleted the handed-on commits. Now:

  1. The agent's job (work.py `collect`), after the model stopped, commits
     what it left uncommitted as one WIP commit when the run did not finish
     cleanly (`leftovers_due`), minus files shaped like secrets
     (`secret_path`): .gitignore decides the rest, as for any commit.
  2. The finish job pushes the attempt's commits to a private ref of the
     ticket, `refs/ghost/<company>/<repo>/issue-<N>/<attempt>` (`ref_for`;
     docs/architecture P7: on the lab's git mirror once it exists), when
     nothing else carries them on (no fix round, no kept or parked archive).
     Never a branch, never by force: a ref outside refs/heads and refs/tags
     starts no workflow and opens no pull request, so unreviewed code never
     runs in CI with the repository's secrets. Held to what any push to
     GitHub needs whatever a reviewer later says: the bot's identity, no
     credential-shaped string, no private term in a public repository, no
     workflow file. Work that may not be pushed is said so, with why.
  3. The handoff note names the ref and commit, the attempt's state in the
     A2A words (`a2a_state`), why it stopped (`cause`), who should take it
     next (`next_words`) and when a plan's room comes back; the tick posts it
     in the ticket's line channel as the stopping ghost.
  4. The next attempt starts from that commit on the agent branch, its
     checks and review over the whole change against the default branch, and
     reads the handoff first.

Standard library only.
"""

from __future__ import annotations

import fnmatch
import re

from . import handoffnote

__all__ = ["COUNT_DAYS", "RESTART_SHARE", "carried_counts", "CAUSES", "WIP_SUBJECT", "SECRET_GLOBS", "REF_RE", "leftovers_due", "secret_path", "wip_message", "ref_for", "cause", "next_words",
           "cause_words", "a2a_state"]

# Why an attempt stopped, in the classes the handoff and the counts use (the note's own lists).
CAUSES = handoffnote.CAUSES
CAUSE_WORDS = handoffnote.STOP_WORDS
REF_RE = handoffnote.REF_RE
# The shift doctor's `carried_on` count (scripts/doctor.py `carried_on`): the
# repeat attempts of the last this many days, and the share of them that may
# start over while a stopped attempt's work was there before it files a ticket.
COUNT_DAYS = 7
RESTART_SHARE = 0.1
WIP_SUBJECT = "WIP: work left uncommitted when the attempt stopped"
# Paths a WIP commit never takes, whatever .gitignore says: environment and
# credential files. The diff's own credential check still runs on the rest.
SECRET_GLOBS = (
    ".env", ".env.*", "*.env", ".envrc", ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".dockercfg", "credentials", "credentials.json",
    "*credentials*.json", "service-account*.json", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "*.jks", "id_rsa*", "id_ed25519*",
    "id_ecdsa*", "*.kubeconfig", "kubeconfig", "secrets.y*ml", "*.secret", "*.secrets", ".aws/*", ".ssh/*", ".gnupg/*", ".docker/config.json",
)
_SIGNIN = re.compile(r"\b(401|unauthori[sz]ed|oauth|sign[- ]?in|log(?:ged)? ?in|credentials? (?:expired|invalid))\b", re.I)
_TOOL = re.compile(r"\b(lack(?:s|ed)?|tool_missing|command not found|not installed|no such program)\b", re.I)


def leftovers_due(run: dict, new_commits: int, mode: str) -> bool:
    """Should the changes the model left uncommitted become a WIP commit?
    When the run did not finish cleanly (cut off, out of room, failed,
    stopped), or it made no commit at all. A run that finished with
    commits hands those to the reviewer as they are; its stray files are
    not added to what is reviewed. A fix run's leftovers would go into the
    pull request's own review, so they are committed only when it was cut
    off."""
    finished = run.get("outcome") == "success" and not run.get("limited") and run.get("subtype") in ("", "success", None)
    if mode == "fix":
        return not finished
    return not finished or new_commits == 0


def secret_path(path: str) -> bool:
    """A path shaped like an environment or credential file (SECRET_GLOBS),
    by its name or its whole path, case ignored."""
    lowered = (path or "").lower().strip("/")
    name = lowered.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(name, glob) or fnmatch.fnmatchcase(lowered, glob) or fnmatch.fnmatchcase(lowered, "*/" + glob)
               for glob in SECRET_GLOBS)


def wip_message(attempt: int, why: str) -> str:
    """The WIP commit's message: what it is, for the next attempt and the
    pull request's history. No CI skip token (the checks refuse one)."""
    why = " ".join(str(why or "").split())[:200]
    return f"{WIP_SUBJECT}\n\nAttempt {int(attempt)} stopped ({why}). The next attempt carries on from here.\n"


def ref_for(company: str, repo: str, issue: int, attempt: int, subject: str = "") -> str:
    """The private ref a stopped attempt's work is pushed to: one per
    attempt, never a branch (docs/architecture P7's `refs/ghost/<company>/
    <ticket>/<attempt>`). The ticket is `issue-<n>`, or the Plane item's
    reference for work with no issue (`subject`, P4b 3c-2)."""
    who = re.sub(r"[^a-z0-9-]+", "-", str(company or "").lower()).strip("-")[:40] or "company"
    work = subject.split(":", 1)[1] if subject and not int(issue) and subject.startswith("plane:") else f"issue-{int(issue)}"
    ref = f"refs/ghost/{who}/{repo}/{work}/{int(attempt)}"
    if not REF_RE.match(ref):
        raise ValueError("not a ref a stopped attempt may use")
    return ref


def cause(ended: str, run: dict, verify_state: str = "", final: str = "", limited: bool = False, blocked: bool = False, stopped: bool = False,
          infra_cause: str = "") -> str:
    """Why the attempt stopped, as one of CAUSES, from what the finish job
    knows: the run's own report first, then the verdicts, then its words."""
    words = str(ended or "")
    if stopped:
        return "stopped"
    if limited or "usage limit" in words or "allowance" in words:
        return "quota"
    if infra_cause == "tool_missing" or _TOOL.search(words):
        return "tool"
    if _SIGNIN.search(words) or infra_cause in ("auth", "signin", "oauth"):
        return "signin"
    if blocked or run.get("subtype") == "auth_blocked":
        return "blocked"
    if run.get("subtype") in ("error_max_turns", "timeout", "token_limit", "no_progress", "looping") or "-minute limit" in words or "-turn limit" in words:
        return "cap"
    if final == "rejected":
        return "review"
    if verify_state in ("refused", "too_large"):
        return "checks"
    if "checks" in words and ("red" in words or "failed" in words):
        return "ci"
    if infra_cause or "No active workflow" in words or "before the model reported" in words or "failed" in words:
        return "lost"
    return "other"


def cause_words(found: str) -> str:
    return CAUSE_WORDS.get(found, CAUSE_WORDS["other"])


def next_words(found: str, family: str = "") -> str:
    """Who should take it next, in one sentence for the handoff and the
    channel: the same writer, another plan, the lab's model, the lead."""
    other = {"claude": "GPT", "gpt": "Claude", "lab": "Claude or GPT"}.get(family or "claude", "another writer")
    return {
        "quota": f"Another account or plan with room, or the lab's model; {other} if this plan is out for long.",
        "cap": "The same writer, carrying on from the handed-on commits; split the ticket if the rest is still large.",
        "review": f"The same writer once more on the reviewer's findings, then {other} (the hand-off ladder).",
        "checks": "The same writer, fixing what the checks refused, from the handed-on commits.",
        "ci": "The same writer, fixing the red checks on the handed-on commits.",
        "signin": "Any writer once the sign-in is fixed; the shift doctor has the sign-in.",
        "lost": "The same writer again, from the handed-on commits: the run's machine failed, not the work.",
        "tool": "A lane whose machine has the missing tool; the work itself is on the handed-on commits.",
        "blocked": "The lead (VECTOR) answers the question in this channel; then the same writer carries on.",
        "stopped": "Whoever the person who stopped it names; the work waits on the handed-on commits.",
    }.get(found, "The same writer, carrying on from the handed-on commits.")


def a2a_state(found: str) -> str:
    """The attempt's state in the A2A protocol's task words: a question is
    `input-required`, a sign-in `auth-required`, a person's stop `canceled`,
    any other stop `failed` (the attempt, never the ticket)."""
    return {"blocked": "input-required", "signin": "auth-required", "stopped": "canceled"}.get(found, "failed")


def carried_counts(entries: list[dict]) -> dict:
    """Of the handoff notes (handoffnote.entries, oldest first), the repeat
    attempts' starts by `started_from`, and the ones that started from the
    default branch though the ticket's note before them named a ref: work
    handed on that was not taken. {"counts": {where: n}, "lost": [...]}."""
    counts = {where: 0 for where in handoffnote.STARTED_FROM}
    handed, lost = {}, []
    for entry in entries:
        note, ticket = entry.get("note") or {}, (entry.get("repo"), entry.get("issue"))
        where = note.get("started_from")
        if where in counts and int(note.get("attempt") or 0) > 1:
            counts[where] += 1
            if where == "default" and handed.get(ticket):
                lost.append({"repo": ticket[0], "issue": ticket[1], "run": entry.get("run"), "ref": handed[ticket]})
        handed[ticket] = note.get("ref") or ""
    return {"counts": counts, "lost": lost}
