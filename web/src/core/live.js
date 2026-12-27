/**
 * One camera's live stream from go2rtc into a <video>, over one websocket: pieces of MP4 (MSE), about a second behind.
 *
 * The add-on reads every camera's Low stream all the time (for the time track), so a picture comes within about a second and
 * no page adds a connection to the recorder. A lost stream comes back by itself while it is wanted.
 */
import { wsUrl } from "./ha.js";

const CODECS = ["avc1.640029", "avc1.64002A", "avc1.640033", "hvc1.1.6.L153.B0", "mp4a.40.2", "mp4a.40.5", "flac", "opus"];
const ALT_MS = 11_000;
const STALL_MS = 9000; // no new picture for this long: start again
const RETRY_MS = [500, 1500, 3000, 6000, 10000];
const BUFFER_S = 15;

export class Live {
  /** onState(state): "connecting" | "playing" | "waiting" (lost, coming back) | "idle". */
  constructor(video, { onState = () => {} } = {}) {
    this.video = video;
    this.onState = onState;
    this.state = "idle";
    this.stream = "";
    this._run = 0;
    this._tries = 0;
    this._came = false; // this connection has brought a picture
    for (const n of ["playing", "loadeddata"]) video.addEventListener(n, () => this._playing());
  }

  /**
   * `alt`: another stream of the same camera, for a device that shows nothing of the first (High is often H.265).
   * `silent`: the picture only, for a tile, which nobody can hear: a good third fewer messages.
   */
  open(stream, { alt = "", silent = false } = {}) {
    if (this.wanted === stream && this.state !== "idle") return;
    this.close(false);
    this.stream = this.wanted = stream;
    this._alt = alt;
    this._silent = silent;
    this._tries = 0;
    this._start();
  }

  close(idle = true) {
    this._run++;
    this.stream = this.wanted = "";
    clearTimeout(this._retry);
    clearInterval(this._watch);
    this._drop();
    if (idle) this._set("idle");
  }

  _set(state) {
    if (state === this.state) return;
    this.state = state;
    this.onState(state);
  }

  _drop() {
    clearTimeout(this._altTimer);
    this._ws?.close();
    this._ws = null;
    this._append = this._onMse = null;
    const v = this.video;
    v.playbackRate = 1;
    if (v.srcObject) v.srcObject = null;
    if (v.getAttribute("src")) {
      v.removeAttribute("src");
      v.load();
    }
    this._came = false;
  }

  /** This device shows nothing of this stream: go on with the camera's other one. False: there is none. */
  _other() {
    if (!this._alt) return false;
    this.stream = this._alt;
    this._alt = "";
    this._drop();
    this._start();
    return true;
  }

  _again() {
    if (!this.stream) return;
    // A picture this device only claims to be able to decode, or two failures in a row: the other stream.
    if ((this.video.error || this._tries >= 2) && this._other()) return;
    this._run++;
    clearInterval(this._watch);
    this._drop();
    this._set("waiting");
    const ms = RETRY_MS[Math.min(this._tries++, RETRY_MS.length - 1)];
    clearTimeout(this._retry);
    this._retry = setTimeout(() => this._start(), ms);
  }

  _start() {
    const run = ++this._run;
    const alive = () => run === this._run;
    if (this.state !== "waiting") this._set("connecting");
    this.startedAt = performance.now();
    this._connect(alive);
    clearInterval(this._watch);
    let last = -1;
    let since = performance.now();
    this._watch = setInterval(async () => {
      if (!alive()) return;
      const n = document.hidden ? NaN : await this._progress();
      if (!alive()) return;
      const still = performance.now() - since;
      if (n !== last) {
        last = n;
        since = performance.now();
      } else if (still > STALL_MS && (!this.video.paused || (still > 2 * STALL_MS && !this._came))) this._again();
    }, 1000);
  }

  _progress() {
    return this.video.currentTime;
  }

  _connect(alive) {
    const ws = new WebSocket(wsUrl(`api/live?src=${encodeURIComponent(this.stream)}`));
    ws.binaryType = "arraybuffer";
    this._ws = ws;
    ws.onopen = () => {
      if (!alive()) return;
      if (this._alt) this._altTimer = setTimeout(() => alive() && this.state !== "playing" && this._other(), ALT_MS);
      this._open(ws, alive);
    };
    ws.onmessage = ({ data }) => {
      if (!alive()) return;
      if (typeof data !== "string") {
        this._append?.(data);
        return;
      }
      const m = JSON.parse(data);
      if (m.type === "mse") this._onMse?.(m.value);
      else if (m.type === "error" && !this._came) this._again();
    };
    ws.onclose = () => alive() && this._again();
  }

  _open(ws, alive) {
    const MS = window.ManagedMediaSource || window.MediaSource;
    if (!MS) return;
    const source = new MS();
    const v = this.video;
    let buffer = null;
    const waiting = [];
    this._append = (data) => {
      if (!buffer || buffer.updating || waiting.length) {
        waiting.push(data);
        if (waiting.length > 400) this._again();
      } else push(data);
    };
    const push = (data) => {
      try {
        buffer.appendBuffer(data);
      } catch (e) {
        if (e.name !== "QuotaExceededError") this._again();
      }
    };
    this._onMse = (mime) => {
      if (!alive() || source.readyState !== "open") return;
      if (!/avc1|hvc1|hev1/.test(mime)) { // only the sound: no picture this device could show
        if (!this._other()) this._again();
        return;
      }
      try {
        buffer = source.addSourceBuffer(mime);
      } catch {
        this._again();
        return;
      }
      buffer.mode = "segments";
      buffer.addEventListener("updateend", () => {
        // The event of the last piece may come when the next one is being taken in already: that one has its own.
        if (!alive() || !this._append || buffer.updating) return;
        if (waiting.length) {
          push(waiting.shift());
          return;
        }
        const b = v.buffered;
        if (!b.length) return;
        const end = b.end(b.length - 1);
        if (end - b.start(0) > BUFFER_S * 2 && !buffer.updating) buffer.remove(0, end - BUFFER_S);
        if (v.currentTime < b.start(b.length - 1) || end - v.currentTime > 3) v.currentTime = Math.max(b.start(b.length - 1), end - 0.4);
        else v.playbackRate = end - v.currentTime > 1 ? 1.1 : 1; // catch up gently
      });
    };
    source.addEventListener("sourceopen", () => {
      URL.revokeObjectURL(v.src);
      const codecs = CODECS.filter((c) => !(this._silent && !/avc1|hvc1/.test(c)) && MS.isTypeSupported(`video/mp4; codecs="${c}"`)).join();
      if (ws.readyState === 1) ws.send(JSON.stringify({ type: "mse", value: codecs }));
    }, { once: true });
    if (window.ManagedMediaSource) {
      v.disableRemotePlayback = true;
      v.srcObject = source;
    } else {
      v.srcObject = null;
      v.src = URL.createObjectURL(source);
    }
    this._play();
  }

  /** Plays; when the browser refuses sound without a tap, plays muted and says so (`blocked`). */
  _play() {
    const v = this.video;
    this.blocked = false;
    v.play().catch((e) => {
      if (e?.name !== "NotAllowedError" || v.muted) return;
      v.muted = true;
      this.blocked = true;
      v.play().catch(() => {});
      this.onState(this.state);
    });
  }

  _playing() {
    if (!this.stream || (!this.video.srcObject && !this.video.src)) return;
    this._came = true;
    this._tries = 0;
    if (this.state !== "playing") this.firstMs = Math.round(performance.now() - this.startedAt);
    this._set("playing");
  }
}
