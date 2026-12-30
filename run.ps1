# EasyTrip 一键启动（Windows PowerShell）
# 用法：右键"使用 PowerShell 运行"，或在终端执行  .\run.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Resolve-Python {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return @{ Exe = $cmd.Source; Pre = @() } }
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { return @{ Exe = $py.Source; Pre = @("-3") } }
    $patterns = @(
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "C:\Program Files\Python3*\python.exe",
        "C:\Python3*\python.exe",
        "$env:ProgramFiles\Python3*\python.exe",
        "C:\ProgramData\Anaconda3\python.exe",
        "C:\ProgramData\miniconda3\python.exe",
        "$env:USERPROFILE\anaconda3\python.exe",
        "$env:USERPROFILE\miniconda3\python.exe",
        "D:\App\python.exe"
    )
    foreach ($p in $patterns) {
        $hit = Get-ChildItem -Path $p -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return @{ Exe = $hit.FullName; Pre = @() } }
    }
    return $null
}

# 已存在的 .venv 若不可用（例如从别的电脑拷来、指向不存在的 Python），自动重建
if (Test-Path ".venv") {
    $probe = $null
    try { $probe = & ".\.venv\Scripts\python.exe" -c "import sys;print(sys.version)" 2>$null } catch { $probe = $null }
    if ($LASTEXITCODE -ne 0 -or -not $probe) {
        Write-Host "检测到原有 .venv 不可用，正在重建..." -ForegroundColor Yellow
        Remove-Item ".venv" -Recurse -Force -ErrorAction SilentlyContinue
    }
}

if (-not (Test-Path ".venv")) {
    $py = Resolve-Python
    if (-not $py) {
        Write-Host "未找到 Python。请先安装 Python 3.11 或以上版本，安装时勾选 Add python.exe to PATH。" -ForegroundColor Red
        Write-Host "下载地址：https://www.python.org/downloads/" -ForegroundColor Yellow
        exit 1
    }
    Write-Host "首次运行，创建虚拟环境（使用 $($py.Exe)）..." -ForegroundColor Cyan
    $mk = $py.Pre + @("-m", "venv", ".venv")
    & $py.Exe @mk
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path ".\.venv\Scripts\python.exe")) {
        Write-Host "创建虚拟环境失败，请确认 Python 已正确安装。" -ForegroundColor Red
        exit 1
    }
    & ".\.venv\Scripts\python.exe" -m pip install -q --upgrade pip
}

& ".\.venv\Scripts\python.exe" -m pip install -q -r requirements.txt

if (-not (Test-Path ".env")) {
    if (Test-Path ".env.example") {
        Copy-Item ".env.example" ".env"
        Write-Host "已根据 .env.example 生成 .env，未填 LLM_API_KEY，将走本地规则模式。" -ForegroundColor Yellow
    } else {
        Write-Host "未找到 .env，将使用默认配置；未配置 LLM_API_KEY 时走本地规则模式。" -ForegroundColor Yellow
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
