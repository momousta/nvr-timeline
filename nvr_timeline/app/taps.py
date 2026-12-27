"""Live pictures for the time track: one reader per camera, always connected to its Low stream.

go2rtc holds the only connection to the recorder per camera and shares it with every live view, so a page that opens a
camera gets a picture at once, because the stream is running already. The first keyframe of every 10-second step goes to
the time track; only that one is decoded.
"""

from __future__ import annotations

import logging
import threading
import time

import av
from av.video.reformatter import Interpolation
from PIL import Image

from discover import Camera
from sheets import Store

_LOGGER = logging.getLogger("nvr_timeline.taps")
OPEN_TIMEOUT_S = 20.0
READ_TIMEOUT_S = 12.0
RETRY_S = (2, 4, 8, 15, 30)
TURN = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}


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
    """The frame in the camera's cell size, standing upright."""
    w, h = (cell[1], cell[0]) if rotate in (90, 270) else cell
    img = frame.reformat(width=w, height=h, format="rgb24", interpolation=Interpolation.AREA).to_image()
    return img.transpose(TURN[rotate]) if rotate else img


class Tap(threading.Thread):
    def __init__(self, cam: Camera, url: str, store: Store) -> None:
        super().__init__(name=f"tap-{cam.id}", daemon=True)
        self.cam, self.url, self.store = cam, url, store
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
                (_LOGGER.warning if failures in (3, 20) else _LOGGER.debug)("%s: no live video (%s), trying again", self.cam.name, err)
            self._stop_event.wait(RETRY_S[min(failures, len(RETRY_S)) - 1] if failures else 1)

    def _read(self) -> None:
        options = {"rtsp_transport": "tcp", "analyzeduration": "1000000", "probesize": "1000000"}
        with av.open(self.url, options=options, timeout=(OPEN_TIMEOUT_S, READ_TIMEOUT_S)) as c:
            stream = c.streams.video[0]
            decoder = KeyDecoder(stream.codec_context.name, stream.codec_context.extradata)
            for p in c.demux(stream):
                if self._stop_event.is_set():
                    return
                if not p.size:
                    continue
                self.last = now = time.time()
                if p.is_keyframe and self.store.wants(self.cam.id, now):
                    frame = decoder.decode(bytes(p))
                    if frame is not None:
                        self.store.put(self.cam.id, now, upright(frame, self.cam.cell, self.cam.rotate))
                        self.last_picture = now
            raise ConnectionError("the stream ended")
