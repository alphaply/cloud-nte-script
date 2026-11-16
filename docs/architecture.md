# 架构与开发约定

控制进程运行 FastAPI、单个 APScheduler 与 SQLite。所有数据库变更均在控制进程内完成。
WebUI 是 Vue 静态产物，运行时无需 Node.js。`/api/v1/openapi.json` 经管理员鉴权后提供接口契约。
开发时用 `scripts/export_openapi.py` 离线导出，再生成前端类型。

Worker 通过 multiprocessing 的 spawn 模式启动，独立持有 Playwright、Chrome 和账号目录锁。
父子进程通过有界队列交换命令和事件，子进程不访问数据库。控制进程只允许一个 Worker；登录也占用这个槽位。
控制服务的数据目录锁避免两个实例使用同一数据库。SQLite 局部唯一索引确保同一账号最多一个 queued/running 任务，包含并发 API 提交。

```mermaid
flowchart LR
    UI[Vue WebUI] --> API[FastAPI 控制服务]
    API --> DB[(SQLite WAL)]
    Scheduler[APScheduler] --> API
    API -->|spawn / IPC| Worker[单个执行 Worker]
    Worker --> Browser[完整 Chrome / 独立账号目录]
    Browser --> Frames[视频帧与截图]
    Frames --> Vision[OpenCV / CPU OCR]
    Vision --> Tasks[任务逻辑]
    Tasks -->|DOM / 键鼠| Browser
    Worker -->|状态与指标| API
    API -->|SSE / 受保护 WebSocket| UI
```

## 任务协议

`tasks.py` 的注册表包含标识、名称、Pydantic 参数模型、能否定时运行和异步执行函数。
任务接收 `TaskContext`，通过 `browser.frames`、`browser.input`、`log`、`emit` 获取能力。
视觉模块按需实例化 `Vision(runtime_dir)`，支持帧解码、模板匹配、ROI OCR。OCR 默认 PP-OCRv4 mobile、ONNX CPU、两条计算线程。
返回结果包括 `status`、`message` 与任务特定数据。使用 `TaskError(code, message, status)` 报告可理解的失败；不得将凭据或原始浏览器异常 URL 写入日志。

`waiting_login` 是结束本次运行并等待人工处理的状态。重新登录后用户点击重试，重新从页面状态检查开始。
服务重启将 running 标记为 interrupted，保留 queued。调度器将错过的多个触发合并为一次；账号已经活动或停用时跳过本次触发并推进下次时间。
系统不提供远程游戏操作的“恰好一次”保证；新增任务必须通过游戏界面确认动作结果，不能简单重放未知结果的购买或领奖操作。

## 日常计划与反馈

`RoutineConfig` 复用 `use_weekday_plan` 区分常规与星期安排，无新增数据库表。常规模式先用独立周本目标生成执行计划，再按培养优先开关读取实时需求；默认副本按实际体力、保留量和本轮预算自动循环。只读 `PlanResolution.automatic_runs` 表达这种执行语义，不把计算次数或内部循环上限写回用户的 `FarmTarget.runs`。周本、普通本与追猎共享 `StaminaLedger`，只有确认奖励和扣减才记账。

星期模式按游戏日期选择有序目标，逐项达到次数后继续，可包含周本。周本剩余为 0 时跳过并处理后续目标；显式空列表是休息日，不能被培养计划或常规周本覆盖。未单独安排的日期沿用默认列表，仍按配置次数执行。旧日常 `weekly` 步骤在模型校验时合并为单个 `stamina`。独立周本接口保留兼容；新建定时计划的主要入口为日常、店长特供和云时长签到。

日常按需读取账号资源与培养状态，不要求用户先运行读取任务。培养读取失败、已配置培养全部完成或领奖未确认均不能触发额外刷默认材料；只剩周本材料且实读周本次数为 0 时，才启用培养页推荐空幕分支。赠礼界面只配置角色与每日份数，执行时每次识别当前喜爱、有限次数普通礼物及库存，不复用旧指定图标作自动选礼依据；单份和批量都依靠全账号与角色次数的准确扣减确认。

`task_phase` 描述步骤开始和页面恢复，`step_result` 保存每项结果与耗时，已确认的领奖凭据及时发出并在异常结果中保留。普通步骤失败且配置允许继续时，先释放输入、确认回到主界面，再执行下一项；恢复失败将余项标记为未开始，登录、网络和扣费结果不明仍停止当前账号。运行详情优先展示阶段与业务结果，技术日志、战斗性能、运行资源与识别耗时默认折叠；持久化指标用于诊断，不推导领奖成功。

邮件领取使用一次点击后的短时帧缓冲，保留可能在 OCR 期间消失的全局提示；只有完整高置信度无附件横幅或奖励标题才能确认。该低频步骤最多保留六帧，不改变战斗决策只处理最新帧的策略。实机结果及历史边界见 [浏览器适配记录](browser-game-modules.md)，新增代码能力不能替代逐项实机验收。

## 登录与控制

