# Báo cáo Day 24 · Track 3 · Nguyễn Tài Minh Huy · 2A202603828

Fork: https://github.com/ArthurTheMana/K5-L3B-Track3-Day24-NguyenTaiMinhHuy-2A202603828-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: 3f6f7a10b9d36d64e5dd7b7f4a4274e255a81c83

### Cơ sở dự đoán

Trong lần chạy development gần nhất, hệ thống xử lý 100 cases với 706 MCP requests, 706 server calls, không có retry, không có gateway failure và không có CLI fallback.

Gateway sử dụng tối đa 3 attempts, tức là tối đa 2 retries cho mỗi request. Thời gian chờ ban đầu là 0.5 giây, sử dụng exponential backoff với jitter ±25%.

Giả sử lỗi 503 xảy ra độc lập với xác suất p, số retries kỳ vọng trên mỗi logical request là p + p². Xác suất thất bại sau cả ba attempts là p³.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---:|---:|---|
| `fault=0` | 0 | 0 | Không có lỗi được tiêm vào MCP Server. |
| `fault=0.05` | Khoảng 37 | 0–1 | Phần lớn lỗi 503 có thể được xử lý bằng tối đa hai lần retry. |
| `fault=0.2` | Khoảng 169 | Khoảng 4–6 | Số lỗi liên tiếp tăng lên. Một số requests có thể thất bại sau cả ba attempts và dẫn đến fallback. |

Tôi dự đoán server calls sẽ tăng khi fault rate tăng. Tuy nhiên, số logical requests thực tế có thể giảm vì một số cases kết thúc sớm khi thiếu evidence bắt buộc.

Các con số trên là dự đoán lý thuyết dựa trên development baseline, không phải kết quả thí nghiệm. Tôi chưa thực hiện các lần chạy chính thức với `fault=0`, `fault=0.05` hoặc `fault=0.2`.

### Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Fault 0: đúng dự đoán, 0 retries và 0 fallback.
- Fault 5%: thực tế 36 retries so với dự đoán khoảng 37, chênh 1; 0 fallback nằm trong khoảng dự đoán 0–1.
- Fault 20%: thực tế 135 retries thay vì khoảng 169, ít hơn 34 (20.12% so với dự đoán làm tròn). Fallback thực tế 3, thấp hơn khoảng dự đoán 4–6. Số logical requests giảm từ 706 xuống 694 do các case kết thúc sớm khi GatewayError xảy ra. Với 694 requests, mô hình lý thuyết cho 166.56 retries; giảm requests chỉ giải thích một phần sai lệch. Fault injection ngẫu nhiên và giả định số request cố định không phản ánh hoàn toàn workflow có early exit.

Tôi giữ nguyên dự đoán đã commit, không điều chỉnh theo kết quả sau thí nghiệm.

## 1. Thí nghiệm độ bền

Số liệu lấy trực tiếp từ `results/runs.csv`, không sửa số liệu gốc. Cả ba điều kiện dùng cùng workflow SHA.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---:|---:|---:|---:|---:|
| `fault=0` | `0d0a195bae19` | 706 | 706 | 0 | 0 | 0 |
| `fault=0.05` | `0d0a195bae19` | 706 | 742 | 36 | 0 | 0 |
| `fault=0.2` | `0d0a195bae19` | 694 | 829 | 135 | 3 | 3 |

Cả ba lần chạy xử lý 100 cases và validate thành công; trace events lần lượt là 2172, 2172, 2133. Cache hits bằng 0 trong cả ba lần. Retry che được toàn bộ lỗi quan sát trong lần chạy fault 5%, nhưng không che được hết ở 20% (3 GatewayError transient). Đây là kết quả một lần chạy mỗi điều kiện, không bảo đảm mức chịu lỗi tuyệt đối.

Ở 5%, server calls vượt requests 36, overhead 36/706 = 5.10%. Ở 20%, vượt 135, overhead 135/694 = 19.45%. So với baseline, E3 tăng 123 server calls nhưng giảm 12 logical requests. Retry tạo thêm lần gọi server; không có cache hits hay inflight joins trong các lần chạy này. `failures` đếm lỗi GatewayError cuối cùng sau xử lý retry, không đếm mọi 503.

