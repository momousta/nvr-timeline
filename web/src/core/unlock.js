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

/**
 * Play. Where sound needs a tap, without sound (`muted`). Where everything does (`refused`), the next tap anywhere in the view does it `again`:
 * a recording from its beginning, because one that was refused says "playing" after a tap and stands still (iOS 26).
 */
export async function start(v, { muted, refused, again = () => v.play().catch(() => {}) } = {}) {
  v.refused = null;
  for (;;) {
    try {
      return await v.play();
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