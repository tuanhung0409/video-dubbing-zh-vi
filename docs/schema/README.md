# Schema dữ liệu v1 — T007

Domain contracts dùng Pydantic 2.11.7, strict=True, extra=forbid. Schema JSON Draft 2020-12 sinh từ models; không viết một schema độc lập khác. Domain không import Qt/torch/funasr, không đọc file audio hoặc gọi API.

## Dùng và xem kết quả

~~~powershell
& ./.venv-ui/Scripts/python.exe -m tool_translate --validate-schema docs/schema/examples/valid/project-asr.json
& ./.venv-ui/Scripts/python.exe -m tool_translate --validate-schema docs/schema/examples/invalid/duplicate-id.json
# Đổi loại tài liệu khi không phải Project:
& ./.venv-ui/Scripts/python.exe -m tool_translate --schema-kind segment --validate-schema docs/schema/examples/valid/segment.json
& ./.venv-ui/Scripts/python.exe -m tool_translate
~~~

CLI trả exit 0 + VALID hoặc exit 2 + INVALID/codes. Output UTF-8, không mất chữ Trung/Việt. Trên app: chọn loại trong combo, bấm **Kiểm tra file schema JSON (T007)** rồi chọn example tương ứng. Dialog chỉ xác nhận cấu trúc; không mở/lưu project, xác minh media hay chạy model. Không thử đưa raw summary T002 vào Project rồi tự migrate.

Examples ở examples/manifest.json là dữ liệu **tổng hợp cho kiểm contract**, gồm 9 valid và 12 invalid. Text, fingerprint, voice, model revision và metadata audio trong examples không là ground truth, không phải file thực hay phép đo/model đã chạy. Raw thật T002 giữ nguyên.

## Quy định chung

- schema_version=1 là integer bắt buộc ở Project, Segment, các Artifact, TimingResult, Job và ExportManifest. Version thiếu/null/bool/float/string hoặc khác 1 bị từ chối SCHEMA_VERSION; chưa migration, chưa tự mở rồi lưu đè version tương lai. Migration/lưu ở T013/T011.
- ID: chuỗi UUID canonical chữ thường, độc lập order; revision/order/index là integer không âm. Không đổi ID khi sort, không tự gán ID từ vị trí dòng. Schema chỉ kiểm cú pháp/duplicate, không tạo ID mới.
- Ms là integer; không ép 123.0 hoặc chuỗi sang integer. Các integer không âm/dương giới hạn <=2^53-1 để JSON clients giữ chính xác; signed audio PTS offset riêng không dùng làm segment timestamp.
- Khoảng nguồn [start_ms,end_ms), start>=0, end>start, trong duration video. original_duration_ms phải bằng end-start. Kế cận end==start hợp lệ; overlap bị từ chối INTERVAL_OVERLAP, cần giữ raw và review ở bước normalize; không dịch/chỉnh biên để làm đẹp.
- Null là chưa biết/chưa có, không 0 giả. Nullable fields vẫn phải xuất hiện trong JSON. original_text/translated_text/voice/timing/media attributes hỗ trợ null khi tương ứng chưa có. revision/order/start/progress/attempts=0 hợp lệ; sample_rate/frame count/duration=0 không hợp lệ.
- translated_text/origin và voice_id/revision phải null cùng nhau hoặc có cả hai. Bản sửa tay giữ origin=manual; schema không sửa text/revision hoặc invalidation. State machine/invalidation ở T008 và các use cases sau.
- Text không strip/normalize/dịch. original_text_raw và raw artifact references giữ dấu vết; original_text chuẩn hóa do adapter sau. timing_source v1 chỉ vad_region/manual_verified; không cam kết sentence alignment.
- Timestamps ISO 8601 có timezone; updated_at>=created_at. Hash/checksum SHA256 64 ký tự hex thường chỉ được kiểm hình thức; kiểm hash file thật thuộc storage/adapter.
- Source video source_path có thể external/absolute. **Artifact/checkpoint/export** path dùng slash relative canonical, không absolute/drive/UNC, backslash, .., ADS/control/device-name/trailing dot/space; tên Trung/Việt và space nội bộ hợp lệ. Đây là kiểm lexical, không thay kiểm symlink/quyền/path containment của storage.
- Strict schema chỉ nhận fields đã quy định; ProjectSettings không có API key. Generation settings là JSON metadata của TTS; không lưu secret/reference nội dung trái quyền. Quản lý/redact secret chính ở T009/adapter, không suy ra validator có thể nhận diện mọi secret text.
- Model frozen ở thuộc tính, container con vẫn có thể mutable. serialize_document revalidate toàn snapshot; không dùng model_construct/model_copy(update=...) làm đường nhập dữ liệu tin cậy. Mọi ranh giới nhập dùng parse_document.

