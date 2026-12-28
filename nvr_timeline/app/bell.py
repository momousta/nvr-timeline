"""Somebody rings: the chosen phones are called at once, with Answer. Then the same message gets its pictures, quietly."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time

from door import RANG, TRIED
from home import Home
from settings import Settings
from shots import Shots

_LOGGER = logging.getLogger("nvr_timeline.bell")
AGAIN_S = 20.0  # both Ring integrations may tell of the same ring
FRESH_S = 300.0  # so long after it Answer still opens the microphone
TRY_S = 20.0  # a try is for a look, not for ringing people out of bed


def rang(entity: str, before: dict, after: dict, last: str = "lastDing") -> bool:
    """An event has the time it last came as its state; Ring-MQTT's sensor stays on for minutes, and says (`last`) when it was the
    last time."""
    if after["s"] in ("unavailable", "unknown") or before["s"] == "unavailable":
        return False
    if entity.startswith("event."):
        return after["s"] != before["s"]
    return after["s"] == "on" and (before["s"] != "on" or after["a"].get(last) != before["a"].get(last))


class Bell:
    def __init__(self, home: Home, settings: Settings, shots: Shots) -> None:
        self.home, self.settings, self.shots = home, settings, shots
        self.others: list = []
        self._rings: dict[str, tuple[str, float, bool]] = {}  # camera -> (the last ring's name, when, was it a try)
        self._heard: dict[str, float] = {}  # camera -> when somebody last rang there (a try isn't that)
        self._tried = -TRY_S
        self._tasks: set[asyncio.Task] = set()

    def on_state(self, entity: str, before: dict, after: dict) -> None:
        other = next((o for o in self.others if entity in o.bells), None)
        if other and rang(entity, before, after):
            self.ring(other)

    def ring(self, other, test: bool = False) -> None:
        now = time.monotonic()
        if test:
            if now - self._tried < TRY_S:
                return
            self._tried = now
        elif now - self._heard.get(other.id, now - AGAIN_S) < AGAIN_S:
            return
        else:
            self._heard[other.id] = now
        name = secrets.token_hex(4)
        self._rings[other.id] = (name, now, test)
        _LOGGER.info("%s: somebody rings%s", other.name, " (a try)" if test else "")
        task = asyncio.create_task(self._call(other, name, test))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def told(self, camera: str, name: str) -> dict:
        """What a link of a message is still good for. Only a ring of just now opens the microphone: a try never does, or anybody
        here could have a link made that opens it on somebody else's phone."""
        ring, at, test = self._rings.get(camera, ("", 0.0, False))
        fresh = bool(ring) and secrets.compare_digest(ring, name) and time.monotonic() - at < FRESH_S
        return {"fresh": fresh, "test": fresh and test}

    async def _call(self, other, name: str, test: bool) -> None:
        page = f"/app/{self.home.slug}"
        look = f"{page}/look/{other.id}"
        data = {
            "tag": f"nvr-timeline-ring-{other.id}", "channel": "Doorbell", "importance": "high", "priority": "high", "ttl": 0,
            "notification_icon": "mdi:doorbell-video", "clickAction": look, "url": look,
            "actions": [{"action": "URI", "title": "Answer", "uri": f"{page}/answer/{other.id}/{name}"}, {"action": "URI", "title": "Look", "uri": look}],
            "push": {"interruption-level": "time-sensitive"},
        }  # fmt: skip
        text = TRIED if test else RANG

        async def send(who: str = "", **more) -> None:
            await self.home.push(self.settings["phones"], {"title": f"{other.name} \u2013 {who}" if who else other.name, "message": text, "data": {**data, **more}})

        await send()
        if self.settings["phones"] and (url := other.stream(self.home)):
            await self.shots.follow(other.name, url, 0, send, None if test else (other.id, time.time(), None))

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
