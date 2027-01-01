"""Playback through the NVR's own protocol, from any moment: what the Reolink app does.

One `ReplayJob` per recording (and stream). It asks the NVR for the recording from the moment the viewer needs
(seek + start, about 0.2 s). It keeps the frames as GOPs (each starting on a keyframe) and packages HLS segments
from them on request.
- A segment far from what has been received makes it re-position the NVR.
- Running far ahead of the viewer makes it stop the replay, and later resume it the same way. The NVR therefore
  never sits on a stalled connection, and memory stays bounded.

Times are file times (ms from the recording's start). Every frame carries the recording's microsecond clock, which
is identical in every replay, so frames from separate replays fall on one timeline.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

import hls
from baichuan import BcClient, BcError, Replay
from bcmedia import AudioFrame, BcMediaParser, InfoFrame, VideoFrame
from fmp4mux import AAC_FRAME, AudioSample, Muxer, MuxError, VideoSample, adts_config, adts_payload, sample_data
from reolink import Credentials, Recording

_LOGGER = logging.getLogger("nvr_timeline.replay")

WRAP = 1 << 32
MAX_GOP_MS = 2600  # longest GOP seen (main stream ~2 s); a seek lands within one GOP of the target
# The NVR's playSpeed: 2 still sends every frame of the sub stream (about 3x real time), but for the 12 MP main stream
# anything above 1 is fast-forward (keyframes only), and 4+ is keyframes only for both. 1 sends main at ~1.2x.
SPEEDS = {"sub": 2, "main": 1}
# Segment grid, longer than any GOP (sub 1 s, main ~2 s) so no grid cell is ever without a keyframe.
GRID_S = {"sub": 2.0, "main": 3.0}
# Received past the moment before playing starts. Delivery outruns playback (sub ~3x, main only ~1.2x), so a lead
# of one segment (plus its download) at the start means playback never waits for the next segment.
LEAD_S = {"sub": 2.0, "main": 3.0}
# The NVR sends a fresh replay's first ~4 s at once, then the main stream only at about real time. Starting the
# replay again where it got to (every ~4 s of video) keeps it bursting: ~2x real time for the 12 MP stream.
CHAIN_S = {"main": 4.0}
# Resume half a second before the end of what is held: the seek has 1 s granularity and the keyframes' times are
# known to +-0.5 s, so this never skips a GOP (at worst one comes twice).
RESUME_BACK_MS = 500
# What lies this far ahead of the running replay is waited for: the few segments a player may ask for at once. A jump
# past it has the NVR start there, in ~0.4 s (waiting takes a third of the distance in Low, half in High).
REACH_MS = {"sub": 8_000, "main": 9_000}
# The NVR often just goes quiet at a recording's end (:00 and :30): this long there means it is over. A recording that
# may still be growing gets the usual patience.
END_IDLE_S = {"sub": 1.5, "main": 3.0}
IDLE_S = 15.0
FINISHED_MS = 60_000
CLIENT_TTL = 45.0
KEEP_MS = 30_000  # around the viewer's position nothing is evicted


class Superseded(BcError):
    """A newer request moved the replay elsewhere: the player dropped this one when it seeked."""


@dataclass
class Gop:
    start_ms: int
    video: list[tuple[int, bool, bytes]] = field(default_factory=list)  # (dts in 90 kHz, key, length-prefixed data)
    audio: list[tuple[int, bytes]] = field(default_factory=list)  # (time in audio samples, raw AAC)
    end_ms: int | None = None
    nbytes: int = 0


@dataclass
class Span:
    """A continuous stretch of received recording: [start_ms, end_ms] (end at the last complete GOP)."""

    start_ms: int
    end_ms: int
    eof: bool = False


def merge_spans(spans: list[Span]) -> list[Span]:
    out: list[Span] = []
    for s in sorted(spans, key=lambda x: x.start_ms):
        if out and s.start_ms <= out[-1].end_ms:
            last = out[-1]
            if s.end_ms > last.end_ms:
                last.end_ms, last.eof = s.end_ms, s.eof
            elif s.end_ms == last.end_ms:
                last.eof = last.eof or s.eof
        else:
            out.append(Span(s.start_ms, s.end_ms, s.eof))
    return out


def split_span(span: Span, keys: list[int], dropped: set[int]) -> list[Span]:
    """What is left of a span once some GOPs were dropped (keys: the GOP starts held before; each GOP of a span
    ends where the next one starts, the last one at the span's end)."""
    inside = [k for k in keys if span.start_ms <= k < span.end_ms]
    if not any(k in dropped for k in inside):
        return [span]
    out: list[Span] = []
    run: int | None = None
    for i, k in enumerate(inside):
        if k in dropped:
            if run is not None:
                out.append(Span(run, k))
                run = None
        elif run is None:
            run = span.start_ms if i == 0 else k
    if run is not None:
        out.append(Span(run, span.end_ms, span.eof))
    return out


class ReplayJob:
    kind = "replay"

    def __init__(
        self,
        rec: Recording,
        credentials: Callable[[], Credentials],
        port: int,
        utc_offset_s: int,
        *,
        speed: int | None = None,
        ahead_s: float = 45.0,
        max_bytes: int = 150_000_000,
    ) -> None:
        self.rec = rec
        self.name = rec.name
        self.stream = rec.stream
        self.channel = rec.channel
        self._credentials = credentials
        self._port = port
        self._offset = utc_offset_s
        self.speed = speed or SPEEDS.get(rec.stream, 1)
        self.grid_s = GRID_S.get(rec.stream, 3.0)
        self.lead_ms = int(LEAD_S.get(rec.stream, 3.0) * 1000)
        self.chain_ms = int(CHAIN_S.get(rec.stream, 0) * 1000)
        self.ahead_ms = int(ahead_s * 1000 * (1 if rec.stream == "sub" else 0.6))
        self.max_bytes = max_bytes
        local_start = datetime.fromtimestamp(rec.start_ms / 1000, timezone.utc).replace(tzinfo=None) + timedelta(seconds=utc_offset_s)
        self.stop_name = f"{rec.channel + 1:02d}{local_start:%Y%m%d%H%M%S}"
        self.state = "starting"  # starting | streaming | idle | error | cancelled
        self.error = ""
        self.clients: dict[str, float] = {}
        self.created = time.monotonic()
        self.last_access = time.monotonic()
        self.cond = asyncio.Condition()
        self.muxer: Muxer | None = None
        self.gops: dict[int, Gop] = {}
        self.spans: list[Span] = []
        self.demand_ms = 0
        self.bytes_received = 0
        self.held_bytes = 0
        self.seeks = 0
        self.sent = 0  # parts of it a player has fetched
        self._ticket = 0  # bumped by every request; only the newest may move the NVR
        self._session_at = 0
        self._anchor: tuple[int, int] | None = None  # (recording clock us, file time us)
        self._params: dict[int, bytes] = {}
        self._codec = ""
        self._audio_cfg = None
        self._audio_seen = False
        self._client: BcClient | None = None
        self._replay: Replay | None = None
        self._pump: asyncio.Task | None = None
        self._chain_task: asyncio.Task | None = None
        self._chain_at = 0
        self._session = 0
        self._session_span: Span | None = None
        self._lock = asyncio.Lock()
        self._closed = False

    # ── what the server needs ──
    @property
    def complete(self) -> bool:
        return False

    @property
    def active(self) -> bool:
        return self.state not in ("error", "cancelled")

    @property
    def duration_s(self) -> float:
        return self.rec.duration_s

    def touch(self, client: str | None) -> None:
        now = time.monotonic()
        self.last_access = now
        if client:
            self.clients[client] = now

    async def notify(self) -> None:
        async with self.cond:
            self.cond.notify_all()

    def covered(self, s_ms: int, e_ms: int | None) -> bool:
        """Whether every GOP starting in [s_ms, e_ms) has been received (e_ms None: to the end of the file)."""
        for span in merge_spans(self.spans + ([self._session_span] if self._session_span else [])):
            if span.start_ms <= s_ms and (span.eof or (e_ms is not None and span.end_ms >= e_ms)):
                return True
        return False

    def available_to(self, from_ms: int) -> int:
        """How far (file ms) the recording has been received continuously from from_ms (or from_ms itself)."""
        for span in merge_spans(self.spans + ([self._session_span] if self._session_span else [])):
            if span.start_ms <= from_ms <= span.end_ms:
                return int(self.duration_s * 1000) if span.eof else span.end_ms
        return from_ms

    def plan(self) -> list[tuple[str, float]]:
        return hls.plan(self.duration_s, self.grid_s)

    def status(self, target_s: float | None = None) -> dict:
        out = {
            "name": self.name,
            "engine": "replay",
            "channel": self.channel,
            "stream": self.stream,
            "state": self.state,
            "error": self.error,
            "file_start_ms": self.rec.start_ms,
            "file_end_ms": self.rec.end_ms,
            "duration_s": round(self.duration_s, 3),
            "available_s": round(self.available_to(int((target_s or 0) * 1000)) / 1000, 3),
            "bytes": self.bytes_received,
            "seeks": self.seeks,
            "rate_bps": 0,
            "codecs": self.muxer.codecs if self.muxer else "",
            "width": self.muxer.width if self.muxer else 0,
            "height": self.muxer.height if self.muxer else 0,
        }
        if target_s is not None:
            t_ms = int(target_s * 1000)
            need = self._need(t_ms)
            ready = self.muxer is not None and self.covered(self._cell(t_ms), need)
            have = self.available_to(t_ms) - t_ms
            out.update(
                target_s=round(target_s, 3),
                ready=ready,
                progress=1.0 if ready else round(max(0.0, min(0.99, have / max(1, need - t_ms))), 3),
                eta_s=0.0 if ready else 1.0,
            )
        return out

    def update(self, rec: Recording) -> None:
        """The recording grew (it was being recorded): play on past its old end."""
        if rec.name != self.name or rec.end_ms <= self.rec.end_ms:
            return
        self.rec = rec
        for span in self.spans + ([self._session_span] if self._session_span else []):
            span.eof = False

    def _cell(self, t_ms: int) -> int:
        """The start of the playlist segment holding t_ms (the player asks for whole segments)."""
        grid = int(self.grid_s * 1000)
        return t_ms // grid * grid

    def _need(self, t_ms: int) -> int:
        """How far the recording must have arrived to start playing at t_ms: the end of its segment, and the lead."""
        end = max(self._cell(t_ms) + int(self.grid_s * 1000), t_ms + self.lead_ms)
        return max(t_ms + 1, min(end, int(self.duration_s * 1000) - 500))

    # ── NVR session ──
    async def start(self, at_ms: int) -> None:
        """Connect, log in and start the replay at a file time (raises BcError when the NVR refuses)."""
        await self.want(at_ms)

    async def want(self, at_ms: int) -> None:
        """Have the NVR send from at_ms, unless that is held already or on its way (raises BcError when refused)."""
        self._ticket += 1
        self.demand_ms = at_ms
        # From the start of its segment: the player's first request is that whole segment. (The NVR goes to the
        # first keyframe at or after the time it is given, so a later start would lack the segment's head.)
        cell = self._cell(at_ms)
        async with self._lock:
            if self._closed:
                raise BcError("closed")
            if not self.covered(cell, self._need(at_ms)) and not self._will_reach(cell):
                await self._reposition(self._resume_point(cell))

    async def _connect(self) -> BcClient:
        if self._client is not None and not self._client.closed.is_set():
            return self._client
        if self._client is not None:
            await self._client.close()
        c = self._credentials()
        client = BcClient(c.host, self._port, c.username, c.password)
        await client.connect()
        try:
            await client.login()
        except BaseException:
            await client.close()
            raise
        self._client = client
        return client

    def _local(self, file_ms: int) -> datetime:
        utc = datetime.fromtimestamp((self.rec.start_ms + file_ms) / 1000, timezone.utc)
        return utc.replace(tzinfo=None) + timedelta(seconds=self._offset)

    async def _stop_session(self) -> None:
        self._session += 1
        if self._pump is not None and not self._pump.done():
            self._pump.cancel()
            try:
                await self._pump
            except (asyncio.CancelledError, Exception):
                pass
        self._pump = None
        if self._session_span is not None:
            self.spans = merge_spans(self.spans + [self._session_span])
            self._session_span = None
        if self._replay is not None:
            self._replay.detach()
            self._replay = None
            if self._client is not None and not self._client.closed.is_set():
                try:
                    await self._client.stop_replay(self.channel, self.stop_name, self.stream)
                except BcError:
                    pass

    async def _reposition(self, at_ms: int) -> None:
        """(Under the lock.) Start the NVR's replay at a file time."""
        await self._stop_session()
        if self._closed:
            raise BcError("closed")
        at_ms = max(0, min(at_ms, int(self.duration_s * 1000) - 1000))
        client = await self._connect()
        self.seeks += 1
        self._session_at = at_ms
        session = self._session
        self._replay = await client.replay(self.channel, self.name, self.stream, self._local(at_ms), self.speed)
        self.state = "streaming"
        self._pump = asyncio.create_task(self._run(self._replay, session, at_ms))

    async def _run(self, replay: Replay, session: int, asked_ms: int) -> None:
        parser = BcMediaParser()
        gop: Gop | None = None
        last_video_s = 0.0
        a_next: int | None = None
        chain_from: int | None = None
        try:
            while session == self._session and chain_from is None:
                over = self._near_end() and time.time() * 1000 - self.rec.end_ms > FINISHED_MS
                chunk = await replay.read(END_IDLE_S.get(self.stream, 3.0) if over else IDLE_S)
                if chunk is None:
                    span, near_end = self._session_span, self._near_end()
                    if session == self._session and span is not None and (replay.ended or near_end):
                        if gop is not None and gop.video:
                            gop.end_ms = gop.video[-1][0] // 90 + 100
                            self._store(gop)
                        if self._session_span is not None:
                            self._session_span.eof = True
                    elif replay.lost:
                        _LOGGER.info("The NVR stopped sending %s; it is asked again when needed", self.name)
                    break
                self.bytes_received += len(chunk)
                for frame in parser.feed(chunk):
                    if isinstance(frame, VideoFrame):
                        gop, last_video_s = self._on_video(frame, gop, asked_ms, last_video_s)
                        if frame.key and self._should_chain():
                            chain_from = self._session_span.end_ms if self._session_span else None
                            break  # a keyframe just started a GOP: almost nothing is thrown away
                    elif isinstance(frame, AudioFrame) and gop is not None:
                        a_next = self._on_audio(frame, gop, last_video_s, a_next)
                    elif isinstance(frame, InfoFrame):
                        pass
                await self.notify()
                if chain_from is None and self._session_span is not None and self._session_span.end_ms - self.demand_ms > self.ahead_ms:
                    break  # far enough ahead: let the NVR go, resume later from here
        except asyncio.CancelledError:
            raise
        except (BcError, MuxError) as err:
            _LOGGER.warning("Replay of %s stopped: %s", self.name, err)
        finally:
            if session == self._session:
                if self._session_span is not None:
                    self.spans = merge_spans(self.spans + [self._session_span])
                    self._session_span = None
                self.state = "idle"
                await self.notify()
                if self._replay is replay:
                    self._replay.detach()
                    self._replay = None
                    if self._client is not None and not self._client.closed.is_set():
                        try:
                            await self._client.stop_replay(self.channel, self.stop_name, self.stream)
                        except BcError:
                            pass
                if chain_from is not None and session == self._session and not self._closed:
                    self._chain_at = chain_from
                    self._chain_task = asyncio.get_running_loop().create_task(self._chain(self._session, chain_from))

    def _near_end(self) -> bool:
        return self._session_span is not None and self._session_span.end_ms >= self.duration_s * 1000 - 3000

    def _should_chain(self) -> bool:
        span = self._session_span
        return (
            self.chain_ms > 0
            and span is not None
            and span.end_ms - span.start_ms >= self.chain_ms
            and span.end_ms - self.demand_ms <= self.ahead_ms
            and span.end_ms < self.duration_s * 1000 - 5000
        )

    async def _chain(self, session: int, at_ms: int) -> None:
        """Start the replay again where it got to (unless the viewer moved it meanwhile)."""
        async with self._lock:
            if self._closed or session != self._session or (self._pump is not None and not self._pump.done()):
                return
            try:
                await self._reposition(max(0, at_ms - RESUME_BACK_MS))
            except BcError as err:
                _LOGGER.info("Couldn't continue the replay of %s: %s (asked again when needed)", self.name, err)

    def _file_us(self, frame: VideoFrame) -> int | None:
        if self._anchor is None:
            if not frame.key or frame.posix is None:
                return None
            t = frame.posix
            target = self.rec.start_ms / 1000
            if abs(t - self._offset - target) < abs(t - target) and abs(t - self._offset - target) < 4000:
                t -= self._offset  # the device spells local time as epoch seconds
            # The keyframe's second is truncated: take the middle of it.
            self._anchor = (frame.us, int((t + 0.5) * 1_000_000 - self.rec.start_ms * 1000))
        us_ref, file_ref = self._anchor
        delta = (frame.us - us_ref + WRAP // 2) % WRAP - WRAP // 2
        return file_ref + delta

    def _on_video(self, frame: VideoFrame, gop: Gop | None, asked_ms: int, last_video_s: float):
        file_us = self._file_us(frame)
        if file_us is None:
            return gop, last_video_s
        data, params = sample_data(frame.codec, frame.data)
        if params:
            self._params.update(params)
            self._codec = frame.codec
        ms = file_us // 1000
        if frame.key:
            if gop is not None:
                gop.end_ms = ms
                self._store(gop)
            if self._session_span is None:
                # A seek lands on the keyframe at or around the target; nothing is lost before the first one when
                # it lies within one GOP after the target.
                start = asked_ms if 0 <= ms - asked_ms <= MAX_GOP_MS else ms
                self._session_span = Span(min(start, ms), ms)
            gop = Gop(ms)
        elif gop is None:
            return None, last_video_s
        if self.muxer is None and self._codec and (self._audio_seen or len(self.gops) >= 1):
            self._make_muxer()
        gop.video.append((round(file_us * 0.09), frame.key, data))
        gop.nbytes += len(data)
        return gop, file_us / 1_000_000

    def _on_audio(self, frame: AudioFrame, gop: Gop, last_video_s: float, a_next: int | None) -> int | None:
        if self._audio_cfg is None:
            try:
                self._audio_cfg = adts_config(frame.data)
            except MuxError:
                return a_next
        self._audio_seen = True
        if self.muxer is None and self._codec:
            self._make_muxer()
        rate = self._audio_cfg.rate
        if a_next is None or abs(a_next / rate - last_video_s) > 0.3:
            a_next = round(last_video_s * rate)
        payload = adts_payload(frame.data)
        if payload:
            gop.audio.append((a_next, payload))
            gop.nbytes += len(payload)
        return a_next + AAC_FRAME

    def _make_muxer(self) -> None:
        try:
            self.muxer = Muxer(self._codec, self._params, self._audio_cfg)
        except MuxError as err:
            _LOGGER.warning("Can't package %s: %s", self.name, err)

    def _store(self, gop: Gop) -> None:
        if gop.start_ms not in self.gops:
            self.gops[gop.start_ms] = gop
            self.held_bytes += gop.nbytes
        if self._session_span is not None:
            self._session_span.end_ms = max(self._session_span.end_ms, gop.end_ms or gop.start_ms)
        if self.held_bytes > self.max_bytes:
            self.trim()

    def trim(self) -> None:
        """Drop the GOPs farthest from the viewer, down to 80 % of the budget. Kept: everything within KEEP_MS of
        the viewer, and what the running replay holds ahead of the viewer."""
        if self.held_bytes <= self.max_bytes:
            return
        sess = self._session_span
        keys = sorted(self.gops)
        dropped: set[int] = set()
        for k in sorted(keys, key=lambda k: -abs(k - self.demand_ms)):
            if self.held_bytes <= self.max_bytes * 0.8 or abs(k - self.demand_ms) < KEEP_MS:
                break
            if sess is not None and k >= self.demand_ms and sess.start_ms <= k < sess.end_ms:
                continue
            self.held_bytes -= self.gops.pop(k).nbytes
            dropped.add(k)
        if not dropped:
            return
        self.spans = [run for span in self.spans for run in split_span(span, keys, dropped)]
        if sess is not None:
            runs = split_span(sess, keys, dropped)
            # Only its head (behind the viewer) can have gone: the running replay goes on from the last run.
            self._session_span = runs[-1] if runs else Span(sess.end_ms, sess.end_ms)
            self.spans = merge_spans(self.spans + runs[:-1])
        _LOGGER.debug("Evicted %d GOPs of %s (%.0f MB held)", len(dropped), self.name, self.held_bytes / 1e6)

    # ── segments ──
    async def ensure(self, s_ms: int, e_ms: int | None, timeout: float = 25.0) -> list[Gop]:
        """The GOPs starting in [s_ms, e_ms), re-positioning the NVR when needed.

        Only the newest request moves the NVR. A player that seeks drops its pending request, but behind the
        ingress proxies that request stays open here; were it allowed to move the NVR back, it and the new one
        would take turns until one timed out. An older request still waits while the replay is about to deliver
        it, and otherwise gives up (Superseded)."""
        self._ticket += 1
        ticket = self._ticket
        self.demand_ms = s_ms
        deadline = time.monotonic() + timeout
        while True:
            if self.covered(s_ms, e_ms):
                return self.select(s_ms, e_ms)
            if not self.active:
                raise BcError(self.error or "stopped")
            if ticket != self._ticket:
                if not self._will_reach(s_ms):
                    raise Superseded("a newer request moved the replay")
            else:
                async with self._lock:
                    if ticket == self._ticket and not self.covered(s_ms, e_ms) and not self._will_reach(s_ms):
                        await self._reposition(self._resume_point(s_ms))
            left = deadline - time.monotonic()
            if left <= 0:
                raise BcError("the NVR didn't send that part in time")
            async with self.cond:
                try:
                    await asyncio.wait_for(self.cond.wait(), min(left, 1.0))
                except asyncio.TimeoutError:
                    pass

    def _will_reach(self, s_ms: int) -> bool:
        """Whether the running replay gets to s_ms soon. What is held already says nothing about that: the replay goes
        through it again, at its own speed."""
        if self._pump is not None and not self._pump.done():
            head = self._session_span or Span(max(0, self._session_at - MAX_GOP_MS), self._session_at)
        elif self._chain_task is not None and not self._chain_task.done():  # between two chained replays
            head = Span(self._chain_at - RESUME_BACK_MS, self._chain_at)
        else:
            return False
        reach = REACH_MS.get(self.stream, 9_000)
        for span in merge_spans(self.spans + [head]):
            if span.start_ms <= head.start_ms <= span.end_ms:
                return span.start_ms <= s_ms <= head.end_ms + reach
        return False

    def _resume_point(self, s_ms: int) -> int:
        """Where to start the NVR: where a held stretch ends when s_ms continues it, else s_ms."""
        for span in merge_spans(self.spans):
            if span.start_ms <= s_ms <= span.end_ms + 2000:
                return max(span.start_ms, span.end_ms - RESUME_BACK_MS)
        return s_ms

    def select(self, s_ms: int, e_ms: int | None) -> list[Gop]:
        picked = [g for k, g in sorted(self.gops.items()) if k >= s_ms and (e_ms is None or k < e_ms)]
        if picked:
            return picked
        covering = [g for k, g in sorted(self.gops.items()) if k <= s_ms and (g.end_ms or k) > s_ms]
        return covering[-1:]

    def segment(self, gops: list[Gop], sequence: int) -> bytes:
        if self.muxer is None:
            raise MuxError("no stream configuration yet")
        video: list[VideoSample] = []
        audio: list[AudioSample] = []
        for gi, g in enumerate(gops):
            nxt_gop = self.gops.get(g.end_ms) if g.end_ms is not None else None
            for i, (dts, key, data) in enumerate(g.video):
                if i + 1 < len(g.video):
                    nxt = g.video[i + 1][0]
                elif gi + 1 < len(gops) and gops[gi + 1].video:
                    nxt = gops[gi + 1].video[0][0]
                elif nxt_gop is not None and nxt_gop.video:
                    nxt = nxt_gop.video[0][0]
                elif g.end_ms is not None and g.end_ms * 90 > dts:
                    nxt = g.end_ms * 90
                else:
                    nxt = dts + (video[-1].duration if video else 9000)
                video.append(VideoSample(dts, max(1, nxt - dts), key, data))
            audio.extend(AudioSample(t, d) for t, d in g.audio)
        audio.sort(key=lambda a: a.t)
        self.sent += 1
        return self.muxer.fragment(sequence, video, audio)

    async def init_segment(self, timeout: float = 15.0) -> bytes:
        if self.muxer is None and (self._pump is None or self._pump.done()):
            await self.want(self.demand_ms)  # a job revived by the player (after a restart): start where it plays
        deadline = time.monotonic() + timeout
        while self.muxer is None:
            if not self.active:
                raise BcError(self.error or "stopped")
            left = deadline - time.monotonic()
            if left <= 0:
                raise BcError("no video from the NVR yet")
            async with self.cond:
                try:
                    await asyncio.wait_for(self.cond.wait(), min(left, 1.0))
                except asyncio.TimeoutError:
                    pass
        return self.muxer.init_segment()

    async def close(self, why: str = "") -> None:
        if self._closed:
            return
        self._closed = True
        if self._chain_task is not None and not self._chain_task.done():
            self._chain_task.cancel()
        async with self._lock:
            await self._stop_session()
            if self._client is not None:
                await self._client.close()
                self._client = None
        if self.state != "error":
            self.state = "cancelled"
        if why:
            _LOGGER.info("Closed the NVR replay of %s after %d parts: %s", self.name, self.sent, why)
        await self.notify()
