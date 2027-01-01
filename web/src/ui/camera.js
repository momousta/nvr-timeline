/**
 * <hc-camera>: one camera: picture, talk and the other buttons, the time track, what happened. Slide the track to look
 * back; at rest the recording plays by itself. Swipe the picture for the next camera. Full screen is this same view with the
 * picture filling it.
 *
 * Properties: hass, house, head, camera (id), first (an event to open with), answer (somebody rang: picture, sound and
 * microphone at once), test (it was only a try: the microphone waits for a tap).
 * Events: hc-close, hc-camera { id } (swiped to another one).
 */
import { LitElement, css, html, nothing } from "lit";
import {
  mdiAlarmLight, mdiCamera, mdiCheck, mdiChevronLeft, mdiClose, mdiDownload, mdiFlashlight, mdiFlashlightOff, mdiFullscreen, mdiFullscreenExit,
  mdiMicrophone, mdiMicrophoneOff, mdiOpenInApp, mdiPhoneHangup, mdiVolumeHigh, mdiVolumeOff,
} from "@mdi/js";

import { NEWEST_MS, cuts, cutting } from "../core/cut.js";
import { eventPicture, eventVideo } from "../core/house.js";
import { describe } from "../core/kinds.js";
import { download, savePicture } from "../core/record.js";
import { script, silence, sirenOn, soundSiren } from "../core/siren.js";
import { tellable } from "../core/snooze.js";
import { Talk } from "../core/talk.js";
import { Watch } from "../core/watch.js";
import { TurnWatcher, portraitScreen } from "../util/landscape.ts";
import { safe, turned } from "../util/safe.js";
import { canOpenReolink, reolinkLink, reolinkUid } from "../util/reolink-app.ts";
import { clockS, span } from "../util/time.js";
import { bell } from "./alerts.js";
import { icon } from "./icon.js";
import { chips, chooser, eventList, lowHigh, openCalendar, pressed, whenLine, writeMoment } from "./parts.js";
import { look } from "./style.js";
import "./cut.js";
import "./sheet.js";
import "./stage.js";
import "./track.js";

const REST_MS = 300; // at rest this long, the recording starts
const BEFORE_MS = 5000; // the user's own files are named by the moment something was noticed: its recording begins this much earlier
const FILE_S = 25; // and it is about so long
const UI_MS = 3500; // full screen: the buttons hide after this
const AWAY_MS = 15_000; // out of sight this long: a talk ends
const SIREN_S = 10;
const MIC_MS = 1500; // Answer waits so long for the microphone, so that one connection has both
const PAGE = 24;
const memory = { quality: "sub" };

export class HcCamera extends LitElement {
  static properties = {
    hass: { attribute: false },
    house: { attribute: false },
    head: { attribute: false },
    camera: { type: String },
    first: { attribute: false },
    answer: { type: Boolean, reflect: true },
    test: { type: Boolean },
    moment: { attribute: false },
    full: { type: Boolean, reflect: true },
    _ui: { type: Boolean, reflect: true, attribute: "ui" },
    _turn: { state: true },
    _toast: { state: true },
    _limit: { state: true },
    _sound: { state: true },
    _ask: { state: true },
    _choosing: { state: true },
    _cut: { state: true },
    _hold: { state: true },
  };

