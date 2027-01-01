/**
 * <nvr-cameras>: every camera on one page, live, over one time track. Slide the track and all of them show that
 * moment; tap one and it opens at it.
 *
 * On a dashboard (cards.js) `config` may say: `camera`, its page is this one's: it opens at once, at the moment the link says;
 * `bottom`: the height of a bar the dashboard keeps at the bottom of the screen.
 */
import { LitElement, css, html, nothing } from "lit";
import { mdiAlarmLight, mdiBellSleep, mdiFlashlight, mdiHistory, mdiLightbulbGroup } from "@mdi/js";

import { host } from "../core/ha.js";
import { under } from "../core/glow.js";
import { house } from "../core/house.js";
import { cleanUrl, parseLink } from "../core/link.js";
import { script, silence, sirenOn, soundSiren } from "../core/siren.js";
import { snoozedUntil } from "../core/snooze.js";
import { clock, day } from "../util/time.js";
import { bell, openAlerts } from "./alerts.js";
import { arrange } from "./arrange.js";
import { icon } from "./icon.js";
import { covered, isOpen, kept, open, playhead } from "./overlay.js";
import { chips, chooser, eventList, openCalendar, pressed, whenLine, writeMoment } from "./parts.js";
import { left } from "./setup.js";
import { look } from "./style.js";
import "./sheet.js";
import "./stage.js";
import "./track.js";

const SPEEDS = [60, 300, 900]; // seconds of time per second
const PAGE = 24;
const GLOW_PX = 5; // an event is under the line when it is so close to it on the track

const SIRENS_S = 60;

export class HomeCameras extends LitElement {
  static properties = { config: { attribute: false }, _playing: { state: true }, _speed: { state: true }, _limit: { state: true }, _ask: { state: true }, _choosing: { state: true }, hass: { attribute: false }, _size: { state: true, hasChanged: (a, b) => String(a) !== String(b) } };

  static styles = [look, css`
    :host { display: block; container: page / inline-size; background: var(--bg); --card: color-mix(in srgb, var(--bg), #fff 10%); }
    .page { padding: 6px 6px 0; }
    .grid { position: relative; margin: 0 auto 6px; }
    .tile { position: absolute; overflow: hidden; border-radius: 12px; background: #0b0c0e; text-align: left; }
    .tile hc-stage { position: absolute; inset: 0; }
    /* Something was seen there at this moment. Painted once; while the track moves it only fades. */
    .tile .glow { position: absolute; inset: 0; border-radius: inherit; pointer-events: none; opacity: 0; transition: opacity .45s; box-shadow: inset 0 0 0 3px, inset 0 0 20px 3px; }
    .tile .glow.on { opacity: 1; transition: none; }
    .tile .name { position: absolute; left: 0; right: 0; bottom: 0; padding: 16px 9px 6px; font-weight: 600; font-size: 13px; line-height: 1.15; background: linear-gradient(transparent, rgba(0,0,0,.66)); pointer-events: none; }
    .tile .marks { position: absolute; left: 6px; top: 6px; display: flex; gap: 5px; }
    .tile .marks button { width: 30px; height: 30px; border-radius: 50%; background: var(--on); color: #101214; display: grid; place-items: center; }
    .tile .marks .zz { background: #ffbf5c; color: #101214 !important; }
    .tile .marks svg { width: 18px; height: 18px; }
    .dock { position: sticky; bottom: var(--bottom, 0px); z-index: 3; margin: 0 -6px; padding: 0 8px 6px; background: linear-gradient(transparent, var(--bg) 10px); }
    .dock hc-track { height: 84px; border-radius: 12px; overflow: hidden; }
    .below { padding: 10px 2px calc(var(--bottom, 0px) + 16px); }
    .chips { margin-bottom: 10px; }
    .round.lit { background: var(--on); color: #101214; }
    .round.red { background: var(--live); }
    .ask { margin: 2px 2px 18px; font-size: 15px; color: #c9d0d9; }
    .problem { padding: 30px 14px; text-align: center; color: var(--dim); }
    .filling { display: flex; align-items: center; gap: 8px; margin: 0 4px 10px; color: var(--dim); font-size: 13px; line-height: 1.35; }
    .filling svg { flex: none; width: 18px; height: 18px; }
    .todo { display: flex; align-items: center; margin: 0 0 12px; border-radius: 14px; background: var(--card); }
    .todo button { display: flex; align-items: center; min-height: 54px; }
    .todo button:first-child { flex: 1; min-width: 0; gap: 12px; padding: 7px 0 7px 14px; text-align: left; }
    .todo .x { flex: none; width: 46px; justify-content: center; color: var(--dim); }
    .todo svg { flex: none; width: 22px; height: 22px; }
    .todo button:first-child svg { color: var(--accent); }
    .todo span { min-width: 0; }
    .todo b { display: block; font-size: 14px; font-weight: 600; }
    .todo small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12.5px; color: var(--dim); }
    .stale { padding: 6px 10px; margin-bottom: 6px; border-radius: 10px; background: #4a3a12; color: #ffe6a6; font-size: 13px; }
    @container page (min-width: 900px) {
      .page { padding: 12px 16px 0; }
      .tile .name { font-size: 14px; padding-left: 12px; }
      .dock { margin: 0; padding: 0 0 8px; }
      .dock hc-track { height: 92px; }
      .events { grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); }
    }
  `];

