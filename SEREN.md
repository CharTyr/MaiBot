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

## 2026-06-21 sync 说明

本次 sync 合并上游 133 commits，期间 §9（Planner 消息前缀：Bot 自身发言标记）和 §10（Planner 身份锚定修复）两节描述的本地定制**全部退役**，行为全跟上游走：

- 触发条件由代码层硬编码 `is_bot_message=True` 改为上游的 `is_self_message=source_kind == "guided_reply" and global_config.chat.self_message_special_mark`
- 渲染层由 `role="bot_self"` + `(你的发言 - {bot_name})` 标签改为上游的 `is_self_message="true"` XML 属性
- `bot_config.toml` 显式设 `self_message_special_mark = true`（默认就是 true，但显式启用避免被 upstream 改默认值坑）

**为什么不保留**：上游 `reasoning_engine.py` 路径一直走 `is_self_message`（你 SEREN.md §9 §10 只覆盖了 `build_planner_prefix` 路径），所以你本地存在两套并存——这次退役是为了消除双轨制，统一行为可控。

**影响**：bot 自身消息标记触发条件从「所有 bot 消息」缩窄为「guided_reply 路径 + 配置开关」，emoji 路径不再无条件标身份（仅在配置开启时标）。rendering 风格变轻量，LLM 看到的提示从中文「(你的发言 - 名字)」改为 XML 属性 `is_self_message="true"`。可读性略降但更易上游维护。

### 2026-06-21 之后的上游进度（已由 2026-06-28 sync 合入）

2026-06-21 sync 后至 2026-06-28 前，`origin/dev` 累计前进 **85 commits**（`939ce4f7` → `7eb9fe35`）。其中包含 2026-06-25 检查时记录的 5 个 commit（黑话/emoji/jargon/中期记忆/webui），以及后续长期记忆双池、Maisaka 新控制、WebUI 记忆修正等。**上述内容已于 2026-06-28 全部 merge 进 seren**，当前 `git rev-list HEAD..origin/dev` 应为 0。

## 2026-06-28 sync 说明

- **提交链**：`0f72e3f7`（SEREN 6-25 复核文档 + replyer `reference_info` 接线）→ merge `origin/dev` → `c54b5783`、`ebef3efe`（reply import 去重）→ `3f814522`（删除过时 prompt）
- **合并规模**：约 85 commits，339 文件量级 diff
- **Dashboard**：`dashboard/` 内 `npm ci` + `npm run build`，`dist/` 已复制到 `.venv/lib/python3.13/site-packages/maibot_dashboard/dist/`（合并后需用户自行重启 MaiBot 生效）

### 合入后的主要行为变化（跟随上游）

- **Maisaka 控制**：Planner 主循环以 `_run_planner_request` 为中心；上游已移除旧版 `no_action`/`finish` 编排与 seren 曾维护的 Timing Gate 大块内联逻辑
- **长期记忆（A_Memorix）**：双池迁移默认启用、向量模型指纹校验、记忆修正/模糊修改 API 与 WebUI
- **黑话 / 中期记忆 / 表达**：匹配与学习链路优化（`mid_term.py`、`jargon`、表达选取等）
- **配置**：群聊/私聊提示与引用回复等迁入 `chat.reply_style.*`；新增 `reply_trigger_mode`、no_action 退避等字段

### 本次 merge 冲突处理摘要

| 取向 | 文件 / 内容 |
|------|-------------|
| take upstream | `reasoning_engine.py` 主架构与常量（如 `HISTORY_DEFERRED_TOOL_RESULT_NAMES`）；`official_configs.py` 主体 |
| 嵌回 seren | `official_configs` 插回 `enable_planner_reasoning_to_replyer`；`reply.py` 事实工具 `reference_info` + thought 清洗 + `reply_style.enable_reply_quote`；`context.py` 格式化回复与 `at[msg_id:…]` 正则；`reasoning_engine` 保留 `_context_has_bot_self_message` 与【身份提醒】注入 |
| 自动 merge 保留 | `maisaka_generator_base`：东雪莲 fallback、`reference_info` 进 `_build_final_user_message`；`planner_messages`：`(@了你)`/`(提及了你)` |

### 本次明确不再恢复（退役）

- seren 旧 `reasoning_engine` 内：**Timing Gate 内联循环**、**@/提及跳过 Timing Gate**、`TIMING_GATE_*` / `HISTORY_SILENT_TOOL_NAMES` 等常量集、`_trim_unexecuted_tool_calls` / `_append_timing_gate_execution_result` 等——与 2026-06-21 §9§10 退役同一原则，**跟上游新架构**
- §18 描述的 dataclass/常量差异：合并后大量已与上游趋同；若再 sync 以实际 `git diff origin/dev` 为准，勿按旧 §18 盲目恢复 HEAD

### 仓库清理（已完成）

- **`3f814522`**：删除 15 个 `hippo_topic_*` / `maidairy_knowledge_*` prompt（上游分别于 `daef71b7` 2026-04-09、`a5e4ac85` 2026-05-05 移除）

---

## 2026-06-30 sync 说明

- **提交**：`7ba472a0` merge `origin/dev` into seren（13 commits，`7eb9fe35` → `a87c767c`）
- **冲突**：无（ort 自动合并）；merge 前本地 `uv.lock` 有未提交改动，已 `git stash` 为 `stash@{0}: pre-merge seren`，未 pop（以 merge 带入的 `uv.lock` 为准）
- **Dashboard**：`dashboard/` 内 `npm ci` + `npm run build`，`dist/` 已 rsync 到 `.venv/lib/python3.13/site-packages/maibot_dashboard/dist/`
- **同步后**：`git rev-list --count HEAD..origin/dev` = **0**

### 合入后的主要行为变化（跟随上游）

- **Maisaka 上下文恢复**：重启后注入 `ReferenceMessageType.CONTEXT_RESTORE`，按离线间隔生成「短暂重启 / 离线 / 沉睡」提示；`chat_loop_service` 选历史时始终保留该类参考消息
- **A_Memorix**：双池自动迁移 **stage + 进度** 上报（WebUI 知识库页展示）
- **WebUI**：Focus 路由、麦麦陪伴/VRM、模型测试与 callback、`src/webui/routers/model.py` 扩展

