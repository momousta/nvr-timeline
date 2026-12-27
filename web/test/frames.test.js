import test from "node:test";
import assert from "node:assert/strict";
import { Frames } from "../src/core/frames.js";

const LEVELS = { 2: { step: 10, cells: 12 }, 1: { step: 60, cells: 12 }, h: { step: 300, cells: 12 }, o: { step: 900, cells: 24 } };
const CELLS = { 2: [448, 256, 3], 1: [448, 256, 3], h: [448, 256, 3], o: [224, 128, 6] };
const DAY0 = 20000;
const T0 = DAY0 * 86400;
const settle = () => new Promise((r) => setTimeout(r, 5));

function store(coverage, opts = {}) {
  const asked = [];
  const f = new Frames({
    base: "/b/",
    fetchFn: async (url) => {
      asked.push(url.slice(5));
      if (opts.fail?.(url)) return { ok: false, status: 404 };
      return { ok: true, blob: async () => ({ size: 1000 }) };
    },
    decode: async () => ({ width: 1344, height: 1024, close() {} }),
    ...opts,
  });
  f.setCameras([{ id: "cam", cells: CELLS }], LEVELS, ["2", "1", "h", "o"]);
  f.setDay(DAY0, { cam: coverage });
  return { f, asked };
}

test("a slide shows the coarse picture at once and the fine one when it is there", async () => {
  const { f, asked } = store({ 2: [[0, 100]], 1: [[0, 16]], h: [[0, 3]], o: [[0, 1]] });
  assert.equal(f.pick("cam", T0 + 605, "h"), null);
  await settle();
  // nothing in memory yet: the overview comes too, for the hours around
  assert.deepEqual(asked.sort(), [`cam/h/${DAY0}/${T0 / 3600}.jpg?n=4`, `cam/o/${DAY0}/${T0 / 21600}.jpg?n=2`]);
  let p = f.pick("cam", T0 + 605, "2");
  assert.equal(p.level, "h");
  assert.equal(p.final, false);
  assert.deepEqual([p.sx, p.sy, p.t], [2 * 448, 0, T0 + 600]);
  await settle();
  p = f.pick("cam", T0 + 605, "2");
  assert.equal(p.level, "2");
  assert.equal(p.final, true);
  assert.equal(p.t, T0 + 600);
  // a coarse request later keeps the finer picture that is already there
  assert.equal(f.pick("cam", T0 + 605, "o").level, "2");
});

test("a slide too fast for the sharp pictures shows only the overview, also over the ones it has", async () => {
  const { f } = store({ h: [[0, 287]], o: [[0, 95]] });
  for (const h of [0, 2, 5]) f.pick("cam", T0 + h * 3600, "h"); // some hours are in memory
  f.around("cam", "o", T0, 3);
  await settle();
  const seen = [];
  for (let s = 0; s < 6 * 3600; s += 600) seen.push(f.slide("cam", T0 + s, "o", 40000, {}).level);
  assert.deepEqual([...new Set(seen)], ["o"]);
});

test("a slide loads ahead in its direction, and a late sharp picture doesn't make it flicker", async () => {
  let gate = [];
  const { f, asked } = store({ h: [[0, 287]], o: [[0, 95]] }, { decode: () => new Promise((r) => gate.push(() => r({ width: 1344, height: 1024, close() {} }))) });
  const open = async () => { await settle(); gate.splice(0).forEach((g) => g()); await settle(); };
  f.around("cam", "o", T0 + 12 * 3600, 1);
  f.pick("cam", T0 + 12 * 3600, "h");
  await open();
  asked.length = 0;
  const state = {};
  const levels = [];
  const step = (min) => levels.push(f.slide("cam", T0 + 12 * 3600 - min * 60, "h", -8000, state).level); // back in time, 2.2 h a second
  step(0);
  await settle();
  assert.deepEqual(asked, [`cam/h/${DAY0}/${T0 / 3600 + 11}.jpg?n=12`, `cam/h/${DAY0}/${T0 / 3600 + 10}.jpg?n=12`]);
  step(5); // in the hour before, which hasn't come yet
  await open();
  step(10); // now it is there, but the slide stays as it is for a moment
  step(15);
  assert.deepEqual(levels, ["h", "o", "o", "o"]);
  state.soft = 0;
  step(20);
  assert.equal(levels.at(-1), "h");
});

test("a moment without a picture gives none, and the latest one before it is found across midnight", () => {
  const { f } = store({ h: [[0, 1]], o: [[0, 0]] });
  f.setDay(DAY0 - 1, { cam: { h: [[280, 287]] } });
  assert.equal(f.has("cam", T0 + 7200), false);
  assert.equal(f.latest("cam", T0 + 7200).t, T0 + 300);
  assert.equal(f.latest("cam", T0 + 7200, 3600), null);
  f.setDay(DAY0, { cam: {} });
  assert.equal(f.latest("cam", T0 + 60).t, T0 - 300);
});

test("a sheet being filled is loaded again when it has more", async () => {
  const { f, asked } = store({ 2: [[0, 2]] });
  f.pick("cam", T0 + 5);
  await settle();
  assert.equal(f.pick("cam", T0 + 35), null); // not taken yet: no picture, no request
  await settle();
  assert.equal(asked.length, 1);
  f.setDay(DAY0, { cam: { 2: [[0, 5]] } });
  f.pick("cam", T0 + 35);
  await settle();
  assert.deepEqual(asked.map((u) => u.split("?")[1]), ["n=3", "n=6"]);
  assert.equal(f.pick("cam", T0 + 35).sx, 0); // row 2 of 3 columns
  assert.equal(f.pick("cam", T0 + 35).sy, 256);
});

test("memory stays within the budget: the longest unused sheets go", async () => {
  const { f } = store({ 2: [[0, 8639]] }, { budget: 3 * 1344 * 1024 * 4 });
  for (let i = 0; i < 6; i++) {
    f.pick("cam", T0 + i * 120);
    await settle();
  }
  assert.ok(f.bytes <= f.budget);
  assert.equal(f.sheets.has(`cam/2/${T0 / 120}`), false);
  assert.ok(f.pick("cam", T0 + 5 * 120));
});

test("a failed picture is not asked for in a storm", async () => {
  const { f, asked } = store({ 2: [[0, 11]] }, { fail: () => true });
  for (let i = 0; i < 20; i++) {
    f.pick("cam", T0 + 5);
    await settle();
  }
  assert.equal(asked.length, 1);
});
