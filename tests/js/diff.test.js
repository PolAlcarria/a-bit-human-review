'use strict';
// The diff review only: the file tree, selecting lines, threads and their status, and what is copied and sent.
// The page's files (see make_repo in tests/test_diff_review.py): app.py modified, gone.txt deleted, new.md added.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load } = require('./harness');

const open = opts => load('diff', opts);
const put = async p => {
  await p.tick(400);
  return p.sent('PUT', '/api/decisions/').at(-1).body;
};
const chat = threads => (m, url) => url.startsWith('/api/chat/') ? { body: { threads } } : undefined;
const line = (p, n, init) => p.fire(`#difftable .ln[data-line="${n}"]`, 'click', init);
const bar = p => p.$('#selbar').hidden ? null : p.text('#selbar .where');
const act = (p, where, what) => p.fire(`#${where} [data-act="${what}"]`);

test('the tree puts folders first, then files, by name without case', async () => {
  const p = await open();
  const paths = ['z.py', 'src/b.py', 'src/A.py', 'Docs/x.md', 'src/app/c.py', 'a.py'];
  assert.deepEqual(p.json(`treeOrder(buildTree(${JSON.stringify(paths)}))`),
    ['Docs/x.md', 'src/app/c.py', 'src/A.py', 'src/b.py', 'a.py', 'z.py']);
  assert.deepEqual(p.$$('#files .item.file').map(e => e.dataset.file), ['app.py', 'gone.txt', 'new.md']);
});

test('the list of files folds a chain of folders into one row, and searches by name', async () => {
  const data = d => {
    const file = d.files['app.py'];
    d.files = { 'src/app/one.py': file, 'src/app/two.py': file, 'top.py': file };
  };
  const p = await open({ data });
  const rows = () => p.$$('#files .item').map(e => e.dataset.file || e.dataset.dir + '/');
  assert.deepEqual(rows(), ['src/', 'src/app/one.py', 'src/app/two.py', 'top.py']);
  assert.equal(p.text('#files .item.dir .txt'), 'src/app');
  await p.fire('#files .item.dir');
  assert.deepEqual(rows(), ['src/', 'top.py']);
  await p.type('#filesearch', 'two app');
  assert.deepEqual(rows(), ['src/', 'src/app/two.py']);
  assert.equal(p.text('#files-h'), 'Files · 1 of 3');
});

test('[ and ] change the file shown', async () => {
  const p = await open();
  const shown = () => p.text('#file-card .path');
  for (const [key, want] of [['[', 'app.py'], [']', 'gone.txt'], [']', 'new.md'], [']', 'new.md'],
    ['[', 'gone.txt']]) {
    await p.key(key);
    assert.equal(shown(), want, key);
  }
  await p.key(']', { ctrlKey: true });
  assert.equal(shown(), 'gone.txt');
});

test('selecting lines: click, shift-click for a range, click again or Escape to clear', async () => {
  const p = await open();
  assert.equal(bar(p), null);
  await line(p, 7);
  assert.equal(bar(p), 'app.py · line 7');
  await line(p, 5, { shiftKey: true });
  assert.equal(bar(p), 'app.py · lines 5–7');
  assert.deepEqual(p.$$('#difftable tr.selrow').map(r => r.dataset.l), ['5', '6', '7']);
  await line(p, 7);
  await line(p, 7);
  assert.equal(bar(p), null);
  await line(p, 6);
  await p.key('Escape');
  assert.equal(bar(p), null);
});

test('asking about lines makes a thread; the same lines again reuse it', async () => {
  const p = await open();
  await line(p, 6);
  await line(p, 7, { shiftKey: true });
  await act(p, 'selbar', 'ask');
  let body = await put(p);
  const { created, ...rec } = body.findings.t1;
  assert.ok(!Number.isNaN(Date.parse(created)));
  assert.deepEqual(rec, { user: true, status: null, note: '', mode: 'note', title: 'app.py:6–7 · x = 3',
    severity: 'finding', body: '', anchor: null, locations: [{ path: 'app.py', start: 6, end: 7 }] });
  const { updated, findings, ...top } = body;
  assert.deepEqual(top, { page: 'web-diff', title: p.json('D.title'), subtitle: p.json('D.subtitle'),
    session_id: null, pr: null, repo_root: p.json('D.repo_root'), kind: 'diff', rereviews: 0 });
  assert.equal(p.doc.activeElement.id, 'chatin');
  assert.equal(bar(p), null);
  assert.equal(p.text('#chat-title'), 'Discuss t1 with Claude');
  for (const [a, b] of [[6, 7], [10, null]]) {
    await line(p, a);
    if (b) await line(p, b, { shiftKey: true });
    await act(p, 'selbar', 'change');
  }
  body = await put(p);
  assert.deepEqual(Object.keys(body.findings), ['t1', 't2']);
  assert.deepEqual([body.findings.t1.status, body.findings.t2.status], ['fix', 'fix']);
  assert.equal(p.doc.activeElement.id, 'note');
});

