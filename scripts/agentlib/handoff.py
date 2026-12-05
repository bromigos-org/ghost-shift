"""Moving work between jobs as artifacts.

Each workflow that runs a model is split into jobs that do not share a
machine: a job with GitHub credentials prepares files, the model's job (which
holds a Claude token and nothing else) works on them, and a third job with
GitHub credentials takes the result. The only thing that crosses is a tar
file.

Two directions, two levels of trust:
  * into the model's job: packed by our own code, unpacked as is;
  * out of the model's job: untrusted. Only named, regular files under a size
    cap are taken; everything else in the archive is ignored. Nothing from it
    is ever executed.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tarfile

__all__ = ["tree_size", "pack", "unpack", "take", "sha256", "unpack_verified"]


def tree_size(path: str) -> int:
    """Bytes under `path`, without following symlinks."""
    total = 0
    for directory, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(directory, name)).st_size
            except OSError:
                pass
    return total


def pack(source_dir: str, tar_path: str) -> int:
    """Tar a directory (uncompressed; git objects are compressed already).
    Returns the archive's size."""
    subprocess.run(["tar", "-cf", tar_path, "-C", source_dir, "."], check=True)
    return os.path.getsize(tar_path)


def unpack(tar_path: str, dest: str) -> None:
    """Unpack an archive made by `pack` in a job of ours."""
    os.makedirs(dest, exist_ok=True)
    subprocess.run(["tar", "-xf", tar_path, "-C", dest], check=True)


def take(tar_path: str, dest: str, allowed: dict[str, int], max_archive_bytes: int) -> dict[str, str]:
    """Take named files out of an UNTRUSTED archive.

    `allowed` maps a file name to its size cap. A member is taken only if it
    is a regular file, sits at the top of the archive under exactly one of
    those names, and fits its cap. Returns {name: path}; a missing or
    unreadable archive gives an empty result.
    """
    taken: dict[str, str] = {}
    try:
        if not os.path.isfile(tar_path) or os.path.getsize(tar_path) > max_archive_bytes:
            return taken
        os.makedirs(dest, exist_ok=True)
        with tarfile.open(tar_path, "r:") as archive:
            for member in archive:
                name = member.name[2:] if member.name.startswith("./") else member.name
                if not member.isreg() or name not in allowed or name in taken:
                    continue
                if member.size > allowed[name]:
                    continue
                source = archive.extractfile(member)
                if source is None:
                    continue
                target = os.path.join(dest, name)
                with source, open(target, "wb") as out:
                    remaining = member.size
                    while remaining > 0:
                        chunk = source.read(min(1 << 20, remaining))
                        if not chunk:
                            break
                        out.write(chunk)
                        remaining -= len(chunk)
                taken[name] = target
    except (tarfile.TarError, OSError, EOFError):
        return taken
    return taken


def holds(tar_path: str, name: str) -> bool:
    """Does an UNTRUSTED archive hold a regular file of this name? Only the
    member list is read; False when it cannot be read."""
    try:
        with tarfile.open(tar_path, "r:") as archive:
            for member in archive:
                found = member.name[2:] if member.name.startswith("./") else member.name
                if found == name and member.isreg():
                    return True
    except (OSError, tarfile.TarError):
        return False
    return False


def sha256(path: str) -> str:
    """The SHA-256 of a file, or '' if it cannot be read."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def unpack_verified(tar_path: str, expected_sha256: str, dest: str) -> bool:
    """Unpack an archive from a job of ours, but only if it is byte for byte
    the one that job announced. An artifact is fetched by its id and checked
    against this hash before anything in it is read: a file with the right
    name is not enough."""
    if not re.match(r"^[0-9a-f]{64}$", expected_sha256 or "") or sha256(tar_path) != expected_sha256:
        return False
    unpack(tar_path, dest)
    return True
