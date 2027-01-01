/** Pieces the grid and the camera view share: the line above the track, the filter buttons, the list of events. */
import { html, nothing } from "lit";
import { mdiCalendarBlank, mdiCctv, mdiHomeOutline, mdiPause, mdiPlay, mdiRecordRec, mdiTune } from "@mdi/js";

import { around } from "../core/ha.js";
import { eventThumb } from "../core/house.js";
import { TYPES, describe, hidden, passes } from "../core/kinds.js";
import { offered } from "../core/more.js";
import { addDays, clock, clockS, day, span, startOfDay } from "../util/time.js";
import { icon } from "./icon.js";
import { left, openMore } from "./setup.js";

/** The filter buttons pressed: the same on every page while the app is open. */
export const pressed = new Set();

/** The moment's text; drawn straight into the page while sliding (a full render every frame would be slow). */
export function writeMoment(root, head, locale, what = "") {
  const b = root?.querySelector(".moment b");
  if (!b) return;
  const t = head.now();
  const time = clockS(t, locale);
  if (b.textContent !== time) b.textContent = time;
  const s = root.querySelector(".moment span");
  const text = what || day(t, locale);
  if (s.textContent !== text) s.textContent = text;
}

export function whenLine(host, { playing = null, onPlay, right = nothing } = {}) {
  const { head } = host;
  return html`<div class="when">
    <div class="left">
      <button class="pill ${head.live ? "live" : ""}" @click=${() => host.goLive()} aria-label=${head.live ? "Live now" : "Back to live"}><i></i>Live</button>
      ${playing === null ? nothing : html`<button class="round" @click=${onPlay} aria-label=${playing ? "Pause" : "Play"}>${icon(playing ? mdiPause : mdiPlay)}</button>`}
    </div>
    <div class="moment"><b></b><span></span></div>
    <div class="right">${right}</div>
  </div>`;
}

export function chips(host, cameras) {
  const { head, house, hass } = host;
  const from = startOfDay(head.now());
  const to = addDays(from, 1);
  const count = {};
  for (const c of cameras) for (const e of house.eventsBetween(c.id, from, to - 1)) count[describe(e.kind).type] = (count[describe(e.kind).type] || 0) + 1;
  const types = Object.entries(TYPES).filter(([k]) => !hidden.has(k) && (count[k] || pressed.has(k)));
  return html`<div class="chips">
    <button class="chip day" @click=${() => host.pickDay()} aria-label="Choose a day">${icon(mdiCalendarBlank)}${day(head.now(), hass?.locale)}</button>
    ${types.map(([k, t]) => html`<button class="chip" style="--c:${t.color}" aria-pressed=${pressed.has(k)} aria-label="${t.name}: ${count[k] || 0}" title=${t.name}
      @click=${() => {
        pressed.has(k) ? pressed.delete(k) : pressed.add(k);
        host.filtersChanged();
      }}>${icon(t.icon)}<small>${count[k] || 0}</small></button>`)}
    ${house.can.events ? html`<button class="chip" @click=${() => (host._choosing = true)} aria-label="Choose what to show" title="Choose what to show">${icon(mdiTune)}</button>` : nothing}
  </div>`;
}

const WHERE = { outdoor: "Outdoor", indoor: "Indoor", both: "Both" };

