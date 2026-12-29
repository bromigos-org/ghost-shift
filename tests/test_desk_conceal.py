"""Someone outside the company joins a call where VECTOR's desk presents its
screen: the desk stops presenting at once, hides every page on
its screen now (not at the next refresh), and presents again only once the
browser shows each page tab hidden. A slow tab delays it; a tab that never
shows it hidden, or tabs that cannot be read, keep the screen off. Pulling
pages up by search keeps the tabs already open, and hiding never closes one.

The store is the stand-in of tests/test_desk_pull_up.py, which refuses what
the broker's page routes refuse. The call's process is a stand-in for
desk/meet.py's stdin: one JSON object a line, `present` read as a bool
(desk/meet.py, the command loop: `if "present" in command`). The browser's
tabs are a stand-in for desk/devtools.py `Hub.tabs` (id, type, url, title of
each page) whose page tabs do what deskview/static/pages.js does on reading
their live file (deskview/static/pages.js, the `live.hidden` branch): a
hidden answer sets the address's `#hidden-<round>` and the title "Hidden".
Showing that in a real headless Chromium in CI is the other part of
ticket 3484.

    python3 -m unittest discover -s tests -p test_desk_conceal.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_desk_pull_up as pull_up  # noqa: E402
from test_desk_pull_up import Store, deskd  # noqa: E402
from agentlib import desk as desklib  # noqa: E402

SHELL = f"http://127.0.0.1:{deskd.BOARD_PORT}/made/"


class Browser:
    """The desk's Chrome as `browser_tabs` lists it. A page tab reads its live
    file each time the tabs are listed (pages.js reads it every 2 s), after
    `slow[name]` more listings for a slow one; `None` there never reads."""

    def __init__(self, shown: str):
        self.shown, self.tabs_open, self.slow, self.fail = shown, [], {}, False
        self.closed: list = []
        self.listings = 0   # how often the desk read the tabs
        self.opened = 0
        self.extra: list = []   # entries listed beside the tabs (a malformed listing)

    def close(self, tab: str) -> None:
        """browser_close_tab: Chrome's Target.closeTarget removes the page from the
        targets it lists (desk/devtools.py Hub.tabs reads Target.getTargets); an
        id it does not list is refused."""
        found = [t for t in self.tabs_open if t["id"] == str(tab)]
        if not found:
            raise OSError("No target with given id found")
        self.tabs_open.remove(found[0])
        self.closed.append(str(tab))

    def open(self, url: str) -> dict:
        if not url.startswith(SHELL):
            return {"ok": False, "error": "the browser did not open it (ValueError)"}
        self.opened += 1   # Chrome's target ids are never reused
        tab = {"id": f"T{self.opened}", "type": "page", "url": url, "title": "Page"}
        self.tabs_open.append(tab)
        self.read(tab)
        return {"ok": True, "tab": tab["id"]}

    def read(self, tab: dict) -> None:
        name = tab["url"].split("#", 1)[0][len(SHELL):-len(".html")]
        if name in self.slow:
            if self.slow[name] is None or self.slow[name] > 0:
                self.slow[name] = None if self.slow[name] is None else self.slow[name] - 1
                return
        with open(os.path.join(self.shown, "made", name + ".live.json"), encoding="utf-8") as handle:
            live = json.load(handle)
        base = tab["url"].split("#", 1)[0]
        if live.get("hidden"):
            # pages.js: `#hidden-<round>` for the round the answer carries.
            mark = f"#hidden-{live['round']}" if isinstance(live.get("round"), int) else "#hidden"
            tab["url"], tab["title"] = base + mark, "Hidden"
        else:
            tab["url"], tab["title"] = base, live["page"]["title"]

    def tabs(self) -> list:
        self.listings += 1
        if self.fail:
            raise OSError("the desk's browser is not running")
        for tab in self.tabs_open:
            self.read(tab)
        return [dict(t) for t in self.tabs_open] + list(self.extra)


def pages_written_hidden(shown: str) -> bool:
    """Whether every page's live file the desk wrote (what each page tab on
    the shared screen reads) holds the hidden answer: read from the desk's own
    files, not from the browser stand-in."""
    made = os.path.join(shown, "made")
    files = [f for f in os.listdir(made) if f.endswith(".live.json")] if os.path.isdir(made) else []
    hidden = []
    for name in files:
        with open(os.path.join(made, name), encoding="utf-8") as handle:
            live = json.load(handle)
        hidden.append(set(live) == {"hidden", "round"} and isinstance(live["hidden"], str) and live["hidden"].startswith("Hidden"))
    return bool(files) and all(hidden)


class Proc:
    """desk/meet.py as deskd talks to it: a JSON object a line on stdin. Each
    `present` is kept with whether every page the desk wrote was hidden then
    (its own files), whether someone outside was in the call, and how often
    the desk had read the browser's tabs by then."""

    def __init__(self, browser: Browser, board):
        self.browser, self.board, self.presents, self.listings = browser, board, [], []
        self.returncode = None
        self.broken = False              # its stdin refuses writes (BrokenPipeError), as a closed pipe does
        self.hold_present = None         # an Event a `present: true` write waits on (a write in flight)
        self.writing = threading.Event()  # set once such a write has started
        proc = self

        class Stdin:
            def write(self, line: str) -> None:
                if proc.broken or proc.returncode is not None:
                    raise BrokenPipeError(32, "Broken pipe")
                command = json.loads(line)
                if not isinstance(command, dict) or not line.endswith("\n"):
                    raise BrokenPipeError("meet.py reads one JSON object a line")
                if command.get("present") and proc.hold_present is not None:
                    proc.writing.set()
                    proc.hold_present.wait(5)
                if "present" in command:
                    proc.presents.append((bool(command["present"]), pages_written_hidden(proc.browser.shown), proc.board.outsider_present()))
                    proc.listings.append(proc.browser.listings)

            def flush(self) -> None:
                pass
        self.stdin = Stdin()

    def poll(self):
        return self.returncode

    # As subprocess.Popen: terminate() sends SIGTERM, kill() SIGKILL; wait(timeout) answers the exit code once
    # the process has exited, and raises TimeoutExpired while it has not. `ignores_term`: a process that does not
    # exit on SIGTERM; `unkillable`: one that exits on neither (stuck in the kernel).
    ignores_term = unkillable = False
    signals: list

    def terminate(self) -> None:
        self.signals = getattr(self, "signals", []) + ["TERM"]
        if not (self.ignores_term or self.unkillable):
            self.returncode = -15

    def kill(self) -> None:
        self.signals = getattr(self, "signals", []) + ["KILL"]
        if not self.unkillable:
            self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("meet.py", timeout)
        return self.returncode


