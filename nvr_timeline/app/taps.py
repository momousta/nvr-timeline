"""Live pictures for the time track: one reader per camera, always connected to its Low stream.

go2rtc holds the only connection to the recorder per camera and shares it with every live view, so a page that opens a
camera gets a picture at once, because the stream is running already. The first keyframe of every 10-second step goes to
the time track; only that one is decoded.

When something of the user's own may ask for clips (recent.py), each reader also keeps the last seconds.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass

import av
from av.video.reformatter import Interpolation
from PIL import Image, ImageOps

from discover import Camera
from sheets import Store
from streams import told

_LOGGER = logging.getLogger("nvr_timeline.taps")
OPEN_TIMEOUT_S = 20.0
READ_TIMEOUT_S = 12.0
RETRY_S = (2, 4, 8, 15, 30)
BUFFER_S = 30.0
OURS = "nvr-timeline"  # this app's readers in go2rtc's list: nobody watches there
OTHER_SHAPE = 0.1  # (a cell is whole blocks of 16 pixels, so it never has quite the camera's shape)
TURN = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}


@dataclass(frozen=True)
class Packet:
    at: float  # when it came, epoch seconds
    key: bool
    data: bytes
    pts: int
    dts: int


class KeyDecoder:
    """Decodes single keyframes, each on its own."""

    def __init__(self, codec: str, extradata: bytes | None) -> None:
        self.ctx = av.CodecContext.create(codec, "r")
        if extradata:
            self.ctx.extradata = extradata
        self.ctx.thread_count = 1

    def decode(self, data: bytes) -> av.VideoFrame | None:
        frames = self.ctx.decode(av.Packet(data))
        if not frames:
            frames = self.ctx.decode(None)
        self.ctx.flush_buffers()
        return frames[0] if frames else None


def upright(frame: av.VideoFrame, cell: tuple[int, int], rotate: int) -> Image.Image:
    """The frame in the camera's cell size, standing upright. One of another shape (only the options know that camera) loses its edges."""
    w, h = (cell[1], cell[0]) if rotate in (90, 270) else cell
    if abs(frame.width * h / (frame.height * w) - 1) > OTHER_SHAPE:
        img = ImageOps.fit(frame.to_image(), (w, h))
    else:
        img = frame.reformat(width=w, height=h, format="rgb24", interpolation=Interpolation.AREA).to_image()
    return img.transpose(TURN[rotate]) if rotate else img


class Tap(threading.Thread):
    """`keeps`: also the last BUFFER_S seconds of video."""

    def __init__(self, cam: Camera, url: str, store: Store, keeps: bool = False) -> None:
        super().__init__(name=f"tap-{cam.id}", daemon=True)
        self.cam, self.url, self.store, self.keeps = cam, url, store, keeps
        self.buffer: deque[Packet] = deque()
        self.arrived = threading.Condition()
        self.codec, self.extradata, self.time_base = "", None, None
        self.width = self.height = 0
        self.last = 0.0  # when the last packet came
        self.last_picture = 0.0
        self.errors = 0
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        failures = 0
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self._read()
            except Exception as err:  # av raises many kinds; a camera that is away must never end the thread
                if self._stop_event.is_set():
                    return
                failures = 0 if time.monotonic() - started > 120 else failures + 1
                self.errors += 1
                (_LOGGER.warning if failures in (3, 20) else _LOGGER.debug)("%s: no live video (%s), trying again", self.cam.name, told(err))
            self._stop_event.wait(RETRY_S[min(failures, len(RETRY_S)) - 1] if failures else 1)

    def _read(self) -> None:
        options = {"rtsp_transport": "tcp", "user_agent": OURS, "analyzeduration": "1000000", "probesize": "1000000"}
        with av.open(self.url, options=options, timeout=(OPEN_TIMEOUT_S, READ_TIMEOUT_S)) as c:
            stream = c.streams.video[0]
            ctx = stream.codec_context
            self.codec, self.extradata, self.time_base, self.width, self.height = ctx.name, ctx.extradata, stream.time_base, ctx.width, ctx.height
            with self.arrived:
                self.buffer.clear()  # what an earlier connection sent has a clock of its own
            decoder = KeyDecoder(self.codec, self.extradata)
            for p in c.demux(stream):
                if self._stop_event.is_set():
                    return
                if not p.size:
                    continue
                self.last = now = time.time()
                if self.keeps:
                    self._remember(Packet(now, bool(p.is_keyframe), bytes(p), p.pts or 0, p.dts if p.dts is not None else (p.pts or 0)))
                if p.is_keyframe and self.store.wants(self.cam.id, now):
                    frame = decoder.decode(bytes(p))
                    if frame is not None:
                        self.store.put(self.cam.id, now, upright(frame, self.cam.cell, self.cam.rotate))
                        self.last_picture = now
            raise ConnectionError("the stream ended")

    def _remember(self, p: Packet) -> None:
        with self.arrived:
            b = self.buffer
            b.append(p)
            while len(b) > 1 and b[0].at < p.at - BUFFER_S:  # whole groups at a time: it always begins with a keyframe
                b.popleft()
                while len(b) > 1 and not b[0].key:
                    b.popleft()
            self.arrived.notify_all()

    def between(self, start: float, end: float, wait_until: float) -> list[Packet]:
        """What shows start..end, from the keyframe before `start`. Waits for `end` to come."""
        with self.arrived:
            while (not self.buffer or self.buffer[-1].at < end) and (left := wait_until - time.time()) > 0:
                self.arrived.wait(min(left, 1.0))
            packets = list(self.buffer)
        first = next((i for i in range(len(packets) - 1, -1, -1) if packets[i].key and packets[i].at <= start), 0)
        while first < len(packets) and not packets[first].key:
            first += 1
        return [p for p in packets[first:] if p.at <= end]
