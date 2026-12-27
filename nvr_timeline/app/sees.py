"""What the cameras see right now, in the moment the recorder knows it: over its own protocol it tells by itself. One connection for
all cameras, and only while somebody wants to know (alerts.py)."""

from __future__ import annotations

import asyncio
import logging
import time
import xml.etree.ElementTree as ET
from typing import Callable

from baichuan import CMD_EVENTS, CMD_LINK, EVENT_CH, BcClient, BcError
from events import KINDS
from reolink import Credentials

_LOGGER = logging.getLogger("nvr_timeline.sees")
ALIVE_S = 30.0  # it is asked something so often, or it would forget us
AGAIN_S = (3, 10, 30, 60)


class Sees:
    """`told(channel, kinds)`: all a camera sees now, whenever something about that changes."""

    def __init__(self, credentials: Callable[[], Credentials], told: Callable[[int, set[str]], None]) -> None:
        self._credentials, self._told = credentials, told
        self._task: asyncio.Task | None = None
        self.connected = False
        self.since = 0.0  # when it was last asked to tell (monotonic)

    async def want(self, on: bool) -> None:
        if on and self._task is None:
            self._task = asyncio.create_task(self._run())
        elif not on and self._task:
            task, self._task = self._task, None
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        tries = 0
        while True:
            c = self._credentials()
            bc = BcClient(c.host, c.bc_port, c.username, c.password)
            bc.on_event = self._hear
            try:
                await bc.connect()
                await bc.login()
                self.since = time.monotonic()
                await bc.request(CMD_EVENTS, ch_id=EVENT_CH)
                self.connected, tries = True, 0
                while not bc.closed.is_set():
                    try:
                        await asyncio.wait_for(bc.closed.wait(), ALIVE_S)
                    except asyncio.TimeoutError:
                        await bc.request(CMD_LINK)
            except (BcError, OSError) as err:
                (_LOGGER.warning if tries == 3 else _LOGGER.debug)("The recorder doesn't tell what its cameras see: %s", err)
            finally:
                self.connected = False
                await bc.close()
            await asyncio.sleep(AGAIN_S[min(tries, len(AGAIN_S) - 1)])
            tries += 1

    def _hear(self, text: str) -> None:
        try:
            for channel, kinds in read(text):
                self._told(channel, kinds)
        except Exception as err:  # noqa: BLE001  (one odd message must not end the alerts)
            _LOGGER.warning("A message of the recorder's wasn't understood (%s)", type(err).__name__)


def read(text: str) -> list[tuple[int, set[str]]]:
    """[(channel, what it sees)] of one message."""
    try:
        events = list(ET.fromstring(text.encode()).iter("AlarmEvent"))
    except (ET.ParseError, LookupError, ValueError):
        return []
    out = []
    for e in events:
        words = f"{e.findtext('status') or ''},{e.findtext('AItype') or ''}".replace(" ", "").split(",")
        if (channel := e.findtext("channelId") or "").isdecimal():
            out.append((int(channel), {KINDS[w] for w in words if w in KINDS}))
    return out
