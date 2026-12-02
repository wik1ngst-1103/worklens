# WorkLens — Thiết kế (Design Spec)

- Ngày: 2026-12-01
- Trạng thái: Đã chốt với người dùng (2026-12-01)
- Tên gói: `worklens` (PyPI), lệnh CLI: `worklens`

## 1. Ý định & lý do

Người dùng Claude Code làm việc trên nhiều dự án mỗi ngày nhưng không có bản ghi tổng hợp về những gì đã làm. WorkLens đọc lịch sử phiên làm việc Claude Code trên máy, dùng LLM tóm tắt thành **báo cáo công việc dễ đọc** (PDF) và **tự động gửi qua Telegram theo lịch** (tuần/tháng…).

Hai đối tượng đọc:
1. **Bản thân người dùng** — nhìn lại đã làm gì, học được gì.
2. **Công ty** — báo cáo tuần/tháng chuẩn: đã làm gì, phát triển thêm được gì, thời gian dành cho từng dự án/tính năng.

Kết quả tóm tắt được **lưu thành index** để người dùng tìm kiếm trực tiếp hoặc agent khác truy vấn (qua MCP).

Dự án là **mã nguồn mở**, chạy trên **Ubuntu và Windows**, kèm đầy đủ tài liệu OSS và **một trang web giới thiệu**.

## 2. Mục tiêu / Phi mục tiêu / Phản mục tiêu

### Mục tiêu
- G1. **Scheduler là tính năng chính**: lịch bật sẵn theo chu kỳ người dùng chọn (ngày/tuần/tháng/năm); khi đến hạn, tổng hợp **đúng khoảng thời gian kỳ vừa qua** → PDF → Telegram.
- G2. **Tổng hợp thủ công**: chọn 1 hoặc nhiều dự án + khoảng thời gian (ngày/tuần/tháng/năm/custom `--from --to`) → PDF (và tùy chọn gửi Telegram).
- G3. Báo cáo gồm: dự án, phạm vi & lĩnh vực, tính năng đã làm, sửa lỗi, phát triển thêm, thời gian ước lượng, kỹ thuật đã dùng, mục riêng "Tìm hiểu & nghiên cứu thêm" (chỉ khi có).
- G4. Index tìm kiếm được (CLI `worklens search`) + MCP server cho agent.
- G5. LLM mặc định là **Claude Code người dùng đang có** (`claude -p`), không cần key thêm. Tùy chọn API key ngoài, kèm **cảnh báo rõ ràng** dữ liệu sẽ gửi tới LLM bên ngoài.
- G6. Chạy trên Ubuntu (22.04+) và Windows 10/11.

### Phi mục tiêu (v1)
- Không có GUI desktop / web dashboard cục bộ (CLI + menu tương tác là đủ).
- Không đồng bộ đám mây, không đa người dùng, không server trung tâm.
- Không gửi trực tiếp vào group/kênh công ty: PDF chỉ gửi tới **chat riêng của người dùng** (một `chat_id`); người dùng tự xem rồi chuyển tiếp cho công ty. Không có "hồ sơ người nhận" hay báo cáo khác nhau theo người đọc ở v1.
- Không hỗ trợ kênh gửi khác Telegram (email/Slack để sau; kiến trúc để ngỏ "notifier" pluggable).
- Không hỗ trợ macOS chính thức (có thể chạy, nhưng không test/không cam kết).
- Không quét lại toàn bộ lịch sử mỗi lần chạy.
- Không hỗ trợ chính thức Claude Code chạy trong WSL ở v1 (xem §6.14: có đường cấu hình thủ công).

### Phản mục tiêu (dù chạy được vẫn coi là thất bại)
- A1. **Bịa nội dung**: LLM tự chế "lý thuyết" hay tính năng không có trong log. Mục nghiên cứu chỉ xuất hiện khi có bằng chứng trong phiên.
- A2. **Rò rỉ bí mật**: token/key/mật khẩu/đường dẫn tuyệt đối lọt vào PDF, Telegram hoặc prompt gửi LLM bên ngoài.
- A3. **Gửi dữ liệu ra LLM bên ngoài khi người dùng chưa đồng ý rõ ràng.**
- A4. Lỡ kỳ báo cáo im lặng (máy tắt lúc đến lịch mà không chạy bù / không báo lỗi).
- A5. Tốn quota Claude Code quá mức cho một báo cáo (gửi nguyên văn transcript khổng lồ).

## 3. Ràng buộc & dữ kiện đã xác minh

