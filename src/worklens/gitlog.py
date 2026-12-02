"""Commits per report period, used as evidence for the digest."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from worklens.periods import Period

_SEP = "\x1f"
_LOG_TIMEOUT = 15
_CONFIG_TIMEOUT = 5
# git stops walking at the first commit older than --since, so clock skew or
# rebased history can hide in-range commits; widen git's window and filter exactly.
_SLOP = timedelta(days=1)


@dataclass(frozen=True)
class Commit:
    sha: str
    ts: datetime
    subject: str


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def commits_in(repo_root: str, period: Period, author_emails: list[str]) -> list[Commit]:
    """Non-merge commits by ``author_emails`` in ``[period.start, period.end)``, oldest first.

    Returns ``[]`` for anything unusable (alias ids, missing dirs, non-repos, no git) and
    when ``author_emails`` is empty (never everyone's commits).
    """
    if not author_emails:
        return []
    try:
        if not Path(repo_root).is_dir():
            return []
    except (OSError, ValueError):
        return []
    cmd = [
        "git", "-C", repo_root, "-c", "log.showSignature=false", "log",
        "--no-color", "--no-merges", "--fixed-strings",
        f"--since={_iso_utc(period.start - _SLOP)}", f"--until={_iso_utc(period.end + _SLOP)}",
        f"--pretty=%H{_SEP}%aI{_SEP}%s",
    ]  # fmt: skip
    cmd += [f"--author=<{e}>" for e in author_emails]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=_LOG_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    out: list[Commit] = []
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        parts = line.split(_SEP, 2)
        if len(parts) != 3:
            continue
        try:
            ts = datetime.fromisoformat(parts[1]).astimezone(UTC)
        except ValueError:
            continue
        if period.start <= ts < period.end:
            out.append(Commit(parts[0], ts, parts[2]))
    out.sort(key=lambda c: c.ts)
    return out


def default_author_emails() -> list[str]:
    """The global ``git config user.email`` as a one-item list, or ``[]``."""
    try:
        proc = subprocess.run(
            ["git", "config", "--global", "user.email"],
            capture_output=True, timeout=_CONFIG_TIMEOUT, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    email = proc.stdout.decode("utf-8", errors="replace").strip()
    return [email] if email else []
