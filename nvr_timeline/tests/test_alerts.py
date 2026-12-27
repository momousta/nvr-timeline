"""A camera sees somebody: who is told, when, and with what."""

from __future__ import annotations

import asyncio
import gc
import os
import time
from dataclasses import replace
from types import SimpleNamespace

import av
import pytest
from aiohttp import web
from fake_home import DOOR, FakeHome
from rig import Rig  # (and the path to the app)
from test_home import connected, until
from videos import film

import alerts as alerts_module
import shots as shots_module
from discover import Camera
from others import Other
from sees import read

PHONE = "mobile_app_ann_s_pixel_9"
STREET, YARD = (Camera(f"ch{n}", n, name, True, (640, 360), (3840, 2160), "", "", siren=n == 6) for n, name in ((6, "Street"), (7, "Yard")))


@pytest.fixture
def house(monkeypatch, tmp_path):
    """run(test): with a recorder and Home Assistant, and alerts for people and cars at the first camera."""
    film(tmp_path / "s.ts", 6, sound="")
    fake = FakeHome()

    def run(test, **chosen):
        async def main():
            async with Rig(tmp_path) as rig, connected(monkeypatch, tmp_path / "home", fake, **{"alerts": {"ch6": ["car", "person"]}, **chosen}) as (home, others):
                a = alerts_module.Alerts(home, others.settings, lambda: rig.credentials(), others.bell.shots, lambda cam: str(tmp_path / "s.ts"))
                others.keeper.on_moved = a.happened
                await a.use([STREET, YARD])
                try:
                    await test(rig, fake, a, others)
                finally:
                    await a.close()

        asyncio.run(main())

    return run


async def told(rig, now: dict[int, str]) -> None:
    await until(lambda: rig.bc.listening)
    await rig.bc.tell(now)
    await asyncio.sleep(0.05)


def titles(fake: FakeHome) -> list[str]:
    """Of the messages with a sound."""
    return [m["title"] for _, m in fake.called if "alert_once" not in m["data"]]


def test_somebody_is_seen_and_the_message_gets_its_pictures(house, tmp_path):
    async def test(rig, fake, a, others):
        await told(rig, {6: "", 7: "people"})
        await told(rig, {6: "people", 7: "people"})
        await until(lambda: len(fake.called) == 3, 8)
        first, still, moving = (m for _, m in fake.called)
        assert {p for p, _ in fake.called} == {PHONE} and titles(fake) == ["Street \u2013 Person"] and "image" not in first["data"]
        for m, end in ((still, ".jpg"), (moving, ".gif")):
            d = m["data"]
            assert d["tag"] == first["data"]["tag"] and d["alert_once"] and d["push"]["sound"] == "none" and d["image"].endswith(end)
            assert (tmp_path / "home" / "media" / "nvr_timeline" / d["image"].removeprefix("/media/local/nvr_timeline/")).stat().st_size > 1000
        page, buttons = f"/app/{fake.slug}", [(b["title"], b.get("uri") or b["action"]) for b in first["data"]["actions"]]
        assert first["data"]["clickAction"].startswith(f"{page}/at/ch6/{str(time.time())[:7]}")
        assert buttons == [("Snooze 2 h", "NVR_TIMELINE_SNOOZE:ch6"), ("Snooze\u2026", f"{page}/alerts/ch6"), ("Siren", f"{page}/siren/ch6")]

    house(test)


def test_one_visit_is_one_message(house, monkeypatch):
    async def test(rig, fake, a, others):
        rig.bc.now = {6: "people"}  # there already when the app starts: the recorder says so as soon as it is asked to tell
        await until(lambda: rig.bc.listening)
        next(iter(rig.bc.listening)).close()
        await until(lambda: not rig.bc.listening)
        await until(lambda: rig.bc.listening, 5)
        a._now.clear()
        await told(rig, {6: "people"})
        await told(rig, {6: ""})
        await told(rig, {6: "people"})  # again within the 40 s
        assert titles(fake) == []
        monkeypatch.setattr(alerts_module, "SAME_S", 0.2)
        await asyncio.sleep(0.25)
        await told(rig, {6: "people,vehicle"})
        await told(rig, {6: "vehicle"})
        await told(rig, {6: "vehicle,dog_cat"})  # nobody wants to know about animals
        assert titles(fake) == ["Street \u2013 Car"]

    house(test)


