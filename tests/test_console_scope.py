from unittest import TestCase

from src.brain_dongle.console_scope import same_prompt

TARGET = {'box': 1, 'connection': 'fixture', 'question': 'q1', 'session': 's1'}
BODY = {'text': 'Reuse the table?', 'choices': ['Yes', 'No'], 'free_reply': True}
SAVED = {'kind': 'answer', 'body': BODY, 'target': TARGET, 'revision': 1, 'expires': 123}
PROMPT = {'kind': 'answer', **BODY, 'revision': 1}


class Proof(TestCase):
    def test_rejects_bad(self):
        for change in (
            {'text': 'Reuse the table? Also publish.'},
            {'kind': 'instruction'},
            {'free_reply': False},
            {'choices': ['Yes', 'Maybe']},
            {'revision': True},
        ):
            self.assertFalse(same_prompt(SAVED, TARGET, PROMPT | change, 123))
        self.assertFalse(same_prompt(SAVED, TARGET | {'connection': 'other'}, PROMPT, 123))
        self.assertFalse(same_prompt(SAVED, TARGET, PROMPT, 124))

    def test_accepts_good(self):
        self.assertTrue(same_prompt(SAVED, TARGET, PROMPT, 123))
        self.assertTrue(same_prompt(SAVED, TARGET | {'pane_id': 'moved'}, PROMPT, 123))
