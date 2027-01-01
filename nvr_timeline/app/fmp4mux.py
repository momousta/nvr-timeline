"""Fragmented MP4 (CMAF) from raw camera frames, for HLS: an init segment and media fragments.

Video is H.264 or H.265 in Annex B (from BcMedia), audio is AAC in ADTS. The parameter sets go into the sample
entry (avcC / hvcC), and the samples are length-prefixed. Nothing is re-encoded.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

VIDEO_TIMESCALE = 90_000
FLAGS_SYNC = 0x02000000  # sample_depends_on = 2 (an I-frame)
FLAGS_NON_SYNC = 0x01010000  # depends on others, not a sync sample
AAC_FRAME = 1024
ADTS_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)
IDENTITY = (0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
# Display matrices that turn the picture clockwise (as Android's MediaMuxer writes them; players honour them).
TURNS = {
    90: (0, 0x00010000, 0, 0xFFFF0000, 0, 0, 0, 0, 0x40000000),
    180: (0xFFFF0000, 0, 0, 0, 0xFFFF0000, 0, 0, 0, 0x40000000),
    270: (0, 0xFFFF0000, 0, 0x00010000, 0, 0, 0, 0, 0x40000000),
}


class MuxError(ValueError):
    """The frames can't be packaged (missing parameter sets, bad data)."""


# ── codec names (RFC 6381) ──
def avc_codec(fmt: str, avcc: bytes) -> str:
    if len(avcc) < 4:
        return fmt
    return f"{fmt}.{avcc[1]:02x}{avcc[2]:02x}{avcc[3]:02x}"


def hevc_codec(fmt: str, hvcc: bytes) -> str:
    if len(hvcc) < 13:
        return fmt
    b1 = hvcc[1]
    space = ["", "A", "B", "C"][b1 >> 6]
    tier = "H" if (b1 >> 5) & 1 else "L"
    profile = b1 & 0x1F
    compat = struct.unpack_from(">I", hvcc, 2)[0]
    rev = int(f"{compat:032b}"[::-1], 2)
    constraints = list(hvcc[6:12])
    while constraints and constraints[-1] == 0:
        constraints.pop()
    out = f"{fmt}.{space}{profile}.{rev:X}.{tier}{hvcc[12]}"
    if constraints:
        out += "." + ".".join(f"{c:X}" for c in constraints)
    return out


# ── boxes ──
def box(typ: bytes, *parts: bytes) -> bytes:
    payload = b"".join(parts)
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def full_box(typ: bytes, version: int, flags: int, *parts: bytes) -> bytes:
    return box(typ, struct.pack(">I", (version << 24) | flags), *parts)


# ── NAL units ──
def split_annexb(data: bytes) -> list[bytes]:
    """NAL units of an Annex B buffer (start codes and trailing zero bytes removed; a NAL unit never ends in 00)."""
    out = []
    n = len(data)
    i = data.find(b"\x00\x00\x01")
    while i >= 0:
        start = i + 3
        j = data.find(b"\x00\x00\x01", start)
        nal = data[start : n if j < 0 else j].rstrip(b"\x00")
        if nal:
            out.append(nal)
        i = j
    return out


def unescape(nal: bytes) -> bytes:
    """RBSP: emulation-prevention bytes (00 00 03) removed."""
    out = bytearray()
    zeros = 0
    for b in nal:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


