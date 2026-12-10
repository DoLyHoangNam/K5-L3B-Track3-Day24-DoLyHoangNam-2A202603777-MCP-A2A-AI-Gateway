# Báo cáo Day 24 · Track 3 · Do Ly Hoang Nam · 2A202603777

Fork: https://github.com/DoLyHoangNam/K5-L3B-Track3-Day24-DoLyHoangNam-2A202603777-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `e0f10cd` (commit trước lần chạy `fault=0` đầu tiên trong `results/runs.csv`).

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Server không tiêm lỗi 503 (`p = 0`), nên mọi lời gọi trong 333 `requests` đều thành công ngay ở lần thử đầu tiên (`attempt = 1`), không kích hoạt retry hay `GatewayError`. |
| `fault=0.05` | `15–20` (kỳ vọng ~17,5) | `0` | Với 333 `requests` và `RetryPolicy(max_attempts=3)` (tối đa 2 lần retry/request), số retry kỳ vọng là $333 \times (p + p^2) = 333 \times 0{,}0525 \approx 17{,}5$. Xác suất 3 lần liên tiếp lỗi chỉ là $p^3 = 0{,}000125$, nên số lỗi vượt ngưỡng kỳ vọng là $333 \times 0{,}000125 \approx 0{,}04 \Rightarrow$ dự đoán 0 case fallback. |
| `fault=0.2` | `70–90` (kỳ vọng ~80) | `2–4` (kỳ vọng ~2,7) | Với `p = 0,2`, số retry kỳ vọng trên ~333 `requests` là $333 \times (0{,}2 + 0{,}04) \approx 80$ (có thể thấp hơn một chút nếu case bị ngắt sớm khi `get_order` thất bại). Xác suất 3 lần liên tiếp đều gặp 503 là $p^3 = 0{,}008$, nên kỳ vọng khoảng $333 \times 0{,}008 \approx 2{,}7$ lời gọi hết retry, đẩy 2–4 case về fallback `insufficient_evidence`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở `fault=0`: khớp hoàn toàn (`retries = 0`, `fallback_cases = 0`).
- Ở `fault=0.05`: khớp trong khoảng dự đoán (`retries = 15` nằm trong `15–20`, `fallback_cases = 0`).
- Ở `fault=0.2`: `retries = 87` nằm đúng trong khoảng dự đoán `70–90`, nhưng `fallback_cases = 1` thấp hơn khoảng dự đoán `2–4`. Nguyên nhân là biến thiên ngẫu nhiên của phân phối nhị thức/Poisson với kỳ vọng $\lambda = 333 \times 0{,}2^3 = 2{,}664$: xác suất quan sát đúng 1 lần thất bại sau 3 attempt là $P(X=1) \approx e^{-2{,}664} \times 2{,}664 \approx 18{,}6\%$. Ngoài ra, tổng `requests` ở `fault=0.2` vẫn giữ nguyên `333` (không giảm so với `fault=0`) vì case duy nhất bị fallback (`L3A_MOCK_003`) gặp 503 liên tiếp ở lời gọi cuối cùng (`get_policy`) chứ không phải ở `get_order`.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `workflow_sha`, `requests`, `server_calls`, `retries`, `failures`, `fallback_cases`):

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `bbefca695676` | `333` | `333` | `0` | `0` | `0` |
| `fault=0.05` | `bbefca695676` | `333` | `348` | `15` | `0` | `0` |
| `fault=0.2` | `bbefca695676` | `333` | `420` | `87` | `1` | `1` |

