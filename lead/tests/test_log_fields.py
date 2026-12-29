"""The lead's own log holds fixed words, counts, ids and error classes,
never free text (docs/lab-reads.md, "The lead's log, measured"): no error's
message, no caller's address, no mail thread, no file path. So a stopped
ticket's reader may one day read it.

The test reads every log call in lead/ (`.say(...)`, vectorrounds'
`log_line(...)` and the start's `print(json.dumps({...}))`) and fails on a
field that is not listed below, or a value built from free text: `str()`,
`repr()`, a slice, `one_line`, `redact`, an f-string, `%` or `.format`. A
string that must reach the log goes through `lead.log_word` (or `Log.word`, the same), which lets a
closed-shape word through and turns anything else into `other`.

    python3 -m unittest discover -s lead/tests -p test_log_fields.py -v
"""

import ast
import contextlib
import glob
import io
import json
import os
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import facting  # noqa: E402
import lead  # noqa: E402
import test_lead  # noqa: E402
import test_mailing  # noqa: E402
from test_lead import INTAKE_TOKEN  # noqa: E402

LEAD_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Every field a line of the lead's log may carry, and what it holds. A new
# field is a change to this list, reviewed as one.
WORD, COUNT, ID, FLAG, TIME, CLASS, PLACE, FIXED = "word", "count", "id", "flag", "time", "class", "place", "fixed"
FIELDS = {
    "event": WORD, "result": WORD, "reason": WORD, "why": WORD, "decision": WORD, "outcome": WORD, "kind": WORD, "how": WORD,
    "by": WORD, "op": WORD, "step": WORD, "move": WORD, "verdict": WORD, "category": WORD, "action": WORD, "rule": WORD,
    "who": WORD, "who_kind": WORD, "reading": WORD, "purpose": WORD, "target": WORD, "frontier": WORD, "local": WORD,
    "files": WORD, "then": WORD, "where": WORD, "route": WORD, "type": WORD, "space": WORD, "agreement": WORD, "ended": WORD,
    "status": COUNT, "count": COUNT, "events": COUNT, "dropped": COUNT, "lines": COUNT, "refs": COUNT, "parts": COUNT,
    "tries": COUNT, "passes": COUNT, "rounds": COUNT, "lasts": COUNT, "seconds": COUNT, "typical": COUNT, "slowest": COUNT,
    "left": COUNT, "read": COUNT, "done": COUNT, "failed": COUNT, "queued": COUNT, "at_once": COUNT, "unchanged": COUNT,
    "asked": COUNT, "changed": COUNT, "errors": COUNT, "mailboxes": COUNT, "drafted": COUNT, "sent": COUNT, "seen": COUNT,
    "acted": COUNT, "would": COUNT, "decisions": COUNT, "corrections": COUNT, "filters": COUNT, "unfiltered": COUNT,
    "filed": COUNT, "refused": COUNT, "port": COUNT, "version": ID, "tenant_seq": COUNT, "files_asked": COUNT,
    "files_read": COUNT, "comments": COUNT, "ticket": WORD, "source": WORD,
    "key": ID, "id": ID, "ref": ID, "request_id": ID, "intake_id": ID, "intake": ID, "handoff": ID, "card": ID, "pr": ID,
    "session": ID, "settled": ID, "choice": ID, "short_id": ID, "into": ID, "start_request": ID, "line": ID, "ask": ID,
    "business": ID, "models": ID, "companies": ID,
    "again": TIME, "time": TIME,
    "answers": FLAG, "sessions": FLAG, "dry_run": FLAG, "stored": FLAG, "reserved": FLAG,
    "local_empty": WORD, "second_empty": WORD, "frontier_empty": WORD,
    # What an answer's form lacked and what came of saying so (unsticking.py wrong_with, _mended), and how long a cut reason was.
    "local_form": WORD, "second_form": WORD, "frontier_form": WORD, "local_again": WORD, "second_again": WORD, "frontier_again": WORD,
    "chars": COUNT, "kept": COUNT, "cause": WORD, "service": WORD, "records": COUNT, "appended": COUNT,
    "duplicate": COUNT, "unknown": COUNT, "model_model": WORD, "model_cited": COUNT, "model_choice": WORD, "model_kept": COUNT,
    "model": ID, "against": ID, "planted": WORD, "second": WORD, "differs": WORD, "dollars": COUNT, "left_today": COUNT,
    "held": COUNT, "compared": COUNT, "same": COUNT, "of": COUNT, "late": COUNT,
    "eligible": COUNT, "started": COUNT, "open": COUNT,   # the builder pass's report (building.py); its `held` is counts by reason word
    "facts": WORD,                  # the fact names one lead asked another for, picked only from factasking.FACTS
    "laid": ID, "first": WORD,      # the decisions laid beside a ticket (their ids), and where a reading saw it go against one
    # One of the code's own sentences (unsticking.py HELD_ONE, HELD_SPLIT), never text from outside: test_fixed_sentences_are_the_codes_own.
    "says": FIXED,
}

