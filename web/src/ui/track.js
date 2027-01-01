/**
 * <hc-track>: the time track, the same everywhere. Slide it (it keeps going, like any list), pinch it to zoom, tap a
 * moment or an event. With one camera it is a film of that camera's pictures; with all of them, everybody's events.
 *
 * Drawn on one canvas in the same animation frame that moves the pictures, from memory only.
 *
 * Properties: head (Playhead), house, cameras (the cameras whose events show), film (a camera id, or ""), locale,
 * pressed (Set of filter types), turn (degrees the view is turned: full screen on an upright phone).
 * Events: hc-event { camera, event } an event was tapped.
 */
import { LitElement, css, html } from "lit";

import { clamp } from "../core/ha.js";
import { drawCut } from "../core/frames.js";
import { RANK, describe, hidden, passes, quiet } from "../core/kinds.js";
import { addDays, clockS, day, startOfDay, tick } from "../util/time.js";
import { unturn } from "../util/landscape.ts";

const MIN_SPAN = 4 * 60e3;
const MAX_SPAN = 2 * 86400e3;
const GLIDE_MS = 420; // how slowly momentum fades
const TICKS = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200].map((s) => s * 1000);
const FILM = [10, 20, 30, 60, 120, 300, 600, 900, 1800, 2700, 3600, 5400, 7200, 10800, 14400, 21600].map((s) => s * 1000);
const BADGE = 20;
let savedSpan = 0;

export class HcTrack extends LitElement {
  static properties = {
    head: { attribute: false },
    house: { attribute: false },
    cameras: { attribute: false },
    told: { attribute: false }, // whose events it shows; without it, those of all its cameras
    film: { type: String },
    locale: { attribute: false },
    pressed: { attribute: false },
    turn: { type: Number },
  };

  static styles = css`
    :host { display: block; position: relative; height: 104px; touch-action: none; cursor: grab; user-select: none; -webkit-user-select: none; outline: none; }
    :host(:active) { cursor: grabbing; }
    canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }
    :host(:focus-visible) canvas { outline: 2px solid #4ea1ff; outline-offset: -2px; border-radius: 10px; }
  `;

  constructor() {
    super();
    this.cameras = [];
    this.film = "";
    this.pressed = new Set();
    this.turn = 0;
    this.span = savedSpan || 60 * 60e3; // ms of time across the track
    this._ptrs = new Map();
    this._icons = new Map();
    this._hits = [];
    this._raf = 0;
  }

  connectedCallback() {
    super.connectedCallback();
    this.tabIndex = 0;
    this.setAttribute("role", "slider");
    this.setAttribute("aria-label", "Time");
    this._size = new ResizeObserver(() => this._resize());
    this._size.observe(this);
    this._clock = setInterval(() => this.head?.live && this.redraw(), 1000);
    this._subscribe();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._size.disconnect();
    clearInterval(this._clock);
    this._subs?.forEach((off) => off());
    this._subs = null;
    cancelAnimationFrame(this._raf);
    cancelAnimationFrame(this._follow);
    cancelAnimationFrame(this._glide);
    this._raf = this._glide = this._follow = 0;
  }

  _subscribe() {
    this._subs?.forEach((off) => off());
    this._subs = this.isConnected && this.head && this.house
      ? [this.head.changed.on(() => this.redraw()), this.house.changed.on(() => this.redraw())]
      : null;
  }

  updated(changed) {
    if (changed.has("head") || changed.has("house")) this._subscribe();
    this.redraw();
  }

  firstUpdated() {
    const el = this;
    el.addEventListener("pointerdown", (e) => this._down(e));
    el.addEventListener("pointermove", (e) => this._move(e));
    el.addEventListener("pointerup", (e) => this._up(e));
    el.addEventListener("pointercancel", (e) => this._up(e));
    el.addEventListener("wheel", (e) => this._wheel(e), { passive: false });
    el.addEventListener("keydown", (e) => this._key(e));
    // Swipes on the track are the track's: nothing around it sees them.
    for (const n of ["touchstart", "touchmove", "touchend"]) el.addEventListener(n, (e) => e.stopPropagation(), { passive: true });
    this._resize();
  }

