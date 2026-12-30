/**
 * What the phone's notch and round corners take from each side, in px: { t, r, b, l }. In a frame the browser says 0, so the page around it is asked
 * (Home Assistant's: in its iPhone app the app itself tells it).
 */
export function safe() {
  let doc = document;
  let frame = null;
  try {
    if (window.frameElement) {
      doc = window.parent.document;
      frame = window.frameElement.getBoundingClientRect();
    }
  } catch {
    // another site's frame
  }
  const p = doc.createElement("div");
  const sides = ["top", "right", "bottom", "left"];
  p.style.cssText = `position:fixed;visibility:hidden;pointer-events:none;${sides.map((s) => `padding-${s}:var(--app-safe-area-inset-${s},env(safe-area-inset-${s},0px))`).join(";")}`;
  doc.body.append(p);
  const c = doc.defaultView.getComputedStyle(p);
  const [t, r, b, l] = sides.map((s) => parseFloat(c.getPropertyValue(`padding-${s}`)) || 0);
  p.remove();
  if (!frame) return { t, r, b, l };
  const { innerWidth: w, innerHeight: h } = doc.defaultView;
  const left = (inset, there) => Math.max(0, inset - Math.max(0, there));
  return { t: left(t, frame.top), r: left(r, w - frame.right), b: left(b, h - frame.bottom), l: left(l, frame.left) };
}

/** The same, seen from a view that is turned by `turn` degrees (clockwise) in the page. */
export function turned({ t, r, b, l }, turn) {
  if (turn === 90) return { t: r, r: b, b: l, l: t };
  if (turn === -90) return { t: l, r: t, b: r, l: b };
  return { t, r, b, l };
}