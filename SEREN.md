# Seren 分支改动备忘录

本分支基于上游 `origin/dev` 维护，用于保存 **seren 真正需要长期保留的本地定制**。原则上通过定期 `git rebase origin/dev` 与上游保持同步。

从 2026-05-04 开始，`seren` 已做过一次“瘦身”：
- `dashboard/` 相关改动不再作为本地定制保留，默认直接跟随上游
- `src/config/*`、`src/webui/*`、`src/emoji_system/emoji_manager.py`、`uv.lock` 也默认优先跟随上游
- `seren` 只保留与回复策略、prompt 风格、@必回逻辑、plugin runtime 传参等直接相关的核心差异

---

## 1. @/提及必回功能（核心新增）

**问题**：上游路径中，`is_at`/`is_mentioned` 标志可能未被正确赋值，且 Timing Gate 可能拦截 @ 消息。

**改动文件与内容**：

- **`src/chat/heart_flow/heartflow_message_processor.py`**
  - 恢复 `is_mentioned_bot_in_message()` 调用，在消息进入心流前正确设置 `is_at`/`is_mentioned` 标志
  - 检测逻辑保留在本体侧，而不是假定由 Adapter 完成

- **`src/maisaka/reasoning_engine.py`**
  - 在 Timing Gate 调用前检查本批 `cached_messages` 是否含 `is_at`/`is_mentioned`
  - 若命中且对应配置开启（`inevitable_at_reply` / `mentioned_bot_reply`），直接跳过 Timing Gate 进入规划器
  - 省去一次 LLM 调用，降低响应延迟

- **`src/maisaka/planner_message_utils.py`**
  - `build_planner_user_prefix_from_session_message()` 中为被 @ 的消息追加 `(@了你)` 标记，提及的追加 `(提及了你)`
  - 让规划器 LLM 明确感知哪条消息在叫它，提升回复质量

**配置项**（已有，无需新增）：
- `global_config.chat.inevitable_at_reply`（默认 `True`）—— @必回
- `global_config.chat.mentioned_bot_reply`（默认 `False`）—— 提及必回

---

## 2. Prompt 群友化改写

**改动文件**：
- `prompts/zh-CN/maisaka_chat.prompt`
- `prompts/en-US/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_timing_gate.prompt`
- `prompts/zh-CN/maisaka_replyer.prompt`

**改动内容**：
- "用户" → "群友"，"参与的用户" → "参与的群友，也就是你"
- 人设描述改为更贴近群聊参与者视角
- 分析规则从被动等待 @ 改为像真实群友一样主动参与
- timing gate prompt 合并上游新增格式要求的同时，保留 seren 自己的群聊风格
- replyer 提示词做了更贴近本地使用习惯的人设与表达调整

---

## 3. Replyer 调整

**改动文件**：
- `src/chat/replyer/maisaka_generator_base.py`
- `pytests/test_maisaka_monitor_protocol.py`

**改动内容**：
- fallback 人设从默认助手风格改为 `你是东雪莲。`
- replyer 使用更贴近 seren 本地设定的默认人格兜底逻辑
- 配套测试覆盖 fallback 人设行为，避免后续同步时被上游悄悄改回

---

## 4. Plugin Runtime：配置快照文件传输

**改动文件**：
- `src/plugin_runtime/__init__.py`
- `src/plugin_runtime/host/supervisor.py`
- `src/plugin_runtime/runner/runner_main.py`

**改动内容**：
- 新增 `ENV_GLOBAL_CONFIG_SNAPSHOT_PATH` 环境变量
- Host 端将全局配置快照写入临时 JSON 文件，通过文件路径传给 Runner（避免环境变量长度限制）
- Runner 端优先从文件读取快照，兼容旧的环境变量方式
- Host 停止时清理临时文件

---

## 5. 当前建议保留的本地定制范围

截至 2026-05-04，`seren` 相对 `origin/dev` 建议长期保留的差异主要为：

- `AGENTS.md`
- `SEREN.md`
- `prompts/en-US/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_replyer.prompt`
- `prompts/zh-CN/maisaka_timing_gate.prompt`
- `pytests/test_maisaka_monitor_protocol.py`
- `src/chat/heart_flow/heartflow_message_processor.py`
- `src/chat/replyer/maisaka_generator_base.py`
- `src/maisaka/planner_message_utils.py`
- `src/maisaka/reasoning_engine.py`
- `src/plugin_runtime/__init__.py`
- `src/plugin_runtime/host/supervisor.py`
- `src/plugin_runtime/runner/runner_main.py`

如果以后新增本地改动，建议优先判断是否属于上述核心范围；不属于则尽量直接跟上游，避免再次把 `seren` 扩张成大而杂的长期冲突分支。

---

## 同步上游的方法

使用 rebase 保持历史干净：

```bash
git fetch origin
git rebase origin/dev
```

如遇冲突，解决后继续：

```bash
# 编辑冲突文件，解决冲突标记
git add <冲突文件>
git rebase --continue
```

如果冲突太多想放弃本次 rebase：

```bash
git rebase --abort
```

---

## 冲突高发文件

后续同步时，优先留意这些文件：

- `prompts/zh-CN/` 下的 prompt 文件
- `src/chat/replyer/maisaka_generator_base.py`
- `src/maisaka/reasoning_engine.py`
- `src/maisaka/planner_message_utils.py`
- `src/plugin_runtime/host/supervisor.py`
- `src/plugin_runtime/runner/runner_main.py`

这些文件既是 seren 核心定制所在，也是上游有概率继续演进的区域。
