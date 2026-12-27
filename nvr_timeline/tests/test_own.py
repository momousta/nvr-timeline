"""Together with what the user has already: ids and streams of their own, clips of their automations, Home Assistant's Reolink cameras."""

import asyncio
import base64
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import av
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rig import A_START, Rig, ms  # noqa: E402
from videos import film  # noqa: E402

import files as files_module  # noqa: E402
import main as main_module  # noqa: E402
import recent  # noqa: E402
import streams  # noqa: E402
from discover import Camera, arranged  # noqa: E402
from events import Events  # noqa: E402
from files import Files  # noqa: E402
from others import reolink_there  # noqa: E402
from keeper import Keeper  # noqa: E402
from past import KeyReader  # noqa: E402
from reolink import Credentials, load_credentials  # noqa: E402
from sheets import DAY, Store  # noqa: E402
from taps import Tap  # noqa: E402

TOKEN = "t" * 40
ME = {"Authorization": f"Bearer {TOKEN}"}
DOOR = {"stream": "ring door", "stream_h264": "door_264", "id": "door", "name": "Door", "talk": True, "zoom": 1.5, "rings": "binary_sensor.ding", "light": "light.porch"}


def video(path, seconds, size):
    film(path, seconds, None, size)
    return path


def cam(channel, cid="", **more):
    return Camera(cid or f"ch{channel}", channel, f"Camera {channel}", True, (896, 512), (3840, 2160), f"rtsp://nvr/{channel}", f"rtsp://nvr/{channel}h", **more)


def test_the_options_add_cameras_and_may_give_the_order():
    found = [cam(0), cam(1, "yard")]
    ids = lambda *listed: [c.id for c in arranged(found, {"cameras": list(listed)})]  # noqa: E731
    assert ids() == ids({"channel": 2, "rotate": 90}) == ["ch0", "yard"]  # (not every one is named: the recorder's order)
    assert ids({"channel": 2}, DOOR, {"channel": 1}) == ["yard", "door", "ch0"]
    assert ids(DOOR) == ["ch0", "yard", "door"] and ids(DOOR, DOOR, {"stream": "x", "id": "yard"}) == ["ch0", "yard", "door"]
    assert ids({"stream": "Gate.Süd " + "x" * 50}, {"stream": "b", "id": "ch3"}) == ["ch0", "yard", "gate_s_d_" + "x" * 31, "b"]  # (ch3 is the recorder's)
    door = arranged([], {"cameras": [DOOR]})[0].public()
    assert (door["nvr"], door["hd"], door["alt"], door["rtc"], door["talk"], door["zoom"], door["light"], door["siren"]) == (None, "", "door_alt", True, True, 1.5, "light.porch", "")
    assert door["detect"] == {"visitor": "binary_sensor.ding"} and arranged([], {"cameras": [DOOR]})[0].cell == (512, 288)


def test_streams_of_an_own_go2rtc_leave_the_recorder_alone():
    async def main():
        own = streams.Own({"go2rtc_address": "box", "go2rtc_username": "me", "go2rtc_password": "a/b"})
        s = streams.Streams(lambda: Credentials("nvr", 80, False, "admin", "secret", 9000), own)
        cams = [cam(0, own=("low", "high", "")), *arranged([], {"cameras": [DOOR]})]
        await s.use(cams)
        assert s._task is None and s.running and set(s.names) == {"ch0", "ch0_hd", "door", "door_hd", "door_alt"}
        assert s.ws("door")[0] == "ws://box:1984/api/ws?src=ring%20door" and s.ws("ch0_hd")[0].endswith("=high") and s.ws("door")[1]["Authorization"].startswith("Basic ")
        assert s.rtsp("ch0") == "rtsp://me:a%2Fb@box:8554/low?video"
        assert streams.config([*cams, cam(1)], s._credentials)["streams"].keys() == {"ch1", "ch1_hd"}
    asyncio.run(main())
    assert streams.told(OSError("[Errno 111] Connection refused: 'rtsp://me:secret@box:8554/low'")) == "[Errno 111] Connection refused"