  _resize() {
    const c = this.renderRoot?.querySelector("canvas");
    if (!c) return;
    const dpr = Math.min(3, window.devicePixelRatio || 1);
    this.w = this.offsetWidth;
    this.h = this.offsetHeight;
    c.width = Math.round(this.w * dpr);
    c.height = Math.round(this.h * dpr);
    this._dpr = dpr;
    this._draw();
  }

  redraw() {
    if (!this._raf) this._raf = requestAnimationFrame(() => {
      this._raf = 0;
      this._draw();
    });
  }

  // ── moving it ───────────────────────────────────────────────────────

  _at(e) {
    // Along the track, whichever way the view is turned.
    const [x, y] = unturn(e.clientX, e.clientY, this.turn);
    return { x, y };
  }

  _down(e) {
    if (e.pointerType === "mouse" && e.button) return;
    this.setPointerCapture?.(e.pointerId);
    const p = this._at(e);
    this._ptrs.set(e.pointerId, p);
    cancelAnimationFrame(this._glide);
    this._glide = 0;
    if (this._ptrs.size === 1) this._drag = { x: p.x, x0: p.x, y0: p.y, at: performance.now(), t: this.head.now(), moved: false, trail: [[performance.now(), p.x]] };
    else {
      const [a, b] = [...this._ptrs.values()];
      this._pinch = { d: Math.max(20, Math.abs(a.x - b.x)), span: this.span };
      if (this._drag) this._drag.moved = true;
    }
  }

  _move(e) {
    const p = this._ptrs.get(e.pointerId);
    if (!p || !this._drag) return;
    Object.assign(p, this._at(e));
    if (this._pinch && this._ptrs.size > 1) {
      const [a, b] = [...this._ptrs.values()];
      this.zoomTo((this._pinch.span * this._pinch.d) / Math.max(20, Math.abs(a.x - b.x)));
      return;
    }
    const g = this._drag;
    if (!g.moved && Math.abs(p.x - g.x0) < 5) return;
    if (!g.moved) {
      g.moved = true;
      g.x = p.x;
      return;
    }
    const now = performance.now();
    g.trail.push([now, p.x]);
    while (g.trail.length > 2 && now - g.trail[0][0] > 90) g.trail.shift();
    g.t = Math.min(g.t - ((p.x - g.x) * this.span) / this.w, Date.now());
    g.x = p.x;
    // Once per frame, however many moves the finger sent: Safari doesn't line them up with the screen as Chrome does, and
    // every step draws every camera's picture.
    this._follow ||= requestAnimationFrame(() => {
      this._follow = 0;
      this.head.set(g.t, { moving: true, speed: this._speed(g) });
    });
  }

  _speed(g) {
    const [a, b] = [g.trail[0], g.trail[g.trail.length - 1]];
    return b[0] > a[0] ? (-(b[1] - a[1]) / (b[0] - a[0])) * (this.span / this.w) : 0;
  }

  _up(e) {
    if (!this._ptrs.delete(e.pointerId)) return;
    if (this._pinch) {
      if (this._ptrs.size < 2) this._pinch = null;
      if (this._ptrs.size === 1 && this._drag) {
        const [p] = [...this._ptrs.values()];
        Object.assign(this._drag, { x: p.x, t: this.head.now(), trail: [[performance.now(), p.x]] });
        return;
      }
    }
    const g = this._drag;
    if (this._ptrs.size || !g) return;
    this._drag = null;
    if (!g.moved) {
      if (e.type === "pointerup") this._tap(g.x0, e);
      return;
    }
    const speed = performance.now() - g.trail[g.trail.length - 1][0] > 70 ? 0 : this._speed(g);
    if (this._follow) {
      cancelAnimationFrame(this._follow);
      this._follow = 0;
      this.head.set(g.t, { moving: true, speed });
    }
    this._fling(g.t, speed);
  }

