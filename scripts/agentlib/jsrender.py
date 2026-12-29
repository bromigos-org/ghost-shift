"""Pages that draw their text with JavaScript, rendered in a sandbox
(docs/schedules.md, "When a page is rendered").

`fetch_page` (agentlib/localmodel.py) reads a page as text the way it always
has. Only when what came back is a JavaScript shell (an empty mount point and
a script that fills it) and not a sign-in page does it ask this module to open
the page in a headless browser and read the text the page draws. Plain HTML
never starts a browser, and a sign-in page is never rendered.

The browser is a sandbox:

- cookie-free: a fresh browser context for each page, closed after it; no
  cookie or storage is carried in, no request header but the user agent and
  Accept goes out, and no Set-Cookie comes back in;
- egress: the browser itself reaches nothing. Every request it makes is
  served by `Sandbox.serve`, which fetches it with the run's own fetcher
  (urllib, so the lane's egress proxy from the environment, as `fetch_page`),
  and only a GET or HEAD of a public http(s) address (`localmodel.public_url`).
  Entry redirects are followed explicitly under the same policy. Browser
  redirects later in the render are refused. Whatever the routes do not see
  (a WebSocket, WebRTC) goes to a proxy that does not exist and fails;
- time: one deadline for the whole page (`Limits.seconds`); a request after
  it is refused and the parent terminates a stalled render worker;
- size: at most `Limits.requests` requests and `Limits.bytes` bytes read
  over all of them; a response that would pass the budget is refused whole;
  the text is cut to `Limits.chars` characters.

Playwright and its Chromium are optional: where they are not installed
(the lane's image today, CI) `available()` is False and a shell comes back
as its text before rendering, labeled so. The policy (`kind`, `Sandbox`) is
standard library only.
"""

from __future__ import annotations

import html.parser
import http.client
import multiprocessing
import re
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["Limits", "Sandbox", "Rendered", "kind", "sign_in_address", "available", "render", "label", "SHELL", "STATIC", "SIGN_IN"]

STATIC, SHELL, SIGN_IN = "static", "js_shell", "sign_in"

# A shell's own text (a title, "Loading…") stays under this many characters.
SHELL_TEXT_CHARS = 200
MOUNT_IDS = ("root", "app", "__next", "__nuxt", "svelte", "main-app", "react-root")
SIGN_IN_PATH = re.compile(r"/(log-?in|log-?on|sign-?in|sign-?on|signin|auth|oauth2?|sso|saml|session/new|users/sign_in|account/login)"
                          r"(?:[/?#.]|$)", re.I)
SIGN_IN_WORDS = re.compile(r"\b(sign|log)\s?-?in\b", re.I)
USER_AGENT = "scheduled-digest/1 (rendered)"


class Limits:
    """What one rendered page may take: seconds for the whole page, requests,
    bytes over all of them, and characters of text kept."""

    def __init__(self, seconds: float = 20.0, requests: int = 60, bytes: int = 5 * 1024 * 1024, chars: int = 20_000):  # noqa: A002
        self.seconds, self.requests, self.bytes, self.chars = float(seconds), int(requests), int(bytes), int(chars)