### 本次未动 seren 本地差

- `enable_planner_reasoning_to_replyer`、`reasoning_engine` 身份提醒等仍仅见于 `git diff origin/dev` 的 seren 增量；merge 未覆盖

### 生效

合并与 dashboard 拷贝完成后需**用户自行重启 MaiBot**（screen `mai`）。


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
- `src/maisaka/reasoning_engine.py` 中**仅**「@/提及跳过 Timing Gate 逻辑」一项跟随上游；该文件其余本地改动见第 18 节
- `src/maisaka/runtime.py` 中的 @/提及强制 Timing Gate continue 逻辑当前跟随 `origin/dev`，不作为 seren 本地定制维护
- `uv.lock`

> **2026-06-25 复核澄清**：早期版本曾将 `heartflow_message_processor.py` 与 `planner_messages.py` 也列入本节「跟随上游」。经实际 diff 复核，两者在 2026-06-21 sync 后仍带 seren 本地改动，已迁移至第 15 节保留清单，不再视为「跟随上游」：
> - `heartflow_message_processor.py`：重新启用了 `is_mentioned_bot_in_message` 调用并赋值 `message.is_mentioned/is_at`（12 行改动）。
> - `planner_messages.py`：`build_planner_user_prefix_from_session_message` 末尾新增 `(@了你)`/`(提及了你)` 前缀追加，并自动探测 `is_bot_self`（16 行改动）。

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

## 11. Planner Reasoning 传递开关 & 事实性信息自动提取（2026-05-27）

### 目标

解决 planner 无法可靠区分策略引导与事实信息的问题。当开关关闭时，replyer 仍能收到工具查询的事实性信息，但不会收到 planner 的策略性引导文本。

### 改动文件

- `src/config/official_configs.py`：`enable_planner_reasoning_to_replyer` 配置项（默认 False）
- `src/maisaka/builtin_tool/reply.py`：
  - 新增 `_FACTUAL_TOOL_NAMES` 信息类工具白名单（query_memory、query_jargon、query_person_profile、web_search、search_web；**seren 本地追加 `x_search`**，见 §28）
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
| `plugins/CharTyr_Mai-History-Search/` | Mai-History-Search | 受 Host 身份上下文保护的跨会话原始聊天记录检索，向 Planner 暴露 1 个 Tool |
| `plugins/CharTyr_VisionTool/` | VisionTool | Planner 定向二次识图 `analyze_image`；依赖宿主 `llm.generate_for_image`（§27） |
| `plugins/CharTyr_X_Search/` | Mai-X-Search | Planner `x_search`：X 搜索 / 事件速览 / 说法核查；独立 SuperGrok OAuth（§28） |

以下插件来自第三方仓库（有独立 .git）：

| 插件目录 | 来源 |
|---------|------|
| `plugins/CharTyr_MaiBot_LLM2pic/` | github.com/CharTyr/MaiBot_LLM2pic |
| `plugins/CharTyr_Mai-Soul-Engine/` | github.com/CharTyr/Mai-Soul-Engine（`main`=SDK 2.x；旧版见 `archive/legacy-sdk1-v1`） |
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

## 15. 当前建议保留的本地定制范围（更新至 2026-06-28）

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

**功能增强：**
- `src/config/official_configs.py`（`enable_planner_reasoning_to_replyer` 配置项）
- `src/maisaka/builtin_tool/reply.py`（planner reasoning 传递开关 + 事实性工具结果提取 + thought 标签清洗，详见第 16 节）
- `src/maisaka/memory/heuristic_injector.py`（`merge_reference_for_replyer`）
- `src/maisaka/context/planner_messages.py`（`build_planner_user_prefix_from_session_message` 末尾追加 `(@了你)`/`(提及了你)` 前缀；自动探测 `is_bot_self`）—— 原 §5 误标为「跟随上游」
- `src/chat/heart_flow/heartflow_message_processor.py`（重新启用 `is_mentioned_bot_in_message` 调用，赋值 `message.is_mentioned/is_at`）—— 原 §5 误标为「跟随上游」
- `src/maisaka/context/history.py`（新增 `reconcile_incomplete_tool_call_chains`：移除 assistant 中缺 tool 结果的 tool_calls，避免 LLM API 400 —— 见第 19 节）

**A_Memorix 本地适配：**
- `src/A_memorix/core/embedding/api_adapter.py`：支持 `extra_params.disable_dimension_control=true`，跳过 dimensions 注入（BGE-M3 等固定维度模型）

**兼容性修复（建议向上游提交）：**
- `src/llm_models/model_client/openai_client.py`（消息角色序列规范化 + tool_call type 兼容）
- `src/llm_models/model_client/gemini_client.py`（tool response parts 聚合：连续多个 tool 结果合并为单个 `Content(role="tool")`，并在 system/user/assistant 边界 flush，修复 Gemini 多 tool 结果序列问题 —— 见第 20 节）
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
- `plugins/CharTyr_Mai-History-Search/`

**测试：**
- `pytests/test_maisaka_monitor_protocol.py`（seren 本地定制行为的测试覆盖；合并后需同步 `monitor.events`、`display.runtime_mixin` 等新路径）
- `pytests/test_llm2pic_runtime_bridge.py`（LLM2PIC 插件集成测试）
- `pytests/test_maisaka_tool_call_reconcile.py`（对应 `history.reconcile_incomplete_tool_call_chains` 的测试覆盖）

**文档/配置：**
- `SEREN.md`
- `AGENTS.md`

**待清理 / 待确认（非本地定制，仅记录供下次 sync 处理）：**
- `guild1.db`（二进制 SQLite 库，192KB，疑似在 `b46a00b4` sync 时误带入仓库。AGENTS.md 未把它列为本地数据。建议 `git rm --cached guild1.db` 并加入 `.gitignore`，不应进入共享历史）
- `.snow/settings.json`（9 行 JSON，来源不明，与 MaiBot 主程序无显式关系。下次清理时确认是否本地实验产物）
- `docs/2026-05-17-proactive-message-plugin-design.md`（615 行设计草案）与 `docs/mai-soul-engine-migration-plan.md`（404 行迁移方案）：均为本地设计文档，未见对应实现。AGENTS.md 要求功能性文档改动同步到 `mai-docs/`；这两个 docs/ 下的草案是否长期保留需由维护者决定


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

