import test from "node:test";
import assert from "node:assert/strict";
import { justUnlocked, start, unlock } from "../src/core/unlock.js";

const no = () => Promise.reject(Object.assign(new Error("no"), { name: "NotAllowedError" }));
/** `allows(v)`: what the browser says to play(). */
const video = (allows, more = {}) => ({ muted: false, srcObject: null, loads: 0, plays: 0, hasAttribute: () => false, load() { this.loads++; }, play() { this.plays++; return allows(this) ? Promise.resolve() : no(); }, ...more });

test("sound needs a tap: it plays without", async () => {
  const v = video((x) => x.muted);
  let told = 0;
  await start(v, { muted: () => told++, refused: () => assert.fail("it plays") });
  assert.deepEqual([v.muted, told, !!v.refused], [true, 1, false]);
});

test("everything needs a tap (an iPhone in Low Power Mode): that is said, and the next tap starts it, not pauses it", async () => {
  let tapped = false;
  const v = video(() => tapped);
  let told = 0;
  await start(v, { refused: () => told++ });
  assert.deepEqual([!!v.refused, told, justUnlocked(v)], [true, 1, false]);
  tapped = true;
  unlock([v]);
  assert.deepEqual([!!v.refused, v.plays, v.loads, justUnlocked(v)], [false, 3, 0, true]);
});

test("a recording that was refused begins anew", async () => {
  const v = video(() => false);
  let anew = 0;
  await start(v, { again: () => anew++ });
  unlock([v]);
  unlock([v]);
  assert.deepEqual([anew, v.plays], [1, 2]);
});

test("a tap readies the videos that have nothing yet, and leaves the others alone", () => {
  const idle = video(() => true), busy = video(() => true, { srcObject: {} }), film = video(() => true, { hasAttribute: () => true });
  unlock([idle, busy, film]);
  assert.deepEqual([idle, busy, film].map((v) => v.loads + v.plays), [1, 0, 0]);
});