/**
 * The viewer's microphone to a camera's speaker.
 *
 * 16 kHz PCM over a websocket to the add-on, which speaks the recorder's own protocol, as the Reolink app does. A camera of
 * Home Assistant's takes the microphone itself into its live connection (live-other.js), and one of the user's own go2rtc as a WebRTC
 * track into its stream there. The recorder's cameras hear their own speaker, so the view turns the sound down while we speak
 * (`speaking`).
 *
 * `stop` ends the line to the camera but keeps the microphone, silent; `release` closes it. While a page has a microphone
 * open, Android treats it as a call: the camera's sound plays at the call's volume. Closing the microphone ends that, and
 * the sound would go on at the media volume, which is often zero ("I mute, and I don't hear them any more").
 */
import { wsUrl } from "./ha.js";
import { RTC } from "./live.js";

export const RATE = 16000;
const READY_MS = 13_000;
const WAKE_MS = 22_000; // a camera of Home Assistant's may have to wake up first
const ERROR_MS = 7000;
const VOICE = 0.012; // microphone level that counts as speaking
const ECHO_MS = 1400; // the camera's sound comes back this much later

const MESSAGES = {
  insecure: "The microphone needs Home Assistant's https address.",
  NotAllowedError: "Allow the microphone for Home Assistant, then try again.",
  SecurityError: "Allow the microphone for Home Assistant, then try again.",
  NotFoundError: "This device has no microphone.",
  NotReadableError: "Another app is using the microphone.",
};

// That talk goes straight from the phone to go2rtc, unlike the recorder's (through Home Assistant).
const NO_PATH = "No direct connection from here. Use the home Wi-Fi, or a VPN to it.";

