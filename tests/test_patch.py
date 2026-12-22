import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import unittest

import freshness as fr
import render
import store

BILLING = 'src/app/billing.py'


def u0_changed():
    return fr.old_side_hunks(support.fixture_text('u0.diff'))


class ParsePatchTest(unittest.TestCase):
    """render.parse_patch on tests/fixtures/pr.diff."""

    def test_the_fixture_patch(self):
        parsed = render.parse_patch(support.fixture_text('pr.diff'))
        new = 'src/app/new_module.py'
        self.assertEqual(parsed, {
            BILLING: ([11, 12], {10: 1, 41: 1}, [[10, 14], [41, 42]]),
            new: ([1, 2, 3], {}, [[1, 3]]),
        })
        self.assertEqual(parsed[BILLING][0], [11, 12])  # the added lines of a modified file
        # A removed line maps to the new line before it: 'for item' after line 10, 'rounded' after line 41.
        self.assertEqual(parsed[BILLING][1], {10: 1, 41: 1})
        self.assertEqual(parsed[BILLING][2], [[10, 14], [41, 42]])  # hunk ranges include context lines
        self.assertEqual(parsed[new][0], [1, 2, 3])  # every line of a new file is added
        self.assertEqual(parsed[new][1], {})
        self.assertEqual(parsed[new][2], [[1, 3]])
        self.assertNotIn('src/app/old.py', parsed)  # a deleted file
        self.assertEqual(sorted(parsed), [BILLING, new])

    def test_empty_patch_has_no_files(self):
        self.assertEqual(render.parse_patch(''), {})


class OldSideHunksTest(unittest.TestCase):
    """freshness.old_side_hunks on tests/fixtures/u0.diff, a git diff -U0 -M output."""

    def test_each_file_of_the_fixture_patch(self):
        changed = u0_changed()
        cases = [  # (case, path, its hunks)
            ('an insertion and a replaced block', BILLING,
             {'ranges': [(5, 0), (20, 3)], 'new': [(6, 2), (22, 1)], 'deleted': False}),
            # The removed '-- old fee comment' reads '--- old fee comment' inside the hunk; it must not start a file.
            ('SQL comment lines are not file headers', 'db/migrations/0042_fees.sql',
             {'ranges': [(3, 2)], 'new': [(3, 0)], 'deleted': False}),
            ('a pure rename has no hunks and its new path', 'src/app/legacy.py',
             {'ranges': [], 'new': [], 'deleted': False, 'to': 'src/app/modern.py'}),
            ('a deleted file with its old range', 'src/app/gone.py',
             {'ranges': [(1, 2)], 'new': [(0, 0)], 'deleted': True}),
            ('a non-ASCII path is kept as written', 'src/app/factura_número.py',
             {'ranges': [(7, 1)], 'new': [(7, 1)], 'deleted': False}),
        ]
        for case, path, expected in cases:
            with self.subTest(case):
                self.assertEqual(changed[path], expected)
        # The files after the SQL hunk are still read.
        self.assertEqual(sorted(changed), sorted(path for _case, path, _expected in cases))

    def test_empty_patch_has_no_files(self):
        self.assertEqual(fr.old_side_hunks(''), {})


class MapLineTest(unittest.TestCase):
    """freshness.map_line with the u0.diff hunks: where a reviewed line sits at the new head."""

    def test_where_a_reviewed_line_moves(self):
        changed = u0_changed()
        sql, accented, same = 'db/migrations/0042_fees.sql', 'src/app/factura_número.py', 'src/app/untouched.py'
        cases = [  # (case, path, old line, (new path, new line) or None)
            ('above every change', BILLING, 3, (BILLING, 3)),
            ('an insertion after a line does not move it', BILLING, 5, (BILLING, 5)),
            ('below an insertion moves down', BILLING, 6, (BILLING, 8)),
            ('first line of a replaced block', BILLING, 20, None),
            ('inside a replaced block', BILLING, 21, None),
            ('last line of a replaced block', BILLING, 22, None),
            ('+2 inserted and 3 lines made 1 net out', BILLING, 30, (BILLING, 30)),
            ('a renamed file follows its new path', 'src/app/legacy.py', 9, ('src/app/modern.py', 9)),
            ('a deleted file', 'src/app/gone.py', 1, None),
            ('a file not in the diff', same, 4, (same, 4)),
            ('after removed SQL comments moves up by two', sql, 10, (sql, 8)),
            ('a removed SQL comment line', sql, 3, None),
            ('a removed line of a non-ASCII path', accented, 7, None),
            ('after a replaced line of a non-ASCII path', accented, 8, (accented, 8)),
        ]
        for case, path, line, expected in cases:
            with self.subTest(case):
                self.assertEqual(fr.map_line(changed, path, line), expected)


