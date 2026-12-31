# 后台无黑框运行 MX DataTrans，并将日志写入 logs\server.log
$ErrorActionPreference = "Continue"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $RepoRoot

$LogDir = Join-Path $RepoRoot "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir "server.log"

# 单日志文件超过 20MB 时自动轮转备份一份，防止长期运行占满系统盘
if ((Test-Path $LogFile) -and ((Get-Item $LogFile).Length -gt 20MB)) {
    Move-Item -Force $LogFile (Join-Path $LogDir "server.log.old")
}

$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    Add-Content -Path $LogFile -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] ERROR: 未找到虚拟环境 $PythonExe"
    exit 1
}

Add-Content -Path $LogFile -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] INFO: Starting MX DataTrans on http://0.0.0.0:8000 ..."
& $PythonExe -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 *>> $LogFile
