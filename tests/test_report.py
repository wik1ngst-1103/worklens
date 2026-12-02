from __future__ import annotations

import io
import json
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pypdf import PdfReader

from fakes import FakeProvider, digest_json
from worklens.config import Config
from worklens.digest.brief import SessionBrief
from worklens.digest.schema import Feature, PeriodSummary, ProjectDigest, Technique
from worklens.gitlog import Commit
from worklens.periods import Period
from worklens.projects import ProjectRef
from worklens.report import build_report, render_pdf, report_filename
from worklens.report.charts import hours_by_project_png
from worklens.report.i18n import STRINGS, fmt_hours, t
from worklens.report.model import ProjectSection, ReportData, ReportSections, Totals
from worklens.store import repo
from worklens.store.db import connect
from worklens.timeline import Segment

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SECRET_ROOT = "/srv/secret-root"
A = ProjectRef(f"{SECRET_ROOT}/acme-portal", "acme-portal")
B = ProjectRef(f"{SECRET_ROOT}/data-pipeline", "data-pipeline")
SA1 = "11111111-1111-4111-8111-111111111111"
SA2 = "22222222-2222-4222-8222-222222222222"
SB1 = "33333333-3333-4333-8333-333333333333"
SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
NOW = datetime(2026, 11, 10, 9, 0, tzinfo=TZ)


def L(month: int, day: int, h: int = 0, m: int = 0) -> datetime:
    return datetime(2026, month, day, h, m, tzinfo=TZ)


WEEK = Period(L(11, 2), L(11, 9), "week")


def add_session(
    conn: sqlite3.Connection,
    sid: str,
    project: ProjectRef,
    start: datetime,
    minutes: float,
    title: str,
) -> None:
    end = start + timedelta(minutes=minutes)
    repo.upsert_session(conn, repo.SessionRow(sid, project.id, start, end, minutes, title, "main"))
    repo.add_segments(conn, sid, project.id, [Segment(start, end)])
    brief = SessionBrief(
        session_id=sid,
        project_id=project.id,
        start=start,
        end=end,
        ai_title=title,
        branch="main",
        prompts=["làm tính năng"],
        files_changed=["src/app.py"],
        commands=["pytest -q"],
        research=[],
        errors=[],
        active_minutes=minutes,
    )
    repo.add_brief(conn, brief, start, end)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(tmp_path / "t.db")
    repo.upsert_project(c, A)
    repo.upsert_project(c, B)
    add_session(c, SA1, A, L(11, 3, 9), 60, "Đăng nhập OAuth")
    add_session(c, SA2, A, L(11, 4, 14), 30, "Sửa lỗi giỏ hàng")
    add_session(c, SB1, B, L(11, 5, 10), 90, "ETL hằng đêm")
    yield c
    c.close()


@pytest.fixture
def commits(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Commit]]:
    """(project_id, commit) pairs returned by the faked git log."""
    store: list[tuple[str, Commit]] = [
        (A.id, Commit(SHA, L(11, 3, 10).astimezone(TZ), f"feat: oauth login in {A.id}/src")),
    ]

    def fake(repo_root: str, period: Period, author_emails: list[str]) -> list[Commit]:
        assert author_emails, "author emails must never be empty"
        return [c for pid, c in store if pid == repo_root and period.contains(c.ts)]

    monkeypatch.setattr("worklens.gitlog.commits_in", fake)
    return store


def cfg(**report: Any) -> Config:
    c = Config()
    c.git.author_emails = ["me@example.com"]
    c.report.author = "Nguyễn Văn A"
    for k, v in report.items():
        setattr(c.report, k, v)
    return c


