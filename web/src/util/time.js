/** Times and dates as Home Assistant's user reads them (12/24 h and language from hass.locale). */
const cache = new Map();

function fmt(locale, kind, options) {
  const h12 = hour12(locale);
  const key = `${locale?.language}|${h12}|${kind}`;
  let f = cache.get(key);
  if (!f) {
    f = new Intl.DateTimeFormat(locale?.language, "hour" in options ? { ...options, hour12: h12 } : options);
    cache.set(key, f);
  }
  return f;
}

export function hour12(locale) {
  const tf = locale?.time_format;
  if (tf === "12") return true;
  if (tf === "24") return false;
  const lang = tf === "language" ? locale?.language : undefined;
  const key = `h12|${lang}`;
  if (!cache.has(key)) cache.set(key, /AM|PM/i.test(new Date(0).toLocaleString(lang)));
  return cache.get(key);
}

/** "1:14 PM" */
export const clock = (ms, locale) => fmt(locale, "hm", { hour: "numeric", minute: "2-digit" }).format(ms);
/** "1:14:09 PM" */
export const clockS = (ms, locale) => fmt(locale, "hms", { hour: "numeric", minute: "2-digit", second: "2-digit" }).format(ms);
/** "1 PM" on an hour, else "1:15 PM" (the track's labels) */
export const tick = (ms, locale) =>
  hour12(locale) && new Date(ms).getMinutes() === 0 ? fmt(locale, "h", { hour: "numeric" }).format(ms) : clock(ms, locale);

export function startOfDay(ms) {
  const d = new Date(ms);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
}

export function addDays(ms, n) {
  const d = new Date(ms);
  d.setDate(d.getDate() + n);
  return d.getTime();
}

/** "Today", "Yesterday", "Sun, Dec 20" */
export function day(ms, locale, now = Date.now()) {
  const d = startOfDay(ms);
  const today = startOfDay(now);
  if (d === today) return "Today";
  if (d === startOfDay(addDays(today, -1))) return "Yesterday";
  return fmt(locale, "day", { weekday: "short", month: "short", day: "numeric" }).format(ms);
}

/** m:ss, or h:mm:ss */
export function span(s) {
  const t = Math.max(0, Math.floor(s || 0));
  const p = (n) => String(n).padStart(2, "0");
  return t >= 3600 ? `${Math.floor(t / 3600)}:${p(Math.floor(t / 60) % 60)}:${p(t % 60)}` : `${Math.floor(t / 60)}:${p(t % 60)}`;
}
