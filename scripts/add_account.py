#!/usr/bin/env python3
"""Stores one Claude account token in the lab's Vault, for the account broker.

Run by the operator, at a terminal, on a machine whose `vault` is signed in:

    python3 scripts/add_account.py <business>          # the next free number
    python3 scripts/add_account.py <business> 2        # that number (add or rotate)
    python3 scripts/add_account.py <business> 2 --only-issued --issued 2026-10-01
                                                       # record when an account's
                                                       # stored token was made

It asks for the token without showing it, and then, before anything is
stored:

  cleans it     A token copied off a terminal screen where it wrapped over
                two lines comes with the terminal's line-break sequence and
                the next line's indent in the middle of it. Terminal control
                sequences and all white space are removed.
  checks it     The cleaned text must look like a token from
                `claude setup-token`, and (unless --no-check, or there is no
                `claude` on this machine) must sign in: one tiny request is
                made with it, in an empty settings directory.

Only then is it written, to `<accounts prefix>/<business>` (mount
`secret`; the prefix as the business's lab names it, from
`data/vault-paths.json`), field `claude_<n>`, on standard input: never as an argument,
never printed, never in a file. What is printed is the field's name and the
token's length. In the same write, the field `claude_<n>_issued` gets the
day the token was made (today, UTC, or `--issued YYYY-MM-DD`): a setup token
lives a year, and the account broker reads this date to tell the shift
doctor when the token expires (docs/shift-doctor.md, "Credentials, from the
broker"). The date is not a secret; it is an argument like the field names.

docs/accounts.md says what happens with it afterwards.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Where the business's secret store keeps its entries, as its lab names them:
# `data/vault-paths.json` (the business's own, never published or copied),
# else a neutral default.
VAULT_PATHS = os.path.join(ROOT, "data", "vault-paths.json")
_PREFIX_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}(/[a-z0-9][a-z0-9_.-]{0,62}){0,7}")


def vault_prefix(kind: str, default: str, path: str = VAULT_PATHS) -> str:
    """The entry prefix `kind` names in `path` (`{"accounts": "<prefix>"}`),
    or `default` when the file or the key is not there. A file that is
    there but malformed stops the script: never a silent other place."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as error:
        raise SystemExit(f"{path} is not readable JSON: {error}")
    if not isinstance(data, dict):
        raise SystemExit(f"{path} is not a JSON object")
    value = data.get(kind, default)
    if not isinstance(value, str) or not _PREFIX_RE.fullmatch(value.strip("/")):
        raise SystemExit(f"{path}: `{kind}` is not an entry prefix")
    return value.strip("/")


MOUNT = "secret"
PATH_PREFIX = vault_prefix("accounts", "fleet/accounts") + "/"
FIELD_PREFIX = "claude_"
ISSUED_SUFFIX = "_issued"
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
BUSINESS_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
# What `claude setup-token` prints: a fixed lead, then letters, digits, "_" and "-".
TOKEN_RE = re.compile(r"sk-ant-oat[0-9]{2}-[A-Za-z0-9_-]{40,400}")

# Terminal control sequences, longest forms first: a CSI sequence (ESC [ …
# final byte), an OSC string (ESC ] … BEL or ESC \), then any two-byte
# sequence (ESC and one character: ESC E is "next line").
_CONTROL_SEQUENCE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[ -~]"
)
_NOT_PRINTABLE_ASCII_RE = re.compile(r"[^!-~]")


def clean(pasted: str) -> str:
    """The token in `pasted`: without terminal control sequences, white
    space or anything else that is not a printable ASCII character."""
    return _NOT_PRINTABLE_ASCII_RE.sub("", _CONTROL_SEQUENCE_RE.sub("", pasted))


def looks_like_a_token(value: str) -> bool:
    return bool(TOKEN_RE.fullmatch(value))


def next_free(fields) -> int:
    """The lowest account number with no field yet."""
    taken = set()
    for name in fields:
        number = name[len(FIELD_PREFIX):]
        if name.startswith(FIELD_PREFIX) and number.isdigit():
            taken.add(int(number))
    number = 1
    while number in taken:
        number += 1
    return number


