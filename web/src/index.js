/** NVR Timeline's own page: every camera, and one of them over it. */
import { host } from "./core/ha.js";
import { house } from "./core/house.js";
import { close, isOpen, open } from "./ui/overlay.js";
import "./ui/page.js";

window.nvrTimeline = { open, close, isOpen, house };
const page = document.querySelector("home-cameras");
page.hass = host.hass;
host.changed.on((hass) => (page.hass = hass));
host.start();
