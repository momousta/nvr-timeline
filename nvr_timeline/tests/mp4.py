"""Fragmented MP4 as written by the Reolink NVR: an incremental index, and CMAF fragments for HLS.

A recording is `ftyp` + `moov` (with `mvex`) followed by `moof`/`mdat` pairs of about 1 s (sub stream) or
2 s (main stream). Each fragment starts on a keyframe. The NVR writes no `tfdt` and uses absolute
`base_data_offset` values (offsets into the whole file), so a fragment can't be served on its own.

- `Indexer` finds the fragments while the file is still downloading.
- `rewrite_fragment` turns one fragment into a self-contained CMAF fragment that HLS players accept
  (default-base-is-moof, a `tfdt`, data offsets relative to the `moof`).
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field

TFHD_BASE_DATA_OFFSET = 0x000001
TFHD_SAMPLE_DESCRIPTION_INDEX = 0x000002
TFHD_DEFAULT_DURATION = 0x000008
TFHD_DEFAULT_SIZE = 0x000010
TFHD_DEFAULT_FLAGS = 0x000020
TFHD_DEFAULT_BASE_IS_MOOF = 0x020000

TRUN_DATA_OFFSET = 0x000001
TRUN_FIRST_SAMPLE_FLAGS = 0x000004
TRUN_DURATION = 0x000100
TRUN_SIZE = 0x000200
TRUN_FLAGS = 0x000400
TRUN_CTS = 0x000800

# A box other than mdat larger than this is not something the NVR writes: treat the stream as corrupt.
MAX_SMALL_BOX = 16 * 1024 * 1024


class Mp4Error(ValueError):
    """The data is not a fragmented MP4 this module understands."""


@dataclass
class Track:
    track_id: int
    handler: str = ""
    timescale: int = 1000
    codec: str = ""
    width: int = 0
    height: int = 0
    default_sdi: int = 1
    default_duration: int = 0
    default_size: int = 0
    default_flags: int = 0


@dataclass
class TrafInfo:
    track_id: int
    decode_time: int
    duration: int
    sample_count: int


@dataclass
class Fragment:
    index: int
    moof_offset: int
    moof: bytes
    mdat_offset: int
    mdat_header: int
    mdat_size: int
    t0: int  # start, in the reference track's timescale
    dt: int  # duration, same unit
    timescale: int
    trafs: list[TrafInfo] = field(default_factory=list)

    @property
    def start(self) -> float:
        return self.t0 / self.timescale

    @property
    def duration(self) -> float:
        return self.dt / self.timescale

    @property
    def end(self) -> float:
        return (self.t0 + self.dt) / self.timescale

    @property
    def start_ms(self) -> int:
        return self.t0 * 1000 // self.timescale

    @property
    def end_ms(self) -> int:
        return (self.t0 + self.dt) * 1000 // self.timescale

    @property
    def payload_offset(self) -> int:
        return self.mdat_offset + self.mdat_header

    @property
    def payload_size(self) -> int:
        return self.mdat_size - self.mdat_header


# ── box helpers ──────────────────────────────────────────────────────────────


def iter_boxes(buf, start: int = 0, end: int | None = None):
    """Yield (type, offset, size, header_size) for the boxes in buf[start:end]."""
    end = len(buf) if end is None else end
    i = start
    while i + 8 <= end:
        size, typ = struct.unpack_from(">I4s", buf, i)
        hdr = 8
        if size == 1:
            if i + 16 > end:
                raise Mp4Error("truncated large box header")
            size = struct.unpack_from(">Q", buf, i + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            raise Mp4Error(f"bad {typ!r} box size {size} at {i}")
        yield typ.decode("latin-1"), i, size, hdr
        i += size


def _box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def _full_box(typ: bytes, version: int, flags: int, payload: bytes) -> bytes:
    return _box(typ, struct.pack(">I", (version << 24) | (flags & 0xFFFFFF)) + payload)


def _child(buf, start: int, end: int, typ: str):
    for t, i, size, hdr in iter_boxes(buf, start, end):
        if t == typ:
            return i, size, hdr
    return None


# ── codec strings (RFC 6381) ─────────────────────────────────────────────────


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


def _descriptor(buf: bytes, i: int):
    tag = buf[i]
    i += 1
    size = 0
    for _ in range(4):
        b = buf[i]
        i += 1
        size = (size << 7) | (b & 0x7F)
        if not b & 0x80:
            break
    return tag, i, i + size


def aac_codec(esds: bytes) -> str:
    """mp4a.<objectTypeIndication>.<audioObjectType> from an esds payload (after the full-box header)."""
    try:
        tag, s, e = _descriptor(esds, 0)
        if tag != 0x03:
            return "mp4a.40.2"
        i = s + 2
        flags = esds[i]
        i += 1
        if flags & 0x80:
            i += 2
        if flags & 0x40:
            i += 1 + esds[i]
        if flags & 0x20:
            i += 2
        tag, s, e = _descriptor(esds, i)
        if tag != 0x04:
            return "mp4a.40.2"
        oti = esds[s]
        aot = 0
        if s + 13 < e:
            tag, s2, e2 = _descriptor(esds, s + 13)
            if tag == 0x05 and e2 > s2:
                aot = esds[s2] >> 3
                if aot == 31 and e2 > s2 + 1:
                    aot = 32 + (((esds[s2] & 0x07) << 3) | (esds[s2 + 1] >> 5))
        return f"mp4a.{oti:02x}.{aot}" if aot else f"mp4a.{oti:02x}"
    except (IndexError, struct.error):
        return "mp4a.40.2"


# ── moov ─────────────────────────────────────────────────────────────────────

VISUAL_ENTRY_HEADER = 78  # bytes after the sample entry's box header, before its child boxes
AUDIO_ENTRY_HEADER = 28


def parse_moov(moov: bytes) -> dict[int, Track]:
    """Tracks (id, handler, timescale, codec, size, trex defaults) of a moov box (whole box, header included)."""
    tracks: dict[int, Track] = {}
    _, _, msize, mhdr = next(iter_boxes(moov, 0, len(moov)))
    trex: dict[int, tuple[int, int, int, int]] = {}
    for t, i, size, hdr in iter_boxes(moov, mhdr, msize):
        if t == "trak":
            track = _parse_trak(moov, i + hdr, i + size)
            if track:
                tracks[track.track_id] = track
        elif t == "mvex":
            for t2, i2, s2, h2 in iter_boxes(moov, i + hdr, i + size):
                if t2 == "trex" and s2 >= h2 + 24:
                    tid, sdi, dur, sz, fl = struct.unpack_from(">IIIII", moov, i2 + h2 + 4)
                    trex[tid] = (sdi, dur, sz, fl)
    for tid, (sdi, dur, sz, fl) in trex.items():
        if tid in tracks:
            tr = tracks[tid]
            tr.default_sdi, tr.default_duration, tr.default_size, tr.default_flags = sdi, dur, sz, fl
    if not tracks:
        raise Mp4Error("moov without tracks")
    return tracks


def _parse_trak(buf: bytes, start: int, end: int) -> Track | None:
    tkhd = _child(buf, start, end, "tkhd")
    mdia = _child(buf, start, end, "mdia")
    if not tkhd or not mdia:
        return None
    i, size, hdr = tkhd
    version = buf[i + hdr]
    track_id = struct.unpack_from(">I", buf, i + hdr + 4 + (16 if version == 1 else 8))[0]
    width = struct.unpack_from(">I", buf, i + size - 8)[0] >> 16
    height = struct.unpack_from(">I", buf, i + size - 4)[0] >> 16
    track = Track(track_id=track_id, width=width, height=height)
    mi, msize, mhdr = mdia
    mdhd = _child(buf, mi + mhdr, mi + msize, "mdhd")
    if mdhd:
        j, _, h = mdhd
        v = buf[j + h]
        track.timescale = struct.unpack_from(">I", buf, j + h + 4 + (16 if v == 1 else 8))[0] or 1000
    hdlr = _child(buf, mi + mhdr, mi + msize, "hdlr")
    if hdlr:
        j, _, h = hdlr
        track.handler = buf[j + h + 8 : j + h + 12].decode("latin-1")
    minf = _child(buf, mi + mhdr, mi + msize, "minf")
    stbl = _child(buf, minf[0] + minf[2], minf[0] + minf[1], "stbl") if minf else None
    stsd = _child(buf, stbl[0] + stbl[2], stbl[0] + stbl[1], "stsd") if stbl else None
    if stsd:
        j, ssize, h = stsd
        entries = j + h + 8
        if entries + 8 <= j + ssize:
            esize, fmt = struct.unpack_from(">I4s", buf, entries)
            fmt_s = fmt.decode("latin-1")
            track.codec = fmt_s
            if track.handler == "vide":
                kids = (entries + 8 + VISUAL_ENTRY_HEADER, entries + esize)
                for name, fn in (("avcC", avc_codec), ("hvcC", hevc_codec)):
                    found = _child(buf, *kids, name) if kids[0] < kids[1] else None
                    if found:
                        k, ksize, kh = found
                        track.codec = fn(fmt_s, bytes(buf[k + kh : k + ksize]))
            elif track.handler == "soun" and fmt_s == "mp4a":
                kids = (entries + 8 + AUDIO_ENTRY_HEADER, entries + esize)
                found = _child(buf, *kids, "esds") if kids[0] < kids[1] else None
                track.codec = aac_codec(bytes(buf[found[0] + found[2] + 4 : found[0] + found[1]])) if found else "mp4a.40.2"
    return track


def reference_track(tracks: dict[int, Track]) -> Track:
    for tr in tracks.values():
        if tr.handler == "vide":
            return tr
    return next(iter(tracks.values()))


def codecs_of(tracks: dict[int, Track]) -> str:
    order = sorted(tracks.values(), key=lambda t: (t.handler != "vide", t.track_id))
    return ",".join(t.codec for t in order if t.codec)


# ── moof ─────────────────────────────────────────────────────────────────────


@dataclass
class _Trun:
    flags: int
    version: int
    count: int
    data_offset: int | None
    first_flags: int | None
    samples: bytes
    duration: int
    size: int
    abs_start: int = 0


@dataclass
class _Traf:
    track_id: int
    tfhd_flags: int
    base: int | None
    sdi: int | None
    ddur: int | None
    dsize: int | None
    dflags: int | None
    tfdt: int | None
    truns: list[_Trun]
    others: list[bytes]


def _parse_trun(buf: bytes, i: int, size: int, hdr: int, default_dur: int, default_size: int) -> _Trun:
    p = i + hdr
    version = buf[p]
    flags = int.from_bytes(buf[p + 1 : p + 4], "big")
    count = struct.unpack_from(">I", buf, p + 4)[0]
    p += 8
    data_offset = first_flags = None
    if flags & TRUN_DATA_OFFSET:
        data_offset = struct.unpack_from(">i", buf, p)[0]
        p += 4
    if flags & TRUN_FIRST_SAMPLE_FLAGS:
        first_flags = struct.unpack_from(">I", buf, p)[0]
        p += 4
    per = 4 * sum(1 for f in (TRUN_DURATION, TRUN_SIZE, TRUN_FLAGS, TRUN_CTS) if flags & f)
    samples = bytes(buf[p : p + per * count])
    if len(samples) != per * count or p + per * count > i + size:
        raise Mp4Error("truncated trun")
    duration = total_size = 0
    q = 0
    for _ in range(count):
        if flags & TRUN_DURATION:
            duration += struct.unpack_from(">I", samples, q)[0]
            q += 4
        else:
            duration += default_dur
        if flags & TRUN_SIZE:
            total_size += struct.unpack_from(">I", samples, q)[0]
            q += 4
        else:
            total_size += default_size
        if flags & TRUN_FLAGS:
            q += 4
        if flags & TRUN_CTS:
            q += 4
    return _Trun(flags, version, count, data_offset, first_flags, samples, duration, total_size)


def _parse_moof(moof: bytes, moof_offset: int, tracks: dict[int, Track]) -> list[_Traf]:
    """The trafs of a moof (whole box), with each trun's absolute data start resolved."""
    _, _, msize, mhdr = next(iter_boxes(moof, 0, len(moof)))
    trafs: list[_Traf] = []
    prev_end = moof_offset
    first = True
    for t, i, size, hdr in iter_boxes(moof, mhdr, msize):
        if t != "traf":
            continue
        traf: _Traf | None = None
        truns_raw = []
        others: list[bytes] = []
        for t2, i2, s2, h2 in iter_boxes(moof, i + hdr, i + size):
            if t2 == "tfhd":
                p = i2 + h2
                fl = int.from_bytes(moof[p + 1 : p + 4], "big")
                tid = struct.unpack_from(">I", moof, p + 4)[0]
                p += 8
                vals = {}
                for bit, key, fmt, n in (
                    (TFHD_BASE_DATA_OFFSET, "base", ">Q", 8),
                    (TFHD_SAMPLE_DESCRIPTION_INDEX, "sdi", ">I", 4),
                    (TFHD_DEFAULT_DURATION, "ddur", ">I", 4),
                    (TFHD_DEFAULT_SIZE, "dsize", ">I", 4),
                    (TFHD_DEFAULT_FLAGS, "dflags", ">I", 4),
                ):
                    if fl & bit:
                        vals[key] = struct.unpack_from(fmt, moof, p)[0]
                        p += n
                traf = _Traf(tid, fl, vals.get("base"), vals.get("sdi"), vals.get("ddur"), vals.get("dsize"),
                             vals.get("dflags"), None, [], others)
            elif t2 == "tfdt":
                p = i2 + h2
                v = moof[p]
                tfdt = struct.unpack_from(">Q" if v == 1 else ">I", moof, p + 4)[0]
                if traf is not None:
                    traf.tfdt = tfdt
            elif t2 == "trun":
                truns_raw.append((i2, s2, h2))
            else:
                others.append(bytes(moof[i2 : i2 + s2]))
        if traf is None:
            raise Mp4Error("traf without tfhd")
        track = tracks.get(traf.track_id)
        ddur = traf.ddur if traf.ddur is not None else (track.default_duration if track else 0)
        dsize = traf.dsize if traf.dsize is not None else (track.default_size if track else 0)
        if traf.base is not None:
            base = traf.base
        elif traf.tfhd_flags & TFHD_DEFAULT_BASE_IS_MOOF or first:
            base = moof_offset
        else:
            base = prev_end
        cursor = base
        for i2, s2, h2 in truns_raw:
            tr = _parse_trun(moof, i2, s2, h2, ddur, dsize)
            tr.abs_start = base + tr.data_offset if tr.data_offset is not None else cursor
            cursor = tr.abs_start + tr.size
            traf.truns.append(tr)
        prev_end = cursor
        first = False
        trafs.append(traf)
    return trafs


