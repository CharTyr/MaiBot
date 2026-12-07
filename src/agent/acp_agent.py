"""独立 ACP Agent：支持按聊天流会话隔离、混合兜底回传与单轮超时保护。"""

from collections import OrderedDict
from contextlib import AsyncExitStack
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional, Sequence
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
    AssistantMessageItem, ContextImagePart, ContextItem, ContextItemBuilder, ContextItemMeta, ContextTextPart,
    FunctionCallOutputItem, ProviderActivityItem, ReasoningItem, ReasoningRepresentation, RoleType,
    SystemMessageItem, UserMessageItem,
)

from .acp import ACPConnection, ACPRequestError, desktop_manifest, session_cwd
from .history import AgentHistory
from .mcp_server import ToolMCPServer

if TYPE_CHECKING:
    from .service import AgentService


logger = get_logger("agent.acp")

SHARED_SCOPE_KEY = "__shared__"
DEFAULT_SCOPE_KEY = "__default__"


def select_same_origin_batch(inbox: Sequence[Dict[str, Any]], *, isolated: bool) -> List[Dict[str, Any]]:
    """仅合并连续同来源（相同 reply_to）的待办项，防止不同群聊与私聊混入同一轮 prompt。"""
    if not inbox:
        return []
    if isolated:
        return [inbox[0]]
    origin = inbox[0].get("reply_to", "")
    batch: List[Dict[str, Any]] = []
    for record in inbox:
        if record.get("reply_to", "") != origin:
            break
        batch.append(record)
    return batch


class AgentTurnError(RuntimeError):
    """已结束的单轮失败，保留原始错误及可信传话来源用于回报。"""

    def __init__(self, message: str, batch: Sequence[Dict[str, Any]]) -> None:
        super().__init__(message)
        self.reply_targets: Dict[str, List[str]] = {}
        for record in batch:
            if record.get("reply_to"):
                self.reply_targets.setdefault(record["reply_to"], []).append(record["id"])


