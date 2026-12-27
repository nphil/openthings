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

// The calibration screen also needs what its own code asks of its root: the one click listener, the
// scroll position of the body and the few nodes it patches in place. They read and write the same HTML.
class Patched {
  constructor(root, live) {
    this.root = root;
    this.live = live;
  }
  _open() {
    return new RegExp(`<[a-z]+[^<>]*data-live="${this.live}"[^<>]*>`).exec(this.root.innerHTML);
  }
  setAttribute(name, value) {
    const tag = this._open();
    const next = tag[0].replace(new RegExp(` ${name}="[^"]*"`), ` ${name}="${value}"`);
    this.root.patch(tag.index, tag[0].length, next);
  }
  set className(value) {
    this.setAttribute("class", value);
  }
  get textContent() {
    const tag = this._open();
    return this.root.innerHTML.slice(tag.index + tag[0].length).split("<")[0];
  }
  set textContent(value) {
    const tag = this._open();
    this.root.patch(tag.index + tag[0].length, this.textContent.length, value);
  }
}

class CalibrationRoot {
  constructor() {
    this.listeners = [];
    this.innerHTML = "";
  }
  set innerHTML(value) {
    this.html = value;
    this.body = { scrollTop: 0 };
    this.renders = (this.renders || 0) + 1;
  }
  get innerHTML() {
    return this.html;
  }
  patch(at, length, text) {
    this.html = this.html.slice(0, at) + text + this.html.slice(at + length);
  }
  querySelector(sel) {
    if (sel === ".cw-body") return this.html.includes('class="cw-body"') ? this.body : null;
    const live = /^\[data-live="(\w+)"\]$/.exec(sel)?.[1];
    return live && this.html.includes(`data-live="${live}"`) ? new Patched(this, live) : null;
  }
  addEventListener(type, fn) {
    if (type === "click") this.listeners.push(fn);
  }
  /** A tap on the button drawn now; false when there is none. A disabled button does not click. */
  click(act, value) {
    const tag = (this.html.match(/<button[^<>]*>/g) || []).find(
      (t) => t.includes(`data-act="${act}"`) && (value === undefined || t.includes(`data-value="${value}"`)),
    );
    if (!tag) return false;
    if (/\sdisabled[\s>]/.test(tag)) return true;
    const el = { disabled: false, getAttribute: (n) => new RegExp(` ${n}="([^"]*)"`).exec(tag)?.[1] ?? null };
    for (const fn of this.listeners) fn({ target: { closest: () => el } });
    return true;
  }
}

class Shadow {
  constructor() {
    this.root = new Root();
    this.created = false;
  }
  set innerHTML(v) {
    this.created = true;
    if (v.includes('id="ot-cal-root"')) this.root = new CalibrationRoot();
  }
  get innerHTML() {
    return "";
  }
  querySelector(sel) {
    return (sel === "#ot-card-root" || sel === "#ot-cal-root") && this.created ? this.root : null;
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