class _Shape(html.parser.HTMLParser):
    """What a page is made of: its scripts, empty mount points, password
    fields, forms, title and noscript text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.scripts = 0
        self.password = False
        self.mount_ids: set[str] = set()
        self.open_mount: list[str] = []
        self.filled: set[str] = set()
        self.title = ""
        self.noscript = ""
        self._in = ""

    def handle_starttag(self, tag, attrs):
        attrs = {k.lower(): (v or "") for k, v in attrs}
        if tag == "script":
            self.scripts += 1
            self._in = "script"
        elif tag == "input" and attrs.get("type", "").lower() == "password":
            self.password = True
        elif tag in ("title", "noscript"):
            self._in = tag
        if attrs.get("id", "").lower() in MOUNT_IDS and tag in ("div", "main", "section", "body"):
            self.mount_ids.add(attrs["id"].lower())
            self.open_mount.append(attrs["id"].lower())
        elif self.open_mount and tag not in ("script", "noscript", "style"):
            self.filled.add(self.open_mount[-1])

    def handle_endtag(self, tag):
        if tag in ("script", "title", "noscript"):
            self._in = ""
        if tag in ("div", "main", "section", "body") and self.open_mount:
            self.open_mount.pop()

    def handle_data(self, data):
        if self._in == "title":
            self.title += data
        elif self._in == "noscript":
            self.noscript += data
        elif self.open_mount and data.strip() and self._in != "script":
            self.filled.add(self.open_mount[-1])


def _shape(html_text: str) -> _Shape:
    shape = _Shape()
    try:
        shape.feed(html_text)
    except Exception:  # noqa: BLE001 - a page we cannot parse is read as static, as before
        return _Shape()
    return shape


def sign_in_address(url: str) -> bool:
    """An address that is a sign-in page by its path (…/login, …/signin,
    …/oauth/…, …/session/new)."""
    try:
        path = urllib.parse.urlsplit(url).path or "/"
    except ValueError:
        return False
    return bool(SIGN_IN_PATH.search(path))


def kind(url: str, html_text: str, text: str) -> str:
    """`sign_in`, `js_shell` or `static` for a page as fetched: `html_text`
    the page's HTML, `text` what `page_text` made of it.

    A sign-in page: a password field, a sign-in address, or a title that says
    sign in (or log in) on a page with a form. A JavaScript shell: a script and either a
    noscript that asks for JavaScript or an empty mount point (`#root`,
    `#app`, `#__next`…), with no more than a shell's text. Everything else is
    static and read as before."""
    shape = _shape(html_text)
    if shape.password or sign_in_address(url) or (SIGN_IN_WORDS.search(shape.title) and "<form" in html_text.lower()):
        return SIGN_IN
    if not shape.scripts or len(text) > 2 * SHELL_TEXT_CHARS:
        return STATIC
    empty_mount = bool(shape.mount_ids - shape.filled)
    asks_js = "javascript" in shape.noscript.lower()
    if empty_mount or asks_js:
        return SHELL
    return STATIC


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - redirects are handled by the render policy
        return None


_OPENER = urllib.request.build_opener(_NoRedirects())


def _no_redirects(request, timeout=0):
    return _OPENER.open(request, timeout=timeout)


class Sandbox:
    """The only way out for the browser: each request is checked against the
    page's limits and the run's egress, then fetched here.

    `serve(method, url)` returns {status, headers, body} to hand the browser,
    or None (refused; the reason is in `refused`). `opener` is called as
    urllib.request.urlopen is (request, timeout=) and must not follow
    redirects; `allowed(url)` is the run's egress rule."""

    PASSED_HEADERS = ("content-type", "location", "content-language", "cache-control",
                      "content-security-policy", "content-security-policy-report-only",
                      "x-content-type-options", "x-frame-options", "referrer-policy",
                      "cross-origin-resource-policy", "cross-origin-opener-policy",
                      "cross-origin-embedder-policy", "permissions-policy")

    def __init__(self, limits: Limits | None = None, opener=None, clock=time.monotonic, allowed=None):
        if allowed is None:
            from .localmodel import public_url  # noqa: PLC0415 - one rule for both paths, no import cycle
            allowed = public_url
        self.limits = limits or Limits()
        self.opener = opener or _no_redirects
        self.clock = clock
        self.allowed = allowed
        self.deadline = clock() + self.limits.seconds
        self.used = 0
        self.count = 0
        self.fetched: list[str] = []
        self.refused: list[tuple[str, str]] = []

    def left(self) -> float:
        return max(0.0, self.deadline - self.clock())

    def _refuse(self, url: str, why: str):
        self.refused.append((url[:300], why))
        return None

    def serve(self, method: str, url: str):
        method = str(method or "").upper()
        if method not in ("GET", "HEAD"):
            return self._refuse(url, "method")
        if not self.allowed(url):
            return self._refuse(url, "egress")
        if self.left() <= 0:
            return self._refuse(url, "time")
        if self.count >= self.limits.requests or self.used >= self.limits.bytes:
            return self._refuse(url, "size")
        self.count += 1
        request = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        try:
            response = self.opener(request, timeout=self.left())
        except urllib.error.HTTPError as error:
            response = error
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return self._refuse(url, "unreachable")
        status = response.code
        body = bytearray()
        try:
            while method != "HEAD":
                if self.left() <= 0:
                    return self._refuse(url, "time")
                chunk = response.read1(min(64 * 1024, self.limits.bytes - self.used + 1))
                if not chunk:
                    if response.length:
                        return self._refuse(url, "unreachable")
                    break
                self.used += len(chunk)
                if self.used > self.limits.bytes:
                    return self._refuse(url, "size")
                body.extend(chunk)
        except http.client.IncompleteRead as error:
            self.used += len(error.partial)
            return self._refuse(url, "unreachable")
        except (TimeoutError, OSError, ValueError, http.client.HTTPException):
            return self._refuse(url, "unreachable")
        finally:
            response.close()
        if self.left() <= 0:
            return self._refuse(url, "time")
        headers = {}
        for name in self.PASSED_HEADERS:
            values = response.headers.get_all(name, [])
            if values:
                headers[name] = urllib.parse.urljoin(url, values[0]) if name == "location" else ", ".join(values)
        self.fetched.append(url[:300])
        return {"status": status, "headers": headers, "body": bytes(body)}


