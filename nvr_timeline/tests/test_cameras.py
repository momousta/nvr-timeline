"""Finding the cameras, and their lights and sirens, against a recorder that answers as a real one does."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import controls as controls_module  # noqa: E402
import discover  # noqa: E402
import fakes  # noqa: E402
import main as main_module  # noqa: E402
import streams  # noqa: E402
from controls import Controls  # noqa: E402
from reolink import NvrClient, NvrError, load_credentials  # noqa: E402
from rig import Rig  # noqa: E402

ALL = {k: {"permit": 6, "ver": 1} for k in ("floodLight", "supportAudioAlarm", "talk")}
SIZES = {0: ((896, 512), (3840, 2160)), 2: ((1536, 576), (4608, 1728)), 3: ((640, 360), (2560, 1440))}


def recorder(**changes) -> dict:
    """Four places: a camera, an empty one, a wide camera that can do nothing else, and one that is away."""
    names = {0: ("Gate", 1), 1: ("", 0), 2: ("Yard", 1), 3: ("Shed", 0)}
    return {
        "GetDevInfo": {"DevInfo": {"model": "RLN8-410", "firmVer": "v3.5.1", "name": "Home"}},
        "GetChannelstatus": {"count": 4, "status": [{"channel": c, "name": n, "online": o} for c, (n, o) in names.items()]},
        "GetAbility": {"Ability": {"abilityChn": [ALL, {}, {"floodLight": {"permit": 0, "ver": 0}}, ALL]}},
        "GetNetPort": {"NetPort": {"rtspEnable": 1, "rtspPort": 5544}},
        "GetEnc": lambda p: None if p["channel"] == 3 else {"Enc": {
            "subStream": {"size": "%d*%d" % SIZES[p["channel"]][0]}, "mainStream": dict(zip(("width", "height"), SIZES[p["channel"]][1]))}},
        "GetRtspUrl": lambda p: {"rtspUrl": {"subStream": f"rtsp://192.168.1.9:554/Preview_{p['channel'] + 1:02d}_sub"}} if p["channel"] == 0 else None,
        "GetAiState": lambda p: {"people": {"alarm_state": 1, "support": 1}, "vehicle": {"alarm_state": 0, "support": 1}, "dog_cat": {"alarm_state": 0, "support": 0}} if p["channel"] == 0 else None,
        "GetMdState": {"state": 1}, "GetWhiteLed": {"WhiteLed": {"state": 0}}, "SetWhiteLed": {"rspCode": 200}, **changes,
    }  # fmt: skip


def on(answers: dict, fn, **options):
    """Run fn(nvr, options, fake) against a recorder that gives these answers."""

    async def run():
        fake = fakes.FakeNvr()
        fake.answers = answers
        async with TestServer(fake.app) as server:
            opts = {**fakes.options(server.host, server.port), **options}
            nvr = NvrClient(lambda: load_credentials(opts))
            await nvr.start()
            try:
                return await fn(nvr, opts, fake)
            finally:
                await nvr.close()

    return asyncio.run(run())


def test_the_cameras_are_found_with_what_they_can_do():
    async def body(nvr, opts, _fake):
        kind, cams = await discover.find(nvr, opts)
        assert kind["model"] == "RLN8-410"
        assert [(c.id, c.name, c.online) for c in cams] == [("ch0", "Gate", True), ("ch2", "Yard", True), ("ch3", "Garden shed", False)]
        gate, yard, shed = cams
        assert (gate.light, gate.siren, gate.talk, gate.detects) == (True, True, True, ("motion", "person", "vehicle"))
        assert (yard.light, yard.siren, yard.talk, yard.detects) == (False, False, False, ("motion",))
        # At the address we know it by, on the port it says; the usual path where it doesn't name one.
        assert (gate.low_url, gate.high_url) == (f"rtsp://{nvr.host}:5544/Preview_01_sub", f"rtsp://{nvr.host}:5544/Preview_01_main")
        assert (gate.cell, yard.cell, yard.public()["wide"], gate.public()["wide"]) == ((448, 256), (768, 288), True, False)
        assert (shed.rotate, shed.cell[0] < shed.cell[1]) == (90, True)

    on(recorder(), body, cameras=[{"channel": 4, "rotate": 90, "name": "Garden shed"}])


def test_a_camera_without_a_recorder_and_a_recorder_without_live_video():
    async def one(nvr, opts, _fake):
        _, cams = await discover.find(nvr, opts)
        assert [(c.id, c.name) for c in cams] == [("ch0", "Home")]

    async def off(nvr, opts, _fake):
        with pytest.raises(NvrError, match="RTSP"):
            await discover.find(nvr, opts)

    on(recorder(GetChannelstatus=None), one)
    on(recorder(GetNetPort={"NetPort": {"rtspEnable": 0}}), off)


@pytest.mark.parametrize("size", [(640, 360), (640, 480), (896, 512), (1536, 576), (2560, 720), (1024, 768)])
def test_a_picture_has_the_camera_s_shape_in_whole_blocks(size):
    w, h = discover.cell_for(*size)
    assert w % 16 == h % 16 == 0 and abs(w / h / (size[0] / size[1]) - 1) < 0.012


def test_an_answer_nobody_has_seen_yet_is_said_and_does_not_end_the_search(monkeypatch, caplog):
    monkeypatch.setattr(main_module, "AGAIN_S", 0.01)
    monkeypatch.setattr(main_module, "LOOK_S", 0.01)

    async def nothing(*_):
        pass

    async def main():
        fake = fakes.FakeNvr()
        fake.answers = recorder(GetDevInfo={"DevInfo": ["another", "shape"]})
        async with TestServer(fake.app) as srv:
            opts = fakes.options(srv.host, srv.port)
            nvr = NvrClient(lambda: load_credentials(opts))
            await nvr.start()
            alerts = SimpleNamespace(use=nothing, shots=SimpleNamespace(tidy=nothing))
            first = SimpleNamespace(again=asyncio.Event())
            page = SimpleNamespace(exports=SimpleNamespace(prune=lambda: None), alerts=alerts, first=first, cameras=[], cutter=SimpleNamespace(rotations={}), problem="Looking", recorder={}, others=SimpleNamespace(look=lambda: None))
            part = SimpleNamespace(use=nothing, cameras=[], on=False)
            task = asyncio.create_task(main_module.look(page, nvr, part, part, part, SimpleNamespace(use=lambda _c: None, files=None), opts))

            async def until(done):
                for _ in range(300):
                    if done():
                        return True
                    await asyncio.sleep(0.01)

            try:
                assert await until(lambda: "doesn't know yet (AttributeError)" in page.problem)
                fake.answers = recorder()
                assert await until(lambda: page.cameras and not page.problem)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await nvr.close()

    asyncio.run(main())
    assert sum("doesn't know yet" in r.getMessage() for r in caplog.records) == 1 and fakes.PASSWORD not in caplog.text


def test_an_open_page_does_not_hold_up_the_end(tmp_path):
    async def main():
        async def video(request):  # go2rtc's side: pictures, for as long as somebody looks
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            while not ws.closed:
                await ws.send_bytes(b"x" * 1000)
                await asyncio.sleep(0.02)
            return ws

        go2rtc = web.Application()
        go2rtc.router.add_get("/ws", video)
        async with Rig(tmp_path) as rig, TestServer(go2rtc) as up:
            rig.server.streams = SimpleNamespace(names={"ch6"}, ws=lambda _src: (up.make_url("/ws"), {}))
            page = await rig.client.ws_connect("/api/live?src=ch6")
            assert (await page.receive()).type == WSMsgType.BINARY
            began, end = time.monotonic(), asyncio.create_task(rig.client.server.close())
            async for _ in page:
                pass
            await end
            assert page.close_code == 1001 and time.monotonic() - began < 2

    asyncio.run(main())


def test_home_assistants_own_cameras_are_kept_by_name(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            rig.server.controls = SimpleNamespace(state=lambda: asyncio.sleep(0, {}))
            rig.server.timeline, rig.server.events = SimpleNamespace(on=True, cells=lambda _c: {}), SimpleNamespace(works=True, hidden=set())
            before, kept = rig.server._rev(), lambda: json.loads((tmp_path / "settings.json").read_text())["others"]

            async def choose(*ids):
                return (await rig.client.post("/api/others", json={"cameras": ids})).status

            assert set(await asyncio.gather(*(choose(f"camera.n{i}") for i in range(12)))) == {200} and [f.name for f in tmp_path.glob("*.json")] == ["settings.json"]
            assert await choose("camera.front_door_live_view", "camera.garage", "camera.garage") == 200
            assert kept() == ["camera.front_door_live_view", "camera.garage"] and rig.server._rev() != before  # every open page looks again
            assert await choose("light.garage") == 400 and await choose("camera.a/../../b") == 400 and len(kept()) == 2
            assert (await rig.client.post("/api/phones", json={"phones": ["mobile_app_of_nobody"]})).status == 400
            assert (await rig.client.post("/api/ring", json={"camera": "camera.garage"})).status == 404

    asyncio.run(main())


def test_the_login_reaches_go2rtc_but_no_log_line():
    async def body(nvr, opts, _fake):
        _, cams = await discover.find(nvr, opts)
        login = load_credentials({**opts, "password": "a/b@c d"})
        url = streams.config(cams, lambda: login)["streams"]["ch0"][0]
        assert url.startswith("rtsp://admin:a%2Fb%40c%20d@")
        assert "a%2Fb" not in streams.LOGIN.sub("//***@", f'WRN error="dial" url={url}')

    on(recorder(), body)


def test_go2rtc_gets_nothing_the_app_knows(monkeypatch, tmp_path, caplog):
    """It fills ${NAME} into its settings from its surroundings, and the streams' addresses are the recorder's own words."""
    (tmp_path / "go2rtc").write_text("#!/bin/sh\nenv\n")
    (tmp_path / "go2rtc").chmod(0o755)
    monkeypatch.setattr(streams, "BINARY", str(tmp_path / "go2rtc"))
    monkeypatch.setattr(streams, "CONFIG", str(tmp_path / "go2rtc.json"))
    monkeypatch.setenv("SUPERVISOR_TOKEN", "the key")
    caplog.set_level("DEBUG")

    async def body(nvr, opts, _fake):
        s = streams.Streams(lambda: load_credentials(opts))
        await s.use((await discover.find(nvr, opts))[1])
        while "go2rtc ended" not in caplog.text:
            await asyncio.sleep(0.01)
        await s.close()
        assert "PATH=" in caplog.text and "the key" not in caplog.text

    on(recorder(), body)


def test_states_and_lights():
    async def body(nvr, opts, fake):
        c = Controls(nvr, lambda: load_credentials(opts))
        c.cameras = (await discover.find(nvr, opts))[1]
        s = await c.state()
        assert (s["nvr.person.ch0"], s["nvr.vehicle.ch0"], s["nvr.light.ch0"], s["nvr.siren.ch0"]) == ("on", "off", "off", "off")
        assert "nvr.light.ch2" not in s and "nvr.motion.ch3" not in s  # it has none; it is away
        await c.light(c.cameras, True)
        assert [p for n, p in fake.asked if n == "SetWhiteLed"] == [{"WhiteLed": {"channel": 0, "state": 1}}]
        c._asked = 0  # the recorder still tells the old state: ours counts for a moment
        assert (await c.state())["nvr.light.ch0"] == "on"
        with pytest.raises(NvrError, match="no light"):
            await c.light([x for x in c.cameras if x.id == "ch2"], True)
        fake.answers["GetAiState"] = {"people": 1}  # another shape: what is known stays
        c._asked = 0
        assert (await c.state())["nvr.light.ch0"] == "on"

    on(recorder(), body)


def test_a_siren_counts_its_times_so_it_ends_by_itself(monkeypatch):
    sent = []

    class Client:
        def __init__(self, *_, **__): ...
        async def connect(self): ...
        async def login(self): ...
        async def close(self): ...

        async def request(self, cmd, body, *, ch_id, ext):
            sent.append((cmd, ch_id, *(int(re.search(f"<{k}>(\\d+)<", body).group(1)) for k in ("channelId", "playMode", "playTimes", "onOff"))))

    monkeypatch.setattr(controls_module, "BcClient", Client)

    async def body(nvr, opts, _fake):
        c = Controls(nvr, lambda: load_credentials(opts))
        c.cameras = (await discover.find(nvr, opts))[1]
        await c.siren(c.cameras, 12)
        assert sent == [(263, 1, 0, 0, 3, 1)] and (await c.state())["nvr.siren.ch0"] == "on"
        sent.clear()
        await c.siren(c.cameras, 0)  # one that counts stops only after one by hand
        assert sent == [(263, 1, 0, 2, 1, 1), (263, 1, 0, 2, 1, 0)] and (await c.state())["nvr.siren.ch0"] == "off"

    on(recorder(), body)
