'use strict';
// What both pages do. Each case runs against the review page and the diff review; where they differ, the table says so.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load, HOSTILE } = require('./harness');

const thread = { user: true, status: null, note: '', mode: 'note', title: 'app.py:6 · x = 3', severity: 'finding',
  body: '', locations: [{ path: 'app.py', start: 6, end: 6 }], created: '2026-01-01T00:00:00Z' };
const PAGES = {
  viewer: {
    id: 'C1', file: 'src/app/billing.py', key: 'finding-viewer:web-viewer', quick: 'finding', decisions: {},
    contexts: ['finding only', 'will fork the review session', 'forked from the review session'],
    hint: /^Ask anything about C1/, chatOff: /Reopen this review with \/findings\./, usenote: ['Use as my note'],
    saved: 'Saved · Claude gets it with your next message',
    unsaved: {
      404: /no longer has this review\. Your triage is kept in this browser; use Copy triage/,
      500: 'Not saved to disk: disk full. Your triage is kept in this browser.',
      off: /did not answer\. Your triage .* run \/findings to restart the server\./,
    },
    sendButton: 'Send fixes to session',
    sendNothing: 'The viewer server did not answer, so nothing was sent. '
      + 'Type any prompt in the review session and it gets the triage.',
    // Sent without a change first: the methods, in order.
    firstMessage: ['POST'],
    autosize: [[10, '60px'], [500, '502px']],
    change: p => p.fire('#tri-controls [data-tri="skip"]'),
    fix: p => p.fire('#tri-controls [data-tri="fix"]'),
    // Sending needs fix mode, which a page with no PR is in.
    sendOpts: { data: d => { d.pr = null; } },
  },
  diff: {
    id: 't1', file: 'app.py', key: 'finding-viewer:web-diff', quick: 'diff',
    decisions: { updated: '2026-01-01T00:00:00Z', findings: { t1: thread } },
    contexts: ['the selected lines only', 'will fork the session that wrote the code',
      'forked from the session that wrote the code'],
    hint: /^Ask about these lines/, chatOff: /Reopen this diff with \/findings diff\./,
    usenote: ['Use as change request', 'Use as my note'],
    saved: 'Saved · Claude gets your change requests with your next message',
    unsaved: {
      404: /no longer has this review\. Your threads are kept in this browser\./,
      500: 'Not saved to disk: disk full. Your threads are kept in this browser.',
      off: /did not answer\. Your threads .* run \/findings to restart it\./,
    },
    sendButton: 'Send changes to session',
    sendNothing: 'The viewer server did not answer, so nothing was sent. '
      + 'Type any prompt in the session and it gets your change requests.',
    firstMessage: ['PUT', 'POST'],
    autosize: [[10, '12px'], [500, '200px']],
    change: p => p.fire('#thread [data-act="skip"]'),
    fix: p => p.fire('#thread [data-act="fix"]'),
    sendOpts: {},
  },
};

// Answers `reply` (or what it returns) to requests of this method under this path.
const on = (method, prefix, reply) => (m, url) => {
  if (m === method && url.startsWith(prefix)) return typeof reply === 'function' ? reply() : reply;
};
// The page on its current finding or thread; `opts.answer` comes before the page's own saved triage.
function open(name, opts = {}) {
  const saved = on('GET', '/api/decisions/', { body: PAGES[name].decisions });
  const answer = (m, url, body) => opts.answer?.(m, url, body) ?? saved(m, url);
  return load(name, { hash: name === 'diff' ? '#t1' : '', ...opts, answer });
}
const chatOf = (id, th, extra) => on('GET', '/api/chat/', () => ({ body: { threads: { [id]: th }, ...extra } }));
const submit = async (p, text) => {
  p.$('#chatin').value = text;
  await p.fire('#chatform', 'submit');
};
const said = async p => {
  await p.tick(100);
  return p.text('#announce');
};
const off = () => { throw new TypeError('fetch failed'); };
const writes = p => p.calls.filter(c => c.method !== 'GET').map(c => c.method);

