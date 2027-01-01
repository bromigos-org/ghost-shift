"""What a log of the lab may still say once it is masked (scripts/agentlib/labmask.py; docs/lab-reads.md)."""

import json
import re
import os
import random
import string
import sys
import time
import traceback
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import labmask  # noqa: E402

# Made here, of the shapes only: none was ever a credential.
RANDOM = random.Random(7)
FORGE = "".join(RANDOM.choice("0123456789abcdef") for _ in range(40))
LETTERS = "".join(RANDOM.choice("abcdef") for _ in range(40))
URLSAFE = "".join(RANDOM.choice(string.ascii_letters + string.digits + "-_") for _ in range(43))
BASE64 = "".join(RANDOM.choice(string.ascii_letters + string.digits + "+/") for _ in range(64))
HEAD, TAIL = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
KEY = "\n".join([HEAD, *(BASE64[n:] + BASE64[:n] for n in range(6)), TAIL])


def said(line: str) -> str:
    """The line, masked in the middle of a log."""
    return labmask.mask(f"[first]\n{line}\n[last]")[0].split("\n", 1)[1].rsplit("\n", 1)[0]


class Copies(unittest.TestCase):
    def test_the_brokers_copies_are_these_files(self):
        for name in ("labmask.py", "scrub.py", "linkpasswords.py"):
            with self.subTest(name), open(os.path.join(ROOT, "scripts", "agentlib", name), "rb") as one, open(os.path.join(ROOT, "broker", name), "rb") as other:
                self.assertEqual(one.read(), other.read(), f"cp scripts/agentlib/{name} broker/{name}")


