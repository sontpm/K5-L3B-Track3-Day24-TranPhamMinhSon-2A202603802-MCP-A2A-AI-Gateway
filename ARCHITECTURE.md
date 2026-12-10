# Architecture Record · Day 24 · Track 3

Tài liệu mô tả thiết kế hệ multi-agent điều tra khiếu nại thương mại điện tử trong `src/student_agent/workflow.py` và cách tích hợp với hạ tầng MCP Evidence Gateway (`src/student_agent/resilience.py`, `fallback.py`, `trace.py`, `cli.py`).

## 1. System overview

Hệ thống vận hành ở chế độ rules-only (`LLM_PROVIDER=` bỏ trống, không gọi LLM bên ngoài), nhận đầu vào từ `inputs/<case_id>.json` qua `day24 run`, chạy hàm `solve_case(case, gateway, trace)` để điều tra theo bằng chứng từ MCP server (`day24 mock-server`), kiểm chứng chéo tại Verifier, rồi ghi kết quả ra `outputs/<case_id>.json`, `traces/trace.jsonl` và số đo tổng hợp ra `results/runs.csv`.

```text
inputs/<case_id>.json
   │  (CLI emits case_received)
   ▼
Coordinator (solve_case: phân loại sơ bộ lời khiếu nại, giao việc, tổng hợp draft)
   ├── task_assigned ──▶ Order/Item Agent (get_order, get_order_items, get_seller*)
   ├── task_assigned ──▶ Refund Agent     (get_refunds)
   ├── task_assigned ──▶ Payment Agent    (get_payments)
   ├── task_assigned ──▶ Shipment Agent   (get_shipment)
   └── task_assigned ──▶ Policy Agent     (get_policy)
                             │
                             ▼ (tất cả tool đi qua ResilientGateway: idempotency + retry)
                    MCP Evidence Gateway (day24 mock-server -> evidence + evidence_ref)
                             │
                             ▼ (handoff + evidence_refs -> draft output)
Coordinator ──────────▶ Verifier (kiểm tra invariants, không gọi tool)
                             │
                             ▼ (verification_completed: PASS hoặc DOWNGRADED_VERIFICATION_FAILED)
outputs/<case_id>.json + traces/trace.jsonl + results/runs.csv
   │  (CLI emits case_finalized)
```

## 2. Agent ownership

Mỗi actor có phạm vi trách nhiệm và quyền gọi MCP tool tách biệt hoàn toàn:

| Actor | Input | Trách nhiệm | Output/handoff | Quyền gọi MCP tool |
| --- | --- | --- | --- | --- |
| `coordinator` | `case` (`case_id`, `customer_id`, `referenced_order_ids`, `customer_message`) | Phân loại sơ bộ nhóm khiếu nại bằng từ khoá (`_classify_claim_hint`), điều phối thứ tự specialist qua `task_assigned`, tổng hợp thực thể/nguyên nhân/tài chính thành draft gửi Verifier | `task_assigned` tới từng specialist; draft output gửi Verifier | Không gọi tool |
| `order-agent` | `order_id` (từ `referenced_order_ids[0]`) | Kiểm tra đơn tồn tại (`found=false` là bằng chứng vắng mặt), lấy `order_status`, lấy danh sách item (`price`, `freight_value`, `shipping_limit_date`, `seller_id`), tra `seller` khi đơn `unavailable` có item | `ORDER_FOUND` / `ORDER_NOT_FOUND` / `NO_ORDER_ID` / `ITEMS_CHECKED` / `ITEMS_LOADED` | `get_order`, `get_order_items`, `get_seller` (chỉ khi đơn `unavailable` có `seller_id`) |
| `payment-agent` | `order_id` | Lấy các giao dịch thanh toán đã `captured`, phát hiện trừ trùng (`authorization_id` + `payment_value` giống nhau), thu thừa (`captured_total > items_total`), hay trả nhiều phần hợp lệ | `PAYMENTS_CHECKED` + danh sách `payment_references` và kết quả tính toán | `get_payments` |
| `shipment-agent` | `order_id` | Lấy dữ liệu vận chuyển (`delivered_at`, `estimated_delivery_date`, `handed_to_carrier_at`, `carrier_id`, `status`), phát hiện lệch ngày với `order` | `SHIPMENT_FOUND` / `SHIPMENT_NOT_FOUND` + `shipment_id` và mốc thời gian | `get_shipment` |
| `refund-agent` | `order_id` (khi `order_status == "canceled"`) | Kiểm tra trạng thái hoàn tiền (`failed`, `pending`, hoặc chưa có yêu cầu hoàn tiền) | `REFUND_FAILED_FOUND` / `REFUND_PENDING_FOUND` / `NO_ACTIVE_REFUND` | `get_refunds` |
| `policy-agent` | `topic` (`refund`, `late_delivery`, `refund_sla`, `payments`, `data_sources`) | Truy vấn luật nghiệp vụ chuẩn và quy tắc chọn nguồn khi có xung đột; không tự suy diễn mức bồi thường hoặc bên chịu trách nhiệm | `policy_decided` + `POLICY_APPLIED` / `CONFLICT_RESOLVED` | `get_policy` |
| `verifier` | Draft output + `received_refs` của case | Kiểm tra chéo toàn bộ invariant (provenance, tổng tiền, trạng thái/hành động, thực thể seller, khoảng `confidence`); hạ cấp về `insufficient_evidence` nếu vi phạm | `verification_completed` (`PASS` hoặc `DOWNGRADED_VERIFICATION_FAILED`) | Không gọi tool |

