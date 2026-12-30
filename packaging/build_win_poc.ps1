# Windows 便携 exe PoC 构建（onedir + windowed 无控制台）：产物 dist\tgb\ 整夹拷走双击即可。
# 用法（仓库根目录）: powershell -ExecutionPolicy Bypass -File packaging\build_win_poc.ps1
# 前置：.venv-win-poc（requirements + pyinstaller）。依赖组件全部用官方现成包放进 bin\：
#   OpenList v4.2.10 官方 openlist-windows-amd64.zip（md5.txt 校验）
#   rqbit v9.1.0 官方单文件 rqbit.exe（与 docker-compose 钉的版本一致）
#   ffmpeg/ffprobe gyan.dev essentials_build（ffmpeg.org 官方推荐源）
# 本地 bin\ 已有现成的直接复用；缺什么下什么。不自编译、不散装来历不明的二进制。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root '.venv-win-poc\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "构建虚拟环境不存在: $py（先 python -m venv .venv-win-poc 并装 requirements + pyinstaller）" }

# ---- 1) 备齐 bin\ 官方组件 ----
$binDir = Join-Path $root 'bin'
New-Item -ItemType Directory -Force -Path $binDir | Out-Null
$dlDir = Join-Path $root 'build\downloads'
New-Item -ItemType Directory -Force -Path $dlDir | Out-Null

if (-not (Test-Path (Join-Path $binDir 'openlist.exe'))) {
    $zip = Join-Path $dlDir 'openlist-windows-amd64.zip'
    Invoke-WebRequest -Uri 'https://github.com/OpenListTeam/OpenList/releases/download/v4.2.10/openlist-windows-amd64.zip' -OutFile $zip
    $md5txt = Join-Path $dlDir 'openlist-md5.txt'
    Invoke-WebRequest -Uri 'https://github.com/OpenListTeam/OpenList/releases/download/v4.2.10/md5.txt' -OutFile $md5txt
    $want = (Select-String -Path $md5txt -Pattern 'openlist-windows-amd64\.zip' | ForEach-Object { $_.Line -split '\s+' } | Select-Object -First 1)
    $got = (Get-FileHash -Algorithm MD5 -Path $zip).Hash.ToLower()
    if ($want -and $want.ToLower() -ne $got) { throw "OpenList zip md5 不符: want=$want got=$got" }
    Expand-Archive -Path $zip -DestinationPath (Join-Path $dlDir 'openlist') -Force
    Copy-Item (Join-Path $dlDir 'openlist\openlist.exe') (Join-Path $binDir 'openlist.exe') -Force
    Write-Host "下载并校验 OpenList v4.2.10 完成"
}
if (-not (Test-Path (Join-Path $binDir 'rqbit.exe'))) {
    Invoke-WebRequest -Uri 'https://github.com/ikatson/rqbit/releases/download/v9.1.0/rqbit.exe' -OutFile (Join-Path $binDir 'rqbit.exe')
    Write-Host "下载 rqbit v9.1.0 完成"
}
if (-not (Test-Path (Join-Path $binDir 'ffmpeg.exe'))) {
    $zip = Join-Path $dlDir 'ffmpeg-release-essentials.zip'
    Invoke-WebRequest -Uri 'https://gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath (Join-Path $dlDir 'ffmpeg') -Force
    $srcBin = Get-ChildItem (Join-Path $dlDir 'ffmpeg') -Directory | Select-Object -First 1 | ForEach-Object { Join-Path $_.FullName 'bin' }
    Copy-Item (Join-Path $srcBin 'ffmpeg.exe') (Join-Path $binDir 'ffmpeg.exe') -Force
    Copy-Item (Join-Path $srcBin 'ffprobe.exe') (Join-Path $binDir 'ffprobe.exe') -Force
    Write-Host "下载并解压 gyan essentials ffmpeg 完成"
}

# ---- 2) PyInstaller onedir + windowed（无黑控制台） ----
& $py -m PyInstaller --noconfirm --clean --onedir --windowed --name tgb `
  --distpath dist --workpath build\pyi `
  --add-data "templates;templates" `
  --add-data "static;static" `
  --hidden-import uvicorn.logging --hidden-import uvicorn.loops.auto `
  --hidden-import uvicorn.protocols.http.auto --hidden-import uvicorn.protocols.websockets.auto `
  --hidden-import uvicorn.lifespan.on `
  --hidden-import win_tray --paths packaging `
  --collect-submodules core --collect-submodules services --collect-submodules routers `
  packaging\win_launcher.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败" }

# ---- 3) 拷 bin\ + 出包清单 ----
$out = Join-Path $root 'dist\tgb'
New-Item -ItemType Directory -Force -Path (Join-Path $out 'bin') | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $out 'data') | Out-Null
Set-Content -Encoding UTF8 (Join-Path $out 'data\.keep') -Value '便携数据目录：首次双击 tgb.exe 后自动在此落盘（data/logs/launcher.log 等）。'
Copy-Item (Join-Path $binDir '*') (Join-Path $out 'bin') -Force -Recurse
Copy-Item (Join-Path $root 'packaging\使用说明.txt') (Join-Path $out '使用说明.txt') -Force
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
@"
tgb 便携包出包清单（$stamp 构建）
- 本体: PyInstaller onedir + windowed 启动器（packaging/win_launcher.py）
- OpenList: 官方 v4.2.10 openlist-windows-amd64.zip（OpenListTeam/OpenList，md5.txt 校验）
- rqbit: 官方 v9.1.0 rqbit.exe（ikatson/rqbit，与 docker-compose 钉版一致）
- ffmpeg/ffprobe: gyan.dev essentials_build（ffmpeg.org 官方推荐）
运行：双击 tgb.exe（无控制台窗口），自动开浏览器进 /init；数据落同目录 data\，日志 data\logs\launcher.log。
使用说明：包根目录 使用说明.txt（组件用途、端口、日志、升级办法）。
升级组件：替换 bin\ 里对应 exe 即可，版本号以官方发布为准。
"@ | Set-Content -Encoding UTF8 (Join-Path $out 'bin\VERSIONS.txt')
Write-Host "产物: $out（双击 tgb.exe；bin\ 已捆官方 OpenList/rqbit/ffmpeg）"