def test_the_last_seconds_as_a_clip(tmp_path):
    """From before it was asked for, upright."""
    path = video(tmp_path / "v.mp4", 6, (320, 180))
    store, side = Store(tmp_path / "s"), cam(0, rotate=90)
    store.set_cameras({"ch0": side.cell})
    tap = Tap(side, str(path), store, keeps=True)
    with pytest.raises(ConnectionError):
        tap._read()
    came = list(tap.buffer)
    assert came[0].key
    now = time.time()
    tap.buffer.clear()
    tap.buffer.extend(type(p)(now - 6 + n * 6 / len(came), p.key, p.data, p.pts, p.dts) for n, p in enumerate(came))
    made = recent.gif(tap, -3, 2, fps=4, width=90)
    (tmp_path / "c.gif").write_bytes(made)
    with Image.open(tmp_path / "c.gif") as g:
        assert g.size == (90, 160) and 6 <= g.n_frames <= 9
    (tmp_path / "c.mp4").write_bytes(recent.mp4(tap, -3, 2))
    with av.open(str(tmp_path / "c.mp4")) as c:
        assert next(c.decode(video=0)).key_frame
    (tmp_path / "c.jpg").write_bytes(recent.jpeg(tap))
    assert Image.open(tmp_path / "c.jpg").size == (180, 320)
    with pytest.raises(recent.ClipError):
        recent.gif(tap, 60, 5)
    tap.buffer.clear()


