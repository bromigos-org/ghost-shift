"""Read-only lab access for a lab ticket's run: builder-ghosts (orchestrator
plan P2-7; docs/how-it-works.md, "Lab tickets run as ghosts").

Builders existed because a ghost's shell cannot see the lab: no Kubernetes
API, no Vault (lab-infra docs/business-lanes.md). A ticket labelled `lab`
(business.yml `labels.lab`) now runs on the one shell set business.yml marks
`lab_read` (`runners.shells`), whose pods run as the ServiceAccount
`shell-lab` with the cluster's built-in `view` role (read, never a Secret
object) and may reach the API server and Vault, nothing more (lab-infra
helm/business `shellLab`). This module gives that run what a builder has:

    marked        is the issue labelled as a lab ticket? Only its label counts,
                  never a line of its text: the label routes work to a shell
                  that reads more, so text anyone can write never does.
    vault_role    the Vault sign-in role of the business's lab-read shells,
                  `shell-lab-<business>` (lab-infra ansible/roles/vault, tag
                  shell-lab): policy `shell-lab-read`, an hour, no renewal past it.
    setup         in the agent job, before the writer: a kubeconfig whose one
                  context is `default` (so `kubectl --context default get ...`
                  works as it does for a builder), from the pod's own token
                  and CA; and a Vault token from that token (`auth/kubernetes/login`).
                  Both in files, mode 0600, under the run's temp area.
    tools_env     what the writer's tools get when `setup` ran: KUBECONFIG,
                  VAULT_ADDR, VAULT_TOKEN, and NO_PROXY grown by the API
                  server and Vault, so neither goes through the egress proxy
                  (which refuses both).
    PROMPT        the writer's note that it can read the lab, and how.

Writes nothing to the lab: every write is still a pull request, reviewed by
the other model family and merged on green (docs/how-it-works.md).

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

__all__ = ["CONTEXT", "SA_DIR", "VAULT_ADDR", "DIR_ENV", "PROMPT", "marked", "vault_role", "kubeconfig", "setup", "tools_env", "no_proxy"]

# The context name builders use (`kubectl --context default`): the same
# commands work in a ghost's run and on a builder's machine.
CONTEXT = "default"
SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
VAULT_ADDR = "http://vault.vault.svc.cluster.local:8200"
# The API server by name: the shell's pods have KUBERNETES_SERVICE_HOST blanked
# (lab-infra helm/business), and the name resolves through the shell's resolver.
API_SERVER = "https://kubernetes.default.svc.cluster.local"
# The step's output (a path, not a secret) that the writer's step passes on.
DIR_ENV = "AGENT_LAB_READ_DIR"
LOGIN_SECONDS = 20

PROMPT = """

## You can read the lab

This is a lab ticket, so this run can read the lab, and only read it:

- `kubectl --context default get|describe|logs ...`: the cluster's `view` role, every namespace, never a Secret's contents. Nothing you run can change the cluster.
- Vault, with `curl` (the shell has no Vault command line) and `$VAULT_TOKEN` against `$VAULT_ADDR/v1/...`: a `LIST` of the lab's entry names and their versions (its metadata), and the few entries the lab's `shell-lab-read` policy names. Never print a value you read.

