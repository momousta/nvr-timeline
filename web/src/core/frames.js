/**
 * The time track's pictures (sheets of them, sheets.py): which exist, loading them, and drawing the best one for
 * a moment. Drawing never waits: it takes the finest picture that is in memory, and what is missing is asked for.
 *
 * A sheet holds 12 pictures (24 of the overview's) and is one file, decoded once off the main thread. A slide over hours
 * therefore costs a handful of requests, and each step of it one drawImage from memory.
 *
 * Levels: "2" every 10 s, "1" every minute, "h" every 5 minutes, all the same size; "o" every 15 minutes, half the size.
 */
const DAY = 86400;
const MB = 1 << 20;
const OVERVIEW = "o";
const AHEAD_S = 0.6; // a slide loads what it will show this much later
const AHEAD_SHEETS = 4;
const SOFT_MS = 450;

/** The index of the last range starting at or before v, in [[first, last], ...]; -1: none. */
function before(ranges, v) {
  let lo = 0;
  let hi = ranges.length - 1;
  let at = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (ranges[mid][0] <= v) {
      at = mid;
      lo = mid + 1;
    } else hi = mid - 1;
  }
  return at;
}

export class Frames {
  /** `onReady(camera)`: a picture arrived. `decode`: Blob -> { width, height, close() } (tests). */
  constructor({ base, onReady = () => {}, budget = 180 * MB, parallel = 6, fetchFn, decode } = {}) {
    this.base = base;
    this.onReady = onReady;
    this.budget = budget;
    this.parallel = parallel;
    this.fetchFn = fetchFn || ((url, opt) => fetch(url, opt));
    this.decode = decode || ((blob) => createImageBitmap(blob));
    this.levels = {};
    this.fine = []; // their names, the finest first
    this.cells = new Map(); // camera -> level -> [w, h, columns]
    this.days = new Map(); // UTC day -> camera -> level -> ranges of cells of that day
    this.sheets = new Map(); // key -> { cam, level, n, version, image, bytes, used, failed }
    this.queue = new Map(); // key -> { ..., prio, asked }
    this.loading = new Map(); // key -> AbortController
    this.bytes = 0;
    this.tickNo = 0;
    this.stats = { sheets: 0, bytes: 0 };
  }

  setCameras(cameras, levels, fine) {
    this.levels = levels;
    this.fine = (fine || Object.keys(levels)).filter((l) => levels[l]);
    this.cells = new Map(cameras.map((c) => [c.id, c.cells]));
  }

  setDay(day, coverage) {
    this.days.set(Number(day), coverage || {});
  }

  _ranges(cam, level, day) {
    return this.days.get(day)?.[cam]?.[level] || [];
  }

  /** Is this cell (its number since 1970) on disk? */
  covers(cam, level, cell) {
    const perDay = DAY / this.levels[level].step;
    const day = Math.floor(cell / perDay);
    const i = cell - day * perDay;
    const r = this._ranges(cam, level, day);
    const at = before(r, i);
    return at >= 0 && r[at][1] >= i;
  }

  /** How many of a sheet's cells are on disk: its version, because a sheet being filled is saved again. */
  _version(cam, level, n) {
    const { cells } = this.levels[level];
    let v = 0;
    for (let i = 0; i < cells; i++) if (this.covers(cam, level, n * cells + i)) v++;
    return v;
  }

  /** The latest picture at or before t (s), at most `back` seconds old: { level, cell, t } or null. */
  latest(cam, t, back = DAY, levels = this.fine) {
    let best = null;
    for (const level of levels) {
      const L = this.levels[level];
      const perDay = DAY / L.step;
      const cell = Math.floor(t / L.step);
      for (let day = Math.floor(cell / perDay), i = cell - day * perDay; day * DAY + DAY > t - back; day--, i = perDay - 1) {
        const r = this._ranges(cam, level, day);
        const at = before(r, i);
        if (at < 0) continue;
        const c = day * perDay + Math.min(i, r[at][1]);
        const ct = c * L.step;
        if (ct > t - back - L.step && (!best || ct > best.t)) best = { level, cell: c, t: ct };
        break;
      }
    }
    return best;
  }

  /** Is there a picture of this moment at any level? */
  has(cam, t) {
    return this.fine.some((level) => this.covers(cam, level, Math.floor(t / this.levels[level].step)));
  }

