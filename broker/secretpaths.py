"""Paths never read for anyone, whatever a ticket or a question names: the
shapes of a secret's file (docs/security.md, "Paths never read"). One list,
standard library only, for the broker's reads for the lead (broker.py
`LeadPort.basis`) and for any check that wants it later.

A file encrypted at rest with sops (`*.sops.*`) is not a secret's shape: it
is read like any other file.
"""

from __future__ import annotations

import re

__all__ = ["SECRET_PATH_RE", "secret_shaped"]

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
