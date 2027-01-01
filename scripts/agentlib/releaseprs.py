"""Release pull requests that land on green checks alone (docs/how-it-works.md, "Release pull
requests"). Off until business.yml says `release_prs: {on: true, ...}`: who may land something is
the owner's to decide.

A repository's release schedule (`release_prs.repo`) opens two kinds of pull request that no ghost
and no builder writes:

  * the release PR (`release/vX.Y.Z[-rcN]`): the version in core/Cargo.toml and core/Cargo.lock,
    the notes (CHANGELOG.md, manual/src/whats-new.md) and the release manifest
    (tools/release/current.json). Merging it starts the repository's release, which tags and
    publishes;
  * a package bump (`packaging/<package>-X.Y.Z`, `release_prs.package`): the PKGBUILD's `_commit`,
    `pkgver`, `pkgrel` and `sha256sums`, moved to the release vX.Y.Z of `release_prs.source`.

One lands (merged directly, pinned to its head, never queued: its head contains the default
branch's tip, so the merge is exactly the tree that was checked) only when every one of these
holds, read again by Act right before:

  * it is a pull request in that repository from its own branch of exactly that shape, opened by
    one of `release_prs.logins`, against the default branch, not a draft, not held or stuck, and its main is at GitHub;
  * it changes exactly those files, none added, removed or renamed, and in them only those lines:
    a release PR's Cargo files only `version = "X.Y.Z"` lines of its own version, its notes files
    anything (they are the notes); a bump's PKGBUILD only the four lines, `pkgver` its version,
    `pkgrel=1`, and `_commit` the very commit the source's tag vX.Y.Z names;
  * every check on its head finished green, and GitHub says it merges cleanly.

Anything else stays with a reviewer: it waits on the person-merge lane with the reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import controlpaths, homes, mergequeue

ON_THE_FORGE = "its main lives on the lab's forge: a release pull request lands there, by its lane or a person"

__all__ = ["ReleasePrs", "parse", "kind_of", "content_refusal", "manifest_refusal", "listed", "plan_pull", "merge_message", "tag_commit_of",
           "file_at", "files_at", "modes_unchanged", "judge", "hunks", "RELEASE_FILES"]

_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
RELEASE_BRANCH = re.compile(r"^release/v(\d+\.\d+\.\d+)(?:-rc\d+)?$")
RELEASE_TITLE = re.compile(r"^release: v\d+\.\d+\.\d+(?:-rc\d+)?$")
VERSION_FILES = ("core/Cargo.toml", "core/Cargo.lock")
NOTES_FILES = ("CHANGELOG.md", "manual/src/whats-new.md", "tools/release/current.json")
RELEASE_FILES = frozenset(VERSION_FILES + NOTES_FILES)
# ASCII only, spaces only: a comment after `_commit` is printable ASCII (bash and Python agree on where it starts)
_BUMP_LINE = re.compile(r"^(_commit=[0-9a-f]{40}(?: +# [ -~]*)?|pkgver=\d+\.\d+\.\d+|pkgrel=\d+|sha256sums=\('[0-9a-f]{64}'\))$")


@dataclass(frozen=True)
class ReleasePrs:
    """business.yml `release_prs`."""
    logins: tuple[str, ...]
    repo: str
    package: str
    source: str
    on: bool = False
    # the keys the release tool writes in tools/release/current.json
    manifest_keys: tuple[str, ...] = ("version", "tag", "kind", "rc", "since", "date", "drafted_by", "model", "highlights")

    def bump_branch(self):
        return re.compile(r"^packaging/" + re.escape(self.package) + r"-(\d+\.\d+\.\d+)$")

    def bump_title(self):
        return re.compile(r"^" + re.escape(self.package) + r" \d+\.\d+\.\d+$")

    @property
    def bump_file(self) -> str:
        return f"packaging/{self.package}/PKGBUILD"


def parse(data) -> ReleasePrs | None:
    """`release_prs` from business.yml's data, or None when it is not there. Raises ValueError
    on a value out of shape."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("`release_prs` must be a mapping")
    unknown = set(data) - {"logins", "on", "repo", "package", "source", "manifest_keys"}
    if unknown:
        raise ValueError(f"`release_prs` has unknown keys: {', '.join(sorted(unknown))}")
    logins = data.get("logins")
    if not isinstance(logins, list) or not logins:
        raise ValueError("`release_prs.logins` must list at least one GitHub account")
    for login in logins:
        if not isinstance(login, str) or not _LOGIN.match(login) or login.endswith("[bot]"):
            raise ValueError(f"`release_prs.logins` entry out of shape: {login!r}")
    on = data.get("on", False)
    if not isinstance(on, bool):
        raise ValueError("`release_prs.on` must be true or false")
    names = {}
    for key in ("repo", "package", "source"):
        value = data.get(key)
        if not isinstance(value, str) or not _NAME.match(value):
            raise ValueError(f"`release_prs.{key}` must name a repository or package")
        names[key] = value
    keys = data.get("manifest_keys")
    if keys is not None and (not isinstance(keys, list) or not keys or not all(isinstance(k, str) and _NAME.match(k) for k in keys)):
        raise ValueError("`release_prs.manifest_keys` must list the release manifest's keys")
    extra = {"manifest_keys": tuple(keys)} if keys is not None else {}
    return ReleasePrs(tuple(logins), names["repo"], names["package"], names["source"], on, **extra)


