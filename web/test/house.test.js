import test from "node:test";
import assert from "node:assert/strict";
import { at, host } from "../src/core/ha.js";
import { House, eventPicture, eventThumb } from "../src/core/house.js";
import { describe, hidden, passes } from "../src/core/kinds.js";
import { cleanUrl, parseLink, resolveLink } from "../src/core/link.js";
import { soundSiren } from "../src/core/siren.js";
import { snoozedUntil, tells } from "../src/core/snooze.js";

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
  assert.equal(eventThumb(got[0]), at(`timeline/t/ch0/person_${T0 + 100}.jpg`));
  assert.deepEqual([h.asking((T0 - 10) * 1000, T0 * 1000), h.asking(T0 * 1000, (T0 + 10) * 1000)], [true, false]);
});

test("a kind that was switched off passes no filter, and what the add-on says replaces what was chosen before", async () => {
  hidden.add("person");
  await house({ cameras: { hidden: ["animal"] } });
  assert.ok(passes("person", new Set()) && !passes("pet", new Set()) && !passes("pet", new Set(["animal"])));
  assert.ok(passes("vehicle", new Set(["car"])) && !passes("vehicle", new Set(["person"])));
  hidden.clear();
});

/** Home Assistant's page around ours, with these states. */
function around(states, asked = []) {
  const hass = {
    states: Object.fromEntries(Object.entries(states).map(([id, [state, attributes = {}]]) => [id, { entity_id: id, state, attributes }])),
    services: { script: { sirens: { description: "The family gets an alert." } } }, callService: async (...a) => void asked.push(a), locale: { language: "en" },
  };
  globalThis.window = { parent: { document: { querySelector: () => ({ hass }) } } };
  return hass;
}

const DOOR = { id: "front_door", name: "Door", nvr: null, detect: { visitor: "binary_sensor.ding" }, cells: { 2: [512, 288, 3] } };
const YARD = { id: "ch0", name: "Yard", nvr: 0, siren: "siren.yard", detect: {}, cells: { 2: [448, 256, 3] } };

test("the user's own files: a name, the quiet ones only when asked for, and links to them", async () => {
  const stamp = "20241003_120000";
  const t = new Date(2024, 9, 3, 12).getTime() / 1000;
  const day = Math.floor(t / 86400);
  const live = { day, e: { [day]: "1" } };
  const files = { "cameras.json": { levels: {}, fine: [], can: {}, clips: true, cameras: [DOOR, YARD] }, "live.json": { now: Date.now() / 1000, coverage: {}, i: {}, ...live },
    [`e/${day}.json`]: { ch0: [[t, "person", 0, 0, "2 people", "sg"], [t + 60, "motion", 0, 0, "", "j"]], front_door: [[t, "garage_door_opened_person", 14.5, 0, "", "v"]] } };
  const h = new House({ base: "/b/", fetchFn: async (url) => ({ ok: true, json: async () => files[url.slice(3).split("?")[0]] || {} }) });
  await h.poll();
  const [person, motion] = h.eventsBetween("ch0", t * 1000, (t + 100) * 1000);
  assert.deepEqual([person.name, person.video, eventPicture(person), eventPicture(motion)], ["2 people", undefined, at(`timeline/c/ch0/person_${t}.gif`), at(`timeline/c/ch0/motion_${t + 60}.jpg`)]);
  assert.deepEqual(h.videoAt("front_door", (t + 5) * 1000).video, { from: t * 1000, to: (t + 14.5) * 1000 });
  assert.deepEqual([passes("motion", new Set()), passes("motion", new Set(["motion"])), passes("garage_door_opened_person", new Set(["person"]))], [false, true, true]);
  assert.deepEqual(["side_garage_door_closed", "house_door_opened_person", "light_off", "dog"].map((k) => describe(k).name), ["Side garage door closed", "House door opened \u00b7 person", "Light off", "Animal"]);
  const link = parseLink(`?cgc_src=/local/snapshots/ch0/person_${stamp}.gif&live_min=2`);
  assert.equal((await resolveLink(h, h.camera("ch0"), link)).event, person);
  assert.deepEqual([h.camera("front-door").name, parseLink("?answer=1"), parseLink("?x=1"), cleanUrl("http://ha/d/front-door?answer=1&x=1")], ["Door", { answer: true }, null, "/d/front-door?x=1"]);
});