DIGESTS: dict[str, dict[str, Any]] = {
    "acme-portal": {
        "domain": "Thương mại điện tử",
        "scope": "Cổng bán hàng",
        "features": [
            {
                "name": "Đăng nhập OAuth",
                "status": "done",
                "description": "Đăng nhập bằng Google",
                "sessions": [SA1, SA2],
                "evidence": [SA1],
            },
            {
                "name": "Giỏ hàng",
                "status": "in_progress",
                "description": "Sửa lỗi tính tổng",
                "sessions": [SA2],
                "evidence": [SA2],
            },
        ],
        "bugfixes": [
            {"title": "Tổng tiền sai", "cause": "làm tròn", "fix": "Decimal", "evidence": [SA2]}
        ],
        "growth": ["Thêm kiểm thử tích hợp"],
        "techniques": [{"name": "Pytest", "where": "kiểm thử API", "purpose": "kiểm thử tự động"}],
        "research": [],
        "blockers": ["Chờ khóa API thanh toán"],
        "next_steps": ["Hoàn thiện giỏ hàng"],
    },
    "data-pipeline": {
        "domain": "Dữ liệu",
        "scope": "ETL",
        "features": [
            {
                "name": "ETL hằng đêm",
                "status": "planned",
                "description": "Lịch chạy",
                "sessions": [SB1],
                "evidence": [SB1],
            }
        ],
        "techniques": [{"name": "pytest", "where": "kiểm thử ETL", "purpose": ""}],
        "research": [],
    },
}


def responder_for(digests: dict[str, dict[str, Any]]) -> Callable[[str, str], str]:
    def respond(system: str, user: str) -> str:
        if "executive_summary" in system:
            return json.dumps(
                {
                    "executive_summary": "Tuần này hoàn thành đăng nhập OAuth.",
                    "next_period_plan": ["Phát hành bản beta"],
                },
                ensure_ascii=False,
            )
        for name, d in digests.items():
            if name in user:
                return digest_json(**d)
        raise AssertionError("unexpected prompt")

    return respond


def pdf_text(path: Path) -> str:
    reader = PdfReader(str(path))
    return "\n".join(p.extract_text() or "" for p in reader.pages)


def flat(text: str) -> str:
    """Extracted text with line breaks collapsed (wrapped cells split phrases)."""
    return " ".join(text.split())


def build(
    conn: sqlite3.Connection,
    c: Config,
    *,
    llm: bool = True,
    digests: dict[str, dict[str, Any]] | None = None,
    period: Period = WEEK,
    project_ids: list[str] | None = None,
) -> ReportData:
    provider = FakeProvider(responder=responder_for(digests or DIGESTS)) if llm else None
    return build_report(conn, c, period, project_ids, provider=provider, now=NOW)


def render(data: ReportData, tmp_path: Path, name: str = "r.pdf") -> str:
    out = render_pdf(data, tmp_path / name)
    assert out.exists()
    return flat(pdf_text(out))


# --- tests --------------------------------------------------------------------------------


def test_render_vietnamese_text_extractable(
    conn: sqlite3.Connection, commits: list[Any], tmp_path: Path
) -> None:
    data = build(conn, cfg())
    text = render(data, tmp_path)
    assert "Tóm tắt điều hành" in text
    assert "Kỹ thuật & công nghệ đã dùng" in text
    assert "Báo cáo công việc" in text
    assert "Nguyễn Văn A" in text
    assert "Tuần này hoàn thành đăng nhập OAuth." in text
    assert "acme-portal" in text and "data-pipeline" in text
    assert "Hoàn thành" in text and "Đang làm" in text and "Dự kiến" in text
    assert "Ước lượng thời gian dựa trên hoạt động phiên Claude Code" in text
    # the font is embedded (not a base-14 fallback)
    reader = PdfReader(str(tmp_path / "r.pdf"))
    fonts = {
        str(f["/BaseFont"])
        for p in reader.pages
        for f in p["/Resources"]["/Font"].values()  # type: ignore[index]
    }
    assert any("NotoSans" in f for f in fonts)


def test_research_section_hidden_when_empty(
    conn: sqlite3.Connection, commits: list[Any], tmp_path: Path
) -> None:
    text = render(build(conn, cfg()), tmp_path, "a.pdf")
    assert "Tìm hiểu & nghiên cứu thêm" not in text

    digests = json.loads(json.dumps(DIGESTS))
    digests["acme-portal"]["research"] = [
        {
            "topic": "PKCE",
            "summary": "Mã xác minh cho OAuth",
            "why": "bảo mật ứng dụng công khai",
            "applied_to": "đăng nhập",
            "evidence": [SA1],
        }
    ]
    conn.execute("DELETE FROM digests")  # same inputs: drop the cached digests
    data = build(conn, cfg(), digests=digests)
    assert [(r.project, r.topic) for r in data.research] == [("acme-portal", "PKCE")]
    text = render(data, tmp_path, "b.pdf")
    assert "Tìm hiểu & nghiên cứu thêm" in text
    assert "PKCE" in text and "Mã xác minh cho OAuth" in text