def listed(settings: ReleasePrs | None, repo_name: str, login: str, title: str) -> bool:
    """Whether a pull request in the tick's lists is one to look at (its branch and files are
    read in plan_pull): switched on, the release repository, by one of the logins, titled as one
    of the two."""
    return bool(settings and settings.on and repo_name == settings.repo and login in settings.logins
                and (RELEASE_TITLE.match(title or "") or settings.bump_title().match(title or "")))


def kind_of(settings: ReleasePrs, repo_name: str, ref: str) -> tuple[str, str] | None:
    """("release" | "bump", "X.Y.Z") for a branch of either shape in the release repository, else None."""
    if repo_name != settings.repo:
        return None
    m = RELEASE_BRANCH.match(ref or "")
    if m:
        return "release", m.group(1)
    m = settings.bump_branch().match(ref or "")
    if m:
        return "bump", m.group(1)
    return None


# A line a patch may carry: no carriage return, vertical tab, form feed or other line separator
# that would hide more on one "line" (str.splitlines treats them as breaks).
_HIDDEN = re.compile(r"[\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")
_VERSION_LINE = re.compile(r'^version = "(\d+\.\d+\.\d+)"$')


def changed_lines(patch: str) -> list[tuple[str, str]] | None:
    """(+ or -, the line) for each changed line of GitHub's patch of one file (which has no file
    headers, so a line starting `+++` or `---` is a change too), or None when a line hides
    another behind a separator only some readers break on."""
    if _HIDDEN.search(patch or ""):
        return None
    out = []
    for line in (patch or "").split("\n"):
        if line.startswith("@@") or line.startswith("\\ No newline"):
            continue
        if line[:1] in ("+", "-"):
            out.append((line[0], line[1:]))
    return out


def hunks(patch: str) -> list[list[tuple[str, str]]] | None:
    """Each hunk's lines, (" " | "+" | "-", the line), or None when a line hides another."""
    if _HIDDEN.search(patch or ""):
        return None
    out: list = []
    for line in (patch or "").split("\n"):
        if line.startswith("@@"):
            out.append([])
        elif out and line[:1] in (" ", "+", "-"):
            out[-1].append((line[0], line[1:]))
    return out


def _lock_blocks(text: str) -> dict:
    """Cargo.lock's packages: {name: [their lines]} (a name twice keeps every block's lines)."""
    out: dict = {}
    for block in (text or "").split("[[package]]")[1:]:
        lines = [line.strip() for line in block.strip().split("\n")]
        name = next((line.split("=", 1)[1].strip().strip('"') for line in lines if line.startswith("name = ")), "")
        out.setdefault(name, []).extend(lines)
    return out


