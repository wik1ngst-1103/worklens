"""User crontab fallback: a marked block (hourly + at boot), other lines kept verbatim."""

from __future__ import annotations

import shlex
import subprocess

from worklens.schedule.installers import _base
from worklens.schedule.installers._base import InstallerError

BEGIN = "# >>> worklens >>>"
END = "# <<< worklens <<<"


def _cron_escape(cmd: str) -> str:
    # an unescaped % ends the command in crontab (rest becomes stdin)
    return cmd.replace("%", "\\%")


def render(exe: list[str], *, path_env: str, env: dict[str, str] | None = None) -> str:
    """The marked block (pure). PATH (and ``env``) are set per command, not as crontab-wide
    variables, so the user's other entries keep their environment.
    """
    cmd = " ".join(shlex.quote(a) for a in [*exe, "run-due"])
    assigns = " ".join(
        f"{k}={shlex.quote(v)}" for k, v in {**(env or {}), "PATH": path_env}.items()
    )
    job = _cron_escape(f"{assigns} {cmd} >/dev/null 2>&1")
    return (
        "\n".join(
            [
                BEGIN,
                "# WorkLens: send due work reports (managed by `worklens schedule install`)",
                f"0 * * * * {job}",
                f"@reboot sleep 300 && {job}",
                END,
            ]
        )
        + "\n"
    )


def remove(crontab: str) -> str:
    """``crontab`` without the WorkLens block (all other lines unchanged)."""
    lines = crontab.splitlines(keepends=True)
    out: list[str] = []
    inside = False
    for line in lines:
        s = line.strip()
        if s == BEGIN:
            if inside:
                raise InstallerError("crontab has a nested WorkLens block; fix it with crontab -e")
            inside = True
            continue
        if s == END:
            if not inside:
                raise InstallerError("crontab has a stray WorkLens end marker; fix it")
            inside = False
            continue
        if not inside:
            out.append(line)
    if inside:
        raise InstallerError("crontab has an unterminated WorkLens block; fix it with crontab -e")
    return "".join(out)


def merge(crontab: str, block: str) -> str:
    """Replace (never duplicate) the WorkLens block; it goes at the end."""
    rest = remove(crontab)
    if rest and not rest.endswith("\n"):
        rest += "\n"
    return rest + block


def _read() -> str:
    try:
        proc = _base.run_cmd(["crontab", "-l"])
    except OSError as e:
        raise InstallerError(f"could not run crontab: {e}") from e
    if proc.returncode == 0:
        return proc.stdout or ""
    if "no crontab" in (proc.stderr or "").lower():
        return ""
    raise InstallerError(f"`crontab -l` failed: {(proc.stderr or '').strip()}")


def _write(text: str) -> None:
    _base.run_checked(["crontab", "-"], input=text)


def install(exe: list[str]) -> str:
    current = _read()
    block = render(exe, path_env=_base.scheduler_path(sep=":"), env=_base.scheduler_env())
    _write(merge(current, block))
    return "installed user crontab entries (hourly + @reboot)"


def uninstall() -> str:
    current = _read()
    new = remove(current)
    if new == current:
        return "crontab had no WorkLens entries"
    _write(new)
    return "removed WorkLens crontab entries"


def status() -> str:
    try:
        current = _read()
    except InstallerError as e:
        return str(e)
    if BEGIN not in current:
        return "not installed"
    start = current.index(BEGIN)
    end = current.find(END, start)
    return current[start : end + len(END) if end >= 0 else None]


def is_installed() -> bool:
    """The WorkLens marker block is present in the user crontab."""
    try:
        return BEGIN in _read()
    except (InstallerError, subprocess.SubprocessError):
        return False
