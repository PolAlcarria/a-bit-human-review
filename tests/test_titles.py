import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import shutil
import unittest

import hook
import store
import titles


class CodeTitleTest(unittest.TestCase):
    def test_what_a_code_review_is_named_after(self):
        cases = [  # (case, arguments, what follows 'Code review · ')
            ('a PR wins over branch and commit', {'pr': 42, 'branch': 'feat', 'commit': '1a2b3c4d5e'}, 'PR #42'),
            ('a pinned commit wins over the branch', {'branch': 'feat', 'commit': '1a2b3c4d5e6f'}, 'commit 1a2b3c4d'),
            ('the branch', {'branch': 'feature/rounding'}, 'feature/rounding'),
            ('a detached head falls back to the folder', {'branch': 'HEAD', 'fallback': 'billing'}, 'billing'),
            ('no repository and no folder', {'branch': '', 'fallback': ''}, 'working tree'),
        ]
        for case, arguments, name in cases:
            with self.subTest(case):
                self.assertEqual(titles.code_title(**arguments), f'Code review · {name}')


class DiffTitleTest(unittest.TestCase):
    def test_the_branch_or_on_a_detached_head_the_commit(self):
        self.assertEqual(titles.diff_title('feat', '1a2b3c4d5e'), 'Diff review · feat')
        self.assertEqual(titles.diff_title('HEAD', '1a2b3c4d5e'), 'Diff review · commit 1a2b3c4d')


class PageTitleTest(unittest.TestCase):
    """Every source, and pages of older versions (no ``branch``), end up under the same rule."""

    def test_the_title_a_stored_page_reads_as(self):
        pr_title = 'Code review · PR #4242'
        cases = [  # (case, fields of the page, title)
            *((f'an old title: {old}', {'title': old}, pr_title) for old in
              ('Code review · billing PR #4242', pr_title, 'Code review findings', 'Review of the billing changes')),
            ('a branch review without a PR', {'title': 'Code review findings', 'pr': None},
             'Code review · feature/rounding'),
            ('a pinned commit without a PR',
             {'title': '# My report', 'pr': None, 'ref': '1a2b3c4d5e6f', 'ref_label': 'commit 1a2b3c4d'},
             'Code review · commit 1a2b3c4d'),
            ('the branch field wins over the label',
             {'pr': None, 'branch': 'main', 'ref_label': 'working tree (other)'}, 'Code review · main'),
        ]
        for case, fields, title in cases:
            with self.subTest(case):
                self.assertEqual(titles.page_title(support.sample_page('p', **fields)), title)

    def test_a_diff_review(self):
        for label, ref in (('working tree (feat)', None), ('commit 1a2b3c4d (feat)', '1a2b3c4d5e')):
            data = {'kind': 'diff', 'title': 'whatever', 'pr': None, 'ref': ref, 'ref_label': label}
            self.assertEqual(titles.page_title(data), 'Diff review · feat', label)

    def test_it_is_stable(self):
        data = support.sample_page('p', pr=None)
        once = titles.page_title(data)
        self.assertEqual(titles.page_title({**data, 'title': once}), once)


class StoredPageTest(unittest.TestCase):
    def test_page_data_reads_an_old_title_under_the_rule(self):
        name = '20261001-120000-old-title'
        support.write_page(name, support.sample_page(name, title='Code review · billing PR #4242'))
        self.addCleanup(shutil.rmtree, support.OUT / name, True)
        self.assertEqual(store.page_data(name)['title'], 'Code review · PR #4242')


class HookTitleTest(unittest.TestCase):
    def test_report_findings_gets_a_branch_title_not_a_fixed_one(self):
        tool = {'input': {'findings': [{'file': 'a.py', 'line': 3, 'summary': 'Bug'}]}}
        spec = hook.spec_from_tool(tool, str(support.WORK))
        self.assertTrue(spec['title'].startswith('Code review · '), spec['title'])
        self.assertNotEqual(spec['title'], 'Code review findings')


if __name__ == '__main__':
    unittest.main()
