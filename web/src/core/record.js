/**
 * The recorder's recording from a moment into a <video>, through the add-on (HLS, the browser's own or hls.js). It
 * goes on into the next recording at the end of a file. Pictures and parts of recordings (cut.js) are saved to the phone by
 * the add-on, which names and dates them. Low ("sub") plays everywhere; High ("main") is HEVC and needs a device that
 * decodes it.
 */
import { VIEW, nvrBase, request, sleep } from "./ha.js";
import { justUnlocked, start } from "./unlock.js";
import { HLS_JS_PATH, NvrError, clockAt, codecSupported, messageOf, newClientId, nextFileTime, playbackModes } from "./nvr-api.ts";

const POLL_MS = 150;
const KEEPALIVE_MS = 15_000;
const LOOK_MS = 2000;
const STUCK = 3; // looks in a row without a move, though there is something to play
const NOTHING = 10; // ... and without anything
const BEGINS = ["loadeddata", "canplay", "seeked"];
const PLAYER = "nvr-timeline.player"; // what played last on this device
const LIVE_EDGE_MS = 20_000; // the recorder has nothing newer than this
const AWAY = "The app isn't answering. Is it running?";
let hlsLoading = null;
let told = false; // that one plays, once for a page

const kept = (key) => {
  try {
    return localStorage.getItem(key) || "";
  } catch {
    return "";
  }
};
const keep = (key, value) => {
  try {
    if (kept(key) !== value) localStorage.setItem(key, value);
  } catch {
    // a browser that keeps nothing
  }
};

const drawn = (v) => v.getVideoPlaybackQuality?.().totalVideoFrames || 0;
const inSight = (v) => {
  const r = v.getBoundingClientRect();
  return v.classList.contains("show") && r.bottom > 0 && r.top < innerHeight;
};

function loadHls(base) {
  if (window.Hls) return Promise.resolve(window.Hls);
  hlsLoading ||= new Promise((resolve, reject) => {
    const s = document.createElement("script");
    const amd = window.define?.amd ? window.define : null; // an AMD loader would take the build for itself
    if (amd) window.define = undefined;
    const done = (fn) => () => {
      if (amd) window.define = amd;
      fn();
    };
    s.src = base + HLS_JS_PATH;
    s.onload = done(() => (window.Hls ? resolve(window.Hls) : reject(new NvrError("playback", "The video player didn't load."))));
    s.onerror = done(() => {
      hlsLoading = null;
      s.remove();
      reject(new NvrError("addon", AWAY));
    });
    document.head.appendChild(s);
  });
  return hlsLoading;
}

/** One request to the add-on. */
export async function nvrCall(hass, path, { body, blob } = {}) {
  let r;
  try {
    r = await request(path, {
      method: body || blob ? "POST" : "GET",
      headers: body ? { "Content-Type": "application/json" } : blob ? { "Content-Type": blob.type || "image/jpeg" } : undefined,
      body: body ? JSON.stringify(body) : blob,
      cache: "no-store",
    });
  } catch {
    throw new NvrError("network", "Can't reach Home Assistant.");
  }
  const data = await r.json().catch(() => null);
  if (r.ok) return data;
  if (data?.error === "no_recording") throw new NvrError("no_recording", "There is no recording of this moment.");
  if (data?.error === "nvr") throw new NvrError("nvr", `The recorder: ${data.message}`);
  throw new NvrError(data?.error === "gone" ? "gone" : "addon", data?.message || AWAY);
}

export class Recording {
  /** onChange(): `state` changed: idle, starting, playing, paused, error (`error`: { code, message }). */
  constructor(video, onChange = () => {}) {
    this.video = video;
    this.onChange = onChange;
    this.state = "idle";
    this.error = null;
    this.status = null;
    this.quality = "sub";
    this._run = 0;
    const on = (n, fn) => video.addEventListener(n, () => this.status && fn());
    on("playing", () => this._there() && this._set("playing"));
    on("pause", () => video.paused && !video.ended && this.state !== "error" && this._set("paused"));
    on("ended", () => this._start(nextFileTime(this.status)));
    on("error", () => video.getAttribute("src") && this.state !== "error" && !this._hls && this._stuck("an error"));
    on("timeupdate", () => this.state === "starting" && !video.paused && !video.seeking && video.currentTime > 0 && this._there() && this._set("playing"));
    on("seeked", () => this._want !== undefined && Math.abs(video.currentTime - this._want) > 0.02 && (video.currentTime = this._want));
  }

