"""A password in a link (scripts/agentlib/linkpasswords.py): one rule, used by
the engine's seven redactors. Every password here is made up, and is put into
its link in the test, so that this file holds no link with one."""

import os
import re
import sys
import time
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import linkpasswords, sanitizer, scrub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for folder in ("broker", "lead", "desk", "sessions"):
    sys.path.append(os.path.join(ROOT, folder))

PW = "made" + "Up" + "77"
TOKEN = "Tk9" + "madeUpValue" * 3
M = "[REDACTED]"


def strip(text: str) -> str:
    return linkpasswords.RULE.sub(M, text)


def link(login: str, rest: str = "host.example/a/b", scheme: str = "https") -> str:
    return f"{scheme}://{login}@{rest}"


class TheRule(unittest.TestCase):
    def test_every_scheme_keeps_its_scheme_user_host_and_path(self):
        for scheme in ("https", "http", "HTTPS", "postgres", "postgresql", "jdbc:postgresql", "redis", "rediss", "amqp", "mongodb+srv", "mysql", "ssh",
                       "ftp", "s3", "git+https", "socks5h"):
            self.assertEqual(strip(link(f"nick:{PW}", scheme=scheme)), f"{scheme}://nick:{M}@host.example/a/b")
        self.assertEqual(strip(link(f":{PW}", "cache:6379/0", "redis")), f"redis://:{M}@cache:6379/0")
        self.assertEqual(strip(link(f"nick:{PW}", "h1:27017,h2:27017/db?replicaSet=a", "mongodb")), f"mongodb://nick:{M}@h1:27017,h2:27017/db?replicaSet=a")

    def test_hosts_of_every_kind(self):
        for rest in ("[::1]:5432/x", "[2001:db8::1%25eth0]/x", "192.0.2.7:80/x", "localhost", "db/name", "plane:8000", "host.example.", "host.example?a=b#c",
                     "db/path?to=me@example.org", "${DB_HOST}/x", "{host}:{port}/x", ""):
            self.assertEqual(strip(link(f"nick:{PW}", rest)), f"https://nick:{M}@{rest}", rest)

    def test_a_password_with_raw_or_escaped_characters(self):
        for sign in ":/#?@&=%+,;!*()[]{}|'\"\\$^~<>":
            for password in (f"{sign}{PW}", f"{PW}{sign}tail9", f"{PW}{sign}{sign}tail9", f"{PW}{sign}t{sign}l"):
                self.assertEqual(strip(link("nick:" + password)), f"https://nick:{M}@host.example/a/b", password)
            self.assertEqual(strip(link(f"nick:{PW}{sign}")), f"https://nick:{M}@host.example/a/b", sign)
        self.assertEqual(strip(link("nick:p%40ss%3A%2f77")), f"https://nick:{M}@host.example/a/b")
        self.assertEqual(strip(link("nick:a@b/c@d:e#f?g77")), f"https://nick:{M}@host.example/a/b")
        self.assertEqual(strip(link("nick.smith:123,x77")), f"https://nick.smith:{M}@host.example/a/b")
        self.assertEqual(strip(link("nick:$made$Up")), f"https://nick:{M}@host.example/a/b")
        self.assertEqual(strip(link("nick:P@made77!/")), f"https://nick:{M}@host.example/a/b")
        self.assertEqual(strip(link(f"nick:{PW}", "registry/@scope/pkg")), f"https://nick:{M}@registry/@scope/pkg")
        self.assertEqual(strip(link("nick:123456/x")), f"https://nick:{M}@host.example/a/b", "too long for a port")
        self.assertEqual(strip(link("nick:8080")), f"https://nick:{M}@host.example/a/b", "a password of digits")

    def test_a_token_in_the_users_place(self):
        for login in (TOKEN, f"{TOKEN}:x-oauth-basic", f"{TOKEN}:", f"{TOKEN}:{PW}", "AKIA" + "MADEUP77" + f":{PW}", "0a1b2c3d4e5f", f"nick@example.com:{PW}",
                      f"nick%40example.com:{PW}", f"nick@example.com:made/{PW}", f"nick(svc):{PW}", f"o'nick:{PW}", f"nick%3A{PW}"):
            self.assertEqual(strip(link(login)), f"https://{M}@host.example/a/b", login)
        self.assertEqual(strip(link(f"x-access-token:{TOKEN}", "github.com/o/r.git")), f"https://x-access-token:{M}@github.com/o/r.git")
        for rest in ("host.example:443/a", "host.example:443", "plane:8000/a@b"):
            self.assertEqual(strip(link(TOKEN, rest)), f"https://{M}@{rest}")
        for login in ("${DB_USER1}", "{names[1]}", "{tenant}_svc"):
            self.assertEqual(strip(link(f"{login}:{PW}")), f"https://{M}@host.example/a/b")
        for name in ("git", "nick", "x-access-token", "oauth2", "ec2-user", "deploy_bot", "Administrator", "nick.smith", "github-actions[bot]"):
            self.assertEqual(strip(link(name)), link(name))
            self.assertEqual(strip(link(f"{name}:{PW}")), f"https://{name}:{M}@host.example/a/b")
        self.assertEqual(strip(link(f"CORP\\nick:{PW}")), f"https://{M}@host.example/a/b")

    def test_wherever_the_link_stands(self):
        whole, clean = link(f"nick:{PW}"), f"https://nick:{M}@host.example/a/b"
        for around in ("'%s'", '"%s"', "`%s`", "(%s)", "[%s]", "<%s>", "see %s, then", "see %s.", "[docs](%s)", "![x](%s 'a title')", 'git clone "%s" x', "A=%s make",
                       '{"url":"%s","to":"me@example.com"}', "%s,me@example.com", "%s\nnick@example.com", "\t%s\r\n", "x=%s;y=1", "%s|me@example.com", "%s %s", "%s,%s",
                       "http://plain.example:8080/a,%s"):
            count = around.count("%s")
            self.assertEqual(strip(around % ((whole,) * count)), around % ((clean,) * count), around)
        for slash in ("\\/", "\\\\/"):
            self.assertEqual(strip(whole.replace("/", slash)), clean.replace("/", slash))
        self.assertEqual(strip(f"://nick:{PW}@host.example"), f"://nick:{M}@host.example", "a piece that starts inside a link")

    def test_a_link_cut_off_at_the_end_of_the_text(self):
        for cut in (PW, PW[:4], PW + "/x", PW + "?", "123456", "p@", "P@made77!", "pa(77)ss", "pa'77{}", PW + "…", PW + "..."):
            self.assertNotIn(cut, strip(f"cloning https://nick:{cut}"), cut)
            self.assertTrue(strip(f"cloning https://nick:{cut}").startswith(f"cloning https://nick:{M}"), cut)
        for text in ("http://localhost:8080", "http://localhost:8080.", "see http://localhost:80", "https://example.com:", "http://host:port", "http://127.0.0.1:%d",
                     'x = "http://127.0.0.1:%d"', 'f"http://127.0.0.1:{self.server.server_address[1]}"', "http://127.0.0.1:$PORT", "http://localhost:$port/api", "http://localhost:${PORT:-8080}/a", "http://<host>:<port>/a", "docker://alpine:3.22-slim", "(http://h:80)", "https://example.com:443—see", "https://example.com:443-8443",
                     "file://C:/Users/x"):
            self.assertEqual(strip(text), text)

    def test_ordinary_text_stays(self):
        for text in ("https://medium.com/@name", "https://unpkg.com/react@18.3.1/x.js", "https://unpkg.com/@scope/pkg@1.2.3", "git@github.com:org/repo.git",
                     "nick@example.com", "mailto:nick@example.com", "nick@host:~$ ls", "http://host.example:8080/a?mail=nick@example.com", "http://plane:8000/@name",
                     "http://plane:8000?to=a@b.example", "http://plane:8000#a@b", "ghcr.io/o/app:1.2@sha256:" + "a1" * 32, "docker://alpine:3.22@sha256:" + "a1" * 32,
                     "docker://a-very-long-image-name-2026@sha256:" + "a1" * 32, "http://[::1]:8080/a@b", "http://[::1]/a@b", "https:\\/\\/medium.com\\/@name",
                     "http:\\/\\/host:8080\\/@name", "ssh://git@github.com:22/o/r.git", "git+ssh://git@github.com/o/r.git@v1.2", "ssh://git@github.com:o/r@v1",
                     "https://example.com,me@example.com", "[x](https://example.com),me@example.com",
                     '{"a":"http://plane:8000","b":"me@example.com"}', "['http://plane:8000','me@example.com']", "{'https://example.com':'me@example.com'}", '"see https://example.com:8080\\nme@example.com"',
                     '"http://127.0.0.1:"+port+"/users/@me"', 'f"http://127.0.0.1:{self.port}/@me"', "http://localhost:${PORT}/@me", "f'http://{self.host}:{self.port}{path}/@me'", "http://localhost:PORT/@me",
                     "file://C:/Users/nick@example.com/x", "s3://bucket/a:b@c", 'r"https://([^:@/]{1,63})(?::([^@/]{0,200}))?@"', "a :// b @ c", "",
                     # A name where the password goes, and a redactor's own marker.
                     "http://ghost:{grant}@{host}:{port}", "http://ghost:<grant>@proxy:3129", "postgres://$DB_USER:$DB_PASS@$DB_HOST/x", "https://x:${DB_PASS}@h",
                     "https://nick:***@host", f"https://nick:{M}@host", "https://[REDACTED_GITHUB_TOKEN]@github.com", "https://x:[REDACTED_GITHUB_TOKEN]@github.com",
                     "https://nick:[masked]@host", "https://nick:[redacted]@host"):
            self.assertEqual(strip(text), text)

    def test_twice_is_once(self):
        for text in (link(f"nick:{PW}"), link(TOKEN), f"https://nick:{PW}", link(f"nick:a@b/c{PW}")):
            self.assertEqual(strip(strip(text)), strip(text))

    def test_a_hostile_text_does_not_hang_it(self):
        pieces = ("https://", "://", "https://a:b", "https://a:b@", "https://a:b/", "a@", "@", ":", "/", "\\", ":\\/", "a.", "a:b@c.", "[", "[::", "{", "${A", "<a", ".-_", "a1", "%", "@a.b",
                  "@a.a.", "x", "/@", "0", "a:1", "\"", "…", "a?b=", "@h/?", "/@b", "'a")
        for start in ("", "https://", "https://a:", "https://a:b@", "https://a@", "redis://:", "https://nick:pw@[", "https://a@b:", "https://a:b@h/"):
            for piece in pieces:
                for repeats in (20, 200, 2000):
                    began = time.process_time()
                    strip(start + piece * repeats)
                    self.assertLess(time.process_time() - began, 0.5, (start, piece, repeats))
        for piece in pieces:                           # a line of 1 MB
            began = time.process_time()
            strip("https://a:b@h/" + piece * (1_000_000 // len(piece)))
            self.assertLess(time.process_time() - began, 15, piece)


class TheSeven(unittest.TestCase):
    TEXT = "clone " + link(f"nick:{PW}", "db.example/app") + " and " + link(TOKEN, "db.example/app") + " then https://example.com/@name"

    def check(self, redact, marker):
        said = redact(self.TEXT)
        self.assertEqual(said, f"clone https://nick:{marker}@db.example/app and https://{marker}@db.example/app then https://example.com/@name")
        self.assertEqual(redact(said), said)
        for gone in (PW, TOKEN):
            self.assertNotIn(gone, redact("cut off: https://nick:" + gone))

    def test_the_scripts(self):
        self.check(scrub.scrub, M)
        self.check(scrub.clean, M)
        self.check(sanitizer.redact_secrets, M)
        self.check(sanitizer.sanitize, M)

    def test_text_with_one_is_not_clean(self):
        whole = link(f"nick:{PW}", "db.example/app")
        self.assertTrue(sanitizer.has_secret_shape(f"see {whole}"))
        self.assertFalse(sanitizer.has_secret_shape("see https://example.com/@name and http://ghost:{grant}@{host}:{port}"))
        self.assertEqual(sanitizer.secret_strings(f"see {whole}"), [f"nick:{PW}@"], "as it stands, to look for in the file before")
        whole = link(f"nick:{PW}", "db.corp-host.com/app")
        diff = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n%sDB = '" + whole + "'\n"
        self.assertEqual(sanitizer.diff_secrets(diff % "+")[0], True)
        self.assertEqual(sanitizer.diff_secrets(diff % " "), (False, [{f"nick:{PW}@"}]))

    def test_a_change_may_hold_a_login_that_leads_nowhere(self):
        diff = "diff --git a/ci/t.yml b/ci/t.yml\n--- a/ci/t.yml\n+++ b/ci/t.yml\n@@ -7,2 +7,3 @@ jobs\n a: 1\n+  url: \"%s\"\n b: 2\n"
        for host in ("localhost", "localhost:5432/test", "LOCALHOST/x", "127.0.0.1:5432/x", "127.8.8.8", "[::1]:5432/x", "host.docker." + "internal:5432/x", "db.test/x",
                     "a.b.invalid", "db.example", "app." + "localhost:80", "example.com/x", "db.example.org", "example.net", "postgres:5432/x", "db", "h1:1,h2:2/x", "localhost,", "localhost]", "localhost)", "localhost/x?sslmode=disable&a=b", "localhost/0?ssl_check_hostname=false", "localhost/x?1host=x", "localhost/x?q=host=localhost", "localhost/x?host=/var/run/postgresql", "localhost/x?host=%2Fvar%2Frun%2Fpostgresql", "localhost/x?hostaddr=::1", "localhost/x?host=[::1]:5432", "localhost/0?ssl_check_hostname=0", "localhost/x?a=b&host=127.0.0.1", "localhost\\/x", "localhost\\n"):
            text = diff % link(f"nick:{PW}", host, "postgres")
            self.assertEqual(sanitizer.diff_secrets(text), (False, [set()]), host)
            self.assertEqual(sanitizer.written_out_logins(text), "", host)
            self.assertNotIn(PW, sanitizer.redact_secrets(text), "shown or kept text loses it all the same")
        for host in ("db.corp-host.com/x", "192.0.2.7/x", "[2001:db8::1]/x", "localhost.corp-host.com", "example.com.corp-host.com", "notexample.com", "h1:1,db.corp-host.com:2/x",
                     "${DB_HOST}/x", "{host}", "db.", "db%2ecorp-host.com", "db\\.corp-host.com", "2130706433/x", "0x7f000001.corp", "0.0.0.0", "example.co", "db:x", "", "db{suffix}/x", "localhost/x?host=db.corp-host.com", "localhost/x?a=b&hostaddr=192.0.2.7", "localhost/x?PGHOST=db.corp-host.com", "localhost/x?alt_hosts=db.corp-host.com:9000", "localhost/x?a=b\\x26host=db.corp-host.com",
                     "localhost/x?host=db,db.corp-host.com", "localhost/x?host=/var/run/postgresql,db.corp-host.com", "localhost/x?host=db%2Ecorp-host.com", "localhost/x?hostaddr=2001:db8::1", "localhost/x?host=[2001:db8::1]:5432", "localhost/x?host=${DB_HOST}", "localhost/x?host=", "localhost/x?host=//db.corp-host.com", "localhost/x?a=b&h%6fst=db.corp-host.com", "localhost;more@" + "db.corp-host.com/", "localhost;a'b@" + "db.corp-host.com/", "localhost/x?application_name=O'Nick&host=db.corp-host.com",
                     "localhost/x?a=b\\u0026host=db.corp-host.com", "localhost/x?a=nicks'&host=db.corp-host.com", "localhost/x' . '?host=db.corp-host.com", "db` + `.corp-host.com",
                     'db" + ".corp-host.com/x', 'db" f".corp-host.com/x', 'localhost/x" "?host=db.corp-host.com', "db\\u002ecorp-host.com", "db\\x2ecorp", "db${SUFFIX}", "h," * 160 + "db.corp-host.com"):
            text = diff % link(f"nick:{PW}", host, "postgres")
            self.assertTrue(sanitizer.diff_secrets(text)[0], host)
            said = sanitizer.written_out_logins(text)
            self.assertIn("line 8 of ci/t.yml has a link with its password or token written out. Write a name in its place", said)
            self.assertNotIn(PW, said)
        two = diff % (link(f"nick:{PW}", "db", "postgres") + '"\n+    ".corp-host.com/x')
        self.assertTrue(sanitizer.diff_secrets(two)[0], "one string over two added lines")
        self.assertIn("a string over two lines has a link", sanitizer.written_out_logins(two))
        for token in ("ghp_" + "A" * 36, "AKIA" + "ABCDEFGHIJKLMNOP"):
            self.assertTrue(sanitizer.diff_secrets(diff % link(f"nick:{token}", "localhost/x"))[0], "a known token, on any host")

    def test_a_hostile_change_does_not_hang_the_refusal(self):
        for piece in ("?", "&a", "?host", "?host=h,", "?%", "localhost;", "h,", "\\", "@", "'a", "\" ", "\"  +", "postgres://a:b7@h/?"):
            for repeats in (20, 200, 2000, 1_000_000 // len(piece)):
                began = time.process_time()
                sanitizer.change_secrets("postgres://a:b7@localhost" + piece * repeats)
                # Seconds of slack: other tests' threads count here too (1.4 s in the merge line, 2026-12-24).
                self.assertLess(time.process_time() - began, 5 if repeats <= 2000 else 15, (piece, repeats))

    def test_the_work_runs_own_look_agrees(self):
        import work
        near, far = link(f"nick:{PW}", "localhost:5432/test", "postgres"), link(f"nick:{PW}", "db.corp-host.com/x", "postgres")
        self.assertEqual(work.find_secret(near, change=True), "")
        self.assertNotEqual(work.find_secret(near), "", "a pull request's text, a note, a message: as before")
        self.assertNotEqual(work.find_secret(far, change=True), "")
        for joint in ('"\n    "', '" +\n    "', '" \\\n  "'):
            self.assertNotEqual(work.find_secret('"' + link(f"nick:{PW}", "db" + joint + ".corp-host.com/x") + '"', change=True), "", "one string over two lines")
        self.assertEqual(work.find_secret(f'a = "{near}"\nb = "x"\nc = ["{near}", "db.corp-host.com"]\n', change=True), "")
        self.assertNotEqual(work.find_secret(link("nick:" + "npm_" + "A" * 4 + "sk-ant-" + "b" * 30, "localhost"), change=True), "")

    def test_the_brokers(self):
        import claudeexport
        import gcp
        self.check(claudeexport.mask, "[masked]")
        self.check(claudeexport.redact, "[masked]")
        self.check(gcp.scrub, "[redacted]")

    def test_the_lead(self):
        import lead
        self.check(lead.redact, M)

    def test_the_desk(self):
        import deskd
        self.check(deskd.redact, "[redacted]")

    def test_the_sessions_redactor_holds_the_rule_first(self):
        """sessions.py needs its database's driver: sessions/tests/test_link_passwords.py runs it."""
        with open(os.path.join(ROOT, "sessions", "sessions.py"), encoding="utf-8") as handle:
            self.assertRegex(handle.read(), r'(?m)^_SECRETS = \(\n    \(linkpasswords\.RULE, "\[REDACTED\]"\),$')


class TheCopies(unittest.TestCase):
    def test_the_brokers_copy_is_the_same_file(self):
        with open(os.path.join(ROOT, "scripts", "agentlib", "linkpasswords.py"), "rb") as one, open(os.path.join(ROOT, "broker", "linkpasswords.py"), "rb") as two:
            self.assertEqual(one.read(), two.read(), "change both: cp scripts/agentlib/linkpasswords.py broker/linkpasswords.py")

    def test_every_image_carries_it(self):
        for folder, line in (("broker", r"(?m)^COPY \*\.py /app/$"), ("lead", r"(?m)^COPY scripts/agentlib/linkpasswords\.py /app/agentlib/linkpasswords\.py$"),
                             ("sessions", r"(?m)^COPY scripts/agentlib/linkpasswords\.py /app/agentlib/linkpasswords\.py$"), ("desk", r"(?m)^COPY scripts/agentlib/ ")):
            with open(os.path.join(ROOT, folder, "Dockerfile"), encoding="utf-8") as handle:
                self.assertTrue(re.search(line, handle.read()), folder)


if __name__ == "__main__":
    unittest.main()
