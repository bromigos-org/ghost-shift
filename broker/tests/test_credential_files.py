"""A Drive file named like a credential's is listed and flagged, never opened
or changed, whoever asks (docs/google.md, "The coordinator's reads";
secretpaths.py `secret_titled`).

    python3 -m unittest discover -s broker/tests -p test_credential_files.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import seatreads as SR  # noqa: E402
import secretpaths  # noqa: E402
from test_google import DOC, WORK, FakeGoogle, desk, write_credentials  # noqa: E402

SECRETS, KUBE, COPY = "1SecretsYmlFileId00001", "1KubeconfigYmlFile0001", "1CopyOfSecretsFile0001"
WORDS = "stand-in-value-never-read"


class Shared(FakeGoogle):
    """The stand-in, with who a file is shared with."""

    def meta(self, file_id, labels=""):
        found = super().meta(file_id, labels)
        if file_id in (SECRETS, KUBE, COPY):
            found.update(shared=True, permissions=[{"type": "user", "role": "owner", "emailAddress": "a@example.com"},
                                                   {"type": "user", "role": "reader", "emailAddress": "b@outside.example.net"},
                                                   {"type": "anyone", "role": "reader"}])
        return found


class Names(unittest.TestCase):
    def test_the_names_people_give_them(self):
        for title in ("secrets.yml", "kubeconfig.yml", "Copy of secrets.yml", "Copy of Copy of kubeconfig.yml", "secrets (1).yml", "secrets copy.yml",
                      "secrets - Copy (2).yml", "SECRETS.YAML", ".env", "prod.env copy.pem", "client_secret_123-abc.apps.googleusercontent.com.json",
                      "service-account.json", "bromigos-firebase-adminsdk-x1.json", "prod-secrets.yaml", "Passwords", "passwords.xlsx", "Company logins",
                      "API keys.txt", "recovery codes.txt", "id_ed25519"):
            self.assertTrue(secretpaths.secret_titled(title), title)

    def test_ordinary_files_stay_readable(self):
        for title in ("Plan", "Secret Santa 2026", "The secret to viral hooks", "Password reset email copy", "Login page copy", "Keynote.key.pdf",
                      "API keys: how our customers use them", "Trademark application: BRODEC", "Homepage copy", "Budget (1).xlsx", "values.sops.yaml"):
            self.assertFalse(secretpaths.secret_titled(title), title)


class Guard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.fake = Shared()
        # Kinds the desk does read as text, so only the name stands in the way.
        self.fake.files.update({
            SECRETS: {"name": "secrets.yml", "mimeType": "text/plain", "parents": [WORK], "size": "90", "text": WORDS},
            KUBE: {"name": "kubeconfig.yml", "mimeType": "application/json", "parents": [WORK], "size": "90", "text": WORDS},
            COPY: {"name": "Copy of secrets.yml", "mimeType": gd.GOOGLE_DOC, "parents": [WORK], "size": "90", "text": WORDS}})
        self.desk = desk(fake=self.fake, directory=self.tmp.name)
        self.reader = SR.SeatReader(self.desk, None, ["example"], log=lambda **f: None)

    def opened(self):
        return [url for method, url, *_rest in self.fake.calls if any(f in url for f in (SECRETS, KUBE, COPY))
                and ("alt=media" in url or "/export" in url or method != "GET")]

    def test_no_read_opens_one(self):
        for file_id in (SECRETS, KUBE, COPY):
            with self.assertRaises(gd.Refusal) as refused:
                self.desk.read("example", "file", {"file_id": file_id})
            self.assertIn("credential", refused.exception.why)
            said = self.reader.answer("example", "document", {"file_id": file_id})
            self.assertEqual(said["status"], "refused")
            self.assertNotIn(WORDS, str(said))
        self.assertEqual(self.opened(), [])

    def test_no_act_touches_one(self):
        """Every act that names a file: a copy or a new name would be the way around the refused read."""
        acts = {"file_copy": {"name": "notes.txt"}, "file_rename": {"name": "notes.txt"}, "file_move": {"folder": WORK}, "file_trash": {}, "file_restore": {},
                "share": {"type": "user", "role": "reader", "email": "a@example.com"}, "unshare": {"permission_id": "perm1"}, "comment": {"text": "hi"},
                "comment_reply": {"comment_id": "c1", "text": "hi"}, "doc_append": {"text": "hi"}, "doc_section": {"heading": "Plan", "text": "hi"}}
        naming = {a for a in gd.ACTS if a.startswith(("file_", "doc_", "share", "unshare", "comment"))} - {"doc_create", "file_upload"}
        self.assertEqual(set(acts) & set(gd.ACTS), naming, "an act that names a file and is not tried here")
        for n, (act, args) in enumerate(sorted(acts.items())):
            if act not in gd.ACTS:
                continue
            for file_id in (SECRETS, COPY):
                with self.assertRaises(gd.Refusal, msg=act) as refused:
                    self.desk.act("example", act, {"file_id": file_id, **args}, f"k{n}-{file_id[1:6].lower()}", "run-1")
                self.assertIn("credential", refused.exception.why, act)
        self.assertEqual(self.opened(), [])
        self.assertEqual(self.fake.files[SECRETS]["name"], "secrets.yml")

    def test_it_is_listed_flagged_with_who_it_is_shared_with(self):
        answer = self.reader.answer("example", "documents", {"limit": 50})["data"]
        files = {f["file_id"]: f for f in answer["files"]}
        self.assertEqual((files[SECRETS]["name"], files[SECRETS]["credential"]), ("secrets.yml", True))
        self.assertEqual(files[SECRETS]["sharing"], {"shared": True, "anyone": "reader", "domains": [],
                                                     "people": [{"who": "a@example.com", "role": "owner"}, {"who": "b@outside.example.net", "role": "reader"}]})
        self.assertEqual(files[DOC]["credential"], False)
        self.assertNotIn("sharing", files[DOC], "nobody's addresses for an ordinary file")
        self.assertEqual(answer["accounts"], ["default"])
        self.assertEqual(self.opened(), [])

    def test_a_search_by_words_never_names_one(self):
        found = self.desk.read("example", "files", {"words": "stand-in"})["files"]
        self.assertFalse({SECRETS, KUBE, COPY} & {f["id"] for f in found})


if __name__ == "__main__":
    unittest.main()
