# 部署与运行

首次使用需要能访问 Git 仓库、Python 和 npm 软件源，以及项目固定的 Chrome for Testing 和 OCR 模型下载地址。下列命令在同一个终端执行。已有工作副本时，直接进入项目根目录即可。

## Windows 源码运行

使用 Windows x64 和 PowerShell。安装 Git、uv、Node.js 22（含 npm），重新打开 PowerShell，用 `git --version`、`uv --version`、`node --version` 和 `npm.cmd --version` 检查 PATH。uv 可以管理项目所需的 Python 3.12。

```powershell
git clone https://github.com/alphaply/cloud-nte-script.git
cd cloud-nte-script
uv python install 3.12
uv sync --frozen --extra vision --no-dev
uv run --no-sync python scripts/prepare_runtime.py
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
$env:CLOUD_NTE_BUILD_SHA = (git rev-parse HEAD).Trim()
uv run --no-sync cloud-nte --data-dir .data --open
```

## macOS 源码运行

项目运行时清单列出了 Apple Silicon（`uname -m` 应为 `arm64`）。在原生终端安装 Git、uv 和 Node.js 22（含 npm），用 `git --version`、`uv --version`、`node --version` 和 `npm --version` 核对。Intel Mac 可选下文的 linux/amd64 容器部署。

```bash
git clone https://github.com/alphaply/cloud-nte-script.git
cd cloud-nte-script
uv python install 3.12
uv sync --frozen --extra vision --no-dev
uv run --no-sync python scripts/prepare_runtime.py
npm --prefix frontend ci
npm --prefix frontend run build
CLOUD_NTE_BUILD_SHA="$(git rev-parse HEAD)" uv run --no-sync cloud-nte --data-dir .data --open
```

两套源码命令均使用仓库的 `.venv`、`.runtime` 和 `frontend/dist`。首次准备完成后，日常启动只需在项目目录执行对应的最后一行；Windows 新开终端时也执行设置构建提交的上一行。管理地址为 [本机 8765 端口](http://127.0.0.1:8765)。按 Ctrl+C 停止。升级前等任务结束，停止服务并备份 `.data`，执行 `git pull --ff-only`，从 `uv sync` 起重跑对应平台的命令。沿用同一目录即可保留账号、计划和浏览器登录态。

## Docker Compose

Windows 和 Mac 使用支持 Linux 容器的 Docker Desktop；Linux 主机需要 Docker Engine 和 Compose v2。用 `docker compose version` 检查。Compose 会构建前端、Python 环境、浏览器和 OCR 模型。镜像平台固定为 `linux/amd64`，Apple Silicon 通过仿真运行。

1. 克隆仓库并进入项目目录。首次需要自定义端口或资源时，复制 `.env.example` 为 `.env`。Windows 使用 `Copy-Item .env.example .env`，macOS/Linux 使用 `cp .env.example .env`。升级时沿用已有的 `.env`。
2. 在干净的工作副本中构建并启动。PowerShell 使用下列命令。

   ```powershell
   $env:BUILD_SHA = (git rev-parse HEAD).Trim()
   docker compose build app
   docker compose up -d --no-build --wait app
   ```

   macOS/Linux 使用下列命令。

   ```bash
   export BUILD_SHA="$(git rev-parse HEAD)"
   docker compose build app
   docker compose up -d --no-build --wait app
   ```

3. 运行 `docker compose ps` 查看健康状态，打开 [管理界面](http://127.0.0.1:8765)。在「系统与设置」核对构建提交与 `git rev-parse HEAD`。启动失败时查看 `docker compose logs --tail=100 app`。默认镜像标签 `cloud-nte:0.1.0-local` 可以重复使用，确认具体版本看构建 SHA。

容器内 Chrome 以非 root 用户启用沙箱。Compose 引用仓库内的 Playwright seccomp 配置；部署时请保留 `packaging/docker/` 目录。管理页面健康检查只检查 Web 服务，可在「系统与设置」核对运行时。

默认端口仅绑定 `127.0.0.1:8765`，可在 `.env` 修改 `CLOUD_NTE_PORT`。默认 4 核、6 GiB 内存、1 GiB 共享内存，对应变量见 `.env.example`。访问模式初始免口令；启用外部访问前，可在界面设置总管理口令。通过 HTTPS 反代时，为 app 服务配置环境变量 `CLOUD_NTE_COOKIE_SECURE=true`。

升级时先等当前任务结束，备份挂载到 `/data` 的命名卷，执行 `git pull --ff-only`，然后重复构建、启动、核对步骤。重建时沿用相同 Compose 项目名、数据卷和端口。需要暂时停止服务时执行 `docker compose stop app`。账号、登录态和计划保存在命名卷里，删除卷会删除这些数据。源码运行的 `.data` 和默认 Compose 卷各自独立。

## 私有 GitHub 流程

普通 push 和 pull request 运行前端、跨平台源码及浏览器测试，并检查 linux/amd64 镜像构建。正式发版使用版本标签，手动运行 Private release，填写同一提交成功的检查 run ID。工作流核对标签和私有仓库可见性，推送带标签的 GHCR 镜像并创建草稿 Release。
