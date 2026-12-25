import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import unittest

import parse

NO_SEVERITY = ("Notes on the change.\n\n- **Cache never expires** in src/app/cache.py:15, so stale rates stay.\n"
               "- **Docs** could be nicer.\n- plain item at src/app/cache.py:30\n")


def anchors(f):
    return [(a['path'], a['start'], a['end']) for a in f['anchors']]


def record(f):
    """The fields a test compares, as one tuple: title, severity, id, strong, recurring, anchors, body."""
    return (f['title'], f['severity'], f['id'], f['strong'], f['recurring'], anchors(f), f['body'])


def parsed(name):
    return parse.parse_findings(support.fixture_text(name))


class HeadingSeverityTest(unittest.TestCase):
    """review_headings.md: '## Critical' and '## Suggestions' headings over plain list items."""

    def test_the_list_items_under_severity_headings(self):
        found = parsed('review_headings.md')
        # One finding per list item, in document order.
        self.assertEqual([f['title'] for f in found], [
            'Missing rounding in src/app/billing.py:42 when the invoice total is negative.',
            'Race in the retry loop at src/app/queue.py:10-14.',
            'Rename calc in src/app/billing.py:88 for clarity.',
        ])
        self.assertEqual(record(found[0]), (
            'Missing rounding in src/app/billing.py:42 when the invoice total is negative.',
            'critical', None, False, False, [('src/app/billing.py', 42, 42)], ''))
        self.assertEqual(anchors(found[1]), [('src/app/queue.py', 10, 14)])  # a range keeps its start and end
        self.assertEqual([f['severity'] for f in found[:2]], ['critical', 'critical'])  # under '## Critical'
        self.assertEqual(found[2]['severity'], 'suggestion')  # under '## Suggestions'
        # Plain items are not strong and have no reviewer id.
        self.assertEqual([(f['strong'], f['id']) for f in found], [(False, None)] * 3)
        # select_findings generates one id per letter.
        self.assertEqual([f['id'] for f in parse.select_findings(found)], ['C1', 'C2', 'S1'])


class BoldLabelTest(unittest.TestCase):
    """review_bold_labels.md: '**Must-fix:**' and '**Nit:**' label lines over bold finding titles."""

    def test_the_bold_titles_under_label_lines(self):
        found = parsed('review_bold_labels.md')
        self.assertEqual([f['title'] for f in found], ['Unbounded query', 'Typo in docstring'])
        self.assertEqual(found[0]['severity'], 'critical')  # under 'Must-fix'
        self.assertEqual(found[1]['severity'], 'suggestion')  # under 'Nit'
        self.assertEqual([f['strong'] for f in found], [True, True])
        # The anchor comes from the title line.
        self.assertEqual([anchors(f) for f in found],
                         [[('src/app/reports.py', 120, 120)], [('src/app/reports.py', 7, 7)]])
        # A continuation line joins the body; a title with nothing after it has an empty one.
        self.assertEqual(found[0]['body'],
                         'in src/app/reports.py:120 loads every row.\n\nIt also ignores the tenant filter.')
        self.assertEqual(found[1]['body'], '')
        # select_findings keeps both, with ids from their labels.
        self.assertEqual([f['id'] for f in parse.select_findings(found)], ['C1', 'S1'])


class ReviewerIdTest(unittest.TestCase):
    """review_ids.md: ids the reviewer wrote, '[C1]' in a heading and 'W2.' in a heading."""

    def test_headings_keep_the_ids_the_reviewer_wrote(self):
        found = parsed('review_ids.md')
        self.assertEqual(found[0]['id'], 'C1')  # bracketed
        self.assertEqual(found[1]['id'], 'W2')  # bare
        self.assertEqual(record(found[0]), (
            'Missing auth check — src/app/api/views.py:55', 'critical', 'C1', True, False,
            [('src/app/api/views.py', 55, 55)], 'The view skips the permission check.'))
        self.assertEqual(record(found[1]), (
            'Slow loop at src/app/tasks.py:30', 'warning', 'W2', True, False,
            [('src/app/tasks.py', 30, 30)], 'Body here.'))
        self.assertEqual([f['id'] for f in parse.select_findings(found)], ['C1', 'W2'])


class FencedBlockTest(unittest.TestCase):
    """review_fenced.md: a code fence under a heading; lines inside the fence are never findings."""

    def test_only_the_finding_after_the_fence_is_parsed(self):
        found = parsed('review_fenced.md')
        self.assertEqual([f['title'] for f in found], ['Real finding at src/app/billing.py:42'])
        self.assertEqual(record(found[0]), (
            'Real finding at src/app/billing.py:42', 'critical', None, False, False,
            [('src/app/billing.py', 42, 42)], ''))
        # No anchor comes from inside the fence.
        self.assertEqual([a for f in found for a in anchors(f)], [('src/app/billing.py', 42, 42)])


