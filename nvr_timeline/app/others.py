"""Cameras that aren't the recorder's: chosen on the page, by the name of their camera in Home Assistant.

What else belongs to one is found by its device. A Ring camera may be there twice: Home Assistant's own Ring integration has its
live video and talk, Ring-MQTT its pictures and a stream to record from. Both know it by the same hardware number.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

from bell import Bell
from discover import Camera
from events import Events
from home import Home, HomeError
from keeper import Keeper
from settings import Settings
from shots import Shots
from timeline import Timeline


REOLINK = {"person": "binary_sensor", "vehicle": "binary_sensor", "pet": "binary_sensor", "motion": "binary_sensor", "floodlight": "light", "siren": "siren"}


@dataclass(frozen=True)
class Other:
    id: str  # the entity that was chosen
    name: str
    bells: tuple[str, ...] = ()  # what says that somebody rings
    motions: tuple[str, ...] = ()
    picture: str = ""  # Ring-MQTT's still picture
    info: str = ""  # Ring-MQTT's sensor with the address of the stream

    @property
    def entities(self) -> tuple[str, ...]:
        return tuple(e for e in (*self.bells, *self.motions, self.picture, self.info) if e)

    def stream(self, home: Home) -> str:
        """Its live video, to read it here. (The camera wakes up for it.)"""
        url = str(home.attribute(self.info, "stream_Source") or "")
        return url if url.startswith("rtsp://") else ""


class Others:
    """The chosen ones, and what happens at them. `recorder()`: its address."""

    def __init__(self, home: Home, settings: Settings, timeline: Timeline, events: Events, shots: Shots, room: int, recorder: Callable[[], str] = str) -> None:
        self.home, self.settings, self.recorder = home, settings, recorder
        self.found: list[Other] = []
        self._there: dict[str, dict[str, str]] = {}  # what Home Assistant has of the recorder's cameras
        self.bell = Bell(home, settings, shots)
        self.keeper = Keeper(home, settings, timeline, events, room)
        self._watching: asyncio.Task | None = None
        home.on_registry.append(self.look)
        home.on_state += [self.bell.on_state, self.keeper.on_state]

    def look(self) -> None:
        """What belongs to them now."""
        self._there = reolink_there(self.home, self.recorder())
        self.found = self.bell.others = [o for o in (_find(self.home, c) for c in self.settings["others"]) if o]
        self.keeper.use(self.found)
        self._watching = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        try:
            await self.home.watch(e for o in self.found for e in o.entities)
        except HomeError:
            pass  # it went away: once it is back it is asked anew

    def there(self, camera: Camera) -> dict[str, str]:
        """What Home Assistant has of one of the recorder's cameras: {"person": entity, "light": ..., ...}"""
        return self._there.get(str(camera.channel)) or self._there.get(camera.uid) or {}

    def by_id(self, camera: str) -> Other | None:
        return next((o for o in self.found if o.id == camera), None)

    async def choose(self, cameras: list[str]) -> None:
        await self.settings.put(others=cameras)
        self.look()

    def public(self) -> dict:
        """For the page."""
        on = self.settings["phones"]
        return {
            "others": self.settings["others"], "kept": self.keeper.public(), "bells": [o.id for o in self.found if o.bells], "moves": [o.id for o in self.keeper.others if o.motions],
            "phones": [{**p, "on": p["id"] in on} for p in self.home.phones],
        }  # fmt: skip

    async def close(self) -> None:
        await self.bell.close()
        await self.keeper.close()


def _find(home: Home, camera: str) -> Other | None:
    entry = home.entities.get(camera)
    if entry is None:
        return Other(camera, camera.split(".")[1].replace("_", " ").capitalize()) if home.connected and camera in home.states else None
    device = home.devices.get(entry.get("device_id") or "")
    name = entry.get("name") or entry.get("original_name") or camera
    if device is None:
        return Other(camera, name)
    same = _numbers(device)
    ids = {device["id"], *(d["id"] for d in home.devices.values() if same and same & _numbers(d))}
    mine = sorted((e for e in home.entities.values() if e.get("device_id") in ids and not e.get("disabled_by")), key=lambda e: e["entity_id"])

    def has(domain: str, *kinds: str, end: str = "") -> tuple[str, ...]:
        return tuple(
            e["entity_id"] for e in mine
            if e["entity_id"].startswith(f"{domain}.") and ((e.get("device_class") or e.get("original_device_class")) in kinds or (end and e["platform"] == "mqtt" and str(e["unique_id"]).endswith(end)))
        )  # fmt: skip

    def one(domain: str, end: str) -> str:
        return next(iter(has(domain, end=end)), "")

    return Other(
        camera, device.get("name_by_user") or device.get("name") or name, bells=has("event", "doorbell") + has("binary_sensor", end="_ding"),
        motions=has("event", "motion") + has("binary_sensor", "motion", end="_motion"), picture=one("camera", "_snapshot"), info=one("sensor", "_info"),
    )  # fmt: skip


def reolink_there(home: Home, address: str) -> dict[str, dict[str, str]]:
    """What Home Assistant's own Reolink integration has of this recorder's cameras: channel, or the camera's own UID -> {"person": entity,
    "light": ..., ...}. It is told what they see, so nobody has to ask the recorder."""
    hubs = {str(i[1]): urlsplit(d.get("configuration_url") or "").hostname for d in home.devices.values() for i in d["identifiers"] if i[0] == "reolink" and "_" not in str(i[1])}
    uid = next((u for u, host in hubs.items() if host == address), "")
    out: dict[str, dict[str, str]] = {}
    for e in home.entities.values() if uid else ():
        m = re.fullmatch(rf"{re.escape(uid)}_([A-Za-z0-9]+)_([a-z]+)", str(e.get("unique_id") or "")) if e.get("platform") == "reolink" and not e.get("disabled_by") else None
        if m and e["entity_id"].startswith(f"{REOLINK.get(m[2])}."):
            out.setdefault(m[1], {})[{"floodlight": "light"}.get(m[2], m[2])] = e["entity_id"]
    return out


def _numbers(device: dict) -> set[str]:
    """A Ring device's hardware numbers."""
    return {str(i[1]).lower() for i in device["identifiers"] if len(i) == 2} if device.get("manufacturer") == "Ring" else set()
