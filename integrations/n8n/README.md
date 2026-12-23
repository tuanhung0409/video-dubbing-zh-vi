# Tích hợp n8n

n8n điều phối pipeline lồng tiếng qua [Job API](../../docs/job-api.md). Người dùng gửi video qua form hoặc tải lên một thư mục Google Drive, nhận tin nhắn khi cần duyệt bản dịch hoặc khi video xong, và bấm link để duyệt, huỷ, chạy lại hay tải file. Lỗi tạm thời được tự thử lại, còn lỗi của chính workflow và lúc API ngừng hoạt động đều có cảnh báo.

```mermaid
flowchart LR
    U([Người dùng]) -->|form| W1[1 · Nhận video]
    U -->|tải lên thư mục| GD[(Google Drive)]
    GD -->|dò mỗi giờ| W5[5 · Nhận video từ Drive]
    W1 -->|POST /jobs/upload| API[(Job API<br/>GPU, Windows)]
    W5 -->|POST /jobs/upload| API
    API -->|callback| W2[2 · Xử lý sự kiện]
    W2 -->|chờ duyệt / xong / lỗi| TG([Telegram])
    W2 -->|lỗi tạm thời: chờ 60 s| API
    TG -->|link duyệt · huỷ · chạy lại · tải| W3[3 · Duyệt và tải file]
    W3 --> API
    W4[4 · Giám sát 5 phút/lần] -->|GET /health| API
    W4 --> TG
    W0[0 · Báo lỗi workflow] --> TG
```

