/**
 * <nvr-camera>: one camera's live picture for any page of a dashboard. Live while it is on the screen, also a camera that sleeps. A tap
 * opens the whole view over the page.
 *
 *   config.camera   its id, or its page's name
 *   config.name     another name; false: none, for a pop-up that says it already
 */
import { LitElement, css, html, nothing } from "lit";
import { mdiArrowExpand } from "@mdi/js";

import { host } from "../core/ha.js";
import { house } from "../core/house.js";
import { Playhead } from "../core/playhead.js";
import { icon } from "./icon.js";
import { covered, isOpen, open, playhead } from "./overlay.js";
import { look } from "./style.js";
import "./stage.js";

export class NvrCamera extends LitElement {
  static properties = { config: { attribute: false }, hass: { state: true }, _state: { state: true }, _asleep: { state: true } };

  static styles = [look, css`
    :host { display: block; }
    .tile { position: relative; overflow: hidden; border-radius: var(--ha-card-border-radius, 12px); cursor: pointer; background: #0b0c0e; }
    hc-stage { width: 100%; aspect-ratio: var(--shape); }
    /* Everything at the bottom: the cameras' own date and name are burnt into the other corners. */
    .foot { position: absolute; left: 0; right: 0; bottom: 0; padding: 24px 8px 8px 12px; display: flex; align-items: center; gap: 10px; background: linear-gradient(transparent, rgba(0,0,0,.7)); pointer-events: none; }
    .foot b { font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .now { font-size: 13px; font-weight: 500; white-space: nowrap; }
    .now::before { content: ""; display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--live); margin-right: 6px; }
    .now.wait { opacity: 0; animation: come 0.2s 0.8s forwards; } /* most are live before that */
    .now.wait::before { background: var(--dim); }
    @keyframes come { to { opacity: 0.85; } }
    .more { margin-left: auto; width: 34px; height: 34px; border-radius: 50%; display: grid; place-items: center; background: rgba(0,0,0,.6); }
    .more svg { width: 20px; height: 20px; }
  `];

  constructor() {
    super();
    this.house = house();
    this.head = new Playhead(); // always live, whatever moment the other views are at
    this._state = "idle";
    this._asleep = false;
  }

  connectedCallback() {
    super.connectedCallback();
    this.hass = host.hass;
    this._leave = this.house.use();
    this._subs = [
      this.house.changed.on((what) => what !== "picture" && this.requestUpdate()),
      host.changed.on((hass) => (this.hass = hass)),
      covered.on(() => (this._asleep = isOpen())), // the camera view lies over this page
    ];
    this._asleep = isOpen();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._leave();
    this._subs.forEach((off) => off());
  }

  _open(c) {
    playhead().goLive();
    open(c.id);
  }

  render() {
    const c = this.house.camera(this.config?.camera);
    if (!c) return nothing;
    const [w, h] = c.cells["2"];
    const { name = c.name } = this.config;
    const live = this._state === "playing";
    return html`<div class="tile" role="button" tabindex="0" aria-label="${c.name}, live. Open the camera" style="--shape:${w}/${h}" @click=${() => this._open(c)} @keydown=${(e) => e.key === "Enter" && this._open(c)}>
      <hc-stage cover awake .hass=${this.hass} .house=${this.house} .head=${this.head} .camera=${c} .asleep=${this._asleep}
        @hc-state=${(e) => (this._state = e.target.live?.state || "idle")}></hc-stage>
      <span class="foot">
        ${name ? html`<b>${name}</b>` : nothing}
        ${this._asleep || this._state === "idle" ? nothing : html`<span class="now ${live ? "" : "wait"}">${live ? (this.house.recording(c.id) ? "Live \u00b7 REC" : "Live") : "Connecting\u2026"}</span>`}
        <span class="more">${icon(mdiArrowExpand)}</span>
      </span>
    </div>`;
  }
}
customElements.get("nvr-camera") || customElements.define("nvr-camera", NvrCamera);
