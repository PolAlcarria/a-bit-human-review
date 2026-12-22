#!/usr/bin/env python3
"""The finding viewer's localhost server: it serves the review pages and the list of reviews, stores the triage
(``out/<page>/decisions.json``), and starts, shows and stops the jobs on a page (side chats, Draft comments and posting,
re-reviews of new commits, Send fixes). While a re-review runs on a page (rereview.py), every write to that page is
refused with 423. ``cmd_job`` is where a detached job worker starts.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import errno
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.request
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import chat
import config
import freshness
import draft
import jobs
import paths
import render
import rereview
import reviews
import sessions
import store
from handoff import mark_handed, page_state, run_send, send_activity, send_fixes, send_state, summarize
from store import decisions_path

PORT = config.get('port')
ORIGIN = f'http://127.0.0.1:{PORT}'
BIND_WAIT_SECONDS = 3  # how long serve() retries a port that a stopping server still holds
ALLOWED_HOSTS = {f'127.0.0.1:{PORT}', f'localhost:{PORT}'}
ALLOWED_ORIGINS = {ORIGIN, f'http://localhost:{PORT}'}
# Scripts run only with the response's fresh nonce: the inline one and the three cdnjs libraries, which also carry SRI.
CSP_VIEWER = ("default-src 'none'; script-src 'nonce-{nonce}'; "
              "style-src 'unsafe-inline' https://cdnjs.cloudflare.com; connect-src 'self'; "
              "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
CSP_INDEX = ("default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; "
             "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
# A string here pins the version: code changes no longer restart a running server until it is None again.
SERVER_VERSION_OVERRIDE: str | None = None


def _listed_files(found) -> list:
    """The files in ``found``. An entry that cannot be stat'ed is skipped; a listing that fails part-way keeps what it
    found before the failure."""
    files = []
    try:
        for path in found:
            try:
                if path.is_file():
                    files.append(path)
            except OSError:
                continue
    except OSError:
        pass
    return files


def source_version(root: Path = paths.CODE) -> str:
    """A SHA-1 over the server's code: every *.py directly in ``root`` (the modules; tests/ and the data folder's
    links are not code the server runs) and every file under ``root``/web whose path has no dot name (.DS_Store,
    editor swap files), sorted by path, each with its path. Any change to them gives another version, so
    ensure_server replaces a server still running the old code. An entry that cannot be listed or read is left out
    rather than stopping the import (the hooks import this module)."""
    web = root / 'web'
    files = _listed_files(root.glob('*.py'))
    files += [p for p in _listed_files(web.rglob('*'))
              if not any(part.startswith('.') for part in p.relative_to(web).parts)]
    digest = hashlib.sha1()
    for path in sorted(files):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        digest.update(path.relative_to(root).as_posix().encode() + b'\0' + data + b'\0')
    return digest.hexdigest()[:12]


SERVER_VERSION = SERVER_VERSION_OVERRIDE or source_version()
IDLE_SECONDS = 8 * 3600
MAX_BODY = 2_000_000
# No leading dot: a page is a folder in out/, so '..' or a .staging folder must never name one.
NAME = r'((?!\.)[\w.-]{1,200})'
NAME_RE = re.compile(f'^{NAME}$')

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


log = paths.log()


def page_url(page_file: Path) -> str:
    """The page's address; ``page_file`` is its page.html (render.new_out_path)."""
    return f'{ORIGIN}/{page_file.parent.name}.html'


# ---------------------------------------------------------------- server

class Refused(Exception):
    """A request answered with an error before its work: the status and the text."""

    def __init__(self, code: int, error: str) -> None:
        super().__init__(code, error)
        self.code, self.error = code, error