| Case fallback ở 20% | Tool | Hậu quả |
|---|---|---|
| L3A_MOCK_020 | `get_shipment` | Thiếu dữ liệu vận chuyển để kết luận giao hàng |
| L3A_MOCK_089 | `get_order` | Thiếu thông tin đơn hàng để tiếp tục các nhánh nghiệp vụ |
| L3A_MOCK_091 | `get_policy` | Thiếu chính sách cần thiết để quyết định nghiệp vụ |

Cả ba gặp `503 service unavailable, try again` sau 3 attempts, có trace `FALLBACK_TOOL_TRANSIENT`, output `insufficient_evidence`, `needs_investigation`, confidence 0.2, refund 0 BRL, refs rỗng và action `ESCALATE_TO_MANUAL_REVIEW`. CLI không giữ partial evidence trong các fallback này; đó là giới hạn của cách dùng `gateway.call`. 97/100 cases không bị CLI fallback ở E3, không đồng nghĩa với accuracy 97%. Các quyết định thiếu evidence có thể làm giảm điểm nghiệp vụ, nhưng hệ thống vẫn tạo 100 output hợp lệ.

## 2. Naive so với resilient (`day24 simulate`)

| Scenario | Naive | Calls | Resilient | Calls | Retry | Dedup | LLM |
|---|---|---:|---|---:|---:|---:|---|
| happy_path | OK | 4 | OK | 4 | 0 | 0 | - |
| transient_timeout | CRASH | 2 | OK | 3 | 1 | 0 | - |
| server_503_twice | CRASH | 1 | OK | 4 | 2 | 0 | - |
| hung_call | OK | 2 | OK | 3 | 1 | 0 | - |
| full_outage | CRASH | 2 | FALLBACK | 4 | 2 | 0 | - |
| not_found | CRASH | 1 | FALLBACK | 1 | 0 | 0 | - |
| bad_response | CRASH | 2 | FALLBACK | 2 | 0 | 0 | - |
| duplicate_calls | OK | 5 | OK | 2 | 0 | 3 | - |
| llm_primary_down | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| llm_bad_json | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| llm_all_down | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback |

Naive crash 8/11 scenarios, resilient crash 0/11; resilient có 7 OK và 4 FALLBACK. Trong `server_503_twice`, naive crash sau 1 call còn resilient OK với 4 calls và 2 retries. `_call_with_retry` phân loại transient, áp dụng exponential backoff và giới hạn attempts. Trong `duplicate_calls`, server calls giảm 5 xuống 2 (60%); cache và in-flight sharing dùng idempotency key theo case/tool/args. `not_found` không retry, tránh lãng phí. LLM primary down hoặc JSON hỏng chuyển sang secondary; all down dùng rule fallback. Đây là FakeLLMProvider trong simulation, không phải kết quả live LLM.

## 3. Phân tích 3 case

Các refs dưới đây thuộc snapshot E1 (`fault=0`, 10:38:20Z ngày 10/12/2026), không phải refs của lần final chạy sau. Trace xác nhận agent, tool và ref. Không sử dụng ref từ E3 hoặc simulation để mô tả E1.

### 3.1 Một case `insufficient_evidence` — L3A_MOCK_007

Khách nói đã thanh toán đơn `17730abfa8d9d28e57620c6e99043790` nhưng không nhận được thông tin tiếp theo. Coordinator giao `LOOKUP_ORDER` cho order-agent; `get_order` trả evidence, handoff `ORDER_NOT_FOUND`. Workflow dừng sớm, không gọi payment/refund/shipment để suy đoán từ đơn không tìm thấy. Verifier trả `PASS` cho candidate an toàn.

Kết luận: `insufficient_evidence`, `needs_investigation`, cause `ORDER_NOT_FOUND`, confidence 0.2, không xác định bên chịu trách nhiệm, refund 0 BRL và `ESCALATE_TO_MANUAL_REVIEW`. Đây là thiếu dữ liệu nghiệp vụ chứ không phải CLI fallback do 503.

### 3.2 Một case có `data_conflicts` — L3A_MOCK_021

