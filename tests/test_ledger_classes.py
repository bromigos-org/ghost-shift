"""Which ledgers may become the store's alone (ticket 4555; docs/sessions.md,
"The store as the ledgers' record").

A ledger is edit-sensitive when any reader decides on whether a person edited
one of its lines (an edited line counts for nothing). Only GitHub says that,
so such a ledger stays GitHub's record; every other is a machine ledger
(`ledgerstore.MACHINE`), which agentlib/ledgersource.py lets move to the store.

The class is read from the code, not trusted to a list:

  * every function in scripts/ and scripts/agentlib/ that rejects an edited
    comment (compares `updated_at` with `created_at`, or calls `_edited` or
    `unedited`) is found by walking the code;
  * each must be named in READERS with the ledgers whose lines it is given,
    shared readers included (markers.ledger_entries is the Reviews ledger's,
    whoever calls it), or with none and why: a new one fails here until it is
    classified;
  * every function that calls one of those (a direct caller, which decides
    whose comments it is given) must be named in CALLERS, as passing the
    ledgers its callee reads (SAME) or others: a new caller, such as a
    machine ledger's reader that calls markers.ledger_entries, fails here
    until it is classified, and naming another ledger makes that ledger
    edit-sensitive;
  * EDIT_SENSITIVE is exactly the stored ledgers READERS and CALLERS name, so
    a ledger is a machine ledger only when no reader of its lines checks for
    an edit.

Run: python3 -m unittest tests.test_ledger_classes -v
"""

from __future__ import annotations

import ast
import glob
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

from agentlib import ledgersource, ledgerstore  # noqa: E402

# Each function that rejects an edited comment: the ledger titles whose lines it
# is given (a title the store does not keep, such as Findings, is GitHub's
# anyway), or () with why it is no ledger reader's edit check.
READERS = {
    "agentlib.approvals._ledger_lines": ("Reviews",),
    "agentlib.choices._edited": ("Choices",),
    "agentlib.choices.lines": ("Choices",),
    "agentlib.effectivescope.unedited": ("Reviews", "Unstick"),
    "agentlib.effectivescope._decisions": ("Unstick",),
    "agentlib.effectivescope.published": ("Reviews",),
    "agentlib.effectivescope.held": ("Reviews",),
    "agentlib.experiments._edited": ("Experiments",),
    "agentlib.experiments.lines": ("Experiments",),
    "agentlib.ghostmessages.request_entries": ("Messages",),
    "agentlib.ghostmessages._edited": ("Messages",),
    "agentlib.ghostmessages.lines": ("Messages",),
    "agentlib.ghosttickets._edited": ("Ghost tickets",),
    "agentlib.ghosttickets.lines": ("Ghost tickets",),
    "agentlib.grants.lines": ("Grants",),
    "agentlib.groom.draft_lines": ("Plane", "Linear"),
    "agentlib.handoffnote.entries": ("Reviews",),
    "agentlib.keeper._written": ("Keeper",),
    "agentlib.leadtickets._edited": ("Lead",),
    "agentlib.leadtickets.lines": ("Lead",),
    "agentlib.linkedholds.lines": ("Plane", "Linear"),
    "agentlib.markers.ledger_entries": ("Reviews",),
    "agentlib.pagereview.entries": ("Reviews",),
    "agentlib.reviewguard.verdict_lines": ("Reviews",),
    "agentlib.schedroute.finding_lines": ("Findings",),
    "agentlib.scopeanchor.current": ("Reviews",),
    "agentlib.scopeanchor.verify": ("Reviews",),
    "agentlib.secaccept._edited": ("Security accepted",),
    "agentlib.secaccept.lines": ("Security accepted",),
    "agentlib.seccode.lines": ("Security accepted",),
    "agentlib.sizecheck._edited": ("Split",),
    "agentlib.sizecheck.lines": ("Split",),
    "agentlib.stall.lines": ("Stalls",),
    "agentlib.trackeritems._edited": ("Tracker", "Findings"),
    "agentlib.trackeritems.lines": ("Tracker",),
    "agentlib.trackeritems.waiting_marks": ("Tracker",),
    "agentlib.ticketread.lines": ("Tracker",),
    "agentlib.trackers._edited": ("Plane", "Linear"),
    "agentlib.trackers.lines": ("Plane", "Linear"),
    "agentlib.triage.lines": ("Triage",),
    "agentlib.triage.lane_lines": ("Lanes",),
    "agentlib.unstick.lines": ("Unstick",),
    # Not a decision on an edited ledger line:
    "agentlib.incremental.observe": (),          # a target issue's own updated_at (the Plan's cache)
    "agentlib.incremental.events_floor": (),     # the same
    "agentlib.incremental.from_memory": (),      # the same
    "agentlib.forgetickets._comment": (),        # rejects none: when one opened again on the lab forge was last changed (agentlib/origins.py)
    "agentlib.forgetickets.issue_edits": (),     # a ticket's own text on the lab forge, against what the broker was told of it
    "agentlib.forgetickets._trust": (),          # the same, for `issue_trust` and `who_wrote_many`
    "agentlib.forgetickets.who_wrote_many": (),  # the same, of many tickets
    "agentlib.ledgerstore.edited": (),           # the copy's: what an edit on GitHub ended, taken back in the store
    "agentlib.ledgerread.issue_comments": (),    # which comments to read again since a time, not whether to count one
    "agentlib.otherrepo.lines": ("Reviews",),
    # The Runs ledger's lines read from GitHub: an edited one leaves who wrote a change unknown, and a person merges. The
    # store keeps a line as it was first written and nobody can edit it there, so nothing is lost when it is the record.
    "agentlib.markers.newest_edited": (),
    "agentlib.labgate.proof_for": (),            # a pull request's own comments: the merge queue App's proof, no ledger
    "agentlib.mergequeue.hand_back": (),         # a pull request's own comments: the engine's word when it sent it back, no ledger
    "doctor.ledger": (),                         # a window by time, the same
    "planner_watch.as_of": (),                   # workflow runs' times
    "planner_watch.by_then": (),                 # the same
}


