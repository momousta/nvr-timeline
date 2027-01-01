"""A camera that no recorder records is recorded here, around the clock, for as many days as the options say (`record_days`). It slides,
plays and downloads like the recorder's then.

On disk: r/<camera>/<start, epoch ms>.mp4, a new one every hour: an ordinary, fragmented MP4 of what the camera sends. Nothing is encoded
anew. Every group of pictures is a fragment, written at once when it is whole. So whatever happens costs a few seconds at most, the file
that is being written plays too, and a player gets the fragments as they are.
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import logging
import math
import re
import shutil
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable

import av

from discover import Camera
from fmp4mux import AAC_FRAME, VIDEO_TIMESCALE, AdtsConfig, AudioSample, Muxer, VideoSample, asc_config, fragment_tracks, head_muxer, sample_data
from reolink import Recording, pick_recording
from sheets import DAY
from streams import told
from taps import OURS

_LOGGER = logging.getLogger("nvr_timeline.tapes")
NAME = re.compile(r"([a-z0-9_]{1,40})\.(\d{10,14})")
CODECS = {"h264": "H264", "hevc": "H265"}
HOUR_S = 3600
OPEN_S, QUIET_S = 25.0, 12.0
RETRY_S = (2, 4, 8, 15, 30)
SEGMENT_MS = 2000  # a player gets at least this much at once
DRIFT = 2e-4  # a camera's clock may run this much faster or slower than ours
JUMP_S, BACK_S = 10.0, 1.0  # a packet that much ahead of the newest one and not by the clock, or from so long before it: the stream began anew
BEHIND_S = 20.0  # only for so long they may come later than that: some cameras stand still for 10 s, and then what was on its way comes first
HOLE_S = 5.0  # between two pictures: there the file ends. The next ones may build on some that never came, and a player takes such a pause for a failure
SLACK_S = 0.06  # sound this far off is where it belongs
LATE_S = 1.0  # so much later than its picture a piece of it may come: what is missing longer is silence
TIDY_S = 600.0
FORGOTTEN_DAYS = 7  # so long the recordings of a camera stay that isn't recorded any more
LEAST_FREE = 5_000_000_000  # bytes that stay free on Home Assistant's disk: before that, the oldest go early


class Anew(Exception):
    """The times of a stream began anew: go2rtc had to call the camera again."""


class Clock:
    """When the packets of a track were sent: the one with the least delay tells."""

    def __init__(self) -> None:
        self._zero = math.inf  # when the track's time 0 was
        self._last, self._newest, self._right = 0.0, -math.inf, 0.0  # right: when one last came in time

    def at(self, t: float, now: float) -> float:
        """`t`: a packet's time in the track (s), `now`: when it came. -> when it was sent (epoch s)"""
        zero = now - t
        late = zero - self._zero if self._zero != math.inf else 0.0
        if t < self._newest - BACK_S or abs(late) > JUMP_S and t > self._newest + JUMP_S:
            raise Anew
        if abs(late) <= JUMP_S:
            self._right = now
        elif late < 0 or now - self._right > BEHIND_S:  # it follows the one before, but its clock is wrong, or we can't keep up
            raise ConnectionError("what it sends comes at the wrong time")
        self._zero, self._last, self._newest = min(zero, self._zero + DRIFT * (now - self._last)), now, max(t, self._newest)
        return self._zero + t


def silence(sound: AdtsConfig) -> bytes:
    """A piece of this AAC in which nothing is heard, or b"" when there is no way to make one."""
    try:
        ctx, piece = av.CodecContext.create("aac", "w"), b""
        ctx.sample_rate, ctx.layout, ctx.format = sound.rate, {1: "mono", 2: "stereo"}[sound.channels], "fltp"
        for n in range(4):
            f = av.AudioFrame(format="fltp", layout=ctx.layout, samples=AAC_FRAME)
            for plane in f.planes:
                plane.update(bytes(plane.buffer_size))
            f.sample_rate, f.pts = sound.rate, n * AAC_FRAME
            for p in ctx.encode(f):
                piece = bytes(p)
        return piece
    except (KeyError, ValueError, av.error.FFmpegError):
        return b""