## 17. systemd 服务依赖图（2026-06-21）

### QQ + OneBot 链路

```
xvfb.service  (Xvfb 虚拟显示 :99)
       │
       ▼
qq.service    (Linux QQ 桌面客户端 /opt/QQ/qq)
       │
       ▼ (Requires + After)
snowluma.service  (OneBot Framework / SnowLuma/index.mjs)
```

### 服务配置位置

| 服务 | 配置文件 | 启动脚本 | 二进制 |
|---|---|---|---|
| xvfb | `/etc/systemd/system/xvfb.service` | 内置 Xvfb 命令 | `Xvfb :99` |
| qq | `/etc/systemd/system/qq.service` | `/root/SnowLuma/start-qq.sh` | `/opt/QQ/qq` |
| snowluma | `/etc/systemd/system/snowluma.service` | `/root/SnowLuma/node index.mjs` | `/root/SnowLuma/` |

### 删除/停服务时的注意事项

- 删除 `qq.service` 会导致 `snowluma.service` 陷入崩溃循环：systemd 看到 `Requires=qq.service` 不满足 → 停 snowluma → RestartSec 5s 后重启 → 再停 → 雪崩
- 删之前先 `systemctl mask qq` 防止反向依赖启动
- 完全删除 `qq.service` 后 SnowLuma 不会自己启动任何 QQ 进程（它只是 hook 框架），需要手动跑 `start-qq.sh`

### 重装 Linux QQ

当前固定版本 `linuxqq 3.2.25-45758`（NapCat-Installer 指定的稳定版本）。

下载 URL：
```
https://dldir1.qq.com/qqfile/qq/QQNT/7516007c/linuxqq_3.2.25-45758_amd64.deb
```

安装步骤：
```bash
cd /tmp
curl -L -o QQ.deb 'https://dldir1.qq.com/qqfile/qq/QQNT/7516007c/linuxqq_3.2.25-45758_amd64.deb'
dpkg -i QQ.deb
ls -la /opt/QQ/qq  # 应在 200MB 左右
```

安装后修改 `/root/SnowLuma/start-qq.sh`：
```bash
#!/bin/bash
export DISPLAY=:99
export HOME=/root
export XDG_CONFIG_HOME=/root/.config
exec /opt/QQ/qq --no-sandbox --disable-gpu
```

⚠️ **不要用** `/root/Napcat/opt/QQ/qq` 路径（Napcat 卸载后该路径失效）。

### SnowLuma 升级

SnowLuma 是预编译包，不在 git repo 里。升级流程：
```bash
# 1. 停服务
systemctl stop snowluma qq

# 2. 备份 config + data + start-qq.sh + logs
cp -r /root/SnowLuma/config /root/SnowLuma_config_backup_$(date +%Y%m%d)
cp -r /root/SnowLuma/data /root/SnowLuma_data_backup_$(date +%Y%m%d)
cp /root/SnowLuma/start-qq.sh /tmp/start-qq.sh.bak

# 3. 下载新版
curl -L -o /tmp/SnowLuma-new.tar.gz \
  "https://github.com/SnowLuma/SnowLuma/releases/download/vX.Y.Z/SnowLuma-vX.Y.Z-linux-x64.tar.gz"

# 4. 解包替换（保留 config/data/start-qq.sh/logs）
mkdir /tmp/snowluma_new && cd /tmp/snowluma_new && tar xzf /tmp/SnowLuma-new.tar.gz
cp -a /root/SnowLuma/config /root/SnowLuma/data /root/SnowLuma/start-qq.sh /tmp/snowluma_new/
mv /root/SnowLuma /root/SnowLuma_v$(date +%Y%m%d)_backup
mv /tmp/snowluma_new /root/SnowLuma

# 5. 启动
systemctl start qq snowluma
systemctl status qq snowluma
```

### 排错命令

```bash
# 看 QQ 进程是否在跑
ps -ef | grep '/opt/QQ/qq' | grep -v grep

# 看 SnowLuma 是否 hook 到 QQ
tail -20 /root/SnowLuma/logs/snowluma-$(date +%Y-%m-%d).log | grep -E "Hook|OneBot|session"

# 看 systemd 服务状态
systemctl status xvfb qq snowluma --no-pager

# 看 xvfb DISPLAY 99 是否监听
ss -tlnp | grep :99

# 重启链路（顺序：xvfb → qq → snowluma）
systemctl restart xvfb && systemctl restart qq && sleep 3 && systemctl restart snowluma
```

### 已知前端坑

- SnowLuma v1.9.13 WebUI 在某些浏览器路由下会报 `router-xEpHV8vx.js _nonReactive` 错误，**导致"实例运行中"列表渲染不出来**。但后端正常（看日志确认 hook + session + 收消息都正常）。遇到这个问题时硬刷新（Ctrl+Shift+R）或换无痕模式。

## 18. Reasoning Engine 本地重构（2026-06-25 复核新增）

> **2026-06-28 注**：本次 merge 已 take 上游 `reasoning_engine` 主结构；本节所列差异多数已收敛或仅余【身份提醒】/_context_has_bot_self 等嵌回项。后续 sync 请先 `git diff origin/dev -- src/maisaka/reasoning_engine.py` 再决定是否保留。

### 背景

2026-06-21 sync 后对 `src/maisaka/reasoning_engine.py` 做 diff 复核发现：该文件相对 `origin/dev` 有约 65 行本地差异。§5 早期只声明「@/提及跳过 Timing Gate 逻辑」跟随上游，未覆盖其余本地改动；本次复核将差异显式归档。

### 改动文件

- `src/maisaka/reasoning_engine.py`

### 具体改动

seren 版本相对 origin/dev 的本地差异包括（截至 2026-06-25 检查时）：