# ── the index ────────────────────────────────────────────────────────────────


class Indexer:
    """Finds the init segment and the complete fragments of a fragmented MP4 fed in order, chunk by chunk."""

    def __init__(self) -> None:
        self.ftyp = b""
        self.moov = b""
        self.tracks: dict[int, Track] = {}
        self.ref: Track | None = None
        self.fragments: list[Fragment] = []
        self._buf = bytearray()
        self._buf_off = 0  # file offset of _buf[0]
        self._skip = 0  # mdat payload bytes still to come
        self._moof: tuple[int, bytes] | None = None
        self._mdat: tuple[int, int, int] | None = None  # offset, header, size
        self._next: dict[int, int] = {}

    @property
    def init_segment(self) -> bytes:
        return self.ftyp + self.moov if self.moov else b""

    @property
    def codecs(self) -> str:
        return codecs_of(self.tracks) if self.tracks else ""

    @property
    def consumed(self) -> int:
        return self._buf_off + len(self._buf)

    def feed(self, data: bytes) -> int:
        """Consume the next bytes of the file; returns how many fragments completed."""
        before = len(self.fragments)
        i, n = 0, len(data)
        while i < n:
            if self._skip:
                take = min(self._skip, n - i)
                self._skip -= take
                self._buf_off += take
                i += take
                if not self._skip:
                    self._mdat_done()
                continue
            self._buf += data[i:]
            i = n
            self._parse()
        return len(self.fragments) - before

    def _consume(self, k: int) -> None:
        del self._buf[:k]
        self._buf_off += k

    def _parse(self) -> None:
        while True:
            if self._skip or len(self._buf) < 8:
                return
            size, typ = struct.unpack_from(">I4s", self._buf, 0)
            hdr = 8
            if size == 1:
                if len(self._buf) < 16:
                    return
                size = struct.unpack_from(">Q", self._buf, 8)[0]
                hdr = 16
            elif size == 0:
                raise Mp4Error("box running to the end of the file is not supported")
            if size < hdr:
                raise Mp4Error(f"bad box size {size}")
            t = typ.decode("latin-1")
            if t == "mdat":
                self._mdat = (self._buf_off, hdr, size)
                payload = size - hdr
                self._consume(hdr)
                have = min(payload, len(self._buf))
                self._consume(have)
                if have < payload:
                    self._skip = payload - have
                    return
                self._mdat_done()
                continue
            if size > MAX_SMALL_BOX:
                raise Mp4Error(f"unexpected {size} byte {t!r} box")
            if len(self._buf) < size:
                return
            box = bytes(self._buf[:size])
            offset = self._buf_off
            self._consume(size)
            self._small_box(t, offset, box)

    def _small_box(self, t: str, offset: int, box: bytes) -> None:
        if t == "ftyp":
            self.ftyp = box
        elif t == "moov":
            self.moov = box
            self.tracks = parse_moov(box)
            self.ref = reference_track(self.tracks)
        elif t == "moof":
            self._moof = (offset, box)

    def _mdat_done(self) -> None:
        mdat, self._mdat = self._mdat, None
        moof, self._moof = self._moof, None
        if not mdat or not moof or not self.ref:
            return
        moof_offset, moof_box = moof
        trafs = _parse_moof(moof_box, moof_offset, self.tracks)
        infos = []
        ref_info = None
        for tf in trafs:
            dur = sum(tr.duration for tr in tf.truns)
            count = sum(tr.count for tr in tf.truns)
            start = tf.tfdt if tf.tfdt is not None else self._next.get(tf.track_id, 0)
            self._next[tf.track_id] = start + dur
            info = TrafInfo(tf.track_id, start, dur, count)
            infos.append(info)
            if tf.track_id == self.ref.track_id:
                ref_info = info
        if ref_info is None:
            if not infos:
                return
            ref_info = infos[0]
            timescale = self.tracks[ref_info.track_id].timescale if ref_info.track_id in self.tracks else 1000
        else:
            timescale = self.ref.timescale
        offset, hdr, size = mdat
        self.fragments.append(
            Fragment(
                index=len(self.fragments),
                moof_offset=moof_offset,
                moof=moof_box,
                mdat_offset=offset,
                mdat_header=hdr,
                mdat_size=size,
                t0=ref_info.decode_time,
                dt=ref_info.duration,
                timescale=timescale,
                trafs=infos,
            )
        )


