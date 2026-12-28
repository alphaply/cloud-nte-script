# 远端目录 v2 数据契约

`cloud-nte-docs` 维护角色、配队、兑换码、推荐预设和公告，向站点根目录下的 `downloads/` 导出全量快照。`cloud-nte-script` 按本契约拉取、校验并在本地使用。普通新角色可复用已支持的动作，新增兑换码只需发布数据。新增执行能力须先在主程序实现并验收。校验实现见 [catalog_schema.py](../../src/cloud_nte/core/catalog_schema.py)，正反例见 [test_catalog_schema.py](../../tests/test_catalog_schema.py)。

## 文件与发布顺序

| 清单键 | 站点相对路径 | `schema` | 单文件上限 | `count` 的含义 |
| --- | --- | --- | --- | --- |
| 清单自身不列入 `files` | `downloads/manifest.json` | 2 | 32 KiB | 无 |
| `profiles_v2` | `downloads/profiles-v2.json` | 2 | 512 KiB | `profiles.length`，1–100 |
| `synergies` | `downloads/synergies.json` | 2 | 64 KiB | `reactions.length`，固定 8 |
| `codes` | `downloads/codes.json` | 2 | 128 KiB | `codes.length`，0–512 |
| `strategies_legacy` | `downloads/strategies.json` | 1 | 32 KiB | `teams.length`，1–24 |
| `presets`（可选） | `downloads/presets.json` | 2 | 64 KiB | `presets.length`，1–24 |
| `notices`（可选） | `downloads/notices.json` | 2 | 32 KiB | `notices.length`，0–32 |

路径一律相对文档站根目录。例如部署在 `/cloud-nte-docs/` 时，将 `downloads/codes.json` 拼到该前缀下。禁止附加域名、前导 `/`、`..`、查询参数或片段。清单保留四个必填键，另有两个独立可选键。键和路径必须一一对应，禁止未知键和路径交换。

1. 发布端先生成四份必填内容和本次发布的可选文件，对最终 UTF-8 文件逐一计算长度和摘要，最后发布清单。1 KiB 等于 1024 字节。长度包括空格、换行和最后一个换行符，按 HTTP 内容解压后的原始字节计算。
2. 拉取端从配置的文档站读取清单和固定文件，不发送账号、昵称、游戏数据或登录凭据。流式读取时就要执行各文件上限，不能只信任 `Content-Length`。禁止跨站重定向。来源链接仅供用户查阅。
3. 先用 `RemoteManifest.model_validate_json(raw)` 校验清单，再检查 `min_app_version`。每份内容先用 `entry.verify_bytes(raw)` 核对长度和摘要，v2 文件再用相应模型的 `model_validate_json(raw)` 校验。解析后的 `dict` 不保留原始字节长度。逐项比对实际 `count` 和 v2 文件的 `version`、`updated_at`，防止混用不同批次。旧版文件按下文单独解析。
4. 校验通过后才替换本地快照。读取失败、版本过低、完整性或格式错误时保留最后可用数据。SHA-256 用于核对文件与清单的一致性，站点信任由配置的来源和 HTTPS 保证。

所有文件均为纯 JSON 数据。字段名区分大小写，拒绝未知字段、错误类型、非有限数值、脚本、表达式、自由键鼠指令、动态导入和远端指定的执行入口。禁止执行文本、拼接为 HTML 或交给脚本解释器。动作只允许映射到本地已注册的实现。破坏兼容性的变更需升级 `schema`，不得复用 v2 字段改变语义。

## 公共字段与 `downloads/manifest.json`

所有 v2 JSON 顶层均为对象，必须包含整数 `schema` 值 `2`、`version` 和 `updated_at`。同一批次的 `version` 是一致的 1–80 字符无空白字符串，用于比较快照是否相同。`updated_at` 表示相应文件的更新时间。文中时间戳采用带时区的 ISO-8601，如 `2026-12-12T08:00:00Z` 或 `2026-12-12T16:00:00+08:00`，秒后可带 1–6 位小数。日期必须真实有效。

清单另含 `min_app_version` 和 `files` 两个必填字段。`min_app_version` 是应用最低版本，使用三段或四段十进制数字，如 `0.1.4.50`，按数字分段比较，缺少的末段视为 0。`files` 包含上表四个必填项和已发布的可选项，每项都包含以下五个字段。

