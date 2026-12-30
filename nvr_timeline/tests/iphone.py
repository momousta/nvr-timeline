"""Plays recordings in the browser of an iPhone, which no other test has: python iphone.py serves the app in front of a made-up recorder whose
video is real, and /iphone?how=... is a page that tells here what the player did. .github/workflows/iphone.yaml opens it in Apple's simulator.

how=page   the app's own view, opened at a moment, as after a tap on an event (&q=main: High)
how=native the browser's own HLS player with the same address, and nothing of ours; how=mse: hls.js
/ha?how=app is that view in a frame, with a login cookie, as Home Assistant shows it. iphone.swift taps there: tap("open"), tap("High"), tap("picture"); tap("look") is none, tap("bare") only play().
"""

from __future__ import annotations

import asyncio
import json
import logging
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
AT = rig.ms(rig.A_START) + 1_501_300  # the moment that is opened

PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover"><body style="margin:0;background:#111;color:#fff;font:15px sans-serif"><nvr-cameras></nvr-cameras><p id=p style="position:fixed;bottom:0;z-index:99"></p><script type=module>
const q = new URLSearchParams(location.search), how = q.get("how"), T = Date.now(), AT = __AT__;
const cam = q.get("cam") || "ch7", ask = fetch; // (every button a camera can have)
window.fetch = async (u, o) => { const r = await ask(u, o); if (!String(u).includes("cameras.json")) return r; const d = await r.json(); for (const c of d.cameras) Object.assign(c, { talk: true, light: `nvr.light.${c.id}`, siren: `nvr.siren.${c.id}` }); return new Response(JSON.stringify(d), { headers: { "Content-Type": "application/json" } }); };
if (q.get("player")) localStorage.setItem("nvr-timeline.player", q.get("player")); else localStorage.removeItem("nvr-timeline.player");
const say = (what) => { fetch("iphone/say", { method: "POST", body: `${how}${q.get("q") || ""} ${((Date.now() - T) / 1000).toFixed(1)} ${what}` }); document.getElementById("p").textContent = what; };
addEventListener("error", (e) => say("ERROR " + e.message)); addEventListener("unhandledrejection", (e) => say("REJECTED " + (e.reason?.message || e.reason)));
const play = HTMLMediaElement.prototype.play;
HTMLMediaElement.prototype.play = function () { const p = play.call(this); if (this.matches(".rec")) p.then(() => say("play() ok"), (e) => say(`play() ${e.name}`)); return p; };
if (q.get("bug")) { // what iOS 27.1 and 27.2 do (hls.js #8177): a jump between play() and the first picture freezes a video until the next jump or start. (2: any first start does.)
  const P = HTMLMediaElement.prototype, at = Object.getOwnPropertyDescriptor(P, "currentTime"), begin = P.play, begins = new WeakSet(), frozen = new Set(), hit = new WeakSet();
  const freeze = (v) => { begins.delete(v); hit.add(v); frozen.add(v); v.playbackRate = 0; say("FROZEN, as iOS 27 does it"); }, thaw = (v) => frozen.delete(v) && (v.playbackRate = 1);
  P.play = function () { if (this.paused && !thaw(this) && !hit.has(this)) q.get("bug") === "2" ? freeze(this) : (begins.add(this), this.addEventListener("playing", () => setTimeout(() => begins.delete(this), 50), { once: true })); return begin.call(this); };
  Object.defineProperty(P, "currentTime", { ...at, set(t) { begins.has(this) ? freeze(this) : thaw(this); at.set.call(this, t); } });
}
const looks = (v) => `t ${v.currentTime.toFixed(2)} ready ${v.readyState} net ${v.networkState} ${v.paused ? "paused" : "runs"}${v.seeking ? " seeking" : ""} ${v.muted ? "muted" : "loud"} has ${[...Array(v.buffered.length).keys()].map((i) => v.buffered.start(i).toFixed(1) + "-" + v.buffered.end(i).toFixed(1)).join(",") || "nothing"}${v.error ? " error " + v.error.code + " " + v.error.message : ""}${how === "page" ? (v.matches(".show") ? " SHOWN" : " hidden") : ""}`;
const watch = (v) => { for (const n of ["loadstart", "loadedmetadata", "canplay", "playing", "waiting", "stalled", "error", "ended", "pause"]) v.addEventListener(n, () => say(n + " | " + looks(v))); let n = 0, was = 0; const i = setInterval(() => { n++; if (n % 5 === 0) say("... " + looks(v)); if (n === 20) { clearInterval(i); say("END " + (v.currentTime - was > 3 && !v.paused ? "PLAYS" : "DOES NOT PLAY") + ` | says "${all(".err").map((e) => e.textContent).join()}"`); } if (n === 14) was = v.currentTime; }, 1000); };
const MS = window.ManagedMediaSource || window.MediaSource;
say(`${navigator.userAgent.match(/OS [\\d_]+|Version.[\\d.]+/g)} | hls ${document.createElement("video").canPlayType("application/vnd.apple.mpegurl")} | ${window.ManagedMediaSource ? "ManagedMediaSource" : window.MediaSource ? "MediaSource" : "no MediaSource"} avc ${MS?.isTypeSupported('video/mp4; codecs="avc1.42c01f,mp4a.40.2"')} hvc ${MS?.isTypeSupported('video/mp4; codecs="hvc1.1.6.L150.B0"')}`);
const all = (sel, n = document.body) => [...(n.shadowRoot?.children || []), ...n.children].flatMap((c) => [...(c.matches(sel) ? [c] : []), ...all(sel, c)]);
const find = (n) => { for (const c of [...(n.shadowRoot?.children || []), ...n.children]) { if (c.matches("video.rec")) return c; const f = find(c); if (f) return f; } };
if (how === "app") {
  (await import(q.get("view") === "old" ? "./iphone/old.js" : "./static/view.js?v=1")).page(); await nvrTimeline.house().ready;
  if (q.get("link")) nvrTimeline.open(cam, { live: false, t: AT }); // from a message: no tap opened it
  if (q.get("ui")) window.homeCameras = { moment: { label: "Car event", run() {} } }; // (every button there can be)
  if (q.get("ui")) setInterval(() => all("hc-camera")[0]?._showUi(), 500); // its buttons stay up
  window.say = say; const middle = (n) => { const r = n.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; };
  const finger = q.get("finger") && ((...p) => webkit.messageHandlers.finger.postMessage(p)); // a real one: iphone.swift
  window.tap = (what) => {
    if (what === "open") nvrTimeline.open(cam, { live: false, t: AT });
    else if (what === "slide") { const track = all("hc-track").at(-1), [x, y] = middle(track); track.span = 600e3; const d = (window.slid = -(window.slid || 60)); finger(x, y, x + d, y, 0.6); } // to and fro, 90 s
    else if (what === "picture" && finger) finger(...middle(all(".layer")[0]));
    else if (what === "picture") for (const n of ["pointerdown", "pointerup", "click"]) all(".layer")[0].dispatchEvent(new PointerEvent(n, { bubbles: true, composed: true, isPrimary: true, pointerId: 1, clientX: 200, clientY: 200 }));
    else if (what === "bare") all("video.rec")[0].play(); // what stands still then, if nobody looks after it
    else if (what !== "look") { const b = all("button").find((b) => b.textContent.trim() === what || b.getAttribute("aria-label") === what); finger ? finger(...middle(b)) : b.click(); }
    setTimeout(async () => { const v = all("video.rec")[0], was = v?.currentTime; await new Promise((r) => setTimeout(r, 2500)); say(`${q.get("saving") === "true" ? "LOW POWER " : ""}${q.get("view") || "new"} ${cam}${q.get("player") ? " " + q.get("player") : ""}${q.get("link") ? " from a message" : ""}${finger ? " finger" : ""}, after ${what}: ${v && v.currentTime - was > 1 ? "PLAYS" : "DOES NOT PLAY"} | ${v && looks(v)}${v?.matches(".show") ? " SHOWN" : " hidden"} | says "${all(".err").map((e) => e.textContent).join()}"`); }, 6500);
  };
} else if (how === "trials") { // the same jump again and again, done in two ways: how often does the phone's own player stay in it?
  const v = Object.assign(document.createElement("video"), { muted: true, playsInline: true }); v.style.width = "100%"; document.body.prepend(v); window.tap = () => {};
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms)), once = (n, ms) => Promise.race([new Promise((r) => v.addEventListener(n, r, { once: true })), sleep(ms)]);
  const goes = async () => { await sleep(1200); const t = v.currentTime; await sleep(1300); return v.currentTime - t > 0.5 && !v.paused; };
  const count = async (name, n, one, anew) => { let ok = 0, stuck = ""; for (let i = 0; i < n; i++) { if (await one(i)) ok++; else { stuck ||= " | stuck: " + looks(v); await anew?.(); } } say(`TRIALS ${name}: ${ok} of ${n} play${stuck}`); };
  const film = (rest) => async (i) => { v.removeAttribute("src"); v.load(); v.src = "iphone/film.mp4?" + Math.random(); v.play().catch(() => {}); await once("loadedmetadata", 5000); if (rest) v.pause(); v.currentTime = 5 + i; if (rest) { await once("seeked", 1500); v.play().catch(() => {}); } return goes(); };
  await count("a video, jump while it starts", 8, film(false)); await count("a video, jump at rest, then play", 8, film(true));
  let st = await (await fetch("api/play", { method: "POST", body: JSON.stringify({ channel: 7, stream: "sub", time: AT, client: "iphone1" }) })).json();
  while (!st.ready) { await sleep(150); st = await (await fetch(`api/status/${st.name}?c=iphone1&t=${st.target_s}`)).json(); }
  const open = async () => { v.removeAttribute("src"); v.load(); v.src = `hls/${st.name}/index.m3u8?c=iphone1&start=${st.target_s}`; v.play().catch(() => {}); await once("playing", 15000); await sleep(5000); };
  const jump = (rest) => async (i) => { v.pause(); for (const d of [1, 2, 3, 4]) { v.currentTime = st.target_s + d + (i % 5) * 2; await sleep(40); } if (rest) await once("seeked", 1500); v.play().catch(() => {}); return goes(); };
  await open(); await count("a recording, play in the middle of a jump", 12, jump(false), open); await open(); await count("a recording, play after the jump", 12, jump(true), open);
  say("TRIALS done");
} else if (how === "page") {
  (await import("./static/view.js?v=1")).page();
  await nvrTimeline.house().ready; const opened = nvrTimeline.open(cam, { live: false, t: AT }); let v; while (!(v = find(document.body))) await new Promise((r) => setTimeout(r, 50));
  watch(v); await opened;
  if (q.get("q") === "main") setTimeout(() => all("button").find((b) => b.textContent.trim() === "High").click(), 5000);
} else {
  const v = Object.assign(document.createElement("video"), { className: "rec", muted: true, playsInline: true }); v.style.width = "100%"; document.body.prepend(v); watch(v);
  let st = await (await fetch("api/play", { method: "POST", body: JSON.stringify({ channel: 7, stream: q.get("q") || "sub", time: AT, client: "iphone1" }) })).json();
  while (!st.ready) { await new Promise((r) => setTimeout(r, 150)); st = await (await fetch(`api/status/${st.name}?c=iphone1&t=${st.target_s}`)).json(); }
  const url = `hls/${st.name}/index.m3u8?c=iphone1${q.get("start") === "0" ? "" : "&start=" + st.target_s}`;
  if (how === "native") { v.src = url; if (q.get("first") !== "0") v.play(); v.addEventListener("loadedmetadata", () => { if (Math.abs(v.currentTime - st.target_s) > 0.75) v.currentTime = st.target_s; v.play(); }, { once: true }); }
  else { await new Promise((r) => document.head.append(Object.assign(document.createElement("script"), { src: "static/hls.light.min.js", onload: r }))); say("hls.js " + Hls.version + " " + Hls.isSupported()); const h = new Hls({ startPosition: st.target_s }); h.on(Hls.Events.ERROR, (_, d) => say(`hls.js ${d.details} ${d.fatal}`)); h.on(Hls.Events.MANIFEST_PARSED, () => v.play()); h.loadSource(url); h.attachMedia(v); }
}
</script>"""


class Film(fb.Recording):
    """A counter with a tone, in what a Reolink sends: Low is H.264 High at level 5.1, High is H.265."""

    made: dict[tuple, list[bytes]] = {}
    LOOP_S = 20

    def __init__(self, start_utc, seconds: int, shape=(896, 512), codec: str = "H264", fps: int = 10, gop_s: int = 1) -> None:
        super().__init__(start_utc, seconds)
        self.shape, self.codec, self.fps, self.gop_s = shape, codec, fps, gop_s

    def begins(self, t_s: float) -> int:
        return -(-int(t_s) // self.gop_s) * self.gop_s

    def stream_from(self, t_s: float, keyframes_only: bool = False) -> bytes:
        loop, out = self.pictures(), []
        for n in range(self.begins(t_s) * self.fps, self.seconds * self.fps):
            key = n % (self.gop_s * self.fps) == 0
            if keyframes_only and not key:
                continue
            data, sound = loop[n % len(loop)]
            extra = struct.pack("<II", int(self.start.timestamp()) + n // self.fps, 0) if key else b""
            us = fb.US_BASE + n * 1_000_000 // self.fps + (n % 3) * 1500  # (a real one's clock is never even)
            out.append(fb.pad8((b"00dc" if key else b"01dc") + self.codec.encode() + struct.pack("<IIII", len(data), len(extra), us % (1 << 32), 26) + extra + data))
            out.append(sound)
        return b"".join(out)

    def pictures(self) -> list[tuple[bytes, bytes]]:
        """[(a frame, the sound that comes with it)] of LOOP_S seconds."""
        kind = (self.shape, self.codec, self.fps, self.gop_s)
        if kind in Film.made:
            return Film.made[kind]
        (w, h), every = self.shape, self.gop_s * self.fps
        v = av.CodecContext.create("libx264" if self.codec == "H264" else "libx265", "w")
        v.width, v.height, v.pix_fmt, v.time_base, v.framerate = w, h, "yuv420p", Fraction(1, self.fps), Fraction(self.fps)
        v.options = ({"preset": "veryfast", "profile": "high", "level": "5.1", "tune": "zerolatency", "crf": "20", "g": str(every), "keyint_min": str(every), "sc_threshold": "0", "bf": "0"} if self.codec == "H264"
                     else {"preset": "ultrafast", "tune": "zerolatency", "x265-params": f"keyint={every}:min-keyint={every}:scenecut=0:bframes=0:repeat-headers=1:level-idc=5.0:log-level=none"})  # fmt: skip
        a = av.CodecContext.create("aac", "w")
        a.sample_rate, a.layout, a.format, a.time_base = 16000, "mono", "fltp", Fraction(1, 16000)
        out, n_a = [], 0
        for n in range(self.LOOP_S * self.fps):
            img = Image.new("RGB", (w, h), (30, 50 + n % 60, 70))
            d = ImageDraw.Draw(img)
            d.rectangle((0, 0, w - 1, h - 1), outline="red", width=6)  # its edges have to be on the screen
            d.text((w // 2, h // 2), f"{n / self.fps:.1f} s", "white", font_size=h // 6, anchor="mm")
            for at, anchor in (((14, 10), "la"), ((w - 14, h - 14), "rs")):
                d.text(at, "corner", "yellow", font_size=h // 12, anchor=anchor)
            f = av.VideoFrame.from_image(img)
            f.pts = n
            data, sound = b"".join(bytes(p) for p in v.encode(f)), b""
            while n_a * 1024 / 16000 < (n + 1) / self.fps:
                s = av.AudioFrame(format="fltp", layout="mono", samples=1024)
                s.planes[0].update(struct.pack("<1024f", *(0.1 if (k // 20) % 2 else -0.1 for k in range(1024))))
                s.sample_rate, s.pts = 16000, n_a * 1024
                n_a += 1
                for raw in (bytes(p) for p in a.encode(s)):
                    size = len(raw) + 7
                    adts = bytes([0xFF, 0xF1, 0x60, 0x40 | size >> 11, size >> 3 & 0xFF, (size & 7) << 5 | 0x1F, 0xFC]) + raw
                    sound += fb.pad8(b"05wb" + struct.pack("<HH", size, size) + adts)
            out.append((data, sound))
        Film.made[kind] = out
        return out


def film(path: str) -> None:
    """Such a counter as a plain video, as the app makes them of a doorbell's events."""
    with av.open(path, "w", format="mp4", options={"movflags": "+faststart"}) as out:
        v, a = out.add_stream("libx264", rate=10), out.add_stream("aac", rate=16000, layout="mono")
        v.width, v.height, v.pix_fmt, v.options = 896, 512, "yuv420p", {"preset": "veryfast", "g": "20"}
        for n in range(300):
            img = Image.new("RGB", (896, 512), (90, 50 + n % 60, 40))
            ImageDraw.Draw(img).text((448, 256), f"{n / 10:.1f} s", "white", font_size=90, anchor="mm")
            out.mux(v.encode(av.VideoFrame.from_image(img)))
            s = av.AudioFrame(format="fltp", layout="mono", samples=1600)
            s.planes[0].update(struct.pack("<1600f", *(0.1 if (k // 20) % 2 else -0.1 for k in range(1600))))
            s.sample_rate, s.pts, s.time_base = 16000, n * 1600, Fraction(1, 16000)
            out.mux(a.encode(s))
        out.mux(v.encode() + a.encode())

WIDE, PLAIN = (1536, 576), (896, 512)
CAMERAS = {6: WIDE, 7: PLAIN}


class Stand(rig.Rig):
    """The rig with two such cameras, half an hour of each, as a Reolink recorder keeps them."""

    def __init__(self, folder) -> None:
        super().__init__(folder)
        self.what = [(rig.A_START, 1800, c, s) for c in CAMERAS for s in ("sub", "main")]
        self.http = rig.fakes.FakeNvr([rig.listed(*w) for w in self.what])
        films = {rig.name(d, c, s): Film(d.replace(tzinfo=rig.timezone.utc), n, CAMERAS[c], *(("H264", 10 if c == 7 else 20) if s == "sub" else ("H265", 20, 2))) for d, n, c, s in self.what}
        for f in films.values():
            f.pictures()  # (now: it takes a while, and nothing else runs meanwhile)
        self.bc = fb.FakeBaichuan(films, rig.fakes.USERNAME, rig.fakes.PASSWORD)
        self.film = next(iter(films.values()))


asked = 0.0


@web.middleware
async def tell(request: web.Request, handler):
    global asked
    t = time.monotonic()
    if request.path.endswith("/api/play"):
        asked = t
        d = await request.json()
        print(f"{t - T0:7.1f}   asked for {d['stream']} of {d['channel']} at {(d['time'] - AT) / 1000:+.1f} s", flush=True)
    try:
        r = await handler(request)
        status = r.status
        if status == 200 and ("/api/status/" in request.path and t - asked < TAKES_S or request.path.endswith("/api/play")):
            r = web.json_response({**json.loads(r.text), "ready": False})
    except BaseException as e:
        status = type(e).__name__
        raise
    finally:
        if any(p in request.path for p in ("/hls/", "/api/play", "/api/stop", "/api/trouble")):
            print(f"{t - T0:7.1f}   {request.method} {request.path.split('/')[-1]} {status} after {time.monotonic() - t:.2f} s {request.headers.get('Range', '')}", flush=True)
    return r


async def say(request: web.Request) -> web.Response:
    print(f"{time.monotonic() - T0:7.1f} {await request.text()}", flush=True)
    return web.Response()


FRAME = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover"><body style="margin:0"><script>
document.cookie = "ingress_session=1;path=/api/hassio_ingress/;SameSite=Strict"; window.tap = (what) => frames[0].tap(what);
document.body.append(Object.assign(document.createElement("iframe"), { src: "/api/hassio_ingress/x/iphone" + location.search, style: "border:0;width:100vw;height:100vh" }));</script>"""


@web.middleware
async def login(request: web.Request, handler):
    return await handler(request) if request.cookies.get("ingress_session") else web.Response(status=401)


async def main() -> None:
    logging.basicConfig(format="          %(message)s")
    logging.getLogger("nvr_timeline.server").setLevel(logging.INFO)
    with tempfile.TemporaryDirectory() as folder:
        film(f"{folder}/film.mp4")
        async with Stand(folder) as r:
            size = sum(len(p) + len(a) for p, a in r.film.pictures()) / Film.LOOP_S
            r.server.cameras = [rig.Camera(f"ch{c}", c, name, True, CAMERAS[c], (3840, 2160), "", "", **more) for c, name, more in ((6, "Wide", dict(talk=True, light=True, siren=True, detects=("person",))), (7, "Plain", {}))]
            r.bc.pace = r.bc.chunk / (size * 3)  # as fast as the recorder: about three times real time
            r.server.static = str(Path(__file__).parents[1] / "app" / "static")
            r.server.streams, r.server.controls = SimpleNamespace(names=set()), SimpleNamespace(state=_switches)
            app, framed = r.server.app(), r.server.app()
            app.middlewares.insert(0, tell)
            framed.middlewares[:0] = [tell, login]
            for a in (app, framed):
                a.router.add_get("/iphone", lambda _: _answer(PAGE.replace("__AT__", json.dumps(AT))))
                a.router.add_post("/iphone/say", say)
                a.router.add_get("/iphone/film.mp4", lambda _: _file(f"{folder}/film.mp4"))
                a.router.add_get("/iphone/old.js", lambda _: _answer(Path("old-view.js").read_text(encoding="utf-8"), "text/javascript"))
            app.router.add_get("/ha", lambda _: _answer(FRAME))
            app.add_subapp("/api/hassio_ingress/x", framed)
            runner = web.AppRunner(app)
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", PORT).start()
            print(f"http://127.0.0.1:{PORT}/iphone?how=page   ({size / 1000:.0f} kB for a second of video)", flush=True)
            await asyncio.Event().wait()


async def _switches() -> dict:
    return {"nvr.light.ch6": "on", "nvr.siren.ch6": "off"}


async def _file(path: str) -> web.FileResponse:
    return web.FileResponse(path)


async def _answer(text: str, kind: str = "text/html") -> web.Response:
    return web.Response(text=text, content_type=kind, headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    asyncio.run(main())