# Free text never reaches a line: these make text of anything.
FREE_TEXT_CALLS = {"str", "repr", "format", "one_line", "redact", "ascii"}
FREE_TEXT_METHODS = {"format", "join", "strip", "replace", "removeprefix", "lower", "upper", "splitlines", "decode"}

# A `**` spread is read by the test only through this list: each one, as written,
# and the fields it may add. A new one is a change to this list.
SPREADS = {
    ("answering.py", "seen"): {"ticket", "files_asked", "files_read", "files", "comments", "records", "source",
                               "model_model", "model_cited", "model_choice", "model_kept"},   # the reading's diag, in words and counts
    ("asking.py", "marked"): {"settled"},
    # The builder pass's report (building.py Building.report): counts, and `held` as counts by a shape-checked reason word.
    ("building.py", "self.report"): {"eligible", "held", "started", "open"},
    # The decision chosen (an offered id) and each reading's word for it (deciding.py read_answer: text, title; or none, no).
    ("deciding.py", "more"): {"decision", "first", "second"},
    # Receipts by the store's own status word (sessions/sessions.py: appended, duplicate, refused), each a count.
    ("lead.py", "counts"): {"appended", "duplicate", "refused", "unknown"},
    ("lead.py", "fields"): set(),          # storewake's own say(), forwarded: its calls are read here too
    ("triaging.py", "{'again': True} if again else {}"): {"again"},
    ("unsticking.py", "self._said_fields()"): {"local_empty", "second_empty", "frontier_empty", "local_form", "second_form", "frontier_form",
                                               "local_again", "second_again", "frontier_again"},
    ("unsticking.py", "moves"): {"local", "second", "frontier"},     # each reading's move, a word (unsticking.py MOVES)
    ("vectorrounds.py", "fields"): set(),  # log_line's own print: its calls are read here too
}

# The f-strings that stay, each a fixed word with a number or an event name in it.
FORMATTED = {
    ("factasking.py", "result", "f'error_{type(error).__name__}'"),   # the error's class, never its message
    ("factasking.py", "result", "f'refused_{status}'"),
    ("passtime.py", "event", "f'{self.event}_pass'"),
    ("stewarding.py", "result", "f'refused_{status}'"),
}


def log_calls():
    """(file, line, call node, its fields as (name, value node)) for every log call in lead/."""
    for path in sorted(glob.glob(os.path.join(LEAD_DIR, "*.py"))):
        name = os.path.basename(path)
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == "say") or (isinstance(func, ast.Name) and func.id == "log_line"):
                yield name, node.lineno, node, [(k.arg, k.value) for k in node.keywords]
            elif isinstance(func, ast.Name) and func.id == "print" and node.args:
                inner = node.args[0]
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.func.attr == "dumps" \
                        and inner.args and isinstance(inner.args[0], ast.Dict):
                    pairs = [(k.value if isinstance(k, ast.Constant) else None, v) for k, v in zip(inner.args[0].keys, inner.args[0].values)]
                    yield name, node.lineno, node, pairs
                else:
                    yield name, node.lineno, node, [(None, inner)]


# Calls whose answer is a number, a flag or a class, whatever they are given.
NOT_TEXT_CALLS = {"len", "sum", "bool", "int", "round", "isinstance", "type", "max", "min", "log_word", "word", "pause_word"}


