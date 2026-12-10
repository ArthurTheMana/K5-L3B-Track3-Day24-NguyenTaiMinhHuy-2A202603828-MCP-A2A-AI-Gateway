# Architecture Record · Day 24 · Track 3

## 1. System overview

Hệ thống xử lý khiếu nại thương mại điện tử theo evidence-first, sử dụng luật nghiệp vụ (rules-only). `solve_case` điều phối `_solve_case_candidate`, sau đó kiểm tra candidate trước khi trả output. Các specialist là vai trò logic trong cùng coroutine Python, không phải dịch vụ A2A độc lập. MCP là giao diện truy xuất dữ liệu; không đọc trực tiếp dữ liệu nội bộ của server để ra quyết định.

```mermaid
flowchart TD
    I[Input case JSON] --> C[Coordinator]
    C --> O[Order agent]
    O --> P[Payment agent]
    P --> R[Refund agent]
    R --> D{Business decision}
    D -->|Need delivery evidence| S[Shipment agent]
    D -->|Unavailable order with seller IDs| E[Seller agent]
    D -->|Decision available| V[Central verifier]
    S --> V
    E --> V
    O -->|Missing order| V
    O & P & R & S & E --> G[Resilient MCP Gateway]
    C --> Q[Policy agent]
    Q --> G
    G --> M[MCP Evidence Server]
    M --> G
    G -->|Evidence| C
    G -->|GatewayError| F[CLI safe fallback]
    V -->|Pass or safe downgrade| U[Output JSON]
    F --> U
    C & V & F --> T[Trace JSONL]
```

Sơ đồ mô tả các quan hệ logic; trình tự cụ thể do coordinator kiểm soát. Luồng lấy order trước, sau đó payments/items, chính sách thanh toán, refunds và chính sách refund/SLA. Các nhánh refund, canceled/unavailable và payment có thể trả candidate sớm. Nhánh còn lại lấy shipment và chính sách giao hàng; chỉ hỏi policy `data_sources` khi có xung đột ngày giao. Output dùng `day24-l3a-output-v2`. Các action chỉ là đề xuất, không thực thi giao dịch hoàn tiền.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
|---|---|---|---|
| Coordinator | Case ID, customer message, referenced order IDs | Điều phối nhánh nghiệp vụ, giữ registry theo case, tổng hợp candidate | `task_assigned`, candidate cho verifier |
| Order/item (`order-agent`) | Order ID đầu tiên được tham chiếu | Gọi `get_order`, kiểm tra tồn tại | `ORDER_FOUND` hoặc `ORDER_NOT_FOUND` |
| Payment (`payment-agent`) | Order ID | `get_payments`, `get_order_items`; thu thập payments/items, tính tổng price + freight và captured total | `PAYMENT_EVIDENCE_COLLECTED` |
| Refund (`refund-agent`) | Order ID | `get_refunds`, thu thập trạng thái refund | `REFUND_EVIDENCE_COLLECTED` |
| Shipment (`shipment-agent`) | Order ID | `get_shipment`, thu thập dữ liệu vận chuyển | `SHIPMENT_EVIDENCE_COLLECTED` |
| Seller (`seller-agent`) | Seller IDs từ items | `get_seller` đối với unavailable order nếu có seller ID | `SELLER_EVIDENCE_COLLECTED` hoặc `NO_SELLER_EVIDENCE` |
| Policy (`policy-agent`) | Topic | `get_policy` cho payments, refund, refund_sla, late_delivery, data_sources | Policy evidence và decision code giải quyết conflict |
| Verifier (`verifier-agent`) | Candidate, case, registry | Kiểm tra consistency, phạm vi entity, evidence và tiền | `verification_completed`: `PASS` hoặc mã lỗi; fallback khi không đạt |

Phân quyền tool ở đây là giới hạn theo đường gọi trong workflow, không phải ACL độc lập được gateway cưỡng chế. `get_customer` và `get_product` được discovery nhưng workflow hiện không gọi. Coordinator và verifier không gọi thêm tool trực tiếp ngoài các nhánh specialist được mô tả.

## 3. Giao tiếp giữa các agent