class Handler(BaseHTTPRequestHandler):
    server_version = 'finding-viewer'
    last_seen = time.time()

    def log_message(self, *args) -> None:
        pass

    def _send(self, code: int, body: bytes, ctype: str = 'application/json', csp: str | None = None) -> None:
        self.send_response(code)
        self.send_header('Content-Type', f'{ctype}; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        if csp:
            self.send_header('Content-Security-Policy', csp)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj).encode())

    def _host_ok(self) -> bool:
        # Rejecting foreign Host headers blocks DNS-rebinding pages from reading the notes.
        return self.headers.get('Host') in ALLOWED_HOSTS

    def _write_ok(self) -> bool:
        # The custom header forces a CORS preflight for any other origin, which this server never approves.
        origin = self.headers.get('Origin')
        return self._host_ok() and self.headers.get('X-Finding-Viewer') == '1' and (origin is None or origin in ALLOWED_ORIGINS)

    def _body(self, not_json: str, not_object: str | None = None, *, bad_size: tuple[int, str] | None = None,
              optional: bool = False) -> dict:
        """The request's body, a JSON object. A body over MAX_BODY, or an empty one unless ``optional`` (then {}), is
        refused with ``bad_size`` (413 when None); one that is not JSON with 400 ``not_json``; one that is not an object
        with 400 ``not_object``, or read as {} when that is None."""
        length = int(self.headers.get('Content-Length') or 0)
        if optional and length == 0:
            return {}
        if not 0 < length <= MAX_BODY:
            raise Refused(*(bad_size or (413, 'body too large')))
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            raise Refused(400, not_json) from None
        if isinstance(body, dict):
            return body
        if not_object:
            raise Refused(400, not_object)
        return {}

    def _guarded(self, work: Callable[[], tuple[int, dict]], *pages: str) -> int:
        """Answer with ``work()``, a (status, body), run while the re-review locks of ``pages`` are held; 423 instead
        while a re-review runs on one of them. The answer goes out once the locks are let go. Returns its status."""
        with contextlib.ExitStack() as held:
            running = next(filter(None, (held.enter_context(rereview.guard(p)) for p in pages)), None)
            code, body = (423, rereview.locked_error(running)) if running else work()
        self._json(code, body)
        return code

    def _named(self, name: str) -> str:
        """``name`` from the path of a GET route, refused with 400 when it cannot name a page."""
        if not NAME_RE.match(name):
            raise Refused(400, 'bad page name')
        return name

    def _stored(self, page: str, error: str = 'not found') -> str:
        """``page``, refused with 404 ``error`` when nothing is stored under that name."""
        if not store.exists(page):
            raise Refused(404, error)
        return page

    def _handle(self) -> None:
        """Check who asks, then answer with the handler ROUTES names for the method and path."""
        Handler.last_seen = time.time()
        if self.command == 'GET':
            if not self._host_ok():
                return self._json(403, {'error': 'forbidden host'})
        elif not self._write_ok():
            return self._json(403, {'error': 'forbidden'})
        path = urlparse(self.path).path
        if self.command in ('POST', 'DELETE'):
            path = f"/{path.strip('/')}"
        try:
            for method, pattern, handler in ROUTES:
                if method == self.command and (match := re.fullmatch(pattern, path)):
                    return handler(self, *match.groups())
            raise Refused(404, 'unknown page' if self.command == 'PUT' else 'not found')
        except Refused as no:
            self._json(no.code, {'error': no.error})

    do_GET = do_PUT = do_POST = do_DELETE = _handle

    def _get_decisions(self, name: str) -> None:
        path = decisions_path(self._named(name))
        self._send(200, path.read_bytes() if path.is_file() else b'{}')

    def _get_freshness(self, name: str) -> None:
        force = 'force=1' in urlparse(self.path).query
        self._json(200, freshness.check(self._named(name), force=force))

    def _get_index(self) -> None:
        nonce = secrets.token_urlsafe(16)
        self._send(200, reviews.index_page(nonce).encode(), 'text/html', csp=CSP_INDEX.format(nonce=nonce))

    def _get_page(self, filename: str) -> None:
        page = filename[:-len('.html')]
        if page == 'latest':  # out/latest.html links to the newest page's page.html
            try:
                real = reviews.LATEST.resolve(strict=True)
            except OSError:
                real = None
            page = real.parent.name if real and real.name == 'page.html' and real.parent.parent == paths.OUT.resolve() else ''
        folder = store.page_dir(page) if page else None
        if not (folder and not folder.is_symlink() and folder.resolve().parent == paths.OUT.resolve()
                and not store.html_path(page).is_symlink() and store.exists(page)):
            raise Refused(404, 'not found')
        nonce = secrets.token_urlsafe(16)
        body = reviews.page_html(page, nonce)
        # no review.json (a page rendered by an old version without a data block): served as is, without a CSP
        if body is None:
            return self._send(200, store.html_path(page).read_bytes(), 'text/html')
        self._send(200, body, 'text/html', csp=CSP_VIEWER.format(nonce=nonce))

    def _put_settings(self) -> None:
        expected = 'expected {"model": ..., "context": ...}'
        self._json(*chat.save_settings(self._body(expected, expected, bad_size=(400, expected))))

    def _put_archive(self, page: str) -> None:
        expected = 'expected {"archived": true|false}'
        archived = self._body(expected, expected, bad_size=(400, expected)).get('archived')
        if not isinstance(archived, bool):
            raise Refused(400, expected)

        def archive() -> tuple[int, dict]:
            if reviews.set_archived(page, archived):
                return 200, {'ok': True}
            return 404, {'error': 'unknown page'}

        # Archiving covers every render of the PR: none of them may be under a re-review. Their locks are taken in name
        # order (nothing else holds two), and held while the archive is written.
        self._guarded(archive, *sorted({page, *reviews.group_pages(page)}))

    def _put_decisions(self, page: str) -> None:
        self._stored(page, 'unknown page')
        expected = 'expected {"findings": {...}}'
        data = self._body('invalid json', expected)
        if not isinstance(data.get('findings'), dict):
            raise Refused(400, expected)
        if data.get('mode') not in (None, *store.MODES):
            # The reviewer's choice of mode (store.review_mode); left out, the page keeps the mode it was built with.
            raise Refused(400, 'mode must be post or fix')

        def save() -> tuple[int, dict]:
            if stale := rereview.stale(page, data):
                return 409, {'error': stale}
            data['saved_at'] = dt.datetime.now().isoformat(timespec='seconds')
            target = decisions_path(page)
            tmp = target.with_suffix('.tmp')
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
            tmp.replace(target)
            return 200, {'ok': True, 'saved_at': data['saved_at']}

        if self._guarded(save, page) == 200:
            # Every open finding marked Don't post finishes a review: its checkout goes, after the answer.
            release_checkouts(page)

    def _shutdown(self) -> None:
        self._json(200, {'ok': True})
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def _post_chat(self, page: str, fid: str) -> None:
        expected = 'expected {"message": "..."}'
        message = self._body(expected, expected).get('message', '')
        self._guarded(lambda: chat.start(page, fid, message, note=freshness.heads_up(page)), page)

    def _post_rereview(self, page: str) -> None:
        self._stored(page)
        payload = self._body('expected {"discard_drafts": true|false}', optional=True)
        self._json(*start_rereview(page, payload))

    def _post_draft(self, page: str) -> None:
        self._stored(page)
        payload = self._body('expected {"context": "fork"|"fresh"}', optional=True)
        self._guarded(lambda: draft_review(page, payload), page)

    def _post_drafts(self, page: str) -> None:
        self._stored(page)
        payload = self._body('expected the review as JSON')
        self._guarded(lambda: post_drafts(page, payload), page)

    def _delete_review(self, page: str) -> None:
        def delete() -> tuple[int, dict]:
            # A running worker writes into the page's files and would leave them behind.
            if activity(page)['running']:
                return 409, {'error': 'Something still runs on this review (a draft, a post or a side chat). '
                                      'Delete it once that ends.'}
            if reviews.delete_review(page):
                return 200, {'ok': True}
            return 404, {'error': 'unknown page'}

        self._guarded(delete, page)


