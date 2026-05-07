# Seren 分支改动备忘录

本分支基于上游 `origin/dev` 维护，用于保存 **seren 真正需要长期保留的本地定制**。原则上通过定期 `git rebase origin/dev` 与上游保持同步。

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
- `prompts/zh-CN/maisaka_timing_gate.prompt`
- `prompts/zh-CN/maisaka_replyer.prompt`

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

## 3. Plugin Runtime：配置快照文件传输

### 目标

解决插件 Runner 启动时通过环境变量传递大配置快照，可能遇到的长度限制问题。

### 改动文件

- `src/plugin_runtime/__init__.py`
- `src/plugin_runtime/host/supervisor.py`
- `src/plugin_runtime/runner/runner_main.py`

### 具体改动

- 在 `src/plugin_runtime/__init__.py` 中新增：
  - `ENV_GLOBAL_CONFIG_SNAPSHOT_PATH`

- 在 `src/plugin_runtime/host/supervisor.py` 中：
  - Host 端把全局配置快照写入临时 JSON 文件
  - 启动 Runner 时不再只传大段 JSON 字符串，而是传文件路径
  - Host 停止时负责清理临时文件

- 在 `src/plugin_runtime/runner/runner_main.py` 中：
  - Runner 优先从快照文件读取配置
  - 若文件方式不可用，仍兼容旧的环境变量 JSON 方式

### 行为影响

这组改动主要影响插件运行稳定性，而不是聊天行为：
- 降低大配置下 Runner 启动失败的概率
- 避免环境变量过长
- 保留向后兼容

### 冲突处理原则

以后如果上游继续演进 plugin runtime：
- **优先保留“文件路径传递快照”这条思路**
- 如果上游提供了更好的等价方案，可以替换实现，但不能回退到只靠大环境变量传输
- 核心目标是：稳定传配置、兼容旧方式、进程退出时清理临时文件

---

## 4. 当前建议保留的本地定制范围

截至 2026-05-06，`seren` 相对 `origin/dev` 建议长期保留的差异主要为：

- `AGENTS.md`
- `SEREN.md`
- `prompts/en-US/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_chat.prompt`
- `prompts/zh-CN/maisaka_replyer.prompt`
- `prompts/zh-CN/maisaka_timing_gate.prompt`
- `pytests/test_maisaka_monitor_protocol.py`
- `src/chat/replyer/maisaka_generator_base.py`
- `src/plugin_runtime/__init__.py`
- `src/plugin_runtime/host/supervisor.py`
- `src/plugin_runtime/runner/runner_main.py`

如果以后新增本地改动，建议优先判断是否属于上述核心范围；不属于则尽量直接跟上游，避免再次把 `seren` 扩张成大而杂的长期冲突分支。

---

## 5. 明确不再作为本地定制保留的范围

从 2026-05-04 起，下列内容默认视为“跟上游走”，除非以后有非常明确的本地需求：

- `dashboard/`
- `src/config/*`
- `src/webui/*`
- `src/emoji_system/emoji_manager.py`
- `src/chat/heart_flow/heartflow_message_processor.py` 中的 @/提及必回本体检测逻辑
- `src/maisaka/planner_message_utils.py` 中的 @/提及前缀标记逻辑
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
- `src/plugin_runtime/host/supervisor.py`
- `src/plugin_runtime/runner/runner_main.py`

这些文件既是 seren 核心定制所在，也是上游有概率继续演进的区域。

---

## 维护建议

如果以后继续维护 seren，建议遵循这条顺序：

1. 先 `git fetch origin`
2. 再 `git rebase origin/dev`
3. 冲突时优先处理本文档列出的高风险文件
4. rebase 完成后，检查 diff 是否仍只集中在“当前建议保留的本地定制范围”
5. 如果 diff 又扩散到 `dashboard/config/webui/uv.lock` 这类区域，优先判断是不是无意带回了不想保留的本地分叉

一句话概括：
**seren 应该是一个小而明确的本地定制分支，而不是一个长期背离上游的大杂烩分支。**
