"""A finished review gives its checkout back at once (reviews.finished, reviews.release_checkouts,
store.release_checkout): posted at its commit and told, or every open finding marked Don't post, with nothing running
on it. Each worktree goes only when every page that uses it is finished, never with work in it, and a later chat builds
it again at the same path. triage.cmd_job and the decisions PUT ask for the release."""
from __future__ import annotations

import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import itertools
import json
import os
import shutil
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import chat
import draft
import jobs
import paths
import reviews
import rereview
import store
import triage
from support import git
from test_review_checkout import B, Repo, commit, head_ref, log_text, rev
from test_server import ServerTestCase, request

_n = itertools.count()
SESSION = 'stub-session-0001'  # the id tests/stubs/claude reports


def name(label: str) -> str:
    return f'20261211-{100000 + next(_n):06d}-{label}'


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf-8')


def decide(page: str, mode: str | None = None, **statuses: str) -> None:
    write_json(store.decisions_path(page), {'findings': {k: {'status': v} for k, v in statuses.items()},
                                            **({'mode': mode} if mode else {})})


def posted(page: str, commit_sha: str, told: bool = True) -> None:
    """The page's review posted at ``commit_sha`` (posted.json), and drafts.json saying so, told or still telling."""
    write_json(draft.posted_path(page), {'reviews': [{'id': 9001, 'url': 'u', 'at': 'now', 'commit': commit_sha,
                                                      'comments': []}]})
    st = {'status': 'posted', 'review_session': None, 'cwd': str(support.WORK), 'job': 'j-post', 'pid': os.getpid(),
          'posted': {'id': 9001, 'url': 'u'}, 'ended': time.time()}
    if told:
        st['told'] = {'ok': False, 'error': 'The review session is closed, so it was not told.', 'ended': time.time()}
    write_json(draft.state_path(page), st)


def chat_pending(page: str, cwd: str | None = None) -> None:
    """A chat reply being written on C1 (its worker just started, so it reads as running)."""
    chat._save(page, {'page': page, 'threads': {'C1': {
        'claude_session': SESSION, 'mode': 'finding', 'cwd': cwd,
        'messages': [{'role': 'user', 'text': 'Why?'}],
        'pending': {'job': 'j-chat', 'status': 'Starting', 'steps': [], 'pid': None, 'started': time.time()}}}})


class FinishedTests(unittest.TestCase):
    """reviews.finished: the outcome is reached and nothing runs on the page."""

    REF = 'd4' * 20

    def page(self, label: str, **fields) -> str:
        page = name(label)
        support.write_page(page, support.sample_page(page, ref=self.REF, **fields))
        return page

    def test_what_was_posted_and_decided(self):
        dont_post = {'C1': 'skip', 'W1': 'skip'}
        cases = [  # (case, posted at commit, the session told, decisions, finished)
            ('posted at the current commit and told', self.REF, True, {}, True),
            ('posted but not told yet', self.REF, False, {}, False),
            ('posted at an older commit', 'e5' * 20, True, {'C1': 'post', 'W1': 'skip'}, False),
            ("every open finding marked Don't post", None, False, dont_post, True),
            ('one finding undecided', None, False, {'C1': 'skip'}, False),
        ]
        for n, (case, at, told, decisions, finished) in enumerate(cases):
            with self.subTest(case):
                page = self.page(f'outcome-{n}')
                if at:
                    posted(page, at, told)
                if decisions:
                    decide(page, **decisions)
                self.assertIs(reviews.finished(page), finished)

    def test_a_finding_a_re_review_fixed_does_not_count(self):
        data = support.sample_page('x', ref=self.REF)
        data['findings'][0]['rereview'] = {'status': 'fixed', 'at': self.REF}
        page = self.page('fixed', findings=data['findings'])
        decide(page, W1='skip')
        self.assertTrue(reviews.finished(page))

    def test_no_findings(self):
        page = self.page('no-findings', findings=[])
        decide(page)
        self.assertFalse(reviews.finished(page))

    def test_a_chat_reply_pending(self):
        page = self.page('chat-pending')
        decide(page, C1='skip', W1='skip')
        chat_pending(page)
        self.assertFalse(reviews.finished(page))

    def test_a_re_review_running(self):
        page = self.page('rereview-running')
        decide(page, C1='skip', W1='skip')
        write_json(rereview.state_path(page), {'status': 'reviewing', 'job': 'j-rr', 'pid': os.getpid(),
                                               'started': time.time(), 'from': self.REF, 'to': 'e5' * 20})
        self.assertFalse(reviews.finished(page))

    def test_drafts_not_posted_keep_it_open(self):
        for status in ('ready', 'failed', 'drafting', 'posting'):
            with self.subTest(status):
                page = self.page(f'drafts-{status}')
                decide(page, C1='skip', W1='skip')
                write_json(draft.state_path(page), {'status': status, 'job': 'j-d', 'pid': os.getpid(),
                                                    'started': time.time(), 'review': {'comments': []}})
                self.assertFalse(reviews.finished(page))

    def test_pages_that_are_never_finished(self):
        cases = {
            'fix mode': {'mode': 'fix'},
            'diff review': {'kind': 'diff'},
            'no PR': {'pr': None, 'title': 'Code review · commit d4d4d4d4', 'github': None},
            'working tree': {'ref': None},
        }
        for label, fields in cases.items():
            with self.subTest(label):
                page = name('never')
                data = support.sample_page(page, **{'ref': self.REF, **fields})
                if data['ref'] is None:
                    del data['ref']  # a working-tree review names no commit
                support.write_page(page, data)
                decide(page, C1='skip', W1='skip')
                self.assertFalse(reviews.finished(page))


