"""The live view of a camera from the user's own go2rtc is recorded while somebody watches it, as Ring's own app did it. (The recorder's
cameras need nothing of the kind: they are recorded around the clock. Those of Home Assistant's are filmed by keeper.py.)

go2rtc knows who is watching. It is asked every second; once a screen takes the camera's video (a phone, a TV, a small picture on a
dashboard), a recorder joins the same session as one more reader. So the camera does nothing extra, the video is what the viewer saw,
and it begins with the first picture: a viewer is listed about 2.5 s before a Ring camera has woken up. When the last screen is gone,
the recorder leaves too and the camera goes back to sleep.

The video is made while it comes in, so it is on the time track a few seconds after the view was closed: H.264 with sound, with the date,
the time and the camera's name on it as the Reolinks write theirs. keeper.py puts it with the others.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import math
import os
import re
import threading
import time
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Callable

import av
import av.filter
from av.video.frame import PictureType
from PIL import Image, ImageDraw, ImageFont

from discover import Camera
from streams import Own, told

_LOGGER = logging.getLogger("nvr_timeline.views")
FONT = os.environ.get("NT_FONT", "/usr/share/fonts/dejavu/DejaVuSansMono-Bold.ttf")
OURS = "nvr-timeline"  # this add-on's readers in go2rtc's list
GLANCES = {"keyframe", "mjpeg", "jpeg"}  # one still, for an alert: nobody is watching
ASK_S = 1.0
AWAKE_S, ASK_AWAKE_S = 30.0, 0.25  # that long after a view the camera answers within a second: then it is asked more often
WATCHED_S = 0.5  # and this often during a recording: whether they are still there
CONNECT_S = 3.0  # a viewer is connected by then, or has left
GONE_S = 1.5  # nobody for this long: the view is over. A page that starts its stream anew is back within a second
OPEN_S = 9.0
STALL_S = 5.0  # no picture for so long: leave. A page starts its stream anew after 9 s, and must not get this dead session back
QUIET_S = 6.5  # a reader that gets nothing for this long looks whether it is still wanted: just after the recorder has decided. (Not
# sooner: when a packet is lost, the others wait 2 to 4 s for it, and each time limit makes the parser begin anew.)
ORDER_S = 1.0  # packets wait this long for others that were overtaken on the air
SOUND_S = 3.0  # and the picture this long for the first sound: a video can't be given any later on
JUMP_S, LATE_S = 10.0, 60.0  # a packet that much ahead of its time, or behind it: the camera's clock began anew,
BACK_S = 5.0  # as it did when a packet is from so long before the newest: none is on its way for that long
SHORTEST_S = 2.0 + GONE_S  # (it goes on for so long after the viewer has left)
LONGEST_S = 3600.0  # a view that is open for longer has been forgotten: that is no reason to fill the disk
AWAY_S = 60.0  # nobody for this long: the next view is a new one
KEY_S = 5  # a picture to jump to, and for the timeline, every so many seconds
TB = Fraction(1, 90000)
RATE = 48000
SLACK = RATE * 3 // 100  # sound this far off (s x RATE) is where it belongs


def watched(stream: dict, listed: dict[int, float], now: float) -> str | None:
    """The video codec that a screen takes of a go2rtc stream (its /api/streams entry), or None: nobody watches. Somebody
    who only takes the sound doesn't watch.

    A viewer who leaves before the connection was there stays on go2rtc's list for half a minute. `listed` keeps since when
    one without a connection has been on it."""
    for c in stream.get("consumers") or []:
        if c.get("user_agent") == OURS or c.get("format_name") in GLANCES:
            continue
        if c.get("format_name") == "webrtc" and not c.get("remote_addr") and now - listed.setdefault(c.get("id"), now) > CONNECT_S:
            continue
        for s in c.get("senders") or []:
            codec = s.get("codec") or {}
            if codec.get("codec_type") == "video":
                return {"hevc": "h265"}.get(codec.get("codec_name"), codec.get("codec_name") or "")
    return None


def received(stream: dict) -> dict:
    """A go2rtc stream's sessions: {id: how many packets of video it has received}. While this stays the same, nothing comes."""
    return {p.get("id"): sum(r.get("packets") or 0 for r in p.get("receivers") or [] if (r.get("codec") or {}).get("codec_type") == "video")
            for p in stream.get("producers") or []}


