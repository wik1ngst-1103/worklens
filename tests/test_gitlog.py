from __future__ import annotations

import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from worklens.gitlog import Commit, commits_in, default_author_emails
from worklens.periods import Period

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

ME = "me@example.com"
OTHER = "other@example.com"


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> None:
    full_env = {**os.environ, **(env or {})}
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@x.io",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, env=full_env,
    )  # fmt: skip


def _commit(repo: Path, subject: str, date: str, email: str = ME) -> None:
    env = {
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_DATE": date,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_EMAIL": email,
    }
    _git(repo, "commit", "--allow-empty", "-m", subject, env=env)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True, capture_output=True)
    return r


def _utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def test_commits_filtered_by_period_and_author(repo: Path) -> None:
    _commit(repo, "before", "2026-11-01T10:00:00+00:00")
    _commit(repo, "second", "2026-11-03T10:00:00+00:00")
    _commit(repo, "first", "2026-11-02T10:00:00+00:00")
    _commit(repo, "theirs", "2026-11-02T11:00:00+00:00", OTHER)
    _commit(repo, "after", "2026-11-10T10:00:00+00:00")
    p = Period(_utc(2026, 11, 2), _utc(2026, 11, 9), "week")
    got = commits_in(str(repo), p, [ME])
    assert [c.subject for c in got] == ["first", "second"]
    assert all(isinstance(c, Commit) and c.ts.utcoffset() is not None for c in got)
    assert got[0].ts == _utc(2026, 11, 2, 10)
    assert len(got[0].sha) == 40
    both = commits_in(str(repo), p, [ME, OTHER])
    assert [c.subject for c in both] == ["first", "theirs", "second"]
    assert commits_in(str(repo), p, []) == []  # no known author: never everyone's commits


def test_half_open_end_boundary(repo: Path) -> None:
    _commit(repo, "at-start", "2026-11-02T00:00:00+00:00")
    _commit(repo, "at-end", "2026-11-09T00:00:00+00:00")
    p = Period(_utc(2026, 11, 2), _utc(2026, 11, 9), "week")
    assert [c.subject for c in commits_in(str(repo), p, [ME])] == ["at-start"]


def test_non_utc_period(repo: Path) -> None:
    tz = ZoneInfo("Asia/Ho_Chi_Minh")
    # 2026-11-02 00:30 +07 == 2026-11-01 17:30 UTC -> inside Nov 2 local day
    _commit(repo, "in", "2026-11-02T00:30:00+07:00")
    # 2026-11-01 23:30 +07 -> previous local day
    _commit(repo, "out", "2026-11-01T23:30:00+07:00")
    p = Period(datetime(2026, 11, 2, tzinfo=tz), datetime(2026, 11, 3, tzinfo=tz), "day")
    assert [c.subject for c in commits_in(str(repo), p, [ME])] == ["in"]


def test_subject_returned_verbatim(repo: Path) -> None:
    _commit(repo, "fix: token=abc123 café | x", "2026-11-02T10:00:00+00:00")
    p = Period(_utc(2026, 11, 2), _utc(2026, 11, 3), "day")
    assert commits_in(str(repo), p, [ME])[0].subject == "fix: token=abc123 café | x"


def test_missing_or_non_repo_returns_empty(tmp_path: Path) -> None:
    p = Period(_utc(2026, 11, 2), _utc(2026, 11, 3), "day")
    assert commits_in(str(tmp_path / "nope"), p, [ME]) == []
    assert commits_in("alias:foo", p, [ME]) == []
    plain = tmp_path / "plain"
    plain.mkdir()
    assert commits_in(str(plain), p, [ME]) == []


def test_git_missing_returns_empty(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    p = Period(_utc(2026, 11, 2), _utc(2026, 11, 3), "day")
    assert commits_in(str(repo), p, [ME]) == []
    assert default_author_emails() == []


def test_default_author_emails_returns_list() -> None:
    assert isinstance(default_author_emails(), list)


def test_author_email_matched_literally(repo: Path) -> None:
    plus = "123+me@users.noreply.github.com"
    _commit(repo, "plus", "2026-11-02T10:00:00+00:00", plus)
    _commit(repo, "skew", "2026-11-02T11:00:00+00:00", "xme@example.com")
    _commit(repo, "mine", "2026-11-02T12:00:00+00:00", ME)
    p = Period(_utc(2026, 11, 2), _utc(2026, 11, 3), "day")
    assert [c.subject for c in commits_in(str(repo), p, [plus])] == ["plus"]
    assert [c.subject for c in commits_in(str(repo), p, [ME])] == ["mine"]
