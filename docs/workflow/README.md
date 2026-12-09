# T008 — Trạng thái, tiến độ và lỗi

Triển khai: domain/workflow.py và domain/errors.py. Catalog từ code: [catalog.json](catalog.json). Domain không Qt/model/API. Application/workflow_review.py dùng dữ liệu tổng hợp để kiểm contract và chia sẻ cùng CLI/UI; không giả rằng ASR đã chạy.

## Job transitions

| Hiện tại | Có thể chuyển tới | Điều kiện |
|---|---|---|
| queued | running, cancelled | Có snapshot/plan hợp lệ; cancel pending chặn running |
| running | completed | Required units/stages succeeded; có segment; progress=1; không lỗi/cancel/cảnh báo chưa duyệt |
| running | needs_review | Chưa đủ output hợp lệ hoặc có cảnh báo; finalize chỉ khi không còn pending/running units |
| running | failed | Task con failed và error catalog đúng owner; change_unit lan lỗi lên job |
| running | cancelled | Sau yêu cầu hủy; T008 không tự dừng process |
| running | interrupted | Worker/process crash hoặc bị terminate; giữ snapshot công việc |
| completed, needs_review, failed, cancelled, interrupted | Không chuyển trên cùng job | Không re-open job terminal; resume tạo ID mới |

transition_job không tự tạo failure metadata. change_unit(...failed,error) ghi thất bại unit/stage/segment/job cùng snapshot mới, dừng dispatch mới. failed giữ error có stage/segment owner. Cancelled/interrupted giữ trạng thái unit chưa kết thúc để làm bằng chứng, không fake các unit succeeded/skipped.

request_cancel queued/running chỉ đánh yêu cầu: chặn start/dispatch/result/finalize mới. Caller worker xác nhận dừng rồi transition cancelled; nếu timeout/force termination có thể interrupted. T029/T044 thực hiện stop process/5 giây thực; T008 chưa nghiệm thu điều đó. Terminal không nhận late result; cancelled không chuyển running. Snapshots cũ không bị mutate bởi các API domain.

## Work unit, Stage và Segment

| State | Đích được phép |
|---|---|
| pending | running, skipped, stale |
| running | succeeded, failed, stale |
| succeeded | stale |
| failed | pending, stale |
| stale | pending |
| skipped | stale |

WorkUnit gồm stable id, stage, segment_id nullable, state, required. task_transition là guard chung cho công việc stage/segment; change_unit chỉ áp dụng trên running job không đang cancel. Failed unit cần resume job mới trước retry, dù low-level task transition hỗ trợ failed→pending. Stage/segment summaries **derive từ units**, không chỉnh độc lập: failed ưu tiên, rồi stale, running, pending; đã có công việc hoàn tất nhưng còn pending thì vẫn running; toàn skipped là skipped, succeeded+skipped là succeeded. Required skipped vẫn chặn completion bằng guard trên units/progress.

Plan cố định trong một snapshot, không tự đẻ thêm work để đổi progress. Có thể tạo plan mới qua job mới khi biết thêm công việc; giữ ID/revision nguồn. Không triển khai scheduling/worker/invalidation của các task sau.

## Progress và warnings

Progress = (succeeded units + skipped optional units) / tổng units, mỗi unit trọng số 1. Required skipped, pending/running/failed/stale không tính hoàn tất. Plan rỗng trả 0, không chia 0. Đây là tỷ lệ công việc, không ETA/video duration. Stage pending/running/time elapsed không tự cộng progress. Khi invalidation làm unit stale, progress có thể giảm đúng dữ liệu.

100% không đồng nghĩa completed. Pending warnings tạo needs_review ngay cả progress=1; UI vẫn hiển thị trạng thái/codes. NO_SPEECH, BLOCKED_TIMING, STALE_RESULT là blocking, không acknowledge để biến thành thành công. CHECK_FAST/CHECK_SHORT/VAD_REGION_REVIEW được acknowledge theo input_revision; vẫn giữ WarningInfo trong snapshot, chỉ bỏ khỏi danh sách pending job.warnings. Rev khác hoặc owner không tồn tại bị chặn.

Không có segment → NO_SPEECH/needs_review, không completed, kể cả đơn vị probe/media đã xong và progress=1. Schema Project/JSON rỗng vẫn có thể được lưu ở các task sau; không tạo dub im lặng rồi báo hoàn thành.

## Error catalog

Catalog pipeline và alignment ASR trong catalog.json, gồm message an toàn/retryable/recovery. make_error chỉ dùng text cố định và technical_detail=null; unknown code thành INTERNAL_ERROR, không echo exception/request/body/key. TransitionError chỉ có mã, không input snapshot. Dữ liệu nhập JSON dùng parse_document để có SchemaError an toàn. Không in raw Pydantic ValidationError/context/input trong luồng app.

Retryable: API_TIMEOUT/API_RATE_LIMIT/API_UNAVAILABLE. Non-retryable tự động: API_AUTH/API_PAYLOAD, input/media/model/device/OOM/worker/storage/internal. Non-retryable không cấm người dùng sửa nguyên nhân và tạo job mới. Retryable không là lệnh tự gọi mạng: hạn mức/backoff/Retry-After/provider opt-in thuộc T009/T021/T022/T042. Timeout có thể đã tính phí; không hứa exactly-once.

## Schema và resume

Job v1 bổ sung stage_task_states, required_stages, warnings (defaults rỗng để đọc legacy nonterminal JSON T007). serialize_document dùng exclude_unset để không tự thêm defaults vào roundtrip legacy. Job completed thiếu stage plan/segment/progress hoặc có failed/stale/cancel/error/warnings bị từ chối JOB_NOT_READY. Snapshot **ExecutionSnapshot**, CLI/schema kind execution, bắt buộc khớp aggregates/progress/warning revision/error owner; không tin bare Job có thể chứng minh toàn pipeline. Có 9 structural schemas sau T008; JSON Schema vẫn không thay validators liên trường.

resume_execution chỉ cho failed/cancelled/interrupted/needs_review, new_job_id khác ID cũ; giữ project/input_revision, link resumed_from, giữ warnings/revision. Reset mọi work unit về pending và bỏ checkpoints khỏi job mới; snapshot cũ vẫn giữ. Chưa reuse artifacts/checkpoints khi chưa verify checksum/config/revision (T042), không thực hiện crash discovery/storage migration (T011/T013). Completed phải tạo job mới qua use case khi sửa dữ liệu, không resume cùng job.

## Xem và kiểm chứng

~~~powershell
& ./.venv-ui/Scripts/python.exe -m tool_translate
& ./.venv-ui/Scripts/python.exe -m tool_translate --check-workflow
& ./.venv-ui/Scripts/python.exe scripts/check_workflow.py
~~~

Trong app bấm **Kiểm quy tắc trạng thái (T008)**: xem completed, warning needs_review/progress=1, cancelled restart bị chặn, resume queued ID mới và task-con failure failed. Show Details mở snapshot tổng hợp. Đây là kiểm contract, không chạy video/model/API hoặc worker cancellation thật. scripts/check_workflow.py ghi unit/property/core regression/CLI/Qt vào reports/T008, không overwrite report task trước.
