from __future__ import annotations

import subprocess
import sys

import psutil

CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


def windows_flags() -> int:
    if sys.platform != "win32":
        return 0
    return CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW


def kill_tree(pid: int | None) -> None:
    """Stop a process and every child it spawned. Used by the dashboard Stop control."""
    if not pid:
        return
    parent: psutil.Process | None
    try:
        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        parent = None
        children = []
    for child in children:
        try:
            child.kill()
        except psutil.Error:
            pass
    if parent is not None:
        try:
            parent.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(([parent] if parent is not None else []) + children, timeout=3)
    if parent is not None and parent.is_running():
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
