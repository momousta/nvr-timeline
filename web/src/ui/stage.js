/**
 * <hc-stage>: one camera's picture. The same element is a tile in the grid, the big view and full screen. Layers, from the
 * bottom: the time track's picture (a canvas, always there), the live stream, the recorder's recording. The upper ones only
 * show once they have a picture, so there is never a black gap or a spinner.
 *
 * Properties: hass, house, head (Playhead), camera, big, quality ("sub" Low | "main" High), sound, cover (fill the box),
 * turn (degrees the whole view is turned), asleep (something covers it: no live stream), exact (while the moment is moved,
 * the recording's own frame of it, where that is loaded), still (a picture's address, shown instead of the time track's: what
 * happened there has no video), awake (a tile that may wake a sleeping camera up: somebody opened the page for this one).
 * Events: hc-swipe { dir }, hc-tap, hc-skip { s }, hc-state (live or recording changed).
 */
import { LitElement, css, html, nothing } from "lit";

import { clamp } from "../core/ha.js";
import { Film } from "../core/film.js";
import { drawCut } from "../core/frames.js";
import { last } from "../core/keep.js";
import { describe } from "../core/kinds.js";
import { Live } from "../core/live.js";
import { OtherLive } from "../core/live-other.js";
import { Recording } from "../core/record.js";
import { unlock, views } from "../core/unlock.js";
import { clock, day } from "../util/time.js";
import { unturn } from "../util/landscape.ts";
import { icon } from "./icon.js";

const MAX_ZOOM = 8;
const TAP_MS = 280;
const LIVE_LINGER_MS = 8000; // back to live within this: the stream is still open
const STAMP = 0.05; // the edge with the date and name on the pictures of a camera of the user's own go2rtc (views.py): a tile has its own name, and round corners cut these
const LAST_S = 26 * 3600; // so far back its last picture still stands for it while it sleeps
const STALE_S = 90; // a picture this much older than the moment shown says its own time
const LOST_MS = 12_000; // no live picture for this long: say so
const GONE_MS = 4000; // the same when there was one before
const SPARSE_S = 3600; // a camera without a recorder has a picture now and then: one that is at most this much older stands for a moment
const BRIEF_MS = 60_000; // so long a camera that is `brief` (core/more.js) is live on the page with all of them

export class HcStage extends LitElement {
  static properties = {
    hass: { attribute: false },
    house: { attribute: false },
    head: { attribute: false },
    camera: { attribute: false },
    big: { type: Boolean, reflect: true },
    quality: { type: String },
    sound: { type: Boolean },
    cover: { type: Boolean, reflect: true },
    turn: { type: Number },
    asleep: { attribute: false },
    exact: { type: Boolean },
    still: { type: String },
    awake: { type: Boolean },
    _live: { state: true },
    _rec: { state: true },
    _note: { state: true },
    _lost: { state: true },
    _zoom: { state: true },
    _onFrame: { state: true },
  };

  static styles = css`
    :host { display: block; position: relative; overflow: hidden; background: #0b0c0e; container-type: size; contain: strict; }
    :host([big]) { touch-action: pan-y; user-select: none; -webkit-user-select: none; }
    .media, canvas, .layer { position: absolute; inset: 0; width: 100%; height: 100%; }
    .media { transform-origin: 50% 50%; }
    .media.zoomed { will-change: transform; }
    video { position: absolute; left: 50%; top: 50%; width: 100%; height: 100%; transform: translate(-50%, -50%); object-fit: contain; opacity: 0; pointer-events: none; }
    :host([cover]) video { object-fit: cover; }
    img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; background: #0b0c0e; }
    .r90 video { width: 100cqh; height: 100cqw; transform: translate(-50%, -50%) rotate(90deg); }
    .r180 video { transform: translate(-50%, -50%) rotate(180deg); }
    .r270 video { width: 100cqh; height: 100cqw; transform: translate(-50%, -50%) rotate(270deg); }
    .show { opacity: 1 !important; }
    video.show { transition: opacity 0.18s; }
    .note { position: absolute; right: 8px; bottom: 8px; padding: 3px 8px; border-radius: 8px; background: rgba(0,0,0,.62); color: #fff; font: 500 12px/1.3 Roboto, system-ui, sans-serif; pointer-events: none; }
    .none { position: absolute; inset: 0; display: grid; place-content: center; text-align: center; color: #8a94a3; font: 500 13px/1.4 Roboto, system-ui, sans-serif; padding: 16px; pointer-events: none; }
    .err { position: absolute; left: 50%; bottom: 10px; transform: translateX(-50%); max-width: 86%; padding: 6px 12px; border-radius: 10px; background: rgba(0,0,0,.72); color: #fff; font: 500 13px/1.35 Roboto, system-ui, sans-serif; text-align: center; pointer-events: none; }
    .skip { position: absolute; top: 50%; transform: translateY(-50%); padding: 8px 14px; border-radius: 999px; background: rgba(0,0,0,.55); color: #fff; font: 600 15px Roboto, system-ui, sans-serif; pointer-events: none; }
    .seen { position: absolute; top: 8px; right: 8px; display: flex; gap: 4px; pointer-events: none; }
    .seen span { display: grid; place-items: center; width: 24px; height: 24px; border-radius: 50%; color: #101214; }
    .seen svg { width: 16px; height: 16px; }
    :host(:not([big])) .note { font-size: 11px; padding: 2px 6px; right: 6px; top: 6px; bottom: auto; }
  `;

