/**
 * One camera, over the page with all of them, or over whatever page of a dashboard is open.
 *
 *   open("ch0", { t, event, live, answer, test, ask, moment })
 *   openLink("/dashboard/front-right?t=...")     (link.js: the links of the user's own messages)
 *   close()
 *
 * Back (the phone's button or gesture) closes it.
 */
import { LitElement, css, html, nothing } from "lit";

import { Signal, currentHass } from "../core/ha.js";
import { house } from "../core/house.js";
import { layerOpen, tooEarly } from "../core/layer.js";
import { parseLink, resolveLink } from "../core/link.js";
import { Playhead } from "../core/playhead.js";
import { openAlerts } from "./alerts.js";
import "./camera.js";

/** The moment, shared by the grid and the camera opened from it. */
let head = null;
export const playhead = () => (head ||= new Playhead());

const KEPT = "hc-open";
const BACK_MS = 300;

export class HcOverlay extends LitElement {
  static properties = { camera: { state: true }, hass: { state: true }, event: { state: true }, answer: { state: true }, test: { state: true }, moment: { state: true } };

  static styles = css`
    :host { position: fixed; inset: 0; z-index: 2147480000; background: #0f1114; display: block; }
    .wrap { position: absolute; inset: env(safe-area-inset-top) 0 0; }
  `;

  connectedCallback() {
    super.connectedCallback();
    this._since = performance.now();
    this.hass = currentHass();
    this._watch = setInterval(() => {
      const h = currentHass();
      if (h !== this.hass) this.hass = h;
      this._remember();
    }, 300);
    this._onPop = (e) => e.state?.homeCameras !== this._entry && this.remove();
    this._onKey = (e) => this._key(e);
    this._path = location.pathname;
    // Home Assistant went to another page (a message was tapped): that page decides what to show.
    this._onGo = () => location.pathname !== this._path && this.remove();
    window.addEventListener("popstate", this._onPop);
    window.addEventListener("location-changed", this._onGo);
    window.addEventListener("keydown", this._onKey, true);
    this.claim();
    this._before = document.activeElement;
  }

  /** The history entry that Back leaves to close this: a new one, or the one a reload or a link to this page left us on. */
  claim() {
    const state = { ...history.state, homeCameras: (this._entry = Date.now()) };
    if (history.state?.homeCameras || this._claimed) history.replaceState(state, "");
    else history.pushState(state, "");
    this._claimed = true;
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    clearInterval(this._watch);
    window.removeEventListener("popstate", this._onPop);
    window.removeEventListener("location-changed", this._onGo);
    window.removeEventListener("keydown", this._onKey, true);
    if (current === this) current = null;
    covered.emit();
    this._before?.focus?.({ preventScroll: true });
  }

  /** What is open, for a reload: Home Assistant reloads its page by itself after an update, also in the middle of a talk. */
  _remember() {
    const view = this.renderRoot.querySelector("hc-camera");
    if (!view) return;
    const head = playhead();
    const answer = !!view.answer && !view.test;
    const now = JSON.stringify({ entry: this._entry, camera: this.camera, t: head.live ? 0 : Math.round(head.t), answer, at: answer ? Math.floor(Date.now() / 5000) * 5000 : 0 });
    if (now !== this._kept) sessionStorage.setItem(KEPT, (this._kept = now));
  }

  /** The tap that opened it isn't for what shows now: on the time track of the grid it pressed an event in the list here. */
  _calm(e) {
    if (!tooEarly(this._since)) return;
    e.preventDefault();
    e.stopPropagation();
  }

  close() {
    if (!history.state?.homeCameras) return this.remove();
    history.back(); // and popstate closes it
    setTimeout(() => {
      if (!this.isConnected) return;
      // A message on the phone led here while this was open: Home Assistant's page had an entry of its own over this one.
      history.replaceState({ ...history.state, homeCameras: undefined }, "");
      this.remove();
    }, BACK_MS);
  }