- 删除了上游版本中的几个 `@dataclass`：`CycleEnd`、`TurnStartContext`、`CycleRuntimeState`、`PlannerInterruptResult`（上游已把它们提取到独立模块或内联处理）
- 新增模块级常量：`TIMING_GATE_CONTEXT_DROP_HEAD_RATIO`、`TIMING_GATE_MAX_ATTEMPTS`、`TIMING_GATE_TOOL_NAMES`、`PLANNER_NO_TOOL_FINISH_THRESHOLD`、`PLANNER_NO_TOOL_HINT_DISPLAY_PREFIX`、`HISTORY_SILENT_TOOL_NAMES`、`TOOL_RESULT_MEDIA_SOURCE_KIND`
- 新增 `TIMING_GATE_INVALID_TOOL_HINT_SOURCE`（从 `src.maisaka.context.messages` 导入）
- 新增 `MaisakaReasoningEngine._get_runtime_manager()` 静态方法（用作插件运行时管理器入口的便捷访问器）
- 调整 monitor 事件导入：引入 `emit_cycle_end`、`emit_cycle_start`、`emit_timing_gate_result`（与上游 `emit_planner_finalized` 并存）
- 调整辅助导入：`get_timing_tools`、`build_prefixed_message_sequence`、`build_session_message_visible_text`、`heuristic_memory_injector`、`build_mid_term_memory_message`、`insert_mid_term_memory_message`、`build_person_profile_injection_messages` 等

### 行为影响

- Timing Gate 的吞头比例、最大重试次数、工具名集合都由本地常量驱动；上游若改了默认值，seren 不会自动跟随
- 静默 tool 名集合（`HISTORY_SILENT_TOOL_NAMES = {"finish", "wait"}`）由本地定义，影响历史中哪些 tool 调用被视为静默
- `_get_runtime_manager` 是 seren 引入的便捷访问器，若上游后续重构 plugin runtime 接口，此处需同步
- monitor 事件链路与上游的分发函数命名 / 事件粒度可能不一致，合并上游时需对齐

### 冲突处理原则

- 上游进一步重构 reasoning_engine.py 时（特别是 dataclass 拆分、monitor 事件 consolidation），seren 这批本地常量与方法保留 **优先级低于上游结构性改动**：先跟上游结构，再把必须保留的常量嵌回去。
- 若本节描述的差异在后续 sync 中与上游趋同（上游也引入了类似常量、dataclass 拆除），可以用「退役」标注，与上游对齐后删除本节。
- @/提及跳过 Timing Gate 的部分**继续跟随上游**，不在本节范围。

## 19. Tool Call 链路完整性修正（2026-06-25 复核新增）

### 问题描述

Planner 路径在被打断或历史折叠后，可能在 assistant 消息中保留某个 `tool_calls`，但历史中没有对应的 `tool` 结果消息。许多 LLM API（OpenAI 兼容、Gemini 等）要求 `tool_calls` 必须配 `tool` 结果，缺失会导致 400 错误。

### 改动文件

- `src/maisaka/context/history.py`：新增 `reconcile_incomplete_tool_call_chains()` 与私有 `_collect_tool_result_call_ids()`
- `pytests/test_maisaka_tool_call_reconcile.py`：覆盖典型场景的测试

### 修复方式

- 扫描 chat history，收集所有 `ToolResultMessage.tool_call_id`
- 对每条 `AssistantMessage.tool_calls`，过滤掉 `call_id` 不在结果集合中的项
- 若过滤后 `tool_calls` 为空但 `content` 非空，则保留为普通 assistant 消息；若 `content` 也为空则整条丢弃
- 计入 `changed_count` 上报监控

### 冲突处理原则

- 通用兼容性修复，建议向上游提交；上游采纳后 seren 本地改动可退役
- 与上游 `drop_orphan_tool_results` / `drop_leading_orphan_tool_results` 同属 history 卫生层，应一起维护

## 20. Gemini Client：连续 tool 结果聚合（2026-06-25 复核新增）

### 问题描述

Gemini API 要求 `Content(role="tool")` 内部的 parts 通常是**同一 function call 的多个 part**，相邻的多条 tool 结果如果逐条 push 为独立的 `Content(role="tool")`，部分 Gemini 版本会拒绝请求（400 / "function response must be a single Part"）。原 `src/llm_models/model_client/gemini_client.py` 在 `_convert_messages` 中对每条 `ToolResultMessage` 都 `contents.append(Content(role="tool", parts=[...]))`，未做合并。

### 修复方式

引入 `pending_tool_response_parts` 缓冲区：

- 遇到 `ToolResultMessage`：把对应 `FunctionResponsePart` 追加到 `pending_tool_response_parts`，**不立即 push**
- 遇到 `System` / `User` / `Assistant` 角色消息：先调 `_flush_tool_response_parts()` 把累积的 tool results 作为一个 `Content(role="tool")` 整体 push，再处理当前消息
- 循环结束再 flush 一次

### 改动文件

- `src/llm_models/model_client/gemini_client.py`（14 行）

### 行为影响

- 连续多个 tool 结果合并为单条 `Content(role="tool")`，符合 Gemini 期望的形态
- 在 system/user/assistant 边界确保 tool 块被 flush，避免跨角色污染
- 对原本就只有单条 tool 结果的链路无影响

### 冲突处理原则

- 属通用兼容性修复，建议向上游提交。上游采纳后 seren 本地改动可退役
- 与第 7、8 节（openai_client 的 role 序列规范化 / tool_call type 兼容）属同一类兼容性补丁，应配套维护

## 21. Planner 工具意图检测与重试（2026-07-01 新增）

### 问题描述

Planner 模型在分析文本（content）中明确表达了要调用某个工具（如 reply、web_search），但实际 `tool_calls` 为空时，现有逻辑（1.0.8+ 移除 no_action/finish 后）直接 `planner_no_tool_end` 结束本轮，导致「说了要做但没做」，用户感知为 @ 不回复、说搜不搜。

1.0.8 之前的老版本有泛化的无工具重试（`_insert_planner_no_tool_hint` + `_build_planner_no_tool_hint`），但因「无脑重试所有 no-tool 场景」浪费 token 被移除。本定制**选择性复活**重试机制，但触发条件从「无工具就重试」收窄到「检测到工具意图但未执行才重试」。