  /**
   * The best picture in memory for t (s): the finest level that has it. `want`: the finest level worth asking for now (a
   * fast slide asks for coarse ones). `only`: nothing finer than `want` either. `final`: nothing better is on its way.
   * -> { image, sx, sy, sw, sh, t, step, level, final } or null.
   */
  pick(cam, t, want = "2", prio = 1, only = false) {
    const from = Math.max(0, this.fine.indexOf(want));
    let best = null;
    let coming = false;
    for (let i = only ? from : 0; i < this.fine.length; i++) {
      const level = this.fine[i];
      const { step, cells } = this.levels[level];
      const cell = Math.floor(t / step);
      if (!this.covers(cam, level, cell)) continue;
      const n = Math.floor(cell / cells);
      const sheet = this.sheets.get(`${cam}/${level}/${n}`);
      const ready = !!sheet?.image && sheet.has(cell);
      if (ready && !best) {
        sheet.used = ++this.tickNo;
        best = this._cut(sheet, cell, step);
        best.final = !coming;
      }
      if (i >= from) {
        if (ready) this._refresh(sheet, prio);
        else {
          coming = true;
          this.ask(cam, level, n, prio);
        }
        if (best) break;
      }
    }
    return best;
  }

  /**
   * The picture for one step of a slide. It loads ahead where the slide goes, and it doesn't flicker: a slide too fast for
   * the sharp pictures shows only the overview's, also where a sharp one happens to be in memory, and once a sharp one
   * wasn't there in time it stays with the overview for a moment. `state` is the viewer's, kept from step to step.
   */
  slide(cam, t, want, speed, state, prio = 1) {
    this._ahead(cam, t, want, speed, state, prio + 2);
    const now = performance.now();
    const soft = want === OVERVIEW || now < (state.soft || 0);
    const p = this.pick(cam, t, soft ? OVERVIEW : want, prio, soft);
    if (soft) {
      if (p) return p;
      return this.pick(cam, t, want, prio);
    }
    if (p && this._small(cam, p.level) && this.fine.some((l) => !this._small(cam, l) && this.covers(cam, l, Math.floor(t / this.levels[l].step)))) state.soft = now + SOFT_MS;
    return p;
  }

  _small(cam, level) {
    const c = this.cells.get(cam);
    return c[level][0] < c[this.fine[0]][0];
  }

  _ahead(cam, t, want, speed, state, prio) {
    if (!speed) return;
    const dir = Math.sign(speed);
    for (const level of [this._level(cam, t, want), OVERVIEW]) {
      const L = this.levels[level];
      if (!L) continue;
      const span = L.step * L.cells;
      const n = Math.floor(t / span);
      const far = Math.min(AHEAD_SHEETS, Math.ceil((Math.abs(speed) * AHEAD_S) / span));
      const key = `${cam}/${n}/${dir * far}`;
      if (state[level] === key) continue; // asked for already
      state[level] = key;
      for (let k = 1; k <= far; k++) this.ask(cam, level, n + dir * k, prio + k);
    }
  }

  /** The finest level from `want` on that has pictures of this moment. */
  _level(cam, t, want) {
    for (let i = Math.max(0, this.fine.indexOf(want)); i < this.fine.length; i++)
      if (this.covers(cam, this.fine[i], Math.floor(t / this.levels[this.fine[i]].step))) return this.fine[i];
    return want;
  }

  /** A moment's picture at one level (the track's film), or the overview's until it is there. */
  still(cam, t, level, prio = 6) {
    const l = this._level(cam, t, level);
    const at = (x) => this.levels[x] && this.cell(cam, x, Math.floor(t / this.levels[x].step), x === l ? prio : prio + 1);
    return at(l) || (l === OVERVIEW ? null : at(OVERVIEW));
  }

  /** What a slide from here would need first. */
  ready(cam, t, big) {
    this.around(cam, OVERVIEW, t, big ? 2 : 1, 9);
    this.around(cam, "h", t, big ? 2 : 0, 9);
    if (big) this.around(cam, "1", t, 2, 10);
  }

  /** A sheet that was still being filled when it was loaded: load it again once it has more. */
  _refresh(sheet, prio) {
    const now = performance.now();
    if (sheet.full || now - sheet.checked < 2000) return;
    sheet.checked = now;
    this.ask(sheet.cam, sheet.level, sheet.n, prio + 2);
  }
  /** The picture of one cell when it is in memory (asked for otherwise). */
  cell(cam, level, cell, prio = 5) {
    if (!this.covers(cam, level, cell)) return null;
    const { step, cells } = this.levels[level];
    const n = Math.floor(cell / cells);
    const sheet = this.sheets.get(`${cam}/${level}/${n}`);
    if (!sheet?.image || !sheet.has(cell)) {
      this.ask(cam, level, n, prio);
      return null;
    }
    sheet.used = ++this.tickNo;
    this._refresh(sheet, prio);
    return this._cut(sheet, cell, step);
  }

  _cut(sheet, cell, step) {
    const [w, h, cols] = this.cells.get(sheet.cam)[sheet.level];
    const i = cell - sheet.n * this.levels[sheet.level].cells;
    return { image: sheet.image, sx: (i % cols) * w, sy: Math.floor(i / cols) * h, sw: w, sh: h, t: cell * step, step, level: sheet.level };
  }

