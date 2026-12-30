/** What the events are on the page: a type (the filter buttons), a name and a colour. */
import { mdiAccount, mdiBellRing, mdiCar, mdiDoor, mdiDog, mdiEye, mdiGarageVariant, mdiLightbulb, mdiMotionSensor, mdiPackageVariant } from "@mdi/js";

/** The filter buttons, in order. */
export const TYPES = {
  person: { name: "People", icon: mdiAccount, color: "#ffb02e" },
  car: { name: "Cars", icon: mdiCar, color: "#4ea1ff" },
  animal: { name: "Animals", icon: mdiDog, color: "#5fd068" },
  visitor: { name: "Doorbell", icon: mdiBellRing, color: "#ff6b6b" },
  // Only in the user's own files (files.py).
  door: { name: "Doors", icon: mdiGarageVariant, color: "#c08bff" },
  light: { name: "Lights", icon: mdiLightbulb, color: "#ffe27a" },
  // Not of the recorder's cameras: what moved, and what somebody watched.
  motion: { name: "Motion", icon: mdiMotionSensor, color: "#8a94a3" },
  live: { name: "Live views", icon: mdiEye, color: "#45d0c4" },
};

/** An event's kind, as the add-on calls it (events.py), or the beginning of a file's name -> its type, a name, an icon of its own. */
const KINDS = [
  [/^person/, "person", "Person"],
  [/^(vehicle|car)/, "car", "Car"],
  [/^(pet|dog|cat|animal)/, "animal", "Animal"],
  [/^(visitor|ding|doorbell)/, "visitor", "Someone rang"],
  [/^package/, "visitor", "Package", mdiPackageVariant],
  [/^live/, "live", "Live view"],
  [/^light_on/, "light", "Light on"],
  [/^light_off/, "light", "Light off"],
];
/** "garage_door_opened", "side_garage_door_closed", "front_door_open_sent": which one, and which way. */
const DOOR = /^((?:[a-z]+_)*?(garage_)?door)_(open_sent|opening|opened|open)?/;

const described = new Map();

/** { type, name, icon, color, person } of an event's kind. "..._person" at its end: somebody was there too. */
export function describe(kind) {
  let d = described.get(kind);
  if (!d) {
    const person = /_person$/.test(kind);
    const door = DOOR.exec(kind);
    const words = door?.[1].replaceAll("_", " ");
    const [, type, name, icon = TYPES[type].icon] = door
      ? [0, "door", `${words[0].toUpperCase()}${words.slice(1)} ${door[3] ? "opened" : "closed"}`, door[2] ? mdiGarageVariant : mdiDoor]
      : KINDS.find(([re]) => re.test(kind)) || [0, person ? "person" : "motion", person ? "Person" : "Motion"];
    d = { type, name: person && type !== "person" ? `${name} \u00b7 person` : name, icon, color: TYPES[type].color, person };
    described.set(kind, d);
  }
  return d;
}

/** Of several events at one moment, the one with the lowest number tells most. */
export const RANK = { visitor: 0, person: 1, car: 2, door: 3, animal: 4, live: 5, light: 6, motion: 7 };

/** Types nobody here wants to see: chosen on the page (parts.js), kept by the add-on for every device. */
export const hidden = new Set();
/** Types that come many times a day: only after their button is pressed. */
export const quiet = new Set();

/** Does an event pass the pressed filter buttons? None pressed: all do, but the quiet ones. */
export function passes(kind, pressed) {
  const { type, person } = describe(kind);
  if (hidden.has(type)) return false;
  return pressed.size ? pressed.has(type) || (person && pressed.has("person")) : !quiet.has(type);
}
