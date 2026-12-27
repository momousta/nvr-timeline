/** The last live picture of a camera that isn't the recorder's, kept on this device: there is no other one of it. */
import { Signal } from "./ha.js";

const KEY = "nt-last-";
const WIDTH = 480;
const known = new Map(); // camera -> { image, t (ms), shape: [w, h] } or null
let here = null; // the cameras that may have one, once that is known

/** A camera's picture has another shape than before. */
export const reshaped = new Signal();

/** -> { image, t, shape } or null. `onReady`: later, when its image isn't read yet. */
export function last(id, onReady) {
  if (!known.has(id)) {
    known.set(id, null);
    try {
      const k = JSON.parse(localStorage.getItem(KEY + id));
      if (k) {
        const image = new Image();
        image.src = k.src;
        known.set(id, { image, t: k.t, shape: k.shape });
      }
    } catch {
      // none yet, or none allowed
    }
  }
  const k = known.get(id);
  if (onReady && k?.image.complete === false) k.image.addEventListener("load", onReady, { once: true });
  return k;
}

/** Only these cameras are here now: nothing stays of another one. */
export function forgetBut(ids) {
  here = ids;
  try {
    for (const key of Object.keys(localStorage)) if (key.startsWith(KEY) && !ids.includes(key.slice(KEY.length))) localStorage.removeItem(key);
  } catch {
    // not allowed: nothing was kept
  }
  for (const id of known.keys()) if (!ids.includes(id)) known.delete(id);
}

/** Keep what this video shows now. */
export function keep(id, video) {
  const { videoWidth: w, videoHeight: h } = video;
  if (!w || (here && !here.includes(id))) return; // (switched off while it was live)
  const image = Object.assign(document.createElement("canvas"), { width: WIDTH, height: Math.round((WIDTH * h) / w) });
  image.getContext("2d").drawImage(video, 0, 0, image.width, image.height);
  const shape = [448, Math.round((448 * h) / w)];
  const other = String(last(id)?.shape) !== String(shape);
  known.set(id, { image, t: Date.now(), shape });
  try {
    localStorage.setItem(KEY + id, JSON.stringify({ t: Date.now(), shape, src: image.toDataURL("image/jpeg", 0.72) }));
  } catch {
    // full, or not allowed: it lasts as long as the page
  }
  if (other) reshaped.emit(id);
}
