"""Every place in the scripts that makes a client of GitHub's, or names its
address, either goes by the repository's home (agentlib/homes.py `by_home`,
`by_pass`) or is named here with the reason why it doesn't have to, and how
often. One made anywhere else fails this test: a repository that moved to the
lab forge has only a copy on GitHub, and nothing may be read from it.

What isn't by home is not silently wrong: the client refuses every call for a
moved repository (agentlib/moved.py). A row under WAITS is work that stops
then, with who brings it over.
"""

from __future__ import annotations

import ast
import collections
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAKERS = frozenset(("GitHub", "github_from_env", "from_env"))
BY_HOME = ("by_home", "by_pass")
OWN = "the control repository's own records, runs and starts: on GitHub as long as the engine runs there (agentlib/homes.py)"
WRAPPED = "handed to by_home a few lines below"
OUTSIDE = "GitHub itself is what it is about"
HAND = "a tool a person starts by hand; no workflow does"
WAITS = "refused for a moved repository until it goes by home: "
ALLOWED = {
    # The third reads a pull request's checks and workflow runs before a merge, with Plan's read-only token: Act's own may not read checks.
    "scripts/act.py": {"main": (3, WRAPPED + " (its write and read clients through `over`)")},
    "scripts/bench.py": {"freeze": (2, HAND), "batch_rows": (1, OWN)},
    "scripts/canaries.py": {"main": (3, HAND)},
    "scripts/controller.py": {"": (1, "the controller of the runners on GitHub"), "main": (1, "its own settings, no client")},
    "scripts/cycle_plan.py": {"private_here": (1, OWN)},
    "scripts/defects.py": {"main": (1, HAND)},
    "scripts/doctor.py": {"local": (1, HAND), "Collector": (1, "a word in an answer, never asked")},
    "scripts/env_leak_audit.py": {"api": (1, HAND)},
    "scripts/first_pass_replay.py": {"": (1, HAND)},
    "scripts/heartbeat.py": {"main": (1, OWN)},
    "scripts/hub_total.py": {"main": (2, HAND)},
    "scripts/merge_ready.py": {"main": (1, HAND)},
    "scripts/next_starts.py": {"main": (1, OWN)},
    "scripts/panel_replay.py": {"main": (2, HAND)},
    "scripts/pile_dry_run.py": {"main": (1, HAND)},
    "scripts/plan.py": {"main": (1, WRAPPED), "github_leftovers": (1, "on the forge, the control repository's last records at GitHub: what the runs there left when the engine moved")},
    "scripts/plan_cost.py": {"summary": (1, OWN)},
    "scripts/plan_kept.py": {"fetch": (1, OWN)},
    "scripts/planner_watch.py": {"main": (1, OWN)},
    "scripts/org_labels.py": {"main": (1, HAND + ": the labels GitHub has, for the list the organisations get on the forge")},
    "scripts/public_sync.py": {"main": (2, OUTSIDE + ": the public copy")},
    "scripts/replay.py": {"main": (6, HAND)},
    "scripts/reopen.py": {"main": (2, OUTSIDE + ": the tickets a repository that moved left there, read to open them again on the forge"),
                          "over": (1, OUTSIDE + ": the same, of one repository, in a run of its own")},
    "scripts/repo_cache_rebuild.py": {"main": (1, OWN)},
    "scripts/review.py": {"fetch": (4, OWN), "report": (1, OWN)},
    "scripts/sandbox_cache.py": {"": (1, OUTSIDE + ": the releases the sandbox's tools come from")},
    "scripts/sandbox_lookup.py": {"main": (1, OWN)},
    "scripts/schedule.py": {
        "filer": (1, WRAPPED), "state_at_github": (1, "on the forge, a doctor's first run: the state its last run left in its issue at GitHub"),
        "github_left": (1, OUTSIDE + ": what is GitHub's for good (releases, searches of the whole organisation, a repository from before it moved)"),
        "digests_of": (1, "on the forge, the digests written at GitHub before the move, and by the jobs still there"),
        "own_issue_at_github": (1, "on the forge, the number of the issue a page job had at GitHub: its page keeps its name by it")},
    "scripts/session_tick.py": {"ring": (1, OWN), "run": (1, OWN)},
    "scripts/start_check.py": {"_main": (1, OWN)},
    "scripts/status.py": {"read_feed": (1, OWN), "feed_reader": (1, WRAPPED + ", in `update`"), "update": (1, WRAPPED), "findings_ledger": (1, WRAPPED),
                          "capped_items": (1, WRAPPED), "acts_on_digests": (1, WRAPPED), "GhCli": (1, HAND)},
    "scripts/tested_tree.py": {"call": (1, "GitHub's runs of the engine's own queue commit, in GitHub's CI alone")},
    "scripts/tick_github.py": {"": (1, OUTSIDE + ": what still lives there, read by the forge's own tick with a token for just that")},
    "scripts/wake_tick.py": {"main": (1, OWN)},
    # What the runs' steps take from the ledgers: `ledger_client`'s, at GitHub and on the forge.
    "scripts/work.py": {**{name: (1, OWN) for name in ("prepare", "verify", "review", "finish", "kept", "refusal", "engine_change", "refund_for_limit")}, "ledger_client": (2, OWN)},
    "scripts/agentlib/approvals.py": {"main": (1, OUTSIDE + ": GitHub's own merge queue asks it about the pull request it is about to merge there")},
    "scripts/agentlib/jobclients.py": {"control": (1, OWN)},
    "scripts/agentlib/controlreads.py": {"from_env": (1, OWN)},
    # The always-on desk's two runs, which make the call's page and write on it: by_pass a line below on the forge, GitHub's own where the engine runs there.
    "scripts/agentlib/deskplace.py": {"client": (1, OWN)},
    "scripts/agentlib/feeds.py": {"_github_topics": (1, OUTSIDE + ": the public's repositories"), "fetch_all": (1, OUTSIDE + ": the public's repositories")},
    # And GitHub's own API address, once, beside WEB: what every GitHub client is made with (never GITHUB_API_URL, the forge's there).
    "scripts/agentlib/github.py": {"GitHub": (1, "the client itself"), "": (1, "GitHub's own API address, the constant every client is made with")},
    "scripts/agentlib/homes.py": {"ByHome": (1, "a word in an answer, never asked")},
    "scripts/agentlib/runtime.py": {"github_from_env": (1, "the maker itself: each use of it counts")},
}


