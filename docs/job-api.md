# Job API (FastAPI) cho n8n và automation

API bọc đúng pipeline của app desktop (ASR → dịch 9Router → OmniVoice → video) thành **job xếp hàng**, để n8n hoặc script gọi qua HTTP. Code nằm ở `src/tool_translate/api/`.

## Cài đặt và chạy

```powershell
py -3.12 -m venv .venv-api
.\.venv-api\Scripts\python -m pip install -r requirements/api.in.txt
.\.venv-api\Scripts\python -m pip install --no-deps -e .
.\.venv-api\Scripts\python -m tool_translate.api
```

`.venv-api` tách riêng để không đổi khóa phiên bản của `.venv-ui`. ASR và TTS vẫn chạy trong `.venv-asr` và `.venv-tts` như cũ.

Thêm vào `.env` ở gốc dự án:

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `JOB_API_KEY` | *(bắt buộc, ≥16 ký tự)* | Gửi trong header `X-API-Key` |
| `JOB_API_HOST` | `127.0.0.1` | Giữ nguyên khi dùng n8n trong Docker Desktop (xem mục Tích hợp n8n) |
| `JOB_API_PORT` | `8765` | |
| `JOB_API_INBOX` | `work/api-inbox` | Thư mục cho `POST /jobs` theo tên file |
| `JOB_API_CALLBACK_PREFIX` | *(tắt)* | Ví dụ `http://localhost:5678/webhook/`. `callback_url` phải bắt đầu bằng chuỗi này |
| `JOB_API_MAX_UPLOAD_MB` | `1024` | Giới hạn upload |

Tài liệu tương tác: `http://127.0.0.1:8765/docs`.

## Vòng đời job

```
queued → running (asr → translate → dub) → succeeded
                      │                 ↘ awaiting_review → (approve) → running
                      └→ failed | cancelled → (retry) → queued
```

- **Một worker, một GPU:** job chạy lần lượt theo thứ tự (FIFO). Khóa `work/asr.lock` vẫn dùng chung với app desktop. Nếu app desktop đang chạy thì job lỗi `ASR_BUSY` (retryable).
- **Chạy tiếp từ chỗ hỏng:** mỗi stage đọc input từ đĩa. `retry` bỏ qua các stage đã xong. Ví dụ dịch lỗi thì retry không chạy lại ASR.
- **Kiểm tra trước khi dịch:** trước stage `translate`, API thử kết nối 9Router. Không được thì lỗi ngay với mã `ROUTER_UNAVAILABLE`, không tốn thời gian chờ timeout.
- **Server khởi động lại:** job đang `running` thành `failed` với mã `INTERRUPTED` (retryable); job `queued` được xếp lại hàng.
- **Chống trùng:** cùng SHA-256 video và job chưa failed/cancelled thì trả lại job cũ với `"duplicate": true`. Gửi `dedupe=false` để ép tạo job mới.

Dữ liệu từng job nằm ở `work/api-jobs/<id>/`: `job.json` (trạng thái), `events.jsonl` (log), `asr/`, `translation/`, `output/`.

## Endpoint

Mọi endpoint cần header `X-API-Key`, trừ `/health/live`.

| Method | Đường dẫn | Mô tả |
|---|---|---|
| GET | `/health/live` | Process còn sống |
| GET | `/health` | Kiểm worker, `.venv-asr`, `.venv-tts`, ffmpeg, 9Router, config TTS, ổ đĩa, GPU. **503** nếu thiếu thứ bắt buộc |
| POST | `/jobs/upload` | multipart: `file` + các field tùy chọn bên dưới. Trả **202** |
| POST | `/jobs` | JSON `{"video": "ten_file.mp4", ...}` lấy từ inbox |
| GET | `/jobs?status=&limit=` | Danh sách job mới nhất |
| GET | `/jobs/{id}` | Trạng thái, stage, progress, metrics, lỗi, danh sách file |
| GET | `/jobs/{id}/events?tail=100` | Log sự kiện của job |
| GET | `/jobs/{id}/files/{name}` | `asr.json`, `translation.json`, `subtitle_vi.srt`, `subtitle_zh.srt`, `dubbed_video.mp4`, `vietnamese_audio.wav`, `mixed_audio.wav`, `manifest.json` |
| POST | `/jobs/{id}/cancel` | Hủy job đang chờ hoặc đang chạy |
| POST | `/jobs/{id}/retry` | Body tùy chọn `{"from_stage": "asr" \| "translate" \| "dub"}` |
| PUT | `/jobs/{id}/translation` | Thay bản dịch khi `awaiting_review`. Phải giữ đủ và đúng thứ tự ID, không có câu rỗng |
| POST | `/jobs/{id}/approve` | Duyệt bản dịch, chạy tiếp TTS và video |

