# 主动消息插件设计文档

## 1. 背景与目标

本设计面向一个可公开发布的 MaiBot 插件。插件目标是在**不修改 MaiBot 主程序**的前提下，让 Bot 具备低频、自然、可控的主动发言能力。

主动发言主要覆盖三类场景：

1. **上下文回访**：群友前面提到一个后续会有结果的事情，Bot 在合适时间像朋友一样顺口追问。
   - 例：群友说“点了很辣的豪华套餐”，稍后 Bot 问“你刚才那个豪华套餐咋样，辣不辣”。
2. **群友关注线索**：群友 @Bot 表达“之后帮我关注某类内容”，Maisaka Planner 调用插件 Tool 记录兴趣，后续心跳纳入素材。
   - 例：“@Bot 最近帮我留意一下 AI 绘图的新模型”。
3. **联网信息主动分享**：插件从 SmartSearch、Firecrawl、RSS/URL 等 Provider 获取素材，经 LLM 判断和改写后主动发言。

插件应提供类似“主动消息”类插件的能力：定时主动发言、上下文感知、免打扰、未回复计数、分段回复、多会话隔离；同时避免变成“监控每件事”的系统。

## 2. 设计原则

- **纯插件实现**：不改主程序、不新增主程序 capability、不依赖主程序内部私有链路。
- **低频高门槛**：主动消息应像“偶然想起”，不是频繁播报或监控。
- **多 Provider，但接口要窄**：Provider 只负责返回候选素材，不负责决定是否发言、不负责口吻改写。
- **自然语言线索优先**：兴趣和回访都以自然语言线索存储，避免硬编码成死板订阅表。
- **公开发布友好**：不写死“莲莲”、QQ、具体人格或特定部署环境；所有外部服务都可配置、可禁用。
- **默认保守**：公开插件安装后默认不刷屏；高级主动性由用户显式调高。

## 3. 非目标

第一版不做以下事情：

- 不接管 Maisaka 原生 Timing Gate / Planner 主循环。
- 不要求主程序为插件新增触发主动发言的 capability。
- 不自动安装 SmartSearch、Node.js 或外部依赖。
- 不做复杂的长期画像学习或跨群兴趣共享。
- 不默认开启深度爬取或 Deep Research。
- 不把所有群消息都当作需要跟踪的任务。

## 4. 总体架构

```diagram
╭────────────────────╮
│ Event / Tool / Loop │
│ 消息事件、Planner Tool│
│ 后台 Heartbeat       │
╰─────────┬──────────╯
          ▼
╭────────────────────╮
│ State Store         │
│ 每会话状态、兴趣线索 │
│ Follow-up seeds     │
╰─────────┬──────────╯
          ▼
╭────────────────────╮
│ Candidate Providers │
│ followup / interest │
│ smartsearch/firecrawl/rss│
╰─────────┬──────────╯
          ▼
╭────────────────────╮
│ Decision & Composer │
│ 是否适合发、怎么说   │
╰─────────┬──────────╯
          ▼
╭────────────────────╮
│ Sender              │
│ 分段发送、同步历史   │
╰────────────────────╯
```

核心链路分为两条：

1. **线索进入链路**
   - `EventHandler(ON_MESSAGE)` 收集消息片段，低频调用 LLM 提炼回访线索。
   - `Tool` 接收 Planner 识别出的群友关注方向，记录为兴趣线索。
2. **心跳发言链路**
   - 后台 heartbeat 按会话检查冷却、免打扰、未回复计数。
   - 从 Follow-up、Interest、Research Provider 中拿候选素材。
   - LLM 判断是否值得说，并改写成自然群聊消息。
   - 使用 `ctx.send.text(..., sync_to_maisaka_history=True)` 发送。

## 5. 插件组件

### 5.1 Background Heartbeat

插件在 `on_load` 中启动后台任务，在 `on_unload` 中取消任务。Heartbeat 只做调度与消费，不直接监听消息。

职责：

