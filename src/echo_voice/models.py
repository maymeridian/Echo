'''
src/echo_voice/models.py
Author: maymeridian
Description: Finds Echo's model files: the ones installed with the app, else downloads.
             - The Windows app brings its models, in the folder ECHO_MODELS names. Their
               SHA-256s are checked when the app is built.
             - Otherwise a file is downloaded once into the cache and checked against pinned
               SHA-256s. The cache is ~/.cache/echo, or the folder ECHO_CACHE names; models go
               in its models folder.
'''

from __future__ import annotations

import hashlib
import os
import secrets
import sys
import tarfile
import tempfile
import urllib.request
from http.client import HTTPException
from pathlib import Path
from typing import BinaryIO

TIMEOUT = 60  # s to wait on the server before giving up
CHUNK = 1 << 20  # bytes read and hashed at a time: 1 MB


class ModelError(RuntimeError):
    """A model file can't be had; the message is safe to show the user."""


def cache_dir() -> Path:
    """Where downloads are kept: ECHO_CACHE, or ~/.cache/echo."""
    return Path(os.environ.get("ECHO_CACHE") or Path.home() / ".cache" / "echo")


def installed(name: str) -> Path | None:
    """The model file or folder called `name` that came with the app (ECHO_MODELS), or
    None when there is none."""
    folder = os.environ.get("ECHO_MODELS")
    if not folder:
        return None
    path = Path(folder) / name
    return path if path.exists() else None


def fetch(name: str, url: str, digests: tuple[str, ...], what: str) -> Path:
    """Path to a model file: the installed one, else downloaded the first time.

    `digests` are the SHA-256s the download may have: a publisher can replace a file with
    one that differs only in its metadata. `what` says which model it is in the message
    shown while it downloads."""
    # 1. The file that came with the app, or an earlier download.
    if (own := installed(name)) is not None:
        return own
    path = cache_dir() / "models" / name
    if path.is_file():
        return path
    # 2. A download, under a name of its own until it is complete and checked.
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{os.getpid()}-{secrets.token_hex(4)}.part")
    try:
        _download(url, partial, digests, what)
        _move(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    return path


def fetch_from_archive(
    folder: str,
    url: str,
    archive_digests: tuple[str, ...],
    digests: dict[str, str],
    what: str,
) -> Path:
    """Like `fetch`, for a model that is published in a .tar.bz2 archive: the folder called
    `folder`, with the files of the archive that `digests` names, each with its SHA-256. The
    archive is checked against `archive_digests` first."""
    # 1. The folder that came with the app, or an earlier download.
    if (own := installed(folder)) is not None:
        return own
    home = cache_dir() / "models" / folder
    if all((home / name).is_file() for name in digests):
        return home
    # 2. The archive, then the files wanted from it, each moved into place once it is checked.
    home.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home, prefix="download-") as work:
        archive = Path(work) / "archive"
        _download(url, archive, archive_digests, what)
        with tarfile.open(archive, "r:bz2") as packed:
            for member in packed:
                name = Path(member.name).name
                if member.isfile() and name in digests:
                    _copy(packed.extractfile(member), Path(work) / name, (digests[name],), name)
        for name in digests:
            if not (Path(work) / name).is_file():
                raise ModelError(f"The downloaded archive has no {name} in it.")
        for name in digests:
            _move(Path(work) / name, home / name)
    return home


def _move(partial: Path, path: Path) -> None:
    """Put a finished download in its place. The server and a recording's job can fetch the
    same model at once, each into a file of its own; the second then finds it there."""
    try:
        partial.replace(path)
    except PermissionError:  # Windows: the other download got there first and is in use
        if not path.is_file():
            raise


def _download(url: str, path: Path, digests: tuple[str, ...], what: str) -> None:
    """Download a file to `path`; a ModelError if it can't be had or isn't the one expected."""
    name = url.rsplit("/", 1)[-1]
    print(f"Downloading {what} ({name})...", file=sys.stderr, flush=True)
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as response:
            _copy(response, path, digests, name)
    except (OSError, HTTPException) as exc:  # no connection, or it broke off
        raise ModelError(
            f"Couldn't download {what}. Check the internet connection and try again."
        ) from exc


def _copy(source: BinaryIO, path: Path, digests: tuple[str, ...], name: str) -> None:
    """Write everything `source` holds to `path`; a ModelError if its SHA-256 isn't one of
    `digests`."""
    digest = hashlib.sha256()
    with open(path, "wb") as out:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() not in digests:
        raise ModelError(f"The downloaded {name} doesn't match its expected hash.")
