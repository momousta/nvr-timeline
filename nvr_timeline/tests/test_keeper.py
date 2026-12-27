"""What is kept of a Ring camera: its videos and pictures, and what happened there."""

from __future__ import annotations

import asyncio
import io
import time
from fractions import Fraction
from types import SimpleNamespace

import av
import pytest
from fake_home import DOOR
from PIL import Image
from rig import Rig  # (and the path to the app)
from test_home import connected, until
from videos import film

import clip
import keeper as keeper_module
from clip import Clip, record


def test_a_video_is_the_stream_as_it_came_from_its_first_key_frame_on(tmp_path):
    film(tmp_path / "s.ts")
    got = record(str(tmp_path / "s.ts"), tmp_path / "v" / "x.mp4", lambda: True)
    assert 2.7 < got.seconds < 3.1 and time.time() - 10 < got.start < time.time()
    with av.open(str(tmp_path / "v" / "x.mp4")) as c:
        assert [s.codec_context.name for s in c.streams] == ["h264", "aac"]
        assert c.streams.video[0].frames == 30
    assert (tmp_path / "v" / "x.mp4").read_bytes()[:1000].find(b"moov") > 0  # its index is at the front: it plays at once
    assert [round(at) for at, _ in clip.key_frames(tmp_path / "v" / "x.mp4", 2)] == [0, 2]
    left = iter([True] * 40)
    assert record(str(tmp_path / "s.ts"), tmp_path / "v" / "y.mp4", lambda: next(left, False)).seconds < got.seconds
    assert record(str(tmp_path / "s.ts"), tmp_path / "v" / "z.mp4", lambda: False) is None
    with pytest.raises(av.error.FFmpegError):
        record(str(tmp_path / "gone.ts"), tmp_path / "v" / "z.mp4", lambda: True)
    assert sorted(p.name for p in (tmp_path / "v").iterdir()) == ["x.mp4", "y.mp4"]


def test_a_stream_that_was_just_let_go_is_asked_again(monkeypatch):
    says = [av.error.HTTPNotFoundError(875574520, "Not Found"), "a stream", av.error.HTTPNotFoundError(875574520, "Not Found"), av.error.HTTPNotFoundError(875574520, "Not Found")]

    def opens(*_, **__):
        if isinstance(said := says.pop(0), Exception):
            raise said
        return said

    monkeypatch.setattr(clip, "AGAIN_S", 0.0)
    monkeypatch.setattr(clip.av, "open", opens)
    assert clip.opened("rtsp://ring", (1, 1)) == "a stream"
    with pytest.raises(av.error.HTTPNotFoundError):
        clip.opened("rtsp://ring", (1, 1))


def test_a_first_picture_without_a_time_is_not_lost():
    def packet(pts, key=False, index=0, size=9):
        return SimpleNamespace(pts=pts, dts=pts, is_keyframe=key, size=size, stream=SimpleNamespace(index=index), time_base=Fraction(1, 90000))

    came = [packet(None, True), packet(10, index=1), packet(None, size=0), packet(6000), packet(12000)]
    assert [(p.pts, p.is_keyframe) for p in clip._timed(iter(came), 0)] == [(10, False), (2400, True), (6000, False), (12000, False)]


def test_a_stream_without_a_whole_picture_ends_too(monkeypatch, tmp_path):
    film(tmp_path / "s.ts")
    monkeypatch.setattr(clip, "WHOLE_S", -1.0)
    assert record(str(tmp_path / "s.ts"), tmp_path / "x.mp4", lambda: True) is None


def test_a_sound_that_is_not_kept_ends_it_too_when_its_time_is_over(tmp_path):
    film(tmp_path / "s.ts", 3, sound="mp2")
    asked = []
    record(str(tmp_path / "s.ts"), tmp_path / "x.mp4", lambda: asked.append(1) or True)
    with av.open(str(tmp_path / "x.mp4")) as c:
        assert [s.codec_context.name for s in c.streams] == ["h264"] and len(asked) > c.streams.video[0].frames == 30


@pytest.fixture
def filmed(monkeypatch, tmp_path):
    """Its stream: a video goes on in real time until it is told to end, and then has 3 seconds."""
    made = []
    film(tmp_path / "s.ts", sound="")

    def fake(url, path, goes_on, first):
        begun = time.time()
        made.append(url)
        time.sleep(0.2)  # the camera wakes up
        first(av.VideoFrame.from_image(Image.new("RGB", (640, 360), "teal")))
        while goes_on():
            time.sleep(0.01)
        return Clip(begun, record(str(tmp_path / "s.ts"), path, lambda: True).seconds)

    monkeypatch.setattr(clip, "record", fake)
    for name, s in {"FLAG_S": 0.05, "RING_S": 0.4, "MOTION_S": 0.3, "WATCH_S": 0.3, "LEFT_S": 0.05}.items():
        monkeypatch.setattr(keeper_module, name, s)
    return made


