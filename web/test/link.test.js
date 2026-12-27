import test from "node:test";
import assert from "node:assert/strict";
import { takeLink } from "../src/core/link.js";

const at = (pathname, search = "") => ({
  location: { pathname, search },
  history: {
    state: { root: true },
    replaceState(state, _, url) {
      this.state = state;
      this.url = url;
    },
  },
});

test("a message's link opens its camera, once", () => {
  const w = at("/app/ab12_nvr_timeline/answer/camera.front_door/0a1b2c3d", "?external_auth=1");
  assert.deepEqual(takeLink(w), { what: "answer", camera: "camera.front_door", more: "0a1b2c3d" });
  assert.deepEqual([w.history.url, w.history.state], ["/app/ab12_nvr_timeline?external_auth=1", { root: true }]);
  assert.equal(takeLink(at(w.history.url.split("?")[0])), null);
});

test("the recorder's cameras have links too, and nothing else is taken for one", () => {
  assert.deepEqual(takeLink(at("/app/x/at/ch6/1798341197000")), { what: "at", camera: "ch6", more: "1798341197000" });
  assert.equal(takeLink(at("/app/x/look/front_yard")).camera, "front_yard"); // an id of the user's own
  assert.deepEqual(takeLink(at("/app/x/alerts/camera.front_door")), { what: "alerts", camera: "camera.front_door", more: "" });
  for (const path of ["/app/x", "/config/app/x/answer/camera.a/1", "/app/x/answer/light.a/1", "/app/x/answer/camera.a/../b", "/app/x/open/ch0", "/lovelace/0"]) {
    const w = at(path);
    assert.deepEqual([takeLink(w), w.history.url], [null, undefined]);
  }
  assert.equal(takeLink({ get location() { throw new Error("another site"); } }), null);
});
