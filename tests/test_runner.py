"""Scheduler: due periods, run-due with catch-up, idempotency, failures and the run lock."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import textwrap
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from fakes import FakeProvider, echo_responder
from worklens.config import Config, ScheduleConfig
from worklens.digest.brief import SessionBrief
from worklens.llm import LLMError
from worklens.notify.telegram import NotifyError
from worklens.periods import Period
from worklens.projects import ProjectRef
from worklens.schedule import RunSummary, due_at, due_periods, run_due
from worklens.schedule import lock as run_lock
from worklens.store import repo
from worklens.store.db import connect
from worklens.timeline import Segment

TZ_NAME = "Asia/Ho_Chi_Minh"
TZ = ZoneInfo(TZ_NAME)
ROOT = "/srv/secret-root"
A = ProjectRef(f"{ROOT}/acme-portal", "acme-portal")
B = ProjectRef(f"{ROOT}/data-pipeline", "data-pipeline")
TITLE_A = "Đăng nhập OAuth bí mật"
TITLE_B = "ETL hằng đêm"
PROMPT = "làm tính năng thanh toán riêng tư"
SUMMARY = "Tuần này hoàn thành đăng nhập OAuth. Còn lại là việc nhỏ."


def L(month: int, day: int, h: int = 0, m: int = 0, year: int = 2026) -> datetime:
    return datetime(year, month, day, h, m, tzinfo=TZ)


def week(month: int, day: int) -> Period:
    s = L(month, day)
    return Period(s, s + timedelta(days=7), "week")


_SID = iter(range(1, 10_000))


def add_session(
    conn: sqlite3.Connection, project: ProjectRef, start: datetime, minutes: float = 60
) -> str:
    sid = f"{next(_SID):08x}-1111-4111-8111-111111111111"
    end = start + timedelta(minutes=minutes)
    title = TITLE_A if project is A else TITLE_B
    repo.upsert_session(conn, repo.SessionRow(sid, project.id, start, end, minutes, title, "main"))
    repo.add_segments(conn, sid, project.id, [Segment(start, end)])
    brief = SessionBrief(
        session_id=sid,
        project_id=project.id,
        start=start,
        end=end,
        ai_title=title,
        branch="main",
        prompts=[PROMPT],
        files_changed=["src/app.py"],
        commands=["pytest -q"],
        research=[],
        errors=[],
        active_minutes=minutes,
    )
    repo.add_brief(conn, brief, start, end)
    return sid


def responder(system: str, user: str) -> str:
    if "executive_summary" in system:
        return json.dumps(
            {"executive_summary": SUMMARY, "next_period_plan": []}, ensure_ascii=False
        )
    return echo_responder(system, user)


class FakeTelegram:
    """Records sends; ``fail_docs`` / ``fail_msgs`` make the next N calls raise NotifyError."""

    def __init__(self, fail_docs: int = 0, fail_msgs: int = 0) -> None:
        self.docs: list[tuple[str, Path, str]] = []
        self.messages: list[tuple[str, str]] = []
        self.fail_docs = fail_docs
        self.fail_msgs = fail_msgs

    def send_document(self, chat_id: str, path: Path, caption: str) -> None:
        if self.fail_docs:
            self.fail_docs -= 1
            raise NotifyError("Telegram sendDocument failed: HTTP 502")
        path.stat()  # like the real client: a missing file raises
        self.docs.append((chat_id, path, caption))

    def send_message(self, chat_id: str, text: str) -> None:
        if self.fail_msgs:
            self.fail_msgs -= 1
            raise NotifyError("Telegram sendMessage failed: HTTP 502")
        self.messages.append((chat_id, text))

    @property
    def calls(self) -> int:
        return len(self.docs) + len(self.messages)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(tmp_path / "t.db")
    repo.upsert_project(c, A)
    repo.upsert_project(c, B)
    yield c
    c.close()


def make_cfg(tmp_path: Path, created: datetime, **sched: Any) -> Config:
    c = Config()
    c.time.timezone = TZ_NAME
    c.git.author_emails = ["me@example.com"]
    c.report.output_dir = str(tmp_path / "out")
    c.telegram.chat_id = "42"
    params: dict[str, Any] = {"name": "weekly", "period": "week", "at": "08:30", "weekday": "mon"}
    params.update(sched)
    c.schedules = [ScheduleConfig(created_at=created, **params)]
    return c


class Runner:
    def __init__(self, tmp_path: Path, conn: sqlite3.Connection, cfg: Config) -> None:
        self.tmp_path = tmp_path
        self.conn = conn
        self.cfg = cfg
        self.provider = FakeProvider(responder=responder)
        self.tg: FakeTelegram | None = FakeTelegram()
        self.ingests = 0
        self.provider_factory: Callable[[Config], Any] = lambda _cfg: self.provider

    def _ingest(self, conn: sqlite3.Connection, cfg: Config) -> None:
        self.ingests += 1

    def __call__(self, now: datetime) -> RunSummary:
        return run_due(
            self.cfg,
            self.conn,
            now=now,
            provider_factory=self.provider_factory,
            telegram_factory=lambda _cfg: self.tg,
            ingest=self._ingest,
            data_dir=self.tmp_path / "data",
        )

    @property
    def telegram(self) -> FakeTelegram:
        assert self.tg is not None
        return self.tg


def status_of(conn: sqlite3.Connection, p: Period, name: str = "weekly") -> str | None:
    row = repo.get_report_row(conn, name, p.start, p.end)
    return None if row is None else row.status


def report_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0])


def assert_no_session_content(text: str) -> None:
    for secret in (TITLE_A, TITLE_B, PROMPT, ROOT, "src/app.py", "pytest -q"):
        assert secret not in text


# --- due time ---------------------------------------------------------------------------


def test_due_after_at_time_only() -> None:
    sched = ScheduleConfig(name="weekly", period="week", at="08:30", weekday="mon",
                           created_at=L(11, 18))  # fmt: skip
    never: Callable[[Period], bool] = lambda _p: False  # noqa: E731
    run, skipped = due_periods(sched, L(11, 23, 8, 29), TZ, never, 4)
    assert run == [] and skipped == []
    run, skipped = due_periods(sched, L(11, 23, 8, 31), TZ, never, 4)
    assert run == [week(11, 16)]
    assert skipped == []


def test_due_at_month_day_and_year() -> None:
    month = Period(L(11, 1), L(12, 1), "month")
    s_month = ScheduleConfig(name="m", period="month", at="09:00", day=5)
    assert due_at(month, s_month, TZ) == L(12, 5, 9, 0)
    s_month_default = ScheduleConfig(name="m", period="month", at="07:15")
    assert due_at(month, s_month_default, TZ) == L(12, 1, 7, 15)
    # day beyond the month's length is clamped (no spill into the next month)
    feb = Period(L(1, 1), L(2, 1), "month")
    s_31 = ScheduleConfig(name="m", period="month", at="08:00", day=31)
    assert due_at(feb, s_31, TZ) == L(2, 28, 8, 0)

    year = Period(L(1, 1, year=2025), L(1, 1), "year")
    s_year = ScheduleConfig(name="y", period="year", at="10:00", month=1, day=15)
    assert due_at(year, s_year, TZ) == L(1, 15, 10, 0)
    s_year_mar = ScheduleConfig(name="y", period="year", at="10:00", month=3)
    assert due_at(year, s_year_mar, TZ) == L(3, 1, 10, 0)

    s_wed = ScheduleConfig(name="w", period="week", at="18:00", weekday="wed")
    assert due_at(week(11, 16), s_wed, TZ) == L(11, 25, 18, 0)
    s_week_default = ScheduleConfig(name="w", period="week", at="08:30")
    assert due_at(week(11, 16), s_week_default, TZ) == L(11, 23, 8, 30)

    day = Period(L(11, 22), L(11, 23), "day")
    s_day = ScheduleConfig(name="d", period="day", at="06:00")
    assert due_at(day, s_day, TZ) == L(11, 23, 6, 0)


def test_due_at_is_local_wall_time_across_dst() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    # 2026-03-29 is the DST switch day in Europe (02:00 -> 03:00)
    day = Period(datetime(2026, 3, 28, tzinfo=berlin), datetime(2026, 3, 29, tzinfo=berlin), "day")
    sched = ScheduleConfig(name="d", period="day", at="08:30")
    due = due_at(day, sched, berlin)
    assert (due.hour, due.minute) == (8, 30)
    assert due.utcoffset() == timedelta(hours=2)
    assert due.astimezone(UTC) == datetime(2026, 3, 29, 6, 30, tzinfo=UTC)


def test_due_periods_cap_keeps_newest() -> None:
    sched = ScheduleConfig(name="weekly", period="week", weekday="mon", created_at=L(10, 13))
    run, skipped = due_periods(sched, L(11, 23, 9), TZ, lambda _p: False, 4)
    assert run == [week(10, 26), week(11, 2), week(11, 9), week(11, 16)]
    assert skipped == [week(10, 12), week(10, 19)]
    run, skipped = due_periods(sched, L(11, 23, 9), TZ, lambda p: p == week(11, 9), 4)
    assert week(11, 9) not in run


# --- run_due ----------------------------------------------------------------------------


def test_catch_up_three_missed_weeks_sends_three_in_order(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    for d in (3, 10, 17):
        add_session(conn, A, L(11, d, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 3)))
    summary = run(L(11, 23, 9))
    names = [p.name for _c, p, _cap in run.telegram.docs]
    assert names == [
        "worklens_2026-11-02_2026-11-08.pdf",
        "worklens_2026-11-09_2026-11-15.pdf",
        "worklens_2026-11-16_2026-11-22.pdf",
    ]
    assert all(c == "42" for c, _p, _cap in run.telegram.docs)
    assert [i.period for i in summary.ran] == [week(11, 2), week(11, 9), week(11, 16)]
    assert summary.failed == [] and summary.skipped == []
    for p in (week(11, 2), week(11, 9), week(11, 16)):
        row = repo.get_report_row(conn, "weekly", p.start, p.end)
        assert row is not None and row.status == "sent" and row.sent_at is not None
        assert row.pdf_path is not None and Path(row.pdf_path).is_file()
    caption = run.telegram.docs[0][2]
    assert "Tuần 45" in caption and "Tuần này hoàn thành đăng nhập OAuth." in caption
    assert "Còn lại" not in caption  # first sentence only
    assert len(caption) <= 1024
    assert run.ingests == 1


def test_catch_up_cap_four_and_skip_notice(tmp_path: Path, conn: sqlite3.Connection) -> None:
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(10, 13)))
    summary = run(L(11, 23, 9))
    assert [i.period for i in summary.ran] == [week(10, 26), week(11, 2), week(11, 9),
                                               week(11, 16)]  # fmt: skip
    assert [i.period for i in summary.skipped] == [week(10, 12), week(10, 19)]
    texts = [t for _c, t in run.telegram.messages]
    assert len(texts) == 5  # 4 "no activity" messages + 1 skip notice
    skip = [t for t in texts if "bỏ qua" in t]
    assert len(skip) == 1
    assert "2 kỳ" in skip[0]
    assert "worklens schedule run weekly --from 2026-10-12 --to 2026-10-25" in skip[0]
    assert status_of(conn, week(10, 12)) is None
    # the skipped periods are not run (nor announced) again later
    summary2 = run(L(11, 23, 10))
    assert summary2.ran == [] and summary2.skipped == []
    assert len(run.telegram.messages) == 5


def test_idempotent_second_run_sends_nothing(tmp_path: Path, conn: sqlite3.Connection) -> None:
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    run(L(11, 23, 9))
    assert len(run.telegram.docs) == 1
    calls, reports = len(run.provider.calls), report_count(conn)
    for h in (10, 11, 23):
        summary = run(L(11, 23, h))
        assert summary.ran == [] and summary.failed == [] and summary.skipped == []
    assert run.telegram.calls == 1
    assert len(run.provider.calls) == calls
    assert report_count(conn) == reports == 1


def test_send_failed_resent_next_run(tmp_path: Path, conn: sqlite3.Connection) -> None:
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    run.tg = FakeTelegram(fail_docs=1)
    summary = run(L(11, 23, 9))
    assert status_of(conn, week(11, 16)) == "send_failed"
    assert summary.ran[0].status == "send_failed"
    row = repo.get_report_row(conn, "weekly", week(11, 16).start, week(11, 16).end)
    assert row is not None and row.error and "502" in row.error
    calls = len(run.provider.calls)
    run(L(11, 23, 10))
    assert status_of(conn, week(11, 16)) == "sent"
    assert len(run.telegram.docs) == 1
    assert run.telegram.docs[0][1] == Path(str(row.pdf_path))
    assert len(run.provider.calls) == calls  # PDF reused, no new LLM calls
    assert report_count(conn) == 1


def test_send_failed_with_missing_pdf_is_rebuilt(tmp_path: Path, conn: sqlite3.Connection) -> None:
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    run.tg = FakeTelegram(fail_docs=1)
    run(L(11, 23, 9))
    row = repo.get_report_row(conn, "weekly", week(11, 16).start, week(11, 16).end)
    assert row is not None and row.pdf_path
    Path(row.pdf_path).unlink()
    run(L(11, 23, 10))
    assert status_of(conn, week(11, 16)) == "sent"
    assert len(run.telegram.docs) == 1 and run.telegram.docs[0][1].is_file()
    assert report_count(conn) == 1


def test_empty_period_message(tmp_path: Path, conn: sqlite3.Connection) -> None:
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    summary = run(L(11, 23, 9))
    assert run.telegram.docs == []
    assert len(run.telegram.messages) == 1
    text = run.telegram.messages[0][1]
    assert "Không có hoạt động" in text and "Tuần 47" in text
    assert status_of(conn, week(11, 16)) == "empty_sent"
    assert summary.ran[0].status == "empty_sent"
    run(L(11, 23, 10))
    assert len(run.telegram.messages) == 1


def test_empty_period_message_english(tmp_path: Path, conn: sqlite3.Connection) -> None:
    cfg = make_cfg(tmp_path, created=L(11, 18))
    cfg.report.language = "en"
    run = Runner(tmp_path, conn, cfg)
    run(L(11, 23, 9))
    assert "No activity" in run.telegram.messages[0][1]
    assert "Week 47" in run.telegram.messages[0][1]


def test_empty_period_no_message_when_send_empty_false(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    cfg = make_cfg(tmp_path, created=L(11, 18))
    cfg.notify.send_empty = False
    run = Runner(tmp_path, conn, cfg)
    run(L(11, 23, 9))
    assert run.telegram.calls == 0
    assert status_of(conn, week(11, 16)) == "empty_sent"
    run(L(11, 23, 10))
    assert run.telegram.calls == 0
    assert report_count(conn) == 1


def test_llm_failure_marks_failed_and_notifies_without_content(
    tmp_path: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`claude` missing from the scheduler's minimal PATH (real provider, default factory)."""
    from worklens.llm import get_provider

    monkeypatch.setattr("worklens.llm.claude_cli.shutil.which", lambda _name: None)
    monkeypatch.setattr("worklens.llm.claude_cli._common_locations", lambda: [])
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    run.provider_factory = get_provider
    summary = run(L(11, 23, 9))
    assert [i.period for i in summary.failed] == [week(11, 16)]
    assert summary.ran == []
    assert status_of(conn, week(11, 16)) == "failed"
    assert run.telegram.docs == []  # no PDF is sent
    assert len(run.telegram.messages) == 1
    text = run.telegram.messages[0][1]
    assert "claude" in text and "Tuần 47" in text
    assert_no_session_content(text)
    row = repo.get_report_row(conn, "weekly", week(11, 16).start, week(11, 16).end)
    assert row is not None and row.error and "not found" in row.error
    log = (tmp_path / "data" / "logs" / "worklens.log").read_text(encoding="utf-8")
    assert "failed" in log
    assert_no_session_content(log)


