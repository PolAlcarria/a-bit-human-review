"""What every route of triage.Handler answers: access checks, request bodies, the 423 of a re-review, and what each
route hands to the feature it calls (patched there, so no worker starts)."""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import contextlib
import itertools
import json
import os
import re
import threading
import time
import unittest
from unittest import mock

import rereview
import store
import triage
from test_server import WRITE_HEADERS, ServerTestCase, request, send

SETTINGS_ERROR = 'expected {"model": ..., "context": ...}'
ARCHIVE_ERROR = 'expected {"archived": true|false}'
FINDINGS_ERROR = 'expected {"findings": {...}}'
CHAT_ERROR = 'expected {"message": "..."}'
TOO_LARGE, NOT_FOUND = (413, {'error': 'body too large'}), (404, {'error': 'not found'})
UNKNOWN_PAGE = (404, {'error': 'unknown page'})
BUSY = 'Something still runs on this review (a draft, a post or a side chat). Delete it once that ends.'
# The policy of the review page, and (without the CDN) of the list page.
CSP = ("default-src 'none'; script-src 'nonce-{}'; style-src 'unsafe-inline' https://cdnjs.cloudflare.com; "
       "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
_n = itertools.count()
ANCHOR = {'path': 'src/app/billing.py', 'line': 42, 'side': 'RIGHT'}

# Every route, as (method, path); {p} is a page. A write listed with True takes rereview.guard in the handler (POST
# rereview answers 423 too, from rereview.start itself).
READS = ['/api/ping', '/api/decisions/{p}', '/api/settings', '/api/freshness/{p}', '/api/chat/{p}', '/api/handoff/{p}',
         '/api/activity/{p}', '/api/reviews', '/', '/index.html', '/{p}.html', '/latest.html', '/api/nope']
WRITES = [('PUT', '/api/settings', False), ('PUT', '/api/archive/{p}', True), ('PUT', '/api/decisions/{p}', True),
          ('POST', '/api/shutdown', False), ('POST', '/api/chat/{p}/C1', True), ('POST', '/api/stop/{p}/draft', False),
          ('POST', '/api/stop/{p}/rereview', False), ('POST', '/api/stop/{p}/chat/C1', False),
          ('POST', '/api/rereview/{p}', False), ('POST', '/api/draft/{p}', True), ('POST', '/api/draft/{p}/post', True),
          ('POST', '/api/send-fixes/{p}', True), ('DELETE', '/api/draft/{p}', True),
          ('DELETE', '/api/reviews/{p}', True)]
FEATURES = [(triage.freshness, 'check'), (triage.chat, 'snapshot'), (triage.chat, 'start'), (triage.chat, 'stop'),
            (triage.chat, 'save_settings'), (triage.draft, 'start'), (triage.draft, 'stop'), (triage.draft, 'post'),
            (triage.draft, 'discard'), (triage.rereview, 'start'), (triage.rereview, 'stop'), (triage, 'send_fixes'),
            (triage.reviews, 'set_archived'), (triage.reviews, 'delete_review')]


@contextlib.contextmanager
def features():
    """Every function a route hands its work to, patched: {'module.name': mock}, each answering with its own name."""
    with contextlib.ExitStack() as stack:
        mocks = {}
        for module, name in FEATURES:
            key = f'{module.__name__}.{name}'
            answer = {'from': key}
            value = answer if name in ('check', 'snapshot') else True if module is triage.reviews else (202, answer)
            mocks[key] = stack.enter_context(mock.patch.object(module, name, return_value=value))
        yield mocks


def new_page(**fields) -> str:
    n = next(_n)
    name = f'20261201-1200{n:02d}-routes'
    support.write_page(name, support.sample_page(name, **{'pr': 100 + n, **fields}))
    return name


def decide(page: str, findings: dict, **extra) -> None:
    store.decisions_path(page).write_text(json.dumps({'findings': findings, **extra}), encoding='utf-8')


def rereviewing(page: str) -> None:
    """A re-review that reads as running: its pid is this test process."""
    state = {'status': 'reviewing', 'pid': os.getpid(), 'job': 'abcdef123456', 'started': time.time()}
    (support.OUT / page / 'rereview.json').write_text(json.dumps(state), encoding='utf-8')


def write(method, path, body=b'', **headers):
    return request(method, path, body, headers={**WRITE_HEADERS, **headers})


@contextlib.contextmanager
def logged_guard(log, at_exit=lambda page: None):
    """rereview.guard, noting 'in' and 'out' in ``log``; ``at_exit`` runs while the lock is still held."""
    real = rereview.guard

    @contextlib.contextmanager
    def guard(page):
        with real(page) as running:
            log.append('in')
            yield running
            at_exit(page)
            log.append('out')

    with mock.patch.object(rereview, 'guard', guard):
        yield


class AccessTests(ServerTestCase):
    def test_every_route_refuses_a_foreign_host(self):
        page = new_page()
        with features() as mocks, mock.patch.object(self.server, 'shutdown') as shutdown:
            for path, host in itertools.product(READS, ('evil.example', 'localhost:1')):
                with self.subTest(path=path, host=host):
                    self.assertEqual(request('GET', path.format(p=page), headers={'Host': host}),
                                     (403, {'error': 'forbidden host'}))
            for method, path, _ in WRITES:
                for headers in ({**WRITE_HEADERS, 'Host': 'evil.example'}, {},
                                {'X-Finding-Viewer': '0'}, {**WRITE_HEADERS, 'Origin': 'http://evil.example'},
                                {**WRITE_HEADERS, 'Origin': 'null'}, {**WRITE_HEADERS, 'Host': 'localhost:1'},
                                {**WRITE_HEADERS, 'Origin': f'http://localhost:{triage.PORT}.evil.example'}):
                    with self.subTest(method=method, path=path, headers=headers):
                        self.assertEqual(request(method, path.format(p=page), headers=headers),
                                         (403, {'error': 'forbidden'}))
            for name, patched in mocks.items():
                self.assertFalse(patched.called, name)
            shutdown.assert_not_called()

    def test_own_hosts_and_origins_pass(self):
        with features():
            for host in ('127.0.0.1', 'localhost'):
                headers = {**WRITE_HEADERS, 'Host': f'{host}:{triage.PORT}', 'Origin': f'http://{host}:{triage.PORT}'}
                with self.subTest(host):
                    self.assertEqual(request('POST', '/api/stop/p/draft', headers=headers)[0], 202)
                    self.assertEqual(request('GET', '/api/ping', headers=headers)[0], 200)

    def test_every_method_counts_as_activity_for_the_idle_stop(self):
        for method in ('GET', 'PUT', 'POST', 'DELETE'):
            with self.subTest(method):
                triage.Handler.last_seen = 0
                request(method, '/api/nope')
                self.assertGreater(triage.Handler.last_seen, 0)

    def test_unknown_paths_are_404(self):
        page = new_page()
        cases = [('GET', '/api/nope'), ('GET', '/api/decisions'), ('GET', f'/{page}'), ('GET', '/sub/x.html'),
                 ('POST', '/api/nope'), ('POST', f'/api/chat/{page}'), ('POST', '/api/chat/bad%20name/C1'),
                 ('POST', f'/api/stop/{page}'), ('POST', f'/api/stop/{page}/chat'), ('POST', f'/api/stop/{page}/nope'),
                 ('POST', '/api/stop/bad%20name/draft'), ('POST', f'/api/draft/{page}/nope'),
                 ('POST', '/api/rereview/no-such-page'), ('POST', '/api/draft/no-such-page'),
                 ('POST', '/api/draft/no-such-page/post'), ('POST', '/api/send-fixes/no-such-page'),
                 ('DELETE', '/api/nope'), ('DELETE', '/api/draft/bad%20name'), ('DELETE', '/api/reviews/bad%20name'),
                 ('DELETE', f'/api/decisions/{page}')]
        with features() as mocks:
            for method, path in cases:
                with self.subTest(method=method, path=path):
                    self.assertEqual(write(method, path), NOT_FOUND)
            for name, patched in mocks.items():
                self.assertFalse(patched.called, name)
        for path in ('/api/nope', '/api/decisions/no-such-page', '/api/decisions/bad%20name',
                     '/api/archive/bad%20name'):
            with self.subTest(method='PUT', path=path):
                self.assertEqual(write('PUT', path, b'not json'), UNKNOWN_PAGE)

    def test_extra_segments_and_bad_finding_ids_are_404(self):
        page = new_page()
        cases = [('POST', '/api/shutdown/x'), ('POST', f'/api/stop/{page}/draft/x'),
                 ('POST', f'/api/stop/{page}/rereview/x'), ('POST', f'/api/stop/{page}/chat/C1/x'),
                 ('POST', f'/api/stop/{page}/chat/a%20b'), ('POST', f'/api/chat/{page}/a%20b'),
                 ('POST', f'/api/rereview/{page}/x'), ('POST', f'/api/send-fixes/{page}/x'),
                 ('POST', f'/api/draft/{page}/post/x'), ('DELETE', f'/api/draft/{page}/x'),
                 ('DELETE', f'/api/reviews/{page}/x')]
        with features() as mocks, mock.patch.object(self.server, 'shutdown') as shutdown:
            for method, path in cases:
                with self.subTest(method=method, path=path):
                    self.assertEqual(write(method, path, b'{}'), NOT_FOUND)
            self.assertEqual([k for k, m in mocks.items() if m.called], [])
            shutdown.assert_not_called()

    def test_extra_segments_on_reads_and_saves_are_404(self):
        page = new_page()
        for route in ('decisions', 'freshness', 'chat', 'handoff', 'activity'):
            with self.subTest(route), features() as mocks:
                self.assertEqual(request('GET', f'/api/{route}/x/{page}'), NOT_FOUND)
                self.assertEqual([k for k, m in mocks.items() if m.called], [])
        for path, body in ((f'/api/decisions/x/y/{page}', b'{"findings": {}}'),
                           (f'/api/archive/x/{page}', b'{"archived": true}')):
            with self.subTest(path), features() as mocks:
                self.assertEqual(write('PUT', path, body), UNKNOWN_PAGE)
                self.assertFalse(mocks['reviews.set_archived'].called)
        self.assertFalse(store.decisions_path(page).exists())

    def test_settings_takes_no_trailing_slash(self):
        with features() as mocks:
            self.assertEqual(write('PUT', '/api/settings/', b'{}'), UNKNOWN_PAGE)
        self.assertFalse(mocks['chat.save_settings'].called)

    def test_a_page_in_a_dot_folder_is_not_served(self):
        support.write_page('.staging-routes')
        self.assertEqual(request('GET', '/.staging-routes.html'), NOT_FOUND)

    def test_discarding_the_drafts_of_an_unknown_page_is_404_and_creates_nothing(self):
        self.assertEqual(write('DELETE', '/api/draft/no-such-page'), UNKNOWN_PAGE)
        self.assertFalse((support.OUT / 'no-such-page').exists())

    def test_post_and_delete_take_one_trailing_slash(self):
        with features(), mock.patch.object(self.server, 'shutdown'):
            self.assertEqual(write('POST', '/api/shutdown/'), (200, {'ok': True}))
            self.assertEqual(write('POST', '/api/stop/p/draft/'), (202, {'from': 'draft.stop'}))
            self.assertEqual(write('DELETE', '/api/draft/p/'), (202, {'from': 'draft.discard'}))

    def test_what_an_unknown_page_gets(self):
        with features() as mocks:
            self.assertEqual(write('POST', '/api/chat/no-such-page/C1', b'{}'), (202, {'from': 'chat.start'}))
            mocks['chat.start'].assert_called_once_with('no-such-page', 'C1', '', note=None)
        self.assertEqual(write('PUT', '/api/archive/no-such-page', b'{}'), (400, {'error': ARCHIVE_ERROR}))
        self.assertEqual(write('PUT', '/api/decisions/no-such-page'), UNKNOWN_PAGE)
        self.assertEqual(write('POST', '/api/rereview/no-such-page', b'{'), NOT_FOUND)
        self.assertEqual(request('GET', '/api/activity/no-such-page')[0], 200)

    def test_bad_or_missing_page_name_on_reads_is_400(self):
        for route in ('decisions', 'freshness', 'chat', 'handoff', 'activity'):
            for name in ('', 'bad%20name', '.hidden'):
                with self.subTest(route=route, name=name):
                    self.assertEqual(request('GET', f'/api/{route}/{name}'), (400, {'error': 'bad page name'}))


class ReadTests(ServerTestCase):
    def test_json_answers(self):
        page = new_page()
        keys = {'/api/ping': {'app', 'version', 'pid'}, '/api/settings': {'settings', 'models', 'buttons'},
                f'/api/handoff/{page}': {'session', 'can_draft', 'draft_context', 'mode', 'draft', 'send', 'version'},
                f'/api/activity/{page}': {'running', 'ended', 'sessions', 'rereview'}, '/api/reviews': {'reviews'}}
        for path, expected in keys.items():
            with self.subTest(path):
                resp, raw = send('GET', path + '?x=1')
                self.assertEqual((resp.status, set(json.loads(raw))), (200, expected))
                self.assertEqual(resp.getheader('Content-Type'), 'application/json; charset=utf-8')
                self.assertEqual(resp.getheader('Cache-Control'), 'no-store')

    def test_freshness_and_chat_pass_the_page_on(self):
        with features() as mocks:
            for query, force in (('', False), ('?force=1', True), ('?force=0', False), ('?a=1&force=1', True)):
                with self.subTest(query):
                    self.assertEqual(request('GET', f'/api/freshness/pg{query}'), (200, {'from': 'freshness.check'}))
                    self.assertEqual(mocks['freshness.check'].call_args, mock.call('pg', force=force))
            self.assertEqual(request('GET', '/api/chat/pg'), (200, {'from': 'chat.snapshot'}))
            mocks['chat.snapshot'].assert_called_once_with('pg')

    def test_list_page_and_review_page_are_html_with_their_csp(self):
        page = new_page()
        index = CSP.replace(' https://cdnjs.cloudflare.com', '')
        for path, policy in (('/', index), ('/index.html', index), (f'/{page}.html', CSP)):
            nonces = set()
            for _ in range(2):
                with self.subTest(path):
                    resp, raw = send('GET', path)
                    csp = resp.getheader('Content-Security-Policy')
                    nonce = re.search("'nonce-([^']+)'", csp).group(1)
                    nonces.add(nonce)
                    self.assertEqual(csp, policy.format(nonce))
                    self.assertIn(f'nonce="{nonce}"', raw.decode())
                    self.assertEqual((resp.status, resp.getheader('Content-Type'), resp.getheader('Cache-Control')),
                                     (200, 'text/html; charset=utf-8', 'no-store'))
            self.assertEqual(len(nonces), 2, path)

    def test_a_page_without_review_json_is_served_as_is_without_csp(self):
        page = new_page()
        (support.OUT / page / 'review.json').unlink()
        resp, raw = send('GET', f'/{page}.html')
        self.assertEqual((resp.status, raw), (200, (support.OUT / page / 'page.html').read_bytes()))
        self.assertEqual((resp.getheader('Content-Type'), resp.getheader('Content-Security-Policy')),
                         ('text/html; charset=utf-8', None))


class BodyTests(ServerTestCase):
    def check(self, method, path, cases):
        for body, expected in cases:
            with self.subTest(path=path, body=body):
                self.assertEqual(write(method, path, body), expected)

    # 'body too large' for an empty body, and 400 for an oversized settings or archive body, are today's behaviour
    # and not a requirement.
    def test_bodies_that_are_refused(self):
        page = new_page()
        with features() as mocks:
            self.check('PUT', '/api/settings', [(b, (400, {'error': SETTINGS_ERROR})) for b in (b'', b'{', b'[]')])
            self.check('PUT', f'/api/archive/{page}', [
                (b, (400, {'error': ARCHIVE_ERROR})) for b in (b'', b'{', b'[]', b'{}', b'{"archived": 1}')])
            self.check('PUT', f'/api/decisions/{page}', [
                (b'', TOO_LARGE), (b'{', (400, {'error': 'invalid json'})), (b'[]', (400, {'error': FINDINGS_ERROR})),
                (b'{}', (400, {'error': FINDINGS_ERROR})), (b'{"findings": []}', (400, {'error': FINDINGS_ERROR}))])
            self.check('POST', f'/api/chat/{page}/C1', [
                (b'', TOO_LARGE), (b'{', (400, {'error': CHAT_ERROR})), (b'[]', (400, {'error': CHAT_ERROR}))])
            self.check('POST', f'/api/rereview/{page}',
                       [(b'{', (400, {'error': 'expected {"discard_drafts": true|false}'}))])
            self.check('POST', f'/api/draft/{page}',
                       [(b'{', (400, {'error': 'expected {"context": "fork"|"fresh"}'}))])
            self.check('POST', f'/api/draft/{page}/post',
                       [(b'', TOO_LARGE), (b'{', (400, {'error': 'expected the review as JSON'}))])
            for name, patched in mocks.items():
                self.assertFalse(patched.called, name)

    def test_the_size_limit(self):
        page = new_page()
        over = str(triage.MAX_BODY + 1)  # declared, never sent: the server answers without reading it
        cases = [('PUT', '/api/settings', (400, {'error': SETTINGS_ERROR})),
                 ('PUT', f'/api/archive/{page}', (400, {'error': ARCHIVE_ERROR})),
                 *((m, p.format(p=page), TOO_LARGE) for m, p in (
                     ('PUT', '/api/decisions/{p}'), ('POST', '/api/chat/{p}/C1'), ('POST', '/api/rereview/{p}'),
                     ('POST', '/api/draft/{p}'), ('POST', '/api/draft/{p}/post')))]
        for (method, path, expected), length in itertools.product(cases, (over, '-1')):
            with self.subTest(method=method, path=path, length=length):
                self.assertEqual(request(method, path, headers={**WRITE_HEADERS, 'Content-Length': length}), expected)
        body = b'{"findings": {}}'
        with mock.patch.object(triage, 'MAX_BODY', len(body)):  # a body of exactly the limit is taken
            self.assertEqual(write('PUT', f'/api/decisions/{page}', body)[0], 200)


class WriteTests(ServerTestCase):
    def test_each_route_hands_its_arguments_to_the_feature(self):
        page = new_page()
        with features() as mocks:
            cases = [
                ('PUT', '/api/settings', b'{"model": "m"}', 'chat.save_settings', mock.call({'model': 'm'})),
                ('POST', f'/api/stop/{page}/draft', b'', 'draft.stop', mock.call(page)),
                ('POST', f'/api/stop/{page}/rereview', b'', 'rereview.stop', mock.call(page)),
                ('POST', f'/api/stop/{page}/chat/C1', b'', 'chat.stop', mock.call(page, 'C1')),
                ('POST', f'/api/chat/{page}/C1', b'{"message": "why?"}', 'chat.start',
                 mock.call(page, 'C1', 'why?', note=None)),
                ('POST', f'/api/chat/{page}/C1', b'{}', 'chat.start', mock.call(page, 'C1', '', note=None)),
                ('DELETE', f'/api/draft/{page}', b'', 'draft.discard', mock.call(page))]
            for method, path, body, key, call in cases:
                with self.subTest(method=method, path=path, body=body):
                    self.assertEqual(write(method, path, body), (202, {'from': key}))
                    self.assertEqual(mocks[key].call_args, call)
            with mock.patch.object(triage.freshness, 'heads_up', return_value='PR moved') as heads_up:
                write('POST', f'/api/chat/{page}/C1', b'{}')
            heads_up.assert_called_once_with(page)
            self.assertEqual(mocks['chat.start'].call_args.kwargs, {'note': 'PR moved'})

    def test_rereview_takes_its_options_from_an_optional_body(self):
        page = new_page()
        decide(page, {'C1': {'status': 'post'}})
        with features() as mocks:
            for body, options in (
                    (b'', (False, False, None)), (b'[1]', (False, False, None)),
                    (b'{"discard_drafts": true, "context": "fresh"}', (True, False, 'fresh')),
                    (b'{"lines_only": true, "discard_drafts": 1, "context": "fork"}', (False, True, 'fork')),
                    (b'{"lines_only": 1}', (False, False, None))):
                with self.subTest(body=body):
                    self.assertEqual(write('POST', f'/api/rereview/{page}', body), (202, {'from': 'rereview.start'}))
                    got_page, data, dec, *got = mocks['rereview.start'].call_args.args
                    self.assertEqual((got_page, data['page'], dec['findings'], tuple(got)),
                                     (page, page, {'C1': {'status': 'post'}}, options))
            self.assertEqual(write('POST', f'/api/rereview/{page}', b'{"context": "x"}'),
                             (400, {'error': 'context must be fork or fresh'}))
            (support.OUT / page / 'review.json').unlink()
            self.assertEqual(write('POST', f'/api/rereview/{page}'), UNKNOWN_PAGE)

    def test_draft_starts_from_the_findings_marked_post(self):
        page = new_page(mode='post')
        with features() as mocks:
            self.assertEqual(write('POST', f'/api/draft/{page}'),
                             (400, {'error': 'Mark at least one finding Post first.'}))
            self.assertEqual(write('POST', f'/api/draft/{page}', b'{"context": "x"}'),
                             (400, {'error': 'context must be fork or fresh'}))
            decide(page, {'C1': {'status': 'post', 'mode': 'comment', 'note': ' mine ', 'anchor': ANCHOR},
                          'W1': {'status': 'skip'}})
            self.assertEqual(write('POST', f'/api/draft/{page}', b'{"context": "fresh"}'),
                             (202, {'from': 'draft.start'}))
            got_page, data, prompt, version, own, where = mocks['draft.start'].call_args.args
            self.assertEqual((got_page, data['page'], own, where),
                             (page, page, {'C1': {'body': 'mine', 'anchor': ANCHOR}}, 'fresh'))
            self.assertIsInstance(prompt, str)
            self.assertEqual(version, triage.page_state(page)[3])
            decide(page, {'C1': {'status': 'post'}}, mode='fix')
            self.assertEqual(write('POST', f'/api/draft/{page}'), (409, {
                'error': 'This review is in fix mode, where nothing is posted. Switch it to post to draft comments.'}))
            self.assertEqual(mocks['draft.start'].call_count, 1)
            decide(page, {'C1': {'status': 'post'}})
            self.assertEqual(write('POST', f'/api/draft/{page}', b'[1]'), (202, {'from': 'draft.start'}))
            self.assertEqual(mocks['draft.start'].call_args.args[5], triage.draft.context())

    def test_a_finding_a_rereview_fixed_is_not_drafted(self):
        findings = support.sample_page('p')['findings']
        findings[1]['rereview'] = {'status': 'fixed'}
        page = new_page(mode='post', findings=findings)
        decide(page, {f['id']: {'status': 'post', 'mode': 'comment', 'note': 'n'} for f in findings})
        with features() as mocks:
            self.assertEqual(write('POST', f'/api/draft/{page}', b'{"context": "fresh"}')[0], 202)
        _page, _data, prompt, _version, own, _where = mocks['draft.start'].call_args.args
        self.assertEqual(list(own), ['C1'])
        self.assertIn(findings[0]['body'], prompt)
        self.assertNotIn(findings[1]['body'], prompt)

    def test_a_stored_anchor_that_is_not_an_object_reads_as_none(self):
        page = new_page(mode='post')
        decide(page, {'C1': {'status': 'post', 'mode': 'comment', 'note': 'n', 'anchor': 'src/app/billing.py:42'},
                      'W1': {'status': 'fix', 'anchor': ['x']}})
        with features() as mocks:
            self.assertEqual(write('POST', f'/api/draft/{page}'), (202, {'from': 'draft.start'}))
        _page, _data, prompt, _version, own, _where = mocks['draft.start'].call_args.args
        self.assertEqual(own, {'C1': {'body': 'n', 'anchor': None}})
        self.assertIn('no code anchor', prompt)
        self.assertEqual(request('GET', f'/api/decisions/{page}')[1]['findings']['W1']['anchor'], ['x'])  # as stored

    def test_post_and_send_fixes_follow_the_mode(self):
        post, fix, diff = new_page(mode='post'), new_page(mode='fix'), new_page(mode='post', kind='diff')
        with features() as mocks:
            self.assertEqual(write('POST', f'/api/draft/{post}/post', b'{"event": "COMMENT"}'),
                             (202, {'from': 'draft.post'}))
            got_page, data, payload = mocks['draft.post'].call_args.args
            self.assertEqual((got_page, data['page'], payload), (post, post, {'event': 'COMMENT'}))
            write('POST', f'/api/draft/{post}/post', b'[1]')
            self.assertEqual(mocks['draft.post'].call_args.args[2], {})
            self.assertEqual(write('POST', f'/api/draft/{fix}/post', b'{}'), (409, {
                'error': 'This review is in fix mode, where nothing is posted. Switch it to post to post the drafts.'}))
            for page in (fix, diff):  # a diff review can send fixes whatever its mode
                with self.subTest(page=page):
                    self.assertEqual(write('POST', f'/api/send-fixes/{page}'), (202, {'from': 'triage.send_fixes'}))
                    got_page, data = mocks['triage.send_fixes'].call_args.args
                    self.assertEqual((got_page, data['page']), (page, page))
            self.assertEqual(write('POST', f'/api/send-fixes/{post}'), (409, {
                'error': 'This review is in post mode, where findings become PR comments. Switch it to fix to send '
                         'fixes to the session.'}))
            for page in (post, fix):
                (support.OUT / page / 'review.json').unlink()
            for path in (f'/api/draft/{post}', f'/api/draft/{post}/post', f'/api/send-fixes/{fix}'):
                with self.subTest(path=path):
                    self.assertEqual(write('POST', path, b'{}'), UNKNOWN_PAGE)

    def test_archive_and_delete(self):
        page = new_page()
        for archived in (True, False):
            with self.subTest(archived=archived), mock.patch.object(
                    triage.reviews, 'set_archived', return_value=True) as set_archived:
                body = json.dumps({'archived': archived}).encode()
                self.assertEqual(write('PUT', f'/api/archive/{page}', body), (200, {'ok': True}))
                set_archived.assert_called_once_with(page, archived)
        self.assertEqual(write('PUT', '/api/archive/no-such-page', b'{"archived": true}'), UNKNOWN_PAGE)
        with mock.patch.object(triage, 'activity', return_value={'running': [{'id': 'draft'}]}):
            self.assertEqual(write('DELETE', f'/api/reviews/{page}'), (409, {'error': BUSY}))
        self.assertTrue(store.exists(page))
        self.assertEqual(write('DELETE', f'/api/reviews/{page}'), (200, {'ok': True}))
        self.assertFalse(store.exists(page))
        self.assertEqual(write('DELETE', f'/api/reviews/{page}'), UNKNOWN_PAGE)


class AfterTheAnswerTests(ServerTestCase):
    """What a route does once it has answered: the patched function waits for an Event set only after the answer."""

    def follow_up(self, target, name, method, path, body=b'', log=None):
        """Make the request with ``target.name`` patched; returns the mock and whether the answer came first."""
        answered, done, seen = threading.Event(), threading.Event(), []

        def later(*_args):
            if log is not None:
                log.append('after')
            seen.append(answered.wait(1))
            done.set()

        with mock.patch.object(target, name, side_effect=later) as patched:
            self.assertEqual(write(method, path, body)[0], 200)
            answered.set()
            self.assertTrue(done.wait(5))
        return patched, seen

    def test_shutdown_stops_the_server_after_the_answer(self):
        self.assertEqual(self.follow_up(self.server, 'shutdown', 'POST', '/api/shutdown')[1], [True])

    def test_a_save_releases_checkouts_after_the_answer_and_outside_the_lock(self):
        page, log = new_page(), []
        with logged_guard(log):
            released, seen = self.follow_up(triage, 'release_checkouts', 'PUT', f'/api/decisions/{page}',
                                            b'{"findings": {}}', log)
        self.assertEqual(seen, [True])
        released.assert_called_once_with(page)
        self.assertEqual(log, ['in', 'out', 'after'])


class RereviewLockTests(ServerTestCase):
    def test_guarded_writes_answer_423_and_the_others_go_on(self):
        page = new_page(mode='post')
        decide(page, {'C1': {'status': 'post'}})
        rereviewing(page)
        locked = (423, rereview.locked_error({}))
        bodies = {'/api/settings': b'{}', '/api/archive/{p}': b'{"archived": true}',
                  '/api/decisions/{p}': b'{"findings": {}}', '/api/chat/{p}/C1': b'{"message": "m"}',
                  '/api/draft/{p}/post': b'{}'}
        for method, path, guarded in WRITES:
            if path == '/api/shutdown':
                continue
            with self.subTest(method=method, path=path), features() as mocks:
                answer = write(method, path.format(p=page), bodies.get(path, b''))
                if guarded:
                    self.assertEqual(answer, locked)
                    self.assertEqual([k for k, m in mocks.items() if m.called], [])
                else:
                    self.assertEqual(answer[0], 202)
        with features():
            for path in READS:
                if path not in ('/latest.html', '/api/nope'):
                    with self.subTest(path=path):
                        self.assertEqual(send('GET', path.format(p=page))[0].status, 200)

    def test_each_guarded_write_does_its_work_inside_the_lock(self):
        # A diff review's card is its repo and branch: a repo of its own, so no other module's diff page shares it.
        page = new_page(mode='post', kind='diff', repo_name='routes-lock')
        decide(page, {'C1': {'status': 'post'}})
        log, at_exit = [], []
        body = b'{"findings": {"C1": {"status": "post", "note": "new"}}}'
        saved = lambda p: at_exit.append(store.decisions_path(p).read_text(encoding='utf-8'))
        cases = [('/api/archive/{p}', b'{"archived": true}'), ('/api/chat/{p}/C1', b'{}'), ('/api/draft/{p}', b''),
                 ('/api/draft/{p}/post', b'{}'), ('/api/send-fixes/{p}', b'')]
        cases = [('PUT' if 'archive' in p else 'POST', p, b) for p, b in cases]
        cases += [('DELETE', '/api/draft/{p}', b''), ('DELETE', '/api/reviews/{p}', b'')]
        with features() as mocks, logged_guard(log, saved), mock.patch.object(triage, 'release_checkouts'):
            for m in mocks.values():
                m.side_effect = lambda *a, _answer=m.return_value, **k: log.append('call') or _answer
            for method, path, sent in cases:
                with self.subTest(method=method, path=path):
                    log.clear()
                    self.assertLess(write(method, path.format(p=page), sent)[0], 300)
                    self.assertEqual(log, ['in', 'call', 'out'])
            log.clear()
            write('POST', f'/api/rereview/{page}')
            self.assertEqual(log, ['call'])  # no lock in the handler
            log.clear()
            at_exit.clear()
            self.assertEqual(write('PUT', f'/api/decisions/{page}', body)[0], 200)
            self.assertEqual(log, ['in', 'out'])
            self.assertIn('"new"', at_exit[0])  # written before the lock is let go

    def test_post_rereview_answers_423_by_itself(self):
        page = new_page(ref='a' * 40)
        rereviewing(page)
        self.assertEqual(write('POST', f'/api/rereview/{page}', b'{"lines_only": true}'),
                         (423, rereview.locked_error({})))

    def test_a_refused_save_releases_no_checkout(self):
        locked, stale = new_page(), new_page(rereviewed=[{'from': '1' * 16, 'to': 'a' * 16, 'at': '2026-10-19'}])
        rereviewing(locked)
        handled, finish = threading.Event(), triage.Handler.finish

        def finished(handler):  # the last thing a request does, so nothing is left to run after it
            finish(handler)
            handled.set()

        with mock.patch.object(triage.Handler, 'finish', finished), \
                mock.patch.object(triage, 'release_checkouts') as release:
            for page, status in ((locked, 423), (stale, 409)):
                with self.subTest(status):
                    handled.clear()
                    self.assertEqual(write('PUT', f'/api/decisions/{page}', b'{"findings": {}}')[0], status)
                    self.assertTrue(handled.wait(5))
            release.assert_not_called()

    def test_archive_takes_the_locks_in_name_order(self):
        first, second = new_page(pr=8), new_page(pr=8)
        with mock.patch.object(rereview, 'guard', wraps=rereview.guard) as guard, \
                mock.patch.object(triage.reviews, 'set_archived', return_value=True):
            self.assertEqual(write('PUT', f'/api/archive/{second}', b'{"archived": true}')[0], 200)
        self.assertEqual(guard.call_args_list, [mock.call(first), mock.call(second)])

    def test_what_is_checked_before_the_lock(self):
        page = new_page(rereviewed=[{'from': '1' * 16, 'to': 'a' * 16, 'at': '2026-10-19T12:30:00'}])
        rereviewing(page)
        for method, path, body, status in (
                ('PUT', f'/api/decisions/{page}', b'{"findings": {}, "mode": "x"}', 400),
                ('PUT', f'/api/decisions/{page}', b'{"findings": {}}', 423),  # stale too: the lock comes first
                ('PUT', f'/api/archive/{page}', b'{}', 400), ('POST', f'/api/chat/{page}/C1', b'', 413),
                ('POST', f'/api/draft/{page}', b'{', 400), ('POST', f'/api/draft/{page}/post', b'', 413)):
            with self.subTest(method=method, path=path, body=body):
                self.assertEqual(write(method, path, body)[0], status)

    def test_archive_is_locked_by_a_rereview_of_another_render_of_the_pr(self):
        first, second = new_page(pr=7), new_page(pr=7)
        rereviewing(second)
        with mock.patch.object(triage.reviews, 'set_archived') as set_archived:
            self.assertEqual(write('PUT', f'/api/archive/{first}', b'{"archived": true}'),
                             (423, rereview.locked_error({})))
        set_archived.assert_not_called()


if __name__ == '__main__':
    unittest.main()
