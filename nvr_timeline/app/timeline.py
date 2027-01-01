"""The time track: which pictures there are, live ones and those from the recordings, and what the page is told of them."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import zlib
from pathlib import Path
from typing import Callable

from discover import Camera
from past import KeyReader, Past
from sheets import DAY, LEVELS, Store, geometry
from taps import Tap

_LOGGER = logging.getLogger("nvr_timeline.timeline")
TICK_S = 2.0
LEAST_FREE = 2_000_000_000  # bytes that stay free on Home Assistant's disk


class Timeline:
    """`url(camera id)`: where a camera's Low stream is read. `clips`: something may ask for the last seconds of it (recent.py)."""

    def __init__(self, root: Path, keep_days: int, past_days: int, reader: KeyReader, url: Callable[[str], str], clips: bool = False) -> None:
        self.on = keep_days > 0
        self.root, self._url, self._clips = root, url, clips
        self.store = Store(root, keep_days)
        self.past = Past(self.store, reader, min(past_days, keep_days))
        self.taps: dict[str, Tap] = {}
        self._revs: dict[int, str] = {}
        self._cameras: dict[str, Camera] = {}
        self._more: dict[str, tuple[int, int]] = {}  # cameras whose pictures come from elsewhere (keeper.py)
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        if not self.on:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self.store.load)
        self._tell(self.store.coverage.days())
        self._tasks = [asyncio.create_task(self._run()), asyncio.create_task(self.past.run())]

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for tap in self.taps.values():
            tap.stop()
        await self.past.reader.close()
        if self.on:
            await asyncio.to_thread(self.store.tick, None, True)

    async def use(self, cameras: list[Camera]) -> None:
        """These are the cameras now. Only the recorder's are read live, and those that this app records: another one may sleep, and would
        wake up for it."""
        if not self.on:
            return
        self._cameras = {c.id: c for c in cameras}
        self.also(self._more)
        self.past.cams = [c for c in cameras if c.channel is not None]
        cameras = [c for c in cameras if c.records is not None]
        for cid, tap in list(self.taps.items()):
            new = self._cameras.get(cid)
            if new is None or (new.cell, new.rotate, new.low_url, new.own, new.tap, new.record) != (tap.cam.cell, tap.cam.rotate, tap.cam.low_url, tap.cam.own, tap.cam.tap, tap.cam.record):
                tap.stop()
                del self.taps[cid]
        for c in cameras:
            if c.id not in self.taps:
                self.taps[c.id] = Tap(c, self._url(c.tap), self.store, self._clips)
                self.taps[c.id].start()
                await asyncio.sleep(0.5)  # one new connection to the recorder at a time

    def also(self, cells: dict[str, tuple[int, int]]) -> None:
        self._more = cells
        self.store.set_cameras({**{c.id: c.cell for c in self._cameras.values()}, **cells})

    async def _run(self) -> None:
        next_look = 0.0
        while True:
            try:
                self._tell(await asyncio.to_thread(self.store.tick))
                if time.monotonic() >= next_look:
                    next_look = time.monotonic() + 1800
                    gone = await asyncio.to_thread(self.store.expire)
                    was = self.store.full
                    made = await asyncio.to_thread(self.store.make_room, LEAST_FREE)
                    self._tell(self.store.coverage.days())
                    if made or self.store.full != was:
                        _LOGGER.warning("The disk is nearly full: %s", "no new pictures are kept" if self.store.full else f"{made} days of the 10-second pictures were deleted early")
                    elif gone:
                        _LOGGER.info("Deleted %d folders of old pictures", gone)
            except OSError as err:
                _LOGGER.error("The disk: %s", err)
            await asyncio.sleep(TICK_S)

    # ── for the page ──
    def day(self, day: int) -> dict:
        """Which pictures there are of a UTC day. Of a camera without a recorder only while it is on the page."""
        return {cam: levels for cam, levels in self.store.coverage.day(day).items() if self.shows(cam)}

    def shows(self, cam: str) -> bool:
        return "." not in cam or cam in self._more

    def _tell(self, days: set[int]) -> None:
        for day in days:
            left = self.store.coverage.day(day)
            if left:
                self._revs[day] = f"{zlib.crc32(json.dumps(left).encode()):08x}"
            else:
                self._revs.pop(day, None)

    def levels(self) -> dict:
        return {k: {"step": lv.step, "cells": lv.cells} for k, lv in LEVELS.items()} if self.on else {}

    def cells(self, cell: tuple[int, int]) -> dict:
        return {k: list(geometry(cell, lv)) for k, lv in LEVELS.items()}

    def live(self, now: float) -> dict:
        """Today's pictures, which other days have changed, since when the past is still being filled in (0: it is complete), and
        while that is the first time, how far back it is."""
        today = int(now // DAY)
        return {"day": today, "coverage": self.day(today), "i": {str(d): r for d, r in sorted(self._revs.items())},
                "filling": round(now - self.past.days * DAY) if self.past.working else 0,
                "first": max(1, round(self.past.back_to)) if self.past.working and self.past.first else 0}  # fmt: skip

    def health(self) -> dict:
        now = time.time()
        return {
            "on": self.on, "live": sum(now - t.last < 10 for t in self.taps.values()), "of": len(self.taps), "past": self.past.state, "from_recordings": self.past.filled,
            "disk_full": self.store.full, "last_picture_s": {c: round(now - t.last_picture) if t.last_picture else None for c, t in self.taps.items()},
        }  # fmt: skip
