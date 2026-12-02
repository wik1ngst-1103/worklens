"""Shared helpers for the OS scheduler installers (command runner, PATH for the job)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from worklens.llm import locate_claude


class InstallerError(Exception):
    """An OS scheduler command failed; the message says which and why."""


def run_cmd(
    args: list[str], *, input: str | None = None, timeout: float = 30
) -> subprocess.CompletedProcess[str]:
    """Run a command, capturing text output (tests replace this function)."""
    return subprocess.run(
        args,
        input=input,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def run_checked(args: list[str], *, input: str | None = None) -> str:
    """``run_cmd`` raising :class:`InstallerError` on failure; returns stdout."""
    try:
        proc = run_cmd(args, input=input)
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallerError(f"could not run {args[0]}: {type(e).__name__}: {e}") from e
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise InstallerError(f"`{' '.join(args)}` failed (exit {proc.returncode}): {detail}")
    return proc.stdout or ""


def scheduler_path(*, sep: str = os.pathsep) -> str:
    """PATH for the scheduled job: the dir of ``claude`` found now + standard dirs.

    systemd/cron start jobs with a minimal PATH, which usually lacks ``claude``.
    """
    dirs: list[str] = []
    claude = locate_claude()
    if claude is not None:
        dirs.append(str(claude.parent))
    dirs.append(str(Path.home() / ".local" / "bin"))
    dirs += ["/usr/local/bin", "/usr/bin", "/bin"]
    out: list[str] = []
    for d in dirs:
        if d not in out:
            out.append(d)
    return sep.join(out)


# environment the job needs but would not inherit from the OS scheduler
_CARRIED_ENV = ("CLAUDE_CONFIG_DIR",)


def scheduler_env() -> dict[str, str]:
    """Variables to set for the scheduled job, taken from the installing shell.

    ``CLAUDE_CONFIG_DIR`` points Claude Code (and so ``claude -p`` auth and the transcript
    directory) at a non-default location; systemd/cron/Task Scheduler do not see it.
    """
    return {k: v for k in _CARRIED_ENV if (v := os.environ.get(k))}
