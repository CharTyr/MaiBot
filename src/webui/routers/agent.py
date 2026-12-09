"""外接 Agent 状态、多会话观测、消息和队列控制。"""

from typing import Any, Dict, List, Literal

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.agent.service import agent_service
from src.agent.tracker import DIRECT_SCOPE_KEY, SHARED_SCOPE_KEY
from src.chat.message_receive.chat_manager import chat_manager
from src.common.runtime_loop import run_on_main_loop

router = APIRouter(prefix="/agent", tags=["agent"])


class AgentControl(BaseModel):
    operation: Literal["pause", "resume"]


class AgentCancelRequest(BaseModel):
    task_id: str = ""
    scope_key: str = ""


class AgentSessionResetRequest(BaseModel):
    scope_key: str = ""


class AgentMessage(BaseModel):
    text: str
    scope_key: str = ""


def _decorate_event_chat_names(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    decorated: List[Dict[str, Any]] = []
    for record in records:
        item = dict(record)
        chat_id = str(item.get("chat_id") or item.get("reply_to") or "")
        if chat_id:
            item["chat_id"] = chat_id
            chat_name = agent_service.resolve_chat_name(chat_id)
            if chat_name:
                item["chat_name"] = chat_name
        decorated.append(item)
    return decorated


@router.get("")
def status() -> Dict[str, Any]:
    return agent_service.status()


@router.post("/control")
async def control(request: AgentControl) -> Dict[str, Any]:
    if agent_service.agent is None:
        raise HTTPException(status_code=409, detail="Agent 未启动，请先启用 agent.enabled。")
    return await run_on_main_loop(agent_service.control(request.operation))


@router.post("/cancel")
async def cancel_task(request: AgentCancelRequest) -> Dict[str, Any]:
    if agent_service.agent is None:
        raise HTTPException(status_code=409, detail="Agent 未启动，请先启用 agent.enabled。")
    try:
        return await run_on_main_loop(agent_service.cancel_task(task_id=request.task_id, scope_key=request.scope_key))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/sessions/reset")
async def reset_session(request: AgentSessionResetRequest) -> Dict[str, Any]:
    if agent_service.agent is None:
        raise HTTPException(status_code=409, detail="Agent 未启动，请先启用 agent.enabled。")
    try:
        return await run_on_main_loop(agent_service.reset_session(scope_key=request.scope_key))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/events")
async def events(after: int = 0) -> Dict[str, Any]:
    if after < 0:
        raise HTTPException(status_code=422, detail="after 不能为负数")

    async def snapshot() -> Dict[str, Any]:
        if agent_service.agent is None:
            return {
                "events": [],
                "queued": [],
                "state": "disabled",
                "error": agent_service.error,
                "pending": False,
                "backend": "acp",
                "session_scope": agent_service.config.session_scope,
                "max_concurrent_turns": agent_service.config.max_concurrent_turns,
                "active_turns_count": 0,
                "sessions": [],
                "active_tasks": [],
                "queued_tasks": [],
                "recent_tasks": [],
            }
        agent = agent_service.require_agent()
        # 先取队列，再读已提交记录；输入即使此时被消费，也只会重复而不会漏掉，前端按 ID 合并。
        queued = _decorate_event_chat_names([{"index": -1, **record} for record in agent.inbox])
        raw_events = await asyncio.to_thread(agent.history.events, after)
        tracked = agent.tracker.snapshot(
            inbox=agent.inbox,
            scope_resolver=agent.scope_key_for,
            chat_name_resolver=agent_service.resolve_chat_name,
        )
        return {
            "events": _decorate_event_chat_names(raw_events),
            "state": "paused" if agent_service.paused else agent.state,
            "error": agent_service.error,
            "backend": agent.backend,
            "pending": agent.pending is not None,
            "queued": queued,
            "session_scope": agent_service.config.session_scope,
            "max_concurrent_turns": agent.effective_max_concurrent_turns,
            "active_turns_count": len(agent_service._active_turns),
            "sessions": tracked["sessions"],
            "active_tasks": tracked["active_tasks"],
            "queued_tasks": tracked["queued_tasks"],
            "recent_tasks": tracked["recent_tasks"],
        }

    return await run_on_main_loop(snapshot())


@router.post("/message")
async def message(request: AgentMessage) -> Dict[str, Any]:
    if not request.text.strip():
        raise HTTPException(status_code=422, detail="消息不能为空")
    if agent_service.agent is None:
        raise HTTPException(status_code=409, detail="Agent 未启动")

    scope_key = request.scope_key.strip()
    reply_to = ""
    if scope_key and scope_key not in {SHARED_SCOPE_KEY, DIRECT_SCOPE_KEY}:
        if scope_key not in chat_manager.sessions:
            raise HTTPException(status_code=400, detail="目标聊天流不存在或尚未加载。")
        reply_to = scope_key

    async def enqueue() -> Dict[str, Any]:
        agent = agent_service.require_agent()
        resolved_scope = agent.scope_key_for(reply_to)
        return {
            "id": await agent.enqueue(request.text, reply_to=reply_to),
            "backend": agent.backend,
            "scope_key": resolved_scope,
            "chat_id": reply_to,
            "chat_name": agent_service.resolve_chat_name(reply_to) if reply_to else "",
        }

    return await run_on_main_loop(enqueue())
