"""What this app records itself: written as it comes, played and saved like the recorder's, and deleted in time."""

import asyncio
import contextlib
import io
import os
import sys
import time
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rig import Rig  # noqa: E402
from videos import film  # noqa: E402

import tapes as tapes_module  # noqa: E402
from discover import Camera, arranged  # noqa: E402
from files import Files  # noqa: E402
from fmp4mux import Muxer, asc_config, head_muxer, sample_data  # noqa: E402
from sheets import DAY, Store  # noqa: E402
from streams import Own, Streams  # noqa: E402
from tapes import Clock, Tape, Tapes, Writer  # noqa: E402
from taps import upright  # noqa: E402
from timeline import Timeline  # noqa: E402
from views import Views  # noqa: E402

HOUR = 1_798_790_400  # a full one
DOOR = {"stream": "door", "stream_high": "door_hd", "id": "door", "name": "Door", "record_days": 7}


def sent(seconds: float, size=(320, 240)) -> tuple[list, bytes]:
    """What a camera sends: [(picture?, seconds, key, data)] with a key frame every 2 s, and its sound's description."""
    v, a = av.CodecContext.create("libx264", "w"), av.CodecContext.create("aac", "w")
    v.width, v.height, v.pix_fmt, v.framerate, v.time_base = *size, "yuv420p", 10, Fraction(1, 10)
    v.options = {"g": "20", "bf": "0", "preset": "ultrafast", "tune": "zerolatency", "sc_threshold": "0"}
    a.sample_rate, a.layout, a.format = 16000, "mono", "fltp"
    out, pieces = [], []
    for n in range(round(seconds * 10)):
        f = av.VideoFrame.from_image(Image.new("RGB", size, (n * 8 % 256, 80, 90)))
        f.pts = n
        out += [(True, n / 10, bool(p.is_keyframe), bytes(p)) for p in v.encode(f)]
    for n in range(round(seconds * 16000 / 1024)):
        s = av.AudioFrame(format="fltp", layout="mono", samples=1024)
        s.planes[0].update(bytes(s.planes[0].buffer_size))
        s.sample_rate, s.pts = 16000, n * 1024
        pieces += [bytes(p) for p in a.encode(s)]
    out += [(False, n * 0.064, False, data) for n, data in enumerate(pieces)]
    return sorted(out, key=lambda p: (p[1], not p[0])), bytes(a.extradata or b"")


def record(folder: Path, start: float, seconds: float, close: bool = True, size=(320, 240), sound: bool = True) -> Writer:
    """As if the camera had sent that from `start` on."""
    packets, asc = sent(seconds, size)
    writer = Writer(folder, "H264", asc_config(asc) if sound else None, {})
    for picture, t, key, data in packets:
        writer.picture(t + 50, start + t, key, data) if picture else writer.sound(start + t, data)
    if close:
        writer.close()
    return writer


def shown(data: bytes) -> tuple[list[float], float]:
    """(when each picture of a video shows, how long its sound is)"""
    with av.open(io.BytesIO(data)) as c:
        pictures = [float(f.time) for f in c.decode(video=0)]
    with av.open(io.BytesIO(data)) as c:
        return pictures, sum(f.samples for f in c.decode(audio=0)) / 16000


def test_everything_is_on_disk_as_it_comes_and_every_hour_has_a_file(tmp_path):
    record(tmp_path / "door", HOUR - 3.0, 9.0)
    first, second = sorted((tmp_path / "door").glob("*"))
    assert [first.stem, second.stem] == [f"{(HOUR - 3) * 1000}", f"{(HOUR + 1) * 1000}"]  # (a new one begins with a whole picture)
    a, b = (Tape(p, "door") for p in (first, second))
    assert [(p.start, p.end) for p in a.parts] == [] and a.recording().duration_s == 4.0 and [(p.start, p.end) for p in a.parts] == [(0, 2000), (2000, 4000)]
    assert b.recording().duration_s == pytest.approx(5.0, abs=0.05) and (b.muxer.width, b.muxer.height) == (320, 240)
    pictures, sound = shown(first.read_bytes())
    assert pictures == pytest.approx([n / 10 for n in range(40)]) and sound == pytest.approx(4.0, abs=0.2)
    assert len(shown(second.read_bytes())[0]) == 50