*(Ghi chú: lần chạy chốt bài `note=final` sau khi khởi động lại server không lỗi cũng ghi nhận `workflow_sha = bbefca695676`, `requests = 333`, `server_calls = 333`, `retries = 0`, `failures = 0`, `fallback_cases = 0`.)*

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Với `RetryPolicy(max_attempts=3)`, cơ chế retry che phủ hoàn toàn 100% lỗi tạm thời ở `fault=0.05`: toàn bộ `15` lần gặp lỗi 503 đều được phục hồi (`retries = 15`, `failures = 0`, `fallback_cases = 0`, tăng `15` retry so với `fault=0` nhưng vẫn giữ `0` fallback). Khi nâng lên `fault=0.2`, retry tiếp tục che phủ `87` lần lỗi tạm thời nhưng bắt đầu xuất hiện `failures = 1` (`transient: 1`) và `fallback_cases = 1` (so với `0` fallback ở `fault=0` và `fault=0.05`).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm số lời gọi logic của các agent (`333` trên cả 3 điều kiện), còn `server_calls` đếm mọi lần gửi thực tế tới MCP server bao gồm cả các lần thử lại (`server_calls = requests + retries` khi `cache_hits = 0` và `inflight_joins = 0`). Cụ thể:
  - Ở `fault=0`: `server_calls = 333`, bằng `requests = 333` (chênh lệch `0`).
  - Ở `fault=0.05`: `server_calls = 348`, lớn hơn `requests = 333` đúng `15` lời gọi (tăng `+4,50%`, khớp `retries = 15`).
  - Ở `fault=0.2`: `server_calls = 420`, lớn hơn `requests = 333` đúng `87` lời gọi (tăng `+26,13%`, khớp `retries = 87`).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Ở `fault=0.2`, case `L3A_MOCK_003` bị fallback do lời gọi `get_policy` gặp `503 service unavailable` đủ 3 lần liên tiếp (`GatewayError [transient] after 3 attempt(s)`). Khi fallback, CLI ghi kết luận an toàn `primary_issue = insufficient_evidence`, `case_status = needs_investigation`, `confidence = 0.2`, `recommended_refund_brl = 0.0` (thay vì kết luận đúng ở `fault=0` là `canceled_order_paid`, `case_status = action_required`, `confidence = 0.96`, `recommended_refund_brl = 187.67`). Việc không đoán dữ liệu giữ an toàn nhưng khiến case đó mất toàn bộ điểm nghiệp vụ nếu nộp bằng bản chạy có lỗi.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả chạy `day24 simulate`:

