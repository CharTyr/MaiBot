# Seren 分支改动备忘录

本分支基于上游 `origin/dev` 维护，保存 **seren 真正需要长期保留的本地定制**。通过定期 `git merge origin/dev` 同步。

**核心原则**：seren 应该是一个小而明确的本地定制分支，而不是长期背离上游的大杂烩。

## 跟上游走的区域（不保留本地差异）

- `dashboard/`、`src/config/*`、`src/webui/*`、`src/emoji_system/emoji_manager.py`、`uv.lock`
- `src/maisaka/runtime.py` 的 @/提及强制 Timing Gate continue（上游逻辑，非 seren 定制）
- `prompts/zh-CN/maisaka_timing_gate.prompt`（跟上游）
- `@/提及必回` 逻辑（已退役，跟随上游）

如果未来想改这些区域，先问：这是 seren 必须长期保留的行为差异吗？还是更适合直接上游靠拢？

## 同步上游方法

```bash
git fetch origin dev
git merge origin/dev --no-edit
# 冲突解决后
git add <冲突文件>
git commit --no-edit
# WebUI dist：官方 wheel 自带 dist 且与主程序版本匹配，优先重装而不是本地 build
uv pip install --reinstall --no-deps --python .venv/bin/python maibot-dashboard==<pyproject 要求版本>

# ⚠️ 本地 build 仅当官方 wheel 缺失或需要本地定制时使用；且必须确认 build 成功
# （dist/index.html 为新 mtime）之后才能 rsync 覆盖。build 失败时 rsync 会用旧产物
# 覆盖 venv 官方 dist → WebUI 版本告警（2026-09-14 踩坑：1.7.3 vs 1.7.4）
# cd dashboard && npm ci && npm run build
# rsync -a --delete dist/ ../.venv/lib/python3.13/site-packages/maibot_dashboard/dist/
```

合并完成后用户自行重启 MaiBot（screen `mai`）。

## 冲突高发文件

- `prompts/{zh-CN,en-US,ja-JP}/maisaka_chat*.prompt`
- `src/chat/replyer/maisaka_generator_base.py`
- `src/maisaka/builtin_tool/reply.py`
- `src/maisaka/context/planner_messages.py`
- `src/maisaka/reasoning_engine.py`
- `src/agent/`、`src/maisaka/chat_loop_service.py`（§39 ACP 委派、回传与 MCP）
- `src/maisaka/memory/heuristic_injector.py`
- `src/chat/utils/statistic.py`
- `src/services/statistics_service.py`

## 冲突处理总原则

- **Prompt**：格式约束/工具说明 take upstream；聊天人格/群友化风格/身份锚定保 seren
- **reasoning_engine.py**：先跟上游结构，再把必须保留的常量嵌回去（§21 工具意图检测优先级低于上游结构性改动）
- **statistics**：§6 column-based select 和字典返回仍保留（seren statistic.py 依赖字典格式）；`fetch_model_usage_duration_aggregates` 已退役（上游有等价实现）
- **uv.lock**：take upstream
- **其他文件**：默认采用上游版本，除非涉及下列核心定制

---

## 当前保留的本地定制

### §1 Prompt 群友化改写

**文件**：`prompts/{zh-CN,en-US,ja-JP}/maisaka_chat.prompt`、`maisaka_chat_focus.prompt`、`prompts/zh-CN/maisaka_replyer.prompt`

**内容**：把"用户"重写成"群友"语境，模型自我定位为"参与群聊的人"而非旁观服务者，分析规则改为"像真实群友一样有选择地主动参与"。

**冲突原则**：格式跟上游，群友化风格保 seren，人工合并两套意图。

> **注意**：上游 prompt 模板用 `{behavior_style}` 代表人设风格，`build_prompt_template_context` 从未传 `{identity}`。不要在自定义 prompt 里加 `{identity}` 占位符——会导致 `KeyError` 和人设缺失。§29 记录的"补回 `{identity}`"做法已过时。

### §2 Replyer 人格兜底

**文件**：`src/chat/replyer/maisaka_generator_base.py`、`pytests/test_maisaka_monitor_protocol.py`

**内容**：人格提示构建失败时 fallback 到 `你是东雪莲。`（而非上游默认"你的名字是麦麦。是人类。"）。配套测试锁定此行为。

**冲突原则**：优先保留 fallback 结果；上游重构 replyer 基类时把兜底语义迁过去。

### §6 统计内存优化

**文件**：`src/services/statistics_service.py`、`src/chat/utils/statistic.py`

**内容**：`fetch_model_usage_since` 保留 column-based select（不加载完整 ORM）；`fetch_messages_since`/`fetch_tool_records_since` 保留字典返回（seren statistic.py 依赖字典格式）。`fetch_model_usage_duration_aggregates` 已退役（上游 `fetch_model_duration_aggregates_since` 等价）。

**效果**：峰值内存从 ~4.3GB 降至 ~222MB。

**冲突原则**：上游若把 `fetch_model_usage_since` 也改为聚合表/column-based select，seren 本地改动可全部退役。

### §7-§8 OpenAI Client 兼容性修复

**文件**：`src/llm_models/model_client/openai_client.py`

**内容**：
- §7：消息角色序列规范化——`_normalize_message_role_sequence` 三条规则：
  - Rule 1: `tool → user` 插入 assistant 过渡（修复 Mistral 400）
  - Rule 2: `assistant(tool_calls) → 非 tool` 剥掉悬空 tool_calls（修复 Gemini "model turn" 400）
  - Rule 3: 序列末尾是普通 assistant（无 tool_calls）→ pop 掉（修复 Gemini "Requests ending with a model turn" 400）
- §8：tool_call 缺 `type` 字段时视为 `function`（修复 Mistral `RespParseException`）

**验证**：2026-07-29 实测，Rule 2+3 完全消除 Gemini "model turn" 400。残留 400 为 newapi 转 Gemini 格式丢 tool name（`function_response.name: Name cannot be empty`）和 Google 安全审查（`PROHIBITED_CONTENT`），非 Maibot 侧可修。

**冲突原则**：通用兼容性修复，建议向上游提交。上游采纳后退役。

### §11 Planner Reasoning 传递开关 & 事实性信息提取

**文件**：`src/config/official_configs.py`（`enable_planner_reasoning_to_replyer`，默认 False）、`src/maisaka/builtin_tool/reply.py`、`src/chat/replyer/maisaka_generator_base.py`（`reference_info` 参数）、`src/maisaka/memory/heuristic_injector.py`（`merge_reference_for_replyer`）

**内容**：开关关闭时 `reply_reason` 清空不传 planner 推理给 replyer，改为从历史中自动提取事实性工具结果（`_FACTUAL_TOOL_NAMES` 白名单 + `_extract_factual_tool_results()`）+ 启发式记忆参考。seren 本地追加 `x_search` 到白名单（§28）。隔离模式还必须剥离 Planner 写入的 `reply_reference`、`reply_style`、`expression_intent`；只保留宿主生成的事实参考和扩展 action flags（如 `voice_reply`）。表达检索的独立回退见 §30。

**冲突原则**：功能增强，上游不采纳则保留。配置项、`reply.py` 与表达选择器改动必须一起维护。

### §12 Replyer 后处理修复

**文件**：`src/maisaka/builtin_tool/context.py`、`src/chat/utils/utils.py`

**内容**：at 标记正则兼容 `at[msg_id:xxx]` 格式；媒体占位符过滤（`[Image]`/`[图片]`/`[语音]`/`[视频]`）。

### §13 自制插件清单

| 插件 | 说明 |
|------|------|
| `plugins/hltv_plugin/` | CS2 HLTV 电竞信息 |
| `plugins/simple-wiki/` | Wiki 查询 |
| `plugins/file_crud_plugin/` | 文件 CRUD |
| `plugins/MaiAgent/` | Agent Skills (ReAct) |
| `plugins/tts_voice_plugin/` | 统一 TTS |
| `plugins/hello_world_plugin/` | SDK 示例 |
| `plugins/CharTyr_Mai-History-Search/` | 跨会话原始聊天检索 (§24/§26) |
| `plugins/CharTyr_VisionTool/` | Planner 二次识图 (§27) |
| `plugins/CharTyr_X_Search/` | X 搜索/事件速览/说法核查 (§28) |

第三方插件（独立 .git）：LLM2pic、Mai-Soul-Engine、Better-Expression、Mai-Skill-Loader、Napcat-Adapter、google_search_plugin、Maizone、self_identity_plugin。

### §15 保留定制完整清单

**Prompt/人格**：§1 列出的 prompt 文件 + `generator_base.py` fallback（§2）

**功能增强**：`official_configs.py`（§11）、`reply.py`（§11+§16+§28+§30）、`maisaka_expression_selector.py`（§30）、`heuristic_injector.py`（§11）、`planner_messages.py`（`(@了你)`/`(提及了你)` 前缀）、`heartflow_message_processor.py`（`is_mentioned_bot_in_message` 赋值）、`history.py`（§19）

**A_Memorix 适配**：`embedding/api_adapter.py`（`disable_dimension_control` 跳过维度注入）

**兼容性修复**：`openai_client.py`（§7/§8）、`gemini_client.py`（§20）、`utils.py`（§12）

