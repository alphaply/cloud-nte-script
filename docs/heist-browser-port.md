# 粉爪大劫案的浏览器移植

浏览器从 OK-NTE 的 `e684d80` 固定版本导入 B 和 C 的按键序列。路线包括入场寻路、两次乘梯、办公层与藏品层搜刮、检查可用出口和撤离。A 源文件提供 B、C 共用的路段。在原路线指定的交互和阶段边界，浏览器从云视频核对提示、开锁、楼层和结算。[OK-NTE 固定源码](https://github.com/BnanZ0/ok-nte/tree/e684d80fbbc360fc6bde7a5d7747b209432a362a)

旧浏览器实现和它当时的测试保存在本地 `codex/heist-legacy-20261119`（`b14e115`）。本页记录当前按键回放版本的验收。

## 配置

在 WebUI 清单中选择「粉爪大劫案」，分别填写路线、避战方式、避战号位、跑图号位和战斗号位。预设队伍留空时使用游戏当前队伍。

| 路线 | 避战配置 | 编队要求 |
| --- | --- | --- |
| B | 长按 Shift（翳）、长按攻击（浔），或留空避战位 | Shift 分支在大厅开门时优先由所选战斗位中的早雾释放 E 控场。若未选早雾，由编号最小的战斗位释放 E。 |
| C | 点按 G（残虹），填写残虹所在号位 | C 的大厅和藏品层使用残虹的技能。 |

B 线调试沿用游戏第 1 队的原有站位。1 号翳长按 Shift 避战，3 号薄荷跑图，战斗位依次配置为 2 号浔和 4 号早雾。大厅开门时由 4 号早雾放 E 控场。常规接战按战斗位配置顺序，优先选择健康角色。上游按战斗位编号选择控场角色，浏览器模块会优先识别配置中的早雾。[上游路线 B 的换人规则](https://github.com/BnanZ0/ok-nte/blob/e684d80fbbc360fc6bde7a5d7747b209432a362a/src/heist_path/HeistPathB.py#L625)

镜头设置中将「移动镜头修正」设为禁用，「按下锁定镜头回正」设为启用。清单可以在运行前核对这两个选项。

## 验证与联调

用本地 `build/references/ok-nte` 检出固定提交后，可以复现导入和对照检查。

```powershell
uv run python scripts/import_heist_routes.py
uv run --extra vision python -m scripts.audit_heist_routes
uv run --extra vision pytest tests/test_heist_replay.py tests/test_browser.py tests/test_navigation.py
```

离线对照逐项比较上游按键表和导入后的原始按键表，覆盖 B 的 Shift、长按攻击、无避战，C 的 G，以及对应的清怪分支与三个撤离出口。19 组情形合计 16,996 次操作相符。

浏览器 B 路线在第一道门打开后，让 1 号翳长按 Shift 直穿门框，进入大厅后再向右绕过柜台。第二道门的格栅明显偏向一侧时，角色会贴墙横移，看到「强制开启」后停下撬锁。第一部电梯前，早雾长按 E 0.85 秒，松键后原地重复空格接普攻。连续确认守卫血条消失后靠近电梯，分别识别撬锁、开门、前往 LG1 和抵达办公层。

在藏品层试探撤离点时，关闭的出口会显示「撤离点已关闭」。开放的出口会弹出预览，脚本按 Esc 关闭预览，确认队伍界面恢复后继续搜刮。路线 B 在一号撤离点观察巡逻红光，在后墙壁龛对正展台以穿过柱子与展柜之间的通道，返程从壁龛观察下一次巡逻。检测到追击时会释放键鼠、退出当前轮。只有拿到撤离结算并回到大世界的轮次计为成功。

入场前逐个读取队员生命，低于 20% 时先到维特海默塔恢复，再前往总行。接战时，前台战斗位生命降至 20% 或以下，优先由健康战斗位接手。如果两人都残血，留用仍在场的存活战斗位。从避战位或跑图位切回时，选择上一次读到的剩余生命比例较高者。只有复活窗口逐一确认所有配置的战斗位均已倒下，才因队伍倒下结束本轮。脚本按 Esc 关闭复活窗口，保留复活道具。技能特写期间读不清的血量记为未知。

按项目的[实机诊断说明](live-debugging.md)启动 `--view-only`。在已确认的安全停留读取观看页，通过 `commands.jsonl` 提交一轮测试。角色已经站在小吱交互处时可加 `at_npc`。

```json
{"type":"action","name":"heist_probe","label":"oknte_b_replay","at_npc":true,"stop_after":"extraction","pause_after":true,"config":{"route":"B","avoid_method":"shift","avoider_slot":1,"fighter_slots":[2,4],"runner_slot":3,"check_camera":true}}
```

`stop_after` 也可选 `elevator1`、`elevator2` 或 `loot`。到达检查点会释放键鼠，退出本轮并回到安全停留。完整挑战在结算页核对收益、爪爪币和藏品价值。诊断目录中的 `heist-replay-*.jsonl` 保存本轮按键、换人及交互的相对时间，`heist_probe_result.json` 保存结果和失败现场。