Khách nói đơn `be8e82214fcaada34c6b645f54e20737` đến trễ 22 ngày và yêu cầu bồi thường. Con số 22 là lời khách khai, không phải số ngày đã được tôi xác nhận độc lập. Coordinator thu thập order, payment, items, refunds, shipment và các policies. Khi timestamps `delivered_at` giữa order và shipment khác nhau, policy-agent được giao `RESOLVE_DELIVERY_SOURCE_CONFLICT`, hỏi topic `data_sources` và handoff `PREFER_SHIPMENT`. Policy quan sát trong log nói carrier tracking là nguồn ưu tiên so với order record. Workflow dùng ngày giao từ shipment, so ngày giao với ngày dự kiến; trách nhiệm phân theo thời điểm giao hàng cho carrier và shipping limit của items.

Output E1: `late_delivery_logistics`, `action_required`, confidence 0.8; cause `LOGISTICS_DELIVERY_DELAY`, responsible party `carrier_loggi`, refund freight 14.1 BRL, action `REFUND_FREIGHT_VALUE`. Conflict lưu field `delivered_at`, sources order/shipment, selected_source shipment và resolution_code `PREFER_SHIPMENT`. Verifier PASS; chưa có scorer để xác nhận business accuracy. Không có giá trị timestamp nguồn đầy đủ trong export nên không khẳng định chính xác số ngày trễ hoặc thời điểm bàn giao.

### 3.3 Một case tôi chưa chắc — L3A_MOCK_033

Khách nói đơn `cdd1432a23108f3aff0acc23792b8285` đến trễ hơn một tuần và muốn hoàn phí vận chuyển. Hệ thống thu thập order, payment/items, refunds, shipment và policies; không có conflict trong output. Nhánh shipment kết luận `unsupported_claim`, cause `DELIVERY_NOT_LATE`, `no_action`, confidence 0.8, refund 0 BRL, action `EXPLAIN_ON_TIME_DELIVERY`. Trace verifier PASS.

Tôi chưa chắc kết luận nghiệp vụ đúng tuyệt đối vì chưa có ground truth/scorer và không có timestamp gốc trong export. Rule dựa vào từ khóa và ngày lịch, không hiểu đầy đủ ngữ cảnh khách hàng. Confidence 0.8 là giá trị quy định trong code, không phải xác suất đúng được hiệu chỉnh. Nếu áp dụng thực tế, tôi sẽ bổ sung kiểm thử ranh giới ngày/múi giờ, phân biệt khiếu nại giao trễ với chưa nhận hàng, kiểm tra bằng chứng giao nhận bổ sung qua MCP nếu có và giảm confidence/chuyển manual review khi dữ liệu mâu thuẫn hoặc thiếu. Không tuyên bố case này sai khi chưa có đáp án.

### 3.4 Evidence mapping của ba case

**L3A_MOCK_007** — refs từ `tool_result_consumed` trong E1:

| Actor | Tool | Evidence ref |
|---|---|---|
| `order-agent` | `get_order` | `ev_MOCK_DdBYL2PV9AqwKxhZbaOFHW6jhvjsV0mP` |

**L3A_MOCK_021** — refs từ `tool_result_consumed` trong E1:

| Actor | Tool | Evidence ref |
|---|---|---|
| `order-agent` | `get_order` | `ev_MOCK_VyVy8NM0lkmls08RQw3ncZoW-1ociK6_` |
| `payment-agent` | `get_payments` | `ev_MOCK_vRTorRqF9rEdZN871ThMF5H3wxuvxh8N` |
| `payment-agent` | `get_order_items` | `ev_MOCK_qR0g6i09W9CtBo_ZvkkwjEUVmcvRStJz` |
| `policy-agent` | `get_policy` | `ev_MOCK_hajwtzy37P8SPUPtFw0tUUd1fbjXcHwf` |
| `refund-agent` | `get_refunds` | `ev_MOCK_28s5ZtR2_2CXNjKzRTVmld5RJi2UDOq-` |
| `policy-agent` | `get_policy` | `ev_MOCK_yMdhBH5RL-6dzNH0wHHG2lAZu0HRfPP1` |
| `policy-agent` | `get_policy` | `ev_MOCK_fnGRADlJ2S_zTor63n2LpsOrYFJNEJ4M` |
| `shipment-agent` | `get_shipment` | `ev_MOCK_8Pljf7c6_C9wlESE3P5TUWyB6KVaJXKH` |
| `policy-agent` | `get_policy` | `ev_MOCK_ENKAE0QhD25J9Ts_CRsQxBwdxF7XCT3i` |
| `policy-agent` | `get_policy` | `ev_MOCK_mTFdZVAQ-fZn57D8XN544zTdiX1KHjzW` |

