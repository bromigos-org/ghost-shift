#!/usr/bin/env python3
"""A stand-in for ansible-playbook (ansible-core 2.21.7) for tests/test_installer_smoke.py.

It takes the arguments the real one takes for this use, with the same parser
kind (ansible's CLI is argparse: lib/ansible/cli/playbook.py and
lib/ansible/cli/arguments/option_helpers.py), and refuses what the real one
refused when it was run on 2026-12-23 (README.md here lists each recording):

  * no playbook, an unknown option, an option without its value: argparse's
    usage error, exit 2;
  * a playbook path that is not a file: "[ERROR]: the playbook: X could not be
    found", exit 1 (playbook-not-found.txt);
  * an -e value that does not parse (a JSON/YAML document that is cut short):
    "[ERROR]: YAML parsing failed...", exit 4 (bad-extra-vars.txt);
  * an inventory path that does not exist (and is no comma list): warnings and
    "skipping: no hosts matched", exit 0 (missing-inventory.txt);
  * a --limit that names no host of the inventory: exit 1 (no-hosts.txt);
  * a run without `installer` or `smoke_check` among the extra vars (the
    recorded playbook uses both): the recorded run without `smoke_check`,
    whose smoke task fails as undefined, exit 2 (undefined-var.txt).

Only when all of that holds does it replay the log FAKE_ANSIBLE_LOG names with
the status FAKE_ANSIBLE_RC gives, the status the real run ended with. It writes
the arguments it got to FAKE_ANSIBLE_ARGV when that is set.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def replay(name: str, rc: int, old: str = "", new: str = "") -> int:
    with open(os.path.join(HERE, name), encoding="utf-8") as handle:
        text = handle.read()
    sys.stdout.write(text.replace(old, new) if old else text)
    return rc


def extra_vars(values: list[str]) -> dict | None:
    """The extra vars as the real one reads them (key=value, or a JSON/YAML
    document); None when one does not parse."""
    found: dict = {}
    for value in values:
        stripped = value.strip()
        if stripped.startswith("@"):
            return None   # a file of vars: never what the entry point sends
        if stripped.startswith(("{", "[")):
            try:
                loaded = json.loads(stripped)
            except ValueError:
                return None
            if not isinstance(loaded, dict):
                return None
            found.update(loaded)
            continue
        for pair in stripped.split():
            if "=" not in pair:
                return None
            key, _, val = pair.partition("=")
            found[key] = val
    return found


def main(argv: list[str]) -> int:
    if os.environ.get("FAKE_ANSIBLE_ARGV"):
        with open(os.environ["FAKE_ANSIBLE_ARGV"], "w", encoding="utf-8") as handle:
            json.dump(argv, handle)
    parser = argparse.ArgumentParser(prog="ansible-playbook")
    parser.add_argument("playbook", nargs="+")
    parser.add_argument("-i", "--inventory", "--inventory-file", action="append", default=[])
    parser.add_argument("-e", "--extra-vars", action="append", default=[])
    parser.add_argument("-l", "--limit")
    args = parser.parse_args(argv)   # exits 2 on a usage error, as the real one does
    for playbook in args.playbook:
        if not os.path.isfile(playbook):
            return replay("playbook-not-found.txt", 1, "nope.yml", playbook)
    found = extra_vars(args.extra_vars)
    if found is None:
        return replay("bad-extra-vars.txt", 4)
    hosts = ""
    for inventory in args.inventory:
        if "," in inventory:
            hosts += inventory.replace(",", "\n")
        elif os.path.isfile(inventory):
            with open(inventory, encoding="utf-8") as handle:
                hosts += handle.read()
        else:
            return replay("missing-inventory.txt", 0, "missing-inv", inventory)
    names = {line.split()[0] for line in hosts.splitlines() if line.strip() and not line.lstrip().startswith(("#", "["))}
    if not names or (args.limit and args.limit not in names):
        return replay("no-hosts.txt", 1, "nohost", args.limit or "")
    if "installer" not in found or "smoke_check" not in found:
        return replay("undefined-var.txt", 2)
    return replay(os.environ["FAKE_ANSIBLE_LOG"], int(os.environ["FAKE_ANSIBLE_RC"]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
