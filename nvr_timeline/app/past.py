"""The time track's pictures of moments nobody was reading live: the days before this add-on was there, and gaps.

They come from the recorder's own recordings, over its own protocol: a seek, then a replay that sends only keyframes. One
stretch at a time, with pauses (DUTY), because a recorder has to go on recording: with about 30 streams open, one restarted
during such a read. And only while nobody waits for a recording (`busy`).

Order: a picture every 5 minutes for the last day, then the gaps of the last hours (every 10 seconds), then a picture every
5 minutes for the days before.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from baichuan import BcClient, BcError
from bcmedia import BcMediaParser, VideoFrame
from discover import Camera
from reolink import Credentials, NvrClient, NvrError, Recording
from sheets import DAY, LEVELS, Store, write_atomic
from taps import KeyDecoder, upright

_LOGGER = logging.getLogger("nvr_timeline.past")

# ── reading keyframes from a recording ──
WRAP = 1 << 32
KEY_SPEED = {"sub": 16, "main": 4}  # the fastest at which a stream still sends every keyframe, and only keyframes
SEEK_STEP_MS = 60_000  # steps this long are read with a seek each (~0.5 s) instead of all the seconds between them
FILE_END_MS = 2_500  # a finished recording's last keyframe is this near its end
FILE_END_IDLE_S = 0.8  # the recorder doesn't always say that a recording is over: this quiet there means it is
SEEK_SLACK_MS = 30_000  # a first frame this much too early: the seek was ignored
LIVE_MS = 120_000  # a recording that ended this recently may still be growing
LEAD_MS = 1_000  # start this much before: the keyframe at or after the moment may come a little late
IDLE_S = 6.0
EDGE_MS, EDGE_IDLE_S = 15_000, 0.6  # this near to now, a pause that long means the recorder has nothing newer yet
RETRY_AFTER_S = 1.5
WARM_LOGIN_S = 60.0
MAX_RECORDINGS = 4  # a stretch crosses at most a file's end or two

# ── filling the gaps ──
FINE_S = 300  # seconds of 10-second pictures read in one go
COARSE_CELLS = 60  # 5-minute pictures in one go
FINE_BACK_S = 3 * 3600  # 10-second pictures only this far back
NEAR_S = 3  # a step's keyframe may lie this much before it
SETTLED_S = 240  # the recorder's index runs behind, and live pictures may still be on their way
DUTY = 0.7  # the most of the time spent reading
CODEC = {"H264": "h264", "H265": "hevc"}


@dataclass
class Keys:
    """The keyframes of a stretch: (epoch ms, Annex B bytes)."""

    codec: str = ""
    frames: list[tuple[int, bytes]] = field(default_factory=list)
    broken_off: bool = False  # somebody was waiting: the rest is still to be asked for


class KeyReader:
    def __init__(self, nvr: NvrClient, credentials: Callable[[], Credentials], busy: Callable[[], bool] = lambda: False) -> None:
        self.nvr, self._credentials, self.busy = nvr, credentials, busy
        self._bc: BcClient | None = None
        self._used = 0.0
        self._turn = asyncio.Lock()  # one login: one read at a time

    async def read(self, channel: int, from_ms: int, to_ms: int, step_ms: int, stream: str = "sub", edge: bool = False) -> Keys:
        """One keyframe a step; 0: every one. `edge`: up to now, as far as the recorder has it, and without a wait for more."""
        out = Keys()
        try:
            if step_ms < SEEK_STEP_MS:
                async with self._turn:
                    out.broken_off = self.busy() or await self._read(out, channel, from_ms, to_ms, step_ms, stream, edge)
                return out
            for at in range(-(-from_ms // step_ms) * step_ms, to_ms, step_ms):
                if self.busy():
                    out.broken_off = True
                    break
                one = await self.one(channel, at)
                out.codec = out.codec or one.codec
                out.frames += one.frames
            return out
        finally:
            self._used = time.monotonic()

    async def one(self, channel: int, at_ms: int) -> Keys:
        """The keyframe nearest to a moment, if there is one."""
        out = Keys()
        async with self._turn:
            self._used = time.monotonic()
            await self._read(out, channel, at_ms, at_ms + 1_200, 0)
        out.frames = sorted(out.frames, key=lambda f: abs(f[0] - at_ms))[:1]
        return out

    @property
    def reading(self) -> bool:
        return self._turn.locked()

    @property
    def connected(self) -> bool:
        return self._bc is not None

    async def close(self, idle: bool = False) -> None:
        """Hang up; with `idle` only when it wasn't used for a while."""
        if idle and time.monotonic() - self._used < WARM_LOGIN_S:
            return
        bc, self._bc = self._bc, None
        if bc is not None:
            await bc.close()

    async def _client(self) -> BcClient:
        if self._bc is not None and not self._bc.closed.is_set():
            return self._bc
        await self.close()
        c = self._credentials()
        bc = BcClient(c.host, c.bc_port, c.username, c.password)
        await bc.connect()
        try:
            await bc.login()
        except BaseException:
            await bc.close()
            raise
        self._bc = bc
        return bc

    async def _read(self, out: Keys, channel: int, from_ms: int, to_ms: int, step_ms: int, stream: str = "sub", edge: bool = False) -> bool:
        """-> broken off, because somebody was waiting"""
        deadline = time.monotonic() + 15 + 0.25 * (to_ms - from_ms + LEAD_MS) / 1000
        offset = await self.nvr.utc_offset()
        at, fresh, again = from_ms - LEAD_MS, False, edge
        for _ in range(MAX_RECORDINGS + 1):
            if at >= to_ms:
                break
            rec = self.nvr.being_written(channel, stream, at) if edge and not fresh and time.time() * 1000 - at < LIVE_MS else None
            rec = rec or await self.nvr.find(channel, stream, at, fresh=fresh, hop=False, warm_other=False)
            if rec is None:
                break
            how = await self._replay(out, rec, at, from_ms, to_ms, step_ms, offset, deadline, edge)
            if how == "ignored" and again and time.time() * 1000 - at < LIVE_MS:
                again, fresh = False, True  # that moment wasn't on its disk yet
                await asyncio.sleep(RETRY_AFTER_S)
                continue
            if how != "ended":
                return how == "broken off"
            # On in the next one. (The end listed for the one being written lags: then the last frame tells where it ended.)
            last = out.frames[-1][0] if out.frames else at
            nxt = max(rec.end_ms + 500, last + 500)
            if nxt <= at:
                break
            at, fresh = nxt, rec.end_ms < last
        return False

    async def _replay(self, out: Keys, rec: Recording, at_ms: int, from_ms: int, to_ms: int, step_ms: int, offset: int, deadline: float, edge: bool = False) -> str:
        """Read one recording from at_ms. -> "done" (reached to_ms, or there is nothing more), "ended" (the recording did),
        "ignored" (the seek was), "broken off"."""
        bc = await self._client()

        def local(ms: int) -> datetime:
            return datetime.fromtimestamp(ms / 1000, timezone.utc).replace(tzinfo=None) + timedelta(seconds=offset)

        start_ms = max(at_ms, rec.start_ms)
        replay = await bc.replay(rec.channel, rec.name, rec.stream, local(start_ms), KEY_SPEED[rec.stream])
        parser, anchor, first, seen = BcMediaParser(), None, True, start_ms
        finished = rec.end_ms < time.time() * 1000 - LIVE_MS
        try:
            while (left := deadline - time.monotonic()) > 0:
                if step_ms and self.busy():
                    return "broken off"
                at_end = finished and seen >= rec.end_ms - FILE_END_MS
                idle = EDGE_IDLE_S if edge and time.time() * 1000 - seen < EDGE_MS else FILE_END_IDLE_S if at_end else IDLE_S
                chunk = await replay.read(idle_timeout=min(idle, left))
                if chunk is None:
                    return "ended" if replay.ended or at_end else "done"
                for fr in parser.feed(chunk):
                    if not isinstance(fr, VideoFrame):
                        continue
                    if anchor is None:
                        if not fr.key or fr.posix is None:
                            continue
                        p = float(fr.posix)
                        if abs(p - offset - rec.start_ms / 1000) < abs(p - rec.start_ms / 1000):
                            p -= offset  # the device spells local time as epoch seconds
                        anchor = (fr.us, p + 0.5)  # the keyframe's second is truncated: its middle
                    t = round((anchor[1] + ((fr.us - anchor[0] + WRAP // 2) % WRAP - WRAP // 2) / 1e6) * 1000)
                    if first:
                        first = False
                        if t < at_ms - SEEK_SLACK_MS and at_ms > rec.start_ms + SEEK_SLACK_MS:
                            return "ignored"  # it would send the whole file from its start
                    if not fr.key:
                        continue
                    seen = max(seen, t)
                    if t > to_ms:
                        return "done"
                    if t < at_ms or (out.frames and t <= out.frames[-1][0]):
                        continue  # before the stretch (a seek lands up to one group early), or already held
                    if step_ms and (t < from_ms or (out.frames and t // step_ms == out.frames[-1][0] // step_ms)):
                        continue  # this step has its keyframe
                    out.codec = out.codec or fr.codec
                    out.frames.append((t, fr.data))
            return "done"
        finally:
            replay.detach()
            try:
                await bc.stop_replay(rec.channel, f"{rec.channel + 1:02d}{local(rec.start_ms):%Y%m%d%H%M%S}", rec.stream)
            except BcError:
                pass


@dataclass(frozen=True)
class Job:
    cam: Camera
    level: str
    start: int
    end: int

    @property
    def key(self) -> tuple:
        return self.cam.id, self.level, self.start


def missing(store: Store, cam: str, level: str, start: int, end: int) -> int:
    step = LEVELS[level].step
    return sum(not store.has(cam, level, c) for c in range(start // step, end // step))


def newest_gap(store: Store, cams: list[Camera], level: str, since: float, until: float, tried: dict) -> Job | None:
    """The latest stretch with pictures missing, over all cameras."""
    size = FINE_S if level == "2" else COARSE_CELLS * LEVELS[level].step
    last = int(until // size) * size
    if level != "2":
        last += size  # the stretch now is in: its empty cells are cut off at `until` below
    for start in range(last - size, int(since) - 1, -size):
        end = int(min(start + size, until))
        for cam in cams:
            job = Job(cam, level, start, end)
            if tried.get(job.key, 0) < 2 and missing(store, cam.id, level, start, end):
                return job
    return None


def moment(t: float, step: int) -> float:
    """The keyframe nearest to a step may lie just before it: it is still that step's picture, not the end of the last."""
    if step < 60:
        return t
    near = round(t / step) * step
    return max(t, near) if abs(t - near) <= NEAR_S else t


class Past:
    def __init__(self, store: Store, reader: KeyReader, days: float) -> None:
        self.store, self.reader, self.days = store, reader, days
        self.cams: list[Camera] = []
        self.tried: dict[tuple, int] = {}
        self.state = "starting"
        self.working = days > 0  # there are gaps still
        self.filled = 0
        self.whole = store.root / "whole"  # is there once these days have been complete
        self.first = days > 0 and not self.whole.exists()
        self.back_to = 0.0  # while they aren't: from here on they are

    def next_job(self, now: float) -> Job | None:
        if not self.days or self.store.full:
            return None
        cams, until, back = [c for c in self.cams if c.online], now - SETTLED_S, self.days * DAY
        return (newest_gap(self.store, cams, "h", now - min(DAY, back), until, self.tried)
                or newest_gap(self.store, cams, "2", now - min(FINE_BACK_S, back), until, self.tried)
                or newest_gap(self.store, cams, "h", now - back, until, self.tried))

    async def run(self) -> None:
        await asyncio.sleep(45)  # let the live readers connect first
        errors = 0
        while True:
            job = await asyncio.to_thread(self.next_job, time.time())
            self.working = job is not None
            if job is None:
                self.state = "up to date" if self.days else "off"
                if self.first and not self.store.full and any(c.online for c in self.cams):
                    await asyncio.to_thread(write_atomic, self.whole, b"")
                    self.first = False
                await self.reader.close(idle=True)
                await asyncio.sleep(60)
                continue
            if job.level == "h":
                self.back_to = job.end
            began = time.monotonic()
            self.state = f"{job.cam.name}, {time.strftime('%b %d %H:%M', time.localtime(job.start))}"
            try:
                got, broken_off = await self.fill(job)
                if not broken_off:
                    self.tried[job.key] = self.tried.get(job.key, 0) + 1
                self.filled += got
                errors = 0
                _LOGGER.debug("%s: %d pictures in %.1f s", self.state, got, time.monotonic() - began)
                pause = 15.0 if broken_off else max(2.0, (time.monotonic() - began) * (1 / DUTY - 1))
            except Exception as err:  # noqa: BLE001  (also an answer nobody has seen yet, from another model)
                errors += 1
                if errors in (1, 5, 50):
                    _LOGGER.warning("Pictures from the recordings (%s): %s: %s", self.state, type(err).__name__, err)
                if errors % 3 == 0:  # not this stretch's fault for ever, but don't hang on it either
                    self.tried[job.key] = self.tried.get(job.key, 0) + 1
                await self.reader.close()
                pause = min(60.0 * errors, 600.0)
            await asyncio.sleep(pause)

    async def fill(self, job: Job) -> tuple[int, bool]:
        """-> (pictures, broken off because somebody was waiting: the rest is still to be asked for)"""
        step, start = LEVELS[job.level].step, job.start
        while start < job.end and self.store.has(job.cam.id, job.level, start // step):
            start += step  # what a try that was broken off has brought already
        keys = await self.reader.read(job.cam.channel, start * 1000, job.end * 1000 - 1, step * 1000)
        return await asyncio.to_thread(self._keep, job, keys, step), keys.broken_off

    def _keep(self, job: Job, keys: Keys, step: int) -> int:
        levels = tuple(LEVELS) if job.level == "2" else ("h", "o")
        decoder, got = KeyDecoder(CODEC[keys.codec], None) if keys.frames else None, 0
        for t, data in keys.frames:
            frame = decoder.decode(data)
            if frame is not None and self.store.put(job.cam.id, moment(t / 1000, step), upright(frame, job.cam.cell, job.cam.rotate), levels):
                got += 1
        return got
