"""The review data on disk. Every page is a folder ``out/<page>/``: ``page_data`` reads its ``review.json`` (cached by
mtime: the one way review data is read), and the folder holds the page's triage and side chat files too. Also the
version a hand-off records, and a checkout of exactly the reviewed code.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterator

import config
import paths
import titles

KEEP_WORKTREES = 3
# One lock file per worktree, and the reason last logged for keeping it, beside the worktrees and never one of them.
WORKTREE_LOCKS = paths.WORKTREES / '.locks'
PR_TITLE_RE = re.compile(r'PR #(\d+)')
# A backslash escape in a name git C-quotes: three octal digits (one byte of the name), or one character.
C_ESCAPE_RE = re.compile(rb'\\([0-7]{3}|.)')
C_ESCAPES = {b'a': b'\a', b'b': b'\b', b'f': b'\f', b'n': b'\n', b'r': b'\r', b't': b'\t', b'v': b'\v'}

_page_cache: dict[str, tuple[float, dict]] = {}

# review_checkout's log lines keep the prefix they had in chat.py.
log = paths.log('chat: ')


def page_dir(page: str) -> Path:
    """The page's folder, out/<page>/: review.json, page.html, the triage, chats and job states, and locks/."""
    return paths.OUT / page


def review_path(page: str) -> Path:
    """The page's review data, as render.build_page returned it: what the server reads and serves."""
    return page_dir(page) / 'review.json'


def html_path(page: str) -> Path:
    """The page as one HTML file, written at render for opening it as file://."""
    return page_dir(page) / 'page.html'


def exists(page: str) -> bool:
    """Whether there is such a page: its folder holds page.html."""
    return html_path(page).is_file()


def pages() -> list[str]:
    """The name of every stored page, in no order: the folders in out/ named by a date that hold a page.html."""
    try:
        return [p.name for p in paths.OUT.iterdir()
                if p.name.startswith('2') and not p.is_symlink() and (p / 'page.html').is_file()]
    except OSError:
        return []


def chat_path(page: str) -> Path:
    return page_dir(page) / 'chat.json'