  constructor() {
    super();
    this.quality = "sub";
    this.sound = false;
    this.turn = 0;
    this.still = "";
    this._live = "idle";
    this._rec = "idle";
    this._note = "";
    this._zoom = { s: 1, x: 0, y: 0 };
    this._seen = true;
    this._ptrs = new Map();
  }

  connectedCallback() {
    super.connectedCallback();
    views.add(this);
    this._size = new ResizeObserver(() => this._resize());
    this._size.observe(this);
    this._inView = new IntersectionObserver((e) => {
      this._seen = e[e.length - 1].isIntersecting;
      this._sync();
    }, { rootMargin: "120px" });
    this._inView.observe(this);
    this._onVisible = () => {
      this._rest(false);
      this._sync();
    };
    document.addEventListener("visibilitychange", this._onVisible);
    this._subscribe();
    if (this.hasUpdated) this._sync();
  }

  /** Often the tap that opened this view is still on: its videos may start by themselves then. */
  firstUpdated() {
    unlock(this.renderRoot.querySelectorAll("video"));
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    views.delete(this);
    this._size.disconnect();
    this._inView.disconnect();
    document.removeEventListener("visibilitychange", this._onVisible);
    this._subs?.forEach((off) => off());
    this._subs = null;
    clearTimeout(this._linger);
    clearTimeout(this._hope);
    this._hope = 0;
    this._rest(false);
    this.live?.close();
    this.rec?.stop();
    cancelAnimationFrame(this._raf);
    this._raf = 0;
  }

  _subscribe() {
    this._subs?.forEach((off) => off());
    this._subs = this.isConnected && this.head && this.house
      ? [this.head.changed.on(() => this._moved()), this.house.changed.on(() => this.redraw())]
      : null;
  }

  willUpdate(changed) {
    if (changed.has("camera") && changed.get("camera") && changed.get("camera").id !== this.camera?.id) {
      this.live?.close();
      this.rec?.stop();
      this._zoom = { s: 1, x: 0, y: 0 };
      this._note = "";
    }
  }

  updated(changed) {
    if (changed.has("head") || changed.has("house")) this._subscribe();
    if (changed.has("camera") || changed.has("cover") || changed.has("big")) this._resize();
    if (changed.has("asleep") && !this.asleep) this._rest(false);
    if (["camera", "quality", "asleep", "head", "hass"].some((k) => changed.has(k))) this._sync();
    if (changed.has("sound")) this._volume();
  }

  // ── what to show ────────────────────────────────────────────────────

  get _wantsLive() {
    if (!this.big && !this.awake && (this.camera?.battery || this._rested)) return false;
    return !!(this.isConnected && this.hass && this.camera && this.head?.live && this._seen && !this.asleep && !document.hidden);
  }

  /** A tile that is live only for a while has been, or (false) may be again: somebody came back to the page. */
  _rest(on) {
    clearTimeout(this._brief);
    this._brief = 0;
    this._rested = on;
  }

  /** The live connection for this kind of camera, open or not. */
  get line() {
    const Kind = this.camera.other ? OtherLive : Live;
    if (this.live && this.live.constructor !== Kind) {
      this.live.close();
      this.live = null;
    }
    return (this.live ||= new Kind(this.renderRoot.querySelector("video.live"), {
      onState: (s) => {
        this._live = s;
        this._ask();
        if (this.camera.film && !this.camera.other && (s === "playing" || s === "idle")) this.house.soon(); // its recording began, or is saved
        this._patience();
        this.redraw();
        this._tell();
      },
    }));
  }