class Bits:
    def __init__(self, data: bytes) -> None:
        self.d = data
        self.p = 0

    def u(self, n: int) -> int:
        v = 0
        for _ in range(n):
            if self.p >> 3 >= len(self.d):
                raise MuxError("parameter set too short")
            v = (v << 1) | ((self.d[self.p >> 3] >> (7 - (self.p & 7))) & 1)
            self.p += 1
        return v

    def ue(self) -> int:
        zeros = 0
        while self.u(1) == 0:
            zeros += 1
            if zeros > 31:
                raise MuxError("bad exp-Golomb code")
        return (1 << zeros) - 1 + (self.u(zeros) if zeros else 0)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k % 2 else -(k // 2)

    def skip(self, n: int) -> None:
        self.p += n


def h264_nal_type(nal: bytes) -> int:
    return nal[0] & 0x1F


def h265_nal_type(nal: bytes) -> int:
    return (nal[0] >> 1) & 0x3F


def h264_size(sps: bytes) -> tuple[int, int]:
    b = Bits(unescape(sps[1:]))
    profile = b.u(8)
    b.skip(16)
    b.ue()
    chroma = 1
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma = b.ue()
        if chroma == 3:
            b.skip(1)
        b.ue()
        b.ue()
        b.skip(1)
        if b.u(1):
            for i in range(8 if chroma != 3 else 12):
                if b.u(1):
                    last, nxt = 8, 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + b.se() + 256) % 256
                        last = nxt or last
    b.ue()
    poc_type = b.ue()
    if poc_type == 0:
        b.ue()
    elif poc_type == 1:
        b.skip(1)
        b.se()
        b.se()
        for _ in range(b.ue()):
            b.se()
    b.ue()
    b.skip(1)
    w_mbs = b.ue() + 1
    h_units = b.ue() + 1
    frame_mbs_only = b.u(1)
    if not frame_mbs_only:
        b.skip(1)
    b.skip(1)
    width = w_mbs * 16
    height = (2 - frame_mbs_only) * h_units * 16
    if b.u(1):
        left, right, top, bottom = b.ue(), b.ue(), b.ue(), b.ue()
        cx = 1 if chroma == 0 else 2 if chroma in (1, 2) else 1
        cy = (1 if chroma in (0, 3) else 2 if chroma == 1 else 1) * (2 - frame_mbs_only)
        width -= cx * (left + right)
        height -= cy * (top + bottom)
    return width, height


@dataclass
class HevcSps:
    width: int
    height: int
    chroma: int
    depth_luma: int
    depth_chroma: int
    sub_layers: int
    nesting: int
    ptl: bytes


def h265_sps(sps: bytes) -> HevcSps:
    rbsp = unescape(sps[2:])
    b = Bits(rbsp)
    b.skip(4)
    msl = b.u(3)
    nesting = b.u(1)
    ptl = rbsp[1:13]
    if len(ptl) < 12:
        raise MuxError("H.265 SPS too short")
    b.skip(96)
    present = [(b.u(1), b.u(1)) for _ in range(msl)]
    if msl > 0:
        b.skip(2 * (8 - msl))
    for prof, lvl in present:
        if prof:
            b.skip(88)
        if lvl:
            b.skip(8)
    b.ue()
    chroma = b.ue()
    if chroma == 3:
        b.skip(1)
    width, height = b.ue(), b.ue()
    if b.u(1):
        left, right, top, bottom = b.ue(), b.ue(), b.ue(), b.ue()
        sw = 2 if chroma in (1, 2) else 1
        sh = 2 if chroma == 1 else 1
        width -= sw * (left + right)
        height -= sh * (top + bottom)
    return HevcSps(width, height, chroma, b.ue(), b.ue(), msl, nesting, ptl)


def avcc(sps: bytes, pps: bytes) -> bytes:
    return (
        bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1])
        + struct.pack(">H", len(sps))
        + sps
        + b"\x01"
        + struct.pack(">H", len(pps))
        + pps
    )


def hvcc(vps: bytes, sps: bytes, pps: bytes, info: HevcSps) -> bytes:
    out = bytearray([1]) + info.ptl
    out += bytes([0xF0, 0x00, 0xFC, 0xFC | (info.chroma & 3), 0xF8 | (info.depth_luma & 7), 0xF8 | (info.depth_chroma & 7)])
    out += struct.pack(">H", 0)
    out += bytes([((info.sub_layers + 1) << 3) | (info.nesting << 2) | 3, 3])
    for nal_type, nal in ((32, vps), (33, sps), (34, pps)):
        out += bytes([0x80 | nal_type]) + struct.pack(">HH", 1, len(nal)) + nal
    return bytes(out)


# ── AAC ──
@dataclass
class AdtsConfig:
    object_type: int
    rate_index: int
    channels: int

    @property
    def rate(self) -> int:
        return ADTS_RATES[self.rate_index] if self.rate_index < len(ADTS_RATES) else 16000

    @property
    def asc(self) -> bytes:
        return struct.pack(">H", (self.object_type << 11) | (self.rate_index << 7) | (self.channels << 3))

    @property
    def codec(self) -> str:
        return f"mp4a.40.{self.object_type}"


def adts_config(frame: bytes) -> AdtsConfig:
    if len(frame) < 7 or frame[0] != 0xFF or frame[1] & 0xF0 != 0xF0:
        raise MuxError("not an ADTS frame")
    return AdtsConfig(((frame[2] >> 6) & 3) + 1, (frame[2] >> 2) & 0xF, ((frame[2] & 1) << 2) | (frame[3] >> 6))