for (const [name, P] of Object.entries(PAGES)) {
  const q = JSON.stringify;

  test(`${name}: esc`, async () => {
    const p = await open(name);
    for (const [input, out] of [
      [`<a href="x" t='y'>&`, '&lt;a href=&quot;x&quot; t=&#39;y&#39;&gt;&amp;'],
      [null, ''], [undefined, ''], [0, '0'], ['&amp;', '&amp;amp;'],
    ]) assert.equal(p.run(`esc(${q(input) ?? 'undefined'})`), out);
  });

  test(`${name}: markdown goes through marked (gfm) and DOMPurify, else it is escaped text`, async () => {
    const p = await open(name);
    assert.equal(p.run(`markdown('a <img src=x>')`), '<div class="sanitized"><p>a </p></div>');
    assert.equal(p.run(`markdown('')`), '');
    p.run(`var options; marked.parse = (src, o) => { options = o; return src; }; markdown('x')`);
    assert.deepEqual(p.json('options'), { gfm: true });
    p.run(`marked.parse = () => { throw new Error('bad'); }`);
    assert.equal(p.run(`markdown('<b>')`), '<pre class="raw">&lt;b&gt;</pre>');
    for (const lib of ['marked', 'DOMPurify']) {
      const bare = await open(name);
      bare.run(`delete window.${lib}`);
      assert.equal(bare.run(`markdown('<img>')`), '<pre class="raw">&lt;img&gt;</pre>', `without ${lib}`);
    }
  });

  test(`${name}: splitHighlighted closes and reopens spans at each line`, async () => {
    const p = await open(name);
    for (const [html, lines] of [
      ['a\nb', ['a', 'b']], ['', ['']], ['a\n', ['a', '']], ['x < y', ['x < y']],
      ['<span class="s">"a\nb"</span> c', ['<span class="s">"a</span>', '<span class="s">b"</span> c']],
      ['<span a><span b>1\n2</span>\n3</span>',
        ['<span a><span b>1</span></span>', '<span a><span b>2</span></span>', '<span a>3</span>']],
    ]) assert.deepEqual(p.json(`splitHighlighted(${q(html)})`), lines, html);
  });

  test(`${name}: highlightedLines highlights when it can and escapes when it cannot`, async () => {
    const data = d => { d.files[P.file].lines = ['<a>', 'b']; };
    const run = async (opts, before = '') => {
      const p = await open(name, { data, ...opts });
      // The first render may have cached the file already.
      p.run(`delete hlCache[${q(P.file)}]; ${before}`);
      return p.json(`highlightedLines(${q(P.file)})`);
    };
    assert.deepEqual(await run({}), ['<span class="h">&lt;a&gt;</span>', '<span class="h">b</span>']);
    for (const [why, opts, before] of [
      ['no hljs', { libs: false }],
      ['unknown language', {}, `D.files[${q(P.file)}].lang = 'x'`],
      ['line count differs', {}, `hljs.highlight = () => ({ value: 'one' })`],
      ['hljs throws', {}, `hljs.highlight = () => { throw 1; }`],
    ]) assert.deepEqual(await run(opts, before), ['&lt;a&gt;', 'b'], why);
    const p = await open(name);
    assert.ok(p.run(`highlightedLines(${q(P.file)}) === highlightedLines(${q(P.file)})`), 'cached');
    p.run(`var asked, used; D.files[${q(P.file)}].lang = 'rust'; delete hlCache[${q(P.file)}];
      hljs.getLanguage = l => { asked = l; return true; };
      hljs.highlight = (code, o) => { used = o; return { value: code }; };
      highlightedLines(${q(P.file)})`);
    assert.equal(p.run('asked'), 'rust', "the file's own language");
    assert.deepEqual(p.json('used'), { language: 'rust', ignoreIllegals: true });
  });

  test(`${name}: model names`, async () => {
    const p = await open(name);
    for (const [id, out] of [
      ['claude-opus-4-1', 'Opus 4.1'], ['claude-sonnet-4-5-20250929', 'Sonnet 4.5'],
      ['other', 'other'], ['', ''], [null, ''],
    ]) assert.equal(p.run(`prettyModel(${q(id)})`), out);
    p.run(`SETTINGS.models = [{ id: 'm1', label: 'Model one' }, { id: '', label: 'Default' }]`);
    for (const [id, out] of [['m1', 'Model one'], ['m2', 'm2'], ['', 'Default']]) {
      assert.equal(p.run(`modelLabel(${q(id)})`), out);
    }
    p.run(`SETTINGS.models = []`);
    assert.equal(p.run(`modelLabel('')`), 'Your Claude Code default');
  });

  test(`${name}: announce clears, then speaks the last message 100 ms after it`, async () => {
    const p = await open(name);
    await p.tick(100);
    p.run(`announce('one')`);
    await p.tick(50);
    p.run(`announce('two')`);
    assert.equal(p.text('#announce'), '');
    await p.tick(99);
    assert.equal(p.text('#announce'), '', 'the first message must not be spoken when its time comes');
    await p.tick(1);
    assert.equal(p.text('#announce'), 'two');
  });

  test(`${name}: rerender keeps focus on the element with the same attributes`, async () => {
    const p = await open(name);
    const odd = `x"y\\z`;
    const button = (a, b) => `<button data-a="${a}" data-b="${b}">${b}</button>`;
    const html = button('x&quot;y\\z', '1') + button('x&quot;y\\z', '2');
    p.run(`var box = document.createElement('div'); document.body.append(box); box.innerHTML = ${q(html)};
      box.querySelectorAll('button')[1].focus(); rerender(box, ${q(html)}, ['data-a', 'data-b']);`);
    assert.equal(p.run('document.activeElement.dataset.a'), odd, 'a value that needs CSS.escape');
    assert.equal(p.run('document.activeElement.textContent'), '2', 'both attributes have to match');
    assert.ok(p.run('box.contains(document.activeElement)'));
    p.run(`document.body.focus(); rerender(box, ${q(html)}, ['data-a', 'data-b'])`);
    assert.ok(p.run('document.activeElement === document.body'), 'focus that was outside stays outside');
  });

  test(`${name}: autosize keeps the text box within the page's limits`, async () => {
    const p = await open(name);
    for (const [content, height] of P.autosize) {
      p.run(`var el = document.createElement('textarea'); el.scrollHeight = ${content}; autosize(el)`);
      assert.equal(p.run('el.style.height'), height, `content ${content}`);
    }
  });

  test(`${name}: the chat shows each kind of message`, async () => {
    assert.match((await open(name)).text('#msgs .hint'), P.hint, 'an empty chat says what to ask');
    const messages = [
      { role: 'user', text: 'q <b>' },
      { role: 'system', text: 's <i>' },
      { role: 'claude', text: 'answer', model: 'claude-opus-4-1', cost: 0.5, steps: ['Read <x>', 'Grep'] },
      { role: 'claude', text: 'Error: boom', error: true, context_tokens: 12345 },
      { role: 'claude', text: 'x', stopped: true, error: true },
      { role: 'claude', text: '```change\nrename it\n```\n```comment\nsay this\n```', steps: ['one'] },
      { role: 'claude', text: '```python\nx = 1\n```' },
    ];
    const p = await open(name, { answer: chatOf(P.id, { messages }) });
    assert.equal(p.text('#chat-title'), `Discuss ${P.id} with Claude`);
    assert.equal(p.text('#msgs .msg.user'), 'q <b>');
    assert.equal(p.text('#msgs .msg.system'), 's <i>');
    const claude = p.$$('#msgs .msg.claude');
    assert.deepEqual(claude.map(e => e.className),
      ['msg claude', 'msg claude error', 'msg claude stopped', 'msg claude', 'msg claude']);
    assert.equal(claude[0].querySelector('summary').textContent, '2 steps · Opus 4.1 · $0.50');
    assert.match(claude[0].querySelector('details').textContent, /Read <x>Grep/);
    assert.equal(claude[1].querySelector('.steps').textContent, 'read 12k tokens of context');
    assert.equal(claude[3].querySelector('summary').textContent, '1 step');
    // The diff review offers both kinds of block, the review page only a comment.
    assert.deepEqual(p.$$('#msgs .usenote').map(b => b.textContent), P.usenote);
    assert.ok(p.$('#msgs code.language-python').classList.contains('hljs'), 'code is highlighted');
    assert.equal(p.$('#msgs code.language-comment').classList.contains('hljs'), false);
    assert.equal(p.$('#chatsend').disabled, false);
  });

  test(`${name}: a pending reply is polled every second`, async () => {
    let th = { pending: { started: 0, status: '<b>x' }, messages: [] };
    const p = await open(name, { answer: (m, url) => chatOf(P.id, th)(m, url) });
    assert.match(p.text('#msgs .pending'), /^Claude: <b>x… \d+s$/, 'the status is text, not markup');
    assert.equal(p.$('#chatsend').disabled, true);
    const row = p.$('#msgs .pending');
    const polls = () => p.sent('GET', '/api/chat/').length;
    const before = polls();
    p.run('Date.now = () => 1000000');
    th = { pending: { started: 995 }, messages: [] };
    await p.tick(1000);
    assert.equal(polls(), before + 1);
    assert.equal(p.text('#msgs .pending'), 'Claude: Thinking… 5s');
    assert.ok(p.$('#msgs .pending') === row, 'the row is updated in place');
    p.run('Date.now = () => 1003000');
    await p.tick(1000);
    assert.equal(p.text('#msgs .pending'), 'Claude: Thinking… 8s');
    const spoken = p.text('#announce');
    th = { messages: [{ role: 'claude', text: 'done' }] };
    await p.tick(1000);
    assert.ok(!p.$('#msgs .pending'));
    assert.equal(p.$('#chatsend').disabled, false);
    // Only the review page says that the reply came.
    assert.equal(await said(p), name === 'viewer' ? 'Claude answered about C1.' : spoken);
    await p.tick(3000);
    assert.equal(polls(), before + 3, 'no poll once nothing is pending');
  });

  test(`${name}: sending a chat message`, async () => {
    const reply = { body: { thread: { messages: [{ role: 'user', text: 'hi' }] } } };
    let sent = false;
    const stored = chatOf(P.id, { messages: [{ role: 'user', text: 'hi' }] });
    const post = on('POST', '/api/chat/', reply);
    const p = await open(name, { answer: (m, url) => post(m, url) ?? (sent ? stored(m, url) : undefined) });
    await submit(p, '   ');
    assert.equal(p.sent('POST', '/api/chat/').length, 0, 'a blank message is not sent');
    sent = true;
    await submit(p, '  hi ');
    const [c] = p.sent('POST', '/api/chat/');
    assert.equal(c.url, `/api/chat/${p.json('D.page')}/${P.id}`);
    assert.deepEqual(c.body, { message: 'hi' });
    assert.deepEqual(c.headers, { 'Content-Type': 'application/json', 'X-Finding-Viewer': '1' });
    assert.equal(p.$('#chatin').value, '');
    assert.equal(p.text('#msgs .msg.user'), 'hi');
    for (const mod of ['metaKey', 'ctrlKey']) {
      p.$('#chatin').focus();
      p.$('#chatin').value = mod;
      await p.key('Enter', { [mod]: true });
      assert.equal(p.sent('POST', '/api/chat/').at(-1).body.message, mod, `${mod}+Enter sends`);
    }
  });

  test(`${name}: the triage is saved before a chat message goes`, async () => {
    const quiet = await open(name);
    await submit(quiet, 'hi');
    assert.deepEqual(writes(quiet), P.firstMessage, 'with nothing changed');
    const p = await open(name);
    await P.change(p);
    await submit(p, 'hi');
    assert.deepEqual(writes(p), ['PUT', 'POST'], 'with a change still pending');
  });

  test(`${name}: a message that is not sent says why and keeps the text`, async () => {
    for (const [reply, why] of [
      [{ status: 500, body: { error: 'no <claude>' } }, 'no <claude>'],
      [{ status: 500 }, 'The viewer server refused the message and gave no reason. '
        + 'Run /findings to restart it, then send again.'],
      [off, 'The viewer server is off. Run /findings to restart it.'],
    ]) {
      const p = await open(name, { answer: on('POST', '/api/chat/', reply) });
      await submit(p, 'keep me');
      assert.equal(p.text('#msgs .msg.error'), `Not sent${why}`);
      assert.equal(p.$('#chatin').value, 'keep me');
      assert.equal(await said(p), `Not sent: ${why}`);
    }
  });

  test(`${name}: opened as a file, there is no server`, async () => {
    const p = await open(name, { protocol: 'file:', storage: { [P.key]: JSON.stringify(P.decisions) } });
    await submit(p, 'hi');
    assert.equal(p.calls.length, 0);
    assert.match(p.text('#saved'), /^Opened as a file: .*stays? in this browser\./);
    assert.equal(p.$('#home').hidden, true);
    assert.equal(p.$('#send-fixes').hidden, true);
    // The diff review has no thread to chat about without a saved one.
    if (p.$('#chatsend').disabled) assert.match(p.text('#msgs'), P.chatOff);
  });

  test(`${name}: hiding the chat is remembered`, async () => {
    const p = await open(name);
    assert.equal(p.$('#chat-show').hidden, true);
    await p.fire('#chat-hide');
    assert.ok(p.doc.body.classList.contains('chat-off'));
    assert.equal(p.store.get('finding-viewer:chat-hidden'), '1');
    assert.equal(p.$('#chat-show').hidden, false);
    await p.fire('#chat-show');
    assert.equal(p.doc.body.classList.contains('chat-off'), false);
    assert.equal(p.store.get('finding-viewer:chat-hidden'), '');
    const busy = await open(name, {
      storage: { 'finding-viewer:chat-hidden': '1' },
      answer: chatOf(P.id, { pending: { started: 0 }, messages: [] }),
    });
    assert.ok(busy.doc.body.classList.contains('chat-off'));
    assert.ok(busy.$('#chat-show .pulse'), 'shows that Claude is answering');
  });

  test(`${name}: quick buttons come from the settings and send their prompt`, async () => {
    const body = { settings: { model: 'm1', context: 'fork', shortcuts: true }, models: [{ id: 'm1', label: 'One' }],
      buttons: { [P.quick]: [{ label: '<b>', prompt: 'say "x"' }] } };
    const p = await open(name, { answer: on('GET', '/api/settings', { body }) });
    assert.deepEqual(p.$$('#quick button').map(b => [b.textContent, b.dataset.q]), [['<b>', 'say "x"']]);
    await p.fire('#quick button');
    assert.deepEqual(p.sent('POST', '/api/chat/')[0].body, { message: 'say "x"' });
  });

  test(`${name}: the line under the chat title says the model and the context`, async () => {
    const [plain, willFork, forked] = P.contexts;
    for (const [context, available, th, want] of [
      ['finding', true, {}, plain],
      ['fork', false, {}, plain],
      ['fork', true, {}, willFork],
      ['finding', true, { mode: 'fork' }, forked],
      ['fork', true, { mode: 'finding' }, plain],
    ]) {
      const extra = { review_session: { available, id: 's' } };
      const p = await open(name, { answer: chatOf(P.id, { messages: [], ...th }, extra) });
      p.run(`SETTINGS.settings.context = '${context}'; renderChatSub()`);
      const line = p.text('#chat-sub');
      assert.ok(line.startsWith(`Default · ${want} · read-only.`), `${context} ${available}: ${line}`);
    }
  });

  test(`${name}: settings are saved from the panel`, async () => {
    let reply;
    const p = await open(name, { answer: on('PUT', '/api/settings', () => reply) });
    const change = sel => p.fire(sel, 'change');
    const pick = context => {
      for (const radio of p.$$('input[name="set-ctx"]')) radio.checked = radio.getAttribute('value') === context;
    };
    await p.fire('#gear');
    assert.equal(p.$('#settings').hidden, false);
    assert.equal(p.$('#set-model').value, '');
    p.$('#set-model').value = '__custom';
    await change('#set-model');
    assert.equal(p.$('#set-custom').hidden, false);
    assert.equal(p.sent('PUT', '/api/settings').length, 0, 'waits for the id');
    await change('#set-custom');
    assert.equal(p.text('#set-saved'), 'Type a model id.');
    p.$('#set-custom').value = ' claude-x ';
    reply = { body: { settings: { model: 'claude-x', context: 'fork', shortcuts: true }, models: [] } };
    pick('fork');
    await change('#set-custom');
    pick('finding');
    await change('#set-custom');
    assert.deepEqual(p.sent('PUT', '/api/settings').map(c => c.body), [
      { model: 'claude-x', context: 'fork', shortcuts: true },
      { model: 'claude-x', context: 'finding', shortcuts: true },
    ]);
    assert.equal(p.text('#set-saved'), 'Saved for all review pages.');
    assert.ok(p.text('#chat-sub').startsWith('claude-x · '));
    reply = { status: 400, body: { error: 'bad <id>' } };
    await change('#set-custom');
    assert.equal(p.text('#set-saved'), 'bad <id>');
    assert.equal(p.$('#set-saved').className, 'hint warn');
    await p.fire('#set-done');
    assert.equal(p.$('#settings').hidden, true);
  });

  test(`${name}: a change is kept in the browser at once and saved once, 400 ms later`, async () => {
    const p = await open(name);
    await P.change(p);
    assert.equal(p.text('#saved'), 'Saving…');
    assert.equal(JSON.parse(p.store.get(P.key)).findings[P.id].status, 'skip');
    await P.change(p);
    await P.change(p);
    await p.tick(399);
    assert.equal(p.sent('PUT', '/api/decisions/').length, 0);
    await p.tick(1);
    const puts = p.sent('PUT', '/api/decisions/');
    assert.equal(puts.length, 1);
    assert.equal(puts[0].url, `/api/decisions/${p.json('D.page')}`);
    assert.deepEqual(puts[0].headers, { 'Content-Type': 'application/json', 'X-Finding-Viewer': '1' });
    assert.equal(puts[0].body.findings[P.id].status, 'skip');
    assert.equal(p.text('#saved'), P.saved);
    assert.equal(p.$('#saved').classList.contains('warn'), false);
  });

  test(`${name}: a failed save warns until a later one succeeds`, async () => {
    for (const [kind, reply] of [[404, { status: 404 }], [500, { status: 500, body: { error: 'disk full' } }],
      ['off', off]]) {
      const p = await open(name, { answer: on('PUT', '/api/decisions/', reply) });
      await P.change(p);
      await p.tick(400);
      const want = P.unsaved[kind];
      if (typeof want === 'string') assert.equal(p.text('#saved'), want);
      else assert.match(p.text('#saved'), want);
      assert.ok(p.$('#saved').classList.contains('warn'), String(kind));
      p.answer = undefined;
      await P.change(p);
      await p.tick(400);
      assert.equal(p.text('#saved'), P.saved);
      assert.equal(p.$('#saved').classList.contains('warn'), false, 'the warning goes');
    }
  });

  test(`${name}: on load the newer of the browser copy and the server copy wins`, async () => {
    const finding = { ...thread, ...(name === 'viewer' ? { user: undefined } : {}) };
    const copy = (updated, status) => ({ updated, findings: { [P.id]: { ...finding, status } } });
    const older = copy('2026-01-01', 'skip');
    const newer = copy('2026-02-01', 'skip');
    const server = date => ({ body: copy(date, 'fix') });
    for (const [why, local, reply, want, pushed] of [
      ['browser newer', newer, server('2026-01-01'), 'skip', 1],
      ['server newer', older, server('2026-02-01'), 'fix', 0],
      ['only the server', null, server('2026-02-01'), 'fix', 0],
      ['only the browser', newer, { body: {} }, 'skip', 1],
      ['broken browser copy', '{nope', server('2026-02-01'), 'fix', 0],
      ['server off', older, off, 'skip', 1],
      ['a failed answer is not read', older, { status: 500, ...server('2026-02-01') }, 'skip', 1],
    ]) {
      const stored = typeof local === 'string' ? local : JSON.stringify(local);
      const p = await open(name, {
        storage: local ? { [P.key]: stored } : {},
        answer: on('GET', '/api/decisions/', reply),
      });
      assert.equal(p.json(`T.findings.${P.id}.status`), want, why);
      assert.equal(p.sent('PUT', '/api/decisions/').length, pushed, why);
    }
  });

  test(`${name}: the body of a failed chat, settings or hand-off answer is not used`, async () => {
    const chat = { threads: { [P.id]: { messages: [{ role: 'user', text: 'ghost' }] } } };
    const settings = { settings: { model: 'ghost' }, models: [],
      buttons: { [P.quick]: [{ label: 'ghost', prompt: 'ghost' }] } };
    const handoff = { version: 'v', send: { status: 'sent', version: 'v' } };
    const fails = [['chat/', chat], ['settings', settings], ['handoff/', handoff]]
      .map(([route, body]) => on('GET', `/api/${route}`, { status: 500, body }));
    const answer = (m, url) => fails.reduce((found, f) => found ?? f(m, url), undefined);
    const p = await open(name, { ...P.sendOpts, answer });
    await P.fix(p);
    await p.tick(400);
    assert.ok(!p.$('#msgs .msg.user'), 'chat');
    assert.ok(!p.text('#quick').includes('ghost'), 'quick buttons');
    assert.ok(!p.text('#chat-sub').includes('ghost'), 'model');
    assert.equal(p.text('#send-fixes'), P.sendButton, 'hand-off');
  });

  test(`${name}: sending the fixes to the session`, async () => {
    let send = null;
    const handoff = () => ({ body: { version: 'v1', session: { name: 'work' }, ...(send ? { send } : {}) } });
    const reply = { body: { status: 'sending', to: 'work', version: 'v1' } };
    const get = on('GET', '/api/handoff/', handoff);
    const post = on('POST', '/api/send-fixes/', () => {
      send = reply.body;  // the hand-off answers say the same from now on
      return reply;
    });
    const p = await open(name, { ...P.sendOpts, answer: (m, url) => get(m, url) ?? post(m, url) });
    const btn = p.$('#send-fixes');
    assert.equal(btn.hidden, true, 'nothing to fix yet');
    await P.fix(p);
    assert.equal(btn.hidden, false);
    assert.match(btn.title, /^Sends your (triage|change requests) to work now/);
    await Promise.all([p.fire(btn), p.fire(btn)]);
    assert.deepEqual(writes(p), ['PUT', 'POST'], 'the pending save goes first, and a double click sends once');
    assert.deepEqual(p.sent('POST', '/api/send-fixes/')[0].headers, { 'X-Finding-Viewer': '1' });
    assert.equal(btn.textContent, 'Sending…');
    assert.equal(btn.getAttribute('aria-disabled'), 'true');
    await p.fire(btn);
    assert.equal(p.sent('POST', '/api/send-fixes/').length, 1, 'one send at a time');
    send = { status: 'sent', to: 'work', version: 'v1' };
    await p.tick(1500);
    assert.equal(btn.textContent, '✓ Sent');
    assert.equal(btn.getAttribute('aria-disabled'), null);
    await p.fire(btn);
    assert.equal(p.sent('POST', '/api/send-fixes/').length, 1, 'already sent');
    assert.match(await said(p), /^Already sent\./);
    send = { ...send, version: 'v0' };  // the triage changed since that send
    p.doc.on.visibilitychange.forEach(f => f());
    await p.flush();
    assert.equal(btn.textContent, P.sendButton);
  });

  test(`${name}: a send that fails says why, and the next try clears it`, async () => {
    const failed = { status: 'failed', version: 'v1', error: 'worker <died>' };
    for (const [reply, why, state] of [
      [{ status: 409, body: { error: 'no <session>' } }, 'no <session>'],
      [off, P.sendNothing],
      [{ status: 500, body: failed }, 'worker <died>', failed],
    ]) {
      let send;
      const get = on('GET', '/api/handoff/', () => ({ body: { version: 'v1', ...(send ? { send } : {}) } }));
      const post = on('POST', '/api/send-fixes/', reply);
      const p = await open(name, { ...P.sendOpts, answer: (m, url) => get(m, url) ?? post(m, url) });
      await P.fix(p);
      await p.tick(500);
      const spoken = p.text('#announce');
      send = state;  // later hand-off answers repeat what the refusal carried
      await p.fire('#send-fixes');
      assert.equal(p.$('#send-why').hidden, false);
      assert.equal(p.text('#send-why'), why);
      assert.equal(p.$('#send-fixes').textContent, P.sendButton);
      // A send state that came back is announced by the review page only; a refusal by both.
      assert.equal(await said(p), state && name === 'diff' ? spoken : why);
      send = undefined;
      p.answer = (m, url) => get(m, url) ?? on('POST', '/api/send-fixes/', { body: {} })(m, url);
      await p.fire('#send-fixes');
      assert.equal(p.$('#send-why').hidden, true, `the error goes: ${why}`);
    }
  });

  test(`${name}: hostile review data, notes, chat, settings and server errors make no element or handler`,
    async () => {
    const H = HOSTILE;
    const messages = ['user', 'system', 'claude'].map(role => ({ role, text: H, steps: [H], cost: 1 }));
    const saved = name === 'diff' ? { t1: { ...thread, title: H, note: H } } : { C1: { status: 'post', note: H } };
    const failed = { status: 500, body: { error: H } };
    const answers = [
      on('GET', '/api/chat/', { body: { threads: { [P.id]: { messages } },
        review_session: { available: true, id: H } } }),
      on('POST', '/api/chat/', failed),
      on('GET', '/api/decisions/', { body: { updated: '2026', findings: saved } }),
      on('PUT', '/api/decisions/', failed),
      on('GET', '/api/handoff/', { body: { version: 'v', session: { name: H },
        send: { status: 'failed', version: 'v', error: H } } }),
      on('GET', '/api/settings', { body: { settings: { model: H, context: 'finding', shortcuts: true },
        models: [{ id: H, label: H }], buttons: { [P.quick]: [{ label: H, prompt: H }] } } }),
    ];
    const answer = (m, url) => answers.reduce((found, a) => found ?? a(m, url), undefined);
    for (const libs of [true, false]) {
      const p = await load(`${name}-hostile`, { libs, hash: name === 'diff' ? '#t1' : '', ...P.sendOpts, answer });
      await P.fix(p);
      await p.tick(400);
      await submit(p, H);
      await p.fire('#gear');
      assert.deepEqual(p.injected(), [], `libs: ${libs}`);
      assert.ok(p.text('#title').includes(H), 'the title is shown as text');
    }
  });
}
