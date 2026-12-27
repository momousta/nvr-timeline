/**
 * <hc-sheet label="…">: a small sheet over what is open, from the bottom on a phone, in the middle of a wide screen. Its
 * content is what stands inside it. A tap beside it, its X, Escape and Back close it: hc-close.
 *
 *   fixed   over the whole window; else over the element it stands in, turned along with it (full screen)
 *   hash    it was opened by this address (#camera-alerts): that history entry is its own
 */
import { LitElement, css, html } from "lit";
import { mdiClose } from "@mdi/js";

import { Layer, tooEarly } from "../core/layer.js";
import { icon } from "./icon.js";
import { look } from "./style.js";

export class HcSheet extends LitElement {
  static properties = { label: { type: String }, fixed: { type: Boolean, reflect: true }, hash: { type: String }, _up: { type: Boolean, reflect: true, attribute: "up" } };

  static styles = [look, css`
    :host { position: absolute; inset: 0; z-index: 20; display: grid; align-items: end; justify-items: center; container: sheet / size; }
    :host([fixed]) { position: fixed; z-index: 2147480001; }
    .dim { position: absolute; inset: 0; background: rgba(0,0,0,.6); opacity: 0; transition: opacity 0.18s; }
    .box { position: relative; width: min(100%, 480px); max-height: 92%; overflow-y: auto; overscroll-behavior: contain; scrollbar-width: none; background: #181b20; border-radius: 24px 24px 0 0; padding: 6px 16px calc(18px + env(safe-area-inset-bottom)); box-shadow: 0 -8px 40px rgba(0,0,0,.5); transform: translateY(40px); opacity: 0; transition: transform 0.2s cubic-bezier(.2,.8,.3,1), opacity 0.14s; }
    :host([up]) .dim { opacity: 1; }
    :host([up]) .box { transform: none; opacity: 1; }
    .head { position: sticky; top: -6px; z-index: 1; margin: 0 -16px; padding: 10px 8px 6px 18px; display: flex; align-items: center; background: #181b20; }
    h2 { flex: 1; margin: 0; font-size: 18px; font-weight: 600; }
    .head button { width: 40px; height: 40px; border-radius: 50%; display: grid; place-items: center; color: var(--dim); }
    @container sheet (min-width: 700px) {
      .box { align-self: center; border-radius: 24px; }
    }
  `];

  constructor() {
    super();
    this.label = "";
    this.hash = "";
  }

  connectedCallback() {
    super.connectedCallback();
    this._since = performance.now();
    this._layer = new Layer({
      hash: this.hash,
      leaving: () => (this._up = false),
      gone: () => {
        this._up = false;
        setTimeout(() => this.dispatchEvent(new CustomEvent("hc-close")), 160);
      },
    });
    this._layer.open();
    requestAnimationFrame(() => requestAnimationFrame(() => (this._up = true)));
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._layer.end();
  }

  close() {
    this._layer.close();
  }

  _calm(e) {
    if (!tooEarly(this._since)) return;
    e.preventDefault();
    e.stopPropagation();
  }

  render() {
    return html`<div class="dim" @click=${(e) => (this._calm(e), e.defaultPrevented || this.close())}></div>
      <div class="box" role="dialog" aria-modal="true" aria-label=${this.label} @click=${{ handleEvent: (e) => this._calm(e), capture: true }}>
        <div class="head"><h2>${this.label}</h2><button @click=${this.close} aria-label="Close">${icon(mdiClose)}</button></div>
        <slot></slot>
      </div>`;
  }
}
customElements.get("hc-sheet") || customElements.define("hc-sheet", HcSheet);
