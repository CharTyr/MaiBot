# Seren 分支改动备忘录

本分支基于上游 `origin/dev` 维护，用于保存 **seren 真正需要长期保留的本地定制**。原则上通过定期 `git merge origin/dev` 与上游保持同步。

从 2026-05-04 开始，`seren` 已做过一次“瘦身”整理：
- `dashboard/` 相关改动不再作为本地定制保留，默认直接跟随上游
- `src/config/*`、`src/webui/*`、`src/emoji_system/emoji_manager.py`、`uv.lock` 也默认优先跟随上游
- `seren` 只保留与回复策略、prompt 风格、plugin runtime 传参等直接相关的核心差异

从 2026-05-06 起，`@/提及必回` 不再作为 seren 本地定制保留，相关实现默认跟随 `origin/dev`。

当前检查结论：seren 已撤掉自己额外加在心流入口、planner 前缀和 reasoning engine Timing Gate 前置判断里的 @/提及必回链路；但 `origin/dev` 本身在 `src/maisaka/runtime.py` 仍保留一套 @/提及触发 `_force_next_timing_continue` 的逻辑。也就是说：这部分行为目前不是 seren 本地差异，而是跟随上游的现状。如果以后要“彻底取消 @ 必回/提及必回”，需要单独评估并处理 `src/maisaka/runtime.py` 里的上游逻辑，而不是在 rebase 时把旧 seren 三处定制恢复回来。

这份文档的目标不是列出所有 diff，而是说明：
- 为什么这些本地定制存在
- 它们分别影响什么行为
- 以后和上游同步时，遇到冲突应该优先保留什么

---

## 1. Prompt 群友化改写

### 目标

让 Maisaka/Replyer 的整体语气更像真实群聊参与者，而不是高高在上的问答助手。

### 改动文件

- `prompts/zh-CN/maisaka_chat.prompt`
- `prompts/en-US/maisaka_chat.prompt`
- `prompts/ja-JP/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_chat_focus.prompt`
- `prompts/en-US/maisaka_chat_focus.prompt`
- `prompts/ja-JP/maisaka_chat_focus.prompt`
- `prompts/zh-CN/maisaka_timing_gate.prompt`
- `prompts/zh-CN/maisaka_replyer.prompt`

> 注：上游已删除 `maisaka_chat_merged_timing.prompt`，Focus 模式改用 `maisaka_chat_focus.prompt`；seren 在 chat / focus 两套模板中均保留身份锚定与群友化语气。

### 具体改动

- 把“用户”重写成“群友”语境
- 把模型自我定位改得更贴近“参与群聊的人”而不是“旁观服务者”
- 把分析规则从“主要等别人叫你”改成“像真实群友一样有选择地主动参与”
- timing gate prompt 在兼容上游格式要求的同时，保留 seren 的群聊参与感
- replyer 提示词也配合本地人格方向做了微调

### 行为影响

这组改动决定的不是功能开关，而是输出风格：
- 更像群友，不像客服
- 更容易主动接话
- 对聊天节奏的理解更偏群聊而不是单轮问答

### 冲突处理原则

prompt 文件是高冲突区。
以后 rebase 时建议：
- 先保留上游新增的结构、格式要求、工具输出要求
- 再把 seren 的语气、角色视角、群友化表达重新嵌回去
- 不要只保一边，通常要人工合并两套意图

简单说：
- **格式约束优先跟上游**
- **聊天人格与群友化风格优先保 seren**

---

## 2. Replyer 调整

### 目标

给 replyer 一个更符合 seren 本地使用场景的人格兜底，而不是回退到上游默认助手口吻。

### 改动文件

- `src/chat/replyer/maisaka_generator_base.py`
- `pytests/test_maisaka_monitor_protocol.py`

### 具体改动

- 在 `src/chat/replyer/maisaka_generator_base.py` 中：
  - 当人格提示构建失败时，不再 fallback 到“你的名字是麦麦。是人类。”
  - 改为 fallback 到：`你是东雪莲。`

- 在 `pytests/test_maisaka_monitor_protocol.py` 中：
  - 新增测试，明确锁定这个 fallback 行为
  - 避免未来同步时被上游默认值无意覆盖回去

