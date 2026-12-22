import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import json
import unittest
from unittest import mock

import claude_cli
import draft
import jobs
import store
import triage

PATH = 'src/app/billing.py'
DIFF = {'files': {PATH: {'hunks': [[10, 14], [41, 42]]}}}


class WithoutLevelTest(unittest.TestCase):
    def test_which_opening_labels_are_stripped(self):
        cases = [  # (case, body, without its level)
            ('bold label with colon', '**Must-fix:** Round the total.', 'Round the total.'),
            ('bracketed label', '[Nit] spacing', 'spacing'),
            ('plain opening word is kept', 'Nit picking aside, fine.', 'Nit picking aside, fine.'),
            ('bold label without colon', '**Should-fix** handle None', 'handle None'),
            ('plain label with colon', 'Suggestion: use a set', 'use a set'),
            ('underscore bold label', '__Question:__ why?', 'why?'),
            ('kept when nothing would be left', '**Nit:**', '**Nit:**'),
            ('lowercase word without label marks is kept', 'question why this?', 'question why this?'),
            ('lowercase spaced label and surrounding spaces', '  **must fix**: x', 'x'),
            ('no label at all', 'Round the total.', 'Round the total.'),
        ]
        for case, body, expected in cases:
            with self.subTest(case):
                self.assertEqual(draft.without_level(body), expected)


class WithLevelTest(unittest.TestCase):
    def test_how_the_level_opens_a_body(self):
        cases = [  # (case, level, body, result); a Markdown block goes on its own line
            ('text on the same line', 'must-fix', 'Round it.', '**Must-fix:** Round it.'),
            ('code fence', 'nit', '```py\nx\n```', '**Nit:**\n\n```py\nx\n```'),
            ('tilde fence', 'nit', '~~~\nx\n~~~', '**Nit:**\n\n~~~\nx\n~~~'),
            ('bullet list', 'question', '- a list', '**Question:**\n\n- a list'),
            ('table', 'suggestion', '| a | b |', '**Suggestion:**\n\n| a | b |'),
            ('numbered list', 'should-fix', '1. first', '**Should-fix:**\n\n1. first'),
            ('heading', 'nit', '# Title', '**Nit:**\n\n# Title'),
            ('quote', 'nit', '> quoted', '**Nit:**\n\n> quoted'),
            ('a dash inside a line starts no block', 'nit', 'x - not a list', '**Nit:** x - not a list'),
            ('empty level', '', 'plain', 'plain'),
            ('unknown level', 'bogus', 'plain', 'plain'),
            ('a severity without a level', 'finding', 'plain', 'plain'),
        ]
        for case, level, body, expected in cases:
            with self.subTest(case):
                self.assertEqual(draft.with_level(level, body), expected)

    def test_without_level_undoes_with_level(self):
        self.assertEqual(draft.without_level(draft.with_level('must-fix', 'Round it.')), 'Round it.')


class InDiffTest(unittest.TestCase):
    def test_which_lines_are_in_a_hunk(self):
        cases = [  # (case, data, path, line, the other end of the range or None, inside)
            ('before the first hunk', DIFF, PATH, 9, None, False),
            ('first line of a hunk', DIFF, PATH, 10, None, True),
            ('last line of a hunk', DIFF, PATH, 14, None, True),
            ('after a hunk', DIFF, PATH, 15, None, False),
            ('in the second hunk', DIFF, PATH, 41, None, True),
            ('range starting before the hunk', DIFF, PATH, 12, 9, False),
            ('range inside one hunk', DIFF, PATH, 13, 11, True),
            ('range across two hunks', DIFF, PATH, 41, 14, False),
            ('file not in the diff', DIFF, 'src/app/other.py', 10, None, False),
            ('data without files', {}, 'x', 1, None, False),
        ]
        for case, data, path, line, other, inside in cases:
            with self.subTest(case):
                self.assertIs(draft.in_diff(data, path, line, *([] if other is None else [other])), inside)


class ContextTest(unittest.TestCase):
    """draft.context: fresh (the default) needs no review transcript and quotes every finding to post in full; fork
    reads the review session again and is quoted only what a re-review changed or added since."""

    def page(self, **fields):
        return support.sample_page('20261109-100000-draft-context', **{'session_id': 'sess-gone-0000', **fields})

    def test_fresh_is_the_default_and_a_page_with_a_pr_can_draft_without_its_transcript(self):
        self.assertEqual(draft.context(), 'fresh')
        self.assertTrue(draft.can_draft(self.page()))
        self.assertFalse(draft.can_draft(self.page(pr=None)))

    def test_a_fresh_prompt_says_it_has_not_seen_the_review_and_quotes_the_findings_to_post(self):
        prompt = draft.build_prompt(self.page(), 'To post:\n- C1', [], ['C1'], 'fresh')
        self.assertTrue(prompt.startswith('You are drafting the GitHub review comments of PR #4242'))
        self.assertIn('- C1 [Critical] Total is not rounded\n  at src/app/billing.py:42\n  Round before summing.', prompt)
        self.assertNotIn('Hoist it.', prompt)  # W1 is not to post
        self.assertTrue(prompt.endswith('To post:\n- C1'))

    def test_a_fork_prompt_quotes_only_what_a_rereview_changed_or_added(self):
        data = self.page()
        data['findings'][1]['rereview'] = {'status': 'new'}
        prompt = draft.build_prompt(data, 'To post:', ['heads up'], ['C1', 'W1'], 'fork')
        self.assertTrue(prompt.startswith(draft.PROMPT))
        self.assertNotIn('Round before summing.', prompt)
        self.assertIn('a re-review changed or added after your review', prompt)
        self.assertIn('Hoist it.', prompt)
        self.assertTrue(prompt.endswith('To post:\nheads up'))

    def test_the_view_says_a_fork_cannot_run_without_the_transcript(self):
        v = draft.view(self.page())
        self.assertEqual((v['context'], v['fork_ok']), ('fresh', False))
        self.assertIn('Draft in a new session instead', v['fork_why'])
        self.assertNotIn('context_tokens', v)

    def test_the_view_gives_what_a_fork_reads_again(self):
        support.fake_session('sess-draft-ctx-01')
        v = draft.view(self.page(session_id='sess-draft-ctx-01'))
        self.assertIs(v['fork_ok'], True)
        self.assertIn('context_tokens', v)  # None: the fake transcript holds no answer yet


