/**
 * The cameras' alerts: which cameras are quiet, until when, one by one or all at once; and, under Set up, who is told what.
 * The same sheet everywhere: the bell of the page and of a camera, and "Snooze…" on a message.
 *
 * Somebody whose own automations send the alerts has timers for that: a camera is quiet while timer.<its id> runs. Then the sheet starts
 * and stops those, and there is nothing to set up here. A dashboard's bar can only link: #camera-alerts opens the sheet over its page.
 *
 *   openAlerts({ focus })     focus: a camera's id, to begin with that one
 */
import { LitElement, css, html, nothing } from "lit";
import { mdiBell, mdiBellSleep, mdiChevronDown } from "@mdi/js";

import { around, currentHass } from "../core/ha.js";
import { house } from "../core/house.js";
import { TYPES } from "../core/kinds.js";
import { Playhead } from "../core/playhead.js";
import { LENGTHS, endOf, runTimers, snoozedUntil, tellable, tells } from "../core/snooze.js";
import { clock } from "../util/time.js";
import { icon } from "./icon.js";
import { look } from "./style.js";
import "./sheet.js";
import "./stage.js";

const KEPT = "nt-snooze-for";
export const HASH = "#camera-alerts";
const SETTLE_MS = 4000; // Home Assistant's answer comes well within this
const SEES = 2; // an AI of Home Assistant's that takes pictures (AITaskEntityFeature.SUPPORT_ATTACHMENTS)

/** The bell of the page (every camera) or of one of them. */
export function bell(h, hass, { camera, cls }) {
  const cams = (camera ? [camera] : h.cameras).filter((c) => tells(h, c));
  const quiet = cams.filter((c) => snoozedUntil(h, c, hass));
  const until = camera && quiet.length ? clock(snoozedUntil(h, camera, hass), hass.locale) : "";
  const label = !quiet.length ? "Camera alerts" : camera ? `Alerts snoozed until ${until}` : `Alerts: ${quiet.length} of ${cams.length} cameras snoozed`;
  return html`<button class="${cls} ${quiet.length ? "zz" : ""}" @click=${() => openAlerts({ focus: camera?.id })} title="Alerts" aria-label=${label}>${icon(quiet.length ? mdiBellSleep : mdiBell)}${until}</button>`;
}

export class HcAlerts extends LitElement {
  static properties = { focus: { type: String }, hash: { type: String }, _for: { state: true }, _all: { state: true }, _setup: { state: true }, _said: { state: true }, _tick: { state: true } };

