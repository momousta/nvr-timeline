/**
 * Where a message on a phone leads: Home Assistant's address of this app's page, with more behind it.
 *   /app/<this app>/look/<camera>            that camera, live
 *   /app/<this app>/answer/<camera>/<ring>   somebody rang: picture, sound and microphone at once
 *   /app/<this app>/at/<camera>/<ms>         something was seen then: live for a moment longer, later its recording
 *   /app/<this app>/siren/<camera>           the question whether its siren shall sound
 *   /app/<this app>/alerts/<camera>          the alerts, this camera's first
 */
const LINK = /^(\/app\/[^/]+)\/(look|answer|at|siren|alerts)\/([a-z0-9_]{1,40}|camera\.[a-z0-9_]+)(?:\/([0-9a-f]+))?\/?$/;

/** What the address asks for: { what, camera, more } or null. It counts once, not again on Back or after a reload. */
export function takeLink(at = window.parent) {
  try {
    const [, page, what, camera, more = ""] = LINK.exec(at.location.pathname) || [];
    if (!page) return null;
    at.history.replaceState(at.history.state, "", page + at.location.search);
    return { what, camera, more };
  } catch {
    return null; // another site's frame
  }
}

/** Now, and whenever a message is tapped while this page is open. */
export function onLink(fn) {
  const look = () => {
    const link = takeLink();
    if (link) fn(link);
  };
  look();
  try {
    for (const e of ["location-changed", "popstate"]) window.parent.addEventListener(e, look);
    window.addEventListener("pagehide", () => {
      for (const e of ["location-changed", "popstate"]) window.parent.removeEventListener(e, look);
    });
  } catch {
    // no page of Home Assistant's around this one
  }
}

/*
 * Links to a dashboard that has the cards (cards.js), in the messages of the user's own automations:
 *   /<dashboard>/<page>?...           that page's camera, live
 *   ...?t=<ms>                        at a moment
 *   ...?cgc_src=/local/snapshots/<camera>/<file>   an event
 *   ...?cgc_time=<ms|s|ISO>[&cgc_near=1]  a moment, or with near the event closest to it
 *   ...&live_min=2                    with one of these: live while it is at most so many minutes old
 *   ...?answer=1                      somebody rang: picture, sound and microphone at once
 *   ...?alerts=1                      the camera, with the sheet that snoozes its alerts
 *   ...?cgc_view=live, cgc_fs=1       live; full screen
 * (The cgc_ names are the Camera Gallery Card's: messages already on a phone keep working.)
 */
const MIN = Date.UTC(2020, 0, 1);

export function parseTime(raw) {
  const v = String(raw ?? "").trim();
  let ms = NaN;
  if (/^\d{12,13}(\.\d+)?$/.test(v)) ms = Number(v);
  else if (/^\d{9,10}(\.\d+)?$/.test(v)) ms = Number(v) * 1000;
  else if (/^\d{4}-\d{2}-\d{2}T/.test(v)) ms = Date.parse(v);
  return ms >= MIN && ms < Date.now() + 86400e3 ? ms : null;
}

/** { t, near, file: { cam, kind, stamp }, liveMs, answer, alerts, live, full } or null when the address asks for nothing special. */
export function parseLink(search) {
  const q = new URLSearchParams(search || "");
  const out = {};
  if (q.get("answer") === "1") out.answer = true;
  if (q.get("alerts") === "1") out.alerts = true;
  const t = parseTime(q.get("t")) ?? parseTime(q.get("cgc_time"));
  if (t !== null) out.t = t;
  if (q.get("cgc_near") === "1") out.near = true;
  const m = /\/([a-z0-9_]+)\/([a-z][a-z0-9_]*?)_(\d{8}_\d{6})(?:_snapshot)?\.(?:gif|jpg|mp4)$/.exec(q.get("cgc_src") || "");
  if (m) out.file = { cam: m[1], kind: m[2], stamp: m[3] };
  if (Number(q.get("live_min")) > 0) out.liveMs = Number(q.get("live_min")) * 60e3;
  if (q.get("cgc_view") === "live" || q.get("cgc_live") === "1") out.live = true;
  if (q.get("cgc_fs") === "1") out.full = true;
  return Object.keys(out).length ? out : null;
}

const OURS = /^(t|answer|alerts|live_min|cgc_\w+)$/;

/** The address without the link's own parameters: they count once, not again on Back or a reload. */
export function cleanUrl(href) {
  const u = new URL(href);
  for (const k of [...u.searchParams.keys()]) if (OURS.test(k)) u.searchParams.delete(k);
  return u.pathname + u.search + u.hash;
}

const stampMs = (s) => new Date(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6, 8), +s.slice(9, 11), +s.slice(11, 13), +s.slice(13, 15)).getTime();

/** What a link shows, once the camera's events are known: { event } or { t } or {} (live). */
export async function resolveLink(house, camera, link) {
  if (!link || link.answer || link.live) return {};
  const at = link.file ? stampMs(link.file.stamp) : link.t;
  if (!at || Date.now() - at < (link.liveMs || 0)) return {};
  await house.ready;
  house.want(at);
  await house._loadDays();
  const list = house.eventsBetween(camera.id, at - 15 * 60e3, at + 15 * 60e3);
  const exact = link.file && list.find((e) => e.kind === link.file.kind && e.t === at);
  if (exact) return { event: exact };
  // Its file may have another name by now (a video in which a person was found later), or be gone.
  const near = list.length && list.reduce((a, b) => (Math.abs(b.t - at) < Math.abs(a.t - at) ? b : a));
  if (near && Math.abs(near.t - at) < (link.near ? 5 * 60e3 : link.file ? 30e3 : 0)) return { event: near };
  return { t: at };
}
