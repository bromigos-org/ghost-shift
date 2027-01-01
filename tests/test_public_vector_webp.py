"""VECTOR's emitter image, deskview/static/vector.webp, is in the public
template: the public build run on this repository's own
commit writes it with the bytes someone reviewed (data/public-binaries.txt),
publishes that review line in the template's own .github/public-binaries.txt,
and its privacy check, unchanged, finds nothing. The public repository's own
CI check (scan --public --binaries) accepts it too.

Real data, no fixtures: the build reads this checkout's own files. Only the
export is narrowed to the folders the answer depends on (the desk view,
data/ and business.yml), so it runs in seconds rather than scanning the
whole engine (CI's public-build job scans all of it). In a Git checkout it
reads them from the commit, with `git archive` as the build does; without
.git it copies them from the checkout. Selection, scrub, the binaries list
and the scan are the build's own.

data/public-binaries.txt is this business's own (scripts/engine.py,
BUSINESS_TOP): a copy of the engine for another business (tests/make_copy.py,
CI's "Unit tests (as a copy)") has no data/ and publishes no template of
ours, so there the class is skipped, as tests/test_model_trials.py does for
the same folder."""

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import public_tree  # noqa: E402

PATH = "deskview/static/vector.webp"


NARROW = ("deskview", "data", "business.yml")


def committed(repo):
    """True when `repo` is a Git checkout whose commits can be read."""
    probe = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", "HEAD"], capture_output=True)
    return probe.returncode == 0 and os.path.exists(os.path.join(repo, ".git"))


def narrow_export(ref, into, repo=public_tree.ROOT):
    """public_tree.export, limited to the paths this check needs. In a Git
    checkout it is the build's own reading, `git archive` of `ref`, so the
    image checked is the committed one, never an uncommitted edit; without
    .git it reads the checkout's files (CI checks out the commit under
    test)."""
    if committed(repo):
        names = [name for name in NARROW if os.path.exists(os.path.join(repo, name))]
        data = subprocess.run(["git", "-C", repo, "archive", "--format=tar", ref, "--", *names], check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            tar.extractall(into, filter="data")
        return
    for name in NARROW:
        src = os.path.join(repo, name)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(into, name), ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
        elif os.path.isfile(src):
            shutil.copy2(src, os.path.join(into, name))


def checked_out(path):
    """The file as the commit under test holds it: `git show HEAD:path` in a
    Git checkout, the checkout's file without .git."""
    if committed(ROOT):
        return subprocess.run(["git", "-C", ROOT, "show", f"HEAD:{path}"], check=True, capture_output=True).stdout
    with open(os.path.join(ROOT, path), "rb") as handle:
        return handle.read()


@unittest.skipUnless(os.path.isfile(os.path.join(ROOT, public_tree.BINARIES)), "a copy of the engine without this business's data/")
class VectorWebpInPublicTemplate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as public, mock.patch.object(public_tree, "export", narrow_export):
            cls.out = public_tree.build("HEAD", public, repo=ROOT, check_load=False)
        cls.bytes = checked_out(PATH)
        cls.digest = hashlib.sha256(cls.bytes).hexdigest()

    def test_the_committed_file_is_the_real_image(self):
        # Not a Git LFS pointer or an empty placeholder: a WebP file.
        self.assertTrue(self.bytes.startswith(b"RIFF") and self.bytes[8:12] == b"WEBP", self.bytes[:16])

    def test_its_bytes_are_the_reviewed_ones(self):
        reviewed = public_tree.reviewed_binaries(checked_out(public_tree.BINARIES).decode("utf-8"))
        self.assertIn((self.digest, PATH), reviewed)

    def test_the_build_writes_it_unchanged(self):
        tree = self.out["tree"]
        self.assertIn(PATH, tree)
        self.assertEqual(tree[PATH], self.bytes)
        self.assertIn(PATH, self.out["change"]["add"])

    def test_the_template_lists_its_review_line(self):
        listed = public_tree.reviewed_binaries(self.out["tree"][public_tree.PUBLIC_BINARIES].decode("utf-8"))
        self.assertIn((self.digest, PATH), listed)

    def test_the_privacy_check_finds_nothing(self):
        self.assertEqual(self.out["found"], [])
        self.assertEqual(self.out["failed"], [])

    def test_the_public_repositorys_own_check_accepts_it(self):
        # As the public repository's CI runs it: the fixed rules and the
        # template's own binaries list, nothing of business.yml.
        listed = public_tree.reviewed_binaries(self.out["tree"][public_tree.PUBLIC_BINARIES].decode("utf-8"))
        found = public_tree.scan_files({PATH: self.out["tree"][PATH]}, public_tree.rules_for(""), listed)
        self.assertEqual(found, [])
        # And the same check refuses the file when its review line is missing:
        # the guard is in force, not bypassed.
        refused = public_tree.scan_files({PATH: self.out["tree"][PATH]}, public_tree.rules_for(""), set())
        self.assertEqual([f["what"] for f in refused], ["a binary file (not checked, never published)"])


@unittest.skipUnless(os.path.isfile(os.path.join(ROOT, public_tree.BINARIES)), "a copy of the engine without this business's data/")
class VectorWebpWrittenByTheCommand(unittest.TestCase):
    """The command itself, `scripts/public_tree.py build`, into an empty
    public checkout: the image is a file on disk with the reviewed digest,
    the written .github/public-binaries.txt lists it, and the public
    repository's own check (`scan --public --binaries`), run on the written
    tree, finds nothing. Only the export is narrowed, as above; the load
    check is skipped (--no-verify) because an empty checkout has none of the
    public repository's own files (business.yml) it loads with."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.public = cls.tmp.name
        with mock.patch.object(public_tree, "export", narrow_export), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as said:
            cls.status = public_tree.main(["build", "--public", cls.public, "--ref", "HEAD", "--repo", ROOT, "--no-verify"])
        cls.said = said.getvalue()
        cls.digest = hashlib.sha256(checked_out(PATH)).hexdigest()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_command_succeeds(self):
        self.assertEqual(self.status, 0, self.said)

    def test_the_image_is_written_with_the_reviewed_digest(self):
        with open(os.path.join(self.public, PATH), "rb") as handle:
            written = handle.read()
        self.assertEqual(hashlib.sha256(written).hexdigest(), self.digest)
        reviewed = public_tree.reviewed_binaries(checked_out(public_tree.BINARIES).decode("utf-8"))
        self.assertIn((self.digest, PATH), reviewed)

    def test_the_written_list_names_it(self):
        with open(os.path.join(self.public, public_tree.PUBLIC_BINARIES), encoding="utf-8") as handle:
            listed = public_tree.reviewed_binaries(handle.read())
        self.assertIn((self.digest, PATH), listed)

    def test_the_public_check_on_the_written_tree_finds_nothing(self):
        binaries = os.path.join(self.public, public_tree.PUBLIC_BINARIES)
        with mock.patch("sys.stdout", new_callable=io.StringIO) as said:
            status = public_tree.main(["scan", self.public, "--public", "--binaries", binaries])
        self.assertEqual(status, 0, said.getvalue())


if __name__ == "__main__":
    unittest.main()