  /** Momentum. Where it will stop is known at once, so the pictures there are loaded while it is still going. */
  _fling(from, speed) {
    const goal = from + speed * GLIDE_MS;
    const end = Math.min(Date.now(), goal);
    if (Math.abs(end - from) < this.span / 200) {
      this.head.rest();
      return;
    }
    this.landing(end);
    const t0 = performance.now();
    const { jumps } = this.head;
    const step = (now) => {
      if (this.head.jumps !== jumps) {
        this._glide = 0;
        return;
      }
      const k = Math.exp(-(now - t0) / GLIDE_MS);
      const at = Math.min(goal - (goal - from) * k, Date.now());
      if (Math.abs(end - at) < this.span / 1500 || (speed > 0 && at >= Date.now() - 500)) {
        this._glide = 0;
        this.head.set(end, { moving: true });
        this.head.rest();
        return;
      }
      this.head.set(at, { moving: true, speed: speed * k });
      this._glide = requestAnimationFrame(step);
    };
    this._glide = requestAnimationFrame(step);
  }

  /** Load what the end of a slide will show. */
  landing(t) {
    const f = this.house.frames;
    for (const c of this.film ? [this.film] : this.cameras.map((x) => x.id)) {
      f.around(c, "h", t / 1000, 0, 2);
      f.around(c, "1", t / 1000, 0, 2);
      f.around(c, "2", t / 1000, 0, 3);
    }
  }

  /** Glide to a moment (a tap). */
  glideTo(t) {
    const from = this.head.now();
    const end = Math.min(t, Date.now());
    this.landing(end);
    cancelAnimationFrame(this._glide);
    const t0 = performance.now();
    const { jumps } = this.head;
    const step = (now) => {
      if (this.head.jumps !== jumps) {
        this._glide = 0;
        return;
      }
      const p = clamp((now - t0) / 260, 0, 1);
      const k = 1 - (1 - p) ** 3;
      if (p >= 1) {
        this._glide = 0;
        this.head.go(end);
        return;
      }
      this.head.set(from + (end - from) * k, { moving: true, speed: ((end - from) * 3 * (1 - p) ** 2) / 260 });
      this._glide = requestAnimationFrame(step);
    };
    this._glide = requestAnimationFrame(step);
  }

  /** Where the track begins, along it (see _at). */
  _origin() {
    const r = this.getBoundingClientRect();
    return this.turn === 90 ? r.top : this.turn === -90 ? -r.bottom : r.left;
  }

  _tap(x, e) {
    const at = x - this._origin();
    const hit = this._hits.filter((h) => Math.abs(h.x - at) < BADGE * 0.8).sort((a, b) => Math.abs(a.x - at) - Math.abs(b.x - at))[0];
    if (hit) {
      this.dispatchEvent(new CustomEvent("hc-event", { detail: hit, bubbles: true, composed: true }));
      return;
    }
    this.glideTo(this.head.now() + ((at - this.w / 2) * this.span) / this.w);
    e.preventDefault();
  }

  _wheel(e) {
    e.preventDefault();
    if (e.ctrlKey || e.altKey) {
      this.zoomTo(this.span * (e.deltaY > 0 ? 1.15 : 0.87));
      return;
    }
    const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    cancelAnimationFrame(this._glide);
    this.head.set(this.head.now() + (d * this.span) / this.w, { moving: true, speed: (d * this.span) / this.w / 16 });
    clearTimeout(this._wheelEnd);
    this._wheelEnd = setTimeout(() => this.head.rest(), 140);
  }

  _key(e) {
    const step = { ArrowLeft: -10e3, ArrowRight: 10e3, PageUp: -600e3, PageDown: 600e3 }[e.key];
    if (step) this.head.go(this.head.now() + step * (e.shiftKey ? 6 : 1));
    else if (e.key === "End") this.head.goLive();
    else if (e.key === "+" || e.key === "=") this.zoomTo(this.span / 1.5);
    else if (e.key === "-") this.zoomTo(this.span * 1.5);
    else return;
    e.preventDefault();
    e.stopPropagation();
  }

  zoomTo(span) {
    this.span = savedSpan = clamp(span, MIN_SPAN, MAX_SPAN);
    this.redraw();
  }

