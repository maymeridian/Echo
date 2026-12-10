'''
packaging/windows/build.py
Author: maymeridian
Description: Builds Echo's Windows download, a zip that runs without installing anything.
             - The folder holds the embeddable Python, Echo and the libraries it uses, Deno
               (the JavaScript runtime yt-dlp needs for YouTube links), the Microsoft C++
               runtime, pip, Start Echo.bat and Update yt-dlp.bat.
             - Echo is built from a git ref, so the download of any release can be rebuilt.
             - Library versions come from constraints.txt; Python and Deno are checked
               against pinned SHA-256 digests. The C++ runtime is copied from System32, so
               the script runs on Windows.
             - The output goes to build/: the folder Echo-<version> and its zip.
'''

from __future__ import annotations

import argparse
import ctypes
import hashlib
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from email.parser import Parser
from pathlib import Path

# --- SETTINGS ---

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BUILD = REPO / "build"
DOWNLOADS = BUILD / "downloads"

# Python 3.12.10 is the last 3.12 release with Windows binaries. python.org publishes the
# embeddable package's MD5 (fe8ef205f2e9c3ba44d0cf9954e1abd3); the SHA-256 is of that file.
PYTHON_VERSION = "3.12.10"
PYTHON_URL = (
    f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"
)
PYTHON_SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"

# Deno 2.9.8 (2026-10-21); the SHA-256 is the digest GitHub lists for the release asset.
DENO_VERSION = "2.9.8"
DENO_URL = (
    f"https://github.com/denoland/deno/releases/download/v{DENO_VERSION}/"
    "deno-x86_64-pc-windows-msvc.zip"
)
DENO_SHA256 = "cba84b26e0df5ae7f74fc66b86a95b866872a86292ebd84fa1e959927edd93bf"

# The embedded Python's search path: its standard library, its own folder and the
# libraries. "import site" makes it read the libraries' .pth files.
PTH_NAME = "python312._pth"
PTH = "python312.zip\n.\nLib\\site-packages\nimport site\n"

# The wheels pip may choose: those for the embedded CPython 3.12 on 64-bit Windows.
WHEEL_TARGET = [
    "--platform",
    "win_amd64",
    "--python-version",
    "3.12",
    "--implementation",
    "cp",
    "--abi",
    "cp312",
]

# The Microsoft C++ runtime, copied beside python.exe so that onnxruntime, which loads
# msvcp140.dll and msvcp140_1.dll by name, runs on a computer without the Visual C++
# Redistributable. Python ships two of these files; all are replaced by one matching set.
RUNTIME_DLLS = (
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "msvcp140_codecvt_ids.dll",
)

# Files copied from the source at the ref, and from this folder.
SOURCE_FILES = ("README.md", "CHANGELOG.md", "LICENSE")
LAUNCHERS = ("Start Echo.bat", "Update yt-dlp.bat")
README = "Read me.txt"


# --- DOWNLOADS ---


