# Windows 便携 exe PoC 构建（onedir）：产物 dist\tgb\ 整个文件夹拷走即可双击，数据落同目录 data\
# 用法（在仓库根目录）:  powershell -ExecutionPolicy Bypass -File packaging\build_win_poc.ps1
# 前置：.venv-win-poc（requirements + pyinstaller）就绪；ffmpeg/ffprobe 会尝试从同机 PATH 捆绑，缺失只警告
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root '.venv-win-poc\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "构建虚拟环境不存在: $py（先 python -m venv .venv-win-poc 并装 requirements + pyinstaller）" }

& $py -m PyInstaller --noconfirm --clean --onedir --name tgb `
  --distpath dist --workpath build\pyi `
  --add-data "templates;templates" `
  --add-data "static;static" `
  --hidden-import uvicorn.logging --hidden-import uvicorn.loops.auto `
  --hidden-import uvicorn.protocols.http.auto --hidden-import uvicorn.protocols.websockets.auto `
  --hidden-import uvicorn.lifespan.on `
  --collect-submodules core --collect-submodules services --collect-submodules routers `
  packaging\win_launcher.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败" }

$out = Join-Path $root 'dist\tgb'
$binDir = Join-Path $out 'bin'
New-Item -ItemType Directory -Force -Path $binDir | Out-Null
foreach ($tool in 'ffmpeg', 'ffprobe') {
    $found = Get-Command $tool -ErrorAction SilentlyContinue
    if ($found) {
        Copy-Item $found.Source (Join-Path $binDir ($tool + '.exe')) -Force
        Write-Host "捆绑 $tool -> $found.Source"
    } else {
        Write-Warning "未在 PATH 找到 $tool，bin\ 里只缺它（抽帧/探时长不可用，其余功能正常）"
    }
}
Write-Host "产物: $out（双击 tgb.exe 即开浏览器进 /init，数据落同目录 data\）"
