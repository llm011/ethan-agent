import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ethan.interface.channels.lark import bus_lifecycle, events


def test_stop_is_app_scoped_and_never_forced(monkeypatch):
    monkeypatch.delenv("ETHAN_NO_WATCHDOG", raising=False)
    proc = SimpleNamespace(returncode=2, communicate=AsyncMock(return_value=(b"", b"")))
    spawn = AsyncMock(return_value=proc)
    with patch.object(bus_lifecycle.shutil, "which", return_value="cli"), patch.object(
        bus_lifecycle.asyncio, "create_subprocess_exec", spawn
    ):
        asyncio.run(bus_lifecycle.stop_idle_bus("app-1"))
    args = spawn.call_args.args
    assert "--force" not in args and "--all" not in args
    assert args[args.index("--app-id") + 1] == "app-1"


def test_development_does_not_touch_real_bus(monkeypatch):
    monkeypatch.setenv("ETHAN_NO_WATCHDOG", "1")
    with patch.object(bus_lifecycle.asyncio, "create_subprocess_exec", AsyncMock()) as spawn:
        asyncio.run(bus_lifecycle.stop_idle_bus("app-1"))
    spawn.assert_not_called()


def test_shutdown_resets_bus_after_consumers_exit():
    async def run():
        order = []
        async def worker():
            try:
                await asyncio.Event().wait()
            finally:
                order.append("consumer_closed")
        async def stop(app):
            assert app == "app-1"
            order.append("bus_stopped")
        previous = events._listeners
        previous_app = events._listener_app_id
        try:
            task = asyncio.create_task(worker())
            await asyncio.sleep(0)
            events._listeners = [task]
            events._listener_app_id = "app-1"
            with patch.object(bus_lifecycle, "stop_idle_bus", stop):
                events.stop_lark_listener()
                await events._wait_lark_listener_stopped()
            assert order == ["consumer_closed", "bus_stopped"]
            assert events._listeners == []
        finally:
            events._listeners = previous
            events._listener_app_id = previous_app
    asyncio.run(run())


def test_reset_precedes_consumers_and_shutdown_waits():
    async def run():
        order = []
        ready = asyncio.Event()
        async def stop(app):
            order.append("reset")
        async def consume(key):
            order.append(key)
            if len(order) == 4:
                ready.set()
            try:
                await asyncio.Event().wait()
            finally:
                order.append("closed")
        with patch.object(bus_lifecycle, "stop_idle_bus", stop), patch.object(events, "_event_loop", consume):
            task = asyncio.create_task(events._start_listener_group("app-1"))
            await asyncio.wait_for(ready.wait(), 1)
            assert order[0] == "reset"
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert order.count("closed") == 3
    asyncio.run(run())
