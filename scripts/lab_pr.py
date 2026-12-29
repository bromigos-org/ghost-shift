#!/usr/bin/env python3
"""work.yml's `labpr` job: an approved change's lab pull request, opened and
approved (docs/merge-queue.md, "The lab forge's lane"; control#2863).

    lab_pr.py FILE

The finish job wrote FILE (work.py `lab_pr_file`): the commit its review
approved, the title, the text and the review's words. This asks the account
broker (`POST /v1/forge/pull`, with an identity token) to open the pull
request on the lab forge as the writer's ghost and to approve it as the
reviewer's, at exactly that commit. The lab merge queue's lane, which lands
it, can do neither, so it can land nothing the engine's review did not pass.

FILE counts only with the hash the finish job announced, for this run. An ask
may be repeated, so a broker or a forge that is away is asked again for
ASK_MINUTES. Never a failed run: the change is recorded on its issue already,
and one that has no approved pull request in time goes back to the planner
(the lane says so on the issue). Standard library only.
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient  # noqa: E402

ASK_MINUTES = 12
ASK_SECONDS = 45
MAX_FILE_BYTES = 1024 * 1024
MAX_ANSWER_BYTES = 4096
FIELDS = ("repo", "issue", "head", "title", "text", "review")
MORE = ("approve", "labels")        # a repository that lives on the forge: is it to be approved, and what goes on it
SAID = {"opened": "opened and approved", "approved": "approved", "there": "there already, approved",
        "absent": "not opened: the lab forge does not hold the approved commit", "moved": "opened, and its branch moved before the approval: not approved at this commit",
        "not_ours": "not touched: someone else's pull request holds the branch", "branch_has_pull": "not opened: another open pull request holds its branch at other commits", "held": "there, and held by its labels: not approved",
        "taken_back": "there, and its approval was taken back at this commit: not approved again",
        "over": "not opened again: it was closed or landed at this very commit"}
DONE = ("opened", "approved", "there")


def read(path: str, sha256: str, run: str) -> dict | None:
    """The finish job's file, or None unless it is the very one it announced."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", sha256) or hashlib.sha256(raw).hexdigest() != sha256:
        return None
    if not isinstance(data, dict) or set(data) not in ({"run", *FIELDS}, {"run", *FIELDS, *MORE}) or str(data["run"]) != run:
        return None
    return {name: value for name, value in data.items() if name != "run"}


def ask(broker: str, body: bytes, answer=brokerclient.answer) -> tuple:
    """(the broker's answer or None, whether asking again can help)."""
    try:
        token = brokerclient.bearer(broker)
    except brokerclient.NoToken as error:
        print(f"No identity token: {error}.")
        return None, True
    request = urllib.request.Request(f"{broker}/v1/forge/pull", data=body, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-lab-pr"})
    try:
        status, found = answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=150)
    except OSError as error:
        print(f"The account broker did not answer ({type(error).__name__}).")
        return None, True
    if status != 200 or not isinstance(found, dict) or found.get("state") not in SAID or not isinstance(found.get("number"), int):
        print(f"The account broker answered {status}.")
        return None, status not in (400, 403, 404)
    return found, False


def propose(asking, clock=time.monotonic, sleep=time.sleep) -> dict | None:
    begun = clock()
    while True:
        found, again = asking()
        if found is not None or not again or clock() - begun > ASK_MINUTES * 60:
            return found
        sleep(ASK_SECONDS)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__)
        return 2
    env, found = os.environ, None
    broker = env.get("AGENT_BROKER_URL", "").rstrip("/")
    data = read(argv[0], env.get("LAB_PR_SHA256", ""), env.get("GITHUB_RUN_ID", ""))
    if data is None:
        print("The finish job's file is missing or not the one it announced.")
    elif not brokerclient.BROKER_URL_RE.fullmatch(broker):
        print("Repository variable AGENT_BROKER_URL is not an address like http://host:port.")
    else:
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
        found = propose(lambda: ask(broker, body))
    said = SAID[found["state"]] if found else "not opened: the account broker could not do it"
    if found and data.get("approve") is False:
        said = said.replace("opened and approved", "opened, for a person to approve").replace("there already, approved", "there already, for a person to approve")
    number = f" #{found['number']}" if found and found["number"] else ""
    print(("" if found and found["state"] in DONE else "::warning::") + f"The lab pull request{number}: {said}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
