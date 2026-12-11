"""外接 Agent 传话、状态观测与任务生命周期控制工具。"""

from typing import Any, Dict, List, Optional

import asyncio
import json
import traceback

from src.core.local_operator import build_scoped_user_id, normalize_operator_permissions
from src.core.tooling import (
    ToolAvailabilityContext,
    ToolExecutionContext,
    ToolExecutionResult,
    ToolInvocation,
    ToolSpec,
)

from . import messaging
from .service import AgentService, agent_service

# 破坏性操作 agent_reset_session 不对普通群聊开放，避免群内任意成员诱导清空全群上下文。
CHAT_TOOLS = {"agent_talk", "agent_status", "agent_cancel"}


def tool_specs() -> List[ToolSpec]:
    definitions = [
        (
            "agent_talk",
            "与独立外接 Agent 双向图文与文件传话。普通聊天遇到麦麦当前内置/插件工具无法明确直接解决的任何任务"
            "（如读链接/论文/长文、多源考据核查、深度图像溯源、代码/数据分析、多步复杂调研或耗时任务），"
            "一律通过本工具交给外接 Agent 处理，禁止凭空猜测或敷衍；普通聊天调用时 target 留空，将完整任务目标、"
            "上下文与交付要求写入 text。Agent 回信时 target 填写 agent_chats 返回的真实 session_id。"
            "回执仅表示已入队，不代表已经向 IM 发言。",
            {
                "text": {
                    "type": "string",
                    "description": "传话正文：普通聊天写明任务目标、已知线索与期望输出格式；Agent 写回传结论或提问。",
                },
                "target": {
                    "type": "string",
                    "description": "普通聊天留空；Agent 回信时填写消息头「回复目标」里的真实聊天 session_id（严禁填 __maibot_agent__）。",
                },
                "images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "普通聊天涉及图片时必填对应带图消息的 msg_id 或图片 hash；Agent 回传图片可填 sandbox://workspace/... 云端沙箱图片路径（后台单连接拉取后按聊天图片投递）、工作区路径、data:image/...;base64,... 或公开 https 图片链接。",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "普通聊天涉及文件附件时填对应 file_ref（可从消息或 files_list 获取）；Agent 回传文件可填 sandbox://workspace/... 云端沙箱路径（麦麦立即返回受理回执，后台单连接批量免审批直拉并单文件容错登记，单文件上限 50 MiB、单次最多 8 个，大专辑/大包按单曲或分卷放入）、本机工作区路径、data:<mime>;name=<文件名>;base64,... 或公开 https 文件链接。",
                },
            },
            ["text"],
        ),
        (
            "agent_status",
            "查看 Agent 后端运行状态、当前聊天的在途任务、排队位置、待审批权限、最近工具活动与 ACP 计划步骤。",
            {},
            [],
        ),
        (
            "agent_cancel",
            "取消排队中或正在执行的外接 Agent 任务，不影响其他聊天。普通聊天仅可取消本聊天发起的任务；留空 task_id 时取消本聊天当前运行中的回合。",
            {
                "task_id": {"type": "string", "description": "要取消的任务 ID；留空时取消当前会话运行中的回合。"},
                "target": {"type": "string", "description": "仅 Agent 自身调用时可指定目标会话 scope_key。"},
            },
            [],
        ),
        (
            "agent_reset_session",
            "重置外部 ACP 会话上下文，使下一次任务重新建立全新外部会话。仅限 WebUI、受信任 Agent 或明确在 allow_users 中的私聊用户调用；群聊默认禁止通过对话重置。",
            {
                "target": {"type": "string", "description": "仅 Agent 自身调用时可指定目标会话 scope_key。"},
            },
            [],
        ),
        ("agent_chats", "列出已授权且已加载的真实聊天流及其名称和最近活跃时间。", {}, []),
        (
            "agent_recent",
            "读取已授权真实聊天流的近期消息，单次最多返回 200 条，可按 since_hours 限定最近几小时。",
            {
                "target": {"type": "string", "description": "目标聊天流的真实 session_id。"},
                "limit": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 200,
                    "default": 20,
                    "description": "返回消息条数上限（默认 20，0 或超限按 200 截断）。",
                },
                "since_hours": {
                    "type": "number",
                    "minimum": 0,
                    "default": 0,
                    "description": "仅读取最近 N 小时内的消息（如 24 表示过去一天），0 表示不限时间。",
                },
            },
            ["target"],
        ),
    ]
    return [
        ToolSpec(
            name=name,
            description=description,
            provider_name="agent",
            provider_type="builtin",
            parameters_schema={
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
            metadata={"visibility": "deferred"},
        )
        for name, description, properties, required in definitions
    ]


class AgentToolProvider:
    provider_name = "agent"
    provider_type = "builtin"

    def __init__(self, service: AgentService = agent_service) -> None:
        self.service = service

    def _allowed_chat(self, context: Optional[ToolAvailabilityContext | ToolExecutionContext]) -> bool:
        if context is not None and context.session_id and context.session_id == self.service.agent_id:
            return True
        users, groups = self.service.config.allow_users, self.service.config.allow_groups
        if not users and not groups:
            return True
        if context is None:
            return False
        if context.is_group_chat or context.group_id:
            target = build_scoped_user_id(context.platform, context.group_id)
            return bool(target) and target in normalize_operator_permissions(groups)
        target = build_scoped_user_id(context.platform, context.user_id)
        return bool(target) and target in normalize_operator_permissions(users)

    def _can_reset_session(self, context: Optional[ToolAvailabilityContext | ToolExecutionContext]) -> bool:
        """破坏性会话重置仅允许 Agent 自身受信任会话或明确在 allow_users 中的私聊用户；群聊默认禁用。"""
        if context is None:
            return False
        if context.session_id and context.session_id == self.service.agent_id:
            return True
        if context.is_group_chat or context.group_id:
            return False
        users = normalize_operator_permissions(self.service.config.allow_users)
        if not users:
            return False
        target = build_scoped_user_id(context.platform, context.user_id)
        return bool(target) and target in users

    async def list_tools(self, context: Optional[ToolAvailabilityContext] = None) -> List[ToolSpec]:
        if not self.service.config.enabled:
            return []
        if not self._allowed_chat(context):
            return []
        trusted = context is not None and context.session_id == self.service.agent_id
        can_reset = self._can_reset_session(context)
        tools = []
        for spec in tool_specs():
            if not trusted:
                if spec.name == "agent_reset_session":
                    if not can_reset:
                        continue
                elif spec.name not in CHAT_TOOLS:
                    continue
            if trusted or spec.name == "agent_talk":
                spec.metadata["visibility"] = "visible"
            tools.append(spec)
        return tools

    async def invoke(
        self,
        invocation: ToolInvocation,
        context: Optional[ToolExecutionContext] = None,
    ) -> ToolExecutionResult:
        try:
            if context is None:
                raise PermissionError("Agent 工具需要可信执行上下文。")
            if not self._allowed_chat(context):
                raise PermissionError("当前聊天没有指挥外接 Agent 的权限。")
            self.service.require_agent()
            name, args = invocation.tool_name, invocation.arguments
            trusted = context.session_id == self.service.agent_id
            if name == "agent_reset_session":
                if not self._can_reset_session(context):
                    raise PermissionError("群聊或未显式授权的私聊不支持通过对话重置外部 Agent 会话，请在 WebUI 操作。")
            elif name not in CHAT_TOOLS:
                self.service.require_owner(context.session_id)
            result: Dict[str, Any]
            if name == "agent_talk":
                files_arg = args.get("files")
                if files_arg:
                    result = await messaging.tell(
                        self.service,
                        context.session_id,
                        args["text"],
                        args.get("target", ""),
                        args.get("images", []),
                        files_arg,
                    )
                else:
                    result = await messaging.tell(
                        self.service,
                        context.session_id,
                        args["text"],
                        args.get("target", ""),
                        args.get("images", []),
                    )
            elif name == "agent_status":
                result = self.service.status(chat_id=None if trusted else context.session_id)
            elif name == "agent_cancel":
                result = await self.service.cancel_task(
                    task_id=args.get("task_id", ""),
                    scope_key=args.get("target", "") if trusted else "",
                    caller_chat_id=None if trusted else context.session_id,
                )
            elif name == "agent_reset_session":
                result = await self.service.reset_session(
                    scope_key=args.get("target", "") if trusted else "",
                    caller_chat_id=None if trusted else context.session_id,
                )
            elif name == "agent_chats":
                result = {"chats": messaging.chats(self.service)}
            elif name == "agent_recent":
                result = await messaging.recent(
                    args["target"],
                    args.get("limit", 20),
                    service=self.service,
                    since_hours=float(args.get("since_hours", 0) or 0),
                )
            else:
                raise ValueError(f"未知 Agent 工具：{name}")
            return ToolExecutionResult(
                tool_name=name,
                success=result.get("success", True),
                content=await asyncio.to_thread(json.dumps, result, ensure_ascii=False),
                structured_content=result,
                error_message=result.get("error", ""),
            )
        except (OSError, RuntimeError, ValueError, KeyError, PermissionError):
            return ToolExecutionResult(
                tool_name=invocation.tool_name,
                success=False,
                error_message=traceback.format_exc(),
            )

    async def close(self) -> None:
        """关闭普通聊天不结束独立 Agent。"""