## Các models

| Model / CLI kind | Hợp đồng chính |
|---|---|
| Project / project | Project/source/settings/segments/artifact registry; duplicate IDs/order, timeline/overlap, stream/ref/owner/raw→aligned linkage |
| Segment / segment | ID/revision/order/interval/text nullable/timing source/status/warnings/artifact refs/timing nullable |
| TTSArtifact / tts_raw | Raw audio native rate (không đoán 24 kHz), model revision/generation settings; raw_duration_ms=audio.duration_ms |
| AlignedArtifact / aligned_audio | Artifact khác ID/path raw; tham chiếu raw TTS; 48 kHz mono; sample_count=(end_ms-start_ms)*48; slot phải trùng segment khi nằm trong Project |
| FileArtifact / file_artifact | asr_raw/extracted_audio/preview; extracted_audio bắt buộc AudioMetadata |
| TimingResult / timing | required_speed=raw_duration/slot; applied_speed riêng; duration không vượt slot. Blocked có applied/aligned/padding=null, không output giả; kết quả finished cần cả ba |
| Job / job | Job/input revision/stage/checkpoint paths/task-state map/attempts/progress 0..1/cancel/error nullable. Chỉ shape, không transition hoặc completed-readiness |
| ExportManifest / export | Snapshot revision/settings hash/checksums/omitted/duration/date; paths không trùng theo casefold hoặc vừa xuất vừa omitted. Chưa ghi/export file |

AudioMetadata: sample_count là số **frame mỗi channel**, không tổng scalar interleaved. Rate/count dương, channels 1 hoặc 2; duration_ms float hữu hạn =sample_count*1000/sample_rate (tolerance rel 1e-12/abs 1e-9 cho số float). Source timestamps vẫn integer. Timing required_speed dùng tolerance 1e-12 cho phép biểu diễn float; không làm tròn UI để ra policy. Không tính padding/stretch policy hoặc validate waveform ở T007.

## JSON Schema và runtime validation