  /** The phone lets nothing start without a tap (core/unlock.js). */
  _ask() {
    const live = this.head?.live;
    const waits = live ? !["idle", "playing"].includes(this._live) : this._rec === "paused";
    this._set("_tapToPlay", waits && !!this.renderRoot.querySelector(live ? "video.live" : "video.rec")?.refused);
  }

  /** Open or close the live stream for the moment on the playhead. */
  _sync() {
    if (!this.renderRoot) return;
    if (this._wantsLive) {
      clearTimeout(this._linger);
      this._linger = 0;
      if (this.camera.brief && !this.big) this._brief ||= setTimeout(() => {
        this._rest(true);
        this._sync();
      }, BRIEF_MS);
      if (!this.renderRoot.querySelector("video.live")) return;
      const c = this.camera;
      const high = this.quality === "main" && c.hd;
      const { line } = this;
      this._volume();
      line.open(high ? c.hd : c.live, { alt: high ? c.live : c.alt || "", silent: !this.big, rtc: c.rtc, h265: high ? c.h265 : !!c.alt });
    } else if (this.live && this.live.state !== "idle" && !this._linger) {
      this._linger = setTimeout(() => {
        this._linger = 0;
        if (!this._wantsLive) this.live.close();
      }, this._rested || !this._seen || this.asleep || document.hidden ? 1500 : LIVE_LINGER_MS);
    }
    this._patience();
    this.redraw();
  }

  /** No live picture for a while: say so, rather than leave a black or old picture up as if it were now. */
  _patience() {
    if (this._wantsLive && this.live?.state !== "playing")
      this._hope ||= setTimeout(() => {
        this._lost = true;
        this.redraw();
      }, this.live?.state === "waiting" ? GONE_MS : LOST_MS);
    else {
      clearTimeout(this._hope);
      this._hope = 0;
      this._lost = false;
    }
  }

  _moved() {
    if (this.head.live !== this._wasLive) {
      this._wasLive = this.head.live;
      this._sync();
      this.requestUpdate();
    }
    if (this.exact && this.head.moving !== this._wasMoving) {
      this._wasMoving = this.head.moving;
      this.requestUpdate();
    }
    // Live again, or sliding: the recording ends, or it would go on unseen, with its sound.
    if ((this.head.moving || this.head.live) && this.rec && this.rec.state !== "idle") {
      if (this.exact && this.head.moving) this._set("_onFrame", this.rec.show(this.head.t));
      else this.rec.stop();
    }
    this.redraw(this.head.moving);
  }

  /** There is at most a video of an event here. */
  get _films() {
    return this.head.live ? !!this.camera.film : this.house.films(this.camera.id, this.head.now());
  }

  /** Play the recording from a moment (the big view, at rest): the recorder's, or a video the app has made. */
  play(ms, quality) {
    const Kind = this.camera.film || this.house.films(this.camera.id, ms) ? Film : Recording;
    if (this.rec && this.rec.constructor !== Kind) this.rec.stop();
    this._players ||= new Map();
    if (!this._players.has(Kind)) this._players.set(Kind, new Kind(this.renderRoot.querySelector("video.rec"), () => {
      this._rec = this.rec.state;
      this._ask();
      this.redraw();
      this._tell();
    }, (cam, t) => this.house.videoAt(cam, t)));
    this.rec = this._players.get(Kind);
    this._volume();
    this.rec.play(this.hass, this.camera, ms, quality);
  }

  _volume() {
    for (const v of this.renderRoot?.querySelectorAll("video") || []) {
      // Where the browser wants a tap first, unmuting without one would stop the picture too.
      v.muted = !this.sound || (v.classList.contains("live") && !!this.live?.blocked);
    }
    this.live?.setSound(this.sound);
    this._duck();
  }

  /** The viewer tapped: sound is allowed now. */
  unblock() {
    if (!this.live?.blocked) return;
    this.live.blocked = false;
    this._volume();
    this.live.video.play().catch(() => {});
    this.requestUpdate();
  }

  /** While we speak, the camera sends our own voice back: turn it down. */
  duck(on) {
    if (this._ducked === on) return;
    this._ducked = on;
    this._duck();
  }