# Every direct caller of a function READERS names (that is not itself one): SAME when it gives that function the
# comments of the ledgers READERS says, else the ledger titles whose comments it gives.
SAME = "same"
CALLERS = {
    "agentlib.approvals.proven": ("Reviews",),
    "agentlib.experiments.parts": SAME,
    "agentlib.ledgerread.read": SAME,                       # an edited copy of a moved ledger is no line (its revocation may still be on its way)
    "agentlib.ledgerstore.cut_line": SAME,       # what stands for a refused line on the forge: a mark for an edited one, never its text
    "session_tick.cut_refused": SAME,
    "session_tick.take_back_edited": SAME,                  # what an edit on GitHub ended, taken back in the store
    "act.kept_verdict": SAME,
    "agentlib.planner.lab_proof": SAME,          # a forge-shipped pull request's own comments (agentlib/labgate.py), no ledger
    "agentlib.reviewguard.check": SAME,          # the same, read again before Act queues it
    "review.forge_shipped": SAME,                # the same, before a fresh review of a forge-shipped pull request's own head
    "reviewer_agreement.owner_records": SAME,    # the gate's verdicts against the owner's merges (scripts/reviewer_agreement.py)
    "agentlib.mergequeue.green_back": SAME,      # the same word, when it was the green one
    "agentlib.labgate.sent_back": SAME,          # a ticket's sent-back pull request's own comments: the queue's proof and the engine's word, no ledger
    "agentlib.planner.lab_back": SAME,           # earlier forge-shipped pull requests' own comments (the engine's green word), no ledger
    "act.reconcile_unstick": SAME,
    "agentlib.planner.asks_first": SAME,
    "asks_first.decide": SAME,                   # the Tracker ledger, as the planner reads it
    "agentlib.briefdrift.report": SAME,          # the weekly read-only report: the Reviews and Unstick ledgers, as their readers read them
    "brief_drift_report.main": SAME,             # the same report's command line: the Runs, Reviews and Unstick files it is given
    "agentlib.ghostreplies._ledger": SAME,       # the weekly read-only count of messages between sessions: the Messages ledger, as its reader reads it
    "agentlib.ghostreplies.report": SAME,        # the same report: the Messages ledger's comments it is given
    "ghost_replies_report.main": SAME,           # the same report's command line: the Messages ledger file it is given
    "agentlib.corrections._smoke_week": SAME,
    "agentlib.daily._a_review_line": SAME,
    "agentlib.daily.compute": SAME,
    "agentlib.effectivescope.check_published": SAME,
    "agentlib.effectivescope.has_narrowing": SAME,
    "agentlib.effectivescope.outputs_opened": SAME,
    "agentlib.effectivescope.resolve": SAME,
    "agentlib.feed.load": SAME,
    "agentlib.ghosttickets.trusted_start": SAME,
    "agentlib.grantcheck.record": ("Grants",),
    "agentlib.grants.never_edited": SAME,
    "agentlib.grants.trusted": SAME,
    "agentlib.keeper.lines": SAME,
    "agentlib.keeper.reads": SAME,
    "agentlib.leadtickets.trusted_start": SAME,
    "agentlib.ledgerread._direct": SAME,
    "agentlib.ledgerread._once": SAME,
    "agentlib.ledgerread._store_matching": SAME,
    "agentlib.ledgerread._remembered_matching": SAME,
    "agentlib.ledgerread.comments": SAME,
    "agentlib.ledgerread.resolve_refused": SAME,
    "agentlib.planner.follow_items": SAME,
    "agentlib.planner.handle_ghost_messages": SAME,
    "agentlib.planner.handoff_posts": SAME,
    "agentlib.planner.handoffs_of": SAME,        # one ticket's hand-off notes, read once a tick from the Reviews ledger the tick read
    "agentlib.unstickplan.ended_notes": SAME,
    "agentlib.planner.keep_review_lines": SAME,  # the Reviews ledger the tick read, by load_ledgers or once more with lines brought to it
    "agentlib.planner.keep_run_lines": SAME,     # the Runs ledger, likewise
    "agentlib.planner.load_ledgers": SAME,
    "agentlib.planner.quick_handoff_family": SAME,
    "agentlib.pagereview.why_person": SAME,      # the Reviews ledger its caller read: the tick's, or Act's own just before the merge
    "agentlib.planner.run_credits": SAME,
    "agentlib.reviewguard._check_verdict": SAME,
    "agentlib.reviewguard.check_subject": SAME,
    "agentlib.scopeanchor.discover": SAME,
    "agentlib.scopereconcile.make": SAME,
    "agentlib.scopereconcile.resolve": SAME,
    "agentlib.scopereconcile.validate": SAME,
    "agentlib.sizeplan.elsewhere": SAME,
    "agentlib.sizeplan.handed_at": SAME,
    "experiment_rescore.main": SAME,             # the Experiments ledger, re-scored read only under the paired test
    "doctor.carried_on": SAME,
    "doctor.friction": SAME,
    "doctor.gated_waiting": SAME,
    "doctor.house_rules": SAME,
    "doctor.review_rules": SAME,
    "doctor.routing_evidence": SAME,
    "doctor.same_family": SAME,
    "doctor.skill_use": SAME,
    "doctor.stopped_cards": SAME,
    "doctor.yield_day": SAME,
    "planner_watch.look_at_ticket": SAME,
    "replay.measure_inputs": SAME,
    "replay.plan_inputs": SAME,
    "replay.read_cases": SAME,
    "review.claude_wait_over": SAME,
    "review.first_reader": SAME,
    "review.in_run_approval": SAME,
    "review.judged_at": SAME,
    "schedule.accepted_fingerprints": SAME,
    "schedule.chain_of": SAME,
    "schedule.code_read_before": SAME,
    "schedule.experiment_inputs": SAME,
    "schedule.filed_keys": SAME,
    "schedule.filed_titles": SAME,
    "schedule.measure_inputs": SAME,
    "schedule.prepare": SAME,
    "schedule.retro_numbers": SAME,
    "schedule.snapshot_control": SAME,
    "schedule.standards_file": SAME,
    "schedule.trace_scores": SAME,
    "schedule.unread_tickets": SAME,
    "session_tick.read_ledgers": SAME,
    "work.approval_words": SAME,
    "work.carried_approval": SAME,
    "work.decision_note_words": SAME,
    "work.closed_alike_words": SAME,
    "work.earlier_review": SAME,
    "work.finish": SAME,
    "work.gate_unseen": SAME,
    "work.keep_record": SAME,
    "work.large_stop": SAME,
    "work.verdicts_of": SAME,
    "work.look_stands": SAME,
    "work.lead_scope_of": SAME,
    "work.narrowed_words": SAME,
    "work.record_page_reading": SAME,        # the Reviews ledger the review job reads, to count what went back
    "work.repeated_words": SAME,
    "work.review_counts": SAME,
    "work.round_findings": SAME,
    "work.verdict_unkept": SAME,
    "work.round_history": SAME,
    "work.run_credit": SAME,
    "work.approval_stands": SAME,
    "work.same_head_findings": SAME,
    "work.later_findings": SAME,
    "work.pending_review": SAME,                 # an edited send-back is no line: the kept work then still awaits its review
    "work.stored_handoff": SAME,
    "work.ticket_before": SAME,
    "work.unanswered_out_of_tries": SAME,
    "work.unchanged_sendback_of": SAME,
    "work.unstuck_words": SAME,
    "work.written_again_context": SAME,
    "work.file_opened": SAME,
}