  // ── drawing it ──────────────────────────────────────────────────────

  _draw() {
    if (!this.head) return;
    const t = this.head.now();
    const at = this._time(t - this.span / 2);
    if (!at) return;
    const { ctx, top, edge } = at;
    const { w, h } = this;
    if (edge < w) {
      ctx.fillStyle = "#e5484d";
      ctx.fillRect(edge - 1, top - 4, 2, h - top + 4);
    }
    // The playhead.
    ctx.fillStyle = "#fff";
    ctx.shadowColor = "rgba(0,0,0,.8)";
    ctx.shadowBlur = 4;
    ctx.fillRect(w / 2 - 1.25, top - 6, 2.5, h - top + 6);
    ctx.beginPath();
    ctx.moveTo(w / 2 - 6, top - 9);
    ctx.lineTo(w / 2 + 6, top - 9);
    ctx.lineTo(w / 2, top - 1);
    ctx.fill();
    ctx.shadowBlur = 0;
    if (!this.head.moving) {
      this.setAttribute("aria-valuenow", String(Math.round(t / 1000)));
      this.setAttribute("aria-valuetext", new Date(t).toLocaleString());
    }
  }

  /** The time from `left` (ms) on: the film, the hours above it, what happened. -> how to draw more on it, or null. */
  _time(left) {
    const c = this.renderRoot?.querySelector("canvas");
    if (!c || !this.w || !this.house) return null;
    const ctx = c.getContext("2d");
    const { w, h, span } = this;
    const px = w / span;
    const X = (ms) => (ms - left) * px;
    ctx.setTransform(this._dpr, 0, 0, this._dpr, 0, 0);
    ctx.fillStyle = "#16181c";
    ctx.fillRect(0, 0, w, h);
    const top = 22;
    const band = h - top - 8;
    const edge = Math.min(w, X(Date.now()));
    if (this.film) this._film(ctx, left, X, top, band, edge);
    if (edge < w) {
      ctx.fillStyle = "#0b0c0e"; // nothing after now
      ctx.fillRect(edge, 0, w - edge, h);
    }
    this._ticks(ctx, left, left + span, X, top, h, edge);
    this._events(ctx, left, left + span, X, top, band, h);
    return { ctx, X, top, band, edge };
  }

