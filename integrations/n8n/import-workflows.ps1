# Import (hoặc ghi đè) 5 workflow trong ./workflows rồi publish để webhook, form và lịch chạy hoạt động.
# Chạy sau `docker compose up -d`. Lưu ý: ghi đè cả chỉnh sửa đã làm trên giao diện n8n.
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