- 定期扫描启用的会话。
- 检查免打扰、冷却、每日上限。
- 选择本轮使用的候选来源。
- 调用发言决策与发送逻辑。
- 清理过期线索和已使用线索。

### 5.2 Planner Tool：记录关注线索

插件提供 Tool 给 Maisaka Planner。Planner 在理解到“群友希望 Bot 之后关注某类内容”时调用。

建议 Tool 名称：`remember_proactive_interest`

Tool 描述：

> 当用户希望 Bot 之后主动关注、留意、提醒、分享某类内容时调用。该工具只记录兴趣线索，不会立即联网搜索或发送消息。

参数保持柔性：

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `interest` | string | 是 | 自然语言关注线索，例如“群友希望之后关注 AI 绘图新模型和有趣作品” |
| `user_words` | string | 否 | 群友原话 |
| `context` | string | 否 | Planner 对上下文的理解 |
| `source_hint` | string | 否 | 来源提示，例如“搜网页”“看官网”“GitHub” |
| `expires_hint` | string | 否 | 时间提示，例如“下次”“最近几天”“长期” |
| `importance` | string | 否 | 自然语言重要程度说明 |

Tool 返回值应便于 Planner 自然回复，例如：

```json
{
  "success": true,
  "message": "已记住这个关注方向，后续心跳会在合适时机参考。"
}
```

### 5.3 Command：轻量管理入口

公开插件需要提供少量管理命令，但新增关注主要依赖 Planner Tool，而不是命令。

建议命令：

- `/proactive status`：查看当前会话主动消息状态。
- `/proactive list`：列出当前会话的兴趣线索与可回访线索摘要。
- `/proactive clear`：清空当前会话线索。
- `/proactive remove <关键词>`：删除匹配线索，可在第二阶段实现。

### 5.4 EventHandler：消息观察与回访线索提炼

`ON_MESSAGE` 只负责把消息写入每会话缓冲区，并在满足条件时触发 LLM 提炼。

默认策略应保守：

- 只在插件启用的目标会话内工作。
- 不每条消息都调用 LLM。
- 按会话批量提炼，例如每 10 分钟最多提炼一次。
- 每次最多新增 1 条高质量 follow-up seed。
- 大多数消息批次应允许返回空列表。

## 6. Follow-up 系统设计

### 6.1 目标体验

Follow-up 不是监控系统，而是低频、高门槛的社交回访。

它应该表现为：

- 偶尔记得群友前面提过的事情。
- 在合适时间自然追问一句。
- 不翻旧账、不持续盯人、不追问隐私。

### 6.2 LLM 提炼策略

第一版使用 LLM 提炼回访线索，但提炼频率要低。

触发条件示例：

- 当前会话消息缓冲达到配置条数。
- 距离上次提炼超过配置间隔。
- 当前会话处于启用状态且未超过每日提炼预算。

LLM 提炼 Prompt 要求：

- 大多数普通聊天输出空列表。
- 只记录后续自然会有结果、朋友追问不突兀的事情。
- 不记录高隐私、高敏感、强负担内容。
- 每批最多输出 `max_new_seeds_per_extract` 条。
- 给出重要性评分、最早回访时间、过期时间、建议追问句。

示例输出：

```json
[
  {
    "summary": "群友点了很辣的豪华套餐拉面，之后可以问问好不好吃、辣不辣。",
    "target_user_id": "",
    "target_user_name": "某群友",
    "earliest_followup_after_minutes": 20,
    "expires_after_minutes": 180,
    "suggested_followup": "你刚才那个豪华套餐咋样，辣不辣",
    "importance_score": 0.78,
    "sensitivity": "normal",
    "reason": "这是轻松自然的餐后回访点。"
  }
]
```

### 6.3 Follow-up Seed 消费策略

Heartbeat 到来时，seed 到时间也不一定发。还要检查：

