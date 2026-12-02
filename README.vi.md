# WorkLens

**Biến lịch sử phiên làm việc Claude Code thành báo cáo công việc PDF gọn gàng, tự động gửi qua Telegram mỗi tuần.**

[English](README.md) | Tiếng Việt

WorkLens đọc lịch sử phiên Claude Code lưu trên máy bạn (chỉ đọc), tóm tắt bằng chính Claude Code bạn đang dùng, dựng báo cáo PDF tiếng Việt hoặc tiếng Anh và gửi vào chat Telegram riêng của bạn theo lịch. Công cụ cũng giữ một index tìm kiếm cục bộ về những gì bạn đã làm, dùng được qua CLI và qua MCP server.

![Trang 1 của báo cáo mẫu WorkLens](docs/images/sample-report-page1.png)

*Trang 1 của [examples/sample-report.pdf](examples/sample-report.pdf), tạo từ dữ liệu giả.*

## Tính năng

- **Ưu tiên lịch tự động.** Báo cáo tuần (thứ Hai 08:30) được bật sẵn. Lịch ngày, tuần, tháng, năm đều tổng hợp đúng kỳ vừa kết thúc. Kỳ bị lỡ được chạy bù tự động.
- **Báo cáo thủ công.** Chọn một hoặc nhiều dự án và một khoảng thời gian (`last-week`, `--from/--to`, ...), nhận PDF, có thể gửi luôn.
- **Bố cục báo cáo chuẩn.** Tóm tắt điều hành, thời gian theo dự án, tính năng, sửa lỗi, phát triển thêm, kỹ thuật, mục "tìm hiểu và nghiên cứu thêm" (chỉ khi có bằng chứng trong phiên), vướng mắc, kế hoạch kỳ tới.
- **Index tìm kiếm được.** `worklens search` và MCP server chỉ đọc để agent khác truy vấn lịch sử công việc.
- **Lưu trữ lâu dài.** Claude Code tự xóa transcript cũ (`cleanupPeriodDays`); WorkLens lưu bản tóm lược đã lọc bí mật nên báo cáo tháng và năm vẫn làm được.
- **Riêng tư từ thiết kế.** Bí mật được che trước khi rời máy. LLM mặc định là `claude -p` của chính bạn. LLM bên ngoài cần đồng ý rõ ràng. Xem [PRIVACY.md](PRIVACY.md).
- **Ubuntu và Windows**, không cần quyền root hay administrator.

## Cài đặt

