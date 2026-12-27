/**
 * The cameras' sirens. A script of the user's sounds them all, if the options name one (it gets the camera, or "all", and the seconds; 0:
 * stop). Else the recorder's are sounded by the app, which keeps count, because the recorder doesn't report a siren (controls.py), and a
 * camera of Home Assistant's has its own: it is told how long, and stopped from here in case it can't count.
 */
import { around } from "./ha.js";

export const sirenOn = (hass, c) => !!c.siren && hass?.states?.[c.siren]?.state === "on";

/** The script, set by house.js, and what it says about itself: shown before it is called. */
export const script = { id: "", get says() { return (this.id && around()?.services?.script?.[this.id.slice(7)]?.description) || ""; } };

const ends = new Map(); // Home Assistant's sirens that sound -> the timer that stops them

function theirs(hass, cameras, seconds) {
  const ids = cameras.filter((c) => c.siren && !c.siren.startsWith("nvr.")).map((c) => c.siren);
  for (const id of ids) {
    clearTimeout(ends.get(id));
    if (seconds) ends.set(id, setTimeout(() => hass.callService("siren", "turn_off", { entity_id: id }), seconds * 1000));
  }
  return ids.length && hass.callService("siren", seconds ? "turn_on" : "turn_off", { entity_id: ids, ...(seconds ? { duration: seconds } : {}) });
}

/** The recorder's: one camera, or all it has. */
function ours(hass, cameras, seconds) {
  const ids = cameras.filter((c) => c.siren?.startsWith("nvr.")).map((c) => c.id);
  return ids.length && hass.post("api/siren", { camera: ids.length > 1 ? "all" : ids[0], seconds });
}

/** It stops by itself. */
export function soundSiren(hass, cameras, seconds) {
  if (script.id) return around().callService("script", "turn_on", { entity_id: script.id, variables: { camera: cameras.length === 1 ? cameras[0].id : "all", seconds } });
  return Promise.all([ours(hass, cameras, seconds), theirs(hass, cameras, seconds)]);
}
export const silence = (hass, cameras) => soundSiren(hass, cameras, 0);
