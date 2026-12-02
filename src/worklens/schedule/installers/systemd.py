"""systemd ``--user`` timer: hourly, persistent (catch up after downtime), 5 min after boot."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from worklens.schedule.installers import _base

SERVICE = "worklens.service"
TIMER = "worklens.timer"


def unit_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "systemd" / "user"


def _quote(arg: str, *, force: bool = False) -> str:
    """One word for an ExecStart=/Environment= line (systemd quoting + specifier escaping)."""
    s = arg.replace("%", "%%").replace("$", "$$")
    if not force and s and not any(c.isspace() or c in "\"'\\;" for c in s):
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render(exe: list[str], *, path_env: str, env: dict[str, str] | None = None) -> dict[str, str]:
    """Unit file contents keyed by file name (pure). ``env``: extra job variables."""
    exec_start = " ".join(_quote(a) for a in [*exe, "run-due"])
    extra = "".join(
        f"Environment={_quote(f'{k}={v}', force=True)}\n" for k, v in (env or {}).items()
    )
    service = (
        "[Unit]\n"
        "Description=WorkLens: send due work reports\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"Environment={_quote('PATH=' + path_env, force=True)}\n"
        f"{extra}"
        f"ExecStart={exec_start}\n"
    )
    timer = (
        "[Unit]\n"
        "Description=WorkLens hourly report check\n"
        "\n"
        "[Timer]\n"
        "OnCalendar=hourly\n"
        "Persistent=true\n"
        "OnStartupSec=5min\n"
        f"Unit={SERVICE}\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return {SERVICE: service, TIMER: timer}


def install(exe: list[str]) -> str:
    d = unit_dir()
    d.mkdir(parents=True, exist_ok=True)
    units = render(exe, path_env=_base.scheduler_path(sep=":"), env=_base.scheduler_env())
    for name, text in units.items():
        (d / name).write_text(text, encoding="utf-8")
    _base.run_checked(["systemctl", "--user", "daemon-reload"])
    _base.run_checked(["systemctl", "--user", "enable", "--now", TIMER])
    return f"installed systemd user timer ({d / TIMER})"


def uninstall() -> str:
    for args in (
        ["systemctl", "--user", "disable", "--now", TIMER],
        ["systemctl", "--user", "stop", SERVICE],
    ):
        try:
            _base.run_cmd(args)
        except OSError:
            pass
    d = unit_dir()
    removed = False
    for name in (TIMER, SERVICE):
        p = d / name
        if p.exists():
            p.unlink()
            removed = True
    for args in (
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "reset-failed", SERVICE],
    ):
        try:
            _base.run_cmd(args)
        except OSError:
            pass
    return "removed systemd user timer" if removed else "systemd user timer was not installed"


def status() -> str:
    try:
        proc = _base.run_cmd(["systemctl", "--user", "list-timers", TIMER, "--all", "--no-pager"])
    except OSError as e:
        return f"systemctl unavailable: {e}"
    return (proc.stdout or proc.stderr or "").strip()


def is_installed() -> bool:
    """Timer unit file present and enabled for the user manager (no output parsing)."""
    if not (unit_dir() / TIMER).is_file():
        return False
    try:
        proc = _base.run_cmd(["systemctl", "--user", "is-enabled", TIMER], timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0
