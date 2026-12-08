import datetime
import os
import unittest

from bary import config, history
from tests.helpers import TempState, assistant, stop, text, user, write_jsonl


class History(unittest.TestCase):
    def setUp(self):
        self.t = TempState(names={'human': 'Rabbit', 'claude': 'Fox'})
        folder = os.path.join(self.t.cfg['state_dir'], 'buffer', 'abc')
        os.makedirs(folder)
        write_jsonl(os.path.join(folder, '2026-12-08.jsonl'), [
            user('I think we shoud keep the bench, it has a good view.', '2026-12-08T06:00:00Z', 'u1'),
            assistant([text('Then the bench stays.')], '2026-12-08T06:00:30Z', 'a1'),
            stop('2026-12-08T06:00:31Z', 's1'),
            user('Lets paint it blue tomorrow... or maybe orange!', '2026-12-08T09:00:00Z', 'u2'),
        ])
        self.tz = config.timezone(self.t.cfg)
        self.since = history.parse_time('2026-12-08 07:00', self.tz)
        self.notes = self.t.path('notes.md')

    def tearDown(self):
        self.t.cleanup()

    def corpus(self, both=False):
        found = history.collect(self.t.cfg, self.since)
        return history.normalise(' '.join(t for who, _, t in found if both or who == 'human'))

    def write(self, *lines):
        with open(self.notes, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')

    def test_time_range(self):
        found = history.collect(self.t.cfg, history.parse_time('2026-12-08 10:00', self.tz))
        self.assertEqual([t for _, _, t in found], ['Lets paint it blue tomorrow... or maybe orange!'])

    def test_verbatim_quote_with_typo_passes(self):
        self.write('Rabbit wrote: "I think we shoud keep the bench."')
        missing, checked = history.check([self.notes], self.corpus(), self.t.cfg)
        self.assertEqual((missing, checked), ([], 1))

    def test_corrected_typo_is_caught(self):
        self.write('Rabbit wrote: "I think we should keep the bench."')
        missing, _ = history.check([self.notes], self.corpus(), self.t.cfg)
        self.assertEqual(len(missing), 1)

    def test_pieces_and_curly_quotes(self):
        self.write('He said: “Lets paint it blue … or maybe orange”')
        missing, checked = history.check([self.notes], self.corpus(), self.t.cfg)
        self.assertEqual((missing, checked), ([], 1))

    def test_quotes_without_a_cue_are_skipped_unless_all(self):
        self.write('The sign reads "Welcome to the shore".')
        self.assertEqual(history.check([self.notes], self.corpus(), self.t.cfg), ([], 0))
        missing, checked = history.check([self.notes], self.corpus(), self.t.cfg, every=True)
        self.assertEqual((len(missing), checked), (1, 1))

    def test_claude_words_are_not_the_human_quote(self):
        self.write('Rabbit said: "Then the bench stays."')
        self.assertEqual(len(history.check([self.notes], self.corpus(), self.t.cfg)[0]), 1)
        self.assertEqual(history.check([self.notes], self.corpus(both=True), self.t.cfg)[0], [])


if __name__ == '__main__':
    unittest.main()
