"""Reolink's media framing (BcMedia), as the NVR sends recordings over its own protocol.

The stream is a sequence of 8-byte aligned frames:
- video: magic `<n>0dc` (keyframe) or `<n>1dc` (P-frame), `n` a digit;
  - then the codec ("H264" / "H265"), payload size, extra-header size, a microsecond clock and 4 more bytes;
  - a keyframe's extra header starts with its wall-clock time (seconds since the epoch);
  - the payload is Annex B (start codes) H.264 or H.265;
- audio: `<n>5wb` AAC (each payload an ADTS frame) or `<n>1wb` ADPCM (ignored);
- info: `1001` / `1002`, 32 bytes (size, frame rate, start and end of the recording).

The microsecond clock is the recording's own (the same frame carries the same value in every replay), so it gives
exact frame timing across separate replays.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

MAX_EXTRA = 4096
MAX_PAYLOAD = 32 * 1024 * 1024


@dataclass
class VideoFrame:
    key: bool
    codec: str
    us: int
    posix: int | None
    data: bytes


@dataclass
class AudioFrame:
    data: bytes


@dataclass
class InfoFrame:
    width: int
    height: int
    fps: int


def _pad(n: int) -> int:
    return (8 - n % 8) % 8


def _kind(m: bytes) -> str | None:
    if len(m) < 4 or not 0x30 <= m[0] <= 0x39:
        return None
    if m[2:4] == b"dc" and m[1] in (0x30, 0x31):
        return "video"
    if m[2:4] == b"wb" and m[1] in (0x31, 0x35):
        return "audio"
    if m in (b"1001", b"1002"):
        return "info"
    return None


class BcMediaParser:
    """Feed the replay's bytes in order; get whole frames back."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self.skipped = 0  # bytes dropped while looking for a frame start

    @property
    def pending(self) -> int:
        """Bytes of a frame that isn't all here yet."""
        return len(self._buf)

    def feed(self, chunk: bytes) -> list[VideoFrame | AudioFrame | InfoFrame]:
        self._buf += chunk
        buf = self._buf
        out: list[VideoFrame | AudioFrame | InfoFrame] = []
        i = 0
        n = len(buf)
        while n - i >= 8:
            m = bytes(buf[i : i + 4])
            kind = _kind(m)
            if kind == "video":
                if n - i < 24:
                    break
                codec = bytes(buf[i + 4 : i + 8]).decode("ascii", "replace")
                size, extra, us, _ = struct.unpack_from("<IIII", buf, i + 8)
                if extra > MAX_EXTRA or size > MAX_PAYLOAD or codec not in ("H264", "H265"):
                    i = self._resync(i)
                    continue
                total = 24 + extra + size + _pad(size)
                if n - i < total:
                    break
                key = m[1] == 0x30
                posix = struct.unpack_from("<I", buf, i + 24)[0] if key and extra >= 4 else None
                start = i + 24 + extra
                out.append(VideoFrame(key, codec, us, posix, bytes(buf[start : start + size])))
                i += total
            elif kind == "audio":
                size = struct.unpack_from("<H", buf, i + 4)[0]
                total = 8 + size + _pad(size)
                if n - i < total:
                    break
                if m[1] == 0x35 and size:
                    out.append(AudioFrame(bytes(buf[i + 8 : i + 8 + size])))
                i += total
            elif kind == "info":
                if n - i < 32:
                    break
                width, height = struct.unpack_from("<II", buf, i + 8)
                out.append(InfoFrame(width, height, buf[i + 17]))
                i += 32
            else:
                i = self._resync(i)
        del buf[:i]
        return out

    def _resync(self, i: int) -> int:
        """The next 8-aligned position holding a frame magic. Without one, the last aligned position in the buffer,
        so the alignment of what follows is kept."""
        buf = self._buf
        j = i + 8
        while j + 4 <= len(buf):
            if _kind(bytes(buf[j : j + 4])):
                break
            j += 8
        if j > len(buf):
            j = i + ((len(buf) - i) // 8) * 8
        self.skipped += j - i
        return j
