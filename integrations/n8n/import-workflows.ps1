# Import (hoặc ghi đè) các workflow trong ./workflows rồi publish để webhook, form và lịch chạy hoạt động.
# Chạy sau `docker compose up -d`. Lưu ý: ghi đè cả chỉnh sửa đã làm trên giao diện n8n.
# Workflow 5 (Google Drive) chỉ được publish khi đã đặt GDRIVE_FOLDER_ID và tạo credential Google Drive.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$ids = @(
    'vdErrorAlert0000', # Dubbing 0 · Báo lỗi workflow (phải publish thì mới nhận lỗi được)
    'vdSubmitVideo001', # Dubbing 1 · Nhận video từ form
    'vdJobEvents00002', # Dubbing 2 · Xử lý sự kiện job
    'vdReviewFiles003', # Dubbing 3 · Duyệt job và tải file
    'vdHealthWatch004'  # Dubbing 4 · Giám sát Job API
)
$publish = ($ids | ForEach-Object { "n8n publish:workflow --id=$_ >/dev/null" }) -join ' && '

docker compose exec n8n sh -c "n8n import:workflow --separate --input=/workflows && $publish"
if ($LASTEXITCODE -ne 0) { throw "Import thất bại (n8n đã chạy chưa? docker compose ps)" }
Write-Host "Đã import và publish $($ids.Count) workflow. Form: http://localhost:5678/form/dubbing-submit"

# Workflow 5 cần credential Google Drive tạo trên giao diện, nên publish riêng: thiếu cấu hình
# thì chỉ cảnh báo, không làm hỏng các workflow trên.
$driveId = 'vdDriveWatch0005' # Dubbing 5 · Nhận video từ Google Drive
$driveFolder = docker compose exec -T n8n printenv GDRIVE_FOLDER_ID
if (-not $driveFolder) {
    Write-Host "Bỏ qua workflow 5 (Google Drive): chưa đặt GDRIVE_FOLDER_ID trong .env."
} else {
    docker compose exec -T n8n n8n publish:workflow --id=$driveId | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Đã publish workflow 5: theo dõi thư mục Drive $driveFolder, dò mỗi giờ (phút 0)."
    } else {
        Write-Warning "Chưa publish được workflow 5. Tạo credential Google Drive OAuth2 tên 'Google Drive · lồng tiếng' trên giao diện n8n rồi chạy lại script này."
    }
}
