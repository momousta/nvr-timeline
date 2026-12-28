"""An AI names who is seen: when, from which photo, and what happens when it can't."""

from __future__ import annotations

import asyncio
import io
import time

import pytest
from aiohttp import web
from fake_home import DOOR, FakeHome
from PIL import Image
from rig import Rig  # (and the path to the app)
from test_alerts import STREET, YARD, titles, told
from test_home import connected, until
from videos import film

import alerts as alerts_module
import names as names_module
import shots as shots_module
from events import DAY
from names import Names, title
from others import Other

AMAZON = {"who": "Man", "count": 1, "role": "delivery driver", "company": "Amazon"}


@pytest.fixture
def house(monkeypatch, tmp_path):
    """run(test): with a recorder and an AI, and alerts for people and cars at the first camera."""
    film(tmp_path / "s.ts", 6, sound="")
    monkeypatch.setattr(names_module, "AGAIN_S", 0.05)
    monkeypatch.setattr(Other, "stream", lambda *_: str(tmp_path / "s.ts"))
    fake = FakeHome()
    fake.answer = AMAZON

    def run(test, **chosen):
        async def main():
            wanted = {"alerts": {"ch6": ["car", "person"], DOOR: ["motion"]}, "ai": "ai_task.google", **chosen}
            async with Rig(tmp_path) as rig, connected(monkeypatch, tmp_path / "home", fake, **wanted) as (home, others):
                photo = io.BytesIO()
                Image.new("RGB", (3840, 2160)).save(photo, "JPEG")
                rig.http.photo = photo.getvalue()
                shots = others.bell.shots
                shots.names = Names(home, others.settings, rig.nvr, others.keeper.events)
                a = alerts_module.Alerts(home, others.settings, lambda: rig.credentials(), shots, lambda cam: str(tmp_path / "s.ts"))
                await a.use([STREET, YARD])
                await told(rig, {6: ""})
                try:
                    await test(rig, fake, a, others)
                finally:
                    await a.close()

        asyncio.run(main())

    return run


def told_titles(fake: FakeHome) -> list[tuple[str, str]]:
    return [(m["title"], m["data"].get("image", "")[-3:]) for _, m in fake.called]


