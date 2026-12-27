/**
 * Something laid over what is open, with a history entry of its own: Back (the phone's button or gesture) and Escape close
 * it. A sheet, the download page.
 */
const CALM_MS = 400;

/**
 * Opened at `since` (performance.now()): too early for a click. A tap that acts when the finger lifts is followed by its
 * click, and a double tap by its second half; both would press what has just come up under the finger.
 */
export const tooEarly = (since) => performance.now() - since < CALM_MS;

let count = 0;
export const layerOpen = () => count > 0;

export class Layer {
  /** `leaving()`: close() was asked for; `gone()`: it is to go now. `hash`: this address opened it, that entry is its own. */
  constructor({ gone, leaving = () => {}, hash = "" }) {
    Object.assign(this, { gone, leaving, hash });
  }

  open() {
    count++;
    const entry = Date.now();
    if (!this.hash) history.pushState({ ...history.state, hcLayer: entry }, "");
    this._onPop = () => (this.hash ? location.hash === this.hash : history.state?.hcLayer === entry) || this._go();
    this._onKey = (e) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopImmediatePropagation();
      this.close();
    };
    window.addEventListener("popstate", this._onPop);
    window.addEventListener("keydown", this._onKey, true);
  }

  /** Leave its history entry; Back does the same. */
  close() {
    if (this._closing) return;
    this._closing = true;
    this.leaving();
    history.back();
  }

  _go() {
    if (this._went) return;
    this._went = this._closing = true;
    this.gone();
  }

  /** Its element left the page. */
  end() {
    count--;
    window.removeEventListener("popstate", this._onPop);
    window.removeEventListener("keydown", this._onKey, true);
  }
}