| 字段 | 类型与限制 |
| --- | --- |
| `path` | 表中该键对应的固定路径 |
| `sha256` | 最终文件的 SHA-256，64 位小写十六进制字符串 |
| `bytes` | 正整数，不能超过该文件的上限 |
| `count` | 整数，计数对象和范围见上表 |
| `updated_at` | ISO-8601 时间戳，须与相应 v2 内容的时间一致。旧版文件在此记录导出时间 |

下列清单与本文后续六个 JSON 示例配套。摘要和长度按代码块内的 UTF-8 字节计算，换行使用 LF，保留最后一个 LF。导出时须按实际文件重新生成。

```json
{
  "schema": 2,
  "version": "2026.12.12.1",
  "updated_at": "2026-12-12T08:00:00Z",
  "min_app_version": "0.1.4.50",
  "files": {
    "profiles_v2": {
      "path": "downloads/profiles-v2.json",
      "sha256": "0059cad63a307815b1915ad7ce1b154b1539691f8a2c9cbdef4f0aa5aabeb900",
      "bytes": 1168, "count": 1, "updated_at": "2026-12-12T08:00:00Z"
    },
    "synergies": {
      "path": "downloads/synergies.json",
      "sha256": "d50f6f129c6e144c873001bd805eb2a02b378f7ef74626b3fa663624af5af754",
      "bytes": 862, "count": 8, "updated_at": "2026-12-12T08:00:00Z"
    },
    "codes": {
      "path": "downloads/codes.json",
      "sha256": "5ad89db808030319f8008c94309ebcdf9666a0ec423cbd8929e0727e9c8f6e0f",
      "bytes": 360, "count": 1, "updated_at": "2026-12-12T08:00:00Z"
    },
    "strategies_legacy": {
      "path": "downloads/strategies.json",
      "sha256": "bf3eacd527d7a46455444f447f2adb5bac6a9026921ffe54c034a469a8733155",
      "bytes": 153, "count": 1, "updated_at": "2026-12-12T08:00:00Z"
    },
    "presets": {
      "path": "downloads/presets.json",
      "sha256": "48979ad1668d4fecd275e3d450942d4660dd85a9ba180d6d1d99573a0eccc1b6",
      "bytes": 1203, "count": 3, "updated_at": "2026-12-12T08:00:00Z"
    },
    "notices": {
      "path": "downloads/notices.json",
      "sha256": "f615c3bf84e4809535123c3609a674442c43e05bf09dd5098bcfa4210ea41a02",
      "bytes": 519, "count": 1, "updated_at": "2026-12-12T08:00:00Z"
    }
  }
}
```

## `downloads/profiles-v2.json`

`ProfilesV2Pack` 在公共字段外包含 `profiles` 全量数组。每个 `CharacterProfileV2` 对象定义一名角色。允许加入内置四人之外的新角色，数组上限沿用旧 `ProfilePack`。下例为虚构角色，用于演示出招参数。

```json
{
  "schema": 2,
  "version": "2026.12.12.1",
  "updated_at": "2026-12-12T08:00:00Z",
  "profiles": [{
    "id": "demo-1", "character": "示例角色", "rarity": "A", "element": "光", "arc": "固态",
    "is_protagonist": false, "aliases": ["示例"], "ocr_fixes": ["示列角色"],
    "verified": "community", "summary": "开场提供增益，随后切换输出。",
    "guide_path": "strategies/demo-1.html", "role": "buffer", "tags": ["team_buff", "instant_cycle"],
    "skill_order": ["q", "e"], "priority": 80, "field_seconds": 4, "burst_seconds": 0,
    "ultimate_lock_seconds": 3, "cooldown_recheck_seconds": 4,
    "enhanced_e_after_q": false, "repeat_e_during_burst": false,
    "e_settle_seconds": 0.35, "q_settle_seconds": 0.7, "e_hold_seconds": 0.06, "q_hold_seconds": 0.3,
    "mechanics": {}, "e_mode": "tap", "q_mode": "hold",
    "heavy_attack": {"after_attacks": 3, "hold_seconds": 0.5}, "jump_attack": false,
    "quick_swap_after_skills": true, "prefer_reaction_entry": false,
    "burst_macro": ["q", "e", "attack", "heavy"],
    "role_variants": {"as_main_dps": {"priority": 50, "field_seconds": 8}, "as_sub_dps": {"field_seconds": 3}}
  }]
}
```

### 角色与定位