def test_the_one_being_written_plays_too_and_half_a_piece_is_no_piece(tmp_path):
    writer = record(tmp_path / "door", HOUR + 10, 5.0, close=False)
    path = next((tmp_path / "door").glob("*"))
    tape = Tape(path, "door")
    assert tape.recording().duration_s == 4.0  # (the last group is still coming in)
    writer.close()
    whole = path.read_bytes()
    path.write_bytes(whole[:-40])
    assert Tape(path, "door").recording().duration_s == 4.0 == tape.recording().duration_s
    path.write_bytes(whole)
    assert tape.recording().duration_s == pytest.approx(5.0, abs=0.05) and len(tape.parts) == 3
    for left in (b"\0" * 5000, whole[:300], whole[:30] + os.urandom(3000)):  # the power went
        path.write_bytes(left)
        assert Tape(path, "door").recording() is None


def heard(folder: Path, late=lambda t: 0.0, seconds: float = 12.0) -> list[float]:
    """Record with every piece of sound that much later than it was (None: it is lost). -> where in the file (s) the pieces are that aren't silence"""
    packets, asc = sent(seconds)
    writer, silence, n = Writer(folder, "H264", asc_config(asc), {}), tapes_module.silence(asc_config(asc)), 0
    for picture, t, key, data in packets:
        if picture:
            writer.picture(t, HOUR + t, key, data)
        elif late(t) is not None:
            n += 1
            writer.sound(HOUR + t + late(t), b"\x01" + n.to_bytes(4, "big"))
    writer.close()
    tape = Tape(next(folder.glob("*")), "door")
    assert tape.recording()
    at, out = 0, []
    for p in tape.parts:
        data = tape.read(p.start, p.start + 1)
        begins, where, pieces = tapes_module.fragment_tracks(data)[1]
        assert begins == at  # not a hole anywhere
        for _, size in pieces:
            if data[where : where + size] != silence:
                out.append(at / 16000)
            at, where = at + 1024, where + size
    assert at / 16000 == pytest.approx(seconds, abs=1.1)  # (and it goes on to the end)
    return out


def test_the_sound_is_where_its_picture_is_and_silence_where_there_is_none(tmp_path):
    pieces = [n * 0.064 for n in range(187)]
    assert heard(tmp_path / "a") == pytest.approx(pieces, abs=0.001)
    assert heard(tmp_path / "b", lambda t: None if 1.0 < t < 5.5 else 0.0) == pytest.approx([t for t in pieces if not 1.0 < t < 5.5], abs=0.065)
    assert heard(tmp_path / "c", lambda t: None) == []  # a microphone that is switched off: silence for a whole hour
    found = heard(tmp_path / "d", lambda t: max(0.0, 0.18 - t))  # the first ones came late, all at once
    assert found[-100:] == pytest.approx(pieces[-100:], abs=0.065) and 0 <= len(pieces) - len(found) <= 3
    assert len(shown((record(tmp_path / "e", HOUR, 4.0), next((tmp_path / "e").glob("*")).read_bytes())[1])[0]) == 40
    with pytest.raises(ValueError):  # without the description of the picture there is nothing to write
        Writer(tmp_path / "x", "H264", None, {}).picture(0, HOUR, True, b"\0\0\0\1\x65abc")


def test_a_stream_that_ends_is_kept_and_one_with_b_frames_refused(tmp_path):
    cam = arranged([], {"cameras": [DOOR]})[0]
    film(tmp_path / "plain.ts", 5.0)
    with pytest.raises(ConnectionError):
        tapes_module.Recorder(cam, str(tmp_path / "plain.ts"), tmp_path / "plain")._record()
    tape = Tape(next((tmp_path / "plain").glob("*")), "door")
    assert tape.recording().duration_s == pytest.approx(5.0, abs=0.2) and tape.muxer.audio is None  # (this stream doesn't describe its sound)
    with av.open(str(tmp_path / "b.ts"), "w", format="mpegts") as out:
        v = out.add_stream("libx264", rate=10, options={"x264-params": "keyint=20:bframes=3:b-adapt=0:scenecut=0"})
        v.codec_context.width, v.codec_context.height, v.codec_context.pix_fmt = 320, 240, "yuv420p"
        for n in range(40):
            f = av.VideoFrame.from_image(Image.effect_noise((320, 240), 40).convert("RGB"))
            f.pts = n
            out.mux(v.encode(f))
        out.mux(v.encode(None))
    with pytest.raises(ValueError, match="B-frames"):
        tapes_module.Recorder(cam, str(tmp_path / "b.ts"), tmp_path / "b")._record()


