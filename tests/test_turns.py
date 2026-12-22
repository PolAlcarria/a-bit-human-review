"""Reading a Claude Code transcript into turns, and the turn checks in hook.py: which turns name the viewer, run
/findings, hand a triage back, or fetch a PR."""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported
import json
import unittest

from hook import asks_review, find_pr, handed_back, launched_background, names_viewer, ran_findings, read_turns


def turn(prompt, tools=(), handoff=False, texts=()):
    return {'prompt': prompt, 'texts': list(texts), 'tools': list(tools), 'handoff': handoff}


def bash(command):
    return {'name': 'Bash', 'input': {'command': command}}


def skill(name):
    return {'name': 'Skill', 'input': {'skill': name}}


def write_jsonl(name, lines):
    """A transcript in the scratch folder: each line is a dict (one JSON object) or a raw string (kept as it is)."""
    path = support.SCRATCH / name
    path.write_text('\n'.join(x if isinstance(x, str) else json.dumps(x) for x in lines) + '\n', encoding='utf-8')
    return path


def user(content, **extra):
    return {'type': 'user', 'message': {'role': 'user', 'content': content}, **extra}


def assistant(*blocks):
    return {'type': 'assistant', 'message': {'content': list(blocks)}}


def text(value):
    return {'type': 'text', 'text': value}


def peer(body):
    return {'type': 'user', 'isMeta': True, 'origin': {'kind': 'peer', 'body': body}}


def tool_use(tid, name, **inp):
    return {'type': 'tool_use', 'id': tid, 'name': name, 'input': inp}


def tool_result(tid, content):
    return user([{'type': 'tool_result', 'tool_use_id': tid, 'content': content}])


def notification(tid, status='completed'):
    body = (f'<task-notification>\n<task-id>bg-1</task-id>\n<tool-use-id>{tid}</tool-use-id>\n'
            f'<status>{status}</status>\n'
            '<summary>Review done</summary>\n<result>The review is done.</result>\n</task-notification>')
    return user(body, origin={'kind': 'task-notification', 'producer': 'session-task'})


SKILL_LAUNCH_RESULT = 'Skill "code-review" launched (forked execution, running in the background).'


class FixtureTranscriptTest(unittest.TestCase):
    turns = None

    @classmethod
    def setUpClass(cls):
        cls.turns = read_turns(support.FIXTURES / 'transcript.jsonl')

    def test_the_fixture_is_read_into_three_turns(self):
        self.assertEqual(len(self.turns), 3)
        first, second, third = self.turns
        self.assertEqual(first['prompt'],
                         'Review https://github.com/acme/billing/pull/4242 and open it in the finding viewer')
        self.assertEqual(first['texts'], ['Fetching the diff.', '## Critical\n- Rounding bug at src/app/billing.py:42'])
        # tools holds the whole tool_use block.
        self.assertEqual(first['tools'], [{'type': 'tool_use', 'id': 't1', 'name': 'Bash',
                                           'input': {'command': 'gh pr diff 4242 --repo acme/billing'}}])
        self.assertEqual((first['cwd'], first['session']), ('/work/billing', 'sess-0001-aaaa'))
        self.assertIs(first['handoff'], False)
        # A triage attachment marks the second turn as a handoff; a peer handback starts the third as one.
        self.assertEqual((second['prompt'], second['texts'], second['tools'], second['handoff']),
                         ('Thanks, what next?', ['I will post C1.'], [], True))
        self.assertEqual((third['prompt'], third['texts'], third['handoff']),
                         ('Finding-viewer posted the review on PR #4242', ['Noted.', 'Still the same turn.'], True))
        self.assertEqual([x for t in self.turns for x in t['texts'] if 'sidechain' in x], [])

    def test_the_turn_checks_on_the_fixture(self):
        self.assertEqual([names_viewer(t) for t in self.turns], [True, False, False])
        self.assertEqual([ran_findings(t) for t in self.turns], [False, False, False])
        self.assertEqual([handed_back(self.turns, i) for i in range(3)], [False, True, True])
        self.assertEqual(find_pr(self.turns, 0), (4242, 'acme/billing', True))

    def test_missing_file_gives_no_turns(self):
        self.assertEqual(read_turns(support.SCRATCH / 'missing.jsonl'), [])