**性能优化**：`statistics_service.py`（§6 column-based select）、`statistic.py`（§6 SQL 聚合）

**Plugin Runtime**：`capabilities/core.py`+`registry.py`（§27 `llm.generate_for_image`）、`component_query.py`（§24 工具身份保护）、`reasoning_engine.py`（§21+§24）

**数据库**：`database.py`（§25 `busy_timeout=30000`）

**ACP 委派**：`src/agent/`、`src/maisaka/chat_loop_service.py`（§39 全量未覆盖任务兜底委派、无 resume 兼容、hybrid 工具优先+宿主兜底回传、按会话隔离拆批、单轮超时容错、MCP 白名单统一收口与双向图文传话）。

**测试**：`test_maisaka_monitor_protocol.py`、`test_maisaka_tool_call_reconcile.py`、`test_component_query_tool_context.py`、`test_database_pragmas.py`、`pytests/maisaka/test_reply_tool_fact_only_isolation.py`（§30）、`pytests/test_agent_host_reply.py`、`pytests/test_agent_mcp_listener.py` 与 `pytests/test_agent_p0_p3_enhancements.py`（§39）。

### §16 Replyer Thought 标签清洗

**文件**：`src/maisaka/builtin_tool/reply.py`、`config/model_config.toml`

**内容**：正则剥除 `<thought>` 标签（Gemini 2.5 Pro thinking 泄漏到 replyer 导致正反馈循环）；char-gemini-2.5-pro 配 `include_thoughts=false`。

### §17 systemd 服务依赖图

```
xvfb.service → qq.service → snowluma.service (Requires)
```

