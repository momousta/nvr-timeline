"""Plays recordings in the browser of an iPhone, which no other test has: python iphone.py serves the app in front of a made-up recorder whose
video is real, and /iphone?how=... is a page that tells here what the player did. .github/workflows/iphone.yaml opens it in Apple's simulator.

how=page   the app's own view, opened at a moment, as after a tap on an event (&q=main: High)
how=native the browser's own HLS player with the same address, and nothing of ours; how=mse: hls.js
/ha?how=app is that view in a frame, with a login cookie, as Home Assistant shows it. iphone.swift taps there: tap("open"), tap("High"), tap("picture"); tap("look") is none, tap("bare") only play().
"""

from __future__ import annotations

import asyncio
import json
import struct
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
from aiohttp import web
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).parent))
import rig  # noqa: E402  (it knows where the app is)
import fake_baichuan as fb  # noqa: E402

PORT = 8099
T0 = time.monotonic()
TAKES_S = 2.5  # until the recorder has sent enough to begin with: the moment of the tap is long over then
AT = rig.ms(rig.A_START) + 47_300  # the moment that is opened

PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><body style="margin:0;background:#111;color:#fff;font:15px sans-serif"><nvr-cameras></nvr-cameras><p id=p style="position:fixed;bottom:0;z-index:99"></p><script type=module>
const q = new URLSearchParams(location.search), how = q.get("how"), T = Date.now(), AT = __AT__;
const say = (what) => { fetch("iphone/say", { method: "POST", body: `${how}${q.get("q") || ""} ${((Date.now() - T) / 1000).toFixed(1)} ${what}` }); document.getElementById("p").textContent = what; };
addEventListener("error", (e) => say("ERROR " + e.message)); addEventListener("unhandledrejection", (e) => say("REJECTED " + (e.reason?.message || e.reason)));
const play = HTMLMediaElement.prototype.play;
HTMLMediaElement.prototype.play = function () { const p = play.call(this); if (this.matches(".rec")) p.then(() => say("play() ok"), (e) => say(`play() ${e.name}`)); return p; };
const looks = (v) => `t ${v.currentTime.toFixed(2)} ready ${v.readyState} net ${v.networkState} ${v.paused ? "paused" : "runs"}${v.seeking ? " seeking" : ""} ${v.muted ? "muted" : "loud"} has ${[...Array(v.buffered.length).keys()].map((i) => v.buffered.start(i).toFixed(1) + "-" + v.buffered.end(i).toFixed(1)).join(",") || "nothing"}${v.error ? " error " + v.error.code + " " + v.error.message : ""}${how === "page" ? (v.matches(".show") ? " SHOWN" : " hidden") : ""}`;
const watch = (v) => { for (const n of ["loadstart", "loadedmetadata", "canplay", "playing", "waiting", "stalled", "error", "ended", "pause"]) v.addEventListener(n, () => say(n + " | " + looks(v))); let n = 0, was = 0; const i = setInterval(() => { n++; if (n % 5 === 0) say("... " + looks(v)); if (n === 20) { clearInterval(i); say("END " + (v.currentTime - was > 3 && !v.paused ? "PLAYS" : "DOES NOT PLAY")); } if (n === 14) was = v.currentTime; }, 1000); };
const MS = window.ManagedMediaSource || window.MediaSource;
say(`${navigator.userAgent.match(/OS [\\d_]+|Version.[\\d.]+/g)} | hls ${document.createElement("video").canPlayType("application/vnd.apple.mpegurl")} | ${window.ManagedMediaSource ? "ManagedMediaSource" : window.MediaSource ? "MediaSource" : "no MediaSource"} avc ${MS?.isTypeSupported('video/mp4; codecs="avc1.42c01f,mp4a.40.2"')} hvc ${MS?.isTypeSupported('video/mp4; codecs="hvc1.1.6.L150.B0"')}`);
const find = (n) => { for (const c of [...(n.shadowRoot?.children || []), ...n.children]) { if (c.matches("video.rec")) return c; const f = find(c); if (f) return f; } };
if (how === "app") {
  (await import(q.get("view") === "old" ? "./iphone/old.js" : "./static/view.js?v=1")).page(); await nvrTimeline.house().ready;
  const all = (sel, n = document.body) => [...(n.shadowRoot?.children || []), ...n.children].flatMap((c) => [...(c.matches(sel) ? [c] : []), ...all(sel, c)]);
  if (q.get("link")) nvrTimeline.open("ch6", { live: false, t: AT }); // from a message: no tap opened it
  window.tap = (what) => {
    if (what === "open") nvrTimeline.open("ch6", { live: false, t: AT });
    else if (what === "picture") for (const n of ["pointerdown", "pointerup", "click"]) all(".layer")[0].dispatchEvent(new PointerEvent(n, { bubbles: true, composed: true, isPrimary: true, pointerId: 1, clientX: 200, clientY: 200 }));
    else if (what === "bare") all("video.rec")[0].play(); // what stands still then, if nobody looks after it
    else if (what !== "look") all("button").find((b) => b.textContent.trim() === what).click();
    setTimeout(async () => { const v = all("video.rec")[0], was = v?.currentTime; await new Promise((r) => setTimeout(r, 2500)); say(`${q.get("saving") === "true" ? "LOW POWER " : ""}${q.get("view") || "new"}${q.get("link") ? " from a message" : ""}, after ${what}: ${v && v.currentTime - was > 1 ? "PLAYS" : "DOES NOT PLAY"} | ${v && looks(v)}${v?.matches(".show") ? " SHOWN" : " hidden"} | says "${all(".err").map((e) => e.textContent).join()}"`); }, 6500);
  };
} else if (how === "page") {
  (await import("./static/view.js?v=1")).page();
  await nvrTimeline.house().ready; const opened = nvrTimeline.open("ch6", { live: false, t: AT }); let v; while (!(v = find(document.body))) await new Promise((r) => setTimeout(r, 50));
  watch(v); await opened;
} else {
  const v = Object.assign(document.createElement("video"), { className: "rec", muted: true, playsInline: true }); v.style.width = "100%"; document.body.prepend(v); watch(v);
  let st = await (await fetch("api/play", { method: "POST", body: JSON.stringify({ channel: 6, stream: q.get("q") || "sub", time: AT, client: "iphone1" }) })).json();
  while (!st.ready) { await new Promise((r) => setTimeout(r, 150)); st = await (await fetch(`api/status/${st.name}?c=iphone1&t=${st.target_s}`)).json(); }
  const url = `hls/${st.name}/index.m3u8?c=iphone1${q.get("start") === "0" ? "" : "&start=" + st.target_s}`;
  if (how === "native") { v.src = url; if (q.get("first") !== "0") v.play(); v.addEventListener("loadedmetadata", () => { if (Math.abs(v.currentTime - st.target_s) > 0.75) v.currentTime = st.target_s; v.play(); }, { once: true }); }
  else { await new Promise((r) => document.head.append(Object.assign(document.createElement("script"), { src: "static/hls.light.min.js", onload: r }))); say("hls.js " + Hls.version + " " + Hls.isSupported()); const h = new Hls({ startPosition: st.target_s }); h.on(Hls.Events.ERROR, (_, d) => say(`hls.js ${d.details} ${d.fatal}`)); h.on(Hls.Events.MANIFEST_PARSED, () => v.play()); h.loadSource(url); h.attachMedia(v); }
}
</script>"""


class Film(fb.Recording):
    """A counter with a tone, as the recorder sends it."""

    made: list | None = None

    def stream_from(self, t_s: float, keyframes_only: bool = False) -> bytes:
        return b"".join(d for k, d in enumerate(self.parts()[int(t_s) * fb.FPS : self.seconds * fb.FPS]) if not keyframes_only or k % fb.GOP_FRAMES == 0)

    def parts(self) -> list[bytes]:
        if Film.made is None:
            v = av.CodecContext.create("libx264", "w")
            v.width, v.height, v.pix_fmt, v.time_base, v.framerate = 896, 512, "yuv420p", Fraction(1, fb.FPS), Fraction(fb.FPS)
            v.options = {"preset": "ultrafast", "tune": "zerolatency", "g": str(fb.GOP_FRAMES), "keyint_min": str(fb.GOP_FRAMES), "sc_threshold": "0", "bf": "0"}
            a = av.CodecContext.create("aac", "w")
            a.sample_rate, a.layout, a.format, a.time_base = 16000, "mono", "fltp", Fraction(1, 16000)
            Film.made, n_a = [], 0
            for n in range(120 * fb.FPS):
                img = Image.new("RGB", (896, 512), (30, 50 + n % 60, 70))
                ImageDraw.Draw(img).text((60, 200), f"{n / fb.FPS:.1f} s", "white", font_size=90)
                f = av.VideoFrame.from_image(img)
                f.pts = n
                data, key = b"".join(bytes(p) for p in v.encode(f)), n % fb.GOP_FRAMES == 0
                extra = struct.pack("<II", int(self.start.timestamp()) + n // fb.FPS, 0) if key else b""
                part = fb.pad8((b"00dc" if key else b"01dc") + b"H264" + struct.pack("<IIII", len(data), len(extra), (fb.US_BASE + n * 100_000) % (1 << 32), 26) + extra + data)
                while n_a * 1024 / 16000 < (n + 1) / fb.FPS:
                    s = av.AudioFrame(format="fltp", layout="mono", samples=1024)
                    s.planes[0].update(struct.pack("<1024f", *(0.1 if (k // 20) % 2 else -0.1 for k in range(1024))))
                    s.sample_rate, s.pts = 16000, n_a * 1024
                    n_a += 1
                    for raw in (bytes(p) for p in a.encode(s)):
                        size = len(raw) + 7
                        adts = bytes([0xFF, 0xF1, 0x60, 0x40 | size >> 11, size >> 3 & 0xFF, (size & 7) << 5 | 0x1F, 0xFC]) + raw
                        part += fb.pad8(b"05wb" + struct.pack("<HH", size, size) + adts)
                Film.made.append(part)
        return Film.made


asked = 0.0


@web.middleware
async def tell(request: web.Request, handler):
    global asked
    t = time.monotonic()
    if request.path.endswith("/api/play"):
        asked = t
    try:
        r = await handler(request)
        status = r.status
        if status == 200 and ("/api/status/" in request.path and t - asked < TAKES_S or request.path.endswith("/api/play")):
            r = web.json_response({**json.loads(r.text), "ready": False})
    except BaseException as e:
        status = type(e).__name__
        raise
    finally:
        if any(p in request.path for p in ("/hls/", "/api/play", "/api/stop")):
            print(f"{t - T0:7.1f}   {request.method} {request.path.split('/')[-1]} {status} after {time.monotonic() - t:.2f} s {request.headers.get('Range', '')}", flush=True)
    return r


async def say(request: web.Request) -> web.Response:
    print(f"{time.monotonic() - T0:7.1f} {await request.text()}", flush=True)
    return web.Response()


FRAME = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><body style="margin:0"><script>
document.cookie = "ingress_session=1;path=/api/hassio_ingress/;SameSite=Strict"; window.tap = (what) => frames[0].tap(what);
document.body.append(Object.assign(document.createElement("iframe"), { src: "/api/hassio_ingress/x/iphone" + location.search, style: "border:0;width:100vw;height:100vh" }));</script>"""


