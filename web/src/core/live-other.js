/**
 * A camera of Home Assistant's, live: over WebRTC, in the steps of Home Assistant's own player. For a Ring camera the video
 * comes from Ring straight to this page.
 */
import { around, sleep } from "./ha.js";
import { keep } from "./keep.js";
import { Live } from "./live.js";

const KEEP_MS = 2000; // the first pictures are often still poor
const BLIND = 300; // so many packets of video and no picture: this device can't show it

/** Home Assistant ends the camera's session with its subscription. */
const hangUp = (subscription) => subscription?.then((off) => off()).catch(() => {});

export class OtherLive extends Live {
  constructor(video, options) {
    super(video, options);
    video.addEventListener("resize", () => this._playing()); // the sound may have come before the picture
    // Another page of Home Assistant's: its connection stays, and a camera whose session stays too would tell nobody who rings.
    window.addEventListener("pagehide", () => this._drop());
  }

  async _connect(alive) {
    const hass = around();
    const id = this.stream;
    this.problem = "";
    const fail = (message) => {
      if (!alive()) return;
      this.problem = message;
      this._again();
    };
    try {
      const { configuration, dataChannel } = await hass.callWS({ type: "camera/webrtc/get_client_config", entity_id: id });
      if (!alive()) return;
      const pc = (this._pc = new RTCPeerConnection(configuration));
      if (dataChannel) pc.createDataChannel(dataChannel); // (some cameras send nothing without one)
      const media = new MediaStream();
      pc.ontrack = ({ track }) => {
        if (!alive()) return;
        media.addTrack(track);
        if (this.video.srcObject !== media) this.video.srcObject = media;
        this._play();
      };
      // The sound first, then the picture: some cameras want this order.
      const sound = pc.addTransceiver(this._mic || "audio", { direction: this._mic ? "sendrecv" : "recvonly" });
      this._sender = this._mic ? sound.sender : null;
      pc.addTransceiver("video", { direction: "recvonly" });
      let session = "";
      const early = [];
      const send = (c) => hass.callWS({ type: "camera/webrtc/candidate", entity_id: id, session_id: session, candidate: c.toJSON() }).catch(() => {});
      pc.onicecandidate = ({ candidate: c }) => c?.candidate && (session ? send(c) : early.push(c));
      pc.onconnectionstatechange = () => pc.connectionState === "failed" && fail("");
      await pc.setLocalDescription(await pc.createOffer());
      if (!alive()) return;
      const talks = hass.connection.subscribeMessage((m) => {
        if (!alive()) return;
        if (m.type === "session") {
          session = m.session_id;
          early.splice(0).forEach(send);
        } else if (m.type === "answer") pc.setRemoteDescription({ type: "answer", sdp: m.answer }).catch((e) => fail(e.message));
        else if (m.type === "candidate") pc.addIceCandidate(m.candidate.sdpMid || m.candidate.sdpMLineIndex != null ? m.candidate : { ...m.candidate, sdpMid: "0" }).catch(() => {});
        else if (m.type === "error") fail(m.message);
      }, { type: "camera/webrtc/offer", entity_id: id, offer: pc.localDescription.sdp });
      if (alive()) this._unsub = talks;
      else hangUp(talks); // refused, or closed, before we knew it
      await talks;
    } catch (e) {
      fail(hass ? e?.message || "" : "Open this page inside Home Assistant to see this camera.");
    }
  }

  close(idle = true) {
    if (idle) this._mic = null; // (not when it only opens anew: Answer has the microphone first)
    super.close(idle);
  }

  _drop() {
    if (this._came) keep(this._id, this.video);
    clearTimeout(this._keep);
    const { _pc: pc, _unsub: unsub } = this;
    this._pc = this._unsub = this._sender = null;
    pc?.close();
    hangUp(unsub);
    super._drop();
  }

  _playing() {
    if (!this.video.videoWidth) return;
    const first = !this._came;
    super._playing();
    if (!first || !this._came) return;
    this._id = this.stream;
    this._keep = setTimeout(() => this._came && keep(this._id, this.video), KEEP_MS);
  }

  /** Grows while something comes: `currentTime` runs on by the clock when nothing does. */
  async _progress() {
    const stats = await this._pc?.getStats();
    let n = 0;
    stats?.forEach((s) => s.type === "inbound-rtp" && s.kind === "video" && (n += s.packetsReceived));
    if (n > BLIND && !this.video.videoWidth) this.problem = "This device can't show this camera's kind of video.";
    return n;
  }

  /** The viewer's microphone, on a new connection: not every camera takes a change of the one that runs. */
  async speak(track) {
    this._mic = track;
    if (this._sender) {
      await this._sender.replaceTrack(track);
      return;
    }
    if (this.stream) {
      this._drop();
      this._start();
    }
    while (this._mic === track && !(this._sender && this.state === "playing")) await sleep(50); // (whoever waits has a limit)
  }

  hush() {
    this._mic = null;
    this._sender?.replaceTrack(null).catch(() => {});
  }
}
