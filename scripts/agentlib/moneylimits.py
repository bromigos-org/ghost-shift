"""Does a change raise a money limit of the owner's (money-limits.yml;
docs/security.md, "The owner's money limits")?

Reviews by models are enough for most changes, and a business may let them land
an edited test as well (business.yml `existing_tests: judged`). A number the owner gave is not theirs to
raise, and a test beside the number holds nothing: the same change can edit both.
So both merge lines ask this just before a change lands, whoever wrote it: the
merge queue on GitHub and the lane of the lab's forge. They run the default
branch's own copy of this file and of the list, in an interpreter of its own, so
neither the change nor its repository has a say in it.

It compares the numbers of the default branch with those of the very commit that
would land: totals a month, not lines. A limit it knows and can't find any more
counts as raised: its file moved or gone, its key renamed, a file it can't read,
an application that reads other files. What it doesn't see is code that stops
obeying a number that stays the same.

It is closed, and imports the standard library and PyYAML alone.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from typing import NamedTuple

__all__ = ["LIST", "Unknown", "limits_in", "figures", "raised", "refusal", "people", "main"]

LIST = "money-limits.yml"
READS = ("gateway", "runners", "budgets", "values")
MONTH = 31 * 86400
_SPAN = re.compile(r"([1-9][0-9]{0,8})(s|m|h|d|w|mo)")
_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400, "mo": MONTH}
_PERIOD = {"day": "1d", "week": "1w", "month": "1mo"}
_ENV = re.compile(r"os\.environ/(.+)")
SMALL = 1e-9
PARTS_MOST = 500_000


class Unknown(Exception):
    """The number is not where it was, or can't be read."""


class Figure(NamedTuple):
    number: float
    up: bool = True             # more of it is more money; False: less of it is (a price that spending is counted by)
    stays: bool = True          # gone afterwards, it counts as raised


def _yaml(text: str) -> dict:
    import yaml
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError, ValueError):
        raise Unknown("the file can't be read") from None
    if not isinstance(data, dict):
        raise Unknown("the file can't be read")
    return data


def _at(data, path: str):
    for key in path.split("."):
        if not isinstance(data, dict) or key not in data:
            raise Unknown(f"`{path}` is not there")
        data = data[key]
    return data


def _number(value, what: str) -> float:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,15}(\.[0-9]{1,9})?", value.strip()):
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < float("inf"):
        raise Unknown(f"{what} is not a number")
    return float(value)


def _switch(value, what: str) -> bool:
    if value in (True, False):
        return bool(value)
    if value in ("on", "off"):
        return value == "on"
    raise Unknown(f"{what} is neither on nor off")


def _a_month(amount: float, span, what: str) -> float:
    found = _SPAN.fullmatch(str(span or ""))
    if not found:
        raise Unknown(f"{what} doesn't say for how long it is")
    return amount * MONTH / (int(found.group(1)) * _SECONDS[found.group(2)])


def _walk(data):
    """Every mapping in it, one named in two places twice."""
    left, seen = [data], 0
    while left:
        part, seen = left.pop(), seen + 1
        if seen > PARTS_MOST:                           # a file that holds itself has no end
            raise Unknown("the file can't be read")
        if isinstance(part, dict):
            yield part
            left += part.values()
        elif isinstance(part, list):
            left += part


# Each reader answers {what it is, in words: Figure}.

def _gateway(limit: dict, text: str) -> dict:
    """What all routes on the paid key may spend a month together, the cap, and the prices they are counted by: with a
    lower price the same budget buys more."""
    data = _yaml(text)
    out = {"the cap a month": Figure(_number(_at(data, limit["cap"]), f"`{limit['cap']}`"))}
    names = set()
    for part in _walk(data):
        source = part.get("valueFrom")
        if isinstance(source, dict) and isinstance(source.get("secretKeyRef"), dict) and source["secretKeyRef"].get("name") == limit["secret"]:
            names.add(part.get("name"))
    if not names:
        raise Unknown(f"no setting takes the key from `{limit['secret']}`")
    total, found = 0.0, 0
    for part in _walk(data):
        env = _ENV.fullmatch(str(part.get("api_key") or ""))
        if not env or env.group(1) not in names:
            continue
        found += 1
        model = str(part.get("model"))
        budget = _number(part.get("max_budget"), f"the budget of a route to {model}")
        if not budget:                                  # LiteLLM reads 0 as no budget
            raise Unknown(f"a route to {model} has no budget")
        total += _a_month(budget, part.get("budget_duration"), f"the budget of a route to {model}")
        for side in ("input", "output"):
            what, price = f"the price {model} is counted by ({side})", _number(part.get(f"{side}_cost_per_token"), f"the price of a route to {model}")
            if not price:
                raise Unknown(f"a route to {model} counts nothing")
            out[what] = Figure(min(price, out.get(what, (price,))[0]), up=False, stays=False)
        what, price = f"the price {model} is counted by (cached input)", part.get("cache_read_input_token_cost")
        price = 0.0 if price is None else _number(price, f"the price of a route to {model}")
        out[what] = Figure(min(price, out.get(what, (price,))[0]), up=False, stays=False)
    on = _switch(_at(data, limit["switch"]), f"`{limit['switch']}`")
    if on and not found:
        raise Unknown("no route is on the paid key")
    out["what the routes may spend a month"] = Figure(total if on else 0.0)
    return out


