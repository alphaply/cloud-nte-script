# 保留浏览器逐步调试

开发诊断使用 `scripts/inspect_game_ui.py`。浏览器、账号目录和游戏连接在一次会话里保留；每条 `action` 在开始前重新加载任务模块。任务代码修改可以在下一步生效，保存文件本身不会改变正在执行的动作。

先确认对应控制服务没有排队或运行中的任务，再停止该控制服务。使用同一数据目录启动诊断；控制进程锁和账号目录锁仍然生效。不要同时从 Windows 和 Docker 登录同一游戏账号。

```powershell
uv run python scripts/inspect_game_ui.py --data-dir .data --interactive --skip-basics --pause-on-ready --seconds 1800
```

`.data` 是本项目当前本机验收目录。正式安装通常使用 `%LOCALAPPDATA%\CloudNTE`，应传入实际服务的数据目录。按用户当前要求，Windows 和 Docker 的实机调试也使用真正无头模式，保留浏览器会话不意味着弹出窗口；只有用户再次明确要求可见窗口时才添加 `--headed`。Linux 代码需要通过源码挂载提供给诊断容器。

看到 `Inspection commands ready` 后，将 JSON 命令追加到该数据目录的 `game-inspection/commands.jsonl`。每行一条，按顺序执行。例如：

```json
{"type":"action","name":"reload","snapshot":false}
{"type":"action","name":"session_status","snapshot":false}
{"type":"action","name":"map","label":"resumed_world"}
{"type":"action","name":"weekly_allowance","pause_after":true,"label":"after_read"}
```

- `reload` 只重新加载模块，保留浏览器和等待状态，不向游戏发送输入。
- 每条 `action` 先对任务源码做语法检查；未保存完整的代码返回 `inspection_reload_rejected`，保留旧模块与原停留监视。修正后重新发命令即可。通过后返回的 `source_revision` 标识所检查的源码；这不是 Python 模块原子替换的保证，导入期间的错误仍会结束诊断。
- `session_status` 只读浏览器视频帧数、媒体时间、尺寸和诊断进程 ID，不截图、不 OCR、不向游戏发送输入，可用于核对热加载前后连接持续存在。它保留安全停留监视。
- `capture_stability` 在固定视口内交替抓取游戏区域和管理预览，逐帧记录视口、视频位置和缩放变化，不发送游戏输入。使用 `samples` 限定 1–20 组、`snapshot:false` 避免附加截图；诊断结果写入同名结果文件。
- `map` 从当前已知界面返回大世界；恢复后先核对新截图，再执行受影响的步骤。
- `pause_after:true` 在动作结束后释放键鼠，进入可确认的等待状态，再保存截图。F1 指南通过标题和资源栏双锚点确认后只按一次 Esc，等大世界 HUD 出现后再进入手机菜单；未知页面不做无界 Esc 重试。
- `standby` 优先原地保留已确认的 Boss 掉落，否则停在安全菜单。菜单下仍有 Boss 或敌人计数时尝试一次已验证的海默塔传送；仅当塔图标缺失时，允许转至已验证的合订本副本入口停留，该回退不代表队伍复活。不能确认安全时结束诊断。Esc 菜单并非所有场景都能暂停战斗。
- 显式 `pause`、`standby`、`teleport_safe` 失败都会退出诊断并释放输入，不会把撤退失败当成普通动作错误后继续空等。Boss 标记仍是待核实的结束线索：实机曾在标记出现后再次读到满血 Boss，不能将保留掉落现场等同于收容成功。
- `hunter_reward_inspect` 独立检查掉落和已知交互，不重打 Boss，不提交领奖或消耗体力。已发出的领奖操作必须先核对结果，不能直接重放。
- 截图默认不运行整屏 OCR；确需文字诊断时显式添加 `"ocr":true`。

保留会话期间仍有云时长预算和每 5 秒的状态检查。断流、登录失效、未知场景或无法确认暂停时按故障处理，不把断开的页面当成可继续执行的会话。正常结束追加 `{"type":"quit"}`，等待键鼠释放和云游戏退出，然后恢复管理服务。

仅任务模块支持此热加载路径。修改浏览器创建参数、依赖、诊断脚本自身或进程通信需要重启对应进程；不要据此承诺所有代码都能无缝热替换。正常计划任务仍在结束时关闭浏览器，保留会话只用于当前开发诊断。
