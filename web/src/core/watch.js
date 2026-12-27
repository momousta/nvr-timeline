import { request } from "./ha.js";

/** Tells the app that somebody watches a camera that has no recorder, so that it films it meanwhile (keeper.py). */
const EVERY_MS = 5000;

export class Watch {
  /** onChange(): `since` changed: when the video began (ms), 0 while there is none. */
  constructor(onChange) {
    this.onChange = onChange;
    this.since = 0;
    this._id = "";
  }

  /** The camera that is on the screen, live; "" for none. Said again and again. */
  now(id) {
    if (this._id && this._id !== id) this._send(this._id, false);
    if (id && (id !== this._id || performance.now() - this._at > EVERY_MS)) {
      this._at = performance.now();
      this._send(id, true);
    }
    if (id !== this._id) this._filmed(false);
    this._id = id;
  }

  _filmed(on) {
    if (on === !!this.since) return;
    this.since = on ? Date.now() : 0;
    this.onChange();
  }

  _send(camera, on) {
    request("api/watch", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ camera, on }) })
      .then((r) => r.json()).then(({ filmed }) => on && this._id === camera && this._filmed(!!filmed)).catch(() => {});
  }
}