### 行为影响

只有在“人格提示构建失败”这种兜底路径上才会生效。
平时不一定能感知到，但一旦走兜底：
- seren 会保持自己的本地人格设定
- 而不是突然退化成上游默认助手风格

### 冲突处理原则

这里的核心不是实现方式，而是 fallback 结果。
以后如果冲突：
- **优先保留 fallback 到 `你是东雪莲。` 这个行为目标**
- 配套测试最好一起保留
- 如果上游以后重构了 replyer 基类，也要把这个兜底语义迁过去，而不是简单丢掉

---

## 3. Plugin Runtime：配置快照文件传输（已退役）

> **状态：已退役（2026-05-21，commit `a7d73b0b`）**
>
> 原问题：Host 通过环境变量传递大 JSON 配置快照给 Runner，可能超出 OS 环境变量长度限制。
> seren 修复：改为写临时文件 + 传文件路径。
> 退役原因：上游 `371eb5c0` 发现 Runner 根本不需要配置快照（通过 RPC 按需获取），直接移除了传递机制。seren 的 Runner 侧也确认读取后丢弃数据（`_ = ...`），属于无效代码。已移除相关逻辑，与上游对齐。
---

## 4. 当前建议保留的本地定制范围（已迁移至第 15 节）

> 此节内容已过时，最新版本见第 15 节。

---

## 5. 明确不再作为本地定制保留的范围

从 2026-05-04 起，下列内容默认视为“跟上游走”，除非以后有非常明确的本地需求：

- `dashboard/`
- `src/config/*`
- `src/webui/*`
- `src/emoji_system/emoji_manager.py`
- `src/chat/heart_flow/heartflow_message_processor.py` 中的 @/提及必回本体检测逻辑
- `src/maisaka/context/planner_messages.py` 中的 @/提及前缀标记逻辑
- `src/maisaka/reasoning_engine.py` 中的 @/提及跳过 Timing Gate 逻辑
- `src/maisaka/runtime.py` 中的 @/提及强制 Timing Gate continue 逻辑当前跟随 `origin/dev`，不作为 seren 本地定制维护
- `uv.lock`

### 原因

这些区域：
- 上游改动频率高
- 冲突密度高
- 很多差异并不直接服务 seren 的核心目标
- 长期背着本地分叉成本太高

如果未来再次想改这些区域，建议先问自己两件事：
1. 这是不是 seren 必须长期保留的行为差异？
2. 这是不是更适合直接向上游靠拢而不是本地分叉？

---

## 同步上游的方法

使用 merge 保持与上游同步：

```bash
git fetch origin dev
git merge origin/dev --no-edit
```

如遇冲突，解决后继续：

```bash
# 编辑冲突文件，解决冲突标记
git add <冲突文件>
git commit --no-edit
```

冲突处理原则：
- prompt 文件：采用上游格式与工具说明，再把 seren 身份锚定、群友化风格嵌回去
- `maisaka_chat_focus.prompt`：与 `maisaka_chat.prompt` 同样保留 seren 的【参考信息】/【身份锚定】结构
- runtime 拆包后：bot 前缀与身份锚定逻辑在 `src/maisaka/context/`、`src/maisaka/display/` 下，不要按旧路径 `planner_message_utils.py` 恢复
- 其他文件：默认采用上游版本，除非涉及本文档列出的核心定制

---

## 冲突高发文件

后续同步时，优先留意这些文件：

- `prompts/zh-CN/`、`prompts/en-US/`、`prompts/ja-JP/` 下的 `maisaka_chat*.prompt`
- `src/chat/replyer/maisaka_generator_base.py`
- `src/maisaka/builtin_tool/reply.py`
- `src/maisaka/context/planner_messages.py`
- `src/maisaka/reasoning_engine.py`
- `src/maisaka/memory/heuristic_injector.py`

这些文件既是 seren 核心定制所在，也是上游有概率继续演进的区域。

---

## 维护建议

如果以后继续维护 seren，建议遵循这条顺序：

