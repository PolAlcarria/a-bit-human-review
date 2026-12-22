'use strict';
/* What the review page and the diff review both do. reviews._inline puts this file at the top of each page's script
   block, before the page's own script, so the two share one scope (and the line above covers both). It only declares:
   each page decides what runs and when. A page defines these for the functions here:
     NOTE_HEIGHT       { min, max } of the note box, in pixels
     sendChat(text)    what the chat box and the quick buttons send
     renderChat()      the chat panel, drawn again
     renderChatSub()   the line under the chat's title: the model and what a thread reads
     chatLoaded()      what else a new copy of the chat redraws
     useButton(code)   the button under a block of Claude's wording, or null for any other code block
     forkText(rs)      what the settings say about the session a thread can fork
     SETTINGS_REFUSED  what the settings panel says when the server refuses them and gives no reason
     settingsSaved()   what else saved settings redraw */

const D = JSON.parse(document.getElementById('data').textContent);
const SERVED = location.protocol === 'http:' || location.protocol === 'https:';
// A re-review rebuilds the page under the same name: a copy kept before it (old findings, old lines) is not this page's.
const LS_KEY = 'finding-viewer:' + D.page + ((D.rereviewed || []).length ? ':' + D.rereviewed.length : '');
const CHAT_HIDDEN_KEY = 'finding-viewer:chat-hidden';

/* ---------- text and elements ---------- */

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const base = p => p.split('/').pop();
// A count with its noun: "1 comment", "2 comments".
const phrase = (k, one, many) => `${k} ${k === 1 ? one : many}`;
// Smooth scrolling, unless the system asks for less motion.
const scrollBehavior = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';

// Screen readers hear events that leave no status text of their own (anchor moves, Copied, draft states, chat replies).
// Clearing first and setting a moment later makes a repeated message count as new.
let announceTimer = null;
function announce(text) {
  const el = document.getElementById('announce');
  if (!el) return;
  el.textContent = '';
  clearTimeout(announceTimer);
  announceTimer = setTimeout(() => { el.textContent = text; }, 100);
}

// Rebuild a container and keep keyboard focus on the equivalent element, so Enter on a button never drops focus to <body>.
// When there is no equivalent, `fallback(old)` (asked before the rebuild) lists what to focus instead, in order:
// selectors inside the container, or elements.
function rerender(el, html, attrs, fallback) {
  const a = el.contains(document.activeElement) ? document.activeElement : null;
  const want = a ? attrs.filter(k => a.hasAttribute(k)).map(k => [k, a.getAttribute(k)]) : [];
  const instead = a && fallback ? fallback(a) : [];
  el.innerHTML = html;
  if (!a) return;
  const same = want.length ? el.querySelector(want.map(([k, v]) => `[${k}="${CSS.escape(v)}"]`).join('')) : null;
  (same || instead.map(s => typeof s === 'string' ? el.querySelector(s) : s).find(x => x?.isConnected))?.focus({ preventScroll: true });
}

function autosize(el) {
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = Math.min(Math.max(el.scrollHeight + 2, NOTE_HEIGHT.min), NOTE_HEIGHT.max) + 'px';
}

/* ---------- code and markdown ---------- */

function splitHighlighted(html) {
  const lines = [], stack = [];
  let cur = '';
  const re = /(<span[^>]*>)|(<\/span>)|(\n)|([^<\n]+)|(<)/g;
  let m;
  while ((m = re.exec(html))) {
    if (m[1]) { stack.push(m[1]); cur += m[1]; }
    else if (m[2]) { stack.pop(); cur += m[2]; }
    else if (m[3]) { cur += '</span>'.repeat(stack.length); lines.push(cur); cur = stack.join(''); }
    else cur += m[0];
  }
  lines.push(cur);
  return lines;
}