def digest(path: Path) -> str:
    """Returns the file's SHA-256 as hexadecimal."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url: str, sha256: str, name: str) -> Path:
    """Downloads `url` to build/downloads/`name` unless a correct copy is there already,
    and returns the file once its SHA-256 matches `sha256`."""
    path = DOWNLOADS / name
    if not path.exists() or digest(path) != sha256:
        DOWNLOADS.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}")
        with urllib.request.urlopen(url) as response, open(path, "wb") as out:
            shutil.copyfileobj(response, out)
    if digest(path) != sha256:
        sys.exit(f"{name}: the SHA-256 does not match the pinned value")
    return path


# --- ECHO ---


def run(command: list[str]) -> None:
    """Runs a command, stopping the build if it fails."""
    print(">", " ".join(command))
    subprocess.run(command, check=True)


def export(ref: str, dest: Path) -> str:
    """Writes the repository's files at `ref` into `dest`, and returns Echo's version there."""
    archive = dest.with_suffix(".zip")
    run(["git", "-C", str(REPO), "archive", "--format=zip", "-o", str(archive), ref])
    with zipfile.ZipFile(archive) as z:
        z.extractall(dest)
    archive.unlink()
    init = (dest / "src" / "echo_voice" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', init).group(1)


def install(source: Path, site: Path, constraints: Path, work: Path) -> None:
    """Builds Echo's wheel from `source` and installs it, with its libraries, into `site`,
    together with pip, which Update yt-dlp.bat uses."""
    # 1. Build the wheel
    pip = [sys.executable, "-m", "pip", "--disable-pip-version-check", "--no-input"]
    run([*pip, "wheel", "--no-deps", "--wheel-dir", str(work), str(source)])
    wheel = next(work.glob("echo_voice-*.whl"))

    # 2. Install it and its libraries: wheels only, and no .pyc files, which would record
    #    this computer's paths (Python writes them on the first start instead)
    run(
        [
            *pip,
            "install",
            "--target",
            str(site),
            *WHEEL_TARGET,
            "--only-binary=:all:",
            "--no-compile",
            "--no-warn-script-location",
            "--constraint",
            str(constraints),
            str(wheel),
            "pip",
        ]
    )

    # 3. Remove what records this computer: the command launchers, which hold the path of
    #    the Python that ran pip, and the wheel's location
    shutil.rmtree(site / "bin", ignore_errors=True)
    for record in site.glob("*.dist-info/direct_url.json"):
        record.unlink()


# --- FOLDER ---


def unzip(archive: Path, dest: Path) -> None:
    """Extracts `archive` into `dest`."""
    with zipfile.ZipFile(archive) as z:
        z.extractall(dest)


def copy_runtime(dest: Path) -> str:
    """Copies the C++ runtime DLLs from this computer's System32 into `dest`, and returns
    their version, which must be the same for all of them."""
    system = Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32"
    versions = set()
    for name in RUNTIME_DLLS:
        shutil.copy2(system / name, dest / name)
        versions.add(file_version(system / name))
    if len(versions) != 1:
        sys.exit(f"the C++ runtime DLLs in {system} differ in version: {sorted(versions)}")
    return versions.pop()


def file_version(path: Path) -> str:
    """Returns a Windows file's version, as its version resource gives it."""
    size = ctypes.windll.version.GetFileVersionInfoSizeW(str(path), None)
    info = ctypes.create_string_buffer(size)
    ctypes.windll.version.GetFileVersionInfoW(str(path), 0, size, info)
    fixed = ctypes.c_void_p()
    length = ctypes.c_uint()
    ctypes.windll.version.VerQueryValueW(info, "\\", ctypes.byref(fixed), ctypes.byref(length))
    ms, ls = ctypes.cast(fixed, ctypes.POINTER(ctypes.c_uint32))[2:4]
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


def crlf(text: str) -> bytes:
    """Returns `text` with Windows line endings, as UTF-8: cmd.exe needs them in a batch
    file, and older versions of Notepad in a text file."""
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def copy_documents(source: Path, folder: Path, version: str) -> None:
    """Copies the README, changelog and licence from the source, and the batch files and the
    read-me from this folder."""
    for name in SOURCE_FILES:
        shutil.copy2(source / name, folder / name)
    for name in (*LAUNCHERS, README):
        text = (HERE / name).read_text(encoding="utf-8").replace("{version}", version)
        (folder / name).write_bytes(crlf(text))


def licence(meta) -> str:
    """Returns a library's licence as its metadata states it: the SPDX expression, a short
    License field, or the licence classifiers."""
    if meta["License-Expression"]:
        return meta["License-Expression"]
    field = (meta["License"] or "").strip()
    if field and "\n" not in field and len(field) <= 60:
        return field
    classifiers = [
        c.split(" :: ")[-1] for c in meta.get_all("Classifier", []) if c.startswith("License ::")
    ]
    return "; ".join(classifiers) or "see the licence files"


def write_notices(folder: Path, version: str, runtime: str) -> None:
    """Writes THIRD-PARTY-NOTICES.txt: Python, Deno, the C++ runtime (of version `runtime`),
    and every library with its version, licence and the PyPI page that holds its source,
    then Deno's licence text."""
    site = folder / "python" / "Lib" / "site-packages"
    rows = []
    for path in sorted(site.glob("*.dist-info/METADATA")):
        meta = Parser().parsestr(path.read_text(encoding="utf-8"), headersonly=True)
        name, release = meta["Name"], meta["Version"]
        rows.append(f"{name} {release}\n  Licence: {licence(meta)}")
        rows.append(f"  Source: https://pypi.org/project/{name}/{release}/\n")
    text = "\n".join(
        [
            f"Third-party software in the Windows download of Echo {version}",
            "",
            "Echo is released under the MIT licence (LICENSE). This folder also holds the",
            "software below, each under its own licence.",
            "",
            f"Python {PYTHON_VERSION} (python\\)",
            "  Licence: Python Software Foundation License; the text is in python\\LICENSE.txt.",
            "  Source: https://www.python.org/",
            "",
            f"Deno {DENO_VERSION} (deno\\deno.exe)",
            "  Licence: MIT; the text is at the end of this file.",
            f"  Source: https://github.com/denoland/deno/releases/tag/v{DENO_VERSION}",
            "",
            f"Microsoft Visual C++ runtime {runtime} (python\\vcruntime140*.dll, msvcp140*.dll)",
            "  Licence: distributable code under the Microsoft Visual Studio licence terms.",
            "  Source: https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist",
            "",
            "Python libraries (python\\Lib\\site-packages)",
            "Each library's licence files are in its .dist-info folder there. The PyPI page",
            "given for each holds the source of that exact version.",
            "",
            *rows,
            "",
            f"Deno {DENO_VERSION} licence",
            "",
            (HERE / "deno-LICENSE.md").read_text(encoding="utf-8"),
        ]
    )
    (folder / "THIRD-PARTY-NOTICES.txt").write_bytes(crlf(text))


