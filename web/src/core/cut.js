/**
 * A part of a camera's recording as a file: the add-on reads it from the recorder (much faster than it plays), then the phone
 * downloads it. One at a time, and it goes on when its page is closed: the file comes when it is ready.
 */
import { Signal, nvrBase, sleep } from "./ha.js";
import { messageOf } from "./nvr-api.ts";
import { download, nvrCall } from "./record.js";

export const LONGEST_S = { sub: 60 * 60, main: 15 * 60 }; // the add-on's limits
export const NEWEST_MS = 10_000; // the recorder has stored what is older than this
const MB_A_MINUTE = { sub: 8.5, main: 42 };
const POLL_MS = 400;
const MISSES = 20; // the phone slept, or changed networks: asked again this often

/** About how large it will be: "4 MB". */
export function sizeOf(ms, quality) {
  const mb = (ms / 60e3) * MB_A_MINUTE[quality];
  return mb < 10 ? `${Math.max(1, Math.round(mb))} MB` : mb < 1000 ? `${Math.round(mb / 5) * 5} MB` : `${(mb / 1000).toFixed(1)} GB`;
}

let current = null;
export const cutting = () => current;
/** Every step of it: (cut), whose `state` is waiting, reading, done (`file`), error (`error`) or cancelled. */
export const cuts = new Signal();

export function startCut(hass, camera, { from, to, quality }) {
  const cut = { hass, camera, from, to, quality, state: "reading", progress: 0, id: "", file: "", error: "" };
  current = cut;
  cuts.emit(cut);
  run(cut).then((file) => Object.assign(cut, { state: "done", file }), (err) => Object.assign(cut, cut.stopped ? { state: "cancelled" } : { state: "error", error: messageOf(err) }))
    .then(() => {
      current = null;
      cuts.emit(cut);
    });
  return cut;
}

export function cancelCut(cut = current) {
  if (!cut) return;
  cut.stopped = true;
  if (cut.id) nvrCall(cut.hass, `api/cut/${cut.id}/cancel`, { body: {} }).catch(() => {});
}

async function run(cut) {
  const { hass, camera, from, to, quality } = cut;
  let r = await nvrCall(hass, "api/cut", { body: { channel: camera.nvr ?? camera.id, stream: quality, from: Math.round(from), to: Math.round(to), title: camera.name } });
  cut.id = r.id;
  if (cut.stopped) cancelCut(cut);
  for (let misses = 0; r.state === "waiting" || r.state === "reading"; ) {
    Object.assign(cut, { state: r.state, progress: Math.max(cut.progress, r.progress) });
    cuts.emit(cut);
    await sleep(POLL_MS);
    try {
      r = await nvrCall(hass, `api/cut/${cut.id}`);
      misses = 0;
    } catch (err) {
      if (err.code === "gone" || ++misses > MISSES) throw err;
      await sleep(1000);
    }
  }
  if (r.state !== "done" || cut.stopped) throw new Error(r.message || "It was stopped.");
  download(`${await nvrBase(hass)}${r.url}`, r.file);
  return r.file;
}
