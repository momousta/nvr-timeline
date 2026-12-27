/**
 * Where a message on a phone leads: Home Assistant's address of this app's page, with more behind it.
 *   /app/<this app>/look/<camera>            that camera, live
 *   /app/<this app>/answer/<camera>/<ring>   somebody rang: picture, sound and microphone at once
 *   /app/<this app>/at/<camera>/<ms>         something was seen then: live for a moment longer, later its recording
 *   /app/<this app>/siren/<camera>           the question whether its siren shall sound
 *   /app/<this app>/alerts/<camera>          the alerts, this camera's first
 */
const LINK = /^(\/app\/[^/]+)\/(look|answer|at|siren|alerts)\/(ch\d{1,2}|camera\.[a-z0-9_]+)(?:\/([0-9a-f]+))?\/?$/;

/** What the address asks for: { what, camera, more } or null. It counts once, not again on Back or after a reload. */
export function takeLink(at = window.parent) {
  try {
    const [, page, what, camera, more = ""] = LINK.exec(at.location.pathname) || [];
    if (!page) return null;
    at.history.replaceState(at.history.state, "", page + at.location.search);
    return { what, camera, more };
  } catch {
    return null; // another site's frame
  }
}

/** Now, and whenever a message is tapped while this page is open. */
export function onLink(fn) {
  const look = () => {
    const link = takeLink();
    if (link) fn(link);
  };
  look();
  try {
    for (const e of ["location-changed", "popstate"]) window.parent.addEventListener(e, look);
    window.addEventListener("pagehide", () => {
      for (const e of ["location-changed", "popstate"]) window.parent.removeEventListener(e, look);
    });
  } catch {
    // no page of Home Assistant's around this one
  }
}