- Nguồn dữ liệu: `~/.claude/projects/<slug>/<sessionId>.jsonl` (Windows: `%USERPROFILE%\.claude\projects\`). Có thể override bằng biến môi trường `CLAUDE_CONFIG_DIR` → dùng `$CLAUDE_CONFIG_DIR/projects`.
  - `<slug>` là cwd với `/` thay bằng `-` (ví dụ `-mnt-data-Adscivil-repositories-adscivil-cde`). **Không giải mã slug** — dùng trường `cwd` trong bản ghi.
  - Thư mục con `<sessionId>/` chứa transcript của subagent (bản ghi `isSidechain: true`).
  - Mỗi dòng là JSON. Bản ghi liên quan: `type` ∈ {`user`, `assistant`} có `timestamp` (ISO UTC), `cwd`, `gitBranch`, `sessionId`, `isSidechain`, `version`, `message.content` (chuỗi hoặc mảng block `text` / `thinking` / `tool_use` / `tool_result` / `image`). Bản ghi `aiTitle` (tiêu đề phiên do Claude Code sinh) rất hữu ích làm nhãn phiên.
  - Định dạng **không có hợp đồng ổn định** (Claude Code đổi version liên tục, hiện 2.1.x) → parser phải chịu lỗi: bỏ qua dòng hỏng/loại lạ, không crash.
  - Dữ liệu máy dev hiện tại: ~4,7 GB, 67 thư mục dự án; file lớn có hàng nghìn dòng.
- **Claude Code tự xóa transcript cũ** theo `cleanupPeriodDays` (mặc định ~30 ngày). Báo cáo tháng/năm không thể dựa vào transcript gốc còn tồn tại → WorkLens phải tự lưu bản tóm lược lâu dài (§6.1a).
- Worktree/thư mục con của cùng một repo xuất hiện thành nhiều slug (ví dụ `adscivil-cde` có >15 slug) → phải **gộp về dự án gốc**.
- LLM mặc định qua CLI: `claude -p --output-format json` (prompt qua stdin). Dùng gói/quota hiện có của người dùng.
- Máy dev không có sudo không mật khẩu → mọi thao tác cài đặt phải ở **user-level** (systemd `--user`, crontab user, Task Scheduler user).

## 4. Các phương án đã cân nhắc

| Phương án | Ưu | Nhược |
|---|---|---|
| **A. Python** (đã chọn) | Xử lý dữ liệu/báo cáo thuận nhất; ReportLab thuần Python (Windows không cần lib hệ thống); SQLite FTS5 có sẵn; MCP Python SDK chính thức; cộng đồng đóng góp lớn | Cần Python ≥3.11 hoặc `uv`; giảm bằng bản `.exe` PyInstaller cho Windows |
| B. TypeScript/Node | Cùng hệ sinh thái Claude Code plugin; MCP tốt | Claude Code cài native không kéo Node; PDF đẹp thường cần Chromium; better-sqlite3 build native dễ lỗi Windows |
| C. Go | 1 file binary, cài dễ nhất | Dựng PDF/biểu đồ thủ công nhiều; chậm thay đổi layout; ít contributor |

Người dùng giao phần "how" cho Claude; Claude chọn A.

## 5. Kiến trúc

```
                ┌────────────── worklens CLI (Typer) ──────────────┐
                │ init · config · projects · report · schedule ·    │
                │ search · index · mcp · doctor · run-due           │
                └───────────────────────────────────────────────────┘
                          │
 ~/.claude/projects ──► [1 Ingest] ──► [2 Group & Time] ──► [3 Digest (LLM)] ──► [4 Index SQLite]
                                                                         │
                                                                         ▼
                                                [5 Render PDF] ──► [6 Notify Telegram]
 OS scheduler (systemd timer / cron / Task Scheduler) ──► `worklens run-due`
```

Cấu trúc gói đề xuất (`src/worklens/`):
- `config.py` — load/validate config (pydantic), đường dẫn theo `platformdirs`.
- `ingest/` — `locate.py` (tìm thư mục projects), `parser.py` (đọc jsonl streaming, chịu lỗi), `models.py` (Event, Session).
- `projects.py` — gộp dự án (git root / alias).
- `timeline.py` — cắt theo khoảng thời gian, tính thời gian hoạt động.
- `gitlog.py` — lấy commit trong khoảng (nếu là repo git).
- `redact.py` — lọc bí mật & đường dẫn.
- `digest/` — `extract.py` (nén phiên thành "session brief"), `llm/` (`base.py`, `claude_cli.py`, `anthropic_api.py`, `openai_compat.py`), `prompts/` (template Jinja), `schema.py` (JSON schema đầu ra).
- `store/` — `db.py` (SQLite + FTS5, migrations), `search.py`.
- `report/` — `builder.py` (gom dữ liệu thành model báo cáo), `pdf.py` (ReportLab), `charts.py` (matplotlib), `i18n/` (vi, en), `fonts/` (Noto Sans — OFL).
- `notify/telegram.py`.
- `schedule/` — `periods.py` (tính kỳ vừa qua), `installers/` (`systemd.py`, `cron.py`, `windows_task.py`), `runner.py` (`run-due`, chạy bù).
- `mcp_server.py`.
- `cli.py`.

## 6. Chi tiết từng thành phần

### 6.1 Ingest
- Đọc streaming từng dòng (không load cả file), `json.loads` trong try/except; đếm dòng lỗi để `doctor` báo.
- **Lọc nhanh theo thời gian**: bỏ qua file có `mtime` < `from` (file không thể chứa sự kiện mới hơn mtime). Trong file, chỉ giữ bản ghi có `timestamp` ∈ [from, to).
- Mỗi sự kiện chuẩn hóa: `ts (UTC)`, `session_id`, `cwd`, `git_branch`, `role`, `is_sidechain`, `text` (text của user/assistant), `tool_calls` (tên tool + input rút gọn: file path, lệnh bash, query), `ai_title`.
- Bỏ: block `thinking`, `image`, nội dung `tool_result` dài (giữ tối đa N ký tự đầu + cờ lỗi), bản ghi `attachment`/hook.
- Sự kiện sidechain (subagent) **tính vào thời gian và nội dung** của phiên cha nhưng gắn cờ.

### 6.1a Ingest tăng dần & lưu trữ lâu dài
- Mỗi lần `run-due` (hàng giờ) chạy bước **ingest tăng dần** trước khi xét lịch: bảng `ingest_state(file_path, size, mtime, last_offset)` → chỉ đọc phần mới của file (theo byte offset; nếu file nhỏ đi/thay đổi mtime bất thường → đọc lại từ đầu, dedupe theo `uuid` bản ghi).
- Phần mới được biến thành **session brief đã redact** (§6.6 tầng 1) và lưu vào bảng `session_briefs` + `activity_segments(session_id, start, end)` để tính giờ. Không lưu transcript nguyên văn.
- Báo cáo bất kỳ kỳ nào đọc từ `session_briefs` trong DB → không phụ thuộc Claude Code còn giữ file hay không. `worklens index backfill` ingest toàn bộ transcript hiện có (chạy 1 lần trong `init`, có thanh tiến trình).
- Báo cáo kỳ dài (tháng/năm): digest dự án dựng **phân cấp** — năm từ các digest tháng, tháng từ các digest tuần (có cache), để giới hạn token (A5). Nếu kỳ con chưa có digest thì dựng từ session brief.
- Nếu một kỳ có khoảng thời gian trước mốc ingest sớm nhất → báo cáo ghi chú "dữ liệu chỉ có từ <ngày>" và `doctor` cảnh báo `cleanupPeriodDays` thấp (gợi ý tăng).
- `PRIVACY.md` nêu rõ: WorkLens lưu tóm lược đã lọc bí mật tại `<data_dir>`; lệnh `worklens purge [--before]` để xóa.

### 6.2 Gộp dự án
Thứ tự xác định `project_id` từ `cwd`:
1. Alias thủ công trong config (`[projects.aliases]` — glob đường dẫn → tên dự án) — ưu tiên cao nhất.
2. Nếu `cwd` còn tồn tại và nằm trong git repo: `git rev-parse --git-common-dir` → thư mục cha của common dir (gộp worktree về repo gốc). Tên hiển thị = tên thư mục repo gốc.
3. Mẫu worktree Claude Code: `.../<repo>/.claude/worktrees/<name>` → `<repo>`.
4. Fallback: chính `cwd`.
- Thư mục con trong repo (ví dụ `adscivil-cde/BE/src/modules/rag`) gộp về repo nhờ bước 2; nếu repo không còn trên đĩa thì dùng prefix dài nhất trùng với một project đã biết.
- Cache kết quả map `cwd → project_id` trong DB.
- Hiển thị tên dự án = tên repo; đường dẫn đầy đủ không bao giờ vào PDF.

### 6.3 Ước lượng thời gian
- Theo từng phiên, sắp xếp sự kiện theo `ts`; cộng các khoảng giữa hai sự kiện liên tiếp nếu ≤ `idle_gap_minutes` (mặc định 15); khoảng lớn hơn coi là nghỉ, cộng thêm `tail_minutes` (mặc định 2) cho sự kiện cuối mỗi đoạn.
- **Hợp nhất khoảng chồng lấn** giữa các phiên chạy song song (nhiều terminal) theo từng dự án, để không đếm hai lần; tổng toàn kỳ cũng hợp nhất chéo dự án.
- Phân bổ giờ cho **tính năng**: LLM gán mỗi session-brief (hoặc từng đoạn hoạt động) vào một tính năng; giờ tính năng = tổng giờ các đoạn được gán. Ghi rõ trong báo cáo là ước lượng (ký hiệu "~").
- Hiển thị làm tròn 0,5 giờ.

### 6.4 Git
- Với mỗi dự án có repo trên đĩa: `git log --since --until --author=<git config user.email> --no-merges --pretty=...` (tác giả lấy từ config, mặc định email git toàn cục; cho phép danh sách nhiều email).
- Commit là "bằng chứng" cho mục đã làm; truyền vào LLM cùng session brief; liệt kê ở Phụ lục.
- Không có git / repo không còn → bỏ qua yên lặng.

### 6.5 Redaction (chạy TRƯỚC mọi thứ rời khỏi máy: LLM, PDF, Telegram)
- Regex cho mẫu phổ biến: `sk-ant-…`, `sk-…`, `ghp_/gho_/github_pat_…`, `AKIA…`, `xox[bap]-…`, JWT (`eyJ…\.…\.…`), private key PEM, Telegram bot token (`\d{8,10}:[A-Za-z0-9_-]{35}`), chuỗi `password=…`/`token: …`/`secret…`, URL có user:pass@, email (tùy chọn).
- Chuỗi entropy cao dài ≥ 32 ký tự → `[REDACTED]`.
- Đường dẫn tuyệt đối → rút thành tương đối với gốc dự án hoặc `~`.
- Danh sách `redact.extra_patterns` và `redact.deny_projects` (dự án không bao giờ đưa vào báo cáo) trong config.
- Có test đơn vị với corpus mẫu bí mật giả.

### 6.6 Digest (LLM) — hai tầng để kiểm soát chi phí (A5)
1. **Session brief (không dùng LLM)**: mỗi phiên → bản tóm lược cấu trúc: `ai_title`, nhánh git, các prompt người dùng (cắt ≤ 500 ký tự mỗi prompt, tối đa ~30), tên file đã sửa/tạo (từ tool `Edit`/`Write`), lệnh đã chạy (rút gọn), WebSearch/WebFetch query & URL (tín hiệu "nghiên cứu"), lỗi gặp, thời gian hoạt động. Giới hạn ~6k token/phiên.
2. **Project digest (LLM, 1 lần / dự án / kỳ)**: input = các session brief + commit của dự án trong kỳ. Output **JSON theo schema** (`digest/schema.py`):
   ```json
   {
     "project": "adscivil-cde",
     "domain": "Web GIS / Quản lý dữ liệu xây dựng (CDE)",
     "scope": "…",
     "features": [{"name":"…","status":"done|in_progress|planned","description":"…","sessions":["id"],"evidence":["commit sha|session id"]}],
     "bugfixes": [{"title":"…","cause":"…","fix":"…"}],
     "growth": ["phát triển thêm được gì …"],
     "techniques": [{"name":"…","where":"…","purpose":"…"}],
     "research": [{"topic":"…","summary":"…","why":"…","applied_to":"…","evidence":["url|session id"]}],
     "blockers": ["…"],
     "next_steps": ["…"]
   }
   ```
   - Prompt yêu cầu: chỉ dựa trên bằng chứng; `research` để rỗng nếu không có tín hiệu tìm hiểu (web search, hỏi khái niệm, so sánh giải pháp); mỗi mục phải có `evidence`. Builder kiểm tra hậu kỳ: mục `research`/`features` không có evidence hợp lệ bị loại (A1).
   - Nếu input vượt ngân sách (mặc định 60k token ước lượng), chia nhóm phiên → digest từng nhóm → gộp (map-reduce).
3. **Period summary (LLM, 1 lần / báo cáo)**: input = các project digest → `executive_summary` (3–5 câu) + gợi ý "kế hoạch kỳ tới" tổng.
- Ngôn ngữ đầu ra theo `report.language` (vi | en).
- Output không parse được JSON → thử lại 1 lần với lời nhắc sửa; vẫn lỗi → báo lỗi rõ ràng, không gửi báo cáo rỗng.
- **Cache**: digest lưu DB theo khóa `(project_id, period_from, period_to, hash(input))` → chạy lại cùng kỳ không tốn LLM.

### 6.7 LLM provider
- Interface `LLMProvider.complete(system, user, json_schema) -> str`.
- `claude_cli` (mặc định): gọi `claude -p --output-format json` qua subprocess, prompt qua stdin, có `--model` tùy chọn (`llm.claude_cli.model`, mặc định để trống = model mặc định của người dùng), timeout cấu hình. Tìm executable: `llm.claude_cli.path` → `shutil.which("claude")` (Windows: `claude.cmd`/`claude.exe`). Chạy trong thư mục tạm trống để không nạp CLAUDE.md của dự án; tắt tool (`--allowedTools ""` hoặc tương đương — builder xác minh cờ hiện hành bằng `claude --help`).
- `anthropic_api` (tùy chọn): `ANTHROPIC_API_KEY` hoặc key trong config; model mặc định `claude-sonnet-5-5`.
- `openai_compat` (tùy chọn): base_url + key + model (OpenAI, OpenRouter, Ollama…).
- **Đồng ý dữ liệu ra ngoài (A3)**: khi chọn provider khác `claude_cli`, `worklens config` / `init` hiện cảnh báo:
  > ⚠️ Nội dung tóm lược phiên làm việc (đã lọc bí mật) sẽ được gửi tới <provider/base_url>. Dịch vụ này nằm ngoài Claude Code của bạn và có thể lưu trữ dữ liệu theo chính sách riêng. Gõ "dong y" để tiếp tục.
  Lưu `llm.external_consent = {provider, base_url, accepted_at}`. Nếu provider/base_url đổi → consent mất hiệu lực. Scheduler chạy với provider ngoài mà chưa có consent → không gửi, ghi log + gửi Telegram cảnh báo ngắn.
- Key lưu bằng `keyring` khi có; fallback file config với quyền 600 (Windows: ACL user), cảnh báo trong `doctor`.

### 6.8 Index (SQLite + FTS5)
- File DB: `<data_dir>/worklens.db` (`platformdirs.user_data_dir("worklens")`).
- Bảng: `projects`, `cwd_map`, `sessions` (id, project_id, start, end, active_minutes, ai_title, branch), `digests` (project_id, period, json, created_at), `reports` (id, period, kind[scheduled|manual], projects, pdf_path, sent_at, status), `items` (loại: feature|bugfix|technique|research|growth|blocker|next_step; project_id; period; title; body; evidence) và bảng ảo `items_fts` (FTS5, tokenizer `unicode61 remove_diacritics 2` để tìm tiếng Việt không dấu).
- Migrations bằng `PRAGMA user_version`.
- Chỉ index **kết quả tóm tắt + metadata phiên**, không lưu nguyên văn transcript.
- `worklens search "<query>" [--project] [--type technique] [--from --to] [--json]`.
- `worklens index rebuild [--from --to]` — tạo lại index cho khoảng (gọi digest, dùng cache).

### 6.9 MCP server
- `worklens mcp` chạy stdio server (Python MCP SDK). Tools: `search_work(query, project?, type?, from?, to?)`, `list_projects(from?, to?)`, `get_report(period_from, period_to, project?)` (trả JSON digest), `time_summary(from, to, group_by=project|feature)`.
- Chỉ đọc. README hướng dẫn `claude mcp add worklens -- worklens mcp`.

### 6.10 Báo cáo PDF
Bố cục (đã thống nhất với người dùng):
1. Tiêu đề: "Báo cáo công việc · <kỳ> (<từ>–<đến>)", người thực hiện (`report.author`), ngày tạo.
2. **Tóm tắt điều hành**: 3–5 câu + số liệu (số dự án, số phiên, tổng giờ ~).
3. **Phân bổ thời gian**: biểu đồ cột ngang giờ theo dự án (matplotlib → PNG nhúng).
4. **Chi tiết theo dự án** (mỗi dự án): tên · lĩnh vực · giờ ~; phạm vi; bảng tính năng (tên | trạng thái | mô tả | giờ ~); sửa lỗi (lỗi / nguyên nhân / cách sửa); phát triển thêm được gì.
5. **Kỹ thuật & công nghệ đã dùng**: bảng kỹ thuật | dùng ở đâu | để làm gì (gộp trùng giữa các dự án).
6. **Tìm hiểu & nghiên cứu thêm**: mỗi chủ đề — khái niệm, vì sao cần, áp dụng vào đâu, nguồn. Ẩn hẳn mục nếu rỗng.
7. **Vướng mắc & rủi ro** — bật/tắt (`report.sections.blockers`, mặc định bật).
8. **Kế hoạch kỳ tới** — bật/tắt (`report.sections.next_steps`, mặc định bật).
9. **Phụ lục** — bật/tắt (`report.sections.appendix`, mặc định tắt): danh sách phiên (ngày, dự án, tiêu đề, giờ ~) và commit (sha ngắn, message).
- Font Noto Sans (Regular/Bold/Italic) nhúng trong gói (license OFL đi kèm) → tiếng Việt hiển thị đúng trên mọi OS.
- i18n chuỗi giao diện báo cáo: `vi` (mặc định), `en`.
- Tên file: `worklens_<from>_<to>[_<projects>].pdf` trong `report.output_dir` (mặc định `<user_documents>/WorkLens`).
- Kỳ không có hoạt động: không gọi LLM; gửi tin nhắn Telegram ngắn "Không có hoạt động trong kỳ" (cấu hình được: `notify.send_empty`).

### 6.11 Telegram
- Bot API HTTP trực tiếp (`httpx`): `sendDocument` (PDF, caption = tóm tắt ngắn ≤ 1024 ký tự) tới `chat_id`.
- Đích gửi là chat riêng (private chat) của người dùng với bot — quyết định của người dùng.
- `worklens init` hướng dẫn tạo bot qua @BotFather, nhập token, rồi tự lấy `chat_id` bằng `getUpdates` sau khi người dùng nhắn `/start` cho bot.
- `worklens notify test` gửi tin thử.
- Retry 3 lần với backoff; thất bại → lưu `reports.status=send_failed`, lần `run-due` sau gửi lại.
- PDF > 50MB (giới hạn Bot API) → báo lỗi (thực tế không xảy ra).

### 6.12 Scheduler
- Config: danh sách lịch, mỗi lịch:
  ```toml
  [[schedules]]
  name = "weekly"
  period = "week"        # day | week | month | year
  at = "08:30"           # giờ địa phương chạy
  weekday = "mon"        # cho week
  day = 1                # cho month/year
  month = 1              # cho year
  projects = []          # rỗng = tất cả (trừ deny_projects)
  enabled = true
  ```
  Mặc định sau `init`: 1 lịch `weekly`, thứ Hai 08:30, bật sẵn.
- **Kỳ vừa qua** (`periods.py`, theo múi giờ địa phương): day = hôm qua 00:00→hôm nay 00:00; week = thứ Hai tuần trước → thứ Hai tuần này (tuần ISO); month = ngày 1 tháng trước → ngày 1 tháng này; year = 1/1 năm trước → 1/1 năm nay.
- **Cơ chế**: OS scheduler gọi `worklens run-due` định kỳ (mỗi giờ + lúc đăng nhập/khởi động). `run-due` tự quyết lịch nào đến hạn: với mỗi lịch, liệt kê **mọi kỳ đã kết thúc (và đã qua giờ `at`) kể từ khi lịch được tạo** mà chưa có báo cáo `sent` → chạy lần lượt từ cũ đến mới. Khóa idempotent: `(schedule_name, period_from, period_to)`. Cách này **tự chạy bù** khi máy tắt (A4) và không gửi trùng.
  - Giới hạn chạy bù: tối đa `catch_up_max` kỳ mỗi lịch mỗi lần (mặc định 4); các kỳ cũ hơn bị bỏ qua và gửi một tin Telegram "Đã bỏ qua N kỳ: …; chạy `worklens schedule run <name> --from … --to …` nếu cần".
  - Linux: ưu tiên `systemd --user` timer (`OnCalendar=hourly`, `Persistent=true`, kèm `OnStartupSec=5min`); fallback crontab user (`0 * * * *` + `@reboot`). Gợi ý `loginctl enable-linger` trong `doctor` nếu cần chạy khi chưa đăng nhập (không tự chạy vì có thể cần quyền).
  - Windows: `schtasks` tạo task user-level, trigger hàng giờ + khi đăng nhập, "Run task as soon as possible after a scheduled start is missed".
- Lệnh: `worklens schedule install|uninstall|status|list|add|remove|enable|disable|run <name> [--period-offset]`.
- Khóa file (`<data_dir>/run.lock`) tránh hai `run-due` chạy song song.
- Log xoay vòng tại `<data_dir>/logs/worklens.log`.
- Lỗi khi chạy theo lịch → gửi Telegram thông báo lỗi ngắn (không kèm dữ liệu nhạy cảm).

### 6.13 CLI & trải nghiệm
- `worklens init` — wizard: phát hiện thư mục Claude, ngôn ngữ, tên tác giả, Telegram, provider LLM (+ cảnh báo), lịch mặc định, cài scheduler.
- `worklens projects [--from --to]` — liệt kê dự án đã gộp + số phiên + giờ.
- `worklens report` — không tham số → menu tương tác (questionary): chọn dự án (multi-select), kỳ (hôm nay/hôm qua/tuần này/tuần trước/tháng này/tháng trước/năm nay/custom). Có tham số: `--project X --project Y --period last-week | --from 2026-11-01 --to 2026-11-30 [--send] [--lang en] [--no-llm]`.
  - `--no-llm`: báo cáo chỉ gồm số liệu thời gian, tiêu đề phiên, commit (dùng khi không muốn gọi LLM).
- `worklens config show|edit|set <key> <value>`.
- `worklens doctor` — kiểm tra: tìm thấy thư mục Claude, `claude` CLI, git, Telegram token hợp lệ, scheduler đã cài, quyền file config, dòng jsonl lỗi.
- Lệnh slash Claude Code: file `integrations/claude-code/commands/worklens.md` → `/worklens [period]` chạy `worklens report --period … --send` và tóm tắt kết quả; README hướng dẫn copy vào `~/.claude/commands/`.

### 6.13a WSL (ngoài phạm vi chính thức v1)
- Không tự phát hiện WSL. Người dùng Windows dùng Claude Code trong WSL có thể cấu hình thủ công: `claude_dir = "\\\\wsl$\\Ubuntu\\home\\<user>\\.claude"` và `llm.claude_cli.command = ["wsl", "claude"]`; gộp dự án khi đó chỉ dùng alias / mẫu đường dẫn (không gọi git qua WSL). Ghi trong FAQ; chưa có test CI.
- Khuyến nghị thay thế: cài WorkLens ngay trong WSL (là Linux) — dùng cron trong WSL.

### 6.14 Cấu hình
- File TOML: `platformdirs.user_config_dir("worklens")/config.toml` (Linux `~/.config/worklens/config.toml`, Windows `%APPDATA%\worklens\config.toml`).
- Các khóa chính: `claude_dir`, `report.{language,author,output_dir,sections.*}`, `time.{idle_gap_minutes,tail_minutes,timezone}`, `projects.{aliases,deny_projects}`, `git.author_emails`, `llm.{provider,claude_cli.*,anthropic.*,openai_compat.*,external_consent,budget_tokens}`, `telegram.{bot_token,chat_id}`, `notify.send_empty`, `redact.*`, `schedules[]`.
- Bí mật cũng có thể đến từ biến môi trường: `WORKLENS_TELEGRAM_TOKEN`, `ANTHROPIC_API_KEY`, `WORKLENS_OPENAI_API_KEY`.

## 7. Đóng gói & phân phối
- `pyproject.toml` (hatchling), Python ≥ 3.11, cài bằng `uv tool install worklens` / `pipx install worklens`.
- Phụ thuộc chính: typer, rich, questionary, pydantic, platformdirs, httpx, reportlab, matplotlib, jinja2, keyring, mcp, tomli-w (tomllib có sẵn), anthropic & openai (extras `[api]`).
- Bản Windows `.exe` (PyInstaller, onedir) + Linux binary trong GitHub Releases qua CI.
- CI GitHub Actions: lint (ruff), type check (mypy), test (pytest) trên matrix `ubuntu-latest`, `windows-latest` × Python 3.11/3.12/3.13; workflow release build + publish PyPI (trusted publishing) + deploy site.

## 8. Tài liệu mã nguồn mở
`README.md` (EN, có `README.vi.md`), `LICENSE` (MIT), `SECURITY.md` (cách báo lỗ hổng, phạm vi, dữ liệu xử lý ở đâu), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1), `CHANGELOG.md` (Keep a Changelog), `PRIVACY.md` (dữ liệu nào đọc, gửi đi đâu, khi nào), `.github/ISSUE_TEMPLATE/{bug,feature}.yml`, `.github/PULL_REQUEST_TEMPLATE.md`, `docs/` (cấu hình, scheduler, MCP, FAQ). Ghi chú pháp lý: "Not affiliated with Anthropic"; không dùng logo/thương hiệu Anthropic.

## 9. Trang web giới thiệu
- Trang tĩnh trong `site/` (HTML/CSS/JS thuần, không build step), deploy GitHub Pages qua Actions.
- Nội dung: hero (giá trị cốt lõi: "Báo cáo công việc Claude Code tự động gửi Telegram mỗi tuần"), ảnh/preview trang PDF mẫu, 3–4 tính năng chính (Scheduler, Báo cáo chuẩn, Index & MCP, Riêng tư), hướng dẫn cài 3 bước (Ubuntu/Windows tab), mục quyền riêng tư, link GitHub/PyPI. Song ngữ EN/VI (toggle).
- Có PDF mẫu sinh từ dữ liệu giả (fixtures) — không dùng dữ liệu thật.

## 10. Kiểm thử
- Fixtures jsonl giả lập (nhiều version, dòng hỏng, sidechain, worktree, Windows path) trong `tests/fixtures/`.
- Unit: parser, gộp dự án, tính kỳ (biên tháng/năm/DST), thời gian (chồng lấn), redaction, logic `run-due` (chạy bù, idempotent), schema validate digest.
- LLM: provider giả (fake) trả JSON cố định; một test tích hợp `claude_cli` đánh dấu `@pytest.mark.live` (bỏ qua mặc định).
- PDF: render thử với dữ liệu tiếng Việt, kiểm tra file tạo được và có text (pypdf).
- Telegram: mock httpx.
- Scheduler installers: test sinh nội dung unit/cron/schtasks args (không cài thật trong CI).

## 11. Quyết định do Claude đưa ra (người dùng có thể sửa)
- Tên `WorkLens`; Python; license MIT.
- Ngưỡng nghỉ 15 phút, cộng 2 phút đuôi; làm tròn 0,5 giờ.
- Lịch mặc định: hàng tuần, thứ Hai 08:30; Phụ lục mặc định tắt, mục 7–8 mặc định bật.
- Cơ chế "chạy hàng giờ + tự quyết kỳ đến hạn" thay vì đặt trigger đúng giờ cho từng lịch.
- Chạy bù mọi kỳ bị lỡ, tối đa 4 kỳ/lịch/lần, báo các kỳ bị bỏ qua.
- Ingest tăng dần hàng giờ, lưu session brief đã redact lâu dài (vì Claude Code tự xóa transcript cũ); kỳ dài dựng phân cấp từ digest kỳ ngắn.
- WSL không hỗ trợ chính thức ở v1, chỉ có cấu hình thủ công.
- Chỉ lưu tóm tắt + session brief đã redact vào DB, không lưu transcript nguyên văn.
- README chính bằng tiếng Anh (OSS) + bản tiếng Việt; báo cáo mặc định tiếng Việt.

### 11a. Quyết định bổ sung trong quá trình triển khai (2026-12-01 → 02)
- Cờ `claude -p` đã xác minh (Claude Code 2.1.332): `-p --output-format json --tools "" --no-session-persistence --strict-mcp-config --safe-mode [--model] [--system-prompt]`. `--no-session-persistence` bắt buộc (tránh tự sinh transcript rồi tự ingest); không dùng `--bare` (tắt đăng nhập OAuth/gói của người dùng). Windows `.cmd`: chạy qua `cmd.exe /d /s /c`, system prompt đi qua stdin.
- Bản ghi tiêu đề phiên thực tế là `type: "ai-title"` (hỗ trợ cả `aiTitle`); transcript subagent nằm ở `<slug>/<session>/subagents/*.jsonl`.
- FTS: chuẩn hóa `đ→d` trước khi đưa vào FTS5 (`unicode61 remove_diacritics 2` không tách được "đ"), bảng FTS thường do code đồng bộ thay vì external-content + trigger.
- Thời gian lưu dạng chuỗi UTC định dạng cố định; mọi phép tính đoạn hoạt động làm trên mốc UTC (đúng qua DST). Đoạn hoạt động được nối qua ranh giới các lần ingest (thời gian không phụ thuộc lúc chạy ingest).
- Nhãn tuần theo ISO (ví dụ tuần 48/2026 = 23–29/11); ví dụ "24–30/11" trong plan là lỗi đánh máy.
- Phụ thuộc thêm: `tzlocal`, `tzdata` (Windows). Biến môi trường `WORKLENS_CONFIG_DIR`, `WORKLENS_DATA_DIR` ghi đè thư mục cấu hình/dữ liệu.
- Lịch: mốc bắt đầu chạy bù được neo lần đầu thấy lịch (meta `schedule_anchor:<name>`) để lịch thiếu `created_at` vẫn chạy; kỳ đã bị bỏ qua do vượt `catch_up_max` được ghi nhớ, không chạy lại/không báo lặp; thông báo lỗi Telegram chỉ gửi 1 lần khi chuyển sang `failed`; kỳ rỗng không tạo provider/LLM.
- Cron: PATH đặt theo từng lệnh (không thêm dòng `PATH=` toàn cục làm ảnh hưởng job khác).
- Anthropic provider cố định `base_url=https://api.anthropic.com` (không theo `ANTHROPIC_BASE_URL` ngầm) để đồng ý dữ liệu khớp đích thật.
- Bằng chứng commit chỉ lấy theo email tác giả (`git.author_emails` hoặc email git toàn cục); không có email → không đưa commit (tránh lẫn công việc người khác).
- Chế độ `--no-llm` luôn kèm phụ lục (phiên + commit) bất kể `sections.appendix`.
- Kiểm thử MCP thật dùng client MCP (Python SDK) thay vì `claude mcp add` (không ghi cấu hình Claude Code của người dùng).
- Tài liệu dùng URL repo tạm `https://github.com/OWNER/worklens` cho tới khi chọn tổ chức.
- Đường dẫn Windows thực tế theo platformdirs: cấu hình và dữ liệu đều ở `%LOCALAPPDATA%\worklens\worklens` (spec §6.14 ghi `%APPDATA%\worklens\config.toml` — đã sửa theo thực tế). Tham số tool MCP là `from_date`/`to_date`. Cụm xác nhận đồng ý: `dong y` (vi) / `I agree` (en).
- (Rà soát cuối) Chống gửi trùng: mỗi lịch nhớ mốc `schedule_delivered_through:<name>:<period>` (kết thúc UTC lớn nhất của kỳ đã gửi); dòng `reports` lưu thêm ngày địa phương của kỳ (schema v3) để khớp khi đổi múi giờ; `purge` giữ các dòng `reports` của lịch (không chứa nội dung phiên).
- (Rà soát cuối) `deny_projects` so khớp glob không phân biệt hoa thường trên tên hoặc id, coi `\` và `/` như nhau — một hàm dùng chung (`projects.is_denied`).
- (Rà soát cuối) `CLAUDE_CONFIG_DIR`: `init` lưu thành `claude_dir`; installer truyền biến cho job (systemd `Environment=`, cron theo lệnh, Windows `run-due --claude-config-dir`). `run-due` không đọc được cấu hình → ghi `logs/worklens.log` và (nếu có token ở env/keyring và chat id đã nhớ trong `run-due-state.json`) gửi 1 thông báo không chứa nội dung.
- (Rà soát cuối) Khóa cache digest gồm tên provider (digest của LLM giả không dùng lại cho provider thật). Che giá trị header `Cookie`/`Set-Cookie` và `curl --cookie`.

## 12. Để lại cho người xây dựng
- Prompt cụ thể cho từng tầng digest, tinh chỉnh trên dữ liệu thật.
- Chi tiết style PDF (màu, khoảng cách) — dễ đọc, trung tính, chuyên nghiệp.
- Cờ chính xác của `claude -p` để tắt tool / chọn output (xác minh với `claude --help` hiện hành).
- Thiết kế trực quan trang web.
