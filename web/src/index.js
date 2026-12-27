/** NVR Timeline's own page: every camera, and one of them over it. */
import { host } from "./core/ha.js";
import { house } from "./core/house.js";
import { onLink } from "./core/link.js";
import { openAlerts } from "./ui/alerts.js";
import { close, isOpen, open } from "./ui/overlay.js";
import "./ui/page.js";

window.nvrTimeline = { open, close, isOpen, house };
const page = document.querySelector("home-cameras");
page.hass = host.hass;
host.changed.on((hass) => (page.hass = hass));
host.start();

const NEWS_MS = 120_000; // so long after it something seen is still worth a live look

onLink(async ({ what, camera, more }) => {
  const h = house();
  if (what === "alerts") return h.ready.then(() => openAlerts({ focus: camera }));
  const how = { live: true, ask: what === "siren" ? "siren" : "" };
  if (what === "answer" && more) {
    // Only a ring of just now opens the microphone, whatever a link says.
    const { fresh, test } = await fetch(new URL(`api/ring/${camera}/${more}`, document.baseURI)).then((r) => r.json()).catch(() => ({}));
    Object.assign(how, { answer: !!fresh, test });
  } else if (what === "at" && Date.now() - Number(more) > NEWS_MS) Object.assign(how, { live: false, t: Number(more) - 3000 });
  return open(camera, how).catch((e) => console.warn("nvr-timeline:", e.message));
});
