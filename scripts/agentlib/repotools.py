"""What tools a repository's checks need, read from its own CI, and which of
them the ghosts' shell lacks (throughput analysis 2026-12-12: 96 attempts in
a week stopped on a tool the shell did not have; docs/shift-doctor.md,
`shell_tools`).

    needed       the tools one workflow file sets up or calls: its setup
                 actions (`subosito/flutter-action` is flutter and dart,
                 `azure/setup-helm` is helm, ...) and the known programs its
                 `run:` scripts start (helm, promtool, kubeconform, ...),
                 {tool: where}. Deploy and publish steps (docker, gcloud,
                 goreleaser) are not checks, so they are not listed.
    shell_list   the shell's own list: lab-infra images/agent-shell/tools.json
                 ({"tools": {name: {"version", "arch"}}}), the names on amd64
                 (where every repository's work can run), or None when it
                 cannot be read.
    shell_pin    the commit the pinned image of the shell was built from.
    gaps         per tool a repository needs and the shell lacks, the
                 repositories and where: {tool: [(repo, where)]}. A tool is
                 had when the shell has it or what stands for it (`pnpm` is
                 corepack's, `npm` comes with node).

Standard library only; the workflow text is untrusted and only matched.
"""

from __future__ import annotations

import json
import re

__all__ = ["SETUP_ACTIONS", "RUN_PROGRAMS", "STANDS_FOR", "needed", "shell_list", "shell_pin", "has", "gaps", "SHELL_TOOLS_FILE", "SHELL_PIN_FILE"]

# In the lab repository: the shell's own list of its tools, and the values that pin its image by the commit it was built from.
SHELL_TOOLS_FILE = "images/agent-shell/tools.json"
SHELL_PIN_FILE = "helm/business/values.yaml"
_SHELL_PIN = re.compile(r"/agent-shell:sha-([0-9a-f]{40})\b")

# A setup action (owner/name, any version) -> the tools it puts on PATH.
SETUP_ACTIONS = {
    "subosito/flutter-action": ("flutter", "dart"),
    "actions/setup-go": ("go",),
    "actions/setup-node": ("node", "npm"),
    "pnpm/action-setup": ("pnpm",),
    "actions/setup-python": ("python3",),
    "astral-sh/setup-uv": ("uv",),
    "dtolnay/rust-toolchain": ("cargo", "rustc"),
    "actions-rust-lang/setup-rust-toolchain": ("cargo", "rustc"),
    "actions-rs/toolchain": ("cargo", "rustc"),
    "android-actions/setup-android": ("sdkmanager",),
    "nttld/setup-ndk": ("sdkmanager",),
    "actions/setup-java": ("java",),
    "azure/setup-helm": ("helm",),
}
# Programs a `run:` script may start that a ghost's own checks call too.
RUN_PROGRAMS = ("helm", "promtool", "kubeconform", "shellcheck", "actionlint", "yamllint", "flutter", "dart", "cargo", "go", "uv", "uvx",
                "pnpm", "sdkmanager")
# A tool the shell has when it has the other: pnpm and yarn come through
# corepack (as a package.json pins them), npm and npx with node.
STANDS_FOR = {"pnpm": "corepack", "yarn": "corepack", "npm": "node", "npx": "node"}

_USES = re.compile(r"^\s*-?\s*uses:\s*['\"]?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/[^@\s'\"]*)?@", re.M)
_RUN = re.compile(r"(?:^|&&|\|\||;|\||\$\(|`)\s*(?:sudo\s+|env\s+(?:[A-Z_][A-Z0-9_]*=\S*\s+)*|time\s+)?([a-z][a-z0-9-]*)(?=\s|$|;)", re.M)
# A program started by its path, `"$dir/bin/helm" template ...`.
_BIN = re.compile(r"/bin/([a-z][a-z0-9-]*)[\"']?(?=\s|$|;)")
_TOOL = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{0,40}")
MAX_TEXT = 512 * 1024


def needed(text: str) -> dict:
    """{tool: where} for one workflow file: `uses: <action>` or `run: <program>`."""
    text = str(text or "")[:MAX_TEXT]
    out: dict = {}
    for action in _USES.findall(text):
        for tool in SETUP_ACTIONS.get(action.lower(), ()):
            out.setdefault(tool, f"uses: {action}")
    for block in _run_blocks(text):
        for program in _RUN.findall(block) + _BIN.findall(block):
            if program in RUN_PROGRAMS:
                out.setdefault(program, f"run: {program}")
    return out


def _run_blocks(text: str) -> list:
    """The `run:` scripts of a workflow, one-line and block alike."""
    blocks, lines = [], text.splitlines()
    i = 0
    while i < len(lines):
        found = re.match(r"^(\s*)-?\s*run:\s*(.*)$", lines[i])
        if not found:
            i += 1
            continue
        indent, rest = len(found.group(1)), found.group(2).strip()
        if rest and rest[0] not in "|>":
            blocks.append(rest)
            i += 1
            continue
        body = []
        i += 1
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent + 1):
            body.append(lines[i].strip())
            i += 1
        blocks.append("\n".join(body))
    return blocks


def shell_list(text) -> set | None:
    """The tools the shell has on amd64, from tools.json, or None."""
    try:
        data = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return None
    tools = data.get("tools") if isinstance(data, dict) else None
    if not isinstance(tools, dict):
        return None
    return {name for name, tool in tools.items()
            if isinstance(name, str) and _TOOL.fullmatch(name) and isinstance(tool, dict) and "amd64" in (tool.get("arch") or ())}


def has(tools: set | None, tool: str) -> bool:
    """Is `tool`, or what stands for it, among the shell's?"""
    return bool(tools) and (tool in tools or STANDS_FOR.get(tool) in tools)


def shell_pin(text) -> str:
    """The lab repository's commit that the shell's image was built from, by its pin in SHELL_PIN_FILE; "" when it has none."""
    found = set(_SHELL_PIN.findall(text)) if isinstance(text, str) else set()
    return found.pop() if len(found) == 1 else ""


def gaps(repos: list, shell: set) -> dict:
    """{tool: [(repo, where)]} for every tool a repository needs and the
    shell lacks. `repos`: [{"repo", "tools": {tool: where}}]."""
    out: dict = {}
    for item in repos or []:
        repo = str(item.get("repo") or "") if isinstance(item, dict) else ""
        for tool, where in sorted((item.get("tools") or {}).items() if repo else ()):
            if not _TOOL.fullmatch(str(tool)) or tool in shell or STANDS_FOR.get(tool) in shell:
                continue
            out.setdefault(tool, []).append((repo, str(where)[:120]))
    return out