class Track:
    """The picture or the sound of a session: its packets in the order they were sent, and when that was."""

    def __init__(self, stream) -> None:
        """stream: anything with a time_base and a codec_context."""
        self.stream = stream
        self.zero = math.inf  # when its time 0 was, by the clock: the packet with the least delay tells
        self._heap: list = []
        self._n = itertools.count()
        self._newest = self._done = -math.inf

    def put(self, p, now: float, keep: bool = True) -> bool:
        """False: this packet is from another session."""
        if p.pts is None:  # the very first picture, and the first one after a pause (the reader's time limit resets its parser)
            p.pts = p.dts = 0 if self.zero == math.inf else self._newest + 1
        zero = now - float(p.pts * p.time_base)
        if self.zero != math.inf and not -JUMP_S < zero - self.zero < LATE_S or p.pts < self._newest - BACK_S / p.time_base:
            return False
        self.zero = min(self.zero, zero)
        self._newest = max(self._newest, p.pts)
        if keep:
            heapq.heappush(self._heap, (p.pts, next(self._n), p))
        return True

    @property
    def waiting(self) -> float:
        """How many seconds are waiting."""
        return float((self._newest - self._heap[0][0]) * self.stream.time_base) if self._heap else 0.0

    def due(self, wait: float):
        """Those that nothing older can come before any more (after `wait` s)."""
        while self._heap and self._heap[0][0] <= self._newest - wait / self.stream.time_base:
            pts, _, p = heapq.heappop(self._heap)
            if pts > self._done:
                self._done = pts
                yield p


def clock_text(second: float) -> str:
    """As the Reolinks write it: "11/25/2026 07:52:20 pm WED"."""
    d = datetime.fromtimestamp(second)
    return f"{d:%m/%d/%Y %I:%M:%S} {'am' if d.hour < 12 else 'pm'} {f'{d:%a}'.upper()}"


class Stamp:
    """The date and time (top left) and the camera's name (bottom right), as small pictures to lay over the video."""

    def __init__(self, name: str, width: int, height: int) -> None:
        size = max(11, round(height / 45))  # (the Reolinks' text is about 1/50 of the height)
        self._outline, margin = max(1, round(size / 16)), max(2, round(size / 3))
        self._font = ImageFont.truetype(FONT, size)
        self._box = self._font.getbbox("0123456789/:apmMTWFSUNEDHRI")  # every clock is as large as this is high
        self.name = self._picture(name, self._font.getbbox(name))
        self.at = margin - self._outline
        self.name_at = (width - self.name.width - self.at, height - self.name.height - self.at)

    def clock(self, second: int) -> av.VideoFrame:
        text = clock_text(second)
        left, top, _, bottom = self._box
        return self._picture(text, (left, top, left + math.ceil(self._font.getlength(text)), bottom))

    def _picture(self, text: str, box: tuple) -> av.VideoFrame:
        o = self._outline
        left, top, right, bottom = (math.floor(box[0]), math.floor(box[1]), math.ceil(box[2]), math.ceil(box[3]))
        img = Image.new("RGBA", (right - left + 2 * o, bottom - top + 2 * o))
        ImageDraw.Draw(img).text((o - left, o - top), text, font=self._font, fill="white", stroke_width=o, stroke_fill=(0, 0, 0, 217))
        frame = av.VideoFrame(img.width, img.height, "rgba")  # (from_image would drop the transparency)
        plane, row, data = frame.planes[0], img.width * 4, img.tobytes()
        plane.update(b"".join(data[y * row:(y + 1) * row].ljust(plane.line_size, b"\0") for y in range(img.height)))
        return frame


