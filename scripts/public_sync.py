"""Keep the public template released (docs/public-tree.md, "Releasing it").

A business that publishes its engine as a public template names where in
`data/public-release.json`, its own file, never published:

    {"public_repo": "<public template>",
     "identity": {"name": "<project name>", "email": "<project>@users.noreply.github.com"},
     "catalog": {"repo": "<operating system>", "branch": "main", "path": "<path>/channel.json"}}

Without that file every step says so and does nothing, so a copy of the
engine (which has no `data/`) never publishes anything.

    public_sync.py resolve   the two repositories, as step outputs (`public_repo`, `catalog_repo`)
    public_sync.py sync      build the public tree from this commit; when it differs from the public
                             repository's default branch, push it to one branch (`engine-sync`) and open
                             its pull request, or leave the open one updated by the push
    public_sync.py catalog   when the public repository's newest release is not in the catalog, open one
                             pull request in the catalog's repository that adds it

Nothing here merges or releases: the public repository's own release
workflow cuts a release when an engine change lands on its default branch,
after its merge gate, and the catalog's pull request waits for its own.
Standard library only.
"""

from __future__ import annotations

import json
import locale
import os
import re
import subprocess
import sys
import tempfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from agentlib import controlpaths, gitremote  # noqa: E402

SETTINGS = "data/public-release.json"
SYNC_BRANCH = "engine-sync"
SYNC_TITLE = "Engine sync"
# GitHub refuses a push that touches a workflow file from a token without the
# `workflows` permission, which the App does not have (docs/security.md), so the
# sync leaves those (controlpaths.workflow_file) as the public repository has
# them and names them for a person.
HELD_SHOWN = 40
FIELDS = {"version", "repository", "archive_url", "archive_sha256", "source_commit", "images"}
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
MAX_CHANNEL = 64 * 1024


class SyncError(Exception):
    pass


def settings(root: str = ROOT) -> dict | None:
    """The business's publishing settings, or None when it publishes nothing."""
    path = os.path.join(root, SETTINGS)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not _NAME.fullmatch(str(data.get("public_repo") or "")):
        raise SyncError(f"{SETTINGS}: `public_repo` must be a repository's name")
    identity = data.get("identity") or {}
    # The public repository's commits: a project identity, never a person's.
    if not isinstance(identity, dict) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}", str(identity.get("name") or "")) \
            or not re.fullmatch(r"[A-Za-z0-9._+-]+@users\.noreply\.github\.com", str(identity.get("email") or "")):
        raise SyncError(f"{SETTINGS}: `identity` needs a project `name` and a GitHub no-reply `email`")
    catalog = data.get("catalog") or {}
    if not isinstance(catalog, dict):
        raise SyncError(f"{SETTINGS}: `catalog` must be a mapping")
    if catalog and (not _NAME.fullmatch(str(catalog.get("repo") or "")) or not _NAME.fullmatch(str(catalog.get("branch") or ""))
                    or not re.fullmatch(r"[A-Za-z0-9_./-]+\.json", str(catalog.get("path") or "")) or ".." in str(catalog.get("path"))):
        raise SyncError(f"{SETTINGS}: `catalog` needs `repo`, `branch` and a `.json` `path`")
    return {"public_repo": data["public_repo"], "identity": (identity["name"], identity["email"]), "catalog": catalog or None}


def check_entry(entry: dict) -> dict:
    """One release of a channel, held to the shape the catalog's reader
    takes (the operating system's fleet setup, `catalog()`): anything else is refused
    here rather than breaking the operating system's setup."""
    if not isinstance(entry, dict) or set(entry) != FIELDS:
        raise SyncError("a release entry must have exactly " + ", ".join(sorted(FIELDS)))
    if not _VERSION.fullmatch(str(entry["version"])):
        raise SyncError(f"release version {entry['version']!r} is not major.minor.patch")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(entry["repository"])):
        raise SyncError("release repository must be owner/name")
    if not re.fullmatch(r"[a-f0-9]{64}", str(entry["archive_sha256"])) or not re.fullmatch(r"[a-f0-9]{40}", str(entry["source_commit"])):
        raise SyncError("release archive_sha256 and source_commit must be full hashes")
    if not str(entry["archive_url"]).startswith(f"https://github.com/{entry['repository']}/releases/download/v{entry['version']}/"):
        raise SyncError("release archive_url must be the release's own download")
    images = entry["images"]
    if not isinstance(images, dict) or set(images) != {"broker", "sessions"} or any(
            not re.fullmatch(r"ghcr\.io/[a-z0-9_./:-]+@sha256:[a-f0-9]{64}", str(image)) for image in images.values()):
        raise SyncError("release images must be the broker and sessions images by digest")
    return entry


