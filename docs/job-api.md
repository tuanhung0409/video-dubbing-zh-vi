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
| `JOB_API_HOST` | `127.0.0.1` | Đổi thành `0.0.0.0` nếu n8n chạy trong Docker không gọi được (xem cuối trang) |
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

## Gợi ý workflow n8n

1. **Schedule** (mỗi 10 phút) → **HTTP GET `/health`**. Nếu 503 thì gửi Telegram cảnh báo và dừng.
2. **Google Sheets** lấy 1 dòng có trạng thái "Chờ xử lý" → **Google Drive** tải video → **HTTP POST `/jobs/upload`** (multipart, kèm `callback_url` là Webhook của n8n) → ghi `job_id` vào Sheet.
3. **Webhook** nhận callback:
   - `awaiting_review`: AI Agent đọc `translation.json`, so với bảng thuật ngữ, rồi gọi `PUT /translation` và `POST /approve`, hoặc báo người duyệt.
   - `succeeded`: tải `dubbed_video.mp4` và `subtitle_vi.srt` lên Drive, ghi `metrics` vào tab "Chi phí".
   - `failed` mà `retryable`: gọi `/retry` tối đa 2 lần. Không retryable thì báo Telegram kèm `code` và `stage`.
4. **Error Trigger** workflow riêng: mọi lỗi của n8n đều báo Telegram.

**n8n chạy trong Docker:** container gọi API qua `http://host.docker.internal:8765`. Nếu không kết nối được vì API chỉ nghe `127.0.0.1`, đặt `JOB_API_HOST=0.0.0.0` và chặn cổng 8765 từ mạng ngoài bằng Windows Firewall. Một cách khác là chạy n8n ngay trên Windows (`npx n8n`) để gọi thẳng `127.0.0.1`.

## Kiểm thử

```powershell
.\.venv-api\Scripts\python -m unittest tests.unit.test_job_api
```

Test dùng pipeline giả, không cần GPU hay mạng. Chạy pipeline thật thì cần 9Router đang chạy; `GET /health` sẽ báo nếu thiếu.