Change the lab the usual way: a change to this repository's files (charts, values, Ansible), in your pull request. Say in it what you read and what it showed.
"""


def marked(labels, label: str) -> bool:
    """Is the issue labelled as a lab ticket? `labels`: GitHub's label
    objects or names."""
    if not label:
        return False
    for item in labels or ():
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name == label:
            return True
    return False


def vault_role(business: str) -> str:
    """`shell-lab-<business>`, the business's name as the lab writes it
    (lab-infra helm/business/businesses/<name>.yaml): lower case, words joined by `-`."""
    return "shell-lab-" + (re.sub(r"[^a-z0-9]+", "-", str(business or "").lower()).strip("-") or "business")


def kubeconfig(server: str, ca_file: str, token_file: str) -> str:
    """A kubeconfig with one cluster, one user (the pod's own token, read from
    its file each time, so a renewed token is used) and one context, `default`.
    JSON is YAML, and kubectl reads it."""
    return json.dumps({
        "apiVersion": "v1", "kind": "Config", "current-context": CONTEXT,
        "clusters": [{"name": "lab", "cluster": {"server": server, "certificate-authority": ca_file}}],
        "users": [{"name": "shell-lab", "user": {"tokenFile": token_file}}],
        "contexts": [{"name": CONTEXT, "context": {"cluster": "lab", "user": "shell-lab"}}],
    }, indent=2) + "\n"


def _host(addr: str) -> str:
    rest = addr.split("://", 1)[-1]
    return rest.split("/", 1)[0].rsplit(":", 1)[0].strip("[]")


def no_proxy(current: str, hosts) -> str:
    """NO_PROXY grown by `hosts`, each once, the rest kept in order."""
    have = [h for h in (current or "").split(",") if h.strip()]
    for host in hosts:
        if host and host not in have:
            have.append(host)
    return ",".join(have)


def _write(path: str, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


def login(addr: str, role: str, jwt: str, opener=urllib.request.urlopen) -> str:
    """A Vault token for `role` from the pod's ServiceAccount token. Direct,
    never through the egress proxy."""
    request = urllib.request.Request(f"{addr}/v1/auth/kubernetes/login", data=json.dumps({"role": role, "jwt": jwt}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with opener(request, timeout=LOGIN_SECONDS) as answer:
        body = json.loads(answer.read().decode("utf-8") or "{}")
    token = ((body.get("auth") or {}).get("client_token") or "") if isinstance(body, dict) else ""
    if not isinstance(token, str) or len(token) < 20:
        raise RuntimeError("Vault answered without a token")
    return token


def setup(environ, out_dir: str, role: str, sa_dir: str = SA_DIR, vault_addr: str = VAULT_ADDR, opener=None) -> list:
    """Write the kubeconfig and the Vault token under `out_dir`. Returns the
    problems (empty when both are there). The kubeconfig does not need Vault,
    so one can work without the other."""
    host, port = environ.get("KUBERNETES_SERVICE_HOST", ""), environ.get("KUBERNETES_SERVICE_PORT", "") or "443"
    token_file, ca_file = os.path.join(sa_dir, "token"), os.path.join(sa_dir, "ca.crt")
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    problems = []
    if not os.path.isfile(token_file) or not os.path.isfile(ca_file):
        return ["this runner has no ServiceAccount token: it is not a lab-read shell (lab-infra helm/business `shellLab`)"]
    if host:
        server = f"https://[{host}]:{port}" if ":" in host else f"https://{host}:{port}"
    else:
        server, host = API_SERVER, _host(API_SERVER)
    _write(os.path.join(out_dir, "kubeconfig"), kubeconfig(server, ca_file, token_file))
    try:
        with open(token_file, encoding="utf-8") as handle:
            jwt = handle.read().strip()
        token = login(vault_addr, role, jwt, opener or _direct_opener())
    except (OSError, ValueError, RuntimeError) as error:
        problems.append(f"Vault sign-in as {role} failed ({type(error).__name__}): kubectl still reads; the owner's step is "
                        "the shell-lab Vault step (docs/how-it-works.md, \"Lab tickets run as ghosts\")")
    else:
        _write(os.path.join(out_dir, "vault-token"), token)
    with open(os.path.join(out_dir, "hosts"), "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"api": host, "vault": vault_addr}) + "\n")
    return problems


def _direct_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def tools_env(environ) -> dict:
    """What the writer's tools get on a lab-read run (`DIR_ENV` set by the
    job), else nothing."""
    folder = environ.get(DIR_ENV, "")
    if not folder or not os.path.isfile(os.path.join(folder, "kubeconfig")):
        return {}
    try:
        with open(os.path.join(folder, "hosts"), encoding="utf-8") as handle:
            hosts = json.loads(handle.read())
    except (OSError, ValueError):
        hosts = {}
    vault = str(hosts.get("vault") or VAULT_ADDR)
    out = {"KUBECONFIG": os.path.join(folder, "kubeconfig"), "VAULT_ADDR": vault}
    try:
        with open(os.path.join(folder, "vault-token"), encoding="utf-8") as handle:
            out["VAULT_TOKEN"] = handle.read().strip()
    except OSError:
        pass
    skip = [str(hosts.get("api") or ""), _host(vault)]
    for name in ("NO_PROXY", "no_proxy"):
        out[name] = no_proxy(environ.get(name, ""), skip)
    return out


def main(argv) -> int:
    """`labread.py setup`, the agent job's step: LAB_READ_ROLE from the
    prepare job, the files under $RUNNER_TEMP/lab-read, the folder as the
    step's output `dir`."""
    if argv[1:] != ["setup"]:
        print("usage: labread.py setup", file=sys.stderr)
        return 2
    role = os.environ.get("LAB_READ_ROLE", "")
    if not role.startswith("shell-lab-"):
        print("::error::LAB_READ_ROLE is not a lab-read role", file=sys.stderr)
        return 1
    out_dir = os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "lab-read")
    problems = setup(os.environ, out_dir, role)
    for problem in problems:
        print(f"::warning::{problem}")
    if not os.path.isfile(os.path.join(out_dir, "kubeconfig")):
        return 1
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as handle:
        handle.write(f"dir={out_dir}\n")
    print(f"Lab read: kubectl --context {CONTEXT} (view)" + ("" if problems else f", Vault as {role}") + ".")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
