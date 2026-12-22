"""Leonida Studio as a desktop app.

Starts the editor's local server in the background (no console window), opens the
editor in its own app window (Microsoft Edge app mode: no tabs, no address bar), and
stops the server again when that window is closed. Started by the "Leonida Studio"
shortcuts; run with pythonw.exe so no console shows.
"""
import ctypes
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

APP = Path(__file__).resolve().parent
PORT = int(os.environ.get("LEONIDA_PORT", "8765"))


def data_dir() -> Path:
    if os.environ.get("LEONIDA_DATA"):
        return Path(os.environ["LEONIDA_DATA"])
    root = APP.parent
    if not (APP / "installed.txt").exists() and (root / "designs").is_dir() and (root / "catalogue").is_dir():
        return root
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Leonida Studio"


DATA = data_dir()
DATA.mkdir(parents=True, exist_ok=True)
URL = f"http://127.0.0.1:{PORT}/"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


def alert(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "Leonida Studio", 0x10)


def server_up() -> bool:
    try:
        with urllib.request.urlopen(URL + "api/state", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def find_edge() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.environ.get("LOCALAPPDATA")):
        if base:
            exe = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if exe.exists():
                return str(exe)
    return None


def main() -> None:
    server = None
    if not server_up():
        py = next((p for p in (APP.parent / "runtime" / "python.exe", APP / "runtime" / "python.exe", APP / "venv" / "Scripts" / "python.exe") if p.exists()),
                  Path(sys.executable).with_name("python.exe"))
        log = open(DATA / "server.log", "w", encoding="utf-8")
        server = subprocess.Popen([str(py), "server.py", "--no-browser"], cwd=APP,
                                  stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        for _ in range(60):
            if server_up():
                break
            if server.poll() is not None:
                alert(f"Leonida Studio could not start. Details are in {DATA / 'server.log'}.")
                return
            time.sleep(0.5)
        else:
            alert(f"Leonida Studio did not answer in 30 seconds. Details are in {DATA / 'server.log'}.")
            stop(server)
            return

    edge = find_edge()
    if not edge:
        os.startfile(URL)  # no Edge: fall back to the default browser and leave the server running
        return
    # A profile folder of its own makes this a separate Edge process that lasts as long as
    # the app window, so closing the window is how the app ends.
    window = subprocess.Popen([edge, f"--app={URL}", f"--user-data-dir={DATA / 'app-window'}",
                               "--window-size=1560,980", "--force-dark-mode", "--no-first-run",
                               "--no-default-browser-check", "--disable-features=Translate"])
    window.wait()
    if server is not None:
        stop(server)


def stop(proc: subprocess.Popen) -> None:
    # The venv's python.exe starts the real interpreter as a child process, so end the whole tree.
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                   creationflags=NO_WINDOW)


if __name__ == "__main__":
    main()