class Writer:
    """The frames of one camera, as they come, into its files. A stream that says it has sound gets a track of it without a hole, silent where
    nothing came: a player waits for ever at a picture whose sound is missing."""

    def __init__(self, folder: Path, codec: str, sound: AdtsConfig | None, params: dict[int, bytes]) -> None:
        self.folder, self.codec, self._sound, self._params = folder, codec, sound, params
        self.last = 0.0  # when something was written
        self._file: BinaryIO | None = None
        self._muxer: Muxer | None = None
        self._start = self._zero = 0.0  # when this file began: by the clock, and in the track
        self._pictures: list[tuple[int, bool, bytes]] = []  # the group that is coming in: (90 kHz from the file's start, key, data)
        self._pieces: list[AudioSample] = []
        self._seen = (0.0, 0.0)  # the last picture: its time in the file (s), and when that was
        self._silence = silence(sound) if sound else b""
        self._next = 0  # where the next piece of sound goes
        self._n = 0

    def picture(self, t: float, at: float, key: bool, annexb: bytes) -> None:
        """`t`: its time in the track (s), `at`: when that was (epoch s)."""
        data, params = sample_data(self.codec, annexb)
        dts = round((t - self._zero) * VIDEO_TIMESCALE)
        if key:
            changed = any(self._params.get(k) != v for k, v in params.items())  # another size, for example
            self._params = {**self._params, **params}
            self._write(dts)
            if self._file is None or changed or at // HOUR_S != self._start // HOUR_S:
                self._begin(t, at)
                dts = 0
        if self._file is None or not data:
            return  # nothing to see before the first whole picture
        if self._pictures:
            dts = max(dts, self._pictures[-1][0] + 1)
        self._pictures.append((dts, key, data))
        self._seen = (dts / VIDEO_TIMESCALE, at)

    def sound(self, at: float, aac: bytes) -> None:
        """The pieces follow each other. Once they are off (one was lost, or their clock isn't the picture's), silence fills in, or one is left out."""
        if self._file is None or self._sound is None:
            return
        off = round((self._seen[0] + at - self._seen[1]) * self._sound.rate) - self._next
        slack = max(AAC_FRAME, SLACK_S * self._sound.rate)
        if off < -slack:
            return
        if off > slack:
            self._quiet(off // AAC_FRAME)
        self._hear(aac)

    def _hear(self, aac: bytes) -> None:
        self._pieces.append(AudioSample(self._next, aac))
        self._next += AAC_FRAME

    def _quiet(self, pieces: int) -> None:
        for _ in range(pieces):
            if self._silence:
                self._hear(self._silence)
            else:
                self._next += AAC_FRAME

    def _begin(self, t: float, at: float) -> None:
        self.close()
        self._muxer = Muxer(self.codec, self._params, self._sound)
        self.folder.mkdir(parents=True, exist_ok=True)
        self._start, self._zero, self._next, self._n = at, t, 0, 0
        self._file = open(self.folder / f"{round(at * 1000)}.mp4", "xb")
        self._put(self._muxer.init_segment())

    def _write(self, end: int) -> None:
        """The group that came in is whole. `end`: where the next one begins."""
        if not self._pictures:
            return
        ends = [dts for dts, _, _ in self._pictures[1:]] + [end]
        video = [VideoSample(dts, max(1, to - dts), key, data) for (dts, key, data), to in zip(self._pictures, ends, strict=True)]
        if self._sound:
            self._quiet(int((end / VIDEO_TIMESCALE - LATE_S) * self._sound.rate - self._next) // AAC_FRAME)
        pieces, self._pictures, self._pieces = self._pieces, [], []
        self._n += 1
        self._put(self._muxer.fragment(self._n, video, pieces))
        self.last = time.time()

    def _put(self, data: bytes) -> None:
        self._file.write(data)
        self._file.flush()

    def close(self) -> None:
        if self._file is None:
            return
        try:
            self._write(self._pictures[-1][0] + VIDEO_TIMESCALE // 15 if self._pictures else 0)
        finally:
            file, self._file = self._file, None
            file.close()


class Recorder(threading.Thread):
    """Records one camera for as long as it is there."""

    def __init__(self, cam: Camera, url: str, folder: Path) -> None:
        super().__init__(name=f"tape-{cam.id}", daemon=True)
        self.cam, self.url, self.folder = cam, url, folder
        self.writer: Writer | None = None
        self._over = threading.Event()

    def stop(self) -> None:
        self._over.set()

    def run(self) -> None:
        failures = 0
        while not self._over.is_set():
            began = time.monotonic()
            try:
                self._record()
            except Exception as err:  # noqa: BLE001  (av raises many kinds, and a disk may be full: it goes on when it can)
                failures = 1 if time.monotonic() - began > 120 else failures + 1
                level = logging.WARNING if failures in (3, 20) else logging.INFO if failures == 1 else logging.DEBUG
                _LOGGER.log(level, "%s isn't being recorded: %s. Trying again", self.cam.name, told(err))
            self._over.wait(RETRY_S[min(failures, len(RETRY_S)) - 1] if failures else 0)

    def _record(self) -> None:
        options = {"rtsp_transport": "tcp", "user_agent": OURS, "analyzeduration": "1000000", "probesize": "1000000"}
        with av.open(self.url, options=options, timeout=(OPEN_S, QUIET_S)) as src:
            video = src.streams.video[0]
            sound = next((s for s in src.streams.audio if s.codec_context.name == "aac"), None)
            codec = CODECS.get(video.codec_context.name)
            if codec is None:
                raise ValueError(f"its video is {video.codec_context.name}, not H.264 or H.265")
            config = asc_config(sound.codec_context.extradata or b"") if sound else None
            writer = self.writer = Writer(self.folder, codec, config, sample_data(codec, video.codec_context.extradata or b"")[1])
            clocks, shown, back, pictured = {s.index: Clock() for s in (video, sound) if s}, -math.inf, 0, time.time()
            _LOGGER.info("%s is being recorded%s", self.cam.name, "" if config else ", without sound")
            try:
                for p in src.demux():
                    if self._over.is_set():
                        return
                    if not p.size or p.pts is None or p.stream.index not in clocks:
                        continue
                    t = float((p.pts if p.dts is None else p.dts) * p.time_base)
                    try:
                        at = clocks[p.stream.index].at(t, now := time.time())
                    except Anew:  # a new file begins with the next whole picture, over the same connection
                        _LOGGER.info("%s: its stream began anew", self.cam.name)
                        writer.close()
                        clocks, shown, back = {i: Clock() for i in clocks}, -math.inf, 0
                        at = clocks[p.stream.index].at(t, now)
                    if p.stream.index == video.index:
                        back = (0 if p.is_keyframe else back) + (p.pts < shown)  # (now and then a clock takes a small step back)
                        if back > 3:
                            raise ValueError("its video has B-frames, which can't be stored here. Perhaps the camera's settings have a profile without them (Baseline)")
                        if (p.pts - shown) * p.time_base > HOLE_S:
                            writer.close()
                        shown, pictured = p.pts, now
                        writer.picture(t, at, bool(p.is_keyframe), bytes(p))
                    elif now - pictured > 2 * QUIET_S:  # (after a break the sound may be there first.) It came back with another kind of video, for
                        raise ConnectionError("only its sound comes")  # example: only a new connection gets that
                    else:
                        writer.sound(at, bytes(p))
            finally:
                writer.close()
        raise ConnectionError("the stream ended")


@dataclass(frozen=True)
class Part:
    """A fragment: a group of pictures and its sound."""

    start: int  # ms from the file's start
    end: int
    at: int  # where it is in the file
    size: int


class Tape:
    """One file, and what is in it."""

    def __init__(self, path: Path, camera: str) -> None:
        self.path, self.camera, self.start_ms = path, camera, int(path.stem)
        self.name = f"{camera}.{self.start_ms}"
        self.parts: list[Part] = []
        self.head = b""
        self.muxer: Muxer | None = None  # like the one that wrote it
        self._size = 0
        self._lock = threading.Lock()

    def recording(self) -> Recording | None:
        """As the recorder would list it, with what has come until now. None: there is nothing in it."""
        with self._lock, contextlib.suppress(OSError, ValueError, IndexError, struct.error):  # (a disk may hold anything after a power cut)
            size = self.path.stat().st_size
            if size > self._size:
                with open(self.path, "rb") as f:
                    self._look(f, size)
                self._size = size
        return Recording(self.name, self.camera, "sub", self.start_ms, self.start_ms + self.parts[-1].end, self._size) if self.parts else None

    def _look(self, f: BinaryIO, size: int) -> None:
        if not self.head:
            n = 0
            for _ in ("ftyp", "moov"):
                f.seek(n)
                n += int.from_bytes(f.read(4), "big")
            if not 8 < n <= size:
                return
            f.seek(0)
            self.head = f.read(n)
            self.muxer = head_muxer(self.head)
        at = self.parts[-1].at + self.parts[-1].size if self.parts else len(self.head)
        while part := _part(f, at, size):
            self.parts.append(part)
            at += part.size

    def read(self, start: int, end: int | None) -> bytes:
        """The fragments that begin in [start, end) ms, as they are."""
        parts = [p for p in self.parts if start <= p.start and (end is None or p.start < end)]
        if not parts:
            return b""
        with open(self.path, "rb") as f:
            f.seek(parts[0].at)
            return f.read(parts[-1].at + parts[-1].size - parts[0].at)


def _part(f: BinaryIO, at: int, size: int) -> Part | None:
    """The fragment that begins there, or None: it isn't whole yet, or was cut off."""
    f.seek(at)
    head = f.read(8)
    n = int.from_bytes(head[:4], "big")
    if head[4:] != b"moof" or at + n + 8 > size:
        return None
    moof = head + f.read(n - 8)
    whole = n + int.from_bytes(f.read(4), "big")
    if at + whole > size:
        return None
    begins, _, samples = fragment_tracks(moof)[0]
    return Part(begins * 1000 // VIDEO_TIMESCALE, (begins + sum(s[0] for s in samples)) * 1000 // VIDEO_TIMESCALE, at, whole)


class TapeJob:
    """A tape that somebody plays: what play.Players and the server ask of a recording. Nothing has to be fetched, it is all here."""

    state, error, seeks, active = "idle", "", 0, True
    max_bytes, grid_s = 0, 1.0

    def __init__(self, rec: Recording, tape: Tape) -> None:
        self.rec, self.tape, self.name, self.muxer = rec, tape, rec.name, tape.muxer
        self.clients: dict[str, float] = {}
        self.last_access = time.monotonic()
        self.demand_ms = 0

    def touch(self, client: str | None) -> None:
        self.last_access = time.monotonic()
        if client:
            self.clients[client] = self.last_access

    def update(self, rec: Recording) -> None:
        self.rec = rec
        self.tape.recording()  # (it may be another Tape of the same file by now: tidy())

    async def want(self, at_ms: int) -> None:
        self.demand_ms = at_ms

    def trim(self) -> None:
        pass

    def status(self, target_s: float | None = None) -> dict:
        rec, muxer = self.rec, self.muxer  # (the page goes on a second after the end that it is told: between the recorder's files is a gap, here none)
        out = {
            "name": self.name, "engine": "tape", "channel": rec.channel, "stream": rec.stream, "state": self.state, "error": "",
            "file_start_ms": rec.start_ms, "file_end_ms": rec.end_ms - 1000, "duration_s": round(rec.duration_s, 3), "available_s": round(rec.duration_s, 3),
            "bytes": rec.size, "seeks": 0, "rate_bps": 0, "codecs": muxer.codecs, "width": muxer.width, "height": muxer.height,
        }  # fmt: skip
        return out if target_s is None else {**out, "target_s": round(target_s, 3), "ready": True, "progress": 1.0, "eta_s": 0.0}

    def plan(self) -> list[tuple[str, float]]:
        """The playlist's segments: (name, seconds). Each ends where the next one begins, whatever the camera's groups of pictures are."""
        out, begins, end = [], None, self.rec.end_ms - self.rec.start_ms
        for p in self.tape.parts:
            begins = p.start if begins is None else begins
            if p.end - begins >= SEGMENT_MS or p.end >= end:
                out.append((f"t{begins}-{p.end}.m4s", max(0.001, (p.end - begins) / 1000)))
                begins = None
            if p.end >= end:
                break
        return out

    async def init_segment(self, _timeout: float = 0) -> bytes:
        return self.tape.head

    async def ensure(self, start: int, end: int | None) -> list[bytes]:
        try:
            data = await asyncio.to_thread(self.tape.read, start, end)
        except OSError:  # deleted meanwhile
            data = b""
        return [data] if data else []

    def segment(self, parts: list[bytes], _sequence: int) -> bytes:
        return b"".join(parts)

    async def close(self, _why: str = "") -> None:
        pass


class Tapes:
    """`url(name, what)`: where a stream is read, by what this app calls it (streams.py)."""

    def __init__(self, root: Path, url: Callable[[str, str], str]) -> None:
        self.root, self._url = root, url
        self.recorders: dict[str, Recorder] = {}
        self._days: dict[str, int] = {}
        self._known = False  # the cameras are
        self._tapes: dict[Path, Tape] = {}
        self._first: dict[str, int] = {}

    def use(self, cameras: list[Camera]) -> None:
        """These are the cameras now."""
        cams = {c.id: c for c in cameras if c.record_days}
        self._days, self._known = {cid: c.record_days for cid, c in cams.items()}, True
        for cid in [i for i, r in self.recorders.items() if i not in cams or cams[i].record != r.cam.record]:
            self.recorders.pop(cid).stop()
        for cid, cam in cams.items():
            if cid not in self.recorders:
                self.recorders[cid] = Recorder(cam, self._url(cam.tap, "video&audio=aac"), self.root / cid)
                self.recorders[cid].start()

    def close(self) -> None:
        """(Not for the event loop.)"""
        for r in self.recorders.values():
            r.stop()
        for r in self.recorders.values():
            r.join(5)

    # ── what there is ──
    def _of(self, camera: str) -> list[Tape]:
        """Its tapes, in order."""
        paths = sorted((p for p in (self.root / camera).glob("*.mp4") if p.stem.isdecimal()), key=lambda p: int(p.stem))
        return [self._tapes.get(p) or self._tapes.setdefault(p, Tape(p, camera)) for p in paths]

    def find(self, camera: str, t_ms: int) -> Recording | None:
        """The one to play for a moment, chosen as the recorder's are. (Not for the event loop, like the next two.)"""
        tapes = self._of(camera)
        i = bisect.bisect_right([t.start_ms for t in tapes], t_ms)
        return pick_recording([r for t in tapes[max(0, i - 1) : i + 1] if (r := t.recording())], t_ms)

    def named(self, name: str) -> Recording | None:
        m = NAME.fullmatch(name)
        tape = next((t for t in self._of(m[1]) if t.name == name), None) if m and m[1] in self._days else None
        return tape.recording() if tape else None

    def parts(self, camera: str, from_ms: int, to_ms: int) -> list[tuple[Tape, Part]]:
        """What holds a stretch, in order."""
        tapes = self._of(camera)
        starts = [t.start_ms for t in tapes]  # (only those that are in question are read)
        tapes = [t for t in tapes[max(0, bisect.bisect_right(starts, from_ms) - 1) : bisect.bisect_left(starts, to_ms)] if t.recording()]
        return [(t, p) for t in tapes for p in t.parts if t.start_ms + p.end > from_ms and t.start_ms + p.start < to_ms]

    def job(self, rec: Recording) -> TapeJob:
        path = self.root / rec.channel / f"{rec.start_ms}.mp4"
        tape = self._tapes.get(path) or Tape(path, rec.channel)
        tape.recording()
        return TapeJob(rec, tape)

    def since(self) -> dict[str, int]:
        """When the recordings of each camera begin (ms)."""
        for cid in self._days.keys() - self._first.keys():
            if tapes := self._of(cid):
                self._first[cid] = tapes[0].start_ms
        return {cid: self._first[cid] for cid in self._days if cid in self._first}

    def health(self) -> dict[str, int | None]:
        """Of each camera: how many seconds ago something of it was written."""
        return {cid: round(time.time() - r.writer.last) if r.writer and r.writer.last else None for cid, r in self.recorders.items()}

    # ── and for how long ──
    async def run(self) -> None:
        while True:
            if self._known:  # (before that, every camera would look like one that isn't recorded any more)
                try:
                    await asyncio.to_thread(self.tidy)
                except OSError as err:
                    _LOGGER.error("The disk: %s", err)
            await asyncio.sleep(TIDY_S if self._known else 5)

    def tidy(self) -> None:
        """Deletes what is older than its camera's days, and the oldest before that when the disk is nearly full."""
        now, left = time.time(), []
        for folder in [*self.root.glob("*")]:
            days = self._days.get(folder.name, FORGOTTEN_DAYS)
            for p in [*folder.glob("*.mp4")]:
                at = p.stat().st_mtime
                if at < now - days * DAY:
                    p.unlink(missing_ok=True)
                else:
                    left.append((at, p))
            with contextlib.suppress(OSError):
                folder.rmdir()  # (only an empty one goes)
        early = 0
        for at, p in sorted(left):
            if at > now - HOUR_S or shutil.disk_usage(self.root).free >= LEAST_FREE:
                break
            p.unlink(missing_ok=True)
            early += 1
        if early:
            _LOGGER.warning("The disk is nearly full: %d hours of recordings were deleted early", early)
        self._first, self._tapes = {}, {}  # (what is in them is read again when somebody asks, or it would all stay in memory)
