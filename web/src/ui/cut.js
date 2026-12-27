/**
 * <hc-cut>: a part of a camera's recording to keep: choose from and to on the film, watch just that
 * part, download it. A layer over the camera, which stays where it was: the same picture and film, with a moment of its own.
 *
 * Properties: hass, house, camera, from, to (ms: to begin with), quality ("sub" | "main"), sound, turn.
 * Events: hc-close.
 */
import { LitElement, css, html, nothing } from "lit";
import { mdiChevronLeft, mdiDownload, mdiMinus, mdiPause, mdiPlay, mdiPlus, mdiVolumeHigh, mdiVolumeOff } from "@mdi/js";

import { LONGEST_S, NEWEST_MS, cancelCut, cuts, cutting, sizeOf, startCut } from "../core/cut.js";
import { clamp } from "../core/ha.js";
import { Layer, tooEarly } from "../core/layer.js";
import { Playhead } from "../core/playhead.js";
import { clockS, span } from "../util/time.js";
import { icon } from "./icon.js";
import { lowHigh, nativePicker, writeMoment } from "./parts.js";
import { look } from "./style.js";
import "./stage.js";
import { SHORTEST_MS } from "./trim.js";

const TAIL_MS = 3000; // the end was moved: watch the last seconds before it
const HOLD_MS = 420;
const NONE = new Set(); // every kind of event shows on this film
const HINT = "Drag an end. Hold it at the side for a longer part.";

export class HcCut extends LitElement {
  static properties = {
    hass: { attribute: false },
    house: { attribute: false },
    camera: { attribute: false },
    from: { type: Number },
    to: { type: Number },
    quality: { type: String },
    sound: { type: Boolean },
    turn: { type: Number },
    _note: { state: true },
    _bad: { state: true },
  };

