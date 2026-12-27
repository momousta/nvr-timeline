import test from "node:test";
import assert from "node:assert/strict";
import { lookAround, steps, take } from "../src/core/steps.js";

const ring = (id) => [id, { entity_id: id, device_id: id.slice(7) }];
const ha = ({ admin = true, talk = false, cameras = ["camera.door", "camera.gate"] } = {}) => ({
  user: { is_admin: admin },
  states: Object.fromEntries(cameras.map((id) => [id, { entity_id: id, state: "idle", attributes: { supported_features: 2 } }])),
  entities: Object.fromEntries(cameras.map(ring)),
  devices: { door: { name: "Door", manufacturer: "Ring" }, gate: { name: "Gate", manufacturer: "Ring" }, old: { name: "Old", manufacturer: "Somebody" } },
  asked: [],
  async callWS(m) {
    this.asked.push(m);
    if (m.type === "labs/list") return { features: [{ domain: "camera", preview_feature: "two_way_audio", enabled: talk }] };
    return { frontend_stream_types: ["web_rtc"] };
  },
});
const house = (more = {}) => ({ cameras: [{ id: "ch0", talk: true }], others: [], moves: [], phones: [{ id: "a", on: false }], can: { track: true }, ...more });
const left = async (hass, h, secure = true) => steps(h, await lookAround(hass), secure).map((s) => s.id);

test("a new install is told what else there is, and each step ends when it is done", async () => {
  assert.deepEqual(await left(ha({ cameras: ["camera.old"] }), house(), false), ["phones", "ring", "https"]);
  assert.deepEqual(await left(ha(), house()), ["phones", "show"]);
  const here = { others: ["camera.door"], phones: [{ id: "a", on: true }] };
  assert.deepEqual(await left(ha(), house(here)), ["talk", "past"]);
  assert.deepEqual(await left(ha({ talk: true }), house({ ...here, can: { track: false } })), []);
  assert.deepEqual(await left(ha({ talk: true }), house({ ...here, moves: ["camera.door"] })), []);
  assert.deepEqual(steps(house({ phones: [], ...{ cameras: [] } }), { rings: [], talk: true }, true), []); // no recorder yet: that comes first
});

test("only an administrator is asked to do something", async () => {
  const hass = ha({ admin: false });
  assert.deepEqual(await left(hass, house()), []);
  assert.deepEqual([hass.asked, await left(null, house())], [[], []]);
});

test("showing the Ring cameras adds them to those that are here, and talk is Home Assistant's own switch", async () => {
  const hass = ha();
  const around = await lookAround(hass);
  const posted = [];
  const post = async (...a) => posted.push(a);
  assert.equal(await take({ id: "show" }, { hass, around, house: house({ others: ["camera.old"] }), post }), true);
  assert.deepEqual(posted, [["api/others", { cameras: ["camera.old", "camera.door", "camera.gate"] }]]);
  await take({ id: "talk" }, { hass, around, house: house(), post });
  assert.deepEqual(hass.asked.at(-1), { type: "labs/update", domain: "camera", preview_feature: "two_way_audio", enabled: true });
});
