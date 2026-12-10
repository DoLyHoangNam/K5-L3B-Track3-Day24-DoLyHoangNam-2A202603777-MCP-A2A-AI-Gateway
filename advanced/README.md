# Bài tập nâng cao (Bonus) · Day 24 · Track 3

Thư mục này chứa cả 2 bài tập nâng cao (không sửa `src/student_agent/workflow.py`):

## 1. MCP Apps · Màn hình duyệt case (`advanced/mcp_apps/`)

- **Server**: `advanced/mcp_apps/server.py` (tên server `case-review`, dùng `mcp.server.apps.Apps` + `MCPServer`).
  - Chỉ đọc `outputs/` và `traces/trace.jsonl`; không gọi Evidence Gateway, không sửa `outputs/`.
  - `review_case(case_id)` gắn UI `ui://case-review/review.html` (MIME `text/html;profile=mcp-app`), phát hiện các `evidence_ref` không có `tool_result_consumed` tương ứng.
  - `flag_case(case_id, reason_code)` chỉ cho UI gọi (`visibility=["app"]`), kiểm tra `CASE_ID_PATTERN` (chặn path traversal) và `^[A-Z][A-Z0-9_]{2,79}$`, ghi idempotent vào `review/flags.jsonl`.
  - `list_cases()` và `list_flagged()` cho model.
- **UI**: `advanced/mcp_apps/review.html` (HTML tự chứa, không CDN, giao tiếp JSON-RPC qua `postMessage`, chỉ render bằng `textContent`).
- **Cách chạy server**:
  ```powershell
  $env:PYTHONPATH = "."
  .\.venv\Scripts\python.exe -m advanced.mcp_apps.server
  ```
- **Chạy test in-process (`mcp.Client`)**:
  ```powershell
  $env:PYTHONPATH = "."
  .\.venv\Scripts\pytest.exe -q advanced/mcp_apps/test_mcp_apps.py
  ```

## 2. AG-UI · Timeline điều tra thời gian thực & Chat (`advanced/ag_ui/`)

- **Backend**: `advanced/ag_ui/app.py` (Starlette + `ag_ui.core` + `ag_ui.encoder.EventEncoder`).
  - Bọc `ResilientGateway` bằng `ObservingGateway` (`TOOL_CALL_START -> ARGS -> END -> RESULT`, chỉ gửi tóm tắt `{evidence_ref, domain, found, retries}`).
  - Bọc `TraceWriter` bằng `ObservingTrace` (`STEP_STARTED` / `STEP_FINISHED` + `STATE_DELTA` `add /timeline/-`), ghi trace riêng vào `traces/agui-trace.jsonl`.
  - Hỗ trợ chat hỏi tiếp trong cùng `threadId` chỉ dựa trên `output` đã có.
  - Khi solver ném lỗi (kể cả `NotImplementedError`), stream kết thúc bằng `RUN_ERROR` và dừng ngay.
- **Frontend**: `advanced/ag_ui/index.html` (2 khung Timeline + Chat, tự parse SSE qua `ReadableStream` và áp dụng JSON Patch).
- **Cách chạy demo** (cần `day24 mock-server` đang chạy ở terminal riêng, ví dụ `--fault-rate 0.05`):
  ```powershell
  $env:PYTHONPATH = "."
  .\.venv\Scripts\python.exe -m advanced.ag_ui.app
  # Mở trình duyệt tại http://127.0.0.1:8002
  ```
- **Chạy test thứ tự sự kiện & JSON Patch**:
  ```powershell
  $env:PYTHONPATH = "."
  .\.venv\Scripts\pytest.exe -q advanced/ag_ui/test_ag_ui.py
  ```