Message envelope logic gồm `case_id`, actor, target, `decision_code` và tham số tool theo nhiệm vụ. Kết quả MCP gồm `data` và `evidence_ref`; dữ liệu được giữ trong biến của coroutine, registry lưu theo ref. `assign()` phát `task_assigned`, `consumed()` phát `tool_result_consumed` với actor/tool/ref, `handoff()` phát `handoff` về coordinator. Không triển khai network envelope A2A riêng. Correlation theo `case_id` xuyên suốt input, gateway, trace và output.

Các handoff phản ánh việc hoàn thành thu thập evidence, không phải trao đổi hội thoại tự do. Coordinator dùng các nhánh tuần tự hữu hạn và return sớm; không có vòng lặp agent tự giao việc. Vòng lặp chỉ duyệt danh sách dữ liệu hữu hạn, retry giới hạn 3 attempts, timeout 60 giây mỗi attempt. Không trace prompt hoặc nội dung suy luận riêng.

## 4. Evidence lifecycle

1. MCP tool được discovery bằng `day24 mcp-tools`. Workflow gọi `gateway.call` với `case_id` và tham số đúng vai trò.
2. MCP gateway phía client xử lý hợp đồng response; lỗi contract dạng ValueError được resilience phân loại `invalid_response`. Workflow chỉ tiêu thụ response trả về, lấy `data` và `evidence_ref`.
3. `consumed()` lưu response vào registry cục bộ, thêm ref không trùng vào `evidence_refs` và emit `tool_result_consumed`.
4. Luật nghiệp vụ dùng evidence về order, payments, items, refunds, shipment và policy để tạo candidate. Ref của các nguồn đã thu thập được giữ trong output ở cấp case, chưa có mapping riêng từng claim sang từng ref.
5. Verifier đối chiếu refs với registry và entity IDs với dữ liệu của các ref được trích dẫn. Không tái sử dụng ref giữa cases. Idempotency key chứa case_id, tool, args; `forget_case` hỗ trợ xóa cache khi kết thúc case.
6. CLI xuất JSON và trace; `day24 validate`, `day24 package`, `day24 verify` kiểm tra hợp đồng và provenance ở mức bài nộp. Evidence simulation `ev_SIM_` không dùng làm evidence bài nộp.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
|---|---|---|---|
| MCP timeout / 5xx / 429 | Có, tối đa 3 attempts (2 retries), backoff 0.5s, 1s, jitter ±25%, max_delay 8s, timeout 60s | GatewayError transient, CLI tạo insufficient evidence | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found exception / invalid request | Không; negative cache | CLI fallback; trường hợp response order found=false được xử lý ngay trong workflow và giữ ref | `FALLBACK_TOOL_NOT_FOUND`, `FALLBACK_TOOL_INVALID_REQUEST` hoặc handoff `ORDER_NOT_FOUND` |
| Response sai contract | Không | Không dùng response lỗi; CLI fallback | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Provider failover và circuit breaker có trong gateway hỗ trợ | Rule fallback; workflow hiện rules-only, các LLM scenarios chỉ kiểm thử mô phỏng | Không ghi prompt; không có live LLM trace trong workflow hiện tại |
| Source conflict | Không retry chỉ vì khác giá trị | Hỏi policy `data_sources`; ưu tiên nguồn được chỉ định rõ. Không xác định được thì insufficient evidence, giữ refs và conflict | `RESOLVE_DELIVERY_SOURCE_CONFLICT`, handoff `PREFER_SHIPMENT` / `PREFER_ORDER` / `UNRESOLVED_SOURCE_POLICY` |
| Invalid specialist candidate | Không | Central verifier loại quyết định không hợp lệ, tạo insufficient evidence với refs hợp lệ còn lại | `verification_completed` với mã lỗi đầu tiên, ví dụ `REFUND_TOTAL_MISMATCH` |

Lỗi quan sát tại fault=0.2: `503 service unavailable, try again` được phân loại transient nhờ markers `503`, `unavailable`, `try again`. Ba cases 020, 089, 091 hết 3 attempts. CLI fallback confidence 0.2, refund 0 BRL, không trích ref chưa nhận, `ESCALATE_TO_MANUAL_REVIEW`. Các case còn lại tiếp tục. `failures` tăng khi GatewayError thoát khỏi retry, không phải mỗi lỗi 503.

