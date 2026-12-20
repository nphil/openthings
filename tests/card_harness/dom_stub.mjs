// Just enough browser for the card to render into: it keeps the HTML it is given and nothing else.
class Root {
  constructor() {
    this.innerHTML = "";
  }
  querySelector() {
    return null;
  }
  querySelectorAll() {
    return [];
  }
  addEventListener() {}
}

class Shadow {
  constructor() {
    this.root = new Root();
    this.created = false;
  }
  set innerHTML(_v) {
    this.created = true;
  }
  get innerHTML() {
    return "";
  }
  querySelector(sel) {
    return sel === "#ot-card-root" && this.created ? this.root : null;
  }
  querySelectorAll() {
    return [];
  }
}

globalThis.HTMLElement = class {
  attachShadow() {
    this.shadowRoot = new Shadow();
    return this.shadowRoot;
  }
  dispatchEvent() {}
};
const defined = new Map();
globalThis.customElements = {
  get: (n) => defined.get(n),
  define: (n, c) => defined.set(n, c),
};
globalThis.window = globalThis;
globalThis.document = { visibilityState: "visible", addEventListener() {} };
const store = new Map();
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
};
globalThis.requestAnimationFrame = (fn) => setTimeout(fn, 0);
globalThis.cancelAnimationFrame = (id) => clearTimeout(id);
