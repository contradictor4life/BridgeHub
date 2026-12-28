"""Start the BridgeHub server silently (if needed) and open it in an app window."""
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
LOG = ROOT / "server.log"


def port() -> int:
    from dotenv import dotenv_values

    value = os.getenv("BRIDGEHUB_PORT") or dotenv_values(ROOT / ".env", encoding="utf-8-sig").get("BRIDGEHUB_PORT")
    return int(value or 8765)


def healthy(url: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never proxy localhost
    try:
        with opener.open(f"{url}/api/health", timeout=2) as response:
            return json.load(response).get("app") == "bridgehub"
    except (OSError, ValueError):
        return False


def start_server(url: str) -> bool:
    with LOG.open("a", encoding="utf-8") as log:
        process = subprocess.Popen(
            [str(PYTHONW), str(ROOT / "server.py")], cwd=ROOT, stdout=log, stderr=log,
            env={**os.environ, "PYTHONUTF8": "1"},
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    for _ in range(100):
        if healthy(url):
            return True
        if process.poll() is not None:
            return False
        time.sleep(0.3)
    return False


def open_window(url: str) -> None:
    roots = [os.getenv(name) for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for browser in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for root in filter(None, roots):
            executable = Path(root) / browser
            if executable.is_file():
                subprocess.Popen([str(executable), f"--app={url}"])
                return
    webbrowser.open(url)


def main() -> None:
    try:
        url = f"http://127.0.0.1:{port()}"
        if not (healthy(url) or start_server(url)):
            raise RuntimeError(f"The server did not start. See {LOG}. Is the port already in use?")
        open_window(url)
    except Exception as problem:
        ctypes.windll.user32.MessageBoxW(None, str(problem), "BridgeHub", 0x10)
        sys.exit(1)


if __name__ == "__main__":
    main()
