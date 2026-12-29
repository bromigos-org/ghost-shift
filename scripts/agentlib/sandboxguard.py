"""The sandbox guard (house rule `targeted-checks`; docs/how-it-works.md,
"Targeted checks in the sandbox"; ticket 1364, control#1286).

A ghost runs the checks for what it changed: the type check, the lint and
the tests that cover its files. Full builds, end-to-end tests and ISO,
package and container image builds run in CI on the pushed branch. They are
the sandbox's memory peaks and its longest commands, and a run that starts
one burns its time and its plan's allowance on what CI does anyway.

The work run puts a folder of small shims first on the writer's PATH
(`install`, `path_with`), one per program that starts such a build (npm,
pnpm, yarn, bun, npx, next, vite, playwright, cypress, cargo, flutter,
docker, podman, buildah, makepkg, mkarchiso, gradle, make and the like).
Each shim runs this file: `refusal` reads the command, and a full build
is refused with a line that says CI runs it and what to run instead (exit
REFUSED); anything else runs the real program, found on PATH after the
shims, with the shims taken off PATH so a test script's own steps are
never judged. Each refusal is one line in the folder's `refused.log`, the
program and the kind only (never an argument: one can carry a token), which
the run counts for its record (`refusals`).

It works for every writer (Claude Code, Codex, OpenCode): it is only PATH.
It does not see a build started by a path (`./node_modules/.bin/next build`,
`bash iso/build.sh`): the house rule covers those, and the run's memory line
shows what slipped through. A person at the wheel runs the real program by
its full path.

Standard library only; run as a script by the shims (`python3 -I`).
"""

from __future__ import annotations

import os
import re
import sys

__all__ = ["refusal", "install", "path_with", "refusals", "PROGRAMS", "REFUSED", "LOG"]

REFUSED = 3
LOG = "refused.log"

FULL = "a full build"
E2E = "an end-to-end test run"
PACKAGE = "a package build"
ISO = "an ISO build"
IMAGE = "a container image build"

# A package manager's script names that are a full build or end-to-end tests.
_BUILD_SCRIPT = re.compile(r"^(build|build:(all|prod|production|release|web|app|site)|export)$")
_E2E_SCRIPT = re.compile(r"^(e2e|e2e:.+|test:e2e|test:e2e:.+|playwright|playwright:.+|cypress|cypress:.+)$")
_PACKAGE_SCRIPT = re.compile(r"^(package|package:.+|dist|dist:.+|tauri:build)$")
# Options of the package managers that take a value as the next word.
_VALUED = {"--filter", "-F", "--dir", "-C", "--prefix", "--workspace", "-w", "--cwd", "--config", "--reporter", "--loglevel", "--registry"}
# The commands of pnpm, yarn and bun that are not a script's name.
_BUILTINS = {"install", "i", "add", "remove", "rm", "uninstall", "update", "up", "upgrade", "ci", "test", "t", "lint", "why", "list", "ls",
             "outdated", "audit", "info", "view", "init", "create", "link", "unlink", "store", "config", "cache", "help", "version", "--version",
             "env", "setup", "patch", "fetch", "prune", "rebuild", "dedupe", "licenses", "pm", "x", "typecheck", "check", "format", "fmt", "tsc"}
_MAKE_TARGETS = re.compile(r"^(release|release-.+|package|packages|pkg|dist|image|images|docker|e2e|e2e-.+|test-e2e)$")


def _positionals(args: list[str]) -> list[str]:
    """The words of a package manager's command that are not options (and
    not an option's value), up to `--`."""
    out, skip = [], False
    for word in args:
        if word == "--":
            break
        if skip:
            skip = False
            continue
        if word.startswith("-"):
            skip = word in _VALUED
            continue
        out.append(word)
    return out


def _after(args: list[str], word: str) -> list[str]:
    return args[args.index(word) + 1:] if word in args else []


def _script(name: str) -> str:
    if _E2E_SCRIPT.match(name):
        return E2E
    if _BUILD_SCRIPT.match(name):
        return FULL
    if _PACKAGE_SCRIPT.match(name):
        return PACKAGE
    return ""


def _tool(spec: str) -> str:
    """`@playwright/test@1.50` -> `playwright`; `next@15` -> `next`."""
    name = spec.rsplit("@", 1)[0] if spec.count("@") > (1 if spec.startswith("@") else 0) else spec
    if name.startswith("@"):
        scope, _, rest = name[1:].partition("/")
        name = scope if rest in ("test", "cli", "") else rest
    return os.path.basename(name)


def _package_manager(program: str, args: list[str]) -> str:
    words = _positionals(args)
    if not words:
        return ""
    first = words[0]
    if first in ("run", "run-script", "rum", "urn"):
        return _script(words[1]) if len(words) > 1 else ""
    if first in ("exec", "dlx", "x") and program != "npx":
        rest = _after(args, first)
        rest = rest[1:] if rest[:1] == ["--"] else rest
        tool_words = _positionals(rest)
        return refusal(_tool(tool_words[0]), rest[rest.index(tool_words[0]) + 1:]) if tool_words else ""
    if program == "yarn" and first == "workspace" and len(words) > 2:
        return _package_manager(program, args[args.index(words[1]) + 1:])
    if program == "yarn" and first == "workspaces" and "run" in words:
        return _script(words[words.index("run") + 1]) if words.index("run") + 1 < len(words) else ""
    if program == "npm" or first in _BUILTINS:
        return ""
    # pnpm, yarn and bun run a script by its bare name (`pnpm build`).
    return _script(first)