| 字段 | 类型与限制 |
| --- | --- |
| `id` | 唯一 slug，1–64 位小写 ASCII 字母或数字，可用单个 `-` 分隔各段 |
| `character` | 游戏内规范名，去首尾空白后 1–40 字符，全包唯一。沿用「明音」归一到「明音凛」 |
| `rarity` | `S` 或 `A` |
| `element` | `光`、`灵`、`咒`、`暗`、`魂`、`相` 之一 |
| `arc` | `固态`、`液态`、`气态`、`等离子`、`聚合` 之一 |
| `is_protagonist` | 布尔，默认 `false`。仅「异能者·零」或「零」为 `true`，二者只能有一份档案 |
| `aliases`、`ocr_fixes` | 别名与 OCR 误读形式，各为最多 16 项的字符串数组，单项去首尾空白后 1–40 字符，默认 `[]` |
| `verified` | `live` 表示实机验证，`community` 表示社区资料 |
| `summary` | 1–240 字符的非空白定位简述 |
| `guide_path` | 最多 200 字符的站点相对路径，段内为 ASCII 字母、数字、`_` 或 `-`，可用 `.html` 或 `/` 结尾 |
| `role` | `sustain`、`buffer`、`support`、`sub_dps`、`main_dps`、`balanced` 之一 |
| `tags` | 默认 `[]`，最多 32 个标签，匹配 `^[a-z][a-z0-9_]{0,39}$`。如 `instant_cycle`、`dot`、`followup`、`summon`、`break`、`shield`、`heal`、`team_buff`、`control` |

`build_alias_map(profiles)` 把规范名、别名和 OCR 误读映射到规范名，并补齐两种主角名和「明音」旧称。查询键统一调用 `normalize_character_name`，执行 Unicode NFKC、去空白和 `casefold`。同键指向多名角色时拒绝整包。玩家自定义昵称仅保存在本机 `Account.protagonist_name`，由消费端在当前账号范围内匹配主角，不写入公开目录。

### 出招参数与变体

除 `role` 外，下列 `RoleTuning` 字段均可省略。数值为闭区间，时间单位为秒。

| 字段 | 默认 | 限制或含义 |
| --- | --- | --- |
| `skill_order` | `["e","q"]` | 1–2 个不重复的 `e`、`q` |
| `priority` | 10 | 整数 0–100 |
| `field_seconds` | 4 | 0.5–30 |
| `burst_seconds` | 0 | 0–30 |
| `ultimate_lock_seconds` | 3 | 0.5–60 |
| `cooldown_recheck_seconds` | 4 | 1–30 |
| `enhanced_e_after_q`、`repeat_e_during_burst` | `false` | 布尔 |
| `e_settle_seconds`、`q_settle_seconds` | 0.35、0.7 | 分别为 0.1–5 和 0.1–8 |
| `e_hold_seconds`、`q_hold_seconds` | 0.06、0.06 | 各 0.01–2 |
| `mechanics` | `{}` | 仅可使用 `e`、`q` 键，值为 `SkillMechanic` 对象 |

`SkillMechanic` 必须指定 `kind`（`selection`、`staged`、`directional`）和 `interface`（1–60 位单词字符、点或短横线的本地适配器标识）。可选 `timeout_seconds` 为 2–40，默认 15。`max_stages` 为整数 1–5，默认 1。`preferred_slots` 为不重复的 1–4 号位整数数组，默认 `[]`。仅本地已注册且经视觉确认的适配器能够操作该机制。

| v2 扩展 | 默认 | 限制或含义 |
| --- | --- | --- |
| `e_mode`、`q_mode` | `tap` | `tap` 或 `hold`，实际持续时间由相应 `*_hold_seconds` 给出 |
| `heavy_attack` | `null` | 或对象 `{"after_attacks":3,"hold_seconds":0.5}`。普攻次数为整数 1–20，按住时间 0.01–2 秒 |
| `jump_attack`、`quick_swap_after_skills`、`prefer_reaction_entry` | `false` | 分别控制跳击、施放后快切和反应入场偏好，均为布尔 |
| `burst_macro` | `[]` | 最多 16 个原语，逐项仅允许 `e`、`q`、`attack`、`heavy`、`jump_attack`、`dodge`。不支持循环、参数或嵌套指令 |
| `role_variants` | `{}` | 最多六个 `as_<role>` 键，每个值为非空调优字段对象。可覆盖上表的旧调优字段与 v2 扩展，禁止递归覆盖、标识、标签和其他元数据 |

切换变体时以基础调优参数为起点，按键整项覆盖，不补入未指定的默认值。目标定位取自键名，显式 `role` 必须与之相同。所有覆盖值按原字段重新校验。`to_combat_profile(profile, variant=None)` 为旧引擎生成 `CharacterProfile`，仅保留 `character` 和 `RoleTuning` 字段，把 `sustain`、`buffer` 映射为 `support`。v2 专属动作和原始定位保留在源档案，供支持它们的排轴逻辑使用。

