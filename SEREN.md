# Seren 分支改动备忘录

本分支从上游 `r-dev` 分支创建而来，用于保存本地定制化改动。`r-dev` 是 MaiBot 重构完成后的高速迭代分支，seren 在其基础上补充缺失功能和调整 prompt 风格。通过定期 `git rebase origin/r-dev` 与上游保持同步。

---

## 1. @/提及必回功能（核心新增）

**问题**：r-dev 的 Maisaka 路径缺少 @必回功能——`is_at`/`is_mentioned` 标志未被赋值，且 Timing Gate 可能拦截 @ 消息。

**改动文件与内容**：

- **`src/chat/heart_flow/heartflow_message_processor.py`**
  - 恢复 `is_mentioned_bot_in_message()` 调用，在消息进入心流前正确设置 `is_at`/`is_mentioned` 标志
  - 上游注释说"转移给 Adapter 完成"，但 Adapter 并未实现，且检测逻辑本就属于本体（`src/chat/utils/utils.py` 已兼容多平台）

- **`src/maisaka/reasoning_engine.py`**
  - 在 Timing Gate 调用前检查本批 `cached_messages` 是否含 `is_at`/`is_mentioned`
  - 若命中且对应配置开启（`inevitable_at_reply` / `mentioned_bot_reply`），直接跳过 Timing Gate 进入规划器
  - 省去一次 LLM 调用，降低响应延迟

- **`src/maisaka/planner_message_utils.py`**
  - `build_planner_user_prefix_from_session_message()` 中为被 @ 的消息追加 `(@了你)` 标记，提及的追加 `(提及了你)`
  - 让规划器 LLM 明确感知哪条消息在叫它，提升回复质量

**配置项**（已有，无需新增）：
- `global_config.chat.inevitable_at_reply`（默认 True）—— @必回
- `global_config.chat.mentioned_bot_reply`（默认 False）—— 提及必回

---

## 2. Prompt 群友化改写

**改动文件**：
- `prompts/zh-CN/maisaka_chat.prompt`
- `prompts/en-US/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_timing_gate.prompt`

**改动内容**：
- "用户" → "群友"，"参与的用户" → "参与的群友，也就是你"
- 人设描述改为"你是{bot_name}的大脑，你的人设：{identity}"
- 新增回怼模式：对频繁恶意攻击/骚扰允许引导脏话拉满的回复
- 分析规则：从被动等待 @ 改为像真实群友一样主动参与
- timing gate prompt 合并了上游新增的"先思考再输出 json 格式的 tool"

---

## 3. Replyer 调整

**改动文件**：
- `src/chat/replyer/group_generator.py`
- `src/chat/replyer/maisaka_generator.py`
- `src/chat/replyer/maisaka_generator_multi.py`

**改动内容**：
- `moderation_prompt_block` 从"不要输出色情、暴力、政治"简化为仅"不要输出政治相关内容"
- fallback 人设从"你的名字是麦麦，你是一个活泼可爱的 AI 助手" → "你是东雪莲"
- import 按 AGENTS.md 规范重新排序
- 代码格式化（无逻辑变更）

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

## 同步上游的方法

使用 rebase 保持历史干净：

```bash
git fetch origin
git rebase origin/r-dev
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

**冲突高发文件**：`prompts/zh-CN/` 下的 prompt 文件（上游也在频繁修改）