  _duck() {
    const v = this.renderRoot?.querySelector("video.live");
    if (!v) return;
    v.volume = this._ducked ? 0.06 : 1;
    if (this.sound && /iP(hone|ad|od)/.test(navigator.userAgent)) v.muted = !!this._ducked; // iOS has no volume control
  }

  _tell() {
    this.dispatchEvent(new CustomEvent("hc-state", { bubbles: true, composed: true }));
  }

  // ── the time track's picture ──────────────────────────────────────────

  _resize() {
    const c = this.renderRoot?.querySelector("canvas");
    if (!c || !this.camera) return;
    const dpr = Math.min(this.big ? 3 : 2, window.devicePixelRatio || 1);
    const w = this.offsetWidth;
    const h = this.offsetHeight;
    if (!w || !h) return;
    // Never larger than about twice the pictures: more pixels would only cost memory.
    const [cw, ch] = this.camera.cells["2"];
    const k = Math.min(1, (2.2 * Math.max(cw, ch)) / (Math.max(w, h) * dpr));
    this._k = dpr * k;
    c.width = Math.round(w * this._k);
    c.height = Math.round(h * this._k);
    this.redraw();
  }

  /** `now`: a step of the track, which runs in its own animation frame. Anything else (a picture that loaded) waits for one. */
  redraw(now = false) {
    if (now) {
      cancelAnimationFrame(this._raf);
      this._raf = 0;
      this._draw();
    } else this._raf ||= requestAnimationFrame(() => {
      this._raf = 0;
      this._draw();
    });
  }

  _draw() {
    const c = this.renderRoot?.querySelector("canvas");
    if (!c?.width || !this.camera || !this.house?.live || !this.head) return;
    const { id: cam, other, past } = this.camera;
    const film = this._films;
    if (film && (this.head.live || !past)) return this._drawLast(c);
    const { frames } = this.house;
    const t = this.head.now() / 1000;
    let p = null;
    let note = "";
    let some = frames.has(cam, t); // is there a picture of this moment?
    const older = (at) => `${day(at * 1000, this.hass?.locale) === day(t * 1000, this.hass?.locale) ? "" : `${day(at * 1000, this.hass?.locale)} `}${clock(at * 1000, this.hass?.locale)}`;
    if (this.head.live) {
      if (this.live?.state === "playing") {
        this._set("_note", "");
        return;
      }
      const last = frames.latest(cam, t);
      if (last) p = frames.cell(cam, last.level, last.cell, 0) || frames.pick(cam, last.t, "h", 1);
      if (p && (this._lost || t - p.t > STALE_S)) note = clock(p.t * 1000, this.hass?.locale);
    } else if (film) {
      p = this._before(t, other ? SPARSE_S : LAST_S);
      some = p !== undefined;
      if (p && !this.head.moving && t - p.t > STALE_S) note = older(p.t);
    } else {
      const prio = this.big ? 0 : 1;
      if (this.head.moving) p = frames.slide(cam, t, this.head.want(), this.head.speed, (this._slide ||= {}), prio);
      else {
        this._slide = null;
        p = frames.pick(cam, t, "2", prio);
        const here = `${cam}/${Math.floor(t / 600)}`;
        if (p?.final && this._ready !== here) {
          this._ready = here;
          frames.ready(cam, t, this.big);
        }
      }
      if (p && !this.head.moving && t - p.t > STALE_S) note = older(p.t);
    }
    const ctx = c.getContext("2d", { alpha: false });
    if (p) {
      this._blank = false;
      if (!this.cover) {
        ctx.fillStyle = "#0b0c0e";
        ctx.fillRect(0, 0, c.width, c.height);
      }
      ctx.imageSmoothingQuality = this.head.moving ? "low" : "high";
      drawCut(ctx, p, 0, 0, c.width, c.height, this.cover, film && !other ? STAMP : 0);
    } else if (!some || this._blankCam !== cam) {
      // Nothing was recorded then (or another camera's picture is still there): never leave an old picture up.
      ctx.fillStyle = "#0b0c0e";
      ctx.fillRect(0, 0, c.width, c.height);
      this._blank = !this.head.live && !some;
    }
    this._blankCam = cam;
    this._set("_note", note);
    this._set("_none", this._blank && !this.head.moving ? this._why() : "");
  }