def test_a_picture_of_another_shape_is_cut_not_squeezed():
    img = Image.new("RGB", (400, 300), "black")
    ImageDraw.Draw(img).ellipse((100, 50, 300, 250), fill="white")
    got = upright(av.VideoFrame.from_image(img), (512, 288), 0).convert("L").point(lambda v: 255 * (v > 128)).getbbox()
    assert got[2] - got[0] == pytest.approx(got[3] - got[1], abs=4) and got[2] - got[0] > 240


def test_a_camera_s_clock():
    clock = Clock()
    assert [clock.at(5.0, 1000.0), clock.at(5.1, 1000.4), clock.at(5.2, 1000.15)] == pytest.approx([1000.0, 1000.1, 1000.15], abs=1e-3)  # (the least delay)
    for t, now in ((900.0, 1000.3), (4.0, 1000.3)):  # it began anew: far ahead of its time, or a little earlier than before
        with pytest.raises(tapes_module.Anew):
            clock.at(t, now)
    assert clock.at(20.2, 1015.2) == pytest.approx(1015.15, abs=0.1)  # a hole of 15 s
    assert clock.at(20.3, 1030.0) == pytest.approx(1015.25, abs=0.1)  # one that comes late is that old
    for t, now in ((20.4, 1036.0), (20.4, 1000.0)):  # the next ones, but late for too long, or too early: that isn't a new stream
        with pytest.raises(ConnectionError):
            clock.at(t, now)


def read(runs, tmp_path, monkeypatch) -> None:
    """The recorder reads one connection, on which this comes: [(when, the first time of the pictures, or None: there are none, and of the sound,
    for how long if not for 5 s)]"""
    packets, asc = sent(5.0)
    now = [runs[0][0]]
    monkeypatch.setattr(tapes_module.time, "time", lambda: now[0])

    class Packet(bytes):
        dts, time_base = None, 1

    def stream():
        for first, pictures, sounds, *seconds in runs:
            for picture, t, key, data in packets:
                if picture and pictures is None or seconds and t >= seconds[0]:
                    continue
                p = Packet(data)
                p.size, p.pts, p.is_keyframe, p.stream = len(data), t + (pictures if picture else sounds), key, SimpleNamespace(index=0 if picture else 1)
                now[0] = first + t
                yield p

    codec = lambda name, extra: SimpleNamespace(name=name, extradata=extra)  # noqa: E731
    source = SimpleNamespace(streams=SimpleNamespace(video=[SimpleNamespace(index=0, codec_context=codec("h264", b""))], audio=[SimpleNamespace(index=1, codec_context=codec("aac", asc))]), demux=stream)
    monkeypatch.setattr(tapes_module.av, "open", lambda *a, **k: contextlib.nullcontext(source))
    try:
        tapes_module.Recorder(arranged([], {"cameras": [DOOR]})[0], "rtsp://x", tmp_path)._record()
    finally:
        monkeypatch.undo()


def test_a_stream_that_begins_anew_goes_on_in_a_new_file(tmp_path, monkeypatch):
    """go2rtc lost the camera and has called it again. To us it is the same connection, with times from anywhere."""
    with pytest.raises(ConnectionError, match="ended"):  # only then
        read([(HOUR + 10, 700.0, 900.0), (HOUR + 27, 3.0, 88_000.0), (HOUR + 40, 1.0, 5.0)], tmp_path, monkeypatch)
    files = sorted(tmp_path.glob("*.mp4"))
    assert [int(f.stem) / 1000 - HOUR for f in files] == pytest.approx([10, 27, 40], abs=0.1)
    for f in files:
        pictures, sound = shown(f.read_bytes())
        assert pictures == pytest.approx([n / 10 for n in range(50)], abs=0.02) and sound == pytest.approx(5.0, abs=0.3)


