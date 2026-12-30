/**
 * What the view needs from around it. Here that is this add-on: this program comes through Home Assistant's ingress, so whoever
 * runs it has logged in there, and everything is asked for at the address it came from (static/view.js). That is so on the app's
 * own page and on a dashboard's, where the cards (cards.js) have brought it.
 */
const here = () => new URL("..", import.meta.url);

/** The add-on's address for this page. */
export const nvrBase = async () => here().href;
export const at = (path) => new URL(path, here()).href;

/** On a dashboard nobody but the cards keeps the login to the app: they renew it. */
let renew = null;
export const onLoginLost = (fn) => (renew = fn);

/** One request to the app. */
export async function request(path, options) {
  const r = await fetch(at(path), options);
  if (!renew || r.status !== 401) return r;
  await renew();
  return fetch(at(path), options);
}

/** Which build this is ("" in a test). */
export const VIEW = new URL(import.meta.url).searchParams.get("v") || "";
const inPhonesApp = () => !!(window.externalAppV2 || window.externalApp || window.webkit?.messageHandlers?.getExternalAuth);

/**
 * Home Assistant's app keeps its page for days, and with it the build from before an update. When somebody comes back to it: a new page. (What
 * was open opens again. In a browser only the app's own page does this: on others somebody may be in the middle of writing something.)
 */
export function stayNew(alone) {
  document.addEventListener("visibilitychange", async () => {
    if (document.hidden || !VIEW || !(alone || inPhonesApp())) return;
    const now = await request("static/version", { cache: "no-store" }).then((r) => (r.ok ? r.text() : VIEW)).catch(() => VIEW);
    if (now !== VIEW && !document.hidden) location.reload();
  });
}
export function wsUrl(path) {
  const url = new URL(path, here());
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.toString();
}

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);

/** A tiny event emitter: `on(fn)` returns its own undo. */
export class Signal {
  constructor() {
    this.fns = new Set();
  }
  on(fn) {
    this.fns.add(fn);
    return () => this.fns.delete(fn);
  }
  emit(...args) {
    for (const fn of [...this.fns]) fn(...args);
  }
  get used() {
    return this.fns.size > 0;
  }
}

const POLL_MS = 3000;
const LOOK_MS = 1000;
const RANG_MS = 30_000; // so long somebody is at the door

/** Home Assistant's own object, with the rights of whoever is looking, when its page is around ours; else null. */
export function around() {
  try {
    return window.parent.document.querySelector("home-assistant")?.hass || null;
  } catch {
    return null; // another site's frame
  }
}

/** Times as this user reads them: Home Assistant's own settings, else the browser's. */
const locale = () => around()?.locale || { language: navigator.language, time_format: "language" };

/** An event of Home Assistant's has the time it last came as its state. A timer's is when it ends, "" while it doesn't run. */
function stateOf(s) {
  if (s.entity_id.startsWith("event.")) return Date.now() - Date.parse(s.state) < RANG_MS ? "on" : "off";
  if (s.entity_id.startsWith("timer.")) return s.state === "active" ? s.attributes.finishes_at || "" : "";
  return s.state;
}

/** The app's own names for what the recorder tells of a camera (controls.py): "nvr.light.ch0". */
const ours = (id) => id.startsWith("nvr.");

/**
 * The page's `hass`: the part of Home Assistant's object the view uses, made of what the add-on knows (lights, sirens,
 * what the cameras see). A new object whenever something changed, as Home Assistant does it, so the elements notice.
 */
class Host {
  constructor() {
    this.changed = new Signal();
    this._told = "";
    this._ours = {};
    this._ids = [];
    this._asks = true;
    this.hass = this._make({});
  }

  start() {
    this.hass = this._make({});
    document.addEventListener("visibilitychange", () => document.hidden || this._poll());
    this._poll();
  }

  _make(states) {
    return { states, locale: typeof window === "undefined" ? undefined : locale(), callService: (...a) => this._service(...a), post: (path, body) => this._post(path, body) };
  }

  async _poll() {
    clearTimeout(this._timer);
    if (document.hidden || !this._asks) return;
    try {
      const r = await request("api/state", { cache: "no-store" });
      if (r.ok) this._take(await r.json());
    } catch {
      // the next round
    }
    clearTimeout(this._timer);
    this._timer = setTimeout(() => this._poll(), POLL_MS);
  }

  /** The cameras' lights, sirens, bells and timers: Home Assistant's come from its page, the others from the app. */
  borrow(ids) {
    this._ids = ids.filter((id) => !ours(id));
    clearInterval(this._look);
    if (this._ids.length) this._look = setInterval(() => document.hidden || this.look(), LOOK_MS);
    this.look();
    const asked = this._asks;
    this._asks = ids.some(ours);
    if (this._asks && !asked) this._poll();
  }

  /** Home Assistant's page has new states. */
  look() {
    this._take(this._ours);
  }

  _take(ours) {
    this._ours = ours;
    const theirs = around()?.states;
    const state = { ...ours };
    for (const id of this._ids) if (theirs?.[id]) state[id] = stateOf(theirs[id]);
    const told = JSON.stringify(state);
    if (told === this._told) return;
    this._told = told;
    this.hass = this._make(Object.fromEntries(Object.entries(state).map(([id, s]) => [id, { state: s }])));
    this.changed.emit(this.hass);
  }

  async _post(path, body) {
    const r = await request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.message || `The app answered ${r.status}.`);
    this._take(d);
  }

  /**
   * "light", "turn_on" / "turn_off", { entity_id }: one, or a list; the recorder's, Home Assistant's, or some of both. What the options name as a camera's light
   * or siren may be a switch: each is switched as what it is.
   */
  _service(domain, service, { entity_id, ...data }) {
    const kinds = new Map();
    for (const id of [entity_id].flat()) {
      const kind = ours(id) ? "" : id.split(".")[0];
      kinds.set(kind, [...(kinds.get(kind) || []), id]);
    }
    return Promise.all([...kinds].map(([kind, ids]) => (kind
      ? around().callService(kind, service, { entity_id: ids, ...(kind === domain ? data : {}) })
      : this._post(`api/${domain}`, { cameras: ids.map((id) => id.split(".")[2]), on: service === "turn_on" }))));
  }
}

export const host = new Host();
export const currentHass = () => host.hass;
