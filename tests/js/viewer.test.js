'use strict';
// The review page only: modes, triage and what is saved, anchors, filters, keys and drafting.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load, HOSTILE: H } = require('./harness');

// C1 (critical, line 42, in the diff), W1 (warning, lines 10-12, outside), S1 (no anchor), S2 (fixed by new commits).
const extra = [
  { id: 'S1', severity: 'suggestion', title: 'Name it', body: '', locations: [], meta: {} },
  { id: 'S2', severity: 'suggestion', title: 'Old', body: '', locations: [], meta: {},
    rereview: { status: 'fixed', at: 'abcdef123456', why: 'done' } },
];
// Answers `body` to GET requests under `/api/<route>/`.
const served = (route, body) => (m, url) => m === 'GET' && url.startsWith(`/api/${route}/`) ? { body } : undefined;
const saved = (findings, rest) => served('decisions', { updated: '2026-01-01', findings, ...rest });
const open = (opts = {}) => load('viewer', { ...opts, data: d => {
  d.findings.push(...structuredClone(extra));
  opts.data?.(d);
} });
const ids = p => p.$$('#list .item .fid').map(e => e.textContent);
const current = p => p.$('#list .item.sel .fid').textContent;
const put = async p => {
  await p.tick(400);
  return p.sent('PUT', '/api/decisions/').at(-1).body;
};
const tri = (p, what) => p.fire(`#tri-controls [data-tri="${what}"]`);
const progress = p => p.text('#progress');

test('the mode: no PR is fix, then your choice, then the page’s, then a Fix mark', async () => {
  for (const [pr, chosen, built, status, want] of [
    [null, 'post', 'post', null, 'Fix'],
    [1, 'fix', 'post', null, 'Fix'],
    [1, 'post', 'fix', 'fix', 'Post'],
    [1, undefined, 'fix', null, 'Fix'],
    [1, undefined, 'post', 'fix', 'Post'],
    [1, undefined, undefined, 'fix', 'Fix'],
    [1, undefined, undefined, 'post', 'Post'],
    [1, 'x', undefined, null, 'Post'],
  ]) {
    const data = d => { d.pr = pr; d.mode = built; };
    const p = await open({ data, answer: saved({ C1: { status } }, { mode: chosen }) });
    assert.equal(p.text('#mode-meta b'), `${want} mode`, JSON.stringify([pr, chosen, built, status]));
    assert.deepEqual(p.$$('#tri-controls [data-tri]').map(b => b.dataset.tri),
      [want === 'Fix' ? 'fix' : 'post', 'skip', 'next']);
    assert.equal(!!p.$('#mode-switch'), pr !== null);
  }
});

test('a status in the other mode’s word counts as undecided and is kept', async () => {
  const findings = { C1: { status: 'fix' }, W1: { status: 'skip' }, S2: { status: 'post' } };
  const p = await open({ answer: saved(findings, { mode: 'post' }) });
  assert.match(progress(p), /^1\/3 decided · 0 go to the PR · 1 stays here · 1 fixed in the new commits$/);
  assert.match(p.text('#tri-controls'), /Not decided yet/);
  await p.fire('#list .item[data-i="1"]');
  await tri(p, 'skip');
  assert.equal((await put(p)).findings.C1.status, 'fix');
});

