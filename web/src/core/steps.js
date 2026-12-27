/**
 * What this page can do besides the recorder's cameras, and what is still missing for it. Home Assistant is asked as whoever is
 * looking, and only its administrators are shown this: the others couldn't do anything about it.
 */
import { offered, relearn } from "./more.js";

const TALK = { domain: "camera", preview_feature: "two_way_audio" }; // Home Assistant's own switch, in its Labs
const HOW = "https://github.com/momousta/nvr-timeline/blob/main/nvr_timeline/DOCS.md#a-ring-doorbell-and-other-cameras";

/** -> { rings: [{ id, name }] Ring's cameras Home Assistant has, talk: is its two-way audio on? }, or null: not for this user. */
export async function lookAround(hass) {
  if (!hass?.user?.is_admin) return null;
  const rings = (await offered(hass)).filter(({ id }) => hass.devices?.[hass.entities?.[id]?.device_id]?.manufacturer === "Ring");
  const labs = await hass.callWS({ type: "labs/list" }).catch(() => ({}));
  const talk = (labs.features || []).find((f) => f.domain === TALK.domain && f.preview_feature === TALK.preview_feature);
  return { rings, talk: talk ? talk.enabled : true };
}

/** What is left to do: [{ id, title, text, button }]. `secure`: the page came over https, so it gets a microphone. */
export function steps(house, around, secure) {
  if (!around || !house.cameras.length) return [];
  const { rings, talk } = around;
  const here = rings.filter(({ id }) => house.others.includes(id));
  const out = [];
  const add = (id, title, text, button = "") => out.push({ id, title, text, button });
  const told = house.cameras.some((c) => c.timer); // by their own automations
  if (!told && !house.phones.length) add("phones", "Messages on your phone", "Install the Home Assistant app on it and log in there. Then it can be chosen here.");
  else if (!told && !house.phones.some((p) => p.on)) add("phones", "Messages on your phone", "With a picture when a camera sees somebody, and with Answer when somebody rings.", "Choose");
  if (!rings.length) {
    const streamed = house.cameras.some((c) => c.film); // from their own go2rtc
    if (!streamed) add("ring", "Ring cameras", "A Ring doorbell shows here too once Home Assistant has it: live, with talk, light and siren.", "Add Ring");
  }
  else if (!here.length) add("show", "Your Ring cameras", rings.map((r) => r.name).join(", "), "Show them");
  else {
    if (!talk) add("talk", "Talk through your Ring cameras", "Home Assistant keeps its two-way audio off until somebody wants it.", "Switch on");
    if (house.can.track && here.some(({ id }) => !house.moves.includes(id))) add("past", "Videos of who rang and what moved", "Kept at your home, without a Ring subscription, with the app Ring-MQTT.", "How");
  }
  if (!secure && house.cameras.some((c) => c.talk)) add("https", "Talk needs https", "A phone hands out its microphone only when Home Assistant's address begins with https.");
  return out;
}

/** Do one of them. -> is there more to see now? */
export async function take(step, { hass, house, around, post }) {
  if (step.id === "show") {
    await post("api/others", { cameras: [...house.others, ...around.rings.map((r) => r.id)] });
    return true;
  }
  if (step.id === "talk") {
    await hass.callWS({ type: "labs/update", ...TALK, enabled: true });
    relearn();
    return true;
  }
  if (step.id === "ring") visit("/config/integrations/dashboard/add?domain=ring");
  if (step.id === "past") window.open(HOW, "_blank", "noopener");
  return false;
}

/** Another page of Home Assistant's, around this one. */
function visit(path) {
  const page = window.parent;
  page.history.pushState(null, "", path);
  page.dispatchEvent(new page.CustomEvent("location-changed", { detail: { replace: false } }));
}
