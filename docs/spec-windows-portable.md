# Windows 便携 exe 方案（路径适配先行）

状态：路径适配（gtask_cec4c0ebe7）本期落地；exe PoC（gtask_1468650e1d）随后。
口径（owner 2026-12-30）：只做 Windows 免 Docker 双击包；mac/Linux 不管、继续走 Docker。
本机嫌 Docker 折腾才要这个，和 NAS/VPS 部署互不影响。

## 数据目录规则（core.paths.default_root，唯一入口）

优先级：`TG_DATA_DIR` 环境变量 > 便携模式 `data/` > 现网默认 `/root/tg-files/app-data`。

- 便携模式 = PyInstaller 冻结运行（`sys.frozen`），或显式 `TGB_PORTABLE=1`（Windows 上
  源码试跑用）。
- 便携时数据落**程序（exe）同目录的 `data/`** 下（`state/secrets/cache/downloads/logs/backends`
  分类照旧），做成绿色便携包，不碰系统盘/用户目录权限。
- 非便携（Linux 源码、NAS、Docker、systemd）默认路径与以前完全一致，不迁移、不改名。
- 界面保存 > 环境变量 > 自动落点的代理等既有优先级不受影响；`TG_DATA_DIR` 仍可覆盖一切。
- 测试进程护栏不变：测试自动落临时目录，显式指向生产目录仍报错中止。

## exe PoC（gtask_1468650e1d，已落地）

- 构建：`packaging/build_win_poc.ps1`（需先备 `.venv-win-poc`：requirements + pyinstaller）。
  产物 `dist/tgb/`（`tgb.exe` + `_internal/` + `bin/`），整夹拷走即用，约 450MB（含组件）。
- 启动器 `packaging/win_launcher.py`（**windowed 无黑控制台、不索要管理员权限**）：
  - 无显式 `BRIDGE_PORT` 时自动挑空闲端口（8000 起顺延）；显式端口被占 → 弹窗说明
    「端口可能被占用」并给「重试（换空闲端口）/取消」，附日志位置；
  - 日志全部落 `data/logs/launcher.log`（含主服务输出的那部分看文件）；
  - 就绪后自动开浏览器进 `/init`（已初始化时它自己跳首页）；直接引用 `bridge_server.app`
    对象起 uvicorn（字符串导入在冻结包里找不到模块）。
- 捆绑组件（官方现成包，脚本自动下载校验后放 `bin/`，不自编译）：
  - OpenList 官方 v4.2.10 `openlist-windows-amd64.zip`（md5.txt 校验）→ `bin/openlist.exe`，
    端口空闲时隐藏窗口拉起（`--data data/openlist`），日志 `data/logs/openlist.log`；
  - rqbit 官方 v9.1.0 单文件 `rqbit.exe`（与 compose 钉版一致）→ 端口空闲时拉起
    （`--persistence-location data/backends/rqbit-session`、落盘 `data/downloads/tg`），
    日志 `data/logs/rqbit.log`；关 exe 时一并收掉，端口已被占则跳过不抢；
  - ffmpeg/ffprobe：gyan.dev essentials_build → `bin/`；代码侧解析顺序
    环境变量 `FFMPEG_BIN`/`FFPROBE_BIN` > 程序旁 `bin/` > PATH。
  - 包目录布局一眼可懂：`tgb.exe` 同级 `data/`（配置/下载/日志全在这）+ `bin/`（工具）；
    `bin/VERSIONS.txt` 是出包清单，升级组件只换 `bin/` 里的 exe。
"- 托盘退出入口（gtask_51eef4932f）：`packaging/win_tray.py` 纯 ctypes（无第三方依赖）托盘图标，
  右键菜单「打开页面 / 退出」；退出走 uvicorn `should_exit` 优雅停服务 → 收 OpenList/rqbit →
  删 `data/state/launcher.json`，不留后台进程。单实例：再双击 `tgb.exe` 发现已有实例在跑
  （launcher.json + `/health` 验真）就直接开已有页面并退出，不报端口占用。
- 实测（2026-12-30，干净目录）：windowed 启动 → `/health` 200、`/init` 200；
  捆绑 OpenList 5244 与 rqbit 3030 均 200；杀掉进程后三端口全关、无残留进程；
  `data/state` 跨重启保留。ffmpeg 为 gyan essentials 9.1（本机下载后放入并验证可执行）。
