"""Background job workers, run for real against the claude and gh stubs (tests/stubs): side chats, drafts, stops."""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import json
import os
import shutil
import signal
import subprocess
import unittest

import chat
import draft
import freshness
import jobs
import store

A, B, C = 'a1' * 20, 'b2' * 20, 'c3' * 20  # the gh stub's PR: A is the reviewed commit, B and C come after it
READY_ANSWER = {
    'body': 'Overall fine.', 'event': 'COMMENT',
    'comments': [{'finding': 'C1', 'path': 'src/app/billing.py', 'line': 42, 'level': 'must-fix',
                  'body': '**Must-fix:** Round the total.'}],
}
EXPECTED_REVIEW = {
    'body': 'Overall fine.', 'event': 'COMMENT',
    'comments': [{'finding': 'C1', 'title': 'Total is not rounded', 'path': 'src/app/billing.py', 'line': 42,
                  'start_line': None, 'level': 'must-fix', 'body': 'Round the total.', 'own': False, 'in_diff': True}],
}


def settled_thread(page, fid):
    """The thread once its reply is in (its pending is cleared), else None."""
    th = (store.load_chat(page).get('threads') or {}).get(fid)
    return th if th and th.get('pending') is None else None


def finished_draft(page):
    """The page's draft state once it is no longer drafting, else None."""
    st = draft.state(page)
    return st if st and st['status'] != 'drafting' else None


def stepped_draft(page):
    """The draft state's steps once the worker has recorded its tool call, else None."""
    return (draft.state(page) or {}).get('steps') or None