class Rendered:
    """What a render gave: `text` (empty when not rendered), `why_not` (a
    reason in words when it was not), and the sandbox's record."""

    def __init__(self, text: str = "", why_not: str = "", sandbox: Sandbox | None = None):
        self.text, self.why_not, self.sandbox = text, why_not, sandbox

    @property
    def ok(self) -> bool:
        return bool(self.text) and not self.why_not


def label(rendered: Rendered) -> str:
    """The line put above rendered text, so the reader knows what it is."""
    box = rendered.sandbox
    limits = box.limits if box else Limits()
    refused = f" {len(box.refused)} of its requests were refused." if box and box.refused else ""
    return (f"[Rendered: this page draws its text with JavaScript, so it was opened in a sandboxed browser (no cookies, public addresses "
            f"only, at most {int(limits.seconds)} seconds and {limits.bytes // (1024 * 1024)} MB).{refused}]")


def _playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: PLC0415 - optional: only where a browser is installed
    except ImportError:
        return None
    return sync_playwright


def available() -> bool:
    """Whether this machine can render: Playwright is installed (its
    Chromium is checked when it starts)."""
    return _playwright() is not None


# Nothing the routes do not serve may leave: a proxy that does not exist,
# with no implicit loopback bypass, and no UDP that skips it.
DEAD_PROXY = "http://127.0.0.1:9"
BROWSER_ARGS = ["--disable-gpu", "--proxy-bypass-list=<-loopback>", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-background-networking", "--no-pings"]
SETTLE_MS = 2_000


REDIRECTS = {301, 302, 303, 307, 308}
TIME_LIMIT = "it took longer than its time limit"
SIGN_IN_PAGE = "the page turned out to be a sign-in page"


def _navigation_signs_in(url, response):
    body = response["body"].decode("utf-8", "replace")
    return kind(url, body, "") == SIGN_IN


def _render(url, sandbox, sync_playwright):
    limits = sandbox.limits
    from playwright.sync_api import TimeoutError as BrowserTimeout  # noqa: PLC0415

    # Follow the entry document before giving Chromium its final URL. Never
    # fulfill a browser route with a 3xx, since the next hop may skip routing.
    url = urllib.parse.urldefrag(url).url
    entry = sandbox.serve("GET", url)
    while entry and entry["status"] in REDIRECTS:
        url = urllib.parse.urldefrag(entry["headers"].get("location", "")).url
        entry = sandbox.serve("GET", url)
    if not entry:
        why = TIME_LIMIT if sandbox.left() <= 0 else "the browser could not open the page"
        return Rendered(why_not=why, sandbox=sandbox)
    if _navigation_signs_in(url, entry):
        return Rendered(why_not=SIGN_IN_PAGE, sandbox=sandbox)

    navigation_failure = ""

    def route(handle):
        nonlocal entry, navigation_failure
        request = handle.request
        navigation = request.is_navigation_request()
        if entry is not None and request.url == url and navigation:
            served, entry = entry, None
        else:
            served = sandbox.serve(request.method, request.url)
        if served and 300 <= served["status"] < 400:
            sandbox._refuse(request.url, "redirect")
            served = None
        if navigation and served and _navigation_signs_in(request.url, served):
            navigation_failure = SIGN_IN_PAGE
            served = None
        if served is None:
            if navigation and not navigation_failure:
                navigation_failure = "the browser could not open a navigation"
            handle.abort("blockedbyclient")
        else:
            handle.fulfill(status=served["status"], headers=served["headers"], body=served["body"])

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, chromium_sandbox=True, proxy={"server": DEAD_PROXY}, args=BROWSER_ARGS,
                                        timeout=max(1, int(sandbox.left() * 1000)))
            try:
                context = browser.new_context(service_workers="block", accept_downloads=False, java_script_enabled=True,
                                              user_agent=USER_AGENT, bypass_csp=False)
                context.route("**/*", route)
                page = context.new_page()
                page.set_default_timeout(max(1, int(sandbox.left() * 1000)))
                page.goto(url, wait_until="load", timeout=max(1, int(sandbox.left() * 1000)))
                try:
                    page.wait_for_load_state("networkidle", timeout=max(1, int(min(SETTLE_MS / 1000, sandbox.left()) * 1000)))
                except BrowserTimeout:  # A page that keeps fetching can still have readable text.
                    pass
                if navigation_failure:
                    return Rendered(why_not=navigation_failure, sandbox=sandbox)
                if sandbox.left() <= 0:
                    return Rendered(why_not="it took longer than its time limit", sandbox=sandbox)
                if sign_in_address(page.url) or page.query_selector("input[type=password]") is not None:
                    return Rendered(why_not="the page turned out to be a sign-in page", sandbox=sandbox)
                text = page.locator("body").inner_text(timeout=max(1, int(sandbox.left() * 1000)))
                context.close()
            finally:
                browser.close()
    except Exception as error:  # noqa: BLE001 - Playwright raises its own error types; the reason is kept, in words
        why = navigation_failure or (TIME_LIMIT if isinstance(error, BrowserTimeout) else f"the browser failed ({type(error).__name__})")
        return Rendered(why_not=why, sandbox=sandbox)
    if sandbox.left() <= 0:
        return Rendered(why_not="it took longer than its time limit", sandbox=sandbox)
    text = re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t\r\f\v]+", " ", text)).strip()[:limits.chars]
    if not text:
        return Rendered(why_not="the page drew no text", sandbox=sandbox)
    return Rendered(text=text, sandbox=sandbox)