1. 先 `git fetch origin dev`
2. 再 `git merge origin/dev --no-edit`
3. 冲突时优先处理本文档列出的高风险文件
4. merge 完成后，检查 diff 是否仍只集中在“当前建议保留的本地定制范围”
5. 如果 diff 又扩散到 `dashboard/config/webui/uv.lock` 这类区域，优先判断是不是无意带回了不想保留的本地分叉

一句话概括：
**seren 应该是一个小而明确的本地定制分支，而不是一个长期背离上游的大杂烩分支。**

---

## 6. 已知运维问题：内存与数据库

### 内存 OOM 问题（已修复）

**问题描述：** `StatisticOutputTask` 原先会把全部 `llm_usage` 和 `mai_messages` 的完整 ORM 对象加载到 Python 内存做聚合。当数据量增长后（10 万+ 行），加上 Messages 表的 `raw_content` 二进制字段和 `_refresh_all_time_duration_stats` 的重复全量加载，峰值内存可达数 GB，最终触发 OOM Kill。

**修复状态（2026-05-15）：** 上游 `cb5ed151` 和 seren 本地 `cf809b45` 分别修复了此问题的不同部分，当前两者共存互补：

- **上游修复（已合并）：** 新建 `statistics_aggregation_service.py`，用预聚合表 + 数据库迁移 v8→v9 解决了消息计数（`fetch_message_count_by_chat_since`）和工具记录计数（`count_tool_records_since`）的内存问题
- **seren 本地修复（仍保留）：** 上游未改动 `fetch_model_usage_since` 的加载方式，seren 的 column-based select 和 `fetch_model_usage_duration_aggregates` SQL 聚合仍然有效避免了 model usage 路径的重复全量加载

**seren 本地保留的改动：**
- `src/services/statistics_service.py`：`fetch_model_usage_since` 保留 column-based select（不加载完整 ORM）；`fetch_messages_since` 和 `fetch_tool_records_since` 也保留 column-based select 字典返回（上游 2026-05-30 改为返回完整 ORM 对象，但 seren 的 `statistic.py` 依赖字典格式）；新增 `fetch_model_usage_duration_aggregates` SQL 端聚合
- `src/chat/utils/statistic.py`：`_refresh_all_time_duration_stats` 使用 SQL 端聚合

**效果：** 峰值内存从 ~4.3GB（OOM Kill）降至 ~222MB。

**日常维护建议：** 如果 legacy 表（`__legacy_v1_llm_usage` 等）数据量过大导致数据库文件膨胀，可定期清理：

```bash
cd /root/seren/rdev-Maibot && .venv/bin/python3 -c "
import sqlite3
from datetime import datetime, timedelta
conn = sqlite3.connect('data/MaiBot.db')
cutoff = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')
for table in ['llm_usage', 'mai_messages', 'tool_records']:
    conn.execute(f'DELETE FROM {table} WHERE timestamp < ?', (cutoff,))
conn.commit()
conn.execute('VACUUM')
conn.close()
"
```

**冲突处理原则：** 如果上游以后也把 `fetch_model_usage_since` 改为从聚合表读取或改为 column-based select，则 seren 本地的对应改动可以退役，直接跟上游走。在此之前保留 seren 的轻量查询优化。

---

## 7. 消息角色序列规范化（tool -> user 修复）

### 问题描述

部分模型（Mistral、MiniMax 等）要求 `tool` 角色消息之后必须紧跟 `assistant` 角色消息，不允许直接跟 `user` 消息。但 Maisaka 的上下文历史在 Timing Gate 执行 `no_action` 后，新用户消息会直接追加在 `tool result` 之后，形成 `tool -> user` 的非法序列，导致这些模型返回 400 错误。

### 修复方式

在 `src/llm_models/model_client/openai_client.py` 中新增 `_normalize_message_role_sequence` 函数，在 `_convert_messages` 返回前对消息序列做规范化：当检测到 `tool -> user` 的非法序列时，中间插入一条 `{"role": "assistant", "content": "..."}` 过渡消息。

### 改动文件

- `src/llm_models/model_client/openai_client.py`

### 行为影响

- 对所有模型统一生效，不区分模型类型
- 经验证，插入的 `"..."` 过渡消息不会影响 planner/timing gate 的推理判断（LLM 完全忽略该消息）
- 修复后 Mistral 从 0% 成功率恢复到正常工作，决策分布与其他模型一致

