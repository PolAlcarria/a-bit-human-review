"""Re-review in rereview.py: the ids new findings get (next_id), the fork's answer checked (parse_answer), and the triage
carried to a new head (carry_triage, which uses default_anchor), and the PR comments a finding can be dismissed by
(format_comments)."""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported
import copy
import json
import unittest

import freshness
import rereview
import sessions
from rereview import carry_triage, default_anchor, format_comments, new_findings, next_id, parse_answer

DATA = {'findings': [{'id': 'C1', 'severity': 'critical'}, {'id': 'W1', 'severity': 'warning'},
                     {'id': 'S1', 'severity': 'suggestion', 'rereview': {'status': 'fixed', 'at': 'h1'}}]}
TAKEN = {'C1', 'W1', 'S1', 'W3'}
SRC = 'src/app/io.py'


def item(fid, status, **kw):
    d = {'id': fid, 'status': status, 'severity': kw.pop('severity', 'warning'), 'title': kw.pop('title', 't'),
         'body': kw.pop('body', 'b'), 'locations': kw.pop('locations', [])}
    d.update(kw)
    return d


def good_answer():
    locations = [{'path': SRC, 'start': 5, 'end': 3}, {'path': SRC, 'start': 0}, {'path': ' ', 'start': 4},
                 {'path': SRC, 'start': 7, 'end': 900}, 'bad']
    return {'findings': [item('C1', 'still_applies', severity='critical'),
                         item('W1', 'fixed', why='  Guarded   now  '),
                         item('X', 'new', title='  Leaks   a file  handle ', severity='warning', locations=locations),
                         item('', 'new', title='Second new', severity='warning'),
                         item('', 'new', title='Q new', severity='bogus')]}


class NextIdTest(unittest.TestCase):
    def test_one_past_the_highest_number_for_the_letter(self):
        for case, letter, taken, expected in (('only that letter, as a number', 'W', {'W1', 'W3', 'C7', 'W10x'}, 'W4'),
                                              ('the first when none is taken', 'Q', set(), 'Q1'),
                                              ('past the highest, across a gap', 'C', {'C2', 'C10'}, 'C11')):
            with self.subTest(case):
                self.assertEqual(next_id(letter, taken), expected)


def entry(fid, status, severity, title='t', why='', anchors=()):
    """An entry as parse_answer gives it for item()'s default body."""
    return {'id': fid, 'status': status, 'severity': severity, 'title': title, 'body': 'b', 'recurring': None,
            'why': why, 'author_said': 'none', 'anchors': list(anchors)}