def asc_config(asc: bytes) -> AdtsConfig | None:
    """From a stream's description (the same two bytes as AdtsConfig.asc), or None: not a kind that every phone plays."""
    bits = int.from_bytes(asc[:2], "big") if len(asc) >= 2 else 0
    found = AdtsConfig(bits >> 11, bits >> 7 & 15, bits >> 3 & 15)
    return found if 1 <= found.object_type <= 4 and found.rate_index < len(ADTS_RATES) else None


def adts_payload(frame: bytes) -> bytes:
    if len(frame) < 7 or frame[0] != 0xFF:
        return b""
    header = 7 if frame[1] & 1 else 9
    return frame[header:]


def _descriptor(tag: int, payload: bytes) -> bytes:
    n = len(payload)
    return bytes([tag, 0x80 | ((n >> 21) & 0x7F), 0x80 | ((n >> 14) & 0x7F), 0x80 | ((n >> 7) & 0x7F), n & 0x7F]) + payload


def esds(cfg: AdtsConfig) -> bytes:
    dsi = _descriptor(0x05, cfg.asc)
    dcd = _descriptor(0x04, bytes([0x40, 0x15]) + b"\x00\x00\x00" + struct.pack(">II", 128_000, 64_000) + dsi)
    es = _descriptor(0x03, struct.pack(">H", 1) + b"\x00" + dcd + _descriptor(0x06, b"\x02"))
    return full_box(b"esds", 0, 0, es)


# ── the muxer ──
@dataclass
class VideoSample:
    dts: int  # VIDEO_TIMESCALE units
    duration: int
    key: bool
    data: bytes  # length-prefixed NAL units

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass
class AudioSample:
    t: int  # in samples (the audio rate)
    data: bytes  # raw AAC (no ADTS header)

    @property
    def size(self) -> int:
        return len(self.data)


def mdat_header(nbytes: int) -> bytes:
    return struct.pack(">I4s", nbytes + 8, b"mdat")