### 冲突处理原则

这是一个通用的兼容性修复，建议向上游提交。如果上游采纳则 seren 本地改动可退役。

---

## 8. 兼容 tool_call 响应缺少 type 字段

### 问题描述

Mistral 等模型返回的 `tool_calls` 结构中可能省略 `type` 字段（OpenAI 标准格式要求 `"type": "function"`）。SDK 解析后该字段为 `None`，原代码 `if tool_call.type != "function"` 会将其视为不支持的类型并抛出 `RespParseException`，导致请求被标记为解析失败并触发重试耗尽。

### 修复方式

将判断条件改为 `if tool_call.type not in (None, "function")`，仅在 `type` 明确为非 `function` 值时才拒绝，缺失字段视为默认 `function`。

### 改动文件

- `src/llm_models/model_client/openai_client.py`

### 行为影响

- 仅影响非流式响应解析路径（流式路径不检查 type）
- 对返回标准 `"type": "function"` 的模型无任何变化
- 修复后 Mistral 的 `no_action` 等工具调用能正常解析

### 冲突处理原则

同第 7 节，建议向上游提交。

---

## 9. Planner 消息前缀：Bot 自身发言标记

### 问题描述

Bot 自己的消息和其他群友的消息在 LLM 看来格式完全一样（都是 `role=user`，前缀格式 `<message msg_id="xxx" time="xx:xx:xx" user="东雪莲">`），LLM 只能通过 `user` 字段的名字来区分。在激烈对话场景中（如回怼模式），LLM 容易混淆自己和他人的消息边界，选择自己的消息作为 reply 目标，导致"复读"问题（bot 回复自己的消息）。

### 修复方式

在 `build_planner_prefix` 中新增 `is_bot_message` 参数，当消息来自 bot 自身时，在前缀后追加 `(你的发言)\n` 标记（与已有的 `(@了你)` / `(提及了你)` 标记风格一致）。所有 bot 消息进入 planner 历史的路径均已覆盖。

修复后 bot 自己的消息在 LLM 看来变为：
```
<message msg_id="360929066" time="23:52:56" user="东雪莲">
(你的发言)
别在这发罕见
```

### 改动文件

- `src/maisaka/context/planner_messages.py`：`build_planner_prefix` 新增 `is_bot_message` 参数；`build_planner_user_prefix_from_session_message` 通过 `is_bot_self` 自动检测；`build_session_backed_text_message` 透传参数
- `src/maisaka/runtime.py`：`append_sent_message_to_chat_history` 传入 `is_bot_message=True`
- `src/maisaka/builtin_tool/context.py`：`append_guided_reply_to_chat_history`、`append_sent_message_to_chat_history`、`append_sent_emoji_to_chat_history` 均传入 `is_bot_message=True` 与 `chat_id`

### 行为影响

- 不阻止 bot 回复自己的消息（设计上仍允许自我补充），只是让 LLM 更容易区分哪些是自己说的
- 对所有平台统一生效
- 不影响 replyer 生成内容，只影响 planner/analyser 的上下文感知

### 冲突处理原则

这是一个通用的改进，建议向上游提交。如果上游采纳则 seren 本地改动可退役。

---

## 10. Planner 身份锚定修复（2026-05-27）

### 问题描述

Planner 在特定条件下（上下文窗口中没有 bot 自身消息、活跃群成员被 @ 等）会将自己误认为某个真实群成员（如"低运动藻类"），而不是配置的 bot 人格（"东雪莲"）。根本原因是 prompt 中身份描述不够强、消息前缀缺少 bot_name 标识、且无动态身份提醒机制。

### 修复方式（三层加固）

1. **Prompt 身份锚定**：在所有 6 个 planner prompt 模板（zh-CN/en-US/ja-JP × chat/focus）中新增【身份锚定】/[Identity Anchor]/【身分固定】段落，明确声明"你是 {bot_name}"并列出禁止行为
2. **消息前缀增强**：`build_planner_prefix` 新增 `bot_name` 参数，bot 自身消息添加 `role="bot_self"` XML 属性和 `(你的发言 - {bot_name})` 标签
3. **动态身份提醒**：在 `reasoning_engine.py` 中新增 `_context_has_bot_self_message()` 检测，当上下文窗口中完全没有 bot 消息时，在 injected user messages 中注入身份提醒

