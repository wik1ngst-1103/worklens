import os
import shutil
import subprocess
from pathlib import Path

import pytest

from worklens.projects import ProjectRef, resolve_project


class FakeGit:
    def __init__(self, mapping: dict[tuple[str, ...], str | None] | None = None) -> None:
        self.mapping = mapping or {}
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, args: list[str], cwd: str) -> str | None:
        self.calls.append((args, cwd))
        return self.mapping.get(tuple(args))


COMMON = ("rev-parse", "--path-format=absolute", "--git-common-dir")
TOPLEVEL = ("rev-parse", "--show-toplevel")


def test_alias_wins(tmp_path: Path) -> None:
    cwd = tmp_path / "adscivil-cde" / "BE" / "src"
    cwd.mkdir(parents=True)
    git = FakeGit({COMMON: str(tmp_path / "other" / ".git")})
    ref = resolve_project(str(cwd), aliases={"*/adscivil-cde*": "CDE"}, git_runner=git)
    assert ref == ProjectRef(id="alias:CDE", name="CDE")
    assert git.calls == []


def test_alias_collapses_many_cwds() -> None:
    aliases = {"*/adscivil-cde*": "CDE"}
    a = resolve_project("/mnt/data/x/adscivil-cde/BE/src", aliases=aliases)
    b = resolve_project("/home/u/adscivil-cde-wt", aliases=aliases)
    assert a.id == b.id == "alias:CDE"


def test_alias_first_match_wins() -> None:
    ref = resolve_project("/a/b/c", aliases={"*/b/*": "One", "*/c": "Two"})
    assert ref.name == "One"


def test_alias_windows_path_backslashes_and_case() -> None:
    ref = resolve_project("C:\\Work\\ADSCivil-CDE\\BE", aliases={"c:/work/adscivil-cde*": "CDE"})
    assert ref.id == "alias:CDE"


def test_alias_posix_is_case_sensitive() -> None:
    ref = resolve_project("/a/Repo", aliases={"*/repo": "X"})
    assert ref.name == "Repo"


