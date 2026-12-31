# 一键配置 Windows 开机登录自动后台启动（无黑框，保留 Z:\ 映射盘与 USB 弹出能力）
$ErrorActionPreference = "Stop"

$TaskName = "MX-DataTrans-BL19U1"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$RunScript = Join-Path $RepoRoot "deploy\windows\run_server.ps1"

if (-not (Test-Path (Join-Path $RepoRoot ".venv\Scripts\python.exe"))) {
    Write-Error "未找到 .venv\Scripts\python.exe，请先安装虚拟环境与依赖。"
    exit 1
}

# 1. 先清理旧任务与旧进程
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and $_.CommandLine -match "uvicorn" -and $_.CommandLine -match "backend\.main:app"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

# 2. 注册当前用户的开机登录自启任务（隐藏窗口运行，不限时，异常自动重试）
$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$RunScript`"" `
    -WorkingDirectory $RepoRoot

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "BL19U1 MX Beamline DataTrans 用户数据拷贝后台服务" | Out-Null

# 3. 立刻启动后台服务
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 2

# 4. 健康检查
try {
    $health = (Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -UseBasicParsing -TimeoutSec 5).Content
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Green
    Write-Host "  MX DataTrans 后台自启配置成功并已启动！" -ForegroundColor Green
    Write-Host "  健康检查: $health" -ForegroundColor Cyan
    Write-Host "  运行日志: $RepoRoot\logs\server.log" -ForegroundColor Gray
    Write-Host "  开机后登录当前 Windows 账号即自动静默运行，无需再开黑框。" -ForegroundColor Gray
    Write-Host "============================================================" -ForegroundColor Green
} catch {
    Write-Warning "任务已注册并尝试启动，但 8000 端口暂未响应，请查看日志: $RepoRoot\logs\server.log"
}