def test_a_camera_that_stood_still_goes_on_over_the_same_connection(tmp_path, monkeypatch):
    """As one does it for 10 s: what was on its way comes late, the rest in time, and nothing of what was between."""
    with pytest.raises(ConnectionError, match="ended"):
        read([(HOUR + 10, 700.0, 900.0), (HOUR + 25.5, 705.0, 905.0, 0.05), (HOUR + 25.6, 715.6, 915.6)], tmp_path, monkeypatch)
    files = sorted(tmp_path.glob("*.mp4"))
    assert [int(f.stem) / 1000 - HOUR for f in files] == pytest.approx([10, 25.6], abs=0.1)
    assert [len(shown(f.read_bytes())[0]) for f in files] == [51, 50]  # no picture stays for 10 s, and none is missing


def test_when_only_its_sound_comes_back_the_camera_is_called_again(tmp_path, monkeypatch):
    with pytest.raises(ConnectionError, match="only its sound"):
        read([(HOUR + 10, 700.0, 900.0), *((HOUR + 20 + n * 5, None, 3.0 + n * 5) for n in range(6))], tmp_path, monkeypatch)


def test_a_head_says_what_it_was_made_from():
    vps, sps, pps = (bytes.fromhex(h) for h in (
        "40010c01ffff01600000030090000003000003007b959809", "42010101600000030090000003000003007ba003c08010e596566924caf0168080000003008000000c8400", "4401c172b46240"))  # fmt: skip
    sound = asc_config(bytes.fromhex("1408"))
    assert (sound.rate, sound.channels, sound.codec) == (16000, 1, "mp4a.40.2") and asc_config(b"") is None and asc_config(b"\x07\xff") is None
    packets, _ = sent(0.3)
    h264 = Muxer("H264", sample_data("H264", packets[0][3])[1], sound)
    for m in (h264, Muxer("H265", {32: vps, 33: sps, 34: pps}, None)):
        again = head_muxer(m.init_segment())
        assert (again.init_segment(), again.codecs, again.params) == (m.init_segment(), m.codecs, m.params)


def test_a_recording_that_somebody_plays_grows_for_the_next_one_too(tmp_path):
    tapes = Tapes(tmp_path, lambda name, what: "")
    writer = record(tmp_path / "door", HOUR, 7.0, close=False)
    job = tapes.job(tapes.find("door", HOUR * 1000))
    assert job.plan()[-1][0] == "t4000-6000.m4s"
    tapes._known = True
    tapes.tidy()  # forgets what it knows of the files; the job goes on
    writer.close()
    job.update(tapes.find("door", HOUR * 1000))
    assert job.plan()[-1][0].startswith("t6000-") and sum(s for _, s in job.plan()) == pytest.approx(7.0, abs=0.05)


