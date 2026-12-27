"""Files saved to the viewer's device: names, dates, and how long they are kept."""

from __future__ import annotations

import os
import struct
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

from exports import Exports, clean_title, file_name, image_type, jpeg_with_time, local_time  # noqa: E402
from rig import A_START, ms  # noqa: E402

START_MS = ms(A_START)
JPEG = bytes.fromhex("ffd8ffe000104a46494600010100000100010000") + b"\xff\xdb" + bytes(70) + b"\xff\xd9"


def test_names_dates_and_the_snapshot_time():
    assert clean_title(" Side  Gate/../\n ") == "Side Gate" and clean_title(None) == "" and len(clean_title("x" * 99)) == 60
    when = local_time(START_MS + 20_000, -5 * 3600)
    assert when == datetime(2026, 10, 19, 10, 0, 21)
    assert file_name("Side Gate", when, "mp4") == "Side Gate 2026-10-19 10-00-21.mp4"
    stamped = jpeg_with_time(JPEG, when)
    assert stamped[:2] == b"\xff\xd8" and stamped[2:4] == b"\xff\xe0"  # the JFIF segment stays first
    at = 4 + struct.unpack(">H", JPEG[4:6])[0]
    assert stamped[at : at + 2] == b"\xff\xe1" and stamped[at + 4 : at + 10] == b"Exif\x00\x00"
    assert stamped.count(b"2026:10:19 10:00:21\x00") == 1 and stamped.endswith(JPEG[at:])
    assert jpeg_with_time(stamped, when) == stamped and jpeg_with_time(b"\x89PNG", when) == b"\x89PNG"
    assert image_type(JPEG) == "jpg" and image_type(b"\x89PNG\r\n\x1a\nxx") == "png" and image_type(b"GIF89a") is None


def test_files_wait_their_time_then_go(tmp_path):
    ex = Exports(str(tmp_path / "x"), ttl_s=60)
    ex.clear()
    item = ex.add(b"abc", "Side Gate 2026-10-19 10-00-21.jpg", "image/jpeg")
    assert ex.get(item.id) is item and open(item.path, "rb").read() == b"abc" and item.path.endswith(".jpg")
    assert ex.get("../../etc") is None
    ex.prune(now=item.created + 61)
    assert ex.get(item.id) is None and not os.path.exists(item.path)
