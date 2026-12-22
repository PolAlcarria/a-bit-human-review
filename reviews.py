"""The stored review pages: list them for the index, serve them with the current template, archive and delete them.

Each page is a folder ``out/<page>/``. Its page.html keeps the template it was rendered with, but the server always
serves the page's ``review.json`` inside the current template, so changes to the page reach old reviews too.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import shutil
import threading
from pathlib import Path

import chat
import freshness
import draft
import jobs
import paths
import rereview
import sessions
import store

WEB = paths.CODE / 'web'
LATEST = paths.OUT / 'latest.html'
ARCHIVE = paths.OUT / 'archived.json'
_archive_lock = threading.Lock()


def _web(name: str) -> str:
    return (WEB / name).read_text(encoding='utf-8')


def _inline(page: str, **parts: str) -> str:
    """``page`` with each ``/*__NAME__*/`` placeholder replaced by the web/ file ``parts`` names for it."""
    for name, file in parts.items():
        page = page.replace(f'/*__{name}__*/', _web(file).rstrip('\n'))
    return page


def viewer_template() -> str:
    """The review page's template as one file: web/viewer.html with shared.css, viewer.css, shared.js and viewer.js put
    in its <style> and <script> blocks, so the served page and page.html need nothing beside them."""
    return _inline(_web('viewer.html'), SHARED_CSS='shared.css', CSS='viewer.css', SHARED_JS='shared.js', JS='viewer.js')


def diff_template() -> str:
    """The diff review's template: web/diff.html with shared.css, viewer.css (the layout and chat it shares with the
    review page), diff.css, shared.js and diff.js put in."""
    return _inline(_web('diff.html'), SHARED_CSS='shared.css', VIEWER_CSS='viewer.css', CSS='diff.css',
                   SHARED_JS='shared.js', JS='diff.js')


def index_page(nonce: str) -> str:
    """The list of reviews as one file: web/index.html with shared.css put in, its script marked with ``nonce``."""
    return _inline(_web('index.html'), SHARED_CSS='shared.css').replace('__NONCE__', nonce)


def fill_template(data: dict, nonce: str = '') -> str:
    """The page for this review data. ``nonce`` marks the inline script for the server's CSP; a file on disk gets ''."""
    payload = json.dumps(data, ensure_ascii=False).replace('<', '\\u003c')
    # The nonce goes in before any review text, so text that happens to contain the placeholder is left alone.
    template = diff_template() if data.get('kind') == 'diff' else viewer_template()
    page = (template.replace('__NONCE__', nonce)
            .replace('__TITLE__', html.escape(data['title'])))
    return page.replace('/*__DATA__*/', payload)


def page_html(page: str, nonce: str = '') -> bytes | None:
    """The page's review data inside the current template, or None for a page without review data (review.json)."""
    data = store.page_data(page)
    return fill_template(data, nonce).encode() if data else None


def _created(page: str) -> str:
    try:
        when = dt.datetime.strptime(page[:15], '%Y%m%d-%H%M%S')
    except ValueError:
        when = dt.datetime.fromtimestamp(store.html_path(page).stat().st_mtime)
    return when.isoformat(timespec='seconds')


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _handed(page: str, st: dict | None, owner: str | None, version: str, seen: dict) -> dict | None:
    """Where the triage went: drafts on the page (drafting, ready, posted…) or Claude got it with a message there."""
    if st:
        return {'draft': st['status'], 'error': st.get('error'), 'stopped': bool(st.get('stopped')),
                'url': (st.get('posted') or {}).get('url'), 'at': (st.get('posted') or {}).get('at')}
    if owner and page in (seen.get(owner) or {}):
        return {'draft': None, 'current': (seen.get(owner) or {}).get(page) == version}
    return None


def group_key(data: dict) -> str:
    """The list shows one card per PR in a repo, or per title for reviews without a PR. A diff review never shares a card
    with a code review: the list shows them under tabs of their own."""
    repo, pr = data.get('repo_name') or '', data['pr']
    if data.get('kind') == 'diff':
        return f"diff:{repo}:{data['title']}"
    return f'{repo}#{pr}' if pr else f"{repo}:{data['title']}"


