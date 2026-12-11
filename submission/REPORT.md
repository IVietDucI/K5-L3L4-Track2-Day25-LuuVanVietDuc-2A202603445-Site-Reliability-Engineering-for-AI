# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Lưu Văn Việt Đức · MSSV: 2A202603445 · Máy đo (CPU, số lõi, OS, Python): 11th Gen Intel(R) Core(TM) i7-11800H @ 2.30GHz (8 cores / 16 logical), NVIDIA GeForce GTX 1650 Max-Q, Windows, Python 3.12.10

Mọi số liệu dẫn kèm đường dẫn tệp trong `results/`.

## Phần A: SLI, SLO và baseline

**A1.** SLI đã chọn và lý do tách TTFT/TPOT: Chọn 3 SLI cốt lõi cho `cskh-agent-gateway` (`submission/slo.json`, `results/baseline.json`): **Availability** (`success_rate = 1.0`, `good_rate = 1.0`, ngưỡng SLO `0.99` trong cửa sổ 30 ngày), **TTFT** (`p50 = 140.0 ms`, `p95 = 187.0 ms`, `p99 = 266.0 ms` trên `results/baseline.json`, ngưỡng SLO `ttft_p95_ms <= 800`), và **TPOT** (`p50 = 8.55 ms`, `p95 = 8.58 ms` trên `results/baseline.json`). Cần tách TTFT khỏi TPOT vì streaming LLM có hai giai đoạn vật lý khác nhau: **TTFT** phản ánh thời gian chờ xếp hàng, tiền xử lý prompt và độ trễ do retry/rate-limit trước khi có token đầu tiên; **TPOT** phản ánh tốc độ sinh token liên tục theo năng lực decode trên slot của model—một request có thể có TTFT thấp nhưng TPOT chậm do tranh chấp compute khi sinh nhiều token, hoặc ngược lại có TPOT đều nhưng TTFT cao vì kẹt hàng đợi.