### 改动文件

- `prompts/zh-CN/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_chat_focus.prompt`
- `prompts/en-US/maisaka_chat.prompt`
- `prompts/en-US/maisaka_chat_focus.prompt`
- `prompts/ja-JP/maisaka_chat.prompt`
- `prompts/ja-JP/maisaka_chat_focus.prompt`
- `src/maisaka/context/planner_messages.py`
- `src/maisaka/builtin_tool/context.py`
- `src/maisaka/runtime.py`
- `src/maisaka/reasoning_engine.py`

### 行为影响

- 正常情况下 LLM 已经能正确识别身份，此修复主要防止边缘场景下的身份混淆
- 不影响 replyer 行为，仅影响 planner/analyser 的自我认知
- 动态身份提醒仅在上下文无 bot 消息时触发，不会增加正常场景的 token 消耗

### 冲突处理原则

- prompt 文件中的【身份锚定】段落应始终保留；focus 模板同样保留与 chat 一致的【参考信息】块
- `context/planner_messages.py` 的 `bot_name` 参数和 `role="bot_self"` 属性是通用改进，建议向上游提交
- `reasoning_engine.py` 的动态身份提醒是 seren 特有的防护层，上游可能不需要

---

## 11. Planner Reasoning 传递开关 & 事实性信息自动提取（2026-05-27）

### 目标

解决 planner 无法可靠区分策略引导与事实信息的问题。当开关关闭时，replyer 仍能收到工具查询的事实性信息，但不会收到 planner 的策略性引导文本。

### 改动文件

- `src/config/official_configs.py`：`enable_planner_reasoning_to_replyer` 配置项（默认 False）
- `src/maisaka/builtin_tool/reply.py`：
  - 新增 `_FACTUAL_TOOL_NAMES` 信息类工具白名单（query_memory、query_jargon、query_person_profile、web_search、search_web）
  - 新增 `_extract_factual_tool_results()` 函数，从聊天历史尾部自动提取信息类工具的原始返回结果
  - `handle_tool()` 根据开关决定传递给 replyer 的内容
- `src/chat/replyer/maisaka_generator_base.py`：保留 `reference_info` 参数，写入 replyer 的【回复信息参考】
- `src/maisaka/memory/heuristic_injector.py`：保留 `merge_reference_for_replyer()`，把启发式记忆参考合并进 replyer

### 行为影响

- 开关关闭（默认）：
  - `reply_reason` 清空，不传 planner 推理文本给 replyer
  - `reference_info` 替换为从历史中自动提取的事实性工具结果，再合并启发式记忆参考
  - 不再读取 reply 工具参数里的 legacy `reference_info`（上游已移除该参数）
  - 监控日志仍记录原始 planner reasoning，不影响调试
- 开关开启：planner 推理原样作为 `reply_reason` 传递；`reference_info` 仍仅承载事实性/启发式参考，不含 legacy 工具参数
- WebUI 中可通过高级设置切换

### 设计决策

不依赖 planner 自觉区分事实与策略，而是在代码层面从 Maisaka 聊天历史中提取信息类工具的原始返回结果，彻底过滤策略引导。

### 冲突处理原则

这是一个功能增强，如果上游不采纳则作为 seren 本地定制保留。配置项和 reply.py 的改动应一起维护。

---

## 12. Replyer 后处理修复（2026-05-21）

### 改动文件

- `src/maisaka/builtin_tool/context.py`
- `src/chat/utils/utils.py`

### 具体改动

1. **at 标记正则兼容**：`AT_MARKER_PATTERN` 从 `at\[([^\]\s]+)\]` 改为 `at\[(?:msg_id:)?([^\]\s]+)\]`，兼容部分模型（nemotron、deepseek-v4-flash）生成的 `at[msg_id:1820730963]` 格式
2. **媒体占位符过滤**：在 `process_llm_response` 中新增对 `[Image]`、`[图片]`、`[语音]`、`[视频]` 等模型幻觉标记的过滤，避免原样发送给用户

