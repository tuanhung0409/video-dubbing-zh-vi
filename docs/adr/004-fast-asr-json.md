# ADR004 — Ưu tiên đường ngắn Video → ASR → JSON

Ngày: 11/10/2026. Trạng thái: ACCEPTED về kế hoạch theo yêu cầu người dùng muốn nhảy cóc tới ASR/JSON càng nhanh càng tốt.
Không là nghiệm thu triển khai hoặc chất lượng.

## Quyết định

Giữ architecture/venv/timing/contracts của ADR001–003. Ưu tiên [kế hoạch nhanh](../../KE_HOACH_ASR_NHANH.md)
với ba checkpoint: media/import/extract → worker/ASR/snapshot CLI → UI xem/lưu JSON.
Nhóm dispatch nhiều phần task đã có; không tạo ID mới hoặc tự đổi status. Khi có xung đột thứ tự,
kế hoạch nhanh có ưu tiên cho mốc demo hiện tại; lịch81 lượt vẫn là backlog phạm vi đầy đủ để hoàn thiện sau.

Prerequisites cho đường nhanh là phần cần dùng đã có evidence, thay vì đòi mọi parent DONE.
Giữ runner/cancel/offset/hash/revision/atomic output/readiness; không coi các invariant đó là tùy chọn.
Dời full project persistence/backup/migration/locking/cache/editor/player/relink/resume/rotating diagnostics.
Luồng một video read-only dùng workspace riêng từng job, không reuse cache/project và không cho đổi nguồn khi chạy.
T038-A chỉ dùng phần atomic writing/hash guards từ T011/T013; full repositories/cache không chặn milestone.
T048-A UI Save JSON chức năng được tích hợp sớm, không đòi T047-A full project Save/Open ở milestone này.
**Đây là exception cho milestone demo; full task/lượt gốc vẫn giữ DoD/dependency nghiệm thu đầy đủ.**

## Giới hạn và hệ quả

MP4 trước, container khác sau; target ≤5 phút còn provisional tới đo thật.
Technical T002 dùng được, verified reference/natural3/5 phút/G0 còn chưa đạt.
Không thêm fake sentence timing/CPU fallback/API/TTS/SRT. JSON UTF-8/status/warnings/timing VAD đúng contract;
no_speech empty khác completed transcript, needs_review không che quality warnings.
Không quảng cáo hoàn thành T048-A/parent hay G0 chỉ vì ba checkpoint chạy được;
report milestone riêng + report/status từng task phần còn thiếu.
Sau demo quay lại hoàn thiện T011/T013/T012/T046-A/T047-A/T042-A/T049-A và các DoD chưa đủ,
rồi các stage dịch/TTS theo backlog. Không loại task/cổng/phạm vi cuối.

## Validation kế hoạch

Đối chiếu code/report T002/T006-A/T007/T008/T009 và scope task gốc.
Lượt1 không gọi model; lượt2 phụ thuộc media/offset/hash lượt1; lượt3 phụ thuộc validated worker/snapshot lượt2.
Không phụ thuộc TTS/key/live API hoặc project relink để demo Save JSON.
Chỉ review tài liệu trong lượt lập kế hoạch; không chạy model/tests code hoặc tạo UI capability.

## Policy technical lượt2 — 11/10/2026

Evidence thật: CLI156s/12regions/6windows,
raw→integer source ms, silence/offset/repeat/cancel/owned tree PASS; UI Save chưa làm.
Demo admission180s (natural max đã đo156s), window/region30s, queue1, worker180s;
RAM admission2500MiB/GPU free2GiB; acceptance RSS4500MiB/CUDA allocated2GiB, không là OS hard cap.
RSS cuối≈3.83GiB; cold load biến động/RAM thấp đã quan sát, budget cuối ở T005/T019-B/T053.
VAD cache mới từng cửa sổ không overlap: số vùng/text có thể khác spike full-wave; needs_review biên chunk,
không silently dedup theo text/ghép timing câu. Immutable canonical snapshot tái dùng domain/serializer,
refs relative/checksum trong bundle; source/private request/diagnostics tách riêng.
Lượt3 phải giữ refs hợp lệ khi Save, một source/revision/payload; chưa nghiệm thu task/G0/full pipeline.

## Integration lượt3 — 11/10/2026

Milestone ASR→JSON PASS: Qt+model thật/Save exact immutable payload, no_speech/cancel/repeat/write failure.
Raw refs mới raw/<job UUID>/chunk-*.json để hai exports cùng thư mục không collision.
Schema v1 đọc raw layout cũ; Save GUI không sửa payload sau khi hiển thị, legacy export yêu cầu rerun mới.
Source hash Browse truyền expected fingerprint; reprobe/service guard và UI revision/track/source guard trước publish.
Raw staging/checksum/fsync/rename rồi JSON atomic replace cuối. Lỗi commit có thể để raw hoàn chỉnh chưa tham chiếu;
không báo saved/không xóa raw có thể đã được JSON khác tham chiếu. Không chép media/private requests.
Budget/cap giữ lượt2. Đã gặp cold load timeout180s (không publish); lần sau E2E thật PASS,
không cam kết mọi load dưới timeout. Native OS manual/disk-full/quality chưa nghiệm thu.
T048-A/full parent/full deps T047-A còn IN_PROGRESS; không đóng G0/các cổng hoặc tự làm task kế tiếp.

## Điều chỉnh output sau milestone —11/10/2026

Theo yêu cầu mới, [ADR005](005-subtitle-ctc-timing.md) thay timing_source output mới thành sensevoice_ctc/cue ngắn.
Milestone/report lượt1–3 là lịch sử VAD-only giữ nguyên; policy/schema/evidence mới riêng reports/ASR_TIMING.
Vẫn không là G0/full-task PASS; không xuất SRT/dịch/TTS trong scope này.
