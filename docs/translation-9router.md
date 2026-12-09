# Dịch Trung → Việt qua 9Router

Luồng hiện có: MP4 → ASR local → Dịch Trung → Việt → xem hai ngôn ngữ → Save JSON.
Chỉ bấm **Dịch Trung → Việt** mới gửi transcript và vài câu ngữ cảnh tới API.
Không gửi video/audio/raw hoặc key trong prompt. Chưa có TTS, SRT, editor hay video lồng tiếng.

## Cấu hình

Điền `.env` ở gốc dự án (cùng thư mục README); đã có `.env.example` để tham khảo:

```dotenv
ROUTER_BASE_URL=http://localhost:20128/v1
ROUTER_API_KEY=diền_key_của_bạn
ROUTER_MODEL=diền_model_id_từ_dashboard
ROUTER_TIMEOUT_SECONDS=60
ROUTER_BATCH_SIZE=20
```

Thay URL bằng endpoint thực tế của bạn. URL là base URL, thường kết thúc `/v1`,
không kèm `/chat/completions`. Server từ xa dùng HTTPS; HTTP hỗ trợ localhost/127.0.0.1/::1.
Model ID phải khớp dashboard. Không mặc định chọn một model chưa xác minh.
Không cần cài thêm package. `.env` được Git bỏ qua; không gửi file này khi chia sẻ dự án.

Đọc lại `.env` mỗi lần bấm dịch; biến môi trường của shell ưu tiên hơn `.env`.
Hỗ trợ UTF-8/BOM, `KEY=value`, dấu nháy đơn/kép, dòng comment và `export KEY=value`.
Không nội suy biến, không chạy lệnh trong file, không hỗ trợ giá trị nhiều dòng.
Các cấu hình Gemini/OpenRouter trong dialog T009 không điều khiển 9Router.

## Trên app

```powershell
& ./.venv-ui/Scripts/python.exe -m tool_translate
```

1. Chọn video, chọn audio track, bấm **Chạy ASR**.
2. Khi có lời Trung, bấm **Dịch Trung → Việt**.
3. Xem cột **Bản dịch Việt** cạnh text Trung. Bản dịch cần kiểm duyệt nghĩa/xưng hô.
4. Bấm **Save JSON…** để lưu `translation-vi.json` và raw ASR đã kiểm checksum.

Hủy hoặc dịch lại thất bại giữ nguyên kết quả đang xem; không xuất bản dịch dở dang.
Đổi nguồn/track hoặc chạy ASR lại xóa bản dịch cũ. Bản dịch chưa được lưu sẽ mất khi đóng app.
Chưa chỉnh sửa bản dịch trên app; JSON hiện là snapshot read-only.

## Dùng JSON ASR đã lưu qua CLI

Giữ raw/ bên cạnh JSON ASR (hoặc dùng result.json trong thư mục job ASR).
Thư mục output phải tồn tại; chọn output khác thư mục nguồn bundle để bảo vệ artifact gốc.

```powershell
# Kiểm cấu hình local, không gọi mạng và không in key:
& ./.venv-ui/Scripts/python.exe -m tool_translate --check-router-config

# Dịch và xuất bundle mới:
& ./.venv-ui/Scripts/python.exe -m tool_translate --translate-json "D:/output/asr.json" --translation-output "D:/translated/vi.json"
```

JSON đầu ra có `kind=translation_zh_vi`, `provider=9router`, `model`, `prompt_revision`,
`status=needs_review`, `source_asr` và `segments`. `source_asr` giữ nguyên snapshot ASR;
`segments` chứa cùng ID, thứ tự, thời gian và text Trung, bổ sung `translated_text`
và `translation_origin=ai`. Chuyển cả JSON và raw/ khi di chuyển bundle.

## Lỗi và giới hạn

- `TRANSLATION_CONFIG`: thiếu/sai URL, model, key; timeout 1–600 giây, batch 1–50 câu.
- `TRANSLATION_AUTH`: 401/403; kiểm key và quyền model. Không tự retry.
- `TRANSLATION_HTTP`: kiểm URL/model/quota; 429/5xx thử tối đa 3 request mỗi batch.
- `TRANSLATION_NETWORK` / `TRANSLATION_TIMEOUT`: kiểm server/mạng hoặc tăng timeout.
- `TRANSLATION_RESPONSE`: JSON/ID không khớp, thiếu câu, nội dung rỗng hoặc bị cắt;
  thử giảm batch. Không đoán ID và không tự nhận bản dịch sai cấu trúc.

Mỗi lần dịch chạy tuần tự, có 3 câu ngữ cảnh trước/sau mỗi batch; chưa có glossary,
cache, resume hoặc cơ chế sửa tay. Giữ ID không chứng minh bản dịch đủ đúng nghĩa.
Hủy dừng dispatch và không nhận kết quả đến muộn; request đã gửi có thể vẫn được server
xử lý/tính phí. Không tự retry lỗi mạng/timeout vì có thể đã phát sinh request.

Kiểm chứng: 90 unit/property tests (gồm local HTTP giả lập), lint/mypy và Qt offscreen.
Chưa kiểm API 9Router thật hoặc chất lượng dịch thật khi chưa có cấu hình/key.

Tham chiếu giao thức: [9Router integration](https://github.com/decolua/9router/blob/master/gitbook/content/en/integration/other-tools.md).
