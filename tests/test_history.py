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
            user('<3 thank you', '2026-12-08T09:05:00Z', 'u3'),
        ])
        self.tz = config.timezone(self.t.cfg)
        self.since = history.parse_time('2026-12-08 07:00', self.tz)
        self.notes = self.t.path('notes.md')

    def tearDown(self):
        self.t.cleanup()

    def corpus(self, both=False):
        found = history.collect(self.t.cfg, self.since)
        return [history.normalise(t) for who, _, t in found if both or who == 'human']

    def check(self, *lines, both=False, every=False):
        with open(self.notes, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
        return history.check([self.notes], self.corpus(both), self.t.cfg, every)

    def test_time_range(self):
        found = history.collect(self.t.cfg, history.parse_time('2026-12-08 10:00', self.tz))
        self.assertEqual([t for _, _, t in found],
                         ['Lets paint it blue tomorrow... or maybe orange!', '<3 thank you'])

    def test_verbatim_quote_with_typo_passes(self):
        self.assertEqual(self.check('Rabbit wrote: "I think we shoud keep the bench."'), ([], 1, []))

    def test_corrected_typo_is_caught(self):
        missing, _, _ = self.check('Rabbit wrote: "I think we should keep the bench."')
        self.assertEqual(len(missing), 1)

    def test_pieces_and_curly_quotes(self):
        self.assertEqual(self.check('He said: “Lets paint it blue … or maybe orange”'), ([], 1, []))

    def test_cue_after_the_quote(self):
        missing, checked, _ = self.check('"I think we should keep the bench," Rabbit said.')
        self.assertEqual((len(missing), checked), (1, 1))

    def test_unbalanced_line_is_reported(self):
        missing, checked, skipped = self.check('Rabbit said the bench is 6" wide and "I think we should keep it"')
        self.assertEqual((missing, checked, skipped), ([], 0, [(self.notes, 1)]))

    def test_part_of_a_word_is_not_a_quote(self):
        missing, _, _ = self.check('Rabbit wrote: "nk we shoud keep the be"')
        self.assertEqual(len(missing), 1)

    def test_quotes_without_a_cue_are_skipped_unless_all(self):
        self.assertEqual(self.check('The sign reads "Welcome to the shore".'), ([], 0, []))
        missing, checked, _ = self.check('The sign reads "Welcome to the shore".', every=True)
        self.assertEqual((len(missing), checked), (1, 1))

    def test_claude_words_are_not_the_human_quote(self):
        self.assertEqual(len(self.check('Rabbit said: "Then the bench stays."')[0]), 1)
        self.assertEqual(self.check('Rabbit said: "Then the bench stays."', both=True)[0], [])

    def test_a_heart_is_the_human_speaking(self):
        self.assertEqual(self.check('Rabbit wrote: "<3 thank you"')[0], [])


if __name__ == '__main__':
    unittest.main()
