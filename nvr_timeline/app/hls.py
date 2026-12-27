"""HLS of one recording: a playlist on a fixed grid, longer than any group of pictures, so that no cell of it is empty. A
segment's name says what it holds: t<start>-<end>.m4s, in ms of the recording ("end": to its end)."""

from __future__ import annotations

import math
import re

SEGMENT = re.compile(r"t(\d{1,9})-(\d{1,9}|end)\.m4s")
# The recorder lists whole seconds: the planned end is a little short, so that the open last segment takes the difference.
END_MARGIN_MS = 1000


def plan(duration_s: float, grid_s: float) -> list[tuple[str, float]]:
    """[(name, seconds)]"""
    step, out, t = int(grid_s * 1000), [], 0
    end = max(int(duration_s * 1000) - END_MARGIN_MS, step)
    while t + step < end - step // 2:
        out.append((f"t{t}-{t + step}.m4s", grid_s))
        t += step
    return [*out, (f"t{t}-end.m4s", max(0.5, (end - t) / 1000))]


def playlist(duration_s: float, grid_s: float, query: str, start_s: float | None) -> str:
    segments = plan(duration_s, grid_s)
    lines = [
        "#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{math.ceil(max(s for _, s in segments))}", "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS",
    ]  # fmt: skip
    if start_s is not None:
        lines.append(f"#EXT-X-START:TIME-OFFSET={start_s:.3f},PRECISE=YES")
    lines.append(f'#EXT-X-MAP:URI="init.mp4{query}"')
    for name, seconds in segments:
        lines += [f"#EXTINF:{seconds:.3f},", name + query]
    return "\n".join([*lines, "#EXT-X-ENDLIST"]) + "\n"


def parse(name: str) -> tuple[int, int | None] | None:
    """(start, end) in ms of a segment's name (end None: to the end), or None."""
    m = SEGMENT.fullmatch(name)
    if not m:
        return None
    start, end = int(m[1]), None if m[2] == "end" else int(m[2])
    return (start, end) if end is None or end > start else None