const hlCache = {};
function highlightedLines(path) {
  if (hlCache[path]) return hlCache[path];
  const f = D.files[path];
  let out = null;
  try {
    if (window.hljs && f.lang && hljs.getLanguage(f.lang)) {
      out = splitHighlighted(hljs.highlight(f.lines.join('\n'), { language: f.lang, ignoreIllegals: true }).value);
    }
  } catch (e) { out = null; }
  if (!out || out.length !== f.lines.length) out = f.lines.map(esc);
  return (hlCache[path] = out);
}

function markdown(src) {
  if (!src) return '';
  if (window.marked && window.DOMPurify) {
    try { return DOMPurify.sanitize(marked.parse(src, { gfm: true })); } catch (e) { /* fall through to raw text */ }
  }
  return `<pre class="raw">${esc(src)}</pre>`;
}

/* ---------- state, saving and sending ---------- */

let T = { updated: null, findings: {} };   // the triage: one record per finding, or per thread of a diff, by id
let HANDOFF = null;

function setSaved(text, warn = false) {
  const el = document.getElementById('saved');
  if (el.textContent === text && el.classList.contains('warn') === warn) return;  // a live region: same text, say nothing
  el.textContent = text;
  el.classList.toggle('warn', warn);
}

const SS = () => HANDOFF?.send;
const sendBusy = () => SS()?.status === 'sending';

/* ---------- chat with Claude ---------- */

let CHAT = { threads: {} };
let chatTimer = null;
let lastChatSig = '';

const prettyModel = id => {
  const m = /claude-([a-z]+)-(\d+)-(\d+)/.exec(id || '');
  return m ? `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}.${m[3]}` : (id || '');
};
const modelLabel = id => SETTINGS.models.find(o => o.id === id)?.label || id || 'Your Claude Code default';

const chatHidden = () => document.body.classList.contains('chat-off');

function setChatHidden(hidden) {
  document.body.classList.toggle('chat-off', hidden);
  try { localStorage.setItem(CHAT_HIDDEN_KEY, hidden ? '1' : ''); } catch (e) { /* private mode: the choice lasts until reload */ }
  renderChatToggle();
}

// The chat as this browser last left it.
function restoreChatHidden() {
  let hidden = false;
  try { hidden = localStorage.getItem(CHAT_HIDDEN_KEY) === '1'; } catch (e) { /* private mode: start with the chat shown */ }
  setChatHidden(hidden);
}

function renderChatToggle() {
  const btn = document.getElementById('chat-show');
  btn.hidden = !chatHidden();
  const busy = Object.values(CHAT.threads || {}).some(t => t.pending);
  btn.innerHTML = `${busy ? '<span class="pulse" role="img" aria-label="Claude is answering" title="Claude is answering"></span>' : '💬'} Show chat`;
}

function messageHtml(m) {
  if (m.role === 'user') return `<div class="msg user">${esc(m.text)}</div>`;
  // A line the page added: a re-review moved the code on since this chat started (rereview.py).
  if (m.role === 'system') return `<p class="msg system">${esc(m.text)}</p>`;
  const spend = typeof m.cost === 'number' ? ` · $${m.cost.toFixed(2)}`
    : m.context_tokens ? ` · read ${Math.round(m.context_tokens / 1000)}k tokens of context` : '';
  const cost = (m.model ? ` · ${esc(prettyModel(m.model))}` : '') + spend;
  const steps = m.steps?.length ? `<details class="steps"><summary>${m.steps.length} step${m.steps.length > 1 ? 's' : ''}${cost}</summary>${m.steps.map(esc).join('<br>')}</details>`
    : cost ? `<div class="steps">${cost.slice(3)}</div>` : '';
  return `<div class="msg claude${m.stopped ? ' stopped' : m.error ? ' error' : ''}"><div class="who">Claude</div>${markdown(m.text)}${steps}</div>`;
}

