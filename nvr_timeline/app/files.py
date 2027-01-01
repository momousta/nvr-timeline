"""What the user's own automations save of the cameras: photos, GIFs and videos. It is the list of what happened then, instead of the
recorder's own.

media/snapshots/<camera>/<what>_<YYYYMMDD>_<HHMMSS>.gif, .mp4, .jpg or _snapshot.jpg: the same beginning is the same event. A .txt with
that beginning says who or what it was ("2 people"). This app only reads there.

What is saved on a schedule (snapshot_..., hourly_...) isn't an event. Of a camera without a recorder every one of these photos and videos
is also a picture for the time track, and so is _stills/<camera>.jpg, which may be saved over again and again. (Unless this app records it:
then they all come from there.)
"""

from __future__ import annotations

import bisect
import io
import json
import logging
import os
import re
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import av
from PIL import Image, ImageOps

from discover import Camera
from sheets import DAY, LEVELS, Store, write_atomic

_LOGGER = logging.getLogger("nvr_timeline.files")
NAME = re.compile(r"([a-z][a-z0-9_]*?)_(\d{8}_\d{6})(_snapshot)?\.(gif|jpg|mp4|txt)")
EVENT = re.compile(r"([a-z][a-z0-9_]*)_(\d{9,11})")
SCHEDULED = {"snapshot", "hourly"}
FLAG = {"gif": "g", "jpg": "j", "mp4": "v", "txt": "t"}
ENDING = {"s": "_snapshot.jpg", "j": ".jpg", "g": ".gif", "v": ".mp4", "t": ".txt"}  # in the order in which they make the small picture
SHARE_S = 75  # two cameras see the same car: its name goes to both
LONGEST_NAME = 80
SMALL, QUALITY = (480, 480), 72  # two columns on a phone
LOOK_S, STILLS_S = 2.0, 10.0
WRITTEN_S = 2.0  # a file that was touched more recently may still be growing
RETRY_S = (5, 20, 120, 3600)
STILL_LEVELS = ("1", "h", "o")  # (a photo is only one moment of ten seconds)


