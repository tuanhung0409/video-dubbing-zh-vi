# Pipeline video Trung → Việt hiện tại

Cập nhật 22/10/2026. Luồng có các nút riêng: ASR → dịch → tạo audio/video.

```mermaid
flowchart TD
    A[Chọn MP4 và audio track] --> B[ffprobe và fingerprint nguồn]
    B --> C[Bấm Chạy ASR]
    C --> D[FFmpeg: WAV mono 16kHz PCM16<br/>căn theo mốc video]
    D --> E[Worker ASR: cửa sổ 30 giây]
    E --> F[FSMN-VAD: tìm vùng lời nói]
    F --> G[SenseVoice: text Trung và timestamp chữ/từ]
    G --> H[Kiểm alignment, gom cụm và kiểm snapshot]
    H --> I[Hiển thị lời Trung và JSON]
    I --> J[Bấm Dịch Trung → Việt]
    J --> K[9Router: batch text có ngữ cảnh, kiểm đủ ID]
    K --> L[Hiển thị và Save JSON Trung–Việt]
    L --> M[Bấm Tạo audio + video · OmniVoice]
    M --> N[Gom cụm ngắn thành đơn vị đọc<br/>giữ mapping ID gốc]
    N --> O[Worker KhanhTTS-OmniVoice<br/>sinh WAV Việt theo thời lượng đích]
    O --> P[Đo audio, cân âm lượng, căn timeline<br/>không cắt speech để fit]
    P --> Q[vietnamese_audio.wav]
    Q --> R[Trộn với audio nguồn giảm âm lượng]
    R --> S[mixed_audio.wav]
    S --> T[Copy hình gốc, encode audio AAC]
    T --> U[dubbed_video.mp4 và manifest]
```

## Đầu vào và các bước

| Giai đoạn | Xử lý | Đầu ra |
|---|---|---|
| Media | ffprobe, chọn track, kiểm SHA256, decode/căn offset | WAV mono16k phục vụ ASR |
| ASR | Worker .venv-asr, VAD rồi SenseVoice theo cửa sổ30s | Text Trung và timestamp chữ/từ |
| Cụm phụ đề | Dựa dấu câu/nghỉ600ms, ngưỡng24 ký tự, tối đa6s; kiểm alignment | AsrSnapshot needs_review hoặc no_speech |
| Dịch | 9Router đọc .env, batch20 mặc định, ngữ cảnh3 cụm trước/sau, kiểm ID | TranslationSnapshot có translated_text |
| Lập đơn vị đọc | Gom cụm ngắn/nối câu, có thể dùng thêm silence giới hạn | Text Việt, start/end và danh sách ID nguồn |
| TTS | .venv-tts riêng, OmniVoice/KhanhTTS local CUDA, một reference giọng cho job | Raw WAV24kHz từng đơn vị |
| Timing | Đo sample thật, cân RMS, atempo tối đa1.25, đặt audio vào timeline48kHz | vietnamese_audio.wav |
| Mix | Lấy track gốc chất lượng nguồn, giảm mặc định18dB, trộn lời Việt và limiter | mixed_audio.wav stereo48kHz |
| Mux | Copy video stream, encode audio mix AAC192kbps, kiểm duration/start time | dubbed_video.mp4 |
| Publish | Kiểm source/checksum, ghi manifest rồi rename thư mục .partial | Bundle UUID hoàn chỉnh, status needs_review |

## Nút bấm và cấu hình

- **Chạy ASR** tự tách WAV; không cần bấm nút tách WAV chẩn đoán trước.
- **Dịch Trung → Việt** chỉ gửi text/ID/ngữ cảnh đến 9Router theo .env.
- **Tạo audio + video · OmniVoice…** đọc bản dịch đang xem, lấy video/track đúng nguồn,
  cho chọn thư mục output. UI có gain riêng cho tiếng gốc và giọng Việt.
- TTS dùng config/dubbing.json; không cần API key và không tải model trong lúc inference.
- ASR/TTS dùng chung khóa job, không nạp đồng thời hai model GPU.
- Không có bước LLM phục hồi dấu câu/lượt thoại riêng: phần đó đã reset theo yêu cầu.

## Output

- ASR: work/asr-output/&lt;job_id&gt;/result.json và raw/&lt;job_id&gt;/chunk-*.json.
- Chẩn đoán ASR: work/asr-private/; WAV chẩn đoán riêng: work/media/.
- Dịch: trong bộ nhớ cho đến Save JSON, kèm raw sidecar khi lưu.
- Audio/video: thư mục output/&lt;UUID&gt;/ gồm vietnamese_audio.wav, mixed_audio.wav,
  dubbed_video.mp4, translation.json/raw/, manifest.json, tts_raw/ và aligned/.
- Chỉ thư mục không có .partial là output hoàn chỉnh. Lỗi/hủy giữ raw để kiểm tra,
  không thay kết quả cũ bằng bản dở dang.

## Giới hạn

ASR hiện giới hạn180s, không CPU fallback. TTS một giọng thuyết minh, chưa phân vai.
Duration của model và timestamp hợp lệ không bảo đảm phát âm đủ/đúng, phải nghe kiểm.
Không fit trong giới hạn thì TTS_TIMING; không tự cắt lời hoặc tăng tốc quá mức.
Tiếng Trung vẫn còn nhỏ trong bản mix; nhạc/hiệu ứng nguồn cũng nhỏ theo. Không source separation.
Chưa editor, lip-sync, TTS resume/cache hoặc SRT export trong luồng này.

Trang reports/T002/preview.html là review tĩnh ASR cũ, không tự cập nhật theo app.

## Code và hướng dẫn

- [MediaService](../src/tool_translate/application/media_service.py),
  [AsrService](../src/tool_translate/application/asr_service.py),
  [ASR worker](../src/tool_translate/infrastructure/asr_worker.py).
- [TranslationService](../src/tool_translate/application/translation_service.py),
  [hướng dẫn 9Router](./translation-9router.md).
- [DubbingService](../src/tool_translate/application/dubbing_service.py),
  [TTS worker](../src/tool_translate/infrastructure/tts_worker.py),
  [plan/config](../src/tool_translate/domain/dubbing.py),
  [hướng dẫn OmniVoice](./dubbing-omnivoice.md).