// Thread `id`'s messages, with the row of a reply still running; `hint` stands in for an empty chat. False when only
// that row changed (its clock or its word), so the page has nothing else to redraw.
function renderMessages(id, hint) {
  const box = document.getElementById('msgs');
  const th = CHAT.threads?.[id];
  const msgs = th?.messages || [];
  const sig = `${id}:${msgs.length}:${!!th?.pending}`;
  const secs = th?.pending ? Math.max(0, Math.round(Date.now() / 1000 - th.pending.started)) : 0;
  const pendingWord = th?.pending ? `Claude: ${th.pending.status || 'Thinking'}…` : '';
  document.getElementById('chatsend').disabled = !!th?.pending;
  // While waiting, only the seconds tick. They stay out of the status region so a screen reader does not re-read it.
  if (sig === lastChatSig && th?.pending) {
    const word = box.querySelector('.pending [role="status"]'), clock = box.querySelector('.pending .secs');
    if (word && clock) {
      if (word.textContent !== pendingWord) word.textContent = pendingWord;
      clock.firstChild.nodeValue = `${secs}s`;
      return false;
    }
  }
  let html = msgs.length ? msgs.map(messageHtml).join('') : hint;
  if (th?.pending) html += `<div class="pending"><span class="pulse"></span><span><span role="status">${esc(pendingWord)}</span> <span class="secs" aria-hidden="true">${secs}s</span></span></div>`;
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.innerHTML = html;
  box.querySelectorAll('.msg.claude pre code').forEach(c => {
    const btn = useButton(c);
    if (btn) {
      btn.dataset.text = c.textContent;
      c.closest('pre').after(btn);
    } else if (window.hljs) {
      try { hljs.highlightElement(c); } catch (e) { /* leave unhighlighted */ }
    }
  });
  if (sig !== lastChatSig || atBottom) box.scrollTop = box.scrollHeight;
  lastChatSig = sig;
  return true;
}

// The chat as the server has it, asked again every second while Claude answers.
async function loadChat() {
  if (SERVED) {
    try {
      const r = await fetch('/api/chat/' + encodeURIComponent(D.page), { cache: 'no-store' });
      if (r.ok) { CHAT = await r.json(); CHAT.threads ??= {}; }
    } catch (e) { /* server off: keep the last known chat */ }
  }
  renderChat();
  renderChatToggle();
  chatLoaded();
  clearTimeout(chatTimer);
  if (Object.values(CHAT.threads || {}).some(t => t.pending)) chatTimer = setTimeout(loadChat, 1000);
}

function chatError(text) {
  const box = document.getElementById('msgs');
  box.insertAdjacentHTML('beforeend', `<div class="msg claude error"><div class="who">Not sent</div>${esc(text)}</div>`);
  box.scrollTop = box.scrollHeight;
  announce(`Not sent: ${text}`);
}

