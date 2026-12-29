"""scripts/shell_check.py: what a ghost's shell can really do.

Everything here runs on fakes: no page is asked, no command started. The fakes
fail the way the real ones do:

  * pages and downloads go through the real urllib and http.client; only the
    connection is a stand-in, which either hands over HTTP bytes recorded in this
    ticket's own shell or fails at the CONNECT as the lane's proxy does
    (opener_for, below). So whether a status is an HTTPError and what a refused
    tunnel looks like are decided by the real code, not by the fake.
  * subprocess.run returns a CompletedProcess, and raises TimeoutExpired when
    the time limit passes.
"""

import http.client
import io
import json
import os
import subprocess
import sys
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import shell_check  # noqa: E402


# Answers recorded in this ticket's own shell on 2026-12-23, through the lane's egress proxy
# (`curl -D -`, then the same addresses through urllib in scripts/shell_check.py):
#   * registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz: the CONNECT is let through, then
#     200 with content-length 3619 (headers cut to the ones read here);
#   * github.com/cli/cli/releases/download/...: the CONNECT is let through, then the proxy
#     answers 403 itself, with x-egress-decision: deny. Its 131-byte body names an internal
#     repository, so a short stand-in body replaces it (content-length matched);
#   * example.com and the other four pages: the CONNECT itself gets "HTTP/1.1 403 Forbidden",
#     which http.client turns into OSError("Tunnel connection failed: 403 Forbidden")
#     (http/client.py, HTTPConnection._tunnel) and urllib into URLError (AbstractHTTPHandler.do_open).
NPM_200 = (b"HTTP/1.1 200 OK\r\ncontent-type: application/octet-stream\r\ncontent-length: 3619\r\n\r\n" + b"\0" * 3619)
GITHUB_403 = (b"HTTP/1.1 403 Forbidden\r\ncontent-type: text/plain\r\nx-egress-decision: deny\r\n"
              b"x-egress-reason: github-repo\r\ncontent-length: 21\r\n\r\negress: refused (...)")
TUNNEL_REFUSED = "tunnel"


class FakeSocket:
    """Only the socket is a stand-in: it hands http.client the recorded bytes."""

    def __init__(self, raw):
        self.raw, self.sent = raw, b""

    def sendall(self, data):
        self.sent += data

    def makefile(self, mode, *args, **kwargs):
        return io.BytesIO(self.raw)

    def close(self):
        pass


def opener_for(by_host):
    """A urlopen built from the real urllib and http.client, with only the connection
    faked: real urllib decides what is an HTTPError and what is a URLError. A host it
    has no recording for is refused at the CONNECT, as the proxy refuses it. A list
    of recordings answers one per time the host is asked."""
    asked = []

    class Connection(http.client.HTTPSConnection):
        def connect(self):
            what = by_host.get(self.host, TUNNEL_REFUSED)
            if isinstance(what, list):  # one recording for each time the host is asked
                what = what.pop(0)
            if what == TUNNEL_REFUSED:
                raise OSError("Tunnel connection failed: 403 Forbidden")
            if isinstance(what, BaseException):
                raise what
            self.sock = FakeSocket(what)

    class Handler(urllib.request.HTTPSHandler):
        def https_open(self, request):
            asked.append(request.full_url)
            return self.do_open(Connection, request)

    # The script's own opener, as _urlopen builds it: it never follows a redirect by itself.
    director = shell_check.build_opener(urllib.request.ProxyHandler({}), Handler())

    def opener(request, timeout):
        return director.open(request, timeout=timeout)

    opener.asked = asked
    return opener


def done(argv, code=0, out="", err=""):
    return subprocess.CompletedProcess(argv, code, out, err)


def fake_run(answers):
    """A fake subprocess.run: answers by the command's name."""
    started = []

    def run(argv, timeout):
        started.append(list(argv))
        what = answers.get(argv[0])
        if isinstance(what, BaseException):
            raise what
        if what is None:
            raise FileNotFoundError(2, "No such file or directory")
        code, out, err = what
        return done(argv, code, out, err)

    run.started = started
    return run


