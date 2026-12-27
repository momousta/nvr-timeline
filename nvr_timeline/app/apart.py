"""Work that blocks (a camera's stream that doesn't come), in a thread of its own."""

from __future__ import annotations

import asyncio
import threading
from typing import Callable


async def apart(fn: Callable):
    """-> what `fn` returns. The app's end doesn't wait for it."""
    loop, done = asyncio.get_running_loop(), asyncio.get_running_loop().create_future()

    def tell(result, err) -> None:
        if not done.done():
            done.set_exception(err) if err else done.set_result(result)

    def run() -> None:
        result = error = None
        try:
            result = fn()
        except Exception as err:  # noqa: BLE001  (it is for whoever waits)
            error = err
        try:
            loop.call_soon_threadsafe(tell, result, error)
        except RuntimeError:
            pass  # the app has ended meanwhile

    threading.Thread(target=run, daemon=True).start()
    return await done
