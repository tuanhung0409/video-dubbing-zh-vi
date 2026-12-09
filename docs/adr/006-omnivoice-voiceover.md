# ADR006 — OmniVoice thuyết minh Việt với tiếng gốc nhỏ hơn

- Ngày: 22/10/2026.
- Phạm vi: milestone audio/video tiếp theo sau ASR và dịch JSON.
- Căn cứ: người dùng chọn OmniVoice, yêu cầu chưa tách lời Trung, hạ tiếng gốc và
  đưa lời Việt lên rõ hơn; cần cả file âm thanh lẫn video đầu ra.

Yêu cầu này thay chính sách dub-only tại mục 2.8/Background audio của ADR001 cho
milestone hiện tại. Không gọi kết quả là đã loại lời Trung: âm thanh nguồn vẫn còn,
giảm gain mặc định -18dB, bao gồm cả nhạc/hiệu ứng. Lời Việt được cân RMS có giới hạn
peak, trộn vào stereo 48kHz, limiter và encode AAC khi ghép MP4.

Chọn engine OmniVoice 0.2.1 với checkpoint tiếng Việt `kjanh/KhanhTTS-OmniVoice`;
download revision/checksum lưu trong manifest model local. Cài `.venv-tts` độc lập,
không đổi `.venv-asr` hoặc `.venv-ui`. ASR/TTS dùng chung khóa job, một worker GPU
tại một thời điểm. Không tự fallback sang VieNeu/CPU.

Mặc định tạo một mẫu giọng tổng hợp rồi dùng làm reference chung cho các đơn vị đọc;
không clone giọng diễn viên. Có thể cấu hình reference WAV + transcript riêng.
Chưa khẳng định giới tính/vùng miền/chất lượng của giọng trước khi người dùng nghe kiểm.

Gom cụm ngắn thành đơn vị đọc, ghi danh sách ID gốc. Cho dùng tối đa 500ms silence
sau cụm cuối nhưng không chồng đơn vị kế tiếp. Timestamp ASR gốc giữ nguyên trong
JSON; timeline thuyết minh có mapping riêng trong manifest.

OmniVoice được yêu cầu sinh theo thời lượng đích. Đây là conditioning của model,
không chứng minh phát âm đủ chữ hoặc tốc độ tự nhiên. Đo WAV thật, xử lý atempo tối đa
1.25 nếu cần; không cắt speech để vừa slot. Không fit thì chặn output hoàn chỉnh,
giữ raw và manifest trong thư mục .partial để kiểm.

Output: `vietnamese_audio.wav` (chỉ Việt), `mixed_audio.wav` (Việt + gốc nhỏ),
`dubbed_video.mp4`, translation JSON/raw ASR, TTS raw/aligned và manifest.
Mỗi lượt dùng UUID riêng, publish bằng rename thư mục sau kiểm tra; lỗi/hủy không
công bố thư mục hoàn chỉnh. Status needs_review không thay nghiệm thu chất lượng/G0.

Tham chiếu: [KhanhTTS](https://huggingface.co/kjanh/KhanhTTS-OmniVoice),
[OmniVoice](https://github.com/k2-fsa/OmniVoice).
