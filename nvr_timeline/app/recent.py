"""Clips of the last seconds, for the user's own automations (server.py, /api/clip): from the live video that taps.py keeps in memory.

A clip can begin a few seconds before the alert, starts at once (no new connection to the recorder), and is ready almost as soon as
its last second has happened. A GIF for a message, an MP4 (the camera's own video, nothing re-encoded), or one JPEG.
"""

from __future__ import annotations

import io
import itertools
import tempfile
import time
from fractions import Fraction
from pathlib import Path

import av
import av.filter

from taps import TURN, Tap

MAX_S = 25.0
MOST_FPS, MOST_WIDTH = 15, 896
TRANSPOSE = {90: ("clock",), 180: ("clock", "clock"), 270: ("cclock",)}


class ClipError(Exception):
    """There is no such video. The words are safe to show."""


def window(tap: Tap, start: float, duration: float) -> tuple[float, list]:
    """-> its start (epoch s), its packets. `start` under a day is relative to now: -3 begins three seconds ago."""
    now = time.time()
    start = now + start if abs(start) < 86400 else start
    end = start + min(max(duration, 0.2), MAX_S)
    if end > now + MAX_S:
        raise ClipError("the clip would end too far in the future")
    packets = tap.between(start, end, wait_until=end + 4)
    if not packets:
        raise ClipError("no live video right now")
    return start, packets


def frames(tap: Tap, packets: list, start: float, fps: float):
    """Pictures at `fps`, from `start`."""
    ctx = av.CodecContext.create(tap.codec, "r")
    if tap.extradata:
        ctx.extradata = tap.extradata
    due, times = max(start, packets[0].at), {}
    for p in packets:
        packet = av.Packet(p.data)
        packet.pts, packet.dts = p.pts, p.dts
        times[p.pts] = p.at
        for f in ctx.decode(packet):
            at = times.pop(f.pts, p.at)
            if at + 1e-3 >= due:
                yield f
                due = max(due + 1 / fps, at - 1 / fps)
    for f in ctx.decode(None):
        if times.pop(f.pts, 0) + 1e-3 >= due:
            yield f
            due += 1 / fps


def _sizes(tap: Tap, width: int) -> tuple[int, int, int, int]:
    """(width and height to scale to, the same once it is upright) for a clip `width` wide."""
    side = tap.cam.rotate in (90, 270)
    w, h = (tap.height, tap.width) if side else (tap.width, tap.height)
    fw = min(width, w) // 2 * 2
    fh = round(fw * h / w / 2) * 2
    return (fh, fw, fw, fh) if side else (fw, fh, fw, fh)


def gif(tap: Tap, start: float, duration: float, fps: float = 4, width: int = 400) -> bytes:
    """`width` is of the upright picture. One palette of 128 colours for the clip; only what changes is stored for each picture."""
    fps, width = min(fps, MOST_FPS), min(width, MOST_WIDTH)
    start, packets = window(tap, start, duration)
    w, h, fw, fh = _sizes(tap, width)
    pictures = frames(tap, packets, start, fps)
    first = next(pictures, None)
    if first is None:
        raise ClipError("too little live video")
    graph = av.filter.Graph()
    source = graph.add_buffer(width=first.width, height=first.height, format=first.format, time_base=Fraction(1, 1000))
    chain = [source, graph.add("scale", f"{w}:{h}:flags=lanczos")]
    chain += [graph.add("transpose", t) for t in TRANSPOSE.get(tap.cam.rotate, ())]
    split = graph.add("split")
    palette, use, sink = graph.add("palettegen", "max_colors=128"), graph.add("paletteuse", "dither=bayer:bayer_scale=3"), graph.add("buffersink")
    for a, b in itertools.pairwise([*chain, split]):
        a.link_to(b)
    split.link_to(palette, 0, 0)
    split.link_to(use, 1, 0)
    palette.link_to(use, 0, 1)
    use.link_to(sink)
    graph.configure()
    count = 0
    for f in itertools.chain([first], pictures):
        f.pts, f.time_base = round(count * 1000 / fps), Fraction(1, 1000)
        source.push(f)
        count += 1
    if count < 2:
        raise ClipError("too little live video")
    source.push(None)
    buf = io.BytesIO()
    with av.open(buf, "w", format="gif", options={"loop": "0"}) as out:
        stream = out.add_stream("gif", rate=Fraction(fps).limit_denominator(100))
        ctx = stream.codec_context
        ctx.width, ctx.height, ctx.pix_fmt, ctx.time_base = fw, fh, "pal8", Fraction(1, 100)
        for n in range(count):
            f = sink.pull()
            f.pts, f.time_base = round(n * 100 / fps), Fraction(1, 100)
            out.mux(stream.encode(f))
        out.mux(stream.encode(None))
    return buf.getvalue()


def mp4(tap: Tap, start: float, duration: float) -> bytes:
    """The camera's own video, cut at the keyframe before `start`."""
    _, packets = window(tap, start, duration)
    with tempfile.TemporaryDirectory() as folder:  # moving the index to the front needs a real file
        path = Path(folder, "clip.mp4")
        with av.open(str(path), "w", options={"movflags": "+faststart"}) as out:
            stream = out.add_mux_stream(tap.codec, rate=25, width=tap.width, height=tap.height)
            stream.time_base = tap.time_base or Fraction(1, 90000)
            first = packets[0].dts
            for n, p in enumerate(packets):
                packet = av.Packet((tap.extradata or b"") + p.data if n == 0 else p.data)  # (some cameras tell how to read their video only once)
                packet.pts, packet.dts, packet.time_base = p.pts - first, p.dts - first, tap.time_base
                packet.is_keyframe, packet.stream = p.key, stream
                out.mux(packet)
        return path.read_bytes()


def jpeg(tap: Tap, start: float = -1.0, width: int = 4096) -> bytes:
    start, packets = window(tap, start, 0.2)
    frame = next(iter(frames(tap, packets, start, 10)), None)
    if frame is None:
        raise ClipError("no live video right now")
    w, h, _, _ = _sizes(tap, width)
    img = frame.reformat(width=w, height=h, format="rgb24").to_image()
    buf = io.BytesIO()
    (img.transpose(TURN[tap.cam.rotate]) if tap.cam.rotate else img).save(buf, "JPEG", quality=85)
    return buf.getvalue()
