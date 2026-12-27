"""The timeline's pictures: contact sheets on disk that a page can show without asking anything of the cameras.

One picture every 10 seconds would be 8,640 files a day for each camera. Packed into sheets, a page gets twelve moments
with one request and one decode, and draws any of them straight from memory. That is what makes sliding smooth.

Four levels, so a fast slide over a whole day needs a handful of files and a slow one gets every picture:

    level  a picture every  in one sheet    kept (keep_for)
    2      10 s             12 (2 min)      at most 7 days
    1      1 min            12 (12 min)     at most 14 days
    h      5 min            12 (1 h)        as long as the options say
    o      15 min           24 (6 h)        as long as the options say (half size)

All but the overview have the same size, so nothing jumps on the screen when a slide goes from one level to another.

Everything is counted in epoch seconds (cell = t // step, sheet = cell // cells), so there are no time zones or summer
time in the file names: f/<camera>/<level>/<UTC day>/<sheet>.jpg. A cell shows the first picture at or after its start.

Cells are whole JPEG blocks (16 x 16), so neighbours don't bleed into each other and re-saving a sheet costs nothing.
A sheet still being filled is rewritten in place; pages add the number of filled cells to its address, because browsers
may keep it. Which cells exist is in i/<UTC day>.json, always written after
the pictures.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

_LOGGER = logging.getLogger("nvr_timeline.sheets")
DAY = 86400
MAX_OPEN = 60  # sheets in memory (up to 8 MB each): the ones being filled live, and a few more


@dataclass(frozen=True)
class Level:
    name: str
    step: int  # seconds between pictures
    cells: int  # pictures in a sheet
    scale: int  # its pictures are the camera's cell divided by this
    flush_cells: int  # a sheet being filled is saved every so many new pictures
    quality: int = 55

    @property
    def span(self) -> int:
        return self.step * self.cells


LEVELS = {lv.name: lv for lv in (
    Level("2", 10, 12, 1, 3),
    Level("1", 60, 12, 1, 1),
    Level("h", 300, 12, 1, 1),
    Level("o", 900, 24, 2, 1, 60),
)}
MOST_DAYS = {"2": 7, "1": 14}  # of the fine ones, which take the room


def keep_for(days: int) -> dict[str, int]:
    """How many days each level is kept."""
    return {name: min(days, MOST_DAYS.get(name, days)) for name in LEVELS}


def geometry(cell: tuple[int, int], level: Level) -> tuple[int, int, int]:
    """(picture width, picture height, columns) of a level's sheets: the columns that make the sheet closest to 3:2."""
    w, h = cell[0] // level.scale, cell[1] // level.scale
    best = min((c for c in range(1, level.cells + 1) if level.cells % c == 0),
               key=lambda c: abs((c * w) / (level.cells // c * h) - 1.5))
    return w, h, best


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")  # two may write it at once
    tmp.write_bytes(data)
    os.replace(tmp, path)


def to_ranges(bits: bytearray) -> list[list[int]]:
    """[[first, last], ...] of the set bits."""
    out, start = [], None
    for i in range(len(bits) * 8 + 1):
        on = i < len(bits) * 8 and bits[i >> 3] >> (i & 7) & 1
        if on and start is None:
            start = i
        elif not on and start is not None:
            out.append([start, i - 1])
            start = None
    return out


class Coverage:
    """Which cells are on disk: a bitmap per camera, level and UTC day."""

    def __init__(self) -> None:
        self._bits: dict[tuple[str, str, int], bytearray] = {}

    def _at(self, cam: str, level: Level, cell: int) -> tuple[tuple[str, str, int], int]:
        per_day = DAY // level.step
        return (cam, level.name, cell // per_day), cell % per_day

    def has(self, cam: str, level: Level, cell: int) -> bool:
        key, i = self._at(cam, level, cell)
        bits = self._bits.get(key)
        return bool(bits and bits[i >> 3] >> (i & 7) & 1)

    def add(self, cam: str, level: Level, cells) -> set[int]:
        """-> the UTC days that changed."""
        days = set()
        for cell in cells:
            key, i = self._at(cam, level, cell)
            bits = self._bits.setdefault(key, bytearray((DAY // level.step + 7) // 8))
            if not bits[i >> 3] >> (i & 7) & 1:
                bits[i >> 3] |= 1 << (i & 7)
                days.add(key[2])
        return days

    def day(self, day: int) -> dict:
        out: dict[str, dict] = {}
        for (cam, level, d), bits in list(self._bits.items()):
            if d == day and (r := to_ranges(bits)):
                out.setdefault(cam, {})[level] = r
        return out

    def load_day(self, day: int, cams: dict) -> None:
        for cam, levels in cams.items():
            for name, ranges in levels.items():
                if name in LEVELS:
                    first = day * (DAY // LEVELS[name].step)
                    self.add(cam, LEVELS[name], (first + i for a, b in ranges for i in range(a, b + 1)))

    def drop(self, cam: str, level: str, day: int) -> None:
        self._bits.pop((cam, level, day), None)

    def days(self, level: str | None = None) -> set[int]:
        return {k[2] for k in list(self._bits) if level in (None, k[1])}


class _Sheet:
    def __init__(self, path: Path, cell: tuple[int, int, int], level: Level, number: int) -> None:
        self.path, self.level, self.number = path, level, number
        self.w, self.h, self.cols = cell
        self.size = (self.w * self.cols, self.h * (level.cells // self.cols))
        self.image: Image.Image | None = None
        self.new: set[int] = set()  # cells pasted since the last save
        self.touched = time.monotonic()
        self.bytes = 0

    def paste(self, cell: int, picture: Image.Image) -> None:
        if self.image is None:
            self.image = Image.new("RGB", self.size)
            try:
                with Image.open(self.path) as old:
                    if old.size == self.size:
                        self.image.paste(old.convert("RGB"))
            except FileNotFoundError:
                pass
            except OSError as err:
                _LOGGER.warning("%s is unreadable (%s): started again", self.path, err)
        row, col = divmod(cell - self.number * self.level.cells, self.cols)
        self.image.paste(picture, (col * self.w, row * self.h))
        self.new.add(cell)
        self.touched = time.monotonic()

    def save(self) -> set[int]:
        buf = io.BytesIO()
        self.image.save(buf, "JPEG", quality=self.level.quality, optimize=True)
        write_atomic(self.path, buf.getvalue())
        done, self.new, self.bytes = self.new, set(), buf.tell()
        return done


class Store:
    def __init__(self, root: Path, keep_days: int = 30) -> None:
        self.root = root
        self.keep = keep_for(keep_days)
        self.full = False  # the disk is: nothing more is taken
        self.cells: dict[str, tuple[int, int]] = {}
        self.coverage = Coverage()
        self._open: dict[tuple[str, str, int], _Sheet] = {}
        self._changed_days: set[int] = set()
        self._lock = threading.RLock()
        self.saved = self.saved_bytes = 0

    def set_cameras(self, cells: dict[str, tuple[int, int]]) -> None:
        with self._lock:
            self.cells = dict(cells)

    def load(self) -> None:
        for p in sorted((self.root / "i").glob("*.json")):
            try:
                self.coverage.load_day(int(p.stem), json.loads(p.read_text()))
            except (ValueError, OSError) as err:
                _LOGGER.warning("%s is unreadable (%s)", p, err)

    def has(self, cam: str, level: str, cell: int) -> bool:
        lv = LEVELS[level]
        with self._lock:
            if self.coverage.has(cam, lv, cell):
                return True
            sheet = self._open.get((cam, level, cell // lv.cells))
            return bool(sheet and cell in sheet.new)

    def wants(self, cam: str, t: float) -> bool:
        """Would a picture of this moment fill an empty cell?"""
        return not self.full and any(not self.has(cam, k, int(t // lv.step)) for k, lv in LEVELS.items())

    def put(self, cam: str, t: float, picture: Image.Image, levels=tuple(LEVELS)) -> bool:
        """An upright picture of this moment, in the camera's cell size. Fills the cells that are still empty."""
        used = False
        with self._lock:
            for name in levels:
                lv = LEVELS[name]
                cell = int(t // lv.step)
                if self.has(cam, name, cell):
                    continue
                w, h, cols = geometry(self.cells[cam], lv)
                pic = picture if picture.size == (w, h) else picture.resize((w, h), Image.BOX if lv.scale > 1 else Image.BILINEAR)
                number = cell // lv.cells
                key = (cam, name, number)
                if key not in self._open:
                    self._open[key] = _Sheet(self.path(cam, name, number), (w, h, cols), lv, number)
                self._open[key].paste(cell, pic)
                used = True
            if len(self._open) > MAX_OPEN:
                self._close_oldest()
        return used

    def _close_oldest(self) -> None:
        """Save and forget the sheets that were filled longest ago, but not the ones of this moment."""
        now = time.time()
        past = [(sheet.touched, key) for key, sheet in self._open.items() if (key[2] + 1) * sheet.level.span <= now]
        for _, key in sorted(past)[: MAX_OPEN // 3]:
            sheet = self._open.pop(key)
            if sheet.new:
                self._save(key, sheet)

    def _save(self, key: tuple[str, str, int], sheet: _Sheet) -> None:
        try:
            self._changed_days |= self.coverage.add(key[0], sheet.level, sheet.save())
            self.saved += 1
            self.saved_bytes += sheet.bytes
        except OSError as err:
            _LOGGER.error("can't save %s: %s", sheet.path, err)

    def path(self, cam: str, level: str, number: int) -> Path:
        return self.root / "f" / cam / level / str(number * LEVELS[level].span // DAY) / f"{number}.jpg"

    def tick(self, now: float | None = None, everything: bool = False) -> set[int]:
        """Save what is due and forget sheets nobody is filling. -> the UTC days whose coverage changed."""
        now = time.time() if now is None else now
        with self._lock:
            sheets = list(self._open.items())
        for key, sheet in sheets:
            cam, name, number = key
            lv = sheet.level
            with self._lock:
                over = (number + 1) * lv.span <= now - 15
                idle = time.monotonic() - sheet.touched
                full = len(sheet.new) and all(self.has(cam, name, number * lv.cells + i) for i in range(lv.cells))
                if sheet.new and (everything or full or len(sheet.new) >= lv.flush_cells or idle > 20):
                    self._save(key, sheet)
                if not sheet.new and over and idle > 60:
                    self._open.pop(key, None)
        with self._lock:
            days, self._changed_days = self._changed_days, set()
        for day in days:
            write_atomic(self.root / "i" / f"{day}.json", json.dumps(self.coverage.day(day), separators=(",", ":")).encode())
        return days

    def expire(self, now: float | None = None) -> int:
        """Delete the days that are older than their level is kept."""
        today = int((time.time() if now is None else now) // DAY)
        gone, days = 0, set()
        for cam_dir in (self.root / "f").glob("*"):
            for name in LEVELS:
                for d in (cam_dir / name).glob("*"):
                    if d.name.isdigit() and int(d.name) < today - self.keep[name]:
                        shutil.rmtree(d, ignore_errors=True)
                        with self._lock:
                            self.coverage.drop(cam_dir.name, name, int(d.name))
                        days.add(int(d.name))
                        gone += 1
        self._rewrite(days)
        return gone

    def make_room(self, least: int, free=lambda p: shutil.disk_usage(p).free) -> int:
        """Never fill the disk: while less than `least` bytes are free, the oldest days of the finest pictures go. -> days deleted"""
        gone = 0
        for name in LEVELS:
            for day in sorted(self.coverage.days(name))[:-1]:  # not the last one, which is being filled
                if free(self.root) >= least:
                    break
                for cam_dir in (self.root / "f").glob("*"):
                    shutil.rmtree(cam_dir / name / str(day), ignore_errors=True)
                    with self._lock:
                        self.coverage.drop(cam_dir.name, name, day)
                self._rewrite({day})
                gone += 1
        self.full = free(self.root) < least
        return gone

    def _rewrite(self, days: set[int]) -> None:
        for day in days:
            left = self.coverage.day(day)
            path = self.root / "i" / f"{day}.json"
            if left:
                write_atomic(path, json.dumps(left, separators=(",", ":")).encode())
            else:
                path.unlink(missing_ok=True)