class JobWorkerTests(unittest.TestCase):
    def setUp(self):
        support.fake_session()

    def kill_later(self, pid, job):
        """Stop a worker's process group when the test ends, if the pid is still that job's worker."""
        self.addCleanup(jobs.kill_group, pid, job)

    def page(self, name):
        support.write_page(name, support.sample_page(name, session_id=support.SESSION, review_session=support.SESSION))
        return name

    def reply(self, page, message='Why is this critical?'):
        """Ask the side chat on finding C1 and wait for the reply; returns the thread."""
        code, body = chat.start(page, 'C1', message)
        self.assertEqual(code, 202)
        pending = body['thread']['pending']
        self.kill_later(pending['pid'], pending['job'])
        return support.wait_for(lambda: settled_thread(page, 'C1'))

    def start_draft(self, page, **env_values):
        """Start a draft with these environment variables set; the worker inherits them when it is spawned."""
        with support.env(**env_values):
            code, st = draft.start(page, store.page_data(page), 'Draft it.', 'v1', {})
        if st.get('pid'):
            self.kill_later(st['pid'], st['job'])
        return code, st

    def ready_draft(self, page, **env_values):
        """A draft the stub answers with READY_ANSWER; returns the finished state."""
        answer = support.SCRATCH / f'{page}-answer.json'
        answer.write_text(json.dumps(READY_ANSWER), encoding='utf-8')
        code, _ = self.start_draft(page, STUB_CLAUDE_STRUCTURED=answer,
                                   STUB_CLAUDE_ARGS=support.SCRATCH / f'{page}-args.jsonl', **env_values)
        self.assertEqual(code, 202)
        return support.wait_for(lambda: finished_draft(page))

    def kill_draft(self, page):
        """Start a draft that sleeps, wait for its first step, then SIGKILL its process group; returns its pid."""
        code, st = self.start_draft(page, STUB_CLAUDE_SLEEP='30')
        self.assertEqual(code, 202)
        support.wait_for(lambda: stepped_draft(page))
        os.killpg(st['pid'], signal.SIGKILL)
        support.wait_for(lambda: not jobs.alive(st['pid']))
        return st['pid']

    def check_pr(self):
        return freshness._check_pr(str(support.WORK), 4242, A, 'https://github.com/acme/billing')

    def test_stubs_come_first_on_path(self):
        self.assertEqual(shutil.which('claude'), str(support.STUBS / 'claude'))
        self.assertEqual(shutil.which('gh'), str(support.STUBS / 'gh'))

    def test_a_chat_reply_from_the_stub_is_kept_in_the_thread_and_on_disk(self):
        page = self.page('jobs-chat')
        th = self.reply(page)
        self.assertEqual(th['claude_session'], 'stub-session-0001')
        self.assertEqual(th['messages'][0]['role'], 'user')  # the user's message stays first
        self.assertEqual(th['messages'][0]['text'], 'Why is this critical?')
        last = th['messages'][-1]
        self.assertEqual(last['role'], 'claude')
        self.assertEqual(last['text'], 'Stub reply.')
        self.assertEqual(last['steps'], ['Reading billing.py'])
        self.assertIs(last['error'], False)
        self.assertEqual(last['model'], 'stub-model')
        self.assertEqual(last['cost'], 0.0123)
        self.assertEqual(last['context_tokens'], 120)
        saved = json.loads((support.OUT / page / 'chat.json').read_text(encoding='utf-8'))['threads']['C1']
        self.assertEqual(saved['messages'][-1]['text'], 'Stub reply.')
        self.assertEqual(saved['claude_session'], 'stub-session-0001')

    def test_a_draft_ends_ready_with_the_review_of_the_structured_output(self):
        page = self.page('jobs-draft-ready')
        st = self.ready_draft(page)
        self.assertEqual(st['status'], 'ready')
        self.assertEqual(st['fork'], 'stub-session-0001')
        self.assertEqual(st['steps'], ['Reading billing.py'])
        self.assertEqual(st['review'], EXPECTED_REVIEW)
        self.assertEqual(st['usage'], {'context': 'fresh', 'tokens_read': 120, 'cached': 0, 'output_tokens': 30,
                                       'cost_usd': 0.0123})
        saved = json.loads((support.OUT / page / 'drafts.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['status'], 'ready')
        self.assertEqual(saved['review'], EXPECTED_REVIEW)
        # By default it runs in a fresh session, within its turn limit.
        args = self.args_of(page)
        self.assertNotIn('--resume', args)
        self.assertNotIn('--fork-session', args)
        self.assertEqual(args[args.index('--max-turns') + 1], '40')
        self.assertEqual((st['context'], st['status']), ('fresh', 'ready'))

    def args_of(self, page):
        return json.loads((support.SCRATCH / f'{page}-args.jsonl').read_text(encoding='utf-8').splitlines()[0])

    def test_draft_forks_the_review_session_with_resume_in_fork_context(self):
        page = self.page('jobs-draft-fork')
        st = self.ready_draft(page, FINDING_VIEWER_DRAFT_CONTEXT='fork')
        args = self.args_of(page)
        self.assertIn('-p', args)
        self.assertEqual(args[args.index('--resume') + 1], 'sess-0001-aaaa')
        self.assertIn('--fork-session', args)
        self.assertEqual(st['context'], 'fork')

    def test_the_page_button_can_ask_for_a_fork_whatever_the_setting(self):
        page = self.page('jobs-draft-chosen')
        with support.env(STUB_CLAUDE_SLEEP='30'):
            code, st = draft.start(page, store.page_data(page), 'Draft it.', 'v1', {}, 'fork')
        self.kill_later(st['pid'], st['job'])
        self.assertEqual((code, st['context']), (202, 'fork'))

    def test_a_fresh_draft_needs_no_review_transcript_and_a_fork_does(self):
        name = 'jobs-draft-no-transcript'
        support.write_page(name, support.sample_page(name, session_id='sess-gone-0000'))
        code, body = draft.start(name, store.page_data(name), 'Draft it.', 'v1', {}, 'fork')
        self.assertEqual(code, 409)
        self.assertIn('Draft in a new session instead', body['error'])
        st = self.ready_draft(name)
        self.assertEqual((st['status'], st['review_session']), ('ready', 'sess-gone-0000'))

    def test_a_running_draft_can_be_stopped(self):
        page = self.page('jobs-draft-stop')
        code, st = self.start_draft(page, STUB_CLAUDE_SLEEP='30')
        self.assertEqual(code, 202)
        self.assertEqual(st['status'], 'drafting')
        self.assertIsInstance(st['pid'], int)
        pid = st['pid']
        support.wait_for(lambda: stepped_draft(page))
        self.assertEqual(draft.stop(page), (200, {'ok': True, 'stopped': True}))
        st = draft.state(page)
        self.assertEqual(st['status'], 'failed')
        self.assertIs(st['stopped'], True)
        self.assertEqual(st['error'], 'Stopped by you.')
        self.assertEqual(draft.activity(st)[0]['state'], 'stopped')  # as the panel shows it
        support.wait_for(lambda: not jobs.alive(pid))
        self.assertIs(jobs.alive(pid), False)

    def test_a_dead_worker_reads_as_failed_on_the_next_state_read(self):
        page = self.page('jobs-draft-dead')
        pid = self.kill_draft(page)
        drafts = support.OUT / page / 'drafts.json'
        self.assertEqual(json.loads(drafts.read_text(encoding='utf-8'))['status'], 'drafting')  # not read yet
        st = draft.state(page)
        self.assertEqual(st['status'], 'failed')
        self.assertEqual(json.loads(drafts.read_text(encoding='utf-8'))['status'], 'failed')
        self.assertEqual(st['error'], f'The drafting process stopped (pid {pid}).')
        self.assertEqual(draft.activity(st)[0]['state'], 'failed')  # as the panel shows it

    def test_viewer_login_comes_from_gh_api_user(self):
        self.assertEqual(freshness.viewer_login(), 'stub-reviewer')

    def test_a_pr_behind_reads_its_new_commits_and_my_review(self):
        r = self.check_pr()
        self.assertEqual(r['status'], 'behind')
        self.assertEqual(r['state'], 'OPEN')
        self.assertEqual(r['head'], C)
        self.assertEqual([c['sha'] for c in r['new_commits']], [B, C])  # the commits after the reviewed one
        self.assertEqual(r['new_commits'][1]['author'], 'Dev One')
        self.assertEqual(r['new_commits'][0]['url'], f'https://github.com/acme/billing/pull/4242/commits/{B}')
        self.assertEqual(r['mine'], {'state': 'CHANGES_REQUESTED', 'at': '2026-10-18T12:00:00Z', 'commit': A,
                                     'new_since': 2, 'covers_head': False})
        self.assertIs(r['done'], False)
        self.assertEqual(r['compare_url'], f'https://github.com/acme/billing/compare/{A}...{C}')

    def test_gh_stub_refuses_unknown_calls(self):
        r = subprocess.run(['gh', 'repo', 'clone', 'acme/billing'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)


if __name__ == '__main__':
    unittest.main()
