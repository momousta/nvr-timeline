/** Which of a camera's events lies under the track's line: its tile on the page glows in that colour (ui/page.js). */
import { RANK, describe, passes } from "./kinds.js";

const LONGEST_MS = 3600e3; // no event lasts longer

/**
 * The most telling event of a camera at a moment: { color, from, to }, color "" for none. From `from` until `to` (ms) the answer
 * stays the same, so while the moment moves most frames don't look at the events at all. An event counts `pad` ms longer on each side.
 */
export function under(house, cam, t, pad, pressed) {
  let best = null;
  let from = t - LONGEST_MS;
  let to = t + LONGEST_MS;
  for (const e of house.eventsBetween(cam, from - LONGEST_MS - pad, to + pad)) {
    if (!passes(e.kind, pressed)) continue;
    const a = e.t - pad;
    const b = e.t + Math.min(LONGEST_MS, (e.s || 0) * 1000) + pad;
    if (a <= t && t < b) {
      const d = describe(e.kind);
      if (!best || RANK[d.type] < RANK[best.type]) best = d;
    }
    for (const edge of [a, b]) {
      if (edge <= t) from = Math.max(from, edge);
      else to = Math.min(to, edge);
    }
  }
  return { color: best?.color || "", from, to };
}