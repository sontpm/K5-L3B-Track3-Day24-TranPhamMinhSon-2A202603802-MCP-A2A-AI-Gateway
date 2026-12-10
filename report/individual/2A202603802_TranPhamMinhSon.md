# Báo cáo Day 24 · Track 3 · Trần Phạm Minh Sơn · 2A202603802

Fork: https://github.com/sontpm/K5-L3B-Track3-Day24-TranPhamMinhSon-2A202603802-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `12e9b57`

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Không tiêm lỗi 503 ($p = 0$), mọi lời gọi MCP thành công ngay lần thử đầu tiên (`server_calls = requests = 352`), không phát sinh retry và không có case nào bị fallback. |
| `fault=0.05` | `19` (khoảng `15`–`23`) | `0` (tối đa `1`) | Với $N \approx 352$ lời gọi logic và xác suất lỗi mỗi lần gọi $p = 0.05$, kỳ vọng số retry là $N(p + p^2) = 352 \times 0.0525 \approx 18.5$. Xác suất một lời gọi lỗi cả 3 lần liên tiếp là $p^3 = 0.000125$ (kỳ vọng $\approx 0.044$ trên 352 lời gọi), nên cơ chế retry gần như che hết lỗi. |
| `fault=0.2` | `84` (khoảng `70`–`95`) | `3` (khoảng `2`–`4`) | Với $p = 0.2$, kỳ vọng số retry là $N(p + p^2) = 352 \times 0.24 \approx 84.5$. Xác suất một lời gọi thất bại cả 3 lần thử là $p^3 = 0.008$, tương ứng kỳ vọng $352 \times 0.008 \approx 2.82$ lời gọi văng `GatewayError(transient)`, làm khoảng 2–4 case rơi vào fallback `insufficient_evidence`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở điều kiện `fault=0`: dự đoán khớp tuyệt đối (`retries = 0` so với dự đoán `0`; `fallback_cases = 0` so với dự đoán `0`).
- Ở điều kiện `fault=0.05`: `fallback_cases = 0` khớp dự đoán `0`, nhưng thực tế `retries = 26`, cao hơn nhẹ so với khoảng dự đoán `15`–`23` (chênh `+7` so với kỳ vọng `18.5`). Nguyên nhân là server tiêm lỗi ngẫu nhiên theo phân phối Bernoulli độc lập với $p = 0.05$: trên $378$ lần gọi tới server (`server_calls`), độ lệch chuẩn của số lỗi khoảng $\sqrt{378 \times 0.05 \times 0.95} \approx 4.24$, nên $26$ lần retry nằm trong khoảng dao động $\pm 2\sigma$ hoàn toàn bình thường.
- Ở điều kiện `fault=0.2`: `retries = 86` nằm gọn trong khoảng dự đoán `70`–`95` (rất sát kỳ vọng `84.5`), còn `fallback_cases = 5` cao hơn 1 case so với cận trên `4` của dự đoán `2`–`4` (kỳ vọng `2.82`, độ lệch chuẩn $\approx \sqrt{2.82} \approx 1.68$). Cũng chú ý rằng vì 5 case dừng sớm ngay tại tool bị lỗi (cụ thể `L3A_MOCK_012` và `L3A_MOCK_086` dừng trước khi gọi `get_policy`, `L3A_MOCK_057` dừng trước `get_order_items`/`get_policy`), tổng `requests` ở `fault=0.2` giảm từ `352` (ở `fault=0`) xuống `347` (`-5` lời gọi logic chưa kịp thực hiện).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`). Ngoài 3 lần chạy thí nghiệm bên dưới, lần chạy `final` (`fault=0`, cùng `workflow_sha = 55a894c94a37`) đạt `requests = 352`, `server_calls = 352`, `retries = 0`, `failures = 0`, `fallback_cases = 0`.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `55a894c94a37` | `352` | `352` | `0` | `0` | `0` |
| `fault=0.05` | `55a894c94a37` | `352` | `378` | `26` | `0` | `0` |
| `fault=0.2` | `55a894c94a37` | `347` | `433` | `86` | `5` | `5` |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Tại điều kiện `fault=0.05`, `ResilientGateway` thực hiện `retries = 26` lần thử lại và che phủ toàn bộ 26 lỗi 503 tạm thời nên `failures = 0` và `fallback_cases = 0` (so với `retries = 0`, `fallback_cases = 0` ở điều kiện `fault=0`). Khi tăng mức lỗi lên `fault=0.2`, số `retries` tăng lên `86` nhưng do giới hạn `RetryPolicy(max_attempts=3)` chỉ thử tối đa 3 lần cho mỗi lời gọi, xác suất hỏng cả 3 lần là $0.2^3 = 0.008$, khiến `failures = 5` và `fallback_cases = 5` (chiếm 5% trên 100 case). Như vậy ngưỡng retry tối đa 3 lần che được hoàn toàn ở `fault=0.05` nhưng bắt đầu bộc lộ fallback rõ rệt ở `fault=0.2`.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Ở `fault=0`, không có retry nên `server_calls = requests = 352` (chênh lệch `0`). Khi có lỗi, mỗi lần retry lại gửi thêm đúng 1 request mới lên MCP server để thay cho lần thất bại trước đó, tuân theo đúng đẳng thức `server_calls = requests + retries` (khi không có cache hit): cụ thể ở `fault=0.05`, `server_calls = 378` lớn hơn `requests = 352` đúng `26` lượt (`= retries = 26`, tăng `7.39%`); ở `fault=0.2`, `server_calls = 433` lớn hơn `requests = 347` đúng `86` lượt (`= retries = 86`, tăng `24.78%`).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Có 5 case bị `GatewayError(transient)` sau 3 lần thử ở `fault=0.2`: `L3A_MOCK_012` (lỗi ở `get_payments`), `L3A_MOCK_057` (lỗi ở `get_shipment`), `L3A_MOCK_067` (lỗi ở `get_policy`), `L3A_MOCK_072` (lỗi ở `get_policy`) và `L3A_MOCK_086` (lỗi ở `get_refunds`). Khi rơi vào `fallback.py`, kết luận của cả 5 case đều bị CLI ép thành `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0`, `evidence_refs = []` và chỉ có `FALLBACK_TOOL_TRANSIENT` trong trace — thay vì kết luận đúng nghiệp vụ ở `fault=0` (ví dụ `L3A_MOCK_012` và `L3A_MOCK_086` thực chất là `canceled_order_paid`, `L3A_MOCK_057` là `late_delivery_logistics`, `L3A_MOCK_067` là `refund_failed`, `L3A_MOCK_072` là `refund_pending`). Tuy nhiên, cơ chế fallback giúp 95 case còn lại tiếp tục hoàn thành bình thường thay vì làm sập cả lô 100 case.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả chạy `day24 simulate` trên 11 kịch bản giả lập offline:

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Phân tích cơ chế trong `resilience.py`:

- **Chống crash do lỗi 503 tạm thời (`server_503_twice`)**: Ở kịch bản `server_503_twice`, `naive` gọi thẳng gateway nên bị `CRASH` ngay tại lời gọi đầu tiên (`calls = 1`) với `RuntimeError: 503 service unavailable`. Ngược lại, `ResilientGateway` dùng `classify(exc)` nhận diện `"503"` / `"unavailable"` trong `TRANSIENT_MARKERS` là `ErrorKind.TRANSIENT`, sau đó `_call_with_retry()` thử lại theo `RetryPolicy(max_attempts=3)` (exponential backoff + jitter), giúp case hoàn thành (`OK`, `calls = 4`, `retry = 2`). Nếu lỗi kéo dài quá 3 lần như `full_outage`, `GatewayError` được chuyển thành fallback `insufficient_evidence` an toàn thay vì crash.
- **Chống gọi trùng lãng phí (`duplicate_calls`)**: Ở `duplicate_calls`, `naive` gửi cả `5` lời gọi tới server (`calls = 5`), trong khi `resilient` chỉ gọi server `2` lần (`calls = 2`, `dedup = 3`) nhờ `idempotency_key(case_id, tool_name, arguments)` kết hợp cache kết quả `self._results` và gộp lời gọi đồng thời qua `self._inflight` trong `ResilientGateway.call()`.

## 3. Phân tích 3 case

Số liệu dưới đây trích trực tiếp từ lần chạy `final` (`fault=0`, `results/runs.csv` dòng `final`, `outputs/` và `traces/trace.jsonl`).

### 3.1 Một case `insufficient_evidence`

- **Case**: `L3A_MOCK_007` (order `17730abfa8d9d28e57620c6e99043790`).
- **Lời khách nói**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Luồng agent & tool**: `coordinator` giao việc `LOOKUP_ORDER` cho `order-agent`; `order-agent` gọi `get_order(case_id="L3A_MOCK_007", order_id="17730abfa8d9d28e57620c6e99043790")`. Server trả về `data.found = false` kèm `evidence_ref = "ev_MOCK_2syFHCvCahFFz1n-dV4Prw7yrYkqzQ_s"`. `order-agent` ghi `tool_result_consumed` rồi bàn giao `ORDER_NOT_FOUND`; `verifier` kiểm tra và ghi `verification_completed` (`PASS`).
- **Kết luận & vì sao**: `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.3`, `recommended_refund_brl = 0.0`, `resolution_actions = ["ESCALATE_TO_MANUAL_REVIEW"]`, trích dẫn đúng `ev_MOCK_2syFHCvCahFFz1n-dV4Prw7yrYkqzQ_s`. Không kết luận `unsupported_claim` vì hệ thống không tìm thấy bản ghi đơn hàng nên **không có bằng chứng** chứng minh khách nói đúng hay sai — bản ghi `found=false` là bằng chứng của sự vắng mặt.

### 3.2 Một case có `data_conflicts`

- **Case**: `L3A_MOCK_021` (order `be8e82214fcaada34c6b645f54e20737`).
- **Lời khách nói**: `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Luồng agent & tool**:
  1. `order-agent` gọi `get_order` -> `ev_MOCK_5H6jk1VF_iSQAHG7ktsn4LBGvUf1nzn7` (`ORDER_FOUND`).
  2. `shipment-agent` gọi `get_shipment` -> `ev_MOCK_GVTfah-q14tHaNU6OKPIR7XptBf1w6Aa` (`SHIPMENT_FOUND`, `shipment_id = "shp_e7b02ba14ca27a5b"`, `carrier_id = "carrier_loggi"`).
  3. Phát hiện `order.order_delivered_customer_date != shipment.delivered_at`, `policy-agent` gọi `get_policy(topic="data_sources")` -> `ev_MOCK_plTMJrwkCFoQ_9PPzhx8BUkYMhQ1wnrH`, ghi `policy_decided` (`CARRIER_TRACKING_AUTHORITATIVE`) và đưa vào `data_conflicts` (`field = "delivered_at"`, `sources = ["order", "shipment"]`, `selected_source = "shipment"`).
  4. Theo ngày lịch trên nguồn chuẩn `shipment`, đơn giao trễ so với `estimated_delivery_date`. `order-agent` gọi `get_order_items` -> `ev_MOCK_8xavoVN-cDi27n1L8N5TkNm8jJGyWrAM` (`freight_value = 14.1`).
  5. `policy-agent` gọi `get_policy(topic="late_delivery")` -> `ev_MOCK_KrOdXTpEZiBDx8ABuwHFde9kktlXCkvF`, ghi `policy_decided` (`LATE_DELIVERY_FREIGHT_REFUND`).
  6. `handed_to_carrier_at <= shipping_limit_date` (seller bàn giao đúng hạn) -> `verifier` chốt `PASS`.
