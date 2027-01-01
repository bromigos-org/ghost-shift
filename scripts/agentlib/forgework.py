"""A ghost's WIP and handoff branches on the lab forge (docs/how-it-works.md,
"Work in progress on the lab forge"; the broker's side: broker/forgetokens.py,
docs/security.md, "The forge's token"; architecture "Less GitHub, fewer
waits", section 9.5, F2; control#2861).

Only when the run's egress grant names a forge (`egress.forge`: the broker
adds it for a business whose events entry turns `forge_work` on, off by
default; scripts/account_token.py keeps it in
$RUNNER_TEMP/agent-egress/grant.json). Then, from the model's job:

  * `checkpoint` (agentlib/workspacekeep.py) also pushes each WIP commit it
    keeps to the run's own branch `wip/issue-<N>/run-<run>.<attempt>`;
  * `collect` (work.py) pushes the attempt's commits to the ticket's
    branch `agent/issue-<N>` (never by force: work that does not build on
    it goes to the run's WIP branch instead), and says so in result.json
    (`forge`), so the finish job hands that branch on and pushes nothing to
    GitHub (work.py `hand_on_stopped`), and the handoff note records it
    (agentlib/handoffnote.py `forge`);
  * `restore` (workspacekeep.py) brings the ticket's branch in from the
    forge first, then the kept workspace, before the model starts: the
    clone itself came from the git mirror or GitHub (the trusted prepare
    job reaches neither the forge nor its token);
  * the job's last step ends the run's forge token (`end`).

Every push and fetch goes through the lane's egress proxy with the run's
grant as the proxy password; the proxy adds the run's forge token for the
forge's host. Nothing here holds or sees a token. Without a forge in the
grant nothing here runs, and a run is byte for byte as before.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request

from . import egress

__all__ = ["parse", "read", "push", "fetch", "end", "WIP_RE", "HANDOFF_RE", "BRANCH_RE"]

REMOTE_RE = re.compile(r"http://forgejo-http\.forgejo-[a-z0-9][a-z0-9-]{0,40}\.svc(\.cluster\.local)?:3000/"
                       r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\.git")
USER_RE = re.compile(r"ghost-[a-z0-9-]{1,40}")
WIP_RE = re.compile(r"wip/issue-[1-9][0-9]{0,8}/run-[0-9]{1,15}\.[0-9]{1,5}")
HANDOFF_RE = re.compile(r"agent/issue-[1-9][0-9]{0,8}")
# A forge branch a handoff may name.
BRANCH_RE = re.compile(rf"(?:{WIP_RE.pattern}|{HANDOFF_RE.pattern})")
_SHA = re.compile(r"[0-9a-f]{40}")
TIMEOUT_SECONDS = 60
END_SECONDS = 15
# Work for a repository that lives on the forge has no other way out, so its
# push is tried again while nothing answers: the lane's proxy, the broker it
# asks, or the forge starts again. No try begins after PATIENCE_SECONDS, for
# all of the hand-off's branches together: what packs the work is left about
# ten minutes after the writer's own limit, and cut off it would lose it all.
PATIENCE_SECONDS = 240
WAITS = (5, 10, 20, 40, 60)     # then the last one again
# git's words for "no answer from the forge", and what is an answer after all:
# the proxy's refusal (403), or a push too large.
_AWAY = re.compile(r"unable to access|RPC failed|hung up|early EOF|no answer in time")
_ANSWER = re.compile(r"error: (?:403|413)|HTTP (?:403|413)|\[(?:remote )?rejected\]")
# git sends a push body larger than http.postBuffer (1 MiB by default)
# without a length, and the lane's proxy refuses a push it cannot read whole
# (lab-infra helm/egress-proxy `maxPushBytes`, 64 MiB; the shell's own git
# configuration sets the same through GIT_CONFIG_*, which _git's clean
# environment leaves out). So the buffer is set here, to that limit.
POST_BUFFER = 64 * 1024 * 1024
# A push finds what the forge already has by negotiating (as a fetch does),
# not from the forge's advertised branches alone. The run's clone is shallow,
# and while the agent works the forge's main follows GitHub's past it: git then
# knew none of the advertised commits and sent the whole tree (brodec's is
# about 200 MB, over the proxy's limit, so the handoff fell back to GitHub;
# 55 runs in the week to 2026-12-22). With negotiation the forge says it has
# the run's start, and the push carries the run's own commits. Should the
# negotiation fail, git says so and pushes as before.
NEGOTIATE = ("-c", "push.negotiate=true")


def parse(found) -> dict | None:
    """The grant's `forge`, held to its shape, or None."""
    if not isinstance(found, dict) or set(found) != {"remote", "user", "wip", "handoff"} or not all(isinstance(v, str) for v in found.values()):
        return None
    if not (REMOTE_RE.fullmatch(found["remote"]) and USER_RE.fullmatch(found["user"]) and WIP_RE.fullmatch(found["wip"])
            and HANDOFF_RE.fullmatch(found["handoff"]) and found["wip"].split("/")[1] == found["handoff"].split("/")[1]):
        return None
    return dict(found)


