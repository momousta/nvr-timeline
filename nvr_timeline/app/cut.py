"""A part of the recordings as one MP4 to keep: from one moment to another.

It is read from the NVR itself, watched or not, and much faster than it plays:
- Low: at playSpeed 8 the NVR still sends every frame, with sound, at 14-21 times real time (at 16 only keyframes).
- High: only playSpeed 1 sends every frame: 2-5 s at once, the rest in real time. So a reader takes what comes at once
  and jumps to the keyframe after it, and so on: ~5 times real time each, ~8 for two (~6 MB/s, about all the NVR sends).

A piece is the GOPs whose keyframes lie in it. They are timed by the recording's own clock, the same in every replay, so
pieces join without a gap or a repeat. They go to disk in order as they come; at the end the index goes in front of them.
A cut starts with the keyframe at or before its start (at most ~1 s earlier in Low, ~2 s in High) and ends to the frame.

Of a camera that this app records itself (tapes.py) a part is only copied.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from baichuan import BcClient, BcError
from bcmedia import AudioFrame, BcMediaParser, VideoFrame
from exports import Export, Exports, file_name, local_time, new_id
from fmp4mux import AAC_FRAME, FLAGS_SYNC, VIDEO_TIMESCALE, Muxer, MuxError, adts_config, adts_payload, fragment_tracks, mdat_header, sample_data
from reolink import FILED_MS, Credentials, NvrClient, NvrError, Recording
from tapes import Part, Tape, Tapes

_LOGGER = logging.getLogger("nvr_timeline.cut")

WRAP = 1 << 32
MAX_CUT_S = {"sub": 60 * 60, "main": 15 * 60}  # Low ~8 MB a minute, High ~63 MB a minute
SPEED = {"sub": 8, "main": 1}
SURE_SPEED = {"sub": 2, "main": 1}  # should a camera send only keyframes at the speed above
PIECE_MS = {"sub": 60_000, "main": 20_000}
READERS = 2
MAX_GOP_MS = 2_600
SAME_US = 20_000  # two times this close are the same frame's
LEAD_MS = 1_000  # a seek has 1 s granularity, and the keyframes' times are known to +-0.5 s
LOOSE_MS = 5_000  # a recording's first and last GOP, whatever their exact times
IDLE_S = 6.0
JUMP_IDLE_S = 0.25  # High: this quiet, and what came at once is over (the rest comes every ~2 s)
FILE_END_MS = 2_500  # a recording's last keyframe is this near its end ...
FILE_END_IDLE_S = {"sub": 0.8, "main": 2.6}  # ... and there this quiet means it is over (the NVR doesn't always say so)
SEEK_SLACK_MS = 30_000
TRIES = 3
RETRY_S = 1.5
KEEP_S = 30 * 60
WRITTEN_MS = 12_000  # so long after a moment this app has written it: a group of pictures may be 10 s


class CutError(Exception):
    """The part can't be saved (message is safe to show)."""


class Thinned(Exception):
    """The NVR sent only keyframes at this speed."""


@dataclass
class CutGop:
    us: int  # the recording's clock at its keyframe
    video: list = field(default_factory=list)  # (clock us, key, length-prefixed data)
    audio: list = field(default_factory=list)  # (clock us of the video frame before it, raw AAC)
    next_us: int | None = None  # the keyframe that followed it


