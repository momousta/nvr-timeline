/**
 * <hc-trim>: a part of the film, between two ends (the download page). Drag an end and it follows the finger; hold it at
 * the side and the film shrinks, so a part grows from seconds to an hour in one move. Drag anywhere else and the film
 * slides under the part. Let go, and the film fits the part again.
 *
 * Properties: <hc-track>'s, and from, to (ms), max (ms, the longest part).
 * Events: hc-trim { from, to, end: "from" | "to" | "both", moving }, hc-seek { t } (a tap inside the part).
 */
import { NEWEST_MS } from "../core/cut.js";
import { clamp } from "../core/ha.js";
import { HcTrack } from "./track.js";

const GRIP = 16; // an end's handle (px)
const REACH = 32; // a finger this far beside an end still takes it
const SIDE = 40; // an end held this near the side shrinks the film
const GROW = 0.0012; // how fast (per ms, at the very side): twice the time in ~0.6 s
const FILLS = 0.56; // the part's share of the width
const LEAST_SPAN = 16e3;
export const SHORTEST_MS = 2000;

export class HcTrim extends HcTrack {
  static properties = { from: { type: Number }, to: { type: Number }, max: { type: Number } };

  constructor() {
    super();
    this.from = this.to = 0;
    this.max = 3600e3;
    this.span = 0;
    this._left = 0; // the film's first moment
  }

  connectedCallback() {
    super.connectedCallback();
    this.tabIndex = -1; // the times beside it are the keyboard's way
    this.setAttribute("role", "img");
    this.setAttribute("aria-label", "The part on the film");
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    cancelAnimationFrame(this._fitting);
    cancelAnimationFrame(this._step);
    this._fitting = this._step = 0;
    this._grab = null;
  }

  updated(changed) {
    super.updated(changed);
    if ((changed.has("from") || changed.has("to")) && !this._grab) this._fit();
  }

  /** The part in the middle, at a size to hold on to. */
  _fit() {
    const span = Math.max(LEAST_SPAN, (this.to - this.from) / FILLS);
    const left = (this.from + this.to - span) / 2;
    const [left0, span0] = this.span ? [this._left, this.span] : [left, span];
    const t0 = performance.now();
    cancelAnimationFrame(this._fitting);
    const step = (now) => {
      const p = clamp((now - t0) / 240, 0, 1);
      const k = 1 - (1 - p) ** 3;
      this._left = left0 + (left - left0) * k;
      this.span = span0 + (span - span0) * k;
      this._fitting = p < 1 && (left !== left0 || span !== span0) ? requestAnimationFrame(step) : 0;
      this._draw();
    };
    step(t0);
  }

  // ── fingers ─────────────────────────────────────────────────────────

  _x(ms) {
    return ((ms - this._left) * this.w) / this.span;
  }

  _down(e) {
    if (this._grab || (e.pointerType === "mouse" && e.button)) return;
    this.setPointerCapture?.(e.pointerId);
    cancelAnimationFrame(this._fitting);
    this._fitting = 0;
    const x = this._at(e).x - this._origin();
    const [a, b] = [this._x(this.from), this._x(this.to)];
    const inside = Math.min(14, (b - a) / 3);
    const end = x > a - GRIP - REACH && x < a + inside ? "from" : x < b + GRIP + REACH && x > b - inside ? "to" : "both";
    this._grab = { id: e.pointerId, end, x, x0: x, off: end === "from" ? x - a : end === "to" ? x - b : 0, from: this.from, to: this.to, left: this._left, moved: false };
  }

  _move(e) {
    const g = this._grab;
    if (!g || e.pointerId !== g.id) return;
    g.x = this._at(e).x - this._origin();
    if (!g.moved && Math.abs(g.x - g.x0) < 4) return;
    g.moved = true;
    this._step ||= requestAnimationFrame((now) => this._drag(now));
  }

