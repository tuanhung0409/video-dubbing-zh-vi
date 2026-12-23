# Video Dubbing ZH → VI

**Tự động lồng tiếng video tiếng Trung sang tiếng Việt, chạy local trên một GPU 6 GB.**
Nhận dạng giọng nói → dịch có ngữ cảnh bằng LLM → tổng hợp giọng Việt → căn timeline → xuất video, phụ đề SRT.

*Automatic Chinese → Vietnamese video dubbing on a single 6 GB GPU: speech recognition, context-aware LLM translation, Vietnamese TTS, timeline alignment, MP4 + SRT output. Desktop app, CLI and a FastAPI job queue for automation tools such as n8n.*

> Bản public này được tách từ repo phát triển private: chỉ gồm code, test và tài liệu kỹ thuật, bỏ media và báo cáo thử nghiệm. Chỉ dùng tool với video bạn có quyền sử dụng.

## Pipeline

```mermaid
flowchart LR
    A[MP4] --> B[FFmpeg<br/>WAV 16 kHz]
    B --> C[FSMN-VAD +<br/>SenseVoice ASR]
    C --> D[LLM qua API<br/>OpenAI-compatible]
    D --> E[KhanhTTS-OmniVoice<br/>giọng Việt]
    E --> F[Căn timeline<br/>RMS, atempo ≤1.25]
    F --> G[Mix với tiếng gốc<br/>−18 dB]
    G --> H[dubbed_video.mp4<br/>+ subtitle_vi.srt]
```

| Bước | Cách làm |
|---|---|
| ASR | SenseVoice + FSMN-VAD theo cửa sổ 30 giây, timestamp từ CTC, gom cụm phụ đề (≤24 ký tự, ≤6 giây) |
| Dịch | Batch 20 câu, kèm 3 câu ngữ cảnh trước và sau; kiểm đủ ID và schema JSON của từng batch |
| TTS | Gom cụm ngắn thành đơn vị đọc, sinh audio theo thời lượng đích, cân âm lượng về −20 dBFS |
| Timing | Không cắt lời, tăng tốc tối đa 1,25×; không vừa thì báo `TTS_TIMING` thay vì xuất bản lỗi |
| Xuất bản | Ghi vào thư mục `.partial`, kiểm checksum xong mới đổi tên; lỗi không ghi đè kết quả cũ |

## Kết quả đo

Video 156 giây, 71 câu thoại, máy RTX 2060 6 GB / RAM 16 GB, chạy qua Job API (12/2026):

| Giai đoạn | Thời gian |
|---|---|
| ASR (gồm nạp model) | 184 giây |
| Dịch 71 câu qua LLM API | 108 giây |
| TTS 38 đơn vị đọc + căn timeline + mix + mux | 332 giây |
| **Tổng** | **≈ 10,4 phút** |

Đỉnh VRAM đo được khi giữ đồng thời model ASR và TTS là 5,43/6 GB. Kết quả có trạng thái `needs_review`: cần nghe kiểm tên riêng, số và câu đọc nhanh.

## Thành phần

- **Desktop app** (PySide6): chọn video, chạy ASR, xem song ngữ, dịch, lồng tiếng.
- **CLI**: `--run-asr`, `--translate-json`, `--dub-json` cho từng bước.
- **Job API** (FastAPI): hàng đợi job cho n8n và script. Xem [docs/job-api.md](docs/job-api.md).
  - Một worker GPU, hàng đợi FIFO lưu trên đĩa, khởi động lại vẫn giữ.
  - Chạy tiếp từ bước hỏng (`retry`), kiểm 9Router trước khi dịch, chống chạy trùng theo SHA-256.
- **Tự động hóa n8n** ([integrations/n8n](integrations/n8n/README.md)): docker-compose cùng 6 workflow.
  - Nhận video qua form hoặc tự nhận video mới tải lên một thư mục Google Drive (tuỳ chọn).
  - Tin nhắn xem trước bản dịch kèm link duyệt, tự retry lỗi tạm thời, link tải video/phụ đề.
  - Giám sát `/health` chỉ báo khi trạng thái đổi; workflow riêng báo lỗi của các workflow khác.
  - Tùy chọn dừng sau bước dịch để người hoặc AI Agent duyệt, sửa bản dịch rồi `approve`.
  - `/health` kiểm GPU, môi trường, ffmpeg, dịch vụ dịch, ổ đĩa (503 khi chưa sẵn sàng).
  - Webhook báo kết quả, xuất SRT, metrics thời gian từng bước, xác thực bằng `X-API-Key`.

Mỗi vai trò chạy trong môi trường Python riêng để tránh xung đột phụ thuộc:

| Môi trường | Dùng cho | Phụ thuộc chính |
|---|---|---|
| `.venv-ui` | App desktop, CLI | PySide6 6.8.3, Pydantic 2.11 |
| `.venv-asr` | Worker ASR | Torch 2.7.1+cu126, FunASR 1.4.14 |
| `.venv-tts` | Worker TTS | OmniVoice, Torch cu126 |
| `.venv-api` | Job API | FastAPI, Uvicorn |

