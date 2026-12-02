"""OS scheduler installers that run ``worklens run-due`` hourly and at login/boot.

Each backend module exposes ``render(exe, *, path_env)`` (pure, for tests) and
``install(exe)`` / ``uninstall()`` / ``status()`` returning a short human-readable text.
None of them needs root/administrator rights.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Literal

from worklens.schedule.installers import _base, cron, systemd, windows_task
from worklens.schedule.installers._base import InstallerError

InstallerName = Literal["systemd", "cron", "windows"]

__all__ = [
    "InstallerError",
    "InstallerName",
    "detect_installer",
    "get_installer",
    "worklens_exe",
]


def detect_installer() -> InstallerName:
    """``windows`` on Windows; ``systemd`` if a user manager answers; otherwise ``cron``."""
    if sys.platform == "win32":
        return "windows"
    if sys.platform.startswith("linux"):
        try:
            proc = _base.run_cmd(["systemctl", "--user", "show-environment"], timeout=5)
        except (OSError, subprocess.SubprocessError):
            return "cron"
        if proc.returncode == 0:
            return "systemd"
    return "cron"


def get_installer(name: InstallerName) -> ModuleType:
    return {"systemd": systemd, "cron": cron, "windows": windows_task}[name]


def worklens_exe() -> list[str]:
    """Command that starts this WorkLens: frozen exe, the ``worklens`` entry point, or
    ``python -m worklens`` (absolute paths, so the job works with a minimal PATH)."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    found = shutil.which("worklens")
    if found:
        return [str(Path(found).resolve())]
    return [sys.executable, "-m", "worklens"]
