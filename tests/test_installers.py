"""OS scheduler installers: pure renderers plus install/uninstall with faked commands.

No test here runs real systemctl / crontab / schtasks: ``_base.run_cmd`` is always faked.
"""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

import pytest

from worklens.schedule import installers
from worklens.schedule.installers import _base, cron, systemd, windows_task

Result = subprocess.CompletedProcess[str]


class FakeRun:
    """Stands in for ``_base.run_cmd``; ``handler(args, input)`` returns (rc, stdout, stderr)."""

    def __init__(
        self, handler: Callable[[list[str], str | None], tuple[int, str, str]] | None = None
    ) -> None:
        self.calls: list[tuple[list[str], str | None]] = []
        self.handler = handler or (lambda _a, _i: (0, "", ""))

    def __call__(self, args: list[str], *, input: str | None = None, timeout: float = 30) -> Result:
        self.calls.append((list(args), input))
        rc, out, err = self.handler(list(args), input)
        return subprocess.CompletedProcess(args, rc, out, err)


@pytest.fixture(autouse=True)
def fake_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeRun:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # scheduler_env() reads the saved config: never the user's real one
    monkeypatch.setenv("WORKLENS_CONFIG_DIR", str(tmp_path / "isolated-cfg"))
    fake = FakeRun()
    monkeypatch.setattr(_base, "run_cmd", fake)
    return fake


EXE = ["/opt/my tools/bin/worklens"]
PATH_ENV = "/home/u/.local/bin:/usr/local/bin:/usr/bin:/bin"


# --- systemd ----------------------------------------------------------------------------


def test_systemd_unit_render() -> None:
    units = systemd.render(EXE, path_env=PATH_ENV)
    service, timer = units["worklens.service"], units["worklens.timer"]
    assert 'ExecStart="/opt/my tools/bin/worklens" run-due' in service
    assert f'Environment="PATH={PATH_ENV}"' in service
    assert "Type=oneshot" in service
    assert "run-due" in service and "PATH=" in service
    assert "OnCalendar=hourly" in timer
    assert "Persistent=true" in timer
    assert "OnStartupSec=5min" in timer
    assert "Unit=worklens.service" in timer
    assert "WantedBy=timers.target" in timer


def test_systemd_quoting_of_special_characters() -> None:
    units = systemd.render(['/srv/a"b\\c/100%/$HOME/py', "-m", "worklens"], path_env="/x%y")
    service = units["worklens.service"]
    assert 'ExecStart="/srv/a\\"b\\\\c/100%%/$$HOME/py" -m worklens run-due' in service
    assert 'Environment="PATH=/x%%y"' in service


def test_systemd_install_and_uninstall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_run: FakeRun
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    unit_dir = tmp_path / "cfg" / "systemd" / "user"
    systemd.install(EXE)
    assert (unit_dir / "worklens.service").read_text(encoding="utf-8").count("run-due") == 1
    assert "Persistent=true" in (unit_dir / "worklens.timer").read_text(encoding="utf-8")
    assert [c[0] for c in fake_run.calls] == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "worklens.timer"],
    ]
    fake_run.calls.clear()
    systemd.uninstall()
    assert not (unit_dir / "worklens.service").exists()
    assert not (unit_dir / "worklens.timer").exists()
    assert ["systemctl", "--user", "disable", "--now", "worklens.timer"] in [
        c[0] for c in fake_run.calls
    ]


def test_systemd_install_failure_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_run: FakeRun
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    fake_run.handler = lambda _a, _i: (1, "", "Failed to connect to bus")
    with pytest.raises(installers.InstallerError, match="Failed to connect to bus"):
        systemd.install(EXE)


def test_systemd_status_uses_user_manager(fake_run: FakeRun) -> None:
    fake_run.handler = lambda _a, _i: (0, "worklens.timer loaded active waiting", "")
    out = systemd.status()
    assert "worklens.timer" in out
    assert all(c[0][:2] == ["systemctl", "--user"] for c in fake_run.calls)


# --- cron -------------------------------------------------------------------------------

OTHER = "MAILTO=me@example.com\n# my backups\n15 3 * * * /usr/bin/backup --all\n"