- 删 `qq.service` 会导致 snowluma 崩溃循环（`Requires=qq.service`）
- 删之前先 `systemctl mask qq`
- QQ 二进制：`/opt/QQ/qq`（不要用旧 Napcat 路径）
- `start-qq.sh` 路径写死，删 QQ 安装目录前必须同步更新
- 重装 LinuxQQ：`https://dldir1.qq.com/qqfile/qq/QQNT/7516007c/linuxqq_3.2.25-45758_amd64.deb`
- SnowLuma 升级：停服务 → 备份 config/data/start-qq.sh/logs → 下载新 release tar.gz → 覆盖 *.mjs/*.js/native/node/package.json → 清旧 hash 文件 → 启动 qq 再 snowluma

**2026-09-30 升级记录**：SnowLuma 1.14.15→1.14.20（完整版 linux-x64，只换程序文件，config/data/logs/start-qq.sh 不动）；SnowLuma 适配器插件 0.8.5→1.1.0（`git merge --ff-only origin/main`，先还原本地改过的 `_manifest.json`）。备份 `/root/backups/snowluma-update-20260930-202502/`（整个 SnowLuma 目录 + 旧适配器目录 + 迁移后原样配置）。

**⚠️ 适配器 1.x 配置自动迁移的坑（实测）**：从旧版 `config_version=1.0.5` 迁到 `2.5.0` 时丢了三项——`[luma_client].token` → `[client].token` 变空（表现：日志 401、MaiBot 收不到 QQ 消息）；`[chat].ban_qq_bot=true` → `[filters].ban_qq_bot=false`；`[filters].ignore_self_message=true` → `[debug].ignore_self_message=false`。已从旧配置补回。以后再升适配器，升级后必须对照旧配置检查这三项。新增的戳一戳/撤回/禁言/表态/转发工具默认全关（注册即 `enabled=False`）；日志「组件名不唯一: mute / recall_message」是与 `Mai-with-u_qq-adapter` 同名工具冲突导致的重复关闭失败，无实际影响。

### §18 Reasoning Engine 本地差异

**文件**：`src/maisaka/reasoning_engine.py`

**内容**：本地常量（`TIMING_GATE_CONTEXT_DROP_HEAD_RATIO`、`TIMING_GATE_MAX_ATTEMPTS`、`TIMING_GATE_TOOL_NAMES`、`PLANNER_NO_TOOL_FINISH_THRESHOLD` 等）+ `_get_runtime_manager` 便捷访问器 + monitor 事件导入调整。

> 后续 sync 先 `git diff origin/dev -- src/maisaka/reasoning_engine.py` 再决定保留范围。

**冲突原则**：上游结构性改动优先，seren 常量嵌回。

### §19 Tool Call 链路完整性修正

**文件**：`src/maisaka/context/history.py`（`reconcile_incomplete_tool_call_chains`）、`pytests/test_maisaka_tool_call_reconcile.py`

**内容**：扫描 chat history，移除 assistant 中缺 tool 结果的 tool_calls，避免 LLM API 400。

**冲突原则**：通用修复，建议向上游提交。

### §20 Gemini Client 连续 tool 结果聚合

**文件**：`src/llm_models/model_client/gemini_client.py`

**内容**：连续多条 tool 结果合并为单个 `Content(role="tool")`，在 system/user/assistant 边界 flush。修复 Gemini 400 "function response must be a single Part"。

**冲突原则**：通用修复，与 §7/§8 配套维护。

### §21 Planner 工具意图检测与重试

**文件**：`src/maisaka/reasoning_engine.py`

**内容**：Planner 在 content 中表达了调用工具意图但 `tool_calls` 为空时，检测命中 → 注入 `PLANNER_TOOL_HINT` → 重试一轮。工具名从 `_current_action_tool_names` 动态获取。`remaining_uses_value=None` 确保 hint 不被 `consume_once()` 移除。重试上限 `_max_internal_rounds * 0.2`。

**验证命令**：
```bash
grep "工具意图重试" logs/app_*.log.jsonl | tail -20
```

**冲突原则**：上游若重新引入泛化 no-tool 重试可共存；上游重构 else 分支时需重新定位插入点。适合 upstream PR。

### §24 Plugin Runtime 工具身份上下文保护

**文件**：`src/plugin_runtime/component_query.py`、`src/maisaka/reasoning_engine.py`（`anchor_message`）、`pytests/plugin_runtime/test_component_query_tool_context.py`

**内容**：Tool Schema `additionalProperties=false` + 执行前按 Schema 校验参数 + `stream_id`/`user_id`/`group_id` 等身份字段只能由 Host 注入。群聊从触发消息的 `message_info` 提取真实身份。

**冲突原则**：通用安全边界，适合 upstream PR。不得恢复为"Planner 参数优先"行为。

### §25 SQLite busy_timeout

**文件**：`src/common/database/database.py`

**内容**：连接级 `busy_timeout=30000`（原 1000ms）。修复启动清理与实时消息写入竞争。

### §27 Plugin Runtime: llm.generate_for_image + VisionTool

**文件**：`src/plugin_runtime/capabilities/registry.py`、`src/plugin_runtime/capabilities/core.py`（`_cap_llm_generate_for_image`）、`plugins/CharTyr_VisionTool/`

**内容**：插件可通过 `ctx.call_capability("llm.generate_for_image", ...)` 做定向二次识图。VisionTool `@Tool("analyze_image")` 暴露给 Planner。`@Command("/vision_status")` 必须带 `pattern`。**改 capability 必须重启**。

**冲突原则**：上游引入等价 capability 后退役。不得删 capability 留插件。

### §28 Mai-X-Search

**文件**：`plugins/CharTyr_X_Search/`、`src/maisaka/builtin_tool/reply.py`（`_FACTUAL_TOOL_NAMES` 追加 `x_search`）

**内容**：Planner `x_search` 工具，三模式自动分流（factcheck > event > search）。独立 SuperGrok OAuth（不读 Hermes auth）。`/x_login`/`/x_logout`/`/x_status` 必须带 `pattern`。admin `qq:<id>`。

**冲突原则**：merge reply.py 时保留 `x_search` 白名单条目。

### §39 内置 ACP 委派、结果回传与常驻 MCP

**目标**：把独立 ACP Agent 用作麦麦的异步执行者，不替换原聊天的 Planner、Replyer、人设或发言决策。不走独立 Muse bridge 插件；也不启用外接 Planner。以下行为对照已合入的上游 1.4.9（`dc300ae09`）。

| seren 定制 | 行为与边界 | 关键文件 |
|---|---|---|
| **Planner 兜底委派** | 普通聊天通过白名单后，`agent_talk` 直接可见（`agent_status` 仍 deferred）。工具描述与中文自定义策略明确要求：**凡是麦麦内置/插件工具无法明确一步解决的任务一律交给 `agent_talk`**（涉及聊天图片时必填带图消息 `msg_id` 到 `images`），日常闲聊、记忆读取与现有明确专项工具由麦麦自己处理。`agent_talk` 入队不等于已执行或已回复。 | `src/agent/provider.py`、`src/maisaka/chat_loop_service.py`、`data/custom_prompts/zh-CN/planner_subagent_policy.prompt` |
| **无 `resume` 能力与按聊天流隔离（P1）** | 对端未声明 `session/resume` 时自动走 `session/new`。新增 `session_scope = "per_chat"`（非 Desktop 默认开启，`max_chat_sessions = 8` LRU `session/close` 淘汰）与同源拆批 `select_same_origin_batch()`：不同群聊/私聊各自独立 ACP 会话与提示词同步标记，绝不混入同一轮 `session/prompt`。 | `src/agent/{acp_agent,config}.py` |
| **混合兜底与宿主回传（P0）** | `reply_delivery` 支持 `"agent_tool"`（默认）、`"hybrid"` 与 `"host"`。`"hybrid"` 保留持久连接与 MCP 工具，记录本轮 Agent 是否已主动调用 `agent_talk` 回传目标会话：已调用则宿主不重复发送；未调用且 `end_turn` 产出非空正文时，自动按可信 `reply_to` 将正文兜底投回原聊天 Planner。`"host"` 仍为一任务一独立连接无 MCP。 | `src/agent/{acp_agent,config,messaging}.py` |
| **单轮超时与单任务容错（P2）** | 新增 `acp_turn_timeout`（默认 `600` 秒，`0` 不限）：`session/prompt` 超时自动 `session/cancel` 并抛 `AgentTurnError` 回报原会话，不将全局 `AgentService` 置为 `paused`。单批次输入解包或图片能力不匹配同样仅消费当前批次并转 `AgentTurnError`，防止单条坏任务卡死整条队列。 | `src/agent/{acp_agent,config}.py` |
| **常驻 MCP 白名单收口与双向传图（P3）** | `mcp_listener_port`（默认 `0`）管理独立回环 HTTP MCP。`agent_chats`、`agent_recent`、`agent_talk(from_agent)` 统一受 `allow_users`/`allow_groups` 白名单约束；`agent_recent` 单次上限 `200` 条并支持 `since_hours` 时间窗。Agent 回传 `images` 除工作区路径与 hash 外，新增支持 `data:image/...;base64` 与公网 `https://` 图片链接（DNS 私网/回环 SSRF 拦截 + 10 MiB 上限 + Pillow 校验），`relay_images/` 自动清理超过 7 天的旧文件。 | `src/agent/{config,images,mcp_server,messaging,provider,service}.py` |
| **双向通用文件传输（QQ ↔ Muse）** | 新增 `src/agent/files.py` 并在 `agent_talk` 扩展可选 `files` 参数（单文件对齐 50 MiB）：去程从聊天 `file_ref` 经 `FileService.ensure()` 拉到本地并暂存至工作区 `relay_files/outbound/`（7 天 TTL），以标准 ACP `resource_link` 发往 `museai-acp`（经 Noise 分片 `POST /fs/upload` 写入沙箱）；回程支持 ACP `resource_link` 自动拉回登记与 MCP `agent_talk(files=[sandbox://workspace/... / workspace/... / 本机路径 / data URI / 公网 https])` 免超时异步回执（远程/沙箱附件同步预检后立即返回 `async_files: true`，后台经 `museai_acp.fetch_sandbox --batch` 单连接免审批批量直拉并单文件错误隔离），统一写入 `FileService.create()` 生成目标聊天 `file_ref`，由 Planner 调 `files_send` 发回 QQ 群/私聊；同时拦截误填自身 `target` 并在传话/回投尾部提醒回复器隔离须原样粘贴链接进 `chat_anlyze`。 | `src/agent/{files,provider,messaging,acp_agent}.py` |
| **同轮 `reply(after_reply=wait)` 不吞 `agent_talk`** | `reasoning_engine.py` 在同批并行调用中若前面的 `reply` 选择 `after_reply=wait`，仍放行同批后续 `agent_talk` 完成后台异步入队，避免出现已回复“收到/稍等”却静默漏派单。 | `src/maisaka/reasoning_engine.py` |

**当前 seren 实例（2026-12-06 核对）**：`connection = "custom"` 接 `museai-acp`（`custom` 分支：支持 ACP 图片输入 + 双向通用文件 `/fs/upload` 与自动拉取产物 + Noise `BodyChunk` 分片 + 休眠 VM 原生自动唤醒）的 `cloud_muse`，`planner_enabled = false`，`capabilities.planner_subagent = false`。线上配置 `reply_delivery = "hybrid"`、`session_scope = "per_chat"`、`acp_turn_timeout = 600`、常驻 MCP 监听 `18766`（CF Tunnel `/mcp`）。代码默认 `reply_delivery` 仍保持 `"agent_tool"` 以兼容上游基线。

**实例运维，不属于上游补丁**：Muse 包装器处理专用出网和 VM 唤醒；预检日志只到 stderr，stdout 只留 ACP JSON-RPC。Cloudflare Tunnel 仅转发 `https://maibot-mcp.char.icu/mcp`，覆写源站 Host 为 `127.0.0.1:18766`。浏览器完整性检查例外只匹配这个主机的 `/mcp`，不取消 Bearer 鉴权，不影响其他路径。绝不把凭据、代理配置或白名单带进上游分支。

**证据与验收**：早期 deferred 阶段观察到 14 次 `agent_talk` 空参，不能据此断言模型或供应商适配层的根因；直接可见后已观察到带 `text` 的成功派单。`museai-acp --mock` 已验证宿主正文进入原 Planner；定向回归 **47 项通过**（`pytests/test_agent_host_reply.py`、`pytests/test_agent_mcp_listener.py`、启动状态恢复与工具发现）。现网常驻监听已确认；用原先触发 1010 的客户端特征复测，`/mcp` 无认证 `401`、认证后 `200` 并列出四个工具，同主机 `/` 仍触发 1010。**尚未验收**：Muse 在 ACP 新会话里实际调用 Connector 的 `agent_talk`，以及 QQ 实发；应分别核对 Planner 入队、ACP 回合、回传事件和 SnowLuma 实发，不用前一步代替后一步。

**历史方案已退役**：先 `tool_search` 再派单；额外注入 `agent_acp_reply_target` 提示词。上游显式传话的任务文本本来就带回复目标；重复提示不解决 `cloud_muse` 不执行 ACP 适配器本地工具的问题。自定义委派 prompt 是实例策略，上游模板未改。

#### 上游功能 PR（规划，未提交）

- **首个 PR：可选的 ACP 宿主回传。** 用不支持 HTTP MCP 的通用假 Agent 证明「聊天派单 → ACP 正常产出 → 原聊天 Planner 收到结果」，保持 `agent_tool` 默认与旧行为不变。按任务隔离、严格绑定原会话，只转交正文，明确不自动发 IM、不重放中断任务。基于届时最新上游 `dev` 建干净分支，不整枝合并 `seren`。
- **建议分开审查**：无 `resume` 发起新会话属于兼容修复（明确上下文丢失）；常驻远程 MCP 属于新的高权限面，单独讨论默认关闭、权限或工具范围、凭据生命周期和文档。工具可见性是单独的 Planner 可用性改进，不能把本地无条件注入委派规则或 Muse 专属提示词直接提交上游。
- **验收门槛**：默认 ACP/MCP 行为不回归；无 MCP Agent、带 MCP Agent、有/无 `resume`、共享 Focus/外接 Planner、并发或交错来源、空输出/取消/超时/断线均有离线覆盖；上游文档解释各模式与限制，CI 跑干净基线。真实 Muse/QQ 实发不作为自动化依赖；机密、域名、部署脚本、人格与群策略不随通用变更提交。

**同步原则**：合并上游时先跟 ACP 接口和事件结构，再保留「任务来源绑定、成功才回正文、常驻监听独立且默认关闭」的语义；上游接受等价实现后删对应差异，而不是叠两套。

---

## 历史 sync 记录摘要

| 日期 | commits | 冲突 | 关键决策 |
|------|---------|------|---------|
| 2026-10-09 | 233 | reply.py（仅此 1 文件冲突，6 块） | 上游 1.3.2→1.3.5（Dashboard 官方 wheel 1.8.4.dev20261009492 已重装、SDK 未变）。reply.py：结构跟上游（ReplyExtensionExecution 插件改 replyer 接口 + get_tool_spec(context) + reply_reference 非空时 reply_reason 置空），嵌回 seren §11/§28/§30/§34/§35（_FACTUAL_TOOL_NAMES 含 x_search、_extract_factual_tool_results、heuristic merge、thought 清洗、reference_info 双通道）；rich_reply 已随上游移除（常量/开关/分支全删，raw_latest_thought 并入 upstream latest_thought）。§2 东雪莲 fallback 经核对仍在（早前 diff 方向误读）。§24 component_query 只是搬家（host/→plugin_runtime/ 根），保护逻辑仍在。§1 群友化：HEAD 里已无“群友”字样，非本次丢失。测试修复 3 处：reference_info 构造去旧参、isolation mock 补 platform、上游模式 reply_reason 置空期望跟进。pytests maisaka+plugin_runtime：312 passed / 10 failed（4 项 seren 已修过，剩余 6 项上游原版同样失败：reasoning×2、dynamic_gate、adapter、image_memory×2）。配置 bot 8.14.53→8.14.62、model 1.17.13→1.17.15（启动自动升级）。分支 `backup/pre-sync-20261009-215236` |
| 2026-09-30 | 133 | reasoning_engine.py/reply.py/statistics_service.py | 上游 1.2.5→1.3.2（Dashboard 1.8.0.dev20260930460、SDK 2.8.2）。`_handle_tool_calls` 同时保留 seren `anchor_message`（§24）与上游 `cycle_detail`/`state`；reply.py 保留 §34 `ModelOutputContextMessage`/`ToolResultMessage` 并接入上游 `to_display_message_id`；statistics 保留 §6 字典返回（上游改为 `StatisticsMessageRow` 投影，但 seren statistic.py 仍按字典读，暂不退役）。上游 20b37713 planner→replyer 合并 reason+reference 自动合入，与 §35 上游模式一致。§33 测试夹具补 `experimental.replyer_retro_prompt=False`。`uv sync --inexact --frozen` 只换 3 包（保留插件自装依赖），dashboard 用官方 wheel。配置自动升级 bot 8.14.42→8.14.53、model 1.17.9→1.17.13：语义比对仅新增默认项/删除上游废弃项（slow_threshold、evidence_classification_temperature、debug.enable_clear_context_command），群频率规则等无损；`/clear` 改由 `plugin.disabled_commands`+命令权限控制，现仅管理员可用。pytests maisaka+plugin_runtime：159 passed / 9 failed（7 项上游原版同样失败、2 项 image_memory_injector 既有基线）；MaiWork 契约 8 OK。备份 `/root/backups/maibot-sync-20260930-201109`、分支 `backup/pre-sync-20260930-201109` |
| 2026-09-04 | 99 | .gitignore/pyproject.toml/maisaka_expression_selector.py/uv.lock | .gitignore 与依赖锁跟上游稳定版（Dashboard 1.7.3）；表达选择器采用上游仅存的 `vector_intent`，但保留 §30 真实目标消息 + 最近四条聊天回退；补齐上游工具批测试漏传 `anchor_message`。pytests/maisaka 60 passed，表达选择器 2 passed，Dashboard build+rsync 的 179 个产物已验收 |
| 2026-06-21 | 133 | prompts×5 | §9/§10 退役（bot 自身消息标记全跟上游）；`is_self_message` XML 属性替代 `role="bot_self"` |
| 2026-06-28 | 85 | reasoning_engine/official_configs/reply.py/context.py | take upstream 主架构；嵌回 `enable_planner_reasoning_to_replyer`、`reference_info`、thought 清洗、身份提醒 |
| 2026-06-30 | 13 | 无 | uv.lock stash 未 pop |
| 2026-07-03 | 73 | generator_base/reply.py/uv.lock | 保留 seren reference_info；take uv.lock |
| 2026-07-10 | 43 | prompts×5/generator_base/reply.py | 格式 take upstream；保留 seren 身份锚定/参考信息/thought 清洗/fallback。DB v34→v36，bot_config 8.14.26→8.14.28 |
| 2026-07-24 | 103 | prompts×5 | 保留身份锚定/参考信息；并入上游 `{behavior_style}`。补回 `{identity}`（已过时，见 §1 注意） |
| 2026-07-28 | 36 | statistic.py/utils_model.py | §6 `fetch_model_usage_duration_aggregates` 退役（上游等价）；utils_model 保留双方。`{identity}`→`{behavior_style}` 修复 |
| 2026-08-20 | 54 | 无 | 自动合并。上游 1.2.0→1.2.1：自身消息始终标记（删除 `self_message_special_mark`）、管理命令鉴权、回复评分、群聊频率通配、MCP 读超时、配置指纹去重热重载、WebUI 启动引导/插件页。bot_config 8.14.35→8.14.37。seren 保留：§2 东雪莲 fallback、§11 事实参考/thought 清洗、§21 工具意图检测、heuristic merge、群友化 prompt、§24 身份保护。dashboard build+rsync 完成 |
| 2026-08-11 | 21 | 无 | 自动合并。上游：WebUI 模型配置重构、适配器自动 id、推理 token/图片预览、msg_id、嵌套转发、回复效果评估器、bot_account 服务 + DB v39→v40。seren 保留：§2 东雪莲 fallback、§11 事实参考/thought 清洗、§21 工具意图检测、heuristic merge、群友化 prompt。planner chat prompt 去掉 `{identity}`（跟上游只用 `behavior_style`）；replyer 仍用 `{identity}`。dashboard build+rsync 完成 |
| 2026-08-04 | 12 | 无 | 上游 response API + 详细统计页 + webui 优化。自动合并保留 §11 事实参考/§21 意图检测/§2 fallback/§12 前缀；上游新增 `include_chat_id` 参数 → wrapper 补参（否则 TypeError）；清理 3 个旧 stash（保留 audit） |

### §29 IronClaw Bridge — 远程 Agent 异步任务委托

**文件**：`plugins/CharTyr_IronClaw_Bridge/`（`plugin.py`、`config.toml`、`_manifest.json`）

**内容**：为 Planner 提供远程自主 Agent（IronClaw on NEAR AI baremetal3）异步任务委托能力。三个 Tool：

- `delegate_to_agent(title, task, background?)` — deferred 可见性，Planner 经 `tool_search` 发现。提交后立即返回 task_id，远端 nohup 执行。
- `ironclaw_status(task_id?)` — 查任务状态/历史。
- `ironclaw_cancel(task_id)` — 取消任务。

**架构**：插件在 basechar 上通过 SSH 向 baremetal3（`agent@baremetal3.agents.near.ai:19536`）提交任务。远端 `nohup setsid ironclaw run --no-onboard --cli-only --auto-approve ... > results/<task_id>.json 2>&1` 后台执行；每个任务有独立进程组，取消/超时会真终止该组。插件后台 asyncio 轮询每 15s 检查结果文件。完成后：
1. `maisaka.context.append` 把结果 + 任务快照注入 chat_history（Planner 下一轮可见）
2. `maisaka.proactive.trigger` 唤醒 Planner 走完整决策链路

**主程序改动**：**无**。使用现成 `maisaka.proactive.trigger` + `maisaka.context.append` capability（`core.py` 已注册）。不需要新增 host capability。

**任务快照**：派遣时存 SQLite（`data/plugins/chartyr.ironclaw-bridge/tasks.db`），包含触发消息、群聊片段、Planner 派遣理由。结果回来时和快照一起注入，Planner 不需要"回忆"。

**IronClaw PID 锁 + 端口冲突**：baremetal3 上已有 `ironclaw run --no-onboard` 常驻进程，占着 webhook 端口 8080 和 orchestrator API 端口 50051。插件用 `--cli-only` 标志禁用所有 channel 绕过端口冲突；执行前动态发现常驻 PID、临时移除锁、结束后回写动态 PID。**禁止硬编码 PID 578**（容器重启会变）。

**SSH 环境变量 / 容器重启自愈**：SSH 新 session 不继承容器 init 进程的环境变量（`NEARAI_API_KEY`、`SECRETS_MASTER_KEY`、`LIBSQL_PATH` 等），缺失时会报 `Session renewal failed for provider nearai`。插件**每次派遣**都用 sudo 从常驻 Agent 的 root 父进程 `/proc/<pid>/environ` 临时生成 `runtime-env.sh`，source 后立即删除。没有人工 refresh 步骤；容器重启后第一单自动恢复。不要留下凭据文件给 Agent 读取。

**并发与权限**：当前 IronClaw v0.29.1 CLI 共用 libSQL、workspace 和 PID 锁，`max_concurrent` 有效值强制为 **1**。`--no-db` 虽可运行，但 workspace/routines 会退回内存态，不能用来并发。`auto_approve=true` 已开启，标准工具调用免交互审批，IronClaw 仍保留 destructive/auth/hook/rate-limit 保护。每单 prompt 强制 workspace 边界（`/home/agent/workspace`）、禁碰密钥/生产配置/支付。

**开发工具 / Shell（2026-07-29 实测）**：`tool list` 为空且内嵌 registry 28 个 extension 没有 shell WASM，但这不是能力缺口。`0.29.1` 二进制自身有被默认隐藏的开发工具：`shell`、读写文件、patch、grep、glob。Bridge v1.2 在每个异步 CLI 任务启动时注入 `ALLOW_LOCAL_TOOLS=true`，从而注册这些工具；near 是用户认可的隔离执行面。端到端实测 Agent 调 `shell`，在 `/home/agent/workspace` 写入/读回 `SHELL_TOOL_E2E_OK`，exit 0。ShellTool 有超时、输出截断、env scrub 和危险命令/凭据路径拦截；`enable_local_tools=false` 可关闭。

**远端模型**：运行中 doctor 显示 `Qwen/Qwen3.5-122B-A10B`；容器环境为 `NEARAI_MODEL=auto`。用户期望 `Qwen/Qwen3.6-27B-FP8`，需在 NEAR AI 实例侧确认/设定，Bridge 不硬编码模型。

**config**：`data/plugins/chartyr.ironclaw-bridge/config.toml`（SSH 连接信息、超时、并发上限、轮询间隔）。

**冲突原则**：纯插件，无 src/ 改动，merge 时无冲突。manifest capabilities 声明 `maisaka.proactive.trigger`、`maisaka.context.append`、`message.get_recent`、`send.text`、`config.get`。

### §30 Replyer 与 Planner 指令隔离

**文件**：`src/maisaka/builtin_tool/reply.py`、`src/chat/replyer/maisaka_expression_selector.py`、`pytests/maisaka/test_reply_tool_fact_only_isolation.py`

**内容**：当 `enable_planner_reasoning_to_replyer=false`（默认）时，Replyer 不得接收 Planner 产出的自由文本或表达导演参数：`reply_reason` 清空，`reply_reference`、`reply_style`、`expression_intent` 从 `reply_tool_args` 删除。Planner→Replyer 的唯一信息通道是 Host 从已执行历史抽取的事实性工具结果，以及 `merge_heuristic_memory_reference_for_replyer()` 产生的记忆参考；`voice_reply` 等非语义 action flag 保留。

**表达选择**：上游于 2026-09-04 移除了旧 `vector` 模式，当前只使用 `vector_intent`。清掉 Planner 输入后仍不能随机抽表达；`MaisakaExpressionSelector` 在没有表达意图、回复参考或 Planner 推理时，以被回复目标消息为主、最近四条真实聊天为辅构造向量检索/精排 query。严禁把 Planner 文本作为该回退的替代来源。

**验证**：`cd /root/seren/rdev-Maibot && .venv/bin/python -m pytest pytests/maisaka -q`；2026-09-04，60 passed。定向测试同时覆盖：仅 Host 事实可进入 Replyer；无 Planner 引导时表达 query 必须含目标消息与真实聊天。

**冲突原则**：若上游重构 `reply.py` 或 `MaisakaExpressionSelector`，保留上述单向信息边界与真实聊天回退；不得仅为保留表达选择而重新传入 Planner 指令。该规则是 seren 本地行为定制，除非上游采纳等价隔离策略，否则不可删。

### §31 Plugin Runner stdout 可观测性

**文件**：`src/plugin_runtime/host/supervisor.py`、`pytests/plugin_runtime/test_runtime_group_logging.py`

**内容**：Runner 自身 logging 走 stdout；上游 Supervisor 曾将 stdout 指向 `DEVNULL`，所以子进程启动失败只在 Host 留下 `exit 1`，真实异常完全消失。SEREN 改为 `PIPE` 并持续排空、以 `[runner-stdout]` 转发至对应 Host 日志；关闭/重启时与 stderr drain task 一起取消回收，避免管道阻塞或悬挂任务。

**验证**：`cd /root/seren/rdev-Maibot && .venv/bin/python3 -m pytest pytests/plugin_runtime/test_runtime_group_logging.py -q`；2026-09-04 为 `4 passed`。全组 `pytests/plugin_runtime` 中 54 项通过；3 个 `test_plugin_type_filter` 夹具仍写 `max_version=1.1.99`，与当前 Host `1.2.4` 不兼容，属于既有测试基线问题。

**冲突原则**：适合 upstream PR。上游若已捕获并记录 Runner stdout，则退役此局部补丁；不能重新将 stdout 丢弃。

### §33 Replyer 事实参考通道修复（reference_info）

**日期**：2026-09-18

**文件**：`src/chat/replyer/maisaka_generator_base.py`（`_build_system_prompt`）、`pytests/maisaka/test_replyer_reference_info_assembly.py`

**背景**：§30 隔离模式下，`reply.py` 把宿主抽取的事实性工具结果（搜索/记忆白名单）经 `reference_info` 参数传入 replyer，但 `_build_system_prompt` 无条件 `del reference_info`，另一个参考块只读 `reply_tool_args.reply_reference`（隔离模式已被剥离）。两条通道同时为空，导致 planner 查到的搜索/记忆事实到不了 replyer（2026-09-17 实锤案例：web_search 结果丢失，kimi-k3 无据作答）。AST 隔离复现：`reference_info` 哨兵不出现于最终请求消息，对照组 `reply_reference` 正常出现。

**修复**：`_build_system_prompt` 不再丢弃 `reference_info`，改为在 system prompt 后追加独立【回复信息参考】块。§30 隔离边界不变：`reply_reason`、`reply_reference`、`reply_style`、`expression_intent` 仍按隔离策略剥离，planner 自由文本不放行。

**验证**：新增 `pytests/maisaka/test_replyer_reference_info_assembly.py`（RED→GREEN + 突变检查：回退补丁必红，恢复必绿）。`pytests/maisaka` 68 passed / 2 failed（`test_image_memory_injector` 两项为既有基线失败，stash 对照确认与本次改动无关）。

**冲突原则**：若上游重构 `_build_system_prompt`，保留「宿主事实参考必须进入请求消息、planner 策略文本不进入」的单向边界。上游若修好同一通道则退役本条。

### §34 事实通道反向扫描修复（2026-09-19）

**日期**：2026-09-19

**文件**：`src/maisaka/builtin_tool/reply.py`（`_extract_factual_tool_results`）、`pytests/maisaka/test_reply_tool_fact_only_isolation.py`

**背景**：§33 之后 replyer 仍收不到检索事实。近 7 天 701 个 replyer 请求中，注入启发式记忆 78 条、检索事实 0 条；近 48 小时 19 轮工具检索全部未进入回复。

**根因**：反向扫描用 `AssistantMessageItem` 判断「模型输出可跳过」。该类来自 `src/llm_models/payload_content/context_item.py`，只存在于序列化 payload；而 `runtime._chat_history` 的元素是 `LLMContextMessage` 子类（`ModelOutputContextMessage` / `ToolResultMessage` / `SessionBackedMessage`）。判断永不命中，`else: break` 在最新一条消息处立即终止，函数恒返回空串。该判断由 2026-08-06 兼容提交 `c76da92ce`（`AssistantMessage -> AssistantMessageItem`）引入，属本地回归。

**修复**：跳过分支改为 `isinstance(message, (ModelOutputContextMessage, AssistantMessageItem))` 并补 import。§30 隔离边界不变：`reply_reason`、`reply_reference`、`reply_style`、`expression_intent` 仍剥离。

**验证**：新增 3 项回归（跨模型输出收集本轮结果 / 遇上一轮用户消息停止 / 白名单外工具不进通道）；修复前 1 红 4 绿，修复后 5 绿。全量 `pytests/maisaka` 71 passed / 2 failed，2 项为既有 `test_image_memory_injector` 基线失败（stash 对照确认）。未自动重启。

**冲突原则**：若上游再次重构该函数，保留「只收集本轮白名单内工具的成功结果、遇到用户消息即停止」的语义；判断跳过时必须以内存历史类型为准，不得引用序列化 payload 类型。

**已知未覆盖**：白名单仍不含 `tool_search` / `search_image` / `search_saucenao` / `analyze_image`；工具返回媒体消息是否中断扫描未验证。

### §35 实验：恢复上游信息通道（2026-09-19）

> **现状（2026-10-27 核对）：已回滚，`chat.enable_planner_reasoning_to_replyer = false`，实际跑的是 §30 隔离模式。**
> 本节以下记录的是当时的实验过程，不要再据此推断当前配置。

**类型**：配置 + 提示词，非代码。

**改动**

- `config/bot_config.toml`：`enable_planner_reasoning_to_replyer = true`（备份 `.bak.<ts>-upstream-channel`）。效果等同上游：planner 的 `reply_reason`、`reply_reference`、`reply_style`、`expression_intent` 全部进入 replyer；§30 自建的事实抽取通道在此模式下不生效（`reference_info` 仅剩记忆注入）。
- `data/custom_prompts/zh-CN/maisaka_chat.prompt`：在 `reply()` 说明后追加约束——参考信息只允许写客观事实，禁止写对回复者的指示、语气要求、措辞建议（备份 `.bak.<ts>-fact-only`）。

**代码**：`src/maisaka/builtin_tool/reply.py` —— 上游模式下宿主不再向 replyer 注入任何参考（原先无条件调用 `merge_heuristic_memory_reference_for_replyer` 的写法，已移入隔离分支）。启发式记忆的**召回**本身是上游功能，上游把它注入 planner；回复侧的传递在上游设计里由 planner 的 `reply_reference` 承担。回归测试：`pytests/maisaka/test_reply_tool_fact_only_isolation.py::test_upstream_mode_never_pushes_memory_reference_to_replyer`。

**保留**：§33/§34 代码未删，开关关闭即回到隔离模式（事实抽取 + 记忆合并仍在该模式生效）。

**回滚**：改回 `false` 或恢复备份文件，重启即可。

**观察点**：回复是否变成复述 planner；检索类问题是否更准；是否出现重复或啰嗦。


### §36 上下文压缩 JSON 容错解析（2026-10-27）

**文件**：`src/maisaka/context/compaction.py`

**背景**：上游 1.3.16 新增上下文压缩（`build_context_summary`，复用 planner 模型 + `context_compaction` 提示词，要求模型只输出 JSON）。实测本机 planner 模型（deepseek-v4.1-flash）在 JSON 字符串里**直接写未转义的英文双引号**——中文群聊引用群名片/昵称时高频发生（实例：`群名片'发挥"有爱家庭"作用'`）。严格 `model_validate_json` 在第一个内层引号处报 `Invalid JSON`，压缩整体失败并回退到硬裁切旧原文。合并当天 41 次失败 / 5 次成功。

**修复**：`_parse_conversation_state()` 三段式——
1. 严格 `model_validate_json`（行为不变）；
2. 失败则剥 ```json 围栏、只取最外层 `{...}` 再试；
3. 仍失败则 `_escape_stray_quotes()` 逐字符扫描：字符串内的 `"` 若后面第一个非空白字符不是 `,:]}`（即不是合法收尾）就转义掉。
不重试、不追加提示词、不额外消耗 token（单次压缩请求约 2 万 prompt token，重试代价过高）。修复成功时记 warning 日志「已修复后解析」。

**验证**：用落盘的真实失败响应（1012 字符）跑通，解析出 3 topics / 5 background / 3 progress / 2 pending / 1 agreements，render 979 字符；合法 JSON 与围栏 JSON 回归均不受影响。

**冲突原则**：若上游自己加了容错解析（或改用结构化输出/json schema 强约束），本补丁退役。不要改成"失败后重试一次"——token 成本翻倍。

### §37 VLM 拒识文案消毒（2026-11-26）

**文件**：`src/chat/image_system/image_manager.py`

**背景**：VLM 拒答时返回的拒绝文案（如「该图像包含对未成年人的性化描绘，我不能生成或转述此类描述」）会被原样写入 `images.description`，再经 `[图片：desc]` 注入聊天上下文与压缩摘要。Planner 模型看到这类敏感词会整体回避 `search_image` 等以图搜源工具——实测「找一下出处」被 Planner 主动判定「involves minor-sexualized content, so I should decline / not search」，工具一次都没调。

**修复**：`_generate_image_description` 返回值过 `_sanitize_vlm_description()`：命中拒识标记（无法描述/不能描述/无法提供/无法为您·你提供/无法查看·看到+图·该·此·其·这张/unable to/can't/sorry 等拒识动词组）时改写为中性标记 `暂未能识别` 再入库。名词类（色情/未成年）不单独算拒识，避免误杀合法描述（如新闻截图、审核提示页）。存量已清洗：`images.description` 23 条、`mai_messages.processed_plain_text` 内 `[图片：…]` 拒识段 21 条 → 统一改写为 `暂未能识别`。

**注意**：`search_image`（Soutubot）只需 msg_id 不依赖 VLM 描述；本补丁只保证 Planner 上下文不再出现敏感标签，模型是否调用工具仍由它自行决策。需在重启后生效（src 无热重载）。

**冲突原则**：若上游自己在描述层做了拒识归一化（例如存储前过滤/占位符化），本补丁退役，改跟上游占位符语义对齐。

### §38 chat_anlyze schema 事实携带要求（2026-11-26）

**文件**：`src/maisaka/builtin_tool/reply.py`

**背景**：上游 §38 退役 seren 的 `_extract_factual_tool_results` 事实通道后，replyer 只能拿到 planner 写的 `chat_anlyze` 摘要。原 schema 描述只要求「提炼关键事实结论」，planner 实测写「搜图结果可信度很低没定位到确切作品」——合规但**不带 URL**，replyer 拿不出出处只能回废话。

**修复**：`chat_anlyze` schema 描述补「若工具返回了具体结果，必须写出最可信条目的名称+链接+可信度」。一行文案改动，不改参数结构。重启生效。

**注意**：这是治标。若后续想恢复事实通道（工具原始结果直接进 replyer），需重新引入 `_extract_factual_tool_results` 或等价机制——§38 退役决定可再议。

### 历史退役清单

- §3 配置快照文件传输（2026-05-21 退役，上游移除了传递机制）
- §4 旧保留清单（已迁移到 §15）
- §5 @/提及必回（跟随上游）
- §9/§10 Bot 自身消息标记（2026-06-21 退役，全跟上游 `is_self_message`）
- §14 上游功能摘要（历史信息，已过时）
- §22/§23 sync 记录（已汇总到上表）
- §19 Tool Call 链路完整性修正（2026-10-27 退役：`reconcile_incomplete_tool_call_chains` 无调用方，且引用了上游已改名的 `AssistantMessage`；上游 `normalize_tool_call_result_pairs` 已覆盖，函数与测试一并删除）
- §26 Mai-History-Search SDK 工厂修正（一次性修复，已落地）
- §29 sync 记录（已汇总到上表，其中 `{identity}` 补回做法已过时）

### §32 上游 1.2.5 同步与多模态记忆合入 (2026-09-14)

**内容**：合并上游 PR #2049（1.2.5 / Dashboard 1.7.4）。包含增量聊天摘要、记忆包导出导入、多模态图片记忆框架。
**冲突解决**：
- ：保留 ，接入上游 。
- ：保留事实性工具隔离与白名单，接入上游 。
- ：保留 bot 自身无发言时的身份提醒，接入上游 。
- 全面清空旧记忆库（A_Memorix 与 MaiBot.db 记忆表），备份存放在 。

---

## 2026-10-15 sync 记录

- 上游 157 commits（1.3.5→1.3.9，MaiCore 1.3.9，DB v43，bot_config 8.15.4）
- 冲突 4 文件：prompts/en-US+ja-JP/maisaka_chat.prompt（take upstream，上游重写头部；seren 身份锚定残留已无"群友"字样，三语统一上游格式）、generator_base.py（upstream attention_drift + seren §33 reference_info 双拼）、reply.py（upstream reply_reason="" + seren reference_info 通道；旧条件表达式已随上游退役）
- 自动合并 22 文件，seren 定制 10 项全保留（§21 PLANNER_TOOL_HINT、§27 generate_for_image、§31 runner-stdout、§11 开关、§12 AT正则、§19 reconcile、§25 busy_timeout、§28 x_search、§2 东雪莲 fallback）
- 测试 495 passed / 12 failed，全为上游基线（subagent_rule等，上游原版同样失败）
- Dashboard wheel 1.8.4.dev→1.9.3 正式版已重装
- 备份分支 backup/pre-sync-20261015-1524

## 2026-10-27 sync 记录

- 上游 211 commits（1.3.9→1.3.16，MaiCore 1.3.16，DB v43→v46，bot_config 8.15.4→8.15.54，model_config 1.17.17→1.17.24）
- 冲突 13 文件：
  - `prompts/{zh-CN,en-US,ja-JP}/maisaka_chat*.prompt` ×4 → **全跟上游**。focus prompt 被重写为「Focus 共享思考」结构并引入 `{personality}`；seren 旧「身份锚定」块引用的 `(你的发言)` 标记早已随 `is_self_message` 属性退役，属残留而非活定制。
  - `reasoning_engine.py` → **结构跟上游**（passive replyer / `_reply_from_planner_content`）。嵌回 §21 工具意图检测：重试计数改为实例属性 `_tool_intent_retry_count`（上游已无 `planner_no_tool_count`），命中后 `return False` 继续循环，未命中则落入上游收尾分支。退役 `_handle_planner_no_tool_retry`（上游 `passive_replyer` + `planner_unsent_reply_retry` 已接管）与 mid-term memory 参考方法（上游删除该通道，且早已无调用方）。§24 `anchor_message` 透传链自动合入保持完整。
  - `reply.py` → **结构跟上游**（reply 适配 + 共用回复执行服务、`supplement_runner` 并行补充器）。上游把 `reply_reason` 固定为空串、彻底退役 planner 推理通道，故删除 seren 的 `latest_thought` 分支；§11/§30/§34 事实参考统一走 `reference_info`；§16 thought 清洗、§28 `x_search` 白名单、`_FACTUAL_TOOL_NAMES`/`merge_heuristic_memory_reference_for_replyer` 全部保留。
  - `planner_messages.py` → 上游结构；保留 §15 `(@了你)`/`(提及了你)` 前缀（改为在 `build_planner_user_prefix_from_session_message` 内 `prefix = ...` 后追加）；删除上游已移除的死代码 `build_session_backed_text_message` 与无用的 `is_bot_self` 探测。
  - `official_configs.py` → 跟上游。`reply_trigger_mode` / `planner_interrupt_max_consecutive_count` / `max_consecutive_wait_count` 上游退役；§11 `enable_planner_reasoning_to_replyer` 保留在 `ChatConfig`。
  - `statistic.py` / `statistics_service.py` → **全跟上游**。上游已自带 column-based select + `StatisticsMessageRow` 投影，§6 的本地内存优化正式退役。
  - `supervisor.py` → §31 stdout PIPE + `[runner-stdout]` 转发保留，并入上游「Runner 已退出时先等 stderr 排空 1 秒再收尾」语义（退出进程的 stderr 缓冲里往往就是真正的异常堆栈）。
  - `pytests/maisaka/test_reasoning_engine.py` → 保留 seren 的 stop-batch 两项测试并补回被上游删掉的 import；`pytests/plugin_runtime/test_runtime_group_logging.py` → 上游删文件，§31 仍在，保留。
- 上游行为变化（值得注意）：
  - **消息防抖** `chat.reply_timing.message_debounce_mode`（off/fast/natural/steady，默认 natural）替代原 `reply_trigger_mode`：新消息先合并成一批再送 Planner 判断，@/提及 1 秒上限、整批 8 秒上限。
  - **`planner_message_steering`**（代码默认 false，本机升级钩子写成了 true）：强制 Planner 流式请求，思考或输出期间收到新消息立即打断并带新消息重来，wait 也可被新消息提前结束。
  - **`passive_replyer`**（默认 false，本机未开）：Planner 不调工具而输出正文时，直接把正文当自然语言指导起一次回复，并并行跑回复补充器（引用/图片/表情/@ 编排）。
  - 插件：SDK 新增 `files.list/read_text/download/upload/send`、`web.search`/`web.fetch`；独立文件服务（默认关闭）；插件市场评论与网页安装；插件重载与停用区分（`on_unload(for_reload=...)`）。
  - 记忆：人物写回按用户 ID 去重、摘要窗口串行锁、引用原文与昵称映射、身份登记校验。
- Dashboard：上游 pin `maibot-dashboard==1.9.10.dev20261026555` 未发布 → `pyproject.toml` 改 `==1.9.9` + `uv lock`，venv 用官方 wheel 重装 1.9.9（源码 `dashboard/` 是 1.9.10，未本地 build；若后续上游发布 1.9.10 再对齐）。
- 测试：`pytests/maisaka` + `pytests/plugin_runtime` → **574 passed / 5 failed**，5 项均非本次合并缺陷：
  - `test_image_memory_injector` ×2：本机 `[a_memorix.image_memory].enabled=false`。
  - `test_message_route_identity`、`test_runner_startup_diagnostics` ×2：origin/dev 原版同样失败（`git worktree` 跑 origin/dev 对照验证）。
- live planner prompt 已跟进（`data/custom_prompts/zh-CN/maisaka_chat.prompt`，备份 `.bak.20261027-015845-sync20261027`）：补 `{personality}`/`{bot_alias_notice}`/`{bot_nickname_notice}`、补 `- stop()`、`reply_reference` 收紧为**只写客观事实与引用要点**（必填非空以过工具校验），**禁止任何回复方向/倾向/台词**——因为实际是 §30 隔离模式，`reply_reference` 进 replyer 前就被剥掉，写方向纯属浪费；加自检「有没有一句能直接粘进群里的」，并把原来「不要指导回复」的绝对化措辞改成「不替它写台词，最多一句方向」——否则 `enable_planner_reasoning_to_replyer=true` 时 replyer 拿不到任何方向。原本因此红的 `test_behavior_style_prompt` / `test_stop_tool` 现已通过。
- 测试夹具跟进（mock 落后于新签名，非行为改动）：`test_reasoning_engine`/`test_stop_tool` 补 `anchor_message`/`state`/`reasoning`/`_max_internal_rounds`/`expand_message_id_aliases`；`test_reply_tool_fact_only_isolation`/`test_replyer_reference_info_assembly` 补 `debug` 与 `SessionBackedMessage(message_id, original_message)`；`test_runner_recovery` 补 `stdout=None`；`test_wait_turn_lifecycle` stub 补 `_last_processed_index`/`message_cache`（`planner_message_steering=true` 时新代码路径会读）。
- 备份分支 `backup/pre-sync-20261027-013345`。合并后用户自行重启（screen `mai`）。
- **合并后热修（2026-10-27 09:2x）**：① §21 `ReferenceMessageType` 未 import + 上游删掉 `PLANNER_TOOL_HINT` 枚举成员 → 补回独立成员并 import（否则任何工具调用轮都 `NameError` 崩循环）；② `_trim_unexecuted_tool_calls_from_history` 引用已改名的 `AssistantMessage` 且试图改只读属性 → 改为复用上游 `drop_unanswered_tool_calls`；③ 删除 §19 死代码；④ 新增 §36 压缩 JSON 容错解析。`uvx ruff check --select F821 src/` 已归零。

## 37. A_Memorix 人物画像证据分类温度硬编码 → 可配置回落

- **问题**：'person_profile_service.py' 证据分类调用写死 'temperature=0.1'；当 'model_task_config.memory' 池抽到锁定温度的模型（如 'gpt-6-luna' 仅接受 1）时上游 400 'Unsupported value: temperature'，间歇性取决于 random 命中。
- **定制**：新增 '_profile_classification_temperature()'，读 'a_memorix.person_profile.evidence_classification_temperature'；**默认 None 即不显式传温**，沿温度解析链回落到 'model_info.temperature' → 'extra_params.temperature' → 任务池温度（与 max_tokens 读取同模式）。配数值则强制该值（clamp 0-2）。
- **文件**：'src/A_memorix/core/utils/person_profile_service.py'（helper + 调用点一处）。
- **授权**：用户批准（B 方案，2026-11-03）。
- **注意**：'fact_deduplication.py:337' 另有 'temperature=0.0' 硬编码（去重链路，未见报错，暂不扩展）。

## 38. Planner→Replyer 通道全面对齐上游（2026-11-04）

- **背景**：§11/§30/§33/§34/§35 的隔离模式（`enable_planner_reasoning_to_replyer`、`_extract_factual_tool_results`、宿主注入启发式记忆、`【回复信息参考】` system 块）整体退役，改为完全跟随上游架构。
- **上游现状**：`reply(msg_id, reply_reference)` 中 `reply_reference` 为**必填**；planner 的方向/事实统一经它进入 replyer，拼成 `当前想法："{reply_reference}"` 的 user 消息；`expression_intent`/`reply_style` 保留并喂给表达选择器；attention_drift 走 scenes 层（`_get_reply_scene().prompts.attention_drift_block()`）。
- **删除**：`official_configs.enable_planner_reasoning_to_replyer` 字段、reply.py 的 `_FACTUAL_TOOL_NAMES`/`_extract_factual_tool_results`、heuristic_injector 的 `merge_reference_for_replyer`/`merge_heuristic_memory_reference_for_replyer`、generator_base 的 `reference_info` 参数链、`config/bot_config.toml` 中对应配置行。
- **保留**（非 replyer 隔离相关）：`compaction.py` §36 容错解析（`_parse_conversation_state` + `max_summary_chars` 校验）。
- **合并**：上游 dev 115 提交合入（`merge-test-upstream` 解冲突后并入）。`pyproject.toml`/`requirements.txt` 在 worktree 解冲突时未生效，补 `c5aefbbc0` 取上游 pin（dashboard 1.9.14 / SDK 2.20）。
- **配套**：`data/custom_prompts/zh-CN/maisaka_replyer.prompt` 第 12 行对象名已对准新通道（`当前想法`/reply_reference）。
- **风险**：`reply_reference` 必填——planner 若不填，`reply()` 被拒。若线上出现 reply 失败，需在 `maisaka_chat.prompt` 明确要求 planner 填写该参数。
- **启动**：由用户手动重启（本轮未动进程）。

## 2026-11-14 sync 记录

- 上游 174 commits（1.3.16→1.4.4，MaiCore 1.4.4，Dashboard 1.10.4.dev20261114600，SDK 2.22.1）
- 冲突 9 文件：
  - `AGENTS.md` → seren 头部 + 上游压缩规范正文
  - `src/A_memorix/core/utils/fact_deduplication.py` → 保 `temperature=None`（§37 同语义：新模型普遍锁定温度）；**上游已删 `_dedup_response_format` 助手与 `response_format` 参数，同步移除调用**
  - `src/llm_models/model_client/openai_client.py` → 保 §7/§8 `_normalize_message_role_sequence`；`_convert_assistant_item_group` 采用上游 `reasoning_scope` 新签名
  - `src/maisaka/builtin_tool/context.py` → import 合并：`import re` + `b64decode` + 上游 `asdict`
  - `src/maisaka/builtin_tool/reply.py` → take upstream import `InternalContextMessage`（§16 thought 清洗仍自动合入保留）
  - `src/maisaka/context/compaction.py` → 保 §36 容错解析（`_strip_code_fence`/`_escape_stray_quotes`/`_parse_conversation_state`）；结构跟上游拆出 `_generate_compaction_summary` + `build_context_summary` 重试语义；**删 `max_summary_chars` 孤儿校验**（配置项在 2026-11-04 合并时已丢失，HEAD 本来就 NameError 潜在态）
  - `src/maisaka/reasoning_engine.py` → import 合并 `json` + `re`；§21 工具意图检测保留（`_tool_intent_retry_count`、`PLANNER_TOOL_HINT`）
  - `src/plugin_runtime/component_query.py` → 结构跟上游（`legacy_action` flag 取代 `entry.invoke_method` 特判）；保 §24 schema 校验 + `protected_context_fields`；`entry` 改为可选 kwarg（legacy 调用点不传），测试调用同步更新
  - `src/plugin_runtime/host/supervisor.py` → §31 `stdout=PIPE` + `[runner-stdout]` 保留，并入上游 `python_environment(env)`
- 自动合入保留：§12 AT 正则、§25 `busy_timeout`、§27 `llm.generate_for_image`、§2 东雪莲 fallback、§30 真实聊天表达回退（`expression_selector` 的 `reply_message`/`chat_history` 参数链自动合入）、A_Memorix `disable_dimension_control`、planner_messages `(@了你)` 前缀、heartflow `is_mentioned_bot`
- 测试跟进：`test_merged_wait`/`test_lightweight_private`/`test_planner_action_judge`/`test_wait_message_policy` 补 `anchor_message`/`state`；`test_component_query_tool_context` 改 `entry=` kwarg；`test_context_preparation_status` 断言放宽容纳身份提醒注入；删除 `test_reply_tool_fact_only_isolation.py`、`test_replyer_reference_info_assembly.py`（§30/§33 已退役）
- 结果：`pytests/maisaka + pytests/plugin_runtime` → **804 passed / 10 failed**（5 项上游基线：clipboard×2、platform_scope×3；2 项 image_memory 配置关闭；2 项 super_creative ru/fr 对照 live custom prompt 行数差异）
- Dashboard：官方 wheel `1.10.4.dev20261114600` 已发布，直接重装，未本地 build。`uv sync --inexact --frozen` 补 qrcode/pycryptodome/rlottie-python 等新依赖。
- 备份分支 `backup/pre-sync-20261114-1654`。合并后用户自行重启。

## 表情语义标签 JSON 尾部围栏兼容（2026-11-14）
- `079dcf7b5`：仅表情语义回填入口兼容完整 JSON 后孤立的结束代码围栏；仍严格校验 JSON 和标签，未改通用解析器。
- 离线测试 `pytests/image_sys_test/test_emoji_semantic_json.py` 与 `pytests/maisaka/test_emoji_attachment.py`：19 passed；模拟模型响应，未调用真实模型。
- 未重启 MaiBot；宿主变更须用户自行重启后生效。此记录留给父代理统一提交。

## 2026-11-14 插件关停预算与诊断修复

- 59b434f18、207e8cc76：插件关停阶段 25 秒，正常关机 Runner shutdown RPC 18 秒，预留退出与强制回收时间；Worker 总预算 75 秒，宿主另留 15 秒。
- 异常进程组日志仅记录 PID 和进程名，不记录命令行参数，避免泄露凭据；残留进程具体身份仍待下次关机验证。
- 离线回归：表情解析、附件、关停预算和 Runner 关停共 24 项通过；未启停 MaiBot。


## 2026-11-15 上游同步：dev → seren（1.4.4 → 1.4.6，61 commits）

- 合并提交 `3ae81a457`。范围：轻量私聊移除（独立私聊 Planner 模板）、Prompt 按模块重组目录（`prompts/<lang>/instructions/{agent,desktop_pet,memory,...}/`）、表情包语义选择加权抽样+使用冷却、回复后处理括号清理可配置（`response_post_process.remove_bracket_content`）、聊天日程与主人桌宠待办工具、插件市场修复、宿主实例目录初始化前置、Dashboard 1.10.5。
- 冲突 4 项（2 内容 + 2 modify/delete）：
  - `src/chat/utils/utils.py` → 保 §媒体占位符剥离（上游无此特性）；括号清理改为跟上游的 `remove_bracket_content` 配置开关
  - `src/emoji_system/semantic_match.py` → import 合并：`random`（上游加权抽样）+ `re`（§表情 JSON 尾部围栏兼容，两特性共存互不冲突）
  - `pytests/maisaka/test_lightweight_private.py`、`test_planner_action_judge.py` → 随上游删除（轻量私聊模块已移除，测试失去意义）
- 自动合入保留：全部 § 特性未受影响；表情围栏兼容与上游加权抽样功能正交
- 测试：`pytests/maisaka + pytests/plugin_runtime` → **683 passed / 7 failed / 50 errors**，全部归因上游基线（origin/dev worktree 对照同挂）：market_capabilities 50 errors（测试 monkeypatch `documents.get_instance_root` 但上游模块已无该属性，上游自身测试残缺）、platform_scope×3、clipboard×2、super_creative ru/fr×2（live custom prompt 差异，非合并引入）
- Dashboard：官方 `maibot-dashboard==1.10.5` wheel 已装（`--no-deps` 保持 frozen 环境）；`uv sync --inexact --frozen` 升级本地 maibot 1.4.4→1.4.6
- 热重载兼容：`host/model_catalog.toml` 的 gpt-6-luna `send_temperature=false` 修复不受合并影响（宿主配置非仓库文件）
- 用户自行重启生效；重启前运行中实例仍为旧代码。


## 2026-12-05 上游同步：dev → seren（1.4.6 → 1.4.9，134 commits）

- 上游目标 `dc300ae09`；备份分支 `backup/pre-sync-20261205-130011`。未重启，用户自行重启后生效。
- 冲突：英文/日文表情替换模板遵循上游注册协议；两份旧 replyer 模板随上游移除；`test_context_preparation_status.py` 同时保留身份提醒及上游工具目录断言。
- `image_manager.py`：采用上游识图架构及配置异常，保留 §37 拒识文案清洗；`semantic_match.py`：保留表情 JSON 尾围栏兼容，使用上游严格识别模型和不覆盖写入。
- `maisaka_generator_base.py`：采用上游 prompt mixin 架构，保留 §2 东雪莲 fallback；`reply.py`：上游语音/@ 扩展 + §38 工具结果名称/链接/可信度要求 + thought 清洗，不复活旧隔离通道。
- `reasoning_engine.py`：采用上游异步黑话刷新，保留身份提醒与 §21 工具意图重试；既有定制另用静态检查和离线回归核查。
- 离线验证：过滤已知上游测试问题后 932 passed / 3 failed；3 项与上游原版同样缺宿主运行上下文。另桌宠 clipboard 2 项 Linux 失败，插件市场 50 项夹具错误，均用等环境上游工作树复现。禁止真实模型调用。
- 合并前生产树有两处未提交修改：表达选择数量上限保留；chat_loop 对空工具列表的兼容补丁由上游逐项 `map(normalize_tool_option, all_tools)` 替代，空列表不再调用可返回 None 的批处理方法。原始改动留存 stash。
- 后续 ACP 定制与上游 PR 范围见 §39。

## 2026-12-06 上游同步：dev → seren（1.4.9 后增量 19 commits，dc300ae09 → 755965bd5）

- 上游目标 `755965bd5`；备份分支 `backup/pre-sync-20261206-105234`。未重启，用户自行重启后生效。
- 冲突：0 项文本冲突，9 个定制文件自动合并并逐项核验无损：
  - `maisaka_generator_base.py`：保留 §2 `你是东雪莲。` 兜底，并入上游回复意图槽位接线。
  - `reply.py` + `context.py`：采用上游可选 `reply_intent` 槽位、`attach_pic` 说明与 `attach_emoji` JSON 串解包；完整保留 §38 `chat_anlyze` 可信来源约束、§16 `<thought>`/`[::thought]::` 清洗与 §12 `AT_MARKER_PATTERN`。
  - `reasoning_engine.py`：采用上游重复工具调用熔断与 `tool_search` 可选顶层注入，完整保留 §21 `PLANNER_TOOL_HINT` 工具意图重试、身份提醒与 §24 `anchor_message`。
  - `openai_client.py`、`semantic_match.py`、`plugin_runtime/capabilities/core.py`、`official_configs.py`、`test_context_preparation_status.py`：分别保留 §7/§8 role 序列规范化、表情 JSON 尾围栏兼容、§27 `_cap_llm_generate_for_image` 与身份提醒测试兼容。
  - `src/agent/` 与 `chat_loop_service.py`（§39 ACP 定制）上游未改动，完整保留。
- 依赖与前端：安装官方 `maibot-dashboard==1.10.9.dev20261205628` wheel（`--no-deps` 不触碰插件依赖）并刷新本地可编辑包元数据。
- 离线验证：`ruff F821` 0 错误；断网门禁下上游新增/变更测试 + SEREN 回归 + ACP P0–P3 回归共 **287 passed**。生产树既有 `maisaka_expression_selector.py` 未提交修改原样保留。

## 2026-12-07 上游同步：dev → seren（1.4.9 → 1.4.10，78 commits，755965bd5 → 5977b20b3）

- 上游目标 `5977b20b3`（v1.4.10 + WebUI 1.10.10）；备份分支 `backup/pre-sync-20261207-221645`。未重启，用户自行重启（`screen -r mai`）后生效。
- 冲突 7 项全部无损双向合入：
  - `src/common/database/database.py`：保留 §25 `busy_timeout=30000`，并入上游 `cache_size=-16000`、`temp_store=MEMORY`、`mmap_size=268435456` 性能 PRAGMA。
  - `src/maisaka/memory/heuristic_injector.py`：同时保留 §11 `get_session_reference` 与上游 `evict`。
  - `src/maisaka/reasoning_engine.py`：同时保留 `_context_has_bot_self_message` / §24 `anchor_message` 与上游 `_refresh_jargon_reference_message(selected_history)` 及 `planner_response` 类型收窄。
  - `src/agent/mcp_server.py`：保留 §39 `_EmbeddedMCPServer` 并采用上游局部 `server`/`task` 赋值。
  - `src/agent/acp_agent.py`：完整保留 §39 `per_chat` 会话隔离、LRU 淘汰、`hybrid` 回传、单轮超时、双向 `resource_link` 文件传输，并入上游 `image` 块处理、`stream_key` 流式合盘、`history.flush()`、`connection is None` 守卫与上下文项类型收窄；配套修正 `pytests/test_agent_host_reply.py` 桩函数透传 `stream_key`。
  - `pytests/maisaka/test_merged_wait.py`、`test_wait_message_policy.py`：保留 `anchor_message` 传参并并入上游 Pyright `cast(...)` 标注。
- 依赖与前端：安装官方 `maibot-dashboard==1.10.10` wheel（`--reinstall --no-deps`）并刷新本地 `maibot==1.4.10` 元数据。
- 离线验证：`ruff F821` 0 错误；`pytests/maisaka/` + ACP 全套 + `test_database_pragmas` + `plugin_runtime` 共 **422 passed / 0 failed**。生产树既有 `maisaka_expression_selector.py` 未提交修改从 stash 恢复原样保留。
