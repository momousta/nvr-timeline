/**
 * One camera's live stream from go2rtc into a <video>, over one websocket: pieces of MP4 (MSE), about a second behind. From a go2rtc
 * of the user's own it comes over WebRTC (`rtc`), without that delay; if no picture has come so within a moment (a network that blocks
 * it, a codec the browser won't take), the same socket carries the pieces instead.
 *
 * The add-on reads every camera's Low stream all the time (for the time track), so a picture comes within about a second and
 * no page adds a connection to the recorder. A lost stream comes back by itself while it is wanted.
 *
 * Over WebRTC the sound's track is part of the stream only while somebody wants to hear it (`setSound`). Android decides when a sound
 * begins whether it is a call's or the media's, and a silent one would have begun, as the media's, before the talk.
 */
import { sleep, wsUrl } from "./ha.js";

export const RTC = { bundlePolicy: "max-bundle", iceServers: [{ urls: ["stun:stun.cloudflare.com:3478", "stun:stun.l.google.com:19302"] }] };
const CODECS = ["avc1.640029", "avc1.64002A", "avc1.640033", "hvc1.1.6.L153.B0", "mp4a.40.2", "mp4a.40.5", "flac", "opus"];
const FALLBACK_MS = 3500;
const WAKE_MS = 6500; // a Ring camera wakes up first
const ALT_MS = 11_000;
const SHOW_MS = 6500; // packets come: a Ring camera's first picture is damaged now and then, the next one is up to 4 s away
const HANG_UP_MS = 10_000;
const STALL_MS = 9000; // no new picture for this long: start again
const RETRY_MS = [500, 1500, 3000, 6000, 10000];
const BUFFER_S = 15;

/**
 * The browser's offer with H.265 as its only video format, or "" when this device doesn't have it. (Asking
 * RTCRtpReceiver.getCapabilities instead stops the page for up to two seconds the first time.)
 */
