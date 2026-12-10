# Báo cáo Day 24 · Track 3 · Do Ly Hoang Nam · 2A202603777

Fork: https://github.com/DoLyHoangNam/K5-L3B-Track3-Day24-DoLyHoangNam-2A202603777-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: (sẽ cập nhật mã commit ngay sau khi commit dự đoán này)

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Server không tiêm lỗi 503 (`p = 0`), nên mọi lời gọi trong 333 `requests` đều thành công ngay ở lần thử đầu tiên (`attempt = 1`), không kích hoạt retry hay `GatewayError`. |
| `fault=0.05` | `15–20` (kỳ vọng ~17,5) | `0` | Với 333 `requests` và `RetryPolicy(max_attempts=3)` (tối đa 2 lần retry/request), số retry kỳ vọng là $333 \times (p + p^2) = 333 \times 0{,}0525 \approx 17{,}5$. Xác suất 3 lần liên tiếp lỗi chỉ là $p^3 = 0{,}000125$, nên số lỗi vượt ngưỡng kỳ vọng là $333 \times 0{,}000125 \approx 0{,}04 \Rightarrow$ dự đoán 0 case fallback. |
| `fault=0.2` | `70–90` (kỳ vọng ~80) | `2–4` (kỳ vọng ~2,7) | Với `p = 0,2`, số retry kỳ vọng trên ~333 `requests` là $333 \times (0{,}2 + 0{,}04) \approx 80$ (có thể thấp hơn một chút nếu case bị ngắt sớm khi `get_order` thất bại). Xác suất 3 lần liên tiếp đều gặp 503 là $p^3 = 0{,}008$, nên kỳ vọng khoảng $333 \times 0{,}008 \approx 2{,}7$ lời gọi hết retry, đẩy 2–4 case về fallback `insufficient_evidence`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

Không làm phần bonus trong phạm vi bài nộp này.
