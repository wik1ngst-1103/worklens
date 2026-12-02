"""Collapse Claude Code session cwds into projects (spec 6.2)."""

from __future__ import annotations

import fnmatch
import re
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

GitRunner = Callable[[list[str], str], str | None]

_SEP_RE = re.compile(r"[\\/]")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_CLAUDE_WT_RE = re.compile(r"^(?P<root>.+?)[\\/]\.claude[\\/]worktrees[\\/][^\\/]+")


@dataclass(frozen=True)
class ProjectRef:
    id: str
    name: str


def _deny_norm(s: str) -> str:
    return s.replace("\\", "/").casefold()


def is_denied(name: str, pid: str, patterns: Iterable[str]) -> bool:
    """Whether a project matches ``projects.deny_projects``: a glob matched against its name
    or its id, case-insensitively and with ``\\`` and ``/`` treated alike. The one rule used
    by ingest, reports, run-due, the CLI and MCP."""
    n, i = _deny_norm(name), _deny_norm(pid)
    for pat in patterns:
        p = _deny_norm(pat)
        if fnmatch.fnmatchcase(n, p) or fnmatch.fnmatchcase(i, p):
            return True
    return False


def is_denied_ref(ref: ProjectRef, patterns: Iterable[str]) -> bool:
    return is_denied(ref.name, ref.id, patterns)


def default_git_runner(args: list[str], cwd: str) -> str | None:
    """Run ``git <args>`` in ``cwd``; stripped stdout on success, else None."""
    try:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _strip(path: str) -> str:
    stripped = path.rstrip("\\/")
    return stripped if stripped else path


def _basename(path: str) -> str:
    return _SEP_RE.split(_strip(path))[-1]


def _parent(path: str) -> str:
    path = _strip(path)
    matches = list(_SEP_RE.finditer(path))
    if not matches:
        return path
    idx = matches[-1].start()
    return path[:idx] if idx > 0 else path[0]


def _ref(root: str) -> ProjectRef:
    pid = _strip(root)
    return ProjectRef(id=pid, name=_basename(pid) or "unknown")


def _adopt_style(root: str, cwd: str) -> str:
    """Make a git-derived root use the separator and drive-letter style of ``cwd``."""
    if _DRIVE_RE.match(cwd) or (("\\" in cwd) and ("/" not in cwd)):
        root = root.replace("/", "\\")
        if _DRIVE_RE.match(cwd) and _DRIVE_RE.match(root):
            root = cwd[0] + root[1:]
    return root


def _norm(path: str, fold: bool) -> str:
    out = _strip(path).replace("\\", "/")
    return out.lower() if fold else out


def _match_alias(cwd: str, aliases: dict[str, str]) -> str | None:
    fold = bool(_DRIVE_RE.match(cwd))
    target = _norm(cwd, fold)
    for pattern, name in aliases.items():
        pat = pattern.replace("\\", "/")
        if fnmatch.fnmatchcase(target, pat.lower() if fold else pat):
            return name
    return None


def _dir_exists(cwd: str) -> bool:
    try:
        return Path(cwd).is_dir()
    except (OSError, ValueError):
        return False


def _git_root(cwd: str, runner: GitRunner) -> str | None:
    common = runner(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd)
    if common:
        common = _strip(common)
        if _basename(common) == ".git":
            return _parent(common)
    return runner(["rev-parse", "--show-toplevel"], cwd)


def _longest_known_root(cwd: str, known_roots: Iterable[str]) -> str | None:
    fold = bool(_DRIVE_RE.match(cwd))
    target = _norm(cwd, fold)
    best: str | None = None
    for root in known_roots:
        if not root.strip("\\/ "):
            continue
        r = _norm(root, fold)
        if target == r or target.startswith(r + "/"):
            if best is None or len(r) > len(_norm(best, fold)):
                best = root
    return best


def resolve_project(
    cwd: str,
    *,
    aliases: dict[str, str],
    known_roots: Iterable[str] = (),
    git_runner: GitRunner | None = None,
) -> ProjectRef:
    """Map a session ``cwd`` to a project. Never raises for odd input."""
    cwd = cwd.strip()
    if not cwd:
        return ProjectRef(id="", name="unknown")

    alias = _match_alias(cwd, aliases)
    if alias is not None:
        return ProjectRef(id="alias:" + alias, name=alias)

    if _dir_exists(cwd):
        root = _git_root(cwd, git_runner or default_git_runner)
        if root:
            return _ref(_adopt_style(root, cwd))

    match = _CLAUDE_WT_RE.match(cwd)
    if match:
        return _ref(match.group("root"))

    known = _longest_known_root(cwd, known_roots)
    if known is not None:
        return _ref(known)

    return _ref(cwd)