  static styles = [look, css`
    p { margin: 4px 2px 14px; color: var(--dim); font-size: 13px; }
    .for { display: flex; align-items: center; gap: 6px; margin-bottom: 12px; }
    .for button { flex: 1 1 auto; height: 38px; padding: 0 9px; border-radius: 12px; background: var(--card); color: #c9d0d9; font-weight: 600; font-size: 13px; white-space: nowrap; transition: background 0.12s; }
    .for button[aria-checked="true"] { background: #fff; color: #101214; }
    h3 { margin: 0 2px 8px; font-size: 13px; font-weight: 600; color: var(--dim); }
    .list { border-radius: 16px; background: var(--card); overflow: hidden; margin-bottom: 10px; }
    .row { display: flex; align-items: center; gap: 12px; width: 100%; min-height: 60px; padding: 7px 14px 7px 8px; text-align: left; }
    .row + .row { border-top: 1px solid rgba(255,255,255,.06); }
    .row hc-stage { flex: none; width: 76px; height: 46px; border-radius: 9px; }
    .row span { flex: 1; min-width: 0; }
    .row b { display: block; font-size: 15px; font-weight: 600; }
    .row small { display: block; font-size: 13px; color: var(--dim); }
    .row.quiet small { color: #ffbf5c; }
    .row.quiet hc-stage { opacity: 0.45; }
    .row i { flex: none; width: 46px; height: 28px; border-radius: 999px; background: var(--accent); position: relative; transition: background 0.15s; }
    .row i::after { content: ""; position: absolute; top: 3px; left: 21px; width: 22px; height: 22px; border-radius: 50%; background: #fff; transition: left 0.15s; }
    .row[aria-checked="false"] i { background: #4a4f58; }
    .row[aria-checked="false"] i::after { left: 3px; }
    .row.plain { min-height: 52px; padding-left: 14px; }
    .types { display: flex; gap: 8px; }
    .types button { display: grid; place-items: center; width: 42px; height: 38px; border-radius: 12px; background: rgba(255,255,255,.07); color: #7d8693; }
    .types button[aria-checked="true"] { background: var(--c); color: #101214; }
    .types svg { width: 22px; height: 22px; }
    .every { display: flex; align-items: center; gap: 8px; min-height: 60px; padding: 8px 10px 8px 16px; }
    .every span { flex: 1; }
    .every b { display: block; font-size: 15px; font-weight: 600; }
    .every small { font-size: 13px; color: var(--dim); }
    .every button { height: 38px; padding: 0 14px; border-radius: 12px; background: #2c313a; font-weight: 600; font-size: 13px; white-space: nowrap; }
    .every button.go { background: #ffbf5c; color: #101214; }
    .more { display: flex; align-items: center; justify-content: center; gap: 4px; width: 100%; height: 40px; color: var(--dim); font-weight: 600; font-size: 13px; }
    .more svg { width: 20px; height: 20px; }
    .bad { color: #ff9b9b; }
  `];

  constructor() {
    super();
    this.focus = "";
    this.house = house();
    this.head = new Playhead(); // small pictures, always the latest
    this.hash = "";
    this._mine = new Set(); // snoozed since this opened: another length still counts for them
    this._soon = new Map(); // id -> { until, at }: a timer was asked for, and isn't in Home Assistant's states yet
    let last = "";
    try {
      last = localStorage.getItem(KEPT);
    } catch {
      // not allowed: the usual length
    }
    this._for = LENGTHS.find((l) => l.key === last) || LENGTHS[2];
  }

  connectedCallback() {
    super.connectedCallback();
    this._leave = this.house.use();
    this._off = this.house.changed.on((what) => what !== "picture" && this.requestUpdate());
    this._second = setInterval(() => (this._tick = Math.floor(Date.now() / 5000)), 1000);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    clearInterval(this._second);
    this._off();
    this._leave();
    if (current === this) current = null;
  }

  /** Shown at once, then told to the app; what it says counts in the end. */
  _tell(path, body) {
    this._said = "";
    this.requestUpdate();
    currentHass().post(path, body).catch((e) => (this._said = `That didn't work: ${e.message}`)).then(() => this.house.poll());
  }

  _until(c) {
    const real = snoozedUntil(this.house, c);
    const soon = this._soon.get(c.id);
    if (soon && Math.abs(real - soon.until) > 5000 && Date.now() - soon.at < SETTLE_MS) return soon.until;
    this._soon.delete(c.id);
    return real;
  }

  _do(cams, off) {
    const h = this.house;
    const until = off ? endOf(this._for) : 0;
    for (const c of cams) off ? this._mine.add(c.id) : this._mine.delete(c.id);
    const timers = cams.filter((c) => c.timer);
    const list = cams.filter((c) => !c.timer).map((c) => c.id);
    if (list.length) {
      h.snoozed = { ...h.snoozed, ...Object.fromEntries(list.map((id) => [id, until])) };
      this._tell("api/snooze", { cameras: list, until });
    }
    if (!timers.length) return;
    for (const c of timers) this._soon.set(c.id, { until, at: Date.now() });
    this._said = "";
    this.requestUpdate();
    runTimers(currentHass(), timers, until).catch((e) => {
      this._soon.clear();
      this._said = `That didn't work: ${e.message}`;
    });
  }