class HitsTest(unittest.TestCase):
    """freshness.hits: whether old lines start..end overlap a changed range of billing.py."""

    def test_which_spans_hit_a_changed_range(self):
        ranges = u0_changed()[BILLING]['ranges']
        cases = [  # (case, start, end, hits)
            ('before the insertion', 1, 4, False),
            ('insertion between start and end', 5, 6, True),
            ('insertion below the span end', 4, 5, False),
            ('after the insertion', 6, 7, False),
            ('first line of the replaced block', 20, 20, True),
            ('middle line of the replaced block', 21, 21, True),
            ('last line of the replaced block', 22, 22, True),
            ('after the replaced block', 23, 30, False),
        ]
        for case, start, end, expected in cases:
            with self.subTest(case):
                self.assertIs(fr.hits(ranges, start, end), expected)


def patch_of(old: str, new: str, hunk: str) -> str:
    """A one-file patch with its ---/+++ names as git writes them."""
    return f'diff --git {old} {new}\n--- {old}\n+++ {new}\n{hunk}'


class QuotedPathTest(unittest.TestCase):
    """Names git C-quotes in patch headers, read by store.unquote_path in both parsers."""

    def test_unquote_path(self):
        for written, name in [
            (r'"caf\303\251.py"', 'café.py'),
            (r'"say \"hi\".py"', 'say "hi".py'),
            (r'"back\\slash.py"', 'back\\slash.py'),
            (r'"a\\303.py"', 'a\\303.py'),
            (r'"bad\377.py"', 'bad\ufffd.py'),
            (r'"\a\b\t\n\v\f\r"', '\a\b\t\n\v\f\r'),
            (r'"número\t1.py"', 'número\t1.py'),
            ('with space.py', 'with space.py'),
            ('café.py', 'café.py'),
            ('/dev/null', '/dev/null'),
        ]:
            with self.subTest(written=written):
                self.assertEqual(store.unquote_path(written), name)

    def test_parse_patch_detail(self):
        cafe = r'caf\303\251.py"'
        for case, old, new, hunk, path, status in [
            ('added', '/dev/null', '"b/' + cafe, '@@ -0,0 +1 @@\n+x\n', 'café.py', 'added'),
            ('modified', '"a/' + cafe, '"b/' + cafe, '@@ -1 +1 @@\n-x\n+y\n', 'café.py', 'modified'),
            ('deleted', '"a/' + cafe, '/dev/null', '@@ -1 +0,0 @@\n-x\n', 'café.py', 'deleted'),
            ('quote', r'"a/q\"q.py"', r'"b/q\"q.py"', '@@ -1 +1 @@\n-x\n+y\n', 'q"q.py', 'modified'),
            ('backslash and space', '"a/a \\\\ b.py"\t', '"b/a \\\\ b.py"\t', '@@ -1 +1 @@\n-x\n+y\n', 'a \\ b.py',
             'modified'),
            ('space', 'a/a b.py\t', 'b/a b.py\t', '@@ -1 +1 @@\n-x\n+y\n', 'a b.py', 'modified'),
        ]:
            with self.subTest(case):
                detail = render.parse_patch_detail(patch_of(old, new, hunk))
                self.assertEqual(list(detail), [path])
                self.assertEqual(detail[path]['status'], status)

    def test_old_side_hunks(self):
        cafe = r'caf\303\251.py"'
        hunk = '@@ -1 +1 @@\n-x\n+y\n'
        for case, patch, expected in [
            ('modified', patch_of('"a/' + cafe, '"b/' + cafe, hunk),
             {'café.py': {'ranges': [(1, 1)], 'new': [(1, 1)], 'deleted': False}}),
            ('deleted', patch_of('"a/' + cafe, '/dev/null', '@@ -1 +0,0 @@\n-x\n'),
             {'café.py': {'ranges': [(1, 1)], 'new': [(0, 0)], 'deleted': True}}),
            ('pure rename', 'diff --git x y\nrename from "a\\tb.py"\nrename to "q\\"q.py"\n',
             {'a\tb.py': {'ranges': [], 'new': [], 'deleted': False, 'to': 'q"q.py'}}),
            ('rename with a change', 'diff --git x y\nrename from "a\\tb.py"\nrename to c d.py\n'
             '--- "a/a\\tb.py"\n+++ b/c d.py\t\n' + hunk,
             {'a\tb.py': {'ranges': [(1, 1)], 'new': [(1, 1)], 'deleted': False, 'to': 'c d.py'}}),
        ]:
            with self.subTest(case):
                self.assertEqual(fr.old_side_hunks(patch), expected)


