"""The side chat's first prompt words the reviewer's decision for the page's mode (chat.first_prompt): in fix mode (no
PR, or a PR page switched to fix) a skip is won't fix, a stored post is undecided, and a note is never a comment to post
word for word; in post mode a stored fix is undecided. The system prompt of every message follows the mode too.
"""
import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import json
import unittest
from unittest import mock

import chat
import claude_cli
import store

FINDING = {'id': 'C1', 'severity': 'critical', 'title': 'Total is not rounded', 'body': 'Round before summing.',
           'locations': []}
COMMENT = {'status': 'post', 'mode': 'comment', 'note': 'Round the total.'}


def first_prompt(name, data_fields, decision, **triage):
    """The side chat's first prompt for finding C1 of the page ``name``, its triage set to ``decision``; ``triage``
    adds top-level keys of decisions.json."""
    support.write_page(name, support.sample_page(name, **data_fields))
    (support.OUT / name / 'decisions.json').write_text(json.dumps({'findings': {'C1': decision}, **triage}),
                                                       encoding='utf-8')
    return chat.first_prompt(name, store.page_data(name), FINDING, 'Why is this critical?')


class FirstPromptTests(unittest.TestCase):
    def test_a_local_review_reads_a_stored_post_as_undecided_and_a_note_as_a_note(self):
        prompt = first_prompt('20261020-150001-chat-local-post', {'pr': None, 'github': None, 'title': 'Local review'},
                              COMMENT)
        self.assertIn("Reviewer's decision so far: undecided.", prompt)
        self.assertIn("Reviewer's note:", prompt)
        self.assertNotIn('to post word for word', prompt)

    def test_a_local_review_reads_a_skip_as_won_t_fix(self):
        prompt = first_prompt('20261020-150002-chat-local-skip', {'pr': None, 'github': None, 'title': 'Local review'},
                              {'status': 'skip', 'mode': 'note', 'note': ''})
        self.assertIn("Reviewer's decision so far: Won't fix.", prompt)

    def test_a_pr_review_keeps_post_it_and_the_comment_to_post_word_for_word(self):
        prompt = first_prompt('20261020-150003-chat-pr-post', {}, COMMENT)
        self.assertIn("Reviewer's decision so far: Post it.", prompt)
        self.assertIn('Post it', prompt)
        self.assertIn('to post word for word', prompt)

    def test_a_pr_review_words_the_decision_for_the_mode_in_force(self):
        fix = 'Fix it in the code'
        cases = [  # (case, page fields, decisions.json mode, status, decision as worded, note label)
            ('own PR, skip', {'mode': 'fix'}, None, 'skip', "Won't fix.", "Reviewer's note:"),
            ('own PR, stored post', {'mode': 'fix'}, None, 'post', 'undecided.', "Reviewer's note:"),
            ('own PR, fix', {'mode': 'fix'}, None, 'fix', fix, "Reviewer's note:"),
            ('switched to fix on the page', {'mode': 'post'}, 'fix', 'skip', "Won't fix.", "Reviewer's note:"),
            ('switched to post on the page', {'mode': 'fix'}, 'post', 'skip', "Don't post.",
             "Reviewer's own comment for the PR, to post word for word:"),
            ('post mode, stored fix', {'mode': 'post'}, None, 'fix', 'undecided.', "Reviewer's note:"),
            ('page built before modes, a finding marked fix', {}, None, 'fix', fix, "Reviewer's note:"),
        ]
        for n, (case, fields, mode, status, worded, label) in enumerate(cases):
            with self.subTest(case):
                triage = {'mode': mode} if mode else {}
                prompt = first_prompt(f'20261020-1501{n:02d}-chat-mode', fields, {**COMMENT, 'status': status},
                                      **triage)
                self.assertIn(f"Reviewer's decision so far: {worded}", prompt)
                self.assertIn(f'{label} Round the total.', prompt)

    def test_a_decisions_file_that_cannot_be_used_reads_as_undecided(self):
        name = '20261020-150200-chat-bad-triage'
        support.write_page(name)
        path = support.OUT / name / 'decisions.json'
        for case, text in (('missing', None), ('not JSON', '{'), ('not an object', '[]')):
            with self.subTest(case):
                if text is not None:
                    path.write_text(text, encoding='utf-8')
                prompt = chat.first_prompt(name, store.page_data(name), FINDING, 'Why?')
                self.assertIn("Reviewer's decision so far: undecided.", prompt)

    def test_the_system_prompt_follows_the_mode_in_force_on_resumed_messages_too(self):
        name = '20261020-150300-chat-system'
        post = ('deciding whether to post it as a PR comment.\n',
                'asks you to draft or reword the PR comment, put only the comment text in a fenced block tagged '
                '`comment`')
        fix = ('deciding whether to have it fixed in the code (it is their own code: nothing is posted).\n',
               'asks you to draft or reword their note for Claude (how to fix it, or what to leave alone), put only '
               'the note text in a fenced block tagged `comment`')
        support.write_page(name)
        for mode, expected, resume in (('post', post, None), ('fix', fix, None), ('fix', fix, 'sess-1')):
            with self.subTest(mode=mode, resume=resume):
                (support.OUT / name / 'decisions.json').write_text(json.dumps({'mode': mode}), encoding='utf-8')
                with mock.patch.object(claude_cli, 'Stream') as stream:
                    chat.run({'page': name, 'fid': 'C1', 'job': 'j1', 'prompt': 'Why?', 'resume': resume})
                cmd = stream.call_args[0][0]
                system = cmd[cmd.index('--append-system-prompt') + 1]
                for words in expected:
                    self.assertIn(words, system)


if __name__ == '__main__':
    unittest.main()
