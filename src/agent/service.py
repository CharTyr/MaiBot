"""外接 Agent 接口：多会话并发任务调度、执行记录、任务追踪与双向传话。"""

from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union

import asyncio
import json

from src.chat.message_receive.chat_manager import chat_manager
from src.common.async_work import run_sync_work
from src.common.atomic_file import quarantine_file
from src.common.json_storage import read_json, write_json
from src.common.logger import get_logger
from src.common.paths import get_instance_root
from src.common.prompt_i18n import load_prompt
from src.common.runtime_loop import run_on_main_loop
from src.config.config import config_manager, global_config

from .acp_agent import AcpAgent, AgentTurnError
from .config import AgentConfig
from .mcp_server import ToolMCPServer, read_mcp_bearer
from .policy import PermissionDecision
from .tracker import DIRECT_SCOPE_KEY, SHARED_SCOPE_KEY

logger = get_logger("agent")


async def _cancel_task(task: Optional[asyncio.Task[None]]) -> None:
    if task is not None and task is not asyncio.current_task():
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class AgentService:
    name = "麦麦的 Agent"
    relay_tool = "agent_talk"
    relay_kind = "agent_relay"

    def __init__(self, root: Optional[Path] = None) -> None:
        instance = get_instance_root()
        self.root = root if root is not None else instance / "data" / "agent"
        self.agent: Optional[AcpAgent] = None
        self._mcp_listener: Optional[ToolMCPServer] = None
        self._mcp_listener_error = ""
        self._closing = False
        self.agent_id = "__maibot_agent__"
        self.paused = False
        self._manual_pause = False
        self.error = ""
        self._task: Optional[asyncio.Task[None]] = None
        self._reload_registered = False
        self._lifecycle_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._active_turns: Dict[str, asyncio.Task[None]] = {}
        self._cancelled_scopes: Set[str] = set()
        self._state_lock = asyncio.Lock()
        self._settings: Optional[Dict[str, Any]] = None

    @property
    def config(self) -> AgentConfig:
        return global_config.agent

    @property
    def workspace(self) -> Path:
        return Path(self.config.acp_cwd).expanduser().absolute() if self.config.acp_cwd else self.root / "workspace"

    def resolve_chat_name(self, chat_id: str) -> str:
        """通过 chat_manager 解析真实聊天名称；非聊天流返回空字符串。"""
        if not chat_id or chat_id not in chat_manager.sessions:
            return ""
        name = chat_manager.get_session_name(chat_id)
        return name if name is not None else ""

    def policy(self) -> str:
        profile = {"nickname": global_config.bot.nickname, "personality": global_config.personality.personality}
        base = load_prompt("agent_acp", maibot_profile=json.dumps(profile, ensure_ascii=False))
        if self.config.reply_delivery == "hybrid":
            hybrid_note = (
                "\n[当前投递模式：hybrid 兜底]\n"
                "- 若本轮已调用 agent_talk(target=真实会话ID) 向原聊天回传结果，你本轮的直接输出正文仅留存 Agent 执行记录，不会重复投递到聊天。\n"
                "- 若本轮未调用 agent_talk，本轮结束时你的直接输出正文会自动兜底投回原聊天；因此请勿在任务未完成时直接结束回合输出“稍后通过 MCP 发群里”之类的中间播报。\n"
                "- 若你确需把后续工作交给异步子任务并稍后由 MCP agent_talk 交卷、不想把本轮中间状态投回原聊天，请在直接输出首行写 `[DEFER_MCP]`（仅留存执行记录，不触发宿主兜底）。\n"
                "- agent_talk 的 images 参数同样支持 `sandbox://workspace/...` 云端图片路径，会后台拉取并作为聊天图片投递。"
            )
            return base + hybrid_note
        return base

    def image_path(self, reference: str) -> Path:
        workspace = self.workspace.resolve()
        path = (workspace / Path(reference).expanduser()).resolve()
        if not path.is_relative_to(workspace):
            raise ValueError("附图必须位于当前 Agent 工作目录。")
        return path

    async def persist(self) -> None:
        async with self._state_lock:
            state = {"paused": self.paused, "error": self.error, "manual_pause": self._manual_pause}

            def save() -> None:
                self.root.mkdir(parents=True, exist_ok=True)
                write_json(self.root / "runtime.json", state)

            await run_sync_work(save)

    async def start(self) -> None:
        if not self._reload_registered:
            config_manager.register_reload_callback(self.reload, sections=("agent",))
            self._reload_registered = True
        await self.reload()

    async def reload(self) -> None:
        await run_on_main_loop(self._reload())

    def _load_runtime_state(self) -> Optional[Dict[str, Any]]:
        state_path = self.root / "runtime.json"
        if not state_path.exists():
            return None
        try:
            state = read_json(state_path)
            if (
                not isinstance(state, dict)
                or not isinstance(state.get("paused"), bool)
                or not isinstance(state.get("error"), str)
                or ("manual_pause" in state and not isinstance(state["manual_pause"], bool))
            ):
                raise ValueError("Agent 运行状态必须包含布尔 paused、字符串 error 和可选布尔 manual_pause")
            return state
        except ValueError:
            backup = quarantine_file(state_path)
            logger.warning("Agent 运行状态损坏，已保留原文件：%s；Agent 暂停，等待手动恢复。", backup, exc_info=True)
            state = {"paused": True, "error": f"运行状态文件损坏，原文件已保留：{backup}", "manual_pause": True}
            write_json(state_path, state)
            return state

    async def _reload(self) -> None:
        async with self._lifecycle_lock:
            settings = self.config.model_dump()
            if self.agent is not None and self._settings == settings:
                return
            await self.stop()
            if not self.config.enabled:
                return
            state = await asyncio.to_thread(self._load_runtime_state)
            if state is not None:
                self.paused, self.error = state["paused"], state["error"]
                # 旧格式只有 paused/error；保留旧故障暂停，收到新请求时才继续。
                self._manual_pause = state.get("manual_pause", self.paused and not self.error)
            agent = AcpAgent(self)
            await agent.load()
            self.agent, self._settings = agent, settings
            await self._start_mcp_listener()
            if self.paused:
                if self.error:
                    logger.warning(
                        "Agent 恢复了上次的暂停状态：%s；故障暂停可由新请求或 WebUI 恢复，手动暂停须在 WebUI 恢复。",
                        self.error,
                    )
                else:
                    logger.warning("Agent 保持上次的手动暂停状态；需要继续处理排队任务时，请在 WebUI 恢复。")
            self._task = asyncio.create_task(self._run(), name="agent")

    async def _start_mcp_listener(self) -> None:
        port = self.config.mcp_listener_port
        if not port:
            return
        try:
            if port == self.config.mcp_port:
                raise ValueError("常驻 MCP 与 ACP 临时工具端口不能相同")
            if not self.config.mcp_token_file:
                raise ValueError("常驻 MCP 需要配置令牌文件")
            path = Path(self.config.mcp_token_file).expanduser()
            token = await asyncio.to_thread(read_mcp_bearer, self.root / path)
            from .provider import AgentToolProvider

            mcp = ToolMCPServer(
                [AgentToolProvider(self)],
                self.agent_id,
                min(self.config.acp_timeout, 5),
                port=port,
                bearer=token,
            )
            await mcp.start()
            self._mcp_listener = mcp
            logger.info("常驻 Agent MCP 已监听 127.0.0.1:%d", port)
        except (OSError, ValueError, RuntimeError) as exc:
            self._mcp_listener_error = str(exc) or type(exc).__name__
            logger.error("常驻 Agent MCP 启动失败，ACP 调度不受影响：%s", self._mcp_listener_error)

    async def _cancel_all_turns(self) -> None:
        active = list(self._active_turns.values())
        for turn_task in active:
            if turn_task is not asyncio.current_task():
                turn_task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)

    async def stop(self) -> None:
        self._closing = True
        try:
            # 按依赖逆序清理；前一步失败时仍执行后续清理，异常继续向上传播。
            async with AsyncExitStack() as cleanup:
                if self.agent is not None:
                    cleanup.push_async_callback(self.persist)
                    cleanup.push_async_callback(self.agent.close)
                if self._mcp_listener is not None:
                    cleanup.push_async_callback(self._mcp_listener.close)
                cleanup.push_async_callback(_cancel_task, self._task)
                await self._cancel_all_turns()
        finally:
            self.agent = None
            self._mcp_listener = None
            self._mcp_listener_error = ""
            self._active_turns.clear()
            self._cancelled_scopes.clear()
            self._task = None
            self._settings = None
            self._closing = False

    def require_agent(self) -> AcpAgent:
        if self.agent is None:
            raise RuntimeError("Agent 未启动，请在设置的“Agent连接”中启用连接。")
        return self.agent

    def require_owner(self, agent_id: str) -> None:
        self.require_agent()
        if agent_id != self.agent_id:
            raise PermissionError("跨聊天读取由独立 Agent 执行；普通聊天请使用 agent_talk。")

    async def context(self) -> str:
        """仅提供任务所需的目录信息；能力由接入说明声明，运行状态通过工具按需查询。"""

        def render() -> str:
            lines = load_prompt("agent_acp_environment").splitlines()
            # 本机连接只显示一次目录；远程连接必须保留麦麦侧附图路径的边界。
            if not self.config.acp_remote_cwd:
                lines = [line for line in lines if "{maibot_workspace}" not in line]
            return (
                "\n".join(lines).format(
                    workspace=self.config.acp_remote_cwd or str(self.workspace),
                    maibot_workspace=str(self.workspace),
                )
                + "\n\n"
            )

        return await asyncio.to_thread(render)

    async def _execute_scope_turn(self, agent: AcpAgent, scope_key: str, batch: List[Dict[str, Any]]) -> None:
        try:
            await agent.run_batch(scope_key, batch)
            self.error = ""
            await self.persist()
        except asyncio.CancelledError:
            # 单会话主动取消或全局暂停均已由 run_batch 发送 session/cancel 并完成收口。
            if scope_key not in self._cancelled_scopes and not self.paused and not self._closing:
                raise
            await self.persist()
        except AgentTurnError as exc:
            self.error = str(exc)
            logger.exception("Agent 本轮执行失败，等待后续请求，不重发原任务")
            await self.persist()
            from .messaging import report_failure

            for target, task_ids in exc.reply_targets.items():
                try:
                    await report_failure(self, target, task_ids, self.error)
                except Exception:
                    # 通知失败必须可诊断，但不能覆盖原始执行错误或阻止其他来源收到通知。
                    logger.exception("Agent 失败通知未送达：target=%s tasks=%s", target, task_ids)
        except Exception as exc:
            self.error, self.paused = str(exc), True
            logger.exception("Agent 执行失败，已暂停")
            await self.persist()
        finally:
            self._active_turns.pop(scope_key, None)
            self._cancelled_scopes.discard(scope_key)
            self._wake.set()

    async def _run(self) -> None:
        while True:
            try:
                self._wake.clear()
                agent = self.require_agent()
                if self.paused:
                    await self._wake.wait()
                    continue

                max_concurrent = agent.effective_max_concurrent_turns
                while not self.paused and len(self._active_turns) < max_concurrent:
                    selected = agent.select_next_runnable_batch(busy_scopes=set(self._active_turns))
                    if selected is None:
                        break
                    scope_key, batch = selected
                    turn_task = asyncio.create_task(
                        self._execute_scope_turn(agent, scope_key, batch),
                        name=f"agent.turn.{scope_key[:12]}",
                    )
                    self._active_turns[scope_key] = turn_task

                await self._wake.wait()
            except asyncio.CancelledError:
                await self._cancel_all_turns()
                raise
            except Exception as exc:
                self.error, self.paused = str(exc), True
                logger.exception("Agent 调度循环异常，已暂停")
                await self.persist()

    async def resume_after_error(self) -> None:
        """新用户输入可重新尝试故障连接，系统输入不能解除暂停。"""
        if self.paused and self.error and not self._manual_pause:
            self.paused = False
            await self.persist()

    async def control(self, operation: str) -> Dict[str, Any]:
        self.require_agent()
        if operation not in {"pause", "resume"}:
            raise ValueError("Agent control 只接受 pause/resume，电脑控制请使用独立电脑接口。")
        if operation == "pause":
            self.paused = True
            self._manual_pause = True
            await self._cancel_all_turns()
        else:
            self.paused, self.error = False, ""
            self._manual_pause = False
        self._wake.set()
        await self.persist()
        return self.status()

    async def cancel_task(
        self,
        *,
        task_id: str = "",
        scope_key: str = "",
        caller_chat_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """取消单个排队任务或正在执行中的指定会话回合，不暂停全局 Agent 队列。"""
        agent = self.require_agent()
        cleaned_task_id = task_id.strip()
        cleaned_scope = scope_key.strip()

        if cleaned_task_id:
            queued_result = await agent.cancel_queued(cleaned_task_id, chat_id=caller_chat_id)
            if queued_result is not None:
                queued_result["chat_name"] = self.resolve_chat_name(queued_result["chat_id"])
                return queued_result

            tracked = agent.tracker.find_task(cleaned_task_id)
            if tracked is None:
                raise ValueError(f"找不到任务：{cleaned_task_id}")
            if caller_chat_id is not None and tracked.chat_id != caller_chat_id:
                raise PermissionError("普通聊天只能取消当前聊天发起的任务。")
            if tracked.status != "running":
                raise ValueError(f"任务 {cleaned_task_id} 当前状态为 {tracked.status}，无法取消。")
            target_scope = tracked.scope_key
        else:
            if caller_chat_id is not None:
                target_scope = agent.scope_key_for(caller_chat_id)
                if cleaned_scope and cleaned_scope != target_scope:
                    raise PermissionError("普通聊天只能取消当前聊天正在执行的任务。")
            else:
                if cleaned_scope:
                    target_scope = cleaned_scope
                elif len(self._active_turns) == 1:
                    target_scope = next(iter(self._active_turns))
                elif not self._active_turns:
                    raise ValueError("当前没有正在执行的 ACP 任务。")
                else:
                    raise ValueError("当前有多个并发会话运行中，请指定 task_id 或 scope_key。")

        turn_task = self._active_turns.get(target_scope)
        if turn_task is None:
            raise ValueError("目标会话当前没有运行中的任务。")

        # 在全局共享会话模式下，普通聊天仅可取消由自己发起的在途任务。
        if caller_chat_id is not None and not agent.uses_per_chat_sessions:
            pending_entry = agent.pending_turns.get(target_scope)
            if pending_entry is None or pending_entry.get("chat_id") != caller_chat_id:
                raise PermissionError("共享会话当前执行的不是本聊天的任务，无法取消。")

        self._cancelled_scopes.add(target_scope)
        await _cancel_task(turn_task)
        chat_id = agent.chat_id_for_scope(target_scope)
        return {
            "cancelled": True,
            "stage": "running",
            "task_id": cleaned_task_id,
            "scope_key": target_scope,
            "chat_id": chat_id,
            "chat_name": self.resolve_chat_name(chat_id),
        }

    async def reset_session(
        self,
        scope_key: str = "",
        *,
        caller_chat_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """重置指定聊天流的外部 ACP 会话（若正在运行则先中止本轮），下次请求重新建会话。"""
        agent = self.require_agent()
        cleaned_scope = scope_key.strip()
        if caller_chat_id is not None:
            if not agent.uses_per_chat_sessions:
                raise PermissionError("当前为全局共享会话模式，普通聊天不能重置共享会话。")
            resolved_scope = agent.scope_key_for(caller_chat_id)
            if cleaned_scope and cleaned_scope != resolved_scope:
                raise PermissionError("普通聊天只能重置当前聊天自己的 ACP 会话。")
        else:
            if cleaned_scope:
                resolved_scope = cleaned_scope
            else:
                resolved_scope = DIRECT_SCOPE_KEY if agent.uses_per_chat_sessions else SHARED_SCOPE_KEY

        turn_task = self._active_turns.get(resolved_scope)
        if turn_task is not None:
            self._cancelled_scopes.add(resolved_scope)
            await _cancel_task(turn_task)

        result = await agent.reset_scope(resolved_scope)
        result["chat_name"] = self.resolve_chat_name(result["chat_id"])
        return result

    async def respond_permission(
        self,
        request_id: str,
        decision: PermissionDecision,
    ) -> Dict[str, Any]:
        """响应一条挂起的 ACP 工具权限审批请求。"""
        agent = self.require_agent()
        result = agent.resolve_permission(request_id, decision)
        result["chat_name"] = self.resolve_chat_name(result.get("chat_id", ""))
        return result

    async def set_session_mode(
        self,
        scope_key: str,
        mode_id: str,
    ) -> Dict[str, Any]:
        """动态切换指定会话的外部 ACP 模式（session/set_mode）。"""
        agent = self.require_agent()
        resolved_scope = scope_key.strip() or (DIRECT_SCOPE_KEY if agent.uses_per_chat_sessions else SHARED_SCOPE_KEY)
        result = await agent.set_session_mode(resolved_scope, mode_id)
        result["chat_name"] = self.resolve_chat_name(result.get("chat_id", ""))
        return result

    async def set_session_config(
        self,
        scope_key: str,
        config_id: str,
        value: Union[str, bool],
    ) -> Dict[str, Any]:
        """动态修改指定会话的外部 ACP 配置选项（session/set_config_option）。"""
        agent = self.require_agent()
        resolved_scope = scope_key.strip() or (DIRECT_SCOPE_KEY if agent.uses_per_chat_sessions else SHARED_SCOPE_KEY)
        result = await agent.set_session_config(resolved_scope, config_id, value)
        result["chat_name"] = self.resolve_chat_name(result.get("chat_id", ""))
        return result

    def status(self, *, chat_id: Optional[str] = None) -> Dict[str, Any]:
        agent = self.agent
        listener = self._mcp_listener
        listener_ready = bool(listener and listener.task and not listener.task.done())
        base: Dict[str, Any] = {
            "enabled": self.config.enabled,
            "name": self.name,
            "agent_id": self.agent_id,
            "backend": "acp",
            "mcp_listener_ready": listener_ready,
            "mcp_listener_error": self._mcp_listener_error,
            "external_session_id": agent.external_session_id if agent is not None else None,
            "paused": self.paused,
            "error": self.error,
            "agent_state": agent.state if agent is not None else "stopped",
            "session_scope": self.config.session_scope,
            "max_concurrent_turns": agent.effective_max_concurrent_turns
            if agent is not None
            else self.config.max_concurrent_turns,
            "acp_turn_timeout": self.config.acp_turn_timeout,
            "active_turns_count": len(self._active_turns),
            "total_queued_count": len(agent.inbox) if agent is not None else 0,
        }
        if agent is None:
            base.update(active_tasks=[], queued_tasks=[], recent_tasks=[], sessions=[], pending_permissions=[])
            return base
        tracked = agent.tracker.snapshot(
            inbox=agent.inbox,
            scope_resolver=agent.scope_key_for,
            chat_name_resolver=self.resolve_chat_name,
            chat_id=chat_id,
        )
        base.update(tracked)
        return base


agent_service = AgentService()