def group_pages(page: str) -> list[str]:
    """Every stored render in the page's card (the same PR in the same repo); [] for an unknown page."""
    data = store.page_data(page) if store.exists(page) else None
    if not data:
        return []
    key = group_key(data)
    return [p for p in store.pages() if (d := store.page_data(p)) and group_key(d) == key]


def set_archived(page: str, on: bool) -> bool:
    """Archive the page's card (every stored render in its group), or bring it back. False for an unknown page.

    A render made later is not archived, so a new review of the same PR brings the card back by itself."""
    if not store.exists(page) or not store.page_data(page):
        return False
    pages = group_pages(page)
    with _archive_lock:
        state = {k: v for k, v in _load_json(ARCHIVE).items() if store.exists(k)}
        now = dt.datetime.now().isoformat(timespec='seconds')
        for p in pages:
            if on:
                state.setdefault(p, now)
            else:
                state.pop(p, None)
        tmp = ARCHIVE.with_suffix('.tmp')
        tmp.write_text(json.dumps(state, indent=1), encoding='utf-8')
        tmp.replace(ARCHIVE)
    return True


def triage_statuses(data: dict, dec: dict) -> tuple[str | None, list[str | None]]:
    """The page's mode (None for a diff review) and the status of each finding still open, as the list counts them."""
    decided, fixed = dec.get('findings') or {}, rereview.fixed(data)
    if data.get('kind') == 'diff':
        # No findings of its own: the reviewer's threads (user records of the triage) are what there is to count.
        return None, [v.get('status') for v in decided.values() if isinstance(v, dict) and v.get('user') is True]
    mode = store.review_mode(data, dec)
    # A finding the new commits fixed is not counted: there is nothing left to decide or post for it.
    statuses = [(decided.get(f['id']) or {}).get('status') for f in data.get('findings', []) if f['id'] not in fixed]
    # As on the page: a status in the other mode's word counts as undecided.
    return mode, [None if s == {'fix': 'post', 'post': 'fix'}.get(mode) else s for s in statuses]


def finished(page: str) -> bool:
    """Whether the review on the page is done with, so its checkout can go (``release_checkouts``): a PR review in post
    mode whose outcome is reached (its review posted at the page's commit and the review session told, or every open
    finding marked Don't post) and on which nothing runs (a chat reply, drafting, posting, telling, a re-review).

    Drafts that are not posted and told keep it unfinished, as telling resumes the drafting session in its folder. Fix
    mode, diff reviews, working-tree reviews and pages without a PR are never finished: KEEP_WORKTREES prunes theirs."""
    data = store.page_data(page) if store.exists(page) else None
    if not data or data.get('kind') == 'diff' or not data.get('pr'):
        return False
    ref = store.reviewed_ref(data)
    dec = store.load_decisions(store.decisions_path(page)) or {}
    mode, statuses = triage_statuses(data, dec)
    if not ref or mode != 'post':
        return False
    st = draft.state(page)
    if st and not (st.get('status') == 'posted' and st.get('told')):
        return False  # drafting, ready, failed, posting or telling
    if (rereview.state(page) or {}).get('status') == 'reviewing':
        return False
    if any(t.get('pending') for t in (chat.settled(page).get('threads') or {}).values()):
        return False
    posted = bool(st) and any(r.get('commit') == ref for r in draft.posted_reviews_recorded(page))
    return posted or (bool(statuses) and all(s == 'skip' for s in statuses))


def checkouts(page: str) -> set[Path]:
    """The worktrees the page uses: its commit's, every head a re-review moved it from or to, and each folder under
    ``worktrees/`` a thread or the drafting session ran in."""
    data = store.page_data(page) or {}
    rr = rereview.state(page) or {}
    refs = [store.reviewed_ref(data), rr.get('from'), rr.get('to')]
    refs += [e.get(k) for e in data.get('rereviewed') or [] if isinstance(e, dict) for k in ('from', 'to')]
    out = {paths.WORKTREES / r[:12] for r in refs if isinstance(r, str) and len(r) >= 12}
    dirs = [t.get('cwd') for t in (store.load_chat(page).get('threads') or {}).values() if isinstance(t, dict)]
    dirs.append((draft.state(page) or {}).get('cwd'))
    out.update(Path(d) for d in dirs if isinstance(d, str) and d and Path(d).parent == paths.WORKTREES)
    return out