### 行为影响

- 修复了 replyer 模型生成 `at[msg_id:xxx]` 格式时 at 解析失败、标记被原样发出的问题
- 修复了 replyer 模型幻觉生成 `[Image]` 等文本被当作普通消息发出的问题

---

## 13. 自制插件清单

以下插件为本地开发/维护，不来自第三方仓库：

| 插件目录 | 名称 | 说明 |
|---------|------|------|
| `plugins/hltv_plugin/` | CS2 HLTV 电竞信息插件 | 开箱即用的 CS2 数据查询，支持比赛/战队/选手/实时比分，8 个 Tool 组件 |
| `plugins/simple-wiki/` | Simple Wiki | 通用 wiki 查询工具，支持多数据源条目检索 |
| `plugins/file_crud_plugin/` | 文件 CRUD 工具插件 | 为 data 与 plugins/data 内的文档提供受限的列出/读取/写入/删除工具 |
| `plugins/MaiAgent/` | MaiAgent | Agent Skills 插件，基于 ReAct 多轮执行的动态 Tool 扩展 |
| `plugins/tts_voice_plugin/` | 统一 TTS 语音合成插件 | 整合多种后端引擎的语音合成 |
| `plugins/hello_world_plugin/` | Hello World 示例插件 | SDK 示例 |

以下插件来自第三方仓库（有独立 .git）：

| 插件目录 | 来源 |
|---------|------|
| `plugins/CharTyr_MaiBot_LLM2pic/` | github.com/CharTyr/MaiBot_LLM2pic |
| `plugins/better_expression/` | github.com/CharTyr/MaiBot-Better-Expression |
| `plugins/skill_loader/` | github.com/CharTyr/Mai-Skill-Loader |
| `plugins/MaiBot-Napcat-Adapter/` | github.com/Mai-with-u/MaiBot-Napcat-Adapter |
| `plugins/XXXxx7258_google_search_plugin/` | github.com/XXXxx7258/google_search_plugin |
| `plugins/internetsb_maizone/` | github.com/internetsb/Maizone |
| `plugins/sengokucola_self-identity-plugin/` | github.com/SengokuCola/self_identity_plugin |

---

## 14. 近期上游合并的重要功能（2026-05-06 ~ 2026-05-30）

以下为通过 `git merge origin/dev` 合入的上游改动中值得关注的部分：

- **Timing Gate 平滑 + no_reply/wait 合并**：timing gate 不再区分 no_reply 和 wait，统一为 no_action
- **用户自定义 prompt 支持**：`data/custom_prompts/` 目录可覆盖内置 prompt 模板
- **表情包系统优化**：自动审核结果持久化、注册/维护流程修复、过大图片压缩或丢弃
- **人物画像修复**：修复画像混入聊天摘要与机器人输出事实的问题
- **MCP SSE 支持**：新增 SSE 传输方式
- **WebUI 改进**：配置名中文翻译、交互优化、统计逻辑优化、启动时自动检查更新
- **图片处理链路修复**：非多模态模式下图片正确识别、待识别图片内容保持为空、折叠工具历史中保留媒体消息
- **全局配置快照改为文件传输**：上游也采纳了类似方案（`371eb5c0`），seren 第 3 节的本地定制可能已与上游等价
- **Runtime 属性 property 化（2026-05-27 合并）**：`_max_context_size`、`_enable_expression_learning`、`_enable_jargon_learning` 等从实例属性改为 `@property`，实时从配置读取；移除了 `_enable_expression_use`、`_enable_jargon_use`
- **Replyer 基类重构**：`_personality_prompt` 从实例属性改为 `_build_personality_prompt()` 方法；`MaisakaReplyGenerator` 构造新增 `replyer_mode` 参数
- **ReplyEffectTracker 引入**：回复效果追踪器，用于评估回复质量
- **消息组件模型化**：`SessionBackedMessage.raw_message` 从任意对象改为 `MessageSequence` 类型
- **统计遥测系统（2026-05-30 合并）**：新增 `telemetry_stats_service.py`，统计 prompt cache 命中用量；`fetch_model_usage_since` 新增 `prompt_cache_enabled/hit/miss_tokens` 字段
- **Replyer 格式化输出（2026-05-30 合并）**：支持 `<text>`/`<at>`/`<emoji>`/`<image>` XML 标签格式化输出片段；`context.py` 新增格式化回复解析正则
- **Dashboard / WebUI 大幅优化（2026-05-30 合并）**：加载指示组件、首页快捷入口与统计视图、日志查看器重构、推理过程工作区整合、动态发言频率可视化编辑
- **插件管理增强（2026-05-30 合并）**：无 Git 插件重装式更新、仅评论插件评价、Pm 命令功能丰富、插件统计汇总代理接口
- **Timing Gate prompt 模板化（2026-05-30 合并）**：wait 规则改用 `{timing_gate_wait_rule}` 模板变量注入，不再硬编码
- **Maisaka 重启上下文优化（2026-05-30 合并）**：降低重启上下文回灌量、恢复短期上下文、保留 voice messages
- **LLM 请求快照回放脚本**：新增开发调试用脚本
- **max token 默认值提升到 4096**
- **rc3 版本配置更新**

