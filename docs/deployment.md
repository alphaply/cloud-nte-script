# 部署与运行

支持 **Docker 容器**与**本机源码**两种运行方式，均**不需要预先安装 `uv`、Python 或 Node.js**。使用发行镜像可直接跳到 [Docker Compose 单文件部署](#docker-compose)。

## 部署方式总览

| 部署方式 | 宿主机依赖 | 环境准备位置 | 适合场景 |
| --- | --- | --- | --- |
| **Docker 发行镜像** | Docker + Compose v2 | 容器内预打包（Python 3.12 + WebUI + Chrome 或 Chromium + RapidOCR） | 生产常驻、服务器、NAS、免配环境 |
| **本机源码一键启动** | 网络连通（Linux 首次可能需要 `sudo` 装 Chrome 系统库） | 自动引导至仓库 `.bootstrap/`、`.venv/`、`.runtime/` 与 `frontend/dist/` | 本地日常使用、开发调试 |
| **源码构建 Docker 镜像** | Docker + Compose v2 | 从完整源码目录构建 `linux/amd64` 镜像 `cloud-nte:0.1.0-local` | 本机验收容器改动 |

```mermaid
flowchart TD
    Start["选择部署方式"] --> Mode{"Docker 还是本机源码？"}
    Mode -->|"Docker 发行镜像"| DC["docker compose up -d --wait"]
    DC --> Ready["访问 http://127.0.0.1:8765"]
    Mode -->|"本机源码 (start.bat / start.sh)"| UV{"本机是否已有 uv？"}
    UV -->|"无"| DLUV["自动下载 uv 0.8.14 到 .bootstrap/uv"]
    UV -->|"有"| PY["uv 自动准备 Python 3.12 与 .venv"]
    DLUV --> PY
    PY --> FE["自动补齐 Node.js 22+ 并构建 WebUI"]
    FE --> RT["自动下载 Chrome 159.0.8154.6 与 RapidOCR 到 .runtime/"]
    RT --> Ready
```

> [!NOTE]
> 从源码首次启动需要能访问 GitHub、Python 与 npm 软件源、nodejs.org、Chrome for Testing 及 RapidOCR 模型下载地址。启动器优先复用系统已有的 `uv` 与 Node.js 22+，缺失时自动下载至 `.bootstrap/`；后续启动校验本地缓存，仅在源码或依赖变更时重建 WebUI。

## 获取代码

普通用户从 [GitHub 版本列表](https://github.com/alphaply/cloud-nte-script/tags) 下载最新正式标签的 **zip**，解压到固定目录。源码启动器随项目提供。Docker 单文件部署只需保存 [compose.yaml](../compose.yaml)。开发者也可以使用 Git 克隆仓库。

## Windows 源码运行

适用于 Windows x64。双击根目录的 `start.bat`，或在 PowerShell 执行以下命令（使用系统自带 Windows PowerShell，就绪后自动打开默认浏览器）：

```powershell
.\start.bat
```

`Start-CloudNTE.cmd` 在有源码时优先调用 `start.bat`，旧安装仅有 `dist\CloudNTE\CloudNTE.exe` 时继续使用该程序。需要沿用已有账号数据时，可显式传入原数据目录。

```powershell
.\start.bat --data-dir "D:\Cloud NTE\data" --port 8876 --no-open
```

## macOS 源码运行

原生入口适用于 macOS 14 及以上的 Apple Silicon Mac（`uname -m` 为 `arm64`）。在 Finder 双击 `Start.command`，或在终端执行：

```sh
./start.sh
```

> Intel Mac 请使用支持 `linux/amd64` 仿真的 Docker 环境运行。

## Linux 源码运行

适用于 x86_64、glibc 系统。桌面环境可双击 `Start-CloudNTE.desktop`，首次解压后可在文件属性中允许执行，按桌面环境提示允许启动。此文件通过 [Desktop Entry 的 `%k`](https://specifications.freedesktop.org/desktop-entry/latest/exec-variables.html) 定位同目录下的 `start.sh`，请勿单独移动。也可以用普通用户在终端执行以下命令。无桌面时直接访问终端打印的地址。

```sh
./start.sh
```

在 Debian 或 Ubuntu 上，若 Chrome 缺少系统动态库，启动器会检测并通过 Playwright 安装依赖（可能需要输入 `sudo` 密码）。无人值守环境可提前在交互终端执行一次：

```sh
.venv/bin/playwright install-deps chromium
./start.sh --no-open
```

## 源码启动选项与数据

默认管理地址为 [http://127.0.0.1:8765](http://127.0.0.1:8765)。关闭服务前请先等待运行中的任务结束，再在终端按 `Ctrl+C`。

| 参数 | 用途 |
| --- | --- |
| `--port 8876` | 指定监听端口（默认 `8765`） |
| `--no-open` | 启动后不自动打开浏览器 |
| `--no-update` | 本次启动跳过自动更新检查（等同于设置 `CLOUD_NTE_AUTO_UPDATE=0`） |
| `--data-dir "路径"` | 指定账号数据库、登录态、计划与诊断文件目录（也可通过 `CLOUD_NTE_DATA_DIR` 设置） |
| `--runtime-dir "路径"` | 指定 Chrome 与 OCR 模型目录 |
| `--prepare-only` | 仅下载/复用依赖并构建 WebUI，完成后退出 |

| 仓库内默认目录 | 说明 |
| --- | --- |
| `.data/` | 账号数据库、浏览器登录态、运行记录、录像与诊断文件 |
| `.runtime/` | 固定版本 Chrome `159.0.8154.6` 与 RapidOCR（ONNX CPU）模型 |
| `.bootstrap/` | 启动器自动下载的 `uv 0.8.14`、Node.js 与前端构建缓存 |
| `.venv/`、`frontend/dist/` | Python 3.12 虚拟环境与构建好的 WebUI 静态产物 |

只有直接运行 `cloud-nte` 命令且未指定数据目录时才使用操作系统默认用户目录；源码启动器默认使用仓库内的 `.data/`。

## 打开云诊断台

Windows 双击 `Start-CloudNTE.cmd`，macOS 双击 `Start.command`，Linux 双击 `Start-CloudNTE.desktop`。这些入口先打开 WebUI。无参数启动时，会检查本机回环地址上 Cloud NTE 的健康和管理接口，已在运行时直接打开浏览器。指定数据目录、命令行参数或其他主机时仍走相应的启动流程。升级前请先正常退出旧服务。

在工作台完成管理登录和游戏账号登录，点击「云诊断台」打开同一站点下的 `/console`。管理服务继续运行。Docker 版已内置诊断程序，无需映射额外端口。反向代理应将 `/console`、`/api/`、`/c/` 和 `/ro/` 转给同一个服务，保留原 Host 并支持 WebSocket 升级。控制链接与旁观链接包含临时令牌，应避免将完整路径写入代理日志。仅在可信网络或 HTTPS 中使用，远程访问前请设管理口令。

使用默认启动器时诊断台沿用主服务的数据目录。需要在容器里热加载正在修改的源码时，把当前仓库的 `src` 和 `scripts` 分别只读挂载到 `/app/src` 和 `/app/scripts`。前端源码更新后运行 `npm --prefix frontend run build:console`，再刷新诊断台页面。修改启动脚本或浏览器参数后结束并重开诊断。详见[实机诊断说明](live-debugging.md)。

## 源码 ZIP 更新

使用 `start.bat`、`./start.sh` 或 `cloud-nte` 新启动服务前，自动更新按运行形态分流（复用正在运行的 WebUI 或传入 `--prepare-only` 时跳过）：

- **`zip` 预构建包**：从 GitHub Release 拉取预构建 ZIP（已含主 WebUI 与诊断台静态产物，无需 Node.js），经多镜像测速与强制 SHA256 校验后覆盖应用代码；白名单保护 `data/`、`.data/`、`.env`、`.venv`、`.runtime/`、`.bootstrap/` 等用户与运行数据。新版本启动自检失败时，自动从 `.update_backup/` 回滚并跳过该故障版本。
- **`git` 工作副本**：仅在干净的 `main` 分支上走 `git merge --ff-only`；位于其他分支或存在未提交改动时自动跳过，避免干扰本地开发。
- **`docker` 容器**：仅检测并提示镜像更新命令（`docker compose pull app && docker compose up -d --wait app`），不在容器内覆盖文件。
- **跳过或固定版本**：启动时传 `--no-update`，或设置环境变量 `CLOUD_NTE_AUTO_UPDATE=0`；也可在 WebUI「系统设置」调整自动更新开关与自定义镜像前缀。服务运行期间不会自行重启，需等任务结束并关闭旧窗口后再启动。
- **从旧 ZIP 迁移**：等任务完成，关闭旧服务，备份旧目录中的 `.data/`；解压新版预构建 ZIP 后放回 `.data/` 启动即可，原有外置 `--data-dir` 路径继续沿用。

### 在线目录与更新清单

默认先访问 [Netlify 主站](https://cloudnte.netlify.app/)，失败后尝试 [GitHub Pages 备用站](https://alphaply.github.io/cloud-nte-docs/)。在「系统设置 → 在线资源」可调整目录来源和顺序。升级时只移除已退役的分发地址，保留其他来源、代理和自动同步设置。移除后没有可用条目时恢复双站默认值。两站离线时仍保留上次同步的本地目录。

自动更新按主备顺序读取 `downloads/updater/mirrors.json`。两个默认文档站只提供镜像列表。「系统设置 → 自动更新」可指定自定义站点根地址或单个 JSON 文件。留空时读取 `CLOUD_NTE_UPDATE_DOCS_URL`，已退役的地址按留空处理。自定义站点仍可提供 `downloads/updater/latest.json`。其后依次尝试直连发布根目录的 `latest.json`、GitHub 加速节点、GitHub Release 和 GitHub API。启动时检查和安装共用当次有效清单，离线时只显示缓存版本。

镜像列表保留 `mirrors` 中的 GitHub 反代前缀或 `{url}` 模板。可选的 `direct_mirrors` 只填发布根地址，例如单独的 R2 自定义域名。两组都支持字符串和带有 `url`、`enabled` 的对象。示例中的域名仅用于说明路径。

```json
{
  "schema_version": 1,
  "mirrors": ["https://proxy.example.org/"],
  "direct_mirrors": ["https://assets.example.org/releases/"]
}
```

直连源需提供 `/releases/latest.json` 和 `/releases/v1.0.4/cloud-nte-script-v1.0.4-prebuilt.zip` 这样的路径。清单沿用 Release 的文件名和 SHA-256。用户手动指定的 GitHub 镜像优先，自动源并发请求 ZIP 开头的小段数据并按响应速度排序。首字节超时或持续低于 64 KiB/s 时尝试下一来源，每次从头接收并校验完整 ZIP。直连源不参与 Git 拉取，在线目录的 `downloads/manifest.json` 无需改动。

## Docker Compose

单文件部署只需一份 [compose.yaml](../compose.yaml)，端口、镜像版本、环境变量与日志轮转均在同一文件维护。需要 Linux 容器及支持 `up --wait` 的 Docker Compose v2。从 `v0.1.4.46` 起，同一发行标签提供 `linux/amd64` 和 `linux/arm64`。新版单文件 Compose 由 Docker 根据宿主机选择架构。Intel 和 AMD 使用固定版本 Chrome，ARM64 NAS 与 Apple Silicon 使用 Debian Chromium。

如果旧版 Compose 固定了 AMD64，在 ARM64 设备上可在同目录的 `.env` 写入 `CLOUD_NTE_DOCKER_PLATFORM=linux/arm64`。若旧文件直接写了 `platform: linux/amd64`，请改成 `platform: linux/arm64` 或删掉该行。保留原目录、项目名和数据卷，执行 `docker compose pull app && docker compose up -d --wait app`。

### 首次启动

将 `compose.yaml` 放入部署目录并打开终端。下载了源码 ZIP 的用户可直接进入解压目录。

GHCR 包为私有时，先用具备包读取权限的 GitHub 账号运行 `docker login ghcr.io`。按提示输入 GitHub 用户名，并在密码提示中输入带 `read:packages` 权限的 GitHub Personal Access Token (classic)。

运行以下命令并等待健康检查通过。

```sh
docker compose up -d --wait
```

就绪后打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)，可在「系统设置 → 运行环境」核对构建提交、Chrome 版本与 OCR 状态。

### 常用配置项（`compose.yaml`）

| 设置项 | `compose.yaml` 位置 | 默认值与说明 |
| --- | --- | --- |
| **镜像与版本** | `services.app.image` | `ghcr.io/alphaply/cloud-nte-script:latest` |
| **本机访问端口** | `services.app.ports` | `127.0.0.1:8765:8765`，修改中间端口即可换绑 |
| **共享内存** | `services.app.shm_size` | 默认 `2gb`，防止无头 Chrome 崩溃；若容器 `/dev/shm` 小于 `1.5gb`，Linux 会自动启用 `--disable-dev-shm-usage`；`cpus` 与 `mem_limit` 默认不限制，可按需手动添加 |
| **数据持久化** | `volumes` 挂载 `/data` | 命名卷 `cloud-nte-data`，按 Compose 项目隔离 |
| **日志轮转** | `services.app.logging` | `json-file`，单文件上限 `20m`、最多保留 `3` 份 |
| **时区** | `services.app.environment.TZ` | `Asia/Shanghai` |
| **管理口令与访问令牌** | `CLOUD_NTE_AUTH_PASSWORD`、`CLOUD_NTE_AUTH_TOKEN` | 填写任一项即可用配置的值登录，两项可同时使用 |
| **访问开关** | `CLOUD_NTE_AUTH_ENABLED` | 留空时由已配置的凭据或 WebUI 已保存的设置决定 |
| **OCR 模式** | `CLOUD_NTE_OCR_PROFILE` | 默认 `"balanced"`，低性能设备可设为 `"low_cpu"` |
| **进场时限** | `CLOUD_NTE_TITLE_TIMEOUT_SECONDS`、`CLOUD_NTE_WORLD_LOAD_TIMEOUT_SECONDS` | 默认分别为 `"120"` 和 `"180"`，单位为秒 |
| **HTTPS 反向代理** | `CLOUD_NTE_COOKIE_SECURE` | 默认 `"false"`，通过 HTTPS 反代访问时改为 `"true"` |

修改后执行 `docker compose up -d --wait` 生效。

### 访问配置与 NAS 性能

从其他设备访问 NAS 时，先配置管理口令，再把端口映射的宿主地址从 `127.0.0.1` 改为 NAS 的局域网 IP，例如 `192.168.1.20:8765:8765`。重新执行 Compose 启动命令后，在同一局域网打开该地址。

编辑 `services.app.environment` 下对应的值。口令为 8–256 个字符，令牌为 8–256 个可用于 Bearer 请求头的字符。填写任一凭据会自动开启验证。两项同时填写时，WebUI 接受其中任一项，API 请求的 `Authorization: Bearer <令牌>` 使用访问令牌。应用使用部署配置中的值验证登录，修改启动凭据后，旧管理会话会失效。部署文件中的 `$` 可写成 `$$` 以保留字面值。[Compose 变量插值](https://docs.docker.com/reference/compose-file/interpolation/)

三项 `CLOUD_NTE_AUTH_*` 都留空时，新数据卷可直接访问，现有数据卷沿用 WebUI 已保存的设置。需要在首次访问后开启口令，可在「系统设置 → 访问与分享」中设置。显式设为 `"false"` 或 `"true"` 会固定访问开关，留空可将开关交回 WebUI。访问范围超过本机时，应在开放端口前先配置管理凭据，使用 HTTPS 反向代理时设置 `CLOUD_NTE_COOKIE_SECURE: "true"`。

在 Intel N100 等 4 核 NAS 上建议先用单账号，关闭游戏录像，在 `.env` 设置 `CLOUD_NTE_OCR_PROFILE=low_cpu`。`low_cpu` 固定单线程 OCR，给浏览器和视频解码留出余量。`balanced` 按 CPU 亲和性和 cgroup 配额取可用核数，小数向下取整，至少使用 1 个线程。

| 项目 | `balanced` | `low_cpu` |
| --- | --- | --- |
| OCR 推理线程（可用 2 核 / 4 核） | 2 / 3，最多 4 | 1 / 1 |
| 游戏任务 OpenCV 线程 | 最多 2 | 1 |
| 任务预览上限与最短取帧间隔 | 1280 × 720，0.10 秒 | 960 × 540，0.45 秒 |
| 常用界面提示默认等待 | 20 秒 | 35 秒 |

两档均保留原始游戏取帧分辨率和关键驾驶采样频率。小字识别保留有限放大，原尺寸窄条识别使用独立的长边上限。无头浏览器优先复用 `<canvas>` 从 `#gameVideo video` 取帧，失败时回退到 CDP 或标准截图。`low_cpu` 在 Linux 无头模式下还将 Chromium 栅格化线程设为 1。减少线程可能延长单次 OCR 等待。

Linux 无头浏览器未检测到可用 GPU 时，两档的游戏截图、任务预览和驾驶 HUD 都优先用 `VideoFrame.copyTo` 复用像素缓冲区，避免 Chromium 反复绘制视频时保留大量整帧共享内存。局部取帧可能多花少量复制时间。浏览器不支持该接口、帧格式不适用或复制失败时，自动回退到直接绘制视频。

性能档位不会给整个进程树设置硬上限。需要给宿主和其他服务留出资源时，可按可用容量启用 `compose.yaml` 中的限额示例（2 个逻辑核、3 GiB 内存、禁用额外交换空间）。限额过低时容器内进程仍可能被终止。更新前先结束任务，更新后在任务详情的「性能」页观察容器内存采样峰值。进程树 RSS 会重复计入 Chromium 的共享页，cgroup 采样则包含同组并发任务、管理服务和缓存。采样间隔约 5 秒，可能遗漏短暂峰值。判断重启原因还需核对宿主日志及容器的 OOM 事件。

**可选：启用核显硬解。** 在 Intel N100 / AMD 核显 NAS 上，取消 `compose.yaml` 中 `devices` 和 `- "/dev/dri:/dev/dri"` 两行的注释。若设备仅允许 `render` 或 `video` 组读写，在宿主机执行 `stat -c '%g' /dev/dri/renderD128`，取消 `group_add` 两行的注释，并将示例 `109` 换成查到的数字组 ID。执行 `docker compose up -d --wait` 重建容器。amd64 镜像已包含 Intel 和 Mesa 驱动；无头 Chromium 检测到可读写的 GPU 节点后会自动尝试 VA-API 解码，实际硬解取决于驱动和视频编码。未挂载或无读写权限时自动禁用 GPU。

标题按钮识别和首次点击后的进场加载各自计时。`CLOUD_NTE_TITLE_TIMEOUT_SECONDS` 可设为 30–600，`CLOUD_NTE_WORLD_LOAD_TIMEOUT_SECONDS` 可设为 30–900。云时长和任务总预算仍会限制整次运行。若日志已识别到加载百分比，可以凭失败截图和最后读到的百分比核对游戏卡在哪个阶段。

在「系统设置 → 运行环境」核对 OCR 模式和进场时限，在「访问与分享 → 执行资源」核对容器可用的逻辑 CPU、内存和建议并发。任务详情的「性能」页可比较取帧与 OCR 耗时。容器限额和宿主机上的其他进程也会影响这些耗时。[Docker 容器运行指标](https://docs.docker.com/engine/containers/runmetrics/)

单容器即可稳定运行，不需要把 Chromium 拆成独立容器；Playwright 通过本地管道通信与浏览器生命周期绑定，拆分容器会增加跨容器网络/IPC 延迟并丢失进程树级资源监控。本地源码运行（Windows / macOS）会直接利用宿主显卡硬件解码与系统内存，而 Docker 无头 Linux 容器在未挂载 `/dev/dri` 时会自动禁用无头 GPU 加速以避免软件合成与渲染进程崩溃，且性能监控中的 `tree_rss_mb` 统计的是整棵进程树（含 Chromium 多进程共享页）的 RSS 之和，因此数值通常高于任务管理器中的单进程独占内存。

> [!TIP]
> **从旧部署迁移**：先用 `docker compose images app` 核对原镜像并备份数据；若继续沿用本地源码镜像，可将 `services.app.image` 改为 `cloud-nte:0.1.0-local`，并用 `-p 原项目名` 接回原有数据卷。

### 停止、备份与更新

```sh
docker compose ps
docker compose logs --tail=100 app
docker compose stop app
docker compose start app
```

备份数据前先等待任务完成并停止服务，再导出 `/data`：

```sh
docker compose stop app
docker compose cp app:/data/. ./cloud-nte-backup
docker compose start app
```

默认追踪 `:latest` 标签时，直接拉取最新镜像并重建即可（命名卷会自动保留账号、计划与登录态）；若锁定了特定版本，可先修改 `compose.yaml` 中的 `services.app.image` 标签再执行：

```sh
docker compose pull app
docker compose up -d --wait
```

下载了源码的用户也可以在部署目录执行 `start.bat image` 或 `sh start.sh image` 完成相同步骤。使用同一目录和 Compose 项目名，端口、口令和数据卷会沿用。

**NAS 自动更新**：要无人值守更新，可在 NAS 的任务计划中选一个没有日常任务的维护时段，执行下面这一行（替换为首次安装目录，沿用原项目名和环境变量）。有新版时 Compose 会重建服务，运行中的任务会中断。手动固定镜像版本的用户需要改标签才会升版。

```sh
cd /volume1/docker/cloud-nte && docker compose up -d --pull always --wait app
```

### 从当前源码构建 Docker 镜像

在完整仓库根目录执行 `.\start.bat docker`（Windows）或 `./start.sh docker`（macOS / Linux），启动器会从当前目录构建 `cloud-nte:0.1.0-local` 并拉起 `app` 服务。

### Apple Silicon 原生 Docker 构建与验收

在完整源码目录执行以下命令。ARM64 使用 Debian 的 `/usr/bin/chromium`，可通过容器环境变量 `CLOUD_NTE_CHROME_PATH` 指定其他已安装的 ARM64 浏览器。amd64 继续使用固定版本的 Chrome for Testing。下列自检使用临时容器，不挂载账号目录，不连接游戏。

```sh
docker build --platform linux/arm64 -t cloud-nte:arm64-check .
docker run --rm --platform linux/arm64 --shm-size=2g --security-opt seccomp=unconfined \
  cloud-nte:arm64-check .venv/bin/python -c '
import asyncio, platform
from pathlib import Path
from cloud_nte.core.config import Settings
from cloud_nte.runtime.browser import BrowserSession
from cloud_nte.runtime.vision import Vision
from cloud_nte.game.modules.overworld_v2.vision import yolo_vehicle_model_available
from cloud_nte.game.modules.auction.templates import descriptors

async def check():
    settings = Settings()
    print(platform.machine(), settings.chrome_path)
    assert platform.machine() in {"aarch64", "arm64"}
    async with BrowserSession(settings.chrome_path, Path("/tmp/check-profile")) as browser:
        await browser.page.set_content("<p style=\"font-size:64px\">测试传送</p>")
        data = await browser.page.screenshot()
        print("BrowserSession", await browser.page.evaluate("navigator.userAgent"), len(data))
        vision = Vision(settings.runtime_dir)
        texts = vision.text(vision.decode(data))["texts"]
        print("RapidOCR", texts)
        assert "传送" in "".join(texts)
    assert yolo_vehicle_model_available()
    print("YOLO OK")
    assert {"出价", "确认出价", "regular", "italic"} <= descriptors().keys()
    print("auction OK")

asyncio.run(check())
'
```

如需启动管理页，先确认宿主机 8765 端口空闲。使用独立项目名可隔离数据卷。以下命令仅对本次启动选择本地镜像，日常拉取发行镜像的默认配置不变。

```sh
CLOUD_NTE_DOCKER_PLATFORM=linux/arm64 CLOUD_NTE_DOCKER_IMAGE=cloud-nte:arm64-check \
  docker compose -p nte-arm64 up -d --pull never --wait
curl -f http://127.0.0.1:8765/api/v1/health
docker compose -p nte-arm64 down
```

## 发版与镜像推送

本项目默认在功能或修复通过验收后直接发版。维护者递增版本号，将提交和 `v*` 版本标签推送到 GitHub（或手动触发 `.github/workflows/release.yml`），并在同一次发布中同步 GitHub Release 预构建包与 GHCR 镜像。用户明确指定仅做本地验证或暂缓发布时，按当次要求执行。

- **GitHub Release 预构建包**：推送 `v*` 标签或触发 `.github/workflows/release.yml` 后，CI 自动构建主 WebUI 与诊断台静态产物，生成预构建 ZIP、`latest.json` 与 `SHA256SUMS.txt` 并发布到 GitHub Release。本地发版前可执行 `uv run python scripts/build_release_zip.py` 验包。
- **国内加速镜像清单**由 `cloud-nte-docs` 仓库的 `docs/public/downloads/updater/mirrors.json`（体积 <1KB）维护。推送 `main` 后同步到 [Netlify 主站](https://cloudnte.netlify.app/downloads/updater/mirrors.json) 和 [GitHub Pages 备用站](https://alphaply.github.io/cloud-nte-docs/downloads/updater/mirrors.json)。**预构建 ZIP 只发布到 GitHub Release，禁止放入文档仓库或文档站**。
- **GHCR Docker 镜像**：从同一 Git 标签指向的提交同时构建 `linux/amd64` 和 `linux/arm64` 镜像，将完整提交 SHA 作为 `BUILD_SHA` 写入镜像。以同名版本标签推送至 `ghcr.io/alphaply/cloud-nte-script`，同时将 `latest` 标签更新到同一摘要。发版时核对两个标签的清单摘要、两个架构的版本与提交，以及管理页的构建提交。单文件 [compose.yaml](../compose.yaml) 默认追踪 `latest`。

手动推送前，执行 `docker login ghcr.io -u <GitHub 用户名>`，在密码提示中输入带 `write:packages` 权限的 GitHub Personal Access Token (classic)。[GHCR 认证说明](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#authenticating-to-the-container-registry)

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| **首次启动停在下载阶段** | 保持终端观察当前下载资源；检查 GitHub、Python/npm 源、nodejs.org、Chrome for Testing 与 RapidOCR 连通性后重试原命令 |
| **端口被占用** | 源码模式传 `--port 8876`；Docker 修改 `compose.yaml` 中 `127.0.0.1:8876:8765` 后重启 |
| **拉取镜像报 `unauthorized` / `denied`** | 确认 GHCR 上有目标标签。私有包需用有读取权限的账号登录。[登录步骤](#首次启动) |
| **WebUI 可打开但云游戏启动失败** | 到「系统设置 → 运行环境」检查浏览器与 CPU OCR 状态，再查看对应任务的诊断日志 |
| **NAS 进场已点击但加载超时** | 根据诊断图和加载百分比确认当前状态，必要时提高 `CLOUD_NTE_WORLD_LOAD_TIMEOUT_SECONDS`。如果任务性能页显示识别慢，可启用 `low_cpu` |
| **进图后浏览器操作失败** | 在任务结果中查看失败阶段、浏览器操作和画面来源。截图标为最后一帧时，按最后一次已取得的画面判断进度。没有按住按键时，短暂取帧异常会重试一次 |
| **Chromium 页面崩溃 (`browser_page_crashed`)** | 检查诊断详情中的 `shm_total_mb`、`shm_free_mb` 与 `mem_available_mb`。建议在 Compose 中保持 `shm_size: 2gb`；在低功耗 NAS 上使用 `CLOUD_NTE_OCR_PROFILE=low_cpu`、单并发执行，并关闭 `save_recordings`（浏览器端 WebM 软编码会显著增加渲染内存与 CPU 占用） |
| **重启后账号列表为空** | 核对终端打印的数据目录路径，或检查 Docker Compose 项目名与 `/data` 挂载卷是否一致 |
| **快速健康检查** | 请求 `/api/v1/health` 确认服务正常，在「系统设置」核对构建提交、浏览器与 OCR 状态 |

账号配置、通知模板与录像导出操作请继续阅读 [WebUI 使用指南](webui-guide.md)。
