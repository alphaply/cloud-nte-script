# 远端目录 v2 数据契约

`cloud-nte-docs` 维护角色、配队和兑换码，向站点根目录下的 `downloads/` 导出全量快照。`cloud-nte-script` 按本契约拉取、校验并在本地使用。普通新角色可复用已支持的动作，新增兑换码只需发布数据。新增执行能力须先在主程序实现并验收。校验实现见 [catalog_schema.py](../../src/cloud_nte/core/catalog_schema.py)，正反例见 [test_catalog_schema.py](../../tests/test_catalog_schema.py)。

## 文件与发布顺序

| 清单键 | 站点相对路径 | `schema` | 单文件上限 | `count` 的含义 |
| --- | --- | --- | --- | --- |
| 清单自身不列入 `files` | `downloads/manifest.json` | 2 | 32 KiB | 无 |
| `profiles_v2` | `downloads/profiles-v2.json` | 2 | 512 KiB | `profiles.length`，1–100 |
| `synergies` | `downloads/synergies.json` | 2 | 64 KiB | `reactions.length`，固定 8 |
| `codes` | `downloads/codes.json` | 2 | 128 KiB | `codes.length`，0–512 |
| `strategies_legacy` | `downloads/strategies.json` | 1 | 32 KiB | `teams.length`，1–24 |

路径一律相对文档站根目录。例如部署在 `/cloud-nte-docs/` 时，将 `downloads/codes.json` 拼到该前缀下。禁止附加域名、前导 `/`、`..`、查询参数或片段。清单中四个键和路径一一对应，不允许增删或交换。

1. 发布端先生成四份内容文件，对最终 UTF-8 文件逐一计算长度和摘要，最后发布清单。1 KiB 等于 1024 字节。长度包括空格、换行和最后一个换行符，按 HTTP 内容解压后的原始字节计算。
2. 拉取端从配置的文档站读取清单和固定文件，不发送账号、昵称、游戏数据或登录凭据。流式读取时就要执行各文件上限，不能只信任 `Content-Length`。禁止跨站重定向。来源链接仅供用户查阅。
3. 先用 `RemoteManifest.model_validate_json(raw)` 校验清单，再检查 `min_app_version`。每份内容先用 `entry.verify_bytes(raw)` 核对长度和摘要，v2 文件再用相应模型的 `model_validate_json(raw)` 校验。解析后的 `dict` 不保留原始字节长度。逐项比对实际 `count` 和 v2 文件的 `version`、`updated_at`，防止混用不同批次。旧版文件按下文单独解析。
4. 校验通过后才替换本地快照。读取失败、版本过低、完整性或格式错误时保留最后可用数据。SHA-256 用于核对文件与清单的一致性，站点信任由配置的来源和 HTTPS 保证。

所有文件均为纯 JSON 数据。字段名区分大小写，拒绝未知字段、错误类型、非有限数值、脚本、表达式、自由键鼠指令、动态导入和远端指定的执行入口。禁止执行文本、拼接为 HTML 或交给脚本解释器。动作只允许映射到本地已注册的实现。破坏兼容性的变更需升级 `schema`，不得复用 v2 字段改变语义。

## 公共字段与 `downloads/manifest.json`

四份 v2 JSON 顶层均为对象，必须包含整数 `schema` 值 `2`、`version` 和 `updated_at`。同一批次的 `version` 是一致的 1–80 字符无空白字符串，用于比较快照是否相同。`updated_at` 表示相应文件的更新时间。文中时间戳采用带时区的 ISO-8601，如 `2026-12-12T08:00:00Z` 或 `2026-12-12T16:00:00+08:00`，秒后可带 1–6 位小数。日期必须真实有效。

清单另含 `min_app_version` 和 `files` 两个必填字段。`min_app_version` 是应用最低版本，使用三段或四段十进制数字，如 `0.1.4.50`，按数字分段比较，缺少的末段视为 0。`files` 是上表指定的四项对象，每项都包含以下五个字段。

| 字段 | 类型与限制 |
| --- | --- |
| `path` | 表中该键对应的固定路径 |
| `sha256` | 最终文件的 SHA-256，64 位小写十六进制字符串 |
| `bytes` | 正整数，不能超过该文件的上限 |
| `count` | 整数，计数对象和范围见上表 |
| `updated_at` | ISO-8601 时间戳，须与相应 v2 内容的时间一致。旧版文件在此记录导出时间 |

下列清单与本文后续四个 JSON 示例配套。摘要和长度按代码块内的 UTF-8 字节计算，换行使用 LF，保留最后一个 LF。导出时须按实际文件重新生成。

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