| `scenario` | `naive` | `naive calls` | `resilient` | `resilient calls` | `retry` | `dedup` | `llm` | `detail` |
|---|---|---|---|---|---|---|---|---|
| `happy_path` | `OK` | `4` | `OK` | `4` | `0` | `0` | `-` | |
| `transient_timeout` | `CRASH` | `2` | `OK` | `3` | `1` | `0` | `-` | `naive: TimeoutError: MCP tool get_payments timed out` |
| `server_503_twice` | `CRASH` | `1` | `OK` | `4` | `2` | `0` | `-` | `naive: RuntimeError: MCP tool get_order failed: 503 service unavailable` |
| `hung_call` | `OK` | `2` | `OK` | `3` | `1` | `0` | `-` | |
| `full_outage` | `CRASH` | `2` | `FALLBACK` | `4` | `2` | `0` | `-` | `transient -> insufficient_evidence` |
| `not_found` | `CRASH` | `1` | `FALLBACK` | `1` | `0` | `0` | `-` | `not_found -> insufficient_evidence` |
| `bad_response` | `CRASH` | `2` | `FALLBACK` | `2` | `0` | `0` | `-` | `invalid_response -> insufficient_evidence` |
| `duplicate_calls` | `OK` | `5` | `OK` | `2` | `0` | `3` | `-` | |
| `llm_primary_down` | `CRASH` | `1` | `OK` | `1` | `0` | `0` | `secondary` | `naive: LLMError: overloaded` |
| `llm_bad_json` | `CRASH` | `1` | `OK` | `1` | `0` | `0` | `secondary` | `naive: ValueError: no JSON object in response` |
| `llm_all_down` | `CRASH` | `1` | `FALLBACK` | `1` | `0` | `0` | `rule_fallback` | `LLM down -> rule` |

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **Kịch bản `server_503_twice`**: Hệ naive bị `CRASH` ngay sau `1` lời gọi (`RuntimeError: 503 service unavailable`). Trong `resilience.py`, hàm `classify()` nhận diện chuỗi `"503"` / `"unavailable"` trong `TRANSIENT_MARKERS` là `ErrorKind.TRANSIENT`, sau đó `_call_with_retry()` thực hiện retry có giới hạn (`max_attempts = 3`) kèm exponential backoff + jitter (`RetryPolicy.delay()`), giúp hệ resilient thực hiện `2` lần retry (`resilient calls = 4`) và hoàn thành `OK`.
- **Kịch bản `duplicate_calls`**: Hệ naive gửi thừa `5` lời gọi lên server, trong khi `ResilientGateway.call()` tính khóa `idempotency_key(case_id, tool_name, arguments)` và dùng cache kết quả (`_results`) kết hợp gộp lời gọi đang bay (`_inflight`), khử trùng `dedup = 3` và giảm xuống chỉ còn `2` lời gọi thực tới server (giảm 60% số lần gọi server so với naive ở cùng kịch bản `duplicate_calls`).

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách nói**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"` (`customer_id: null`, `referenced_order_ids: ["17730abfa8d9d28e57620c6e99043790"]`).
- **Luồng agent & tool**: `coordinator` giao `LOOKUP_ORDER` cho `order-agent` → `order-agent` gọi `get_order(order_id="17730abfa8d9d28e57620c6e99043790")`. Server trả evidence `ev_MOCK_RLUvuc0ZfmZCZ94SBVui7KH_hwcuxmuX` với `data.found = false`. `order-agent` ghi `tool_result_consumed` và handoff `ORDER_NOT_FOUND`. `coordinator` dừng sớm, không gọi thêm tool vô ích và chuyển sang `verifier` (`PASS`).
- **Kết luận & confidence**: `primary_issue = insufficient_evidence`, `case_status = needs_investigation`, `confidence = 0.2`, `recommended_refund_brl = 0.0`, `responsible_parties = [unknown]`, `resolution_actions = ["REQUEST_ORDER_CONFIRMATION", "ESCALATE_TO_MANUAL_REVIEW"]`. Lý do: đơn không tồn tại trong hệ thống nên không có dữ liệu để xác nhận hay bác bỏ lời khai của khách; chính ref `found=false` là bằng chứng hợp lệ của sự vắng mặt.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách nói**: `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Luồng agent & tool**:
  1. `order-agent` gọi `get_order` (`ev_MOCK_76QORUV-9j6Rj5fDQflzdrp2Uf9SmkRC`) → `ORDER_FOUND`.
  2. `shipment-agent` gọi `get_shipment` (`ev_MOCK_plRa8SDlS4gCbDo37eOsMAnztktyAons`) → `SHIPMENT_FOUND` (`shipment_id: shp_e7b02ba14ca27a5b`, `carrier_id: carrier_loggi`).
  3. `coordinator` phát hiện `order.order_delivered_customer_date` lệch với `shipment.delivered_at` → giao `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_aAcy-oCL3G4wY_1kyIl24RUbnRm24hlH`, `POLICY_DATA_SOURCES_APPLIED`), xác nhận `shipment` (carrier tracking) là nguồn chuẩn và ghi `data_conflicts` (`field: delivered_at`, `sources: ["order", "shipment"]`, `selected_source: "shipment"`, `resolution_code: "CARRIER_TRACKING_AUTHORITATIVE"`).
  4. `policy-agent` gọi `get_policy(topic="late_delivery")` (`ev_MOCK_IcS_LvPqbqPIIAFvbroyw3b5-crVhZAM`, `POLICY_LATE_DELIVERY_APPLIED`). Sau khi xác nhận ngày lịch giao hàng sau `estimated_delivery_date`, `order-agent` gọi `get_order_items` (`ev_MOCK_vKwvnJKdjZ1JWXh-61x626-91g-enXRg`) để kiểm tra `shipping_limit_date` và lấy `freight_value = 14.1` BRL.
- **Kết luận & confidence**: Vì `handed_to_carrier_at <= shipping_limit_date` (seller giao cho hãng đúng hạn), hệ kết luận `primary_issue = late_delivery_logistics`, `case_status = action_required`, `confidence = 0.96`, `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, `recommended_refund_brl = 14.1` (`entity_id: be8e82214fcaada34c6b645f54e20737`), `resolution_actions = ["REFUND_FREIGHT", "NOTIFY_LOGISTICS_PARTNER"]`. `verifier` trả `PASS` với đủ 5 `evidence_refs`.

### 3.3 Một case từng xử lý chưa tối ưu / rủi ro fallback: `L3A_MOCK_003`