class Film:
    """A normal video of the packets it is given: H.264 and AAC, dated. It begins with the first picture that can be shown, and
    is written in pieces that survive a crash (`keep`)."""

    def __init__(self, folder: Path, cam: Camera, video, sound, zero: float, lag: float = 0.0) -> None:
        """video, sound: the streams (sound may be None). `zero`: when the video's time 0 was, by the clock. `lag`: how much later
        the sound's time 0 was (s)."""
        self._folder, self._cam, self._video, self._sound, self._zero, self._lag = folder, cam, video, sound, zero, lag
        self.part: Path | None = None  # its file
        self.start: float | None = None  # when its first picture was taken
        self.seconds = 0.0  # of video written
        self.heard = 0 if sound else None  # samples of sound written; None: there is none
        self._graph = self._shape = None
        self._second = self._last = -1
        self._key = -math.inf

    def _open(self, at: float, f: av.VideoFrame) -> None:
        """at: this first picture's time in the stream."""
        self._first, self.start = at, self._zero + at
        self.part = self._folder / f"{self._cam.id}_{round(self.start * 1000)}.part"
        self._out = av.open(str(self.part), "w", format="mp4", options={"movflags": "frag_keyframe+empty_moov+default_base_moof", "flush_packets": "1"})
        w, h = self._size = (f.width // 2 * 2, f.height // 2 * 2)
        self._v = self._out.add_stream("libx264", rate=15)
        ctx = self._v.codec_context
        ctx.width, ctx.height, ctx.pix_fmt, ctx.time_base, ctx.thread_count = w, h, "yuv420p", TB, 2
        # 0.6 of a core on this box, 2.5 times as fast as it comes in; "veryfast", for a third of the size less, only just kept up.
        ctx.options = {"preset": "ultrafast", "crf": "28", "forced-idr": "1"}
        for k in ("color_range", "colorspace", "color_primaries", "color_trc"):
            setattr(ctx, k, getattr(f, k))
        if self._sound:
            self._a = self._out.add_stream("aac", rate=RATE)
            self._a.codec_context.layout, self._a.codec_context.bit_rate = "mono", 64000
            self._mono = av.AudioResampler(format="fltp", layout="mono", rate=RATE)
        try:
            self._stamp = Stamp(self._cam.name, w, h)
        except Exception as err:  # the recording matters more than the date on it
            _LOGGER.warning("no date and time on the live view: %s", err)
            self._stamp = None

    @staticmethod
    def _decoded(stream, packet) -> list:
        """(seconds in the stream, frame) of each; `packet` None: what the decoder still holds."""
        try:
            return [(float(f.pts * stream.time_base), f) for f in stream.codec_context.decode(packet) if f.pts is not None]
        except av.error.FFmpegError:
            return []  # lost on the air: it goes on with the next one

    # ── the pictures ──

    def picture(self, packet) -> None:
        for at, f in self._decoded(self._video, packet):
            if not self.part:
                if damaged(f):
                    continue
                self._open(at, f)
            self._show(f, at - self._first)

    def _show(self, f: av.VideoFrame, at: float) -> None:
        pts = round(at / TB)
        if at < 0 or pts <= self._last:
            return
        self._last = pts
        if (f.width, f.height, f.format.name) != self._shape:
            self._reshape(f)
        for second in range(max(self._second + 1, math.floor(self.start + at)), math.floor(self.start + at) + 2):
            if self._clock:  # one second ahead: the filter waits until it knows the text's end
                c = self._stamp.clock(second)
                c.pts, c.time_base = max(0, round((second - self.start) / TB)), TB
                self._clock.push(c)
            self._second = second
        f.pts, f.time_base = pts, TB
        self.seconds = at
        self._source.push(f)
        self._encode()

    def _reshape(self, f: av.VideoFrame) -> None:
        """The first picture, or the camera changed its size on the way: then scaled to what the video began with."""
        if self._graph:
            self._flush_pictures()
        self._shape = (f.width, f.height, f.format.name)
        w, h = self._size
        g = self._graph = av.filter.Graph()
        self._source = g.add_buffer(width=f.width, height=f.height, format=f.format, time_base=TB)
        last = g.add("scale", f"{w}:{h}")
        self._source.link_to(last)
        self._clock = None
        if self._stamp:
            self._second = math.floor(self.start + self._last * TB) - 1
            clock = self._stamp.clock(self._second)
            self._clock = g.add_buffer(width=clock.width, height=clock.height, format="rgba", time_base=TB)
            name = g.add_buffer(width=self._stamp.name.width, height=self._stamp.name.height, format="rgba", time_base=TB)
            for src, (x, y) in ((self._clock, (self._stamp.at,) * 2), (name, self._stamp.name_at)):
                over = g.add("overlay", f"x={x}:y={y}")
                last.link_to(over, 0, 0)
                src.link_to(over, 0, 1)
                last = over
        end = g.add("format", "yuv420p")
        self._sink = g.add("buffersink")
        last.link_to(end)
        end.link_to(self._sink)
        g.configure()
        if self._stamp:
            self._stamp.name.pts, self._stamp.name.time_base = 0, TB
            name.push(self._stamp.name)
            name.push(None)

    def _encode(self) -> None:
        for f in _pull(self._sink):
            at = float(f.pts * f.time_base)
            if at > self.seconds + 0.001:
                continue  # not a picture of the camera's: the last one again, with the next second's clock
            f.pict_type = PictureType.NONE  # not what it was in the camera's video
            if at >= self._key + KEY_S:
                self._key, f.pict_type = at, PictureType.I
            self._out.mux(self._v.encode(f))

    def _flush_pictures(self) -> None:
        for source in filter(None, (self._source, self._clock)):
            source.push(None)
        self._encode()

    # ── the sound ──

    def sound(self, packet) -> None:
        for at, f in self._decoded(self._sound, packet):
            if not self.part:
                continue
            at = round((at + self._lag - self._first) * RATE)
            if at < self.heard - SLACK:
                continue  # from before the first picture, or too late
            if at > self.heard + SLACK:  # lost pieces become silence, or the sound would run ahead of the picture from here on
                self._silence(at - self.heard)
            f.pts = None
            self._hear(self._mono.resample(f))

    def _silence(self, samples: int) -> None:
        while samples > 0:
            f = av.AudioFrame(format="fltp", layout="mono", samples=min(samples, RATE))
            f.planes[0].update(bytes(f.planes[0].buffer_size))
            self._hear([f])
            samples -= f.samples

    def _hear(self, frames: list) -> None:
        for f in frames:
            f.sample_rate, f.pts, f.time_base = RATE, self.heard, Fraction(1, RATE)
            self.heard += f.samples
            self._out.mux(self._a.encode(f))

    # ──

    def close(self) -> None:
        self.picture(None)
        if not self.part:
            return
        self._flush_pictures()
        self._out.mux(self._v.encode(None))
        if self.heard:
            self._hear(self._mono.resample(None))
            self._out.mux(self._a.encode(None))
        self._out.close()


def damaged(f: av.VideoFrame) -> bool:
    """A picture that didn't come whole: the rest of it is green (0, 0, 0), a colour that doesn't exist."""
    u, v = f.planes[1:3]
    seen = [a < 6 and b < 6 for y in range(0, u.height * u.line_size, 8 * u.line_size)
            for a, b in zip(memoryview(u)[y:y + u.width:8], memoryview(v)[y:y + u.width:8])]
    return sum(seen) > len(seen) / 50


def _pull(sink):
    while True:
        try:
            yield sink.pull()
        except (av.error.BlockingIOError, av.error.EOFError):
            return


def keep(part: Path) -> tuple[Path, float] | None:
    """The finished file, its index at the front, so it plays at once and can be jumped in, and how long it is (s). None: there was
    next to nothing on it. Also for a part that was cut off: what is there is kept."""
    tmp, seconds = part.with_suffix(".tmp"), 0.0
    try:
        with av.open(str(part)) as src, av.open(str(tmp), "w", format="mp4", options={"movflags": "+faststart"}) as out:
            to = {s.index: out.add_stream_from_template(s) for s in src.streams}
            for p in _until_it_breaks(src.demux()):
                if p.dts is not None and not p.is_corrupt:
                    if p.stream.type == "video":
                        seconds = max(seconds, float(p.pts * p.time_base))
                    p.stream = to[p.stream.index]
                    out.mux(p)
    except Exception:  # a full disk, say
        tmp.unlink(missing_ok=True)
        raise
    part.unlink()
    if seconds < SHORTEST_S:
        tmp.unlink()
        return None
    final = part.with_suffix(".mp4")
    os.replace(tmp, final)
    return final, seconds


def _until_it_breaks(packets):
    while True:
        try:
            yield next(packets)
        except (StopIteration, av.error.FFmpegError):
            return


class Take:
    """One recording: works out when what arrives was sent, and makes the film of it."""

    def __init__(self, folder: Path, cam: Camera) -> None:
        self.folder, self.cam = folder, cam
        self.video: Track | None = None
        self.sound: Track | None = None
        self.film: Film | None = None
        self._begun = False

    def put(self, kind: str, stream, p, now: float) -> bool:
        """A packet of the "video" or the "sound". False: go2rtc had to connect to the camera again, so this session is over."""
        if kind == "sound" and self.film and self.film.heard is None:
            return True  # it came too late to be in this video
        track = getattr(self, kind)
        if not track:
            track = Track(stream)
            setattr(self, kind, track)
        if kind == "video":
            self._begun = self._begun or p.is_keyframe  # joined in the middle: nothing to see before the next whole picture
        if not track.put(p, now, kind == "sound" or self._begun):
            return False
        if not self.film and self.video and self.video.waiting >= (ORDER_S if self.sound else SOUND_S):
            self._begin()
        if self.film:
            self._feed(ORDER_S)
        return True

    def _begin(self) -> None:
        self.film = Film(self.folder, self.cam, self.video.stream, self.sound and self.sound.stream, self.video.zero,
                         self.sound.zero - self.video.zero if self.sound else 0.0)

    def _feed(self, wait: float) -> None:
        for p in self.video.due(wait):
            self.film.picture(p)
        if self.film.heard is not None:
            for p in self.sound.due(wait):
                self.film.sound(p)

    def end(self) -> Path | None:
        """Closes the film; the streams aren't needed any more. -> its file, for `keep`, or None when there was nothing to see."""
        if not self.video:
            return None
        if not self.film:
            self._begin()
        self._feed(0)
        self.film.close()
        return self.film.part


class Reader(threading.Thread):
    """Reads the picture or the sound of a go2rtc stream into the recorder's inbox."""

    def __init__(self, kind: str, url: str, queue_size: int, inbox: SimpleQueue) -> None:
        """queue_size: a packet lost on the air is sent again, and comes after this many others at the latest. They wait for
        it here, so that a picture is put together whole."""
        super().__init__(name=f"view-{kind}", daemon=True)
        self.kind, self.url, self.inbox = kind, url, inbox
        self.options = {"rtsp_transport": "tcp", "user_agent": OURS, "reorder_queue_size": str(queue_size), "analyzeduration": "1000000",
                        "probesize": "1000000", "fpsprobesize": "0"}
        self.over = threading.Event()  # no more packets are wanted
        self.done = threading.Event()  # nor the stream, whose decoder made the film of them
        self.error = None

    def run(self) -> None:
        src = None
        try:
            src = av.open(self.url, options=self.options, timeout=(OPEN_S, QUIET_S))
            stream, quiet = src.streams[0], True
            while quiet and not self.over.is_set():
                quiet = False
                try:
                    for p in src.demux(stream):
                        if self.over.is_set():
                            break
                        if p.size:
                            self.inbox.put((self.kind, stream, p, time.time()))
                except av.error.ContainerTimeoutError:
                    quiet = True  # the recorder decides whether this is the end
        except Exception as err:  # av raises many kinds
            self.error = err
        self.inbox.put((self.kind, None, None, time.time()))  # it ended
        self.done.wait()
        if src:
            src.close()


class Recorder(threading.Thread):
    """Waits for somebody to watch one camera, and records it for as long as they do."""

    def __init__(self, cam: Camera, folder: Path, go2rtc: Own, done: Callable[[Camera, Path, float, float], None] = lambda *_: None) -> None:
        """done(camera, file, its start (epoch s), seconds): called for every video."""
        super().__init__(name=f"view-{cam.id}", daemon=True)
        self.cam, self.folder, self.go2rtc, self.done = cam, folder, go2rtc, done
        self.since: float | None = None  # a recording is running: the time of its first picture
        self.saved = 0
        self.error = ""
        self.stop_event = threading.Event()
        self._opened = self._seen = 0.0  # this view: since when, and when somebody was last there
        self._had: dict | None = None  # what the session had `received` when that last changed
        self._fresh = 0.0  # when that was
        self._listed: dict[int, float] = {}  # see `watched`
        self._why = ""  # the last recording ended
        self._failed = 0

    def run(self) -> None:
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 5)  # the rest of the house first
        except (AttributeError, OSError):
            pass
        self.rescue()
        while not self.stop_event.wait(ASK_S if time.time() - self._seen > AWAKE_S else ASK_AWAKE_S):
            stream, codec, came = self.look(*self.cam.own)
            if codec is None:
                self._failed = 0
                continue
            now = time.time()
            if now - self._seen > AWAY_S:
                self._opened = now
            self._seen = now
            if now - self._opened > LONGEST_S:
                continue
            if came == self._had:
                continue  # nothing has come since: a page gives this session up soon and begins another, unless somebody still holds this one
            try:
                self.record(stream, codec)
                self._failed = 0
            except Exception as err:  # av raises many kinds; whatever happened to this one, the next view must be recorded
                self._failed += 1
                self.error = told(err)
                (_LOGGER.warning if self._failed == 3 else _LOGGER.info)("%s: the live view isn't being recorded: %s", self.cam.name, self.error)
                self.stop_event.wait(min(self._failed, 10))
            finally:
                self.since = None

    def look(self, *streams: str) -> tuple[str, str | None, dict | None]:
        """(stream, its video codec, what it has `received`) that somebody is watching; the codec is None when nobody is."""
        for stream in filter(None, streams):
            try:
                answer = self.go2rtc.info(stream)
                if (codec := watched(answer, self._listed, time.time())) is not None:
                    return stream, codec, received(answer)
            except Exception:  # go2rtc is restarting, or doesn't know this stream
                continue
        return "", None, None

    def record(self, stream: str, codec: str) -> None:
        inbox: SimpleQueue = SimpleQueue()
        readers = [Reader(kind, self.go2rtc.rtsp(stream, what), size, inbox)
                   for kind, what, size in (("video", f"video={codec}", 250), ("sound", "audio", 8))]
        self.folder.mkdir(parents=True, exist_ok=True)
        take = Take(self.folder, self.cam)
        for r in readers:
            r.start()
        try:
            for packet in self.arriving(inbox, stream):
                if not take.put(*packet):
                    self._why = "the camera's clock began anew"
                    break
                self.since = take.film and take.film.start
        finally:
            for r in readers:
                r.over.set()
            try:
                part = take.end()
            finally:
                for r in readers:  # they leave by themselves: one that waits for a packet notices a little later
                    r.done.set()
            kept = part and keep(part)  # (after an hour's view this takes a while, and the camera may sleep already)
        if kept:
            self.saved += 1
            self.done(self.cam, kept[0], take.film.start, take.film.seconds)
            _LOGGER.info("%s: live view recorded, %d:%02d; %s", self.cam.name, *divmod(round(take.film.seconds), 60),
                         self._why or f"the stream broke off: {told(readers[0].error) if readers[0].error else 'its end'}")  # fmt: skip
        elif readers[0].error:
            raise readers[0].error

    def arriving(self, inbox: SimpleQueue, stream: str):
        """(kind, stream, packet, when it came), until this recording is over."""
        asked = self._fresh = time.time()
        self._had, self._why = None, ""
        while True:
            try:
                kind, source, p, now = inbox.get(timeout=WATCHED_S)
            except Empty:
                kind, source, now = "", None, time.time()
            if source:
                yield kind, source, p, now
            elif kind == "video":
                return  # the session ended, or none came
            if now - asked >= WATCHED_S:
                asked = now
                if (why := self._over(stream, now)):
                    self._why = why
                    for _ in range(inbox.qsize()):  # when this box is busy, the video is behind: what came until now is still on it
                        kind, source, p, now = inbox.get()
                        if source:
                            yield kind, source, p, now
                    return

    def _over(self, stream: str, now: float) -> str:
        """Why this recording is over, or "" when it isn't."""
        _, codec, came = self.look(stream)
        if self.stop_event.is_set():
            return "the add-on stops"
        if now - self._opened > LONGEST_S:
            return "it was open for too long"
        if codec is None:
            return "nobody watches any more" if now - self._seen > GONE_S else ""
        self._seen = now
        before = (self._had or {}).keys() - {None}  # (None: go2rtc is calling the camera)
        called_again = before and before != came.keys()
        if came != self._had:
            self._had, self._fresh = came, now
        if called_again:
            # These readers would drop another session's packets: their numbers don't follow on the old ones. New readers join it
            # once something comes, or they would hold it for the page if it is dead too.
            return "the camera was called again"
        return "nothing came" if now - self._fresh > STALL_S and any(came.values()) else ""

    def rescue(self) -> None:
        """What a restart cut off is still worth keeping."""
        for p in [*self.folder.glob("*")]:
            m = re.fullmatch(rf"{self.cam.id}_(\d+)\.(part|tmp|mp4)", p.name)
            if not m:
                continue
            if m[2] != "part":
                p.unlink(missing_ok=True)
                continue
            try:
                if kept := keep(p):
                    _LOGGER.info("%s: a live view that was cut off by a restart is kept", self.cam.name)
                    self.done(self.cam, kept[0], int(m[1]) / 1000, kept[1])
            except (av.error.InvalidDataError, av.error.EOFError):
                p.unlink(missing_ok=True)  # nothing was written yet
            except Exception as err:  # a full disk, say: the next start tries again
                _LOGGER.warning("%s: a live view can't be saved now: %s", self.cam.name, told(err))


class Views:
    """One Recorder for each camera that has a stream of its own."""

    def __init__(self, folder: Path, go2rtc: Own, done: Callable[[Camera, Path, float, float], None]) -> None:
        self.folder, self.go2rtc, self.done = folder, go2rtc, done
        self.recorders: dict[str, Recorder] = {}

    def use(self, cameras: list[Camera]) -> None:
        """These are the cameras now. (What is recorded around the clock needs nothing of this.)"""
        cams = {c.id: c for c in cameras if c.records is None}
        for cid in [i for i, r in self.recorders.items() if cams.get(i) != r.cam]:
            self.recorders.pop(cid).stop_event.set()
        for cid, cam in cams.items():
            if cid not in self.recorders:
                self.recorders[cid] = Recorder(cam, self.folder, self.go2rtc, self.done)
                self.recorders[cid].start()

    def recording(self) -> dict[str, float]:
        """Which of them are being recorded now, and since when (epoch s)."""
        return {c: round(since, 1) for c, r in self.recorders.items() if (since := r.since)}

    def close(self) -> None:
        """A recording that is running is finished. (Not for the event loop.)"""
        for r in self.recorders.values():
            r.stop_event.set()
        for r in self.recorders.values():
            r.join(8)
