# 粉爪 B 线早雾分支验收记录

本次以交接分支 `c8acb57` 为基线，参考 [OK-NTE 固定提交 d64b1bc](https://github.com/BnanZ0/ok-nte/tree/d64b1bccaee217f010adf6d58635b2816127b344)。单轮使用 1 号翳、3 号薄荷和战斗列表 `[4]`（早雾）。进入挑战前按选定编队核对这三个名字和号位。玩家可自行选择 2 号角色。

**本版云端验收只完成了静态核对。** 以下各段均待新账号登录后实测。最后成功路段和第一个实机失败点目前均无记录。

| 环节 | 上游函数 | 本地执行位置 | 核对结果 |
| --- | --- | --- | --- |
| 找小吱、参加、进入挑战 | 云端沿用已有入口 | `task.enter_round` → `enter_panel`、`entrance_from_teleport`、`walk_from_bank_front`、`skip_intro`、`wait_round_ready` | 六个函数与交接提交语法树相同。入场同时要求计时器与队伍 HUD。 |
| 大厅 → LG1 | B.`goto_lg1_skip_Sakiri`、`lobby_open_door_check`、任务的 `wait_team_ui_settle` | `HeistPathB.lobby_to_lg1` | 静态相符。薄荷开场的数次定长冲刺与翳按住 Shift 期间横移均保留。 |
| LG1 → LG2 | B.`lg1_wp1_safer` → A.`lg1_wp2` → A.`lg1_wp3` → B.`lg1_wp4_buster` → B.`lg1_wp5_buster` → 转场 | `HeistPathB.lg1_to_lg2` | 静态相符。保留原激光段等待和限定时间的互动提示监视。 |
| LG2 两个出口探测及搜刮 | A.`lg2_wp1_to_exit1` → A.`lg2_wp1_remains` → B.`lg2_wp2_to_exit2_safer` | `HeistPathB.lg2_to_extraction` 前半段 | 静态相符。开放须看到撤离预览，关闭须看到“撤离点已关闭”。两者都没看到即停。 |
| LG2 激光房 → 当轮出口 | A.`lg2_wp3_to_layzer_room` → `lg2_wp3_in_layzer_room` → `lg2_wp4` → `lg2_wp4_to_exit1/2/3` | `HeistPathB.lg2_to_extraction` 后半段 | 静态相符。保留上游按探测结果选择出口的优先级。 |
| 安全撤离与结算 | `walk_until_extract_panel`、`exit_heist`、`wait_click_confirm` | `BrowserHeist.walk_until_extract_panel`、`task.extract`、`wait_settlement` | 最终面板、可选二次确认、结算标题和返回大世界均有画面判断。只有完成结算并回到大世界才计一轮。 |

## 时延与信号

- `send_key_down/up` 经过仓库现有的浏览器输入层。翳在大厅持续按 W 和左 Shift 时会穿插 D；LG1 WP5 的 `perform_avoidance_action` 按原顺序执行 W 按下、0.1 秒、Shift 按下、1 秒、Shift 松开、0.1 秒、W 松开。拾取键 F 依照上游开启和停止拾取循环。
- 上游固定依赖 `ok-script==3.0.6` 的 `check_interval` 仅在限频操作实际发出时更新时间。角色确认用 `switch_char` 单独限频。云端按同样的规则发送按键，通过新画面确认活动头像。普通跑图不读坐标、不做卡墙修正。
- `HeistPath.sleep` 在上游用精密计时收尾；本地沿用单调时钟的截止时间和 Windows 高精度等待。脚本等待值相同。浏览器发送成本、视频回传和游戏端执行延迟只能通过实机定位。DOM 回归已验证 W 与 Shift 的重叠、约一秒的 Shift 长按及中断释放。
- `wait_and_interact`、保险箱、出口状态和楼层诊断均以实际识别结果推进。必经门缺提示或开锁过程未确认时记录路段、交互序号和原因。大厅仍有 F 提示时保留上游的早雾控场或清场分支，激光房显式可选的探测仍可跳过。普通乘梯沿用 HUD 消失再恢复；没捕获到消失、或需验收分段边界时读取楼层栏。
- `AutoHeistTask.sleep_check` 还会处理中途弹出的月卡窗口。本次云端路线没有等价的月卡弹窗信号；发生遮挡时由下一处必要的 HUD 或互动检查报错，根据失败截图定位。输入接口也不提供服务器收到位移的回执，仍须在只读观看页核对薄荷起步和翳横移。
- `record_failure` 在退本前请求一张现场图，诊断结果记录文件名或截图失败原因。常规日志显示路段、切人、互动和失败原因。诊断目录另存 `heist-replay-*.jsonl` 的相对时间及按键记录，可定位同一路段内第一次出现差异的动作。

## 登录后的实机顺序

在当前工作树的管理页手动添加并登录测试账号。使用同一数据目录 `.data` 和一个就绪账号，结束管理服务以交还控制器锁，按[只读联调说明](live-debugging.md)启动诊断。

```powershell
uv run --extra vision python scripts/inspect_game_ui.py --data-dir .data --interactive --skip-basics --pause-on-ready --view-only --seconds 5400
```

等待观看页显示本次实时画面和执行日志，每次只向 `.data/game-inspection/commands.jsonl` 追加一条命令。依次验证入场、大厅至 LG1、LG1 至 LG2、LG2 至撤离，最后进行独立的完整一轮。分段测试从同一进本流程建立起点，前置路段实际走到对应电梯；开始和结束边界分别记录在 `segment_test`。这保留了进入测试路段时的位置、角色与视角。提前结束的轮次走正常退本与编队恢复。

```jsonl
{"type":"action","name":"heist_probe","stop_after":"entry","snapshot":false}
{"type":"action","name":"heist_probe","segment":"lobby_lg1","snapshot":false}
{"type":"action","name":"heist_probe","segment":"lg1_lg2","snapshot":false}
{"type":"action","name":"heist_probe","segment":"lg2_exit","snapshot":false}
{"type":"action","name":"heist_probe","stop_after":"extraction","snapshot":false}
```

每次记录最后确认边界、首次失败路段和交互序号。旧版成功撤离轮 `heist-replay-1795131533226887100.jsonl` 的摘要以 LG2 出发为零点，记录了 00:31 一号出口后通道、02:18 二号出口、02:59 前往激光房、03:19 进入激光房和 04:19 返回二号出口。仓库留存的是摘要和部分画面。实测失败时先按动作对齐，考虑旧版队伍和走法差异，再决定是否调整具体一处等待。[历史回放时间表](../src/cloud_nte/game/modules/old_heist/gallery_route.md)

## 重复离线核对

```powershell
uv run python scripts/audit_heist_b.py <OK-NTE检出目录>
uv run --extra vision pytest tests/test_browser.py -k heist
```

审计读取指定 Git 对象，比对 16 个录制方法的条件、调用、参数、等待和三个出口的调度顺序。异步传输、诊断边界与容许上游处理受阻门的标记单独处理。辅助方法的画面效果留给实机验收。