class Muxer:
    """Init segment and fragments for one video codec configuration (+ AAC when the stream has it)."""

    def __init__(self, codec: str, params: dict[int, bytes], audio: AdtsConfig | None) -> None:
        self.codec_name = codec
        self.params = params
        self.audio = audio
        if codec == "H264":
            sps, pps = params.get(7), params.get(8)
            if not sps or not pps:
                raise MuxError("no H.264 SPS/PPS before the first keyframe")
            self.width, self.height = h264_size(sps)
            config = box(b"avcC", avcc(sps, pps))
            entry_type = b"avc1"
            self.video_codec = avc_codec("avc1", avcc(sps, pps))
        elif codec == "H265":
            vps, sps, pps = params.get(32), params.get(33), params.get(34)
            if not vps or not sps or not pps:
                raise MuxError("no H.265 VPS/SPS/PPS before the first keyframe")
            info = h265_sps(sps)
            self.width, self.height = info.width, info.height
            payload = hvcc(vps, sps, pps, info)
            config = box(b"hvcC", payload)
            entry_type = b"hvc1"
            self.video_codec = hevc_codec("hvc1", payload)
        else:
            raise MuxError(f"unsupported codec {codec}")
        self._entry = box(
            entry_type,
            bytes(6),
            struct.pack(">H", 1),
            bytes(16),
            struct.pack(">HH", self.width, self.height),
            struct.pack(">II", 0x00480000, 0x00480000),
            bytes(4),
            struct.pack(">H", 1),
            bytes(32),
            struct.pack(">Hh", 0x18, -1),
            config,
        )

    @property
    def codecs(self) -> str:
        return self.video_codec + (f",{self.audio.codec}" if self.audio else "")

    def init_segment(self) -> bytes:
        ftyp = box(b"ftyp", b"iso6", struct.pack(">I", 0), b"iso6", b"isom", b"mp41", b"cmfc")
        mvhd = full_box(
            b"mvhd", 0, 0,
            struct.pack(">IIII", 0, 0, 1000, 0), struct.pack(">IH", 0x00010000, 0x0100), bytes(10),
            struct.pack(">9I", *IDENTITY), bytes(24), struct.pack(">I", 3 if self.audio else 2),
        )  # fmt: skip
        traks = [self._trak(1, b"vide", VIDEO_TIMESCALE, self._entry, self.width, self.height)]
        trexs = [self._trex(1)]
        if self.audio:
            a = self.audio
            entry = box(
                b"mp4a", bytes(6), struct.pack(">H", 1), bytes(8), struct.pack(">HHHH", a.channels or 1, 16, 0, 0),
                struct.pack(">I", a.rate << 16), esds(a),
            )  # fmt: skip
            traks.append(self._trak(2, b"soun", a.rate, entry, 0, 0))
            trexs.append(self._trex(2))
        return ftyp + box(b"moov", mvhd, *traks, box(b"mvex", *trexs))

    @staticmethod
    def _trex(track: int) -> bytes:
        return full_box(b"trex", 0, 0, struct.pack(">IIIII", track, 1, 0, 0, 0))

    @staticmethod
    def _trak(track: int, handler: bytes, timescale: int, entry: bytes, width: int, height: int) -> bytes:
        video = handler == b"vide"
        tkhd = full_box(
            b"tkhd", 0, 3,
            struct.pack(">IIIII", 0, 0, track, 0, 0), bytes(8), struct.pack(">hhhH", 0, 0, 0 if video else 0x0100, 0),
            struct.pack(">9I", *IDENTITY), struct.pack(">II", width << 16, height << 16),
        )  # fmt: skip
        mdhd = full_box(b"mdhd", 0, 0, struct.pack(">IIII", 0, 0, timescale, 0), struct.pack(">HH", 0x55C4, 0))
        hdlr = full_box(b"hdlr", 0, 0, bytes(4), handler, bytes(12), b"VideoHandler\x00" if video else b"SoundHandler\x00")
        media_header = full_box(b"vmhd", 0, 1, bytes(8)) if video else full_box(b"smhd", 0, 0, bytes(4))
        dinf = box(b"dinf", full_box(b"dref", 0, 0, struct.pack(">I", 1), full_box(b"url ", 0, 1)))
        stbl = box(
            b"stbl", full_box(b"stsd", 0, 0, struct.pack(">I", 1), entry), full_box(b"stts", 0, 0, bytes(4)),
            full_box(b"stsc", 0, 0, bytes(4)), full_box(b"stsz", 0, 0, bytes(8)), full_box(b"stco", 0, 0, bytes(4)),
        )  # fmt: skip
        return box(b"trak", tkhd, box(b"mdia", mdhd, hdlr, box(b"minf", media_header, dinf, stbl)))

    def fragment(self, sequence: int, video: list[VideoSample], audio: list[AudioSample]) -> bytes:
        if not video:
            raise MuxError("a fragment needs video")
        vdata = b"".join(s.data for s in video)
        adata = b"".join(s.data for s in audio) if self.audio else b""

        def build(voff: int, aoff: int) -> bytes:
            vtrun = full_box(
                b"trun", 0, 0x000701, struct.pack(">Ii", len(video), voff),
                b"".join(struct.pack(">III", s.duration, len(s.data), FLAGS_SYNC if s.key else FLAGS_NON_SYNC) for s in video),
            )  # fmt: skip
            trafs = [box(b"traf", full_box(b"tfhd", 0, 0x020000, struct.pack(">I", 1)), full_box(b"tfdt", 1, 0, struct.pack(">Q", video[0].dts)), vtrun)]
            if self.audio and audio:
                atrun = full_box(
                    b"trun", 0, 0x000301, struct.pack(">Ii", len(audio), aoff),
                    b"".join(struct.pack(">II", AAC_FRAME, len(s.data)) for s in audio),
                )  # fmt: skip
                trafs.append(box(b"traf", full_box(b"tfhd", 0, 0x020000, struct.pack(">I", 2)), full_box(b"tfdt", 1, 0, struct.pack(">Q", audio[0].t)), atrun))
            return box(b"moof", full_box(b"mfhd", 0, 0, struct.pack(">I", sequence)), *trafs)

        size = len(build(0, 0))
        moof = build(size + 8, size + 8 + len(vdata))
        return moof + struct.pack(">I4s", 8 + len(vdata) + len(adata), b"mdat") + vdata + adata

    def mp4_head(self, video: list, audio: list, chunks: list[tuple[int, int]], created_s: float = 0, rotation: int = 0) -> bytes:
        """What stands before the media data (mdat_header and the samples) in an MP4 file: its index. Samples need only
        their times, `size` and `key`; `chunks` says how many video, then audio samples follow each other in the data."""
        rate = self.audio.rate if self.audio else 0
        vdur = [s.duration for s in video]
        adur = [audio[i + 1].t - audio[i].t for i in range(len(audio) - 1)] + ([AAC_FRAME] if audio else [])
        v_end = video[-1].dts + video[-1].duration
        a_end = (audio[-1].t + AAC_FRAME) if audio else 0
        movie_ms = max(v_end * 1000 // VIDEO_TIMESCALE, a_end * 1000 // rate if rate else 0)
        when = int(created_s) + 2_082_844_800 if created_s else 0  # seconds since 1904
        if when >= 1 << 32:
            when = 0

        def moov(v_offsets: list[int], a_offsets: list[int]) -> bytes:
            mvhd = full_box(
                b"mvhd", 0, 0,
                struct.pack(">IIII", when, when, 1000, movie_ms), struct.pack(">IH", 0x00010000, 0x0100), bytes(10),
                struct.pack(">9I", *IDENTITY), bytes(24), struct.pack(">I", 3 if audio else 2),
            )  # fmt: skip
            vstbl = [
                full_box(b"stsd", 0, 0, struct.pack(">I", 1), self._entry),
                _stts(vdur),
                _table(b"stss", [i + 1 for i, s in enumerate(video) if s.key]),
                _stsc([v for v, _ in chunks]),
                full_box(b"stsz", 0, 0, struct.pack(">II", 0, len(video)), _u32s([s.size for s in video])),
                _table(b"stco", v_offsets),
            ]
            traks = [
                self._file_trak(
                    1, b"vide", VIDEO_TIMESCALE, v_end, movie_ms, when, self.width, self.height, vstbl, TURNS.get(rotation, IDENTITY)
                )
            ]
            if audio:
                a = self.audio
                entry = box(
                    b"mp4a", bytes(6), struct.pack(">H", 1), bytes(8), struct.pack(">HHHH", a.channels or 1, 16, 0, 0),
                    struct.pack(">I", a.rate << 16), esds(a),
                )  # fmt: skip
                astbl = [
                    full_box(b"stsd", 0, 0, struct.pack(">I", 1), entry),
                    _stts(adur),
                    _stsc([n for _, n in chunks if n]),
                    full_box(b"stsz", 0, 0, struct.pack(">II", 0, len(audio)), _u32s([s.size for s in audio])),
                    _table(b"stco", a_offsets),
                ]
                traks.append(self._file_trak(2, b"soun", rate, a_end, movie_ms, when, 0, 0, astbl))
            return box(b"moov", mvhd, *traks)

        ftyp = box(b"ftyp", b"isom", struct.pack(">I", 512), b"isom", b"iso2", b"mp41", b"avc1" if self.codec_name == "H264" else b"hvc1")
        head = len(ftyp) + len(moov([0] * len(chunks), [0] * sum(1 for _, n in chunks if n))) + 8
        v_offsets: list[int] = []
        a_offsets: list[int] = []
        pos, vi, ai = head, 0, 0
        for nv, na in chunks:
            v_offsets.append(pos)
            pos += sum(s.size for s in video[vi : vi + nv])
            vi += nv
            if na:
                a_offsets.append(pos)
                pos += sum(s.size for s in audio[ai : ai + na])
                ai += na
        if pos >= 1 << 32:
            raise MuxError("a file of 4 GB or more")
        out = ftyp + moov(v_offsets, a_offsets)
        assert len(out) + 8 == head
        return out

    @staticmethod
    def _file_trak(
        track: int, handler: bytes, timescale: int, duration: int, movie_ms: int, when: int, width: int, height: int,
        stbl: list[bytes], matrix: tuple = IDENTITY,
    ) -> bytes:  # fmt: skip
        video = handler == b"vide"
        tkhd = full_box(
            b"tkhd", 0, 3,
            struct.pack(">IIIII", when, when, track, 0, movie_ms), bytes(8), struct.pack(">hhhH", 0, 0, 0 if video else 0x0100, 0),
            struct.pack(">9I", *matrix), struct.pack(">II", width << 16, height << 16),
        )  # fmt: skip
        mdhd = full_box(b"mdhd", 0, 0, struct.pack(">IIII", when, when, timescale, duration), struct.pack(">HH", 0x55C4, 0))
        hdlr = full_box(b"hdlr", 0, 0, bytes(4), handler, bytes(12), b"VideoHandler\x00" if video else b"SoundHandler\x00")
        media_header = full_box(b"vmhd", 0, 1, bytes(8)) if video else full_box(b"smhd", 0, 0, bytes(4))
        dinf = box(b"dinf", full_box(b"dref", 0, 0, struct.pack(">I", 1), full_box(b"url ", 0, 1)))
        return box(b"trak", tkhd, box(b"mdia", mdhd, hdlr, box(b"minf", media_header, dinf, box(b"stbl", *stbl))))


# ── what was written, read again ──
def head_muxer(head: bytes) -> Muxer:
    """One like the one whose init_segment() this is."""
    params: dict[int, bytes] = {}
    if (i := head.find(b"avcC")) >= 0:
        codec, at, lists = "H264", i + 9, [(7, 31), (8, 255)]  # (NAL type, which bits of the next byte count them)
    else:
        codec, at, lists = "H265", head.index(b"hvcC") + 27, [(None, 0)] * head[head.index(b"hvcC") + 26]
    for kind, bits in lists:
        if kind is None:  # H.265: the type, and two bytes that count them
            kind, n, at = head[at] & 63, int.from_bytes(head[at + 1 : at + 3], "big"), at + 3
        else:
            n, at = head[at] & bits, at + 1
        for _ in range(n):
            size = int.from_bytes(head[at : at + 2], "big")
            params[kind] = head[at + 2 : at + 2 + size]
            at += 2 + size
    sound = head.find(b"esds")
    return Muxer(codec, params, asc_config(head[head.index(b"\x05\x80\x80\x80\x02", sound) + 5 :]) if sound >= 0 else None)


def fragment_tracks(moof: bytes) -> list[tuple[int, int, list[tuple[int, ...]]]]:
    """Of a fragment() (its moof is enough), the picture's, then the sound's: when it begins, where its data does, and (duration, size, flags)
    of its samples; a piece of sound has no flags."""
    out, i = [], 0
    while (i := moof.find(b"tfdt", i)) >= 0:
        begins = int.from_bytes(moof[i + 8 : i + 16], "big")
        i = moof.index(b"trun", i)
        n, data = struct.unpack_from(">Ii", moof, i + 8)
        form = struct.Struct(">III" if moof[i + 6] & 4 else ">II")
        out.append((begins, data, list(form.iter_unpack(moof[i + 16 : i + 16 + n * form.size]))))
        i += 16 + n * form.size
    return out


def _u32s(values: list[int]) -> bytes:
    return struct.pack(f">{len(values)}I", *values)


def _table(typ: bytes, values: list[int]) -> bytes:
    """stss / stco: a count, then the 32-bit entries."""
    return full_box(typ, 0, 0, struct.pack(">I", len(values)), _u32s(values))


def _stts(durations: list[int]) -> bytes:
    runs: list[list[int]] = []
    for d in durations:
        if runs and runs[-1][1] == d:
            runs[-1][0] += 1
        else:
            runs.append([1, d])
    return full_box(b"stts", 0, 0, struct.pack(">I", len(runs)), b"".join(struct.pack(">II", n, d) for n, d in runs))


def _stsc(per_chunk: list[int]) -> bytes:
    """Samples per chunk, as (first chunk, samples per chunk, description 1) wherever the count changes."""
    entries: list[tuple[int, int]] = []
    for i, n in enumerate(per_chunk, 1):
        if not entries or entries[-1][1] != n:
            entries.append((i, n))
    return full_box(b"stsc", 0, 0, struct.pack(">I", len(entries)), b"".join(struct.pack(">III", c, n, 1) for c, n in entries))


def sample_data(codec: str, annexb: bytes) -> tuple[bytes, dict[int, bytes]]:
    """A frame as length-prefixed NAL units, without parameter sets and access unit delimiters (returned apart)."""
    params: dict[int, bytes] = {}
    out = bytearray()
    for nal in split_annexb(annexb):
        t = h264_nal_type(nal) if codec == "H264" else h265_nal_type(nal)
        if codec == "H264":
            if t in (7, 8):
                params[t] = nal
                continue
            if t == 9:
                continue
        else:
            if t in (32, 33, 34):
                params[t] = nal
                continue
            if t == 35:
                continue
        out += struct.pack(">I", len(nal)) + nal
    return bytes(out), params
