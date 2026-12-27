/**
 * What the view needs from around it. Here that is this add-on: its page comes through Home Assistant's ingress, so whoever
 * sees it has logged in there, and everything is asked for at the address the page came from.
 */
const here = () => new URL(".", document.baseURI);

/** The add-on's address for this page. */
export const nvrBase = async () => here().href;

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

/** An event of Home Assistant's has the time it last came as its state. */
const stateOf = (s) => (s.entity_id.startsWith("event.") ? (Date.now() - Date.parse(s.state) < RANG_MS ? "on" : "off") : s.state);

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
    if (document.hidden) return;
    try {
      const r = await fetch(new URL("api/state", here()), { cache: "no-store" });
      if (r.ok) this._take(await r.json());
    } catch {
      // the next round
    }
    clearTimeout(this._timer);
    this._timer = setTimeout(() => this._poll(), POLL_MS);
  }

  /** Entities of Home Assistant's that belong to cameras shown here: their lights, sirens and bells. */
  borrow(ids) {
    this._ids = ids;
    clearInterval(this._look);
    if (ids.length) this._look = setInterval(() => document.hidden || this._take(this._ours), LOOK_MS);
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
    const r = await fetch(new URL(path, here()), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.message || `The app answered ${r.status}.`);
    this._take(d);
  }

  /** "light", "turn_on" / "turn_off", { entity_id }: one, or a list; the recorder's, Home Assistant's, or some of both. */
  _service(domain, service, { entity_id, ...data }) {
    const theirs = [entity_id].flat().filter((id) => this._ids.includes(id));
    const ours = [entity_id].flat().filter((id) => !this._ids.includes(id));
    return Promise.all([
      theirs.length && around().callService(domain, service, { entity_id: theirs, ...data }),
      ours.length && this._post(`api/${domain}`, { cameras: ours.map((id) => id.split(".")[1]), on: service === "turn_on" }),
    ]);
  }
}

export const host = new Host();
export const currentHass = () => host.hass;
