"""独立 ACP Agent：按聊天流隔离、多聊并发调度、混合兜底回传、双向文件传输、原生 Plan 追踪与单轮超时保护。"""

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

from .acp import ACPConnection, ACPRequestError, desktop_manifest, session_cwd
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

DEFAULT_SCOPE_KEY = DIRECT_SCOPE_KEY
_LEGACY_PENDING_KEY = "__legacy__"


def select_same_origin_batch(inbox: Sequence[Dict[str, Any]], *, isolated: bool) -> List[Dict[str, Any]]:
    """仅合并连续同来源（相同 reply_to）的待办项，防止不同群聊与私聊混入同一轮 prompt。"""
    if not inbox:
        return []
    if isolated:
        return [inbox[0]]
    origin = str(inbox[0].get("reply_to", ""))
    batch: List[Dict[str, Any]] = []
    for record in inbox:
        if str(record.get("reply_to", "")) != origin:
            break
        batch.append(record)
    return batch


def select_next_runnable_batch(
    inbox: Sequence[Dict[str, Any]],
    *,
    busy_scopes: Set[str],
    scope_resolver: Callable[[str], str],
    isolated: bool = False,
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
    if isolated:
        return selected_scope, [inbox[start_index]]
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
        self._reply_chunks: Dict[str, List[str]] = {}
        self._reply_files: Dict[str, List[Dict[str, Any]]] = {}
        self._relayed_targets: Dict[str, Set[str]] = {}
        self._relayed_file_names: Dict[str, Set[str]] = {}

    @property
    def host_delivers_reply(self) -> bool:
        return self.config.reply_delivery == "host"

    @property
    def uses_per_chat_sessions(self) -> bool:
        return (
            not self.host_delivers_reply
            and self.config.connection != "dsh_desktop"
            and self.config.session_scope == "per_chat"
        )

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

    @staticmethod
    def _extract_ref_basenames(refs: Sequence[str]) -> Set[str]:
        names: Set[str] = set()
        for raw in refs:
            if not isinstance(raw, str):
                continue
            cleaned = raw.strip().split("?", 1)[0].split("#", 1)[0].rstrip("/")
            if not cleaned:
                continue
            base = cleaned.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].strip().lower()
            if base:
                names.add(base)
        return names

    def note_agent_relay(
        self,
        target: str,
        *,
        file_refs: Sequence[str] = (),
        image_refs: Sequence[str] = (),
    ) -> None:
        if not target:
            return
        target_scope = self.scope_key_for(target)
        active_scope: Optional[str] = None
        if target_scope in self._active_scopes:
            active_scope = target_scope
        elif SHARED_SCOPE_KEY in self._active_scopes:
            active_scope = SHARED_SCOPE_KEY
        if active_scope is None:
            return
        self._relayed_targets.setdefault(active_scope, set()).add(target)
        basenames = self._extract_ref_basenames((*file_refs, *image_refs))
        if basenames:
            self._relayed_file_names.setdefault(active_scope, set()).update(basenames)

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
        files: Sequence[Dict[str, Any]] = (),
    ) -> str:
        builder = ContextItemBuilder().add_text_content(text)
        for image in images:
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
        if files:
            record["files"] = [dict(item) for item in files]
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
        isolated = self.host_delivers_reply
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
                if not isolated and self.backend_state.get("cwd", remote_cwd) != remote_cwd:
                    raise ValueError("ACP 会话的主机工作目录已改变，请恢复原工作目录再连接。")
                connection = ACPConnection(self._update)
                self.connection = connection
                try:
                    if not isolated:
                        from .provider import AgentToolProvider

                        self.mcp = ToolMCPServer(
                            [AgentToolProvider(self.service), FileToolProvider()],
                            self.service.agent_id,
                            self.config.acp_timeout,
                            port=self.config.mcp_port,
                        )
                    self._mount = await self.mcp.start() if self.mcp is not None else None
                    self._remote_cwd = remote_cwd
                    self.capabilities = await connection.initialize(
                        self.config,
                        cwd,
                        "maibot-agent",
                        mcp_port=self.mcp.port if self.mcp else None,
                        require_http_mcp=not isolated,
                    )
                except BaseException:
                    await self.close()
                    raise

            connection = self.connection
            if connection is None:
                raise RuntimeError("ACP 连接未就绪")

            if isolated:
                try:
                    session = await connection.open_session(
                        self._remote_cwd, self._mount, None, self.config.acp_timeout
                    )
                    sid = session["sessionId"]
                    if not isinstance(sid, str) or not sid:
                        raise ValueError("ACP 会话未返回 sessionId")
                    self._connected_session_id = sid
                    self._open_sessions[resolved_scope] = sid
                    self._session_to_scope[sid] = resolved_scope
                    await connection.select_model(self.config, session, sid)
                    return sid
                except BaseException:
                    await self.close()
                    raise

            if resolved_scope in self._open_sessions:
                sid = self._open_sessions[resolved_scope]
                self._open_sessions.move_to_end(resolved_scope)
                self._connected_session_id = sid
                self.backend_state["session_id"] = sid
                return sid

            try:
                if self.uses_per_chat_sessions:
                    await self._evict_excess_sessions()
                entry = self._session_record(resolved_scope)
                saved_sid = entry.get("session_id")
                can_resume = "resume" in self.capabilities.get("sessionCapabilities", {})
                if saved_sid and not can_resume:
                    saved_sid = None
                    entry.pop("session_id", None)
                try:
                    session = await connection.open_session(
                        self._remote_cwd,
                        self._mount,
                        saved_sid,
                        self.config.acp_timeout,
                    )
                except ACPRequestError as exc:
                    if not saved_sid:
                        raise
                    logger.warning(
                        "ACP session/resume 失败，回退为新建会话: scope=%s session=%s error=%s",
                        resolved_scope,
                        saved_sid,
                        exc,
                    )
                    saved_sid = None
                    entry.pop("session_id", None)
                    session = await connection.open_session(
                        self._remote_cwd,
                        self._mount,
                        None,
                        self.config.acp_timeout,
                    )
                connected_session_id = saved_sid if saved_sid else session["sessionId"]
                if not isinstance(connected_session_id, str) or not connected_session_id:
                    raise ValueError("ACP 会话未返回 sessionId")
                self._connected_session_id = connected_session_id
                self._open_sessions[resolved_scope] = connected_session_id
                self._session_to_scope[connected_session_id] = resolved_scope
                if not saved_sid:
                    entry.pop("policy", None)
                if can_resume:
                    entry["session_id"] = connected_session_id
                entry["updated_at"] = time.time()
                self.backend_state["cwd"] = self._remote_cwd
                if resolved_scope == SHARED_SCOPE_KEY and can_resume:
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

    async def _update(self, params: Dict[str, Any]) -> None:
        session_id = params.get("sessionId")
        if not isinstance(session_id, str):
            return
        scope_key = self._session_to_scope.get(session_id)
        if scope_key is None:
            return
        chat_id = self.chat_id_for_scope(scope_key)
        update = params["update"]
        kind = update["sessionUpdate"]
        if kind in {"agent_message_chunk", "agent_thought_chunk"}:
            self.tracker.note_activity(scope_key)
            content = update["content"]
            if content["type"] == "text" and content["text"]:
                if kind == "agent_thought_chunk":
                    self.tracker.note_thought(scope_key, content["text"])
                elif kind == "agent_message_chunk" and scope_key in self._reply_chunks:
                    self._reply_chunks[scope_key].append(content["text"])
                meta = ContextItemMeta.create(logical_turn_id=str(update.get("messageId", session_id)))
                items: List[ContextItem] = [
                    ReasoningItem(
                        meta=meta,
                        text_parts=(content["text"],),
                        representation=ReasoningRepresentation.RAW_TEXT,
                    )
                    if kind == "agent_thought_chunk"
                    else AssistantMessageItem(meta=meta, parts=(ContextTextPart(content["text"]),))
                ]
            elif kind == "agent_message_chunk" and content.get("type") == "resource_link" and content.get("uri"):
                if scope_key in self._reply_files:
                    self._reply_files[scope_key].append(dict(content))
                meta = ContextItemMeta.create(logical_turn_id=str(update.get("messageId", session_id)))
                label = f"[ACP 产物: {content.get('name') or content['uri']} ({content.get('size', '?')} bytes)]"
                items = [AssistantMessageItem(meta=meta, parts=(ContextTextPart(label),))]
            elif content["type"] == "image":
                items = [
                    ContextItemBuilder()
                    .set_role(RoleType.Assistant)
                    .add_image_content(content["mimeType"].split("/")[-1], content["data"])
                    .build()
                ]
            else:
                return
            record = await self.record("step", items, scope_key=scope_key, chat_id=chat_id)
            if content["type"] == "text":
                message_key = f"{scope_key}:{kind}:{update.get('messageId') or session_id}"
                await self.history.append(record, stream_key=message_key)
            else:
                await self.history.append(record)
        elif kind in {"tool_call", "tool_call_update"}:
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
                    output=json.dumps(update.get("rawOutput", update.get("content", update)), ensure_ascii=False),
                )
                raw["display_kind"] = "tool_result"
            await self.history.append(record)
        elif kind == "plan":
            raw_entries = update.get("entries")
            if not isinstance(raw_entries, list):
                return
            changed_plan = self.tracker.update_plan(scope_key, raw_entries)
            if changed_plan is None:
                return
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
            self._open_sessions.pop(scope_key, None)
            self._session_to_scope.pop(session_id, None)
            logger.warning(
                "ACP 会话未在 %.1fs 内确认取消，已摘除该会话映射: scope=%s session=%s",
                grace,
                scope_key,
                session_id,
            )

    async def _drain_uncertain_pending(self, scope_key: str) -> Set[str]:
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
        return select_next_runnable_batch(
            self.inbox,
            busy_scopes=busy_scopes,
            scope_resolver=self.scope_key_for,
            isolated=self.host_delivers_reply,
        )

    async def run_turn(self) -> None:
        selected = self.select_next_runnable_batch(busy_scopes=set(self._active_scopes))
        if selected is None:
            return
        scope_key, batch = selected
        await self.run_batch(scope_key, batch)

    async def run_batch(self, scope_key: str, batch: List[Dict[str, Any]]) -> None:
        isolated = self.host_delivers_reply
        hybrid = self.config.reply_delivery == "hybrid"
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
            target = origin if (isolated or hybrid) and origin else None
            entry = None if isolated else self._session_record(scope_key)

            prompt: List[Dict[str, Any]] = []
            policy_key: Optional[str] = None
            try:
                if isolated:
                    prompt.append(
                        {
                            "type": "text",
                            "text": (
                                "下面是本轮委派任务。请交付本轮的结果或明确说明未完成的部分，"
                                "不要只报告进度，也不需要调用麦麦的回传工具。"
                            ),
                        }
                    )
                else:
                    policy = await asyncio.to_thread(self.service.policy)
                    policy_key = hashlib.sha256(policy.encode()).hexdigest()
                    if entry is not None and entry.get("policy") != policy_key:
                        prompt.append({"type": "text", "text": policy})
                    prompt.append({"type": "text", "text": await self.service.context()})
                items = await asyncio.to_thread(
                    self.history.unpack, [item for record in batch for item in record["items"]]
                )
                for item in items:
                    if not isinstance(
                        item, (SystemMessageItem, UserMessageItem, AssistantMessageItem, FunctionCallOutputItem)
                    ):
                        raise TypeError(f"ACP 输入不支持的上下文项: {type(item).__name__}")
                    for part in item.parts:
                        if isinstance(part, ContextImagePart):
                            if not self.capabilities.get("promptCapabilities", {}).get("image", False):
                                raise ValueError("ACP 当前模型路由未声明图片输入能力")
                            prompt.append(
                                {
                                    "type": "image",
                                    "data": part.image_base64,
                                    "mimeType": "image/" + part.image_format,
                                }
                            )
                        elif isinstance(part, ContextTextPart):
                            prompt.append({"type": "text", "text": part.text})
                for record in batch:
                    for file_item in record.get("files") or ():
                        file_path = Path(str(file_item["path"])).resolve()
                        if not file_path.is_file():
                            raise ValueError(f"待发送的附件暂存文件不存在：{file_item.get('name') or file_path.name}")
                        prompt.append(
                            {
                                "type": "resource_link",
                                "uri": file_path.as_uri(),
                                "name": str(file_item.get("name") or file_path.name),
                                "mimeType": str(file_item.get("mime_type") or "application/octet-stream"),
                                "size": int(file_item.get("size") or file_path.stat().st_size),
                            }
                        )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                task_ids = [record["id"] for record in batch]
                for record in batch:
                    await self.history.append(record)
                    if record in self.inbox:
                        self.inbox.remove(record)
                self.tracker.mark_finished(scope_key, task_ids, status="failed", error=str(exc))
                finished_recorded = True
                await self.save()
                raise AgentTurnError(str(exc), batch, scope_key=scope_key) from exc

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
            self._relayed_targets[scope_key] = set()
            self._relayed_file_names[scope_key] = set()
            if target:
                self._reply_chunks[scope_key] = []
                self._reply_files[scope_key] = []

            connection = self.connection
            if connection is None:
                raise RuntimeError("ACP 连接未就绪")
            turn_timeout = self.config.acp_turn_timeout
            task = asyncio.create_task(
                connection.request("session/prompt", {"sessionId": session_id, "prompt": prompt}),
                name=f"agent.acp.prompt.{scope_key[:12]}",
            )
            deadline: Optional[asyncio.Timeout] = None
            try:
                if turn_timeout > 0:
                    async with asyncio.timeout(turn_timeout) as deadline:
                        result = await asyncio.shield(task)
                else:
                    result = await asyncio.shield(task)
            except ACPRequestError as exc:
                self.backend_state["stop_reason"] = "error"
                self.pending_turns.pop(scope_key, None)
                self.tracker.mark_finished(scope_key, task_ids, status="failed", stop_reason="error", error=str(exc))
                finished_recorded = True
                await self.save()
                raise AgentTurnError(str(exc), batch, scope_key=scope_key) from exc
            except TimeoutError as exc:
                if deadline is None or not deadline.expired():
                    raise
                try:
                    await self._cancel_prompt(scope_key, session_id, task)
                except Exception:
                    logger.warning("ACP 单轮超时后取消未确认: scope=%s", scope_key, exc_info=True)
                if policy_key is not None and entry is not None:
                    entry["policy"] = policy_key
                self.backend_state["stop_reason"] = "timeout"
                self.pending_turns.pop(scope_key, None)
                timeout_error = f"外接 Agent 单轮执行超过 {turn_timeout:g}s 超时，已取消本轮任务"
                self.tracker.mark_finished(
                    scope_key,
                    task_ids,
                    status="timed_out",
                    stop_reason="timeout",
                    error=timeout_error,
                )
                finished_recorded = True
                await self.save()
                raise AgentTurnError(timeout_error, batch, scope_key=scope_key) from exc
            except asyncio.CancelledError:
                await self._cancel_prompt(scope_key, session_id, task)
                if policy_key is not None and entry is not None:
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
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

            if policy_key is not None and entry is not None:
                entry["policy"] = policy_key
                entry["updated_at"] = time.time()
            self.backend_state["stop_reason"] = result["stopReason"]
            self.pending_turns.pop(scope_key, None)
            await self.save()
            if result["stopReason"] != "end_turn":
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

            ingested_files: List[Dict[str, Any]] = []
            reply_files = self._reply_files.get(scope_key) or []
            relayed_names = self._relayed_file_names.get(scope_key, set())
            if target and reply_files:
                from .files import ingest_acp_resource_file

                for resource_block in reply_files:
                    candidate_names = self._extract_ref_basenames(
                        (
                            str(resource_block.get("name") or ""),
                            str(resource_block.get("uri") or ""),
                        )
                    )
                    if relayed_names and (candidate_names & relayed_names):
                        logger.debug(
                            "跳过已通过 agent_talk 回传的 ACP 产物: target=%s name=%s",
                            target,
                            resource_block.get("name") or resource_block.get("uri"),
                        )
                        continue
                    try:
                        ingested_files.append(await ingest_acp_resource_file(self.service, target, resource_block))
                    except Exception:
                        logger.warning(
                            "ACP 产物登记失败: target=%s uri=%s",
                            target,
                            resource_block.get("uri"),
                            exc_info=True,
                        )

            relayed = self._relayed_targets.get(scope_key, set())
            raw_reply_text = "".join(self._reply_chunks.get(scope_key) or ()).strip()
            deferred_mcp = bool(
                hybrid
                and target
                and target not in relayed
                and not ingested_files
                and raw_reply_text.upper().startswith("[DEFER_MCP]")
            )
            if deferred_mcp:
                logger.info(
                    "ACP hybrid 回合声明异步 MCP 交付，跳过宿主兜底投递: scope=%s target=%s",
                    scope_key,
                    target,
                )
            elif target and (isolated or target not in relayed):
                from .messaging import deliver_host_reply

                text = raw_reply_text
                if not text and not ingested_files:
                    no_text_error = "外接 Agent 未返回可回传的正文"
                    self.tracker.mark_finished(scope_key, task_ids, status="failed", error=no_text_error)
                    finished_recorded = True
                    raise AgentTurnError(no_text_error, batch, scope_key=scope_key)
                try:
                    if ingested_files:
                        await deliver_host_reply(
                            self.service,
                            target,
                            batch[0]["id"],
                            text or "已生成附件文件。",
                            files=ingested_files,
                        )
                    else:
                        await deliver_host_reply(self.service, target, batch[0]["id"], text)
                except (OSError, RuntimeError, ValueError) as exc:
                    deliver_error = f"外接 Agent 正文已保留，但无法投递到原聊天：{exc}"
                    self.tracker.mark_finished(scope_key, task_ids, status="failed", error=deliver_error)
                    finished_recorded = True
                    raise AgentTurnError(deliver_error, batch, scope_key=scope_key) from exc
            elif target and ingested_files:
                from .messaging import deliver_host_reply

                try:
                    await deliver_host_reply(
                        self.service,
                        target,
                        batch[0]["id"],
                        "本轮生成的附件文件已拉回并登记为当前聊天附件，如需发给用户请调用 files_send(file_ref=...)。",
                        files=ingested_files,
                    )
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning("ACP 附件补充投递失败: target=%s error=%s", target, exc)

            self.tracker.mark_finished(scope_key, task_ids, status="completed", stop_reason="end_turn")
            finished_recorded = True
        except BaseException as exc:
            if task_ids and not finished_recorded:
                self.tracker.mark_finished(scope_key, task_ids, status="failed", error=str(exc))
            raise
        finally:
            self._reply_chunks.pop(scope_key, None)
            self._reply_files.pop(scope_key, None)
            self._relayed_targets.pop(scope_key, None)
            self._relayed_file_names.pop(scope_key, None)
            self._active_scopes.discard(scope_key)
            try:
                if isolated and self.connection is not None:
                    await self.close()
            except Exception:
                logger.exception("独立 ACP 回合清理失败")
            finally:
                await self.history.flush()

    async def cancel_queued(self, task_id: str, *, chat_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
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
            self._reply_chunks.clear()
            self._reply_files.clear()
            self._relayed_targets.clear()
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