- **Lời khách nói**: `"My order 2c8740f9df6d253c15dc035eba80ebed was canceled but I was still charged R$ 187.67. Please refund me."`
- **Vấn đề từng gặp và điểm không chắc**:
  1. Ở phiên bản `dev` đầu tiên (`workflow_sha = 19b1a8a103d6`, `requests = 361`), mình cho nhánh `canceled` gọi thêm `get_refunds` trước `get_payments` và trích dẫn cả ref `refunds: []` vào `evidence_refs`. Điều này làm giảm độ chính xác (precision) của tập evidence vì với `canceled_order_paid` khi khách báo bị trừ tiền chưa hoàn, domain cần thiết chỉ là `order`, `payment` và `policy(refund)`. Sau khi sửa điều kiện chỉ gọi `get_refunds` khi `intent == "refund_status"`, tổng `requests` ở `fault=0` giảm từ `361` xuống `333` (`workflow_sha = bbefca695676`).
  2. Trong thí nghiệm `fault=0.2`, chính `L3A_MOCK_003` là case duy nhất rơi vào fallback vì `get_policy(topic="refund")` bị 503 cả 3 lần, khiến kết quả từ `canceled_order_paid` (`187.67` BRL) bị hạ về `insufficient_evidence` (`0.0` BRL). Ở lần chạy `final` (`fault=0`), case này dùng 3 evidence (`ev_MOCK_UJR-7o33LHmCrYKYl7EYXXl-OEQ2NXWm` từ `get_order`, `ev_MOCK_4SA2Sgt0x_9Y5VfVfkbHq2QsIsbVH3QF` từ `get_payments`, `ev_MOCK__ZBd2aehVIABBFPocn1MU-4aDepXXX6w` từ `get_policy`), kết luận `canceled_order_paid`, `confidence = 0.96`, `recommended_refund_brl = 187.67`.
- **Cách cải thiện nếu mở rộng**: Dùng `gateway.try_call("get_policy", ...)` cho các bước không làm mất dữ liệu cốt lõi để vẫn giữ lại các `evidence_ref` đã thu thập từ `order-agent` và `payment-agent` trong output hạ cấp (`needs_investigation`) thay vì bỏ trống `evidence_refs` khi CLI fallback.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, một hệ quả cụ thể cho kết luận:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist (2016–2018), có tình huống được tiêm thêm (refund, trùng capture, thu thừa, xung đột nguồn) | Các ngưỡng sai số tiền (`0,02` BRL), cấu trúc `authorization_id` và luật một-refund-một-đơn khớp với bộ Olist bổ sung, nhưng không thể suy thẳng ra sàn thương mại điện tử thật vốn có hoàn tiền một phần, chargeback ngân hàng hoặc nhiều đợt giao hàng trên cùng một đơn. |
| Lời khiếu nại sinh từ mẫu câu tiếng Anh | Bộ phân loại intent bằng từ khóa (`_classify_intent`) đạt phân bổ 100/100 case rõ ràng trên các mẫu câu này, nhưng sẽ dễ định tuyến sai specialist khi gặp tin nhắn đời thực đa ngôn ngữ, viết tắt, sai chính tả hoặc gộp nhiều khiếu nại trong một câu. |
| Gateway chạy local (`day24 mock-server`), lỗi tiêm ngẫu nhiên độc lập theo `--fault-rate` | Mô hình lỗi độc lập ($p^3$) khiến `RetryPolicy(max_attempts=3)` che phủ tốt tới `fault=0.05` (`0` fallback) và chỉ `1` fallback ở `fault=0.2`; trong thực tế, lỗi mạng hoặc sập dịch vụ thường xảy ra theo cụm (correlated outage), khi đó retry ngắn sẽ thất bại hàng loạt và cần circuit breaker hoặc hàng đợi xử lý lại. |
| Chấm bằng scorer tự động so với đáp án có sẵn | Điểm phản ánh mức độ tuân thủ schema, provenance và các quy tắc cứng trong `get_policy`, nhưng không đánh giá được chất lượng giao tiếp chăm sóc khách hàng, khả năng xử lý ngoại lệ chính sách hay trải nghiệm người dùng cuối. |

## 5. Ghi nhận hỗ trợ

