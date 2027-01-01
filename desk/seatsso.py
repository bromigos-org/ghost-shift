#!/usr/bin/env python3
"""VECTOR's seat signs itself in to Google, with no password and no code
(docs/agent-seat-sso.md): the lab is the SAML sign-in provider for the
company's agent seat, and only the desk's own Chrome answers its sign-in page.

    seatsso.py <seat address>

Prints one JSON line: {"result", "say", "via"?}. `result` is one of:
  signed_in    the seat is on its Google Account page (`via`: `sso` when this
               run signed it in, `already` when it was signed in);
  refused      the lab refused to sign (its reason and words in `say`);
  no_profile   Google asked for the seat's password: its SSO profile is not
               assigned to it (Google Admin), so Google never asked the lab;
  not_sent     Google never sent the desk to the lab's sign-in page in time;
  not_finished the lab signed, but Google showed a page of its own after it
               (a first-time welcome, a question): an owner finishes it once
               over the live view's wheel;
  failed       the desk's Chrome could not be driven.

How: Google sends a seat whose profile is the lab's to the profile's sign-in
page, `https://seat-sso.bromigos.org/<business>/sso?SAMLRequest=...`. That
address is answered here and nowhere else: the desk's Chrome pauses the
request (DevTools' Fetch domain, which also catches it as the target of
Google's redirect), hands the whole address to deskd (`{"ask": url}` on
stdout; deskd asks the broker with the seat key only it holds, `POST
/v1/session/desk/seat-sign-in`, and answers on stdin), and fulfils the request
with a page that posts the broker's signed response to Google (SAML's POST
binding). The broker decides what it signs (broker/seat_sso.py); nothing
here holds a key, and nothing a page sends reaches the broker but that one
address.

It drives the Chrome people already see on the desk with Playwright from the
media kit, through deskd's DevTools address (DESK_DEVTOOLS; Chrome opens no
debugging port), as desk/meet.py does. It never holds the session grant or
the seat key. shell/tests/test_seat_sso.py runs it
against a stand-in Google and a stand-in broker.
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import sys
import time
import urllib.parse

# deskd's DevTools for its helpers (desk/devtools.py): set by deskd in their environment.
CDP = os.environ.get("DESK_DEVTOOLS", "")
SIGN_IN_PATTERN = "https://seat-sso.bromigos.org/*"
GOOGLE_SIGN_IN = "https://accounts.google.com/ServiceLogin"
SEAT_URL = "https://myaccount.google.com/"
SIGNED_IN = re.compile(r"https://myaccount\.google\.com(/[^\s]*)?")
SECONDS = 90
ASK_GAP_SECONDS = 4
MAX_ASKS = 3
MAX_SIGNED = 2
SEAT_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}@[a-z0-9.-]{1,200}\.[a-z]{2,63}")
NEXT = re.compile(r"^Next$")

SAY = {
    "signed_in": "VECTOR's seat is signed in to Google.",
    "no_profile": "Google asked for the seat's password: its single sign-on profile is not assigned to it in Google Admin "
                  "(`bromigos desk sso` says how). Until then an owner signs it in over the wheel.",
    "not_sent": "Google did not send the desk to the lab's sign-in page: the seat's single sign-on profile is not set up yet "
                "(`bromigos desk sso`).",
    "not_finished": "The lab signed the seat in, but Google showed a page of its own after it (a first-time welcome or a question): "
                    "an owner finishes it once over the live view's wheel.",
}


def autopost(acs: str, saml_response: str, relay_state: str) -> bytes:
    """The page that posts the signed response to Google's ACS (SAML's POST binding)."""
    field = lambda name, value: f'<input type="hidden" name="{name}" value="{html.escape(value, quote=True)}">'  # noqa: E731
    return ("<!doctype html><html><head><meta charset=\"utf-8\"><title>Signing VECTOR's seat in</title></head><body>"
            "<p>Signing VECTOR's seat in to Google…</p>"
            f'<form method="post" action="{html.escape(acs, quote=True)}">{field("SAMLResponse", saml_response)}'
            f'{field("RelayState", relay_state) if relay_state else ""}</form>'
            "<script>document.forms[0].submit()</script></body></html>").encode("utf-8")


def refused_page(words: str) -> bytes:
    return ("<!doctype html><html><head><meta charset=\"utf-8\"><title>Not signed in</title></head><body>"
            f"<p>The lab did not sign VECTOR's seat in: {html.escape(words)}</p></body></html>").encode("utf-8")


def deskd_mint(read=sys.stdin.readline, write=sys.stdout):
    """mint(url) -> (True, the signed answer) | (False, {reason, say}), asked
    of deskd on stdout and answered on stdin: deskd alone holds the seat key."""
    def mint(url: str):
        write.write(json.dumps({"ask": url}) + "\n")
        write.flush()
        line = read()
        try:
            said = json.loads(line) if line else None
        except ValueError:
            said = None
        if not isinstance(said, dict) or not isinstance(said.get("answer"), dict):
            return False, {"reason": "no_answer", "say": "the desk did not answer"}
        return bool(said.get("ok")), said["answer"]
    return mint


def _visible(locator) -> bool:
    try:
        return locator.first.is_visible()
    except Exception:  # noqa: BLE001 - a page in the middle of changing
        return False


def sign_in(seat: str, mint, cdp: str = CDP, browser_factory=None, google: str = GOOGLE_SIGN_IN, seat_url: str = SEAT_URL,
            signed_in: re.Pattern = SIGNED_IN, seconds: float = SECONDS, pattern: str = SIGN_IN_PATTERN) -> dict:
    from playwright.sync_api import sync_playwright  # the media kit's
    state = {"signed": 0, "refused": None}
    with sync_playwright() as p:
        browser = browser_factory(p) if browser_factory else p.chromium.connect_over_cdp(cdp)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        session = context.new_cdp_session(page)

        def paused(event):
            rid, url = event.get("requestId"), (event.get("request") or {}).get("url", "")
            if state["signed"] >= MAX_SIGNED:
                ok, answer = False, {"reason": "asked_twice", "say": "Google asked the lab twice in one sign-in; the desk stops rather than loop."}
            else:
                ok, answer = mint(url)
            if ok:
                state["signed"] += 1
                body = autopost(answer["acs"], answer["saml_response"], answer.get("relay_state") or "")
            else:
                state["refused"] = answer
                body = refused_page(answer.get("say") or "refused")
            session.send("Fetch.fulfillRequest", {"requestId": rid, "responseCode": 200 if ok else 403, "body": base64.b64encode(body).decode("ascii"),
                                                  "responseHeaders": [{"name": "Content-Type", "value": "text/html; charset=utf-8"},
                                                                      {"name": "Cache-Control", "value": "no-store"}]})

        session.on("Fetch.requestPaused", paused)
        session.send("Fetch.enable", {"patterns": [{"urlPattern": pattern, "requestStage": "Request"}]})
        try:
            page.goto(seat_url, wait_until="domcontentloaded", timeout=30000)
            if signed_in.fullmatch(page.url):
                return {"result": "signed_in", "via": "already", "say": SAY["signed_in"]}
            page.goto(f"{google}?{urllib.parse.urlencode({'Email': seat, 'continue': seat_url})}", wait_until="domcontentloaded", timeout=30000)
            page.bring_to_front()
            deadline, asked, last_ask = time.time() + seconds, 0, 0.0
            while time.time() < deadline:
                if signed_in.fullmatch(page.url):
                    return {"result": "signed_in", "via": "sso" if state["signed"] else "already", "say": SAY["signed_in"]}
                if state["refused"] is not None:
                    return {"result": "refused", "reason": state["refused"].get("reason"),
                            "say": "The lab did not sign the seat in: " + (state["refused"].get("say") or "refused")}
                if not state["signed"] and _visible(page.locator("input[type=password]")):
                    return {"result": "no_profile", "say": SAY["no_profile"]}
                chooser = page.locator(f'[data-identifier="{seat}"]')
                email = page.locator("input[type=email]")
                if not state["signed"] and time.time() - last_ask > ASK_GAP_SECONDS and asked < MAX_ASKS:
                    if _visible(chooser):
                        chooser.first.click(timeout=5000)
                        asked, last_ask = asked + 1, time.time()
                    elif _visible(email):
                        if (email.first.input_value(timeout=2000) or "").strip().lower() != seat:
                            email.first.fill(seat, timeout=5000)
                        nxt = page.get_by_role("button", name=NEXT)
                        if _visible(nxt):
                            nxt.first.click(timeout=5000)
                        else:
                            email.first.press("Enter")
                        asked, last_ask = asked + 1, time.time()
                # Playwright's own wait, not time.sleep: the sync API takes the browser's events (the page's
                # address, DevTools' paused requests) only while one of its calls runs.
                page.wait_for_timeout(500)
            where = urllib.parse.urlsplit(page.url)
            return {"result": "not_finished" if state["signed"] else "not_sent", "say": SAY["not_finished" if state["signed"] else "not_sent"],
                    "at": f"{where.netloc}{where.path}"[:120]}
        finally:
            try:
                session.send("Fetch.disable")
                page.close()
            except Exception:  # noqa: BLE001 - the page or the browser may be gone already
                pass


def _not_dumpable() -> None:
    """Closed to the rest of the desk's processes (prctl PR_SET_DUMPABLE 0): the signed answers pass through here."""
    try:
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0)
    except (OSError, AttributeError):
        pass


def main(argv=None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1 or not SEAT_RE.fullmatch(args[0]):
        print("usage: seatsso.py <the seat's address>", file=sys.stderr)
        return 2
    _not_dumpable()
    try:
        result = sign_in(args[0], deskd_mint())
    except Exception as error:  # noqa: BLE001 - said, never raised: the desk carries on
        result = {"result": "failed", "say": f"The desk's Chrome could not be driven for the seat's sign-in ({type(error).__name__})."}
    print(json.dumps(result), flush=True)
    return 0 if result["result"] == "signed_in" else 1


if __name__ == "__main__":
    sys.exit(main())