# What each URL does: (method, pattern the whole path matches, handler); the pattern's groups are the handler's
# arguments. A GET route takes any one segment as its name and answers 400 for a bad one (``_named``); elsewhere a bad
# name does not match, so it is a 404 like any unknown path.
ROUTES = [
    ('GET', r'/api/ping',
     lambda h: h._json(200, {'app': 'finding-viewer', 'version': SERVER_VERSION, 'pid': os.getpid()})),
    ('GET', r'/api/decisions/([^/]*)', Handler._get_decisions),
    ('GET', r'/api/settings', lambda h: h._json(200, chat.settings_payload())),
    ('GET', r'/api/freshness/([^/]*)', Handler._get_freshness),
    ('GET', r'/api/chat/([^/]*)', lambda h, name: h._json(200, chat.snapshot(h._named(name)))),
    ('GET', r'/api/handoff/([^/]*)', lambda h, name: h._json(200, handoff(h._named(name)))),
    ('GET', r'/api/activity/([^/]*)', lambda h, name: h._json(200, activity(h._named(name)))),
    ('GET', r'/api/reviews', lambda h: h._json(200, {'reviews': reviews.list_reviews()})),
    ('GET', r'/|/index\.html', Handler._get_index),
    ('GET', r'/*((?!\.)[\w.-]{1,195}\.html)', Handler._get_page),
    ('PUT', r'/api/settings', Handler._put_settings),
    ('PUT', rf'/api/archive/{NAME}', Handler._put_archive),
    ('PUT', rf'/api/decisions/{NAME}', Handler._put_decisions),
    ('POST', r'/api/shutdown', Handler._shutdown),
    ('POST', rf'/api/chat/{NAME}/{NAME}', Handler._post_chat),
    ('POST', rf'/api/stop/{NAME}/draft', lambda h, page: h._json(*draft.stop(page))),
    ('POST', rf'/api/stop/{NAME}/rereview', lambda h, page: h._json(*rereview.stop(page))),
    ('POST', rf'/api/stop/{NAME}/chat/{NAME}', lambda h, page, fid: h._json(*chat.stop(page, fid))),
    # No guard: rereview.start answers 423 itself.
    ('POST', rf'/api/rereview/{NAME}', Handler._post_rereview),
    ('POST', rf'/api/draft/{NAME}', Handler._post_draft),
    ('POST', rf'/api/draft/{NAME}/post', Handler._post_drafts),
    ('POST', rf'/api/send-fixes/{NAME}',
     lambda h, page: h._guarded(lambda: start_send_fixes(page), h._stored(page))),
    ('DELETE', rf'/api/draft/{NAME}', lambda h, page: h._guarded(lambda: draft.discard(page), page)),
    ('DELETE', rf'/api/reviews/{NAME}', Handler._delete_review),
]


