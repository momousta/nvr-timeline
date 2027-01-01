/**
 * What the add-on knows, once per page and shared by every view on it: the cameras it found, which pictures exist, and what
 * happened.
 *
 * live.json is asked for every LIVE_MS while a view is in sight: it brings today's pictures and says which other days have
 * changed, so nothing else is asked for twice.
 */
import { Signal, around, at, host, request } from "./ha.js";
import { Frames } from "./frames.js";
import { forgetBut, reshaped } from "./keep.js";
import { hidden, quiet } from "./kinds.js";
import { describeOther } from "./more.js";
import { script } from "./siren.js";

const BASE = at("timeline/");
const LIVE_MS = 10_000;
const DAY = 86400;
const VIDEO_MS = 3700e3; // no video of a camera without a recorder is longer (views.py)
const EARLY_MS = 1500; // just before it begins it is meant too

const ABLE = { moment: true }; // what this version's view can do (a page beside it may ask: homeCameras.house().can.moment)

export class House {
  constructor({ base = BASE, fetchFn } = {}) {
    this.base = base;
    this.fetchFn = fetchFn || request;
    this.changed = new Signal();
    this.frames = new Frames({ base, fetchFn: this.fetchFn, onReady: () => this.changed.emit("picture"), budget: budget() });
    this.cameras = [];
    this.byId = new Map();
    this.events = new Map(); // UTC day -> { rev, cams: camera -> [event] }
    this.live = null;
    this.problem = "";
    this.setup = null; // the first start: { may, address, username, found }, while the app has no recorder it can use
    this.can = { ...ABLE, track: true, play: true, events: true }; // what this add-on offers: pictures, recordings, what happened
    this.others = []; // the cameras of Home Assistant's chosen to be here too (more.js): their entities
    this.kept = {}; // what the app keeps of them: entity -> { cells, motion: does a movement make a video? (null: it can't) }
    this.bells = []; // those of them where somebody can ring
    this.moves = []; // those of them that tell when something moves
    this.phones = []; // { id, name, on }: the phones that can be told
    this.alerts = {}; // camera -> what of it they are told: types (kinds.js)
    this.snoozed = {}; // camera -> until when they aren't (ms)
    this.ai = { id: "", problem: "" }; // which AI of Home Assistant's names who is seen, and why it couldn't the last time
    this.alone = false; // on the app's own page, not on a dashboard
    this._ours = []; // the recorder's, and those of the user's own go2rtc
    this.recorded = []; // the ones that show and have a past here
    this.indoor = new Set(); // the ids of those that are indoors
    this.where = "outdoor"; // whose events the page of all cameras shows: theirs ("indoor"), the others', or "both"
    this.told = []; // which of `recorded` these are
    this._days = new Map(); // UTC day -> rev of the coverage loaded
    this._users = 0;
    this._wantDays = new Set();
    this.ready = new Promise((resolve) => (this._resolve = resolve));
    reshaped.on(() => this._join().then((new_) => new_ && this.changed.emit("cameras")));
  }

  /** A view came into sight: keep up to date until the returned function is called. */
  use() {
    if (++this._users === 1) this._start();
    let on = true;
    return () => {
      if (!on) return;
      on = false;
      if (--this._users === 0) this._stop();
    };
  }

  _start() {
    this._onVisible ||= () => !document.hidden && this.poll();
    document.addEventListener("visibilitychange", this._onVisible);
    this.poll();
  }

  _stop() {
    clearTimeout(this._timer);
    document.removeEventListener("visibilitychange", this._onVisible);
  }