### 改动文件

- `src/maisaka/reasoning_engine.py`（仅此文件）

### 改动内容

1. **`import re`**（文件头）
2. **常量** `_TOOL_INTENT_RETRIES_FRACTION = 0.2`：重试上限按 `_max_internal_rounds` 比例算（10 轮 → 2 次）
3. **`_detect_unfulfilled_tool_intent(response)`**：从 `_runtime._current_action_tool_names` 动态拿当前可见工具名，正则扫描 `response.content`（不扫 `reasoning`）匹配 `工具名(` 或 `调用/下一步/先 + 工具名`；额外检测 `[TOOL_CALL]` 假格式
4. **`_inject_tool_intent_hint(...)`**：构造 `ReferenceMessage(PLANNER_TOOL_HINT, remaining_uses_value=None)`，内容动态包含被提及的工具名 + 假格式提醒 + 重试计数
5. **else 分支插入**：在 `_handle_planner_no_tool_retry` 调用之前，检测意图 → 有意图且未超限 → 清旧 hint → 注入新 hint → `CycleEnd("tool_intent_retry")` → `return False`（continue）；无意图或超限 → fallthrough 到原有逻辑

### 设计要点

- **`remaining_uses_value=None`**：hint 不被 `_post_process_chat_history_after_cycle` 的 `consume_once()` 移除，能活到下一轮被 Planner 看到。清理靠现有三个出口：模型真调工具时（if 分支 `_clear_planner_no_tool_hints`）、重试前清旧（本代码）、重试耗尽（`_end_planner_no_tool_cycle` → `_clear_planner_no_tool_hints`）
- **工具名动态获取**：不硬编码，从 `_current_action_tool_names` 拿，覆盖内置 + 插件 + deferred tools
- **只扫 content**：不扫 `reasoning_content`（多模型/多语言不可靠）
- **按比例重试**：`max(1, int(_max_internal_rounds * 0.2))`，跟着用户 config 走
- **复用现有基建**：`PLANNER_TOOL_HINT` 枚举、`_clear_planner_no_tool_hints`、`ReferenceMessage` 全部复用，不新增类型

### 行为影响

- 模型合理判断「不需要回复」且无工具意图 → 无信号 → 正常结束（和现在一样）
- 模型说「下一步 reply」但没调 → 检测命中 → 注入针对性 hint → 重试一轮
- 模型输出 `[TOOL_CALL] web_search` → fake=True → 检测命中 → 重试
- 连续重试到上限仍不调 → fallthrough 到 `_handle_planner_no_tool_retry` → 正常结束（不死循环）
- 模型调了工具（任何工具） → 不进 else 分支 → 不受影响

### 验证命令

```bash
# 看检测触发
grep "工具意图检测" /root/seren/rdev-Maibot/logs/app_*.log.jsonl | tail -20

# 看 planner prompt json 里 hint 有没有注入
cd /root/seren/rdev-Maibot
python3 -c "
import json,glob
for f in sorted(glob.glob('logs/maisaka_prompt/planner/qq_group_*/*.json'))[-5:]:
    d=json.load(open(f))
    for m in d.get('messages',[]):
        c=str(m.get('content',''))
        if '系统提醒' in c or 'tool_calls' in c and '实际调用' in c:
            print(f, c[:200])
            break
"

# 看闭环日志（2026-07-05 新增）
grep "工具意图重试" /root/seren/rdev-Maibot/logs/app_*.log.jsonl | tail -20
```

### 验收计划

- **观察期**：重启后运行 3-7 天
- **指标 1**：`grep -c "工具意图检测" logs/app_*.log.jsonl` — 检测触发次数（预期每天 5-20 次）
- **指标 2**：触发后模型在重试轮真调了工具的比例（看 `tool_intent_retry` 后面是否跟着 `tool_continue`）— 目标 >70%
- **指标 3**：@ 不回复体感改善（用户主观反馈）
- **指标 4**：无异常日志（无 `tool_intent_retry` 相关报错/死循环）

### 冲突处理原则

- 上游若重新引入泛化的 no-tool 重试机制（复活 `_insert_planner_no_tool_hint`），本定制可与上游合并：上游的泛化 hint + 本定制的精准检测可以共存，精准检测优先触发，泛化作为兜底
- 上游若重构 `_handle_planner_response_actions` 的 else 分支结构，本定制的插入点需要重新定位
- `PLANNER_TOOL_HINT` 枚举和 `_clear_planner_no_tool_hints` 是上游已有的，不会因 sync 冲突
- 本定制适合作为 upstream PR 提交（选择性复活重试 + 精准意图检测），上游采纳后本地改动可退役

## 22. 上游 sync（2026-07-03）

- **范围**：`git merge origin/dev`（约 73 commits，tip `b0d6a1af`）
- **冲突解决**：
  - `maisaka_generator_base.py`：上游 `reply_guide` + 丰富回复文案；**保留 seren** `reference_info` → `【参考信息】`（§11）
  - `builtin_tool/reply.py`：上游丰富回复 checker 全量 + **保留 seren** `<thought>` 剥除（§16）
  - `uv.lock`：take upstream（theirs）
- **未动**：`reasoning_engine.py` §21 工具意图检测（自动 merge）
- **Dashboard**：`npm ci && npm run build`，dist 已 rsync 至 venv `maibot_dashboard/dist/`
- **重启**：由用户自行重启 MaiBot

## 23. 上游 sync（2026-07-10）

- **范围**：`git merge origin/dev`（43 commits，tip `66f086915`）
- **工作区清理**：合并前先把残留 `uv.lock` UU 收回 HEAD，并删除 `EOF` / `*.bak` 垃圾文件
- **冲突解决**：
  - `prompts/{zh-CN,en-US,ja-JP}/maisaka_chat*.prompt`（5 个冲突）：**格式/决策措辞 take upstream**；保留 seren 身份锚定与【参考信息】/`{identity}` 块（focus 中文 + en/ja chat）
  - `maisaka_generator_base.py`：上游 `_build_reply_reference_lines` + 重复回复提醒；**保留** `reference_info` 形参接线，并兼容 `reply_tool_args["reference_info"]`；fallback 仍为 `你是东雪莲。`
  - `builtin_tool/reply.py`：上游 rich-reply / `invocation_arguments` / 重复目标回复提醒 **+** seren §11（`enable_planner_reasoning_to_replyer` / 事实提取 / heuristic merge）**+** §16 `<thought>` 剥除