  /** A camera without a recorder: its last picture before a moment (s); null while that is loading, undefined: there is none. */
  _before(t, back = SPARSE_S) {
    const { frames } = this.house;
    const levels = this.head.moving ? [this.head.want() === "o" ? "o" : "h"] : frames.fine.filter((l) => l !== "o"); // (the overview's may be from 15 minutes later)
    const at = frames.latest(this.camera.id, t, back, levels);
    return at ? frames.cell(this.camera.id, at.level, at.cell, this.big ? 0 : 1) || null : undefined;
  }

  /** A camera that isn't the recorder's, now: its last picture, until it is live. One without a past here has no other one. */
  _drawLast(c) {
    const { live } = this.head;
    if (live && this.live?.state === "playing") {
      this._set("_note", "");
      this._set("_none", "");
      return;
    }
    let p = live && last(this.camera.id, () => this.redraw());
    if (p) p = { ...p, sx: 0, sy: 0, sw: p.image.width, sh: p.image.height };
    const { other, past } = this.camera;
    if (live && past) {
      const kept = this._before(Date.now() / 1000, other ? SPARSE_S : LAST_S);
      if (kept && kept.t * 1000 > (p?.t || 0)) p = { ...kept, t: kept.t * 1000 };
    }
    const ctx = c.getContext("2d", { alpha: false });
    ctx.fillStyle = "#0b0c0e";
    ctx.fillRect(0, 0, c.width, c.height);
    if (p?.sw) drawCut(ctx, p, 0, 0, c.width, c.height, this.cover, other ? 0 : STAMP);
    const old = p && Date.now() - p.t > STALE_S * 1000;
    const on = old && day(p.t, this.hass?.locale);
    this._set("_note", old ? `${on === day(Date.now(), this.hass?.locale) ? "" : `${on} `}${clock(p.t, this.hass?.locale)}` : "");
    this._set("_none", !live ? "Only live" : p || this._wantsLive ? "" : "Tap for live");
  }

  _why() {
    const since = this.house.live?.filling;
    return since && !this.camera.film && this.head.now() / 1000 > since ? "Still being filled in from the recorder" : "No picture of this time";
  }

  _set(key, v) {
    if (this[key] === v) return;
    this[key] = v;
    this.requestUpdate();
  }

  /** What is on screen as a canvas at its own size, upright, and its moment: { canvas, ms } or null. */
  shot() {
    const video = this._rec !== "idle" && this.rec?.status ? this.renderRoot.querySelector("video.rec") : this.live?.state === "playing" && this.head.live ? this.renderRoot.querySelector("video.live") : null;
    if (!video) {
      const p = this._films ? !this.head.live && this._before(this.head.now() / 1000) : this.house.frames.pick(this.camera.id, this.head.now() / 1000);
      if (!p) return null;
      const canvas = Object.assign(document.createElement("canvas"), { width: p.sw, height: p.sh });
      drawCut(canvas.getContext("2d"), p, 0, 0, p.sw, p.sh);
      return { canvas, ms: p.t * 1000 };
    }
    const { videoWidth: w, videoHeight: h } = video;
    if (!w) return null;
    const rot = this.camera.rotate || 0;
    const side = rot === 90 || rot === 270;
    const canvas = Object.assign(document.createElement("canvas"), { width: side ? h : w, height: side ? w : h });
    const ctx = canvas.getContext("2d");
    ctx.translate(canvas.width / 2, canvas.height / 2);
    ctx.rotate((rot * Math.PI) / 180);
    ctx.drawImage(video, -w / 2, -h / 2, w, h);
    return { canvas, ms: video.classList.contains("rec") ? this.rec.clock() : Date.now() };
  }

  // ── fingers on the picture (the big view) ───────────────────────────

  _frame() {
    const r = this.getBoundingClientRect();
    return { cx: r.left + r.width / 2, cy: r.top + r.height / 2, w: this.offsetWidth, h: this.offsetHeight };
  }

  _down(e) {
    if (!this.big || (e.pointerType === "mouse" && e.button)) return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    this._ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (this._ptrs.size === 1) this._g = { x: e.clientX, y: e.clientY, at: performance.now(), z: { ...this._zoom }, moved: false };
    else if (this._ptrs.size === 2) {
      const [a, b] = [...this._ptrs.values()];
      this._g = { pinch: true, d: Math.hypot(a.x - b.x, a.y - b.y) || 1, z: { ...this._zoom }, mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2 };
      clearTimeout(this._tapTimer);
    }
  }

