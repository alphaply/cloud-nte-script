# Cloud NTE · 云异环助手

Python + Vue 的单机云游戏自动化底座。Linux Docker 和 Windows EXE 共用执行核心。
当前版本提供账号隔离、人工登录接管、持久化串行队列、定时计划、实时日志、官方排队统计、云时长检查和浏览器操控探针。
已加入账号日常配置、游戏内培养计划读取、星期安排、普通副本战斗与领奖，以及邮件、咖啡店、活跃度、家具、喷泉、赠礼和店长特供模块。Windows 无头环境已跑通“小心鸽子”的自动导航、战斗、单次领奖和退出；店长特供 1-1 已完成零活力下的自动开局、达标与结算测试。完整日常仍在适配，周本非零次数战斗、店长正活力奖励和实际赠礼尚待实机验收。Windows / Linux 无头环境的基础视频、菜单、移动与视角测试见 [验收记录](docs/acceptance.md)，新游戏模块的范围见 [适配记录](docs/browser-game-modules.md)。

## 本地开发与使用

要求 Python 3.12、uv、Node.js 22（仅构建 WebUI）。所有命令在项目根目录执行。

```powershell
uv sync --frozen --extra vision --dev
uv run python scripts/prepare_runtime.py
uv run python scripts/export_openapi.py
npm --prefix frontend ci
npm --prefix frontend run generate:api
npm --prefix frontend run build
uv run cloud-nte --data-dir .data --open
```

打开 http://127.0.0.1:8765 。首次运行后，将 `.data/admin-token` 文件中的口令填入管理端。
不指定 `--data-dir` 时，Windows 默认使用 `%LOCALAPPDATA%\CloudNTE`；Linux 使用当前用户的平台数据目录。

1. 添加账号。名称自定，UID 可留空并在首次登录时自动绑定。
2. 点击「登录 / 接管」启动任务；在运行详情中连接实时画面，点击验证码和输入短信。Windows 可以开启「有头浏览器」直接操作窗口。
3. 登录成功后浏览器自动关闭。先运行「每日云时长检查」，确认登录复用与余额读取。
4. 「云游戏链路探针」会进入游戏并使用云时长。默认只观察视频，开启输入测试才会短暂移动、打开菜单和转动视角；请先将角色置于安全场景。
5. 定时计划使用五段 Cron 和 Asia/Shanghai 时区，新建默认停用。每个账号最多一个活动任务，全局串行。

在「日常与体力」中保存每个账号的步骤顺序、培养策略、星期副本、体力预算、保留体力和战斗动作。
默认优先读取游戏内培养计划；已有计划且目标完成时停止清体力，不回退刷其他材料。没有培养计划时才使用已启用的星期安排或默认目标。
一键方案只修改账号任务配置，不会启用定时计划。普通副本和周本共用同一轮任务的体力预算；领奖必须同时确认奖励画面及体力扣除，运行详情保留每次领奖前后的数值。
周本先读取剩余领奖次数，0/3 时跳过；当前真实账号的周本次数已耗尽，非零次数下的完整挑战仍待实测。未适配的日常步骤会明确报出，不记为完成。

官方可能在登录时自动发放免费时长。助手记录余额与可见发放提示；没有看到提示时不会虚报“今日已领取”。
账号绑定使用官方网页的通行证 UID，可能与游戏内角色 UID 不同。
登录态失效时该账号结束为「等待登录」，其他账号继续；重新登录后手动重试任务。

账号可配置可选的 11 位手机号，点击「保存并登录」会自动填入官方登录框并连接接管画面。
滑块 / 点击验证码与短信验证码仍由用户手动完成。手机号保存在账号配置中；短信和接管输入不写入数据库或日志。
接管默认自动聚焦验证码或登录面板，支持鼠标拖动和手机触摸拖动；「查看完整页面」可切回全屏。
放大区域的输入坐标自动映射回浏览器视口，拖动期间冻结截图区域，离开接管或断线时释放鼠标和按键。

探针的「从标题画面点击进入游戏」默认关闭。开启后仅在 OCR 识别到“进入游戏”按钮时点击。
点击后检查地图状态；同一标题按钮仍然可见时有限重试，不把点击发送成功当作地图加载成功。
输入测试先检查地图 HUD 和生命值，再打开 / 关闭菜单、短暂移动并发送相对视角输入。
开启输入测试会保存五张阶段截图到数据目录，运行详情可查看；不将“已发送输入”等同于“服务器端操作成功”。