def index_file(path: str) -> Indexer:
    """Index a complete file, reading only the small boxes (each mdat is skipped with a seek)."""
    idx = Indexer()
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        pos = 0
        while pos + 8 <= size:
            f.seek(pos)
            head = f.read(16)
            box_size, typ = struct.unpack_from(">I4s", head, 0)
            hdr = 8
            if box_size == 1:
                box_size = struct.unpack_from(">Q", head, 8)[0]
                hdr = 16
            if box_size < hdr or pos + box_size > size:
                break  # a truncated tail: index what is complete
            if typ == b"mdat":
                idx._mdat = (pos, hdr, box_size)
                idx._mdat_done()
            elif box_size <= MAX_SMALL_BOX:
                f.seek(pos)
                idx._small_box(typ.decode("latin-1"), pos, f.read(box_size))
            pos += box_size
        idx._buf_off = pos
    return idx


# ── CMAF fragments ───────────────────────────────────────────────────────────


def _trun_bytes(tr: _Trun, data_offset: int) -> bytes:
    flags = tr.flags | TRUN_DATA_OFFSET
    body = struct.pack(">I", tr.count) + struct.pack(">i", data_offset)
    if tr.first_flags is not None:
        body += struct.pack(">I", tr.first_flags)
    return _full_box(b"trun", tr.version, flags, body + tr.samples)