def load_chat(page: str) -> dict:
    try:
        chat = json.loads(chat_path(page).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return chat if isinstance(chat, dict) else {}


MODES = ('post', 'fix')


def review_mode(data: dict, dec: dict | None = None) -> str:
    """The page's mode: post (findings become PR comments: Post or Don't post) or fix (the reviewer's own code: Fix or
    Won't fix). The reviewer's choice on the page (``mode`` in decisions.json) wins over the one the page was built with
    (``mode`` in review.json). A page with no PR has nothing to post to, so it is always fix. A page built before modes
    takes fix when a finding is marked Fix, else post."""
    if not data.get('pr'):
        return 'fix'
    for source in (dec or {}, data):
        if source.get('mode') in MODES:
            return source['mode']
    marked = any((v or {}).get('status') == 'fix' for v in ((dec or {}).get('findings') or {}).values())
    return 'fix' if marked else 'post'


def page_data(page: str) -> dict | None:
    path = review_path(page)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    cached = _page_cache.get(page)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if data and isinstance(data, dict):
        # Pages rendered by older versions lack these fields.
        pr = PR_TITLE_RE.search(data.get('title') or '')
        data = {'page': page, 'pr': int(pr.group(1)) if pr else None, 'session_id': None, **data}
        # Every page reads under the one title rule, older ones and any written by hand included.
        data['title'] = titles.page_title(data)
        _page_cache[page] = (mtime, data)
        return data
    return None


def find_finding(page: str, data: dict, fid: str) -> dict | None:
    """The finding ``fid`` of a page: one of its review's findings, or, on a diff review (no findings of its own), a
    thread the reviewer started on selected lines, which the triage holds (``decisions.json``, ``user``: true)."""
    found = next((f for f in data.get('findings') or [] if f['id'] == fid), None)
    if found or data.get('kind') != 'diff':
        return found
    rec = ((load_decisions(decisions_path(page)) or {}).get('findings') or {}).get(fid)
    if not isinstance(rec, dict) or rec.get('user') is not True:
        return None
    locations = []
    for loc in rec.get('locations') or []:
        if isinstance(loc, dict) and isinstance(loc.get('path'), str) and all(
                isinstance(loc.get(k), int) and not isinstance(loc.get(k), bool) and loc[k] >= 1 for k in ('start', 'end')):
            locations.append({'raw': f"{loc['path']}:{loc['start']}-{loc['end']}", 'path': loc['path'],
                              'start': loc['start'], 'end': max(loc['start'], loc['end']), 'ambiguous': []})
    if not locations:
        return None
    return {'id': fid, 'severity': 'finding', 'title': str(rec.get('title') or fid), 'body': str(rec.get('body') or ''),
            'recurring': False, 'meta': {}, 'locations': locations}


def reviewed_ref(data: dict) -> str | None:
    if 'ref' in data:
        return data['ref']
    return data.get('blob_ref') if str(data.get('ref_label', '')).startswith('commit') else None


def git(root: Path | str, *args: str, timeout: int = 20) -> str | None:
    """stdout of ``git -C root args``, None when git failed or timed out."""
    try:
        r = subprocess.run(['git', '-C', str(root), *args], capture_output=True, encoding='utf-8',
                           errors='replace', timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def has_commit(root: Path | str, sha: str, timeout: int = 20) -> bool:
    """Whether the repository holds the commit ``sha``; False too when git failed or timed out."""
    return git(root, 'cat-file', '-e', f'{sha}^{{commit}}', timeout=timeout) is not None


def gh(*args: str, cwd: Path | str | None = None, timeout: int = 20) -> str | None:
    """stdout of ``gh args``, None when gh is missing, failed or timed out. Read as UTF-8, which gh prints whatever
    the locale; bytes that are not are replaced."""
    try:
        r = subprocess.run(['gh', *args], cwd=cwd, capture_output=True, encoding='utf-8', errors='replace',
                           timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def gh_json(*args: str, cwd: Path | str | None = None, timeout: int = 20) -> Any:
    """What ``gh args`` prints, parsed; None when gh failed (``gh``) or it did not print JSON."""
    try:
        out = gh(*args, cwd=cwd, timeout=timeout)
        return None if out is None else json.loads(out)
    except ValueError:
        return None


def unquote_path(name: str) -> str:
    """A file name as a patch header writes it, decoded. git C-quotes a name with a double quote, a backslash or a
    control character in it, and also a non-ASCII one unless core.quotePath is off (``gh pr diff`` cannot turn it off):
    ``"caf\\303\\251.py"`` is café.py, the octal escapes being its UTF-8 bytes. A name that is not quoted comes back as
    it is; a/ and b/ prefixes are inside the quotes, so take them off the result."""
    if len(name) < 2 or name[0] != '"' or name[-1] != '"':
        return name

    def byte(m: re.Match) -> bytes:
        code = m.group(1)
        return bytes([int(code, 8) & 0xFF]) if len(code) == 3 else C_ESCAPES.get(code, code)

    return C_ESCAPE_RE.sub(byte, name[1:-1].encode('utf-8')).decode('utf-8', 'replace')


def default_base(root: Path | str) -> str | None:
    """The branch a review's changes are measured from: config default_base when the repo has it, else origin/HEAD,
    else the first of develop, main and master that exists (the remote one first)."""
    head = git(root, 'symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD')
    configured = config.get('default_base')
    cands = ([configured] if configured else []) + ([head.strip()] if head else [])
    for cand in cands + ['origin/develop', 'develop', 'origin/main', 'main', 'origin/master', 'master']:
        if git(root, 'rev-parse', '--verify', '--quiet', f'{cand}^{{commit}}') is not None:
            return cand
    return None


def decisions_path(page: str) -> Path:
    return page_dir(page) / 'decisions.json'


def load_decisions(path: Path) -> dict | None:
    """The triage in ``path``, or None. A finding's anchor that is not an object with a path and a line is left out."""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    findings = data.get('findings')
    for v in findings.values() if isinstance(findings, dict) else ():
        if isinstance(v, dict) and 'anchor' in v:
            a = v['anchor']
            if not (isinstance(a, dict) and a.get('path') and a.get('line') is not None):
                del v['anchor']
    return data


def page_version(dec: dict, chat_state: dict) -> str:
    """Changes whenever the triage or a side chat changes; a hand-off records the version Claude got."""
    return f"{dec.get('saved_at')}|{chat_state.get('updated')}"


def review_checkout(data: dict) -> tuple[str, bool]:
    """Directory holding exactly the reviewed code: the repo for working-tree reviews, else a worktree of the reviewed
    commit. On a PR page that worktree is on the PR's head branch when git allows it safely (``_branch_args``), else
    detached."""
    root, ref = data.get('repo_root') or str(Path.home()), reviewed_ref(data)
    if not ref:
        return root, False
    path = paths.WORKTREES / ref[:12]
    # Held while the folder is checked or built: a release of a finished page (release_checkout) waits for nothing, so
    # it cannot remove the folder between this check and its use, nor race a rebuild at the same path.
    with worktree_lock(path) as held:
        if not held:
            return root, False
        return _checkout(root, data, ref, path)


def _checkout(root: str, data: dict, ref: str, path: Path) -> tuple[str, bool]:
    if (path / '.git').exists():
        os.utime(path)
        return str(path), True
    (WORKTREE_LOCKS / f'{path.name}.kept').unlink(missing_ok=True)  # a new folder: its own reasons get logged
    subprocess.run(['git', '-C', root, 'worktree', 'prune'], capture_output=True)
    args, branch = ['--detach', str(path), ref], None
    if data.get('pr'):
        args, branch = _branch_args(root, data, ref, path)
    r = subprocess.run(['git', '-C', root, 'worktree', 'add', *args], capture_output=True, text=True, timeout=180)
    if r.returncode and branch:
        # A local `feat` blocks `feat/x`, or another checkout took the branch meanwhile: still give the reviewed code.
        log(f'worktree {ref[:12]} is detached: checking out {branch} failed: {r.stderr.strip()[:300]}')
        branch = None
        r = subprocess.run(['git', '-C', root, 'worktree', 'add', '--detach', str(path), ref],
                           capture_output=True, text=True, timeout=180)
    if r.returncode:
        log(f'worktree add {ref[:12]} failed: {r.stderr.strip()[:300]}')
        return root, False
    if branch and git(root, 'rev-parse', '--verify', '--quiet', f'refs/remotes/origin/{branch}') is not None \
            and git(root, 'rev-parse', '--verify', '--quiet', f'{branch}@{{upstream}}') is None:
        git(root, 'branch', '--quiet', f'--set-upstream-to=origin/{branch}', branch)
    _prune_worktrees(root, keep=path)
    return str(path), True


def _pr_branch(root: str, data: dict) -> tuple[str | None, str]:
    """(the PR's head branch, '') or (None, why not). Pages rendered before 0.5.1 lack head_branch: gh looks it up."""
    branch, cross = data.get('head_branch'), data.get('cross_repo')
    if 'head_branch' not in data:
        github = data.get('github') or ''
        repo = ['--repo', github[len('https://github.com/'):]] if github.startswith('https://github.com/') else []
        info = gh_json('pr', 'view', str(data['pr']), '--json', 'headRefName,isCrossRepository', *repo, cwd=root)
        if not isinstance(info, dict):
            return None, f"could not look up the head branch of PR #{data['pr']} with gh"
        branch, cross = info.get('headRefName'), info.get('isCrossRepository')
    if cross:
        return None, f"PR #{data['pr']} is cross-repository"
    if not branch or git(root, 'check-ref-format', '--branch', branch) is None:
        return None, f"PR #{data['pr']} has no usable head branch name"
    return branch, ''


def _worktree_holding(root: str, branch: str) -> str | None:
    """The folder that has ``branch`` checked out (the repo itself or one of its worktrees), if any."""
    current = None
    for line in (git(root, 'worktree', 'list', '--porcelain') or '').splitlines():
        if line.startswith('worktree '):
            current = line[len('worktree '):]
        elif line == f'branch refs/heads/{branch}':
            return current
    return None


def _branch_args(root: str, data: dict, ref: str, path: Path) -> tuple[list[str], str | None]:
    """``git worktree add`` arguments for a PR page, and the branch they check out (None: detached). The branch is
    checked out only when that loses nothing: it is created at the reviewed commit, already there, or fast-forwarded
    to it, and taken from an older worktree of this tool only when that one has no uncommitted changes. Anything
    else is detached, with one viewer.log line saying why."""
    detached = ['--detach', str(path), ref]
    branch, why = _pr_branch(root, data)
    if branch:
        why = _prepare_branch(root, branch, ref)
    if why:
        log(f'worktree {ref[:12]} is detached: {why}')
        return detached, None
    if git(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{branch}') is None:
        return ['-b', branch, str(path), ref], branch
    return [str(path), branch], branch


def _prepare_branch(root: str, branch: str, ref: str) -> str:
    """Make the local ``branch`` ready to check out at ``ref``, or say why it cannot be ('' when ready, which includes
    a branch that does not exist yet)."""
    # A merged PR's branch is often deleted on the remote: then the fetch fails, and nothing needs it.
    git(root, 'fetch', '--quiet', '--no-tags', 'origin', f'+refs/heads/{branch}:refs/remotes/origin/{branch}', timeout=90)
    local = (git(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{branch}') or '').strip()
    if not local:
        return ''
    if local != ref and git(root, 'merge-base', '--is-ancestor', local, ref) is None:
        return f'{branch} has commits that {ref[:12]} lacks'
    holder = _worktree_holding(root, branch)
    if holder:
        if Path(holder).resolve().parent != paths.WORKTREES.resolve():
            return f'{branch} is checked out in {holder}'
        status = git(holder, 'status', '--porcelain')
        if status is None or status.strip():
            return f'{branch} is checked out in {holder}, which has uncommitted changes'
        # Same commit, so its files stay as they are.
        if git(holder, 'switch', '--quiet', '--detach') is None:
            return f'could not detach {holder} from {branch}'
    if local != ref and git(root, 'branch', '--force', branch, ref) is None:
        return f'could not fast-forward {branch} to {ref[:12]}'
    return ''


def _prune_worktrees(root: str, keep: Path) -> None:
    """Remove all but the KEEP_WORKTREES newest worktrees (``keep`` counts as one): the fallback for reviews that are
    never finished (``release_checkout`` removes the others sooner). Never one in use (its lock is held), nor one that
    would lose work (``_remove_worktree``)."""
    trees = sorted((p for p in paths.WORKTREES.iterdir() if p.is_dir() and p != keep and not p.name.startswith('.')),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    for old in trees[KEEP_WORKTREES - 1:]:
        with worktree_lock(old, wait=False) as held:
            if held:
                _remove_worktree(old, root)


def release_checkout(path: Path | str, still: Callable[[], bool], root: str | None = None) -> bool:
    """Remove the worktree ``path`` (a folder of ``worktrees/``) of a review that is finished, rather than waiting for
    newer ones to prune it. ``still`` says, under the worktree's lock, whether every page that uses it is still finished;
    a lock held elsewhere means the folder is being checked out or built for a job, and it stays. Kept, with one
    viewer.log line, when removing it would lose work. ``root`` is the repository to tidy when the folder is no
    worktree any more. True when it was removed."""
    path = Path(path)
    if path.parent != paths.WORKTREES or path.name.startswith('.') or not path.is_dir():
        return False
    with worktree_lock(path, wait=False) as held:
        if not held or not still():
            return False
        return _remove_worktree(path, root)


@contextlib.contextmanager
def worktree_lock(path: Path, wait: bool = True) -> Iterator[bool]:
    """Hold the lock of the worktree ``path`` (``worktrees/.locks/<sha12>.lock``, between processes and threads alike).
    Yields True when held; with ``wait`` False, False at once when someone else holds it. The lock files stay: removing
    one that another process has open would give two holders."""
    try:
        WORKTREE_LOCKS.mkdir(parents=True, exist_ok=True)
        fh = (WORKTREE_LOCKS / f'{path.name}.lock').open('a')
    except OSError as exc:
        log(f'worktree {path.name}: no lock ({exc})')
        yield False
        return
    with fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def _remove_worktree(tree: Path, root: str | None) -> bool:
    """Remove a worktree of this tool, holding its lock, unless that would lose work (``_unsaved_work``): then it stays
    and viewer.log says why, once per reason. Local branches stay: their commits are safe. The folder holds worktrees of
    every reviewed repo, so each is removed through its own repository (``root`` when the folder is no worktree)."""
    repo = root
    if (tree / '.git').exists():
        why = _unsaved_work(tree)
        if why:
            _log_kept(tree, why)
            return False
        repo = (git(tree, 'rev-parse', '--path-format=absolute', '--git-common-dir') or '').strip() or root
    if not repo or subprocess.run(['git', '-C', repo, 'worktree', 'remove', '--force', str(tree)],
                                  capture_output=True).returncode:
        shutil.rmtree(tree, ignore_errors=True)
        if repo:
            subprocess.run(['git', '-C', repo, 'worktree', 'prune'], capture_output=True)
    (WORKTREE_LOCKS / f'{tree.name}.kept').unlink(missing_ok=True)
    return not tree.exists()


def _log_kept(tree: Path, why: str) -> None:
    """One viewer.log line for a worktree kept because of ``why``; not again while the reason stays the same, since a
    finished page asks for its release at every save."""
    mark = WORKTREE_LOCKS / f'{tree.name}.kept'
    try:
        if mark.read_text(encoding='utf-8') == why:
            return
    except OSError:
        pass
    log(f'kept worktree {tree}: {why}')
    try:
        mark.write_text(why, encoding='utf-8')
    except OSError:
        pass


def _unsaved_work(tree: Path) -> str:
    """Why removing the worktree ``tree`` would lose work, or '': uncommitted changes (ignored files do not count), or
    commits on a detached HEAD that no branch, tag or remote ref holds. A HEAD still at the commit the folder is named
    for is the reviewed commit itself, which is on GitHub."""
    status = git(tree, 'status', '--porcelain')
    if status is None:
        return 'git status failed, so it may hold uncommitted changes'
    if status.strip():
        return 'it has uncommitted changes'
    head = (git(tree, 'rev-parse', '--verify', '--quiet', 'HEAD') or '').strip()
    if head and not head.startswith(tree.name) and git(tree, 'symbolic-ref', '--quiet', 'HEAD') is None \
            and not (git(tree, 'for-each-ref', '--count=1', '--contains', head) or '').strip():
        return f'its detached HEAD {head[:12]} has commits no branch holds'
    return ''
