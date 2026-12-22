'''
packaging/windows/build.py
Author: maymeridian
Description: Builds Echo's Windows app and its installer.
             - The app's folder holds Echo.exe (the window, compiled from Echo.cs with the C#
               compiler that is part of Windows), WebView2's libraries, the embeddable Python
               with Echo and the libraries it uses, the models, Deno (the JavaScript
               runtime yt-dlp needs for YouTube links) and the Microsoft C++ runtime.
             - Echo.iss makes the installer from that folder with Inno Setup 6.
             - Everything comes from a git ref, so the app of any release can be rebuilt;
               --working-tree builds the files as they are now, to try a change.
             - Library versions come from constraints.txt; every other download is checked
               against a pinned SHA-256. The C++ runtime is copied from System32, so the script
               runs on Windows.
             - The output goes to build/: the folder Echo-<version> and the installer
               Echo-<version>-setup.exe.
'''

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from email.parser import Parser
from pathlib import Path

from icon import write_icon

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

# WebView2's .NET libraries, from Microsoft's NuGet package of 2026-12-07. The runtime they
# load is the one installed with Edge, which Windows keeps up to date.
WEBVIEW2_VERSION = "1.0.4402.50"
WEBVIEW2_URL = f"https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/{WEBVIEW2_VERSION}"
WEBVIEW2_SHA256 = "ce932a5fc2e49a050839434eec3d31f8ff0b7cb8e2ffcc79cb541b256f4b1f2b"
WEBVIEW2_FILES = (
    "lib/net462/Microsoft.Web.WebView2.Core.dll",
    "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
    "runtimes/win-x64/native/WebView2Loader.dll",
)

# The model that compares sounds: faster-whisper's conversion of Whisper base.en, at one commit
# of its Hugging Face repository. The folder's name is the one sounds.py looks for.
WHISPER_FOLDER = "whisper-base.en"
WHISPER_COMMIT = "3d3d5dee26484f91867d81cb899cfcf72b96be6c"
WHISPER_URL = f"https://huggingface.co/Systran/faster-whisper-base.en/resolve/{WHISPER_COMMIT}"
WHISPER_SHA256S = {
    "config.json": "f3bc3821e9fc76a27bae538e11ae5b677dcdd352b4600429ce7951d398569aeb",
    "model.bin": "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef",
    "tokenizer.json": "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
    "vocabulary.txt": "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
}

