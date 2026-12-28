"""The Seshat proof uses the same scope checks as the archive reader."""

from unittest import TestCase

from src.brain_dongle.practice_scope import consistent, same_client, same_transcript


class Proof(TestCase):
    def test_rejects_bad(self):
        self.assertFalse(same_transcript('one', 'one', 'two', 'one'))
        self.assertFalse(same_transcript('one', None))
        self.assertFalse(same_transcript('', ''))
        self.assertFalse(same_client('demo', 'different', 'demo'))
        self.assertFalse(same_client(None, 'demo'))
        self.assertFalse(same_client('demo', None, 'different'))
        self.assertFalse(consistent('codex', {'client': 'claude'}))
        self.assertFalse(consistent('codex', {'project': '/demo/a'}, '/demo/b'))

    def test_accepts_good(self):
        self.assertTrue(same_transcript('one', 'one', 'one', 'one'))
        self.assertTrue(same_transcript('one', 'one'))
        self.assertTrue(same_client('demo', None, 'demo'))
        self.assertTrue(same_client(None, None))
        self.assertTrue(consistent('codex', {'client': 'codex', 'project': '/demo/a'}, '/demo/a/lib'))