def test_cron_render_block() -> None:
    block = cron.render(EXE, path_env=PATH_ENV)
    lines = block.splitlines()
    assert lines[0] == "# >>> worklens >>>" and lines[-1] == "# <<< worklens <<<"
    hourly = [ln for ln in lines if ln.startswith("0 * * * * ")]
    reboot = [ln for ln in lines if ln.startswith("@reboot sleep 300 && ")]
    assert len(hourly) == 1 and len(reboot) == 1
    assert "'/opt/my tools/bin/worklens' run-due >/dev/null 2>&1" in hourly[0]
    assert f"PATH={PATH_ENV}" in hourly[0]
    assert "run-due" in reboot[0]


def test_cron_block_escapes_percent() -> None:
    block = cron.render(["/srv/100%/worklens"], path_env="/usr/bin")
    assert "100\\%" in block and "100%/" not in block


def test_cron_block_preserves_other_lines_and_is_replaced_not_duplicated(
    fake_run: FakeRun,
) -> None:
    state = {"tab": OTHER}

    def handler(args: list[str], inp: str | None) -> tuple[int, str, str]:
        if args == ["crontab", "-l"]:
            return 0, state["tab"], ""
        if args == ["crontab", "-"]:
            assert inp is not None
            state["tab"] = inp
            return 0, "", ""
        raise AssertionError(args)

    fake_run.handler = handler
    cron.install(EXE)
    first = state["tab"]
    assert first.startswith(OTHER)
    assert first.count("# >>> worklens >>>") == 1
    cron.install(["/new/path/worklens"])
    second = state["tab"]
    assert second.count("# >>> worklens >>>") == 1 and second.count("# <<< worklens <<<") == 1
    assert "/new/path/worklens" in second and "/opt/my tools" not in second
    assert second.startswith(OTHER)
    cron.uninstall()
    assert state["tab"] == OTHER


def test_cron_merge_keeps_lines_after_block_verbatim() -> None:
    old = OTHER + cron.render(EXE, path_env=PATH_ENV) + "30 4 * * 1 /usr/bin/weekly\n"
    merged = cron.merge(old, cron.render(["/w"], path_env=PATH_ENV))
    assert merged.startswith(OTHER + "30 4 * * 1 /usr/bin/weekly\n")
    assert merged.count("# >>> worklens >>>") == 1
    assert cron.remove(merged) == OTHER + "30 4 * * 1 /usr/bin/weekly\n"


def test_cron_unterminated_block_is_refused() -> None:
    with pytest.raises(installers.InstallerError):
        cron.merge(OTHER + "# >>> worklens >>>\n0 * * * * x\n", "# >>> worklens >>>\n")


def test_cron_no_crontab_counts_as_empty(fake_run: FakeRun) -> None:
    written: list[str] = []

    def handler(args: list[str], inp: str | None) -> tuple[int, str, str]:
        if args == ["crontab", "-l"]:
            return 1, "", "no crontab for u\n"
        written.append(inp or "")
        return 0, "", ""

    fake_run.handler = handler
    cron.install(EXE)
    assert written and written[0].startswith("# >>> worklens >>>")


def test_cron_list_error_is_not_overwritten(fake_run: FakeRun) -> None:
    def handler(args: list[str], _inp: str | None) -> tuple[int, str, str]:
        return (1, "", "permission denied") if args[1] == "-l" else (0, "", "")

    fake_run.handler = handler
    with pytest.raises(installers.InstallerError):
        cron.install(EXE)
    assert all(c[0] != ["crontab", "-"] for c in fake_run.calls)


# --- windows ----------------------------------------------------------------------------

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def test_windows_task_xml_render() -> None:
    xml = windows_task.render(
        [r"C:\Users\A & B\py\pythonw.exe", "-m", "worklens"], path_env="", user="PC\\a"
    )
    assert "StartWhenAvailable>true" in xml
    assert "LogonTrigger" in xml
    assert "<Interval>PT1H</Interval>" in xml
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml
    assert "<RunLevel>LeastPrivilege</RunLevel>" in xml
    assert "<LogonType>InteractiveToken</LogonType>" in xml
    assert "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" in xml
    assert "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>" in xml
    root = ET.fromstring(xml.split("?>", 1)[1])  # well-formed (escaped "&")
    cmd = root.find("t:Actions/t:Exec/t:Command", NS)
    args = root.find("t:Actions/t:Exec/t:Arguments", NS)
    assert cmd is not None and cmd.text == r"C:\Users\A & B\py\pythonw.exe"
    assert args is not None and args.text == "-m worklens run-due"
    user = root.find("t:Triggers/t:LogonTrigger/t:UserId", NS)
    assert user is not None and user.text == "PC\\a"


