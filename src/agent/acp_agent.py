"""独立 ACP Agent：按聊天流隔离外部会话、支持并发调度、原生 Plan 追踪与单轮超时保护。"""

from collections import OrderedDict
from contextlib import AsyncExitStack
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Literal, Optional, Sequence, Set, Tuple
from uuid import uuid4

import asyncio
import base64
import hashlib
import json
import os
import time

from src.common.async_work import run_sync_work
from src.common.data_models.message_component_data_model import ImageComponent
from src.common.json_storage import read_json, write_json
from src.common.logger import get_logger
from src.files.provider import FileToolProvider
from src.llm_models.payload_content.context_item import (
    AssistantMessageItem,
    ContextImagePart,
    ContextItem,
    ContextItemBuilder,
    ContextItemMeta,
    ContextTextPart,
    FunctionCallOutputItem,
    ProviderActivityItem,
    ReasoningItem,
    ReasoningRepresentation,
    RoleType,
    SystemMessageItem,
    UserMessageItem,
)

from .acp import ACPConnection, ACPRequestError, desktop_manifest, resolve_resume_method, session_cwd
from .history import AgentHistory
from .mcp_server import ToolMCPServer
from .tracker import (
    DIRECT_SCOPE_KEY,
    SHARED_SCOPE_KEY,
    AgentTaskTracker,
    ScopeActivityState,
)

if TYPE_CHECKING:
    from .service import AgentService

logger = get_logger("agent.acp")

_LEGACY_PENDING_KEY = "__legacy__"
_MAX_PERSISTED_TOOL_OUTPUT_CHARS = 16384

# 仅真正代表任务推进的 ACP sessionUpdate 才会重置无进展静音看门狗；元数据与未知事件不重置。
ACP_PROMPT_ACTIVITY_UPDATES = frozenset(
    {
        "agent_message",
        "agent_message_chunk",
        "agent_thought",
        "agent_thought_chunk",
        "tool_call",
        "tool_call_update",
        "tool_call_content_chunk",
        "terminal_output_chunk",
        "terminal_update",
        "plan",
        "plan_update",
        "plan_removed",
        "compaction_update",
        "compaction_summary_chunk",
    }
)


