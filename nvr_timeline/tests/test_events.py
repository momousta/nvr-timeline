"""What the cameras saw, against the fake recorder."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import timedelta
from types import SimpleNamespace

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import events as E  # noqa: E402
from baichuan import BcError  # noqa: E402
from events import Events, read_event  # noqa: E402
from past import Keys  # noqa: E402
from settings import Settings  # noqa: E402
from rig import A_START, Rig, ms, name  # noqa: E402
from sheets import DAY  # noqa: E402

A = ms(A_START) // 1000
TODAY = A // DAY
FILE = ("0720261019100001", name(A_START))


def saw(after_s: float, seconds: int, what: str = "people", file: tuple[str, str] = FILE) -> tuple:
    """Something the recorder lists, `after_s` after A (its local time)."""
    start = A_START - timedelta(hours=5) + timedelta(seconds=after_s)
    return start, start + timedelta(seconds=seconds), what, *file


class Reader:
    """Stands in for KeyReader: which moments were read."""

    def __init__(self) -> None:
        self.read: list[tuple[int, int]] = []
        self.working = False

    def busy(self) -> bool:
        return self.working

    async def one(self, channel: int, at_ms: int) -> Keys:
        self.read.append((channel, at_ms))
        return Keys()


def events(rig: Rig, tmp_path, keep: int = 30, back: int = 7) -> tuple[Events, Reader]:
    reader = Reader()
    e = Events(tmp_path, keep, back, rig.nvr, lambda: rig.credentials(), reader)
    e.cams = rig.server.cameras
    rig.closing.append(e.close)
    return e, reader


def test_an_event_is_read_with_the_clock_that_was_in_force_then():
    def xml(start: str, end: str, what: str, file: tuple[str, str] = FILE) -> ET.Element:
        time_ = lambda tag, v: f"<{tag}>" + "".join(f"<{p}>{n}</{p}>" for p, n in zip(E.PARTS, v.split())) + f"</{tag}>"  # noqa: E731
        return ET.fromstring(f"<alarmVideo><fileName>{file[0]}</fileName><fileId>{file[1]}</fileId><alarmType>{what}</alarmType>{time_('startTime', start)}{time_('endTime', end)}</alarmVideo>")

    ten = xml("2026 10 19 10 0 31", "2026 10 19 10 0 59", "people")
    assert read_event(ten, -5 * 3600) == [[A + 30, "person", 28]]
    assert read_event(ten, -4 * 3600) == [[A + 30, "person", 28]]  # the clocks have changed since
    assert read_event(xml("2026 10 19 10 0 31", "2026 10 19 10 0 31", "md, vehicle, dog_cat", ("", "")), -5 * 3600) == [[A + 30, "vehicle", 1], [A + 30, "pet", 1]]
    assert read_event(xml("2026 10 19 10 0 31", "2026 10 19 10 0 59", "md"), -5 * 3600) == []
    assert read_event(xml("0 0 0 0 0 0", "2026 10 19 10 0 59", "people"), 0) == []


def test_a_day_is_asked_once_and_then_only_what_is_new(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            e, _ = events(rig, tmp_path)
            cam = e.cams[0]
            rig.bc.saw[6] = [saw(10, 5, "md"), saw(60, 20), saw(100, 9, "vehicle"), saw(300, 30, "dog_cat"), saw(400, 7, "md"), saw(590, 5)]
            await e._ask(cam, TODAY, A + 600)
            assert e.day(TODAY) == {"ch6": [[A + 60, "person", 20], [A + 100, "vehicle", 9],
                                            [A + 300, "pet", 30], [A + 590, "person", 5]]}  # fmt: skip
            assert not rig.bc.found  # its search is closed
            first = e.revs[str(TODAY)]
            # The last one was still going on: its end is asked for again, from where it began; what is new comes with it.
            rig.bc.saw[6] = [*rig.bc.saw[6][1:-1], saw(590, 200), saw(800, 8, "visitor")]
            await e._ask(cam, TODAY, A + 820)
            got = e.day(TODAY)["ch6"]
            assert [(r[0] - A, *r[1:]) for r in got[-2:]] == [(590, "person", 200), (800, "visitor", 8)] and len(got) == 5
            assert rig.bc.finds[-1][1] == A_START - timedelta(hours=5 + 1) + timedelta(seconds=540)  # (a day long ago: an hour more)
            assert e.revs[str(TODAY)] != first
            # Kept on disk: after a restart it goes on from there.
            again, _ = events(rig, tmp_path)
            again._load()
            assert again.day(TODAY) == e.day(TODAY) and again.revs == e.revs
            assert (TODAY, cam) in again._due(A + 830)

    asyncio.run(main())


def test_the_last_days_are_asked_for_newest_first_until_they_are_over(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            e, _ = events(rig, tmp_path, back=2)
            now = TODAY * DAY + 7200
            due = e._due(now)
            assert [d for d, _ in due] == [TODAY, TODAY, TODAY - 1, TODAY - 1, TODAY - 2, TODAY - 2]
            assert e.asking(now) == [TODAY - 2, TODAY - 1, TODAY]
            rig.bc.saw[6] = [saw(now - 3600 - A, 9)]
            for day, cam in due:
                await e._ask(cam, day, now)
            assert [r[0] for r in e.day(TODAY)["ch6"]] == [now - 3600] and e.asking(now + 60) == []
            assert {d for d, _ in e._due(now + 1)} == {TODAY} and e._due(now + 1)[0][1].id == "ch6"
            assert {d for d, _ in e._due((TODAY + 1) * DAY + 30)} == {TODAY + 1, TODAY}  # what was going on at midnight
            for _, cam in due[:2]:
                await e._ask(cam, TODAY, (TODAY + 1) * DAY + 121)
            assert {d for d, _ in e._due((TODAY + 1) * DAY + 130)} == {TODAY + 1}
            only_new, _ = events(rig, tmp_path / "x", back=0)
            assert {d for d, _ in only_new._due(now)} == {TODAY}
            await only_new._ask(only_new.cams[0], TODAY, now)
            assert only_new.day(TODAY) == {}  # nothing from before

    asyncio.run(main())


def test_the_picture_somebody_waits_for_comes_first_and_the_others_in_quiet_moments(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            e, reader = events(rig, tmp_path)
            rig.bc.saw[6] = [saw(60, 20), saw(100, 4, "vehicle"), saw(300, 30, "dog_cat"), saw(590, 20)]
            await e._ask(e.cams[0], TODAY, A + 600)
            order = lambda now: [(j[1], j[2] - A) for j in iter(lambda: take(now), None)]  # noqa: E731

            def take(now):
                j = e._next(now)
                if j:
                    e._have.add((j[0].id, j[1], j[2]))
                return j

            assert e.picture("ch6", f"person_{A + 60}") is None and e.picture("ch6", f"person_{A + 61}") is None and e.picture("ch6", "../x") is None
            assert order(A + 600) == [("person", 60), ("pet", 300), ("vehicle", 100)]  # the last one's recording isn't filed yet
            assert order(A + 610) == [("person", 590)]
            e._have.clear()
            reader.working = True  # somebody watches a recording
            e.picture("ch6", f"pet_{A + 300}")
            assert order(A + 610) == [("pet", 300)]
            reader.working = False
            e._have.clear()
            worker = asyncio.create_task(e._draw())  # none of them can be read: each is tried a few times, no more
            await asyncio.sleep(0.2)
            worker.cancel()
            assert len(reader.read) == 4 * E.TRIES and (6, (A + 60) * 1000 + 5500) in reader.read and (6, (A + 100) * 1000 + 2000) in reader.read

    asyncio.run(main())


def test_what_nobody_wants_to_see_gets_no_picture_until_it_is_wanted_again(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            e, _ = events(rig, tmp_path)
            rig.server.events = e
            rig.server.controls = SimpleNamespace(state=lambda: asyncio.sleep(0, {}))
            rig.bc.saw[6] = [saw(60, 20, "dog_cat"), saw(100, 4, "vehicle")]
            await e._ask(e.cams[0], TODAY, A + 600)
            assert (await rig.client.post("/api/show", json={"hidden": ["animal"]})).status == 200
            assert e._next(A + 600)[1] == "vehicle"
            e._have.add(("ch6", "vehicle", A + 100))
            assert e._next(A + 600) is None and e.picture("ch6", f"pet_{A + 60}") is None and e._next(A + 600) is None
            again, _ = events(rig, tmp_path)
            again._load()
            assert again.hidden == {"animal"}  # also after a restart
            assert (await rig.client.post("/api/show", json={"hidden": ["everything"]})).status == 400 and e.hidden == {"animal"}
            await rig.client.post("/api/show", json={"hidden": []})

            # Which cameras are indoors, and whose events the page of all cameras shows: for everybody, and after a restart too.
            page = lambda: rig.client.get("/timeline/cameras.json")  # noqa: E731
            first = await (await page()).json()
            assert (first["indoor"], first["where"]) == ([], "outdoor")
            await rig.server.others.settings.put(others=["camera.porch"])  # one of Home Assistant's that nothing more is known of
            for said in ({"indoor": ["camera.porch"]}, {"indoor": ["ch7", "ch7"]}, {"where": "both"}):
                assert (await rig.client.post("/api/show", json=said)).status == 200
            now = await (await page()).json()
            assert (now["indoor"], now["where"], now["hidden"]) == (["ch7"], "both", []) and now["rev"] != first["rev"]
            for wrong in ({"indoor": ["nobody"]}, {"indoor": [{}]}, {"where": "garden"}, {"where": ["both"]}, {"indoor": ["ch6"], "where": "garden"}, {}):
                assert (await rig.client.post("/api/show", json=wrong)).status == 400
            again = Settings(rig.server.others.settings._path)
            assert (again["indoor"], again["where"]) == (["ch7"], "both")
            assert e._next(A + 600)[1] == "pet"

    asyncio.run(main())


def test_a_recorder_that_doesn_t_know_the_question_has_no_events(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "TROUBLE_PAUSE_S", 0.01)

    async def main():
        async with Rig(tmp_path) as rig:
            rig.bc.knows_find = False
            e, _ = events(rig, tmp_path)
            with pytest.raises(BcError, match="cmd 272: status 400"):
                await e.find(6, A, A + 60)
            run = asyncio.create_task(e._run())
            async with asyncio.timeout(5):
                while e.works:
                    await asyncio.sleep(0.01)
            run.cancel()

    asyncio.run(main())


def test_what_is_too_old_goes(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            e, _ = events(rig, tmp_path, keep=3)
            rig.bc.saw[6] = [saw(60, 20)]
            await e._ask(e.cams[0], TODAY, A + 600)
            old = e._path(("ch6", "person", A + 60))
            old.parent.mkdir(parents=True)
            old.touch()
            assert json.loads((tmp_path / "e" / f"{TODAY}.json").read_text())["cams"]
            e._load()
            e._expire(A + 3 * DAY)
            assert e.picture("ch6", f"person_{A + 60}") == old
            e._expire(A + 4 * DAY)
            assert not old.exists() and not list((tmp_path / "e").iterdir()) and e.revs == {} and not e._have

    asyncio.run(main())
