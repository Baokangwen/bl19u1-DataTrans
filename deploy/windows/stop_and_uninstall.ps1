# 停止后台服务并移除开机自启任务
$TaskName = "MX-DataTrans-BL19U1"

Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue

Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and $_.CommandLine -match "uvicorn" -and $_.CommandLine -match "backend\.main:app"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

Write-Host "已停止 MX DataTrans 后台服务并移除开机自启任务。" -ForegroundColor Yellow
