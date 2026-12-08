import datetime
import io
import json
import os
import unittest

from bary import recall
from tests.helpers import TempState

FILLER = [
    'We went for a walk and talked about the weather and the week ahead.',
    'Notes about breakfast, coffee and a quiet morning at home.',
    'A list of small chores: laundry, dishes, plants, groceries.',
    'Thoughts about a book we are reading together, chapter by chapter.',
    'The evening was calm. We watched the rain and said good night.',
    'Plans for the weekend: a forest walk, a film, maybe a museum.',
    'A short note about music we listened to while working.',
    'Reminders about birthdays and letters to friends.',
]


class Recall(unittest.TestCase):
    def setUp(self):
        self.t = TempState()
        den = self.t.path('den')
        os.makedirs(os.path.join(den, 'moments'))
        for i, line in enumerate(FILLER * 2):
            with open(os.path.join(den, f'note{i:02d}.md'), 'w', encoding='utf-8') as f:
                f.write(line + '\n')
        with open(os.path.join(den, 'amiga.md'), 'w', encoding='utf-8') as f:
            f.write('# Old machines\nWe loaded the Amiga cracktro from a floppy and watched the copper bars.\n')
        now = datetime.datetime.now(datetime.timezone.utc)
        self.today_name = f'moments/{now.day}.{now.month} Today.md'
        with open(os.path.join(den, self.today_name), 'w', encoding='utf-8') as f:
            f.write('Today we talked about the Amiga cracktro again.\n')
        self.t.cfg['den'] = den
        self.t.cfg['timezone'] = 'UTC'

    def tearDown(self):
        self.t.cleanup()

    def hook(self, prompt):
        return recall.hook(self.t.cfg, io.StringIO(json.dumps({'prompt': prompt})))

    def test_rare_name_finds_its_file_and_shows_whole_words(self):
        results, info = recall.search('Do you remember the Amiga cracktro we planned?', self.t.cfg)
        found = {r[1]: r for r in results}
        self.assertEqual(set(found), {'amiga.md', self.today_name})
        self.assertEqual(found['amiga.md'][2], ['amiga', 'cracktro'])
        self.assertIn('Amiga', found['amiga.md'][3])
        self.assertEqual(info['files'], 18)

    def test_common_words_stay_silent(self):
        results, _ = recall.search('Thank you for the walk and the coffee this morning', self.t.cfg)
        self.assertEqual(results, [])

    def test_hook_prints_header_and_skips_today(self):
        self.t.cfg['recall']['skip_globs'] = ['moments/{day}.{month} *']
        out = self.hook('Do you remember the Amiga cracktro we planned last week?')
        self.assertTrue(out.startswith('Recall:'))
        self.assertIn('amiga.md (amiga, cracktro)', out)
        self.assertNotIn('moments/', out)

    def test_hook_ignores_notifications_and_short_messages(self):
        self.assertEqual(self.hook('<task-notification>Amiga cracktro</task-notification>'), '')
        self.assertEqual(self.hook('Amiga?'), '')

    def test_off_switch(self):
        os.makedirs(os.path.join(self.t.cfg['state_dir'], 'recall'), exist_ok=True)
        open(os.path.join(self.t.cfg['state_dir'], 'recall', 'OFF'), 'w').close()
        self.assertEqual(self.hook('Do you remember the Amiga cracktro we planned last week?'), '')

    def test_log_keeps_cues_not_messages(self):
        self.hook('Do you remember the Amiga cracktro we planned last week?')
        with open(os.path.join(self.t.cfg['state_dir'], 'recall', 'log.jsonl'), encoding='utf-8') as f:
            entry = json.loads(f.readline())
        self.assertNotIn('remember', json.dumps(entry))
        self.assertIn('amiga.md', entry['files'])

    def test_excluded_paths_are_never_read(self):
        self.t.cfg['recall']['exclude_path_pattern'] = 'amiga'
        results, _ = recall.search('Do you remember the Amiga cracktro we planned?', self.t.cfg)
        self.assertNotIn('amiga.md', [r[1] for r in results])

    def test_broken_exclusion_pattern_reads_nothing(self):
        self.t.cfg['recall']['exclude_path_pattern'] = '(health'
        with self.assertRaises(recall.SettingsError):
            recall.search('Do you remember the Amiga cracktro?', self.t.cfg)

    def test_linked_files_are_not_followed(self):
        outside = self.t.path('outside.md')
        with open(outside, 'w', encoding='utf-8') as f:
            f.write('The secret Zanzibar password list.\n')
        os.symlink(outside, os.path.join(self.t.cfg['den'], 'link.md'))
        results, _ = recall.search('Tell me about Zanzibar again', self.t.cfg)
        self.assertEqual(results, [])

    def test_damaged_index_is_rebuilt(self):
        os.makedirs(os.path.join(self.t.cfg['state_dir'], 'recall'), exist_ok=True)
        with open(os.path.join(self.t.cfg['state_dir'], 'recall', 'index.json'), 'w') as f:
            json.dump({'amiga.md': 5}, f)
        results, _ = recall.search('Do you remember the Amiga cracktro we planned?', self.t.cfg)
        self.assertIn('amiga.md', [r[1] for r in results])

    def test_tiny_den_is_silent_and_says_why(self):
        tiny = TempState()
        try:
            os.makedirs(tiny.path('den'))
            with open(tiny.path('den', 'a.md'), 'w') as f:
                f.write('Amiga cracktro\n')
            tiny.cfg['den'] = tiny.path('den')
            results, info = recall.search('The Amiga cracktro', tiny.cfg)
            self.assertEqual((results, info['files']), ([], 1))
        finally:
            tiny.cleanup()


if __name__ == '__main__':
    unittest.main()