class Mask(unittest.TestCase):
    def test_an_address_in_a_files_name(self):
        for name in ("logs/ip2001:db8:1:2:3:4:5:6.log", "ip2001:db8::17.log", "hostfd00:db8::17"):
            self.assertNotIn("db8", labmask.mask(f"remote: error: File {name} is 150.00 MB")[0], name)
        for name in ("logs/192.0.2.1.1.gz", "192.0.2.1.log", "backup-192.0.2.1.tar", "192.0.2.1.2026.txt", "logs/192.0.2.1.1", "192.0.2.1.10.gz", "backup-20261222.192.0.2.1.tar"):
            self.assertNotIn("192.0.2.1", labmask.mask(f"remote: error: File {name} is 150.00 MB; this exceeds GitHub's file size limit")[0], name)

    def test_what_a_log_needs_stays(self):
        for line in ('{"at": "2026-12-21T07:41:02Z", "event": "fetched", "repo": "example/web", "seconds": 0.4}',
                     "pod shift-controller-7f9c6d5b8-x2x4z in shift-controller-example restarted 12 times, exit code 137",
                     "File \"/usr/local/lib/python3.13/site-packages/urllib/request.py\", line 1319, in do_open",
                     "ConnectionRefusedError: [Errno 111] Connection refused",
                     "dial tcp: lookup session-store.session-store.svc.cluster.local: no such host",
                     "merged example/web#1234 at 12:34:56 (attempt=3, run=50428150571)",
                     "ticket 4637 took 1.25 s; v1.32.4+k3s1; std::io::Error; crate::de::Deserialize",
                     "example/web#1234: fix the build", "issue #123:fix the retry", "why? because /a/b was gone"):
            self.assertEqual(said(line), line)

    def test_a_commit_keeps_eight(self):
        self.assertEqual(said(f"took {FORGE} from main"), f"took {FORGE[:8]}[REDACTED] from main")
        self.assertEqual(said(f"image web@sha256:{FORGE}{FORGE[:24]}"), f"image web@sha256:{FORGE[:8]}[REDACTED]")

    def test_a_credential_of_any_shape_goes(self):
        for name, secret in (("forge token", FORGE), ("forge token with no digit", LETTERS), ("url-safe", URLSAFE), ("base64", BASE64)):
            for line in (f"using {secret} now", f'{{"value": "{secret}"}}', f"x={secret}", secret, f"https://host.example/a/{secret}/b"):
                out = said(line)
                self.assertFalse([n for n in range(len(secret) - 11) if secret[n:n + 12] in out], f"{name}: {line[:20]}")

    def test_a_piece_of_a_forge_token_goes(self):
        for size in range(12, 40):
            piece = FORGE[:size]
            self.assertNotIn(piece[:12], said(f"using {piece} now"), size)

    def test_a_key_cut_anywhere_goes(self):
        lines = KEY.split("\n")
        for start in range(len(lines)):
            for text in ("\n".join(lines[start:] + ["after it"]), "\n".join(["before it"] + lines[:start + 1])):
                out = labmask.mask(text)[0]
                self.assertFalse([n for n in range(len(BASE64) - 7) if BASE64[n:n + 8] in out], (start, text[:30]))
        self.assertIn("after it", labmask.mask(f"[x]\n{KEY}\n[y] after it [z]")[0])
        self.assertNotIn("MII", said(KEY.replace("PRIVATE KEY", "PGP PRIVATE KEY BLOCK").replace(BASE64[:3], "MII")))

    def test_a_run_at_either_end_goes_whatever_its_length(self):
        self.assertEqual(labmask.mask("f3a9 was cut\n[..] and ab1")[0], "[REDACTED] was cut\n[..] and [REDACTED]")

    def test_people_and_addresses_go(self):
        for line, kept in (("from someone@mail.example.org: hello", "from [REDACTED]: hello"),
                           ("user=some%40mail.example.org", "user=[REDACTED]"),
                           (json.dumps({"error": "addresses:\n2001:db8:1:2:3:4:5:6\n10." + "0.0.7\n"}), '{"error": "addresses: [REDACTED] ⏎[REDACTED] ⏎"}'), ("Author: alice@buildhost", "Author: [REDACTED]"), ("Author: bob@7f9c6d5b8", "Author: [REDACTED]"), ("ssh alice@buildhost:22 now", "ssh [REDACTED]:22 now"),
                           ("GET /profile/%40%3D5Falice%3Achat.example/x", "GET /profile/[REDACTED]/x"), ("Author: Jane <jane@workstation> now", "Author: Jane <[REDACTED]> now"), ("by 49699333+some[bot]@users.noreply.example.com now", "by [REDACTED] now"),
                           ("got 'alice@mirror-pod.(none)')", "got [REDACTED]')"), ("from alice@localhost now", "from [REDACTED] now"),
                           ("uses: actions/checkout@v4 at main@{1}", "uses: actions/checkout@v4 at main@{1}"), ("@some.one:chat.example said", "[REDACTED] said"), ("in !AbC123:chat.example", "in [REDACTED]"),
                           ("peer 192.0.2.17:443 closed", "peer [REDACTED]:443 closed"), ("peer 2001:db8::7 closed", "peer [REDACTED] closed"),
                           ("GET /_matrix/client/v3/profile/@alice:chat.example HTTP/1.1", "GET /_matrix/client/v3/profile/[REDACTED] HTTP/1.1"),
                           ("GET /profile/%40alice%3Achat.example/x", "GET /profile/[REDACTED]/x"),
                           ("GET /profile/%40%2Bbot%3Achat.example", "GET /profile/[REDACTED]"),
                           ("GET /profile/%40alice%2Fwork%3Achat.example/x", "GET /profile/[REDACTED]/x"), ("from @alice:[fe80::1] now", "from [REDACTED] now"),
                           ('from "alice smith"@mail.example.org now', "from [REDACTED] now"), ("peer fe80:: up", "peer [REDACTED] up"), ("listen tcp [::]:8080", "listen tcp [[REDACTED]]:8080"),
                           ("@alice:chat.example" * 30, "[REDACTED]" * 30),
                           ("peer:192.0.2.17:443 closed", "peer:[REDACTED]:443 closed"), ("2001:db8::7: closed", "[REDACTED]: closed"),
                           ("peer:2001:db8::7 closed", "peer:[REDACTED] closed"), ("at ::ffff:192.0.2.17 now", "at [REDACTED] now"),
                           ("mac aa:bb:cc:dd:ee:0f up", "mac [REDACTED] up"),
                           ("GET /search?q=it's+private HTTP/1.1", "GET /search?[REDACTED] HTTP/1.1"),
                           ("GET /search?q=private+words HTTP/1.1", "GET /search?[REDACTED] HTTP/1.1"),
                           ("https://a.example/cb#access_token=abc", "https://a.example/cb#[REDACTED]")):
            out = said(line)
            self.assertEqual(out, kept)

    def test_a_quoted_password_goes_whole(self):
        for line in ('password="correct horse battery staple" next', "{'passphrase': 'correct horse battery staple'}",
                     '{"msg": "{\\"password\\": \\"correct horse battery staple\\"}"}', 'secret = "correct horse battery staple',
                     'password="abc;horse staple"', 'pwd="abc horse staple"', 'password:     "abc horse staple"', '{"password":"abc\\"horse staple"}',
                     '{"a": "{\\"password\\": \\"abc\\\\\\"horse staple\\"}"}', "api_key.value = 'abc horse staple'",
                     json.dumps({"error": 'password:\n  "P4ss horse staple"'}), 'password="abc\nP4ss!horse staple" next',
                     '[x] password="unfinished\n[y] password="P4ss!horse staple"', 'password = f"P4ss!horse staple{suffix}"', 'password = ("P4ss!horse staple")',
                     "{'password': ['P4ss!horse staple']}", 'Remove password “P4ss! horse” from config', "Fix password='James\u2019!S3cret horse'", json.dumps({"title": "Fix password='James\u2019!S3cret horse'"}), "password=\u201dS3cret horse\u201d", json.dumps({"title": "Remove default password: `'P4ss! horse'`"}), "the token `P4ss! horse` is old",
                     json.dumps({"title": "Remove password='don\u2019t P4ss! horse'"}, ensure_ascii=False), "password='don't P4ss! horse'", json.dumps({"title": "Remove default password “P4ss! horse”"}),
                     json.dumps({"title": 'Fix config["password"] = "P4ss! horse"'}), json.dumps({"title": 'os.getenv("PASSWORD", "P4ss! horse")'}), 'Remove password "P4ss! horse" from config', "the token was 'P4ss horse' once", json.dumps({"title": 'Remove password "P4ss! horse" from config', "repo": "x"}),
'connect(password=os.getenv("DB_PASSWORD", "P4ss!horse staple"))', 'x = os.getenv("DB_PASSWORD", "P4ss!horse staple")', 'config["password"] = "P4ss!horse staple"', "os.environ['DB_PASSWORD'] = 'P4ss!horse staple'", "password = r'''P4ss\\word!horse staple''' x",
                     'password = """P4ss\nword!horse staple""" x', 'password: str = "P4ss horse!staple"', "db_password: Optional[str]='P4ss horse!staple'",
                     'password="abc\\"de\nP4ss horse!staple" next',
                     "{'password': b'P4ss horse staple'}", json.dumps({"msg": str({"password": """x'horse"staple!"""})}), json.dumps({"password": """x'horse"staple!"""}), '"password":\n  "abc horse staple"'):
            out = said(line)
            self.assertNotIn("horse", out)
            self.assertNotIn("staple", out)

    def test_a_traceback_cut_in_a_head_or_kept_as_a_list_of_lines(self):
        import traceback
        lines = ["Traceback (most recent call last):", '  File "/app/mirror.py", line 12, in push', '    client.login("bot", "P4ss!xyz")', "    connect('bot', 'P4ss!xyz')", "ValueError: no"]
        whole = "\n".join(lines)
        head = whole.index("mirror.py")
        for at in range(head - 8, whole.index("login")):
            self.assertNotIn("xyz", labmask.mask(whole[at:])[0], whole[at:at + 40])
        for text in (json.dumps({"trace": lines, "repo": "shop"}), repr(lines)):
            out = said(text)
            self.assertNotIn("xyz", out, text)
            self.assertIn("ValueError: no", out)
            self.assertIn("client.login(", out)
        try:
            try:
                raise ValueError("no")
            except ValueError as error:
                raise ExceptionGroup("two", [error])
        except ExceptionGroup:
            whole = traceback.format_exc()
        planted = whole.replace('raise ValueError("no")', 'fetch("bot", "P4ss!xyz")').replace("raise ExceptionGroup(", 'fetch("bot", "P4ss!xyz", ')
        self.assertEqual(planted.count("P4ss!xyz"), 3, planted)
        for text in (planted, json.dumps({"trace": planted}), json.dumps({"trace": planted.splitlines()}), str(planted.splitlines())):
            self.assertNotIn("xyz", said(text), text)
        for word in ("Repo", "Error", "app.Error", "    File"):
            code = "\n".join(("Traceback (most recent call last):", '  File "/app/x.py", line 3, in push', f'    notify(f"Merge failed{chr(92)}n{word}: {{repo}}", "bot", "P4ss!xyz")',
                              "mirror.Refused: no", ""))
            for text in (code, json.dumps({"trace": code}), json.dumps({"log": json.dumps({"trace": code})}), repr(code)):
                self.assertNotIn("xyz", said(text), text)
                self.assertIn("mirror.Refused: no", said(text))
        self.assertNotIn("xyz", said(json.dumps(json.dumps(lines))), "to its end, where the items' own ends cannot be told")
        try:
            exec(compile('\n\nraise ValueError("x")', __file__, "exec"))
        except ValueError:
            self.assertIn("ValueError: x", said(json.dumps({"trace": traceback.format_exc().splitlines()})))

    def test_a_password_named_in_quotes_in_a_sentence(self):
        for title in ("Change 'password' from 'P4ss!xyz' to env", "Change `password` from `P4ss!xyz` to env", 'Change "token" from "P4ss!xyz" to env',
                      "Rotate password: 'P4ss!xyz' to 'N3w!xyz'", 'Rotate password="P4ss!xyz" -> "N3w!xyz"', "password `P4ss!xyz` and `N3w!xyz`",
                      'Fix password: **"P4ss!xyz"**', 'Fix password: **\'P4ss!xyz\'**', 'Secret (was "P4ss!xyz", now _"N3w!xyz"_)', "The password we had there before, '*P4ss!xyz*'"):
            for line in (title, json.dumps({"event": "merged", "title": title, "pull": 7})):
                self.assertNotIn("xyz", said(line), line)
        for alias in ("https://matrix.to/#/#ops:matrix", "join #ops:matrix", "join #o:matrix.example", "Fix https://matrix.to/#/#123:matrix", "https://matrix.to/#/#123:matrix.example"):
            self.assertNotIn("matrix\n", said(alias).replace(".example", "") + "\n", alias)
        for alias in ("https://matrix.to/#/%23caf%C3%A9%3Amatrix.org", "join #caf\u00e9:matrix.org", "https://matrix.to/#/#caf%C3%A9:matrix.org", "ask @\u0438\u0432\u0430\u043d:matrix.org"):
            for text in (alias, json.dumps({"title": alias})):
                self.assertNotIn("matrix.org", said(text), text)
                self.assertNotIn("caf", said(text), text)
        for alias in ("Fix https://matrix.to/#/#r&d:matrix.org", "join #r&d:matrix.org", "join #(ops)!:matrix.org", "https://matrix.to/#/%23r%26d%3Amatrix.org"):
            for text in (alias, json.dumps({"title": alias})):
                self.assertNotIn("matrix.org", said(text), text)
                self.assertNotIn("ops", said(text), text)
        for uri in ("matrix:u/alice:example.org", "matrix:r/ops:example.org", "matrix:roomid/abc:example.org/e/def?via=example.org", "join #team\u2019s-room:example.org"):
            for text in (f"Move to {uri}", json.dumps({"title": f"Move to {uri}"}), json.dumps({"title": f"Move to {uri}"}, ensure_ascii=False)):
                self.assertNotIn("example.org", said(text), text)
                self.assertNotIn("alice", said(text), text)
        for title in ('Remove GIT_PASS="P4ss!xyz"', "Remove DB_PASS='P4ss!xyz' now", "Remove SMTP_PASSWD=P4ss!xyz", 'Remove "P4ss!xyz" as the default password', "Do not ship `P4ss!xyz` as a token", "'P4ss!xyz' was the admin password", 'Remove "P4ss!xyz", the default password', 'Remove hardcoded PASS="P4ss!xyz"', "PASS='P4ss!xyz' make deploy", "Remove `P4ss!xyz` from postgres.password", "Remove `P4ss!xyz` from `DB_PASSWORD`", 'Fix PASS: "P4ss!xyz"', "Set PASS: `P4ss!xyz` first", 'Remove "P4ss!xyz" from ${DB_PASSWORD}', 'Remove "P4ss!xyz": old password', "Remove GIT_PASS=P4ss!xyz", 'Remove "P4ss!xyz" from $PASS', 'Fix `PASS`="P4ss!xyz"', 'Remove API key "P4ss!xyz" from config', 'Remove "P4ss!xyz", the access key', "Remove hardcoded PASS `P4ss!xyz`", "Remove auth: Bearer P4ssBc123 now", "Remove passphrase=P4ss!xyz", 'Remove "P4ss!xyz"; it was the default password', 'Remove "P4ss\\xyz" as the default password', "Set DB_PASS: P4ss!xyz then restart", "Run it with PASS=P4ss!xyz", "Remove password \u00abP4ss!xyz\u00bb", 'Remove "P4ss!xyz" from config: it was the default password', "Remove \"P4ss'!xyz\" as the default password", "Rotate password=\"P4ss!abc\" -> \"P4ss!xyz\"", "Remove \u201cP4ss!xyz\u201d as the default password"):
            for text in (title, title.replace("P4ss!xyz", "P4ssw0rd"), f"[2026-12-22 03:00:00] example/web UNTESTED ON MAIN 0123456789ab ({title}): no run", "[2026-12-22 03:00:00] " + json.dumps({"title": title, "event": "x"}), json.dumps({"title": title}), json.dumps({"title": title}, ensure_ascii=False)):
                self.assertNotIn("P4ss", said(text), text)
        for kept in ('{"event": "bypass_used", "tests_passed": 40, "first_pass": "ok"}', '"main" is the branch; the token is read later'):
            self.assertEqual(said(kept).replace("[REDACTED]", "ok"), kept)
        for alias in ("Fix #team's-room:example.org", "Fix #dev%ops:example.org"):
            self.assertNotIn("example.org", said(alias))
        for value in ("t9J2kPm4qXZ", "aBcD", "a1b2", "QZXmtrpw"):
            self.assertEqual(said(json.dumps({"title": f"Remove Bearer {value} now"})), json.dumps({"title": "Remove Bearer [REDACTED] now"}), value)
        self.assertEqual(said("the bearer token is missing; matrix: a table"), "the bearer token is missing; matrix: a table")
        for mail in ("jos\u00e9@example.org", "\u0438\u0432\u0430\u043d@example.org", "ana@ex\u00e4mple.org", "a&b@example.org"):
            for text in (f"Remove mail for {mail}", json.dumps({"title": f"Remove mail for {mail}"})):
                self.assertNotIn("mple.org", said(text), text)
                self.assertNotIn("a&", said(text), text)
                self.assertNotIn("jos", said(text), text)
        self.assertEqual(said("app#12:done"), "app#12:done")
        for begun in ("ghp" + "_x8rHB5WQ2v5", "ghs" + "_ab", "github" + "_pat_11AB", "sk" + "-ant-ab12"):
            self.assertNotIn(begun[4:], said(f"Remove the old one from the tests: {begun}"))
        for cut in ("npm_AbCDeFgHiJkLMnOpQrSt", "AIzaSyAbCdEfGhIj", "ASIA2ABCDEFG", "sk_live_abcdef", "rk_test_abcdef"):
            self.assertNotIn(cut[-6:], said(json.dumps({"title": f"Remove {cut} from example"})), cut)
        for short in ("YTpQNHNzIQ==", "YTpQNHNzIQ", "YTpi", "OnB3"):
            self.assertEqual(said(json.dumps({"title": f"Remove Basic {short} from docs"})), json.dumps({"title": "Remove Basic [REDACTED] from docs"}), short)
        self.assertEqual(said("use basic auth, a basic test and Basic Setup"), "use basic auth, a basic test and Basic Setup")
        self.assertEqual(said("npm_config_cache and npm_lifecycle_event are set"), "npm_config_cache and npm_lifecycle_event are set")
        self.assertNotIn("KLyx", said("Fix https://matrix.to/#/!jHvBmqQcMSoiteMYwrtm:chat.example/$KLyxbVXHlJ_QKyajFC_eFayNxaiTrqLlLlHIXMDUGic"))
        self.assertNotIn("chat.example", said("Fix https://matrix.to/#/@sha256:chat.example.org"))
        self.assertIn("sha256:0a1b2c3d", said("pulled board@sha256:0a1b2c3d"))
        self.assertNotIn("jHvBmq", said("Fix https://matrix.to/#/!jHvBmqQcMSoiteMYwrtmrVNz-gmtxqAKYBgDPoCLnQw"))
        for address in ("::1", "2001:db8::7", "192.0.2.7"):
            self.assertNotIn(address, said(f"Fix _{address}_ route"))
            for line in (f"remote: \x1b[31m{address}\x1b[0m", json.dumps({"error": f"remote: \x1b[31m{address}\x1b[0m"}), repr(f"remote: \x1b[1;31m{address}\x1b[0m")):
                self.assertNotIn(address, said(line), line)
        for line in ("nonnumeric port: 'P4ss!xyz!@mirror.example.com'", json.dumps({"error": "nonnumeric port: 'P4ss!xyz'"})):
            self.assertNotIn("xyz", said(line))
        line = json.dumps({"event": "token_minted", "repo": "shop", "why": "no token yet", "pull": 7})
        self.assertEqual(said(line), line, "a name and another text of the same line")

    def test_an_address_with_a_password_cut_before_its_end(self):
        title = "Remove hardcoded credentials from the mirror remote https://mirror:P4ss!horse9-X@forge.example/repo"
        for text in (title[:80], json.dumps({"title": title[:80], "repo": "shop"}), "https://bot:12345x and more", "clone https://bot:P4ss!hor/se9-X", "to https://:P4ss!xyz", "to https://bot:1234.S3cret"):
            for piece in ("P4ss", "horse9", "12345x", "S3cret"):
                self.assertNotIn(piece, said(text), text)
        for text in ("at http://forge.example:3000/x", 'url="https://forge.example:8443"', "https://[fd00::1]:80", "to https://forge.example:3000, again", "http://a.example:80."):
            self.assertIn(re.search(r"example:[0-9]+|:80", text).group(0), said(text), text)

    def test_a_character_written_as_an_escape_hides_nothing(self):
        for text in (json.dumps({"error": "peer\u00a0192.0.2.17 refused"}), repr("peer\u00a0192.0.2.17"), json.dumps({"e": "x\u00a02001:db8::17 y"}),
                     json.dumps(json.dumps({"e": "\u2019192.0.2.17"})), json.dumps({"e": "\u00e9ann@example.org"}), "\\u0061nn@example.org at 192.0.2.1\\u0037"):
            out = said(text)
            for piece in ("192.0.2", "2001:db8", "example.org"):
                self.assertNotIn(piece, out, text)
        for text in ("[x] fix \\u20\x1b[31m19 here", "[x] \\u00\x1b[0m5cu2019 a", "[x] \\\\u005cu0022 password", "[x] \\ud83d\\ude00 \\u0000 \\Uffffffff ok"):
            once = labmask.mask(text)[0]
            self.assertEqual(labmask.mask(once), (once, 0), text)

    def test_the_code_a_traceback_quotes_loses_its_strings(self):
        source = ['    r = requests.get(url, auth=(user, "P4ss! horse"))', '    os.environ.get("GIT_PASSWORD", "P4ss! horse")', "    connect(\n        user,\n        'P4ss! horse',\n    )"]
        source.append('    client.login(r"CORP\\nancy", "P4ss! horse")')
        for code in source:
            trace = f'Traceback (most recent call last):\n  File "/app/mirror.py", line 12, in push\n{code}\n    ~~~~^^^^\nValueError: the forge said "no"'
            for text in (trace, json.dumps({"event": "error", "trace": trace}), json.dumps({"outer": json.dumps({"trace": trace})}), code + "\nValueError: the forge said no"):
                out, _ = labmask.mask(text)
                self.assertNotIn("horse", out)
                self.assertIn("ValueError: the forge said", out)
                self.assertEqual(labmask.mask(out), (out, 0))
        group = '''  + Exception Group Traceback (most recent call last):
  |   File "/app/mirror.py", line 12, in push
  |     await fetch("bot", "P4ss! horse")
  | ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)
  +-+---------------- 1 ----------------
    | Traceback (most recent call last):
    |   File "/app/mirror.py", line 3, in one
    |     await fetch("bot", "P4ss! horse")
    | ValueError: the forge said no
    +------------------------------------'''
        for text in (group, json.dumps({"trace": group})):
            out = labmask.mask(f"[x]\n{text}\n[y]")[0]
            self.assertNotIn("horse", out)
            self.assertIn("ValueError: the forge said no", out)
            self.assertIn("ExceptionGroup: unhandled", out)
        self.assertIn('"repo": "shop"', said(json.dumps({"title": 'Remove password "P4ss! horse" from config', "repo": "shop"})))
        for plain in ('{"title": "fix auth: read it", "repo": "shop"}', "it's the token: don't"):
            self.assertEqual(said(plain), plain)
        self.assertEqual(said('{"event": "token refresh", "repo": "shop"}'), '{"event": "token refresh", "repo": "shop"}')
        frames = json.dumps({"tb": '  File "/app/mirror.py", line 12, in push\n    client.login("bot", "P4ss! horse")\n'})
        self.assertNotIn("horse", said(frames))
        self.assertIn('/app/mirror.py", line 12, in push', out + labmask.mask(trace)[0])

    def test_a_long_key_is_not_masked_in_part_only(self):
        self.assertEqual(said("using AbCdeF1234567890+/QrStUvWxYz123 now"), "using [REDACTED] now")
        self.assertEqual(said(f"GET /example/web/commit/{FORGE}/checks 200"), f"GET /example/web/commit/{FORGE[:8]}[REDACTED]/checks 200")
        for line in ("abcdefgh", "  abcdefgh  ", "Zm9vYmFy"):
            self.assertEqual(said(line), "[REDACTED]")

    def test_any_text_is_masked_once_and_for_all(self):
        pieces = [FORGE, FORGE[:13], URLSAFE, BASE64[:22], "password=", "token: ", '"', "'", "\\", " ", "\n", "/", "?", "#", "@", "!", ":", "::", "=", "-", "+",
                  "a.example", "192.0.2.17", "fe80", "pod", "web-7f9c6d5b8", "[", "]", "Bearer ", "https://", HEAD, TAIL, "%40", "x", "1", "Basic ", "é"]
        for _ in range(6000):
            text = "".join(RANDOM.choice(pieces) for _ in range(RANDOM.randrange(1, 14)))
            once = labmask.mask(text)[0]
            self.assertEqual(labmask.mask(once), (once, 0), repr(text))
            for secret in (FORGE, URLSAFE, BASE64[:22]):
                self.assertNotIn(secret, once, repr(text))

    def test_a_second_run_finds_nothing_more(self):
        once = said(f"took {FORGE} from someone@mail.example.org at 192.0.2.17 with {URLSAFE} and /a?b=c; Authorization: Bearer {BASE64}")
        self.assertEqual(labmask.mask(f"[first]\n{once}\n[last]"), (f"[first]\n{once}\n[last]", 0))

    def test_what_the_broker_masks_again_stays_whole(self):
        for text in ("[x] fetched main\n", "fetched main\nand more\n", "[a] b\n\n\nc d\n", "[one line] 12", ""):
            lines = labmask.cut(labmask.mask(text)[0])[0]
            self.assertEqual(labmask.again(lines), (lines, 0), text)
        for end in ("/search?q=private", 'password="a b c"', FORGE, "a@mail.example.org"):
            for size in range(485, 501):
                lines = labmask.cut(labmask.mask(f"[x]\n{'x ' * 250}"[:size + 4] + end + "\n")[0])[0]
                self.assertLessEqual(max(map(len, lines)), 500)
                self.assertEqual(labmask.again(lines), (lines, 0), (end, size))
        self.assertEqual(labmask.cut("password=" * 100)[0], ["[REDACTED]"])
        self.assertEqual(labmask.again([f"x {FORGE} y"]), ([f"x {FORGE[:8]}[REDACTED] y"], 1))

    def test_a_password_in_a_command_or_a_url_goes(self):
        for line in ('run --password "P4ss horse!" now', "run --password P4ss-horse", "run --db-password 'P4ss horse' now", 'curl -u "bot:P4ss horse!" x',
                     "curl -u bot:horse x", "git fetch https://:P4ss_horse!z@forge/repo.git", "git fetch https://bot:horse@forge/repo.git",
                     "password: 'P4ss''s horse!'", '["--password", "P4ss horse!"]', '["--password","P4ss horse!"]', "['-u', 'bot:P4ss horse!']",
                     '{"cmd":"curl -u \\"bot:P4ss horse!\\""}', "curl -ufoo:P4ss!horse https://forge", "https://bot:pa'ss!horse@forge/repo.git", "Fix https://bot:p@horse!@forge.example/repo", "https://bot:p@ss@horse@forge/r and https://forge/x", "{'Authorization': 'Basic horse'}", 'curl -H "X-Key: horse" x'):
            self.assertNotIn("horse", said(line), line)
        self.assertEqual(said("run --token-file /x/y --dry-run"), "run --token-file /x/y --dry-run")
        self.assertEqual(said("git fetch https://forge/repo.git"), "git fetch https://forge/repo.git")

    def test_a_text_that_never_settles_is_left_out(self):
        with unittest.mock.patch.object(labmask, "_once", lambda text, headless: (text + "x", 1)):
            self.assertEqual(labmask.mask("some text")[0], "[REDACTED]")

    def test_what_was_taken_is_counted(self):
        self.assertEqual(labmask.mask(f"[x] {FORGE} 192.0.2.17 [y]")[1], 2)
        self.assertEqual(labmask.mask("[x] nothing here [y]"), ("[x] nothing here [y]", 0))
        self.assertEqual(labmask.mask(""), ("", 0))

    def test_control_characters_and_a_line_too_long_to_read(self):
        self.assertEqual(said("\x1b[31mred\x1b[0m\x00 text"), "red text")
        self.assertEqual(said("a " * 9000), "[a line of 18000 characters, left out]")
        self.assertEqual(said("é" * 9000), "[a line of 9000 characters, left out]")
        self.assertTrue(labmask.cut(labmask.mask("[x]\n" + "a " * 9000 + "\n[y]")[0])[1], "it is said that something was cut")
        self.assertNotIn(BASE64[:12], labmask.mask(f"[x] {BASE64[:30]}\n{'z ' * 9000}{TAIL} [y]")[0], "a key's end in a line too long to read")

    def test_a_large_log_is_masked_in_time(self):
        for line in (("pwd" * 6 + " " * 25 + ":" + " " * 8 + "a" + " " * 60 + "=" + " " * 40 + "!") * 100, "\\" * 16000, "\\n   '" * 3000, "a-" * 4000, "a" * 8000, "token" * 1600, "Bearer%20" + "+" * 7 + "A" * 16300, "bearer " * 2300, "#%" * 8000, '"' + "| " * 40 + " " * 100 + "end", ('"' + "| " * 40) * 90, "1." * 4000, ":" * 8000, "@" * 8000, "/?" * 4000, "a.b@" * 2000, "-----BEGIN " * 700,
                     "/" * 16000, "password='" * 1600, 'password=\\"' * 1300, "@a:" * 5000, "@%a%" * 4000, "--token " * 2000, "://a" * 4000, "%2f" * 5000, "@%2f" * 4000, "!a/" * 5000, "pwd=\\\\'" * 1500, "%3a" * 5000, "%40a" * 4000, "aa:" * 5000, "f::" * 5000, "a/" * 8000, "#=" * 8000):
            started = time.process_time()
            labmask.mask("\n".join([line] * 6))
            self.assertLess(time.process_time() - started, 5, line[:12])