class ReleaseTests(unittest.TestCase):
    """reviews.release_checkouts and store.release_checkout against a real repository and its worktrees."""

    def setUp(self):
        shutil.rmtree(paths.WORKTREES, ignore_errors=True)
        self.repo = Repo()
        self.log_start = len(log_text())

    def new_log(self) -> str:
        return log_text()[self.log_start:]

    def page(self, ref: str, label: str = 'release', **fields) -> str:
        page = name(label)
        support.write_page(page, self.repo.page(ref, page=page, github='https://github.com/acme/billing', **fields))
        return page

    def checkout(self, page: str) -> Path:
        path, snapshot = store.review_checkout(store.page_data(page))
        self.assertTrue(snapshot)
        return Path(path)

    def test_a_finished_page_gives_its_checkout_back_and_the_branch_stays(self):
        page = self.page(self.repo.c2)
        tree = self.checkout(page)
        self.assertEqual(head_ref(tree), B)
        decide(page, C1='skip', W1='skip')
        self.assertEqual(reviews.release_checkouts(page), [str(tree)])
        self.assertFalse(tree.exists())
        self.assertNotIn(str(tree), git(self.repo.clone, 'worktree', 'list'))
        self.assertEqual(rev(self.repo.clone, f'refs/heads/{B}'), self.repo.c2)

    def test_an_unfinished_page_keeps_its_checkout(self):
        page = self.page(self.repo.c2)
        tree = self.checkout(page)
        decide(page, C1='skip')
        self.assertEqual(reviews.release_checkouts(page), [])
        self.assertTrue(tree.exists())

    def test_a_released_checkout_is_built_again_at_the_same_path(self):
        page = self.page(self.repo.c2)
        tree = self.checkout(page)
        decide(page, C1='skip', W1='skip')
        reviews.release_checkouts(page)
        self.assertFalse(tree.exists())
        self.assertEqual(self.checkout(page), tree)
        self.assertEqual(rev(tree, 'HEAD'), self.repo.c2)
        self.assertEqual(head_ref(tree), B)

    def test_a_checkout_shared_with_an_unfinished_page_stays(self):
        done, other = self.page(self.repo.c2, 'shared-done'), self.page(self.repo.c2, 'shared-open')
        tree = self.checkout(done)
        decide(done, C1='skip', W1='skip')
        decide(other, C1='post')
        self.assertEqual(reviews.release_checkouts(done), [])
        self.assertTrue(tree.exists())
        decide(other, C1='skip', W1='skip')
        self.assertEqual(reviews.release_checkouts(done), [str(tree)])
        self.assertFalse(tree.exists())

    def test_the_old_head_goes_with_the_page_that_moved_off_it(self):
        page = self.page(self.repo.c2, rereviewed=[{'from': self.repo.c1, 'to': self.repo.c2}])
        old = paths.WORKTREES / self.repo.c1[:12]
        git(self.repo.clone, 'worktree', 'add', '-q', '--detach', str(old), self.repo.c1)
        new = self.checkout(page)
        decide(page, C1='skip', W1='skip')
        self.assertEqual(reviews.release_checkouts(page), sorted([str(old), str(new)]))
        self.assertFalse(old.exists())
        self.assertFalse(new.exists())

    def test_the_old_head_stays_while_a_page_still_on_it_is_unfinished(self):
        page = self.page(self.repo.c2, rereviewed=[{'from': self.repo.c1, 'to': self.repo.c2}])
        still = self.page(self.repo.c1, 'on-old-head')
        old = self.checkout(still)
        new = self.checkout(page)
        decide(page, C1='skip', W1='skip')
        self.assertEqual(reviews.release_checkouts(page), [str(new)])
        self.assertTrue(old.exists())

    def test_a_thread_folder_stays_while_its_reply_is_written_elsewhere(self):
        # A thread on an unfinished page runs in the finished page's old head: that folder is in use.
        page = self.page(self.repo.c2, rereviewed=[{'from': self.repo.c1, 'to': self.repo.c2}])
        old = paths.WORKTREES / self.repo.c1[:12]
        git(self.repo.clone, 'worktree', 'add', '-q', '--detach', str(old), self.repo.c1)
        other = self.page(self.repo.main, 'thread-elsewhere')
        chat_pending(other, str(old))
        decide(page, C1='skip', W1='skip')
        reviews.release_checkouts(page)
        self.assertTrue(old.exists())

    def test_a_worktree_with_uncommitted_changes_stays_and_is_logged_once(self):
        page = self.page(self.repo.c2)
        tree = self.checkout(page)
        (tree / 'wip.txt').write_text('unsaved')
        decide(page, C1='skip', W1='skip')
        for _ in range(3):
            self.assertEqual(reviews.release_checkouts(page), [])
        self.assertTrue((tree / 'wip.txt').exists())
        self.assertEqual(self.new_log().count(f'kept worktree {tree}: it has uncommitted changes'), 1)

    def test_a_worktree_with_commits_on_its_detached_head_stays(self):
        tree = paths.WORKTREES / self.repo.c2[:12]
        git(self.repo.clone, 'worktree', 'add', '-q', '--detach', str(tree), self.repo.c2)
        orphan = commit(tree, 'committed in the worktree')
        # Every page that uses it is finished: only the work in the folder keeps it.
        self.assertFalse(store.release_checkout(tree, lambda: True, str(self.repo.clone)))
        self.assertEqual(rev(tree, 'HEAD'), orphan)
        self.assertIn(f'kept worktree {tree}: its detached HEAD {orphan[:12]} has commits no branch holds',
                      self.new_log())

    def test_a_worktree_in_use_is_not_released(self):
        page = self.page(self.repo.c2)
        tree = self.checkout(page)
        decide(page, C1='skip', W1='skip')
        with store.worktree_lock(tree) as held:
            self.assertTrue(held)
            self.assertEqual(reviews.release_checkouts(page), [])
        self.assertTrue(tree.exists())

    def test_finished_is_checked_again_under_the_lock(self):
        page = self.page(self.repo.c2)
        tree = self.checkout(page)
        self.assertFalse(store.release_checkout(tree, lambda: False))
        self.assertTrue(tree.exists())

    def test_a_checkout_waits_for_the_lock(self):
        page = self.page(self.repo.c2)
        tree = paths.WORKTREES / self.repo.c2[:12]
        got = {}
        with store.worktree_lock(tree):
            worker = threading.Thread(target=lambda: got.update(path=store.review_checkout(store.page_data(page))))
            worker.start()
            worker.join(0.5)
            self.assertTrue(worker.is_alive())
            self.assertFalse(tree.exists())
        worker.join(30)
        self.assertEqual(got['path'], (str(tree), True))

    def test_prune_skips_a_worktree_in_use(self):
        trees = []
        for i, sha in enumerate((self.repo.main, self.repo.c1, self.repo.c2, commit(self.repo.clone, 'four'))):
            tree = paths.WORKTREES / sha[:12]
            git(self.repo.clone, 'worktree', 'add', '-q', '--detach', str(tree), sha)
            os.utime(tree, (i + 1, i + 1))
            trees.append(tree)
        oldest, next_oldest = trees[0], trees[1]
        with store.worktree_lock(oldest) as held:
            self.assertTrue(held)
            store.review_checkout(self.repo.page(commit(self.repo.clone, 'newest'), pr=None))
        self.assertTrue(oldest.exists())
        self.assertFalse(next_oldest.exists())


