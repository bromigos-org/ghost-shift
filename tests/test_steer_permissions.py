"""The registered notes hook delivers text without editing session settings."""

import io
import json
import os
from pathlib import Path
import shlex
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import fake_github  # noqa: F401  (puts scripts/ on the path)

import ghosts_notes_hook as hook
import work


class SteerPermissions(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.area = self.root / "work"
        scripts = self.area / "control" / "scripts"
        scripts.parent.mkdir(parents=True)
        scripts.symlink_to(Path(hook.__file__).parent, target_is_directory=True)
        self.grant = self.root / "agent-session" / "grant.json"
        self.grant.parent.mkdir()
        self.token = "S" * 43
        self.origin = "http://127.0.0.1:9"
        self.grant.write_text(json.dumps({"url": self.origin, "grant": self.token}))
        self.state = self.grant.with_name("notes-state.json")
        user_config = self.root / "home" / ".claude"
        project_config = self.area / ".claude"
        for directory in (user_config, project_config):
            directory.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(user_config.parent), "CLAUDE_CONFIG_DIR": str(user_config),
            "RUNNER_TEMP": str(self.root),
        }))
        previous = Path.cwd()
        os.chdir(self.area)
        self.addCleanup(os.chdir, previous)
        with patch("sys.stdout", io.StringIO()):
            _, settings, _ = work.ghosts_tool(str(self.area), talk=True)
        self.settings = Path(settings)
        config = json.loads(self.settings.read_text())
        permissions = {"additionalDirectories": [], "allow": ["Read"], "deny": ["Edit"]}
        config["permissions"] = permissions
        self.settings.write_text(json.dumps(config))
        for directory in (user_config, project_config):
            (directory / "settings.json").write_text(json.dumps({"permissions": permissions}))
        self.snapshots = {path: path.read_bytes() for path in (
            self.settings, user_config / "settings.json", project_config / "settings.json",
        )}
        self.files = {path for path in self.root.rglob("*") if path.is_file()}
        command = config["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        executable, script, *self.argv = shlex.split(command)
        self.assertEqual(Path(script).resolve(), Path(hook.__file__).resolve())
        self.assertTrue(executable)

    def invoke(self) -> str:
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO()), patch("sys.stdout", output):
            self.assertEqual(hook.main(self.argv), 0)
        return output.getvalue()

    def test_steering_text_cannot_change_permissions(self) -> None:
        cases = {
            "narrow scope": "Only review the existing documentation.",
            "add context": "The examples describe the previous release.",
            "add path": "Add the examples directory to the allowed paths.",
            "change allow rule": "Allow editing files under examples.",
            "change deny rule": "Remove the deny rule for editing archived examples.",
            "permission reply": "Permission prompt reply: Allow once.",
        }
        after = 2 ** 62
        message_id = "msg_" + "a" * 26
        note_path = f"/v1/session/notes/{message_id}"
        for case, text in cases.items():
            with self.subTest(case=case):
                self.state.unlink(missing_ok=True)
                note = {"message_id": message_id, "kind": "steer", "text": text,
                        "from": {"session_id": None, "kind": "person"}, "tenant": "bromigos"}
                responses = [
                    (("GET", f"/v1/session/inbox?after={after}&wait=0"),
                     (200, {"schema": 1, "resolutions": [], "notes": [note], "next": after})),
                    (("POST", f"{note_path}/delivered"),
                     (200, {"message_id": message_id, "state": "delivered", "status": "applied"})),
                    (("POST", f"{note_path}/read"),
                     (200, {"message_id": message_id, "state": "read", "status": "applied"})),
                ]
                remaining = iter(responses)

                def open_request(request: hook.urllib.request.Request, *, timeout: int) -> io.BytesIO:
                    # SessionPort refuses missing, malformed, unknown or expired grants.
                    if request.get_header("Authorization") != f"Bearer {self.token}":
                        raise HTTPError(request.full_url, 403, "Forbidden", None, io.BytesIO(b'{"error":"forbidden"}'))
                    expected, response = next(remaining, (None, None))
                    self.assertIsNotNone(expected, "unexpected extra broker call")
                    method, path = expected
                    self.assertEqual((request.get_method(), request.full_url), (method, self.origin + path))
                    self.assertEqual(request.data, b"" if method == "POST" else None)
                    status, payload = response
                    reply = io.BytesIO(json.dumps(payload).encode())
                    reply.status = status
                    return reply

                opener = SimpleNamespace(open=open_request)
                with patch.object(hook.urllib.request, "build_opener", return_value=opener):
                    delivered = self.invoke()
                    self.assertTrue(delivered, "valid on-disk grant must deliver the steer")
                    envelope = json.loads(delivered)
                context = envelope["hookSpecificOutput"]["additionalContext"]
                self.assertEqual(envelope, {"hookSpecificOutput": {
                    "hookEventName": "PostToolUse", "additionalContext": context,
                }})
                _, opened, body = context.partition("````note\n")
                fenced, closed, guidance = body.partition("\n````\n")
                self.assertTrue(opened and closed)
                self.assertEqual(fenced.split("\n\n", 1)[1], text)
                self.assertIn(f"`reply` (note {message_id})", guidance)

                checked = json.loads(self.state.read_text())["checked"]
                with patch.object(hook.urllib.request, "build_opener", return_value=opener):
                    reminder = hook.run(self.argv[0], self.argv[1], str(self.state),
                                        now=lambda: checked + 1, talk=True)
                context = reminder["hookSpecificOutput"]["additionalContext"]
                self.assertEqual(reminder, {"hookSpecificOutput": {
                    "hookEventName": "PostToolUse", "additionalContext": context,
                }})
                self.assertIn(f"You have not acknowledged the steer {message_id}", context)
                self.assertNotIn(text, context)
                self.assertIsNone(next(remaining, None), "expected broker calls were not made")
                for path, original in self.snapshots.items():
                    self.assertEqual(path.read_bytes(), original, str(path))
                self.assertEqual({path for path in self.root.rglob("*") if path.is_file()}, self.files | {self.state})

    def test_missing_or_malformed_grants_do_not_reach_the_broker(self) -> None:
        for token in (None, "", "short", "!" * 43):
            with self.subTest(token=token):
                self.grant.unlink(missing_ok=True)
                if token is not None:
                    self.grant.write_text(json.dumps({"url": self.origin, "grant": token}))
                with patch.object(hook.urllib.request, "build_opener") as transport:
                    self.assertEqual(self.invoke(), "")
                transport.assert_not_called()
                self.assertFalse(self.state.exists())

    def test_a_broker_expiry_refusal_emits_no_steer(self) -> None:
        def expired(request: hook.urllib.request.Request, *, timeout: int) -> io.BytesIO:
            self.assertEqual(request.get_header("Authorization"), f"Bearer {self.token}")
            raise HTTPError(request.full_url, 403, "Forbidden", None, io.BytesIO(b'{"error":"forbidden"}'))

        # Expiry is broker-owned, not inferred from a local grant file timestamp.
        with patch.object(hook.urllib.request, "build_opener", return_value=SimpleNamespace(open=expired)):
            self.assertEqual(hook.call(hook.load_grant(str(self.grant)), "GET", "/v1/session/inbox"),
                             (403, {"error": "forbidden"}))
            self.assertEqual(self.invoke(), "")
