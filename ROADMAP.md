# Cloud NTE · 公开路线图（Roadmap）

**Cloud NTE（云异环助手）** 是面向云异环的本地优先浏览器自动化与多账号 WebUI 控制面板，集成了多账号登录态隔离、每周定时计划、日常与战斗模块编排、云诊断台与视觉游戏 Agent 等能力。项目概览与快速上手请参见 [README.md](README.md)。

本文件用于公开记录项目近期规划方向，便于社区了解当前工作重点。**路线图不承诺具体交付日期，优先级会随游戏版本更新、社区反馈与实机验收进度动态调整。** 欢迎在 [GitHub Issues](https://github.com/alphaply/cloud-nte-script/issues) 中反馈问题、提出建议或交流使用体验。

## 近期 Todo（规划中）

以下事项为当前阶段的重点投入方向：

### 1. Agent 操控优化

- 持续优化低配设备与高延迟网络环境下的云诊断台及视觉游戏 Agent 操控闭环（参考 [云异环视觉游戏 Agent](docs/game-agent.md)）。
- 提升视觉状态判断、镜头转动、路径交互与 OCR 识别在复杂画面下的稳健性。
- 强化异常恢复与安全边界能力（如断流、遮罩弹窗、卡位或识别置信度不足时的止损、释放按键与人工接管衔接）。

### 2. 现有模块修复与稳定性打磨

- 持续修复现有日常与扩展模块的边界场景问题（涵盖清体力与追猎、警车巡场与锄大地、羁遇赠礼、活跃度与每日领取、呗果日常、家具、即刻落槌、店长特供等，详见 [模块化任务清单](docs/modular-checklists.md) 与 [游戏模块适配记录](docs/browser-game-modules.md)）。
- 持续优化低 CPU 与低内存占用表现，改善 Intel N100 等低功耗 NAS 及容器环境（如 `CLOUD_NTE_OCR_PROFILE=low_cpu` 配置下）的长时间运行稳定性。
- 补强回归测试、脱敏离线回放与诊断日志可读性，降低问题排查成本。

### 3. 周本「审判官」后续验证

- 已完成图标采集与[两轮单人模拟领奖验收](docs/acceptance.md#周本审判官单人模拟领奖2026-12-25)，覆盖入口、编队、双阶段战斗、领奖框辨认和退出复读。
- 后续单独验证匹配通关和有剩余次数时的实际发奖、体力扣减与周次数变化。

## 参与与反馈

欢迎社区以多种方式参与改进：

- **反馈 Bug**：请使用「问题反馈（Bug Report）」模板在 [GitHub Issues](https://github.com/alphaply/cloud-nte-script/issues/new/choose) 提交，并务必先移除 Cookie、Token、通行证 UID、管理口令等所有敏感信息。
- **提交功能建议**：请先浏览本路线图与已有 [Issues](https://github.com/alphaply/cloud-nte-script/issues) 避免重复，再使用「功能建议（Feature Request）」模板描述使用场景与期望行为。
- **认领任务或提交 PR**：欢迎在对应 Issue 下留言沟通实现思路后再提 PR。开发环境、测试命令与代码规范请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)，社区交流请遵循 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。
- **安全漏洞上报**：涉及登录态、鉴权或远程控制的安全问题请勿公开发布，请按 [SECURITY.md](SECURITY.md) 指引私密上报。