def rewrite_fragment(frag: Fragment, tracks: dict[int, Track], payload: bytes, sequence: int | None = None) -> bytes:
    """A self-contained moof+mdat for one fragment: tfdt added, offsets relative to the new moof."""
    if len(payload) != frag.payload_size:
        raise Mp4Error("payload size mismatch")
    trafs = _parse_moof(frag.moof, frag.moof_offset, tracks)
    times = {ti.track_id: ti.decode_time for ti in frag.trafs}
    mfhd = _full_box(b"mfhd", 0, 0, struct.pack(">I", sequence if sequence is not None else frag.index + 1))

    def traf_parts(tf: _Traf, offsets: list[int]) -> bytes:
        flags = (tf.tfhd_flags & ~TFHD_BASE_DATA_OFFSET) | TFHD_DEFAULT_BASE_IS_MOOF
        body = struct.pack(">I", tf.track_id)
        for bit, val in (
            (TFHD_SAMPLE_DESCRIPTION_INDEX, tf.sdi),
            (TFHD_DEFAULT_DURATION, tf.ddur),
            (TFHD_DEFAULT_SIZE, tf.dsize),
            (TFHD_DEFAULT_FLAGS, tf.dflags),
        ):
            if flags & bit:
                body += struct.pack(">I", val or 0)
        tfhd = _full_box(b"tfhd", 0, flags, body)
        tfdt = _full_box(b"tfdt", 1, 0, struct.pack(">Q", times.get(tf.track_id, tf.tfdt or 0)))
        truns = b"".join(_trun_bytes(tr, off) for tr, off in zip(tf.truns, offsets, strict=True))
        return _box(b"traf", tfhd + tfdt + truns + b"".join(tf.others))

    # Sizes don't depend on the offset values, so build once with zeros to measure, then for real.
    zero = [[0] * len(tf.truns) for tf in trafs]
    moof_size = 8 + len(mfhd) + sum(len(traf_parts(tf, z)) for tf, z in zip(trafs, zero, strict=True))
    payload_start = frag.payload_offset
    offsets = []
    for tf in trafs:
        row = []
        for tr in tf.truns:
            rel = tr.abs_start - payload_start
            if rel < 0 or rel + tr.size > len(payload):
                raise Mp4Error(f"sample data outside the mdat (fragment {frag.index})")
            row.append(moof_size + 8 + rel)
        offsets.append(row)
    moof = _box(b"moof", mfhd + b"".join(traf_parts(tf, o) for tf, o in zip(trafs, offsets, strict=True)))
    if len(moof) != moof_size:
        raise Mp4Error("moof size changed while rewriting")
    return moof + struct.pack(">I4s", 8 + len(payload), b"mdat") + payload
