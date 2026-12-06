"""向外部 Agent 提供仅监听本机、需要 Bearer 鉴权的 HTTP 工具。"""

from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Iterator, List, Optional, Sequence

from mcp import types
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

import asyncio
import os
import re
import secrets
import socket
import stat
import uvicorn

from src.core.tooling import ToolAvailabilityContext, ToolExecutionContext, ToolInvocation, ToolProvider, ToolRegistry


def read_mcp_bearer(path: Path) -> str:
    """从私有普通文件读取令牌，不将文件内容放入诊断或配置。"""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as secret:
        mode = os.fstat(secret.fileno()).st_mode
        if not stat.S_ISREG(mode) or (os.name == "posix" and mode & 0o077):
            raise ValueError("Agent MCP 令牌必须使用私有普通文件（权限 0600 或更严格）")
        token = secret.read(259)
    if not re.fullmatch(rb"[A-Za-z0-9_-]{32,256}(?:\r?\n)?", token):
        raise ValueError("Agent MCP 令牌必须是 32–256 个 URL 安全 ASCII 字符")
    return token.rstrip(b"\r\n").decode("ascii")


class _EmbeddedMCPServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        # MCP 是宿主的异步任务，不接管麦麦进程的关停信号。
        yield


class ToolMCPServer:
    def __init__(
        self, providers: Sequence[ToolProvider], session_id: str, timeout: float, *, port: int = 0,
        bearer: Optional[str] = None,
    ) -> None:
        self.registry = ToolRegistry()
        for provider in providers:
            self.registry.register_provider(provider)
        self.session_id = session_id
        self.timeout = timeout
        self.token = bearer if bearer is not None else secrets.token_urlsafe(32)
        self.url = ""
        self.port: Optional[int] = None
        self._bind_port = port
        self.server: Optional[uvicorn.Server] = None
        self.task: Optional[asyncio.Task[None]] = None

    async def start(self) -> Dict[str, Any]:
        provider = self.registry
        server = Server("maibot-agent")

        @server.list_tools()
        async def list_tools() -> List[types.Tool]:
            specs = await provider.list_tools(ToolAvailabilityContext(session_id=self.session_id))
            return [types.Tool(name=spec.name, description=spec.description, inputSchema=spec.parameters_schema) for spec in specs]

        @server.call_tool()
        async def call_tool(name: str, arguments: Dict[str, Any]) -> types.CallToolResult:
            result = await provider.invoke(
                ToolInvocation(name, arguments), ToolExecutionContext(session_id=self.session_id),
            )
            content = [types.TextContent(type="text", text=result.get_history_content())]
            content.extend(types.ImageContent(type="image", data=item.data, mimeType=item.mime_type)
                           for item in result.content_items if item.content_type == "image")
            return types.CallToolResult(content=content, isError=not result.success)

        sock = socket.socket()
        try:
            # POSIX 上允许重启后立即绑定同一端口，不等待旧连接的 TIME_WAIT。
            if os.name == "posix":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self._bind_port))
        except BaseException:
            sock.close()
            raise
        port = sock.getsockname()[1]
        self.port = port
        self.url = f"http://127.0.0.1:{port}/mcp"
        manager = StreamableHTTPSessionManager(server, json_response=True, stateless=True, security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=[f"127.0.0.1:{port}"], allowed_origins=[],
        ))
        endpoint = StreamableHTTPASGIApp(manager)
        token = self.token

        class AuthorizedEndpoint:
            async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
                headers = dict(scope["headers"])
                if not secrets.compare_digest(headers.get(b"authorization", b""), ("Bearer " + token).encode()):
                    await Response(status_code=401)(scope, receive, send)
                    return
                if scope["method"] == "GET":
                    # 无状态工具入口只做请求/响应，不建立额外的服务器 SSE 通知流。
                    await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, send)
                    return
                await endpoint(scope, receive, send)

        @asynccontextmanager
        async def lifespan(_app: Starlette) -> AsyncIterator[None]:
            async with manager.run():
                yield

        app = Starlette(routes=[Route("/mcp", AuthorizedEndpoint(), methods=["GET", "POST", "DELETE"])], lifespan=lifespan)
        self.server = _EmbeddedMCPServer(uvicorn.Config(app, log_config=None, access_log=False, log_level="warning", ws="none"))
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]), name="agent.mcp")
        try:
            async def ready():
                while not self.server.started:
                    if self.task.done():
                        await self.task
                        raise RuntimeError("外接 Agent MCP 服务未能启动")
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(ready(), self.timeout)
        except BaseException:
            await self.close()
            sock.close()
            raise
        return {"type": "http", "name": "maibot-agent", "url": self.url,
                "headers": [{"name": "Authorization", "value": "Bearer " + self.token}]}

    async def close(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self.task), min(self.timeout, 1))
            except asyncio.TimeoutError:
                self.task.cancel()
                try:
                    await self.task
                except asyncio.CancelledError:
                    pass
            self.task = None