  constructor() {
    super();
    this.house = house();
    this.head = playhead();
    this._playing = false;
    this._speed = SPEEDS[0];
    this._limit = PAGE;
    this._ask = "";
  }

  connectedCallback() {
    super.connectedCallback();
    this._leave = this.house.use();
    this._subs = [
      this.head.changed.on((h) => this._moved(h)),
      this.house.changed.on((what) => {
        if (what !== "picture") this.requestUpdate();
        if (what === "live" && this.house.alone && !left.around) left.ask();
      }),
      host.changed.on((hass) => (this.hass = hass)),
      left.changed.on(() => this.requestUpdate()),
      covered.on(() => {
        this._opening = false;
        this.requestUpdate();
      }),
    ];
    this._second = setInterval(() => this.head.live && !isOpen() && this._write(), 500);
    this._onSize = () => (this._size = [this.clientWidth || innerWidth, innerHeight]);
    this._sizes = new ResizeObserver(this._onSize);
    this._sizes.observe(this);
    window.addEventListener("resize", this._onSize); // its height too
    this._onSize();
    this.hass = host.hass;
    const around = getComputedStyle(this).getPropertyValue("--primary-background-color"); // a dashboard's
    if (isDark(around)) this.style.setProperty("--bg", around);
    const mine = location.pathname; // a link to another page is that page's, also while this one still shows
    this._onGo = () => location.pathname === mine && this._link();
    window.addEventListener("location-changed", this._onGo);
    this._link();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    cancelAnimationFrame(this._glowing);
    this._glowing = 0;
    this._subs.forEach((off) => off());
    this._leave();
    clearInterval(this._second);
    this._sizes.disconnect();
    window.removeEventListener("resize", this._onSize);
    window.removeEventListener("location-changed", this._onGo);
    this._stop();
  }

  /**
   * This page is a camera's own, or the address says what to open: open it, once per visit. Home Assistant keeps a page
   * it has shown, and may build one twice while it loads, so the visit is marked in the history: a new link here opens
   * the camera again, Back shows the grid, and a reload with a camera open brings it back.
   */
  _link() {
    const link = parseLink(location.search);
    const state = history.state || {};
    const seen = state.hcSeen && (this._shown || !state.homeCameras || isOpen());
    this._shown = true;
    const was = link || seen ? null : kept(state.homeCameras);
    if (!link && !was && (seen || !this.config?.camera)) return;
    history.replaceState({ ...state, hcSeen: true }, "", link ? cleanUrl(location.href) : location.href);
    const target = was?.camera || this.config?.camera || link?.file?.cam;
    if (target) this._show(target, { link: link || was?.link || {} });
    else if (link?.answer) this.house.ready.then((h) => (h.cameras.find((c) => c.detect.visitor) ? this._show(h.cameras.find((c) => c.detect.visitor).id, { link }) : 0));
  }

  _moved(h) {
    if (h.moving && !this._playing) {
      const d = new Date(h.t).getDate();
      if (d !== this._day) {
        this._day = d;
        this.house.want(h.t);
        this._limit = PAGE;
        this.requestUpdate();
      }
    }
    if (h.live !== this._wasLive) {
      this._wasLive = h.live;
      this.requestUpdate();
    }
    this._write();
    this._glow();
  }

  /** The cameras that saw what lies under the track's line glow in its colour. Once per frame at most, and only what changes is touched. */
  _glow() {
    this._glowing ||= requestAnimationFrame(() => {
      this._glowing = 0;
      const t = this.head.now();
      const track = this.head.live ? null : this.renderRoot.querySelector("hc-track");
      const pad = track?.w ? Math.max(1500, (GLOW_PX * track.span) / track.w) : 0;
      this.renderRoot.querySelectorAll(".glow").forEach((el, i) => {
        const cam = this.house.cameras[i]?.id;
        let is = this._under.get(cam);
        if (pad && cam && (is?.pad !== pad || t < is.from || t >= is.to)) this._under.set(cam, (is = { ...under(this.house, cam, t, pad, pressed), pad }));
        const color = pad && cam && this.house.told.some((c) => c.id === cam) ? is.color : "";
        if (el.is === color) return;
        el.is = color;
        if (color) el.style.color = color;
        el.classList.toggle("on", !!color);
      });
    });
  }