  static styles = [look, css`
    :host { position: absolute; inset: 0; z-index: 4; display: flex; flex-direction: column; background: #0b0c0e; overflow: hidden; container: cut / size; }
    .bar { flex: none; display: flex; align-items: center; gap: 4px; height: 48px; padding: 0 6px; }
    .bar button { width: 44px; height: 44px; display: grid; place-items: center; border-radius: 50%; }
    .bar h1 { flex: 1; min-width: 0; margin: 0; font-size: 18px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bar small { margin-left: 8px; font-size: 14px; font-weight: 400; color: var(--dim); }
    .pic { position: relative; flex: 1; min-height: 0; }
    hc-stage { position: absolute; inset: 0; }
    .ctl { flex: none; width: 100%; max-width: 860px; margin: 0 auto; padding: 8px 10px calc(14px + env(safe-area-inset-bottom)); display: grid; gap: 10px 8px; align-items: center;
      grid-template: "left moment right" auto "trim trim trim" auto "ends ends ends" auto "note note note" auto "go go go" auto / 1fr auto 1fr; }
    .left { grid-area: left; display: flex; gap: 8px; }
    .moment { grid-area: moment; }
    .right { grid-area: right; justify-self: end; }
    .round { width: 40px; height: 40px; }
    .round.on { background: #fff; color: #101214; }
    hc-trim { grid-area: trim; border-radius: 12px; overflow: hidden; }
    .ends { grid-area: ends; position: relative; display: grid; grid-template-columns: 1fr 1fr; gap: 0 4px; }
    .end { display: grid; grid-template-columns: auto auto auto; justify-content: start; justify-items: center; align-items: center; }
    .end.to { justify-content: end; }
    .end small { grid-column: 1 / -1; font-size: 12px; color: var(--dim); }
    .end button { height: 38px; min-width: 34px; display: grid; place-items: center; border-radius: 10px; color: #c9d0d9; touch-action: manipulation; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
    .end button svg { width: 20px; height: 20px; }
    .end button.t { padding: 0 6px; font-size: 16px; font-weight: 600; font-variant-numeric: tabular-nums; background: var(--card); color: var(--text); white-space: nowrap; }
    .len { position: absolute; left: 50%; top: 0; transform: translateX(-50%); font-size: 16px; line-height: 17px; font-weight: 700; font-variant-numeric: tabular-nums; color: var(--accent); }
    .note { grid-area: note; min-height: 18px; margin: 0; text-align: center; font-size: 13px; color: var(--dim); }
    .note.bad { color: #ff9b9e; }
    .go { grid-area: go; display: flex; gap: 10px; justify-content: center; }
    .go .btn { flex: 1; max-width: 420px; height: 50px; font-size: 16px; }
    .go .btn small { font-size: 13px; font-weight: 500; opacity: 0.75; }
    .go .busy { background: linear-gradient(90deg, #2f6fb8 var(--p), #2c313a 0); font-variant-numeric: tabular-nums; cursor: default; }
    .go .stop { flex: none; }

    @container cut (max-width: 385px) {
      .end button { min-width: 28px; }
      .end button.t { padding: 0 4px; font-size: 15px; }
    }

    /* A phone held sideways: the picture above, one row of buttons below. */
    @container cut (max-height: 480px) {
      .bar { position: absolute; z-index: 2; left: 0; right: 0; background: linear-gradient(rgba(0,0,0,.55), transparent); }
      .ctl { max-width: none; padding: 6px max(12px, env(safe-area-inset-right)) calc(6px + env(safe-area-inset-bottom)) max(12px, env(safe-area-inset-left)); gap: 4px 12px; grid-template: "trim trim trim trim" auto "left ends right go" auto / auto 1fr auto auto; }
      hc-trim { height: 74px; }
      .moment, .note:not(.bad) { display: none; }
      .note.bad { grid-area: trim; z-index: 1; align-self: end; padding: 3px 8px; background: rgba(0,0,0,.8); }
      .ends { grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; }
      .end small { display: none; }
      .len { position: static; transform: none; text-align: center; overflow: hidden; }
      .go .btn { height: 42px; padding: 0 14px; font-size: 15px; }
      .go .btn small { display: none; }
      .ctl:has(.busy) .right { display: none; }
    }
    @container cut (max-height: 480px) and (max-width: 860px) {
      .end button { min-width: 28px; }
      .end button.t { padding: 0 4px; font-size: 15px; }
      .go .busy, .go .stop { padding: 0 10px; font-size: 13px; }
    }
    @container cut (max-height: 480px) and (max-width: 750px) {
      .go .go { padding: 0 12px; gap: 0; font-size: 0; }
    }
    @container cut (min-width: 700px) and (min-height: 481px) {
      hc-trim { height: 118px; }
      .bar { padding: 0 14px; }
    }
  `];

  constructor() {
    super();
    this.quality = "sub";
    this.sound = false;
    this.turn = 0;
    this.head = new Playhead();
    this.head.live = false;
    this._note = HINT;
    this._bad = false;
  }

  get stage() {
    return this.renderRoot?.querySelector("hc-stage");
  }

  connectedCallback() {
    super.connectedCallback();
    this._layer = new Layer({ gone: () => this.dispatchEvent(new CustomEvent("hc-close")) });
    this._layer.open();
    this._off = [this.head.changed.on(() => this._write()), cuts.on((c) => this._cutStep(c))];
    this._clock = setInterval(() => this._follow(), 100);
    this._onKey = (e) => {
      if (e.key !== " " || e.composedPath()[0]?.matches?.("button")) return;
      e.preventDefault();
      e.stopPropagation();
      this._toggle();
    };
    window.addEventListener("keydown", this._onKey, true);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._layer.end();
    this._off.forEach((off) => off());
    clearInterval(this._clock);
    clearTimeout(this._soon);
    this._release();
    window.removeEventListener("keydown", this._onKey, true);
  }

  willUpdate() {
    if (!this.hasUpdated) this.head.t = this.from;
  }

  firstUpdated() {
    this.house.want(this.from);
    this.stage.updateComplete.then(() => this._play(this.from));
    this._write();
  }

  /** Back to the camera. What is being read goes on: the file comes by itself. */
  close() {
    this._layer.close();
  }

  // ── watching it ─────────────────────────────────────────────────────

  _play(t) {
    clearTimeout(this._soon);
    this._over = false;
    this.head.go(t);
    this.stage?.play(t, this.quality);
  }