def makers(text: str) -> collections.Counter:
    """{the function (or class) of the file that makes a client: how many}. Not one made straight into BY_HOME's hands.
    An address counts where no client is made of it."""
    out: collections.Counter = collections.Counter()

    def walk(node, where, home, inside):
        docs = isinstance(node, ast.Expr)
        for child in ast.iter_child_nodes(node):
            name, by_home, made = where, home, inside
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = where or child.name
            elif isinstance(child, ast.Call):
                called = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
                if called in BY_HOME:
                    by_home = True
                elif called in MAKERS:
                    made = True
                    out[name] += not home
            elif isinstance(child, ast.Constant) and isinstance(child.value, str) and not docs and not inside and not home:
                out[name] += "://api.github.com" in child.value
            elif isinstance(child, ast.List) and [getattr(e, "value", None) for e in child.elts[:2]] == ["gh", "api"]:
                out[name] += 1
            walk(child, name, by_home, made)
    walk(ast.parse(text), "", False, False)
    return +out


class ClientMakersTests(unittest.TestCase):
    maxDiff = None

    def test_every_client_goes_by_home_or_is_named_here(self) -> None:
        found = {}
        for folder, _dirs, files in os.walk(os.path.join(ROOT, "scripts")):
            for name in files:
                if name.endswith(".py"):
                    path = os.path.join(folder, name)
                    with open(path, encoding="utf-8") as handle:
                        found.update({(os.path.relpath(path, ROOT), where): many for where, many in makers(handle.read()).items()})
        named = {(path, where): many for path, rows in ALLOWED.items() for where, (many, _why) in rows.items()}
        self.assertEqual({k: v for k, v in found.items() if named.get(k) != v}, {}, "a client made without agentlib/homes.py: go by home, or name it here with the reason")
        self.assertEqual({k: v for k, v in named.items() if k not in found}, {}, "named here, and no longer there")

    def test_a_new_one_is_found_however_it_is_made(self) -> None:
        for text in ("def f():\n    gh = GitHub(token)\n", "def f():\n    gh = github_mod.GitHub(token, api='https://api.github.com')\n", "def f():\n    gh = runtime.github_from_env('GH_TOKEN')\n",
                     "def f():\n    control = controlreads.from_env()\n", "def f():\n    return urlopen('https://api.github.com/repos/a/b')\n", "class f:\n    def g(self):\n        return GitHub(t)\n",
                     "def f():\n    subprocess.run(['gh', 'api', path])\n", "def f():\n    gh = other(GitHub(token))\n", "def f():\n    gh = homes.by_home(None, cfg, who)\n    return GitHub(t)\n"):
            self.assertEqual(makers(text), {"f": 1}, text)
        self.assertEqual(makers("API = 'https://api.github.com'\n"), {"": 1})
        for text in ('"""See https://api.github.com."""\n', "def f():\n    gh = homes.by_home(GitHub(token, api='https://api.github.com'), cfg, who)\n",
                     "def f():\n    gh = homes.by_pass(runtime.github_from_env('GH_TOKEN'), cfg)\n"):
            self.assertEqual(makers(text), {}, text)


if __name__ == "__main__":
    unittest.main()
