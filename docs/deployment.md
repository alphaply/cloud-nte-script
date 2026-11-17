# 部署与打包

## 本地与 Docker

源码开发使用 Python 3.12、Node.js 22 和 uv。运行 `uv sync --frozen --extra vision --dev`、运行时准备、API 类型生成和前端构建后启动 `uv run cloud-nte --open`。

Docker：`docker compose up -d --build`。目标平台固定 `linux/amd64`，Apple Silicon 也可通过仿真运行此镜像，原生 macOS 应用优先使用 ARM64 浏览器。

Compose 只向本机绑定端口，默认免口令。`CLOUD_NTE_AUTH_ENABLED` 留空时允许界面控制访问模式，显式 `true` / `false` 固定模式。HTTPS 反代设置 `CLOUD_NTE_COOKIE_SECURE=true`；对外分享时在系统设置填写公开地址。CPU、内存和共享内存可用 `.env` 覆盖。停止宽限 120 秒，为取消和编队恢复留出时间。

升级前停任务并备份数据卷，更新程序不删除账号数据。SQLite 放在本地磁盘；同一数据目录由一个控制器持有文件锁。云端账号在其他设备上线可能导致本机游戏退出，不能用增加并发绕过同 UID 互斥。

## 原生构建

Windows x64：`powershell -ExecutionPolicy Bypass -File scripts/build_windows.ps1`。

Apple Silicon macOS 15+：`bash scripts/build_macos.sh`。需要在目标操作系统上构建；Windows 不能直接交叉打包 macOS 应用。

两者调用 `scripts/build_release.py`，统一完成依赖锁定、WebUI、固定 Chrome、OCR、PyInstaller 和归档。Chrome 和 OCR 的已保存摘要用于缓存校验；升级解压到临时目录，校验后替换，失败恢复旧目录。macOS 包保留浏览器可执行权限和应用内符号链接。

macOS 的 Chrome 应用整体放入 `Contents/Resources/.runtime`，保留原应用签名，再重新封装外层应用。归档前实际启动安装包，验证独立子进程、内置 Chrome 截图、OCR 识别、免口令 API 和 WebUI；任一失败均不产出发行归档。

产物包括 ZIP 或 DMG、同名 `.sha256` 和 `.json` 构建信息。Windows 保留 EXE 旁的 `_internal`；macOS 从 DMG 拖入 Applications。应用数据独立于发行包，可替换应用后沿用。

Windows 包尚无发行者代码签名；macOS 外层应用使用临时签名封装，没有 Apple Developer 签名及公证，内置 Chrome 保留供应商签名。应用启动失败时查看数据目录的 `launcher.log`。单纯构建成功不等于目标平台云游戏实机验收，具体结果以验收记录为准。

## 私有 GitHub 流程

仓库为 `alphaply/cloud-nte-script`，保持 private。

1. 推送代码触发 Check and package：类型生成差异检查、Ruff、前端测试与构建、三平台后端测试、浏览器合成测试，以及 Docker 构建。
2. 检查成功后，下载该次工作流的 Windows / macOS artifact。artifact 中包含摘要与提交信息。
3. 为已检查的提交创建版本标签，手动运行 Private release，填写标签和成功的检查 run ID。
4. 工作流核对标签提交、检查工作流路径及结果、仓库可见性、GHCR 包可见性，再构建私有镜像和草稿 Release；发现已有公开包时拒绝推送。

发布使用仓库的 `GITHUB_TOKEN`，不把 PAT、profiles、数据库、截图或分享链接放进源码或构建产物。GPL 路线许可和来源说明随原生应用保留；组合程序分发遵循对应许可要求。