/** What shows here, for good and on every device: opened by the last of the filter buttons. */
export function chooser(host) {
  if (!host._choosing) return nothing;
  const { house } = host;
  if (!host._offered) {
    host._offered = [];
    const hass = around();
    if (hass) offered(hass, [...house.byId.values()].filter((c) => c.nvr === null), house.others).then((list) => {
      host._offered = list;
      host.requestUpdate();
    });
  }
  const seen = new Set([...house.events.values()].flatMap((d) => Object.values(d.cams).flatMap((list) => list.map((e) => describe(e.kind).type))));
  const always = ["person", "car", "animal", ...(house.recorded.some((c) => c.film) ? ["motion", "live"] : [])];
  const kinds = Object.keys(TYPES).filter((k) => always.includes(k) || seen.has(k) || hidden.has(k));
  const films = house.cameras.filter((c) => typeof house.kept[c.id]?.motion === "boolean");
  const film = (id) => {
    const k = house.kept[id];
    k.motion = !k.motion;
    host.requestUpdate();
    host.hass.post("api/motion", { camera: id, on: k.motion }).catch(() => house.poll());
  };
  const flip = (k) => {
    hidden.has(k) ? hidden.delete(k) : hidden.add(k);
    pressed.delete(k);
    host.filtersChanged();
    host.hass.post("api/show", { hidden: [...hidden] }).catch(() => host.house.poll());
  };
  const place = (what) => {
    Object.assign(house, what);
    house.place();
    host.filtersChanged();
    host.hass.post("api/show", what.indoor ? { indoor: [...what.indoor] } : what).catch(() => house.poll());
  };
  const indoors = (id) => place({ indoor: new Set(house.indoor.has(id) ? [...house.indoor].filter((x) => x !== id) : [...house.indoor, id]) });
  const add = (id) => {
    house.others = house.others.includes(id) ? house.others.filter((x) => x !== id) : [...house.others, id];
    host.requestUpdate();
    host.hass.post("api/others", { cameras: house.others }).catch(() => {}).then(() => house.poll());
  };
  return html`<hc-sheet fixed label="What to show" @hc-close=${() => { host._choosing = false; host._offered = null; }}>
    ${house.mixed ? html`<div class="seg" role="group" aria-label="Events of which cameras">${Object.entries(WHERE).map(([k, name]) => html`<button aria-pressed=${house.where === k} @click=${() => place({ where: k })}>${name}</button>`)}</div>
      <p class="hint">Whose events the page of all cameras shows. A camera's own view always has them.</p>` : nothing}
    ${kinds.map((k) => html`<button class="kind" role="switch" aria-checked=${!hidden.has(k)} style="--c:${TYPES[k].color}" @click=${() => flip(k)}>${icon(TYPES[k].icon)}<span>${TYPES[k].name}</span><i></i></button>`)}
    <p class="hint">On the time track and in the list, for everybody who opens this page.</p>
    ${house.cameras.length > 1 ? html`<h3>Indoor cameras</h3>
      ${house.cameras.map(({ id, name }) => html`<button class="kind" role="switch" aria-checked=${house.indoor.has(id)} style="--c:#fff" @click=${() => indoors(id)}>${icon(mdiHomeOutline)}<span>${name}</span><i></i></button>`)}
      <p class="hint">What they see shows in their own view, and on the page of all cameras only with Indoor or Both above.</p>` : nothing}
    ${host._offered.length ? html`<h3>Cameras from Home Assistant</h3>
      ${host._offered.map(({ id, name }) => html`<button class="kind" role="switch" aria-checked=${house.others.includes(id)} style="--c:#fff" @click=${() => add(id)}>${icon(mdiCctv)}<span>${name}</span><i></i></button>`)}
      <p class="hint">Live on this page too, a Ring doorbell for example. With Ring-MQTT it also has a past here.</p>` : nothing}
    ${films.length ? html`<h3>Record motion</h3>
      ${films.map(({ id, name }) => html`<button class="kind" role="switch" aria-checked=${house.kept[id].motion} style="--c:#fff" @click=${() => film(id)}>${icon(mdiRecordRec)}<span>${name}</span><i></i></button>`)}
      <p class="hint">Rings, and what somebody watches here, are always recorded. A camera on a battery has to be charged more often with this on.</p>` : nothing}
    ${left.list.length ? html`<button class="link" style="margin:12px 0 0" @click=${openMore}>More it can do</button>` : nothing}
  </hc-sheet>`;
}

/** The day's events, newest first. */
export function eventsOf(host, cameras) {
  const from = startOfDay(host.head.now());
  const out = [];
  for (const c of cameras) out.push(...host.house.eventsBetween(c.id, from, addDays(from, 1) - 1).filter((e) => passes(e.kind, pressed)));
  return out.sort((a, b) => b.t - a.t);
}

const AGAIN_MS = [1000, 1500, 2500, 4000, 8000, 15_000, 30_000];

/** An event without its small picture yet: ask again, it is being made. */
const notYet = (e) => ({ target: img }) => {
  const now = img.getAttribute("src");
  img.style.visibility = "hidden";
  const n = Number(/\?again=(\d+)$/.exec(now)?.[1] || 0);
  if (n < AGAIN_MS.length) setTimeout(() => img.getAttribute("src") === now && (img.src = `${eventThumb(e)}?again=${n + 1}`), AGAIN_MS[n]);
};

export function eventList(host, cameras, { limit, current, names }) {
  const list = eventsOf(host, cameras);
  host._more = list.length > limit;
  const from = startOfDay(host.head.now());
  const none = host.house.asking(from, addDays(from, 1) - 1) ? "Asking the recorder what happened this day\u2026" : pressed.size ? "Nothing like that this day." : "Nothing happened this day.";
  if (!list.length) return html`<div class="events"><div class="empty">${none}</div></div>`;
  return html`<div class="events">
    ${list.slice(0, limit).map((e) => {
      const d = describe(e.kind);
      return html`<button class="ev" style="--c:${d.color}" aria-current=${current?.id === e.id} @click=${() => host.openEvent(e)}>
        <img loading="lazy" decoding="async" alt="" src=${eventThumb(e)} @load=${(ev) => (ev.target.style.visibility = "")} @error=${notYet(e)} />
        <span class="cap"><b>${icon(d.icon)}<span>${e.name || d.name}</span></b><em>${clock(e.t, host.hass?.locale)}${d.type === "live" && e.s ? ` \u00b7 ${span(e.s)}` : ""}${names ? ` · ${host.house.byId.get(e.cam)?.name}` : ""}</em></span>
      </button>`;
    })}
  </div>`;
}

export const lowHigh = (quality, onPick) => html`<div class="seg" role="group" aria-label="Quality">
  <button aria-pressed=${quality === "sub"} @click=${() => onPick("sub")}>Low</button>
  <button aria-pressed=${quality === "main"} @click=${() => onPick("main")}>High</button>
</div>`;

/** The calendar, opened by the day button. */
export function openCalendar(host) {
  const iso = (ms) => {
    const d = new Date(ms);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  };
  nativePicker(host, "date", { max: iso(Date.now()), min: iso(Date.now() - 45 * 86400e3), value: iso(host.head.now()) }, (value) => {
    const [y, m, d] = value.split("-").map(Number);
    // The same time of that day.
    const t = new Date(host.head.now());
    t.setFullYear(y, m - 1, d);
    host.jump(Math.min(t.getTime(), Date.now()));
  });
}

/** The device's own picker for a "date" or a "time": onPick(value) once something is chosen. */
export function nativePicker(host, type, { value, ...attributes }, onPick) {
  let input = host.renderRoot.querySelector(`input.pick[type=${type}]`);
  if (!input) {
    input = Object.assign(document.createElement("input"), { type, className: "pick" });
    input.style.cssText = "position:absolute;opacity:0;pointer-events:none;width:1px;height:1px;left:50%;top:50%";
    input.setAttribute("aria-hidden", "true");
    input.tabIndex = -1;
    host.renderRoot.appendChild(input);
  }
  Object.assign(input, attributes, { value });
  input.onchange = () => input.value && onPick(input.value);
  try {
    input.showPicker();
  } catch {
    input.focus();
    input.click();
  }
}