class TableTest(unittest.TestCase):
    """review_table.md: a markdown table is not read as findings."""

    def test_table_rows_are_not_findings(self):
        self.assertEqual(parsed('review_table.md'), [])
        self.assertEqual(parse.select_findings(parsed('review_table.md')), [])


class InlineTextTest(unittest.TestCase):
    """Short review texts written inline in this file."""

    def test_recurring_marker_sets_recurring_and_leaves_the_title(self):
        found = parse.parse_findings("## Warnings\n\n- **[Recurring]** **Retry without backoff** at src/app/queue.py:22\n")
        self.assertEqual(len(found), 1)
        self.assertEqual(record(found[0]), ('Retry without backoff', 'warning', None, True, True,
                                            [('src/app/queue.py', 22, 22)], 'at src/app/queue.py:22'))

    def test_bold_items_without_any_severity(self):
        found = parse.parse_findings(NO_SEVERITY)
        self.assertEqual([f['severity'] for f in found], [None, None])
        self.assertEqual([record(f) for f in found], [
            ('Cache never expires', None, None, True, False, [('src/app/cache.py', 15, 15)],
             'in src/app/cache.py:15, so stale rates stay.'),
            ('Docs', None, None, True, False, [], 'could be nicer.'),
        ])
        self.assertEqual(len(found), 2)  # the plain item outside any title is dropped
        # Without severities, only the anchored title is selected.
        self.assertEqual([(f['id'], f['severity'], f['title']) for f in parse.select_findings(found)],
                         [('F1', 'finding', 'Cache never expires')])

    def test_item_without_anchor_selects_nothing(self):
        text = "## Warnings\n\n- Something vague with no location\n"
        self.assertEqual(len(parse.parse_findings(text)), 1)
        self.assertEqual(parse.select_findings(parse.parse_findings(text)), [])

    def test_texts_with_no_findings(self):
        rule = "## Critical\n\n---\n\n- item at src/app/a.py:1\n"
        for label, text in (('a horizontal rule ends the severity section', rule), ('empty text', '')):
            with self.subTest(label):
                self.assertEqual(parse.parse_findings(text), [])

    def test_select_ignores_strong_anchored_items_when_some_item_has_a_severity(self):
        found = [
            {'id': None, 'title': 'Loose', 'severity': None, 'strong': True, 'anchors': [{'path': 'a.py', 'start': 1}]},
            {'id': None, 'title': 'Vague', 'severity': 'warning', 'strong': False, 'anchors': []},
        ]
        self.assertEqual(parse.select_findings(found), [])


class AssignIdsTest(unittest.TestCase):
    """assign_ids: free ids per letter, missing severities, the internal 'strong' key."""

    def test_ids_severities_and_the_strong_key(self):
        items = [{'id': None, 'severity': 'critical', 'strong': True},
                 {'id': 'C1', 'severity': 'critical', 'strong': True},
                 {'id': None, 'severity': None, 'strong': False},
                 {'id': None, 'severity': 'critical'}]
        out = parse.assign_ids(items)
        self.assertIs(out, items)  # the same list, changed in place
        self.assertEqual([f['id'] for f in out], ['C2', 'C1', 'F1', 'C3'])  # free ids skip the ones taken
        self.assertEqual([f['severity'] for f in out], ['critical', 'critical', 'finding', 'critical'])
        self.assertEqual([('strong' in f) for f in out], [False] * 4)

    def test_each_letter_counts_on_its_own(self):
        items = [{'id': None, 'severity': 'warning'}, {'id': None, 'severity': 'suggestion'},
                 {'id': None, 'severity': 'question'}, {'id': None, 'severity': 'warning'}]
        self.assertEqual([f['id'] for f in parse.assign_ids(items)], ['W1', 'S1', 'Q1', 'W2'])


class BlobLinkTest(unittest.TestCase):
    def test_a_github_link_is_named_by_its_file_and_lines(self):
        link = 'https://github.com/acme/billing/blob/0123abc/src/a.py'
        for lines, raw in (('#L3', 'src/a.py:3'), ('#L3-L9', 'src/a.py:3-9')):
            with self.subTest(lines=lines):
                self.assertEqual([a['raw'] for a in parse.find_anchors(f'See {link}{lines} here.')], [raw])


if __name__ == '__main__':
    unittest.main()
