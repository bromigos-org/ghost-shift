"""The always-on desk's image (desk/Dockerfile; docs/desk-always-on.md, "The
image: agent-desk"), held to the desk job's own install so the two cannot
drift while both exist:

  * the image installs by running desk/ensure-desk.sh itself, into its kit;
  * what it pins on its own (Chrome, KasmVNC, the base) is pinned by version
    and checksum, and the CLI comes from agentlib/pins.py by its checksum;
  * the fonts and ECharts the script fetches are the very files the live
    view's image fetches (deskview/Dockerfile), by the same checksums;
  * the build context lets through every file the script and the desk read,
    and the workflow runs on every change to them.
"""

from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts: str) -> str:
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def allowed() -> list:
    return [line for line in read("desk", "Dockerfile.dockerignore").splitlines() if line and not line.startswith("#")]


def lets_through(path: str) -> bool:
    """Docker's last-match-wins over the allow-list, for the plain forms it uses."""
    through = False
    for line in allowed():
        negate = line.startswith("!")
        pattern = line[1:] if negate else line
        if pattern == "*" or path == pattern or (pattern.endswith("/") and path.startswith(pattern)):
            through = negate
        elif pattern.startswith("**/") and f"/{pattern[3:]}/" in f"/{path}/":
            through = negate
    return through