class LimitsTest(unittest.TestCase):
    """draft.max_turns and draft.max_budget_usd: the flags a draft gets, and the error when it stops at one."""

    def test_the_default_caps_turns_and_not_spending(self):
        self.assertEqual(claude_cli.limit_args('draft'), ['--max-turns', '40'])

    def test_a_budget_is_passed_and_zero_turns_is_no_limit(self):
        with support.env(FINDING_VIEWER_DRAFT_MAX_TURNS='0', FINDING_VIEWER_DRAFT_MAX_BUDGET_USD='0.5'):
            self.assertEqual(claude_cli.limit_args('draft'), ['--max-budget-usd', '0.5'])

    def test_a_draft_that_stopped_at_a_limit_says_which_setting(self):
        error = claude_cli.limit_error('draft', 'Drafting', {'subtype': 'error_max_turns'}, 'error_max_turns')
        self.assertEqual(error, 'Drafting stopped at its turn limit (draft.max_turns) before it answered. Raise the '
                                'limit, or set it to 0 for none, and start again.')


class TellPostedTest(unittest.TestCase):
    """After a post, the review session is told where every approved finding went: inline, in the review body, or
    missing. Runs the real post and tell with the stub gh; only the session lookups and the delivery are faked."""

    def tell(self, name: str, approved: list[str], drafted: list[tuple[str, int]]) -> str:
        data = support.sample_page(name, ref='c3' * 20)
        support.write_page(name, data)
        store.decisions_path(name).write_text(json.dumps(
            {'findings': {fid: {'status': 'post'} for fid in approved}}), encoding='utf-8')
        comments = [{'finding': fid, 'path': 'src/app/billing.py', 'line': line, 'level': '', 'body': f'About {fid}.'}
                    for fid, line in drafted]
        jobs.write_json(draft.state_path(name), {
            'status': 'ready', 'review_session': 'sess-review', 'fork': 'sess-fork', 'cwd': str(support.WORK),
            'review': {'body': 'Summary.', 'event': 'COMMENT', 'comments': comments}})
        spawned, sent = [], []
        with mock.patch.object(draft.jobs, 'spawn', lambda spec: spawned.append(spec) or 1), \
                mock.patch.object(draft.sessions, 'live_session',
                                  lambda sid: {'name': 'review-1'} if sid == 'sess-review' else None), \
                mock.patch.object(draft.sessions, 'delete_session', lambda *a, **k: None), \
                mock.patch.object(draft.send, 'deliver',
                                  lambda to, msg, *a: sent.append(msg) or {'ok': True, 'error': None}):
            status, _ = draft.post(name, data, {'event': 'COMMENT', 'body': 'Summary.', 'comments': comments})
            self.assertEqual(status, 202)
            draft.run_post(spawned[0], lambda page: None)
        self.assertEqual(len(sent), 1)
        return sent[0]

    def test_a_mixed_post_lists_the_inline_and_the_body_findings(self):
        # Hunk 38-45: C1 on line 42 goes inline, W1 on line 10 goes in the review body.
        msg = self.tell('20261124-100000-tell-mixed', ['C1', 'W1'], [('C1', 42), ('W1', 10)])
        self.assertIn('1 inline comments and 1 findings in the review body', msg)
        self.assertIn('Approved 2: inline C1; body W1; missing none.', msg)
        self.assertNotIn('Not in the posted review', msg)

    def test_an_approved_finding_in_neither_group_is_named_missing_first(self):
        msg = self.tell('20261124-100001-tell-missing', ['C1', 'W1'], [('C1', 42)])
        self.assertTrue(msg.startswith('Not in the posted review: W1, approved on the page.\n'), msg)
        self.assertIn('Approved 2: inline C1; body none; missing W1.', msg)


class ChosenContextTest(unittest.TestCase):
    """The page's buttons name the context; anything else is refused before a run starts."""

    def test_fork_fresh_or_nothing(self):
        self.assertEqual(triage.chosen_context({'context': 'fork'}), ('fork', None))
        self.assertEqual(triage.chosen_context({}), (None, None))
        self.assertEqual(triage.chosen_context({'context': 'both'}), (None, 'context must be fork or fresh'))


if __name__ == '__main__':
    unittest.main()