def test_a_moment_plays_and_a_part_of_it_can_be_kept(tmp_path, monkeypatch):
    async def main():
        async with Rig(tmp_path) as rig:
            start = (time.time() - 100) // 3600 * 3600 + 5  # (within one hour)
            start -= 3600 if start + 40 > time.time() else 0
            root = tmp_path / "r"
            record(root / "door", start, 9.0)
            record(root / "door", start + 20, 6.0)
            tapes = Tapes(root, lambda name, what: "")
            tapes._days = {"door": 7}
            rig.server.tapes = rig.players.tapes = rig.cutter.tapes = tapes
            rig.players._make = tapes.job
            rig.server.cameras = [*rig.server.cameras, *arranged([], {"cameras": [DOOR, {"stream": "gate"}, {**DOOR, "id": "6"}]})]
            record(root / "6", start, 3.0)
            at = lambda s: round((start + s) * 1000)  # noqa: E731
            name = f"door.{at(0)}"

            status, st = await rig.play(at(5), channel="door")
            assert status == 200 and st["ready"] and st["name"] == name and st["target_s"] == 5 and (st["file_start_ms"], st["width"]) == (at(0), 320)
            assert st["codecs"].startswith("avc1.") and st["codecs"].endswith(",mp4a.40.2")
            text = await (await rig.client.get(f"/hls/{name}/index.m3u8", params={"c": "c1", "start": "5"})).text()
            uris = [line for line in text.splitlines() if line and not line.startswith("#")]
            assert uris[:2] == ["t0-2000.m4s?c=c1", "t2000-4000.m4s?c=c1"] and len(uris) == 5 and "TIME-OFFSET=5.000" in text
            rig.players.jobs.clear()  # the app was started again: the player goes on asking
            parts = [await (await rig.client.get(f"/hls/{name}/{uri}")).read() for uri in ("init.mp4?c=c1", *uris)]
            assert len(shown(b"".join(parts))[0]) == 90 and len(shown(parts[0] + parts[3])[0]) == 20
            assert (await rig.play(st["file_end_ms"] + 1000, channel="door"))[1]["name"] == f"door.{at(20)}"  # (the page goes on so)
            assert (await rig.play(at(21), channel="door"))[1]["name"] == f"door.{at(20)}"
            assert (await rig.play(at(15), channel="door"))[1]["name"] == f"door.{at(20)}"  # a hole: what comes next
            assert (await rig.play(at(-900), channel="door"))[1]["error"] == "no_recording"
            assert [(await rig.play(at(5), channel=c))[0] for c in ("gate", "nobody", "../door")] == [400] * 3
            assert (await (await rig.client.get("/timeline/live.json")).json())["tapes"] == {"door": at(0)}

            assert (await rig.play(at(1), channel="6"))[1]["name"] == f"6.{at(0)}"  # its own id, not the recorder's number 6

            record(root / "door", start - 3600 * 5, 2.0)
            read, was = [], Tape.recording
            monkeypatch.setattr(Tape, "recording", lambda self: read.append(self.start_ms) or was(self))
            tapes._tapes.clear()
            tapes.parts("door", at(21), at(22))
            assert read == [at(20)]  # no more than it takes
            monkeypatch.setattr(Tape, "recording", was)
            r = await (await rig.client.post("/api/cut", json={"channel": "door", "from": at(3), "to": at(22.5), "title": "Door"})).json()
            for _ in range(200):
                r = await (await rig.client.get(f"/api/cut/{r['id']}")).json()
                if r["state"] not in ("waiting", "reading"):
                    break
                await asyncio.sleep(0.05)
            assert r["state"] == "done" and r["progress"] == 1.0 and r["file"].startswith("Door "), r
            pictures, sound = shown(await (await rig.client.get("/" + r["url"])).read())
            assert len(pictures) == 70 + 25 and r["seconds"] == pytest.approx(9.5, abs=0.1) and sound == pytest.approx(9.5, abs=0.4)  # from the key frame before it
            r = await (await rig.client.post("/api/cut", json={"channel": "door", "from": at(-500), "to": at(-400)})).json()
            await asyncio.sleep(0.1)
            assert (await (await rig.client.get(f"/api/cut/{r['id']}")).json())["state"] == "error"

            # A part that goes on where there is no sound, and then another picture: it has what fits into one file.
            record(root / "door", start + 26, 4.0, sound=False)
            record(root / "door", start + 30, 4.0, size=(160, 120))
            r = await (await rig.client.post("/api/cut", json={"channel": "door", "from": at(20), "to": at(34)})).json()
            while r["state"] in ("waiting", "reading"):
                await asyncio.sleep(0.05)
                r = await (await rig.client.get(f"/api/cut/{r['id']}")).json()
            pictures, sound = shown(await (await rig.client.get("/" + r["url"])).read())
            assert (r["state"], len(pictures)) == ("done", 60 + 40) and sound == pytest.approx(6.0, abs=0.3), r

    asyncio.run(main())