- **自动 merge（无冲突标记）**：`reasoning_engine.py` §21 工具意图检测保留；`official_configs.py` 中 `enable_planner_reasoning_to_replyer` 仍在 `ChatConfig`
- **上游新能力摘要**：注意力漂移、实验性情感设定/观察稳定性、丰富性回复重构、planner→replyer 信息传递优化、多重回复优化、模型配置多份、数据/黑话导入导出、适配器放行、消息索引、focus @ 死锁修复、embedding 模型测试修复
- **import 验证副作用**：首次加载配置时自动完成数据库迁移 **v34→v36**（观察事件账本 + 消息复合索引）；`bot_config.toml` 自动升级 **8.14.26 → 8.14.28**，新增 `emotion_trait` / `attention_drift` / `import_config`
- **Dashboard**：`dashboard/` 内 `npm ci && npm run build`，dist 同步到 venv `maibot_dashboard/dist/`
- **重启**：由用户自行重启 MaiBot（screen `mai`）

## 24. Plugin Runtime：工具身份上下文保护（2026-07-14）

### 问题描述

Host 构造插件 Tool 调用参数时，原先先信任 Planner 生成的 `invocation.arguments`，仅在字段缺失或值为空时补入真实会话上下文。模型即使没有在 Tool Schema 中声明 `user_id`、`stream_id` 等字段，也可能额外生成这些参数；非空伪造值会覆盖 Host 上下文，使依赖调用者身份做权限隔离的插件无法区分参数来源。

该问题会直接影响 `Mai-History-Search` 一类跨会话检索插件：插件需要使用真实用户和聊天流身份限制私聊、群聊及跨流搜索范围，不能把 Planner 可控参数当作授权依据。

### 修复方式

在 `src/plugin_runtime/component_query.py` 中增加两层校验：

1. Host 发给模型的对象级 Tool Schema 显式设置 `additionalProperties = false`，减少模型生成未声明参数。
2. Tool 实际执行前根据 Schema 的 `properties` 重新校验参数，发现未声明字段立即抛出 `ValueError`；未由工具显式声明的 `stream_id`、`chat_id`、`group_id`、`user_id`、`platform` 只能由 Host 会话上下文注入。

2026-07-15 补全群聊身份链路：真实自然聊天测试中，Planner 已主动调用 `search_chat_history`，但群聊 `chat_stream.user_id` 为空，两次调用均被插件以 `missing_identity` 拒绝。`src/maisaka/reasoning_engine.py` 现将触发当前 Planner 轮次的可信 `SessionMessage` 写入 `ToolExecutionContext.metadata["anchor_message"]`，`component_query.py` 再从该消息的 `message_info.user_info` 和 `group_info` 提取真实 `user_id` / `group_id`。Planner 参数仍不能覆盖这些身份字段。

### 改动文件

- `src/plugin_runtime/component_query.py`
- `src/maisaka/reasoning_engine.py`
- `pytests/plugin_runtime/test_component_query_tool_context.py`
- `pytests/test_maisaka_tool_call_chain_reconcile.py`

### 行为影响

- Planner 只可传递 Tool Schema 中明确声明的业务参数。
- 插件仍会收到 Host 注入的会话上下文字段，但不能通过未声明参数伪造身份。
- 群聊中的 Planner Tool 调用会使用本轮真实触发消息的发言者身份，不再依赖没有用户归属的群聊流对象。
- 过去依赖模型传入未声明参数的插件调用会显式失败；这类插件应补全自身 Schema，而不是依赖 Host 宽松透传。
- 修改只影响后续启动的 Host 进程，不触发插件数据迁移或配置升级。

### 冲突处理原则

- 该修复属于 Plugin Runtime 通用安全边界，适合作为 upstream PR 提交。
- 上游若引入等价的严格 Schema 校验和可信上下文覆盖，本地实现可退役，优先采用上游版本。
- 合并上游时重点复核 `_build_tool_parameters_schema()`、`_build_tool_invocation_payload()` 和 `_build_tool_execution_context()`，不得恢复为“Planner 参数优先、Host 仅补空值”的行为，也不得丢失 `anchor_message` 传递。

### 生效

由用户自行重启 MaiBot；未重启前，当前运行进程仍使用旧 Host 代码。

## 25. SQLite 主库启动期写锁等待（2026-07-14）

### 问题描述

MaiBot 启动后会立即并行运行图片缓存清理和表情包缓存清理，两者都会批量写入主库 `images` 表；同一时间收到的聊天消息也需要写入 `mai_messages`。SQLite WAL 允许读写并发，但同一时刻仍只有一个写事务，原连接级 `PRAGMA busy_timeout=1000` 只等待 1 秒，启动清理提交稍慢时会导致其他写入直接报 `database is locked`。

2026-07-14 23:47:47 的现场只出现两次锁错误：表情缓存删除和消息插入同时失败，随后数据库继续正常写入。历史搜索插件当时因缺少 SDK 工厂函数尚未加载，不是本次主库锁的来源。

### 修复方式

- 在 `src/common/database/database.py` 中把 SQLite 连接级写锁等待统一提高到 30000ms。
- 保持 WAL、`synchronous=NORMAL` 和现有事务边界不变；瞬时竞争会等待锁释放，永久锁定超过 30 秒仍会完整抛错。
- 用 `pytests/test_database_pragmas.py` 验证每个新连接实际获得 30000ms `busy_timeout`。

### 行为影响

- 启动清理与实时消息写入竞争时，写入会等待而不是在 1 秒后丢失。
- 正常无竞争写入没有额外延迟。
- 本修改不迁移数据库、不修改数据，也不自动执行 WAL checkpoint。

### 冲突处理原则