def test_a_street_full_of_cars_hides_nobody(house):
    async def test(rig, fake, a, others):
        await told(rig, {6: ""})
        for now in ("vehicle", "", "vehicle", "people,vehicle", "people"):
            await told(rig, {6: now})
        assert titles(fake) == ["Street \u2013 Car", "Street \u2013 Person"]

    house(test)


def test_the_alerts_leave_messages_for_the_doorbell(house, monkeypatch):
    async def test(rig, fake, a, others):
        monkeypatch.setattr(alerts_module, "SAME_S", 0.0)
        monkeypatch.setattr(alerts_module, "PICTURED", 3)
        monkeypatch.setattr(alerts_module, "MOST", 5)
        await told(rig, {6: ""})
        await told(rig, {6: "people"})
        await until(lambda: len(fake.called) == 3, 8)
        for now in ("", "people", "", "people", "", "people"):
            await told(rig, {6: now})
        assert [bool(m["data"].get("image")) for _, m in fake.called] == [False, True, True, False, False]
        assert [m["message"] for _, m in fake.called] == [""] * 4 + [alerts_module.LAST]
        assert alerts_module.Alerts(a.home, a.settings, None, a.shots, a.stream)._left() == 0  # nor after a restart
        a._day -= 1  # the next day
        await told(rig, {6: ""})
        await told(rig, {6: "people"})
        assert len(titles(fake)) == 4

    house(test)


def test_a_hidden_camera_tells_nothing(house):
    async def test(rig, fake, a, others):
        await a.use([replace(STREET, hidden=True), YARD])
        await a.choose({"ch6": ["person"], "ch7": ["person"]})
        await told(rig, {6: "", 7: ""})
        await told(rig, {6: "people", 7: "people"})
        assert titles(fake) == ["Yard \u2013 Person"]

    house(test)


def test_the_choice_can_be_changed_while_a_camera_with_an_alert_is_away(house):
    async def test(rig, fake, a, others):
        rig.server.alerts, rig.server.others = a, others
        rig.server.state = lambda _request: asyncio.sleep(0, web.json_response({}))
        await others.settings.put(alerts={"ch6": ["person"], "camera.sold": ["motion"]})
        for alerts, status in (({"camera.never": ["motion"]}, 400), ({"ch6": ["ghost"]}, 400), ({"ch6": ["car"], "camera.sold": ["motion"]}, 200), ({"ch6": []}, 200)):
            assert (await rig.client.post("/api/alerts", json={"alerts": alerts})).status == status
        assert others.settings["alerts"] == {}

    house(test)


def test_a_streams_login_reaches_no_log_when_the_app_stops_in_the_middle(monkeypatch, tmp_path, caplog):
    caplog.set_level("DEBUG")

    def breaks(*_):
        time.sleep(0.1)
        raise OSError("rtsp://somebody:password@ring:8554/x: broken")

    monkeypatch.setattr(shots_module, "_shoot", breaks)

    async def main():
        s = shots_module.Shots(tmp_path)
        stopped = asyncio.create_task(s.follow("Door", "rtsp://", 0, None))
        await asyncio.sleep(0.03)
        stopped.cancel()
        await asyncio.sleep(0.2)
        await s.follow("Door", "rtsp://", 0, None)
        gc.collect()

    asyncio.run(main())
    assert "no moving picture" in caplog.text and "password" not in caplog.text


def test_old_pictures_go_and_too_many_too(monkeypatch, tmp_path):
    monkeypatch.setattr(shots_module, "MOST", 250)
    (tmp_path / "somebody's.jpg").mkdir()

    def make(names) -> None:
        for name, age in names:
            (tmp_path / name).write_bytes(b"x" * 100)
        for p in tmp_path.iterdir():
            os.utime(p, (time.time() - dict(names).get(p.name, 9 * 86400),) * 2)

    async def twice(s) -> None:
        await asyncio.gather(*(s.tidy() for _ in range(8)))  # after two messages, for example

    make([(f"{n:016x}.jpg", age) for n, age in enumerate((10, 20, 30, 2 * 86400))] + [("mine.gif", 9 * 86400)])
    asyncio.run(shots_module.Shots(tmp_path).tidy())
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{0:016x}.jpg", f"{1:016x}.jpg", "mine.gif", "somebody's.jpg"]
    make([(f"{n:016x}.gif", 2 * 86400) for n in range(300)])
    asyncio.run(twice(shots_module.Shots(tmp_path)))
    assert not list(tmp_path.glob("0*"))
    asyncio.run(shots_module.Shots(tmp_path / "not there").tidy())


