// ponytail: a tiny stand-in for document, enough for the dialog's element builder (no jsdom dependency).
export class FakeEl {
  constructor(tag) {
    Object.assign(this, { tag, attrs: {}, children: [], style: {}, listeners: {} });
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  addEventListener(type, fn) {
    this.listeners[type] = fn;
  }
  append(...c) {
    this.children.push(...c);
  }
  /** Every element below, depth first. */
  all() {
    return this.children.filter((c) => c instanceof FakeEl).flatMap((c) => [c, ...c.all()]);
  }
}

/** Runs `build` with a stand-in `document`; the elements it makes are FakeEl. */
export function withDocument(build) {
  globalThis.document = { createElement: (tag) => new FakeEl(tag) };
  try {
    return build();
  } finally {
    delete globalThis.document;
  }
}
