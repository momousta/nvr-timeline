import test from "node:test";
import assert from "node:assert/strict";
import { Live } from "../src/core/live.js";

const soon = async () => {
  for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r));
};

test("a piece of video that comes between the last one's end and the event that says so stops nothing", async (t) => {
  let buffer;
  let source;
  let ws;
  globalThis.document = Object.assign(new EventTarget(), { hidden: true, baseURI: "http://ha/x/" });
  globalThis.URL.createObjectURL = () => "blob:1";
  globalThis.URL.revokeObjectURL = () => {};
  globalThis.window = {
    MediaSource: class extends EventTarget {
      static isTypeSupported = () => true;
      readyState = "open";
      constructor() {
        super();
        source = this;
      }
      addSourceBuffer() {
        return (buffer = Object.assign(new EventTarget(), {
          updating: false,
          taken: [],
          appendBuffer(d) {
            if (this.updating) throw Object.assign(new Error("still processing"), { name: "InvalidStateError" });
            this.updating = true;
            this.taken.push(d);
          },
        }));
      }
    },
  };
  globalThis.WebSocket = class {
    readyState = 1;
    constructor() { ws = this; }
    send() {}
    close() {}
  };
  const video = { addEventListener() {}, getAttribute: () => null, removeAttribute() {}, load() {}, play: async () => {}, currentTime: 0, buffered: { length: 0 } };
  const live = new Live(video);
  t.after(() => live.close());
  live.open("ch0");
  await soon();
  ws.onopen();
  source.dispatchEvent(new Event("sourceopen"));
  await ws.onmessage({ data: JSON.stringify({ type: "mse", value: 'video/mp4; codecs="avc1.640029"' }) });
  const piece = (d) => ws.onmessage({ data: d });
  await piece(1);
  buffer.updating = false; // taken in; its event waits in the browser's queue
  await piece(2);
  await piece(3);
  buffer.dispatchEvent(new Event("updateend")); // the first one's
  assert.equal(live.state, "connecting"); // not "waiting": it didn't start again
  buffer.updating = false;
  buffer.dispatchEvent(new Event("updateend")); // the second one's
  assert.deepEqual(buffer.taken, [1, 2, 3]);
});
