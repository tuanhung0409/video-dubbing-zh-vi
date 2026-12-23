# Bật mọi thứ hệ thống lồng tiếng cần: 9Router, Docker + n8n, Job API; kiểm tra rồi mở các trang.
#   scripts\start-all.ps1             bật tất cả (cái nào đang chạy thì bỏ qua)
#   scripts\start-all.ps1 -NoBrowser  bật nhưng không mở trang
#   scripts\start-all.ps1 -Stop       tắt Job API, n8n, 9Router (không tắt Docker Desktop)
param([switch]$Stop, [switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$root = Split-Path $PSScriptRoot -Parent
$n8nDir = Join-Path $root 'integrations\n8n'
$logDir = Join-Path $root 'work\logs'
$apiLog = Join-Path $logDir 'job-api.log'

function Write-Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }
function Write-Ok($text) { Write-Host "   [OK]  $text" -ForegroundColor Green }
function Write-Warn($text) { Write-Host "   [!]   $text" -ForegroundColor Yellow }
function Exit-Failed($text) { Write-Host "   [LỖI] $text" -ForegroundColor Red; exit 1 }

function Read-EnvValue($file, $name, $default) {
    foreach ($line in [IO.File]::ReadAllLines($file)) {
        if ($line -match "^\s*(?:export\s+)?$name\s*=\s*(.*?)\s*$") {
            $value = $Matches[1].Trim('"', "'")
            if ($value) { return $value }
        }
    }
    return $default
}

function Get-PortOwner($port) {
    $c = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)" }
}

# Trả về mã HTTP và nội dung, kể cả khi 4xx/5xx. Status = 0: không kết nối được.
function Get-Http($url, $headers = @{}, $timeout = 10) {
    try {
        $r = Invoke-WebRequest $url -Headers $headers -TimeoutSec $timeout -UseBasicParsing
        $code = [int]$r.StatusCode; $stream = $r.RawContentStream
    } catch {
        $resp = $_.Exception.Response
        if (-not $resp) { return @{ Status = 0; Body = '' } }
        $code = [int]$resp.StatusCode; $stream = $resp.GetResponseStream()
    }
    if ($stream.CanSeek) { $stream.Position = 0 }
    $body = (New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8)).ReadToEnd()
    return @{ Status = $code; Body = $body }
}

function Wait-Until($seconds, [scriptblock]$test) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if (& $test) { return $true }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Test-Docker { cmd /c 'docker info >nul 2>&1'; return $LASTEXITCODE -eq 0 }

# --- Cấu hình -----------------------------------------------------------------
$envFile = Join-Path $root '.env'
if (-not (Test-Path $envFile)) { Exit-Failed "Thiếu $envFile (chép từ .env.example rồi điền)." }
if (-not (Test-Path (Join-Path $n8nDir '.env'))) { Exit-Failed "Thiếu $n8nDir\.env (chép từ .env.example rồi điền)." }
$apiPort = [int](Read-EnvValue $envFile 'JOB_API_PORT' '8765')
$apiUrl = "http://127.0.0.1:$apiPort"
$apiHeaders = @{ 'X-API-Key' = (Read-EnvValue $envFile 'JOB_API_KEY' '') }
$router = [Uri](Read-EnvValue $envFile 'ROUTER_BASE_URL' 'http://localhost:20128/v1')
$n8nUrl = 'http://localhost:5678'

function Test-IsApi($p) { $p -and $p.CommandLine -match 'tool_translate\.api' }
function Test-IsRouter($p) { $p -and $p.CommandLine -match '9router' }

# --- Tắt ----------------------------------------------------------------------
if ($Stop) {
    Write-Step 'Tắt hệ thống'
    $api = Get-PortOwner $apiPort
    if (Test-IsApi $api) {
        $h = Get-Http "$apiUrl/health" $apiHeaders
        $job = if ($h.Body) { ($h.Body | ConvertFrom-Json).queue.running_job }
        if ($job) { Exit-Failed "Đang xử lý job $job. Đợi xong rồi tắt." }
        Stop-Process -Id $api.ProcessId -Force
        Write-Ok 'Đã tắt Job API'
    } else { Write-Ok 'Job API không chạy' }

    if (Test-Docker) {
        Push-Location $n8nDir
        cmd /c 'docker compose stop >nul 2>&1'
        $code = $LASTEXITCODE
        Pop-Location
        if ($code -eq 0) { Write-Ok 'Đã tắt n8n (dữ liệu vẫn giữ)' } else { Write-Warn 'Không tắt được n8n' }
    } else { Write-Ok 'Docker không chạy' }

    $r = Get-PortOwner $router.Port
    if ($router.IsLoopback -and (Test-IsRouter $r)) {
        # Tắt cả cửa sổ đã mở 9Router, nếu không nó tự bật lại server
        $top = $r
        while ($true) {
            $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($top.ParentProcessId)"
            if (-not (Test-IsRouter $parent)) { break }
            $top = $parent
        }
        cmd /c "taskkill /T /F /PID $($top.ProcessId) >nul 2>&1"
        Write-Ok 'Đã tắt 9Router'
    } else { Write-Ok '9Router không chạy' }
    Write-Host "`nMuốn trả lại hết RAM thì thoát thêm Docker Desktop."
    exit 0
}

