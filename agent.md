# MaiBot 插件开发指引（agent.md）

本文件用于帮助后续在 MaiBot 主仓库中开发/维护插件（尤其是内置插件、WebUI 配置与发布流程）。

## 插件目录与 Git 约定

- 插件位于 `plugins/<PluginDir>/`，必须包含 `_manifest.json` 与 `plugin.py`（以及可选的 `config.toml`）。
- 主仓库 `.gitignore` 默认忽略 `plugins/*`，只对白名单目录生效；新增/重命名插件目录时需要同步更新根目录 `.gitignore` 的 allowlist。
- **vendor 内置插件时不要保留嵌套 git 仓库**：`plugins/<PluginDir>/.git` 必须不存在，否则会引发“子仓库状态”和误提交问题。
- 不要提交运行态配置：插件目录下的 `config.toml` 通常包含用户隐私/密钥，应保持在插件自己的 `.gitignore` 中（或主仓库忽略）。

## 默认启用策略（主仓库内置插件）

MaiBot 的插件管理器会在加载插件实例后检查 `plugin_instance.enable_plugin`：

- 要保证“默认关闭”，需要同时满足：
  - 插件类属性：`enable_plugin = False`
  - 配置 schema：`[plugin].enabled` 的 `ConfigField.default = False`
  - `_manifest.json` 的 `plugin_info.is_built_in` 可根据主仓库策略设置（通常内置仍为 `true/false` 不影响默认启用，关键是配置与 `enable_plugin`）

## WebUI 配置与“运行状态”显示

WebUI 读取配置的方式（当前实现）：

- Schema 来自插件的 `config_schema`（后端根据 `ConfigField` 生成 WebUI 表单）
- **当前配置值**来自 `plugins/<PluginDir>/config.toml`（WebUI 通过 `tomlkit` 读取）

因此：

- 仅修改内存 `self.config` 不一定能让 WebUI 看到最新值。
- 如果希望在 WebUI 展示“运行状态/工具列表”等只读字段，插件需要**将这些展示字段写回 `config.toml`**（注意：只写回展示字段，不要覆盖用户敏感配置；建议做 hash 去重，避免高频写入）。

## MCP/工具链类插件的通用建议

- 连接/注册类逻辑建议在 `ON_START` 事件触发并尽量可重入。
- 组件注册（尤其是 Tool）要考虑命名冲突与重复注册：
  - `component_registry.register_component(...)` 返回 `False` 不一定是“失败”，可能是“已存在/冲突被跳过”
  - 建议注册前用 `component_registry.get_component_info(name, ComponentType.TOOL)` 判断是否已存在
- 需要兼容历史配置时：
  - 优先在读取入口做迁移（例如把旧字段迁移到新字段，并提示用户在 WebUI 保存一次固化）
  - 尽量保持“单一配置入口”，避免多入口互相覆盖导致的混乱

## 本地开发与验证

常用命令（按需）：

- Python 语法检查（最快的冒烟）：`python3 -m py_compile plugins/<PluginDir>/*.py`
- 查看插件加载日志：运行 MaiBot 后关注 `mcp_bridge_plugin`/插件名日志
- WebUI 配置读取验证：确认 `plugins/<PluginDir>/config.toml` 写入与页面展示一致

## 将插件提交到主仓库（vendor 流程）

推荐做法：

1. 在 MaiBot 主仓库创建分支：`git checkout -b feat/vendor-xxx`
2. 将插件仓库内容同步进 `plugins/<PluginDir>/`（确保不包含 `.git`、`__pycache__`、`config.toml`）
3. 确认 `.gitignore` allowlist 包含该插件目录
4. `py_compile` 冒烟
5. 提交并推送到 fork，然后对主仓库 `dev` 提 PR

## PR 审核友好建议

- 尽量让 PR 只包含一个主题（例如“升级内置插件”），文档/杂项尽量单独 PR。
- PR 描述里写清：
  - 关键变更点（配置入口、兼容迁移、默认启用策略）
  - 最短验证步骤（维护者 1 分钟可复现）
  - 是否包含破坏性变更/迁移说明