  _write() {
    writeMoment(this.renderRoot, this.head, this.hass?.locale);
  }

  updated() {
    this._write();
    this._under = new Map(); // the events, the cameras or the filter may be others now
    this._glow();
  }

  goLive() {
    this._stop();
    this.head.goLive();
  }

  jump(t) {
    this._stop();
    this.house.want(t);
    this.head.go(t);
  }

  pickDay() {
    openCalendar(this);
  }

  filtersChanged() {
    this.requestUpdate();
    this.renderRoot.querySelector("hc-track")?.redraw();
  }

  openEvent(e) {
    this._show(e.cam, { event: e });
  }

  // ── time passing quickly ────────────────────────────────────────────

  _toggle() {
    if (this._playing) this._stop();
    else this._run();
  }

  _run() {
    if (this.head.live) this.head.set(Date.now() - 3600e3, { moving: true });
    this._playing = true;
    let last = performance.now();
    const { frames } = this.house;
    const step = (now) => {
      if (!this._playing || isOpen()) return this._stop();
      const t = this.head.t + (now - last) * this._speed;
      last = now;
      if (t >= Date.now() - 2000) return this.goLive();
      const level = this._speed > 400 ? "1" : "2";
      for (const c of this.house.recorded) frames.around(c.id, level, t / 1000 + this._speed * 2.5, 0, 3);
      this.head.set(t, { moving: true, speed: this._speed });
      this._raf = requestAnimationFrame(step);
    };
    this._raf = requestAnimationFrame(step);
  }

  _stop() {
    cancelAnimationFrame(this._raf);
    if (!this._playing) return;
    this._playing = false;
    this.head.rest();
  }

  // ── every light, every siren ────────────────────────────────────────

  _allLights() {
    const ids = this._lights().filter((id) => this.hass.states[id]);
    const on = ids.some((id) => this.hass.states[id].state === "on");
    if (!this.head.live) this.goLive();
    this.hass.callService("light", on ? "turn_off" : "turn_on", { entity_id: ids });
  }

  /** The cameras' own. One that the options give to a camera may be a room's light: that isn't for "all lights". */
  _lights() {
    return this.house.cameras.filter((c) => c.nvr !== null).map((c) => c.light).filter(Boolean);
  }

  _sirens() {
    if (this._sounding()) silence(this.hass, this.house.cameras);
    else this._ask = "sirens";
  }

  _soundAll() {
    this.renderRoot.querySelector("hc-sheet").close();
    if (!this.head.live) this.goLive();
    soundSiren(this.hass, this.house.cameras, SIRENS_S);
  }

  _sounding() {
    return this.house.cameras.some((c) => sirenOn(this.hass, c));
  }