  _up(e) {
    const g = this._grab;
    if (!g || e.pointerId !== g.id) return;
    if (this._step) {
      cancelAnimationFrame(this._step);
      this._drag(performance.now(), true);
    }
    this._grab = null;
    if (!g.moved && g.end === "both") {
      const t = this._left + (g.x * this.span) / this.w;
      if (e.type === "pointerup" && t > this.from && t < this.to) this._fire("hc-seek", { t });
      return;
    }
    // Whole seconds, as the times are read.
    const s = (ms) => Math.round(ms / 1000) * 1000;
    this.from = s(this.from);
    this.to = Math.max(s(this.to), this.from + SHORTEST_MS);
    this._fit();
    this._tell(g.end, false);
  }

  /** One step of a drag, at most one per frame of the screen. */
  _drag(now, last = false) {
    this._step = 0;
    const g = this._grab;
    const { w } = this;
    const newest = Date.now() - NEWEST_MS;
    if (g.end === "both") {
      const d = Math.min(((g.x0 - g.x) * this.span) / w, newest - g.to);
      this.from = g.from + d;
      this.to = g.to + d;
      this._left = g.left + d;
    } else {
      const right = g.end === "to";
      const deep = last ? 0 : clamp((right ? g.x - (w - SIDE) : SIDE - g.x) / SIDE, 0, 1);
      if (deep && this.to - this.from < this.max - 1 && !(right && this.to >= newest - 1)) {
        // The film shrinks around the other end, and this one stays under the finger.
        const other = right ? this.from : this.to;
        const at = (other - this._left) / this.span;
        this.span *= Math.exp(Math.min(50, g.at ? now - g.at : 16) * GROW * deep);
        this._left = other - at * this.span;
        g.at = now;
        this._step = requestAnimationFrame((n) => this._drag(n));
      } else g.at = 0;
      const t = this._left + ((g.x - g.off) * this.span) / w;
      if (right) this.to = clamp(t, this.from + SHORTEST_MS, Math.min(this.from + this.max, Math.max(newest, this.from + SHORTEST_MS)));
      else this.from = clamp(t, this.to - this.max, this.to - SHORTEST_MS);
    }
    this._draw();
    this._tell(g.end, true);
  }

  _tell(end, moving) {
    this._fire("hc-trim", { from: this.from, to: this.to, end, moving });
  }

  _fire(name, detail) {
    this.dispatchEvent(new CustomEvent(name, { detail }));
  }

  _wheel() {}
  _key() {}

  // ── drawing it ──────────────────────────────────────────────────────

  _draw() {
    if (!this.span) return;
    const at = this._time(this._left);
    if (!at) return;
    const { ctx, X, top, band } = at;
    const { w } = this;
    const [a, b] = [X(this.from), X(this.to)];
    ctx.fillStyle = "rgba(11,12,14,.66)";
    ctx.fillRect(0, top, Math.max(0, a), band);
    ctx.fillRect(b, top, Math.max(0, w - b), band);
    const frame = new Path2D();
    frame.roundRect(a - GRIP, top - 2, b - a + 2 * GRIP, band + 4, 9);
    frame.roundRect(a, top + 1, b - a, band - 2, 2);
    ctx.fillStyle = "#4ea1ff";
    ctx.fill(frame, "evenodd");
    ctx.strokeStyle = "#0b1220";
    ctx.lineWidth = 2;
    ctx.lineCap = "round";
    ctx.beginPath();
    for (const x of [a - GRIP / 2 - 2, a - GRIP / 2 + 2, b + GRIP / 2 - 2, b + GRIP / 2 + 2]) {
      ctx.moveTo(x, top + band / 2 - 8);
      ctx.lineTo(x, top + band / 2 + 8);
    }
    ctx.stroke();
    const t = this.head?.t;
    if (t >= this.from && t <= this.to && !this._grab?.moved) {
      ctx.fillStyle = "#fff";
      ctx.shadowColor = "rgba(0,0,0,.8)";
      ctx.shadowBlur = 4;
      ctx.fillRect(clamp(X(t), a, b) - 1.25, top - 6, 2.5, band + 12);
      ctx.shadowBlur = 0;
    }
  }
}
customElements.get("hc-trim") || customElements.define("hc-trim", HcTrim);