「云端排队」显示官方节点、排名 / 队列人数、已等待时长、官方预估和历史结果，每 5 秒采样一次。
官方“预计等待大于 N 分钟”不是倒计时。助手保持当前节点，不会因排名暂时不动而重新排队。
探针默认最多排队 60 分钟，总超时 65 分钟；排队上限可调至 6 小时，总超时应大于排队时间加视频观察时间。
取消或超时会尝试点击官方“退出排队”，随后关闭浏览器。统计保留近 7 天、最多 200 次尝试，平均等待只计算收到视频流的记录。

## Docker

```powershell
docker compose up -d --build
docker compose exec app cat /data/admin-token
```

Compose 默认只映射 `127.0.0.1:8765`。镜像包括完整 Chrome、中文字体和 CPU OCR 模型，使用非 root 用户。
可复制 `.env.example` 为 `.env` 后通过 `CLOUD_NTE_PORT` 更换本机端口。本次双平台验收的容器使用 18766，避免与 Windows 服务冲突。
数据卷保留数据库、profile、口令和任务记录。升级前停止任务并备份数据卷；`docker compose up -d --build` 重建时保留数据。
SQLite 数据卷应位于本地文件系统，不使用 NFS/SMB 共享目录。
远程管理可通过 SSH 隧道或现有 HTTPS 反向代理；HTTPS 下设置 `CLOUD_NTE_COOKIE_SECURE=true`。

镜像默认标记为 `cloud-nte:0.1.0-local`。可通过 `CLOUD_NTE_IMAGE_TAG` 指定版本标签，`BUILD_SHA` 指定构建提交。
镜像标签和应用更新不应覆盖运行中的浏览器目录；升级后先执行云时长检查。暂不推送远程镜像仓库。

## Windows 发行包

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_windows.ps1
```

构建产物为 `dist/CloudNTE/CloudNTE.exe`。分发整个 `CloudNTE` 目录，EXE 双击后打开本地 WebUI。
包内包含 Python、浏览器、前端与 OCR 模型；目标机器无需安装 Python 或 Node。
`_internal` 目录必须与 EXE 一同保留。用户数据在程序目录之外，更新发行包时保留。
当前为未签名的开发包。

本仓库的 `Start-CloudNTE.cmd` 双击启动发行包并沿用项目 `.data` 中的账号和登录态。
直接双击 EXE 则使用 `%LOCALAPPDATA%\CloudNTE`。两者的数据目录不同；切换前先退出原服务，不要同时打开同一账号目录。

## 检查与诊断

```powershell
uv run ruff check .
uv run pytest
npm --prefix frontend test
npm --prefix frontend run build
uv run python scripts/probe_public.py
uv run python scripts/probe_public.py --headed
```

浏览器测试使用本地合成页面，验证截图、点击、键盘释放、相对输入及三次 profile 重启。
`probe_public.py` 只打开官方首页、检查 SDK 媒体能力，不登录、不进入游戏。
WebUI 验收脚本 `smoke_ui.py` 使用端口 8766 和 `build/ui-smoke-data` 下的独立测试数据。
运行详情显示结构化日志，系统诊断显示版本、浏览器状态、OCR 状态及最新 CPU/内存指标。
CPU 百分比按进程树采样，100% 约代表占用一个逻辑核；首个采样可能为零。OCR 冷启动与热运行延迟应分别测量。
`uv run python scripts/run_status.py` 可查看当前任务与排队指标；不会输出管理口令。
`uv run python scripts/process_guard_smoke.py` 会启动独立测试浏览器，强制结束测试 Worker 并检查子进程回收。
`uv run python scripts/remote_input_smoke.py` 用独立数据和本地合成滑块，验证桌面鼠标、移动端触摸、手机号自动填入和裁剪坐标映射，不操作真实验证码。

参数和接口结构见 [架构说明](docs/architecture.md)，实测范围见 [验收记录](docs/acceptance.md)。
生产使用真正的无头 Chrome；有头测试成功不能替代无头视频与操控验收。

生产无头视口固定为 1920×1080。有头调试按桌面可用空间选择 16:9 视口并居中窗口；例如 1536×912 的可用桌面使用 1280×720 内容区。画面裁剪与鼠标坐标跟随实际视口，不依赖 Windows 显示缩放比例手动换算。