- **Kết luận**: `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, `recommended_refund_brl = 14.1`, `confidence = 0.9` (giảm nhẹ từ `0.95` vì có xung đột giữa hai nguồn dữ liệu).

### 3.3 Một case bạn làm sai hoặc không chắc

- **Case**: `L3A_MOCK_022` (order `e6b23db78d4473c921fb9315e04b5c0f`, lời khách: `"Order e6b23db78d4473c921fb9315e04b5c0f arrived 11 days late. I want compensation."`) — đồng thời ghi nhận lỗi thiết kế ở lần chạy `dev` đầu tiên (`workflow_sha = 5acb0924d091`) trên nhóm `unavailable_order_paid`.
- **Luồng agent & tool của `L3A_MOCK_022`**: `order-agent` gọi `get_order` (`ev_MOCK_oJ0xph2VnrFcXqJgigcyNB--lccd94k2`), `shipment-agent` gọi `get_shipment` (`ev_MOCK_LZccbommFpWYd-L-o6POCh-OlPRK1qCA`), `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_RXxiqAroS7_163ZFsxNpn3lpP2ryMi2d`) giải quyết xung đột `delivered_at` (chọn `shipment`), `order-agent` gọi `get_order_items` (`ev_MOCK_8haX50QUz0mcV__RZ04htvCDrBxmFwmG`) thấy đơn có **2 item từ 2 seller khác nhau** (`c1d1ebb4745cc43cb6f05e9c8a705c9a` và `cac4c8e7b1ca6252d8f20b2fc1a2e4af`), `policy-agent` gọi `get_policy(topic="late_delivery")` (`ev_MOCK_f8H0lTvmdIEBP1NWOMbh1t62oHnw0ocW`). Vì `handed_to_carrier_at > max(shipping_limit_date)`, hệ thống kết luận `late_delivery_seller`, hoàn `32.65 BRL`, `confidence = 0.9` và liệt kê cả 2 seller vào `responsible_parties`.
- **Vì sao còn điểm chưa chắc & cách sửa**:
  1. Trong `L3A_MOCK_022`, `get_shipment` chỉ lưu một mốc `handed_to_carrier_at` chung cho cả đơn chứ không tách riêng từng item/seller. Nếu thực tế chỉ 1 trong 2 seller bàn giao trễ, việc quy trách nhiệm cho cả 2 seller chỉ là xấp xỉ bảo thủ từ schema hiện có; nếu gateway bổ sung tracking theo từng `item_id`, cần so `handed_to_carrier_at` riêng của từng kiện hàng để quy trách nhiệm chính xác seller trễ.
  2. Ngoài ra, ở phiên bản nháp đầu (`5acb0924d091`), hàm `_handle_refund_or_canceled` gọi thừa `get_refunds` cho cả 9 đơn `unavailable` khiến tổng lời gọi là `361` thay vì `352` và làm dư `evidence_refs` không liên quan. Mình đã sửa lại điều kiện để chỉ gọi `get_refunds` khi `order_status == "canceled"`, giảm từ `361` xuống `352` requests (giảm 9 lời gọi thừa) ở bản `final` (`55a894c94a37`).

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các kịch bản như trừ tiền trùng, thu thừa, refund lỗi hay xung đột `delivered_at` được tổng hợp nhân tạo trên nền đơn Olist 2016–2018; tần suất xuất hiện (~9–10% mỗi loại) cân bằng theo bộ test chứ không phản ánh tỷ lệ lỗi vận hành thật của sàn. |
| Lời khiếu nại sinh từ mẫu câu | Cả 100 lời khiếu nại tiếng Anh đều rơi vào 18 mẫu câu cố định, nên bộ phân loại từ khoá đạt độ chính xác cao ở chế độ rules-only; khi gặp tin nhắn tự nhiên đa ngôn ngữ, viết tắt hoặc nêu nhiều yêu cầu lẫn lộn ngoài đời thật, rule từ khoá sẽ dễ định tuyến nhầm nếu không có LLM hỗ trợ. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Độ trễ mạng gần như bằng 0 (trừ backoff khi retry) và lỗi 503 phân bố độc lập đều; trong hệ thống phân tán thật, các service có thể lỗi dây chuyền hoặc quá tải đồng thời (correlated outage), khiến mức `retries` và `fallback_cases` thực tế cao hơn ước tính Bernoulli độc lập. |
| Chấm bằng scorer so với đáp án có sẵn | Kết luận đúng hay sai được đánh giá qua bộ ràng buộc tự động trên schema, `evidence_ref` và các trường cố định; điều này chưa đo được chất lượng giao tiếp, giải thích bằng ngôn ngữ tự nhiên hay mức độ hài lòng của khách hàng thật. |

## 5. Ghi nhận hỗ trợ

- **AI đã dùng**: sử dụng trợ lý AI (Antigravity) để hỗ trợ cài đặt môi trường, viết hoàn chỉnh hàm `solve_case()` trong `src/student_agent/workflow.py`, soạn cấu trúc `ARCHITECTURE.md` và bản nháp báo cáo. Mình đã đọc hiểu, kiểm tra lại từng nhánh logic, duyệt bảng dự đoán trước khi commit và nắm rõ toàn bộ luồng hoạt động cũng như cách xử lý lỗi của hệ thống.
- **Tài liệu đã đọc**: `README.md`, `CHECKPOINTS.md`, `RUBRIC.md`, `RULES.md`, `SUBMISSION.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, và các schema trong `contracts/`.
- **Trao đổi**: làm bài cá nhân, không sao chép code hay số đo từ người khác.

## 6. Bonus (nếu làm)

Không làm bài nâng cao (bonus).