def ahead(us: int, of: int) -> int:
    """How far one moment of the recording's clock (it wraps) is after another."""
    return (us - of + WRAP // 2) % WRAP - WRAP // 2


@dataclass
class Clock:
    """The recording's microsecond clock to epoch ms; one for every reader of a recording."""

    rec: Recording
    offset_s: int
    at: tuple[int, float] | None = None
    _after: float = -math.inf  # the device's time at `at` (s) is this or up to 1 s later: every keyframe narrows it down

    def ms(self, frame: VideoFrame) -> float | None:
        if frame.key and frame.posix is not None:
            p = float(frame.posix)
            if abs(p - self.offset_s - self.rec.start_ms / 1000) < abs(p - self.rec.start_ms / 1000):
                p -= self.offset_s  # the device spells local time as epoch seconds
            if self.at is None:
                self.at = (frame.us, (p + 0.5) * 1000)  # its second is truncated: the middle of it
            self._after = max(self._after, p - ahead(frame.us, self.at[0]) / 1e6)
        return None if self.at is None else self.of(frame.us)

    def of(self, us: int) -> float:
        return self.at[1] + ahead(us, self.at[0]) / 1000

    def second(self, us: int) -> int:
        """The device's second in which this lies (epoch ms; the one before, while that isn't sure): asked for it, the
        replay starts with the first keyframe from there on."""
        return math.floor(ahead(us, self.at[0]) / 1e6 + self._after) * 1000


@dataclass
class Piece:
    clock: Clock
    start_ms: float
    end_ms: float
    seek_ms: int
    lead: bool = False  # the cut's first: it also takes the GOP that holds its start
    read_ms: float = 0.0
    gops: list[CutGop] = field(default_factory=list)
    done: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def rec(self) -> Recording:
        return self.clock.rec


@dataclass
class _Video:
    dts: int
    duration: int
    key: bool
    size: int


@dataclass
class _Audio:
    t: int
    size: int


class Mp4Writer:
    """GOPs in order -> an MP4. The media goes to `path` as it comes; finish() writes the file with its index first."""

    def __init__(self, path: str, to_ms: float) -> None:
        self.path = path
        self.to_ms = to_ms
        self.video: list[_Video] = []
        self.audio: list[_Audio] = []
        self.chunks: list[tuple[int, int]] = []  # samples of video, then of audio, per GOP
        self.params: dict[int, bytes] = {}
        self.codec = ""
        self.audio_cfg = None
        self.first_ms: float | None = None
        self.nbytes = 0
        self._end = 0  # 90 kHz: where the next stretch begins
        self._run: tuple[int, int] = (0, 0)  # (90 kHz, clock us) of the stretch's start
        self._follow: int | None = None
        self._a_next: int | None = None
        self._dropped = False
        self._f = open(path, "wb")

    def add(self, clock: Clock, g: CutGop) -> None:
        if self._follow is None or abs(ahead(g.us, self._follow)) > SAME_US:
            self._run, self._a_next = (self._end, g.us), None  # the next recording, or a hole: a cut, not a pause
        elif self.video:
            self.video[-1].duration = max(1, self._at90(g.us) - self.video[-1].dts)  # its end was worked out (_Fill.jump)
        if self.first_ms is None:
            self.first_ms = clock.of(g.us)
        at90 = self._at90
        kept = [f for f in g.video if f[1] or clock.of(f[0]) < self.to_ms]
        cut = g.video[len(kept)][0] if len(kept) < len(g.video) else None
        ends = [f[0] for f in kept[1:]] + [cut if cut is not None else g.next_us]
        v0, a0 = len(self.video), len(self.audio)
        for (us, key, data), nxt in zip(kept, ends, strict=True):
            dts = at90(us)
            dur = at90(nxt) - dts if nxt is not None else self.video[-1].duration if self.video else VIDEO_TIMESCALE // 20
            self.video.append(_Video(dts, max(1, dur), key, len(data)))
            self._f.write(data)
            self.nbytes += len(data)
        self._end = self.video[-1].dts + self.video[-1].duration
        rate = self.audio_cfg.rate if self.audio_cfg else 0
        for us, payload in g.audio if rate else ():
            if clock.of(us) >= self.to_ms:
                break
            here = round(at90(us) * rate / VIDEO_TIMESCALE)
            # AAC frames follow each other without a gap; only a real hole moves them.
            if self._a_next is None or abs(self._a_next - here) > 0.3 * rate:
                self._a_next = max(here, self.audio[-1].t + AAC_FRAME if self.audio else 0)
            self.audio.append(_Audio(self._a_next, len(payload)))
            self._a_next += AAC_FRAME
            self._f.write(payload)
            self.nbytes += len(payload)
        self.chunks.append((len(self.video) - v0, len(self.audio) - a0))
        self._follow = g.next_us if cut is None else None

    def _at90(self, us: int) -> int:
        return self._run[0] + round(((us - self._run[1]) % WRAP) * 0.09)

    def finish(self, out: str, rotation: int) -> float:
        """The whole file at `out`; returns its seconds."""
        self._f.close()
        if not self.video:
            raise CutError("The recorder has no recording of that part.")
        muxer = Muxer(self.codec, self.params, self.audio_cfg if self.audio else None)
        head = muxer.mp4_head(self.video, self.audio, self.chunks, (self.first_ms or 0) / 1000, rotation)
        with open(self.path, "rb") as media, open(out, "wb") as f:
            f.write(head)
            f.write(mdat_header(self.nbytes))
            shutil.copyfileobj(media, f, 1 << 20)
        _remove(self.path)
        if self._dropped:  # cancelled meanwhile (this runs in a thread, which goes on)
            _remove(out)
        return self._end / VIDEO_TIMESCALE

    def drop(self, *also: str) -> None:
        self._dropped = True
        self._f.close()
        for p in (self.path, *also):
            _remove(p)


def copied(tape: Tape, p: Part) -> CutGop:
    """A fragment of a tape, as if the recorder had sent it. (Its clock: the file's.)"""
    data = tape.read(p.start, p.start + 1)
    (begins, at, samples), *sound = fragment_tracks(data)
    us = lambda ticks: round(ticks * 1_000_000 / VIDEO_TIMESCALE)  # noqa: E731
    g = CutGop(us(begins))
    for seconds, size, flags in samples:
        g.video.append((us(begins), flags == FLAGS_SYNC, data[at : at + size]))
        begins, at = begins + seconds, at + size
    g.next_us = us(begins)
    for heard, at, pieces in sound:
        for n, (_, size) in enumerate(pieces):
            g.audio.append((round((heard + n * AAC_FRAME) * 1_000_000 / tape.muxer.audio.rate), data[at : at + size]))
            at += size
    return g


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def player_clock(players, name: str) -> tuple[int, float] | None:
    """The clock of a recording that is being played (play.Players), for Cutter's clock_of."""
    job = players.get(name)
    anchor = getattr(job, "_anchor", None)
    return (anchor[0], job.rec.start_ms + anchor[1] / 1000) if anchor else None


@dataclass
class Cut:
    id: str
    channel: int | str  # (Camera.records)
    stream: str
    from_ms: int
    to_ms: int
    title: str
    state: str = "waiting"  # waiting | reading | done | error | cancelled
    error: str = ""
    pieces: list[Piece] = field(default_factory=list)
    item: Export | None = None
    seconds: float = 0.0
    ended: float = 0.0
    task: asyncio.Task | None = None

    def progress(self) -> float:
        whole = sum(p.end_ms - p.start_ms for p in self.pieces)
        return 1.0 if self.state == "done" else min(1.0, sum(p.read_ms for p in self.pieces) / whole) if whole else 0.0

    def status(self) -> dict:
        out = {"id": self.id, "state": self.state, "progress": round(self.progress(), 3)}
        if self.error:
            out["message"] = self.error
        return out


class Cutter:
    """One cut at a time (a second one waits): the recorder also serves the live pictures and the players."""

    def __init__(
        self,
        nvr: NvrClient,
        credentials: Callable[[], Credentials],
        exports: Exports,
        rotations: dict[int | str, int],
        clock_of: Callable[[str], tuple[int, float] | None] = lambda name: None,
        tapes: Tapes | None = None,
    ) -> None:
        self.nvr = nvr
        self._credentials = credentials
        self.exports = exports
        self.rotations = rotations
        self._clock_of = clock_of  # the clock a player of that recording already uses: the cut is what was previewed
        self.tapes = tapes
        self._turn = asyncio.Lock()
        self.cuts: dict[str, Cut] = {}

    @property
    def busy(self) -> bool:
        return any(not c.ended for c in self.cuts.values())

    def start(self, channel: int | str, stream: str, from_ms: int, to_ms: int, title: str) -> Cut:
        now = time.monotonic()
        for c in [c for c in self.cuts.values() if c.ended and now - c.ended > KEEP_S]:
            del self.cuts[c.id]
        cut = Cut(new_id(), channel, stream, from_ms, to_ms, title)
        self.cuts[cut.id] = cut
        cut.task = asyncio.get_running_loop().create_task(self._run(cut))
        return cut

    def cancel(self, cid: str) -> bool:
        cut = self.cuts.get(cid)
        if cut is None or cut.task is None or cut.task.done():
            return False
        cut.task.cancel()
        return True

    async def close(self) -> None:
        tasks = [c.task for c in self.cuts.values() if c.task and not c.task.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, cut: Cut) -> None:
        t0 = time.monotonic()
        try:
            async with self._turn:
                cut.state = "reading"
                try:
                    await (self._copy(cut) if isinstance(cut.channel, str) else self._cut(cut, SPEED[cut.stream]))
                except Thinned:
                    _LOGGER.warning("Channel %d sends only keyframes at speed %d; reading slower", cut.channel, SPEED[cut.stream])
                    await self._cut(cut, SURE_SPEED[cut.stream])
            cut.state = "done"
            _LOGGER.info(
                "Saved %.0f s of channel %s %s in %.1f s (%.1f MB)",
                cut.seconds, cut.channel, cut.stream, time.monotonic() - t0, cut.item.size / 1e6,
            )  # fmt: skip
        except asyncio.CancelledError:
            cut.state = "cancelled"
        except (CutError, NvrError, BcError, MuxError) as err:
            cut.state, cut.error = "error", str(err)
            _LOGGER.warning("A cut of channel %s failed: %s", cut.channel, err)
        except OSError as err:
            cut.state, cut.error = "error", f"disk: {type(err).__name__}"
            _LOGGER.warning("A cut of channel %s failed: %s", cut.channel, err)
        except Exception as err:  # noqa: BLE001 - whatever it was, whoever waits for it must hear
            cut.state, cut.error = "error", f"Something went wrong ({type(err).__name__})."
            _LOGGER.exception("A cut of channel %s failed", cut.channel)
        finally:
            cut.ended = time.monotonic()
            cut.pieces = []  # with their frames

    async def _cut(self, cut: Cut, speed: int) -> None:
        pieces = cut.pieces = await self._plan(cut)
        if not pieces:
            raise CutError("The recorder has no recording of that part.")
        os.makedirs(self.exports.folder, exist_ok=True)
        part = os.path.join(self.exports.folder, cut.id + ".media")
        out = part + ".mp4"
        writer = Mp4Writer(part, cut.to_ms)
        todo = deque(pieces)
        readers = [asyncio.create_task(self._reader(cut, todo, writer, speed)) for _ in range(min(READERS, len(pieces)))]
        try:
            for p in pieces:
                waiter = asyncio.create_task(p.done.wait())
                try:
                    await asyncio.wait([waiter, *readers], return_when=asyncio.FIRST_COMPLETED)
                    while not p.done.is_set():
                        for r in readers:
                            if r.done() and r.exception():
                                raise r.exception()
                        await asyncio.wait([waiter, *[r for r in readers if not r.done()]], return_when=asyncio.FIRST_COMPLETED)
                finally:
                    waiter.cancel()
                for g in p.gops:
                    writer.add(p.clock, g)
                p.gops = []
            await self._finish(cut, writer, out)
        finally:
            for r in readers:
                r.cancel()
            writer.drop(out)  # (a finished file has its own name by now)
            await asyncio.gather(*readers, return_exceptions=True)

    async def _finish(self, cut: Cut, writer: Mp4Writer, out: str) -> None:
        cut.seconds = await asyncio.get_running_loop().run_in_executor(None, writer.finish, out, self.rotations.get(cut.channel, 0))
        name = file_name(cut.title, local_time(round(max(writer.first_ms or 0, cut.from_ms)), self.nvr.cached_offset()), "mp4")
        cut.item = self.exports.adopt(out, name, "video/mp4")

    async def _copy(self, cut: Cut) -> None:
        """Out of this app's own recordings."""
        await asyncio.sleep(max(0.0, cut.to_ms + WRITTEN_MS - time.time() * 1000) / 1000)
        os.makedirs(self.exports.folder, exist_ok=True)
        part = os.path.join(self.exports.folder, cut.id + ".media")
        out = part + ".mp4"
        writer = Mp4Writer(part, cut.to_ms)
        try:
            await asyncio.to_thread(self._copied, cut, writer)
            await self._finish(cut, writer, out)
        finally:
            writer.drop(out)

    def _copied(self, cut: Cut, writer: Mp4Writer) -> None:
        whole = Piece(None, cut.from_ms, cut.to_ms, 0)
        cut.pieces = [whole]
        parts = self.tapes.parts(cut.channel, cut.from_ms, cut.to_ms)
        if parts:
            first = parts[0][0].muxer
            writer.codec, writer.params, writer.audio_cfg = first.codec_name, first.params, first.audio
        for tape, p in parts:
            if tape.muxer.params != writer.params:
                break  # from here on the camera sends another picture: that can't be in the same file
            g = copied(tape, p)
            if tape.muxer.audio != writer.audio_cfg:
                g.audio = []
            writer.add(Clock(None, 0, (g.us, float(tape.start_ms + p.start))), g)
            whole.read_ms = tape.start_ms + p.end - cut.from_ms

    async def _plan(self, cut: Cut) -> list[Piece]:
        """The part's pieces, over as many recordings as it spans (the NVR starts a new one every 30 minutes)."""
        await asyncio.sleep(max(0.0, cut.to_ms + FILED_MS - time.time() * 1000) / 1000)  # what it just recorded isn't filed yet
        recs = await self.nvr.between(cut.channel, cut.stream, cut.from_ms, cut.to_ms)
        offset, step = await self.nvr.utc_offset(), PIECE_MS[cut.stream]
        pieces: list[Piece] = []
        for rec in recs:
            clock = Clock(rec, offset, self._clock_of(rec.name))
            a, ends = max(cut.from_ms, rec.start_ms), min(cut.to_ms, rec.end_ms)
            while a < ends:
                b = ends if ends - a < step * 1.25 else a + step
                first = not pieces
                pieces.append(Piece(
                    clock,
                    a if a > rec.start_ms else a - LOOSE_MS,
                    b if b < rec.end_ms else b + LOOSE_MS,
                    max(rec.start_ms, a - (MAX_GOP_MS if first else LEAD_MS)),
                    lead=first and a > rec.start_ms,
                ))  # fmt: skip
                a = b
        return pieces

    async def _reader(self, cut: Cut, todo: deque[Piece], writer: Mp4Writer, speed: int) -> None:
        bc: BcClient | None = None
        try:
            while todo:
                p = todo.popleft()
                for attempt in range(1, TRIES + 1):
                    try:
                        if bc is None or bc.closed.is_set():
                            c = self._credentials()
                            bc = BcClient(c.host, c.bc_port, c.username, c.password)
                            await bc.connect()
                            await bc.login()
                        p.gops, p.read_ms = [], 0.0
                        if await self._read(bc, p, writer, speed):
                            break
                        why = "The recorder stopped sending that part."
                    except BcError as err:
                        why = str(err)
                        if bc is not None:
                            await bc.close()
                            bc = None
                    if attempt == TRIES:
                        raise CutError(why)
                    await asyncio.sleep(RETRY_S)
                p.read_ms = p.end_ms - p.start_ms
                p.done.set()
        finally:
            if bc is not None:
                await asyncio.shield(bc.close())  # to its end, even when the cut is over: a login left open stays with the NVR

    async def _read(self, bc: BcClient, p: Piece, writer: Mp4Writer, speed: int) -> bool:
        """Fill a piece; False when the NVR stopped before its end."""
        rec, fill = p.rec, _Fill(p, writer, speed)
        local = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).replace(tzinfo=None) + timedelta(seconds=p.clock.offset_s)  # noqa: E731
        while True:
            replay = await bc.replay(rec.channel, rec.name, rec.stream, local(fill.seek_ms), speed)
            parser = BcMediaParser()
            step = None
            try:
                while step is None:
                    at_end = fill.seen >= rec.end_ms - FILE_END_MS
                    jumps = speed == 1 and fill.may_jump
                    if at_end:
                        idle = IDLE_S if parser.pending else FILE_END_IDLE_S[rec.stream]  # half a frame: more is coming
                    else:
                        idle = JUMP_IDLE_S if jumps else IDLE_S
                    chunk = await replay.read(idle_timeout=idle)
                    if chunk is not None:
                        step = next((s for s in map(fill.feed, parser.feed(chunk)) if s), None)
                    elif replay.ended or at_end:
                        return p.end_ms > rec.end_ms - FILE_END_MS
                    else:
                        step = fill.jump(bool(parser.pending)) if jumps else fill.stuck()
            finally:
                replay.detach()
                try:
                    await bc.stop_replay(rec.channel, f"{rec.channel + 1:02d}{local(rec.start_ms):%Y%m%d%H%M%S}", rec.stream)
                except BcError:
                    pass
            if step != AGAIN:
                return step == DONE


