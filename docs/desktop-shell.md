# 云异环助手桌面版

桌面版把本机 Python 服务和主 WebUI 放在一个原生窗口里。首次打开需要联网，安装完成后可复用本机缓存。原有源码、预构建 ZIP、Docker 和 NAS 入口独立工作，容器不需要桌面组件。

## 使用

1. 在 [GitHub Release](https://github.com/alphaply/cloud-nte-script/releases) 选择与芯片匹配的 `Cloud-NTE-*` 文件，并用同一版本的 `desktop-SHA256SUMS.txt` 核对下载内容。
2. 双击应用。启动页显示 Python、依赖、浏览器、文字识别和本地服务进度。网络中断可点「重新尝试」，详情里有最近步骤，可在托盘「设置 → 查看启动日志」打开完整日志。
3. 在「工作台 → 游戏账号」添加并登录账号。「塔吉多签到」有独立的账号和操作，分享视图不提供该入口。打开「执行计划 → 每周排班 → 套用推荐预设」提前查看模块和参数。选择「追加到周计划草稿」保留原时段，核对后再保存。新时段默认手动执行。需要自动执行时，请单独设置时间。
4. 默认关窗隐藏，正在执行的任务和排班继续运行。再次打开应用会聚焦原窗口。「设置 → 关闭窗口时隐藏到托盘」可改成关窗退出。托盘的「安全退出」可等待当前队列和诊断台结束。若任务卡住，在退出确认框或托盘选择「强制退出…」并再次确认。此操作会取消排队任务并中断执行和诊断会话，已提交的游戏操作无法撤销。重新运行前请先核对游戏内结果。
5. 工作台的公告按脚本版本和生效时间筛选，可折叠或标为已读。同步失败时保留上次有效快照。初次离线或旧站点未提供可选数据时，内置三套预设可直接使用。详见[远端目录契约](contracts/remote-catalog-v2.md)。

| 平台 | 文件和运行条件 |
| --- | --- |
| Windows x64 | 个人电脑优先下载 `Cloud-NTE-<壳版本>-windows-x64.exe`，按当前用户安装。需要集中部署时可使用 MSI。安装时可补齐 WebView2，启动和后台运行不打开命令行窗口 |
| macOS 14+ | Apple Silicon 选 `macos-arm64`，Intel 选 `macos-x64`。打开 DMG 并将应用拖入「应用程序」。如下载 `.app.zip`，请在访达中双击解压，旧版命令行 `unzip` 可能无法显示中文包名。窗口隐藏时 Dock 图标同步隐藏，菜单栏保留托盘 |
| Linux x64 | Debian 系可用 `.deb`，也可授予 `.AppImage` 可执行权限后打开。桌面需支持 StatusNotifierItem，部分 GNOME 环境需启用托盘扩展。看不到托盘时可再次打开应用找回窗口。AppImage 仍依赖宿主的浏览器系统库 |

安装后请搜索「云异环助手」。macOS 打开 `云异环助手.app`，Windows 通过「开始」菜单或桌面快捷方式打开，Linux 在应用菜单中打开。下载文件仍以 `Cloud-NTE-` 开头，宿主进程仍叫 `cloud-nte-desktop`，Linux 的 DEB 包名仍为 `cloud-nte`。

从英文预览版升级时，先在旧版中关闭已启用的登录自启并完全退出。macOS 的旧 `Cloud NTE.app` 和 Windows 的旧 NSIS 安装可能与新版并存，请确认打开的是新版。如需自启，可在新版托盘中重新开启。保留原有数据目录，无需重新导入。

本仓库的 macOS 默认签名为本地 ad-hoc，未配置 Apple 开发者证书和公证。Windows 构建也未预置代码签名身份。正式分发前应配置对应平台的签名流程。请只安装可信来源的版本。

## 目录和环境变量

Windows 的 EXE 安装器使用 [Tauri 的 NSIS 目录选择页](https://github.com/tauri-apps/tauri/blob/tauri-cli-v2.13.1/crates/tauri-bundler/src/bundle/windows/nsis/installer.nsi#L229-L231)。首次交互安装默认选中 `%LOCALAPPDATA%\云异环助手`，可以改到其他可写目录。这里存放桌面程序和 `engine/` 启动器。更改安装位置不会移动运行环境、浏览器或账号数据。

桌面设置支持导入旧数据，暂时没有更改数据或运行目录的选项。要指定位置，请完全退出应用后设置下表中的环境变量，再重新启动。指定新目录不会自动搬迁原文件。默认用户根目录如下。

| 平台 | 默认根目录 |
| --- | --- |
| Windows | `%LOCALAPPDATA%\CloudNTE` |
| macOS | `~/Library/Application Support/CloudNTE` |
| Linux | `$XDG_DATA_HOME/cloud-nte`，通常为 `~/.local/share/cloud-nte` |

| 变量 | 作用 |
| --- | --- |
| `CLOUD_NTE_DESKTOP_HOME` | 覆写上表根目录 |
| `CLOUD_NTE_DESKTOP_RUNTIME` | 受管运行目录，默认 `<根目录>/runtime`。含 `python/`、`uv-cache/`、`envs/<依赖摘要>/.venv`、`app/` 和运行自检标记 |
| `CLOUD_NTE_RUNTIME_DIR` | Chrome 与 OCR 缓存，默认 `<运行目录>/assets`。开发时优先复用仓库已准备好的 `.runtime` |
| `CLOUD_NTE_DATA_DIR` | 用户数据，初始为 `<根目录>/data`，导入后使用已验证的副本。保留 `cloud-nte.db`、`profiles/`、排班、密钥、日志、配置、已同步目录和任务产物 |
| `CLOUD_NTE_PORT` | 默认 8765。应用先绑定本机端口，再把同一个套接字交给服务。端口已占用时改用空闲端口，托盘「在浏览器中打开」会使用本次实际地址 |
| `CLOUD_NTE_AUTO_UPDATE=0` | 禁用启动时的脚本更新检查，命令行参数 `--no-update` 同效。手动检查和应用更新仍可使用 |
| `CLOUD_NTE_UPDATE_DOCS_URL`、`CLOUD_NTE_UPDATE_MIRROR` | 沿用原有 ZIP 更新源和镜像配置 |
| `CLOUD_NTE_DESKTOP_SOURCE` | 仅调试构建可指定源码仓库根目录，默认取当前工作树 |

例如，Windows 用户 `中文名` 的默认根目录通常是 `C:\Users\中文名\AppData\Local\CloudNTE`。浏览器位于 `runtime\assets\chrome-win64\chrome.exe`，模型位于 `runtime\assets\models`，初始数据库位于 `data\cloud-nte.db`，启动日志位于 `data\logs\desktop.log`。若只想把 Python、依赖、应用代码和浏览器缓存放到其他磁盘，可单独设置 `CLOUD_NTE_DESKTOP_RUNTIME`，例如 `D:\CloudNTE\runtime`，保留原有账号目录。首次使用新的运行目录时，应用会重新准备运行环境。

目录覆写使用绝对路径。若旧版把账号数据直接放在 macOS 的 `~/Library/Application Support/CloudNTE`，并用 `CLOUD_NTE_DATA_DIR` 指向这里，桌面版会继续读写该目录，将默认运行环境改放在旁边的 `CloudNTE-runtime`。若旁边的目录也在账号数据内，会再尝试系统缓存目录。自动避让不移动数据库或登录资料。

若手动指定的数据目录和运行环境或浏览器缓存相同，或者一个包含另一个，启动页会列出两个路径。请保留 `CLOUD_NTE_DATA_DIR`，按提示取消 `CLOUD_NTE_DESKTOP_RUNTIME` 或 `CLOUD_NTE_RUNTIME_DIR` 的覆写，再完全退出并重新打开。脚本升级只替换运行目录中受管的 `app/` 文件。默认的启动日志和关窗偏好仍在 `<根目录>/data`，切换导入副本时保持不变。

默认只绑定 `127.0.0.1`。如需从手机访问同一局域网内的电脑，须在启动前同时设置 `CLOUD_NTE_HOST=0.0.0.0` 和符合原服务要求的 `CLOUD_NTE_AUTH_PASSWORD` 或 `CLOUD_NTE_AUTH_TOKEN`。此时强制开启管理认证。手机访问电脑的局域网地址和实际端口。请限制防火墙来源，跨网络使用受保护的 HTTPS 入口，详见[访问配置](deployment.md#访问配置与-nas-性能)。

## 两步导入旧版 .data

1. 在原电脑、原系统用户下，结束旧版的任务、诊断台和浏览器，完全退出旧服务。避开排班时间，确认旧目录里有 `cloud-nte.db` 和 `profiles/`。若设置过 `CLOUD_NTE_DATA_DIR`，先取消这一覆写并重启桌面应用。
2. 打开桌面托盘的「设置 → 导入已有 .data…」，选择自己的旧目录，点击「复制并切换」。副本自检成功后自动回到工作台，请核对账号与排班。**已开启的定时任务会恢复**，请勿同时启动旧服务。只做离线检查时可提前设置 `CLOUD_NTE_SCHEDULER_ENABLED=0`。

也可在完全退出桌面应用后，以 `--import-data "D:\旧版数据\.data"` 启动一次，macOS 和 Linux 同样使用绝对路径。此选项相当于确认复制，只用于可信的本机目录。运行中的应用再次双击只会聚焦原窗口。网页与分享链接均不能指定本地导入路径。

- 程序先检查旧服务、诊断台和账号锁，在新的 `<根目录>/data-<随机标识>` 内复制数据库及已提交的 WAL、浏览器资料、现有访问配置和密钥。额外复制已有的本地账本和 Agent 配置，不复制旧脚本、`.env`、截图与录像。目录含有符号链接、连接点、活动队列或数据库损坏时会拒绝导入。
- 副本通过数据库、健康接口和首页检查后，才原子切换 `<根目录>/.active-data`。原目录和原桌面目录均保留，无合并、无覆盖。可在退出应用后用 `CLOUD_NTE_DATA_DIR` 指向原桌面目录恢复使用。跨设备或跨系统账号无法保证浏览器登录仍有效，凭据过期也可能需要重新扫码。
- 请为副本预留足够空间。副本包含敏感登录信息，请勿上传或对外分享。

## 存储与安全清理

在主界面「系统设置 → 存储与 AI」按类别查看当前数据和可管理缓存的逻辑大小，不含已安装的程序、浏览器和 OCR 环境。点击「预览清理」可查看本次预计释放量和文件数。确认后才执行，五分钟后或内容发生变化需要重新预览。运行、排队、诊断或签到期间禁止清理。分享用户无权限访问这些接口。

- 诊断文件只清理程序识别的截图、录像和旧日志。手工录制目录、保留标记、诊断报告引用的素材和未知文件保留。
- 历史运行记录需手动勾选。清理已结束任务的详情和普通事件，再用 SQLite `VACUUM` 回收空页。保留账号、排班、登录资料、密钥、领奖凭据、防重复执行标记和待发送通知。压缩数据库需要临时空间，文件占用或共享硬链接可能让实际释放量小于估算。
- 托管桌面版可清理专用 uv 缓存和残留的临时下载、解包文件。正在使用的 Python 环境、浏览器、OCR 模型和版本回滚备份不参与清理。源码、NAS 和 Docker 不会访问宿主机的 uv 目录。

## 启动、更新与回收

- 宿主先注册[单实例插件](https://v2.tauri.app/plugin/single-instance/)，随后初始化[系统托盘](https://v2.tauri.app/learn/system-tray/)和[登录自启](https://v2.tauri.app/plugin/autostart/)。`--minimized` 与 `--autostart` 都以静默方式启动。自启开关默认沿用操作系统实际状态。
- 安装包只带固定版本并校验哈希的 uv、启动器和现有预构建 ZIP。首次下载 CPython 3.12 时优先采用用户设置的 [`UV_PYTHON_INSTALL_MIRROR`](https://docs.astral.sh/uv/reference/environment/#uv_python_install_mirror)，随后依次尝试 npmmirror、[中科大](https://mirrors.ustc.edu.cn/help/github-release.html)、南京大学、GitHub 加速、GitHub 直连和 uv 默认源。启动页显示当前来源和等待时长。安装 Python 及依赖之前无法运行轻量更新。旧版卡在这一步时请从 Release 下载新版桌面安装包并覆盖安装，保留用户数据目录。
- uv 安装和缓存均在应用私有目录。从发行版锁文件导出依赖，测速选择清华、阿里云或 PyPI，强制使用带固定哈希的二进制轮子。Intel macOS 额外使用 `desktop/resources/macos-intel.txt` 中可用的原生轮子及其依赖，不改根目录锁文件。
- Chrome 下载优先试用测速较快的可用站点。加速站只用于有独立 SHA-256 的版本。下载失败会尝试备用源，中断后再重试一次，损坏文件不解压。浏览器版本升级时应核对官方压缩包并更新 `browser_cache.py` 的四个平台摘要。没有固定摘要的新版本只走原官方源。桌面启动器按 RapidOCR 的模型清单逐个下载识别模型，核对 SHA-256 后再替换缓存文件。
- 首次或运行环境变化后执行离线浏览器和 OCR 自检。FastAPI 必须通过 `/api/v1/health` 的版本、构建标识和首页响应检查，窗口才跳转到受管进程的回环地址。启动页使用本地资源，原生命令校验窗口和来源。运行中的 WebUI 和外部网页没有托盘、文件或任意命令权限。
- 复用现有 `latest.json`、`mirrors.json`、SHA-256 校验、受管覆盖、备份和回滚。托盘与 WebUI 手动更新共用队列，等待任务、诊断台与塔吉多签到空闲，再暂停调度、阻止新写入，关闭服务并应用 ZIP。依赖变化使用按锁文件隔离的新环境。重启后通过真实健康检查才确认更新，启动不成功或上次覆盖被中断时使用原环境和备份恢复。
- 开启自动更新后，覆盖安装时会先检查安装包内的应用版本。若版本较新且没有失败回滚记录，直接校验随包 ZIP 并使用同一套备份与健康检查流程升级，已更新至更高版本的应用保持不变。托盘、下载源与启动器变更需要安装新版桌面程序。
- v1.0.1 桌面壳手动更新时，下载和校验阶段可能持续显示 15%。请等待重启，保留运行目录和账号数据。新版启动页在进度条下显示 ZIP、Chrome 和识别模型的已下载大小、总大小与最近约两秒的网速。来源未提供总大小时只显示已下载大小和网速。uv 安装 Python 和同步依赖时显示当前来源、尝试序号与用时。「启动详情」默认折叠，展开可查看步骤和换源原因。若在下载 Python 时失败，轻量更新还无法启动，请覆盖安装新版桌面程序。
- Windows 服务保留托盘命令管道供自身读取，并在启动调度器前将它与子进程的标准输入隔离，避免同时读取同一管道导致 Python 启动阻塞。此修复随轻量更新生效。执行日志会依次显示进程启动、接收配置、加载任务和浏览器就绪状态。登录与手动游玩可以跳过游戏识别模块的加载。
- 退出命令只走父子进程管道。强制退出时，后端暂停调度、取消排队任务并中断执行，宿主最多等待 10 秒，超时通过 Unix 进程组或 Windows Job Object 回收进程。若服务在取消排队任务前已无响应，下次启动会先处理遗留队列。没有公共关机 HTTP 接口。
- 桌面壳版本独立维护在 `desktop/Cargo.toml`，同步调整 `desktop/package.json` 和锁文件。手动检查更新时，只有发现更高的壳版本才提示下载新的安装包。客户端只读取 `desktop-latest.json` 的版本，下载页固定指向项目 Release，绝不执行清单里的链接。

桌面启动器通过 `@cloud-nte` 发送进度事件。可选的 `transfer` 对象包含 `stage`、`file`、`source`、`index`、`count`、`elapsed`（秒）、`retry` 与 `reason`。可计量的下载另带 `received`、`total`（字节）和 `bytes_per_second`，总长度未知时 `total` 为 0。旧启动器仍可使用三参数下载回调，新桌面壳收到旧事件时只显示步骤与用时。

## 本地开发与构建

需要 Python 3.12、uv、Node.js、Rust stable 及 [Tauri 平台依赖](https://v2.tauri.app/start/prerequisites/)。CI 使用 Node.js 22.14，平台矩阵见[桌面发布工作流](../.github/workflows/desktop-release.yml)。以下命令从仓库根目录运行。

```sh
uv sync --frozen --extra vision
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run build:console
npm --prefix desktop ci
npm --prefix desktop run dev
```

开发模式直接使用当前仓库的 `.venv` 和编译好的 Vue 主站，启动独立的 FastAPI 实例，禁用源码更新。首次调试建议使用独立的 `CLOUD_NTE_DESKTOP_HOME`。需要离线验收时设置 `CLOUD_NTE_SCHEDULER_ENABLED=0`，并使用全新数据目录。前端改动后重新运行主站或诊断台构建。

```sh
uv run --frozen --extra vision python desktop/prepare.py
cargo fmt --manifest-path desktop/Cargo.toml --check
cargo check --locked --manifest-path desktop/Cargo.toml
cargo test --locked --manifest-path desktop/Cargo.toml
cargo clippy --locked --manifest-path desktop/Cargo.toml -- -D warnings
npm --prefix desktop run build -- --ci
```

`prepare.py` 复用 `scripts/build_release_zip.py` 构建并验包，校验 uv 的 PyPI wheel，输出到被忽略的 `desktop/resources/dist`。可用 `--uv-wheel <文件>` 指定缓存，哈希校验仍然生效。跨架构时应给准备脚本和 Tauri 构建同时传同一个 `--target`，发布构建拒绝缺失资源和错误架构。默认产物在 `desktop/target/release/bundle`，指定目标时在 `desktop/target/<target>/release/bundle`。

### 原生冒烟测试

在有桌面环境的机器上运行。只在启用 `native-smoke` 的调试构建中编入探针。测试读取真实托盘项，调用与系统菜单相同的处理函数，核对窗口恢复、关窗隐藏、隐藏后健康响应、关闭偏好保存和安全退出。不会切换系统登录自启。以下为 macOS 或 Linux 的示例。

```sh
CLOUD_NTE_DESKTOP_HOME="$(mktemp -d)" CLOUD_NTE_PORT=0 CLOUD_NTE_SCHEDULER_ENABLED=0 \
  cargo run --locked --manifest-path desktop/Cargo.toml --features native-smoke -- \
  --smoke-test --minimized --no-update
```

成功日志包含 `native-smoke OK`。探针核对引导页和工作台的原生窗口标题、托盘状态及 macOS 应用菜单名称。还应在各平台的安装包中重复打开应用，核对只有一个服务，启动后关闭主窗口，再通过托盘安全退出并核对端口释放。不要用正式账号做生命周期验收。

macOS 请从完整的 `云异环助手.app` 验收 Dock、菜单栏和 Spotlight。直接运行 `cargo run` 或 `tauri dev` 的裸二进制没有应用包信息，Dock 可能显示 `cloud-nte-desktop`。用 `plutil -p "云异环助手.app/Contents/Info.plist"` 核对 `CFBundleDisplayName` 和 `CFBundleName` 都是「云异环助手」，`CFBundleExecutable` 保持 `cloud-nte-desktop`。发布脚本在打包 ZIP 前检查这些字段及应用标识 `io.github.alphaply.cloud-nte`。

Linux 保留 Tauri 的内部产品名以沿用 DEB 包名和资源路径。工作流解开 DEB 和 AppImage，检查两份 `.desktop` 的 `Name` 和 `Name[zh_CN]` 均为「云异环助手」，`Exec` 仍为 `cloud-nte-desktop`。

### Windows 安装验收

工作流核对宿主文件属性、桌面和开始菜单快捷方式、卸载列表和中英文 MSI 数据库中的产品名。WiX 沿用英文预览版的升级标识，英文安装向导也使用能保存中文名称的代码页。

Windows 构建完成后，工作流在 [GitHub 托管的临时运行器](https://docs.github.com/en/actions/reference/workflows-and-actions/variables)执行 [NSIS 静默安装](https://nsis.sourceforge.io/Docs/Chapter3.html)，选择带空格和中文的安装目录及用户目录。验收启用真实调度器，关闭脚本自动更新，检查 x64 GUI 宿主、首次启动、浏览器与 OCR、版本、预设、静默模式和单实例唤醒。通过不可用的模拟资料目录验证登录任务能出队并在访问网站前写回启动错误。随后关闭窗口，核对数据库仍在且端口已释放。第二次启动用模拟账号导入副本，核对缓存统计、清理预览和登录文件保护。最后使用已安装的解释器、应用和 Chrome 打开本地登录测试页，检查 JPEG 画面、断线重连和取消。在中文路径下加载竞拍和劫案模板、车辆识别与每周奖励模型，回读 PNG 截图及 WebM、MP4 录像。测试不连接游戏账号。Actions 摘要列出安装包和各目录的逻辑字节数。

用户验收时，先在 PowerShell 中运行 `Get-FileHash -Algorithm SHA256 .\Cloud-NTE-<壳版本>-windows-x64.exe`，用实际文件名替换示例名并比对同一 Release 的 `desktop-SHA256SUMS.txt`。安装后先不登录游戏，依次验证首次引导、再次双击唤醒、关窗后托盘仍在线、浏览器打开工作台、安全退出和第二次启动。可在有意开启「登录时静默启动」后注销再登录，核对没有黑框或主窗口弹出。反馈异常时请带上 Windows 和应用版本、最后一个启动步骤及删去个人信息的日志片段。

### 发布

桌面工作流支持手动构建、`v*` 标签及用户发布的 Release。手动运行默认只生成 Actions 产物，需要附加到 Release 时须选择对应的版本标签并开启 `publish`。每个平台分别构建主站、诊断台、Rust 测试和安装包，合并校验后等待原发布流程创建 Release。仅上传安装包、`desktop-latest.json` 和 `desktop-SHA256SUMS.txt`。原 `latest.json`、`SHA256SUMS.txt`、预构建 ZIP 和镜像工作流保持独立。

Windows 正式安装包在 Windows 运行器生成。macOS 或 Linux 上可按 [Tauri 跨平台打包指南](https://v2.tauri.app/distribute/windows-installer/)用 `cargo-xwin` 和 NSIS 交叉验证 `.exe`，MSI 与安装运行验证保留在 Windows 上执行。


独立测试版从 `main` 手动运行 `desktop-release.yml`，设置 `publish=false` 和 `preview_tag=desktop-v1.0.7-preview.1`（版本号与 `desktop/Cargo.toml` 一致）。下载合并后的 Actions 产物并核对 `desktop-SHA256SUMS.txt`，再从相同构建提交创建同名 GitHub 预发布，明确设置 `--prerelease --latest=false`。此标签以 `desktop-` 开头，避开稳定版的 `v*` 发布触发器。请勿把预发布设为最新稳定版本。
