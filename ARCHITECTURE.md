# Architecture Record · Day 24 · Track 3

Tài liệu mô tả kiến trúc hệ multi-agent điều tra 100 khiếu nại thương mại điện tử qua MCP Evidence Gateway trong `src/student_agent/workflow.py`.

## 1. System overview

Luồng xử lý từ tệp đầu vào `inputs/<case_id>.json` qua Coordinator, các Specialist Agent, Verifier tới đầu ra `outputs/<case_id>.json` và trace `traces/trace.jsonl`:

```mermaid
flowchart TB
    IN[/"inputs/<case_id>.json"/] --> CLI["day24 run (ghi case_received)"]
    CLI --> COORD["Coordinator (solve_case)<br/>phân loại intent bằng luật, điều phối, ghép output"]

    COORD -- "task_assigned" --> ORD["order-agent<br/>get_order, get_order_items"]
    COORD -- "task_assigned" --> PAY["payment-agent<br/>get_payments"]
    COORD -- "task_assigned" --> SHP["shipment-agent<br/>get_shipment"]
    COORD -- "task_assigned" --> REF["refund-agent<br/>get_refunds"]
    COORD -- "task_assigned" --> POL["policy-agent<br/>get_policy"]

    ORD & PAY & SHP & REF & POL -- "gateway.call()" --> RG["ResilientGateway<br/>idempotency · retry (max 3) · timeout 60s"]
    RG -- "MCP HTTP + Bearer MCP_API_KEY" --> SRV["MCP Evidence Gateway (day24 mock-server)"]
    SRV -- "evidence + evidence_ref" --> RG

    ORD & PAY & SHP & REF & POL -- "tool_result_consumed + handoff" --> COORD
    COORD -- "output nháp + CaseContext" --> VER["verifier<br/>kiểm chéo invariant, không gọi tool"]
    VER -- "verification_completed" --> OUT[/"outputs/<case_id>.json · traces/trace.jsonl"/]
```

Nguyên tắc cốt lõi:
- Mọi dữ liệu nghiệp vụ chỉ được đọc qua `ResilientGateway` (MCP); code không truy cập trực tiếp `mock-data/world.json` hay `mock-data/audit.jsonl`.
- Mỗi specialist agent chỉ sở hữu các tool thuộc miền của mình; Coordinator và Verifier không gọi MCP tool.
- Mọi kết luận tài chính, bên chịu trách nhiệm và xử lý xung đột nguồn đều bám sát chính sách trả về từ `get_policy(topic)`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Quyền gọi tool MCP | Output / handoff |
| --- | --- | --- | --- | --- |
| `coordinator` | `case` (`case_id`, `referenced_order_ids`, `customer_message`), kết quả handoff từ specialist | Phân loại intent sơ bộ bằng luật (`_classify_intent`), lập lịch gọi specialist tối thiểu đúng miền, phát hiện xung đột dữ liệu, ghép output nháp | **Không gọi tool** | `task_assigned` tới từng specialist; chuyển output nháp sang `verifier` |
| `order-agent` | `case_id`, `order_id` | Tra cứu trạng thái đơn hàng (`order_status`, ngày giao/hẹn) và danh sách item (`price`, `freight_value`, `shipping_limit_date`, `seller_id`) khi cần | `get_order`, `get_order_items` | `tool_result_consumed`, `handoff` (`ORDER_FOUND` / `ORDER_NOT_FOUND`, `ITEMS_FOUND` / `ITEMS_EMPTY`) |
| `payment-agent` | `case_id`, `order_id` | Lấy danh sách thanh toán, tách giao dịch `captured`, phát hiện trừ trùng (`authorization_id` + `payment_value`), tính tổng đã thu | `get_payments` | `tool_result_consumed`, `handoff` (`PAYMENTS_FOUND` / `NO_PAYMENTS`) |
| `shipment-agent` | `case_id`, `order_id` | Lấy bản ghi vận chuyển của hãng (`carrier_id`, `handed_to_carrier_at`, `delivered_at`, `estimated_delivery_date`) | `get_shipment` | `tool_result_consumed`, `handoff` (`SHIPMENT_FOUND` / `SHIPMENT_NOT_FOUND`) |
| `refund-agent` | `case_id`, `order_id` | Kiểm tra bản ghi hoàn tiền hiện có (`refund_id`, `status`: `pending` / `failed`, `amount`, `payment_reference`) | `get_refunds` | `tool_result_consumed`, `handoff` (`REFUNDS_FOUND` / `NO_REFUNDS`) |
| `policy-agent` | `case_id`, `topic` (`refund`, `late_delivery`, `refund_sla`, `payments`, `data_sources`) | Truy xuất quy tắc nghiệp vụ hiện hành và xác nhận áp dụng luật | `get_policy` | `tool_result_consumed`, `policy_decided`, `handoff` (`POLICY_<TOPIC>_RETURNED`) |
| `verifier` | Output nháp, `CaseContext` (`received_refs`) | Kiểm tra toàn bộ invariant trước khi chốt; hạ cấp về `insufficient_evidence` nếu vi phạm | **Không gọi tool** | `verification_completed` (`PASS` hoặc `DOWNGRADED_<REASON>`) và output cuối |