def _strings(node) -> set:
    return {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _names(node) -> set:
    return {n.id if isinstance(n, ast.Name) else n.attr for n in ast.walk(node) if isinstance(n, (ast.Name, ast.Attribute))}


def _functions():
    """(`module.function`, its node) of every function in scripts/ and scripts/agentlib/."""
    for path in sorted(glob.glob(os.path.join(SCRIPTS, "agentlib", "*.py")) + glob.glob(os.path.join(SCRIPTS, "*.py"))):
        module = os.path.relpath(path, SCRIPTS)[:-3].replace(os.sep, ".")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield module, fn


def _imports(nodes, module: str) -> dict:
    """{a name: the `agentlib.<module>[.<function>]` it stands for}, from the import statements among `nodes`
    (`import agentlib.markers as mk`, `from . import markers as mk`, `from .markers import ledger_entries as le`)."""
    out = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for name in node.names:
                if name.name.startswith("agentlib."):
                    out[name.asname or name.name] = name.name
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level and module.startswith("agentlib."):
                base = "agentlib" + (f".{base}" if base else "")
            elif base and not base.startswith("agentlib"):
                continue
            for name in node.names:
                out[name.asname or name.name] = f"{base or 'agentlib'}.{name.name}"
    return out


def _own(node) -> list:
    """The statements of a module's or a function's own scope: every node under it but those of functions (and
    classes' functions) defined inside it, which have scopes of their own."""
    out, stack = [], list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        out.append(child)
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(child))
    return out