### 2026-06-05 合并（`fab3a21e`）

- **Maisaka runtime 拆包**：`context/`、`memory/`、`focus/`、`display/`、`visual/`、`monitor/` 等子包；旧路径如 `context_messages.py`、`planner_message_utils.py`、`monitor_events.py` 已迁移
- **Focus 模式**：跨群关注、`switch_chat` / `fetch_histroy` 工具；Planner 模板由 `maisaka_chat_merged_timing` 改为 `maisaka_chat_focus`
- **上游移除 `reference_info` 工具参数**：reply hook 与 replyer 主链路不再依赖 planner 传入 reference_info；seren 在代码层保留 `reference_info` 给 replyer，用于事实性工具结果 + 启发式记忆
- **移除 `{time_block}` prompt 占位**：当前时间改由请求末尾 user 消息注入，seren 已跟随上游去掉
- **空窗补偿修复**：低活跃群「唠叨王」、burst 后空窗补偿/延迟自唤醒失效
- **no_action 退避机制**：降低无效 no_action 次数
- **收藏内容工具**：`save_content` / `browser_content` / `get_content`
- **WebUI / Dashboard 1.3.3**：本地缓存管理、推理过程结构化预览、表达审核优化
- **插件 RPC 默认超时 60s**

---

## 15. 当前建议保留的本地定制范围（更新至 2026-06-05）

截至 2026-06-05，`seren` 相对 `origin/dev` 建议长期保留的差异：

**核心定制（prompt/人格/风格）：**
- `prompts/zh-CN/maisaka_chat.prompt`
- `prompts/en-US/maisaka_chat.prompt`
- `prompts/ja-JP/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_chat_focus.prompt`
- `prompts/en-US/maisaka_chat_focus.prompt`
- `prompts/ja-JP/maisaka_chat_focus.prompt`
- `prompts/zh-CN/maisaka_replyer.prompt`
- `src/chat/replyer/maisaka_generator_base.py`（fallback 人格 + `reference_info` 传递）

> 注：`maisaka_chat_merged_timing.prompt` 已随上游删除；`prompts/zh-CN/maisaka_timing_gate.prompt` 继续跟随上游，不作为 seren 本地定制。

**身份锚定修复（防止 planner 身份混淆）：**
- `prompts/*/maisaka_chat.prompt` 与 `prompts/*/maisaka_chat_focus.prompt`（【身份锚定】/【参考信息】段落）
- `src/maisaka/context/planner_messages.py`（bot_name 参数 + role="bot_self" 属性 + bot 发言标记）
- `src/maisaka/reasoning_engine.py`（动态身份提醒注入）
- `src/maisaka/runtime.py`（bot_name 透传）
- `src/maisaka/builtin_tool/context.py`（bot_name / chat_id 透传 + AT_MARKER_PATTERN 正则兼容）

**功能增强：**
- `src/config/official_configs.py`（`enable_planner_reasoning_to_replyer` 配置项）
- `src/maisaka/builtin_tool/reply.py`（planner reasoning 传递开关 + 事实性工具结果提取）
- `src/maisaka/memory/heuristic_injector.py`（`merge_reference_for_replyer`）