MEMINFO = "MemTotal:       16384000 kB\nMemFree:         1000000 kB\nMemAvailable:    8192000 kB\n"


class Usage:
    total, used, free = 100 * 1073741824, 60 * 1073741824, 40 * 1073741824


def everything(opener=None, on_path=("git",), answers=None, exists=lambda path: False, meminfo=lambda: MEMINFO):
    return shell_check.run_all(timeout=1, opener=opener or opener_for({}),
                               which=lambda name: f"/usr/bin/{name}" if name in on_path else None,
                               run=fake_run(answers or {"git": (0, "git version 2.45.0\n", "")}),
                               exists=exists, meminfo=meminfo, cpus=lambda: 4, disk=lambda where: Usage())


def by_check(rows):
    return {r["check"]: r for r in rows}


class FetchTest(unittest.TestCase):
    def test_page_that_answers_works(self):
        found = shell_check.fetch("npm package", shell_check.DOWNLOADS[0][1], 1, opener_for({"registry.npmjs.org": NPM_200}))
        self.assertEqual(found, {"check": "npm package", "result": "works", "reason": "HTTP 200, 3619 bytes"})

    def test_proxy_refusal_is_refused_with_its_words(self):
        found = shell_check.fetch("page kubernetes.io", "https://kubernetes.io/", 1, opener_for({}))
        self.assertEqual(found["result"], "refused")
        self.assertEqual(found["reason"], "proxy refused the tunnel: HTTP 403 Forbidden")

    def test_http_error_status_is_refused(self):
        found = shell_check.fetch("GitHub release file", shell_check.DOWNLOADS[-1][1], 1, opener_for({"github.com": GITHUB_403}))
        self.assertEqual((found["result"], found["reason"]), ("refused", "HTTP 403 Forbidden, egress proxy said deny"))

    def test_time_out_is_refused(self):
        found = shell_check.fetch("page example.com", "https://example.com/", 1, opener_for({"example.com": TimeoutError("timed out")}))
        # A connect that times out reaches the script as URLError(TimeoutError), as do_open wraps every OSError.
        self.assertEqual((found["result"], found["reason"]), ("refused", "timed out"))

    def test_download_is_read_only_so_far(self):
        size = shell_check.MAX_BYTES + 5
        big = b"HTTP/1.1 200 OK\r\ncontent-length: %d\r\n\r\n" % size + b"y" * size
        found = shell_check.fetch("npm package", shell_check.DOWNLOADS[0][1], 1, opener_for({"registry.npmjs.org": big}))
        self.assertEqual(found["reason"], f"HTTP 200, {shell_check.MAX_BYTES} bytes")

    def test_lab_and_private_addresses_are_never_asked(self):
        opener = opener_for({})
        private_names = [f"https://box{suffix}/" for suffix in shell_check.PRIVATE_SUFFIXES]
        self.assertGreaterEqual(len(private_names), 8)
        for url in private_names + ["https://203.0.113.7/", "https://[::1]/", "https://localhost/", "http://example.com/",
                                    "https://intranet/"]:
            found = shell_check.fetch("x", url, 1, opener)
            self.assertEqual(found["result"], "refused", url)
            self.assertIn("not asked", found["reason"], url)
        self.assertEqual(opener.asked, [])

    def test_the_whole_run_asks_exactly_the_issues_public_addresses(self):
        opener = opener_for({})
        everything(opener=opener)
        hosts = [urllib.parse.urlsplit(url).hostname for url in opener.asked]
        self.assertEqual(hosts, ["example.com", "docs.github.com", "developer.mozilla.org", "kubernetes.io", "en.wikipedia.org",
                                 "registry.npmjs.org", "files.pythonhosted.org", "static.crates.io", "github.com"])
        self.assertTrue(all(url.startswith("https://") for url in opener.asked), opener.asked)


