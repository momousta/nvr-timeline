import test from "node:test";
import assert from "node:assert/strict";
import { House, eventThumb } from "../src/core/house.js";
import { hidden, passes } from "../src/core/kinds.js";

const DAY = 20000;
const T0 = DAY * 86400;

async function house({ rows = [], cameras = {}, live = {} } = {}) {
  const files = {
    "cameras.json": { levels: {}, fine: [], can: { track: true, play: true, events: true }, cameras: [{ id: "ch0", name: "Gate", cells: { 2: [448, 256, 3] } }], ...cameras },
    "live.json": { now: Date.now() / 1000, day: DAY, coverage: {}, i: {}, e: { [DAY]: "1" }, ...live },
    [`e/${DAY}.json`]: { ch0: rows },
  };
  const h = new House({ base: "/b/", fetchFn: async (url) => ({ ok: true, json: async () => files[url.slice(3).split("?")[0]] }) });
  await h.poll();
  return h;
}

test("what the recorder listed comes as events, with the address of their pictures", async () => {
  const h = await house({ rows: [[T0 + 100, "person", 20], [T0 + 1000, "vehicle", 9], [T0 + 5000, "pet", 30]], live: { asking: [DAY - 1] } });
  const got = h.eventsBetween("ch0", (T0 + 50) * 1000, (T0 + 2000) * 1000);
  assert.deepEqual(got.map((e) => [e.t / 1000 - T0, e.kind, e.s]), [[100, "person", 20], [1000, "vehicle", 9]]);
  assert.equal(eventThumb(got[0]), `timeline/t/ch0/person_${T0 + 100}.jpg`);
  assert.deepEqual([h.asking((T0 - 10) * 1000, T0 * 1000), h.asking(T0 * 1000, (T0 + 10) * 1000)], [true, false]);
});

test("a kind that was switched off passes no filter, and what the add-on says replaces what was chosen before", async () => {
  hidden.add("person");
  await house({ cameras: { hidden: ["animal"] } });
  assert.ok(passes("person", new Set()) && !passes("pet", new Set()) && !passes("pet", new Set(["animal"])));
  assert.ok(passes("vehicle", new Set(["car"])) && !passes("vehicle", new Set(["person"])));
  hidden.clear();
});
