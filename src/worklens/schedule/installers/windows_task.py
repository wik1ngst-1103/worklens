"""Windows Task Scheduler task (current user, no elevation): hourly + at logon."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from worklens.schedule.installers import _base

TASK_NAME = "WorkLens"
_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def current_user() -> str:
    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    return f"{domain}\\{user}" if domain and user else user


def task_exe(exe: list[str]) -> list[str]:
    """Prefer ``pythonw.exe -m worklens`` (no console window) when running from Python."""
    if getattr(sys, "frozen", False):
        return list(exe)
    pyw = Path(sys.executable).with_name("pythonw.exe")
    if pyw.is_file():
        return [str(pyw), "-m", "worklens"]
    return list(exe)


def render(
    exe: list[str],
    *,
    path_env: str = "",
    user: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Task XML (pure). ``path_env`` is unused: tasks inherit the user's persistent
    environment, but not variables set only in the installing shell — so a
    ``CLAUDE_CONFIG_DIR`` in ``env`` is passed as ``run-due --claude-config-dir`` (an Exec
    action cannot set variables, and a ``cmd /c set`` wrapper would open a console)."""
    del path_env
    who = escape(user if user is not None else current_user())
    command = escape(exe[0])
    args = [*exe[1:], "run-due"]
    ccd = (env or {}).get("CLAUDE_CONFIG_DIR")
    if ccd:
        args += ["--claude-config-dir", ccd]
    arguments = escape(subprocess.list2cmdline(args))
    user_id = f"<UserId>{who}</UserId>" if who else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{_NS}">
  <RegistrationInfo>
    <Description>WorkLens: send due work reports (worklens run-due)</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT1H</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:05:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
    <LogonTrigger>
      <Enabled>true</Enabled>
      {user_id}
      <Delay>PT5M</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      {user_id}
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def install(exe: list[str]) -> str:
    xml = render(task_exe(exe), env=_base.scheduler_env())
    fd, tmp = tempfile.mkstemp(prefix="worklens-task-", suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(xml)
        _base.run_checked(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", tmp, "/F"])
    finally:
        Path(tmp).unlink(missing_ok=True)
    return f"installed scheduled task {TASK_NAME!r} (hourly + at logon)"


def uninstall() -> str:
    try:
        proc = _base.run_cmd(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    except OSError as e:
        return f"schtasks unavailable: {e}"
    if proc.returncode != 0:
        return f"scheduled task {TASK_NAME!r} was not installed"
    return f"removed scheduled task {TASK_NAME!r}"


def status() -> str:
    try:
        proc = _base.run_cmd(["schtasks", "/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST"])
    except OSError as e:
        return f"schtasks unavailable: {e}"
    if proc.returncode != 0:
        return "not installed"
    return (proc.stdout or "").strip()


def is_installed() -> bool:
    """``schtasks /Query`` finds the WorkLens task (exit code only)."""
    try:
        proc = _base.run_cmd(["schtasks", "/Query", "/TN", TASK_NAME], timeout=15)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0