class CommandTest(unittest.TestCase):
    def test_tool_not_on_path_is_missing_and_not_started(self):
        run = fake_run({})
        found = shell_check.command("blender", ["blender", "--version"], 1, which=lambda n: None, run=run)
        self.assertEqual((found["result"], found["reason"]), ("missing", "not on PATH"))
        self.assertEqual(run.started, [])

    def test_tool_that_answers_works_with_its_version_line(self):
        run = fake_run({"java": (0, "", "openjdk version \"21.0.2\"\nOpenJDK Runtime\n")})
        found = shell_check.command("java", ["java", "-version"], 1, which=lambda n: "/x", run=run)
        self.assertEqual((found["result"], found["reason"]), ("works", "version 21.0.2"))

    def test_command_not_found_behind_a_wrapper_is_missing(self):
        run = fake_run({"gradle": (127, "", "gradle: command not found\n")})
        found = shell_check.command("gradle", ["gradle", "--version"], 1, which=lambda n: "/x", run=run)
        self.assertEqual((found["result"], found["reason"]), ("missing", "exit 127 (command not found)"))

    def test_tool_that_errs_is_refused(self):
        run = fake_run({"docker": (1, "", "Cannot connect to the Docker daemon\n")})
        found = shell_check.command("docker", ["docker", "run"], 1, which=lambda n: "/x", run=run)
        self.assertEqual((found["result"], found["reason"]), ("refused", "exit 1 (no docker daemon)"))

    def test_tool_that_hangs_is_refused(self):
        run = fake_run({"flutter": subprocess.TimeoutExpired(["flutter"], 1)})
        found = shell_check.command("flutter", ["flutter", "--version"], 1, which=lambda n: "/x", run=run)
        self.assertEqual((found["result"], found["reason"]), ("refused", "no answer in 1s"))

    def test_tool_that_cannot_start_is_refused(self):
        run = fake_run({"node": PermissionError(13, "Permission denied")})
        found = shell_check.command("node", ["node", "--version"], 1, which=lambda n: "/x", run=run)
        self.assertEqual((found["result"], found["reason"]), ("refused", "PermissionError (EACCES)"))

    def test_container_run_is_tried_for_each_runtime_present(self):
        run = fake_run({"podman": (0, "", "")})
        rows = shell_check.containers(1, which=lambda n: "/x" if n == "podman" else None, run=run)
        self.assertEqual([(r["check"], r["result"], r["reason"]) for r in rows],
                         [("containers (docker)", "missing", "not on PATH"),
                          ("containers (podman)", "works", "ran a busybox container")])
        self.assertEqual(run.started[0][:3], ["podman", "run", "--rm"])

    def test_gpu_answers_through_the_first_tool_on_path(self):
        run = fake_run({"nvidia-smi": (0, "GPU 0: NVIDIA RTX 4090 (UUID: x)\n", "")})
        found = shell_check.gpu(1, which=lambda n: "/x" if n == "nvidia-smi" else None, run=run)
        self.assertEqual(found["result"], "works")
        self.assertEqual(found["reason"], "nvidia-smi: answered, 1 GPU")
        self.assertEqual(shell_check.gpu(1, which=lambda n: None, run=run)["result"], "missing")


