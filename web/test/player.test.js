import test from "node:test";
import assert from "node:assert/strict";
import { playbackModes } from "../src/core/nvr-api.ts";
import { keepGoing, start } from "../src/core/unlock.js";
import { turned } from "../src/util/safe.js";

test("recordings: the same player everywhere, the browser's own only as the second way, what worked last first", () => {
  assert.deepEqual(playbackModes({ mse: true, nativeHls: true }), ["hlsjs", "native"]);
  assert.deepEqual(playbackModes({ mse: true, nativeHls: true }, "native?"), ["hlsjs", "native"]);
  assert.deepEqual(playbackModes({ mse: true, nativeHls: true }, "native"), ["native", "hlsjs"]);
  assert.deepEqual(playbackModes({ mse: true, nativeHls: false }, "native"), ["hlsjs"]);
  assert.deepEqual(playbackModes({ mse: false, nativeHls: true }), ["native"]);
});

test("the notch, seen from a view that is turned", () => {
  const upright = { t: 59, r: 0, b: 34, l: 0 };
  assert.deepEqual(turned(upright, 0), upright);
  assert.deepEqual(turned(upright, 90), { t: 0, r: 34, b: 0, l: 59 }, "its left side is at the phone's top");
  assert.deepEqual(turned(upright, -90), { t: 0, r: 59, b: 0, l: 34 });
});

test("a video that says it plays and stands still is pushed, one that moves or waits is left alone", (t) => {
  globalThis.document ??= { hidden: false, addEventListener() {} };
  t.mock.timers.enable({ apis: ["setInterval"] });
  const video = (more) => ({ paused: false, ended: false, isConnected: true, readyState: 4, currentTime: 300, news: 0, pause() { this.paused = true; }, async play() { this.paused = false; this.news++; }, ...more });
  const [frozen, slow, fine] = [video(), video({ readyState: 2 }), video()];
  let begins = 0;
  for (const v of [frozen, slow, fine]) keepGoing(v, () => begins++);
  const wait = (ms) => { for (let i = 0; i < ms; i += 250) { t.mock.timers.tick(250); fine.currentTime += 0.25; } };
  wait(1000);
  assert.equal(frozen.currentTime, 300);
  wait(250);
  assert.deepEqual([frozen.currentTime, frozen.news], [300.1, 0], "a small jump after a second");
  wait(2000);
  assert.deepEqual([frozen.currentTime, frozen.news, frozen.paused, begins], [300.1, 1, false, 0], "then a new start");
  wait(4000);
  assert.deepEqual([frozen.news, begins], [1, 1], "then from the beginning");
  assert.deepEqual([slow.pushed, fine.pushed, slow.currentTime], [undefined, undefined, 300]);
  frozen.paused = true;
  wait(9000);
  assert.equal(frozen.pushed, 3, "nobody wants it to play any more");
});
test("a jump of a video at rest ends before it plays, unless nobody wants it any more", async () => {
  const video = () => Object.assign(new EventTarget(), { paused: true, seeking: true, readyState: 4, muted: true, isConnected: false, currentTime: 5, plays: 0, async play() { this.plays++; } });
  const [a, b] = [video(), video()];
  const began = [start(a), start(b, { wants: () => false })];
  await Promise.resolve();
  assert.equal(a.plays, 0);
  for (const v of [a, b]) v.dispatchEvent(new Event("seeked"));
  await Promise.all(began);
  assert.deepEqual([a.plays, b.plays], [1, 0]);
});