"""The engine's modules import on their own: no circular import (control#7056, ticket 6349; left over from control#4701).

control#4701 asked to keep the owner-revert signal (agentlib/friction.py `owner_reverts`) and to fix the circular
import between the shift doctor and its friction pass, and control#3669's narrowed "Done when" asked CI to show that
the doctor and friction modules import independently. agentlib/doctor.py now imports friction inside
`check_friction`, and friction imports no doctor, but no test said so: a module-level `from . import doctor` in
friction.py (or the doctor's import moved back to the top with a cycle under it) would only break whichever entry
point loaded the other first, and the suite, which imports everything in one process, would not notice.

So each check here starts from an empty module table: a fresh interpreter for the doctor and the friction pass, in
both orders, and for every module of scripts/agentlib a module table cleared of everything under scripts/. A circular
import shows as Python's own "partially initialized module" ImportError, which the checks name.

The owner-revert signal is checked once more here with nothing but the friction module loaded; the collector's path
end to end is tests/test_friction_revert_signal.py. review-rules.yml is not read or changed. Standard library only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
AGENTLIB = os.path.join(SCRIPTS, "agentlib")
CIRCULAR = "partially initialized module"   # CPython's words for an import that reached a module still being imported


def fresh(code: str, timeout: int = 300) -> subprocess.CompletedProcess:
    """`code` in a new interpreter with scripts/ first on its path, as the engine's entry points run (scripts/*.py)."""
    prelude = f"import sys\nsys.path.insert(0, {SCRIPTS!r})\n"
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONSTARTUP")}
    return subprocess.run([sys.executable, "-c", prelude + textwrap.dedent(code)], cwd=SCRIPTS, env=env,
                          capture_output=True, text=True, timeout=timeout)


def engine_modules() -> list[str]:
    return sorted(f"agentlib.{name[:-3]}" for name in os.listdir(AGENTLIB)
                  if name.endswith(".py") and name != "__init__.py" and name[:-3].isidentifier())


class DoctorAndFriction(unittest.TestCase):
    def assert_imports(self, *modules: str):
        done = fresh("".join(f"import {m}\n" for m in modules))
        self.assertNotIn(CIRCULAR, done.stderr, f"a circular import loading {' then '.join(modules)}")
        self.assertEqual(done.returncode, 0, f"loading {' then '.join(modules)} on its own failed:\n{done.stderr[-2000:]}")

    def test_doctor_and_friction_each_import_alone(self):
        for module in ("agentlib.friction", "agentlib.doctor", "doctor"):
            with self.subTest(module=module):
                self.assert_imports(module)

    def test_doctor_and_friction_import_in_either_order(self):
        for order in (("agentlib.friction", "agentlib.doctor"), ("agentlib.doctor", "agentlib.friction"),
                      ("agentlib.friction", "doctor")):
            with self.subTest(order=order):
                self.assert_imports(*order)

    def test_friction_alone_loads_no_doctor(self):
        """The friction pass stands without the doctor: loading it brings no doctor in, so no cycle back to it."""
        done = fresh("import agentlib.friction\nprint(sorted(m for m in sys.modules if m in ('doctor', 'agentlib.doctor')))\n")
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertEqual(done.stdout.strip(), "[]")

    def test_the_doctor_still_reaches_the_friction_pass(self):
        """The doctor's friction check imports friction where it runs; it works from a doctor loaded first."""
        done = fresh("""
            from agentlib import doctor
            print(len(doctor.check_friction({"friction": {}, "taken_at": "2026-12-27T12:00:00Z"})))
            print('agentlib.friction' in sys.modules)
        """)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertEqual(done.stdout.split(), ["0", "True"])


