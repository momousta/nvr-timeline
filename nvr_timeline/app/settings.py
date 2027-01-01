"""What was chosen on the page, for everybody who opens it. One small file, which a backup has too."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from sheets import write_atomic

# shapes: the size of their pictures on the time track; motion: whether a movement makes a video, where that was chosen;
# alerts: camera -> what of it is told to the phones; snoozed: camera -> until when it isn't (epoch s);
# sent: [day, how many messages about alerts each phone got on it]; ai: which of Home Assistant's names who is seen (names.py), or none;
# indoor: the cameras that are indoors; where: whose events the page of all cameras shows (WHERE in server.py)
NEW = {"indoor": [], "where": "outdoor", "ai": "", "others": [], "phones": [], "shapes": {}, "motion": {}, "alerts": {}, "snoozed": {}, "sent": [0, 0]}


class Settings:
    def __init__(self, path: Path, before: Path | None = None) -> None:
        """`before`: the folder where version 0.6 kept them."""
        self._path = path
        self._d: dict = {}
        self._lock = asyncio.Lock()
        try:
            self._d = json.loads(path.read_text())
        except (OSError, ValueError):
            try:
                self._d = {"others": json.loads((before / "others.json").read_text())} if before else {}
            except (OSError, ValueError):
                pass

    def __getitem__(self, key: str):
        return self._d.get(key, NEW[key])

    async def put(self, **new) -> None:
        self._d = {**self._d, **new}  # at once: who comes next builds on it
        async with self._lock:
            await asyncio.to_thread(write_atomic, self._path, json.dumps(self._d).encode())