// Sends a message to thread `id` and shows the thread that comes back, or says why it did not go. Returns the server's
// answer, or null when there was none.
async function postChat(id, text) {
  let r = null;
  try {
    r = await fetch(`/api/chat/${encodeURIComponent(D.page)}/${encodeURIComponent(id)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Finding-Viewer': '1' }, body: JSON.stringify({ message: text }),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) {
      chatError(body.error || 'The viewer server refused the message and gave no reason. Run /findings to restart it, then send again.');
      return r;
    }
    const input = document.getElementById('chatin');
    input.value = '';
    input.style.height = 'auto';
    CHAT.threads ??= {};
    CHAT.threads[id] = body.thread;
    loadChat();
  } catch (e) {
    chatError('The viewer server is off. Run /findings to restart it.');
  }
  return r;
}

/* ---------- chat settings and quick buttons ---------- */

let SETTINGS = { settings: { model: '', context: 'finding', shortcuts: true }, models: [], buttons: null };
const shortcutsOn = () => SETTINGS.settings.shortcuts !== false;

// The chat's buttons name their key only while single-key shortcuts are on.
function chatKeyTitles() {
  const on = shortcutsOn();
  document.getElementById('chat-show').title = on ? 'Show the chat with Claude (h)' : 'Show the chat with Claude';
  document.getElementById('chat-hide').title = on ? 'Hide the chat (h)' : 'Hide the chat';
}

function showQuick(list) {
  document.getElementById('quick').innerHTML = list.map(b => `<button type="button" data-q="${esc(b.prompt)}">${esc(b.label)}</button>`).join('');
}

function renderSettings() {
  const s = SETTINGS.settings;
  const known = SETTINGS.models.some(o => o.id === s.model);
  const sel = document.getElementById('set-model');
  sel.innerHTML = SETTINGS.models.map(o => `<option value="${esc(o.id)}">${esc(o.label)}</option>`).join('') +
    '<option value="__custom">Other model id…</option>';
  sel.value = known ? s.model : '__custom';
  const custom = document.getElementById('set-custom');
  custom.hidden = known;
  if (!known) custom.value = s.model;
  document.querySelectorAll('input[name="set-ctx"]').forEach(r => { r.checked = r.value === s.context; });
  const keys = document.getElementById('set-keys');  // only the review page has this box
  if (keys) keys.checked = shortcutsOn();
  const rs = CHAT.review_session;
  const fork = document.getElementById('fork-avail');
  fork.className = 'hint' + (rs?.available ? '' : ' warn');
  fork.textContent = forkText(rs);
  renderChatSub();
}

async function fetchSettings() {
  try {
    const r = await fetch('/api/settings', { cache: 'no-store' });
    if (r.ok) SETTINGS = await r.json();
  } catch (e) { /* keep defaults */ }
}

async function saveSettings() {
  const sel = document.getElementById('set-model');
  const custom = document.getElementById('set-custom');
  const model = sel.value === '__custom' ? custom.value.trim() : sel.value;
  const context = document.querySelector('input[name="set-ctx"]:checked')?.value || 'finding';
  const shortcuts = document.getElementById('set-keys')?.checked ?? shortcutsOn();
  const out = document.getElementById('set-saved');
  if (sel.value === '__custom' && !model) { out.textContent = 'Type a model id.'; return; }
  try {
    const r = await fetch('/api/settings', {
      method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Finding-Viewer': '1' }, body: JSON.stringify({ model, context, shortcuts }),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) { out.textContent = body.error || SETTINGS_REFUSED; out.className = 'hint warn'; return; }
    SETTINGS = { ...SETTINGS, ...body, buttons: SETTINGS.buttons };
    out.textContent = 'Saved for all review pages.';
    out.className = 'hint';
    settingsSaved();
  } catch (e) {
    out.textContent = 'Viewer server is off. Run /findings to restart it.';
    out.className = 'hint warn';
  }
}

function toggleSettings(open) {
  document.getElementById('settings').hidden = !open;
  document.getElementById('gear').classList.toggle('on', open);
  if (open) renderSettings();
}

// The listeners of the chat and its settings panel: each page calls this once.
function wireChat() {
  const on = (id, type, fn) => document.getElementById(id).addEventListener(type, fn);
  on('chatform', 'submit', e => {
    e.preventDefault();
    sendChat(document.getElementById('chatin').value);
  });
  on('chatin', 'input', e => {
    e.target.style.height = 'auto';
    e.target.style.height = e.target.scrollHeight + 2 + 'px';
  });
  on('quick', 'click', e => {
    const b = e.target.closest('button[data-q]');
    if (b) sendChat(b.dataset.q);
  });
  on('chat-hide', 'click', () => setChatHidden(true));
  on('chat-show', 'click', () => setChatHidden(false));
  on('gear', 'click', () => toggleSettings(document.getElementById('settings').hidden));
  on('set-done', 'click', () => toggleSettings(false));
  on('settings', 'change', e => {
    if (e.target.id === 'set-model') {
      const custom = document.getElementById('set-custom');
      custom.hidden = e.target.value !== '__custom';
      if (!custom.hidden) { custom.focus(); return; }
    }
    saveSettings();
  });
}