def _version_refusal(f: dict, version: str, lock_at_head: str | None = None) -> str:
    """'' when a Cargo file changes only the project's own version, from one older one to
    `version`: in Cargo.toml the line under `[workspace.package]` or `[package]`; in Cargo.lock
    the line of a `[[package]]` that has no `source` (a crate of this workspace, never a
    dependency's), each a `-` then a `+` in place."""
    found = hunks(f["patch"])
    if found is None:
        return f"{f['filename']}'s diff hides a line behind a separator"
    lock = f["filename"].endswith("Cargo.lock")
    old = set()
    pairs = 0
    for hunk in found:
        i = 0
        while i < len(hunk):
            sign, text = hunk[i]
            if sign == " ":
                i += 1
                continue
            nxt = hunk[i + 1] if i + 1 < len(hunk) else None
            m_old, m_new = _VERSION_LINE.match(text), _VERSION_LINE.match(nxt[1]) if nxt else None
            if sign != "-" or not m_old or not nxt or nxt[0] != "+" or not m_new or m_new.group(1) != version:
                return f"{f['filename']} changes a line that isn't its own version moved to {version}: {text.strip()[:80]!r}"
            before = [t for s, t in hunk[:i] if s == " "]
            after = [t for s, t in hunk[i + 2:] if s == " "]
            if lock:
                if not before or not before[-1].startswith('name = "'):
                    return f"{f['filename']} moves a version that isn't one of this workspace's crates"
                # the whole package as it lands: one block, this version, and no `source` (a dependency has one)
                crate = before[-1].split("=", 1)[1].strip().strip('"')
                block = _lock_blocks(lock_at_head).get(crate) if lock_at_head is not None else None
                if block is None or any(line.startswith("source") for line in block) or block.count(f'version = "{version}"') != 1 \
                        or sum(1 for line in block if line.startswith("name = ")) != 1:
                    return f"{f['filename']} moves the version of {crate}, which isn't one of this workspace's crates as Cargo.lock at the head says"
            elif not before or before[-1] not in ("[workspace.package]", "[package]"):
                return f"{f['filename']} moves a version that isn't the package's own"
            old.add(m_old.group(1))
            pairs += 1
            i += 2
    if not pairs or len(old) != 1:
        return f"{f['filename']} doesn't move one version to {version}"
    (was,) = old
    if tuple(map(int, was.split("."))) >= tuple(map(int, version.split("."))):
        return f"{f['filename']} moves {was} to {version}, not to a newer version"
    return ""


def manifest_refusal(text: str | None, version: str, tag: str, keys=ReleasePrs.manifest_keys) -> str:
    """'' when the release manifest at the head is the release tool's, for this version and tag."""
    import json
    if not text:
        return "tools/release/current.json at its head could not be read"
    try:
        data = json.loads(text)
    except ValueError:
        return "tools/release/current.json isn't JSON"
    if not isinstance(data, dict) or set(data) - set(keys):
        return f"tools/release/current.json has keys a release doesn't write: {', '.join(sorted(set(data) - set(keys))[:4]) if isinstance(data, dict) else 'not a mapping'}"
    if data.get("version") != version or data.get("tag") != tag:
        return f"tools/release/current.json says {data.get('tag')!r} ({data.get('version')!r}), not {tag} as its branch does"
    return ""


