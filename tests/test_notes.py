import tempfile
import unittest
from pathlib import Path

from studio import notes


class ReleaseNotesTests(unittest.TestCase):
    def phrases(self, text):
        return [phrase for phrase, _ in notes.problems(text)]

    def test_implementation_details_are_refused(self):
        for text, phrase in (
                ('Licensing now runs on the dedicated production D1 database.', 'database'),
                ('Curfew now polls signed webhook events.', 'webhook'),
                ('Blocks flow through the shared provider contract.', 'provider contract'),
                ('Fixed a memory leak that could crash WindowServer.', 'WindowServer'),
                ('Reopens after its app bundle is replaced on disk.', 'app bundle'),
                ('Built from `50c40d3`.', '50c40d3'),
                ('Built from candidate `50735312857-1`.', 'candidate `50735312857-1'),
                ('Includes emergency exit (`#67`).', '#67'),
                ('Made CI faster.', 'CI')):
            self.assertIn(phrase, self.phrases(text), text)

    def test_what_customers_see_is_allowed(self):
        for text in (
                'Your reflections now sync to your other Macs. Curfew encrypts them before it sends them.',
                'The Worker schedule and your sync history now open faster.',
                'Run `curfew-ctl schedule set all --lock 22:00` to change every day.',
                '```\ncurl https://example.com/endpoint\n```',
                'Read the [guide](https://example.com/docs/webhooks#12).',
                'Compare its SHA-256: `c050ab65efa67348b80764a117df9d0cd8064e6aaa4a11a4738f17e0386bbffa`',
                'Special cases on the welcome screen are now decided at 1234567 steps.'):
            self.assertEqual(notes.problems(text), [], text)

    def test_the_gate_names_the_file_the_phrase_and_the_fix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            notes.check(root)
            (root / 'release-notes').mkdir()
            (root / 'release-notes/0.1.0.md').write_text('Licensing now uses a new database.\n')
            with self.assertRaisesRegex(ValueError, r'release-notes/0\.1\.0\.md .*"database".*Say what changed'):
                notes.check(root)


if __name__ == '__main__':
    unittest.main()