class ParseAnswerTest(unittest.TestCase):
    def parse(self, out, taken=TAKEN):
        return parse_answer(out, DATA, set(taken))

    def test_a_good_answer_has_one_checked_entry_per_item(self):
        answer = self.parse(good_answer())
        self.assertEqual([a['id'] for a in answer], ['C1', 'W1', 'W4', 'W5', 'F1'])
        self.assertEqual(answer[0], entry('C1', 'still_applies', 'critical'))  # kept as the review has it
        self.assertEqual(answer[1], entry('W1', 'fixed', 'warning', why='Guarded now'))  # whitespace collapsed
        # A new entry takes the first id after the highest taken; unusable locations go and the end is clamped.
        anchors = [{'raw': 'src/app/io.py:5', 'path': SRC, 'start': 5, 'end': 5, 'pos': 0},
                   {'raw': 'src/app/io.py:7-407', 'path': SRC, 'start': 7, 'end': 407, 'pos': 0}]
        self.assertEqual(answer[2], entry('W4', 'new', 'warning', 'Leaks a file handle', anchors=anchors))
        self.assertEqual(answer[2]['title'], 'Leaks a file handle')
        self.assertEqual([(a['raw'], a['start'], a['end']) for a in answer[2]['anchors']],
                         [('src/app/io.py:5', 5, 5), ('src/app/io.py:7-407', 7, 407)])
        self.assertEqual(answer[3], entry('W5', 'new', 'warning', 'Second new'))  # after the previous new one
        self.assertEqual(answer[4], entry('F1', 'new', 'finding', 'Q new'))  # an unknown severity
        self.assertEqual([a['id'] for a in answer if a['status'] == 'new'], ['W4', 'W5', 'F1'])

    def test_taken_ids_set_is_not_mutated(self):
        taken = set(TAKEN)
        parse_answer(good_answer(), DATA, taken)
        self.assertEqual(taken, TAKEN)

    def test_finding_fixed_before_may_be_left_out(self):
        out = {'findings': [item('C1', 'still_applies', severity='critical'), item('W1', 'fixed')]}
        self.assertEqual([a['id'] for a in self.parse(out)], ['C1', 'W1'])

    def test_recurring_is_a_bool_or_none(self):
        dropped = {'findings': [item('C1', 'fixed', recurring='yes'), item('W1', 'changed')]}
        self.assertEqual(self.parse(dropped)[0]['recurring'], None)
        kept = {'findings': [item('C1', 'fixed'), item('W1', 'changed', recurring=True)]}
        self.assertEqual(self.parse(kept)[1]['recurring'], True)

    def test_id_keeps_only_word_characters_dots_and_dashes(self):
        out = {'findings': [item('C1<b>', 'fixed'), item('W1', 'changed')]}
        data = {'findings': [{'id': 'C1b', 'severity': 'critical'}, {'id': 'W1', 'severity': 'warning'}]}
        self.assertEqual(parse_answer(out, data, set())[0]['id'], 'C1b')

    def test_a_bad_answer_is_refused_with_the_reason(self):
        statuses = 'which is not one of still_applies, changed, fixed, dismissed, new'
        fixed = [item('C1', 'fixed'), item('W1', 'fixed')]
        cases = [  # (case, the answer, the error)
            ('no answer object', None, 'it has no list of findings'),
            ('findings that is not a list', {'findings': 'x'}, 'it has no list of findings'),
            ('an entry that is not an object', {'findings': ['x']}, 'entry 1 is not an object'),
            ('an unknown status', {'findings': [item('C1', 'gone')]}, f"C1 has the status 'gone', {statuses}"),
            ('an unknown status without id names the entry', {'findings': [item('', 'gone')]},
             f"entry 1 has the status 'gone', {statuses}"),
            ('an id not on the page cannot be fixed', {'findings': [item('Z9', 'fixed')]},
             'Z9 is not a finding on the page, so it cannot be fixed'),
            ('an id given twice',
             {'findings': [item('C1', 'fixed'), item('C1', 'changed'), item('W1', 'fixed')]}, 'C1 comes back twice'),
            ('a new finding without title', {'findings': fixed + [item('', 'new', title='  ')]},
             'new finding 3 has no title'),
            ('a finding left out', {'findings': [item('C1', 'fixed')]},
             'it leaves out W1: every finding on the page needs a status'),
        ]
        for case, out, error in cases:
            with self.subTest(case):
                with self.assertRaises(ValueError) as cm:
                    parse_answer(out, DATA, set(TAKEN))
                self.assertEqual(str(cm.exception), error)


LINES = [f'line {i}' for i in range(1, 61)]
U0 = ('diff --git a/src/app/billing.py b/src/app/billing.py\n--- a/src/app/billing.py\n+++ b/src/app/billing.py\n'
      '@@ -5,0 +6,2 @@\n+    # one\n+    # two\n@@ -41 +43 @@\n-    old = 1\n+    new = 1\n')
BILL = 'src/app/billing.py'


def loc(s, e):
    return {'path': BILL, 'start': s, 'end': e}


def page(findings, hunks):
    return {'page': 'p1', 'title': 'Code review · PR #4242', 'subtitle': 's', 'session_id': 'sess-0001-aaaa', 'pr': 4242,
            'repo_root': '/work/billing', 'files': {BILL: {'lines': list(LINES), 'hunks': hunks}}, 'findings': findings}