def test_toggles_hide_blockers_next_steps_appendix(
    conn: sqlite3.Connection, commits: list[Any], tmp_path: Path
) -> None:
    on = render(build(conn, cfg()), tmp_path, "on.pdf")
    assert "Vướng mắc & rủi ro" in on and "Chờ khóa API thanh toán" in on
    assert "Kế hoạch kỳ tới" in on
    assert "Phụ lục" not in on  # appendix defaults to off

    c = cfg(sections=ReportSections(blockers=False, next_steps=False, appendix=False))
    data = build(conn, c)
    assert data.appendix is None
    off = render(data, tmp_path, "off.pdf")
    assert "Vướng mắc & rủi ro" not in off and "Chờ khóa API thanh toán" not in off
    assert "Kế hoạch kỳ tới" not in off
    assert "Phụ lục" not in off


def test_appendix_shown_when_enabled(
    conn: sqlite3.Connection, commits: list[Any], tmp_path: Path
) -> None:
    data = build(conn, cfg(sections=ReportSections(appendix=True)))
    assert data.appendix is not None
    assert {s.title for s in data.appendix.sessions} == {
        "Đăng nhập OAuth",
        "Sửa lỗi giỏ hàng",
        "ETL hằng đêm",
    }
    assert [c.sha for c in data.appendix.commits] == [SHA[:7]]
    text = render(data, tmp_path)
    assert "Phụ lục" in text
    assert "Sửa lỗi giỏ hàng" in text
    assert SHA[:7] in text and "feat: oauth login" in text


def test_no_llm_mode_has_sessions_and_commits(
    conn: sqlite3.Connection, commits: list[Any], tmp_path: Path
) -> None:
    data = build(conn, cfg(), llm=False)  # appendix off in config: still included
    assert data.summary is None
    assert all(p.digest is None for p in data.projects)
    assert data.techniques == [] and data.research == []
    assert data.appendix is not None
    assert len(data.appendix.sessions) == 3
    assert len(data.appendix.commits) == 1
    assert data.totals == Totals(projects=2, sessions=3, hours=3.0)
    text = render(data, tmp_path)
    assert "ETL hằng đêm" in text and "Đăng nhập OAuth" in text
    assert "feat: oauth login" in text
    assert "Phụ lục" in text


def test_feature_hours_split(conn: sqlite3.Connection, commits: list[Any], tmp_path: Path) -> None:
    data = build(conn, cfg())
    a = next(p for p in data.projects if p.ref.name == "acme-portal")
    # SA1 (60 min) only in feature 1; SA2 (30 min) shared by two features -> 15 min each
    assert a.feature_hours == pytest.approx({"Đăng nhập OAuth": 1.25, "Giỏ hàng": 0.25})
    assert a.hours == pytest.approx(1.5)
    b = next(p for p in data.projects if p.ref.name == "data-pipeline")
    assert b.feature_hours == pytest.approx({"ETL hằng đêm": 1.5})


def test_feature_hours_clipped_to_period(tmp_path: Path, commits: list[Any]) -> None:
    c = connect(tmp_path / "clip.db")
    repo.upsert_project(c, A)
    add_session(c, SA1, A, L(11, 8, 23, 30), 60, "qua nửa đêm")  # 30 min fall in WEEK
    digests = {"acme-portal": {"features": [
        {"name": "F", "status": "done", "sessions": [SA1], "evidence": [SA1]}
    ]}}  # fmt: skip
    data = build(c, cfg(), digests=digests)
    assert data.projects[0].hours == pytest.approx(0.5)
    assert data.projects[0].feature_hours == pytest.approx({"F": 0.5})
    c.close()