- 上游若提高全局 `busy_timeout` 或引入统一写入队列，本地常量可以退役，优先采用上游等价实现。
- 合并上游时不得无意恢复为 1000ms，除非启动清理任务已经被串行化且实时消息写入具备独立重试。

### 生效

由用户自行重启 MaiBot；当前运行进程的既有连接仍保持启动时设置的旧超时。

## 26. Mai-History-Search：SDK 工厂修正（2026-07-14）

首次随 Host 重启加载时，插件入口虽然定义了 `MaiHistorySearchPlugin`，但遗漏 Runner 必需的 `create_plugin()` 工厂，因此 Loader 明确拒绝加载。现已在 `plugins/CharTyr_Mai-History-Search/plugin.py` 补齐标准工厂，并通过当前分支的真实 `PluginLoader` 验证返回 `MaiHistorySearchPlugin` 实例；该问题与第 25 节的主库写锁无关。

同日修正 `history_status` / `history_reindex` 命令回执：当前 Host 只记录 Command 返回的响应文本，不会自动发送给聊天流，插件命令必须自行调用 `ctx.send.text()`。原重建命令实际执行成功但用户侧无反馈；现已统一通过 `_send_command_response()` 主动发送结果，并增加测试锁定真实 `stream_id` 回执。

2026-07-15 补充修正：调用 `ctx.send.text()` 时，插件还必须在 `_manifest.json` 的 `capabilities` 中显式声明 `send.text`。遗漏声明会导致命令处理阶段抛出 `E_CAPABILITY_DENIED`，随后原命令消息可能继续进入普通对话链路，看起来像“命令没有回应”。Mai-History-Search 已补齐该能力并增加清单回归测试；`send.text` 仅是 Host 调用权限，不会增加 Planner 可见 Tool，Planner 仍只暴露 `search_chat_history`。

## 27. Plugin Runtime：llm.generate_for_image + VisionTool（2026-07-16）

### 问题描述

收图自动识图只会产生固定 prompt 的 `[图片：描述]`，且对 Planner 不可主动重问。
Planner 池里大量纯文本模型无法像 Hermes `vision_analyze` 那样，对聊天中**指定消息**的图片带自定义问题做二次确认（OCR、局部细节、是否某人某物）。

### 修复方式

**主程序（seren 本地定制，2 文件，纯增量）：**

- `src/plugin_runtime/capabilities/registry.py`
  - 注册 `llm.generate_for_image` → `manager._cap_llm_generate_for_image`
- `src/plugin_runtime/capabilities/core.py`
  - 新增 `_cap_llm_generate_for_image`
  - 入参：`prompt` / `image_base64` / `image_format`（可选 `model`/`task_name`，默认 `vlm`）
  - 实现：`LLMServiceClient(task_name=resolve_task_name(...), request_type=f"plugin.{plugin_id}.vlm").generate_response_for_image(...)`
  - 返回：`success` + `response`（兼容 `to_capability_payload`）

**插件（不改主程序业务）：**

- 目录：`plugins/CharTyr_VisionTool/`
- 插件 ID：`chartyr.vision-tool`
- `@Tool("analyze_image")`：`msg_id` + `question`（可选 `stream_id`）
  - `message.get_by_id(include_binary_data=True)` 取图
  - 调 `llm.generate_for_image`
  - `get_components()` 强制 `visibility=visible`
- `@Command("/vision_status")`：探测 capability 是否注册（需 `send.text`）
- 配置：`data/plugins/chartyr.vision-tool/config.toml`（与源目录 config 镜像）

### 行为影响

- 自动 `image_manager` 识图链路**不变**。
- Planner 可在描述不够用时主动二次识图；闲聊/已有描述够用时应靠 tool description 抑制滥调。
- 识图默认走 `model_task_config.vlm`，不绑定 Planner 自身模型。
- **改 capability 必须重启 MaiBot 才生效**；仅改插件 `.py` 可热重载。

### 冲突处理原则

- 上游若合入等价 `llm.generate_for_image` capability，本地实现可退役，优先上游。
- merge 时锚点：`registry.py` 的 LLM 注册块；`core.py` 中 `_cap_llm_transcribe_audio` 之前的 `_cap_llm_generate_for_image`。
- **不得**删掉该 capability 却保留 VisionTool，否则工具会统一报「宿主未注册」。
- 插件业务逻辑保持在 `plugins/CharTyr_VisionTool/`，不要把 analyze_image 写回 builtin_tool。

### 生效

由用户自行重启 MaiBot。重启前 Host 进程仍无 `llm.generate_for_image`；插件可能已热加载但 capability 调用会失败。

### 运维检查

```bash
# capability 是否在源码
grep -n 'generate_for_image' src/plugin_runtime/capabilities/registry.py src/plugin_runtime/capabilities/core.py

# 插件是否在位
ls plugins/CharTyr_VisionTool/
ls data/plugins/chartyr.vision-tool/config.toml

# 运行时
# 用户侧：/vision_status
# 日志：grep VisionTool / analyze_image / generate_for_image
```

## 28. Mai-X-Search：独立 X 搜索 / 事件速览 / 说法核查（2026-07-16~17）

### 目标

让 MaiBot Planner 具备接近 Hermes / Grok 的 X 实时能力：

1. 普通 X 搜索与账号锁定
2. 自然语言「最近发生了什么」→ 类似 `/whathappened` 的事件速览
3. 自然语言「这是真的吗 / is that true」→ 类似 `@grok is that true?` 的说法核查
4. 成功结果在 `enable_planner_reasoning_to_replyer=false` 时仍能进入 replyer

### 改动文件

**插件（不改主程序业务）：**

- 目录：`plugins/CharTyr_X_Search/`
- 插件 ID：`char-tyr.mai-x-search`
- 数据：`data/plugins/char-tyr.mai-x-search/`（`config.toml` + `auth.json`）
- `@Tool("x_search")`：visible；模式自动分流 `factcheck > event > search`
- `@Command`：`/x_login` `/x_logout` `/x_status`（必须带 `pattern`）
- 鉴权：SuperGrok OAuth device code 优先，可选 `auth.api_key` 兜底；**独立 token，不读 Hermes auth.json**
- factcheck：同一次 xAI Responses 请求挂载 `x_search` + `web_search`，默认开图理解
- 返回：中文摘要卡 + 来源列表（factcheck 最多 15 条）；`max_answer_chars` 默认 3200