  static styles = [look, css`
    /* --st, --sr, --sb, --sl: what the notch and the round corners take (util/safe.js). */
    :host { position: absolute; inset: 0; box-sizing: border-box; padding: var(--st, 0) var(--sr, 0) 0 var(--sl, 0); display: flex; flex-direction: column; background: var(--bg); overflow: hidden; container: hc / size; }
    .bar { flex: none; display: flex; align-items: center; gap: 4px; height: 48px; padding: 0 6px; }
    .bar h1 { flex: 1; min-width: 0; margin: 0; font-size: 18px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bar button { width: 44px; height: 44px; display: grid; place-items: center; border-radius: 50%; }
    .bar .bell.zz { width: auto; display: flex; align-items: center; gap: 5px; padding: 0 8px; font-weight: 600; font-size: 13px; }
    .body { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; padding: 0 10px calc(16px + var(--sb, 0px)); scrollbar-width: thin; scrollbar-color: #3a4049 transparent; }
    .pic { position: relative; margin: 0 -10px; }
    hc-stage { width: 100%; aspect-ratio: var(--shape); max-height: min(58cqh, 100cqw * 1.2); }
    .acts { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 4px; padding: 6px 0 10px; }
    .use { display: flex; width: 100%; max-width: 640px; margin: 6px auto 2px; }
    .use b { font-variant-numeric: tabular-nums; }
    .act { display: grid; justify-items: center; gap: 5px; font-size: 12px; font-weight: 500; color: #c9d0d9; min-width: 0; }
    .act > span { position: relative; width: 46px; height: 46px; border-radius: 50%; background: var(--card); color: #fff; display: grid; place-items: center; transition: background 0.15s; }
    @media (max-width: 460px) { .acts:has(> :nth-child(8)) .act { font-size: 10px; } .acts:has(> :nth-child(8)) .act > span { width: 42px; height: 42px; } }
    .act.on > span { background: #fff; color: #101214; }
    .act.lit > span { background: var(--on); color: #101214; }
    .act.red > span { background: var(--live); color: #fff; }
    .act:disabled { opacity: 0.35; cursor: default; }
    .act.busy > span::after { content: ""; position: absolute; inset: -3px; border-radius: 50%; border: 2.5px solid transparent; border-top-color: var(--accent); animation: spin 0.8s linear infinite; }
    .act.talk.on > span { box-shadow: 0 0 0 calc(var(--level, 0) * 12px) rgba(78,161,255,.45); background: var(--accent); color: #fff; }
    @keyframes spin { to { transform: rotate(360deg); } }
    @keyframes pulse { from { box-shadow: 0 0 0 0 rgba(229,72,77,.7); } to { box-shadow: 0 0 0 10px rgba(229,72,77,0); } }
    .act.siren.red > span { animation: pulse 0.8s ease-out infinite; }
    hc-track { border-radius: 12px; overflow: hidden; margin-bottom: 10px; }
    .chips { margin-bottom: 10px; }

    /* Wide screens: what happened beside the picture. */
    @container hc (min-width: 900px) and (min-height: 480px) {
      .body { display: grid; grid-template-columns: minmax(0, 1fr) 360px; grid-template-rows: auto 1fr; gap: 0 20px; padding: 0 20px 16px; overflow: hidden; }
      .main { overflow-y: auto; scrollbar-width: none; grid-row: 1 / 3; }
      .side { overflow-y: auto; grid-row: 1 / 3; scrollbar-width: thin; scrollbar-color: #3a4049 transparent; }
      .pic { margin: 0; border-radius: 14px; overflow: hidden; }
      hc-stage { max-height: calc(100cqh - 48px - 44px - 88px - 114px - 20px); }
      .acts { max-width: 640px; margin: 0 auto; }
      .bar { padding: 0 14px; }
    }

    /* Full screen: the same parts, laid over the picture. */
    :host([full]) { background: #000; padding: 0; }
    :host([full]) .body { position: absolute; inset: 0; display: block; padding: 0; overflow: hidden; }
    :host([full]) .main { position: absolute; inset: 0; overflow: hidden; }
    :host([full]) .pic { position: absolute; inset: 0; margin: 0; border-radius: 0; }
    :host([full]) hc-stage { position: absolute; inset: 0 var(--sr, 0px) 0 var(--sl, 0px); width: auto; height: 100%; max-height: none; aspect-ratio: auto; }
    :host([full]) .side { display: none; }
    :host([full]) .bar { position: absolute; z-index: 3; top: 0; left: 0; right: 0; padding: var(--st, 0px) calc(10px + var(--sr, 0px)) 0 calc(10px + var(--sl, 0px)); background: linear-gradient(rgba(0,0,0,.6), transparent); text-shadow: 0 1px 5px #000; }
    :host([full]) .under { position: absolute; z-index: 2; left: 0; right: 0; bottom: 0; padding: 26px calc(14px + var(--sr, 0px)) calc(8px + var(--sb, 0px)) calc(14px + var(--sl, 0px)); background: linear-gradient(transparent, rgba(0,0,0,.78) 45%); display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 0 14px; align-items: center; }
    :host([full]) .when { grid-column: 2; min-height: 36px; }
    :host([full]) .use { grid-column: 2; height: 38px; margin: 0; }
    :host([full]) hc-track { grid-column: 2; height: 74px; margin: 0; opacity: 0.94; }
    :host([full]) .acts { grid-row: 1 / 3; grid-column: 1; grid-auto-flow: row; grid-template-columns: repeat(4, 1fr); padding: 0; gap: 8px; }
    :host([full]) .act { font-size: 0; gap: 0; }
    :host([full]) .act > span { width: 40px; height: 40px; background: rgba(40,44,51,.8); }
    :host([full]) .act.on > span { background: #fff; }
    :host([full]) .act.lit > span { background: var(--on); }
    :host([full]) .act.red > span { background: var(--live); }
    :host([full]) .pill, :host([full]) .round, :host([full]) .seg { background: rgba(40,44,51,.8); }
    :host([full]) .pill.live { background: var(--live); }
    :host([full]) .bar, :host([full]) .under { transition: opacity 0.2s; }
    :host([full]:not([ui])) .bar, :host([full]:not([ui])) .under { opacity: 0; pointer-events: none; }
    @container hc (max-width: 520px) {
      :host([full]) .under { grid-template-columns: 1fr; }
      :host([full]) .when, :host([full]) .use, :host([full]) hc-track, :host([full]) .acts { grid-column: 1; grid-row: auto; }
      :host([full]) .acts { grid-auto-flow: column; grid-template-columns: none; padding-top: 8px; }
    }

    /* Somebody rang. */
    :host([answer]) .body { display: flex; flex-direction: column; overflow: hidden; padding: 0; }
    :host([answer]) .main { flex: 1; min-height: 0; display: flex; flex-direction: column; }
    :host([answer]) .pic { flex: 1; min-height: 0; margin: 0; }
    :host([answer]) hc-stage { position: absolute; inset: 0; height: 100%; max-height: none; aspect-ratio: auto; }
    :host([answer]) .side, :host([answer]) hc-track, :host([answer]) .when, :host([answer]) .acts { display: none; }
    @container hc (min-aspect-ratio: 5/4) {
      :host([answer]) .main { flex-direction: row; }
      :host([answer]) .call { width: 170px; display: flex; flex-direction: column; justify-content: center; padding: 10px; }
      :host([answer]) .call .row { flex-direction: column; gap: 14px; }
      :host([answer]) .call .act > span { width: 58px; height: 58px; }
    }
    .call { flex: none; padding: 14px 18px calc(26px + var(--sb, 0px)); text-align: center; }
    .call p { margin: 0 0 16px; font-size: 15px; color: var(--dim); min-height: 20px; }
    .call .row { display: flex; justify-content: center; gap: 34px; }
    .call .act { font-size: 13px; }
    .call .act > span { width: 68px; height: 68px; }
    .call .act svg { width: 30px; height: 30px; }

    .ask { margin: 2px 2px 18px; font-size: 15px; color: #c9d0d9; }
    .tapsound { position: absolute; inset: 0; z-index: 3; display: grid; place-content: center; justify-items: center; gap: 10px; background: rgba(0,0,0,.45); width: 100%; font-size: 17px; font-weight: 600; }
    .tapsound svg { width: 52px; height: 52px; }
    .flash { position: absolute; inset: 0; background: #fff; pointer-events: none; animation: flash 0.35s forwards; }
    @keyframes flash { to { opacity: 0; } }
  `];

