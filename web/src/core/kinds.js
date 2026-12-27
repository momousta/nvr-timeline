/** What the recorder's events are on the page: a type (the filter buttons), a name and a colour. */
import { mdiAccount, mdiBellRing, mdiCar, mdiDog, mdiPackageVariant } from "@mdi/js";

/** The filter buttons, in order. */
export const TYPES = {
  person: { name: "People", icon: mdiAccount, color: "#ffb02e" },
  car: { name: "Cars", icon: mdiCar, color: "#4ea1ff" },
  animal: { name: "Animals", icon: mdiDog, color: "#5fd068" },
  visitor: { name: "Doorbell", icon: mdiBellRing, color: "#ff6b6b" },
};

/** An event's kind, as the add-on calls it (events.py) -> its type, a name, an icon of its own. */
const KINDS = {
  person: ["person", "Person"],
  vehicle: ["car", "Car"],
  pet: ["animal", "Animal"],
  visitor: ["visitor", "Someone rang"],
  package: ["visitor", "Package", mdiPackageVariant],
};
const DESCRIBED = Object.fromEntries(Object.entries(KINDS).map(([kind, [type, name, icon = TYPES[type].icon]]) => [kind, { type, name, icon, color: TYPES[type].color }]));

/** { type, name, icon, color } of an event's kind. */
export const describe = (kind) => DESCRIBED[kind];

/** Types nobody here wants to see: chosen on the page (parts.js), kept by the add-on for every device. */
export const hidden = new Set();

/** Does an event pass the pressed filter buttons? None pressed: all do. */
export function passes(kind, pressed) {
  const { type } = describe(kind);
  return !hidden.has(type) && (!pressed.size || pressed.has(type));
}
