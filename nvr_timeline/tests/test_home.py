"""What the app does with Home Assistant: finds what belongs to a camera, and calls the phones when somebody rings."""

from __future__ import annotations

import asyncio
import contextlib
import json

import pytest
import rig  # noqa: F401  (the path to the app)
from aiohttp.test_utils import TestServer
from fake_home import DOOR, PICTURE, FakeHome
from videos import film

import bell as bell_module
import door as door_module
import home as home_module
from home import Home
from events import Events
from others import Other, Others
from settings import Settings
from shots import Shots
from timeline import Timeline


async def until(what, seconds: float = 3.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if what():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never came")


@contextlib.asynccontextmanager
async def connected(monkeypatch, tmp_path, fake: FakeHome, **chosen):
    """The app with a made-up Home Assistant, which it reaches as everywhere: through door.py."""
    async with TestServer(fake.app) as server:
        monkeypatch.setattr(door_module, "SUPERVISOR", str(server.make_url("")).rstrip("/"))
        monkeypatch.setattr(door_module, "KEY", "t")
        door = door_module.Door()
        monkeypatch.setattr(home_module, "DOOR", await door.open())
        monkeypatch.setattr(home_module, "AGAIN_S", (0.05,))
        monkeypatch.setattr(home_module, "SETTLE_S", 0.01)
        home, settings = Home(), Settings(tmp_path / "settings.json")
        await settings.put(**{"others": [DOOR], "phones": ["mobile_app_ann_s_pixel_9"], **chosen})
        root = tmp_path / "timeline"
        others = Others(home, settings, Timeline(root, 30, 0, None, str), Events(root, 30, 0, None, None, None), Shots(tmp_path / "media" / "nvr_timeline"), 10**9)
        await home.start()
        try:
            await until(lambda: home.connected and len(home.states) == 6)
            yield home, others
        finally:
            await others.close()
            await home.close()
            await door.close()


def test_a_ring_camera_is_found_in_both_integrations(monkeypatch, tmp_path):
    async def main():
        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake) as (home, others):
            o = others.by_id(DOOR)
            assert (o.name, o.picture, o.info, o.stream(home)) == ("Front Door", "camera.front_door_snapshot", "sensor.front_door_info", "rtsp://ring:8554/0123456789ab_live")
            assert (o.bells, o.motions) == (("event.front_door_ding", "binary_sensor.front_door_ding"), ("event.front_door_motion", "binary_sensor.front_door_motion"))
            assert home.phones == [{"id": "mobile_app_ann_s_pixel_9", "name": "Ann's Pixel 9"}, {"id": "mobile_app_tablet", "name": "Tablet"}]
            assert await home.still(o.picture) == PICTURE
            assert others.public()["phones"][0]["on"] and others.public()["bells"] == [DOOR]
            fake.devices.pop(1)  # Ring-MQTT was removed
            await fake.registry_changed()
            await until(lambda: others.by_id(DOOR).picture == "")
            assert others.by_id(DOOR).bells == ("event.front_door_ding",)

    asyncio.run(main())


def test_a_ring_calls_the_chosen_phones_once_and_then_brings_its_pictures(monkeypatch, tmp_path):
    film(tmp_path / "s.ts", 6, sound="")
    monkeypatch.setattr(Other, "stream", lambda *_: str(tmp_path / "s.ts"))

    async def main():
        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake) as (home, others):
            await fake.set("event.front_door_ding", "2026-12-26T20:00:00+00:00")
            await fake.set("binary_sensor.front_door_ding", "on", lastDing=2)  # the same ring, from Ring-MQTT
            await until(lambda: fake.called)
            phone, first = fake.called[0]
            answer, look = first["data"]["actions"]
            assert phone == "mobile_app_ann_s_pixel_9" and first["title"] == "Front Door" and "image" not in first["data"]
            assert look["uri"] == f"/app/{fake.slug}/look/{DOOR}" == first["data"]["clickAction"] == first["data"]["url"]
            *_, camera, name = answer["uri"].split("/")
            assert answer["uri"].startswith(f"/app/{fake.slug}/answer/") and camera == DOOR
            good, bad = {"fresh": True, "test": False}, {"fresh": False, "test": False}
            assert others.bell.told(DOOR, name) == good and others.bell.told(DOOR, "00000000") == others.bell.told("camera.other", name) == bad
            await until(lambda: len(fake.called) == 3, 8)
            for (_, m), end in zip(fake.called[1:], (".jpg", ".gif"), strict=True):
                d = m["data"]
                assert d["tag"] == first["data"]["tag"] and d["image"].startswith("/media/local/nvr_timeline/") and d["image"].endswith(end)
                assert d["alert_once"] and d["push"] == {"interruption-level": "passive", "sound": "none"}  # quietly
            await others.settings.put(phones=[])
            monkeypatch.setattr(bell_module, "AGAIN_S", 0.0)
            await fake.set("binary_sensor.front_door_ding", "on", lastDing=3)  # again, while it is still on
            await asyncio.sleep(0.1)
            assert len(fake.called) == 3 and not others.bell.told(DOOR, name)["fresh"]  # nobody chosen; and the old link is stale

    asyncio.run(main())


def test_a_try_calls_too_and_keeps_no_real_ring_from_coming_through(monkeypatch, tmp_path):
    async def main():
        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake) as (_, others):
            for _ in range(3):  # (a finger that taps and taps)
                others.bell.ring(others.by_id(DOOR), test=True)
            await until(lambda: len(fake.called) == 1)
            assert others.bell.told(DOOR, fake.called[0][1]["data"]["actions"][0]["uri"].split("/")[-1]) == {"fresh": True, "test": True}
            await fake.set("event.front_door_ding", "2026-12-26T20:00:00+00:00")
            await until(lambda: len(fake.called) == 2)
            assert [m["message"] for _, m in fake.called] == ["This is only a try: nobody rang.", "Somebody is at the door."]

    asyncio.run(main())


def test_coming_back_is_no_ring(monkeypatch, tmp_path):
    async def main():
        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake) as (home, _):
            await fake.hang_up()
            await until(lambda: not home.connected)
            fake.states["event.front_door_ding"] = ("2026-12-26T20:00:00+00:00", {})  # meanwhile
            await until(lambda: home.connected and home.states.get("event.front_door_ding", {}).get("s", "").startswith("2026"))
            await fake.set("binary_sensor.front_door_ding", "unavailable")
            await fake.set("binary_sensor.front_door_ding", "on", lastDing=2)  # Ring-MQTT starts anew and tells its last state
            await asyncio.sleep(0.1)
            assert fake.called == []

    asyncio.run(main())


@pytest.mark.parametrize("at", ["", "auth", "config/device_registry/list", "get_services", "subscribe_entities"])
def test_it_comes_back_wherever_the_connection_broke(monkeypatch, tmp_path, at):
    async def main():
        fake = FakeHome()
        fake.breaks_at = [at]
        async with connected(monkeypatch, tmp_path, fake):
            assert fake.breaks_at == []

    asyncio.run(main())


def test_the_choice_of_version_0_6_is_taken_over(tmp_path):
    (tmp_path / "timeline").mkdir()
    (tmp_path / "timeline" / "others.json").write_text('["camera.garage"]')
    s = Settings(tmp_path / "settings.json", before=tmp_path / "timeline")
    assert s["others"] == ["camera.garage"] and s["phones"] == []
    asyncio.run(s.put(phones=["mobile_app_x"]))
    assert json.loads((tmp_path / "settings.json").read_text()) == {"others": ["camera.garage"], "phones": ["mobile_app_x"]}