# Every character but '\n' that str.splitlines() ends a line at and a source line can hold.
NOT_NEWLINES = ('\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\x85', '\u2028', '\u2029')


class LineBreakTest(unittest.TestCase):
    """Only '\n' ends a line of a patch."""

    def test_parse_patch_detail_numbering(self):
        for char in NOT_NEWLINES:
            with self.subTest(char=repr(char)):
                patch = patch_of('a/f.py', 'b/f.py', f'@@ -1,2 +1,3 @@\n a{char} b\n+new{char}+x\n c\n'
                                 '\\ No newline at end of file\n')
                detail = render.parse_patch_detail(patch)['f.py']
                self.assertEqual((detail['added'], detail['removed'], detail['hunks']), ([2], {}, [[1, 3]]))

    def test_old_side_hunks_counts(self):
        # A line broken in two would use up the hunk early, and the removed '-- c' would read as a file header.
        for char in NOT_NEWLINES:
            with self.subTest(char=repr(char)):
                patch = patch_of('a/f.py', 'b/f.py', f'@@ -1,2 +0,0 @@\n-a{char}-b\n--- c\n@@ -9 +7 @@\n-e\n+f\n')
                self.assertEqual(fr.old_side_hunks(patch), {
                    'f.py': {'ranges': [(1, 2), (9, 1)], 'new': [(0, 0), (7, 1)], 'deleted': False}})


class RealRepoTest(unittest.TestCase):
    """load_file and the branch check on what git itself writes."""

    def commit(self, text: str, message: str) -> str:
        (self.root / 'café.py').write_text(text, encoding='utf-8')
        support.git(self.root, 'add', '-A')
        support.git(self.root, 'commit', '-q', '-m', message)
        return support.git(self.root, 'rev-parse', 'HEAD')

    def test_non_ascii_file_and_a_subject_with_a_line_separator(self):
        self.root = support.SCRATCH / 'repo-patch'
        self.root.mkdir()
        support.git(self.root, 'init', '-q', '-b', 'main')
        base = self.commit('one\ntwo\n', 'base')
        head = self.commit('one\nnew\ntwo\n', 'first\u2028second\x0cthird')

        loaded = render.load_file(self.root, 'café.py', head, base, False, True, None)
        self.assertEqual((loaded['added'], loaded['hunks']), ([2], [[1, 3]]))
        new = fr._check_branch(str(self.root), base, None)['new_commits']
        self.assertEqual([(c['sha'], c['title'], c['author']) for c in new],
                         [(head, 'first\u2028second\x0cthird', 't')])


if __name__ == '__main__':
    unittest.main()
