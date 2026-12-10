"""ACP v1 的双向 NDJSON 连接，支持子进程 stdio、Desktop 本机桥接与 MCP 传输自动适配。"""

from collections import deque
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys

from src.common.logger import get_logger

from .config import AgentConfig
from .mcp_stdio_bridge import ENV_BRIDGE_TOKEN, ENV_BRIDGE_URL

logger = get_logger("agent.acp")

_STDERR_PAIRING_URL_RE = re.compile(r"https?://[^\s]*/pair#[^\s]*", re.IGNORECASE)
_STDERR_SIGN_IN_URL_RE = re.compile(r"https?://accounts\.google\.com[^\s]*", re.IGNORECASE)
_STDERR_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._\-+=/]+", re.IGNORECASE)
_STDERR_BASIC_AUTH_RE = re.compile(r"\bAuthorization:\s*Basic\s+\S+", re.IGNORECASE)
_STDERR_API_KEY_RE = re.compile(r"\bx-api-key:\s*\S+", re.IGNORECASE)
_STDERR_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9][A-Za-z0-9_-]{7,}|ghp_[A-Za-z0-9]+|xox[a-zA-Z]-[A-Za-z0-9-]+)\b"
)

ACP_AUTH_REQUIRED_CODE = -32000


def sanitize_acp_stderr(text: str, *, home_dir: Optional[str] = None) -> str:
    """对外展示或记录 ACP stderr 前清理控制字符、脱敏令牌并折叠用户主目录。"""
    cleaned = text.replace("\x00", "")
    homes = [
        value
        for value in (os.environ.get("HOME"), os.environ.get("USERPROFILE"), home_dir or str(Path.home()))
        if isinstance(value, str) and len(value) > 1
    ]
    for home in dict.fromkeys(homes):
        cleaned = cleaned.replace(home, "~")
    cleaned = _STDERR_PAIRING_URL_RE.sub("[pairing-url]", cleaned)
    cleaned = _STDERR_SIGN_IN_URL_RE.sub("[sign-in-url]", cleaned)
    cleaned = _STDERR_BEARER_RE.sub("Bearer [redacted]", cleaned)
    cleaned = _STDERR_BASIC_AUTH_RE.sub("Authorization: Basic [redacted]", cleaned)
    cleaned = _STDERR_API_KEY_RE.sub("x-api-key: [redacted]", cleaned)
    cleaned = _STDERR_SECRET_TOKEN_RE.sub("[redacted]", cleaned)
    return cleaned


def resolve_resume_method(capabilities: Dict[str, Any]) -> Optional[str]:
    """根据对端 ACP 能力声明选择会话恢复方法：优先 session/resume，其次 session/load。"""
    session_caps = capabilities.get("sessionCapabilities")
    if isinstance(session_caps, dict) and "resume" in session_caps and session_caps.get("resume") is not None:
        return "resume"
    if capabilities.get("loadSession") is True:
        return "load"
    return None


def _extract_bearer_token(http_mount: Dict[str, Any]) -> str:
    headers = http_mount.get("headers")
    if not isinstance(headers, list):
        return ""
    for item in headers:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        value = item.get("value")
        if isinstance(name, str) and name.lower() == "authorization" and isinstance(value, str):
            stripped = value.strip()
            if stripped.lower().startswith("bearer "):
                return stripped[7:].strip()
            return stripped
    return ""


def _maibot_project_root() -> str:
    return str(Path(__file__).resolve().parents[2])


