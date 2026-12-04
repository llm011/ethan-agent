"""Reset only an idle bus for this app; never force-stop shared consumers."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil

logger = logging.getLogger(__name__)


async def stop_idle_bus(app_id: str) -> None:
    if not app_id or os.environ.get("ETHAN_NO_WATCHDOG") == "1":
        return
    cli = shutil.which("lark-cli")
    if not cli:
        return
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            cli, "event", "stop", "--app-id", app_id, "--json",
            stdin=asyncio.subprocess.DEVNULL,
            # Output is not consumed: DEVNULL prevents inherited pipe FDs from
            # keeping communicate() alive after the direct child has exited.
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.communicate(), timeout=12)
        if proc.returncode:
            logger.warning("[Lark] idle bus reset refused/failed; preserving shared bus (app=%s)", app_id)
        else:
            logger.info("[Lark] idle event bus reset (app=%s)", app_id)
    except asyncio.CancelledError:
        raise
    except (OSError, asyncio.TimeoutError):
        logger.warning("[Lark] idle bus reset unavailable (app=%s)", app_id)
    finally:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()  # Only our stop command, never the bus or other consumers.
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                logger.warning("[Lark] stop command did not exit after kill (app=%s)", app_id)
