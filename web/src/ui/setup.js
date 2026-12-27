/**
 * <hc-setup>: the first start. The recorder's address, which Home Assistant often knows already, its user and password.
 * openMore(): what else the page can do, and the way there (steps.js).
 */
import { LitElement, css, html, nothing } from "lit";
import { mdiCheckCircleOutline, mdiClose, mdiCreationOutline } from "@mdi/js";

import { Signal, around, currentHass } from "../core/ha.js";
import { house } from "../core/house.js";
import { lookAround, steps, take } from "../core/steps.js";
import { openAlerts } from "./alerts.js";
import { icon } from "./icon.js";
import { look } from "./style.js";
import "./sheet.js";

export class HcSetup extends LitElement {
  static properties = { setup: { attribute: false }, problem: { type: String }, _said: { state: true }, _busy: { state: true }, _address: { state: true } };

  static styles = [look, css`
    :host { display: block; }
    form { width: min(100%, 420px); margin: 24px auto; padding: 20px 18px; border-radius: 20px; background: #181b20; }
    h1 { margin: 0 0 6px; font-size: 20px; font-weight: 600; }
    p { margin: 0 0 14px; color: var(--dim); }
    p.bad { margin: 14px 0 0; color: #ff9b9b; }
    p.none { margin: 0; padding: 30px 14px; text-align: center; }
    label { display: block; margin-bottom: 12px; font-size: 13px; font-weight: 600; color: var(--dim); }
    input { display: block; width: 100%; height: 46px; margin-top: 5px; padding: 0 14px; border: 1px solid var(--line); border-radius: 12px; background: #0f1114; color: var(--text); font: 400 16px/1 inherit; font-family: inherit; }
    input:focus { outline: 2px solid var(--accent); outline-offset: -1px; }
    .found { display: flex; flex-wrap: wrap; gap: 6px; margin: -4px 0 12px; }
    .found .chip[aria-pressed="true"] { background: #353b44; color: #fff; }
    .btn { width: 100%; margin-top: 4px; }
    .hint { margin: 14px 0 0; }
  `];

  get _field() {
    return this._address ?? (this.setup.address || this.setup.found[0]?.address || "");
  }

  async _send(e) {
    e.preventDefault();
    const { username, password } = Object.fromEntries(new FormData(e.target));
    this._busy = true;
    this._said = "";
    try {
      await currentHass().post("api/setup", { address: this._field, username, password });
      await house().poll(); // the cameras come in a moment: then this is gone
    } catch (err) {
      this._said = err.message;
    }
    this._busy = false;
  }

  render() {
    const { setup: s, _busy: busy } = this;
    if (!s.may) return html`<p class="none">${this.problem} An administrator of Home Assistant can add them on this page.</p>`;
    const known = s.found.find((f) => f.address === this._field);
    return html`<form @submit=${this._send}>
      <h1>Connect your recorder</h1>
      <p>${s.address ? this.problem : known ? html`Home Assistant knows it already: ${known.name}. Only its password is missing.` : "Its address is in the Reolink app: the recorder's settings, Network."}</p>
      <label>Address<input name="address" required inputmode="url" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="192.168.1.20" .value=${this._field} @input=${(e) => (this._address = e.target.value)}></label>
      ${s.found.length > 1 ? html`<div class="found">${s.found.map((f) => html`<button type="button" class="chip" aria-pressed=${f.address === this._field} @click=${() => (this._address = f.address)}>${f.name}</button>`)}</div>` : nothing}
      <label>User<input name="username" required autocomplete="off" autocapitalize="off" spellcheck="false" value=${s.username}></label>
      <label>Password<input name="password" type="password" required autocomplete="new-password"></label>
      <button class="btn go" ?disabled=${busy}>${busy ? "Connecting\u2026" : "Connect"}</button>
      ${this._said ? html`<p class="bad" role="alert">${this._said}</p>` : nothing}
      <p class="hint">User and password as in the Reolink app. If the recorder's web and video ports are off, this switches them on.</p>
    </form>`;
  }
}
customElements.get("hc-setup") || customElements.define("hc-setup", HcSetup);

