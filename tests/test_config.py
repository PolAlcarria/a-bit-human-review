"""The settings file and its environment overrides (among them the auto_open switch), and the hard-coded defaults the
config keys replace: the report glob, deleting forks, and the default base branch."""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import config
import hook
import render
import sessions
import store
import triage


def write_config(text: str) -> Path:
    """A config.json with ``text`` in a fresh folder under the scratch root; returns its path."""
    path = Path(tempfile.mkdtemp(dir=support.SCRATCH)) / 'config.json'
    path.write_text(text, encoding='utf-8')
    return path


def missing_config() -> Path:
    """A path with no file behind it, in a fresh folder under the scratch root."""
    return Path(tempfile.mkdtemp(dir=support.SCRATCH)) / 'config.json'


class ConfigLoadTest(unittest.TestCase):
    def test_no_file_and_no_variables_gives_the_defaults(self):
        values, sources, problems = config.load(missing_config(), {})
        self.assertEqual(values, config.DEFAULTS)
        self.assertEqual(set(sources.values()), {'default'})
        self.assertEqual(problems, [])

    def test_a_good_setting(self):
        five, both = '{"port": 5555}', '{"extract": {"enabled": false, "model": "haiku"}}'
        explicit, dirs = '{"trigger": "explicit"}', {'FINDING_VIEWER_REPO_DIRS': '/a' + os.pathsep + '/b'}
        # (case, config.json or None for no file, variables, key, value, source: 'file' is the config.json)
        cases = [
            ('the file overrides the default', five, {}, 'port', 5555, 'file'),
            ('the variable overrides the file', five, {'FINDING_VIEWER_PORT': '1234'}, 'port', 1234,
             'FINDING_VIEWER_PORT'),
            ('an empty variable does not override', five, {'FINDING_VIEWER_PORT': ''}, 'port', 5555, 'file'),
            ('a nested key', both, {}, 'extract.enabled', False, 'file'),
            ('another nested key', both, {}, 'extract.model', 'haiku', 'file'),
            ('extract 0', None, {'FINDING_VIEWER_EXTRACT': '0'}, 'extract.enabled', False, 'FINDING_VIEWER_EXTRACT'),
            ('extract 1', None, {'FINDING_VIEWER_EXTRACT': '1'}, 'extract.enabled', True, 'FINDING_VIEWER_EXTRACT'),
            ('extract false', None, {'FINDING_VIEWER_EXTRACT': 'false'}, 'extract.enabled', False,
             'FINDING_VIEWER_EXTRACT'),
            ('repo_dirs splits on the path separator', None, dirs, 'repo_dirs', ['/a', '/b'],
             'FINDING_VIEWER_REPO_DIRS'),
            ('repo_dirs defaults to no folders', None, {}, 'repo_dirs', [], 'default'),
            ('repo_dirs from the file', '{"repo_dirs": ["~/Repos"]}', {}, 'repo_dirs', ['~/Repos'], 'file'),
            ('delete_forks 0', None, {'FINDING_VIEWER_DELETE_FORKS': '0'}, 'delete_forks', False,
             'FINDING_VIEWER_DELETE_FORKS'),
            ('delete_forks no', None, {'FINDING_VIEWER_DELETE_FORKS': 'no'}, 'delete_forks', False,
             'FINDING_VIEWER_DELETE_FORKS'),
            ('delete_forks 1', None, {'FINDING_VIEWER_DELETE_FORKS': '1'}, 'delete_forks', True,
             'FINDING_VIEWER_DELETE_FORKS'),
            ('auto_open 0', None, {'FINDING_VIEWER_AUTO_OPEN': '0'}, 'auto_open', False, 'FINDING_VIEWER_AUTO_OPEN'),
            ('auto_open no', None, {'FINDING_VIEWER_AUTO_OPEN': 'no'}, 'auto_open', False, 'FINDING_VIEWER_AUTO_OPEN'),
            ('auto_open 1', None, {'FINDING_VIEWER_AUTO_OPEN': '1'}, 'auto_open', True, 'FINDING_VIEWER_AUTO_OPEN'),
            ('auto_open from the file', '{"auto_open": false}', {}, 'auto_open', False, 'file'),
            ('trigger defaults to explicit', None, {}, 'trigger', 'explicit', 'default'),
            ('trigger from the file', explicit, {}, 'trigger', 'explicit', 'file'),
            ('the trigger variable wins and is normalised', explicit, {'FINDING_VIEWER_TRIGGER': ' OFF '}, 'trigger',
             'off', 'FINDING_VIEWER_TRIGGER'),
        ]
        for case, text, variables, key, value, source in cases:
            with self.subTest(case):
                path = missing_config() if text is None else write_config(text)
                values, sources, problems = config.load(path, variables)
                self.assertEqual((type(values[key]), values[key]), (type(value), value))
                self.assertEqual((sources[key], problems), (str(path) if source == 'file' else source, []))

    def test_a_bad_setting_keeps_the_defaults_and_is_reported(self):
        choices = 'expected one of explicit, mention, off'
        # (case, config.json or None for no file, variables, number of problems, what each one says)
        cases = [
            ('invalid JSON', '{"port": ', {}, 1, ''),
            ('a wrong type and an unknown key', '{"port": "x", "nope": 1}', {}, 2, ''),
            ('a bad port variable is named', None, {'FINDING_VIEWER_PORT': 'abc'}, 1, 'FINDING_VIEWER_PORT'),
            ('an absolute report_glob', '{"report_glob": "/x/*.md"}', {}, 1, ''),
            ('a report_glob under ~', '{"report_glob": "~/x"}', {}, 1, ''),
            ('port 0', '{"port": 0}', {}, 1, ''),
            ('port 65536', '{"port": 65536}', {}, 1, ''),
            ('a JSON array', '[1, 2]', {}, 1, ''),
            ('a file nested 100000 levels deep', '[' * 100000, {}, 1, ''),
            ('auto_open of the wrong type', '{"auto_open": "yes"}', {}, 1, 'auto_open'),
            ('a trigger outside the choices', '{"trigger": "always"}', {'FINDING_VIEWER_TRIGGER': 'never'}, 2, choices),
        ]
        for case, text, variables, count, says in cases:
            with self.subTest(case):
                values, _, problems = config.load(missing_config() if text is None else write_config(text), variables)
                self.assertEqual(values, config.DEFAULTS)
                self.assertEqual(len(problems), count, problems)
                for problem in problems:
                    self.assertIn(says, problem)

    def test_rereview_limits_take_numbers_in_their_range(self):
        values, _, problems = config.load(write_config('{"rereview": {"max_turns": 30, "max_budget_usd": 2}}'), {})
        self.assertEqual((values['rereview.max_turns'], values['rereview.max_budget_usd'], problems), (30, 2, []))
        values, _, problems = config.load(write_config('{"rereview": {"max_turns": -1, "max_budget_usd": "lots"}}'),
                                          {'FINDING_VIEWER_REREVIEW_MAX_BUDGET_USD': 'x'})
        self.assertEqual((values['rereview.max_turns'], values['rereview.max_budget_usd']), (80, 0.0))
        self.assertEqual(len(problems), 3)
        self.assertIn('expected a whole number from 0 to 1000', problems[0])


