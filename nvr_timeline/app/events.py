"""What the cameras saw: people, cars, animals, and who rang or left a parcel.

The recorder keeps that list itself, with every beginning and end, as long as it keeps the recordings. It is asked over its
own protocol (findAlarmVideo): the last days once, and for what is new every few seconds while a page is open, else every
two minutes. Each event gets a small picture from the recording. Movement the recorder has no name for is left out: there
are hundreds a day.

Cameras without a recorder have theirs here too (keeper.py): what happened, and the video of it, if there is one.

When the user's own automations save what happened (files.py), that is the list, and the recorder isn't asked.

On disk: e/<UTC day>.json and t/<UTC day>/<camera>_<kind>_<start>.jpg.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import shutil
import time
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from baichuan import BcClient, BcError
from discover import Camera
from files import Files
from past import CODEC, KeyReader, Keys
from reolink import Credentials, NvrClient, NvrError, utc_from_name
from sheets import DAY, write_atomic
from taps import KeyDecoder, upright

_LOGGER = logging.getLogger("nvr_timeline.events")
KINDS = {"people": "person", "face": "person", "vehicle": "vehicle", "dog_cat": "pet", "visitor": "visitor", "package": "package"}
TYPES = {"person": "person", "vehicle": "car", "pet": "animal", "visitor": "visitor", "package": "visitor", "motion": "motion", "live": "live"}  # kind -> what the page calls it
OF_FILES = ("door", "light")  # only in the user's own files
NAME = re.compile(r"([a-z]+)_(\d{9,11})")
WATCHED_S = 40  # an open page asks for news every 10 s
PAUSE_S, QUIET_PAUSE_S, TROUBLE_PAUSE_S = 15, 120, 15
OVERLAP_S = 60  # asked for once more: an event is listed as soon as it begins, and its end moves on
SETTLED_S = 120  # a day is complete this long after its end
SEEN_AFTER_S = 5.5  # the recorder begins an event about 5 s before what it is about
FILED_S = 12  # the recording of a moment can be read this much later
NAMED, NEAR_S = ("person", "visitor", "motion"), 10  # an alert's name belongs to one of these that is no further away
TRIES = 3
MAX_PAGES = 100  # of 50 events; movement counts too
FIND, FIND_NEXT, FIND_CLOSE = 272, 273, 274
CHANNEL_EXT = '<?xml version="1.0" encoding="UTF-8" ?>\n<Extension version="1.1">\n<channelId>{channel}</channelId>\n</Extension>\n'
FIND_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<findAlarmVideo version="1.1">
<channelId>{channel}</channelId>
<logicChnBitmap>255</logicChnBitmap>
<streamType>0</streamType>
<notSearchVideo>0</notSearchVideo>
{start}
{end}
<alarmType>people, face, vehicle, dog_cat, visitor, package</alarmType>
</findAlarmVideo>
</body>"""
HANDLE_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<findAlarmVideo version="1.1">
<channelId>{channel}</channelId>
<fileHandle>{handle}</fileHandle>
</findAlarmVideo>
</body>"""
PARTS = ("year", "month", "day", "hour", "minute", "second")


def time_xml(tag: str, t: datetime) -> str:
    return f"<{tag}>\n" + "".join(f"<{p}>{getattr(t, p)}</{p}>\n" for p in PARTS) + f"</{tag}>"


def read_event(v: ET.Element, offset_s: int) -> list[list]:
    """One <alarmVideo>: [[start (epoch s), kind, seconds]], one for each thing it saw."""
    try:
        start, end = (datetime(*(int(v.findtext(f"{tag}/{p}") or "") for p in PARTS), tzinfo=timezone.utc) for tag in ("startTime", "endTime"))
    except ValueError:
        return []
    # These are the recorder's local times. Its file is named by both clocks, which tells the hour that was in force then.
    began, stamp = utc_from_name(v.findtext("fileId") or ""), (v.findtext("fileName") or "")[-14:]
    if began is not None and re.fullmatch(r"\d{14}", stamp):
        local = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        offset_s = round((local - began).total_seconds() / 900) * 900
    what = v.findtext("alarmType") or ""
    at = int(start.timestamp()) - offset_s
    return [[at, kind, max(1, int((end - start).total_seconds()))] for kind in dict.fromkeys(k for word, k in KINDS.items() if word in what)]


def _called(e: list, names: list[list]) -> list:
    """An event, with the name an alert of its time got."""
    name = next((n for at, n in names if e[0] - NEAR_S <= at <= e[0] + e[2] + NEAR_S), "") if e[1] in NAMED else ""
    return [*e, 0][:4] + [name] if name else e


class Events:
    """`keep`: days they are kept; `back`: days that are asked for after the first start; `files`: the user's own list."""

    def __init__(self, root: Path, keep: int, back: int, nvr: NvrClient, credentials: Callable[[], Credentials], reader: KeyReader, files: Files | None = None) -> None:
        self.root, self.keep, self.back, self.files = root, keep, back, files
        self.nvr, self._credentials, self.reader = nvr, credentials, reader
        self.works = keep > 0 and files is None  # turns false when the recorder doesn't know the question
        self.cams: list[Camera] = []
        self.revs: dict[str, str] = {}
        self.hidden: set[str] = set()  # types nobody here wants to see: chosen on the page, the same on every device
        self.also: set[str] = set()  # cameras without a recorder that are on the page
        # UTC day -> {"until": {camera: asked up to}, "cams": {camera: [[start, kind, seconds]]}}. Without a recorder: the seconds of
        # its video (0: there is none), and as a fourth how much later than the start that begins. With "names": {camera: [[when, name]]}, once
        # an alert got one.
        self._days: dict[int, dict] = {}
        self._writing = asyncio.Lock()
        self._have: set[tuple[str, str, int]] = set()  # events with a picture: (camera, kind, start)
        self._tries: dict[tuple[str, str, int], int] = {}
        self._wanted: dict[tuple[str, str, int], None] = {}  # pictures a page is waiting for, the last asked last
        self._watched = self._asked = -1e9
        self._news, self._work = asyncio.Event(), asyncio.Event()
        self._bc: BcClient | None = None
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        if self.keep > 0:
            await asyncio.to_thread(self._load)
            self._tasks = [asyncio.create_task(self._run()), asyncio.create_task(self._draw())]

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._hang_up()

    async def hide(self, types: list[str]) -> None:
        if not set(types) <= {*TYPES.values(), *OF_FILES}:
            raise ValueError
        self.hidden = set(types)
        self._work.set()
        await asyncio.to_thread(write_atomic, self.root / "hidden.json", json.dumps(sorted(self.hidden)).encode())

    def _load(self) -> None:
        try:
            self.hidden = set(json.loads((self.root / "hidden.json").read_text()))
        except (OSError, ValueError):
            pass
        for p in (self.root / "e").glob("*.json"):
            try:
                d = json.loads(p.read_text())
                self._days[int(p.stem)] = {k: d[k] for k in ("until", "cams")} | ({"names": d["names"]} if "names" in d else {})
                self._tell(int(p.stem))
            except (OSError, ValueError, KeyError, TypeError) as err:
                _LOGGER.warning("%s is unreadable (%s)", p, err)
        for p in (self.root / "t").glob("*/*.jpg"):
            cam, _, rest = p.stem.rpartition("_")
            cam, _, kind = cam.rpartition("_")
            if m := NAME.fullmatch(f"{kind}_{rest}"):
                self._have.add((cam, m[1], int(m[2])))

    # ── for the page ──
    def use(self, cams: list[Camera]) -> None:
        self.cams = cams
        self._news.set()

    def watch(self) -> None:
        """A page is open."""
        if time.monotonic() - self._watched > WATCHED_S:
            self._news.set()
        self._watched = time.monotonic()

    def day(self, day: int) -> dict:
        """camera -> [[start (epoch s), kind, seconds]], with more for those that have it: how much later the video begins, a name"""
        held = self._days.get(day, {})
        names = held.get("names", {})
        kept = {cam: [_called(e, names[cam]) for e in events] if cam in names else events for cam, events in held.get("cams", {}).items()}
        if self.files is None:
            return {cam: events for cam, events in kept.items() if events and (cam in self.also or "." not in cam)}
        ours = {cam: [e for e in events if e[1] == "live" or cam in self.also] for cam, events in kept.items() if cam in self.also or "." not in cam}
        theirs = self.files.day(day)
        return {cam: both for cam in ours.keys() | theirs.keys() if (both := sorted(ours.get(cam, []) + theirs.get(cam, []), key=lambda e: e[0]))}

    def versions(self) -> dict[str, str]:
        """UTC day -> its list's version."""
        theirs = self.files.revs if self.files else {}
        return {d: self.revs.get(d, "") + theirs.get(d, "") for d in self.revs.keys() | theirs.keys()}

    # ── cameras without a recorder ──
    async def add(self, cam: str, at: float, kind: str, seconds: float = 0, begins: float = 0) -> None:
        """Something happened there, or its video is ready (or gone)."""
        at = int(at)
        day = self._days.setdefault(at // DAY, {"until": {}, "cams": {}})
        day["cams"][cam] = sorted([e for e in day["cams"].get(cam, []) if e[:2] != [at, kind]] + [[at, kind, seconds, begins]])
        self._tell(at // DAY)
        await self._save_day(at // DAY)

    async def named(self, cam: str, at: float, name: str) -> None:
        """An alert of that moment got a name (names.py): the list has it too."""
        if self.keep <= 0:
            return
        day = int(at // DAY)
        self._days.setdefault(day, {"until": {}, "cams": {}}).setdefault("names", {}).setdefault(cam, []).append([int(at), name])
        self._tell(day)
        await self._save_day(day)

    def last(self, cam: str, kinds: tuple[str, ...], since: float) -> tuple[int, str] | None:
        """The last of these that began after a moment."""
        found = [(e[0], e[1]) for day in (int(since // DAY), int(since // DAY) + 1) for e in self._days.get(day, {}).get("cams", {}).get(cam, []) if e[1] in kinds and e[0] >= since]
        return max(found, default=None)

    def has_picture(self, cam: str, kind: str, at: int) -> bool:
        return (cam, kind, at) in self._have

    def put_picture(self, cam: str, kind: str, at: int, jpeg: bytes) -> None:
        write_atomic(self._path((cam, kind, at)), jpeg)
        self._have.add((cam, kind, at))

    def asking(self, now: float) -> list[int]:
        """The UTC days of which some camera's events aren't known at all yet."""
        return sorted({day for day, cam in self._due(now) if cam.id not in self._days.get(day, {}).get("until", {})}) if self.works else []

    def picture(self, cam: str, name: str) -> Path | None:
        """An event's small picture, or None: then it is made next."""
        if self.files and (small := self.files.picture(cam, name)):
            return small
        m = NAME.fullmatch(name)
        key = (cam, m[1], int(m[2])) if m else None
        if key in self._have:
            return self._path(key)
        if key and any(e[:2] == [key[2], key[1]] for e in self._days.get(key[2] // DAY, {}).get("cams", {}).get(cam, [])):
            self._wanted.pop(key, None)
            self._wanted[key] = None
            self._work.set()
        return None

    def health(self) -> dict:
        return {"works": self.works, "asked_s": min(99999, round(time.monotonic() - self._asked)), "found": sum(len(e) for d in self._days.values() for e in d["cams"].values()), "pictures": len(self._have)}

    # ── asking the recorder ──
    async def _run(self) -> None:
        errors, next_look = 0, 0.0
        while True:
            pause = PAUSE_S if time.monotonic() - self._watched < WATCHED_S else QUIET_PAUSE_S
            self._news.clear()
            try:
                for day, cam in self._due(time.time()) if self.works else ():
                    await self._ask(cam, day, time.time())
                    self._work.set()
                errors = 0
                self._asked = time.monotonic()
            except Exception as err:  # noqa: BLE001  (also an answer nobody has seen yet, from another model)
                await self._hang_up()
                errors += 1
                if errors == 3 and re.search(r"cmd 27\d: status", str(err)) and not any(d["until"] for d in self._days.values()):
                    self.works = False
                    _LOGGER.warning("This recorder doesn't list what its cameras saw (%s): there are no markers for people and cars", err)
                (_LOGGER.warning if errors in (3, 50) else _LOGGER.debug)("What the cameras saw: %s: %s", type(err).__name__, err)
                pause = min(TROUBLE_PAUSE_S * errors, 300)
            if time.monotonic() >= next_look:
                next_look = time.monotonic() + 3600
                await asyncio.to_thread(self._expire, time.time())
            try:
                await asyncio.wait_for(self._news.wait(), pause)
            except asyncio.TimeoutError:
                pass

    def _due(self, now: float) -> list[tuple[int, Camera]]:
        """What isn't known yet, the newest first."""
        out = []
        for day in range(int(now // DAY), int((now - self.back * DAY) // DAY) - 1, -1):
            until = self._days.get(day, {}).get("until", {})
            out += [(day, c) for c in self.cams if c.online and until.get(c.id, 0) < min(now, (day + 1) * DAY + SETTLED_S)]
        return out

    async def _ask(self, cam: Camera, day: int, now: float) -> None:
        held = self._days.get(day) or {"until": {}, "cams": {}}
        old, until, over = held["cams"].get(cam.id, []), held["until"].get(cam.id), (day + 1) * DAY
        if until is None:
            begin = max(day * DAY, int(now - self.back * DAY))
        else:
            begin = max(day * DAY, min([int(until) - OVERLAP_S, *(at for at, _, s in old if at + s >= until - OVERLAP_S)]))
        found = await self.find(cam.channel, begin, min(now, over)) if begin < over else []
        events = [e for e in old if e[0] < begin] + [e for e in found if begin <= e[0] < over]
        held = self._days.setdefault(day, held)
        held["until"][cam.id] = round(now)
        if events != old:
            held["cams"][cam.id] = events
            self._tell(day)
        if events != old or now >= over + SETTLED_S:
            await self._save_day(day)

    async def _save_day(self, day: int) -> None:
        async with self._writing:
            if day not in self._days:
                return  # it was deleted meanwhile
            await asyncio.to_thread(write_atomic, self.root / "e" / f"{day}.json", json.dumps(self._days[day], separators=(",", ":")).encode())

    async def find(self, channel: int, begin: float, end: float) -> list[list]:
        """What a camera saw between two moments (epoch s), in order."""
        bc, offset = await self._client(), await self.nvr.utc_offset()
        more = 3600 if time.time() - end > DAY else 0  # the clocks may have changed since: an hour more, each event says its own
        local = lambda s: datetime.fromtimestamp(s + offset, timezone.utc)  # noqa: E731

        async def ask(cmd: int, body: str) -> ET.Element:
            text = bc.text(await bc.request(cmd, body, ch_id=channel + 1, ext=CHANNEL_EXT.format(channel=channel)))
            return ET.fromstring(text.encode("utf-8")) if text else ET.Element("body")

        opened = await ask(FIND, FIND_XML.format(channel=channel, start=time_xml("startTime", local(begin - more)), end=time_xml("endTime", local(end + more))))
        handle = HANDLE_XML.format(channel=channel, handle=opened.findtext(".//fileHandle") or "0")
        out = []
        try:
            for _ in range(MAX_PAGES):
                page = await ask(FIND_NEXT, handle)
                out += [e for v in page.iter("alarmVideo") for e in read_event(v, offset)]
                if page.findtext(".//bFinished") != "0":
                    break
        finally:
            try:
                await ask(FIND_CLOSE, handle)
            except (BcError, ET.ParseError):
                pass
        return [list(e) for e in sorted({tuple(e) for e in out})]

    async def _client(self) -> BcClient:
        if self._bc is None or self._bc.closed.is_set():
            await self._hang_up()
            c = self._credentials()
            bc = BcClient(c.host, c.bc_port, c.username, c.password)
            await bc.connect()
            try:
                await bc.login()
            except BaseException:
                await bc.close()
                raise
            self._bc = bc
        return self._bc

    async def _hang_up(self) -> None:
        bc, self._bc = self._bc, None
        if bc is not None:
            await bc.close()

    def _tell(self, day: int) -> None:
        d = self._days[day]
        self.revs[str(day)] = f"{zlib.crc32(json.dumps([d['cams'], d['names']] if 'names' in d else d['cams']).encode()):08x}"

    # ── their pictures ──
    def _path(self, key: tuple[str, str, int]) -> Path:
        cam, kind, at = key
        return self.root / "t" / str(at // DAY) / f"{cam}_{kind}_{at}.jpg"

    def _next(self, now: float) -> tuple[Camera, str, int, int] | None:
        """The event whose picture is made next: one that somebody waits for, else the newest without one."""
        cams = {c.id: c for c in self.cams}

        def job(key: tuple[str, str, int]) -> tuple[Camera, str, int, int] | None:
            cam, kind, at = key
            if key in self._have or cam not in cams or TYPES[kind] in self.hidden or self._tries.get(key, 0) >= TRIES or at + SEEN_AFTER_S + FILED_S > now:
                return None
            seconds = next((s for a, k, s in self._days[at // DAY]["cams"].get(cam, []) if (a, k) == (at, kind)), None)
            return (cams[cam], kind, at, seconds) if seconds else None

        while self._wanted:
            if found := job(self._wanted.popitem()[0]):
                return found
        if not self.works or self.reader.busy():
            return None
        for day in sorted(self._days, reverse=True):
            for at, kind, cam in sorted(((e[0], e[1], c) for c, events in self._days[day]["cams"].items() if c in cams for e in events), reverse=True):
                if found := job((cam, kind, at)):
                    return found
        return None

    async def _draw(self) -> None:
        while True:
            self._work.clear()
            found = self._next(time.time())
            if found is None:
                try:
                    await asyncio.wait_for(self._work.wait(), 5)
                except asyncio.TimeoutError:
                    pass
                continue
            cam, kind, at, seconds = found
            key = (cam.id, kind, at)
            self._tries[key] = self._tries.get(key, 0) + 1
            try:
                got = await self.reader.one(cam.channel, round((at + min(SEEN_AFTER_S, seconds / 2)) * 1000))
                if got.frames:
                    await asyncio.to_thread(self._save, cam, key, got)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("No picture of %s: %s: %s", key, type(err).__name__, err)
                await asyncio.sleep(3)

    def _save(self, cam: Camera, key: tuple[str, str, int], got: Keys) -> None:
        frame = KeyDecoder(CODEC[got.codec], None).decode(got.frames[0][1])
        if frame is None:
            return
        buf = io.BytesIO()
        upright(frame, cam.cell, cam.rotate).save(buf, "JPEG", quality=72, optimize=True)
        write_atomic(self._path(key), buf.getvalue())
        self._have.add(key)

    def _expire(self, now: float) -> None:
        oldest = int(now // DAY) - self.keep
        for day in [d for d in self._days if d < oldest]:
            del self._days[day]
            self.revs.pop(str(day), None)
            (self.root / "e" / f"{day}.json").unlink(missing_ok=True)
        for kept in ("t", "v"):
            for p in (self.root / kept).glob("*"):
                if p.name.isdigit() and int(p.name) < oldest:
                    shutil.rmtree(p, ignore_errors=True)
        self._have = {k for k in self._have if k[2] // DAY >= oldest}
        self._tries = {k: n for k, n in self._tries.items() if k[2] // DAY >= oldest}