  /** Another length: also for what was just snoozed here, for the camera this is about, or for all when all are. */
  _length(l, cams) {
    this._for = l;
    try {
      localStorage.setItem(KEPT, l.key);
    } catch {
      // it counts for now
    }
    const off = cams.filter((c) => this._until(c));
    const list = off.length === cams.length ? off : off.filter((c) => this._mine.has(c.id) || c.id === this.focus);
    if (list.length) this._do(list, true);
  }

  _row(c) {
    const until = this._until(c);
    const told = Object.keys(TYPES).filter((t) => this.house.alerts[c.id]?.includes(t)).map((t) => TYPES[t].name).join(", ");
    return html`<button class="row ${until ? "quiet" : ""}" role="switch" aria-checked=${until ? "false" : "true"} aria-label="Alerts from ${c.name}" @click=${() => this._do([c], !until)}>
      <hc-stage cover .hass=${currentHass()} .house=${this.house} .head=${this.head} .camera=${c} .asleep=${true}></hc-stage>
      <span><b>${c.name}</b><small>${until ? `Snoozed until ${clock(until, currentHass().locale)}` : told || "On"}</small></span><i></i>
    </button>`;
  }

  _snooze(cams) {
    const about = this.house.byId.get(this.focus); // maybe one that the page doesn't show
    const mine = about && tells(this.house, about) ? about : null;
    const rest = cams.filter((c) => c !== mine);
    const off = cams.filter((c) => this._until(c));
    return html`<h3 id="for">Snooze for</h3>
      <div class="for" role="radiogroup" aria-labelledby="for">${LENGTHS.map((l) => html`<button role="radio" aria-checked=${l === this._for} @click=${() => this._length(l, cams)}>${l.name}</button>`)}</div>
      ${mine ? html`<div class="list">${this._row(mine)}</div>` : nothing}
      <div class="list"><div class="every">
        <span><b>All cameras</b><small>${off.length === cams.length ? "All are snoozed" : off.length ? `${off.length} of ${cams.length} snoozed` : "All alerts are on"}</small></span>
        ${off.length ? html`<button @click=${() => this._do(cams, false)}>Turn all on</button>` : nothing}
        ${off.length < cams.length ? html`<button class="go" @click=${() => this._do(cams, true)}>Snooze all</button>` : nothing}
      </div></div>
      ${!rest.length ? nothing : mine && !this._all
        ? html`<button class="more" @click=${() => (this._all = true)}>The other cameras${icon(mdiChevronDown)}</button>`
        : html`<div class="list">${rest.map((c) => this._row(c))}</div>`}
      <p>A snoozed camera is quiet on everyone's phone and keeps recording. ${this.house.bells.length || this.house.cameras.some((c) => c.detect.visitor) ? "The doorbell still rings." : ""}</p>`;
  }

  _flip(c, type) {
    const h = this.house;
    const had = h.alerts[c.id] || [];
    h.alerts = { ...h.alerts, [c.id]: had.includes(type) ? had.filter((t) => t !== type) : [...had, type] };
    this._tell("api/alerts", { alerts: h.alerts });
  }

  _call(id) {
    const h = this.house;
    h.phones = h.phones.map((p) => (p.id === id ? { ...p, on: !p.on } : p));
    this._tell("api/phones", { phones: h.phones.filter((p) => p.on).map((p) => p.id) });
  }

