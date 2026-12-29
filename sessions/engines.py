"""The diagram engines (sessions/diagram.py), fetched by checksum: the image's build stage and the tests on CI run
this, so both use the same releases, each file checked against its SHA-256 before anything is unpacked.

    python3 sessions/engines.py <folder>      writes <folder>/d2 and <folder>/mmdflux

d2 (MPL-2.0, github.com/d2lang/d2): lays D2 out with ELK, one static Go binary. mmdflux (MIT,
github.com/kevinswiber/mmdflux): reads Mermaid into its MMDS layout, which diagram.py writes as D2. To bump one:
take the release's tarball and the SHA-256 from its own checksums file, check the file you downloaded matches, and
change its address in sessions/Dockerfile too. D2_FROM and MMDFLUX_FROM name another place to take it from, checked the same.
Standard library only.
"""
from __future__ import annotations

import hashlib
import io
import os
import sys
import tarfile
import urllib.request

ENGINES = {
    "d2": ("https://github.com/d2lang/d2/releases/download/v0.10.1/d2-v0.10.1-linux-amd64.tar.gz",
           "4a1660ec19c85ff359e7345524f4707bd9884fd891daeea656f5ff8640956403", "d2-v0.10.1/bin/d2"),
    "mmdflux": ("https://github.com/kevinswiber/mmdflux/releases/download/mmdflux-v2.6.1/mmdflux-v2.6.1-linux-x86_64.tar.gz",
                "e83ff7efb3c739b20fa66f1a829cf00d95a58faf744c5584ff921d929226ba91", "mmdflux"),
}


def fetch(folder: str) -> None:
    os.makedirs(folder, exist_ok=True)
    for name, (url, sha256, member) in ENGINES.items():
        with urllib.request.urlopen(os.environ.get(f"{name.upper()}_FROM") or url, timeout=120) as answer:  # noqa: S310 - a pinned https release, checked below
            data = answer.read()
        got = hashlib.sha256(data).hexdigest()
        if got != sha256:
            raise SystemExit(f"{name}: SHA-256 {got} is not the pinned {sha256}")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            entry = archive.getmember(member)
            if not entry.isfile():
                raise SystemExit(f"{name}: {member} is not a file in its release")
            body = archive.extractfile(entry).read()
        path = os.path.join(folder, name)
        with open(path, "wb") as out:
            out.write(body)
        os.chmod(path, 0o755)
        print(f"{name}: {len(body)} bytes, release checked")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    fetch(sys.argv[1])