def test_techniques_deduplicated(conn: sqlite3.Connection, commits: list[Any]) -> None:
    data = build(conn, cfg())
    rows = [r for r in data.techniques if r.name.casefold() == "pytest"]
    assert len(rows) == 1
    assert rows[0].where == ["acme-portal: kiểm thử API", "data-pipeline: kiểm thử ETL"]
    assert rows[0].purpose == "kiểm thử tự động"


def test_hours_formatting_vi_en() -> None:
    assert fmt_hours(1.3, "vi") == "~1,5 giờ"
    assert fmt_hours(1.3, "en") == "~1.5 h"
    assert fmt_hours(2.0, "vi") == "~2,0 giờ"
    assert fmt_hours(1.76, "en") == "~2.0 h"
    assert fmt_hours(0.75, "vi") == "~1,0 giờ"  # ties round half up
    assert fmt_hours(0.1, "vi") == "<0,5 giờ"
    assert fmt_hours(0.1, "en") == "<0.5 h"
    assert fmt_hours(0.0, "en") == "0 h"
    assert fmt_hours(1.3, "vi", unit=False) == "~1,5"


def test_filename() -> None:
    assert report_filename(WEEK, None) == "worklens_2026-11-02_2026-11-08.pdf"
    assert (
        report_filename(WEEK, ["Kho Dữ liệu", "acme portal"])
        == "worklens_2026-11-02_2026-11-08_kho-du-lieu-acme-portal.pdf"
    )
    long = report_filename(WEEK, ["a" * 30, "b" * 30])
    suffix = long.removeprefix("worklens_2026-11-02_2026-11-08_").removesuffix(".pdf")
    assert len(suffix) <= 40 and not suffix.endswith("-")
    assert report_filename(WEEK, ["!!!"]) == "worklens_2026-11-02_2026-11-08.pdf"
    assert report_filename(WEEK, ["../../etc"]) == "worklens_2026-11-02_2026-11-08_etc.pdf"


def test_data_since_note_rendered(
    conn: sqlite3.Connection, commits: list[Any], tmp_path: Path
) -> None:
    data = build(conn, cfg(), llm=False)
    assert data.data_since is not None
    assert data.data_since.astimezone(TZ).date() == L(11, 3).date()
    assert "Dữ liệu chỉ có từ 03/11/2026" in render(data, tmp_path, "vi.pdf")
    en = build(conn, cfg(language="en"), llm=False)
    assert "Data available only from 3 Nov 2026" in render(en, tmp_path, "en.pdf")

    later = build(conn, cfg(), llm=False, period=Period(L(11, 4), L(11, 9), "custom"))
    assert later.data_since is None


def test_render_en_language(conn: sqlite3.Connection, commits: list[Any], tmp_path: Path) -> None:
    text = render(build(conn, cfg(language="en")), tmp_path)
    assert "Work report" in text
    assert "Executive summary" in text
    assert "Techniques & technologies used" in text
    assert "Done" in text and "In progress" in text and "Planned" in text
    assert "Time estimates based on Claude Code session activity" in text
    assert "Tóm tắt điều hành" not in text


def _manual_report(digest: ProjectDigest, lang: str = "vi") -> ReportData:
    return ReportData(
        period=WEEK,
        lang=lang,  # type: ignore[arg-type]
        author="tester",
        generated_at=NOW,
        summary=PeriodSummary(executive_summary=digest.scope, next_period_plan=[]),
        totals=Totals(projects=1, sessions=1, hours=1.0),
        projects=[ProjectSection(ref=A, hours=1.0, digest=digest, feature_hours={})],
        techniques=[],
        research=[],
        blockers=[],
        next_steps=[],
        appendix=None,
        data_since=None,
        sections=ReportSections(),
    )


def test_markup_and_secrets_escaped_in_pdf(tmp_path: Path) -> None:
    token = "ghp_" + "Ab1" * 12  # built at runtime: no literal secret in the repo
    digest = ProjectDigest(
        project="acme-portal",
        scope=f"<b>x</b> & {token}",
        features=[Feature(name="<i>feat</i>", status="done", description=f"a < b > c {token}")],
        techniques=[Technique(name="<para>", where="&amp;", purpose=token)],
    )
    data = _manual_report(digest)
    text = render(data, tmp_path)
    assert "<b>x</b> &" in text
    assert "<i>feat</i>" in text
    assert "a < b > c" in text
    assert "ghp_" not in text and token not in text
    assert "[REDACTED]" in text