def test_a_sound_that_goes_on_alone_does_not_keep_a_picture_going(monkeypatch, tmp_path):
    film(tmp_path / "s.ts", 3)
    asked = []
    monkeypatch.setattr(shots_module, "time", SimpleNamespace(monotonic=lambda: asked.append(1) or 5.0))
    with av.open(str(tmp_path / "s.ts")) as src:
        assert len(list(shots_module._pictures(src, 6.0))) == 30 and len(asked) > 60
    with av.open(str(tmp_path / "s.ts")) as src:
        assert list(shots_module._pictures(src, 4.0)) == []


def test_a_snoozed_camera_is_quiet_until_it_is_over(house, monkeypatch):
    async def test(rig, fake, a, others):
        monkeypatch.setattr(alerts_module, "SAME_S", 0.0)
        await told(rig, {6: ""})
        assert fake.listens_to() == {"NVR_TIMELINE_SNOOZE:ch6"}  # and to no other button in the house
        await fake.press("NVR_TIMELINE_SNOOZE:ch6")
        await until(lambda: a.snoozed("ch6"))
        assert time.time() + 7100 < a.snoozed("ch6") < time.time() + 7300 and list(a.public()["snoozed"]) == ["ch6"]
        await told(rig, {6: "people"})
        await told(rig, {6: ""})
        assert titles(fake) == []
        await a.snooze(["ch6"], 0)
        await asyncio.gather(a.snooze(["ch6"], time.time() + 60), a.snooze(["ch7"], time.time() + 60))
        assert set(a.public()["snoozed"]) == {"ch6", "ch7"}
        await a.snooze(["ch6", "ch7"], 0)
        assert a.public()["snoozed"] == {}
        await told(rig, {6: "people"})
        assert titles(fake) == ["Street \u2013 Person"]

    house(test)


def test_a_ring_cameras_movement_is_told_with_pictures_of_its_own_video(house, monkeypatch, tmp_path):
    async def test(rig, fake, a, others):
        monkeypatch.setattr(Other, "stream", lambda *_: str(tmp_path / "s.ts"))
        await fake.set("binary_sensor.front_door_motion", "on", lastMotion=5, personDetected=False)
        await until(lambda: titles(fake) == ["Front Door \u2013 Motion"])
        await until(lambda: len(fake.called) == 3, 8)
        d = fake.called[1][1]["data"]
        assert d["image"].endswith(".jpg") and d["clickAction"].split("/")[-2] == DOOR and len(d["actions"]) == 2  # (its siren is Home Assistant's)

    house(test, alerts={DOOR: ["motion"]}, motion={DOOR: False})


def test_the_recorder_is_listened_to_only_while_somebody_is_to_be_told(house):
    async def test(rig, fake, a, others):
        await until(lambda: rig.bc.listening)
        await others.settings.put(phones=[])
        await a.listen()
        await until(lambda: not rig.bc.open)
        await others.settings.put(phones=[PHONE])
        await a.choose({"ch6": ["person"]})
        await until(lambda: rig.bc.listening)
        next(iter(rig.bc.listening)).close()  # the recorder restarts
        await until(lambda: not rig.bc.listening)
        await until(lambda: rig.bc.listening, 5)

    house(test)


def test_words_nobody_knows_are_left_out():
    assert read("no xml") == [] and read("<body/>") == []
    event = "<body><AlarmEventList><AlarmEvent><channelId>{}</channelId><status>{}</status><AItype>{}</AItype></AlarmEvent></AlarmEventList></body>"
    assert read(event.format(2, "MD", "people,vehicle,other")) == [(2, {"person", "vehicle"})]
    assert read(event.format(0, "visitor", "none")) == [(0, {"visitor"})] and read(event.format("", "MD", "people")) == []
    assert read(event.format("\u00b2", "MD", "people")) == [] and read('<?xml version="1.0" encoding="GB2312"?>' + event.format(1, "MD", "\u4eba")) == []
