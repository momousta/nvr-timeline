/** The views with videos in them, while they are on a page. */
export const views = new Set();

/**
 * An iPhone in Low Power Mode starts a video, a silent one too, only in the very moment of a tap, and ours start a little later: the recorder is
 * asked first. But a video that was told to load in such a moment may start by itself from then on. So every tap tells them all.
 */
export function unlock(videos) {
  for (const v of videos) {
    if (v.refused) {
      const again = v.refused;
      v.refused = null;
      v.unlockedAt = performance.now();
      again();
    } else if (!v.hasAttribute("src") && !v.srcObject && !v.firstElementChild) v.load(); // (it has nothing: that does nothing else)
  }
}

if (typeof document !== "undefined") {
  const all = () => views.forEach((v) => unlock(v.renderRoot.querySelectorAll("video")));
  for (const tap of ["pointerup", "click"]) document.addEventListener(tap, all, true);
}

/** The tap that has just started a video isn't one to pause it. */
export const justUnlocked = (v) => performance.now() - (v.unlockedAt ?? -1e6) < 700;

const LOOK_MS = 250;
const PATIENCE = 4; // looks without a move, before the first push; twice as many before each further one
const JUMP_MS = 1500;
const watched = new WeakSet();

/**
 * iOS 27 can freeze a video for good that jumps to its moment between play() and its first picture: it says that it plays, has all it needs, and
 * stands still (hls.js #8177). Another jump, however small, gets it going, or a new start; if not, it is to begin gain.
 */
export function keepGoing(v, again) {
  if (watched.has(v)) return;
  watched.add(v);
  let [at, still, moves, pushes] = [-1, 0, 0, 0];
  const timer = setInterval(() => {
    if (v.paused || v.ended || !v.isConnected || v.srcObject?.getTracks) {
      clearInterval(timer);
      watched.delete(v);
      return;
    }
    if (v.currentTime !== at) {
      still = 0;
      if (++moves > 2) pushes = 0; // by itself, not by a push
    } else {
      moves = 0;
      if (v.readyState > 2 && !document.hidden && ++still >= PATIENCE * 2 ** pushes) {
        still = 0;
        v.pushed = (v.pushed || 0) + 1;
        if (++pushes === 1) v.currentTime += 0.1;
        else if (pushes === 2) {
          v.pause();
          v.play().catch(() => {});
        } else again();
      }
    }
    at = v.currentTime;
  }, LOOK_MS);
}
/** A jump that is under way ends, or has had its time. */
const landed = (v) => new Promise((done) => {
  setTimeout(done, JUMP_MS);
  v.addEventListener("seeked", done, { once: true });
});

/**
 * Play. Where sound needs a tap, without sound (`muted`). Where everything does (`refused`), the next tap anywhere in the view does it `again`:
 * a recording from its beginning, because one that was refused says "playing" after a tap and stands still (iOS 26).
 * A jump of a video at rest ends first: a play() in the middle of it can leave Apple's player on iOS 27 in that jump for good. Unless nobody
 * `wants` it any more by then.
 */
export async function start(v, { muted, refused, again = () => v.play().catch(() => {}), wants = () => true } = {}) {
  v.refused = null;
  if (v.paused && v.seeking && v.readyState) {
    await landed(v);
    if (!wants()) return;
  }  for (;;) {
    try {
      const begun = v.play();
      keepGoing(v, again);
      return await begun;
    } catch (e) {
      if (e?.name !== "NotAllowedError") return; // another one is to be played by now
    }
    if (v.muted) break;
    v.muted = true;
    muted?.();
  }
  v.refused = again;
  refused?.();
}