@pytest.mark.parametrize(
    "responses",
    [
        ["not json at all", "still {not json"],  # invalid JSON, after the one retry
        [LLMError("claude CLI timed out after 600s (llm.claude_cli.timeout_s)")],
    ],
    ids=["invalid-json", "timeout"],
)
def test_llm_errors_mark_failed_without_pdf(
    tmp_path: Path, conn: sqlite3.Connection, responses: list[Any]
) -> None:
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    run.provider = FakeProvider(responses)
    summary = run(L(11, 23, 9))
    assert status_of(conn, week(11, 16)) == "failed"
    assert [i.period for i in summary.failed] == [week(11, 16)]
    assert run.telegram.docs == []
    assert len(run.telegram.messages) == 1
    assert_no_session_content(run.telegram.messages[0][1])


def test_failed_period_notifies_once_then_retries_silently(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    run.provider = FakeProvider(responder=lambda s, u: (_ for _ in ()).throw(LLMError("down")))
    run(L(11, 23, 9))
    assert len(run.telegram.messages) == 1
    attempts = len(run.provider.calls)
    run(L(11, 23, 10))
    assert status_of(conn, week(11, 16)) == "failed"
    assert len(run.provider.calls) > attempts  # retried
    assert len(run.telegram.messages) == 1  # but silently
    run.provider = FakeProvider(responder=responder)
    summary = run(L(11, 23, 11))
    assert status_of(conn, week(11, 16)) == "sent"
    assert len(run.telegram.docs) == 1 and len(run.telegram.messages) == 1
    assert summary.failed == [] and summary.ran[0].status == "sent"
    assert report_count(conn) == 1


def test_consent_missing_blocks_external_provider(
    tmp_path: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from worklens.llm import get_provider

    def boom(*_a: Any, **_k: Any) -> None:
        raise AssertionError("external provider must not be constructed")

    monkeypatch.setattr("worklens.llm.factory.AnthropicProvider", boom)
    add_session(conn, A, L(11, 17, 9))
    cfg = make_cfg(tmp_path, created=L(11, 18))
    cfg.llm.provider = "anthropic"
    run = Runner(tmp_path, conn, cfg)
    run.provider_factory = get_provider
    summary = run(L(11, 23, 9))
    assert status_of(conn, week(11, 16)) == "failed"
    assert [i.period for i in summary.failed] == [week(11, 16)]
    assert run.telegram.docs == []
    assert len(run.telegram.messages) == 1
    text = run.telegram.messages[0][1]
    assert "anthropic" in text
    assert_no_session_content(text)


def test_telegram_not_configured_marks_send_failed(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    run.tg = None
    summary = run(L(11, 23, 9))
    row = repo.get_report_row(conn, "weekly", week(11, 16).start, week(11, 16).end)
    assert row is not None and row.status == "send_failed"
    assert row.error == "telegram not configured"
    assert row.pdf_path and Path(row.pdf_path).is_file()
    assert summary.ran[0].status == "send_failed"
    # nothing to resend to: later runs neither crash nor rebuild
    calls = len(run.provider.calls)
    run(L(11, 23, 10))
    assert len(run.provider.calls) == calls
    # once Telegram is configured the stored PDF is delivered
    run.tg = FakeTelegram()
    run(L(11, 23, 11))
    assert status_of(conn, week(11, 16)) == "sent"
    assert len(run.telegram.docs) == 1


def test_schedule_projects_filter(tmp_path: Path, conn: sqlite3.Connection) -> None:
    add_session(conn, A, L(11, 17, 9))
    add_session(conn, B, L(11, 18, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18), projects=["acme-portal"]))
    run(L(11, 23, 9))
    assert len(run.telegram.docs) == 1
    assert run.telegram.docs[0][1].name == "worklens_2026-11-16_2026-11-22_acme-portal.pdf"
    prompts = " ".join(c.user for c in run.provider.calls)
    assert "acme-portal" in prompts and "data-pipeline" not in prompts
    assert "1 dự án" in run.telegram.docs[0][2]  # one project in the totals line


def test_disabled_schedule_is_ignored(tmp_path: Path, conn: sqlite3.Connection) -> None:
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18), enabled=False))
    summary = run(L(11, 23, 9))
    assert summary == RunSummary([], [], [])
    assert run.telegram.calls == 0 and report_count(conn) == 0


