"""Exercise the real supervisor-to-runner shutdown handlers without a live service."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from src.plugin_runtime.host import supervisor as host
from src.plugin_runtime.runner.runner_main import PluginRunner


def test_shutdown_rpc_covers_serial_unloads(monkeypatch):
    async def run():
        monkeypatch.setattr(host, "is_shutdown_requested", lambda: True)
        unloaded = []
        runner = object.__new__(PluginRunner)
        runner._lifecycle_lock = asyncio.Lock()
        runner._loader = SimpleNamespace(list_plugins=lambda: ["a", "b"], get_plugin=lambda x: x)
        runner._plugin_tasks = SimpleNamespace(begin_stop=lambda ids: None)
        runner._dump_inflight_debug = AsyncMock()
        async def unload(meta, reason):
            await asyncio.sleep(0.85)
            unloaded.append(meta)
        runner._unload_plugin = unload
        process = SimpleNamespace(pid=123, returncode=None, terminate=MagicMock(), kill=MagicMock())
        async def wait():
            process.returncode = 0
            return 0
        process.wait = wait
        calls = []
        async def request(method, payload, timeout_ms):
            calls.append((method, payload, timeout_ms))
            if method == "plugin.shutdown":
                envelope = SimpleNamespace(make_response=lambda payload: payload)
                return await asyncio.wait_for(runner._handle_shutdown(envelope), timeout_ms / 1000)
        sv = object.__new__(host.PluginRunnerSupervisor)
        sv._usage_loaded_plugin_ids = set()
        sv._notify_status_changed = MagicMock()
        sv._runner_process = process
        sv._rpc_server = SimpleNamespace(is_connected=True, send_request=request)
        sv._logger = MagicMock()
        sv._stdout_drain_task = sv._stderr_drain_task = None
        sv._message_gateway_states = {}
        sv._clear_runner_state = MagicMock()
        await sv._shutdown_runner("host_stop")
        assert unloaded == ["a", "b"]
        assert runner._shutting_down is True
        assert [(c[0], c[2]) for c in calls] == [("plugin.prepare_shutdown", 1000), ("plugin.shutdown", 18000)]
        assert calls[1][1]["drain_timeout_ms"] == 18000
        process.terminate.assert_not_called()
        process.kill.assert_not_called()
    asyncio.run(run())