## `downloads/synergies.json`

`SynergiesCatalog` 必须提供下列固定顺序的属性环和完整颜色映射。`reactions` 必须恰有八个 `ReactionRule` 对象，每个仅含名称 `name` 和不同属性组成的 `elements` 数组。创生、覆纹、浊燃、黯星、浸染、延滞各出现一次且各含两种属性。盈蓄、失谐各出现一次且各含三种属性。以下组合用于示范 JSON 结构，实际反应配方由文档站维护，消费端按数据读取。

```json
{
  "schema": 2,
  "version": "2026.12.12.1",
  "updated_at": "2026-12-12T08:00:00Z",
  "element_ring": ["光", "灵", "咒", "暗", "魂", "相"],
  "element_color_map": {"光": "白", "灵": "绿", "咒": "红", "暗": "紫", "魂": "蓝", "相": "黄"},
  "reactions": [
    {"name": "创生", "elements": ["光", "灵"]},
    {"name": "覆纹", "elements": ["灵", "咒"]},
    {"name": "浊燃", "elements": ["咒", "暗"]},
    {"name": "黯星", "elements": ["暗", "魂"]},
    {"name": "浸染", "elements": ["魂", "相"]},
    {"name": "延滞", "elements": ["相", "光"]},
    {"name": "盈蓄", "elements": ["光", "咒", "魂"]},
    {"name": "失谐", "elements": ["灵", "暗", "相"]}
  ],
  "team_rules": {
    "demote_extra_main_dps": true,
    "prioritize_sustain": true,
    "prioritize_buffer": true,
    "instant_cycle_weight": 1.5
  }
}
```

`team_rules` 为固定对象，四项都必填。`demote_extra_main_dps` 控制多主 C 时是否将额外主 C 降为副 C，`prioritize_sustain` 与 `prioritize_buffer` 分别控制生存和增益优先，均为布尔。`instant_cycle_weight` 为 0–100 的有限数值，给带 `instant_cycle` 标签的即瞬环合候选项加权，0 表示无额外权重。

## `downloads/codes.json`

`CodesCatalog` 的 `codes` 是全量数组，可为空。每个 `RemoteRedeemCodeItem` 的以下字段均必填。

```json
{
  "schema": 2,
  "version": "2026.12.12.1",
  "updated_at": "2026-12-12T08:00:00Z",
  "codes": [{
    "code": "Example_01", "region": "国服", "event": "示例活动", "rewards": "示例奖励",
    "verified_at": "2026-12-12", "expires_at": null, "status": "unconfirmed",
    "sources": [{"name": "示例公告", "url": "https://example.org/news"}]
  }]
}
```

| 字段 | 类型与限制 |
| --- | --- |
| `code` | 2–64 位 ASCII 字母、数字、`_` 或 `-`，保留原始大小写。同区服按大小写不敏感去重，跨区服允许重复 |
| `region` | `国服` 或 `国际服` |
| `event`、`rewards` | 非空白字符串，分别最多 120、2000 字符 |
| `verified_at` | 复核日期 `YYYY-MM-DD` 或上述 ISO-8601 时间戳，最多 32 字符 |
| `expires_at` | ISO-8601 时间戳或 `null`，`null` 表示截止时间未知 |
| `status` | `checked`、`unconfirmed`、`expired` 之一。消费端还应检查截止时间 |
| `sources` | 1–16 个 `CodeSource`，仅含 `name`（非空白，最多 120 字符）和 `url`（无凭据的 HTTPS 链接，最多 2048 字符） |

目录复核状态与账号兑换结果分开保存。`remote_redeem_codes` 以 `(region, code)` 为键。`account_redeem_code_states` 以 `(account_id, region, code)` 为键，`status` 仅允许 `unredeemed`、`redeemed`、`already_used`、`expired`、`failed`、`ignored`，`source` 仅允许 `auto_game`、`manual_mark`、`sync`。同步时应匹配已有同区同码的大小写变体，避免重复兑换。移除远端条目保留账号历史，删除账号级联删除该账号的兑换记录。

## `downloads/strategies.json` 旧版兼容