class TriggerTests(unittest.TestCase):
    """triage.cmd_job releases the page's checkout after any worker returns; a failure only reaches viewer.log."""

    def setUp(self):
        shutil.rmtree(paths.WORKTREES, ignore_errors=True)
        self.repo = Repo()
        self.log_start = len(log_text())

    def page(self, label: str, **fields) -> str:
        page = name(label)
        support.write_page(page, self.repo.page(self.repo.c2, page=page, github='https://github.com/acme/billing',
                                                **fields))
        return page

    def run_job(self, spec: dict) -> int:
        spec_path = support.SCRATCH / f"spec-{spec['job']}.json"
        spec_path.write_text(json.dumps(spec), encoding='utf-8')
        return triage.cmd_job(str(spec_path))

    def test_a_post_that_finishes_the_review_releases_its_checkout(self):
        page = self.page('trigger-post')
        tree = Path(store.review_checkout(store.page_data(page))[0])
        decide(page, C1='post', W1='skip')
        write_json(draft.state_path(page), {'status': 'posting', 'job': 'j-post', 'pid': os.getpid(),
                                            'started': time.time(), 'review_session': None, 'cwd': str(tree),
                                            'review': {'comments': []}})
        review = {'commit_id': self.repo.c2, 'body': 'b', 'event': 'COMMENT', 'comments': []}
        self.assertEqual(self.run_job({'kind': 'post', 'job': 'j-post', 'page': page, 'review': review,
                                       'posted': [{'finding': 'C1', 'in_body': True}]}), 0)
        st = draft.state(page)
        self.assertEqual(st['status'], 'posted')
        self.assertTrue(st.get('told'))
        self.assertFalse(tree.exists())
        self.assertIn(f'{page}: finished, removed its checkout {tree}', log_text()[self.log_start:])

    def test_a_chat_on_a_finished_page_rebuilds_the_checkout_then_gives_it_back(self):
        page = self.page('trigger-chat')
        tree = paths.WORKTREES / self.repo.c2[:12]
        decide(page, C1='skip', W1='skip')
        chat_pending(page)
        builds = []
        real = store.review_checkout

        def watched(data):
            out = real(data)
            builds.append(Path(out[0]).is_dir())
            return out

        with mock.patch.object(store, 'review_checkout', side_effect=watched):
            self.assertEqual(self.run_job({'kind': 'chat', 'job': 'j-chat', 'page': page, 'fid': 'C1', 'prompt': 'Why?',
                                           'resume': None, 'model': '', 'mode': 'finding', 'cwd': None}), 0)
        th = store.load_chat(page)['threads']['C1']
        self.assertIsNone(th['pending'])
        self.assertEqual(th['cwd'], str(tree))
        self.assertEqual(builds, [True])
        self.assertFalse(tree.exists())

    def test_a_job_on_an_unfinished_page_leaves_the_checkout(self):
        page = self.page('trigger-open')
        tree = Path(store.review_checkout(store.page_data(page))[0])
        decide(page, C1='post')
        chat_pending(page)
        self.run_job({'kind': 'chat', 'job': 'j-chat', 'page': page, 'fid': 'C1', 'prompt': 'Why?', 'resume': None,
                      'model': '', 'mode': 'finding', 'cwd': None})
        self.assertTrue(tree.exists())

    def test_a_failed_release_only_reaches_the_log(self):
        page = self.page('trigger-fails')
        with mock.patch.object(reviews, 'release_checkouts', side_effect=RuntimeError('boom')):
            self.assertEqual(self.run_job({'kind': 'none', 'job': 'j-none', 'page': page}), 0)
        self.assertIn(f'{page}: releasing its checkout failed: RuntimeError: boom', log_text()[self.log_start:])