class WholeTest(unittest.TestCase):
    def test_every_check_has_a_row_in_order(self):
        rows = everything()
        names = [r["check"] for r in rows]
        expected = [n for n, _ in shell_check.PAGES + shell_check.DOWNLOADS] + \
            ["containers (docker)", "containers (podman)", "device /dev/kvm", "device /dev/dri", "GPU"] + \
            [n for n, _ in shell_check.TOOLS] + ["memory", "processors", "disk (here)"]
        self.assertEqual(names, expected)
        for r in rows:
            self.assertIn(r["result"], ("works", "refused", "missing"))
        found = by_check(rows)
        self.assertEqual(found["git"]["result"], "works")
        self.assertEqual(found["kubectl"]["result"], "missing")
        self.assertEqual(found["device /dev/kvm"]["result"], "missing")
        self.assertEqual(found["memory"]["reason"], "7.8 GiB free of 15.6 GiB")
        self.assertEqual(found["processors"]["reason"], "4 usable")
        self.assertEqual(found["disk (here)"]["reason"], "40.0 GiB free of 100.0 GiB")

    def test_devices_present_work(self):
        found = by_check(everything(exists=lambda path: path == "/dev/dri"))
        self.assertEqual((found["device /dev/dri"]["result"], found["device /dev/kvm"]["result"]), ("works", "missing"))

    def test_a_check_that_crashes_does_not_stop_the_others(self):
        def broken(request, timeout):
            raise ValueError("a bug in the check")
        rows = everything(opener=broken, meminfo=lambda: "garbage")
        found = by_check(rows)
        self.assertEqual(found["page example.com"],
                         {"check": "page example.com", "result": "refused", "reason": "the check itself failed: ValueError"})
        self.assertEqual(found["memory"]["result"], "missing")
        self.assertEqual(found["git"]["result"], "works", "the checks after a broken one still ran")

    def test_environment_values_are_never_printed(self):
        secret_like = "zq-not-a-real-value-8231"
        os.environ["SHELL_CHECK_TEST_VALUE"] = secret_like
        try:
            run = fake_run({"git": (1, "", f"fatal: bad config value {secret_like}\n")})
            found = shell_check.command("git", ["git", "--version"], 1, which=lambda n: "/x", run=run)
            self.assertNotIn(secret_like, found["reason"])
            self.assertEqual(found["reason"], "exit 1")
        finally:
            del os.environ["SHELL_CHECK_TEST_VALUE"]

    def test_long_reasons_are_cut_to_one_short_line(self):
        reason = shell_check.scrub("a\nb " + "x" * 300, environ={})
        self.assertLessEqual(len(reason), shell_check.REASON_CHARS)
        self.assertTrue(reason.startswith("a b x"))
        self.assertNotIn("\n", reason)

    def test_table_and_json(self):
        rows = everything()
        text = shell_check.table(rows)
        self.assertTrue(text.startswith("check"))
        self.assertIn("page example.com", text)
        self.assertIn("proxy refused the tunnel: HTTP 403 Forbidden", text)
        works = sum(r["result"] == "works" for r in rows)
        refused = sum(r["result"] == "refused" for r in rows)
        missing = sum(r["result"] == "missing" for r in rows)
        self.assertTrue(text.endswith(f"{works} works, {refused} refused, {missing} missing"))
        self.assertEqual(json.loads(json.dumps(rows)), rows)

    def test_main_never_fails_and_prints_json(self):
        original = shell_check.run_all
        shell_check.run_all = lambda timeout: [shell_check.row("git", "missing", "not on PATH")]
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                code = shell_check.main(["--json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue()), [{"check": "git", "result": "missing", "reason": "not on PATH"}])
        finally:
            shell_check.run_all = original


def redirect(location, code=302):
    return b"HTTP/1.1 %d Moved\r\nlocation: %s\r\ncontent-length: 0\r\n\r\n" % (code, location.encode())


class RedirectTest(unittest.TestCase):
    """Every hop of a redirect is checked as the first address is: a hop that is not a
    public https name is refused and never asked."""

    def test_redirect_to_a_private_name_is_refused_and_not_asked(self):
        for suffix in shell_check.PRIVATE_SUFFIXES:
            target = f"https://box{suffix}/x"
            opener = opener_for({"example.com": redirect(target), f"box{suffix}": NPM_200})
            found = shell_check.fetch("page example.com", "https://example.com/", 1, opener)
            self.assertEqual((found["result"], found["reason"]),
                             ("refused", "HTTP 302, not followed: redirect to a non-public address"), target)
            self.assertEqual(opener.asked, ["https://example.com/"], target)

    def test_redirect_to_a_number_localhost_or_plain_http_is_refused(self):
        for target in ("https://192.0.2.7/", "https://[fd00::1]/", "https://localhost/", "http://example.org/",
                       "https://intranet/", "ftp://example.org/file"):
            opener = opener_for({"example.com": redirect(target, 301)})
            found = shell_check.fetch("page example.com", "https://example.com/", 1, opener)
            self.assertEqual(found["result"], "refused", target)
            self.assertIn("not followed", found["reason"], target)
            self.assertEqual(opener.asked, ["https://example.com/"], target)

    def test_redirect_to_a_public_address_is_followed_hop_by_hop(self):
        opener = opener_for({"docs.github.com": [redirect("/en/latest", 301), redirect("https://registry.npmjs.org/x", 307)],
                             "registry.npmjs.org": NPM_200})
        found = shell_check.fetch("page docs.github.com", "https://docs.github.com/en", 1, opener)
        self.assertEqual((found["result"], found["reason"]), ("works", "HTTP 200, 3619 bytes after 2 redirects"))
        self.assertEqual(opener.asked, ["https://docs.github.com/en", "https://docs.github.com/en/latest",
                                        "https://registry.npmjs.org/x"])

    def test_a_private_hop_later_in_the_chain_is_refused(self):
        opener = opener_for({"example.com": [redirect("https://example.com/a"), redirect(f"https://db{shell_check.PRIVATE_SUFFIXES[-2]}/")]})
        found = shell_check.fetch("page example.com", "https://example.com/", 1, opener)
        self.assertEqual(found["result"], "refused")
        self.assertIn("not followed: redirect to a non-public address", found["reason"])
        self.assertEqual(opener.asked, ["https://example.com/", "https://example.com/a"])

    def test_a_redirect_loop_stops_at_the_limit(self):
        hops = shell_check.MAX_REDIRECTS + 3
        opener = opener_for({"example.com": [redirect("https://example.com/") for _ in range(hops)]})
        found = shell_check.fetch("page example.com", "https://example.com/", 1, opener)
        self.assertEqual((found["result"], found["reason"]), ("refused", f"more than {shell_check.MAX_REDIRECTS} redirects"))
        self.assertEqual(len(opener.asked), shell_check.MAX_REDIRECTS + 1)

    def test_a_redirect_without_a_location_is_refused(self):
        opener = opener_for({"example.com": b"HTTP/1.1 302 Found\r\ncontent-length: 0\r\n\r\n"})
        found = shell_check.fetch("page example.com", "https://example.com/", 1, opener)
        self.assertEqual((found["result"], found["reason"]), ("refused", "HTTP 302 without a location"))

    def test_an_opener_that_followed_by_itself_is_still_judged(self):
        """Belt and braces: had anything followed a redirect behind the script's back,
        the address it ended on is judged too and the answer is not reported as works."""
        class Answer(io.BytesIO):
            status = 200

            def geturl(self):
                return f"https://box{shell_check.PRIVATE_SUFFIXES[-2]}/landed"

        found = shell_check.fetch("page example.com", "https://example.com/", 1, lambda request, timeout: Answer(b"x"))
        self.assertEqual((found["result"], found["reason"]), ("refused", "ended on a non-public address"))


class RawTextTest(unittest.TestCase):
    """A row's reason is the script's own words: never a tool's output, a server's
    words or an error's message, any of which can carry an environment value."""

    def test_a_tools_stderr_is_never_in_its_row(self):
        noise = "fatal: unable to access 'https://someone:opaque-words@host.example/': bad"
        run = fake_run({"git": (128, "", noise + "\n")})
        found = shell_check.command("git", ["git", "--version"], 1, which=lambda n: "/x", run=run)
        self.assertEqual(found["reason"], "exit 128")

    def test_known_failures_are_named_in_the_scripts_own_words(self):
        for err, words in (("Got permission denied while trying to connect to the socket", "permission denied"),
                           ("Error: no space left on device while writing layer", "no space left on device"),
                           ("Error response from daemon: pull access denied for x", "image not available"),
                           ("Temporary failure in name resolution", "name does not resolve")):
            run = fake_run({"docker": (125, "", err + "\n")})
            found = shell_check.command("docker", ["docker", "run"], 1, which=lambda n: "/x", run=run)
            self.assertEqual(found["reason"], f"exit 125 ({words})", err)

    def test_a_tools_version_line_is_cut_to_its_version(self):
        for out, err, version in (("git version 2.45.0 (Apple Git-154; token=zz-abc)\n", "", "version 2.45.0"),
                                  ("v20.11.1\n", "", "version 20.11.1"),
                                  ("go version go1.23.4 linux/amd64\n", "", "version 1.23.4"),
                                  ("", "ffmpeg version 6.1.1-3ubuntu5 Copyright (c) someone\n", "version 6.1.1"),
                                  ("some tool, no number here\n", "", "answered (exit 0)")):
            run = fake_run({"t": (0, out, err)})
            found = shell_check.command("t", ["t", "--version"], 1, which=lambda n: "/x", run=run)
            self.assertEqual((found["result"], found["reason"]), ("works", version), out or err)

    def test_an_os_error_is_named_by_its_kind(self):
        run = fake_run({"node": OSError(8, "Exec format error: /opt/someones/secret/path")})
        found = shell_check.command("node", ["node", "--version"], 1, which=lambda n: "/x", run=run)
        self.assertEqual(found["reason"], "OSError (ENOEXEC)")

    def test_network_failures_are_named_by_kind(self):
        import socket
        import ssl
        for error, words in ((socket.gaierror(-3, "Temporary failure in name resolution for db.secret.example"),
                              "name does not resolve"),
                             (ConnectionRefusedError(111, "Connection refused by 198.51.100.9"), "connection refused"),
                             (ConnectionResetError(104, "reset"), "connection reset"),
                             (ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed cert in chain"),
                              "TLS certificate not trusted"),
                             (OSError("Tunnel connection failed: 407 Proxy Authentication Required"),
                              "proxy refused the tunnel: HTTP 407 Proxy Authentication Required"),
                             (OSError("Tunnel connection failed: 499 some proxy's own words"),
                              "proxy refused the tunnel: HTTP 499"),
                             (OSError(5, "odd words from somewhere"), "OSError (EIO)"),
                             (OSError("odd words from somewhere"), "OSError")):
            found = shell_check.fetch("page example.com", "https://example.com/", 1, opener_for({"example.com": error}))
            self.assertEqual((found["result"], found["reason"]), ("refused", words), repr(error))

    def test_a_servers_own_reason_phrase_is_not_printed(self):
        odd = b"HTTP/1.1 403 Go away, user zz-opaque\r\ncontent-length: 0\r\n\r\n"
        found = shell_check.fetch("page example.com", "https://example.com/", 1, opener_for({"example.com": odd}))
        self.assertEqual(found["reason"], "HTTP 403 Forbidden")
        odd = b"HTTP/1.1 599 Whatever\r\ncontent-length: 0\r\n\r\n"
        found = shell_check.fetch("page example.com", "https://example.com/", 1, opener_for({"example.com": odd}))
        self.assertEqual(found["reason"], "HTTP 599")


class ScrubTest(unittest.TestCase):
    """The scrubber is the second guard: whatever reaches a reason, no environment
    value does, short or reformatted."""

    def test_short_values_are_blanked_as_whole_words(self):
        self.assertEqual(shell_check.scrub("pin qz7k here", environ={"PIN": "qz7k"}), "pin [env] here")
        # A short value inside a longer word is left: blanking it would garble the line for nothing.
        self.assertEqual(shell_check.scrub("aqz7kb", environ={"PIN": "qz7k"}), "aqz7kb")
        # Three characters and under are too common to blank (SHLVL=1, CI=yes).
        self.assertEqual(shell_check.scrub("exit 1 yes", environ={"SHLVL": "1", "X": "yes"}), "exit 1 yes")

    def test_reformatted_values_are_blanked(self):
        import base64
        import urllib.parse as parse
        value = "Opaque Value/with&odd=chars 77"
        env = {"V": value, "W": "two  spaced\nwords-here"}
        for shown in (value, value.upper(), value.lower(), parse.quote(value, safe=""), parse.quote_plus(value),
                      base64.b64encode(value.encode()).decode(), base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")):
            self.assertEqual(shell_check.scrub(f"a {shown} b", environ=env), "a [env] b", shown)
        self.assertEqual(shell_check.scrub("a two spaced words-here b", environ=env), "a [env] b")

    def test_a_value_is_blanked_before_the_line_is_cut(self):
        value = "v" * 40 + "-opaque"
        line = shell_check.scrub("x" * 80 + " " + value, environ={"V": value})
        self.assertNotIn("vvvv", line)


if __name__ == "__main__":
    unittest.main()