def read(temp_dir: str) -> dict | None:
    """This run's forge, with the proxy URL that carries its grant
    (`proxy`), or None: no grant, or no forge in it."""
    grant, proxy = egress.read_grant(temp_dir)
    if not grant:
        return None
    try:
        with open(os.path.join(temp_dir, egress.GRANT_DIR, egress.GRANT_FILE), encoding="utf-8") as handle:
            found = parse(json.load(handle).get("forge"))
    except (OSError, ValueError, AttributeError):
        return None
    if found is None:
        return None
    host, port = egress._PROXY_RE.fullmatch(proxy).groups()
    found["proxy"] = f"http://ghost:{grant}@{host}:{port}"
    return found


def _git(checkout: str, forge: dict, *args: str) -> subprocess.CompletedProcess:
    """git through the lane's proxy, with no hooks, prompts, credential
    helpers or config of the user's, and no other proxy setting."""
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "LANG": "C.UTF-8", "HOME": os.environ.get("HOME", "/tmp")}
    command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "credential.helper=",
               "-c", f"http.proxy={forge['proxy']}", "-c", "http.proxyAuthMethod=basic", "-c", f"http.postBuffer={POST_BUFFER}", *NEGOTIATE, *args]
    try:
        return subprocess.run(command, cwd=checkout, env=env, capture_output=True, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, b"", b"no answer in time")


def _said(done: subprocess.CompletedProcess, forge: dict) -> str:
    """git's last words, the grant never among them."""
    text = [line for line in done.stderr.decode("utf-8", "replace").replace(forge["proxy"], "<proxy>").strip().splitlines()
            if line.strip() and not line.startswith("hint:")]
    return (text[-1] if text else "no reason given")[:200]


def push(checkout: str, forge: dict, commit: str, branch: str, force: bool = False, until: float = 0) -> str:
    """Push one commit to one of the run's two forge branches: '' or why
    not. Only the run's own WIP branch is ever forced. While nothing answers it
    is tried again, up to `until` (time.monotonic). A refusal never is."""
    if not _SHA.fullmatch(commit or "") or branch not in (forge["wip"], forge["handoff"]) or (force and branch != forge["wip"]):
        return "not a commit or a branch of this run"
    waits = list(WAITS)
    while True:
        wait = waits.pop(0) if len(waits) > 1 else waits[0]
        done = _git(checkout, forge, "push", "-q", "--no-verify", forge["remote"], f"{'+' if force else ''}{commit}:refs/heads/{branch}")
        text = done.stderr.decode("utf-8", "replace")
        if done.returncode == 0 or time.monotonic() + wait > until or not _AWAY.search(text) or _ANSWER.search(text):
            break
        print(f"The forge does not answer yet: {_said(done, forge)}. Trying again in {wait} s.", flush=True)
        time.sleep(wait)
    return "" if done.returncode == 0 else f"the forge refused the push: {_said(done, forge)}"


def fetch(checkout: str, forge: dict, branch: str, into: str, before: bool = False) -> str:
    """The branch's tip from the forge into the local ref `into`: its sha,
    or '' when the forge has no such branch or could not be asked. `before`:
    another ticket's branch, which this one continues (agentlib/beforework.py)."""
    if (not BRANCH_RE.fullmatch(branch) if before else branch not in (forge["wip"], forge["handoff"])) or not into.startswith("refs/workspace/"):
        return ""
    if _git(checkout, forge, "fetch", "-q", "--no-tags", forge["remote"], f"+refs/heads/{branch}:{into}").returncode != 0:
        return ""
    done = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{into}^{{commit}}"], cwd=checkout, capture_output=True,
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
    sha = done.stdout.decode("ascii", "replace").strip()
    return sha if _SHA.fullmatch(sha) else ""


def at_home(temp_dir: str) -> bool:
    """Whether the run's repository lives on the lab forge (the grant's `home`)."""
    try:
        with open(os.path.join(temp_dir, egress.GRANT_DIR, egress.GRANT_FILE), encoding="utf-8") as handle:
            return json.load(handle).get("home") == "forge"
    except (OSError, ValueError, AttributeError):
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def to_end(temp_dir: str) -> bool:
    """Whether the run may hold a token on the lab forge: for its work, or to
    read its repository that lives there (the grant's `home`)."""
    try:
        with open(os.path.join(temp_dir, egress.GRANT_DIR, egress.GRANT_FILE), encoding="utf-8") as handle:
            found = json.load(handle)
        return parse(found.get("forge")) is not None or found.get("home") == "forge"
    except (OSError, ValueError, AttributeError):
        return False


def end(media_grant_file: str) -> str:
    """The run is over: the broker revokes its forge token
    (POST /v1/media/forge-end, with the run's media grant). Its word, or
    why it could not be asked. Never fails the caller."""
    try:
        with open(media_grant_file, encoding="utf-8") as handle:
            grant = json.load(handle)
        url, value = grant["url"], grant["grant"]
        if not (isinstance(url, str) and re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?", url)
                and isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", value)):
            return "no media grant"
    except (OSError, ValueError, KeyError, TypeError):
        return "no media grant"
    request = urllib.request.Request(f"{url}/v1/media/forge-end", data=b"", method="POST",
                                     headers={"Authorization": f"Bearer {value}", "User-Agent": "agent-workspace"})
    try:
        with urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({})).open(request, timeout=END_SECONDS) as answer:
            said = json.loads(answer.read(4096)).get("forge")
    except urllib.error.HTTPError as error:
        with error:
            return f"the broker answered {error.code}"
    except (urllib.error.URLError, OSError, ValueError, AttributeError):
        return "the broker could not be reached"
    return said if isinstance(said, str) and re.fullmatch(r"[a-z_0-9]{1,40}", said) else "answered"