def test_ingest_error_does_not_abort_run(tmp_path: Path, conn: sqlite3.Connection) -> None:
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))

    def bad_ingest(_conn: sqlite3.Connection, _cfg: Config) -> None:
        raise OSError("disk hiccup")

    run._ingest = bad_ingest  # type: ignore[method-assign]
    run(L(11, 23, 9))
    assert status_of(conn, week(11, 16)) == "sent"


def test_unexpected_error_in_one_schedule_does_not_stop_others(
    tmp_path: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = make_cfg(tmp_path, created=L(11, 18))
    cfg.schedules.append(
        ScheduleConfig(name="daily", period="day", at="06:00", created_at=L(11, 22))
    )
    real = repo.reports_with_status

    def flaky(conn: sqlite3.Connection, name: str, status: str) -> list[repo.ReportRow]:
        if name == "weekly":
            raise sqlite3.OperationalError("database is locked")
        return real(conn, name, status)

    monkeypatch.setattr("worklens.store.repo.reports_with_status", flaky)
    run = Runner(tmp_path, conn, cfg)
    summary = run(L(11, 23, 9))  # must not raise
    assert [i.schedule for i in summary.ran] == ["daily"]
    assert status_of(conn, Period(L(11, 22), L(11, 23), "day"), "daily") == "empty_sent"


def test_log_file_rotating_and_handlers_not_duplicated(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    import logging
    from logging.handlers import RotatingFileHandler

    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    before = list(logging.getLogger("worklens").handlers)
    run(L(11, 23, 9))
    run(L(11, 23, 10))
    assert logging.getLogger("worklens").handlers == before
    log = tmp_path / "data" / "logs" / "worklens.log"
    assert log.is_file() and "run-due" in log.read_text(encoding="utf-8")
    from worklens.schedule.runner import _file_handler

    h = _file_handler(log)
    try:
        assert isinstance(h, RotatingFileHandler)
        assert h.maxBytes == 1024 * 1024 and h.backupCount == 5
    finally:
        h.close()


# --- lock -------------------------------------------------------------------------------


def test_concurrent_run_lock(tmp_path: Path, conn: sqlite3.Connection) -> None:
    add_session(conn, A, L(11, 17, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    (tmp_path / "data").mkdir()
    with run_lock.acquire(tmp_path / "data" / "run.lock") as held:
        assert held is True
        summary = run(L(11, 23, 9))
    assert summary == RunSummary([], [], [])
    assert run.ingests == 0 and run.telegram.calls == 0 and report_count(conn) == 0
    # released: the next run proceeds
    run(L(11, 23, 10))
    assert status_of(conn, week(11, 16)) == "sent"


def test_lock_same_process_second_acquire_fails(tmp_path: Path) -> None:
    path = tmp_path / "run.lock"
    with run_lock.acquire(path) as first:
        assert first
        with run_lock.acquire(path) as second:
            assert second is False
    with run_lock.acquire(path) as again:
        assert again is True


@pytest.mark.skipif(sys.platform == "win32", reason="fcntl holder script is POSIX-only")
def test_lock_held_by_other_process(tmp_path: Path) -> None:
    path = tmp_path / "run.lock"
    script = textwrap.dedent(
        f"""
        import fcntl, os, sys, time
        fd = os.open({str(path)!r}, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("locked", flush=True)
        sys.stdin.readline()
        """
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "locked"
        with run_lock.acquire(path) as held:
            assert held is False
    finally:
        assert proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.flush()
        proc.wait(timeout=10)
    with run_lock.acquire(path) as held:
        assert held is True


# --- fix round 1: anchors, run-level error notices, empty periods without LLM ------------


def _write_toml(path: Path, tmp_path: Path, *, with_schedule: bool) -> None:
    import tomli_w

    data: dict[str, Any] = {
        "time": {"timezone": TZ_NAME},
        "telegram": {"chat_id": "42"},
        "report": {"output_dir": str(tmp_path / "out")},
        "git": {"author_emails": ["me@example.com"]},
    }
    if with_schedule:  # hand-written schedule: no created_at
        data["schedules"] = [{"name": "weekly", "period": "week", "at": "08:30", "weekday": "mon"}]
    path.write_bytes(tomli_w.dumps(data).encode("utf-8"))


@pytest.mark.parametrize("with_schedule", [True, False], ids=["hand-written", "default"])
def test_schedule_without_created_at_is_anchored_at_first_run(
    tmp_path: Path, conn: sqlite3.Connection, with_schedule: bool
) -> None:
    from freezegun import freeze_time

    from worklens.config import load_config

    add_session(conn, A, L(11, 17, 9))
    path = tmp_path / "config.toml"
    _write_toml(path, tmp_path, with_schedule=with_schedule)
    run = Runner(tmp_path, conn, Config())
    for moment in (L(11, 22, 22, 30), L(11, 22, 23, 30)):  # hourly runs before the week ends
        with freeze_time(moment):
            run.cfg = load_config(path)
        assert run.cfg.schedules[0].created_at == moment  # defaulted to "now" on each load
        assert run(moment).ran == []
    with freeze_time(L(11, 23, 9)):
        run.cfg = load_config(path)
    summary = run(L(11, 23, 9))
    assert [i.period for i in summary.ran] == [week(11, 16)]
    assert status_of(conn, week(11, 16)) == "sent"
    log = (tmp_path / "data" / "logs" / "worklens.log").read_text(encoding="utf-8")
    assert log.count("first seen") == 1


def test_anchor_is_min_of_stored_and_configured(tmp_path: Path, conn: sqlite3.Connection) -> None:
    key = "schedule_anchor:weekly"
    # stored anchor earlier than created_at: the stored one wins (and is kept)
    repo.set_meta(conn, key, L(10, 1).astimezone(UTC).isoformat())
    cfg = make_cfg(tmp_path, created=L(11, 18))
    cfg.catch_up_max = 20
    cfg.notify.send_empty = False
    run = Runner(tmp_path, conn, cfg)
    summary = run(L(11, 23, 9))
    assert summary.ran[0].period == week(9, 28)
    assert len(summary.ran) == 8
    assert repo.get_meta(conn, key) == L(10, 1).astimezone(UTC).isoformat()
    # created_at earlier than the stored anchor: the anchor moves back to it
    cfg2 = make_cfg(tmp_path, created=L(8, 1), name="other")
    cfg2.catch_up_max = 1
    repo.set_meta(conn, "schedule_anchor:other", L(11, 18).astimezone(UTC).isoformat())
    Runner(tmp_path, conn, cfg2)(L(11, 23, 9))
    assert repo.get_meta(conn, "schedule_anchor:other") == L(8, 1).astimezone(UTC).isoformat()


def test_invalid_timezone_notifies_once_until_fixed(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    cfg = make_cfg(tmp_path, created=L(11, 18))
    cfg.time.timezone = "Mars/Olympus_Mons"
    run = Runner(tmp_path, conn, cfg)
    assert run(L(11, 23, 9)) == RunSummary([], [], [])
    assert len(run.telegram.messages) == 1
    assert "time.timezone" in run.telegram.messages[0][1]
    run(L(11, 23, 10))
    assert len(run.telegram.messages) == 1  # once only
    cfg.time.timezone = TZ_NAME
    run(L(11, 23, 11))  # succeeds (empty week) and resets the error state
    assert len(run.telegram.messages) == 2
    cfg.time.timezone = "Mars/Olympus_Mons"
    run(L(11, 23, 12))
    assert len(run.telegram.messages) == 3  # a new occurrence is notified again


def test_unexpected_schedule_error_notifies_once(
    tmp_path: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = repo.reports_with_status
    broken = {"on": True}

    def flaky(conn: sqlite3.Connection, name: str, status: str) -> list[repo.ReportRow]:
        if broken["on"]:
            raise sqlite3.OperationalError(f"disk I/O error near {ROOT}")
        return real(conn, name, status)

    monkeypatch.setattr("worklens.store.repo.reports_with_status", flaky)
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 18)))
    run(L(11, 23, 9))
    assert len(run.telegram.messages) == 1
    text = run.telegram.messages[0][1]
    assert "weekly" in text and "OperationalError" in text
    assert_no_session_content(text)
    assert "disk I/O" not in text  # the exception message is not sent
    run(L(11, 23, 10))
    assert len(run.telegram.messages) == 1
    broken["on"] = False
    run(L(11, 23, 11))  # works: empty-week message, error state reset
    assert len(run.telegram.messages) == 2
    broken["on"] = True
    run(L(11, 23, 12))
    assert len(run.telegram.messages) == 3


def test_empty_period_skips_llm_even_without_consent(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    from worklens.llm import get_provider

    cfg = make_cfg(tmp_path, created=L(11, 18))
    cfg.llm.provider = "anthropic"  # external, no consent
    run = Runner(tmp_path, conn, cfg)
    run.provider_factory = get_provider
    summary = run(L(11, 23, 9))
    assert status_of(conn, week(11, 16)) == "empty_sent"
    assert summary.failed == [] and summary.ran[0].status == "empty_sent"
    assert len(run.telegram.messages) == 1
    assert "Không có hoạt động" in run.telegram.messages[0][1]


def test_activity_only_in_denied_project_counts_as_empty(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    add_session(conn, B, L(11, 17, 9))
    cfg = make_cfg(tmp_path, created=L(11, 18))
    cfg.projects.deny_projects = ["data-*"]
    run = Runner(tmp_path, conn, cfg)
    run(L(11, 23, 9))
    assert status_of(conn, week(11, 16)) == "empty_sent"
    assert run.provider.calls == []


# --- final review #1: no re-sends after a timezone change or a purge ---------------------


def _weekly_runs(run: Runner, first: datetime, last: datetime) -> None:
    t = first
    while t <= last:
        run(t)
        t += timedelta(days=7)


def test_timezone_change_does_not_resend_delivered_periods(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    for d in (2, 9, 16):
        add_session(conn, A, L(11, d, 9))
    cfg = make_cfg(tmp_path, created=L(9, 1))
    run = Runner(tmp_path, conn, cfg)
    _weekly_runs(run, L(9, 7, 9), L(11, 23, 9))
    delivered = run.telegram.calls
    assert delivered > 0
    cfg.time.timezone = "Europe/Berlin"  # the laptop travelled
    run(datetime(2026, 11, 24, 9, 0, tzinfo=UTC))
    assert run.telegram.calls == delivered


def test_timezone_change_east_does_not_resend(tmp_path: Path, conn: sqlite3.Connection) -> None:
    cfg = make_cfg(tmp_path, created=L(9, 1), period="day", at="06:00")
    cfg.time.timezone = "Europe/Berlin"
    run = Runner(tmp_path, conn, cfg)
    t = datetime(2026, 11, 10, 7, 0, tzinfo=UTC)
    run(t)  # catch-up (capped) + skip notice
    for i in range(1, 6):
        run(t + timedelta(days=i))
    delivered = run.telegram.calls
    cfg.time.timezone = "Pacific/Auckland"
    run(t + timedelta(days=5, hours=1))
    assert run.telegram.calls == delivered


def test_purge_does_not_resend_delivered_periods(tmp_path: Path, conn: sqlite3.Connection) -> None:
    for d in (2, 9, 16):
        add_session(conn, A, L(11, d, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(9, 1)))
    _weekly_runs(run, L(9, 7, 9), L(11, 23, 9))
    delivered = run.telegram.calls
    repo.purge_before(conn, datetime(2026, 11, 1, tzinfo=UTC))
    run(L(11, 23, 10))
    run(L(11, 30, 9))  # the next week is still delivered as usual
    assert run.telegram.calls == delivered + 1


def test_failed_period_still_retried_with_watermark(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    add_session(conn, A, L(11, 9, 9))
    add_session(conn, A, L(11, 16, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 9)))
    real = run.provider
    run.provider_factory = lambda _c: (_ for _ in ()).throw(LLMError("boom"))
    run(L(11, 16, 9))
    assert status_of(conn, week(11, 9)) == "failed"
    run.provider_factory = lambda _c: real
    run(L(11, 23, 9))
    assert status_of(conn, week(11, 9)) == "sent"
    assert status_of(conn, week(11, 16)) == "sent"


def test_manual_run_does_not_hide_older_catch_up_periods(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """Re-review: `schedule run` for last week must not mark older undelivered weeks done."""
    from worklens.schedule.runner import run_schedule_period

    add_session(conn, A, L(11, 3, 9))
    add_session(conn, A, L(11, 10, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 1)))
    cfg = run.cfg
    # machine was off; the first action on 17/11 is `worklens schedule run weekly`
    run_schedule_period(
        cfg, conn, cfg.schedules[0], week(11, 9), now=L(11, 17, 9),
        provider_factory=run.provider_factory, telegram_factory=lambda _c: run.tg,
        ingest=run._ingest, data_dir=tmp_path / "data",
    )  # fmt: skip
    assert status_of(conn, week(11, 9)) == "sent"
    run(L(11, 17, 10))
    assert status_of(conn, week(11, 2)) == "sent"


def test_watermark_only_advances_contiguously(tmp_path: Path, conn: sqlite3.Connection) -> None:
    add_session(conn, A, L(11, 3, 9))
    add_session(conn, A, L(11, 10, 9))
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 1)))
    real = run.provider
    calls = {"n": 0}

    def flaky(_c: Config) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:  # the oldest week fails, the next one is sent
            raise LLMError("boom")
        return real

    run.provider_factory = flaky
    run(L(11, 17, 9))
    assert status_of(conn, week(11, 2)) == "failed"
    assert status_of(conn, week(11, 9)) == "sent"
    key = "schedule_delivered_through:weekly:week"
    wm = repo.get_meta(conn, key)  # blocked by the failed week 2/11
    assert wm is None or datetime.fromisoformat(wm) <= week(11, 2).start
    run.provider_factory = lambda _c: real
    run(L(11, 17, 10))
    assert status_of(conn, week(11, 2)) == "sent"
    assert repo.get_meta(conn, key) == week(11, 9).end.astimezone(UTC).isoformat()


def test_upgrade_backfills_watermark_from_legacy_rows(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    """Rows recorded before schema v3 have no local dates; a time-zone change right after
    the upgrade must still not re-send them."""
    for d in (2, 9, 16):
        add_session(conn, A, L(11, d, 9))
    weeks = [Period(L(10, 26), L(11, 2), "week"), week(11, 2), week(11, 9), week(11, 16)]
    for p in weeks:  # as an old version recorded them (no local dates)
        repo.record_report(
            conn, schedule_name="weekly", kind="scheduled", period_start=p.start,
            period_end=p.end, projects=None, pdf_path=None, status="sent",
        )  # fmt: skip
    cfg = make_cfg(tmp_path, created=L(10, 26))
    cfg.time.timezone = "Europe/Berlin"
    run = Runner(tmp_path, conn, cfg)
    run(datetime(2026, 11, 24, 9, 0, tzinfo=UTC))
    assert run.telegram.calls == 0


def test_watermark_keeps_advancing_after_westward_tz_change(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    cfg = make_cfg(tmp_path, created=L(11, 1))
    run = Runner(tmp_path, conn, cfg)
    run(L(11, 17, 9))
    cfg.time.timezone = "Europe/Berlin"
    berlin = ZoneInfo("Europe/Berlin")
    run(datetime(2026, 11, 24, 9, 0, tzinfo=berlin))
    run(datetime(2026, 12, 1, 9, 0, tzinfo=berlin))
    key = "schedule_delivered_through_date:weekly:week"
    assert repo.get_meta(conn, key) == "2026-11-30"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_run_due_state_file_is_private(tmp_path: Path, conn: sqlite3.Connection) -> None:
    run = Runner(tmp_path, conn, make_cfg(tmp_path, created=L(11, 1)))
    run(L(11, 17, 9))
    state = tmp_path / "data" / "run-due-state.json"
    assert json.loads(state.read_text())["chat_id"] == "42"
    assert state.stat().st_mode & 0o777 == 0o600