class Files:
    """`changed()`: called when the list did."""

    def __init__(self, media: Path, root: Path, store: Store, changed: Callable[[], None] = lambda: None) -> None:
        self.media, self.root, self.store, self.changed = media, root / "c", store, changed
        self.tz = ZoneInfo(os.environ.get("TZ") or "UTC")
        self.cams: list[Camera] = []
        self.revs: dict[str, str] = {}  # UTC day -> its list's version
        self._days: dict[int, dict[str, list]] = {}
        self._found: dict[str, dict[tuple[int, str], tuple[str, str]]] = {}  # camera -> (epoch s, what) -> (its time as it is written, its files)
        self._names: dict[Path, tuple[int, str]] = {}  # .txt -> (when it was written, what it says)
        self._seconds: dict[tuple[str, str], float] = {}  # (camera, event) -> how long its video is
        self._measured = False  # some of that isn't on the list yet
        self._small: dict[str, set[str]] = {}
        self._mtime: dict[str, int] = {}
        self._again: dict[tuple[str, str], tuple[int, float]] = {}  # event -> (tries, not before)
        self._stills_of: dict[str, int] = {}
        self._still_at: dict[str, float] = {}
        self._done: set[str] = set()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def use(self, cams: list[Camera]) -> None:
        self.cams = cams
        if not self._threads:
            self._threads = [threading.Thread(target=self._loop, args=a, daemon=True, name=a[0].__name__) for a in ((self._look, LOOK_S), (self._stills, STILLS_S))]
            for t in self._threads:
                t.start()

    def close(self) -> None:
        self._stop.set()

    def _loop(self, work: Callable[[], None], pause: float) -> None:
        while not self._stop.is_set():
            try:
                work()
            except Exception as err:  # noqa: BLE001  (a folder that is gone, a camera that is: the next look goes on)
                _LOGGER.warning("%s: %s", type(err).__name__, err)
            self._stop.wait(pause)

    # ── for the page ──
    def day(self, day: int) -> dict[str, list]:
        """camera -> [[start (epoch s), what, seconds of its video (0: it has none), 0, who or what it was, its files (FLAG)]]"""
        return self._days.get(day, {})

    def path(self, cam: str, name: str, ending: str) -> Path | None:
        """An event's file."""
        m = EVENT.fullmatch(name)
        stamp, files = self._found.get(cam, {}).get((int(m[2]), m[1]), ("", "")) if m else ("", "")
        flag = next((f for f in files if ENDING[f].endswith(f".{ending}")), None)
        return self.media / cam / f"{m[1]}_{stamp}{ENDING[flag]}" if flag else None

    def picture(self, cam: str, name: str) -> Path | None:
        """Its small picture."""
        return self.root / cam / f"{name}.jpg" if name in self._small.get(cam, ()) else None

    # ── the list ──
    def _look(self) -> None:
        more = True
        while (more or self._measured) and not self._stop.is_set():
            if self._scan() or self._measured:
                self._measured = False
                self._list()
            more = self._draw(time.monotonic() + LOOK_S)

    def _scan(self) -> bool:
        changed = False
        for cam in self.cams:
            folder = self.media / cam.id
            try:
                mtime = folder.stat().st_mtime_ns
            except OSError:
                continue
            if self._mtime.get(cam.id) == mtime:
                continue
            self._mtime[cam.id] = mtime
            found: dict[tuple[int, str], tuple[str, str]] = {}
            with os.scandir(folder) as entries:
                for e in entries:
                    m = NAME.fullmatch(e.name)
                    at = self._when(m[2]) if m and m[1] not in SCHEDULED else None
                    if at is None:
                        continue
                    if m[4] == "txt":
                        self._read_name(Path(e.path), e.stat().st_mtime_ns)
                    files = found.get((at, m[1]), ("", ""))[1] + ("s" if m[3] else FLAG[m[4]])
                    found[at, m[1]] = m[2], "".join(sorted(files, key="sjgvt".index))
            found = {k: v for k, v in found.items() if v[1] != "t"}
            changed |= found != self._found.get(cam.id)
            self._found[cam.id] = found
        for cid in set(self._found) - {c.id for c in self.cams}:
            del self._found[cid]
            changed = True
        return changed

    def _when(self, stamp: str) -> int | None:
        try:
            return int(datetime.strptime(stamp, "%Y%m%d_%H%M%S").replace(tzinfo=self.tz).timestamp())
        except ValueError:
            return None

    def _read_name(self, path: Path, mtime: int) -> None:
        if self._names.get(path, (0, ""))[0] != mtime:
            try:
                self._names[path] = mtime, " ".join(path.read_text(encoding="utf-8", errors="replace").split())[:LONGEST_NAME]
            except OSError:
                pass

    def _list(self) -> None:
        def name_of(cam: str, kind: str, stamp: str, files: str) -> str:
            return self._names.get(self.media / cam / f"{kind}_{stamp}.txt", (0, ""))[1] if "t" in files else ""

        cars = sorted((at, name) for cam, found in self._found.items() for (at, kind), (stamp, files) in found.items() if kind == "car" and (name := name_of(cam, kind, stamp, files)))
        days: dict[int, dict[str, list]] = {}
        for cam, found in self._found.items():
            for (at, kind), (stamp, files) in sorted(found.items()):
                name = name_of(cam, kind, stamp, files)
                if not name and kind == "car":
                    near = cars[bisect.bisect_left(cars, (at - SHARE_S, "")) : bisect.bisect_right(cars, (at + SHARE_S, "\uffff"))]
                    name = min(near, key=lambda c: abs(c[0] - at), default=(0, ""))[1]
                days.setdefault(at // DAY, {}).setdefault(cam, []).append([at, kind, self._seconds.get((cam, f"{kind}_{at}"), 0), 0, name, files.replace("t", "")])
        self.revs = {str(d): f"{zlib.crc32(json.dumps(cams, sort_keys=True).encode()):08x}" for d, cams in days.items()}
        self._days = days
        self.changed()

    # ── their small pictures, and how long the videos are ──
    def _draw(self, until: float) -> bool:
        """The newest first, for as long as that. -> there is more to do"""
        for cam, found in list(self._found.items()):
            want = {f"{kind}_{at}": (at, self.media / cam / f"{kind}_{stamp}", files) for (at, kind), (stamp, files) in found.items()}
            have = self._small.setdefault(cam, {p.stem for p in (self.root / cam).glob("*.jpg")})
            for name in have - want.keys():
                (self.root / cam / f"{name}.jpg").unlink(missing_ok=True)
                have.discard(name)
            unknown = {n for n, (_, _, files) in want.items() if "v" in files and (cam, n) not in self._seconds}
            for name in sorted(want.keys() - have | unknown, key=lambda n: -want[n][0]):
                tries, after = self._again.get((cam, name), (0, 0.0))
                if time.monotonic() < after:
                    continue
                if self._stop.is_set() or time.monotonic() > until:
                    return True
                _, begin, files = want[name]
                try:
                    if name not in have:
                        first = next(f for f in ENDING if f in files)
                        write_atomic(self.root / cam / f"{name}.jpg", _small(_written(begin.with_name(begin.name + ENDING[first]))))
                        have.add(name)
                    if name in unknown:
                        with av.open(str(_written(begin.with_name(f"{begin.name}.mp4")))) as c:
                            self._seconds[cam, name] = round((c.duration or 0) / av.time_base, 1)
                        self._measured = True
                    self._again.pop((cam, name), None)
                except Exception as err:  # noqa: BLE001  (not written to its end yet, or broken)
                    if tries == 2:
                        _LOGGER.info("No small picture of %s/%s yet: %s", cam, name, err)
                    self._again[cam, name] = tries + 1, time.monotonic() + RETRY_S[min(tries, len(RETRY_S) - 1)]
                self._stop.wait(0.01)
        return False

    # ── pictures for the time track, of cameras that nobody records ──
    def _stills(self) -> None:
        asleep = [c for c in self.cams if c.records is None]
        for work in (self._latest, self._photos):
            for cam in asleep:
                work(cam)

    def _latest(self, cam: Camera) -> None:
        """The one that is saved over the last one, a moment after it was taken."""
        path = self.media / "_stills" / f"{cam.id}.jpg"
        at = path.stat().st_mtime if path.exists() else 0.0
        if not at or time.time() - at < 1 or self._still_at.get(cam.id) == at:  # none, being written, or known
            return
        self._still_at[cam.id] = at
        with Image.open(path) as img:
            self.store.put(cam.id, at, ImageOps.fit(img.convert("RGB"), cam.cell), STILL_LEVELS)

    def _photos(self, cam: Camera) -> None:
        folder = self.media / cam.id
        try:
            mtime = folder.stat().st_mtime_ns
        except OSError:
            return
        if self._stills_of.get(cam.id) == mtime:
            return
        oldest, waiting, todo = time.time() - self.store.keep["h"] * DAY, False, []
        with os.scandir(folder) as entries:
            for e in entries:
                m = NAME.fullmatch(e.name)
                if e.path in self._done or not m or m[4] not in ("jpg", "mp4") or (at := self._when(m[2])) is None:
                    continue
                if at < oldest:
                    self._done.add(e.path)
                elif time.time() - e.stat().st_mtime < 5:
                    waiting = True
                else:
                    todo.append((at, e.path, m[4]))
        for at, path, ending in sorted(todo, reverse=True):
            if self._stop.is_set():
                return
            try:
                self._video(cam, at, path) if ending == "mp4" else self._photo(cam, at, path)
            except Exception as err:  # noqa: BLE001
                _LOGGER.info("%s skipped: %s", path, err)
            self._done.add(path)
            time.sleep(0.02)
        if not waiting:
            self._stills_of[cam.id] = mtime

    def _levels(self, at: float, names: tuple[str, ...]) -> tuple[str, ...]:
        """Those that still keep a picture of this moment."""
        return tuple(k for k in names if at > time.time() - (self.store.keep[k] - 1) * DAY)

    def _lacks(self, cam: str, at: float, levels: tuple[str, ...]) -> bool:
        return any(not self.store.has(cam, k, int(at // LEVELS[k].step)) for k in levels)

    def _photo(self, cam: Camera, at: float, path: str) -> None:
        levels = self._levels(at, STILL_LEVELS)
        if self._lacks(cam.id, at, levels):
            with Image.open(path) as img:
                img.draft("RGB", cam.cell)
                self.store.put(cam.id, at, ImageOps.fit(img.convert("RGB"), cam.cell), levels)

    def _video(self, cam: Camera, at: float, path: str) -> None:
        levels = self._levels(at, tuple(LEVELS))
        with av.open(path) as c:
            whole = max(1, int((c.duration or 0) / av.time_base) - 9)  # (its last seconds may have no key frame of their own)
            if not any(self._lacks(cam.id, at + s, levels) for s in range(0, whole, 10)):
                return
            video = c.streams.video[0]
            video.codec_context.skip_frame = "NONKEY"
            for f in c.decode(video):
                if self._lacks(cam.id, at + (f.time or 0), levels):
                    self.store.put(cam.id, at + (f.time or 0), ImageOps.fit(f.to_image(), cam.cell), levels)


def _written(path: Path) -> Path:
    if time.time() - path.stat().st_mtime < WRITTEN_S:
        raise RuntimeError("still being written")
    return path


def _small(path: Path) -> bytes:
    """Of a photo, or of the first picture of a GIF or video."""
    if path.suffix == ".mp4":
        with av.open(str(path)) as c:
            img = next(c.decode(video=0)).to_image()
    else:
        with Image.open(path) as f:
            f.draft("RGB", SMALL)
            img = ImageOps.exif_transpose(f).convert("RGB")
    img.thumbnail(SMALL, Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=QUALITY, optimize=True)
    return buf.getvalue()
