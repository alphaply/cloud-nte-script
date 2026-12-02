# 部署与运行

首次需要能访问 Git 仓库、Python 和 npm 软件源、Chrome for Testing 及 RapidOCR 模型下载地址。源码启动器优先采用已有的 uv 和 Node.js 22 及以上版本，缺少的 uv 或 Node.js 会下载到仓库的 `.bootstrap`。Python 3.12 由 uv 准备，项目依赖保存在 `.venv`。后续启动校验本地缓存，源码或依赖变化时才重新构建 WebUI。

## 获取代码

在有仓库访问权的终端执行以下命令。已有工作副本可直接进入项目目录。

```sh
git clone https://github.com/alphaply/cloud-nte-script.git
cd cloud-nte-script
```

## Windows 源码运行

适用于 Windows x64。双击根目录的 `start.bat`，或在 PowerShell 执行以下命令。启动器使用系统自带的 Windows PowerShell。管理页面就绪后会打开默认浏览器。

```powershell
.\start.bat
```

从旧版继续使用 `Start-CloudNTE.cmd` 也可以。项目中存在 `dist\CloudNTE\CloudNTE.exe` 时，它启动打包版。纯源码目录会调用 `start.bat`。需要保留原来账号时，可显式传入原数据目录。

```powershell
.\start.bat --data-dir "D:\Cloud NTE\data" --port 8876 --no-open
```

## macOS 源码运行

原生入口适用于 macOS 14 及以上的 Apple Silicon Mac。在 Finder 双击根目录的 `Start.command`。也可以在终端执行以下命令。`uname -m` 应显示 `arm64`。Intel Mac 可使用支持 `linux/amd64` 的 Docker 环境。

```sh
./start.sh
```

## Linux 源码运行

适用于 x86_64、glibc 系统。请使用普通用户执行，有桌面环境时会打开浏览器，无桌面时使用终端打印的地址。在 Debian 或 Ubuntu 上，若 Chrome 缺少系统动态库，启动器会报告缺失项并通过 Playwright 安装依赖，安装时可能需要输入 sudo 密码。

```sh
./start.sh
```

若在无人值守环境中提示缺库，可先在交互终端执行 `.venv/bin/playwright install-deps chromium`，再运行 `./start.sh --no-open`。其他架构可选支持 `linux/amd64` 的 Docker 主机。

## 源码启动选项与数据