# The C# compiler of .NET Framework 4, on every Windows 10 and 11 computer, and the framework
# libraries Echo.cs uses beyond its defaults.
CSC = Path("Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
FRAMEWORK_LIBRARIES = ("System.Net.Http.dll",)

# Where Inno Setup 6 installs its compiler: for one user, or for all.
INNO_FOLDERS = (
    Path(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6"),
    Path(os.environ.get("ProgramFiles(x86)", ""), "Inno Setup 6"),
)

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

# Parts of the libraries that Echo never loads: the tools onnxruntime converts models with,
# and sherpa-onnx's libraries a second time, with command-line extras. Every folder called
# "tests" goes too (trim). Together they are over a third of the files, and have the longest
# paths, which matter because Windows allows 259 characters with the folder Echo is in.
UNUSED = (
    "Scripts",
    "share",
    "onnxruntime/quantization",
    "onnxruntime/tools",
    "onnxruntime/transformers",
)

# Files copied from the source to the app's folder.
DOCUMENTS = ("CHANGELOG.md", "LICENSE")


# --- DOWNLOADS ---


def digest(path: Path) -> str:
    """Returns the file's SHA-256 as hexadecimal."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url: str, sha256s: str | tuple[str, ...], name: str) -> Path:
    """Downloads `url` to build/downloads/`name` unless a correct copy is there already,
    and returns the file once its SHA-256 is `sha256s`, or one of them."""
    if isinstance(sha256s, str):
        sha256s = (sha256s,)
    path = DOWNLOADS / name
    if not path.exists() or digest(path) not in sha256s:
        DOWNLOADS.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}")
        with urllib.request.urlopen(url) as response, open(path, "wb") as out:
            shutil.copyfileobj(response, out)
    if digest(path) not in sha256s:
        sys.exit(f"{name}: the SHA-256 does not match the pinned value")
    return path


# --- ECHO ---


def run(command: list[str], cwd: Path | None = None) -> None:
    """Runs a command, in the folder `cwd` if given, stopping the build if it fails."""
    print(">", " ".join(command), flush=True)
    subprocess.run(command, check=True, cwd=cwd)


def export(ref: str | None, dest: Path) -> str:
    """Writes the repository's files at `ref` into `dest`, or, when it is None, as they are
    now (the ones git tracks or would add); returns Echo's version there."""
    if ref is None:
        listed = subprocess.run(
            ["git", "-C", str(REPO), "ls-files", "-z", "-co", "--exclude-standard"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout
        for name in filter(None, listed.split("\0")):
            if (REPO / name).is_file():
                (dest / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO / name, dest / name)
    else:
        archive = dest.with_suffix(".zip")
        run(["git", "-C", str(REPO), "archive", "--format=zip", "-o", str(archive), ref])
        unzip(archive, dest)
        archive.unlink()
    init = (dest / "src" / "echo_voice" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', init).group(1)


def install(source: Path, site: Path, constraints: Path, work: Path) -> None:
    """Builds Echo's wheel from `source` and installs it, with its libraries, into `site`,
    together with pip, which the app updates yt-dlp with."""
    # 1. Build the wheel
    pip = [sys.executable, "-m", "pip", "--disable-pip-version-check", "--no-input"]
    run([*pip, "wheel", "--no-deps", "--wheel-dir", str(work), str(source)])
    wheel = next(work.glob("echo_voice-*.whl"))

    # 2. Install it and its libraries: wheels only, and no .pyc files, which would record
    #    this computer's paths (compile_python adds them without)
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


def trim(site: Path) -> None:
    """Removes what Echo never loads from the libraries: UNUSED, and their own tests."""
    for name in UNUSED:
        shutil.rmtree(site / name)
    for folder in [p for p in site.rglob("tests") if p.is_dir()]:
        shutil.rmtree(folder, ignore_errors=True)  # one inside another has gone already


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
    """Returns `text` with Windows line endings, as UTF-8, which every version of Notepad
    reads."""
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def compile_python(python: Path) -> None:
    """Compiles the libraries with the Python they are for, so the first start doesn't have
    to. The .pyc files record paths from the python folder down, not this computer's, and are
    not checked against the sources (pip replaces both when it updates one)."""
    run(
        [
            str(python / "python.exe"),
            "-m",
            "compileall",
            "-q",
            "-j",
            "0",
            "-s",
            str(python),
            "--invalidation-mode",
            "unchecked-hash",
            str(python / "Lib" / "site-packages"),
        ]
    )


def copy_models(source: Path, dest: Path) -> None:
    """Puts the models into `dest`: those that Echo's source names, at the addresses and with
    the SHA-256s it gives, and Whisper."""
    # 1. What the source at the ref asks for: models of one file, and ones packed in an archive
    code = (
        "import json; from echo_voice import clean, diarize, identity, recognise;"
        "print(json.dumps(["
        "[[m.MODEL_NAME, m.MODEL_URL, m.MODEL_SHA256S] for m in (identity, clean)],"
        "[[m.MODEL_FOLDER, m.MODEL_URL, m.ARCHIVE_SHA256S, m.MODEL_SHA256S]"
        " for m in (diarize, recognise)]]))"
    )
    listed = subprocess.run(
        [sys.executable, "-c", code],
        env=os.environ | {"PYTHONPATH": str(source / "src")},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    files, archives = json.loads(listed)
    dest.mkdir(parents=True)
    # 2. The speaker and vocal-separation models
    for name, url, sha256s in files:
        shutil.copy2(fetch(url, tuple(sha256s), name), dest / name)
    # 3. The model that tells people apart and the speech recogniser, each in a folder
    for folder, url, sha256s, wanted in archives:
        (dest / folder).mkdir()
        with tarfile.open(fetch(url, tuple(sha256s), f"{folder}.tar.bz2"), "r:bz2") as packed:
            for member in packed:
                name = Path(member.name).name
                if member.isfile() and name in wanted:
                    with open(dest / folder / name, "wb") as out:
                        shutil.copyfileobj(packed.extractfile(member), out)
        for name, sha256 in wanted.items():
            if digest(dest / folder / name) != sha256:
                sys.exit(f"{folder}/{name}: the SHA-256 does not match the pinned value")
    # 4. Whisper, in a folder of its own
    (dest / WHISPER_FOLDER).mkdir()
    for name, sha256 in WHISPER_SHA256S.items():
        file = fetch(f"{WHISPER_URL}/{name}", sha256, f"{WHISPER_FOLDER}-{name}")
        shutil.copy2(file, dest / WHISPER_FOLDER / name)


# --- ECHO.EXE ---


def build_window(source: Path, folder: Path, work: Path, package: Path, version: str) -> None:
    """Compiles Echo.exe into `folder` from the sources in `source`, with WebView2's libraries
    from the NuGet package beside it."""
    # 1. WebView2's libraries
    with zipfile.ZipFile(package) as z:
        for name in WEBVIEW2_FILES:
            (folder / Path(name).name).write_bytes(z.read(name))

    # 2. The icon, and the version Windows shows in the file's properties
    write_icon(work / "Echo.ico")
    (work / "Version.cs").write_text(
        "using System.Reflection;\n"
        '[assembly: AssemblyTitle("Echo")]\n'
        '[assembly: AssemblyProduct("Echo")]\n'
        '[assembly: AssemblyCompany("maymeridian")]\n'
        '[assembly: AssemblyCopyright("Copyright (c) 2026 May (maymeridian)")]\n'
        f'[assembly: AssemblyVersion("{version}.0")]\n'
        f'[assembly: AssemblyInformationalVersion("{version}")]\n',
        "utf-8",
    )

    # 3. Compile, from inside the work folder so no path of this computer is recorded
    shutil.copy2(source / "Echo.cs", work / "Echo.cs")
    shutil.copy2(source / "Echo.manifest", work / "Echo.manifest")
    references = [folder / Path(name).name for name in WEBVIEW2_FILES if name.startswith("lib/")]
    compiler = Path(os.environ.get("SystemRoot", "C:\\Windows")) / CSC
    run(
        [
            str(compiler),
            "/nologo",
            "/target:winexe",
            "/platform:x64",
            "/optimize+",
            "/warn:4",
            "/warnaserror+",
            "/utf8output",
            "/codepage:65001",
            "/win32icon:Echo.ico",
            "/win32manifest:Echo.manifest",
            *(f"/reference:{name}" for name in FRAMEWORK_LIBRARIES),
            *(f"/reference:{path}" for path in references),
            "/out:Echo.exe",
            "Echo.cs",
            "Version.cs",
        ],
        cwd=work,
    )
    shutil.copy2(work / "Echo.exe", folder / "Echo.exe")
    shutil.copy2(source / "Echo.exe.config", folder / "Echo.exe.config")


def build_installer(source: Path, folder: Path, work: Path, version: str, longest: int) -> Path:
    """Makes the installer from `folder` with Inno Setup, and returns it. `longest`: the
    longest path in the folder, from which the installer knows how deep Echo may be put."""
    compiler = next((f / "ISCC.exe" for f in INNO_FOLDERS if (f / "ISCC.exe").is_file()), None)
    if compiler is None:
        sys.exit("Inno Setup 6 isn't installed: https://jrsoftware.org/isdl.php")
    name = f"Echo-{version}-setup"
    run(
        [
            str(compiler),
            "/Qp",
            f"/O{BUILD}",
            f"/F{name}",
            f"/DVersion={version}",
            f"/DFolder={folder}",
            f"/DLongest={longest}",
            f"/DIcon={work / 'Echo.ico'}",
            str(source / "Echo.iss"),
        ]
    )
    return BUILD / f"{name}.exe"


# --- NOTICES ---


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


def write_notices(source: Path, folder: Path, package: Path, version: str, runtime: str) -> None:
    """Writes THIRD-PARTY-NOTICES.txt: Python, Deno, WebView2's libraries, the C++ runtime (of
    version `runtime`), the models, and every library with its version, licence and the PyPI
    page that holds its source, then Deno's and WebView2's licence texts."""
    with zipfile.ZipFile(package) as z:
        webview2 = z.read("LICENSE.txt").decode("utf-8-sig")
    site = folder / "python" / "Lib" / "site-packages"
    rows = []
    for path in sorted(site.glob("*.dist-info/METADATA")):
        meta = Parser().parsestr(path.read_text(encoding="utf-8"), headersonly=True)
        name, release = meta["Name"], meta["Version"]
        rows.append(f"{name} {release}\n  Licence: {licence(meta)}")
        rows.append(f"  Source: https://pypi.org/project/{name}/{release}/\n")
    text = "\n".join(
        [
            f"Third-party software in the Windows app of Echo {version}",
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
            f"Microsoft Edge WebView2 SDK {WEBVIEW2_VERSION} (*WebView2*.dll)",
            "  Licence: BSD 3-Clause; the text is at the end of this file.",
            f"  Source: https://www.nuget.org/packages/Microsoft.Web.WebView2/{WEBVIEW2_VERSION}",
            "",
            f"Microsoft Visual C++ runtime {runtime} (python\\vcruntime140*.dll, msvcp140*.dll)",
            "  Licence: distributable code under the Microsoft Visual Studio licence terms.",
            "  Source: https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist",
            "",
            "Models (models\\)",
            "  wespeaker_en_voxceleb_resnet34_LM.onnx: the speaker model of WeSpeaker.",
            "    Licence: CC BY 4.0. Source: https://github.com/wenet-e2e/wespeaker",
            "  UVR-MDX-NET-Voc_FT.onnx: the vocal separation model of Ultimate Vocal Remover.",
            "    Licence: none stated for the model file.",
            "    Source: https://github.com/Anjok07/ultimatevocalremovergui",
            "  nemotron-3-diarization: NVIDIA's Nemotron-3-Diarization, converted by the",
            "    sherpa-onnx project.",
            "    Licence: OpenMDW-1.1. Source: https://huggingface.co/nvidia/Nemotron-3-Diarization",
            "  parakeet-tdt-ctc-110m: NVIDIA's Parakeet TDT-CTC 110M, converted by the",
            "    sherpa-onnx project.",
            "    Licence: CC BY 4.0. Source: https://huggingface.co/nvidia/parakeet-tdt_ctc-110m",
            "  whisper-base.en: OpenAI's Whisper base.en, converted by Systran.",
            "    Licence: MIT. Source: https://huggingface.co/Systran/faster-whisper-base.en",
            "",
            "Python libraries (python\\Lib\\site-packages)",
            "Each library's licence files are in its .dist-info folder there. The PyPI page",
            "given for each holds the source of that exact version.",
            "",
            *rows,
            "",
            f"Deno {DENO_VERSION} licence",
            "",
            (source / "deno-LICENSE.md").read_text(encoding="utf-8"),
            "",
            f"Microsoft Edge WebView2 SDK {WEBVIEW2_VERSION} licence",
            "",
            webview2,
        ]
    )
    (folder / "THIRD-PARTY-NOTICES.txt").write_bytes(crlf(text))


# --- CHECKS ---


def check_private(folder: Path) -> None:
    """Stops the build if any file holds this computer's home folder or the repository's
    path, in either slash form and in UTF-8 or UTF-16."""
    needles = set()
    for place in (Path.home(), REPO):
        for form in (str(place), place.as_posix()):
            needles.add(form.lower().encode("utf-8"))
            needles.add(form.lower().encode("utf-16-le"))
    found = []
    for path in folder.rglob("*"):
        if path.is_file():
            data = path.read_bytes().lower()
            if any(needle in data for needle in needles):
                found.append(path)
    if found:
        sys.exit("files that name this computer:\n" + "\n".join(map(str, found)))


# --- MAIN ---


def main() -> int:
    """Builds the app and its installer for the ref given on the command line, and prints
    their sizes, the installer's SHA-256 and the longest path."""
    parser = argparse.ArgumentParser(description="Build Echo's Windows app and its installer.")
    parser.add_argument(
        "ref",
        nargs="?",
        default="HEAD",
        help="the git ref to build (default: HEAD)",
    )
    parser.add_argument(
        "--working-tree",
        action="store_true",
        help="build the files as they are now instead of a ref",
    )
    parser.add_argument(
        "--no-installer",
        action="store_true",
        help="stop once the app's folder is made",
    )
    parser.add_argument(
        "--constraints",
        type=Path,
        help="the library versions to install (default: constraints.txt in the source)",
    )
    args = parser.parse_args()

    # 1. Fetch Python, Deno and WebView2's libraries
    python_zip = fetch(PYTHON_URL, PYTHON_SHA256, f"python-{PYTHON_VERSION}-embed-amd64.zip")
    deno_zip = fetch(DENO_URL, DENO_SHA256, f"deno-{DENO_VERSION}-x86_64-pc-windows-msvc.zip")
    webview2 = fetch(WEBVIEW2_URL, WEBVIEW2_SHA256, f"webview2-{WEBVIEW2_VERSION}.nupkg")

    # 2. Export Echo's source
    work = BUILD / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    version = export(None if args.working_tree else args.ref, work / "source")
    source = work / "source" / "packaging" / "windows"

    # 3. Lay out the app's folder: Python with the C++ runtime, Echo and its libraries; Deno;
    #    the models; Echo.exe; and the documents
    folder = BUILD / f"Echo-{version}"
    shutil.rmtree(folder, ignore_errors=True)
    python = folder / "python"
    unzip(python_zip, python)
    (python / PTH_NAME).write_text(PTH, encoding="ascii")
    runtime = copy_runtime(python)
    unzip(deno_zip, folder / "deno")
    constraints = (args.constraints or source / "constraints.txt").resolve()
    install(work / "source", python / "Lib" / "site-packages", constraints, work)
    trim(python / "Lib" / "site-packages")
    compile_python(python)
    copy_models(work / "source", folder / "models")
    build_window(source, folder, work, webview2, version)
    for name in DOCUMENTS:
        text = (work / "source" / name).read_text(encoding="utf-8")
        (folder / Path(name).with_suffix(".txt")).write_bytes(crlf(text))
    write_notices(source, folder, webview2, version, runtime)

    # 4. Check that nothing in it names this computer
    check_private(folder)

    # 5. Report on the folder, then make the installer and report on that
    files = [p for p in folder.rglob("*") if p.is_file()]
    longest = max(len(str(p.relative_to(folder))) for p in files)
    unpacked = sum(p.stat().st_size for p in files) / 1e6
    print(f"{folder}\n  {len(files)} files, {unpacked:.0f} MB, longest path {longest} characters")
    if not args.no_installer:
        installer = build_installer(source, folder, work, version, longest)
        print(
            f"{installer}\n  {installer.stat().st_size / 1e6:.0f} MB, SHA-256 {digest(installer)}"
        )
    shutil.rmtree(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
