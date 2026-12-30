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

- 构建：`packaging/build_win_poc.ps1`（需先备 `.venv-win-poc`：requirements + pyinstaller；
  本机无 ffmpeg 时脚本只警告不中断）。产物 `dist/tgb/`（`tgb.exe` + `_internal/`），整夹拷走即用。
- 启动器 `packaging/win_launcher.py`：挑空闲端口（8000 起顺延，`BRIDGE_PORT` 可指定）、
  等 `/health` 后自动开浏览器进 `/init`（已初始化时它自己跳首页）；直接引用 `bridge_server.app`
  对象起 uvicorn（字符串导入在冻结包里找不到模块）。
- ffmpeg/ffprobe：解析顺序 环境变量 `FFMPEG_BIN`/`FFPROBE_BIN` > 程序旁 `bin/` 捆绑 >
  PATH（`services.thumb_common.ffmpeg_bin/ffprobe_bin` 双入口；便携包把工具放 `bin/`）。
- 实测（2026-12-30）：干净目录双击式启动 → `/health` 200、`/init` 200、`data/` 分类目录
  建在 exe 旁；杀掉重开第二次仍 200 且 `data/state` 保留。本机未装 ffmpeg，`bin/` 为空目录，
  抽帧类功能需另一台装有 ffmpeg 的机器再捆或手放——复验卡按此口径核。