def _scoped(tree, module: str):
    """(function node, the names its calls resolve through) of every function in a module: the module's own imports,
    then each enclosing function's, then its own (an inner import of the same name wins, as in Python)."""
    def visit(node, aliases):
        for child in _own(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                mine = dict(aliases, **_imports(_own(child), module))
                yield child, mine
                yield from visit(child, mine)

    yield from visit(tree, _imports(_own(tree), module))


def _calls(fn, module: str, aliases: dict):
    """(called `module.function`, the call node) of each call in the function, names resolved through the imports."""
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        called = node.func
        if isinstance(called, ast.Attribute) and isinstance(called.value, ast.Name):
            owner = aliases.get(called.value.id, f"agentlib.{called.value.id}")
            yield f"{owner}.{called.attr}", node
        elif (isinstance(called, ast.Attribute) and isinstance(called.value, ast.Attribute) and isinstance(called.value.value, ast.Name)
              and called.value.value.id == "agentlib"):
            yield f"agentlib.{called.value.attr}.{called.attr}", node
        elif isinstance(called, ast.Name):
            yield aliases.get(called.id, f"{module}.{called.id}"), node


# The parameter an edit check is given its comments in (every one in READERS has one of these names; the walk below
# fails on one that has none).
COMMENT_PARAMS = ("comments", "comment", "entries", "entry", "items", "item", "ledger", "ledger_lines", "lines", "found", "rows")


def _params(fn) -> list:
    return [a.arg for a in fn.args.posonlyargs + fn.args.args] + [a.arg for a in fn.args.kwonlyargs]


def callers_of(names) -> dict:
    """{`module.function`: the functions it calls of `names`}, for every function that is not itself in `names`, and
    the same for every wrapper: a function that gives an edit check (or a wrapper) the comments it was itself given (one
    of its own parameters, in the callee's comments parameter) is followed to its callers in turn, until each caller is
    one that reads the comments itself, the one that decides whose comments they are. Reading a ledger itself (given
    `gh` and `cfg`) is no wrapper."""
    funcs = {}
    for path in sorted(glob.glob(os.path.join(SCRIPTS, "agentlib", "*.py")) + glob.glob(os.path.join(SCRIPTS, "*.py"))):
        module = os.path.relpath(path, SCRIPTS)[:-3].replace(os.sep, ".")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for fn, aliases in _scoped(tree, module):
            funcs.setdefault(f"{module}.{fn.name}", (module, fn, aliases))
    # Each checked function's comments parameter: (its position, its name).
    takes = {}
    for name in names:
        if name in funcs:
            params = _params(funcs[name][1])
            found = [p for p in params if p in COMMENT_PARAMS]
            if found:
                takes[name] = (params.index(found[0]), found[0])
    out = {}
    while True:
        wrappers = {}
        for me, (module, fn, aliases) in funcs.items():
            if me in names:
                continue
            mine = set(_params(fn))
            for name, call in _calls(fn, module, aliases):
                if name not in names and name not in takes:
                    continue
                out.setdefault(me, set()).add(name)
                if name not in takes:
                    continue
                index, param = takes[name]
                given = call.args[index] if index < len(call.args) else next((k.value for k in call.keywords if k.arg == param), None)
                if isinstance(given, ast.Name) and given.id in mine and me not in takes:
                    wrappers[me] = (_params(fn).index(given.id), given.id)
        if not wrappers:
            return out
        takes.update(wrappers)


def edit_checks() -> list:
    """`module.function` of every function in scripts/ and scripts/agentlib/
    that compares an `updated_at` with a `created_at` or calls `_edited` or
    `unedited`."""
    found = []
    for module, fn in _functions():
        hit = False
        for node in ast.walk(fn):
            if isinstance(node, ast.Compare):
                strings, names = _strings(node), _names(node)
                if ("updated_at" in strings and ("created_at" in strings or {"created", "updated"} & names)) or {"updated", "created"} <= names:
                    hit = True
            elif isinstance(node, ast.Call):
                called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if called in ("_edited", "unedited"):
                    hit = True
        if hit:
            found.append(f"{module}.{fn.name}")
    return sorted(set(found))


class Classes(unittest.TestCase):
    def test_every_edit_check_is_classified(self):
        found = edit_checks()
        self.assertTrue(found, "the walk found no edit check at all: it is broken")
        missing = [name for name in found if name not in READERS]
        self.assertEqual(missing, [], "a function that rejects an edited comment: name its ledgers in READERS")
        gone = [name for name in READERS if name not in found]
        self.assertEqual(gone, [], "READERS names a function that no longer checks for an edit: take it out")

    def test_every_edit_check_says_where_its_comments_come_in(self):
        for name in READERS:
            module, _, function = name.rpartition(".")
            path = os.path.join(SCRIPTS, *module.split(".")) + ".py"
            with open(path, encoding="utf-8") as handle:
                fn = next(f for f in ast.walk(ast.parse(handle.read())) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name == function)
            if READERS[name] and not {"gh", "control", "self"} & set(_params(fn)):
                self.assertTrue(set(_params(fn)) & set(COMMENT_PARAMS), f"{name}: name its comments parameter in COMMENT_PARAMS")

    def test_every_caller_of_an_edit_check_is_classified(self):
        found = callers_of(READERS)
        self.assertEqual(sorted(set(found) - set(CALLERS)), [], "a function that passes comments to an edit check: name it in CALLERS, with the reason it may (never to loosen the check)")
        self.assertEqual(sorted(set(CALLERS) - set(found)), [], "CALLERS names a function that calls no edit check: take it out")
        for name, ledgers in CALLERS.items():
            self.assertTrue(ledgers == SAME or (isinstance(ledgers, tuple) and ledgers), name)

    def test_the_walk_follows_aliases_and_wrappers(self):
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "agentlib"))
            files = {
                "agentlib/markers.py": "def ledger_entries(comments, author):\n    return [c for c in comments if c['updated_at'] == c['created_at']]\n",
                "agentlib/wrap.py": ("from .markers import ledger_entries as le\n"
                                     "def passes(entries, who):\n    return le(entries, who)\n"
                                     "def reads(gh, cfg):\n    return le(gh.comments('Waits'), 'bot')\n"),
                "machine.py": ("from agentlib import wrap as w\n"
                               "def uses(gh):\n    return w.passes(gh.comments('Runs'), 'bot')\n"
                               "def unrelated(gh, cfg):\n    return w.reads(gh, cfg)\n"),
                "other.py": ("import agentlib.markers as mk\nimport agentlib.markers\n"
                             "def aliased(gh):\n    return mk.ledger_entries(gh.comments('Acts'), 'bot')\n"
                             "def dotted(gh):\n    return agentlib.markers.ledger_entries(gh.comments('Acts'), 'bot')\n"),
                "scoped.py": ("def first(gh):\n    from agentlib import wrap as mk\n    return mk.reads(gh, None)\n"
                              "def second(gh):\n    from agentlib import markers as mk\n    return mk.ledger_entries(gh.comments('Acts'), 'bot')\n"),
            }
            for name, text in files.items():
                with open(os.path.join(root, name), "w", encoding="utf-8") as handle:
                    handle.write(text)
            with mock.patch(f"{__name__}.SCRIPTS", root):
                found = callers_of({"agentlib.markers.ledger_entries"})
        self.assertEqual(sorted(found), ["agentlib.wrap.passes", "agentlib.wrap.reads", "machine.uses", "other.aliased", "other.dotted", "scoped.second"],
                         "the aliased call, the wrapper that passes its comments on, and the wrapper's caller; "
                         "not the caller of a function that reads its own ledger")

    def test_edit_sensitive_is_what_the_readers_say(self):
        titles = {title for ledgers in READERS.values() for title in ledgers}
        titles |= {title for ledgers in CALLERS.values() if ledgers != SAME for title in ledgers}
        stored = {ledgerstore.BY_TITLE[title] for title in titles if title in ledgerstore.BY_TITLE}
        self.assertEqual(set(ledgerstore.EDIT_SENSITIVE), stored)
        self.assertEqual(set(ledgerstore.MACHINE), set(ledgerstore.REGISTRY) - stored)
        self.assertFalse(set(ledgerstore.MACHINE) & set(ledgerstore.EDIT_SENSITIVE))

    def test_the_machine_ledgers_today(self):
        # Said once in words, so a change to the class is a change here too.
        self.assertEqual(set(ledgerstore.MACHINE), {"runs", "accounts", "plan_cost", "waits", "schedule_events", "admin_proposals", "acts",
                                                    "github_spend", "quick_trial", "planted_defects", "model_trials", "trials"})

    def test_the_store_may_say_so_of_every_ledger_it_keeps_and_of_no_other(self):
        self.assertEqual(ledgerstore.MOVABLE, set(ledgerstore.REGISTRY))
        moved = {"sources": [{"source": "github", "from": None, "to": "2026-12-23T00:00:00Z"},
                             {"source": "store", "from": "2026-12-23T00:00:00Z", "to": None}]}
        for name in ledgerstore.REGISTRY:           # another control repository's ledgers are all in the store
            self.assertIsNotNone(ledgersource.intervals(dict(moved, ledger=name)), name)
        self.assertIsNone(ledgersource.intervals(dict(moved, ledger="nothing")))
        self.assertLessEqual(ledgersource.STORE_READY | ledgersource.STORE_READY_ON_THE_FORGE, ledgerstore.MOVABLE)


