# EasyTrip 一键启动（Windows PowerShell）
# 用法：右键"使用 PowerShell 运行"，或在终端执行  .\run.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv")) {
    Write-Host "首次运行，创建虚拟环境..." -ForegroundColor Cyan
    python -m venv .venv
    & ".\.venv\Scripts\python.exe" -m pip install -q --upgrade pip
}

& ".\.venv\Scripts\python.exe" -m pip install -q -r requirements.txt

if (-not (Test-Path ".env")) {
    if (Test-Path ".env.template") {
        Copy-Item ".env.template" ".env"
        Write-Host "未找到 .env，已从 .env.template 自动复制。" -ForegroundColor Yellow
        Write-Host "可在记事本中填写 LLM_API_KEY；天气默认使用免 Key 的 Open-Meteo，不填天气 Key 也能运行。" -ForegroundColor Yellow
        $openEnv = Read-Host "是否现在打开 .env 填写？直接回车=打开，输入 N=稍后自行填写"
        if ([string]::IsNullOrWhiteSpace($openEnv) -or $openEnv.Trim() -match '^(y|Y|是)$') {
            Start-Process notepad.exe -ArgumentList (Join-Path $PSScriptRoot ".env") -Wait
        }
    }
    else {
        Write-Host "未找到 .env 和 .env.template，将使用代码默认配置；未配置 LLM_API_KEY 时走本地规则模式。" -ForegroundColor Yellow
    }
}

Write-Host "启动中：http://127.0.0.1:8000" -ForegroundColor Green
$lanIps = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' -and $_.PrefixOrigin -ne 'WellKnown' } |
    Select-Object -ExpandProperty IPAddress
foreach ($ip in $lanIps) {
    Write-Host "局域网设备访问：http://$ip`:8000" -ForegroundColor Cyan
}
Write-Host "提示：首次允许访问时，请在 Windows 防火墙弹窗中允许专用网络访问。" -ForegroundColor Yellow
& ".\.venv\Scripts\python.exe" -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000