/**
 * NVR Timeline's cameras on a dashboard of Home Assistant's.
 *
 *   type: custom:home-cameras     every camera over one time track, as on the app's own page
 *     camera: front-right         optional: it opens at once, at the moment the address says (?t=<ms>, ?answer=1, ...)
 *     bottom: 84                  optional: the height of a bar the dashboard keeps at the bottom of the screen
 *   type: custom:home-camera      one camera, live; a tap opens the whole view over the page
 *     camera: front_right         its id, or its page's name
 *     name: Yard                  optional; false: none
 *
 * Anything else on the page opens a camera with homeCameras.open(id, { t }), or by a message's link with homeCameras.openLink(url), and the
 * sheet for the alerts with homeCameras.alerts() or a link to #camera-alerts.
 *
 * Put this file into Home Assistant's folder config/www and add it as a resource (JavaScript module): /local/nvr-timeline-cards.js. It only
 * brings the rest, which the app sends itself, behind Home Assistant's login. So a new version of the app needs no new copy of this file.
 * An app that was installed in another way than from its repository has another name: /local/nvr-timeline-cards.js?app=<its name>.
 */
const APP = new URL(import.meta.url).searchParams.get("app") || "d1fb3b45_nvr_timeline";
const REFRESH_MS = 60_000; // Home Assistant keeps a login to an app for 15 minutes from its last use
const AGAIN_MS = 5000;
const QUIET_MS = 1500; // so long nothing is said about waiting

let view = null; // what view.js gives
let look = () => {};
let why = ""; // it isn't there
const waiting = new Set(); // cards without it

/** Home Assistant's own connection: of this page, or of the one around an app's frame. */
let conn = null;
const ask = async (message) => (conn ??= (await (window.hassConnection || window.parent.hassConnection)).conn).sendMessagePromise(message);

/** Home Assistant before 2026.12 knew another way. */
const either = (message, old) => ask(message).catch((e) => (e?.code === "unknown_command" ? ask({ type: "supervisor/api", ...old }) : Promise.reject(e)));

let session = "";
let entering = null;

/** The app only lets in who has logged in at Home Assistant: this cookie says so. `anew`: the one there is has run out. */
function login(anew = false) {
  return (entering ||= (async () => {
    if (session && !anew) {
      const data = { session };
      if (await either({ type: "supervisor/ingress/validate_session", session }, { endpoint: "/ingress/validate_session", method: "post", data }).then(() => true, () => false)) return keep();
    }
    ({ session } = await either({ type: "supervisor/ingress/session", slug: APP }, { endpoint: "/ingress/session", method: "post" }));
    keep();
  })().finally(() => (entering = null)));
}
const keep = () => (document.cookie = `ingress_session=${session};path=/api/hassio_ingress/;SameSite=Strict${location.protocol === "https:" ? ";Secure" : ""}`);

async function load() {
  const [app] = await Promise.all([either({ type: "supervisor/ingress/info", slug: APP }, { endpoint: `/addons/${APP}/info`, method: "get" }), login()]);
  const base = `${app.ingress_url.replace(/\/$/, "")}/`;
  const r = await fetch(`${base}static/version`, { cache: "no-store" });
  if (!r.ok) throw new Error("it isn't running");
  const all = await import(`${base}static/view.js?v=${await r.text()}`);
  look = all.cards(() => login(true));
  view = all;
  const stay = () => document.hidden || login().catch(() => {});
  setInterval(stay, REFRESH_MS);
  document.addEventListener("visibilitychange", stay);
  for (const card of waiting) card.fill();
  return all;
}

let ready = null;
const start = () => (ready ||= load().catch((e) => {
  ready = null;
  why = "The app NVR Timeline isn't answering. Is it running?";
  console.warn("nvr-timeline:", e?.message || e);
  for (const card of waiting) card.fill();
  if (waiting.size) setTimeout(() => start().catch(() => {}), AGAIN_MS);
  throw e;
}));

let last = null;

class Card extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" }).innerHTML = "<style>:host { display: block; } :host([hidden]) { display: none; }</style><slot></slot>";
  }

  setConfig(config) {
    this._config = config || {};
    this.fill();
  }

  /** Home Assistant hands over its new states: the view looks at the few it needs. */
  set hass(hass) {
    if (hass === last) return;
    last = hass;
    look();
  }

  connectedCallback() {
    waiting.add(this);
    this.fill();
    if (!view) start().catch(() => {});
  }

  disconnectedCallback() {
    waiting.delete(this);
  }

  fill() {
    if (view) {
      waiting.delete(this);
      this._real ||= document.createElement(this.constructor.real);
      this._real.config = this._config;
      if (this._real.parentNode !== this) this.replaceChildren(this._real);
      return;
    }
    if (!this._note) {
      this._note = document.createElement("div");
      this._note.style.cssText = `display:grid;place-items:center;padding:16px;box-sizing:border-box;text-align:center;color:#9aa3af;background:#0b0c0e;border-radius:12px;${this.constructor.shape}`;
      this.replaceChildren(this._note);
      setTimeout(() => (this._late = true) && this.fill(), QUIET_MS);
    }
    this._note.textContent = this._late ? why || "Connecting\u2026" : "";
  }
}

class Cameras extends Card {
  static real = "nvr-cameras";
  static shape = "min-height:60vh";
  getCardSize() {
    return 12;
  }
  getGridOptions() {
    return { columns: "full", rows: "auto" };
  }
}

class Camera extends Card {
  static real = "nvr-camera";
  static shape = "aspect-ratio:16/9";
  setConfig(config) {
    if (!config?.camera) throw new Error("home-camera: which camera?");
    super.setConfig(config);
  }
  getCardSize() {
    return 4;
  }
  getGridOptions() {
    return { columns: 12, rows: "auto" };
  }
}

customElements.get("home-cameras") || customElements.define("home-cameras", Cameras);
customElements.get("home-camera") || customElements.define("home-camera", Camera);

const call = (name) => (...args) => start().then((all) => all[name](...args), (e) => {
  document.querySelector("home-assistant")?.dispatchEvent(new CustomEvent("hass-notification", { detail: { message: why } }));
  throw e;
});
window.homeCameras = {
  open: call("open"), openLink: call("openLink"), alerts: call("alerts"), close: () => view?.close(), isOpen: () => !!view?.isOpen(), house: () => view?.house(),
};
window.customCards = window.customCards || [];
window.customCards.push(
  { type: "home-cameras", name: "NVR Timeline: cameras", description: "Every camera over one time track" },
  { type: "home-camera", name: "NVR Timeline: camera", description: "One camera, live; a tap opens it" }
);
start().catch(() => {}); // while the dashboard is still being built