class AcpAgent:
    backend = "acp"

    def __init__(self, service: "AgentService") -> None:
        self.service = service
        self.history = AgentHistory(service.root)
        self.state = "idle"
        self.inbox: List[Dict[str, Any]] = []
        self.pending: Optional[Dict[str, Any]] = None
        self._lock = asyncio.Lock()
        self.backend_state: Dict[str, Any] = {}
        self._backends: Dict[str, Any] = {}
        self.config = service.config.model_copy(deep=True)
        self.connection: Optional[ACPConnection] = None
        self.mcp: Optional[ToolMCPServer] = None
        self._mount: Optional[Dict[str, Any]] = None
        self._remote_cwd: str = ""
        self.capabilities: Dict[str, Any] = {}
        self._connected_session_id: Optional[str] = None
        self._open_sessions: "OrderedDict[str, str]" = OrderedDict()
        self._reply_chunks: Optional[List[str]] = None
        self._reply_files: Optional[List[Dict[str, Any]]] = None
        self._relayed_targets: set[str] = set()

    @property
    def host_delivers_reply(self) -> bool:
        return self.config.reply_delivery == "host"

    @property
    def uses_per_chat_sessions(self) -> bool:
        return (
            not self.host_delivers_reply
            and self.config.connection != "dsh_desktop"
            and getattr(self.config, "session_scope", "per_chat") == "per_chat"
        )

    def _scope_key(self, reply_to: Optional[str]) -> str:
        if not self.uses_per_chat_sessions:
            return SHARED_SCOPE_KEY
        return reply_to if reply_to else DEFAULT_SCOPE_KEY

    @property
    def external_session_id(self) -> Optional[str]:
        if self._connected_session_id:
            return self._connected_session_id
        return self.backend_state.get("session_id")

    def note_agent_relay(self, target: str) -> None:
        """记录本轮执行期间外部 Agent 已主动通过 agent_talk 回传过的聊天流。"""
        if self.state == "thinking" and target:
            self._relayed_targets.add(target)

    async def load(self) -> None:
        await asyncio.to_thread(self.history.load)
        path = self.history.root / "state.json"
        if await asyncio.to_thread(path.exists):
            state = await asyncio.to_thread(read_json, path)
            self.inbox, self._backends = state["inbox"], state["backends"]
            if self.state_key in self._backends:
                current = self._backends[self.state_key]
                self.pending = current["pending"]
                self.backend_state = current["backend_state"]

    async def save(self) -> None:
        async with self._lock:
            self._backends[self.state_key] = {"pending": deepcopy(self.pending), "backend_state": deepcopy(self.backend_state)}
            state = {"inbox": deepcopy(self.inbox), "backends": deepcopy(self._backends)}
            await run_sync_work(write_json, self.history.root / "state.json", state)

    async def enqueue(
        self, text: str, images: Sequence[ImageComponent] = (), *,
        kind: Literal["user", "system"] = "user", reply_to: str = "",
        files: Sequence[Dict[str, Any]] = (),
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
        record = await self.record(kind, [builder.build()])
        if reply_to:
            record["reply_to"] = reply_to
        if files:
            record["files"] = [dict(item) for item in files]
        self.inbox.append(record)
        await self.save()
        if kind == "user":
            await self.service.resume_after_error()
        self.service._wake.set()
        return record["id"]

    async def record(self, kind: str, items: Sequence[ContextItem]) -> Dict[str, Any]:
        return {"id": uuid4().hex, "time": datetime.now().astimezone().isoformat(), "kind": kind,
                "items": await asyncio.to_thread(self.history.pack, items)}

    @property
    def desktop_manifest(self) -> Path:
        return desktop_manifest(self.config)

    @property
    def state_key(self) -> str:
        # 每个 Desktop 桥接文件对应独立 Host，测试实例和正式实例不能共用会话 ID。
        return ("acp_desktop:" + os.path.normcase(str(self.desktop_manifest))
                if self.config.connection == "dsh_desktop" else self.backend)

    def _session_record(self, scope_key: str) -> Dict[str, Any]:
        if scope_key == SHARED_SCOPE_KEY:
            return self.backend_state
        sessions = self.backend_state.setdefault("sessions", {})
        return sessions.setdefault(scope_key, {})

    async def _evict_excess_sessions(self) -> None:
        max_sessions = max(1, int(getattr(self.config, "max_chat_sessions", 8)))
        while len(self._open_sessions) >= max_sessions:
            oldest_key, oldest_sid = self._open_sessions.popitem(last=False)
            sessions = self.backend_state.get("sessions")
            if isinstance(sessions, dict):
                sessions.pop(oldest_key, None)
            if (
                self.connection is not None
                and self.connection.failure is None
                and "close" in self.capabilities.get("sessionCapabilities", {})
            ):
                try:
                    await self.connection.request(
                        "session/close", {"sessionId": oldest_sid}, min(self.config.acp_timeout, 2)
                    )
                except Exception:
                    logger.debug("关闭最旧 ACP 会话失败: session=%s", oldest_sid, exc_info=True)

    async def connect(self, scope_key: Optional[str] = None) -> None:
        isolated = self.host_delivers_reply
        if self.connection is not None and self.connection.failure is not None:
            await self.close()

        if self.connection is None:
            cwd = await asyncio.to_thread(Path(self.config.acp_cwd).expanduser().resolve) if self.config.acp_cwd else self.history.root / "workspace"
            remote_cwd = session_cwd(self.config, cwd)
            await asyncio.to_thread(cwd.mkdir, parents=True, exist_ok=True)
            if not isolated and self.backend_state.get("cwd", remote_cwd) != remote_cwd:
                raise ValueError("ACP 会话的主机工作目录已改变，请恢复原工作目录再连接。")
            self.connection = ACPConnection(self._update)
            try:
                if not isolated:
                    from .provider import AgentToolProvider

                    self.mcp = ToolMCPServer(
                        [AgentToolProvider(self.service), FileToolProvider()],
                        self.service.agent_id, self.config.acp_timeout, port=self.config.mcp_port,
                    )
                self._mount = await self.mcp.start() if self.mcp is not None else None
                self._remote_cwd = remote_cwd
                self.capabilities = await self.connection.initialize(
                    self.config, cwd, "maibot-agent", mcp_port=self.mcp.port if self.mcp else None,
                    require_http_mcp=not isolated,
                )
            except BaseException:
                await self.close()
                raise

        if isolated:
            try:
                session = await self.connection.open_session(self._remote_cwd, self._mount, None, self.config.acp_timeout)
                self._connected_session_id = session["sessionId"]
                await self.connection.select_model(self.config, session, self._connected_session_id)
            except BaseException:
                await self.close()
                raise
            return

        resolved_scope = scope_key or self._scope_key(None)
        if resolved_scope in self._open_sessions:
            sid = self._open_sessions[resolved_scope]
            self._open_sessions.move_to_end(resolved_scope)
            self._connected_session_id = sid
            self.backend_state["session_id"] = sid
            return

        try:
            if self.uses_per_chat_sessions:
                await self._evict_excess_sessions()
            entry = self._session_record(resolved_scope)
            saved_sid = entry.get("session_id")
            if saved_sid and "resume" not in self.capabilities.get("sessionCapabilities", {}):
                # 外部 Agent 不支持 resume：已记录的会话无法恢复，改为开新会话。
                saved_sid = None
            session = await self.connection.open_session(
                self._remote_cwd, self._mount, saved_sid, self.config.acp_timeout
            )
            sid = saved_sid if saved_sid else session["sessionId"]
            self._connected_session_id = sid
            self._open_sessions[resolved_scope] = sid
            if not saved_sid:
                # 新会话不能继承旧会话的提示词同步标记。
                entry.pop("policy", None)
            entry["session_id"] = sid
            entry["updated_at"] = time.time()
            self.backend_state.update(session_id=sid, cwd=self._remote_cwd)
            await self.save()
            await self.connection.select_model(self.config, session, sid)
        except BaseException:
            if not self._open_sessions:
                await self.close()
            raise

    async def _update(self, params: Dict[str, Any]) -> None:
        if params["sessionId"] != self._connected_session_id:
            return
        update = params["update"]
        kind = update["sessionUpdate"]
        if kind in {"agent_message_chunk", "agent_thought_chunk"}:
            content = update["content"]
            if content["type"] == "text" and content["text"]:
                if kind == "agent_message_chunk" and self._reply_chunks is not None:
                    self._reply_chunks.append(content["text"])
                meta = ContextItemMeta.create(logical_turn_id=str(update.get("messageId", params["sessionId"])))
                # 流式片段必须原样保存；完整响应的归一化会吞掉片段间的空格和换行。
                items = [ReasoningItem(meta=meta, text_parts=(content["text"],),
                                       representation=ReasoningRepresentation.RAW_TEXT)
                         if kind == "agent_thought_chunk" else
                         AssistantMessageItem(meta=meta, parts=(ContextTextPart(content["text"]),))]
            elif kind == "agent_message_chunk" and content.get("type") == "resource_link" and content.get("uri"):
                if self._reply_files is not None:
                    self._reply_files.append(dict(content))
                meta = ContextItemMeta.create(logical_turn_id=str(update.get("messageId", params["sessionId"])))
                label = f"[ACP 产物: {content.get('name') or content['uri']} ({content.get('size', '?')} bytes)]"
                items = [AssistantMessageItem(meta=meta, parts=(ContextTextPart(label),))]
            elif content["type"] == "image":
                items = [ContextItemBuilder().set_role(RoleType.Assistant).add_image_content(
                    content["mimeType"].split("/")[-1], content["data"],
                ).build()]
            else:
                return
            record = await self.record("step", items)
            if content["type"] == "text":
                message_key = f"{kind}:{update.get('messageId') or params['sessionId']}"
                await self.history.append(record, stream_key=message_key)
            else:
                await self.history.append(record)
        elif kind in {"tool_call", "tool_call_update"}:
            status = update.get("status")
            if kind == "tool_call" or status in {"completed", "failed"}:
                meta = ContextItemMeta.create(logical_turn_id=str(update["toolCallId"]))
                summary = {key: update[key] for key in ("toolCallId", "title", "kind", "status", "locations", "rawInput", "rawOutput") if key in update}
                record = await self.record("step", [ProviderActivityItem(
                    meta=meta, provider_type="acp", item_type=kind, payload=summary,
                )])
                for raw in record["items"]:
                    # 工具更新复用 ProviderActivityItem 持久化，与宿主监控面板兼容。
                    raw["display_kind"] = "tool_call" if kind == "tool_call" else "tool_result"
                await self.history.append(record)

    async def _cancel_prompt(self, prompt: asyncio.Task[Any]) -> None:
        connection = self.connection
        if connection is None:
            raise RuntimeError("ACP 连接未就绪")
        await connection.notify("session/cancel", {"sessionId": self._connected_session_id})
        grace = min(self.config.acp_timeout, 2) if self.service._closing else self.config.acp_timeout
        try:
            await asyncio.wait_for(asyncio.shield(prompt), grace)
        except asyncio.TimeoutError:
            await connection.close(1)
            raise RuntimeError("ACP 未确认取消，连接已关闭；不会重发原任务") from None

    async def run_turn(self) -> None:
        isolated = self.host_delivers_reply
        hybrid = self.config.reply_delivery == "hybrid"
        try:
            if self.pending is not None:
                uncertain = set(self.pending["input_ids"])
                self.inbox = [record for record in self.inbox if record["id"] not in uncertain]
                warning = ContextItemBuilder().add_text_content(
                    "上次 ACP 回合在进程中断前未确认结束，执行结果未知，未重发原任务。请检查外部会话及原桌面操作 ID。",
                ).build()
                await self.history.append(await self.record("step", [warning]))
                self.pending = None
                await self.save()

            batch = select_same_origin_batch(self.inbox, isolated=isolated)
            if not batch:
                return
            origin = batch[0].get("reply_to")
            scope_key = self._scope_key(origin)
            await self.connect(scope_key)
            target = origin if (isolated or hybrid) else None
            entry = None if isolated else self._session_record(scope_key)

            prompt: List[Dict[str, Any]] = []
            policy_key = None
            try:
                if isolated:
                    # 固定前缀也避免外部 harness 将用户正文当作 /mode 等控制命令。
                    prompt.append({"type": "text", "text": (
                        "下面是本轮委派任务。请交付本轮的结果或明确说明未完成的部分，"
                        "不要只报告进度，也不需要调用麦麦的回传工具。"
                    )})
                else:
                    # ACP prompt 传递接入说明，不冒充外部 harness 的系统消息。
                    policy = await asyncio.to_thread(self.service.policy)
                    policy_key = hashlib.sha256(policy.encode()).hexdigest()
                    if entry is not None and entry.get("policy") != policy_key:
                        prompt.append({"type": "text", "text": policy})
                    prompt.append({"type": "text", "text": await self.service.context()})
                items = await asyncio.to_thread(self.history.unpack, [item for record in batch for item in record["items"]])
                for item in items:
                    if not isinstance(item, (SystemMessageItem, UserMessageItem, AssistantMessageItem, FunctionCallOutputItem)):
                        raise TypeError(f"ACP 输入不支持的上下文项: {type(item).__name__}")
                    for part in item.parts:
                        if isinstance(part, ContextImagePart):
                            if not self.capabilities.get("promptCapabilities", {}).get("image", False):
                                raise ValueError("ACP 当前模型路由未声明图片输入能力")
                            prompt.append({"type": "image", "data": part.image_base64, "mimeType": "image/" + part.image_format})
                        elif isinstance(part, ContextTextPart):
                            prompt.append({"type": "text", "text": part.text})
                for record in batch:
                    for file_item in record.get("files") or ():
                        file_path = Path(str(file_item["path"])).resolve()
                        if not file_path.is_file():
                            raise ValueError(f"待发送的附件暂存文件不存在：{file_item.get('name') or file_path.name}")
                        prompt.append({
                            "type": "resource_link",
                            "uri": file_path.as_uri(),
                            "name": str(file_item.get("name") or file_path.name),
                            "mimeType": str(file_item.get("mime_type") or "application/octet-stream"),
                            "size": int(file_item.get("size") or file_path.stat().st_size),
                        })
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # 单任务输入或能力不匹配仅消耗该批次并回报原聊天，不暂停全局队列。
                for record in batch:
                    await self.history.append(record)
                    if record in self.inbox:
                        self.inbox.remove(record)
                await self.save()
                raise AgentTurnError(str(exc), batch) from exc
            self.pending = {"input_ids": [record["id"] for record in batch]}
            await self.save()
            for record in batch:
                await self.history.append(record)
                self.inbox.remove(record)
            await self.save()
            self.state = "thinking"
            self._relayed_targets.clear()
            if target:
                self._reply_chunks = []
                self._reply_files = []

            connection = self.connection
            if connection is None:
                raise RuntimeError("ACP 连接未就绪")
            turn_timeout = float(getattr(self.config, "acp_turn_timeout", 0) or 0)
            task = asyncio.create_task(connection.request("session/prompt", {
                "sessionId": self._connected_session_id, "prompt": prompt,
            }), name="agent.acp.prompt")
            try:
                if turn_timeout > 0:
                    result = await asyncio.wait_for(asyncio.shield(task), turn_timeout)
                else:
                    result = await asyncio.shield(task)
            except ACPRequestError as exc:
                # 对端已明确结束此请求；保留部分输出，不把失败回合当作在途任务重放。
                self.backend_state["stop_reason"] = "error"
                self.pending = None
                await self.save()
                raise AgentTurnError(str(exc), batch) from exc
            except TimeoutError as exc:
                try:
                    await self._cancel_prompt(task)
                except Exception:
                    logger.warning("ACP 单轮超时后取消未确认，已重置连接", exc_info=True)
                    await self.close()
                if policy_key is not None and entry is not None:
                    entry["policy"] = policy_key
                self.backend_state["stop_reason"] = "timeout"
                self.pending = None
                await self.save()
                raise AgentTurnError(f"外接 Agent 单轮执行超过 {turn_timeout:g}s 超时，已取消本轮任务", batch) from exc
            except asyncio.CancelledError:
                await self._cancel_prompt(task)
                if policy_key is not None and entry is not None:
                    entry["policy"] = policy_key
                self.backend_state["stop_reason"] = "cancelled"
                self.pending = None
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
            self.pending = None
            await self.save()
            if result["stopReason"] != "end_turn":
                # 已收到最终回执，保留输出并清除在途标记；报告单轮失败，不重发原任务。
                raise AgentTurnError(f"外接 Agent 未正常完成：{result['stopReason']}，已有输出已保留，原任务不会自动重发", batch)
            ingested_files: List[Dict[str, Any]] = []
            if target and self._reply_files:
                from .files import ingest_acp_resource_file

                for resource_block in self._reply_files:
                    try:
                        ingested_files.append(
                            await ingest_acp_resource_file(self.service, target, resource_block)
                        )
                    except Exception:
                        logger.warning(
                            "ACP 产物登记失败: target=%s uri=%s",
                            target,
                            resource_block.get("uri"),
                            exc_info=True,
                        )

            if target and (isolated or target not in self._relayed_targets):
                from .messaging import deliver_host_reply

                text = "".join(self._reply_chunks or ()).strip()
                if not text and not ingested_files:
                    raise AgentTurnError("外接 Agent 未返回可回传的正文", batch)
                try:
                    if ingested_files:
                        await deliver_host_reply(
                            self.service, target, batch[0]["id"], text or "已生成附件文件。", files=ingested_files
                        )
                    else:
                        await deliver_host_reply(self.service, target, batch[0]["id"], text)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise AgentTurnError(f"外接 Agent 正文已保留，但无法投递到原聊天：{exc}", batch) from exc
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
        finally:
            self._reply_chunks = None
            self._reply_files = None
            self._relayed_targets.clear()
            try:
                if isolated and self.connection is not None:
                    await self.close()
            except Exception:
                logger.exception("独立 ACP 回合清理失败")
            finally:
                self.state = "idle"
                await self.history.flush()

    async def close(self) -> None:
        try:
            await self.history.flush()
        finally:
            connection, mcp = self.connection, self.mcp
            open_sids = list(self._open_sessions.values())
            if self._connected_session_id and self._connected_session_id not in open_sids:
                open_sids.append(self._connected_session_id)
            self._open_sessions.clear()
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
                        for sid in open_sids:
                            try:
                                await connection.request("session/close", {"sessionId": sid}, min(self.config.acp_timeout, 2))
                            except Exception:
                                logger.debug("关闭 ACP 会话失败: session=%s", sid, exc_info=True)