def test_they_go_when_their_days_are_over_and_earlier_when_the_disk_is_full(tmp_path, monkeypatch):
    tapes, now = Tapes(tmp_path, lambda name, what: ""), time.time()
    tapes._days = {"door": 3}

    def there() -> dict:
        return {d.name: sorted(round((now - p.stat().st_mtime) / DAY, 1) for p in d.glob("*")) for d in tmp_path.glob("*") if [*d.glob("*")]}

    def put(camera: str, *days: float) -> None:
        for d in days:
            path = tmp_path / camera / f"{round((now - d * DAY) * 1000)}.mp4"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"x")
            os.utime(path, (now - d * DAY,) * 2)

    put("door", 0, 1, 2.9, 3.1)
    put("gone", 6.9, 7.1)  # it isn't recorded any more
    put("long_gone", 8)
    tapes.tidy()
    assert there() == {"door": [0, 1, 2.9], "gone": [6.9]}

    async def begins():  # nothing is known of the cameras yet
        await asyncio.wait([asyncio.create_task(Tapes(tmp_path, lambda name, what: "").run())], timeout=0.2)

    put("door", 2.95)
    put("gone", 8)
    asyncio.run(begins())
    assert there() == {"door": [0, 1, 2.9, 3.0], "gone": [6.9, 8.0]}
    os.remove(min((tmp_path / "gone").glob("*")))
    os.remove(min((tmp_path / "door").glob("*")))
    free = iter([1, 1, 10**12])
    monkeypatch.setattr(tapes_module.shutil, "disk_usage", lambda _path: SimpleNamespace(free=next(free)))
    tapes.tidy()
    assert there() == {"door": [0, 1]}
    monkeypatch.setattr(tapes_module.shutil, "disk_usage", lambda _path: SimpleNamespace(free=1))
    tapes.tidy()
    assert there() == {"door": [0]}  # never the one being written


def test_the_options_name_what_is_recorded_and_nothing_else_takes_pictures_of_it(tmp_path, monkeypatch):
    cams = arranged([], {"cameras": [DOOR, {**DOOR, "id": "gate", "stream_record": "gate_rec"}, {"stream": "yard"}, {"channel": 1, "record_days": 3}]})
    assert [(c.id, c.record, c.record_days, c.records, c.tap) for c in cams] == [("door", "door_hd", 7, "door", "door_rec"), ("gate", "gate_rec", 7, "gate", "gate_rec"), ("yard", "yard", 0, None, "yard")]
    assert [c.public()["records"] for c in cams] == ["door", "gate", None] and Camera("ch3", 3, "", True, (4, 3), (4, 3), "", "").records == 3
    started = []
    monkeypatch.setattr(tapes_module.Recorder, "start", lambda self: started.append((self.cam.id, self.url)))
    monkeypatch.setattr("timeline.Tap.start", lambda self: started.append((self.cam.id, self.url)))
    monkeypatch.setattr("views.Recorder.start", lambda self: started.append(("live view", self.cam.id)))

    async def main():
        streams = Streams(lambda: None, Own({"go2rtc_address": "house"}))
        await streams.use(cams)
        tapes, timeline, views = Tapes(tmp_path / "r", streams.rtsp), Timeline(tmp_path, 30, 7, None, streams.rtsp), Views(tmp_path, streams.own, lambda *_: None)
        for use in (tapes.use, views.use, tapes.use):  # (the same again: nothing new)
            use(cams)
        await timeline.use(cams)
        whole, silent = "rtsp://house:8554/{}?video&audio=aac", "rtsp://house:8554/{}?video"
        assert started == [("door", whole.format("door_hd")), ("gate", whole.format("gate_rec")), ("live view", "yard"), ("door", silent.format("door_hd")), ("gate", silent.format("gate_rec"))]
        first = tapes.recorders["door"]
        tapes.use(arranged([], {"cameras": [{**DOOR, "stream_record": "other"}]}))
        assert first._over.is_set() and list(tapes.recorders) == ["door"] and tapes.recorders["door"].cam.record == "other"

    asyncio.run(main())
    files = Files(tmp_path / "media", tmp_path, Store(tmp_path, 30))
    files.cams, looked = cams, []
    monkeypatch.setattr(files, "_latest", lambda cam: looked.append(cam.id))
    monkeypatch.setattr(files, "_photos", lambda cam: None)
    files._stills()
    assert looked == ["yard"]