  constructor() {
    super();
    this.answer = this.test = false;
    this.full = false;
    this._ui = true;
    this._turn = 0;
    this._toast = null;
    this._limit = PAGE;
    this._sound = false;
    this._ask = "";
    this._picked = null; // an event that was opened: its recording plays
    this._cut = null; // the download page is open: { from, to } it began with
    this.talk = new Talk(() => this._talkChanged(), () => this._micOpen());
    this.watch = new Watch(() => this.requestUpdate());
    this._turning = new TurnWatcher(() => this._layout());
    this._onFull = () => {
      if (!document.fullscreenElement && this._native) this._leaveFull();
    };
    this._onScreen = () => {
      this._layout();
      clearTimeout(this._later); // an iPhone says its new edges a little after it has turned
      this._later = setTimeout(() => this._layout(), 400);
    };
    // Locked, or in another app, and forgotten: the talk ends, and coming back hours later opens no microphone. A phone may
    // not run the timer meanwhile, so the time away is also checked on return.
    this._onHidden = () => {
      clearTimeout(this._away);
      if (this.talk.state === "idle" && !this.talk.held) return;
      const since = this._hiddenAt;
      this._hiddenAt = document.hidden ? Date.now() : 0;
      if (document.hidden) this._away = setTimeout(() => this.talk.release(), AWAY_MS);
      else if (since && Date.now() - since > AWAY_MS) this.talk.release();
    };
  }

  get cam() {
    return this.house?.byId.get(this.camera);
  }

  get stage() {
    return this.renderRoot?.querySelector("hc-stage");
  }

  /** It has recordings here: the recorder's, or videos the app has made. */
  get _plays() {
    return this.house.can.play && !!this.cam?.past;
  }

  /** There is at most a video of an event here. */
  get _films() {
    return this.head.live ? !!this.cam.film : this.house.films(this.cam.id, this.head.now());
  }

  /** The event whose video shows this moment, where nothing else does. */
  get _video() {
    return this._films && this._plays && !this.head.live ? this.house.videoAt(this.camera, this.head.now()) : null;
  }