def test_project_root_never_in_pdf(
    conn: sqlite3.Connection, commits: list[Any], tmp_path: Path
) -> None:
    digest = ProjectDigest(
        project="acme-portal",
        scope=f"Sửa {A.id}/src/app.py và thư mục {A.id}",
        growth=[f"cấu hình ở {SECRET_ROOT}/other/x.toml", f"Đã làm trong {A.id}."],
    )
    manual = render(_manual_report(digest), tmp_path, "m.pdf")
    assert SECRET_ROOT not in manual and "secret-root" not in manual

    data = build(conn, cfg(sections=ReportSections(appendix=True)))
    text = render(data, tmp_path, "b.pdf")
    assert SECRET_ROOT not in text and "secret-root" not in text
    raw = (tmp_path / "b.pdf").read_bytes()
    assert b"secret-root" not in raw


def test_denied_project_excluded(
    conn: sqlite3.Connection, commits: list[Any], tmp_path: Path
) -> None:
    c = cfg(sections=ReportSections(appendix=True))
    c.projects.deny_projects = ["data-*"]
    data = build(conn, c)
    assert [p.ref.name for p in data.projects] == ["acme-portal"]
    assert data.totals.projects == 1 and data.totals.sessions == 2
    assert data.totals.hours == pytest.approx(1.5)
    assert data.appendix is not None
    assert all(s.project == "acme-portal" for s in data.appendix.sessions)
    text = render(data, tmp_path)
    assert "data-pipeline" not in text and "ETL hằng đêm" not in text

    c.projects.deny_projects = [f"{SECRET_ROOT}/acme*"]  # by id as well
    assert [p.ref.name for p in build(conn, c, llm=False).projects] == ["data-pipeline"]


def test_project_ids_filter(conn: sqlite3.Connection, commits: list[Any]) -> None:
    data = build(conn, cfg(), llm=False, project_ids=[B.id])
    assert [p.ref.name for p in data.projects] == ["data-pipeline"]
    assert data.totals.sessions == 1


def test_i18n_keys_match() -> None:
    assert set(STRINGS["vi"]) == set(STRINGS["en"])
    assert t("section.summary", "vi") == "Tóm tắt điều hành"
    with pytest.raises(KeyError):
        t("no.such.key", "vi")


def test_totals_merge_cross_project_overlap(tmp_path: Path, commits: list[Any]) -> None:
    c = connect(tmp_path / "o.db")
    repo.upsert_project(c, A)
    repo.upsert_project(c, B)
    add_session(c, SA1, A, L(11, 3, 10), 60, "a")
    add_session(c, SA2, A, L(11, 3, 10, 30), 60, "a2")  # same project, overlapping
    add_session(c, SB1, B, L(11, 3, 10, 30), 60, "b")
    data = build(c, cfg(), llm=False)
    hours = {p.ref.name: p.hours for p in data.projects}
    assert hours == pytest.approx({"acme-portal": 1.5, "data-pipeline": 1.0})
    assert data.totals.hours == pytest.approx(1.5)
    assert data.totals.sessions == 3
    c.close()


def test_period_without_activity(conn: sqlite3.Connection, commits: list[Any]) -> None:
    empty = Period(L(11, 16), L(11, 23), "week")
    provider = FakeProvider()  # any call would fail
    data = build_report(conn, cfg(), empty, None, provider=provider, now=NOW)
    assert data.projects == [] and data.totals == Totals(0, 0, 0.0)
    assert data.summary is None and provider.calls == []


def test_empty_report_renders(conn: sqlite3.Connection, tmp_path: Path) -> None:
    empty = Period(L(11, 16), L(11, 23), "week")
    data = build_report(conn, cfg(), empty, None, provider=None, now=NOW)
    text = render(data, tmp_path)
    assert "Không có hoạt động trong kỳ" in text