def free_text(name: str, field: str, value: ast.AST) -> str:
    """What in the value makes free text of it, or ''."""
    def look(node: ast.AST) -> str:
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if isinstance(func, ast.Name) and called in NOT_TEXT_CALLS:
                return ""
            if isinstance(func, ast.Name) and called in FREE_TEXT_CALLS:
                return f"{called}()"
            if isinstance(func, ast.Attribute) and called in FREE_TEXT_METHODS | {"one_line", "redact"}:
                return f".{called}()"
            if isinstance(func, ast.Subscript):
                return "a helper's call"
        if isinstance(node, (ast.Compare, ast.UnaryOp)) and not isinstance(getattr(node, "op", None), (ast.USub, ast.UAdd)):
            return ""                       # a flag
        if isinstance(node, ast.IfExp):
            return look(node.body) or look(node.orelse)
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            return "a slice"
        if isinstance(node, ast.JoinedStr):
            return "" if (name, field, ast.unparse(node)) in FORMATTED else "an f-string"
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return "%"
        for child in ast.iter_child_nodes(node):
            found = look(child)
            if found:
                return found
        return ""
    return look(value)


NAMING_FIELDS = ("remote", "path", "thread", "message", "text", "title", "subject", "body", "error")


def caller_or_path(calls) -> list:
    """`file:line` of each log call with a field that names a caller, a path, a thread or a text,
    or a value that reads the caller's address or a thread id."""
    found = []
    for name, line, _call, fields in calls:
        for field, value in fields:
            reads = {n.attr for n in ast.walk(value) if isinstance(n, ast.Attribute)} \
                | {n.value for n in ast.walk(value) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            if field in NAMING_FIELDS or reads & {"client_address", "thread_id"}:
                found.append(f"{name}:{line}: {field}")
    return found


def fixed_not_own(trees: dict | None = None) -> list:
    """`file:line: field` of each FIXED field whose value is not a name set, in its function, only from the
    module's string constants (an `x if c else y` of them counts too)."""
    if trees is None:
        trees = {}
        for path in sorted(glob.glob(os.path.join(LEAD_DIR, "*.py"))):
            with open(path, encoding="utf-8") as handle:
                trees[os.path.basename(path)] = ast.parse(handle.read(), path)
    wrong = []
    for name, tree in trees.items():
        constants = {t.id for node in tree.body if isinstance(node, ast.Assign) for t in node.targets
                     if isinstance(t, ast.Name) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)}

        def own(node) -> bool:
            if isinstance(node, ast.IfExp):
                return own(node.body) and own(node.orelse)
            return isinstance(node, ast.Name) and node.id in constants

        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            sets: dict = {}
            for node in ast.walk(function):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            sets.setdefault(target.id, []).append(node.value)
                        elif isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple) and len(target.elts) == len(node.value.elts):
                            for t, v in zip(target.elts, node.value.elts):
                                if isinstance(t, ast.Name):
                                    sets.setdefault(t.id, []).append(v)
            for call in ast.walk(function):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "say"):
                    continue
                for keyword in call.keywords:
                    if FIELDS.get(keyword.arg) != FIXED:
                        continue
                    value = keyword.value
                    ok = own(value) or (isinstance(value, ast.Name) and value.id in sets and all(own(v) for v in sets[value.id]))
                    if not ok:
                        wrong.append(f"{name}:{call.lineno}: {keyword.arg}")
    return wrong


