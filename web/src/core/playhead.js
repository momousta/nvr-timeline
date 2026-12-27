/**
 * The one moment every picture on a page shows: live, or a time (ms). The track moves it, a playing recording moves it,
 * and the grid and the camera opened from it share it, so the moment stays when a camera is opened or closed.
 */
import { Signal } from "./ha.js";

export class Playhead {
  constructor() {
    this.t = Date.now();
    this.live = true;
    this.moving = false; // a finger or its momentum moves it now
    this.speed = 0; // ms of time per ms, while moving
    this.jumps = 0; // somebody sent it elsewhere (Live, an event, a link): a glide that is under way gives up
    this.changed = new Signal(); // every step
    this.rested = new Signal(); // it came to rest: (t, live)
  }

  /** The moment shown, in ms. */
  now() {
    return this.live ? Date.now() : this.t;
  }

  set(t, { moving = false, speed = 0 } = {}) {
    const now = Date.now();
    this.live = !moving && t >= now - 1500;
    this.t = Math.min(t, now);
    this.moving = moving;
    this.speed = speed;
    this.changed.emit(this);
  }

  rest() {
    this.moving = false;
    this.speed = 0;
    if (this.t >= Date.now() - 4000) this.live = true;
    this.changed.emit(this);
    this.rested.emit(this);
  }

  /** Jump: to a moment, or to live. */
  go(t) {
    this.jumps++;
    this.set(t);
    this.rest();
  }

  goLive() {
    this.jumps++;
    this.live = true;
    this.t = Date.now();
    this.rest();
  }

  /** The finest picture worth loading at this speed. */
  want() {
    if (!this.moving) return "2";
    const perFrame = (Math.abs(this.speed) * 16) / 1000; // seconds of time a frame of the screen skips
    return perFrame > 450 ? "o" : perFrame > 90 ? "h" : perFrame > 8 ? "1" : "2";
  }
}
