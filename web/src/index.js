/** NVR Timeline's page, for the app's own (index.html), and as cards on a dashboard (cards.js brings this file there). */
import { host, onLoginLost, request, stayNew } from "./core/ha.js";
import { house } from "./core/house.js";
import { onLink } from "./core/link.js";
import { openAlerts, watchHash } from "./ui/alerts.js";
import { close, isOpen, open, openLink } from "./ui/overlay.js";
import "./ui/page.js";
import "./ui/tile.js";

export { openAlerts as alerts, close, house, isOpen, open, openLink };

const NEWS_MS = 120_000; // so long after it something seen is still worth a live look

/** The app's own page: every camera, and one of them over it. */
export function page() {
  const h = house();
  h.alone = true;
  window.nvrTimeline = { open, close, isOpen, house };
  host.start();
  stayNew(true);
  onLink(async ({ what, camera, more }) => {
    if (what === "alerts") return h.ready.then(() => openAlerts({ focus: camera }));
    const how = { live: true, ask: what === "siren" ? "siren" : "" };
    if (what === "answer" && more) {
      // Only a ring of just now opens the microphone, whatever a link says.
      const { fresh, test } = await request(`api/ring/${camera}/${more}`).then((r) => r.json()).catch(() => ({}));
      Object.assign(how, { answer: !!fresh, test });
    } else if (what === "at" && Date.now() - Number(more) > NEWS_MS) Object.assign(how, { live: false, t: Number(more) - 3000 });
    return open(camera, how).catch((e) => console.warn("nvr-timeline:", e.message));
  });
}

/** On a dashboard. `renew()` opens a new login to the app. -> to be called when Home Assistant's page has new states */
export function cards(renew) {
  onLoginLost(renew);
  host.start();
  stayNew(false);
  watchHash();
  return () => host.look();
}