独立 profile 保留 Cookie、localStorage、IndexedDB 和站点设备标识。Windows 与 Linux 不共享 profile，不复制用户日常 Chrome 的配置。
第一次登录可自动绑定官方通行证 UID，也可先填写预期 UID；后续发现不匹配即停止。
登录任务默认十分钟、最大三十分钟。手机验证码由用户手动填写，没有短信平台或验证码识别服务。
账号可选配置手机号；Worker 只将其填入官网输入框。短信和接管操作不落盘。登录接管默认裁剪到验证码或登录面板，画面附带原始视口坐标；鼠标和触摸映射回该区域，拖动期间固定裁剪区域，避免验证码动画导致坐标漂移。
WebSocket 仅一个客户端可占用接管权，关闭连接释放按键。只有登录任务允许人工输入，探针只允许查看画面，避免与任务输入冲突。
画面按需以约 2 FPS 发送，不持续录制；浏览器调试连接由 Playwright 内部管理，不公开 CDP 端口。

管理端使用数据目录生成的随机口令交换 HttpOnly、SameSite=Strict 的 12 小时签名会话。
REST、SSE、WebSocket 均鉴权，写请求校验 Origin，WebSocket 必须同源。
公网部署应通过 HTTPS 反向代理，并设置 `CLOUD_NTE_COOKIE_SECURE=true`；默认仅本机映射端口。
profile 是敏感数据。Linux 目录权限为 0700；Windows 使用用户数据目录继承的访问权限。它不是应用层加密的保险箱，备份应使用加密存储。

## 画面和控制边界

DOM 用于云游戏外壳，游戏本身采用画面识别与浏览器输入。视角适配器向实际输入节点发送 `movementX/movementY`：优先选择指针锁定元素、`gamePlayLayer` 覆盖层，再兼容 `WelinkGameVideo` 等节点；不能假定监听器始终绑定在 video 上。本地事件接收通过不等于服务器端视角已成功转动。
`browser_probe` 的 `camera_verified` 默认 false，必须结合真实画面单独验收。
可选的进入地图步骤只点击底部中心 OCR 高置信度识别的“进入游戏”，间隔至少八秒、最多三次，并检查地图 HUD 与生命值确认结果；已有地图直接返回。标题消失时不盲点原坐标，验证码出现即停止。输入测试另外检查地图状态，失败则保存游戏区域供诊断。
免费时长显示可能取整，进入游戏前预留两分钟并设墙钟上限；未知余额、余量不足时拒绝进入。
默认关闭付费时长消耗；显式打开该参数只允许消耗已有时长，不操作充值界面。
正常结束尝试退出云会话并关闭浏览器，取消释放按键。超过关闭宽限期则终止该 Worker 的进程树。

自动战斗单独运行最新帧观察器、低频文字校验和短输入循环。通过 `requestVideoFrameCallback()` 跟踪新视频帧，在浏览器内将头像、E/Q、血条和敌人计数裁成 870×248 的图集；不在每次出招前生成完整游戏 PNG。OpenCV 识别当前角色、图标明暗和白色／红色生命条；生命数字遮住的中段标记为近似值，由共享帧 OCR 复核。只有最新一帧保留给决策，OCR 不建立待处理队列。

敌人计数先由 OCR 确认，再用其文字轮廓作为战斗状态标记。标记变化或消失即暂停输入，低频 OCR 复查计数、胜负；不能只凭计数满或 Boss 血条消失记为获胜。正常战斗图集采样目标 10 Hz，实际频率写入结果。新帧超过 350 ms 时暂停视频图集模式输入，超过 3 秒没有新帧时退出；局部读取被浏览器拒绝时回退截图并报告实际取帧来源，不宣称回退模式达到相同频率。

攻击拆为可中断的单次短点击；换人须确认头像后再施放新角色技能，技能动画留有短暂间隔。定时闪避不能在慢帧下持续抢占所有动作。技能输入和图标由可用转为不可用的次数分别记录，不将按键发送当作施放成功。当前闪避为受击应对和节奏闪避，未把它标为预警提示触发的精准闪避。OK-NTE 的声音识别使用提示音匹配；浏览器音轨采集和自采提示音仍需单独验收。

倒下后的恢复必须前往已识别的维特海默塔，再检查全队可用，最后返回原副本复查消耗与次数。实测传送到周本入口本身不会复活倒下角色，不能把所有带“传送”的入口视为恢复点。恢复失败保留原战斗统计；重试有上限，恢复确认前不再次进本。
Windows 使用带 KILL_ON_JOB_CLOSE 的 Job Object 管理 Worker 和浏览器子进程；控制服务退出或 Worker 崩溃后也回收残留进程。
Linux Worker 使用独立进程组及父进程退出信号。实现依据：[Windows Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)、[Linux PR_SET_PDEATHSIG](https://man7.org/linux/man-pages/man2/PR_SET_PDEATHSIG.2const.html)。

官方排队状态作为 `RunEvent` 保存，每 5 秒采样，终态额外保存一次；无需引入第二套任务队列表。
`/api/v1/queue/stats` 聚合每次运行的最新样本。Worker 没有发布终态就崩溃时，统计以持久化 Run 状态修正，避免历史记录一直显示“正在等待”。

## 参考来源

- [March7thAssistant 云游戏控制](https://github.com/moesnow/March7thAssistant/blob/main/module/game/cloud.py)：参考浏览器持久化与云游戏生命周期思路。
- [OK-NTE](https://github.com/BnanZ0/ok-nte)：参考任务组织和视觉自动化思路。
- [官方云异环网页](https://yh.wanmei.com/cloud/)：适配当前页面选择器及媒体、输入能力。

本项目核心为独立实现，当前未复制两项目代码或图像素材；未来引入第三方内容需记录具体来源、版本和许可证。
