"""本机 ACP Agent 自动探测、/api/webui/agent/detect 接口与非默认 PATH 启动测试。"""

from pathlib import Path
from typing import Any, Dict, List

import os
import stat
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.agent.acp import ACPConnection
from src.agent.discovery import detect_local_acp_agents
from src.webui.routers.agent import router as agent_router


def _make_fake_cli(bin_dir: Path, name: str, *, version: str = "1.2.3", help_text: str = "") -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / name
    body = (
        f"#!{sys.executable}\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        f"if '--help' in args:\n    print({help_text!r})\n"
        f"else:\n    print({version!r})\n"
    )
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


@pytest.mark.asyncio
async def test_detect_codex_via_npx_and_native_adapter_priority(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    default_bin = tmp_path / "bin"
    _make_fake_cli(default_bin, "codex", version="codex-cli 0.42.0")
    _make_fake_cli(default_bin, "npx", version="10.9.0")
    # 写入非空 auth.json（探测只核验存在性，绝不读取或回传其中密钥）
    (home / ".codex").mkdir()
    (home / ".codex" / "auth.json").write_text('{"token":"SUPER_SECRET_SHOULD_NOT_LEAK"}', encoding="utf-8")

    env = {"PATH": str(default_bin)}
    res = await detect_local_acp_agents(env=env, home=home)
    codex = next(a for a in res["agents"] if a["id"] == "codex")
    assert codex["status"] == "ready"
    assert codex["launch_mode"] == "npx_adapter"
    assert codex["connection"] == "custom"
    assert codex["acp_command"] == "npx"
    assert codex["acp_args"] == ["-y", "@agentclientprotocol/codex-acp"]
    assert codex["version"] == "0.42.0"
    assert codex["auth_ready"] is True
    assert "SUPER_SECRET_SHOULD_NOT_LEAK" not in str(res)

    # 若同时安装了原生 codex-acp，优先使用原生适配器
    _make_fake_cli(default_bin, "codex-acp", version="0.9.1")
    res_native = await detect_local_acp_agents(env=env, home=home)
    codex_native = next(a for a in res_native["agents"] if a["id"] == "codex")
    assert codex_native["status"] == "ready"
    assert codex_native["launch_mode"] == "native_adapter"
    assert codex_native["acp_command"] == "codex-acp"
    assert codex_native["acp_args"] == []


@pytest.mark.asyncio
async def test_detect_codex_needs_adapter_without_npx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    default_bin = tmp_path / "bin"
    _make_fake_cli(default_bin, "codex", version="0.41.0")
    monkeypatch.setattr("src.agent.discovery._collect_extra_bin_dirs", lambda _home, _env: [])

    res = await detect_local_acp_agents(env={"PATH": str(default_bin)}, home=home)
    codex = next(a for a in res["agents"] if a["id"] == "codex")
    assert codex["status"] == "needs_adapter"
    assert codex["launch_mode"] == "none"
    assert codex["install_command"] == "npm install -g @agentclientprotocol/codex-acp"


@pytest.mark.asyncio
async def test_detect_opencode_in_extra_dir_gemini_flag_and_dsh_desktop(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    default_bin = tmp_path / "bin"
    default_bin.mkdir()
    # OpenCode 放在默认 PATH 之外的 ~/.opencode/bin 中，应自动探测并回填绝对路径
    opencode_path = _make_fake_cli(home / ".opencode" / "bin", "opencode", version="1.17.13")
    # Gemini 旧版仅暴露 --experimental-acp
    _make_fake_cli(default_bin, "gemini", version="0.1.9", help_text="Options:\n  --experimental-acp  Run ACP")
    # dsh Desktop 桥接清单
    (home / ".dsh").mkdir()
    (home / ".dsh" / "maibot-desktop.json").write_text('{"port": 19234, "token": "secret"}', encoding="utf-8")

    res = await detect_local_acp_agents(env={"PATH": str(default_bin)}, home=home)
    by_id = {a["id"]: a for a in res["agents"]}

    assert by_id["opencode"]["status"] == "ready"
    assert by_id["opencode"]["launch_mode"] == "native_cli"
    assert by_id["opencode"]["acp_command"] == str(opencode_path)
    assert by_id["opencode"]["acp_args"] == ["acp"]
    assert by_id["opencode"]["version"] == "1.17.13"

    assert by_id["gemini"]["status"] == "ready"
    assert by_id["gemini"]["acp_command"] == "gemini"
    assert by_id["gemini"]["acp_args"] == ["--experimental-acp"]

    assert by_id["dsh_desktop"]["status"] == "ready"
    assert by_id["dsh_desktop"]["connection"] == "dsh_desktop"
    assert by_id["dsh_desktop"]["desktop_manifest"] == ""
    assert res["ready_count"] == 3


def test_agent_detect_endpoint_works_even_when_agent_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.webui.routers import agent as agent_router_mod

    async def _fake_detect(*, configured_desktop_manifest: str = "") -> Dict[str, Any]:
        return {
            "detected_at": 1234.0,
            "platform": sys.platform,
            "ready_count": 1,
            "installed_count": 1,
            "package_runners": ["npx"],
            "agents": [
                {
                    "id": "codex",
                    "name": "Codex",
                    "vendor": "OpenAI",
                    "description": "OpenAI Codex CLI",
                    "status": "ready",
                    "launch_mode": "native_adapter",
                    "connection": "custom",
                    "acp_command": "codex-acp",
                    "acp_args": [],
                    "desktop_manifest": "",
                    "cli_path": "/usr/local/bin/codex",
                    "adapter_path": "/usr/local/bin/codex-acp",
                    "version": "0.42.0",
                    "auth_ready": True,
                    "auth_hint": "已检测到本机配置 ~/.codex/auth.json",
                    "install_command": "npm install -g @agentclientprotocol/codex-acp",
                    "docs_url": "",
                    "notes": "",
                }
            ],
        }

    monkeypatch.setattr(agent_router_mod, "detect_local_acp_agents", _fake_detect)
    monkeypatch.setattr(agent_router_mod.agent_service, "agent", None)

    app = FastAPI()
    app.include_router(agent_router, prefix="/api/webui")
    client = TestClient(app)
    resp = client.get("/api/webui/agent/detect")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ready_count"] == 1
    assert body["agents"][0]["id"] == "codex"


@pytest.mark.asyncio
async def test_acp_connection_start_prepends_executable_dir_to_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra_dir = tmp_path / "nvm_bin"
    fake_exe = _make_fake_cli(extra_dir, "codex-acp", version="0.1.0")
    captured_env: List[Dict[str, str]] = []

    class _DummyProcess:
        pid = 12345
        returncode = None
        stdin = None
        stdout = None
        stderr = None

    async def _fake_create_subprocess_exec(*_args: Any, **kwargs: Any) -> Any:
        captured_env.append(dict(kwargs.get("env") or {}))
        return _DummyProcess()

    monkeypatch.setattr("src.agent.acp.asyncio.create_subprocess_exec", _fake_create_subprocess_exec)
    monkeypatch.setattr(ACPConnection, "_read_loop", lambda self: _noop_coro())

    async def _noop_update(_msg: Dict[str, Any]) -> None:
        return None

    async def _noop_coro() -> None:
        return None

    conn = ACPConnection(_noop_update)
    await conn.start(str(fake_exe), [], str(tmp_path), {"PATH": "/usr/bin"})
    assert captured_env
    path_parts = captured_env[0]["PATH"].split(os.pathsep)
    assert path_parts[0] == str(extra_dir)
    if conn._reader is not None:
        conn._reader.cancel()
    if conn._stderr is not None:
        conn._stderr.cancel()