Cache client dùng SHA-256 của JSON chuẩn hóa (32 ký tự hex đầu, tiền tố idem_). Cache successful results và gộp concurrent duplicates; negative cache cho not_found/invalid_request. Retry vẫn có thể tạo thêm server calls; idempotency client không bảo đảm exactly-once trên server. Workflow hiện dùng `call`, chưa dùng `try_call` để giữ partial evidence khi GatewayError xảy ra. Simulation và pytest kiểm thử cơ chế resilience.

## 6. Verification invariants

- `case_id` phải trùng input; `schema_version` lấy từ `OUTPUT_SCHEMA_VERSION`. Schema đầy đủ được kiểm tra qua `day24 validate` và bước verify bài nộp; central verifier không tự thực hiện toàn bộ JSON Schema.
- Confidence hữu hạn trong [0,1]; insufficient evidence không vượt 0.3 (fallback mặc định 0.2). Confidence 0.8 ở các nhánh quyết định là giá trị theo luật, chưa được calibration thống kê.
- Tổng refund và từng refund line phải hữu hạn, không âm; tổng bằng tổng các dòng khi làm tròn 2 chữ số thập phân bằng Decimal.
- `no_action` hoặc `insufficient_evidence` không được có refund khác 0; `action_required` phải có action.
- Mọi evidence_ref thuộc registry của case; quyết định khác insufficient evidence phải có ref. Entity IDs phải xuất hiện trong data của refs được cite; order IDs phải thuộc input. Refund entity phải thuộc order, payment reference hoặc refund ID được cite.
- Responsibility và action được chọn theo luật nghiệp vụ: duplicate capture ưu tiên trước overcharge, split đúng tổng không refund; failed refund theo SLA; canceled/unavailable đã capture và chưa có refund thì đề xuất hoàn toàn bộ captured amount; late delivery hoàn freight và phân trách nhiệm theo handoff timestamp so với max shipping_limit_date.
- Verifier không kiểm tra độc lập mọi cause/party/action semantic, không chứng minh mọi claim đúng và không thay thế scorer. Candidate lỗi được hạ cấp, không tự sửa tiền bằng phỏng đoán. GatewayError có thể được CLI xử lý ngoài central verifier.

## 7. Reproducibility

- Windows PowerShell, môi trường Python `.venv`, `PYTHONUTF8=1`; dữ liệu Olist mô phỏng local gồm 100 cases. Không yêu cầu GPU hoặc cloud notebook. `LLM_PROVIDER` để trống trong cấu hình sử dụng, không có live model inference trong workflow.
- Cài dependency theo `pyproject.toml` và hướng dẫn repo ; không tuyên bố lock phiên bản khi chưa kiểm tra lockfile. Dùng cùng môi trường đã chạy 65 pytest thành công.
- Các tool được await tuần tự trong từng case; không khai báo concurrency limit riêng ở workflow. Giới hạn concurrency cấp CLI và phiên bản dependency chính xác chưa được ghi trong evidence export này. Retry jitter dùng `random.Random()` nếu không truyền RNG; chưa cố định seed của lần chạy fault injection, nên số retries có thể thay đổi khi chạy lại.
- Ba thí nghiệm dùng cùng workflow SHA `0d0a195bae19`, với fault rates 0, 0.05, 0.2. Dự đoán commit `3f6f7a1` trước thí nghiệm; results commit `6ee57db`. Baseline: 706 requests, 706 calls, 0 fallback. Fault 5%: 742 calls, 36 retries, 0 fallback. Fault 20%: 829 calls, 135 retries, 3 fallback. Giữ `results/runs.csv` do CLI sinh.

```powershell
python -m pytest -q
day24 simulate
# Terminal 1 (khởi động lại server không có fault injection)
day24 mock-server
# Terminal 2
day24 mcp-tools
day24 run --note "final"
day24 validate
day24 package
day24 verify --mssv 2A202603828
```

Không ghi API key vào tài liệu hoặc commit dữ liệu đầu vào, output/trace thô, mock-data hay môi trường ảo. Final ZIP được tạo bằng CLI; kết quả final/verify cần được xác nhận sau khi chạy các lệnh trên. Tài liệu tham chiếu: [README](README.md), [resilience guide](docs/resilience.md), [RULES](RULES.md), [SUBMISSION](SUBMISSION.md).