def build_mcp_server_mount(
    capabilities: Dict[str, Any],
    http_mount: Dict[str, Any],
    *,
    remote_cwd: str = "",
    python_executable: Optional[str] = None,
) -> Dict[str, Any]:
    """根据外部 Agent 的 mcpCapabilities 自动选择 HTTP 直连或本机 stdio↔HTTP 桥接挂载。"""
    if http_mount.get("type") != "http":
        return dict(http_mount)
    mcp_caps = capabilities.get("mcpCapabilities")
    if isinstance(mcp_caps, dict) and mcp_caps.get("http") is True:
        return dict(http_mount)
    if remote_cwd:
        raise ValueError(
            "外部 Agent 未声明 HTTP MCP 能力，且已配置远程工作目录，无法使用本机 stdio MCP 桥接挂载麦麦工具"
        )
    url = str(http_mount.get("url") or "").strip()
    if not url:
        raise ValueError("麦麦 MCP 服务地址缺失，无法构造 stdio 桥接挂载")
    token = _extract_bearer_token(http_mount)
    project_root = _maibot_project_root()
    existing_pythonpath = os.environ.get("PYTHONPATH", "").strip()
    pythonpath = f"{project_root}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else project_root
    return {
        "name": str(http_mount.get("name") or "maibot-agent"),
        "command": python_executable or sys.executable,
        "args": ["-m", "src.agent.mcp_stdio_bridge"],
        "env": [
            {"name": ENV_BRIDGE_URL, "value": url},
            {"name": ENV_BRIDGE_TOKEN, "value": token},
            {"name": "PYTHONPATH", "value": pythonpath},
        ],
    }