## 3. Giao tiếp giữa các agent

- **Tương quan theo `case_id` (`CaseContext`)**: Mỗi case khởi tạo một `CaseContext(case_id, order_id)` độc lập, lưu `received_refs` (mọi `evidence_ref` thật nhận được trong case) và `cited_refs` (các ref được trích dẫn vào output). `ResilientGateway.forget_case(case_id)` xóa cache sau khi case kết thúc để đảm bảo không rò rỉ dữ liệu giữa các case.
- **Điều kiện handoff và luồng rẽ nhánh**:
  1. `coordinator` luôn giao `LOOKUP_ORDER` cho `order-agent` trước. Nếu `found=false` → dừng sớm, kết luận `insufficient_evidence` (trích chính ref `found=false`).
  2. Nếu `order_status` là `canceled` hoặc `unavailable`: khi khách hỏi trạng thái hoàn tiền (`intent == "refund_status"`), giao `refund-agent` → nếu có refund, giao `policy-agent(refund_sla)` để phân loại `refund_pending` / `refund_failed`. Nếu chưa có refund, giao `payment-agent` (và `order-agent` lấy item nếu `unavailable`) + `policy-agent(refund)`.
  3. Nếu `intent == "payment"`: giao `payment-agent` kiểm tra trùng capture trước (`duplicate_charge` chỉ cần `payment` + `policy(payments)`). Nếu không trùng, giao `order-agent` lấy item + `policy-agent(payments)` để phân biệt `payment_mismatch` và `valid_split_payment`.
  4. Nhánh giao hàng: giao `shipment-agent` trước; nếu phát hiện lệch ngày giao với `order`, giao `policy-agent(data_sources)`; tiếp theo giao `policy-agent(late_delivery)`. Nếu giao đúng/trước hạn theo ngày lịch → `unsupported_claim` (không cần gọi `get_order_items`). Nếu giao trễ → giao `order-agent` lấy item để so `handed_to_carrier_at` với `max(shipping_limit_date)` theo đầy đủ ngày và giờ, phân loại `late_delivery_seller` / `late_delivery_logistics`.
- **Chống vòng lặp và giới hạn thời gian**: Đồ thị điều phối là DAG thuần (không có chu trình gọi lại giữa các specialist), mỗi lời gọi MCP bị giới hạn bởi `call_timeout=60s` và `max_attempts=3` trong `ResilientGateway`.
- **Trace quan sát được**: Chỉ ghi `event_type`, `actor`, `target`, `decision_code`, `tool_name`, `evidence_refs` và cờ `degraded`; không ghi nội dung suy luận hay dữ liệu cá nhân.

## 4. Evidence lifecycle

