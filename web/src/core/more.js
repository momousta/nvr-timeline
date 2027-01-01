/**
 * Cameras Home Assistant has besides the recorder's: a Ring doorbell, or any other it shows live. Which of them are here too
 * is chosen on the page (parts.js) and kept by the app. The page asks Home Assistant for their live video itself, as whoever is
 * looking. What a Ring camera has seen is kept by the app, when Ring-MQTT is there too (keeper.py).
 */
import { last } from "./keep.js";

const STREAM = 2; // Home Assistant's CameraEntityFeature.STREAM
const DURATION = 16; // SirenEntityFeature.DURATION
const SHAPE = [448, 256]; // until it has shown its own
const WIDE = 2;

const can = new Map(); // entity -> what Home Assistant says it can do

/** Something about that was changed. */
export const relearn = () => can.clear();

/** -> { frontend_stream_types, two_way_audio }; nothing of it when Home Assistant doesn't answer. */
async function ability(hass, id) {
  if (!can.has(id)) {
    const answer = await hass.callWS({ type: "camera/capabilities", entity_id: id }).catch(() => null);
    if (!answer) return {};
    can.set(id, answer);
  }
  return can.get(id);
}

const streams = (s) => s?.entity_id.startsWith("camera.") && !!(s.attributes.supported_features & STREAM);
const mates = (hass, id) => {
  const device = hass.entities?.[id]?.device_id;
  return device ? Object.values(hass.entities).filter((e) => e.device_id === device && hass.states[e.entity_id]).map((e) => hass.states[e.entity_id]) : [];
};

/** Its device's name ("Front Door", not "Front Door Live view"), unless that device has more than one. */
function nameOf(hass, id) {
  const device = hass.devices?.[hass.entities?.[id]?.device_id];
  const name = mates(hass, id).filter(streams).length === 1 && (device?.name_by_user || device?.name);
  return name || hass.states[id].attributes.friendly_name || id;
}

/** A camera on a Reolink recorder, as Home Assistant's Reolink integration has it: it is here already. */
const recorded = (hass, id) => hass.entities?.[id]?.platform === "reolink" && !!hass.devices?.[hass.entities[id].device_id]?.via_device_id;

/**
 * What can be added, or was (`chosen`): [{ id, name }]. Not what Home Assistant has of the cameras that are here from the user's own
 * go2rtc (`own`): the same name or id is the same camera.
 */
export async function offered(hass, own = [], chosen = []) {
  const here = new Set(own.flatMap((c) => [c.name, `camera.${c.id}`]));
  const ids = Object.values(hass.states).filter(streams).map((s) => s.entity_id).filter((id) => !recorded(hass, id));
  const live = await Promise.all(ids.map(async (id) => (await ability(hass, id)).frontend_stream_types?.includes("web_rtc")));
  return ids.filter((_, i) => live[i]).map((id) => ({ id, name: nameOf(hass, id) })).filter((c) => chosen.includes(c.id) || !(here.has(c.id) || here.has(c.name))).sort((a, b) => a.name.localeCompare(b.name));
}

/** One of them, as the view knows its cameras; null while Home Assistant doesn't have it. `kept`: what the app has of it (house.js). */
export async function describeOther(hass, id, kept) {
  if (!hass?.states[id]) return null;
  const near = mates(hass, id);
  const find = (domain, test = () => true) => near.find((s) => s.entity_id.startsWith(`${domain}.`) && test(s.attributes))?.entity_id || "";
  const shape = kept?.cells["2"] || last(id)?.shape || SHAPE;
  const ring = hass.devices?.[hass.entities?.[id]?.device_id]?.manufacturer === "Ring";
  const bell = find("event", (a) => a.device_class === "doorbell");
  return {
    id, name: nameOf(hass, id), other: true, film: true, online: hass.states[id].state !== "unavailable", hidden: false, rotate: 0,
    wide: shape[0] / shape[1] >= WIDE, cells: kept?.cells || { 2: shape }, past: !!kept, live: id, hd: "", talk: !!(await ability(hass, id)).two_way_audio,
    light: find("light"), detect: bell ? { visitor: bell } : {},
    siren: find("siren", (a) => ring || a.supported_features & DURATION), // only one that ends by itself (Ring's: after half a minute)
    battery: near.some((s) => s.attributes.device_class === "battery" && Number(s.state) >= 0), // live only when it is opened (a wired one's is "unknown")
    // While somebody watches a Ring camera it may not tell what moves there: not live all day on a tablet on the wall.
    brief: ring,
  };
}