class EveryEngineModule(unittest.TestCase):
    def test_every_engine_module_imports_on_its_own(self):
        modules = engine_modules()
        self.assertIn("agentlib.friction", modules)
        self.assertIn("agentlib.doctor", modules)
        # One interpreter; before each module everything loaded from scripts/ is dropped, so each import starts
        # where an entry point would: a cycle through it fails as it would alone. The standard library stays loaded.
        done = fresh(f"""
            import importlib, json, os, traceback
            scripts = {SCRIPTS!r}
            failed = {{}}
            for name in {modules!r}:
                for loaded in [m for m, mod in list(sys.modules.items())
                               if (getattr(mod, '__file__', None) or '').startswith(scripts + os.sep)
                               or m == 'agentlib' or m.startswith('agentlib.')]:
                    del sys.modules[loaded]
                try:
                    importlib.import_module(name)
                except BaseException as error:
                    failed[name] = ''.join(traceback.format_exception_only(type(error), error)).strip()
            print(json.dumps(failed))
        """, timeout=600)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        failed = json.loads(done.stdout.strip().splitlines()[-1])
        circular = {name: why for name, why in failed.items() if CIRCULAR in why}
        self.assertEqual(circular, {}, "circular imports")
        self.assertEqual(failed, {}, "engine modules that do not import on their own")


# GitHub REST API 2022-11-28, "List pull requests" (read 2026-12-27):
# https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28#list-pull-requests
# Only the fields `owner_reverts` reads, in the documented shapes: `merged_at` a date-time or null (not merged),
# `base.ref` a branch name, `author_association` one of OWNER, MEMBER, COLLABORATOR, CONTRIBUTOR, FIRST_TIMER,
# FIRST_TIME_CONTRIBUTOR, MANNEQUIN, NONE, and `user.type` "User" or "Bot" (tests/test_friction_revert_signal.py
# keeps the same record and the real collector's queries against it).
def pull(number, *, ref="trunk", association="OWNER", user_type="User", merged_at="2026-12-17T10:00:00Z",
         title='Revert "Add a feature"'):
    return {"number": number, "title": title, "merged_at": merged_at, "base": {"ref": ref},
            "author_association": association, "user": {"type": user_type}}


class RevertSignalFresh(unittest.TestCase):
    def test_owner_reverts_count_and_ordinary_reverts_do_not_with_friction_alone(self):
        pulls = [pull(1), pull(2), pull(3),                                      # owner reverts into the default branch
                 pull(10, association="CONTRIBUTOR"), pull(11, association="MEMBER"),
                 pull(12, association="COLLABORATOR"), pull(13, user_type="Bot"),
                 pull(14, ref="release"), pull(15, merged_at=None), pull(16, title="Add a feature")]
        # The doctor is made unimportable before friction loads: a finder first on sys.meta_path refuses it, so a
        # friction that needed the doctor (the cycle control#4701 fixed) fails to load here and the check exits non-zero.
        # The child shows the block was live by trying the doctor itself afterwards.
        done = fresh(f"""
            import importlib.abc, json
            from datetime import datetime, timezone

            class NoDoctor(importlib.abc.MetaPathFinder):
                def find_spec(self, name, path=None, target=None):
                    if name in ("doctor", "agentlib.doctor"):
                        raise ImportError(f"{{name}} is blocked in this check")
                    return None

            sys.meta_path.insert(0, NoDoctor())
            from agentlib import friction
            now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
            rows = friction.owner_reverts("app", "trunk", {pulls!r}, now)
            patterns = friction.evaluate([], [], now, corrections=rows)
            fewer = friction.evaluate([], [], now, corrections=rows[:2])
            try:
                from agentlib import doctor
                blocked = False
            except ImportError:
                blocked = True
            print(json.dumps({{"refs": sorted(r["ref"] for r in rows),
                               "patterns": [(p["kind"], p["key"], p["how_many"]) for p in patterns],
                               "fewer": len(fewer), "blocked": blocked}}))
        """)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        got = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(got["refs"], ["app#1", "app#2", "app#3"], "only the owner's merged reverts into the default branch")
        self.assertEqual(got["patterns"], [["correction", "owner_revert", 3]])
        self.assertEqual(got["fewer"], 0, "two owner reverts are under FRICTION_TICKETS")
        self.assertTrue(got["blocked"], "the doctor could still be imported, so the check did not run without it")


if __name__ == "__main__":
    unittest.main()