def serve() -> int:
    paths.migrate_if_needed()
    paths.migrate_layout()
    paths.OUT.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    while True:
        try:
            server = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
            break
        except OSError as exc:
            # A server being replaced holds the port until its process exits, a moment after it stops answering.
            if exc.errno != errno.EADDRINUSE or time.monotonic() - started >= BIND_WAIT_SECONDS:
                log(f'serve: cannot bind {ORIGIN}: {exc!r}')
                return 1
            time.sleep(0.1)
    waited = time.monotonic() - started
    if waited >= 0.1:
        log(f'serve: {ORIGIN} was busy, bound after {waited:.1f}s')

    def stop_when_idle() -> None:
        while True:
            time.sleep(60)
            if time.time() - Handler.last_seen > IDLE_SECONDS:
                server.shutdown()
                return

    threading.Thread(target=stop_when_idle, daemon=True).start()
    log(f'serve: listening on {ORIGIN} (pid {os.getpid()})')
    server.serve_forever()
    return 0


def _call(method: str, path: str, timeout: float = 0.6) -> dict | None:
    req = urllib.request.Request(ORIGIN + path, method=method, headers={'X-Finding-Viewer': '1'})
    try:
        with _NO_PROXY.open(req, timeout=timeout) as r:
            return json.loads(r.read() or b'{}')
    except (OSError, ValueError, http.client.HTTPException):
        return None


def ensure_server() -> bool:
    info = _call('GET', '/api/ping')
    if info and info.get('app') == 'finding-viewer' and info.get('version') == SERVER_VERSION:
        return True
    if info and info.get('app') == 'finding-viewer':
        _call('POST', '/api/shutdown')
        # serve_forever sees the shutdown only at its next 0.5 s poll: wait until the old server stops answering.
        quiet_by = time.monotonic() + BIND_WAIT_SECONDS
        while time.monotonic() < quiet_by and _call('GET', '/api/ping', timeout=0.3):
            time.sleep(0.1)
    with paths.LOG.open('a') as logfh:
        subprocess.Popen([sys.executable, str(paths.CODE / 'triage.py'), 'serve'], stdin=subprocess.DEVNULL,
                         stdout=logfh, stderr=logfh, start_new_session=True, close_fds=True)
    # Long enough for serve() to wait out a busy port and still start.
    answer_by = time.monotonic() + BIND_WAIT_SECONDS + 3
    while time.monotonic() < answer_by:
        time.sleep(0.1)
        info = _call('GET', '/api/ping', timeout=0.3)
        if info and info.get('version') == SERVER_VERSION:
            return True
    return False


def replace_old_server() -> None:
    """Replace a server that runs other code (``ensure_server``); start none when no server answers. The layout
    migration calls it: a server still running the old code reads the files it just moved."""
    info = _call('GET', '/api/ping')
    if info and info.get('app') == 'finding-viewer' and info.get('version') != SERVER_VERSION:
        ensure_server()