class DeskImage(unittest.TestCase):
    def setUp(self):
        self.dockerfile = read("desk", "Dockerfile")
        self.script = read("desk", "ensure-desk.sh")

    def test_the_image_installs_with_the_desk_jobs_own_script(self):
        self.assertIn("bash /opt/desk/desk/ensure-desk.sh /opt/desk-kit", self.dockerfile)
        self.assertIn("ENV DESK_KIT=/opt/desk-kit", self.dockerfile)
        # The script's own pieces, in the places it looks for them (beside desk/).
        for line in ("COPY desk/ /opt/desk/desk/", "COPY shell/ensure-media.sh shell/requirements.txt /opt/desk/shell/",
                     "COPY scripts/ghosts_mcp.py scripts/ensure-mcp.sh scripts/mcp-requirements.txt /opt/desk/scripts/"):
            self.assertIn(line, self.dockerfile)
        for reference in re.findall(r'\$here/\.\./([A-Za-z0-9_./-]+)', self.script):
            self.assertTrue(lets_through(reference), reference)

    def test_what_the_image_pins_itself_is_pinned_by_checksum(self):
        self.assertRegex(self.dockerfile, r"(?m)^FROM debian:trixie-slim@sha256:[0-9a-f]{64}$")
        chrome = re.search(r"(?m)^ARG CHROME_VERSION=([0-9.]+-[0-9]+)$", self.dockerfile)
        kasm = re.search(r"(?m)^ARG KASMVNC_VERSION=([0-9.]+)$", self.dockerfile)
        self.assertTrue(chrome and kasm)
        adds = re.findall(r"ADD --checksum=sha256:([0-9a-f]{64}) \\\n\s+(\S+) (\S+)", self.dockerfile)
        self.assertEqual([(url, dest) for _sha, url, dest in adds], [
            ("https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/google-chrome-stable_${CHROME_VERSION}_amd64.deb", "/tmp/chrome.deb"),
            ("https://github.com/kasmtech/KasmVNC/releases/download/v${KASMVNC_VERSION}/kasmvncserver_debian_trixie_${KASMVNC_VERSION}_amd64.deb", "/tmp/kasmvnc.deb")])
        # Chrome is in before the script runs, so the script never takes the apt repository's newest.
        self.assertLess(self.dockerfile.index("/tmp/chrome.deb /tmp/kasmvnc.deb"), self.dockerfile.index("ensure-desk.sh /opt/desk-kit"))
        self.assertIn("command -v google-chrome-stable", self.script)

    def test_the_cli_is_the_pinned_one(self):
        self.assertIn('claude_cli.ensure_cli(pins.CLAUDE_CLI_VERSION, pins.CLAUDE_CLI_SHA512, "/opt/desk-kit/cli")', self.dockerfile)
        self.assertIn("DESK_CLAUDE=/opt/desk-kit/cli/claude", self.dockerfile)

    def test_fonts_and_charts_are_the_live_views_files(self):
        view = read("deskview", "Dockerfile")
        for name in ("GEIST", "ECHARTS"):
            url = re.search(rf'(?m)^{name}_URL="([^"]+)"$', self.script).group(1)
            sha = re.search(rf'(?m)^{name}_SHA256="([0-9a-f]{{64}})"$', self.script).group(1)
            self.assertRegex(view, re.escape(f"ADD --checksum=sha256:{sha} \\") + r"\n\s+" + re.escape(url), name)

    def test_the_context_carries_what_the_desk_reads(self):
        for path in ("desk/deskd.py", "desk/meet.py", "desk/desk_mcp.py", "scripts/agentlib/desk.py", "scripts/agentlib/pins.py",
                     "scripts/agentlib/claude_cli.py", "scripts/ghosts_mcp.py", "prompts/desk.md", "prompts/tracker-playbook.md",
                     "shell/shellmedia/cli.py", "shell/requirements.txt", "scripts/mcp-requirements.txt"):
            self.assertTrue(os.path.exists(os.path.join(ROOT, path)), path)
            self.assertTrue(lets_through(path), path)
        for path in ("business.yml", "desk.yml", "scripts/work.py", "broker/broker.py", "desk/__pycache__/x.pyc"):
            self.assertFalse(lets_through(path), path)

    def test_a_pull_request_runs_it_only_for_what_the_test_exercises(self):
        """2026-12-14: pull requests that changed only the planner or the
        infra hold (control#3033, #3086) waited an hour for the docker pool to
        build an image whose test cannot see those files. A pull request's
        paths are exactly what the build and `image-check.sh` load: desk/,
        the two kits' scripts and requirements, and the agentlib modules
        imported at import time by the build (claude_cli, pins) and by
        `import deskd, meet, livecall, voice`, computed here from the code."""
        text = read(".github", "workflows", "desk-image.yml")
        block = re.search(r"(?ms)^  pull_request:\n(.*?)(?=^  [a-z_]+:|\Z)", text).group(1)
        paths = set(re.findall(r'(?m)^      - "([^"]+)"$', block))
        lib = {f"scripts/agentlib/{m}.py" for m in import_closure()}
        self.assertEqual(paths - lib, {"desk/**", "scripts/ensure-mcp.sh", "scripts/mcp-requirements.txt",
                                       "shell/ensure-media.sh", "shell/requirements.txt", ".github/workflows/desk-image.yml"})
        self.assertEqual({p for p in paths if p.startswith("scripts/agentlib/")}, lib)
        self.assertIn("scripts/agentlib/pins.py", lib)
        for unseen in ("planner", "infrahold", "backoff"):          # agentlib#3033 and #3086's files
            self.assertNotIn(f"scripts/agentlib/{unseen}.py", lib)
        check = read("desk", "image-check.sh")
        self.assertIn("import deskd, meet, livecall, voice", check)
        self.assertIn("from agentlib import claude_cli, pins", self.dockerfile)

    def test_the_workflow_runs_on_every_change_the_image_carries(self):
        """On a push to main: `publish` makes a new image whenever what it
        carries changes."""
        text = read(".github", "workflows", "desk-image.yml")
        for event in ("push",):
            block = re.search(rf"(?ms)^  {event}:\n(.*?)(?=^  [a-z_]+:|\Z)", text).group(1)
            paths = re.findall(r'(?m)^      - "([^"]+)"$', block)
            for line in allowed()[1:]:
                if line.startswith("**/"):
                    continue
                entry = line[1:]
                wanted = entry + "**" if entry.endswith("/") else entry
                self.assertIn(wanted, paths, f"{event}: {entry}")
            self.assertIn(".github/workflows/desk-image.yml", paths)
        self.assertIn("docker build --pull -f desk/Dockerfile -t agent-desk:test .", text)
        self.assertIn("--entrypoint bash agent-desk:test /opt/desk/desk/image-check.sh", text)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "desk", "image-check.sh")))

    def test_the_brain_is_started_under_the_lab_pods_limits(self):
        """Two containers, neither able to gain a privilege, on one network namespace (desk/pod-check.sh):
        the limits are the lab's chart's, and the workflow runs it on the image it built."""
        self.assertIn("bash desk/pod-check.sh agent-desk:test", read(".github", "workflows", "desk-image.yml"))
        check = read("desk", "pod-check.sh")
        self.assertIn("limits=(--read-only --cap-drop ALL --security-opt no-new-privileges)", check)
        self.assertEqual(check.count('"${limits[@]}"'), 4, "both containers, the brain's started again beside the first, and the stand-in broker")
        self.assertNotRegex(check, r"--privileged|--cap-add|--pid|seccomp=unconfined")
        self.assertIn('--user 1001:1001', check)
        self.assertIn("limits+=(--group-add 1000)", check, "the pod's fsGroup reaches the brain's container too")
        # The runner's Docker daemon has a filesystem of its own: a folder of the job's would mount empty there.
        for source in re.findall(r'-v "([^"]+):/', check):
            self.assertTrue(source.startswith("$name-"), f"{source}: a volume Docker keeps, never a folder of the job's")
        self.assertIn("-g 1001 -s /usr/sbin/nologin desk-model", self.dockerfile)
        self.assertIn("rm -f /etc/sudoers.d/desk-model", self.dockerfile, "nobody becomes anybody in the image")

    def test_a_companys_own_files_are_not_in_the_image(self):
        """One image serves every company: the desk starts without them (deskd.service_settings)."""
        import tempfile
        from unittest import mock
        sys.path.insert(0, os.path.join(ROOT, "desk"))
        import deskd
        with mock.patch.dict(os.environ, {"DESK_SETTINGS": os.path.join(tempfile.gettempdir(), "no-such-desk.yml")}):
            settings = deskd.service_settings()
        self.assertEqual((settings.people, settings.width, settings.height), ({}, 1920, 1080))


