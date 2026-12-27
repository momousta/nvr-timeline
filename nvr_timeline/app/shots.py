"""Pictures for the messages to the phones: one of now, and a moving one of the next seconds, from a camera's live video.

A phone can only fetch them from Home Assistant's media, so this app has one folder there. They are deleted after a day, and the
oldest earlier when there are too many.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from pathlib import Path
from typing import Awaitable, Callable, Iterator

import av
from PIL import Image

from apart import apart
from clip import OPEN_S, opened
from taps import TURN

_LOGGER = logging.getLogger("nvr_timeline.shots")
OURS = "[0-9a-f]" * 16 + ".???"  # their names
KEPT_S = 86400
MOST = 200_000_000  # bytes of them
FILM_S, FILM_FPS, FILM_WIDTH = 4.0, 4, 400
LONGEST_S = 20.0  # once it is open: then it is over, whatever comes
QUIET = {"alert_once": True, "push": {"interruption-level": "passive", "sound": "none"}}  # the same message again, without a second sound


class Shots:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    async def follow(self, title: str, url: str, rotate: int, send: Callable[..., Awaitable[None]]) -> None:
        """Send the message again, quietly, with its picture, and once more with the moving one. `url`: the camera's live video."""
        name, loop, first = secrets.token_hex(8), asyncio.get_running_loop(), asyncio.Event()
        still, moving = self.folder / f"{name}.jpg", self.folder / f"{name}.gif"
        film = asyncio.ensure_future(apart(lambda: _shoot(url, rotate, still, moving, lambda: loop.call_soon_threadsafe(first.set))))
        film.add_done_callback(lambda f: (first.set(), f.cancelled() or f.exception()))  # (taken here: asyncio would log it, address and all)
        await first.wait()
        if still.exists():
            await send(image=f"/media/local/{self.folder.name}/{still.name}", **QUIET)
        try:
            await film
            await send(image=f"/media/local/{self.folder.name}/{moving.name}", **QUIET)
        except (av.error.FFmpegError, OSError, IndexError, ValueError) as err:  # (its words may hold the address)
            _LOGGER.info("%s: no moving picture for the message (%s)", title, type(err).__name__)
        await self.tidy()

    async def tidy(self) -> None:
        await asyncio.to_thread(self._tidy)

    def _tidy(self) -> None:
        found, left = [], MOST
        with contextlib.suppress(OSError):
            for p in self.folder.glob(OURS):
                with contextlib.suppress(OSError):  # another one that tidies was faster
                    found.append((p.stat().st_mtime, p.stat().st_size, p))
        for at, size, p in sorted(found, reverse=True):
            left -= size
            if at < time.time() - KEPT_S or left < 0:
                with contextlib.suppress(OSError):
                    p.unlink()


def _shoot(url: str, rotate: int, still: Path, moving: Path, first: Callable[[], None]) -> None:
    still.parent.mkdir(parents=True, exist_ok=True)
    frames, begun, shown = [], None, False

    def upright(f: av.VideoFrame, width: int) -> Image.Image:
        width = min(width, f.width) // 2 * 2
        image = f.reformat(width=width, height=round(width * f.height / f.width / 2) * 2).to_image()
        return image.transpose(TURN[rotate]) if rotate else image

    with opened(url, (OPEN_S, 5), analyzeduration="500000", probesize="500000") as src:
        for f in _pictures(src, time.monotonic() + LONGEST_S):
            if not shown:
                upright(f, 1280).save(still, "JPEG", quality=85)
                shown = True
                first()
            if f.time is None:
                continue  # the very first one has no time yet
            begun = f.time if begun is None else begun
            if f.time - begun >= len(frames) / FILM_FPS:
                frames.append(upright(f, FILM_WIDTH).quantize(128, Image.Quantize.FASTOCTREE))
            if f.time - begun > FILM_S:
                break
    frames[0].save(moving, "GIF", save_all=True, append_images=frames[1:], duration=1000 // FILM_FPS, loop=0, optimize=False)


def _pictures(src, until: float) -> Iterator[av.VideoFrame]:
    """Of its video, `until` then. (All of it is read: the sound may go on when the video doesn't.)"""
    video = src.streams.video[0].index
    for p in src.demux():
        if time.monotonic() > until:
            return
        if p.stream.index == video:
            yield from p.decode()