  _toggle() {
    const rec = this.stage?.rec;
    if (this._over || !rec || ["idle", "error"].includes(rec.state)) this._play(this.from);
    else rec.toggle();
  }

  /** The line on the film runs with the recording, which stops at the part's end. */
  _follow() {
    const rec = this.stage?.rec;
    if (this.head.moving || rec?.state !== "playing") return;
    const t = rec.clock();
    if (t < this.to) {
      this.head.set(t);
      return;
    }
    rec.video.pause();
    this._over = true;
    this.head.set(this.to);
  }

  _write() {
    writeMoment(this.renderRoot, this.head, this.hass?.locale);
  }

  _setQuality(q) {
    if (this.to - this.from > LONGEST_S[q] * 1000) {
      this._say(`High: ${LONGEST_S[q] / 60} minutes at most. Make the part shorter first.`, true);
      return;
    }
    this.quality = q;
    this._say(HINT);
    this._play(this.from);
  }

  // ── choosing it ─────────────────────────────────────────────────────

  /** An end moves, and the picture with it. At rest the part plays from there; for its end, the last seconds before it. */
  _moved({ from, to, end, moving }) {
    this.from = from;
    this.to = to;
    this._over = false;
    const longest = LONGEST_S[this.quality];
    this._say(to - from >= longest * 1000 ? `${this.quality === "main" ? "High" : "Low"}: ${longest / 60} minutes at most.` : HINT);
    const t = end === "to" ? to : from;
    if (moving) {
      clearTimeout(this._soon);
      this.head.set(t, { moving: true });
    } else {
      this.house.want(from);
      this.house.want(to);
      this._play(end === "to" ? Math.max(from, to - TAIL_MS) : from);
    }
  }

  /** One end to a moment; the other one gives way where it must. */
  _set(end, t, moving = false) {
    const longest = LONGEST_S[this.quality] * 1000;
    const newest = Math.floor((Date.now() - NEWEST_MS) / 1000) * 1000;
    const length = this.to - this.from;
    let { from, to } = this;
    if (end === "from") {
      from = Math.min(t, newest - SHORTEST_MS);
      if (from > to - SHORTEST_MS) to = Math.min(from + length, newest);
      to = Math.min(to, from + longest);
    } else {
      to = Math.min(t, newest);
      if (to < from + SHORTEST_MS) from = to - length;
      from = Math.max(from, to - longest);
    }
    this._moved({ from, to, end, moving });
  }

  /** A second earlier or later; held, one after the other. */
  _press(e, end, by) {
    if (e.button) return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    this._release();
    this._nudge(end, by);
    this._held = setTimeout(() => (this._held = setInterval(() => this._nudge(end, by), 80)), HOLD_MS);
  }

  _release() {
    clearTimeout(this._held);
    clearInterval(this._held);
    this._held = 0;
  }

  _nudge(end, by) {
    this._set(end, this[end] + by, true);
    this._soon = setTimeout(() => this._moved({ from: this.from, to: this.to, end, moving: false }), 500);
  }

  _type(end) {
    const { from, to } = this;
    const was = this[end];
    const at = new Date(was);
    const p = (n) => String(n).padStart(2, "0");
    nativePicker(this, "time", { step: 1, value: `${p(at.getHours())}:${p(at.getMinutes())}:${p(at.getSeconds())}` }, (value) => {
      const [h, m, s = 0] = value.split(":").map(Number);
      // On the part's own day; over midnight it has two: the one nearer to what was there.
      const [a, b] = [from, to].map((t) => new Date(t).setHours(h, m, s, 0));
      Object.assign(this, { from, to }); // a picker may tell every wheel's turn: each counts from where it began
      this._set(end, Math.abs(a - was) <= Math.abs(b - was) ? a : b);
    });
  }

  _say(text, bad = false) {
    this._note = text;
    this._bad = bad;
  }

  // ── getting it ──────────────────────────────────────────────────────

  _save() {
    this._say("");
    this._since = performance.now();
    this._mine = startCut(this.hass, this.camera, { from: this.from, to: this.to, quality: this.quality });
  }

  _cancel() {
    if (!tooEarly(this._since)) cancelCut(); // it took Download's place under the finger
  }