def _runners(limit: dict, text: str) -> dict:
    """paidbudget.py: each budget, until when, and the prices minutes are counted by. Read, never run."""
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise Unknown("the file can't be read") from None
    said = {}
    for line in body:
        targets = line.targets if isinstance(line, ast.Assign) else [line.target] if isinstance(line, (ast.AnnAssign, ast.AugAssign)) else []
        for target in targets:
            if isinstance(target, ast.Name):
                if target.id in said:
                    raise Unknown(f"`{target.id}` is set twice")
                try:
                    said[target.id] = None if isinstance(line, ast.AugAssign) else ast.literal_eval(line.value)
                except (ValueError, TypeError, SyntaxError, RecursionError):
                    said[target.id] = None
    budgets, out = said.get("BUDGETS"), {}
    if not isinstance(budgets, tuple) or not all(isinstance(b, dict) and isinstance(b.get("repo"), str) for b in budgets):
        raise Unknown("`BUDGETS` is not there")
    for budget in budgets:
        what = f"the runners of {budget['repo']} a month"
        out[what] = Figure(out.get(what, (0.0,))[0] + _number(budget.get("usd"), what))
        # It ends with that machine. Without an end it goes on.
        out[f"the end of {budget['repo']}'s, `{budget.get('until_node')}`"] = Figure(0.0)
    out["the share where the jobs go back to the lab"] = Figure(_number(said.get("FALLBACK_SHARE"), "`FALLBACK_SHARE`"))
    for name in ("USD_PER_2VCPU_MINUTE", "USD_PER_2VCPU_MINUTE_ARM"):
        out[f"`{name}`"] = Figure(_number(said.get(name), f"`{name}`"), up=False)
    return out


def _budgets(limit: dict, text: str) -> dict:
    """The credits a company's product acts may spend, by budget; nothing while the acts are off."""
    data = _at(_yaml(text), limit["at"])
    budgets, out = _at(data, "budgets"), {}
    on = _switch(_at(data, "acts_switch"), "`acts_switch`")
    if not isinstance(budgets, dict) or not budgets:
        raise Unknown("`budgets` is empty")
    for name, budget in budgets.items():
        if not isinstance(budget, dict):
            raise Unknown(f"the budget {name} can't be read")
        amount = _a_month(_number(budget.get("amount"), f"the budget {name}"), _PERIOD.get(budget.get("period")), f"the budget {name}")
        out[f"{name}, {budget.get('unit')} a month"] = Figure(amount if on else 0.0)
        for each, words in (("per_act", "an act"), ("per_run", "a run")):
            # One that isn't set holds nothing: the month's amount is then the only end.
            most = amount if budget.get(each) is None else _number(budget[each], f"{name} {words}")
            out[f"{name}, {words}"] = Figure(min(most, amount) if on else 0.0)
    return out


def _values(limit: dict, text: str) -> dict:
    data, out = _yaml(text), {}
    for figure in limit["figures"]:
        path = figure["at"]
        value, what = _at(data, path), f"`{path}`"
        if figure.get("kind") == "switch":
            out[what] = Figure(float(_switch(value, what)))
        elif "only" in figure:
            value = "off" if value is False else value
            said = [part.strip() for part in value.split(",")] if isinstance(value, str) else value if isinstance(value, list) else None
            if said is None:
                raise Unknown(f"{what} can't be read")
            for other in (part for part in said if part and part not in figure["only"]):
                out[f"{what}: {other}"] = Figure(1.0, stays=False)
        else:
            number = _number(value, what)
            out[what] = Figure(float("inf") if not number and figure.get("zero") == "no limit" else number)
    return out


_READERS = {"gateway": _gateway, "runners": _runners, "budgets": _budgets, "values": _values}
_NEEDS = {"gateway": ("cap", "switch", "secret"), "runners": (), "budgets": ("at",), "values": ("figures",)}


def figures(limit: dict, text: str) -> dict:
    return _READERS[limit["read"]](limit, text)


