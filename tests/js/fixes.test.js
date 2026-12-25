'use strict';
// Small faults of the pages, each pinned once fixed.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load } = require('./harness');

const chatOf = (id, messages) => (m, url) => url.startsWith('/api/chat/') && m === 'GET'
  ? { body: { threads: { [id]: { messages } } } } : undefined;
const settings = shortcuts => (m, url) => url === '/api/settings'
  ? { body: { settings: { model: '', context: 'finding', shortcuts },
    models: [{ id: '', label: 'Default' }] } } : undefined;
// The diff review with one thread, of a line the reader asked about.
async function diffThread(opts) {
  const p = await load('diff', opts);
  await p.fire('#difftable .ln[data-line="6"]');
  await p.fire('#selbar [data-act="ask"]');
  return p;
}

test('diff: a send refusal goes once another send has been made', async () => {
  for (const before of [null, { status: 'sent', version: 'v0' }]) {
    let send = before;
    const answer = (m, url) => {
      if (url.startsWith('/api/send-fixes/')) return { status: 409, body: { error: 'no session' } };
      if (url.startsWith('/api/handoff/')) return { body: { version: 'v1', ...(send ? { send } : {}) } };
    };
    const p = await diffThread({ answer });
    await p.fire('#thread [data-act="fix"]');
    await p.tick(400);
    await p.fire('#send-fixes');
    await p.tick(100);
    assert.equal(p.text('#send-why'), 'no session');
    assert.equal(p.$('#send-why').hidden, false);
    send = { status: 'sent', version: 'v1' };  // sent from another tab
    p.doc.on.visibilitychange.forEach(f => f());
    await p.flush();
    assert.equal(p.$('#send-why').hidden, true, JSON.stringify(before));
  }
});

test('review page: with no findings there is nothing to send', async () => {
  const p = await load('viewer', { data: d => { d.findings = []; } });
  assert.equal(p.$('#chatsend').disabled, true);
  assert.equal(p.$('#quick').hidden, true);
  p.$('#chatin').value = 'hi';
  await p.fire('#chatform', 'submit');
  assert.equal(p.sent('POST', '/api/chat/').length, 0);
  assert.ok(!p.$('#msgs .msg.error'), 'and nothing says the server is off');
});

test('diff: with single-key shortcuts off only Escape acts', async () => {
  const p = await load('diff', { answer: settings(false) });
  const shown = () => p.text('#file-card .path');
  await p.key(']');
  assert.equal(shown(), 'app.py');
  for (const key of ['h', 'c', '/']) await p.key(key);
  assert.equal(p.doc.body.classList.contains('chat-off'), false);
  assert.ok(p.doc.activeElement === p.doc.body);
  assert.equal(p.$('#chat-hide').title, 'Hide the chat');
  assert.equal(p.$('#filesearch').placeholder, 'Search files…');
  assert.equal(p.text('#pick-keys'), 'Esc clear');
  await p.fire('#difftable .ln[data-line="6"]');
  await p.key('Escape');
  assert.equal(p.$('#selbar').hidden, true);
});

test('diff: [ and ] typed with Option change the file, Option with an arrow and Cmd do not', async () => {
  const p = await load('diff');
  const shown = () => p.text('#file-card .path');
  await p.key(']', { altKey: true });
  assert.equal(shown(), 'gone.txt');
  await p.key('[', { metaKey: true });
  await p.key('ArrowLeft', { altKey: true });
  assert.equal(shown(), 'gone.txt');
  for (const key of ['h', 'c', '/']) await p.key(key, { altKey: true });
  assert.equal(p.doc.body.classList.contains('chat-off'), false, 'Alt with another character is the menus’');
  assert.ok(p.doc.activeElement === p.doc.body);
});

test('diff: the hints name their keys again when a save says shortcuts are on', async () => {
  const answer = (m, url) => url === '/api/settings' ? settings(m === 'PUT')(m, url) : undefined;
  const p = await load('diff', { answer });
  assert.equal(p.text('#pick-keys'), 'Esc clear');
  await p.fire('#set-model', 'change');
  assert.match(p.text('#pick-keys'), /^\[ \] change file · \/ search files · c chat · Esc clear$/);
});

test('diff: a server reason that ends in a period does not get a second one', async () => {
  for (const [error, said] of [['Disk full.', 'Disk full.'], ['Really?', 'Really?'], ['disk full', 'disk full.']]) {
    const answer = m => m === 'PUT' ? { status: 500, body: { error } } : undefined;
    const p = await diffThread({ answer });
    await p.tick(400);
    assert.equal(p.text('#saved'), `Not saved to disk: ${said} Your threads are kept in this browser.`);
  }
});

test('both pages: a model name the page does not know is text, not markup', async () => {
  const model = '<img src=x onerror=alert(1)>';
  const messages = [{ role: 'claude', text: 'a', model, steps: ['one'] }, { role: 'claude', text: 'b', model }];
  for (const p of [await load('viewer', { answer: chatOf('C1', messages) }),
    await diffThread({ answer: chatOf('t1', messages) })]) {
    assert.deepEqual(p.injected(), []);
    assert.equal(p.$('#msgs summary').textContent, `1 step · ${model}`);
  }
});

test('review page: in fix mode a draft goes under your note as a draft, not a comment draft', async () => {
  const messages = [{ role: 'claude', text: '```comment\nsay this\n```' }];
  for (const [pr, heading] of [[null, 'Draft'], [1, 'Comment draft']]) {
    const p = await load('viewer', { data: d => { d.pr = pr; }, answer: chatOf('C1', messages) });
    await p.type('#note', 'mine');
    await p.fire('#msgs .usenote');
    assert.equal(p.$('#note').value, `mine\n\n${heading}:\nsay this`);
  }
});

test('review page: with no findings the finding keys do nothing', async () => {
  for (const pr of [1, null]) {
    const p = await load('viewer', { data: d => { d.findings = []; d.pr = pr; } });
    for (const key of ['j', 'k', 'ArrowDown', 'ArrowUp', 'a', 'f', 'r', 'u', 'n', '[', ']']) await p.key(key);
    await p.tick(500);
    assert.equal(p.sent('PUT', '/api/decisions/').length, 0);
  }
});

test('review page: a send refusal goes once another send has been made, also one with the same status', async () => {
  let send = { status: 'sent', version: 'v0' };
  const answer = (m, url) => {
    if (url.startsWith('/api/send-fixes/')) return { status: 409, body: { error: 'no session' } };
    if (url.startsWith('/api/handoff/')) return { body: { version: 'v1', send } };
  };
  const p = await load('viewer', { data: d => { d.pr = null; }, answer });
  await p.fire('#tri-controls [data-tri="fix"]');
  await p.tick(400);
  await p.fire('#send-fixes');
  await p.tick(100);
  assert.equal(p.$('#send-why').hidden, false);
  send = { status: 'sent', version: 'v1' };  // sent from another tab
  p.doc.on.visibilitychange.forEach(f => f());
  await p.flush();
  assert.equal(p.$('#send-why').hidden, true);
});

test('review page: a location whose file was not found shows its line once in the list', async () => {
  for (const [raw, start, end] of [['src/gone.py:14', 14, 14], ['src/gone.py:3-5', 3, 5]]) {
    const p = await load('viewer', { data: d => { d.findings[0].locations = [{ raw, path: null, start, end, ambiguous: [] }]; } });
    assert.ok(p.$$('#list .item .l').some(e => e.textContent === raw), p.$$('#list .item .l').map(e => e.textContent).join(' | '));
  }
});