Các file v1/*.schema.json kiểm shape/type/required/null/enum/range/extra/pattern. Quy tắc liên trường (end>start, duplicate IDs, duration theo frames, referential integrity, path lexical đầy đủ, timestamp order...) được kiểm bằng **parse_document**, không thể hiện đầy đủ bằng JSON Schema chuẩn. Extension x-runtime-validation nhắc giới hạn này. JSON Schema riêng PASS chưa đủ để nhận Project hợp lệ.

parse_document(kind,json) trả model hoặc SchemaError. Mỗi issue có code/location/message, không echo input values/context. Lỗi cấu trúc: SCHEMA_VALUE, SCHEMA_REQUIRED, SCHEMA_UNKNOWN_FIELD, SCHEMA_VERSION, DOCUMENT_KIND, JSON_INVALID, JSON_DUPLICATE_KEY, JSON_NONFINITE. Lỗi liên trường dùng mã riêng như INTERVAL_INVALID, INTERVAL_OUT_OF_BOUNDS, INTERVAL_OVERLAP, DUPLICATE_ID, DURATION_MISMATCH, PATH_RELATIVE, AUDIO_DURATION_MISMATCH, RAW_DURATION_MISMATCH, ALIGNED_FORMAT, ALIGNED_SAMPLE_COUNT, REQUIRED_SPEED_MISMATCH, TIMING_SLOT_MISMATCH, TIMING_RESULT_STATE, ARTIFACT_REFERENCE/OWNER, RAW_ARTIFACT_REFERENCE, STREAM_REFERENCE, TRANSLATION_NULLABILITY, VOICE_NULLABILITY, DUPLICATE_PATH. Sửa field/ref/schema đúng rồi validate lại; không tự sửa/bỏ dữ liệu để PASS. Đây chưa là error catalog/state machine pipeline T008.

## Tái lập

~~~powershell
& ./.venv-ui/Scripts/python.exe scripts/generate_schemas.py
& ./.venv-ui/Scripts/python.exe scripts/check_schema.py
~~~

Script kiểm schema/examples, unit/property/import core, Unicode CLI, lint/type/compile/pip và cửa sổ/dialog Windows thật. Qt smoke dùng path example programmatically, không fake model/live API; native picker cần kiểm thủ công nếu muốn review riêng thao tác chọn file. Evidence ở reports/T007.

Nguồn đối chiếu: [Pydantic strict mode](https://github.com/pydantic/pydantic/blob/v2.11.7/docs/concepts/strict_mode.md), [validators](https://github.com/pydantic/pydantic/blob/v2.11.7/docs/concepts/validators.md), [JSON Schema](https://github.com/pydantic/pydantic/blob/v2.11.7/docs/concepts/json_schema.md). Version chạy đã pin trong lock UI; ASR env/model lock không thay đổi.

## Bổ sung T008

Job v1 có stage_task_states/required_stages/warnings với defaults để đọc nonterminal legacy. Completed bị guard; execution kind dùng ExecutionSnapshot để kiểm authoritative work units/progress/warnings/error owner. Hiện có 9 schemas. Bảng state/progress/error tại [docs/workflow](../workflow/README.md). Các mô tả Job chỉ shape phía trên là baseline T007; T008 đã bổ sung guards/transition. serialize_document exclude_unset giữ roundtrip legacy, không tự ghi defaults.

## T009 — Cấu hình công khai

Thêm `app_config` vào registry/JSON schema/combo kiểm schema. ProjectSettings v1 thêm defaults timeout_seconds, concurrency, timing_policy; giữ round-trip của JSON cũ. Contract/Versioned tách sang contracts.py và re-export để giữ imports cũ. Mọi public document từ chối credential-shaped fields/known prefixes. Writer project/export phải dùng boundary `public_document_json` kiểm cả secret env; xem [configuration.md](../configuration.md).

## AsrSnapshot additive v1 — lượt2

Domain AsrSnapshot/AsrResources tái dùng Segment/FileArtifact, registry kind=asr_snapshot.
Schema/examples synthetic sinh bằng scripts/generate_asr_schema.py; report thật riêng tại
reports/ASR_JSON_FAST/stage2. Frozen canonical payload và fresh parse tránh mutate nested lists.
Refs kiểm existence/checksum khi publish bundle; parse schema riêng không chứng minh file tồn tại.
Metadata origin/offset/samples/resources additive, bản sớm v1 round-trip payload cũ.
[Hợp đồng và thao tác](../asr-stage2.md).

## Cue alignment additive v1 — ADR005

Segment thêm timing_source=sensevoice_ctc và alignment (CueAlignment/AlignedUnit), nullable cho JSON legacy.
CTC bắt buộc evidence khớp text và first/last lexical boundary; units có index/order/source bounds hợp lệ.
AsrSnapshot mới ghi subtitle_policy=ctc-cues-v2 và alignment_resolution_ms=60. Không là sai số đã đo.
JSON schemas đã regenerate từ model; JSON cũ vẫn round-trip exclude_unset, không tự đổi timing.
Fixture tests/fixtures/asr_ctc giữ timing CTC từ một response thật của model nhưng text đã thay bằng câu tự viết; không là gold transcript.

original_text_raw của cue CTC là phần text đã chia theo units; response rich/control tags đầy đủ nằm ở artifact asr_raw.
Không nhân toàn text30s vào từng cue. Source refs/checksum giữ nguyên để trace về response gốc.
