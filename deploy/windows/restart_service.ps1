# 更新代码 (git pull) 后一键重启后台服务
$TaskName = "MX-DataTrans-BL19U1"

Write-Host "正在停止后台 MX DataTrans 服务..."
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and $_.CommandLine -match "uvicorn" -and $_.CommandLine -match "backend\.main:app"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 1

Write-Host "正在重新启动后台服务..."
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 2

try {
    $health = (Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -UseBasicParsing -TimeoutSec 5).Content
    Write-Host "重启成功！状态: $health" -ForegroundColor Green
} catch {
    Write-Warning "重启后暂未检测到 8000 端口响应，请查看 logs\server.log"
}