  _move(e) {
    const p = this._ptrs.get(e.pointerId);
    const g = this._g;
    if (!p || !g) return;
    p.x = e.clientX;
    p.y = e.clientY;
    const f = this._frame();
    if (g.pinch && this._ptrs.size > 1) {
      const [a, b] = [...this._ptrs.values()];
      const s = clamp((g.z.s * Math.hypot(a.x - b.x, a.y - b.y)) / g.d, 1, MAX_ZOOM);
      const [ux, uy] = unturn(g.mx - f.cx, g.my - f.cy, this.turn);
      const [vx, vy] = unturn((a.x + b.x) / 2 - f.cx, (a.y + b.y) / 2 - f.cy, this.turn);
      this._zoomTo(s, vx - (s * (ux - g.z.x)) / g.z.s, vy - (s * (uy - g.z.y)) / g.z.s);
    } else if (!g.pinch) {
      if (Math.hypot(e.clientX - g.x, e.clientY - g.y) > 9) g.moved = true;
      if (g.moved && this._zoom.s > 1) {
        const [dx, dy] = unturn(e.clientX - g.x, e.clientY - g.y, this.turn);
        this._zoomTo(this._zoom.s, g.z.x + dx, g.z.y + dy);
      }
    }
  }

  _up(e) {
    const g = this._g;
    if (!this._ptrs.delete(e.pointerId) || !g) return;
    if (g.pinch) {
      if (this._ptrs.size === 1) {
        const [p] = [...this._ptrs.values()];
        this._g = { x: p.x, y: p.y, at: performance.now(), z: { ...this._zoom }, moved: true, after: true };
      } else if (!this._ptrs.size) this._g = null;
      return;
    }
    if (this._ptrs.size) return;
    this._g = null;
    const [dx, dy] = unturn(e.clientX - g.x, e.clientY - g.y, this.turn);
    if (g.moved) {
      const far = Math.abs(dx) > Math.max(46, this.offsetWidth * 0.11) && Math.abs(dx) > Math.abs(dy) * 1.2;
      if (far && !g.after && this._zoom.s === 1) this._fire("hc-swipe", { dir: dx < 0 ? 1 : -1 });
      return;
    }
    if (e.type === "pointerup" && performance.now() - g.at < 500) this._tap(e);
  }

  /** The browser took the finger over (to scroll): a sideways swipe that began a little up or down still counts. */
  _touchEnd(e) {
    const t0 = this._touch;
    this._touch = null;
    const t = e.changedTouches?.[0];
    if (!t0 || !t || e.touches.length || this._zoom.s > 1 || !this._cancelled) return;
    const [dx, dy] = unturn(t.clientX - t0.x, t.clientY - t0.y, this.turn);
    if (Math.abs(dx) > Math.max(46, this.offsetWidth * 0.11) && Math.abs(dx) > Math.abs(dy)) this._fire("hc-swipe", { dir: dx < 0 ? 1 : -1 });
  }

  _tap(e) {
    const f = this._frame();
    const [x, y] = unturn(e.clientX - f.cx, e.clientY - f.cy, this.turn);
    const side = x < -f.w * 0.12 ? -1 : x > f.w * 0.12 ? 1 : 0;
    const now = performance.now();
    const playing = this._rec === "playing" || this._rec === "paused";
    if (playing && side && this._streak?.side === side && now < this._streak.until) {
      this._skip(side);
      return;
    }
    if (this._last && now - this._last.at < TAP_MS && Math.hypot(x - this._last.x, y - this._last.y) < 70) {
      clearTimeout(this._tapTimer);
      this._last = null;
      if (playing && side && this._zoom.s === 1) this._skip(side);
      else if (this._zoom.s > 1) this._zoomTo(1, 0, 0);
      else this._zoomTo(2.6, -1.6 * x, -1.6 * y);
      return;
    }
    this._last = { at: now, x, y };
    clearTimeout(this._tapTimer);
    this._tapTimer = setTimeout(() => {
      this._last = null;
      this._fire("hc-tap", {});
    }, TAP_MS);
  }

  _skip(side) {
    const now = performance.now();
    const on = this._streak?.side === side && now < this._streak.until;
    this._streak = { side, until: now + 800, s: (on ? this._streak.s : 0) + 10 };
    this._fire("hc-skip", { s: side * 10 });
    this.requestUpdate();
    clearTimeout(this._skipTimer);
    this._skipTimer = setTimeout(() => {
      this._streak = null;
      this.requestUpdate();
    }, 800);
  }

