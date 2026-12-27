"""A live view that somebody watches is recorded (views.py)."""

import json
import os
import random
import sys
import threading
import time
from fractions import Fraction
from queue import SimpleQueue

import av
import pytest
from PIL import Image, ImageFont

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import views  # noqa: E402
from discover import Camera  # noqa: E402
from streams import Own  # noqa: E402
from views import Recorder, Take, watched  # noqa: E402

T0 = 1798048864.0
FPS = 15
CAM = Camera("garage", None, "Garage", True, (1920, 1080), (1920, 1080), "", "", own=("ring_garage", "", "camera.garage"))
OWN = Own({"go2rtc_address": "there"})


@pytest.fixture(autouse=True)


def font(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("font") / "font.ttf"
    path.write_bytes(ImageFont.load_default(20).font_bytes)
    monkeypatch.setattr(views, "FONT", str(path))


def began(path) -> float:
    """When its first picture was taken, after T0 (s)."""
    return int(path.stem.rpartition("_")[2]) / 1000 - T0


def picture(folder, seconds, gop=FPS * 2, size=(640, 360), late=0.4):
    """What a camera sends as a file: a picture that goes from dark to light, `late` s after the sound's beginning."""
    path = folder / "video.ts"
    with av.open(str(path), "w", format="mpegts") as out:
        s = out.add_stream("libx264", rate=FPS)
        ctx = s.codec_context
        ctx.width, ctx.height, ctx.pix_fmt, ctx.gop_size, ctx.time_base = *size, "yuv420p", gop, Fraction(1, 90000)
        ctx.options = {"preset": "ultrafast", "tune": "zerolatency"}
        for n in range(int(seconds * FPS)):
            f = av.VideoFrame.from_image(Image.new("RGB", size, (40 + n % 150,) * 3))
            f.pts, f.time_base = round((n / FPS + late + 0.02) * 90000), Fraction(1, 90000)
            out.mux(s.encode(f))
        out.mux(s.encode(None))
    return path


def sound(folder, seconds):
    path = folder / "sound.ts"
    with av.open(str(path), "w", format="mpegts") as out:
        s = out.add_stream("libopus", rate=48000)
        s.codec_context.layout = "mono"
        for n in range(int(seconds * 50)):
            f = av.AudioFrame(format="s16", layout="mono", samples=960)
            f.planes[0].update(bytes(f.planes[0].buffer_size))
            f.sample_rate, f.pts, f.time_base = 48000, (n + 1) * 960, Fraction(1, 48000)
            out.mux(s.encode(f))
        out.mux(s.encode(None))
    return path


def finish(take):
    """-> the finished video, as `Recorder.record` makes it"""
    kept = (part := take.end()) and views.keep(part)
    return kept and kept[0]


def record(take, *files, shuffle=True, skip=0.0, drop=lambda kind, at: False):
    """The packets as they come over the air, the first picture at T0: some overtake each other. `skip`: s that were over
    before the recorder joined. -> the finished video"""
    rnd, came, open_ = random.Random(3), [], []
    for path in files:
        src = av.open(str(path))
        open_.append(src)
        for p in src.demux():
            if p.size:
                at = T0 + float(p.pts * p.time_base) - 0.42
                came.append((at + (rnd.choice([.01, .02, .03, .15, .25]) if shuffle else 0), len(came), path.stem, src.streams[0], p))
    for at, _, kind, stream, p in sorted(came, key=lambda x: x[:2]):
        if at >= T0 - 0.42 + skip and not drop(kind, at - T0):
            assert take.put(kind, stream, p, at)
    final = finish(take)
    for src in open_:
        src.close()
    return final


def frames(path):
    with av.open(str(path)) as c:
        return [(f.time, f.key_frame, f.to_image()) for f in c.decode(video=0)]


def reader(kind, *codecs, agent="Mozilla/5.0", **more):
    return {"format_name": kind, "user_agent": agent, "senders": [{"codec": {"codec_type": t, "codec_name": n}} for t, n in codecs], **more}


HEVC, OPUS = ("video", "hevc"), ("audio", "opus")


def test_who_is_watching():
    def codec(*consumers):
        return watched({"producers": [{"url": "ring:"}], "consumers": consumers}, {}, T0)
    assert codec() is None
    assert codec(reader("webrtc", HEVC, OPUS)) == "h265"
    assert codec(reader("rtsp", ("video", "h264"), agent="Lavf63")) == "h264"  # the TV's own copy
    assert codec(reader("rtsp", OPUS, agent="Lavf63")) is None  # only holds a session
    assert codec(reader("keyframe", ("video", "h264"))) is None  # a still for an alert
    assert codec(reader("rtsp", HEVC, OPUS, agent=views.OURS)) is None
    assert codec(reader("rtsp", HEVC, agent=views.OURS), reader("mp4", HEVC)) == "h265"


def test_a_viewer_who_left_before_the_connection_was_there():
    listed, here, gone = {}, reader("webrtc", HEVC, id=5, remote_addr="192.0.2.7:5000 host"), reader("webrtc", HEVC, id=4)
    assert [watched({"consumers": [gone]}, listed, T0 + s) for s in (0, 1, views.CONNECT_S + 1, 25)] == ["h265", "h265", None, None]
    assert watched({"consumers": [gone, here]}, listed, T0 + 25) == "h265"  # somebody else is there
    assert watched({"consumers": [dict(gone, remote_addr="192.0.2.7:5001")]}, listed, T0 + 26) == "h265"  # it only took long


def test_what_a_session_has_received():
    def track(kind, **n):
        return {"id": 3, "codec": {"codec_type": kind}, "childs": [5], **n}
    assert views.received({"producers": [{"url": "ring:"}]}) == {None: 0}
    assert views.received({"producers": [{"id": 1, "receivers": [track("video"), track("audio", packets=8)]}]}) == {1: 0}
    assert views.received({"producers": [{"id": 1, "receivers": [track("video", packets=5), track("audio", packets=8)]}]}) == {1: 5}


def test_go2rtc_is_asked_about_both_streams_of_a_camera(tmp_path, monkeypatch):
    monkeypatch.setattr(OWN, "info", lambda stream: json.loads((tmp_path / f"{stream}.json").read_text()), raising=False)
    r = Recorder(CAM, tmp_path, OWN)
    assert r.look("ring_garage", "camera.garage") == ("", None, None)  # no answer
    session = {"id": 7, "receivers": [{"codec": {"codec_type": "video"}, "packets": 9}]}
    (tmp_path / "ring_garage.json").write_text(json.dumps({"producers": [{"url": "ring:"}], "consumers": []}))
    (tmp_path / "camera.garage.json").write_text(json.dumps({"producers": [session], "consumers": [reader("mp4", ("video", "h264"))]}))
    assert r.look("ring_garage", "camera.garage") == ("camera.garage", "h264", {7: 9})


def test_a_live_view_becomes_a_dated_video(tmp_path):
    final = record(Take(tmp_path, CAM), picture(tmp_path, 12), sound(tmp_path, 12.4))
    assert final.name.startswith("garage_") and 0 <= began(final) < 0.1 and [*tmp_path.glob("*.part")] == [*tmp_path.glob("*.tmp")] == []
    shown = frames(final)
    assert len(shown) == 12 * FPS and shown[0][0] == 0 and 11.8 < shown[-1][0] < 12.0  # none lost, though many came out of order
    keys = [t for t, key, _ in shown if key]
    assert keys[0] == 0 and all(4.9 < b - a < 5.3 for a, b in zip(keys, keys[1:])) and len(keys) == 3
    for _, _, img in (shown[0], shown[-1]):  # the date at the top left, the name at the bottom right
        assert max(img.crop((6, 6, 90, 26)).convert("L").tobytes()) > 220 > max(img.crop((200, 100, 400, 200)).convert("L").tobytes())
        assert max(img.crop((570, 334, 634, 354)).convert("L").tobytes()) > 220
    with av.open(str(final)) as c:
        heard = c.streams.audio[0]
        assert heard.codec_context.name == "aac"
        assert abs(float((heard.start_time or 0) * heard.time_base)) < 0.05 and abs(float(heard.duration * heard.time_base) - 12) < 0.3


def test_lost_sound_does_not_make_the_rest_run_ahead(tmp_path):
    final = record(Take(tmp_path, CAM), picture(tmp_path, 8), sound(tmp_path, 8.4), drop=lambda kind, at: kind == "sound" and 2 < at < 5)
    with av.open(str(final)) as c:
        assert abs(float(c.streams.audio[0].duration * c.streams.audio[0].time_base) - 8) < 0.3  # 3 s of silence, not 3 s less


def test_sound_that_begins_late_is_on_it(tmp_path):
    final = record(Take(tmp_path, CAM), picture(tmp_path, 8), sound(tmp_path, 8.4), drop=lambda kind, at: kind == "sound" and at < 2)
    with av.open(str(final)) as c:
        assert abs(float(c.streams.audio[0].duration * c.streams.audio[0].time_base) - 8) < 0.3


def test_joined_in_the_middle_it_begins_with_the_next_whole_picture(tmp_path):
    final = record(Take(tmp_path, CAM), picture(tmp_path, 9), sound(tmp_path, 9.4), shuffle=False, skip=2.5)
    assert 3.9 < began(final) < 4.1 and len(frames(final)) == 5 * FPS  # from second 4 of 9


@pytest.mark.parametrize("then", [(120, 3600), (10, 9)])  # its clock says second 8, ours an hour later; or it began at 0 again, a second later
def test_a_camera_that_was_connected_again_begins_a_new_video(tmp_path, then):
    take = Take(tmp_path, CAM)
    with av.open(str(picture(tmp_path, 9))) as src:
        packets = [p for p in src.demux() if p.size]
        for p in packets[:120]:
            assert take.put("video", src.streams[0], p, T0 + float(p.pts * p.time_base))
        assert not take.put("video", src.streams[0], packets[then[0]], T0 + then[1])
        assert len(frames(finish(take))) == 120


def test_a_picture_that_changes_its_size_on_the_way(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    take = Take(tmp_path, CAM)
    with av.open(str(picture(tmp_path / "a", 4, size=(640, 360)))) as a, av.open(str(picture(tmp_path / "b", 8, size=(320, 180)))) as b:
        for src, part in ((a, slice(0, 60)), (b, slice(60, 120))):  # its first half, then the other one's second half
            for p in [p for p in src.demux() if p.size][part]:
                assert take.put("video", a.streams[0], p, T0 + float(p.pts * p.time_base))
        shown = frames(finish(take))
    assert len(shown) == 120 and {img.size for _, _, img in shown} == {(640, 360)}


@pytest.mark.parametrize("spoil", ["broken", "green"])
def test_it_begins_with_the_first_picture_that_came_whole(tmp_path, spoil, monkeypatch):
    """The doorbell's first picture is damaged in many a start; the sound goes on meanwhile."""
    path, take = picture(tmp_path, 7, gop=FPS * 2), Take(tmp_path, CAM)
    with av.open(str(path)) as src, av.open(str(sound(tmp_path, 7.4))) as heard:
        came = [("video", src.streams[0], p) for p in src.demux() if p.size] + [("sound", heard.streams[0], p) for p in heard.demux() if p.size]
        if spoil == "green":
            real, seen = views.damaged, []
            monkeypatch.setattr(views, "damaged", lambda f: seen.append(real(f)) or len(seen) < 31)
        for n, (kind, stream, p) in enumerate(sorted(came, key=lambda x: float(x[2].pts * x[2].time_base))):
            t = T0 + float(p.pts * p.time_base) - 0.42
            if spoil == "broken" and kind == "video" and t < T0 + 1.9:
                q = av.Packet(b"\0\0\0\1\x65" + b"\xff" * 60)
                q.pts, q.dts, q.time_base, q.is_keyframe = p.pts, p.dts, p.time_base, p.is_keyframe
                p = q
            assert take.put(kind, stream, p, t)
        final = finish(take)
    assert 1.9 < began(final) < 2.1 and len(frames(final)) == 5 * FPS  # from second 2 of 7
    with av.open(str(final)) as c:
        assert abs(float(c.streams.audio[0].duration * c.streams.audio[0].time_base) - 5) < 0.3


@pytest.mark.parametrize("size", [(640, 360), (960, 540), (1440, 1440)])  # the decoder pads the lines of the last two, with zeros
def test_green_is_what_never_came(tmp_path, size):
    with av.open(str(picture(tmp_path, 0.2, size=size))) as c:
        f = next(c.decode(video=0))
    assert not views.damaged(f)
    for plane, bad in ((f.planes[1], False), (f.planes[2], True)):  # its last tenth; with one colour alone it could be a strong yellow
        plane.update(bytes(plane)[: plane.buffer_size * 9 // 10] + bytes(plane.buffer_size - plane.buffer_size * 9 // 10))
        assert views.damaged(f) == bad
    assert not views.damaged(av.VideoFrame.from_image(Image.new("RGB", size, (0, 255, 0))).reformat(format="yuv420p"))  # a green light


def test_the_first_picture_after_a_pause_is_not_lost(tmp_path):
    """The reader's time limit makes its parser begin anew, and the next picture comes without a time."""
    take = Take(tmp_path, CAM)
    with av.open(str(picture(tmp_path, 6, gop=1000))) as src:
        for n, p in enumerate(p for p in src.demux() if p.size):
            at = T0 + float(p.pts * p.time_base)
            if n == 40:
                p.pts = p.dts = None
            assert take.put("video", src.streams[0], p, at + (1.2 if n >= 40 else 0))
        assert len(frames(finish(take))) == 6 * FPS


def test_next_to_nothing_is_not_kept(tmp_path):
    take = Take(tmp_path, CAM)
    assert record(take, picture(tmp_path, 1.6), sound(tmp_path, 2)) is None and take.film
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("garage_")]


def test_a_session_is_recorded_to_its_end(tmp_path, monkeypatch):
    picture(tmp_path, 6).rename(tmp_path / "ring_garage video=h264.ts")
    sound(tmp_path, 6.4).rename(tmp_path / "ring_garage audio.ts")
    monkeypatch.setattr(OWN, "rtsp", lambda stream, what: str(tmp_path / f"{stream} {what}.ts"), raising=False)
    readers, lengths, keep = [], [], views.keep

    def start(self):  # all the sound first: files are read at once, not as they come over the air
        readers.append(self)
        if self.kind == "sound":
            threading.Thread.start(self)
            while self.inbox.qsize() < 6.4 * 50:
                time.sleep(0.01)
            threading.Thread.start(readers[0])

    def last(part):
        for r in readers:
            r.join(5)
        assert not any(r.is_alive() for r in readers)  # the camera may sleep before the file is finished
        return keep(part)
    monkeypatch.setattr(views.Reader, "start", start)
    monkeypatch.setattr(views, "keep", last)
    r = Recorder(CAM, tmp_path / "live", OWN, lambda *a: lengths.append(a))
    r._opened = time.time()
    monkeypatch.setattr(r, "look", lambda *s: (s[0], "h264", {}))
    r.record("ring_garage", "h264")
    saved = next((tmp_path / "live").glob("garage_*.mp4"))
    assert len(frames(saved)) == 6 * FPS and r.saved == 1 and lengths == [(CAM, saved, pytest.approx(int(saved.stem[7:]) / 1000, abs=0.001), pytest.approx(6, abs=0.1))]
    with av.open(str(saved)) as c:
        assert len(c.streams.audio) == 1


def test_it_leaves_when_nobody_watches_any_more(tmp_path, monkeypatch):
    monkeypatch.setattr(views, "WATCHED_S", 0.02)
    monkeypatch.setattr(views, "GONE_S", 0)
    r, inbox, asked = Recorder(CAM, tmp_path, OWN), SimpleQueue(), []
    r._opened = time.time()
    monkeypatch.setattr(r, "look", lambda *s: asked.append(s) or (s[0], "h264" if len(asked) < 3 else None, {}))
    seen = []
    inbox.put(("video", "s", 0, time.time()))
    for _, _, n, _ in r.arriving(inbox, "ring_garage"):
        seen.append(n)
        time.sleep(0.01)
        inbox.put(("video", "s", n + 1, time.time()))
    assert asked == [("ring_garage",)] * 3 and 3 < len(seen) < 60  # only about the stream it records


def test_a_page_that_starts_its_stream_anew_stays_on_the_same_recording(tmp_path, monkeypatch):
    for name, s in (("WATCHED_S", 0.01), ("GONE_S", 0.2)):
        monkeypatch.setattr(views, name, s)
    r, asked = Recorder(CAM, tmp_path, OWN), []
    r._opened = r._seen = began = time.time()

    def look(stream):
        asked.append(time.time() - began)
        here = asked[-1] < 0.1 or 0.2 < asked[-1] < 0.4  # away for a tenth of a second, then for good
        return stream, *(("h264", {5: len(asked)}) if here else (None, None))
    monkeypatch.setattr(r, "look", look)
    assert list(r.arriving(SimpleQueue(), "ring_garage")) == [] and 0.55 < asked[-1] < 0.8


def test_a_busy_box_records_to_the_end_too(tmp_path, monkeypatch):
    r, inbox = Recorder(CAM, tmp_path, OWN), SimpleQueue()
    r._opened = time.time()
    monkeypatch.setattr(r, "look", lambda *s: ("", None, None))  # the viewer has left, with 20 s not worked on yet
    for n in range(40):
        inbox.put(("video", "s", n, r._opened + n / 2))
    assert [n for _, _, n, _ in r.arriving(inbox, "ring_garage")] == list(range(40))


def test_a_stream_that_cannot_be_read_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(OWN, "rtsp", lambda stream, what: str(tmp_path / f"{stream} {what}.ts"), raising=False)
    r = Recorder(CAM, tmp_path, OWN)
    monkeypatch.setattr(r, "look", lambda *s: (s[0], "h264", {}))
    with pytest.raises(OSError):
        r.record("ring_garage", "h264")


@pytest.mark.parametrize("packets, leaves", [(5, True), (0, False)])  # nothing more came; nothing at all yet: the camera is waking up
def test_the_recorder_leaves_a_session_without_pictures(tmp_path, monkeypatch, packets, leaves):
    monkeypatch.setattr(views, "STALL_S", 0.2)
    monkeypatch.setattr(views, "WATCHED_S", 0.02)
    r, inbox = Recorder(CAM, tmp_path, OWN), SimpleQueue()
    r._opened = began = time.time()
    monkeypatch.setattr(r, "look", lambda *s: (s[0], "h264" if time.time() - began < 0.8 else None, {1: packets}))
    inbox.put(("video", "s", "p", began))
    assert [x[0] for x in r.arriving(inbox, "ring_garage")] == ["video"]
    assert (0.15 < time.time() - began < 0.7) == leaves


def test_a_dead_session_is_left_to_the_page(tmp_path, monkeypatch):
    """The page begins a new one after a while. It would get the dead one back if the recorder still held it."""
    r, joined, came = Recorder(CAM, tmp_path, OWN), [], [{}]
    for name, s in (("ASK_S", 0.001), ("ASK_AWAKE_S", 0.001), ("WATCHED_S", 0.005), ("STALL_S", 0.05)):
        monkeypatch.setattr(views, name, s)
    monkeypatch.setattr(r, "look", lambda *s: ("ring_garage", "h265", dict(came[0])))
    monkeypatch.setattr(r, "record", lambda stream, _: joined.append(came[0]) or list(r.arriving(SimpleQueue(), stream)))
    for came[0] in ({7: 40}, {9: 0}, {9: 3}, {9: 4}):  # silent; the page's new session; it begins, and stops; it goes on after a pause
        if not joined:
            r.start()
        time.sleep(0.25)
    r.stop_event.set()
    r.join(2)
    assert joined == [{7: 40}, {9: 0}, {9: 4}]


def test_a_camera_that_is_called_again_gets_new_readers(tmp_path, monkeypatch):
    """The new session's packets have numbers of their own: the readers would take them for old ones and drop them, for minutes."""
    monkeypatch.setattr(views, "WATCHED_S", 0.005)
    monkeypatch.setattr(views, "ASK_AWAKE_S", 0.005)
    r, joined, answers = Recorder(CAM, tmp_path, OWN), [], [{None: 0}, {None: 0}, {7: 40}, {7: 55}, {8: 0}, {8: 0}, {8: 0}, {8: 2}]
    r._opened = r._seen = time.time()
    monkeypatch.setattr(r, "look", lambda *s: ("ring_garage", "h265", answers.pop(0)) if answers else ("", None, None))
    monkeypatch.setattr(r, "record", lambda stream, _: joined.append(len(answers)) or list(r.arriving(SimpleQueue(), stream)))
    r.start()
    time.sleep(0.4)
    r.stop_event.set()
    r.join(2)
    assert joined == [7, 0]  # at the first answer (go2rtc is calling the camera), and at the last: once something came in the new session


def test_a_view_that_was_forgotten_is_not_recorded_for_ever(tmp_path, monkeypatch):
    r, taken = Recorder(CAM, tmp_path, OWN), []
    monkeypatch.setattr(views, "ASK_S", 0.001)
    monkeypatch.setattr(views, "ASK_AWAKE_S", 0.001)
    monkeypatch.setattr(views, "LONGEST_S", 0.2)
    monkeypatch.setattr(r, "look", lambda *s: ("ring_garage", "h265", {1: time.time()}))
    monkeypatch.setattr(r, "record", lambda *a: taken.append(time.time()))
    r.start()
    time.sleep(0.6)
    r.stop_event.set()
    r.join(2)
    assert taken and taken[-1] - taken[0] < 0.25


def test_what_a_restart_cut_off_is_saved(tmp_path, monkeypatch):
    folder, done = tmp_path / "live", []
    folder.mkdir()
    take = Take(folder, CAM)
    end, data = take.end, []
    take.end = lambda: data.append(take.film.part.read_bytes()) or end()  # as it is on the disk just before the end
    record(take, picture(tmp_path, 12), sound(tmp_path, 12.4)).unlink()
    with monkeypatch.context() as full:
        full.setattr(views, "keep", lambda part: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        (folder / "garage_1000.part").write_bytes(data[0])
        Recorder(CAM, folder, OWN).rescue()
        (folder / "garage_1000.part").unlink()  # it is still there, for the next start
    (folder / "garage_4000.part").write_bytes(data[0][:-3000])
    (folder / "garage_3000.part").write_bytes(b"\0" * 40)
    (folder / "garage_3000.tmp").touch()
    (folder / "garage_door_5000.part").write_bytes(data[0])  # another camera's
    Recorder(CAM, folder, OWN, lambda *a: done.append(a)).rescue()
    assert sorted(p.name for p in folder.iterdir()) == ["garage_4000.mp4", "garage_door_5000.part"]
    assert len(frames(folder / "garage_4000.mp4")) >= 5 * FPS and done == [(CAM, folder / "garage_4000.mp4", 4.0, pytest.approx(6, abs=1.5))]


def test_a_full_disk_leaves_only_the_part(tmp_path, monkeypatch):
    take = Take(tmp_path, CAM)
    end, parts = take.end, []
    take.end = lambda: parts.append(end())  # -> None: not kept yet
    assert record(take, picture(tmp_path, 4), sound(tmp_path, 4.4)) is None

    def half(packets):
        yield next(packets)
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(views, "_until_it_breaks", half)
    with pytest.raises(OSError):
        views.keep(parts[0])
    assert [p for p in tmp_path.iterdir() if p.name.startswith("garage_")] == [parts[0]]


def test_without_the_date_or_the_sound_it_is_recorded_all_the_same(tmp_path, monkeypatch):
    monkeypatch.setattr(views, "FONT", str(tmp_path / "gone.ttf"))
    assert len(frames(record(Take(tmp_path, CAM), picture(tmp_path, 4)))) == 4 * FPS