@web.middleware
async def login(request: web.Request, handler):
    return await handler(request) if request.cookies.get("ingress_session") else web.Response(status=401)


async def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        async with rig.Rig(folder, Film) as r:
            size = len(b"".join(Film(rig.A_START.replace(tzinfo=rig.timezone.utc), 120).parts())) / 120
            r.bc.pace = r.bc.chunk / (size * 3)  # as fast as the recorder: about three times real time
            r.server.static = str(Path(__file__).parents[1] / "app" / "static")
            r.server.streams, r.server.controls = SimpleNamespace(names=set()), SimpleNamespace(state=_nothing)
            app, framed = r.server.app(), r.server.app()
            app.middlewares.insert(0, tell)
            framed.middlewares[:0] = [tell, login]
            for a in (app, framed):
                a.router.add_get("/iphone", lambda _: _answer(PAGE.replace("__AT__", json.dumps(AT))))
                a.router.add_post("/iphone/say", say)
                a.router.add_get("/iphone/old.js", lambda _: _answer(Path("old-view.js").read_text(encoding="utf-8"), "text/javascript"))
            app.router.add_get("/ha", lambda _: _answer(FRAME))
            app.add_subapp("/api/hassio_ingress/x", framed)
            runner = web.AppRunner(app)
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", PORT).start()
            print(f"http://127.0.0.1:{PORT}/iphone?how=page   ({size / 1000:.0f} kB for a second of video)", flush=True)
            await asyncio.Event().wait()


async def _nothing() -> dict:
    return {}


async def _answer(text: str, kind: str = "text/html") -> web.Response:
    return web.Response(text=text, content_type=kind, headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    asyncio.run(main())