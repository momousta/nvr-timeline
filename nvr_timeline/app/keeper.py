"""What a camera without a recorder has seen is kept here: a Ring camera's pictures and videos, as they come through Ring-MQTT.

- A picture whenever Ring-MQTT has a new one: every 30 seconds from a wired camera.
- A video when somebody rings, when something moves (a switch on the page turns that off), and while somebody watches the camera here.
  (Somebody who rings is heard while a doorbell sends its video: tried with a real one.)

On disk: v/<UTC day>/<camera>_<kind>_<start>.mp4, and the pictures and events where the recorder's cameras have theirs.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import av
from PIL import Image, ImageOps

import clip
from apart import apart
from bell import rang
from discover import Camera, cell_for
from events import NAME, Events
from home import Home, HomeError
from settings import Settings
from sheets import DAY
from taps import upright
from timeline import Timeline

_LOGGER = logging.getLogger("nvr_timeline.keeper")
RANK = ("live", "motion", "person", "visitor")  # what a video is of: the last one names it
RING_S, MOTION_S = 30.0, 20.0  # how long they are, from the first picture
FLAG_S = 1.0  # Ring-MQTT says whether it was a person right behind the movement
WATCH_S = 12.0  # an open page says so every 5 s
LEFT_S = 1.0
FORGOTTEN_S, AWAY_S = 3600.0, 60.0  # a camera that is open for longer than this has been forgotten
LONGEST_S = 600.0  # one video
SAME_S = 20.0  # both Ring integrations may tell of the same thing
PICTURE_LATE_S = 30.0  # so long after something happened its picture may come


@dataclass
class Take:
    """A video that is being made."""

    kind: str
    at: float  # when it happened
    until: float  # (by the monotonic clock)
    asked: float = field(default_factory=time.monotonic)
    begun: float = 0.0  # its first picture

    def goes_on(self) -> bool:
        now = time.monotonic()
        if not self.begun:
            self.begun = now
            if self.kind != "live":
                self.until += now - self.asked  # the camera took so long to wake up: that is not part of it
        return now < min(self.until, self.begun + LONGEST_S)

    def also(self, kind: str, at: float, seconds: float) -> None:
        self.until = max(self.until, time.monotonic() + seconds)
        if RANK.index(kind) > RANK.index(self.kind):
            self.kind, self.at = kind, at


class Keeper:
    """`room`: bytes the videos may take."""

    def __init__(self, home: Home, settings: Settings, timeline: Timeline, events: Events, room: int) -> None:
        self.home, self.settings, self.timeline, self.events, self.room = home, settings, timeline, events, room
        self.root = events.root / "v"
        self.others: list = []
        self.on_moved: Callable[[object, str], None] = lambda other, kind: None  # something moved there: "person" or "motion"
        self.takes: dict[str, Take] = {}
        self._heard: dict[tuple[str, str], float] = {}  # (camera, kind) -> when that last happened
        self._views: dict[str, tuple[float, float]] = {}  # camera -> (watched since, last heard of)
        self._tasks: set[asyncio.Task] = set()

    @property
    def on(self) -> bool:
        return self.timeline.on

    def use(self, others: list) -> None:
        self.others = [o for o in others if self.on and (o.picture or o.info)]
        self.timeline.also({o.id: tuple(c) for o in self.others if (c := self.settings["shapes"].get(o.id))})
        self.events.also = {o.id for o in self.others}
        for cam, take in self.takes.items():
            if cam not in self.events.also:
                take.until = 0.0  # it was switched off: nothing of this video is kept (_film)

    def public(self) -> dict:
        """For the page: camera -> its pictures' size, and whether movements are filmed (None: it can't)."""
        return {o.id: {"cells": self.timeline.cells(tuple(c)), "motion": self.films_motion(o) if o.info else None} for o in self.others if (c := self.settings["shapes"].get(o.id))}

    def films_motion(self, other) -> bool:
        """Unless that was switched off."""
        return self.settings["motion"].get(other.id, True)

    # ── what happens there ──
    def on_state(self, entity: str, before: dict, after: dict) -> None:
        for o in self.others:
            if entity in o.bells and rang(entity, before, after, "lastDing"):
                self._happened(o, "visitor")
            elif entity in o.motions and rang(entity, before, after, "lastMotion"):
                self._happened(o, "motion")
            elif entity == o.picture and after["a"].get("timestamp") not in (None, before["a"].get("timestamp")):
                self._go(self._picture(o, float(after["a"]["timestamp"]), str(after["a"].get("type") or "")))

    def _happened(self, other, kind: str) -> None:
        now = time.monotonic()
        if now - self._heard.get((other.id, kind), now - SAME_S) < SAME_S:
            return
        self._heard[other.id, kind] = now
        self._go(self._ring(other, time.time()) if kind == "visitor" else self._motion(other, time.time()))

    async def _ring(self, other, at: float) -> None:
        self.film(other, "visitor", at, RING_S)
        await self.events.add(other.id, at, "visitor")

    async def _motion(self, other, at: float) -> None:
        await asyncio.sleep(FLAG_S)
        kind = "person" if any(self.home.attribute(e, "personDetected") is True for e in other.motions) else "motion"
        self.on_moved(other, kind)
        if self.films_motion(other):
            self.film(other, kind, at, MOTION_S)
        await self.events.add(other.id, at, kind)

    def watch(self, camera: str, on: bool) -> bool:
        """Somebody watches it on the page, or has just stopped. -> is it being filmed?"""
        other = next((o for o in self.others if o.id == camera and o.info), None)
        if other is None:
            return False
        now = time.monotonic()
        since, last = self._views.get(camera, (now, -AWAY_S))
        since = since if now - last < AWAY_S else now
        self._views[camera] = (since, now)
        take = self.takes.get(camera)
        if on and now - since < FORGOTTEN_S:
            self.film(other, "live", time.time(), WATCH_S)
        elif not on and take and take.kind == "live":
            take.until = now + LEFT_S
        return camera in self.takes

    # ── its videos ──
    def film(self, other, kind: str, at: float, seconds: float) -> None:
        """One video at a time: what happens meanwhile makes it longer, and may name it."""
        url = other.stream(self.home)
        if take := self.takes.get(other.id):
            take.also(kind, at, seconds)
        elif url and not self.timeline.store.full:
            take = self.takes[other.id] = Take(kind, at, time.monotonic() + seconds)
            self._go(self._film(other, take, url))

    async def _film(self, other, take: Take, url: str) -> None:
        tmp, loop = self.root / f"{other.id}.mp4", asyncio.get_running_loop()
        try:
            got = await apart(lambda: clip.record(url, tmp, take.goes_on, lambda f: loop.call_soon_threadsafe(self._go, self._first(other, take, f.to_image()))))
        except (av.error.FFmpegError, OSError, IndexError) as err:  # (its words may hold the address)
            _LOGGER.warning("%s: no video (%s)", other.name, type(err).__name__)
            return
        finally:
            del self.takes[other.id]
        if got is None or other.id not in self.events.also:
            tmp.unlink(missing_ok=True)
            return
        at = int(got.start if take.kind == "live" else take.at)
        path = self.path(other.id, take.kind, at)
        try:
            pictures = await asyncio.to_thread(self._file, tmp, path)
            await self._shape(other, *pictures[0][1].size)
            await asyncio.to_thread(self._keep, other, got.start, pictures)
        except (av.error.FFmpegError, OSError, IndexError) as err:
            _LOGGER.warning("%s: its video wasn't kept (%s)", other.name, type(err).__name__)
            return
        await self.events.add(other.id, at, take.kind, round(got.seconds, 1), round(got.start - at, 1))
        if not self.events.has_picture(other.id, take.kind, at):
            await asyncio.to_thread(self.events.put_picture, other.id, take.kind, at, _jpeg(pictures[0][1], self.settings["shapes"][other.id]))
        await self._make_room()

    async def _first(self, other, take: Take, image: Image.Image) -> None:
        """Its first picture is there: at once also what the list shows of what happened."""
        if other.id not in self.events.also:
            return  # switched off meanwhile
        await self._shape(other, *image.size)
        kind, at = take.kind, int(take.at)
        await asyncio.to_thread(self._store, other, time.time(), image)
        if kind != "live" and not self.events.has_picture(other.id, kind, at):
            await asyncio.to_thread(self.events.put_picture, other.id, kind, at, _jpeg(image, self.settings["shapes"][other.id]))

    def _file(self, tmp: Path, path: Path) -> list:
        """Into its place. -> its pictures: [(seconds, image)]"""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.replace(path)
        return [(at, f.to_image()) for at, f in clip.key_frames(path, 5)]

    def _keep(self, other, start: float, pictures: list) -> None:
        for at, image in pictures:
            self._store(other, start + at, image)

    def path(self, cam: str, kind: str, at: int) -> Path:
        return self.root / str(at // DAY) / f"{cam}_{kind}_{at}.mp4"

    def video(self, cam: str, name: str) -> Path | None:
        m = NAME.fullmatch(name)
        return self.path(cam, m[1], int(m[2])) if m and (cam in self.events.also or re.fullmatch(r"[a-z0-9_]{1,40}", cam)) else None

    async def add_view(self, cam: Camera, made: Path, start: float, seconds: float) -> None:
        """A live view of a camera with a stream of its own (views.py), recorded."""
        at = int(start)
        pictures = [(s, ImageOps.fit(image, cam.cell)) for s, image in await asyncio.to_thread(self._file, made, self.path(cam.id, "live", at))]
        for s, image in pictures:
            await asyncio.to_thread(self.timeline.store.put, cam.id, start + s, image)
        await asyncio.to_thread(self.events.put_picture, cam.id, "live", at, _jpeg(pictures[0][1], cam.cell))
        await self.events.add(cam.id, at, "live", round(seconds, 1), round(start - at, 1))
        await self._make_room()

    def viewed(self, cam: Camera, made: Path, start: float, seconds: float) -> None:
        self._go(self.add_view(cam, made, start, seconds))

    async def _make_room(self) -> None:
        """When there are too many videos, what somebody only watched goes first, then the oldest. What happened stays in the list,
        with its picture."""
        for p in await asyncio.to_thread(self._too_many):
            cam, kind, at = _named(p)
            await self.events.add(cam, at, kind)

    def _too_many(self) -> list[Path]:
        def order(f: tuple[Path, int]) -> tuple[bool, int]:
            _, kind, at = _named(f[0])
            return kind != "live", at

        files = sorted(((p, p.stat().st_size) for p in self.root.glob("*/*.mp4")), key=order)
        total, gone = sum(size for _, size in files), []
        for p, size in files:
            if total <= self.room:
                break
            p.unlink(missing_ok=True)
            total -= size
            gone.append(p)
        return gone

    # ── its pictures ──
    async def _picture(self, other, at: float, why: str) -> None:
        now = time.time()
        if not now - DAY < at <= now + 60:
            return
        try:
            data = await self.home.still(other.picture)
            image = await asyncio.to_thread(lambda: Image.open(io.BytesIO(data)).convert("RGB"))
        except (HomeError, OSError) as err:
            _LOGGER.debug("%s: no picture (%s)", other.name, err)
            return
        if other.id not in self.events.also:
            return
        await self._shape(other, *image.size)
        await asyncio.to_thread(self._store, other, at, image)
        kinds = {"ding": ("visitor",), "motion": ("person", "motion")}.get(why, ())
        seen = self.events.last(other.id, kinds, at - PICTURE_LATE_S)
        if seen:
            when, kind = seen
            await asyncio.to_thread(self.events.put_picture, other.id, kind, when, _jpeg(image, self.settings["shapes"][other.id]))

    def _store(self, other, at: float, image: Image.Image) -> None:
        if other.id not in self.events.also:
            return  # switched off meanwhile
        cell = tuple(self.settings["shapes"][other.id])
        self.timeline.store.put(other.id, at, image if image.size == cell else image.resize(cell, Image.LANCZOS))

    async def _shape(self, other, w: int, h: int) -> None:
        """The size of its pictures on the time track: known from the first one on, and the same from then."""
        if other.id not in self.settings["shapes"]:
            await self.settings.put(shapes={**self.settings["shapes"], other.id: cell_for(w, h)})
            self.use(self.others)

    # ──
    def _go(self, work) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (err := task.exception()):
            _LOGGER.error("Something wasn't kept", exc_info=err)

    async def start(self) -> None:
        for p in await asyncio.to_thread(lambda: [*self.root.glob("*.part"), *self.root.glob(".*.part"), *self.root.glob("*.mp4")]):
            p.unlink(missing_ok=True)  # the app ended in the middle of it

    async def close(self) -> None:
        for take in self.takes.values():
            take.until = 0.0
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=4)
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


def _named(p: Path) -> tuple[str, str, int]:
    cam, kind, at = p.stem.rsplit("_", 2)
    return cam, kind, int(at)


def _jpeg(image: Image.Image, cell) -> bytes:
    buf = io.BytesIO()
    image.resize(tuple(cell), Image.LANCZOS).save(buf, "JPEG", quality=72, optimize=True)
    return buf.getvalue()
