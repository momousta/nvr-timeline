/**
 * The videos of a camera without a recorder (a Ring camera's), as if they were its recording: the one that shows a moment plays
 * from there. Where there is none it stays idle, and the picture of that moment shows. To the view it is a Recording (record.js).
 */
import { eventVideo } from "./house.js";
import { justUnlocked, start } from "./unlock.js";

export class Film {
  /** `find(camera, ms)`: the event whose video shows that moment. */
  constructor(video, onChange, find) {
    Object.assign(this, { video, onChange, find, state: "idle", error: null, event: null });
    const on = (n, fn) => video.addEventListener(n, () => this.event && fn());
    on("playing", () => {
      this._jumps = false;
      this._set("playing");
    });
    on("pause", () => video.paused && !this._jumps && this.state !== "error" && this._set("paused"));
    on("loadedmetadata", () => this._seek());
    on("error", () => {
      this.error = { code: "playback", message: "This video can't be played." };
      this._set("error");
    });
  }

  _set(state) {
    if (this.state === state) return;
    this.state = state;
    this.onChange();
  }

  /** Something of it can be on the screen. */
  get status() {
    return this.event && this.video.readyState > 1 ? this.event.video : null;
  }

  clock() {
    return this.status && this.state !== "starting" ? this.event.video.from + this.video.currentTime * 1000 : this.target;
  }

  play(_hass, camera, ms) {
    const e = this.find(camera.id, ms);
    if (!e) return this.stop();
    this.camera = camera;
    this.target = ms;
    if (this.event?.id === e.id && this.video.readyState) this._seek();
    else {
      this.stop();
      this.event = e;
      this._set("starting");
      this.video.src = eventVideo(e);
    }
    this._play();
  }

  _play() {
    const { event } = this;
    start(this.video, { wants: () => this.event === event, refused: () => (this.state === "paused" ? this.onChange() : this._set("paused")), again: () => this._anew() });
  }

  _anew() {
    const { camera, target } = this;
    this.stop();
    this.play(null, camera, target);
  }

  /** An event begins where its video does: no jump then (unlock.js says why). Where there is one: at rest. */
  _seek() {
    const { video } = this;
    const to = Math.max(0, (this.target - this.event.video.from) / 1000);
    if (Math.abs(video.currentTime - to) < 0.3) return;
    this._jumps = true;
    video.pause();
    video.currentTime = to;
    this._play();
  }

  show() {
    return false;
  }

  toggle() {
    this._jumps = false;
    if (justUnlocked(this.video)) return;
    if (this.video.paused) this._play();
    else this.video.pause();
  }

  stop() {
    if (!this.event) return;
    this.event = this.error = null;
    this._jumps = false;
    this.video.removeAttribute("src");
    this.video.load();
    this._set("idle");
  }
}
