#!/usr/bin/env python3
"""An ordinary gcloud read command, as the company's own cloud identity
(docs/gcp.md; the related change).

In a ghost's shell, or a scheduled job's, that holds a session grant whose
company has a Google Cloud identity (the grant file says `gcp: true`):

    python3 scripts/gcloud_wrap.py run services list --region us-central1
    python3 scripts/gcloud_wrap.py monitoring policies list --format json
    python3 scripts/gcloud_wrap.py act rollback_revision api --region us-central1 --revision api-00042-xyz --key rb-1
    python3 scripts/gcloud_wrap.py read run_errors --hours 6

A read command: the wrapper asks the broker for a token for exactly that
command (`POST /v1/session/gcp/token`, with the grant), and runs the real
gcloud with it (`--access-token-file`, the company's project, no prompts, an
empty gcloud configuration of its own so nothing on this machine is read or
kept). The token is read-only by Google's own rule (the scope
`cloud-platform.read-only`), lives 15 minutes, sits in a file of mode 600 in
a directory only this process uses, and is removed when gcloud ends. The
broker refuses a group the company did not list, any verb that is not a
read, the founders' areas (billing, IAM, secrets, the project) and every flag
that would change who acts; each token it gives is in its log with the
command's group and verb.

`act` and `read` are the broker's acts and typed reads (gcp.py VERBS), the
same as the ghosts tool's `gcp`: a write is capped, logged and recorded on
the session; there is no gcloud in that path.

Exit status: gcloud's own, or 2 a bad command, 3 refused, 4 the broker or
Google unreachable, 127 no gcloud on this machine.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

GRANT_RE = re.compile(r"[A-Za-z0-9_-]{43}")
URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?")
TIMEOUT = 60
MAX_ANSWER = 4 * 1024 * 1024
BAD, REFUSED, UNREACHABLE, NO_GCLOUD = 2, 3, 4, 127
WRITE_VERBS = ("rollback_revision", "shift_traffic", "scale_service", "restart_service", "run_job", "set_error_group_status",
               "set_alert_policy_enabled", "pause_scheduler_job", "resume_scheduler_job", "run_scheduler_job", "publish_event")
READS = ("billing_costs", "run_errors", "edge_reads", "search_console", "traces", "image_cves", "scc_findings", "secret_ages", "gke_health", "error_groups")


def say(words: str) -> None:
    print("gcloud-wrap: " + words, file=sys.stderr)


def grant_path() -> str:
    explicit = os.environ.get("GHOSTS_GRANT_FILE", "")
    if explicit:
        return explicit
    return os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "agent-session", "grant.json")


def load_grant(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict) or not isinstance(data.get("grant"), str) or not GRANT_RE.fullmatch(data["grant"])
            or not isinstance(data.get("url"), str) or not URL_RE.fullmatch(data["url"])):
        return None
    return data


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def call(grant: dict, path: str, body: dict) -> tuple[int, dict]:
    """(status, JSON object) of one call to the broker; 0 when no answer."""
    request = urllib.request.Request(grant["url"] + path, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Authorization": f"Bearer {grant['grant']}", "Content-Type": "application/json",
                                              "Accept": "application/json", "User-Agent": "gcloud-wrap"})
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            status, raw = response.status, response.read(MAX_ANSWER + 1)
    except urllib.error.HTTPError as error:
        with error:
            status, raw = error.code, error.read(MAX_ANSWER + 1)
    except (urllib.error.URLError, OSError, ValueError):
        return 0, {}
    try:
        answer = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_ANSWER else {}
    except ValueError:
        answer = {}
    return status, answer if isinstance(answer, dict) else {}


def refusal(status: int, answer: dict) -> int:
    if status == 0:
        say("the broker did not answer; nothing was done")
        return UNREACHABLE
    if status == 403:
        say("the session grant was refused (it expired, or the broker restarted)")
        return REFUSED
    words = answer.get("why") or answer.get("say") or answer.get("reason") or answer.get("error") or f"status {status}"
    say(f"refused: {str(words)[:400]}")
    return UNREACHABLE if status in (502, 503) else REFUSED


def act_args(words: list) -> tuple[str, str, dict, str] | None:
    """`act VERB TARGET [--field value]... [--key K] [--args JSON]`, or
    `read VERB [TARGET] [--field value]...`: numbers and true/false as JSON."""
    if not words:
        return None
    verb, rest = words[0], words[1:]
    target = rest.pop(0) if rest and not rest[0].startswith("--") else ""
    args, key = {}, ""
    while rest:
        flag = rest.pop(0)
        if not flag.startswith("--") or not rest:
            return None
        value = rest.pop(0)
        name = flag[2:].replace("-", "_")
        if name == "key":
            key = value
        elif name == "args":
            try:
                more = json.loads(value)
            except ValueError:
                return None
            if not isinstance(more, dict):
                return None
            args.update(more)
        else:
            try:
                args[name] = json.loads(value) if re.fullmatch(r"-?[0-9]+|true|false", value) else value
            except ValueError:
                args[name] = value
    return verb, target, args, key


def run_gcloud(argv: list, answer: dict, gcloud: str) -> int:
    """gcloud with the token in a file of its own, then the file removed."""
    home = tempfile.mkdtemp(prefix="gcloud-wrap-")
    try:
        token_file = os.path.join(home, "token")
        descriptor = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(answer["token"])
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLOUDSDK_", "GOOGLE_"))}
        env.update(CLOUDSDK_CONFIG=os.path.join(home, "config"), CLOUDSDK_CORE_DISABLE_PROMPTS="1", CLOUDSDK_CORE_PROJECT=answer["project"])
        command = [gcloud, *argv, f"--access-token-file={token_file}", f"--project={answer['project']}"]
        return subprocess.run(command, env=env, check=False).returncode
    finally:
        shutil.rmtree(home, ignore_errors=True)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.split("\n\n", 2)[1] if argv else __doc__)
        return 0 if argv else BAD
    grant = load_grant(grant_path())
    if grant is None:
        say("no session grant on this machine (GHOSTS_GRANT_FILE): this runs in a ghost's or a scheduled job's shell")
        return REFUSED
    if grant.get("gcp") is not True:
        say("this run's company has no Google Cloud identity in the lab (docs/gcp.md)")
        return REFUSED
    if argv[0] in ("act", "read"):
        parsed = act_args(argv[1:])
        if parsed is None or (argv[0] == "act" and parsed[0] not in WRITE_VERBS) or (argv[0] == "read" and parsed[0] not in READS):
            say(f"`{argv[0]}` takes one of: " + ", ".join(WRITE_VERBS if argv[0] == "act" else READS) + ", then a target and --field value pairs")
            return BAD
        verb, target, args, key = parsed
        if argv[0] == "act" and not key:
            say("an act needs --key (a-z, 0-9, dot, dash, underscore): the same key again is the same act, never a second one")
            return BAD
        status, answer = call(grant, "/v1/session/gcp/act", {"verb": verb, "target": target, "args": args, **({"key": key} if key else {})})
        if status != 200:
            return refusal(status, answer)
        print(json.dumps(answer.get("result"), indent=2))
        return 0
    if argv[0] == "gcloud":
        argv = argv[1:]
    gcloud = shutil.which("gcloud")
    if gcloud is None:
        say("gcloud is not installed on this machine; `read` and `act` work without it")
        return NO_GCLOUD
    status, answer = call(grant, "/v1/session/gcp/token", {"command": argv})
    if status != 200 or not isinstance(answer.get("token"), str) or not isinstance(answer.get("project"), str):
        return refusal(status, answer)
    return run_gcloud(argv, answer, gcloud)


if __name__ == "__main__":
    sys.exit(main())