Hai tool `get_customer` và `get_product` không được cấp cho agent nào trong luồng điều tra để tránh gọi dư miền không cần thiết, đảm bảo evidence precision và hiệu suất gọi MCP.

## 3. Giao tiếp giữa các agent

- **Envelope và trạng thái dùng chung**: Các agent giao tiếp trong phạm vi một `_InvestigationContext` gắn với `case_id` duy nhất. Mọi lời gọi tool đều truyền bắt buộc `case_id=ctx.cid` nên không thể dùng nhầm entity ngoài phạm vi case.
- **Chuỗi sự kiện quan sát được (Trace)**: Mọi bước giao việc, tiêu thụ bằng chứng và bàn giao được ghi vào `traces/trace.jsonl` theo thứ tự:
  1. `coordinator` ghi `task_assigned` (`target`, `decision_code`).
  2. Specialist gọi `ctx.call_tool(...)`, tự động ghi `tool_result_consumed` (`actor`, `tool_name`, `evidence_refs=[ref]`).
  3. Specialist hoàn tất ghi `handoff` (`actor`, `target="coordinator"`, `decision_code`).
  4. `policy-agent` ghi `policy_decided` (`decision_code`, `evidence_refs=[policy_ref]`) khi áp luật.
  5. `verifier` ghi `verification_completed` (`decision_code`, `evidence_refs`).
- **Điều kiện dừng và tránh vòng lặp**: Đồ thị điều phối là DAG có hướng và không chu trình (tối đa 1 lượt mỗi specialist cho mỗi case: `order` -> `refund`/`payment`/`shipment` -> `policy` -> `verifier`), nên không có vòng lặp vô hạn.
- **Timeout và bảo mật trace**: Mỗi lời gọi MCP chịu giới hạn `call_timeout = 60.0s` ở `ResilientGateway`. Không ghi `customer_message`, prompt, hay dữ liệu cá nhân vào trace.

## 4. Evidence lifecycle

