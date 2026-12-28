"""A camera sees somebody: the chosen phones are told at once. Then the same message gets a picture, and a moving one, quietly.

What is told is chosen on the page for each camera, and a camera can be snoozed, there or on the message. The recorder's cameras are
heard through sees.py, those without a recorder through keeper.py.

A phone takes 500 messages a day from Home Assistant, counted from midnight UTC. After that nothing comes any more (on an iPhone:
nothing but what is critical): no ring, and no alarm of Home Assistant's own. So the alerts only use a part of them (PICTURED, MOST).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Callable

from discover import Camera
from door import LAST
from events import TYPES
from home import Home, HomeError
from reolink import Credentials
from sees import Sees
from settings import Settings
from sheets import DAY
from shots import Shots

_LOGGER = logging.getLogger("nvr_timeline.alerts")
NAMES = {"person": "Person", "car": "Car", "animal": "Animal", "motion": "Motion"}  # the more telling first
SOMEBODY = ("person", "motion")  # who that is can be asked (names.py): a Ring camera doesn't always tell a person from other motion
SAME_S = 40.0  # what a camera sees again within this time is the same visit
PICTURED, MOST = 240, 320  # so many of a day's messages: up to the first an alert has its pictures (three messages, or four), after the second there is none
SNOOZE_S = 7200
FIRST_S = 3.0  # what the recorder tells this soon after it was asked is what is there already
SNOOZE = "NVR_TIMELINE_SNOOZE"


class Alerts:
    """`stream(camera)`: where the recorder's Low video of it is read."""

    def __init__(self, home: Home, settings: Settings, credentials: Callable[[], Credentials], shots: Shots, stream: Callable[[str], str]) -> None:
        self.home, self.settings, self.shots, self.stream = home, settings, shots, stream
        self.sees = Sees(credentials, self.seen)
        self.cameras: dict[str, Camera] = {}  # the recorder's
        self._now: dict[str, set[str]] = {}  # what each of them sees
        self._changed: dict[tuple[str, str], float] = {}  # (camera, type) -> when that last came or went, if it would be told
        self._day, self._sent = settings["sent"]  # how many messages each phone got today
        self._tasks: set[asyncio.Task] = set()
        home.on_action.append(self._action)

    # ── what is chosen ──
    async def use(self, cameras: list[Camera]) -> None:
        """These are the recorder's cameras now."""
        self.cameras = {c.id: c for c in cameras if not c.hidden}
        await self.listen()

    async def choose(self, alerts: dict[str, list[str]]) -> None:
        await self.settings.put(alerts=alerts)
        await self.listen()

    async def listen(self) -> None:
        """To the recorder only while somebody is to be told about one of its cameras. And to the buttons of our messages."""
        await self.sees.want(bool(self.settings["phones"]) and any(cam in self.cameras for cam in self.settings["alerts"]))
        try:
            await self.home.hear([f"{SNOOZE}:{cam}" for cam in self.settings["alerts"]])
        except HomeError:
            pass  # it went away: once it is back it is asked anew

    def snoozed(self, cam: str) -> float:
        """Until when (epoch s); 0: it isn't."""
        until = self.settings["snoozed"].get(cam, 0)
        return until if until > time.time() else 0

    def public(self) -> dict:
        now = time.time()
        return {"ai": self.settings["ai"], "ai_problem": self.shots.names.problem if self.shots.names else "", "alerts": self.settings["alerts"], "snoozed": {cam: round(until * 1000) for cam, until in self.settings["snoozed"].items() if until > now}}

    async def snooze(self, cams: list[str], until: float) -> None:
        now = time.time()
        left = {cam: u for cam, u in self.settings["snoozed"].items() if u > now and cam not in cams}
        await self.settings.put(snoozed={**left, **({cam: until for cam in cams} if until > now else {})})

    def _action(self, action: str) -> None:
        """A button of a message was pressed on a phone."""
        what, _, cam = action.partition(":")
        if what == SNOOZE and cam in self.settings["alerts"]:
            _LOGGER.info("%s: snoozed on a phone", cam)
            self._go(self.snooze([cam], time.time() + SNOOZE_S))

    # ── what is seen ──
    def seen(self, channel: int, kinds: set[str]) -> None:
        """All that one of the recorder's cameras sees now."""
        cam = next((c.id for c in self.cameras.values() if c.channel == channel), "")
        now, before = {TYPES[k] for k in kinds}, self._now.get(cam)
        self._now[cam] = now
        if cam in self.cameras and (before is not None or time.monotonic() - self.sees.since > FIRST_S):
            self._maybe(cam, self.cameras[cam].name, now, before or set(), self.stream(cam))

    def happened(self, other, kind: str) -> None:
        """Something moved at a camera without a recorder."""
        self._maybe(other.id, other.name, {"motion"}, set(), other.stream(self.home), NAMES[TYPES[kind]])

    def _maybe(self, cam: str, name: str, now: set[str], before: set[str], url: str, what: str = "") -> None:
        """`url`: its live video. `what`: what it is called, when that is known better."""
        chosen, at, new = self.settings["alerts"].get(cam, ()), time.monotonic(), []
        for t in NAMES:
            if t in chosen and t in now ^ before:
                last, self._changed[cam, t] = self._changed.get((cam, t)), at
                if t in now and (last is None or at - last >= SAME_S):
                    new.append(t)
        if new and not self.snoozed(cam) and self._left():
            what = what or NAMES[new[0]]
            _LOGGER.info("%s: %s", name, what.lower())
            self._go(self._tell(cam, name, what, url, new[0] in SOMEBODY))

    def _left(self) -> int:
        """How many messages there are still for alerts today."""
        if (day := int(time.time() // DAY)) != self._day:
            self._day, self._sent = day, 0
        return max(0, MOST - self._sent)

    # ── the message ──
    async def _tell(self, cam: str, name: str, what: str, url: str, somebody: bool) -> None:
        at = time.time()
        page = f"/app/{self.home.slug}"
        there = f"{page}/at/{cam}/{round(at * 1000)}"
        camera = self.cameras.get(cam)
        siren = [{"action": "URI", "title": "Siren", "uri": f"{page}/siren/{cam}"}] if camera and camera.siren else []
        data = {
            "tag": f"nvr-timeline-{cam}-{round(at)}", "group": "nvr-timeline", "channel": "Cameras", "importance": "high", "priority": "high", "ttl": 0,
            "notification_icon": "mdi:cctv", "clickAction": there, "url": there,
            "actions": [{"action": f"{SNOOZE}:{cam}", "title": "Snooze 2 h"}, {"action": "URI", "title": "Snooze\u2026", "uri": f"{page}/alerts/{cam}"}, *siren],
        }  # fmt: skip

        async def send(who: str = "", **more) -> None:
            self._sent += 1
            await self.home.push(self.settings["phones"], {"title": f"{name} \u2013 {who or what}", "message": "" if self._sent < MOST else LAST, "data": {**data, **more}})

        pictured = self._sent < PICTURED
        await send()
        if url and pictured and self.settings["phones"]:
            await self.shots.follow(name, url, camera.rotate if camera else 0, send, (cam, at, camera) if somebody else None)
        with contextlib.suppress(OSError):  # (no room on the disk: it was told all the same)
            await self.settings.put(sent=[self._day, self._sent])  # a restart doesn't begin anew

    # ──
    def _go(self, work) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (err := task.exception()):
            _LOGGER.error("A message didn't go out", exc_info=err)

    async def close(self) -> None:
        await self.sees.want(False)
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