def test_chart_png() -> None:
    rows = [(f"dự án {i}", float(i)) for i in range(1, 13)]
    png = hours_by_project_png(rows, "vi")
    assert png.startswith(b"\x89PNG")
    assert png == hours_by_project_png(rows, "vi")  # deterministic
    assert hours_by_project_png(rows[:3], "en").startswith(b"\x89PNG")
    from matplotlib import image as mpimg

    img = mpimg.imread(io.BytesIO(png), format="png")
    assert img.shape[0] > 100


def test_chart_groups_other() -> None:
    from worklens.report.charts import chart_rows

    rows = [(f"p{i}", float(i)) for i in range(1, 13)]
    out = chart_rows(rows, "vi")
    assert len(out) == 11
    assert out[0] == ("p12", 12.0)
    assert out[-1] == ("Khác", 3.0)  # p1 + p2
    assert chart_rows(rows, "en")[-1][0] == "Other"
    assert chart_rows(rows[:3], "vi") == [("p3", 3.0), ("p2", 2.0), ("p1", 1.0)]


def test_long_fields_do_not_break_layout(tmp_path: Path) -> None:
    long = "rất dài " * 2000
    url = "https://example.com/" + "a" * 500
    digest = ProjectDigest(
        project="acme-portal",
        scope=long,
        features=[Feature(name=url, status="done", description=long)],
    )
    text = render(_manual_report(digest), tmp_path)  # a too-tall table row would raise
    assert "…" in text


def test_chart_labels_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from worklens.digest.pipeline import RedactOpts
    from worklens.report import pdf as pdf_mod

    seen: list[list[tuple[str, float]]] = []
    real = pdf_mod.hours_by_project_png

    def spy(rows: list[tuple[str, float]], lang: Any) -> bytes:
        seen.append(rows)
        return real(rows, lang)

    monkeypatch.setattr(pdf_mod, "hours_by_project_png", spy)
    data = _manual_report(ProjectDigest(project="client-zeta"))
    ref = ProjectRef(f"{SECRET_ROOT}/client-zeta", "client-zeta")
    data = replace(
        data,
        projects=[replace(data.projects[0], ref=ref)],
        redact=RedactOpts(extra_patterns=("zeta",)),
    )
    text = render(data, tmp_path)
    assert seen == [[("client-[REDACTED]", 1.0)]]
    assert "zeta" not in text


def test_long_body_text_not_truncated(tmp_path: Path) -> None:
    scope = "ĐẦU " + " ".join(f"từ{i}" for i in range(400)) + " CUỐI"
    assert len(scope) > 2000
    text = render(_manual_report(ProjectDigest(project="acme-portal", scope=scope)), tmp_path)
    assert "ĐẦU" in text and "từ399 CUỐI" in text
    assert "…" not in text


def test_data_since_compares_local_dates(tmp_path: Path, commits: list[Any]) -> None:
    c = connect(tmp_path / "d.db")
    repo.upsert_project(c, A)
    add_session(c, SA1, A, L(11, 2, 9), 60, "đầu kỳ")  # 09:00 on the period's first day
    data = build(c, cfg(), llm=False)
    assert data.data_since is None
    c.close()


def test_pdf_root_scrub_handles_trailing_dot() -> None:
    from types import SimpleNamespace

    from worklens.report.pdf import _Clean

    data = SimpleNamespace(
        redact=SimpleNamespace(extra_patterns=(), redact_emails=False),
        projects=[SimpleNamespace(ref=ProjectRef("/code/acme", "acme"))],
    )
    clean = _Clean(data)  # type: ignore[arg-type]
    assert clean.text("worked in /code/acme.") == "worked in acme."
    assert clean.text("cd /code/acme-old") == "cd /code/acme-old"


def test_chart_labels_with_dollar_signs() -> None:
    """Project names are plain text: '$' must not trigger matplotlib mathtext."""
    rows = [("price$calc", 2.0), ("$x^{", 1.0), ("a $\\frac{1}$ b", 0.5)]
    assert hours_by_project_png(rows, "en").startswith(b"\x89PNG")
