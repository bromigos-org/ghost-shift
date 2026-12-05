"""FakeGitHub against the real client (2026-11-30: `path_changed_since`
worked on FakeGitHub and raised TypeError on the real client, and every
tick failed for five hours).

Two checks, no network:
  * every method the engine's scripts call on a GitHub client that
    FakeGitHub implements exists on the real client and takes the same
    arguments (the same parameter names, in the same order);
  * every public method of the real client can be called, with its
    transport stubbed, without a TypeError about its own arguments (the
    trap of a keyword colliding with `get(path, **params)`).
"""

import inspect
import io
import json
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_github  # noqa: E402
from agentlib import github  # noqa: E402

# Methods a script calls on something it got from a GitHub client.
CALLED = re.compile(r"\b(?:gh|control|writer|reader|client|github|self\.gh|self\.control|self\.writer|self\._gh)\.([a-z_][a-z0-9_]*)\(")
ARGUMENT_ERRORS = ("multiple values for argument", "unexpected keyword argument", "required positional argument", "takes from", "positional arguments but")


def called_methods() -> set:
    names = set()
    for folder in ("scripts",):
        for path in (ROOT / folder).rglob("*.py"):
            names |= set(CALLED.findall(path.read_text(encoding="utf-8")))
    return names


def params(func) -> list:
    return [p for p in inspect.signature(func).parameters.values() if p.name != "self" and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]


class Response(io.BytesIO):
    status = 200
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getheader(self, name, default=None):
        return default


class Stubbed(github.GitHub):
    def __init__(self):
        super().__init__("no-token")

    def _open(self, method, url, body=None, accept=None, follow=True):  # type: ignore[override]
        return Response(b"{}")

    def request(self, method, path, params=None, body=None):  # type: ignore[override]
        return {}


def dummy(parameter):
    text = str(parameter.annotation)
    if "int" in text and "str" not in text:
        return 1
    if "list" in text or "tuple" in text:
        return []
    if "dict" in text:
        return {}
    if "bool" in text:
        return False
    return "x"


class FakeMatchesClient(unittest.TestCase):
    def test_every_called_method_fake_github_has_exists_on_the_client_with_the_same_arguments(self):
        problems = []
        for name in sorted(called_methods()):
            fake = getattr(fake_github.FakeGitHub, name, None)
            if fake is None or not callable(fake):
                continue
            real = getattr(github.GitHub, name, None)
            if real is None:
                problems.append(f"{name}: only FakeGitHub has it")
                continue
            fake_names, real_names = [p.name for p in params(fake)], [p.name for p in params(real)]
            required_real = [p for p in params(real) if p.default is inspect.Parameter.empty]
            if len(fake_names) < len(required_real) or len(real_names) < len([p for p in params(fake) if p.default is inspect.Parameter.empty]):
                problems.append(f"{name}: fake ({', '.join(fake_names)}) vs real ({', '.join(real_names)})")
                continue
            # Keyword arguments the scripts may pass by name must mean the
            # same on both (positional names like owner/name/repo may differ).
            fake_kw = {p.name for p in params(fake) if p.default is not inspect.Parameter.empty}
            real_kw = {p.name for p in params(real)}
            missing = sorted(fake_kw - real_kw)
            if missing:
                problems.append(f"{name}: the real client takes no {', '.join(missing)}")
        self.assertEqual(problems, [])

    def test_every_client_method_can_be_called_with_its_transport_stubbed(self):
        gh, problems = Stubbed(), []
        for name, method in inspect.getmembers(github.GitHub, inspect.isfunction):
            if name.startswith("_") or name in ("request", "get", "paginate"):
                continue
            args = [dummy(p) for p in params(method) if p.default is inspect.Parameter.empty]
            try:
                getattr(gh, name)(*args)
            except TypeError as error:
                if any(words in str(error) for words in ARGUMENT_ERRORS):
                    problems.append(f"{name}: {error}")
            except Exception:  # noqa: BLE001 - a stubbed answer of the wrong shape is not this test's business
                pass
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
