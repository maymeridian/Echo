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
import urllib.request
from http.client import HTTPException
from pathlib import Path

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
    # 1. Already here
    if (own := installed(name)) is not None:
        return own
    path = cache_dir() / "models" / name
    if path.is_file():
        return path

    # 2. Download into a name of its own, so the server and a recording's job
    #    fetching the same model at once don't write into one file
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{os.getpid()}-{secrets.token_hex(4)}.part")
    print(f"Downloading {what} ({name})...", file=sys.stderr, flush=True)
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as response, open(partial, "wb") as out:
            while chunk := response.read(CHUNK):
                digest.update(chunk)
                out.write(chunk)

        # 3. Check it, and move it into place
        if digest.hexdigest() not in digests:
            raise ModelError(f"The downloaded {name} doesn't match its expected hash.")
        try:
            partial.replace(path)
        except PermissionError:  # Windows: the other download got there first and is in use
            if not path.is_file():
                raise
    except (OSError, HTTPException) as exc:  # no connection, or it broke off
        raise ModelError(
            f"Couldn't download {what}. Check the internet connection and try again."
        ) from exc
    finally:
        partial.unlink(missing_ok=True)
    return path
