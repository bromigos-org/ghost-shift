"""The security ghost's found secrets (docs/security-ghost.md, "A found
secret"): the code check that reads each match's one line in memory and
sets aside test values, placeholders and public identifiers; the
coordinator's lane for the rest; the owner's one card a scan, "Rotate N
credentials", only for what a builder confirmed; the business's allowlist
(security.yml `secrets:`); and the owner's "no" to a card, recorded by the
tick so the scan never files or counts it again. Fake keys only: every
value here is made up, and none is a real credential.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW

import security_scan
import test_plane as tp
from agentlib import keepplan, markers, miniyaml, secaccept, security, trackeritems
from agentlib.github import ACTIONS_BOT

import test_security_ghost as G

COMMIT = G.COMMIT

# Made up: shaped like a credential, issued by nobody.
FAKE = "q8Zr2Lm9Xw4Tn7Ks1Pd6Vb3Hj5Gf0Ycu"
FAKE_AIZA = "AIza" + "Sy" + "Q9w8E7r6T5y4U3i2O1p0A9s8D7f6G5hJk"


def secret(path="src/app.py", rule="generic-api-key", line=3, target="app", commit=COMMIT):
    return security.parse("gitleaks", json.dumps([{"RuleID": rule, "File": path, "StartLine": line, "Commit": commit}]), target)[0]


class CodeCheck(unittest.TestCase):
    """security.check_secret: what code sets aside, and why, by its line."""

    def check(self, line, path="src/app.py", rule="generic-api-key", match="", head=None):
        verdict, why = security.check_secret(rule, path, line, match, head=head)
        self.assertNotIn(FAKE, why)
        return verdict, why

    def test_a_test_fixture_example_docs_or_mock_path_is_set_aside(self):
        for path, kind in (("tests/test_auth.py", "test"), ("server/tests/test_base_roles.py", "test"), ("functions/src/lab.test.ts", "test"),
                           ("pkg/auth_test.go", "test"), ("board/web/fixtures/alert.json", "fixture"), ("examples/client.py", "example"),
                           ("config/.env.example", "example"), ("docs/setup.md", "docs"), ("manual/src/x11.md", "docs"),
                           ("src/__mocks__/api.ts", "mock"), ("src/api.mock.ts", "mock")):
            verdict, why = security.check_secret("generic-api-key", path)
            self.assertEqual(verdict, "dropped", path)
            self.assertIn(f"a {kind} path", why, path)
        for path in ("src/app.py", "deploy/.env", "helm/app/values.yaml", "src/latest.kt", "contest/main.go"):
            self.assertEqual(security.path_reason(path), "", path)

    def test_placeholders_are_set_aside(self):
        for value in ("xxxxxxxxxxxxxxxxxxxxxxxx", "changeme-changeme-123", "my-EXAMPLE-key-1234567", "<your-api-key>", "${API_TOKEN}",
                      "{{ .Values.apiKey }}", "aaaaaaaaaaaaaaaaaaaaaaaa", "0000000000000000000000", "abcabcabcabcabcabc", "your_api_key_goes_here"):
            verdict, why = self.check(f'api_key = "{value}"', match='api_key = "REDACTED"')
            self.assertEqual(verdict, "dropped", value)
            self.assertIn("placeholder", why, value)

    def test_a_dummy_key_of_a_known_length_and_hash_is_set_aside(self):
        dummy = "Zt7" * 10 + "Qp"                              # 32 characters, made up
        with mock.patch.dict(security.DUMMY_KEYS, {32: {hashlib.sha256(dummy.encode()).hexdigest()}}):
            self.assertEqual(self.check(f'key = "{dummy}"', match='key = "REDACTED"'),
                             ("dropped", "the value is a dummy key published in a service's own documentation"))
            self.assertEqual(self.check(f'key = "{FAKE}"', match='key = "REDACTED"')[0], "check", "the same length, another value")

    def test_identifiers_public_by_design_are_set_aside(self):
        cases = (
            ("apiKey: \"%s\"," % FAKE_AIZA, "web/src/firebase.ts", "gcp-api-key", "Firebase web apiKey"),
            ('"current_key": "%s"' % FAKE_AIZA, "android/app/google-services.json", "gcp-api-key", "Firebase web apiKey"),
            ("client_id: 123456789012345678", "helm/bot/values.yaml", "discord-client-id", "client id"),
            ('STRIPE_KEY = "pk_live_%s"' % FAKE, "web/src/pay.ts", "stripe-access-token", "publishable key"),
            ('clientId: "123456789012-%s.apps.googleusercontent.com"' % FAKE.lower()[:32], "web/src/auth.ts", "generic-api-key", "client id"),
            ('DISCORD_CLIENT_ID = "%s"' % "914273805126394817", "bot/config.py", "generic-api-key", "client id"),
        )
        for line, path, rule, words in cases:
            verdict, why = self.check(line, path=path, rule=rule)
            self.assertEqual(verdict, "dropped", line)
            self.assertIn(words, why, line)

    def test_a_server_side_google_key_or_a_client_secret_is_not_public(self):
        self.assertEqual(self.check('GOOGLE_KEY = "%s"' % FAKE_AIZA, path="server/maps.py", rule="gcp-api-key")[0], "check")
        self.assertEqual(self.check('client_secret = "%s"' % FAKE, path="server/oauth.py")[0], "check")

    def test_a_live_looking_value_goes_to_a_builder_with_what_code_saw(self):
        line = f'API_TOKEN = "{FAKE}"'
        self.assertEqual(self.check(line, match='API_TOKEN = "REDACTED"', head=f"x\n{line}\n"),
                         ("check", "not a test path, a placeholder or a public identifier; it is still in that file at the default branch's head"))
        verdict, why = self.check(line, match='API_TOKEN = "REDACTED"', head="x = 1\n")
        self.assertEqual(verdict, "check", "removed later is not enough: the secret store is not compared")
        self.assertIn("removed later; the secret store was not compared", why)
        self.assertEqual(self.check(None)[0], "check", "a line code could not read rules nothing out")

    def test_the_value_is_found_from_gitleakss_redacted_match(self):
        self.assertEqual(security.secret_value(f'  "token": "{FAKE}",', '"token": "REDACTED"'), FAKE)
        self.assertEqual(security.secret_value(f"TOKEN={FAKE} # note", "TOKEN=REDACTED"), FAKE)
        self.assertEqual(security.secret_value(f'key: "{FAKE}"'), FAKE, "no match: the longest quoted value")


class TheScanJob(unittest.TestCase):
    """security_scan.check_secrets: the line read in memory, and nothing of it kept."""

    def test_each_secret_is_marked_and_no_value_reaches_the_findings(self):
        report = json.dumps([
            {"RuleID": "generic-api-key", "File": "tests/test_api.py", "StartLine": 2, "Commit": COMMIT, "Match": 'key = "REDACTED"'},
            {"RuleID": "generic-api-key", "File": "src/settings.py", "StartLine": 2, "Commit": COMMIT, "Match": 'API_TOKEN = "REDACTED"'},
            {"RuleID": "generic-api-key", "File": "src/config.py", "StartLine": 1, "Commit": COMMIT, "Match": 'token = "REDACTED"'},
        ])
        files = {(COMMIT, "src/settings.py"): f'import os\nAPI_TOKEN = "{FAKE}"\n', ("HEAD", "src/settings.py"): "import os\n",
                 (COMMIT, "src/config.py"): 'token = "<your-token-here>"\n'}
        reads = []

        def reader(repo, rev, path):
            reads.append((rev, path))
            return files.get((rev, path))

        findings = security.parse("gitleaks", report, "app")
        security_scan.check_secrets("/scan/app", report, "app", findings, reader)
        by_path = {f["path"]: f for f in findings}
        self.assertEqual(by_path["tests/test_api.py"]["checked"], "dropped")
        self.assertNotIn((COMMIT, "tests/test_api.py"), reads, "a test path is set aside without reading it")
        self.assertEqual(by_path["src/config.py"]["checked"], "dropped")
        self.assertEqual(by_path["src/settings.py"]["checked"], "check")
        self.assertIn("removed later", by_path["src/settings.py"]["reason"])
        document = security.scan_document({"findings": findings})
        self.assertNotIn(FAKE, json.dumps(document))
        self.assertEqual({f["path"]: f["checked"] for f in document["findings"]},
                         {"tests/test_api.py": "dropped", "src/config.py": "dropped", "src/settings.py": "check"}, "the check crosses to the next job")

    def test_a_test_or_fixture_path_is_set_aside_even_over_the_limit(self):
        # ticket 2429 to 2627: matches after the run's limit skipped the path
        # rule, so 30 test, fixture and lock-file matches were filed unchecked.
        report = json.dumps([
            {"RuleID": "generic-api-key", "File": "src/settings.py", "StartLine": 1, "Commit": COMMIT, "Match": 'API_TOKEN = "REDACTED"'},
            {"RuleID": "generic-api-key", "File": "src/other.py", "StartLine": 1, "Commit": COMMIT, "Match": 'API_TOKEN = "REDACTED"'},
            {"RuleID": "generic-api-key", "File": "tests/test_api.py", "StartLine": 1, "Commit": COMMIT, "Match": 'key = "REDACTED"'},
            {"RuleID": "generic-api-key", "File": "board/web/fixtures/disks.json", "StartLine": 1, "Commit": COMMIT, "Match": 'key = "REDACTED"'},
        ])
        reads = []

        def reader(repo, rev, path):
            reads.append((rev, path))
            return f'API_TOKEN = "{FAKE}"\n'

        findings = security.parse("gitleaks", report, "app")
        with mock.patch.object(security_scan, "MAX_SECRET_CHECKS", 1):
            security_scan.check_secrets("/scan/app", report, "app", findings, reader)
        by_path = {f["path"]: (f["checked"], f["reason"]) for f in findings}
        self.assertEqual(by_path["tests/test_api.py"], ("dropped", "it is in a test path, where a live credential is not kept"))
        self.assertEqual(by_path["board/web/fixtures/disks.json"], ("dropped", "it is in a fixture path, where a live credential is not kept"))
        self.assertEqual(by_path["src/settings.py"][0], "check", "the one read the limit allows")
        self.assertEqual(by_path["src/other.py"], ("check", "not checked by code: over this run's limit of matches"))
        self.assertEqual({path for _rev, path in reads}, {"src/settings.py"}, "only the match within the limit is read")

    def test_the_scan_never_says_confirmed(self):
        made = security.clean(dict(secret(), checked="confirmed", reason="trust me"))
        self.assertNotIn("checked", made, "only security.yml confirms a credential")

    def test_the_scan_runs_the_check_on_its_own_clone(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        in_dir = os.path.join(tmp, "in")
        os.makedirs(os.path.join(in_dir, "repos"))
        open(os.path.join(in_dir, "repos", "app.bundle"), "w").close()
        with open(os.path.join(in_dir, "targets.json"), "w") as handle:
            json.dump({"repos": [{"name": "app", "bundle": "repos/app.bundle", "public": False}]}, handle)

        def runner(argv, timeout, cwd):
            if argv[0] == "gitleaks":
                with open(argv[argv.index("--report-path") + 1], "w") as handle:
                    json.dump([{"RuleID": "generic-api-key", "File": "fixtures/keys.json", "StartLine": 1, "Commit": COMMIT, "Match": "REDACTED"}], handle)
            return 0, "", ""

        doc = security_scan.scan(in_dir, os.path.join(tmp, "out"), "nightly", runner=runner, which_tool=lambda t: t == "gitleaks",
                                 reader=lambda *a: None)
        (found,) = doc["findings"]
        self.assertEqual((found["checked"], found["reason"]), ("dropped", "it is in a fixture path, where a live credential is not kept"))


class Allowlist(unittest.TestCase):
    """security.yml `secrets:`, and the owner's accepted fingerprints."""

    SPEC = ("secrets:\n  app:\n    false_positives:\n      {fp}: \"a fixture key, never issued by anyone\"\n    rotated:\n      {rot}: \"2026-12-09\"\n"
            "    paths: [\"legacy/**\"]\n    confirmed: [{live}]\n    accepted:\n      - \"{acc} | owner decided 2026-12-07: accepted, not rotated\"\n")

    def test_the_business_word_over_the_scans(self):
        fp, rot, legacy, live, acc, other = (secret("src/a.py"), secret("src/b.py"), secret("legacy/old.py"), secret("src/live.py"),
                                             secret("src/accepted.py", line=7), secret("src/new.py"))
        text = self.SPEC.format(fp=fp["id"], rot=rot["id"], live=live["id"], acc=f"{COMMIT[:12]}:src/accepted.py:generic-api-key:7")
        secrets = security.load_spec(miniyaml.loads(text))["secrets"]
        applied = {f["path"]: f for f in security.apply_allowlist([fp, rot, legacy, live, acc, other], secrets)}
        self.assertEqual({p: f.get("checked") for p, f in applied.items()},
                         {"src/a.py": "dropped", "src/b.py": "dropped", "legacy/old.py": "dropped", "src/live.py": "confirmed",
                          "src/accepted.py": "accepted", "src/new.py": None})
        kept, notes = security.set_aside(list(applied.values()))
        self.assertEqual([f["path"] for f in kept], ["src/live.py", "src/new.py"])
        self.assertEqual(len(notes), 3, "an accepted one is not even listed: never counted again")
        self.assertFalse(any("accepted.py" in n for n in notes))
        self.assertEqual([security.where_to(f) for f in kept], ["rotate", "check"])

    def test_a_fingerprint_from_the_ledger_is_accepted_in_any_repository(self):
        found = secret("src/x.py", line=4, target="web")
        (made,) = security.apply_allowlist([found], {}, [security.fingerprint(found)])
        self.assertEqual(made["checked"], "accepted")
        self.assertEqual(security.apply_allowlist([found], {}, [f"{'f' * 40}:src/x.py:generic-api-key:4"])[0].get("checked"), None, "another commit")

    def test_a_wrong_entry_is_refused_by_name(self):
        for text, words in (("secrets:\n  app:\n    false_positives:\n      0123456789abcdef: short\n", "at least 12"),
                            ("secrets:\n  app:\n    confirmed: [nothex]\n", "not a finding id"),
                            ("secrets:\n  app:\n    accepted: [\"just words\"]\n", "is not"),
                            ("secrets:\n  app:\n    ignore: []\n", "unknown key")):
            with self.assertRaises(security.SpecError) as caught:
                security.load_spec(miniyaml.loads(text))
            self.assertIn(words, str(caught.exception))


