#!/usr/bin/env python3
"""VECTOR in the call (docs/desk.md, "In the call"): the desk's own Chrome
joins a Google Meet as VECTOR's own Workspace seat, presents the desk's
screen with Meet's Present button, and reads the call's captions and chat.

It drives the Chrome people already see on the desk (its DevTools port on
127.0.0.1) with Playwright, from the media kit. It joins honestly: signed in
as the seat, by its own name, invited on the event (so Meet admits it
without a knock); it never hides that it is automated, never changes its
name, and never tries to get past Meet's screening. When something is not
as expected it stops and says so: it never loops.

    meet.py <meeting url>

Commands on stdin, one JSON object per line: {"chat": text}, {"present":
true|false}, {"mute": true|false}, {"captions": true}, {"leave": true}.
Events on stdout, one JSON object per line: {"event": "state", "state",
"say"}, {"event": "caption", "speaker", "text"}, {"event": "chat",
"sender", "text"}, {"event": "participants", "names": [...], "readable": bool}
(on joining, each time who is in the call changes, read again every two
seconds as a net; `readable` false when the list cannot be read or is shorter
than Meet's own count), {"event": "done", "why", "say"}.

The page's words it looks for are Meet's English labels (the seat's
language is English); a stand-in page with the same labels is
desk/standin/meet.html, and tests/test_meet.py runs this against it.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time

CDP = "http://127.0.0.1:9222"
LOBBY_SECONDS = 600          # how long it waits to be let in
CHANGED_SECONDS = 45         # how long a step may find nothing it knows before it says the page changed

# Meet's own words, by what they mean. Several per meaning: Meet words a few
# of them differently over time and by edition.
JOIN_NOW = re.compile(r"^(Join now|Join)$")
ASK_TO_JOIN = re.compile(r"^Ask to join$")
SIGN_IN = re.compile(r"^Sign in$")
MIC_OFF = re.compile(r"^Turn off microphone")
CAM_OFF = re.compile(r"^Turn off camera")
MIC_ON = re.compile(r"^Turn on microphone")
PRESENT = re.compile(r"^(Present now|Share screen)")
STOP_PRESENTING = re.compile(r"^(Stop presenting|You are presenting)")
CAPTIONS_ON = re.compile(r"^Turn on captions")
CHAT = re.compile(r"^Chat with everyone")
LEAVE = re.compile(r"^Leave call")
WAITING = re.compile(r"(Asking to be let in|Please wait until a meeting host brings you into the call|You'll join the call when someone lets you in)", re.I)
DENIED = re.compile(r"(denied your request to join|You can't join this (call|video call)|Your request to join was declined)", re.I)
REMOVED = re.compile(r"(You've been removed from the meeting|removed you from the meeting)", re.I)
ENDED = re.compile(r"(You left the meeting|The call has ended|This meeting has ended|You've left the call)", re.I)
IN_CALL = re.compile(r"^Leave call")

# Reads the captions and the chat as they appear, in the page, and hands
# each new line to Python. Caption regions: Meet's region labelled
# "Captions"; each line has the speaker's name and the words.
OBSERVER = r"""
(() => {
  if (window.__vectorWatch) return;
  if (!document.body) { document.addEventListener('DOMContentLoaded', () => window.__vectorStart && window.__vectorStart()); }
  const seen = new WeakMap();
  const send = (kind, who, text) => { try { window.vectorEvent(JSON.stringify({kind, who, text})); } catch (e) {} };
  const scan = () => {
    const caps = document.querySelector('[aria-label="Captions"], [role="region"][aria-label*="aption"]');
    if (caps) {
      for (const line of caps.querySelectorAll('[data-caption], .caption-line, [jsname="tgaKEf"]')) {
        const who = (line.querySelector('[data-speaker], .caption-speaker') || {}).textContent || '';
        const text = (line.querySelector('[data-text], .caption-text') || line).textContent || '';
        const last = seen.get(line) || '';
        if (text.trim() && text !== last) { seen.set(line, text); send('caption', who.trim(), text.trim()); }
      }
    }
    // Who is in the call: Meet's list of people (its People panel's list items
    // when open, else its participant tiles), each with its name; and how many
    // Meet says are in the call (the People button's count). A list it cannot
    // read, or one shorter than Meet's count, is "not readable": the desk then
    // holds its page (fail closed).
    if (document.querySelector('[aria-label="Leave call"]')) {
      const names = [];
      const panel = document.querySelectorAll('[aria-label="Participants"] [role="listitem"]');
      const tiles = document.querySelectorAll('[data-participant-id]');
      for (const node of (panel.length ? panel : tiles)) {
        const name = (node.querySelector('[data-self-name], .participant-name, [data-name]') || {}).textContent
                     || node.getAttribute('data-name') || node.getAttribute('aria-label') || '';
        if (name.trim()) names.push(name.trim());
      }
      const badge = document.querySelector('[data-participant-count], [aria-label^="Show everyone"]');
      const count = badge ? parseInt(badge.getAttribute('data-participant-count') || (badge.getAttribute('aria-label').match(/\d+/) || [''])[0], 10) : NaN;
      const readable = names.length > 0 && (isNaN(count) || names.length >= count);
      const key = (readable ? 'r' : 'u') + names.slice().sort().join('\n');
      if (key !== window.__vectorPeople) { window.__vectorPeople = key; send('participants', readable ? 'readable' : '', JSON.stringify(names)); }
    }
    const chat = document.querySelector('[aria-label="Chat messages"], [aria-live="polite"][aria-label*="hat"]');
    if (chat) {
      for (const msg of chat.querySelectorAll('[data-message-id], .chat-message')) {
        if (seen.get(msg)) continue;
        seen.set(msg, 'x');
        const who = (msg.querySelector('[data-sender-name], .chat-sender') || {}).textContent || '';
        const text = (msg.querySelector('[data-message-text], .chat-text') || msg).textContent || '';
        send('chat', who.trim(), text.trim());
      }
    }
  };
  window.__vectorStart = () => {
    if (window.__vectorWatch || !document.body) return;
    window.__vectorWatch = true;
    new MutationObserver(scan).observe(document.body, {subtree: true, childList: true, characterData: true});
    // A net under the observer: who is in the call is read again every two seconds.
    setInterval(scan, 2000);
    scan();
  };
  window.__vectorStart();
})();
"""


def emit(**event) -> None:
    print(json.dumps(event), flush=True)


class Meet:
    def __init__(self, page, name: str = "VECTOR"):
        self.page = page
        self.name = name
        self.state = "opening"
        self.presenting = False
        self.last_caption = {}

    # -- the page, by role and words
    def button(self, words: re.Pattern):
        return self.page.get_by_role("button", name=words)

    def visible(self, words: re.Pattern) -> bool:
        try:
            return self.button(words).first.is_visible()
        except Exception:  # noqa: BLE001 - a page in the middle of changing
            return False

    def text_seen(self, pattern: re.Pattern) -> bool:
        try:
            return bool(pattern.search(self.page.inner_text("body", timeout=2000)))
        except Exception:  # noqa: BLE001
            return False

    def click(self, words: re.Pattern) -> bool:
        if not self.visible(words):
            return False
        self.button(words).first.click(timeout=5000)
        return True

    def set_state(self, state: str, say: str) -> None:
        self.state = state
        emit(event="state", state=state, say=say)

    def done(self, why: str, say: str) -> int:
        emit(event="done", why=why, say=say)
        return 0 if why in ("ended", "left") else 1

    # -- the steps
    def prejoin(self) -> str | None:
        """On Meet's green room: signed in, camera and microphone off, then
        join (invited: at once) or ask (a knock: wait). None, or why not."""
        deadline = time.time() + CHANGED_SECONDS
        while time.time() < deadline:
            if self.visible(SIGN_IN) and not (self.visible(JOIN_NOW) or self.visible(ASK_TO_JOIN)):
                return "not_signed_in"
            if self.text_seen(DENIED):
                return "denied"
            if self.visible(JOIN_NOW) or self.visible(ASK_TO_JOIN):
                break
            time.sleep(0.5)
        else:
            return "page_changed"
        self.click(CAM_OFF)
        self.click(MIC_OFF)
        if self.click(JOIN_NOW):
            return None
        if self.click(ASK_TO_JOIN):
            self.set_state("waiting", "Asked to join; waiting for someone in the call to let VECTOR in.")
            return None
        return "page_changed"

    def wait_in(self) -> str | None:
        deadline = time.time() + LOBBY_SECONDS
        quiet_since = time.time()
        while time.time() < deadline:
            if self.visible(IN_CALL):
                return None
            if self.text_seen(DENIED):
                return "denied"
            if self.text_seen(WAITING):
                quiet_since = time.time()
            elif time.time() - quiet_since > CHANGED_SECONDS:
                return "page_changed"
            time.sleep(1)
        return "not_admitted"

    def captions(self) -> bool:
        return self.click(CAPTIONS_ON)

    def present(self, on: bool) -> bool:
        if on and not self.presenting:
            if not self.click(PRESENT):
                return False
            # Chrome picks the whole screen by itself (deskd starts it with
            # --auto-select-desktop-capture-source); Meet then says so.
            deadline = time.time() + 15
            while time.time() < deadline:
                if self.visible(STOP_PRESENTING) or self.text_seen(re.compile(r"You are presenting", re.I)):
                    self.presenting = True
                    return True
                time.sleep(0.5)
            return False
        if not on and self.presenting:
            self.presenting = not self.click(STOP_PRESENTING)
            return not self.presenting
        return True

    def chat(self, text: str) -> bool:
        if not self.visible(re.compile(r"^Send a message")):
            self.click(CHAT)
        box = self.page.get_by_role("textbox", name=re.compile(r"Send a message"))
        try:
            box.first.fill(text[:500], timeout=5000)
            box.first.press("Enter")
            return True
        except Exception:  # noqa: BLE001
            return False

    def mute(self, on: bool) -> bool:
        return self.click(MIC_OFF) if on else self.click(MIC_ON)


def run(url: str, name: str = "VECTOR", cdp: str = CDP, browser_factory=None, stdin=None) -> int:
    from playwright.sync_api import sync_playwright  # the media kit's
    stdin = stdin or sys.stdin
    commands: list = []
    lock = threading.Lock()

    def read_commands():
        for line in stdin:
            try:
                command = json.loads(line)
            except ValueError:
                continue
            if isinstance(command, dict):
                with lock:
                    commands.append(command)

    threading.Thread(target=read_commands, daemon=True).start()
    with sync_playwright() as p:
        browser = browser_factory(p) if browser_factory else p.chromium.connect_over_cdp(cdp)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        meet = Meet(page, name)
        events: list = []
        page.expose_function("vectorEvent", lambda raw: events.append(raw))
        page.add_init_script(OBSERVER)
        meet.set_state("opening", "Opening the call.")
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.bring_to_front()
        why = meet.prejoin()
        if why == "not_signed_in":
            return meet.done("not_signed_in", "VECTOR's Workspace seat is not signed in on the desk. An owner signs it in once: open the desk's view, "
                                              "Take the wheel, and sign in to Google in the desk's Chrome.")
        if why:
            return meet.done(why, {"denied": "Meet refused VECTOR's request to join. Invite its seat to the event, then start it again.",
                                   "page_changed": "Meet's page is not as VECTOR knows it (its join buttons were not found); it stops here rather than guess."}[why])
        why = meet.wait_in()
        if why:
            return meet.done(why, {"denied": "Someone in the call declined VECTOR's request to join.",
                                   "not_admitted": "Nobody let VECTOR in within ten minutes; it stopped asking.",
                                   "page_changed": "Meet's page changed while VECTOR waited; it stops here rather than guess."}[why])
        meet.set_state("in_call", "VECTOR is in the call, microphone off.")
        if meet.captions():
            meet.set_state("in_call", "VECTOR is in the call; captions on.")
        page.evaluate(OBSERVER)
        missing_since = None
        while True:
            for raw in events[:]:
                events.remove(raw)
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                if item.get("kind") == "caption":
                    emit(event="caption", speaker=item.get("who", "")[:80], text=item.get("text", "")[:1000])
                elif item.get("kind") == "chat":
                    emit(event="chat", sender=item.get("who", "")[:80], text=item.get("text", "")[:2000])
                elif item.get("kind") == "participants":
                    try:
                        names = json.loads(item.get("text") or "[]")
                    except ValueError:
                        names = []
                    emit(event="participants", names=[str(n)[:80] for n in names if isinstance(n, str)][:100], readable=item.get("who") == "readable")
            with lock:
                pending, commands[:] = commands[:], []
            for command in pending:
                if command.get("leave"):
                    meet.click(LEAVE)
                    return meet.done("left", "VECTOR left the call.")
                if "present" in command:
                    ok = meet.present(bool(command["present"]))
                    meet.set_state("in_call", ("Presenting the desk's screen." if command["present"] else "Stopped presenting.") if ok
                                   else "Meet did not let VECTOR present (its Present button was not found, or the screen was not picked).")
                if "chat" in command:
                    if not meet.chat(str(command["chat"])):
                        meet.set_state("in_call", "VECTOR could not write in the Meet chat (its box was not found).")
                if "mute" in command:
                    meet.mute(bool(command["mute"]))
                if command.get("captions"):
                    meet.captions()
            if meet.text_seen(REMOVED):
                return meet.done("removed", "Someone removed VECTOR from the call. It does not join again by itself.")
            if meet.text_seen(ENDED):
                return meet.done("ended", "The call has ended.")
            if meet.visible(IN_CALL):
                missing_since = None
            elif missing_since is None:
                missing_since = time.time()
            elif time.time() - missing_since > CHANGED_SECONDS:
                return meet.done("page_changed", "Meet's call controls are gone and no end was shown; VECTOR stops here rather than guess.")
            time.sleep(0.5)


def main(argv=None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1 or not re.fullmatch(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}(\?[^\s]*)?|http://127\.0\.0\.1:[0-9]+/[^\s]*", args[0]):
        print("usage: meet.py https://meet.google.com/abc-defg-hij", file=sys.stderr)
        return 2
    return run(args[0])


if __name__ == "__main__":
    sys.exit(main())