class Cut(unittest.TestCase):
    def test_the_last_lines_that_fit(self):
        self.assertEqual(labmask.cut("a\nb\n"), (["a", "b"], False))
        self.assertEqual(labmask.cut(""), ([], False))
        for more in range(40):
            [line], _ = labmask.cut(labmask.mask("[x] " + "x " * 220 + "y" * more + " alice@example.org and more details of it, and more, and more\n[y]")[0].split("\n")[0])
            self.assertNotRegex(line.replace("[REDACTED]", ""), r"\[[A-Z]", "never half of a mark")
        many = ["ready", "ready"] + ['    title "hello"'] * (labmask.MAX_LINES + 5) + ["done"]
        kept = labmask.cut(labmask.mask("\n".join(many))[0])[0]
        self.assertEqual((kept[0], labmask.again(kept)), ('    title "hello"', (kept, 0)), "a line that became the first one is no code of a traceback")
        lines, short = labmask.cut("a " * 243 + "the password= then more words\n\"main\" was deleted")
        self.assertEqual((labmask.again(lines), short, len(lines)), ((lines, 0), True, 2), "a cut line's last word and the next line's first are not one value")
        lines, short = labmask.cut("\n".join(str(n) for n in range(500)))
        self.assertEqual((lines[0], lines[-1], len(lines), short), ("300", "499", 200, True))
        lines, short = labmask.cut("x " * 450)
        self.assertEqual((len(lines[0]), short), (500, True))
        lines, short = labmask.cut("\n".join(["y" * 400] * 100))
        self.assertTrue(short)
        self.assertLessEqual(sum(len(line) + 1 for line in lines), labmask.MAX_BYTES)


if __name__ == "__main__":
    unittest.main()
