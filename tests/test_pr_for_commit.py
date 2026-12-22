from __future__ import annotations

import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import json
import subprocess
import unittest
from unittest import mock

import render

REVIEWED, LATER, OTHER = '6e' * 20, '55' * 20, 'c3' * 20


def pull(number: int, head_sha: str, head_ref: str, default_branch: str = 'develop') -> dict:
    """One entry of `gh api repos/O/R/commits/SHA/pulls`, cut to the fields pr_for_commit reads."""
    return {'number': number, 'head': {'sha': head_sha, 'ref': head_ref, 'repo': {'default_branch': default_branch}}}


def lookup(pulls: list[dict], sha: str = REVIEWED) -> int | None:
    answer = subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(pulls), stderr='')
    with mock.patch('store.subprocess.run', return_value=answer):
        return render.pr_for_commit(support.WORK, sha, 'acme/billing')


class PrForCommitTest(unittest.TestCase):
    """render.pr_for_commit: which PR a saved report's reviewed commit belongs to."""

    def test_which_pr_holds_the_reviewed_commit(self):
        feature = 'feature/rounding'
        cases = [  # (case, the PRs gh lists for the commit, the PR picked)
            ('the PR whose head is the commit', [pull(4242, REVIEWED, feature)], 4242),
            # The author pushed after the review: GitHub still lists the PR for the commit, at a newer head.
            ('the PR whose head moved on after the review', [pull(4242, LATER, feature)], 4242),
            ('a release PR from the default branch is skipped', [pull(4300, REVIEWED, 'develop')], None),
            ('the feature PR wins over a release PR',
             [pull(4300, OTHER, 'develop'), pull(4242, LATER, feature)], 4242),
            ('two PRs at other heads are ambiguous',
             [pull(4242, LATER, feature), pull(4243, OTHER, 'feature/rounding-v2')], None),
        ]
        for case, pulls, number in cases:
            with self.subTest(case):
                self.assertEqual(lookup(pulls), number)

    def test_a_failed_lookup_finds_no_pr(self):
        failed = subprocess.CompletedProcess(args=[], returncode=1, stdout='', stderr='HTTP 404')
        with mock.patch('store.subprocess.run', return_value=failed):
            self.assertIsNone(render.pr_for_commit(support.WORK, REVIEWED, 'acme/billing'))


if __name__ == '__main__':
    unittest.main()