## Cài đặt (Windows x64, Python 3.12, CUDA)

Cần `ffmpeg` và `ffprobe` trong PATH, GPU NVIDIA có CUDA.

```powershell
# App + CLI
py -3.12 -m venv .venv-ui
.\.venv-ui\Scripts\python -m pip install --require-hashes -r requirements/ui-dev.lock.txt
.\.venv-ui\Scripts\python -m pip install --no-deps --no-build-isolation -e .

# ASR worker + model SenseVoice / FSMN-VAD
py -3.12 -m venv .venv-asr
.\.venv-asr\Scripts\python -m pip install -r requirements/asr.lock.txt
.\.venv-asr\Scripts\python spikes/asr/download_models.py

# TTS worker + model KhanhTTS-OmniVoice
py -3.12 -m venv .venv-tts
.\.venv-tts\Scripts\python -m pip install -r requirements/tts.lock.txt --extra-index-url https://download.pytorch.org/whl/cu126
.\.venv-tts\Scripts\python scripts/setup_omnivoice_models.py

# Job API (tùy chọn)
py -3.12 -m venv .venv-api
.\.venv-api\Scripts\python -m pip install -r requirements/api.in.txt
.\.venv-api\Scripts\python -m pip install --no-deps -e .
```

Sao chép `.env.example` thành `.env`, điền endpoint, model và key của dịch vụ dịch OpenAI-compatible (ví dụ 9Router), cùng `JOB_API_KEY` nếu dùng API. `.env` không bao giờ được commit.

## Sử dụng

```powershell
# App desktop
.\.venv-ui\Scripts\python -m tool_translate

# CLI từng bước
.\.venv-ui\Scripts\python -m tool_translate --run-asr D:/videos/input.mp4 --asr-output work/asr
.\.venv-ui\Scripts\python -m tool_translate --translate-json work/asr/<id>/result.json --translation-output work/vi.json
.\.venv-ui\Scripts\python -m tool_translate --dub-json work/vi.json --dub-video D:/videos/input.mp4 --dubbing-output output

# Job API: http://127.0.0.1:8765/docs
.\.venv-api\Scripts\python -m tool_translate.api
curl.exe -H "X-API-Key: <key>" -F "file=@D:/videos/input.mp4" http://127.0.0.1:8765/jobs/upload
```

Sau khi đã cài đặt và import workflow, nhấp đúp `start-all.cmd` để bật 9Router (qua `npx`), Job API, Docker và n8n cùng lúc; `stop-all.cmd` để tắt.

n8n: `cd integrations/n8n; docker compose up -d; .\import-workflows.ps1`, rồi mở `http://localhost:5678/form/dubbing-submit` ([hướng dẫn](integrations/n8n/README.md)).

## Cấu trúc

```
src/tool_translate/
├── domain/          # Pydantic models, schema v1, quy tắc trạng thái; không phụ thuộc Qt/model
├── application/     # Use case: media, ASR, dịch, lồng tiếng, xuất bản
├── infrastructure/  # Worker ASR/TTS, process FFmpeg, client dịch, che secret trong log
├── ui/              # PySide6
└── api/             # FastAPI Job API cho automation
integrations/n8n/    # docker-compose + workflow n8n gọi Job API
docs/                # ADR, pipeline, schema, hướng dẫn từng phần
tests/               # unit + integration (media tổng hợp, pipeline giả cho API)
```

## Kiểm thử

```powershell
mkdir work -Force
.\.venv-ui\Scripts\python -m unittest discover -s tests/unit
.\.venv-ui\Scripts\python -m unittest discover -s tests/integration
.\.venv-api\Scripts\python -m unittest tests.unit.test_job_api
.\.venv-ui\Scripts\python -m ruff check src tests
.\.venv-ui\Scripts\python -m mypy src/tool_translate --exclude src/tool_translate/api
.\.venv-api\Scripts\python -m mypy --strict src/tool_translate/api   # cần pip install mypy trong .venv-api
```

## Giới hạn hiện tại

- Video tối đa 180 giây; một giọng đọc, chưa phân vai người nói.
- Chưa tách nhạc nền khỏi giọng gốc: tiếng gốc được giảm âm lượng nên nhạc nền cũng nhỏ theo.
- Chưa có lip-sync, editor sửa lời trên timeline, cache TTS.
- Chỉ kiểm trên Windows x64 với GPU NVIDIA; không có chế độ chạy CPU.

## Tài liệu

[Pipeline hiện tại](docs/pipeline-hien-tai.md) · [Job API](docs/job-api.md) · [n8n](integrations/n8n/README.md) · [Lồng tiếng OmniVoice](docs/dubbing-omnivoice.md) · [Dịch qua 9Router](docs/translation-9router.md) · [Media](docs/media-stage1.md) · [Cấu hình](docs/configuration.md) · [Schema](docs/schema/README.md) · [ADR](docs/adr/)

## Giấy phép

Mã nguồn phát hành theo [MIT](LICENSE). Model tải về khi setup (FSMN-VAD, SenseVoice, OmniVoice, KhanhTTS) có giấy phép riêng của tác giả từng model, không thuộc phạm vi MIT của repo này.