- 当前会话冷却是否结束。
- 当前是否处于免打扰时间。
- 当前群是否正在热聊。
- Bot 最近是否已经发言过多。
- 同一用户是否近期被追问过。
- seed 是否已被后续聊天自然解决。
- seed 重要性是否达到阈值。
- 本轮随机触发概率是否命中。

默认值建议：

```toml
[followup]
enabled = true
extract_interval_minutes = 10
extract_batch_size = 12
max_new_seeds_per_extract = 1
min_importance_score = 0.75
per_stream_daily_limit = 1
per_user_cooldown_hours = 12
seed_ttl_hours = 6
trigger_probability = 0.35
```

### 6.4 语气约束

不应输出：

> 我记得你 20:02 说过你点了豪华套餐，现在吃完了吗？

应输出：

> 刚想起来，你那个豪华套餐咋样，辣不辣

核心是像朋友顺口一问，而不是日志回放。

## 7. Research Provider 设计

### 7.1 统一候选格式

Provider 只负责获取候选素材，返回统一结构：

```json
{
  "provider": "smart_search",
  "title": "候选标题",
  "url": "https://example.com",
  "summary": "短摘要",
  "content": "可选正文或综合内容",
  "published_at": "可选时间",
  "score": 0.8,
  "raw": {}
}
```

### 7.2 Provider 列表

第一版建议支持以下 Provider：

1. **conversation_followup**
   - 来源：插件内部 follow-up seed。
   - 不依赖外部 API。
   - 默认启用，但低频高阈值。
2. **interest_research**
   - 来源：Planner Tool 记录的关注线索。
   - 会转交给 SmartSearch、Firecrawl 或 RSS/URL Provider 获取素材。
3. **smart_search**
   - 通过 `smart-search` CLI 调用。
   - 适合开放式联网研究、中文实时内容、技术/文档类查询。
   - 插件只通过 subprocess 调用，不把 SmartSearch 作为 Python 依赖导入。
4. **firecrawl**
   - 适合固定 URL、网页正文、榜单、公告页抓取。
   - 作为直接 Provider 或 fallback。
5. **rss_url**
   - 适合公开 RSS、固定 URL、GitHub releases、博客订阅。
   - 最轻量，公开发布友好。

### 7.3 SmartSearch Provider

SmartSearch 是 CLI 工具，插件通过 subprocess 调用：

```bash
smart-search search "query" --validation balanced --extra-sources 2 --format json
```

设计边界：

- 插件启动时可执行 `smart-search doctor --format json` 做健康检查。
- 插件不自动安装 SmartSearch，只在 README 中说明安装方式。
- `deep` / `dr` 第一版不默认使用，避免心跳链路过重。
- 每会话并发调用要受 semaphore 限制。

### 7.4 Firecrawl Provider

Firecrawl 用于固定 URL 抓取或 SmartSearch 不可用时的直接联网来源。

第一版建议只实现：

- `scrape`：抓固定 URL。
- `search`：可选，若用户配置 API Key。

`crawl` 默认关闭，作为高级配置，避免公开插件误用造成高成本。

### 7.5 RSS/URL Provider

RSS/URL Provider 用于低成本稳定信息源。

能力：

- 拉取 RSS entries。
- 根据关键词或会话兴趣过滤。
- 对标题、链接去重。
- 返回候选素材给 LLM 决策。

## 8. Heartbeat 决策流程

每次 heartbeat 对每个启用会话执行：

1. 检查全局开关和会话开关。
2. 检查免打扰时间。
3. 检查每会话冷却和每日上限。
4. 检查未回复计数与最近 Bot 发言情况。
5. 从 Provider 收集少量候选：
   - 优先 follow-up seed。
   - 再看显式 interest。
   - 最后看配置固定来源。
6. 获取近期少量聊天上下文，用于判断气氛，不作为唯一线索来源。
7. 调用 LLM 决策：
   - 本轮要不要主动说。
   - 用哪条候选。
   - 输出几段。
   - 发完后如何更新线索状态。
8. 分段发送并更新状态。

