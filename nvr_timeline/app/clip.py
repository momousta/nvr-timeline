"""A video of a camera that no recorder records: the packets of its stream, as they come, into an MP4. Only its key frames are
ever decoded, for the pictures."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

import av

from taps import OURS, KeyDecoder

OPEN_S = 25.0  # the camera has to wake up first
WHOLE_S = 15.0  # then so long for a whole picture
QUIET_S = 8.0  # nothing for so long: it is over
AGAIN_S = 1.0
SHORTEST_S = 1.0


@dataclass(frozen=True)
class Clip:
    start: float  # when its first picture was taken (epoch s)
    seconds: float


def opened(url: str, timeout: tuple[float, float], **options: str):
    """A camera's stream. For half a second after its last reader has left, Ring-MQTT says there is none: then it is asked again."""
    options = {"rtsp_transport": "tcp", "user_agent": OURS, **options}
    try:
        return av.open(url, options=options, timeout=timeout)
    except av.error.HTTPNotFoundError:
        pass  # (what comes next must not carry this one along: its words hold the address)
    time.sleep(AGAIN_S)
    return av.open(url, options=options, timeout=timeout)


def record(url: str, path: Path, goes_on: Callable[[], bool], first: Callable[[av.VideoFrame], None] = lambda _: None) -> Clip | None:
    """From its `first` whole picture until `goes_on`, asked from there on, says no, or nothing comes any more. None: there was next to
    nothing. Raises av's errors when the stream can't be opened."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.part")
    start, seconds = float("inf"), 0.0
    try:
        with opened(url, (OPEN_S, QUIET_S), analyzeduration="1500000") as src, av.open(str(tmp), "w", format="mp4", options={"movflags": "+faststart"}) as out:
            video = src.streams.video[0]
            sound = next((s for s in src.streams.audio if s.codec_context.name == "aac"), None)  # what every phone plays
            to = {s.index: out.add_stream_from_template(s) for s in (video, sound) if s}
            zero, done, asked = None, dict.fromkeys(to, -1), time.monotonic()

            def came() -> Iterator:
                for p in _until_it_breaks(src.demux()):  # (all of it: a sound that isn't kept may go on when the video doesn't)
                    if time.monotonic() - asked > WHOLE_S if zero is None else not goes_on():
                        return  # (something may come and never be a whole picture, or never have a time)
                    if p.stream.index in to:
                        yield p

            for p in _timed(came(), video.index):
                n = p.stream.index
                if zero is None:
                    if n != video.index or not p.is_keyframe:
                        continue
                    zero = float(p.dts * p.time_base)
                    if frame := KeyDecoder(video.codec_context.name, video.codec_context.extradata).decode(bytes(p)):
                        first(frame)
                shift = round(zero / p.time_base)
                p.pts, p.dts = p.pts - shift, p.dts - shift
                if p.dts <= done[n]:
                    continue
                done[n] = p.dts
                if n == video.index:
                    seconds = float(p.pts * p.time_base)
                    start = min(start, time.time() - seconds)  # the packet with the least delay tells
                p.stream = to[n]
                out.mux(p)
        if seconds < SHORTEST_S:
            return None
        os.replace(tmp, path)
        return Clip(start, seconds)
    finally:
        tmp.unlink(missing_ok=True)


def _until_it_breaks(packets: Iterator) -> Iterator:
    """What came is kept when the camera goes away in the middle."""
    while True:
        try:
            yield next(packets)
        except (StopIteration, av.error.FFmpegError):
            return


def _timed(packets: Iterator, video: int) -> Iterator:
    """The first picture of a stream often comes without a time: it gets one just before the next."""
    held = None
    for p in packets:
        if not p.size:
            continue
        ours = p.stream.index == video
        if p.pts is None or p.dts is None:
            held = p if ours and p.is_keyframe else held
            continue
        if held is not None and ours:
            held.pts = held.dts = p.dts - round(0.04 / p.time_base)
            yield held
            held = None
        yield p


def key_frames(path: Path, apart: float) -> Iterator[tuple[float, av.VideoFrame]]:
    """(seconds, picture) of its key frames, at least `apart` seconds from each other."""
    last = -apart
    with av.open(str(path)) as src:
        video = src.streams.video[0]
        video.codec_context.skip_frame = "NONKEY"
        for f in src.decode(video):
            if f.pts is not None and (at := float(f.pts * video.time_base)) - last >= apart:
                last = at
                yield at, f
