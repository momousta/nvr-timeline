"""The time track: its pictures on disk, the gaps, and reading keyframes from a recorder's recordings."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import timezone
from fractions import Fraction

import av
import pytest
from aiohttp.test_utils import TestServer
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import fake_baichuan as fb  # noqa: E402
import fakes  # noqa: E402
import past  # noqa: E402
from discover import Camera  # noqa: E402
from past import Job, KeyReader, Keys, Past, moment, newest_gap  # noqa: E402
from reolink import NvrClient, load_credentials  # noqa: E402
from rig import A_START, B_START, listed, ms, name  # noqa: E402
from sheets import DAY, LEVELS, Store, geometry  # noqa: E402

T0 = 20000 * DAY  # a UTC midnight
CELL = (448, 256)


def camera(channel: int = 0, **more) -> Camera:
    return Camera(f"ch{channel}", channel, f"Camera {channel}", True, (896, 512), (3840, 2160), "", "", **more)


def store(tmp_path, *ids, keep_days=30):
    s = Store(tmp_path, keep_days)
    s.set_cameras(dict.fromkeys(ids or ("ch0",), CELL))
    return s


def solid(colour, size=CELL):
    return Image.new("RGB", size, colour)


def seen(path, cell, index):
    """The colour in the middle of a sheet's cell."""
    w, h, cols = cell
    with Image.open(path) as img:
        return img.convert("RGB").getpixel((index % cols * w + w // 2, index // cols * h + h // 2))


def near(a, b):
    return all(abs(x - y) < 12 for x, y in zip(a, b))


# ── pictures on disk ──
def test_a_picture_lands_in_its_cell_on_every_level(tmp_path):
    s = store(tmp_path)
    s.put("ch0", T0 + 7 * 60 + 23, solid((200, 30, 30)))  # 00:07:23
    s.tick(everything=True)
    for level, sheet, index in (("2", (7 * 60 + 23) // 120, 8), ("1", 0, 7), ("h", 0, 1), ("o", 0, 0)):
        lv = LEVELS[level]
        path = s.path("ch0", level, T0 // lv.span + sheet)
        assert near(seen(path, geometry(CELL, lv), index), (200, 30, 30)), level
        assert near(seen(path, geometry(CELL, lv), index + 1), (0, 0, 0)), level
    assert s.coverage.day(20000)["ch0"] == {"2": [[44, 44]], "1": [[7, 7]], "h": [[1, 1]], "o": [[0, 0]]}


def test_a_sheet_goes_on_after_a_restart_and_the_first_picture_of_a_step_stays(tmp_path):
    s = store(tmp_path)
    s.put("ch0", T0 + 1, solid((200, 30, 30)))
    s.tick(everything=True)
    s = store(tmp_path)
    s.load()
    s.put("ch0", T0 + 5, solid((30, 30, 200)))  # same 10 seconds: ignored
    s.put("ch0", T0 + 12, solid((30, 200, 30)))
    s.tick(everything=True)
    path, cell = s.path("ch0", "2", T0 // 120), geometry(CELL, LEVELS["2"])
    assert near(seen(path, cell, 0), (200, 30, 30)) and near(seen(path, cell, 1), (30, 200, 30))
    assert s.coverage.day(20000)["ch0"]["2"] == [[0, 1]]


def test_pages_never_hear_of_a_picture_that_is_not_on_disk_yet(tmp_path):
    s = store(tmp_path)
    s.put("ch0", T0 + 1, solid((200, 30, 30)), ("2",))
    s.tick(T0 + 2)
    assert s.coverage.day(20000) == {} and not s.path("ch0", "2", T0 // 120).exists()
    s.put("ch0", T0 + 11, solid((200, 30, 30)), ("2",))
    s.put("ch0", T0 + 21, solid((200, 30, 30)), ("2",))
    assert s.tick(T0 + 22) == {20000} and s.coverage.day(20000)["ch0"]["2"] == [[0, 2]]


@pytest.mark.parametrize("keep_days, after, left", [(30, 8, {"1", "h", "o"}), (30, 15, {"h", "o"}), (30, 31, set()), (3, 4, set())])
def test_old_pictures_go_and_the_fine_ones_first(tmp_path, keep_days, after, left):
    s = store(tmp_path, keep_days=keep_days)
    s.put("ch0", T0, solid((1, 1, 1)))
    s.tick(everything=True)
    s.expire(T0 + after * DAY)
    again = store(tmp_path)
    again.load()
    assert set(again.coverage.day(20000).get("ch0", {})) == left


def test_a_nearly_full_disk_loses_the_oldest_fine_pictures_and_then_takes_no_more(tmp_path):
    s = store(tmp_path)
    for d in range(4):
        s.put("ch0", T0 + d * DAY, solid((1, 1, 1)))
    s.tick(everything=True)
    free = iter([10, 10, 60, 60, 60, 60, 60])
    assert s.make_room(50, lambda _: next(free)) == 2 and not s.full
    assert sorted(s.coverage.days("2")) == [20002, 20003] and len(s.coverage.days("1")) == 4
    assert not s.path("ch0", "2", T0 // 120).exists()
    s.make_room(50, lambda _: 10)
    assert s.full and not s.wants("ch0", T0 + 9 * DAY)
    s.make_room(50, lambda _: 60)
    assert s.wants("ch0", T0 + 9 * DAY)


def test_filling_a_long_past_keeps_few_sheets_open_and_loses_nothing(tmp_path):
    s = store(tmp_path)
    for i in range(200):
        s.put("ch0", T0 + i * 3600, solid((200, 30, 30)), ("h",))
        assert len(s._open) <= 61
    s.tick(everything=True)
    assert sum(b - a + 1 for d in range(20000, 20009) for a, b in s.coverage.day(d).get("ch0", {}).get("h", [])) == 200


@pytest.mark.parametrize("cell", [(448, 256), (768, 288), (256, 448), (512, 288)])
def test_cells_are_whole_jpeg_blocks(cell):
    for lv in LEVELS.values():
        w, h, _ = geometry(cell, lv)
        assert w % 8 == h % 8 == 0 and (lv.scale > 1 or w % 16 == h % 16 == 0)


# ── the gaps ──
def test_gaps_are_filled_newest_first_and_given_up_after_two_tries(tmp_path):
    s = store(tmp_path, "ch0", "ch1")
    both, tried = [camera(0), camera(1)], {}
    now = T0 + 3600
    first = newest_gap(s, both, "2", T0, now, tried)
    assert (first.cam.id, first.start, first.end) == ("ch0", T0 + 3300, T0 + 3600)
    s.coverage.add("ch0", LEVELS["2"], range((T0 + 3300) // 10, (T0 + 3600) // 10))
    assert newest_gap(s, both, "2", T0, now, tried).cam.id == "ch1"
    tried[newest_gap(s, both, "2", T0, now, tried).key] = 2
    assert newest_gap(s, both, "2", T0, now, tried).start == T0 + 3000
    coarse = newest_gap(s, both, "h", T0 - DAY, now, {})
    assert coarse.end == now and coarse.start <= now - 300


def test_a_keyframe_just_before_a_step_is_that_steps_picture():
    assert moment(T0 + 299.4, 300) == T0 + 300  # not the end of the five minutes before
    assert moment(T0 + 301.2, 300) == T0 + 301.2
    assert moment(T0 + 290, 300) == T0 + 290 and moment(T0 + 9.6, 10) == T0 + 9.6


def test_a_read_that_was_broken_off_goes_on_where_it_stopped(tmp_path):
    enc = av.CodecContext.create("libx264", "w")
    enc.width, enc.height, enc.pix_fmt, enc.time_base, enc.framerate, enc.gop_size = 896, 512, "yuv420p", Fraction(1, 25), Fraction(25), 1
    f = av.VideoFrame.from_image(solid((200, 30, 30), (896, 512)))
    f.pts = 0
    key = b"".join(bytes(p) for p in [*enc.encode(f), *enc.encode(None)])
    asked = []

    class Reader:
        async def read(self, channel, from_ms, to_ms, step_ms):
            asked.append(from_ms)
            first = len(asked) == 1
            return Keys("H264", [((T0 + k * 300) * 1000 - 500, key) for k in ((0, 1) if first else (2, 3))], broken_off=first)

    s = store(tmp_path)
    p, job = Past(s, Reader(), 7), Job(camera(), "h", T0, T0 + 1200)
    assert asyncio.run(p.fill(job)) == (2, True) and asyncio.run(p.fill(job)) == (2, False)
    assert asked == [T0 * 1000, (T0 + 600) * 1000]
    s.tick(everything=True)
    assert s.coverage.day(20000)["ch0"] == {"h": [[0, 3]], "o": [[0, 1]]}


def test_the_first_fill_is_over_once_nothing_is_missing(tmp_path, monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0.001))

    class Reader:
        async def read(self, *_):
            return Keys()  # nothing was recorded then

        async def close(self, idle=False):
            pass

    async def run(p, done):
        task = asyncio.create_task(p.run())
        for _ in range(4000):
            if done():
                break
            await sleep(0.002)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    s = store(tmp_path)
    p = Past(s, Reader(), 0.5)
    asyncio.run(run(p, lambda: p.state == "up to date"))
    assert p.state == "up to date" and p.first  # nothing to do only because no camera has been found yet
    p.cams = [camera()]
    asyncio.run(run(p, lambda: not p.first))
    assert not p.first and p.back_to and not Past(s, Reader(), 0.5).first  # nor after a restart


# ── keyframes from the recorder ──
def reading(fn, **fake):
    """fn(reader, recorder) against a recorder with two recordings of two minutes, one after the other."""

    async def run():
        recs = {name(d): fb.Recording(d.replace(tzinfo=timezone.utc), 120) for d in (A_START, B_START)}
        http = fakes.FakeNvr([listed(d, 120) for d in (A_START, B_START)])
        bc = fb.FakeBaichuan(recs, fakes.USERNAME, fakes.PASSWORD)
        for k, v in fake.items():
            setattr(bc, k, v)
        async with TestServer(http.app) as srv:
            opts = fakes.options(srv.host, srv.port, await bc.start())
            nvr = NvrClient(lambda: load_credentials(opts))
            await nvr.start()
            reader = KeyReader(nvr, lambda: load_credentials(opts))
            try:
                await fn(reader, bc)
            finally:
                await reader.close()
                await nvr.close()
                await bc.close()

    asyncio.run(run())


def test_one_keyframe_a_step_also_across_two_recordings(monkeypatch):
    monkeypatch.setattr(past, "FILE_END_IDLE_S", 0.2)

    async def body(reader, bc):
        a = ms(A_START)
        began = time.monotonic()
        keys = await reader.read(6, a + 9_000, a + 200_000, 10_000)
        times = [t for t, _ in keys.frames]
        assert [t // 10_000 for t in times] == list(range((a + 9_000) // 10_000, (a + 200_000) // 10_000 + 1))
        assert all(t % 10_000 < 1_000 for t in times[1:]) and not keys.broken_off and keys.codec == "H264"
        assert keys.frames[0][1].startswith(b"\x00\x00\x00\x01" + fb.SPS)
        assert set(bc.speeds) == {16} and bc.logins == 1 and time.monotonic() - began < 4

    reading(body)
    reading(body, no_end_marker=True)  # one that just goes quiet at a recording's end


def test_long_steps_are_read_with_a_seek_each():
    async def body(reader, _bc):
        lo = ms(A_START) // 60_000 * 60_000
        keys = await reader.read(6, lo, lo + 600_000, 60_000)
        # The two hold 4 minutes from 15:00:01: the minutes 1-4 have a picture, the ones before and after don't.
        assert [round((t - lo) / 60_000) for t, _ in keys.frames] == [1, 2, 3, 4]
        assert all(abs((t - lo) - round((t - lo) / 60_000) * 60_000) <= 500 for t, _ in keys.frames)

    reading(body)


def test_it_gives_way_to_somebody_who_waits_for_a_recording():
    async def body(reader, _bc):
        a, calls = ms(A_START), iter([False] * 4 + [True] * 99)
        reader.busy = lambda: next(calls)
        keys = await reader.read(6, a, a + 110_000, 10_000)
        assert keys.broken_off and len(keys.frames) < 11
        reader.busy = lambda: True
        assert (await reader.read(6, a, a + 240_000, 60_000)).broken_off

    reading(body, pace=0.02)


def test_a_seek_that_was_ignored_gives_no_wrong_pictures():
    async def body(reader, _bc):
        a = ms(A_START)
        assert (await reader.read(6, a + 90_000, a + 95_000, 10_000)).frames == []

    reading(body, ignore_seek_once=True)
