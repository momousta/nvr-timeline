import test from "node:test";
import assert from "node:assert/strict";
import { under } from "../src/core/glow.js";
import { TYPES, hidden, quiet } from "../src/core/kinds.js";

const at = (events) => ({ eventsBetween: (_cam, from, to) => events.filter((e) => e.t >= from && e.t <= to) });
const MIN = 60_000;
const none = new Set();

test("a camera glows in the colour of the event under the line, and says how long that holds", () => {
  const h = at([{ t: 100 * MIN, kind: "vehicle", s: 60 }, { t: 130 * MIN, kind: "person", s: 0 }]);
  assert.deepEqual(under(h, "a", 100.5 * MIN, 1000, none), { color: TYPES.car.color, from: 100 * MIN - 1000, to: 101 * MIN + 1000 });
  assert.deepEqual(under(h, "a", 110 * MIN, 1000, none), { color: "", from: 101 * MIN + 1000, to: 130 * MIN - 1000 });
  assert.equal(under(h, "a", 130 * MIN, 1000, none).color, TYPES.person.color, "one without a length counts for its margin");
});

test("of several at once the most telling one counts, and only what the track shows", () => {
  const h = at([{ t: 0, kind: "vehicle", s: 100 }, { t: 10_000, kind: "visitor", s: 5 }, { t: 12_000, kind: "pet", s: 100 }]);
  assert.equal(under(h, "a", 12_500, 500, none).color, TYPES.visitor.color);
  assert.equal(under(h, "a", 12_500, 500, new Set(["animal"])).color, TYPES.animal.color, "a pressed filter button");
  hidden.add("visitor");
  assert.equal(under(h, "a", 12_500, 500, none).color, TYPES.car.color, "hidden types never");
  hidden.clear();
  quiet.add("motion");
  assert.equal(under(at([{ t: 0, kind: "motion", s: 9 }]), "a", 1000, 0, none).color, "", "motion only with its button");
  quiet.clear();
});