| Workflow | Kích hoạt | Việc làm |
|---|---|---|
| **0 · Báo lỗi workflow** | Error Trigger | Workflow 1–4 lỗi ở node nào thì báo tên node, thông điệp lỗi và link tới lần chạy |
| **1 · Nhận video từ form** | Form `/form/dubbing-submit` | Upload video kèm tuỳ chọn duyệt bản dịch → tạo job, gắn `callback_url` có token → hiển thị mã job, hoặc báo video trùng hay API lỗi |
| **2 · Xử lý sự kiện job** | Webhook `POST /webhook/dubbing-events` | Kiểm token rồi rẽ nhánh theo sự kiện: **chờ duyệt** (lấy `translation.json`, gửi 6 câu đầu kèm link duyệt), **xong** (thời gian từng bước, số ký tự, link tải), **lỗi tạm thời** (chờ 60 s rồi `retry`, tối đa 3 lần), **lỗi hẳn / huỷ** (báo mã lỗi và link chạy lại) |
| **3 · Duyệt job và tải file** | Webhook `GET /webhook/dubbing-review`, `GET /webhook/dubbing-file` | Link trong tin nhắn: `approve` / `cancel` / `retry`, và tải `dubbed_video.mp4`, `subtitle_vi.srt`, … qua n8n để người dùng không cần API key |
| **4 · Giám sát Job API** | Mỗi 5 phút | Gọi `GET /health`, chỉ báo khi trạng thái **đổi** (hỏng → báo các mục lỗi; khỏi → báo đã sẵn sàng), không gửi trùng lặp mỗi 5 phút |
| **5 · Nhận video từ Google Drive** *(tuỳ chọn)* | Mỗi giờ (phút 0) | Đọc mốc thời gian đã lưu → tìm file trong thư mục `GDRIVE_FOLDER_ID` tạo sau mốc → lưu mốc mới → tải video về → tạo job như form (duyệt bản dịch theo `GDRIVE_PAUSE_AFTER_TRANSLATION`) → báo mã job, video trùng hoặc lỗi. Lỗi tạm thời thì thử lại ở các lần dò sau, tối đa 3 lần. Xem [Google Drive](#google-drive-tuỳ-chọn) |

Không cấu hình Telegram thì tin nhắn vẫn nằm trong lịch sử chạy (Executions) của n8n.

## Chạy

Cần: Docker Desktop, Job API đã cài theo [docs/job-api.md](../../docs/job-api.md).

1. Thêm vào `.env` ở gốc repo (cho Job API):

   ```dotenv
   JOB_API_KEY=<chuỗi ngẫu nhiên ≥16 ký tự>
   JOB_API_CALLBACK_PREFIX=http://localhost:5678/webhook/
   ```

2. Tạo `.env` cho n8n:

   ```powershell
   cd integrations/n8n
   Copy-Item .env.example .env
   # điền JOB_API_KEY (giống bước 1) và N8N_CALLBACK_TOKEN (chuỗi ngẫu nhiên ≥32 ký tự)
   ```

3. Chạy API và n8n, rồi import workflow:

   ```powershell
   ..\..\.venv-api\Scripts\python -m tool_translate.api   # cửa sổ riêng
   docker compose up -d
   .\import-workflows.ps1
   ```

4. Mở form `http://localhost:5678/form/dubbing-submit`. Giao diện quản trị ở `http://localhost:5678`; lần đầu vào n8n sẽ yêu cầu tạo tài khoản owner.

**Telegram (tuỳ chọn):** tạo bot với @BotFather, lấy `chat_id` bằng cách nhắn cho bot rồi mở `https://api.telegram.org/bot<TOKEN>/getUpdates`. Điền `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` vào `.env` rồi chạy `docker compose up -d`.

### Google Drive (tuỳ chọn)

Workflow 5 nhận video mới trong một thư mục Drive thay cho form: ai có quyền ghi vào thư mục chỉ cần tải video lên.

1. **Tạo OAuth client** trên [Google Cloud Console](https://console.cloud.google.com/):
   - Tạo project, bật **Google Drive API**.
   - **OAuth consent screen**: loại *External*, thêm tài khoản Google của bạn vào *Test users*.
   - **Credentials → Create credentials → OAuth client ID**, loại *Web application*, Authorized redirect URI `http://localhost:5678/rest/oauth2-credential/callback` (đổi host nếu dùng `N8N_PUBLIC_URL` khác).
2. **Tạo credential trong n8n**: *Credentials → Add credential → Google Drive OAuth2 API*, đặt tên **đúng** `Google Drive · lồng tiếng`, dán Client ID và Client Secret, bấm *Sign in with Google*. Workflow tìm credential theo tên này, nên import lại không làm mất liên kết.
3. **Chọn thư mục**: mở thư mục trên Drive, lấy phần sau `/folders/` trong link, điền vào `GDRIVE_FOLDER_ID` trong `integrations/n8n/.env`. Muốn lồng tiếng luôn không chờ duyệt thì đặt `GDRIVE_PAUSE_AFTER_TRANSLATION=false`.
4. `docker compose up -d` (nạp lại `.env`) rồi `.\import-workflows.ps1`. Script chỉ publish workflow 5 khi đã có `GDRIVE_FOLDER_ID` và credential; thiếu thì cảnh báo, các workflow khác vẫn chạy.

**Cách biết file nào mới:** workflow lưu hai thứ trong static data của nó (database n8n):

- `lastChecked`: mốc thời gian lần dò trước. Mỗi giờ, node *Đọc mốc thời gian* tìm file có `createdTime` trong khoảng (mốc cũ, bây giờ]; node *Chọn file cần xử lý* chỉ ghi mốc mới **sau khi** Drive trả danh sách thành công. Drive lỗi thì mốc giữ nguyên và lần sau dò lại cả khoảng, nên không sót file. Lần chạy đầu chưa có mốc thì lấy file tạo trong 1 giờ vừa qua.
- `pending`: hàng chờ file đã chọn nhưng chưa gửi được sang Job API. File được ghi vào hàng chờ trước khi tải về và xoá khi API nhận (hoặc từ chối hẳn, HTTP 4xx). Tải từ Drive lỗi, API không chạy, 5xx hay 429 thì để lại, lần dò sau thử tiếp; quá 3 lần thì bỏ và báo.

Mốc và hàng chờ được giữ khi khởi động lại n8n và khi chạy lại `import-workflows.ps1`. Xem hoặc sửa tay được trong n8n qua export workflow (trường `staticData`). Video được nhận chậm nhất khoảng 1 giờ sau khi tải lên; muốn chạy ngay thì gửi qua form.

Đã chạy thử trên n8n 3.5.4 với Drive và Job API giả (12/2026): file mới, ảnh bị bỏ qua, video quá lớn, tải lỗi 404 (thử 3 lần rồi bỏ), API 503 (gửi lại thành công ở giờ sau), API từ chối 422, thư mục trống, Drive lỗi khi tìm (mốc giữ nguyên, lần sau nhận đủ file).

Giới hạn cần biết:

- Xoá workflow trong n8n rồi import lại thì mất mốc và hàng chờ; lần chạy sau chỉ nhận file của 1 giờ gần nhất.
- Chỉ dò ngay trong thư mục đó, không dò thư mục con. File **chuyển** từ thư mục khác vào giữ ngày tạo cũ nên không được nhận: hãy tải lên hoặc tạo bản sao.
- Lỗi trong lúc lồng tiếng (sau khi API đã nhận) vẫn do workflow 2 tự retry như video từ form.
- Video quá 180 giây vẫn được gửi đi, rồi API từ chối ở bước ASR (`ASR_DURATION_LIMIT`) và workflow 2 báo lỗi.
- Consent screen ở trạng thái *Testing* thì Google thu hồi token sau 7 ngày: workflow 0 sẽ báo lỗi credential, lúc đó mở credential và *Sign in with Google* lại (hoặc publish app để token không hết hạn).
- Ai có quyền ghi vào thư mục là chạy được GPU: chỉ chia sẻ thư mục cho người tin cậy.

**Sửa workflow:** sửa trên giao diện rồi export bằng `docker compose exec n8n n8n export:workflow --id=<id> --output=/tmp/w.json` để đưa vào `workflows/`. `import-workflows.ps1` ghi đè cả chỉnh sửa trên giao diện.

## Bảo mật

- n8n chỉ mở cổng trên `127.0.0.1`. Job API giữ `JOB_API_HOST=127.0.0.1`, vì container vẫn gọi được qua `host.docker.internal`.
- `JOB_API_KEY` nằm trong `.env` (không commit); người dùng cuối không cần key vì n8n gọi API thay họ.
- Callback, link duyệt và link tải đều cần `N8N_CALLBACK_TOKEN`. Callback sai token bị bỏ qua, link sai token trả 403. API chỉ nhận `callback_url` bắt đầu bằng `JOB_API_CALLBACK_PREFIX`.
- Link tải chỉ nhận mã job dạng UUID và tên file trong danh sách cho phép, nên không đọc được file tuỳ ý.
- Tin nhắn chứa link có token: chỉ gửi vào chat riêng. Muốn mở link từ điện thoại thì phải đưa n8n ra ngoài qua HTTPS, đặt `N8N_PUBLIC_URL`, và bật xác thực cho form (Form Trigger hỗ trợ Basic Auth).

## Kết quả chạy thử (09/12/2026)

Chạy trên máy dev: Windows 11, RTX 6 GB, RAM 16 GB, n8n 3.5.4.

| Kịch bản | Kết quả |
|---|---|
| Clip 30 s, bật duyệt bản dịch | Lần 1 và 2 lỗi `MEDIA_TIMEOUT` vì máy thiếu RAM; workflow 2 tự chờ 60 s rồi gọi `retry`. Lần 3 qua ASR (151 s) và dịch (22 s, 16 câu), rồi dừng chờ duyệt. Bấm link duyệt thì lồng tiếng (236 s), tin "xong" có link tải; video tải về là h264 + aac, dài 30,0 s |
| Gửi lại cùng video | Form báo "đã được lồng tiếng", không tạo job mới |
| Link tải video 155,9 s qua n8n | 25,6 MB, giống từng byte với file của API |
| Link sai token / tên file lạ / job không có | 403 / 403 / 404 |
| Duyệt job đã xong | Trang báo lỗi 409 từ API: job không ở trạng thái chờ duyệt |
| Callback thiếu dữ liệu | Workflow 0 báo lỗi kèm tên node và link tới lần chạy |

**Lưu ý RAM:** Docker Desktop chạy trong máy ảo WSL2 và có thể giữ vài GB RAM. Trên máy 16 GB đang mở nhiều ứng dụng, phần đó đủ làm bước ASR thiếu RAM và bị timeout. n8n chỉ cần khoảng 450 MB, nên có thể giới hạn máy ảo trong `%UserProfile%\.wslconfig` (ảnh hưởng mọi distro WSL):

```ini
[wsl2]
memory=3GB
[experimental]
autoMemoryReclaim=dropCache
```

Cách khác là chạy n8n trực tiếp trên Windows (`npx n8n`) với các biến môi trường như trong `docker-compose.yml`, và đặt `JOB_API_URL=http://127.0.0.1:8765`.
