"""Who watches which recording: one replay (replay.py; of this app's own recordings a tapes.TapeJob) per recording, shared by everybody who
watches it, and ended when nobody does. Viewers send their own id with every request."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from baichuan import BcAuthError, BcError
from reolink import NAME_RE, NvrClient, Recording, channel_of, stream_of, utc_from_name
from replay import ReplayJob
from tapes import Tapes

_LOGGER = logging.getLogger("nvr_timeline.play")
START_S = 6.0  # a try to start one; there are two
VIEWER_S = 45.0  # a viewer who asks for nothing this long has gone
NOBODY_S = 30.0  # a replay without a viewer ends after this
LEFT_S = 900.0  # so long nothing is sent to a viewer who has said goodbye
# Memory for the frames of all replays together: 150 MB hold about 2.5 minutes of a 12-megapixel stream.
MEMORY, MOST, LEAST = 600_000_000, 150_000_000, 40_000_000


class Players:
    def __init__(self, nvr: NvrClient, make: Callable[[Recording], ReplayJob], tapes: Tapes | None = None) -> None:
        self.nvr, self._make, self.tapes = nvr, make, tapes
        self.jobs: dict[str, ReplayJob] = {}
        self._left: dict[str, float] = {}  # who has said goodbye, and when

    @property
    def busy(self) -> bool:
        """The recorder is sending something that somebody waits for."""
        return any(j.state in ("starting", "streaming") for j in self.jobs.values())

    def get(self, name: str) -> ReplayJob | None:
        job = self.jobs.get(name)
        return job if job is not None and job.active else None

    async def start(self, rec: Recording, at_ms: int, client: str | None) -> ReplayJob:
        """Have a recording sent from a moment of it (ms)."""
        for last in (False, True):
            try:
                return await asyncio.wait_for(self._ensure(rec, at_ms, client), START_S)
            except (BcError, asyncio.TimeoutError, OSError) as err:
                if last or isinstance(err, BcAuthError):
                    raise BcError(str(err) or "it isn't answering") from None
                _LOGGER.info("%s: %s, trying once more", rec.name, err or "no answer")
        raise AssertionError

    async def again(self, name: str) -> ReplayJob | None:
        """The replay a player goes on asking for: also after a restart, or when it had ended for want of viewers."""
        if (job := self.get(name)) is not None:
            return job
        if self.tapes and (own := await asyncio.to_thread(self.tapes.named, name)):
            return await self._ensure(own, None, None)
        start = utc_from_name(name) if NAME_RE.match(name) else None
        rec = await self.nvr.find(channel_of(name), stream_of(name), int(start.timestamp() * 1000) + 1000) if start else None
        return await self._ensure(rec, None, None) if rec is not None and rec.name == name else None

    async def _ensure(self, rec: Recording, at_ms: int | None, client: str | None) -> ReplayJob:
        """`client` is one of its viewers from now on: the last one's goodbye may come while the recorder is still being asked."""
        job = self.get(rec.name)
        if job is None:
            job = self.jobs[rec.name] = self._make(rec)
            job.touch(client)
            self._share()
            if at_ms is not None:
                try:
                    await job.want(at_ms)
                except BaseException:
                    self._end(job, "it didn't start")
                    raise
        elif at_ms is not None:
            job.touch(client)
            job.update(rec)
            try:
                await job.want(at_ms)  # another moment of one that is playing
            except BcError:
                self._end(job, "the recorder refused another moment")
                raise
        return job

    def leave(self, client: str | None) -> None:
        """A viewer says goodbye, for good: every start has a name of its own. An iPhone's own player can go on loading for minutes after its
        page has closed it, and the recorder would send it all that instead of what is watched now."""
        now = time.monotonic()
        self._left = {c: t for c, t in self._left.items() if now - t < LEFT_S}
        if client:
            self._left[client] = now

    def has_left(self, client: str | None) -> bool:
        return client in self._left
    def release(self, job: ReplayJob, client: str | None) -> None:
        """This viewer is done."""
        job.clients.pop(client, None)
        if not job.clients:
            self._end(job, "nobody watches it any more")

    def _end(self, job: ReplayJob, why: str) -> None:
        if self.jobs.get(job.name) is job:
            del self.jobs[job.name]
            self._share()
        asyncio.get_running_loop().create_task(job.close(why))

    def _share(self) -> None:
        for job in self.jobs.values():
            job.max_bytes = max(LEAST, min(MOST, MEMORY // len(self.jobs)))
            job.trim()

    def reap(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        for job in list(self.jobs.values()):
            job.clients = {c: seen for c, seen in job.clients.items() if now - seen <= VIEWER_S}
            if not job.active or (not job.clients and now - job.last_access > NOBODY_S):
                self._end(job, "nobody watches it any more")

    async def run(self) -> None:
        while True:
            await asyncio.sleep(5)
            self.reap()

    async def close(self) -> None:
        jobs, self.jobs = list(self.jobs.values()), {}
        await asyncio.gather(*(j.close() for j in jobs), return_exceptions=True)