def users(path: Path) -> list[str]:
    """Every stored page that uses the worktree ``path`` (``checkouts``)."""
    return [p for p in store.pages() if path in checkouts(p)]


def release_checkouts(page: str) -> list[str]:
    """Remove the page's worktrees once it is finished, each only when every page that uses it is finished too (checked
    again under the worktree's lock). A later chat on the page rebuilds its commit's worktree at the same path. Returns
    the folders removed."""
    if not finished(page):
        return []
    root = (store.page_data(page) or {}).get('repo_root')
    removed = []
    for path in sorted(p for p in checkouts(page) if p.is_dir()):
        if store.release_checkout(path, lambda path=path: all(finished(p) for p in users(path)), root):
            removed.append(str(path))
    return removed


def list_reviews() -> list[dict]:
    """Every stored page, newest first, with its triage, chat, last freshness check, whether Claude got it, what runs
    on it now and whether it is archived."""
    rows = []
    seen = _load_json(paths.INJECT_STATE)
    archived = _load_json(ARCHIVE)
    for page in sorted(store.pages(), reverse=True):
        data = store.page_data(page)
        if not data:
            continue
        dec, chat_state, st = store.load_decisions(store.decisions_path(page)) or {}, chat.settled(page), draft.state(page)
        rr = rereview.state(page)
        fixed = rereview.fixed(data)
        mode, statuses = triage_statuses(data, dec)
        threads = (chat_state.get('threads') or {}).values()
        owner = dec.get('session_id') or chat_state.get('session_id') or data.get('session_id')
        repo, pr, ref = data.get('repo_name') or '', data['pr'], store.reviewed_ref(data)
        rows.append({
            'page': page, 'kind': data.get('kind') or 'review', 'title': data['title'], 'subtitle': data.get('subtitle', ''), 'repo': repo, 'pr': pr,
            'pr_url': f"{data['github']}/pull/{pr}" if pr and data.get('github') else None,
            'pr_author': data.get('pr_author'), 'mode': mode,
            'group': group_key(data), 'archived': page in archived,
            'created': _created(page), 'reviewed': (ref or '')[:8], 'checkable': bool(ref),
            'findings': len(statuses), 'post': statuses.count('post'), 'skip': statuses.count('skip'),
            'fix': statuses.count('fix'), 'fixed': len(fixed), 'chats': sum(1 for t in threads if t.get('messages')),
            'running': [j['label'] for j in draft.activity(st) + chat.activity(chat_state) + rereview.activity(rr)
                        + jobs.checks(page) if j['state'] == 'running'],
            # A re-review runs on it: Archive and Delete wait (the server refuses them with 423 meanwhile).
            'locked': bool(rr and rr.get('status') == 'reviewing'),
            'freshness': freshness.load_cached(page),
            'handed': _handed(page, st, owner, store.page_version(dec, chat_state), seen),
        })
    return rows


def delete_review(page: str) -> bool:
    """Remove a page's folder, with everything stored for it, and its specs. False when there is no such page."""
    folder = store.page_dir(page)
    if folder.is_symlink() or not store.exists(page):
        return False
    st = draft.state(page) or {}
    sessions.delete_session(st.get('fork'), keep=st.get('review_session'))
    shutil.rmtree(folder, ignore_errors=True)
    (paths.OUT / 'specs' / f'{page}.json').unlink(missing_ok=True)
    jobs.drop_specs(page)
    if LATEST.is_symlink() and not LATEST.exists():
        LATEST.unlink()
        # Page names start with their creation time, so the greatest name is the newest page.
        newest = max(store.pages(), default=None)
        if newest:
            LATEST.symlink_to(store.html_path(newest))
    return not store.exists(page)
