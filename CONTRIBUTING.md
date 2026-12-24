# 贡献指南（Contributing）

感谢你关注并愿意参与 **Cloud NTE（云异环助手）** 的建设！无论是反馈 Bug、完善文档、补充测试用例还是提交代码修复与新功能，都非常欢迎。

在开始之前，建议先了解以下文档：

- [公开路线图（ROADMAP.md）](ROADMAP.md)：了解近期开发重点与待推进事项。
- [行为准则（CODE_OF_CONDUCT.md）](CODE_OF_CONDUCT.md)：社区协作与沟通规范。
- [安全说明（SECURITY.md）](SECURITY.md)：账号隐私边界与漏洞私密上报方式。
- [架构与开发约定（docs/architecture.md）](docs/architecture.md) 与 [AGENTS.md](AGENTS.md)：进程模型、任务协议、诊断台与工程约定。

## 开发环境搭建

本项目后端基于 **Python 3.12**（`>=3.12,<3.13`）与 **`uv`**，前端位于 `frontend/`（Vue 3.5 + TypeScript + Naive UI + Vite 6）。

### 方式一：使用仓库自带启动器引导（最省事）

如果你希望自动准备 `uv`、Python 3.12 虚拟环境、前端依赖与构建产物以及固定版本浏览器和 OCR 运行时，可以在仓库根目录运行：

```sh
# macOS / Linux
./start.sh --prepare-only
```

```powershell
# Windows PowerShell
.\start.bat --prepare-only
```

详细参数与目录说明见 [部署与运行指南](docs/deployment.md)。

### 方式二：手动配置本地开发环境

1. **安装 Python 依赖**（已安装 `uv` 时）：

   ```sh
   # 基础依赖与开发工具（pytest、ruff 等）
   uv sync

   # 如需本地运行视觉与 OCR 相关能力（OpenCV / RapidOCR / ONNXRuntime / OpenVINO）
   uv sync --extra vision
   ```

2. **安装前端依赖**：

   ```sh
   npm --prefix frontend install
   ```

3. **实机调试与 Docker 验收**：
   - 运行本地服务、调试云游戏和做实机验收时，优先使用 Docker Compose 环境（`linux/amd64` / `linux/arm64`）；验证 Windows 专属行为或无法使用 Docker 时再采用本机源码运行。
   - 游戏模块开发、ROI 标记与热重载调试请使用常驻诊断台（`uv run cloud-nte console` 或 `uv run python scripts/inspect_game_ui.py ...`），完整流程见 [实机诊断说明](docs/live-debugging.md)。

## 常用检查与测试命令

提交 PR 前，请按改动范围运行对应的校验命令：

```sh
# 后端代码风格与静态检查
uv run ruff check .

# 后端单元测试
uv run pytest

# 前端单元测试与生产构建
npm --prefix frontend test
npm --prefix frontend run build

# 改动云诊断台前端时，同步验证诊断台构建
npm --prefix frontend run build:console

# 公开链路基础探针（按需）
uv run python scripts/probe_public.py
```

如果修改了后端 FastAPI 接口契约，请离线导出 OpenAPI 并重新生成前端类型：

```sh
uv run python scripts/export_openapi.py
npm --prefix frontend run generate:api
```

## 改动类型与贡献边界

- **新角色出招策略与兑换码**：普通新角色的出招策略与兑换码数据维护在远端目录仓 `cloud-nte-docs`（详见 [远端目录 v2 契约](docs/contracts/remote-catalog-v2.md)），主程序只需在需要新增动作原语或特殊机制适配器时再改代码。
- **固定流程优先与安全边界**：设计游戏自动化模块时遵循 [AGENTS.md](AGENTS.md) 中的约定——已知可控路段优先固定流程，关键状态边界再识别确认；对领奖、扣费、赠礼、占次数等不可逆操作，结果不明时禁止盲目重放。
- **如实标注验证范围**：新增逻辑请补充单元测试（`tests/` 或 `frontend/`）与脱敏离线 Fixture；**单元测试或模拟回放不能代替实机验收**，请在 PR 描述中明确说明是否经过实机验证及边界条件。

## 分支、提交与 PR 流程

1. Fork 仓库并从 `main` 创建清晰命名的分支（如 `fix/gifts-count-check`、`feat/weekly-inquisitor`、`docs/update-roadmap`）。
2. 保持单次 PR 聚焦单一目标，避免无关格式化噪音。
3. 提交信息遵循 Conventional Commits 约定并采用清晰中文描述，例如：
   - `feat: 新增周本审判官战斗与领奖适配`
   - `fix: 修复低配 NAS 下 OCR 线程配置未生效的问题`
   - `docs: 补充 Docker 部署与排障说明`
   - `test: 补充羁遇赠礼库存边界单测`
4. 推送分支并提交 Pull Request，按 [PR 模板](.github/PULL_REQUEST_TEMPLATE.md) 如实填写改动摘要、关联 Issue 与验证结果。

## 隐私与安全红线

- **严禁提交任何账号与运行敏感数据**：不得将 `.data/`、`profiles/`、`.env`、`admin-token`、`*.db*`、浏览器 Cookie、Token、手机号、通行证 UID、个人账号录屏（WebM）或未脱敏的游戏截图提交到 Git 仓库、Issue 或 PR 中。
- **严禁将凭证写入日志**：代码中不得记录敏感 Token、Cookie 或原始带凭据的浏览器 URL。
- **不擅自触发外部收费 API**：自动化测试与默认运行流程不得在未经用户或维护者明确配置的情况下调用外部收费 LLM API。
- 发现安全漏洞请勿提交公开 PR 或 Issue，请参见 [SECURITY.md](SECURITY.md) 私密上报。