```diagram
╭────────────╮
│ Heartbeat  │
╰─────┬──────╯
      ▼
╭────────────╮
│ 冷却/免打扰 │
╰─────┬──────╯
      ▼
╭────────────╮
│ 收集候选    │
╰─────┬──────╯
      ▼
╭────────────╮
│ LLM 决策    │
╰─────┬──────╯
      ▼
╭────────────╮
│ 分段发送    │
╰────────────╯
```

## 9. 状态存储

公开插件第一版建议使用插件目录下的数据文件，避免引入额外服务。

可选实现：

- `data/state.json`：简单、可读、方便调试。
- 后续可迁移到 SQLite。

状态内容：

```json
{
  "streams": {
    "stream_id": {
      "last_sent_at": "2026-05-17T20:00:00",
      "daily_sent_count": 1,
      "last_extract_at": "2026-05-17T19:50:00",
      "unreplied_count": 8,
      "interests": [],
      "followup_seeds": [],
      "sent_hashes": []
    }
  }
}
```

多会话隔离要求：

- 每个 `stream_id` 独立冷却、独立上限、独立兴趣池。
- 不把 A 群兴趣带到 B 群。
- 不自行计算 session_id，只使用插件上下文和 chat capability 提供的真实聊天流 ID。

## 10. 配置草案

```toml
[plugin]
enabled = true
config_version = "0.1.0"

[heartbeat]
interval_minutes = 10
per_stream_cooldown_minutes = 120
daily_limit_per_stream = 2
min_unreplied_count = 3
send_probability = 0.35
quiet_hours = ["00:00-08:00"]

[targets]
mode = "all" # all / whitelist / blacklist
stream_ids = []

[providers]
enabled = ["conversation_followup", "smart_search", "firecrawl", "rss_url"]
fallback_enabled = true
max_candidates_total = 5

[followup]
enabled = true
extract_interval_minutes = 10
extract_batch_size = 12
max_new_seeds_per_extract = 1
min_importance_score = 0.75
per_stream_daily_limit = 1
per_user_cooldown_hours = 12
seed_ttl_hours = 6
trigger_probability = 0.35

[smart_search]
enabled = false
command = "smart-search"
validation = "balanced"
extra_sources = 2
timeout_seconds = 90
run_doctor_on_load = true

[firecrawl]
enabled = false
api_key = ""
base_url = "https://api.firecrawl.dev/v2"
timeout_seconds = 30
enable_crawl = false

[[rss_sources]]
name = "example"
enabled = false
url = "https://example.com/feed.xml"
keywords = []

[composer]
max_segments = 2
segment_delay_seconds = 2
max_chars_per_message = 180
style = "像群友顺口一提，不要播报腔"
```

默认配置应尽量保守。公开发布时，`smart_search` 和 `firecrawl` 可默认关闭，由用户按 README 配置后启用。

## 11. LLM 决策与改写

LLM 决策输入：

- 当前会话近期上下文摘要。
- 本轮候选素材列表。
- 会话状态：冷却、未回复数、今日次数。
- 插件风格配置。

LLM 输出结构：

```json
{
  "should_send": true,
  "reason": "当前群里较安静，这条回访自然且不敏感。",
  "candidate_id": "seed-xxx",
  "messages": ["刚想起来，你那个豪华套餐咋样，辣不辣"],
  "post_action": "mark_used"
}
```

约束：

- 可以选择不发。
- 不要长篇总结。
- 不要像新闻播报。
- 不要暴露“插件记录了你”。
- 不要连续追问同一个人。
- 敏感内容宁可不说。

## 12. 发送策略

发送使用 SDK：

```python
await self.ctx.send.text(
    text,
    stream_id,
    sync_to_maisaka_history=True,
    maisaka_source_kind="proactive_message",
)
```

策略：

- 支持 1～2 段分段发送。
- 段间延迟模拟自然聊天，但默认很短。
- 发送成功后更新：`last_sent_at`、每日计数、已发送 hash、线索状态。
- 发送失败不重复轰炸，进入短冷却。