def merge_catalog(catalog_text: str, channel: dict) -> tuple[str | None, str]:
    """(the catalog with the release added, its version), or (None, version)
    when the catalog already lists it. `channel` is the release's own
    channel.json, one release."""
    data = json.loads(catalog_text)
    if not isinstance(data, dict) or set(data) != {"schema", "releases"} or not isinstance(data["schema"], str) or not isinstance(data["releases"], list):
        raise SyncError("the catalog is not a release channel")
    if not isinstance(channel, dict) or channel.get("schema") != data["schema"] or not isinstance(channel.get("releases"), list) or len(channel["releases"]) != 1:
        raise SyncError("the release's channel.json must be the catalog's schema and hold exactly one release")
    entry = check_entry(channel["releases"][0])
    if any(isinstance(old, dict) and old.get("version") == entry["version"] for old in data["releases"]):
        return None, entry["version"]
    data["releases"].append(entry)
    return json.dumps(data, indent=2) + "\n", entry["version"]


def git_env(token: str) -> dict:
    """git's environment with the token for GitHub alone (agentlib/gitremote.py),
    never in a URL or an argument, so no log or process list shows it."""
    (setting, value), shown = gitremote.sign_in(token)
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": setting, "GIT_CONFIG_VALUE_1": value, **shown}


def _git(args: list, cwd: str, env: dict, token: str = "") -> str:
    """git's output; when git fails, a SyncError carrying git's own error
    text (the remote's refusal of a push, say), so the run's log shows why.
    The token and its header value are blanked out of that text, each
    whole even where one holds the other, and '::' and '##[' are broken
    up so no workflow command in git's text reaches the runner: the
    runner acts on a legacy '##[command]' anywhere in a line, not only at
    its start. Output is read as
    bytes: a success decodes strictly as before, a failure tolerantly, so
    bytes a refusing remote sends that the runner's encoding cannot read
    never hide the refusal."""
    result = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True)
    encoding = locale.getpreferredencoding(False)
    if result.returncode == 0:
        return result.stdout.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
    said = (result.stderr.decode(encoding, errors="replace").strip() or result.stdout.decode(encoding, errors="replace").strip()
            or "git printed nothing")
    spans = []
    for secret in (token, env.get("GIT_CONFIG_VALUE_0", "").removeprefix("AUTHORIZATION: basic ")):
        start = said.find(secret) if secret else -1
        while start >= 0:
            spans.append((start, start + len(secret)))
            start = said.find(secret, start + 1)
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    for start, end in reversed(merged):
        said = said[:start] + "***" + said[end:]
    while "::" in said:
        said = said.replace("::", ": :")
    while "##[" in said:
        said = said.replace("##[", "## [")
    lines = " | ".join(line.strip() for line in said.splitlines() if line.strip())
    verb = next((arg for i, arg in enumerate(args) if not arg.startswith("-") and (i == 0 or args[i - 1] != "-c")), "")
    raise SyncError(f"git {verb} failed (exit {result.returncode}): {lines}")


def build(public: str, check: bool) -> int:
    """public_tree.py build over the public checkout at this commit: its exit status."""
    args = [sys.executable, os.path.join(HERE, "public_tree.py"), "build", "--public", public, "--ref", "HEAD"] + (["--check"] if check else [])
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    for line in (result.stdout + result.stderr).splitlines():
        if not re.match(r"(add|change|remove) ", line):
            print(line)
    return result.returncode


