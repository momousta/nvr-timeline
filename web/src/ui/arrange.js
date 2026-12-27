/**
 * Where every camera goes on the page: rows that fill the width, every picture in its own shape, no holes. It has to do for
 * two cameras and for sixteen, some twice as wide as the others, some standing on their side.
 */
const REST = 330; // on a PC: the time track, and the first events below it
const SLIM = 0.42; // two standing cameras at the sides of only some others are this slim
const HOUSE = 0.8; // a page like the house from above may be this much smaller than the largest one
const MOVES = [0, 1, -1, 2, -2]; // a wide camera may go this many places on when that makes the rows even
const MOVED = 0.02; // and each place has to be worth it

const shape = (c) => c.cells["2"][0] / c.cells["2"][1];
const sum = (list, f) => list.reduce((s, v) => s + f(v), 0);

// A picture, or a row or a column of them. Its height is k * width + g, the gaps in it included.
const one = (c, a = shape(c)) => ({ c, k: 1 / a, g: 0 });
const row = (items, gap) => {
  const s = sum(items, (i) => 1 / i.k);
  return { row: items, k: 1 / s, g: (sum(items, (i) => i.g / i.k) - gap * (items.length - 1)) / s };
};
const col = (items, gap) => ({ col: items, k: sum(items, (i) => i.k), g: sum(items, (i) => i.g) + gap * (items.length - 1) });

function place(item, x, y, w, gap, out) {
  const h = item.k * w + item.g;
  if (item.c) out.set(item.c.id, [x, y, w, h]);
  for (const i of item.row || []) {
    const wide = (h - i.g) / i.k;
    place(i, x, y, wide, gap, out);
    x += wide + gap;
  }
  for (const i of item.col || []) {
    place(i, x, y, w, gap, out);
    y += i.k * w + i.g + gap;
  }
}

/** -> { width, height, boxes: camera id -> [x, y, width, height] }, in px, for a page `room` wide in a window `high` high. */
export function arrange(cameras, room, high) {
  const gap = room >= 850 ? 8 : 6;
  const tall = cameras.filter((c) => shape(c) < 1);
  const wide = cameras.filter((c) => c.wide);
  const plain = cameras.filter((c) => !tall.includes(c) && !wide.includes(c));
  // Two standing ones go to the sides of the others.
  const sides = tall.length === 2 && plain.length > 1;
  const rows = (list, n) => split(list, n).map((r) => row(r.map((c) => one(c)), gap));
  const alone = wide.map((c) => one(c));
  let best = null;
  if (room > high) {
    // A PC, or a phone on its side: everything in the window, as big as that goes.
    const space = Math.max(high - REST, Math.min(high * 0.9, 504));
    const list = sides ? plain : cameras;
    for (let n = 1; n <= Math.min(12, list.length); n++) {
      const tree = sides ? row([one(tall[0]), col([...alone, ...rows(plain, n)], gap), one(tall[1])], gap) : col(rows(list, n), gap);
      const width = Math.min(room, (space - tree.g) / tree.k);
      const size = width * (tree.k * width + tree.g);
      if (!best || size > best.size) best = { tree, width, size };
    }
    if (sides && wide.length === 1) {
      // Like the house from above: the wide one large over two others, the standing ones at their sides, the rest below.
      const [a, b, ...more] = plain;
      const front = row([one(tall[0], SLIM), col([...alone, row([one(a), one(b)], gap)], gap), one(tall[1], SLIM)], gap);
      const least = best.size * HOUSE;
      for (let n = more.length ? 1 : 0, house = 0; n <= more.length; n++) {
        const tree = n ? col([front, ...rows(more, n)], gap) : front;
        const width = Math.min(room, (space - tree.g) / tree.k);
        const size = width * (tree.k * width + tree.g);
        if (size > Math.max(least, house)) [best, house] = [{ tree, width, size }, size];
      }
    }
  } else {
    // A phone: two in a row, or one above the other if all of them fit so. The page scrolls.
    const twos = (list) => Math.max(1, Math.round(sum(list, shape) / 3.5));
    const stacked = sum(cameras, (c) => room / shape(c) + gap) <= high - 250;
    const [a, b, ...more] = plain;
    const tree = sides
      ? col([...alone, row([one(tall[0], SLIM), col([one(a), one(b)], gap), one(tall[1], SLIM)], gap), ...(more.length ? rows(more, twos(more)) : [])], gap)
      : col(rows(cameras, stacked ? cameras.length : twos(cameras)), gap);
    best = { tree, width: room };
  }
  const boxes = new Map();
  place(best.tree, 0, 0, best.width, gap, boxes);
  return { width: best.width, height: best.tree.k * best.width + best.tree.g, boxes };
}

/** n rows of about the same height, in the cameras' order. */
function split(list, n) {
  let best = null;
  for (const [order, moves] of orders(list)) {
    const found = even(order, n);
    const cost = found.cost + moves * MOVED;
    if (!best || cost < best.cost - 1e-9) best = { rows: found.rows, cost };
  }
  return best.rows;
}

function* orders(list) {
  yield [list, 0];
  const wide = list.filter((c) => c.wide);
  if (!wide.length || wide.length > 2 || wide.length === list.length) return;
  for (const a of MOVES)
    for (const b of wide.length > 1 ? MOVES : [0]) {
      let out = list;
      for (const [w, by] of [[wide[0], a], [wide[1], b]]) {
        const to = out.indexOf(w) + by;
        if (!by || to < 0 || to >= out.length) continue;
        out = out.filter((c) => c !== w);
        out.splice(to, 0, w);
      }
      if (out !== list) yield [out, Math.abs(a) + Math.abs(b)];
    }
}

/** The best way to cut the list into n rows: for every length of it, the cheapest last row. */
function even(list, n) {
  const upTo = [0];
  for (const c of list) upTo.push(upTo[upTo.length - 1] + shape(c));
  const goal = upTo[list.length] / n;
  let costs = [0, ...list.map(() => Infinity)];
  const cuts = [];
  for (let r = 1; r <= n; r++) {
    const next = list.map(() => Infinity);
    next.unshift(Infinity);
    const cut = [];
    for (let end = r; end <= list.length; end++)
      for (let start = r - 1; start < end; start++) {
        const cost = costs[start] + Math.log((upTo[end] - upTo[start]) / goal) ** 2;
        if (cost < next[end] - 1e-9) [next[end], cut[end]] = [cost, start]; // on a tie the first camera is the big one
      }
    costs = next;
    cuts.push(cut);
  }
  const rows = [];
  for (let r = n - 1, end = list.length; r >= 0; end = cuts[r][end], r--) rows.unshift(list.slice(cuts[r][end], end));
  return { rows, cost: costs[list.length] };
}