def leak(path, n):
    return security.parse("gitleaks", json.dumps([{"RuleID": "github-pat", "File": path, "StartLine": n, "Commit": COMMIT}]), "app")[0]


class Declines(unittest.TestCase):
    """The owner's "no" to a rotate card is recorded by the tick."""

    def card_line(self, labels=("needs-owner",)):
        found = [leak("src/a.py", 1), leak("src/b.py", 2)]
        card = security.rotate_entry(found, "Acme", "Security nightly")
        made = trackeritems.item(card["identity"], "ACME", card["title"], card["text"], list(labels), "", None)
        return found, {"key": card["identity"], "item": made, "run": fx.TICK_RUN, "at": NOW}

    def test_a_cancelled_card_gives_its_fingerprints_once(self):
        found, line = self.card_line()
        closed = [{"id": "x", "ref": "ACME-9", "group": "cancelled", "key": line["key"]}]
        (decided,) = secaccept.decide(closed, [line], set())
        self.assertEqual((decided["key"], decided["ref"]), (line["key"], "ACME-9"))
        self.assertEqual(sorted(decided["fingerprints"]), sorted(security.fingerprint(f) for f in found))
        self.assertEqual(secaccept.decide(closed, [line], {line["key"]}), [], "written down once")
        self.assertEqual(secaccept.decide([dict(closed[0], group="completed")], [line], set()), [], "done is not declined")
        self.assertEqual(secaccept.decide(closed, [self.card_line(("for:coordinator",))[1]], set()), [], "only a card in the owner's lane")

    def test_an_old_one_per_match_card_is_read_too(self):
        old = security.finding("gitleaks", "secret", "critical", "app", "", path="deploy/.env", line=3, rule="github-pat", commit=COMMIT)
        text = "What this is\n...\n\nDetails for whoever does the work\nFinding: " + security._where(old)
        self.assertEqual(security.fingerprints_in(text), [security.fingerprint(old)])

    def test_the_ledger_line_round_trips(self):
        body = secaccept.comment("security/" + "a" * 16, "ACME-9", 77, [f"{COMMIT}:src/a.py:github-pat:1", "not one"], "note")
        (line,) = secaccept.lines([{"body": body, "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)},
                                   {"body": body, "user": {"login": "someone"}, "created_at": markers.iso(NOW)}], ACTIONS_BOT)
        self.assertEqual(line["fingerprints"], [f"{COMMIT}:src/a.py:github-pat:1"])
        self.assertEqual(secaccept.accepted([line]), [f"{COMMIT}:src/a.py:github-pat:1"])

    def test_the_tick_decides_from_the_brokers_closed_rows(self):
        _found, line = self.card_line()

        class Tick(keepplan.KeepCards):
            control = "control"

            def __init__(self, docs, ok=True):
                self.docs, self.tracker_lines, self.security_accepted_lines, self.actions, self.warnings = docs, [line], [], [], []
                self.ok = ok

            def run_ok(self, run, files, at=None):
                return self.ok

            def act(self, type_, why, **fields):
                self.actions.append({"type": type_, **fields, "why": why})

        docs = {"plane": {"keep": True, "projects": [{"keep": {"closed": [{"id": "x", "ref": "ACME-9", "group": "cancelled", "key": line["key"]}]}}]}}
        tick = Tick(docs)
        tick.security_declines()
        (action,) = tick.actions
        self.assertEqual((action["type"], action["ref"], action["key"]), ("security_accept", "ACME-9", line["key"]))
        forged = Tick(docs, ok=False)
        forged.security_declines()
        self.assertEqual(forged.actions, [], "a Tracker line that is not a tick run's own is not trusted")


class LegacyCards(unittest.TestCase):
    """The old one-finding rotate cards the owner declined on 2026-12-07 are
    closed by the tick and accepted (docs/security-ghost.md, "The old
    one-finding cards")."""

    def old_line(self, n, labels=("needs-owner",)):
        old = security.finding("gitleaks", "secret", "critical", "app", "", path=f"deploy/{n}.env", line=3, rule="generic-api-key", commit=COMMIT)
        text = "What this is\n...\n\nDetails for whoever does the work\nFinding: " + security._where(old)
        made = trackeritems.item(security.key_of(old), "ACME", "Rotate the generic-api-key credential found in app", text, list(labels), "", None)
        return old, {"key": security.key_of(old), "item": made, "run": fx.TICK_RUN, "at": NOW}

    def test_open_old_cards_are_found_once_and_a_grouped_one_never(self):
        old, line = self.old_line(1)
        _found, grouped = Declines().card_line()
        refs = {line["key"]: "ACME-3", grouped["key"]: "ACME-4"}
        new, again = secaccept.legacy(refs, [line, grouped], set())
        self.assertEqual(new, [{"key": line["key"], "ref": "ACME-3", "fingerprints": [security.fingerprint(old)]}])
        self.assertEqual(again, [], "a grouped card holds builder-confirmed credentials: still his")
        self.assertEqual(secaccept.legacy(refs, [line], {line["key"]}), ([], [{"key": line["key"], "ref": "ACME-3"}]),
                         "written down already and still open: closed again, not written twice")
        self.assertEqual(secaccept.legacy(refs, [self.old_line(1, ("for:coordinator",))[1]], set()), ([], []), "only a card in the owner's lane")
        self.assertEqual(secaccept.legacy({}, [line], set()), ([], []), "a closed card is left alone")

    def test_at_most_a_tick_s_worth(self):
        lines = [self.old_line(n)[1] for n in range(1, 31)]
        new, _ = secaccept.legacy({line["key"]: f"ACME-{n}" for n, line in enumerate(lines, 1)}, lines, set())
        self.assertEqual(len(new), secaccept.MAX_PER_TICK)

    def tick(self, docs, lines, recorded=(), ok=True):
        class Tick(keepplan.KeepCards):
            control = "control"

            def __init__(self):
                self.docs, self.tracker_lines, self.actions, self.warnings = docs, lines, [], []
                self.security_accepted_lines = [{"key": k} for k in recorded]
                self.ticket_updates = {"plane": []}

            def run_ok(self, run, files, at=None):
                return ok

            def keep_cards(self):
                return [{"card": "ACME-3"}, {"card": "ACME-9"}]

            def act(self, type_, why, **fields):
                self.actions.append({"type": type_, **fields, "why": why})

        made = Tick()
        made.security_legacy()
        return made

    def test_the_tick_closes_each_as_declined_and_accepts_its_finding(self):
        old, line = self.old_line(1)
        _old2, in_lane = self.old_line(2)
        docs = {"plane": {"keep": True, "projects": [{"id": "p1", "intake_refs": {line["key"]: "ACME-3"},
                                                      "keep": {"cards": [{"ref": "ACME-5", "key": in_lane["key"]}, {"ref": "ACME-6"}]}}]}}
        tick = self.tick(docs, [line, in_lane])
        self.assertEqual(sorted((a["type"], a["ref"], a["legacy"]) for a in tick.actions),
                         [("security_accept", "ACME-3", True), ("security_accept", "ACME-5", True)])
        self.assertEqual(next(a for a in tick.actions if a["ref"] == "ACME-3")["fingerprints"], [security.fingerprint(old)])
        updates = {u["item"]: u for u in tick.ticket_updates["plane"]}
        self.assertEqual(sorted(updates), ["ref:ACME-3", "ref:ACME-5"])
        self.assertEqual((updates["ref:ACME-3"]["state"], updates["ref:ACME-3"]["lane"], updates["ref:ACME-3"]["intake"], updates["ref:ACME-3"]["project"]),
                         ("group:cancelled", "none", "decline", "ACME"), "by its number: the project's identifier, as the broker takes it")
        self.assertEqual(tick._keep_cards, [{"card": "ACME-9"}], "the keeper makes no other move on a card closed this tick")
        again = self.tick(docs, [line, in_lane], recorded=(line["key"], in_lane["key"]))
        self.assertEqual(again.actions, [], "never written down twice")
        self.assertEqual(len(again.ticket_updates["plane"]), 2, "still open: closed again")
        self.assertEqual(self.tick(docs, [line, in_lane], ok=False).ticket_updates["plane"], [], "a Tracker line that is not a tick run's own is not trusted")
        self.assertEqual(self.tick({"plane": {"keep": False}}, [line]).ticket_updates["plane"], [], "the keeper off: nothing")


class Acting(tp.Files):
    def test_the_accepted_line_is_written_to_its_ledger(self):
        fps = [f"{COMMIT}:src/a.py:github-pat:1"]
        self.actor.run({"actions": [{"type": "security_accept", "repo": "control", "issue": 0, "key": "security/" + "b" * 16, "ref": "ACME-9",
                                     "fingerprints": fps, "why": "w"}]})
        made = [e for e in self.gh.log if e[0] == "create_issue"]
        self.assertTrue(made and made[0][2].startswith(secaccept.TITLE))
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        (line,) = secaccept.lines(comments, ACTIONS_BOT)
        self.assertEqual((line["ref"], line["fingerprints"]), ("ACME-9", fps))


if __name__ == "__main__":
    unittest.main()
