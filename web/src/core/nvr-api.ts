/** What playing a recording needs that has no page in it: the add-on's answers, native HLS or hls.js, codecs, errors. */

export type NvrStream = "sub" | "main";
/** hls.js (Apache-2.0), as the add-on serves it. */
export const HLS_JS_PATH = "static/hls.light.min.js?v=1.7.3";

export type NvrState =
  | "queued"
  | "downloading"
  | "complete"
  | "starting"
  | "streaming"
  | "idle"
  | "error"
  | "cancelled";

export interface NvrStatus {
  name: string;
  channel: number;
  stream: NvrStream;
  state: NvrState;
  error: string;
  file_start_ms: number;
  file_end_ms: number;
  duration_s: number;
  available_s: number;
  bytes: number;
  rate_bps: number;
  codecs: string;
  width: number;
  height: number;
  target_s?: number;
  ready?: boolean;
  progress?: number;
  eta_s?: number;
  requested_ms?: number;
  playlist?: string;
}

export type NvrErrorCode =
  | "addon"
  | "no_recording"
  | "nvr"
  | "codec"
  | "browser"
  | "gone"
  | "playback"
  | "network";

export class NvrError extends Error {
  readonly code: NvrErrorCode;
  constructor(code: NvrErrorCode, message: string) {
    super(message);
    this.code = code;
    this.name = "NvrError";
  }
}

export function newClientId(random: () => number = Math.random): string {
  const abc = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
  let out = "";
  for (let i = 0; i < 16; i++) out += abc[Math.floor(random() * abc.length)];
  return out;
}

export type PlaybackMode = "native" | "hlsjs" | "none";

export interface PlaybackEnv {
  /** video.canPlayType("application/vnd.apple.mpegurl") */
  nativeHls: string;
  /** window.MediaSource or window.ManagedMediaSource exists */
  mse: boolean;
  userAgent: string;
}

/**
 * Apple's WebKit (every iOS/iPadOS browser and the HA app's web view there, and Safari on macOS) plays HLS
 * itself; everything else (Chrome, Edge, Firefox, Android and its HA app) uses hls.js.
 */
export function playbackMode(env: PlaybackEnv): PlaybackMode {
  const ua = env.userAgent;
  const ios = /iphone|ipad|ipod/i.test(ua);
  const webkitOnly =
    /applewebkit/i.test(ua) && !/chrome|chromium|android|edg|firefox|opr\//i.test(ua);
  if (env.nativeHls && (ios || webkitOnly || !env.mse)) return "native";
  if (env.mse) return "hlsjs";
  return env.nativeHls ? "native" : "none";
}

/** Whether the browser can decode the recording's codecs (`avc1...,mp4a...`, `hvc1...` for High). */
export function codecSupported(
  codecs: string,
  mode: PlaybackMode,
  checks: { mse?: (type: string) => boolean; native?: (type: string) => string }
): boolean {
  if (!codecs) return true;
  const type = `video/mp4; codecs="${codecs}"`;
  if (mode === "hlsjs") return checks.mse ? checks.mse(type) : true;
  if (mode === "native") return checks.native ? checks.native(type) !== "" : true;
  return false;
}

/** The wall-clock moment shown at `currentTime` seconds into the recording. */
export function clockAt(status: Pick<NvrStatus, "file_start_ms">, currentTime: number): number {
  return status.file_start_ms + Math.round(currentTime * 1000);
}

/** Where to continue when a recording ends: just after it, which the add-on resolves to the next one. */
export function nextFileTime(status: Pick<NvrStatus, "file_end_ms">): number {
  return status.file_end_ms + 1000;
}

export function messageOf(err: unknown): string {
  return err instanceof Error && err.message ? err.message : "Something went wrong.";
}