**L3A_MOCK_033** — refs từ `tool_result_consumed` trong E1:

| Actor | Tool | Evidence ref |
|---|---|---|
| `order-agent` | `get_order` | `ev_MOCK_JCI8VFwTMFFTtzIMZWHJZxeO01gOEZh_` |
| `payment-agent` | `get_payments` | `ev_MOCK__UPdH745PfPUkix7sqG5A--UJ8Gpb_r4` |
| `payment-agent` | `get_order_items` | `ev_MOCK_MO52ntga1D2Ahccg45FOmRFsf8PogKwh` |
| `policy-agent` | `get_policy` | `ev_MOCK_TOioy8m9w1FErHRNN0ekg1JpWfjgqBp3` |
| `refund-agent` | `get_refunds` | `ev_MOCK_6gwRi6_zudLY8UTkuxP9mMUTPyToV5CK` |
| `policy-agent` | `get_policy` | `ev_MOCK_-fLB7-0rkMbg-UkSA4ybe-JOiJp3QAHJ` |
| `policy-agent` | `get_policy` | `ev_MOCK_OvMluqgqsuuZ-CUgX0PyZRHMlFurbwJc` |
| `shipment-agent` | `get_shipment` | `ev_MOCK__gur3ELGelpVNIpj5LEO1qDMWRzFPw5b` |
| `policy-agent` | `get_policy` | `ev_MOCK_08KXHO1IStNiW2ih_0LUr0NpfCFPlREj` |

## 4. Giới hạn

Bài là **mô phỏng**.

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Phân bố 100 cases (11 nhóm, 9 insufficient evidence) không đại diện cho tỷ lệ khiếu nại thật. Coverage 91% không phải accuracy. |
| Lời khiếu nại sinh từ mẫu câu | Keyword routing có thể hoạt động tốt trên mẫu câu nhưng bỏ sót diễn đạt đa ngôn ngữ, phủ định hoặc nhiều ý định; cần kiểm thử câu tự nhiên. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Ba lần chạy không đo được SLA production, tải đồng thời, lỗi tương quan hay tail latency; retry overhead đo bằng số calls, không phải thời gian đáp ứng. |
| Chấm bằng scorer so với đáp án có sẵn | Schema PASS và verifier PASS không chứng minh quyết định nghiệp vụ đúng. Chưa có điểm scorer chính thức/held-out; không suy diễn điểm từ test pass. |

Ngoài ra, workflow lấy order ID đầu tiên, confidence cố định, source policy parser dựa vào mẫu chữ, chưa có mapping từng claim tới từng ref, và chưa kiểm tra đầy đủ semantics của responsible party. Cache trong bộ nhớ không tồn tại qua lần chạy. LLM failover chỉ được chứng minh trong simulation; workflow thực tế không gọi LLM. Các action hoàn tiền là đề xuất, không thực hiện giao dịch.

## 5. Ghi nhận hỗ trợ

Tôi sử dụng ChatGPT để hỗ trợ phân tích yêu cầu, xây dựng và review workflow, thiết kế verifier, đề xuất kiểm thử, xử lý lỗi môi trường/Windows, tính dự đoán retry, hướng dẫn chạy thí nghiệm và soạn thảo hai tài liệu dựa trên log/source code. Các số liệu thực nghiệm và refs trong báo cáo lấy từ lần chạy local và trace đã xuất, không phải dữ liệu AI tự sinh. Tôi cần đọc lại và xác nhận nội dung trước khi nộp.

Tài liệu tham chiếu: README.md, RULES.md, RUBRIC.md, SUBMISSION.md, docs/resilience.md và report/individual/TEMPLATE.md của repo. Không có thông tin về hỗ trợ trực tiếp từ người khác trong evidence đã cung cấp; nếu có trao đổi thêm, cần bổ sung trung thực trước khi nộp.

## 6. Bonus (nếu làm)

Chưa thực hiện MCP Apps hoặc AG-UI trong phạm vi kết quả hiện tại; không yêu cầu điểm bonus.
