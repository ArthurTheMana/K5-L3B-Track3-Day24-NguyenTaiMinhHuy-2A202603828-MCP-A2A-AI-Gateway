# Báo cáo Day 24 · Track 3 · Nguyễn Tài Minh Huy · 2A202603828

Fork: https://github.com/ArthurTheMana/K5-L3B-Track3-Day24-NguyenTaiMinhHuy-2A202603828-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: Sẽ bổ sung mã commit sau khi lưu bản dự đoán đầu tiên.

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

Sẽ đối chiếu với số liệu thực tế từ `results/runs.csv` sau khi hoàn thành ba thí nghiệm.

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

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