继续发布 `schema` 为整数 `1` 的 `{schema, builtin, teams}`，原路径和原有读取入口不变，不添加 v2 头部。`builtin` 必须与客户端内置 `combat-profiles.json` 的 `version` 一致。每个队伍包含唯一 `id`（匹配 `^[a-z0-9-]{1,32}$`）、`name`（1–40 字符）、`intro`（最多 400 字符）和 `changes`。`changes` 按内置角色名索引，仅允许旧调优字段，禁用 `mechanics`、`character` 和所有 v2 扩展。`role` 只支持 `balanced`、`support`、`sub_dps`、`main_dps`。旧版不下发新角色。旧客户端可独立读取该文件，内置版本不匹配时继续使用本地方案。

```json
{
  "schema": 1,
  "builtin": "2026.11.16.1",
  "teams": [{"id": "standard", "name": "内置参考", "intro": "沿用内置参数。", "changes": {}}]
}
```

## `downloads/presets.json` 可选推荐预设

`PresetsCatalog` 在公共字段外包含全量数组 `presets`，按展示顺序排列。站点源码建议放在 `docs/public/downloads/presets.json`，也可通过构建脚本从编辑源导出到相同路径。

```json
{
  "schema": 2,
  "version": "2026.12.12.1",
  "updated_at": "2026-12-12T08:00:00Z",
  "presets": [
    {
      "id": "weekday-quick",
      "name": "工作日极速收菜",
      "audience": "通勤前快速收取奖励",
      "description": "收邮件、一咖舍收益和活跃奖励，不消耗体力。",
      "weekdays": [1, 2, 3, 4, 5],
      "modules": [
        {"kind": "mail"},
        {"kind": "coffee", "params": {"coffee_wait_seconds": 30}},
        {"kind": "activity_rewards"}
      ]
    },
    {
      "id": "weekend-weekly",
      "name": "周末日常与周本",
      "audience": "周末集中刷材料的玩家",
      "description": "优先周本，再收取活跃奖励。执行前请核对体力和队伍。",
      "weekdays": [6, 7],
      "modules": [
        {"kind": "stamina", "params": {"auto_weekly_first": true, "stamina_budget": 240}},
        {"kind": "activity_rewards"}
      ]
    },
    {
      "id": "collect-dividends",
      "name": "即刻落槌 · 只领收益",
      "audience": "暂时不参与竞价的玩家",
      "description": "周三、周六领取展览柜收益。",
      "weekdays": [3, 6],
      "modules": [{"kind": "pearls"}]
    }
  ]
}
```

| 字段 | 必填值与约束 |
| --- | --- |
| `id` | 包内唯一，1–64 位小写 ASCII 字母或数字，可用单个连字符分段，首尾不能是连字符。跨版本沿用相同语义的 ID |
| `name`、`audience`、`description` | 纯文本，去除首尾空白后分别为 1–40、1–120、1–240 个字符。禁止尖括号和控制字符 |
| `weekdays` | 1–7 个互不重复的整数，1 表示周一，7 表示周日 |
| `modules` | 1–20 项有序数组。每项仅有必填 `kind` 和可省略的 `params` 对象。同一种模块最多出现一次，`cloud_check` 若出现只能排首位 |

`kind` 必须来自本地 [ModuleKind](../../src/cloud_nte/planning/plans.py) 注册表。本站当前支持 `cloud_check`、`mail`、`redeem`、`stamina`、`coffee`、`furniture`、`courier`、`pearls`、`auction`、`fountain`、`gifts`、`activity_rewards`、`city_vitality`、`witch`、`heist`、`overworld`、`overworld_v2`、`bagel`、`volleyball`、`anomaly_chess`。客户端按本地开放状态二次检查，已下线的活动无法套用。

| 模块 | 允许的 `params` 字段 |
| --- | --- |
| `coffee` | `coffee_wait_seconds` 为整数 8–180 |
| `stamina` | `auto_weekly_first`、`prefer_game_cultivation`、`prefer_double_claim` 为布尔值，`stamina_budget`、`stamina_reserve` 为整数 0–3000 |
| 其他模块 | 仅允许省略或空对象 `{}` |

不接受字符串数字、用整数代替布尔值、模块实例 ID、账号信息、出价和赠礼参数、定时表达式、嵌套动作、脚本、文件路径或命令。未指定的参数通常沿用账号常用配置。推荐排球由客户端在新建模块时设置 `mode=weekly`、`weekly_matches=null`，保留阵容，远端仍不传排球参数。含清体力模块时可在预览中选用推荐目标、游戏内培养目标或账号常用目标。切换目标保留预设的预算、保留量和双倍领奖选项。用户确认后才可追加手动时段或替换当前账号的整周草稿，保存前不会更改排班。临时清单仅允许填入空草稿，须另行确认运行。