def activity(page: str) -> dict:
    """The page's Running panel: what runs now (drafting, posting and telling, side chats, Send fixes, Check again), what
    ended in the last ten minutes, and the Claude sessions behind them, with the command to resume each one not running
    now."""
    data = store.page_data(page) or {}
    st, chat_state, rr = draft.state(page), chat.settled(page), rereview.state(page)
    work = (draft.activity(st) + chat.activity(chat_state) + rereview.activity(rr) + send_activity(send_state(page))
            + jobs.checks(page))
    now = time.time()
    running = [j for j in work if j['state'] == 'running']
    ended = sorted((j for j in work if j['state'] != 'running' and now - j['ended'] < jobs.RECENT_SECONDS),
                   key=lambda j: j['ended'], reverse=True)
    busy, lives = {j['session'] for j in running if j.get('session')}, sessions.live_sessions()
    kept = None if config.get('delete_forks') else 'kept: delete_forks is off'
    idle_note = {'review': 'closed', 'fork': kept or 'deleted when you post, re-draft or discard',
                 'rereview': kept or 'deleted when the re-review ends'}

    def session(kind: str, label: str, sid: str, cwd: str | None) -> dict:
        # A session that runs now (open in Claude Code, or used by a job here) gets no resume command.
        live = lives.get(sid)
        note = (f"open in {live.get('name') or 'Claude Code'}" if live else 'in use by a running job' if sid in busy
                else idle_note.get(kind))
        return {'kind': kind, 'label': label, 'id': sid, 'name': (live or {}).get('name'), 'note': note,
                'cwd': (cwd or '').replace(str(Path.home()), '~', 1) or None,
                'resume': None if live or sid in busy else sessions.resume_command(cwd, sid)}

    rows = []
    if rs := sessions.review_session(data):
        rows.append(session('review', 'Review session', rs[0], rs[1]))
    if st and sessions.transcript(st.get('fork')):
        rows.append(session('fork', 'Draft fork' if st.get('context', 'fork') == 'fork' else 'Draft session',
                            st['fork'], st.get('cwd')))
    if rr and sessions.transcript(rr.get('fork')):
        fork = session('rereview', 'Re-review fork' if rr.get('context', 'fork') == 'fork' else 'Re-review session',
                       rr['fork'], rr.get('cwd'))
        if rr.get('status') != 'reviewing':
            # The re-review ended with its fork open in Claude Code, so the fork was kept.
            fork['note'] = (f"kept: open in {fork['name'] or 'Claude Code'}" if rr['fork'] in lives
                            else kept or 'kept: it was open in Claude Code when the re-review ended')
        rows.append(fork)
    for fid, th in sorted((chat_state.get('threads') or {}).items()):
        sid = (th.get('pending') or {}).get('session') or th.get('claude_session')
        if sid and sessions.transcript(sid):
            rows.append(session('chat', f'Chat on {fid}', sid, th.get('cwd')))
    # The page locks itself while a re-review runs, and offers one when the PR moved on (rereview.view).
    return {'running': running, 'ended': ended, 'sessions': rows, 'rereview': rereview.view(data, rr)}


def handoff(page: str) -> dict:
    """The review session (its name when open), whether the page can draft and post, the page's mode in force, the
    drafts so far, and the last Send fixes."""
    data = store.page_data(page) or {}
    dec, _chat, owner, version = page_state(page)
    owner = owner or data.get('session_id')
    live = sessions.live_session(owner) if owner and sessions.SESSION_RE.match(owner) else None
    session = {'id': owner, 'name': live.get('name'), 'status': live.get('status'),
               'cwd': (live.get('cwd') or '').replace(str(Path.home()), '~', 1) or None} if live else None
    return {'session': session, 'can_draft': draft.can_draft(data), 'draft_context': draft.view(data),
            'mode': store.review_mode(data, dec), 'draft': draft.state(page), 'send': send_state(page),
            'version': version}


def chosen_context(payload: dict) -> tuple[str | None, str | None]:
    """The context the page's button asked for (fork or fresh; None takes the setting), or an error."""
    where = payload.get('context')
    if where is None or where in config.CONTEXTS:
        return where, None
    return None, 'context must be fork or fresh'


