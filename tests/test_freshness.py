"""freshness: a branch review against its local HEAD, what the new commits touch, the notes made from the cached check,
and a check when gh fails."""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import json
import unittest

import freshness
from support import git
from test_review_checkout import commit

GITHUB = 'https://github.com/acme/billing'


def finding(fid, *locations):
    return {'id': fid, 'locations': [{'path': p, 'start': s, 'end': e} for p, s, e in locations]}


def cached(page, **fields):
    """A page whose cached freshness check holds ``fields``."""
    support.write_page(page)
    freshness.cache_path(page).write_text(json.dumps(fields), encoding='utf-8')
    return page


class BranchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = support.SCRATCH / 'fresh-repo'
        cls.root.mkdir()
        git(cls.root, 'init', '-q', '-b', 'main')
        for name in ('edited.py', 'gone.py', 'same.py'):
            (cls.root / name).write_text(''.join(f'line {i}\n' for i in range(1, 21)))
        cls.ref = commit(cls.root, 'reviewed')
        git(cls.root, 'switch', '-q', '-c', 'other')
        cls.other = commit(cls.root, 'elsewhere')
        git(cls.root, 'switch', '-q', 'main')
        (cls.root / 'edited.py').write_text(''.join(f'line {i}\n' for i in range(1, 21)).replace('line 5\n', 'five\n'))
        cls.first = commit(cls.root, 'edit line 5')
        (cls.root / 'gone.py').unlink()
        cls.head = commit(cls.root, 'drop gone.py')

    def check(self, ref, github=None):
        return freshness._check_branch(str(self.root), ref, github)

    def test_at_head_it_is_current(self):
        self.assertEqual(self.check(self.head), {'status': 'current', 'head': self.head, 'new_commits': []})

    def test_behind_lists_the_new_commits_oldest_first(self):
        result = self.check(self.ref, GITHUB)
        self.assertEqual((result['status'], result['head']), ('behind', self.head))
        self.assertEqual([(c['sha'], c['title'], c['url']) for c in result['new_commits']],
                         [(sha, title, f'{GITHUB}/commit/{sha}') for sha, title in
                          ((self.first, 'edit line 5'), (self.head, 'drop gone.py'))])
        self.assertEqual(result['compare_url'], f'{GITHUB}/compare/{self.ref}...{self.head}')
        local = self.check(self.ref)
        self.assertEqual((local['compare_url'], local['new_commits'][0]['url']), (None, None))

    def test_a_head_without_the_reviewed_commit_is_unknown(self):
        result = self.check(self.other)
        self.assertEqual((result['status'], result['head']), ('unknown', self.head))
        self.assertIn('does not contain the reviewed commit', result['reason'])

    def test_affected_says_the_worst_thing_that_happened_to_each_finding(self):
        findings = [finding('lines', ('edited.py', 5, 6)), finding('file', ('edited.py', 12, 12)),
                    finding('deleted', ('edited.py', 5, 5), ('gone.py', 1, 1)), finding('same', ('same.py', 1, 2))]
        affected = freshness._affected(str(self.root), self.ref, self.head, findings)
        self.assertEqual({k: v['kind'] for k, v in affected.items()},
                         {'lines': 'lines', 'file': 'file', 'deleted': 'deleted'})
        self.assertEqual(affected['deleted']['locations'],
                         [{'path': 'edited.py', 'kind': 'lines'}, {'path': 'gone.py', 'kind': 'deleted'}])
        self.assertEqual(freshness._affected(str(self.root), self.ref, self.head, [finding('none')]), {})

    def test_check_of_a_branch_page_is_cached_with_what_it_touches(self):
        page = 'fresh-branch'
        support.write_page(page, support.sample_page(page, pr=None, ref=self.ref, repo_root=str(self.root),
                                                     findings=[finding('C1', ('edited.py', 5, 5))]))
        result = freshness.check(page, force=True)
        self.assertEqual((result['status'], result['ref'], result['affected']['C1']['kind']),
                         ('behind', self.ref, 'lines'))
        self.assertEqual(freshness.load_cached(page), result)

    def test_check_when_gh_fails_is_unknown(self):
        page = 'fresh-gh-fails'
        support.write_page(page, support.sample_page(page, ref=self.ref, repo_root=str(self.root)))
        with support.env(STUB_GH_FAIL=1):
            result = freshness.check(page, force=True)
        self.assertEqual({k: v for k, v in result.items() if k != 'checked_at'},
                         {'status': 'unknown', 'reason': 'Could not reach GitHub for PR #4242.', 'ref': self.ref})
        self.assertIsNone(freshness.heads_up(page))


class NotesTest(unittest.TestCase):
    def test_heads_up(self):
        ref, head = 'a' * 40, 'b' * 40
        affected = {'C1': {'kind': 'lines'}, 'W1': {'kind': 'deleted'}, 'S1': {'kind': 'file'}}
        cases = [
            ({'status': 'behind', 'new_commits': [1], 'affected': affected},
             f'Heads-up: the PR has 1 newer commit than the reviewed code ({"a" * 10} → {"b" * 10}). Findings on '
             'changed code: C1 (flagged lines changed), W1 (file deleted), S1 (same file changed). Re-check them '
             'against the new head before posting.'),
            ({'status': 'behind', 'new_commits': [1, 2]},
             f'Heads-up: the PR has 2 newer commits than the reviewed code ({"a" * 10} → {"b" * 10}). None of the '
             "findings' files changed."),
            ({'status': 'rewritten'},
             f'Heads-up: the PR was force-pushed since the review; the reviewed commit {"a" * 10} is no longer in it '
             f"(head is now {'b' * 10}). None of the findings' files changed."),
            ({'status': 'current'}, None), ({'status': 'unknown'}, None)]
        for i, (fields, expected) in enumerate(cases):
            with self.subTest(fields=fields):
                self.assertEqual(freshness.heads_up(cached(f'heads-{i}', ref=ref, head=head, **fields)), expected)
        self.assertIsNone(freshness.heads_up('heads-never-checked'))

    def test_pr_note(self):
        mine = {'state': 'APPROVED', 'at': '2026-10-18T12:00:00Z', 'commit': 'c' * 40, 'covers_head': True}
        cases = [
            ({'state': 'MERGED', 'mine': mine}, ['PR #7 is already merged']),
            ({'state': 'CLOSED'}, ['PR #7 is already closed']),
            ({'state': 'OPEN', 'mine': mine},
             ['already approved PR #7 on 2026-10-18 12:00:00 UTC', f'(commit {"c" * 10}, the current head)',
              'event COMMENT', 'do not approve again']),
            ({'mine': {**mine, 'covers_head': False, 'new_since': 1}}, ['1 commit ago']),
            ({'mine': {**mine, 'covers_head': False, 'new_since': 2, 'state': 'CHANGES_REQUESTED'}},
             ['already requested changes on PR #7', '2 commits ago']),
            ({'mine': {**mine, 'covers_head': False, 'new_since': None}}, ['a commit the PR no longer holds']),
            ({'state': 'OPEN', 'mine': None}, None), ({'pr': None, 'state': 'MERGED'}, None)]
        for i, (fields, parts) in enumerate(cases):
            with self.subTest(fields=fields):
                note = freshness.pr_note(cached(f'note-{i}', **{'pr': 7, **fields}))
                if parts is None:
                    self.assertIsNone(note)
                for part in parts or []:
                    self.assertIn(part, note)


if __name__ == '__main__':
    unittest.main()