def happened(others) -> list:
    return [[kind, s > 0] for day in others.keeper.events._days.values() for _, kind, s, _ in day["cams"].get(DOOR, [])]


def idle(others):
    return lambda: not others.keeper.takes and not others.keeper._tasks


def picture(size=(640, 360)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "teal").save(buf, "JPEG")
    return buf.getvalue()


def test_a_ring_is_filmed_and_has_a_picture_from_the_first_moment(monkeypatch, tmp_path, filmed):
    async def main():
        from fake_home import FakeHome

        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake, phones=[]) as (_, others):
            keeper = others.keeper
            assert others.public()["kept"] == {}  # its picture is from 1970: the size of a new one tells its shape
            await fake.set("event.front_door_ding", "2026-12-26T20:00:00+00:00")
            await fake.set("binary_sensor.front_door_ding", "on", lastDing=2)  # the same ring, from Ring-MQTT
            await until(lambda: happened(others) == [["visitor", False]] and len(keeper.events._have) == 1)
            assert keeper.takes  # its video goes on
            await until(lambda: happened(others) == [["visitor", True]] and idle(others)())
            assert len(filmed) == 1 and filmed[0].startswith("rtsp://ring:8554/")
            (at, kind, seconds, begins), = next(iter(keeper.events._days.values()))["cams"][DOOR]
            assert keeper.video(DOOR, f"{kind}_{at}").stat().st_size > 1000 and 2.5 < seconds < 3.1 and -1 < begins < 1.1
            assert keeper.events.picture(DOOR, f"{kind}_{at}").exists() and keeper.video("camera.other", f"{kind}_{at}") is None
            assert others.public()["kept"][DOOR]["cells"]["2"][:2] == [512, 288] and keeper.timeline.store.has(DOOR, "2", at // 10)

    asyncio.run(main())


def test_a_camera_that_was_just_chosen_has_its_picture_at_once(monkeypatch, tmp_path):
    async def main():
        import fake_home

        fake = fake_home.FakeHome()
        monkeypatch.setattr(fake_home, "PICTURE", picture((720, 720)))
        now = time.time() - 100
        fake.states["camera.front_door_snapshot"] = ("idle", {"timestamp": now, "type": "interval"})
        async with connected(monkeypatch, tmp_path, fake, phones=[]) as (_, others):
            await until(lambda: others.public()["kept"])
            await until(idle(others))
            w, h, _ = others.public()["kept"][DOOR]["cells"]["2"]
            assert w == h and others.keeper.timeline.store.has(DOOR, "2", int(now // 10)) and not others.keeper.events._days

    asyncio.run(main())


def test_the_picture_ring_took_of_it_comes_first_when_there_is_one(monkeypatch, tmp_path):
    async def main():
        import fake_home

        fake = fake_home.FakeHome()
        monkeypatch.setattr(fake_home, "PICTURE", picture())
        async with connected(monkeypatch, tmp_path, fake, phones=[], motion={DOOR: False}) as (_, others):
            monkeypatch.setattr(keeper_module, "FLAG_S", 0.01)
            now = time.time()
            await fake.set("binary_sensor.front_door_motion", "on", lastMotion=5)
            await until(lambda: happened(others) == [["motion", False]])
            await fake.set("camera.front_door_snapshot", "idle", timestamp=now + 1, type="motion")
            await until(lambda: len(others.keeper.events._have) == 1)

    asyncio.run(main())


def test_a_movement_is_filmed_unless_that_was_switched_off_and_a_ring_meanwhile_names_the_video(monkeypatch, tmp_path, filmed):
    async def main():
        from fake_home import FakeHome

        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake, phones=[]) as (_, others):
            await others.settings.put(motion={DOOR: False})
            await fake.set("binary_sensor.front_door_motion", "on", lastMotion=5, personDetected=True)
            await until(lambda: happened(others) == [["person", False]] and idle(others)())
            assert filmed == []
            await others.settings.put(motion={})
            others.keeper._heard.clear()
            others.keeper.events._days.clear()
            await fake.set("binary_sensor.front_door_motion", "on", lastMotion=6, personDetected=False)  # it is still on
            await until(lambda: filmed)
            await fake.set("event.front_door_ding", "2026-12-26T20:00:00+00:00")
            await until(lambda: ["visitor", True] in happened(others) and idle(others)())
            assert sorted(happened(others)) == [["motion", False], ["visitor", True]] and len(filmed) == 1

    asyncio.run(main())


def test_it_is_filmed_while_somebody_watches(monkeypatch, tmp_path, filmed):
    async def main():
        from fake_home import FakeHome

        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake, phones=[]) as (_, others):
            keeper = others.keeper
            assert not keeper.watch("camera.other", True)
            for _ in range(4):
                assert keeper.watch(DOOR, True)
                await asyncio.sleep(0.15)
            assert len(filmed) == 1 and keeper.takes[DOOR].goes_on()
            keeper.watch(DOOR, False)
            await until(lambda: happened(others) == [["live", True]] and idle(others)(), 2)
            await fake.set("event.front_door_ding", "2026-12-26T20:00:00+00:00")
            await until(lambda: DOOR in keeper.takes)
            keeper.watch(DOOR, True)  # Answer
            await until(lambda: ["visitor", True] in happened(others) and idle(others)())
            assert sorted(happened(others)) == [["live", True], ["visitor", True]] and len(filmed) == 2  # one video: the ring's
            monkeypatch.setattr(keeper_module, "FORGOTTEN_S", 0.0)
            assert not keeper.watch(DOOR, True)  # open for too long: nobody looks any more

    asyncio.run(main())


def test_a_camera_that_is_switched_off_keeps_and_shows_nothing(monkeypatch, tmp_path, filmed):
    async def main():
        async with Rig(tmp_path / "rig") as rig:
            from fake_home import FakeHome

            fake = FakeHome()
            async with connected(monkeypatch, tmp_path, fake, phones=[]) as (_, others):
                rig.server.others, rig.server.timeline, rig.server.events = others, others.keeper.timeline, others.keeper.events
                keeper, o = others.keeper, others.by_id(DOOR)
                keeper.film(o, "visitor", time.time() - 60, 0.05)
                await until(idle(others))
                keeper.timeline.store.tick(everything=True)
                (at, *_), = keeper.events.day(int((time.time() - 60) // 86400))[DOOR]
                sheet = next((keeper.timeline.root / "f" / DOOR / "h").glob("*/*.jpg"))
                addresses = [f"/timeline/v/{DOOR}/visitor_{at}.mp4", f"/timeline/t/{DOOR}/visitor_{at}.jpg", f"/timeline/f/{DOOR}/h/{sheet.parent.name}/{sheet.name}"]
                assert [(await rig.client.get(a)).status for a in addresses] == [200, 200, 200]
                assert DOOR in await (await rig.client.get("/timeline/live.json")).text()
                keeper.film(o, "visitor", time.time(), 5)
                await until(lambda: len(filmed) == 2)  # its first picture isn't there yet
                await others.choose([])
                await until(idle(others))
                assert len(keeper.events._have) == 1
                assert [(await rig.client.get(a)).status for a in addresses] == [404, 404, 404]
                assert DOOR not in await (await rig.client.get("/timeline/live.json")).text() and len(list(keeper.root.glob("*/*.mp4"))) == 1
                await others.choose([DOOR])
                assert [(await rig.client.get(a)).status for a in addresses] == [200, 200, 200] and happened(others) == [["visitor", True]]  # it was there all the time

    asyncio.run(main())


def test_the_oldest_videos_make_room_and_what_happened_stays(monkeypatch, tmp_path, filmed):
    async def main():
        from fake_home import FakeHome

        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake, phones=[]) as (_, others):
            keeper, o, now = others.keeper, others.by_id(DOOR), time.time()
            for n in range(3):
                keeper.film(o, "visitor", now - 300 + n * 100, 0.05)
                await until(idle(others))
            keeper.film(o, "live", now, 0.05)  # the newest, but only watched
            await until(idle(others))
            assert happened(others) == [["visitor", True]] * 3 + [["live", True]]
            keeper.room = round(keeper.path(DOOR, "visitor", int(now - 300)).stat().st_size * 3.5)
            keeper.film(o, "visitor", now + 1, 0.05)
            await until(idle(others))
            assert [e for e in happened(others) if e[0] == "live"] == [["live", False]] and happened(others).count(["visitor", True]) == 3
            t = time.monotonic()
            keeper.film(o, "visitor", now + 5, 0.3)
            await until(idle(others))
            assert time.monotonic() - t > 0.5  # waking up isn't part of its length
            others.settings._d["others"] = []
            others.look()
            assert others.public()["kept"] == {} and keeper.events.day(int(now // 86400)) == {}  # switched off: nothing is shown

    asyncio.run(main())