def draft_review(page: str, payload: dict | None = None) -> tuple[int, dict]:
    """Draft comments: a fork of the review session, or a fresh session, drafts the review from the triage (see
    draft.py). ``payload`` may name the context, as the page's two buttons do."""
    data = store.page_data(page)
    if not data:
        return 404, {'error': 'unknown page'}
    where, bad = chosen_context(payload or {})
    if bad:
        return 400, {'error': bad}
    where = where or draft.context()
    dec, chat_state, _owner, version = page_state(page)
    if store.review_mode(data, dec) != 'post':
        return 409, {'error': 'This review is in fix mode, where nothing is posted. Switch it to post to draft comments.'}
    fixed = rereview.fixed(data)  # nothing to post for a finding the new commits fixed
    to_post = [k for k, v in (dec.get('findings') or {}).items() if v.get('status') == 'post' and k not in fixed]
    if not to_post:
        return 400, {'error': 'Mark at least one finding Post first.'}
    notes = [n for n in (freshness.heads_up(page), freshness.pr_note(page)) if n]
    prompt = draft.build_prompt(data, summarize(page, dec, chat_state, for_claude=False), notes, to_post, where)
    own = {k: {'body': v['note'].strip(), 'anchor': v.get('anchor')} for k, v in (dec.get('findings') or {}).items()
           if v.get('status') == 'post' and v.get('mode') == 'comment' and str(v.get('note') or '').strip()
           and k not in fixed}
    return draft.start(page, data, prompt, version, own, where)


def start_rereview(page: str, payload: dict) -> tuple[int, dict]:
    """Review the new commits: a fork of the review session, or a fresh session (``payload['context']``, else the
    rereview.context setting), re-checks the findings at the PR's new head, and the page is brought up to date with the
    triage carried over (see rereview.py)."""
    data = store.page_data(page)
    if not data:
        return 404, {'error': 'unknown page'}
    where, bad = chosen_context(payload)
    if bad:
        return 400, {'error': bad}
    dec, _chat, _owner, _version = page_state(page)
    return rereview.start(page, data, dec, payload.get('discard_drafts') is True, payload.get('lines_only') is True,
                          where)


def post_drafts(page: str, payload: dict) -> tuple[int, dict]:
    """Approve & post: post the edited drafts (the worker then calls ``mark_handed``). Only in post mode."""
    data = store.page_data(page)
    if not data:
        return 404, {'error': 'unknown page'}
    if store.review_mode(data, page_state(page)[0]) != 'post':
        return 409, {'error': 'This review is in fix mode, where nothing is posted. Switch it to post to post the drafts.'}
    return draft.post(page, data, payload)


def start_send_fixes(page: str) -> tuple[int, dict]:
    """Send fixes to session: the triage goes to the open review session now, not with its next prompt (see
    handoff.send_fixes). Only on the reviewer's own code, where nothing is posted."""
    data = store.page_data(page)
    if not data:
        return 404, {'error': 'unknown page'}
    if data.get('kind') != 'diff' and store.review_mode(data, page_state(page)[0]) != 'fix':
        return 409, {'error': 'This review is in post mode, where findings become PR comments. Switch it to fix to send '
                              'fixes to the session.'}
    return send_fixes(page, data)


def cmd_job(spec_path: str) -> int:
    """A detached worker (``finding_viewer.py job``): drafting, posting + telling, a side chat reply, a re-review of the
    PR's new commits, or sending fixes to the review session (see jobs.py)."""
    path = Path(spec_path)
    spec = json.loads(path.read_text(encoding='utf-8'))
    try:
        if spec['kind'] == 'draft':
            draft.run_draft(spec)
        elif spec['kind'] == 'post':
            draft.run_post(spec, mark_handed)
        elif spec['kind'] == 'chat':
            chat.run(spec)
        elif spec['kind'] == 'rereview':
            rereview.run(spec, render.build_page, render.write_page)
        elif spec['kind'] == 'send':
            run_send(spec)
    finally:
        path.unlink(missing_ok=True)
        # The job may have finished the review (posted and told, say): its checkout goes now, not three reviews later.
        release_checkouts(spec.get('page'))
    return 0


def release_checkouts(page: str | None) -> None:
    """Remove the page's checkouts if the review is finished (``reviews.release_checkouts``). A failure only reaches
    viewer.log: it never fails the save or the job that asked."""
    if not isinstance(page, str) or not NAME_RE.match(page):
        return
    try:
        for folder in reviews.release_checkouts(page):
            log(f'{page}: finished, removed its checkout {folder}')
    except Exception as exc:  # noqa: BLE001 — the fallback (store.KEEP_WORKTREES) still prunes it later
        log(f'{page}: releasing its checkout failed: {type(exc).__name__}: {exc}')


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'serve':
        sys.exit(serve())
    print('usage: triage.py serve', file=sys.stderr)
    sys.exit(2)
