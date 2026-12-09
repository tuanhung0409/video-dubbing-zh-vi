# T009 — Cấu hình và API key

**Cập nhật 22/10/2026:** Luồng dịch 9Router đã đọc `.env` riêng theo yêu cầu người dùng.
Xem [cấu hình 9Router](./translation-9router.md). Chính sách env-only/không đọc `.env`
bên dưới mô tả cấu hình Gemini/OpenRouter T009; không áp dụng cho adapter 9Router mới.

Ngày: 10/10/2026. Chỉ cấu hình/readiness; không có request mạng, không xác minh model hoặc key thật.

## Dùng trên app

Mở bằng `& ./.venv-ui/Scripts/python.exe -m tool_translate`, bấm **Cấu hình ứng dụng (T009)**.
Chọn provider, nhập model ID (không nhập key), timeout và concurrency API, bấm Save.
Đóng/mở lại dialog hoặc app để kiểm dữ liệu đã lưu. Cancel không ghi file.
App lưu cấu hình công khai vào `config/app.json` (gitignored), relative với workspace được suy ra từ package;
không phụ thuộc thư mục PowerShell hiện tại. Không tự tạo file khi chỉ mở/xem. Xóa/đổi tên file sai để dùng defaults.
Không âm thầm bỏ qua file hỏng: dialog/CLI báo lỗi, không ghi đè cấu hình đó.

## Thiết lập key trong shell khởi chạy app

Không dán key vào code, chat, JSON, command history hoặc ô Model ID. Ví dụ PowerShell nhập ẩn:

```powershell
$env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Gemini API key' -AsSecureString)).Password
& ./.venv-ui/Scripts/python.exe -m tool_translate
```

OpenRouter dùng cùng cách với `OPENROUTER_API_KEY`. Khi xong, đóng shell hoặc dùng
`Remove-Item Env:GEMINI_API_KEY -ErrorAction SilentlyContinue`.
Key có hiệu lực với tiến trình con khởi chạy từ shell đó. App mở từ IDE trước khi đặt key cần đóng/mở lại từ shell;
restart trong một shell khác không tự có key. T009 chọn **env-only**, không lưu Windows Credential Manager,
không đọc .env và không thiết lập biến môi trường global/user bằng code.
Env không phải kho mã hóa; key cần có trong RAM khi adapter gửi request. Không ghi key hoặc prefix/hash key vào diagnostics.

`available` chỉ nghĩa có giá trị không rỗng, không whitespace/control; **không chứng minh xác thực/API/quota**.
Thiếu key/model chỉ chặn dịch, không chặn app hoặc ASR local. `CONFIG_KEY_MISSING` chỉ tên biến cần đặt;
`CONFIG_MODEL_MISSING` yêu cầu model ID sẽ kiểm chứng ở T021/T022. Không hardcode một model chưa đo.

## Schema, defaults và override

[Defaults công khai](../config/defaults.json), [schema v1](./schema/v1/app_config.schema.json).
AppConfig schema_version=1; từ chối field lạ/version không hỗ trợ, bool giả int, nonfinite, JSON duplicate keys.
Provider gemini mặc định, openrouter tùy chọn; model null. Timeout 60 s, giới hạn 1–600 s;
concurrency API 1, giới hạn 1–4. Đây là defaults vận hành ban đầu, chưa đo throughput hoặc rate limit.
Heavy worker concurrency khóa 1, tách với concurrency API; enforcement scheduler thuộc T029.

TimingPolicy: padding_below=0.85, stretch_until=1.15, maximum_speed=1.25,
shortening_rounds=2. Thứ tự threshold và giới hạn được validate; không cho ép speed >1.25 hoặc >2 vòng.
Ngưỡng theo ADR001, **chưa là quality đã nghiệm thu**; T005/T032–T034/T052 kiểm tiếp.
ProjectSettings vẫn khóa Preserve ON; helper tạo project mới mặc định auto speed ON, subtitles OFF,
split OFF để giữ JSON-first và chưa có alignment câu verified. Các task sau phải gate capability từng chức năng.

App defaults → snapshot ProjectSettings khi tạo project qua `project_settings_from_config`.
Đổi defaults app không làm đổi project đang có. Đổi settings project qua
`update_project_settings(project, settings, expected_revision)`: thay đổi thực tăng project revision đúng 1,
no-op giữ revision; stale expected_revision báo `PROJECT_REVISION_CONFLICT`.
Giữ nguyên IDs/timeline/manual text/raw artifacts; bỏ latest_job_id của revision cũ.
Artifacts vẫn có input_revision gốc; T013 sẽ quyết định invalidation/cache, T035 sẽ quyết định readiness;
không được dùng kết quả revision cũ như mới. Đây chưa là hệ lưu/mở project T011.
Thêm fields defaults vào schema v1 là additive; JSON T007 cũ round-trip không tự chèn fields chưa khai báo.

## Boundary bảo vệ secrets

Credential là đối tượng không JSON-serializable, repr/str luôn che; chỉ adapter HTTP tương lai được gọi reveal().
Không đưa Credential vào domain models, prompt, worker payload hay generation_settings.
parse_document/serialize_document từ chối credential-shaped fields ở mọi độ sâu và chuỗi có prefix key phổ biến.
Mọi writer project/export sau này **phải dùng** `application.config_service.public_document_json`:
revalidate schema và từ chối cả giá trị key env hiện tại (kể cả mã hóa URL) trong nội dung.
write_config dùng cùng boundary rồi temp+flush+fsync+replace; lỗi không ghi đè file cũ.
Đây không là bộ nhận diện mọi bí mật tùy ý trong nội dung người dùng; secrets phải đi kênh credential riêng.

Entrypoint gắn SafeFormatter cho log handlers hiện tại; che giá trị key env, các prefix phổ biến,
Bearer và key/token/authorization assignments, cả formatted traceback/stack.
Handlers thêm mới ở T049 phải dùng SafeFormatter; không dump locals, request headers/body hoặc environment.
CLI lỗi setup/config không echo raw exception; uncaught exception hook chỉ báo mã/thông điệp cố định.
SchemaError không chứa input values; không dùng str(Pydantic ValidationError) làm thông báo UI.

Lỗi cấu hình: CONFIG_INVALID (schema/value), CONFIG_READ (UTF-8/quyền), CONFIG_SIZE (>64 KiB),
CONFIG_WRITE (quyền/disk), CONFIG_SECRET_FORBIDDEN (credential trong public data),
CONFIG_MODEL_MISSING, CONFIG_KEY_MISSING, PROJECT_REVISION_CONFLICT. Sửa file/quyền hoặc nhập lại public settings;
thiếu key đặt env rồi restart. Không tự đổi provider hoặc gọi API để thử key.

## Kiểm tra tái lập

```powershell
& ./.venv-ui/Scripts/python.exe -m tool_translate --check-config
& ./.venv-ui/Scripts/python.exe scripts/check_config.py
```

--config PATH chọn file kiểm CLI; missing file trả defaults, malformed file exit 1 với mã lỗi.
CLI exit 0 nghĩa cấu hình đọc hợp lệ, không phải dịch ready/live PASS; đọc issues trong output.
Test dùng key giả và model contract, fixture schema tổng hợp; không đọc/ghi key thật hoặc chạy inference.
Bằng chứng: report. Live API, worker throttle, timing engine, full project persistence,
Windows credential backend và diagnostics rotation: NOT_RUN/ngoài T009.