- **AI đã dùng**: Antigravity (trợ lý lập trình AI) hỗ trợ đọc tài liệu/schema, cấu trúc hóa khung multi-agent trong `src/student_agent/workflow.py`, chạy kiểm thử/thí nghiệm và rà soát trình bày `ARCHITECTURE.md` cùng báo cáo. Mọi logic nghiệp vụ, số liệu chạy thực tế và nội dung báo cáo đều được kiểm tra trực tiếp trên kết quả lệnh `day24`.
- **Tài liệu đã đọc**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `CHECKPOINTS.md`, `RUBRIC.md`, `RULES.md`, `SUBMISSION.md`, `contracts/schemas/l3a-output-v2.schema.json`, `contracts/schemas/trace-event-v1.schema.json`, `contracts/scoring/scoring-policy-v2.json`.
- **Người đã trao đổi**: Làm bài cá nhân, không trao đổi code hay số liệu với học viên khác.

## 6. Bonus (nếu làm)

Đã hoàn thành cả hai bài nâng cao trong thư mục `advanced/` (chi tiết cách chạy tại [advanced/README.md](../../advanced/README.md)), không sửa `src/student_agent/workflow.py`:

### 6.1 Bonus 1 · MCP Apps (`advanced/mcp_apps/`)

- **Thành phần**:
  - `advanced/mcp_apps/server.py`: MCP server `case-review` dùng `mcp.server.apps.Apps` + `MCPServer`, chỉ đọc `outputs/` và `traces/trace.jsonl`, không gọi Evidence Gateway và không sửa `outputs/`.
  - `review_case(case_id)` gắn UI `ui://case-review/review.html` (MIME `text/html;profile=mcp-app`), kiểm tra liên kết `tool_result_consumed` cho từng `evidence_ref` và báo `"không liên kết"` nếu thiếu.
  - `flag_case(case_id, reason_code)` có `_meta.ui.visibility = ["app"]`, chặn path traversal bằng `CASE_ID_PATTERN` (từ chối `../secrets`), kiểm tra `^[A-Z][A-Z0-9_]{2,79}$` và ghi idempotent vào `review/flags.jsonl`.
  - `list_cases()`, `list_flagged()` cho model; `advanced/mcp_apps/review.html` tự chứa, không CDN, chỉ dùng `textContent` và giao tiếp JSON-RPC qua `postMessage`.
- **Kiểm thử in-process (`mcp.Client`)**: `$env:PYTHONPATH="."; pytest -q advanced/mcp_apps/test_mcp_apps.py` → **3 passed**.
- **Ảnh chụp màn hình duyệt case (`L3A_MOCK_021`)**:

![MCP Apps Case Review UI](../../advanced/assets/mcp-apps-review.png)

### 6.2 Bonus 2 · AG-UI (`advanced/ag_ui/`)

- **Thành phần**:
  - `advanced/ag_ui/app.py`: Backend Starlette + `ag_ui.core` + `EventEncoder` bọc `solve_case` bằng `ObservingGateway` (`TOOL_CALL_START -> ARGS -> END -> RESULT`, chỉ stream tóm tắt `{evidence_ref, domain, found, retries}`) và `ObservingTrace` (`STEP_STARTED` / `STEP_FINISHED`, `STATE_DELTA` `add /timeline/-`), ghi trace demo riêng vào `traces/agui-trace.jsonl`.
  - `advanced/ag_ui/index.html`: Giao diện 2 khung (Timeline SSE + JSON Patch và Chat hỏi tiếp từ `output` đã có trong cùng `threadId`), không dùng CDN.
  - Xử lý lỗi: khi solver ném ngoại lệ (kể cả `NotImplementedError`), stream phát `RUN_ERROR` và dừng ngay.
- **Kiểm thử thứ tự sự kiện & JSON Patch**: `$env:PYTHONPATH="."; pytest -q advanced/ag_ui/test_ag_ui.py` → **2 passed**.
- **Ảnh chụp giao diện Timeline & Chat (chạy live với `day24 mock-server --fault-rate 0.05` trên `L3A_MOCK_021`)**:

![AG-UI Timeline and Chat](../../advanced/assets/ag-ui-timeline-chat.png)