test("a camera that the app records has recordings since then, and before that only its videos", async () => {
  const PORCH = { id: "porch", name: "Porch", nvr: null, records: "porch", cells: { 2: [512, 288, 3] } };
  const files = { "cameras.json": { levels: {}, fine: [], can: {}, clips: true, cameras: [DOOR, PORCH, YARD] },
    "live.json": { now: Date.now() / 1000, day: DAY, coverage: {}, i: {}, e: { [DAY]: "1" }, tapes: { porch: (T0 + 500) * 1000 } },
    [`e/${DAY}.json`]: { porch: [[T0 + 100, "person", 20, 0, "", "jv"], [T0 + 900, "person", 20, 0, "", "jv"]] } };
  const h = new House({ base: "/b/", fetchFn: async (url) => ({ ok: true, json: async () => files[url.slice(3).split("?")[0]] || {} }) });
  await h.poll();
  const [before, after] = h.eventsBetween("porch", T0 * 1000, (T0 + 1000) * 1000);
  assert.deepEqual([h.camera("porch").film, before.video, after.video], [false, { from: (T0 + 100) * 1000, to: (T0 + 120) * 1000 }, undefined]);
  assert.deepEqual(["porch", "front_door", "ch0", "nobody"].map((id) => [T0 + 499, T0 + 500].map((s) => h.films(id, s * 1000))), [[true, false], [true, true], [false, false], [false, false]]);
  assert.equal(h.videoAt("porch", (T0 + 110) * 1000).id, before.id);
});
test("the page of all cameras shows the events of the outdoor ones, the indoor ones or both", async () => {
  const cams = ["a", "b", "c"].map((id, n) => ({ id, name: id, nvr: n, cells: { 2: [448, 256, 3] } }));
  const told = async (more) => (await house({ cameras: { cameras: cams, ...more } })).told.map((c) => c.id).join("");
  assert.deepEqual([await told({}), await told({ indoor: ["b"] }), await told({ indoor: ["b"], where: "indoor" }), await told({ indoor: ["b"], where: "both" })], ["abc", "ac", "b", "abc"]);
  assert.deepEqual([await told({ indoor: ["gone"], where: "indoor" }), await told({ indoor: ["a", "b", "c"] })], ["abc", "abc"]); // nothing to choose from: all
  const h = await house({ cameras: { cameras: [...cams, { ...cams[0], id: "d", hidden: true }], indoor: ["d"] } });
  assert.deepEqual([h.mixed, h.told.length, h.recorded.length], [false, 3, 3]); // (an indoor camera that isn't on this page)
});

test("the user's own timers snooze, and their script sounds the sirens", async (t) => {
  t.after(() => host.borrow([]));
  const asked = [];
  const end = new Date(Date.now() + 3600e3).toISOString();
  globalThis.document = Object.assign(new EventTarget(), { hidden: false });
  around({ "timer.front_door": ["active", { finishes_at: end }], "timer.ch0": ["idle"], "siren.yard": ["off"], "binary_sensor.ding": ["off"] }, asked);
  const h = await house({ cameras: { cameras: [DOOR, YARD], siren_script: "script.sirens" } });
  const [door, yard] = h.cameras;
  assert.deepEqual([snoozedUntil(h, door, host.hass), snoozedUntil(h, yard, host.hass), tells(h, yard)], [Date.parse(end), 0, true]);
  await soundSiren(host.hass, [yard], 10);
  await soundSiren(host.hass, h.cameras, 0);
  assert.deepEqual(asked.map((a) => a[2].variables), [{ camera: "ch0", seconds: 10 }, { camera: "all", seconds: 0 }]);
});
