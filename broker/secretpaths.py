"""Paths never read for anyone, whatever a ticket or a question names: the
shapes of a secret's file (docs/security.md, "Paths never read"). One list,
standard library only, for the broker's reads for the lead (broker.py
`LeadPort.basis`) and for any check that wants it later.

A file encrypted at rest with sops (`*.sops.*`) is not a secret's shape: it
is read like any other file.
"""

from __future__ import annotations

import re

__all__ = ["SECRET_PATH_RE", "secret_shaped", "secret_titled", "closed_folder", "call_note", "call_folder"]

SECRET_PATH_RE = re.compile(
    r"(?i)(^|/)("
    r"\.env(\..*)?|\.envrc"
    r"|[^/]*\.(pem|key|p12|pfx|jks|keystore|kdbx|asc|gpg|tfstate|tfstate\.backup|tfvars)"
    r"|id_(rsa|dsa|ecdsa|ed25519)[^/]*"
    r"|\.npmrc|\.pypirc|\.netrc|\.git-credentials|\.dockercfg"
    r"|credentials[^/]*|secrets?\.[^/]*|kubeconfig[^/]*"
    r")$"
    r"|(^|/)(\.ssh|\.aws|\.gnupg|\.docker|\.kube)/"
)


def secret_shaped(path: str) -> bool:
    """Is `path` (relative, `/`-separated) shaped like a secret's file?"""
    if not isinstance(path, str):
        return True
    name = path.rsplit("/", 1)[-1]
    if ".sops." in name:
        return False
    return bool(SECRET_PATH_RE.search(path))


# A file in a company's Drive is named by people, not by a tool: a copy says
# so ("Copy of secrets.yml", "secrets (1).yml", "secrets copy.yml"), a
# downloaded key keeps its vendor's name, and a list of passwords is called one.
_COPY_OF_RE = re.compile(r"(?i)^(?:copy of\s+)+")
_COPY_MARK_RE = re.compile(r"(?i)(?:\s*\([0-9]{1,3}\)|\s+(?:-\s+)?copy(?:\s+[0-9]{1,3})?)+(?=(?:\.[A-Za-z0-9.]{1,20})?$)")
SECRET_TITLE_RE = re.compile(
    r"(?i)^("
    r"client_secret[^/]*\.json|service[-_ ]?account[^/]*\.json|[^/]*-firebase-adminsdk-[^/]*\.json"
    r"|[^/]*[-_. ]secrets?\.(ya?ml|json|txt|env|toml|ini)"
    r"|(my |our |the |all |admin |company )?(passwords?|passcodes?|logins?|(recovery|backup)[ _-]?codes?|api[ _-]?keys?)(\.[a-z0-9]{1,5})?"
    r")$"
)


def secret_titled(title: str) -> bool:
    """Is a Drive file's title shaped like a credential file's? `secret_shaped`
    of the title, and of the title without a copy's marks, and the names
    people give such files. By name only: a secret kept in a file with an
    ordinary name is not seen here."""
    if not isinstance(title, str):
        return True
    title = " ".join(title.split())
    plain = _COPY_MARK_RE.sub("", _COPY_OF_RE.sub("", title)).strip()
    return any(secret_shaped(t) or bool(SECRET_TITLE_RE.fullmatch(t)) for t in {title, plain})


# A Drive folder people named as not for everyone ("Founders only - never
# send"): closed to every ghost, tool and job until a founder opens it
# (docs/google.md, "Folders closed by their name"). One word alone
# ("Private") closes a folder only when it is the whole name.
CLOSED_PHRASE_RE = re.compile(
    r"(?i)(\b(founders?|owners?|partners?|directors?|board)(['\u2019]s|s['\u2019])?[\s_-]+only\b|\bnever[\s_-]+(send|share|forward)\b"
    r"|\b(do[\s_-]+not|don['\u2019]?t)[\s_-]+(share|read|open|forward)\b)")
CLOSED_NAME_RE = re.compile(r"(?i)^\W*(strictly\s+)?(private|confidential|personal)(\s+(files?|folder|documents?|docs))?\W*$")


def closed_folder(name) -> bool:
    """Does a folder's name say it is not for everyone?"""
    return isinstance(name, str) and bool(CLOSED_PHRASE_RE.search(name) or CLOSED_NAME_RE.fullmatch(name.strip()))


# What Meet and Google Calendar write about a call, by the names they give it.
CALL_NOTE_RE = re.compile(r"(?i)(\bnotes by gemini\b|\bgemini notes\b|\btranscript\b|^notes - |\s-\s(recording|chat)(\s+[0-9]+)?(\.[a-z0-9]{2,4})?$)")


def call_note(name) -> bool:
    """Is a Drive file a call's notes, transcript, recording or chat, by its name?"""
    return isinstance(name, str) and bool(CALL_NOTE_RE.search(name.strip()))


# The folder Meet keeps a call's files in: "<title> - 2026/11/29 13:06 HST", and "<title> (recurring)" for a series.
CALL_FOLDER_RE = re.compile(r"(?i)(\s-\s20[0-9]{2}/[0-9]{2}/[0-9]{2}\s+[0-9]{1,2}:[0-9]{2}(\s+[A-Z]{2,5}|\s+(GMT|UTC)?[+-][0-9:]{1,5})?|\s\(recurring\))$")


def call_folder(name) -> bool:
    """Is a Drive folder one Meet named after a call? Its name is the call's title and time."""
    return isinstance(name, str) and bool(CALL_FOLDER_RE.search(name.strip()))
