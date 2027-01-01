#!/usr/bin/env python3
"""Keep this tick's plan for a day, so "why did this not start?" has an
answer (docs/how-it-works.md, "Each cycle's plan, kept a day").

    REPO_PRIVATE=... CONTROL_TOKEN=... python3 scripts/cycle_plan.py "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/cycle-plan.json"   # tick.yml only

The step right after Plan. It copies the plan Plan wrote into OUT, which the
next step uploads as this run's artifact `cycle-plan`, kept one day. Only
where people who can read the company's private control repository are the
only ones who can read it:

- the run is in the control repository business.yml names (`org`,
  `control_repo`), and
- that repository is private: the event's own word (`REPO_PRIVATE`, from
  `github.event.repository.private`), or, when the event does not say (a
  scheduled run's), GitHub's answer for the repository with this workflow's
  own token. A public repository's runs never keep it, whatever the answer.

The plan carries no credential (Plan runs before any write token is minted
and is given none), but the copy is checked anyway: every credential-shaped
string is replaced (agentlib/sanitizer.py `redact_secrets`), and a plan that
holds this step's own token, or that is not JSON after the check, is not
kept at all. The plan does hold private text (the lead's requests with the
owner's words, private issue titles, ghost proposals): that is why it is
kept only here.

Never a failed tick: whatever goes wrong is a warning and nothing is kept.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import config, prompts, runtime, sanitizer  # noqa: E402
from agentlib.github import GitHub, GitHubError, api as github_api  # noqa: E402

ARTIFACT = "cycle-plan"
# A plan is tens to hundreds of kilobytes; one far larger is not Plan's.
MAX_PLAN_BYTES = 16 * 1024 * 1024
SCHEMA = 1


def note(message: str) -> None:
    print(prompts.one_line(message, 400), flush=True)


def warn(message: str) -> None:
    print(f"::warning::{prompts.one_line(message, 400)}", flush=True)


def private_here(cfg, environ=os.environ, github=None) -> tuple[bool, str]:
    """(may the plan be kept here, why not when it may not)."""
    here = environ.get("GITHUB_REPOSITORY", "")
    control = f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != control.lower():
        return False, f"this run is in {here or 'an unknown repository'}, not the control repository {control}"
    said = environ.get("REPO_PRIVATE", "").strip().lower()
    if said == "false":
        return False, f"{control} is public"
    if said == "true":
        return True, ""
    # A scheduled run's event does not name the repository: ask GitHub.
    token = environ.get("CONTROL_TOKEN", "")
    if github is None and not token:
        return False, "the event does not say whether the repository is private, and the step has no token to ask"
    gh = github or GitHub(token, api=github_api())
    try:
        answer = gh.repo(cfg.org, cfg.control_repo)
    except GitHubError as error:
        return False, f"GitHub did not say whether {control} is private ({error.status})"
    if not isinstance(answer, dict) or answer.get("private") is not True:
        return False, f"{control} is not private"
    return True, ""


def checked(text: str, own_tokens=()) -> tuple[dict | None, int, str]:
    """(the plan to keep or None, how many credential-shaped strings were
    replaced, why None)."""
    for value in own_tokens:
        if value and len(value) >= 8 and value in text:
            return None, 0, "the plan holds this step's own token"
    found = len(sanitizer.secret_strings(text))
    clean = sanitizer.redact_secrets(text) if found else text
    try:
        plan = json.loads(clean)
    except ValueError:
        return None, found, "the plan is not JSON" + (" after its credential-shaped strings were replaced" if found else "")
    if not isinstance(plan, dict):
        return None, found, "the plan is not a JSON object"
    return plan, found, ""


def keep(plan_path: str, out_path: str, environ=os.environ, github=None, cfg=None) -> int:
    remove_quietly(out_path)
    try:
        cfg = cfg or config.load()
        may, why = private_here(cfg, environ, github)
        if not may:
            note(f"This cycle's plan is not kept: {why}.")
            return 0
        try:
            with open(plan_path, "rb") as handle:
                raw = handle.read(MAX_PLAN_BYTES + 1)
        except FileNotFoundError:
            note("Plan left no plan this tick; nothing to keep.")
            return 0
        if len(raw) > MAX_PLAN_BYTES:
            warn(f"This cycle's plan is not kept: it is over {MAX_PLAN_BYTES // (1024 * 1024)} MiB.")
            return 0
        plan, replaced, why = checked(raw.decode("utf-8", errors="replace"), (environ.get("CONTROL_TOKEN", ""),))
        if plan is None:
            warn(f"This cycle's plan is not kept: {why}.")
            return 0
        kept = {"schema": SCHEMA, "run_id": environ.get("GITHUB_RUN_ID", ""), "run_attempt": environ.get("GITHUB_RUN_ATTEMPT", ""),
                "kept_at": runtime.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "replaced": replaced, "plan": plan}
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump(kept, handle, ensure_ascii=False, separators=(",", ":"))
        server = environ.get("GITHUB_SERVER_URL") or "https://github.com"
        where = f"{server}/{environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{environ.get('GITHUB_RUN_ID', '')}"
        note(f"This cycle's plan is kept a day as the artifact `{ARTIFACT}` of {where}"
             + (f" ({replaced} credential-shaped string(s) replaced)." if replaced else "."))
    except runtime.Stop:
        warn("This cycle's plan is not kept: the step could not run (see above).")
        remove_quietly(out_path)
    except Exception as error:  # noqa: BLE001 - keeping the plan never fails the tick
        warn(f"This cycle's plan is not kept: {type(error).__name__}.")
        remove_quietly(out_path)
    return 0


def remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: cycle_plan.py PLAN OUT", file=sys.stderr)
        return 2
    return keep(argv[0], argv[1])


if __name__ == "__main__":
    sys.exit(main())
