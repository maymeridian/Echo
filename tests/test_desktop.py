'''
tests/test_desktop.py
Author: maymeridian
Description: The engine as the Windows app runs it: started as a process, stopped by closing
             its standard input.
'''

import os
import socket
import subprocess
import sys
import time

import httpx
import pytest
from synth import ARCTIC


def free_port() -> int:
    """A port nothing is listening on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def engine(tmp_path):
    """The engine running on an empty data folder: its process and its address."""
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, "-m", "echo_voice.desktop", "--port", str(port)],
        env=os.environ | {"ECHO_DATA": str(tmp_path / "data")},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    address = f"http://127.0.0.1:{port}"
    deadline = time.time() + 60
    while True:
        try:
            httpx.get(f"{address}/api/config", timeout=2)
            break
        except httpx.TransportError:
            assert process.poll() is None, process.stdout.read()
            assert time.time() < deadline
            time.sleep(0.1)
    yield process, address
    if process.poll() is None:
        process.kill()


def test_the_engine_scores_a_take_and_stops_with_the_window(engine, tmp_path):
    """The engine says it is in the app, keeps its data where it is told, scores a take while
    it listens for the window to close, and stops within a few seconds of its input closing,
    even with a connection still open."""
    process, address = engine
    with httpx.Client(base_url=address) as client:
        assert client.get("/api/config").json()["desktop"] is True
        assert client.get("/").status_code == 200
        # The first take loads most of the libraries, some of which look at standard input.
        line, take = (ARCTIC / f"{who}_arctic_a0001.wav" for who in ("bdl", "rms"))
        added = client.post("/api/targets", content=line.read_bytes(), timeout=120).json()
        takes = f"/api/targets/{added['id']}/takes"
        assert client.post(takes, content=take.read_bytes(), timeout=60).status_code == 201
        assert len(list((tmp_path / "data" / "voices").iterdir())) == 1
        process.stdin.close()
        assert process.wait(timeout=10) == 0
    assert process.stdout.read() == b""  # nothing to put in the log


# What Firefox does: it has Windows load the DLLs in System32 before those that come with a
# program, which holds for the programs it starts, and for those they start.
LIKE_FIREFOX = """
import ctypes, subprocess, sys
IMAGE_LOAD, PREFER = 10, ctypes.c_uint32(4)  # ProcessImageLoadPolicy, PreferSystem32Images
assert ctypes.windll.kernel32.SetProcessMitigationPolicy(IMAGE_LOAD, ctypes.byref(PREFER), 4)
sys.exit(subprocess.run([sys.executable, "-c", *sys.argv[1:]]).returncode)
"""
SEPARATE = """
import sys
from echo_voice.analysis import load
from echo_voice.clean import vocals
print(len(vocals(load(sys.argv[1]))))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has the setting")
def test_a_clip_is_separated_when_echo_is_opened_through_firefox():
    """The separator gets the onnxruntime.dll that comes with it, not the older one in
    Windows 11's System32, which it crashes with."""
    clip = str(ARCTIC / "bdl_arctic_a0001.wav")
    run = [sys.executable, "-c", LIKE_FIREFOX, SEPARATE, clip]
    done = subprocess.run(run, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert int(done.stdout) > 0


def test_the_data_folder_is_the_apps_unless_one_is_chosen(monkeypatch, tmp_path):
    """Voices and takes go to ECHO_DATA, else to Echo's folder in the local application data."""
    from echo_voice.desktop import data_dir

    monkeypatch.setenv("ECHO_DATA", str(tmp_path))
    assert data_dir() == tmp_path
    monkeypatch.delenv("ECHO_DATA")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert data_dir() == tmp_path / "Local" / "Echo" / "data"
