import test from "node:test";
import assert from "node:assert/strict";
import { Film } from "../src/core/film.js";
import { at } from "../src/core/ha.js";
import { House } from "../src/core/house.js";
import { Watch } from "../src/core/watch.js";

const DOOR = "camera.front_door";
const T = 1_798_000_000; // s
/** A house whose doorbell saw: motion without a video, a ring (its video 2.5 s later, 30 s long), a live view of 10 s. */
async function house() {
  const day = Math.floor(T / 86400);
  const files = {
    "cameras.json": { rev: "1", levels: {}, fine: [], can: {}, others: [], cameras: [{ id: "ch0", name: "Yard" }] },
    "live.json": { now: Date.now() / 1000, day, coverage: {}, i: {}, e: { [day]: "1" }, cameras: "1" },
    [`e/${day}.json`]: { [DOOR]: [[T - 60, "motion", 0, 0], [T, "visitor", 30, 2.5], [T + 100, "live", 10, 0.4]], ch0: [[T, "person", 12]] },
  };
  const h = new House({ base: "/", fetchFn: async (url) => ({ ok: true, json: async () => files[url.slice(1).split("?")[0]] }) });
  await h.poll();
  return h;
}
const kinds = (h, ...at) => at.map((s) => h.videoAt(DOOR, (T + s) * 1000)?.kind);

test("the video that shows a moment is found from just before its event to its end", async () => {
  const h = await house();
  assert.deepEqual(kinds(h, -60, -3, -1, 0, 2, 32, 33, 100, 110, 111), [undefined, undefined, "visitor", "visitor", "visitor", "visitor", undefined, "live", "live", undefined]);
  assert.equal(h.videoAt("ch0", T * 1000), null); // the recorder's have none of their own
});

/** A <video> that has loaded as soon as it has an address. */
class Video extends EventTarget {
  currentTime = 0;
  readyState = 0;
  paused = true;
  set src(url) {
    this.url = url;
    this.currentTime = 0;
    this.readyState = 4;
    this.dispatchEvent(new Event("loadedmetadata"));
  }
  removeAttribute() {
    this.url = "";
    this.readyState = 0;
  }
  load() {}
  async play() {
    this.paused = false;
    this.dispatchEvent(new Event("playing"));
  }
  pause() {
    this.paused = true;
    this.dispatchEvent(new Event("pause"));
  }
}

test("it plays from the moment it is asked for, jumps within, and is idle where there is none", async () => {
  const h = await house();
  const v = new Video();
  const states = [];
  const film = new Film(v, () => states.push(film.state), (cam, ms) => h.videoAt(cam, ms));
  film.play(null, { id: DOOR }, (T + 12.5) * 1000);
  assert.deepEqual([v.url, v.currentTime, film.clock()], [at(`timeline/v/${DOOR}/visitor_${T}.mp4`), 10, (T + 12.5) * 1000]);
  film.play(null, { id: DOOR }, (T + 22.5) * 1000);
  assert.deepEqual([v.currentTime, states], [20, ["starting", "playing"]]);
  film.play(null, { id: DOOR }, T * 1000); // when they rang: the camera was still waking up
  assert.equal(v.currentTime, 0);
  film.toggle();
  film.play(null, { id: DOOR }, (T - 60) * 1000);
  assert.deepEqual([v.url, film.status, states], ["", null, ["starting", "playing", "paused", "idle"]]);
});

test("the app is told again and again who is watched, and at once when nobody is", async (t) => {
  const told = [];
  globalThis.document = { baseURI: "http://ha/x/" };
  globalThis.fetch = async (_, { body }) => (told.push(JSON.parse(body)), { json: async () => ({ filmed: true }) });
  let now = 1000;
  t.mock.method(performance, "now", () => now);
  const w = new Watch(() => {});
  for (; now < 13_000; now += 500) w.now(DOOR);
  await new Promise(setImmediate);
  assert.ok(w.since > 0);
  w.now("");
  assert.deepEqual([told.map((x) => x.on), w.since], [[true, true, true, false], 0]);
});
