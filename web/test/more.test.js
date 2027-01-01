import test from "node:test";
import assert from "node:assert/strict";
import { House } from "../src/core/house.js";
import { host } from "../src/core/ha.js";
import { describeOther, offered } from "../src/core/more.js";
import { sirenOn, soundSiren } from "../src/core/siren.js";

const state = (id, value, attributes = {}) => [id, { entity_id: id, state: value, attributes }];
const at = (id, device_id, platform = "ring") => [id, { entity_id: id, device_id, platform }];
/** Home Assistant with a wired Ring doorbell, a Ring camera on a battery, and the recorder's cameras a second time. */
const ha = () => ({
  states: Object.fromEntries([
    state("camera.door_live_view", "idle", { supported_features: 2, friendly_name: "Door Live view" }), state("camera.door_last_recording", "idle", { supported_features: 0 }),
    state("event.door_ding", new Date().toISOString(), { device_class: "doorbell" }), state("event.door_motion", "unknown", { device_class: "motion" }), state("sensor.door_battery", "unknown", { device_class: "battery" }),
    state("camera.gate_live_view", "idle", { supported_features: 2 }), state("light.gate_light", "off"), state("siren.gate_siren", "off"), state("sensor.gate_battery", "80", { device_class: "battery" }),
    state("camera.yard_clear", "idle", { supported_features: 2 }), state("camera.old", "idle", { supported_features: 2, friendly_name: "Old" }),
  ]),
  devices: { door: { name: "Door", manufacturer: "Ring" }, gate: { name: "Gate", name_by_user: "Side gate", manufacturer: "Ring" }, yard: { name: "Yard", via_device_id: "nvr" } },
  entities: Object.fromEntries([at("camera.door_live_view", "door"), at("camera.door_last_recording", "door"), at("event.door_ding", "door"), at("event.door_motion", "door"), at("sensor.door_battery", "door"), at("camera.gate_live_view", "gate"),
    at("light.gate_light", "gate"), at("siren.gate_siren", "gate"), at("sensor.gate_battery", "gate"), at("camera.yard_clear", "yard", "reolink"), at("camera.old", "", "generic")]),
  asked: [],
  callWS: async ({ entity_id: id }) => ({ frontend_stream_types: id === "camera.old" ? ["hls"] : ["web_rtc", "hls"], two_way_audio: id === "camera.door_live_view" }),
  callService(domain, service, data) {
    this.asked.push([domain, service, data.entity_id, ...(data.duration ? [data.duration] : [])]);
  },
});
const around = (hass) => (globalThis.window = { parent: { document: { querySelector: () => ({ hass }) } } });

test("offered are the cameras Home Assistant shows live, without the recorder's own and those of the user's go2rtc", async () => {
  assert.deepEqual(await offered(ha()), [{ id: "camera.door_live_view", name: "Door" }, { id: "camera.gate_live_view", name: "Side gate" }]);
  const own = [{ id: "door_live_view", name: "Porch" }, { id: "side", name: "Side gate", hidden: true }];
  assert.deepEqual([await offered(ha(), own), await offered(ha(), own, ["camera.gate_live_view"])], [[], [{ id: "camera.gate_live_view", name: "Side gate" }]]); // (one that was added can still be taken off)
});

test("one of them brings what belongs to its device", async () => {
  const door = await describeOther(ha(), "camera.door_live_view");
  assert.deepEqual([door.talk, door.light, door.siren, door.detect, door.battery, door.brief], [true, "", "", { visitor: "event.door_ding" }, false, true]);
  const gate = await describeOther(ha(), "camera.gate_live_view");
  assert.deepEqual([gate.talk, gate.light, gate.siren, gate.detect, gate.battery], [false, "light.gate_light", "siren.gate_siren", {}, true]);
  assert.equal(await describeOther(ha(), "camera.sold"), null);
  const other = ha();
  other.devices.gate.manufacturer = "Somebody";
  assert.equal((await describeOther(other, "camera.gate_live_view")).siren, ""); // it might never stop
  other.states["siren.gate_siren"].attributes.supported_features = 1 | 2 | 16;
  assert.equal((await describeOther(other, "camera.gate_live_view")).siren, "siren.gate_siren");
});

test("the chosen ones stand after the recorder's; their lights and sirens are Home Assistant's to switch, and nobody else's", async (t) => {
  const hass = ha();
  around(hass);
  const posted = [];
  const files = {
    "cameras.json": { rev: "1", levels: {}, fine: [], can: {}, others: ["camera.door_live_view", "camera.sold", "camera.gate_live_view"], cameras: [{ id: "ch0", name: "Yard", light: "nvr.light.ch0", siren: "nvr.siren.ch0", cells: { 2: [448, 256] } }] },
    "live.json": { now: Date.now() / 1000, day: 20000, coverage: {}, i: {}, e: {}, cameras: "1" },
  };
  globalThis.document = Object.assign(new EventTarget(), { hidden: false, baseURI: "http://ha/x/" });
  globalThis.fetch = async (url, { body }) => (posted.push([String(url).split("/src/")[1], JSON.parse(body)]), { ok: true, json: async () => ({ "nvr.light.ch0": "on" }) });
  const h = new House({ base: "/b/", fetchFn: async (url) => ({ ok: true, json: async () => files[url.slice(3).split("?")[0]] }) });
  t.after(() => host.borrow([]));
  await h.poll();
  assert.deepEqual([h.cameras.map((c) => c.name), h.recorded.map((c) => c.name)], [["Yard", "Door", "Side gate"], ["Yard"]]);
  assert.equal(host.hass.states["event.door_ding"].state, "on"); // it rang just now
  await host.hass.callService("light", "turn_on", { entity_id: h.cameras.map((c) => c.light).filter(Boolean) });
  assert.deepEqual([hass.asked, posted], [[["light", "turn_on", ["light.gate_light"]]], [["api/light", { cameras: ["ch0"], on: true }]]]);
  hass.asked.length = posted.length = 0;
  await host.hass.callService("light", "turn_off", { entity_id: ["switch.porch", "light.gate_light"] }); // a switch is one
  assert.deepEqual(hass.asked.map(([domain, , ids]) => [domain, ids]), [["switch", ["switch.porch"]], ["light", ["light.gate_light"]]]);
  hass.asked.length = 0;
  t.mock.timers.enable({ apis: ["setTimeout"] });
  await soundSiren(host.hass, h.cameras, 60);
  assert.deepEqual([hass.asked, posted], [[["siren", "turn_on", ["siren.gate_siren"], 60]], [["api/siren", { camera: "ch0", seconds: 60 }]]]);
  t.mock.timers.tick(60_000); // the recorder's counts for itself; Home Assistant's might not
  assert.deepEqual(hass.asked.at(-1), ["siren", "turn_off", ["siren.gate_siren"]]);
  assert.equal(sirenOn(host.hass, h.cameras[2]), false);
});
