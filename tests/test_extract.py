import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import json
import subprocess
import unittest
from unittest import mock

import claude_cli
import extract


def anchor(raw, path, start, end):
    return {'raw': raw, 'path': path, 'start': start, 'end': end, 'pos': 0}


class ToFindingsTest(unittest.TestCase):
    def test_fixture_answer_becomes_the_expected_findings(self):
        self.assertEqual(extract.to_findings(support.fixture_json('extract_answer.json')), [
            {'id': 'C1', 'severity': 'critical', 'title': 'Rounding', 'body': 'b',
             'anchors': [anchor('src/app/billing.py:42', 'src/app/billing.py', 42, 42),
                         anchor('src/app/billing.py:50', 'src/app/billing.py', 50, 50)],
             'recurring': False, 'meta': {'line': 'looked up by Claude'}},
            {'id': None, 'severity': 'critical', 'title': 'dup id', 'body': '', 'anchors': [],
             'recurring': False, 'meta': {}},
            {'id': 'W7', 'severity': 'warning', 'title': 'digits id', 'body': '',
             'anchors': [anchor('src/app/a.py:1-900', 'src/app/a.py', 1, 401)],
             'recurring': False, 'meta': {}},
            {'id': 'X1', 'severity': 'finding', 'title': 'weird', 'body': '', 'anchors': [],
             'recurring': True, 'meta': {}},
            {'id': None, 'severity': 'question', 'title': 'no id', 'body': '', 'anchors': [],
             'recurring': False, 'meta': {}},
        ])

    def test_each_field_of_a_converted_item(self):
        def located(**location):
            return [{'id': 'A1', 'title': 't', 'locations': [location]}]

        def titled(fid, **fields):
            return {'id': fid, 'title': 't', **fields}

        looked_up = {'line': 'looked up by Claude'}
        cases = [  # (case, items, field, its value in each finding)
            ('an empty list', [], 'title', []),
            ('a duplicate id is dropped to None', [titled('C1'), titled('C1')], 'id', ['C1', None]),
            ('a digits id gets the letter of its severity',
             [titled('3', severity='critical'), titled('4', severity='suggestion'), titled('5', severity='question')],
             'id', ['C3', 'S4', 'Q5']),
            ('a digits id of unknown severity gets F', [titled('9', severity='bogus')], 'id', ['F9']),
            ('an id keeps only word, dot and dash', [titled('X<1>!'), titled('R-2.x/y')], 'id', ['X1', 'R-2.xy']),
            ('an id is cut to 12 characters', [titled('ABCDEFGHIJKLMNOP')], 'id', ['ABCDEFGHIJKL']),
            ('an unknown severity becomes finding', [titled('Z1', severity='bogus')], 'severity', ['finding']),
            ('the end is clamped to 400 lines after the start, raw keeps it',
             located(path='src/app/a.py', start=1, end=900), 'anchors',
             [[anchor('src/app/a.py:1-900', 'src/app/a.py', 1, 401)]]),
            ('an end below the start becomes the start', located(path='p.py', start=50, end=49), 'anchors',
             [[anchor('p.py:50', 'p.py', 50, 50)]]),
            ('a location without path is skipped', located(path='', start=3), 'anchors', [[]]),
            ('a location at line zero is skipped', located(path='src/app/x.py', start=0), 'anchors', [[]]),
            ('a looked up location sets meta', located(path='p.py', start=4, looked_up=True), 'meta', [looked_up]),
            ('a location not looked up leaves meta empty', located(path='p.py', start=4), 'meta', [{}]),
            ('a blank title is skipped', [{'title': '   '}], 'title', []),
            ('a title is stripped and cut to 200 characters', [{'id': 'A1', 'title': ' ' + 'x' * 250 + ' '}],
             'title', ['x' * 200]),
            ('entries that are not objects are skipped', ['not a dict', 5, None], 'title', []),
            ('a body is stripped and defaults to empty', [titled('A1', body=' b '), titled('A2')], 'body', ['b', '']),
            ('recurring is a boolean', [titled('A1', recurring=1), titled('A2')], 'recurring', [True, False]),
        ]
        for case, items, field, expected in cases:
            with self.subTest(case):
                self.assertEqual([f[field] for f in extract.to_findings(items)], expected)

    def test_more_than_eight_locations_keeps_the_first_eight(self):
        locations = [{'path': 'src/app/a.py', 'start': n} for n in range(1, 11)]
        anchors = extract.to_findings([{'id': 'A1', 'title': 't', 'locations': locations}])[0]['anchors']
        self.assertEqual([a['start'] for a in anchors], [1, 2, 3, 4, 5, 6, 7, 8])


