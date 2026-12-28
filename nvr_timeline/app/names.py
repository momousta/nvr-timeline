"""Who it was: an AI that Home Assistant has names an alert, "Amazon delivery" instead of "Person".

Off until an administrator chooses one on the page. It then gets a photo of every alert about a person or Motion, and of who rings; and most AIs
are somebody else's computers. The question is always the same one (door.py: ASK). The first message never waits for the answer: it goes out at
once, and is renamed when there is one.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import secrets
from pathlib import Path

from PIL import Image

from discover import Camera
from events import Events
from home import Home, HomeError
from reolink import NvrClient, NvrError
from settings import Settings
from taps import TURN

_LOGGER = logging.getLogger("nvr_timeline.names")
ONE = ("Man", "Woman", "Boy", "Girl", "Child")
WORK = {"delivery driver": "delivery", "mail carrier": "mail"}
NOTHING = ("", "-", "empty", "n/a", "na", "no", "none", "unclear", "unknown")
LONGEST_NAME = 24
SHARP = 1_800_000  # pixels of the photo: enough to read a logo
LONGEST_S, AGAIN_S = 40.0, 1.5


def title(d: object) -> str:
    """Its answer in a word or two, or "" when that says no more than "Person" does."""
    if not isinstance(d, dict):
        return ""
    who, role, company = (" ".join(str(d.get(k) or "").split()) for k in ("who", "role", "company"))
    if role in WORK:
        name = f"{'' if company.lower() in NOTHING or len(company) > LONGEST_NAME else company} {WORK[role]}".strip()
        return name[0].upper() + name[1:]
    try:
        count = int(float(d.get("count") or 1))
    except (TypeError, ValueError, OverflowError):
        count = 1
    return f"{count} people" if count > 1 else who if who in ONE else ""


class Names:
    def __init__(self, home: Home, settings: Settings, nvr: NvrClient, events: Events) -> None:
        self.home, self.settings, self.nvr, self.events = home, settings, nvr, events
        self.problem = ""  # why there was none the last time

    async def choose(self, ai: str) -> None:
        self.problem = ""
        await self.settings.put(ai=ai)

    def ask(self, still: Path, cam: str, at: float, camera: Camera | None = None) -> asyncio.Task | None:
        """-> what comes to the name of who is on this photo, or None: nobody wants names. `camera`: one of the recorder's."""
        ai = self.settings["ai"]
        return asyncio.create_task(self._name(ai, still, cam, at, camera)) if ai else None

    async def _name(self, ai: str, still: Path, cam: str, at: float, camera: Camera | None) -> str:
        """Never raises: a message is as good without it."""
        try:
            async with asyncio.timeout(LONGEST_S):
                picture = await self._sharp(still, camera)
                try:
                    said = await self.home.who(ai, picture.name, LONGEST_S)
                except HomeError:  # it was busy: once more
                    await asyncio.sleep(AGAIN_S)
                    said = await self.home.who(ai, picture.name, LONGEST_S)
            self.problem = ""
        except Exception as err:  # noqa: BLE001  (whatever it was: the moving picture must not wait for it)
            self.problem = " ".join(str(err).split())[:160] if isinstance(err, HomeError) else "It didn't answer in time." if isinstance(err, TimeoutError) else type(err).__name__
            _LOGGER.warning("%s gave no name: %s", ai, self.problem)
            return ""
        if name := title(said):
            with contextlib.suppress(OSError):  # (no room on the disk: the message has it all the same)
                await self.events.named(cam, at, name)
        return name

    async def _sharp(self, still: Path, camera: Camera | None) -> Path:
        """The recorder's photo of now, much sharper than its Low video. Else the one the message has."""
        if camera is None or camera.channel is None:
            return still
        try:
            jpeg, sharp = await self.nvr.photo(camera.channel), still.with_name(f"{secrets.token_hex(8)}.jpg")
            await asyncio.to_thread(_smaller, jpeg, camera.rotate, sharp)
            return sharp
        except (NvrError, OSError, ValueError) as err:
            _LOGGER.info("%s: no sharp photo (%s)", camera.name, type(err).__name__)
            return still


def _smaller(jpeg: bytes, rotate: int, to: Path) -> None:
    with Image.open(io.BytesIO(jpeg)) as image:
        f = min(1.0, (SHARP / (image.width * image.height)) ** 0.5)
        image.thumbnail((round(image.width * f), round(image.height * f)))
        (image.transpose(TURN[rotate]) if rotate else image).save(to, "JPEG", quality=88)