def signs_in(token: str, run=subprocess.run) -> tuple:
    """(True, "") when one small request made with the token is answered;
    (False, why) when it is not. The token goes to `claude` in its
    environment and is cut out of anything quoted back."""
    with tempfile.TemporaryDirectory(prefix="add-account-") as empty:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": empty, "CLAUDE_CONFIG_DIR": empty,
               "CLAUDE_CODE_OAUTH_TOKEN": token, "TERM": "dumb"}
        try:
            done = run(["claude", "-p", "Reply with the single word: ok", "--model", "haiku", "--output-format", "json"],
                       env=env, cwd=empty, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return False, "no answer within two minutes"
        except OSError as error:
            return False, f"could not run claude: {error.strerror}"
    try:
        result = json.loads(done.stdout)
    except ValueError:
        result = None
    if done.returncode == 0 and isinstance(result, dict) and result.get("is_error") is False:
        return True, ""
    why = str(result.get("result")) if isinstance(result, dict) else (done.stderr or done.stdout or "no output")
    return False, why.replace(token, "<token>").strip()[:300]


def vault_fields(business: str, run=subprocess.run):
    """The names of the fields the business's entry has now; None when
    there is no entry yet. Values are read by `vault` and dropped here."""
    done = run(["vault", "kv", "get", f"-mount={MOUNT}", "-format=json", PATH_PREFIX + business],
               capture_output=True, text=True)
    if done.returncode == 2 and not done.stdout.strip() and "no value found" in done.stderr.lower():
        return None
    if done.returncode != 0:
        raise SystemExit(f"vault could not read the entry (exit {done.returncode}): {done.stderr.strip()[:300]}")
    try:
        data = json.loads(done.stdout)["data"]["data"]
    except (ValueError, KeyError, TypeError):
        raise SystemExit("vault answered with something that is not a key-value entry")
    return sorted(data or {})


def issued_date(value: str | None, today=None) -> str:
    """The day a token was made, `YYYY-MM-DD`: the one given, checked to be a
    real day and not in the future, else today (UTC)."""
    now = today or datetime.now(timezone.utc)
    if value is None:
        return now.strftime("%Y-%m-%d")
    if not DATE_RE.fullmatch(value):
        raise SystemExit("--issued: a day as YYYY-MM-DD")
    try:
        day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise SystemExit("--issued: not a real day") from None
    if day > now:
        raise SystemExit("--issued: a day in the future")
    return value


def store(business: str, number: int, token: str, exists: bool, run=subprocess.run, issued: str = "") -> None:
    """Writes the field, and the day it was made beside it. `put` creates
    the entry; `patch` keeps the other accounts' fields. One write, so the
    two never disagree."""
    argv = ["vault", "kv", "patch" if exists else "put", f"-mount={MOUNT}", PATH_PREFIX + business, f"{FIELD_PREFIX}{number}=-"]
    if issued:
        argv.append(f"{FIELD_PREFIX}{number}{ISSUED_SUFFIX}={issued}")
    done = run(argv, input=token, capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit(f"vault did not store it (exit {done.returncode}): {done.stderr.replace(token, '<token>').strip()[:300]}")


def store_issued(business: str, number: int, issued: str, run=subprocess.run) -> None:
    """Writes only the day a stored token was made (`--only-issued`)."""
    done = run(["vault", "kv", "patch", f"-mount={MOUNT}", PATH_PREFIX + business, f"{FIELD_PREFIX}{number}{ISSUED_SUFFIX}={issued}"],
               capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit(f"vault did not store it (exit {done.returncode}): {done.stderr.strip()[:300]}")


def main(argv=None, ask=getpass.getpass, run=subprocess.run, out=print, today=None) -> int:
    parser = argparse.ArgumentParser(description="Store one Claude account token in the lab's Vault.")
    parser.add_argument("business", help="the business's name, as in business.yml")
    parser.add_argument("number", nargs="?", type=int, help="account number (default: the next free one)")
    parser.add_argument("--no-check", action="store_true", help="store without making a sign-in request")
    parser.add_argument("--issued", metavar="YYYY-MM-DD", help="the day the token was made (default: today, UTC)")
    parser.add_argument("--only-issued", action="store_true",
                        help="ask for no token: record only the day the stored token of <number> was made (needs <number> and --issued)")
    args = parser.parse_args(argv)
    if not BUSINESS_RE.fullmatch(args.business):
        raise SystemExit("business: small letters, digits and hyphens, starting with a letter")
    if args.number is not None and args.number < 1:
        raise SystemExit("number: 1 or higher")
    if shutil.which("vault") is None:
        raise SystemExit("there is no `vault` on this machine")

    issued = issued_date(args.issued, today)
    fields = vault_fields(args.business, run=run)
    if args.only_issued:
        if args.number is None or args.issued is None:
            raise SystemExit("--only-issued needs the account's number and --issued YYYY-MM-DD")
        if f"{FIELD_PREFIX}{args.number}" not in (fields or []):
            raise SystemExit(f"{args.business} has no {FIELD_PREFIX}{args.number} stored. Nothing written.")
        store_issued(args.business, args.number, issued, run=run)
        out(f"stored {args.business} {FIELD_PREFIX}{args.number}{ISSUED_SUFFIX}: {issued}")
        return 0
    number = args.number if args.number is not None else next_free(fields or [])
    field = f"{FIELD_PREFIX}{number}"
    replacing = fields is not None and field in fields

    pasted = ask(f"Token for {args.business} {field} ({'replaces the stored one' if replacing else 'new'}), then Enter: ")
    token = clean(pasted)
    removed = len(pasted) - len(token)
    if not looks_like_a_token(token):
        raise SystemExit(f"that is not a token from `claude setup-token` ({len(token)} characters after cleaning). Nothing stored.")

    if args.no_check:
        checked = "not checked"
    elif shutil.which("claude") is None:
        checked = "not checked (no `claude` on this machine)"
    else:
        ok, why = signs_in(token, run=run)
        if not ok:
            raise SystemExit(f"the token did not sign in: {why}\nNothing stored.")
        checked = "signed in"

    store(args.business, number, token, exists=fields is not None, run=run, issued=issued)
    cleaned = f", {removed} stray character{'s' if removed != 1 else ''} removed" if removed else ""
    out(f"stored {args.business} {field}: {len(token)} characters{cleaned}, {checked}, issued {issued}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