export function onlyH265(sdp) {
  const sections = sdp.split(/(?=^m=)/m);
  let found = false;
  const out = sections.map((s) => {
    if (!s.startsWith("m=video")) return s;
    const keep = new Set([...s.matchAll(/^a=rtpmap:(\d+) H265\//gim)].map((m) => m[1]));
    for (const m of s.matchAll(/^a=fmtp:(\d+) apt=(\d+)/gm)) if (keep.has(m[2])) keep.add(m[1]); // their retransmission
    found = keep.size > 0;
    return s
      .replace(/^(m=video \S+ \S+)(.*)$/m, (_, head, all) => `${head} ${all.trim().split(" ").filter((pt) => keep.has(pt)).join(" ")}`)
      .split("\r\n")
      .filter((line) => !/^a=(rtpmap|fmtp|rtcp-fb):/.test(line) || keep.has(/:(\d+)/.exec(line)[1]))
      .join("\r\n");
  });
  return found ? out.join("") : "";
}

/**
 * Hang up on a connection that isn't there yet, once it is. go2rtc (1.11.0) keeps a viewer who leaves before that on its list
 * for half a minute, and a Ring camera awake with them.
 */
function hangUpLater(pc, ws) {
  const end = () => {
    clearTimeout(limit);
    document.removeEventListener("visibilitychange", end);
    pc.onconnectionstatechange = null;
    pc.close();
    ws.close();
  };
  const limit = setTimeout(end, HANG_UP_MS);
  document.addEventListener("visibilitychange", end); // a phone that is locked may stop the page: now or never
  pc.onconnectionstatechange = () => coming(pc) || end();
}
const coming = (pc) => ["new", "connecting"].includes(pc.connectionState);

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
    this.via = ""; // how: "webrtc" or "mse"
    this.sound = false;
    for (const n of ["playing", "loadeddata"]) video.addEventListener(n, () => this._playing());
  }

  /**
   * `alt`: another stream of the same camera, for a device that shows nothing of the first (High is often H.265).
   * `silent`: the picture only, for a tile, which nobody can hear: a good third fewer messages.
   * `rtc`: over WebRTC first. `h265`: ask for H.265 only. go2rtc (1.11.0) says that a Ring camera has H.264, then Ring sends H.265,
   * and a viewer that would take either is tied to the H.264 track that stays empty.
   */
  open(stream, { alt = "", silent = false, rtc = false, h265 = false } = {}) {
    if (this.wanted === stream && this.state !== "idle") return;
    this.close(false);
    this.stream = this.wanted = stream;
    Object.assign(this, { _alt: alt, _silent: silent, _rtc: rtc, _h265: rtc && h265 });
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

  setSound(on) {
    this.sound = on;
    const { _media: media, _audio: track } = this;
    if (!media || !track) return;
    if (on) media.addTrack(track); // nothing happens when it is in there already
    else media.removeTrack(track);
  }

  _set(state) {
    if (state === this.state) return;
    this.state = state;
    this.onState(state);
  }

  _drop() {
    clearTimeout(this._fallback);
    clearTimeout(this._altTimer);
    const { _ws: ws, _pc: pc } = this;
    if (pc?.localDescription && coming(pc) && ws?.readyState === 1 && !this._append && !document.hidden) hangUpLater(pc, ws);
    else {
      ws?.close();
      pc?.close();
    }
    this._ws = this._pc = this._media = this._audio = null;
    this._stopPieces();
    const v = this.video;
    if (v.srcObject) v.srcObject = null;
    if (v.getAttribute("src")) {
      v.removeAttribute("src");
      v.load();
    }
    this._came = false;
    this.via = "";
  }

  _stopPieces() {
    this._append = this._onMse = null;
    this.video.playbackRate = 1;
  }

  /** The camera's other stream, unless there is a picture by then. */
  _elseOther(ms, alive) {
    clearTimeout(this._altTimer);
    if (this._alt) this._altTimer = setTimeout(() => alive() && this.state !== "playing" && this._other(), ms);
  }

  /** This device shows nothing of this stream: go on with the camera's other one. False: there is none. */
  _other() {
    if (!this._alt) return false;
    this.stream = this._alt;
    this._alt = "";
    this._h265 = false;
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

  /** Grows while something comes. (On a WebRTC stream `currentTime` runs on by the clock when nothing does.) */
  async _progress() {
    if (this.via !== "webrtc") return this.video.currentTime;
    const video = this._pc.getReceivers().find((r) => r.track.kind === "video");
    let n = 0;
    for (const s of (await video.getStats()).values()) if (s.type === "inbound-rtp") n += s.packetsReceived;
    return n;
  }

  _connect(alive) {
    const ws = new WebSocket(wsUrl(`api/live?src=${encodeURIComponent(this.stream)}`));
    ws.binaryType = "arraybuffer";
    this._ws = ws;
    let pc = null; // (it gets its answers also when it only waits to hang up)
    const early = [];
    ws.onopen = () => {
      if (!alive()) return;
      this._elseOther(ALT_MS, alive);
      if (!this._rtc) return this._open(ws, alive);
      this._openRtc(ws, alive).catch(() => alive() && !this.via && this._open(ws, alive));
      pc = this._pc;
      this._fallback = setTimeout(() => alive() && this.via !== "webrtc" && this._open(ws, alive), this._h265 && this._alt ? WAKE_MS : FALLBACK_MS);
    };
    ws.onmessage = async ({ data }) => {
      if (typeof data !== "string") {
        if (alive()) this._append?.(data);
        return;
      }
      const m = JSON.parse(data);
      if (m.type === "webrtc/answer") {
        await pc?.setRemoteDescription({ type: "answer", sdp: m.value }).catch(() => {});
        for (const c of early.splice(0)) pc?.addIceCandidate(c).catch(() => {});
      } else if (m.type === "webrtc/candidate") {
        const c = { candidate: m.value, sdpMid: "0" };
        if (pc?.remoteDescription) pc.addIceCandidate(c).catch(() => {});
        else early.push(c);
      } else if (!alive()) return;
      else if (m.type === "mse") this._onMse?.(m.value);
      else if (m.type === "error") {
        if (/webrtc/i.test(m.value) && !this._append) this._open(ws, alive);
        else if (!this._came && !this.via) this._again();
      }
    };
    ws.onclose = () => alive() && this.via !== "webrtc" && this._again();
  }

  async _openRtc(ws, alive) {
    const pc = new RTCPeerConnection(RTC);
    this._pc = pc;
    const media = (this._media = new MediaStream());
    pc.addTransceiver("video", { direction: "recvonly" });
    pc.addTransceiver("audio", { direction: "recvonly" });
    pc.ontrack = (e) => {
      if (!alive()) return; // (one that only waits to hang up)
      if (e.track.kind === "audio") {
        this._audio = e.track;
        this.setSound(this.sound);
        return;
      }
      media.addTrack(e.track);
      // Only once pictures come: a connection without a usable video must not replace what plays.
      e.track.onunmute = () => alive() && this._useRtc(media, alive);
    };
    pc.onicecandidate = (e) => ws.readyState === 1 && e.candidate?.candidate && ws.send(JSON.stringify({ type: "webrtc/candidate", value: e.candidate.candidate }));
    pc.onconnectionstatechange = () => {
      if (!alive() || pc !== this._pc) return;
      if (pc.connectionState === "failed" || (pc.connectionState === "disconnected" && this.via === "webrtc"))
        sleep(pc.connectionState === "failed" ? 0 : 2500).then(() => {
          if (!alive() || pc.connectionState === "connected") return;
          if (this.via === "webrtc") this._again();
          else this._open(ws, alive);
        });
    };
    await pc.setLocalDescription(await pc.createOffer());
    const offer = this._h265 ? onlyH265(pc.localDescription.sdp) : pc.localDescription.sdp;
    if (!alive()) return;
    if (offer) ws.send(JSON.stringify({ type: "webrtc/offer", value: offer }));
    else this._open(ws, alive);
  }

  _useRtc(media, alive) {
    clearTimeout(this._fallback);
    this._elseOther(SHOW_MS, alive);
    if (this.via === "webrtc") return;
    this._stopPieces();
    this.video.removeAttribute("src");
    this.video.srcObject = media;
    this.via = "webrtc";
    this._play();
    // go2rtc keeps the peer connection without the socket; closing it saves a connection per camera through Home Assistant.
    setTimeout(() => this.via === "webrtc" && this._ws?.close(), 1500);
  }

  _open(ws, alive) {
    if (this._append || ws.readyState !== 1) return;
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
      const codecs = CODECS.filter((c) => !(this._silent && !/avc1|hvc1/.test(c)) && !(this._h265 && c.startsWith("avc1")) && MS.isTypeSupported(`video/mp4; codecs="${c}"`)).join();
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
    this.via ||= "mse";
    this._tries = 0;
    if (this.state !== "playing") this.firstMs = Math.round(performance.now() - this.startedAt);
    this._set("playing");
  }
}
