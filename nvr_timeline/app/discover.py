"""The recorder's cameras, found by asking it: nothing about them has to be typed in.

One pass asks for its channels (GetChannelstatus), what each can do (GetAbility), its two streams (GetEnc) and their
addresses (GetRtspUrl). A Reolink camera without a recorder answers the same questions about its only channel.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from reolink import NvrAuthError, NvrClient, NvrError, NvrPortError

_LOGGER = logging.getLogger("nvr_timeline.discover")

WIDE = 2.0  # this much wider than high: a camera with two lenses, whose picture takes a whole row
PICTURE = 448 * 256  # about how many pixels a picture of the time track has (a wide one twice as many)
DEFAULT_LOW, DEFAULT_HIGH = (896, 512), (3840, 2160)  # a camera that is away
DETECTS = {"people": "person", "vehicle": "vehicle", "dog_cat": "pet"}  # what the recorder calls it -> what the page does


@dataclass(frozen=True)
class Camera:
    id: str  # "ch0": the recorder's channel, so a camera with a new name keeps its pictures
    channel: int
    name: str
    online: bool
    low: tuple[int, int]  # the streams' sizes, as they are sent
    high: tuple[int, int]
    low_url: str  # without the login
    high_url: str
    rotate: int = 0  # degrees clockwise that stand its picture upright
    hidden: bool = False
    light: bool = False
    siren: bool = False
    talk: bool = False
    detects: tuple[str, ...] = ()

    @property
    def cell(self) -> tuple[int, int]:
        """A picture of the time track, upright."""
        w, h = cell_for(*self.low)
        return (h, w) if self.rotate in (90, 270) else (w, h)

    def public(self) -> dict:
        w, h = self.cell
        return {
            "id": self.id, "name": self.name, "nvr": self.channel, "online": self.online, "wide": w / h >= WIDE, "hidden": self.hidden, "rotate": self.rotate,
            "live": self.id, "hd": f"{self.id}_hd", "talk": self.talk, "light": f"light.{self.id}" if self.light else "",
            "siren": f"siren.{self.id}" if self.siren else "", "detect": {d: f"detect.{self.id}.{d}" for d in self.detects},
        }  # fmt: skip


def cell_for(w: int, h: int) -> tuple[int, int]:
    """The camera's shape in whole JPEG blocks (16 x 16): so neighbours in a sheet don't bleed into each other, and the
    picture fits the live one it is replaced by. The shape counts for more than the size."""
    goal = PICTURE * (2 if w / h >= WIDE else 1)

    def score(cw: int) -> float:
        ch = max(16, round(cw * h / w / 16) * 16)
        return 40 * abs(cw / ch * h / w - 1) + abs(math.log(cw * ch / goal))

    best = min(range(160, 1041, 16), key=score)
    return best, max(16, round(best * h / w / 16) * 16)


def _size(stream: dict, default: tuple[int, int]) -> tuple[int, int]:
    try:
        w, h = int(stream.get("width") or 0), int(stream.get("height") or 0)
        if not (w and h):
            w, h = (int(v) for v in str(stream.get("size", "")).split("*"))
        return (w, h) if w > 0 and h > 0 else default
    except ValueError:
        return default


def wishes(options: dict) -> dict[int, dict]:
    """What the options say about single cameras, by channel (there they count from 1, as on the recorder)."""
    return {int(c["channel"]) - 1: c for c in options.get("cameras") or [] if c.get("channel")}


async def find(nvr: NvrClient, options: dict) -> tuple[dict, list[Camera]]:
    """-> what the recorder is, and its cameras in its own order. Raises NvrError with a message for the user."""
    info = (await nvr.call("GetDevInfo", {})).get("DevInfo") or {}
    try:
        status = (await nvr.call("GetChannelstatus", {})).get("status") or []
    except NvrAuthError:
        raise
    except NvrError:  # a single camera
        status = [{"channel": 0, "name": info.get("name") or "Camera", "online": 1}]
    # An empty place on the recorder has no name and isn't online. A camera that is only away keeps its name.
    status = [s for s in status if s.get("online") or str(s.get("name") or "").strip()]
    user = nvr.username
    asked = [("GetAbility", {"User": {"userName": user}}, 0), ("GetNetPort", {}, 0)]
    for s in status:
        asked += [("GetEnc", {"channel": s["channel"]}, 0), ("GetRtspUrl", {"channel": s["channel"]}, 0), ("GetAiState", {"channel": s["channel"]}, 0)]
    ability, ports, *each = await nvr.many(asked)
    if isinstance(ports, dict) and (net := ports.get("NetPort") or {}).get("rtspEnable") == 0:
        raise NvrPortError("its RTSP port is off, and live video comes through that. In the Reolink app: the recorder's settings, Network, Advanced, Port settings (or Server settings): turn RTSP on")
    port = int((net if isinstance(ports, dict) else {}).get("rtspPort") or 554)
    able = ((ability.get("Ability") or {}).get("abilityChn") or []) if isinstance(ability, dict) else []
    wish = wishes(options)
    cameras = []
    for n, s in enumerate(status):
        ch = int(s["channel"])
        enc, urls, ai = (v if isinstance(v, dict) else {} for v in each[3 * n : 3 * n + 3])
        enc, urls = enc.get("Enc") or {}, urls.get("rtspUrl") or {}
        can = able[ch] if ch < len(able) and isinstance(able[ch], dict) else {}

        def has(*names: str, can: dict = can) -> bool:
            return any(int((can.get(k) or {}).get("ver") or 0) > 0 for k in names)

        mine = wish.get(ch, {})
        cameras.append(Camera(
            id=f"ch{ch}", channel=ch, name=str(mine.get("name") or s.get("name") or "").strip() or f"Camera {ch + 1}", online=bool(s.get("online")),
            low=_size(enc.get("subStream") or {}, DEFAULT_LOW), high=_size(enc.get("mainStream") or {}, DEFAULT_HIGH),
            low_url=_rtsp(urls.get("subStream"), nvr.host, port, ch, "sub"), high_url=_rtsp(urls.get("mainStream"), nvr.host, port, ch, "main"),
            rotate=int(mine.get("rotate") or 0), hidden=bool(mine.get("hidden")),
            light=has("floodLight", "supportFLswitch"), siren=has("alarmAudio", "supportAudioAlarm"), talk=has("talk"),
            detects=("motion", *(ours for theirs, ours in DETECTS.items() if (ai.get(theirs) or {}).get("support"))),
        ))  # fmt: skip
    if not cameras:
        raise NvrError("it answers, but it has no cameras")
    kind = {"model": str(info.get("model") or "Reolink"), "firmware": str(info.get("firmVer") or ""), "name": str(info.get("name") or "")}
    return kind, cameras


def _rtsp(url: object, host: str, port: int, channel: int, stream: str) -> str:
    """The stream's address: the recorder's own words, at the address we know it by."""
    path = str(url).split("://", 1)[-1].partition("/")[2] if url else ""
    return f"rtsp://{host}:{port}/{path or f'Preview_{channel + 1:02d}_{stream}'}"