  _set(state) {
    if (this.state === state) return;
    this.state = state;
    this.onChange();
  }

  /** The moment on screen (ms). */
  clock() {
    return this.status && this.state !== "starting" ? clockAt(this.status, this.video.currentTime) : this.target;
  }

  /** Play from a moment. Within the recording that is playing, only a jump. */
  play(hass, camera, ms, quality = "sub") {
    this.hass = hass;
    this._tries = 0;
    this._resting = false;
    this._want = undefined;
    this._held = false;
    ms = Math.min(ms, Date.now() - LIVE_EDGE_MS);
    const st = this.status;
    if (st && this.camera?.id === camera.id && this.quality === quality && (["playing", "paused"].includes(this.state) || (this.state === "starting" && this.video.readyState))
        && ms >= st.file_start_ms && ms < st.file_end_ms - 2000) {
      this.target = ms;
      if (!this._loaded(ms)) this._set("starting"); // the old place's picture is not this moment's
      this._from = undefined;
      this._still = 0;
      this.video.currentTime = (ms - st.file_start_ms) / 1000;
      this._play();
      return;
    }
    this.camera = camera;
    this.quality = quality;
    this._start(ms);
  }

  _loaded(ms) {
    const at = (ms - this.status.file_start_ms) / 1000;
    const { buffered } = this.video;
    for (let i = 0; i < buffered.length; i++) if (at >= buffered.start(i) && at <= buffered.end(i) - 0.05) return true;
    return false;
  }

  /** Stop on a moment's own frame, where it is loaded already: true, or false. */
  show(ms) {
    const v = this.video;
    this._held = true; // also when it is still starting: until play() it doesn't begin
    if (!v.paused) v.pause();
    if (!this.status || !["playing", "paused"].includes(this.state) || !this._loaded(ms)) return false;
    this._want = (ms - this.status.file_start_ms) / 1000;
    if (!v.seeking) v.currentTime = this._want; // one at a time ("seeked" goes on to the newest), or none would ever be drawn
    return true;
  }

  stop() {
    this._run++;
    this._teardown();
    this.error = null;
    this._set("idle");
  }

  toggle() {
    this._held = false;
    if (justUnlocked(this.video)) return;
    this._resting = !this.video.paused;
    if (this.video.paused) this._play();
    else this.video.pause();
  }

  _start(ms) {
    const run = ++this._run;
    this._teardown();
    this._client = newClientId(); // a new viewer for the add-on: the last one's goodbye may arrive after this one's hello
    this.target = ms;
    this.error = null;
    this.state = "starting";
    this.onChange();
    this._go(run, ms).catch((err) => {
      if (run !== this._run) return;
      const code = err instanceof NvrError ? err.code : "playback";
      this._fail(code, code === "no_recording" && ms > Date.now() - 5 * 60e3 ? "This moment hasn't been stored yet." : messageOf(err));
    });
  }

  _fail(code, message) {
    this._teardown();
    this.error = { code, message };
    this.state = "error";
    this.onChange();
  }