def _render_worker(send, sandbox, url, sync_playwright):
    with send:
        try:
            result = _render(url, sandbox, sync_playwright)
        except (OSError, ValueError, http.client.HTTPException) as error:
            result = Rendered(why_not=f"the browser worker failed ({type(error).__name__})")
        send.send((result.text, result.why_not, sandbox.used, sandbox.count, sandbox.fetched, sandbox.refused))


def render(url: str, limits: Limits | None = None, opener=None) -> Rendered:
    """Render with a killable worker so stalled network calls cannot hold the job."""
    sandbox = Sandbox(limits, opener=opener)
    sync_playwright = _playwright()
    if sync_playwright is None:
        return Rendered(why_not="no browser is installed here", sandbox=sandbox)
    if not sandbox.allowed(url):
        return Rendered(why_not="only public http(s) pages can be opened", sandbox=sandbox)

    # The job runs on Linux. Fork keeps the lane's opener and proxy in the
    # worker. Killing the worker closes its sockets and Playwright driver pipe.
    if "fork" not in multiprocessing.get_all_start_methods():
        return Rendered(why_not="the render worker is unavailable on this platform", sandbox=sandbox)
    ctx = multiprocessing.get_context("fork")
    receive, send = ctx.Pipe(duplex=False)
    with receive, send:
        worker = ctx.Process(target=_render_worker, args=(send, sandbox, url, sync_playwright))
        try:
            worker.start()
        except OSError:
            return Rendered(why_not="the browser worker could not start", sandbox=sandbox)
        send.close()
        try:
            if not receive.poll(sandbox.left()):
                return Rendered(why_not=TIME_LIMIT, sandbox=sandbox)
            text, why, sandbox.used, sandbox.count, sandbox.fetched, sandbox.refused = receive.recv()
            if sandbox.left() <= 0:
                return Rendered(why_not=TIME_LIMIT, sandbox=sandbox)
            return Rendered(text=text, why_not=why, sandbox=sandbox)
        except EOFError:
            return Rendered(why_not="the browser worker failed", sandbox=sandbox)
        finally:
            worker.join(timeout=sandbox.left())
            if worker.is_alive():
                worker.kill()
                worker.join()
            worker.close()