  _key(e) {
    if (layerOpen()) return;
    const view = this.renderRoot.querySelector("hc-camera");
    if (e.key === "Escape") view?.full && !view._sideways ? view.toggleFull() : this.close();
    else if (["ArrowLeft", "ArrowRight", "PageUp", "PageDown", "End", "+", "-", "="].includes(e.key)) view?.renderRoot.querySelector("hc-track")?._key(e);
    else if (e.key === " " && !e.composedPath()[0]?.matches?.("button")) view?._play();
    else if (e.key === "f") view?.toggleFull();
    else return;
    e.preventDefault();
    e.stopPropagation();
  }

  render() {
    if (!this.hass) return nothing;
    return html`<div class="wrap" role="dialog" aria-modal="true" aria-label="Camera" @click=${{ handleEvent: (e) => this._calm(e), capture: true }}>
      <hc-camera .hass=${this.hass} .house=${house()} .head=${playhead()} .camera=${this.camera} .first=${this.event || null} .answer=${!!this.answer} .test=${!!this.test} .moment=${this.moment || null}
        @hc-close=${() => this.close()} @hc-camera=${(e) => { this.camera = e.detail.id; this.event = null; }}></hc-camera>
    </div>`;
  }
}
customElements.get("hc-overlay") || customElements.define("hc-overlay", HcOverlay);

/**
 * What was open on this history entry when the page was reloaded, as a link's parts (core/link.js), or null. A talk goes on only when
 * the reload came in the middle of it: never a microphone out of the blue.
 */
export function kept(entry) {
  try {
    const v = JSON.parse(sessionStorage.getItem(KEPT));
    if (!entry || v.entry !== entry) return null;
    return { camera: v.camera, link: v.answer && Date.now() - v.at < 30e3 ? { answer: true } : v.t ? { t: v.t } : {} };
  } catch {
    return null;
  }
}

let current = null;
let opening = 0;
/** A camera view opened or closed over the page: what lies under it can sleep. */
export const covered = new Signal();

/** Open a camera over the page. `t`: ms, `live`: now, or neither for the moment the page is at. `answer`: somebody rang there (`test`: only as a try). `ask`: "siren", to
 * begin with that question. `moment`: a button for the moment on the screen (camera.js). `link`: what a link says (core/link.js), instead of all that. */
export async function open(id, { t, event, live = false, answer = false, test = false, ask = "", moment = null, link } = {}) {
  const h = house();
  const leave = h.use();
  opening++;
  try {
    await h.ready;
    const cam = h.camera(id);
    if (!cam) throw new Error(`No camera called ${id}`);
    const head = playhead();
    if (link) {
      ({ t, event } = await resolveLink(h, cam, link));
      answer = !!link.answer;
      live = !t && !event;
    }
    if (live || answer) head.goLive();
    else if (event) head.go(event.t);
    else if (t) head.go(t);
    const el = current || document.createElement("hc-overlay");
    el.camera = cam.id;
    el.event = event || null;
    el.answer = answer;
    el.test = test;
    el.moment = moment;
    if (!current) {
      current = el;
      document.body.appendChild(el);
      covered.emit();
    } else {
      if (link) el.claim();
      const view = el.renderRoot.querySelector("hc-camera");
      view?.uncover();
      if (event) view?.openEvent(event);
      if (answer) el.updateComplete.then(() => view?.pickUp()); // (it knows its camera then)
    }
    if (link?.alerts) openAlerts({ focus: cam.id });
    if (link?.full) el.updateComplete.then(() => el.renderRoot.querySelector("hc-camera")?.toggleFull());
    if (ask) el.updateComplete.then(() => (el.renderRoot.querySelector("hc-camera")._ask = cam[ask] ? ask : ""));
    return el;
  } finally {
    opening--;
    leave();
  }
}

/** What a message's link says, over the page we are on: Back returns to it. */
export function openLink(url) {
  const u = new URL(url, location.href);
  return open(u.pathname.split("/").pop(), { link: parseLink(u.search) || {} });
}

export const close = () => current?.close();
export const isOpen = () => !!current || opening > 0;