  async _go(run, ms) {
    const alive = () => run === this._run;
    const client = this._client;
    let st = await nvrCall(this.hass, "api/play", { body: { channel: this.camera.nvr ?? this.camera.id, stream: this.quality, time: Math.round(ms), client } });
    if (!alive()) return this._stopRemote(st.name, client);
    this._name = st.name;
    while (!st.ready) {
      if (st.state === "error") throw new NvrError("nvr", st.error || "The recorder didn't send it.");
      if (st.state === "cancelled") throw new NvrError("gone", "The recording was stopped.");
      this._modes(st);
      await sleep(POLL_MS);
      if (!alive()) return;
      st = await nvrCall(this.hass, `api/status/${st.name}?c=${client}&t=${st.target_s ?? 0}`);
      if (!alive()) return;
    }
    const modes = this._modes(st);
    const mode = (this._mode = [...modes, modes[0]][this._tries]);
    const base = await nvrBase(this.hass);
    const target = st.target_s ?? 0;
    const url = `${base}hls/${st.name}/index.m3u8?c=${client}&start=${target.toFixed(3)}`;
    const v = this.video;
    if (mode === "native") {
      this.status = st;
      v.src = url;
      this._from = target;
      this._play(); // at once: a phone that wants a tap may not even begin to load without one
    } else {
      const Hls = await loadHls(base);
      if (!alive()) return;
      const hls = new Hls({
        startPosition: target, ...(window.ManagedMediaSource ? { maxBufferLength: 15, maxMaxBufferLength: 30, backBufferLength: 15 } : { maxBufferLength: 30, maxMaxBufferLength: 60, backBufferLength: 60 }),
        fragLoadPolicy: { default: { maxTimeToFirstByteMs: 15_000, maxLoadTimeMs: 40_000,
          timeoutRetry: { maxNumRetry: 3, retryDelayMs: 0, maxRetryDelayMs: 0 },
          errorRetry: { maxNumRetry: 6, retryDelayMs: 500, maxRetryDelayMs: 4000 } } },
      });
      this._hls = hls;
      this.status = st;
      // First the jump to the moment, then play(): the other way round iOS 27 freezes it (unlock.js).
      const begin = () => {
        const waits = alive() && v.paused && this.state === "starting";
        if (waits && (v.seeking || v.readyState < 2 || Math.abs(v.currentTime - target) > 0.3)) return;
        for (const n of BEGINS) v.removeEventListener(n, begin);
        if (waits) this._play();
      };
      for (const n of BEGINS) v.addEventListener(n, begin);
      hls.on(Hls.Events.ERROR, (_e, d) => {
        if (!d?.fatal || !alive()) return;
        if (d.type === Hls.ErrorTypes.MEDIA_ERROR && !this._recovered) {
          this._recovered = true;
          hls.recoverMediaError();
        } else if (d.type === Hls.ErrorTypes.NETWORK_ERROR) this._fail("playback", "Lost the connection to the recording.");
        else this._stuck(`hls.js: ${d.details} ${d.error?.message || ""}`);
      });
      hls.loadSource(url);
      hls.attachMedia(v);
    }
    this._at = undefined;
    this._still = this._blind = this._drawn = 0;
    this._moves = false;
    this._since = performance.now();
    this._watch = setInterval(() => this._look(), LOOK_MS);
    this._alive = setInterval(() => {
      nvrCall(this.hass, `api/status/${st.name}?c=${client}`).then((s) => alive() && (this.status = { ...this.status, ...s, file_end_ms: st.file_end_ms })).catch(() => {}); // (its end as it is in our playlist: somebody else's may be longer)
    }, KEEPALIVE_MS);
  }

  /** Every other second: does it move? A phone's player can say that it plays and stand still, or run and draw nothing. */
  _look() {
    const v = this.video;
    const at = v.currentTime;
    const ran = at > this._at + 0.5 && !v.seeking; // (more than a push: unlock.js)
    this._at = at;
    if (v.ended || document.hidden || this._held || this._resting || v.refused || (v.paused && this.state === "paused")) this._still = this._blind = 0;
    else if (!ran) {
      if (v.paused && v.buffered.length) this._play(); // (it never came to where it was to begin: a hole there)
      if (++this._still >= (this._ahead(at) ? STUCK : NOTHING)) this._stuck("it stands still");
    } else {
      this._still = 0;
      const n = this._mode === "native" ? 0 : drawn(v); // (Apple's own player hardly counts)
      const drew = !n || n !== this._drawn;
      this._drawn = n;
      if (drew) {
        this._blind = 0;
        if (!this._moves) this._works();
      } else if (++this._blind === STUCK) {
        const why = "its time runs, its picture doesn't";
        if (inSight(v) && this._tries < this._modes(this.status).length) this._stuck(why);
        else if (inSight(v) || !v.classList.contains("show")) this._tell(why); // (after all the others: rather this one than none)
      }
    }
  }

  /** The browser's own player begins at the moment by itself (the playlist says where). One that doesn't is sent there once it plays. */
  _there() {
    const from = this._from;
    this._from = undefined;
    const at = this.video.currentTime;
    if (from === undefined || (at > from - 0.75 && at < from + 5)) return true;
    this.video.currentTime = from;
    return false;
  }
  /** There is more than a second to play, here or right behind a hole. */
  _ahead(at) {
    const { buffered } = this.video;
    for (let i = 0; i < buffered.length; i++) if (buffered.start(i) < at + 4 && buffered.end(i) > at + 1) return true;
    return false;
  }

  _works() {
    this._moves = true;
    if (this._tries || !told) this._tell("it plays", true);
    told = true;
    this._tries = 0;
    // Apple's own, where ours failed: the second time in a row it comes first from then on.
    keep(PLAYER, this._mode === "native" && !kept(PLAYER).startsWith("native") ? "native?" : this._mode);
  }