## 13. 安全、隐私与免打扰

公开插件必须默认尊重隐私和打扰边界。

规则：

- 高敏内容默认不进入 follow-up seed。
- 医疗、家庭矛盾、财务、身份隐私等内容默认跳过。
- 不跨会话共享线索。
- 管理命令可清空当前会话记录。
- README 明确说明插件会在启用会话中读取消息以提炼主动发言线索。
- 所有联网 Provider 都可关闭。

## 14. 错误处理

- SmartSearch 未安装：记录 warning，并在 `/proactive status` 中提示。
- SmartSearch 返回配置错误：提示用户运行 `smart-search setup`。
- Firecrawl 未配置 API Key：跳过 Provider。
- RSS 拉取失败：记录错误，不影响其他 Provider。
- LLM 决策失败：本轮不发，不使用兜底硬发。
- 状态文件损坏：备份损坏文件并新建空状态，避免插件崩溃。

## 15. 插件 Manifest 能力需求

预计需要的能力：

- `send.text`：主动发送消息。
- `llm.generate`：提炼线索、发言决策、口吻改写。
- `message.get_recent`：heartbeat 时读取少量近期上下文，用于判断气氛。
- `message.build_readable`：可选，将消息转成可读文本。
- `chat.get_all_streams` / `chat.get_group_streams` / `chat.get_private_streams`：可选，用于目标会话扫描。
- `config.get_plugin`：可选，读取插件配置。

## 16. 发布形态

建议公开插件目录结构：

```text
proactive_message_plugin/
  plugin.py
  config.toml
  README.md
  _manifest.json
  .gitignore
```

README 需要说明：

- 插件功能和默认低频策略。
- 如何启用目标会话。
- SmartSearch 安装和配置方式。
- Firecrawl API Key 配置方式。
- RSS 示例配置。
- 隐私说明和清空命令。

根据项目规则，插件自己的忽略文件放在插件目录 `.gitignore`，不修改根目录 `.gitignore`。

## 17. 分阶段实现建议

### v0.1：可用 MVP

- 插件配置模型。
- JSON 状态存储。
- Heartbeat 后台任务。
- Planner Tool 记录兴趣线索。
- LLM follow-up seed 提炼。
- Follow-up Provider。
- SmartSearch Provider。
- LLM 决策与单段发送。
- `/proactive status/list/clear`。

### v0.2：多 Provider 完整化

- Firecrawl Provider。
- RSS/URL Provider。
- Provider fallback 与 health status。
- 分段发送。
- 更完整的 remove 命令。

### v0.3：体验优化

- 更细的未回复计数。
- seed relevance 检查。
- 更好的去重和过期策略。
- README 和公开发布准备。

### v0.4：高级能力

- 可选 SmartSearch deep research。
- Provider 权重调优。
- 会话级风格配置。
- 更丰富的管理命令或 WebUI 配置适配。

## 18. 验证计划

设计阶段不运行代码验证。实现阶段建议至少覆盖：

- Tool 调用后兴趣线索被写入当前会话。
- ON_MESSAGE 批量消息能提炼 follow-up seed，低质量消息返回空。
- heartbeat 在冷却/免打扰/每日上限下不会发言。
- heartbeat 能消费 follow-up seed 并标记已使用。
- SmartSearch 未安装时插件不崩溃，status 能提示。
- Provider 失败时 fallback 或跳过。
- 多会话状态互不污染。

## 19. 当前决策摘要

- 做公开发布插件，不做 seren 专用定制。
- 完全纯插件，不改主程序。
- 多 Provider 是必要能力，但 Provider 接口保持很窄。
- 第一版支持上下文回访、Planner 关注线索、SmartSearch；Firecrawl/RSS 可作为 v0.2 完整化。
- Follow-up 使用 LLM 提炼，但低频、高门槛、默认每天每会话最多少量触发。
- 主动发言要像群友自然接话，不像订阅器、新闻播报或监控日志。