  connectedCallback() {
    super.connectedCallback();
    document.addEventListener("fullscreenchange", this._onFull);
    document.addEventListener("visibilitychange", this._onHidden);
    window.addEventListener("resize", this._onScreen);
    this._leave = this.house.use();
    this._subs = [
      this.head.changed.on((h) => this._moved(h)),
      this.head.rested.on(() => this._rested()),
      this.house.changed.on((what) => {
        if (what === "days") this._filmed();
        if (what !== "picture") this.requestUpdate();
      }),
      cuts.on((cut) => this._cutDone(cut)),
    ];
    this._second = setInterval(() => this._everySecond(), 500);
    if (this.answer) this.pickUp();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    document.removeEventListener("fullscreenchange", this._onFull);
    document.removeEventListener("visibilitychange", this._onHidden);
    clearTimeout(this._away);
    window.removeEventListener("resize", this._onScreen);
    this._subs.forEach((off) => off());
    this._leave();
    clearInterval(this._second);
    this.watch.now("");
    this._settle();
    this.talk.release();
    this._leaveFull();
  }

  firstUpdated() {
    this.house.want(this.head.now());
    if (this.first) this.openEvent(this.first);
    else if (!this.head.live) this._rested();
    this._write();
    this._layout();
  }

  updated(changed) {
    if (changed.has("camera") && changed.get("camera")) {
      this._mute();
      this._limit = PAGE;
      this.uncover();
      if (!this.head.live) this._rested();
    }
    this._write();
  }

  // ── the moment ──────────────────────────────────────────────────────

  _moved(h) {
    if (h.moving) {
      this._settle();
      this._picked = null;
      const d = new Date(h.t).getDate();
      if (d !== this._day) {
        this._day = d;
        this.house.want(h.t);
        this._limit = PAGE;
        this.requestUpdate();
      }
      if (this.full) this._showUi();
    }
    if (h.live !== this._wasLive) {
      this._wasLive = h.live;
      this.requestUpdate();
    }
    this._write();
  }

  _write() {
    const e = this._during;
    writeMoment(this.renderRoot, this.head, this.hass?.locale, e ? e.name || describe(e.kind).name : "");
    const use = this.renderRoot.querySelector(".use b");
    const at = use ? clockS(this._now().t, this.hass?.locale) : "";
    if (use && use.textContent !== at) use.textContent = at;
  }

  /**
   * A button of the page's own for the moment on the screen: { label, icon, cameras, run({ camera, t, event }) }. The one this was opened
   * with (large: it is why this is open), or homeCameras.moment on any camera (small). `icon`: an SVG path.
   */
  get _button() {
    const m = this.moment || window.homeCameras?.moment;
    return !this.answer && m?.run && (!m.cameras || m.cameras.includes(this.camera)) ? m : null;
  }

  _now() {
    const e = this._during;
    return { camera: this.camera, t: Math.round(e ? e.t : this.head.now()), event: e ? { t: e.t, kind: e.kind, name: e.name || "" } : null };
  }

  _use(m) {
    Promise.resolve(this._now()).then((now) => m.run(now)).catch((e) => this._say(`That didn't work: ${e?.message || e}`, true));
  }

  /** The event that was opened, while its moment is on screen, or null. */
  get _during() {
    const e = this._picked;
    const t = this.head.now();
    return e && !this.head.live && t > Math.min(e.t, e.video?.from ?? e.t) - (e.files ? BEFORE_MS : 0) - 1500 && t < e.t + Math.max(1, e.s || (e.files ? FILE_S : 0)) * 1000 ? e : null;
  }

  /** The track came to rest: live, or the recording from there. */
  _rested() {
    this._settle();
    this.requestUpdate();
    const { head } = this;
    if (this._plays && !head.live && !this._cut) this._settle(() => !head.live && !head.moving && this.stage?.play(head.t, memory.quality));
  }

  /** Do this once the track has been at rest for a moment; without `fn`: not after all. */
  _settle(fn) {
    clearTimeout(this._restTimer);
    this._restTimer = fn ? setTimeout(() => {
      this._restTimer = 0;
      fn();
    }, REST_MS) : 0;
  }

  _everySecond() {
    const { head, stage } = this;
    const rec = stage?.rec;
    if (!head.live && !head.moving && !this._restTimer && rec?.state === "playing") head.set(rec.clock()); // the track runs with it (a jump that hasn't begun yet stays)
    else if (head.live) this._write();
    this.watch.now(this.cam?.other && this.cam.past && head.live && stage?.live?.state === "playing" ? this.camera : "");
    if (this.answer || this._filming) this.requestUpdate(); // how long they have been talking, or it has been recorded
    if (rec?.state === "error" && rec.error.code === "no_recording" && !head.live && head.t > Date.now() - 45e3) head.goLive();
  }

