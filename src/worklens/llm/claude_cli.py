"""Default provider: the user's own Claude Code CLI in print mode (no extra API key)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from worklens.config import ClaudeCliCfg, Config
from worklens.llm.base import ClaudeNotFound, LLMError, safe_error_text

# argv on Windows is limited (~32k chars); longer system prompts travel on stdin instead.
_MAX_ARGV_SYSTEM = 8000
# cmd.exe metacharacters; nothing containing these is put on a .cmd/.bat command line.
_CMD_META = frozenset('&|<>^%!"()')

_NOT_FOUND = (
    "Claude Code CLI ('claude') was not found. Set llm.claude_cli.path to the full path of "
    "the executable (e.g. `worklens config set llm.claude_cli.path /path/to/claude`). "
    "Schedulers (systemd, cron, Task Scheduler) run with a minimal PATH, so a configured "
    "path is the reliable option."
)


def _is_windows() -> bool:
    return os.name == "nt"


def _common_locations() -> list[Path]:
    """Usual install locations of the native/npm installers, checked after PATH."""
    home = Path.home()
    locs = [
        home / ".local" / "bin" / "claude",
        home / ".claude" / "local" / "claude",
        home / ".npm-global" / "bin" / "claude",
        Path("/usr/local/bin/claude"),
    ]
    if _is_windows():
        profile = os.environ.get("USERPROFILE")
        appdata = os.environ.get("APPDATA")
        localappdata = os.environ.get("LOCALAPPDATA")
        win: list[Path] = []
        if profile:
            win.append(Path(profile) / ".local" / "bin" / "claude.exe")
        if appdata:
            win.append(Path(appdata) / "npm" / "claude.cmd")
        if localappdata:
            win.append(Path(localappdata) / "Programs" / "claude" / "claude.exe")
        locs = win + locs
    return locs


def common_locations() -> list[Path]:
    """Usual install locations of ``claude`` (checked after PATH)."""
    return _common_locations()


def locate_claude() -> Path | None:
    """The ``claude`` executable visible now: PATH first, then the usual locations."""
    found = shutil.which("claude")
    if found:
        return Path(found)
    for loc in _common_locations():
        if loc.is_file():
            return loc
    return None


def resolve_claude_command(cfg: Config | ClaudeCliCfg) -> list[str]:
    """argv prefix that starts Claude Code: ``llm.claude_cli.command`` -> ``.path`` ->
    PATH / usual locations. Raises :class:`ClaudeNotFound`. Never runs anything."""
    c = cfg.llm.claude_cli if isinstance(cfg, Config) else cfg
    if c.command:
        return list(c.command)
    if c.path:
        path = Path(c.path).expanduser()
        if not path.is_file():
            raise ClaudeNotFound(
                f"llm.claude_cli.path points to a missing file: {c.path}. "
                "Fix llm.claude_cli.path or unset it."
            )
        return [str(path)]
    found = locate_claude()
    if found is not None:
        return [str(found)]
    raise ClaudeNotFound(_NOT_FOUND)


def _stdout_summary(stdout: str) -> str:
    """Describe stdout of a failed run without echoing model output (may derive from prompt)."""
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        data = None
    if not isinstance(data, dict):
        return f"stdout: {len(stdout.encode('utf-8'))} bytes"
    parts = [f"subtype={data.get('subtype')!r}", f"is_error={data.get('is_error')!r}"]
    result = data.get("result")
    if data.get("is_error") and isinstance(result, str) and 0 < len(result) <= 200:
        parts.append(f"result={safe_error_text(result, limit=200)}")
    return ", ".join(parts)


def _cmd_shim_line(argv: list[str]) -> str:
    """Command line running a .cmd/.bat via cmd.exe.

    ``/s /c "<line>"`` makes cmd.exe strip only the outer quote pair, so paths with
    spaces and empty arguments (``--tools ""``) survive. ``/d`` skips AutoRun.
    """
    comspec = os.environ.get("COMSPEC", "cmd.exe")
    return f'"{comspec}" /d /s /c "{subprocess.list2cmdline(argv)}"'


class ClaudeCliProvider:
    """Run ``claude -p`` as a pure text-completion engine.

    Flags verified against ``claude --help`` (Claude Code 2.1.332, 2026-12-01)::

        claude -p --output-format json --tools "" --no-session-persistence
               --strict-mcp-config --safe-mode [--system-prompt S] [--model M]

    * ``--tools ""``               -> no built-in tools.
    * ``--no-session-persistence`` -> no transcript written under ~/.claude/projects
      (otherwise worklens would ingest its own digest calls).
    * ``--strict-mcp-config``      -> with no ``--mcp-config``: no MCP servers.
    * ``--safe-mode``              -> no CLAUDE.md, hooks, skills, plugins, agents;
      auth and model selection unchanged.
    * ``--bare`` is deliberately NOT used: it disables OAuth/subscription auth.

    The system prompt goes via ``--system-prompt`` when short; when longer than
    8000 chars, when the executable is a Windows ``.cmd``/``.bat`` shim (run as
    ``cmd.exe /d /s /c "<line>"``; cmd.exe re-parses argv), or when a wrapper
    ``llm.claude_cli.command`` is configured, it is prepended to stdin instead.
    The user prompt always goes via stdin. Each call runs in a fresh empty
    temporary directory. Prompts are never logged.
    """

    name = "claude_cli"

    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg.llm.claude_cli

    def _resolve(self) -> tuple[list[str], bool]:
        """Return (argv prefix, user-supplied ``command``)."""
        return resolve_claude_command(self._cfg), bool(self._cfg.command)

    def complete(self, system: str, user: str, *, json_schema: dict[str, Any] | None = None) -> str:
        # json_schema is not forwarded: output is validated by the pipeline instead.
        prefix, user_command = self._resolve()
        shim = _is_windows() and Path(prefix[0]).suffix.lower() in (".cmd", ".bat")
        flags = [
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--safe-mode",
        ]
        # The system prompt only travels in argv when nothing re-parses the command line:
        # not through cmd.exe (.cmd/.bat shims) and not through a user-supplied wrapper
        # command (e.g. ["wsl", "claude"], whose quoting we cannot know).
        if system and len(system) <= _MAX_ARGV_SYSTEM and not shim and not user_command:
            flags += ["--system-prompt", system]
            stdin = user
        elif system:
            stdin = f"{system}\n\n---\n\n{user}"
        else:
            stdin = user
        if self._cfg.model:
            if shim and any(c in self._cfg.model for c in _CMD_META):
                raise LLMError("llm.claude_cli.model contains characters unsafe for cmd.exe")
            flags += ["--model", self._cfg.model]
        args: str | list[str] = _cmd_shim_line(prefix + flags) if shim else [*prefix, *flags]

        env = dict(os.environ)
        env["NO_COLOR"] = "1"
        timeout = self._cfg.timeout_s
        try:
            with tempfile.TemporaryDirectory(prefix="worklens-llm-") as cwd:
                proc = subprocess.run(
                    args,
                    input=stdin,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=cwd,
                    env=env,
                    timeout=timeout,
                )
        except subprocess.TimeoutExpired:
            raise LLMError(
                f"claude CLI timed out after {timeout}s (llm.claude_cli.timeout_s)"
            ) from None  # TimeoutExpired.cmd holds argv (may include the system prompt)
        except OSError as e:
            raise LLMError(f"could not run claude CLI: {safe_error_text(str(e))}") from e

        if proc.returncode != 0:
            detail = safe_error_text(proc.stderr or "") or _stdout_summary(proc.stdout or "")
            raise LLMError(f"claude CLI failed (exit code {proc.returncode}): {detail}")
        try:
            data = json.loads(proc.stdout)
        except (json.JSONDecodeError, TypeError) as e:
            raise LLMError(
                f"claude CLI returned invalid JSON ({len(proc.stdout or '')} chars of output)"
            ) from e
        if not isinstance(data, dict):
            raise LLMError("claude CLI returned unexpected JSON (expected an object)")
        result = data.get("result")
        if data.get("is_error"):
            subtype = data.get("subtype") or "error"
            raise LLMError(
                f"claude CLI reported an error ({subtype}): {safe_error_text(str(result or ''))}"
            )
        if not isinstance(result, str):
            raise LLMError(
                f"claude CLI output has no 'result' text (subtype={data.get('subtype')!r})"
            )
        return result