def test_the_name_comes_with_the_moving_picture_and_stands_in_the_list(house, tmp_path):
    async def test(rig, fake, a, others):
        await others.keeper.events.add("ch6", time.time() - 5, "person", 20)
        await told(rig, {6: "people"})
        await until(lambda: len(fake.called) == 3, 8)
        assert told_titles(fake) == [("Street \u2013 Person", ""), ("Street \u2013 Person", "jpg"), ("Street \u2013 Amazon delivery", "gif")]
        (asked,) = fake.asked
        photo = tmp_path / "home" / "media" / "nvr_timeline" / asked["attachments"][0]["media_content_id"].rpartition("/")[2]
        with Image.open(photo) as image:  # the recorder's own, not the Low picture of the message
            assert 1700 < image.width < 1900 and rig.http.photos == [6]
        day = int(time.time() // DAY)
        assert others.keeper.events.day(day)["ch6"][0][3:] == [0, "Amazon delivery"]
        await others.keeper.events.start()  # as after a restart
        assert others.keeper.events.day(day)["ch6"][0][4] == "Amazon delivery"
        await others.keeper.events.close()

    house(test)


def test_a_late_name_comes_alone(house, monkeypatch):
    monkeypatch.setattr(shots_module, "NAME_S", 0.05)

    async def test(rig, fake, a, others):
        async def film_first(_):  # (it thinks until the moving picture is out)
            await until(lambda: len(fake.called) == 3, 8)

        fake.thinks = film_first
        await told(rig, {6: "people"})
        await until(lambda: len(fake.called) == 4, 10)
        assert told_titles(fake)[2:] == [("Street \u2013 Person", "gif"), ("Street \u2013 Amazon delivery", "gif")]
        assert all(m["data"]["alert_once"] for _, m in fake.called[1:]) and len({m["data"]["tag"] for _, m in fake.called}) == 1

    house(test)


def test_without_an_answer_the_message_is_as_it_always_was(house):
    async def test(rig, fake, a, others):
        fake.answer = None
        await told(rig, {6: "people"})
        await until(lambda: len(fake.called) == 3, 8)
        await asyncio.sleep(0.2)
        assert [t for t, _ in told_titles(fake)] == ["Street \u2013 Person"] * 3 and len(fake.asked) == 2  # it was asked once more
        assert a.public()["ai_problem"] == "The limit for today is reached"

    house(test)


def test_only_people_are_shown_to_it_and_only_when_somebody_wants_that(house):
    async def test(rig, fake, a, others):
        await told(rig, {6: "vehicle"})
        await until(lambda: len(fake.called) == 3, 8)
        assert fake.asked == [] and titles(fake) == ["Street \u2013 Car"]
        await a.shots.names.choose("")
        await told(rig, {6: "people"})
        await until(lambda: len(fake.called) == 6, 8)
        assert fake.asked == [] and rig.http.photos == []

    house(test)


def test_motion_of_a_ring_camera_is_looked_at_too_and_nothing_when_nobody_is_told(house):
    async def test(rig, fake, a, others):
        a.happened(others.by_id(DOOR), "motion")
        await until(lambda: len(fake.called) == 3, 8)
        assert told_titles(fake) == [("Front Door \u2013 Motion", ""), ("Front Door \u2013 Motion", "jpg"), ("Front Door \u2013 Amazon delivery", "gif")]
        await others.settings.put(phones=[])
        a._changed.clear()
        a.happened(others.by_id(DOOR), "motion")
        await asyncio.sleep(0.5)
        assert len(fake.asked) == 1 and not a._tasks

    house(test)


def test_who_rings_is_named_too(house):
    async def test(rig, fake, a, others):
        fake.answer = {"who": "Woman", "count": 1, "role": "visitor", "company": ""}
        others.bell.ring(others.by_id(DOOR), test=True)  # nobody: nothing to look at
        await until(lambda: len(fake.called) == 3, 8)
        assert fake.asked == []
        await fake.set("event.front_door_ding", "2026-12-26T20:00:00+00:00")
        await until(lambda: len(fake.called) == 6, 8)
        assert told_titles(fake)[3:] == [("Front Door", ""), ("Front Door", "jpg"), ("Front Door \u2013 Woman", "gif")]
        assert fake.called[5][1]["message"] == "Somebody is at the door." and rig.http.photos == []

    house(test)


def test_an_administrator_chooses_it(house, monkeypatch):
    async def test(rig, fake, a, others):
        rig.server.alerts, rig.server.others, rig.server.first.home = a, others, others.home
        rig.server.state = lambda _request: asyncio.sleep(0, web.json_response({}))
        for user, ai, status in (("kid", "ai_task.other", 403), ("", "ai_task.other", 403), ("owner", "script.x", 400), ("owner", "ai_task.other", 200)):
            r = await rig.client.post("/api/names", json={"ai": ai}, headers={"X-Remote-User-Id": user})
            assert (r.status, others.settings["ai"]) == (status, "ai_task.other" if status == 200 else "ai_task.google")

    house(test)


@pytest.mark.parametrize(
    ("said", "name"),
    [
        (AMAZON, "Amazon delivery"),
        ({**AMAZON, "company": " none "}, "Delivery"),
        ({**AMAZON, "company": "A long sentence about what somebody wrote on a sign"}, "Delivery"),
        ({**AMAZON, "role": "mail carrier", "company": "USPS"}, "USPS mail"),
        ({"who": "Man", "count": 2, "role": "visitor"}, "2 people"),
        ({"who": "Woman", "count": "1", "role": "unclear"}, "Woman"),
        ({"who": "No person", "count": 0, "role": "unclear"}, ""),
        ({"who": "Open the door", "count": "many"}, ""),
        ("Man", ""),
        (None, ""),
    ],
)
def test_its_answer_in_a_word_or_two(said, name):
    assert title(said) == name
