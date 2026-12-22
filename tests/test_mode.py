"""The page's mode: post (Post / Don't post) or fix (Fix / Won't fix), decided when the page is built and switched by
the reviewer on the page."""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import json
import unittest
from unittest import mock

import render
import reviews
import store
import triage


class BuiltModeTest(unittest.TestCase):
    """render.review_mode: what the page is built with."""

    def test_the_mode_a_page_is_built_with(self):
        cases = [  # (case, PR, its author, who gh says you are, mode)
            ('no PR', None, None, None, 'fix'),
            ('a PR you opened', 12, 'me', 'me', 'fix'),
            ("someone else's PR", 12, 'other', 'me', 'post'),
            ('gh cannot say who you are', 12, 'other', None, 'post'),
            ('the author is unknown', 12, None, 'me', 'post'),
            ('neither side is known', 12, None, None, 'post'),
        ]
        for case, pr, author, login, mode in cases:
            with self.subTest(case), mock.patch('render.freshness.viewer_login', return_value=login):
                self.assertEqual(render.review_mode(pr, author), mode)


class EffectiveModeTest(unittest.TestCase):
    """store.review_mode: the reviewer's choice, else the built mode, else a guess for a page built before modes."""

    def test_the_mode_in_force(self):
        built = {'pr': 12, 'mode': 'post'}
        cases = [  # (case, page data, decisions, mode)
            ("the reviewer's choice wins", built, {'mode': 'fix'}, 'fix'),
            ('built post, no choice', built, {}, 'post'),
            ('built fix, no decisions', {'pr': 12, 'mode': 'fix'}, None, 'fix'),
            ('a word outside the modes is ignored', built, {'mode': 'both'}, 'post'),
            ('no PR and nothing said', {}, {}, 'fix'),
            ('no PR is fix whatever was said', {'mode': 'post'}, {'mode': 'post'}, 'fix'),
            ('an old PR page', {'pr': 12}, {'findings': {'W1': {'status': 'post'}}}, 'post'),
            ('an old PR page with a finding marked fix', {'pr': 12}, {'findings': {'W1': {'status': 'fix'}}}, 'fix'),
        ]
        for case, data, decisions, mode in cases:
            with self.subTest(case):
                self.assertEqual(store.review_mode(data, decisions), mode)


class RoutesFollowTheModeTest(unittest.TestCase):
    """Draft comments and posting only in post mode; the page's mode is in /api/handoff."""

    def page(self, name, mode, dec_mode=None):
        support.write_page(name, support.sample_page(name, mode=mode))
        dec = {'findings': {'C1': {'status': 'post', 'note': ''}}, **({'mode': dec_mode} if dec_mode else {})}
        store.decisions_path(name).write_text(json.dumps(dec), encoding='utf-8')
        return name

    def test_drafting_and_posting_in_fix_mode_are_refused(self):
        cases = [  # (case, page name, built mode, the reviewer's mode, route, its other arguments)
            ('drafting in fix mode', 'draft', 'fix', None, triage.draft_review, ()),
            ('drafting after a switch to fix', 'switched', 'post', 'fix', triage.draft_review, ()),
            ('posting in fix mode', 'post', 'fix', None, triage.post_drafts, ({},)),
        ]
        for n, (case, slug, mode, dec_mode, route, args) in enumerate(cases):
            with self.subTest(case):
                code, body = route(self.page(f'20261108-10000{n}-mode-{slug}', mode, dec_mode), *args)
                self.assertEqual(code, 409)
                self.assertIn('fix mode', body['error'])

    def test_handoff_says_the_mode_in_force(self):
        with mock.patch('triage.freshness.viewer_login', return_value='me'):
            self.assertEqual(triage.handoff(self.page('20261108-100004-mode-handoff', 'post', 'fix'))['mode'], 'fix')


class ListCountsTest(unittest.TestCase):
    """The list of reviews counts decisions in the page's mode and says the mode."""

    def row(self, name, mode, statuses, dec_mode=None):
        support.write_page(name, support.sample_page(name, mode=mode))
        dec = {'findings': dict(zip(('C1', 'W1'), ({'status': s} for s in statuses))),
               **({'mode': dec_mode} if dec_mode else {})}
        store.decisions_path(name).write_text(json.dumps(dec), encoding='utf-8')
        return next(r for r in reviews.list_reviews() if r['page'] == name)

    def test_post_mode_does_not_count_a_stored_fix(self):
        r = self.row('20261108-100011-list-post', 'post', ['post', 'fix'])
        self.assertEqual((r['mode'], r['post'], r['fix']), ('post', 1, 0))

    def test_fix_mode_does_not_count_a_stored_post(self):
        r = self.row('20261108-100012-list-fix', 'post', ['post', 'fix'], 'fix')
        self.assertEqual((r['mode'], r['post'], r['fix']), ('fix', 0, 1))


if __name__ == '__main__':
    unittest.main()
