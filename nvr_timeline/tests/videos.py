"""A camera's stream, made up."""

from __future__ import annotations

import av
from PIL import Image


def film(path, seconds: float = 3.0, sound: str = "aac", size=(640, 360)) -> None:
    """A stream like Ring-MQTT's: H.264 with a key frame every second, and `sound`."""
    with av.open(str(path), "w", format="mpegts") as out:
        v = out.add_stream("libx264", rate=10, options={"g": "10", "bf": "0", "preset": "ultrafast"})
        v.codec_context.width, v.codec_context.height, v.codec_context.pix_fmt = *size, "yuv420p"
        a = out.add_stream(sound, rate=16000, layout="mono") if sound else None
        for n in range(round(seconds * 10)):
            f = av.VideoFrame.from_image(Image.new("RGB", size, (n * 8 % 256, 80, 90)))
            f.pts = n
            out.mux(v.encode(f))
            if a:
                s = av.AudioFrame(format="fltp", layout="mono", samples=1024)
                s.planes[0].update(bytes(s.planes[0].buffer_size))
                s.sample_rate, s.pts = 16000, n * 1024
                out.mux(a.encode(s))
        for s in filter(None, (v, a)):
            out.mux(s.encode(None))
