import { css } from "lit";

/** One look for every camera page: dark, whatever Home Assistant's theme is, because pictures read best on it. */
export const look = css`
  :host {
    --bg: #0f1114; --card: #1b1e23; --line: #2a2e35; --text: #f2f4f7; --dim: #9aa3af; --accent: #4ea1ff; --live: #e5484d; --on: #ffd43b;
    color: var(--text);
    font: 400 14px/1.35 Roboto, system-ui, -apple-system, "Segoe UI", sans-serif;
    -webkit-tap-highlight-color: transparent;
  }
  * { box-sizing: border-box; }
  button { font: inherit; color: inherit; background: none; border: 0; padding: 0; margin: 0; cursor: pointer; -webkit-tap-highlight-color: transparent; }
  button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  svg { display: block; }

  /* The line above the track: live or not, the moment, the quality. */
  .when { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 8px; min-height: 44px; }
  .when .left { display: flex; gap: 8px; justify-self: start; }
  .when .right { display: flex; gap: 8px; justify-self: end; }
  .moment { text-align: center; line-height: 1.15; }
  .moment b { display: block; font-size: 19px; font-weight: 700; font-variant-numeric: tabular-nums; letter-spacing: 0.2px; }
  .moment span { font-size: 12px; color: var(--dim); }
  .pill { height: 32px; padding: 0 12px; border-radius: 999px; background: var(--card); font-weight: 600; font-size: 13px; display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
  .pill svg { width: 18px; height: 18px; }
  .pill.live { background: var(--live); color: #fff; }
  .pill i { width: 8px; height: 8px; border-radius: 50%; background: currentColor; opacity: 0.6; }
  .pill.live i { opacity: 1; }
  .round { width: 32px; height: 32px; border-radius: 50%; background: var(--card); display: grid; place-items: center; }
  .round svg { width: 20px; height: 20px; }
  .seg { display: inline-flex; height: 32px; border-radius: 999px; background: var(--card); padding: 3px; }
  .seg button { padding: 0 11px; border-radius: 999px; font-weight: 600; font-size: 13px; color: var(--dim); }
  .seg button[aria-pressed="true"] { background: #353b44; color: #fff; }

  /* The filter buttons. */
  .chips { display: flex; gap: 6px; overflow-x: auto; scrollbar-width: none; padding: 2px 0; }
  .chips::-webkit-scrollbar { display: none; }
  .chip { flex: none; height: 34px; min-width: 44px; padding: 0 10px; border-radius: 999px; background: var(--card); color: var(--dim); display: inline-flex; align-items: center; justify-content: center; gap: 6px; font-weight: 600; font-size: 13px; }
  .chip svg { width: 20px; height: 20px; }
  .chip small { font-size: 12px; font-weight: 600; opacity: 0.85; }
  .chip[aria-pressed="true"] { background: var(--c, var(--accent)); color: #101214; }
  .chip.day { color: var(--text); }

  /* What to show. */
  .kind { width: 100%; height: 54px; display: flex; align-items: center; gap: 14px; font-size: 16px; font-weight: 500; }
  .kind svg { width: 24px; height: 24px; color: var(--dim); }
  .kind span { flex: 1; text-align: left; }
  .kind i { position: relative; width: 46px; height: 28px; border-radius: 999px; background: #3a4049; transition: background 0.15s; }
  .kind i::after { content: ""; position: absolute; left: 3px; top: 3px; width: 22px; height: 22px; border-radius: 50%; background: #fff; transition: transform 0.15s; }
  .kind[aria-checked="true"] svg { color: var(--c); }
  .kind[aria-checked="true"] i { background: var(--accent); }
  .kind[aria-checked="true"] i::after { transform: translateX(18px); }
  .hint { margin: 10px 0 2px; font-size: 13px; color: var(--dim); }
  hc-sheet h3 { margin: 22px 0 4px; font-size: 15px; font-weight: 600; }
  .zz { color: #ffbf5c !important; }
  .rec { flex: none; display: inline-flex; align-items: center; gap: 5px; margin: 0 8px; font-weight: 600; font-size: 13px; letter-spacing: 0.3px; white-space: nowrap; }
  .rec i { width: 9px; height: 9px; border-radius: 50%; background: var(--live); animation: rec 1.6s ease-in-out infinite; }
  .rec b { font-weight: 500; font-variant-numeric: tabular-nums; letter-spacing: 0; opacity: 0.85; }
  @keyframes rec { 50% { opacity: 0.25; } }
  .link { color: var(--accent); font: inherit; font-weight: 600; padding: 6px 4px; margin: -6px 0; }

  /* What happened. */
  .events { display: grid; grid-template-columns: repeat(auto-fill, minmax(158px, 1fr)); gap: 8px; }
  .ev { position: relative; display: block; text-align: left; border-radius: 12px; overflow: hidden; background: var(--card); aspect-ratio: 16/9; }
  .ev img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .ev .cap { position: absolute; left: 0; right: 0; bottom: 0; padding: 18px 8px 6px; background: linear-gradient(transparent, rgba(0,0,0,.78)); font-size: 12px; line-height: 1.25; }
  .ev .cap b { display: flex; align-items: center; gap: 5px; font-weight: 600; font-size: 13px; }
  .ev .cap b span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ev .cap svg { width: 15px; height: 15px; flex: none; color: var(--c); }
  .ev .cap em { font-style: normal; color: #d3d8df; }
  .ev[aria-current="true"] { outline: 2px solid var(--accent); outline-offset: -2px; }
  .empty { grid-column: 1/-1; color: var(--dim); padding: 14px 4px; text-align: center; }

  /* The big buttons of a sheet or a panel. */
  .btn { height: 46px; padding: 0 18px; border-radius: 14px; background: #2c313a; font-weight: 600; font-size: 15px; display: inline-flex; align-items: center; justify-content: center; gap: 8px; white-space: nowrap; }
  .btn svg { width: 21px; height: 21px; }
  .btn.go { background: var(--accent); color: #0b1220; }
  .btn.red { background: var(--live); color: #fff; }
  .btn:disabled { opacity: 0.4; cursor: default; }
  .btns { display: flex; gap: 10px; }
  .btns .btn { flex: 1; }

  .toast { position: absolute; left: 50%; bottom: 14px; transform: translateX(-50%); z-index: 5; max-width: 88%; padding: 9px 14px; border-radius: 12px; background: #2b3038; color: #fff; font-weight: 500; box-shadow: 0 4px 18px rgba(0,0,0,.5); text-align: center; pointer-events: none; }
  .toast.bad { background: #7a2327; }
`;