def refusal(program: str, args: list[str]) -> str:
    """What kind of full build `program args` starts ('' for none: run it)."""
    program = os.path.basename(program)
    words = [w for w in args if not w.startswith("-")]
    first = words[0] if words else ""
    if program in ("npm", "pnpm", "yarn", "bun"):
        return _package_manager(program, args)
    if program in ("npx", "bunx", "pnpx"):
        tool_words = _positionals(args)
        return refusal(_tool(tool_words[0]), args[args.index(tool_words[0]) + 1:]) if tool_words else ""
    if program == "next":
        return FULL if first in ("build", "export") else ""
    if program in ("vite", "astro", "nuxt", "nuxi", "svelte-kit", "remix"):
        return FULL if first in ("build", "generate") else ""
    if program == "playwright":
        return E2E if first == "test" else ""
    if program == "cypress":
        return E2E if first == "run" else ""
    if program == "cargo":
        profile = _after(args, "--profile")[:1] + [w.split("=", 1)[1] for w in args if w.startswith("--profile=")]
        if first in ("build", "b") and ("--release" in args or "-r" in args or any(p in ("release", "dist") for p in profile)):
            return FULL
        if first == "tauri" and "build" in words:
            return PACKAGE
        return PACKAGE if first in ("bundle", "deb", "rpm", "aur", "appimage", "packager") else ""
    if program == "tauri":
        return PACKAGE if first == "build" else ""
    if program == "flutter":
        if first == "build":
            return PACKAGE
        if first == "drive" or (first == "test" and any(w.startswith("integration_test") for w in words[1:])):
            return E2E
        return ""
    if program in ("docker", "podman", "nerdctl"):
        if first in ("build", "buildx") or (first == "image" and "build" in words) or (first == "compose" and "build" in words):
            return IMAGE
        return ""
    if program == "buildah":
        return IMAGE if first in ("bud", "build") else ""
    if program == "makepkg":
        return "" if any(w in args for w in ("--printsrcinfo", "-g", "--geninteg", "--verifysource", "--packagelist", "--help", "-h")) else PACKAGE
    if program in ("makechrootpkg", "extra-x86_64-build", "archbuild", "electron-builder"):
        return PACKAGE
    if program == "electron-forge":
        return PACKAGE if first in ("make", "package", "publish") else ""
    if program == "mkarchiso":
        return ISO
    if program in ("gradle", "gradlew"):
        return PACKAGE if any(w == "build" or w.startswith(("assemble", "bundle")) for w in words) else ""
    if program == "make":
        targets = _positionals([w for w in args if "=" not in w])
        return ISO if any(t.startswith("iso") for t in targets) else (PACKAGE if any(_MAKE_TARGETS.match(t) for t in targets) else "")
    return ""


PROGRAMS = ("npm", "pnpm", "yarn", "bun", "npx", "bunx", "pnpx", "next", "vite", "astro", "nuxt", "nuxi", "svelte-kit", "remix",
            "playwright", "cypress", "cargo", "tauri", "flutter", "docker", "podman", "nerdctl", "buildah", "makepkg", "makechrootpkg",
            "extra-x86_64-build", "archbuild", "electron-builder", "electron-forge", "mkarchiso", "gradle", "make")


def message(program: str, args: list[str], kind: str) -> str:
    shown = " ".join([program, *args])
    shown = shown if len(shown) <= 120 else shown[:117] + "..."
    return (f"sandbox guard: `{shown}` is {kind}. That runs in CI on the pushed branch, not in this sandbox. "
            "Run the tests for what you changed (the targeted test command in your brief, when it names one), the type check and "
            "the lint; commit, and say in the receipt what you left to CI.")


def install(directory: str, python: str = "", script: str = "") -> str:
    """Write one shim per program in PROGRAMS into `directory`; its path."""
    python = python or sys.executable or "python3"
    script = script or os.path.abspath(__file__)
    os.makedirs(directory, exist_ok=True)
    for program in PROGRAMS:
        path = os.path.join(directory, program)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"#!/bin/sh\nexec {_quote(python)} -I {_quote(script)} {_quote(directory)} {_quote(program)} \"$@\"\n")
        os.chmod(path, 0o755)
    return directory


def _quote(word: str) -> str:
    return "'" + word.replace("'", "'\"'\"'") + "'"


def path_with(directory: str, path: str) -> str:
    """PATH with the shims first."""
    return directory + (os.pathsep + path if path else "")


def _without(directory: str, path: str) -> str:
    real = os.path.realpath(directory)
    return os.pathsep.join(p for p in path.split(os.pathsep) if p and os.path.realpath(p) != real)


def _find(program: str, path: str) -> str:
    for folder in path.split(os.pathsep):
        candidate = os.path.join(folder, program)
        if folder and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return ""


def refusals(directory: str) -> list[tuple[str, str]]:
    """[(program, kind)] the guard refused in this run, from its log."""
    try:
        with open(os.path.join(directory, LOG), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines[:1000]:
        program, _, kind = line.partition("\t")
        if program in PROGRAMS and kind in (FULL, E2E, PACKAGE, ISO, IMAGE):
            out.append((program, kind))
    return out


def main(argv: list[str]) -> int:
    """A shim's call: `<shims folder> <program> <its arguments>`."""
    if len(argv) < 2:
        return 2
    shims, program, args = argv[0], argv[1], argv[2:]
    kind = refusal(program, args)
    if kind:
        print(message(program, args, kind), file=sys.stderr)
        try:
            with open(os.path.join(shims, LOG), "a", encoding="utf-8") as handle:
                handle.write(f"{program}\t{kind}\n")
        except OSError:
            pass
        return REFUSED
    # The real program, with the shims off PATH: what it starts is never judged.
    path = _without(shims, os.environ.get("PATH", ""))
    real = _find(program, path)
    if not real:
        print(f"{program}: command not found", file=sys.stderr)
        return 127
    os.environ["PATH"] = path
    os.execv(real, [program, *args])
    return 127  # not reached


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