  _cutStep(cut) {
    if (cut.state === "done" && cut === this._mine) this.close();
    else if (cut.state === "error") this._say(`Not downloaded: ${cut.error}`, true);
    else if (cut.state === "cancelled") this._say(HINT);
    this.requestUpdate();
  }

  // ── drawing it ──────────────────────────────────────────────────────

  _end(end, label) {
    const { locale } = this.hass;
    const step = (by, path, way) => html`<button @pointerdown=${(e) => this._press(e, end, by)} @pointerup=${this._release} @pointercancel=${this._release} @contextmenu=${(e) => e.preventDefault()}
      @click=${(e) => e.detail || this._nudge(end, by)} aria-label="${label}: a second ${way}">${icon(path)}</button>`;
    return html`<div class="end ${end}"><small>${label}</small>
      ${step(-1000, mdiMinus, "earlier")}
      <button class="t" @click=${() => this._type(end)} aria-label="${label} ${clockS(this[end], locale)}: change it">${clockS(this[end], locale)}</button>
      ${step(1000, mdiPlus, "later")}
    </div>`;
  }

  _button() {
    const cut = cutting();
    if (!cut) return html`<button class="btn go" @click=${this._save}>${icon(mdiDownload)}Download<small>about ${sizeOf(this.to - this.from, this.quality)}</small></button>`;
    const pct = Math.round(cut.progress * 100);
    const what = cut.state === "waiting" ? "Waiting for another download…" : `${cut.camera.id === this.camera.id ? "Getting it" : cut.camera.name} · ${pct}%`;
    return html`<div class="btn busy" style="--p:${pct}%" role="progressbar" aria-valuenow=${pct} aria-label="Getting it">${what}</div>
      <button class="btn stop" @click=${this._cancel}>Cancel</button>`;
  }

  render() {
    const c = this.camera;
    if (!c || !this.hass) return nothing;
    const rec = this.stage?.rec;
    const playing = rec?.state === "playing" || rec?.state === "starting";
    return html`
      <div class="bar"><button @click=${this.close} aria-label="Back to the camera">${icon(mdiChevronLeft)}</button><h1>Download<small>${c.name}</small></h1></div>
      <div class="pic">
        <hc-stage big exact .hass=${this.hass} .house=${this.house} .head=${this.head} .camera=${c} .quality=${this.quality} .sound=${this.sound} .turn=${this.turn}
          @hc-tap=${this._toggle} @hc-state=${() => this.requestUpdate()}
          @hc-skip=${(e) => this._play(clamp((rec?.clock() || this.from) + e.detail.s * 1000, this.from, this.to - 1000))}></hc-stage>
      </div>
      <div class="ctl">
        <div class="left">
          <button class="round" @click=${this._toggle} aria-label=${playing ? "Pause" : "Play this part"}>${icon(playing ? mdiPause : mdiPlay)}</button>
          <button class="round ${this.sound ? "on" : ""}" @click=${() => (this.sound = !this.sound)} aria-label=${this.sound ? "Turn the sound off" : "Turn the sound on"}>${icon(this.sound ? mdiVolumeHigh : mdiVolumeOff)}</button>
        </div>
        <div class="moment"><b></b><span></span></div>
        <div class="right">${c.hd ? lowHigh(this.quality, (q) => this._setQuality(q)) : nothing}</div>
        <hc-trim .head=${this.head} .house=${this.house} .cameras=${[c]} .film=${c.id} .locale=${this.hass.locale} .pressed=${NONE} .turn=${this.turn}
          .from=${this.from} .to=${this.to} .max=${LONGEST_S[this.quality] * 1000} @hc-trim=${(e) => this._moved(e.detail)} @hc-seek=${(e) => this._play(e.detail.t)}></hc-trim>
        <div class="ends">${this._end("from", "From")}<div class="len" aria-label="Length">${span(Math.round((this.to - this.from) / 1000))}</div>${this._end("to", "To")}</div>
        <p class="note ${this._bad ? "bad" : ""}" role="status">${this._note}</p>
        <div class="go">${this._button()}</div>
      </div>`;
  }
}
customElements.get("hc-cut") || customElements.define("hc-cut", HcCut);