test('counts and tallies follow the triage', async () => {
  const p = await open();
  await tri(p, 'post');
  assert.match(progress(p), /^1\/3 decided · 1 goes to the PR · 0 stay here/);
  assert.equal(p.text('#statusFilter'), 'All 4To decide 2Post 1Don\'t post 0');
  const q = await open({ data: d => { d.pr = null; } });
  await tri(q, 'fix');
  assert.match(progress(q), /^1\/3 decided · 1 to fix · 0 won't fix/);
  assert.equal(q.text('#statusFilter'), 'All 4To decide 2Fix 1Won\'t fix 0');
});

test('switching the mode moves the decisions and saves the choice', async () => {
  const p = await open({ answer: saved({ C1: { status: 'post' }, W1: { status: 'skip' } }) });
  await p.fire('#mode-switch');
  assert.equal(p.text('#mode-meta b'), 'Fix mode');
  const body = await put(p);
  assert.equal(body.mode, 'fix');
  assert.deepEqual([body.findings.C1.status, body.findings.W1.status, body.findings.S1.status], ['fix', 'skip', null]);
});

test('what is saved for the server', async () => {
  const p = await open();
  await tri(p, 'post');
  const body = await put(p);
  const { updated, findings, ...top } = body;
  assert.ok(!Number.isNaN(Date.parse(updated)));
  assert.deepEqual(top, { page: 'web-viewer', title: 'Code review · PR #4242', subtitle: 'acme/billing',
    session_id: null, pr: 4242, repo_root: p.json('D.repo_root'), rereviews: 0 });
  assert.deepEqual(findings.C1, { status: 'post', note: '', mode: 'note', title: 'Total is not rounded',
    severity: 'critical', body: 'Round before summing.',
    anchor: { path: 'src/app/billing.py', line: 42, in_diff: true } });
  assert.deepEqual(findings.W1.anchor, { path: 'src/app/billing.py', line: 10, in_diff: false });
  assert.equal(findings.S1.anchor, null);
});

test('a note, and whether it is your own comment', async () => {
  const p = await open();
  await p.type('#note', '  mine  ');
  assert.ok(p.$('#list .item.sel .note'));
  assert.equal(p.$('#note').getAttribute('aria-label'), 'Your note on this finding');
  await p.fire('#note-mode [data-mode="comment"]');
  assert.equal(p.$('#note').getAttribute('aria-label'), 'Your comment for the PR, posted as written');
  assert.ok(p.$('#list .item.sel .note.own'));
  const body = await put(p);
  assert.deepEqual([body.findings.C1.note, body.findings.C1.mode], ['  mine  ', 'comment']);
  await tri(p, 'skip');
  await p.fire('#copy');
  assert.match(p.copied[0],
    /- C1 Total is not rounded @ src\/app\/billing\.py:42\n  My comment \(post word for word\): mine/);
});

test('the copied triage groups findings by decision', async () => {
  const p = await open({ answer: saved({ C1: { status: 'post', note: 'a\nb' }, W1: { status: 'skip' } }) });
  await p.fire('#copy');
  assert.equal(p.copied[0], [
    'Triage of "Code review · PR #4242" (PR #4242)',
    'To post:\n- C1 Total is not rounded @ src/app/billing.py:42\n  Note: a\n  b',
    "Don't post:\n- W1 Loop re-reads the rate @ src/app/billing.py:10 (outside the diff)",
    'Undecided:\n- S1 Name it @ no anchor',
    'Fixed by the new commits, so not to post:\n- S2 Old (done)',
  ].join('\n\n'));
});

test('the line a comment goes on: clicked, moved with [ and ], and kept inside the file', async () => {
  const p = await open();
  const anchor = async () => (await put(p)).findings.C1.anchor;
  await p.fire('.ln[data-line="44"]');
  assert.deepEqual(await anchor(), { path: 'src/app/billing.py', line: 44, in_diff: true });
  assert.equal(p.$('tr.anchor .ln').textContent, '44');
  await p.key(']');
  await p.key(']');
  assert.deepEqual(await anchor(), { path: 'src/app/billing.py', line: 46, in_diff: false });
  assert.match(p.text('#tri-anchor'), /outside the diff/);
  await p.key('[');
  assert.equal((await anchor()).line, 45);
  await p.fire('.more[data-act="all"]');
  await p.fire('.ln[data-line="60"]');
  await p.key(']');
  assert.equal((await anchor()).line, 60);
  const q = await open({ data: d => { Object.assign(d.findings[0].locations[0], { start: 36, end: 40 }); } });
  await tri(q, 'post');
  assert.equal((await put(q)).findings.C1.anchor.line, 38, 'by default the first flagged line inside the diff');
});

test('while a re-review runs nothing is changed, and the lock is said', async () => {
  const rereview = { status: 'reviewing', commits: 2, started: 0 };
  const p = await open({ answer: served('activity', { running: [], ended: [], sessions: [], rereview }) });
  await p.key('a');
  await p.tick(500);
  assert.equal(p.sent('PUT', '/api/decisions/').length, 0);
  assert.match(p.text('#announce'), /^Locked while Claude reviews/);
  p.$('#chatin').value = 'x';
  await p.fire('#chatform', 'submit');
  assert.equal(p.sent('POST', '/api/chat/').length, 0);
  // A save that was already on its way gets the server's reason.
  const q = await open({ answer: m => m === 'PUT' ? { status: 423, body: { error: 'locked now' } } : undefined });
  await tri(q, 'post');
  await q.tick(400);
  assert.equal(q.text('#saved'), 'Not saved: locked now');
});

test('status and severity filters, with fixed findings only under All', async () => {
  const p = await open({ answer: saved({ C1: { status: 'post' }, W1: { status: 'skip' }, S2: { status: 'post' } }) });
  assert.deepEqual(ids(p), ['C1', 'W1', 'S1', 'S2']);
  for (const [status, want] of [['open', ['S1']], ['post', ['C1']], ['skip', ['W1']],
    ['all', ['C1', 'W1', 'S1', 'S2']]]) {
    await p.fire(`#statusFilter [data-status="${status}"]`);
    assert.deepEqual(ids(p), want, status);
    assert.deepEqual(p.json('visibleOrder().map(i => D.findings[i].id)'), want);
  }
  await p.fire('#filters [data-sev="warning"]');
  assert.deepEqual(ids(p), ['C1', 'S1', 'S2']);
  await p.fire('#filters [data-sev="warning"]');
  assert.deepEqual(ids(p), ['C1', 'W1', 'S1', 'S2']);
});

test('keys move between the findings shown and decide them', async () => {
  const p = await open();
  for (const [key, want] of [['j', 'W1'], ['ArrowDown', 'S1'], ['k', 'W1'], ['ArrowUp', 'C1'], ['k', 'C1']]) {
    await p.key(key);
    assert.equal(current(p), want, key);
  }
  await p.key('a');
  await p.key('f'); // not in post mode
  await p.key('n');
  assert.equal(current(p), 'W1');
  await p.key('r');
  const body = await put(p);
  assert.deepEqual([body.findings.C1.status, body.findings.W1.status], ['post', 'skip']);
  await p.fire('#filters [data-sev="suggestion"]');
  await p.key('j');
  await p.key('j');
  assert.equal(current(p), 'W1', 'j stops at the last one shown');
  await p.key('u');
  assert.equal((await put(p)).findings.W1.status, null, 'u clears');
  await tri(p, 'post');
  await tri(p, 'post');
  assert.equal((await put(p)).findings.W1.status, null, 'so does the same button again');
});

test('in fix mode f decides and a does not', async () => {
  const p = await open({ data: d => { d.pr = null; } });
  await p.key('a');
  await p.tick(400);
  assert.equal(p.sent('PUT', '/api/decisions/').length, 0);
  await p.key('f');
  assert.equal((await put(p)).findings.C1.status, 'fix');
});

test('keys leave typing, browser shortcuts and the drafts dialog alone', async () => {
  const p = await open();
  await p.key('j', { metaKey: true });
  await p.key('j', { ctrlKey: true });
  await p.key('ArrowDown', { altKey: true });
  await p.key('e');
  assert.equal(p.doc.activeElement.id, 'note');
  await p.key('j');
  assert.equal(current(p), 'C1');
  await p.key('Escape');
  assert.ok(p.doc.activeElement === p.doc.body, 'Escape leaves the note');
  p.$('#drafts').showModal();
  await p.key('j');
  assert.equal(current(p), 'C1');
  await p.key('Escape');
  assert.equal(p.$('#drafts').open, false);
  await p.key('c');
  assert.equal(p.doc.activeElement.id, 'chatin');
  p.doc.body.focus();
  await p.key('h');
  assert.ok(p.doc.body.classList.contains('chat-off'));
  await p.fire('#gear');
  await p.key('Escape');
  assert.equal(p.$('#settings').hidden, true);
});

test('with single-key shortcuts off only the arrows act', async () => {
  const body = { settings: { shortcuts: false }, models: [] };
  const p = await open({ answer: (m, url) => url === '/api/settings' ? { body } : undefined });
  await p.key('j');
  assert.equal(current(p), 'C1');
  await p.key('ArrowDown');
  assert.equal(current(p), 'W1');
  assert.equal(p.$$('#tri-controls kbd').length, 0);
});

test('drafting is offered in post mode, when the server can', async () => {
  const handoff = body => served('handoff', body);
  const drafted = [['drafting', 'Drafting…'], ['ready', 'Review drafts'], ['posting', 'Posting…'],
    ['posted', '✓ Posted'], ['failed', 'Draft comments']];
  for (const [h, pr, label] of [
    [{}, 1, null],
    [{ can_draft: true }, null, null],
    [{ can_draft: true }, 1, 'Draft comments'],
    ...drafted.map(([status, l]) => [{ can_draft: true, draft: { status, told: {} } }, 1, l]),
  ]) {
    const p = await open({ data: d => { d.pr = pr; }, answer: handoff(h) });
    assert.equal(p.$('#draft').hidden, label === null, JSON.stringify([h, pr]));
    if (label) assert.equal(p.text('#draft'), label);
  }
  const p = await open({ answer: handoff({ can_draft: true }) });
  await p.fire('#draft');
  assert.equal(p.$('#drafts').open, true);
  await p.fire('#drafts [data-act="draft"]');
  assert.deepEqual(p.sent('POST', '/api/draft/')[0].body, { context: 'fresh' });
});

test('a finished or failed chat reply is announced for the finding, a stopped one is not', async () => {
  for (const [last, say] of [
    [{ error: true }, 'Claude could not answer about C1.'],
    [{ stopped: true, error: true }, ''],
  ]) {
    let th = { pending: { started: 0 }, messages: [] };
    const answer = (m, url) => served('chat', { threads: { C1: th } })(m, url);
    const p = await open({ answer });
    await p.tick(200);
    th = { messages: [{ role: 'claude', text: 't', ...last }] };
    await p.tick(1100);
    assert.equal(p.text('#announce'), say);
  }
});

test('a draft used as your note goes under what you wrote', async () => {
  const messages = [{ role: 'claude', text: '```comment\nsay this\n```' }];
  const p = await open({ answer: served('chat', { threads: { C1: { messages } } }) });
  await p.type('#note', 'mine');
  await p.fire('#msgs .usenote');
  assert.equal(p.$('#note').value, 'mine\n\nComment draft:\nsay this');
});

test('rerender focuses the fallback when the focused element is gone', async () => {
  const p = await open();
  p.run(`var box = document.createElement('div'), gone = document.createElement('i'); document.body.append(box);
    box.innerHTML = '<b data-k="1">one</b><b data-k="2">two</b>';`);
  const rebuild = (fallback, html = '<b data-k="2">two</b>') => {
    p.run(`box.innerHTML = '<b data-k="1">one</b>'; box.querySelector('b').focus();
      rerender(box, ${JSON.stringify(html)}, ['data-k'], ${fallback})`);
    return p.run('document.activeElement.textContent');
  };
  assert.equal(rebuild(`() => ['[data-k="2"]']`), 'two', 'a selector');
  assert.equal(rebuild(`() => [gone, box]`, '<b data-k="3">three</b>'), 'three',
    'the first element still on the page');
  assert.equal(rebuild(`() => ['[data-k="2"]']`, '<b data-k="2">two</b><b data-k="1">same</b>'), 'same',
    'the equivalent comes first');
});

test('the server copy keeps the chosen line and what a re-review marked', async () => {
  const mark = { recheck: 'abc', anchor_reset: { path: 'src/app/billing.py', line: 9 } };
  const anchor = { path: 'src/app/billing.py', line: 44 };
  const p = await open({ answer: saved({ C1: { status: 'post', anchor, ...mark } }) });
  await p.fire('#list .item[data-i="1"]');
  await tri(p, 'skip');
  const { C1 } = (await put(p)).findings;
  assert.deepEqual(C1.anchor, { ...anchor, in_diff: true });
  assert.deepEqual([C1.recheck, C1.anchor_reset], [mark.recheck, mark.anchor_reset]);
});

test('after re-reviews the browser copy has a new key, and saving drops the older ones', async () => {
  const stale = JSON.stringify({ updated: '2030-01-01', findings: { C1: { status: 'skip' } } });
  const p = await open({
    data: d => { d.rereviewed = [{ from: 'a', to: 'b' }, { from: 'b', to: 'c' }]; },
    storage: { 'finding-viewer:web-viewer': stale, 'finding-viewer:web-viewer:1': stale },
  });
  assert.match(p.text('#tri-controls'), /Not decided yet/, 'an older copy is not read');
  await tri(p, 'post');
  assert.deepEqual([...p.store.keys()].filter(k => k.includes('web-viewer')), ['finding-viewer:web-viewer:2']);
});

test('hostile text in the drafts dialog makes no element or handler', async () => {
  const comment = { path: H, line: 1, finding: H, title: H, body: H, in_diff: false, level: '' };
  const review = { event: 'COMMENT', body: H, comments: [comment] };
  const draft = { status: 'ready', drafted_at: '2026-01-01', review };
  const body = { can_draft: true, draft, session: { name: H } };
  const p = await load('viewer-hostile', { answer: served('handoff', body) });
  await p.fire('#draft');
  assert.equal(p.$('#d-body').value, H);
  assert.deepEqual(p.injected(), []);
});
