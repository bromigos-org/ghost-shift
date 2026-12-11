"""Write a fleet channel receipt for the public release's verified artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from typing import TypedDict

REPOSITORY = "bromigos-org/ghost-shift"


class Release(TypedDict):
    version: str
    repository: str
    archive_url: str
    archive_sha256: str
    source_commit: str
    images: dict[str, str]


class Channel(TypedDict):
    schema: str
    releases: list[Release]


def catalog(version: str, commit: str, assets: Path) -> Channel:
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version):
        raise ValueError("version must be major.minor.patch")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("source commit must be a full SHA")
    images = {}
    for name in ("broker", "sessions"):
        reference = (assets / f"{name}.ref").read_text().strip()
        if not re.fullmatch(rf"ghcr\.io/{REPOSITORY}/{name}@sha256:[0-9a-f]{{64}}", reference):
            raise ValueError(f"{name} must have an immutable public image reference")
        images[name] = reference
    archive = f"ghost-shift-{version}.tar.gz"
    return {"schema": "bromigos.fleet-channel/v1", "releases": [{
        "version": version, "repository": REPOSITORY,
        "archive_url": f"https://github.com/{REPOSITORY}/releases/download/v{version}/{archive}",
        "archive_sha256": hashlib.sha256((assets / archive).read_bytes()).hexdigest(),
        "source_commit": commit, "images": images,
    }]}


def next_version(latest: str) -> str:
    """The next patch release after the newest tag (`v1.2.3`), or 0.1.0 when
    there is none yet."""
    if not latest:
        return "0.1.0"
    match = re.fullmatch(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", latest)
    if not match:
        raise ValueError("the newest release tag must be vmajor.minor.patch")
    major, minor, patch = (int(part) for part in match.groups())
    return f"{major}.{minor}.{patch + 1}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--next-after", help="print the next patch version after this release tag ('' for none) and stop")
    parser.add_argument("--version")
    parser.add_argument("--commit")
    parser.add_argument("--assets", type=Path)
    args = parser.parse_args()
    if args.next_after is not None:
        print(next_version(args.next_after))
        return
    if not (args.version and args.commit and args.assets):
        parser.error("--version, --commit and --assets are required")
    result = catalog(args.version, args.commit, args.assets)
    with (args.assets / "channel.json").open("x") as handle:
        json.dump(result, handle, indent=2)
        handle.write("\n")


if __name__ == "__main__":
    main()
