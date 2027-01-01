"""Which changed paths ask for the second reviewer (`review.high_risk_paths`
and RESERVED; docs/how-it-works.md, "The reviewers").

Two things a path pattern gets wrong, with
`review.second_skips_docs_and_new_tests` on:

- Text that steers the ghosts or the system is high-risk whatever folder it
  is in and whatever its name matches: company rules, prompts, schedules,
  skills, decisions, AGENTS.md and the business's own files.
- A document, or a test file the change adds, is not high-risk because its
  path has `session` or `helm` in it. A new test counts again as soon as the
  same change touches what tests or CI run on: a helper, a fixture, a
  test-runner setting or a CI file.

Neither holds for a RESERVED file: `db/001.test.sql` is SQL first, and what
may not start by itself gets the second reviewer without exception.

An edited, moved or removed test always counts. Pure; standard library only."""

from __future__ import annotations

import re

from . import globs
from .protected import is_test_config, is_test_path
from .sanitizer import steering_path

# What credentials and keys are called, and the folders they live in: never in a kept workspace either (workspacekeep.py).
# Here, as the forge's merge line runs this file with nothing but what main closes (reviewsowed.py).
SECRET_GLOBS = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "id_rsa*", "id_ed25519*", "id_ecdsa*",
                "credentials.json", "credentials", "*credentials*.json", "service-account*.json", "kubeconfig", "*.kubeconfig", ".npmrc", ".pypirc",
                ".netrc", ".git-credentials", "secrets.y*ml", "*.tfstate", "*.tfstate.*", "auth.json", "token.json")
SECRET_DIRS = (".ssh", ".gnupg", ".aws", ".docker", ".kube", ".config/gcloud")

# High-risk for every business, listed in its business.yml or not: who owns
# what, the licence, CI and SQL; payments, secrets, access rights, keys,
# Terraform and migrations. The one list for both places: work on such a file
# does not start by itself (policy.py `ask_path`), and a change to one gets
# the second reviewer (`risky`). Until 2026-12-22 the second place had
# only business.yml's list, so a `.sql` file or `secrets.py` could merge on
# one review.
RESERVED = ("CODEOWNERS", "LICENSE*", "LICENCE*", "COPYING*", "NOTICE*", "*.sql",
            # Every folder a forge takes workflows from: Forgejo reads only the first there is of
            # .forgejo, .gitea and .github, so a file in one can switch another off. The bare names: a link or submodule in its place.
            ".github/**", ".forgejo/**", ".gitea/**", ".github", ".forgejo", ".gitea",
            "*payment*", "*billing*", "*stripe*", "*secret*", "*credential*", "*vault*", "**/policies/**", "**/iam/**", "*permission*", "**/roles/**",
            "iam*", "*-iam*", "*rbac*",
            "acl*", "*-acl*", "*_acl*", "*.acl", "*.rules", "*migrations*", "**/migrate/**",
            "*passwords*", "*passwd*", "id_rsa*", "id_ed25519*", "id_dsa*", "*.pem", "*.key", ".env*",
            "*access*polic*", "*.tf", "*.tf.json", "*.tfvars", "*.tfvars.json", "*.tfstate*", "*terraform*",
            *SECRET_GLOBS, *(f"**/{folder}/**" for folder in SECRET_DIRS))

# Folders whose text a ghost or the system follows, at any depth.
_STEERING_FOLDER = re.compile(r"(^|/)(prompts?|schedules?|skills?|rules|house-rules|polic(y|ies)|decisions|standing-orders|instructions)/", re.I)
# Text files that say so by name, at any depth.
_STEERING_TEXT = re.compile(r"(^|/)[^/]*(rules?|polic(y|ies)|prompts?|skills?|agents|claude|gemini|instructions?|standing-(decisions|orders))[^/]*\.(md|mdx|txt|ya?ml|toml)$", re.I)
# The business's own files, which every ghost and job reads (scripts/engine.py BUSINESS_TOP).
_BUSINESS = frozenset(("business.yml", "policy.yml", "projects.yml", "security.yml", "goals.md", "tracker.md", "desk.yml", "ghosts.yml", "review-rules.yml",
                       "standing-decisions.yml", "ghost-companies.json"))
_DOCUMENT = re.compile(r"(^|/)docs/([^/]+/)*[^/]+\.md$", re.I)
_TEST_FILE = re.compile(r"(^|/)test_[^/]+\.py$|[^/][._-](test|spec)\.[A-Za-z0-9]+$|[a-z0-9]Tests?\.(java|kt|cs|swift|scala|groovy)$")
_CI = re.compile(r"(^|/)(\.github|\.forgejo|\.gitea|\.gitlab|ci)/|(^|/)(\.gitlab-ci\.ya?ml|Makefile|Justfile|noxfile\.py)$", re.I)


def steers(path: str) -> bool:
    """Does this file tell ghosts or the system what to do?"""
    return (steering_path(path) or path.rsplit("/", 1)[-1].lower() in _BUSINESS or bool(_STEERING_FOLDER.search(path)) or bool(_STEERING_TEXT.search(path)))


def test_file(path: str) -> bool:
    """A file of tests itself, by its name; never what tests share."""
    return bool(_TEST_FILE.search(path)) and not is_test_config(path)


def supports_tests(path: str) -> bool:
    """What tests or CI run on: a helper, a fixture, a runner's setting, a CI file."""
    return is_test_config(path) or bool(_CI.search(path)) or (is_test_path(path) and not test_file(path))


def new_files(changes) -> list:
    """The files a change adds, from its (status, path) pairs (git's `A`/`D`
    or GitHub's `added`/`removed`). None count when it also removes a test:
    git lists a moved test as one removed and one added."""
    changes = [(str(status or "").lower()[:1], path) for status, path in changes if path]
    if any(status in ("d", "r") and is_test_path(path) for status, path in changes):
        return []
    return [path for status, path in changes if status == "a"]


def reserved(path: str) -> bool:
    """Is this a file no business can leave out (RESERVED)?"""
    return any(globs.match_any_segment(pattern, path, ignore_case=True) for pattern in RESERVED)


def risky(cfg, paths, added=()) -> list:
    """The changed `paths` that ask for the second reviewer, in order.
    `added`: the ones the change adds (`new_files`). Of a renamed file the
    caller gives both names."""
    paths, added = list(paths), frozenset(added)
    if not cfg.review_second_skips_plain:
        return [p for p in paths if cfg.high_risk(p) or reserved(p)]
    shared = any(supports_tests(p) for p in paths)
    out = []
    for path in paths:
        if steers(path) or reserved(path):
            out.append(path)
        elif not cfg.high_risk(path) or _DOCUMENT.search(path):
            continue
        elif path in added and test_file(path) and not shared:
            continue
        else:
            out.append(path)
    return out