1. **Xác thực phản hồi MCP**: `EvidenceGateway.call` xác thực mọi response qua `Contracts.validate_evidence` theo schema `mcp-evidence-response-v1.schema.json`.
2. **Ghi nhận và liên kết**: Ngay khi nhận evidence hợp lệ, `_InvestigationContext.consumed` lưu `evidence_ref` vào tập `received_refs` của case và emit `tool_result_consumed`; `_InvestigationContext.cite` đưa `evidence_ref` vào danh sách trích dẫn `cited_refs` (giữ thứ tự, loại trùng).
3. **Bằng chứng của sự vắng mặt**: Khi `get_order` hoặc `get_shipment` trả `data.found == false`, `evidence_ref` vẫn là bằng chứng hợp lệ của sự vắng mặt, được ghi `tool_result_consumed` và trích dẫn cho kết luận `insufficient_evidence`.
4. **Cô lập giữa các case**: `idempotency_key(case_id, tool, args)` chứa `case_id`, và `cli.py` gọi `gateway.forget_case(case_id)` trong khối `finally` sau mỗi case để xoá cache, đảm bảo evidence không bao giờ bị tái sử dụng chéo case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff (`base_delay=0.5s`, `max_delay=8.0s`) + jitter 0.25, `call_timeout=60s` (`resilience.py`) | Hết retry thì `gateway.call(...)` raise `GatewayError(transient)`, CLI ghi fallback `insufficient_evidence` (`confidence=0.2`, 0 BRL, không dừng 99 case còn lại) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key (hoặc server trả `data.found=false` như evidence bình thường) | `order-agent` / `shipment-agent` trả kết luận `insufficient_evidence` (`needs_investigation`, `confidence=0.3`, 0 BRL) và trích dẫn chính ref `found=false` | `handoff` (`ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND`), `verification_completed` (`PASS`) |
| Response sai evidence contract | Không (`ErrorKind.INVALID_RESPONSE`) | Fallback, không sử dụng payload hỏng | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc (hiện hệ thống chạy 100% rules-only, `LLM_PROVIDER=` trống) | Không áp dụng khi tắt LLM |
| Source conflict | Không (dữ liệu hợp lệ nhưng lệch giữa hai nguồn, vd `order.order_delivered_customer_date != shipment.delivered_at`) | `policy-agent` gọi `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn chuẩn, ghi chi tiết vào `data_conflicts` và giảm nhẹ `confidence` từ `0.95` xuống `0.90` | `policy_decided` (`CARRIER_TRACKING_AUTHORITATIVE`), `handoff` (`CONFLICT_RESOLVED`) |
| Invalid specialist result | Không | `verifier` (`_verify_output`) từ chối draft vi phạm invariant, hạ cấp toàn bộ kết luận về `insufficient_evidence` / `needs_investigation`, `confidence=0.2`, `0.0 BRL`, `ESCALATE_TO_MANUAL_REVIEW` | `verification_completed`, `DOWNGRADED_VERIFICATION_FAILED` |

Kiểm thử offline: `day24 simulate` và `pytest -q` (xem `docs/resilience.md`). Các marker lỗi trong `resilience.py` (`"503"`, `"unavailable"`, `"try again"`, `"not found"`) khớp với thông báo lỗi thực tế của `day24 mock-server`.

## 6. Verification invariants

Trước khi trả output cho CLI, `_verify_output` kiểm tra 7 invariant sau:

1. **Evidence ownership**: `evidence_refs` không rỗng (khi đã gọi tool) và mọi `evidence_ref` phải nằm trong `received_refs` thực nhận từ gateway của chính case đó; mọi ref đều đã được emit ở `tool_result_consumed`.
2. **Money math**: `round(sum(line["amount_brl"] for line in refund_lines), 2) == round(recommended_refund_brl, 2)`.
3. **No-action consistency**: Nếu `case_status == "no_action"` thì `recommended_refund_brl == 0.0` và `refund_lines == []`.
4. **Action-required consistency**: Nếu `case_status == "action_required"` thì `len(resolution_actions) >= 1` và không có action trùng lặp.
5. **Insufficient-evidence consistency**: Nếu `primary_issue == "insufficient_evidence"` thì `case_status == "needs_investigation"`, `recommended_refund_brl == 0.0`, `refund_lines == []`, và `confidence <= 0.4`.
6. **Entity scope & seller responsibility**: Mọi phần tử trong `responsible_parties` có `party_type == "seller"` phải có `party_id` thuộc `affected_entities["seller_ids"]`; mọi entity ID đều lấy trực tiếp từ MCP response của case.
7. **Confidence bounds & schema**: `0.0 <= confidence <= 1.0`; sau khi `solve_case` trả về, CLI kiểm tra lại toàn bộ bằng `Contracts.validate_output` theo `contracts/schemas/l3a-output-v2.schema.json`.

## 7. Reproducibility

- **Môi trường & phụ thuộc**: Python 3.13.5 trong `.venv`, cài đặt cố định từ `pyproject.toml` (`httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `mcp>=2,<3`, `python-dotenv>=1.1,<2`, dev: `pytest>=8.4,<9`, `ruff>=0.12,<1`). Chạy hoàn toàn trên CPU, không dùng GPU.
- **Cấu hình chạy**: Rules-only (`LLM_PROVIDER=` bỏ trống trong `.env`), logic hoàn toàn xác định (deterministic), không phụ thuộc random seed phía agent; độ bất định trong thí nghiệm độ bền chỉ đến từ `--fault-rate` của `day24 mock-server`.
- **Concurrency & Retry**: `day24 run` xử lý tuần tự 100 case trong 1 tiến trình async; `RetryPolicy` mặc định (`max_attempts=3`, `base_delay=0.5`, `max_delay=8.0`, `jitter=0.25`, `call_timeout=60.0`).
- **Lệnh tái lập**:
  1. `powershell -ExecutionPolicy Bypass -File scripts\download_data.ps1`
  2. Terminal 1: `day24 mock-server` (hoặc `--fault-rate F` khi làm thí nghiệm)
  3. Terminal 2: `day24 run --note "final"`, `day24 validate`, `day24 simulate`, `day24 package`, `day24 verify --mssv 2A202603802`
  4. Kiểm tra chất lượng: `pytest -q` và `ruff check .` (không ghi khoá API hay `.env` vào repo).