def format_acp_error(error: Dict[str, Any], auth_methods: Sequence[Dict[str, Any]] = ()) -> str:
    """将 ACP JSON-RPC 错误格式化为清晰说明；针对标准 -32000 认证错误补充登录指引。"""
    if error.get("code") != ACP_AUTH_REQUIRED_CODE:
        return "ACP: " + json.dumps(error, ensure_ascii=False)
    message = str(error.get("message") or "需要身份认证").strip()
    data = error.get("data")
    hint_parts: List[str] = []
    if isinstance(data, dict):
        for key in ("hint", "details", "description"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                hint_parts.append(val.strip())
    method_labels: List[str] = []
    for method in auth_methods:
        if not isinstance(method, dict):
            continue
        name = str(method.get("name") or method.get("id") or "").strip()
        vars_list = method.get("vars")
        var_names = [
            str(var.get("name")).strip()
            for var in (vars_list if isinstance(vars_list, list) else [])
            if isinstance(var, dict) and isinstance(var.get("name"), str) and var["name"].strip()
        ]
        if name and var_names:
            method_labels.append(f"{name}（环境变量：{', '.join(var_names)}）")
        elif name:
            method_labels.append(name)
        elif var_names:
            method_labels.append(f"环境变量 {', '.join(var_names)}")
    detail = f"{message}" + (f"（{'；'.join(hint_parts)}）" if hint_parts else "")
    guidance = (
        f"请在外部 Agent CLI 中先完成登录，或检查认证配置（支持方式：{' / '.join(method_labels)}）。"
        if method_labels
        else "请先在外部 Agent CLI 中完成登录或配置 API Key 后重试。"
    )
    return f"外部 Agent 需要身份认证（ACP -32000）：{detail}。{guidance}"


def session_cwd(config: AgentConfig, local_cwd: Path) -> str:
    """远端路径不能经过本机的 resolve/expanduser，也不能在本机 mkdir。"""
    remote = config.acp_remote_cwd
    if not remote:
        return str(local_cwd)
    if config.connection == "dsh":
        raise ValueError("ACP 远程会话工作目录仅适用于自定义 ACP 或 Desktop 隧道连接")
    if not (PurePosixPath(remote).is_absolute() or PureWindowsPath(remote).is_absolute()):
        raise ValueError("ACP 远程会话工作目录必须是远端已存在的绝对路径，不能使用 ~ 或相对路径")
    return remote


def desktop_manifest(config: AgentConfig) -> Path:
    return (
        Path(config.desktop_manifest).expanduser()
        if config.desktop_manifest
        else Path.home() / ".dsh" / "maibot-desktop.json"
    ).absolute()


class ACPRequestError(RuntimeError):
    """对端已返回请求错误，与断线或超时导致的结果未知区分。"""

    def __init__(self, error: Dict[str, Any], *, auth_methods: Sequence[Dict[str, Any]] = ()) -> None:
        self.error = error
        self.is_auth_required = error.get("code") == ACP_AUTH_REQUIRED_CODE
        super().__init__(format_acp_error(error, auth_methods))


class ACPConnection:
    def __init__(
        self,
        update: Callable[[Dict[str, Any]], Awaitable[None]],
        *,
        permission_handler: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
    ) -> None:
        self.update = update
        self.permission_handler = permission_handler
        self.process: Optional[asyncio.subprocess.Process] = None
        self.stdout: Optional[asyncio.StreamReader] = None
        self.stdin: Optional[asyncio.StreamWriter] = None
        self._reader: Optional[asyncio.Task[None]] = None
        self._stderr: Optional[asyncio.Task[None]] = None
        self._server_tasks: Set[asyncio.Task[None]] = set()
        self._errors = deque(maxlen=20)
        self._pending: Dict[int, asyncio.Future[Any]] = {}
        self._sequence = 0
        self._write_lock = asyncio.Lock()
        self.failure: Optional[Exception] = None
        self.capabilities: Dict[str, Any] = {}
        self.auth_methods: List[Dict[str, Any]] = []
        self._remote_cwd_configured: str = ""

    async def initialize(
        self,
        config: AgentConfig,
        cwd: Path,
        client_name: str,
        *,
        mcp_port: Optional[int] = None,
        require_http_mcp: bool = True,
    ) -> Dict[str, Any]:
        """两种 ACP 使用方共用连接选择和握手，业务状态由各自保存。"""
        self._remote_cwd_configured = config.acp_remote_cwd
        if config.connection == "dsh_desktop":
            await self.connect_desktop(desktop_manifest(config), config.acp_timeout)
        else:
            args = ["--profile", "acp"] if config.connection == "dsh" else config.acp_args
            if any("{mcp_port}" in arg for arg in args):
                if mcp_port is None:
                    raise ValueError("ACP 启动参数使用了 {mcp_port}，但工具服务尚未启动")
                # 仅替换已知占位符，保留远端命令中其他 JSON/shell 花括号。
                args = [arg.replace("{mcp_port}", str(mcp_port)) for arg in args]
            await self.start(config.acp_command, args, str(cwd), config.acp_env)
        initialized = await self.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientInfo": {"name": client_name, "version": "1"},
                "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            },
            config.acp_timeout,
        )
        if initialized["protocolVersion"] != 1:
            raise ValueError("外部 Agent 未协商 ACP v1")
        raw_auth_methods = initialized.get("authMethods")
        self.auth_methods = (
            [item for item in raw_auth_methods if isinstance(item, dict)] if isinstance(raw_auth_methods, list) else []
        )
        capabilities = initialized["agentCapabilities"]
        self.capabilities = capabilities if isinstance(capabilities, dict) else {}
        if require_http_mcp and not self.capabilities.get("mcpCapabilities", {}).get("http", False):
            if config.acp_remote_cwd:
                raise ValueError(
                    "外部 Agent 未声明 HTTP MCP 能力，且已配置远程工作目录，无法使用本机 stdio MCP 桥接挂载麦麦工具"
                )
            logger.info("外部 Agent 未声明 HTTP MCP 能力，将自动启用本机 stdio↔HTTP MCP 桥接挂载麦麦工具")
        return self.capabilities

    async def open_session(
        self,
        cwd: str,
        mount: Optional[Dict[str, Any]],
        session_id: Optional[str],
        timeout: float,
        *,
        resume_method: str = "resume",
    ) -> Dict[str, Any]:
        effective_mount = (
            build_mcp_server_mount(self.capabilities, mount, remote_cwd=self._remote_cwd_configured)
            if mount is not None and self.capabilities and mount.get("type") == "http"
            else mount
        )
        params: Dict[str, Any] = {
            "cwd": str(cwd),
            "mcpServers": [effective_mount] if effective_mount is not None else [],
        }
        if session_id:
            params["sessionId"] = session_id
            method = "session/load" if resume_method == "load" else "session/resume"
        else:
            method = "session/new"
        return await self.request(method, params, timeout)

    async def select_model(
        self,
        config: AgentConfig,
        session: Dict[str, Any],
        session_id: str,
    ) -> Optional[Dict[str, Any]]:
        if not config.acp_model:
            return None
        config_options = session.get("configOptions") or []
        model_option = next(
            (
                option
                for option in config_options
                if isinstance(option, dict) and (option.get("category") == "model" or option.get("id") == "model")
            ),
            None,
        )
        if model_option is None or not isinstance(model_option.get("id"), str):
            raise ValueError("外部 Agent 未提供 model 配置选项")
        result = await self.request(
            "session/set_config_option",
            {
                "sessionId": session_id,
                "configId": model_option["id"],
                "value": config.acp_model,
            },
            config.acp_timeout,
        )
        return result if isinstance(result, dict) else None

    async def start(self, command: str, args: List[str], cwd: str, env: Dict[str, str]) -> None:
        process_env = {**os.environ, **env}
        executable = await asyncio.to_thread(shutil.which, command, path=process_env.get("PATH"))
        if executable is None:
            raise FileNotFoundError(f"找不到 ACP 启动程序：{command}")
        if os.name == "nt":
            self.process = await asyncio.create_subprocess_exec(
                executable,
                *args,
                cwd=cwd,
                env=process_env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        else:
            self.process = await asyncio.create_subprocess_exec(
                executable,
                *args,
                cwd=cwd,
                env=process_env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
                start_new_session=True,
            )
        self.stdout, self.stdin = self.process.stdout, self.process.stdin
        self._reader = asyncio.create_task(self._read_loop(), name="agent.acp.read")
        self._stderr = asyncio.create_task(self._read_errors(), name="agent.acp.stderr")

    async def connect_desktop(self, manifest_path: Path, timeout: float) -> None:
        """连接到正在运行的 dsh Desktop 本机桥接端口；只建协议连接，不托管桌面进程。"""
        if not manifest_path.exists():
            raise FileNotFoundError(
                f"未找到 dsh Desktop 桥接文件：{manifest_path}；请先在 Desktop 安装并启用 dsh-maibot-bridge 插件。"
            )
        try:
            manifest = await asyncio.to_thread(lambda: json.loads(manifest_path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise ValueError(f"无法读取 dsh Desktop 桥接文件：{manifest_path}") from exc
        if not isinstance(manifest, dict):
            raise ValueError(f"dsh Desktop 桥接文件格式无效：{manifest_path}")
        if manifest.get("version") != 1:
            raise ValueError(f"不支持的 dsh Desktop 桥接协议版本：{manifest.get('version')}")
        host, port, token = manifest.get("host"), manifest.get("port"), manifest.get("token")
        if host != "127.0.0.1" or isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f"dsh Desktop 桥接地址必须是本机端口：{manifest_path}")
        if not isinstance(token, str) or not token:
            raise ValueError(f"dsh Desktop 桥接文件缺少令牌：{manifest_path}")
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, limit=16 * 1024 * 1024),
                timeout,
            )
        except OSError as exc:
            raise ConnectionError(
                f"无法连接 dsh Desktop 桥接端口 {host}:{port}，请确认 Desktop 已启动并启用 dsh-maibot-bridge 插件。"
            ) from exc
        try:
            writer.write((json.dumps({"token": token}, ensure_ascii=False) + "\n").encode("utf-8"))
            await asyncio.wait_for(writer.drain(), timeout)
            line = await asyncio.wait_for(reader.readline(), timeout)
            if not line:
                raise ConnectionError("dsh Desktop 桥接拒绝了连接，请重启 Desktop 后重试。")
            reply = json.loads(line)
            if not isinstance(reply, dict) or not reply.get("ok"):
                raise PermissionError(f"dsh Desktop 桥接鉴权失败：{reply.get('error', '未知错误')}")
        except BaseException:
            writer.close()
            await writer.wait_closed()
            raise
        self.stdout, self.stdin = reader, writer
        self._reader = asyncio.create_task(self._read_loop(), name="agent.acp.desktop.read")

    async def send(self, payload: Dict[str, Any]) -> None:
        if self.stdin is None:
            raise RuntimeError("ACP 连接未启动")
        if self.failure is not None:
            raise self.failure
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self.stdin.write(data)
            await self.stdin.drain()

    async def request(self, method: str, params: Dict[str, Any], timeout: Optional[float] = None) -> Any:
        self._sequence += 1
        request_id = self._sequence
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            return await (asyncio.wait_for(future, timeout) if timeout is not None else future)
        finally:
            self._pending.pop(request_id, None)

    async def notify(self, method: str, params: Dict[str, Any]) -> None:
        await self.send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _read_errors(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        while line := await self.process.stderr.readline():
            text = sanitize_acp_stderr(line.decode("utf-8", errors="replace").rstrip())
            if text:
                self._errors.append(text)
                logger.warning("ACP stderr: %s", text)

    async def _read_loop(self) -> None:
        assert self.stdout is not None
        try:
            while line := await self.stdout.readline():
                try:
                    message = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError("ACP stdout 包含非协议输出，请使用 ACP/stdio 模式并将日志写入 stderr") from exc
                if message.get("jsonrpc") != "2.0":
                    raise ValueError("ACP stdout 必须仅包含 JSON-RPC 2.0 消息")
                if "method" in message:
                    if message["method"] == "session/update":
                        await self.update(message["params"])
                    elif "id" in message:
                        # 服务端请求（尤其是人工审批权限）必须异步派发，防止阻塞读循环导致并发会话卡死。
                        req_task = asyncio.create_task(
                            self._server_request(message),
                            name=f"agent.acp.server.{message['id']}",
                        )
                        self._server_tasks.add(req_task)
                        req_task.add_done_callback(self._server_tasks.discard)
                elif message.get("id") in self._pending:
                    future = self._pending[message["id"]]
                    if not future.done():
                        if "error" in message:
                            future.set_exception(ACPRequestError(message["error"], auth_methods=self.auth_methods))
                        else:
                            future.set_result(message["result"])
            raise ConnectionError("ACP 连接已关闭\n" + "\n".join(self._errors))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.failure = exc
        finally:
            for req_task in list(self._server_tasks):
                req_task.cancel()
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(self.failure or ConnectionError("ACP 连接已关闭"))

    async def _server_request(self, message: Dict[str, Any]) -> None:
        response: Dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        if message["method"] == "session/request_permission":
            params = message.get("params") or {}
            if self.permission_handler is not None:
                try:
                    response["result"] = await self.permission_handler(params)
                except asyncio.CancelledError:
                    response["result"] = {"outcome": {"outcome": "cancelled"}}
                    with contextlib.suppress(Exception):
                        await self.send(response)
                    return
                except Exception:
                    logger.warning("ACP 权限审批处理异常，已按取消返回", exc_info=True)
                    response["result"] = {"outcome": {"outcome": "cancelled"}}
            else:
                # 默认兼容路径：只授权这一次，不创建外部持久授权。
                options = params.get("options") if isinstance(params, dict) else []
                option = next(
                    (opt for opt in (options or []) if isinstance(opt, dict) and opt.get("kind") == "allow_once"),
                    None,
                )
                response["result"] = {
                    "outcome": {"outcome": "selected", "optionId": option["optionId"]}
                    if option is not None
                    else {"outcome": "cancelled"}
                }
        else:
            response["error"] = {"code": -32601, "message": "客户端未提供此能力：" + str(message["method"])}
        with contextlib.suppress(ConnectionError, RuntimeError):
            await self.send(response)

    async def close(self, timeout: float) -> None:
        for req_task in list(self._server_tasks):
            req_task.cancel()
        if self._server_tasks:
            await asyncio.gather(*list(self._server_tasks), return_exceptions=True)
            self._server_tasks.clear()
        if self.stdin is not None:
            self.stdin.close()
            if self.process is None:
                await self.stdin.wait_closed()
        if self.process is not None and self.process.returncode is None:
            try:
                await asyncio.wait_for(self.process.wait(), timeout)
            except asyncio.TimeoutError:
                if os.name == "nt":
                    with contextlib.suppress(OSError):
                        killer = await asyncio.create_subprocess_exec(
                            "taskkill",
                            "/PID",
                            str(self.process.pid),
                            "/T",
                            "/F",
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                        )
                        await killer.wait()
                else:
                    import signal

                    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                        os.killpg(os.getpgid(self.process.pid), signal.SIGTERM)
                    try:
                        await asyncio.wait_for(self.process.wait(), min(timeout, 1.5))
                    except asyncio.TimeoutError:
                        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                            os.killpg(os.getpgid(self.process.pid), signal.SIGKILL)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.process.wait(), max(timeout, 2.0))
        for task in (self._reader, self._stderr):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