def content_refusal(kind: str, version: str, files: list | None, tag_commit: str = "", bump_file: str = "",
                    manifest: str | None = None, tag: str = "", keys=ReleasePrs.manifest_keys, pkgbuild: str | None = None,
                    lock: str | None = None) -> str:
    """'' when the pull request changes exactly what its kind may, else why it stays with a
    reviewer. files: GitHub's list of the pull request's files ({filename, status, patch});
    manifest: a release's tools/release/current.json at the head; tag: its branch's tag."""
    if not isinstance(files, list) or not files:
        return "its files could not be read"
    names = []
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("filename"), str):
            return "a changed file out of shape"
        if f.get("status") != "modified" or f.get("previous_filename"):
            return f"{f['filename']} is {f.get('status') or 'changed'}, not only modified"
        if not isinstance(f.get("patch"), str) or not f["patch"]:
            return f"{f['filename']}'s diff could not be read (too large, or binary)"
        names.append(f["filename"])
    if len(set(names)) != len(names):
        return "a file is listed twice"
    if kind == "release":
        extra = sorted(set(names) - RELEASE_FILES)
        if extra:
            return f"it changes more than a release's files: {', '.join(extra[:4])}"
        missing = sorted(RELEASE_FILES - set(names))
        if missing:
            return f"it doesn't change {', '.join(missing)}, as every release commit does"
        for f in files:
            if f["filename"] in VERSION_FILES:
                why = _version_refusal(f, version, lock)
                if why:
                    return why
            elif changed_lines(f["patch"]) is None:
                return f"{f['filename']}'s diff hides a line behind a separator"
        return manifest_refusal(manifest, version, tag, keys)
    if kind == "bump":
        if not bump_file or names != [bump_file]:
            return f"a bump changes only {bump_file or 'its PKGBUILD'}, not {', '.join(sorted(names)[:4])}"
        lines = changed_lines(files[0]["patch"])
        if lines is None:
            return "the PKGBUILD's diff hides a line behind a separator"
        added, removed = {}, {}
        for sign, text in lines:
            if not text.isascii() or not _BUMP_LINE.match(text):
                return f"the PKGBUILD changes a line that isn't the version, commit, checksum or release: {text.strip()[:80]!r}"
            key, value = text.split("=", 1)
            side = added if sign == "+" else removed
            if key in side:
                return f"the PKGBUILD sets {key} twice"
            side[key] = value.split(" ")[0]
        # in place: each changed line a `-` followed at once by the `+` of the same key
        # in place: each run of changed lines removes some keys and adds the same keys, in the same
        # order (git lists a run's removed lines, then its added ones)
        for hunk in hunks(files[0]["patch"]) or []:
            run: list = []
            for sign, text in hunk + [(" ", "")]:
                if sign != " ":
                    run.append((sign, text))
                    continue
                if run:
                    gone = [t.split("=", 1)[0] for s_, t in run if s_ == "-"]
                    came = [t.split("=", 1)[0] for s_, t in run if s_ == "+"]
                    signs = "".join(s_ for s_, _ in run)
                    if gone != came or signs != "-" * len(gone) + "+" * len(came):
                        return "the PKGBUILD's lines aren't each replaced in place (the same keys removed and added, in order)"
                    run = []
        must = {"_commit", "pkgver", "sha256sums"}
        if not must <= set(added) or set(added) != set(removed) or set(added) - (must | {"pkgrel"}):
            return f"the PKGBUILD changes {', '.join(sorted(set(added) | set(removed)))}: a bump moves _commit, pkgver and sha256sums (and pkgrel, back to 1), each once"
        if added["pkgver"] != version:
            return f"pkgver is {added['pkgver']!r}, not {version!r} as its branch says"
        if not re.fullmatch(r"\d+\.\d+\.\d+", removed["pkgver"]) \
                or tuple(map(int, removed["pkgver"].split("."))) >= tuple(map(int, version.split("."))):
            return f"pkgver moves {removed['pkgver']} to {version}, not to a newer version"
        if added.get("pkgrel", "1") != "1":
            return f"pkgrel is {added['pkgrel']!r}, not 1 for a new version"
        if not tag_commit:
            return f"the source's tag v{version} could not be read"
        if added["_commit"] != tag_commit:
            return f"_commit is {added['_commit'][:12]}, not {tag_commit[:12]}, the commit the source's tag v{version} names"
        if added["sha256sums"] == removed["sha256sums"]:
            return "the checksum didn't change with the commit"
        # the file as it will land: its one pkgver, pkgrel and _commit lines say so
        if pkgbuild is None:
            return "the PKGBUILD at its head could not be read"
        lines_at = [line for line in pkgbuild.split("\n") if re.match(r"^\s*(pkgver|pkgrel|_commit)=", line)]
        values = {line.strip().split("=", 1)[0]: line.strip().split("=", 1)[1].split(" ")[0] for line in lines_at}
        if len(lines_at) != 3 or values != {"pkgver": version, "pkgrel": "1", "_commit": tag_commit}:
            return "the PKGBUILD at its head doesn't say exactly that version, release 1 and commit, once each"
        # at the top level, before any function: where makepkg reads them before the source is fetched
        first_function = next((i for i, line in enumerate(pkgbuild.split("\n"))
                               if "{" in line or re.match(r"^\s*(function\s|[A-Za-z_][A-Za-z0-9_]*\s*\(\))", line)), None)
        for line in lines_at:
            index = pkgbuild.split("\n").index(line)
            if line != line.lstrip() or (first_function is not None and index > first_function):
                return "the PKGBUILD at its head sets the version or commit inside a function, not at the top"
        return ""
    return "not a release or bump pull request"