class AskTest(unittest.TestCase):
    def ask(self, stdout='', error=None, code=1):
        """extract.ask with claude -p answering ``stdout`` or raising ``error``; returns (answer, log lines)."""
        done, logged = subprocess.CompletedProcess([], code, stdout, 'boom\n'), []
        with mock.patch.object(claude_cli, 'run_json', return_value=done, side_effect=error) as self.run_json:
            answer = extract.ask('the prompt', {'type': 'object'}, 'sonnet', support.WORK, 9, ['--x'], logged.append)
        return answer, logged

    def test_answer_is_the_structured_output_with_its_cost(self):
        answer, logged = self.ask(json.dumps({'structured_output': {'a': 1}, 'total_cost_usd': 0.5}), code=0)
        self.assertEqual((answer, logged), ({'a': 1, '_cost': 0.5}, []))
        self.run_json.assert_called_once_with(
            ['--json-schema', '{"type": "object"}', '--x', '--model', 'sonnet'], 'the prompt', support.WORK, 9)

    def test_no_usable_answer_is_none_and_logged(self):
        cases = [
            ({'stdout': 'not json'}, 'extract: exit 1, no JSON; stderr: boom'),
            ({'stdout': json.dumps({'is_error': True, 'subtype': 'error_max_turns', 'structured_output': {}})},
             'extract: failed (error_max_turns)'),
            ({'stdout': json.dumps({'subtype': 'success', 'result': 'prose'})}, 'extract: failed (success): prose'),
            ({'error': subprocess.TimeoutExpired('claude', 9)}, 'extract: no answer after 9 s'),
            ({'error': OSError('no exec')}, "extract: OSError('no exec')")]
        for how, line in cases:
            with self.subTest(line):
                answer, logged = self.ask(**how)
                self.assertIsNone(answer)
                self.assertIn(line, logged[0])
        with mock.patch.object(claude_cli, 'binary', return_value=str(support.SCRATCH / 'no-claude')):
            self.assertEqual(self.ask(), (None, ['extract: claude CLI not found']))
            self.run_json.assert_not_called()


class RunTest(unittest.TestCase):
    def test_run_asks_read_only_and_converts_the_answer(self):
        answer = {'is_review': True, 'findings': [{'id': 'C1', 'severity': 'critical', 'title': 'T'}], '_cost': 0.5}
        with mock.patch.object(extract, 'ask', return_value=answer) as ask:
            result = extract.run('the review', support.WORK, 'd' * 40, ['a.py'], 'please review', 'billing')
        self.assertEqual((result['is_review'], [f['id'] for f in result['findings']], result['model'], result['cost']),
                         (True, ['C1'], 'sonnet', 0.5))
        prompt, schema, model, cwd, timeout, extra, _log = ask.call_args.args
        self.assertEqual((schema, model, cwd, timeout),
                         (extract.SCHEMA, 'sonnet', support.WORK, extract.TIMEOUT_SECONDS))
        self.assertEqual(extra[:len(extract.TOOLS) + 2], ['--allowedTools', *extract.TOOLS, '--append-system-prompt'])
        self.assertIn(f'git show {"d" * 12}:<path>', extra[-1])
        for part in ('Repository: billing', f'commit {"d" * 40}', '- a.py', 'please review', 'the review'):
            self.assertIn(part, prompt)

    def test_run_is_none_when_claude_failed(self):
        with mock.patch.object(extract, 'ask', return_value=None):
            self.assertIsNone(extract.run('r', support.WORK, None, []))


if __name__ == '__main__':
    unittest.main()
