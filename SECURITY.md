# 安全政策（Security Policy）

**Cloud NTE（云异环助手）** 是本地优先的云游戏浏览器自动化与多账号控制面板。运行过程中会接触到游戏账号登录态（独立浏览器 Profile、Cookie、localStorage、设备标识）、通行证 UID、控制面板管理口令/Token 以及远程接管画面，因此隐私与安全边界对所有用户都至关重要。

## 严禁在公开渠道泄露敏感信息

请**不要**在公开的 GitHub Issue、Pull Request、评论或附带的日志与截图中包含以下任何内容：

- 账号 Cookie、Session Token、管理口令（`CLOUD_NTE_AUTH_PASSWORD` / `CLOUD_NTE_AUTH_TOKEN`）或诊断台临时控制链接（含令牌）
- 官方通行证 UID、手机号、短信验证码或其他可识别个人身份的信息
- `.data/` 目录、浏览器 `profiles/`、SQLite 数据库文件或未脱敏的 WebM 录屏与游戏截图
- 尚未修复的可利用安全漏洞细节

如不慎在公开 Issue/PR 中贴出敏感信息，请第一时间删除编辑记录中涉及的凭据并立即重置对应管理口令或重新登录刷新会话。

## 私密上报安全漏洞

如果你发现了涉及鉴权绕过、会话/Cookie 泄露、WebSocket 远程接管越权、命令注入、路径遍历或其他安全风险的问题，请**不要**通过公开 Issue 提交，请使用 GitHub 官方私密通道报告：

- **私密上报入口**：[GitHub Security Advisories](https://github.com/alphaply/cloud-nte-script/security/advisories/new)

提交报告时建议附带以下信息以便快速定位：

1. 受影响的版本号或 `build_sha`、部署方式（Docker / 源码）及涉及模块。
2. 清晰的复现步骤或最小概念验证（PoC），请使用脱敏或测试账号数据。
3. 潜在影响范围与可能的修复建议（如有）。

维护者会在确认收到报告后尽快评估并推进修复，在补丁发布前保持私密沟通，修复完成后再按需发布安全公告。

## 自部署安全建议

为降低使用风险，部署和日常使用时请遵循以下实践（详见 [架构与开发约定](docs/architecture.md) 与 [部署与运行指南](docs/deployment.md)）：

- **默认仅监听本机回环**：保持 `127.0.0.1:8765` 映射，不要将未加密的 HTTP 管理端口直接暴露在公网。
- **远程访问必须启用鉴权与 HTTPS**：需要局域网或公网访问时，请配置强管理口令/令牌（`CLOUD_NTE_AUTH_PASSWORD` / `CLOUD_NTE_AUTH_TOKEN`），前置 HTTPS 反向代理并设置 `CLOUD_NTE_COOKIE_SECURE=true`。
- **谨慎保护数据与诊断链接**：`.data/` 与 Docker 数据卷包含浏览器登录态，请做好宿主机目录权限隔离与加密备份；云诊断台的可接管控制链接仅限当前操作者使用，禁止外传，对外旁观仅在必要时使用只读分享链接。
