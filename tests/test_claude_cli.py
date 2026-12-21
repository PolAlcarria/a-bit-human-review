"""claude_cli.Stream: a child that fails before reading its prompt says why, and no child outlives the iteration."""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import os
import subprocess
import threading
import unittest
from unittest import mock

import claude_cli

LONG = 'x' * 300000  # more than a pipe holds, so writing it to a child that never reads it breaks the pipe
RESULT = '{"type": "result"}'
# Says its pid, then stays: exec, so the pid stays the one Stream started and nothing else holds its stdout.
STAYS = 'echo "{\\"pid\\": $$}"; exec sleep 30'


def stream(script, prompt='hi', timeout=10):
    return claude_cli.Stream(['sh', '-c', script], support.WORK, prompt, timeout)


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.procs, self.timers = [], []
        popen, timer = subprocess.Popen, threading.Timer

        def recording(made, make):
            def record(*args, **kwargs):
                made.append(make(*args, **kwargs))
                return made[-1]
            return record

        for target, name, made, make in ((subprocess, 'Popen', self.procs, popen),
                                         (threading, 'Timer', self.timers, timer)):
            patcher = mock.patch.object(target, name, recording(made, make))
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_cleaned_up(self):
        proc, timer = self.procs[-1], self.timers[-1]
        self.assertIsNotNone(proc.returncode, 'the child was not reaped')
        with self.assertRaises(ProcessLookupError):
            os.kill(proc.pid, 0)
        self.assertTrue(proc.stdout.closed)
        self.assertTrue(timer.finished.is_set(), 'the watchdog was not cancelled')

    def test_an_early_exit_is_reported_with_the_events_printed_before_it(self):
        cases = [  # (case, script, prompt, events, failure)
            ('stderr', 'echo real reason >&2; exit 3', LONG, [], 'real reason'),
            ('no stderr', 'exit 3', LONG, [], 'claude exited with code 3'),
            ('events first', f"echo '{RESULT}'; echo boom >&2; exit 3", LONG, [{'type': 'result'}], 'boom'),
            ('exit 0 with a result', f"echo '{RESULT}'", LONG, [{'type': 'result'}], 'claude exited with code 0'),
            ('short prompt', 'cat >/dev/null; echo not json; echo why >&2', 'hi', [], 'why'),
        ]
        for case, script, prompt, events, failure in cases:
            with self.subTest(case):
                child = stream(script, prompt)
                self.assertEqual(list(child), events)
                self.assertEqual(child.failure, failure)
                self.assert_cleaned_up()

    def test_a_child_gone_before_the_prompt_is_written_is_reported(self):
        popen = subprocess.Popen  # setUp's recording wrapper

        def exited(*args, **kwargs):
            proc = popen(*args, **kwargs)
            proc.wait(timeout=5)
            return proc

        # A short prompt only fills the buffer in write(), so here the pipe breaks in close().
        with mock.patch.object(subprocess, 'Popen', exited):
            child = stream('echo why >&2; exit 3')
            self.assertEqual(list(child), [])
        self.assertEqual(child.failure, 'why')
        self.assert_cleaned_up()

    def test_stopping_before_the_end_leaves_no_child(self):
        def close(events):
            events.close()

        def throw(events):
            with self.assertRaises(KeyError):
                events.throw(KeyError('consumer'))

        def drop(events):
            pass  # the last reference goes with the list below

        for case, leave in (('closed', close), ('an exception', throw), ('dropped', drop)):
            with self.subTest(case):
                held = [iter(stream(STAYS))]
                self.assertIn('pid', next(held[0]))
                leave(held[0])
                held.clear()
                self.assert_cleaned_up()
                self.assertEqual(self.procs[-1].returncode, -9)

    def test_the_watchdog_kills_a_child_that_takes_too_long(self):
        for case, prompt in (('prompt read or buffered', 'hi'), ('prompt never read', LONG)):
            with self.subTest(case):
                child = stream('exec sleep 30', prompt, timeout=0.2)
                self.assertEqual(list(child), [])
                self.assertEqual(child.failure, 'claude exited with code -9')
                self.assert_cleaned_up()


if __name__ == '__main__':
    unittest.main()