  /** The other way to play has its turn, then this one once more. */
  _stuck(why) {
    this._tell(why);
    const more = this.status && this._tries < this._modes(this.status).length;
    this._tries++;
    if (more) this._start(this._moves ? this.clock() : this.target);
    else this._fail("playback", "The recording doesn't play on this device. The app's log says more.");
  }

  /** For the app's log: nobody can look into somebody's phone. */
  _tell(what, fine = false) {
    const v = this.video;
    const st = this.status || {};
    const has = Array.from({ length: v.buffered.length }, (_, i) => `${v.buffered.start(i).toFixed(1)}-${v.buffered.end(i).toFixed(1)}`).join(" ") || "nothing";
    const text = `${what} ${((performance.now() - this._since) / 1000).toFixed()} s after its start | ${this._mode} ${st.stream} ${st.codecs} ${st.width}x${st.height} | wants ${((this.target - st.file_start_ms) / 1000).toFixed(2)} is at ${v.currentTime.toFixed(2)} has ${has}`
      + ` | ready ${v.readyState} net ${v.networkState}${v.paused ? " paused" : ""}${v.seeking ? " seeking" : ""}${v.muted ? "" : " with sound"}${v.classList.contains("show") ? "" : " hidden"}${v.pushed ? ` pushed ${v.pushed}x` : ""} ${this.state}, ${drawn(v)} pictures`
      + `${v.error ? ` error ${v.error.code} ${v.error.message}` : ""} | ${navigator.userAgent}`;
    nvrCall(this.hass, "api/trouble", { body: { text, fine, view: VIEW } }).catch(() => {});
  }

  /** The ways to play it here, the best first. */
  _modes(st) {
    const MS = window.ManagedMediaSource || window.MediaSource;
    const can = playbackModes({ nativeHls: !!this.video.canPlayType("application/vnd.apple.mpegurl"), mse: !!MS }, kept(PLAYER));
    if (!can.length) throw new NvrError("browser", "This browser can't play the recordings.");
    const plays = can.filter((mode) => !st.codecs || codecSupported(st.codecs, mode, { mse: (t) => MS.isTypeSupported(t), native: (t) => this.video.canPlayType(t) }));
    if (!plays.length) throw new NvrError("codec", st.stream === "main" ? "This device can't play the High recording. Low works everywhere." : "This device can't play this recording.");
    return plays;
  }

  _play() {
    if (this._held) return;
    const run = this._run;
    start(this.video, { wants: () => run === this._run && !this._held && !this._resting, muted: () => this.onChange(), refused: () => (this.state === "paused" ? this.onChange() : this._set("paused")), again: () => this._start(this.target) });
  }

  _stopRemote(name, client) {
    nvrBase(this.hass).then((base) => fetch(`${base}api/stop/${name}?c=${client}`, { method: "POST", credentials: "same-origin", keepalive: true })).catch(() => {});
  }

  _teardown() {
    clearInterval(this._alive);
    clearInterval(this._watch);
    this._hls?.destroy();
    this._hls = null;
    this._recovered = false;
    this._from = undefined;
    this.status = null;
    const v = this.video;
    if (v.getAttribute("src") || v.firstElementChild) {
      v.removeAttribute("src");
      v.replaceChildren();
      v.load();
    }
    if (this._name) this._stopRemote(this._name, this._client);
    this._name = "";
  }
}

/** A download. The click doesn't bubble, so Home Assistant's link handling never takes it for a page. */
export function download(url, file) {
  const a = document.createElement("a");
  a.href = url;
  a.download = file || "";
  a.style.display = "none";
  document.body.appendChild(a);
  a.dispatchEvent(new MouseEvent("click"));
  a.remove();
}

/** Save a picture (canvas) to the phone, named by camera and moment. Through the add-on, whose downloads the app keeps. */
export async function savePicture(hass, camera, canvas, ms) {
  const blob = await new Promise((r) => canvas.toBlob(r, "image/jpeg", 0.92));
  if (!blob) throw new Error("This device didn't hand over the picture.");
  const q = new URLSearchParams({ channel: String(camera.nvr ?? 0), time: String(Math.round(ms)), title: camera.name });
  try {
    const out = await nvrCall(hass, `api/save?${q}`, { blob });
    download(`${await nvrBase(hass)}${out.url}`, out.file);
    return out.file;
  } catch {
    const url = URL.createObjectURL(blob);
    const d = new Date(ms);
    const p = (n) => String(n).padStart(2, "0");
    const file = `${camera.name} ${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}.${p(d.getMinutes())}.${p(d.getSeconds())}.jpg`;
    download(url, file);
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
    return file;
  }
}
