# 第三方代码与素材

## WebUI 模块图标

任务模块使用 Lucide 的 Vue 图标。构建后的 WebUI 随附原始许可。[Lucide](https://lucide.dev/) · [许可文本](frontend/public/licenses/lucide.txt)

## OK-NTE 粉爪路线

`src/cloud_nte/game/modules/heist/routes/HeistEntrancePath.py`、`HeistPathA.py`、`HeistPathB.py`、`HeistPathC.py`，
该目录 `assets/manifest.json` 列出的模板，以及 `browser.py` 中的交互与拾取流程，
改编自 [BnanZ0/ok-nte](https://github.com/BnanZ0/ok-nte)，
当前路线固定提交 `d64b1bccaee217f010adf6d58635b2816127b344`。
旧版保存在 `src/cloud_nte/game/modules/old_heist`，使用 `e684d80fbbc360fc6bde7a5d7747b209432a362a` 的录制与此前的浏览器修正。
路线 A 的上游说明注明路线参考自 Bilibili UP 主“早柚大魔王丶”。

这些文件按 GPL-3.0 提供，完整许可位于
[`src/cloud_nte/game/modules/heist/routes/LICENSE`](src/cloud_nte/game/modules/heist/routes/LICENSE)。
浏览器适配包括异步输入、云视频识别、切队恢复和取消后的键鼠释放。
浏览器回放通过本项目的输入接口执行这些路线。

分发包含这些 GPL 组件的组合程序时，须遵守 GPL-3.0，包括提供对应源码及许可。
私有仓库中的完整源码与发行构建保持在同一提交；原游戏素材的权利归其权利人所有。

## 自行采集的界面识别素材

`src/cloud_nte/game/assets/manifest.json` 逐项记录自行采集的游戏界面小图、用途和摘要。
编队识别新增的 `party_name_yi.png` 仅包含“翳”的名字字形，不包含账号标识。
`src/cloud_nte/game/modules/old_heist/routes/assets/reception_seal.png` 和 `reception_chair.png` 取自浏览器实测画面的门拱和椅背局部，用来确认接待桌走位偏差。

## OK-NTE weekly reward detector

The bundled OpenVINO model under `src/cloud_nte/game/modules/stamina/assets/weekly_reward` comes from `BnanZ0/ok-nte` commit `5bb4fbad0c7543a2ba9bf207db1bd9753f1eadd8`, directory `assets/openvino`. The accompanying original metadata identifies Ultralytics YOLO26s, class `boss_claim`, and AGPL-3.0. Model source and licensing information are available at https://github.com/BnanZ0/ok-nte/tree/5bb4fbad0c7543a2ba9bf207db1bd9753f1eadd8/assets/openvino and https://www.gnu.org/licenses/agpl-3.0.html.

The combat audio diagnostic uses the dodge and counter cues from the same local OK-NTE revision, original paths `assets/sounds/dodge.wav` and `assets/sounds/counter.wav`. The upstream project license is GPL-3.0.

## Playwright Docker 浏览器沙箱配置

Compose 使用 Playwright v1.55.0 的 seccomp 配置，允许非 root Chromium 建立浏览器沙箱。该策略随源码提供，并内嵌在单文件部署的 `compose.yaml` 中。[上游配置](https://github.com/microsoft/playwright/blob/v1.55.0/utils/docker/seccomp_profile.json) · [Apache-2.0 许可](packaging/docker/LICENSE-playwright)

## OK-NTE 排球

排球比赛与结算逻辑、排球识别小图及退出图标来自 BnanZ0/ok-nte 的 `b93c7049cdc7d5ea8b0dd5c4f28983be0a5d8ed6`，按上文 GPL-3.0 许可提供。
