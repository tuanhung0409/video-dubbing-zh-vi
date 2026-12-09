# OmniVoice: bản dịch Việt → WAV → MP4

Kiểm thử video mẫu 156 giây và khả năng giữ đồng thời model ASR/TTS trên RTX 2060:
xem báo cáo đo tài nguyên.
Giữ cả hai model đã chạy được trong phép thử (đỉnh VRAM 5556/6144 MiB), nhưng RAM lúc nạp
có lúc chỉ còn 0.35 GiB. App vẫn dùng worker kết thúc sau mỗi giai đoạn; chưa bật thường trú.

Luồng này dùng **KhanhTTS-OmniVoice**, bản fine-tune tiếng Việt của OmniVoice.
Không tách lời Trung: tiếng gốc nhỏ hơn, giọng Việt nằm phía trước.

## Dùng trên app

1. Mở lại app, chọn video và chạy ASR rồi **Dịch Trung → Việt**.
2. Chỉnh **Tiếng gốc (dB)** và **Giọng Việt (dB)**. Mặc định -18dB / 0dB.
3. Bấm **Tạo audio + video · OmniVoice…**, chọn thư mục output.
4. Đợi sinh giọng, căn audio và ghép video; bấm **Mở kết quả audio/video**.

Các file chính trong thư mục UUID hoàn chỉnh:

| File | Nội dung |
|---|---|
| vietnamese_audio.wav | Chỉ lời Việt, mono 48kHz PCM16, có silence theo timeline |
| mixed_audio.wav | Lời Việt và track nguồn nhỏ hơn, stereo 48kHz PCM16 |
| dubbed_video.mp4 | Hình gốc copy stream, audio mix encode AAC 192kbps |
| translation.json và raw/ | Bản dịch/ASR dùng cho lượt này và raw sidecar |
| manifest.json | Nguồn, cấu hình, model revision, mapping ID → đơn vị đọc, timing/checksum/warnings |
| tts_raw/ và aligned/ | Audio TTS trước/sau căn thời lượng, để đối chiếu |

Giảm tiếng gốc cũng giảm nhạc và hiệu ứng đi kèm. Limiter chống đỉnh vượt mức nhưng
không chứng minh lời Việt rõ trong mọi đoạn. Nghe kiểm và điều chỉnh gain nếu cần.
Không dùng WAV mono16k của ASR để trộn: FFmpeg lấy lại track nguồn theo timeline video.

## Môi trường/model

TTS chạy trong `.venv-tts` và worker riêng. Không cài OmniVoice vào venv UI/ASR.
Cần CUDA; không có CPU fallback. Sau ASR worker đã kết thúc, TTS mới lấy khóa GPU job.

Nếu chưa có môi trường:

```powershell
& ./.venv-ui/Scripts/python.exe -m venv .venv-tts
& ./.venv-tts/Scripts/python.exe -m pip install -r requirements/tts.lock.txt --extra-index-url https://download.pytorch.org/whl/cu126
& ./.venv-tts/Scripts/python.exe scripts/setup_omnivoice_models.py
```

Script setup tải checkpoint + tokenizer từ Hugging Face và ghi revision/checksum vào
`models/tts/khanh-omnivoice/manifest.local.json`. Inference kiểm checksum và chạy offline;
không tự tải model hoặc nạp Whisper để nhận dạng reference.

## Cấu hình và giọng

`config/dubbing.json` chứa model_path, gain, maximum_speed (không quá 1.25), num_steps,
seed và timeout worker. Giá trị gain trên UI ưu tiên hơn gain file; CLI dùng gain file.
Không dùng API key 9Router để tạo giọng local.

Mặc định model sinh mẫu lời Việt 6 giây, rồi dùng reference tổng hợp đó xuyên suốt job.
Seed cố định không bảo đảm waveform giống hệt trên mọi phần cứng. Chưa có preset giọng
nam/nữ đã nghiệm thu. Nếu muốn dùng reference riêng, điền cả `reference_audio` (WAV)
và `reference_text` đúng lời mẫu. Đường dẫn relative tính từ gốc dự án.

