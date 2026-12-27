/**
 * The Reolink app's own alarm link, as it opens it from its messages (read in app 4.63): https://reolink.com/ulink/alarm with uid =
 * Base64(SHA-256(the recorder's UID)), channel = the camera's channel from 0, and timestamp = epoch ms. Within 2 minutes of the tap the app opens
 * that camera live, otherwise its recording at that moment. Sent as an intent for the Reolink package, so it never opens a browser.
 */
import { around } from "../core/ha.js";
import { sha256Base64 } from "./sha256.ts";

interface Device {
  via_device_id?: string | null;
  serial_number?: string | null;
  identifiers: [string, string][];
}

const UID = /^[a-z0-9]+$/i;

/** The recorder's UID, as Home Assistant's Reolink integration has it: found by one of the camera's entities. */
export function reolinkUid(camera: { nvr?: number | null; light: string; siren: string; detect: Record<string, string> }): string {
  const hass = around();
  for (const id of [...Object.values(camera.detect), camera.light, camera.siren]) {
    const entry = hass?.entities?.[id];
    if (entry?.platform !== "reolink") continue;
    const mine: Device | undefined = hass.devices[entry.device_id];
    const recorder: Device | undefined = mine?.via_device_id ? hass.devices[mine.via_device_id] : mine;
    const uid = recorder?.serial_number || recorder?.identifiers.find(([domain]) => domain === "reolink")?.[1] || "";
    if (UID.test(uid)) return uid;
  }
  return "";
}

/** Only Android has that way in, and only with that integration. */
export const canOpenReolink = (camera: Parameters<typeof reolinkUid>[0]): boolean => /Android/i.test(navigator.userAgent) && Number.isInteger(camera.nvr) && !!reolinkUid(camera);

export const reolinkLink = (uid: string, channel: number, ms: number): string =>
  `intent://reolink.com/ulink/alarm?uid=${encodeURIComponent(sha256Base64(uid))}&channel=${channel}&timestamp=${Math.floor(ms)}#Intent;scheme=https;package=com.mcu.reolink;end`;
