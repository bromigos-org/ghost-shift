"""The public template's sanitized store migrations (docs/public-tree.md,
"Store migrations").

Seven of the session store's migrations carry private words in their
comments, and they are applied: the store checks each applied file's sha256
(sessions/sessions.py `migrate`), so they are never edited. The public build
(scripts/public_tree.py) writes a sanitized copy of each into the template's
`store_migrations/` folder instead, and allowlists nothing. These tests prove:

- the originals in sessions/migrations keep their sha256, as pinned here, and
  the build leaves them byte for byte as they were;
- the build writes the seven copies (and only them, with a README), each with
  the same SQL as its original once comments are removed, and refuses when
  the scrub would change the SQL itself;
- the privacy check finds nothing in the copies, while the same check still
  finds private words in the originals, and no allowlist names them.

Real data: the build reads this checkout's own files. Only the export is
narrowed to what the answer depends on (the migrations, data/ and
business.yml), as tests/test_public_vector_webp.py does, so it runs in
seconds. A copy of the engine for another business has no data/ and
publishes no template of ours, so the classes that build are skipped there.
"""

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

FOLDER = "sessions/migrations"
NARROW = (FOLDER, "data", "business.yml")
OURS = os.path.isfile(os.path.join(ROOT, public_tree.WORDS))

# The sha256 of each applied original, as every store that applied it holds
# it in schema_migrations. A change here is a change to applied history.
APPLIED = {
    "001_init.sql": "7f8083c6b7085cc782869ed8e059b33dd2473511f87d8e9e61796a41c62c22e3",
    "035_page_tracker_link.sql": "da1f6756cf8161836cbb742822caf7f98c389c538a8c128699559c292435dde1",
    "041_schedule_audience.sql": "28eeb8466ec41b56accd27e8c21a37fdc3c9255a705f76a45d8aac9f0b16159a",
    "047_digest_keep_until.sql": "cba8c019020c0c2aaa851697c227eab1285b01212e2db4ed06fa7134b0cb10c8",
    "050_line_member.sql": "ea832b8e39d60c46facc58a80813954d3029bdfb7dfabe0eed661e5bf19e6131",
    "053_signed_orders.sql": "843af19486996af71c8cf976fc6be21292c78b6441264d2d07dd87f5d273f87c",
    "062_step_diff.sql": "959726a8c1421c20727172ab2dc2e722cac24498dabcede50860812f677d3552",
}


def committed(repo):
    """True when `repo` is a Git checkout whose commits can be read."""
    probe = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", "HEAD"], capture_output=True)
    return probe.returncode == 0 and os.path.exists(os.path.join(repo, ".git"))


def narrow_export(ref, into, repo=public_tree.ROOT):
    """public_tree.export, limited to NARROW: `git archive` of `ref` in a Git
    checkout (the build's own reading), the checkout's files without .git."""
    if committed(repo):
        names = [name for name in NARROW if os.path.exists(os.path.join(repo, name))]
        data = subprocess.run(["git", "-C", repo, "archive", "--format=tar", ref, "--", *names], check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            tar.extractall(into, filter="data")
        return
    for name in NARROW:
        src = os.path.join(repo, name)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(into, name), ignore=shutil.ignore_patterns("__pycache__"))
        elif os.path.isfile(src):
            shutil.copy2(src, os.path.join(into, name))


def on_disk(name):
    with open(os.path.join(ROOT, FOLDER, name), "rb") as handle:
        return handle.read()


def text_of(name):
    path = os.path.join(ROOT, name)
    if not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def rules():
    def text(name):
        path = os.path.join(ROOT, name)
        if not os.path.isfile(path):
            return ""
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    return public_tree.rules_for(text("business.yml"), text(public_tree.WORDS))


class OriginalsKeepTheirHashes(unittest.TestCase):
    def test_the_named_migrations_are_the_pinned_ones(self):
        self.assertEqual(sorted(APPLIED), sorted(public_tree.SANITIZED_MIGRATIONS))

    def test_each_original_keeps_its_applied_sha256(self):
        for name, digest in APPLIED.items():
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256(on_disk(name)).hexdigest(), digest)

    def test_each_committed_original_keeps_its_applied_sha256(self):
        if not committed(ROOT):
            self.skipTest("not a Git checkout")
        for name, digest in APPLIED.items():
            with self.subTest(name=name):
                data = subprocess.run(["git", "-C", ROOT, "show", f"HEAD:{FOLDER}/{name}"], check=True, capture_output=True).stdout
                self.assertEqual(hashlib.sha256(data).hexdigest(), digest)

    @unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
    def test_the_build_command_leaves_the_originals_as_they_were(self):
        before = {name: on_disk(name) for name in APPLIED}
        with tempfile.TemporaryDirectory() as public, mock.patch.object(public_tree, "export", narrow_export), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as said, mock.patch("sys.stderr", new_callable=io.StringIO):
            status = public_tree.main(["build", "--public", public, "--ref", "HEAD", "--repo", ROOT, "--no-verify"])
            written = sorted(os.listdir(os.path.join(public, public_tree.STORE_MIGRATIONS)))
        self.assertEqual(status, 0, said.getvalue())
        self.assertEqual(written, sorted(list(APPLIED) + ["README.md"]))
        for name, data in before.items():
            with self.subTest(name=name):
                self.assertEqual(on_disk(name), data)
                self.assertEqual(hashlib.sha256(on_disk(name)).hexdigest(), APPLIED[name])


@unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
class CopiesInThePublicTree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as public, mock.patch.object(public_tree, "export", narrow_export):
            cls.out = public_tree.build("HEAD", public, repo=ROOT, check_load=False)
        cls.copies = {path[len(public_tree.STORE_MIGRATIONS) + 1:]: data for path, data in cls.out["tree"].items()
                      if path.startswith(public_tree.STORE_MIGRATIONS + "/")}

    def test_no_check_of_the_build_failed(self):
        self.assertEqual(self.out["failed"], [])

    def test_the_folder_holds_the_seven_copies_and_a_readme(self):
        self.assertEqual(sorted(self.copies), sorted(list(APPLIED) + ["README.md"]))

    def test_each_copy_differs_from_its_original(self):
        # Sanitized, not the private file republished.
        for name in APPLIED:
            with self.subTest(name=name):
                self.assertNotEqual(self.copies[name], on_disk(name))

    def test_each_copy_has_its_originals_sql(self):
        for name in APPLIED:
            with self.subTest(name=name):
                copy, original = self.copies[name].decode("utf-8"), on_disk(name).decode("utf-8")
                self.assertEqual(public_tree.sql_code(copy), public_tree.sql_code(original))
                # Line for line too: only text after a comment's start moved.
                self.assertEqual(len(copy.splitlines()), len(original.splitlines()))

    def test_each_copy_is_the_one_the_public_store_applies(self):
        # The public tree's own sessions/migrations holds the same bytes, so a
        # public store applies exactly what store_migrations shows.
        for name in APPLIED:
            with self.subTest(name=name):
                self.assertEqual(self.out["tree"][f"{FOLDER}/{name}"], self.copies[name])


@unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
class PrivacyWithoutAllowlist(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as public, mock.patch.object(public_tree, "export", narrow_export):
            cls.out = public_tree.build("HEAD", public, repo=ROOT, check_load=False)

    def test_each_private_word_of_an_original_is_gone_from_its_copy(self):
        # Read from the copy's own bytes, not from the build's verdict: every
        # word the check finds on a line of the original is absent, in any
        # case, from the whole copy, and the line itself was rewritten.
        for name in APPLIED:
            original = on_disk(name).decode("utf-8")
            copy = self.out["tree"][f"{public_tree.STORE_MIGRATIONS}/{name}"].decode("utf-8")
            found = public_tree.scan_text(f"{FOLDER}/{name}", original, rules())
            with self.subTest(name=name):
                self.assertNotEqual(found, [])
                for finding in found:
                    self.assertNotIn(finding["match"].lower(), copy.lower())
                    self.assertNotEqual(copy.splitlines()[finding["line"] - 1], original.splitlines()[finding["line"] - 1])

    def test_the_check_finds_nothing_in_the_copies(self):
        copies = {path: data for path, data in self.out["tree"].items() if path.startswith(public_tree.STORE_MIGRATIONS + "/")}
        self.assertEqual(len(copies), len(APPLIED) + 1)
        self.assertEqual(public_tree.scan_files(copies, rules()), [])

    def test_the_same_check_still_finds_private_words_in_each_original(self):
        # The guard is in force: the originals would be refused, so the copies
        # pass because they were sanitized, not because anything was let through.
        for name in APPLIED:
            with self.subTest(name=name):
                self.assertNotEqual(public_tree.scan_files({f"{FOLDER}/{name}": on_disk(name)}, rules()), [])

    def test_no_allowlist_names_an_original(self):
        with open(os.path.join(ROOT, public_tree.BINARIES), encoding="utf-8") as handle:
            reviewed = public_tree.reviewed_binaries(handle.read())
        listed = {path for _, path in reviewed}
        for name in APPLIED:
            with self.subTest(name=name):
                for path in (f"{FOLDER}/{name}", f"{public_tree.STORE_MIGRATIONS}/{name}"):
                    self.assertNotIn(path, listed)
                    self.assertFalse(public_tree._match(path, public_tree.DENY))
                    self.assertFalse(public_tree._match(path, public_tree.PUBLIC_OWN))


class SqlCode(unittest.TestCase):
    def test_comments_go_and_code_stays(self):
        text = "-- a note\nCREATE TABLE t (a int); /* more\n/* nested */ still */ SELECT 1; -- end\n"
        # The block comment stays as one space, as Postgres reads it.
        self.assertEqual(public_tree.sql_code(text), "\nCREATE TABLE t (a int);   SELECT 1; \n")

    def test_a_line_comment_ends_at_a_carriage_return(self):
        # scan.l: a `--` comment runs over [^\n\r]; what follows a bare CR is code.
        self.assertEqual(public_tree.sql_code("SELECT 1; -- note\rDROP TABLE t;"), "SELECT 1; \rDROP TABLE t;")
        self.assertFalse(public_tree.same_sql("SELECT 1; -- note\rDROP TABLE t;\n", "SELECT 1; -- note\rDROP TABLE u;\n"))
        # CRLF files too: the comment may change, the code after it may not.
        self.assertTrue(public_tree.same_sql("-- private\r\nSELECT 1;\r\n", "-- public\r\nSELECT 1;\r\n"))
        self.assertFalse(public_tree.same_sql("-- private\r\nSELECT 1;\r\n", "-- public\r\nSELECT 2;\r\n"))

    def test_a_dollar_tag_may_hold_characters_past_ascii(self):
        # scan.l: dolq_start is [A-Za-z\200-\377_], so $é$ opens a body and the
        # `--` inside it is code.
        text = "SELECT $é$-- private$é$;\n"
        self.assertEqual(public_tree.sql_code(text), text)
        self.assertFalse(public_tree.same_sql(text, "SELECT $é$-- public$é$;\n"))
        self.assertFalse(public_tree.same_sql("SELECT $aé1$-- private$aé1$;\n", "SELECT $aé1$-- public$aé1$;\n"))
        self.assertFalse(public_tree.same_sql("SELECT $€$-- private$€$;\n", "SELECT $€$-- public$€$;\n"))

    def test_a_dollar_after_a_name_past_ascii_is_part_of_the_name(self):
        # ident_cont holds \200-\377 and $: `€$a$` is one name, so the `--`
        # after it opens a real comment, which may change.
        self.assertTrue(public_tree.same_sql("SELECT €$a$ -- private\n", "SELECT €$a$ -- public\n"))

    def test_a_block_comment_keeps_tokens_apart(self):
        # A comment separates tokens as a space does: a/**/b is two names.
        self.assertNotEqual(public_tree.sql_code("SELECT a/**/b FROM t;"), public_tree.sql_code("SELECT ab FROM t;"))
        self.assertFalse(public_tree.same_sql("SELECT a/**/b FROM t;", "SELECT ab FROM t;"))
        self.assertFalse(public_tree.same_sql("SELECT a/* /* x */ */b FROM t;", "SELECT ab FROM t;"))
        self.assertTrue(public_tree.same_sql("SELECT a/* private */b FROM t;", "SELECT a/* public */b FROM t;"))

    def test_comment_marks_inside_strings_and_bodies_are_code(self):
        text = "SELECT '-- not a comment', \"/* nor */\", $f$ -- body $f$, 'it''s'; -- gone\n"
        self.assertEqual(public_tree.sql_code(text), "SELECT '-- not a comment', \"/* nor */\", $f$ -- body $f$, 'it''s'; \n")

    def test_a_change_inside_a_string_is_a_change_of_code(self):
        self.assertNotEqual(public_tree.sql_code("SELECT 'a -- x';"), public_tree.sql_code("SELECT 'a -- y';"))

    def test_an_escaped_quote_in_an_e_string_does_not_end_it(self):
        # E'it\'s -- x' is one string in Postgres: the `--` is inside it, so a
        # change after it is a change of code, not of a comment.
        text = "SELECT E'it\\'s -- x'; DROP TABLE t;\n"
        self.assertEqual(public_tree.sql_code(text), text)
        self.assertFalse(public_tree.same_sql(text, "SELECT E'it\\'s -- x'; DROP TABLE u;\n"))
        self.assertFalse(public_tree.same_sql("SELECT e'a\\\\'; -- note\n", "SELECT e'a\\\\'; DROP TABLE t; -- note\n"))
        self.assertTrue(public_tree.same_sql("SELECT E'a\\'b'; -- private\n", "SELECT E'a\\'b'; -- public\n"))

    def test_a_plain_string_with_a_backslash_is_compared_both_ways(self):
        # With standard_conforming_strings off a plain '...' honours \' too;
        # a change that is code under either reading is refused.
        self.assertFalse(public_tree.same_sql("SELECT 'a\\'; -- x' ; SELECT 1;\n", "SELECT 'a\\'; -- y' ; SELECT 1;\n"))

    def test_an_identifier_ending_in_e_is_not_an_e_string(self):
        self.assertEqual(public_tree.sql_code("SELECT name'x\\' -- c\n"), "SELECT name'x\\' \n")


class StoreMigrationsRefuses(unittest.TestCase):
    def tree(self, **files):
        return {f"{FOLDER}/{name}": data.encode("utf-8") for name, data in files.items()}

    def full(self, body="CREATE TABLE t (a int);\n"):
        return {name: "-- private note\n" + body for name in public_tree.SANITIZED_MIGRATIONS}

    def test_a_word_in_a_comment_may_change_and_the_same_word_in_a_string_may_not(self):
        # store_migrations tells a comment from code: the scrub may rewrite the
        # `--` comment, but the same rewrite reaching a string literal that
        # only looks like a comment is a change of SQL, and is refused.
        body = "SELECT '-- private'; -- private note\n"
        original = self.tree(**{name: body for name in public_tree.SANITIZED_MIGRATIONS})
        comment_only = {path: b"SELECT '-- private'; -- public note\n" for path in original}
        everywhere = {path: data.replace(b"private", b"public") for path, data in original.items()}
        copies, failed = public_tree.store_migrations(original, comment_only)
        self.assertEqual(failed, [])
        self.assertEqual(len(copies), len(public_tree.SANITIZED_MIGRATIONS) + 1)
        copies, failed = public_tree.store_migrations(original, everywhere)
        self.assertEqual(len(failed), len(public_tree.SANITIZED_MIGRATIONS))
        self.assertEqual(sorted(copies), [f"{public_tree.STORE_MIGRATIONS}/README.md"])

    def test_a_scrub_inside_an_e_string_after_an_escaped_quote_is_refused(self):
        # E'it\'s -- private' is one string in Postgres (\' does not end it),
        # so the `--` after the escaped quote opens no comment: a scrub that
        # rewrites the word there changes the SQL and is refused, while the
        # real comment after the string may still change.
        body = "SELECT E'it\\'s -- private'; -- private note\n"
        original = self.tree(**{name: body for name in public_tree.SANITIZED_MIGRATIONS})
        comment_only = {path: b"SELECT E'it\\'s -- private'; -- public note\n" for path in original}
        everywhere = {path: data.replace(b"private", b"public") for path, data in original.items()}
        copies, failed = public_tree.store_migrations(original, comment_only)
        self.assertEqual(failed, [])
        self.assertEqual(len(copies), len(public_tree.SANITIZED_MIGRATIONS) + 1)
        copies, failed = public_tree.store_migrations(original, everywhere)
        self.assertEqual([f["check"] for f in failed],
                         [f"store migration {name}" for name in public_tree.SANITIZED_MIGRATIONS])
        self.assertEqual(sorted(copies), [f"{public_tree.STORE_MIGRATIONS}/README.md"])

    def test_a_scrub_after_a_carriage_return_or_in_a_dollar_body_past_ascii_is_refused(self):
        for body in ("SELECT 1; -- note\rCREATE TABLE private_t (a int);\n", "SELECT $é$-- private$é$;\n"):
            with self.subTest(body=body):
                original = self.tree(**{name: body for name in public_tree.SANITIZED_MIGRATIONS})
                everywhere = {path: data.replace(b"private", b"public") for path, data in original.items()}
                copies, failed = public_tree.store_migrations(original, everywhere)
                self.assertEqual(len(failed), len(public_tree.SANITIZED_MIGRATIONS))
                self.assertEqual(sorted(copies), [f"{public_tree.STORE_MIGRATIONS}/README.md"])

    def test_a_scrub_that_changes_the_sql_is_refused(self):
        original = self.tree(**self.full("CREATE TABLE private_t (a int);\n"))
        scrubbed = {path: data.replace(b"private", b"public") for path, data in original.items()}
        copies, failed = public_tree.store_migrations(original, scrubbed)
        self.assertEqual(len(failed), len(public_tree.SANITIZED_MIGRATIONS))
        self.assertNotIn(f"{public_tree.STORE_MIGRATIONS}/001_init.sql", copies)

    def test_a_named_migration_missing_is_refused(self):
        files = self.full()
        files.pop("035_page_tracker_link.sql")
        original = self.tree(**files)
        _copies, failed = public_tree.store_migrations(original, original)
        self.assertEqual([f["check"] for f in failed], ["store migration 035_page_tracker_link.sql"])

    def test_a_tree_without_the_store_gets_no_copies(self):
        self.assertEqual(public_tree.store_migrations({"README.md": b"x"}, {"README.md": b"x"}), ({}, []))

    def test_a_tree_with_the_store_but_no_migrations_is_refused(self):
        # A full export carries the store's code; its migrations folder gone
        # is a failure for every named migration, never an empty success.
        _copies, failed = public_tree.store_migrations({public_tree.STORE_CODE: b"# store\n"}, {public_tree.STORE_CODE: b"# store\n"})
        self.assertEqual(len(failed), len(public_tree.SANITIZED_MIGRATIONS))

    def scrubbed_key(self):
        """A tracker key of business.yml `tickets` (`KEY-1`): the build's
        real scrub rewrites it, every time, to `ticket 1` (scrubber)."""
        business = text_of("business.yml")
        keys = public_tree.tracker_keys(public_tree.miniyaml.loads(business))
        self.assertTrue(keys, "business.yml names no tracker key")
        word = f"{keys[0]}-1"
        scrub = public_tree.scrubber(business, "", text_of(public_tree.REPLACE))
        self.assertNotIn(word, scrub(f"CREATE TABLE \"{word}\" (a int); SELECT E'it\\'s -- {word}';"))
        return word

    def run_build(self, export):
        """The real build command over an export `export` makes; (status, said, files written)."""
        with tempfile.TemporaryDirectory() as public, mock.patch.object(public_tree, "export", export), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as said, mock.patch("sys.stderr", new_callable=io.StringIO):
            status = public_tree.main(["build", "--public", public, "--ref", "HEAD", "--repo", ROOT, "--no-verify"])
            return status, said.getvalue(), sorted(public_tree.read_tree(public))

    @unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
    def test_the_command_refuses_a_named_migration_missing_and_writes_nothing(self):
        def export(ref, into, repo=public_tree.ROOT):
            narrow_export(ref, into, repo)
            shutil.copy2(os.path.join(ROOT, public_tree.STORE_CODE), os.path.join(into, public_tree.STORE_CODE))
            os.remove(os.path.join(into, FOLDER, "035_page_tracker_link.sql"))
        status, said, written = self.run_build(export)
        self.assertEqual(status, 4, said)
        self.assertIn("store migration 035_page_tracker_link.sql: failed", said)
        self.assertEqual(written, [])

    @unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
    def test_the_command_refuses_the_store_without_its_migrations_and_writes_nothing(self):
        def export(ref, into, repo=public_tree.ROOT):
            narrow_export(ref, into, repo)
            shutil.copy2(os.path.join(ROOT, public_tree.STORE_CODE), os.path.join(into, public_tree.STORE_CODE))
            shutil.rmtree(os.path.join(into, FOLDER))
        status, said, written = self.run_build(export)
        self.assertEqual(status, 4, said)
        for name in public_tree.SANITIZED_MIGRATIONS:
            self.assertIn(f"store migration {name}: failed", said)
        self.assertEqual(written, [])

    @unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
    def test_the_command_refuses_a_scrub_that_changes_sql_and_writes_nothing(self):
        # The scrub's real rules rewrite a tracker key; put one in executable
        # SQL of a named migration (a table name) and the build refuses.
        word = self.scrubbed_key()

        def export(ref, into, repo=public_tree.ROOT):
            narrow_export(ref, into, repo)
            path = os.path.join(into, FOLDER, "001_init.sql")
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"CREATE TABLE \"{word}\" (a int);\n")
        status, said, written = self.run_build(export)
        self.assertEqual(status, 4, said)
        self.assertIn("store migration 001_init.sql: failed", said)
        self.assertEqual(written, [])

    @unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
    def test_the_command_refuses_a_scrub_inside_an_e_string_and_writes_nothing(self):
        # The same through the real build and the scrub's real rules: a tracker
        # key inside an E-string after an escaped quote and `--` is code, so
        # the scrub rewriting it is refused (exit 4) and nothing is written.
        word = self.scrubbed_key()

        def export(ref, into, repo=public_tree.ROOT):
            narrow_export(ref, into, repo)
            path = os.path.join(into, FOLDER, "001_init.sql")
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"SELECT E'it\\'s -- {word}';\n")
        status, said, written = self.run_build(export)
        self.assertEqual(status, 4, said)
        self.assertIn("store migration 001_init.sql: failed", said)
        self.assertEqual(written, [])


if __name__ == "__main__":
    unittest.main()