默认管理地址为 [本机 8765 端口](http://127.0.0.1:8765)。有桌面时也可指定 `--no-open` 只启动服务。关闭服务前先等待正在运行的任务结束，再在启动终端按 `Ctrl+C`。

| 参数 | 用途 |
| --- | --- |
| `--port 8876` | 改用本机 8876 端口 |
| `--no-open` | 由用户自行打开浏览器 |
| `--data-dir "路径"` | 指向已有账号、登录态、计划和诊断文件目录，也可用 `CLOUD_NTE_DATA_DIR` |
| `--runtime-dir "路径"` | 指定 Chrome 与 OCR 的存放目录 |
| `--prepare-only` | 下载或复用依赖并构建 WebUI，完成后退出 |

| 仓库内的默认位置 | 内容 |
| --- | --- |
| `.data/` | 账号数据库、浏览器登录态、运行记录、保存的诊断文件 |
| `.runtime/` | 固定版本的 Chrome 和 CPU OCR 模型 |
| `.bootstrap/` | 启动器下载的本地工具与前端构建缓存 |
| `.venv/`、`frontend/dist/` | Python 环境与提供给浏览器的 WebUI |

只有直接执行 `cloud-nte` 且未配置数据目录时，才使用操作系统的用户数据目录。新版启动器默认使用仓库的 `.data`。从旧部署迁移时，先停止旧服务，将 `--data-dir` 指向已有目录。升级源码前备份整个数据目录，在同一工作副本执行 `git pull --ff-only`，然后重新运行该平台的启动入口。

## Docker Compose

Windows 和 macOS 使用支持 Linux 容器的 Docker Desktop，Linux 可使用 Docker Engine 配合 Compose v2。`docker compose version` 应能成功执行。Docker 会在镜像内构建 WebUI、安装 Python 和 Chrome、准备 OCR。镜像目标为 `linux/amd64`，Apple Silicon 需要启用对应的仿真支持。

| 宿主系统 | 构建并后台启动 |
| --- | --- |
| Windows PowerShell | `.\start.bat docker` |
| macOS 或 Linux | `./start.sh docker` |

启动器执行 `docker compose up --build --detach --wait app`，传入当前 Git 提交并等待健康检查，然后打印实际映射地址。默认使用 [本机 8765 端口](http://127.0.0.1:8765)。运行环境与构建提交可在「系统设置 → 运行环境」查看。

需要自定义部署时，首次将 `.env.example` 复制为 `.env`。PowerShell 执行 `Copy-Item .env.example .env`，macOS 或 Linux 执行 `cp .env.example .env`。以后继续使用现有文件。

| Compose 设置 | 默认值与用途 |
| --- | --- |
| `CLOUD_NTE_PORT` | `8765`，宿主仅绑定 `127.0.0.1` |
| `CLOUD_NTE_IMAGE_REPOSITORY`、`CLOUD_NTE_IMAGE_TAG` | 本地构建的镜像名默认为 `cloud-nte:0.1.0-local` |
| `CLOUD_NTE_CPU_LIMIT`、`CLOUD_NTE_MEMORY_LIMIT`、`CLOUD_NTE_SHM_SIZE` | 默认 4 核、6 GiB 内存、1 GiB 共享内存 |
| `CLOUD_NTE_AUTH_ENABLED` | 留空采用已保存的界面设置。显式 `true` 或 `false` 会固定访问模式 |
| `CLOUD_NTE_COOKIE_SECURE` | 默认 `false`，通过 HTTPS 反向代理访问时可设为 `true` |

```sh
docker compose ps
docker compose logs --tail=100 app
docker compose stop app
docker compose start app
```

容器使用非 root 用户运行 Chrome，浏览器沙箱依赖仓库内的 `packaging/docker/playwright-seccomp.json`。数据挂在 `/data` 的命名卷中。继续使用相同的 Compose 项目名和数据卷，更新镜像后账号和登录态会沿用。源码的 `.data` 与默认 Compose 卷是两个独立位置。[Compose 启动与健康等待](https://docs.docker.com/reference/cli/docker/compose/up/)

### 备份与更新

等待任务结束，停止服务后复制完整的 `/data` 到一个新的备份目录。以下命令应在同一 Compose 项目目录执行。

```sh
docker compose stop app
docker compose cp app:/data/. ./cloud-nte-backup
docker compose start app
```

源码构建的部署可在备份后执行 `git pull --ff-only`，再运行本平台的 `docker` 启动入口。直接调用 Compose 时也可手动设置 `BUILD_SHA` 为 `git rev-parse HEAD` 的结果，构建信息才会显示该提交。首次访问默认为免口令，准备对外使用时可先在「系统设置 → 访问设置」设置管理口令，再从账号卡片创建限定到该账号的分享链接。

## 私有 GitHub 流程

已有发行镜像时，可直接部署 Git 标签对应的 `ghcr.io/alphaply/cloud-nte-script`。使用有软件包读取权限的 GitHub 账号按终端提示登录。

```sh
docker login ghcr.io
```

在 `.env` 中把镜像仓库设置为 `ghcr.io/alphaply/cloud-nte-script`，把镜像标签替换为仓库中已经发布的实际 Git 标签。

```dotenv
CLOUD_NTE_IMAGE_REPOSITORY=ghcr.io/alphaply/cloud-nte-script
CLOUD_NTE_IMAGE_TAG=<已发布的 Git 标签>
```

```sh
docker compose pull app
docker compose up -d --no-build --wait app
```

发布维护者从打标签的同一提交构建 `linux/amd64` 镜像，把完整提交 SHA 作为 `BUILD_SHA` 传入，以相同标签推送私有仓库，并核对远端摘要和页面显示的构建提交。使用本地源码启动器的 `docker` 模式会重新构建当前工作副本。

## 常见问题

| 现象 | 怎么处理 |
| --- | --- |
| 首次启动停在下载阶段 | 保留终端查看正在获取的资源。检查到 GitHub、Python / npm 软件源、nodejs.org、Google Chrome for Testing 和 RapidOCR 模型源的连通性，恢复网络后重新执行原命令 |
| 端口已占用 | 源码传 `--port 8876`。Compose 在 `.env` 设置 `CLOUD_NTE_PORT=8876` 后重新运行 Docker 启动入口 |
| WebUI 能打开，云游戏无法启动 | 查看「系统设置 → 运行环境」中的浏览器和 CPU OCR 状态，再打开对应任务的诊断日志 |
| 重启后显示空账号列表 | 核对启动终端打印的数据路径，或核对 Compose 项目名和 `/data` 挂载的卷。停止服务后指向原数据位置再启动 |
| 仅需确认部署 | 访问 `/api/v1/health` 确认服务已响应，在「系统设置」核对构建提交、浏览器和 OCR |

首次添加账号、配置通知与导出录像，请看[WebUI 图文指南](webui-guide.md)。