Cần Python 3.11 trở lên (không cần với bản binary) và, với LLM mặc định, một bản [Claude Code](https://claude.com/claude-code) đang chạy được (`claude` có trong PATH).

```bash
uv tool install worklens
# hoặc
pipx install worklens
```

Bản binary độc lập cho Linux (`.tar.gz`) và Windows (`.zip`) có trong mỗi [GitHub Release](https://github.com/wik1ngst-1103/worklens/releases). Giải nén và thêm thư mục `worklens` vào PATH.

Extras tùy chọn cho LLM ngoài: `uv tool install "worklens[api]"`.

## Bắt đầu nhanh

```bash
worklens init                          # thiết lập tương tác: ngôn ngữ, Telegram, LLM, lịch
worklens report --period last-week     # tạo ngay báo cáo PDF tuần trước
worklens schedule status               # xem scheduler và báo cáo đến hạn tiếp theo
```

Thêm `--send` vào `report` để gửi PDF qua Telegram, và `--no-llm` để chỉ có số liệu thời gian, tiêu đề phiên và commit.

## Các lệnh

| Lệnh | Chức năng |
|---|---|
| `worklens init` | Wizard thiết lập: thư mục Claude, ngôn ngữ, tác giả, Telegram, LLM, lịch mặc định, job của OS |
| `worklens report` | Tạo PDF (không tham số: menu tương tác). Tùy chọn: `--project`, `--period`, `--from`, `--to`, `--send`, `--lang`, `--no-llm`, `--out`, `--json` |
| `worklens projects` | Liệt kê dự án đã gộp cùng số phiên và giờ (`--period`, `--from`, `--to`, `--json`) |
| `worklens search "<query>"` | Tìm toàn văn trong công việc đã tóm tắt (`--project`, `--type`, `--from`, `--to`, `--limit`, `--json`) |
| `worklens index backfill` / `rebuild` | Index toàn bộ transcript hiện có / dựng lại index cho một khoảng ngày |
| `worklens schedule` | `install`, `uninstall`, `status`, `list`, `add`, `remove`, `enable`, `disable`, `run <name>` |
| `worklens run-due` | Gửi mọi báo cáo đến hạn (OS scheduler gọi mỗi giờ) |
| `worklens config` | `show`, `edit`, `set <key> <value>` |
| `worklens notify test` | Gửi tin thử tới chat Telegram |
| `worklens doctor` | Kiểm tra thiết lập và gợi ý sửa (`--json` khi báo lỗi) |
| `worklens purge --before YYYY-MM-DD` | Xóa vĩnh viễn dữ liệu index cũ hơn một ngày |
| `worklens mcp` | Chạy MCP server chỉ đọc qua stdio |

Chạy `worklens <lệnh> --help` để xem đủ tùy chọn.

## Cấu hình

File cấu hình là TOML. Linux: `~/.config/worklens/config.toml`. Windows: `%LOCALAPPDATA%\worklens\worklens\config.toml` (vị trí do `platformdirs` chọn). Sửa bằng `worklens config edit` hoặc `worklens config set <key> <value>`.

```toml
claude_dir = ""            # tùy chọn; mặc định $CLAUDE_CONFIG_DIR hoặc ~/.claude

[report]
language = "vi"            # vi | en
author = "Nguyễn Văn An"
[report.sections]
blockers = true
next_steps = true
appendix = false

[time]
idle_gap_minutes = 15
tail_minutes = 2

[projects]
deny_projects = ["private-*"]      # không bao giờ đưa vào báo cáo
[projects.aliases]
"*/repos/shop-api*" = "shop-api"

[llm]
provider = "claude_cli"    # claude_cli | anthropic | openai_compat

[telegram]
chat_id = "123456789"      # token bot nên để ở WORKLENS_TELEGRAM_TOKEN hoặc keyring

[[schedules]]
name = "weekly"
period = "week"
at = "08:30"
weekday = "mon"
```

Mọi khóa được mô tả trong [docs/configuration.md](docs/configuration.md).

## Lịch tự động và chạy bù

OS scheduler (timer `systemd --user`, crontab người dùng, hoặc Windows Task Scheduler) chạy `worklens run-due` mỗi giờ và khi đăng nhập/khởi động. `run-due` trước tiên index dữ liệu transcript mới, rồi liệt kê mọi kỳ đã kết thúc của mỗi lịch mà chưa có báo cáo `sent` và xử lý từ cũ đến mới. Nếu máy tắt lúc 08:30 thứ Hai, báo cáo được tạo ngay lần máy bật tiếp theo. Mỗi cặp lịch và kỳ chỉ gửi một lần, không gửi trùng. Mỗi lần chạy bù tối đa 4 kỳ cho mỗi lịch; kỳ cũ hơn bị bỏ qua và bạn nhận một tin Telegram ngắn. Chi tiết và cách xử lý sự cố: [docs/scheduler.md](docs/scheduler.md).

## Quyền riêng tư

- Đọc: transcript Claude Code trong `~/.claude/projects` (chỉ đọc).
- Lưu cục bộ: session brief đã che bí mật, digest và index tìm kiếm trong thư mục dữ liệu của WorkLens. Không bao giờ lưu transcript nguyên văn.
- Gửi đi: tóm lược tới Claude Code của chính bạn (`claude -p`) theo mặc định; tới LLM bên ngoài chỉ sau khi bạn đồng ý cho đúng provider và URL đó; PDF tới chat Telegram riêng của bạn.
- Việc che bí mật (API key, token, mật khẩu, đường dẫn tuyệt đối, chuỗi entropy cao) chạy trước khi bất kỳ dữ liệu nào rời máy.
- Che đường dẫn chỉ ở mức cố gắng tốt nhất: đường dẫn tuyệt đối của dự án *khác* nằm dưới thư mục gốc ít gặp (ví dụ `/code/...`) có thể giữ nguyên. Nếu điều đó quan trọng, dùng `redact.extra_patterns` hoặc `projects.deny_projects` (xem [PRIVACY.md](PRIVACY.md#redaction)).
- Xóa dữ liệu bất cứ lúc nào bằng `worklens purge`.

Chi tiết: [PRIVACY.md](PRIVACY.md). Báo lỗ hổng bảo mật: [SECURITY.md](SECURITY.md).

## MCP server

```bash
claude mcp add worklens -- worklens mcp
```

Các tool chỉ đọc: `search_work`, `list_projects`, `get_report`, `time_summary`. Xem [docs/mcp.md](docs/mcp.md).

## Lệnh slash cho Claude Code

Copy [`integrations/claude-code/commands/worklens.md`](integrations/claude-code/commands/worklens.md) vào `~/.claude/commands/` (Windows: `%USERPROFILE%\.claude\commands\`). Sau đó `/worklens last-week` sẽ tạo và gửi báo cáo rồi tóm tắt kết quả.

## Xử lý sự cố

Chạy `worklens doctor`. Lệnh kiểm tra thư mục Claude, `claude` CLI, git, token Telegram, job scheduler, quyền file cấu hình và các dòng transcript lỗi, kèm gợi ý cho từng vấn đề. Thêm trong [docs/faq.md](docs/faq.md).

## Đóng góp

Rất hoan nghênh đóng góp. Đọc [CONTRIBUTING.md](CONTRIBUTING.md) và [Quy tắc ứng xử](CODE_OF_CONDUCT.md). Thay đổi được ghi trong [CHANGELOG.md](CHANGELOG.md). Repository: https://github.com/wik1ngst-1103/worklens

## Giấy phép

[MIT](LICENSE).

## Tuyên bố

WorkLens là dự án độc lập. **Không liên kết với Anthropic (Not affiliated with Anthropic).** Claude và Claude Code là thương hiệu của chủ sở hữu. Dự án không dùng logo hay thương hiệu của Anthropic.
