from __future__ import annotations

import os
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _ensure_env_file() -> None:
    env_path = PROJECT_ROOT / ".env"
    example_path = PROJECT_ROOT / ".env.example"
    if not env_path.exists() and example_path.exists():
        try:
            shutil.copyfile(example_path, env_path)
            print("[INFO] Created initial .env from .env.example.")
        except OSError as exc:
            print(f"[WARNING] Could not create .env: {exc}")


def _check_ffmpeg_notice() -> None:
    if shutil.which("ffmpeg") is None:
        print()
        print("[WARNING] ffmpeg was not found on PATH.")
        print("Audio compression and silence trimming require ffmpeg.")
        print("Quick install on Windows:  winget install Gyan.FFmpeg")
        print("Then restart this window. The app will still start now.")
        print()


def _is_zoom2guide_running(host: str, port: int) -> bool:
    url = f"http://{host}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=1.0) as resp:
            if resp.status == 200:
                body = resp.read().decode("utf-8", errors="ignore")
                return '"faster_whisper"' in body and '"status"' in body
    except Exception:
        return False
    return False


def _is_port_free(host: str, port: int) -> bool:
    # First probe if anything is already listening on (host, port)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        if probe.connect_ex((host, port)) == 0:
            return False
    # Verify we can bind without SO_REUSEADDR (which allows port hijacking on Windows)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _choose_port(host: str, preferred_port: int) -> tuple[int, bool]:
    """
    Returns (port, already_running).
    If Zoom2Guide Lite is already running on preferred_port, returns (preferred_port, True).
    Otherwise returns the first free port starting from preferred_port.
    """
    if _is_zoom2guide_running(host, preferred_port):
        return preferred_port, True
    if _is_port_free(host, preferred_port):
        return preferred_port, False
    for candidate in range(preferred_port + 1, preferred_port + 20):
        if _is_port_free(host, candidate):
            print(f"[INFO] Port {preferred_port} is busy; using port {candidate} instead.")
            return candidate, False
    return preferred_port, False


def _open_browser_when_ready(host: str, port: int, timeout_sec: float = 30.0) -> None:
    health_url = f"http://{host}:{port}/api/health"
    app_url = f"http://{host}:{port}/"
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    print(f"[READY] Server is live! Opening {app_url} in your browser...")
                    webbrowser.open(app_url)
                    return
        except Exception:
            time.sleep(0.3)
    print(f"[INFO] Server took longer than expected; open {app_url} manually once ready.")


def main() -> int:
    os.chdir(PROJECT_ROOT)
    _ensure_env_file()
    try:
        from dotenv import load_dotenv  # type: ignore

        env_path = PROJECT_ROOT / ".env"
        if env_path.exists():
            load_dotenv(env_path, override=False)
    except ImportError:
        pass
    _check_ffmpeg_notice()

    host = os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1"
    if host == "localhost":
        host = "127.0.0.1"
    try:
        preferred_port = int(os.getenv("PORT", "8000").strip() or "8000")
    except ValueError:
        preferred_port = 8000

    port, already_running = _choose_port(host, preferred_port)
    app_url = f"http://{host}:{port}/"

    if already_running:
        print(f"[INFO] Zoom2Guide Lite is already running at {app_url}")
        webbrowser.open(app_url)
        return 0

    try:
        import uvicorn  # type: ignore
    except ImportError:
        print("[ERROR] uvicorn is not installed in this Python environment.")
        print(f"Python executable: {sys.executable}")
        print("Try deleting the .venv folder and running start.bat again.")
        return 1

    print(f"[3/3] Starting Zoom2Guide Lite at {app_url} (Press Ctrl+C to stop)...")
    if os.getenv("Z2G_NO_BROWSER", "").strip() not in {"1", "true", "yes"}:
        t = threading.Thread(target=_open_browser_when_ready, args=(host, port), daemon=True)
        t.start()

    try:
        uvicorn.run("app.main:app", host=host, port=port, log_level="info")
    except KeyboardInterrupt:
        print("\n[INFO] Zoom2Guide Lite stopped.")
        return 0
    except Exception:
        print("\n[ERROR] Zoom2Guide Lite failed to start:")
        traceback.print_exc()
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