class SaveTriggerTests(ServerTestCase):
    """The decisions PUT releases the checkout once every open finding is marked Don't post, after the answer."""

    def setUp(self):
        shutil.rmtree(paths.WORKTREES, ignore_errors=True)
        self.repo = Repo()

    def test_marking_the_last_finding_dont_post_releases_the_checkout(self):
        page = name('save-trigger')
        support.write_page(page, self.repo.page(self.repo.c2, page=page))
        tree = Path(store.review_checkout(store.page_data(page))[0])
        path = f'/api/decisions/{page}'
        self.assertEqual(request('PUT', path, {'findings': {'C1': {'status': 'skip'}}, 'rereviews': 0})[0], 200)
        time.sleep(0.3)
        self.assertTrue(tree.exists())
        self.assertEqual(request('PUT', path, {'findings': {'C1': {'status': 'skip'}, 'W1': {'status': 'skip'}},
                                               'rereviews': 0})[0], 200)
        support.wait_for(lambda: not tree.exists())

    def test_a_failed_release_does_not_fail_the_save(self):
        page = name('save-fails')
        support.write_page(page, self.repo.page(self.repo.c2, page=page))
        with mock.patch.object(reviews, 'release_checkouts', side_effect=RuntimeError('boom')):
            status, body = request('PUT', f'/api/decisions/{page}', {'findings': {'C1': {'status': 'skip'}},
                                                                    'rereviews': 0})
        self.assertEqual(status, 200)
        self.assertIs(body['ok'], True)


if __name__ == '__main__':
    unittest.main()