def merge_message(kind: str, login: str, sha: str, queue: bool) -> str:
    what = "release pull request" if kind == "release" else "package bump"
    how = "by the merge queue when every check on the default branch with it was green" if queue else "by the system when every check was green"
    return (f"A {what} opened by {login}, its content checked at {sha[:12]} (only the version and notes, or the PKGBUILD "
            f"moved to the tagged release), merged {how}.")


def tag_commit_of(gh, org: str, source: str, version: str) -> str:
    """The commit the source repository's tag vX.Y.Z names (a tag, never a branch of that name;
    an annotated tag peeled to its commit), or ''."""
    try:
        ref = gh.get(f"repos/{org}/{source}/git/ref/tags/v{version}") or {}
        obj = ref.get("object") or {}
        for _ in range(3):
            if obj.get("type") == "commit":
                return str(obj.get("sha") or "")
            if obj.get("type") != "tag":
                return ""
            obj = (gh.get(f"repos/{org}/{source}/git/tags/{obj.get('sha')}") or {}).get("object") or {}
        return ""
    except Exception:  # noqa: BLE001 - unread means the bump waits for a reviewer
        return ""


def file_at(gh, org: str, repo: str, path: str, sha: str) -> str | None:
    """A file at `sha`, or None."""
    import base64
    try:
        got = gh.get(f"repos/{org}/{repo}/contents/{path}", ref=sha) or {}
        return base64.b64decode(got.get("content") or "").decode("utf-8")
    except Exception:  # noqa: BLE001 - unread means it waits for a reviewer
        return None


def modes_unchanged(gh, org: str, repo: str, base: str, sha: str, paths) -> str:
    """'' when each path's file mode is the same at `sha` as at the commit `base` (the merge base the
    files were compared with; a patch doesn't show a mode change, and an executable bit is a
    change), else why."""
    import posixpath
    for path in paths:
        folder, name = posixpath.split(path)
        modes = []
        for ref in (base, sha):
            try:
                tree = gh.get(f"repos/{org}/{repo}/git/trees/{ref}:{folder}") or {}
            except Exception:  # noqa: BLE001 - unread means it waits for a reviewer
                return f"{path}'s mode could not be read"
            modes.append(next((e.get("mode") for e in tree.get("tree") or [] if e.get("path") == name), None))
        if modes[0] is None or modes[0] != modes[1]:
            return f"{path}'s mode changes ({modes[0]} to {modes[1]})"
    return ""


def files_at(gh, org: str, repo: str, base: str, sha: str) -> tuple[list | None, str, str]:
    """(the files `sha` changes against the default branch `base`, '', the merge base they were
    read against) or (None, why, ''). GitHub's
    compare, pinned to that commit. The head must contain the default branch's tip (behind by
    none): what is checked is then exactly what lands, never a merge with changes made since."""
    try:
        got = gh.get(f"repos/{org}/{repo}/compare/{base}...{sha}") or {}
    except Exception:  # noqa: BLE001 - unread means it waits for a reviewer
        return None, "its files could not be read", ""
    if got.get("behind_by") != 0:
        return None, f"it is behind `{base}` by {got.get('behind_by')}: rebased onto it first, so what is checked is what lands", ""
    files = got.get("files")
    against = str((got.get("merge_base_commit") or {}).get("sha") or "")
    if not isinstance(files, list) or len(files) >= 300 or not against:
        return None, "its files could not be read whole", ""
    return files, "", against