  /** Have a sheet loaded. Lower `prio` first; what nobody asked for lately is dropped. */
  ask(cam, level, n, prio = 1) {
    const key = `${cam}/${level}/${n}`;
    const now = performance.now();
    const sheet = this.sheets.get(key);
    if (sheet?.failed > now) return;
    const version = this._version(cam, level, n);
    if (!version || (sheet?.image && sheet.version === version)) return;
    const running = this.loading.get(key);
    if (running) {
      running.asked = now;
      return;
    }
    const q = this.queue.get(key);
    if (q) {
      q.prio = Math.min(prio, now - q.asked > 100 ? prio : q.prio);
      q.asked = now;
      q.version = version;
    } else this.queue.set(key, { key, cam, level, n, version, prio, asked: now });
    this._pump();
  }

  /** The sheets around a moment, ahead of a slide. */
  around(cam, level, t, sheets, prio = 8) {
    const L = this.levels[level];
    if (!L) return;
    const mid = Math.floor(t / (L.step * L.cells));
    for (let k = 0; k <= sheets; k++) for (const n of k ? [mid - k, mid + k] : [mid]) this.ask(cam, level, n, prio + k);
  }

  _pump() {
    if (this._pumping) return;
    this._pumping = true;
    queueMicrotask(() => {
      this._pumping = false;
      const now = performance.now();
      while (this.loading.size < this.parallel && this.queue.size) {
        let next = null;
        for (const [key, q] of this.queue) {
          if (now - q.asked > 1500) this.queue.delete(key); // the slide has moved on
          else if (!next || q.prio < next.prio || (q.prio === next.prio && q.asked > next.asked)) next = q;
        }
        if (!next) return;
        this.queue.delete(next.key);
        this._load(next);
      }
    });
  }

  async _load(q) {
    const { key, cam, level, n, version } = q;
    const abort = new AbortController();
    abort.asked = performance.now();
    this.loading.set(key, abort);
    const L = this.levels[level];
    const day = Math.floor((n * L.step * L.cells) / DAY);
    try {
      const r = await this.fetchFn(`${this.base}f/${cam}/${level}/${day}/${n}.jpg?n=${version}`, {
        signal: abort.signal,
        credentials: "same-origin",
        priority: q.prio <= 2 ? "high" : "low",
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const blob = await r.blob();
      const image = await this.decode(blob);
      const old = this.sheets.get(key);
      if (old?.image) {
        this.bytes -= old.bytes;
        old.image.close?.();
      }
      const bytes = image.width * image.height * 4;
      const covered = new Set();
      for (let i = 0; i < L.cells; i++) if (this.covers(cam, level, n * L.cells + i)) covered.add(n * L.cells + i);
      this.sheets.set(key, { cam, level, n, version, image, bytes, used: ++this.tickNo, full: covered.size === L.cells, checked: performance.now(), has: (c) => covered.has(c) });
      this.bytes += bytes;
      this.stats.sheets++;
      this.stats.bytes += blob.size;
      this._trim();
      this.onReady(cam);
    } catch (err) {
      if (err?.name !== "AbortError") {
        const old = this.sheets.get(key);
        if (old?.image) old.failed = performance.now() + 5000;
        else this.sheets.set(key, { cam, level, n, version: 0, image: null, bytes: 0, used: 0, failed: performance.now() + 3000, has: () => false });
      }
    } finally {
      this.loading.delete(key);
      this._pump();
    }
  }

  _trim() {
    if (this.bytes <= this.budget) return;
    const old = [...this.sheets].filter(([, s]) => s.image).sort((a, b) => a[1].used - b[1].used);
    for (const [key, s] of old) {
      if (this.bytes <= this.budget * 0.85) break;
      s.image.close?.();
      this.bytes -= s.bytes;
      this.sheets.delete(key);
    }
  }

}

/** Draw a cut picture into a box: `cover` fills it (cropped, and `trim` of it more on every side), else it fits inside. */
export function drawCut(ctx, p, x, y, w, h, cover = false, trim = 0) {
  const s = cover ? Math.max(w / p.sw, h / p.sh) / (1 - 2 * trim) : Math.min(w / p.sw, h / p.sh);
  if (cover) {
    const sw = w / s;
    const sh = h / s;
    // Half a pixel inside the cell, so scaling never picks up its neighbour.
    ctx.drawImage(p.image, p.sx + (p.sw - sw) / 2 + 0.5, p.sy + (p.sh - sh) / 2 + 0.5, sw - 1, sh - 1, x, y, w, h);
  } else {
    const dw = p.sw * s;
    const dh = p.sh * s;
    ctx.drawImage(p.image, p.sx + 0.5, p.sy + 0.5, p.sw - 1, p.sh - 1, x + (w - dw) / 2, y + (h - dh) / 2, dw, dh);
  }
}
