# Cloud NTE · 云异环助手

[在线使用手册（Netlify 主站）](https://cloudnte.netlify.app/) · [每周计划](https://cloudnte.netlify.app/guide/week.html) · [清体力与周本](https://cloudnte.netlify.app/guide/stamina.html) · [配队与出招策略](https://cloudnte.netlify.app/strategies/) · [GitHub Pages 备用站](https://alphaply.github.io/cloud-nte-docs/) · [公开路线图](ROADMAP.md)

基于浏览器自动化与本地视觉识别的**云异环多账号控制面板**。集中管理多账号登录态、云时长余额、每周定时计划、远程验证码接管、消息通知及录像日志导出。

![账号控制台中的免费时长、付费时长与畅玩卡](docs/images/webui/accounts.png)

## 核心功能与界面一览

- **多账号与云时长管理**：独立浏览器 Profile 隔离登录态与通行证 UID，自动采集免费/付费时长与畅玩卡到期时间，支持单账号分享链接。
- **每周计划与游戏模块**可按星期和早晚时段编排清体力、周本、追猎、收菜、物流派遣、即刻落槌收益、赠礼、邮件与喷泉签到等。新添加的按需模块[即刻落槌竞价](docs/auction.md)预选零支出分红一局，可选每轮固定出价 10,000、盈利优先或红品优先。旧观察配置仍不匹配。在账号活动中查看逐局收支、每轮出价与红品记录。
- **远程登录接管与安全边界**：WebSocket 实时裁剪推流（约 2 FPS）供人工完成滑块与短信验证；异常或登录失效自动释放键鼠并安全退避。
- **通知推送与录像日志**：支持 Server 酱、PushPlus 与自定义 Webhook 汇总推送；按需保存 WebM 录像与 UTF-8 JSONL 日志。

| 每周计划编排 | 模块选择与参数设置 |
| :---: | :---: |
| ![每周计划中的时段、执行顺序与待选模块](docs/images/webui/weekly-plan.png) | ![待选模块的独立图标、说明和添加按钮](docs/images/webui/module-picker.png) |
| **全局与单账号通知** | **执行结果、WebM 录像与日志导出** |
| ![主账号单独使用 Webhook，订阅四种结束状态](docs/images/webui/notifications.png) | ![执行详情中的 WebM 录像与 JSONL 日志下载入口](docs/images/webui/run-files.png) |

## 技术栈与系统架构

| 层级 | 核心技术与版本 | 说明 |
| --- | --- | --- |
| **后端控制面** | Python 3.12 · FastAPI · SQLite (WAL) · Alembic · APScheduler | 任务调度、账号/计划存储、鉴权会话与 SSE/WebSocket 推送 |
| **前端 WebUI** | Vue 3.5 · TypeScript · Naive UI · Vite 6 | 构建为静态产物由控制服务直接托管，运行时无需 Node.js |
| **浏览器与视觉** | Playwright · Chrome for Testing `159.0.8154.6` · OpenCV · RapidOCR (ONNX CPU) | 固定版本完整浏览器、视频帧裁剪取样、CPU OCR 识别与键鼠控制 |
| **环境与部署** | Docker Compose v2 (`linux/amd64`、`linux/arm64`) · `uv 0.8.14` | 容器开箱即用；源码运行自动引导 `uv`/Python/Node/Chrome/OCR，无需预装 |

```mermaid
flowchart LR
    UI["Vue 3 WebUI"] <-->|"REST / SSE / WebSocket"| API["FastAPI 控制服务"]
    API <--> DB[("SQLite (WAL)")]
    SCH["APScheduler 定时调度"] --> API
    API -->|"spawn / 有界 IPC"| WK["单个执行 Worker"]
    WK -->|"Playwright"| CH["Chrome 159 (独立 Profile)"]
    CH -->|"视频帧 / 截图"| VIS["OpenCV + RapidOCR (CPU)"]
    VIS -->|"状态识别"| WK
```

## 下载并启动

**桌面版（试用）**  [版本发布页](https://github.com/alphaply/cloud-nte-script/releases)中若有 `Cloud-NTE-*` 安装包，可按系统和芯片选择 Windows、macOS 或 Linux 版本。双击图标启动，首次联网准备运行环境。关闭窗口后默认在系统托盘继续执行，彻底退出请选择「安全退出」。[桌面安装、数据目录与开发说明](docs/desktop-shell.md)

工作台顶部可切换「游戏账号」和「塔吉多签到」。首次登录后，在「执行计划 → 每周排班」选择「套用推荐预设」，预览模块后追加手动时段，核对草稿并保存。只想试一次，可在账号卡片点「运行」后填入临时清单。

**普通电脑推荐下载源码 ZIP。** 打开 [正式版本列表](https://github.com/alphaply/cloud-nte-script/tags)，选择最新版本的 **zip**，解压到一个固定目录。第一次启动需要联网，启动器会准备 Python、前端、浏览器和识别模型。

| 你的设备 | 在解压目录中操作 |
| --- | --- |
| Windows 64 位 | 双击 `Start-CloudNTE.cmd` 或 `start.bat`。如果 Windows 提示下载的脚本被阻止，在 ZIP 的属性中选择「解除锁定」后重新解压。 |
| Apple Silicon Mac，macOS 14 或以上 | 双击 `Start.command`。也可以在终端运行 `sh start.sh`。 |
| Linux x86_64，glibc | 在桌面环境中允许启动后双击 `Start-CloudNTE.desktop`，或运行 `sh start.sh`。首次缺少浏览器系统库时按提示安装。 |
| 使用 Docker 的电脑或 NAS | 安装 Docker 和 Compose v2。下载单个 [compose.yaml](compose.yaml) 到固定目录，在该目录运行 `docker compose up -d --pull always --wait app`。已有完整源码时，Windows 也可用 `start.bat image`，macOS / Linux 可用 `sh start.sh image`。 |

服务就绪后打开 [本机控制台](http://127.0.0.1:8765)。NAS 默认只监听宿主机回环地址，局域网访问见[部署指南](docs/deployment.md#访问配置与-nas-性能)。

**启动云诊断台**  先在工作台登录游戏账号，再点右上角「云诊断台」或账号卡片的「诊断」。[独立页面](http://127.0.0.1:8765/console)会复用管理登录。选择账号和时长后点「启动诊断」，就能看画面、接管键鼠、录制示范、热加载步骤或使用[视觉游戏 Agent](docs/game-agent.md#配置模型)。关标签页会保留会话，使用完请点「结束诊断」。详细操作见[实机诊断说明](docs/live-debugging.md)。

启动前就能配置模型。Worker 看画面并操作键鼠，可选的 [Planner](docs/game-agent.md#用-planner-监督-worker) 负责指路、受阻改道和收尾核对。开启规划会额外调用模型。两者都可以在游戏中切换。

**以后怎么更新？** 从 v0.1.4.19 开始，ZIP 用户用原目录的启动入口新开服务时会自动检查正式版本。无参数双击会优先打开本机已运行的 WebUI。有新版时另存源码、准备依赖，沿用原有账号和计划。Docker 用户在任务空闲时再次执行上表的命令，就会拉取镜像并更新同一个服务。旧版 ZIP 的迁移、固定版本和 NAS 定时更新见[更新说明](docs/deployment.md#源码-zip-更新)。

## 上手四步

1. **添加账号并登录**：在「账号控制台」添加账号并点「保存并登录」，通过远程接管画面完成官方验证码与短信验证；随后点「更新数据」采集云时长余额。
2. **配置常用参数与周计划**：在「常用配置」设定账号默认参数，在「每周计划」选择星期/时段并添加模块、调整执行顺序后保存。
3. **立即或定时执行**：点击「立即执行此时段」手动触发，或开启定时执行；前往「任务与日志」实时查看进度与结果。
4. **开启通知与录像**：在「系统设置」配置 Server 酱 / PushPlus / Webhook 与录像保留期，任务结束后即可推送汇总并下载 WebM 录像与 JSONL 日志。

## 文档导航

| 文档 | 内容说明 |
| --- | --- |
| [部署与运行指南](docs/deployment.md) | 源码自动引导细节、启动参数、Docker Compose 配置、备份与升级 |
| [WebUI 使用指南](docs/webui-guide.md) | 账号控制台、模块图标、周计划、通知模板与录像导出图文说明 |
| [架构与开发约定](docs/architecture.md) | 进程模型、任务协议、视觉与自动战斗边界、安全模型 |
| [多账号与分享权限](docs/multi-account-cloud.md) | 总管理口令、账号分享链接与权限隔离 |
| [模块参数说明](docs/simple-task-settings.md) | 各游戏模块参数含义与培养优先逻辑 |
| [游戏模块适配记录](docs/browser-game-modules.md) | 各模块实机适配细节与已知边界 |
| [实机诊断说明](docs/live-debugging.md) | `inspect_game_ui.py` 常驻诊断台与联调流程 |
| [本机剧情与跑图 Agent（实验）](docs/game-agent.md) | 视觉模型接入、无账号回放、诊断台操作和实测延迟 |
| [实机验收记录](docs/acceptance.md) | 各版本与模块的实机验收记录 |
| [公开路线图](ROADMAP.md) | 近期开发规划、重点事项与社区反馈入口 |
| [贡献指南](CONTRIBUTING.md) | 本地开发环境、检查与测试命令、PR 规范与隐私红线 |
| [安全说明](SECURITY.md) | 账号隐私边界、自部署安全建议与漏洞私密上报渠道 |
| [行为准则](CODE_OF_CONDUCT.md) | 开源社区交流与协作行为规范 |

<details>
<summary>开发检查与测试命令</summary>

```powershell
uv run ruff check .
uv run pytest
npm --prefix frontend test
npm --prefix frontend run build
uv run python scripts/probe_public.py
```

详细联调规范与诊断脚本说明请见 [架构与开发约定](docs/architecture.md) 与 [实机诊断说明](docs/live-debugging.md)。

</details>