# --- CHECKS AND THE ZIP ---


def check_private(folder: Path) -> None:
    """Stops the build if any file holds this computer's home folder or the repository's
    path, in either slash form and in UTF-8 or UTF-16, or if any compiled .pyc is present."""
    needles = set()
    for place in (Path.home(), REPO):
        for form in (str(place), place.as_posix()):
            needles.add(form.lower().encode("utf-8"))
            needles.add(form.lower().encode("utf-16-le"))
    found = []
    for path in folder.rglob("*"):
        if path.suffix == ".pyc":
            found.append(path)
        elif path.is_file():
            data = path.read_bytes().lower()
            if any(needle in data for needle in needles):
                found.append(path)
    if found:
        sys.exit("files that name this computer:\n" + "\n".join(map(str, found)))


def pack(folder: Path, archive: Path) -> None:
    """Zips `folder` under its own name, in sorted order."""
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(folder.parent).as_posix())


# --- MAIN ---


def main() -> int:
    """Builds the download for the ref given on the command line, and prints its size,
    SHA-256 and longest path."""
    parser = argparse.ArgumentParser(description="Build Echo's Windows download.")
    parser.add_argument(
        "ref",
        nargs="?",
        default="HEAD",
        help="the git ref to build (default: HEAD)",
    )
    parser.add_argument(
        "--constraints",
        type=Path,
        default=HERE / "constraints.txt",
        help="the library versions to install (default: constraints.txt beside this script)",
    )
    args = parser.parse_args()

    # 1. Fetch Python and Deno
    python_zip = fetch(PYTHON_URL, PYTHON_SHA256, f"python-{PYTHON_VERSION}-embed-amd64.zip")
    deno_zip = fetch(DENO_URL, DENO_SHA256, f"deno-{DENO_VERSION}-x86_64-pc-windows-msvc.zip")

    # 2. Export Echo's source at the ref
    work = BUILD / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    version = export(args.ref, work / "source")

    # 3. Lay out the folder: Python with the C++ runtime, Deno, Echo with its libraries, and
    #    the documents
    folder = BUILD / f"Echo-{version}"
    shutil.rmtree(folder, ignore_errors=True)
    unzip(python_zip, folder / "python")
    (folder / "python" / PTH_NAME).write_text(PTH, encoding="ascii")
    runtime = copy_runtime(folder / "python")
    unzip(deno_zip, folder / "deno")
    site = folder / "python" / "Lib" / "site-packages"
    install(work / "source", site, args.constraints.resolve(), work)
    copy_documents(work / "source", folder, version)
    write_notices(folder, version, runtime)
    shutil.rmtree(work)

    # 4. Check that nothing in it names this computer
    check_private(folder)

    # 5. Zip it and report
    archive = BUILD / f"Echo-{version}-windows.zip"
    archive.unlink(missing_ok=True)
    pack(folder, archive)
    files = [p for p in folder.rglob("*") if p.is_file()]
    longest = max(len(p.relative_to(folder.parent).as_posix()) for p in files)
    unpacked = sum(p.stat().st_size for p in files) / 1e6
    zipped = archive.stat().st_size / 1e6
    print(f"{archive}")
    print(f"  {len(files)} files, {unpacked:.0f} MB unpacked, {zipped:.0f} MB zipped")
    print(f"  SHA-256 {digest(archive)}")
    print(f"  longest path inside: {longest} characters")
    return 0


if __name__ == "__main__":
    sys.exit(main())