1. **Thu thập và kiểm contract**: Mọi phản hồi MCP đi qua `EvidenceGateway.call()` được kiểm tra schema `mcp-evidence-response-v1.schema.json` ngay tại client trước khi trả về cho specialist.
2. **Ghi nhận provenance**: Specialist gọi `ctx.record(ev, cite=True)` lưu `evidence_ref` vào `ctx.received_refs` (thuộc riêng `case_id` hiện tại) và `ctx.cited_refs`, đồng thời phát sự kiện `tool_result_consumed` với đúng `actor` và `tool_name`.
3. **Bằng chứng vắng mặt (`found=false` hoặc `items=[]`)**: Vẫn là evidence hợp lệ do server cấp; được trích dẫn cho `insufficient_evidence` (ví dụ đơn không tồn tại) hoặc `unavailable_order_paid` (đơn không có item nên `seller_ids=[]`).
4. **Tính tối thiểu (precision)**: Chỉ gọi và trích dẫn các domain trực tiếp phục vụ kết luận (ví dụ không gọi `get_order_items` cho `duplicate_charge` hoặc `unsupported_claim` giao đúng hạn; không gọi `get_refunds` cho `canceled_order_paid` khi khách báo bị trừ tiền chưa hoàn).
5. **Cô lập giữa các case**: `CaseContext` tạo mới cho từng case và `ResilientGateway` gắn `case_id` vào khóa idempotency (`idem_<sha256>`), tuyệt đối không tái sử dụng evidence chéo case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff (`base=0.5s`, `max=8s`) + jitter ±25%, `call_timeout=60s` (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, CLI ghi `insufficient_evidence` (`fallback.py`, confidence `0.2`, refund `0`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (HTTP 404 / error) | Không: negative cache theo idempotency key | Trả `data.found=false` thành bằng chứng vắng mặt (`insufficient_evidence`) hoặc CLI fallback | `tool_result_consumed` + `ORDER_NOT_FOUND` hoặc `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | `GatewayError(invalid_response)` → CLI fallback, không dùng dữ liệu hỏng | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Hệ hiện tại chạy thuần rule-based (`LLM_PROVIDER=""`), không phụ thuộc LLM | Không áp dụng (rule-based) |
| Source conflict (`order.order_delivered_customer_date` ≠ `shipment.delivered_at`) | Không (dữ liệu hợp lệ nhưng lệch nguồn) | Gọi `policy-agent` lấy `get_policy(topic="data_sources")`, chọn nguồn `shipment` làm nguồn chuẩn (`CARRIER_TRACKING_AUTHORITATIVE`) và ghi đầy đủ vào `data_conflicts` | `policy_decided` (`POLICY_DATA_SOURCES_APPLIED`) |
| Invalid specialist result / vi phạm invariant ở Verifier | Không | Verifier không sửa tay kết quả mà hạ cấp toàn bộ case về `insufficient_evidence_output` (status `needs_investigation`, confidence `0.2`, refund `0`, chỉ giữ `evidence_refs` hợp lệ) | `verification_completed`, `DOWNGRADED_<REASON>`, `attributes.degraded=true` |

Kiểm thử offline: `day24 simulate` và `pytest -q` (65 test).

## 6. Verification invariants

Trước khi trả kết quả về CLI, `_verify_and_finalize()` của `verifier` kiểm tra 6 bất biến:
1. **Evidence ownership & provenance**: Mọi `evidence_ref` trong `output["evidence_refs"]` phải tồn tại trong `ctx.received_refs` (do MCP server cấp trong chính `case_id` này), không trùng lặp, tối đa 30 ref, và không rỗng.
2. **Money totals**: `abs(sum(refund_lines[].amount_brl) - recommended_refund_brl) <= 0.01` (làm tròn 2 chữ số BRL).
3. **Status / refund / action consistency**:
   - `case_status == "no_action"` ⇒ `recommended_refund_brl == 0`.
   - `case_status == "action_required"` ⇒ `resolution_actions` không rỗng, không trùng lặp.
   - `primary_issue == "insufficient_evidence"` ⇒ `recommended_refund_brl == 0` và `confidence <= 0.5`.
4. **Seller responsibility consistency**: Nếu `responsible_parties` có `party_type == "seller"`, `party_id` bắt buộc khác `null` và nằm trong `affected_entities.seller_ids`.
5. **Entity scope**: `affected_entities` (`order_ids`, `item_ids`, `seller_ids`, `payment_references`, `shipment_ids`) chỉ trích từ dữ liệu evidence đã nhận, khử trùng lặp, giới hạn 20 phần tử/nhóm.
6. **Confidence bounds**: `0.0 <= confidence <= 1.0` (mức `0.90–0.97` khi đầy đủ evidence khẳng định, `0.20` khi `insufficient_evidence`).

Nếu bất kỳ bất biến nào thất bại, `verifier` hạ cấp kết luận về `insufficient_evidence` và ghi `DOWNGRADED_<REASON>`.

## 7. Reproducibility

- **Môi trường & phiên bản**: Python 3.12.16 trong `.venv`, cài từ `pyproject.toml` bằng `python -m pip install -e ".[dev]"`. Không dùng GPU (chạy thuần CPU).
- **Cấu hình model / LLM**: Chạy thuần rule-based (`LLM_PROVIDER=""` trong `.env`), hoàn toàn tất định (deterministic) cho cùng dữ liệu đầu vào khi `fault-rate = 0`.
- **Retry & concurrency**: `RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0, jitter=0.25, call_timeout=60.0)` trong `resilience.py`; `day24 run` thực thi tuần tự/đồng thời theo cấu hình chuẩn của CLI, sử dụng `MCP_ENDPOINT=http://127.0.0.1:8001/mcp` và `MCP_API_KEY` cá nhân trong `.env` (không commit `.env`).
- **Lệnh tái lập đầy đủ**:
  ```powershell
  .\.venv\Scripts\day24.exe mock-server
  .\.venv\Scripts\day24.exe run --note "final"
  .\.venv\Scripts\day24.exe validate
  .\.venv\Scripts\day24.exe package
  .\.venv\Scripts\day24.exe verify --mssv 2A202603777
  ```
