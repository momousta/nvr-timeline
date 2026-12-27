/**
 * The cameras' sirens. The recorder doesn't report a siren, so the app keeps count (controls.py). A camera of Home
 * Assistant's has its own: it is told how long, and stopped from here in case it can't count.
 */
export const sirenOn = (hass, c) => !!c.siren && hass?.states?.[c.siren]?.state === "on";

const ends = new Map(); // Home Assistant's sirens that sound -> the timer that stops them

function theirs(hass, cameras, seconds) {
  const ids = cameras.filter((c) => c.other && c.siren).map((c) => c.siren);
  for (const id of ids) {
    clearTimeout(ends.get(id));
    if (seconds) ends.set(id, setTimeout(() => hass.callService("siren", "turn_off", { entity_id: id }), seconds * 1000));
  }
  return ids.length && hass.callService("siren", seconds ? "turn_on" : "turn_off", { entity_id: ids, ...(seconds ? { duration: seconds } : {}) });
}

/** The recorder's: one camera, or all it has. */
function ours(hass, cameras, seconds) {
  const ids = cameras.filter((c) => !c.other && c.siren).map((c) => c.id);
  return ids.length && hass.post("api/siren", { camera: ids.length > 1 ? "all" : ids[0], seconds });
}

/** It stops by itself. */
export const soundSiren = (hass, cameras, seconds) => Promise.all([ours(hass, cameras, seconds), theirs(hass, cameras, seconds)]);
export const silence = (hass, cameras) => soundSiren(hass, cameras, 0);