def test_windows_task_exe_prefers_pythonw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    py = tmp_path / "python.exe"
    py.write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    monkeypatch.setattr(sys, "executable", str(py))
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert windows_task.task_exe(["C:/x/worklens.exe"]) == [
        str(tmp_path / "pythonw.exe"), "-m", "worklens"
    ]  # fmt: skip
    (tmp_path / "pythonw.exe").unlink()
    assert windows_task.task_exe(["C:/x/worklens.exe"]) == ["C:/x/worklens.exe"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert windows_task.task_exe(["C:/x/worklens.exe"]) == ["C:/x/worklens.exe"]


def test_windows_install_writes_utf16_xml_and_calls_schtasks(fake_run: FakeRun) -> None:
    seen: dict[str, bytes] = {}

    def handler(args: list[str], _inp: str | None) -> tuple[int, str, str]:
        if "/XML" in args:
            seen["xml"] = Path(args[args.index("/XML") + 1]).read_bytes()
        return 0, "SUCCESS", ""

    fake_run.handler = handler
    windows_task.install(["C:/x/worklens.exe"])
    args = fake_run.calls[0][0]
    assert args[:4] == ["schtasks", "/Create", "/TN", "WorkLens"] and args[-1] == "/F"
    assert seen["xml"][:2] in (b"\xff\xfe", b"\xfe\xff")  # UTF-16 BOM
    assert "run-due" in seen["xml"].decode("utf-16")
    fake_run.calls.clear()
    windows_task.uninstall()
    assert fake_run.calls[0][0] == ["schtasks", "/Delete", "/TN", "WorkLens", "/F"]


# --- detection / exe / PATH ---------------------------------------------------------------


def test_detect_installer(monkeypatch: pytest.MonkeyPatch, fake_run: FakeRun) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert installers.detect_installer() == "windows"
    monkeypatch.setattr(sys, "platform", "linux")
    fake_run.handler = lambda _a, _i: (0, "PATH=/usr/bin", "")
    assert installers.detect_installer() == "systemd"
    assert fake_run.calls[-1][0] == ["systemctl", "--user", "show-environment"]
    fake_run.handler = lambda _a, _i: (1, "", "Failed to connect to bus")
    assert installers.detect_installer() == "cron"

    def missing(_a: list[str], _i: str | None) -> tuple[int, str, str]:
        raise FileNotFoundError("systemctl")

    fake_run.handler = missing
    assert installers.detect_installer() == "cron"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert installers.detect_installer() == "cron"


def test_get_installer() -> None:
    assert installers.get_installer("systemd") is systemd
    assert installers.get_installer("cron") is cron
    assert installers.get_installer("windows") is windows_task


def test_worklens_exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    exe = tmp_path / "worklens"
    monkeypatch.setattr(installers.shutil, "which", lambda name: str(exe))
    assert installers.worklens_exe() == [str(exe.resolve())]
    monkeypatch.setattr(installers.shutil, "which", lambda name: None)
    assert installers.worklens_exe() == [sys.executable, "-m", "worklens"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert installers.worklens_exe() == [sys.executable]


def test_scheduler_path_includes_claude_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = tmp_path / "node" / "bin" / "claude"
    monkeypatch.setattr(_base, "locate_claude", lambda: claude)
    monkeypatch.setattr(_base.Path, "home", staticmethod(lambda: tmp_path / "home"))
    path = _base.scheduler_path(sep=":")
    parts = path.split(":")
    assert parts[0] == str(claude.parent)
    assert str(tmp_path / "home" / ".local" / "bin") in parts
    for d in ("/usr/local/bin", "/usr/bin", "/bin"):
        assert d in parts
    assert len(parts) == len(set(parts))


def test_main_module_runs_cli() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "worklens", "--version"], capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0 and proc.stdout.startswith("worklens ")


# --- is_installed -------------------------------------------------------------------------


def test_systemd_is_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_run: FakeRun
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert systemd.is_installed() is False  # no timer file: systemctl not even asked
    assert fake_run.calls == []
    systemd.install(EXE)
    fake_run.calls.clear()
    assert systemd.is_installed() is True
    assert fake_run.calls[-1][0] == ["systemctl", "--user", "is-enabled", "worklens.timer"]
    fake_run.handler = lambda _a, _i: (1, "disabled\n", "")
    assert systemd.is_installed() is False


def test_systemd_is_installed_without_systemctl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    unit = tmp_path / "cfg" / "systemd" / "user"
    unit.mkdir(parents=True)
    (unit / "worklens.timer").write_text("x", encoding="utf-8")

    def boom(args: list[str], *, input: str | None = None, timeout: float = 30) -> Result:
        raise OSError("no systemctl")

    monkeypatch.setattr(_base, "run_cmd", boom)
    assert systemd.is_installed() is False


def test_cron_is_installed(fake_run: FakeRun) -> None:
    block = cron.render(EXE, path_env=PATH_ENV)
    fake_run.handler = lambda _a, _i: (0, "0 1 * * * other\n" + block, "")
    assert cron.is_installed() is True
    fake_run.handler = lambda _a, _i: (0, "0 1 * * * other\n", "")
    assert cron.is_installed() is False
    fake_run.handler = lambda _a, _i: (1, "", "no crontab for u")
    assert cron.is_installed() is False
    fake_run.handler = lambda _a, _i: (1, "", "permission denied")
    assert cron.is_installed() is False


def test_windows_is_installed(fake_run: FakeRun) -> None:
    assert windows_task.is_installed() is True
    assert fake_run.calls[-1][0] == ["schtasks", "/Query", "/TN", "WorkLens"]
    fake_run.handler = lambda _a, _i: (1, "", "ERROR: not found")
    assert windows_task.is_installed() is False


# --- CLAUDE_CONFIG_DIR carried into the scheduled job (final review #4) --------------------

CCD = "/home/u/my claude"


def test_scheduler_env_only_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _base.scheduler_env() == {}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", CCD)
    assert _base.scheduler_env() == {"CLAUDE_CONFIG_DIR": CCD}


def test_systemd_render_with_claude_config_dir() -> None:
    service = systemd.render(EXE, path_env=PATH_ENV, env={"CLAUDE_CONFIG_DIR": CCD})[
        "worklens.service"
    ]
    assert f'Environment="CLAUDE_CONFIG_DIR={CCD}"' in service
    assert "CLAUDE_CONFIG_DIR" not in systemd.render(EXE, path_env=PATH_ENV)["worklens.service"]


def test_systemd_install_emits_claude_config_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", CCD)
    systemd.install(EXE)
    service = (tmp_path / "systemd" / "user" / "worklens.service").read_text()
    assert f'Environment="CLAUDE_CONFIG_DIR={CCD}"' in service


def test_cron_render_with_claude_config_dir() -> None:
    block = cron.render(EXE, path_env=PATH_ENV, env={"CLAUDE_CONFIG_DIR": CCD})
    assert "CLAUDE_CONFIG_DIR='/home/u/my claude' PATH=" in block
    assert block.count("CLAUDE_CONFIG_DIR=") == 2  # hourly + @reboot, per command


def test_windows_render_with_claude_config_dir() -> None:
    xml = windows_task.render(
        [r"C:\py\pythonw.exe", "-m", "worklens"],
        user="PC\\a",
        env={"CLAUDE_CONFIG_DIR": r"D:\My Claude"},
    )
    root = ET.fromstring(xml.split("?>", 1)[1])
    args = root.find("t:Actions/t:Exec/t:Arguments", NS)
    assert args is not None
    assert args.text == '-m worklens run-due --claude-config-dir "D:\\My Claude"'


def test_scheduler_env_uses_saved_claude_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Installing from a shell without CLAUDE_CONFIG_DIR still passes the saved claude_dir."""
    from worklens.config import Config, save_config

    monkeypatch.setenv("WORKLENS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(_base.Path, "home", staticmethod(lambda: tmp_path / "home"))
    ccd = tmp_path / "claude-alt"
    (ccd / "projects").mkdir(parents=True)
    cfg = Config(claude_dir=str(ccd))
    save_config(cfg)
    assert _base.scheduler_env() == {"CLAUDE_CONFIG_DIR": str(ccd)}
    # pointing at the projects folder itself, or at a plain folder: not a config dir
    save_config(Config(claude_dir=str(ccd / "projects")))
    assert _base.scheduler_env() == {}
    # the default ~/.claude needs no variable
    default = tmp_path / "home" / ".claude"
    (default / "projects").mkdir(parents=True)
    save_config(Config(claude_dir=str(default)))
    assert _base.scheduler_env() == {}
    # the installing shell's variable wins
    save_config(cfg)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", CCD)
    assert _base.scheduler_env() == {"CLAUDE_CONFIG_DIR": CCD}
