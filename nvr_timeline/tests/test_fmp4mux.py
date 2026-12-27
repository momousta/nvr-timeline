"""Tests for the CMAF muxer (parameter sets as cameras send them; synthetic slices)."""

from __future__ import annotations

import os
import struct
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import fake_baichuan as fb  # noqa: E402
import fmp4mux as fm  # noqa: E402
import mp4  # noqa: E402
from rig import read_mp4  # noqa: E402

VPS = bytes.fromhex("40010c01ffff01600000030000030000030000030096ac09")
SPS265 = bytes.fromhex("42010101600000030000030000030000030096a0008d08009d1fe2ab4ee892ec80")
PPS265 = bytes.fromhex("4401c072f08b0f1c3871b240")
AAC = fm.adts_config(fb.ADTS)


def _children(buf: bytes, start: int, end: int):
    return list(mp4.iter_boxes(buf, start, end))


def _samples(seg: bytes):
    """(track_id, tfhd flags, tfdt, [(sample bytes, duration, sample flags)]) per traf."""
    out = []
    (t, i, size, hdr) = _children(seg, 0, len(seg))[0]
    assert t == "moof"
    for t2, i2, s2, h2 in _children(seg, i + hdr, i + size):
        if t2 != "traf":
            continue
        tid = flags = tfdt = None
        samples = []
        for t3, i3, _s3, h3 in _children(seg, i2 + h2, i2 + s2):
            p = i3 + h3
            if t3 == "tfhd":
                flags = int.from_bytes(seg[p + 1 : p + 4], "big")
                tid = struct.unpack_from(">I", seg, p + 4)[0]
            elif t3 == "tfdt":
                tfdt = struct.unpack_from(">Q", seg, p + 4)[0]
            elif t3 == "trun":
                tf = int.from_bytes(seg[p + 1 : p + 4], "big")
                count, doff = struct.unpack_from(">Ii", seg, p + 4)
                q = p + 12 + (4 if tf & mp4.TRUN_FIRST_SAMPLE_FLAGS else 0)
                pos = i + doff
                for _ in range(count):
                    dur = sflags = None
                    if tf & mp4.TRUN_DURATION:
                        dur = struct.unpack_from(">I", seg, q)[0]
                        q += 4
                    n = struct.unpack_from(">I", seg, q)[0]
                    q += 4
                    if tf & 0x400:
                        sflags = struct.unpack_from(">I", seg, q)[0]
                        q += 4
                    if tf & 0x800:
                        q += 4
                    samples.append((seg[pos : pos + n], dur, sflags))
                    pos += n
        out.append((tid, flags, tfdt, samples))
    return out


def test_parameter_sets():
    assert fm.h264_size(fb.SPS) == (896, 512)
    info = fm.h265_sps(SPS265)
    assert (info.width, info.height, info.chroma, info.depth_luma, info.depth_chroma) == (4512, 2512, 1, 0, 0)
    assert info.ptl[0] == 0x01 and info.ptl[-1] == 150  # Main profile, level 5.0


def test_codecs_and_init_segment():
    m = fm.Muxer("H264", {7: fb.SPS, 8: fb.PPS}, AAC)
    assert m.codecs == "avc1.640033,mp4a.40.2"
    idx = mp4.Indexer()
    idx.feed(m.init_segment())
    assert idx.codecs == "avc1.640033,mp4a.40.2"
    assert {t.track_id: (t.handler, t.timescale, t.width, t.height) for t in idx.tracks.values()} == {
        1: ("vide", 90_000, 896, 512),
        2: ("soun", 16_000, 0, 0),
    }
    h = fm.Muxer("H265", {32: VPS, 33: SPS265, 34: PPS265}, None)
    assert h.codecs == "hvc1.1.6.L150" and (h.width, h.height) == (4512, 2512)
    idx = mp4.Indexer()
    idx.feed(h.init_segment())
    assert idx.codecs == "hvc1.1.6.L150" and len(idx.tracks) == 1
    with pytest.raises(fm.MuxError):
        fm.Muxer("H264", {7: fb.SPS}, None)
    with pytest.raises(fm.MuxError):
        fm.Muxer("VP9", {}, None)


def test_fragment_points_at_its_samples():
    m = fm.Muxer("H264", {7: fb.SPS, 8: fb.PPS}, AAC)
    video = [fm.VideoSample(900_000 + i * 9000, 9000, i == 0, struct.pack(">I", 3) + bytes([0x65 if i == 0 else 0x41, i, i])) for i in range(3)]
    audio = [fm.AudioSample(160_000 + i * 1024, bytes([7, i]) * 5) for i in range(2)]
    seg = m.fragment(5, video, audio)
    (vtid, vflags, vtfdt, vsamples), (atid, aflags, atfdt, asamples) = _samples(seg)
    assert (vtid, vtfdt, atid, atfdt) == (1, 900_000, 2, 160_000)
    assert vflags & mp4.TFHD_DEFAULT_BASE_IS_MOOF and aflags & mp4.TFHD_DEFAULT_BASE_IS_MOOF
    assert [d for d, _, _ in vsamples] == [s.data for s in video] and [d for d, _, _ in asamples] == [s.data for s in audio]
    assert [dur for _, dur, _ in vsamples] == [9000] * 3 and [dur for _, dur, _ in asamples] == [1024] * 2
    assert [fl == fm.FLAGS_SYNC for _, _, fl in vsamples] == [True, False, False]
    again = mp4.Indexer()
    again.feed(m.init_segment() + seg)
    assert again.fragments[0].t0 == 900_000 and again.fragments[0].dt == 27_000
    with pytest.raises(fm.MuxError):
        m.fragment(1, [], audio)