## Timing

- Gom các cụm rất ngắn hoặc đang nối câu, giới hạn span nhóm 12 giây.
- Cụm dưới 1.5 giây có thể nối cụm kế nếu gap ≤1.5 giây; cụm chưa kết câu dùng gap ≤600ms.
- Thời điểm bắt đầu giữ mốc đầu nhóm; có thể dùng tối đa 500ms silence sau nhóm,
  không vượt đơn vị đọc kế tiếp hoặc cuối video. Manifest giữ danh sách ID gốc.
- Gửi duration đích cho OmniVoice. Đo audio thật, cân RMS mục tiêu -20dBFS
  với peak tối đa khoảng -3dBFS và gain tối đa +12dB trước khi trộn.
- atempo không quá maximum_speed, không cắt speech. Nếu vẫn dài hơn slot thì báo
  TTS_TIMING, chưa xuất thư mục hoàn chỉnh. Không tự rút gọn bản dịch hoặc gọi API lại.
- Timeline hợp lệ không chứng minh model đọc đủ/đúng chữ. Cần nghe raw và bản mix,
  nhất là tên riêng, số tiền, câu ngắn và câu có tốc độ đọc cao.

## CLI dùng bản dịch đã Save

Giữ raw/ bên cạnh JSON bản dịch. Chọn đúng video/track nguồn của snapshot.

```powershell
& ./.venv-ui/Scripts/python.exe -m tool_translate --dub-json "D:/output/translation-vi.json" --dub-video "D:/videos/input.mp4" --dubbing-output "D:/output/dubbing"
```

Lỗi/hủy giữ dữ liệu trong thư mục UUID.partial và chẩn đoán ở work/dubbing-private/.
Chỉ thư mục UUID không có .partial mới là lượt xuất hoàn chỉnh. Không tự xóa raw.
Đổi nguồn/track hoặc dịch lại trên app xóa tham chiếu output cũ trong UI, không xóa file đã xuất.

## Giới hạn milestone

Một giọng thuyết minh; chưa speaker diarization, phân vai, source separation, lip-sync,
editor, resume/cache TTS hoặc sửa lời Việt để fit tự động. Không thay đổi giới hạn ASR180s.
Luồng dấu câu/lượt thoại đã reset ở yêu cầu trước không được đưa trở lại.

Quyết định phạm vi: [ADR006](./adr/006-omnivoice-voiceover.md).

## Kiểm chứng đã chạy trên máy dự án

Đã cài OmniVoice0.2.1/Torch2.7.1+cu126/Transformers5.3.0 trong venv riêng,
pip check PASS và CUDA nhận RTX2060. Model/tokenizer đã tải và pin SHA/checksum.
Smoke thực với video tổng hợp5s, bản dịch mẫu soạn sẵn: sinh giọng OmniVoice,
căn WAV, trộn, ghép MP4 đều PASS. Đỉnh CUDA allocated khoảng3.67GiB;
elapsed phần load/inference ghi trong worker là25.844s, không gồm toàn bộ startup/import/hash.
Không suy ra tốc độ hoặc chất lượng cho mọi clip từ mẫu này.

FFmpeg integration dùng sine tổng hợp để đo phần nguồn giảm đúng mức,
kiểm video origin2s, sample count, raw refs, lỗi/hủy và chặn audio quá dài.
Qt offscreen kiểm nút/gain/progress/output/cancel; chưa nghiệm thu native dialog bằng người dùng.
Chưa chấm nghe toàn video phim, tên riêng/số hoặc nhiều giọng.

```powershell
& ./.venv-ui/Scripts/python.exe scripts/check_dubbing_stage.py
# Opt-in chạy lại model thật (không gọi 9Router):
& ./.venv-ui/Scripts/python.exe scripts/check_dubbing_real.py
```