def _bound_tool_output(raw_value: Any, *, max_chars: int = _MAX_PERSISTED_TOOL_OUTPUT_CHARS) -> str:
    """限制落盘的工具结果 JSON 长度，防止超大工具输出撑爆 rollout 历史与前端内存。"""
    serialized = json.dumps(raw_value, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return serialized
    omitted = len(serialized) - max_chars
    return f"{serialized[:max_chars]}... [truncated {omitted} chars]"


def select_next_runnable_batch(
    inbox: Sequence[Dict[str, Any]],
    *,
    busy_scopes: Set[str],
    scope_resolver: Callable[[str], str],
) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
    """选择首个非忙碌会话的连续同来源待办批次，避免不同群聊与私聊混入同一轮 prompt。"""
    start_index: Optional[int] = None
    selected_scope = ""
    selected_origin = ""
    for index, record in enumerate(inbox):
        origin = str(record.get("reply_to", ""))
        scope_key = scope_resolver(origin)
        if scope_key in busy_scopes:
            continue
        start_index = index
        selected_scope = scope_key
        selected_origin = origin
        break
    if start_index is None:
        return None
    batch: List[Dict[str, Any]] = []
    for record in inbox[start_index:]:
        if str(record.get("reply_to", "")) != selected_origin:
            break
        batch.append(record)
    return selected_scope, batch


class AgentTurnError(RuntimeError):
    """已结束的单轮失败，保留原始错误及可信传话来源用于回报。"""

    def __init__(self, message: str, batch: Sequence[Dict[str, Any]], *, scope_key: str = "") -> None:
        super().__init__(message)
        self.scope_key = scope_key
        self.reply_targets: Dict[str, List[str]] = {}
        for record in batch:
            if record.get("reply_to"):
                self.reply_targets.setdefault(record["reply_to"], []).append(record["id"])


class AcpAgent:
    backend = "acp"

    def __init__(self, service: "AgentService") -> None:
        self.service = service
        self.history = AgentHistory(service.root)
        self.tracker = AgentTaskTracker()
        self.inbox: List[Dict[str, Any]] = []
        self.pending_turns: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self.backend_state: Dict[str, Any] = {}
        self._backends: Dict[str, Any] = {}
        self.config = service.config.model_copy(deep=True)
        self.connection: Optional[ACPConnection] = None
        self.mcp: Optional[ToolMCPServer] = None
        self._mount: Optional[Dict[str, Any]] = None
        self._remote_cwd: str = ""
        self.capabilities: Dict[str, Any] = {}
        self._connected_session_id: Optional[str] = None
        self._open_sessions: OrderedDict[str, str] = OrderedDict()
        self._session_to_scope: Dict[str, str] = {}
        self._active_scopes: Set[str] = set()
        self._replaying_sessions: Set[str] = set()
        self._scope_activity_events: Dict[str, asyncio.Event] = {}

    @property
    def uses_per_chat_sessions(self) -> bool:
        return self.config.connection != "dsh_desktop" and self.config.session_scope == "per_chat"

    @property
    def effective_max_concurrent_turns(self) -> int:
        if not self.uses_per_chat_sessions:
            return 1
        return max(1, self.config.max_concurrent_turns)

    @property
    def state(self) -> ScopeActivityState:
        return self.tracker.aggregate_state()

    @property
    def pending(self) -> Optional[Dict[str, Any]]:
        if not self.pending_turns:
            return None
        return next(iter(self.pending_turns.values()))

    @property
    def external_session_id(self) -> Optional[str]:
        if self._connected_session_id:
            return self._connected_session_id
        session_id = self.backend_state.get("session_id")
        return session_id if isinstance(session_id, str) and session_id else None

    def scope_key_for(self, reply_to: str) -> str:
        if not self.uses_per_chat_sessions:
            return SHARED_SCOPE_KEY
        return reply_to if reply_to else DIRECT_SCOPE_KEY

    def chat_id_for_scope(self, scope_key: str) -> str:
        if scope_key in {SHARED_SCOPE_KEY, DIRECT_SCOPE_KEY, _LEGACY_PENDING_KEY}:
            return ""
        return scope_key

    async def load(self) -> None:
        await asyncio.to_thread(self.history.load)
        path = self.history.root / "state.json"
        if await asyncio.to_thread(path.exists):
            state = await asyncio.to_thread(read_json, path)
            self.inbox, self._backends = state["inbox"], state["backends"]
            if self.state_key in self._backends:
                current = self._backends[self.state_key]
                self.backend_state = current["backend_state"]
                raw_pending_turns = current.get("pending_turns")
                if isinstance(raw_pending_turns, dict):
                    self.pending_turns = {
                        str(key): dict(value) for key, value in raw_pending_turns.items() if isinstance(value, dict)
                    }
                legacy_pending = current.get("pending")
                if isinstance(legacy_pending, dict) and not self.pending_turns:
                    self.pending_turns[_LEGACY_PENDING_KEY] = dict(legacy_pending)
        self.tracker.restore_state(self.inbox, self.backend_state, self.scope_key_for)

    async def save(self) -> None:
        async with self._lock:
            self._backends[self.state_key] = {
                "pending": deepcopy(self.pending),
                "pending_turns": deepcopy(self.pending_turns),
                "backend_state": deepcopy(self.backend_state),
            }
            state = {"inbox": deepcopy(self.inbox), "backends": deepcopy(self._backends)}
            await run_sync_work(write_json, self.history.root / "state.json", state)

    async def enqueue(
        self,
        text: str,
        images: Sequence[ImageComponent] = (),
        *,
        kind: Literal["user", "system"] = "user",
        reply_to: str = "",
    ) -> str:
        builder = ContextItemBuilder().add_text_content(text)
        for image in images:
            # 接口中的图片已校验、存入工作区；上下文直接带实际图像。
            from io import BytesIO
            from PIL import Image

            def image_format(data: bytes) -> str:
                with Image.open(BytesIO(data)) as decoded:
                    fmt = decoded.format
                    if not isinstance(fmt, str) or not fmt:
                        raise ValueError("无法识别图片格式")
                    return fmt.lower()

            fmt = await asyncio.to_thread(image_format, image.binary_data)
            builder.add_image_content(fmt, base64.b64encode(image.binary_data).decode())
        scope_key = self.scope_key_for(reply_to)
        record = await self.record(kind, [builder.build()], scope_key=scope_key, chat_id=reply_to)
        if reply_to:
            record["reply_to"] = reply_to
        self.inbox.append(record)
        self.tracker.register_queued(record["id"], scope_key, reply_to, text)
        await self.save()
        if kind == "user":
            await self.service.resume_after_error()
        self.service._wake.set()
        return record["id"]

    async def record(
        self,
        kind: str,
        items: Sequence[ContextItem],
        *,
        scope_key: str = "",
        chat_id: str = "",
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "id": uuid4().hex,
            "time": datetime.now().astimezone().isoformat(),
            "kind": kind,
            "items": await asyncio.to_thread(self.history.pack, items),
        }
        if scope_key:
            payload["scope_key"] = scope_key
        if chat_id:
            payload["chat_id"] = chat_id
        return payload

    @property
    def desktop_manifest(self) -> Path:
        return desktop_manifest(self.config)

    @property
    def state_key(self) -> str:
        # 每个 Desktop 桥接文件对应独立 Host，测试实例和正式实例不能共用会话 ID。
        return (
            "acp_desktop:" + os.path.normcase(str(self.desktop_manifest))
            if self.config.connection == "dsh_desktop"
            else self.backend
        )

    def _session_record(self, scope_key: str) -> Dict[str, Any]:
        if scope_key == SHARED_SCOPE_KEY:
            return self.backend_state
        sessions = self.backend_state.setdefault("sessions", {})
        return sessions.setdefault(scope_key, {})

    async def _evict_excess_sessions(self) -> None:
        max_sessions = max(1, self.config.max_chat_sessions)
        while len(self._open_sessions) >= max_sessions:
            victim_scope: Optional[str] = None
            victim_sid = ""
            for candidate_scope, candidate_sid in self._open_sessions.items():
                if candidate_scope not in self._active_scopes:
                    victim_scope = candidate_scope
                    victim_sid = candidate_sid
                    break
            if victim_scope is None:
                return
            self._open_sessions.pop(victim_scope, None)
            self._session_to_scope.pop(victim_sid, None)
            sessions = self.backend_state.get("sessions")
            if isinstance(sessions, dict):
                sessions.pop(victim_scope, None)
            self.tracker.bind_session(victim_scope, None)
            if (
                self.connection is not None
                and self.connection.failure is None
                and "close" in self.capabilities.get("sessionCapabilities", {})
            ):
                try:
                    await self.connection.request(
                        "session/close",
                        {"sessionId": victim_sid},
                        min(self.config.acp_timeout, 2),
                    )
                except Exception:
                    logger.debug("关闭最旧空闲 ACP 会话失败: session=%s", victim_sid, exc_info=True)

    async def connect(self, scope_key: Optional[str] = None) -> str:
        resolved_scope = scope_key if scope_key is not None else self.scope_key_for("")
        async with self._connect_lock:
            if self.connection is not None and self.connection.failure is not None:
                await self.close()

            if self.connection is None:
                cwd = (
                    await asyncio.to_thread(Path(self.config.acp_cwd).expanduser().resolve)
                    if self.config.acp_cwd
                    else self.history.root / "workspace"
                )
                remote_cwd = session_cwd(self.config, cwd)
                await asyncio.to_thread(cwd.mkdir, parents=True, exist_ok=True)
                if self.backend_state.get("cwd", remote_cwd) != remote_cwd:
                    raise ValueError("ACP 会话的主机工作目录已改变，请恢复原工作目录再连接。")
                from .provider import AgentToolProvider

                self.mcp = ToolMCPServer(
                    [AgentToolProvider(self.service), FileToolProvider()],
                    self.service.agent_id,
                    self.config.acp_timeout,
                    port=self.config.mcp_port,
                )
                connection = ACPConnection(self._update)
                self.connection = connection
                try:
                    self._mount = await self.mcp.start()
                    self._remote_cwd = remote_cwd
                    self.capabilities = await connection.initialize(
                        self.config,
                        cwd,
                        "maibot-agent",
                        mcp_port=self.mcp.port,
                    )
                except BaseException:
                    await self.close()
                    raise

            if resolved_scope in self._open_sessions:
                sid = self._open_sessions[resolved_scope]
                self._open_sessions.move_to_end(resolved_scope)
                self._connected_session_id = sid
                return sid

            connection = self.connection
            mount = self._mount
            if connection is None or mount is None:
                raise RuntimeError("ACP 连接未就绪")
            try:
                if self.uses_per_chat_sessions:
                    await self._evict_excess_sessions()
                entry = self._session_record(resolved_scope)
                saved_sid = entry.get("session_id")
                resume_method = resolve_resume_method(self.capabilities)
                if saved_sid and resume_method is None:
                    raise ValueError(
                        "外部 Agent 未声明 session/resume 或 session/load 能力，不能恢复已记录的会话；"
                        "如需重新开始请先重置该会话"
                    )
                if saved_sid and resume_method == "load":
                    self._replaying_sessions.add(saved_sid)
                    self._session_to_scope[saved_sid] = resolved_scope
                try:
                    if saved_sid and resume_method == "load":
                        session = await connection.open_session(
                            self._remote_cwd,
                            mount,
                            saved_sid,
                            self.config.acp_timeout,
                            resume_method="load",
                        )
                    else:
                        session = await connection.open_session(
                            self._remote_cwd,
                            mount,
                            saved_sid,
                            self.config.acp_timeout,
                        )
                finally:
                    if saved_sid and resume_method == "load":
                        self._replaying_sessions.discard(saved_sid)
                connected_session_id = saved_sid if saved_sid else session["sessionId"]
                if not isinstance(connected_session_id, str) or not connected_session_id:
                    raise ValueError("ACP 会话未返回 sessionId")
                self._connected_session_id = connected_session_id
                self._open_sessions[resolved_scope] = connected_session_id
                self._session_to_scope[connected_session_id] = resolved_scope
                if not saved_sid:
                    # 新会话不能沿用旧会话的提示词同步标记。
                    entry.pop("policy", None)
                if resume_method is not None:
                    entry["session_id"] = connected_session_id
                entry["updated_at"] = time.time()
                self.backend_state["cwd"] = self._remote_cwd
                if resolved_scope == SHARED_SCOPE_KEY and resume_method is not None:
                    self.backend_state["session_id"] = connected_session_id
                self.tracker.bind_session(
                    resolved_scope,
                    connected_session_id,
                    chat_id=self.chat_id_for_scope(resolved_scope),
                )
                await self.save()
                await connection.select_model(self.config, session, connected_session_id)
                return connected_session_id
            except BaseException:
                if not self._open_sessions:
                    await self.close()
                raise

    def _pulse_prompt_activity(self, scope_key: str) -> None:
        event = self._scope_activity_events.get(scope_key)
        if event is not None:
            event.set()

    async def _record_plan_change(
        self,
        scope_key: str,
        session_id: str,
        chat_id: str,
        changed_plan: List[Dict[str, Any]],
    ) -> None:
        completed_count = sum(1 for entry in changed_plan if entry["status"] == "completed")
        summary = f"{completed_count}/{len(changed_plan)}"
        item = ProviderActivityItem(
            meta=ContextItemMeta.create(logical_turn_id=session_id),
            action_type="plan",
            call_id=f"plan:{session_id}",
            display_summary=summary,
            provider_type="acp",
            status="completed" if changed_plan and completed_count == len(changed_plan) else "in_progress",
        )
        record = await self.record("step", [item], scope_key=scope_key, chat_id=chat_id)
        raw = record["items"][0]
        raw["display_kind"] = "plan"
        raw["plan_entries"] = changed_plan
        await self.history.append(record)

    @staticmethod
    def _extract_block_text(content: Any) -> str:
        if isinstance(content, dict) and content.get("type") == "text":
            text = content.get("text")
            return text if isinstance(text, str) else ""
        if isinstance(content, list):
            parts = [
                block["text"]
                for block in content
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
            ]
            return "".join(parts)
        return ""

    async def _update(self, params: Dict[str, Any]) -> None:
        session_id = params.get("sessionId")
        if not isinstance(session_id, str):
            return
        scope_key = self._session_to_scope.get(session_id)
        if scope_key is None:
            return
        chat_id = self.chat_id_for_scope(scope_key)
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if not isinstance(kind, str):
            return

        meta = params.get("_meta")
        is_replay = (isinstance(meta, dict) and meta.get("isReplay") is True) or (
            session_id in self._replaying_sessions
        )

        # 回放期间屏蔽历史消息/思考/工具流，防止 session/load 重复写入 rollout 或干扰在途计时；
        # 但仍允许静默刷新 plan 与 usage 状态。
        if is_replay:
            if kind == "plan" and isinstance(update.get("entries"), list):
                self.tracker.update_plan(scope_key, update["entries"])
            elif kind == "plan_update":
                plan_obj = update.get("plan")
                if isinstance(plan_obj, dict):
                    if plan_obj.get("type") == "items" and isinstance(plan_obj.get("entries"), list):
                        self.tracker.update_plan(scope_key, plan_obj["entries"])
                    elif plan_obj.get("type") == "markdown" and isinstance(plan_obj.get("content"), str):
                        self.tracker.update_plan_markdown(scope_key, plan_obj["content"])
            elif kind == "plan_removed":
                self.tracker.clear_plan(scope_key)
            elif kind == "usage_update":
                self.tracker.note_usage(scope_key, update)
            return

        if kind in {"agent_message_chunk", "agent_thought_chunk", "agent_message", "agent_thought"}:
            content = update.get("content")
            is_thought = kind in {"agent_thought_chunk", "agent_thought"}
            text_value = self._extract_block_text(content)
            if text_value:
                self.tracker.note_activity(scope_key)
                self._pulse_prompt_activity(scope_key)
                if is_thought:
                    self.tracker.note_thought(scope_key, text_value)
                meta_item = ContextItemMeta.create(logical_turn_id=str(update.get("messageId", session_id)))
                # 流式片段必须原样保存；完整响应的归一化会吞掉片段间的空格和换行。
                items: List[ContextItem] = [
                    ReasoningItem(
                        meta=meta_item,
                        text_parts=(text_value,),
                        representation=ReasoningRepresentation.RAW_TEXT,
                    )
                    if is_thought
                    else AssistantMessageItem(meta=meta_item, parts=(ContextTextPart(text_value),))
                ]
            elif isinstance(content, dict) and content.get("type") == "image":
                self.tracker.note_activity(scope_key)
                self._pulse_prompt_activity(scope_key)
                items = [
                    ContextItemBuilder()
                    .set_role(RoleType.Assistant)
                    .add_image_content(content["mimeType"].split("/")[-1], content["data"])
                    .build()
                ]
            else:
                return
            record = await self.record("step", items, scope_key=scope_key, chat_id=chat_id)
            if text_value:
                stream_kind = "agent_thought_chunk" if is_thought else "agent_message_chunk"
                message_key = f"{scope_key}:{stream_kind}:{update.get('messageId') or session_id}"
                await self.history.append(record, stream_key=message_key)
            else:
                await self.history.append(record)
        elif kind in {"tool_call", "tool_call_update"}:
            self._pulse_prompt_activity(scope_key)
            status = update.get("status", "pending")
            title = update.get("title", update["toolCallId"])
            self.tracker.note_tool_update(scope_key, title=title, status=status)
            item = ProviderActivityItem(
                meta=ContextItemMeta.create(),
                action_type="tool",
                call_id=update["toolCallId"],
                display_summary=title,
                provider_type="acp",
                status=status,
            )
            record = await self.record("step", [item], scope_key=scope_key, chat_id=chat_id)
            raw = record["items"][0]
            if kind == "tool_call":
                raw["tool_call"] = {"func_name": title, "args": update.get("rawInput", {})}
            else:
                raw.update(
                    tool_name=title,
                    success=status != "failed",
                    output=_bound_tool_output(update.get("rawOutput", update.get("content", update))),
                )
                # 使用现有 WebUI 的结果卡片，但不把外部协议事件误当成本体函数调用。
                raw["display_kind"] = "tool_result"
            await self.history.append(record)
        elif kind == "plan":
            raw_entries = update.get("entries")
            if not isinstance(raw_entries, list):
                return
            self._pulse_prompt_activity(scope_key)
            changed_plan = self.tracker.update_plan(scope_key, raw_entries)
            if changed_plan is None:
                return
            await self._record_plan_change(scope_key, session_id, chat_id, changed_plan)
        elif kind == "plan_update":
            plan_obj = update.get("plan")
            if not isinstance(plan_obj, dict):
                return
            self._pulse_prompt_activity(scope_key)
            changed_plan = None
            if plan_obj.get("type") == "items" and isinstance(plan_obj.get("entries"), list):
                changed_plan = self.tracker.update_plan(scope_key, plan_obj["entries"])
            elif plan_obj.get("type") == "markdown" and isinstance(plan_obj.get("content"), str):
                changed_plan = self.tracker.update_plan_markdown(scope_key, plan_obj["content"])
            if changed_plan is None:
                return
            await self._record_plan_change(scope_key, session_id, chat_id, changed_plan)
        elif kind == "plan_removed":
            self._pulse_prompt_activity(scope_key)
            if self.tracker.clear_plan(scope_key):
                await self._record_plan_change(scope_key, session_id, chat_id, [])
        elif kind == "usage_update":
            # usage_update 属于统计元数据，不重置无进展看门狗。
            self.tracker.note_usage(scope_key, update)
        elif kind in ACP_PROMPT_ACTIVITY_UPDATES:
            self.tracker.note_activity(scope_key)
            self._pulse_prompt_activity(scope_key)

    @staticmethod
    async def _await_prompt_with_watchdogs(
        task: asyncio.Task[Any],
        *,
        activity_event: asyncio.Event,
        turn_timeout: float,
        idle_timeout: float,
    ) -> Tuple[Any, Optional[str]]:
        """等待单轮 session/prompt 完成，同时监测总超时与基于真实进展的静音看门狗。"""
        if turn_timeout <= 0 and idle_timeout <= 0:
            return await asyncio.shield(task), None
        loop = asyncio.get_running_loop()
        turn_deadline = loop.time() + turn_timeout if turn_timeout > 0 else None
        idle_deadline = loop.time() + idle_timeout if idle_timeout > 0 else None
        while not task.done():
            now = loop.time()
            if turn_deadline is not None and now >= turn_deadline:
                return None, "turn"
            if idle_deadline is not None and now >= idle_deadline:
                return None, "idle"
            waits: List[float] = []
            if turn_deadline is not None:
                waits.append(max(0.0, turn_deadline - now))
            if idle_deadline is not None:
                waits.append(max(0.0, idle_deadline - now))
            step_timeout = min(waits)
            activity_event.clear()
            activity_waiter = asyncio.create_task(activity_event.wait())
            try:
                done, _pending = await asyncio.wait(
                    {task, activity_waiter},
                    timeout=step_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                if not activity_waiter.done():
                    activity_waiter.cancel()
                await asyncio.gather(activity_waiter, return_exceptions=True)
            if task in done:
                return task.result(), None
            if activity_waiter in done and idle_timeout > 0:
                idle_deadline = loop.time() + idle_timeout
                continue
            now_after = loop.time()
            if turn_deadline is not None and now_after >= turn_deadline:
                return None, "turn"
            if idle_deadline is not None and now_after >= idle_deadline:
                return None, "idle"
        return task.result(), None

    async def _cancel_prompt(self, scope_key: str, session_id: str, prompt: asyncio.Task[Any]) -> None:
        connection = self.connection
        if connection is None:
            raise RuntimeError("ACP 连接未就绪")
        await connection.notify("session/cancel", {"sessionId": session_id})
        grace = min(self.config.acp_timeout, 2) if self.service._closing else self.config.acp_timeout
        try:
            await asyncio.wait_for(asyncio.shield(prompt), grace)
        except asyncio.TimeoutError:
            if len(self._active_scopes) <= 1 or self.service._closing:
                await connection.close(1)
                raise RuntimeError("ACP 未确认取消，连接已关闭；不会重发原任务") from None
            # 其他并发聊天仍在使用同一连接：仅摘除失控会话，避免波及健康的并发回合。
            self._open_sessions.pop(scope_key, None)
            self._session_to_scope.pop(session_id, None)
            logger.warning(
                "ACP 会话未在 %.1fs 内确认取消，已摘除该会话映射: scope=%s session=%s", grace, scope_key, session_id
            )

    async def _drain_uncertain_pending(self, scope_key: str) -> Set[str]:
        """清理上次进程中断遗留的同会话在途标记，防止重发不确定结果的历史任务。"""
        drained_ids: Set[str] = set()
        keys_to_clear = [key for key in (scope_key, _LEGACY_PENDING_KEY) if key in self.pending_turns]
        if not keys_to_clear:
            return drained_ids
        for key in keys_to_clear:
            entry = self.pending_turns.pop(key)
            for item_id in entry.get("input_ids", []):
                if isinstance(item_id, str):
                    drained_ids.add(item_id)
        if drained_ids:
            self.inbox = [record for record in self.inbox if record["id"] not in drained_ids]
        warning = (
            ContextItemBuilder()
            .add_text_content(
                "上次 ACP 回合在进程中断前未确认结束，执行结果未知，未重发原任务。请检查外部会话及原桌面操作 ID。",
            )
            .build()
        )
        await self.history.append(
            await self.record("step", [warning], scope_key=scope_key, chat_id=self.chat_id_for_scope(scope_key))
        )
        await self.save()
        return drained_ids

    def select_next_runnable_batch(self, *, busy_scopes: Set[str]) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
        return select_next_runnable_batch(self.inbox, busy_scopes=busy_scopes, scope_resolver=self.scope_key_for)

    async def run_turn(self) -> None:
        selected = self.select_next_runnable_batch(busy_scopes=set(self._active_scopes))
        if selected is None:
            return
        scope_key, batch = selected
        await self.run_batch(scope_key, batch)

    async def run_batch(self, scope_key: str, batch: List[Dict[str, Any]]) -> None:
        self._active_scopes.add(scope_key)
        task_ids: List[str] = []
        finished_recorded = False
        try:
            drained = await self._drain_uncertain_pending(scope_key)
            if drained:
                batch = [record for record in batch if record["id"] not in drained]
            if not batch:
                return
            origin = str(batch[0].get("reply_to", ""))
            session_id = await self.connect(scope_key)
            entry = self._session_record(scope_key)
            items = await asyncio.to_thread(self.history.unpack, [item for record in batch for item in record["items"]])
            prompt: List[Dict[str, Any]] = []
            # ACP prompt 传递接入说明，不冒充外部 harness 的系统消息。
            # 按会话分别记录内容哈希，确保新会话和资料变更后都能收到最新说明。
            policy = await asyncio.to_thread(self.service.policy)
            policy_key = hashlib.sha256(policy.encode()).hexdigest()
            if entry.get("policy") != policy_key:
                prompt.append({"type": "text", "text": policy})
            prompt.append({"type": "text", "text": await self.service.context()})
            for item in items:
                if not isinstance(
                    item, (SystemMessageItem, UserMessageItem, AssistantMessageItem, FunctionCallOutputItem)
                ):
                    raise TypeError(f"ACP 输入不支持的上下文项: {type(item).__name__}")
                for part in item.parts:
                    if isinstance(part, ContextImagePart):
                        if not self.capabilities.get("promptCapabilities", {}).get("image", False):
                            raise ValueError("ACP 当前模型路由未声明图片输入能力，任务保留在队列中")
                        prompt.append(
                            {"type": "image", "data": part.image_base64, "mimeType": "image/" + part.image_format}
                        )
                    elif isinstance(part, ContextTextPart):
                        prompt.append({"type": "text", "text": part.text})

            task_ids = [record["id"] for record in batch]
            self.pending_turns[scope_key] = {"input_ids": list(task_ids), "chat_id": origin}
            await self.save()
            for record in batch:
                if "scope_key" not in record:
                    record["scope_key"] = scope_key
                if origin and "chat_id" not in record:
                    record["chat_id"] = origin
                await self.history.append(record)
                if record in self.inbox:
                    self.inbox.remove(record)
            await self.save()
            self.tracker.mark_running(scope_key, origin, task_ids, session_id)

            connection = self.connection
            if connection is None:
                raise RuntimeError("ACP 连接未就绪")
            turn_timeout = self.config.acp_turn_timeout
            idle_timeout = self.config.acp_idle_timeout
            activity_event = asyncio.Event()
            self._scope_activity_events[scope_key] = activity_event
            task = asyncio.create_task(
                connection.request("session/prompt", {"sessionId": session_id, "prompt": prompt}),
                name=f"agent.acp.prompt.{scope_key[:12]}",
            )
            try:
                result, timeout_reason = await self._await_prompt_with_watchdogs(
                    task,
                    activity_event=activity_event,
                    turn_timeout=turn_timeout,
                    idle_timeout=idle_timeout,
                )
                if timeout_reason is not None:
                    try:
                        await self._cancel_prompt(scope_key, session_id, task)
                    except Exception:
                        logger.warning(
                            "ACP 超时后取消未确认: scope=%s reason=%s", scope_key, timeout_reason, exc_info=True
                        )
                    entry["policy"] = policy_key
                    self.backend_state["stop_reason"] = "timeout"
                    self.pending_turns.pop(scope_key, None)
                    timeout_error = (
                        f"外接 Agent 连续无真实进展超过 {idle_timeout:g}s，已发送 session/cancel 中止本轮任务"
                        if timeout_reason == "idle"
                        else f"外接 Agent 单轮执行超过 {turn_timeout:g}s 超时，已发送 session/cancel 中止本轮任务"
                    )
                    self.tracker.mark_finished(
                        scope_key,
                        task_ids,
                        status="timed_out",
                        stop_reason="timeout",
                        error=timeout_error,
                    )
                    finished_recorded = True
                    await self.save()
                    raise AgentTurnError(timeout_error, batch, scope_key=scope_key)
            except ACPRequestError as exc:
                # 对端已明确结束此请求；保留部分输出，不把失败回合当作在途任务重放。
                self.backend_state["stop_reason"] = "error"
                self.pending_turns.pop(scope_key, None)
                self.tracker.mark_finished(scope_key, task_ids, status="failed", stop_reason="error", error=str(exc))
                finished_recorded = True
                await self.save()
                raise AgentTurnError(str(exc), batch, scope_key=scope_key) from exc
            except asyncio.CancelledError:
                await self._cancel_prompt(scope_key, session_id, task)
                entry["policy"] = policy_key
                self.backend_state["stop_reason"] = "cancelled"
                self.pending_turns.pop(scope_key, None)
                self.tracker.mark_finished(
                    scope_key,
                    task_ids,
                    status="cancelled",
                    stop_reason="cancelled",
                    error="任务已取消",
                )
                finished_recorded = True
                await self.save()
                raise
            finally:
                self._scope_activity_events.pop(scope_key, None)
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

            entry["policy"] = policy_key
            entry["updated_at"] = time.time()
            self.backend_state["stop_reason"] = result["stopReason"]
            self.pending_turns.pop(scope_key, None)
            await self.save()
            if result["stopReason"] != "end_turn":
                # 已收到最终回执，保留输出并清除在途标记；报告单轮失败，不重发原任务。
                stop_error = f"外接 Agent 未正常完成：{result['stopReason']}，已有输出已保留，原任务不会自动重发"
                self.tracker.mark_finished(
                    scope_key,
                    task_ids,
                    status="failed",
                    stop_reason=result["stopReason"],
                    error=stop_error,
                )
                finished_recorded = True
                raise AgentTurnError(stop_error, batch, scope_key=scope_key)
            self.tracker.mark_finished(scope_key, task_ids, status="completed", stop_reason="end_turn")
            finished_recorded = True
        except BaseException as exc:
            if task_ids and not finished_recorded:
                self.tracker.mark_finished(scope_key, task_ids, status="failed", error=str(exc))
            raise
        finally:
            self._active_scopes.discard(scope_key)
            await self.history.flush()

    async def cancel_queued(self, task_id: str, *, chat_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """从待处理队列中移除指定任务并记录取消状态。"""
        target_record: Optional[Dict[str, Any]] = None
        for record in self.inbox:
            if record.get("id") == task_id:
                target_record = record
                break
        if target_record is None:
            return None
        origin = str(target_record.get("reply_to", ""))
        if chat_id is not None and origin != chat_id:
            raise PermissionError("普通聊天只能取消当前聊天发起的任务。")
        self.inbox.remove(target_record)
        self.tracker.mark_queued_cancelled(task_id)
        await self.save()
        return {
            "cancelled": True,
            "stage": "queued",
            "task_id": task_id,
            "scope_key": self.scope_key_for(origin),
            "chat_id": origin,
        }

    async def reset_scope(self, scope_key: str) -> Dict[str, Any]:
        """显式重置指定会话的外部 ACP 绑定，使下一轮任务开启全新外部会话。"""
        async with self._connect_lock:
            previous_sid = self._open_sessions.pop(scope_key, None)
            if previous_sid is not None:
                self._session_to_scope.pop(previous_sid, None)
                if self._connected_session_id == previous_sid:
                    self._connected_session_id = next(reversed(self._open_sessions.values()), None)
            if scope_key == SHARED_SCOPE_KEY:
                stored = self.backend_state.pop("session_id", None)
                if previous_sid is None and isinstance(stored, str):
                    previous_sid = stored
                self.backend_state.pop("policy", None)
            else:
                sessions = self.backend_state.get("sessions")
                if isinstance(sessions, dict):
                    removed = sessions.pop(scope_key, None)
                    if previous_sid is None and isinstance(removed, dict):
                        stored = removed.get("session_id")
                        if isinstance(stored, str):
                            previous_sid = stored
            self.pending_turns.pop(scope_key, None)
            self.tracker.clear_scope(scope_key)
            if (
                previous_sid is not None
                and self.connection is not None
                and self.connection.failure is None
                and "close" in self.capabilities.get("sessionCapabilities", {})
            ):
                try:
                    await self.connection.request(
                        "session/close",
                        {"sessionId": previous_sid},
                        min(self.config.acp_timeout, 2),
                    )
                except Exception:
                    logger.debug("重置会话时关闭外部 ACP 会话失败: session=%s", previous_sid, exc_info=True)
            await self.save()
            return {
                "reset": True,
                "scope_key": scope_key,
                "chat_id": self.chat_id_for_scope(scope_key),
                "previous_session_id": previous_sid,
            }

    async def close(self) -> None:
        try:
            await self.history.flush()
        finally:
            connection, mcp = self.connection, self.mcp
            open_sids = list(self._open_sessions.values())
            if self._connected_session_id and self._connected_session_id not in open_sids:
                open_sids.append(self._connected_session_id)
            self._open_sessions.clear()
            self._session_to_scope.clear()
            self._active_scopes.clear()
            self._connected_session_id = None
            self._mount = None
            self.connection, self.mcp = None, None
            async with AsyncExitStack() as cleanup:
                cleanup.push_async_callback(self.save)
                if mcp is not None:
                    cleanup.push_async_callback(mcp.close)
                if connection is not None:
                    cleanup.push_async_callback(connection.close, 1)
                    if connection.failure is None and "close" in self.capabilities.get("sessionCapabilities", {}):
                        for session_id in open_sids:
                            try:
                                await connection.request(
                                    "session/close",
                                    {"sessionId": session_id},
                                    min(self.config.acp_timeout, 2),
                                )
                            except Exception:
                                logger.debug("关闭 ACP 会话失败: session=%s", session_id, exc_info=True)