class EveryLogCall(unittest.TestCase):
    def test_there_are_log_calls_to_read(self):
        found = list(log_calls())
        self.assertGreater(len(found), 140, "the scan must find the lead's ~150 log calls")
        self.assertTrue(any(n == "vectorrounds.py" for n, *_ in found))
        self.assertTrue(any(n == "lead.py" and isinstance(c.func, ast.Name) and c.func.id == "print" for n, _, c, _ in found))

    def test_every_field_is_listed_and_no_value_is_free_text(self):
        wrong = []
        for name, line, _call, fields in log_calls():
            for field, value in fields:
                if field is None:
                    spread = (name, ast.unparse(value))
                    if spread not in SPREADS:
                        wrong.append(f"{name}:{line}: an unlisted `**{spread[1]}` or a field that is not a word")
                    elif SPREADS[spread] - set(FIELDS):
                        wrong.append(f"{name}:{line}: `**{spread[1]}` adds unlisted fields {sorted(SPREADS[spread] - set(FIELDS))}")
                    continue
                if field not in FIELDS:
                    wrong.append(f"{name}:{line}: unlisted field {field!r}")
                    continue
                why = free_text(name, field, value)
                if why:
                    wrong.append(f"{name}:{line}: {field}= is free text ({why}): {ast.unparse(value)}")
        self.assertEqual(wrong, [])

    def test_no_line_names_a_caller_or_a_path(self):
        """Read from the code itself: no log call has such a field, and no value reads the caller's address or a thread id."""
        found = caller_or_path(log_calls())
        self.assertEqual(found, [])
        planted = [("lead.py", 1, None, [(k.arg, k.value) for k in ast.parse(source).body[0].value.keywords])
                   for source in ("log.say(event='intake', result='refused', remote=self.client_address[0])",
                                  "log.say(event='log', result='full', path=self.path)",
                                  "log.say(event='mail_work', result='ok', n=item.get('thread_id'))",
                                  "log.say(event='x', who=self.client_address[0])")]
        self.assertEqual(len(caller_or_path(planted)), 4, "the scan must catch what this ticket took out")

    def test_fixed_sentences_are_the_codes_own(self):
        """A FIXED field is a name the function sets only from the module's own string constants."""
        self.assertEqual(fixed_not_own(), [])
        planted = ast.parse("A = 'x'\ndef f(log, error):\n    says = A if error else str(error)\n    log.say(event='e', says=says)\n")
        self.assertEqual(len(fixed_not_own({"planted.py": planted})), 1, "the scan must catch a sentence built from outside")

    def test_the_unstick_spread_adds_only_its_listed_fields(self):
        """`_said_fields()` is run, not read: every name it can add is on its SPREADS entry."""
        import types
        import unsticking
        said = types.SimpleNamespace(local="timeout", second="refused", frontier="no_snapshot")
        added = set(unsticking.Unsticking._said_fields(types.SimpleNamespace(_said=said)))
        self.assertEqual(added - SPREADS[("unsticking.py", "self._said_fields()")], set())
        self.assertEqual(len(added), 3)

    def test_mail_lines_carry_counts_only(self):
        for name, line, _call, fields in log_calls():
            event = next((v.value for f, v in fields if f == "event" and isinstance(v, ast.Constant)), "")
            if not str(event).startswith("mail_"):
                continue
            for field, value in fields:
                if field in ("event", "result", "reason", "dry_run"):
                    continue
                self.assertEqual(FIELDS.get(field), COUNT, f"{name}:{line}: a mail line's {field}= is not a count")

    def test_the_scan_catches_free_text(self):
        """The scan itself: what this ticket took out would fail it again."""
        for source, field in (("log.say(event='x', reason=str(error)[:200])", "reason"), ("log.say(event='x', reason=f'{error}')", "reason"),
                              ("log.say(event='x', reason=one_line(text, 40))", "reason"), ("log.say(event='x', reason='%s' % text)", "reason")):
            call = ast.parse(source).body[0].value
            value = next(k.value for k in call.keywords if k.arg == field)
            self.assertTrue(free_text("lead.py", field, value), source)
        self.assertEqual(free_text("lead.py", "reason", ast.parse("type(error).__name__").body[0].value), "")
        self.assertEqual(free_text("lead.py", "reason", ast.parse("log_word(taken)").body[0].value), "")


class LogWord(unittest.TestCase):
    def test_a_closed_shape_word_passes_and_anything_else_is_other(self):
        self.assertEqual(lead.log_word("queue_full"), "queue_full")
        self.assertEqual(lead.log_word("answered_502"), "answered_502")
        self.assertEqual(lead.log_word(502), "502")
        for text in ("the store said no to ann@acme.example", "x" * 41, "", None, "a\nb", "Bearer abc def"):
            self.assertEqual(lead.log_word(text), "other", repr(text))