## `downloads/notices.json` 可选公告

`NoticesCatalog` 在公共字段外包含全量数组 `notices`。站点发布路径为 `docs/public/downloads/notices.json`。下面的维护日期只用于契约测试，发布方须填写实际公告。清空公告可以发布空数组并将清单 `count` 设为 0。

```json
{
  "schema": 2,
  "version": "2026.12.12.1",
  "updated_at": "2026-12-12T08:00:00Z",
  "notices": [
    {
      "id": "maintenance-20261213",
      "level": "warning",
      "title": "维护时段提醒",
      "message": "示例维护时段为 12 月 13 日 06:00 至 10:00，请提前调整排班。",
      "starts_at": "2026-12-12T18:00:00+08:00",
      "ends_at": "2026-12-13T10:00:00+08:00",
      "min_app_version": "0.1.5",
      "max_app_version": "0.1.5.9",
      "guide_path": "guide/week.html"
    }
  ]
}
```

| 字段 | 类型与约束 |
| --- | --- |
| `id`、`level` | 必填。ID 规则同预设，包内唯一。级别只接受 `info` 或 `warning` |
| `title`、`message` | 必填，纯文本规则同预设，长度分别为 1–80 和 1–500 |
| `starts_at`、`ends_at` | 必填带时区的时间戳。开始早于结束，生效范围包含开始时刻，不包含结束时刻 |
| `min_app_version`、`max_app_version` | 可省略或 `null`。按脚本版本比较，规则同清单，含上下界。最小值不能超过最大值 |
| `guide_path` | 可省略或 `null`。最多 200 字符，规则同角色手册路径。仅接受字母、数字、下划线、短横线构成的相对路径段，可用 `/` 分隔并以 `.html` 或 `/` 结尾。客户端使用固定 HTTPS 手册根地址，禁止下发完整 URL |

首页优先显示有效的警告，同级按文件顺序展示。用户可以折叠或标为已读，回执留在当前浏览器。内容或时间窗更新后重新提示。无有效公告时首页不占空间。

## 站点迁移和只读接口

- 新客户端支持四个必填键及两个可选键。清单中已声明的预设和公告沿用完整性校验，任何声明文件下载或校验失败都会拒绝该批次。未声明公告时不请求公告文件。
- 旧客户端会拒绝未知清单键。站点可保留四键清单，并在相同目录发布同批次 `presets.json`。清单缺少 `presets` 时，新客户端在主目录提交成功后，向本次成功来源的 `downloads/presets.json` 补取一次。只读查询和连通性检查都不会触发补取。
- 补取文件不能依靠清单核对摘要。客户端限定同源重定向和 64 KiB 上限，校验 `PresetsCatalog`、参数白名单、每套 `PlanInput` 及清单版本，并记录本地 SHA-256 检测缓存损坏。补取失败只记日志，主目录同步仍然成功，保留上次通过校验的预设及其版本和同步时间。没有有效缓存时使用内置方案。
- 发布方每次更新须刷新所有 v2 文件的批次号，按最终字节更新清单，最后发布 `docs/public/downloads/manifest.json`。原有四个文件的路径、语义和 `downloads/updater/` 镜像协议不变。不要在文档站存放安装包。
- 主控台读取 `GET /api/v1/catalog/presets` 或 `GET /api/v1/catalog/notices`。返回同名数组和 `status` 对象，其中 `source` 为 `remote` 或 `builtin`，`version`、`synced_at` 在初次离线时为 `null`。接口只读本地，沿用主控台认证，不向分享视图开放。内置 9 条预设数据按原星期展开共 25 个时段，内置公告为空。
- 为兼容旧客户端，保留官网原始九条片段及四键清单。WebUI 在同一份目录中核对 ID、星期和模块，识别完整的 PC 或 NAS 零氪组合后只展示一套免费方案，畅玩卡组合生成含独立排球的全清方案。两套整周计划均按本地规则使用 240 预算，周一优先周本，周日物流后自动配队用锤跑一咖舍 1-1，最多 10 轮或 30 分钟。保留都市活力独立入口和自定义方案。同步、读取和预览均不修改既有周计划。

离线核对官网与内置预设时，先构建主 WebUI，使用项目固定的浏览器运行 `uv run python scripts/presets_ui_smoke.py <文档仓>/docs/public/downloads`。脚本在临时数据库内模拟四键站点，验证每周排班和临时清单，不运行游戏任务。