class NonHttpPortTest(unittest.TestCase):
    """Something that is not the viewer holds the port: the ping reads as no server and does not raise."""

    def test_a_listener_that_speaks_ssh_reads_as_no_server(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)

        def serve() -> None:
            conn, _ = listener.accept()
            with conn:
                conn.sendall(b'SSH-2.0-OpenSSH_9.6\r\n')

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        origin = f'http://127.0.0.1:{listener.getsockname()[1]}'
        with mock.patch.object(triage, 'ORIGIN', origin):
            self.assertIsNone(triage._call('GET', '/api/ping', timeout=2))


class PortOverrideTest(unittest.TestCase):
    """The port is read when triage is imported, so both cases run in a child process that imports it."""

    def port_in_child(self, with_variable: bool) -> str:
        folder = Path(tempfile.mkdtemp(dir=support.SCRATCH))
        (folder / 'out').mkdir()
        (folder / 'config.json').write_text('{"port": 5555}', encoding='utf-8')
        env = {**os.environ, 'FINDING_VIEWER_DATA': str(folder)}
        if with_variable:
            env['FINDING_VIEWER_PORT'] = '1234'
        else:
            env.pop('FINDING_VIEWER_PORT', None)
        r = subprocess.run([sys.executable, '-c', 'import triage; print(triage.PORT)'], cwd=support.ROOT, env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_variable_port_wins_over_the_file(self):
        self.assertEqual(self.port_in_child(with_variable=True), '1234')

    def test_file_port_is_used_without_the_variable(self):
        self.assertEqual(self.port_in_child(with_variable=False), '5555')


class ReportGlobTest(unittest.TestCase):
    def test_what_a_glob_finds_in_a_text(self):
        default = '.claude/.history/code-reviews/*/*.md'
        cases = [  # (case, glob, text, the path found or None)
            ('an absolute path in backticks', default,
             'Saved to `/Users/x/repo/.claude/.history/code-reviews/2026-10-01/pr-12.md`.',
             '/Users/x/repo/.claude/.history/code-reviews/2026-10-01/pr-12.md'),
            ('a relative path', default, 'see .claude/.history/code-reviews/a/b.md now',
             '.claude/.history/code-reviews/a/b.md'),
            ('a flat report, without the folder level', default, 'see .claude/.history/code-reviews/pr-12.md', None),
            ('a path inside a markdown link', default,
             'see [report](/Users/x/r/.claude/.history/code-reviews/d/pr.md)',
             '/Users/x/r/.claude/.history/code-reviews/d/pr.md'),
            ('stops at a colon', default, 'saved .claude/.history/code-reviews/d/pr.md: done',
             '.claude/.history/code-reviews/d/pr.md'),
            ('stops at a comma', default, 'saved .claude/.history/code-reviews/d/pr.md, done',
             '.claude/.history/code-reviews/d/pr.md'),
            ('a home folder prefix is kept', default, 'see ~/Repos/x/.claude/.history/code-reviews/d/p.md',
             '~/Repos/x/.claude/.history/code-reviews/d/p.md'),
            ('** matches zero folders', 'reviews/**/*.md', 'see reviews/a.md', 'reviews/a.md'),
            ('** matches several folders', 'reviews/**/*.md', 'see reviews/x/y/a.md', 'reviews/x/y/a.md'),
            ('repeated **/ match like one', 'reviews/**/**/*.md', 'see reviews/x/y/a.md', 'reviews/x/y/a.md'),
            ('a custom glob finds its paths', 'reviews/*.md', 'wrote reviews/pr-3.md.', 'reviews/pr-3.md'),
            ('a custom glob finds no other', 'reviews/*.md', 'wrote notes/pr-3.md', None),
        ]
        for case, glob, text, expected in cases:
            with self.subTest(case):
                found = hook.report_path_re(glob).search(text)
                self.assertEqual(found and found.group(1), expected)

    def test_latest_report_is_the_newest_file_matching_a_custom_glob(self):
        folder = Path(tempfile.mkdtemp(dir=support.SCRATCH))
        (folder / 'reviews').mkdir()
        old, new = folder / 'reviews' / 'old.md', folder / 'reviews' / 'new.md'
        old.write_text('old', encoding='utf-8')
        new.write_text('new', encoding='utf-8')
        os.utime(old, (1000, 1000))
        os.utime(new, (2000, 2000))
        with support.env(FINDING_VIEWER_REPORT_GLOB='reviews/*.md'):
            self.assertEqual(render.latest_report(str(folder)), new)

    def test_default_glob_finds_no_report_outside_the_history_folder(self):
        folder = Path(tempfile.mkdtemp(dir=support.SCRATCH))
        (folder / 'reviews').mkdir()
        (folder / 'reviews' / 'new.md').write_text('new', encoding='utf-8')
        with support.env(FINDING_VIEWER_REPORT_GLOB=None):
            self.assertIsNone(render.latest_report(str(folder)))


class ReportPathSpeedTest(unittest.TestCase):
    """The search runs in the Stop hook, which gives up after 15 s, so a long token must not make it backtrack. It is
    timed in this thread's CPU time, which a busy machine hardly changes: the slowest search takes about half a second,
    and one that grows with the square of these lengths takes tens of seconds."""
    GLOBS = ('.claude/.history/code-reviews/*/*.md', '**/*.md', '*.md', 'reviews/**/*.md', '**/reviews/**/*.md')
    TEXTS = {
        'repeated folder': '/.claude/.history/code-reviews/a/' * 125,
        'repeated name': '/a' * 2000,
        'base64-like blob': 'Ab0+/' * 6400,
        'one long name': 'a' * 64000,
        'slashes': '/' * 32000,
    }

    def test_each_glob_searches_each_long_text_in_under_three_cpu_seconds(self):
        for glob in self.GLOBS:
            regex = hook.report_path_re(glob)
            for label, text in self.TEXTS.items():
                with self.subTest(glob=glob, text=label):
                    start = time.thread_time()
                    regex.search(text)
                    self.assertLess(time.thread_time() - start, 3.0)


class DeleteForksTest(unittest.TestCase):
    SID = 'fork-0001-aaaa'  # no other test uses this session id

    def transcript(self) -> Path:
        path = support.HOME / '.claude' / 'projects' / '-t' / f'{self.SID}.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}\n', encoding='utf-8')
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path

    def test_delete_forks_off_keeps_the_transcript(self):
        path = self.transcript()
        with support.env(FINDING_VIEWER_DELETE_FORKS='0'):
            sessions.delete_session(self.SID)
        self.assertTrue(path.exists())

    def test_delete_forks_on_removes_the_transcript(self):
        path = self.transcript()
        with support.env(FINDING_VIEWER_DELETE_FORKS=None):
            sessions.delete_session(self.SID)
        self.assertFalse(path.exists())


class DefaultBaseTest(unittest.TestCase):
    def test_the_base_of_a_repository_whose_branches_are_master_and_trunk(self):
        root = Path(tempfile.mkdtemp(dir=support.SCRATCH)) / 'repo'
        root.mkdir()
        for args in (['init', '-q'], ['commit', '-q', '--allow-empty', '-m', 'init'], ['branch', 'trunk'],
                     ['branch', '-M', 'master']):
            support.git(root, *args)
        for case, setting, base in (('without a setting, the first known branch', None, 'master'),
                                    ('a configured branch that exists', 'trunk', 'trunk'),
                                    ('a configured branch that is missing falls back', 'nope', 'master')):
            with self.subTest(case), support.env(FINDING_VIEWER_DEFAULT_BASE=setting):
                self.assertEqual(store.default_base(root), base)


if __name__ == '__main__':
    unittest.main()