def sync(gh, org: str, cfg: dict, token: str, work: str, remote: str | None = None) -> str:
    """Bring the public repository's sync branch to this commit's public tree.
    Returns what it did, in words."""
    repo = cfg["public_repo"]
    env = git_env(token)
    public = os.path.join(work, "public")
    subprocess.run(["git", "clone", "--quiet", "--depth", "1", remote or f"https://github.com/{org}/{repo}.git", public], env=env, check=True)
    status = build(public, check=True)
    if status == 0:
        return f"{repo} already holds this commit's public tree: nothing to sync"
    if status != 3:
        raise SyncError(f"the public build stopped (exit {status}): nothing was pushed")
    if build(public, check=False) != 0:
        raise SyncError("the public build did not write the tree: nothing was pushed")
    _git(["checkout", "--quiet", "-B", SYNC_BRANCH], public, env, token)
    _git(["add", "--all"], public, env, token)
    held = [path for path in staged(public, env, token) if controlpaths.workflow_file(path)]
    if held:
        _git(["reset", "--quiet", "HEAD", "--", *held], public, env, token)
    note = ("\n" + held_note(held)) if held else ""
    changed = len(staged(public, env, token))
    if not changed:
        return f"{repo} differs from this commit's public tree only in workflow files: nothing was pushed{note}"
    name, email = cfg["identity"]
    _git(["-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "--quiet", "-m", SYNC_TITLE], public, env, token)
    _git(["push", "--quiet", "--force", "origin", SYNC_BRANCH], public, env, token)
    if any(p.get("state") == "open" for p in gh.pulls_for_branch(org, repo, SYNC_BRANCH, state="open")):
        return f"updated the open sync pull request in {repo} ({changed} path(s)){note}"
    base = (gh.get(f"repos/{org}/{repo}") or {}).get("default_branch") or "main"
    body = (f"The engine's public tree, regenerated ({changed} path(s) differ). Generated, never edited by hand: a change belongs in the "
            "engine. Merging it lets this repository's release workflow cut the next patch release.")
    if held:
        body += ("\n\nNot in this pull request: GitHub lets the engine's App write no workflow file, so these stay as they are here "
                 "until a person brings them to the engine's version:\n\n" + "".join(f"- `{path}`\n" for path in held))
    pull = gh.create_pull(org, repo, SYNC_TITLE, body, SYNC_BRANCH, base)
    return f"opened {repo}#{pull.get('number')} ({changed} path(s)){note}"


def staged(public: str, env: dict, token: str) -> list:
    """The paths staged against HEAD in the public checkout (a move as its two paths)."""
    said = _git(["diff", "--cached", "--name-only", "--no-renames", "-z"], public, env, token)
    return sorted(path for path in said.split("\0") if path)


def held_note(held: list) -> str:
    """The run's warning for the workflow files the sync left as the public repository has them."""
    shown = ", ".join(held[:HELD_SHOWN]) + (f" and {len(held) - HELD_SHOWN} more" if len(held) > HELD_SHOWN else "")
    return (f"::warning::GitHub lets the App write no workflow file, so {len(held)} workflow file(s) of the public tree stay as the "
            f"public repository has them until a person brings them to the engine's version: {shown}")


def fetch_channel(url: str) -> dict:
    if not url.startswith("https://github.com/"):
        raise SyncError("the release's channel.json is not a GitHub release download")
    with urllib.request.urlopen(url, timeout=60) as response:
        data = response.read(MAX_CHANNEL + 1)
    if len(data) > MAX_CHANNEL:
        raise SyncError("the release's channel.json is too large")
    return json.loads(data)


def catalog(gh, org: str, cfg: dict, fetch=fetch_channel) -> str:
    """Offer the public repository's newest release to the catalog, once."""
    where = cfg["catalog"]
    if not where:
        return "no catalog named: nothing to offer"
    releases = [r for r in gh.releases(org, cfg["public_repo"]) if not r.get("draft") and not r.get("prerelease")]
    if not releases:
        return f"{cfg['public_repo']} has no release yet"
    newest = releases[0]
    asset = next((a for a in newest.get("assets") or [] if a.get("name") == "channel.json"), None)
    if asset is None:
        raise SyncError(f"{cfg['public_repo']} {newest.get('tag_name')} has no channel.json")
    text, sha = gh.file_text(org, where["repo"], where["path"], where["branch"])
    if text is None:
        raise SyncError(f"{where['repo']} has no {where['path']} on {where['branch']}")
    merged, version = merge_catalog(text, fetch(asset["browser_download_url"]))
    if merged is None:
        return f"{where['repo']} already lists {version}"
    branch = f"{cfg['public_repo']}-{version}"
    if gh.pulls_for_branch(org, where["repo"], branch):
        return f"{where['repo']} already has a pull request for {version}"
    if gh.branch_sha(org, where["repo"], branch) is None:
        gh.create_branch(org, where["repo"], branch, gh.branch_sha(org, where["repo"], where["branch"]))
    gh.put_file(org, where["repo"], where["path"], branch, merged, f"fleet runtime: {cfg['public_repo']} {version} in the release catalog", sha)
    body = (f"Adds {cfg['public_repo']} {version} ({newest.get('html_url')}) to the release catalog, so new fleets can take it. "
            "The entry is the release's own channel.json: its archive hash, source commit and signed images.")
    pull = gh.create_pull(org, where["repo"], f"fleet runtime: {cfg['public_repo']} {version} in the release catalog", body, branch, where["branch"])
    return f"opened {where['repo']}#{pull.get('number')} for {version}"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    command = argv[0] if argv else ""
    if command not in ("resolve", "sync", "catalog"):
        print("usage: public_sync.py resolve | sync | catalog")
        return 2
    try:
        cfg = settings()
    except (SyncError, ValueError) as error:
        print(f"::error::{error}")
        return 1
    if cfg is None:
        print(f"No {SETTINGS}: this business publishes no public template.")
        if command == "resolve":
            from agentlib import runtime
            runtime.set_output("public_repo", "")
            runtime.set_output("catalog_repo", "")
        return 0
    if command == "resolve":
        from agentlib import runtime
        runtime.set_output("public_repo", cfg["public_repo"])
        runtime.set_output("catalog_repo", (cfg["catalog"] or {}).get("repo", ""))
        return 0
    from agentlib import config
    from agentlib.github import GitHub
    token = os.environ["GH_TOKEN"]
    org = config.load().org
    try:
        if command == "sync":
            with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as work:
                print(sync(GitHub(token), org, cfg, token, work))
        else:
            print(catalog(GitHub(token), org, cfg))
    except (SyncError, subprocess.CalledProcessError) as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
