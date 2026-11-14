"""Shutdown regressions without importing the live worker or starting services."""
import ast
import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.host.process import ManagedProcess


def test_plugin_budget_is_reserved_after_exhausted_presteps():
    tree = ast.parse(Path('src/runtime.py').read_text())
    constants = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, (int, float)):
                constants[node.targets[0].id] = node.value.value
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'graceful_shutdown')
    # Execute the real deadline assignments and plugin-stage increment without importing runtime (which starts a worker).
    setup = [n for n in fn.body if isinstance(n, (ast.Global, ast.Assign))][:3]
    body = next(n for n in fn.body if isinstance(n, ast.Try)).body
    increment = next(n for n in body if isinstance(n, ast.AugAssign) and isinstance(n.value, ast.Name) and n.value.id == 'PLUGIN_SHUTDOWN_TIMEOUT')
    module = ast.fix_missing_locations(ast.Module(body=setup, type_ignores=[]))
    clock = SimpleNamespace(monotonic=lambda: 100.0)
    from src.common.runtime_context import WORKER_SHUTDOWN_TIMEOUT
    ns = dict(constants, time=clock, SHUTDOWN_TIMEOUT=WORKER_SHUTDOWN_TIMEOUT)
    exec(compile(module, '<deadline>', 'exec'), ns)
    pre_deadline = ns['_shutdown_deadline']
    clock.monotonic = lambda: pre_deadline
    exec(compile(ast.fix_missing_locations(ast.Module(body=[increment], type_ignores=[])), '<advance>', 'exec'), ns)
    assert ns['_shutdown_deadline'] - clock.monotonic() == constants['PLUGIN_SHUTDOWN_TIMEOUT'] == 25.0
    assert ns['shutdown_deadline'] - ns['_shutdown_deadline'] == 40.0
    assert ns['SHUTDOWN_TIMEOUT'] + 15.0 == 90.0


def test_posix_group_snapshot_filters_pid_and_never_requests_args(monkeypatch):
    process = object.__new__(ManagedProcess)
    process._process = SimpleNamespace(pid=42)
    process._job = None
    ps = MagicMock(return_value=SimpleNamespace(stdout=' 42 42 worker\n 71 42 chromium\n 88 88 other\n'))
    monkeypatch.setattr(subprocess, 'run', ps)
    assert process._process_tree_details() == 'PID=42 程序=worker; PID=71 程序=chromium'
    assert ps.call_args.args[0] == ['ps', '-eo', 'pid=,pgid=,comm=']
    monkeypatch.setattr(subprocess, 'run', MagicMock(side_effect=OSError('no ps')))
    assert '采集失败: OSError' in process._process_tree_details()


def test_windows_snapshot():
    process = object.__new__(ManagedProcess)
    process._job = SimpleNamespace(live_processes=lambda: {17: 'browser.exe'})
    assert process._process_tree_details() == 'PID=17 程序=browser.exe'


def test_forced_timeout_records_snapshot_before_kill():
    async def check():
        process = object.__new__(ManagedProcess)
        process._process = SimpleNamespace(pid=42, poll=lambda: None, stdin=None)
        process._stop_lock = asyncio.Lock()
        process.forced = False
        process.stop_error = None
        process._wait_task = asyncio.create_task(asyncio.sleep(60))
        events = []
        process._process_tree_details = lambda: events.append('snapshot') or 'PID=71 命令=browser'
        def terminate():
            events.append('kill')
        process._terminate_tree = terminate
        # Avoid any actual process control; resolve the wait task after kill.
        async def fake_to_thread(fn, *args):
            if fn.__name__ == 'request_process_stop':
                return None
            result = fn(*args)
            if fn == terminate:
                process._wait_task.cancel()
                process._wait_task = asyncio.create_task(asyncio.sleep(0, result=9))
            return result
        from unittest.mock import patch
        with patch('src.host.process.asyncio.to_thread', fake_to_thread):
            assert await process.stop(timeout=0.001) == 9
        assert events == ['snapshot', 'kill']
        assert 'PID=71 命令=browser' in process.stop_error
    asyncio.run(check())