const DONE = "nt-more";
const secure = () => window.isSecureContext;
const kept = () => {
  try {
    return localStorage.getItem(DONE);
  } catch {
    return null;
  }
};

/** What is left to do: once for the page and the sheet; `ask()` brings it up to date. */
export const left = {
  changed: new Signal(),
  around: null,
  async ask() {
    this.around = await lookAround(around()).catch(() => null);
    this.changed.emit();
  },
  get list() {
    return steps(house(), this.around, secure());
  },
  /** One line on the page, until everything is done or it is put away. */
  row() {
    const { list } = this;
    if (!list.length || kept()) return nothing;
    const away = () => {
      try {
        localStorage.setItem(DONE, "seen");
      } catch {
        // it comes back
      }
      this.changed.emit();
    };
    return html`<div class="todo"><button @click=${openMore}>${icon(mdiCreationOutline)}<span><b>More it can do</b><small>${list.map((s) => s.title).join(" \u00b7 ")}</small></span></button>
      <button class="x" @click=${away} aria-label="Don't show this again" title="Don't show this again">${icon(mdiClose)}</button></div>`;
  },
};

export class HcMore extends LitElement {
  static properties = { _said: { state: true }, _busy: { state: true } };

  static styles = [look, css`
    .step { display: flex; align-items: center; gap: 14px; padding: 13px 0; }
    .step + .step { border-top: 1px solid rgba(255,255,255,.07); }
    .step span { flex: 1; min-width: 0; }
    .step b { display: block; font-size: 15px; font-weight: 600; }
    .step small { display: block; margin-top: 2px; font-size: 13px; color: var(--dim); }
    .step .btn { height: 38px; padding: 0 14px; border-radius: 12px; font-size: 13px; }
    .bad { margin: 0 0 8px; color: #ff9b9b; }
    .all { display: flex; align-items: center; gap: 10px; margin: 8px 0 6px; font-size: 15px; }
    .all svg { width: 24px; height: 24px; color: #5fd38a; }
  `];

  connectedCallback() {
    super.connectedCallback();
    this._subs = [house().use(), house().changed.on((what) => what !== "picture" && this.requestUpdate()), left.changed.on(() => this.requestUpdate())];
    left.ask();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._subs.forEach((off) => off());
    if (current === this) current = null;
  }

  async _do(step) {
    this._said = "";
    const go = () => take(step, { hass: around(), house: house(), around: left.around, post: currentHass().post });
    if (step.id === "phones" || step.id === "ring") {
      this._then = step.id === "phones" ? openAlerts : go; // elsewhere: once this sheet is gone (it goes with a step back)
      return this.renderRoot.querySelector("hc-sheet").close();
    }
    this._busy = step.id;
    try {
      if (await go()) {
        await house().poll();
        await left.ask();
      }
    } catch (e) {
      this._said = `That didn't work: ${e.message || e}`;
    }
    this._busy = "";
  }

  render() {
    const { list } = left;
    return html`<hc-sheet fixed label="More it can do" @hc-close=${() => (this.remove(), this._then?.())}>
      ${this._said ? html`<p class="bad" role="alert">${this._said}</p>` : nothing}
      ${list.map((s) => html`<div class="step"><span><b>${s.title}</b><small>${s.text}</small></span>${s.button ? html`<button class="btn go" ?disabled=${!!this._busy} @click=${() => this._do(s)}>${s.button}</button>` : nothing}</div>`)}
      ${!list.length && left.around ? html`<p class="all">${icon(mdiCheckCircleOutline)}Everything is set up.</p>` : nothing}
    </hc-sheet>`;
  }
}
customElements.get("hc-more") || customElements.define("hc-more", HcMore);

let current = null;
export function openMore() {
  if (!current) document.body.appendChild((current = document.createElement("hc-more")));
  return current;
}