class ReadTurnsTest(unittest.TestCase):
    def test_transcript_lines_become_turns(self):
        ls = {'type': 'tool_use', 'id': 'a', 'name': 'Bash', 'input': {'command': 'ls'}}
        plain = {'type': 'attachment', 'attachment': {'type': 'hook_additional_context', 'content': 'hello'}}
        early = {'type': 'attachment', 'attachment': {'type': 'hook_additional_context',
                                                      'content': 'Finding-viewer triage for "X" (1 to post)'}}
        triage = 'Triage of "Code review" (1 to post)'
        from_user = {'type': 'user', 'isMeta': True,
                     'origin': {'kind': 'user', 'body': 'Finding-viewer posted the review'}}
        cases = [  # (case, lines, each turn as (prompt, texts, number of tools, handoff))
            ('a string prompt is kept as it is', [user('hello'), assistant(text('hi'))], [('hello', ['hi'], 0, False)]),
            ('a list prompt joins its text blocks with newlines',
             [user([text('first'), text('second')]), assistant(text('ok'))], [('first\nsecond', ['ok'], 0, False)]),
            ('a tool result line does not split the turn',
             [user('go'), assistant(ls), tool_result('a', 'x'), assistant(text('after'))],
             [('go', ['after'], 1, False)]),
            ('an assistant line before any prompt starts an empty turn', [assistant(text('orphan'))],
             [('', ['orphan'], 0, False)]),
            ('lines that are not JSON are skipped', ['garbage {', user('p'), assistant(text('a'))],
             [('p', ['a'], 0, False)]),
            ('an attachment without triage text is not a handoff', [user('p'), plain], [('p', [], 0, False)]),
            ('a triage attachment before any prompt is ignored', [early, user('p')], [('p', [], 0, False)]),
            ('a peer message with a triage body starts a handoff turn',
             [user('p'), peer(triage), assistant(text('y'))], [('p', [], 0, False), (triage, ['y'], 0, True)]),
            ('a peer message from a user origin starts no turn', [user('p'), from_user], [('p', [], 0, False)]),
            ('a string origin does not raise', [user('p', origin='cli'), assistant(text('a'))],
             [('p', ['a'], 0, False)]),
            ('a meta row with a notification origin starts no turn',
             [user('p'), {**notification('toolu_x'), 'isMeta': True}, assistant(text('a'))], [('p', ['a'], 0, False)]),
        ]
        for case, lines, expected in cases:
            with self.subTest(case):
                turns = read_turns(write_jsonl('read.jsonl', lines))
                self.assertEqual([(t['prompt'], t['texts'], len(t['tools']), t.get('handoff', False)) for t in turns], expected)


