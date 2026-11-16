# 店长特供自动选人：实现边界与接入

2026-11-16 核对本地 OK-NTE `98959d1eda5ff47eb25309cca6f3e05a25ba6495`。上游 [OwnerSelectionTask](https://github.com/BnanZ0/ok-nte/blob/98959d1eda5ff47eb25309cca6f3e05a25ba6495/src/tasks/OwnerSelectionTask.py) 要求先配好游戏内挂机流派，只处理开局、营业结果和退出重开。上游没有可直接移植的店长自动配队实现。

可参考的机制在 [CustomCharManager](https://github.com/BnanZ0/ok-nte/blob/98959d1eda5ff47eb25309cca6f3e05a25ba6495/src/char/custom/CustomCharManager.py) 和 [CharFactory](https://github.com/BnanZ0/ok-nte/blob/98959d1eda5ff47eb25309cca6f3e05a25ba6495/src/char/core/CharFactory.py)：头像局部特征与角色关联、分辨率相关的内存缓存、OpenCV 模板匹配、先复核原角色再全库寻找，未知时保留未知。战斗头像与店长选人头像属于不同界面，不能共享未验证的坐标或特征。

## 已实现的配队模块

`game/city_party.py` 提供：

- 精确名称规范化，支持明音 / 明音凛别名，不根据模糊 OCR 猜名字。
- 从完整、已确认可用的角色集合中选择现有已验证组合：白藏 + 海月 + 早雾，或白藏 + 海月 + 娜娜莉。优先保留已有组合，减少重复换人。
- 仅在两次可靠名称一致后关联头像；按账号、分辨率和界面资源版本隔离缓存。最多保留每角色三个样本。
- 小头像 OpenCV 匹配同时检查相似度与第一、第二候选差距；未知或歧义不输出角色名。
- 可序列化头像缓存；最多十二页、遇重复页停止，允许一次重新扫描。

`game/city_staff_ui.py` 已接入 `city.require_afk_staff`：打开「替换雇员」、扫描姓名卡片、移除非目标、补齐目标、确认并核对选关页的三名雇员。沿用 `afk_build_ready` 字段作为「启用店长 1-1 挂机」，默认关闭，兼容原配置。

选中检测通过真实历史回放区分编号圆圈与悬停粉框。头像缓存保存在各账号浏览器目录的 `cloud-nte-owner-staff.json`，只存局部图像，不含验证码、整帧截图或输入日志。**代码接入与回放已通过，新版本实时自动选人仍待实机验收**。

## 实机接入顺序

1. 进入店长 1-1 选关页，读取现有三人姓名。已经满足组合时直接复核并继续。
2. 只在确认选人界面后扫描完全可见的角色卡片。以姓名条 OCR 做低频复核，获得同名第二帧后才缓存；定位时使用缓存，每次发出点击前仍核对实际姓名与锁定文本。灰色或识别不清的角色不作为可用候选。
3. 按实际观察到的卡片顺序滚动，使用稳定的角色集合/页面签名判重。找到完整组合后停止扫描；未找到时回到列表顶部重扫一次，不能无限滚动。
4. 每次点击候选后读取编号圆圈的已选反馈，未生效时不反复点击，并清除该角色的缓存、保存诊断。最后返回选关页连续两次核对完整三人姓名，由原关卡流程复核关卡。未确认时结束该模块，不开始营业。
5. 缓存失效、分辨率变化、新角色和头像替换都走同一有限重扫路径，不新增 WebUI 高级设置。

## 回放证据与待验收范围

- `.data/game-inspection/owner_stage_1_1.png`：选人入口「替换雇员」。
- `owner_staff_current.png` / `owner_staff_lower4.png`：顶部与滚动后的完整卡片、编号圆圈、半张卡片截断。
- `owner_staff_remove_nana.png` / `owner_staff_add_zaowu.png`：取消娜娜莉后第 2 槽为空；选择早雾后出现编号 2。
- `owner_staff_confirmed.png`：返回选关页后的白藏、早雾、海月姓名。

上述选人弹窗已裁掉外围和 UID，保存在 `tests/fixtures/owner_staff` 供确定性回放。灰色/锁定不可选测试为派生场景，尚需真实未拥有账号补验。实时验收可以只执行 `require_afk_staff`，不会开始营业或消费都市活力。