  goLive() {
    this._picked = null;
    this.head.goLive();
  }

  jump(t) {
    this._picked = null;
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

  /** An event is its recording, from its beginning. */
  openEvent(e) {
    this.jump(e.video?.from ?? e.t - (e.files && !this.house.films(e.cam, e.t) ? BEFORE_MS : 0));
    this._picked = e;
    this.requestUpdate();
  }

  /** The event that is open here had no video yet: once it has one, it plays. */
  _filmed() {
    const e = this._picked;
    if (!e || e.video !== null || this.head.live) return;
    const now = this.house.eventsBetween(e.cam, e.t, e.t).find((x) => x.id === e.id);
    if (now?.video) this.openEvent(now);
  }

  _play() {
    const { rec } = this.stage;
    if (rec && ["playing", "paused"].includes(rec.state)) rec.toggle();
    else this.stage.play(this.head.t, memory.quality);
  }

  /** 10 s back or on (a jump that hasn't begun yet: from where it goes). */
  _skip(s) {
    const from = (!this._restTimer && this.stage.rec?.clock()) || this.head.now();
    this.jump(Math.min(Date.now(), from + s * 1000));
  }

  _quality(q) {
    memory.quality = q;
    this.requestUpdate();
    if (this._plays && !this.head.live) this.stage.play(this.stage.rec?.clock() || this.head.t, q);
  }

  // ── the buttons ─────────────────────────────────────────────────────

  _talkChanged() {
    const { talk } = this;
    this.stage?.duck(talk.state === "on" && talk.speaking && this.cam?.nvr !== null);
    if (talk.state === "error") {
      this._hold = false;
      if (!this.answer) this._say(talk.message, true, 6000);
    }
    clearInterval(this._levels);
    if (talk.state === "on") this._levels = setInterval(() => {
      for (const el of this.renderRoot.querySelectorAll(".act.talk")) el.style.setProperty("--level", Math.min(1, talk.level * 9).toFixed(2));
    }, 80);
    this.requestUpdate();
  }

  _toggleTalk() {
    if (this._talking) {
      this._mute();
      return;
    }
    if (!this.head.live) this.goLive();
    // Its microphone, then the sound: in this order it is a call's sound (core/talk.js).
    this.talk.start(this.cam, this.cam.other ? this.stage.line : null);
  }

  get _talking() {
    return this.talk.state === "on" || this.talk.state === "connecting";
  }

  /** You want to hear the answer. */
  _micOpen() {
    this._hold = false;
    this._setSound(true);
  }

  // ── somebody rang ───────────────────────────────────────────────────

  pickUp() {
    if (this.answer && this._talking) return; // they rang again, and we are talking already
    this.answer = true;
    this._cut = null;
    this._ask = "";
    this._sound = true;
    this._since = Date.now();
    this._hold = !!this.cam?.other && !this.test;
    setTimeout(() => (this._hold = false), MIC_MS); // the browser asks first, perhaps: the picture doesn't wait for that
    this.head.goLive();
    this.updateComplete.then(() => this.stage?.zoomBy(this.cam?.zoom || 1)); // the visitor, not the walls beside the door
    if (!this.test) this.updateComplete.then(() => this.stage?.updateComplete).then(() => this.isConnected && !this._talking && this._toggleTalk());
  }

  _hangUp() {
    this.talk.release();
    this._setSound(false);
    this.stage?.zoomBy(1);
    this.answer = false;
  }

  _call() {
    const { talk } = this;
    const on = talk.state === "on";
    const text = on ? `Talking \u00b7 ${span((Date.now() - this._since) / 1000)}` : this._talking ? "Connecting\u2026" : talk.message || (this.test && !talk.held ? "Only a try: nobody rang. Tap Mic to talk." : talk.held ? "Your microphone is off" : "They can't hear you");
    return html`<div class="call">
      <p>${text}</p>
      <div class="row">
        ${this._act("Mic", this._talking ? mdiMicrophone : mdiMicrophoneOff, () => this._toggleTalk(), { cls: `talk ${on ? "on" : this._talking ? "busy" : ""}`, label: this._talking ? "Turn the microphone off" : "Turn the microphone on" })}
        ${this._act("End", mdiPhoneHangup, () => this._hangUp(), { cls: "red", label: "End" })}
        ${this._act("Speaker", this._sound ? mdiVolumeHigh : mdiVolumeOff, () => this._setSound(!this._sound), { cls: this._sound ? "on" : "", label: this._sound ? "Turn the sound off" : "Turn the sound on" })}
      </div>
    </div>`;
  }

  /** They don't hear us any more; we go on hearing them. */
  _mute() {
    if (this._sound) this.talk.stop();
    else this.talk.release();
  }

  _setSound(on) {
    this._sound = on;
    if (!on && !this._talking) this.talk.release();
    if (this.stage) {
      this.stage.sound = on;
      this.stage._volume();
      if (on) this.stage.unblock();
    }
  }

  async _photo() {
    const s = this.stage?.shot();
    if (!s) return this._say("There is no picture yet.", true);
    this._flash = true;
    this.requestUpdate();
    setTimeout(() => {
      this._flash = false;
      this.requestUpdate();
    }, 350);
    try {
      this._say(`Saved: ${await savePicture(this.hass, this.cam, s.canvas, s.ms)}`);
    } catch (err) {
      this._say(`Not saved: ${err.message}`, true);
    }
  }

  /** The page to download a part of the recording, around what is on screen. */
  _download() {
    if (this._video) return download(`${eventVideo(this._video)}?save`); // it is a file already
    const { head } = this;
    const newest = Date.now() - NEWEST_MS;
    const seen = this._during;
    const [from, to] = seen ? [seen.t, seen.t + Math.max(10, seen.s) * 1000] : head.live ? [newest - 60e3, newest] : [head.t - 10e3, head.t + 20e3];
    const late = Math.max(0, to - newest);
    const s = (ms) => Math.floor(ms / 1000) * 1000;
    this.talk.release();
    this._settle();
    this.stage.rec?.stop();
    this._cut = { from: s(from - late), to: s(to - late) };
  }

  /** Something else is to be shown here: what lies over the camera goes. */
  uncover() {
    this._cut = null;
    this._ask = "";
  }

  /** Back from it: the recording goes on where it was. */
  _cutClosed() {
    this._cut = null;
    if (cutting()) this._say("It downloads by itself when it's ready.", false, 4500);
    if (!this.head.live) this._rested();
  }

  _cutDone(cut) {
    if (cut.state === "done") this._say(`Saved: ${cut.file}`, false, 4500);
    else if (cut.state === "error" && !this._cut) this._say(`Not downloaded: ${cut.error}`, true, 6000);
  }

  _light() {
    const id = this.cam.light;
    const on = this.hass.states[id]?.state === "on";
    if (!this.head.live) this.goLive(); // it is lit now, not then
    this.hass.callService("light", on ? "turn_off" : "turn_on", { entity_id: id }).catch((e) => this._say(`Light: ${e.message}`, true));
  }

  /** It asks first: a stray tap must not wake the street. */
  _sirenTap() {
    if (!sirenOn(this.hass, this.cam)) this._ask = "siren";
    else silence(this.hass, [this.cam]).catch((e) => this._say(`Siren: ${e.message}`, true));
  }

  _sound10() {
    this.renderRoot.querySelector("hc-sheet").close();
    if (!this.head.live) this.goLive();
    soundSiren(this.hass, [this.cam], SIREN_S).catch((e) => this._say(`Siren: ${e.message}`, true));
  }

  _say(text, bad = false, ms = 3000) {
    clearTimeout(this._toastTimer);
    this._toast = { text, bad };
    this._toastTimer = setTimeout(() => (this._toast = null), ms);
  }

  _reolink() {
    const { cam, head } = this;
    window.top.location.assign(reolinkLink(reolinkUid(cam), cam.nvr, head.live ? Date.now() : head.now()));
  }

  /** Since when (ms) what is on the screen is being recorded, or 0. (The recorder's cameras always are.) */
  get _filming() {
    return this.watch.since || (this.head.live && this.house.recording(this.camera)) || 0;
  }

  // ── another camera, full screen ─────────────────────────────────────

  _swipe(dir) {
    if (this.answer) return;
    const all = this.house.cameras;
    const at = all.findIndex((c) => c.id === this.camera);
    const next = all[((at < 0 ? (dir > 0 ? -1 : 0) : at) + dir + all.length) % all.length];
    this._picked = null;
    this.camera = next.id;
    this.dispatchEvent(new CustomEvent("hc-camera", { detail: { id: next.id }, bubbles: true, composed: true }));
  }

  async toggleFull() {
    if (this.full && !this._sideways) {
      this._leaveFull();
      return;
    }
    this._sideways = false;
    this.full = true;
    this._showUi();
    this._turning.start();
    this._layout();
    try {
      // The whole document, so full screen stays while the camera changes.
      await document.documentElement.requestFullscreen({ navigationUI: "hide" });
      this._native = true;
      await screen.orientation.lock(this._upright() ? "portrait" : "landscape");
      this._locked = true;
    } catch {
      // Not allowed here (an iPhone, the app's own page): the view covers the window, and turns itself.
    }
    this._layout();
  }

  _leaveFull() {
    if (!this.full && !this._native) return;
    this.full = false;
    this._turn = 0;
    this._turning.stop();
    clearTimeout(this._uiTimer);
    this._ui = true;
    if (this._locked) screen.orientation.unlock();
    if (this._native && document.fullscreenElement) document.exitFullscreen().catch(() => {});
    this._locked = this._native = false;
    this._layout();
  }

  _upright() {
    const [w, h] = this.cam?.cells["2"] || [16, 9];
    return h > w;
  }

  /**
   * A phone held sideways has no room for anything but the picture: the full screen layout, by itself.
   * Full screen on an upright phone that won't turn its screen: the view turns instead.
   */
  _layout() {
    const sideways = window.innerWidth > window.innerHeight && window.innerHeight < 500 && !this.answer;
    if (sideways && !this.full) {
      this.full = this._sideways = true;
      this._showUi();
    } else if (!sideways && this._sideways && !this._native) this.full = this._sideways = false;
    const turn = this.full && portraitScreen() && !this._upright() ? this._turning.turn : 0;
    this._turn = turn;
    const s = this.style;
    if (turn) {
      s.cssText = `inset:auto;left:50%;top:50%;width:${window.innerHeight}px;height:${window.innerWidth}px;transform:translate(-50%,-50%) rotate(${turn}deg)`;
    } else s.cssText = "";
    for (const [side, px] of Object.entries(turned(safe(), turn))) s.setProperty(`--s${side}`, `${px}px`);
  }

  _showUi() {
    this._ui = true;
    clearTimeout(this._uiTimer);
    if (this.full) this._uiTimer = setTimeout(() => this.full && this.talk.state === "idle" && !this.head.moving && (this._ui = false), UI_MS);
  }

  _tapped() {
    if (this.full) this._ui ? (this._ui = false) : this._showUi();
    else if (!this.head.live && this.stage.rec?.status) this.stage.rec.toggle();
  }

  _scrolled(e) {
    const el = e.target;
    if (this._more && el.scrollTop + el.clientHeight > el.scrollHeight - 600) {
      this._limit += PAGE;
      this._more = false;
    }
  }

  // ── drawing it ──────────────────────────────────────────────────────

  render() {
    const c = this.cam;
    if (!c || !this.hass) return html`<div class="bar"><button @click=${this._close} aria-label="Close">${icon(mdiChevronLeft)}</button><h1>${this.house?.problem || ""}</h1></div>`;
    const { head } = this;
    const [w, h] = c.cells["2"];
    const rec = this.stage?.rec;
    const past = this.house.can.track && !!c.past;
    const seen = this._picked;
    const picture = seen && !head.live && (this._films ? !seen.video : seen.files && rec?.state === "error") ? eventPicture(seen) : "";
    const playing = !this._plays || head.live || (this._films && !this._video) ? null : rec?.state === "playing" || rec?.state === "starting";
    return html`
      <div class="bar">
        <button @click=${() => (this.full && !this._sideways ? this._leaveFull() : this._close())} aria-label=${this.full && !this._sideways ? "Leave full screen" : "Back"}>${icon(this.answer ? mdiClose : mdiChevronLeft)}</button>
        <h1>${c.name}</h1>
        ${this._filming ? html`<span class="rec" role="img" aria-label="Being recorded"><i></i>REC<b>${span((Date.now() - this._filming) / 1000)}</b></span>` : nothing}
        ${!this.answer && (c.timer || tellable(this.house, c).length) ? bell(this.house, this.hass, { camera: c, cls: "bell" }) : nothing}
        ${canOpenReolink(c) ? html`<button @click=${this._reolink} aria-label="Open this moment in the Reolink app" title="Open in Reolink">${icon(mdiOpenInApp)}</button>` : nothing}
      </div>
      <div class="body" @scroll=${this._scrolled}>
        <div class="main">
          <div class="pic" style="--shape:${w}/${h}">
            <hc-stage big .hass=${this.hass} .house=${this.house} .head=${head} .camera=${c} .quality=${memory.quality} .sound=${this._sound} .turn=${this._turn} .asleep=${!!this._cut || !!this._hold} .still=${picture}
              ?cover=${false} @hc-swipe=${(e) => this._swipe(e.detail.dir)} @hc-tap=${this._tapped} @hc-state=${() => this.requestUpdate()}
              @hc-skip=${(e) => this._skip(e.detail.s)}></hc-stage>
            ${this._flash ? html`<div class="flash"></div>` : nothing}
            ${this._sound && head.live && this.stage?.live?.blocked ? html`<button class="tapsound" @click=${() => this._setSound(true)}>${icon(mdiVolumeOff)}Tap to hear</button>` : nothing}
          </div>
          ${this.answer ? this._call() : nothing}
          <div class="under">
            ${whenLine(this, { playing, onPlay: () => this._play(), right: c.hd ? lowHigh(memory.quality, (q) => this._quality(q)) : nothing })}
            ${this.moment && this._button ? html`<button class="btn go use" @click=${() => this._use(this.moment)}>${icon(this.moment.icon || mdiCheck)}<span>${this.moment.label || "Use this moment"} \u00b7 <b></b></span></button>` : nothing}
            ${this._actions(c)}
            ${past ? html`<hc-track .head=${head} .house=${this.house} .cameras=${[c]} .film=${c.id} .locale=${this.hass.locale} .pressed=${pressed} .turn=${this._turn} @hc-event=${(e) => this.openEvent(e.detail.event)}></hc-track>` : nothing}
          </div>
        </div>
        <div class="side" @scroll=${this._scrolled}>
          ${past ? chips(this, [c]) : nothing}
          ${past && this.house.can.events ? eventList(this, [c], { limit: this._limit, current: this._picked, names: false }) : nothing}
        </div>
      </div>
      ${this._cut ? html`<hc-cut .hass=${this.hass} .house=${this.house} .camera=${c} .from=${this._cut.from} .to=${this._cut.to} .quality=${memory.quality} .sound=${this._sound} .turn=${this._turn} @hc-close=${this._cutClosed}></hc-cut>` : nothing}
      ${chooser(this)}
      ${this._ask === "siren" ? html`<hc-sheet label="Sound the siren?" @hc-close=${() => (this._ask = "")}>
        <p class="ask">${c.name}, for ${SIREN_S} seconds. ${script.says}</p>
        <div class="btns"><button class="btn" @click=${() => this.renderRoot.querySelector("hc-sheet").close()}>Cancel</button><button class="btn red" @click=${this._sound10}>${icon(mdiAlarmLight)}Sound it</button></div>
      </hc-sheet>` : nothing}
      ${this._toast ? html`<div class="toast ${this._toast.bad ? "bad" : ""}" role="status">${this._toast.text}</div>` : nothing}
    `;
  }

  _close() {
    this.dispatchEvent(new CustomEvent("hc-close", { bubbles: true, composed: true }));
  }

  _act(name, path, press, { cls = "", label = name, disabled = false } = {}) {
    return html`<button class="act ${cls}" @click=${press} aria-label=${label} ?disabled=${disabled}><span>${icon(path)}</span>${name}</button>`;
  }

  _actions(c) {
    const { talk } = this;
    const light = this.hass.states[c.light];
    const siren = this.hass.states[c.siren];
    const sounding = sirenOn(this.hass, c);
    const own = this._button;
    return html`<div class="acts" @click=${() => this._showUi()}>
      ${c.talk ? this._act(talk.state === "connecting" ? "Calling" : talk.state === "on" ? "Mute" : "Talk", mdiMicrophone, () => this._toggleTalk(), { cls: `talk ${talk.state === "on" ? "on" : talk.state === "connecting" ? "busy" : ""}`, label: talk.state === "on" ? "Turn the microphone off" : "Talk" }) : nothing}
      ${this._act("Sound", this._sound ? mdiVolumeHigh : mdiVolumeOff, () => this._setSound(!this._sound), { cls: this._sound ? "on" : "", label: this._sound ? "Turn the sound off" : "Turn the sound on" })}
      ${this._act("Photo", mdiCamera, () => this._photo(), { label: "Save this picture" })}
      ${this._plays && (!this._films || this._video) ? this._act("Download", mdiDownload, () => this._download(), { label: "Download a part of the recording" }) : nothing}
      ${light ? this._act("Light", light.state === "on" ? mdiFlashlight : mdiFlashlightOff, () => this._light(), { cls: light.state === "on" ? "lit" : "", label: light.state === "on" ? "Turn the light off" : "Turn the light on", disabled: light.state === "unavailable" }) : nothing}
      ${siren ? this._act(sounding ? "Stop" : "Siren", mdiAlarmLight, () => this._sirenTap(), { cls: `siren ${sounding ? "red" : ""}`, label: sounding ? "Stop the siren" : "Siren (asks first)", disabled: siren.state === "unavailable" }) : nothing}
      ${!this.moment && own ? this._act(own.label || "Use", own.icon || mdiCheck, () => this._use(own)) : nothing}
      ${this._act("Full", this.full ? mdiFullscreenExit : mdiFullscreen, () => this.toggleFull(), { label: this.full ? "Leave full screen" : "Full screen" })}
    </div>`;
  }

}
customElements.get("hc-camera") || customElements.define("hc-camera", HcCamera);