**主程序（seren 本地一行级定制）：**

- `src/maisaka/builtin_tool/reply.py`
  - `_FACTUAL_TOOL_NAMES` 追加 `"x_search"`
  - 使事实抽取路径覆盖 X 搜索结果

### 行为影响

- 用户**无需**新 slash 指令；自然语言触发模式。
- factcheck 会多耗 xAI `web_search` 额度；event/search 默认不挂 web。
- OAuth access 过期会自动 refresh；`/x_status` 与插件内测活可验证。
- `degraded`：无任何可点来源时标记；factcheck 下网页链接也算有效来源。
- 与官方 X 站内 `@grok` **不等价**（无站内 reply 锚定协议），API 侧尽量贴近。

### 冲突处理原则

- 上游若自带等价 X 搜索插件/工具，评估后可退役本插件；**白名单 `x_search` 名称需与实际上具名一致**。
- merge `reply.py` 时保留 `_FACTUAL_TOOL_NAMES` 中的 `x_search`，否则嘴吃不到搜索卡。
- 插件业务逻辑保持在 `plugins/CharTyr_X_Search/`，不要写回 builtin_tool。

### 生效

- 插件 `.py` / config：热重载或重启均可。
- `reply.py` 白名单改动：**需重启 MaiBot**。

### 运维检查

```bash
# 插件
ls plugins/CharTyr_X_Search/
ls data/plugins/char-tyr.mai-x-search/{config.toml,auth.json}
grep -a 'Mai-X-Search\|mai-x-search' logs/app_*.log.jsonl | tail

# 白名单
grep -n 'x_search' src/maisaka/builtin_tool/reply.py

# 用户侧
# /x_status
# 自然语言：马斯克最近发了啥 / 最近发生了什么 / 这是真的吗
```

### 相关文档

- 插件 README：`plugins/CharTyr_X_Search/README.md`
- Vision 二次识图：§27、`plugins/CharTyr_VisionTool/README.md`

## 29. 上游 sync（2026-07-24）

- **范围**：`git merge origin/dev`（103 commits，tip `940ef2e2d` → seren `7ce796895`）
- **合并前**：先 commit 未提交的 seren 宿主定制（§24 工具身份/`anchor_message`、§25 busy_timeout、§27 `llm.generate_for_image`、§28 `x_search` factual、embedding `disable_dimension_control` strip）
- **冲突解决**：
  - `prompts/{en-US,ja-JP}/maisaka_chat*.prompt` + `prompts/zh-CN/maisaka_chat_focus.prompt`（5 个冲突）：**保留** seren 身份锚定 / 参考信息；**并入**上游 `{behavior_style}` 行为风格块
  - `prompts/zh-CN/maisaka_chat.prompt`：自动 merge 丢了 `{identity}` → **补回**【参考信息】人设块，同时保留上游 `behavior_style`
  - `uv.lock`：take upstream
- **自动 merge（无冲突标记）**：`reasoning_engine.py` §21 工具意图 + §24 anchor_message；`reply.py` §11/§16/`x_search`；`component_query` §24；`generator_base` fallback `你是东雪莲。` + `reference_info`；`official_configs` `enable_planner_reasoning_to_replyer`
- **上游新能力摘要**：A_Memorix 多处修复（孤立关联迁移、摘要回写、向量误重建）、WebUI AI 搜索与版本兼容提示、插件按加载状态分组、跨日时间提示打断工具链修复、expression/依赖更新
- **Dashboard**：`npm ci && npm run build` + rsync dist 至 venv `maibot_dashboard/dist/`
- **重启**：由用户自行重启 MaiBot（screen `mai`）


## 30. 上游 sync（2026-07-28）

- **范围**：`git merge origin/dev`（36 commits，tip `71fa225c8` → seren `0e0299a46`）
- **冲突文件**：2 个
  - `src/chat/utils/statistic.py`：**取上游** `fetch_model_duration_aggregates_since`（seren §6 本地 `fetch_model_usage_duration_aggregates` 退役——上游已实现等价 SQL 端聚合）
  - `src/llm_models/utils_model.py`：**保留双方**——seren `disable_dimension_control` pop（§embedding）+ 上游新增 `trace_context` 参数
- **自动 merge（无冲突）**：`reasoning_engine.py` §21、`reply.py` §11/§16/§28、`component_query.py` §24、`capabilities/core.py` §27、`official_configs.py` §11、`heuristic_injector.py` §11、`history.py` §19、`planner_messages.py`、`openai_client.py` §7/§8、`gemini_client.py` §20、`generator_base.py` fallback、`statistics_service.py` §6 column-based select
- **上游新内容**：MCP 模块全线重写（`service.py` +299 行）、`request_snapshot.py` +475 行（LLM 请求异常可在 WebUI 浏览）、`statistics_service.py` 统计重构（内存占用修复）、WebUI 首页卡片优化 + Vitest 测试大规模补充（294→1168）、Dashboard dev 依赖更新
- **§6 更新**：上游现在也有 `fetch_model_duration_aggregates_since` SQL 端聚合，seren 本地的 `fetch_model_usage_duration_aggregates` 可退役。但 `fetch_model_usage_since` column-based select 和 `fetch_messages_since`/`fetch_tool_records_since` 字典返回仍保留（seren `statistic.py` 依赖字典格式）
- **identity 占位符修复**：merge 前发现 `data/custom_prompts/zh-CN/maisaka_chat.prompt` 自定义版有 `{identity}` 占位符但 `build_prompt_template_context` 从未传此参数（上游 prompt 模板用 `{behavior_style}`，无 `{identity}`）。已将自定义 prompt 改为上游写法 `{behavior_style}`，修复 53 次/日志的 `缺少占位符 identity` error。§29 记录的「补回 `{identity}`」做法不再适用——上游结构已不带 `{identity}`
- **Dashboard**：`npm ci && npm run build` + rsync dist
- **重启**：由用户自行重启 MaiBot（screen `mai`）