test('a thread’s status toggles, is filtered and counted, and its note is saved', async () => {
  const p = await open();
  await line(p, 6);
  await act(p, 'selbar', 'ask');
  await line(p, 10);
  await act(p, 'selbar', 'change');
  const threads = () => p.$$('#threads .item').map(e => e.dataset.th);
  assert.equal(p.text('#progress'), '2 threads1 to change0 resolved1 open');
  await act(p, 'thread', 'skip');
  assert.equal(p.text('#progress'), '2 threads0 to change1 resolved1 open');
  for (const [f, want] of [['open', ['t1']], ['skip', ['t2']], ['fix', []], ['all', ['t1', 't2']]]) {
    await p.fire(`#statusFilter [data-f="${f}"]`);
    assert.deepEqual(threads(), want, f);
  }
  await act(p, 'thread', 'skip');
  assert.equal((await put(p)).findings.t2.status, null);
  await act(p, 'thread', 'fix');
  await p.type('#note', 'rename <x>');
  assert.equal((await put(p)).findings.t2.note, 'rename <x>');
  await p.fire('#copy');
  const [head, ...groups] = p.copied[0].split('\n\n');
  assert.match(head, /^Diff review ".*"\s*\(.*\)$/);
  assert.deepEqual(groups,
    ['Changes requested:\n- t2 app.py:10\n    rename <x>', 'Open (questions):\n- t1 app.py:6']);
});

test('a thread is removed only while it has no chat', async () => {
  for (const [messages, left] of [[[], []], [[{ role: 'user', text: 'q' }], ['t1']]]) {
    const p = await open({ answer: chat({ t1: { messages } }) });
    await line(p, 6);
    await act(p, 'selbar', 'ask');
    await act(p, 'thread', 'remove');
    assert.deepEqual(Object.keys((await put(p)).findings), left);
  }
});

// That the thread is saved before its first message is in shared.test.js.
test('with no thread a chat message is refused', async () => {
  const p = await open();
  p.$('#chatin').value = 'why';
  await p.fire('#chatform', 'submit');
  assert.match(p.text('#msgs .msg.error'), /Select lines in the diff first/);
  assert.deepEqual(p.calls.filter(c => c.method !== 'GET'), []);
});

test('Claude’s wording becomes the change request, or a note', async () => {
  const messages = [{ role: 'claude', text: '```change\nrename it\n```\n```comment\nwhy\n```' }];
  const p = await open({ answer: chat({ t1: { messages } }) });
  await line(p, 6);
  await act(p, 'selbar', 'ask');
  const [change, comment] = p.$$('#msgs .usenote');
  await p.fire(comment);
  assert.deepEqual([(await put(p)).findings.t1.status, p.$('#note').value], [null, 'why']);
  await p.fire(change);
  await p.fire(change);
  const t = (await put(p)).findings.t1;
  assert.deepEqual([t.status, t.note], ['fix', 'why\n\nrename it\n\nrename it']);
});

test('a gap between hunks opens', async () => {
  const data = d => {
    const file = d.files['app.py'];
    file.lines = Array.from({ length: 100 }, (_, i) => `l${i + 1}`);
    file.hunks = [[50, 52]];
    file.removed_text = {};
  };
  const p = await open({ data });
  const shown = () => p.$$('#difftable tr[data-l]').length;
  assert.equal(shown(), 3);
  await p.fire('#difftable [data-gap="up"]');
  assert.equal(shown(), 23);
  await p.fire('#difftable [data-gap="all"]');
  assert.ok(shown() > 23);
});

test('only the server records the reader made are loaded', async () => {
  const mine = { user: true, locations: [{ path: 'app.py', start: 6, end: 6 }] };
  const body = { updated: '2026-01-01', findings: { t1: mine, C9: { status: 'fix' } } };
  const p = await open({ answer: (m, url) => url.startsWith('/api/decisions/') ? { body } : undefined });
  assert.deepEqual(p.json('Object.keys(T.findings)'), ['t1']);
});

test('saving the settings keeps the quick buttons', async () => {
  const settings = { model: '', context: 'finding', shortcuts: true };
  const buttons = { diff: [{ label: 'Mine', prompt: 'mine' }] };
  const p = await open({ answer: (m, url) => {
    if (url !== '/api/settings') return;
    return { body: m === 'GET' ? { settings, models: [], buttons } : { settings, models: [] } };
  } });
  await p.fire('#set-custom', 'change');
  p.$('#set-model').value = '__custom';
  p.$('#set-custom').value = 'm';
  await p.fire('#set-custom', 'change');
  assert.equal(p.text('#set-saved'), 'Saved for all review pages.');
  p.run('renderQuick()');
  assert.equal(p.text('#quick'), 'Mine');
});
