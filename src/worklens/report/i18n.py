"""Report UI strings (vi/en) and locale-aware formatting of hours and dates."""

from __future__ import annotations

from datetime import date, datetime

from worklens.periods import Lang
from worklens.timeline import round_half_hour

STRINGS: dict[str, dict[str, str]] = {
    "vi": {
        "title": "Báo cáo công việc",
        "meta.period": "Kỳ báo cáo",
        "meta.author": "Người thực hiện",
        "meta.generated": "Ngày tạo",
        "data_since": "Dữ liệu chỉ có từ {date}; khoảng thời gian trước đó không được tính.",
        "section.summary": "Tóm tắt điều hành",
        "section.time": "Phân bổ thời gian",
        "section.projects": "Chi tiết theo dự án",
        "section.techniques": "Kỹ thuật & công nghệ đã dùng",
        "section.research": "Tìm hiểu & nghiên cứu thêm",
        "section.blockers": "Vướng mắc & rủi ro",
        "section.next_steps": "Kế hoạch kỳ tới",
        "section.appendix": "Phụ lục",
        "kpi.projects": "Dự án",
        "kpi.sessions": "Phiên làm việc",
        "kpi.hours": "Tổng thời gian",
        "summary.no_llm": (
            "Báo cáo tạo ở chế độ không dùng LLM: chỉ gồm số liệu thời gian, "
            "tiêu đề phiên và commit (xem Phụ lục)."
        ),
        "summary.no_digest": "Chưa có tóm tắt nội dung cho kỳ này.",
        "empty.period": "Không có hoạt động trong kỳ.",
        "empty.items": "Không có.",
        "chart.other": "Khác",
        "chart.xlabel": "Giờ (ước lượng)",
        "project.domain": "Lĩnh vực",
        "project.hours": "Thời gian",
        "project.scope": "Phạm vi",
        "project.features": "Tính năng",
        "project.bugfixes": "Sửa lỗi",
        "project.growth": "Phát triển thêm",
        "project.no_digest": "Không có tóm tắt nội dung (chế độ không dùng LLM).",
        "col.feature": "Tính năng",
        "col.status": "Trạng thái",
        "col.description": "Mô tả",
        "col.hours": "Giờ ~",
        "col.bug": "Lỗi",
        "col.cause": "Nguyên nhân",
        "col.fix": "Cách sửa",
        "col.technique": "Kỹ thuật",
        "col.where": "Dùng ở đâu",
        "col.purpose": "Để làm gì",
        "col.date": "Ngày",
        "col.project": "Dự án",
        "col.title": "Tiêu đề",
        "col.sha": "Commit",
        "col.message": "Nội dung",
        "status.done": "Hoàn thành",
        "status.in_progress": "Đang làm",
        "status.planned": "Dự kiến",
        "research.summary": "Khái niệm",
        "research.why": "Vì sao cần",
        "research.applied_to": "Áp dụng vào",
        "research.sources": "Nguồn",
        "appendix.sessions": "Danh sách phiên",
        "appendix.commits": "Commit",
        "appendix.untitled": "(không có tiêu đề)",
        "footer.note": "Ước lượng thời gian dựa trên hoạt động phiên Claude Code",
        "footer.page": "Trang {page}/{total}",
        "unit.hours": "giờ",
    },
    "en": {
        "title": "Work report",
        "meta.period": "Period",
        "meta.author": "Prepared by",
        "meta.generated": "Generated",
        "data_since": "Data available only from {date}; time before that is not counted.",
        "section.summary": "Executive summary",
        "section.time": "Time allocation",
        "section.projects": "Project details",
        "section.techniques": "Techniques & technologies used",
        "section.research": "Learning & research",
        "section.blockers": "Blockers & risks",
        "section.next_steps": "Plan for next period",
        "section.appendix": "Appendix",
        "kpi.projects": "Projects",
        "kpi.sessions": "Sessions",
        "kpi.hours": "Total time",
        "summary.no_llm": (
            "Generated without an LLM: this report contains time figures, session titles "
            "and commits only (see Appendix)."
        ),
        "summary.no_digest": "No content summary is available for this period.",
        "empty.period": "No activity in this period.",
        "empty.items": "None.",
        "chart.other": "Other",
        "chart.xlabel": "Hours (estimated)",
        "project.domain": "Domain",
        "project.hours": "Time",
        "project.scope": "Scope",
        "project.features": "Features",
        "project.bugfixes": "Bug fixes",
        "project.growth": "Further development",
        "project.no_digest": "No content summary (generated without an LLM).",
        "col.feature": "Feature",
        "col.status": "Status",
        "col.description": "Description",
        "col.hours": "Hours ~",
        "col.bug": "Bug",
        "col.cause": "Cause",
        "col.fix": "Fix",
        "col.technique": "Technique",
        "col.where": "Where",
        "col.purpose": "Purpose",
        "col.date": "Date",
        "col.project": "Project",
        "col.title": "Title",
        "col.sha": "Commit",
        "col.message": "Message",
        "status.done": "Done",
        "status.in_progress": "In progress",
        "status.planned": "Planned",
        "research.summary": "Concept",
        "research.why": "Why it matters",
        "research.applied_to": "Applied to",
        "research.sources": "Sources",
        "appendix.sessions": "Sessions",
        "appendix.commits": "Commits",
        "appendix.untitled": "(untitled)",
        "footer.note": "Time estimates based on Claude Code session activity",
        "footer.page": "Page {page}/{total}",
        "unit.hours": "h",
    },
}

_EN_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")  # fmt: skip


def t(key: str, lang: Lang) -> str:
    """The UI string ``key`` in ``lang``; unknown keys raise ``KeyError``."""
    return STRINGS[lang][key]


def _num(x: float, lang: Lang) -> str:
    s = f"{x:.1f}"
    return s.replace(".", ",") if lang == "vi" else s


def fmt_hours(hours: float, lang: Lang, *, unit: bool = True) -> str:
    """``~X,5 giờ`` (vi) / ``~X.5 h`` (en): rounded to 0.5 h; ``<0,5`` for tiny non-zero."""
    suffix = f" {t('unit.hours', lang)}" if unit else ""
    if hours <= 0:
        return f"0{suffix}"
    r = round_half_hour(hours * 60.0)
    if r == 0:
        return f"<{_num(0.5, lang)}{suffix}"
    return f"~{_num(r, lang)}{suffix}"


def fmt_date(d: date | datetime, lang: Lang) -> str:
    """``dd/mm/yyyy`` (vi) / ``d Mon yyyy`` (en)."""
    if lang == "vi":
        return f"{d.day:02d}/{d.month:02d}/{d.year}"
    return f"{d.day} {_EN_MONTHS[d.month - 1]} {d.year}"