def limits_in(text: str) -> list:
    """The list, whole and with who set each, or Unknown."""
    found = _yaml(text).get("limits")
    if not isinstance(found, list) or not found:
        raise Unknown(f"{LIST} names no limit")
    for limit in found:
        if not isinstance(limit, dict) or limit.get("read") not in READS:
            raise Unknown(f"{LIST} has an entry that can't be read")
        for key in ("name", "repo", "file", "set_by", "amount", "why", *_NEEDS[limit["read"]]):
            if not limit.get(key):
                raise Unknown(f"{LIST}: an entry has no `{key}`")
        if not re.fullmatch(r"20[0-9]{2}-[01][0-9]-[0-3][0-9]", str(limit.get("set_on"))):
            raise Unknown(f"{LIST}: an entry doesn't say when it was set")
    return found


def _say(number: float) -> str:
    return "no limit" if number == float("inf") else f"{number:.10f}".rstrip("0").rstrip(".") if number < 0.01 else f"{number:,.2f}".removesuffix(".00")


def raised(before: dict, after: dict) -> str:
    """What costs more afterwards, in words, or ''."""
    for what, (was, up, stays) in before.items():
        if what not in after:
            if stays:
                return f"{what} can't be found any more"
            continue                                    # the price of a model nobody asks any more, a network that is gone
        now = after[what].number
        if now > was + SMALL if up else now < was * (1 - SMALL):
            return f"{what} goes from {_say(was)} to {_say(now)}"
    for what, figure in after.items():
        if what not in before and figure.up:
            return f"{what} is new"
    return ""


def _source(text: str):
    """What an Argo CD application reads: its repository, folder, revision and own values."""
    spec = _at(_yaml(text), "spec")
    if not isinstance(spec, dict):
        raise Unknown("the application can't be read")
    return {key: spec.get(key) for key in ("source", "sources")}


def refusal(repo: str, limits: list, changed: list, before, after) -> str:
    """Why this change waits for the owner, or ''. `changed`: its files, a
    renamed one under both names. `before`, `after`: a path's text on the default
    branch and in the commit that would land; both raise Unknown for one that is not there."""
    changed = set(changed)
    for limit in limits:
        if limit["repo"].lower() != repo.lower():
            continue
        name, path, app = limit["name"], limit["file"], limit.get("app")
        try:
            if path in changed:
                why = raised(figures(limit, before(path)), figures(limit, after(path)))
                if why:
                    raise Unknown(why)
            if app in changed and _source(before(app)) != _source(after(app)):
                raise Unknown(f"`{app}` reads something else than before")
        except Unknown as why:
            return f"it may raise a money limit of the owner's ({name}, {limit['amount']}): {why}"
    return ""


def people(settings: str) -> list:
    """Whose Approve on GitHub is a person's: `allowed_actors` of business.yml, never a builder and never a bot."""
    try:
        data = _yaml(settings)
        actors, builders = data.get("allowed_actors") or [], (data.get("builders") or {}).get("logins") or []
        others = {str(login).lower() for login in [*builders, data.get("bot_login")]}
        return sorted(login for login in actors if isinstance(login, str) and login.lower() not in others and not login.lower().endswith("[bot]"))
    except (Unknown, AttributeError, TypeError):
        return []


def _git(folder: str, *args: str, errors: str = "strict") -> str:
    done = subprocess.run(["git", "--git-dir", folder, *args], capture_output=True, timeout=60)
    if done.returncode:
        raise Unknown("the change can't be read")
    try:
        return done.stdout.decode("utf-8", errors)
    except UnicodeDecodeError:
        raise Unknown("the file can't be read") from None


def _shown(folder: str, at: str):
    def text(path: str) -> str:
        kind = _git(folder, "ls-tree", "-z", at, "--", path)
        if not kind:
            raise Unknown(f"`{path}` is not there")
        if not kind.startswith("100"):                  # a link: its text is another file's name
            raise Unknown(f"`{path}` is no plain file")
        return _git(folder, "cat-file", "blob", f"{at}:{path}")
    return text


def main() -> int:
    """One question on stdin, {repo, git_dir, before, after}; the answer on
    stdout, {why, people}. The list and the settings lie beside `scripts/`."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ask = json.load(sys.stdin)
    who: list = []
    try:
        if os.path.isfile(os.path.join(root, "business.yml")):
            with open(os.path.join(root, "business.yml"), encoding="utf-8") as file:
                who = people(file.read())
        why = ""
        if os.path.isfile(os.path.join(root, LIST)):    # a company that has set no limit has no list
            with open(os.path.join(root, LIST), encoding="utf-8") as file:
                limits = limits_in(file.read())
            folder, old, new = ask["git_dir"], ask["before"], ask["after"]
            changed = [path for path in _git(folder, "diff", "--name-only", "--no-renames", "-z", old, new, errors="replace").split("\0") if path]
            why = refusal(ask["repo"], limits, changed, _shown(folder, old), _shown(folder, new))
    except Unknown as unknown:
        why = f"whether it raises a money limit of the owner's is not known: {unknown}"
    print(json.dumps({"why": why, "people": who}))
    return 0
