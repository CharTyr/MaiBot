"""Exercise the real listener over HTTP without credentials, Muse, or QQ."""

import json
import os
import signal
import socket
from types import SimpleNamespace

import httpx
import pytest

from src.agent import messaging
from src.agent.config import AgentConfig
from src.agent.service import AgentService
from src.chat.heart_flow import heartflow_manager as heartflow_module


GOOD = "test-mcp-listener-token-not-a-real-credential"
ROTATED = "test-mcp-listener-replacement-not-a-real-credential"


async def rpc(client, method, *, token=GOOD, params=None, headers=None):
    request_headers = {"Accept": "application/json, text/event-stream", **(headers or {})}
    if token is not None:
        request_headers["Authorization"] = f"Bearer {token}"
    return await client.post("/mcp", headers=request_headers, json={
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {},
    })


@pytest.fixture
def setup(tmp_path, monkeypatch):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg = AgentConfig(enabled=True, connection="custom", acp_command=str(tmp_path / "nonexistent-acp"),
                      mcp_listener_port=port, mcp_token_file="bearer", acp_timeout=2)
    monkeypatch.setattr(AgentService, "config", property(lambda self: cfg))
    token_file = tmp_path / "bearer"
    token_file.write_text(GOOD + "\n")
    token_file.chmod(0o600)
    return AgentService(tmp_path), cfg, token_file


@pytest.mark.asyncio
async def test_listener_starts_before_acp_and_survives_acp_start_failure(setup, monkeypatch):
    service, cfg, _ = setup
    receipts = []
    fake_chat = "isolated-test-chat"

    async def chat_for(target):
        assert target == fake_chat

        def enqueue(**kw):
            receipts.append(kw)
            return {"task_id": "isolated-planner", "queued": True}

        return SimpleNamespace(enqueue_internal_task=enqueue)

    monkeypatch.setattr(messaging, "chat_manager", SimpleNamespace(
        sessions={fake_chat: object()}, get_session_name=lambda target: target,
    ))
    monkeypatch.setattr(heartflow_module.heartflow_manager, "get_or_create_heartflow_chat", chat_for)
    handler = signal.getsignal(signal.SIGTERM)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg.mcp_listener_port}", trust_env=False) as client:
        try:
            await service.reload()
            assert service.status()["mcp_listener_ready"]
            assert service.require_agent().connection is None
            assert signal.getsignal(signal.SIGTERM) is handler
            for token in (None, ROTATED):
                assert (await rpc(client, "tools/list", token=token)).status_code == 401
            assert (await rpc(client, "tools/list", headers={"Host": "wrong.invalid"})).status_code == 421
            assert (await client.get("/health")).status_code == 404
            init = await rpc(client, "initialize", params={
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            })
            assert init.json()["result"]["serverInfo"]["name"] == "maibot-agent"
            tools = (await rpc(client, "tools/list")).json()["result"]["tools"]
            assert {t["name"] for t in tools} == {"agent_status", "agent_talk", "agent_chats", "agent_recent", "agent_cancel", "agent_reset_session"}
            with pytest.raises(OSError):
                await service.require_agent().connect()
            assert service.require_agent().connection is None
            call_status = await rpc(client, "tools/call", params={"name": "agent_status", "arguments": {}})
            status = json.loads(call_status.json()["result"]["content"][0]["text"])
            assert status["mcp_listener_ready"] and status["external_session_id"] is None

            args = {"name": "agent_talk", "arguments": {"target": fake_chat, "text": "isolated result"}}
            assert (await rpc(client, "tools/call", params=args, token=ROTATED)).status_code == 401
            assert not receipts
            call = await rpc(client, "tools/call", params=args)
            relay = json.loads(call.json()["result"]["content"][0]["text"])
            assert relay["task_id"] == "isolated-planner"
            assert len(receipts) == 1 and "isolated result" in receipts[0]["text"]
        finally:
            await service.stop()
        assert not service.status()["mcp_listener_ready"]
        with pytest.raises(httpx.ConnectError):
            await rpc(client, "tools/list")


@pytest.mark.asyncio
async def test_fixed_token_reused_after_restart_and_rotation_revokes_old_token(setup):
    service, cfg, token_file = setup
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg.mcp_listener_port}", trust_env=False) as client:
        try:
            await service.reload()
            assert (await rpc(client, "tools/list")).status_code == 200
            await service.stop()
            service = AgentService(token_file.parent)
            await service.reload()
            assert (await rpc(client, "tools/list")).status_code == 200
            await service.stop()
            token_file.write_text(ROTATED + "\n")
            await service.reload()
            assert (await rpc(client, "tools/list")).status_code == 401
            assert (await rpc(client, "tools/list", token=ROTATED)).status_code == 200
        finally:
            await service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["missing", "weak", "permissions", "collision", "occupied", "disabled"])
async def test_misconfiguration_fails_closed_without_breaking_acp_queue(setup, problem):
    service, cfg, token_file = setup
    with socket.socket() as sock:
        if problem == "missing":
            token_file.unlink()
        elif problem == "weak":
            token_file.write_text("example\n")
        elif problem == "permissions":
            if os.name != "posix":
                pytest.skip("POSIX file mode checks")
            token_file.chmod(0o644)
        elif problem == "collision":
            cfg.mcp_port = cfg.mcp_listener_port
        elif problem == "occupied":
            sock.bind(("127.0.0.1", cfg.mcp_listener_port))
            sock.listen(1)
        else:
            cfg.mcp_listener_port = 0
        try:
            await service.reload()
            status = service.status()
            assert not status["mcp_listener_ready"]
            assert bool(status["mcp_listener_error"]) == (problem != "disabled")
            assert service.require_agent().connection is None and not service.paused
        finally:
            await service.stop()
