# Lượt1 — Chọn MP4 và tách audio

Ngày: 11/10/2026. Lượt1 kế hoạch ASR nhanh đạt; chưa chạy ASR hoặc export transcript JSON.

## Trên app

~~~powershell
& ./.venv-ui/Scripts/python.exe -m tool_translate
~~~

1. **Chọn video MP4…** chọn file local. Hash/probe chạy ở QThread; có thể Hủy và UI vẫn phản hồi.
2. Xem duration/resolution/codec. Nếu nhiều audio tracks, phải chọn rõ stream; không tự dùng track đầu.
3. **Tách WAV mono 16 kHz**. Khi chạy, Browse/track bị khóa; **Hủy thao tác media** chỉ dừng cây process thuộc thao tác.
4. Khi đã kiểm và commit xong, **Mở thư mục WAV đã tách** dẫn tới work/media/<job UUID>/.
   audio.wav phát được bằng trình phát WAV; metadata.json là metadata extraction, **không là transcript ASR**;
   probe.raw.json giữ response ffprobe local. Chạy lại tạo thư mục mới, không overwrite artifact trước.
5. Chạy ASR/Save JSON ASR đang disable; triển khai ở lượt2/3. Đổi nguồn/track clear artifact đang hiển thị,
   các thư mục completed đã tạo vẫn giữ trên disk. Đóng window khi busy yêu cầu cancel rồi đợi cleanup, không destroy QThread đang chạy.

Cần ffmpeg.exe/ffprobe.exe trên PATH. Máy này đang có FFmpeg8.0.1 tại D:/tools/ffmpeg-8.0.1-essentials_build/bin;
không cài dependency global trong lượt này. Thiếu binary lỗi MEDIA_BINARY_MISSING. Inventory thật.

## CLI chung application service

~~~powershell
& ./.venv-ui/Scripts/python.exe -m tool_translate --check-media-tools
& ./.venv-ui/Scripts/python.exe -m tool_translate --probe-media 'D:/videos/input.mp4'
& ./.venv-ui/Scripts/python.exe -m tool_translate --extract-media 'D:/videos/input.mp4'
# Nhiều tracks: xem probe, chỉ định stream index gốc:
& ./.venv-ui/Scripts/python.exe -m tool_translate --extract-media 'D:/videos/input.mp4' --audio-stream 1 --media-output 'work/media'
& ./.venv-ui/Scripts/python.exe scripts/check_media.py
~~~

CLI không mặc định chọn một track khi nhiều tracks; báo MEDIA_INPUT. --media-output dành riêng thư mục artifacts;
app mặc định work/media suy ra từ package root (không lệ thuộc cwd). Không là project Save/Open.

## Timeline/atomic/ownership

Probe lấy start_time/duration của video stream, fps rational rồi numeric, stream codec/rate/channels/audio offset;
unknown/nonfinite/nonpositive duration bị từ chối. Một video stream thực, audio phải có.
Public scope MP4 có duration ≤300s là **cap media**, chưa chứng minh model/GPU xử lý video5 phút.
Clip/source khác chưa thử phải giữ NOT_RUN; rotation/VFR/containers khác chưa nghiệm thu đầy đủ.

Decode -copyts giữ PTS, asetpts trừ video origin, aresample16k async=1:first_pts=0 pad/trim về video t=0;
apad/atrim giới hạn frames bằng ceil(video_duration_seconds×16000). Kiểm WAV PCM16/mono16k/no-compression,
readable complete frames và checksum. Zero timeline là thời gian phát VIDEO, không cộng audio offset lần nữa.
Duration WAV lấy số frames, không làm tròn video duration ms rồi mới tính samples.
Nguồn SHA256+size/mtime_ns/ctime_ns/inode trước/sau probe/extract; phát hiện nguồn đổi khi chạy thì không publish.
Metadata có source hash/job ID/revision0/stream/model-free extraction/artifact relative; input_revision0 cho lượt media read-only.
Full project settings revision/cache/invalidation thuộc T013 sau; không dùng dữ liệu nguồn cũ làm cache mới.

Temp .staging-UUID cùng filesystem, flush/fsync metadata/WAV, validate và source guard trước rename unique directory.
Failure/cancel chỉ xóa những file operation sở hữu; không recursive-delete path tùy ý và không thay thư mục completed cũ.
Fault injection commit/write/invalid WAV được kiểm; full ProjectRepository/backup/recovery chưa triển khai.

Runner dùng argv shell=False, timeout, stdout cap2MiB, stderr tail64KiB; stdout vượt cap bị từ chối,
stderr tail có flag truncation; lỗi diagnostic che key, không echo raw exception trong CLI/UI.
Windows Job Object KILL_ON_JOB_CLOSE + bootstrap đợi lệnh qua stdin: gắn ownership trước khi tạo FFmpeg,
không kill theo tên process/PID toàn hệ thống. Env API keys bị loại khỏi process media.
Cơ sở API: [Microsoft Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects).
Timestamp/filter tham khảo [FFmpeg command options](https://ffmpeg.org/ffmpeg.html),
[FFmpeg resampler](https://ffmpeg.org/ffmpeg-resampler.html), và local FFmpeg8.0.1/filter capability kiểm thật.

Các mã: MEDIA_INPUT, MEDIA_BINARY_MISSING, MEDIA_PROCESS_FAILED, MEDIA_TIMEOUT, MEDIA_CANCELLED,
MEDIA_OUTPUT_LIMIT, MEDIA_OWNERSHIP, MEDIA_SOURCE_CHANGED, MEDIA_WAV_INVALID, MEDIA_STORAGE.
Sửa source/track/PATH, giảm input, kiểm quyền/dung lượng hoặc chọn lại nguồn đã đổi rồi chạy lại;
không tự fallback CPU/provider/model hoặc xem partial là thành công.

## Bằng chứng và giới hạn

Report lượt1, checks,
marker/process/WAV, UI smoke.
Marker fixtures là technical signals, không transcript ground truth. MP4 negative-offset remux có edit list khiến
stream start_time được demux về0; marker -500ms vẫn được kiểm so expected. Không suy ra mọi edit-list/container đã đạt.
Smoke UI dùng picker Qt thật ở non-native mode để test có thể tái lập; production dùng native getOpenFileName.
Native OS dialog điều khiển bằng tay, audible listening, model inference/live API, natural3/5 quality: NOT_RUN trong lượt này.

Lượt2 chỉ bắt đầu khi media outputs/guard/checks còn hợp lệ: worker .venv-asr, bounded VAD/SenseVoice,
raw output và snapshot JSON; lượt1 không thực hiện bất kỳ bước inference nào.