  /** An administrator's: a photo of who is seen goes to that AI. */
  _names() {
    const hass = around();
    if (!hass?.user?.is_admin) return nothing;
    const { ai } = this.house;
    const able = Object.values(hass.states).filter((s) => s.entity_id.startsWith("ai_task.") && s.attributes.supported_features & SEES);
    const pick = (id) => {
      this.house.ai = { id, problem: "" };
      this._tell("api/names", { ai: id });
    };
    return html`<h3>Names from an AI</h3>
      ${able.length ? html`<div class="list">${able.map((s) => html`<button class="row plain" role="switch" aria-checked=${s.entity_id === ai.id} @click=${() => pick(s.entity_id === ai.id ? "" : s.entity_id)}><span><b>${s.attributes.friendly_name || s.entity_id}</b></span><i></i></button>`)}</div>` : nothing}
      ${ai.id && ai.problem ? html`<p class="bad">No name the last time: ${ai.problem}</p>` : nothing}
      <p>${able.length ? "\u201cAmazon delivery\u201d instead of \u201cPerson\u201d. This AI gets a photo of each alert about a person or Motion, and of who rings." : "Home Assistant can have one that tells \u201cAmazon delivery\u201d from \u201cPerson\u201d, Google Gemini for example: Settings, Devices & services. Then it can be chosen here."}</p>`;
  }

  _choose() {
    const h = this.house;
    const cams = h.cameras.filter((c) => tellable(h, c).length);
    return html`<h3>Who is told</h3>
      ${h.phones.length ? html`<div class="list">${h.phones.map(({ id, name, on }) => html`<button class="row plain" role="switch" aria-checked=${on} @click=${() => this._call(id)}><span><b>${name}</b></span><i></i></button>`)}</div>` : html`<p>Nobody yet: a phone shows here once it has the Home Assistant app and is logged in.</p>`}
      ${h.bells.length ? html`<p>When somebody rings, these phones are called at once, with Answer.${h.phones.some((p) => p.on) ? html` <button class="link" @click=${() => currentHass().post("api/ring", { camera: h.bells[0] })}>Try it now</button>` : nothing}</p>` : nothing}
      <h3>What is told</h3>
      <div class="list">${cams.map((c) => html`<div class="row plain"><span><b>${c.name}</b></span><div class="types">${tellable(h, c).map((t) => html`<button role="switch" aria-checked=${!!h.alerts[c.id]?.includes(t)} style="--c:${TYPES[t].color}" title=${TYPES[t].name} aria-label="${c.name}: ${TYPES[t].name}" @click=${() => this._flip(c, t)}>${icon(TYPES[t].icon)}</button>`)}</div></div>`)}</div>
      <p>A message at once, then with a picture. The choice is the same for everybody who opens this page.</p>
      ${this._names()}`;
  }

  render() {
    const h = this.house;
    const cams = h.cameras.filter((c) => tells(h, c));
    if (h.cameras.length) this._first ??= !cams.length; // nothing is told yet: only the choice, until this is opened again
    const theirs = h.cameras.some((c) => c.timer); // the user's own alerts
    return html`<hc-sheet fixed label="Camera alerts" .hash=${this.hash} @hc-close=${() => this.remove()}>
      ${this._said ? html`<p class="bad">${this._said}</p>` : nothing}
      ${cams.length && !this._first ? this._snooze(cams) : nothing}
      ${theirs ? nothing : !h.cameras.length ? html`<p>${h.problem || "Loading\u2026"}</p>` : !this._first && !this._setup ? html`<button class="more" @click=${() => (this._setup = true)}>Set up${icon(mdiChevronDown)}</button>` : this._choose()}
    </hc-sheet>`;
  }
}
customElements.get("hc-alerts") || customElements.define("hc-alerts", HcAlerts);

let current = null;
export function openAlerts({ focus = "", hash = "" } = {}) {
  if (current) return current;
  current = Object.assign(document.createElement("hc-alerts"), { focus, hash });
  document.body.appendChild(current);
  return current;
}

/** #camera-alerts, from a dashboard's bar. */
export function watchHash() {
  const look = () => location.hash === HASH && openAlerts({ hash: HASH });
  for (const n of ["location-changed", "hashchange", "popstate"]) window.addEventListener(n, look);
  if (location.hash !== HASH) return;
  history.replaceState(history.state, "", location.pathname + location.search); // a page that began with it: Back must not leave
  openAlerts();
}