def test_scripts_need_the_token(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            ask = {"channel": 6, "stream": "main", "from": ms(A_START) + 10_000, "to": ms(A_START) + 14_000}
            for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": f"Bearer {TOKEN}x"}, ME):  # (there is no token in the options)
                assert (await rig.client.post("/api/frames", json=ask, headers=headers)).status == 401
            rig.server.token, rig.server.frames = TOKEN, KeyReader(rig.nvr, rig.credentials)
            rig.closing.append(rig.server.frames.close)
            assert (await rig.client.get("/api/clip?camera=ch6")).status == 401
            assert (await rig.client.get("/api/clip?camera=ch6", headers=ME)).status == 404  # (no live video in this test)
            r = await (await rig.client.post("/api/frames", json=ask, headers=ME)).json()
            times = [f["t"] for f in r["frames"]]
            assert times == sorted(times) and ask["from"] - 1500 <= times[0] and times[-1] <= ask["to"] and len(times) >= 4
            assert base64.b64decode(r["frames"][0]["data"])[:4] == b"\0\0\0\1" and r["codec"] in ("H264", "H265") and r["complete"]
            assert (await rig.client.post("/api/frames", json={**ask, "to": ask["from"] + 200_000}, headers=ME)).status == 400
            live = {"channel": 7, "from": round(time.time() * 1000) - 12_000, "to": round(time.time() * 1000)}
            r = await (await rig.client.post("/api/frames", json=live, headers=ME)).json()
            assert r["frames"] and not r["complete"]  # as far as the recorder has it
    asyncio.run(main())


@pytest.fixture
def saved(tmp_path, monkeypatch):
    """Files of the user's automations: a camera of the recorder's, and one that has a stream of its own."""
    monkeypatch.setenv("TZ", "America/New_York")
    monkeypatch.setattr(files_module, "WRITTEN_S", -1)
    media = tmp_path / "snapshots"
    (media / "ch0").mkdir(parents=True)
    (media / "door").mkdir()
    (media / "_stills").mkdir()
    return media


def test_the_list_is_what_the_automations_saved(tmp_path, saved):
    at = int(time.time()) - 3600
    store = Store(tmp_path / "timeline")
    f = Files(saved, tmp_path / "timeline", store)
    stamp = lambda t: datetime.fromtimestamp(t, f.tz).strftime("%Y%m%d_%H%M%S")  # noqa: E731
    photo = lambda path, color="red", size=(640, 360): Image.new("RGB", size, color).save(path)  # noqa: E731
    photo(saved / "ch0" / f"person_{stamp(at)}.gif")
    photo(saved / "ch0" / f"person_{stamp(at)}_snapshot.jpg", "blue")
    (saved / "ch0" / f"person_{stamp(at)}.txt").write_text(" 2  people\n")
    photo(saved / "ch0" / f"car_{stamp(at + 60)}.gif")
    photo(saved / "door" / f"car_{stamp(at + 100)}.gif")  # the same car, at another camera
    (saved / "door" / f"car_{stamp(at + 100)}.txt").write_text("The blue one")
    photo(saved / "ch0" / f"snapshot_{stamp(at)}.jpg")
    (saved / "ch0" / "person_2026.jpg").touch()
    video(saved / "door" / f"garage_door_opened_{stamp(at)}.mp4", 5, (320, 180))
    f.cams = [cam(0), *arranged([], {"cameras": [DOOR]})]
    store.set_cameras({c.id: c.cell for c in f.cams})
    f._look()
    day = f.day(at // DAY) if at // DAY == (at + 100) // DAY else {**f.day(at // DAY), **f.day((at + 100) // DAY)}
    assert day["ch0"][0] == [at, "person", 0, 0, "2 people", "sg"] and day["ch0"][1] == [at + 60, "car", 0, 0, "The blue one", "g"]
    assert day["door"][0][:2] == [at, "garage_door_opened"] and 4 < day["door"][0][2] < 6 and day["door"][0][5] == "v"
    small = f.picture("ch0", f"person_{at}")
    assert Image.open(small).size == (480, 270) and Image.open(small).getpixel((5, 5))[2] > 200  # of the photo
    assert f.path("ch0", f"person_{at}", "gif").name.endswith(".gif") and f.path("ch0", f"person_{at}", "jpg").name.endswith("_snapshot.jpg")
    assert f.path("ch0", f"person_{at}", "mp4") is f.path("ch0", "../../x", "jpg") is f.path("nobody", f"person_{at}", "jpg") is None

    # Its small picture goes with the files; a name that comes later is on the list with the next look.
    for p in (saved / "ch0").glob("person_*"):
        p.unlink()
    (saved / "ch0" / f"car_{stamp(at + 60)}.txt").write_text("A van")
    f._look()
    assert not small.exists() and f.picture("ch0", f"person_{at}") is None
    assert [e[4] for d in {at // DAY, (at + 60) // DAY} for e in f.day(d).get("ch0", [])] == ["A van"]


def test_a_camera_without_a_recorder_gets_its_pictures_from_them(tmp_path, saved):
    at = int(time.time()) // 60 * 60 - 7200
    store = Store(tmp_path / "timeline")
    f = Files(saved, tmp_path / "timeline", store)
    stamp = datetime.fromtimestamp(at, f.tz).strftime("%Y%m%d_%H%M%S")
    clip = video(saved / "door" / f"motion_{stamp}.mp4", 25, (320, 180))
    still = saved / "_stills" / "door.jpg"
    Image.new("RGB", (640, 360), "green").save(still)
    for p, t in ((clip, at), (still, at - 600)):
        os.utime(p, (t, t))
    f.cams = arranged([], {"cameras": [DOOR]})
    store.set_cameras({c.id: c.cell for c in f.cams})
    f._stills()
    assert all(store.has("door", "2", (at + s) // 10) for s in (0, 10, 20)) and store.has("door", "1", (at - 600) // 60) and not store.has("door", "2", (at - 600) // 10)


def test_events_are_theirs_then_and_the_live_views_ours(tmp_path):
    async def main():
        files = SimpleNamespace(day=lambda d: {"door": [[d * DAY + 50, "person", 9.5, 0, "Two", "gv"]]} if d == 20000 else {}, revs={"20000": "aa"}, picture=lambda *_: None)
        ev = Events(tmp_path, 30, 7, None, None, None, files)
        ev.use([cam(0)])
        assert not ev.works and ev._next(time.time()) is None
        await ev.add("door", 20000 * DAY + 10, "live", 5.0, 0.4)
        await ev.add("ch0", 20000 * DAY + 20, "person", 5)  # what the recorder said before the option was set
        assert ev.day(20000) == {"door": [[20000 * DAY + 10, "live", 5.0, 0.4], [20000 * DAY + 50, "person", 9.5, 0, "Two", "gv"]]}
        assert ev.versions()["20000"].endswith("aa") and ev.day(19999) == {}
    asyncio.run(main())


def reolink(uid, address, *entities):
    home = SimpleNamespace(devices={uid: {"identifiers": [["reolink", uid]], "configuration_url": f"http://{address}:80"}}, entities={})
    for eid, unique in entities:
        home.entities[eid] = {"entity_id": eid, "platform": "reolink", "unique_id": unique, "disabled_by": None}
    return home


def test_what_home_assistant_has_of_the_recorders_cameras():
    home = reolink("UID1", "192.0.2.9", ("binary_sensor.yard_person", "UID1_0_person"), ("light.yard", "UID1_0_floodlight"), ("siren.yard", "UID1_0_siren"),
                   ("number.yard", "UID1_0_floodlight_brightness"), ("binary_sensor.other", "UID2_0_person"), ("switch.x", "UID1_0_siren"), ("binary_sensor.gate_motion", "UID1_CAM9_motion"))  # fmt: skip
    there = {"0": {"person": "binary_sensor.yard_person", "light": "light.yard", "siren": "siren.yard"}, "CAM9": {"motion": "binary_sensor.gate_motion"}}
    home.devices["UID2"] = {"identifiers": [["reolink", "UID2"]], "configuration_url": None}
    assert reolink_there(home, "192.0.2.9") == there and reolink_there(home, "192.0.2.8") == {}  # another Reolink camera isn't the recorder
    both = cam(0, light=True, detects=("motion", "person"), entities={"siren": "switch.mine"}).public(there["0"])
    assert both["light"] == "light.yard" and both["siren"] == "switch.mine" and both["detect"] == {"motion": "nvr.motion.ch0", "person": "binary_sensor.yard_person"}


@pytest.mark.parametrize("login", [{"address": "127.0.0.1", "port": 9, "username": "a", "password": "b"}, {}])
def test_the_named_cameras_show_while_the_recorder_is_away(tmp_path, login):
    """The door's Answer doesn't wait for it, nor for its password at the first start."""
    async def main():
        async with Rig(tmp_path) as rig:
            server, options = rig.server, {**login, "cameras": [DOOR]}
            server.cameras, server.views = [], SimpleNamespace(use=lambda _c: None, recording=dict)
            server.streams, server.controls = streams.Streams(lambda: load_credentials(options)), SimpleNamespace()
            rig.nvr._credentials = lambda: load_credentials(options)
            task = asyncio.create_task(main_module.look(server, rig.nvr, server.streams, server.controls, server.timeline, server.events, options))
            try:
                for _ in range(200):
                    if server.cameras and server.problem != "Looking for the cameras\u2026":
                        break
                    await asyncio.sleep(0.05)
                page = await (await rig.client.get("/timeline/cameras.json")).json()
                assert [c["id"] for c in page["cameras"]] == ["door"] and page["problem"] and page["setup"]  # it asks for the recorder all the same
                assert (await rig.client.get("/timeline/v/%2Ftmp%2Fx/live_1234567890.mp4")).status == 404
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    asyncio.run(main())


def test_a_videos_address_leads_nowhere_else(tmp_path):
    k = Keeper(None, None, None, SimpleNamespace(root=tmp_path, also={"camera.door"}), 0)
    assert k.video("door", "live_1798000000").name == k.path("door", "live", 1798000000).name and k.video("camera.door", "live_1798000000")
    assert k.video("/tmp/x", "live_1798000000") is k.video("..", "live_1798000000") is k.video("camera.other", "live_1798000000") is None
