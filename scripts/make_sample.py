"""Build ``examples/sample-report.pdf`` from FAKE data (no transcripts, no LLM, no git).

Usage: ``uv run python scripts/make_sample.py [out.pdf]``

Seeds a temporary database with invented projects/sessions, answers digest prompts with
canned JSON and substitutes a canned git log, then renders a Vietnamese report with the
research section and appendix enabled. Output is deterministic (ReportLab invariant mode).
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from reportlab import rl_config

from worklens import gitlog
from worklens.config import Config, ReportSections
from worklens.digest.brief import SessionBrief
from worklens.gitlog import Commit
from worklens.periods import Period
from worklens.projects import ProjectRef
from worklens.report import build_report, render_pdf
from worklens.store import repo
from worklens.store.db import connect
from worklens.timeline import Segment

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
PERIOD = Period(datetime(2026, 11, 23, tzinfo=TZ), datetime(2026, 11, 30, tzinfo=TZ), "week")
NOW = datetime(2026, 11, 30, 8, 30, tzinfo=TZ)

SHOP = ProjectRef("/home/dev/work/shop-api", "shop-api")
PORTAL = ProjectRef("/home/dev/work/cong-thong-tin", "cong-thong-tin")
ETL = ProjectRef("/home/dev/work/data-etl", "data-etl")


IDEMPOTENCY_URL = "https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/"


def sid(n: int) -> str:
    return f"{n:08d}-0000-4000-8000-{n:012d}"


# (session, project, day, hour, minute, minutes, title)
SESSIONS = [
    (9, SHOP, 2, 9, 0, 30, "Khởi tạo dự án"),  # October: history before the period
    (1, SHOP, 23, 9, 0, 95, "Thêm thanh toán VNPay"),
    (2, SHOP, 24, 14, 10, 70, "Sửa lỗi làm tròn tổng tiền"),
    (3, SHOP, 26, 9, 30, 120, "Webhook xác nhận thanh toán"),
    (4, PORTAL, 24, 9, 0, 80, "Trang tra cứu hồ sơ"),
    (5, PORTAL, 25, 15, 0, 55, "Phân quyền theo đơn vị"),
    (6, PORTAL, 27, 10, 0, 100, "Tối ưu truy vấn danh sách hồ sơ"),
    (7, ETL, 25, 9, 15, 65, "Lịch chạy ETL hằng đêm"),
    (8, ETL, 28, 9, 0, 40, "Kiểm tra chất lượng dữ liệu"),
]

DIGESTS: dict[str, dict[str, Any]] = {
    "shop-api": {
        "domain": "Thương mại điện tử",
        "scope": "API đặt hàng và thanh toán cho ứng dụng bán lẻ",
        "features": [
            {
                "name": "Thanh toán VNPay",
                "status": "done",
                "description": "Tạo URL thanh toán, xác thực chữ ký và xử lý kết quả trả về.",
                "sessions": [sid(1), sid(3)],
                "evidence": [sid(1)],
            },
            {
                "name": "Webhook xác nhận thanh toán",
                "status": "in_progress",
                "description": "Nhận IPN, chống xử lý trùng bằng khóa idempotency.",
                "sessions": [sid(3)],
                "evidence": [sid(3)],
            },
        ],
        "bugfixes": [
            {
                "title": "Tổng tiền đơn hàng lệch 1 đồng",
                "cause": "Cộng dồn số thực float khi áp mã giảm giá",
                "fix": "Chuyển sang Decimal và làm tròn một lần ở bước cuối",
                "evidence": [sid(2)],
            }
        ],
        "growth": ["Bổ sung bộ kiểm thử tích hợp cho luồng thanh toán"],
        "techniques": [
            {"name": "FastAPI", "where": "API thanh toán", "purpose": "Xây dựng REST API"},
            {"name": "pytest", "where": "kiểm thử tích hợp", "purpose": "Kiểm thử tự động"},
            {"name": "HMAC-SHA512", "where": "chữ ký VNPay", "purpose": "Xác thực dữ liệu"},
        ],
        "research": [
            {
                "topic": "Idempotency cho webhook",
                "summary": "Mỗi sự kiện mang một khóa duy nhất; xử lý lại cùng khóa không "
                "tạo tác dụng phụ.",
                "why": "Cổng thanh toán có thể gửi lại IPN nhiều lần.",
                "applied_to": "Webhook xác nhận thanh toán",
                "evidence": [
                    sid(3),
                    IDEMPOTENCY_URL,
                ],
            }
        ],
        "blockers": ["Chưa có tài khoản sandbox VNPay cho môi trường staging"],
        "next_steps": ["Hoàn thiện webhook và chạy thử trên staging"],
    },
    "cong-thong-tin": {
        "domain": "Dịch vụ công",
        "scope": "Cổng tra cứu hồ sơ cho người dân và cán bộ",
        "features": [
            {
                "name": "Tra cứu hồ sơ",
                "status": "done",
                "description": "Tìm theo mã hồ sơ, số CCCD; hiển thị tiến độ xử lý.",
                "sessions": [sid(4), sid(6)],
                "evidence": [sid(4)],
            },
            {
                "name": "Phân quyền theo đơn vị",
                "status": "in_progress",
                "description": "Cán bộ chỉ xem hồ sơ thuộc đơn vị mình.",
                "sessions": [sid(5)],
                "evidence": [sid(5)],
            },
        ],
        "bugfixes": [
            {
                "title": "Danh sách hồ sơ tải chậm (> 5 giây)",
                "cause": "Truy vấn N+1 khi lấy trạng thái từng hồ sơ",
                "fix": "Gộp truy vấn và thêm chỉ mục (don_vi_id, ngay_nop)",
                "evidence": [sid(6)],
            }
        ],
        "techniques": [
            {
                "name": "PostgreSQL",
                "where": "chỉ mục danh sách hồ sơ",
                "purpose": "Tối ưu truy vấn",
            },
            {"name": "Pytest", "where": "kiểm thử phân quyền", "purpose": ""},
        ],
        "blockers": ["Cần xác nhận quy tắc phân quyền với phòng nghiệp vụ"],
        "next_steps": ["Hoàn tất phân quyền và viết tài liệu hướng dẫn"],
    },
    "data-etl": {
        "domain": "Dữ liệu",
        "scope": "Đồng bộ dữ liệu bán hàng vào kho dữ liệu",
        "features": [
            {
                "name": "Lịch chạy ETL hằng đêm",
                "status": "done",
                "description": "Chạy lúc 01:00, gửi cảnh báo khi thất bại.",
                "sessions": [sid(7)],
                "evidence": [sid(7)],
            },
            {
                "name": "Kiểm tra chất lượng dữ liệu",
                "status": "planned",
                "description": "Quy tắc kiểm tra null, trùng lặp và biên giá trị.",
                "sessions": [sid(8)],
                "evidence": [sid(8)],
            },
        ],
        "techniques": [{"name": "Apache Airflow", "where": "lịch ETL", "purpose": "Điều phối"}],
        "next_steps": ["Viết bộ quy tắc kiểm tra chất lượng đầu tiên"],
    },
}

SUMMARY = {
    "executive_summary": (
        "Tuần này tập trung vào ba dự án. Ở shop-api, luồng thanh toán VNPay đã hoàn thành "
        "và lỗi lệch tổng tiền được khắc phục; webhook xác nhận đang được hoàn thiện. "
        "Cổng thông tin đã có chức năng tra cứu hồ sơ và tốc độ tải danh sách cải thiện rõ "
        "rệt. Pipeline dữ liệu đã chạy tự động hằng đêm."
    ),
    "next_period_plan": [
        "Chạy thử webhook thanh toán trên staging",
        "Hoàn tất phân quyền theo đơn vị cho cổng thông tin",
        "Bổ sung kiểm tra chất lượng dữ liệu cho ETL",
    ],
}

COMMITS = {
    SHOP.id: [
        (23, 11, "feat(payment): vnpay checkout url and signature"),
        (24, 16, "fix(order): use Decimal for totals"),
        (26, 12, "feat(payment): ipn webhook with idempotency key"),
    ],
    PORTAL.id: [
        (24, 11, "feat(search): tra cứu hồ sơ theo mã và CCCD"),
        (27, 12, "perf(list): gộp truy vấn trạng thái, thêm chỉ mục"),
    ],
    ETL.id: [(25, 10, "feat(dag): nightly sales sync")],
}


class CannedProvider:
    name = "canned"

    def complete(self, system: str, user: str, *, json_schema: dict[str, Any] | None = None) -> str:
        if "executive_summary" in system:
            return json.dumps(SUMMARY, ensure_ascii=False)
        for name, d in DIGESTS.items():
            if f'"{name}"' in user or name in user:
                return json.dumps({"project": name, **d}, ensure_ascii=False)
        raise RuntimeError("unexpected prompt")


def canned_commits(repo_root: str, period: Period, author_emails: list[str]) -> list[Commit]:
    out = []
    for day, hour, subject in COMMITS.get(repo_root, []):
        ts = datetime(2026, 11, day, hour, tzinfo=TZ)
        sha = hashlib.sha1(f"{repo_root}|{subject}".encode()).hexdigest()
        if period.contains(ts):
            out.append(Commit(sha, ts, subject))
    return out


def seed(conn: Any) -> None:
    for ref in (SHOP, PORTAL, ETL):
        repo.upsert_project(conn, ref)
    for n, ref, day, hour, minute, minutes, title in SESSIONS:
        month = 10 if n == 9 else 11
        start = datetime(2026, month, day, hour, minute, tzinfo=TZ)
        end = start + timedelta(minutes=minutes)
        repo.upsert_session(
            conn, repo.SessionRow(sid(n), ref.id, start, end, minutes, title, "main")
        )
        repo.add_segments(conn, sid(n), ref.id, [Segment(start, end)])
        brief = SessionBrief(
            session_id=sid(n),
            project_id=ref.id,
            start=start,
            end=end,
            ai_title=title,
            branch="main",
            prompts=[title],
            files_changed=[],
            commands=[],
            research=[IDEMPOTENCY_URL] if n == 3 else [],
            errors=[],
            active_minutes=minutes,
        )
        repo.add_brief(conn, brief, start, end)


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("examples/sample-report.pdf")
    rl_config.invariant = 1
    gitlog.commits_in = canned_commits  # type: ignore[assignment]
    cfg = Config()
    cfg.git.author_emails = ["dev@example.com"]
    cfg.report.author = "Nguyễn Văn An"
    cfg.report.sections = ReportSections(blockers=True, next_steps=True, appendix=True)
    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(Path(tmp) / "sample.db")
        try:
            seed(conn)
            data = build_report(conn, cfg, PERIOD, None, provider=CannedProvider(), now=NOW)
            render_pdf(data, out)
        finally:
            conn.close()
    print(out)


if __name__ == "__main__":
    main()
