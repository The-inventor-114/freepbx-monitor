"""Launch the loopback backend and a separate synthetic collector."""

import argparse
import http.client
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["normal", "ami-outage", "offline", "partial"],
                        default="normal")
    args = parser.parse_args()
    # Refuse an occupied port instead of sending a new secret to an existing listener.
    with socket.socket() as check:
        check.bind(("127.0.0.1", 8765))
    environment = {**os.environ, "PANEL_INGEST_TOKEN": secrets.token_urlsafe(32)}
    processes = []
    cwd = Path(__file__).resolve().parent
    options = {"env": environment, "cwd": cwd}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        processes.append(subprocess.Popen([sys.executable, "-m", "backend"], **options))
        for _ in range(100):
            if processes[0].poll() is not None:
                raise RuntimeError("Backend exited before startup")
            connection = http.client.HTTPConnection("127.0.0.1", 8765, timeout=1)
            try:
                connection.request("GET", "/api/overview")
                if connection.getresponse().status == 200:
                    break
            except OSError:
                pass
            finally:
                connection.close()
            time.sleep(.1)
        else:
            raise RuntimeError("Backend startup timed out")
        processes.append(subprocess.Popen(
            [sys.executable, "-m", "collector.demo", "--scenario", args.scenario], **options))
        print("Demo: http://127.0.0.1:8765 — Ctrl+C stops both processes", flush=True)
        while all(process.poll() is None for process in processes):
            time.sleep(.5)
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
