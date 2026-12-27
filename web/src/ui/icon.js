import { html } from "lit";

/** An MDI icon from its path (@mdi/js), drawn in the text's colour. */
export const icon = (path) => html`<svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true" fill="currentColor"><path d=${path}></path></svg>`;
