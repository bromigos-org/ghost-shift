"""Public distribution artifacts and signing are separate from model credentials."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import account_source
import public_release
from test_workflows import jobs, permissions, triggers

ROOT = Path(__file__).resolve().parents[1]


class PublicRelease(unittest.TestCase):
    def test_catalog_cli_hashes_actual_archive_and_refuses_mutable_images(self):
        with tempfile.TemporaryDirectory() as directory:
            assets = Path(directory)
            archive = b"synthetic archive bytes"
            (assets / "ghost-shift-1.2.3.tar.gz").write_bytes(archive)
            for component in ("broker", "sessions"):
                (assets / f"{component}.ref").write_text(f"ghcr.io/{public_release.REPOSITORY}/{component}@sha256:" + "a" * 64)
            command = [sys.executable, str(ROOT / "scripts/public_release.py"), "--version", "1.2.3", "--commit", "b" * 40, "--assets", str(assets)]
            done = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertEqual(done.returncode, 0, done.stderr)
            release = json.loads((assets / "channel.json").read_text())["releases"][0]
            self.assertEqual(release["archive_sha256"], hashlib.sha256(archive).hexdigest())
            self.assertEqual(release["source_commit"], "b" * 40)
            self.assertEqual(release["archive_url"], f"https://github.com/{public_release.REPOSITORY}/releases/download/v1.2.3/ghost-shift-1.2.3.tar.gz")
            (assets / "channel.json").unlink()
            (assets / "broker.ref").write_text(f"ghcr.io/{public_release.REPOSITORY}/broker:latest")
            rejected = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse((assets / "channel.json").exists())

    def test_publisher_is_explicit_public_only_and_holds_no_model_credentials(self):
        text = (ROOT / ".github/workflows/public-release.yml").read_text()
        self.assertEqual(triggers(text), ["workflow_dispatch"])
        self.assertEqual(permissions(text), {None: {"contents": "read"}, "publish": {"contents": "write", "packages": "write", "id-token": "write"}})
        self.assertEqual(set(jobs(text)), {"publish"})
        for guard in ("vars.PUBLIC_RELEASES == 'true'", "github.repository == 'bromigos-org/ghost-shift'", "!github.event.repository.private", "github.ref == 'refs/heads/main'"):
            self.assertIn(guard, text)
        self.assertIn("\n    runs-on: ubuntu-latest\n", text, "GitHub's hosted runner")
        for forbidden in ("secrets.", "environment:", "self-hosted", "CI_RUNNER", "agent-broker:", "agent-sessions:"):
            self.assertNotIn(forbidden, text)
        self.assertIn("cosign sign --yes", text)
        self.assertIn("cosign verify --certificate-identity", text)
        self.assertIn("--certificate-oidc-issuer https://token.actions.githubusercontent.com", text)
        self.assertEqual(account_source.form(text, "public-release.yml"), "none")
        with self.assertRaises(account_source.FormError):
            account_source.form(text + "\n# placeholder\nsecret: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}\n", "public-release.yml")


if __name__ == "__main__":
    unittest.main()
