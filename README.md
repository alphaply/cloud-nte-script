# Cloud NTE · 云异环助手

基于浏览器自动化与本地视觉识别的**云异环多账号控制面板**。集中管理多账号登录态、云时长余额、每周定时计划、远程验证码接管、消息通知及录像日志导出。

![账号控制台中的免费时长、付费时长与畅玩卡](docs/images/webui/accounts.png)

## 核心功能与界面一览

- **多账号与云时长管理**：独立浏览器 Profile 隔离登录态与通行证 UID，自动采集免费/付费时长与畅玩卡到期时间，支持单账号分享链接。
- **每周计划与 17 种游戏模块**：按星期与早/晚时段编排执行顺序，支持培养优先清体力、周本、追猎、收菜、物流派遣、即刻落槌、赠礼、邮件与喷泉签到等。
- **远程登录接管与安全边界**：WebSocket 实时裁剪推流（约 2 FPS）供人工完成滑块与短信验证；异常或登录失效自动释放键鼠并安全退避。
- **通知推送与录像日志**：支持 Server 酱、PushPlus 与自定义 Webhook 汇总推送；按需保存 WebM 录像与 UTF-8 JSONL 日志。

| 每周计划编排 | 17 种独立图标模块 |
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
| **环境与部署** | Docker Compose v2 (`linux/amd64`) · `uv 0.8.14` | 容器开箱即用；源码运行自动引导 `uv`/Python/Node/Chrome/OCR，无需预装 |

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

## 快速部署（自动配环境，无需预装 `uv`）

| 部署方式 | 适用场景 | 宿主机要求 | 是否自动配置环境 |
| --- | --- | --- | --- |
| **Docker 单文件部署（推荐）** | 服务器、NAS、Linux/Windows 后台常驻 | Docker + Compose v2 | 镜像内置全套环境，开箱即用 |
| **本机源码一键启动** | Windows / Apple Silicon Mac / Linux 直接运行 | 仅需网络连通 | 首次自动下载 `uv 0.8.14`、Python 3.12、Node.js 22+、WebUI、Chrome `159` 与 OCR |
| **从源码构建容器** | 本机验证未发版的容器改动 | Docker + Git | 自动以当前 Git 提交构建 `linux/amd64` 镜像并启动 |

### 方式一：Docker 单文件部署

将 [compose.yaml](compose.yaml) 保存到部署目录。默认镜像为 `ghcr.io/alphaply/cloud-nte-script:latest`。GHCR 包为私有时，请先登录 GHCR。[登录步骤](docs/deployment.md#首次启动)

```sh
docker compose up -d --wait
```

服务就绪后打开 [本机管理界面](http://127.0.0.1:8765)。日常更新可执行 `docker compose pull app && docker compose up -d --wait`，停止使用 `docker compose stop app`。

#### NAS 访问与 OCR 配置

在 `compose.yaml` 的 `services.app.environment` 中填写 `CLOUD_NTE_AUTH_PASSWORD` 或 `CLOUD_NTE_AUTH_TOKEN` 即可开启访问验证。WebUI 可用口令或令牌登录，API 支持 `Authorization: Bearer <令牌>`。全新数据卷且访问配置留空时，首次可直接进入 WebUI，再到「系统设置 → 访问与分享」开启口令。

NAS 识别较慢时，可将 `CLOUD_NTE_OCR_PROFILE` 设为 `"low_cpu"`。`CLOUD_NTE_TITLE_TIMEOUT_SECONDS` 默认 `"120"`，`CLOUD_NTE_WORLD_LOAD_TIMEOUT_SECONDS` 默认 `"180"`，后者从首次点击「进入游戏」起独立计时。配置方式、访问开关优先级和排查步骤见 [Docker Compose 部署说明](docs/deployment.md#访问配置与-nas-性能)。

### 方式二：克隆后运行当前源码

```sh
git clone https://github.com/alphaply/cloud-nte-script.git
cd cloud-nte-script
```

在项目根目录运行对应入口，首次启动会自动在项目内 `.bootstrap/`、`.venv/` 与 `.runtime/` 完成环境准备：

| 运行平台 | 启动命令 |
| --- | --- |
| **Windows x64** | 双击 `start.bat`，或在 PowerShell 执行 `.\start.bat` |
| **macOS (Apple Silicon, 14+)** | 双击 `Start.command`，或在终端执行 `./start.sh` |
| **Linux (x86_64, glibc)** | 在终端执行 `./start.sh`（缺系统库时按提示安装 Playwright 依赖） |
| **从当前源码构建 Linux 容器** | Windows 执行 `.\start.bat docker`；macOS / Linux 执行 `./start.sh docker` |

打开 [本机管理界面](http://127.0.0.1:8765)。源码模式随终端运行，按 `Ctrl+C` 停止。更多端口、备份与升级说明见 [部署与运行指南](docs/deployment.md)。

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
| [实机验收记录](docs/acceptance.md) | 各版本与模块的实机验收记录 |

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
