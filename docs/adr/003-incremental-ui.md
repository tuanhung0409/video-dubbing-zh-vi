# ADR 003 — Tích hợp giao diện theo từng giai đoạn

Ngày: 08/10/2026. Trạng thái: ACCEPTED theo yêu cầu trực tiếp của người dùng: làm từng giai đoạn và tích hợp vào giao diện để thấy kết quả ngay. Đây là quyết định thứ tự/phạm vi các lượt phát triển, không là nghiệm thu G0 hay thay chất lượng MVP.

## Quyết định

Giữ Windows/Python/PySide6 desktop → application services → worker process. Không dựng web upload/FastAPI để chọn video: dùng native file picker, xem JSON và Save JSON local. T002/preview.html vẫn là artifact review, không là app sản phẩm.

Phát triển theo luồng: **ASR/JSON → dịch → TTS raw → timing/export**. UI từng stage được nối ngay khi service đủ điều kiện; dùng chung schema, snapshot, IDs, revision, errors, worker và project. Không tạo các demo riêng rồi viết lại app; CLI kiểm cùng services độc lập với Qt.

- Nền tảng: T006-A → schema/state/config/media runner/worker ASR/probe → T043-A cửa sổ thật.
- ASR: normalize/bounded processing/readiness/JSON/pipeline ASR → T044-A/T045-A/T046-A/T047-A/T048-A để chọn video, chạy, xem/nghe gốc và lưu JSON; retry/log ASR ngay sau đó.
- Dịch: Gemini trước, use case + UI progress + text editor; OpenRouter bổ sung sau demo Gemini, vẫn trong scope trước nghiệm thu full translation.
- TTS: spike T003/T004 → worker/preset/adapter/cache → UI settings, tạo giọng raw, nghe raw và duration thật. Chưa gọi raw là aligned.
- Bổ sung fixture/verified annotation và chốt G0/T006-B/T019-B; không dùng transcript model làm gold.
- Timing/export: aligned playback, WAV/video, full editor/save/recovery/output readiness. T037/SRT tích hợp tại đây; giai đoạn ASR đầu giữ JSON theo xác nhận “tạm thời giữ nguyên json”. Không cần LLM để serialize JSON/SRT; chưa thêm sentence alignment giả.
- Kiểm tổng hợp/chất lượng/performance/đóng gói T050–T055 giữ nguyên; sau MVP tùy chọn, T060 CANCELLED.

## Lượt và trạng thái

Giữ 61 ID task; 60 còn hiệu lực gồm T001 đã DONE. Lịch mới có 81 lượt sau baseline, do chia một số task A/B/C/D. Hậu tố không là task ID mới. Phụ thuộc từng lượt được ghi rõ trong TASKS.md; báo cáo phần A/B trong reports/<parent>/REPORT.md.

Parent chỉ DONE khi tất cả lượt và toàn Definition of Done gốc đạt. Không đánh dấu task DONE vì viewer hoặc một nút đã chạy. Trạng thái T001/T002/T005/T060 hiện tại không đổi. Kiểm code/artifact/evidence chứ không chỉ nhãn task.

T002:technical là bằng chứng CUDA/model/raw/timing đã chạy trong report T002; **không** là T002 DONE, transcript verified, sentence timing hay G0 PASS. T006-A và adapters demo được dùng phần này. Phần còn thiếu của T002 vẫn phải hoàn tất khi có verified reference/corpus trước nghiệm thu G0.

## Cổng và giới hạn demo

G0 là cổng nghiệm thu khả thi; không còn là khóa bắt đầu mọi công việc UI/nền tảng. User cho phép phát triển demo trước G0 theo prerequisites kỹ thuật của lượt, explicit limits và warnings. Demo phải dùng model/dữ liệu thật; unsupported/error/no_speech thể hiện đúng, controls chưa có disabled/hidden. Missing API key chỉ chặn dịch, không chặn chọn video/ASR.

G1/G2/G3 vẫn không được đóng trước G0. G1 nghiệm thu foundation/media/bounded ASR; G2 kiểm services/CLI end-to-end dù UI stage đã có; G3 kiểm desktop tổng hợp. G4/release đòi đủ mọi task/cổng. Thiếu reference hoặc live API/model input không được giả PASS.

Giữ atomic save, source hashes, ms timeline, revision/invalidation, cancellation và một heavy GPU pipeline. T002 đã quan sát áp lực RAM lúc load; T029-A/T019-A phải đo và ghi budget/limits provisional, không hứa video mọi độ dài/CPU. T019-B/T005/T053 chốt từ corpus 3/5 phút thật. Không load ASR và TTS đồng thời để giả đủ tài nguyên.

## Môi trường

User cấm global: mọi cài/chạy trong venv dự án. UI/core và ASR có thể dùng env riêng ngay ở T006-A để không cần chờ TTS. T003 xác minh TTS; T005 quyết định shared/separate production; T006-B pin môi trường cuối và kiểm cài sạch. T029-A dùng policy ASR từ ADR 001/002, không phụ thuộc T003 chưa chạy; T029-B bổ sung handoff/lifecycle TTS sau spike thật.

## Kiểm chứng lịch

Đã đối chiếu coverage 60 ID còn hiệu lực (T001 baseline; T060 excluded), từng dependency theo lịch và phần cuối của mỗi parent. Lịch/prompt và TASKS.md/đặc tả cập nhật đồng bộ; report ở reports/REPLAN_UI/REPORT.md. Không triển khai code app hoặc tự bắt đầu T006-A trong lượt sắp xếp này.

Tham chiếu: [thứ tự/prompt](../../THU_TU_VA_PROMPT.md), [backlog](../../TASKS.md), [đặc tả](../../KE_HOACH_PHAT_TRIEN.md), [ADR 001](./001-mvp.md), [ADR 002](./002-asr-timing-source.md).

## Điều chỉnh ưu tiên ngày 11/10/2026

[ADR004](./004-fast-asr-json.md) và [kế hoạch ASR nhanh](../../KE_HOACH_ASR_NHANH.md) ưu tiên ba checkpoint để sớm có Video → ASR → JSON; các phần project/player/resume đầy đủ được dời sau mốc demo. Architecture/DoD/cổng vẫn giữ như ADR này; lịch81 lượt là backlog đầy đủ, không là khóa thứ tự tới demo.
