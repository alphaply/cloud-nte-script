# 第三方代码与素材

## OK-NTE 粉爪路线

`src/cloud_nte/game/heist_routes/HeistEntrancePath.py`、`HeistPathA.py`、`HeistPathB.py`、`HeistPathC.py`，
该目录 `assets/manifest.json` 列出的模板，以及 `browser.py` 中的交互与拾取流程，
改编自 [BnanZ0/ok-nte](https://github.com/BnanZ0/ok-nte)，
固定提交 `e684d80fbbc360fc6bde7a5d7747b209432a362a`。
路线 A 的上游说明注明路线参考自 Bilibili UP 主“早柚大魔王丶”。

这些文件按 GPL-3.0 提供，完整许可位于
[`src/cloud_nte/game/heist_routes/LICENSE`](src/cloud_nte/game/heist_routes/LICENSE)。
浏览器适配包括异步输入、云视频识别、切队恢复和取消后的键鼠释放。
`scripts/import_heist_routes.py` 从上述固定提交生成路线和素材，不执行上游代码。
`python -m scripts.audit_heist_routes` 在不启动游戏的情况下，将固定版本的路线类与
浏览器路线接到同一个操作记录器，比较避战、战斗和撤离分支。
上游桌面任务和输入模块不会被导入。CI 使用已提交的上游操作摘要进行回归。

分发包含这些 GPL 组件的组合程序时，须遵守 GPL-3.0，包括提供对应源码及许可。
私有仓库中的完整源码与发行构建保持在同一提交；原游戏素材的权利归其权利人所有。

## 自行采集的界面识别素材

`src/cloud_nte/game/assets/manifest.json` 逐项记录自行采集的游戏界面小图、用途和摘要。
编队识别新增的 `party_name_yi.png` 仅包含“翳”的名字字形，不包含账号标识。
`heist_routes/assets/reception_seal.png` 和 `reception_chair.png` 取自浏览器实测画面的门拱和椅背局部，用来确认接待桌走位偏差。