# --- Bật ----------------------------------------------------------------------
Write-Step '1/4  9Router (dịch bằng LLM)'
if (-not $router.IsLoopback) {
    Write-Ok "Dùng máy chủ $($router.Host), không cần bật"
} elseif ($owner = Get-PortOwner $router.Port) {
    if (Test-IsRouter $owner) { Write-Ok 'Đang chạy sẵn' }
    else { Write-Warn "Cổng $($router.Port) đang do $($owner.Name) dùng, bỏ qua bước này" }
} else {
    $cmdLine = "/k title 9Router && npx --yes 9router --port $($router.Port) --host 127.0.0.1 --no-browser --skip-update"
    Start-Process cmd.exe -ArgumentList $cmdLine -WindowStyle Minimized
    if (Wait-Until 90 { Get-PortOwner $router.Port }) { Write-Ok 'Đã bật (cửa sổ thu nhỏ "9Router")' }
    else { Exit-Failed 'Quá 90 giây chưa bật được. Xem cửa sổ "9Router" dưới thanh tác vụ.' }
}

# Bật API trước Docker để callback và giám sát của n8n có chỗ gọi ngay
Write-Step '2/4  Job API'
$owner = Get-PortOwner $apiPort
if (Test-IsApi $owner) { Write-Ok 'Đang chạy sẵn' }
elseif ($owner) { Exit-Failed "Cổng $apiPort đang do $($owner.Name) (PID $($owner.ProcessId)) dùng." }
else {
    New-Item -ItemType Directory -Force $logDir | Out-Null
    $python = Join-Path $root '.venv-api\Scripts\python.exe'
    if (-not (Test-Path $python)) { Exit-Failed 'Thiếu .venv-api, xem docs\job-api.md.' }
    $proc = Start-Process $python -ArgumentList '-m tool_translate.api' -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput "$apiLog.out" -RedirectStandardError $apiLog -PassThru
    $up = Wait-Until 60 { $proc.HasExited -or (Get-Http "$apiUrl/health/live").Status -eq 200 }
    if (-not $up -or $proc.HasExited) {
        Get-Content $apiLog -Tail 8 -Encoding UTF8 | ForEach-Object { Write-Host "   $_" }
        Exit-Failed "Job API không khởi động được. Log: $apiLog"
    }
    Write-Ok "Đã bật, log: $apiLog"
}

Write-Step '3/4  Docker và n8n'
if (-not (Test-Docker)) {
    $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $desktop)) { Exit-Failed 'Không tìm thấy Docker Desktop.' }
    Write-Host '   Đang mở Docker Desktop, có thể mất 1-3 phút...'
    Start-Process $desktop
    if (-not (Wait-Until 240 { Test-Docker })) { Exit-Failed 'Docker chưa sẵn sàng sau 4 phút. Mở Docker Desktop xem lỗi rồi chạy lại.' }
}
Push-Location $n8nDir
cmd /c 'docker compose up -d 2>&1'
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) { Exit-Failed 'docker compose up thất bại, xem thông báo phía trên.' }
if (-not (Wait-Until 120 { (Get-Http "$n8nUrl/healthz").Status -eq 200 })) { Exit-Failed 'n8n chưa phản hồi sau 2 phút. Xem: docker compose logs n8n' }
Write-Ok 'n8n đang chạy'
$formUrl = "$n8nUrl/form/dubbing-submit"
# n8n báo sống trước khi đăng ký xong webhook, nên chờ thêm form
$formOk = Wait-Until 30 { (Get-Http $formUrl).Status -eq 200 }
if ($formOk) { Write-Ok 'Form gửi video sẵn sàng' }
else { Write-Warn 'Chưa thấy form. Nếu là lần đầu, chạy integrations\n8n\import-workflows.ps1' }

Write-Step '4/4  Kiểm tra'
$h = Get-Http "$apiUrl/health" $apiHeaders 30
$ready = $h.Status -eq 200
if ($h.Status -in 200, 503) {
    foreach ($c in ($h.Body | ConvertFrom-Json).checks.PSObject.Properties) {
        if ($c.Value.ok) { Write-Ok "$($c.Name): $($c.Value.detail)" } else { Write-Warn "$($c.Name): $($c.Value.detail)" }
    }
} else { Write-Warn "Không đọc được /health (HTTP $($h.Status))" }
$freeGb = [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB, 1)
if ($freeGb -lt 3) { Write-Warn "RAM trống chỉ còn $freeGb GB: đóng bớt ứng dụng, bước nhận dạng cần ít nhất 2,5 GB" }
else { Write-Ok "RAM trống $freeGb GB" }

if (-not $NoBrowser) {
    if ($formOk) { Start-Process $formUrl }
    Start-Process $n8nUrl
}
if ($ready -and $formOk) {
    Write-Host "`nSẴN SÀNG. Gửi video tại $formUrl" -ForegroundColor Green
    exit 0
}
Write-Host "`nĐã bật nhưng còn mục [!] cần xử lý ở trên." -ForegroundColor Yellow
exit 1