def judge(gh, org: str, settings: ReleasePrs, repo: str, number: int, sha: str, kind: str, version: str, ref: str, base: str,
          against: list | None = None, persons=()) -> str:
    """content_refusal with everything it needs read from GitHub: the planner and Act call this one.
    `against`, when given, receives the default branch's commit the content was checked against.
    `persons`: the repository's files that a person merges (config.py `person_files`), also when a release changes one."""
    files, why, merge_base = files_at(gh, org, repo, base, sha)
    if why:
        return why
    if against is not None:
        against.append(merge_base)
    if isinstance(files, list):
        for f in files:
            why = controlpaths.person_there(persons, f.get("filename") if isinstance(f, dict) else None)
            if why:
                return why
        # against the very commit the files were compared with, never the branch name, which can move meanwhile
        why = modes_unchanged(gh, org, repo, merge_base, sha, [f.get("filename") for f in files if isinstance(f, dict)])
        if why:
            return why
    if kind == "bump":
        return content_refusal(kind, version, files, tag_commit_of(gh, org, settings.source, version), settings.bump_file,
                               pkgbuild=file_at(gh, org, repo, settings.bump_file, sha))
    tag = ref.split("/", 1)[1] if "/" in ref else ""
    return content_refusal(kind, version, files, manifest=file_at(gh, org, repo, "tools/release/current.json", sha), tag=tag,
                           keys=settings.manifest_keys, lock=file_at(gh, org, repo, "core/Cargo.lock", sha))


def plan_pull(p, repo: dict, item: dict) -> None:
    """The planner's step for one release or bump pull request (`p` is the planner)."""
    from .planner import _labels, commit_state  # the planner imports this module; read at call time

    settings = p.cfg.release_prs
    name, number = repo["name"], item["number"]
    labels = _labels(item)
    pull = p.gh.pull(p.org, name, number)
    head, base = pull.get("head") or {}, pull.get("base") or {}
    login = (pull.get("user") or {}).get("login") or ""
    if settings is None or not settings.on or login not in settings.logins:
        return
    if (head.get("repo") or {}).get("full_name") != (base.get("repo") or {}).get("full_name"):
        p.wait(name, number, "person-merge", "a release pull request from another repository: a reviewer merges it")
        return
    found = kind_of(settings, name, head.get("ref") or "")
    if found is None:
        p.wait(name, number, "person-merge", f"`{head.get('ref')}` isn't a release or bump branch: a reviewer merges it")
        return
    kind, version = found
    default = repo.get("default_branch") or ""
    if base.get("ref") != default or pull.get("draft"):
        p.wait(name, number, "person-merge", "a draft, or not against the default branch: a reviewer merges it")
        return
    if homes.on_forge(p.gh, name):
        p.wait(name, number, "person-merge", ON_THE_FORGE)
        return
    held = controlpaths.held(labels, set())
    if held:
        p.wait(name, number, "person-merge", held)
        return
    if p.cfg.label("stuck") in labels:
        p.wait(name, number, "stuck", f"labelled `{p.cfg.label('stuck')}`")
        return
    sha = head.get("sha") or ""
    if mergequeue.LABEL in labels:
        p.wait(name, number, "merge", f"in the merge queue at {sha[:12]}")
        return
    state, failed, pending = commit_state(p.gh, p.org, name, sha, default, number)
    if state != "success":
        p.wait(name, number, "checks", f"checks {state} on {sha[:12]}: {', '.join((failed or pending)[:5]) or 'none yet'}")
        return
    if pull.get("mergeable") is False:
        p.wait(name, number, "person-merge", f"conflicts with `{default}`: a reviewer looks")
        return
    why = judge(p.gh, p.org, settings, name, number, sha, kind, version, head.get("ref") or "", default, persons=p.cfg.person_files(name))
    if why:
        p.wait(name, number, "person-merge", f"green at {sha[:12]}, and it stays with a reviewer: {why}")
        return
    # Merged directly, never queued: the head contains main's tip, so the merge lands exactly the tree
    # that was checked and its checks are that tree's; a queue would merge later onto another main.
    queue = False
    p.act("release_merge", f"a {kind} for {version}, its content only what that may change, every check green at {sha[:12]}",
          repo=name, pr=number, sha=sha, base=default, queue=queue, method="squash", title=pull.get("title") or "", kind=kind)