def test_nal_helpers():
    data = b"\x00\x00\x00\x01" + fb.SPS + b"\x00\x00\x01" + fb.PPS + b"\x00\x00\x00\x01\x09\xf0\x00\x00\x00\x01\x65\x01\x02\x00"
    assert fm.split_annexb(data) == [fb.SPS, fb.PPS, b"\x09\xf0", b"\x65\x01\x02"]
    assert fm.unescape(b"\x01\x00\x00\x03\x01\x00\x00\x03") == b"\x01\x00\x00\x01\x00\x00"
    sample, params = fm.sample_data("H264", data)
    assert params == {7: fb.SPS, 8: fb.PPS}
    assert sample == struct.pack(">I", 3) + b"\x65\x01\x02"  # parameter sets and the AUD left out
    _, p265 = fm.sample_data("H265", b"\x00\x00\x00\x01" + VPS + b"\x00\x00\x00\x01" + SPS265 + b"\x00\x00\x00\x01" + PPS265 + b"\x00\x00\x00\x01\x26\x01\xaa")
    assert sorted(p265) == [32, 33, 34]


def test_adts():
    assert (AAC.object_type, AAC.rate, AAC.channels, AAC.codec) == (2, 16_000, 1, "mp4a.40.2")
    assert AAC.asc == bytes([0x14, 0x08])
    assert fm.adts_payload(fb.ADTS + b"xyz") == b"xyz"
    with pytest.raises(fm.MuxError):
        fm.adts_config(b"\x00" * 7)


# ── a whole file ──
AAC = fm.adts_config(fb.ADTS)


def _video(n_gops: int, start: int = 0, per_gop: int = 10, step: int = 9000) -> list[fm.VideoSample]:
    out = []
    for g in range(n_gops):
        for f in range(per_gop):
            i = g * per_gop + f
            out.append(fm.VideoSample(start + i * step, step, f == 0, struct.pack(">I", 5) + bytes([0x65 if f == 0 else 0x41]) + bytes([i % 251]) * 4))
    return out


# ── the MP4 file ──
def _file(mux: fm.Muxer, video: list, audio: list, gops: list[int], sounds: list[int], **kw) -> bytes:
    """As cut.Mp4Writer lays it out: the index, then each GOP's pictures and its sound."""
    data, v, a = [], 0, 0
    for n, m in zip(gops, sounds, strict=True):
        data += [s.data for s in video[v : v + n]] + [s.data for s in audio[a : a + m]]
        v, a = v + n, a + m
    return mux.mp4_head(video, audio, list(zip(gops, sounds)), **kw) + fm.mdat_header(sum(map(len, data))) + b"".join(data)


def test_an_mp4_has_its_index_first_and_every_sample_in_place():
    mux = fm.Muxer("H264", {7: fb.SPS, 8: fb.PPS}, AAC)
    video = _video(3)  # 3 s at 10 fps
    audio = [fm.AudioSample(k * 1024, bytes([k % 251]) * (20 + k % 7)) for k in range(46)]  # ~2.9 s at 16 kHz
    mp4 = read_mp4(_file(mux, video, audio, [10, 10, 10], [16, 16, 14], created_s=1_792_436_400))
    assert mp4["tops"] == ["ftyp", "moov", "mdat"]
    assert mp4["created"] == 1_792_436_400 + 2_082_844_800 and mp4["scale"] == 1000 and mp4["duration"] == 3000
    v, a = mp4["tracks"]["vide"], mp4["tracks"]["soun"]
    assert v["timescale"] == 90_000 and v["duration"] == 270_000 and v["durations"] == [9000] * 30
    assert v["samples"] == [s.data for s in video] and v["sync"] == [1, 11, 21]
    assert b"avc1" in v["entry"] and b"avcC" in v["entry"]
    assert a["timescale"] == 16_000 and a["durations"] == [1024] * 46
    assert a["samples"] == [s.data for s in audio] and a["sync"] is None


def test_a_camera_on_its_side_is_turned_in_the_file():
    mux = fm.Muxer("H264", {7: fb.SPS, 8: fb.PPS}, AAC)
    assert read_mp4(_file(mux, _video(1), [], [10], [0]))["tracks"]["vide"]["matrix"] == fm.IDENTITY
    for deg in (90, 180, 270):
        assert read_mp4(_file(mux, _video(1), [], [10], [0], rotation=deg))["tracks"]["vide"]["matrix"] == fm.TURNS[deg]
    m = fm.TURNS[90]  # (a, b, c, d) = (0, 1, -1, 0): x' = -y, y' = x, a quarter turn clockwise on screen
    assert (m[0], m[1], m[3], m[4]) == (0, 0x00010000, 0xFFFF0000, 0)


def test_hevc_without_sound():
    vps = bytes.fromhex("40010c01ffff01600000030000030000030000030096ac09")
    sps = bytes.fromhex("42010101600000030000030000030000030096a0008d08009d1fe2ab4ee892ec80")
    pps = bytes.fromhex("4401c072f08b0f1c3871b240")
    mux = fm.Muxer("H265", {32: vps, 33: sps, 34: pps}, None)
    mp4 = read_mp4(_file(mux, _video(2), [], [10, 10], [0, 0]))
    assert set(mp4["tracks"]) == {"vide"} and b"hvc1" in mp4["tracks"]["vide"]["entry"] and mp4["created"] == 0
