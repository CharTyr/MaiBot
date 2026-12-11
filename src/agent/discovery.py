"""本机已安装 ACP Agent 自动探测模块（参考 T3 Code 的 Provider CLI 探测体验）。

仅在受控超时内探测可执行文件、版本号与凭据文件存在性，不触发登录弹窗，不读取或回传任何密钥内容。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

import asyncio
import contextlib
import json
import os
import re
import shutil
import sys
import time

from src.common.logger import get_logger

logger = get_logger("agent.discovery")

AgentDetectionStatus = Literal["ready", "needs_adapter", "not_installed"]
AgentLaunchMode = Literal["preset", "desktop_bridge", "native_cli", "native_adapter", "npx_adapter", "none"]

_SEMVER_RE = re.compile(r"\bv?(\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.-]+)?)\b")
_PROBE_TIMEOUT_SEC = 3.5
_PROBE_MAX_OUTPUT_BYTES = 8192


@dataclass(frozen=True)
class _AgentSpec:
    id: str
    name: str
    vendor: str
    description: str
    connection: Literal["dsh", "dsh_desktop", "custom"]
    adapter_bins: Tuple[str, ...] = ()
    cli_bins: Tuple[str, ...] = ()
    native_acp_args: Tuple[str, ...] = ()
    npx_package: str = ""
    install_command: str = ""
    adapter_install_command: str = ""
    docs_url: str = ""
    auth_env_vars: Tuple[str, ...] = ()
    auth_files: Tuple[str, ...] = ()
    version_args: Tuple[str, ...] = ("--version",)
    probe_gemini_acp_flag: bool = False
    is_desktop_bridge: bool = False


_AGENT_SPECS: Tuple[_AgentSpec, ...] = (
    _AgentSpec(
        id="codex",
        name="Codex",
        vendor="OpenAI",
        description="OpenAI Codex CLI，通过官方 ACP 适配器接入。",
        connection="custom",
        adapter_bins=("codex-acp",),
        cli_bins=("codex",),
        npx_package="@agentclientprotocol/codex-acp",
        install_command="npm install -g @openai/codex @agentclientprotocol/codex-acp",
        adapter_install_command="npm install -g @agentclientprotocol/codex-acp",
        docs_url="https://github.com/zed-industries/codex-acp",
        auth_env_vars=("OPENAI_API_KEY", "CODEX_API_KEY"),
        auth_files=("~/.codex/auth.json",),
    ),
    _AgentSpec(
        id="claude",
        name="Claude Code",
        vendor="Anthropic",
        description="Anthropic Claude Code CLI，通过官方 ACP 适配器接入。",
        connection="custom",
        adapter_bins=("claude-agent-acp", "claude-code-acp"),
        cli_bins=("claude",),
        npx_package="@agentclientprotocol/claude-agent-acp",
        install_command="npm install -g @anthropic-ai/claude-code @agentclientprotocol/claude-agent-acp",
        adapter_install_command="npm install -g @agentclientprotocol/claude-agent-acp",
        docs_url="https://github.com/zed-industries/claude-agent-acp",
        auth_env_vars=("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"),
        auth_files=("~/.claude/.credentials.json", "~/.claude.json"),
    ),
    _AgentSpec(
        id="opencode",
        name="OpenCode",
        vendor="OpenCode",
        description="开源终端 Coding Agent，原生支持 opencode acp。",
        connection="custom",
        adapter_bins=("opencode-acp",),
        cli_bins=("opencode",),
        native_acp_args=("acp",),
        install_command="npm install -g opencode-ai",
        docs_url="https://opencode.ai/docs/acp/",
        auth_env_vars=("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"),
        auth_files=("~/.local/share/opencode/auth.json",),
    ),
    _AgentSpec(
        id="gemini",
        name="Gemini CLI",
        vendor="Google",
        description="Google Gemini CLI，原生支持 --acp 模式。",
        connection="custom",
        cli_bins=("gemini",),
        native_acp_args=("--acp",),
        install_command="npm install -g @google/gemini-cli",
        docs_url="https://github.com/google-gemini/gemini-cli",
        auth_env_vars=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        auth_files=("~/.gemini/oauth_creds.json", "~/.gemini/google_accounts.json"),
        probe_gemini_acp_flag=True,
    ),
    _AgentSpec(
        id="dsh",
        name="dsh CLI",
        vendor="DeepSeek",
        description="MaiBot 原生预设，自动以 dsh --profile acp 启动。",
        connection="dsh",
        cli_bins=("dsh",),
        install_command="npm install -g @deepseek-ai/dsh",
        auth_env_vars=("DEEPSEEK_API_KEY",),
        auth_files=("~/.dsh/config.json", "~/.dsh/config.toml"),
    ),
    _AgentSpec(
        id="dsh_desktop",
        name="dsh Desktop",
        vendor="DeepSeek",
        description="连接正在运行的 dsh Desktop 应用桥接文件（共享桌面会话）。",
        connection="dsh_desktop",
        install_command="dsh plugin --profile desktop add https://github.com/SengokuCola/dsh-maibot-bridge/releases/download/v0.1.1/dsh-maibot-bridge-0.1.1.tgz",
        is_desktop_bridge=True,
    ),
    _AgentSpec(
        id="kimi",
        name="Kimi CLI",
        vendor="Moonshot",
        description="Moonshot Kimi CLI，原生支持 kimi acp。",
        connection="custom",
        cli_bins=("kimi",),
        native_acp_args=("acp",),
        install_command="uv tool install kimi-cli",
        auth_env_vars=("MOONSHOT_API_KEY", "KIMI_API_KEY"),
        auth_files=("~/.kimi/config.toml", "~/.kimi/credentials.json"),
    ),
    _AgentSpec(
        id="goose",
        name="Goose",
        vendor="Block",
        description="Block Goose Agent，原生支持 goose acp。",
        connection="custom",
        cli_bins=("goose",),
        native_acp_args=("acp",),
        install_command="brew install block-goose-cli",
        auth_env_vars=("OPENAI_API_KEY", "ANTHROPIC_API_KEY"),
        auth_files=("~/.config/goose/config.yaml",),
    ),
)


@dataclass
class _ResolvedBinary:
    name: str
    resolved_path: str
    in_default_path: bool

    @property
    def launch_command(self) -> str:
        """若默认 PATH 即可命中则保留简短命令名，否则回填绝对路径以便守护进程直接启动。"""
        return self.name if self.in_default_path else self.resolved_path


@dataclass
class DetectedAgentResult:
    id: str
    name: str
    vendor: str
    description: str
    status: AgentDetectionStatus
    launch_mode: AgentLaunchMode
    connection: Literal["dsh", "dsh_desktop", "custom"]
    acp_command: str = ""
    acp_args: List[str] = field(default_factory=list)
    desktop_manifest: str = ""
    cli_path: str = ""
    adapter_path: str = ""
    version: str = ""
    auth_ready: Optional[bool] = None
    auth_hint: str = ""
    install_command: str = ""
    docs_url: str = ""
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "vendor": self.vendor,
            "description": self.description,
            "status": self.status,
            "launch_mode": self.launch_mode,
            "connection": self.connection,
            "acp_command": self.acp_command,
            "acp_args": list(self.acp_args),
            "desktop_manifest": self.desktop_manifest,
            "cli_path": self.cli_path,
            "adapter_path": self.adapter_path,
            "version": self.version,
            "auth_ready": self.auth_ready,
            "auth_hint": self.auth_hint,
            "install_command": self.install_command,
            "docs_url": self.docs_url,
            "notes": self.notes,
        }


def _collect_extra_bin_dirs(home: Path, env: Dict[str, str]) -> List[str]:
    candidates: List[Path] = []
    if os.name == "nt":
        appdata = env.get("APPDATA")
        local_appdata = env.get("LOCALAPPDATA")
        if appdata:
            candidates.append(Path(appdata) / "npm")
        if local_appdata:
            candidates.extend(
                [
                    Path(local_appdata) / "Volta" / "bin",
                    Path(local_appdata) / "pnpm",
                    Path(local_appdata) / "Programs" / "nodejs",
                ]
            )
        candidates.extend(
            [
                home / ".local" / "bin",
                home / ".cargo" / "bin",
                home / ".bun" / "bin",
                home / ".volta" / "bin",
            ]
        )
    else:
        candidates.extend(
            [
                home / ".local" / "bin",
                home / ".npm-global" / "bin",
                home / ".bun" / "bin",
                home / ".cargo" / "bin",
                home / ".volta" / "bin",
                home / ".asdf" / "shims",
                home / ".local" / "share" / "mise" / "shims",
                home / ".opencode" / "bin",
                home / ".claude" / "local",
                home / ".local" / "share" / "pnpm",
                home / ".pnpm-global" / "bin",
                home / ".yarn" / "bin",
                Path("/opt/homebrew/bin"),
                Path("/usr/local/bin"),
            ]
        )
        # 自动发现 nvm 下的最新 Node 版本目录（兼容 systemd / 非交互 shell 场景）
        nvm_versions = home / ".nvm" / "versions" / "node"
        if nvm_versions.is_dir():
            with contextlib.suppress(OSError):
                node_dirs = sorted(
                    (p for p in nvm_versions.iterdir() if p.is_dir()),
                    key=lambda p: tuple(int(part) for part in re.findall(r"\d+", p.name)) or (0,),
                    reverse=True,
                )
                for node_dir in node_dirs[:4]:
                    candidates.append(node_dir / "bin")
        # 兼容 fnm 安装目录
        fnm_root = home / ".local" / "share" / "fnm" / "node-versions"
        if fnm_root.is_dir():
            with contextlib.suppress(OSError):
                fnm_dirs = sorted(
                    (p for p in fnm_root.iterdir() if p.is_dir()),
                    key=lambda p: tuple(int(part) for part in re.findall(r"\d+", p.name)) or (0,),
                    reverse=True,
                )
                for fnm_dir in fnm_dirs[:3]:
                    candidates.append(fnm_dir / "installation" / "bin")

    result: List[str] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        with contextlib.suppress(OSError):
            if path.is_dir():
                seen.add(key)
                result.append(key)
    return result


def build_augmented_path(env: Optional[Dict[str, str]] = None, *, home: Optional[Path] = None) -> str:
    """构建包含默认 PATH 及常见包管理器目录的搜索路径，解决守护进程 PATH 精简问题。"""
    source_env = dict(os.environ if env is None else env)
    resolved_home = home if home is not None else Path.home()
    default_path = source_env.get("PATH", "")
    parts: List[str] = [p for p in default_path.split(os.pathsep) if p]
    seen = {os.path.normcase(os.path.normpath(p)) for p in parts}
    for extra in _collect_extra_bin_dirs(resolved_home, source_env):
        norm = os.path.normcase(os.path.normpath(extra))
        if norm not in seen:
            seen.add(norm)
            parts.append(extra)
    return os.pathsep.join(parts)


def _resolve_binary(
    names: Sequence[str],
    *,
    default_path: str,
    augmented_path: str,
) -> Optional[_ResolvedBinary]:
    for name in names:
        default_hit = shutil.which(name, path=default_path) if default_path else None
        if default_hit:
            return _ResolvedBinary(name=name, resolved_path=default_hit, in_default_path=True)
        extra_hit = shutil.which(name, path=augmented_path) if augmented_path else None
        if extra_hit:
            return _ResolvedBinary(name=name, resolved_path=extra_hit, in_default_path=False)
    return None


def _extract_version_text(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    m = _SEMVER_RE.search(text)
    if m:
        return m.group(1)
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if not first_line:
        return ""
    return first_line[:48]


async def _run_quick_cli(
    executable: str,
    args: Sequence[str],
    *,
    augmented_path: str,
    timeout: float = _PROBE_TIMEOUT_SEC,
) -> Tuple[int, str]:
    """安全执行轻量只读探测命令（如 --version / --help），严格限时并隔离 stdin。"""
    probe_env = dict(os.environ)
    if augmented_path:
        probe_env["PATH"] = augmented_path
    probe_env.setdefault("NO_COLOR", "1")
    probe_env.setdefault("CI", "1")
    proc: Optional[asyncio.subprocess.Process] = None
    try:
        proc = await asyncio.create_subprocess_exec(
            executable,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=probe_env,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        combined = (stdout or b"")[:_PROBE_MAX_OUTPUT_BYTES] + b"\n" + (stderr or b"")[:_PROBE_MAX_OUTPUT_BYTES]
        return int(proc.returncode or 0), combined.decode("utf-8", errors="replace")
    except (asyncio.TimeoutError, OSError):
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=0.5)
        return -1, ""


def _check_auth_status(
    spec: _AgentSpec,
    *,
    env: Dict[str, str],
    home: Path,
) -> Tuple[Optional[bool], str]:
    if not spec.auth_env_vars and not spec.auth_files:
        return None, ""
    for var_name in spec.auth_env_vars:
        if env.get(var_name, "").strip():
            return True, f"已检测到环境变量 {var_name}"
    if spec.id == "codex":
        codex_home = env.get("CODEX_HOME", "").strip()
        if codex_home:
            auth_candidate = Path(codex_home).expanduser() / "auth.json"
            with contextlib.suppress(OSError):
                if auth_candidate.is_file() and auth_candidate.stat().st_size > 2:
                    return True, "已检测到本机 Codex 登录凭据"
    if spec.id == "dsh":
        dsh_home = env.get("DSH_HOME", "").strip()
        if dsh_home:
            dsh_dir = Path(dsh_home).expanduser()
            with contextlib.suppress(OSError):
                if dsh_dir.is_dir() and any(dsh_dir.iterdir()):
                    return True, "已检测到 DSH_HOME 配置目录"
    for raw_path in spec.auth_files:
        expanded = home / raw_path[2:] if raw_path.startswith("~/") else Path(raw_path).expanduser()
        with contextlib.suppress(OSError):
            if expanded.is_file() and expanded.stat().st_size > 2:
                return True, f"已检测到本机配置 {raw_path}"
    return False, "未检测到本机登录凭据，首次连接前请先在终端完成登录或配置 API Key"


def _probe_dsh_desktop(
    spec: _AgentSpec,
    *,
    home: Path,
    configured_manifest: str = "",
) -> DetectedAgentResult:
    candidates: List[Path] = []
    if configured_manifest.strip():
        candidates.append(Path(configured_manifest.strip()).expanduser())
    default_manifest = home / ".dsh" / "maibot-desktop.json"
    if default_manifest not in candidates:
        candidates.append(default_manifest)

    for candidate in candidates:
        with contextlib.suppress(OSError, ValueError, TypeError):
            if not candidate.is_file():
                continue
            raw = candidate.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and (
                isinstance(parsed.get("port"), int)
                or isinstance(parsed.get("url"), str)
                or isinstance(parsed.get("endpoint"), str)
            ):
                return DetectedAgentResult(
                    id=spec.id,
                    name=spec.name,
                    vendor=spec.vendor,
                    description=spec.description,
                    status="ready",
                    launch_mode="desktop_bridge",
                    connection="dsh_desktop",
                    desktop_manifest=str(candidate) if candidate != default_manifest else "",
                    cli_path=str(candidate),
                    auth_ready=True,
                    auth_hint="已检测到 Desktop 桥接清单文件",
                    install_command=spec.install_command,
                    notes="直接连接正在运行的 dsh Desktop，不另起子进程。",
                )

    return DetectedAgentResult(
        id=spec.id,
        name=spec.name,
        vendor=spec.vendor,
        description=spec.description,
        status="not_installed",
        launch_mode="none",
        connection="dsh_desktop",
        install_command=spec.install_command,
        notes="未检测到 ~/.dsh/maibot-desktop.json，需先在 dsh Desktop 安装桥接插件并保持应用运行。",
    )


async def _probe_single_agent(
    spec: _AgentSpec,
    *,
    default_path: str,
    augmented_path: str,
    env: Dict[str, str],
    home: Path,
    npx_bin: Optional[_ResolvedBinary],
    bunx_bin: Optional[_ResolvedBinary],
    configured_desktop_manifest: str = "",
) -> DetectedAgentResult:
    if spec.is_desktop_bridge:
        return await asyncio.to_thread(
            _probe_dsh_desktop,
            spec,
            home=home,
            configured_manifest=configured_desktop_manifest,
        )

    def _resolve_sync() -> Tuple[Optional[_ResolvedBinary], Optional[_ResolvedBinary], Optional[bool], str]:
        a_bin = (
            _resolve_binary(spec.adapter_bins, default_path=default_path, augmented_path=augmented_path)
            if spec.adapter_bins
            else None
        )
        c_bin = (
            _resolve_binary(spec.cli_bins, default_path=default_path, augmented_path=augmented_path)
            if spec.cli_bins
            else None
        )
        a_ready, a_hint = _check_auth_status(spec, env=env, home=home)
        return a_bin, c_bin, a_ready, a_hint

    adapter_bin, cli_bin, auth_ready, auth_hint = await asyncio.to_thread(_resolve_sync)

    # 1. 原生内置 ACP 的 CLI（如 opencode acp / gemini --acp / dsh / kimi acp / goose acp）优先于第三方桥接
    if cli_bin is not None and not spec.npx_package:
        rc, out = await _run_quick_cli(
            cli_bin.resolved_path,
            spec.version_args,
            augmented_path=augmented_path,
        )
        version = _extract_version_text(out) if rc == 0 else ""
        acp_args = list(spec.native_acp_args)
        if spec.probe_gemini_acp_flag:
            help_rc, help_out = await _run_quick_cli(
                cli_bin.resolved_path,
                ("--help",),
                augmented_path=augmented_path,
            )
            if help_rc == 0 and help_out:
                if "--acp" in help_out:
                    acp_args = ["--acp"]
                elif "--experimental-acp" in help_out:
                    acp_args = ["--experimental-acp"]
        launch_mode: AgentLaunchMode = "preset" if spec.connection == "dsh" else "native_cli"
        notes = (
            "使用 MaiBot 内置 dsh 预设，自动附加 --profile acp。"
            if spec.connection == "dsh"
            else f"已检测到本机 {cli_bin.name}，可直接以原生 ACP 模式启动。"
        )
        return DetectedAgentResult(
            id=spec.id,
            name=spec.name,
            vendor=spec.vendor,
            description=spec.description,
            status="ready",
            launch_mode=launch_mode,
            connection=spec.connection,
            acp_command=cli_bin.launch_command,
            acp_args=acp_args,
            cli_path=cli_bin.resolved_path,
            version=version,
            auth_ready=auth_ready,
            auth_hint=auth_hint,
            install_command=spec.install_command,
            docs_url=spec.docs_url,
            notes=notes,
        )

    # 2. 已安装专用 ACP 适配器（例如 codex-acp / claude-agent-acp / opencode-acp）
    if adapter_bin is not None:
        version_target = cli_bin or adapter_bin
        rc, out = await _run_quick_cli(
            version_target.resolved_path,
            spec.version_args,
            augmented_path=augmented_path,
        )
        version = _extract_version_text(out) if rc == 0 else ""
        return DetectedAgentResult(
            id=spec.id,
            name=spec.name,
            vendor=spec.vendor,
            description=spec.description,
            status="ready",
            launch_mode="native_adapter",
            connection=spec.connection,
            acp_command=adapter_bin.launch_command,
            acp_args=[],
            cli_path=cli_bin.resolved_path if cli_bin else "",
            adapter_path=adapter_bin.resolved_path,
            version=version,
            auth_ready=auth_ready,
            auth_hint=auth_hint,
            install_command=spec.adapter_install_command or spec.install_command,
            docs_url=spec.docs_url,
            notes=f"已检测到本机适配器 {adapter_bin.name}，可直接一键启用。",
        )

    # 3. 本机已安装基础 CLI（如 codex / claude），但尚未全局安装独立适配器
    if cli_bin is not None and spec.npx_package:
        rc, out = await _run_quick_cli(
            cli_bin.resolved_path,
            spec.version_args,
            augmented_path=augmented_path,
        )
        version = _extract_version_text(out) if rc == 0 else ""
        runner = npx_bin or bunx_bin
        if runner is not None:
            runner_args = ["-y", spec.npx_package] if runner.name == "npx" else [spec.npx_package]
            return DetectedAgentResult(
                id=spec.id,
                name=spec.name,
                vendor=spec.vendor,
                description=spec.description,
                status="ready",
                launch_mode="npx_adapter",
                connection="custom",
                acp_command=runner.launch_command,
                acp_args=runner_args,
                cli_path=cli_bin.resolved_path,
                version=version,
                auth_ready=auth_ready,
                auth_hint=auth_hint,
                install_command=spec.adapter_install_command or spec.install_command,
                docs_url=spec.docs_url,
                notes=(
                    f"已检测到本机 {cli_bin.name}，将通过 {runner.name} 启动官方 {spec.npx_package} 适配器"
                    "（首次运行会自动拉取；也可全局安装以加快启动）。"
                ),
            )
        return DetectedAgentResult(
            id=spec.id,
            name=spec.name,
            vendor=spec.vendor,
            description=spec.description,
            status="needs_adapter",
            launch_mode="none",
            connection="custom",
            cli_path=cli_bin.resolved_path,
            version=version,
            auth_ready=auth_ready,
            auth_hint=auth_hint,
            install_command=spec.adapter_install_command or spec.install_command,
            docs_url=spec.docs_url,
            notes=f"已检测到本机 {cli_bin.name}，但缺少 ACP 适配器与 npx/bunx，请先安装 {spec.npx_package}。",
        )

    # 4. 未安装
    return DetectedAgentResult(
        id=spec.id,
        name=spec.name,
        vendor=spec.vendor,
        description=spec.description,
        status="not_installed",
        launch_mode="none",
        connection=spec.connection,
        auth_ready=auth_ready if auth_ready else None,
        auth_hint=auth_hint if auth_ready else "",
        install_command=spec.install_command,
        docs_url=spec.docs_url,
    )


_STATUS_ORDER: Dict[AgentDetectionStatus, int] = {
    "ready": 0,
    "needs_adapter": 1,
    "not_installed": 2,
}
_MODE_ORDER: Dict[AgentLaunchMode, int] = {
    "native_adapter": 0,
    "native_cli": 1,
    "preset": 2,
    "desktop_bridge": 3,
    "npx_adapter": 4,
    "none": 5,
}


async def detect_local_acp_agents(
    *,
    env: Optional[Dict[str, str]] = None,
    home: Optional[Path] = None,
    configured_desktop_manifest: str = "",
) -> Dict[str, Any]:
    """并发探测本机已安装的 ACP Agent 及可用适配器，返回可直接供 WebUI 一键填入的结构化清单。"""
    source_env = dict(os.environ if env is None else env)
    resolved_home = home if home is not None else Path.home()
    default_path = source_env.get("PATH", "")
    def _prepare_env_sync() -> Tuple[str, Optional[_ResolvedBinary], Optional[_ResolvedBinary]]:
        aug = build_augmented_path(source_env, home=resolved_home)
        npx_hit = _resolve_binary(("npx",), default_path=default_path, augmented_path=aug)
        bunx_hit = _resolve_binary(("bunx",), default_path=default_path, augmented_path=aug)
        return aug, npx_hit, bunx_hit

    augmented_path, npx_bin, bunx_bin = await asyncio.to_thread(_prepare_env_sync)
    runners: List[str] = []
    if npx_bin is not None:
        runners.append("npx")
    if bunx_bin is not None:
        runners.append("bunx")

    results = list(
        await asyncio.gather(
            *(
                _probe_single_agent(
                    spec,
                    default_path=default_path,
                    augmented_path=augmented_path,
                    env=source_env,
                    home=resolved_home,
                    npx_bin=npx_bin,
                    bunx_bin=bunx_bin,
                    configured_desktop_manifest=configured_desktop_manifest,
                )
                for spec in _AGENT_SPECS
            )
        )
    )
    results.sort(key=lambda item: (_STATUS_ORDER[item.status], _MODE_ORDER[item.launch_mode]))

    ready_count = sum(1 for item in results if item.status == "ready")
    installed_count = sum(1 for item in results if item.status in ("ready", "needs_adapter"))
    return {
        "detected_at": time.time(),
        "platform": sys.platform,
        "ready_count": ready_count,
        "installed_count": installed_count,
        "package_runners": runners,
        "agents": [item.to_dict() for item in results],
    }
