# Báo cáo Day 24 · Track 3 · Trần Phạm Minh Sơn · 2A202603802

Fork: https://github.com/sontpm/K5-L3B-Track3-Day24-TranPhamMinhSon-2A202603802-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Không tiêm lỗi 503 ($p = 0$), mọi lời gọi MCP thành công ngay lần thử đầu tiên (`server_calls = requests = 352`), không phát sinh retry và không có case nào bị fallback. |
| `fault=0.05` | `19` (khoảng `15`–`23`) | `0` (tối đa `1`) | Với $N \approx 352$ lời gọi logic và xác suất lỗi mỗi lần gọi $p = 0.05$, kỳ vọng số retry là $N(p + p^2) = 352 \times 0.0525 \approx 18.5$. Xác suất một lời gọi lỗi cả 3 lần liên tiếp là $p^3 = 0.000125$ (kỳ vọng $\approx 0.044$ trên 352 lời gọi), nên cơ chế retry gần như che hết lỗi. |
| `fault=0.2` | `84` (khoảng `70`–`95`) | `3` (khoảng `2`–`4`) | Với $p = 0.2$, kỳ vọng số retry là $N(p + p^2) = 352 \times 0.24 \approx 84.5$. Xác suất một lời gọi thất bại cả 3 lần thử là $p^3 = 0.008$, tương ứng kỳ vọng $352 \times 0.008 \approx 2.82$ lời gọi văng `GatewayError(transient)`, làm khoảng 2–4 case rơi vào fallback `insufficient_evidence`. |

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

Không làm bài nâng cao (bonus).