class Concealment(unittest.TestCase):
    setUpClass = pull_up.PullUp.__dict__["setUpClass"]
    tearDownClass = pull_up.PullUp.__dict__["tearDownClass"]

    def setUp(self):
        pull_up.PullUp.setUp(self)
        self.browser = Browser(self.board.shown)
        self.now = [1000.0]
        self.meet = deskd.InCall(desklib.Settings(enabled=True, people={"sub-nick": "Nick"}), self.board)
        self.meet._turn = lambda *a, **k: None
        self.meet.proc = Proc(self.browser, self.board)
        self.desk.meet = self.meet
        self.release = threading.Event()   # the confirmation starts once this is set (a barrier for the pending state)
        self.release.set()

        def conceal():
            self.assertTrue(self.release.wait(5))
            return self.desk.concealed(tabs=self.browser.tabs, clock=lambda: self.now[0], wait=self.wait)
        self.meet.conceal = conceal
        patcher = mock.patch.object(deskd, "show_url", side_effect=self.browser.open)
        patcher.start()
        self.addCleanup(patcher.stop)
        closer = mock.patch.object(deskd, "browser_close_tab", side_effect=self.browser.close)
        closer.start()
        self.addCleanup(closer.stop)
        self.meet.participants(["Nick"])

    def wait(self, seconds: float) -> None:
        self.now[0] += seconds

    def confirmed(self) -> None:
        """Wait for the desk's confirmation thread to end."""
        for thread in threading.enumerate():
            if thread.name == "conceal":
                thread.join(10)
                self.assertFalse(thread.is_alive(), "the confirmation ends")

    def live(self, name: str) -> dict:
        with open(os.path.join(self.board.shown, "made", name + ".live.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def presenting_with_two_pages(self) -> None:
        for q in ("release plan", "hiring"):
            self.assertTrue(self.desk.handle("open_page", {"q": q})["ok"])
        self.assertTrue(self.desk.handle("present", {"on": True})["ok"])
        self.assertEqual(self.meet.proc.presents, [(True, False, False)])

    def test_a_guest_joining_stops_presenting_at_once_and_it_comes_back_once_every_tab_shows_hidden(self):
        self.presenting_with_two_pages()
        read_before = self.browser.listings
        self.release.clear()   # the confirmation waits: the state while it is pending
        self.meet.participants(["Nick", "A guest"])
        self.assertEqual(self.meet.proc.presents[1:], [(False, False, True)], "the call stops seeing the screen before anything else")
        self.assertEqual(self.meet.proc.listings[1], read_before, "stopped before the desk looked at any tab")
        self.assertFalse(self.meet.sharing)
        self.assertTrue(self.meet.suspended)
        self.assertFalse(self.desk.handle("present", {"on": True})["ok"], "nothing turns it on while it is pending")
        self.assertEqual(self.meet.proc.presents[1:], [(False, False, True)])
        self.release.set()
        self.confirmed()
        for name in ("release-plan", "hiring-notes"):
            self.assertEqual(self.live(name), {"hidden": "Hidden while someone not on the company's list (A guest) is on the call.", "round": 1})
        self.assertEqual(self.meet.proc.presents[2:], [(True, True, True)], "presenting again only once the desk wrote every page hidden")
        self.assertGreater(self.meet.proc.listings[2], read_before, "and only after it read the browser's tabs")
        self.assertTrue(self.meet.sharing)
        self.assertEqual(self.meet.suspended, "")

    def test_a_slow_tab_holds_the_screen_off_until_it_shows_hidden(self):
        self.presenting_with_two_pages()
        self.browser.slow["hiring-notes"] = 4   # four reads of its tabs before that tab reads its file again
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual([p for p in self.meet.proc.presents[1:]], [(False, False, True), (True, True, True)])
        self.assertEqual(self.now[0], 1000.0 + 4 * deskd.CONCEAL_POLL_SECONDS, "it waited four reads for the slow tab")

    def test_a_tab_that_never_shows_hidden_keeps_the_screen_off_and_nothing_turns_it_on(self):
        self.presenting_with_two_pages()
        self.browser.slow["hiring-notes"] = None
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual(self.meet.proc.presents[1:], [(False, False, True)], "never presented again")
        self.assertIn("could not be confirmed hidden", self.meet.suspended)
        self.assertIn("did not show the page hidden in time", self.meet.suspended)
        self.assertGreaterEqual(self.now[0], 1000.0 + deskd.CONCEAL_CONFIRM_SECONDS)
        # The confirmation runs in a thread of its own, so its word may come before or after the board's
        # "someone outside the company" line: look for it among everything said, not only the last.
        self.assertTrue(any("stays off" in s["text"] for s in self.board.says), [s["text"] for s in self.board.says])
        # The brain asking, or a wheel handed back, does not turn it on.
        answer = self.desk.handle("present", {"on": True})
        self.assertFalse(answer["ok"])
        self.assertIn("not presenting now", answer["error"])
        hold = deskd.Hold(self.board, self.meet)
        hold.take("Nick")
        hold.done("done")
        self.assertEqual([p for p in self.meet.proc.presents[1:] if p[0]], [], "still off")
        self.assertFalse(self.meet.sharing)
        # Once the guest has left, it presents again.
        self.meet.participants(["Nick"])
        self.assertEqual(self.meet.proc.presents[-1], (True, True, False), "presenting, with the pages still hidden until the next refresh")
        self.assertTrue(self.meet.sharing)

    def test_the_screen_stays_off_when_the_confirmation_speaks_before_the_board_does(self):
        # The order the merge queue once met on a busy machine: the confirmation's "stays off" is said
        # before the board's line that someone outside joined. The screen stays off either way.
        self.presenting_with_two_pages()
        self.browser.slow["hiring-notes"] = None
        real_say = self.board.say

        def say(text, who=""):
            if text.startswith("Someone outside the company is in the call"):
                self.confirmed()   # the confirmation has ended, and said its word, before this line
            return real_say(text, who)
        self.board.say = say
        self.meet.participants(["Nick", "A guest"])
        said = [s["text"] for s in self.board.says]
        self.assertTrue(said[-1].startswith("Someone outside the company is in the call"), said)
        self.assertTrue(any("stays off" in t for t in said[:-1]), said)
        self.assertEqual(self.meet.proc.presents[1:], [(False, False, True)], "never presented again")
        self.assertIn("could not be confirmed hidden", self.meet.suspended)

    def test_tabs_that_cannot_be_read_keep_the_screen_off(self):
        self.presenting_with_two_pages()
        self.browser.fail = True
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual(self.meet.proc.presents[1:], [(False, False, True)])
        self.assertIn("browser tabs could not be read (OSError)", self.meet.suspended)

    def test_a_list_that_cannot_be_read_suspends_it_too(self):
        self.presenting_with_two_pages()
        self.meet.participants([], readable=False)
        self.assertEqual(self.meet.proc.presents[1], (False, False, True))
        self.confirmed()
        self.assertEqual(self.live("release-plan"), {"hidden": "Hidden: who is in the call cannot be read right now.", "round": 1})

    def test_a_refresh_reading_the_store_when_the_guest_joins_writes_the_page_hidden(self):
        self.presenting_with_two_pages()
        checked, go = threading.Event(), threading.Event()
        real = self.desk.outsider_on_call

        def slow_refresh_check():
            found = real()
            if threading.current_thread().name == "refresh":
                checked.set()
                go.wait(5)   # the refresh read who is in the call, and is about to write the page
            return found
        self.desk.outsider_on_call = slow_refresh_check
        writes, real_write = [], self.desk._write_live

        def write(name, raw):
            # Every write to a page's live file, with whether someone outside was in the call as it was written.
            writes.append((name, json.loads(raw), self.board.outsider_present()))
            real_write(name, raw)
        self.desk._write_live = write
        refresh = threading.Thread(target=self.desk._dash_live, args=("release-plan", "pg_" + "b" * 26), name="refresh")
        refresh.start()
        self.assertTrue(checked.wait(5))
        joined = threading.Thread(target=self.meet.participants, args=(["Nick", "A guest"],))
        joined.start()
        joined.join(0.3)
        go.set()
        refresh.join(5)
        joined.join(5)
        self.confirmed()
        self.assertIn("hidden", self.live("release-plan"), "the refresh in flight never writes the page over the concealment")
        self.assertTrue(pages_written_hidden(self.board.shown))
        self.assertEqual([w for w in writes if w[2] and "hidden" not in w[1]], [], "no page written while someone outside was in the call")
        self.assertEqual([(n, "hidden" in live) for n, live, _ in writes][0], ("release-plan", False), "the refresh wrote before the guest was in")
        self.assertTrue(all("hidden" in live for _, live, outside in writes if outside))

    def test_pulling_up_pages_by_search_keeps_tabs_open_and_hiding_closes_none(self):
        self.presenting_with_two_pages()
        self.assertTrue(self.desk.handle("open_page", {"q": "roadmap"})["ok"])
        names = ("release-plan", "hiring-notes", "roadmap")
        opened = [(t["id"], t["url"]) for t in self.browser.tabs()]
        self.assertEqual(opened, [(f"T{i}", SHELL + n + ".html") for i, n in enumerate(names, 1)], "each pull-up in its own tab")
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        # The same three tabs, each still on its own page's shell, now showing it hidden.
        self.assertEqual([(t["id"], t["url"]) for t in self.browser.tabs()], [(i, u + "#hidden-1") for i, u in opened], "hidden, not closed")
        self.assertTrue(pages_written_hidden(self.board.shown))
        self.assertEqual(sorted(f for f in os.listdir(os.path.join(self.board.shown, "made")) if f.endswith(".html")),
                         sorted(n + ".html" for n in names), "every page's shell is still there for its tab")
        self.assertEqual(self.browser.closed, [])
        # While the guest is there, a search pulls nothing up and leaves the tabs as they are.
        self.assertFalse(self.desk.handle("open_page", {"q": "release"})["ok"])
        self.assertEqual(len(self.browser.tabs()), 3)
        # They leave: the next refresh shows the pages again, in the same tabs.
        self.meet.participants(["Nick"])
        for name, page_id in self.desk.dashes.items():
            self.desk._dash_live(name, page_id)
        self.assertEqual([(t["id"], t["url"], t["title"]) for t in self.browser.tabs()],
                         [(i, u, title) for (i, u), title in zip(opened, ["Release plan", "Hiring notes", "Roadmap"])])
        self.assertFalse(pages_written_hidden(self.board.shown))
        self.assertEqual(self.browser.closed, [])

    def test_a_present_in_flight_when_the_guest_joins_is_stopped_and_not_believed(self):
        for q in ("release plan", "hiring"):
            self.assertTrue(self.desk.handle("open_page", {"q": q})["ok"])
        self.meet.proc.hold_present = threading.Event()
        self.release.clear()
        asked = threading.Thread(target=self.desk.handle, args=("present", {"on": True}))
        asked.start()
        self.assertTrue(self.meet.proc.writing.wait(5), "the present is on its way to Meet")
        joined = threading.Thread(target=self.meet.participants, args=(["Nick", "A guest"],))
        joined.start()
        joined.join(0.3)
        self.meet.proc.hold_present.set()
        asked.join(5)
        joined.join(5)
        # The present went out first; the suspension, after it, stopped it, and nothing believes it is on.
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False])
        self.assertFalse(self.meet.sharing, "the present in flight did not turn sharing on after the suspension")
        self.release.set()
        self.confirmed()
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False, True])
        self.assertEqual(self.meet.proc.presents[-1][1:], (True, True))

    def test_a_stop_that_cannot_reach_meet_leaves_the_call(self):
        self.presenting_with_two_pages()
        self.meet.proc.broken = True
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual(self.meet.proc.returncode, -15, "the call's process was stopped: the screen cannot stay shared")
        self.assertIn("could not stop presenting", self.board.says[-1]["text"] + " ".join(s["text"] for s in self.board.says))
        self.assertFalse(self.meet.sharing)
        self.assertEqual(self.meet.proc.presents, [(True, False, False)], "no present went out after")
        self.assertEqual(self.meet.proc.signals, ["TERM"])
        self.assertIn("so it ended its call", self.meet.suspended)

    def nothing_presents_again(self):
        """After a failed stop: neither a confirmation, the brain, a hand-back nor the guest leaving turns it on."""
        self.assertFalse(self.desk.handle("present", {"on": True})["ok"])
        hold = deskd.Hold(self.board, self.meet)
        hold.take("Nick")
        hold.done("done")
        self.meet.participants(["Nick"])
        self.assertEqual([p for p in self.meet.proc.presents if p[0]], [(True, False, False)], "only the first present, ever")
        self.assertTrue(self.meet.suspended, "still held off after the guest left")

    def test_a_call_process_that_ignores_sigterm_is_killed_and_nothing_presents_again(self):
        self.presenting_with_two_pages()
        self.meet.proc.broken = True
        self.meet.proc.ignores_term = True
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual((self.meet.proc.signals, self.meet.proc.returncode), (["TERM", "KILL"], -9), "seen to exit, after SIGKILL")
        self.assertIn("so it left the call", " ".join(s["text"] for s in self.board.says))
        self.nothing_presents_again()

    def test_a_call_process_that_does_not_exit_is_reported_and_nothing_presents_again(self):
        self.presenting_with_two_pages()
        self.meet.proc.broken = True
        self.meet.proc.unkillable = True
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual((self.meet.proc.signals, self.meet.proc.returncode), (["TERM", "KILL"], None))
        said = " ".join(s["text"] for s in self.board.says)
        self.assertIn("could not end its call: stop presenting in Meet by hand", said)
        self.assertNotIn("so it left the call", said, "never says it left when it did not")
        self.assertIn("could not be ended", self.meet.suspended)
        self.nothing_presents_again()

    def test_two_tabs_of_one_page_each_must_be_listed_and_hidden(self):
        for q in ("release plan", "release plan"):
            self.assertTrue(self.desk.handle("open_page", {"q": q})["ok"])
        self.assertTrue(self.desk.handle("present", {"on": True})["ok"])
        self.assertEqual([t["url"] for t in self.browser.tabs()], [SHELL + "release-plan.html"] * 2, "two tabs of the one page")
        gone = self.browser.tabs_open.pop()   # the second is not in the browser's list; the first will show hidden
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual([t["url"] for t in self.browser.tabs()], [SHELL + "release-plan.html#hidden-1"])
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False], "not confirmed: one of its tabs was not listed")
        self.assertIn("1 page tab(s) were not in the browser's list", self.meet.suspended)
        # Listed again and hidden: confirmed, by both ids.
        self.meet.participants(["Nick"])
        self.browser.tabs_open.append(gone)
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False, True, False, True])

    def test_a_page_tab_missing_from_the_list_or_a_malformed_list_is_not_taken_as_hidden(self):
        self.presenting_with_two_pages()
        missing = self.browser.tabs_open.pop()   # the hiring notes' tab is not in the browser's list
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False])
        self.assertIn("1 page tab(s) were not in the browser's list", self.meet.suspended)
        self.meet.participants(["Nick"])
        self.browser.tabs_open.append(missing)
        self.browser.extra = ["not a tab"]
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False, True, False])
        self.assertIn("browser tabs could not be read (OSError)", self.meet.suspended)

    def test_a_mark_from_an_earlier_concealment_is_not_taken_as_this_one(self):
        self.presenting_with_two_pages()
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual([t["url"][-9:] for t in self.browser.tabs()], ["#hidden-1", "#hidden-1"])
        self.meet.participants(["Nick"])   # they leave; the tabs still carry the first round's mark
        # Another guest joins; one tab is slow and does not read its file again.
        self.browser.slow["hiring-notes"] = None
        self.meet.participants(["Nick", "Another guest"])
        self.confirmed()
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False, True, False], "off again, and not back")
        self.assertIn("did not show the page hidden in time", self.meet.suspended)
        self.assertEqual([t["url"][-9:] for t in self.browser.tabs()], ["#hidden-2", "#hidden-1"])

    def test_a_tab_whose_page_is_no_longer_kept_current_is_hidden_and_confirmed_too(self):
        self.presenting_with_two_pages()
        # The desk stopped keeping the hiring notes current; their tab is still open on the screen.
        self.desk.dashes.pop("hiring-notes")
        self.assertIn("hiring-notes", self.desk.on_screen_tabs.values())
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual(self.live("hiring-notes"), {"hidden": "Hidden while someone not on the company's list (A guest) is on the call.", "round": 1},
                         "its page is hidden as well")
        self.assertEqual([t["url"][-9:] for t in self.browser.tabs()], ["#hidden-1", "#hidden-1"])
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False, True])

    def test_a_tab_whose_page_is_no_longer_kept_current_must_show_this_rounds_mark(self):
        self.presenting_with_two_pages()
        self.desk.dashes.pop("hiring-notes")
        self.browser.slow["hiring-notes"] = None   # its tab never reads its file again: still showing the page
        self.meet.participants(["Nick", "A guest"])
        self.confirmed()
        self.assertEqual([t["title"] for t in self.browser.tabs()], ["Hidden", "Hiring notes"])
        self.assertEqual([p[0] for p in self.meet.proc.presents], [True, False], "not confirmed: that tab still shows its page")
        self.assertIn("1 page tab(s) did not show the page hidden in time", self.meet.suspended)


if __name__ == "__main__":
    unittest.main()
