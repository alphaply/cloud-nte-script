## 改动摘要

<!-- 简要说明本次 PR 的目的、核心改动与涉及的模块 -->

- 改动原因：
- 核心变更：
- 影响范围：

## 关联 Issue

<!-- 例如：Closes #123 或 Refs #123；无对应 Issue 可填「无」 -->

- 关联：

## 测试与验证方式

<!-- 请如实说明已完成哪些本地测试、前端构建、容器验证或实机诊断验收；未做实机验证的改动请明确说明边界 -->

- 自动化测试：
- 手动 / 实机验证（如适用）：

## 提交前自检清单

- [ ] 后端代码检查与单测已通过（`uv run ruff check .`、`uv run pytest`）
- [ ] 如改动 `frontend/`，前端测试与构建已通过（`npm --prefix frontend test`、`npm --prefix frontend run build`；如涉及诊断台前端，已额外验证 `npm --prefix frontend run build:console`）
- [ ] 已确认未提交 `.data/`、`profiles/`、`.env`、`admin-token`、账号 Cookie/Token、通行证 UID、录屏或未脱敏游戏截图
- [ ] 如有新增配置、模块行为或接口变更，已同步更新相关文档（如 `README.md`、`docs/`）
- [ ] 提交说明遵循项目约定（Conventional Commits 前缀 + 清晰中文描述）
