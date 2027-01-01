"""The recorder's cameras, found by asking it: nothing about them has to be typed in.

One pass asks for its channels (GetChannelstatus), what each can do (GetAbility), its two streams (GetEnc) and their
addresses (GetRtspUrl). A Reolink camera without a recorder answers the same questions about its only channel.

The options may say more about each, and may name cameras the recorder doesn't have: those of the user's own go2rtc.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field

from reolink import NvrAuthError, NvrClient, NvrError, NvrPortError

_LOGGER = logging.getLogger("nvr_timeline.discover")

WIDE = 2.0  # this much wider than high: a camera with two lenses, whose picture takes a whole row
PICTURE = 448 * 256  # about how many pixels a picture of the time track has (a wide one twice as many)
DEFAULT_LOW, DEFAULT_HIGH = (896, 512), (3840, 2160)  # a camera that is away
DETECTS = {"people": "person", "vehicle": "vehicle", "dog_cat": "pet"}  # what the recorder calls it -> what the page does
OTHER_SIZE = (1920, 1080)  # a camera that only the options know
ENTITIES = {"light": "light", "siren": "siren", "rings": "visitor", "moves": "motion"}  # an option -> what the page uses that entity for


@dataclass(frozen=True)
class Camera:
    id: str  # "ch0": the recorder's channel, so a camera with a new name keeps its pictures. Or the one the options give it
    channel: int | None  # None: it isn't the recorder's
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
    own: tuple[str, str, str] = ("", "", "")  # its Low, High and H.264 stream in the user's own go2rtc
    zoom: float = 1.0  # how far the picture is zoomed in when somebody rings
    h265: bool = True  # High is
    uid: str = ""  # of a camera that also works without a recorder: Home Assistant names its entities by it
    sleeps: bool = False  # live only when somebody opens it: looking at it wakes it up
    record: str = ""  # the stream of the user's own go2rtc that this app records (tapes.py),
    record_days: int = 0  # and for how long it keeps that. 0: it doesn't
    entities: dict = field(default_factory=dict)  # Home Assistant's, from the options: "light", "siren", "visitor", "motion"

    @property
    def cell(self) -> tuple[int, int]:
        """A picture of the time track, upright."""
        w, h = cell_for(*self.low)
        return (h, w) if self.rotate in (90, 270) else (w, h)

    @property
    def records(self) -> int | str | None:
        """How its recordings are asked for: by its channel, or by its id when this app has made them. None: there are none."""
        return self.channel if self.channel is not None else self.id if self.record_days else None

    @property
    def tap(self) -> str:
        """What this app calls the stream that it reads around the clock (streams.py)."""
        return f"{self.id}_rec" if self.record_days else self.id

    def public(self, there: dict | None = None) -> dict:
        """`there`: what Home Assistant has of it, by its own Reolink integration (reolink_there)."""
        w, h = self.cell
        ours = {k: f"nvr.{k}.{self.id}" for k in (*self.detects, *(k for k in ("light", "siren") if getattr(self, k)))}  # (controls.py)
        does = ours | (there or {}) | self.entities
        return {
            "id": self.id, "name": self.name, "nvr": self.channel, "records": self.records, "online": self.online, "wide": w / h >= WIDE, "hidden": self.hidden, "rotate": self.rotate,
            "live": self.id, "hd": f"{self.id}_hd" if self.channel is not None or self.own[1] else "", "alt": f"{self.id}_alt" if self.own[2] else "",
            "rtc": bool(self.own[0]), "h265": self.h265, "talk": self.talk, "zoom": self.zoom, "battery": self.sleeps, "light": does.pop("light", ""), "siren": does.pop("siren", ""), "detect": does,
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


def _wished(c: dict) -> dict:
    """The part of it that is the same for every camera."""
    return {
        "rotate": int(c.get("rotate") or 0), "hidden": bool(c.get("hidden")), "zoom": float(c.get("zoom") or 1), "sleeps": bool(c.get("sleeps")),
        "own": tuple(str(c.get(k) or "") for k in ("stream", "stream_high", "stream_h264")), "entities": {to: str(c[k]) for k, to in ENTITIES.items() if c.get(k)},
    }  # fmt: skip


def _id(c: dict, usual: str) -> str:
    """The one the options give it, unless that is what another one is called without them."""
    cid = str(c.get("id") or "")
    if cid != usual and re.fullmatch(r"ch\d+", cid):
        _LOGGER.warning("A camera can't have the id %s: that is the recorder's camera %d", cid, int(cid[2:]) + 1)
        cid = ""
    return cid or usual


def arranged(cameras: list[Camera], options: dict) -> list[Camera]:
    """With those that only the options know: they have a stream in the user's own go2rtc. Once the options name every camera, their
    order is the page's; before that the recorder's comes first."""
    said = [c for c in options.get("cameras") or [] if c.get("channel") or c.get("stream")]
    place: dict[str, int] = {}
    of = {c.channel: c.id for c in cameras}
    for n, c in enumerate(said):
        if c.get("channel"):
            place[of.get(int(c["channel"]) - 1, "")] = n
            continue
        cid = _id(c, re.sub(r"[^a-z0-9_]", "_", str(c["stream"]).lower())[:40])
        if cid in place or cid in of.values():
            _LOGGER.warning("Two cameras are called %s in the options: only the first is shown", cid)
            continue
        place[cid] = n
        cameras = [*cameras, Camera(
            cid, None, str(c.get("name") or "").strip() or cid.replace("_", " ").capitalize(), True, OTHER_SIZE, OTHER_SIZE, "", "", talk=bool(c.get("talk")), h265=False, **_wished(c),
            record_days=int(c.get("record_days") or 0), record=next(str(c[k]) for k in ("stream_record", "stream_high", "stream") if c.get(k)),
        )]  # fmt: skip
    if all(c.id in place for c in cameras):
        return sorted(cameras, key=lambda c: place[c.id])
    return cameras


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
    cameras, ids = [], set()
    for n, s in enumerate(status):
        ch = int(s["channel"])
        enc, urls, ai = (v if isinstance(v, dict) else {} for v in each[3 * n : 3 * n + 3])
        enc, urls = enc.get("Enc") or {}, urls.get("rtspUrl") or {}
        can = able[ch] if ch < len(able) and isinstance(able[ch], dict) else {}

        def has(*names: str, can: dict = can) -> bool:
            return any(int((can.get(k) or {}).get("ver") or 0) > 0 for k in names)

        mine = wish.get(ch, {})
        cid = _id(mine, f"ch{ch}")
        ids.add(cid := cid if cid not in ids else f"ch{ch}")
        cameras.append(Camera(
            id=cid, channel=ch, name=str(mine.get("name") or s.get("name") or "").strip() or f"Camera {ch + 1}", online=bool(s.get("online")),
            low=_size(enc.get("subStream") or {}, DEFAULT_LOW), high=_size(enc.get("mainStream") or {}, DEFAULT_HIGH),
            low_url=_rtsp(urls.get("subStream"), nvr.host, port, ch, "sub"), high_url=_rtsp(urls.get("mainStream"), nvr.host, port, ch, "main"),
            light=has("floodLight", "supportFLswitch"), siren=has("alarmAudio", "supportAudioAlarm"), talk=has("talk"),
            detects=("motion", *(ours for theirs, ours in DETECTS.items() if (ai.get(theirs) or {}).get("support"))), uid=str(s.get("uid") or ""),
            h265=str((enc.get("mainStream") or {}).get("vType") or "h265").lower() != "h264", **_wished(mine),
        ))  # fmt: skip
    if not cameras:
        raise NvrError("it answers, but it has no cameras")
    kind = {"model": str(info.get("model") or "Reolink"), "firmware": str(info.get("firmVer") or ""), "name": str(info.get("name") or "")}
    return kind, cameras


def _rtsp(url: object, host: str, port: int, channel: int, stream: str) -> str:
    """The stream's address: the recorder's own words, at the address we know it by."""
    path = str(url).split("://", 1)[-1].partition("/")[2] if url else ""
    return f"rtsp://{host}:{port}/{path or f'Preview_{channel + 1:02d}_{stream}'}"
