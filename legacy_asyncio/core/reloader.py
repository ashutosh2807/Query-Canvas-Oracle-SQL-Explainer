"""
Mini Django - Development Auto Reloader
=======================================

Features:
- Watches Python and template files
- Restarts server when files change
- Cross-platform
- Graceful shutdown
- No external dependencies
"""

import os
import sys
import time
import subprocess
import threading


# =========================================================
# Config
# =========================================================

WATCHED_EXTENSIONS = (".py", ".html")
POLL_INTERVAL = 1  # seconds


# =========================================================
# File Scanner
# =========================================================

def scan_files():
    """
    Scan project directory and return:
    {
        filepath: last_modified_time
    }
    """
    file_mtimes = {}

    for root, dirs, files in os.walk("."):
        # Ignore virtual environments and hidden folders
        dirs[:] = [
            d for d in dirs
            if not d.startswith(".")
            and d not in ("__pycache__", "venv", "env")
        ]

        for file in files:
            if file.endswith(WATCHED_EXTENSIONS):
                path = os.path.join(root, file)
                try:
                    file_mtimes[path] = os.path.getmtime(path)
                except OSError:
                    continue

    return file_mtimes


# =========================================================
# Change Detection
# =========================================================

def files_changed(old, new):
    """
    Detect file modifications, additions, or deletions.
    """

    # Check removed or added files
    if set(old.keys()) != set(new.keys()):
        return True

    # Check modified timestamps
    for path in old:
        if old[path] != new[path]:
            return True

    return False


# =========================================================
# Server Runner
# =========================================================

def run_server():
    """
    Launch server.py in subprocess.
    """
    return subprocess.Popen(
        [sys.executable, "server.py"]
    )


# =========================================================
# Main Reloader Loop
# =========================================================

def run_with_reloader():
    """
    Start development server with auto-reload.
    """

    print("🔁 Starting development server with auto-reload...")

    file_snapshot = scan_files()
    server_process = run_server()

    try:
        while True:
            time.sleep(POLL_INTERVAL)

            new_snapshot = scan_files()

            if files_changed(file_snapshot, new_snapshot):
                print("🔄 File change detected. Reloading...")

                server_process.terminate()
                server_process.wait()

                file_snapshot = new_snapshot
                server_process = run_server()

    except KeyboardInterrupt:
        print("\n🛑 Shutting down development server...")
        server_process.terminate()
        server_process.wait()
        sys.exit(0)