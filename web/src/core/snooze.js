/**
 * Whose alerts are quiet, and until when. The app keeps that itself, unless the user's own automations send the alerts and have timers for
 * it: then a camera is quiet while timer.<its id> runs.
 */
import { currentHass } from "./ha.js";
import { describe } from "./kinds.js";

export const LENGTHS = [
  { key: "30m", name: "30 min", s: 1800 },
  { key: "1h", name: "1 h", s: 3600 },
  { key: "2h", name: "2 h", s: 7200 },
  { key: "4h", name: "4 h", s: 14400 },
  { key: "8h", name: "8 h", s: 28800 },
  { key: "am", name: "Till 7 AM", hour: 7 },
];

/** The moment (ms) a length that starts now ends. */
export function endOf(length, now = Date.now()) {
  if (length.s) return now + length.s * 1000;
  const d = new Date(now);
  d.setHours(length.hour, 0, 0, 0);
  if (d.getTime() <= now) d.setDate(d.getDate() + 1);
  return d.getTime();
}

/** What can be told of a camera: types. */
export const tellable = (h, c) => (c.other ? (h.moves.includes(c.id) ? ["motion"] : []) : ["person", "car", "animal"].filter((t) => Object.keys(c.detect).some((k) => k !== "motion" && describe(k).type === t)));

/** Its alerts come: something of it is told, to somebody. */
export const tells = (h, c) => !!c.timer || (!!h.alerts[c.id]?.length && h.phones.some((p) => p.on));

/** When a camera's alerts come back (ms), or 0 while they are on. */
export function snoozedUntil(h, c, hass = currentHass()) {
  const until = c.timer ? Date.parse(hass.states[c.timer]?.state) || 0 : h.snoozed[c.id] || 0;
  return until > Date.now() ? until : 0;
}

const hms = (s) => [s / 3600, (s / 60) % 60, s % 60].map((n) => String(Math.floor(n)).padStart(2, "0")).join(":");

/** The user's timers of these cameras, until then (ms); 0: stop them. */
export function runTimers(hass, cameras, until) {
  const entity_id = cameras.map((c) => c.timer);
  return until ? hass.callService("timer", "start", { entity_id, duration: hms(Math.round((until - Date.now()) / 1000)) }) : hass.callService("timer", "cancel", { entity_id });
}