  render() {
    const { house: h, hass } = this;
    if (!hass || !h.cameras.length) return html`<div class="page">${h.setup ? html`<hc-setup .setup=${h.setup} .problem=${h.problem}></hc-setup>` : html`<div class="problem">${h.problem}</div>`}</div>`;
    const lights = this._lights();
    const lit = lights.some((id) => hass.states[id]?.state === "on");
    const sirens = h.cameras.filter((c) => c.siren).length;
    const asleep = isOpen() || !!this._opening;
    const right = this._playing
      ? html`<button class="pill" @click=${() => (this._speed = SPEEDS[(SPEEDS.indexOf(this._speed) + 1) % SPEEDS.length])} aria-label="Speed">${this._speed / 60} min/s</button>`
      : html`${lights.length ? html`<button class="round ${lit ? "lit" : ""}" @click=${this._allLights} title="All lights" aria-label=${lit ? "Turn every camera light off" : "Turn every camera light on"}>${icon(mdiLightbulbGroup)}</button>` : nothing}
          ${sirens ? html`<button class="round ${this._sounding() ? "red" : ""}" @click=${this._sirens} title=${this._sounding() ? "Stop" : "All sirens"} aria-label=${this._sounding() ? "Stop every siren" : "All sirens (asks first)"}>${icon(mdiAlarmLight)}</button>` : nothing}
          ${bell(h, hass, { cls: "round" })}`;
    const at = this._places();
    const box = ([x, y, w, tall]) => `left:${x.toFixed(2)}px;top:${y.toFixed(2)}px;width:${w.toFixed(2)}px;height:${tall.toFixed(2)}px`;
    return html`<div class="page" style="--bottom:${Number(this.config?.bottom) || 0}px">
      ${h.setup ? html`<hc-setup .setup=${h.setup} .problem=${h.problem}></hc-setup>` : h.problem ? html`<div class="stale">${h.problem}</div>` : nothing}
      <div class="grid" style="width:${at.width.toFixed(2)}px;height:${at.height.toFixed(2)}px">${h.cameras.map((c) => html`
        <div class="tile" style=${box(at.boxes.get(c.id))} role="button" tabindex="0" aria-label=${c.name} @click=${() => this._show(c.id)} @keydown=${(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), this._show(c.id))}>
          <hc-stage cover .hass=${hass} .house=${h} .head=${this.head} .camera=${c} .asleep=${asleep}></hc-stage>
          <i class="glow"></i>
          <span class="name">${c.name}</span>
          ${this._marks(c)}
        </div>`)}</div>
      <div class="dock">
        ${whenLine(this, { playing: h.can.track ? this._playing : null, onPlay: () => this._toggle(), right })}
        ${h.can.track ? html`<hc-track .head=${this.head} .house=${h} .cameras=${h.recorded} .told=${h.told} .locale=${hass.locale} .pressed=${pressed} @hc-event=${(e) => this.openEvent(e.detail.event)}></hc-track>` : nothing}
      </div>
      ${h.can.track ? html`<div class="below">
        ${this._filling()}
        ${left.row()}
        ${chips(this, h.told)}
        ${h.can.events ? eventList(this, h.told, { limit: this._limit, names: true }) : nothing}
        ${this._more ? html`<button class="pill" style="margin:14px auto 0;display:flex" @click=${() => (this._limit += PAGE * 2)}>Show more</button>` : nothing}
      </div>` : nothing}
      ${chooser(this)}
      ${this._ask ? html`<hc-sheet fixed label="Sound every siren?" @hc-close=${() => (this._ask = "")}>
        <p class="ask">${script.id ? "All of them" : `All ${sirens} cameras that have one`}, for a minute or until you stop them. ${script.says}</p>
        <div class="btns"><button class="btn" @click=${() => this.renderRoot.querySelector("hc-sheet").close()}>Cancel</button><button class="btn red" @click=${this._soundAll}>${icon(mdiAlarmLight)}Sound them all</button></div>
      </hc-sheet>` : nothing}
    </div>`;
  }

  _places() {
    const { house: { cameras }, _size: size } = this;
    if (this._at?.cameras !== cameras || this._at.size !== size) this._at = { cameras, size, ...arrange(cameras, size[0] - (size[0] >= 900 ? 32 : 12), size[1]) };
    return this._at;
  }

  /** After the first start: the days before come from the recorder's recordings, which takes hours. */
  _filling() {
    const { first, filling, now } = this.house.live || {};
    if (!first) return nothing;
    const days = Math.round((now - filling) / 86400);
    const on = day(first * 1000, this.hass.locale);
    const some = now - first < 1e9 && now - first > 3600; // (1: nothing yet)
    return html`<div class="filling">${icon(mdiHistory)}<span>The last ${days === 1 ? "day is" : `${days} days are`} being filled in from the recorder.${some
      ? ` So far: back to ${/^(Today|Yesterday)$/.test(on) ? on.toLowerCase() : on}, ${clock(first * 1000, this.hass.locale)}.` : ""}</span></div>`;
  }

  /** On a tile: its light is on (a tap turns it off), its alerts are snoozed (a tap opens them). */
  _marks(c) {
    const { hass } = this;
    const lit = hass.states[c.light]?.state === "on";
    const until = snoozedUntil(this.house, c, hass);
    if (!lit && !until) return nothing;
    const press = (fn) => (e) => {
      e.stopPropagation();
      fn();
    };
    return html`<span class="marks">
      ${lit ? html`<button aria-label="Turn ${c.name}'s light off" @click=${press(() => hass.callService("light", "turn_off", { entity_id: c.light }))}>${icon(mdiFlashlight)}</button>` : nothing}
      ${until ? html`<button class="zz" aria-label="${c.name}: alerts snoozed until ${clock(until, hass.locale)}" @click=${press(() => openAlerts({ focus: c.id }))}>${icon(mdiBellSleep)}</button>` : nothing}
    </span>`;
  }

  /** Open a camera; the grid stays asleep under it. */
  _show(id, what) {
    this._stop();
    this._opening = true;
    open(id, what).catch((e) => {
      this._opening = false;
      this.requestUpdate();
      console.warn("nvr-timeline:", e.message);
    });
  }
}

/** A colour that light text can stand on. */
function isDark(color) {
  if (!color) return false;
  const ctx = document.createElement("canvas").getContext("2d");
  ctx.fillStyle = "#fff";
  ctx.fillStyle = color.trim(); // -> #rrggbb, whatever way it was written
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(ctx.fillStyle.slice(i, i + 2), 16));
  return 0.3 * r + 0.6 * g + 0.1 * b < 80;
}

customElements.get("nvr-cameras") || customElements.define("nvr-cameras", HomeCameras);
