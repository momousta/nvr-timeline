import test from "node:test";
import assert from "node:assert/strict";
import { arrange } from "../src/ui/arrange.js";

const SIZES = { n: [448, 256], w: [832, 312], t: [256, 448], d: [336, 448] }; // normal, two lenses, on its side, a doorbell
const cams = (kinds) => [...kinds].map((k, i) => ({ id: `${k}${i + 1}`, wide: k === "w", cells: { 2: [...SIZES[k], 1] } }));
const rowsOf = ({ boxes }) => {
  const rows = new Map();
  for (const [id, [x, y]] of [...boxes].sort((a, b) => a[1][1] - b[1][1] || a[1][0] - b[1][0])) rows.set(Math.round(y), [...(rows.get(Math.round(y)) || []), id]);
  return [...rows.values()].map((r) => r.join(" "));
};
const SCREENS = { phone: [400, 859], "phone on its side": [883, 356], "small phone on its side": [655, 319], tablet: [788, 1224], laptop: [1078, 650], PC: [1152, 900], "big screen": [1632, 1000], "PC, upright": [1048, 1800] };
const HOUSES = ["n", "nn", "w", "nnn", "nw", "nnnn", "nnnnn", "dnnn", "nnnwn", "tnnwnt", "ttnn", "ttnnn", "nnwwnnn", "nnnnnnnn", "wwwn", "dnwnnnnnnnn", "n".repeat(16), "t".repeat(3), "n".repeat(36)];

test("no holes, nothing on top of each other, every picture in its shape: any cameras on any screen", () => {
  for (const [screen, [room, high]] of Object.entries(SCREENS))
    for (const house of HOUSES) {
      const list = cams(house);
      const got = arrange(list, room, high);
      const what = `${house} on a ${screen}`;
      const gap = room >= 850 ? 8 : 6;
      const boxes = [...got.boxes.values()];
      assert.equal(boxes.length, list.length, what);
      assert.ok(got.width <= room + 0.01, what);
      for (const [x, y, w, h] of boxes) assert.ok(x > -0.01 && y > -0.01 && w > 20 && x + w < got.width + 0.01 && y + h < got.height + 0.01, what);
      for (const c of list) {
        const [, , w, h] = got.boxes.get(c.id);
        const slim = room < high && c.id[0] === "t" && list.filter((o) => o.id[0] === "t").length === 2;
        if (!slim) assert.ok(Math.abs(w / h / (SIZES[c.id[0]][0] / SIZES[c.id[0]][1]) - 1) < 0.001, `${what}: ${c.id} is ${w} x ${h}`);
      }
      // Each with half a gap around it, they fill the whole and no more.
      const filled = boxes.reduce((s, [, , w, h]) => s + (w + gap) * (h + gap), 0);
      assert.ok(Math.abs(filled / ((got.width + gap) * (got.height + gap)) - 1) < 1e-6, `${what}: ${filled}`);
      for (let i = 0; i < boxes.length; i++)
        for (let j = 0; j < i; j++) {
          const [[ax, ay, aw, ah], [bx, by, bw, bh]] = [boxes[i], boxes[j]];
          assert.ok(ax + aw <= bx + 0.01 || bx + bw <= ax + 0.01 || ay + ah <= by + 0.01 || by + bh <= ay + 0.01, what);
        }
    }
});

test("on a phone two in a row; the odd one is big, and a wide one gets a row of its own", () => {
  const phone = (house) => rowsOf(arrange(cams(house), ...SCREENS.phone));
  assert.deepEqual(phone("nn"), ["n1", "n2"]);
  assert.deepEqual(phone("nnn"), ["n1", "n2 n3"]);
  assert.deepEqual(phone("nnnn"), ["n1 n2", "n3 n4"]);
  assert.deepEqual(phone("nnnwn"), ["n1 n2", "n3 n5", "w4"]); // it lets the last one go first: no hole beside n3
  assert.deepEqual(phone("wnnnn"), ["w1", "n2 n3", "n4 n5"]);
  assert.deepEqual(phone("tnnwnt"), ["w4", "t1 n2 t6", "n3", "n5"]); // n3 stands below n2
});

test("a phone on its side shows all of them without scrolling", () => {
  for (const screen of ["phone on its side", "small phone on its side"]) for (const house of HOUSES) assert.ok(arrange(cams(house), ...SCREENS[screen]).height <= SCREENS[screen][1] * 0.9 + 0.01, `${house} on a ${screen}`);
});

test("on a PC everything fits the window, above the time track", () => {
  for (const screen of ["PC", "big screen"])
    for (const house of HOUSES) {
      const [room, high] = SCREENS[screen];
      assert.ok(arrange(cams(house), room, high).height <= high - 330 + 0.01, `${house} on a ${screen}`);
    }
  assert.deepEqual(rowsOf(arrange(cams("nnnn"), ...SCREENS.PC)), ["n1 n2", "n3 n4"]);
});

test("two cameras on their side stand left and right of the others", () => {
  for (const screen of ["phone", "PC"]) {
    const { boxes, width } = arrange(cams("tnnwnt"), ...SCREENS[screen]);
    const [l, r] = [boxes.get("t1"), boxes.get("t6")];
    assert.ok(l[0] === 0 && Math.abs(r[0] + r[2] - width) < 0.01 && l[1] === r[1], screen);
  }
});
