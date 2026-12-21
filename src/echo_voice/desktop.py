'''
src/echo_voice/desktop.py
Author: maymeridian
Description: Echo's engine as the Windows app runs it: the server, without a browser or console.
             - Echo.exe (packaging/windows/Echo.cs) starts it, shows its page in a window, and
               holds its standard input open. When the input closes, the window has closed or
               Echo.exe has stopped, and the engine stops too.
             - Voices and takes are in ECHO_DATA, else %LOCALAPPDATA%\\Echo\\data.
             - Recordings being processed are stopped with it and carry on at the next start.
'''

from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path

import uvicorn

from .server import LOCAL_HOSTS, create_app

CLOSE_SECONDS = 2  # for requests under way to finish once the window has closed


def data_dir() -> Path:
    """Where the app keeps voices and takes: ECHO_DATA, else Echo's folder in the
    Windows user's local application data."""
    chosen = os.environ.get("ECHO_DATA")
    if chosen:
        return Path(chosen)
    local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    return Path(local) / "Echo" / "data"


def take_input():
    """Standard input as a stream of its own, with nothing left in its place.

    Libraries look at standard input while Windows loads them, and Windows makes them wait
    for as long as something is reading it. The engine reads it from start to end, to hear
    the window close, so the first take would never be scored: scipy's libraries, loaded
    then, would wait for good."""
    stream = os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0)
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, sys.stdin.fileno())
    os.close(nothing)
    return stream


def serve(port: int, closed) -> None:
    """Run the engine on this port of the local computer until `closed`, a readable
    stream, ends."""
    # 1. The app and its server, on this computer only
    folder = data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    app = create_app(folder, hosts=LOCAL_HOSTS, desktop=True)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            timeout_graceful_shutdown=CLOSE_SECONDS,
        )
    )

    # 2. A thread that waits for the window to close
    def wait_for_the_window() -> None:
        """Read until the stream ends, then stop the recordings' jobs and the server."""
        while closed.read(1):
            pass
        app.state.stop_jobs()
        server.should_exit = True

    threading.Thread(target=wait_for_the_window, daemon=True, name="window").start()

    # 3. Serve until then
    server.run()


def main(argv: list[str] | None = None) -> int:
    """Run the engine; returns the exit code."""
    parser = argparse.ArgumentParser(prog="echo_voice.desktop", description="Echo's engine.")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    serve(args.port, take_input())
    return 0


if __name__ == "__main__":
    code = main()
    # A take being scored runs on a thread Python would wait for; the window is gone, so
    # nothing would show its result.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
