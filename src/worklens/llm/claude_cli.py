"""Default provider: the user's own Claude Code CLI in print mode (no extra API key)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from worklens.config import Config
from worklens.llm.base import LLMError, safe_error_text

# argv on Windows is limited (~32k chars); longer system prompts travel on stdin instead.
_MAX_ARGV_SYSTEM = 8000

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
    8000 chars, or when the executable is a Windows ``.cmd``/``.bat`` shim (cmd.exe
    re-parses argv), it is prepended to stdin instead. The user prompt always goes
    via stdin. Each call runs in a fresh empty temporary directory. Prompts are
    never logged.
    """

    name = "claude_cli"

    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg.llm.claude_cli

    def _resolve(self) -> tuple[list[str], bool]:
        """Return (argv prefix, runs-through-cmd.exe)."""
        if self._cfg.command:
            return list(self._cfg.command), False
        if self._cfg.path:
            if not Path(self._cfg.path).is_file():
                raise LLMError(
                    f"llm.claude_cli.path points to a missing file: {self._cfg.path}. "
                    "Fix llm.claude_cli.path or unset it."
                )
            return self._wrap(self._cfg.path)
        found = shutil.which("claude")
        if found:
            return self._wrap(found)
        for loc in _common_locations():
            if loc.is_file():
                return self._wrap(str(loc))
        raise LLMError(_NOT_FOUND)

    @staticmethod
    def _wrap(exe: str) -> tuple[list[str], bool]:
        if _is_windows() and Path(exe).suffix.lower() in (".cmd", ".bat"):
            return [os.environ.get("COMSPEC", "cmd.exe"), "/c", exe], True
        return [exe], False

    def complete(self, system: str, user: str, *, json_schema: dict[str, Any] | None = None) -> str:
        # json_schema is not forwarded: output is validated by the pipeline instead.
        cmd, via_shell = self._resolve()
        args = [
            *cmd,
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--safe-mode",
        ]
        if system and len(system) <= _MAX_ARGV_SYSTEM and not via_shell:
            args += ["--system-prompt", system]
            stdin = user
        elif system:
            stdin = f"{system}\n\n---\n\n{user}"
        else:
            stdin = user
        if self._cfg.model:
            args += ["--model", self._cfg.model]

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
            detail = safe_error_text(proc.stderr or "") or safe_error_text(proc.stdout or "")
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