  _film(ctx, left, X, top, band, edge) {
    const frames = this.house.frames;
    const cam = this.house.byId.get(this.film);
    if (!cam) return;
    const [cw, ch] = cam.cells["2"];
    const least = ((band * cw) / ch / this.w) * this.span * 0.85; // a picture is about its own shape wide
    const step = FILM.find((s) => s >= least) || FILM[FILM.length - 1];
    const level = step < 60e3 ? "2" : step < 300e3 ? "1" : this.span <= 9 * 3600e3 ? "h" : "o";
    for (let at = Math.floor(left / step) * step; at < left + this.span; at += step) {
      const x = X(at);
      if (x > edge) break;
      const wide = Math.min(X(at + step), edge) - x;
      const p = frames.still(this.film, at / 1000, level);
      ctx.fillStyle = "#1f2227";
      ctx.fillRect(x, top, wide - 1, band);
      if (!p) continue;
      ctx.save();
      ctx.beginPath();
      ctx.rect(x, top, wide - 1, band);
      ctx.clip();
      drawCut(ctx, p, x, top, X(at + step) - x - 1, band, true);
      ctx.restore();
    }
    const g = ctx.createLinearGradient(0, top, 0, top + band);
    g.addColorStop(0, "rgba(0,0,0,.45)");
    g.addColorStop(0.5, "rgba(0,0,0,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, top, Math.max(0, edge), band);
  }

  _ticks(ctx, from, to, X, top, h, edge) {
    const step = TICKS.find((s) => (s / this.span) * this.w >= (s < 60e3 ? 84 : 64)) || TICKS[TICKS.length - 1];
    ctx.font = "500 11px Roboto, system-ui, sans-serif";
    ctx.textBaseline = "middle";
    ctx.textAlign = "center";
    // From the local midnight, so the ticks sit on whole hours in any time zone.
    for (let d = startOfDay(from); d < to; d = addDays(d, 1)) {
      const next = addDays(d, 1);
      for (let at = d; at < next && at < to; at += step) {
        const x = X(at);
        if (x < -60 || x > Math.min(edge, this.w + 60)) continue;
        const midnight = at === d;
        ctx.fillStyle = midnight ? "rgba(255,255,255,.55)" : "rgba(255,255,255,.16)";
        ctx.fillRect(Math.round(x), top - 3, 1, midnight ? h - top + 3 : 3);
        ctx.fillStyle = midnight ? "#fff" : "#9aa3af";
        const label = midnight ? day(at, this.locale) : at % 60e3 ? clockS(at, this.locale) : tick(at, this.locale);
        ctx.fillText(label, x, 9);
      }
    }
  }

  _events(ctx, from, to, X, top, band, h) {
    const hits = [];
    const many = this.cameras.length > 1;
    const shown = [];
    for (const cam of this.told || this.cameras) {
      const list = this.house.eventsBetween(cam.id, from - (this.film ? 3600e3 : 60e3), to + 60e3);
      for (const e of list) {
        const d = describe(e.kind);
        if (hidden.has(d.type)) continue;
        if (passes(e.kind, this.pressed)) shown.push({ x: X(e.t), camera: cam.id, event: e, d });
        else if (quiet.has(d.type) && !e.s) {
          ctx.fillStyle = "rgba(138,148,163,.75)";
          ctx.fillRect(X(e.t) - 1, h - 6, 2, 4);
        }
        if (this.film && (e.s || !e.files)) { // how long it lasted
          ctx.fillStyle = d.color;
          ctx.fillRect(X(e.t), h - 6, Math.max(2, (e.s * 1000 * this.w) / this.span), 4);
        }
      }
    }
    if (many && !this.film) {
      // Everybody's events: a bar each, so a busy minute looks busy.
      for (const s of shown) {
        ctx.fillStyle = s.d.color;
        ctx.globalAlpha = 0.35;
        ctx.fillRect(s.x - 1.5, top + 4, 3, band - 6);
      }
      ctx.globalAlpha = 1;
    }
    shown.sort((a, b) => a.x - b.x);
    // Badges that would lie on each other become one, with the more telling icon.
    for (const s of shown) {
      const last = hits[hits.length - 1];
      if (last && s.x - last.x < BADGE * 0.9) {
        if (RANK[s.d.type] < RANK[last.d.type]) Object.assign(last, s, { x: last.x });
        last.more = (last.more || 1) + 1;
      } else hits.push({ ...s });
    }
    const y = this.film ? top + band - BADGE / 2 - 3 : top + band / 2;
    for (const s of hits) {
      if (s.x < -BADGE || s.x > this.w + BADGE) continue;
      ctx.drawImage(this._icon(s.d), s.x - BADGE / 2 - 2, y - BADGE / 2 - 2, BADGE + 4, BADGE + 4);
    }
    this._hits = hits;
  }

  /** An event's badge, drawn once. */
  _icon(d) {
    const key = d.icon + d.color;
    let c = this._icons.get(key);
    if (!c) {
      const s = 3;
      c = document.createElement("canvas");
      c.width = c.height = (BADGE + 4) * s;
      const g = c.getContext("2d");
      g.scale(s, s);
      g.translate(BADGE / 2 + 2, BADGE / 2 + 2);
      g.shadowColor = "rgba(0,0,0,.6)";
      g.shadowBlur = 3;
      g.fillStyle = d.color;
      g.beginPath();
      g.arc(0, 0, BADGE / 2, 0, 7);
      g.fill();
      g.shadowBlur = 0;
      g.fillStyle = "#101214";
      const k = (BADGE * 0.7) / 24;
      g.scale(k, k);
      g.translate(-12, -12);
      g.fill(new Path2D(d.icon));
      this._icons.set(key, c);
    }
    return c;
  }

  render() {
    return html`<canvas></canvas>`;
  }
}
customElements.get("hc-track") || customElements.define("hc-track", HcTrack);