Tùy chọn khi tạo job: `audio_stream`, `pause_after_translation` (dừng chờ duyệt sau khi dịch), `original_gain_db`, `vietnamese_gain_db` (−60…12), `callback_url`, `dedupe`.

**Lỗi** trả trong `job.error`: `{code, message, stage, retryable}`. Các mã retryable: `ASR_BUSY`, `INTERRUPTED`, `MEDIA_TIMEOUT`, `ROUTER_UNAVAILABLE`, `TRANSLATION_HTTP`, `TRANSLATION_NETWORK`, `TRANSLATION_RESPONSE`, `TRANSLATION_TIMEOUT`, `TTS_OOM`.

**Callback:** khi job `succeeded`, `failed`, `cancelled` hoặc `awaiting_review`, API gửi `POST {"event": status, "job": {...}}` tới `callback_url`. Gửi lại tối đa 3 lần (chờ 0, 2, 8 giây).

**Metrics** dùng để ghi log chi phí: `video_duration_ms`, `segments`, `stage_seconds.{asr,translate,dub}`, `translation_model`, `characters_zh`, `characters_vi`. API chưa trả số token: 9Router hiện không được đọc phần `usage`, nên dùng số ký tự để ước lượng.

## Ví dụ

```powershell
$h = @{ "X-API-Key" = "<JOB_API_KEY>" }
curl.exe -s -H "X-API-Key: <JOB_API_KEY>" -F "file=@D:/videos/clip.mp4" -F "pause_after_translation=true" http://127.0.0.1:8765/jobs/upload
Invoke-RestMethod http://127.0.0.1:8765/jobs/<id> -Headers $h
Invoke-WebRequest http://127.0.0.1:8765/jobs/<id>/files/dubbed_video.mp4 -Headers $h -OutFile dubbed.mp4
```

## Tích hợp n8n

Bộ workflow chạy được nằm ở [integrations/n8n](../integrations/n8n/README.md): `docker-compose.yml`, 6 workflow (form nhận video, nhận video từ thư mục Google Drive, xử lý callback, duyệt/tải file, giám sát `/health`, báo lỗi workflow) và script import. Tóm tắt luồng:

1. **Form** → `POST /jobs/upload` kèm `callback_url` có token.
2. **Webhook callback**: `awaiting_review` → gửi tin xem trước bản dịch kèm link duyệt; `succeeded` → gửi thời gian từng bước, số ký tự và link tải; `failed` mà `retryable` → chờ 60 s rồi `/retry` (tối đa 3 lần); lỗi hẳn → báo mã lỗi kèm link chạy lại.
3. **Link duyệt/tải**: n8n gọi `/approve`, `/cancel`, `/retry`, `/files/{name}` thay người dùng, nên người dùng không cần API key.
4. **Giám sát**: `GET /health` mỗi 5 phút, chỉ báo khi trạng thái đổi.

Hướng mở rộng: lấy danh sách video từ Google Sheets, dùng AI Agent đối chiếu bản dịch với bảng thuật ngữ trước khi gọi `PUT /translation`, ghi `metrics` vào sheet chi phí.

**n8n chạy trong Docker:** container gọi API qua `http://host.docker.internal:8765`; Docker Desktop chuyển tiếp được tới API đang nghe `127.0.0.1`, nên không cần mở `0.0.0.0` (đã kiểm với Docker Desktop 29.4).

## Kiểm thử

```powershell
.\.venv-api\Scripts\python -m unittest tests.unit.test_job_api
```

Test dùng pipeline giả, không cần GPU hay mạng. Chạy pipeline thật thì cần 9Router đang chạy; `GET /health` sẽ báo nếu thiếu.