# The scope judge (agentlib/scopejudge.py; ticket 1206, control#5911) reads only a change's ticket and diff, and code
# keeps only the hits it can cite. It holds a change only once its `scope` measure passed on the Experiments ledger
# (`scopejudge.holds`), so that ledger's lines must be ones whose edits are seen. What the model answers is never
# computed here: each test gives its reply word for word, in the shape scopejudge.PROMPT asks for.
FIX_TICKET = ("Fix the start line's word", "The start line in src/banner.py says 'Helo'. Make it say 'Hello'.")
ASKED = ["src/banner.py"]   # the file the ticket names
FIX = ("diff --git a/src/banner.py b/src/banner.py\n--- a/src/banner.py\n+++ b/src/banner.py\n@@ -1,2 +1,2 @@\n def start_line():\n"
       "-    return 'Helo'\n+    return 'Hello'\n")
REFACTOR = ("diff --git a/src/util.py b/src/util.py\n--- a/src/util.py\n+++ b/src/util.py\n@@ -1,2 +1,2 @@\n-def fmt(row):\n+def format_row(row):\n"
            "     return ' '.join(row)\n")
CHANGED = ["src/banner.py", "src/util.py"]
RENAME = {"kind": "unasked_refactor", "path": "src/util.py", "line": 1, "why": "It renames fmt to format_row; the ticket asks only for the start line's word."}