  _fire(name, detail) {
    this.dispatchEvent(new CustomEvent(name, { detail, bubbles: true, composed: true }));
  }

  /** Start zoomed in on the middle. */
  zoomBy(s) {
    this._zoomTo(s, 0, 0);
  }

  _zoomTo(s, x, y) {
    if (s <= 1.02) {
      this._zoom = { s: 1, x: 0, y: 0 };
      return;
    }
    const mx = (this.offsetWidth * (s - 1)) / 2;
    const my = (this.offsetHeight * (s - 1)) / 2;
    this._zoom = { s, x: clamp(x, -mx, mx), y: clamp(y, -my, my) };
  }

  _wheel(e) {
    if (!this.big || !e.ctrlKey) return;
    e.preventDefault();
    const f = this._frame();
    const z = this._zoom;
    const s = clamp(z.s * (e.deltaY > 0 ? 0.88 : 1.14), 1, MAX_ZOOM);
    const [ux, uy] = unturn(e.clientX - f.cx, e.clientY - f.cy, this.turn);
    this._zoomTo(s, ux - (s * (ux - z.x)) / z.s, uy - (s * (uy - z.y)) / z.s);
  }

  // ── drawing the element ─────────────────────────────────────────────

  render() {
    const c = this.camera;
    if (!c) return nothing;
    const z = this._zoom;
    const live = this.head?.live && this._live === "playing";
    const rec = !this.head?.live && (!this.head?.moving || this._onFrame) && !!this.rec?.status && (this._rec === "playing" || this._rec === "paused");
    const err = !this.big ? ""
      : this._tapToPlay ? "Tap to play. This phone is saving power: it starts no video by itself."
      : this.head?.live ? (this._lost ? this.live?.problem || "The camera isn't answering. Still trying…" : "")
      : this._rec === "error" ? this.rec.error.message : "";
    const note = !this.big && this._lost && this.head?.live ? [this._tapToPlay ? "Tap for live" : "No live video", this._note].filter(Boolean).join(" \u00b7 ") : this._note;
    const seen = this.head?.live ? Object.entries(c.detect || {}).filter(([k, id]) => k !== "motion" && this.hass?.states[id]?.state === "on") : [];
    return html`
      <div class="media r${c.rotate || 0} ${z.s > 1 ? "zoomed" : ""}" style=${z.s > 1 ? `transform:translate(${z.x}px,${z.y}px) scale(${z.s})` : ""}>
        <canvas></canvas>
        ${this.still && !this.head?.live ? html`<img alt="" src=${this.still} />` : nothing}
        <video class="live ${live ? "show" : ""}" playsinline muted></video>
        ${this.big ? html`<video class="rec ${rec ? "show" : ""}" playsinline muted></video>` : nothing}
      </div>
      ${this._none && !rec ? html`<div class="none">${err || this._none}</div>` : nothing}
      ${note && !rec && !live ? html`<div class="note">${note}</div>` : nothing}
      ${err && (rec || !this._none) ? html`<div class="err">${err}</div>` : nothing}
      ${seen.length ? html`<div class="seen">${seen.map(([k]) => {
        const d = describe(k);
        return html`<span style="background:${d.color}">${icon(d.icon)}</span>`;
      })}</div>` : nothing}
      ${this._streak ? html`<div class="skip" style=${this._streak.side < 0 ? "left:12%" : "right:12%"}>${this._streak.side < 0 ? "−" : "+"}${this._streak.s} s</div>` : nothing}
      ${this.big
        ? html`<div class="layer" style="touch-action:${z.s > 1 || this.turn ? "none" : "pan-y"}"
            @pointerdown=${this._down} @pointermove=${this._move} @pointerup=${this._up}
            @pointercancel=${(e) => { this._cancelled = true; this._ptrs.delete(e.pointerId); if (!this._ptrs.size) this._g = null; }}
            @touchstart=${{ handleEvent: (e) => { e.stopPropagation(); this._cancelled = false; this._touch = e.touches.length === 1 ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null; }, passive: true }}
            @touchmove=${{ handleEvent: (e) => e.stopPropagation(), passive: true }}
            @touchend=${(e) => { e.stopPropagation(); this._touchEnd(e); }}
            @wheel=${{ handleEvent: (e) => this._wheel(e), passive: false }}></div>`
        : nothing}
    `;
  }
}
customElements.get("hc-stage") || customElements.define("hc-stage", HcStage);