def import_closure():
    """The agentlib modules the image's build and check load at import time:
    module-level imports (and those in top-level if/try blocks), followed
    through desk/ and agentlib, from claude_cli and pins (the build) and
    deskd, meet, livecall, voice (image-check.sh)."""
    import ast
    lib, desk = os.path.join(ROOT, "scripts", "agentlib"), os.path.join(ROOT, "desk")
    lib_mods = {f[:-3] for f in os.listdir(lib) if f.endswith(".py")}
    desk_mods = {f[:-3] for f in os.listdir(desk) if f.endswith(".py")}

    def imports(path):
        found = []

        def walk(nodes):
            for n in nodes:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    found.append(n)
                for field in ("body", "orelse", "finalbody", "handlers"):
                    walk(getattr(n, field, None) or [])
        with open(path, encoding="utf-8") as handle:
            walk(ast.parse(handle.read(), path).body)
        return found

    def deps(path, in_lib):
        libs, desks = set(), set()
        for n in imports(path):
            if isinstance(n, ast.ImportFrom):
                m = n.module or ""
                if n.level and in_lib:
                    libs |= {m.split(".")[0]} if m else {a.name for a in n.names}
                elif m == "agentlib":
                    libs |= {a.name for a in n.names}
                elif m.startswith("agentlib."):
                    libs.add(m.split(".")[1])
                elif not in_lib and m.split(".")[0] in desk_mods:
                    desks.add(m.split(".")[0])
            else:
                for a in n.names:
                    if a.name.startswith("agentlib."):
                        libs.add(a.name.split(".")[1])
                    elif not in_lib and a.name.split(".")[0] in desk_mods:
                        desks.add(a.name.split(".")[0])
        return libs & lib_mods, desks
    need_lib, need_desk = set(), set()
    todo_lib, todo_desk = {"claude_cli", "pins"}, {"deskd", "meet", "livecall", "voice"}
    while todo_lib or todo_desk:
        if todo_desk:
            d = todo_desk.pop()
            if d not in need_desk:
                need_desk.add(d)
                libs, desks = deps(os.path.join(desk, d + ".py"), False)
                todo_lib |= libs
                todo_desk |= desks
            continue
        m = todo_lib.pop()
        if m not in need_lib:
            need_lib.add(m)
            todo_lib |= deps(os.path.join(lib, m + ".py"), True)[0] - need_lib
    return need_lib


if __name__ == "__main__":
    unittest.main()