**A2.** p95 TTFT tự tính và so với `results/baseline.json`: Tính trực tiếp từ `results/baseline.requests.jsonl` trên `n = 137` bản ghi có `status == 200` theo công thức 0-indexed nearest-rank của `vlab/gateway.py` (`sorted(ttft)[min(len(ttft) - 1, int(0.95 * len(ttft)))]`) cho kết quả **`187.0 ms`**, khớp hoàn toàn với `ttft_ms.p95 = 187.0` trong `results/baseline.json` (và trùng với phân vị thứ 95 theo `statistics.quantiles(ttft, n=100)[94] = 187.00` trên tập mẫu này; trên mẫu khác, công thức nearest-rank cắt bậc rời rạc không nội suy giữa hai phần tử). File `results/baseline.spans.jsonl` cũng ghi nhận đầy đủ các thuộc tính GenAI semconv (`gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `http.response.status_code`, `app.tenant`, `app.attempts`).

**A3.** Error budget 30 ngày (phút, số request lỗi ở 300 req/phút): Với `availability = 0.99` (`submission/slo.json`), tỷ lệ lỗi cho phép trong 30 ngày là `1 - 0.99 = 0.01` (`1%`). Tổng thời gian 30 ngày là `30 * 24 * 60 = 43,200` phút, nên error budget theo thời gian là **`432` phút** (`0.01 * 43,200`). Ở lưu lượng ổn định `300 req/phút` (`300 * 43,200 = 12,960,000` request trong 30 ngày), số request lỗi tối đa cho phép là **`129,600` request** (`0.01 * 12,960,000`, tương đương trung bình `3` request lỗi/phút).

## Phần B: Resilience dưới chaos

**B1.** Bảng trước/sau theo từng hook:

| Thay đổi | errors: success / p95 / amp | outage: success / p95 / amp | ratelimit: success / p95 / amp |
|---|---|---|---|
| starter (`results/before/chaos.json`) | `0.7681` / `172.0 ms` / `x1.0` | `0.0` / `None` / `x1.0` | `0.8519` / `187.0 ms` / `x1.0` |
| retry (`is_retryable`, `backoff_delay`, `max_attempts=2`), `CircuitBreaker` (`threshold=3`, `reset_s=2.0`, 1 probe `half-open`), `fallback_model="fallback-small"` (`results/chaos.json`) | `1.0` / `172.0 ms` / `x1.29` | `1.0` / `94.0 ms` / `x1.174` | `0.8519` / `343.0 ms` / `x1.272` |

**B2.** Status được retry và lý do: Retry các mã lỗi tạm thời có thể phục hồi: `429` (rate limit/ITPM tạm thời) và `5xx` (`500`, `502`, `503`, `504` — lỗi máy chủ/gateway tạm thời). Không retry lỗi client cố định (`400`, `401`, `403`, `404`) vì gọi lại không đổi kết quả nhưng tăng tải và khuếch đại số lời gọi (`amplification`). Với `max_attempts = 2` (tối đa 1 lần thử lại), `chaos/errors` (`results/chaos.json`) đạt `success_rate = 1.0` và `amplification = 1.29` (`<= 1.6`).

**B3.** Đánh đổi `retry-after` với TTFT ở `ratelimit`: Khi tôn trọng `retry-after` có giới hạn trần (`_MAX_BACKOFF_CAP_S = 0.25` s) và dùng full jitter qua `rng`, ở kịch bản `ratelimit` (`results/chaos.json` so với `results/before/chaos.json`), `p95 TTFT` tăng từ `187.0 ms` lên `343.0 ms` (vẫn nằm dưới trần SLO `800 ms`) và `amplification` là `1.272`, trong khi `success_rate` giữ ở `0.8519` do giới hạn ITPM (`15k`/key) phía provider. Nếu tăng thời gian chờ `retry-after` lớn hơn nữa mà không kẹp trần, `success_rate` có thể nhích thêm nhưng `p95 TTFT` sẽ tăng cao hơn và dễ chạm ngưỡng `800 ms`.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Cách chọn `tenant_rate_per_s`, `tenant_burst`: Chọn `tenant_rate_per_s = 10.0` và `tenant_burst = 12` (`submission/policy.py`, đối chiếu `results/fairness.json` và `results/before/fairness.json`). Mức `10.0 req/s` đủ cho `shop` (`5 req/s` ở `fairness`, `8 req/s` ở `baseline`/`chaos`) hoạt động thoải mái, trong khi chặn phần lưu lượng vượt mức của `noisy` (`30 req/s`), còn `burst = 12` cho phép các nhịp burst ngắn của tenant hợp lệ đi qua mà không làm tràn slot `main-large`.

**C2.** 503 sớm so với xếp hàng, số `shop`/`noisy` trước và sau: `should_shed` (`submission/policy.py`) trả `True` (phản hồi `503` sớm thay vì xếp hàng chờ quá hạn) khi `inflight >= max_inflight` (`12`) hoặc `recent_p95_ttft_ms >= 650.0` ms. Trong `results/before/fairness.json` (341 req: `shop` 36, `noisy` 305): `shop` có `success_rate = 1.0` (`200: 36`) nhưng `good_rate = 0.1111` và `p95 TTFT = 9907.0 ms` do xếp hàng dài; `noisy` có `success_rate = 0.9049` (`200: 276`, `429: 29`) nhưng `good_rate = 0.059` (`p95 TTFT = 9828.0 ms`). Sau khi bật `TokenBucket` và `should_shed` (`results/fairness.json`, 341 req): `shop` đạt `good_rate = 0.9444` (`p95 TTFT = 359.0 ms`, `200: 34`, `503: 2`), còn `noisy` giảm xuống `good_rate = 0.3475` (`p95 TTFT = 438.0 ms`, `200: 106`, `429: 194`, `503: 5`)—đổi lại vài `503` fast-fail để giữ độ trễ thấp và `good_rate` cao cho `shop`.

**C3.** Token bucket khi có nhiều replica và bản production: `TokenBucket` hiện tại là bộ đếm tại tiến trình (`in-memory` + `threading.Lock`) cho từng replica, nên với $N$ replica thì hạn mức tổng thực tế của một tenant có thể lên tới khoảng $N \times \text{tenant\_rate\_per\_s}$ nếu không đồng bộ. Trong bản production có nhiều replica, cần dùng rate limiter phân tán/tập trung (ví dụ Redis + Lua script nguyên tử hoặc API gateway/edge rate limit) kết hợp token bucket cục bộ làm lớp bảo vệ dự phòng khi mất kết nối tới store trung tâm.

## Phần D: Capacity, đầu gối, Little's law

**D1.** Đầu gối trước và sau, goodput theo offered: Từ `results/ramp.csv` và `results/ramp_meta.json`, điểm bắt đầu giảm `good_rate` dưới `1.0` (`first_step_below_slo_rps`) là `16 req/s` (`good_rate = 0.9333`, `p95 TTFT = 469.0 ms`), và đỉnh `max_goodput_rps` đạt **`16.67 req/s`** tại `24 req/s` (`good_rate = 0.6897`, `p95 TTFT = 516.0 ms`) và giữ nguyên ở `28 req/s` (`goodput_rps = 16.67`, `good_rate = 0.565`, `p95 TTFT = 516.0 ms`, `p50 TTFT = 437.0 ms`). Diễn biến `goodput_rps` theo `offered_rps` (`4, 8, 12, 16, 20, 24, 28`) trên `results/ramp.csv` là: `3.5`, `6.33`, `11.83`, `16.33`, `16.33`, `16.67`, `16.67` req/s—nhờ load shedding nên không bị sụp đổ (collapse) khi tải tăng lên `28 req/s` và giữ `p95 TTFT` quanh `516.0 ms <= 800 ms`.

**D2.** Kiểm Little's law: Theo định luật Little $L = \lambda \times W$ (số request đồng thời trung bình trong hệ thống $L$ bằng thông lượng $\lambda$ nhân thời gian xử lý trung bình $W$). Trên `results/baseline.json` (`137` request hoàn thành trong `15` s, `ttft_p50_ms = 140.0 ms`, `tpot_p50_ms = 8.55 ms`, trung bình ~30–40 token đầu ra nên $W \approx 0.35\text{–}0.40\text{ s}$), với $S = 6$ slot xử lý đồng thời của `main-large`, thông lượng bão hòa lý thuyết là $\lambda_{\max} \approx S / W \approx 6 / 0.36 \approx 16.67\text{ req/s}$, khớp sát với đỉnh `max_goodput_rps = 16.67 req/s` đo được ở `24–28 req/s` trên `results/ramp.csv` (`results/ramp_meta.json`). Tại mốc `offered_rps = 12` (`goodput_rps = 11.83 req/s`), $L \approx 11.83 \times 0.36 \approx 4.3 < 6$ slot nên `good_rate = 1.0`; khi tải lên `28 req/s`, $L$ chạm trần `max_inflight = 12` (`submission/policy.py`), kích hoạt shedding để giữ `p95 TTFT = 516.0 ms <= 800 ms`.

**D3.** Số replica cho 60 req/s và giả định: Với `max_goodput_rps = 16.67 req/s` đo được trên `results/ramp_meta.json` (`results/ramp.csv`) cho một instance/gateway cấu hình hiện tại ở mức `p95 TTFT <= 800 ms`, để phục vụ tải mục tiêu `60 req/s` cần tối thiểu $\lceil 60 / 16.67 \rceil = 4$ replica, và nên đặt **5 replica** (khoảng $83.35\text{ req/s}$ tổng năng lực đỉnh) để có biên dự phòng khoảng 25–30% cho burst và biến động độ trễ. Giả định: tải phân bổ đều giữa các replica, tỷ lệ prompt/token đầu ra tương đương `ramp`, và tài nguyên CPU/GPU/provider backend mở rộng tuyến tính theo số replica.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** Ngưỡng và % budget mỗi rule: Với cửa sổ 30 ngày (`43,200` phút) và SLO `availability = 0.99` (`error_budget = 0.01`, tương đương `432` phút hoặc `129,600` request lỗi ở `300 req/phút`), `submission/alerts.json` cấu hình 3 luật đa cửa sổ (`results/alerts.json`):
- **`fast-burn-1h-10m` (`severity = page`):** `long_window_min = 60`, `short_window_min = 10`, `burn_rate = 14.4` — tiêu thụ $14.4 \times (60 / 43200) = 2.0\%$ error budget trong 1 giờ (nếu duy trì sẽ đốt hết 100% budget trong 50 giờ). Cửa sổ ngắn `10` phút giúp phát hiện nhanh `fast_burn` (`error_ratio = 0.25`, burn rate $25\times$, `budget_consumed = 0.0466`) nhưng lọc bỏ nhiễu tức thời `blip` (`3` phút, burn rate trung bình trong `10` phút chỉ $9\times < 14.4\times$, `budget_consumed = 0.0029`) và giảm `noise_pages = 0`.
- **`slow-burn-6h-30m` (`severity = page`):** `long_window_min = 360`, `short_window_min = 30`, `burn_rate = 6.0` — tiêu thụ $6.0 \times (360 / 43200) = 5.0\%$ error budget trong 6 giờ (đốt hết budget trong 5 ngày). Bắt trúng `slow_burn` (`error_ratio = 0.08`, burn rate $8\times$, `duration_min = 360`, `budget_consumed = 0.024`).
- **`chronic-burn-24h-2h` (`severity = ticket`):** `long_window_min = 1440`, `short_window_min = 120`, `burn_rate = 1.5` — tiêu thụ $1.5 \times (1440 / 43200) = 5.0\%$ error budget trong 24 giờ (đốt hết budget trong 20 ngày). Mở `ticket` thay vì `page` cho `chronic` (`error_ratio = 0.02`, burn rate $2.0\times$, `duration_min = 4320`, `budget_consumed = 0.1913`), tránh mỏi cảnh báo (alert fatigue).

**E2.** Runbook cảnh báo page nhanh:
- **Triệu chứng & phân loại (0–5 phút):** Nhận page từ `fast-burn-1h-10m` hoặc `slow-burn-6h-30m`. Kiểm tra ngay metrics/spans (`results/baseline.spans.jsonl`, `results/chaos.json`) để tách 3 nguyên nhân: (a) lỗi `5xx` từ provider chính `main-large`, (b) lỗi `429` vượt ITPM/RPM, hoặc (c) `p95 TTFT > 800 ms` do bão hòa hàng đợi.
- **Giảm thiểu tức thì (5–15 phút):** Xác nhận `CircuitBreaker` đã mở mạch cho `main-large` (`breaker_failure_threshold = 3`) và chuyển lưu lượng sang `fallback_model = "fallback-small"`; nếu `429` hoặc hàng đợi tăng cao, siết `tenant_rate_per_s` / `max_inflight` để cô lập tenant gây nhiễu (`noisy`) và bảo vệ `shop`.
- **Tiêu chí escalate & đóng sự cố:** **Escalate** lên kỹ sư trưởng/nhà cung cấp model nếu sau `15` phút bật fallback và load shedding mà tỷ lệ lỗi vẫn vượt `5%` hoặc cả model chính lẫn model dự phòng đều lỗi. **Đóng sự cố** khi cả cửa sổ ngắn (`10m`/`30m`) và cửa sổ dài (`60m`/`360m`) giảm xuống dưới ngưỡng burn rate và tỷ lệ lỗi duy trì `< 1%` liên tục trong ít nhất `30` phút.

**E3.** Postmortem sự cố `fast_burn` (≤ 1 trang):
- **Tóm tắt & tác động:** Sự cố `fast_burn` xảy ra từ phút `7800` đến `7860` (`60` phút) trên `results/alerts.json` với `error_ratio = 0.25` (tương đương burn rate $25\times$), tiêu thụ `0.0466` (`4.66%` toàn bộ error budget 30 ngày) chỉ trong 1 giờ, làm vi phạm trực tiếp SLO `availability = 0.99`.
- **Diễn biến (Timeline):**
  - `T+0m` (phút `7800`): Tỷ lệ lỗi provider tăng đột ngột lên `25%` (`error_ratio = 0.25`).
  - `T+10m` (phút `7810`): Cả cửa sổ ngắn `10m` và cửa sổ dài `60m` vượt ngưỡng burn rate `14.4x` (trong `60m`, trung bình đạt $25 \times 10/60 \approx 4.17\times$ tại `T+10m` và vượt `14.4x` khi tích lũy đủ cửa sổ), kích hoạt cảnh báo `page` từ `fast-burn-1h-10m`.
  - `T+15m`: Trực vận hành xác nhận lỗi từ backend chính, kích hoạt circuit breaker và chuyển hướng sang `fallback-small`.
  - `T+60m` (phút `7860`): Tỷ lệ lỗi trở về mức nền bình thường; `T+90m` xác nhận cửa sổ hồi phục và đóng sự cố.
- **Nguyên nhân gốc rễ:** Sự cố lỗi cục bộ trên `main-large` làm 25% lời gọi thất bại trong 60 phút; ở cấu hình starter chưa có retry có backoff/jitter, circuit breaker và fallback model, lỗi dội thẳng về phía người dùng.
- **Điều làm tốt:** Cảnh báo đa cửa sổ phân tách rõ `fast_burn` (gửi `page`) khỏi nhiễu ngắn `blip` (`3` phút) và lỗi âm ỉ `chronic` (`ticket`).
- **Điều cần cải thiện:** Luật starter 1 cửa sổ `5m` ban đầu gây nhiễu (`noise_pages = 5`) và page nhầm cả `blip` lẫn `chronic`.
- **Hành động khắc phục (Action Items):**
  1. Áp dụng chính thức bộ 3 luật cảnh báo đa cửa sổ trong `submission/alerts.json` — *Chủ sở hữu: Lưu Văn Việt Đức (On-call SRE), hoàn thành: Day 25*.
  2. Duy trì cấu hình `is_retryable`, `backoff_delay` (full jitter), `CircuitBreaker` (1 probe `half-open`) và `fallback_model` trong `submission/policy.py`, kiểm thử định kỳ qua `lab.py chaos` — *Chủ sở hữu: Lưu Văn Việt Đức (Gateway Maintainer), hoàn thành: Day 25*.

## Ghi chú dùng AI

Sử dụng AI hỗ trợ giải thích cơ chế resilience, rà soát lỗi logic ban đầu ở `backoff_delay` (`2 ** (idx - 10)` và biên `rng.uniform`), gợi ý cấu trúc B1/B2/C1/C2 và đối chiếu/tổng hợp số liệu từ `results/` vào `submission/REPORT.md`; chạy thực nghiệm trên môi trường cục bộ, hỗ trợ kiểm tra `labkit`, xác nhận số liệu .