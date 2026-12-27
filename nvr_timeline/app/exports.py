"""Files for the viewer's device: what the page downloads.

- A part of the recordings (cut.py): the camera's own stream, not re-encoded.
- A snapshot is the frame on the viewer's screen (the browser grabs it). It is stored here only so that it
  downloads like any file: the Home Assistant app saves an http(s) download under the server's file name, while a
  page-made (blob) file would get a random name.
Files are named "<camera> <YYYY-MM-DD> <HH-MM-SS>.<ext>" at the NVR's local time of their first frame, carry that
time (EXIF / MP4 creation time, so galleries file them under it), and are kept EXPORT_TTL_S.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import struct
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

EXPORT_TTL_S = 30 * 60
MAX_SNAPSHOT_BYTES = 20_000_000
ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,40}$")
_TITLE_DROP = re.compile(r"[^A-Za-z0-9 ._,()&'+-]+")


@dataclass
class Export:
    id: str
    path: str
    filename: str
    content_type: str
    created: float
    size: int


class Exports:
    """Files waiting to be downloaded, in their own folder (emptied at start; each removed after the TTL)."""

    def __init__(self, folder: str, ttl_s: float = EXPORT_TTL_S) -> None:
        self.folder = folder
        self.ttl_s = ttl_s
        self.items: dict[str, Export] = {}

    def clear(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
        os.makedirs(self.folder, exist_ok=True)
        self.items.clear()

    def add(self, data: bytes, filename: str, content_type: str) -> Export:
        self.prune()
        os.makedirs(self.folder, exist_ok=True)
        eid = secrets.token_urlsafe(12)
        ext = os.path.splitext(filename)[1].lower()
        path = os.path.join(self.folder, eid + ext)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        item = Export(eid, path, filename, content_type, time.time(), len(data))
        self.items[eid] = item
        return item

    def adopt(self, path: str, filename: str, content_type: str) -> Export:
        """A file that was written elsewhere on this disk (cut.py)."""
        self.prune()
        eid = secrets.token_urlsafe(12)
        to = os.path.join(self.folder, eid + os.path.splitext(filename)[1].lower())
        os.replace(path, to)
        item = Export(eid, to, filename, content_type, time.time(), os.path.getsize(to))
        self.items[eid] = item
        return item

    def get(self, eid: str) -> Export | None:
        self.prune()
        return self.items.get(eid) if ID_RE.match(eid or "") else None

    def prune(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for eid, item in list(self.items.items()):
            if now - item.created > self.ttl_s:
                del self.items[eid]
                try:
                    os.remove(item.path)
                except OSError:
                    pass


def clean_title(title: object) -> str:
    """A camera name fit for a file name (letters, digits, spaces and a little punctuation; at most 60)."""
    if not isinstance(title, str):
        return ""
    t = " ".join(_TITLE_DROP.sub(" ", title).split()).strip(" .")
    return t[:60].strip(" .")


def local_time(t_ms: int, utc_offset_s: int) -> datetime:
    """The NVR's local time (as printed on the picture) of an epoch-ms moment."""
    return datetime.fromtimestamp(t_ms / 1000, timezone.utc).replace(tzinfo=None) + timedelta(seconds=utc_offset_s)


def file_name(title: str, when: datetime, ext: str) -> str:
    return f"{title} {when:%Y-%m-%d %H-%M-%S}.{ext}"


def jpeg_with_time(data: bytes, when: datetime) -> bytes:
    """The JPEG with an EXIF DateTimeOriginal (the NVR's local time), unless it already has EXIF. The EXIF segment
    goes right after the start, or after a JFIF segment (browsers write one first)."""
    if data[:2] != b"\xff\xd8":
        return data
    at = 2
    if data[2:4] == b"\xff\xe0" and len(data) >= 6:
        at = 4 + struct.unpack(">H", data[4:6])[0]
    if data[at : at + 2] == b"\xff\xe1" or at > len(data):
        return data
    stamp = when.strftime("%Y:%m:%d %H:%M:%S").encode("ascii") + b"\x00"  # 20 bytes
    # TIFF (big endian): IFD0 = {DateTime, ExifIFD pointer}; Exif IFD = {DateTimeOriginal, DateTimeDigitized}.
    ifd0_at = 8
    ifd0_len = 2 + 2 * 12 + 4
    exif_at = ifd0_at + ifd0_len
    exif_len = 2 + 2 * 12 + 4
    data_at = exif_at + exif_len
    tiff = b"MM" + struct.pack(">HI", 42, ifd0_at)
    tiff += struct.pack(">H", 2)
    tiff += struct.pack(">HHII", 0x0132, 2, 20, data_at)  # DateTime
    tiff += struct.pack(">HHII", 0x8769, 4, 1, exif_at)  # Exif IFD
    tiff += struct.pack(">I", 0)
    tiff += struct.pack(">H", 2)
    tiff += struct.pack(">HHII", 0x9003, 2, 20, data_at)  # DateTimeOriginal
    tiff += struct.pack(">HHII", 0x9004, 2, 20, data_at)  # DateTimeDigitized
    tiff += struct.pack(">I", 0)
    tiff += stamp
    app1 = b"Exif\x00\x00" + tiff
    return data[:at] + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + data[at:]


def image_type(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return None


def new_id() -> str:
    return secrets.token_urlsafe(9)
