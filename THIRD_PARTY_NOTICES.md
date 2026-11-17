# 第三方代码与素材

## OK-NTE 粉爪路线

`src/cloud_nte/game/heist_routes/HeistPathA.py`、`HeistPathB.py`、`HeistPathC.py`
及该目录的 `assets/`、`heist_adapter.py` 中的交互与拾取流程，
改编自 [BnanZ0/ok-nte](https://github.com/BnanZ0/ok-nte)，
固定提交 `e684d80fbbc360fc6bde7a5d7747b209432a362a`。
路线 A 的上游说明注明路线参考自 Bilibili UP 主“早柚大魔王丶”。

这些文件按 GPL-3.0 提供，完整许可位于
[`src/cloud_nte/game/heist_routes/LICENSE`](src/cloud_nte/game/heist_routes/LICENSE)。
本项目的浏览器改动包括异步执行、持久化切队恢复、受限的按键生命周期、
画面检查点、遇险撤退、取消清理，以及禁止自动转入战斗。
`scripts/import_heist_routes.py` 从上述固定提交生成路线和素材，不执行上游代码。
`python -m scripts.audit_heist_routes` 在不启动游戏的情况下，将固定版本的路线类与
浏览器路线接到同一个操作记录器，比较 B/C 路线的三种避战策略及三个出口分支。
上游桌面任务和输入模块不会被导入。CI 使用已提交的上游操作摘要进行回归。

分发包含这些 GPL 组件的组合程序时，须遵守 GPL-3.0，包括提供对应源码及许可。
私有仓库中的完整源码与发行构建保持在同一提交；原游戏素材的权利归其权利人所有。

## 自行采集的界面识别素材

`src/cloud_nte/game/assets/manifest.json` 逐项记录自行采集的游戏界面小图、用途和摘要。
编队识别新增的 `party_name_yi.png` 仅包含“翳”的名字字形，不包含账号标识。