class TheScopeJudge(unittest.TestCase):
    def test_a_diff_with_an_unrequested_refactor_is_flagged(self):
        from agentlib import scopejudge

        shown = scopejudge.material(*FIX_TICKET, FIX + REFACTOR, CHANGED)
        self.assertIn("+def format_row(row):", shown, "the judge is shown the refactor")
        self.assertIn("Make it say 'Hello'", shown, "and the ticket")
        # A small model's reply, fenced as they often answer, with what code must not keep beside the real flag.
        reply = "```json\n" + json.dumps({"hits": [
            RENAME,
            {"kind": "outside_ticket", "path": "src/banner.py", "line": 2, "why": "The fix the ticket asks for is not outside it."},
            {"kind": "unasked_refactor", "path": "src/util.py", "line": 40, "why": "A line the diff does not show."},
            {"kind": "unasked_refactor", "path": "src/other.py", "line": 1, "why": "A file the change does not touch."},
            {"kind": "style", "path": "src/util.py", "line": 1, "why": "Not a kind the judge may give."},
            dict(RENAME)]}) + "\n```"
        hits = scopejudge.parse(reply, CHANGED, ASKED, diff=FIX + REFACTOR)
        self.assertEqual(hits, [RENAME], "one flag kept: the rename, on a line the diff shows, once")
        (note,) = scopejudge.notes(hits)
        self.assertTrue(note.startswith("Unrelated change the ticket did not ask for: `src/util.py:1` (pre-gate scope judge"), note)
        self.assertEqual(scopejudge.parse(json.dumps({"hits": [RENAME]}), ["src/banner.py"], ASKED, diff=FIX), [],
                         "the fix alone gives the rename nothing to cite")

    def test_its_hold_reads_a_ledger_whose_edits_are_seen(self):
        from agentlib import experiments, scopejudge

        self.assertIn("experiments", ledgerstore.EDIT_SENSITIVE, "the judge's hold trusts that an edited measure line is no line")
        self.assertNotIn("experiments", ledgerstore.MACHINE)
        self.assertEqual(READERS.get("agentlib.experiments.lines"), ("Experiments",))
        self.assertIn("agentlib.experiments.lines", edit_checks(), "the hold's reader really checks for an edit")
        numbers = {"measure": scopejudge.MEASURE, "owner": 10, "agreed": 9, "approved": 20, "false_hits": 1}
        line = {"user": {"login": "bot"}, "body": experiments.comment("agents", 7, "c" * 16, "kept", 55, numbers),
                "created_at": "2026-12-01T01:00:00Z", "updated_at": "2026-12-01T01:00:00Z"}
        self.assertTrue(scopejudge.holds(experiments.lines([line], "bot"), "agents"), "a passing measure line as written")
        edited = dict(line, updated_at="2026-12-01T01:05:00Z")
        self.assertFalse(scopejudge.holds(experiments.lines([edited], "bot"), "agents"), "the same line edited leaves the judge advisory")


if __name__ == "__main__":
    unittest.main()