  async _json(path) {
    const r = await this.fetchFn(this.base + path, { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
    return r.json();
  }

  async poll() {
    clearTimeout(this._timer);
    if (typeof document !== "undefined" && document.hidden) return;
    const run = (this._poll = (this._poll || 0) + 1);
    try {
      if (!this.cameras.length) await this._loadCameras();
      const live = await this._json(`live.json?_=${Date.now()}`);
      if (run !== this._poll) return;
      if (live.cameras !== this._rev || this.setup) await this._loadCameras(); // one more, or another name; or the recorder is still being connected
      else if (this.others.length) await this._join();
      this.live = live;
      this.frames.setDay(live.day, live.coverage);
      this._days.set(live.day, "live");
      for (const d of [live.day, live.day - 1]) this._wantDays.add(d); // the evening before too: a slide back needs it at once
      await this._loadDays();
      this.problem = Date.now() / 1000 - live.now > 120 ? "The timeline has stopped updating." : live.problem || "";
      this._resolve(this);
      this.changed.emit("live");
    } catch (err) {
      if (run !== this._poll) return;
      this.problem = this.cameras.length ? "" : err.told || "Can't reach the app.";
      this.changed.emit("problem");
      console.debug("nvr-timeline:", err);
    } finally {
      if (run === this._poll && this._users) this._timer = setTimeout(() => this.poll(), this.cameras.length ? LIVE_MS : 2000);
    }
  }

  async _loadCameras() {
    const d = await this._json(`cameras.json?_=${Date.now()}`);
    this.setup = d.setup || null;
    if (!d.cameras.length) throw Object.assign(new Error(d.problem), { told: d.problem });
    this._rev = d.rev;
    this.can = { ...ABLE, ...d.can };
    hidden.clear();
    for (const type of d.hidden || []) hidden.add(type);
    this.others = d.others || [];
    this.kept = d.kept || {};
    this.bells = d.bells || [];
    this.moves = d.moves || [];
    this.phones = d.phones || [];
    this.alerts = d.alerts || {};
    this.snoozed = d.snoozed || {};
    this.ai = { id: d.ai || "", problem: d.ai_problem || "" };
    this.indoor = new Set(d.indoor);
    this.where = d.where || "outdoor";
    script.id = d.siren_script || "";
    quiet.clear();
    if (d.clips) for (const type of ["light", "motion"]) quiet.add(type);
    forgetBut(this.others);
    this._ours = d.cameras.map((c) => ({ ...c, past: true, film: c.nvr === null && !c.records }));
    this._all = "";
    await this._join();
    this.place();
    this.frames.setCameras([...d.cameras, ...Object.entries(this.kept).map(([id, { cells }]) => ({ id, cells }))], d.levels, d.fine);
  }

  /** The recorder's cameras, then Home Assistant's that were chosen. -> has anything about them changed? */
  async _join() {
    const hass = around();
    const others = (await Promise.all(this.others.map((id) => describeOther(hass, id, this.kept[id])))).filter(Boolean);
    const all = [...this._ours, ...others].map((c) => (hass?.states[`timer.${c.id}`] ? { ...c, timer: `timer.${c.id}` } : c));
    const now = JSON.stringify(all);
    if (now === this._all) return false;
    this._all = now;
    this.cameras = all.filter((c) => !c.hidden); // the grid's, and the swipes'
    this.recorded = this.cameras.filter((c) => c.past);
    this.place();
    this.byId = new Map(all.map((c) => [c.id, c]));
    host.borrow(all.flatMap((c) => [c.light, c.siren, c.timer, ...Object.values(c.detect || {})]).filter(Boolean));
    return true;
  }

  /** There are indoor cameras here, and others. */
  get mixed() {
    return new Set(this.cameras.map((c) => this.indoor.has(c.id))).size > 1;
  }

  /** Whose events the page of all cameras shows. In its own view a camera always has them. */
  place() {
    const all = this.where === "both" || !this.mixed;
    this.told = this.recorded.filter((c) => all || this.indoor.has(c.id) === (this.where === "indoor"));
  }

  /** A camera by its id, or by the name of its page on a dashboard: "front-right" is front_right. */
  camera(id) {
    return this.byId.get(id) || this.byId.get(String(id).replaceAll("-", "_")) || null;
  }

  /** Something changes in a moment (a live view that is recorded begins or ends): ask then, not at the next round. */
  soon() {
    this._soon?.forEach(clearTimeout);
    this._soon = [2000, 4500].map((ms) => setTimeout(() => this._users && this.poll(), ms));
  }

  /** Since when (ms) a live view is being recorded (views.py), or 0. */
  recording(cam) {
    const { rec, now } = this.live || {};
    return rec?.[cam] && Date.now() / 1000 - now < 45 ? rec[cam] * 1000 : 0; // an old answer says nothing about now
  }

  /** Have the pictures and events around a moment (ms) known. */
  want(ms) {
    const day = Math.floor(ms / 1000 / DAY);
    for (const d of [day, day - 1]) this._wantDays.add(d);
    if (this.live) this._loadDays();
  }

  async _loadDays() {
    const jobs = [];
    for (const day of this._wantDays) {
      const rev = this.live.i[day];
      if (rev && day !== this.live.day && this._days.get(day) !== rev) {
        this._days.set(day, rev);
        jobs.push(this._json(`i/${day}.json?r=${rev}`).then((c) => this.frames.setDay(day, c), () => this._days.delete(day)));
      }
      const erev = this.live.e[day];
      if (erev && this.events.get(day)?.rev !== erev) {
        const had = this.events.get(day);
        this.events.set(day, { rev: erev, cams: had?.cams || {} });
        jobs.push(this._json(`e/${day}.json?r=${erev}`).then((e) => this.events.set(day, { rev: erev, cams: this._parse(e) }), () => this.events.delete(day)));
      }
    }
    if (jobs.length) this._loading = Promise.all([this._loading, ...jobs]).then(() => this.changed.emit("days"));
    await this._loading; // also what an earlier call is still fetching
  }

  /** The recorder hasn't been asked yet what some camera saw between two moments (ms): right after the first start. */
  asking(from, to) {
    return (this.live?.asking || []).some((d) => d >= Math.floor(from / 1000 / DAY) && d <= Math.floor(to / 1000 / DAY));
  }

  /** All that this camera has of a moment (ms) is a video of an event, if any: nobody records it, or the app does since later. */
  films(cam, ms) {
    const c = this.byId.get(cam);
    return !!c && (c.film || (c.nvr === null && ms < (this.live?.tapes?.[cam] ?? Infinity)));
  }

  /** A camera's events between two moments (ms), oldest first. */
  eventsBetween(cam, from, to) {
    const out = [];
    for (let d = Math.floor(from / 1000 / DAY); d <= Math.floor(to / 1000 / DAY); d++) {
      const list = this.events.get(d)?.cams[cam];
      if (!list?.length) continue;
      if (list[0].t >= from && list[list.length - 1].t <= to) out.push(...list);
      else for (const e of list) if (e.t >= from && e.t <= to) out.push(e);
    }
    return out;
  }

  /**
   * camera -> [[start (s), kind, seconds, ...]] as events: { cam, t (ms), kind, s, id }. One of a camera without a recorder has, as a
   * fourth, how much later than the start its video begins. Then `video`: { from, to } (ms), or null when there is none. One from the
   * user's own files has two more: `name` (who or what it was) and `files` (files.py: "s", "j", "g", "v").
   */
  _parse(byCam) {
    const out = {};
    for (const [cam, list] of Object.entries(byCam)) {
      out[cam] = list.map(([t, kind, s, begins = 0, name = "", files = ""]) => {
        const film = cam.includes(".") || this.films(cam, t * 1000);
        const e = { cam, t: t * 1000, kind, s, name, files, id: `${cam}/${kind}_${t}` };
        return film ? { ...e, s: s && Math.max(1, begins + s), video: s ? { from: e.t + begins * 1000, to: e.t + (begins + s) * 1000 } : null } : e;
      });
    }
    return out;
  }

  /** The event whose own video shows a moment (ms) of a camera without a recorder, or null. */
  videoAt(cam, ms) {
    const near = this.eventsBetween(cam, ms - VIDEO_MS, ms + EARLY_MS).filter((e) => e.video && ms > Math.min(e.t, e.video.from) - EARLY_MS && ms < e.video.to);
    return near.sort((a, b) => Math.abs(a.t - ms) - Math.abs(b.t - ms))[0] || null;
  }
}

/** Its video. */
export const eventVideo = (e) => `${BASE}v/${e.id}.mp4`;

/** Its small picture. */
export const eventThumb = (e) => `${BASE}t/${e.id}.jpg`;

/** What there is to look at when there is no video of it: its GIF, its photo, else the small picture. */
export const eventPicture = (e) => (e.files.includes("g") ? `${BASE}c/${e.id}.gif` : /[sj]/.test(e.files) ? `${BASE}c/${e.id}.jpg` : eventThumb(e));

/** Memory for decoded pictures: less on a small phone. */
function budget() {
  const gb = globalThis.navigator?.deviceMemory || 4;
  return (gb <= 3 ? 110 : gb <= 6 ? 180 : 280) * (1 << 20);
}

let shared = null;
export const house = () => (shared ||= new House());