/** Float samples at `inRate` to 16-bit PCM at 16 kHz. */
export function toPcm16(input, inRate) {
  const ratio = inRate / RATE;
  const n = ratio === 1 ? input.length : Math.floor(input.length / ratio);
  const out = new Int16Array(n);
  for (let i = 0; i < n; i++) {
    const pos = i * ratio;
    const j = Math.floor(pos);
    const a = input[j] ?? 0;
    const v = a + ((input[j + 1] ?? a) - a) * (pos - j);
    out[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
  }
  return out;
}

// Its own thread: a busy page must not cut words.
const WORKLET = `registerProcessor("hc-mic", class extends AudioWorkletProcessor {
  constructor() { super(); this.b = new Float32Array(1024); this.n = 0; }
  process([i]) { const c = i[0]; if (c) for (let k = 0; k < c.length; k++) { this.b[this.n++] = c[k];
    if (this.n === 1024) { this.port.postMessage(this.b.slice(0)); this.n = 0; } } return true; }
});`;

export class Talk {
  /** onChange(): `state` ("idle", "connecting", "on", "error"), `message` or `speaking` changed. onMic(): it is open. */
  constructor(onChange = () => {}, onMic = () => {}) {
    this.onChange = onChange;
    this.onMic = onMic;
    this.state = "idle";
    this.message = "";
    this.speaking = false;
    this.level = 0;
    this._run = 0;
  }

  /** The microphone is open, talking or not. */
  get held() {
    return !!this._mic;
  }

  /** Call from a tap where possible: a phone only lets sound start then. `line`: the live connection to talk through. */
  async start(camera, line = null) {
    if (this.state === "on" || this.state === "connecting") return;
    const run = ++this._run;
    const alive = () => run === this._run;
    this._set("connecting");
    this._answered = false;
    this._timer = setTimeout(() => alive() && this._fail(this._answered ? NO_PATH : `${camera.name} didn't answer.`), line ? WAKE_MS : READY_MS);
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw { name: "insecure" };
      this._context(); // made inside the tap: a phone may not let it run otherwise
      if (!this._mic) {
        const mic = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
        });
        if (!alive()) {
          mic.getTracks().forEach((t) => t.stop());
          return;
        }
        this._mic = mic;
        mic.getAudioTracks()[0].onended = () => { // taken away: another app, or the permission
          if (this._mic !== mic) return;
          this._mic = null;
          if (this.state !== "idle") this._fail(MESSAGES.NotReadableError);
        };
      }
      this._mic.getAudioTracks().forEach((t) => (t.enabled = true));
      this.onMic();
      if (line) {
        this._line = line;
        await line.speak(this._mic.getAudioTracks()[0]);
        if (alive()) this._on();
      } else if (camera.nvr === null) await this._track(camera.live, alive);
      else await this._connect(camera.nvr, this._ctx, alive);
      if (alive()) await this._meter(this._ctx, alive);
    } catch (err) {
      if (alive()) this._fail(MESSAGES[err?.name] || err?.message || "Talk didn't start.");
    }
  }

  /** Nobody there hears us any more; the microphone stays ours, silent (see above). */
  stop() {
    this._run++;
    clearTimeout(this._timer);
    const ws = this._ws;
    this._ws = this._send = null;
    this._line?.hush();
    this._line = null;
    if (ws) {
      ws.onmessage = ws.onclose = null;
      if (ws.readyState === 1 && !this._pc) ws.send("stop");
      ws.close();
    }
    this._pc?.close();
    this._pc = null;
    this._node?.port && (this._node.port.onmessage = null);
    this._node?.disconnect();
    this._source?.disconnect();
    this._node = this._source = null;
    this._ctx?.close().catch(() => {});
    this._ctx = null;
    this._mic?.getAudioTracks().forEach((t) => (t.enabled = false));
    this._speak(false);
    this.level = 0;
    this._set("idle");
  }

  /** Stop, and close the microphone. */
  release() {
    const mic = this._mic;
    this._mic = null;
    mic?.getTracks().forEach((t) => t.stop());
    this.stop();
  }

  _set(state, message = "") {
    this.state = state;
    this.message = message;
    this.onChange();
  }

  _fail(message) {
    this.stop();
    this._set("error", message);
    setTimeout(() => this.state === "error" && this._set("idle"), ERROR_MS);
  }

  _on() {
    clearTimeout(this._timer);
    this._set("on");
  }

  /** For the microphone's samples only. It plays nothing, so it takes no sound channel ("none"): the camera's would get it. */
  _context() {
    const sinkId = { type: "none" };
    try {
      this._ctx = new AudioContext({ sampleRate: RATE, sinkId });
    } catch {
      this._ctx = new AudioContext({ sinkId });
    }
    this._ctx.resume?.().catch(() => {});
  }

  async _connect(channel, ctx, alive) {
    const ws = new WebSocket(wsUrl(`api/talk?channel=${channel}`));
    ws.binaryType = "arraybuffer";
    this._ws = ws;
    await new Promise((resolve, reject) => {
      ws.onmessage = (ev) => {
        const m = typeof ev.data === "string" ? JSON.parse(ev.data) : {};
        if (m.state === "talking") resolve();
        else if (m.state === "error") reject(new Error(m.message || "The camera can't talk now."));
      };
      ws.onclose = () => reject(new Error("The app isn't answering."));
    });
    if (!alive()) return;
    ws.onmessage = (ev) => {
      const m = typeof ev.data === "string" ? JSON.parse(ev.data) : {};
      if (m.state === "error" && alive()) this._fail(m.message);
    };
    ws.onclose = () => alive() && this._fail("The connection to the camera ended.");
    this._send = (samples) => ws.readyState === 1 && ws.send(toPcm16(samples, ctx.sampleRate).buffer);
    this._on();
  }

  /** The microphone as a track of its own into the camera's stream. */
  async _track(stream, alive) {
    const ws = new WebSocket(wsUrl(`api/live?src=${encodeURIComponent(stream)}`));
    this._ws = ws;
    const pc = (this._pc = new RTCPeerConnection(RTC));
    for (const t of this._mic.getAudioTracks()) pc.addTransceiver(t, { direction: "sendonly" });
    pc.onicecandidate = (e) => ws.readyState === 1 && e.candidate?.candidate && ws.send(JSON.stringify({ type: "webrtc/candidate", value: e.candidate.candidate }));
    const early = [];
    await new Promise((resolve, reject) => {
      ws.onopen = async () => {
        try {
          await pc.setLocalDescription(await pc.createOffer());
          ws.send(JSON.stringify({ type: "webrtc/offer", value: pc.localDescription.sdp }));
        } catch (e) {
          reject(e);
        }
      };
      ws.onmessage = async ({ data }) => {
        const m = JSON.parse(data);
        if (m.type === "webrtc/answer") {
          await pc.setRemoteDescription({ type: "answer", sdp: m.value }).catch(reject);
          this._answered = true; // from here on only the way between the phone and the house can fail
          for (const c of early.splice(0)) pc.addIceCandidate(c).catch(() => {});
        } else if (m.type === "webrtc/candidate") {
          const c = { candidate: m.value, sdpMid: "0" };
          if (pc.remoteDescription) pc.addIceCandidate(c).catch(() => {});
          else early.push(c);
        } else if (m.type === "error") reject(new Error("The camera isn't answering."));
      };
      ws.onclose = () => pc.connectionState !== "connected" && reject(new Error("The camera isn't answering."));
      pc.onconnectionstatechange = () => {
        if (pc.connectionState === "connected") resolve();
        else if (pc.connectionState === "failed") reject(new Error(NO_PATH));
      };
    });
    if (!alive()) return;
    pc.onconnectionstatechange = () => {
      if (alive() && ["failed", "closed"].includes(pc.connectionState)) this._fail("The connection to the camera ended.");
    };
    ws.onclose = null;
    this._on();
  }

  /** The microphone's level (the glow around the button, turning the camera's sound down), and its samples to the add-on. */
  async _meter(ctx, alive) {
    const source = ctx.createMediaStreamSource(this._mic);
    this._source = source;
    const got = (samples) => {
      if (!alive()) return;
      this._send?.(samples);
      let sum = 0;
      for (let i = 0; i < samples.length; i += 4) sum += samples[i] * samples[i];
      const rms = Math.sqrt((4 * sum) / samples.length);
      this.level = Math.max(rms, this.level * 0.8);
      const now = performance.now();
      if (rms > VOICE) this._voiceAt = now;
      this._speak(now - (this._voiceAt || -1e9) < ECHO_MS);
    };
    try {
      const url = URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" }));
      await ctx.audioWorklet.addModule(url);
      URL.revokeObjectURL(url);
      if (!alive()) return;
      this._node = new AudioWorkletNode(ctx, "hc-mic", { numberOfOutputs: 1 });
      this._node.port.onmessage = (e) => got(e.data);
    } catch {
      if (!alive()) return;
      this._node = ctx.createScriptProcessor(1024, 1, 1);
      this._node.onaudioprocess = (e) => got(e.inputBuffer.getChannelData(0).slice(0));
    }
    source.connect(this._node);
    this._node.connect(ctx.destination); // silent; a node only runs while it leads somewhere
  }

  _speak(on) {
    if (on === this.speaking) return;
    this.speaking = on;
    this.onChange();
  }
}