class PauseWord(unittest.TestCase):
    def test_every_pause_is_a_fixed_word(self):
        self.assertEqual(facting.pause_word("only from 23:00 to 07:00 Pacific"), "hours")
        self.assertEqual(facting.pause_word(facting.busy(())), "no_load_check")
        self.assertEqual(facting.pause_word(facting.busy(("http://load.example", ""), lambda request, seconds: (_ for _ in ()).throw(OSError()))),
                         "load_unanswered")
        self.assertEqual(facting.pause_word("3 requests wait at the lab's model"), "queue")
        self.assertEqual(facting.pause_word("its first token takes 9.0 s"), "slow")
        self.assertEqual(facting.pause_word("anything else at all"), "other")


class Uncaught(test_lead.HttpCase):
    """An error nobody caught in a request: one line, its class and our place, no message, no address."""

    def test_an_uncaught_error_in_a_request_writes_one_line_without_message_or_address(self):
        marker = "the-secret-message-of-the-error"

        def boom(_data):
            raise RuntimeError(marker)

        body = json.dumps(self.intake()).encode()
        head = (f"POST /v1/intake HTTP/1.1\r\nHost: lead\r\nAuthorization: Bearer {INTAKE_TOKEN}\r\n"
                f"Content-Length: {len(body)}\r\n\r\n").encode()
        stderr = io.StringIO()
        with patch.object(self.lead, "intake", boom), contextlib.redirect_stderr(stderr):
            with socket.create_connection(("127.0.0.1", self.port), timeout=15) as sock:
                sock.sendall(head + body)
                while sock.recv(65536):
                    pass
            for _ in range(200):
                if any(json.loads(line).get("event") == "error" for line in self.lines):
                    break
                self.stop.wait(0.01)
        errors = [json.loads(line) for line in self.lines if json.loads(line).get("event") == "error"]
        self.assertEqual(len(errors), 1, self.lines)
        (error,) = errors
        self.assertEqual(sorted(error), ["event", "reason", "time", "where"])
        self.assertEqual(error["reason"], "RuntimeError")
        self.assertRegex(error["where"], r"^lead\.py:[0-9]+$", "the place in our code, not the test's")
        everything = "\n".join(self.lines) + stderr.getvalue()
        self.assertNotIn(marker, everything)
        self.assertNotIn("127.0.0.1", everything)
        self.assertNotIn("Traceback", stderr.getvalue())


class MailWorkLines(test_mailing.MailToWork):
    """A marked thread filed as a ticket: the log counts it and never names the thread."""

    def test_a_filed_mail_is_counted_and_its_thread_is_not_named(self):
        self.marking = True
        self.assertEqual(self.keeper(dry_run=False).work_pass(), 1)
        said = [json.loads(line) for line in self.lines if json.loads(line).get("event", "").startswith("mail_")]
        self.assertIn({"event": "mail_work", "result": "ok", "filed": 1, "refused": 0}, [{k: v for k, v in s.items() if k != "time"} for s in said])
        self.assertNotIn(test_mailing.MARKED, "\n".join(self.lines))

    def test_a_refused_mail_is_a_word(self):
        self.marking = True
        keeper = self.keeper(dry_run=False)
        with patch.object(keeper.lead.broker, "leave", lambda _request: "answered_502"):
            self.assertEqual(keeper.work_pass(), 0)
        said = [json.loads(line) for line in self.lines if json.loads(line).get("event") == "mail_work"]
        self.assertIn("answered_502", [s.get("reason") for s in said])
        self.assertNotIn(test_mailing.MARKED, "\n".join(self.lines))


def load_tests(loader, _tests, _pattern):
    """Only this file's own tests: the imported cases run in their own files."""
    suite = unittest.TestSuite()
    for case in (EveryLogCall, LogWord, PauseWord, Uncaught, MailWorkLines):
        names = [n for n in loader.getTestCaseNames(case) if n in vars(case)]
        suite.addTests(case(n) for n in names)
    return suite


if __name__ == "__main__":
    unittest.main()