class CarryTriageTest(unittest.TestCase):
    def setUp(self):
        old = page([{'id': 'C1', 'severity': 'critical', 'title': 'Rounding', 'body': 'b1', 'locations': [loc(20, 22)]},
                    {'id': 'W1', 'severity': 'warning', 'title': 'Loop', 'body': 'b2', 'locations': [loc(40, 41)]},
                    {'id': 'S1', 'severity': 'suggestion', 'title': 'Name', 'body': 'b3', 'locations': [loc(50, 50)]}],
                   [[18, 25], [38, 45]])
        changed = freshness.old_side_hunks(U0)
        new = page([{'id': 'C1', 'severity': 'critical', 'title': 'Rounding', 'body': 'b1', 'locations': [loc(22, 24)],
                     'rereview': {'status': 'still_applies', 'at': 'h2'}},
                    {'id': 'W1', 'severity': 'warning', 'title': 'Loop v2', 'body': 'b2 changed',
                     'locations': [loc(42, 43)], 'rereview': {'status': 'changed', 'at': 'h2'}},
                    {'id': 'S1', 'severity': 'suggestion', 'title': 'Name', 'body': 'b3', 'locations': [loc(52, 52)],
                     'rereview': {'status': 'fixed', 'at': 'h2'}},
                    {'id': 'W2', 'severity': 'warning', 'title': 'New one', 'body': 'b4', 'locations': [loc(10, 10)],
                     'rereview': {'status': 'new', 'at': 'h2'}}],
                   [[20, 27], [40, 47]])
        self.dec = {'page': 'p1', 'rereviews': 0, 'findings': {
            'C1': {'status': 'post', 'note': 'keep', 'mode': 'note', 'anchor': {'path': BILL, 'line': 21}},
            'W1': {'status': 'post', 'note': 'n2', 'mode': 'comment', 'anchor': {'path': BILL, 'line': 41}},
            'S1': {'status': 'skip', 'note': '', 'mode': 'note', 'recheck': 'h1'},
            'Q9': {'status': 'post', 'note': 'gone id', 'mode': 'note'}}}
        self.dec_before = copy.deepcopy(self.dec)
        self.old, self.new, self.changed = old, new, changed
        self.out = carry_triage(self.dec, old, new, changed, 'h2')
        self.f = self.out['findings']

    def test_the_reviewers_page_mode_is_kept(self):
        dec = {**copy.deepcopy(self.dec), 'mode': 'fix'}
        self.assertEqual(carry_triage(dec, self.old, self.new, self.changed, 'h2')['mode'], 'fix')

    def test_a_finding_whose_line_moved_keeps_its_triage_and_picked_line(self):
        c1 = self.f['C1']
        self.assertEqual((c1['status'], c1['note'], c1['mode']), ('post', 'keep', 'note'))
        self.assertEqual(c1['anchor'], {'path': BILL, 'line': 23, 'in_diff': True})  # the picked line, through the diff
        self.assertNotIn('anchor_reset', c1)
        self.assertNotIn('recheck', c1)
        self.assertEqual((c1['title'], c1['severity'], c1['body']), ('Rounding', 'critical', 'b1'))  # the new page's

    def test_a_reworded_finding_whose_line_changed_is_reset_and_rechecked(self):
        w1 = self.f['W1']
        self.assertEqual(w1['anchor_reset'], {'path': BILL, 'line': 41, 'at': 'h2'})  # the first flagged line
        self.assertEqual(w1['anchor'], {'path': BILL, 'line': 42, 'in_diff': True})  # the new default line
        self.assertEqual(w1['recheck'], 'h2')  # a post on a changed finding
        self.assertEqual((w1['title'], w1['body']), ('Loop v2', 'b2 changed'))
        self.assertEqual((w1['note'], w1['mode'], w1['status']), ('n2', 'comment', 'post'))

    def test_w1_changed_skip_is_not_rechecked(self):
        dec = copy.deepcopy(self.dec_before)
        dec['findings']['W1'] = {'status': 'skip', 'note': 'n2', 'mode': 'comment', 'anchor': {'path': BILL, 'line': 41}}
        w1 = carry_triage(dec, self.old, self.new, self.changed, 'h2')['findings']['W1']
        self.assertEqual(w1['status'], 'skip')
        self.assertNotIn('recheck', w1)

    def test_fixed_new_and_gone_findings(self):
        s1 = self.f['S1']  # fixed: no recheck, the default line outside the diff
        self.assertNotIn('recheck', s1)
        self.assertEqual((s1['status'], s1['note']), ('skip', ''))
        self.assertEqual(s1['anchor'], {'path': BILL, 'line': 52, 'in_diff': False})
        self.assertEqual(self.f['W2'], {'status': None, 'note': '', 'mode': 'note', 'title': 'New one',
                                        'severity': 'warning', 'body': 'b4',
                                        'anchor': {'path': BILL, 'line': 10, 'in_diff': False}})
        # A finding no longer on the page keeps its triage.
        self.assertEqual(self.f['Q9'], {'status': 'post', 'note': 'gone id', 'mode': 'note'})

    def test_top_level_keys_and_the_input(self):
        o = self.out
        self.assertEqual(o['rereviews'], 0)
        self.assertEqual((o['page'], o['title'], o['subtitle'], o['pr'], o['session_id'], o['repo_root']),
                         ('p1', 'Code review · PR #4242', 's', 4242, 'sess-0001-aaaa', '/work/billing'))
        self.assertRegex(o['updated'], r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$')
        self.assertEqual(self.dec, self.dec_before)  # the input decisions are not modified

    def test_anchor_the_reviewer_never_moved_takes_the_new_default(self):
        dec = copy.deepcopy(self.dec_before)
        dec['findings']['C1']['anchor'] = {'path': BILL, 'line': 20}
        f = carry_triage(dec, self.old, self.new, self.changed, 'h2')['findings']
        self.assertEqual(f['C1']['anchor'], {'path': BILL, 'line': 22, 'in_diff': True})
        self.assertNotIn('anchor_reset', f['C1'])

    def test_default_anchor(self):
        def flagged(hunks):
            data = {'files': {BILL: {'lines': list(LINES), 'hunks': hunks}}}
            return default_anchor(data, {'locations': [{'path': BILL, 'start': 15, 'end': 20}]})

        # The first flagged line inside a hunk, else (no hunks) the first flagged line.
        self.assertEqual(default_anchor(self.old, self.old['findings'][0]), {'path': BILL, 'line': 20})
        self.assertEqual(flagged([[18, 25]]), {'path': BILL, 'line': 18})
        self.assertEqual(flagged([]), {'path': BILL, 'line': 15})


class DismissedTest(unittest.TestCase):
    """A finding a comment on the PR declined: dismissed, Don't post, and not asked about again."""

    def test_dismissed_is_a_status_the_answer_may_give_with_its_why(self):
        out = {'findings': [item('C1', 'dismissed', why='  @dev-one: rounding is   intended '), item('W1', 'fixed')]}
        a = parse_answer(out, DATA, set(TAKEN))[0]
        self.assertEqual((a['status'], a['why']), ('dismissed', '@dev-one: rounding is intended'))

    def test_finding_dismissed_before_may_be_left_out(self):
        data = {'findings': [{'id': 'C1', 'severity': 'critical', 'rereview': {'status': 'dismissed', 'at': 'h1'}},
                             {'id': 'W1', 'severity': 'warning'}]}
        self.assertEqual([a['id'] for a in parse_answer({'findings': [item('W1', 'still_applies')]}, data, set())],
                         ['W1'])

    def test_dismissed_finding_keeps_the_review_words_and_records_why(self):
        data = {'findings': [{'id': 'C1', 'severity': 'critical', 'title': 'Rounding', 'body': 'b1', 'locations': []}]}
        answer = [{'id': 'C1', 'status': 'dismissed', 'severity': 'warning', 'title': 'other', 'body': 'other',
                   'recurring': None, 'why': 'author: intended', 'anchors': []}]
        out, counts = new_findings(data, answer, {}, 'h2')
        self.assertEqual((out[0]['title'], out[0]['severity'], out[0]['rereview']),
                         ('Rounding', 'critical', {'status': 'dismissed', 'at': 'h2', 'why': 'author: intended'}))
        self.assertEqual(counts['dismissed'], 1)

    def carry(self, status, old_rr=None, head='h2'):
        f = {'id': 'C1', 'severity': 'critical', 'title': 'Rounding', 'body': 'b1', 'locations': [loc(20, 22)]}
        old = page([{**f, **({'rereview': old_rr} if old_rr else {})}], [[18, 25]])
        new = page([{**f, 'rereview': {'status': 'dismissed', 'at': 'h2'}}], [[18, 25]])
        dec = {'findings': {'C1': {'status': status, 'note': 'n', 'mode': 'note', 'recheck': 'h1'}}}
        return carry_triage(dec, old, new, {}, head)['findings']['C1']

    def test_newly_dismissed_finding_becomes_dont_post_and_keeps_its_note(self):
        c1 = self.carry('post')
        self.assertEqual((c1['status'], c1['note']), ('skip', 'n'))
        self.assertNotIn('recheck', c1)

    def test_undecided_dismissed_finding_becomes_dont_post(self):
        self.assertEqual(self.carry(None)['status'], 'skip')

    def test_finding_dismissed_before_keeps_what_the_reviewer_chose_since(self):
        self.assertEqual(self.carry('post', old_rr={'status': 'dismissed', 'at': 'h1'})['status'], 'post')


class FormatCommentsTest(unittest.TestCase):
    def test_threads_with_replies_then_the_conversation(self):
        review = [{'id': 2, 'in_reply_to_id': 1, 'user': {'login': 'dev-one'}, 'body': "We won't change\nthis.",
                   'created_at': '2026-10-19T10:00:00Z'},
                  {'id': 1, 'path': BILL, 'line': 41, 'user': {'login': 'rev'}, 'body': 'Loop is O(n^2)',
                   'created_at': '2026-10-18T10:00:00Z'},
                  {'id': 3, 'path': BILL, 'line': None, 'original_line': 7, 'user': {'login': 'rev'}, 'body': 'Name',
                   'created_at': '2026-10-18T11:00:00Z'}]
        talk = [{'user': {'login': 'dev-one'}, 'body': 'Leaving the rounding as is.', 'created_at': '2026-10-19T12:00:00Z'},
                {'user': {'login': 'bot'}, 'body': '  ', 'created_at': '2026-10-19T13:00:00Z'}]
        lines = format_comments(review, talk).splitlines()
        self.assertTrue(lines[0].startswith('Comments on the PR, oldest first'))
        self.assertEqual(lines[1:], [f'- {BILL}:41, @rev: Loop is O(n^2)', "  - reply by @dev-one: We won't change this.",
                                     f'- {BILL}:7, @rev: Name', 'On the conversation:',
                                     '- @dev-one: Leaving the rounding as is.'])

    def test_no_comments_is_empty(self):
        self.assertEqual(format_comments([], []), '')

    def test_long_comments_are_cut(self):
        talk = [{'user': {'login': 'a'}, 'body': 'x' * 5000, 'created_at': str(i)} for i in range(30)]
        text = format_comments([], talk)
        self.assertLess(len(text), 23000)
        self.assertTrue(text.endswith('- … (more comments, left out)'))


class LimitsTest(unittest.TestCase):
    """rereview.max_turns and rereview.max_budget_usd: the flags the fork gets, and the error when it stops at one."""

    def test_the_default_caps_turns_and_not_spending(self):
        self.assertEqual(rereview.limit_args(), ['--max-turns', '80'])

    def test_zero_means_no_limit_and_a_budget_is_passed_as_dollars(self):
        with support.env(FINDING_VIEWER_REREVIEW_MAX_TURNS='0', FINDING_VIEWER_REREVIEW_MAX_BUDGET_USD='1.5'):
            self.assertEqual(rereview.limit_args(), ['--max-budget-usd', '1.5'])

    def test_a_run_that_stopped_at_a_limit_says_which(self):
        self.assertIn('rereview.max_turns', rereview.limit_error({'subtype': 'error_max_turns'}, 'error_max_turns'))
        self.assertIn('rereview.max_budget_usd',
                      rereview.limit_error({'subtype': 'error_max_budget_usd', 'result': 'x'}, 'x'))

    def test_other_errors_stay_as_they_are(self):
        self.assertEqual(rereview.limit_error({'subtype': 'success'}, 'no findings returned'), 'no findings returned')
        self.assertIsNone(rereview.limit_error({'subtype': 'error_max_turns'}, None))


class ContextTest(unittest.TestCase):
    """rereview.context: fork (the default) needs the review session's transcript; fresh does not, and its prompt says
    it has not seen the review."""

    def page(self):
        return support.sample_page('20261108-100031-context', session_id='sess-gone-0000', ref='a' * 40)

    def test_fork_without_the_transcript_is_unavailable_and_names_the_setting(self):
        why = rereview.unavailable(self.page())
        self.assertIn('transcript is gone', why or '')
        self.assertIn('rereview.context', why or '')

    def test_fresh_needs_no_transcript(self):
        with support.env(FINDING_VIEWER_REREVIEW_CONTEXT='fresh'):
            self.assertIsNone(rereview.unavailable(self.page()))

    def test_the_context_a_button_asks_for_wins_over_the_setting(self):
        self.assertIsNone(rereview.unavailable(self.page(), where='fresh'))
        with support.env(FINDING_VIEWER_REREVIEW_CONTEXT='fresh'):
            self.assertIn('transcript is gone', rereview.unavailable(self.page(), where='fork') or '')

    def test_the_view_offers_fresh_when_the_fork_cannot_run(self):
        v = rereview.view(self.page(), None)
        self.assertEqual({k: v[k] for k in ('can', 'context', 'fork_ok')}, {'can': True, 'context': 'fork', 'fork_ok': False})
        self.assertIn('transcript is gone', v['fork_why'])

    def test_a_fresh_prompt_says_it_has_not_seen_the_review(self):
        st = {'from': 'a' * 40, 'to': 'b' * 40}
        fresh = rereview.build_prompt(self.page(), st, {}, None, set(), 'fresh')
        fork = rereview.build_prompt(self.page(), st, {}, None, set())
        self.assertTrue(fresh.startswith('You are re-checking a code review of PR #4242'))
        self.assertIn('as a careful reviewer of this code would', fresh)
        self.assertIn('the way you reviewed the PR', fork)
        self.assertTrue(fork.startswith('PR #4242 has'))


class UsageTest(unittest.TestCase):
    """What a re-review read and cost, kept with the re-review and said in its message."""
    RESULT = {'total_cost_usd': 1.371, 'usage': {'input_tokens': 2000, 'cache_creation_input_tokens': 10000,
                                                 'cache_read_input_tokens': 400000, 'output_tokens': 3000}}

    def test_usage_counts_every_token_read(self):
        self.assertEqual(rereview.usage_of(self.RESULT, 'fork'),
                         {'context': 'fork', 'tokens_read': 412000, 'cached': 400000, 'output_tokens': 3000,
                          'cost_usd': 1.371})

    def test_a_fork_says_its_cost_is_the_forks_total(self):
        self.assertEqual(rereview.spent(rereview.usage_of(self.RESULT, 'fork')),
                         "412k tokens read, $1.37 (the fork's total)")
        self.assertEqual(rereview.spent(rereview.usage_of(self.RESULT, 'fresh')), '412k tokens read, $1.37')

    def test_nothing_counted_says_nothing(self):
        self.assertEqual(rereview.spent(rereview.usage_of(None, 'fork')), '')


class ContextSizeTest(unittest.TestCase):
    """Before a fork starts, the page is told how much of the review session's context it reads again."""

    def answer(self, tokens, sidechain=False):
        return {'type': 'assistant', 'isSidechain': sidechain, 'message': {'usage': {
            'input_tokens': 10, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': tokens - 10}}}

    def test_the_last_answers_context_counts_and_sidechains_do_not(self):
        path = support.fake_session('sess-ctx-0001')
        with path.open('a', encoding='utf-8') as fh:
            for row in (self.answer(50000), self.answer(120000), self.answer(999999, sidechain=True)):
                fh.write(json.dumps(row) + '\n')
        self.assertEqual(sessions.context_tokens('sess-ctx-0001'), 120000)

    def test_no_transcript_or_no_answer_is_none(self):
        support.fake_session('sess-ctx-0002')
        self.assertIsNone(sessions.context_tokens('sess-ctx-0002'))
        self.assertIsNone(sessions.context_tokens('sess-ctx-gone'))

    def test_view_gives_the_context_and_its_size(self):
        path = support.fake_session('sess-ctx-0003')
        with path.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(self.answer(80000)) + '\n')
        data = support.sample_page('20261108-100041-ctx', session_id='sess-ctx-0003', ref='a' * 40)
        self.assertEqual({k: rereview.view(data, None)[k] for k in ('can', 'context', 'context_tokens')},
                         {'can': True, 'context': 'fork', 'context_tokens': 80000})
        # Said whatever the default, for the page's fork button.
        with support.env(FINDING_VIEWER_REREVIEW_CONTEXT='fresh'):
            self.assertEqual(rereview.view(data, None)['context_tokens'], 80000)


if __name__ == '__main__':
    unittest.main()