DONE, STOPPED, AGAIN = "done", "stopped", "again"


class _Fill:
    """Sorts the frames of one piece into its GOPs, over as many replays as it takes. feed(), jump() and stuck() say when
    the piece is DONE, when the NVR STOPPED, and when to start the replay AGAIN, at `seek_ms`.

    After a jump a certain keyframe is due. When a later one comes, the NVR began a little late, or the recording has a
    hole there. So that place is read once without jumping: what comes in one replay is all there is."""

    def __init__(self, p: Piece, writer: Mp4Writer, speed: int) -> None:
        self.p, self.writer = p, writer
        self.may_thin = speed != SURE_SPEED[p.rec.stream]
        self.seen = float(p.seek_ms)  # the latest keyframe
        self.gop: CutGop | None = None  # the one being filled; None: not in this piece, or here already
        self.last: CutGop | None = None  # the last one kept
        self.whole = 0  # frames of a whole GOP in this recording
        self._us = 0
        self._thin = self._misses = 0
        self._cross: int | None = None  # no jump before this keyframe, which came instead of the one due
        self._at: int | None = None  # the keyframe that came last
        self._quiet = (0, 0)  # ... when nothing more came, and how often that was there
        self._start(p.seek_ms, None)

    def _start(self, seek_ms: int, due: int | None) -> str:
        self.seek_ms, self.gop = seek_ms, None
        self.closed = 0  # GOPs that this replay began and finished
        self._first, self._own = True, False
        self._due = due  # the keyframe that must come next (its clock), after a jump
        return AGAIN

    @property
    def may_jump(self) -> bool:
        return self.closed > 0 and self._cross is None

    @staticmethod
    def _length(g: CutGop) -> int:
        """How long a GOP is, by its own frames (us)."""
        n = len(g.video)
        return round(ahead(g.video[-1][0], g.us) * n / (n - 1)) if n > 1 else 0

    def jump(self, torn: bool) -> str:
        """What came at once is over; the rest would come in real time. On to the keyframe after it."""
        g = self.last
        if torn or not self.whole or len(g.video) != self.whole:
            return self._go_back()  # cut off in the middle
        after = (g.us + self._length(g)) % WRAP
        if self.p.clock.of(after) >= self.p.end_ms:
            g.next_us = after
            return DONE
        return self._start(self.p.clock.second(after), after)

    def stuck(self) -> str:
        """Nothing comes any more: a hole in the recording, or the NVR stopped."""
        g, at = self.last, self._at
        if at is None:
            return STOPPED
        if self._cross is not None:
            if g is None or self._due is not None:
                return STOPPED
            # Read up to here without a jump: nothing lies before that keyframe.
            g.next_us, self._cross, self._misses = self._cross, None, 0
            return self._start(self.p.clock.second(g.next_us), g.next_us)
        self._quiet = (at, self._quiet[1] + 1 if self._quiet[0] == at else 1)
        if self._quiet[1] == 1 and g is not None:
            return self.jump(False)
        if self._quiet[1] <= 2:  # that GOP is as it is: on with whatever comes after it
            return self._start(self.p.clock.second((at + max(self._length(g) if g else 0, 1_000_000)) % WRAP), None)
        return STOPPED

    def _go_back(self) -> str:
        """Read on from the last GOP whose end is known; the one after it once more."""
        due = self._due if self.last is None else self.last.next_us
        if due is None:
            due = self.p.gops.pop().us
            self.last = self.p.gops[-1] if self.p.gops else None
        return self._start(max(self.p.rec.start_ms, self.p.clock.second(due) - 2 * LEAD_MS * self._misses), due)

    def feed(self, fr) -> str | None:
        if isinstance(fr, AudioFrame):
            self._sound(fr)
            return None
        if not isinstance(fr, VideoFrame):
            return None
        p = self.p
        t = p.clock.ms(fr)
        if t is None or (self.gop is None and not fr.key):
            return None
        if self._first:
            self._first = False
            if t < self.seek_ms - SEEK_SLACK_MS and self.seek_ms > p.rec.start_ms + SEEK_SLACK_MS:
                return STOPPED  # the NVR ignored the seek (it does near what it is writing) and starts at the file's start
        self._us = fr.us
        data, params = sample_data(fr.codec, fr.data)
        if fr.key:
            step = self._key(fr, t)
            if step or self.gop is None:
                return step
            self.writer.codec = self.writer.codec or fr.codec
            for k, v in params.items():
                self.writer.params.setdefault(k, v)
        self.gop.video.append((fr.us, fr.key, data))
        return None

    def _key(self, fr: VideoFrame, t: float) -> str | None:
        p, last, self.gop, self._at = self.p, self.last, None, fr.us
        self.seen = max(self.seen, t)
        p.read_ms = max(p.read_ms, min(t, p.end_ms) - p.start_ms)
        if last is not None and ahead(fr.us, last.us) <= 0 or last is None and self._due is not None and ahead(fr.us, self._due) < -SAME_US:
            return None  # here already: the replay began a little earlier
        if self._due is not None:
            if abs(ahead(fr.us, self._due)) > SAME_US and self._misses < TRIES:
                self._misses += 1
                self._cross = fr.us
                return self._go_back()
            self._due = None
        if self._cross is not None and ahead(fr.us, self._cross) >= 0:
            self._cross, self._misses = None, 0
        if last is not None:
            last.next_us = fr.us
            self.closed += self._own
            n, length = len(last.video), self._length(last)
            if n > 1 and abs(ahead(fr.us, last.us) - length) < length / n / 2:  # (else a hole follows it)
                self.whole = n
            self._thin = self._thin + 1 if len(last.video) == 1 and self.may_thin else 0
            if self._thin >= 3:
                raise Thinned
        if t >= p.end_ms:
            return DONE
        if p.lead and t <= p.start_ms:
            p.gops.clear()  # the last one that begins before the cut's start holds it
        elif t < p.start_ms:
            return None  # the piece before has it
        self.gop = self.last = CutGop(fr.us)
        self._own = True
        p.gops.append(self.gop)
        return None

    def _sound(self, fr: AudioFrame) -> None:
        if self.gop is None:
            return
        if self.writer.audio_cfg is None:
            try:
                self.writer.audio_cfg = adts_config(fr.data)
            except MuxError:
                return
        payload = adts_payload(fr.data)
        if payload:
            self.gop.audio.append((self._us, payload))