class BackgroundTurnsTest(unittest.TestCase):
    PROMPT = 'Review my branch with /code-review and open it in the finding viewer'

    def read(self, name, lines):
        return read_turns(write_jsonl(name, lines))

    def launch_and_notify(self, name, first=None):
        """A turn that launches /code-review in the background (it starts with ``first``, the prompt by default), then the
        turn its task's notification starts."""
        return self.read(name, [
            user(self.PROMPT) if first is None else first,
            assistant(text('Running.'), tool_use('toolu_bg1', 'Skill', skill='code-review')),
            tool_result('toolu_bg1', SKILL_LAUNCH_RESULT),
            notification('toolu_bg1'),
            assistant(text('Two findings.'), tool_use('toolu_rf1', 'ReportFindings', findings=[])),
        ])

    def test_which_calls_of_a_turn_run_in_the_background(self):
        launched = 'Async agent launched successfully. You will be notified when it is done.'
        cases = [  # (case, the call, its result or None, the turn's background ids)
            ('a background skill launch', tool_use('toolu_bg1', 'Skill', skill='code-review'), SKILL_LAUNCH_RESULT,
             ['toolu_bg1']),
            ('a background agent is kept once', tool_use('toolu_a1', 'Agent', prompt='review', run_in_background=True),
             launched, ['toolu_a1']),
            ('an agent without run_in_background', tool_use('toolu_a2', 'Agent', prompt='review'), None, []),
            ('Bash saying it runs in the background', tool_use('toolu_b1', 'Bash', command='sleep 100'),
             'Command running in the background', []),
            ('a foreground agent mentioning the background', tool_use('toolu_a3', 'Agent', prompt='index it'),
             'Done. The indexer keeps running in the background.', []),
            ('a null text in a result does not raise',
             tool_use('toolu_a4', 'Agent', prompt='x', run_in_background=True),
             [{'type': 'text', 'text': None}], ['toolu_a4']),
        ]
        for case, call, result, expected in cases:
            with self.subTest(case):
                lines = [user('go'), assistant(call)] + ([tool_result(call['id'], result)] if result else [])
                turns = self.read('background.jsonl', lines)
                self.assertEqual((len(turns), turns[0]['background']), (1, expected))

    def test_asks_review_follows_a_notification_of_a_notification(self):
        turns = self.read('bg_chain.jsonl', [
            user('check my branch, open it in the finding viewer'),
            assistant(tool_use('toolu_bg1', 'Skill', skill='code-review')),
            tool_result('toolu_bg1', SKILL_LAUNCH_RESULT),
            notification('toolu_bg1'),
            assistant(tool_use('toolu_ag2', 'Agent', prompt='look at the rounding', run_in_background=True)),
            tool_result('toolu_ag2', 'Async agent launched successfully. You will be notified when it is done.'),
            notification('toolu_ag2'),
            assistant(text('Done.')),
        ])
        self.assertEqual((turns[2]['continues'], asks_review(turns[2], turns), asks_review(turns[2])), (1, True, False))

    def test_a_notification_starts_a_turn_that_continues_the_launching_one(self):
        turns = self.launch_and_notify('notify.jsonl')
        self.assertEqual(len(turns), 2)
        # Only the rows after the notification are in its turn.
        self.assertEqual((turns[1]['texts'], turns[1]['tools']),
                         (['Two findings.'], [tool_use('toolu_rf1', 'ReportFindings', findings=[])]))
        self.assertEqual(turns[1]['continues'], 0)
        self.assertEqual((launched_background(turns[0]), launched_background(turns[1])), (True, False))

    def test_notification_turn_keeps_the_prompt_and_handoff_of_the_launch(self):
        cases = ((user(self.PROMPT), False), (peer('Triage of "Code review" (1 to post)'), True))
        for first, handed in cases:
            with self.subTest(launch_is_handoff=handed):
                turns = self.launch_and_notify('notify_prompt.jsonl', first)
                self.assertEqual(turns[0]['handoff'], handed)
                self.assertEqual((turns[1]['prompt'], turns[1]['handoff']), (turns[0]['prompt'], handed))

    def test_launching_turn_is_found_by_tool_use_id_past_another_prompt(self):
        turns = self.read('bg_between.jsonl', [
            user(self.PROMPT),
            assistant(tool_use('toolu_bg1', 'Skill', skill='code-review')),
            tool_result('toolu_bg1', SKILL_LAUNCH_RESULT),
            user('What is the weather?'),
            assistant(text('Sunny.')),
            notification('toolu_bg1'),
            assistant(text('Done.')),
        ])
        self.assertEqual((turns[2]['continues'], turns[2]['prompt']), (0, self.PROMPT))

    def test_notification_matching_no_call_carries_on_the_turn_before(self):
        turns = self.read('bg_unmatched.jsonl', [
            user('first'), assistant(text('a')),
            user('second'), assistant(text('b')),
            notification('toolu_nobody'),
            assistant(text('c')),
        ])
        self.assertEqual((len(turns), turns[2]['continues'], turns[2]['prompt']), (3, 1, 'second'))

    def test_notification_with_no_turn_before_it_starts_an_empty_turn(self):
        turns = self.read('bg_first.jsonl', [notification('toolu_bg1'), assistant(text('Late.'))])
        self.assertEqual((turns[0]['prompt'], 'continues' in turns[0], turns[0]['texts']), ('', False, ['Late.']))

    def test_notification_turn_asks_for_review_through_its_launching_turn(self):
        turns = self.read('bg_ask.jsonl', [
            user('check my branch, open it in the finding viewer'),
            assistant(tool_use('toolu_bg1', 'Skill', skill='code-review')),
            tool_result('toolu_bg1', SKILL_LAUNCH_RESULT),
            notification('toolu_bg1'),
            assistant(text('Two findings.')),
        ])
        self.assertEqual((asks_review(turns[1], turns), asks_review(turns[1])), (True, False))


