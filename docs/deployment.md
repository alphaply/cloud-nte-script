# 部署与运行

使用发行镜像可直接跳到 [Docker Compose 单文件部署](#docker-compose)。

从源码运行时，首次需要能访问 Git 仓库、Python 和 npm 软件源、Chrome for Testing 及 RapidOCR 模型下载地址。启动器优先采用已有的 uv 和 Node.js 22 及以上版本，缺少的 uv 或 Node.js 会下载到仓库的 `.bootstrap`。Python 3.12 由 uv 准备，项目依赖保存在 `.venv`。后续启动校验本地缓存，源码或依赖变化时才重新构建 WebUI。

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

部署只需一份 [compose.yaml](../compose.yaml)。端口、镜像版本、资源限制、访问设置和浏览器沙箱规则都在这个文件中。使用 Linux 容器和支持 `up --wait` 的 Docker Compose v2。镜像平台为 `linux/amd64`，Apple Silicon 需支持 amd64 仿真。

### 首次启动

1. 将 `compose.yaml` 保存到固定目录，并在该目录打开终端。完整克隆仓库的用户直接进入仓库根目录即可。
2. 默认镜像位于私有 GHCR。有软件包读取权限的用户在新机器上先执行 `docker login ghcr.io`，按提示填写 GitHub 用户名和具有 `read:packages` 权限的凭据。Docker 负责保存登录信息。
3. **如果目录里只有这份 YAML**，首次执行下面的命令。它用同一个应用镜像，把 YAML 内嵌的沙箱规则写到 `packaging/docker/playwright-seccomp.json`。完整克隆已带有这份文件，可以直接进入下一步。

   ```sh
   docker compose run --rm prepare-browser
   ```

4. 启动服务并等待健康检查。

   ```sh
   docker compose up -d --wait
   ```

打开[本机管理页](http://127.0.0.1:8765)。在「系统设置 → 运行环境」可以核对构建提交、浏览器和 OCR。以后在同一目录运行 `docker compose up -d --wait` 即可。首次准备好沙箱规则后请保留生成的文件，Compose 在创建容器时从宿主机读取它，Chrome 在容器内以普通用户运行。

### 直接在 YAML 中修改设置

| 要修改的设置 | `compose.yaml` 中的位置 | 默认值 |
| --- | --- | --- |
| 镜像与版本 | 文件顶部的 `x-app-image` | `ghcr.io/alphaply/cloud-nte-script:v0.1.1`，应用和首次准备工具共用同一镜像 |
| 本机访问端口 | `services.app.ports` | `127.0.0.1:8765:8765`。改成 `127.0.0.1:8876:8765` 后从本机 8876 端口访问 |
| CPU、内存、共享内存 | `cpus`、`mem_limit`、`shm_size` | 4 核、6 GiB、1 GiB |
| 账号与登录数据 | `volumes` 挂载到 `/data` | 命名卷 `cloud-nte-data`，按 Compose 项目隔离 |
| 时区与访问方式 | `services.app.environment` | 默认 `Asia/Shanghai`。`CLOUD_NTE_AUTH_ENABLED` 留空，沿用 WebUI 的管理口令设置 |
| HTTPS 反向代理 | `services.app.environment.CLOUD_NTE_COOKIE_SECURE` | 默认 `"false"`，通过 HTTPS 反代访问时可改为 `"true"` |

保存 YAML 后再次执行 `docker compose up -d --wait` 应用更改。

**已有部署首次切换时**，先用 `docker compose images app` 核对正在使用的镜像，并备份数据。如果此前运行的是本地源码镜像，可以把 `x-app-image` 写成原来的镜像名，例如 `cloud-nte:0.1.0-local`，或继续使用下文的源码启动入口。以前在 `.env` 自定义的端口、资源限制或强制口令要迁入上表对应字段。沿用原目录和 Compose 项目名。原来显式指定项目名的部署，后续命令同样带上 `-p 原项目名`，以接回原有数据卷。

### 停止、备份与更新

```sh
docker compose ps
docker compose logs --tail=100 app
docker compose stop app
docker compose start app
```

备份前先等待任务结束，再停止服务并将整个 `/data` 复制到一个新的备份目录。

```sh
docker compose stop app
docker compose cp app:/data/. ./cloud-nte-backup
docker compose start app
```

升级发行版时，在 `x-app-image` 填入已经发布的目标标签，再拉取和启动。同一项目的命名卷会保留账号、计划和浏览器登录态。首次对外分享账号前，可在「系统设置 → 访问设置」启用总管理口令。[Compose 启动与健康检查](https://docs.docker.com/reference/cli/docker/compose/up/)

```sh
docker compose pull app
docker compose up -d --wait
```

### 从当前源码构建 Docker 镜像

要运行刚克隆的代码或验证尚未发版的 WebUI，在完整仓库根目录执行 `.\start.bat docker`（Windows）或 `./start.sh docker`（macOS / Linux）。启动器自动以当前 Git 提交构建 `cloud-nte:0.1.0-local`，服务名仍为 `app`，端口与数据卷使用根目录 YAML 中的设置。日后继续用同一个启动入口更新这个源码部署。仅停止或重启现有容器可用 `docker compose stop app` 和 `docker compose start app`。

## 私有 GitHub 流程

发布维护者从 Git 标签指向的提交构建 `linux/amd64` 镜像，将完整提交 SHA 作为构建参数 `BUILD_SHA` 写入镜像，以同名标签推送 `ghcr.io/alphaply/cloud-nte-script`。发版时核对远端镜像摘要和管理页的构建提交，并同步更新单文件部署示例顶部的镜像标签。用户部署固定的发行标签时只需执行上文的 Compose 命令。

## 常见问题

| 现象 | 怎么处理 |
| --- | --- |
| 首次启动停在下载阶段 | 保留终端查看正在获取的资源。检查到 GitHub、Python / npm 软件源、nodejs.org、Google Chrome for Testing 和 RapidOCR 模型源的连通性，恢复网络后重新执行原命令 |
| 端口已占用 | 源码传 `--port 8876`。Compose 将 YAML 的端口映射改为 `127.0.0.1:8876:8765` 后按原部署方式重新启动 |
| 首次启动提示找不到 seccomp 文件 | 在存放 YAML 的目录执行 `docker compose run --rm prepare-browser`，然后重新启动 |
| 拉取镜像提示 `unauthorized` 或 `denied` | 执行 `docker login ghcr.io`，核对账户对私有镜像的读取权限和所选标签 |
| WebUI 能打开，云游戏无法启动 | 查看「系统设置 → 运行环境」中的浏览器和 CPU OCR 状态，再打开对应任务的诊断日志 |
| 重启后显示空账号列表 | 核对启动终端打印的数据路径，或核对 Compose 项目名和 `/data` 挂载的卷。停止服务后指向原数据位置再启动 |
| 仅需确认部署 | 访问 `/api/v1/health` 确认服务已响应，在「系统设置」核对构建提交、浏览器和 OCR |

首次添加账号、配置通知与导出录像，请看[WebUI 图文指南](webui-guide.md)。