**A_Memorix 本地适配：**
- `src/A_memorix/core/embedding/api_adapter.py`：支持 `extra_params.disable_dimension_control=true`，跳过 dimensions 注入（BGE-M3 等固定维度模型）

**兼容性修复（建议向上游提交）：**
- `src/llm_models/model_client/openai_client.py`（消息角色序列规范化 + tool_call type 兼容）
- `src/chat/utils/utils.py`（媒体占位符过滤 + at 标记正则兼容）

**性能优化（与上游互补）：**
- `src/services/statistics_service.py`（`fetch_messages_since` 和 `fetch_tool_records_since` 保留 column-based select 字典返回；`fetch_model_usage_duration_aggregates` SQL 端聚合；上游改为返回完整 ORM 对象，seren 保留轻量字典格式以配合 `statistic.py` 调用方）
- `src/chat/utils/statistic.py`（SQL 端聚合）

**自制插件：**
- `plugins/hltv_plugin/`
- `plugins/simple-wiki/`
- `plugins/file_crud_plugin/`
- `plugins/MaiAgent/`
- `plugins/tts_voice_plugin/`

**测试：**
- `pytests/test_maisaka_monitor_protocol.py`（seren 本地定制行为的测试覆盖；合并后需同步 `monitor.events`、`display.runtime_mixin` 等新路径）
- `pytests/test_llm2pic_runtime_bridge.py`（LLM2PIC 插件集成测试）

**文档/配置：**
- `SEREN.md`
- `AGENTS.md`

## 16. Replyer Thought 标签清洗（2026-06-08）

### 问题描述

Gemini 2.5 Pro（）在 replyer 路径输出  标签包裹的思考内容。由于 replyer 的 assistant 回复会被原样写回 chat_history，后续模型看到历史中的  示例后会模仿输出，形成正反馈循环。三个不同模型（Gemini 2.5 Pro、Claude Opus 4、Gemini 3.5 Flash）均被污染。

### 根因

1. Gemini 2.5 Pro 配置了  且  默认为 ，thinking 内容以  标签输出在 response_text 中
2. Replyer 后处理没有剥除该标签，thinking 内容原样发送给用户并写入 chat_history
3. 后续模型将历史中的  作为 in-context example 学习

### 修复方式

1. **reply.py 正则清洗**：在  获取后、 前，用正则剥除  标签（含不配对的情况）
2. **Gemini 配置**： 的  加 

### 改动文件

- （正则剥除 thought 标签）
- （ 加 ）

### 冲突处理原则

正则清洗是通用防护，建议向上游提交。如果上游采纳则 seren 本地改动可退役。

## 16. Replyer Thought 标签清洗（2026-06-08）

### 问题描述

Gemini 2.5 Pro（char-gemini-2.5-pro）在 replyer 路径输出 thought 标签包裹的思考内容。由于 replyer 的 assistant 回复会被原样写回 chat_history，后续模型看到历史中的 thought 示例后会模仿输出，形成正反馈循环。三个不同模型（Gemini 2.5 Pro、Claude Opus 4、Gemini 3.5 Flash）均被污染。

### 根因

1. Gemini 2.5 Pro 配置了 thinkingBudget=256 且 include_thoughts 默认为 True，thinking 内容以 thought 标签输出在 response_text 中
2. Replyer 后处理没有剥除该标签，thinking 内容原样发送给用户并写入 chat_history
3. 后续模型将历史中的 thought 标签作为 in-context example 学习

### 修复方式

1. reply.py 正则清洗：在 reply_text 获取后、post_process 前，用正则剥除 thought 标签（含不配对的情况）
2. Gemini 配置：char-gemini-2.5-pro 的 extra_params 加 include_thoughts = false

### 改动文件

- src/maisaka/builtin_tool/reply.py（正则剥除 thought 标签）
- config/model_config.toml（char-gemini-2.5-pro 加 include_thoughts = false）

### 冲突处理原则

正则清洗是通用防护，建议向上游提交。如果上游采纳则 seren 本地改动可退役。
