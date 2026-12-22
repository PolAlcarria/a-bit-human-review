'use strict';
// Runs the inline scripts of a built page in a `vm` context over a small DOM stub. It knows no layout: sizes and scroll
// positions are 0, and focus is only the element focus() was last called on.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { inspect } = require('node:util');

const VOID = new Set(['br', 'hr', 'img', 'input', 'link', 'meta']);
const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" };
const decode = s => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ENT[e]);
const TAG = /<!--[\s\S]*?-->|<!doctype[^>]*>|<\/([a-z0-9-]+)\s*>|<([a-z][a-z0-9-]*)((?:\s+[^\s=/>]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*\/?>|[^<]+|</gi;
const ATTR = /([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;

// A failed assert prints the values it compared, and it does not ask inspect.custom: the links that lead on to the
// whole document (gigabytes of it) are hidden from it, so an element shows as its tag and id.
const hide = (node, fields) => {
  for (const [k, value] of Object.entries(fields)) Object.defineProperty(node, k, { value, writable: true });
};

class Text {
  constructor(text) {
    hide(this, { parent: null });
    this.data = text;
    this.nodeType = 3;
  }
  get textContent() { return this.data; }
  get nodeValue() { return this.data; }
  set nodeValue(v) { this.data = String(v); }
  get parentElement() { return this.parent; }
}

class El {
  constructor(doc, tag) {
    Object.assign(this, { tag, nodeType: 1 });
    hide(this, { doc, parent: null, attrs: new Map(), kids: [], on: {}, style: { setProperty() {} } });
    hide(this, { scrollTop: 0, scrollHeight: 0, scrollWidth: 0, clientHeight: 0, clientWidth: 0, offsetWidth: 0 });
  }
  [inspect.custom]() { return `<${this.tag}${this.id && ' id=' + this.id}>`; }
  get tagName() { return this.tag.toUpperCase(); }
  get parentElement() { return this.parent ?? null; }
  get isConnected() { let n = this; while (n.parent) n = n.parent; return n === this.doc.documentElement; }
  get children() { return this.kids.filter(k => k.nodeType === 1); }
  get firstChild() { return this.kids[0] ?? null; }
  get firstElementChild() { return this.children[0] ?? null; }
  getAttribute(k) { return this.attrs.get(k) ?? null; }
  setAttribute(k, v) {
    this.attrs.set(k, String(v));
    if (k === 'id') this.shownId = String(v);  // for a failed assert
  }
  hasAttribute(k) { return this.attrs.has(k); }
  removeAttribute(k) { this.attrs.delete(k); }
  get classList() {
    const get = () => (this.getAttribute('class') || '').split(/\s+/).filter(Boolean);
    const set = l => this.setAttribute('class', l.join(' '));
    const toggle = (c, on = !get().includes(c)) => (set(on ? [...new Set([...get(), c])] : get().filter(x => x !== c)),
      on);
    return { contains: c => get().includes(c), add: c => toggle(c, true), remove: c => toggle(c, false), toggle };
  }
  get dataset() {
    const key = k => 'data-' + k.replace(/[A-Z]/g, c => '-' + c.toLowerCase());
    return new Proxy({}, { get: (_, k) => this.attrs.get(key(k)), set: (_, k, v) => (this.setAttribute(key(k), v),
      true),
      deleteProperty: (_, k) => (this.removeAttribute(key(k)), true) });
  }
  get value() {
    if (this._value !== undefined) return this._value;
    if (this.tag === 'textarea') return this.textContent;
    if (this.tag === 'select') {
      const o = this.querySelectorAll('option');
      return (o.find(x => x.hasAttribute('selected')) || o[0])?.getAttribute('value') ?? '';
    }
    return this.getAttribute('value') ?? '';
  }
  set value(v) { this._value = String(v); }
  get checked() { return this._checked ?? this.hasAttribute('checked'); }
  set checked(v) { this._checked = !!v; }
  get textContent() { return this.kids.map(k => k.textContent).join(''); }
  // Children that are replaced leave the page: they and their focus are no longer connected.
  clear() {
    this.kids.forEach(k => { k.parent = null; });
    this.kids = [];
  }
  set textContent(v) {
    this.clear();
    if (v !== '') this.append(new Text(String(v)));
  }
  // Write only: the stub does not serialize.
  set innerHTML(html) {
    this.clear();
    this.append(...parse(this.doc, String(html)));
  }
  insertAdjacentHTML(where, html) {
    if (where !== 'beforeend') throw new Error('stub: ' + where);
    this.append(...parse(this.doc, html));
  }
  append(...nodes) { for (const n of nodes) { n.parent = this; this.kids.push(n); } }
  appendChild(n) { this.append(n); return n; }
  splice(n, ...put) {
    const p = n.parent;
    put.forEach(x => { x.parent = p; });
    p.kids.splice(p.kids.indexOf(n), 1, ...put);
  }
  after(n) { this.splice(this, this, n); }
  replaceWith(n) { this.splice(this, n); this.parent = null; }
  remove() { if (this.parent) this.splice(this); this.parent = null; }
  contains(n) { for (; n; n = n.parent) if (n === this) return true; return false; }
  matches(sel) { return chains(sel).some(c => matchChain(this, c)); }
  closest(sel) { let n = this; while (n && !n.matches(sel)) n = n.parent; return n ?? null; }
  querySelectorAll(sel) {
    const out = [];
    const walk = n => n.kids.forEach(c => { if (c.nodeType === 1) { if (c.matches(sel)) out.push(c); walk(c); } });
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] ?? null; }
  addEventListener(type, fn) { (this.on[type] ??= []).push(fn); }
  dispatch(type, init = {}) {
    const chain = [];
    for (let n = this; n; n = n.parent) chain.push(n);
    chain.push(this.doc, this.doc.win);
    let stopped = false;
    const e = { type, target: this, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { stopped = true; }, composedPath: () => chain, ...init };
    for (const n of chain) { if (stopped) break; (n.on[type] || []).forEach(fn => fn(e)); }
    return e;
  }
  click() { if (!this.hasAttribute('disabled')) this.dispatch('click'); }
  focus() { this.doc.activeElement = this; }
  blur() { this.doc.activeElement = this.doc.body; }
  select() {}
  scrollIntoView() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
}
for (const [prop, attr] of [['id'], ['title'], ['placeholder'], ['href'], ['className', 'class']]) {
  Object.defineProperty(El.prototype, prop, { get() { return this.getAttribute(attr || prop) ?? ''; },
    set(v) { this.setAttribute(attr || prop, v); } });
}
for (const [prop, attr] of [['hidden'], ['disabled'], ['readOnly', 'readonly']]) {
  Object.defineProperty(El.prototype, prop, { get() { return this.hasAttribute(attr || prop); },
    set(v) { v ? this.setAttribute(attr || prop, '') : this.removeAttribute(attr || prop); } });
}

// Selectors are cut up once: every querySelector asks about each element.
const memo = fn => { const seen = new Map(); return s => seen.get(s) ?? seen.set(s, fn(s)).get(s); };
const COMPOUND = /(?:\[(?:"(?:\\.|[^"\\])*"|[^\]"])*\]|\([^)]*\)|[^\s>[(])+|>/g;
const chains = memo(sel => sel.split(',').map(s => s.match(COMPOUND)));
const tokensOf = memo(part => part.match(/:not\([^)]*\)|\[(?:"(?:\\.|[^"\\])*"|[^\]"])*\]|:[a-z-]+|[#.]?[\w-]+|\*/g));
function matchSimple(el, part) {
  return tokensOf(part).every(t => {
    if (t.startsWith(':not(')) return !matchSimple(el, t.slice(5, -1));
    if (t === ':checked') return el.checked;
    if (t === ':hover') return false;
    if (t === '*') return true;
    if (t[0] === '#') return el.getAttribute('id') === t.slice(1);
    if (t[0] === '.') return el.classList.contains(t.slice(1));
    if (t[0] !== '[') return el.tag === t;
    const [, k, op, v] = t.match(/^\[([\w-]+)(?:(\^?=)"((?:\\.|[^"\\])*)")?\]$/);
    const have = el.getAttribute(k), want = v?.replace(/\\(.)/g, '$1');
    return have !== null && (!op || (op === '=' ? have === want : have.startsWith(want)));
  });
}
function matchChain(el, parts) {
  if (!matchSimple(el, parts.at(-1))) return false;
  if (parts.length === 1) return true;
  if (parts.at(-2) === '>') return !!el.parent && matchChain(el.parent, parts.slice(0, -2));
  for (let n = el.parent; n; n = n.parent) if (matchChain(n, parts.slice(0, -1))) return true;
  return false;
}

function parse(doc, html) {
  const root = new El(doc, '#fragment'), stack = [root];
  TAG.lastIndex = 0;
  const re = new RegExp(TAG);
  let m;
  while ((m = re.exec(html))) {
    const top = stack.at(-1);
    if (m[1]) {
      const at = stack.map(e => e.tag).lastIndexOf(m[1].toLowerCase());
      if (at > 0) stack.length = at;
    } else if (m[2]) {
      const el = new El(doc, m[2].toLowerCase());
      for (const a of m[3].matchAll(ATTR)) el.setAttribute(a[1], decode(a[2] ?? a[3] ?? a[4] ?? ''));
      top.append(el);
      if (['script', 'style', 'textarea'].includes(el.tag)) {
        const end = html.indexOf(`</${el.tag}>`, re.lastIndex);
        const body = html.slice(re.lastIndex, end);
        el.append(new Text(el.tag === 'textarea' ? decode(body) : body));
        re.lastIndex = end + el.tag.length + 3;
      } else if (!VOID.has(el.tag)) stack.push(el);
    } else if (!m[0].startsWith('<!')) top.append(new Text(decode(m[0])));
  }
  return root.kids;
}

// Stand-ins for the CDN libraries, enough to tell which path the page took.
const escHtml = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const libraries = () => ({
  marked: { parse: src => src.replace(/```(\w*)\n([\s\S]*?)\n```|[^`]+|`/g, (all, lang, code) =>
    code === undefined ? `<p>${all}</p>` : `<pre><code class="language-${lang}">${escHtml(code)}</code></pre>`) },
  DOMPurify: { sanitize: html => `<div class="sanitized">${html.replace(/<\/?(img|script)\b[^>]*>/gi, '')}</div>` },
  hljs: { getLanguage: lang => lang === 'python', highlightElement: el => el.classList.add('hljs'),
    highlight: code => ({ value: `<span class="h">${escHtml(code)}</span>` }) },
});

const flush = async () => { for (let i = 0; i < 3; i++) await new Promise(setImmediate); };

// Options: data(d) edits the review data; libs: false leaves the CDN libraries out; protocol; hash; storage (localStorage
// entries); answer(method, url, body) returns { status, body } or throws, undefined for the default answer.
const pages = {}, scripts = new Map();
async function load(name, opts = {}) {
  const file = () => fs.readFileSync(path.join(process.env.ABHR_PAGES, `${name}.html`), 'utf8');
  const html = pages[name] ??= file().replace(/<style>[\s\S]*?<\/style>/, '');
  const doc = { on: {}, visibilityState: 'visible', addEventListener: El.prototype.addEventListener };
  const [root] = parse(doc, html).filter(n => n.tag === 'html');
  root.parent = null;
  Object.assign(doc, { documentElement: root, body: root.querySelector('body') });
  let focused = doc.body;
  Object.defineProperty(doc, 'activeElement', { get: () => (focused.isConnected ? focused : doc.body),
    set: el => { focused = el; } });
  doc.getElementById = id => root.querySelector(`[id="${id}"]`);
  doc.querySelector = s => root.querySelector(s);
  doc.querySelectorAll = s => root.querySelectorAll(s);
  doc.createElement = tag => new El(doc, tag);
  doc.execCommand = () => true;
  const dataEl = doc.getElementById('data');
  if (opts.data) {
    const d = JSON.parse(dataEl.textContent);
    opts.data(d);
    dataEl.textContent = JSON.stringify(d);
  }
  let now = 0, seq = 0;
  const timers = new Map(), calls = [], store = new Map(Object.entries(opts.storage || {})), copied = [];
  const addTimer = every => (fn, ms = 0) => (timers.set(++seq, { fn, at: now + ms, every: every && ms }), seq);
  const storage = map => ({ getItem: k => map.get(k) ?? null, setItem: (k, v) => map.set(k, String(v)),
    removeItem: k => map.delete(k) });
  const defaults = {
    'GET /api/chat/': { threads: {} }, 'GET /api/handoff/': {}, 'GET /api/freshness/': { status: 'current' },
    'GET /api/activity/': { running: [], ended: [], sessions: [] }, 'GET /api/decisions/': {},
    'GET /api/settings': { settings: { model: '', context: 'finding', shortcuts: true },
      models: [{ id: '', label: 'Default' }] },
  };
  const page = { doc, calls, store, copied, answer: opts.answer };
  const win = {
    document: doc, console, structuredClone, CSS: { escape: s => String(s).replace(/["\\]/g, '\\$&') },
    location: { protocol: opts.protocol || 'http:', hash: opts.hash || '', pathname: '/p', search: '', reload() {} },
    history: { replaceState: (_, __, url) => { win.location.hash = url.startsWith('#') ? url : ''; } },
    localStorage: storage(store), sessionStorage: storage(new Map()),
    navigator: { clipboard: { writeText: async t => { copied.push(t); } } },
    setTimeout: addTimer(false), setInterval: addTimer(true), clearTimeout: id => timers.delete(id),
      clearInterval: id => timers.delete(id),
    fetch: async (url, init = {}) => {
      const method = init.method || 'GET', body = init.body ? JSON.parse(init.body) : null;
      calls.push({ method, url, body, headers: { ...init.headers } });
      const key = Object.keys(defaults).find(k => `${method} ${url}`.startsWith(k));
      const a = (await page.answer?.(method, url, body)) || { body: key ? defaults[key] : {} };
      const status = a.status || 200;
      return { ok: status < 300, status, json: async () => JSON.parse(JSON.stringify(a.body ?? {})) };
    },
    on: {}, addEventListener: El.prototype.addEventListener,
    ...(opts.libs === false ? {} : libraries()),
  };
  win.window = win;
  doc.win = win;
  const context = vm.createContext(win);
  const inOrder = root.querySelectorAll('*');
  for (const s of root.querySelectorAll('script')) {
    if (s.hasAttribute('src') || s.hasAttribute('type')) continue;
    if (!s.hasAttribute('nonce')) throw new Error(`${name}: an inline script without a nonce, which the CSP blocks`);
    if (inOrder.indexOf(s) < inOrder.indexOf(dataEl)) throw new Error(`${name}: an inline script before #data`);
    const code = s.textContent;
    if (!scripts.has(code)) scripts.set(code, new vm.Script(code, { filename: `${name}.html` }));
    scripts.get(code).runInContext(context);
  }
  Object.assign(page, {
    win, flush,
    run: code => vm.runInContext(code, context),
    // A copy in this realm, so deepStrictEqual can compare it.
    json: code => JSON.parse(vm.runInContext(`JSON.stringify(${code})`, context) ?? 'null'),
    $: s => root.querySelector(s),
    $$: s => root.querySelectorAll(s),
    text: s => root.querySelector(s).textContent.replace(/\s+/g, ' ').trim(),
    async fire(sel, type = 'click', init) {
      const el = typeof sel === 'string' ? root.querySelector(sel) : sel;
      if (!el) throw new Error(`no element ${sel}`);
      const e = el.dispatch(type, init);
      await flush();
      return e;
    },
    async key(k, init = {}) { return page.fire(doc.activeElement, 'keydown', { key: k, ...init }); },
    async type(sel, value) { root.querySelector(sel).value = value; await page.fire(sel, 'input'); },
    async tick(ms) {
      const end = now + ms;
      for (;;) {
        const due = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
        if (!due) break;
        const [id, t] = due;
        now = t.at;
        if (t.every) t.at += t.every;
        else timers.delete(id);
        t.fn();
        await flush();
      }
      now = end;
    },
    // What text from data would have made had it reached innerHTML raw.
    injected: () => root.querySelectorAll('*')
      .filter(e => e.tag === 'img' || [...e.attrs.keys()].some(k => k.startsWith('on'))
        || (e.tag === 'script' && e.textContent === 'alert(2)'))
      .map(e => `<${e.tag}> in <${e.parent.tag} class="${e.parent.className}">`),
    sent: (method, prefix) => calls.filter(c => c.method === method && c.url.startsWith(prefix)),
  });
  await flush();
  return page;
}

// Text that would leave a textarea, an attribute and the page's own markup if it were not escaped.
const HOSTILE = '"></textarea><img src=x onerror=alert(1)><script>alert(2)</script>';

module.exports = { load, HOSTILE };