class NamesViewerTest(unittest.TestCase):
    def test_which_prompts_name_the_viewer(self):
        args = '<command-message>findings</command-message>\n<command-args>open it in the finding viewer</command-args>'
        cases = [  # (case, prompt, counts)
            ('/findings', '/findings', True),
            ('the plugin command', 'review PR 12, then /a-bit-human-review:findings', True),
            ('the plugin command name alone', '<command-name>/a-bit-human-review:findings</command-name>', False),
            ('the plugin skill inside a path', 'see ~/.claude/plugins/cache/x/a-bit-human-review:findings', False),
            ('the command name alone', '<command-name>/findings</command-name>', False),
            ('the command name with its args',
             '<command-name>/findings</command-name>\n<command-args>list</command-args>', False),
            ('command args that name the viewer', args, True),
            ('the findings command inside a path', 'see ~/.claude/commands/findings.md', False),
            ('the project name after a verb', 'run a-bit-human-review on it', False),
            ('the project name in a task', 'fix the hook of a-bit-human-review', False),
            ('findings-viewer', 'open the findings-viewer', True),
            ('the script name', 'python3 finding_viewer.py', False),
        ]
        for case, prompt, counts in cases:
            with self.subTest(case):
                self.assertIs(names_viewer(turn(prompt)), counts)

    def test_handed_back_triage_is_not_a_request(self):
        self.assertIs(names_viewer(turn('open it in the finding viewer', handoff=True)), False)

    def test_explicit_trigger_counts_only_the_command_written_in_the_prompt(self):
        for prompt, counts in (('review PR 12, then /findings', True),
                               ('review PR 12, then /a-bit-human-review:findings', True),
                               ('open it in the finding viewer', False),
                               ('<command-name>/findings</command-name>', False)):
            with self.subTest(prompt):
                self.assertIs(names_viewer(turn(prompt), 'explicit'), counts)


class RanFindingsTest(unittest.TestCase):
    def test_which_tool_calls_ran_findings(self):
        cases = [  # (case, tool call, counts)
            ('the findings skill', skill('findings'), True),
            ('the plugin qualified skill', skill('a-bit-human-review:findings'), True),
            ('the slash prefixed skill', skill('/findings'), True),
            ('another skill', skill('code-review'), False),
            ('the open subcommand', bash('python3 ~/tools/abhr/finding_viewer.py open'), True),
            ('the hook subcommand', bash('python3 finding_viewer.py hook'), False),
            ('doctor', bash('python3 ~/x/finding_viewer.py doctor'), False),
            ('install', bash('python3 ~/x/finding_viewer.py install'), False),
            ('uninstall', bash('python3 ~/x/finding_viewer.py uninstall'), False),
            ('migrate', bash('python3 ~/x/finding_viewer.py migrate'), False),
            ('no subcommand', bash('python3 finding_viewer.py'), True),
            ('plain python', bash('python finding_viewer.py list'), True),
            ('a quoted path with a space', bash("python3 '/a b/finding_viewer.py' list"), True),
            ('a quoted path with doctor', bash("python3 '/ab/finding_viewer.py' doctor"), False),
            ('reading the script', bash('cat finding_viewer.py'), False),
        ]
        for case, tool, counts in cases:
            with self.subTest(case):
                self.assertIs(ran_findings(turn('x', [tool])), counts)


class HandedBackTest(unittest.TestCase):
    def test_which_turns_are_handed_back(self):
        cases = [  # (case, turns, index, handed back)
            ('yes after a handoff', [turn('triage', handoff=True), turn('yes, post them')], 1, True),
            ('a new review request after a handoff ends it',
             [turn('triage', handoff=True), turn('please review PR #7 again'), turn('ok')], 2, False),
            ('plain turns', [turn('hello'), turn('ok')], 1, False),
        ]
        for case, turns, index, expected in cases:
            with self.subTest(case):
                self.assertIs(handed_back(turns, index), expected)


class FindPrTest(unittest.TestCase):
    def test_the_pr_repo_and_fetch_of_a_turn(self):
        api = bash('gh api repos/acme/billing/pulls/55')
        cases = [  # (case, turns, index, (number, repo, fetched))
            ('number in the prompt, no fetch', [turn('Look at PR #77 please')], 0, (77, None, False)),
            ('repo and fetch from a gh call',
             [turn('Look at PR #77', [bash('gh pr view 77 --repo acme/billing')])], 0, (77, 'acme/billing', True)),
            ('a short reference', [turn('acme/billing#4242 builds on acme/billing#4100')], 0,
             (4242, 'acme/billing', False)),
            ('no PR mentioned', [turn('nothing here')], 0, (None, None, False)),
            ('from an earlier prompt, no fetch', [turn('Review PR #55'), turn('continue')], 1, (55, None, False)),
            ('from an earlier prompt, fetched by an api call', [turn('Review PR #55', [api]), turn('continue')], 1,
             (55, None, True)),
            ('a PR URL in the answer gives the repo',
             [turn('x', texts=['See https://github.com/acme/billing/pull/9001'])], 0, (9001, 'acme/billing', False)),
        ]
        for case, turns, index, expected in cases:
            with self.subTest(case):
                self.assertEqual(find_pr(turns, index), expected)


if __name__ == '__main__':
    unittest.main()