def test_worktree_collapses_via_git_common_dir(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    git = FakeGit({COMMON: str(tmp_path / "main" / ".git")})
    ref = resolve_project(str(wt), aliases={}, git_runner=git)
    assert ref == ProjectRef(id=str(tmp_path / "main"), name="main")
    assert git.calls[0][1] == str(wt)


def test_subdir_collapses_to_repo_root(tmp_path: Path) -> None:
    sub = tmp_path / "repo" / "BE" / "src"
    sub.mkdir(parents=True)
    git = FakeGit({COMMON: str(tmp_path / "repo" / ".git")})
    ref = resolve_project(str(sub), aliases={}, git_runner=git)
    assert ref.id == str(tmp_path / "repo")
    assert ref.name == "repo"


def test_non_dot_git_common_dir_uses_toplevel(tmp_path: Path) -> None:
    sub = tmp_path / "sup" / "mod"
    sub.mkdir(parents=True)
    git = FakeGit(
        {
            COMMON: str(tmp_path / "sup" / ".git" / "modules" / "mod"),
            TOPLEVEL: str(tmp_path / "sup" / "mod"),
        }
    )
    ref = resolve_project(str(sub), aliases={}, git_runner=git)
    assert ref.id == str(tmp_path / "sup" / "mod")
    assert ref.name == "mod"


def test_toplevel_failure_continues_to_cwd(tmp_path: Path) -> None:
    sub = tmp_path / "bare"
    sub.mkdir()
    git = FakeGit({COMMON: str(tmp_path / "bare.git")})
    ref = resolve_project(str(sub), aliases={}, git_runner=git)
    assert ref.id == str(sub)


def test_claude_worktree_pattern_without_git() -> None:
    git = FakeGit()
    ref = resolve_project("/gone/app/.claude/worktrees/fix-x/BE", aliases={}, git_runner=git)
    assert ref == ProjectRef(id="/gone/app", name="app")
    assert git.calls == []


def test_known_root_prefix_fallback() -> None:
    ref = resolve_project(
        "/gone/app/BE/src",
        aliases={},
        known_roots=["/gone", "/gone/app", "/other"],
        git_runner=FakeGit(),
    )
    assert ref == ProjectRef(id="/gone/app", name="app")


def test_known_root_component_boundary() -> None:
    ref = resolve_project(
        "/a/application/src", aliases={}, known_roots=["/a/app"], git_runner=FakeGit()
    )
    assert ref.id == "/a/application/src"


def test_known_root_separator_insensitive() -> None:
    ref = resolve_project(
        "C:\\repo\\app\\src", aliases={}, known_roots=["C:/repo/app"], git_runner=FakeGit()
    )
    assert ref.name == "app"


def test_windows_path() -> None:
    ref = resolve_project("C:\\repo\\app\\.claude\\worktrees\\fix", aliases={})
    assert ref == ProjectRef(id="C:\\repo\\app", name="app")


def test_windows_plain_path_keeps_backslashes_and_strips_trailing() -> None:
    ref = resolve_project("C:\\Users\\u\\proj\\", aliases={})
    assert ref == ProjectRef(id="C:\\Users\\u\\proj", name="proj")


def test_wsl_unc_path_never_calls_git() -> None:
    git = FakeGit()
    ref = resolve_project("\\\\wsl$\\Ubuntu\\home\\u\\proj", aliases={}, git_runner=git)
    assert ref.name == "proj"
    assert git.calls == []


def test_git_failure_falls_back_to_cwd(tmp_path: Path) -> None:
    git = FakeGit()
    ref = resolve_project(str(tmp_path), aliases={}, git_runner=git)
    assert ref == ProjectRef(id=str(tmp_path), name=tmp_path.name)
    assert git.calls


@pytest.mark.parametrize("cwd", ["", "relative/dir", "/", "   "])
def test_odd_input_never_raises(cwd: str) -> None:
    ref = resolve_project(cwd, aliases={}, git_runner=FakeGit())
    assert isinstance(ref, ProjectRef)
    assert ref.name


def test_empty_cwd() -> None:
    assert resolve_project("", aliases={}) == ProjectRef(id="", name="unknown")


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_real_git_worktree(tmp_path: Path) -> None:
    repo = tmp_path / "main-repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=env)

    git("init", "-q")
    (repo / "f.txt").write_text("x")
    git("add", "f.txt")
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    wt = tmp_path / "wt"
    git("worktree", "add", "-q", str(wt), "-b", "side")
    sub = repo / "pkg" / "inner"
    sub.mkdir(parents=True)

    root = repo.resolve()
    for cwd in (wt, sub, repo):
        ref = resolve_project(str(cwd), aliases={})
        assert Path(ref.id).resolve() == root
        assert ref.name == "main-repo"


def test_git_root_adopts_windows_style_of_cwd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("worklens.projects._dir_exists", lambda _cwd: True)
    git = FakeGit({COMMON: "c:/repo/.git"})
    via_git = resolve_project("C:\\repo\\src", aliases={}, git_runner=git)
    no_git = resolve_project("C:\\repo\\.claude\\worktrees\\x", aliases={})
    assert via_git == ProjectRef(id="C:\\repo", name="repo")
    assert via_git.id == no_git.id


def test_toplevel_adopts_windows_style_of_cwd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("worklens.projects._dir_exists", lambda _cwd: True)
    git = FakeGit({COMMON: "C:/repo/.git/modules/m", TOPLEVEL: "C:/repo/m"})
    ref = resolve_project("C:\\repo\\m\\src", aliases={}, git_runner=git)
    assert ref == ProjectRef(id="C:\\repo\\m", name="m")


# --- deny matching (one rule everywhere) -----------------------------------------------------


@pytest.mark.parametrize(
    ("name", "pid", "patterns", "expected"),
    [
        ("acme-portal", "/srv/acme-portal", ["acme-*"], True),
        ("acme-portal", "/srv/acme-portal", ["ACME-*"], True),  # case-insensitive
        ("Acme-Portal", "/srv/Acme-Portal", ["acme-portal"], True),
        ("x", "/srv/secret/x", ["/SRV/secret/*"], True),  # by id
        ("x", "C:\\Work\\Secret\\x", ["c:/work/secret/*"], True),  # separators normalised
        ("x", "/srv/secret/x", ["\\srv\\secret\\x"], True),
        ("acme-portal", "/srv/acme-portal", ["data-*"], False),
        ("acme-portal", "/srv/acme-portal", [], False),
    ],
)
def test_is_denied(name: str, pid: str, patterns: list[str], expected: bool) -> None:
    from worklens.projects import is_denied

    assert is_denied(name, pid, patterns) is expected
