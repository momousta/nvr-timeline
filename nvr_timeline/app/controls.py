"""What a camera does besides sending a picture: its light, its siren, and what it sees right now.

The recorder is asked only while a page is open, for everything in one request.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Callable

from baichuan import BcClient, BcError
from discover import DETECTS, Camera
from reolink import Credentials, NvrClient, NvrError

_LOGGER = logging.getLogger("nvr_timeline.controls")
FRESH_S = 2.5
SETTLE_S = 4.0  # the recorder still tells the old state of a light for a moment after it was switched
SOUND_S = 5  # a siren plays its sound for about this long each time
MAX_SIREN_S = 60
CMD_SIREN = 263
SIREN_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<audioPlayInfo version="1.1">
<channelId>{channel}</channelId>
<playMode>{mode}</playMode>
<playDuration>10</playDuration>
<playTimes>{times}</playTimes>
<onOff>{on}</onOff>
</audioPlayInfo>
</body>"""
CHANNEL_EXT = """<?xml version="1.0" encoding="UTF-8" ?>
<Extension version="1.1">
<channelId>{channel}</channelId>
</Extension>
"""
A_FEW_TIMES, BY_HAND = 0, 2


class Controls:
    def __init__(self, nvr: NvrClient, credentials: Callable[[], Credentials]) -> None:
        self.nvr = nvr
        self._credentials = credentials
        self.cameras: list[Camera] = []
        self.elsewhere: Callable[[Camera], bool] = lambda camera: False  # does Home Assistant have this one's states already?
        self._state: dict[str, str] = {}
        self._asked = 0.0
        self._lights: dict[str, float] = {}  # just switched -> until when our own word counts
        self._sirens: dict[str, float] = {}  # sounding -> until (the recorder doesn't tell)
        self._lock = asyncio.Lock()

    async def state(self) -> dict[str, str]:
        """{"nvr.light.ch0": "on", "nvr.siren.ch0": "off", "nvr.person.ch0": "off", ...}"""
        async with self._lock:
            if time.monotonic() - self._asked >= FRESH_S:
                try:
                    await self._ask()
                except Exception as err:  # noqa: BLE001  (also an answer nobody has seen yet, from another model)
                    _LOGGER.debug("No states: %s: %s", type(err).__name__, err)
                self._asked = time.monotonic()
        now = time.monotonic()
        return {**self._state, **{f"nvr.siren.{c.id}": "on" if self._sirens.get(c.id, 0) > now else "off" for c in self.cameras if c.siren}}

    async def _ask(self) -> None:
        commands, readers = [], []
        for c in self.cameras:
            if not c.online or self.elsewhere(c):
                continue
            what = [("GetMdState", self._motion), ("GetAiState", self._ai)] + ([("GetWhiteLed", self._light)] if c.light else [])
            for cmd, reader in what:
                commands.append((cmd, {"channel": c.channel}, 0))
                readers.append((reader, c))
        if not commands:
            return
        for (reader, camera), value in zip(readers, await self.nvr.many(commands)):
            if isinstance(value, dict):
                reader(camera, value)

    def _motion(self, c: Camera, value: dict) -> None:
        self._state[f"nvr.motion.{c.id}"] = "on" if value.get("state") == 1 else "off"

    def _ai(self, c: Camera, value: dict) -> None:
        for theirs, ours in DETECTS.items():
            if ours in c.detects:
                self._state[f"nvr.{ours}.{c.id}"] = "on" if (value.get(theirs) or {}).get("alarm_state") == 1 else "off"

    def _light(self, c: Camera, value: dict) -> None:
        if self._lights.get(c.id, 0) < time.monotonic():
            self._state[f"nvr.light.{c.id}"] = "on" if (value.get("WhiteLed") or {}).get("state") == 1 else "off"

    async def light(self, cameras: list[Camera], on: bool) -> None:
        cameras = [c for c in cameras if c.light and c.online]
        if not cameras:
            raise NvrError("this camera has no light, or it is away")
        replies = await self.nvr.many([("SetWhiteLed", {"WhiteLed": {"channel": c.channel, "state": int(on)}}, 0) for c in cameras])
        failed = None
        for c, reply in zip(cameras, replies):
            if isinstance(reply, NvrError):
                failed = reply
                continue
            self._state[f"nvr.light.{c.id}"] = "on" if on else "off"
            self._lights[c.id] = time.monotonic() + SETTLE_S
        if failed is not None:
            raise failed

    async def siren(self, cameras: list[Camera], seconds: float) -> None:
        """Sound it for about `seconds`; 0 stops it. It ends by itself, also when this add-on is gone by then."""
        cameras = [c for c in cameras if c.siren and c.online]
        if not cameras:
            raise NvrError("this camera has no siren, or it is away")
        login = self._credentials()
        client = BcClient(login.host, login.bc_port, login.username, login.password, timeout=5)
        try:
            await client.connect()
            await client.login()
            for c in cameras:
                if seconds > 0:
                    times = math.ceil(min(seconds, MAX_SIREN_S) / SOUND_S)
                    await self._play(client, c, A_FEW_TIMES, times, 1)
                    self._sirens[c.id] = time.monotonic() + times * SOUND_S
                    _LOGGER.info("%s: siren on for about %d s", c.name, times * SOUND_S)
                else:
                    if self._sirens.get(c.id, 0) > time.monotonic():  # one that counts its times stops only after one by hand
                        await self._play(client, c, BY_HAND, 1, 1)
                    await self._play(client, c, BY_HAND, 1, 0)
                    self._sirens.pop(c.id, None)
                    _LOGGER.info("%s: siren off", c.name)
        except BcError as err:
            raise NvrError(str(err)) from None
        finally:
            await client.close()

    @staticmethod
    async def _play(client: BcClient, c: Camera, mode: int, times: int, on: int) -> None:
        await client.request(CMD_SIREN, SIREN_XML.format(channel=c.channel, mode=mode, times=times, on=on), ch_id=c.channel + 1, ext=CHANNEL_EXT.format(channel=c.channel))
